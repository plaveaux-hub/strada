"""
Apply the assessment of a Business Target, Critical Capability or Business Process stated in a
document to the node, when the analyst validates the signal that carries it.

STRADA does not manage the enterprise model: BT / CC / BP and their levels are defined outside the
data organisational unit, documented by hand or inferred from the document collections. This
service only transcribes what a passage states (current level, target level, why, who carries the
element) and keeps the lineage:

  * each note ends with its source (document, page);
  * an EvidenceLink ties the source passage to the node;
  * the node history records the change.

Nothing is applied without a validated signal (human arbitration). Fields the passage does not
state are left untouched.
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.orm import Session

from core.models import DocumentPassage, EvidenceLink, ProjectNode, Signal

logger = logging.getLogger("strada.node_assessment")

ASSESSED_NODE_LEVELS = ("business_target", "critical_capability", "business_process")
LEVELS = ("leading", "on_par", "basic")

# Form fields of the review page (reformulate dialog) that override the proposal
FORM_FIELDS = ("assess_current_level", "assess_current_note", "assess_target_level",
               "assess_target_note", "assess_carried_by")


def read_form_overrides(form) -> Optional[dict]:
    """The analyst's corrections from the review form, or None when the form does not carry them.
    An empty value clears the field (the analyst removed it)."""
    if form is None or form.get("assess_form") != "1":
        return None
    out = {}
    for key in FORM_FIELDS:
        value = " ".join(str(form.get(key) or "").split()) or None
        if key.endswith("_level") and value is not None and value not in LEVELS:
            value = None
        out[key] = value
    return out


def has_assessment(sig: Signal) -> bool:
    return any(getattr(sig, k, None) for k in FORM_FIELDS)


def _source_label(db: Session, sig: Signal) -> str:
    if not sig.source_passage_id:
        return "document"
    passage = db.get(DocumentPassage, sig.source_passage_id)
    if passage is None:
        return "document"
    doc = passage.document
    title = (doc.title or doc.filename) if doc else "document"
    return f"{title}, p. {passage.page_number}" if passage.page_number else title


def _resolve_person(db: Session, project_id: int, name: str, user_id: Optional[int]) -> int:
    """Stakeholder id for a named person: the existing one when the name matches, else a new one."""
    from packages.matrices.services.re_actor_service import create_stakeholder, match_stakeholder
    found = match_stakeholder(db, project_id, name)
    if found is not None:
        return found.id
    return create_stakeholder(db, project_id, full_name=name, source="ai_proposal",
                              confidence=0.7, user_id=user_id).id


def apply_signal_assessment(
    db: Session,
    *,
    sig: Signal,
    node: Optional[ProjectNode],
    analyst: str,
    user_id: Optional[int] = None,
    overrides: Optional[dict] = None,
) -> dict:
    """
    Write the assessment carried by a validated signal onto its BT / CC / BP node.

    ``overrides`` (from the review form) replace the proposed values; the signal is updated with
    the values actually applied, so it records what the analyst validated.
    Returns {"applied": [field names], "evidence_link_id": id or None}.
    """
    result = {"applied": [], "evidence_link_id": None}
    if node is None or node.level not in ASSESSED_NODE_LEVELS:
        return result
    if overrides is not None:
        for key, value in overrides.items():
            setattr(sig, key, value)
    if not has_assessment(sig):
        return result

    source = _source_label(db, sig)

    def note(text: Optional[str]) -> Optional[str]:
        return f"{text} [Source: {source}]" if text else f"[Source: {source}]"

    before = {k: getattr(node, k) for k in ("current_level", "current_note", "target_level", "target_note",
                                            "carried_by_stakeholder_id", "carried_by_user_id")}
    if sig.assess_current_level in LEVELS:
        node.current_level = sig.assess_current_level
        node.current_note = note(sig.assess_current_note)
        result["applied"].append("current_level")
    if sig.assess_target_level in LEVELS:
        node.target_level = sig.assess_target_level
        node.target_note = note(sig.assess_target_note)
        result["applied"].append("target_level")
    if sig.assess_carried_by:
        node.carried_by_stakeholder_id = _resolve_person(db, node.project_id, sig.assess_carried_by, user_id)
        node.carried_by_user_id = None
        result["applied"].append("carried_by")
    if not result["applied"]:
        return result

    db.flush()
    if sig.source_passage_id:
        link = EvidenceLink(
            passage_id=sig.source_passage_id, entity_type=node.level, entity_id=str(node.id),
            source="ai_extracted", created_by=user_id, analysis_run_id=sig.analysis_run_id,
            confidence=1.0, relevance_note="Assessment: " + ", ".join(result["applied"]) + f" (signal #{sig.id})",
        )
        db.add(link)
        db.flush()
        result["evidence_link_id"] = link.id

    from api.routes.nodes import _snapshot
    _snapshot(db, node, "updated", analyst,
              f"Assessment from signal #{sig.id} ({source}): " + ", ".join(result["applied"]), before=before)
    return result
