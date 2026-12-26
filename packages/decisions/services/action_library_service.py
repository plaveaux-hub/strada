"""Library of lever actions of a project (DOM-DL §6): what the option generator assembles.

Every project gets the six levers and a neutral starter library the first time it is needed; the Data Office then
edits, removes, adds or imports. Efforts are orders of magnitude, there to be corrected; costs are left empty.
"""
from __future__ import annotations

import csv
import io
from typing import Optional

from sqlalchemy.orm import Session

from core.models import ActionLever, LeverActionTemplate, get_setting, set_setting
from core.models.decisions import ACTION_LEVERS, AI_ABILITY_LEVELS, LEVER_ACTION_CATEGORIES

R, I = True, False      # reversible, irreversible
# lever: (category, label, effort in person-days, reversible, AI-ability, skills)
STARTER = {
    "People": (
        ("reassign_role", "Name an accountable Data Owner", 3, R, "none", "data ownership"),
        ("reassign_role", "Name a Data Steward for the capability", 5, R, "none", "data stewardship"),
        ("reallocate_resource", "Reallocate a data steward part-time", 5, R, "none", "data stewardship"),
        ("train_upskill", "Coach the operational team on the data rules", 10, R, "augmentation", "data literacy"),
        ("train_upskill", "Train the data stewards on quality control", 15, R, "augmentation", "data quality"),
        ("reallocate_resource", "Set up a backup for a key person", 8, R, "none", "knowledge transfer"),
        ("hire_contract", "Bring in an external expert for a fixed period", 10, R, "none", "expertise sourcing"),
        ("hire_contract", "Recruit a permanent data role", 40, I, "none", "recruitment"),
        ("restructure_team", "Create a cross-functional data squad", 25, R, "none", "team organisation"),
        ("restructure_team", "Reorganise the Data Office around the capability", 60, I, "none", "organisation design"),
    ),
    "Process": (
        ("introduce_control", "Add a manual control at the point of entry", 5, R, "none", "data quality"),
        ("introduce_control", "Set up a weekly review of data issues", 4, R, "augmentation", "data stewardship"),
        ("enforce_standard", "Publish and enforce a data standard", 12, R, "augmentation", "data governance"),
        ("enforce_standard", "Define acceptance criteria for critical data", 8, R, "augmentation", "data quality"),
        ("redesign_workflow", "Define an escalation path for data incidents", 6, R, "none", "data governance"),
        ("redesign_workflow", "Redesign the process that creates the data", 40, I, "none", "process design"),
        ("automate_step", "Automate the control of a repetitive step", 20, R, "acceleration", "automation"),
        ("automate_step", "Automate the classification of incoming records", 25, R, "unblocking", "machine learning"),
        ("introduce_control", "Run a risk assessment of the capability", 10, R, "augmentation", "risk management"),
        ("retire_process", "Retire a redundant validation process", 15, I, "none", "process design"),
    ),
    "System": (
        ("configure_capability", "Configure alerts on the existing platform", 5, R, "none", "platform administration"),
        ("configure_capability", "Activate the data quality rules of the existing tool", 10, R, "acceleration",
         "data quality"),
        ("configure_capability", "Put monitoring on the critical interfaces", 12, R, "acceleration", "integration"),
        ("upgrade_component", "Upgrade the component at fault", 20, R, "none", "platform engineering"),
        ("integrate_platform", "Connect the source to the data platform", 30, R, "acceleration", "integration"),
        ("integrate_platform", "Replace a point-to-point interface by a shared service", 45, I, "acceleration",
         "integration"),
        ("deploy_tool", "Pilot a tool on a limited perimeter", 25, R, "none", "tool evaluation"),
        ("deploy_tool", "Deploy a new platform for the capability", 120, I, "none", "platform engineering"),
        ("upgrade_component", "Strengthen access security on the component", 15, R, "none", "security"),
        ("decommission_system", "Decommission the legacy system", 60, I, "none", "platform engineering"),
    ),
    "Data": (
        ("remediate_quality", "Correct the records in error", 8, R, "acceleration", "data quality"),
        ("remediate_quality", "Profile the data and measure its quality", 6, R, "acceleration", "data profiling"),
        ("remediate_quality", "Clean and deduplicate the full data set", 35, I, "unblocking", "data quality"),
        ("establish_lineage", "Document the lineage of the critical data", 15, R, "acceleration", "metadata"),
        ("establish_lineage", "Complete the catalog for the capability", 12, R, "acceleration", "metadata"),
        ("govern_access", "Review the access rights to the data", 6, R, "augmentation", "security"),
        ("govern_access", "Classify the data by sensitivity", 10, R, "acceleration", "data governance"),
        ("build_pipeline", "Build a controlled pipeline from the source", 30, R, "acceleration", "data engineering"),
        ("build_pipeline", "Set up a reference data set shared by the teams", 45, R, "augmentation", "master data"),
        ("archive_dataset", "Archive the obsolete data sets", 10, I, "augmentation", "data lifecycle"),
    ),
    "Budget": (
        ("reallocate_budget", "Reallocate budget inside the envelope", 3, R, "none", "portfolio management"),
        ("reallocate_budget", "Move budget from a paused initiative", 4, R, "none", "portfolio management"),
        ("reduce_spend", "Reduce the scope to stay inside the envelope", 5, R, "none", "portfolio management"),
        ("reduce_spend", "Renegotiate the supplier contract", 10, R, "none", "sourcing"),
        ("defer_investment", "Defer a non-critical investment", 3, R, "none", "portfolio management"),
        ("defer_investment", "Release the funding by stage", 4, R, "none", "portfolio management"),
        ("request_additional_funding", "Request additional funding for this year", 8, R, "none", "business case"),
        ("request_additional_funding", "Build a multi-year business case", 20, I, "augmentation", "business case"),
        ("insource_outsource", "Outsource part of the operation", 30, I, "none", "sourcing"),
        ("insource_outsource", "Bring an outsourced activity back in house", 45, I, "none", "sourcing"),
    ),
    "Roadmap": (
        ("shift_milestone", "Move the milestone and inform the dependent teams", 2, R, "none", "planning"),
        ("shift_milestone", "Re-sequence the dependent realizations", 6, R, "none", "planning"),
        ("shift_milestone", "Split the delivery into increments", 8, R, "none", "planning"),
        ("accelerate_delivery", "Bring forward a prerequisite capability", 10, R, "none", "planning"),
        ("accelerate_delivery", "Add capacity on the critical path", 15, R, "none", "planning"),
        ("pause_initiative", "Pause an initiative that competes for the same people", 3, R, "none", "planning"),
        ("add_initiative", "Launch a short corrective initiative", 12, R, "none", "project management"),
        ("add_initiative", "Add a structural programme to the roadmap", 40, I, "none", "project management"),
        ("shift_milestone", "Set a review point before the next commitment", 1, R, "none", "planning"),
        ("cancel_initiative", "Cancel an initiative that no longer serves the target", 5, I, "none", "planning"),
    ),
}
FIELDS = ("lever", "category", "label", "description", "effort_days", "cost_estimate", "reversible", "ai_ability",
          "skills", "resource_type", "resource_delta", "requires_approval_level")


