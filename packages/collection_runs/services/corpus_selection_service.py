"""
corpus_selection_service — what the Corpus Run page needs to select documents by filter (1 Dec 2026).

With thousands of documents (a mailbox), ticking one by one is not possible. Each document gets the facets the
page filters on: the year it was written, its sender or producer, its kind (e-mail or document) and the
organisational units it relates to —
- the unit that produced it (`produced_by_ou_id`),
- the unit of its sender or producer when that person is a known stakeholder,
- the units its passages mention (detected at segmentation).
The page combines the filters, shows how many documents match, and selects, adds or removes them at once.
"""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy.orm import Session
from core.ai_json import safe_json_field

MAIL_TYPES = ("msg", "eml")


def _norm(s: str) -> str:
    return " ".join((s or "").lower().split())


def facets(db: Session, project_id: int, docs: list) -> dict:
    """{doc_id: {"sender", "kind", "ous": {ou_id: [how, ...]}}} and the project's units."""
    from core.models import DocumentPassage, OrgUnit, Stakeholder
    units = db.query(OrgUnit).filter(OrgUnit.project_id == project_id).all()
    unit_ids = {u.id for u in units}
    person_ou = {_norm(s.full_name): s.org_unit_id
                 for s in db.query(Stakeholder).filter(Stakeholder.project_id == project_id).all()
                 if s.full_name and s.org_unit_id}
    out = {}
    for d in docs:
        ous = defaultdict(list)
        if d.produced_by_ou_id in unit_ids:
            ous[d.produced_by_ou_id].append("producer")
        sender_ou = person_ou.get(_norm(d.produced_by)) if d.produced_by else None
        if sender_ou in unit_ids:
            ous[sender_ou].append("sender")
        out[d.id] = {"sender": d.produced_by or "", "kind": "mail" if (d.file_type or "").lower() in MAIL_TYPES else "doc",
                     "ous": ous}
    ids = [d.id for d in docs]
    for i in range(0, len(ids), 900):
        rows = (db.query(DocumentPassage.document_id, DocumentPassage.ou_mentions)
                .filter(DocumentPassage.document_id.in_(ids[i:i + 900]), DocumentPassage.ou_mentions.isnot(None)).all())
        for doc_id, raw in rows:
            try:
                mentions = safe_json_field(raw, default=[]) if raw else []
            except (TypeError, ValueError):
                continue
            for m in mentions if isinstance(mentions, list) else []:
                ou = m.get("ou_id") if isinstance(m, dict) else None
                if ou in unit_ids and "mention" not in out[doc_id]["ous"][ou]:
                    out[doc_id]["ous"][ou].append("mention")
    for v in out.values():
        v["ous"] = {str(k): sorted(set(h)) for k, h in v["ous"].items()}
    tree = [{"id": u.id, "name": u.name, "parent": u.parent_id} for u in sorted(units, key=lambda u: (u.name or "").lower())]
    return {"docs": out, "units": tree}
