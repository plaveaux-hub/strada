"""Expert diagnosis X-7: AI proposals with literal quotes, capped confidence and provenance (llm stubbed)."""
import json

import pytest

from core.models import DiagAISuggestion, DocumentPassage, DOMNode, ProjectDocument, User
from packages.diagnosis.services import ai_service as ai
from packages.diagnosis.services import diagnosis_service as dsv
from packages.diagnosis.services import intake_service as intake
from packages.integration.tests.test_diagnosis import world  # noqa: F401  (fixture)


@pytest.fixture
def corpus(db_session, world):
    user = db_session.query(User).first()
    label = db_session.get(DOMNode, world["e1"]).label_en
    out = []
    for i, txt in enumerate((f"Audit 2026: {label} is not in place; no owner has been named for any domain.",
                             f"The board notes that {label} remains a gap after the Legacy estate review.")):
        d = ProjectDocument(project_id=world["pid"], uploaded_by=user.id, filename=f"a{i}.docx", title=f"Audit {i}",
                            file_type="docx", file_size=10, status="parsed", passage_count=1)
        db_session.add(d)
        db_session.flush()
        db_session.add(DocumentPassage(document_id=d.id, content=txt, paragraph_index=0))
        out.append(txt)
    db_session.commit()
    return out


def test_evidence_needs_a_literal_quote_and_is_capped(db_session, world, corpus, monkeypatch):
    intake.generate_hypotheses(db_session, world["pid"], world["a"])
    h = next(h for h in intake.hypotheses(db_session, world["a"]) if h.dc_anchor_id == world["e1"])
    reply = {"items": [{"stance": "supports", "quote": "no owner has been named for any domain", "confidence": "high",
                        "rationale": "the audit says so"},
                       {"stance": "contradicts", "quote": "an invented sentence that is nowhere", "confidence": "high"}]}
    monkeypatch.setattr(ai, "_call_llm", lambda *a, **k: json.dumps(reply))
    out = ai.evidence_for(db_session, world["pid"], h.id)
    assert len(out) == 1 and out[0].stance == "supports" and out[0].confidence == "medium"   # 2 docs → medium, never high
    assert json.loads(out[0].provenance)["prompt_version"] == ai.PROMPT_VERSION
    db_session.refresh(h)
    assert h.verdict == "unknown"                                                # a proposal, not a verdict


def test_patterns_and_narrative(db_session, world, corpus, monkeypatch):
    pid = world["pid"]
    monkeypatch.setattr(ai, "_call_llm", lambda *a, **k: json.dumps(
        {"items": [{"pattern_id": world["legacy"], "quote": "after the Legacy estate review", "confidence": "medium"},
                   {"pattern_id": 99999, "quote": "after the Legacy estate review"}]}))
    sug = ai.suggest_patterns(db_session, pid)
    assert [s.pattern_id for s in sug] == [world["legacy"]]
    run = dsv.run(db_session, pid)
    fid = dsv.findings(db_session, run.id)[0].id
    monkeypatch.setattr(ai, "_call_llm", lambda *a, **k: json.dumps({"text": f"The main gap [F{fid}]. A risk [R424242]."}))
    n = ai.narrative(db_session, pid)
    prov = json.loads(n.provenance)
    assert prov["unknown_ids"] == ["R424242"] and n.confidence == "low"
    ai.set_status(db_session, pid, n.id, "ignored")
    assert db_session.get(DiagAISuggestion, n.id).status == "ignored"


def test_ai_page(auth_client, db_session, world, corpus, monkeypatch):
    pid = world["pid"]
    monkeypatch.setattr(ai, "_call_llm", lambda *a, **k: json.dumps({"items": []}))
    r = auth_client.post(f"/projects/{pid}/diagnosis/ai/patterns", follow_redirects=False)
    assert r.status_code == 303 and "notice=" in r.headers["location"]
    assert auth_client.get(f"/projects/{pid}/diagnosis/ai").status_code == 200
    assert auth_client.post(f"/projects/{pid}/diagnosis/ai/unknown", follow_redirects=False).status_code == 404
