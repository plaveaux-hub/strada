"""
Glossary ORM models — migration shim.

During the monolith-to-modular migration, we re-export the existing models
from core.models to avoid SQLAlchemy "table already defined" conflicts.

After full migration (when core.models no longer defines glossary classes),
this file will contain the standalone model definitions with tenant_id.

The standalone definitions are preserved in glossary_models_standalone.py
for reference and for post-migration activation.
"""

# Re-export from monolith (avoids dual-registration on same Base/MetaData)

# Additional constants not in monolith
COMMENT_TYPES = ("comment", "suggestion", "question", "approval", "rejection")

NOTIFICATION_TYPES = (
    "validation_requested", "validation_complete", "comment_added",
    "suggestion_received", "term_updated", "mention",
)
from core.models import ProjectGlossaryDomain  # noqa: F401  (re-exported)
from core.models import GlossaryTerm  # noqa: F401  (re-exported)
from core.models import GlossaryDefinition  # noqa: F401  (re-exported)
from core.models import GlossaryRelation  # noqa: F401  (re-exported)
from core.models import GlossaryHistory  # noqa: F401  (re-exported)
from core.models import GlossaryComment  # noqa: F401  (re-exported)
from core.models import GlossaryNotification  # noqa: F401  (re-exported)
from core.models import GlossaryImportBatch  # noqa: F401  (re-exported)
from core.models import TermMention  # noqa: F401  (re-exported)
from core.models import GLOSSARY_STATUSES  # noqa: F401  (re-exported)
from core.models import GLOSSARY_LANGUAGES  # noqa: F401  (re-exported)
from core.models import RELATION_TYPES  # noqa: F401  (re-exported)
from core.models import HISTORY_ACTIONS  # noqa: F401  (re-exported)
from core.models import MENTION_SOURCES  # noqa: F401  (re-exported)
