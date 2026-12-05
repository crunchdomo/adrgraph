# adrgraph

Architecture decision records are prose. Code is structure. Nothing checks one against the other, so codebases drift from their ADRs silently. adrgraph gets a graph of your code and Terraform from [Graphify](https://github.com/safishamsi/graphify), reads the rules each ADR declares, and checks every rule against every node of that graph. It fails CI when code breaks a decision, and it checks the ADRs against each other for contradictions and rot.

No server, no database and no model. Graphify parses the code with tree-sitter; adrgraph loads the result into memory on every run. Graphify also guesses some edges and tags them `INFERRED`. Those never reach a rule: a verdict comes from parsed edges only.

## Install

```bash
pipx install git+https://github.com/crunchdomo/adrgraph
```

Python 3.11 or later. Graphify is installed with it and covers the languages its tree-sitter extractors cover; the tests here exercise Python and Terraform (HCL). Read [What a rule can miss](#what-a-rule-can-miss) before you trust a green check.

## An ADR with rules

ADRs are markdown files in `docs/adr/` with YAML frontmatter. The prose stays yours. The `rules` list is what adrgraph enforces; the other keys put the decision into the graph even when it has no rules.

```markdown
---
id: ADR-0003
title: All gateway access goes through the contract layer
status: accepted            # proposed | accepted | superseded | deprecated
owner: platform
date: 2026-11-05
review_date: 2027-05-01
supersedes: [ADR-0001]      # optional
depends_on: [ADR-0002]      # optional: this decision assumes those hold
conflicts_with: []          # optional: declared conflicts (audit flags both accepted)
scope:                      # optional: the code this decision governs, rules or not
  - { path: "src/contracts/**" }
rules:
  - id: gateway-only-via-contracts
    description: Only the contracts package may import the gateway client.
    severity: error          # error (default) | warn
    only:
      from: { path: "src/contracts/**" }
      to:   { path: "src/gateway/client.py" }
      via:  IMPORTS
  - id: every-bucket-has-policy
    must:
      every: { kind: resource, name: "aws_s3_bucket.*" }
      has:   { kind: resource, name: "aws_s3_bucket_policy.*" }
      via:   REFERENCES
      direction: in
  - id: insights-subclass-base
    must:
      every:  { path: "src/insights/**", kind: class }
      except: [{ name: "_*" }]            # drop private helpers from the subject set
      has:    { name: "*PitWallWindow" }
      via:    INHERITS
  - id: no-handler-calls-db
    never:
      from: { path: "src/handlers/**", kind: function }
      to:   { path: "src/db/**" }
      via:  CALLS
      transitive: true
---

## Context
...
```

### Rule shapes

| Shape | Reads as | Violation |
|-------|----------|-----------|
| `only` | only `from` may reach `to` via `via` | a node outside `from` with an edge (or path, if `transitive`) into `to` |
| `never` | `from` never reaches `to` via `via` | a `from` node with an edge or path into `to` |
| `must` | every `every` has a `via` edge to (or from, with `direction: in`) some `has` | an `every` node with no such edge |

Every shape takes an optional `except` list of selectors removed from the subject set (`from` or `every`). Transitive rules follow paths up to 10 edges long. Transitive `only` ignores paths that pass through `from`, so a layering rule does not flag everything upstream of the layer it protects.

### Selectors

A selector picks graph nodes. Keys are ANDed: `path` (glob, `**` allowed), `kind` (`unit` for any file or external module, or `file`, `external`, `class`, `function`, `resource`, `symbol`) and `name` (glob over a symbol's own name, a file's dotted path, or an external module's name). Methods are `function`. An unknown key is an error.

## The graph

Nodes are files, external modules, and the symbols inside files. Edges are `IMPORTS` (file to file or file to external module), `CALLS`, `INHERITS`, `REFERENCES` and `CONTAINS`. A file's id is its path, and a symbol's is `path::Qualified.name`, so findings read as places in your code. `adrgraph/graph.py` is the only module that knows Graphify's format.

### What a rule can miss

A rule is only as complete as the edges Graphify parses. Measured on Graphify 0.9.126 with Python:

- a call on a freshly built object (`Contract().send()`) gives no `CALLS` edge;
- a call at module level, outside any function, gives no `CALLS` edge;
- a plain `import x` inside a function body gives no `IMPORTS` edge (`from x import y` there does);
- `import a.b` is recorded as a module named `a_b`, so write `name: "a*"` to match a package.

A transitive `never` rule can pass on code that breaks it through one of these. Direct import rules at file level are the dependable case.

## Commands

```bash
adrgraph check                        # build the graph, evaluate rules, exit 1 on violations
adrgraph audit                        # ADR-level checks
adrgraph explain src/x.py:9           # why is there a finding here? the full provenance trail
adrgraph explain ADR-0004/my-rule     # every finding of one rule
adrgraph report                       # .adrgraph/report.html: every finding as a trail, every ADR with what it binds
adrgraph check --format json --trails # machine-readable findings with their trails
adrgraph suggest                      # rules for invariants the code already keeps; --write drafts them as proposed ADRs
adrgraph build                        # just build the graph and print its size
```

`--adr` and `--src` repeat. `--exclude` drops a directory name, path or glob from the graph, on top of what Graphify already skips, such as anything in `.gitignore`. `--out` moves Graphify's graph and cache, which default to `.adrgraph/graphify-out/`; keep that out of git. `--format json` on `check` and `audit`.

Rules on `proposed` decisions run as warnings. Rules on `superseded` or `deprecated` decisions are skipped by `check` and reported by `audit` if they would still fire.

### Findings and provenance

```
error     src/other/x.py:1   ADR-0003/gateway-only-via-contracts  reaches src/gateway/client.py
warn      src/handlers/h.py:10  ADR-0003/no-handler-calls-db  reaches src/db/q.py::run via src/db/q.py::run
```

Import violations point at the import line. Transitive violations print the shortest path. JSON output carries `path_nodes`.

Every finding has a **trail**: decision → rule → violating node (with the source lines) → the edge or path that broke the rule → which other ADRs govern the same code and whether the finding is baselined. `explain` prints it:

```
ADR-0004  Use PySide6 for menus and insights            docs/adr/0004-use-pyside6-for-menus-and-insights.md
  Decision: "PySide6 for the menu and insight windows; the replay itself stays on Arcade."
  rule pyside-only-in-ui   only {'path': 'src/gui/**'} may reach {'kind': 'unit', 'name': 'PySide6*'} via IMPORTS   [error]

violates  src/services/stream.py:9   (outside the from set and not excepted)
   6 │ import json
   7 │ import threading
   8 │ import time
   9 │ from PySide6.QtCore import QThread, Signal      ← IMPORTS → PySide6_QtCore (external)
  10 │

baselined  yes  (.adrgraph/baseline.json)
```

`report` writes the same trails for every finding into one HTML page, plus a section per ADR listing the code it binds to.

### Audit checks

Orphan rule (a selector matches nothing), stale rule (a superseded decision's rule still fires), dangling supersession, overdue review, inferred contradiction (a `must` no `never`/`only` lets it satisfy), unmet dependency, declared conflict between two accepted decisions, empty scope. `dangling`, `contradiction`, `dependency` and `declared_conflict` fail; the rest warn unless `--strict`.

### Adopting on an existing codebase

```bash
adrgraph check --write-baseline     # records current violations in .adrgraph/baseline.json
git add .adrgraph/baseline.json
```

From then on `check` reports baselined violations without failing, flags new ones, and reports fixed ones. Rewrite the baseline when you want to ratchet it down.

### Starting with no ADRs

```bash
adrgraph suggest            # candidate rules, strongest first, as ready-to-paste YAML
adrgraph suggest --write    # one proposed ADR per candidate in docs/adr/, prose left as TODOs
```

`suggest` mines three patterns: an external package imported from only one file or directory becomes an `only` rule over IMPORTS (standard-library packages are ignored); a directory whose classes mostly share a base class becomes a `must` rule over INHERITS, with the non-conforming classes listed under `except`; and a Terraform resource type whose every instance is referenced by another type (every bucket has a policy) becomes a `must` rule over REFERENCES. Every candidate is evaluated against the graph before it is printed, so each one holds today; a convention the code already breaks is never proposed. `--min N` sets the floor on backing edges or classes (default 2), and candidates an existing rule already covers (same shape, same target) are hidden unless you pass `--all`. On a repo that already has ADRs it is a way to find what nobody wrote down.

### Local only, no CI

```bash
mkdir -p .githooks && printf '#!/usr/bin/env bash\nset -e\nadrgraph check\nadrgraph audit\n' > .githooks/pre-push
chmod +x .githooks/pre-push && git config core.hooksPath .githooks
```

Pin `adrgraph==<version>` in your dev requirements so everyone builds the same graph.

### Metrics

`check` ends with per-ADR and overall compliance (1 minus violations over bound nodes) and the number of violations fixed and new against the baseline. Bound nodes are the population a rule is measured against: the `from` set for `never`, the `every` set for `must`, and for `only` every node that reaches `to`, all minus `except`. A rule with an empty population reports `n/a`, never 100%.

## GitHub Action

```yaml
- uses: <owner>/adrgraph@v1
  with:
    adr: docs/adr
    src: .
```

## History

Until 0.5 the graph came from srcgraph, a sibling project that is now archived. Moving to Graphify removed the `cypher` rule shape, `kind: ast` selectors, and the `query` and `serve` commands; an ADR that still declares a `cypher` rule is rejected with an error. The reasons and the trade are in `docs/adr/0006-graphify-is-the-code-graph.md`, which this repository enforces on itself.
