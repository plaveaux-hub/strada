"""Pydantic v2 request schemas for packages/settings/api/v1.py."""
from typing import Optional
from pydantic import BaseModel, Field


class SettingUpsert(BaseModel):
    value: str
    category: str = "general"
    description: Optional[str] = None


class ProfileUpdate(BaseModel):
    display_name: Optional[str] = Field(None, min_length=1, max_length=200)
    default_language: Optional[str] = Field(None, min_length=2, max_length=5)
    theme: Optional[str] = None


class PasswordChange(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=8)
