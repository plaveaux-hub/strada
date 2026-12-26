"""
intake_service — X-2: the project's pattern catalogue (starts empty), assessments and hypotheses.

* The Data Office builds its own catalogue: contexts, starting positions, external changes with their
  obligations, and signatures (capabilities typically weak, typically solid, or added to the scope).
* An assessment selects patterns, each with a why. Generating hypotheses turns the weak / solid
  signatures of the selected patterns into hypotheses; the analyst confirms or refutes each one,
  ideally with a document. A verdict never sets a level: levels are set on the DC page, with their why.
* Assessments are kept: confirming one supersedes the previously confirmed one.
"""
from __future__ import annotations
from core.timeutil import utcnow

import json
from datetime import date
from typing import Optional

from sqlalchemy.orm import Session
from core.ai_json import safe_json_field

from core.models import (
    PATTERN_KINDS, SIGNATURE_ROLES, VERDICTS, DiagAssessment, DiagHypothesis, DiagPattern,
    DiagPatternObligation, DiagPatternSignature, DOMNode, ProjectDocument,
)

ANCHOR_LEVELS = ("macro_process", "l2_capability", "l3_sub_capability")
OBLIGATION_LEVELS = ("basic", "on_par", "leading")


def _text(v, what: str, required: bool = True, n: int = 0) -> Optional[str]:
    v = (v or "").strip()
    if required and not v:
        raise ValueError(f"{what} is required.")
    return (v[:n] if n else v) or None


def _anchor(db: Session, anchor_id: str) -> DOMNode:
    node = db.get(DOMNode, (anchor_id or "").strip())
    if node is None or node.level not in ANCHOR_LEVELS:
        raise ValueError(f"'{anchor_id}' is not a capability of the DOM taxonomy.")
    return node


def _day(raw) -> Optional[date]:
    if not raw:
        return None
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw).strip())
    except ValueError:
        raise ValueError(f"'{raw}' is not a date (YYYY-MM-DD).")


def anchor_choices(db: Session) -> list:
    return [{"id": n.id, "label": n.label_en, "level": n.level}
            for n in db.query(DOMNode).filter(DOMNode.level.in_(ANCHOR_LEVELS)).order_by(DOMNode.id)]


# ── catalogue ────────────────────────────────────────────────────────────────

def get_pattern(db: Session, project_id: int, pattern_id) -> DiagPattern:
    p = db.query(DiagPattern).filter_by(id=int(pattern_id), project_id=project_id).first()
    if p is None:
        raise ValueError("Pattern not found in this project.")
    return p


def save_pattern(db: Session, project_id: int, *, kind: str, name: str, category=None, jurisdiction=None,
                 description=None, source_note=None, pattern_id=None, user_id=None) -> DiagPattern:
    if kind not in PATTERN_KINDS:
        raise ValueError(f"Invalid kind. Allowed: {PATTERN_KINDS}")
    p = get_pattern(db, project_id, pattern_id) if pattern_id else DiagPattern(project_id=project_id,
                                                                                 created_by=user_id)
    p.kind, p.name = kind, _text(name, "A name", n=200)
    p.category, p.jurisdiction = _text(category, "", False, 100), _text(jurisdiction, "", False, 100)
    p.description, p.source_note = _text(description, "", False), _text(source_note, "", False)
    db.add(p)
    db.commit()
    return p


def archive_pattern(db: Session, project_id: int, pattern_id, archived: bool = True) -> DiagPattern:
    p = get_pattern(db, project_id, pattern_id)
    p.archived = archived
    db.commit()
    return p


def add_signature(db: Session, project_id: int, pattern_id, *, dc_anchor_id: str, role: str, why: str) -> DiagPatternSignature:
    p = get_pattern(db, project_id, pattern_id)
    if role not in SIGNATURE_ROLES:
        raise ValueError(f"Invalid role. Allowed: {SIGNATURE_ROLES}")
    node = _anchor(db, dc_anchor_id)
    if db.query(DiagPatternSignature).filter_by(pattern_id=p.id, dc_anchor_id=node.id, role=role).first():
        raise ValueError("This capability already has this role in the pattern.")
    s = DiagPatternSignature(pattern_id=p.id, dc_anchor_id=node.id, role=role, why=_text(why, "A why"))
    db.add(s)
    db.commit()
    return s


def delete_signature(db: Session, project_id: int, signature_id) -> None:
    s = db.get(DiagPatternSignature, int(signature_id))
    if s is None or get_pattern(db, project_id, s.pattern_id) is None:
        raise ValueError("Signature not found.")
    db.delete(s)
    db.commit()


