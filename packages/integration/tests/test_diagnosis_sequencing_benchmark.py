"""Expert diagnosis — sequencing benchmark against the use-case library (SPEC §12, beyond conformance).

The library gives, for every case, the sequencing an expert would propose, in waves of capabilities
("Wave 1 (enablers): M3.4, M3.6; Wave 2 (obligation): …; Wave 3 (context scope): …"). STRADA sequences
increments. For each case and each variant of the parameters, the benchmark compares:

  coverage   share of the library's capabilities that STRADA sequences at all;
  extra      capabilities STRADA sequences that the library does not list (pulled in by OWL relations);
  order      for each pair (a before b in the library) sequenced by both: STRADA has a before b (agree),
             in the same wave (tie) or after (inverse) — by start (first increment) and by end (the
             capability reaches its needed level). No tunnel effect means starts are often tied by design;
             the end order is the one comparable with a library that sequences whole capabilities;
  waves      number of STRADA waves.

Variants: default thresholds (60 % / 75 %, default rule read per increment), threshold 50 and 70 %,
full-rule 60 and 90 %, and the literal default rule ("at least Basic" for every increment).

Runs only with STRADA_SEQ_BENCH=<output.json> (optional STRADA_SEQ_BENCH_N=<cases per library>, default all).
"""
import csv
import gzip
import io
import json
import os
import re
from collections import Counter, defaultdict

import pytest

from datetime import date, timedelta

from core.models import DOMNode, User
from packages.diagnosis.services import diagnosis_service as dsv
from packages.diagnosis.services import sequence_service as seq
from packages.diagnosis.services import intake_service as intake
from packages.integration.tests.test_diagnosis_calibration import ANCHOR, DATA, _build, _long

# STRADA_SEQ_BENCH_SCOPE=1: the capabilities the case puts in scope (its weak foundations and its added scope)
# are required at Basic too, as the library's sequencing builds them; by default only the targets are.
SCOPE = bool(os.environ.get("STRADA_SEQ_BENCH_SCOPE"))


def _add_scope(db, pid, case, c, known):
    scope = (set(c["weak"]) | set(re.findall(ANCHOR, case.get("scope_added") or ""))) & known
    scope -= set(c["reusable"]) | set(c["targets"])
    if not scope:
        return
    pat = intake.save_pattern(db, pid, kind="external_change", name="In-scope foundations",
                              source_note="benchmark")
    intake.save_obligation(db, pid, pat.id, obligation="Build the foundations in scope", target_anchors=sorted(scope),
                           required_level="basic", due_date=date.today() + timedelta(days=730))
    a = intake.current_assessment(db, pid)
    intake.select_pattern(db, pid, a.id, pat.id, "in scope")

OUT = os.environ.get("STRADA_SEQ_BENCH")
pytestmark = [pytest.mark.slow, pytest.mark.skipif(not OUT, reason="benchmark: set STRADA_SEQ_BENCH")]

VARIANTS = {
    "default": {},
    "threshold_50": {"threshold_pct": 50},
    "threshold_70": {"threshold_pct": 70},
    "full_rule_60": {"full_rule_pct": 60},
    "full_rule_90": {"full_rule_pct": 90},
    "literal_rule": {"_literal": True},
}
WAVE = re.compile(r"Wave (\d+) \(([^)]*)\):\s*([^;]*)")
CODE = re.compile(r"[A-Z]+\.L2\.\d+\.L3\.\d+|[BGMR]\d+\.\d+")


def library_waves(case) -> dict:
    out = {}
    for n, label, codes in WAVE.findall(case["sequencing"]):
        for c in CODE.findall(codes):
            out.setdefault(_long(c), (int(n), label.strip()))
    return out


