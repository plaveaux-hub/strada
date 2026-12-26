"""
re_stakeholder_service.py — Stakeholders RE P2 + P3

P2 — _resolve_re_audience(): builds a deduplicated audience dict
     {user_id: {role, message_variant}} from all RE stakeholder sources.

P3 — Four event triggers:
     T1: catalogue_drift  → called from catalogue_drift_service.detect_and_apply
     T2: decision_case    → called from decisions/cases.py create_case
     T3: decision_validated → called from decisions/triage.py select_option
     T4: roadmap_change   → called from nodes.py roadmap update route
"""
from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger("strada.re_stakeholder")

# ── Message variants by role ──────────────────────────────────────────────────
_MSG = {
    "project_manager": {
        "catalogue_drift": (
            "⚠ [RE: {re_name}] A catalogue change on {node_level} \"{node_name}\" "
            "may affect your RE's delivery baseline. Review your plan."
        ),
        "decision_case": (
            "⚖ [RE: {re_name}] A decision is being prepared that may impact your RE. "
            "Your input is requested before the option is validated."
        ),
        "decision_validated": (
            "✅ [RE: {re_name}] Decision \"{case_title}\" has been validated. "
            "Action: {dc_action}. Review your project plan accordingly."
        ),
        "roadmap_change": (
            "📅 [RE: {re_name}] Roadmap status changed: {old_status} → {new_status}."
        ),
        "dependency_risk": (
            "⛓ [RE: {re_name}] \"{provider}\" is expected to deliver on {provider_delivery}, "
            "after your planned start ({dependent_start}, {late_by_days} days later). Review your plan."
        ),
    },
    "architect": {
        "catalogue_drift": (
            "⚠ [RE: {re_name}] The DC architecture underlying your RE has changed "
            "({node_level} \"{node_name}\"). Verify technical dependencies."
        ),
        "decision_case": (
            "⚖ [RE: {re_name}] A decision affecting your RE's DC dependencies is in progress. "
            "Technical review requested."
        ),
        "decision_validated": (
            "✅ [RE: {re_name}] Decision validated — DC action: {dc_action}. "
            "Architecture impact assessment may be required."
        ),
        "roadmap_change": (
            "📅 [RE: {re_name}] Roadmap status: {old_status} → {new_status}."
        ),
        "dependency_risk": (
            "⛓ [RE: {re_name}] A prerequisite capability from \"{provider}\" arrives on {provider_delivery}, "
            "{late_by_days} days after the planned start. Technical dependency at risk."
        ),
    },
    "business_owner": {
        "catalogue_drift": (
            "⚠ [RE: {re_name}] A catalogue change may affect the business objective "
            "of your RE (\"{node_level}: {node_name}\")."
        ),
        "decision_case": (
            "⚖ [RE: {re_name}] A Data Office decision is being prepared that may "
            "affect your RE. You are listed as a consulted stakeholder."
        ),
        "decision_validated": (
            "✅ [RE: {re_name}] Decision \"{case_title}\" validated by the Data Office. "
            "Business objective review recommended."
        ),
        "roadmap_change": (
            "📅 [RE: {re_name}] Roadmap status changed to {new_status}."
        ),
        "dependency_risk": (
            "⛓ [RE: {re_name}] Start at risk: \"{provider}\" delivers {late_by_days} days after the planned start."
        ),
    },
    "sponsor": {
        "catalogue_drift": (
            "⚠ [RE: {re_name}] A Data Office catalogue change may impact "
            "an RE under your sponsorship."
        ),
        "decision_case": (
            "⚖ [RE: {re_name}] A decision involving your sponsored RE is in progress."
        ),
        "decision_validated": (
            "✅ [RE: {re_name}] Decision \"{case_title}\" validated. "
            "RE \"{re_name}\" may require attention."
        ),
        "roadmap_change": (
            "📅 [RE: {re_name}] Roadmap update on a RE under your sponsorship."
        ),
        "dependency_risk": (
            "⛓ [RE: {re_name}] A sponsored RE is at risk by dependency on \"{provider}\" "
            "(delivery {provider_delivery})."
        ),
    },
}


# ── P2: Audience resolver ────────────────────────────────────────────────────

