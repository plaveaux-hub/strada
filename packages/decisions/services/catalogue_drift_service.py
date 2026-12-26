"""
catalogue_drift_service.py — P1 of the catalogue_drift epic (v0.62).

Triggered whenever a ProjectNode is modified (name, description, status).
Responsibilities:
  1. Build a human-readable diff summary (before → after)
  2. Mark all ProjectEdge rows referencing this node as stale
  3. Mark WorkAnnotation rows on this node as stale + reduce llm_weight
  4. Create a Signal of class 'catalogue_drift' in Signal Intel
  5. Notify via project_notifications (DC Owner + project admins)

Called from api/routes/nodes.py update_node() and quick-edit endpoints.
"""

from __future__ import annotations
from core.timeutil import utcnow
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotations only
    from core.models import Signal


import json
import logging
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session
from core.temporal import observed_on
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.catalogue_drift")

# ── Change fields that trigger drift detection ───────────────────────────────
TRACKED_FIELDS = ("name", "description", "status")

# ── Weight multiplier applied to contextual annotations on stale objects ─────
STALE_CONTEXTUAL_WEIGHT_FACTOR = 0.5


def detect_and_apply(
    db: Session,
    *,
    node_id: int,
    project_id: int,
    changed_fields: dict,          # {field: (old_value, new_value)}
    changed_by_user_id: int,
) -> Optional[int]:
    """
    Main entry point. Call after committing node changes.

    Returns the Signal.id created, or None if no drift detected.
    """
    relevant = {
        f: (old, new)
        for f, (old, new) in changed_fields.items()
        if f in TRACKED_FIELDS and old != new
    }
    if not relevant:
        return None

    try:
        from core.models import ProjectNode, ProjectEdge
        from core.models.citizenship.collaboration import WorkAnnotation

        node = db.query(ProjectNode).filter(ProjectNode.id == node_id).first()
        if not node:
            return None

        now = utcnow()

        # ── 1. Build diff summary ─────────────────────────────────────────────
        summary_parts = []
        for field, (old, new) in relevant.items():
            old_s = (old or "")[:80]
            new_s = (new or "")[:80]
            summary_parts.append(f"{field}: \"{old_s}\" → \"{new_s}\"")
        summary = "; ".join(summary_parts)

        # Update node tracking fields
        node.last_catalogue_change    = now
        node.catalogue_change_summary = summary
        db.flush()

        stale_reason = f"node_scope_change:{node_id}"

        # ── 2. Mark related ProjectEdge rows as stale ─────────────────────────
        edges = db.query(ProjectEdge).filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.impact     != None,           # only scored edges matter
        ).filter(
            (ProjectEdge.source_id == str(node_id)) |
            (ProjectEdge.target_id == str(node_id))
        ).all()

        edge_count = 0
        for edge in edges:
            if not edge.stale:
                edge.stale       = True
                edge.stale_since = now
                edge.stale_reason = stale_reason
                edge_count += 1
        db.flush()

        # ── 3. Mark WorkAnnotations on this node as stale ────────────────────
        annotations = db.query(WorkAnnotation).filter(
            WorkAnnotation.project_id  == project_id,
            WorkAnnotation.object_type.in_(["project_node", "node"]),
            WorkAnnotation.object_id   == str(node_id),
        ).all()

        ann_authoritative, ann_contextual = _mark_annotations_stale_and_notify(
            db=db, project_id=project_id, node_id=node_id,
            node=node, edges=edges, now=now,
        )

        signal = _create_drift_signal(
            db,
            project_id       = project_id,
            node_id          = node_id,
            node_name        = node.name,
            node_level       = node.level,
            summary          = summary,
            edge_count       = edge_count,
            ann_count        = len(annotations),
            changed_by_user_id = changed_by_user_id,
            now              = now,
        )

        # P2 — compute cascade impact (PPSD / HS / Roadmap / RE)
        try:
            _cascade = apply_cascade(
                db,
                node_id    = node_id,
                project_id = project_id,
                node_level = getattr(node, "level", ""),
                node_name  = node.name,
            )
        except Exception as _p2_exc:
            logger.warning("catalogue_drift P2 failed for node %d: %s", node_id, _p2_exc)
            _cascade = {}

        # ── 5. Notify DC Owner + project admins ───────────────────────────────
        _notify(
            db,
            project_id         = project_id,
            node               = node,
            summary            = summary,
            edge_count         = edge_count,
            ann_authoritative  = ann_authoritative,
            signal_id          = signal.id if signal else None,
            cascade_impact     = _cascade,
        )

        db.flush()

        logger.info(
            "catalogue_drift: node %d (%s) — %d edges stale, %d annotations stale "
            "(auth=%d ctx=%d), signal=%s",
            node_id, node.name, edge_count, len(annotations),
            ann_authoritative, ann_contextual,
            signal.id if signal else "none",
        )

        # P3 — auto-create Decision Case with pre-filled causal tree
        try:
            create_drift_decision_case(
                db,
                node_id            = node_id,
                project_id         = project_id,
                node_name          = node.name,
                node_level         = getattr(node, "level", ""),
                signal_id          = signal.id if signal else None,
                cascade_impact     = _cascade,
                created_by_user_id = changed_by_user_id,
            )
        except Exception as _p3_exc:
            logger.warning("catalogue_drift P3 failed for node %d: %s", node_id, _p3_exc)

        # T1 — notify RE stakeholders for all impacted REs
        try:
            from packages.notifications.services.re_stakeholder_service import (
                trigger_t1_catalogue_drift,
            )
            trigger_t1_catalogue_drift(
                db,
                project_id    = project_id,
                node_id       = node_id,
                node_name     = node.name,
                node_level    = getattr(node, "level", ""),
                cascade_impact= _cascade,
            )
        except Exception as _t1_exc:
            logger.warning("re_stakeholder T1 failed for node %d: %s", node_id, _t1_exc)

        return signal.id if signal else None

    except Exception as exc:
        logger.error("catalogue_drift: failed for node %d: %s", node_id, exc)
        return None


