"""
need_proposal_service — proposals of needs (DC → RE reliance) and effects (RE → DC levels) derived from
the scores the analyst already gave in the IDF matrix, so the critical path has something to work on.

Rules, not an LLM: the proposals are deterministic and explainable from one matrix cell. They are stored
as pending ``REAIProposal`` rows (kinds ``links`` and ``effects``, ``prompt_version`` = RULES_VERSION,
``llm_backend`` = "rules") and are applied only when an analyst accepts them, one by one, through the
same services as manual entry. Nothing here writes a link or an effect.

Needs (from an IDF cell DC → RE with no reliance recorded on the DC ↔ RE link):
  * importance critical            → reliance required, criticality critical_path
  * importance highly significant  → reliance required, criticality standard
  * importance significant / some  → reliance helpful (never holds the start back)
  * no value or no score           → nothing
  The level needed is Basic (the critical path default); the analyst raises it when accepting.
  A link whose RE creates the DC (dc_action = creation) is never turned into a need: the RE cannot
  need what it builds.

Effects (from a DC ↔ RE link whose RE creates, evolves or rescopes the DC, when the RE has no effect on
that DC yet): one effect per PPSD dimension where the DC's commitment level (what management wants) is
above today's level, to the commitment level, at the end of the RE's plan. With no commitment recorded
on the DC, no effect is proposed: the level would be invented.

Native DCs (V75-7b, SPEC-native-dc-review §6, per native, no aggregate): an anchor with natives has no level of
its own. A need is already qualified when the realization's link to one of the anchor's natives carries a reliance.
An effect (recorded on the anchor) is proposed from the natives the realization changes (its native links with an
action), else from every native of the anchor: per component, the highest commitment of those natives that is
above that native's level today; the quote names the native.
"""
import json
from typing import Optional

from sqlalchemy.orm import Session

from core.models import DCRELink, DOMNode, ProjectEdge, ProjectNode, REAIProposal, REEffect, REPlan
from core.models.citizenship.dc_state import DCStateIndicator
from core.ai_json import safe_json_field

RULES_VERSION = "idf-rules-v1"
RELIANCE_BY_IMPACT = {
    "critical": ("required", "critical_path", "medium"),
    "highly_significant": ("required", "standard", "medium"),
    "significant": ("helpful", None, "low"),
    "some_value": ("helpful", None, "low"),
}
RANK = {"absent": 0, "basic": 1, "on_par": 2, "leading": 3}
PPSD = ("people", "process", "system", "data")
IMPACT_LABEL = {"critical": "critical", "highly_significant": "highly significant", "significant": "significant",
                "some_value": "some value", "no_value": "no value"}


def _pending_keys(db: Session, project_id: int) -> set:
    keys = set()
    for p in db.query(REAIProposal).filter(REAIProposal.project_id == project_id, REAIProposal.status == "pending",
                                           REAIProposal.kind.in_(("links", "effects"))):
        pl = safe_json_field(p.payload, default={})
        keys.add((p.re_node_id, p.kind, pl.get("dc_node_id") or f"{pl.get('dom_node_id')}|{pl.get('dimension')}"))
    return keys


def _rejected_keys(db: Session, project_id: int) -> set:
    """A proposal the analyst rejected is not proposed again."""
    keys = set()
    for p in db.query(REAIProposal).filter(REAIProposal.project_id == project_id, REAIProposal.status == "rejected",
                                           REAIProposal.prompt_version == RULES_VERSION):
        pl = safe_json_field(p.payload, default={})
        keys.add((p.re_node_id, p.kind, pl.get("dc_node_id") or f"{pl.get('dom_node_id')}|{pl.get('dimension')}"))
    return keys


