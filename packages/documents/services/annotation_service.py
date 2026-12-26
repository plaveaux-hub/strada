"""
packages/documents/services/annotation_service.py

WorkAnnotation CRUD + threading + @mention fan-out.

Thread model:
  - Root annotation : parent_id = None
  - Reply           : parent_id = root.id
  - list_threads()  returns roots with .replies loaded (oldest-first within thread)
  - Resolving a root closes the thread; replies are always readable (audit trail)
  - object_label is stored at creation time and preserved permanently
"""

from __future__ import annotations
from core.timeutil import utcnow

import logging
import re
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    WorkAnnotation,
    ProjectNotification,
    User,
    ProjectMember,
)

logger = logging.getLogger(__name__)

_MENTION_RE = re.compile(r"@(\w+)", re.IGNORECASE)


# ── helpers ──────────────────────────────────────────────────────────────────

def _extract_mentions(body: str) -> list[str]:
    return list({m.lower() for m in _MENTION_RE.findall(body)})


def _resolve_mention_user_ids(
    db: Session,
    project_id: int,
    usernames: list[str],
    exclude_user_id: int,
) -> list[int]:
    if not usernames:
        return []

    from sqlalchemy import func as _sqlfunc
    users = (
        db.query(User)
        .filter(
            _sqlfunc.lower(User.username).in_(usernames),
            User.active == True,
        )
        .all()
    )
    member_ids = {
        m.user_id
        for m in db.query(ProjectMember)
        .filter(ProjectMember.project_id == project_id)
        .all()
    }
    admin_ids = {u.id for u in db.query(User).filter(User.role == "admin").all()}

    return [
        u.id for u in users
        if u.id != exclude_user_id and (u.id in member_ids or u.id in admin_ids)
    ]


def _fan_out_mentions(
    db: Session,
    project_id: int,
    annotation: WorkAnnotation,
    sender_id: int,
    author_username: str,
) -> None:
    usernames = _extract_mentions(annotation.body)
    if not usernames:
        return

    recipient_ids = _resolve_mention_user_ids(
        db, project_id, usernames, exclude_user_id=sender_id
    )
    if not recipient_ids:
        return

    preview = annotation.body[:120] + ("…" if len(annotation.body) > 120 else "")
    topic   = annotation.object_label or f"{annotation.object_type} {annotation.object_id}"

    for rid in recipient_ids:
        db.add(ProjectNotification(
            project_id   = project_id,
            recipient_id = rid,
            sender_id    = sender_id,
            type         = "annotation_mention",
            object_type  = annotation.object_type,
            object_id    = str(annotation.id),
            message      = f"@{author_username} mentioned you on '{topic}': {preview}",
        ))
        logger.debug("annotation: mention → user %d for ann %d", rid, annotation.id)


# ── public API ────────────────────────────────────────────────────────────────

def create_annotation(
    db: Session,
    project_id: int,
    object_type: str,
    object_id: str,
    annotation_type: str,
    body: str,
    author_id: int,
    object_label: Optional[str] = None,
    parent_id: Optional[int] = None,
    llm_eligible: bool = False,
    llm_role: Optional[str] = None,
) -> WorkAnnotation:
    """
    Create a WorkAnnotation.
    - If parent_id is given → this is a reply in an existing thread.
    - object_label is inherited from the parent if not provided explicitly.
    - Fan-out fires for ALL types containing @mentions.
    - llm_eligible / llm_role : opt-in LLM enrichment layer (WP-A).
    """
    if annotation_type not in ("note", "question", "message"):
        annotation_type = "note"

    body = body.strip()
    if not body:
        raise ValueError("Annotation body cannot be empty")
    if len(body) > 4000:
        raise ValueError("Annotation body exceeds 4000 characters")

    # Validate llm_role if eligible
    if llm_eligible and llm_role:
        try:
            llm_role = validate_llm_role(annotation_type, llm_role)
        except ValueError:
            llm_role = "context"  # safe fallback

    # Load author before flush
    author = db.get(User, author_id)
    author_username = author.username if author else "unknown"

    # Inherit label from parent if this is a reply
    effective_label = object_label
    if parent_id and not effective_label:
        parent = db.get(WorkAnnotation, parent_id)
        if parent:
            effective_label = parent.object_label
            # Replies always belong to the same object as the root
            object_type = parent.object_type
            object_id   = parent.object_id

    ann = WorkAnnotation(
        project_id      = project_id,
        object_type     = object_type,
        object_id       = str(object_id),
        object_label    = effective_label,
        annotation_type = annotation_type,
        body            = body,
        author_id       = author_id,
        parent_id       = parent_id,
        llm_eligible    = llm_eligible,
        llm_role        = llm_role if llm_eligible else None,
    )
    db.add(ann)
    db.flush()

    _fan_out_mentions(db, project_id, ann,
                      sender_id=author_id, author_username=author_username)
    db.commit()
    return ann


