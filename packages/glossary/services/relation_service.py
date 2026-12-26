"""
Semantic relation service (SKOS vocabulary).
"""
from core.timeutil import utcnow

from typing import Dict, List, Any, Optional
from sqlalchemy.orm import Session
from sqlalchemy import or_

from ..models import GlossaryTerm, GlossaryRelation, TermMention, ProjectGlossaryDomain


# ── Relation category mapping for graph visualization ──

RELATION_CATEGORIES = {
    "broader": "hierarchical",
    "narrower": "hierarchical",
    "part_of": "hierarchical",
    "has_part": "hierarchical",
    "synonym": "equivalence",
    "abbreviation_of": "equivalence",
    "has_abbreviation": "equivalence",
    "related": "associative",
    "defined_by": "associative",
    "defines": "associative",
    "uses": "usage",
    "used_in": "usage",
}

# Inverse relation pairs — used to infer reverse direction at query time
INVERSE_MAP = {
    "broader": "narrower",
    "narrower": "broader",
    "part_of": "has_part",
    "has_part": "part_of",
    "defined_by": "defines",
    "defines": "defined_by",
    "abbreviation_of": "has_abbreviation",
    "has_abbreviation": "abbreviation_of",
    "uses": "used_in",
    "used_in": "uses",
}


def add_relation(
    db: Session,
    source: GlossaryTerm,
    target: GlossaryTerm,
    *,
    relation_type: str,
    description: str = None,
    created_by: int,
    source_attr: str = "manual",
) -> GlossaryRelation:
    """
    Add a directed semantic relation between two terms.
    Raises ValueError on self-relation or duplicate.
    """
    if source.id == target.id:
        raise ValueError("Cannot create relation to self")

    existing = db.query(GlossaryRelation).filter(
        GlossaryRelation.source_term_id == source.id,
        GlossaryRelation.target_term_id == target.id,
        GlossaryRelation.relation_type == relation_type,
    ).first()
    if existing:
        raise ValueError("Relation already exists")

    rel = GlossaryRelation(
        source_term_id=source.id,
        target_term_id=target.id,
        relation_type=relation_type,
        description=description.strip() if description else None,
        created_by=created_by,
        source=source_attr,
    )
    db.add(rel)
    source.updated_at = utcnow()
    return rel


def remove_relation(db: Session, relation: GlossaryRelation) -> None:
    """Remove a semantic relation."""
    db.delete(relation)


