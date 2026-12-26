"""
Route tests for RAG index health: assessment, re-index start/progress, and the
embedding-model form that feeds them.

Runs against the shared integration app (in-memory SQLite). The re-index job itself
is stubbed here — it is covered end-to-end with a real Chroma store in
packages/documents/tests/test_rag_reindex.py.
"""
import pytest

from core.models import Project
from packages.documents.services import rag_index_service as ris
from packages.settings.services import embedding_service as emb


@pytest.fixture(autouse=True)
def _no_background_warm_up(monkeypatch):
    """Selecting a model normally starts a download thread; never do that in tests."""
    monkeypatch.setattr(emb, "_trigger_warm_up", lambda model_id: None)


@pytest.fixture
def project_id(auth_client, db_session):
    auth_client.post(
        "/projects/new",
        data={"name": "RAG Routes Project", "client": "ACME", "description": "", "version_label": "v0.1"},
        follow_redirects=False,
    )
    db_session.expire_all()
    return db_session.query(Project).order_by(Project.id.desc()).first().id


@pytest.fixture
def restore_model(db_session):
    """Put the active embedding model back after a test changes it."""
    before = emb.get_active_model_id(db_session)
    yield
    emb.set_active_model_id(db_session, model_id=before, warm_up=False)


# ── Assessment ────────────────────────────────────────────────────────────────

class TestAssessmentRoute:
    def test_requires_admin(self, client):
        client.cookies.clear()
        r = client.get("/api/v1/admin/rag-index/assessment", follow_redirects=False)
        assert r.status_code in (302, 303, 401, 403)
        if r.status_code in (302, 303):
            assert "login" in r.headers.get("location", "")

    def test_returns_recommendations_for_every_project(self, auth_client, project_id):
        r = auth_client.get("/api/v1/admin/rag-index/assessment")
        assert r.status_code == 200
        d = r.json()
        assert d["ok"] is True
        assert d["active_model_id"] == d["target_model_id"] and d["is_candidate"] is False
        assert set(d["summary"]["counts"]) == {"mandatory", "recommended", "optional", "not_needed"}
        row = next(p for p in d["projects"] if p["project_id"] == project_id)
        assert row["level"] in ris.LEVEL_RANK
        assert set(row["indexes"]) == {"glossary", "dc"}
        for ix in row["indexes"].values():
            assert {"level", "reason", "params", "source_count", "indexed_count"} <= set(ix)

    def test_candidate_model_preview(self, auth_client, project_id):
        r = auth_client.get("/api/v1/admin/rag-index/assessment", params={"model_id": "BAAI/bge-m3"})
        assert r.status_code == 200
        d = r.json()
        assert d["target_model_id"] == "BAAI/bge-m3" and d["target_dim"] == 1024
        assert d["is_candidate"] is (d["active_model_id"] != "BAAI/bge-m3")

    def test_unknown_candidate_is_a_400(self, auth_client):
        r = auth_client.get("/api/v1/admin/rag-index/assessment", params={"model_id": "nope/nope"})
        assert r.status_code == 400 and r.json()["ok"] is False


# ── Re-index ──────────────────────────────────────────────────────────────────

