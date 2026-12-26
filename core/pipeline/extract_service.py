"""
extract_service — Phase 1: Text extraction from all supported document formats.

Supported: PDF, DOCX/DOC, XLSX/XLS/CSV, PPTX/PPT, TXT/MD
"""

import re
import logging
from difflib import SequenceMatcher

from sqlalchemy.orm import Session

logger = logging.getLogger("strada.inference")


# ── Public API ────────────────────────────────────────────────────────────────

def extract_text(filepath: str, file_type: str) -> dict:
    """
    Extract text from a document file.

    Returns:
        {
            "text":  str,
            "pages": [{"page": int, "text": str, ...}],
            "error": str | None,
        }
    """
    file_type = file_type.lower().strip(".")
    try:
        if file_type == "pdf":
            return _extract_pdf(filepath)
        elif file_type in ("docx", "doc"):
            return _extract_docx(filepath)
        elif file_type in ("xlsx", "xls", "csv"):
            return _extract_spreadsheet(filepath, file_type)
        elif file_type in ("txt", "md", "text"):
            return _extract_text_file(filepath)
        elif file_type in ("pptx", "ppt"):
            return _extract_pptx(filepath)
        elif file_type in ("eml", "email"):
            from core.pipeline.eml_service import extract_eml
            return extract_eml(filepath)
        elif file_type in ("msg",):
            from core.pipeline.eml_service import extract_msg
            return extract_msg(filepath)
        else:
            return _extract_text_file(filepath)   # fallback
    except Exception as e:
        logger.warning("extract_text failed for %s: %s", filepath, e)
        return {"text": "", "pages": [], "error": "Text extraction failed — unsupported format or corrupted file"}


def compute_text_fingerprint(text: str, length: int = 2000) -> str:
    """Normalized fingerprint from the first N chars for similarity comparison."""
    normalized = re.sub(r"\s+", " ", text[:length].lower().strip())
    return normalized


def check_similarity(text_a: str, text_b: str, threshold: float = 0.85) -> dict:
    """
    Near-duplicate detection between two texts.

    Returns:
        {"is_duplicate": bool, "similarity": float}
    """
    fp_a = compute_text_fingerprint(text_a)
    fp_b = compute_text_fingerprint(text_b)
    ratio = SequenceMatcher(None, fp_a, fp_b).ratio()
    return {"is_duplicate": ratio >= threshold, "similarity": round(ratio, 3)}


def find_duplicates(
    db: Session,
    project_id: int,
    new_text: str,
    exclude_doc_id: int = None,
    threshold: float = 0.85,
) -> list:
    """
    Check if new_text is similar to any existing document in the project.
    Primary dedup is hash-based (done at upload); this is the text-similarity layer.

    Returns list of {"document_id", "filename", "title", "similarity"}.
    """
    from core.models import ProjectDocument

    existing_docs = (
        db.query(ProjectDocument)
        .filter(
            ProjectDocument.project_id == project_id,
            ProjectDocument.status != "error",
        )
        .all()
    )

    duplicates = []
    new_fp = compute_text_fingerprint(new_text)

    for doc in existing_docs:
        if exclude_doc_id and doc.id == exclude_doc_id:
            continue
        # Text similarity requires cached extracted text — hash-based is primary
        # This stub is preserved for future cached-extraction implementation
        if doc.file_hash:
            pass

    return duplicates


# ── Private extractors ────────────────────────────────────────────────────────

def _extract_pdf(filepath: str) -> dict:
    import fitz  # type: ignore
    doc = fitz.open(filepath)
    pages, full_text = [], []
    for i, page in enumerate(doc):
        text = page.get_text()
        pages.append({"page": i + 1, "text": text})
        full_text.append(text)
    doc.close()
    return {"text": "\n\n".join(full_text), "pages": pages, "error": None}


def _extract_docx(filepath: str) -> dict:
    from docx import Document  # type: ignore
    doc = Document(filepath)
    paragraphs, full_text = [], []
    for para in doc.paragraphs:
        if para.text.strip():
            paragraphs.append({"page": 1, "text": para.text})
            full_text.append(para.text)
    return {"text": "\n\n".join(full_text), "pages": paragraphs, "error": None}


def _extract_spreadsheet(filepath: str, file_type: str) -> dict:
    import pandas as pd  # type: ignore
    if file_type == "csv":
        df = pd.read_csv(filepath, dtype=str, nrows=500)
    else:
        df = pd.read_excel(filepath, dtype=str, nrows=500)
    text = df.fillna("").to_string(index=False)
    return {"text": text, "pages": [{"page": 1, "text": text}], "error": None}


def _extract_pptx(filepath: str) -> dict:
    """
    Extract text from PPTX with rich per-slide metadata.

    Each page dict contains:
        page          : slide number (1-based)
        text          : concatenated shape text
        speaker_notes : notes pane (primary signal source)
        shape_types   : list of MSO_SHAPE_TYPE names
    """
    try:
        from pptx import Presentation           # type: ignore
        from pptx.enum.shapes import MSO_SHAPE_TYPE  # type: ignore

        _SHAPE_TYPE_NAMES = {
            MSO_SHAPE_TYPE.AUTO_SHAPE: "auto_shape",
            MSO_SHAPE_TYPE.PICTURE:    "picture",
            MSO_SHAPE_TYPE.TABLE:      "table",
            MSO_SHAPE_TYPE.CHART:      "chart",
            MSO_SHAPE_TYPE.GROUP:      "group",
            MSO_SHAPE_TYPE.TEXT_BOX:   "text_box",
            MSO_SHAPE_TYPE.MEDIA:      "media",
        }

        prs = Presentation(filepath)
        pages = []

        for i, slide in enumerate(prs.slides):
            texts: list[str] = []
            shape_types_found: set[str] = set()

            for shape in slide.shapes:
                st = _SHAPE_TYPE_NAMES.get(shape.shape_type, f"type_{shape.shape_type}")
                shape_types_found.add(st)
                if hasattr(shape, "text") and shape.text.strip():
                    texts.append(shape.text.strip())

            page_text = "\n".join(texts)

            notes_text = ""
            try:
                ns = slide.notes_slide
                if ns and ns.notes_text_frame:
                    notes_text = ns.notes_text_frame.text.strip()
            except Exception as _e:
                logger.debug("PPTX slide notes extraction failed: %s", _e)

            if page_text.strip() or notes_text:
                pages.append({
                    "page":          i + 1,
                    "text":          page_text,
                    "speaker_notes": notes_text,
                    "shape_types":   sorted(shape_types_found),
                })

        full = "\n\n".join(p["text"] for p in pages if p["text"])
        return {"text": full, "pages": pages, "error": None}

    except ImportError:
        return {"text": "", "pages": [], "error": "python-pptx not installed"}


def _extract_text_file(filepath: str) -> dict:
    with open(filepath, "r", errors="replace") as f:
        text = f.read()
    return {"text": text, "pages": [{"page": 1, "text": text}], "error": None}