# ── Helpers ──────────────────────────────────────────────────────────────────


def _mark_annotations_stale_and_notify(
    db, *, project_id: int, node_id: int, node, edges: list, now,
) -> tuple:
    """
    Phase 3+P5 of detect_and_apply.

    Marks WorkAnnotations on the changed node as stale, adjusts llm_weight
    for contextual annotations, and sends targeted notifications to authors,
    DC owners, and thread participants.

    Returns (ann_authoritative: int, ann_contextual: int).
    """
    from core.models.citizenship.collaboration import WorkAnnotation
    from core.models import ProjectNotification
    from core.models.citizenship import DCAccountability

    annotations = db.query(WorkAnnotation).filter(
        WorkAnnotation.project_id  == project_id,
        WorkAnnotation.object_type.in_(["project_node", "node"]),
        WorkAnnotation.object_id   == str(node_id),
    ).all()

    ann_authoritative = 0
    ann_contextual    = 0
    for ann in annotations:
        ann.stale       = True
        ann.stale_since = now
        if ann.llm_role == "authoritative":
            ann.llm_eligible = False
            ann_authoritative += 1
        elif ann.llm_role == "contextual" and ann.llm_weight:
            ann.llm_weight = round(
                (ann.llm_weight or 1.0) * STALE_CONTEXTUAL_WEIGHT_FACTOR, 4
            )
            ann_contextual += 1
    db.flush()

    try:
        author_ids = {a.author_id for a in annotations if a.author_id}

        dc_ids = {e.target_id for e in edges if e.matrix_type in ("ICT", "IDF")}
        owner_ids: set = set()
        if dc_ids:
            dc_owners = db.query(DCAccountability).filter(
                DCAccountability.project_id  == project_id,
                DCAccountability.dc_anchor_id.in_(dc_ids),
                DCAccountability.party_type  == "user",
                DCAccountability.role.in_(["responsible", "accountable"]),
            ).all()
            owner_ids = {o.user_id for o in dc_owners if o.user_id}

        parent_ids = [a.id for a in annotations]
        participant_ids: set = set()
        if parent_ids:
            replies = db.query(WorkAnnotation.author_id).filter(
                WorkAnnotation.project_id == project_id,
                WorkAnnotation.parent_id.in_(parent_ids),
                WorkAnnotation.author_id  != None,
            ).distinct().all()
            participant_ids = {r.author_id for r in replies}

        for author_id in author_ids:
            count = sum(1 for a in annotations if a.author_id == author_id)
            db.add(ProjectNotification(
                project_id=project_id, recipient_id=author_id,
                type="annotation_stale", object_type="project_node",
                object_id=str(node_id),
                message=(
                    f"⚠ {count} of your annotation(s) on \"{node.name}\" are stale "
                    f"following a catalogue change. Please revalidate, amend, or archive them."
                ),
            ))
        for owner_id in owner_ids - author_ids:
            db.add(ProjectNotification(
                project_id=project_id, recipient_id=owner_id,
                type="annotation_stale", object_type="project_node",
                object_id=str(node_id),
                message=(
                    f"⚠ Annotations on \"{node.name}\" are stale following a catalogue change. "
                    f"Authoritative annotations excluded from AI inference until revalidated."
                ),
            ))
        for pid in participant_ids - author_ids - owner_ids:
            db.add(ProjectNotification(
                project_id=project_id, recipient_id=pid,
                type="annotation_stale", object_type="project_node",
                object_id=str(node_id),
                message=f"⚠ A thread you participated in on \"{node.name}\" is now stale.",
            ))
        if author_ids or owner_ids or participant_ids:
            db.flush()
    except Exception as e:
        logger.warning("catalogue_drift P5 notifications failed: %s", e)

    return ann_authoritative, ann_contextual


