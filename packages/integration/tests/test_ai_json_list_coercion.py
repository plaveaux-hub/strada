"""safe_json_field(expect_type=list) and AI discovery suggestions (empty row bug, 25 Nov 2026).

A model in JSON mode with nothing to return answers {} — it used to become one empty suggestion
in "Discover Business Targets from Documents".
"""
import json

from core.ai_json import safe_json_field
from api.routes.nodes import _clean_suggestions


def L(obj):
    return safe_json_field(json.dumps(obj), default=[], expect_type=list)


def test_empty_object_is_nothing_found():
    assert L({}) == []


def test_object_of_blanks_is_nothing_found():
    assert L({"name": "", "description": None}) == []


def test_envelope_is_unwrapped():
    items = [{"name": "Grow EBITDA"}, {"name": "Cut emissions"}]
    assert L({"business_targets": items}) == items
    assert L({"items": []}) == []


def test_index_keyed_collection_still_coerced():
    assert L({"0": {"name": "A"}, "1": {"name": "B"}}) == [{"name": "A"}, {"name": "B"}]


def test_single_flat_item_still_wrapped():
    assert L({"name": "Grow EBITDA", "confidence": "high"}) == [{"name": "Grow EBITDA", "confidence": "high"}]


def test_plain_list_unchanged():
    assert L([{"name": "A"}]) == [{"name": "A"}]


def test_clean_suggestions_drops_unnamed_and_normalises_keys():
    raw = [{}, "text", {"Name": "  Grow EBITDA ", "Description": "x"}, {"name": ""}]
    assert _clean_suggestions(raw) == [{"name": "Grow EBITDA", "description": "x"}]


def test_clean_suggestions_roadmap_key():
    raw = [{"node_name": "A"}, {"node_id": 4, "node_name": "B"}]
    assert _clean_suggestions(raw, required="node_id") == [{"node_id": 4, "node_name": "B"}]


# ── Passage selection for discovery (no BT found because only the first 60 passages were read) ──
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session as _S
from sqlalchemy.pool import StaticPool

from core.models import Base, Project, ProjectDocument, DocumentPassage, User
from api.routes.nodes import _select_passages


@pytest.fixture()
def db():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    with _S(eng) as s:
        yield s


def _doc(db, pid, name, texts):
    u = db.query(User).first()
    if u is None:
        u = User(username="t", display_name="T", password_hash="x"); db.add(u); db.flush()
    d = ProjectDocument(project_id=pid, filename=name, uploaded_by=u.id)
    db.add(d); db.flush()
    for i, t in enumerate(texts):
        db.add(DocumentPassage(document_id=d.id, content=t, section_title=f"S{i}"))
    db.flush()
    return d


def test_strategic_passages_beyond_the_first_60_are_read(db):
    p = Project(name="P"); db.add(p); db.flush()
    _doc(db, p.id, "ops.docx", [f"Valve {i} was inspected and lubricated." for i in range(80)])
    _doc(db, p.id, "strategy.pdf", ["Our strategic ambition: reduce CO2 emissions by 30% by 2030 and grow EBITDA margin."])
    picked, considered = _select_passages(db, p.id, "business_target")
    assert considered == 81
    assert any("strategic ambition" in x.content for x in picked)


def test_no_padding_with_irrelevant_passages(db):
    p = Project(name="P"); db.add(p); db.flush()
    _doc(db, p.id, "a.docx", ["Our objective is to increase revenue by 10% by 2027."] + ["Lorem ipsum."] * 5)
    picked, _ = _select_passages(db, p.id, "business_target")
    assert [x.content for x in picked] == ["Our objective is to increase revenue by 10% by 2027."]


def test_ollama_json_format_follows_the_prompt():
    from core.pipeline._anthropic import _json_format_for, _ARRAY_SCHEMA
    assert _json_format_for("... Return ONLY a valid JSON array. Return [] if nothing.") == _ARRAY_SCHEMA
    assert _json_format_for("Return ONLY a JSON object with keys a, b (b is an array).") == "json"
    assert _json_format_for("Answer in JSON.") == "json"


def test_every_array_prompt_in_the_code_gets_the_array_schema():
    """dc_matrix says 'return a JSON object' per item, then 'Return ONLY a JSON array'."""
    from core.pipeline._anthropic import _json_format_for, _ARRAY_SCHEMA
    assert _json_format_for("For each relationship found, return a JSON object. Return ONLY a JSON array, no prose.") == _ARRAY_SCHEMA
    assert _json_format_for("Respond ONLY with a JSON array, one object per input item") == _ARRAY_SCHEMA
    assert _json_format_for("Return a JSON array of signal objects. Empty array [] if none.") == _ARRAY_SCHEMA


def test_template_echo_is_dropped():
    """qwen3 4B copied the JSON template: {"name": "string", "confidence": "high|medium|low"}."""
    raw = [{"name": "string", "description": "string", "source_hint": "string", "confidence": "high|medium|low"},
           {"name": "Cut refinery CO2 by 30% by 2030", "description": "d", "source_hint": "s", "confidence": "high"}]
    assert [s["name"] for s in _clean_suggestions(raw)] == ["Cut refinery CO2 by 30% by 2030"]


def test_json_schema_never_reaches_anthropic(monkeypatch):
    import core.pipeline._anthropic as a
    sent = {}

    class R:
        status_code = 200
        headers = {}
        def json(self): return {"content": [{"text": "[]"}], "usage": {}}
        def raise_for_status(self): pass

    def fake_post(url, headers=None, json=None, timeout=None):
        sent.update(json); return R()
    monkeypatch.setattr(a.httpx, "post", fake_post)
    try:
        a._call_anthropic("k", {"messages": [], "json_schema": {"type": "array"}}, 5, 0, None)
    except Exception:
        pass
    assert "json_schema" not in sent
