"""
stakeholder_service — GAP-07 Stakeholder Extraction (v0.23)

Responsibilities:
    - extract_stakeholders_from_signal()  : AI extraction from a people-dimension signal
    - apply_stakeholder_extraction()      : upsert Stakeholder + link to signal
    - get_stakeholder_map()               : stakeholder map per DC anchor for a project
    - get_project_stakeholders()          : all stakeholders across project
    - link_stakeholder_manually()         : analyst manually links a stakeholder to a signal
    - get_signal_stakeholders()           : stakeholders for a given signal

Design:
    Stakeholders are stored in the unified `stakeholders` table (source='ai').
    The SignalStakeholderLink table bridges Signal ↔ Stakeholder for evidence tracking.

    Extraction is triggered post-validation of people-dimension signals.
    It is non-blocking: if the AI call fails, the signal remains validated
    and extraction can be retried manually from the UI.

    "Stakeholder" in STRADA means a named individual with a data-governance
    role (Data Owner, Steward, CDO, etc.) — not every person mentioned in
    a document, only those with a structural role in the Data Operating Model.
"""

import logging
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    Signal, Stakeholder, SignalStakeholderLink,
)

logger = logging.getLogger("strada.stakeholders")

# ── AI extraction ─────────────────────────────────────────────────────────────

_EXTRACTION_PROMPT = """\
You are a data governance analyst reading a signal extracted from a corporate document.

## Signal
Description: {description}
PPSD dimension: people
Raw excerpt: {excerpt}

## Task
Identify named individuals mentioned in this signal who hold a structural \
data-governance role. A structural role means they are accountable for, \
responsible for, consulted on, or informed about a Data Capability (e.g. \
Data Owner, Data Steward, Chief Data Officer, Data Product Manager, \
Data Quality Lead, Analytics Lead, etc.).

Do NOT include:
- Generic job titles without a named person (e.g. "the IT team", "management")
- Business stakeholders with no data role (e.g. "CFO approved the budget")
- Unnamed roles ("a data steward was appointed")

For each identified stakeholder return:
- "name": full name or title+name as appears in the excerpt (max 100 chars)
- "inferred_role": their data-governance role (max 50 chars, English)
- "confidence": 0.0–1.0

Return ONLY a JSON array. Empty array [] if no named data-role stakeholders found.
[{{"name": "...", "inferred_role": "...", "confidence": 0.9}}]
"""


def extract_stakeholders_from_signal(
    signal: Signal,
    api_key: str,
) -> list[dict]:
    """
    Call AI to extract named stakeholders from a people-dimension signal.

    Returns list of {name, inferred_role, confidence}.
    Returns [] on any error — caller should handle gracefully.
    """
    if signal.ppsd_dimension != "people":
        return []

    description = signal.description or ""
    excerpt = signal.raw_excerpt or ""

    prompt = _EXTRACTION_PROMPT.format(
        description=description[:600],
        excerpt=excerpt[:400],
    )

    try:
        from core.pipeline._anthropic import llm_call
        from core.ai_json import safe_parse_ai_json
        _payload = {
                        "max_tokens": 600,
            "messages":   [{"role": "user", "content": prompt}],
        }
        resp_body = llm_call(_payload, api_key=api_key, timeout=30.0)
        raw = resp_body.get("content", [{}])[0].get("text", "").strip()
        return _as_stakeholder_list(safe_parse_ai_json(raw))

    except Exception as e:
        logger.warning("Stakeholder extraction failed for signal %d: %s", signal.id, e)
        return []


def _as_stakeholder_list(parsed) -> list[dict]:
    """Accept the array the prompt asks for, and the shapes local models often return instead:
    an object wrapping the array ({"stakeholders": [...]}) or a single stakeholder object."""
    if isinstance(parsed, list):
        return [x for x in parsed if isinstance(x, dict)]
    if isinstance(parsed, dict):
        if "name" in parsed:
            return [parsed]
        for value in parsed.values():
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
    return []


