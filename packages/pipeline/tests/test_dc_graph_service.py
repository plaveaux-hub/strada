"""
test_dc_graph_service.py — Tests for ARCH-01: NetworkX DC-DC graph engine.

Covers:
  - build_dc_graph loads only validated edges
  - Bidirectional edges stored as two directed edges
  - get_downstream / get_upstream traversal with depth control
  - get_subgraph combines both directions, respects max_relations cap
  - shortest_path returns correct path or None
  - has_cycle detects cycles, clean DAG returns False
  - to_dc_neighbors() backward compat with legacy dict format
  - empty_dc_graph() sentinel
  - _build_dc_subgraph in passage_enrichment delegates to DCGraph
  - Legacy fallback when dc_graph is None

14 tests. Fully offline — in-memory SQLite, no LLM.
"""

from sqlalchemy import create_engine
from sqlalchemy.orm import Session


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_engine():
    from core.models import Base
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine


def _add_edge(db, src, tgt, rel="feeds", weight=3,
              direction="unidirectional", status="validated"):
    from core.models import DCDOMEdge
    db.add(DCDOMEdge(
        source_dc_id=src, target_dc_id=tgt,
        relation_type=rel, weight=weight,
        direction=direction, status=status,
    ))


# ---------------------------------------------------------------------------
# Tests: build_dc_graph
# ---------------------------------------------------------------------------

class TestBuildDcGraph:

    def test_only_validated_edges_loaded(self):
        engine = _make_engine()
        with Session(engine) as db:
            _add_edge(db, "DC-A", "DC-B", status="validated")
            _add_edge(db, "DC-C", "DC-D", status="proposed")
            _add_edge(db, "DC-E", "DC-F", status="rejected")
            db.commit()

            from core.pipeline.dc_graph_service import build_dc_graph
            g = build_dc_graph(db)

        assert g.edge_count == 1          # only DC-A → DC-B
        assert g.node_count == 2

    def test_bidirectional_stored_as_two_edges(self):
        engine = _make_engine()
        with Session(engine) as db:
            _add_edge(db, "DC-A", "DC-B", direction="bidirectional")
            db.commit()
            from core.pipeline.dc_graph_service import build_dc_graph
            g = build_dc_graph(db)
        # Two directed edges: A→B and B→A
        assert g.edge_count == 2

    def test_empty_db_returns_empty_graph(self):
        engine = _make_engine()
        with Session(engine) as db:
            from core.pipeline.dc_graph_service import build_dc_graph
            g = build_dc_graph(db)
        assert g.node_count == 0
        assert g.edge_count == 0

    def test_repr_contains_node_edge_counts(self):
        engine = _make_engine()
        with Session(engine) as db:
            _add_edge(db, "DC-A", "DC-B")
            db.commit()
            from core.pipeline.dc_graph_service import build_dc_graph
            g = build_dc_graph(db)
        assert "nodes=2" in repr(g)
        assert "edges=1" in repr(g)


# ---------------------------------------------------------------------------
# Tests: get_downstream / get_upstream
# ---------------------------------------------------------------------------

class TestTraversal:

    def _graph_from_edges(self, edges):
        """Build a DCGraph directly from a list of (src, tgt, rel, weight, dir) tuples."""
        import networkx as nx
        from core.pipeline.dc_graph_service import DCGraph
        G = nx.DiGraph()
        for src, tgt, rel, weight, direction in edges:
            G.add_edge(src, tgt, relation_type=rel, weight=weight, direction=direction)
            if direction == "bidirectional":
                G.add_edge(tgt, src, relation_type=rel, weight=weight, direction="bidirectional")
        return DCGraph(_graph=G)

    def test_get_downstream_direct(self):
        g = self._graph_from_edges([("DC-DQ", "DC-Analytics", "feeds", 4, "unidirectional")])
        result = g.get_downstream("DC-DQ", depth=1)
        assert len(result) == 1
        assert result[0]["from_dc"] == "DC-DQ"
        assert result[0]["to_dc"] == "DC-Analytics"
        assert result[0]["direction"] == "downstream"
        assert result[0]["weight"] == 4

    def test_get_downstream_depth2(self):
        g = self._graph_from_edges([
            ("DC-DQ",        "DC-Analytics", "feeds",      4, "unidirectional"),
            ("DC-Analytics", "DC-ML",        "depends_on", 3, "unidirectional"),
        ])
        result = g.get_downstream("DC-DQ", depth=2)
        targets = {r["to_dc"] for r in result}
        assert "DC-Analytics" in targets
        assert "DC-ML" in targets

    def test_get_downstream_depth1_stops_early(self):
        g = self._graph_from_edges([
            ("DC-DQ",        "DC-Analytics", "feeds",      4, "unidirectional"),
            ("DC-Analytics", "DC-ML",        "depends_on", 3, "unidirectional"),
        ])
        result = g.get_downstream("DC-DQ", depth=1)
        targets = {r["to_dc"] for r in result}
        assert "DC-Analytics" in targets
        assert "DC-ML" not in targets   # beyond depth=1

    def test_get_upstream_detects_feeder(self):
        g = self._graph_from_edges([
            ("DC-Gov", "DC-DQ", "conditions", 3, "unidirectional"),
        ])
        result = g.get_upstream("DC-DQ", depth=1)
        assert len(result) == 1
        assert result[0]["from_dc"] == "DC-Gov"
        assert result[0]["direction"] == "upstream"

    def test_unknown_dc_returns_empty(self):
        g = self._graph_from_edges([("DC-A", "DC-B", "feeds", 3, "unidirectional")])
        assert g.get_downstream("DC-UNKNOWN", depth=2) == []
        assert g.get_upstream("DC-UNKNOWN", depth=2) == []


