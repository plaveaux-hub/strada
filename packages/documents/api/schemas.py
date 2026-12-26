"""Pydantic v2 request schemas for packages/documents/api/v1.py."""
from typing import Optional, List
from pydantic import BaseModel, Field


class DocumentTypeCreate(BaseModel):
    label: str = Field(..., min_length=1, max_length=200)
    slug: Optional[str] = Field(None, max_length=100)
    origin: str = "Internal"
    relevance: int = Field(2, ge=1, le=5)
    description: str = ""
    sort_order: Optional[int] = None


class DocumentTypeUpdate(BaseModel):
    label: Optional[str] = Field(None, min_length=1, max_length=200)
    origin: Optional[str] = None
    relevance: Optional[int] = Field(None, ge=1, le=5)
    description: Optional[str] = None
    sort_order: Optional[int] = None
    is_active: Optional[bool] = None


class DocumentTypeReorder(BaseModel):
    ordered_ids: List[int] = []


class DocumentUpdate(BaseModel):
    title: Optional[str] = Field(None, max_length=500)
    document_type: Optional[str] = None
    description: Optional[str] = None
    version_label: Optional[str] = Field(None, max_length=100)


class AnalysisRunCreate(BaseModel):
    project_id: int
    document_ids: Optional[List[int]] = None
    launched_by: Optional[int] = 1
    label: str = ""
    description: str = ""
    matrix_type: str = ""


class CorpusRunCreate(BaseModel):
    project_id: int
    document_ids: List[int] = []
    launched_by: Optional[int] = 1
    label: str = ""
    description: str = ""


class CorpusRunExecute(BaseModel):
    auto_merge: bool = True
    confidence_threshold: float = Field(0.8, ge=0.0, le=1.0)


class SignalArbitrate(BaseModel):
    decision: str = Field(..., min_length=1)
    reviewer: str = "analyst"
    intensity: Optional[str] = None
    analyst_note: Optional[str] = None
    final_name: Optional[str] = None
    final_desc: Optional[str] = None
    dc_anchor_id: Optional[str] = None
    ppsd_dimension: Optional[str] = None
    signal_class: Optional[str] = None


class SignalMerge(BaseModel):
    canonical_id: int
    duplicate_ids: List[int] = []
    merged_by: str = "analyst"


class ProposalReview(BaseModel):
    decision: str = Field(..., min_length=1)
    reviewer_id: Optional[int] = 1
    amended_score: Optional[int] = Field(None, ge=0, le=4)
    comment: str = ""
    additional_notes: str = ""
