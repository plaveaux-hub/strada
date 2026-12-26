"""Object scope guard — every object named in a project URL must belong to that project.

The central route guard (core.auth.project_route_guard) checks the user's role on the
project id of the URL. It cannot know that the *other* ids of the URL — a decision case,
a review, a document — belong to that same project. A member of project A could otherwise
read or change an object of project B through /projects/A/.../{object of B} wherever a
route or service looks the object up by its id alone (ISO 25010 audit, 28 Nov 2026).

This dependency runs on every route (registered at application level). For each path
parameter listed in RULES it reads the owning project of the object and answers 404 when
it differs from the project of the URL. An unknown id is left to the route (its own 404).

RULES are keyed by (parameter name, URL segment just before it); a third optional
element narrows a rule to templates containing a given text. Ownership is resolved with
one parameterised SQL statement per rule. Add a rule whenever a route takes a new kind
of object id under /projects/{project_id}/ — test_security_audit_2026_11_28.py fails otherwise.
"""
from __future__ import annotations

import logging
import re

from fastapi import HTTPException, Request
from sqlalchemy import text
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.object_scope")

# Starlette parses at most 1,000 form fields by default. A corpus run or a collection plan sends one field per
# selected document, and a mailbox import gives thousands of them: forms are read with this limit instead.
FORM_MAX_FIELDS = 50_000


def _direct(table: str) -> str:
    return f"SELECT project_id FROM {table} WHERE id = :v"


_VIA_CASE = "SELECT c.project_id FROM {t} x JOIN decision_cases c ON c.id = x.case_id WHERE x.id = :v"
_VIA_TREE = ("SELECT c.project_id FROM {t} x JOIN causal_trees tr ON tr.id = x.tree_id "
             "JOIN decision_cases c ON c.id = tr.case_id WHERE x.id = :v")
_VIA_PATTERN = "SELECT p.project_id FROM {t} x JOIN diag_patterns p ON p.id = x.pattern_id WHERE x.id = :v"

# (param, segment before it, template must contain or None) -> SQL returning the owning project_id
RULES: list[tuple[str, str, str | None, str]] = [
    ("case_id", "decisions", None, _direct("decision_cases")),
    ("review_id", "reviews", None, _direct("cadenced_reviews")),
    ("option_id", "options", None, _VIA_CASE.format(t="decision_options")),
    ("drift_id", "drift", None, _VIA_CASE.format(t="drift_events")),
    ("task_id", "tasks", "/decisions/", _VIA_CASE.format(t="execution_tasks")),
    ("edge_id", "edges", "/decisions/", _VIA_TREE.format(t="causal_edges")),
    ("node_id", "nodes", "/decisions/", _VIA_TREE.format(t="causal_nodes")),
    ("edge_id", "edges", "/structure/", _direct("project_edges")),
    ("edge_id", "clear-stale", None, _direct("project_edges")),
    ("node_id", "nodes", "/nodes/", _direct("project_nodes")),
    ("node_id", "dummies", None, _direct("project_nodes")),
    ("re_node_id", "realizations", None, _direct("project_nodes")),
    ("dc_node_id", "dc-plan", None, _direct("project_nodes")),
    ("annotation_id", "annotations", None, _direct("work_annotations")),
    ("acceptance_id", "acceptances", None, _direct("risk_acceptances")),
    ("actor_id", "actors", None, _direct("re_actors")),
    ("assessment_id", "assessment", None, _direct("diag_profiles")),
    ("batch_id", "batches", None, _direct("import_batches")),
    ("batch_id", "rollback", None, _direct("import_batches")),
    ("doc_id", "documents", None, _direct("project_documents")),
    ("effect_id", "effects", None, _direct("re_effects")),
    ("milestone_id", "milestones", None, _direct("re_milestones")),
    ("entry_id", "log", None, _direct("email_ingestion_log")),
    ("finding_id", "findings", None, _direct("diag_findings")),
    ("framework_id", "frameworks", None, _direct("frameworks")),
    ("hypothesis_id", "hypotheses", None, _direct("diag_hypotheses")),
    ("risk_id", "risks", "/diagnosis/", _direct("diag_risks")),
    ("sequence_id", "sequence", "/diagnosis/", _direct("diag_sequences")),
    ("arbitration_id", "arbitrations", "/diagnosis/", _direct("diag_start_arbitrations")),
    ("suggestion_id", "suggestions", "/diagnosis/", _direct("diag_ai_suggestions")),
    ("item_id", "legacy", None, _direct("legacy_items")),
    ("lid", "dc-links", None, _direct("org_unit_dc_links")),
    ("mid", "mappings", None, _direct("dc_mappings")),
    ("mid", "skos-mappings", None, _direct("skos_inter_mappings")),
    ("native_id", "natives", None, _direct("dc_natives")),
    ("np_id", "node-proposals", None, _direct("node_proposals")),
    ("obligation_id", "obligations", None, _VIA_PATTERN.format(t="diag_pattern_obligations")),
    ("signature_id", "signatures", None, _VIA_PATTERN.format(t="diag_pattern_signatures")),
    ("pattern_id", "catalogue", None, _direct("diag_patterns")),
    ("pending_id", "pending-updates", None, _direct("pending_indicator_updates")),
    ("prereq_id", "prerequisites", None, _direct("dc_prerequisites")),
    ("profile_id", "profiles", None, _direct("readiness_profiles")),
    ("projection_id", "projections", None, _direct("future_projections")),
    ("proposal_id", "ai-proposals", None, _direct("re_ai_proposals")),
    ("proposal_id", "proposals", None, _direct("score_proposals")),
    ("refinement_id", "relations", None, _direct("dc_relation_refinements")),
    ("rel_id", "relations", None, _direct("org_unit_relations")),
    ("role_id", "citizenship", None, _direct("stakeholders")),
    ("rule_id", "dispatch-rules", None, _direct("re_dispatch_rules")),
    ("rule_id", "rules", None, _direct("diag_rules")),
    ("run_id", "analysis", None, _direct("analysis_runs")),
    ("run_id", "corpus", None, _direct("analysis_runs")),
    ("run_id", "corpus-runs", None, _direct("analysis_runs")),
    ("run_id", "runs", None, _direct("analysis_runs")),
    ("run_id", "collection-runs", None, _direct("collection_runs")),
    ("run_id", "periods", None, _direct("collection_runs")),
    ("scenario_id", "whatif", None, _direct("whatif_scenarios")),
    ("scope_id", "scopes", None, _direct("project_member_scopes")),
    ("sig_id", "signals", None, _direct("signals")),
    ("signal_id", "signals", None, _direct("signals")),
    ("signal_id", "by-signal", None, _direct("signals")),
    ("staging_id", "stage", None, _direct("re_staging")),
    ("stakeholder_id", "stakeholders", None, _direct("stakeholders")),
    ("tension_id", "tensions", None, _direct("signal_tensions")),
    ("type_id", "types", None, _direct("project_document_types")),
    ("uid", "units", None, _direct("org_units")),
    ("webhook_id", "webhooks", None, _direct("project_webhook_configs")),
]

