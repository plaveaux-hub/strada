"""
collection_run_service — Temporal Evolution Framework (v0.30)

Responsibilities:
    list_runs()           : all CollectionRuns for a project
    get_run()             : single run by id
    create_run()          : create a new period (baseline or incremental)
    close_run()           : snapshot current scores and mark run closed
    get_active_run()      : the current open run for a project
    compute_node_deltas() : compare nodes between two runs
    snapshot_scores()     : freeze current ProjectEdge scores into MatrixScoreSnapshot
    get_score_delta()     : compare score snapshots between two runs for one matrix
"""
from core.timeutil import utcnow

import logging
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    CollectionRun, MatrixScoreSnapshot, ProjectNode, ProjectEdge,
)

logger = logging.getLogger("strada.collection_runs")


# ── CRUD ──────────────────────────────────────────────────────────────────────

def list_runs(db: Session, *, project_id: int) -> list[CollectionRun]:
    """Return all CollectionRun objects for a project, ordered by creation date."""
    return (
        db.query(CollectionRun)
        .filter(CollectionRun.project_id == project_id)
        .order_by(CollectionRun.created_at.desc())
        .all()
    )


def get_run(db: Session, *, project_id: int, run_id: int) -> Optional[CollectionRun]:
    """Return a single CollectionRun by ID, scoped to the given project. Returns None if not found."""
    return db.query(CollectionRun).filter(
        CollectionRun.id == run_id,
        CollectionRun.project_id == project_id,
    ).first()


def get_active_run(db: Session, *, project_id: int) -> Optional[CollectionRun]:
    """Return the most recent non-closed run, or None."""
    return (
        db.query(CollectionRun)
        .filter(
            CollectionRun.project_id == project_id,
            CollectionRun.status != "closed",
        )
        .order_by(CollectionRun.created_at.desc())
        .first()
    )


def get_baseline_run(db: Session, *, project_id: int) -> Optional[CollectionRun]:
    """Return the baseline run (is_baseline=True) for a project."""
    return (
        db.query(CollectionRun)
        .filter(
            CollectionRun.project_id == project_id,
            CollectionRun.is_baseline == True,
        )
        .order_by(CollectionRun.created_at)
        .first()
    )


def create_run(
    db: Session,
    *,
    project_id: int,
    period_label: str,
    run_type: str = "incremental",
    description: Optional[str] = None,
    period_start: Optional[str] = None,
    period_end: Optional[str] = None,
    baseline_run_id: Optional[int] = None,
    created_by: Optional[int] = None,
) -> CollectionRun:
    """
    Create a new CollectionRun for the project.

    If this is the very first run, it is auto-promoted to baseline.
    For incremental runs, baseline_run_id should point to the reference
    CollectionRun (defaults to the project's baseline run if not provided).
    """
    # Auto-promote to baseline only if NO baseline exists yet
    existing_baseline = get_baseline_run(db, project_id=project_id)
    is_baseline = existing_baseline is None  # only first run ever becomes baseline

    # Resolve baseline reference for incremental runs
    if not is_baseline and baseline_run_id is None and existing_baseline:
        baseline_run_id = existing_baseline.id

    # run_type is always 'baseline' for the first run, 'incremental' for all others
    effective_run_type = "baseline" if is_baseline else "incremental"

    run = CollectionRun(
        project_id      = project_id,
        period_label    = period_label.strip(),
        run_type        = effective_run_type,
        is_baseline     = is_baseline,
        description     = description,
        period_start    = period_start,
        period_end      = period_end,
        baseline_run_id = baseline_run_id if not is_baseline else None,
        status          = "active",
        created_by      = created_by,
    )
    db.add(run)
    db.flush()
    logger.info(
        "CollectionRun created: '%s' (type=%s, baseline=%s) project=%d",
        period_label, run.run_type, is_baseline, project_id,
    )
    return run


def close_run(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    snapshot_scores: bool = True,
) -> CollectionRun:
    """
    Close a CollectionRun and optionally snapshot all current edge scores.
    """
    run = get_run(db, project_id=project_id, run_id=run_id)
    if not run:
        raise ValueError(f"CollectionRun #{run_id} not found")
    if run.status == "closed":
        raise ValueError(f"CollectionRun #{run_id} is already closed")

    if snapshot_scores:
        _snapshot_scores(db, run=run)

    run.status    = "closed"
    run.closed_at = utcnow()
    db.flush()
    logger.info("CollectionRun #%d '%s' closed", run_id, run.period_label)
    return run


# ── Score snapshotting ────────────────────────────────────────────────────────

