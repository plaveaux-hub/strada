"""A proposed "new DC" that is not a capability (a risk, a role…) becomes a signal on an existing DC (13 Dec 2026)."""
from core.models import Signal
from core.pipeline.signal_service import NODE_DETECTION_SYSTEM_PROMPT, NODE_DETECTION_USER_PROMPT
from packages.documents.services.signal_service import convert_dc_proposal_to_anchor
from packages.integration.tests.test_temporality import _dcs, _signal, _world


def _proposal(db, name="Senior Data Engineer Retention"):
    p, passage, run, _ = _world(db, f"Convert {name}", coverage_start="2025")
    sig = _signal(db, p, passage, run, dc_anchor_id=None, target_level="DC", action_type="create",
                  proposed_name=name)
    return p, run, sig


def test_the_prompt_says_a_risk_or_a_role_is_not_a_dc():
    prompt = NODE_DETECTION_SYSTEM_PROMPT + NODE_DETECTION_USER_PROMPT
    assert "A risk, a role" in prompt and "never a DC" in prompt


def test_a_proposal_becomes_a_people_signal_on_the_chosen_dc(client, db_session):
    _, _, sig = _proposal(db_session)
    dc = _dcs(db_session)[0]
    assert convert_dc_proposal_to_anchor(db_session, sig, dc, "people", note="A staffing risk.", analyst="Ana") is None
    db_session.commit()
    s = db_session.get(Signal, sig.id)
    assert (s.dc_anchor_id, s.existing_node_id, s.existing_node_type) == (dc, dc, "dom_node")
    assert (s.action_type, s.ppsd_dimension, s.status, s.proposed_name) == ("enrich", "people", "proposed", None)
    assert "Senior Data Engineer Retention" in s.analyst_note and "A staffing risk." in s.analyst_note


def test_only_unanchored_new_dc_proposals_are_converted(client, db_session):
    p, run, sig = _proposal(db_session, "Something else")
    dc = _dcs(db_session)[0]
    assert convert_dc_proposal_to_anchor(db_session, sig, "BT-1", "people")          # not a DOM capability
    assert convert_dc_proposal_to_anchor(db_session, sig, dc, "budget")              # not a PPSD dimension
    sig.dc_anchor_id = dc
    assert convert_dc_proposal_to_anchor(db_session, sig, dc, "people")              # already anchored
    db_session.rollback()


def test_the_route_converts_and_returns_to_the_review(auth_client, db_session):
    p, run, sig = _proposal(db_session, "Data Platform Stability Owner")
    dc = _dcs(db_session)[0]
    r = auth_client.post(f"/projects/{p.id}/documents/signals/{sig.id}/convert-to-dc-signal",
                         data={"dc_anchor_id": dc, "ppsd_dimension": "people", "analyst_note": ""},
                         follow_redirects=False)
    assert r.status_code == 303 and f"/analysis/{run.id}/review" in r.headers["location"]
    db_session.expire_all()
    assert db_session.get(Signal, sig.id).dc_anchor_id == dc
    page = auth_client.get(f"/projects/{p.id}/documents/analysis/{run.id}/review")
    assert page.status_code == 200
