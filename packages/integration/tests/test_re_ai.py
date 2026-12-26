"""
Phase 3: AI proposals on realizations. The LLM is replaced at its single seam (_call_llm); the real
routing through llm_call() is checked separately. The AI proposes, a human decides.
"""
import json
import os

import pytest
from sqlalchemy import create_engine, text

from core.models import DCRELink, DOMActivation, DOMNode, Project, ProjectNode, REEffect, User
from packages.matrices.services import re_ai_service as ai
from packages.matrices.services import re_plan_service as plans

DC = "TAI.L2.1"
DESC = ("The Data Quality programme will create a new data quality capability for SCADA data during 2026 and 2027. "
        "It relies on the existing metadata management capability, which is required.")


@pytest.fixture
def world(db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    for nid, label in ((DC, "Data Quality"), ("TAI.L2.2", "Metadata Management")):
        n = db_session.get(DOMNode, nid)
        if n is None:
            db_session.add(DOMNode(id=nid, level="l2_capability", label_en=label, label_fr=label))
        else:
            n.level = "l2_capability"
    project = Project(name="AI", client="ACME", description="", owner_id=admin.id)
    db_session.add(project)
    db_session.flush()
    for nid in (DC, "TAI.L2.2"):
        db_session.add(DOMActivation(project_id=project.id, dom_node_id=nid, active=True))
    re_ = ProjectNode(project_id=project.id, level="realization", name="DQ programme", description=DESC)
    bare = ProjectNode(project_id=project.id, level="realization", name="Bare RE")
    db_session.add_all([re_, bare])
    db_session.commit()
    return {"admin": admin, "pid": project.id, "re": re_, "bare": bare}


def _llm(monkeypatch, answers):
    """answers: {kind keyword in the task line: dict}. Records the prompts."""
    seen = []

    def fake(system, prompt, db, max_tokens=1500):
        seen.append(prompt)
        for kw, ans in answers.items():
            if kw in prompt.split("\n", 1)[0]:
                return json.dumps(ans) if not isinstance(ans, str) else ans
        return json.dumps({"items": []})
    monkeypatch.setattr(ai, "_call_llm", fake)
    return seen


LINKS = {"items": [
    {"dc_node_id": DC, "dc_action": "creation", "ownership": "data_office", "rationale": "builds a new DQ capability",
     "quote": "will create a new data quality capability for SCADA data", "confidence": "high"},
    {"dc_node_id": "TAI.L2.2", "reliance": "required", "criticality": "critical_path", "rationale": "needs metadata",
     "quote": "relies on the existing metadata management capability", "confidence": "high"},
    {"dc_node_id": "HALLUCINATED", "reliance": "required", "rationale": "x", "quote": "relies on the existing metadata", "confidence": "high"},
    {"dc_node_id": DC, "reliance": "required", "rationale": "x", "quote": "this sentence is not in the text at all", "confidence": "high"},
]}


class TestPropose:
    def test_valid_items_kept_invalid_and_unverifiable_dropped_confidence_capped(self, db_session, world, monkeypatch):
        seen = _llm(monkeypatch, {"links": LINKS})
        out = ai.propose(db_session, project_id=world["pid"], re_node_id=world["re"].id, kinds=["links"])
        assert [p["payload"]["dc_node_id"] for p in out["created"]] == [DC, "TAI.L2.2"]
        assert out["dropped"] == {"unverifiable_quote": 1, "invalid": 1, "duplicate": 0}
        assert out["evidence_tier"] == "description"
        assert {p["confidence"] for p in out["created"]} == {"medium"}          # model said high; the evidence caps it
        assert out["created"][1]["payload"]["criticality"] == "critical_path"
        assert out["created"][0]["llm"]["prompt_version"] == ai.PROMPT_VERSION and out["created"][0]["llm"]["backend"]
        assert "TAI.L2.2 | l2_capability | Metadata Management" in seen[0]
        # proposing is not applying
        assert db_session.query(DCRELink).filter(DCRELink.project_id == world["pid"]).count() == 0

    def test_name_only_evidence_caps_at_low_and_passages_lift_it(self, db_session, world, monkeypatch):
        _llm(monkeypatch, {"links": {"items": [{"dc_node_id": DC, "dc_action": "evolution", "rationale": "r",
                                                "quote": "Realization: Bare RE", "confidence": "high"}]}})
        out = ai.propose(db_session, project_id=world["pid"], re_node_id=world["bare"].id, kinds=["links"])
        assert out["evidence_tier"] == "name_only" and out["created"][0]["confidence"] == "low"
        text_ = "The Bare RE will upgrade data quality tooling across all plants during the next quarter."
        _llm(monkeypatch, {"effects": {"items": [{"dom_node_id": DC, "dimension": "system", "to_level": "on_par",
                                                  "rationale": "r", "quote": "upgrade data quality tooling", "confidence": "high"}]}})
        out = ai.propose(db_session, project_id=world["pid"], re_node_id=world["bare"].id, kinds=["effects"],
                         evidence_text=text_)
        assert out["evidence_tier"] == "documents" and out["created"][0]["confidence"] == "high"

    def test_no_duplicates_of_pending_or_existing(self, db_session, world, monkeypatch):
        _llm(monkeypatch, {"links": LINKS})
        ai.propose(db_session, project_id=world["pid"], re_node_id=world["re"].id, kinds=["links"])
        out = ai.propose(db_session, project_id=world["pid"], re_node_id=world["re"].id, kinds=["links"])
        assert out["created"] == [] and out["dropped"]["duplicate"] == 2

    def test_effects_dates_and_slippage_are_validated_against_the_plan(self, db_session, world, monkeypatch):
        e = {"dom_node_id": DC, "dimension": "data", "to_level": "on_par", "when": "2027-Q2", "rationale": "r",
             "quote": "during 2026 and 2027", "confidence": "medium"}
        bad = dict(e, dimension="money")
        _llm(monkeypatch, {"effects": {"items": [e, bad]},
                           "planned start": {"items": [{"grain": "year", "start": "2026", "end": "2027", "rationale": "r",
                                                "quote": "during 2026 and 2027", "confidence": "medium"},
                                               {"grain": "year", "start": "2028", "end": "2027", "rationale": "r",
                                                "quote": "during 2026 and 2027", "confidence": "medium"}]}})
        out = ai.propose(db_session, project_id=world["pid"], re_node_id=world["re"].id, kinds=["effects", "dates"])
        kinds = [(p["kind"], p["payload"].get("when")) for p in out["created"]]
        assert ("effects", None) in kinds                 # no plan grain yet: the unusable date is dropped, the effect kept
        assert ("dates", None) in kinds and len(out["created"]) == 2 and out["dropped"]["invalid"] == 2
        with pytest.raises(ValueError, match="status text"):
            ai.propose(db_session, project_id=world["pid"], re_node_id=world["re"].id, kinds=["slippage"])
        with pytest.raises(ValueError, match="Unknown proposal kind"):
            ai.propose(db_session, project_id=world["pid"], re_node_id=world["re"].id, kinds=["magic"])

    def test_garbage_from_the_model_is_survivable(self, db_session, world, monkeypatch):
        _llm(monkeypatch, {"links": "```json\n{\"items\": [\"oops\", 3, {\"dc_node_id\": null}]}\n```"})
        out = ai.propose(db_session, project_id=world["pid"], re_node_id=world["re"].id, kinds=["links"])
        assert out["created"] == [] and out["dropped"]["invalid"] == 3
        _llm(monkeypatch, {"links": "not json at all"})
        assert ai.propose(db_session, project_id=world["pid"], re_node_id=world["re"].id, kinds=["links"])["created"] == []


class TestDecisions:
    def _make(self, db, w, monkeypatch, answers, kinds, **kw):
        _llm(monkeypatch, answers)
        return ai.propose(db, project_id=w["pid"], re_node_id=w["re"].id, kinds=kinds, **kw)["created"]

    def test_accept_applies_through_the_manual_services_and_tags_the_source(self, db_session, world, monkeypatch):
        created = self._make(db_session, world, monkeypatch, {"links": LINKS}, ["links"])
        p = ai.accept(db_session, project_id=world["pid"], proposal_id=created[1]["id"], user_id=world["admin"].id)
        link = db_session.query(DCRELink).filter(DCRELink.project_id == world["pid"]).one()
        assert (link.reliance, link.criticality) == ("required", "critical_path") and "AI proposal" in link.notes
        assert p.status == "accepted" and not p.edited and json.loads(p.applied_ref) == {"dc_re_link_id": link.id}
        with pytest.raises(ValueError, match="already accepted"):
            ai.accept(db_session, project_id=world["pid"], proposal_id=created[1]["id"], user_id=None)

    def test_edits_are_applied_and_flagged(self, db_session, world, monkeypatch):
        created = self._make(db_session, world, monkeypatch, {"links": LINKS}, ["links"])
        p = ai.accept(db_session, project_id=world["pid"], proposal_id=created[0]["id"], user_id=world["admin"].id,
                      edits={"dc_action": "rescoping", "ignored_field": 1})
        link = db_session.query(DCRELink).filter(DCRELink.project_id == world["pid"]).one()
        assert link.dc_action == "rescoping" and p.edited and json.loads(p.payload)["dc_action"] == "rescoping"

    def test_effect_and_dates_and_slippage_acceptance(self, db_session, world, monkeypatch):
        plans.upsert_plan(db_session, project_id=world["pid"], re_node_id=world["re"].id, grain="quarter",
                          start="2026-Q1", end="2026-Q4")
        answers = {"effects": {"items": [{"dom_node_id": DC, "dimension": "data", "to_level": "on_par", "when": "2026-Q4",
                                          "rationale": "r", "quote": "during 2026 and 2027", "confidence": "low"}]},
                   "finish later": {"items": [{"new_end": "2027-Q1", "rationale": "vendor late",
                                           "quote": "delivery moves to early 2027", "confidence": "medium"}]}}
        created = self._make(db_session, world, monkeypatch, {"effects": answers["effects"]}, ["effects"])
        ai.accept(db_session, project_id=world["pid"], proposal_id=created[0]["id"], user_id=world["admin"].id)
        e = db_session.query(REEffect).filter(REEffect.project_id == world["pid"]).one()
        assert (e.source, e.to_level, str(e.effect_date)) == ("ai_proposal", "on_par", "2026-12-31")
        created = self._make(db_session, world, monkeypatch, {"finish later": answers["finish later"]}, ["slippage"],
                             evidence_text="Status: the integrator confirmed that delivery moves to early 2027 because of a late vendor.")
        with pytest.raises(ValueError, match="approved"):             # not approved yet: the forecast has no baseline to slip from
            ai.accept(db_session, project_id=world["pid"], proposal_id=created[0]["id"], user_id=1)
        plans.transition(db_session, project_id=world["pid"], re_node_id=world["re"].id, to="approved")
        ai.accept(db_session, project_id=world["pid"], proposal_id=created[0]["id"], user_id=world["admin"].id)
        plan = plans.get_plan(db_session, project_id=world["pid"], re_node_id=world["re"].id)
        assert str(plan.baseline_end) == "2026-12-31" and str(plan.forecast_end) == "2027-03-31"   # baseline untouched
        assert plans.slippage(plan)["days"] == 90

    def test_reject_and_stats(self, db_session, world, monkeypatch):
        created = self._make(db_session, world, monkeypatch, {"links": LINKS}, ["links"])
        ai.reject(db_session, project_id=world["pid"], proposal_id=created[0]["id"], user_id=world["admin"].id, note="wrong DC")
        ai.accept(db_session, project_id=world["pid"], proposal_id=created[1]["id"], user_id=world["admin"].id, edits={"reliance": "helpful", "criticality": None})
        s = ai.stats(db_session, project_id=world["pid"])
        assert s["total"] == {"pending": 0, "accepted": 1, "rejected": 1} and s["acceptance_rate"] == 0.5
        assert s["by_kind"]["links"]["edited"] == 1 and s["by_kind"]["links"]["acceptance_rate"] == 0.5
        assert s["by_confidence"]["medium"]["acceptance_rate"] == 0.5
        with pytest.raises(ValueError, match="already rejected"):
            ai.reject(db_session, project_id=world["pid"], proposal_id=created[0]["id"], user_id=None)


class TestRoutingThroughLlmCall:
    def test_goes_through_llm_call_with_the_backend_config(self, db_session, world, monkeypatch):
        """_call_llm must use core.pipeline._anthropic.llm_call (P0 invariant: confidential text never bypasses it)."""
        import core.pipeline._anthropic as A
        calls = []
        monkeypatch.setenv("STRADA_LLM_BACKEND", "ollama")
        monkeypatch.setattr(A, "llm_call", lambda payload, api_key="", timeout=60.0, db=None:
                            calls.append(payload) or {"content": [{"text": json.dumps({"items": []})}]})
        out = ai.propose(db_session, project_id=world["pid"], re_node_id=world["re"].id, kinds=["links"])
        assert len(calls) == 1 and calls[0]["system"] and "Metadata Management" in calls[0]["messages"][0]["content"]
        assert out["created"] == []

    def test_no_llm_configured_is_a_clear_error(self, db_session, world, monkeypatch):
        monkeypatch.setenv("STRADA_LLM_BACKEND", "anthropic")
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setattr("core.api_helpers.get_api_key", lambda db=None: "")
        with pytest.raises(ValueError, match="No LLM configured"):
            ai.propose(db_session, project_id=world["pid"], re_node_id=world["re"].id, kinds=["links"])

    def test_no_provider_sdk_in_the_service(self):
        src = open(ai.__file__, encoding="utf-8").read()
        assert "import anthropic" not in src and "from anthropic" not in src and "requests.post" not in src


@pytest.fixture
def api(auth_client, storage):
    from packages.matrices.api import v1

    def _db():
        s = storage._session_factory()
        try:
            yield s
        finally:
            s.close()
    app = auth_client._c.app
    app.dependency_overrides[v1._get_db] = _db
    yield auth_client
    app.dependency_overrides.pop(v1._get_db, None)


class TestApi:
    def test_cycle(self, api, world, monkeypatch):
        _llm(monkeypatch, {"links": LINKS})
        base = f"/api/v1/projects/{world['pid']}"
        r = api.post(f"{base}/realizations/{world['re'].id}/ai/propose", json={"kinds": ["links"]})
        assert r.status_code == 200, r.text
        ids = [p["id"] for p in r.json()["data"]["created"]]
        listed = api.get(f"{base}/realizations/{world['re'].id}/ai/proposals", params={"status": "pending"}).json()["data"]
        assert [p["id"] for p in listed] == ids
        assert api.post(f"{base}/ai-proposals/{ids[0]}/reject", json={"note": "no"}).json()["data"]["status"] == "rejected"
        assert api.post(f"{base}/ai-proposals/{ids[1]}/accept", json={}).json()["data"]["status"] == "accepted"
        assert api.post(f"{base}/ai-proposals/{ids[1]}/accept", json={}).status_code == 400
        assert api.get(f"{base}/ai-proposals/stats").json()["data"]["acceptance_rate"] == 0.5

    def test_llm_failure_is_a_502_not_a_crash(self, api, world, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("connection refused")
        monkeypatch.setattr(ai, "_call_llm", boom)
        r = api.post(f"/api/v1/projects/{world['pid']}/realizations/{world['re'].id}/ai/propose", json={"kinds": ["links"]})
        assert r.status_code == 502 and "connection refused" in r.json()["error"]["message"]

    def test_panel_is_on_the_sheet(self, auth_client, world):
        html = auth_client.get(f"/projects/{world['pid']}/nodes/realization/{world['re'].id}").text
        assert "aiPropose" in html and "ai-list" in html


class TestMigration:
    def test_sqlite_and_postgres(self, tmp_path):
        from migrations import m088_re_ai_proposals as m088
        engine = create_engine(f"sqlite:///{tmp_path / 'm088.db'}")
        with engine.begin() as c:
            for t in ("projects", "project_nodes", "users"):
                c.execute(text(f"CREATE TABLE {t} (id INTEGER PRIMARY KEY)"))
        assert m088.run(engine)["status"] == "ok" and m088.run(engine)["status"] == "skipped"
        with engine.begin() as c:
            with pytest.raises(Exception):
                c.execute(text("INSERT INTO re_ai_proposals (project_id, re_node_id, kind, payload) VALUES (1,1,'magic','{}')"))

    @pytest.mark.skipif(not os.environ.get("STRADA_TEST_PG_URL"), reason="set STRADA_TEST_PG_URL")
    def test_postgres(self):
        from sqlalchemy.engine import make_url
        from migrations import m088_re_ai_proposals as m088
        base = make_url(os.environ["STRADA_TEST_PG_URL"])
        admin = create_engine(base, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text("DROP DATABASE IF EXISTS m088_scratch")); c.execute(text("CREATE DATABASE m088_scratch"))
        engine = create_engine(base.set(database="m088_scratch"))
        try:
            with engine.begin() as c:
                for t in ("projects", "project_nodes", "users"):
                    c.execute(text(f"CREATE TABLE {t} (id SERIAL PRIMARY KEY)"))
            assert m088.run(engine)["status"] == "ok" and m088.run(engine)["status"] == "skipped"
        finally:
            engine.dispose()
            with admin.connect() as c:
                c.execute(text("DROP DATABASE IF EXISTS m088_scratch"))