def _create_drift_signal(
    db: Session,
    *,
    project_id: int,
    node_id: int,
    node_name: str,
    node_level: str,
    summary: str,
    edge_count: int,
    ann_count: int,
    changed_by_user_id: int,
    now: datetime,
) -> Optional["Signal"]:
    """Create a Signal(class=catalogue_drift) visible in Signal Intel."""
    try:
        from core.models import Signal

        # a signal belongs to a run: these have a technical one per project
        from packages.documents.services.analysis_service import sentinel_run
        run = sentinel_run(db, project_id, "Catalogue changes", "Signals raised by changes in the catalogue")
        if run is None:
            return None
        description = (
            f"Catalogue change detected on {node_level.upper()} \"{node_name}\": {summary}. "
            f"{edge_count} matrix score(s) and {ann_count} annotation(s) marked for review."
        )

        signal = Signal(
            analysis_run_id = run.id,
            project_id      = project_id,
            description     = description,
            signal_class    = "catalogue_drift",
            temporality     = "present",
            **observed_on(),
            direction       = "degradation",
            ai_confidence   = "high",      # rule-based detection, not LLM
            status          = "proposed",
            temporal_status = "active",
            dc_anchor_id    = None,        # not DC-specific — node-level
            created_at      = now,
        )
        with db.begin_nested():          # a refused row must not take the change itself down
            db.add(signal)
        return signal
    except Exception as exc:
        logger.warning("catalogue_drift: signal creation failed: %s", exc)
        return None


def _notify(
    db: Session,
    *,
    project_id: int,
    node,
    summary: str,
    edge_count: int,
    ann_authoritative: int,
    signal_id: Optional[int],
    cascade_impact: Optional[dict] = None,
) -> None:
    """Push project notifications to DC owners and project admins (P1+P4)."""
    try:
        from core.models import ProjectMember, ProjectNotification
        from core.models.citizenship import DCAccountability

        notified_user_ids: set[int] = set()

        message = (
            f"⚠ Catalogue change on {node.level.upper()} \"{node.name}\": "
            f"{summary}. "
            f"{edge_count} matrix score(s) need revalidation"
            + (f", {ann_authoritative} annotation(s) excluded from AI inference"
               if ann_authoritative else "")
            + "."
        )

        # P4: notify DC owners from dc_accountability for affected DCs
        if cascade_impact:
            dc_ids = [f["dc_id"] for f in cascade_impact.get("ppsd_flags", [])]
            if dc_ids:
                dc_owners = db.query(DCAccountability).filter(
                    DCAccountability.project_id  == project_id,
                    DCAccountability.dc_anchor_id.in_(dc_ids),
                    DCAccountability.party_type  == "user",
                    DCAccountability.role.in_(["responsible", "accountable"]),
                ).all()
                for owner in dc_owners:
                    if owner.user_id and owner.user_id not in notified_user_ids:
                        owner_msg = (
                            f"⚠ DC you own is impacted by a catalogue change on "
                            f"\"{node.name}\": {summary}. "
                            f"PPSD assessment and matrix scores may need revalidation."
                        )
                        db.add(ProjectNotification(
                            project_id  = project_id,
                            recipient_id = owner.user_id,
                            type        = "catalogue_drift_owner",
                            message     = owner_msg,
                            object_type = "project_node",
                            object_id   = str(node.id),
                        ))
                        notified_user_ids.add(owner.user_id)

        # Notify project admins + analysts not already notified
        members = db.query(ProjectMember).filter(
            ProjectMember.project_id == project_id,
            ProjectMember.role.in_(["admin", "analyst"]),
        ).all()
        for m in members:
            if m.user_id not in notified_user_ids:
                db.add(ProjectNotification(
                    project_id  = project_id,
                    recipient_id = m.user_id,
                    type        = "catalogue_drift",
                    message     = message,
                    object_type = "project_node",
                    object_id   = str(node.id),
                ))
                notified_user_ids.add(m.user_id)

        db.flush()
    except Exception as exc:
        logger.warning("catalogue_drift: notification failed: %s", exc)


