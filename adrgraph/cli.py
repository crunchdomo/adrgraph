"""adrgraph command line: build, check, audit, explain, report, suggest."""
import argparse
import datetime
import json
import os
import sys
from dataclasses import asdict

from adrgraph import __version__
from adrgraph.adr import AdrError, Decision, load_adrs
from adrgraph.audit import run_audit
from adrgraph.baseline import load_baseline, save_baseline
from adrgraph.check import decision_binds, pct, run_check
from adrgraph.graph import DEFAULT_EXCLUDES, Graph, SelectorError, check_selector, scan
from adrgraph.render.html import render_html
from adrgraph.render.text import render_text
from adrgraph.rules import RuleError, compile_rule
from adrgraph.suggest import rule_yaml, suggest, write_draft
from adrgraph.trail import build_trail, trail_dict

OUT = ".adrgraph"
BASELINE = ".adrgraph/baseline.json"


def build(adr_dirs: list[str], src_roots: list[str], excludes: tuple[str, ...], out_dir: str
          ) -> tuple[Graph, list[Decision], list[str]]:
    decisions = load_adrs(adr_dirs)
    for d in decisions:
        for r in d.rules:
            compile_rule(r)  # fail fast with decision/rule in the message, before any scanning
        for sel in d.scope:
            try:
                check_selector(sel)
            except SelectorError as exc:
                raise AdrError(f"{d.path}: {d.id} scope: {exc}") from exc
    graph, warnings = scan(src_roots, excludes, out_dir)
    return graph, decisions, warnings


def _read_lines(path: str) -> list[str] | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()
    except OSError:
        return None


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="adrgraph", description="Enforce ADRs against a knowledge graph of your code.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp):
        sp.add_argument("--adr", action="append", help="ADR directory (repeatable; default docs/adr)")
        sp.add_argument("--src", action="append", help="source root (repeatable; default .)")
        sp.add_argument("--exclude", action="append", default=[], help="extra exclude name or glob (repeatable)")
        sp.add_argument("--out", default=OUT, help=f"where Graphify writes its graph and cache (default {OUT})")

    common(sub.add_parser("build", help="build the code graph and report its size"))
    c = sub.add_parser("check", help="evaluate ADR rules against the code")
    common(c)
    c.add_argument("--format", choices=["text", "json"], default="text")
    c.add_argument("--baseline", default=BASELINE)
    c.add_argument("--write-baseline", action="store_true", help="record current violations as the baseline")
    c.add_argument("--trails", action="store_true", help="with --format json: include the provenance trail per finding")
    rp = sub.add_parser("report", help="write a self-contained HTML report")
    common(rp)
    rp.add_argument("-o", "--output", default=".adrgraph/report.html")
    rp.add_argument("--baseline", default=BASELINE)
    a = sub.add_parser("audit", help="check the ADRs against each other")
    common(a)
    a.add_argument("--format", choices=["text", "json"], default="text")
    a.add_argument("--strict", action="store_true", help="treat warnings as errors")
    e = sub.add_parser("explain", help="show the provenance trail behind a finding")
    common(e)
    e.add_argument("target", help="path:line, or ADR-ID/rule-id")
    e.add_argument("decision", nargs="?", help="restrict path:line to one decision id")
    e.add_argument("--format", choices=["text", "json"], default="text")
    e.add_argument("--baseline", default=BASELINE)
    s = sub.add_parser("suggest", help="propose rules for invariants the code already keeps")
    common(s)
    s.add_argument("--min", type=int, default=2, help="minimum backing edges or classes (default 2)")
    s.add_argument("--all", action="store_true", help="include candidates an existing rule already covers")
    s.add_argument("--write", action="store_true", help="write each candidate as a proposed ADR in the first --adr dir")
    return p


def _select_findings(findings, target: str, decision: str | None):
    """path:line [decision] or ADR-ID/rule-id."""
    if "/" in target and ":" not in target.rsplit("/", 1)[-1] and not target.endswith(".py"):
        did, _, rid = target.partition("/")
        matched = [f for f in findings if f.decision == did and f.rule == rid]
        if matched:
            return matched
    path, _, line = target.rpartition(":")
    if not line.isdigit():
        return []
    matched = [f for f in findings if f.path == path and f.line == int(line)]
    return [f for f in matched if decision is None or f.decision == decision]


def _colour(text: str, out) -> str:
    """Red for the violates line and the highlighted source line, only on a TTY."""
    if not getattr(out, "isatty", lambda: False)():
        return text
    lines = []
    for line in text.splitlines():
        if line.startswith("violates  ") or "      ← " in line:
            line = f"\x1b[31m{line}\x1b[0m"
        lines.append(line)
    return "\n".join(lines) + "\n"


