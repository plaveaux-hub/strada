"""Document delete / delete-all with foreign keys ON (FOREIGN KEY constraint failed, 25 Nov 2026).

Signals were referenced by tables the hand-written cascade did not know (decision cases, causal
nodes, golden signals, calibration log...). The cascade now follows the live schema's foreign keys.
"""
import json
import os

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core.models import Base

# SQLite foreign-key behaviour on a private SQLite engine; under the PostgreSQL run the shared metadata
# carries the PostgreSQL schema, so this module only runs on the SQLite suite.
pytestmark = pytest.mark.skipif(bool(os.environ.get("STRADA_TEST_DB_URL")),
                                reason="SQLite-specific (PRAGMA foreign_keys)")


@pytest.fixture()
def db():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(eng, "connect")
    def _fk(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def _world(db):
    from core.models import (User, Project, ProjectDocument, DocumentPassage, AnalysisRun, Signal,
                             DecisionCase, SignalTension, SignalRevision, DOMNode)
    u = User(username="a", display_name="A", password_hash="x", role="analyst"); db.add(u); db.flush()
    p = Project(name="P", tenant_id="default"); db.add(p); db.flush()
    db.add(DOMNode(id="GOVERN.L2.2.L3.3", level="l3_sub_capability", label_en="Ownership")); db.flush()
    d1 = ProjectDocument(project_id=p.id, filename="a.pdf", uploaded_by=u.id)
    d2 = ProjectDocument(project_id=p.id, filename="b.pdf", uploaded_by=u.id); db.add_all([d1, d2]); db.flush()
    d2.supersedes_document_id = d1.id
    ps = DocumentPassage(document_id=d1.id, content="Our objective"); db.add(ps); db.flush()
    run = AnalysisRun(project_id=p.id, launched_by=u.id, run_number=1, status="completed",
                      document_ids=json.dumps([d1.id])); db.add(run); db.flush()
    sigs = []
    for direction in ("reinforcement", "degradation"):
        s = Signal(analysis_run_id=run.id, project_id=p.id, description="s", direction=direction,
                   ppsd_dimension="data", signal_class="operational", dc_anchor_id="GOVERN.L2.2.L3.3",
                   temporality="present", motivation="risk", ai_confidence="high", status="validated",
                   temporal_status="active", source_passage_id=ps.id)
        db.add(s); db.flush(); sigs.append(s)
    db.add(SignalTension(project_id=p.id, signal_a_id=sigs[0].id, signal_b_id=sigs[1].id, dc_anchor_id="GOVERN.L2.2.L3.3"))
    case = DecisionCase(project_id=p.id, title="case", status="qualified", signal_id=sigs[0].id)
    db.add(case); db.flush()
    db.commit()
    return u, p, d1, d2, run, case


def test_delete_document_follows_every_foreign_key(db):
    from packages.documents.services.document_deletion_service import delete_document as _delete_document_cascade
    from core.models import DecisionCase, ProjectDocument, Signal, AnalysisRun
    u, p, d1, d2, run, case = _world(db)
    d1_id, d2_id, pid, case_id = d1.id, d2.id, p.id, case.id

    counts = _delete_document_cascade(db, d1_id, pid)
    db.commit()

    assert db.query(ProjectDocument).filter_by(id=d1_id).count() == 0
    assert db.query(Signal).count() == 0
    assert db.query(AnalysisRun).count() == 0                    # covered this document only
    kept = db.get(DecisionCase, case_id)
    assert kept is not None and kept.signal_id is None            # the case survives, link nulled
    assert db.get(ProjectDocument, d2_id).supersedes_document_id is None
    assert db.execute(text("PRAGMA foreign_key_check")).fetchall() == []
    assert counts["signals"] == 2


def test_delete_rows_unknown_new_table_is_handled(db):
    """A table added later (here: created on the fly) is handled without code change."""
    from core.cascade import delete_rows
    u, p, d1, d2, run, case = _world(db)
    db.execute(text("CREATE TABLE later_notes (id INTEGER PRIMARY KEY, "
                    "decision_case_id INTEGER NOT NULL REFERENCES decision_cases(id))"))
    db.execute(text("INSERT INTO later_notes (decision_case_id) VALUES (:c)"), {"c": case.id})
    db.commit()
    counts = delete_rows(db, "decision_cases", [case.id])
    db.commit()
    assert counts["later_notes"] == 1 and counts["decision_cases"] == 1
    assert db.execute(text("PRAGMA foreign_key_check")).fetchall() == []


def test_delete_node_with_history_and_re_plan(db):
    """NOT NULL constraint failed: node_history.node_id on node delete (25 Nov 2026)."""
    from core.models import ProjectNode, NodeHistory
    from packages.matrices.services.node_service import delete_node
    u, p, d1, d2, run, case = _world(db)
    parent = ProjectNode(project_id=p.id, level="business_target", name="Parent")
    db.add(parent); db.flush()
    bt = ProjectNode(project_id=p.id, level="business_target", name="Grow", parent_id=parent.id)
    db.add(bt); db.flush()
    child = ProjectNode(project_id=p.id, level="business_target", name="Child", parent_id=bt.id)
    db.add(child); db.flush()
    db.add(NodeHistory(node_id=bt.id, project_id=p.id, version=1, name="Grow", change_type="created"))
    db.commit()
    bt_id, child_id, parent_id = bt.id, child.id, parent.id

    assert delete_node(db, db.get(ProjectNode, bt_id)) == 1
    db.commit()
    assert db.get(ProjectNode, bt_id) is None
    assert db.get(ProjectNode, child_id).parent_id == parent_id       # reparented
    assert db.query(NodeHistory).filter_by(node_id=bt_id).count() == 0
    assert db.execute(text("PRAGMA foreign_key_check")).fetchall() == []
