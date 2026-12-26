"""TIF timeline of a DC: everything on the organisation's timeline (17 November 2026)."""
from datetime import date

from core.models import (
    AnalysisRun, CollectionRun, DCStateHistory, DecisionCase, DocumentPassage, DOMNode, Project,
    ProjectDocument, Signal, SignalTension, User,
)
from packages.tif.services.timeline_service import _pack, build_dc_timeline, dcs_with_signals


def test_packing_keeps_overlapping_items_on_separate_rows():
    rows = _pack([{"x0": 0, "x1": 10}, {"x0": 5, "x1": 20}, {"x0": 12, "x1": 30}])
    assert [[i["x0"] for i in r] for r in rows] == [[0, 12], [5]]


def _world(db):
    user = db.query(User).first()
    p = Project(name="Timeline")
    db.add(p)
    db.commit()
    dc, other_dc = [d.id for d in db.query(DOMNode).filter(DOMNode.level == "l2_capability").order_by(DOMNode.id).limit(2)]
    doc = ProjectDocument(project_id=p.id, uploaded_by=user.id, filename="s.docx", title="Strategy",
                          status="parsed", document_date="2023-02")
    db.add(doc)
    db.commit()
    passage = DocumentPassage(document_id=doc.id, content="...", page_number=1)
    run = AnalysisRun(project_id=p.id, launched_by=user.id, run_number=1)
    db.add_all([passage, run])
    db.commit()

    def sig(**kw):
        kw.setdefault("status", "validated")
        kw.setdefault("dc_anchor_id", dc)
        s = Signal(project_id=p.id, analysis_run_id=run.id, source_passage_id=passage.id, description="x",
                   ppsd_dimension=kw.pop("dim", "data"), **kw)
        db.add(s)
        db.commit()
        return s
    return p, dc, other_dc, sig


def test_the_timeline_places_signals_history_collections_and_decisions(auth_client, db_session):
    p, dc, other_dc, sig = _world(db_session)
    past = sig(direction="degradation", valid_from="2023", valid_to="2023", stated_on="2023-02")
    plan = sig(direction="reinforcement", temporality="planned", valid_from="2024", valid_to="2026",
               stated_on="2023-02", dim="people")
    event = sig(direction="degradation", valid_from="2025-09-28", valid_to="2025-09-28", stated_on="2025-10")
    open_end = sig(valid_from="2026", valid_to=None, dim="people")
    old = sig(valid_from="2024", valid_to="2025", temporal_status="superseded", superseded_on="2025-05")
    sig(valid_from=None, valid_to=None)                                   # undated: counted, not drawn
    sig(valid_from="2024", valid_to="2024", status="proposed")            # not validated: not shown
    sig(valid_from="2024", valid_to="2024", dc_anchor_id=other_dc)        # another DC
    t = SignalTension(project_id=p.id, signal_a_id=past.id, signal_b_id=event.id, dc_anchor_id=dc, status="active")
    db_session.add(t)
    db_session.add(DCStateHistory(project_id=p.id, dc_anchor_id=dc, dimension="current_level", ppsd_sub="data",
                                  previous_value="not_set", new_value="basic", effective_on="2023-12-31"))
    db_session.add(CollectionRun(project_id=p.id, period_label="2024", period_start="2024", period_end="2024",
                                 status="draft"))
    db_session.commit()
    db_session.add(DecisionCase(project_id=p.id, title="Fix it", tension_id=t.id, status="draft"))
    db_session.commit()

    tl = build_dc_timeline(db_session, p.id, dc, today=date(2026, 11, 17))
    assert [y["year"] for y in tl["years"]] == [2023, 2024, 2025, 2026]
    assert tl["counts"] == {"signals": 5, "undated": 1, "tensions": 1, "planned": 1, "superseded": 1}
    items = {i["id"]: i for lane in tl["lanes"] for row in lane["rows"] for i in row}
    assert set(items) == {past.id, plan.id, event.id, open_end.id, old.id}
    assert {lane["dimension"] for lane in tl["lanes"]} == {"people", "data"}
    assert items[event.id]["point"] and items[past.id]["tension"] and items[event.id]["tension"]
    assert items[plan.id]["planned"] and items[plan.id]["link_x"] is not None      # written before its period
    assert items[plan.id]["position"] == "present"
    assert items[open_end.id]["open_end"] and items[open_end.id]["x1"] == 100.0
    assert items[old.id]["superseded"] and items[old.id]["x_superseded"] is not None
    assert tl["history"][0]["new"] == "basic" and tl["history"][0]["day"] == "2023-12-31"
    assert tl["collections"][0]["label"] == "2024" and tl["decisions"][0]["title"] == "Fix it"
    assert 0 < tl["x_today"] < 100

    assert [d[0] for d in dcs_with_signals(db_session, p.id)] == [dc, other_dc]
    page = auth_client.get(f"/projects/{p.id}/tif/timeline?dc={dc}")
    assert page.status_code == 200 and "TIF timeline" in page.text
    assert f"#sig-{past.id}" in page.text and "undated, not shown" in page.text
    assert auth_client.get(f"/projects/{p.id}/tif/timeline?dc=UNKNOWN").status_code == 200   # falls back
    assert "/tif/timeline" in auth_client.get(f"/projects/{p.id}/tif").text


def test_the_timeline_page_without_dated_signals(auth_client, db_session):
    p = Project(name="Empty timeline")
    db_session.add(p)
    db_session.commit()
    page = auth_client.get(f"/projects/{p.id}/tif/timeline")
    assert page.status_code == 200 and "No dated validated signal yet" in page.text


def test_the_timeline_draws_what_if_projected_levels(auth_client, db_session):
    from core.models.citizenship.dc_state import DCStateIndicator
    from packages.tif.services.timeline_service import projected_events
    from packages.whatif.services import scenario_service as wsv
    p, dc, _other, sig = _world(db_session)
    sig(valid_from="2024", valid_to="2024")
    db_session.add(DCStateIndicator(project_id=p.id, dc_anchor_id=dc, dimension="ppsd", ppsd_sub="data",
                                    current_value="basic", current_level="basic"))
    db_session.commit()
    sc = wsv.create(db_session, p.id, name="Faster DQ", purpose=None, checkpoints=["2028"], user_id=None)
    wsv.add_mutation(sc, {"type": "set_level", "node": f"a:{dc}", "dimension": "data", "level": "on_par",
                          "date": "2027-06", "why": "programme"})
    db_session.commit()
    proj = projected_events(db_session, p.id, dc, sc.id)
    tl = build_dc_timeline(db_session, p.id, dc, today=date(2026, 11, 17), projection=proj)
    ev = tl["projection"]["events"]
    assert len(ev) == 1 and ev[0]["level"] == "on_par" and ev[0]["assumption"] and ev[0]["day"].startswith("2027-06")
    assert 2027 in [y["year"] for y in tl["years"]]
    page = auth_client.get(f"/projects/{p.id}/tif/timeline?dc={dc}&scenario={sc.id}")
    assert page.status_code == 200 and "Faster DQ" in page.text and "Projected" in page.text