def list_threads(
    db: Session,
    project_id: int,
    object_type: str,
    object_id: str,
    include_resolved: bool = True,
) -> list[WorkAnnotation]:
    """
    Return root annotations (parent_id IS NULL) for the object,
    with their .replies pre-loaded, oldest-first.
    Resolved threads are always returned so the audit trail is preserved.
    """
    q = (
        db.query(WorkAnnotation)
        .filter(
            WorkAnnotation.project_id  == project_id,
            WorkAnnotation.object_type == object_type,
            WorkAnnotation.object_id   == str(object_id),
            WorkAnnotation.parent_id   == None,   # noqa: E711 — SQLAlchemy uses == None
        )
        .order_by(WorkAnnotation.created_at)
    )
    if not include_resolved:
        q = q.filter(WorkAnnotation.resolved == False)  # noqa: E712
    return q.all()


def list_annotations(
    db: Session,
    project_id: int,
    object_type: str,
    object_id: str,
    include_resolved: bool = True,
) -> list[WorkAnnotation]:
    """Flat list — kept for backward compat. Prefer list_threads() for UI."""
    return list_threads(db, project_id, object_type, object_id, include_resolved)


def resolve_annotation(
    db: Session,
    annotation_id: int,
    resolver_id: int,
) -> Optional[WorkAnnotation]:
    """
    Mark a ROOT annotation (thread) as resolved.
    Replies are never resolved individually — they remain readable.
    """
    ann = db.get(WorkAnnotation, annotation_id)
    if not ann:
        return None
    if ann.parent_id is not None:
        # Resolve the root instead
        ann = db.get(WorkAnnotation, ann.parent_id)
        if not ann:
            return None
    ann.resolved    = True
    ann.resolved_by = resolver_id
    ann.resolved_at = utcnow()
    db.commit()
    return ann


def delete_annotation(
    db: Session,
    annotation_id: int,
    requester_id: int,
    is_admin: bool = False,
) -> bool:
    ann = db.get(WorkAnnotation, annotation_id)
    if not ann:
        return False
    if ann.author_id != requester_id and not is_admin:
        raise PermissionError("Only the annotation author or an admin can delete it")
    db.delete(ann)
    db.commit()
    return True


def get_annotation_count(
    db: Session,
    project_id: int,
    object_type: str,
    object_id: str,
) -> dict:
    rows = (
        db.query(WorkAnnotation.annotation_type, WorkAnnotation.resolved)
        .filter(
            WorkAnnotation.project_id  == project_id,
            WorkAnnotation.object_type == object_type,
            WorkAnnotation.object_id   == str(object_id),
            WorkAnnotation.parent_id   == None,  # noqa — count threads only
        )
        .all()
    )
    counts = {"note": 0, "question": 0, "message": 0, "unresolved": 0, "total": len(rows)}
    for atype, resolved in rows:
        counts[atype] = counts.get(atype, 0) + 1
        if not resolved:
            counts["unresolved"] += 1
    return counts