# ---------------------------------------------------------------------------
# Tests: get_subgraph
# ---------------------------------------------------------------------------

class TestGetSubgraph:

    def _graph(self):
        import networkx as nx
        from core.pipeline.dc_graph_service import DCGraph
        G = nx.DiGraph()
        G.add_edge("DC-Gov", "DC-DQ",        relation_type="conditions", weight=4, direction="unidirectional")
        G.add_edge("DC-DQ",  "DC-Analytics", relation_type="feeds",      weight=3, direction="unidirectional")
        G.add_edge("DC-Analytics", "DC-ML",  relation_type="depends_on", weight=2, direction="unidirectional")
        return DCGraph(_graph=G)

    def test_subgraph_includes_upstream_and_downstream(self):
        g = self._graph()
        rels = g.get_subgraph(["DC-DQ"], depth=2)
        directions = {r["direction"] for r in rels}
        assert "downstream" in directions
        assert "upstream" in directions

    def test_subgraph_capped_at_max_relations(self):
        import networkx as nx
        from core.pipeline.dc_graph_service import DCGraph
        G = nx.DiGraph()
        for i in range(30):
            G.add_edge("DC-Center", f"DC-T{i}", relation_type="feeds", weight=2, direction="unidirectional")
        g = DCGraph(_graph=G)
        rels = g.get_subgraph(["DC-Center"], depth=1, max_relations=10)
        assert len(rels) <= 10

    def test_empty_center_ids_returns_empty(self):
        g = self._graph()
        assert g.get_subgraph([], depth=2) == []


# ---------------------------------------------------------------------------
# Tests: shortest_path / has_cycle
# ---------------------------------------------------------------------------

class TestGraphAlgorithms:

    def _graph(self):
        import networkx as nx
        from core.pipeline.dc_graph_service import DCGraph
        G = nx.DiGraph()
        G.add_edge("DC-A", "DC-B", relation_type="feeds",      weight=3, direction="unidirectional")
        G.add_edge("DC-B", "DC-C", relation_type="depends_on", weight=2, direction="unidirectional")
        return DCGraph(_graph=G)

    def test_shortest_path_found(self):
        g = self._graph()
        path = g.shortest_path("DC-A", "DC-C")
        assert path == ["DC-A", "DC-B", "DC-C"]

    def test_shortest_path_no_path_returns_none(self):
        g = self._graph()
        assert g.shortest_path("DC-C", "DC-A") is None   # no reverse path

    def test_shortest_path_unknown_node_returns_none(self):
        g = self._graph()
        assert g.shortest_path("DC-A", "DC-UNKNOWN") is None

    def test_has_cycle_clean_dag(self):
        g = self._graph()
        assert g.has_cycle() is False

    def test_has_cycle_with_cycle(self):
        import networkx as nx
        from core.pipeline.dc_graph_service import DCGraph
        G = nx.DiGraph()
        G.add_edge("DC-A", "DC-B", relation_type="feeds",      weight=3, direction="unidirectional")
        G.add_edge("DC-B", "DC-A", relation_type="depends_on", weight=2, direction="unidirectional")
        g = DCGraph(_graph=G)
        assert g.has_cycle() is True


# ---------------------------------------------------------------------------
# Tests: to_dc_neighbors backward compat
# ---------------------------------------------------------------------------

