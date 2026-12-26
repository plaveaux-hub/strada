"""
DC-DC Matrix routes
  GET  /projects/{id}/dc-matrix                    — main page
  GET  /projects/{id}/dc-matrix/dom-nodes          — JSON: all DOM DCs
  POST /projects/{id}/dc-matrix/mappings           — create/update a DCMapping
  POST /projects/{id}/dc-matrix/mappings/{mid}/arbitrate — validate/reject
  GET  /projects/{id}/dc-matrix/dom-edges          — JSON: all DCDOMEdges
  POST /projects/{id}/dc-matrix/dom-edges/extract  — AI extract S13 edges
  POST /projects/{id}/dc-matrix/dom-edges/{eid}/arbitrate
  DELETE /projects/{id}/dc-matrix/mappings/{mid}
  DELETE /projects/{id}/dc-matrix/dom-edges/{eid}
"""
import re
import logging
from fastapi import APIRouter, Request, Depends
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.orm import Session
from core.database import get_db
from core.models import (
    Project, ProjectNode, DOMNode,
    DCMapping, OrgUnit,
)
from core.auth import get_current_user, get_sidebar_context, log_action
import os as _os, json as _json_dc
from core.errors import internal_error_ref
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.dc_matrix")

# Load dom_sections.json once at module level
_DOM_SECTIONS_PATH = _os.path.join(
    _os.path.dirname(_os.path.dirname(_os.path.dirname(__file__))),
    "data", "dom_sections.json"
)
try:
    with open(_DOM_SECTIONS_PATH, "r", encoding="utf-8") as _f:
        _DOM_SECTIONS: dict = _json_dc.load(_f)
except Exception as _e:
    logger.warning("dc_matrix: dom_sections.json not found at %s: %s", _DOM_SECTIONS_PATH, _e)
    _DOM_SECTIONS = {}

router = APIRouter()

RELATION_TYPES = [
    "depends_on", "feeds", "conditions", "governs", "improves", "substitutes", "substitutes_partial"
]
COVERAGE_OPTIONS = ["full", "partial", "none"]
WEIGHT_LABELS = {1: "Negligible", 2: "Low", 3: "Moderate", 4: "High", 5: "Critical"}


# ── helpers ────────────────────────────────────────────────────────────────
_MACRO_ORDER = {"GOVERN": 0, "MANAGE": 1, "BUILD": 2, "RUN": 3}

def _get_dom_dcs(db: Session):
    """Return L2 + L3 DOM DC nodes ordered by GOVERN→MANAGE→BUILD→RUN."""
    nodes = (
        db.query(DOMNode)
        .filter(DOMNode.level.in_(["l2_capability", "l3_sub_capability"]))
        .all()
    )
    nodes.sort(key=lambda n: (
        _MACRO_ORDER.get(n.id.split(".")[0], 99),
        n.id
    ))
    return nodes


def _get_section_text(dom_node_id: str, section_num: int, db: Session | None = None) -> str:
    """Read one capability section.

    The database is authoritative: it is seeded from the DOM OWL taxonomy
    (supplemented by the book-extracted dom_sections.json), so it covers every
    capability of the active taxonomy version. The JSON file is only a last
    resort when the database holds no text for this node/section (e.g. the
    taxonomy has not been seeded yet).
    """
    if db is not None:
        from core.models import DOMSection, DOMSectionItem
        rows = (
            db.query(DOMSectionItem.item_text)
            .join(DOMSection, DOMSectionItem.section_id == DOMSection.id)
            .filter(DOMSection.dom_node_id == dom_node_id,
                    DOMSection.section_number == section_num)
            .order_by(DOMSectionItem.item_order)
            .all()
        )
        text = " ".join(str(r[0]) for r in rows if r[0])
        if text:
            return text
    node_data = _DOM_SECTIONS.get(dom_node_id, {})
    items = node_data.get(str(section_num), [])
    if isinstance(items, list):
        return " ".join(str(i) for i in items if i)
    return str(items) if items else ""


def _get_s13_text(db: Session, dom_node_id: str) -> str:
    return _get_section_text(dom_node_id, 13, db)