def _snapshot_scores(db: Session, *, run: CollectionRun) -> int:
    """
    Freeze all current ProjectEdge scores into MatrixScoreSnapshot.
    Computes delta_status by comparing with the previous run's snapshots.
    Returns number of snapshot rows created. Never raises — logs errors.
    """
    project_id = run.project_id
    try:
        edges = db.query(ProjectEdge).filter(
            ProjectEdge.project_id == project_id
        ).all()
    except Exception:
        logger.exception("_snapshot_scores: failed to load edges for project %d", project_id)
        return 0

    # Load previous snapshots
    prev_run_id = run.baseline_run_id
    prev_snapshots: dict[str, MatrixScoreSnapshot] = {}
    if prev_run_id:
        try:
            for snap in db.query(MatrixScoreSnapshot).filter(
                MatrixScoreSnapshot.collection_run_id == prev_run_id,
                MatrixScoreSnapshot.project_id == project_id,
            ).all():
                key = f"{snap.source_id}|{snap.target_id}|{snap.matrix_type}"
                prev_snapshots[key] = snap
        except Exception:
            logger.exception("_snapshot_scores: failed to load prev snapshots for run %d", prev_run_id)

    created = 0
    for edge in edges:
        try:
            key = f"{edge.source_id}|{edge.target_id}|{edge.matrix_type}"
            prev = prev_snapshots.get(key)

            if prev is None:
                delta = "new"
            elif (
                edge.impact        != prev.impact or
                edge.current_level != prev.current_level or
                edge.target_level  != prev.target_level or
                edge.fulfillment   != prev.fulfillment
            ):
                delta = "changed"
            else:
                delta = "unchanged"

            snap = MatrixScoreSnapshot(
                project_id           = project_id,
                collection_run_id    = run.id,
                edge_id              = edge.id,
                source_type          = edge.source_type,
                source_id            = edge.source_id,
                target_type          = edge.target_type,
                target_id            = edge.target_id,
                matrix_type          = edge.matrix_type,
                impact               = edge.impact,
                current_level        = edge.current_level,
                target_level         = edge.target_level,
                fulfillment          = edge.fulfillment,
                delta_status         = delta,
                previous_impact      = prev.impact if prev else None,
                previous_current     = prev.current_level if prev else None,
                previous_target      = prev.target_level if prev else None,
                previous_fulfillment = prev.fulfillment if prev else None,
            )
            db.add(snap)
            created += 1
        except Exception:
            logger.exception("_snapshot_scores: error processing edge %d", getattr(edge, 'id', '?'))

    # Mark "removed" edges from previous run
    if prev_run_id:
        current_keys = {
            f"{e.source_id}|{e.target_id}|{e.matrix_type}" for e in edges
        }
        for key, prev in prev_snapshots.items():
            if key not in current_keys:
                try:
                    removed = MatrixScoreSnapshot(
                        project_id           = project_id,
                        collection_run_id    = run.id,
                        source_type          = prev.source_type,
                        source_id            = prev.source_id,
                        target_type          = prev.target_type,
                        target_id            = prev.target_id,
                        matrix_type          = prev.matrix_type,
                        delta_status         = "removed",
                        previous_impact      = prev.impact,
                        previous_current     = prev.current_level,
                        previous_target      = prev.target_level,
                        previous_fulfillment = prev.fulfillment,
                    )
                    db.add(removed)
                    created += 1
                except Exception:
                    logger.exception("_snapshot_scores: error marking removed edge %s", key)

    try:
        db.flush()
    except Exception:
        logger.exception("_snapshot_scores: flush failed for run %d", run.id)
        return 0

    logger.info("Snapshotted %d edge scores for run #%d", created, run.id)
    return created


# ── Node deltas ───────────────────────────────────────────────────────────────

def compute_node_deltas(
    db: Session,
    *,
    project_id: int,
    run_a_id: int,   # reference (baseline)
    run_b_id: int,   # current
    level: Optional[str] = None,
) -> dict:
    """
    Compare ProjectNodes between two CollectionRuns.

    Returns:
    {
        "new":       [node_dict, ...],   # in B, not in A
        "removed":   [node_dict, ...],   # in A, not in B
        "unchanged": [node_dict, ...],   # same name in both
        "counts": {"new": N, "removed": N, "unchanged": N}
    }
    """
    q_a = db.query(ProjectNode).filter(
        ProjectNode.project_id == project_id,
        ProjectNode.collection_run_id == run_a_id,
    )
    q_b = db.query(ProjectNode).filter(
        ProjectNode.project_id == project_id,
        ProjectNode.collection_run_id == run_b_id,
    )
    if level:
        q_a = q_a.filter(ProjectNode.level == level)
        q_b = q_b.filter(ProjectNode.level == level)

    nodes_a = {n.name.lower().strip(): n for n in q_a.all()}
    nodes_b = {n.name.lower().strip(): n for n in q_b.all()}

    def _nd(n: ProjectNode) -> dict:
        return {
            "id": n.id, "name": n.name, "level": n.level,
            "status": n.status, "temporal_status": n.temporal_status,
            "collection_run_id": n.collection_run_id,
            "period_label": n.period_label,
        }

    new_nodes       = [_nd(nodes_b[k]) for k in nodes_b if k not in nodes_a]
    removed_nodes   = [_nd(nodes_a[k]) for k in nodes_a if k not in nodes_b]
    unchanged_nodes = [_nd(nodes_b[k]) for k in nodes_b if k in nodes_a]

    return {
        "new":       new_nodes,
        "removed":   removed_nodes,
        "unchanged": unchanged_nodes,
        "counts": {
            "new": len(new_nodes),
            "removed": len(removed_nodes),
            "unchanged": len(unchanged_nodes),
        },
    }