def get_stale_edges_for_project(db: Session, *, project_id: int) -> list:
    """Return all stale edges for a project — used by the admin compliance view."""
    try:
        from core.models import ProjectEdge

        edges = db.query(ProjectEdge).filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.stale      == True,
        ).order_by(ProjectEdge.stale_since.desc()).all()

        result = []
        for e in edges:
            result.append({
                "edge_id":      e.id,
                "source_id":    e.source_id,
                "source_type":  e.source_type,
                "target_id":    e.target_id,
                "target_type":  e.target_type,
                "matrix_type":  e.matrix_type,
                "impact":       e.impact,
                "stale_since":  e.stale_since.isoformat() if e.stale_since else None,
                "stale_reason": e.stale_reason,
            })
        return result
    except Exception:
        return []


def clear_stale(
    db: Session,
    *,
    edge_id: int,
    project_id: int,
    user_id: int,
) -> bool:
    """Mark an edge as no longer stale after analyst revalidation."""
    try:
        from core.models import ProjectEdge
        edge = db.query(ProjectEdge).filter(
            ProjectEdge.id         == edge_id,
            ProjectEdge.project_id == project_id,
        ).first()
        if not edge:
            return False
        edge.stale        = False
        edge.stale_since  = None
        edge.stale_reason = None
        db.flush()
        return True
    except Exception:
        return False


# ── P2: Cascade PPSD / Health Score / Budget-Roadmap / RE inventory ──────────

