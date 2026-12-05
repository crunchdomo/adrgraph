"""The code graph: Graphify's parsed edges, held in memory and matched by selectors.

Graphify (https://github.com/safishamsi/graphify) parses the code with tree-sitter and writes
`graph.json`. This module is the only place that runs it or knows its format. Only edges Graphify
tags EXTRACTED are loaded; INFERRED edges are guesses and never reach a rule.
"""
import fnmatch
import json
import os
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass

EDGE_LABELS = {"IMPORTS", "CALLS", "INHERITS", "REFERENCES", "CONTAINS"}
SELECTOR_KEYS = ("kind", "name", "path")
DEFAULT_EXCLUDES = (".adrgraph", "graphify-out")
_RELATIONS = {"imports": "IMPORTS", "imports_from": "IMPORTS", "calls": "CALLS", "inherits": "INHERITS",
              "extends": "INHERITS", "references": "REFERENCES", "contains": "CONTAINS", "method": "CONTAINS"}
_TERRAFORM = (".tf", ".hcl")


class SelectorError(ValueError):
    pass


@dataclass(frozen=True)
class Node:
    id: str
    name: str
    kind: str          # file | external | class | function | resource | symbol
    path: str = ""
    line: int = 1

    @property
    def unit(self) -> bool:
        return self.kind in ("file", "external")

    @property
    def label(self) -> str:
        return "Unit" if self.unit else "Symbol"


@dataclass(frozen=True)
class Edge:
    label: str
    src: str
    dst: str
    line: int = 0


def check_selector(selector) -> None:
    if not isinstance(selector, dict):
        raise SelectorError("a selector must be a map")
    for key, value in selector.items():
        if key not in SELECTOR_KEYS:
            raise SelectorError(f"unknown selector key '{key}' (allowed: {', '.join(SELECTOR_KEYS)})")
        if not isinstance(value, str):
            raise SelectorError(f"selector key '{key}' must be a string")


def matches(node: Node, selector: dict) -> bool:
    """Every key must hold. `path` and `name` are globs; `kind: unit` means any file or external module."""
    for key, pattern in selector.items():
        if key == "kind":
            if not (node.unit if pattern == "unit" else node.kind == pattern):
                return False
        elif not fnmatch.fnmatchcase(getattr(node, key), pattern):
            return False
    return True


class Graph:
    def __init__(self, nodes=(), edges=()):
        self.nodes: dict[str, Node] = {n.id: n for n in nodes}
        best: dict[tuple[str, str, str], Edge] = {}
        for e in edges:   # one edge per (label, src, dst): the earliest line
            key = (e.label, e.src, e.dst)
            if e.src in self.nodes and e.dst in self.nodes and (key not in best or e.line < best[key].line):
                best[key] = e
        self.edges = sorted(best.values(), key=lambda e: (e.line, e.src, e.dst, e.label))
        self._out, self._in = defaultdict(list), defaultdict(list)
        for e in self.edges:
            self._out[e.src].append(e)
            self._in[e.dst].append(e)

    def match(self, selector: dict, excepts=()) -> list[Node]:
        check_selector(selector)
        for ex in excepts:
            check_selector(ex)
        return sorted((n for n in self.nodes.values()
                       if matches(n, selector) and not any(matches(n, ex) for ex in excepts)), key=lambda n: n.id)

    def out(self, node_id: str, labels) -> list[Edge]:
        return [e for e in self._out.get(node_id, ()) if e.label in labels]

    def into(self, node_id: str, labels) -> list[Edge]:
        return [e for e in self._in.get(node_id, ()) if e.label in labels]

    def count(self, label: str) -> int:
        return sum(n.label == label for n in self.nodes.values())


def _line(location) -> int:
    return int(location[1:]) if isinstance(location, str) and location[1:].isdigit() else 1