def ensure_library(db: Session, project_id: int) -> list:
    """The levers of the project; created with the starter library when the project has none. The caller commits."""
    levers = db.query(ActionLever).filter(ActionLever.project_id == project_id).order_by(ActionLever.sort_order).all()
    known = {lv.lever_name.lower() for lv in levers}
    for i, name in enumerate(ACTION_LEVERS, start=1):
        if name.lower() not in known:
            lever = ActionLever(project_id=project_id, lever_name=name, sort_order=i, is_active=True)
            db.add(lever)
            levers.append(lever)
    db.flush()
    if db.query(LeverActionTemplate.id).filter(LeverActionTemplate.project_id == project_id).first() is None:
        load_starter(db, project_id, levers)
    return levers


def load_starter(db: Session, project_id: int, levers: Optional[list] = None) -> int:
    """Add the starter actions the project does not have yet (same lever and label). The caller commits."""
    levers = levers or db.query(ActionLever).filter(ActionLever.project_id == project_id).all()
    have = {(t.lever_id, t.label) for t in db.query(LeverActionTemplate).filter_by(project_id=project_id)}
    n = 0
    for lever in levers:
        for category, label, effort, reversible, ai, skills in STARTER.get(lever.lever_name.title(), ()):
            if (lever.id, label) in have:
                continue
            db.add(LeverActionTemplate(lever_id=lever.id, project_id=project_id, category=category, label=label,
                                       effort_days=effort, reversible=reversible, ai_ability=ai, skills=skills,
                                       is_active=True))
            n += 1
    db.flush()
    return n


def _number(raw, what: str) -> Optional[float]:
    if raw in (None, ""):
        return None
    try:
        value = float(str(raw).replace(" ", "").replace(",", "."))
    except ValueError:
        raise ValueError(f"{what} must be a number")
    if value < 0:
        raise ValueError(f"{what} cannot be negative")
    return value


def _flag(raw) -> bool:
    return str(raw).strip().lower() in ("1", "true", "yes", "y", "on", "oui", "ja", "x")


