"""What-If engine on hand-made snapshots (no database)."""
from packages.whatif.services.simulation_service import apply_mutations, compare, run

TODAY = "2026-11-17"


def node(key, kind="anchor", label=None, current=None, target=None, natives=(), anchors=(), own=True):
    cur = current or {}
    tgt = target or {}
    return {"key": key, "kind": kind, "id": key[2:], "label": label or key,
            "levels": {d: {"current": cur.get(d), "target": tgt.get(d)} for d in ("people", "process", "system", "data")},
            "own_levels": own, "natives": list(natives), "anchors": list(anchors)}


def snap(nodes, effects=(), prerequisites=(), res=None, links=(), stake=None):
    return {"project_id": 1, "today": TODAY, "nodes": {n["key"]: n for n in nodes},
            "realizations": res or {}, "links": list(links), "effects": list(effects),
            "prerequisites": list(prerequisites), "waived": [], "stake": stake or {}}


def eff(i, node_, dim, lvl, date, re="1"):
    return {"id": i, "re": re, "node": node_, "dimension": dim, "to_level": lvl, "date": date, "via": None}


def RE(i="1", lifecycle="approved", **kw):
    return {"id": i, "name": f"RE{i}", "hypothetical": False, "lifecycle": lifecycle, "start": "2026-01-01",
            "end": "2027-06-30", "build_budget": None, "running_cost": None, "running_cost_years": None,
            "currency": "EUR", "actuals": 0.0, **kw}


def test_effects_raise_levels_and_checkpoints_report_status():
    s = snap([node("a:DQ", current={"data": "basic"}, target={"data": "on_par"})],
             effects=[eff("e1", "a:DQ", "data", "on_par", "2027-03-31")], res={"1": RE()})
    r = run(s, [], ["2026", "2027"])
    assert [c["met"] for c in r["checkpoints"]] == [0, 1]
    t = r["targets"][0]
    assert t["at"]["2026"]["status"] == "partially_met" and t["at"]["2027"]["status"] == "met"
    assert t["first_met"] == "2027-03-31" and r["last_target_date"] == "2027-03-31" and r["all_targets_met"]


def test_a_prerequisite_holds_an_effect_until_its_source_reaches_the_level_cascade():
    s = snap([node("a:DG", current={"process": "absent"}, target={"process": "basic"}),
              node("a:DQ", current={"process": "basic"}, target={"process": "on_par"})],
             effects=[eff("dq", "a:DQ", "process", "on_par", "2027-03-31"),
                      eff("dg", "a:DG", "process", "basic", "2027-12-31", re="2")],
             prerequisites=[{"source": "a:DG", "target": "a:DQ", "dimension": "all", "min_level": "basic",
                             "why": "no quality without governance", "layer": "taxonomy"}],
             res={"1": RE(), "2": RE("2")})
    r = run(s, [], ["2027-H1", "2028"])
    held = r["held"][0]
    assert held["effect"] == "dq" and held["released"] == "2027-12-31" and held["blockers"][0]["layer"] == "taxonomy"
    dq = next(t for t in r["targets"] if t["node"] == "a:DQ")
    assert dq["at"]["2027-H1"]["status"] == "partially_met" and dq["first_met"] == "2027-12-31"
    assert [(c["node"], c["date"]) for c in r["critical_path"]] == [("a:DG", "2027-12-31"), ("a:DQ", "2027-12-31")]


def test_a_prerequisite_never_met_keeps_the_effect_held_and_mutations_can_unblock_it():
    base = snap([node("a:DG", current={"process": "absent"}),
                 node("a:DQ", current={"process": "basic"}, target={"process": "on_par"})],
                effects=[eff("dq", "a:DQ", "process", "on_par", "2027-03-31")],
                prerequisites=[{"source": "a:DG", "target": "a:DQ", "dimension": "process", "min_level": "basic",
                                "why": "", "layer": "project"}], res={"1": RE()})
    r = run(base, [], ["2028"])
    assert r["held"][0]["released"] is None and not r["all_targets_met"]
    assume = run(base, [{"type": "set_level", "node": "a:DG", "dimension": "process", "level": "basic",
                         "date": "2027-Q2"}], ["2028"])
    assert assume["held"][0]["released"] == "2027-06-30" and assume["all_targets_met"]
    drop = run(base, [{"type": "remove_prereq", "source": "a:DG", "target": "a:DQ", "dimension": "process"}], ["2028"])
    assert drop["held"] == [] and drop["targets"][0]["first_met"] == "2027-03-31"


def test_shift_and_cancel_realizations():
    s = snap([node("a:DQ", current={"data": "basic"}, target={"data": "on_par"})],
             effects=[eff("e1", "a:DQ", "data", "on_par", "2027-03-31")], res={"1": RE()})
    late = run(s, [{"type": "shift_re", "re": "1", "months": 12}], ["2027", "2028"])
    assert late["targets"][0]["first_met"] == "2028-03-31"
    gone = run(s, [{"type": "cancel_re", "re": "1"}], ["2028"])
    assert gone["skipped"][0]["reason"] == "cancelled" and gone["targets"][0]["first_met"] is None