# Parameters that are not object ids of a project (levels, keys, names, taxonomy anchors shared by
# every project, background job tokens, users, indexes) — deliberately not checked here.
NOT_PROJECT_OBJECTS = frozenset({
    "level", "matrix_key", "name", "domain", "version", "index", "action", "token",
    "dc_anchor_id", "dom_node_id", "dc_id", "eid", "job_id", "user_id", "conflict_id",
    # a proposal to the DOM model is read by other projects once shared: proposal_exchange_service.get_visible
    # answers 404 for one that is not, and remove_message checks the writer
    "proposal_id", "message_id",
})

_VIA_DOC = ("SELECT d.project_id FROM document_passages x JOIN project_documents d ON d.id = x.document_id "
            "WHERE x.id = :v")

# Object ids sent in the query string or the body (REC-06). (template must contain, field, SQL).
# A list field ("document_ids" ...) has each element checked. Non-numeric values (DOM anchors such
# as "BUILD.L2.1", slugs) are not project objects and are left alone.
BODY_RULES: list[tuple[str, str, str]] = [
    ("/nodes/", "parent_id", _direct("project_nodes")),
    ("/nodes/", "dc_node_id", _direct("project_nodes")),
    ("/matrix/", "source_id", _direct("project_nodes")),
    ("/matrix/", "target_id", _direct("project_nodes")),
    ("/matrix/dc_re/link", "dc_node_id", _direct("project_nodes")),
    ("/matrix/dc_re/link", "re_node_id", _direct("project_nodes")),
    ("/documents/", "collection_run_id", _direct("collection_runs")),
    ("/version-preview", "older_id", _direct("project_documents")),
    ("/actors", "stakeholder_id", _direct("stakeholders")),
    ("/ai/propose", "passage_ids", _VIA_DOC),
    ("/analysis/runs", "document_ids", _direct("project_documents")),
    ("/analysis/corpus-runs", "document_ids", _direct("project_documents")),
    ("/signals/merge", "canonical_id", _direct("signals")),
    ("/signals/merge", "duplicate_ids", _direct("signals")),
    ("/detect-tensions", "signal_id", _direct("signals")),
    ("/documents/signals", "run_id", _direct("analysis_runs")),
    ("/golden-signals/", "analysis_run_id", _direct("analysis_runs")),
    ("/signal-quality", "collection_run_id", _direct("collection_runs")),
    ("/dc-dashboard/", "signal_ids", _direct("signals")),
    ("/dc-dashboard/", "org_unit_id", _direct("org_units")),
    ("/stakeholders", "org_unit_id", _direct("org_units")),
    ("/delta/", "baseline_run_id", _direct("collection_runs")),
    ("/annotations/", "parent_id", _direct("work_annotations")),
    ("/tif/revisions", "signal_id", _direct("signals")),
    ("/decisions", "signal_id", _direct("signals")),
    ("/decisions", "tension_id", _direct("signal_tensions")),
    ("/decisions/conflicts", "case_id", _direct("decision_cases")),
]

