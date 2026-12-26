"""Email ingestion services package."""
from packages.email_ingestion.services import config_service, ingestion_service

# Names re-exported by this package.
__all__ = [
    "config_service",
    "ingestion_service",
]
