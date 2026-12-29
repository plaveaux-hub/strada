"""
Glossary auto-translation service.

Translates GlossaryDefinition.definition into supported languages using the
Anthropic API. Translations are stored as normal GlossaryDefinition records
with auto_translated=True so the UI can distinguish them from human-authored
definitions.

Rules:
  - Only translates from a non-empty source definition
  - Skips terms that already have a definition in the target language
  - One API call per term (all missing languages in one request)
  - Preserves proper nouns, acronyms, and technical terms untranslated
  - source language defaults to EN (TRANSLATION_SOURCE_LANGUAGE)
"""
from core.errors import LLMBackendUnavailable
from core.timeutil import utcnow

import json
import logging

from sqlalchemy.orm import Session

from ..models import GlossaryTerm, GlossaryDefinition
from packages.core.config.languages import (
    SUPPORTED_LANGUAGES,
    LANGUAGE_NAMES,
    TRANSLATION_SOURCE_LANGUAGE,
)

logger = logging.getLogger("strada.translation")

# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

TRANSLATION_PROMPT = """\
You are a technical terminology translator for an enterprise data management glossary.

Term: "{term}"
Domain: {domain}
Term type: {term_type}

Source definition ({source_lang_name}):
\"\"\"{source_definition}\"\"\"

Translate the definition into the following languages: {target_lang_list}

Rules:
- Preserve the technical meaning exactly — do not simplify, paraphrase, or add information
- Keep proper nouns, acronyms, and technical abbreviations untranslated (DOM, DAMA, KPI, SKOS, etc.)
- If a concept has a well-established equivalent term in the target language, use it
- If no direct equivalent exists, use the English term followed by a brief clarification in parentheses
- Match the register and tone of the source definition (formal, precise, professional)
- Return ONLY valid JSON — no markdown fences, no preamble, no trailing text

Output format (keys are ISO 639-1 codes):
{{
  "fr": "translated definition text",
  "de": "translated definition text",
  ...
}}
"""


# ---------------------------------------------------------------------------
# Core translation function
# ---------------------------------------------------------------------------

def translate_term_definitions(
    db: Session,
    term: GlossaryTerm,
    *,
    target_langs: list[str],
    api_key: str,
    source_lang: str = TRANSLATION_SOURCE_LANGUAGE,
    updated_by: int,
) -> dict:
    """
    Translate a single term's definition into one or more target languages.

    Skips languages that already have a definition.
    Skips if the source definition is empty.

    Returns:
        {
            "translated": ["fr", "de"],   # languages actually translated
            "skipped":    ["nl"],          # already had a definition
            "errors":     {},              # {lang: error_msg}
        }
    """
    result = {"translated": [], "skipped": [], "errors": {}}

    # Find source definition
    source_def = next(
        (d for d in term.definitions if d.language == source_lang and d.definition.strip()),
        None,
    )
    if not source_def:
        # No source to translate from
        for lang in target_langs:
            result["errors"][lang] = f"No {source_lang.upper()} source definition"
        return result

    # Filter to languages that need translation
    existing_langs = {d.language for d in term.definitions}
    langs_to_translate = [
        lang for lang in target_langs
        if lang != source_lang and lang not in existing_langs
    ]

    if not langs_to_translate:
        result["skipped"] = list(target_langs)
        return result

    already_have = [lang for lang in target_langs if lang in existing_langs and lang != source_lang]
    result["skipped"] = already_have

    # Build prompt
    target_lang_list = ", ".join(
        f"{lang} ({LANGUAGE_NAMES.get(lang, lang)})"
        for lang in langs_to_translate
    )
    prompt = TRANSLATION_PROMPT.format(
        term=term.term,
        domain=term.domain or "General",
        term_type=term.term_type or "vocabulary",
        source_lang_name=LANGUAGE_NAMES.get(source_lang, source_lang),
        source_definition=source_def.definition.strip(),
        target_lang_list=target_lang_list,
    )

    try:
        from core.pipeline._anthropic import llm_call
        from core.ai_json import safe_parse_ai_json
        _payload = {
                        "max_tokens": 1500,
            "messages":   [{"role": "user", "content": prompt}],
        }
        resp_body = llm_call(_payload, api_key=api_key, timeout=45.0)
        raw = resp_body.get("content", [{}])[0].get("text", "").strip()
        translations = safe_parse_ai_json(raw, expect_type=dict)
        if translations is None:
            raise ValueError(f"Could not parse AI translation response: {raw[:200]}")

    except LLMBackendUnavailable as e:
        for lang in langs_to_translate:
            result["errors"][lang] = str(e)
        return result
    except Exception as e:
        err = f"API error: {str(e)[:80]}"
        for lang in langs_to_translate:
            result["errors"][lang] = err
        return result
    except (json.JSONDecodeError, KeyError) as e:
        err = f"Parse error: {e}"
        for lang in langs_to_translate:
            result["errors"][lang] = err
        return result
    except Exception as e:
        err = str(e)
        for lang in langs_to_translate:
            result["errors"][lang] = err
        return result

    # Persist translations
    now = utcnow()
    for lang in langs_to_translate:
        translated_text = translations.get(lang, "").strip()
        if not translated_text:
            result["errors"][lang] = "Empty translation returned"
            continue

        new_def = GlossaryDefinition(
            term_id=term.id,
            language=lang,
            definition=translated_text,
            source=f"Auto-translated from {source_lang.upper()} by AI",
            auto_translated=True,
            updated_by=updated_by,
            updated_at=now,
        )
        db.add(new_def)
        result["translated"].append(lang)

    term.updated_at = now
    return result