def save_obligation(db: Session, project_id: int, pattern_id, *, obligation: str, target_anchors: list,
                    required_level: str = "basic", what_to_do=None, evidence_expected=None, due_date=None,
                    obligation_id=None) -> DiagPatternObligation:
    p = get_pattern(db, project_id, pattern_id)
    if p.kind != "external_change":
        raise ValueError("Only an external change carries obligations.")
    if required_level not in OBLIGATION_LEVELS:
        raise ValueError(f"Invalid level. Allowed: {OBLIGATION_LEVELS}")
    anchors = [a for a in dict.fromkeys(x.strip() for x in target_anchors if x and x.strip())]
    if not anchors:
        raise ValueError("Give at least one target capability.")
    for a in anchors:
        _anchor(db, a)
    o = db.get(DiagPatternObligation, int(obligation_id)) if obligation_id else DiagPatternObligation(pattern_id=p.id)
    if o is None or o.pattern_id != p.id:
        raise ValueError("Obligation not found.")
    o.obligation = _text(obligation, "The obligation", n=300)
    o.what_to_do, o.evidence_expected = _text(what_to_do, "", False), _text(evidence_expected, "", False)
    o.target_anchors, o.required_level, o.due_date = json.dumps(anchors), required_level, _day(due_date)
    db.add(o)
    db.commit()
    return o


def delete_obligation(db: Session, project_id: int, obligation_id) -> None:
    o = db.get(DiagPatternObligation, int(obligation_id))
    if o is None:
        raise ValueError("Obligation not found.")
    get_pattern(db, project_id, o.pattern_id)
    db.delete(o)
    db.commit()


def catalogue(db: Session, project_id: int, include_archived: bool = False) -> list:
    q = db.query(DiagPattern).filter(DiagPattern.project_id == project_id)
    if not include_archived:
        q = q.filter(DiagPattern.archived.is_(False))
    pats = q.order_by(DiagPattern.kind, DiagPattern.name).all()
    ids = [p.id for p in pats]
    sigs, obls = {}, {}
    if ids:
        for s in db.query(DiagPatternSignature).filter(DiagPatternSignature.pattern_id.in_(ids)):
            sigs.setdefault(s.pattern_id, []).append(s)
        for o in db.query(DiagPatternObligation).filter(DiagPatternObligation.pattern_id.in_(ids)):
            obls.setdefault(o.pattern_id, []).append(o)
    return [{"pattern": p, "signatures": sigs.get(p.id, []), "obligations": obls.get(p.id, [])} for p in pats]


def obligation_anchors(o: DiagPatternObligation) -> list:
    try:
        return list(safe_json_field(o.target_anchors, default=[]))
    except ValueError:
        return []


# ── assessments and hypotheses ───────────────────────────────────────────────

def assessments(db: Session, project_id: int) -> list:
    return (db.query(DiagAssessment).filter(DiagAssessment.project_id == project_id)
            .order_by(DiagAssessment.id.desc()).all())


def current_assessment(db: Session, project_id: int) -> Optional[DiagAssessment]:
    """The assessment a diagnosis reads: the latest draft if any, else the confirmed one."""
    rows = [a for a in assessments(db, project_id) if a.status != "superseded"]
    return next((a for a in rows if a.status == "draft"), None) or next(iter(rows), None)


def get_assessment(db: Session, project_id: int, assessment_id) -> DiagAssessment:
    a = db.query(DiagAssessment).filter_by(id=int(assessment_id), project_id=project_id).first()
    if a is None:
        raise ValueError("Assessment not found in this project.")
    return a


def selection(a: DiagAssessment) -> list:
    try:
        return list(safe_json_field(a.selected, default=[]))
    except ValueError:
        return []


def new_assessment(db: Session, project_id: int, *, name: str, assessed_on=None, user_id=None) -> DiagAssessment:
    """A new draft, starting from the selection and verdicts of the current assessment."""
    if any(a.status == "draft" for a in assessments(db, project_id)):
        raise ValueError("A draft assessment is already open: confirm it or continue it.")
    prev = current_assessment(db, project_id)
    a = DiagAssessment(project_id=project_id, name=_text(name, "A name", n=200),
                       assessed_on=_day(assessed_on) or date.today(), status="draft",
                       selected=prev.selected if prev else "[]", created_by=user_id)
    db.add(a)
    db.flush()
    if prev is not None:
        for h in db.query(DiagHypothesis).filter(DiagHypothesis.assessment_id == prev.id):
            db.add(DiagHypothesis(project_id=project_id, assessment_id=a.id, pattern_id=h.pattern_id,
                                  dc_anchor_id=h.dc_anchor_id, expected=h.expected, verdict=h.verdict,
                                  verdict_note=h.verdict_note, evidence_document_id=h.evidence_document_id,
                                  decided_by=h.decided_by, decided_at=h.decided_at))
    db.commit()
    return a


def _draft(db: Session, project_id: int, assessment_id) -> DiagAssessment:
    a = get_assessment(db, project_id, assessment_id)
    if a.status != "draft":
        raise ValueError("Only a draft assessment can be changed: start a new assessment.")
    return a


