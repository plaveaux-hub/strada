"""
packages.import_wizard — STRADA Excel Import Module.

Handles Excel/CSV import with column mapping, hierarchy detection,
duplicate handling, preview, and rollback capabilities.
"""

from packages.core import __version__  # single source of truth

# Names re-exported by this package.
__all__ = [
    "__version__",
]