def propose(db: Session, *, project_id: int, user_id: Optional[int] = None) -> dict:
    """Create the pending proposals for the whole project. Returns counts and what was skipped."""
    res = {n.id: n for n in db.query(ProjectNode).filter(ProjectNode.project_id == project_id,
                                                          ProjectNode.level == "realization")}
    labels = {n.id: n.label_en for n in db.query(DOMNode).all()}
    links = {(l.dc_node_id, l.re_node_id): l for l in db.query(DCRELink).filter(DCRELink.project_id == project_id, DCRELink.dc_node_id.isnot(None))}
    plans = {p.re_node_id: p for p in db.query(REPlan).filter(REPlan.project_id == project_id)}
    has_effect = {(e.re_node_id, e.dom_node_id) for e in db.query(REEffect).filter(
        REEffect.project_id == project_id, REEffect.superseded_at.is_(None))}
    levels = {}
    for ind in db.query(DCStateIndicator).filter(DCStateIndicator.project_id == project_id, DCStateIndicator.dc_anchor_id.isnot(None),
                                                 DCStateIndicator.dimension == "ppsd"):
        if ind.ppsd_sub in PPSD:
            levels.setdefault(ind.dc_anchor_id, {})[ind.ppsd_sub] = (ind.current_level, ind.commitment_level)
    natives = _native_context(db, project_id, res)
    skip = _pending_keys(db, project_id) | _rejected_keys(db, project_id)
    out = {"needs": 0, "effects": 0, "skipped": {"already_qualified": 0, "pending_or_rejected": 0,
                                                 "creation": 0, "no_commitment": 0, "no_value": 0}}

    def add(re_id, kind, payload, key, rationale, quote, confidence, edge_id=None):
        if (re_id, kind, key) in skip:
            out["skipped"]["pending_or_rejected"] += 1
            return
        db.add(REAIProposal(project_id=project_id, re_node_id=re_id, kind=kind, payload=json.dumps(payload),
                            rationale=rationale[:1000], quote=quote[:1000],
                            evidence_ref=json.dumps({"tier": "matrix", "edge_id": edge_id}),
                            confidence=confidence, status="pending", llm_backend="rules", llm_model=None,
                            prompt_version=RULES_VERSION, created_by=user_id))
        skip.add((re_id, kind, key))
        out["needs" if kind == "links" else "effects"] += 1

    # needs, from the IDF cells
    for e in db.query(ProjectEdge).filter(ProjectEdge.project_id == project_id, ProjectEdge.matrix_type == "IDF",
                                          ProjectEdge.source_type == "dom_node",
                                          ProjectEdge.target_type == "project_node"):
        try:
            re_id = int(e.target_id)
        except (TypeError, ValueError):
            continue
        if re_id not in res:
            continue
        rule = RELIANCE_BY_IMPACT.get(e.impact or "")
        if rule is None:
            out["skipped"]["no_value"] += 1
            continue
        link = links.get((e.source_id, re_id))
        if (link is not None and link.reliance) or (e.source_id, re_id) in natives["qualified"]:
            out["skipped"]["already_qualified"] += 1
            continue
        if link is not None and link.dc_action == "creation":
            out["skipped"]["creation"] += 1
            continue
        reliance, crit, conf = rule
        avail = f", availability {e.fulfillment} %" if e.fulfillment else ""
        quote = f"IDF matrix: {labels.get(e.source_id, e.source_id)} → {res[re_id].name}: importance " \
                f"{IMPACT_LABEL.get(e.impact, e.impact)}{avail}"
        why = (f"An importance of {IMPACT_LABEL.get(e.impact, e.impact)} in the IDF matrix suggests the realization "
               + ("cannot deliver without this capability." if reliance == "required"
                  else "benefits from this capability without depending on it."))
        payload = {"dc_node_id": e.source_id, "reliance": reliance, "criticality": crit,
                   "dc_action": link.dc_action if link else None, "ownership": link.ownership if link else None,
                   "required_level": "basic" if reliance == "required" else None}
        add(re_id, "links", payload, e.source_id, why, quote, conf, e.id)

    _propose_effects(add, out, res, links, plans, has_effect, levels, natives, labels)
    db.commit()
    return out


def _propose_effects(add, out, res, links, plans, has_effect, levels, natives, labels) -> None:
    """Effects, from the links whose realization changes the DC (anchor links, and native links read on the
    anchor — V75-7b)."""
    changes = {k: l.dc_action for k, l in links.items() if l.dc_action in ("creation", "evolution", "rescoping")}
    for k, action in natives["changes"].items():
        changes.setdefault(k, action)
    for (dc, re_id), action in changes.items():
        if re_id not in res:
            continue
        if (re_id, dc) in has_effect:
            out["skipped"]["already_qualified"] += 1
            continue
        targets = _effect_targets(dc, re_id, levels, natives)
        plan = plans.get(re_id)
        when = (plan.forecast_end_label or plan.baseline_end_label) if plan else None
        made = False
        for dim in PPSD:
            best = _best_target(targets, dim)
            if best is None:
                continue
            who, cur, want = best
            made = True
            subject = f"{who} ({labels.get(dc, dc)})" if who else labels.get(dc, dc)
            quote = (f"{subject}, {dim}: today {(cur or 'not assessed').replace('_', ' ')}, "
                     f"commitment {want.replace('_', ' ')}; realization {res[re_id].name}: {action}")
            why = (f"The realization {action}s this capability and its {dim} commitment is above today's "
                   f"level: it is proposed to bring it there, at the end of its plan.")
            add(re_id, "effects", {"dom_node_id": dc, "dimension": dim, "to_level": want, "when": when},
                f"{dc}|{dim}", why, quote, "low")
        if not made:
            out["skipped"]["no_commitment"] += 1