_SEG_CACHE: dict[str, list[tuple[str, str]]] = {}
_BODY_CACHE: dict[str, list[tuple[str, str]]] = {}


def _body_rules_for(template: str) -> list[tuple[str, str]]:
    hit = _BODY_CACHE.get(template)
    if hit is None:
        seen, hit = set(), []
        for contains, field, sql in BODY_RULES:
            if contains in template and field not in seen:
                seen.add(field)
                hit.append((field, sql))
        _BODY_CACHE[template] = hit
    return hit


def _ints(value) -> list[int]:
    items = value if isinstance(value, (list, tuple)) else [value]
    out = []
    for v in items:
        if isinstance(v, bool):
            continue
        if isinstance(v, int) or (isinstance(v, str) and v.strip().isdigit()):
            out.append(int(v))
    return out


async def _request_values(request: Request, fields: set) -> dict:
    """Values of `fields` from the query string and the body (JSON or form), as sent."""
    found: dict = {}
    for f in fields:
        vals = request.query_params.getlist(f)
        if vals:
            found[f] = vals if len(vals) > 1 else vals[0]
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        ctype = request.headers.get("content-type", "")
        try:
            if "application/json" in ctype:
                raw = await request.body()          # cached by Starlette: the route reads it again
                data = safe_json_field(raw, default={}) if raw else {}
                if isinstance(data, dict):
                    for f in fields:
                        if f in data:
                            found[f] = data[f]
            elif "form" in ctype:
                if "multipart" not in ctype:
                    await request.body()            # cached: the route can still read the body if parsing fails
                form = await request.form(max_fields=FORM_MAX_FIELDS)   # cached as well
                for f in fields:
                    vals = form.getlist(f)
                    if vals:
                        found[f] = vals if len(vals) > 1 else vals[0]
        except Exception as e:  # unreadable body: the route answers 400 / 422 itself
            logger.debug("object scope: body not read: %s", e)
    return found


def _rules_for(template: str) -> list[tuple[str, str]]:
    """(param, sql) pairs that apply to a route template (cached per template)."""
    hit = _SEG_CACHE.get(template)
    if hit is not None:
        return hit
    found = []
    for name in re.findall(r"\{(\w+)(?::\w+)?\}", template):
        m = re.search(r"/([\w\-]+)/(?:\{level\}/)?\{" + name + r"(?::\w+)?\}", template)
        seg = m.group(1) if m else ""
        for p, s, contains, sql in RULES:
            if p == name and s == seg and (contains is None or contains in template):
                found.append((name, sql))
                break
    _SEG_CACHE[template] = found
    return found


async def object_scope_guard(request: Request) -> None:
    """FastAPI dependency: 404 when an object of the URL, the query or the body belongs to
    another project."""
    params = request.path_params or {}
    pid = params.get("project_id")
    if pid is None:
        return
    route = request.scope.get("route")
    template = getattr(route, "path", "") or ""
    path_checks = _rules_for(template)
    body_checks = _body_rules_for(template)
    if not path_checks and not body_checks:
        return
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return
    pairs: list[tuple[str, str, int]] = []
    for name, sql in path_checks:
        for oid in _ints(params.get(name)):
            pairs.append((name, sql, oid))
    if body_checks:
        values = await _request_values(request, {f for f, _ in body_checks})
        for field, sql in body_checks:
            for oid in _ints(values.get(field)):
                pairs.append((field, sql, oid))
    if not pairs:
        return
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        for name, sql, oid in pairs:
            try:
                row = db.execute(text(sql), {"v": oid}).first()
            except Exception as e:  # table missing on an old database: let the route decide
                logger.debug("object scope lookup failed for %s: %s", name, e)
                db.rollback()
                continue
            if row is not None and row[0] is not None and int(row[0]) != pid:
                logger.warning("object scope: %s=%s belongs to project %s, not %s (%s %s)",
                               name, oid, row[0], pid, request.method, request.url.path)
                raise HTTPException(status_code=404, detail="Not found in this project")
    finally:
        db.close()
