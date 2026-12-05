---
id: ADR-0006
title: Graphify builds the code graph; adrgraph only judges it
status: accepted
owner: maintainers
date: 2026-12-05
review_date: 2027-06-05
supersedes: [ADR-0001, ADR-0002, ADR-0005]
scope:
  - { path: "adrgraph/graph.py" }
rules:
  - id: no-tree-sitter
    description: Parsing belongs to Graphify; adrgraph never imports a tree-sitter package.
    never:
      from: { path: "adrgraph/**" }
      to: { kind: unit, name: "tree_sitter*" }
      via: IMPORTS
  - id: graphify-is-run-not-imported
    description: Graphify is used through its command line, so nothing here depends on its internals.
    never:
      from: { path: "adrgraph/**" }
      to: { kind: unit, name: "graphify*" }
      via: IMPORTS
  - id: only-graph-starts-processes
    description: graph.py is the one module that runs Graphify, so it is the one module that starts a process.
    only:
      from: { path: "adrgraph/graph.py" }
      to: { kind: unit, name: "subprocess" }
      via: IMPORTS
---

## Context

adrgraph used to build its graph with srcgraph, a sibling project that parsed code with
tree-sitter into a two-tier graph in LadybugDB. [Graphify](https://github.com/safishamsi/graphify)
does the same parsing for far more languages and is maintained by other people. srcgraph was
archived on 2026-12-05.

## Decision

Graphify's code-only extraction (`graphify extract --code-only --no-cluster`, tree-sitter, no
model) is the only source of code facts. `adrgraph/graph.py` runs it, reads `graph.json`, and is
the only module that knows its format. Rules see parsed edges only: an edge Graphify tags
`INFERRED` is a guess and is dropped on load.

The graph is held in memory and rules are evaluated in Python. There is no database.

## Consequences

Given up with srcgraph: the `cypher` rule shape, `kind: ast` selectors, the syntax step of a
trail, the portability summary, and the `query` and `serve` commands.

A rule is only as complete as Graphify's edges. Measured on Graphify 0.9.126 with Python:

- a call on a freshly built object (`Contract().send()`) produces no CALLS edge;
- a call at module level, outside any function, produces no CALLS edge;
- a plain `import x` inside a function body produces no IMPORTS edge (`from x import y` there does);
- `import a.b` is recorded as a module named `a_b`, so match packages with `name: "a*"`.

A transitive `never` rule can therefore pass on code that breaks it through one of these. The
format of `graph.json` has changed between Graphify releases, so the dependency is pinned and
`tests/test_graph.py` runs the real tool against the fixture repo.