def _get_s5_text(db: Session, dom_node_id: str) -> str:
    return _get_section_text(dom_node_id, 5, db)




# ── Main page ──────────────────────────────────────────────────────────────
@router.get("/{project_id}/dc-matrix", response_class=HTMLResponse)
def dc_matrix_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/login")

    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Not found", status_code=404)

    # DOM DCs (L2 only for clarity, grouped by macro)
    dom_dcs = _get_dom_dcs(db)
    dom_dc_map = {n.id: n for n in dom_dcs}

    # Org DCs — ProjectNodes of level data_capability + business_unit
    org_dcs = (
        db.query(ProjectNode)
        .filter(ProjectNode.project_id == project_id,
                ProjectNode.level.in_(["data_capability", "business_unit"]))
        .order_by(ProjectNode.level, ProjectNode.sort_order)
        .all()
    )

    # Existing mappings
    mappings = (
        db.query(DCMapping)
        .filter(DCMapping.project_id == project_id)
        .order_by(DCMapping.status, DCMapping.ou_name)
        .all()
    )

    # DC-DC relations shown here: the reference layer from the DOM OWL and this project's own relations
    # (accepted and proposed). Enabler contributions (1-100 %) are shown in the DSM, not in this list.
    dom_edges, n_contrib = _relation_rows(db, project_id)

    # Stats
    validated_mappings = sum(1 for m in mappings if m.status == "validated")
    proposed_mappings  = sum(1 for m in mappings if m.status == "proposed")
    validated_edges    = sum(1 for e in dom_edges if e.kind in ("reference", "project"))
    proposed_edges     = sum(1 for e in dom_edges if e.kind == "proposed")
    reference_edges    = sum(1 for e in dom_edges if e.kind == "reference")
    project_edges      = sum(1 for e in dom_edges if e.kind == "project")

    # OrgUnits for Organisation DC name and BU datalists
    org_units_flat = (
        db.query(OrgUnit)
        .filter(OrgUnit.project_id == project_id, OrgUnit.status == "active")
        .order_by(OrgUnit.name)
        .all()
    )
    # Build id→name map for parent resolution in template
    _ou_id2name = {ou.id: ou.name for ou in org_units_flat}
    org_units_json = [
        {
            "id": ou.id,
            "name": ou.name,
            "parent_id": ou.parent_id,
            "parent_name": _ou_id2name.get(ou.parent_id, ""),
        }
        for ou in org_units_flat
    ]

    from core.dc_tree import get_dc_anchor_tree
    _dcm_tree = get_dc_anchor_tree(db, project_id=project_id)
    from core.models import DOMNode as _DOMNodeDCM
    _all_nodes_dcm = {n.id: n for n in db.query(_DOMNodeDCM).all()}

    def _resolve_dcm(nid):
        n = _all_nodes_dcm.get(nid)
        if not n: return ("", nid)
        if n.level == "l2_capability":
            p = _all_nodes_dcm.get(n.parent_id)
            return (p.label_en.replace("Data ","").upper() if p else "", nid)
        if n.level == "l3_sub_capability":
            p = _all_nodes_dcm.get(n.parent_id)
            gp = _all_nodes_dcm.get(p.parent_id) if p else None
            return (gp.label_en.replace("Data ","").upper() if gp else "", p.id if p else nid)
        return ("", nid)

    _dcm_to_macro = {nid: _resolve_dcm(nid)[0] for nid in _all_nodes_dcm if _resolve_dcm(nid)[0]}
    _dcm_to_l1    = {nid: _resolve_dcm(nid)[1] for nid in _all_nodes_dcm if _resolve_dcm(nid)[0]}
    ctx = get_sidebar_context(db, project_id)
    ctx.update({
        "request": request,
        "data_context": "dc",
        "current_user": user,
        "dc_tree":        _dcm_tree,
        "dcm_dc_to_macro": _dcm_to_macro,
        "dcm_dc_to_l1":    _dcm_to_l1,
        "project": project,
        "dom_dcs": dom_dcs,
        "dom_dc_map": dom_dc_map,
        "org_dcs": org_dcs,
        "mappings": mappings,
        "dom_edges": dom_edges,
        "relation_types": RELATION_TYPES,
        "coverage_options": COVERAGE_OPTIONS,
        "weight_labels": WEIGHT_LABELS,
        "stats": {
            "validated_mappings": validated_mappings,
            "proposed_mappings": proposed_mappings,
            "validated_edges": validated_edges,
            "proposed_edges": proposed_edges,
            "reference_edges": reference_edges,
            "project_edges": project_edges,
            "contributions": n_contrib,
            "total_dom_dcs": len(dom_dcs),
            "coverage_pct": round(validated_mappings / len(dom_dcs) * 100) if dom_dcs else 0,
        },
        "org_units_flat": org_units_flat,
        "org_units_json": org_units_json,
        "can_edit_relations": _can_write(db, user, project_id),
        # V75-8: semantic engineers, analysts and admins propose changes of the DOM reference (never apply them)
        "can_propose_reference": _can_propose_reference(db, user, project_id),
    })
    # ORG-05: DC Native labels for toggle
    try:
        from core.dc_tree import _build_native_label_map
        ctx["dcm_native_labels"] = _build_native_label_map(db, project_id)
    except Exception as _e:
        logger.warning("dc_matrix: _build_native_label_map failed: %s", _e)
        ctx["dcm_native_labels"] = {}
    return request.app.state.templates.TemplateResponse(request, "dc_matrix/index.html", ctx)


