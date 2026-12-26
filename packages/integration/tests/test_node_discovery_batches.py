"""Discovery of BT / CC / BP / RE over the whole corpus, in batches (26 Nov 2026)."""
import json
import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from packages.matrices.services import node_discovery_service as nds


def test_make_batches_keeps_every_passage():
    ps = [{"title": f"S{i}", "content": "x" * 3000} for i in range(40)]
    b = nds.make_batches(ps, budget=12000)
    assert sum(x["passages"] for x in b) == 40 and all(len(x["text"]) <= 12000 for x in b)
    assert len(nds.make_batches(ps, budget=12000, max_batches=3)) == 3


def test_same_item_and_merge():
    assert nds.same_item("Reduce CO2 emissions by 30%", "reduce co2 emissions 30%")
    assert nds.same_item("Grow EBITDA margin", "Grow the EBITDA margin by 2027")
    assert not nds.same_item("Grow EBITDA margin", "Cut refinery CO2 emissions")
    found = nds.merge([], [{"name": "Grow EBITDA margin", "confidence": "low"}])
    nds.merge(found, [{"name": "Grow the EBITDA margin", "confidence": "high"}, {"name": "Enter Morocco", "confidence": "medium"}])
    assert [f["name"] for f in found] == ["Grow the EBITDA margin", "Enter Morocco"]
    assert found[0]["_batches"] == 2 and found[0]["confidence"] == "high"


@pytest.fixture()
def world(monkeypatch):
    from core.models import Base, User, Project, ProjectDocument, DocumentPassage, ProjectNode
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    S = sessionmaker(bind=eng)
    db = S()
    u = User(username="u", display_name="U", password_hash="x"); db.add(u); db.flush()
    p = Project(name="P"); db.add(p); db.flush()
    db.add(ProjectNode(project_id=p.id, level="business_target", name="Grow EBITDA margin"))
    for d in range(3):
        doc = ProjectDocument(project_id=p.id, filename=f"d{d}.pdf", uploaded_by=u.id); db.add(doc); db.flush()
        for i in range(30):
            db.add(DocumentPassage(document_id=doc.id, section_title="Strategy",
                                   content=f"Our objective {d}-{i}: reduce costs by {i}% by 2030. " + "y" * 900))
    db.commit()
    monkeypatch.setattr("core.database.SessionLocal", S)

    # Keywords only: a locally installed embedding model takes longer to load than these tests wait, and the job
    # would then outlive the test and its fake LLM.
    def no_model(*a, **k):
        raise RuntimeError("no embedding model in this test")
    monkeypatch.setattr("packages.settings.services.embedding_service.encode_documents", no_model)
    nds._EMB_CACHE.clear()
    yield p.id
    db.close()


def test_job_reads_several_batches_and_skips_known_names(world, monkeypatch):
    calls = []

    def fake_llm(payload, api_key="", timeout=0, db=None):
        calls.append(payload)
        assert payload["json_schema"]["type"] == "array"
        n = len(calls)
        items = [{"name": f"Target {n}", "description": "d", "source_hint": "s", "confidence": "high"},
                 {"name": "Grow EBITDA margin", "description": "d", "source_hint": "s", "confidence": "high"},
                 {"name": "string", "description": "string", "source_hint": "string", "confidence": "low"}]
        return {"content": [{"text": json.dumps(items)}]}

    monkeypatch.setattr("core.pipeline._anthropic.llm_call", fake_llm)
    job = nds.start(world, "business_target", "k", None)
    for _ in range(300):
        job = nds.get_job(job["job_id"])
        if job["status"] != "running":
            break
        time.sleep(0.05)
    assert job["status"] == "done" and job["total"] >= 3 and len(calls) == job["total"]
    names = [s["name"] for s in job["suggestions"]]
    assert names == [f"Target {i}" for i in range(1, job["total"] + 1)]
    assert "grow ebitda margin" in json.dumps(calls[-1]["messages"])     # known names listed in the prompt


def _wait(job_id):
    for _ in range(200):
        job = nds.get_job(job_id)
        if job["status"] == "running":
            time.sleep(0.03)
            continue
        return job


def test_rounds_pause_then_continue_without_losing_anything(world, monkeypatch):
    calls = []

    def fake_llm(payload, api_key="", timeout=0, db=None):
        calls.append(1)
        return {"content": [{"text": json.dumps([{"name": f"Target {len(calls)}", "description": "d",
                                                  "source_hint": "s", "confidence": "high"}])}]}

    monkeypatch.setattr("core.pipeline._anthropic.llm_call", fake_llm)
    monkeypatch.setattr(nds, "MAX_BATCHES", 2)
    job = _wait(nds.start(world, "business_target", "k", None)["job_id"])
    assert job["total"] > 2
    assert job["status"] == "paused" and job["done"] == 2 and job["passages_read"] < job["passages_relevant"]
    while job["status"] == "paused":
        job = _wait(nds.resume(job["job_id"])["job_id"])
    assert job["status"] == "done" and job["done"] == job["total"]
    assert job["passages_read"] == job["passages_relevant"]
    assert len(job["suggestions"]) == job["total"] == len(calls)


def test_semantic_ranking_catches_passages_without_cue_words(world, monkeypatch):
    """A passage with no cue word but close in meaning to the level is relevant (fake embeddings)."""
    from core.database import SessionLocal
    from core.models import DocumentPassage, ProjectDocument
    db = SessionLocal()
    doc = db.query(ProjectDocument).first()
    hidden = DocumentPassage(document_id=doc.id, section_title="Letter from the chairman",
                             content="We will double the share of renewables in our energy mix.")
    db.add(hidden); db.commit(); hid = hidden.id

    def fake_docs(model_id, texts):
        return [[1.0, 0.0] if "renewables" in t else [0.0, 1.0] for t in texts]

    monkeypatch.setattr("packages.settings.services.embedding_service.encode_documents", fake_docs)
    monkeypatch.setattr("packages.settings.services.embedding_service.encode_queries",
                        lambda m, qs: [[1.0, 0.0] for _ in qs])
    monkeypatch.setattr("packages.documents.services.vector_index_service._resolve_model_id_for", lambda pid: "fake")
    nds._EMB_CACHE.clear()
    passages, considered, stats = nds.ranked_passages(db, doc.project_id, "business_target")
    assert stats["semantic"] and stats["by_meaning_only"] == 1
    pos = next(i for i, p in enumerate(passages) if p["content"].startswith("We will double"))
    assert pos < 10                                   # read in the first batch, not left at the end
    db.close()


def test_keywords_only_when_no_embedding_model(world, monkeypatch):
    from core.database import SessionLocal
    def boom(*a, **k):
        raise RuntimeError("No module named 'sentence_transformers'")
    monkeypatch.setattr("packages.settings.services.embedding_service.encode_documents", boom)
    nds._EMB_CACHE.clear()
    db = SessionLocal()
    passages, considered, stats = nds.ranked_passages(db, world, "business_target")
    assert not stats["semantic"] and stats["by_keywords"] == len(passages) == considered
    db.close()
