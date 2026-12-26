"""Q-16: first tests for three modules that had none — the admin task API (it was not even mounted),
the vocabulary extractor and the DOM definition initialiser."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, DocumentPassage, GlossaryDefinition, GlossaryTerm, Project, ProjectDocument, User
from packages.task_manager.models.task_models import BackgroundTask

X = {"X-Requested-With": "XMLHttpRequest"}


# ── admin task API ──────────────────────────────────────────────────────────────

def test_task_panel_api_lists_and_shows_tasks(auth_client, db_session):
    t = BackgroundTask(task_type="corpus_run", status="running")
    db_session.add(t)
    db_session.commit()
    listing = auth_client.get("/api/v1/admin/tasks", headers=X)
    assert listing.status_code == 200 and listing.json()["ok"] is True
    assert any(row["id"] == t.id for row in listing.json()["tasks"])
    assert auth_client.get(f"/api/v1/admin/tasks/{t.id}", headers=X).status_code == 200
    assert auth_client.get(f"/api/v1/admin/tasks/{t.id}/poll", headers=X).status_code == 200
    assert auth_client.get("/api/v1/admin/tasks/999999", headers=X).status_code == 404


# ── vocabulary extractor ───────────────────────────────────────────────────────

@pytest.fixture()
def db():
    e = create_engine("sqlite://")
    Base.metadata.create_all(e)
    s = sessionmaker(bind=e)()
    s.add(User(id=1, username="a", display_name="A", email="a@x.org", password_hash="x", role="admin"))
    s.add(Project(id=1, name="P"))
    s.commit()
    return s


def test_vocab_extractor_keeps_new_specific_terms_only(db, monkeypatch):
    from core.pipeline import vocab_extractor as vx
    doc = ProjectDocument(project_id=1, uploaded_by=1, filename="policy.txt", status="analysed")
    db.add(doc)
    db.commit()
    db.add(DocumentPassage(document_id=doc.id, content_type="text",
                           content="The data stewardship council reviews lineage certification every quarter. " * 2))
    db.add(DocumentPassage(document_id=doc.id, content_type="text", content="too short"))
    db.commit()
    monkeypatch.setattr(vx, "_sample_passages", lambda d, pid, n: [p.content for p in d.query(DocumentPassage).all()])
    monkeypatch.setattr(vx, "_call_llm", lambda passage, key, d: {
        "dc_process": ["Lineage Certification", "revenue"],      # generic term must be dropped
        "made_up_category": ["x-term"],                          # unknown category must be dropped
        "dc_people": "not a list"})
    monkeypatch.setattr(vx, "_diff_against_current", lambda raw: (raw, {}))
    res = vx.extract_vocab_candidates(db, project_id=1)
    assert res.passages_scanned == 1 and res.passages_skipped == 1 and res.llm_calls == 1
    assert res.raw_terms == {"dc_process": ["lineage certification"]}
    patch = vx.generate_yaml_patch(res.new_terms, lang="en")
    assert "dc_process:" in patch and "lineage certification" in patch
    assert vx.generate_yaml_patch({}) == "# No new terms to add."
    assert vx._is_generic("Revenue") and not vx._is_generic("lineage")


def test_vocab_extractor_reports_an_empty_corpus(db, monkeypatch):
    from core.pipeline import vocab_extractor as vx
    monkeypatch.setattr(vx, "_sample_passages", lambda d, pid, n: [])
    res = vx.extract_vocab_candidates(db, project_id=1)
    assert res.errors and res.llm_calls == 0


# ── DOM definition initialiser ─────────────────────────────────────────────────

def test_dom_definitions_are_filled_from_the_ontology_and_dry_run_writes_nothing(db):
    from packages.glossary.services import dom_definition_init_service as init
    owl_index = init._build_owl_index("data/dom-v2_1-complete.owl")
    assert len(owl_index) > 50
    label = next(iter(owl_index))
    known = GlossaryTerm(term=label, domain="DOM", status="validated")
    unknown = GlossaryTerm(term="Zzz Not In The Ontology", domain="DOM", status="validated")
    db.add_all([known, unknown])
    db.commit()

    dry = init.initialise_dom_definitions(db, owl_path="data/dom-v2_1-complete.owl", skip_wikipedia=True, dry_run=True)
    assert dry.total_dom_terms == 2 and dry.filled_total == 1 and dry.not_found == 1
    assert db.query(GlossaryDefinition).count() == 0

    real = init.initialise_dom_definitions(db, owl_path="data/dom-v2_1-complete.owl", skip_wikipedia=True)
    db.commit()
    assert real.filled_total == 1 and "Total DOM terms" in str(real)
    assert db.query(GlossaryDefinition).filter_by(term_id=known.id, language="en").count() == 1
    again = init.initialise_dom_definitions(db, owl_path="data/dom-v2_1-complete.owl", skip_wikipedia=True)
    assert again.already_have_def == 1 and again.filled_total == 0


# ── matrix batch routes (Q-17) ─────────────────────────────────────────────────

def test_matrix_batch_routes_record_a_task_and_answer_from_storage(auth_client, db_session, monkeypatch):
    import json
    import api.routes.matrix_batch as mb

    class _Inline:
        def __init__(self, target=None, **_):
            self._t = target

        def start(self):
            self._t()

    from sqlalchemy.orm import sessionmaker
    Session = sessionmaker(bind=db_session.get_bind())
    monkeypatch.setattr(mb, "_task_session", lambda: Session())
    monkeypatch.setattr(mb._threading, "Thread", _Inline)
    monkeypatch.setattr(mb, "_run_single_target", lambda **kw: kw["emit_result_fn"]({"source_id": kw["source_id"]}) or [])
    import api.routes.matrix as mx
    monkeypatch.setattr(mx, "_get_api_key_static", lambda db: "k")

    project = Project(name="Batch project")
    db_session.add(project)
    db_session.commit()
    base = f"/projects/{project.id}/matrix/bt_cc/ai-suggest/batch"
    started = auth_client.post(f"{base}/start", headers=X,
                               json={"direction": "row", "targets": [{"source_id": "5", "label": "T"}]})
    assert started.status_code == 202
    job_id = started.json()["job_id"]
    db_session.expire_all()
    task = db_session.query(BackgroundTask).filter(BackgroundTask.payload.like(f"%{job_id}%")).one()
    assert task.status == "completed" and json.loads(task.progress)["done_source_ids"] == ["5"]

    mb._JOB_STORE.pop(job_id)                                   # as after a restart
    polled = auth_client.get(f"{base}/{job_id}", headers=X)
    assert polled.status_code == 200 and polled.json()["status"] == "completed" and len(polled.json()["results"]) == 1
    assert auth_client.get(f"{base}/{'0' * 32}", headers=X).status_code == 404
