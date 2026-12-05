"""Validate rule shapes (only / never / must) and evaluate them over the code graph."""
from dataclasses import dataclass

from adrgraph.adr import Rule
from adrgraph.graph import EDGE_LABELS, Edge, Graph, SelectorError, check_selector

MAX_HOPS = 10
_KEYS = {
    "only": {"from", "to", "via", "transitive", "except"},
    "never": {"from", "to", "via", "transitive", "except"},
    "must": {"every", "has", "via", "direction", "except"},
}
_SUBJECT = {"only": "from", "never": "from", "must": "every"}
_NEEDED = {"only": ("from", "to", "via"), "never": ("from", "to", "via"), "must": ("every", "has", "via")}


class RuleError(ValueError):
    pass


@dataclass(frozen=True)
class Violation:
    decision: str
    rule: str
    node_id: str
    path: str
    line: int
    message: str
    path_nodes: tuple[str, ...] = ()
    severity: str = ""        # set by check: error | warn | baselined | fixed


def matched_ids(graph: Graph, selector: dict, excepts=()) -> list[str]:
    return [n.id for n in graph.match(selector, excepts)]


def via_labels(rule: Rule) -> list[str]:
    via = rule.spec["via"]
    return [via] if isinstance(via, str) else via


def _excepts(rule: Rule) -> list[dict]:
    return rule.spec.get("except", [])


def compile_rule(rule: Rule) -> None:
    """Raise RuleError, naming the decision and rule, unless the rule is well formed. Needs no graph."""
    def err(msg: str) -> RuleError:
        return RuleError(f"{rule.decision}/{rule.id}: {msg}")

    spec = rule.spec if isinstance(rule.spec, dict) else {}
    for key in spec:
        if key not in _KEYS[rule.shape]:
            raise err(f"unknown key '{key}' for shape {rule.shape}")
    for key in _NEEDED[rule.shape]:
        if key not in spec:
            raise err(f"shape {rule.shape} needs '{key}'")
    labels = via_labels(rule)
    if not isinstance(labels, list) or not labels or not all(isinstance(x, str) for x in labels):
        raise err("via must be an edge label or a list of edge labels")
    for label in labels:
        if label not in EDGE_LABELS:
            raise err(f"unknown edge label '{label}' in via (allowed: {', '.join(sorted(EDGE_LABELS))})")
    ex = spec.get("except", [])
    if not isinstance(ex, list) or not all(isinstance(x, dict) for x in ex):
        raise err("except must be a list of selector maps")
    if rule.shape == "must":
        if spec.get("direction", "out") not in ("out", "in"):
            raise err("direction must be 'out' or 'in'")
    elif not isinstance(spec.get("transitive", False), bool):
        raise err("transitive must be true or false")
    try:
        for key in (_SUBJECT[rule.shape], "has" if rule.shape == "must" else "to"):
            if not isinstance(spec[key], dict):
                raise err(f"'{key}' must be a selector map")
            check_selector(spec[key])
        for x in ex:
            check_selector(x)
    except SelectorError as exc:
        raise err(str(exc)) from exc


def _reachers(graph: Graph, rule: Rule) -> dict[str, Edge]:
    """For an only/never rule: every node that reaches `to`, mapped to the first edge of a shortest way there.
    Transitive `only` rules do not count ways that pass through the `from` set, which is allowed to reach."""
    labels, to = set(via_labels(rule)), set(matched_ids(graph, rule.spec["to"]))
    first: dict[str, Edge] = {}
    if not rule.spec.get("transitive", False):
        for t in sorted(to):
            for e in graph.into(t, labels):
                if e.src not in first or e.line < first[e.src].line:
                    first[e.src] = e
        return first
    blocked = set(matched_ids(graph, rule.spec["from"])) if rule.shape == "only" else set()
    frontier = sorted(to)
    for hop in range(MAX_HOPS):   # breadth first, backwards from the targets
        reached = []
        for t in frontier:
            if hop and t in blocked:
                continue
            for e in graph.into(t, labels):
                if e.src not in first:
                    first[e.src] = e
                    reached.append(e.src)
        frontier = reached
    return first


def bound_ids(graph: Graph, rule: Rule) -> list[str]:
    """The population a rule is measured against; every violator is a member of it."""
    compile_rule(rule)
    if rule.shape in ("never", "must"):
        return matched_ids(graph, rule.spec[_SUBJECT[rule.shape]], _excepts(rule))
    kept = set(matched_ids(graph, {}, _excepts(rule)))
    return sorted(n for n in _reachers(graph, rule) if n in kept)


def evaluate(graph: Graph, rule: Rule) -> list[Violation]:
    compile_rule(rule)
    spec, labels, out = rule.spec, set(via_labels(rule)), []
    if rule.shape == "must":
        inbound = spec.get("direction", "out") == "in"
        has = set(matched_ids(graph, spec["has"]))
        message = f"has no {'|'.join(via_labels(rule))} edge {'from' if inbound else 'to'} a matching node"
        for n in graph.match(spec["every"], _excepts(rule)):
            ends = [e.src for e in graph.into(n.id, labels)] if inbound else [e.dst for e in graph.out(n.id, labels)]
            if not has.intersection(ends):
                out.append(Violation(rule.decision, rule.id, n.id, n.path, n.line, message))
    else:
        first = _reachers(graph, rule)
        frm = set(matched_ids(graph, spec["from"]))
        for n in graph.match({}, _excepts(rule)):
            if n.id not in first or (n.id in frm) == (rule.shape == "only"):
                continue
            edge, path = first[n.id], ()
            message = f"reaches {edge.dst}"
            if spec.get("transitive", False):
                to, path = set(matched_ids(graph, spec["to"])), [n.id, edge.dst]
                while path[-1] not in to:
                    path.append(first[path[-1]].dst)
                message = f"reaches {path[-1]} via {' -> '.join(path[1:])}"
            out.append(Violation(rule.decision, rule.id, n.id, n.path, edge.line or n.line, message, tuple(path)))
    return sorted(out, key=lambda v: (v.path, v.line, v.node_id))
