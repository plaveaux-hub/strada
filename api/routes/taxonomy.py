"""Routes for DOM taxonomy browsing, per-project activation, and section detail API."""

from fastapi import APIRouter, Depends, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.models import DOMNode, DOMActivation, DOMSection, DOMSectionItem, Project
from core.auth import get_current_user, log_action

router = APIRouter(tags=["taxonomy"])


@router.get("/taxonomy", response_class=HTMLResponse)
def browse_taxonomy(request: Request, db: Session = Depends(get_db)):
    """Browse the full DOM taxonomy — same table view as capabilities but read-only."""
    user = get_current_user(request, db)
    macros = (
        db.query(DOMNode)
        .filter(DOMNode.level == "macro_process")
        .order_by(DOMNode.sort_order)
        .all()
    )

    table_rows = []
    for macro in macros:
        macro_name = macro.label_en.replace("Data ", "").upper()
        l2s = (
            db.query(DOMNode)
            .filter(DOMNode.parent_id == macro.id, DOMNode.level == "l2_capability")
            .order_by(DOMNode.sort_order)
            .all()
        )

        for l2 in l2s:
            l3s = (
                db.query(DOMNode)
                .filter(DOMNode.parent_id == l2.id, DOMNode.level == "l3_sub_capability")
                .order_by(DOMNode.sort_order)
                .all()
            )
            table_rows.append({
                "type": "L1",
                "macro": macro_name,
                "macro_id": macro.id,
                "l1_name": l2.label_en,
                "l1_id": l2.id,
                "definition": l2.definition_en or "",
                "node_id": l2.id,
                "l3_count": len(l3s),
                "is_first_l1_in_macro": (l2 == l2s[0]),
            })
            for l3 in l3s:
                table_rows.append({
                    "type": "L2",
                    "macro": "",
                    "macro_id": macro.id,
                    "l1_name": "",
                    "l1_id": l2.id,
                    "l2_name": l3.label_en,
                    "l2_id": l3.id,
                    "definition": l3.definition_en or "",
                    "node_id": l3.id,
                    "l3_count": 0,
                    "is_first_l1_in_macro": False,
                })

    return request.app.state.templates.TemplateResponse(
        request, "taxonomy/browse.html", {"table_rows": table_rows, "current_user": user, "active_tab": "capabilities"})


@router.get("/taxonomy/relations", response_class=HTMLResponse)
def taxonomy_relations(request: Request, db: Session = Depends(get_db)):
    """Navigable graph of the reference DC-DC relations of the DOM ontology (map and focus views)."""
    user = get_current_user(request, db)
    return request.app.state.templates.TemplateResponse(
        request, "taxonomy/relations.html", {"current_user": user, "active_tab": "relations"})


@router.get("/api/taxonomy/relations", response_class=JSONResponse)
def taxonomy_relations_data(db: Session = Depends(get_db)):
    """Reference DC-DC relations of the DOM ontology, with node labels (read-only)."""
    from packages.taxonomy.services.relations_graph_service import reference_graph
    return reference_graph(db)


@router.get("/projects/{project_id}/dc-matrix/graph", response_class=HTMLResponse)
def project_relations_graph(request: Request, project_id: int, db: Session = Depends(get_db)):
    """The DC-DC relations graph on the capabilities selected for a project (relations in force there)."""
    from core.auth import get_sidebar_context
    user = get_current_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Not found", status_code=404)
    ctx = get_sidebar_context(db, project_id)
    ctx.update({"project": project, "current_user": user})
    return request.app.state.templates.TemplateResponse(request, "dc_matrix/graph.html", ctx)


@router.get("/projects/{project_id}/dc-matrix/graph/data", response_class=JSONResponse)
def project_relations_graph_data(project_id: int, db: Session = Depends(get_db)):
    """Relations in force for the project, between the capabilities it selected (L3, or L2 when not drilled down)."""
    from packages.taxonomy.services.relations_graph_service import project_graph
    if not db.get(Project, project_id):
        return JSONResponse({"error": "Project not found"}, status_code=404)
    return project_graph(db, project_id)