def extract_stakeholders_in_background(signal_id: int, api_key: Optional[str]) -> None:
    """Run the stakeholder extraction of a validated people signal outside the HTTP request.

    The extraction is an LLM call (seconds with a cloud model, minutes with a local one); run in
    the request it held the validation — and, since the routes are async, every other request —
    until it returned. It now runs in a daemon thread with its own session, committed on its own."""
    if not api_key:
        return
    import threading

    def _run():
        from core.database import SessionLocal
        db = SessionLocal()
        try:
            sig = db.query(Signal).filter(Signal.id == signal_id).first()
            if sig is not None:
                try_extract_stakeholders(db, signal=sig, api_key=api_key)
                db.commit()
        except Exception as e:  # never surfaces: the signal is already validated
            db.rollback()
            logger.warning("Background stakeholder extraction failed for signal %d: %s", signal_id, e)
        finally:
            db.close()

    threading.Thread(target=_run, daemon=True, name=f"stakeholders-{signal_id}").start()


# ── Upsert + link ─────────────────────────────────────────────────────────────

def plausible_name(raw) -> Optional[str]:
    """The name cleaned, or None when the model returned something that is not a person's name: a sentence,
    a figure, a bare job title ("chef de quart") — local models do. A name has at most six words, no digit,
    no sentence punctuation, and at least one capitalised word."""
    name = " ".join(str(raw or "").split()).strip(" *•-–—\"'«»")
    if not name or len(name) > 80 or any(ch.isdigit() for ch in name) or any(ch in name for ch in ":;?!"):
        return None
    words = name.split()
    if len(words) > 6 or name.endswith("."):
        return None
    if not any(w[:1].isupper() for w in words if w[:1].isalpha()):
        return None
    return name


def apply_stakeholder_extraction(
    db: Session,
    *,
    signal: Signal,
    stakeholders: list[dict],
    source: str = "ai_extracted",
) -> list[dict]:
    """
    Upsert Stakeholder records (source='ai') and create SignalStakeholderLink.

    - Deduplicates by name (case-insensitive) within the project.
    - Returns list of created/found stakeholder dicts.
    """
    if not stakeholders:
        return []

    project_id = signal.project_id
    created = []

    for s in stakeholders:
        name = plausible_name(s.get("name"))
        if not name:
            if s.get("name"):
                logger.info("Stakeholder candidate %r from signal #%s is not a person's name — ignored",
                            str(s.get("name"))[:80], signal.id)
            continue
        role       = (s.get("inferred_role") or "").strip()[:100]
        confidence = float(s.get("confidence", 0.8))

        # Upsert Stakeholder — match by full_name, case-insensitive
        all_sk = (
            db.query(Stakeholder)
            .filter(Stakeholder.project_id == project_id)
            .all()
        )
        existing = next(
            (sk for sk in all_sk if sk.full_name.lower() == name.lower()), None
        )

        if not existing:
            existing = Stakeholder(
                project_id = project_id,
                full_name  = name,
                data_role  = role or "Other",
                source     = "ai",
                confidence = confidence,
                status     = "active",
            )
            db.add(existing)
            db.flush()
            logger.info(
                "Created stakeholder: '%s' (role: %s) for project %d",
                name, role, project_id,
            )
        else:
            # Update data_role if we have new role info and current is generic
            if role and existing.data_role in ("Other", "", None):
                existing.data_role = role
            # Update confidence to max seen
            if confidence > existing.confidence:
                existing.confidence = confidence
            db.flush()

        # Upsert SignalStakeholderLink
        link = (
            db.query(SignalStakeholderLink)
            .filter(
                SignalStakeholderLink.signal_id      == signal.id,
                SignalStakeholderLink.stakeholder_id == existing.id,
            )
            .first()
        )
        if not link:
            link = SignalStakeholderLink(
                project_id     = project_id,
                signal_id      = signal.id,
                stakeholder_id = existing.id,
                inferred_role  = role or None,
                confidence     = confidence,
                source         = source,
            )
            db.add(link)
            db.flush()

        created.append({
            "stakeholder_id": existing.id,
            "name":           existing.full_name,
            "inferred_role":  role,
            "confidence":     confidence,
        })

    return created