def _relation_rows(db: Session, project_id: int):
    """Rows of the DC-DC relation list: reference (DOM OWL), project (accepted) and proposed relations.
    Returns (rows, number of enabler contributions in force)."""
    from types import SimpleNamespace
    from core.models import DCRelationRefinement
    from packages.readiness.services import relations_service as rs
    nodes = {n.id: n for n in db.query(DOMNode).all()}
    rows, n_contrib = [], 0
    for r in rs.effective(db, project_id):
        if r["layer"] == "contribution":
            n_contrib += 1
            continue
        ref = r.get("refinement")
        project_owned = r["origin"] == "project"
        rows.append(SimpleNamespace(
            kind="project" if project_owned else "reference",
            id=ref.id if ref is not None else None,
            source_dc_id=r["source"], target_dc_id=r["target"],
            source_dc=nodes.get(r["source"]), target_dc=nodes.get(r["target"]),
            relation_type=r["type"], weight=max(1, min(5, r.get("weight") or 3)), direction=r.get("direction"),
            source_section=("Project · " + ((ref.origin or "manual") if ref is not None else "manual"))
            if project_owned else ("DOM OWL" + (" · reweighted" if ref is not None else "")),
            excerpt=(ref.why if project_owned and ref is not None else r.get("why")) or "",
            status="project" if project_owned else "reference"))
    for ref in (db.query(DCRelationRefinement)
                .filter(DCRelationRefinement.project_id == project_id, DCRelationRefinement.status == "proposed")
                .all()):
        rows.append(SimpleNamespace(
            kind="proposed", id=ref.id, source_dc_id=ref.source_dc_id, target_dc_id=ref.target_dc_id,
            source_dc=nodes.get(ref.source_dc_id), target_dc=nodes.get(ref.target_dc_id),
            relation_type=ref.relation_type, weight=max(1, min(5, ref.weight or 3)), direction="unidirectional",
            source_section="Proposed · " + (ref.origin or "ai_extraction"),
            excerpt=ref.excerpt or ref.why or "", status="proposed"))
    rows.sort(key=lambda e: (e.source_dc_id, {"proposed": 0, "project": 1, "reference": 2}[e.kind],
                             e.relation_type, e.target_dc_id))
    return rows, n_contrib


def _can_propose_reference(db, user, project_id: int) -> bool:
    from core.auth import can_align
    return can_align(db, user, project_id)


def _can_write(db: Session, user, project_id: int) -> bool:
    from core.auth import get_project_role
    return bool(user) and (getattr(user, "role", "") == "admin"
                           or get_project_role(db, user, project_id) in ("admin", "analyst"))