@router.get("/projects/{project_id}/capabilities", response_class=HTMLResponse)
def project_capabilities(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Manage DOM capability activations for a project — table view."""
    user = get_current_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Project not found", status_code=404)

    # Build activation lookup
    activations = {
        a.dom_node_id: a
        for a in db.query(DOMActivation).filter(DOMActivation.project_id == project_id).all()
    }

    # Build table rows: L0 > L1 > L2 hierarchy
    macros = (
        db.query(DOMNode)
        .filter(DOMNode.level == "macro_process")
        .order_by(DOMNode.sort_order)
        .all()
    )

    table_rows = []
    for macro in macros:
        macro_name = macro.label_en.replace("Data ", "").upper()  # e.g. "GOVERN"
        l1s = (
            db.query(DOMNode)
            .filter(DOMNode.parent_id == macro.id, DOMNode.level == "l2_capability")
            .order_by(DOMNode.sort_order)
            .all()
        )

        # Group L2s by their L1 parent (which is the same as the l2_capability's semantic group)
        # In DOM taxonomy: macro_process → l2_capability → l3_sub_capability
        # But display as: L0 (macro) → L1 (l2_capability) → L2 (l3_sub_capability)
        # Per Pascal's screenshot, L1 = domain name, L2 = sub-capabilities
        for l2 in l1s:
            act_l2 = activations.get(l2.id)
            is_active = act_l2 and act_l2.active if act_l2 else False

            l3s = (
                db.query(DOMNode)
                .filter(DOMNode.parent_id == l2.id, DOMNode.level == "l3_sub_capability")
                .order_by(DOMNode.sort_order)
                .all()
            )

            # L1 row (was l2_capability in taxonomy)
            table_rows.append({
                "type": "L1",
                "macro": macro_name,
                "macro_id": macro.id,
                "l1_name": l2.label_en,
                "l1_id": l2.id,
                "l2_name": "",
                "l2_id": None,
                "definition": l2.definition_en or "",
                "node_id": l2.id,
                "active": is_active,
                "l3_count": len(l3s),
                "is_first_l1_in_macro": (l2 == l1s[0]),
            })

            # L2 rows (was l3_sub_capability in taxonomy)
            for l3 in l3s:
                act_l3 = activations.get(l3.id)
                is_l3_active = act_l3 and act_l3.active if act_l3 else False
                table_rows.append({
                    "type": "L2",
                    "macro": "",
                    "macro_id": macro.id,
                    "l1_name": "",
                    "l1_id": l2.id,
                    "l2_name": l3.label_en,
                    "l2_id": l3.id,
                    "definition": l3.definition_en or "",
                    "node_id": l3.id,
                    "active": is_l3_active,
                    "l3_count": 0,
                    "is_first_l1_in_macro": False,
                })

    from core.auth import get_sidebar_context
    ctx = get_sidebar_context(db, project_id)
    ctx.update({
        "request": request,
        "table_rows": table_rows,
        "current_user": user,
    })
    return request.app.state.templates.TemplateResponse(request, "taxonomy/capabilities.html", ctx)


@router.post("/projects/{project_id}/capabilities/{dom_node_id}/toggle")
def toggle_activation(
    request: Request,
    project_id: int,
    dom_node_id: str,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    activation = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.dom_node_id == dom_node_id)
        .first()
    )
    if activation:
        activation.active = not activation.active
        status = "activated" if activation.active else "deactivated"
    else:
        db.add(DOMActivation(
            project_id=project_id,
            dom_node_id=dom_node_id,
            active=True,
            driver="baseline",
        ))
        status = "activated"

    node = db.get(DOMNode, dom_node_id)
    node_label = node.label_en if node else dom_node_id
    if user:
        log_action(db, user, status,
                   f"{status.capitalize()} capability '{node_label}' ({dom_node_id})",
                   entity_type="activation", entity_id=dom_node_id, project_id=project_id)

    db.commit()
    return RedirectResponse(url=f"/projects/{project_id}/capabilities", status_code=303)


@router.post("/projects/{project_id}/capabilities/ajax-toggle")
async def ajax_toggle_activation(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """AJAX toggle — set a capability active/inactive. Supports cascade."""
    from fastapi.responses import JSONResponse
    user = get_current_user(request, db)
    body = await request.json()
    node_id = body.get("node_id")
    active = body.get("active", True)
    if not node_id:
        return JSONResponse({"error": "node_id is required"}, status_code=400)
    if not db.get(DOMNode, str(node_id)):
        return JSONResponse({"error": "Unknown capability"}, status_code=404)

    activation = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.dom_node_id == node_id)
        .first()
    )
    if activation:
        activation.active = active
    else:
        db.add(DOMActivation(
            project_id=project_id,
            dom_node_id=node_id,
            active=active,
            drill_down=False,
            driver="baseline",
        ))

    node = db.get(DOMNode, node_id)
    node_label = node.label_en if node else node_id
    status = "activated" if active else "deactivated"
    if user:
        log_action(db, user, status,
                   f"{status.capitalize()} capability '{node_label}'",
                   entity_type="activation", entity_id=node_id, project_id=project_id)

    db.commit()
    return JSONResponse({"ok": True, "node_id": node_id, "active": active})


@router.post("/projects/{project_id}/capabilities/{dom_node_id}/drilldown")
def toggle_drilldown(
    request: Request,
    project_id: int,
    dom_node_id: str,
    driver: str = Form("baseline"),
    driver_note: str = Form(""),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    activation = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.dom_node_id == dom_node_id)
        .first()
    )
    if activation:
        activation.drill_down = not activation.drill_down
        if activation.drill_down:
            activation.driver = driver
            activation.driver_note = driver_note

    node = db.get(DOMNode, dom_node_id)
    node_label = node.label_en if node else dom_node_id
    drill_status = "enabled" if (activation and activation.drill_down) else "disabled"
    if user:
        log_action(db, user, "updated",
                   f"L3 drill-down {drill_status} for '{node_label}' ({dom_node_id})",
                   entity_type="activation", entity_id=dom_node_id, project_id=project_id)

    db.commit()
    return RedirectResponse(url=f"/projects/{project_id}/capabilities", status_code=303)


# ──────────────────────────────────────────────
# Section detail API (JSON) for the ? button
# ──────────────────────────────────────────────

@router.get("/api/dom/{node_id}/sections", response_class=JSONResponse)
def get_node_sections(node_id: str, db: Session = Depends(get_db)):
    """
    Return the 15-section detail card for a DOM node (L2 or L3).
    Used by the ? info button across all views.
    """
    node = db.get(DOMNode, node_id)
    if not node:
        return JSONResponse({"error": "Node not found"}, status_code=404)

    # Get parent info
    parent = db.get(DOMNode, node.parent_id) if node.parent_id else None
    macro = None
    if parent and parent.parent_id:
        macro = db.get(DOMNode, parent.parent_id)
    elif parent and parent.level == "macro_process":
        macro = parent

    sections = (
        db.query(DOMSection)
        .filter(DOMSection.dom_node_id == node_id)
        .order_by(DOMSection.section_number)
        .all()
    )

    sections_data = []
    for sec in sections:
        items = (
            db.query(DOMSectionItem)
            .filter(DOMSectionItem.section_id == sec.id)
            .order_by(DOMSectionItem.item_order)
            .all()
        )
        items_data = []
        for item in items:
            item_dict = {
                "order": item.item_order,
                "text": item.item_text,
            }
            if item.tool_category:
                item_dict["tool_category"] = item.tool_category
            if item.tool_example:
                item_dict["tool_example"] = item.tool_example
            if item.kpi_target:
                item_dict["kpi_target"] = item.kpi_target
            if item.related_dimension:
                item_dict["dimension"] = item.related_dimension
            if item.ref_stakeholder:
                item_dict["ref_stakeholder"] = item.ref_stakeholder
            if item.ref_capability:
                item_dict["ref_capability"] = item.ref_capability
            items_data.append(item_dict)

        sections_data.append({
            "number": sec.section_number,
            "label": sec.section_label,
            "category": sec.section_category,
            "dimension": sec.primary_dimension,
            "items": items_data,
        })

    return {
        "node": {
            "id": node.id,
            "level": node.level,
            "label_en": node.label_en,
            "definition_en": node.definition_en,
            "primary_focus": node.primary_focus,
            "book_chapter": node.book_chapter,
        },
        "parent": {
            "id": parent.id,
            "label_en": parent.label_en,
        } if parent else None,
        "macro": {
            "id": macro.id,
            "label_en": macro.label_en,
        } if macro else None,
        "sections": sections_data,
    }
