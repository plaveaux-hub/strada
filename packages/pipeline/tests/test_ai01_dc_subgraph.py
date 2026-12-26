"""
Tests for AI-01 — DC subgraph injection into detection prompt.

Validates:
  - build_ou_index loads only validated DCDOMEdges
  - _build_dc_subgraph produces upstream + downstream relations
  - depth=2 traversal works correctly
  - build_passage_prompt_context section 7 formats relation_type and weight
  - detect_node_signals accepts ou_index parameter (signature)
  - Empty subgraph → no section 7 in prompt

10 tests. Fully offline — no LLM, no actual DB needed for most tests.
"""


from core.pipeline.passage_enrichment_service import (
    OUIndex,
    DCSubgraph,
    AnchorCandidate,
    PassageContext,
    _build_dc_subgraph,
    build_passage_prompt_context,
)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_index(edges: list) -> OUIndex:
    """Build an OUIndex with the given dc_neighbors edge list."""
    dc_neighbors: dict = {}
    for e in edges:
        src, tgt, rel, weight, direction = e
        dc_neighbors.setdefault(src, []).append({
            "target_dc_id":  tgt,
            "relation_type": rel,
            "weight":        weight,
            "direction":     direction,
        })
        if direction == "bidirectional":
            dc_neighbors.setdefault(tgt, []).append({
                "target_dc_id":  src,
                "relation_type": rel,
                "weight":        weight,
                "direction":     "bidirectional",
            })
    return OUIndex(
        ou_by_name={}, osu_by_name={},
        dc_mappings_by_ou={}, dom_dc_by_mapping={},
        dc_neighbors=dc_neighbors,
    )


def _make_candidate(dc_id: str) -> AnchorCandidate:
    return AnchorCandidate(
        dom_dc_id=dc_id, dom_dc_label=dc_id,
        via_ou_name="", via_osu_name=None, confidence=0.9,
    )


def _make_full_ctx(**kwargs) -> PassageContext:
    defaults = dict(
        context_before="", anchor_candidates=[],
        dc_subgraph=DCSubgraph([], []),
        ou_context="", anchor_context="", signal_hints=[],
        stakeholder_context="", transitivity_hints="",
    )
    defaults.update(kwargs)
    return PassageContext(**defaults)


# ── Tests: _build_dc_subgraph ─────────────────────────────────────────────────

class TestBuildDcSubgraph:
    def test_empty_candidates_returns_empty_subgraph(self):
        idx = _make_index([])
        result = _build_dc_subgraph([], idx)
        assert result.center_dc_ids == []
        assert result.relations == []

    def test_downstream_edge_detected(self):
        """DC-DQ feeds DC-Analytics → downstream relation detected."""
        idx = _make_index([
            ("DC-DQ", "DC-Analytics", "feeds", 4, "unidirectional"),
        ])
        candidates = [_make_candidate("DC-DQ")]
        result = _build_dc_subgraph(candidates, idx)

        assert "DC-DQ" in result.center_dc_ids
        assert len(result.relations) == 1
        rel = result.relations[0]
        assert rel["from_dc"]       == "DC-DQ"
        assert rel["to_dc"]         == "DC-Analytics"
        assert rel["relation_type"] == "feeds"
        assert rel["weight"]        == 4
        assert rel["direction"]     == "downstream"

    def test_upstream_edge_detected(self):
        """DC-Gov conditions DC-DQ → upstream relation when DQ is anchor."""
        idx = _make_index([
            ("DC-Gov", "DC-DQ", "conditions", 3, "unidirectional"),
        ])
        candidates = [_make_candidate("DC-DQ")]
        result = _build_dc_subgraph(candidates, idx)

        upstream = [r for r in result.relations if r["direction"] == "upstream"]
        assert len(upstream) == 1
        assert upstream[0]["from_dc"]       == "DC-Gov"
        assert upstream[0]["to_dc"]         == "DC-DQ"
        assert upstream[0]["relation_type"] == "conditions"

    def test_depth_2_traversal(self):
        """DC-DQ → DC-Analytics → DC-ML should be included (depth 2)."""
        idx = _make_index([
            ("DC-DQ",        "DC-Analytics", "feeds",      4, "unidirectional"),
            ("DC-Analytics", "DC-ML",        "depends_on", 3, "unidirectional"),
        ])
        candidates = [_make_candidate("DC-DQ")]
        result = _build_dc_subgraph(candidates, idx)

        dc_ids = {r["to_dc"] for r in result.relations}
        assert "DC-Analytics" in dc_ids
        assert "DC-ML" in dc_ids

    def test_bidirectional_edge_creates_two_entries(self):
        """Bidirectional edge → appears as downstream from both sides."""
        idx = _make_index([
            ("DC-DQ", "DC-MDM", "improves", 2, "bidirectional"),
        ])
        candidates = [_make_candidate("DC-DQ")]
        result = _build_dc_subgraph(candidates, idx)
        # Outgoing from DC-DQ
        assert any(r["from_dc"] == "DC-DQ" and r["to_dc"] == "DC-MDM"
                   for r in result.relations)

    def test_capped_at_20_relations(self):
        """Subgraph is capped at 20 relations regardless of graph size."""
        # Create 30 downstream targets
        edges = [("DC-Center", f"DC-Tgt-{i}", "feeds", 2, "unidirectional")
                 for i in range(30)]
        idx = _make_index(edges)
        candidates = [_make_candidate("DC-Center")]
        result = _build_dc_subgraph(candidates, idx)
        assert len(result.relations) <= 20

    def test_no_self_loops(self):
        """Edges from a center DC to itself should not appear."""
        idx = _make_index([
            ("DC-DQ", "DC-DQ", "feeds", 3, "unidirectional"),
        ])
        candidates = [_make_candidate("DC-DQ")]
        result = _build_dc_subgraph(candidates, idx)
        for r in result.relations:
            assert r["from_dc"] != r["to_dc"]


