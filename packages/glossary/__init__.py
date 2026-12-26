"""
packages.glossary — STRADA Business Glossary Module

First domain module extracted from the monolith.
"""

from packages.core import __version__  # single source of truth

from .services.term_service import (
    create_term, get_term, get_term_detail, list_terms, search_terms,
    update_term, delete_term,
)
from .services.definition_service import add_definition, update_definition
from .services.relation_service import add_relation, remove_relation, get_graph_data
from .services.workflow_service import submit_for_validation, validate_term, archive_term, restore_status
from .services.history_service import get_term_history, restore_version, create_history_entry
from .services.comment_service import add_comment, resolve_comment
from .services.import_service import preview_import, execute_import

# Names re-exported by this package.
__all__ = [
    "__version__",
    "create_term",
    "get_term",
    "get_term_detail",
    "list_terms",
    "search_terms",
    "update_term",
    "delete_term",
    "add_definition",
    "update_definition",
    "add_relation",
    "remove_relation",
    "get_graph_data",
    "submit_for_validation",
    "validate_term",
    "archive_term",
    "restore_status",
    "get_term_history",
    "restore_version",
    "create_history_entry",
    "add_comment",
    "resolve_comment",
    "preview_import",
    "execute_import",
]