def get_annotation_count_by_object(
    db: Session,
    project_id: int,
    object_type: str,
    object_ids: list,
) -> dict:
    """
    Return a dict {object_id: count} for a list of object IDs.
    Used by passages-view to show annotation badges per passage.
    """
    if not object_ids:
        return {}
    from sqlalchemy import func
    rows = (
        db.query(WorkAnnotation.object_id, func.count(WorkAnnotation.id))
        .filter(
            WorkAnnotation.project_id  == project_id,
            WorkAnnotation.object_type == object_type,
            WorkAnnotation.object_id.in_([str(i) for i in object_ids]),
            WorkAnnotation.parent_id   == None,  # noqa
        )
        .group_by(WorkAnnotation.object_id)
        .all()
    )
    return {int(oid): cnt for oid, cnt in rows}


def is_post_mortem(
    ann: WorkAnnotation,
    db: Session,
) -> bool:
    """
    Return True if this annotation is Post-Mortem:
    created AFTER the CollectionRun covering the annotated document was closed.

    A Post-Mortem annotation cannot have influenced the signals/tensions
    detected during that period — it must never be injected into historical
    LLM inference as if it were prior knowledge.

    Applies to object_type in ('document', 'passage').
    For other object types, always returns False (no period concept).
    """
    if ann.object_type not in ("document", "passage"):
        return False
    if not ann.created_at:
        return False

    try:
        from core.models import ProjectDocument, CollectionRun

        # Resolve document_id
        if ann.object_type == "document":
            doc_id = int(ann.object_id)
        else:
            # passage → find parent document
            from core.models import DocumentPassage
            passage = db.query(DocumentPassage).filter(
                DocumentPassage.id == int(ann.object_id)
            ).first()
            if not passage:
                return False
            doc_id = passage.document_id

        # Find the CollectionRun for this document
        doc = db.query(ProjectDocument).filter(
            ProjectDocument.id == doc_id
        ).first()
        if not doc or not doc.collection_run_id:
            return False

        run = db.query(CollectionRun).filter(
            CollectionRun.id == doc.collection_run_id
        ).first()
        if not run:
            return False

        # Post-Mortem: annotation created after run was closed
        if run.status == "closed" and run.closed_at:
            return ann.created_at > run.closed_at

        return False

    except Exception:
        return False


def get_my_workspace_annotations(
    db: Session,
    project_id: int,
    user_id: int,
    limit: int = 20,
) -> list[WorkAnnotation]:
    """
    Return unresolved root annotations (threads) for My Workspace:
    authored by the user OR @mentioned.
    """
    authored = (
        db.query(WorkAnnotation)
        .filter(
            WorkAnnotation.project_id == project_id,
            WorkAnnotation.author_id  == user_id,
            WorkAnnotation.resolved   == False,
            WorkAnnotation.parent_id  == None,
        )
        .all()
    )

    mention_ann_ids = [
        int(n.object_id)
        for n in db.query(ProjectNotification)
        .filter(
            ProjectNotification.recipient_id == user_id,
            ProjectNotification.type         == "annotation_mention",
        )
        .all()
        if n.object_id and n.object_id.isdigit()
    ]

    mentioned: list[WorkAnnotation] = []
    if mention_ann_ids:
        mentioned = (
            db.query(WorkAnnotation)
            .filter(
                WorkAnnotation.id.in_(mention_ann_ids),
                WorkAnnotation.project_id == project_id,
                WorkAnnotation.resolved   == False,
            )
            .all()
        )
        # Walk up to root for replies
        roots: list[WorkAnnotation] = []
        for ann in mentioned:
            if ann.parent_id:
                root = db.get(WorkAnnotation, ann.parent_id)
                if root and not root.resolved:
                    roots.append(root)
            else:
                roots.append(ann)
        mentioned = roots

    seen: set[int] = set()
    result: list[WorkAnnotation] = []
    for ann in authored + mentioned:
        if ann.id not in seen:
            seen.add(ann.id)
            result.append(ann)

    result.sort(key=lambda a: a.created_at or datetime.min, reverse=True)
    return result[:limit]


