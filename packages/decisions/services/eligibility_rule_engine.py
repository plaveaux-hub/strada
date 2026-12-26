"""
packages/decisions/services/eligibility_rule_engine.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

STRADA Automation — Improvement 4
Eligibility Rule Engine — pre-filling of flags from project rules
============================================================================

Problem solved: for each generated option (3-5 options), the analyst enters
manually 4 boolean flags × N options = 12-20 inputs. These flags are
subjective and inconsistent across analysts.

This service reads project rules stored in AppSettings (JSON key
'dom_dl.eligibility_rules.{project_id}') and automatically evaluates the four
eligibility criteria for each DecisionOption.

Rule structure:
  {
    "criterion":          "compliance_ok",       # target criterion
    "condition_type":     "dc_state",            # type de condition
    "condition_field":    "roadmap",             # dimension DCStateIndicator
    "condition_operator": "in",                  # operator
    "condition_values":   ["delayed","on_hold"], # triggering values
    "result_when_match":  false                  # criterion value when rule triggers
  }

Supported condition types:
  dc_state    — lit DCStateIndicator(dimension=condition_field)
  signal_field — lit Signal.<condition_field> du signal source du case
  always      — always triggered (useful to initialise a global rule)

Public API
----------
  evaluate_option(db, option_id, project_id)          → EligibilityEvalResult
  apply_rules_to_option(db, option_id, project_id, user_id) → EligibilityCheck
  get_project_rules(db, project_id)                   → list[dict]
  set_project_rules(db, project_id, rules, user_id)   → list[dict]
"""

from __future__ import annotations
from core.timeutil import utcnow

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy.orm import Session
from core.ai_json import JSON_INVALID, safe_json_field

from core.models import (
    DecisionCase,
    DecisionOption,
    EligibilityCheck,
    DCStateIndicator,
    Signal,
    get_setting,
    set_setting,
)

logger = logging.getLogger("strada.decisions.eligibility_rules")

# ── AppSettings key template ──────────────────────────────────────────────────
_RULES_KEY_TEMPLATE = "dom_dl.eligibility_rules.{project_id}"

# ── Default rules applied when none configured ────────────────────────────────
# These are safe conservative defaults that represent the most common
# governance constraints seen across DOM projects.
_DEFAULT_RULES: list[dict] = [
    {
        "id":                 "default_roadmap_compliance",
        "criterion":          "compliance_ok",
        "condition_type":     "dc_state",
        "condition_field":    "roadmap",
        "condition_operator": "in",
        "condition_values":   ["on_hold"],
        "result_when_match":  False,
        "effect":             "condition",
        "note": "Options targeting a DC on hold may violate programme governance",
    },
]

# ── Supported criteria ────────────────────────────────────────────────────────
_SUPPORTED_CRITERIA = {
    "compliance_ok",
    "risk_tolerance_ok",
    "policy_compatibility_ok",
    "strategic_criticality_ok",
}


# ══════════════════════════════════════════════════════════════════════════════
# Result dataclass
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class EligibilityEvalResult:
    """
    Result of evaluating rules against one option.

    flags: computed boolean per criterion
    evidence: per-criterion list of rule IDs that triggered
    rules_applied: total rules evaluated
    rules_triggered: rules that changed a flag from True to False
    """
    option_id:        int
    flags:            dict[str, bool]    # {criterion: bool}
    evidence:         dict[str, list[str]]   # {criterion: [rule_ids]}
    rules_applied:    int
    rules_triggered:  int
    suggested_result: str                # 'passed' | 'conditioned' | 'eliminated'
    notes:            list[str] = field(default_factory=list)
    conditioned:      set = field(default_factory=set)    # refused by rules whose effect is "condition" only

    def to_dict(self) -> dict[str, Any]:
        return {
            "option_id":        self.option_id,
            "flags":            self.flags,
            "evidence":         self.evidence,
            "rules_applied":    self.rules_applied,
            "rules_triggered":  self.rules_triggered,
            "suggested_result": self.suggested_result,
            "notes":            self.notes,
        }


# ══════════════════════════════════════════════════════════════════════════════
# Rule storage
# ══════════════════════════════════════════════════════════════════════════════

def get_project_rules(db: Session, project_id: int) -> list[dict]:
    """
    Load eligibility rules for a project from AppSettings.
    Returns default rules if none configured.
    """
    key = _RULES_KEY_TEMPLATE.format(project_id=project_id)
    raw = get_setting(db, key, default="")
    if not raw:
        return list(_DEFAULT_RULES)
    rules = safe_json_field(raw, default=JSON_INVALID)
    if isinstance(rules, list):
        return rules
    return list(_DEFAULT_RULES)