def compute_cascade_impact(
    db: Session,
    *,
    node_id: int,
    project_id: int,
    node_level: str,
) -> dict:
    """
    Compute the full downstream impact of a catalogue change on:
      - PPSD indicators (DCStateIndicator) for affected DCs
      - Health Score delta
      - Roadmap nodes at risk
      - RE inventory (via dc_re_links and IDF edges)

    Returns a structured impact dict stored in the catalogue_change_summary
    and surfaced in the Decision Case (P3) and Admin dashboard (P7).
    """
    impact: dict = {
        "ppsd_flags":    [],   # DCs whose PPSD indicators are now suspect
        "hs_at_risk":    [],   # DCs whose HS may be overstated
        "roadmap_nodes": [],   # ProjectNodes (RE/initiative) at risk
        "re_inventory":  [],   # RE with narrative impact description
    }

    try:
        from core.models import (
            ProjectEdge, ProjectNode, DOMNode, DOMActivation,
        )
        from core.models.citizenship import DCStateIndicator

        # ── 1. Identify affected DC anchors ───────────────────────────────────
        # Edges stale for this node → collect unique dc_anchor_ids
        stale_edges = db.query(ProjectEdge).filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.stale      == True,
            (ProjectEdge.source_id == str(node_id)) |
            (ProjectEdge.target_id == str(node_id)),
        ).all()

        # DC anchors = DOMNode IDs referenced by BP→DC edges
        dc_anchors: set[str] = set()
        for e in stale_edges:
            if e.matrix_type in ("ICT", "IDF"):
                # In BP→DC: target is the DC (dom_node)
                dc_anchors.add(e.target_id)

        # If node is a CC/BT, also include DCs activated for this project
        if node_level in ("bt", "cc") and not dc_anchors:
            activations = db.query(DOMActivation).filter(
                DOMActivation.project_id == project_id,
                DOMActivation.active     == True,
            ).all()
            dc_anchors = {a.dom_node_id for a in activations}

        # PERF: preload all DOM node labels for the anchor set in one query,
        # eliminating the per-dc_id DOMNode lookups in the loops below (N+1).
        _dom_labels = {}
        if dc_anchors:
            for _n in db.query(DOMNode).filter(DOMNode.id.in_(list(dc_anchors))).all():
                _dom_labels[_n.id] = _n.label_en or _n.id

        # ── 2. PPSD indicators at risk ────────────────────────────────────────
        for dc_id in dc_anchors:
            indicators = db.query(DCStateIndicator).filter(
                DCStateIndicator.project_id  == project_id,
                DCStateIndicator.dc_anchor_id == dc_id,
                DCStateIndicator.dimension    == "ppsd",
            ).all()
            if indicators:
                node_label = _dom_labels.get(dc_id, dc_id)
                ppsd_vals = {i.ppsd_sub: i.current_value for i in indicators}
                impact["ppsd_flags"].append({
                    "dc_id":    dc_id,
                    "dc_label": node_label,
                    "ppsd":     ppsd_vals,
                    "note":     "PPSD assessment may no longer reflect updated catalogue",
                })
                impact["hs_at_risk"].append({
                    "dc_id":    dc_id,
                    "dc_label": node_label,
                })

        # ── 3. Roadmap nodes at risk ──────────────────────────────────────────
        # ProjectNodes with roadmap_status != Done linked to stale edges
        at_risk_node_ids: set[int] = set()
        for e in stale_edges:
            try:
                at_risk_node_ids.add(int(e.source_id))
                at_risk_node_ids.add(int(e.target_id))
            except (ValueError, TypeError):
                pass

        if at_risk_node_ids:
            roadmap_nodes = db.query(ProjectNode).filter(
                ProjectNode.project_id    == project_id,
                ProjectNode.id.in_(at_risk_node_ids),
                ProjectNode.roadmap_status.in_(["Planned", "In Progress", "On Hold"]),
            ).all()
            for rn in roadmap_nodes:
                impact["roadmap_nodes"].append({
                    "node_id":        rn.id,
                    "name":           rn.name,
                    "level":          rn.level,
                    "roadmap_status": rn.roadmap_status,
                    "roadmap_start":  rn.roadmap_start,
                    "roadmap_end":    rn.roadmap_end,
                    "note":           "Roadmap node depends on modified catalogue item",
                })

        # ── 4. RE inventory via dc_re_links ───────────────────────────────────
        from core.models import DCRELink
        for dc_id in dc_anchors:
            re_links = db.query(DCRELink).filter(
                DCRELink.project_id == project_id,
                DCRELink.dc_node_id == dc_id,
            ).all()
            for link in re_links:
                re_node = link.re_node
                if not re_node:
                    continue
                dc_label = _dom_labels.get(dc_id, dc_id)
                # Build narrative
                from packages.matrices.services.dc_re_link_service import describe, effective_fields
                fields = effective_fields(link)
                narrative = (
                    f"RE \"{re_node.name}\" {describe(link)} "
                    f"(DC \"{dc_label}\"). "
                    f"The catalogue change may affect this RE's delivery baseline."
                )
                impact["re_inventory"].append({
                    "re_node_id":      re_node.id,
                    "re_name":         re_node.name,
                    "dc_id":           dc_id,
                    "dc_label":        dc_label,
                    "contribution":    fields["reliance"] or fields["dc_action"] or "linked",
                    "reliance":        fields["reliance"],
                    "dc_action":       fields["dc_action"],
                    "criticality":     fields["criticality"],
                    "roadmap_status":  re_node.roadmap_status,
                    "narrative":       narrative,
                })

    except Exception as exc:
        logger.warning("catalogue_drift P2 cascade failed: %s", exc)

    return impact