# ══════════════════════════════════════════════════════════════════════════════
# LLM Enrichment — WP-A : Weight Computation & Corpus Building
# ══════════════════════════════════════════════════════════════════════════════

import math
from dataclasses import dataclass, field

# ── Constants ─────────────────────────────────────────────────────────────────

# Decay rate λ per object_type (months half-life).
# Lower λ = slower decay (governance objects stay relevant longer).
# Higher λ = faster decay (operational objects expire quickly).
_LAMBDA_BY_TYPE: dict[str, float] = {
    "node":       0.04,   # ~17 months half-life
    "edge":       0.06,   # ~12 months
    "signal":     0.08,   # ~9  months
    "tension":    0.08,
    "dc_anchor":  0.05,
    "document":   0.06,
    "re_staging": 0.10,   # ~7  months — operational, fast decay
    "tif":        0.04,
    "excom":      0.03,   # ~23 months — board-level, slow decay
    "sdri":       0.03,
    "org_unit":   0.03,
    "decision":   0.02,   # ~35 months — decisions have long governance life
}
_LAMBDA_DEFAULT = 0.06

# Weight modifiers by annotation_type
_TYPE_WEIGHT: dict[str, float] = {
    "note":     1.0,
    "question": 0.7,
    "message":  0.3,
}

# Status modifier
_STATUS_WEIGHT_OPEN     = 1.0
_STATUS_WEIGHT_RESOLVED = 0.5

# Inline marker modifiers (applied per HTML chunk)
_MARKER_WEIGHT: dict[str, float] = {
    "critical": 2.0,   # capped at 1.0 after multiplication
    "exclude":  0.0,
    None:       1.0,
}

# Minimum weight below which a chunk is considered expired
LLM_WEIGHT_THRESHOLD_DEFAULT = 0.05

# LLM roles allowed per annotation_type
_VALID_ROLES = {"context", "rationale", "constraint", "validation"}
_ROLE_RESTRICTIONS: dict[str, set[str]] = {
    # message type cannot be constraint or rationale
    "message": {"context", "validation"},
}


# ── Decay function ─────────────────────────────────────────────────────────────

def compute_decay(created_at: datetime, object_type: str) -> float:
    """Exponential decay: exp(-λ × months_elapsed). Returns [0.0, 1.0]."""
    lam = _LAMBDA_BY_TYPE.get(object_type, _LAMBDA_DEFAULT)
    months = max(0.0, (utcnow() - created_at).days / 30.44)
    return math.exp(-lam * months)


def compute_llm_weight(ann: "WorkAnnotation") -> float:
    """
    Compute the base llm_weight for a WorkAnnotation.

    weight = decay(age, object_type) × type_weight × status_weight

    Marker modifiers are applied per-chunk at indexation time, not here.
    Returns 0.0 if llm_eligible is False.
    """
    if not ann.llm_eligible:
        return 0.0
    decay    = compute_decay(ann.created_at or utcnow(), ann.object_type)
    tw       = _TYPE_WEIGHT.get(ann.annotation_type, 1.0)
    sw       = _STATUS_WEIGHT_RESOLVED if ann.resolved else _STATUS_WEIGHT_OPEN
    return round(decay * tw * sw, 6)


def validate_llm_role(annotation_type: str, role: Optional[str]) -> Optional[str]:
    """
    Validate and normalise llm_role.
    Returns the role if valid, raises ValueError otherwise.
    Role is optional (None) when llm_eligible=False.
    """
    if role is None:
        return None
    role = role.strip().lower()
    if role not in _VALID_ROLES:
        raise ValueError(f"Invalid llm_role '{role}'. Must be one of {_VALID_ROLES}.")
    allowed = _ROLE_RESTRICTIONS.get(annotation_type)
    if allowed and role not in allowed:
        raise ValueError(
            f"llm_role '{role}' is not allowed for annotation_type '{annotation_type}'. "
            f"Allowed: {allowed}."
        )
    return role