class TestBackwardCompat:

    def test_to_dc_neighbors_format(self):
        import networkx as nx
        from core.pipeline.dc_graph_service import DCGraph
        G = nx.DiGraph()
        G.add_edge("DC-A", "DC-B", relation_type="feeds", weight=4, direction="unidirectional")
        g = DCGraph(_graph=G)
        d = g.to_dc_neighbors()
        assert "DC-A" in d
        assert d["DC-A"][0]["target_dc_id"] == "DC-B"
        assert d["DC-A"][0]["relation_type"] == "feeds"
        assert d["DC-A"][0]["weight"] == 4

    def test_to_dc_neighbors_bidirectional_adds_reverse(self):
        import networkx as nx
        from core.pipeline.dc_graph_service import DCGraph
        G = nx.DiGraph()
        G.add_edge("DC-A", "DC-B", relation_type="feeds", weight=3, direction="bidirectional")
        G.add_edge("DC-B", "DC-A", relation_type="feeds", weight=3, direction="bidirectional")
        g = DCGraph(_graph=G)
        d = g.to_dc_neighbors()
        assert "DC-A" in d
        assert "DC-B" in d


# ---------------------------------------------------------------------------
# Test: _build_dc_subgraph delegates to DCGraph when available
# ---------------------------------------------------------------------------

class TestPassageEnrichmentIntegration:

    def test_subgraph_uses_networkx_when_dc_graph_present(self):
        """_build_dc_subgraph must delegate to DCGraph.get_subgraph, not legacy dict."""
        import networkx as nx
        from core.pipeline.dc_graph_service import DCGraph
        from core.pipeline.passage_enrichment_service import (
            OUIndex, AnchorCandidate, _build_dc_subgraph,
        )

        G = nx.DiGraph()
        G.add_edge("DC-DQ", "DC-Analytics", relation_type="feeds", weight=4, direction="unidirectional")
        dc_graph = DCGraph(_graph=G)

        ou_index = OUIndex(
            ou_by_name={}, osu_by_name={},
            dc_mappings_by_ou={}, dom_dc_by_mapping={},
            dc_neighbors={},   # intentionally empty — must not be used
            dc_graph=dc_graph,
        )
        candidates = [AnchorCandidate(
            dom_dc_id="DC-DQ", dom_dc_label="DC-DQ",
            via_ou_name="", via_osu_name=None, confidence=0.9,
        )]
        result = _build_dc_subgraph(candidates, ou_index)
        assert len(result.relations) == 1
        assert result.relations[0]["from_dc"] == "DC-DQ"
        assert result.relations[0]["to_dc"] == "DC-Analytics"

    def test_subgraph_falls_back_to_dict_when_dc_graph_none(self):
        """Legacy flat-dict fallback works when dc_graph is None."""
        from core.pipeline.passage_enrichment_service import (
            OUIndex, AnchorCandidate, _build_dc_subgraph,
        )
        ou_index = OUIndex(
            ou_by_name={}, osu_by_name={},
            dc_mappings_by_ou={}, dom_dc_by_mapping={},
            dc_neighbors={
                "DC-DQ": [{"target_dc_id": "DC-X", "relation_type": "feeds",
                           "weight": 3, "direction": "unidirectional"}]
            },
            dc_graph=None,
        )
        candidates = [AnchorCandidate(
            dom_dc_id="DC-DQ", dom_dc_label="DC-DQ",
            via_ou_name="", via_osu_name=None, confidence=0.9,
        )]
        result = _build_dc_subgraph(candidates, ou_index)
        assert len(result.relations) == 1
        assert result.relations[0]["to_dc"] == "DC-X"


class TestOrientation:
    """An edge u → v means "v relies on u" (X-0, 26 Nov 2026): depends_on was read backwards."""

    def test_depends_on_points_from_what_is_needed(self):
        engine = _make_engine()
        with Session(engine) as db:
            # DQ depends_on Metadata: Data Quality relies on Metadata
            _add_edge(db, "DQ", "META", rel="depends_on")
            _add_edge(db, "META", "LINEAGE", rel="feeds")       # Lineage relies on Metadata
            db.commit()
            from core.pipeline.dc_graph_service import build_dc_graph
            g = build_dc_graph(db)
            assert [u["from_dc"] for u in g.get_upstream("DQ", depth=1)] == ["META"]
            assert sorted(d["to_dc"] for d in g.get_downstream("META", depth=1)) == ["DQ", "LINEAGE"]

    def test_substitution_is_not_a_dependency(self):
        engine = _make_engine()
        with Session(engine) as db:
            _add_edge(db, "A", "B", rel="substitutes")
            db.commit()
            from core.pipeline.dc_graph_service import build_dc_graph
            assert build_dc_graph(db).edge_count == 0
