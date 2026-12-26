"""
packages.settings — STRADA Settings & Profile Module

Manages application-wide configuration and user profile preferences.
"""

from packages.core import __version__  # single source of truth

from .services.settings_service import (
    get_setting, set_setting, delete_setting, list_settings,
)
from .services.system_service import (
    get_system_info, get_module_registry, get_about_info,
)
from .services.profile_service import (
    get_profile, update_profile, change_password, update_theme,
)

# Names re-exported by this package.
__all__ = [
    "__version__",
    "get_setting",
    "set_setting",
    "delete_setting",
    "list_settings",
    "get_system_info",
    "get_module_registry",
    "get_about_info",
    "get_profile",
    "update_profile",
    "change_password",
    "update_theme",
]