def set_project_rules(
    db: Session,
    project_id: int,
    rules: list[dict],
    user_id: int,
) -> list[dict]:
    """
    Persist eligibility rules for a project.

    Validates rule structure before saving.
    Returns the validated rules list.
    Raises ValueError on invalid structure.
    """
    if not isinstance(rules, list):
        raise ValueError("Rules must be a list")

    validated: list[dict] = []
    for i, rule in enumerate(rules):
        criterion = rule.get("criterion")
        if criterion not in _SUPPORTED_CRITERIA:
            raise ValueError(
                f"Rule {i}: invalid criterion '{criterion}'. "
                f"Allowed: {sorted(_SUPPORTED_CRITERIA)}"
            )
        if rule.get("condition_type") not in ("dc_state", "signal_field", "always"):
            raise ValueError(
                f"Rule {i}: invalid condition_type '{rule.get('condition_type')}'"
            )
        if rule.get("condition_operator") not in ("in", "eq", "neq", "not_in"):
            raise ValueError(
                f"Rule {i}: invalid condition_operator '{rule.get('condition_operator')}'"
            )
        if "result_when_match" not in rule:
            raise ValueError(f"Rule {i}: result_when_match is required")

        # Assign ID if missing
        if "id" not in rule:
            rule = {**rule, "id": f"rule_{project_id}_{i}"}
        validated.append(rule)

    key = _RULES_KEY_TEMPLATE.format(project_id=project_id)
    set_setting(db, key, json.dumps(validated, ensure_ascii=False), user_id=user_id)
    logger.info("Eligibility rules updated for project #%d: %d rules", project_id, len(validated))
    return validated


# ══════════════════════════════════════════════════════════════════════════════
# Rule evaluation
# ══════════════════════════════════════════════════════════════════════════════

def _evaluate_dc_state_condition(
    db: Session,
    rule: dict,
    case: DecisionCase,
    project_id: int,
) -> bool:
    """
    Check a 'dc_state' condition against DCStateIndicator.

    Returns True if the condition matches (rule should be applied).
    """
    dimension = rule.get("condition_field", "")
    operator  = rule.get("condition_operator", "in")
    values    = rule.get("condition_values", [])

    # Collect all DC IDs relevant to the case
    dc_ids: list[str] = []
    if case.signal and case.signal.dc_anchor_id:
        dc_ids.append(case.signal.dc_anchor_id)
    if case.tension and case.tension.dc_anchor_id:
        if case.tension.dc_anchor_id not in dc_ids:
            dc_ids.append(case.tension.dc_anchor_id)

    if not dc_ids:
        return False

    indicators = (
        db.query(DCStateIndicator)
        .filter(
            DCStateIndicator.project_id == project_id,
            DCStateIndicator.dc_anchor_id.in_(dc_ids),
            DCStateIndicator.dimension == dimension,
        )
        .all()
    )

    for ind in indicators:
        val = ind.current_value
        if operator in ("in", "eq"):
            if val in values:
                return True
        elif operator in ("not_in", "neq"):
            if val not in values:
                return True

    return False


def _evaluate_signal_field_condition(
    rule: dict,
    case: DecisionCase,
) -> bool:
    """
    Check a 'signal_field' condition against Signal attributes.

    Returns True if the condition matches.
    """
    sig: Optional[Signal] = case.signal
    if not sig:
        return False

    field_name = rule.get("condition_field", "")
    operator   = rule.get("condition_operator", "eq")
    values     = rule.get("condition_values", [])

    val = getattr(sig, field_name, None)
    if val is None:
        return False

    if operator in ("eq", "in"):
        return val in values
    elif operator in ("neq", "not_in"):
        return val not in values

    return False


def _evaluate_rule(
    db: Session,
    rule: dict,
    case: DecisionCase,
    project_id: int,
) -> bool:
    """Returns True if the rule condition matches (→ apply result_when_match)."""
    condition_type = rule.get("condition_type", "")

    if condition_type == "always":
        return True
    elif condition_type == "dc_state":
        return _evaluate_dc_state_condition(db, rule, case, project_id)
    elif condition_type == "signal_field":
        return _evaluate_signal_field_condition(rule, case)

    return False


# ══════════════════════════════════════════════════════════════════════════════
# Public API
# ══════════════════════════════════════════════════════════════════════════════

