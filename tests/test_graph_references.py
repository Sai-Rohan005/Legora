"""Reference formats and graph build order use real parser/graph-builder logic offline."""

from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from db.graph_builders.references import articles, reference_target, sections
from db.parsers.constitution.legal_models import Reference
from scripts.repair_references import reference_groups, repair_references
from scripts.ingest import ParsedStatute


@pytest.mark.parametrize("value,kind,expected", [
    ({"target_section": "303", "reference_type": "section"}, "section", "303"),
    (SimpleNamespace(section_no="35"), "section", "35"),
    (Reference("ARTICLE", "21A"), "article", "21A"),
    (Reference("CLAUSE", "2"), "article", None),
    (Reference("PART", "III"), "article", None),
    ({"target_section": "1; DELETE n"}, "section", None),
])
def test_reference_formats_are_normalized_without_guessing_other_kinds(value: object, kind: str, expected: str | None) -> None:
    """Clause/part references cannot accidentally become article links."""
    assert reference_target(value, kind) == expected


class MemoryGraph:
    """Model MERGE's existing-endpoint requirement at the storage boundary."""

    def __init__(self) -> None:
        """Track only identity/edge persistence; parsing/building remains real."""
        self.nodes: set[str] = set()
        self.edges: set[tuple[str, str, str]] = set()

    def merge_node(self, label: str, node_id: str, properties: dict) -> None:
        """Record a real graph-builder node."""
        self.nodes.add(node_id)

    def merge_relationship(self, source_id: str, target_id: str, relation: str, properties: dict | None = None) -> None:
        """Reject a forward reference if it was attempted before the target was created."""
        assert source_id in self.nodes and target_id in self.nodes
        self.edges.add((source_id, target_id, relation))


@pytest.mark.parametrize("name,prefix", [("bns", "BNS"), ("bnss", "BNSS"), ("bsa", "BSA"), ("constitution", "Constitution")])
def test_forward_references_are_written_after_all_target_nodes_exist(name: str, prefix: str, statute_text: dict[str, str]) -> None:
    """All four builders consume their actual parser formats in a second pass."""
    document = getattr(import_module(f"db.parsers.{name}.{name}_parser"), prefix + "Parser")().parse(statute_text[name])
    provisions = articles(document) if name == "constitution" else sections(document)
    kind = "article" if name == "constitution" else "section"
    source, target = provisions[0], provisions[1]
    target_number = getattr(target, kind + "_no")
    source.references = [Reference("ARTICLE", target_number)] if kind == "article" else [{"target_section": target_number, "reference_type": "section"}]
    graph = MemoryGraph()
    builder = getattr(import_module(f"db.graph_builders.{name}_graph_builder"), prefix + "GraphBuilder")
    builder(graph).build(document)
    code = "CONST" if kind == "article" else prefix
    expected = (f"{code}-{getattr(source, kind + '_no')}", f"{code}-{target_number}", "REFERENCES")
    assert expected in graph.edges
    groups = reference_groups([ParsedStatute(name, document, [])])
    assert any(group["source_id"] == expected[0] and expected[1] in group["targets"] for group in groups)


def test_repair_merges_only_existing_text_matching_sources_and_is_idempotent() -> None:
    """Repair does not re-embed, clear the graph or synthesize absent provisions."""
    graph = Mock()
    groups = [{"source_id": "BNS-1", "source_text": "Source text", "targets": ["BNS-2", "BNS-999"]}]
    graph.run_query.side_effect = [[{"count": 0}], [{"count": 1}], [{"count": 1}], [{"count": 1}]]
    report = repair_references(graph, groups)
    assert report["references_added"] == 1 and report["requested_targets"] == 2
    query, parameters = graph.run_query.call_args_list[2].args
    assert "source.text = entry.source_text" in query
    assert "MATCH (target {id: target_id})" in query and "MERGE (source)-[:REFERENCES]->(target)" in query
    assert parameters["groups"] == groups
    graph.run_query.side_effect = [[{"count": 1}], [{"count": 1}], [{"count": 1}], [{"count": 1}]]
    assert repair_references(graph, groups)["references_added"] == 0
