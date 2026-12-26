"""
/api/v1/settings — REST API endpoints

Follows STRADA API conventions:
- Envelope: { data, meta, links }
- Single item: { data: {...} }
- Errors: { error: { code, message, details } }
"""


from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from packages.core.auth.api_deps import require_api_user

from ..services import settings_service, system_service, profile_service
from .schemas import SettingUpsert, ProfileUpdate, PasswordChange


router = APIRouter(prefix="/api/v1/settings", tags=["settings-api"])

# Default tenant during migration
DEFAULT_TENANT = "default"


def _get_db():
    """Get database session — uses packages.core.StorageProvider when available."""
    try:
        from packages.core.database.provider import get_storage
        storage = get_storage()          # the shared provider: one engine for the whole process
        with storage.get_session() as db:
            yield db
    except ImportError:
        from core.database import SessionLocal
        db = SessionLocal()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()


def _error(code: str, message: str, status: int = 400, details: dict = None):
    return JSONResponse(
        {"error": {"code": code, "message": message, "details": details or {}}},
        status_code=status,
    )


def _get_current_user(request: Request, db: Session):
    """Resolve the current user from the session cookie."""
    from core.auth import get_current_user
    return get_current_user(request, db)


def _require_admin(request: Request, db: Session):
    """Return user if admin, or None."""
    user = _get_current_user(request, db)
    if not user or user.role != "admin":
        return None
    return user


# ══════════════════════════════════════════════
# App Settings (admin only)
# ══════════════════════════════════════════════

@router.get("")
async def list_settings(
    request: Request,
    category: str = "",
    db: Session = Depends(_get_db),
):
    """List all application settings (admin only)."""
    user = _require_admin(request, db)
    if not user:
        return _error("UNAUTHORIZED", "Admin access required", 403)

    tenant_id = DEFAULT_TENANT
    cat = category if category else None

    items = settings_service.list_settings(
        db, tenant_id=tenant_id, category=cat, mask_secrets=True,
    )

    return {
        "data": items,
        "meta": {"total": len(items)},
    }


@router.get("/key/{key}")
async def get_setting(
    request: Request,
    key: str,
    db: Session = Depends(_get_db),
):
    """Get a single setting by key (admin only)."""
    user = _require_admin(request, db)
    if not user:
        return _error("UNAUTHORIZED", "Admin access required", 403)

    detail = settings_service.get_setting_detail(
        db, tenant_id=DEFAULT_TENANT, key=key,
    )
    if not detail:
        return _error("SETTING_NOT_FOUND", f"Setting '{key}' not found", 404)

    return {"data": detail}


@router.put("/key/{key}")
async def set_setting(
    request: Request,
    key: str,
    body: SettingUpsert,
    db: Session = Depends(_get_db),
    current_user = Depends(require_api_user),
):
    """Set a setting value (admin only). Creates if not exists."""
    user = _require_admin(request, db)
    if not user:
        return _error("UNAUTHORIZED", "Admin access required", 403)

    from core.auth import log_action
    setting = settings_service.set_setting(
        db,
        tenant_id=DEFAULT_TENANT,
        key=key,
        value=str(body.value),
        category=body.category,
        description=body.description,
        updated_by=user.id,
    )

    log_action(db, user, "updated", f"Updated setting '{key}'",
               entity_type="settings", entity_id=key)
    db.commit()

    return {"data": setting.to_dict(mask_secrets=True)}


@router.delete("/key/{key}")
async def delete_setting(
    request: Request,
    key: str,
    db: Session = Depends(_get_db),
    current_user = Depends(require_api_user),
):
    """Delete a setting (admin only)."""
    user = _require_admin(request, db)
    if not user:
        return _error("UNAUTHORIZED", "Admin access required", 403)

    deleted = settings_service.delete_setting(
        db, tenant_id=DEFAULT_TENANT, key=key,
    )
    if not deleted:
        return _error("SETTING_NOT_FOUND", f"Setting '{key}' not found", 404)

    from core.auth import log_action
    log_action(db, user, "deleted", f"Deleted setting '{key}'",
               entity_type="settings", entity_id=key)
    db.commit()

    return {"data": {"key": key, "deleted": True}}