def _print_check(result, out) -> None:
    for f in result.findings:
        print(f"{f.severity:<9} {f.path}:{f.line}  {f.decision}/{f.rule}  {f.message}", file=out)
    if result.findings:
        print(file=out)
    m = result.metrics
    print(f"overall compliance: {pct(m.overall)}", file=out)
    for adr, value in m.per_adr.items():
        rules = [k for k in m.per_rule if k.startswith(adr + "/")]
        violations = sum(m.per_rule[k].violations for k in rules)
        print(f"{adr}: {pct(value)} ({len(rules)} rules, {violations} violation{'s' if violations != 1 else ''})", file=out)
    print(f"baseline: {m.fixed} fixed, {m.new} new", file=out)


def _check_json(result, trails=None) -> dict:
    m = result.metrics
    findings = [asdict(f) for f in result.findings]
    if trails is not None:
        for f, t in zip(findings, trails):
            f["trail"] = trail_dict(t)
    return {"findings": findings,
            "metrics": {"overall": m.overall, "per_adr": m.per_adr,
                        "per_rule": {k: asdict(v) for k, v in m.per_rule.items()},
                        "fixed": m.fixed, "new": m.new},
            "failed": result.failed}


def _run(args, out, err) -> int:
    excludes = DEFAULT_EXCLUDES + tuple(args.exclude)
    graph, decisions, warnings = build(args.adr or ["docs/adr"], args.src or ["."], excludes, args.out)
    for w in warnings:
        print(f"warning: {w}", file=err)

    def trails_for(result, findings):
        binds = decision_binds(graph, decisions)
        return [build_trail(graph, decisions, f, result.findings, args.baseline, _read_lines, binds) for f in findings]

    if args.command == "build":
        print(f"built {args.out}: {graph.count('Unit')} units, {graph.count('Symbol')} symbols, {len(graph.edges)} edges, "
              f"{len(decisions)} decisions, {sum(len(d.rules) for d in decisions)} rules", file=out)
        return 0
    if args.command == "explain":
        result = run_check(graph, decisions, load_baseline(args.baseline))
        matched = _select_findings(result.findings, args.target, args.decision)
        if not matched:
            print(f"no finding at {args.target}", file=err)
            return 1
        trails = trails_for(result, matched)
        if args.format == "json":
            print(json.dumps([trail_dict(t) for t in trails], indent=2), file=out)
        else:
            for t in trails:
                print(_colour(render_text(t), out), file=out)
        return 0
    if args.command == "check":
        result = run_check(graph, decisions, load_baseline(args.baseline))
        if args.write_baseline:
            save_baseline(args.baseline, result.current)
            print(f"wrote {args.baseline} ({len(result.current)} violations)", file=out)
            return 0
        if args.format == "json":
            trails = trails_for(result, result.findings) if args.trails else None
            print(json.dumps(_check_json(result, trails), indent=2), file=out)
        else:
            _print_check(result, out)
        return 1 if result.failed else 0
    if args.command == "report":
        result = run_check(graph, decisions, load_baseline(args.baseline))
        trails = trails_for(result, result.findings)
        os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(render_html(trails, decisions, result.metrics, decision_binds(graph, decisions)))
        print(f"wrote {args.output} ({len(trails)} findings)", file=out)
        return 0
    if args.command == "suggest":
        cands = suggest(graph, decisions, args.min, args.all)
        if not cands:
            print("no new candidates", file=out)
        elif args.write:
            adr_dir = (args.adr or ["docs/adr"])[0]
            number = max([int(d.id.rsplit("-", 1)[-1]) for d in decisions if d.id.rsplit("-", 1)[-1].isdigit()], default=0)
            for c in cands:
                number += 1
                print(f"wrote {write_draft(c, adr_dir, number)}", file=out)
        else:
            for c in cands:
                print(f"# {c.title}  (strength {c.strength})\n{rule_yaml(c)}", file=out)
        return 0
    findings = run_audit(graph, decisions, datetime.date.today(), strict=args.strict)
    if args.format == "json":
        print(json.dumps([asdict(f) for f in findings], indent=2), file=out)
    else:
        for f in findings:
            print(f"{f.severity:<9} {f.check:<13} {f.decision}/{f.rule}  {f.message}", file=out)
    return 1 if any(f.severity == "error" for f in findings) else 0


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "check" and args.trails and args.format != "json":
        parser.error("--trails requires --format json")
    try:
        return _run(args, sys.stdout, sys.stderr)
    except (AdrError, RuleError, SelectorError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
