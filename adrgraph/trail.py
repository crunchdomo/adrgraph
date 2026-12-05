"""Provenance trails: the chain from a decision to the node and edge behind one finding.

Everything a trail shows is already in the graph, the decisions, the check result and the source
files; `build_trail` only reads. Renderers (text, html, json) consume the Trail."""
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass

from adrgraph.adr import Decision, Rule
from adrgraph.check import decision_binds
from adrgraph.graph import Graph
from adrgraph.rules import Violation, via_labels

EXCERPT_CONTEXT = 3
WHY = {
    "only": "outside the from set and not excepted",
    "never": "in the from set",
    "must": "in the every set with no matching edge",
}


@dataclass(frozen=True)
class Excerpt:
    path: str
    start: int            # 1-based first line shown
    lines: list[str]
    highlight: int        # the line to mark


@dataclass(frozen=True)
class Step:
    kind: str             # decision | rule | node | edge | path | context
    title: str
    detail: dict
    excerpt: Excerpt | None


@dataclass(frozen=True)
class Trail:
    finding: Violation
    steps: tuple[Step, ...]


def trail_dict(trail: Trail) -> dict:
    """Plain dict, for `check --trails` and `explain --format json`."""
    return {"finding": asdict(trail.finding), "steps": [asdict(s) for s in trail.steps]}


def decision_text(markdown: str) -> str | None:
    """The first paragraph under a `## Decision` heading, or None."""
    m = re.search(r"^##[ \t]+Decision[ \t]*$\n+(.+?)(?:\n[ \t]*\n|\n#|\Z)", markdown, re.M | re.S)
    return " ".join(m[1].split()) or None if m else None


def excerpt(read_source: Callable[[str], list[str] | None], path: str, line: int) -> Excerpt | None:
    lines = read_source(path) if path else None
    if not lines or line < 1:
        return None
    start = max(1, line - EXCERPT_CONTEXT)
    end = min(len(lines), line + EXCERPT_CONTEXT)
    return Excerpt(path, start, lines[start - 1:end], min(line, len(lines)))


def build_trail(graph: Graph, decisions: list[Decision], finding: Violation, findings: list[Violation],
                baseline_path: str | None, read_source: Callable[[str], list[str] | None],
                binds: dict[str, list[str]] | None = None) -> Trail:
    """`binds` is `decision_binds(graph, decisions)`; pass it when building many trails so it is computed once."""
    decision = next(d for d in decisions if d.id == finding.decision)
    rule = next(r for r in decision.rules if r.id == finding.rule)
    adr_lines = read_source(decision.path)
    steps = [
        Step("decision", f"{decision.id}  {decision.title}",
             {"id": decision.id, "title": decision.title, "status": decision.status, "path": decision.path,
              "decision_text": decision_text("\n".join(adr_lines)) if adr_lines else None}, None),
        Step("rule", f"rule {rule.id}",
             {"id": rule.id, "shape": rule.shape, "spec": rule.spec, "severity": rule.severity,
              "fixed": finding.severity == "fixed"}, None),
    ]
    if finding.severity != "fixed":
        steps += _node_steps(graph, rule, finding, read_source)
    steps.append(_context_step(decisions, finding, findings, baseline_path,
                               decision_binds(graph, decisions) if binds is None else binds))
    return Trail(finding, tuple(steps))


def _node_steps(graph: Graph, rule: Rule, finding: Violation, read_source) -> list[Step]:
    node = graph.nodes.get(finding.node_id)
    steps = [Step("node", f"violates  {finding.path}:{finding.line}",
                  {"id": finding.node_id, "label": node.label if node else "?", "kind": node.kind if node else "?",
                   "path": node.path if node else finding.path, "line": finding.line, "why": WHY[rule.shape]},
                  excerpt(read_source, finding.path, finding.line))]
    labels = via_labels(rule)
    name = "|".join(labels)
    if finding.path_nodes:
        steps.append(Step("path", "path", {"nodes": [
            {"id": i, "label": graph.nodes[i].label if i in graph.nodes else "?",
             "path": graph.nodes[i].path if i in graph.nodes else ""} for i in finding.path_nodes]}, None))
    elif rule.shape == "must":
        inbound = rule.spec.get("direction", "out") == "in"
        ends = [(e.src if inbound else e.dst, e.line)
                for e in (graph.into if inbound else graph.out)(finding.node_id, labels)][:10]
        steps.append(Step("edge", f"missing  {name}", {
            "label": name, "line": finding.line, "target_id": None, "target_kind": None, "missing": True,
            "existing": [{"target_id": t, "target_kind": graph.nodes[t].label, "line": line} for t, line in ends]}, None))
    else:
        target = finding.message.split("reaches ", 1)[-1]
        edge = next((e for e in graph.out(finding.node_id, labels) if e.dst == target), None)
        to = graph.nodes.get(target)
        steps.append(Step("edge", f"{name} → {target}", {
            "label": name, "line": edge.line if edge else finding.line, "target_id": target,
            "target_kind": "?" if to is None else to.kind if to.unit else to.label, "missing": False,
            "existing": []}, None))
    return steps


def _context_step(decisions: list[Decision], finding: Violation, findings: list[Violation],
                  baseline_path: str | None, binds: dict[str, list[str]]) -> Step:
    governed = {finding.decision}
    if finding.node_id and finding.severity != "fixed":
        # Only decisions that check evaluates (accepted, and proposed as warnings) can pass or fail.
        governed |= {d.id for d in decisions
                     if d.status in ("accepted", "proposed") and finding.node_id in binds.get(d.id, ())}
    failing = {f.decision for f in findings if f.node_id == finding.node_id and f.severity in ("error", "warn", "baselined")}
    return Step("context", "context",
                {"governed_by": [{"decision": d, "result": "fails" if d in failing else "passes"} for d in sorted(governed)],
                 "baselined": finding.severity == "baselined",
                 "baseline_path": baseline_path if finding.severity == "baselined" else None}, None)