def _resolve_re_audience(
    db,
    *,
    project_id: int,
    re_node_ids: list[int],
    event_type: str,
    context: dict,
) -> dict[int, dict]:
    """
    Build deduplicated audience for RE-level events.

    Returns: {user_id: {"role": str, "message": str, "re_names": [str]}}

    Sources (in priority order):
      1. re_project_manager_id, re_architect_id, re_business_owner_id, re_sponsor_id
      2. re_external_pm_email, re_external_arch_email (stored for Option D email)
      3. realization_actors (accounts, or stakeholders written to by e-mail)
    """
    from core.models import ProjectNode

    audience: dict[int, dict] = {}
    external_emails: list[dict] = []

    role_fields = [
        ("re_project_manager_id", "project_manager"),
        ("re_architect_id",        "architect"),
        ("re_business_owner_id",   "business_owner"),
        ("re_sponsor_id",          "sponsor"),
    ]

    for re_node_id in re_node_ids:
        re_node = db.query(ProjectNode).filter(
            ProjectNode.id == re_node_id,
            ProjectNode.project_id == project_id,
        ).first()
        if not re_node:
            continue

        ctx = {**context, "re_name": re_node.name}

        # 1. Internal STRADA users from RE actor fields (legacy columns) and from the actors table
        def _add_user(user_id: int, role: str) -> None:
            msg_tpl = _MSG.get(role, {}).get(event_type, "")
            msg = msg_tpl.format(**ctx) if msg_tpl else ""
            if user_id in audience:
                # Keep highest-priority role (project_manager > architect > ...)
                existing_prio = list(_MSG.keys()).index(audience[user_id]["role"])
                if list(_MSG.keys()).index(role) < existing_prio:
                    audience[user_id]["role"]    = role
                    audience[user_id]["message"] = msg
                if re_node.name not in audience[user_id]["re_names"]:
                    audience[user_id]["re_names"].append(re_node.name)
            else:
                audience[user_id] = {"role": role, "message": msg, "re_names": [re_node.name]}

        for field, role in role_fields:
            user_id = getattr(re_node, field, None)
            if user_id:
                _add_user(user_id, role)

        from core.models import RealizationActor, User as _User
        for actor in db.query(RealizationActor).filter(RealizationActor.re_node_id == re_node_id).all():
            if actor.role not in _MSG:
                continue
            uid = actor.user_id
            if uid is None and actor.stakeholder is not None and actor.stakeholder.email:
                # A stakeholder who also has a STRADA account in this project is notified in the app
                acct = db.query(_User).filter(_User.email.ilike(actor.stakeholder.email)).first()
                uid = acct.id if acct is not None else None
                if uid is None:
                    msg_tpl = _MSG.get(actor.role, {}).get(event_type, "")
                    entry = {"email": actor.stakeholder.email, "role": actor.role, "re_name": re_node.name,
                             "message": msg_tpl.format(**ctx) if msg_tpl else ""}
                    if entry not in external_emails:
                        external_emails.append(entry)
                    continue
            if uid is not None:
                _add_user(uid, actor.role)

        # 2. External emails (for Option D digest/webhook)
        for email_field, role in [("re_external_pm_email",  "project_manager"),
                                   ("re_external_arch_email", "architect")]:
            email = getattr(re_node, email_field, None)
            if email:
                msg_tpl = _MSG.get(role, {}).get(event_type, "")
                entry = {
                    "email":   email,
                    "role":    role,
                    "re_name": re_node.name,
                    "message": msg_tpl.format(**ctx) if msg_tpl else "",
                }
                if entry not in external_emails:
                    external_emails.append(entry)

    return audience, external_emails


def _send_notifications(
    db,
    *,
    project_id: int,
    audience: dict,
    external_emails: list,
    event_type: str,
    entity_type: str = "project_node",
    entity_id: str   = "",
) -> None:
    """Push ProjectNotification for each internal user; e-mail the actors who have no STRADA account."""
    try:
        from core.models.citizenship.collaboration import ProjectNotification

        for user_id, info in audience.items():
            db.add(ProjectNotification(
                project_id  = project_id,
                recipient_id = user_id,
                type        = f"re_stakeholder_{event_type}",
                message     = info["message"],
                object_type = entity_type,
                object_id   = entity_id,
                read_at     = None,
            ))

        if external_emails:
            send_external_emails(db, project_id=project_id, external_emails=external_emails,
                                 event_type=event_type)

        db.flush()
    except Exception as e:
        logger.exception("re_stakeholder: notification push failed: %s", e)