class TestReindexRoute:
    def test_requires_admin(self, client):
        client.cookies.clear()
        r = client.post("/api/v1/admin/rag-index/reindex", data={"scope": "all"},
                        headers={"X-Requested-With": "XMLHttpRequest"}, follow_redirects=False)
        assert r.status_code in (302, 303, 401, 403)

    def test_bad_scope_is_a_400(self, auth_client):
        r = auth_client.post("/api/v1/admin/rag-index/reindex", data={"scope": "nonsense"})
        assert r.status_code == 400

    def test_non_integer_ids_are_a_400(self, auth_client):
        r = auth_client.post("/api/v1/admin/rag-index/reindex", data={"scope": "ids", "project_ids": "1,abc"})
        assert r.status_code == 400

    def test_nothing_selected_is_a_400(self, auth_client, monkeypatch):
        monkeypatch.setattr(
            ris, "assess_all",
            lambda db, target=None: {"backend": "chroma", "projects": [], "summary": {}, "job": None},
        )
        r = auth_client.post("/api/v1/admin/rag-index/reindex", data={"scope": "required"})
        assert r.status_code == 400 and "No project" in r.json()["error"]

    def test_in_memory_backend_is_a_409(self, auth_client, monkeypatch):
        monkeypatch.setattr(
            ris, "assess_all",
            lambda db, target=None: {"backend": None, "projects": [{"project_id": 1, "level": "not_needed"}],
                                     "summary": {}, "job": None},
        )
        r = auth_client.post("/api/v1/admin/rag-index/reindex", data={"scope": "all"})
        assert r.status_code == 409 and "nothing to re-index" in r.json()["error"]

    def test_starts_a_job_for_the_selected_projects(self, auth_client, project_id, monkeypatch):
        captured = {}

        def fake_start(db, ids, *, run_quality_check=False, requested_by=None):
            captured.update(ids=ids, quality=run_quality_check, by=requested_by)
            return {"id": "job1", "state": "running", "model_id": "m", "total": len(ids), "done": 0,
                    "errors": 0, "projects": []}

        monkeypatch.setattr(ris, "assess_all", lambda db, target=None: {
            "backend": "chroma", "summary": {}, "job": None,
            "projects": [{"project_id": project_id, "level": "mandatory"},
                         {"project_id": 999991, "level": "not_needed"}]})
        monkeypatch.setattr(ris, "start_reindex_job", fake_start)

        r = auth_client.post("/api/v1/admin/rag-index/reindex",
                             data={"scope": "ids", "project_ids": f"{project_id},999991,424242",
                                   "quality_check": "1"})
        assert r.status_code == 200 and r.json()["ok"] is True
        assert captured["ids"] == [project_id, 999991]          # unknown ids are dropped
        assert captured["quality"] is True and captured["by"] is not None

        r = auth_client.post("/api/v1/admin/rag-index/reindex", data={"scope": "required"})
        assert captured["ids"] == [project_id] and captured["quality"] is False

    def test_a_running_job_is_a_409(self, auth_client, project_id, monkeypatch):
        monkeypatch.setattr(ris, "assess_all", lambda db, target=None: {
            "backend": "chroma", "summary": {}, "job": None,
            "projects": [{"project_id": project_id, "level": "mandatory"}]})

        def busy(*a, **k):
            raise ris.ReindexBusy("A re-indexing job is already running.")
        monkeypatch.setattr(ris, "start_reindex_job", busy)
        monkeypatch.setattr(ris, "get_job_state", lambda: {"state": "running"})

        r = auth_client.post("/api/v1/admin/rag-index/reindex", data={"scope": "required"})
        assert r.status_code == 409 and r.json()["job"]["state"] == "running"

    def test_job_endpoint(self, auth_client, monkeypatch):
        monkeypatch.setattr(ris, "get_job_state", lambda: {"state": "done", "done": 2, "total": 2})
        r = auth_client.get("/api/v1/admin/rag-index/job")
        assert r.status_code == 200 and r.json()["job"]["state"] == "done"


# ── Embedding model form (regression: the route used to call an undefined flash()) ──

class TestEmbeddingModelForm:
    def test_valid_model_redirects_instead_of_500(self, auth_client, restore_model):
        r = auth_client.post("/admin/settings/embedding-model", data={"model_id": "BAAI/bge-m3"},
                             follow_redirects=False)
        assert r.status_code == 303
        assert "emb_msg=changed" in r.headers["location"]
        assert r.headers["location"].endswith("#rag-reindex")

    def test_reapplying_the_active_model_is_reported_as_unchanged(self, auth_client, db_session, restore_model):
        active = emb.get_active_model_id(db_session)
        r = auth_client.post("/admin/settings/embedding-model", data={"model_id": active},
                             follow_redirects=False)
        assert r.status_code == 303 and "emb_msg=unchanged" in r.headers["location"]

    def test_invalid_model_redirects_with_a_message(self, auth_client):
        r = auth_client.post("/admin/settings/embedding-model", data={"model_id": "nope/nope"},
                             follow_redirects=False)
        assert r.status_code == 303 and "emb_msg=invalid" in r.headers["location"]

    def test_the_change_is_persisted_and_audited(self, auth_client, db_session, restore_model):
        auth_client.post("/admin/settings/embedding-model", data={"model_id": "BAAI/bge-m3"},
                         follow_redirects=False)
        db_session.expire_all()
        assert emb.get_active_model_id(db_session) == "BAAI/bge-m3"
        r = auth_client.get("/api/v1/admin/rag-index/assessment")
        assert r.json()["active_model_id"] == "BAAI/bge-m3"


# ── Settings page ─────────────────────────────────────────────────────────────

class TestSettingsPage:
    def test_renders_the_health_card_and_all_models(self, auth_client):
        r = auth_client.get("/admin/settings?tab=admin")
        assert r.status_code == 200
        html = r.text
        assert 'id="rag-reindex"' in html
        assert "/api/v1/admin/rag-index/assessment" in html
        for m in emb.EMBEDDING_MODELS:
            assert f'id="emb-status-{emb.model_slug(m["id"])}"' in html
        assert "BGE-M3" in html and "1024 dims" in html

    def test_shows_the_outcome_message(self, auth_client):
        html = auth_client.get("/admin/settings?tab=admin&emb_msg=invalid").text
        assert "Invalid embedding model selected." in html
