"""
Excel/CSV import service with conflict detection.
"""
from core.timeutil import utcnow

import json
from typing import Dict, Any

from sqlalchemy.orm import Session
from sqlalchemy import func

from ..models import (
    GlossaryTerm, GlossaryDefinition, GlossaryImportBatch,
)
from .history_service import create_history_entry


def preview_import(content: bytes, filename: str) -> Dict[str, Any]:
    """
    Parse an uploaded file and return preview data.
    Returns: {columns, preview, row_count, suggested_mapping}
    """
    import pandas as pd
    import io

    filename_lower = filename.lower()
    if filename_lower.endswith(('.xlsx', '.xls')):
        df = pd.read_excel(io.BytesIO(content))
    elif filename_lower.endswith('.csv'):
        df = pd.read_csv(io.BytesIO(content))
    else:
        raise ValueError("Unsupported file type. Use .xlsx, .xls, or .csv")

    columns = list(df.columns)
    preview = df.head(10).fillna("").to_dict(orient="records")

    # Auto-detect column mappings
    suggested = {}
    MAPPING_HINTS = {
        "term": ["term"],
        "definition": ["definition", "description", "business", "biz"],
        "domain": ["domain", "category", "department"],
        "abbreviation": ["abbreviation", "acronym", "abbr"],
        "tags": ["tag"],
        "example": ["example"],
        "source": ["source", "reference"],
    }

    for col in columns:
        col_lower = col.lower()
        for field, keywords in MAPPING_HINTS.items():
            if field == "term" and "type" in col_lower:
                continue
            if any(kw in col_lower for kw in keywords):
                # Business/IT context take priority over generic definition
                if field not in suggested:
                    suggested[field] = col
                break

    return {
        "columns": columns,
        "preview": preview,
        "row_count": len(df),
        "suggested_mapping": suggested,
    }


def execute_import(
    db: Session,
    *,
    tenant_id: str,
    user_id: int,
    content: bytes,
    filename: str,
    column_mapping: Dict[str, str],
    language: str = "en",
    default_status: str = "draft",
    merge_mode: str = "skip",
    default_domain: str = None,
    default_owner_id: int = None,
    default_term_type: str = "vocabulary",
) -> GlossaryImportBatch:
    """
    Execute glossary import from file content.
    Returns the completed batch record.
    """
    import pandas as pd
    import io

    filename_lower = filename.lower()
    if filename_lower.endswith(('.xlsx', '.xls')):
        df = pd.read_excel(io.BytesIO(content))
    elif filename_lower.endswith('.csv'):
        df = pd.read_csv(io.BytesIO(content))
    else:
        raise ValueError("Unsupported file type")

    owner_id = default_owner_id or user_id

    batch = GlossaryImportBatch(
        tenant_id=tenant_id,
        user_id=user_id,
        filename=filename,
        file_type=filename_lower.rsplit('.', 1)[-1],
        column_mapping=json.dumps(column_mapping),
        total_rows=len(df),
        status="processing",
    )
    db.add(batch)
    db.flush()

    imported = 0
    updated = 0
    skipped = 0
    conflicts = []

    def _get_col(row, field):
        col = column_mapping.get(field, "")
        if not col:
            return ""
        return str(row.get(col, "")).strip()

    for idx, row in df.iterrows():
        term_val = _get_col(row, "term")
        if not term_val:
            skipped += 1
            continue

        file_domain = _get_col(row, "domain")
        term_domain = file_domain or (default_domain.strip() if default_domain else None)

        existing = db.query(GlossaryTerm).filter(
            GlossaryTerm.tenant_id == tenant_id,
            func.lower(GlossaryTerm.term) == term_val.lower(),
        ).first()

        if existing:
            if merge_mode == "skip":
                skipped += 1
                conflicts.append({"row": idx + 2, "term": term_val, "reason": "exists"})
                continue
            elif merge_mode == "update":
                if term_domain:
                    existing.domain = term_domain
                abbr = _get_col(row, "abbreviation")
                if abbr:
                    existing.abbreviation = abbr

                def_text = _get_col(row, "definition")
                
                
                if def_text:
                    def_obj = next((d for d in existing.definitions if d.language == language), None)
                    if def_obj:
                        def_obj.definition = def_text
                        
                        
                        def_obj.updated_by = user_id
                    else:
                        db.add(GlossaryDefinition(
                            term_id=existing.id, language=language,
                            definition=def_text,
                            
                            
                            updated_by=user_id,
                        ))
                updated += 1
                continue
            elif merge_mode == "create_alias":
                db.add(GlossaryTerm(
                    tenant_id=tenant_id, term=term_val,
                    principal_term_id=existing.id,
                    status=existing.status,
                    created_by=user_id,
                ))
                imported += 1
                continue

        # Create new term
        new_term = GlossaryTerm(
            tenant_id=tenant_id,
            term=term_val,
            term_type=default_term_type,
            abbreviation=_get_col(row, "abbreviation") or None,
            domain=term_domain,
            owner_id=owner_id,
            status=default_status,
            created_by=user_id,
        )
        tags_val = _get_col(row, "tags")
        if tags_val:
            tags_list = [t.strip() for t in tags_val.split(",") if t.strip()]
            new_term.tags = json.dumps(tags_list) if tags_list else None

        db.add(new_term)
        db.flush()

        def_text = _get_col(row, "definition")
        
        
        if def_text:
            db.add(GlossaryDefinition(
                term_id=new_term.id, language=language,
                definition=def_text,
                
                
                example=_get_col(row, "example") or None,
                source=_get_col(row, "source") or None,
                updated_by=user_id,
            ))

        create_history_entry(db, new_term, "created", user_id)
        imported += 1

    batch.imported_count = imported
    batch.updated_count = updated
    batch.skipped_count = skipped
    batch.conflict_count = len(conflicts)
    batch.conflicts = json.dumps(conflicts) if conflicts else None
    batch.status = "completed"
    batch.completed_at = utcnow()

    return batch
