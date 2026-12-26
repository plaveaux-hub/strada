"""
reference_proposal_service — proposals to change the DOM reference (V75-8, SPEC-reference-relation-proposals,
decided by the author on 15 December 2026).

Nobody in an installation changes the reference layer (the validated DC-DC relations loaded from the DOM OWL) nor,
through this service, a project's relations. A semantic engineer (also an analyst or an admin) proposes a change with
evidence; the author decides it in an OWL release.

* ``create``: flag a reference relation (does not hold / mistyped / weight), propose a missing relation, or propose a
  default prerequisite (C-07) or a readiness profile of an anchor (C-08) — objects the OWL does not carry yet.
* ``field_evidence``: what the project layers say on their own — a reference relation removed in several projects, a
  relation added in several projects — with the number of projects and their reasons. Nothing is proposed
  automatically (AI principle P4: the human proposes).
* ``export_csv``: one line per proposal in the columns of ``owl_v2_3_1_review.csv``; exported proposals become
  ``sent``.
* ``pool_pack``: the pack a STRADA admin reviews, then sends to the shared pool (decided: pooled across
  installations). Confidentiality first: only DOM ids, the relation, the kind, the change, the reason written for
  the pool and the number of projects — never excerpts, signal texts, project, organisation or person names. A
  proposal without a reason for the pool is not in the pack.
* ``decide``: the author's outcome (accepted / declined), recorded by a STRADA admin.
* ``close_on_owl_load``: at the next OWL load, an accepted relation proposal whose change is in the new reference is
  closed with the OWL version.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import os
from typing import Optional

from sqlalchemy.orm import Session

from core.ai_json import safe_json_field
from core.models import (
    DCDOMEdge, DCRelationRefinement, DOMNode, PROPOSAL_KINDS, PROPOSAL_OBJECTS, Project, ReferenceProposal, User,
)
from core.timeutil import utcnow

logger = logging.getLogger("strada.reference_proposals")

MIN_REASON = 15
FLAG_KINDS = ("does_not_hold", "mistyped", "weight")
LEVELS = ("absent", "basic", "on_par", "leading")
DIMENSIONS = ("people", "process", "system", "data")
CSV_COLUMNS = ("source", "target", "type", "proposal", "reason", "evidence", "projects", "proposer", "date")
OPEN = ("proposed", "sent", "pooled")


def _types() -> tuple:
    from packages.readiness.services.relations_service import LAYERS
    return tuple(LAYERS)


def reference_edge(db: Session, source: str, target: str, relation_type: str):
    return (db.query(DCDOMEdge).filter(DCDOMEdge.status == "validated", DCDOMEdge.source_dc_id == source,
                                       DCDOMEdge.target_dc_id == target,
                                       DCDOMEdge.relation_type == relation_type).first())


def _check_levels(raw) -> dict:
    levels = raw if isinstance(raw, dict) else safe_json_field(raw, default={}, expect_type=dict)
    out = {}
    for k, v in (levels or {}).items():
        if k not in DIMENSIONS and k != "for_level":
            raise ValueError(f"Unknown dimension {k!r}. Allowed: {', '.join(DIMENSIONS)} (and for_level).")
        if v not in LEVELS:
            raise ValueError(f"Unknown level {v!r}. Allowed: {', '.join(LEVELS)}.")
        out[k] = v
    if not out:
        raise ValueError("Give at least one level.")
    return out


def create(db: Session, *, project_id: Optional[int], user_id: Optional[int], kind: str, source: str,
           target: Optional[str] = None, relation_type: Optional[str] = None, proposed_type: Optional[str] = None,
           proposed_weight=None, proposed_level=None, reason: str = "", pool_reason: str = "",
           evidence=None, object: str = "relation") -> ReferenceProposal:
    """Record a proposal. Validates it against the reference as it is now; changes nothing else."""
    if object not in PROPOSAL_OBJECTS:
        raise ValueError(f"Unknown object. Allowed: {', '.join(PROPOSAL_OBJECTS)}.")
    if kind not in PROPOSAL_KINDS:
        raise ValueError(f"Unknown kind. Allowed: {', '.join(PROPOSAL_KINDS)}.")
    reason = (reason or "").strip()
    if len(reason) < MIN_REASON:
        raise ValueError(f"Give a reason of at least {MIN_REASON} characters: the author decides on it.")
    ids = [x for x in (source, target) if x]
    known = {n.id for n in db.query(DOMNode.id).filter(DOMNode.id.in_(ids)).all()} if ids else set()
    if source not in known or (target and target not in known):
        raise ValueError("The DCs must be DOM capabilities.")
    if source == target:
        raise ValueError("A relation links two different DCs.")
    row = ReferenceProposal(project_id=project_id, object=object, kind=kind, source_dc_id=source,
                            target_dc_id=target or None, reason=reason, pool_reason=(pool_reason or "").strip() or None,
                            evidence=json.dumps(evidence) if evidence not in (None, "", [], {}) else None,
                            proposed_by=user_id, status="proposed")
    if object == "relation":
        _relation_fields(db, row, kind, target, relation_type, proposed_type, proposed_weight)
    else:
        _level_fields(row, kind, target, relation_type, proposed_level, object)
    dup = (db.query(ReferenceProposal).filter(
        ReferenceProposal.project_id == project_id, ReferenceProposal.object == object, ReferenceProposal.kind == kind,
        ReferenceProposal.source_dc_id == source, ReferenceProposal.target_dc_id == row.target_dc_id,
        ReferenceProposal.relation_type == row.relation_type, ReferenceProposal.status.in_(OPEN)).first())
    if dup is not None:
        raise ValueError("The same proposal is already open for this project: complete it instead.")
    db.add(row)
    db.flush()
    return row


def _relation_fields(db, row, kind, target, relation_type, proposed_type, proposed_weight) -> None:
    types = _types()
    if not target or relation_type not in types:
        raise ValueError(f"A relation proposal needs a target DC and a type ({', '.join(types)}).")
    if kind == "level":
        raise ValueError("'level' is for prerequisites and readiness profiles.")
    exists = reference_edge(db, row.source_dc_id, target, relation_type) is not None
    if kind in FLAG_KINDS and not exists:
        raise ValueError("This relation is not in the DOM reference: propose it as missing instead.")
    if kind == "missing" and exists:
        raise ValueError("This relation is already in the DOM reference.")
    row.relation_type = relation_type
    if kind == "mistyped":
        if proposed_type not in types or proposed_type == relation_type:
            raise ValueError("Give the type the relation should have.")
        row.proposed_type = proposed_type
    if kind in ("weight", "missing"):
        w = int(proposed_weight) if str(proposed_weight or "").strip().lstrip("-").isdigit() else None
        hi = 100 if relation_type == "enabled_by" else 5
        if kind == "weight" and w is None:
            raise ValueError("Give the weight the relation should have.")
        if w is not None and not 1 <= w <= hi:
            raise ValueError(f"The weight of a {relation_type} relation is between 1 and {hi}.")
        row.proposed_weight = w


def _level_fields(row, kind, target, relation_type, proposed_level, object) -> None:
    if kind not in ("missing", "level"):
        raise ValueError("A prerequisite or a readiness profile is proposed as 'missing' or 'level'.")
    if object == "prerequisite" and not target:
        raise ValueError("A default prerequisite names the dependent DC and the DC it needs.")
    levels = _check_levels(proposed_level)
    if object == "readiness_profile":
        if relation_type not in ("basic", "on_par", "leading"):
            raise ValueError("A readiness profile is for a readiness level: basic, on_par or leading.")
        row.target_dc_id = None
    row.relation_type = relation_type
    row.proposed_level = json.dumps(levels)


def proposals(db: Session, *, project_id: Optional[int] = None) -> list:
    q = db.query(ReferenceProposal)
    if project_id is not None:
        q = q.filter(ReferenceProposal.project_id == project_id)
    return q.order_by(ReferenceProposal.id.desc()).all()


def describe(p: ReferenceProposal, labels: Optional[dict] = None) -> str:
    """The change in words, in the language of the review CSV."""
    lab = labels or {}
    src, tgt = lab.get(p.source_dc_id, p.source_dc_id), lab.get(p.target_dc_id, p.target_dc_id)
    if p.object != "relation":
        lv = ", ".join(f"{k} {v}" for k, v in safe_json_field(p.proposed_level, default={}, expect_type=dict).items())
        if p.object == "readiness_profile":
            return f"readiness profile of {src} at {p.relation_type}: {lv}"
        return f"default prerequisite: {src} needs {tgt} ({lv})"
    return {"does_not_hold": f"remove {p.relation_type}",
            "mistyped": f"retype {p.relation_type} as {p.proposed_type}",
            "weight": f"reweight {p.relation_type} to {p.proposed_weight}",
            "missing": f"add {p.relation_type}" + (f" (weight {p.proposed_weight})" if p.proposed_weight else "")
            }.get(p.kind, p.kind)


def serialize(p: ReferenceProposal, labels: dict, names: dict, counts: Optional[dict] = None) -> dict:
    return {"id": p.id, "object": p.object, "kind": p.kind, "source": p.source_dc_id, "target": p.target_dc_id,
            "source_label": labels.get(p.source_dc_id, p.source_dc_id),
            "target_label": labels.get(p.target_dc_id, p.target_dc_id) if p.target_dc_id else None,
            "type": p.relation_type, "change": describe(p, labels), "reason": p.reason, "pool_reason": p.pool_reason,
            "evidence": safe_json_field(p.evidence, default=None), "status": p.status, "project_id": p.project_id,
            "proposer": names.get(p.proposed_by), "created_at": p.created_at.strftime("%Y-%m-%d") if p.created_at else "",
            "decision_note": p.decision_note, "owl_version_closed": p.owl_version_closed,
            "projects": (counts or {}).get(_key(p), 0)}


def listing(db: Session, *, project_id: Optional[int] = None) -> list:
    rows = proposals(db, project_id=project_id)
    ids = {x for p in rows for x in (p.source_dc_id, p.target_dc_id) if x}
    labels = dict(db.query(DOMNode.id, DOMNode.label_en).filter(DOMNode.id.in_(ids)).all()) if ids else {}
    users = {p.proposed_by for p in rows if p.proposed_by}
    names = {u.id: (u.display_name or u.username) for u in db.query(User).filter(User.id.in_(users)).all()} if users else {}
    counts = _project_counts(db)
    return [serialize(p, labels, names, counts) for p in rows]


def _key(p) -> tuple:
    return (p.object, p.kind, p.source_dc_id, p.target_dc_id, p.relation_type)


def ready_for_author(p: ReferenceProposal) -> bool:
    """Validated by a CDO of its project (decided 24 December 2026). A proposal whose project was deleted has no CDO
    left to ask."""
    return p.cdo_decision == "validated" or p.project_id is None


def _project_counts(db: Session) -> dict:
    """{proposal key: number of projects that say the same}: those that proposed it and those that confirmed it."""
    from core.models import ProposalOpinion
    out: dict = {}
    keys = {}
    for p in db.query(ReferenceProposal).filter(ReferenceProposal.status != "declined").all():
        keys[p.id] = _key(p)
        out.setdefault(_key(p), set()).add(p.project_id)
    for pid, project in db.query(ProposalOpinion.proposal_id, ProposalOpinion.project_id).filter(
            ProposalOpinion.opinion == "confirm").all():
        if pid in keys:
            out[keys[pid]].add(project)
    return {k: len(v) for k, v in out.items()}


# ── field evidence (§4) ──────────────────────────────────────────────────────

def field_evidence(db: Session, *, min_projects: int = 2) -> dict:
    """What the project layers say about the reference, across the installation's projects:
    {"removed": [...], "added": [...]} — each {source, target, type, projects, reasons}. Read-only."""
    acc: dict = {"remove": {}, "add": {}}
    for r in db.query(DCRelationRefinement).filter(DCRelationRefinement.action.in_(("remove", "add"))).all():
        if (r.status or "accepted") != "accepted":
            continue
        e = acc[r.action].setdefault((r.source_dc_id, r.target_dc_id, r.relation_type), {"projects": set(), "reasons": []})
        e["projects"].add(r.project_id)
        if r.why and len(e["reasons"]) < 5:
            e["reasons"].append(r.why[:300])
    ids = {x for d in acc.values() for k in d for x in k[:2]}
    labels = dict(db.query(DOMNode.id, DOMNode.label_en).filter(DOMNode.id.in_(ids)).all()) if ids else {}

    def rows(d):
        out = [{"source": s, "target": t, "type": ty, "source_label": labels.get(s, s),
                "target_label": labels.get(t, t), "projects": len(v["projects"]), "reasons": v["reasons"]}
               for (s, t, ty), v in d.items() if len(v["projects"]) >= min_projects]
        return sorted(out, key=lambda r: (-r["projects"], r["source"], r["target"]))
    return {"removed": rows(acc["remove"]), "added": rows(acc["add"]), "min_projects": min_projects}


# ── export to the author (§5) ────────────────────────────────────────────────

def export_csv(db: Session, *, project_id: Optional[int] = None, mark_sent: bool = True) -> str:
    """CSV in the columns of owl_v2_3_1_review.csv, one line per open proposal a CDO validated; exported ones
    become 'sent'."""
    rows = [p for p in proposals(db, project_id=project_id) if p.status in OPEN and ready_for_author(p)]
    ids = {x for p in rows for x in (p.source_dc_id, p.target_dc_id) if x}
    labels = dict(db.query(DOMNode.id, DOMNode.label_en).filter(DOMNode.id.in_(ids)).all()) if ids else {}
    users = {p.proposed_by for p in rows if p.proposed_by}
    names = {u.id: (u.display_name or u.username) for u in db.query(User).filter(User.id.in_(users)).all()} if users else {}
    counts = _project_counts(db)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_COLUMNS)
    for p in rows:
        ev = safe_json_field(p.evidence, default=None)
        w.writerow([p.source_dc_id, p.target_dc_id or "", p.relation_type or "", describe(p, labels), p.reason,
                    json.dumps(ev, ensure_ascii=False) if ev else "", counts.get(_key(p), 1),
                    names.get(p.proposed_by, ""), p.created_at.strftime("%Y-%m-%d") if p.created_at else ""])
        if mark_sent and p.status == "proposed":
            p.status, p.sent_at = "sent", utcnow()
    return buf.getvalue()


# ── pooling across installations (§5b) ───────────────────────────────────────

def _opaque(p: ReferenceProposal) -> str:
    salt = os.environ.get("STRADA_SECRET_KEY", "") or "strada"
    return "RP-" + hashlib.sha256(f"{salt}:{p.id}".encode()).hexdigest()[:16]


def pool_pack(db: Session, *, owl_version: Optional[str] = None, mark_pooled: bool = False) -> dict:
    """The pack a STRADA admin reviews before sending it to the shared pool: per proposal only the DOM ids, the
    relation, the kind, the change, the reason written for the pool and the number of projects. Proposals without a
    reason for the pool are counted as left out, never sent."""
    rows = [p for p in proposals(db) if p.status in OPEN and ready_for_author(p)]
    counts = _project_counts(db)
    items, left_out, seen = [], 0, set()
    for p in rows:
        if not p.pool_reason:
            left_out += 1
            continue
        k = _key(p)
        if k in seen:            # one pooled line per change; the count says how many projects
            continue
        seen.add(k)
        items.append({"ref": _opaque(p), "object": p.object, "kind": p.kind, "source": p.source_dc_id,
                      "target": p.target_dc_id, "type": p.relation_type, "proposed_type": p.proposed_type,
                      "proposed_weight": p.proposed_weight,
                      "proposed_level": safe_json_field(p.proposed_level, default=None),
                      "change": describe(p), "reason": p.pool_reason, "projects": counts.get(k, 1),
                      "label": "reference-proposal"})
        if mark_pooled:
            p.status, p.pool_ref = "pooled", _opaque(p)
            p.sent_at = p.sent_at or utcnow()
    return {"owl_version": owl_version or current_owl_version(), "proposals": items, "left_out_without_pool_reason": left_out}


# ── the author's decision (§5) ───────────────────────────────────────────────

def decide(db: Session, *, proposal_id: int, decision: str, user_id: Optional[int] = None,
           note: str = "") -> ReferenceProposal:
    if decision not in ("accepted", "declined"):
        raise ValueError("The author's decision is 'accepted' or 'declined'.")
    p = db.get(ReferenceProposal, proposal_id)
    if p is None:
        raise ValueError("Proposal not found.")
    if decision == "accepted" and not ready_for_author(p):
        raise ValueError("A CDO of the project has not validated this proposal yet.")
    p.status, p.decided_at, p.decided_by, p.decision_note = decision, utcnow(), user_id, (note or "").strip() or None
    return p


def current_owl_version() -> Optional[str]:
    """The versionInfo of the loaded DOM OWL (the highest one when several are declared), else the file name."""
    try:
        from rdflib.namespace import OWL, RDF
        from core.taxonomy_prerequisites import taxonomy_graph
        g = taxonomy_graph()
        if g is None:
            return None
        versions = sorted(str(v) for s in g.subjects(RDF.type, OWL.Ontology) for v in g.objects(s, OWL.versionInfo))
        if versions:
            return versions[-1]
        from packages.core.config import get_config
        return os.path.basename(get_config().owl_path)
    except Exception as exc:  # noqa: BLE001
        logger.debug("OWL version unknown: %s", exc)
        return None


def _in_reference(db: Session, p: ReferenceProposal) -> bool:
    edge = reference_edge(db, p.source_dc_id, p.target_dc_id, p.relation_type) if p.target_dc_id else None
    if p.kind == "does_not_hold":
        return edge is None
    if p.kind == "missing":
        return edge is not None
    if p.kind == "mistyped":
        return edge is None and reference_edge(db, p.source_dc_id, p.target_dc_id, p.proposed_type) is not None
    if p.kind == "weight":
        return edge is not None and edge.weight == p.proposed_weight
    return False


def close_on_owl_load(db: Session, owl_version: Optional[str] = None) -> int:
    """Close the accepted relation proposals whose change is now in the reference, with the OWL version. Proposals on
    prerequisites and profiles wait: the OWL does not carry these objects yet (C-07, C-08). The caller commits."""
    version = owl_version or current_owl_version() or "unknown"
    n = 0
    for p in db.query(ReferenceProposal).filter(ReferenceProposal.status == "accepted",
                                                ReferenceProposal.object == "relation",
                                                ReferenceProposal.owl_version_closed.is_(None)).all():
        if _in_reference(db, p):
            p.owl_version_closed = version
            n += 1
    return n


def project_names(db: Session, ids) -> dict:
    ids = [i for i in ids if i]
    return dict(db.query(Project.id, Project.name).filter(Project.id.in_(ids)).all()) if ids else {}
