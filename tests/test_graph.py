"""The Graphify boundary: what `scan` loads from a real run, and what `from_graphify` refuses to load."""
import shutil

import pytest
from adrgraph.graph import Edge, Graph, Node, SelectorError, from_graphify, scan


@pytest.fixture(scope="module")
def pyrepo(tmp_path_factory):
    root = tmp_path_factory.mktemp("repo")
    shutil.copytree("tests/fixtures/pyrepo", root / "r")
    graph, _ = scan([str(root / "r")], out_dir=str(root / "out"))
    return graph, str(root / "r")


def test_scan_gives_readable_ids_and_directed_edges(pyrepo):
    graph, r = pyrepo
    assert graph.nodes[f"{r}/src/db/q.py"].kind == "file"
    run = graph.nodes[f"{r}/src/db/q.py::run"]
    assert (run.kind, run.name, run.line) == ("function", "run", 1)
    assert graph.nodes[f"{r}/src/contracts/c.py::Contract"].kind == "class"
    assert graph.nodes[f"{r}/src/contracts/c.py::Contract.send"].kind == "function"
    assert graph.nodes["logging"].kind == "external"
    assert Edge("CALLS", f"{r}/src/handlers/h.py::leak", f"{r}/src/db/q.py::run", 10) in graph.edges
    assert Edge("IMPORTS", f"{r}/src/other/x.py", f"{r}/src/gateway/client.py", 1) in graph.edges
    assert not graph.out(f"{r}/src/db/q.py::run", {"CALLS"})   # direction kept: run() calls nothing


def test_imports_are_lifted_to_files_and_guessed_edges_are_dropped():
    data = {"nodes": [{"id": "a", "label": "a.py", "source_file": "a.py"},
                      {"id": "b", "label": "b.py", "source_file": "b.py"},
                      {"id": "b_f", "label": "f()", "source_file": "b.py", "source_location": "L3", "_callable": True},
                      {"id": "a_g", "label": "g()", "source_file": "a.py", "source_location": "L2", "_callable": True}],
            "edges": [{"source": "b", "target": "b_f", "relation": "contains", "confidence": "EXTRACTED"},
                      {"source": "a", "target": "a_g", "relation": "contains", "confidence": "EXTRACTED"},
                      {"source": "a", "target": "b_f", "relation": "imports", "confidence": "EXTRACTED", "source_location": "L1"},
                      {"source": "a_g", "target": "b_f", "relation": "calls", "confidence": "INFERRED", "source_location": "L2"},
                      {"source": "a_g", "target": "b_f", "relation": "semantically_similar_to", "confidence": "EXTRACTED"}]}
    nodes, edges = from_graphify(data)
    assert {n.id for n in nodes} == {"a.py", "b.py", "b.py::f", "a.py::g"}
    assert [e for e in edges if e.label != "CONTAINS"] == [Edge("IMPORTS", "a.py", "b.py", 1)]


def test_an_unknown_graph_format_is_an_error_not_an_empty_graph():
    with pytest.raises(RuntimeError, match="nodes"):
        from_graphify({"links": []})


def test_selectors():
    g = Graph([Node("src/a.py", "src.a", "file", "src/a.py"), Node("requests", "requests", "external"),
               Node("src/a.py::K", "K", "class", "src/a.py", 3)])
    ids = lambda sel, ex=(): [n.id for n in g.match(sel, ex)]
    assert ids({"path": "src/**"}) == ["src/a.py", "src/a.py::K"]
    assert ids({"kind": "unit"}) == ["requests", "src/a.py"]
    assert ids({"path": "src/**"}, [{"kind": "class"}]) == ["src/a.py"]
    assert ids({"name": "req*"}) == ["requests"]
    with pytest.raises(SelectorError, match="nmae"):
        g.match({"nmae": "x"})
