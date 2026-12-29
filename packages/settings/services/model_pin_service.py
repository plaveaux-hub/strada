"""
packages/settings/services/model_pin_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Per-project model pinning.

Principle
---------
The models a project runs on are chosen BEFORE any parsing / embedding / inference and
must not change afterwards: every passage, vector and signal the project holds was
produced by them. To use other models, create a new project and start over.

What is pinned (the first time a project is processed)
------------------------------------------------------
* **Embedding model** — strict. Vectors from different models are not comparable, so
  there is no unlock: the pin is permanent once the project holds data.
* **LLM** (backend + model id) — locked, but an administrator can explicitly re-pin it
  (model withdrawn, server down, ...). Every re-pin is kept in the pin's history and
  written to the audit log.

The global settings (``rag.embedding_model``, ``llm.*``) keep their meaning as the
defaults for NEW projects. A pinned project ignores later changes of the embedding
default; for the LLM, work on a pinned project is refused while the global LLM differs
from the pinned one (see :func:`guard`).

A project that holds no data yet ("pristine") is never bound: its pin is simply
refreshed from the current defaults, so a failed first attempt does not lock anything.

Storage: AppSetting ``project.model_pin.{project_id}`` (JSON), tenant ``default`` — no
schema migration needed.

Public API
----------
  ModelPinMismatch
  get_pin(db, project_id)                  → dict | None
  is_pristine(db, project_id)              → bool
  current_llm(db)                          → {"backend", "model"}
  ensure_pin(db, project_id)               → dict       (idempotent)
  pin_processed_projects(db)               → int        (call before changing a default)
  effective_embedding_model(project_id)    → str        (pin, else global default)
  guard(db, project_id)                    → dict       (raises ModelPinMismatch)
  unlock_llm(db, project_id, ...)          → dict       (admin re-pin of the LLM)
  describe_all(db)                         → list[dict]
  delete_pin(db, project_id)
"""
from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Optional
from core.ai_json import JSON_INVALID, safe_json_field

logger = logging.getLogger("strada.settings.model_pin")

_TENANT = "default"
_KEY = "project.model_pin.{project_id}"
_HISTORY_MAX = 20


class ModelPinMismatch(RuntimeError):
    """Raised when a pinned project would run on a different LLM than the one it is pinned to."""

    def __init__(self, project_id: int, pinned: dict, current: dict):
        self.project_id = project_id
        self.pinned = pinned
        self.current = current
        super().__init__(
            f"Project {project_id} is pinned to LLM {_label(pinned)}, but the active LLM is "
            f"{_label(current)}. Restore the pinned LLM in Settings, create a new project to "
            f"use the new one, or ask an administrator to unlock the project's LLM."
        )


def _label(llm: dict) -> str:
    return f"{llm.get('backend', '?')}:{llm.get('model', '?')}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _key(project_id: int) -> str:
    return _KEY.format(project_id=int(project_id))


@contextmanager
def _own_session():
    """Short-lived session: pin bookkeeping never commits (or loses) a caller's transaction."""
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ── Reading ───────────────────────────────────────────────────────────────────

def _load(db, project_id: int) -> Optional[dict]:
    from packages.settings.services.settings_service import get_setting
    raw = get_setting(db, tenant_id=_TENANT, key=_key(project_id), default="")
    if not raw:
        return None
    pin = safe_json_field(raw, default=JSON_INVALID)
    return pin if isinstance(pin, dict) and pin.get("embedding_model") else None


def get_pin(db, project_id: int) -> Optional[dict]:
    """The stored pin of a project, or None when it has never been processed."""
    return _load(db, project_id)


def current_llm(db) -> dict:
    """Identity of the LLM the application would use right now; both values are "" when STRADA is not sure."""
    from core.pipeline._anthropic import _get_backend_config, active_model
    cfg = _get_backend_config(db)
    return {"backend": cfg.get("backend") or "", "model": active_model(cfg)}


def _global_embedding_model(db) -> str:
    from packages.settings.services.embedding_service import get_active_model_id
    return get_active_model_id(db, tenant_id=_TENANT)


def is_pristine(db, project_id: int) -> bool:
    """True while the project holds no parsed passage and no tracked index."""
    from core.models import DocumentPassage, ProjectDocument
    has_passage = (
        db.query(DocumentPassage.id)
        .join(ProjectDocument, ProjectDocument.id == DocumentPassage.document_id)
        .filter(ProjectDocument.project_id == project_id)
        .first()
    )
    if has_passage:
        return False
    return not _indexed_model(db, project_id)


def _indexed_model(db, project_id: int) -> Optional[str]:
    """Model an existing, tracked index of the project was built with (None if none)."""
    try:
        from packages.documents.services import rag_index_service as ris
        for index_type in ("glossary", "dc"):
            meta = ris.load_meta(db, project_id, index_type)
            model = ((meta or {}).get("fingerprint") or {}).get("model_id")
            if model:
                return model
    except Exception as exc:    # bookkeeping must never break processing
        logger.debug("model_pin: index meta lookup failed: %s", exc)
    return None


# ── Pinning ───────────────────────────────────────────────────────────────────

def _save(db, project_id: int, pin: dict) -> None:
    from packages.settings.services.settings_service import set_setting
    set_setting(
        db,
        tenant_id=_TENANT,
        key=_key(project_id),
        value=json.dumps(pin, separators=(",", ":")),
        category="integration",
        description="Models this project is pinned to (embedding model, LLM).",
    )


