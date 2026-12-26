from core.timeutil import utcnow
import os
import json
from core.ai_json import safe_json_field
import zipfile
import tempfile

from fastapi import Depends, Request, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.models import (
    get_project_upload_dir, Project, ProjectNode, DOMActivation, ProjectEdge,
)
from core.auth import (
    log_action,
)

from api.routes.projects_pkg._shared import router, logger, _require_user
from core.errors import internal_error_ref
from core.uploads import read_upload, BACKUP_LIMIT

# ── Archive / Export ZIP ──

@router.get("/{project_id}/export")
def export_project(request: Request, project_id: int, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Not found", status_code=404)

    tmp = tempfile.mkdtemp()
    zip_path = os.path.join(tmp, f"STRADA_{project.name.replace(' ','_')}_{utcnow().strftime('%Y%m%d')}.zip")

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        # Project metadata
        meta = {
            "name": project.name, "client": project.client,
            "description": project.description, "version_label": project.version_label,
            "owner_id": project.owner_id, "created_at": str(project.created_at),
            "exported_at": utcnow().isoformat(),
            "strada_version": __import__("packages.core", fromlist=["__version__"]).__version__,
        }
        zf.writestr("project.json", json.dumps(meta, indent=2))

        # Nodes
        nodes = db.query(ProjectNode).filter(ProjectNode.project_id == project_id).all()
        nodes_data = [{"id": n.id, "level": n.level, "name": n.name, "description": n.description,
                       "current_level": n.current_level, "current_note": n.current_note,
                       "target_level": n.target_level, "target_note": n.target_note,
                       "sort_order": n.sort_order, "parent_id": n.parent_id, "external_ref": n.external_ref}
                      for n in nodes]
        zf.writestr("nodes.json", json.dumps(nodes_data, indent=2))

        # Edges
        edges = db.query(ProjectEdge).filter(ProjectEdge.project_id == project_id).all()
        edges_data = [{"source_type": e.source_type, "source_id": e.source_id,
                       "target_type": e.target_type, "target_id": e.target_id,
                       "matrix_type": e.matrix_type, "impact": e.impact,
                       "impact_note": e.impact_note, "current_level": e.current_level,
                       "current_note": e.current_note,
                       "target_level": e.target_level,
                       "target_note": e.target_note, "fulfillment": e.fulfillment,
                       "fulfillment_note": e.fulfillment_note}
                      for e in edges]
        zf.writestr("edges.json", json.dumps(edges_data, indent=2))

        # Activations
        acts = db.query(DOMActivation).filter(DOMActivation.project_id == project_id).all()
        acts_data = [{"dom_node_id": a.dom_node_id, "active": a.active,
                      "drill_down": a.drill_down, "driver": a.driver} for a in acts]
        zf.writestr("activations.json", json.dumps(acts_data, indent=2))

        # ── Document Store ──
        from core.models import ProjectDocument, DocumentPassage, EvidenceLink, AnalysisRun

        docs = db.query(ProjectDocument).filter(ProjectDocument.project_id == project_id).all()
        docs_data = []
        for doc in docs:
            docs_data.append({
                "id": doc.id, "filename": doc.filename, "file_type": doc.file_type,
                "file_size": doc.file_size, "file_hash": doc.file_hash,
                "document_type": doc.document_type, "title": doc.title,
                "description": doc.description,
                "source_date": str(doc.source_date) if doc.source_date else None,
                "version_label": doc.version_label,
                "status": doc.status, "passage_count": doc.passage_count,
                "uploaded_at": str(doc.uploaded_at) if doc.uploaded_at else None,
            })

            # Include the physical file
            store_dir = get_project_upload_dir(db, project)
            phys_name = f"{doc.file_hash[:16]}_{doc.filename}" if doc.file_hash else doc.filename
            phys_path = os.path.join(store_dir, phys_name)
            if os.path.exists(phys_path):
                zf.write(phys_path, f"docstore/{phys_name}")

        zf.writestr("documents.json", json.dumps(docs_data, indent=2))

        # Passages
        doc_ids = [d.id for d in docs]
        if doc_ids:
            passages = db.query(DocumentPassage).filter(DocumentPassage.document_id.in_(doc_ids)).all()
            passages_data = [{
                "id": p.id, "document_id": p.document_id,
                "page_number": p.page_number, "section_title": p.section_title,
                "paragraph_index": p.paragraph_index,
                "content": p.content, "content_summary": p.content_summary,
                "language": p.language,
                "mentions_entities": p.mentions_entities, "keywords": p.keywords,
            } for p in passages]
            zf.writestr("passages.json", json.dumps(passages_data, indent=2))

            # Evidence links
            passage_ids = [p.id for p in passages]
            if passage_ids:
                links = db.query(EvidenceLink).filter(EvidenceLink.passage_id.in_(passage_ids)).all()
                links_data = [{
                    "passage_id": l.passage_id,
                    "entity_type": l.entity_type, "entity_id": l.entity_id,
                    "source": l.source, "confidence": l.confidence,
                    "relevance_note": l.relevance_note,
                    "analysis_run_id": l.analysis_run_id,
                } for l in links]
                zf.writestr("evidence_links.json", json.dumps(links_data, indent=2))

        # Analysis runs
        runs = db.query(AnalysisRun).filter(AnalysisRun.project_id == project_id).all()
        if runs:
            runs_data = [{
                "id": r.id, "run_number": r.run_number, "label": r.label,
                "description": r.description,
                "document_ids": r.document_ids, "document_count": r.document_count,
                "passage_count": r.passage_count, "matrix_type": r.matrix_type,
                "status": r.status,
                "evidence_links_created": r.evidence_links_created,
                "score_proposals_created": r.score_proposals_created,
                "created_at": str(r.created_at) if r.created_at else None,
                "completed_at": str(r.completed_at) if r.completed_at else None,
            } for r in runs]
            zf.writestr("analysis_runs.json", json.dumps(runs_data, indent=2))

        # ── Annotations ──────────────────────────────────────────────────────
        from core.models import WorkAnnotation
        annotations = (
            db.query(WorkAnnotation)
            .filter(WorkAnnotation.project_id == project_id)
            .order_by(WorkAnnotation.id)  # roots before replies
            .all()
        )
        if annotations:
            ann_data = [{
                "id":              a.id,
                "object_type":     a.object_type,
                "object_id":       a.object_id,
                "object_label":    a.object_label,
                "annotation_type": a.annotation_type,
                "body":            a.body,
                "author_id":       a.author_id,
                "parent_id":       a.parent_id,
                "resolved":        a.resolved,
                "resolved_by":     a.resolved_by,
                "resolved_at":     str(a.resolved_at) if a.resolved_at else None,
                "created_at":      str(a.created_at) if a.created_at else None,
                "llm_eligible":    a.llm_eligible,
                "llm_role":        a.llm_role,
                "llm_weight":      a.llm_weight,
            } for a in annotations]
            zf.writestr("annotations.json", json.dumps(ann_data, indent=2))

    if user:
        doc_count = len(docs) if docs else 0
        ann_count = len(annotations) if annotations else 0
        log_action(db, user, "created",
                   f"Exported project '{project.name}' as ZIP ({len(nodes_data)} nodes, {len(edges_data)} edges, {doc_count} documents, {ann_count} annotations)",
                   entity_type="project", entity_id=str(project_id), project_id=project_id)
        db.commit()

    return FileResponse(zip_path, filename=os.path.basename(zip_path), media_type="application/zip")


# ── Import ZIP ──

@router.post("/import-zip")
async def import_project_zip(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    user = _require_user(request, db)

    content = await read_upload(file, BACKUP_LIMIT)
    tmp_path = os.path.join(tempfile.gettempdir(), "strada_import.zip")
    with open(tmp_path, "wb") as f:
        f.write(content)

    try:
        with zipfile.ZipFile(tmp_path) as zf:
            meta = safe_json_field(zf.read("project.json"), default={}, expect_type=dict)
            nodes_data = safe_json_field(zf.read("nodes.json"), default=[], expect_type=list)
            edges_data = safe_json_field(zf.read("edges.json"), default=[], expect_type=list)
            acts_data = safe_json_field(zf.read("activations.json"), default=[], expect_type=list)

            # Optional: document store
            docs_data = safe_json_field(zf.read("documents.json"), default=[]) if "documents.json" in zf.namelist() else []
            passages_data = safe_json_field(zf.read("passages.json"), default=[]) if "passages.json" in zf.namelist() else []
            evidence_data = safe_json_field(zf.read("evidence_links.json"), default=[]) if "evidence_links.json" in zf.namelist() else []
            runs_data = safe_json_field(zf.read("analysis_runs.json"), default=[]) if "analysis_runs.json" in zf.namelist() else []
            ann_data = safe_json_field(zf.read("annotations.json"), default=[]) if "annotations.json" in zf.namelist() else []
            docstore_files = [n for n in zf.namelist() if n.startswith("docstore/")]
    except Exception as e:
        return HTMLResponse(f"Invalid ZIP: {internal_error_ref(e)}", status_code=400)

    # Create project
    project = Project(
        name=meta.get("name", "Imported") + " (imported)",
        client=meta.get("client", ""),
        description=meta.get("description", ""),
        version_label=meta.get("version_label", ""),
        owner_id=user.id if user else None,
    )
    db.add(project)
    db.flush()

    # Activations
    for a in acts_data:
        db.add(DOMActivation(
            project_id=project.id, dom_node_id=a["dom_node_id"],
            active=a.get("active", True), drill_down=a.get("drill_down", False),
            driver=a.get("driver", "baseline"),
        ))

    # Nodes (with ID mapping)
    node_map = {}
    for n in sorted(nodes_data, key=lambda x: x.get("id", 0)):
        new_node = ProjectNode(
            project_id=project.id, level=n["level"], name=n["name"],
            description=n.get("description"), sort_order=n.get("sort_order", 0),
            current_level=n.get("current_level"), current_note=n.get("current_note"),
            target_level=n.get("target_level"), target_note=n.get("target_note"),
            parent_id=node_map.get(n.get("parent_id")),
            external_ref=n.get("external_ref"),
        )
        db.add(new_node)
        db.flush()
        node_map[n["id"]] = new_node.id

    # Edges
    for e in edges_data:
        src_id = str(node_map.get(int(e["source_id"]), e["source_id"])) if e["source_type"] == "project_node" else e["source_id"]
        tgt_id = str(node_map.get(int(e["target_id"]), e["target_id"])) if e["target_type"] == "project_node" else e["target_id"]
        db.add(ProjectEdge(
            project_id=project.id,
            source_type=e["source_type"], source_id=src_id,
            target_type=e["target_type"], target_id=tgt_id,
            matrix_type=e["matrix_type"], impact=e.get("impact"),
            impact_note=e.get("impact_note"), current_level=e.get("current_level"),
            current_note=e.get("current_note"),
            target_level=e.get("target_level"),
            target_note=e.get("target_note"), fulfillment=e.get("fulfillment"),
            fulfillment_note=e.get("fulfillment_note"),
        ))

    # ── Restore Document Store ──
    from core.models import ProjectDocument, DocumentPassage, EvidenceLink, AnalysisRun

    doc_map = {}  # old_id → new_id
    if docs_data:
        # Extract physical files to docstore
        store_dir = get_project_upload_dir(db, project)
        os.makedirs(store_dir, exist_ok=True)

        with zipfile.ZipFile(tmp_path) as zf:
            for zname in docstore_files:
                fname = zname.split("/", 1)[1] if "/" in zname else zname
                if fname:
                    target = os.path.join(store_dir, fname)
                    with zf.open(zname) as src, open(target, "wb") as dst:
                        dst.write(src.read())

        for d in docs_data:
            doc = ProjectDocument(
                project_id=project.id,
                uploaded_by=user.id,
                filename=d["filename"],
                file_type=d.get("file_type"),
                file_size=d.get("file_size"),
                file_hash=d.get("file_hash"),
                document_type=d.get("document_type", "other"),
                title=d.get("title"),
                description=d.get("description"),
                version_label=d.get("version_label"),
                status=d.get("status", "uploaded"),
                passage_count=d.get("passage_count", 0),
            )
            db.add(doc)
            db.flush()
            doc_map[d["id"]] = doc.id
            from core import journal
            journal.record(db, project.id, "received", document_id=doc.id, channel="archive",
                           source_ref=d.get("filename"), content_hash=doc.file_hash, actor_id=user.id,
                           detail={"archived_document_id": d["id"]})

    # Passages
    passage_map = {}  # old_id → new_id
    for p in passages_data:
        new_doc_id = doc_map.get(p["document_id"])
        if not new_doc_id:
            continue
        passage = DocumentPassage(
            document_id=new_doc_id,
            page_number=p.get("page_number"),
            section_title=p.get("section_title"),
            paragraph_index=p.get("paragraph_index"),
            content=p["content"],
            content_summary=p.get("content_summary"),
            language=p.get("language", "en"),
            mentions_entities=p.get("mentions_entities"),
            keywords=p.get("keywords"),
        )
        db.add(passage)
        db.flush()
        passage_map[p["id"]] = passage.id

    # Analysis runs
    run_map = {}  # old_id → new_id
    for r in runs_data:
        run = AnalysisRun(
            project_id=project.id,
            launched_by=user.id,
            run_number=r.get("run_number", 1),
            label=r.get("label"),
            description=r.get("description"),
            document_count=r.get("document_count", 0),
            passage_count=r.get("passage_count", 0),
            matrix_type=r.get("matrix_type"),
            status=r.get("status", "completed"),
            evidence_links_created=r.get("evidence_links_created", 0),
            score_proposals_created=r.get("score_proposals_created", 0),
        )
        db.add(run)
        db.flush()
        run_map[r["id"]] = run.id

    # Evidence links
    for l in evidence_data:
        new_passage_id = passage_map.get(l["passage_id"])
        if not new_passage_id:
            continue
        # Remap entity_id if it's a project_node
        entity_id = l["entity_id"]
        if l["entity_type"] in ("business_target", "critical_capability", "business_process"):
            try:
                entity_id = str(node_map.get(int(entity_id), entity_id))
            except (ValueError, TypeError):
                pass
        db.add(EvidenceLink(
            passage_id=new_passage_id,
            entity_type=l["entity_type"],
            entity_id=entity_id,
            source=l.get("source", "ai_extracted"),
            confidence=l.get("confidence"),
            relevance_note=l.get("relevance_note"),
            analysis_run_id=run_map.get(l.get("analysis_run_id")),
        ))

    # ── Restore Annotations ───────────────────────────────────────────────────
    from core.models import WorkAnnotation
    ann_id_map: dict = {}  # old annotation id → new annotation id

    # NODE_TYPES whose object_id maps via node_map
    _NODE_OBJ_TYPES = {"business_target", "critical_capability", "business_process",
                        "realization", "roadmap", "node"}

    # Sort: roots first (parent_id is None), then replies — guarantees parent exists
    roots   = [a for a in ann_data if not a.get("parent_id")]
    replies = [a for a in ann_data if a.get("parent_id")]

    def _restore_annotation(a: dict, fallback_author: int) -> None:
        # Remap object_id for project nodes
        obj_id = a["object_id"]
        if a.get("object_type") in _NODE_OBJ_TYPES:
            try:
                obj_id = str(node_map.get(int(obj_id), obj_id))
            except (ValueError, TypeError):
                pass

        # Remap parent_id
        new_parent_id = ann_id_map.get(a["parent_id"]) if a.get("parent_id") else None

        ann = WorkAnnotation(
            project_id      = project.id,
            object_type     = a["object_type"],
            object_id       = obj_id,
            object_label    = a.get("object_label"),
            annotation_type = a.get("annotation_type", "note"),
            body            = a["body"],
            author_id       = fallback_author,   # always import under current user
            parent_id       = new_parent_id,
            resolved        = a.get("resolved", False),
            llm_eligible    = a.get("llm_eligible", False),
            llm_role        = a.get("llm_role"),
            llm_weight      = a.get("llm_weight"),
        )
        db.add(ann)
        db.flush()
        ann_id_map[a["id"]] = ann.id

    importer_id = user.id if user else 1
    for a in roots:
        _restore_annotation(a, importer_id)
    for a in replies:
        _restore_annotation(a, importer_id)

    doc_count = len(docs_data)
    ann_count = len(ann_data)
    if user:
        log_action(db, user, "created",
                   f"Imported project '{project.name}' from ZIP ({len(nodes_data)} nodes, {len(edges_data)} edges, {doc_count} documents, {ann_count} annotations)",
                   entity_type="project", entity_id=str(project.id), project_id=project.id)

    # Seed DOM glossary after import (FR-01-02)
    try:
        from packages.glossary.services.glossary_seed_service import seed_glossary_from_owl
        seed_glossary_from_owl(db, project.id)
    except Exception as _seed_e:
        logger.warning("glossary_seed: failed on ZIP import: %s", _seed_e)

    db.commit()
    os.remove(tmp_path)
    return RedirectResponse(url=f"/projects/{project.id}", status_code=303)


# ── Archive / Unarchive ──

@router.post("/{project_id}/archive")
def archive_project(request: Request, project_id: int, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    project = db.get(Project, project_id)
    if project:
        project.archived = not project.archived
        status = "archived" if project.archived else "unarchived"
        if user:
            log_action(db, user, "updated", f"{status.capitalize()} project '{project.name}'",
                       entity_type="project", entity_id=str(project_id), project_id=project_id)
        db.commit()
    return RedirectResponse(url="/projects/", status_code=303)