# ══════════════════════════════════════════════
# System Info & Module Registry
# ══════════════════════════════════════════════

@router.get("/system/info")
async def system_info(
    request: Request,
    db: Session = Depends(_get_db),
):
    """Get system overview: version, platform, stats."""
    user = _get_current_user(request, db)
    if not user:
        return _error("UNAUTHORIZED", "Authentication required", 401)

    info = system_service.get_system_info(db)
    return {"data": info}


@router.get("/system/modules")
async def module_registry(
    request: Request,
    db: Session = Depends(_get_db),
):
    """Get module registry with endpoint counts."""
    user = _get_current_user(request, db)
    if not user:
        return _error("UNAUTHORIZED", "Authentication required", 401)

    modules = system_service.get_module_registry()
    total_endpoints = system_service.get_total_endpoints()

    return {
        "data": modules,
        "meta": {
            "module_count": len(modules),
            "total_endpoints": total_endpoints,
        },
    }


@router.get("/about")
async def about(request: Request, db: Session = Depends(_get_db)):
    """Get about / description information."""
    # Public endpoint — no auth required
    info = system_service.get_about_info()
    return {"data": info}


# ══════════════════════════════════════════════
# Profile (current user)
# ══════════════════════════════════════════════

@router.get("/profile")
async def get_profile(
    request: Request,
    db: Session = Depends(_get_db),
):
    """Get current user's profile."""
    user = _get_current_user(request, db)
    if not user:
        return _error("UNAUTHORIZED", "Authentication required", 401)

    data = profile_service.get_profile(user)
    return {"data": data}


@router.patch("/profile")
async def update_profile(
    request: Request,
    body: ProfileUpdate,
    db: Session = Depends(_get_db),
):
    """Update current user's profile settings."""
    user = _get_current_user(request, db)
    if not user:
        return _error("UNAUTHORIZED", "Authentication required", 401)

    changes = profile_service.update_profile(
        db,
        user=user,
        display_name=body.display_name,
        default_language=body.default_language,
        theme=body.theme,
    )

    if changes:
        from core.auth import log_action
        change_desc = ", ".join(f"{f}: '{o}' → '{n}'" for f, o, n in changes)
        log_action(db, user, "updated", f"Updated profile: {change_desc}",
                   entity_type="user", entity_id=str(user.id))
        db.commit()

    return {
        "data": profile_service.get_profile(user),
        "changes": [{"field": f, "old": o, "new": n} for f, o, n in changes],
    }


@router.post("/profile/password")
async def change_password(
    request: Request,
    body: PasswordChange,
    db: Session = Depends(_get_db),
):
    """Change the current user's password."""
    user = _get_current_user(request, db)
    if not user:
        return _error("UNAUTHORIZED", "Authentication required", 401)

    result = profile_service.change_password(
        db, user=user, current_password=body.current_password, new_password=body.new_password,
    )

    if not result["ok"]:
        error_map = {
            "wrong_password": ("WRONG_PASSWORD", "Current password is incorrect", 403),
            "too_short": ("VALIDATION_ERROR", "New password must be at least 10 characters, differ from the "
                                              "current one and not be the default password", 400),
        }
        code, msg, status = error_map.get(
            result["error"], ("PASSWORD_ERROR", "Password change failed", 400)
        )
        return _error(code, msg, status)

    from core.auth import log_action
    log_action(db, user, "updated", "Changed password",
               entity_type="user", entity_id=str(user.id))
    db.commit()
    from core.auth import SESSION_COOKIE, revoke_user_sessions
    revoke_user_sessions(user.id, keep_token=request.cookies.get(SESSION_COOKIE))

    return {"ok": True}