# ── External actors: e-mail ──────────────────────────────────────────────────
# A project manager, architect, business owner or sponsor of a Realization does not need a
# STRADA account. Those people cannot see in-app notifications, so they are written to.

_EVENT_SUBJECT = {
    "catalogue_drift":    "a catalogue change may affect your realization",
    "decision_case":      "a decision is being prepared on your realization",
    "decision_validated": "a decision has been validated on your realization",
    "roadmap_change":     "the roadmap of your realization has changed",
}
_ROLE_LABEL = {"project_manager": "project manager", "architect": "architect",
               "business_owner": "business owner", "sponsor": "sponsor"}


def _valid_email(address: str) -> bool:
    import re
    return bool(re.fullmatch(r"[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+", address or ""))


def _build_external_mails(project_name: str, external_emails: list, event_type: str) -> list[dict]:
    """One message per recipient (address compared case-insensitively), grouping their realizations."""
    import html as _html

    grouped: dict[str, dict] = {}
    for entry in external_emails:
        address = (entry.get("email") or "").strip()
        if not _valid_email(address) or not entry.get("message"):
            continue
        g = grouped.setdefault(address.lower(), {"to": address, "lines": [], "roles": [], "res": []})
        if entry["message"] not in g["lines"]:
            g["lines"].append(entry["message"])
        role = _ROLE_LABEL.get(entry.get("role"), entry.get("role") or "")
        if role and role not in g["roles"]:
            g["roles"].append(role)
        if entry.get("re_name") and entry["re_name"] not in g["res"]:
            g["res"].append(entry["re_name"])

    mails = []
    for g in grouped.values():
        subject = f"STRADA — {project_name}: {_EVENT_SUBJECT.get(event_type, 'update on your realization')}"
        why = (f"You receive this message because you are recorded as {' and '.join(g['roles'])} of "
               f"{', '.join(g['res'])} in the data office portfolio \"{project_name}\". "
               "You do not need a STRADA account; contact the data office to reply or to be removed.")
        plain = "\n\n".join(g["lines"]) + "\n\n--\n" + why
        body = "".join(f"<p>{_html.escape(line)}</p>" for line in g["lines"])
        html_ = (f"<html><body style=\"font-family:Arial,sans-serif;font-size:14px;color:#1a1c2e\">{body}"
                 f"<hr><p style=\"font-size:12px;color:#666\">{_html.escape(why)}</p></body></html>")
        mails.append({"to": g["to"], "subject": subject, "plain": plain, "html": html_})
    return mails


def _deliver(cfg: dict, mails: list[dict]) -> dict:
    from packages.notifications.services.email_digest_service import _send_smtp
    stats = {"sent": 0, "failed": 0}
    for m in mails:
        ok = _send_smtp(cfg, m["to"], m["subject"], m["html"], m["plain"])
        stats["sent" if ok else "failed"] += 1
    logger.info("re_stakeholder: external e-mails sent=%d failed=%d", stats["sent"], stats["failed"])
    return stats


def send_external_emails(db, *, project_id: int, external_emails: list, event_type: str,
                         background: bool = True) -> dict:
    """
    E-mail the Realization actors who have no STRADA account.

    Nothing is sent when SMTP is not configured or when the administrator has switched
    ``re_external_emails`` off; the reason is logged and returned. Messages are built here,
    with the request's session, and delivered from a daemon thread so that a slow mail
    server never delays the screen that triggered the event.
    """
    from core.models import Project, get_setting
    from packages.notifications.services.email_digest_service import _get_smtp_config

    if get_setting(db, "re_external_emails", "true").lower() != "true":
        logger.info("re_stakeholder: %d external e-mail(s) not sent — switched off in settings",
                    len(external_emails))
        return {"queued": 0, "skipped": "disabled"}
    cfg = _get_smtp_config(db)
    if not cfg:
        logger.info("re_stakeholder: %d external e-mail(s) not sent — SMTP is not configured",
                    len(external_emails))
        return {"queued": 0, "skipped": "smtp_not_configured"}

    project = db.query(Project).filter(Project.id == project_id).first()
    mails = _build_external_mails(project.name if project else f"project {project_id}",
                                  external_emails, event_type)
    if not mails:
        return {"queued": 0, "skipped": "no_valid_recipient"}
    if background:
        import threading
        threading.Thread(target=_deliver, args=(cfg, mails), daemon=True,
                         name="re-external-mail").start()
    else:
        _deliver(cfg, mails)
    return {"queued": len(mails)}


