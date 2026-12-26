"""Routes for project management."""

import logging

from fastapi import APIRouter, Request
from sqlalchemy.orm import Session

from core.auth import (
    get_current_user,
)

router = APIRouter(prefix="/projects", tags=["projects"])
# JSON endpoints whose path already starts with /api/v1/projects: mounted without the /projects prefix.
api_router = APIRouter(tags=["projects-api"])
logger = logging.getLogger("strada.projects")


def _require_user(request: Request, db: Session):
    user = get_current_user(request, db)
    if not user:
        return None
    return user


