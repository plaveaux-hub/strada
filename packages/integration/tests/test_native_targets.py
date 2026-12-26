"""Native DCs carry their own state and realization links (V75-2, m121, SPEC-native-dc-review §2b, option b):
a DC state row, a state history row and a DC→RE link target an anchor OR a native, never both and never neither;
a native's levels are written through the same state service as an anchor's (with history); m121 rebuilds the
SQLite tables from their live DDL without losing a row and copies the old native levels.
"""
import os

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core.models import Base

pytestmark = pytest.mark.skipif(bool(os.environ.get("STRADA_TEST_DB_URL")),
                                reason="SQLite-specific (private in-memory engine)")


@pytest.fixture()
def engine():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(eng, "connect")
    def _fk(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(eng)
    return eng


@pytest.fixture()
def db(engine):
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _world(db):
    from core.models import DCNative, DOMNode, Project, ProjectNode, User
    u = User(username="a", display_name="A", password_hash="x", role="analyst"); db.add(u); db.flush()
    p = Project(name="P", tenant_id="default"); db.add(p); db.flush()
    db.add(DOMNode(id="MANAGE.L2.4.L3.2", level="l3_sub_capability", label_en="Data Quality Management"))
    n = DCNative(project_id=p.id, name="Third-Party Data Quality"); db.add(n); db.flush()
    re_ = ProjectNode(project_id=p.id, level="realization", name="Supplier onboarding"); db.add(re_); db.flush()
    db.commit()
    return u, p, n, re_


# ── Exactly one target ─────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("anchor,native", [("MANAGE.L2.4.L3.2", True), (None, False)])
def test_a_state_row_targets_an_anchor_or_a_native_not_both_nor_neither(db, anchor, native):
    from core.models import DCStateIndicator
    _, p, n, _ = _world(db)
    db.add(DCStateIndicator(project_id=p.id, dc_anchor_id=anchor, native_id=n.id if native else None,
                            dimension="ppsd", ppsd_sub="people", current_value="unknown"))
    with pytest.raises(IntegrityError):
        db.commit()


def test_a_realization_link_to_a_native(db):
    from core.models import DCRELink
    _, p, n, re_ = _world(db)
    db.add(DCRELink(project_id=p.id, native_id=n.id, re_node_id=re_.id, reliance="required",
                    required_level="on_par"))
    db.commit()
    db.add(DCRELink(project_id=p.id, native_id=n.id, re_node_id=re_.id, reliance="helpful"))
    with pytest.raises(IntegrityError):                      # one link per (native, realization)
        db.commit()


# ── One state service for anchors and natives ───────────────────────────────────────────────────────────────

def test_a_native_level_is_journalled_and_its_status_computed(db):
    from core.models import DCStateHistory
    from packages.dc_dashboard.services.state_service import get_native_levels, set_ppsd_level
    u, p, n, _ = _world(db)
    set_ppsd_level(db, project_id=p.id, dc_anchor_id=None, native_id=n.id, ppsd_sub="people", which="target",
                   level="on_par", user_id=u.id)
    res = set_ppsd_level(db, project_id=p.id, dc_anchor_id=None, native_id=n.id, ppsd_sub="people",
                         which="current", level="basic", note="analyst left", user_id=u.id)
    db.commit()
    ind = res["indicator"]
    assert (ind.native_id, ind.dc_anchor_id, ind.current_value) == (n.id, None, "partially_met")
    hist = db.query(DCStateHistory).filter(DCStateHistory.native_id == n.id).all()
    assert {h.dimension for h in hist} == {"commitment", "current_level", "ppsd"}
    lv = get_native_levels(db, [n.id])[n.id]["people"]
    assert (lv.current_level, lv.target_level, lv.current_note) == ("basic", "on_par", "analyst left")


def test_the_target_must_be_one_of_the_two(db):
    from packages.dc_dashboard.services.state_service import set_ppsd_level
    _, p, n, _ = _world(db)
    for anchor, native in (("MANAGE.L2.4.L3.2", n.id), (None, None)):
        with pytest.raises(ValueError):
            set_ppsd_level(db, project_id=p.id, dc_anchor_id=anchor, native_id=native, ppsd_sub="data",
                           which="current", level="basic")


def test_what_if_native_levels_go_through_the_state_service(db):
    from core.models import DCStateIndicator
    from packages.whatif.services import scenario_service as svc
    u, p, n, re_ = _world(db)
    svc.set_native_levels(db, n, {"system": {"current": "basic", "target": "leading", "current_note": "buying"}},
                          u.id)
    db.commit()
    row = db.query(DCStateIndicator).filter(DCStateIndicator.native_id == n.id).one()
    assert (row.ppsd_sub, row.current_level, row.commitment_level, row.current_value) == \
        ("system", "basic", "leading", "not_met")
    svc.set_native_levels(db, n, {"system": {"current": "", "target": ""}}, u.id)      # clearing
    db.commit()
    db.refresh(row)
    assert row.current_level is None and row.commitment_level is None


def test_deleting_a_native_removes_its_state_and_links_but_keeps_its_history(db):
    from core.models import DCNative, DCRELink, DCStateHistory, DCStateIndicator
    from packages.whatif.services import scenario_service as svc
    u, p, n, re_ = _world(db)
    svc.set_native_levels(db, n, {"data": {"current": "on_par"}}, u.id)
    db.add(DCRELink(project_id=p.id, native_id=n.id, re_node_id=re_.id, reliance="required"))
    db.commit()
    svc.delete_native(db, p.id, n)
    db.commit()
    assert db.query(DCNative).count() == 0
    assert db.query(DCStateIndicator).count() == 0 and db.query(DCRELink).count() == 0
    assert db.query(DCStateHistory).count() >= 1                 # the history outlives the native


# ── Migration m121 ─────────────────────────────────────────────────────────────────────────────────────────

OLD_DDL = {
    "dc_state_indicators": """CREATE TABLE dc_state_indicators (
        id INTEGER NOT NULL, project_id INTEGER NOT NULL, dc_anchor_id VARCHAR(50) NOT NULL,
        dimension VARCHAR(20) NOT NULL, current_value VARCHAR(50) NOT NULL, ppsd_sub VARCHAR(10),
        current_level VARCHAR(20), current_note TEXT, commitment_level VARCHAR(20), commitment_note TEXT,
        tenant_id VARCHAR(50), updated_by INTEGER, updated_at DATETIME, created_at DATETIME,
        PRIMARY KEY (id),
        CONSTRAINT uq_dc_state_dim UNIQUE (project_id, dc_anchor_id, dimension, ppsd_sub),
        FOREIGN KEY(project_id) REFERENCES projects (id), FOREIGN KEY(dc_anchor_id) REFERENCES dom_nodes (id))""",
    "dc_state_history": """CREATE TABLE dc_state_history (
        id INTEGER NOT NULL, project_id INTEGER NOT NULL, dc_anchor_id VARCHAR(50) NOT NULL,
        dimension VARCHAR(20) NOT NULL, ppsd_sub VARCHAR(10), version INTEGER NOT NULL,
        previous_value VARCHAR(50), new_value VARCHAR(50) NOT NULL, changed_at DATETIME NOT NULL,
        PRIMARY KEY (id), FOREIGN KEY(dc_anchor_id) REFERENCES dom_nodes (id))""",
    "dc_re_links": """CREATE TABLE dc_re_links (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id),
        dc_node_id TEXT    NOT NULL REFERENCES dom_nodes(id),
        re_node_id INTEGER NOT NULL REFERENCES project_nodes(id),
        reliance TEXT CHECK(reliance IS NULL OR reliance IN ('required', 'helpful')),
        required_level VARCHAR(10),
        UNIQUE(project_id, dc_node_id, re_node_id))""",
}


def test_m121_rebuilds_old_tables_keeps_rows_and_copies_native_levels(engine, db):
    from core.models import DCNative, DOMNode, Project
    from migrations import m121_native_targets as m121
    db.add(Project(id=1, name="P", tenant_id="default"))
    db.add(DOMNode(id="X", level="l3_sub_capability", label_en="X"))
    db.flush()
    db.add(DCNative(id=5, project_id=1, name="N"))
    db.commit()
    db.close()
    with engine.begin() as c:
        c.exec_driver_sql("PRAGMA foreign_keys=OFF")
        for t in ("dc_state_indicators", "dc_state_history", "dc_re_links"):
            c.exec_driver_sql(f"DROP TABLE {t}")
            c.exec_driver_sql(OLD_DDL[t])
        for col in ("perimeter", "covers_people", "covers_process", "covers_system", "covers_data"):
            c.exec_driver_sql(f"ALTER TABLE dc_mappings DROP COLUMN {col}")
        c.exec_driver_sql("INSERT INTO dc_state_indicators (id, project_id, dc_anchor_id, dimension, current_value, "
                          "ppsd_sub) VALUES (1, 1, 'X', 'ppsd', 'met', 'data')")
        c.exec_driver_sql("INSERT INTO dc_re_links (project_id, dc_node_id, re_node_id, reliance) "
                          "VALUES (1, 'X', 9, 'required')")
        c.exec_driver_sql("INSERT INTO dc_native_levels (native_id, dimension, current_level, target_level) "
                          "VALUES (5, 'people', 'basic', 'on_par')")
        c.exec_driver_sql("INSERT INTO dc_mappings (project_id, ou_name, dom_dc_id, native_id, coverage) "
                          "VALUES (1, 'N', 'X', 5, 'full'), (1, 'N', 'X', 5, 'partial')")
    first, second = m121.run(engine), m121.run(engine)
    assert "dc_state_indicators" in first["done"] and second["done"] == []
    with engine.connect() as c:
        assert c.execute(text("SELECT reliance FROM dc_re_links")).scalar() == "required"      # kept, CHECK kept
        rows = c.execute(text("SELECT native_id, ppsd_sub, current_level, commitment_level, current_value "
                              "FROM dc_state_indicators WHERE native_id IS NOT NULL")).fetchall()
        assert [tuple(r) for r in rows] == [(5, "people", "basic", "on_par", "partially_met")]
        covers = c.execute(text("SELECT coverage, covers_people FROM dc_mappings ORDER BY id")).fetchall()
        assert [tuple(r) for r in covers] == [("full", 1), ("partial", None)]
        with pytest.raises(Exception):
            c.execute(text("INSERT INTO dc_re_links (project_id, dc_node_id, native_id, re_node_id) "
                           "VALUES (1, 'X', 5, 10)"))
