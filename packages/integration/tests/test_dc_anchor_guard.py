"""A signal's DC anchor is a DOM capability or nothing; strong-signal update failures never break a validation;
stakeholder names are names (30 Nov 2026)."""
import json

from core.models import Signal, SignalTension
from packages.documents.services.stakeholder_service import plausible_name
from packages.integration.tests.test_temporality import _dcs, _signal, _world


def test_a_project_node_id_never_stays_a_dc_anchor(client, db_session):
    p, passage, run, _ = _world(db_session, "Anchor guard", coverage_start="2025")
    dc = _dcs(db_session)[0]
    a = _signal(db_session, p, passage, run, dc_anchor_id="440", dc_candidates=json.dumps(["999", dc]))
    b = _signal(db_session, p, passage, run, dc_anchor_id="441")
    c = _signal(db_session, p, passage, run, dc_anchor_id=dc)
    db_session.expire_all()
    assert db_session.get(Signal, a.id).dc_anchor_id == dc          # first real capability among the candidates
    assert db_session.get(Signal, b.id).dc_anchor_id is None        # left for the analyst to anchor
    assert db_session.get(Signal, c.id).dc_anchor_id == dc


def test_the_repair_migration_fixes_stored_signals_and_their_tensions(client, db_session):
    from sqlalchemy import text
    from core.database import engine
    from migrations.m118_signal_dc_anchor_repair import run as repair
    p, passage, run, _ = _world(db_session, "Anchor repair", coverage_start="2025")
    dc = _dcs(db_session)[0]
    a = _signal(db_session, p, passage, run, dc_candidates=json.dumps([dc]))
    b = _signal(db_session, p, passage, run, dc_candidates=json.dumps([dc]))
    c = _signal(db_session, p, passage, run)
    # stored before the guard existed: written behind the ORM's back
    db_session.execute(text("UPDATE signals SET dc_anchor_id = '440' WHERE id IN (:a, :b, :c)"),
                       {"a": a.id, "b": b.id, "c": c.id})
    t1 = SignalTension(project_id=p.id, signal_a_id=a.id, signal_b_id=b.id, dc_anchor_id="440", status="active")
    t2 = SignalTension(project_id=p.id, signal_a_id=a.id, signal_b_id=c.id, dc_anchor_id="440", status="active")
    db_session.add_all([t1, t2])
    db_session.commit()
    out = repair(engine)
    assert out["signals"] >= 3 and out["tensions_moved"] >= 1 and out["tensions_superseded"] >= 1
    db_session.expire_all()
    assert [db_session.get(Signal, x.id).dc_anchor_id for x in (a, b, c)] == [dc, dc, None]
    assert db_session.get(SignalTension, t1.id).dc_anchor_id == dc
    assert db_session.get(SignalTension, t2.id).status == "superseded"
    assert repair(engine)["signals"] == 0                            # idempotent


def test_stakeholder_names_are_names():
    assert plausible_name("Hélène Vasseur*") == "Hélène Vasseur"
    assert plausible_name("Thomas Vandenberghe") == "Thomas Vandenberghe"
    for junk in ("chef de quart", "L'effectif moyen de l'exercice est de 862 ETP",
                 "Les compétences liées aux données ne figurent dans aucun référentiel", ""):
        assert plausible_name(junk) is None
