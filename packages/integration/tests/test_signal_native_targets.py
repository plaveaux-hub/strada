"""Signals attached to native DCs (V75-2 step 3, SPEC-native-dc-review R1–R4): a proposed DC outside the taxonomy
becomes a native mapped to anchors, the signal is attached to it and stays proposed; a signal is attached to
anchors or to natives, never both; a native without anchor receives no signal; a native-attached signal counts for
the native's anchors weighted by the coverage share."""
from core.models import DCMapping, DCNative, Signal, SignalDCTarget
from packages.documents.services import signal_targets_service as st
from packages.integration.tests.test_temporality import _dcs, _signal, _world
from packages.whatif.services import scenario_service as svc


def _proposal(db, name="Data Platform Stability & Resilience"):
    p, passage, run, _ = _world(db, f"Native {name}", coverage_start="2025")
    sig = _signal(db, p, passage, run, dc_anchor_id=None, target_level="DC", action_type="create",
                  proposed_name=name)
    return p, run, sig


def test_a_proposal_becomes_a_native_on_two_anchors(client, db_session):
    p, _, sig = _proposal(db_session)
    a, b = _dcs(db_session, 2)
    assert st.convert_dc_proposal_to_native(
        db_session, sig, native_id=None, name="Data Platform Stability & Resilience",
        anchors=[(a, ["people", "process", "system", "data"]), (b, ["process", "system"])],
        dimension="system", perimeter="platform", analyst="Ana") is None
    db_session.commit()
    s = db_session.get(Signal, sig.id)
    native = db_session.query(DCNative).filter(DCNative.project_id == p.id).one()
    assert (s.status, s.action_type, s.dc_anchor_id, s.ppsd_dimension) == ("proposed", "enrich", None, "system")
    assert st.targets(db_session, s) == [("native", str(native.id))]
    assert st.signal_anchor_weights(db_session, s) == {a: 1.0, b: 0.5}           # R2: 25 % per component
    assert "Data Platform Stability & Resilience" in s.analyst_note


def test_attachment_is_exclusive_and_needs_a_mapped_native(client, db_session):
    p, _, sig = _proposal(db_session, "Something")
    a = _dcs(db_session)[0]
    lonely = svc.save_native(db_session, p.id, native_id=None, name="Lonely", description=None, owner_ou_id=None,
                             user_id=None)
    db_session.flush()
    assert "Map Lonely" in st.attach_to_natives(db_session, sig, [lonely.id])                    # R3
    svc.map_native(db_session, p.id, lonely, dc_id=a, components=["data"])
    assert st.attach_to_natives(db_session, sig, [lonely.id]) is None
    assert st.attach_to_anchors(db_session, sig, [a]) is None                                     # R1: replaces
    rows = db_session.query(SignalDCTarget).filter(SignalDCTarget.signal_id == sig.id).all()
    assert [(r.target_type, r.target_id) for r in rows] == [("anchor", a)] and sig.dc_anchor_id == a
    assert st.attach_to_anchors(db_session, sig, ["BT-1"])                                        # not a DC
    db_session.rollback()


def test_a_signal_without_rows_keeps_its_anchor(client, db_session):
    p, passage, run, _ = _world(db_session, "Plain anchor", coverage_start="2025")
    a = _dcs(db_session)[0]
    sig = _signal(db_session, p, passage, run, dc_anchor_id=a)
    assert st.targets(db_session, sig) == [("anchor", a)] and st.signal_anchor_weights(db_session, sig) == {a: 1.0}


def test_a_legacy_partial_mapping_weighs_half(client, db_session):
    p, _, sig = _proposal(db_session, "Legacy")
    a = _dcs(db_session)[0]
    n = svc.save_native(db_session, p.id, native_id=None, name="Legacy native", description=None,
                        owner_ou_id=None, user_id=None)
    db_session.flush()
    m = DCMapping(project_id=p.id, ou_name="Legacy native", dom_dc_id=a, native_id=n.id, coverage="partial",
                  status="validated")
    db_session.add(m)
    db_session.flush()
    m.covers_people = m.covers_process = m.covers_system = m.covers_data = None    # as m121 leaves a partial one
    db_session.flush()
    assert st.attach_to_natives(db_session, sig, [n.id]) is None
    assert st.signal_anchor_weights(db_session, sig) == {a: 0.5}
    db_session.rollback()


def test_the_route_and_the_review(auth_client, db_session):
    p, run, sig = _proposal(db_session, "Observability & Incident")
    a, b = _dcs(db_session, 2)
    r = auth_client.post(f"/projects/{p.id}/documents/signals/{sig.id}/convert-to-native",
                         data={"name": "Observability & Incident", "anchor_1": a, "covers_1": ["process", "system"],
                               "anchor_2": b, "covers_2": ["process"], "ppsd_dimension": "process"},
                         follow_redirects=False)
    assert r.status_code == 303 and f"/analysis/{run.id}/review" in r.headers["location"]
    db_session.expire_all()
    s = db_session.get(Signal, sig.id)
    assert s.dc_anchor_id is None and st.native_ids(db_session, s)
    page = auth_client.get(f"/projects/{p.id}/documents/analysis/{run.id}/review")
    assert page.status_code == 200 and "Native: Observability &amp; Incident" in page.text
    bad = auth_client.post(f"/projects/{p.id}/documents/signals/{sig.id}/convert-to-native",
                           data={"name": "Again", "ppsd_dimension": "process"}, follow_redirects=False)
    assert bad.status_code == 400                                 # no longer a "new DC" proposal


def test_a_strong_signal_moves_the_level_of_its_natives(client, db_session):
    from api.routes.signal_routes import _strong_signal_on_natives
    from packages.dc_dashboard.services.state_service import get_native_levels
    from core.models import User
    p, _, sig = _proposal(db_session, "Strong native")
    a = _dcs(db_session)[0]
    assert st.convert_dc_proposal_to_native(db_session, sig, native_id=None, name="Strong native",
                                            anchors=[(a, ["people"])], dimension="people") is None
    db_session.commit()
    nid = st.native_ids(db_session, sig)[0]
    _strong_signal_on_natives(db_session, sig, p.id, db_session.query(User).first(), "Ana", "basic", "left")
    db_session.commit()
    assert get_native_levels(db_session, [nid])[nid]["people"].current_level == "basic"
