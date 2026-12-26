"""
Per-project model pinning: the embedding model and the LLM a project is processed with
are fixed at its first processing.

* embedding model — permanent once the project holds data;
* LLM — locked, re-pinnable only by an administrator with a reason (audited).

Runs against the shared integration app (in-memory SQLite).
"""
import pytest

from core.models import DocumentPassage, Project, ProjectDocument, User, set_setting
from packages.documents.services import rag_index_service as ris
from packages.settings.services import embedding_service as emb
from packages.settings.services import model_pin_service as pins

MPNET = "paraphrase-multilingual-mpnet-base-v2"
BGE = "BAAI/bge-m3"


@pytest.fixture(autouse=True)
def _isolated_models(monkeypatch, db_session):
    """Known starting point; restore the global defaults afterwards."""
    for var in ("STRADA_LLM_BACKEND", "STRADA_OLLAMA_URL", "STRADA_OLLAMA_MODEL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(emb, "_trigger_warm_up", lambda model_id: None)
    admin = db_session.query(User).filter(User.username == "admin").first()
    emb.set_active_model_id(db_session, model_id=MPNET, warm_up=False)
    set_setting(db_session, "llm.backend", "mock", admin.id)
    db_session.commit()
    yield
    emb.set_active_model_id(db_session, model_id=MPNET, warm_up=False)
    set_setting(db_session, "llm.backend", "mock", admin.id)
    db_session.commit()


def _use_llm(db, backend, ollama_model="mistral"):
    admin = db.query(User).filter(User.username == "admin").first()
    set_setting(db, "llm.backend", backend, admin.id)
    set_setting(db, "llm.ollama_model", ollama_model, admin.id)
    db.commit()


def _use_embedding(db, model_id):
    emb.set_active_model_id(db, model_id=model_id, warm_up=False)
    db.commit()


@pytest.fixture
def make_project(db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    created = []

    def _make(name="Pin Project", with_data=False, with_doc=False):
        project = Project(name=name, client="ACME", description="", owner_id=admin.id)
        db_session.add(project)
        db_session.flush()
        doc = None
        if with_data or with_doc:
            doc = ProjectDocument(project_id=project.id, uploaded_by=admin.id, filename="a.txt",
                                  file_type="txt", file_hash="0" * 64)
            db_session.add(doc)
            db_session.flush()
            if with_data:
                db_session.add(DocumentPassage(document_id=doc.id, content="some passage"))
        db_session.commit()
        created.append(project.id)
        return project, doc

    yield _make
    for pid in created:
        pins.delete_pin(db_session, pid)
    db_session.commit()


# ── Pinning on first use ──────────────────────────────────────────────────────

class TestEnsurePin:
    def test_first_use_pins_the_current_defaults(self, db_session, make_project):
        project, _ = make_project()
        assert pins.get_pin(db_session, project.id) is None
        pin = pins.ensure_pin(db_session, project.id)
        assert pin["embedding_model"] == MPNET
        assert pin["llm"] == {"backend": "mock", "model": "mock"}
        assert pins.get_pin(db_session, project.id) == pin

    def test_ollama_pin_records_the_model_name(self, db_session, make_project):
        project, _ = make_project()
        _use_llm(db_session, "ollama", "qwen3-strada")
        assert pins.ensure_pin(db_session, project.id)["llm"] == {"backend": "ollama", "model": "qwen3-strada"}

    def test_pin_is_idempotent(self, db_session, make_project):
        project, _ = make_project(with_data=True)
        first = pins.ensure_pin(db_session, project.id)
        assert pins.ensure_pin(db_session, project.id) == first

    def test_a_pristine_project_follows_the_defaults_until_it_holds_data(self, db_session, make_project):
        project, _ = make_project()
        pins.ensure_pin(db_session, project.id)
        _use_embedding(db_session, BGE)
        _use_llm(db_session, "ollama", "qwen3-strada")
        pin = pins.ensure_pin(db_session, project.id)
        assert pin["embedding_model"] == BGE and pin["llm"]["model"] == "qwen3-strada"

    def test_a_project_with_data_keeps_its_pin_when_defaults_change(self, db_session, make_project):
        project, _ = make_project(with_data=True)
        before = pins.ensure_pin(db_session, project.id)
        _use_embedding(db_session, BGE)
        _use_llm(db_session, "ollama", "qwen3-strada")
        assert pins.ensure_pin(db_session, project.id) == before
        assert pins.effective_embedding_model(project.id) == MPNET

    def test_unpinned_project_uses_the_global_default(self, db_session, make_project):
        project, _ = make_project()
        _use_embedding(db_session, BGE)
        assert pins.effective_embedding_model(project.id) == BGE

    def test_the_embedding_model_of_an_existing_index_wins_over_the_default(self, db_session, make_project):
        project, _ = make_project(with_data=True)
        ris.save_meta(db_session, project.id, "glossary", {"fingerprint": {"model_id": "all-MiniLM-L6-v2"}})
        db_session.commit()
        try:
            assert pins.ensure_pin(db_session, project.id)["embedding_model"] == "all-MiniLM-L6-v2"
        finally:
            ris.delete_meta(db_session, project.id, "glossary")
            db_session.commit()


# ── LLM guard ─────────────────────────────────────────────────────────────────

class TestGuard:
    def test_passes_while_the_llm_is_unchanged(self, db_session, make_project):
        project, _ = make_project(with_data=True)
        pins.guard(db_session, project.id)
        pins.guard(db_session, project.id)

    def test_blocks_a_project_with_data_when_the_llm_changed(self, db_session, make_project):
        project, _ = make_project(with_data=True)
        pins.guard(db_session, project.id)
        _use_llm(db_session, "ollama", "qwen3-strada")
        with pytest.raises(pins.ModelPinMismatch) as err:
            pins.guard(db_session, project.id)
        assert "mock:mock" in str(err.value) and "ollama:qwen3-strada" in str(err.value)

    def test_an_empty_project_is_never_blocked(self, db_session, make_project):
        project, _ = make_project()
        pins.guard(db_session, project.id)
        _use_llm(db_session, "ollama", "qwen3-strada")
        assert pins.guard(db_session, project.id)["llm"]["model"] == "qwen3-strada"

    def test_other_projects_are_unaffected(self, db_session, make_project):
        old, _ = make_project("Old", with_data=True)
        pins.guard(db_session, old.id)
        _use_llm(db_session, "ollama", "qwen3-strada")
        new, _ = make_project("New")
        assert pins.guard(db_session, new.id)["llm"]["model"] == "qwen3-strada"

    def test_bookkeeping_failure_does_not_block_processing(self, db_session, make_project, monkeypatch):
        project, _ = make_project(with_data=True)
        monkeypatch.setattr(pins, "ensure_pin", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
        assert pins.guard(db_session, project.id) == {}


class TestEntryPoints:
    def test_parsing_is_refused_for_a_pinned_project_on_another_llm(self, db_session, make_project):
        from core.pipeline.classify_service import triage_document
        project, doc = make_project(with_data=True)
        pins.guard(db_session, project.id)
        _use_llm(db_session, "ollama", "qwen3-strada")
        with pytest.raises(pins.ModelPinMismatch):
            triage_document(db_session, doc, "/does/not/matter.txt")

    def test_first_parsing_pins_the_project(self, db_session, make_project):
        from core.pipeline.classify_service import triage_document
        project, doc = make_project(with_doc=True)
        assert pins.get_pin(db_session, project.id) is None
        triage_document(db_session, doc, "/does/not/exist.txt")        # file missing: fails after the guard
        assert pins.get_pin(db_session, project.id)["embedding_model"] == MPNET

    def test_analysis_run_reports_the_mismatch_without_running(self, db_session, make_project):
        from packages.documents.services import analysis_service
        project, _ = make_project(with_data=True)
        admin = db_session.query(User).filter(User.username == "admin").first()
        pins.guard(db_session, project.id)
        run = analysis_service.create_run(db_session, project_id=project.id, launched_by=admin.id)
        db_session.commit()
        run_id = run.id
        _use_llm(db_session, "ollama", "qwen3-strada")
        result = analysis_service.execute_run(db_session, run_id=run_id, project_id=project.id, api_key="k")
        assert result.get("model_pin_mismatch") is True and "pinned" in result["error"]


# ── Embedding resolution ──────────────────────────────────────────────────────

class TestEmbeddingResolution:
    def test_backends_use_the_pinned_model_not_the_default(self, db_session, make_project):
        from packages.documents.services.vector_index_service import _resolve_model_id_for
        project, _ = make_project(with_data=True)
        pins.ensure_pin(db_session, project.id)
        _use_embedding(db_session, BGE)
        assert _resolve_model_id_for(project.id) == MPNET
        assert ris._model_for(project.id) == MPNET

    def test_switching_the_default_pins_projects_that_hold_data_first(self, auth_client, db_session, make_project):
        project, _ = make_project(with_data=True)
        assert pins.get_pin(db_session, project.id) is None             # processed before pinning existed
        r = auth_client.post("/admin/settings/embedding-model", data={"model_id": BGE}, follow_redirects=False)
        assert r.status_code == 303
        db_session.expire_all()
        assert pins.get_pin(db_session, project.id)["embedding_model"] == MPNET
        assert emb.get_active_model_id(db_session) == BGE

    def test_switching_the_llm_pins_projects_that_hold_data_first(self, auth_client, db_session, make_project):
        project, _ = make_project(with_data=True)
        r = auth_client.post("/admin/settings/llm-backend", data={"llm_backend": "ollama", "ollama_model": "qwen3-strada"},
                             follow_redirects=False)
        assert r.status_code == 303
        db_session.expire_all()
        assert pins.get_pin(db_session, project.id)["llm"] == {"backend": "mock", "model": "mock"}


# ── Re-index assessment ───────────────────────────────────────────────────────

class TestAssessmentRespectsPins:
    def test_a_locked_project_ignores_the_candidate_model(self, db_session, make_project):
        locked, _ = make_project("Locked", with_data=True)
        free, _ = make_project("Free")
        pins.ensure_pin(db_session, locked.id)
        data = ris.assess_all(db_session, target_model_id=BGE)
        rows = {r["project_id"]: r for r in data["projects"]}
        assert rows[locked.id]["locked"] is True and rows[locked.id]["pinned_model_id"] == MPNET
        assert rows[locked.id]["level"] != "mandatory"
        assert rows[free.id]["locked"] is False
        assert data["summary"]["projects_locked"] >= 1


# ── Unlock (LLM only) ─────────────────────────────────────────────────────────

class TestUnlockLlm:
    def test_requires_a_reason(self, db_session, make_project):
        project, _ = make_project(with_data=True)
        pins.guard(db_session, project.id)
        with pytest.raises(ValueError):
            pins.unlock_llm(db_session, project.id, reason="  ")

    def test_nothing_to_unlock_before_the_first_processing(self, db_session, make_project):
        project, _ = make_project()
        with pytest.raises(LookupError):
            pins.unlock_llm(db_session, project.id, reason="x")

    def test_repins_the_llm_keeps_the_embedding_and_records_history(self, db_session, make_project):
        project, _ = make_project(with_data=True)
        admin = db_session.query(User).filter(User.username == "admin").first()
        pins.guard(db_session, project.id)
        _use_llm(db_session, "ollama", "qwen3-strada")
        _use_embedding(db_session, BGE)
        pin = pins.unlock_llm(db_session, project.id, user=admin, reason="mistral withdrawn")
        db_session.commit()
        assert pin["llm"] == {"backend": "ollama", "model": "qwen3-strada"}
        assert pin["embedding_model"] == MPNET                      # never unlockable
        assert pin["llm_history"][-1]["model"] == "mock"
        assert pin["llm_history"][-1]["reason"] == "mistral withdrawn"
        pins.guard(db_session, project.id)                           # no longer blocked

    def test_unlocking_when_nothing_differs_changes_nothing(self, db_session, make_project):
        project, _ = make_project(with_data=True)
        pin = pins.guard(db_session, project.id)
        assert pins.unlock_llm(db_session, project.id, reason="noop") == pin


class TestRoutes:
    def test_admin_only(self, client):
        client.cookies.clear()
        r = client.get("/api/v1/admin/model-pins", follow_redirects=False)
        assert r.status_code in (302, 303, 401, 403)

    def test_listing(self, auth_client, db_session, make_project):
        project, _ = make_project(with_data=True)
        pins.guard(db_session, project.id)
        _use_llm(db_session, "ollama", "qwen3-strada")
        d = auth_client.get("/api/v1/admin/model-pins").json()
        row = next(p for p in d["projects"] if p["project_id"] == project.id)
        assert d["current_llm"]["model"] == "qwen3-strada"
        assert row["locked"] is True and row["llm_matches"] is False and row["embedding_model"] == MPNET

    def test_unlock_flow(self, auth_client, db_session, make_project):
        project, _ = make_project(with_data=True)
        pins.guard(db_session, project.id)
        _use_llm(db_session, "ollama", "qwen3-strada")
        url = f"/api/v1/admin/model-pins/{project.id}/unlock-llm"

        r = auth_client.post(url, data={"reason": ""}, headers={"X-Requested-With": "XMLHttpRequest"})
        assert r.status_code == 400

        r = auth_client.post(url, data={"reason": "model replaced"}, headers={"X-Requested-With": "XMLHttpRequest"})
        assert r.status_code == 200 and r.json()["pin"]["llm"]["model"] == "qwen3-strada"
        db_session.expire_all()
        pins.guard(db_session, project.id)

    def test_unlock_unknown_project_is_a_404(self, auth_client):
        r = auth_client.post("/api/v1/admin/model-pins/999999/unlock-llm", data={"reason": "x"},
                             headers={"X-Requested-With": "XMLHttpRequest"})
        assert r.status_code == 404