def select_pattern(db: Session, project_id: int, assessment_id, pattern_id, why: str) -> DiagAssessment:
    a = _draft(db, project_id, assessment_id)
    p = get_pattern(db, project_id, pattern_id)
    sel = [s for s in selection(a) if s["pattern_id"] != p.id]
    if p.kind == "starting_position" and any(get_pattern(db, project_id, s["pattern_id"]).kind == "starting_position"
                                             for s in sel):
        raise ValueError("An assessment has one starting position: remove the other one first.")
    sel.append({"pattern_id": p.id, "why": _text(why, "A why")})
    a.selected = json.dumps(sel)
    db.commit()
    return a


def unselect_pattern(db: Session, project_id: int, assessment_id, pattern_id) -> DiagAssessment:
    a = _draft(db, project_id, assessment_id)
    a.selected = json.dumps([s for s in selection(a) if s["pattern_id"] != int(pattern_id)])
    # hypotheses of that pattern without a verdict go; decided ones stay, as a record
    db.query(DiagHypothesis).filter(DiagHypothesis.assessment_id == a.id, DiagHypothesis.pattern_id == int(pattern_id),
                                    DiagHypothesis.verdict == "unknown").delete(synchronize_session=False)
    db.commit()
    return a


def generate_hypotheses(db: Session, project_id: int, assessment_id) -> int:
    """One hypothesis per weak / solid signature of the selected patterns. Idempotent."""
    a = _draft(db, project_id, assessment_id)
    ids = [s["pattern_id"] for s in selection(a)]
    have = {(h.pattern_id, h.dc_anchor_id, h.expected) for h in
            db.query(DiagHypothesis).filter(DiagHypothesis.assessment_id == a.id)}
    n = 0
    for s in db.query(DiagPatternSignature).filter(DiagPatternSignature.pattern_id.in_(ids or [-1]),
                                                   DiagPatternSignature.role != "adds_scope"):
        exp = "weak" if s.role == "typically_weak" else "solid"
        if (s.pattern_id, s.dc_anchor_id, exp) in have:
            continue
        db.add(DiagHypothesis(project_id=project_id, assessment_id=a.id, pattern_id=s.pattern_id,
                              dc_anchor_id=s.dc_anchor_id, expected=exp, verdict="unknown"))
        have.add((s.pattern_id, s.dc_anchor_id, exp))
        n += 1
    db.commit()
    return n


def set_verdict(db: Session, project_id: int, hypothesis_id, *, verdict: str, note=None, document_id=None,
                user_id=None) -> DiagHypothesis:
    h = db.query(DiagHypothesis).filter_by(id=int(hypothesis_id), project_id=project_id).first()
    if h is None:
        raise ValueError("Hypothesis not found.")
    _draft(db, project_id, h.assessment_id)
    if verdict not in VERDICTS:
        raise ValueError(f"Invalid verdict. Allowed: {VERDICTS}")
    doc = None
    if document_id:
        doc = db.query(ProjectDocument).filter_by(id=int(document_id), project_id=project_id).first()
        if doc is None:
            raise ValueError("Document not found in this project.")
    if verdict != "unknown" and not doc and not (note or "").strip():
        raise ValueError("A verdict needs a document or a note saying what it rests on.")
    h.verdict, h.verdict_note = verdict, _text(note, "", False)
    h.evidence_document_id = doc.id if doc else None
    h.decided_by, h.decided_at = (user_id, utcnow()) if verdict != "unknown" else (None, None)
    db.commit()
    return h


def confirm(db: Session, project_id: int, assessment_id) -> DiagAssessment:
    a = _draft(db, project_id, assessment_id)
    if not selection(a):
        raise ValueError("Select at least one pattern before confirming.")
    for other in assessments(db, project_id):
        if other.id != a.id and other.status == "confirmed":
            other.status = "superseded"
    a.status, a.confirmed_at = "confirmed", utcnow()
    db.commit()
    return a


def hypotheses(db: Session, assessment_id: int) -> list:
    return (db.query(DiagHypothesis).filter(DiagHypothesis.assessment_id == assessment_id)
            .order_by(DiagHypothesis.dc_anchor_id, DiagHypothesis.id).all())


def selected_obligations(db: Session, assessment: Optional[DiagAssessment]) -> list:
    """Obligations of the external changes the assessment selects."""
    if assessment is None:
        return []
    ids = [s["pattern_id"] for s in selection(assessment)]
    if not ids:
        return []
    pats = {p.id: p for p in db.query(DiagPattern).filter(DiagPattern.id.in_(ids),
                                                           DiagPattern.kind == "external_change")}
    return [(pats[o.pattern_id], o) for o in db.query(DiagPatternObligation)
            .filter(DiagPatternObligation.pattern_id.in_(list(pats) or [-1])).order_by(DiagPatternObligation.id)]


def scope_anchors(db: Session, assessment: Optional[DiagAssessment]) -> set:
    """Capabilities the selected patterns add to the scope."""
    if assessment is None:
        return set()
    ids = [s["pattern_id"] for s in selection(assessment)]
    return {s.dc_anchor_id for s in db.query(DiagPatternSignature).filter(
        DiagPatternSignature.pattern_id.in_(ids or [-1]), DiagPatternSignature.role == "adds_scope")}