def from_graphify(data: dict, prefix: str = "") -> tuple[list[Node], list[Edge]]:
    """Graphify's raw (`--no-cluster`) graph as Nodes and Edges, with ids a person can read:
    a file is its path, an external module its name, anything else `path::Qualified.name`."""
    if not isinstance(data.get("nodes"), list) or not isinstance(data.get("edges"), list):
        raise RuntimeError("graphify graph.json has no 'nodes' and 'edges' lists; is this a supported graphify version?")
    raw = {n["id"]: n for n in data["nodes"]}
    parent = {e["target"]: e["source"] for e in data["edges"] if e.get("relation") in ("contains", "method")}

    def path_of(n: dict) -> str:
        p = n.get("source_file") or ""
        return os.path.normpath(os.path.join(prefix, p)).replace(os.sep, "/") if p else ""

    def is_file(n: dict) -> bool:
        return bool(n.get("source_file")) and (n.get("type") == "terraform_file"
                                               or n.get("label") == os.path.basename(n["source_file"]))

    def bare(n: dict) -> str:
        label = str(n.get("label", n["id"]))
        return label[:-2].lstrip(".") if label.endswith("()") else label

    def qualified(gid: str) -> str:
        parts, seen = [], set()
        while gid in raw and gid not in seen and not is_file(raw[gid]):
            seen.add(gid)
            parts.append(bare(raw[gid]))
            gid = parent.get(gid)
        return ".".join(reversed(parts))

    ids: dict[str, str] = {}
    nodes: dict[str, Node] = {}
    for gid, n in raw.items():
        path, line = path_of(n), _line(n.get("source_location"))
        if n.get("external") or not path:
            node = Node(bare(n), bare(n), "external")
        elif is_file(n):
            node = Node(path, os.path.splitext(path)[0].replace("/", "."), "file", path, 1)
        else:
            kind = ("resource" if path.endswith(_TERRAFORM) else "class" if n.get("_callable_class")
                    else "function" if n.get("_callable") else "symbol")
            node = Node(f"{path}::{qualified(gid)}", bare(n), kind, path, line)
            if node.id in nodes:   # two symbols with one qualified name (overloads, redefinitions)
                node = Node(f"{node.id}@{line}", node.name, kind, path, line)
        ids[gid] = node.id
        nodes.setdefault(node.id, node)

    def unit_of(node_id: str) -> str:
        node = nodes[node_id]
        return node_id if node.unit or node.path not in nodes else node.path

    edges = []
    for e in data["edges"]:
        label = _RELATIONS.get(e.get("relation"))
        if label is None or e.get("confidence") != "EXTRACTED" or e["source"] not in ids or e["target"] not in ids:
            continue
        src, dst = ids[e["source"]], ids[e["target"]]
        if label == "IMPORTS":   # imports are file to file, whichever symbol was named
            src, dst = unit_of(src), unit_of(dst)
        if src != dst:
            edges.append(Edge(label, src, dst, _line(e.get("source_location"))))
    return list(nodes.values()), edges


def _excluded(path: str, excludes) -> bool:
    return any(x in path.split("/") or path == x or path.startswith(x.rstrip("/") + "/") or fnmatch.fnmatchcase(path, x)
               for x in excludes)


def scan(roots: list[str], excludes=DEFAULT_EXCLUDES, out_dir: str = ".adrgraph") -> tuple[Graph, list[str]]:
    """Run Graphify's code-only extraction (tree-sitter, no model) on each root and load the result."""
    nodes, edges, warnings = [], [], []
    for i, root in enumerate(roots):
        out = os.path.abspath(out_dir if len(roots) == 1 else os.path.join(out_dir, str(i)))
        proc = subprocess.run([sys.executable, "-m", "graphify", "extract", root, "--code-only", "--no-cluster",
                               "--out", out], capture_output=True, text=True)
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout).strip().splitlines()[-3:]
            raise RuntimeError(f"graphify extract failed on {root}: {' | '.join(tail)}")
        warnings += [line.strip().removeprefix("warning: ") for line in (proc.stdout + proc.stderr).splitlines()
                     if line.strip().startswith("warning:") and "yielded no symbols" not in line]
        with open(os.path.join(out, "graphify-out", "graph.json"), encoding="utf-8") as fh:
            ns, es = from_graphify(json.load(fh), "" if os.path.normpath(root) == "." else root)
        nodes += ns
        edges += es
    kept = [n for n in nodes if not _excluded(n.path, excludes)]
    return Graph(kept, edges), warnings