# ── P3: Triggers ─────────────────────────────────────────────────────────────

def trigger_t1_catalogue_drift(
    db,
    *,
    project_id: int,
    node_id: int,
    node_name: str,
    node_level: str,
    cascade_impact: dict,
) -> None:
    """T1 — Catalogue drift: notify RE stakeholders for all impacted REs."""
    try:
        re_items     = cascade_impact.get("re_inventory", [])
        re_node_ids  = [r["re_node_id"] for r in re_items if "re_node_id" in r]
        if not re_node_ids:
            return

        context = {
            "node_name":  node_name,
            "node_level": node_level.upper(),
        }
        audience, ext = _resolve_re_audience(
            db, project_id=project_id, re_node_ids=re_node_ids,
            event_type="catalogue_drift", context=context,
        )
        _send_notifications(
            db, project_id=project_id, audience=audience,
            external_emails=ext, event_type="catalogue_drift",
            entity_type="project_node", entity_id=str(node_id),
        )
        logger.info(
            "re_stakeholder T1: node %d → %d RE(s), %d user(s) notified",
            node_id, len(re_node_ids), len(audience),
        )
    except Exception as e:
        logger.warning("re_stakeholder T1 failed: %s", e)


def trigger_t2_decision_case(
    db,
    *,
    project_id: int,
    case_id: int,
    case_title: str,
    re_node_ids: list[int],
) -> None:
    """T2 — Decision Case opened: notify RE stakeholders (Consulted)."""
    try:
        if not re_node_ids:
            return
        context = {"case_title": case_title, "case_id": case_id}
        audience, ext = _resolve_re_audience(
            db, project_id=project_id, re_node_ids=re_node_ids,
            event_type="decision_case", context=context,
        )
        _send_notifications(
            db, project_id=project_id, audience=audience,
            external_emails=ext, event_type="decision_case",
            entity_type="decision_case", entity_id=str(case_id),
        )
        logger.info(
            "re_stakeholder T2: case %d → %d user(s) notified",
            case_id, len(audience),
        )
    except Exception as e:
        logger.warning("re_stakeholder T2 failed: %s", e)


def trigger_t3_decision_validated(
    db,
    *,
    project_id: int,
    case_id: int,
    case_title: str,
    dc_action: str,
    re_node_ids: list[int],
) -> None:
    """T3 — Decision validated: notify RE stakeholders (Informed)."""
    try:
        if not re_node_ids:
            return
        context = {
            "case_title": case_title,
            "case_id":    case_id,
            "dc_action":  dc_action or "none",
        }
        audience, ext = _resolve_re_audience(
            db, project_id=project_id, re_node_ids=re_node_ids,
            event_type="decision_validated", context=context,
        )
        _send_notifications(
            db, project_id=project_id, audience=audience,
            external_emails=ext, event_type="decision_validated",
            entity_type="decision_case", entity_id=str(case_id),
        )
        logger.info(
            "re_stakeholder T3: case %d validated → %d user(s) notified",
            case_id, len(audience),
        )
    except Exception as e:
        logger.warning("re_stakeholder T3 failed: %s", e)