def apply_cascade(
    db: Session,
    *,
    node_id: int,
    project_id: int,
    node_level: str,
    node_name: str,
) -> dict:
    """
    Compute and persist P2 cascade. Updates catalogue_change_summary on the node
    with full impact JSON. Returns impact dict for P3 (Decision Case).
    """
    impact = compute_cascade_impact(
        db, node_id=node_id, project_id=project_id, node_level=node_level
    )

    try:
        from core.models import ProjectNode
        node = db.query(ProjectNode).filter(
            ProjectNode.id == node_id
        ).first()
        if node:
            existing = {}
            try:
                existing = safe_json_field(node.catalogue_change_summary, default={})
            except Exception as e:
                        logger.debug("catalogue_drift: signal link failed: %s", e)
            existing["cascade_impact"] = impact
            node.catalogue_change_summary = json.dumps(existing, ensure_ascii=False)
            db.flush()
    except Exception as exc:
        logger.warning("catalogue_drift: cascade persist failed: %s", exc)

    ppsd_count    = len(impact["ppsd_flags"])
    roadmap_count = len(impact["roadmap_nodes"])
    re_count      = len(impact["re_inventory"])

    logger.info(
        "catalogue_drift P2: node %d — %d PPSD flags, %d roadmap at risk, %d RE impacted",
        node_id, ppsd_count, roadmap_count, re_count,
    )
    return impact


# ── P3: Auto-created Decision Case + pre-filled causal tree ──────────────────

def create_drift_decision_case(
    db: Session,
    *,
    node_id: int,
    project_id: int,
    node_name: str,
    node_level: str,
    signal_id: Optional[int],
    cascade_impact: dict,
    created_by_user_id: int,
) -> Optional[int]:
    """
    Auto-create a DecisionCase triggered by catalogue drift, with a
    pre-populated causal tree covering all downstream impacts from P2.

    Returns the DecisionCase.id, or None on failure.
    """
    try:
        from core.models.decisions import DecisionCase, CausalTree, CausalNode

        edge_count    = cascade_impact.get("ppsd_flags", [])
        roadmap_nodes = cascade_impact.get("roadmap_nodes", [])
        re_inventory  = cascade_impact.get("re_inventory", [])

        # ── 1. Decision Case ─────────────────────────────────────────────────
        title = (
            f"Catalogue drift — {node_level.upper()} \"{node_name}\" modified: "
            f"revalidation required"
        )
        impact_scope = (
            f"{len(cascade_impact.get('ppsd_flags', []))} DC(s) with suspect PPSD, "
            f"{len(roadmap_nodes)} roadmap node(s) at risk, "
            f"{len(re_inventory)} RE(s) impacted."
        )

        case = DecisionCase(
            project_id   = project_id,
            signal_id    = signal_id,
            trigger_type = "continuous",
            severity     = "high",         # catalogue changes are inherently high-weight
            title        = title,
            impact_scope = impact_scope,
            status       = "draft",
            created_by   = created_by_user_id,
        )
        db.add(case)
        db.flush()

        # ── 2. Causal Tree ───────────────────────────────────────────────────
        root_cause_summary = (
            f"A modification to {node_level.upper()} \"{node_name}\" in the catalogue "
            f"has rendered downstream matrix scores and annotations potentially obsolete. "
            f"All artefacts built on this node's previous definition must be revalidated."
        )
        cascade_summary = (
            f"Cascade: {len(cascade_impact.get('ppsd_flags', []))} DC PPSD assessment(s) "
            f"at risk, {len(roadmap_nodes)} roadmap node(s) affected, "
            f"{len(re_inventory)} RE relationship(s) requiring narrative update."
        )

        tree = CausalTree(
            case_id            = case.id,
            version            = 1,
            is_current         = True,
            auto_generated     = True,
            root_cause_summary = root_cause_summary,
            cascade_summary    = cascade_summary,
            created_by         = created_by_user_id,
        )
        db.add(tree)
        db.flush()

        # ── 3. Causal Nodes ──────────────────────────────────────────────────
        nodes_to_add = []

        # Root cause node
        nodes_to_add.append(CausalNode(
            tree_id      = tree.id,
            node_type    = "event",
            label        = f"Catalogue change: {node_level.upper()} \"{node_name}\"",
            description  = root_cause_summary,
            is_root_cause = True,
            severity_estimate = "high",
        ))

        # Signal node
        if signal_id:
            nodes_to_add.append(CausalNode(
                tree_id          = tree.id,
                node_type        = "signal",
                label            = "Catalogue drift signal detected",
                description      = "Auto-generated signal of class catalogue_drift",
                ref_signal_id    = signal_id,
                is_root_cause    = False,
                severity_estimate = "high",
            ))

        # DC / PPSD impact nodes
        for ppsd in cascade_impact.get("ppsd_flags", [])[:5]:  # cap at 5
            nodes_to_add.append(CausalNode(
                tree_id          = tree.id,
                node_type        = "capability_impact",
                label            = f"DC at risk: {ppsd['dc_label']}",
                description      = ppsd["note"],
                ref_dc_anchor_id = ppsd["dc_id"],
                is_root_cause    = False,
                severity_estimate = "medium",
            ))

        # Roadmap impact nodes
        for rm in roadmap_nodes[:3]:  # cap at 3
            nodes_to_add.append(CausalNode(
                tree_id      = tree.id,
                node_type    = "resource_change",
                label        = f"Roadmap at risk: \"{rm['name']}\" ({rm['roadmap_status']})",
                description  = rm["note"],
                is_root_cause = False,
                severity_estimate = "medium",
            ))

        # RE impact nodes
        for re in re_inventory[:3]:  # cap at 3
            nodes_to_add.append(CausalNode(
                tree_id      = tree.id,
                node_type    = "capability_impact",
                label        = f"RE impacted: \"{re['re_name']}\" ({re['contribution']})",
                description  = re["narrative"],
                is_root_cause = False,
                severity_estimate = "high" if re["criticality"] == "critical_path" else "medium",
            ))

        for n in nodes_to_add:
            db.add(n)
        db.flush()

        logger.info(
            "catalogue_drift P3: Decision Case %d created for node %d, "
            "causal tree %d with %d nodes",
            case.id, node_id, tree.id, len(nodes_to_add),
        )
        return case.id

    except Exception as exc:
        logger.error("catalogue_drift P3 failed for node %d: %s", node_id, exc)
        return None