def ensure_pin(db, project_id: int) -> dict:
    """
    Make sure the project has a pin and return it. Idempotent.

    * No pin yet → pin the current defaults. For a project that already holds an index
      (built before pinning existed) the embedding model is taken from that index, not
      from the global default, so the pin matches the vectors that really exist.
    * Pin present, project still pristine → refresh it from the current defaults.
    * Pin present, project holds data → returned untouched.
    * AI engine uncertain → the LLM stays unpinned (None) and is pinned once an engine is chosen.
    """
    pin = _load(db, project_id)
    current = current_llm(db)
    llm = current if current["backend"] else None
    if pin is not None and not is_pristine(db, project_id):
        if pin.get("llm") or llm is None:
            return pin
        embedding = pin["embedding_model"]
    else:
        embedding = _indexed_model(db, project_id) or _global_embedding_model(db)
    if pin is not None and pin.get("embedding_model") == embedding and pin.get("llm") == llm:
        return pin

    new_pin = {
        "embedding_model": embedding,
        "llm": llm,
        "pinned_at": _now_iso(),
        "llm_history": (pin or {}).get("llm_history", []),
    }
    with _own_session() as own:
        _save(own, project_id, new_pin)
        own.commit()
    logger.info("model_pin: project %s pinned to embedding=%s llm=%s",
                project_id, embedding, _label(llm or {}))
    return new_pin


def pin_processed_projects(db) -> int:
    """
    Pin every project that already holds data but has no pin yet (projects processed
    before pinning existed). Call this BEFORE a global default is changed, so those
    projects keep the models they were really built with. Returns how many were pinned.
    """
    from core.models import Project
    pinned = 0
    for project in db.query(Project).all():
        if _load(db, project.id) is None and not is_pristine(db, project.id):
            ensure_pin(db, project.id)
            pinned += 1
    return pinned


def effective_embedding_model(project_id: int) -> str:
    """Embedding model a project must use: its pin, else the global default."""
    from packages.settings.services.embedding_service import DEFAULT_MODEL_ID
    try:
        with _own_session() as db:
            pin = _load(db, project_id)
            if pin:
                return pin["embedding_model"]
            return _global_embedding_model(db)
    except Exception:
        return DEFAULT_MODEL_ID


def guard(db, project_id: int) -> dict:
    """
    Entry-point check for any work that parses, embeds or infers for a project.

    Pins the project on first use and raises :class:`ModelPinMismatch` when the active
    LLM differs from the pinned one. Infrastructure failures of the pin bookkeeping itself
    are logged and never block processing. When the AI engine is uncertain there is nothing to compare: parsing and
    embedding stay possible, and every LLM call is refused by the dispatcher.
    """
    try:
        pin = ensure_pin(db, project_id)
        current = current_llm(db)
    except Exception as exc:
        logger.warning("model_pin: guard skipped for project %s: %s", project_id, exc)
        return {}
    if current["backend"] and pin.get("llm") != current:
        raise ModelPinMismatch(project_id, pin["llm"], current)
    return pin


# ── Administrative unlock (LLM only) ──────────────────────────────────────────

def unlock_llm(db, project_id: int, *, user=None, reason: str = "") -> dict:
    """
    Re-pin the project's LLM to the one that is active now. The embedding model is
    never touched. The previous LLM is appended to the pin's history.
    """
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("A reason is required to unlock a project's LLM.")
    pin = _load(db, project_id)
    if pin is None:
        raise LookupError("This project has not been processed yet: nothing is pinned.")

    current = current_llm(db)
    if not current["backend"]:
        from core.pipeline._anthropic import _get_backend_config
        raise ValueError(_get_backend_config(db).get("problem") or "No AI engine is chosen.")
    if pin.get("llm") == current:
        return pin
    before = pin.get("llm") or {}

    history = list(pin.get("llm_history", []))
    history.append({
        "backend": before.get("backend"),
        "model": before.get("model"),
        "replaced_at": _now_iso(),
        "replaced_by": getattr(user, "email", None) or getattr(user, "username", None),
        "reason": reason[:500],
    })
    new_pin = {**pin, "llm": current, "llm_history": history[-_HISTORY_MAX:]}
    _save(db, project_id, new_pin)

    if user is not None:
        from core.auth import log_action
        log_action(
            db, user, "updated",
            f"Unlocked LLM of project {project_id}: {_label(before)} → {_label(current)} ({reason[:200]})",
            entity_type="project", entity_id=str(project_id), project_id=project_id,
        )
    return new_pin


# ── Overview / cleanup ────────────────────────────────────────────────────────

def describe_all(db) -> list[dict]:
    """One row per project: its pin (or None), and whether the active LLM matches it."""
    from core.models import Project
    current = current_llm(db)
    rows = []
    for project in db.query(Project).order_by(Project.id).all():
        pin = _load(db, project.id)
        rows.append({
            "project_id": project.id,
            "name": project.name,
            "pinned": pin is not None,
            "locked": pin is not None and not is_pristine(db, project.id),
            "embedding_model": (pin or {}).get("embedding_model"),
            "llm": (pin or {}).get("llm"),
            "pinned_at": (pin or {}).get("pinned_at"),
            "llm_matches": not (pin or {}).get("llm") or pin["llm"] == current,
            "llm_history": (pin or {}).get("llm_history", []),
        })
    return rows


def delete_pin(db, project_id: int) -> None:
    from packages.settings.services.settings_service import delete_setting
    delete_setting(db, tenant_id=_TENANT, key=_key(project_id))