# ── Chunk model ────────────────────────────────────────────────────────────────

@dataclass
class AnnotationChunk:
    """
    A single injectable segment of an annotation, after marker-based segmentation.
    Chunks with marker='exclude' are dropped before injection.
    Chunks with marker='critical' are sorted first in the prompt.
    """
    annotation_id: int
    project_id:    int
    object_type:   str
    object_id:     str
    text:          str
    weight:        float        # base_weight × marker_modifier, capped at 1.0
    role:          str          # inherited from parent annotation
    marker:        Optional[str] = None        # 'critical' | 'exclude' | None
    # F-03: carry created_at to avoid re-querying in annotation_prompt_injector
    created_at:    Optional[datetime] = None


@dataclass
class AnnotationCorpus:
    """
    Result of get_annotation_corpus() for a given (object_type, object_id).

    eligible    : chunks ready for LLM injection (weight >= threshold)
    expired     : chunks that existed but decayed below threshold
    total_count : all work_annotations on this object (for coverage reporting)
    """
    eligible:    list[AnnotationChunk] = field(default_factory=list)
    expired:     list[AnnotationChunk] = field(default_factory=list)
    total_count: int = 0

    @property
    def is_empty(self) -> bool:
        return len(self.eligible) == 0

    @property
    def has_expired(self) -> bool:
        """True when expired annotations exist but no eligible ones remain."""
        return len(self.expired) > 0 and self.is_empty


# ── HTML chunk parser ──────────────────────────────────────────────────────────

def _parse_chunks(
    ann: "WorkAnnotation",
    base_weight: float,
) -> list[AnnotationChunk]:
    """
    Parse the annotation body (HTML from RTF editor) into AnnotationChunk list.

    Rules:
    - <span class="ann-llm-critical">…</span> → marker_modifier = 2.0 (cap 1.0)
    - <span class="ann-llm-exclude">…</span>  → marker_modifier = 0.0 (dropped)
    - Remaining text nodes                     → marker_modifier = 1.0

    Returns list of chunks. Exclude chunks are included with weight=0.0 so the
    caller can distinguish them from absent text.
    """
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        # bs4 not installed — treat entire body as plain text neutral chunk
        logger.warning("beautifulsoup4 not installed — annotation chunk parsing degraded. "
                       "Run: pip install beautifulsoup4")
        text = (ann.body or "").strip()
        if not text:
            return []
        return [AnnotationChunk(
            annotation_id=ann.id, project_id=ann.project_id,
            object_type=ann.object_type, object_id=str(ann.object_id),
            text=text, weight=min(base_weight, 1.0),
            role=ann.llm_role or "context", marker=None,
            created_at=ann.created_at,
        )]
    try:
        soup = BeautifulSoup(ann.body or "", "html.parser")
    except Exception:
        # Fallback: treat entire body as plain text neutral chunk
        return [AnnotationChunk(
            annotation_id=ann.id, project_id=ann.project_id,
            object_type=ann.object_type, object_id=str(ann.object_id),
            text=(ann.body or "").strip(), weight=min(base_weight, 1.0),
            role=ann.llm_role or "context", marker=None,
            created_at=ann.created_at,
        )]

    chunks: list[AnnotationChunk] = []

    def _add_chunk(text: str, marker: Optional[str]) -> None:
        text = text.strip()
        if not text:
            return
        modifier = _MARKER_WEIGHT.get(marker, 1.0)
        weight   = min(base_weight * modifier, 1.0)
        chunks.append(AnnotationChunk(
            annotation_id=ann.id, project_id=ann.project_id,
            object_type=ann.object_type, object_id=str(ann.object_id),
            text=text, weight=weight,
            role=ann.llm_role or "context", marker=marker,
            created_at=ann.created_at,   # F-03: carry through to avoid re-query
        ))

    # Walk top-level nodes; extract marked spans inline
    for node in soup.children:
        if hasattr(node, "attrs"):
            cls = " ".join(node.get("class", []))
            if "ann-llm-critical" in cls:
                _add_chunk(node.get_text(), "critical")
                continue
            if "ann-llm-exclude" in cls:
                _add_chunk(node.get_text(), "exclude")
                continue
        # Plain text or unrecognised element — extract text neutrally
        text = node.get_text() if hasattr(node, "get_text") else str(node)
        _add_chunk(text, None)

    # If body had no recognisable structure, fall back to full text
    if not chunks:
        _add_chunk(soup.get_text(), None)

    return chunks