# ── P6: Analyst dashboard — personalised queue ───────────────────────────────

def get_analyst_drift_queue(
    db: Session,
    *,
    project_id: int,
    user_id: int,
) -> dict:
    """
    Return the analyst's personal drift revalidation queue:
      - stale annotations authored by this user
      - stale edges where this user is DC responsible
      - RE requiring documentation update

    Used by the analyst workspace dashboard.
    """
    queue: dict = {
        "annotations": [],
        "edges":       [],
        "re_items":    [],
        "total":       0,
    }

    try:
        from core.models import ProjectEdge
        from core.models.citizenship.collaboration import WorkAnnotation
        from core.models.citizenship import DCAccountability

        # Stale annotations authored by this user
        stale_anns = db.query(WorkAnnotation).filter(
            WorkAnnotation.project_id == project_id,
            WorkAnnotation.author_id  == user_id,
            WorkAnnotation.stale      == True,
        ).order_by(WorkAnnotation.stale_since.desc()).limit(20).all()

        for a in stale_anns:
            queue["annotations"].append({
                "annotation_id": a.id,
                "object_type":   a.object_type,
                "object_id":     a.object_id,
                "body_preview":  (a.body or "")[:120],
                "llm_role":      a.llm_role,
                "stale_since":   a.stale_since.isoformat() if a.stale_since else None,
                "action":        "revalidate" if a.llm_role == "authoritative" else "review",
            })

        # Stale edges for DCs this user is responsible for
        dc_ids = [
            r.dc_anchor_id
            for r in db.query(DCAccountability.dc_anchor_id).filter(
                DCAccountability.project_id == project_id,
                DCAccountability.party_type == "user",
                DCAccountability.user_id    == user_id,
            ).all()
        ]
        if dc_ids:
            stale_edges = db.query(ProjectEdge).filter(
                ProjectEdge.project_id == project_id,
                ProjectEdge.stale      == True,
                (ProjectEdge.source_id.in_(dc_ids)) |
                (ProjectEdge.target_id.in_(dc_ids)),
            ).order_by(ProjectEdge.stale_since.desc()).limit(20).all()

            for e in stale_edges:
                queue["edges"].append({
                    "edge_id":      e.id,
                    "source_id":    e.source_id,
                    "target_id":    e.target_id,
                    "matrix_type":  e.matrix_type,
                    "impact":       e.impact,
                    "stale_reason": e.stale_reason,
                    "stale_since":  e.stale_since.isoformat() if e.stale_since else None,
                })

        queue["total"] = (
            len(queue["annotations"]) + len(queue["edges"]) + len(queue["re_items"])
        )

    except Exception as exc:
        logger.warning("catalogue_drift P6 queue failed: %s", exc)

    return queue
