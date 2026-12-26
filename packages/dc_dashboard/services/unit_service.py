"""
Analysis units (V75-7, SPEC-native-dc-review §6 — decided by the author on 14 December 2026: per native, no
aggregate).

An anchor without natives is analysed as before, under its DOM id. An anchor with natives has no level of its own
(§2b): each of its natives is analysed as its own unit, under the key ``n:<native id>``, with its own levels,
signals and realization links. A native keeps its anchor's place in the chain: the BP→DC scores, the readiness
requirement, the DC-DC relations, the risk acceptances and the SKOS discount are read from its anchor(s). A native
mapped to several anchors is one unit, never counted twice.

A signal attached to natives counts for those natives. A signal still on an anchor that has natives, not attached
to one of them (the analyst has not arbitrated it yet), counts for every native of that anchor: it is not lost,
and it is not given to one native by guess.
"""
from __future__ import annotations

from typing import Iterable, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

NATIVE_PREFIX = "n:"


def native_key(native_id: int) -> str:
    return f"{NATIVE_PREFIX}{native_id}"


def native_id_of(key) -> Optional[int]:
    """The native id of a unit key, or None for an anchor key."""
    if isinstance(key, str) and key.startswith(NATIVE_PREFIX):
        try:
            return int(key[len(NATIVE_PREFIX):])
        except ValueError:
            return None
    return None


def natives_by_anchor(db: Session, project_id: int, anchor_ids: Optional[Iterable] = None) -> dict:
    """{anchor_id: [DCNative]} — the natives mapped to each anchor, sorted by name (anchors without natives absent)."""
    from core.models import DCMapping, DCNative
    q = (db.query(DCMapping.dom_dc_id, DCNative).join(DCNative, DCMapping.native_id == DCNative.id)
         .filter(DCMapping.project_id == project_id, DCMapping.native_id.isnot(None),
                 DCMapping.dom_dc_id.isnot(None),
                 or_(DCMapping.status.is_(None), DCMapping.status != "rejected")))
    if anchor_ids is not None:
        ids = [a for a in anchor_ids if a]
        if not ids:
            return {}
        q = q.filter(DCMapping.dom_dc_id.in_(ids))
    out: dict = {}
    for anchor, n in q.all():
        lst = out.setdefault(anchor, [])
        if all(x.id != n.id for x in lst):
            lst.append(n)
    for lst in out.values():
        lst.sort(key=lambda n: (n.name or "").lower())
    return out


def units(db: Session, project_id: int, anchor_ids: Iterable, nba: Optional[dict] = None) -> list:
    """The analysis units of these anchors, in anchor order:
    [{"key", "kind": "anchor" | "native", "anchor_ids": [...], "native_id", "label"}]. ``label`` is the native's
    name (None for an anchor: the caller has the DOM label)."""
    anchor_ids = [a for a in anchor_ids if a]
    nba = natives_by_anchor(db, project_id, anchor_ids) if nba is None else nba
    out, natives = [], {}
    for a in anchor_ids:
        if a not in nba:
            out.append({"key": a, "kind": "anchor", "anchor_ids": [a], "native_id": None, "label": None})
            continue
        for n in nba[a]:
            k = native_key(n.id)
            if k in natives:
                if a not in natives[k]["anchor_ids"]:
                    natives[k]["anchor_ids"].append(a)
                continue
            natives[k] = {"key": k, "kind": "native", "anchor_ids": [a], "native_id": n.id, "label": n.name}
            out.append(natives[k])
    return out


def indicator_key(ind) -> Optional[str]:
    """The unit key of a state row (or history row / realization link carrying native_id + an anchor column)."""
    if getattr(ind, "native_id", None) is not None:
        return native_key(ind.native_id)
    return getattr(ind, "dc_anchor_id", None) or getattr(ind, "dc_node_id", None)


