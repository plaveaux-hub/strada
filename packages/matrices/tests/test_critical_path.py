"""Critical path of realizations against the Data Capabilities they need (pure part)."""
from packages.matrices.services.critical_path_service import compute

PPSD = ("people", "process", "system", "data")


def _eff(re, dc, lvl, m):
    return [{"re": re, "dc": dc, "dim": d, "lvl": lvl, "m": m} for d in PPSD]


def _data(**over):
    d = {
        "res": [  # months are absolute indices
            {"id": 1, "name": "A builds Y", "subtype": "programme", "lifecycle": "approved", "s": 0, "e": 5},
            {"id": 2, "name": "B uses Y", "subtype": "mvp", "lifecycle": "proposed", "s": 1, "e": 6},
            {"id": 3, "name": "C uses X", "subtype": "mvp", "lifecycle": "proposed", "s": 0, "e": 3},
            {"id": 4, "name": "D raises Z", "subtype": "dc_initiative", "lifecycle": "proposed", "s": 8, "e": 12},
        ],
        "unplanned": [],
        "effects": _eff(1, "Y", 1, 2) + _eff(4, "Z", 2, 10),
        "links": [
            {"re": 2, "dc": "Y", "rel": "required", "crit": "critical_path", "lvl": 1, "lvl_default": False, "idf": 5},
            {"re": 3, "dc": "X", "rel": "required", "crit": "standard", "lvl": 1, "lvl_default": True, "idf": None},
            {"re": 3, "dc": "W", "rel": "required", "crit": "standard", "lvl": 1, "lvl_default": True, "idf": None},
        ],
        "current": {"X": {d: "basic" for d in PPSD}},
        "precedence": [{"a": "Z", "b": "Y", "for_level": None, "min": None, "w": 4}],
        "ancestors": {}, "dcs": {k: {"id": k, "label": k, "dom": "MANAGE", "level": ""} for k in "XYZW"},
        "profiles": ({}, {}),
    }
    d.update(over)
    return d


def _dep(sch, re, dc):
    return next(x for x in sch["deps"] if x["re"] == re and x["dc"] == dc)


def test_plan_conflict_and_honoured_schedule():
    out = compute(_data())
    plan, hon = out["plan"], out["honoured"]
    b = _dep(plan, 2, "Y")
    assert (b["status"], b["from"], b["ready"], b["slack"]) == ("dep", 1, 3, -2)   # B starts 2 months too early
    assert hon["start"]["2"] == 3 and hon["end"] == 12
    assert _dep(plan, 3, "X")["status"] == "baseline"                            # X already holds Basic
    assert _dep(plan, 3, "W")["status"] == "gap"                                 # nobody brings W


def test_derived_dependency_from_dom_precedence():
    d = _dep(compute(_data())["plan"], 4, "Y")
    assert d["kind"] == "derived" and d["via"] == "Z" and d["lvl"] == 1 and d["from"] == 1 and d["slack"] == 5


def test_critical_chain_and_float():
    data = _data(res=[r if r["id"] != 4 else {**r, "s": 3, "e": 12} for r in _data()["res"]])
    hon = compute(data)["honoured"]
    assert hon["chain"] == [1, 4]                     # D waits for A's effect, and D ends last
    assert hon["float"]["4"] == 0 and hon["float"]["1"] == 0 and hon["float"]["3"] > 0


def test_what_if_delay_pushes_dependants():
    out = compute(_data(), delays={1: 4})              # A four months late: its effect moves to month 6
    assert _dep(out["honoured"], 2, "Y")["ready"] == 7
    assert out["honoured"]["start"]["4"] == 8          # D still had float (needs Y from month 7)


def test_readiness_profile_decides_when_a_level_is_held():
    # a project profile for Y at Basic asks only for Data: one effect on Data is enough
    prof = ({("Y", "basic"): {"mins": {"people": None, "process": None, "system": None, "data": "basic"},
                              "source": "project", "why": ""}}, {})
    data = _data(effects=[{"re": 1, "dc": "Y", "dim": "data", "lvl": 1, "m": 1}], profiles=prof)
    assert _dep(compute(data)["plan"], 2, "Y")["ready"] == 2


def test_timeline_steps_follow_effects():
    tl = compute(_data())["plan"]["timelines"]["Y"]
    assert tl[0]["lvl"] == 0 and tl[-1]["lvl"] == 1 and tl[-1]["m"] == 3 and tl[-1]["re"] == 1


def test_weak_dom_dependency_does_not_hold_a_start_back():
    data = _data(precedence=[{"a": "Z", "b": "Y", "for_level": None, "min": None, "w": 3}])
    assert not [x for x in compute(data)["plan"]["deps"] if x["kind"] == "derived"]


def test_derived_need_met_by_the_realization_itself_is_internal():
    data = _data(effects=_eff(4, "Y", 1, 9) + _eff(4, "Z", 2, 10))
    d = _dep(compute(data)["plan"], 4, "Y")
    assert d["status"] == "internal"


def test_realizations_needing_each_other_are_co_dependent():
    # A needs W from D, D raises Z which strongly depends on Y brought by A: A and D need each other
    data = _data(effects=_eff(1, "Y", 1, 2) + _eff(4, "Z", 2, 10) + _eff(4, "W", 1, 9),
                 links=_data()["links"] + [{"re": 1, "dc": "W", "rel": "required", "crit": "standard", "lvl": 1,
                                             "lvl_default": False, "idf": None}])
    hon = compute(data)["honoured"]
    assert [1, 4] in hon["cycles"]
    assert hon["start"]["1"] == 0                       # not pushed by its co-dependent partner
