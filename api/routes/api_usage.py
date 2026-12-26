"""
api_usage.py — Anthropic API usage stats endpoint.

GET  /api/v1/admin/api-usage        — read stats (all authenticated users)
POST /api/v1/admin/api-usage/reset  — reset counter (admin only)
"""

import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.auth import get_current_user
from core.errors import internal_error_ref

logger = logging.getLogger("strada.api_usage")

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


@router.get("/api-usage", response_class=JSONResponse)
def get_api_usage(request: Request, db: Session = Depends(get_db)):
    """
    Return Anthropic API usage since server startup (or last reset).
    Accessible to all authenticated users.
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)

    try:
        from core.pipeline._anthropic import USAGE
        return JSONResponse({"ok": True, **USAGE.snapshot()})
    except Exception as e:
        logger.warning("api_usage read failed: %s", e)
        return JSONResponse({"ok": False, "error": internal_error_ref(e)})


@router.post("/api-usage/reset", response_class=JSONResponse)
def reset_api_usage(request: Request, db: Session = Depends(get_db)):
    """
    Reset the API usage counter to zero and erase persisted value.
    Admin STRADA only.
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    if user.role != "admin":
        return JSONResponse({"ok": False, "error": "Forbidden — admin only"}, status_code=403)

    try:
        from core.pipeline._anthropic import USAGE
        from core.models import set_setting
        USAGE.reset()
        set_setting(db, "anthropic_usage_counter", "")
        db.commit()
        logger.info("api_usage: counter reset by user %s", user.username)
        return JSONResponse({"ok": True, "message": "Counter reset"})
    except Exception as e:
        logger.warning("api_usage reset failed: %s", e)
        return JSONResponse({"ok": False, "error": internal_error_ref(e)})
