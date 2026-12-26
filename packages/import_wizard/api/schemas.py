"""Pydantic v2 request schemas for packages/import_wizard/api/v1.py."""
from typing import Optional, Dict, Any
from pydantic import BaseModel, Field


class ImportPreview(BaseModel):
    tmp_path: str = Field(..., min_length=1)
    sheet_name: str = ""
    mapping: Dict[str, Any] = {}


class ImportExecute(BaseModel):
    tmp_path: str = Field(..., min_length=1)
    filename: str = "unknown.xlsx"
    sheet_name: str = ""
    mapping: Dict[str, Any] = {}
    duplicate_strategy: str = "skip"
    user_id: Optional[int] = 1