def save_action(db: Session, project_id: int, data: dict, user_id: int, template_id=None) -> LeverActionTemplate:
    """Create or change an action. Raises ValueError with a message for the screen. The caller commits."""
    lever_name = str(data.get("lever") or "").strip().lower()
    lever = next((lv for lv in ensure_library(db, project_id) if lv.lever_name.lower() == lever_name), None)
    if lever is None:
        raise ValueError(f"Unknown lever '{data.get('lever')}'")
    label = str(data.get("label") or "").strip()
    if not label:
        raise ValueError("Give the action a name")
    category = str(data.get("category") or "").strip() or LEVER_ACTION_CATEGORIES[ACTION_LEVERS.index(
        lever.lever_name.title()) * 5]
    if category not in LEVER_ACTION_CATEGORIES:
        raise ValueError(f"Unknown category '{category}'")
    ability = str(data.get("ai_ability") or "none").strip().lower()
    if ability not in AI_ABILITY_LEVELS:
        raise ValueError(f"Unknown AI-ability '{ability}'")
    row = None
    if template_id:
        row = db.query(LeverActionTemplate).filter_by(id=int(template_id), project_id=project_id).first()
        if row is None:
            raise ValueError("Unknown action")
    if row is None:
        row = db.query(LeverActionTemplate).filter_by(project_id=project_id, lever_id=lever.id, label=label[:200]).first()
    if row is None:
        row = LeverActionTemplate(project_id=project_id, created_by=user_id)
        db.add(row)
    row.lever_id, row.label, row.category, row.ai_ability = lever.id, label[:200], category, ability
    row.description = str(data.get("description") or "").strip() or None
    row.effort_days = _number(data.get("effort_days"), "Effort")
    row.cost_estimate = _number(data.get("cost_estimate"), "Cost")
    row.reversible = _flag(data.get("reversible", True))
    row.skills = str(data.get("skills") or "").strip() or None
    row.resource_type = str(data.get("resource_type") or "").strip() or None
    row.resource_delta = _number(data.get("resource_delta"), "Quantity")
    level = str(data.get("requires_approval_level") or "").strip()
    row.requires_approval_level = level if level in ("level_1", "level_2", "level_3") else None
    row.is_active = True
    db.flush()
    return row


def set_active(db: Session, project_id: int, template_id: int, active: bool) -> None:
    row = db.query(LeverActionTemplate).filter_by(id=template_id, project_id=project_id).first()
    if row is None:
        raise ValueError("Unknown action")
    row.is_active = active


def library(db: Session, project_id: int) -> list:
    """[{lever, actions}] for the screen, active actions first."""
    return [{"lever": lv.lever_name, "actions": sorted(
        db.query(LeverActionTemplate).filter_by(lever_id=lv.id, project_id=project_id),
        key=lambda t: (not t.is_active, t.effort_days or 0, t.label))} for lv in ensure_library(db, project_id)]


def export_csv(db: Session, project_id: int) -> str:
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(FIELDS)
    for group in library(db, project_id):
        for t in group["actions"]:
            if t.is_active:
                w.writerow([group["lever"], *("" if getattr(t, f) is None else getattr(t, f) for f in FIELDS[1:])])
    return out.getvalue()


def import_csv(db: Session, project_id: int, content: str, user_id: int) -> dict:
    """Add or update actions from a CSV with the columns of the export. {saved, errors}. The caller commits."""
    first = content.lstrip("\ufeff").splitlines()[0] if content.strip() else ""
    rows = csv.DictReader(io.StringIO(content.lstrip("\ufeff")), delimiter=";" if ";" in first else ",")
    saved, errors = 0, []
    for n, row in enumerate(rows, start=2):
        try:
            save_action(db, project_id, {(k or "").strip(): v for k, v in row.items()}, user_id)
            saved += 1
        except ValueError as exc:
            errors.append(f"line {n}: {exc}")
    return {"saved": saved, "errors": errors}


# ── what the project can absorb (DOM-DL §5.3: net capacity, not team size) ──

def means(db: Session, project_id: int) -> dict:
    """{capacity_days, budget} available for decisions; None when nobody said."""
    out = {}
    for key in ("capacity_days", "budget"):
        try:
            out[key] = float(get_setting(db, f"dom_dl.means.{project_id}.{key}", ""))
        except (TypeError, ValueError):
            out[key] = None
    return out


def set_means(db: Session, project_id: int, user_id: int, capacity_days=None, budget=None) -> None:
    for key, raw in (("capacity_days", capacity_days), ("budget", budget)):
        value = _number(raw, "Capacity" if key == "capacity_days" else "Budget")
        set_setting(db, f"dom_dl.means.{project_id}.{key}", "" if value is None else str(value), user_id=user_id)
