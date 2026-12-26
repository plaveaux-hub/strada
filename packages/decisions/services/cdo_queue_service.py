"""
cdo_queue_service — what waits for the CDO (RC-R5 and RC-R8 of REVIEW-reader-cdo-journey-2026-12-19).

* ``to_sign``: complete cases at level 2, and level-3 cases whose ExCom approval is recorded;
* ``preparing``: cases that will come to the CDO, still with the analyst (not counted: nothing to do yet);
* ``to_record``: complete level-3 cases waiting for the Executive Committee's decision to be recorded;
* ``proposals``: proposals to the DOM model submitted for validation (V75-8);
* ``policy_missing``: no AI Policy Profile is in force;
* ``to_publish``: cadenced reviews still in draft with their snapshot taken;
* ``first_review``: no cadenced review yet, but a closed period or a validated case to report on — with the label and
  period to start it from. Nothing is created without a click.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session


def queue(db: Session, project_id: int) -> dict:
    from core.models.decisions import CadencedReview, DecisionCase
    from packages.continuity.services.continuity_service import has_excom_approval
    from packages.decisions.services.ai_policy_service import get_active_profile
    from packages.readiness.services.proposal_exchange_service import waiting_for_cdo
    from packages.decisions.services.selection_service import selected_option
    from packages.decisions.services.case_journey_service import next_step
    to_sign, to_record, preparing = [], [], []
    for c in (db.query(DecisionCase).filter(DecisionCase.project_id == project_id,
                                            DecisionCase.status == "options_ready")
              .order_by(DecisionCase.updated_at).all()):
        level = c.impact_triage.authority_level if c.impact_triage else None
        option = selected_option(db, c.id)
        row = {"id": c.id, "title": c.title, "level": level,
               "reversibility": option.reversibility_score if option else None,
               "since": c.updated_at.strftime("%Y-%m-%d") if c.updated_at else ""}
        step = next_step(db, c)
        row["ready"] = step["phase"] == "sign" or step["code"] == "no_option"
        if level in ("level_2", "level_3") and not row["ready"]:
            preparing.append(row)
        elif level == "level_2":
            to_sign.append(row)
        elif level == "level_3":
            (to_sign if has_excom_approval(db, c.id) else to_record).append(row)
    # DOM-DL principle 5: at equal level, what can be undone is decided first (then the oldest)
    for rows in (to_sign, to_record):
        rows.sort(key=lambda r: (r["level"] or "", -(r["reversibility"] or 0)))
    reviews = db.query(CadencedReview).filter(CadencedReview.project_id == project_id).all()
    out = {"to_sign": to_sign, "to_record": to_record, "preparing": preparing, "policy_missing": get_active_profile(db, project_id) is None,
           "to_publish": [{"id": r.id, "label": r.review_label} for r in reviews
                          if r.status == "draft" and r.portfolio_snapshot],
           "proposals": waiting_for_cdo(db, project_id),
           "first_review": None if reviews else _first_review(db, project_id)}
    out["total"] = (len(to_sign) + len(to_record) + len(out["to_publish"]) + len(out["proposals"]) + int(out["policy_missing"])
                    + int(out["first_review"] is not None))
    return out


def _first_review(db: Session, project_id: int) -> Optional[dict]:
    from core.models import CollectionRun
    from core.models.decisions import DecisionCase
    closed = (db.query(CollectionRun).filter(CollectionRun.project_id == project_id, CollectionRun.status == "closed")
              .order_by(CollectionRun.id.desc()).first())
    if closed is not None:
        return {"label": f"Review — {closed.period_label}", "period_start": closed.period_start,
                "period_end": closed.period_end}
    decided = db.query(DecisionCase.id).filter(
        DecisionCase.project_id == project_id,
        DecisionCase.status.in_(("validated", "executing", "monitoring", "closed"))).first()
    return {"label": "First cadenced review", "period_start": None, "period_end": None} if decided else None
