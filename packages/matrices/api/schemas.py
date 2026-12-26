"""Pydantic v2 request schemas for packages/matrices/api/v1.py."""
from typing import Optional, Dict, Any, List
from pydantic import BaseModel, Field


class EdgeScore(BaseModel):
    impact: Optional[str] = None
    current_level: Optional[str] = None
    current_note: Optional[str] = None
    target_level: Optional[str] = None
    fulfillment: Optional[str] = None
    notes: Optional[str] = None
    impact_note: Optional[str] = None
    target_note: Optional[str] = None
    fulfillment_note: Optional[str] = None


class EdgeScoreRequest(BaseModel):
    source_id: str = Field(..., min_length=1)
    target_id: str = Field(..., min_length=1)
    scores: EdgeScore = EdgeScore()


class BatchScoreItem(BaseModel):
    source_id: str = Field(..., min_length=1)
    target_id: str = Field(..., min_length=1)
    scores: Dict[str, Any] = {}


class BatchScoreRequest(BaseModel):
    cells: List[BatchScoreItem] = []


class BatchActivationsRequest(BaseModel):
    activations: Dict[str, bool] = {}


class NodeCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=500)
    description: Optional[str] = None
    parent_id: Optional[int] = None
    external_ref: Optional[str] = Field(None, max_length=200)
    sort_order: Optional[int] = None
    node_subtype: Optional[str] = Field(
        None, pattern="^(programme|mvp|change_request|dc_initiative)$"
    )
    dc_node_id: Optional[str] = Field(None, max_length=50)


class NodeUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=500)
    description: Optional[str] = None
    parent_id: Optional[int] = None
    external_ref: Optional[str] = None
    sort_order: Optional[int] = None
    node_subtype: Optional[str] = Field(
        None, pattern="^(programme|mvp|change_request|dc_initiative)$"
    )
    dc_node_id: Optional[str] = Field(None, max_length=50)


class CellScoreRequest(BaseModel):
    """Score a single matrix cell — includes routing fields + score values."""
    source_type: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    target_type: str = Field(..., min_length=1)
    target_id: str = Field(..., min_length=1)
    scores: EdgeScore = EdgeScore()


class DCRELinkRequest(BaseModel):
    """Upsert DCRELink — IDF edge qualification metadata (m085 shape).

    At least one of reliance / dc_action / ownership is required. ``contribution_type`` is the
    pre-m085 field, still accepted from old clients and mapped to reliance / ownership.
    """
    dc_node_id: str = Field(..., min_length=1, max_length=50)
    re_node_id: int
    reliance: Optional[str] = Field(None, pattern="^(required|helpful)$")
    criticality: Optional[str] = Field(None, pattern="^(critical_path|standard|nice_to_have)$")
    dc_action: Optional[str] = Field(None, pattern="^(creation|rescoping|evolution|decommission)$")
    ownership: Optional[str] = Field(None, pattern="^(data_office|shared)$")
    contribution_type: Optional[str] = Field(None, pattern="^(dependency|enabler|co_owner)$")
    notes: Optional[str] = Field(None, max_length=2000)
    # F-01: percent of the RE's budget counted for this DC; omitted = unchanged, null = equal split
    budget_share: Optional[float] = Field(None, ge=0, le=100)
    # m108: level the RE needs from the DC (absent|basic|on_par|leading); omitted = unchanged, null = Basic
    required_level: Optional[str] = Field(None, pattern="^(absent|basic|on_par|leading)$")


class BatchScoreRawRequest(BaseModel):
    """Batch-score cells using the raw key format from the matrix UI.

    cells: { "project_node:42|dom_node:MANAGE.L2.1": {impact: "critical", ...} }
    """
    cells: Dict[str, Any] = {}


class REMilestoneRequest(BaseModel):
    """Only the fields that are sent are changed on update (exclude_unset)."""
    name: Optional[str] = Field(None, max_length=200)
    kind: Optional[str] = None                     # start | gate | delivery | go_live | other
    date_label: Optional[str] = Field(None, max_length=10)   # 2026-03-15 | 2026-03 | 2026-Q3 | 2026
    actual_date: Optional[str] = Field(None, max_length=10)
    status: Optional[str] = None                   # planned | achieved | missed | cancelled
    note: Optional[str] = Field(None, max_length=300)


class REPlanRequest(BaseModel):
    """Only the fields that are sent are changed (use exclude_unset); null clears a field."""
    grain: Optional[str] = None                    # month | quarter | year | strategic
    start: Optional[str] = None                    # label at the grain: 2026-03 | 2026-Q3 | 2026 | SP1
    end: Optional[str] = None
    currency: Optional[str] = Field(None, max_length=3)
    build_budget: Optional[float] = None
    running_cost: Optional[float] = None           # total over running_cost_years
    running_cost_years: Optional[int] = None       # 3 | 5
    running_cost_source: Optional[str] = None      # charter | pmo | analyst | ai_proposal
    running_cost_note: Optional[str] = Field(None, max_length=300)
    slippage_tolerance_days: Optional[int] = None
    source: str = "analyst"
    reason: Optional[str] = Field(None, max_length=300)


class RETransitionRequest(BaseModel):
    to: str
    reason: Optional[str] = Field(None, max_length=300)


class StrategicPeriodRequest(BaseModel):
    start_year: int
    years: int                                     # 3 | 5 | 10


class REEffectRequest(BaseModel):
    dom_node_id: str = Field(..., min_length=1)    # L1, L2 or L3 node of the DOM taxonomy
    dimension: str                                 # people | process | system | data
    to_level: str                                  # absent | basic | on_par | leading
    from_level: Optional[str] = None
    when: Optional[str] = None                     # label at the grain of the RE plan
    source: str = "analyst"
    reason: Optional[str] = Field(None, max_length=300)


class REAIProposeRequest(BaseModel):
    kinds: Optional[List[str]] = None              # links | effects | dates | slippage (default: all but slippage)
    passage_ids: Optional[List[int]] = None        # document passages the AI may read
    evidence_text: str = Field("", max_length=6000)


class RENewPerson(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=200)
    email: Optional[str] = Field(None, max_length=320)
    job_title: Optional[str] = Field(None, max_length=200)
    department: Optional[str] = Field(None, max_length=200)


class REActorRequest(BaseModel):
    role: str
    stakeholder_id: Optional[int] = None
    user_id: Optional[int] = None
    new_person: Optional[RENewPerson] = None
    is_primary: Optional[bool] = None


class REAIDecisionRequest(BaseModel):
    edits: Optional[Dict[str, Any]] = None         # payload fields the analyst changed
    note: Optional[str] = Field(None, max_length=300)


class REVerifyRequest(BaseModel):
    verified_level: Optional[str] = None           # absent | basic | on_par | leading; default: the level read in the DC state
    note: Optional[str] = Field(None, max_length=500)


class RERunningCostActualRequest(BaseModel):
    year: int
    amount: float
    note: Optional[str] = Field(None, max_length=300)