# ---------------------------------------------------------------------------
# Batch — translate entire project collection
# ---------------------------------------------------------------------------

def translate_collection(
    db: Session,
    *,
    project_id: int,
    target_langs: list[str],
    api_key: str,
    source_lang: str = TRANSLATION_SOURCE_LANGUAGE,
    updated_by: int,
    dry_run: bool = False,
) -> dict:
    """
    Translate all validated terms in the project's active glossary collection
    for the requested target languages.

    Only translates terms that have a non-empty source definition.
    Skips terms that already have a definition in a target language.

    Returns:
        {
            "terms_processed": int,
            "per_lang": {
                "fr": {"translated": int, "skipped": int, "errors": int},
                ...
            },
            "dry_run": bool,
            "preview": [...]   # only if dry_run=True
        }
    """
    from core.models import ProjectGlossaryDomain

    # Get active domains for this project (project_id=0 or None → all domains)
    domains = []
    if project_id:
        domain_rows = (
            db.query(ProjectGlossaryDomain.domain)
            .filter(ProjectGlossaryDomain.project_id == project_id)
            .all()
        )
        domains = [r[0] for r in domain_rows]

    # Validated terms with at least one definition
    # If no project domains are configured, translate the entire glossary
    terms_q = (
        db.query(GlossaryTerm)
        .filter(
            GlossaryTerm.status == "validated",
            GlossaryTerm.principal_term_id == None,  # exclude aliases
        )
    )
    if domains:
        terms_q = terms_q.filter(GlossaryTerm.domain.in_(domains))
    terms = terms_q.order_by(GlossaryTerm.domain, GlossaryTerm.term).all()

    # Filter to terms that have a source definition
    translatable = [
        t for t in terms
        if any(d.language == source_lang and d.definition.strip() for d in t.definitions)
    ]

    per_lang = {
        lang: {"translated": 0, "skipped": 0, "errors": 0}
        for lang in target_langs
    }

    if dry_run:
        preview = []
        for t in translatable:
            existing = {d.language for d in t.definitions}
            missing = [lang for lang in target_langs if lang not in existing]
            already = [lang for lang in target_langs if lang in existing and lang != source_lang]
            if missing:
                preview.append({
                    "term": t.term,
                    "domain": t.domain,
                    "to_translate": missing,
                    "already_have": already,
                })
            for lang in missing:
                per_lang[lang]["translated"] += 1
            for lang in already:
                per_lang[lang]["skipped"] += 1
        return {
            "terms_processed": len(translatable),
            "per_lang": per_lang,
            "dry_run": True,
            "preview": preview[:50],  # cap preview
        }

    # Live run
    for term in translatable:
        result = translate_term_definitions(
            db, term,
            target_langs=target_langs,
            api_key=api_key,
            source_lang=source_lang,
            updated_by=updated_by,
        )
        for lang in target_langs:
            if lang in result["translated"]:
                per_lang[lang]["translated"] += 1
            elif lang in result["skipped"]:
                per_lang[lang]["skipped"] += 1
            elif lang in result["errors"]:
                per_lang[lang]["errors"] += 1

    try:
        db.commit()
    except Exception as e:
        db.rollback()
        return {"error": "Translation failed — check API key and connectivity", "per_lang": per_lang, "dry_run": False}

    return {
        "terms_processed": len(translatable),
        "per_lang": per_lang,
        "dry_run": False,
    }


# ---------------------------------------------------------------------------
# Coverage stats — for UI progress bars
# ---------------------------------------------------------------------------

def get_translation_coverage(
    db: Session,
    *,
    project_id: int,
    source_lang: str = TRANSLATION_SOURCE_LANGUAGE,
) -> dict:
    """
    Return translation coverage per language for the project's collection.

    Returns:
        {
            "total_translatable": int,    # terms with a source definition
            "per_lang": {
                "en": {"count": 45, "pct": 100, "auto": 0, "human": 45},
                "fr": {"count": 30, "pct": 67, "auto": 28, "human": 2},
                ...
            }
        }
    """
    from core.models import ProjectGlossaryDomain

    domains = []
    if project_id:
        domain_rows = (
            db.query(ProjectGlossaryDomain.domain)
            .filter(ProjectGlossaryDomain.project_id == project_id)
            .all()
        )
        domains = [r[0] for r in domain_rows]

    terms_q = (
        db.query(GlossaryTerm)
        .filter(
            GlossaryTerm.status == "validated",
            GlossaryTerm.principal_term_id == None,
        )
    )
    if domains:
        terms_q = terms_q.filter(GlossaryTerm.domain.in_(domains))
    terms = terms_q.all()

    translatable = [
        t for t in terms
        if any(d.language == source_lang and d.definition.strip() for d in t.definitions)
    ]
    total = len(translatable)

    per_lang: dict = {}
    for lang in SUPPORTED_LANGUAGES:
        count = 0
        auto = 0
        human = 0
        for t in translatable:
            defn = next((d for d in t.definitions if d.language == lang), None)
            if defn:
                count += 1
                if defn.auto_translated:
                    auto += 1
                else:
                    human += 1
        per_lang[lang] = {
            "count": count,
            "pct": round(count / total * 100) if total > 0 else 0,
            "auto": auto,
            "human": human,
        }

    return {"total_translatable": total, "per_lang": per_lang}
