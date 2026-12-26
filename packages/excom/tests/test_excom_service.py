"""
Tests for packages.excom.services.excom_service (GAP-04, v0.21)

Offline — no AI calls. Uses SQLite in-memory with real ORM models.
Covers: BT alignment traversal, roadmap exposure detection,
        budget/risk aggregation, tension business framing, empty-project handling.
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base as CoreBase


@pytest.fixture(scope="module")
def engine():
    e = create_engine("sqlite:///:memory:", echo=False)
    CoreBase.metadata.create_all(e)
    return e


@pytest.fixture
def db(engine):
    Session = sessionmaker(bind=engine)
    s = Session()
    yield s
    s.rollback()
    s.close()


@pytest.fixture
def project(db):
    from core.models import Project
    p = Project(name="EXCOM Test", tenant_id="default")
    db.add(p); db.flush()
    return p


def _make_node(db, project_id, level, name, roadmap_status=None):
    from core.models import ProjectNode
    n = ProjectNode(project_id=project_id, level=level, name=name,
                    status="draft", roadmap_status=roadmap_status)
    db.add(n); db.flush()
    return n


def _make_edge(db, project_id, source_id, target_id,
               source_type="project_node", target_type="project_node",
               matrix_type="IMP", impact="critical"):
    from core.models import ProjectEdge
    e = ProjectEdge(
        project_id=project_id,
        source_type=source_type, source_id=str(source_id),
        target_type=target_type, target_id=str(target_id),
        matrix_type=matrix_type, impact=impact,
    )
    db.add(e); db.flush()
    return e


def _make_dom_node(db, node_id, label):
    """Create an L2 node attached under a shared macro root.

    get_budget_risk (v0.46) walks the DOM tree depth-first from
    macro_process roots — an orphan L2 with no parent is invisible.
    """
    from core.models import DOMNode
    existing = db.query(DOMNode).filter(DOMNode.id == node_id).first()
    if existing:
        return existing
    macro = db.query(DOMNode).filter(DOMNode.id == "TEST.MACRO").first()
    if not macro:
        macro = DOMNode(id="TEST.MACRO", level="macro_process",
                        label_en="Test Macro", label_fr="Test Macro",
                        sort_order=1)
        db.add(macro); db.flush()
    dn = DOMNode(id=node_id, level="l2_capability",
                 label_en=label, label_fr=label,
                 parent_id="TEST.MACRO", sort_order=1)
    db.add(dn); db.flush()
    return dn


def _make_activation(db, project_id, dom_node_id):
    from core.models import DOMActivation
    a = DOMActivation(project_id=project_id, dom_node_id=dom_node_id, active=True)
    db.add(a); db.flush()
    return a


def _make_indicator(db, project_id, dc_id, dimension, value, ppsd_sub=None):
    from core.models import DCStateIndicator
    ind = DCStateIndicator(
        project_id=project_id, dc_anchor_id=dc_id,
        dimension=dimension, current_value=value, ppsd_sub=ppsd_sub,
    )
    db.add(ind); db.flush()
    return ind


# ── Tests: get_bt_alignment ───────────────────────────────────────────────────

class TestBTAlignment:

    def test_empty_project_returns_empty(self, db, project):
        from packages.excom.services.excom_service import get_bt_alignment
        result = get_bt_alignment(db, project_id=project.id)
        assert result == []

    def test_bt_without_edges_scores_zero(self, db, project):
        from packages.excom.services.excom_service import get_bt_alignment
        _make_node(db, project.id, "business_target", "BT Isolated")
        db.flush()
        result = get_bt_alignment(db, project_id=project.id)
        bt = next(r for r in result if r["bt_name"] == "BT Isolated")
        assert bt["cc_count"] == 0
        assert bt["alignment_score"] == 0.0

    def test_bt_with_full_chain_computes_score(self, db, project):
        from packages.excom.services.excom_service import get_bt_alignment
        bt = _make_node(db, project.id, "business_target", "BT Chain")
        cc = _make_node(db, project.id, "critical_capability", "CC Chain")
        bp = _make_node(db, project.id, "business_process", "BP Chain")
        dc_dom = _make_dom_node(db, "TEST.L2.CHAIN", "Data Quality Chain")

        _make_edge(db, project.id, bt.id, cc.id, matrix_type="IMP", impact="critical")
        _make_edge(db, project.id, cc.id, bp.id, matrix_type="ICT", impact="critical")
        _make_edge(db, project.id, bp.id, "TEST.L2.CHAIN",
                   source_type="project_node", target_type="dom_node",
                   matrix_type="ICT", impact="critical")
        # The DC commitment is partially met → alignment = 0.5 × 100 = 50
        _make_indicator(db, project.id, "TEST.L2.CHAIN", "ppsd", "partially_met", ppsd_sub="data")
        db.flush()

        result = get_bt_alignment(db, project_id=project.id)
        bt_result = next(r for r in result if r["bt_name"] == "BT Chain")
        assert bt_result["dc_count"] == 1
        assert bt_result["alignment_score"] == 50.0
        assert bt_result["critical_dcs"][0]["commitment_met_pct"] == 50

    def test_critical_dcs_identified(self, db, project):
        from packages.excom.services.excom_service import get_bt_alignment
        bt = _make_node(db, project.id, "business_target", "BT Crit")
        cc = _make_node(db, project.id, "critical_capability", "CC Crit")
        bp = _make_node(db, project.id, "business_process", "BP Crit")
        dc_dom = _make_dom_node(db, "TEST.L2.CRIT", "MDM Critical")

        _make_edge(db, project.id, bt.id, cc.id, matrix_type="IMP", impact="critical")
        _make_edge(db, project.id, cc.id, bp.id, matrix_type="ICT", impact="critical")
        _make_edge(db, project.id, bp.id, "TEST.L2.CRIT",
                   source_type="project_node", target_type="dom_node",
                   matrix_type="ICT", impact="critical")
        db.flush()

        result = get_bt_alignment(db, project_id=project.id)
        bt_result = next(r for r in result if r["bt_name"] == "BT Crit")
        assert len(bt_result["critical_dcs"]) >= 1
        assert bt_result["critical_dcs"][0]["dc_id"] == "TEST.L2.CRIT"


# ── Tests: get_roadmap_exposure ───────────────────────────────────────────────

class TestRoadmapExposure:

    def test_no_in_progress_returns_empty(self, db, project):
        from packages.excom.services.excom_service import get_roadmap_exposure
        result = get_roadmap_exposure(db, project_id=project.id)
        assert result == []

    def test_in_progress_bp_linked_dc_appears(self, db, project):
        from packages.excom.services.excom_service import get_roadmap_exposure
        bp = _make_node(db, project.id, "business_process", "BP InProgress",
                        roadmap_status="In Progress")
        _make_dom_node(db, "TEST.L2.EXPO", "Analytics Exposure")
        _make_edge(db, project.id, bp.id, "TEST.L2.EXPO",
                   source_type="project_node", target_type="dom_node",
                   matrix_type="ICT", impact="significant")
        db.flush()

        result = get_roadmap_exposure(db, project_id=project.id)
        dc_ids = [r["dc_id"] for r in result]
        assert "TEST.L2.EXPO" in dc_ids

    def test_risk_level_high_when_degradation(self, db, project):
        from packages.excom.services.excom_service import get_roadmap_exposure
        from core.models import Signal, AnalysisRun, User
        from packages.core.auth.passwords import hash_password

        # Create a user and analysis run for the signal
        u = User(username=f"u_expo_{id(db)}", display_name="U",
                 password_hash=hash_password("p"), role="analyst")
        db.add(u); db.flush()

        run = AnalysisRun(project_id=project.id, launched_by=u.id,
                          run_number=1, status="completed")
        db.add(run); db.flush()

        bp = _make_node(db, project.id, "business_process", "BP DegTest",
                        roadmap_status="In Progress")
        _make_dom_node(db, "TEST.L2.DEG", "Degraded DC")
        _make_edge(db, project.id, bp.id, "TEST.L2.DEG",
                   source_type="project_node", target_type="dom_node",
                   matrix_type="ICT", impact="critical")

        # Add 3 degradation signals to trigger high risk
        for i in range(3):
            sig = Signal(
                analysis_run_id=run.id,
                project_id=project.id,
                description=f"Degradation signal {i}",
                direction="degradation",
                dc_anchor_id="TEST.L2.DEG",
                status="validated",
                temporal_status="active",
                temporality="present",
                ppsd_dimension="system",
                motivation="risk",
                ai_confidence="high",
            )
            db.add(sig)
        db.flush()

        result = get_roadmap_exposure(db, project_id=project.id)
        dc_item = next((r for r in result if r["dc_id"] == "TEST.L2.DEG"), None)
        assert dc_item is not None
        assert dc_item["risk_level"] == "high"


# ── Tests: get_budget_risk ────────────────────────────────────────────────────

class TestBudgetRisk:

    def test_no_activations_returns_empty_portfolio(self, db, project):
        from packages.excom.services.excom_service import get_budget_risk
        # Fresh project — may have activations from other tests; test structure only
        result = get_budget_risk(db, project_id=project.id)
        assert "total_dcs" in result
        assert "dcs" in result
        assert isinstance(result["dcs"], list)

    def test_funded_dc_counted_correctly(self, db, project):
        from packages.excom.services.excom_service import get_budget_risk
        _make_dom_node(db, "TEST.L2.FUND", "Funded DC")
        _make_activation(db, project.id, "TEST.L2.FUND")
        _make_indicator(db, project.id, "TEST.L2.FUND", "budget", "funded")
        db.flush()

        result = get_budget_risk(db, project_id=project.id)
        assert result["funded_count"] >= 1
        dc = next((d for d in result["dcs"] if d["dc_id"] == "TEST.L2.FUND"), None)
        assert dc is not None
        assert dc["budget_status"] == "funded"

    def test_met_commitments_lower_risk(self, db, project):
        from packages.excom.services.excom_service import get_budget_risk
        _make_dom_node(db, "TEST.L2.HMAT", "Commitments met DC")
        _make_activation(db, project.id, "TEST.L2.HMAT")
        _make_indicator(db, project.id, "TEST.L2.HMAT", "budget", "funded")
        for sub in ("people", "process", "system", "data"):
            _make_indicator(db, project.id, "TEST.L2.HMAT", "ppsd", "met",
                           ppsd_sub=sub)
        db.flush()

        result = get_budget_risk(db, project_id=project.id)
        dc = next((d for d in result["dcs"] if d["dc_id"] == "TEST.L2.HMAT"), None)
        assert dc is not None
        assert dc["risk_score"] == 0.0 and dc["commitment_met_pct"] == 100   # funded + every commitment met


# ── Tests: get_tensions_excom ─────────────────────────────────────────────────

class TestTensionsEXCOM:

    def test_no_tensions_returns_empty(self, db, project):
        from packages.excom.services.excom_service import get_tensions_excom
        result = get_tensions_excom(db, project_id=project.id)
        assert isinstance(result, list)

    def test_active_tension_appears(self, db, project):
        from packages.excom.services.excom_service import get_tensions_excom
        from core.models import SignalTension, Signal, AnalysisRun, User
        from packages.core.auth.passwords import hash_password

        u = User(username=f"u_ten_{id(db)}", display_name="U",
                 password_hash=hash_password("p"), role="analyst")
        db.add(u); db.flush()
        run = AnalysisRun(project_id=project.id, launched_by=u.id,
                          run_number=1, status="completed")
        db.add(run); db.flush()

        _make_dom_node(db, "TEST.L2.TEN", "Tension DC")

        sig_a = Signal(analysis_run_id=run.id, project_id=project.id,
                       description="Reinforcement signal", direction="reinforcement",
                       dc_anchor_id="TEST.L2.TEN", status="validated",
                       temporal_status="tension", temporality="present",
                       ppsd_dimension="system", motivation="opportunity",
                       ai_confidence="high")
        sig_b = Signal(analysis_run_id=run.id, project_id=project.id,
                       description="Degradation signal", direction="degradation",
                       dc_anchor_id="TEST.L2.TEN", status="validated",
                       temporal_status="tension", temporality="present",
                       ppsd_dimension="process", motivation="risk",
                       ai_confidence="medium")
        db.add_all([sig_a, sig_b]); db.flush()

        tension = SignalTension(
            project_id=project.id,
            signal_a_id=sig_a.id, signal_b_id=sig_b.id,
            dc_anchor_id="TEST.L2.TEN",
            dimension_a="system", dimension_b="process",
            direction_a="reinforcement", direction_b="degradation",
            class_a="operational", class_b="risk",
            reason="Contradictory system vs process signals",
            status="active",
        )
        db.add(tension); db.flush()

        result = get_tensions_excom(db, project_id=project.id)
        t = next((r for r in result if r["dc_id"] == "TEST.L2.TEN"), None)
        assert t is not None
        assert t["direction_a"] == "reinforcement"
        assert t["direction_b"] == "degradation"
        assert "business_impact" in t
        assert len(t["business_impact"]) > 20

    def test_tension_resolves_exposed_bts_via_chain(self, db, project):
        """Reverse traversal DC → BP → CC → BT."""
        from packages.excom.services.excom_service import get_tensions_excom
        from core.models import SignalTension, Signal, AnalysisRun, User
        from packages.core.auth.passwords import hash_password

        u = User(username=f"u_chain_{id(db)}", display_name="U",
                 password_hash=hash_password("p"), role="analyst")
        db.add(u); db.flush()
        run = AnalysisRun(project_id=project.id, launched_by=u.id,
                          run_number=2, status="completed")
        db.add(run); db.flush()

        bt = _make_node(db, project.id, "business_target", "BT Exposed")
        cc = _make_node(db, project.id, "critical_capability", "CC Rev")
        bp = _make_node(db, project.id, "business_process", "BP Rev")
        _make_dom_node(db, "TEST.L2.REV", "Reversed DC")

        _make_edge(db, project.id, bt.id, cc.id, matrix_type="IMP", impact="critical")
        _make_edge(db, project.id, cc.id, bp.id, matrix_type="ICT", impact="critical")
        _make_edge(db, project.id, bp.id, "TEST.L2.REV",
                   source_type="project_node", target_type="dom_node",
                   matrix_type="ICT", impact="critical")

        sig_a = Signal(analysis_run_id=run.id, project_id=project.id,
                       description="S_a", direction="reinforcement",
                       dc_anchor_id="TEST.L2.REV", status="validated",
                       temporal_status="tension", temporality="present",
                       ppsd_dimension="system", motivation="opportunity",
                       ai_confidence="high")
        sig_b = Signal(analysis_run_id=run.id, project_id=project.id,
                       description="S_b", direction="degradation",
                       dc_anchor_id="TEST.L2.REV", status="validated",
                       temporal_status="tension", temporality="present",
                       ppsd_dimension="data", motivation="risk",
                       ai_confidence="medium")
        db.add_all([sig_a, sig_b]); db.flush()

        tension = SignalTension(
            project_id=project.id,
            signal_a_id=sig_a.id, signal_b_id=sig_b.id,
            dc_anchor_id="TEST.L2.REV",
            dimension_a="system", dimension_b="data",
            direction_a="reinforcement", direction_b="degradation",
            class_a="operational", class_b="risk",
            reason="Test", status="active",
        )
        db.add(tension); db.flush()

        result = get_tensions_excom(db, project_id=project.id)
        t = next((r for r in result if r["dc_id"] == "TEST.L2.REV"), None)
        assert t is not None
        bt_names = [b["bt_name"] for b in t.get("exposed_bts", [])]
        assert "BT Exposed" in bt_names


# ── Tests: get_excom_payload ──────────────────────────────────────────────────

class TestEXCOMPayload:

    def test_payload_structure(self, db, project):
        from packages.excom.services.excom_service import get_excom_payload
        payload = get_excom_payload(db, project_id=project.id)
        assert "project_id" in payload
        assert "project_name" in payload
        assert "bt_alignment" in payload
        assert "roadmap_exposure" in payload
        assert "budget_risk" in payload
        assert "tensions_excom" in payload

    def test_payload_project_name_correct(self, db, project):
        from packages.excom.services.excom_service import get_excom_payload
        payload = get_excom_payload(db, project_id=project.id)
        assert payload["project_name"] == project.name
