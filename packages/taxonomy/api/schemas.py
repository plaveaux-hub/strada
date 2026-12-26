"""Pydantic v2 request schemas for packages/taxonomy/api/v1.py."""
from typing import Optional
from pydantic import BaseModel


class CapabilityToggle(BaseModel):
    active: Optional[bool] = None   # None = toggle, bool = explicit set


class CapabilityDrilldown(BaseModel):
    drill_down: bool = True
    driver: str = "baseline"
    driver_note: str = ""
