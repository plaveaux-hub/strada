"""
DC↔RE link (m085): what the RE needs from the DC (reliance), what it does to the DC (action),
who carries it (ownership). A creation relies on nothing; a RE can both rely on a DC and change it.

Covers the service rules, the legacy fallback for old rows/clients, the HTTP API, the matrix page,
and migration m085 on SQLite (and PostgreSQL when STRADA_TEST_PG_URL is set).
"""
import os

import pytest
from sqlalchemy import create_engine, text

from core.models import DCRELink, DOMActivation, DOMNode, Project, ProjectNode, User
from packages.matrices.services import dc_re_link_service as svc

DC_ID = "TDCRE.L2.1"


@pytest.fixture
def world(db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    node = db_session.get(DOMNode, DC_ID)
    if node is None:
        db_session.add(DOMNode(id=DC_ID, level="l2_capability", label_en="Data Quality", label_fr="Qualité des données"))
    else:    # the app's taxonomy sync marks nodes unknown to the OWL file as superseded when it starts
        node.level = "l2_capability"
    project = Project(name="DCRE test", client="ACME", description="", owner_id=admin.id)
    db_session.add(project)
    db_session.flush()
    re_node = ProjectNode(project_id=project.id, level="realization", name="DQ programme", node_subtype="programme")
    db_session.add(re_node)
    db_session.commit()
    return {"admin": admin, "project": project, "re": re_node}


def _upsert(db, w, **kw):
    return svc.upsert_link(db, project_id=w["project"].id, dc_node_id=DC_ID, re_node_id=w["re"].id,
                           user_id=w["admin"].id, **kw)


class TestService:
    def test_creation_relies_on_nothing(self, db_session, world):
        link = _upsert(db_session, world, dc_action="creation")
        assert (link.reliance, link.criticality, link.dc_action) == (None, None, "creation")

    def test_rely_and_change_on_the_same_dc(self, db_session, world):
        link = _upsert(db_session, world, reliance="required", criticality="critical_path", dc_action="evolution")
        f = svc.effective_fields(link)
        assert f == {"reliance": "required", "criticality": "critical_path", "dc_action": "evolution", "ownership": None}
        assert "requires the DC as it is (critical path)" in svc.describe(link)
        assert "raises the commitment level delivered on the DC" in svc.describe(link)

    def test_required_reliance_defaults_to_standard(self, db_session, world):
        assert _upsert(db_session, world, reliance="required").criticality == "standard"

    def test_criticality_without_required_reliance_is_refused(self, db_session, world):
        with pytest.raises(ValueError, match="required reliance"):
            _upsert(db_session, world, reliance="helpful", criticality="critical_path")

    def test_an_empty_link_is_refused(self, db_session, world):
        with pytest.raises(ValueError, match="at least one"):
            _upsert(db_session, world)

    @pytest.mark.parametrize("kw", [{"reliance": "blocking"}, {"dc_action": "merge"}, {"ownership": "nobody"}])
    def test_unknown_values_are_refused(self, db_session, world, kw):
        with pytest.raises(ValueError, match="Invalid"):
            _upsert(db_session, world, **{"reliance": "required", **kw})

    def test_update_replaces_and_clears_fields(self, db_session, world):
        _upsert(db_session, world, reliance="required", criticality="critical_path", ownership="shared")
        link = _upsert(db_session, world, dc_action="decommission")
        assert (link.reliance, link.criticality, link.ownership, link.dc_action) == (None, None, None, "decommission")
        assert db_session.query(DCRELink).filter(DCRELink.project_id == world["project"].id).count() == 1

    def test_legacy_inputs_are_mapped(self, db_session, world):
        link = _upsert(db_session, world, contribution_type="enabler", criticality="nice_to_have")
        assert (link.reliance, link.criticality, link.contribution_type) == ("helpful", None, None)
        link = _upsert(db_session, world, contribution_type="dependency", criticality="critical_path")
        assert (link.reliance, link.criticality) == ("required", "critical_path")
        link = _upsert(db_session, world, contribution_type="co_owner", criticality="standard")
        assert (link.ownership, link.reliance) == ("shared", None)

    def test_old_rows_read_through_the_fallback(self, db_session, world):
        """A row restored from a pre-m085 backup only carries contribution_type."""
        row = DCRELink(project_id=world["project"].id, dc_node_id=DC_ID, re_node_id=world["re"].id,
                       contribution_type="dependency", criticality="nice_to_have")
        assert svc.effective_fields(row) == {"reliance": "required", "criticality": "standard",
                                             "dc_action": None, "ownership": None}
        row.contribution_type = "co_owner"
        assert svc.effective_fields(row)["ownership"] == "shared"
        row.contribution_type = "enabler"
        assert svc.effective_fields(row) == {"reliance": "helpful", "criticality": None,
                                             "dc_action": None, "ownership": None}


@pytest.fixture
def api(auth_client, storage):
    """The v1 router opens its own StorageProvider() (a fresh in-memory DB under the harness), so
    point its session dependency at the shared test storage."""
    from packages.matrices.api import v1

    def _db():
        session = storage._session_factory()
        try:
            yield session
        finally:
            session.close()

    app = auth_client._c.app
    app.dependency_overrides[v1._get_db] = _db
    yield auth_client
    app.dependency_overrides.pop(v1._get_db, None)


class TestApi:
    def _url(self, w):
        return f"/api/v1/projects/{w['project'].id}/matrix/dc_re/link"

    def test_roundtrip(self, api, world):
        body = {"dc_node_id": DC_ID, "re_node_id": world["re"].id, "dc_action": "creation", "ownership": "shared",
                "notes": "new DQ capability"}
        r = api.post(self._url(world), json=body)
        assert r.status_code == 200, r.text
        assert r.json()["data"]["dc_action"] == "creation"
        got = api.get(self._url(world), params={"dc_node_id": DC_ID, "re_node_id": world["re"].id}).json()["data"]
        assert (got["reliance"], got["dc_action"], got["ownership"]) == (None, "creation", "shared")
        assert api.delete(self._url(world), params={"dc_node_id": DC_ID, "re_node_id": world["re"].id}).json()["data"]["deleted"]
        assert api.get(self._url(world), params={"dc_node_id": DC_ID, "re_node_id": world["re"].id}).json()["data"] is None

    def test_old_clients_still_work(self, api, world):
        r = api.post(self._url(world), json={"dc_node_id": DC_ID, "re_node_id": world["re"].id,
                                                     "contribution_type": "dependency", "criticality": "critical_path"})
        assert r.status_code == 200 and r.json()["data"]["reliance"] == "required"

    def test_refusals_are_400(self, api, world):
        r = api.post(self._url(world), json={"dc_node_id": DC_ID, "re_node_id": world["re"].id})
        assert r.status_code == 400
        r = api.post(self._url(world), json={"dc_node_id": DC_ID, "re_node_id": world["re"].id,
                                                     "reliance": "helpful", "criticality": "critical_path"})
        assert r.status_code == 400


def _old_schema(conn):
    """dc_re_links exactly as m040 created it, with one row of each legacy shape."""
    conn.execute(text("CREATE TABLE projects (id INTEGER PRIMARY KEY)"))
    conn.execute(text("CREATE TABLE dom_nodes (id TEXT PRIMARY KEY)"))
    conn.execute(text("CREATE TABLE project_nodes (id INTEGER PRIMARY KEY)"))
    conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
    conn.execute(text("""
        CREATE TABLE dc_re_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL REFERENCES projects(id),
            dc_node_id TEXT NOT NULL REFERENCES dom_nodes(id),
            re_node_id INTEGER NOT NULL REFERENCES project_nodes(id),
            contribution_type TEXT NOT NULL CHECK(contribution_type IN ('dependency', 'enabler', 'co_owner')),
            criticality TEXT NOT NULL CHECK(criticality IN ('critical_path', 'standard', 'nice_to_have')),
            dc_action TEXT CHECK(dc_action IS NULL OR dc_action IN ('creation', 'rescoping', 'decommission')),
            notes TEXT, created_by INTEGER REFERENCES users(id),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(project_id, dc_node_id, re_node_id))
    """))
    conn.execute(text("CREATE INDEX ix_dc_re_links_project ON dc_re_links (project_id)"))
    conn.execute(text("INSERT INTO projects VALUES (1)"))
    conn.execute(text("INSERT INTO dom_nodes VALUES ('D1')"))
    for i in range(1, 6):
        conn.execute(text("INSERT INTO project_nodes VALUES (:i)"), {"i": i})
    rows = [(1, "dependency", "critical_path", "creation", "keep me"), (2, "dependency", "nice_to_have", None, None),
            (3, "enabler", "standard", "rescoping", None), (4, "enabler", "critical_path", None, None),
            (5, "co_owner", "standard", None, None)]
    for re_id, ct, cr, act, note in rows:
        conn.execute(text("INSERT INTO dc_re_links (project_id, dc_node_id, re_node_id, contribution_type, criticality,"
                          " dc_action, notes) VALUES (1, 'D1', :r, :ct, :cr, :a, :n)"),
                     {"r": re_id, "ct": ct, "cr": cr, "a": act, "n": note})


def _old_schema_pg(conn):
    """Same legacy table on PostgreSQL (SERIAL key, nodes 1..7 pre-seeded)."""
    conn.execute(text("CREATE TABLE projects (id INTEGER PRIMARY KEY)"))
    conn.execute(text("CREATE TABLE dom_nodes (id TEXT PRIMARY KEY)"))
    conn.execute(text("CREATE TABLE project_nodes (id INTEGER PRIMARY KEY)"))
    conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
    conn.execute(text("""
        CREATE TABLE dc_re_links (
            id SERIAL PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id),
            dc_node_id TEXT NOT NULL REFERENCES dom_nodes(id), re_node_id INTEGER NOT NULL REFERENCES project_nodes(id),
            contribution_type TEXT NOT NULL CHECK(contribution_type IN ('dependency', 'enabler', 'co_owner')),
            criticality TEXT NOT NULL CHECK(criticality IN ('critical_path', 'standard', 'nice_to_have')),
            dc_action TEXT CHECK(dc_action IS NULL OR dc_action IN ('creation', 'rescoping', 'decommission')),
            notes TEXT, created_by INTEGER REFERENCES users(id),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(project_id, dc_node_id, re_node_id))
    """))
    conn.execute(text("INSERT INTO projects VALUES (1)"))
    conn.execute(text("INSERT INTO dom_nodes VALUES ('D1')"))
    for i in range(1, 8):
        conn.execute(text("INSERT INTO project_nodes VALUES (:i)"), {"i": i})
    for re_id, ct, cr, act, note in [(1, "dependency", "critical_path", "creation", "keep me"),
                                     (2, "dependency", "nice_to_have", None, None),
                                     (3, "enabler", "standard", "rescoping", None),
                                     (4, "enabler", "critical_path", None, None), (5, "co_owner", "standard", None, None)]:
        conn.execute(text("INSERT INTO dc_re_links (project_id, dc_node_id, re_node_id, contribution_type, criticality,"
                          " dc_action, notes) VALUES (1, 'D1', :r, :ct, :cr, :a, :n)"),
                     {"r": re_id, "ct": ct, "cr": cr, "a": act, "n": note})


def _check_mapped(conn):
    rows = {r[0]: r[1:] for r in conn.execute(text(
        "SELECT re_node_id, reliance, criticality, dc_action, ownership, notes FROM dc_re_links ORDER BY re_node_id"))}
    assert rows[1] == ("required", "critical_path", "creation", None, "keep me")
    assert rows[2] == ("required", "standard", None, None, None)          # nice_to_have + required → standard
    assert rows[3] == ("helpful", None, "rescoping", None, None)
    assert rows[4] == ("helpful", None, None, None, None)                  # criticality only with required
    assert rows[5] == (None, None, None, "shared", None)
    # the new CHECK constraints accept the new values and refuse the old ones
    conn.execute(text("INSERT INTO project_nodes SELECT 6 WHERE NOT EXISTS (SELECT 1 FROM project_nodes WHERE id = 6)"))
    conn.execute(text("INSERT INTO dc_re_links (project_id, dc_node_id, re_node_id, dc_action) VALUES (1, 'D1', 6, 'evolution')"))
    conn.execute(text("INSERT INTO project_nodes SELECT 7 WHERE NOT EXISTS (SELECT 1 FROM project_nodes WHERE id = 7)"))
    with pytest.raises(Exception):
        conn.execute(text("INSERT INTO dc_re_links (project_id, dc_node_id, re_node_id, reliance) VALUES (1, 'D1', 7, 'dependency')"))


class TestMigration:
    def test_sqlite_rebuild_maps_every_legacy_shape(self, tmp_path):
        from migrations import m085_dc_re_link_rework as m085
        engine = create_engine(f"sqlite:///{tmp_path / 'm085.db'}")
        with engine.begin() as conn:
            _old_schema(conn)
        assert m085.run(engine)["status"] == "ok"
        with engine.begin() as conn:
            _check_mapped(conn)
        assert m085.run(engine)["status"] == "skipped"                   # idempotent
        with engine.connect() as conn:
            idx = {r[1] for r in conn.execute(text("PRAGMA index_list(dc_re_links)"))}
        assert "ix_dc_re_links_project" in idx

    def test_skipped_without_the_table(self, tmp_path):
        from migrations import m085_dc_re_link_rework as m085
        assert m085.run(create_engine(f"sqlite:///{tmp_path / 'empty.db'}"))["status"] == "skipped"

    @pytest.mark.skipif(not os.environ.get("STRADA_TEST_PG_URL"), reason="set STRADA_TEST_PG_URL for the PostgreSQL run")
    def test_postgres_alter_maps_every_legacy_shape(self):
        from sqlalchemy.engine import make_url
        from migrations import m085_dc_re_link_rework as m085
        base = make_url(os.environ["STRADA_TEST_PG_URL"])
        admin = create_engine(base, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:                                    # a throw-away database: no search_path games
            c.execute(text("DROP DATABASE IF EXISTS m085_scratch"))
            c.execute(text("CREATE DATABASE m085_scratch"))
        engine = create_engine(base.set(database="m085_scratch"))
        try:
            with engine.begin() as conn:
                _old_schema_pg(conn)
            assert m085.run(engine)["status"] == "ok"
            with engine.begin() as conn:
                _check_mapped(conn)
            assert m085.run(engine)["status"] == "skipped"
        finally:
            engine.dispose()
            with admin.connect() as c:
                c.execute(text("DROP DATABASE IF EXISTS m085_scratch"))


class TestMatrixPage:
    def test_dc_re_matrix_renders_with_links_and_new_dialog(self, auth_client, db_session, world):
        _upsert(db_session, world, reliance="required", criticality="critical_path", dc_action="evolution")
        db_session.add(DOMActivation(project_id=world["project"].id, dom_node_id=DC_ID, active=True))
        db_session.commit()
        r = auth_client.get(f"/projects/{world['project'].id}/matrix/dc_re")
        assert r.status_code == 200, r.text[:300]
        html = r.text
        for marker in ("f-dcre-reliance", "f-dcre-action", "f-dcre-ownership", "dcreSyncCriticality", "DCRE_LINKS"):
            assert marker in html
        assert "evolution" in html


class TestRowDrillDown:
    """+/- on the row axis of the DC→RE matrix flips DOMActivation.drill_down for one L2."""
    L2, L3A, L3B = "TDRL.L2.1", "TDRL.L3.1", "TDRL.L3.2"

    @pytest.fixture
    def seeded(self, db_session, world):
        for nid, level, parent in ((self.L2, "l2_capability", None), (self.L3A, "l3_sub_capability", self.L2),
                                   (self.L3B, "l3_sub_capability", self.L2)):
            node = db_session.get(DOMNode, nid)
            if node is None:
                db_session.add(DOMNode(id=nid, level=level, parent_id=parent, label_en=nid, label_fr=nid))
            else:
                node.level = level
        db_session.add(DOMActivation(project_id=world["project"].id, dom_node_id=self.L2, active=True, drill_down=False))
        db_session.commit()
        return world["project"].id

    def _post(self, client, pid, node, drill):
        return client.post(f"/projects/{pid}/matrix/row-drilldown", json={"node_id": node, "drill_down": drill})

    def _rows(self, client, pid):
        html = client.get(f"/projects/{pid}/matrix/dc_re").text
        return html

    def test_expand_then_collapse_changes_the_rows(self, auth_client, seeded):
        html = self._rows(auth_client, seeded)
        assert '"setRowDrill",["TDRL.L2.1",true' in html and 'data-src-id="TDRL.L3.1"' not in html
        assert self._post(auth_client, seeded, self.L2, True).json()["drill_down"] is True
        html = self._rows(auth_client, seeded)
        assert 'data-src-id="TDRL.L3.1"' in html and 'data-src-id="TDRL.L3.2"' in html
        assert '"setRowDrill",["TDRL.L2.1",false' in html
        assert self._post(auth_client, seeded, self.L2, False).json()["drill_down"] is False
        assert 'data-src-id="TDRL.L3.1"' not in self._rows(auth_client, seeded)

    def test_refusals(self, auth_client, seeded):
        assert self._post(auth_client, seeded, "NOPE", True).status_code == 404
        assert self._post(auth_client, seeded, self.L3A, True).status_code == 404       # only L2 can drill
        assert self._post(auth_client, seeded, DC_ID, True).status_code == 404          # inactive in this project
        assert self._post(auth_client, 999999, self.L2, True).status_code == 404        # unknown project