def _native_context(db: Session, project_id: int, res: dict) -> dict:
    """What the natives add (V75-7b): natives by anchor, their levels, the (anchor, RE) pairs already qualified on
    a native link, the (anchor, RE) pairs a native link changes, and the natives each RE changes per anchor."""
    from packages.dc_dashboard.services import unit_service as us
    nba = us.natives_by_anchor(db, project_id)
    anchors_of: dict = {}
    for a, lst in nba.items():
        for n in lst:
            anchors_of.setdefault(n.id, []).append(a)
    ctx = {"nba": nba, "levels": {}, "qualified": set(), "changes": {}, "changed": {}}
    if not nba:
        return ctx
    for ind in db.query(DCStateIndicator).filter(DCStateIndicator.project_id == project_id,
                                                 DCStateIndicator.native_id.isnot(None),
                                                 DCStateIndicator.dimension == "ppsd"):
        if ind.ppsd_sub in PPSD:
            ctx["levels"].setdefault(ind.native_id, {})[ind.ppsd_sub] = (ind.current_level, ind.commitment_level)
    for lk in db.query(DCRELink).filter(DCRELink.project_id == project_id, DCRELink.native_id.isnot(None)):
        if lk.re_node_id not in res:
            continue
        for a in anchors_of.get(lk.native_id, []):
            if lk.reliance:
                ctx["qualified"].add((a, lk.re_node_id))
            if lk.dc_action in ("creation", "evolution", "rescoping"):
                ctx["changes"].setdefault((a, lk.re_node_id), lk.dc_action)
                ctx["changed"].setdefault((a, lk.re_node_id), []).append(lk.native_id)
    return ctx


def _effect_targets(dc: str, re_id: int, levels: dict, natives: dict) -> list:
    """[(native name or None, {component: (today, commitment)})] the effect of RE on DC is read from."""
    nba = natives["nba"]
    if dc not in nba:
        return [(None, levels.get(dc, {}))]
    changed = set(natives["changed"].get((dc, re_id), []))
    chosen = [n for n in nba[dc] if n.id in changed] or nba[dc]
    return [(n.name, natives["levels"].get(n.id, {})) for n in chosen]


def _best_target(targets: list, dim: str):
    """(who, today, commitment) — the highest commitment above today's level among the targets, or None."""
    best = None
    for who, lv in targets:
        cur, want = lv.get(dim, (None, None))
        if want not in RANK or want == "absent" or RANK.get(cur, 0) >= RANK[want]:
            continue
        if best is None or RANK[want] > RANK[best[2]]:
            best = (who, cur, want)
    return best


def pending(db: Session, *, project_id: int) -> list:
    """The pending rule proposals, with the names the review list shows."""
    names = {n.id: n.name for n in db.query(ProjectNode).filter(ProjectNode.project_id == project_id,
                                                                ProjectNode.level == "realization")}
    labels = {n.id: n.label_en for n in db.query(DOMNode).all()}
    rows = []
    for p in db.query(REAIProposal).filter(REAIProposal.project_id == project_id, REAIProposal.status == "pending",
                                           REAIProposal.prompt_version == RULES_VERSION).order_by(REAIProposal.id):
        pl = safe_json_field(p.payload, default={})
        dc = pl.get("dc_node_id") or pl.get("dom_node_id")
        rows.append({"id": p.id, "kind": p.kind, "re_id": p.re_node_id, "re": names.get(p.re_node_id, "?"),
                     "dc": dc, "dc_label": labels.get(dc, dc), "payload": pl, "rationale": p.rationale,
                     "quote": p.quote, "confidence": p.confidence})
    return rows
