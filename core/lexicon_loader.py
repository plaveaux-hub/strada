import logging
"""
Lexicon parser and database loader.
Supports DOCX and Excel (XLSX/XLS/CSV) import.
"""
import json
import os
from pathlib import Path


def parse_lexicon_docx(filepath: str) -> dict:
    """Parse a DOM Lexicon .docx file into vocabulary + acronyms."""
    from docx import Document
    doc = Document(filepath)
    all_paras = [p.text.strip() for p in doc.paragraphs if p.text.strip()]

    b_indices = [i for i, t in enumerate(all_paras) if t.startswith("B.")]
    vocab_end = b_indices[0] if b_indices else len(all_paras)

    vocabulary = []
    start = 2
    for t in all_paras[start:vocab_end]:
        lines = t.split("\n")
        term = lines[0].strip()
        biz = it = ""
        for line in lines[1:]:
            if line.startswith("Business:"):
                biz = line[len("Business:"):].strip()
            elif line.startswith("IT:"):
                it = line[len("IT:"):].strip()
        if term:
            definition = biz or it
            vocabulary.append({"term": term, "definition": definition})

    acronyms = []
    if b_indices:
        last_b = b_indices[-1]
        for t in all_paras[last_b + 1:]:
            for line in t.split("\n"):
                line = line.strip()
                if " – " in line:
                    parts = line.split(" – ", 1)
                    acronyms.append({"abbreviation": parts[0].strip(), "full_form": parts[1].strip()})

    return {"vocabulary": vocabulary, "acronyms": acronyms}


def parse_lexicon_excel(filepath: str) -> dict:
    """
    Parse a DOM Lexicon Excel file into vocabulary + acronyms.
    Auto-detects columns and sheet structure.
    """
    import pandas as pd

    ext = os.path.splitext(filepath)[1].lower()
    if ext == '.csv':
        sheets = {'Sheet1': pd.read_csv(filepath, dtype=str).fillna("")}
    else:
        xls = pd.ExcelFile(filepath)
        sheets = {}
        for name in xls.sheet_names:
            sheets[name] = pd.read_excel(xls, sheet_name=name, dtype=str).fillna("")

    vocabulary = []
    acronyms = []

    def _find_col(df, candidates):
        cols_lower = {c.lower().strip(): c for c in df.columns}
        for cand in candidates:
            if cand.lower() in cols_lower:
                return cols_lower[cand.lower()]
        for cand in candidates:
            for cl, co in cols_lower.items():
                if cand.lower() in cl:
                    return co
        return None

    def _extract_vocab(df):
        term_col = _find_col(df, ["term", "word", "vocabulary", "name", "concept"])
        def_col = _find_col(df, ["definition", "business definition", "business", "business def", "description"])
        if not term_col:
            term_col = df.columns[0] if len(df.columns) > 0 else None
        if not term_col:
            return []
        entries = []
        for _, row in df.iterrows():
            term = str(row.get(term_col, "")).strip()
            if not term:
                continue
            definition = str(row.get(def_col, "")).strip() if def_col else ""
            entries.append({"term": term, "definition": definition})
        return entries

    def _extract_acronyms(df):
        abbr_col = _find_col(df, ["abbreviation", "acronym", "short", "abbr", "code"])
        full_col = _find_col(df, ["full form", "full", "expansion", "meaning", "description", "long form"])
        if not abbr_col:
            abbr_col = df.columns[0] if len(df.columns) > 0 else None
        if not full_col:
            full_col = df.columns[1] if len(df.columns) > 1 else None
        if not abbr_col or not full_col:
            return []
        entries = []
        for _, row in df.iterrows():
            abbr = str(row.get(abbr_col, "")).strip()
            full = str(row.get(full_col, "")).strip()
            if abbr and full:
                entries.append({"abbreviation": abbr, "full_form": full})
        return entries

    sheet_names = list(sheets.keys())

    if len(sheet_names) >= 2:
        vocabulary = _extract_vocab(sheets[sheet_names[0]])
        acronyms = _extract_acronyms(sheets[sheet_names[1]])
    elif len(sheet_names) == 1:
        df = sheets[sheet_names[0]]
        type_col = _find_col(df, ["type", "entry_type", "category"])
        if type_col:
            vocab_df = df[df[type_col].str.lower().str.contains("vocab", na=False)]
            acro_df = df[df[type_col].str.lower().str.contains("acro|abbr", na=False)]
            vocabulary = _extract_vocab(vocab_df)
            acronyms = _extract_acronyms(acro_df)
        else:
            abbr_col = _find_col(df, ["abbreviation", "acronym", "short", "abbr"])
            if abbr_col:
                acronyms = _extract_acronyms(df)
            else:
                vocabulary = _extract_vocab(df)

    return {"vocabulary": vocabulary, "acronyms": acronyms}


def seed_lexicon(db, filepath: str = None):
    """Load lexicon from DOCX or bundled JSON into Glossary database."""
    from core.models import GlossaryTerm, GlossaryDefinition

    # Check if glossary already has entries
    if db.query(GlossaryTerm).count() > 0:
        return

    data = None
    if filepath and os.path.exists(filepath):
        try:
            data = parse_lexicon_docx(filepath)
        except Exception as _e:
            logging.getLogger(__name__).debug("lexicon_loader: docx parse failed: %s", _e)

    if data is None:
        json_path = Path(__file__).parent.parent / "data" / "lexicon.json"
        if json_path.exists():
            with open(json_path) as f:
                data = json.load(f)

    if not data:
        return

    count = 0
    
    # Import vocabulary as glossary terms
    for v in data.get("vocabulary", []):
        term = GlossaryTerm(
            term=v["term"],
            term_type="vocabulary",
            domain="DOM",
            status="validated",
        )
        db.add(term)
        db.flush()
        
        # Add definition
        def_text = v.get("definition", "")
        if def_text:
            definition = GlossaryDefinition(
                term_id=term.id,
                language="en",
                definition=def_text,
            )
            db.add(definition)
        count += 1

    # Import acronyms as glossary terms
    for a in data.get("acronyms", []):
        term = GlossaryTerm(
            term=a["full_form"],
            term_type="acronym",
            abbreviation=a["abbreviation"],
            domain="DOM",
            status="validated",
        )
        db.add(term)
        db.flush()
        
        # Add definition (the full form is the definition for acronyms)
        definition = GlossaryDefinition(
            term_id=term.id,
            language="en",
            definition=a["full_form"],
        )
        db.add(definition)
        count += 1

    try:
        db.commit()
        logging.getLogger("strada.lexicon").info("Glossary loaded: %d entries", count)
    except Exception as e:
        db.rollback()
        logging.getLogger("strada.lexicon").error("Glossary load error: %s", e)