# ── DC Mapping CRUD ────────────────────────────────────────────────────────
@router.post("/{project_id}/dc-matrix/mappings")
async def create_mapping(project_id: int, request: Request,
                         db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    from core.auth import can_align
    if not can_align(db, user, project_id):
        return JSONResponse({"error": "Forbidden — analyst, semantic engineer or admin role required"}, status_code=403)

    body = await request.json()
    from core.api_helpers import body_text
    ou_name = body_text(body.get("ou_name"))
    dom_dc_id   = body_text(body.get("dom_dc_id"))
    coverage    = body.get("coverage", "partial")
    osu_name     = body_text(body.get("osu_name")) or None
    notes       = (body.get("notes") or "").strip() or None
    project_node_id = body.get("project_node_id") or None

    if not ou_name or not dom_dc_id:
        return JSONResponse({"error": "ou_name and dom_dc_id required"}, status_code=400)

    dom_node = db.query(DOMNode).filter(DOMNode.id == dom_dc_id).first()
    if not dom_node:
        return JSONResponse({"error": "DOM DC not found"}, status_code=404)

    # Check duplicate — same OU + OSU + DOM DC = update, not duplicate
    existing = (
        db.query(DCMapping)
        .filter(
            DCMapping.project_id == project_id,
            DCMapping.ou_name    == ou_name,
            DCMapping.osu_name   == osu_name,   # None == None is valid in SQLAlchemy
            DCMapping.dom_dc_id  == dom_dc_id,
        )
        .first()
    )
    if existing:
        try:
            existing.coverage = coverage
            existing.notes    = notes
            existing.osu_name  = osu_name
            log_action(db, user, "updated",
                       f"Updated DC mapping: {ou_name} → {dom_dc_id} (coverage={coverage})",
                       entity_type="dc_mapping", entity_id=str(existing.id),
                       project_id=project_id)
            db.commit()
            return JSONResponse({"id": existing.id, "updated": True})
        except Exception as exc:
            db.rollback()
            logger.error("create_mapping update failed: %s", exc)
            return JSONResponse({"error": f"Could not update mapping: {internal_error_ref(exc)}"}, status_code=500)

    try:
        m = DCMapping(
            project_id=project_id,
            ou_name=ou_name,
            dom_dc_id=dom_dc_id,
            coverage=coverage,
            source="manual",
            osu_name=osu_name,
            notes=notes,
            status="validated",
            project_node_id=project_node_id,
            created_by=user.id,
        )
        db.add(m)
        db.flush()  # get m.id before committing
        log_action(db, user, "created",
                   f"Created DC mapping: {ou_name} → {dom_dc_id} "
                   f"({dom_node.label_en}, coverage={coverage})",
                   entity_type="dc_mapping", entity_id=str(m.id),
                   project_id=project_id)
        db.commit()
        db.refresh(m)
        return JSONResponse({"id": m.id, "created": True})
    except Exception as exc:
        db.rollback()
        logger.error("create_mapping failed: %s", exc)
        return JSONResponse({"error": f"Could not save mapping: {internal_error_ref(exc)}"}, status_code=500)


@router.patch("/{project_id}/dc-matrix/mappings/{mid}")
async def update_mapping(project_id: int, mid: int, request: Request,
                         db: Session = Depends(get_db)):
    """Edit an existing DC mapping (org name, BU, coverage, notes, DOM DC)."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    body = await request.json()
    m = db.query(DCMapping).filter(DCMapping.id == mid,
                                   DCMapping.project_id == project_id).first()
    if not m:
        return JSONResponse({"error": "Not found"}, status_code=404)

    changes = []
    if "ou_name" in body:
        new_name = (body["ou_name"] or "").strip()
        if new_name and new_name != m.ou_name:
            changes.append(f"name: {m.ou_name!r}→{new_name!r}")
            m.ou_name = new_name
    if "dom_dc_id" in body:
        new_dom = (body["dom_dc_id"] or "").strip()
        if new_dom and new_dom != m.dom_dc_id:
            dom_node = db.query(DOMNode).filter(DOMNode.id == new_dom).first()
            if not dom_node:
                return JSONResponse({"error": f"DOM DC '{new_dom}' not found"}, status_code=404)
            changes.append(f"dom_dc: {m.dom_dc_id}→{new_dom}")
            m.dom_dc_id = new_dom
    if "coverage" in body:
        if body["coverage"] in COVERAGE_OPTIONS and body["coverage"] != m.coverage:
            changes.append(f"coverage: {m.coverage}→{body['coverage']}")
            m.coverage = body["coverage"]
    if "osu_name" in body:
        m.osu_name = (body["osu_name"] or "").strip() or None
    if "notes" in body:
        m.notes = (body["notes"] or "").strip() or None

    db.commit()
    if changes:
        log_action(db, user, "updated",
                   f"Edited DC mapping #{mid} ({m.ou_name}): " + "; ".join(changes),
                   entity_type="dc_mapping", entity_id=str(mid),
                   project_id=project_id)
        db.commit()
    return JSONResponse({"id": m.id,
                         "ou_name": m.ou_name,
                         "dom_dc_id": m.dom_dc_id,
                         "coverage": m.coverage,
                         "osu_name": m.osu_name or "",
                         "notes": m.notes or "",
                         "updated": True})


@router.post("/{project_id}/dc-matrix/mappings/{mid}/arbitrate")
async def arbitrate_mapping(project_id: int, mid: int, request: Request,
                            db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    from core.auth import can_align
    if not can_align(db, user, project_id):
        return JSONResponse({"error": "Forbidden — analyst, semantic engineer or admin role required"}, status_code=403)
    body = await request.json()
    action = body.get("action")  # validate / reject

    m = db.query(DCMapping).filter(DCMapping.id == mid,
                                   DCMapping.project_id == project_id).first()
    if not m:
        return JSONResponse({"error": "Not found"}, status_code=404)

    if action == "validate":
        m.status = "validated"
        if body.get("coverage"):
            m.coverage = body["coverage"]
        if body.get("notes"):
            m.notes = body["notes"]
    elif action == "reject":
        m.status = "rejected"
    else:
        return JSONResponse({"error": "action must be validate or reject"}, status_code=400)

    db.commit()
    log_action(db, user, action,
               f"DC mapping #{mid} ({m.ou_name} → {m.dom_dc_id}) {action}d",
               entity_type="dc_mapping", entity_id=str(mid),
               project_id=project_id)
    db.commit()
    return JSONResponse({"id": m.id, "status": m.status})


@router.delete("/{project_id}/dc-matrix/mappings/{mid}")
def delete_mapping(project_id: int, mid: int, request: Request,
                         db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    m = db.query(DCMapping).filter(DCMapping.id == mid,
                                   DCMapping.project_id == project_id).first()
    if not m:
        return JSONResponse({"error": "Not found"}, status_code=404)
    label = f"{m.ou_name} → {m.dom_dc_id}"
    from core.cascade import delete_object
    delete_object(db, m); db.commit()
    log_action(db, user, "deleted",
               f"Deleted DC mapping: {label}",
               entity_type="dc_mapping", entity_id=str(mid),
               project_id=project_id)
    db.commit()
    return JSONResponse({"deleted": True})


# ── DC-DC relations: AI extraction proposes project relations ─────────────
@router.post("/{project_id}/dc-matrix/dom-edges/extract")
def extract_dom_edges(project_id: int, request: Request,
                            db: Session = Depends(get_db)):
    """
    For each DOM DC, send its S13 + S5 text to the LLM and record what it finds as PROPOSED relations
    of this project. The reference relations come from the DOM OWL (v2.3) and are never written here;
    a proposal is in force only once an analyst accepts it.
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Forbidden — analyst or admin role required"}, status_code=403)

    from core.api_helpers import get_api_key
    from core.pipeline._anthropic import BACKEND_ANTHROPIC, _get_backend_config
    from packages.matrices.services.re_ai_service import _call_llm as _dc_llm
    from packages.readiness.services import relations_service as rs
    if _get_backend_config(db).get("backend") == BACKEND_ANTHROPIC and not get_api_key(db):
        return JSONResponse({"error": "No LLM configured: set an Anthropic key or a local Ollama backend."},
                            status_code=400)

    dom_dcs = _get_dom_dcs(db)
    dom_id_set = {n.id for n in dom_dcs}
    dc_list_str = "\n".join(f"- {n.id}: {n.label_en}" for n in dom_dcs)
    in_force = {(r["source"], r["target"], r["type"]) for r in rs.effective(db, project_id)}

    new_edges = 0; known = 0; errors = 0

    for dc_node in dom_dcs:
        s13 = _get_s13_text(db, dc_node.id)
        s5  = _get_s5_text(db, dc_node.id)
        context = (s13 + " " + s5).strip()
        if not context:
            continue

        prompt = f"""You are analysing the Data Operating Model (DOM) taxonomy.

SOURCE DC: {dc_node.id} — {dc_node.label_en}

RELATIONSHIP TEXT (sections S5 and S13):
{context[:1200]}

AVAILABLE DOM DATA CAPABILITIES:
{dc_list_str}

Task: Identify all directed dependency relationships between the SOURCE DC and other DCs in the list above.
For each relationship found, return a JSON object. Return ONLY a JSON array, no prose.

Each item:
{{
  "target_dc_id": "<DOM id from the list above>",
  "relation_type": "<depends_on|feeds|conditions|governs|improves|substitutes_partial>",
  "weight": <1-5>,
  "excerpt": "<verbatim short phrase from the text that justifies this relation, max 100 chars>"
}}

Rules:
- Only include DCs from the provided list
- Do NOT include the source DC itself
- depends_on: the SOURCE relies on the target; feeds: the target consumes what the SOURCE provides
- weight 5 = critical dependency, 1 = weak influence
- Return [] if no clear dependency found
- Return ONLY the JSON array"""

        # One call per source DC, always through llm_call() (re_ai_service._call_llm is the shared seam).
        try:
            raw = _dc_llm(
                "You extract dependency relationships between data capabilities. Answer with one JSON array and nothing else.",
                prompt, db, 1500).strip()
            if raw.startswith("```"):
                raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
            _m = re.search(r"\[.*\]", raw, re.S)
            proposals = safe_json_field(_m.group(0), default=[]) if _m else []
            if not isinstance(proposals, list):
                proposals = []
        except Exception as _exc:
            logger.warning("dc relation extract failed for %s: %s", dc_node.id, _exc)
            errors += 1
            continue

        for p in [p for p in proposals if isinstance(p, dict)]:
            target_id = (p.get("target_dc_id") or "").strip()
            if target_id not in dom_id_set or target_id == dc_node.id:
                continue
            rtype = p.get("relation_type", "depends_on")
            if rtype not in RELATION_TYPES:
                rtype = "depends_on"
            if (dc_node.id, target_id, rtype) in in_force:
                known += 1
                continue
            try:
                weight = max(1, min(5, int(p.get("weight", 3))))
            except (TypeError, ValueError):
                weight = 3
            excerpt = (p.get("excerpt") or "")[:300]
            row = rs.propose(db, project_id, source=dc_node.id, target=target_id, relation_type=rtype,
                             weight=weight, excerpt=excerpt, origin="ai_extraction", user_id=user.id,
                             why=f"AI extraction from S13/S5 of {dc_node.id}: {excerpt}" if excerpt
                             else f"AI extraction from S13/S5 of {dc_node.id}")
            if row is not None:
                new_edges += 1
        db.commit()

    log_action(db, user, "created", f"AI extraction of DC-DC relations: {new_edges} proposed",
               entity_type="dc_relation", project_id=project_id)
    db.commit()
    return JSONResponse({
        "new": new_edges, "known": known, "errors": errors,
        "message": f"{new_edges} relation(s) proposed for review, {known} already in force, {errors} error(s)."
    })


@router.post("/{project_id}/dc-matrix/dom-edges/remove-reference")
async def remove_reference_edge(project_id: int, request: Request, db: Session = Depends(get_db)):
    """A reference relation (DOM OWL) that does not hold in this project: removed for the project only."""
    user = get_current_user(request, db)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Forbidden — analyst or admin role required"}, status_code=403)
    body = await request.json()
    from packages.readiness.services import relations_service as rs
    try:
        row = rs.save_refinement(db, project_id, source=body.get("source_dc_id", ""),
                                 target=body.get("target_dc_id", ""), relation_type=body.get("relation_type", ""),
                                 action="remove", why=body.get("why", ""), user_id=user.id)
    except ValueError as e:
        db.rollback()
        return JSONResponse({"error": str(e)}, status_code=400)
    log_action(db, user, "updated", f"DC relation removed for the project: {row.source_dc_id} "
               f"{row.relation_type} {row.target_dc_id} ({row.why})", entity_type="dc_relation",
               entity_id=row.source_dc_id, project_id=project_id)
    db.commit()
    return JSONResponse({"removed": True, "refinement_id": row.id})


@router.post("/{project_id}/dc-matrix/dom-edges/{eid}/arbitrate")
async def arbitrate_dom_edge(project_id: int, eid: int, request: Request,
                             db: Session = Depends(get_db)):
    """Accept or reject a proposed project relation (``eid`` is the relation's id)."""
    user = get_current_user(request, db)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Forbidden — analyst or admin role required"}, status_code=403)
    body = await request.json()
    action = {"validate": "accept", "accept": "accept", "reject": "reject"}.get(body.get("action"))
    if action is None:
        return JSONResponse({"error": "Invalid action"}, status_code=400)
    from packages.readiness.services import relations_service as rs
    try:
        row = rs.arbitrate(db, project_id, eid, action, weight=body.get("weight"),
                           relation_type=body.get("relation_type") if body.get("relation_type") in RELATION_TYPES else None,
                           why=body.get("notes"))
    except ValueError as e:
        db.rollback()
        return JSONResponse({"error": str(e)}, status_code=400)
    log_action(db, user, "updated", f"Proposed DC relation {row.status}: {row.source_dc_id} {row.relation_type} "
               f"{row.target_dc_id}", entity_type="dc_relation", entity_id=row.source_dc_id, project_id=project_id)
    db.commit()
    return JSONResponse({"id": row.id, "status": row.status})


@router.post("/{project_id}/dc-matrix/dom-edges")
async def create_dom_edge(project_id: int, request: Request,
                          db: Session = Depends(get_db)):
    """Add a relation to this project (the reference relations come from the DOM OWL)."""
    user = get_current_user(request, db)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Forbidden — analyst or admin role required"}, status_code=403)
    body = await request.json()
    from packages.readiness.services import relations_service as rs
    try:
        row = rs.save_refinement(db, project_id, source=str(body.get("source_dc_id") or "").strip(),
                                 target=str(body.get("target_dc_id") or "").strip(),
                                 relation_type=body.get("relation_type", "depends_on"), action="add",
                                 why=(body.get("why") or body.get("notes") or "").strip(),
                                 weight=body.get("weight", 3), user_id=user.id)
    except ValueError as e:
        db.rollback()
        return JSONResponse({"error": str(e)}, status_code=400)
    log_action(db, user, "created", f"DC relation added to the project: {row.source_dc_id} {row.relation_type} "
               f"{row.target_dc_id} ({row.why})", entity_type="dc_relation", entity_id=row.source_dc_id,
               project_id=project_id)
    db.commit()
    return JSONResponse({"id": row.id, "created": True})


@router.delete("/{project_id}/dc-matrix/dom-edges/{eid}")
def delete_dom_edge(project_id: int, eid: int, request: Request,
                          db: Session = Depends(get_db)):
    """Delete a project relation (accepted, proposed or a removal of a reference relation)."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Authentication required"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Forbidden — analyst or admin role required"}, status_code=403)
    from packages.readiness.services import relations_service as rs
    try:
        rs.delete_refinement(db, project_id, eid)
    except ValueError as e:
        db.rollback()
        return JSONResponse({"error": str(e)}, status_code=404)
    db.commit()
    return JSONResponse({"deleted": True})
