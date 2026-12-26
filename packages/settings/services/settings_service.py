"""
App settings CRUD service.

All functions are pure: take a Session, return data. No HTTP concerns.
Extracted from core/models.py get_setting() / set_setting().
"""

from typing import Optional, List, Dict, Any

from sqlalchemy.orm import Session

from ._tenant import filter_by_tenant, set_tenant
from ..models import AppSetting, SETTING_CATEGORIES


def get_setting(
    db: Session,
    *,
    tenant_id: str,
    key: str,
    default: str = "",
) -> str:
    """Get an application setting value by key."""
    query = db.query(AppSetting).filter(AppSetting.key == key)
    query = filter_by_tenant(query, AppSetting, tenant_id)
    setting = query.first()
    return setting.value if setting else default


def get_setting_detail(
    db: Session,
    *,
    tenant_id: str,
    key: str,
) -> Optional[Dict[str, Any]]:
    """Get full setting detail as dict (including metadata)."""
    query = db.query(AppSetting).filter(AppSetting.key == key)
    query = filter_by_tenant(query, AppSetting, tenant_id)
    setting = query.first()
    return setting.to_dict(mask_secrets=True) if setting else None


def set_setting(
    db: Session,
    *,
    tenant_id: str,
    key: str,
    value: str,
    category: str = "general",
    description: str = None,
    updated_by: int = None,
) -> AppSetting:
    """Set an application setting value. Creates if not exists, updates if exists."""
    query = db.query(AppSetting).filter(AppSetting.key == key)
    query = filter_by_tenant(query, AppSetting, tenant_id)
    setting = query.first()

    if setting:
        setting.value = value
        setting.updated_by = updated_by
        if category:
            setting.category = category
        if description is not None:
            setting.description = description
    else:
        setting = AppSetting(
            key=key,
            value=value,
            tenant_id=tenant_id,
            category=category if category in SETTING_CATEGORIES else "general",
            description=description,
            updated_by=updated_by,
        )
        set_tenant(setting, tenant_id)
        db.add(setting)

    db.flush()
    return setting


def delete_setting(
    db: Session,
    *,
    tenant_id: str,
    key: str,
) -> bool:
    """Delete a setting by key. Returns True if found and deleted."""
    query = db.query(AppSetting).filter(AppSetting.key == key)
    query = filter_by_tenant(query, AppSetting, tenant_id)
    setting = query.first()
    if setting:
        db.delete(setting)
        db.flush()
        return True
    return False


def list_settings(
    db: Session,
    *,
    tenant_id: str,
    category: str = None,
    mask_secrets: bool = True,
) -> List[Dict[str, Any]]:
    """List all settings, optionally filtered by category."""
    query = filter_by_tenant(db.query(AppSetting), AppSetting, tenant_id)

    if category and category in SETTING_CATEGORIES:
        query = query.filter(AppSetting.category == category)

    query = query.order_by(AppSetting.category, AppSetting.key)
    settings = query.all()

    return [s.to_dict(mask_secrets=mask_secrets) for s in settings]


def is_api_key_configured(
    db: Session,
    *,
    tenant_id: str,
) -> Dict[str, Any]:
    """Check if the Anthropic API key is configured and return masked info."""
    value = get_setting(db, tenant_id=tenant_id, key="anthropic_api_key", default="")
    if value and len(value) > 12:
        masked = value[:8] + "•" * max(0, len(value) - 12) + value[-4:]
    elif value:
        masked = value[:2] + "•" * (len(value) - 2)
    else:
        masked = ""

    return {
        "configured": bool(value),
        "masked": masked,
    }