# ── Trigger — called from validate_signal ─────────────────────────────────────

def try_extract_stakeholders(
    db: Session,
    *,
    signal: Signal,
    api_key: Optional[str],
) -> int:
    """
    Attempt stakeholder extraction for a people-dimension signal.
    Non-blocking — logs warnings on failure, never raises.

    Returns count of stakeholders extracted (0 if skipped or failed).
    """
    if signal.ppsd_dimension != "people":
        return 0
    if not api_key:
        logger.debug("No API key — skipping stakeholder extraction for signal %d", signal.id)
        return 0
    if signal.status not in ("validated", "reformulated"):
        return 0

    proposals = extract_stakeholders_from_signal(signal, api_key)
    if not proposals:
        return 0

    created = apply_stakeholder_extraction(db, signal=signal, stakeholders=proposals)
    logger.info(
        "Extracted %d stakeholder(s) from signal #%d",
        len(created), signal.id,
    )
    return len(created)


# ── Query functions ───────────────────────────────────────────────────────────

def get_signal_stakeholders(
    db: Session,
    *,
    signal_id: int,
    project_id: int,
) -> list[dict]:
    """All stakeholders linked to a given signal."""
    links = (
        db.query(SignalStakeholderLink)
        .filter(
            SignalStakeholderLink.signal_id   == signal_id,
            SignalStakeholderLink.project_id  == project_id,
        )
        .all()
    )
    return [_link_to_dict(lk) for lk in links]


def get_project_stakeholders(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: Optional[str] = None,
) -> list[dict]:
    """
    All distinct stakeholders in a project, optionally filtered by DC anchor.

    Each stakeholder has: stakeholder_id, name, data_role, email, phone,
    inferred_roles[], signal_count, dc_anchors[], source.
    """
    q = (
        db.query(SignalStakeholderLink)
        .join(Signal, SignalStakeholderLink.signal_id == Signal.id)
        .filter(SignalStakeholderLink.project_id == project_id)
    )
    if dc_anchor_id:
        q = q.filter(Signal.dc_anchor_id == dc_anchor_id)

    links = q.all()

    aggregated: dict[int, dict] = {}
    for lk in links:
        sid = lk.stakeholder_id
        sk  = lk.stakeholder
        if sid not in aggregated:
            aggregated[sid] = {
                "stakeholder_id":  sid,
                "name":            sk.full_name if sk else str(sid),
                "data_role":       sk.data_role if sk else None,
                "email":           sk.email if sk else None,
                "phone":           sk.phone if sk else None,
                "inferred_roles":  set(),
                "signal_ids":      set(),
                "dc_anchors":      set(),
                "source":          lk.source,
            }
        if lk.inferred_role:
            aggregated[sid]["inferred_roles"].add(lk.inferred_role)
        aggregated[sid]["signal_ids"].add(lk.signal_id)
        sig = db.query(Signal).filter(Signal.id == lk.signal_id).first()
        if sig and sig.dc_anchor_id:
            aggregated[sid]["dc_anchors"].add(sig.dc_anchor_id)

    result = []
    for item in aggregated.values():
        result.append({
            "stakeholder_id":  item["stakeholder_id"],
            "name":            item["name"],
            "data_role":       item["data_role"],
            "email":           item["email"],
            "phone":           item["phone"],
            "inferred_roles":  sorted(item["inferred_roles"]),
            "signal_count":    len(item["signal_ids"]),
            "dc_anchors":      sorted(item["dc_anchors"]),
            "source":          item["source"],
        })

    result.sort(key=lambda x: -x["signal_count"])
    return result


