"""
Routes for the local-LLM tuning panel (admin only).

    GET  /api/v1/admin/llm-tuning?model=...            catalogue + values for that model (content varies by family)
    POST /api/v1/admin/llm-tuning                      save changes (model, JSON values; reset=1 clears the profile)
    GET  /api/v1/admin/llm-tuning/runtime              what Ollama has installed/loaded right now
    GET  /api/v1/admin/llm-tuning/recommendations      evidence-based suggestions for the model
    POST /api/v1/admin/llm-tuning/apply-recommendations  apply all (or some) suggestions
    POST /api/v1/admin/llm-tuning/warm                 load the model now with the saved options
    POST /api/v1/admin/llm-tuning/unload               unload a model from memory
    POST /api/v1/admin/llm-tuning/hardware             override VRAM/RAM used by the recommendations

POST uses the XHR convention of the settings page (``X-Requested-With: XMLHttpRequest``).
"""
import logging

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.auth import get_current_user
from core.database import get_db
from core.ai_json import safe_json_field

router = APIRouter(tags=["llm-tuning"])
logger = logging.getLogger("strada.llm.tuning")


def _admin_or_403(request: Request, db: Session):
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return None, JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    return current, None


def _model(db: Session, model: str) -> str:
    if model.strip():
        return model.strip()
    from core.models import get_setting
    return get_setting(db, "llm.ollama_model", "mistral")


def _svc():
    from packages.settings.services import llm_tuning_service as svc
    return svc


def _fail(exc: Exception, status: int = 400):
    return JSONResponse({"ok": False, "error": str(exc)[:200]}, status_code=status)


@router.get("/api/v1/admin/anthropic-models")
def anthropic_models(request: Request, db: Session = Depends(get_db)):
    """Models the configured API key can use. Sends nothing but the key."""
    _, denied = _admin_or_403(request, db)
    if denied:
        return denied
    from core.api_helpers import get_api_key
    from core.pipeline._anthropic import _get_backend_config, list_anthropic_models
    problem = _get_backend_config(db).get("problem")
    if problem:                                       # not even the key leaves while the engine is uncertain
        return _fail(ValueError(problem))
    try:
        return JSONResponse({"ok": True, "models": list_anthropic_models(get_api_key(db) or "")})
    except ValueError as exc:
        return _fail(exc)


@router.get("/api/v1/admin/llm-tuning")
def llm_tuning_catalogue(request: Request, model: str = "", db: Session = Depends(get_db)):
    current, denied = _admin_or_403(request, db)
    if denied:
        return denied
    svc, model = _svc(), _model(db, model)
    from core.models import get_setting
    data = svc.catalogue(db, model)
    data["global_profile"] = svc.stored_profile(db, svc.FALLBACK_PROFILE)
    data["hardware"] = {"vram_gb": get_setting(db, svc.HW_VRAM_KEY, ""), "ram_gb": get_setting(db, svc.HW_RAM_KEY, "")}
    from core.pipeline._anthropic import _get_backend_config
    data["active_backend"] = _get_backend_config(db)["backend"] or "—"
    return JSONResponse({"ok": True, **data})


@router.post("/api/v1/admin/llm-tuning")
def llm_tuning_save(request: Request, model: str = Form(""), values: str = Form("{}"), reset: str = Form(""),
                    db: Session = Depends(get_db)):
    current, denied = _admin_or_403(request, db)
    if denied:
        return denied
    svc = _svc()
    try:
        changes = safe_json_field(values, default={})
        if not isinstance(changes, dict):
            raise ValueError("values must be an object")
        result = svc.save(db, model=_model(db, model), changes=changes, user=current, reset=bool(reset))
    except ValueError as exc:
        return _fail(exc)
    except Exception as exc:                                  # noqa: BLE001
        logger.exception("llm tuning save failed")
        return _fail(exc, 500)
    return JSONResponse({"ok": True, **result})


@router.get("/api/v1/admin/llm-tuning/runtime")
def llm_tuning_runtime(request: Request, db: Session = Depends(get_db)):
    current, denied = _admin_or_403(request, db)
    if denied:
        return denied
    svc = _svc()
    url = svc.ollama_url(db)
    return JSONResponse({"ok": True, **svc.runtime(url), "observed": svc.observed_stats()})


@router.get("/api/v1/admin/llm-tuning/recommendations")
def llm_tuning_recommendations(request: Request, model: str = "", kv_type: str = "f16", db: Session = Depends(get_db)):
    current, denied = _admin_or_403(request, db)
    if denied:
        return denied
    svc = _svc()
    if kv_type not in ("f16", "q8_0", "q4_0"):
        kv_type = "f16"
    try:
        return JSONResponse({"ok": True, **svc.recommend(db, _model(db, model), kv_type=kv_type)})
    except Exception as exc:                                  # noqa: BLE001
        logger.exception("llm tuning recommendations failed")
        return _fail(exc, 500)


@router.post("/api/v1/admin/llm-tuning/apply-recommendations")
def llm_tuning_apply(request: Request, model: str = Form(""), keys: str = Form(""), db: Session = Depends(get_db)):
    current, denied = _admin_or_403(request, db)
    if denied:
        return denied
    svc = _svc()
    try:
        wanted = [k for k in keys.split(",") if k.strip()] or None
        return JSONResponse({"ok": True, **svc.apply_recommendations(db, model=_model(db, model), keys=wanted, user=current)})
    except ValueError as exc:
        return _fail(exc)
    except Exception as exc:                                  # noqa: BLE001
        logger.exception("llm tuning apply failed")
        return _fail(exc, 500)


@router.post("/api/v1/admin/llm-tuning/warm")
def llm_tuning_warm(request: Request, model: str = Form(""), db: Session = Depends(get_db)):
    current, denied = _admin_or_403(request, db)
    if denied:
        return denied
    svc = _svc()
    try:
        return JSONResponse({"ok": True, **svc.warm(db, model=_model(db, model), url=svc.ollama_url(db))})
    except Exception as exc:                                  # noqa: BLE001
        return _fail(exc, 502)


@router.post("/api/v1/admin/llm-tuning/unload")
def llm_tuning_unload(request: Request, model: str = Form(""), db: Session = Depends(get_db)):
    current, denied = _admin_or_403(request, db)
    if denied:
        return denied
    svc = _svc()
    try:
        return JSONResponse({"ok": True, **svc.unload(svc.ollama_url(db), _model(db, model))})
    except Exception as exc:                                  # noqa: BLE001
        return _fail(exc, 502)


@router.post("/api/v1/admin/llm-tuning/hardware")
def llm_tuning_hardware(request: Request, vram_gb: str = Form(""), ram_gb: str = Form(""), db: Session = Depends(get_db)):
    current, denied = _admin_or_403(request, db)
    if denied:
        return denied
    from core.models import set_setting
    svc = _svc()
    try:
        for key, raw in ((svc.HW_VRAM_KEY, vram_gb), (svc.HW_RAM_KEY, ram_gb)):
            raw = raw.strip()
            if raw and not (0 < float(raw) <= 2048):
                raise ValueError("Memory must be between 0 and 2048 GB.")
            set_setting(db, key, raw, current.id)
        db.commit()
    except ValueError as exc:
        return _fail(exc)
    return JSONResponse({"ok": True})