# ── Tests: build_passage_prompt_context section 7 ────────────────────────────

class TestPromptContextSection7:
    def test_section7_present_when_subgraph_populated(self):
        """Section 7 appears when subgraph has relations."""
        subgraph = DCSubgraph(
            center_dc_ids=["DC-DQ"],
            relations=[{
                "from_dc": "DC-DQ", "to_dc": "DC-Analytics",
                "relation_type": "feeds", "weight": 4, "direction": "downstream",
            }],
        )
        ctx = _make_full_ctx(dc_subgraph=subgraph)
        result = build_passage_prompt_context(
            {"content": "test", "context_before": "", "anchor_annotation": {}},
            ctx, [], [], "{}", "[]"
        )
        assert "DC dependency graph" in result
        assert "DC-DQ" in result
        assert "DC-Analytics" in result
        assert "feeds" in result

    def test_section7_absent_when_subgraph_empty(self):
        """Section 7 is omitted when no DC-DC edges exist."""
        ctx = _make_full_ctx(dc_subgraph=DCSubgraph([], []))
        result = build_passage_prompt_context(
            {"content": "test", "context_before": "", "anchor_annotation": {}},
            ctx, [], [], "{}", "[]"
        )
        assert "DC dependency graph" not in result

    def test_section7_shows_weight_label(self):
        """Weight is shown as human-readable label (critical/strong/moderate)."""
        subgraph = DCSubgraph(
            center_dc_ids=["DC-DQ"],
            relations=[{
                "from_dc": "DC-DQ", "to_dc": "DC-X",
                "relation_type": "depends_on", "weight": 5, "direction": "downstream",
            }],
        )
        ctx = _make_full_ctx(dc_subgraph=subgraph)
        result = build_passage_prompt_context(
            {"content": "test", "context_before": "", "anchor_annotation": {}},
            ctx, [], [], "{}", "[]"
        )
        assert "critical" in result.lower()

    def test_section7_upstream_downstream_labels(self):
        """Section 7 labels upstream and downstream sections clearly."""
        subgraph = DCSubgraph(
            center_dc_ids=["DC-DQ"],
            relations=[
                {"from_dc": "DC-DQ",  "to_dc": "DC-Down", "relation_type": "feeds",
                 "weight": 3, "direction": "downstream"},
                {"from_dc": "DC-Up",  "to_dc": "DC-DQ",   "relation_type": "conditions",
                 "weight": 4, "direction": "upstream"},
            ],
        )
        ctx = _make_full_ctx(dc_subgraph=subgraph)
        result = build_passage_prompt_context(
            {"content": "test", "context_before": "", "anchor_annotation": {}},
            ctx, [], [], "{}", "[]"
        )
        assert "Downstream" in result
        assert "Upstream" in result


# ── Test: detect_node_signals accepts ou_index ────────────────────────────────

class TestDetectNodeSignalsSignature:
    def test_ou_index_parameter_accepted(self):
        """detect_node_signals must accept ou_index kwarg without TypeError."""
        import inspect
        from core.pipeline.signal_service import detect_node_signals
        sig = inspect.signature(detect_node_signals)
        assert "ou_index" in sig.parameters, \
            "detect_node_signals must have ou_index parameter (AI-01)"


# ── Test: build_ou_index validated-only filter ────────────────────────────────

class TestBuildOuIndexValidatedOnly:
    def test_only_validated_edges_loaded(self):
        """build_ou_index must only load DCDOMEdge with status='validated'."""
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from core.models import Base, DCDOMEdge

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)

        with Session(engine) as db:
            # Add one validated, one proposed, one rejected edge
            db.add(DCDOMEdge(
                source_dc_id="DC-A", target_dc_id="DC-B",
                relation_type="feeds", weight=4, status="validated"
            ))
            db.add(DCDOMEdge(
                source_dc_id="DC-C", target_dc_id="DC-D",
                relation_type="feeds", weight=3, status="proposed"
            ))
            db.add(DCDOMEdge(
                source_dc_id="DC-E", target_dc_id="DC-F",
                relation_type="feeds", weight=2, status="rejected"
            ))
            db.commit()

            from core.pipeline.passage_enrichment_service import build_ou_index
            idx = build_ou_index(db, project_id=1)

            # Only validated edge (DC-A → DC-B) should be in dc_neighbors
            assert "DC-A" in idx.dc_neighbors
            assert any(e["target_dc_id"] == "DC-B"
                       for e in idx.dc_neighbors.get("DC-A", []))
            # Proposed and rejected must NOT appear
            assert "DC-C" not in idx.dc_neighbors
            assert "DC-E" not in idx.dc_neighbors
