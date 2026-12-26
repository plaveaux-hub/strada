"""Pydantic v2 request schemas for packages/projects/api/v1.py."""
from typing import Optional
from pydantic import BaseModel, Field


class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=500)
    client: str = ""
    description: str = ""
    owner_id: Optional[int] = None
    version_label: str = ""
    activate_l2: bool = True


class ProjectUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=500)
    client: Optional[str] = None
    description: Optional[str] = None
    version_label: Optional[str] = None


class ProjectClone(BaseModel):
    name: str = Field(..., min_length=1, max_length=500)
    version_label: str = ""
    owner_id: Optional[int] = None