def unit_indicators(db: Session, project_id: int, unit_list: list, dimensions: Iterable[str]) -> dict:
    """{unit key: [DCStateIndicator]} for the given units and dimensions, in one query."""
    from core.models import DCStateIndicator
    anchors = [u["key"] for u in unit_list if u["kind"] == "anchor"]
    nats = [u["native_id"] for u in unit_list if u["kind"] == "native"]
    out: dict = {u["key"]: [] for u in unit_list}
    conds = []
    if anchors:
        conds.append(DCStateIndicator.dc_anchor_id.in_(anchors))
    if nats:
        conds.append(DCStateIndicator.native_id.in_(nats))
    if not conds:
        return out
    rows = (db.query(DCStateIndicator)
            .filter(DCStateIndicator.project_id == project_id,
                    DCStateIndicator.dimension.in_(list(dimensions)), or_(*conds)).all())
    for r in rows:
        k = indicator_key(r)
        if k in out:
            out[k].append(r)
    return out


def ppsd_levels(rows: list) -> tuple:
    """({component: current level}, {component: commitment level}) of a unit's ppsd rows."""
    cur, com = {}, {}
    for r in rows:
        if r.dimension != "ppsd" or not r.ppsd_sub:
            continue
        if r.current_level:
            cur[r.ppsd_sub] = r.current_level
        if r.commitment_level:
            com[r.ppsd_sub] = r.commitment_level
    return cur, com


def signal_targets_bulk(db: Session, signal_ids: Iterable[int]) -> dict:
    """{signal_id: [(target_type, target_id)]} — stored target rows, in one query (signals without rows absent)."""
    from core.models import SignalDCTarget
    ids = [i for i in signal_ids if i is not None]
    out: dict = {}
    if not ids:
        return out
    for sid, t, tid in (db.query(SignalDCTarget.signal_id, SignalDCTarget.target_type, SignalDCTarget.target_id)
                        .filter(SignalDCTarget.signal_id.in_(ids)).order_by(SignalDCTarget.id).all()):
        out.setdefault(sid, []).append((t, tid))
    return out


def signal_unit_keys(sig, stored: Optional[list], nba: dict) -> list:
    """The unit keys a signal counts for (see the module docstring). ``stored`` is the signal's entry of
    signal_targets_bulk (None when it has no row)."""
    rows = stored or ([("anchor", sig.dc_anchor_id)] if sig.dc_anchor_id else [])
    keys: list = []
    for t, tid in rows:
        if t == "native":
            cand = [native_key(int(tid))]
        elif tid in nba:
            cand = [native_key(n.id) for n in nba[tid]]
        else:
            cand = [tid]
        keys.extend(k for k in cand if k not in keys)
    return keys


def signals_by_unit(db: Session, project_id: int, signals: list, nba: Optional[dict] = None) -> dict:
    """{unit key: [signal]} — each signal under every unit it counts for."""
    if nba is None:
        nba = natives_by_anchor(db, project_id)
    stored = signal_targets_bulk(db, [s.id for s in signals])
    out: dict = {}
    for s in signals:
        for k in signal_unit_keys(s, stored.get(s.id), nba):
            out.setdefault(k, []).append(s)
    return out


def unit_label(unit: dict, anchor_labels: dict) -> str:
    """Display label: the native's own name with its anchor(s), or the anchor's DOM label."""
    if unit["kind"] == "native":
        anchors = ", ".join(anchor_labels.get(a, a) for a in unit["anchor_ids"])
        return f"{unit['label']} ({anchors})" if anchors else unit["label"]
    return anchor_labels.get(unit["key"], unit["key"])


def group_signals(db: Session, project_id: int, signals: list) -> list:
    """[(unit key, anchor id for links, display label, [signal])] in first-seen order — signals grouped by the
    units they count for (a native's group links to its first anchor)."""
    from core.models import DOMNode
    nba = natives_by_anchor(db, project_id)
    anchor_of = {native_key(n.id): a for a, lst in nba.items() for n in lst}
    names = {native_key(n.id): n.name for lst in nba.values() for n in lst}
    groups = signals_by_unit(db, project_id, signals, nba)
    anchors = {k for k in groups if k not in names} | {anchor_of[k] for k in groups if k in anchor_of}
    dom = {n.id: n.label_en for n in db.query(DOMNode).filter(DOMNode.id.in_(list(anchors))).all()} if anchors else {}
    out = []
    for k, sigs in groups.items():
        if k in names:
            a = anchor_of[k]
            out.append((k, a, f"{names[k]} ({dom.get(a, a)})", sigs))
        else:
            out.append((k, k, dom.get(k, k), sigs))
    return out