def get_stakeholder_map(
    db: Session,
    *,
    project_id: int,
) -> list[dict]:
    """
    Stakeholder map grouped by DC anchor.

    Returns: [{dc_anchor_id, dc_name, stakeholders: [...]}]
    Sorted by stakeholder count descending.
    """
    from core.models import DOMNode

    links = (
        db.query(SignalStakeholderLink)
        .join(Signal, SignalStakeholderLink.signal_id == Signal.id)
        .filter(
            SignalStakeholderLink.project_id == project_id,
            Signal.dc_anchor_id.isnot(None),
        )
        .all()
    )

    by_dc: dict[str, dict] = {}
    for lk in links:
        sig = db.query(Signal).filter(Signal.id == lk.signal_id).first()
        if not sig or not sig.dc_anchor_id:
            continue
        dc_id = sig.dc_anchor_id

        if dc_id not in by_dc:
            dn = db.query(DOMNode).filter(DOMNode.id == dc_id).first()
            by_dc[dc_id] = {
                "dc_anchor_id":  dc_id,
                "dc_name":       dn.label_en if dn else dc_id,
                "_stakeholders": {},
            }

        sid = lk.stakeholder_id
        sk  = lk.stakeholder
        if sid not in by_dc[dc_id]["_stakeholders"]:
            by_dc[dc_id]["_stakeholders"][sid] = {
                "stakeholder_id":  sid,
                "name":            sk.full_name if sk else str(sid),
                "data_role":       sk.data_role if sk else None,
                "inferred_roles":  set(),
            }
        if lk.inferred_role:
            by_dc[dc_id]["_stakeholders"][sid]["inferred_roles"].add(lk.inferred_role)

    result = []
    for item in by_dc.values():
        stakeholders = [
            {
                "stakeholder_id":  s["stakeholder_id"],
                "name":            s["name"],
                "data_role":       s["data_role"],
                "inferred_roles":  sorted(s["inferred_roles"]),
            }
            for s in item["_stakeholders"].values()
        ]
        result.append({
            "dc_anchor_id": item["dc_anchor_id"],
            "dc_name":      item["dc_name"],
            "stakeholders": stakeholders,
        })

    result.sort(key=lambda x: -len(x["stakeholders"]))
    return result


def link_stakeholder_manually(
    db: Session,
    *,
    project_id: int,
    signal_id: int,
    stakeholder_id: int,
    inferred_role: Optional[str] = None,
) -> dict:
    """Analyst manually links an existing Stakeholder to a signal."""
    sk = db.query(Stakeholder).filter(
        Stakeholder.id         == stakeholder_id,
        Stakeholder.project_id == project_id,
    ).first()
    if not sk:
        raise ValueError(f"Stakeholder #{stakeholder_id} not found in project {project_id}")

    existing = (
        db.query(SignalStakeholderLink)
        .filter(
            SignalStakeholderLink.signal_id      == signal_id,
            SignalStakeholderLink.stakeholder_id == stakeholder_id,
        )
        .first()
    )
    if existing:
        if inferred_role:
            existing.inferred_role = inferred_role
        db.flush()
        return _link_to_dict(existing)

    link = SignalStakeholderLink(
        project_id     = project_id,
        signal_id      = signal_id,
        stakeholder_id = stakeholder_id,
        inferred_role  = inferred_role,
        confidence     = 1.0,
        source         = "analyst_manual",
    )
    db.add(link)
    db.flush()
    return _link_to_dict(link)


# ── Private helpers ───────────────────────────────────────────────────────────

def _link_to_dict(lk: SignalStakeholderLink) -> dict:
    sk = lk.stakeholder
    return {
        "id":             lk.id,
        "signal_id":      lk.signal_id,
        "stakeholder_id": lk.stakeholder_id,
        "name":           sk.full_name if sk else str(lk.stakeholder_id),
        "data_role":      sk.data_role if sk else None,
        "email":          sk.email if sk else None,
        "inferred_role":  lk.inferred_role,
        "confidence":     lk.confidence,
        "source":         lk.source,
        "created_at":     lk.created_at.isoformat() if lk.created_at else None,
    }