def trigger_t4_roadmap_change(
    db,
    *,
    project_id: int,
    re_node_id: int,
    old_status: Optional[str],
    new_status: Optional[str],
) -> None:
    """T4 — Roadmap status change on a RE node: notify stakeholders."""
    try:
        context = {
            "old_status": old_status or "—",
            "new_status": new_status or "—",
        }
        audience, ext = _resolve_re_audience(
            db, project_id=project_id, re_node_ids=[re_node_id],
            event_type="roadmap_change", context=context,
        )
        _send_notifications(
            db, project_id=project_id, audience=audience,
            external_emails=ext, event_type="roadmap_change",
            entity_type="project_node", entity_id=str(re_node_id),
        )
        logger.info(
            "re_stakeholder T4: RE %d roadmap %s→%s → %d user(s) notified",
            re_node_id, old_status, new_status, len(audience),
        )
    except Exception as e:
        logger.warning("re_stakeholder T4 failed: %s", e)


CLOSED_RE = ("cancelled", "effect_verified")


def case_dc_anchors(db, *, case_id: int, project_id: int) -> set:
    """The capabilities a Decision Case is about: the anchor of its signal and of its tension, and the
    capabilities its current causal tree points at (ref_dc_anchor_id, ref_signal)."""
    from core.models import DecisionCase, Signal, SignalTension
    from core.models.decisions import CausalNode, CausalTree
    case = db.get(DecisionCase, case_id)
    if case is None or case.project_id != project_id:
        return set()
    anchors = set()
    if case.signal_id:
        sig = db.get(Signal, case.signal_id)
        if sig is not None and sig.dc_anchor_id:
            anchors.add(sig.dc_anchor_id)
    if case.tension_id:
        t = db.get(SignalTension, case.tension_id)
        if t is not None and t.dc_anchor_id:
            anchors.add(t.dc_anchor_id)
    tree_ids = [t.id for t in db.query(CausalTree.id).filter(CausalTree.case_id == case_id,
                                                              CausalTree.is_current == True)]  # noqa: E712
    if tree_ids:
        for n in db.query(CausalNode).filter(CausalNode.tree_id.in_(tree_ids)):
            if n.ref_dc_anchor_id:
                anchors.add(n.ref_dc_anchor_id)
            if n.ref_signal_id:
                sig = db.get(Signal, n.ref_signal_id)
                if sig is not None and sig.dc_anchor_id:
                    anchors.add(sig.dc_anchor_id)
    return anchors


def _get_re_nodes_for_case(db, *, case_id: int, project_id: int) -> list[int]:
    """The realizations a Decision Case concerns (used by T2 and T3), decided 29 Nov 2026:
    every realization of the project that acts on, or relies on, a capability the case is about
    (``case_dc_anchors``) — through a DC↔RE link, a declared RE effect, or a DC → RE (IDF) matrix cell.
    Cancelled realizations and those whose effect is verified are left out."""
    try:
        from sqlalchemy import String, cast
        from core.models import DCRELink, ProjectEdge, ProjectNode, REEffect, REPlan
        anchors = case_dc_anchors(db, case_id=case_id, project_id=project_id)
        if not anchors:
            return []
        ids = {r.re_node_id for r in db.query(DCRELink.re_node_id).filter(
            DCRELink.project_id == project_id, DCRELink.dc_node_id.in_(anchors))}
        ids |= {r.re_node_id for r in db.query(REEffect.re_node_id).filter(
            REEffect.project_id == project_id, REEffect.dom_node_id.in_(anchors), REEffect.superseded_at.is_(None))}
        ids |= {n.id for n in db.query(ProjectNode.id).join(
            ProjectEdge, ProjectEdge.target_id == cast(ProjectNode.id, String)).filter(
            ProjectEdge.project_id == project_id, ProjectEdge.matrix_type == "IDF",
            ProjectEdge.source_type == "dom_node", ProjectEdge.source_id.in_(anchors),
            ProjectEdge.target_type == "project_node", ProjectNode.project_id == project_id,
            ProjectNode.level == "realization")}
        if not ids:
            return []
        closed = {p.re_node_id for p in db.query(REPlan.re_node_id).filter(
            REPlan.project_id == project_id, REPlan.re_node_id.in_(ids), REPlan.lifecycle.in_(CLOSED_RE))}
        live = {n.id for n in db.query(ProjectNode.id).filter(
            ProjectNode.id.in_(ids), ProjectNode.project_id == project_id, ProjectNode.level == "realization")}
        return sorted(live - closed)
    except Exception as e:
        logger.warning("_get_re_nodes_for_case failed: %s", e)
        return []