# ── Score delta ───────────────────────────────────────────────────────────────

def get_score_delta(
    db: Session,
    *,
    project_id: int,
    run_a_id: int,
    run_b_id: int,
    matrix_type: Optional[str] = None,
) -> list[dict]:
    """
    Return all MatrixScoreSnapshot rows for run_b with delta_status != 'unchanged'.
    Includes previous values from run_a for comparison rendering.
    """
    q = db.query(MatrixScoreSnapshot).filter(
        MatrixScoreSnapshot.project_id == project_id,
        MatrixScoreSnapshot.collection_run_id == run_b_id,
        MatrixScoreSnapshot.delta_status != "unchanged",
    )
    if matrix_type:
        q = q.filter(MatrixScoreSnapshot.matrix_type == matrix_type)

    result = []
    for snap in q.order_by(MatrixScoreSnapshot.matrix_type, MatrixScoreSnapshot.source_id).all():
        result.append({
            "source_id":           snap.source_id,
            "target_id":           snap.target_id,
            "matrix_type":         snap.matrix_type,
            "delta_status":        snap.delta_status,
            "impact":              snap.impact,
            "current_level":       snap.current_level,
            "target_level":        snap.target_level,
            "fulfillment":         snap.fulfillment,
            "previous_impact":     snap.previous_impact,
            "previous_current":    snap.previous_current,
            "previous_target":     snap.previous_target,
            "previous_fulfillment": snap.previous_fulfillment,
        })
    return result


# ── Serialisation ─────────────────────────────────────────────────────────────

def to_dict(run: CollectionRun) -> dict:
    """Serialise a CollectionRun to a JSON-compatible dict."""
    return {
        "id":             run.id,
        "project_id":     run.project_id,
        "period_label":   run.period_label,
        "run_type":       run.run_type,
        "is_baseline":    run.is_baseline,
        "description":    run.description,
        "period_start":   run.period_start,
        "period_end":     run.period_end,
        "baseline_run_id": run.baseline_run_id,
        "status":         run.status,
        "closed_at":      run.closed_at.isoformat() if run.closed_at else None,
        "created_at":     run.created_at.isoformat() if run.created_at else None,
    }


def get_score_deltas(
    db: Session,
    *,
    project_id: int,
    run_a_id: int,
    run_b_id: int,
    matrix_type: str,
) -> list[dict]:
    """
    Return score deltas between two CollectionRuns for a given matrix_type.

    Compares MatrixScoreSnapshot rows from run_a (baseline) and run_b (comparison).
    Delta status:
      changed  — edge exists in both runs but impact differs
      new      — edge exists in run_b only
      removed  — edge exists in run_a only
    """
    from core.models import MatrixScoreSnapshot

    def _load(run_id: int) -> dict[tuple, MatrixScoreSnapshot]:
        rows = db.query(MatrixScoreSnapshot).filter(
            MatrixScoreSnapshot.project_id       == project_id,
            MatrixScoreSnapshot.collection_run_id == run_id,
            MatrixScoreSnapshot.matrix_type       == matrix_type,
        ).all()
        return {(r.source_id, r.target_id): r for r in rows}

    snaps_a = _load(run_a_id)
    snaps_b = _load(run_b_id)
    all_keys = set(snaps_a) | set(snaps_b)

    deltas = []
    for key in all_keys:
        sa = snaps_a.get(key)
        sb = snaps_b.get(key)

        if sa and sb:
            if sa.impact != sb.impact:
                deltas.append({
                    "source_id":        key[0],
                    "target_id":        key[1],
                    "delta_status":     "changed",
                    "impact":           sb.impact,
                    "previous_impact":  sa.impact,
                    "matrix_type":      matrix_type,
                })
        elif sb and not sa:
            deltas.append({
                "source_id":       key[0],
                "target_id":       key[1],
                "delta_status":    "new",
                "impact":          sb.impact,
                "previous_impact": None,
                "matrix_type":     matrix_type,
            })
        elif sa and not sb:
            deltas.append({
                "source_id":       key[0],
                "target_id":       key[1],
                "delta_status":    "removed",
                "impact":          None,
                "previous_impact": sa.impact,
                "matrix_type":     matrix_type,
            })

    return deltas