def test_hypothetical_realization_with_effects_links_and_budget():
    s = snap([node("a:DQ", current={"system": "basic"}, target={"system": "on_par"}),
              node("a:MDM", current={"system": "basic"})], res={})
    r = run(s, [{"type": "add_re", "re": "new", "name": "DQ tooling", "start": "2027-Q1", "end": "2027-Q4",
                 "build_budget": 300000, "currency": "EUR", "lifecycle": "approved",
                 "effects": [{"node": "a:DQ", "dimension": "system", "to_level": "on_par"}],
                 "links": [{"node": "a:DQ", "share": 70}, {"node": "a:MDM"}]}], ["2028"])
    assert r["targets"][0]["first_met"] == "2027-12-31"
    assert r["budget"]["per_node"]["a:DQ"]["EUR"]["build"]["allocated"] == 210000.0
    assert r["budget"]["per_node"]["a:MDM"]["EUR"]["build"]["committed"] == 90000.0
    assert r["budget"]["totals"]["EUR"]["build"]["allocated"] == 300000.0


def test_natives_drive_their_anchor_and_receive_its_effects():
    s = snap([node("a:DQ", target={"data": "on_par"}, natives=[{"key": "n:1", "coverage": "full"},
                                                                {"key": "n:2", "coverage": "full"},
                                                                {"key": "n:3", "coverage": "partial"}]),
              node("n:1", "native", "DQ SCADA", current={"data": "basic"}, target={"data": "on_par"},
                   anchors=[{"key": "a:DQ", "coverage": "full"}]),
              node("n:2", "native", "DQ finance", current={"data": "on_par"}, target={"data": "on_par"},
                   anchors=[{"key": "a:DQ", "coverage": "full"}]),
              node("n:3", "native", "DQ HR", current={"data": "absent"}, anchors=[{"key": "a:DQ", "coverage": "partial"}]),
              node("n:9", "native", "Shop-floor data", current={"data": "basic"}, target={"data": "basic"})],
             effects=[eff("e1", "a:DQ", "data", "on_par", "2027-06-30")], res={"1": RE()})
    r = run(s, [], ["2026", "2027"])
    dq = next(t for t in r["targets"] if t["node"] == "a:DQ")
    assert dq["driven_by_natives"] and dq["current"] == "basic"              # the weakest full-coverage native
    assert dq["at"]["2027"]["status"] == "met"                               # the anchor effect reached n:1
    assert r["unanchored"] == ["n:9"]
    assert next(t for t in r["targets"] if t["node"] == "n:9")["at"]["2026"]["status"] == "met"


def test_sufficiency_is_about_the_dcs_at_stake():
    s = snap([node("a:DQ", current={"data": "basic"}, target={"data": "on_par"}),
              node("a:ARCH", current={"data": "basic"}, target={"data": "leading"})],
             effects=[eff("e1", "a:DQ", "data", "on_par", "2027-01-31")], res={"1": RE()},
             stake={"a:DQ": ["Grow EBITDA"]})
    r = run(s, [], ["2027"])
    assert r["sufficient"] is True and r["targets_met_share"] == 0.5        # ARCH not at stake
    r2 = run(s, [{"type": "remove_effect", "effect": "e1"}], ["2027"])
    assert r2["sufficient"] is False


def test_bad_mutations_are_reported_not_raised_and_reversibility():
    s = snap([node("a:DQ", current={"data": "basic"})], res={"1": RE()})
    _, notes = apply_mutations(s, [{"type": "shift_re", "re": "404", "months": 2},
                                   {"type": "nonsense"}, {"type": "set_target", "node": "a:DQ",
                                                          "dimension": "data", "level": "leading"}])
    assert [n["applied"] for n in notes] == [False, False, True]
    r = run(s, [{"type": "set_target", "node": "a:DQ", "dimension": "data", "level": "on_par"},
                {"type": "shift_re", "re": "1", "months": 3}], ["2027"])
    assert r["reversibility"] == 0.5


def test_pareto_front():
    a = {"targets_met_share": 1.0, "last_target_date": "2027-06-30", "reversibility": 0.5,
         "budget": {"totals": {"EUR": {"build": {"allocated": 500.0}}}}}
    b = {**a, "last_target_date": "2028-06-30"}                              # later, otherwise equal: dominated
    c = {**a, "targets_met_share": 0.8, "reversibility": 1.0}               # trade-off: on the front
    out = compare({1: a, 2: b, 3: c})
    assert sorted(out["front"]) == [1, 3] and out["budget_compared"]
