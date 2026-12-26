"""Pydantic v2 request schemas for packages/glossary/api/v1.py."""
from typing import Optional, List
from pydantic import BaseModel, Field


class TermCreate(BaseModel):
    term: str = Field(..., min_length=1, max_length=300)
    term_type: str = "vocabulary"
    abbreviation: Optional[str] = Field(None, max_length=50)
    domain: Optional[str] = Field(None, max_length=200)
    owner_id: Optional[int] = None
    tags: Optional[List[str]] = None
    created_by: Optional[int] = 1


class TermUpdate(BaseModel):
    term: Optional[str] = Field(None, min_length=1, max_length=300)
    term_type: Optional[str] = None
    abbreviation: Optional[str] = None
    domain: Optional[str] = None
    owner_id: Optional[int] = None
    tags: Optional[List[str]] = None
    user_id: Optional[int] = 1


class RelationCreate(BaseModel):
    target_term_id: int
    relation_type: str = Field("related", max_length=30)
    description: Optional[str] = None
    created_by: Optional[int] = 1


class DefinitionCreate(BaseModel):
    language: str = Field(..., min_length=2, max_length=5)
    text: str = Field(..., min_length=1)
    example: Optional[str] = None
    source: Optional[str] = None


class ScanBody(BaseModel):
    languages: List[str] = ["en", "fr", "nl", "de", "it", "pt", "es"]
    dry_run: bool = True


class ConfidenceThreshold(BaseModel):
    threshold: float = Field(..., ge=0.0, le=1.0)


class OntologyInspect(BaseModel):
    source: Optional[str] = None
    fmt: Optional[str] = Field(None, alias="format")
    lang: str = "en"
    uri_filter: Optional[str] = None
    model_config = {"populate_by_name": True}


class OntologyImport(BaseModel):
    source: Optional[str] = None
    domain: Optional[str] = None
    fmt: Optional[str] = Field(None, alias="format")
    lang: str = "en"
    include_definitions: bool = True
    include_relations: bool = True
    status: str = "draft"
    term_type: str = "concept"
    skip_deprecated: bool = True
    duplicate_strategy: str = "skip"
    uri_filter: Optional[str] = None
    model_config = {"populate_by_name": True}


class TranslationRequest(BaseModel):
    term_ids: Optional[List[int]] = None
    target_languages: List[str] = []
    overwrite: bool = False
