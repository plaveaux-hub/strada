"""Expert diagnosis X-8: calibration on the use-case library (SPEC §12).

The two use-case libraries (2,000 cases) are test material only, never a project seed. Each sampled case
becomes a synthetic project:
  - the target anchors are required at On Par by an obligation of an external change;
  - the reusable capabilities are held at On Par, everything else is absent;
  - the critical enablers are recorded with their contribution (project refinement of enabled_by);
  - the weak capabilities of the gaps are “typically weak” signatures of the starting position, left unknown.

The engine must reproduce:
  - the expected gaps: D-02 for every critical enabler ≥ 60 % that is not reusable, D-03 for the weak ones
    on the critical path;
  - the staircase: an enabler's increment to its threshold comes before the target's next increment, and the
    proposed roadmap shows no tunnel effect (D-08 finds nothing);
  - the order of risk bands: bands never decrease as the score grows.

By default a fixed sample of 12 cases runs (every 167th). STRADA_CALIBRATION_ALL=1 runs the 2,000.
"""
import csv
import gzip
import io
import json
import os
import re
from datetime import date, timedelta
from pathlib import Path

import pytest

from core.models import DiagFinding, DOMNode, Project, User
from core.models.citizenship.dc_state import DCStateIndicator
from packages.diagnosis.services import diagnosis_service as dsv
from packages.diagnosis.services import intake_service as intake
from packages.diagnosis.services import risk_service as rk
from packages.diagnosis.services import roadmap_service as rm
from packages.diagnosis.services import sequence_service as seq
from packages.readiness.services import relations_service as rel

pytestmark = pytest.mark.slow

DATA = Path(__file__).parent / "data" / "dom_use_cases_2000.csv.gz"
ANCHOR = r"[A-Z]+\.L2\.\d+\.L3\.\d+"


