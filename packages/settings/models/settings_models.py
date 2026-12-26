"""
AppSetting ORM model.

Extracted from core/models.py AppSettings class.
Adds tenant_id for SaaS preparation.
"""
from core.timeutil import utcnow


from sqlalchemy import Column, String, Text, DateTime, Integer, ForeignKey
from core.models import Base


# Categories for organizing settings in the UI
SETTING_CATEGORIES = (
    "general",       # App-wide config (app title, version display, etc.)
    "integration",   # External service keys (Anthropic API key, etc.)
    "security",      # Session config, auth settings
    "appearance",    # Default theme, branding overrides
)


class AppSetting(Base):
    """
    Application-wide settings (key-value store). Admin-only editable.

    Backward-compatible with monolith's AppSettings table — same table name
    and columns, plus tenant_id for future multi-tenancy.
    """
    __tablename__ = "app_settings"
    __table_args__ = {"extend_existing": True}  # Coexist with monolith model during migration

    key = Column(String(100), primary_key=True)
    tenant_id = Column(String(100), primary_key=True, default="default")
    category = Column(String(50), nullable=True, default="general")
    description = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)
    updated_by = Column(Integer, ForeignKey("users.id"), nullable=True)

    def __repr__(self):
        return f"<AppSetting {self.key}={self.value[:30] if self.value else ''}>"

    def to_dict(self, *, mask_secrets: bool = True) -> dict:
        """Serialize to dict, optionally masking sensitive values."""
        value = self.value
        if mask_secrets and self._is_secret():
            value = self._masked_value()

        return {
            "key": self.key,
            "value": value,
            "tenant_id": self.tenant_id,
            "category": self.category,
            "description": self.description,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "updated_by": self.updated_by,
        }

    def _is_secret(self) -> bool:
        """Determine if this setting contains sensitive data."""
        secret_patterns = ("api_key", "secret", "password", "token")
        return any(p in self.key.lower() for p in secret_patterns)

    def _masked_value(self) -> str:
        """Return a masked version of the value."""
        v = self.value or ""
        if len(v) > 12:
            return v[:8] + "•" * max(0, len(v) - 12) + v[-4:]
        elif len(v) > 4:
            return v[:2] + "•" * (len(v) - 2)
        else:
            return "•" * len(v)


from core.crypto_store import protect_secret_settings as _protect  # noqa: E402

_protect(AppSetting)   # credential settings encrypted at rest (ISO 25010 audit, REC-03)
