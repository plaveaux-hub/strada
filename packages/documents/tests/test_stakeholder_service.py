"""
Tests for packages.documents.services.stakeholder_service (GAP-07, v0.22)

Offline — no AI calls. Uses SQLite in-memory with real ORM.
Covers: upsert dedup, link creation, query functions, manual link,
        people-only guard, stakeholder map aggregation.
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from unittest.mock import patch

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


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _project(db):
    from core.models import Project
    p = Project(name=f"SH Test {id(db)}", tenant_id="default")
    db.add(p); db.flush()
    return p


def _user(db):
    from core.models import User
    from packages.core.auth.passwords import hash_password
    u = User(username=f"u_{id(db)}", display_name="U",
             password_hash=hash_password("p"), role="analyst")
    db.add(u); db.flush()
    return u


def _run(db, project_id, user_id):
    from core.models import AnalysisRun
    r = AnalysisRun(project_id=project_id, launched_by=user_id,
                    run_number=1, status="completed")
    db.add(r); db.flush()
    return r


def _signal(db, project_id, run_id, ppsd="people",
            dc_anchor="DC.TEST.1", status="validated"):
    from core.models import Signal
    s = Signal(
        analysis_run_id=run_id,
        project_id=project_id,
        description="Data steward Marie Dupont responsible for DQ",
        raw_excerpt="Marie Dupont, Data Steward, leads quality governance",
        ppsd_dimension=ppsd,
        dc_anchor_id=dc_anchor,
        direction="reinforcement",
        temporality="present",
        motivation="opportunity",
        ai_confidence="high",
        status=status,
        temporal_status="active",
    )
    db.add(s); db.flush()
    return s


def _dom_node(db, node_id, label="Test DC"):
    from core.models import DOMNode
    existing = db.query(DOMNode).filter(DOMNode.id == node_id).first()
    if existing:
        return existing
    dn = DOMNode(id=node_id, level="L2", label_en=label, label_fr=label)
    db.add(dn); db.flush()
    return dn


# ── Tests: apply_stakeholder_extraction ──────────────────────────────────────

class TestApplyExtraction:

    def test_creates_org_unit_person(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig = _signal(db, p.id, r.id)
        from packages.documents.services.stakeholder_service import apply_stakeholder_extraction
        proposals = [{"name": "Marie Dupont", "inferred_role": "Data Steward", "confidence": 0.9}]
        result = apply_stakeholder_extraction(db, signal=sig, stakeholders=proposals)
        db.flush()
        assert len(result) == 1
        assert result[0]["name"] == "Marie Dupont"
        assert result[0]["inferred_role"] == "Data Steward"

        # Check OrgUnit created
        from core.models import Stakeholder
        ou = db.query(Stakeholder).filter(
            Stakeholder.project_id == p.id,
            Stakeholder.full_name == "Marie Dupont",
        ).first()
        assert ou is not None

    def test_deduplicates_by_name_case_insensitive(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig1 = _signal(db, p.id, r.id); sig2 = _signal(db, p.id, r.id)
        from packages.documents.services.stakeholder_service import apply_stakeholder_extraction
        from core.models import Stakeholder

        proposals = [{"name": "Jean Martin", "inferred_role": "CDO", "confidence": 0.95}]
        apply_stakeholder_extraction(db, signal=sig1, stakeholders=proposals)
        db.flush()

        # Same name, different case — should reuse existing OrgUnit
        proposals2 = [{"name": "jean martin", "inferred_role": "CDO", "confidence": 0.8}]
        apply_stakeholder_extraction(db, signal=sig2, stakeholders=proposals2)
        db.flush()

        count = db.query(Stakeholder).filter(
            Stakeholder.project_id == p.id,
            Stakeholder.full_name.in_(["Jean Martin", "jean martin"]),
        ).count()
        assert count == 1   # only one Stakeholder created (deduped)

    def test_creates_link_between_signal_and_ou(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig = _signal(db, p.id, r.id)
        from packages.documents.services.stakeholder_service import apply_stakeholder_extraction
        from core.models import SignalStakeholderLink

        proposals = [{"name": "Alice Chen", "inferred_role": "Data Owner", "confidence": 0.85}]
        result = apply_stakeholder_extraction(db, signal=sig, stakeholders=proposals)
        db.flush()

        link = db.query(SignalStakeholderLink).filter(
            SignalStakeholderLink.signal_id == sig.id,
        ).first()
        assert link is not None
        assert link.inferred_role == "Data Owner"

    def test_empty_proposals_returns_empty(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig = _signal(db, p.id, r.id)
        from packages.documents.services.stakeholder_service import apply_stakeholder_extraction
        result = apply_stakeholder_extraction(db, signal=sig, stakeholders=[])
        assert result == []

    def test_skips_blank_names(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig = _signal(db, p.id, r.id)
        from packages.documents.services.stakeholder_service import apply_stakeholder_extraction
        proposals = [{"name": "", "inferred_role": "CDO", "confidence": 0.9},
                     {"name": "   ", "inferred_role": "CDO", "confidence": 0.9}]
        result = apply_stakeholder_extraction(db, signal=sig, stakeholders=proposals)
        assert result == []


# ── Tests: try_extract_stakeholders ──────────────────────────────────────────

class TestTryExtract:

    def test_skips_non_people_signals(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig = _signal(db, p.id, r.id, ppsd="system")
        from packages.documents.services.stakeholder_service import try_extract_stakeholders
        count = try_extract_stakeholders(db, signal=sig, api_key="test")
        assert count == 0

    def test_skips_proposed_signals(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig = _signal(db, p.id, r.id, status="proposed")
        from packages.documents.services.stakeholder_service import try_extract_stakeholders
        count = try_extract_stakeholders(db, signal=sig, api_key="test")
        assert count == 0

    def test_skips_when_no_api_key(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig = _signal(db, p.id, r.id)
        from packages.documents.services.stakeholder_service import try_extract_stakeholders
        count = try_extract_stakeholders(db, signal=sig, api_key=None)
        assert count == 0

    def test_extracts_on_valid_signal(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig = _signal(db, p.id, r.id)
        from packages.documents.services.stakeholder_service import try_extract_stakeholders

        with patch("packages.documents.services.stakeholder_service"
                   ".extract_stakeholders_from_signal") as mock_extract:
            mock_extract.return_value = [
                {"name": "Bob Silva", "inferred_role": "Data Steward", "confidence": 0.9}
            ]
            count = try_extract_stakeholders(db, signal=sig, api_key="test-key")
        assert count == 1


# ── Tests: get_signal_stakeholders ───────────────────────────────────────────

class TestGetSignalStakeholders:

    def test_returns_linked_stakeholders(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig = _signal(db, p.id, r.id)
        from packages.documents.services.stakeholder_service import (
            apply_stakeholder_extraction, get_signal_stakeholders,
        )
        apply_stakeholder_extraction(db, signal=sig, stakeholders=[
            {"name": "Clara Wang", "inferred_role": "Analytics Lead", "confidence": 0.88}
        ])
        db.flush()

        result = get_signal_stakeholders(db, signal_id=sig.id, project_id=p.id)
        assert len(result) >= 1
        assert any(r["name"] == "Clara Wang" for r in result)

    def test_empty_when_no_links(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig = _signal(db, p.id, r.id)
        from packages.documents.services.stakeholder_service import get_signal_stakeholders
        result = get_signal_stakeholders(db, signal_id=sig.id, project_id=p.id)
        assert result == []


# ── Tests: get_project_stakeholders ──────────────────────────────────────────

class TestGetProjectStakeholders:

    def test_aggregates_across_signals(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig1 = _signal(db, p.id, r.id, dc_anchor="DC.AGG.1")
        sig2 = _signal(db, p.id, r.id, dc_anchor="DC.AGG.2")
        _dom_node(db, "DC.AGG.1", "Agg DC 1")
        _dom_node(db, "DC.AGG.2", "Agg DC 2")
        from packages.documents.services.stakeholder_service import (
            apply_stakeholder_extraction, get_project_stakeholders,
        )
        # Same stakeholder on 2 signals
        apply_stakeholder_extraction(db, signal=sig1, stakeholders=[
            {"name": "Dana Park", "inferred_role": "CDO", "confidence": 0.95}
        ])
        apply_stakeholder_extraction(db, signal=sig2, stakeholders=[
            {"name": "Dana Park", "inferred_role": "CDO", "confidence": 0.95}
        ])
        db.flush()

        result = get_project_stakeholders(db, project_id=p.id)
        dana = next((r for r in result if r["name"] == "Dana Park"), None)
        assert dana is not None
        assert dana["signal_count"] >= 2

    def test_filter_by_dc_anchor(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig = _signal(db, p.id, r.id, dc_anchor="DC.FILT.1")
        _dom_node(db, "DC.FILT.1", "Filter DC")
        from packages.documents.services.stakeholder_service import (
            apply_stakeholder_extraction, get_project_stakeholders,
        )
        apply_stakeholder_extraction(db, signal=sig, stakeholders=[
            {"name": "Eve Torres", "inferred_role": "Data Owner", "confidence": 0.9}
        ])
        db.flush()

        result = get_project_stakeholders(
            db, project_id=p.id, dc_anchor_id="DC.FILT.1"
        )
        assert any(r["name"] == "Eve Torres" for r in result)


# ── Tests: get_stakeholder_map ────────────────────────────────────────────────

class TestStakeholderMap:

    def test_grouped_by_dc(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        _dom_node(db, "DC.MAP.1", "Map DC 1")
        sig = _signal(db, p.id, r.id, dc_anchor="DC.MAP.1")
        from packages.documents.services.stakeholder_service import (
            apply_stakeholder_extraction, get_stakeholder_map,
        )
        apply_stakeholder_extraction(db, signal=sig, stakeholders=[
            {"name": "Frank Ibarra", "inferred_role": "Steward", "confidence": 0.85}
        ])
        db.flush()

        result = get_stakeholder_map(db, project_id=p.id)
        dc_item = next((r for r in result if r["dc_anchor_id"] == "DC.MAP.1"), None)
        assert dc_item is not None
        assert dc_item["dc_name"] == "Map DC 1"
        assert any(s["name"] == "Frank Ibarra" for s in dc_item["stakeholders"])


# ── Tests: link_stakeholder_manually ─────────────────────────────────────────

class TestManualLink:

    def test_creates_manual_link(self, db):
        from core.models import Stakeholder
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig = _signal(db, p.id, r.id)
        sk = Stakeholder(project_id=p.id, full_name="Grace Lim", source="manual")
        db.add(sk); db.flush()

        from packages.documents.services.stakeholder_service import link_stakeholder_manually
        result = link_stakeholder_manually(
            db, project_id=p.id, signal_id=sig.id,
            stakeholder_id=sk.id, inferred_role="Data Quality Lead",
        )
        db.flush()

        assert result["name"] == "Grace Lim"
        assert result["source"] == "analyst_manual"
        assert result["inferred_role"] == "Data Quality Lead"

    def test_raises_when_ou_not_found(self, db):
        p = _project(db); u = _user(db); r = _run(db, p.id, u.id)
        sig = _signal(db, p.id, r.id)
        from packages.documents.services.stakeholder_service import link_stakeholder_manually
        with pytest.raises(ValueError, match="not found"):
            link_stakeholder_manually(
                db, project_id=p.id, signal_id=sig.id,
                stakeholder_id=99999,
            )