def get_graph_data(
    db: Session,
    tenant_id: str,
    center_id: Optional[int] = None,
    depth: int = 2,
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Build graph data for D3.js force visualization.
    Returns {"nodes": [...], "links": [...]}.
    
    Infers inverse relations at query time (no storage of inverses).
    """
    nodes = []
    links = []
    seen = set()

    def traverse(term_id: int, current_depth: int):
        if term_id in seen or current_depth > depth:
            return
        term = db.query(GlossaryTerm).filter(
            GlossaryTerm.id == term_id,
            GlossaryTerm.tenant_id == tenant_id,
        ).first()
        if not term:
            return

        seen.add(term_id)
        nodes.append({
            "id": term_id,
            "term": term.term,
            "status": term.status,
            "domain": term.domain,
            "type": term.term_type,
        })

        for rel in db.query(GlossaryRelation).filter(
            GlossaryRelation.source_term_id == term_id
        ).all():
            links.append({
                "source": term_id,
                "target": rel.target_term_id,
                "type": rel.relation_type,
                "category": RELATION_CATEGORIES.get(rel.relation_type, "associative"),
                "source_type": rel.source or "manual",
                "confidence": rel.confidence,
                "needs_rescan": rel.needs_rescan or False,
            })
            traverse(rel.target_term_id, current_depth + 1)

        for rel in db.query(GlossaryRelation).filter(
            GlossaryRelation.target_term_id == term_id
        ).all():
            # Infer the inverse relation type
            inferred_type = INVERSE_MAP.get(rel.relation_type, rel.relation_type)
            links.append({
                "source": rel.source_term_id,
                "target": term_id,
                "type": rel.relation_type,
                "inferred_type": inferred_type,
                "category": RELATION_CATEGORIES.get(rel.relation_type, "associative"),
                "source_type": rel.source or "manual",
                "confidence": rel.confidence,
                "needs_rescan": rel.needs_rescan or False,
            })
            traverse(rel.source_term_id, current_depth + 1)

    if center_id:
        traverse(center_id, 0)
    else:
        for rel in db.query(GlossaryRelation).limit(500).all():
            traverse(rel.source_term_id, 0)
            traverse(rel.target_term_id, 0)

    return {"nodes": nodes, "links": links}


def get_project_graph_data(
    db: Session,
    *,
    tenant_id: str,
    project_id: int,
    center_term_id: Optional[int] = None,
    depth: int = 2,
    include_documents: bool = True,
    include_auto: bool = True,
    categories: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Build project-scoped graph data for enhanced D3.js visualization.
    
    Scopes to project's activated glossary domains and documents.
    Includes term nodes, document nodes, and categorized edges.
    
    Args:
        categories: filter to specific categories (e.g., ["hierarchical", "usage"]).
                    None = all categories.
    
    Returns: {"nodes": [...], "links": [...], "stats": {...}}
    """
    # Get project domains for collection boundary
    domains = (
        db.query(ProjectGlossaryDomain.domain)
        .filter(ProjectGlossaryDomain.project_id == project_id)
        .all()
    )
    domain_list = [d[0] for d in domains]
    if not domain_list:
        return {"nodes": [], "links": [], "stats": {"terms": 0, "documents": 0, "relations": 0}}

    # Get term IDs in scope (only terms from project's active domains)
    scope_terms = set(
        r[0] for r in db.query(GlossaryTerm.id).filter(
            GlossaryTerm.tenant_id == tenant_id,
            GlossaryTerm.domain.in_(domain_list),
            GlossaryTerm.status != "archived",
        ).all()
    )

    if not scope_terms:
        return {"nodes": [], "links": [], "stats": {"terms": 0, "documents": 0, "relations": 0}}

    nodes = []
    links = []
    seen_terms = set()
    seen_docs = set()

    def add_term_node(term_id: int) -> bool:
        if term_id in seen_terms or term_id not in scope_terms:
            return term_id in seen_terms
        term = db.get(GlossaryTerm, term_id)
        if not term:
            return False
        seen_terms.add(term_id)
        nodes.append({
            "id": f"term_{term_id}",
            "type": "term",
            "label": term.term,
            "status": term.status,
            "domain": term.domain,
            "term_type": term.term_type,
        })
        return True

    def traverse(term_id: int, current_depth: int):
        if current_depth > depth:
            return
        if not add_term_node(term_id):
            return

        # Outgoing relations
        for rel in db.query(GlossaryRelation).filter(
            GlossaryRelation.source_term_id == term_id
        ).all():
            cat = RELATION_CATEGORIES.get(rel.relation_type, "associative")
            if categories and cat not in categories:
                continue
            if not include_auto and rel.source != "manual":
                continue
            if rel.target_term_id not in scope_terms:
                continue

            links.append({
                "source": f"term_{term_id}",
                "target": f"term_{rel.target_term_id}",
                "relation_type": rel.relation_type,
                "category": cat,
                "source_type": rel.source or "manual",
                "confidence": rel.confidence,
                "needs_rescan": rel.needs_rescan or False,
            })
            if rel.target_term_id not in seen_terms:
                traverse(rel.target_term_id, current_depth + 1)

        # Incoming relations (with inferred inverse type)
        for rel in db.query(GlossaryRelation).filter(
            GlossaryRelation.target_term_id == term_id
        ).all():
            cat = RELATION_CATEGORIES.get(rel.relation_type, "associative")
            if categories and cat not in categories:
                continue
            if not include_auto and rel.source != "manual":
                continue
            if rel.source_term_id not in scope_terms:
                continue

            links.append({
                "source": f"term_{rel.source_term_id}",
                "target": f"term_{term_id}",
                "relation_type": rel.relation_type,
                "inferred_inverse": INVERSE_MAP.get(rel.relation_type),
                "category": cat,
                "source_type": rel.source or "manual",
                "confidence": rel.confidence,
                "needs_rescan": rel.needs_rescan or False,
            })
            if rel.source_term_id not in seen_terms:
                traverse(rel.source_term_id, current_depth + 1)

    # Start traversal
    if center_term_id:
        traverse(center_term_id, 0)
    else:
        # Get all terms with relations in scope
        related_ids = set()
        for rel in db.query(GlossaryRelation).filter(
            or_(
                GlossaryRelation.source_term_id.in_(scope_terms),
                GlossaryRelation.target_term_id.in_(scope_terms),
            )
        ).limit(500).all():
            related_ids.add(rel.source_term_id)
            related_ids.add(rel.target_term_id)
        for tid in related_ids:
            traverse(tid, 0)

    # Add document mention nodes
    if include_documents and center_term_id:
        from core.models import ProjectDocument, DocumentPassage

        mentions = (
            db.query(TermMention, DocumentPassage, ProjectDocument)
            .join(DocumentPassage, TermMention.passage_id == DocumentPassage.id)
            .join(ProjectDocument, DocumentPassage.document_id == ProjectDocument.id)
            .filter(
                TermMention.term_id == center_term_id,
                ProjectDocument.project_id == project_id,
            )
            .all()
        )

        for mention, passage, doc in mentions:
            doc_key = f"doc_{doc.id}"
            if doc_key not in seen_docs:
                seen_docs.add(doc_key)
                nodes.append({
                    "id": doc_key,
                    "type": "document",
                    "label": doc.title or doc.filename,
                    "document_type": doc.document_type,
                    "mention_count": 0,
                })

            # Increment mention count
            doc_node = next(n for n in nodes if n["id"] == doc_key)
            doc_node["mention_count"] += 1

            # Add evidence edge (dedup by doc)
            edge_key = (f"term_{center_term_id}", doc_key)
            if not any(
                (l["source"], l["target"]) == edge_key and l["category"] == "evidence"
                for l in links
            ):
                links.append({
                    "source": f"term_{center_term_id}",
                    "target": doc_key,
                    "relation_type": "mentioned_in",
                    "category": "evidence",
                    "source_type": "auto_document",
                    "confidence": mention.confidence,
                    "mention_count": 1,
                })
            else:
                edge = next(
                    l for l in links
                    if (l["source"], l["target"]) == edge_key and l["category"] == "evidence"
                )
                edge["mention_count"] = edge.get("mention_count", 0) + 1

    # Filter links: keep only those whose source AND target exist as nodes.
    # This prevents D3 "node not found" errors when a linked term is beyond
    # the depth limit or outside the domain boundary.
    node_ids = {n["id"] for n in nodes}
    links = [l for l in links if l["source"] in node_ids and l["target"] in node_ids]

    return {
        "nodes": nodes,
        "links": links,
        "stats": {
            "terms": len(seen_terms),
            "documents": len(seen_docs),
            "relations": len(links),
        },
    }