# ── Public API ─────────────────────────────────────────────────────────────────

def recompute_llm_weight(ann: "WorkAnnotation", db: Session) -> float:
    """
    Recompute and persist llm_weight for a single annotation.
    Called after opt-in toggle or during scheduled reindexation.
    Returns the new weight.
    """
    weight = compute_llm_weight(ann)
    ann.llm_weight = weight
    db.flush()
    return weight


def get_annotation_corpus(
    project_id:    int,
    object_type:   str,
    object_id:     str,
    db:            Session,
    threshold:     float = LLM_WEIGHT_THRESHOLD_DEFAULT,
) -> AnnotationCorpus:
    """
    Build the AnnotationCorpus for a given DOM object.

    Queries all opt-in annotations, segments into chunks, separates
    eligible (weight >= threshold) from expired (weight < threshold).

    Always returns an AnnotationCorpus — never raises.
    """
    corpus = AnnotationCorpus()

    try:
        annotations = (
            db.query(WorkAnnotation)
            .filter(
                WorkAnnotation.project_id  == project_id,
                WorkAnnotation.object_type == object_type,
                WorkAnnotation.object_id   == str(object_id),
                WorkAnnotation.llm_eligible == True,     # noqa: E712
            )
            .all()
        )

        corpus.total_count = (
            db.query(WorkAnnotation)
            .filter(
                WorkAnnotation.project_id  == project_id,
                WorkAnnotation.object_type == object_type,
                WorkAnnotation.object_id   == str(object_id),
            )
            .count()
        )

        for ann in annotations:
            # Post-Mortem guard: annotation created after the period was closed.
            # Cannot have influenced historical signals — never inject as prior knowledge.
            if is_post_mortem(ann, db):
                logger.debug(
                    "get_annotation_corpus: skipping post-mortem annotation #%d "
                    "(object=%s:%s, created=%s)",
                    ann.id, object_type, object_id, ann.created_at,
                )
                continue

            base_weight = compute_llm_weight(ann)
            chunks      = _parse_chunks(ann, base_weight)
            for chunk in chunks:
                if chunk.marker == "exclude":
                    continue  # never inject
                if chunk.weight >= threshold:
                    corpus.eligible.append(chunk)
                else:
                    corpus.expired.append(chunk)

        # Sort eligible: critical first, then by weight descending
        corpus.eligible.sort(key=lambda c: (c.marker != "critical", -c.weight))

    except Exception as exc:
        logger.error("get_annotation_corpus failed for %s:%s — %s", object_type, object_id, exc)

    return corpus


def reindex_project_annotations(
    project_id: int,
    db:         Session,
    threshold:  float = LLM_WEIGHT_THRESHOLD_DEFAULT,
) -> dict:
    """
    Recompute llm_weight for all opt-in annotations in a project.
    Called by admin trigger or scheduled job.
    Returns summary stats.
    """
    annotations = (
        db.query(WorkAnnotation)
        .filter(
            WorkAnnotation.project_id   == project_id,
            WorkAnnotation.llm_eligible == True,   # noqa: E712
        )
        .all()
    )

    updated = expired = 0
    for ann in annotations:
        weight = compute_llm_weight(ann)
        ann.llm_weight = weight
        if weight < threshold:
            expired += 1
        else:
            updated += 1

    db.flush()
    logger.info(
        "reindex_project_annotations: project=%s eligible=%s expired=%s",
        project_id, updated, expired,
    )
    return {"eligible": updated, "expired": expired, "total": len(annotations)}