def evaluate_option(
    db: Session,
    option_id: int,
    project_id: int,
) -> EligibilityEvalResult:
    """
    Evaluate project eligibility rules against a DecisionOption.

    Does NOT write to the database — returns EligibilityEvalResult for
    the analyst to review before calling apply_rules_to_option().

    Raises ValueError if option not found.
    """
    option = db.query(DecisionOption).filter(DecisionOption.id == option_id).first()
    if not option:
        raise ValueError(f"DecisionOption #{option_id} not found")

    case = option.case
    if not case:
        raise ValueError(f"Option #{option_id} has no linked DecisionCase")

    rules = get_project_rules(db, project_id)

    # Start all flags as True (passing)
    flags: dict[str, bool] = {c: True for c in _SUPPORTED_CRITERIA}
    evidence: dict[str, list[str]] = {c: [] for c in _SUPPORTED_CRITERIA}
    rules_triggered = 0
    notes: list[str] = []
    conditioned: set = set()
    hard: set = set()

    for rule in rules:
        criterion = rule.get("criterion")
        if criterion not in _SUPPORTED_CRITERIA:
            continue

        matched = _evaluate_rule(db, rule, case, project_id)
        if matched:
            result_val = bool(rule.get("result_when_match", True))
            # Only apply if it makes the flag more restrictive (False wins)
            if not result_val and flags[criterion]:
                flags[criterion] = False
                rules_triggered += 1
                conditioned.add(criterion)
            if not result_val and rule.get("effect") != "condition":
                conditioned.discard(criterion)
                hard.add(criterion)
            evidence[criterion].append(rule.get("id", "unknown"))
            if rule.get("note"):
                notes.append(f"[{criterion}] {rule['note']}")

    # Derive suggested result
    failed = [c for c, v in flags.items() if not v]
    if not failed:
        suggested_result = "passed"
    else:
        suggested_result = "eliminated"

    return EligibilityEvalResult(
        option_id        = option_id,
        flags            = flags,
        evidence         = evidence,
        rules_applied    = len(rules),
        rules_triggered  = rules_triggered,
        conditioned      = conditioned - hard,
        suggested_result = suggested_result,
        notes            = notes,
    )


def apply_rules_to_option(
    db: Session,
    option_id: int,
    project_id: int,
    user_id: int,
    analyst_overrides: Optional[dict[str, bool]] = None,
) -> EligibilityCheck:
    """
    Evaluate rules and write the EligibilityCheck to the database.

    analyst_overrides: dict {criterion: bool} applied AFTER rule evaluation.
    Example: {"compliance_ok": True}  — analyst overrides an auto-eliminated flag.

    Returns the written EligibilityCheck (caller must commit).
    """
    result = evaluate_option(db, option_id, project_id)

    # Apply analyst overrides
    final_flags = dict(result.flags)
    if analyst_overrides:
        for criterion, val in analyst_overrides.items():
            if criterion in _SUPPORTED_CRITERIA:
                final_flags[criterion] = bool(val)

    # Re-derive result after overrides
    failed_flags = [c for c, v in final_flags.items() if not v]
    if not failed_flags:
        final_result = "passed"
        elimination_reason = None
    else:
        final_result = "eliminated"
        elimination_reason = (
            "Eligibility rules triggered: "
            + "; ".join(
                f"{c} (rule: {', '.join(result.evidence.get(c, ['manual']))})"
                for c in failed_flags
            )
        )

    # Build criteria_detail trace
    criteria_detail = [
        {
            "criterion": c,
            "result":    "passed" if final_flags[c] else "eliminated",
            "note":      f"triggered by rules: {', '.join(result.evidence.get(c, []))}"
                         if result.evidence.get(c) else "",
        }
        for c in _SUPPORTED_CRITERIA
    ]

    # Upsert EligibilityCheck
    option = db.query(DecisionOption).filter(DecisionOption.id == option_id).first()
    check = option.eligibility if option else None
    is_new = check is None

    if is_new:
        check = EligibilityCheck(
            option_id    = option_id,
            tenant_id    = getattr(option, "tenant_id", "default") or "default",
            evaluated_by = user_id,
            evaluated_at = utcnow(),
        )
        db.add(check)

    check.result                  = final_result
    check.compliance_ok           = final_flags["compliance_ok"]
    check.risk_tolerance_ok       = final_flags["risk_tolerance_ok"]
    check.policy_compatibility_ok = final_flags["policy_compatibility_ok"]
    check.strategic_criticality_ok = final_flags["strategic_criticality_ok"]
    check.criteria_detail         = json.dumps(criteria_detail, ensure_ascii=False)
    check.conditions              = None
    check.elimination_reason      = elimination_reason
    check.evaluated_by            = user_id
    check.evaluated_at            = utcnow()
    check.updated_at              = utcnow()

    db.flush()

    logger.info(
        "EligibilityCheck for option #%d: %s (%d rules, %d triggered)",
        option_id, final_result, result.rules_applied, result.rules_triggered,
    )
    return check