def _cases():
    with gzip.open(DATA, "rb") as fh:
        rows = list(csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8-sig")))
    return rows if os.environ.get("STRADA_CALIBRATION_ALL") else rows[::167][:12]


SHORT = {"B": "BUILD", "G": "GOVERN", "M": "MANAGE", "R": "RUN"}


def _long(code: str) -> str:
    """'M2.6' (second library) → 'MANAGE.L2.2.L3.6'; a full anchor id is kept."""
    m = re.fullmatch(r"([BGMR])(\d+)\.(\d+)", code)
    return f"{SHORT[m.group(1)]}.L2.{m.group(2)}.L3.{m.group(3)}" if m else code


def _parse(case: dict) -> dict:
    targets = re.findall(ANCHOR, case["target_dc_anchors"])
    enablers = [(e, int(p), _long(t)) for e, p, t in
                re.findall(rf"({ANCHOR})[^()|]*\((\d+) % for ({ANCHOR}|[BGMR]\d+\.\d+)\)", case["critical_enablers"])]
    weak = [a for a, what in re.findall(rf"({ANCHOR})[^()|]*\(([^)]*)\)", case["gaps"]) if "weak" in what]
    reusable = re.findall(ANCHOR, case["reusable_capabilities"])
    return {"targets": targets, "enablers": enablers, "weak": weak, "reusable": reusable}


def _build(db, admin, case, known):
    c = _parse(case)
    c = {k: [x for x in v if (x[0] if isinstance(x, tuple) else x) in known
             and (not isinstance(x, tuple) or x[2] in known)] for k, v in c.items()}
    p = Project(name=f"Calibration {case['use_case_id']}", client=case["industry"], description="", owner_id=admin.id)
    db.add(p)
    db.commit()
    for a in c["reusable"]:
        for dim in ("people", "process", "system", "data"):
            db.add(DCStateIndicator(project_id=p.id, dc_anchor_id=a, dimension="ppsd", ppsd_sub=dim,
                                    current_value="on_par", current_level="on_par"))
    for e, pct, t in c["enablers"]:
        if e != t:
            rel.save_refinement(db, p.id, source=e, target=t, relation_type="enabled_by", action="add",
                                weight=pct, why=f"{case['use_case_id']} critical enabler")
    db.commit()
    ext = intake.save_pattern(db, p.id, kind="external_change", name=case["use_case_title"][:200],
                              source_note=case["regulatory_drivers"] or "use case")
    intake.save_obligation(db, p.id, ext.id, obligation=case["objective"][:300], target_anchors=c["targets"],
                           required_level="on_par", due_date=date.today() + timedelta(days=365))
    start = intake.save_pattern(db, p.id, kind="starting_position", name=(case["category"] or "Start")[:200])
    for a in set(c["weak"]):
        intake.add_signature(db, p.id, start.id, dc_anchor_id=a, role="typically_weak", why="use-case gap")
    a = intake.new_assessment(db, p.id, name=case["use_case_id"])
    intake.select_pattern(db, p.id, a.id, ext.id, "programme objective")
    intake.select_pattern(db, p.id, a.id, start.id, case["starting_situation"][:300] or "starting position")
    intake.generate_hypotheses(db, p.id, a.id)
    return p.id, c


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c["use_case_id"])
def test_case_reproduces_gaps_staircase_and_bands(client, db_session, case):
    admin = db_session.query(User).filter(User.username == "admin").first()
    known = {n.id for n in db_session.query(DOMNode.id).filter(DOMNode.level == "l3_sub_capability")}
    pid, c = _build(db_session, admin, case, known)
    if not c["targets"]:
        pytest.skip("no known target anchor")
    run = dsv.run(db_session, pid)
    keys = {f.key: f for f in db_session.query(DiagFinding).filter(DiagFinding.run_id == run.id)}
    reusable, targets = set(c["reusable"]), set(c["targets"])

    # expected gaps
    for e, pct, t in c["enablers"]:
        if pct >= 60 and e not in reusable and t in targets and e != t:
            assert f"D-02|{t}|{e}" in keys, (case["use_case_id"], t, e)
    critical = targets | {e for e, pct, t in c["enablers"] if pct >= 60 and t in targets}
    for w in set(c["weak"]) & critical:
        if w not in reusable:
            assert f"D-03|{w}" in keys, (case["use_case_id"], w)

    # the staircase
    s = seq.sequence(db_session, pid)
    wave_of = {(i["dc"], i["to"]): w["number"] for w in seq.waves(db_session, s.id) for i in w["increments"]}
    for e, pct, t in c["enablers"]:
        if pct >= 60 and t in targets and e not in reusable and e != t and (t, "on_par") in wave_of:
            assert wave_of[(e, "basic")] < wave_of[(t, "on_par")], (case["use_case_id"], e, t)
            if (e, "on_par") in wave_of and e not in targets:                  # never waits for the enabler's end
                assert wave_of[(e, "on_par")] >= wave_of[(t, "on_par")] or \
                    any(x[0] == e and x[2] != t for x in c["enablers"]), (case["use_case_id"], e, t)
    rm.propose(db_session, pid, s.id, start=date.today().replace(day=1) + timedelta(days=40), whatif=False)
    run2 = dsv.run(db_session, pid)
    tunnels = db_session.query(DiagFinding).filter(DiagFinding.run_id == run2.id, DiagFinding.rule_id == "D-08").all()
    assert tunnels == [], [json.loads(f.facts) for f in tunnels]

    # the order of risk bands
    rk.generate(db_session, pid)
    reg = rk.register(db_session, pid)
    order = {"low": 0, "medium": 1, "high": 2, "critical": 3}
    ranked = sorted((it["score"], order[it["band"]]) for it in reg["items"])
    assert all(a[1] <= b[1] for a, b in zip(ranked, ranked[1:])), ranked
    for it in reg["items"]:
        cmp = it["c"]
        assert it["r"].probability == max(1, min(5, cmp["P_gap"] + cmp["P_dependency"] + cmp["P_pattern"]
                                                 - cmp["P_evidence"]))
        assert it["r"].impact == max(cmp["I_exposure"], cmp["I_nature"])
