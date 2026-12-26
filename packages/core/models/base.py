"""
Shared SQLAlchemy Base for all STRADA models.

All packages import Base from here to ensure a single metadata registry.
This is the foundation that allows cross-module relationships to work.
"""

from sqlalchemy.orm import declarative_base

Base = declarative_base()