def _cases():
    with gzip.open(DATA, "rb") as fh:
        rows = list(csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8-sig")))
    n = int(os.environ.get("STRADA_SEQ_BENCH_N") or 0)
    if not n:
        return rows
    by = defaultdict(list)
    for r in rows:
        by[r["library"]].append(r)
    return [r for lib in sorted(by) for r in by[lib][:: max(1, len(by[lib]) // n)][:n]]


def _order(lib, wave, pairs):
    agree = tie = inverse = 0
    ex = []
    for a, b in pairs:
        if wave[a] < wave[b]:
            agree += 1
        elif wave[a] == wave[b]:
            tie += 1
        else:
            inverse += 1
            if len(ex) < 3:
                ex.append((a, lib[a][1], b, lib[b][1]))
    return agree, tie, inverse, ex


def compare(lib: dict, start: dict, end: dict) -> dict:
    """start: wave of a capability's first increment; end: wave of its last one (its needed level)."""
    L, S = set(lib), set(start)
    pairs = [(a, b) for a in L & S for b in L & S if lib[a][0] < lib[b][0]]
    sa, st, si, _ = _order(lib, start, pairs)
    ea, et, ei, ex = _order(lib, end, pairs)
    by_kind = {}
    for a, b in pairs:
        k = f"{lib[a][1]} → {lib[b][1]}"
        d = by_kind.setdefault(k, [0, 0, 0])
        d[0 if end[a] < end[b] else 1 if end[a] == end[b] else 2] += 1
    return {"lib": len(L), "covered": len(L & S), "missing": sorted(L - S), "extra": len(S - L), "pairs": len(pairs),
            "start_agree": sa, "start_tie": st, "start_inverse": si,
            "end_agree": ea, "end_tie": et, "end_inverse": ei, "inverse_examples": ex, "by_kind": by_kind}


def _literal_threshold(level_rank, kind, pct, row, full_rule_pct):
    lvl, basis = dsv.start_threshold(seq.LEVEL_OF[level_rank], pct, row, full_rule_pct)
    return seq.RANK[lvl], basis


def test_sequencing_benchmark(client, db_session, monkeypatch):
    admin = db_session.query(User).filter(User.username == "admin").first()
    known = {n.id for n in db_session.query(DOMNode.id).filter(DOMNode.level == "l3_sub_capability")}
    wanted = [v for v in (os.environ.get("STRADA_SEQ_BENCH_VARIANTS") or "").split(",") if v] or list(VARIANTS)
    variants = {k: VARIANTS[k] for k in wanted}
    results = {v: [] for v in variants}
    original = seq._threshold
    for case in _cases():
        lib = library_waves(case)
        if not lib:
            continue
        pid, c = _build(db_session, admin, case, known)
        if not c["targets"]:
            continue
        if SCOPE:
            _add_scope(db_session, pid, case, c, known)
        for name, params in variants.items():
            p = {k: v for k, v in params.items() if not k.startswith("_")}
            if p:
                base = dsv.params_of(dsv.rules(db_session, pid)["D-02"])
                dsv.update_rule(db_session, pid, "D-02", enabled=True, severity=None, params={**base, **p},
                                why=f"benchmark {name}")
            monkeypatch.setattr(seq, "_threshold", _literal_threshold if params.get("_literal") else original)
            try:
                s = seq.sequence(db_session, pid)
            except Exception as e:  # noqa: BLE001 — a variant that fails is a result too
                results[name].append({"case": case["use_case_id"], "library": case["library"], "error": str(e)[:200]})
                continue
            finally:
                monkeypatch.setattr(seq, "_threshold", original)
                if p:
                    dsv.update_rule(db_session, pid, "D-02", enabled=True, severity=None,
                                    params=dict(dsv.DEFAULT_RULES["D-02"]["params"]), why="benchmark reset")
            start, end, why = {}, {}, {}
            for w in seq.waves(db_session, s.id):
                for i in w["increments"]:
                    start.setdefault(i["dc"], w["number"])
                    end[i["dc"]] = w["number"]
                    m = re.search(r"\((contribution|precedence|flow|governance|[a-z_]+)[;,]", i["reason"])
                    why.setdefault(i["dc"], m.group(1) if m else ("target" if i["role"] == "target" else "other"))
            r = compare(lib, start, end)
            r["extra_by_relation"] = dict(Counter(why[d] for d in set(start) - set(lib)))
            r["library_by_relation"] = dict(Counter(f"{lib[d][1]}: {why[d]}" for d in set(start) & set(lib)))
            r.update({"case": case["use_case_id"], "library": case["library"],
                      "waves": json.loads(s.summary)["waves"], "groups": json.loads(s.summary)["groups"],
                      "reusable_missing": len(set(r["missing"]) & set(c["reusable"])),
                      "lib_labels": dict(Counter(lbl for _w, lbl in lib.values()))})
            results[name].append(r)
    json.dump(results, open(OUT, "w"), indent=1)
    assert results["default"]
