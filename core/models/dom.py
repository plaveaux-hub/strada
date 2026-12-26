"""
STRADA-DOM Data Models

5 STRADA levels:
    1. Business Targets       (project-specific, editable)
    2. Critical Capabilities  (project-specific, editable)
    3. Business Processes     (project-specific, editable)
    4. Data Capabilities      (DOM taxonomy, read-only)
    5. Realization            (project-specific, editable)

4 Impact matrices between adjacent levels.
Hybrid L2/L3 granularity on DOM level.
"""
from core.timeutil import utcnow

from sqlalchemy import (
    Column, Integer, String, Text, Float, DateTime, Date, Numeric,
    ForeignKey, Boolean, UniqueConstraint, CheckConstraint, Index, text
)
from core.crypto_store import EncryptedText
from sqlalchemy.orm import relationship

# Single shared Base — all packages use this same instance
from packages.core.models.base import Base


# ──────────────────────────────────────────────
# DOM Taxonomy (read-only reference)
# ──────────────────────────────────────────────

class DOMNode(Base):
    """
    A node in the DOM taxonomy hierarchy.
    Loaded from OWL, never modified by the application.
    Levels: macro_process (L0), l2_capability (L2), l3_sub_capability (L3)
    """
    __tablename__ = "dom_nodes"

    id = Column(String(20), primary_key=True)           # e.g. "GOVERN.L2.1.L3.2"
    level = Column(String(20), nullable=False)           # "macro_process", "l2_capability", "l3_sub_capability"
    label_en = Column(String(200), nullable=False)
    label_fr = Column(String(200))
    definition_en = Column(Text)
    definition_fr = Column(Text)
    parent_id = Column(String(20), ForeignKey("dom_nodes.id"), nullable=True)
    primary_focus = Column(String(200))
    book_chapter = Column(String(100))
    sort_order = Column(Integer, default=0)

    parent = relationship("DOMNode", remote_side=[id], backref="children")
    sections = relationship("DOMSection", back_populates="dom_node", cascade="all, delete-orphan",
                            order_by="DOMSection.section_number")

    def __repr__(self):
        return f"<DOMNode {self.id}: {self.label_en}>"


class DOMSection(Base):
    """
    One of the 15 standard sections for a DOM capability.
    Loaded from OWL CapabilitySpecification → SectionContent.
    """
    __tablename__ = "dom_sections"

    id = Column(Integer, primary_key=True, autoincrement=True)
    dom_node_id = Column(String(20), ForeignKey("dom_nodes.id"), nullable=False, index=True)
    section_number = Column(Integer, nullable=False)     # 1..15
    section_label = Column(String(200), nullable=False)  # "Section 1: Definition"
    section_category = Column(String(50))                # Identity, Strategy, Economics, Operations, ValueChain, Measurement
    primary_dimension = Column(String(50))               # People, Process, Systems, Data, or null

    dom_node = relationship("DOMNode", back_populates="sections")
    items = relationship("DOMSectionItem", back_populates="section", cascade="all, delete-orphan",
                         order_by="DOMSectionItem.item_order")

    __table_args__ = (
        UniqueConstraint("dom_node_id", "section_number", name="uq_dom_section"),
    )

    def __repr__(self):
        return f"<DOMSection {self.dom_node_id} S{self.section_number}>"


class DOMSectionItem(Base):
    """
    An individual item within a DOM section (activity, tool, KPI, stakeholder, etc.).
    """
    __tablename__ = "dom_section_items"

    id = Column(Integer, primary_key=True, autoincrement=True)
    section_id = Column(Integer, ForeignKey("dom_sections.id"), nullable=False)
    item_order = Column(Integer, default=0)
    item_text = Column(Text, nullable=False)
    # Extra properties depending on section type
    tool_category = Column(String(100))      # Section 11
    tool_example = Column(String(200))       # Section 11
    kpi_target = Column(String(100))         # Section 14
    related_dimension = Column(String(50))   # Section 10
    ref_stakeholder = Column(String(100))    # Sections 8, 9, 13
    ref_capability = Column(String(100))     # Sections 8, 13

    section = relationship("DOMSection", back_populates="items")

    def __repr__(self):
        return f"<DOMSectionItem {self.section_id}:{self.item_order}>"


# ──────────────────────────────────────────────
# Projects
# ──────────────────────────────────────────────

class Project(Base):
    """A STRADA analysis project for a client."""
    __tablename__ = "projects"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String(100), nullable=False, default="default", index=True)
    name = Column(String(200), nullable=False)
    client = Column(String(200))
    description = Column(Text)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    version_label = Column(String(100))                    # e.g., "v1.0", "Draft"
    archived = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    # RE import connectors (v0.35 — m041)
    jira_url                = Column(String(500), nullable=True)
    jira_token              = Column(EncryptedText, nullable=True)       # stored encrypted at app level
    jira_project_key        = Column(String(100), nullable=True)
    servicenow_url          = Column(String(500), nullable=True)
    servicenow_token        = Column(EncryptedText, nullable=True)
    re_relevance_threshold  = Column(Float, default=0.5, nullable=False)
    # Minimum dc_relevance_score for auto-selection in staging review

    # ── LLM Enrichment — Annotation Marker Colours ───────────────────────────
    # Customisable per-project by admin. Stored as hex strings (#RRGGBB).
    ann_marker_critical_bg  = Column(String(7),  nullable=True, default="#FEF9C3")
    ann_marker_critical_fg  = Column(String(7),  nullable=True, default="#92400E")
    ann_marker_exclude_bg   = Column(String(7),  nullable=True, default="#F3F4F6")
    ann_marker_exclude_fg   = Column(String(7),  nullable=True, default="#6B7280")

    owner = relationship("User", foreign_keys=[owner_id])

    nodes = relationship("ProjectNode", back_populates="project", cascade="all, delete-orphan")
    edges = relationship("ProjectEdge", back_populates="project", cascade="all, delete-orphan")
    dom_activations = relationship("DOMActivation", back_populates="project", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Project {self.id}: {self.name}>"


# ──────────────────────────────────────────────
# Collection Runs (v0.30 — Temporal Evolution)
# ──────────────────────────────────────────────

COLLECTION_RUN_TYPES = ("baseline", "incremental")
COLLECTION_RUN_STATUSES = ("draft", "active", "closed")

class CollectionRun(Base):
    """
    A named analytical period grouping documents, nodes, edges and signals.

    A CollectionRun represents one analytical cycle — e.g. "Baseline 2020",
    "Q1 2021 Refresh" — and acts as the temporal anchor for all artefacts
    produced during that cycle.

    run_type:
        baseline    — first-ever cycle for this project; establishes reference state
        incremental — subsequent cycle comparing against a prior baseline

    All ProjectNodes, ProjectEdges (score snapshots), Signals and AnalysisRuns
    created within a cycle carry a collection_run_id FK pointing here.
    """
    __tablename__ = "collection_runs"

    id            = Column(Integer, primary_key=True, autoincrement=True)
    project_id    = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)

    # ── Identity ──────────────────────────────────────────────────────────
    period_label  = Column(String(100), nullable=False)    # "Baseline 2020", "Q1 2021"
    run_type      = Column(String(20), default="baseline") # baseline | incremental
    is_baseline   = Column(Boolean, default=False)         # True for the reference run
    description   = Column(Text, nullable=True)

    # ── Period coverage ───────────────────────────────────────────────────
    period_start  = Column(String(20), nullable=True)  # YYYY or YYYY-MM or YYYY-QN
    period_end    = Column(String(20), nullable=True)

    # ── Reference (for incremental runs) ─────────────────────────────────
    baseline_run_id = Column(Integer, ForeignKey("collection_runs.id"), nullable=True)
    # Points to the CollectionRun used as comparison baseline

    # ── Status ────────────────────────────────────────────────────────────
    status        = Column(String(20), default="active")   # draft | active | closed
    closed_at     = Column(DateTime, nullable=True)

    # ── Audit ─────────────────────────────────────────────────────────────
    created_by    = Column(Integer, ForeignKey("users.id"), nullable=True)
    tenant_id     = Column(String(50), default="default")
    created_at    = Column(DateTime, default=utcnow)
    updated_at    = Column(DateTime, default=utcnow, onupdate=utcnow)

    # ── Relationships ──────────────────────────────────────────────────────
    project       = relationship("Project")
    baseline_run  = relationship("CollectionRun", remote_side=[id])
    creator       = relationship("User", foreign_keys=[created_by])

    def __repr__(self):
        return f"<CollectionRun '{self.period_label}' type={self.run_type} project={self.project_id}>"


# ──────────────────────────────────────────────
# Matrix Score Snapshots (v0.30)
# ──────────────────────────────────────────────

NODE_TEMPORAL_STATUSES = ("new", "updated", "unchanged", "removed")

class MatrixScoreSnapshot(Base):
    """
    Immutable point-in-time record of a ProjectEdge score for a given period.

    On CollectionRun close (or explicit snapshot), all current ProjectEdge
    scores are snapshotted here. This allows:
    - Side-by-side comparison between baseline and N+1
    - Delta highlighting in matrix view (score changed / new cell / removed)
    - Historical audit trail of scoring evolution
    """
    __tablename__ = "matrix_score_snapshots"

    id                  = Column(Integer, primary_key=True, autoincrement=True)
    project_id          = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    collection_run_id   = Column(Integer, ForeignKey("collection_runs.id"), nullable=False, index=True)

    # ── Edge reference ────────────────────────────────────────────────────
    edge_id             = Column(Integer, ForeignKey("project_edges.id"), nullable=True, index=True)
    # nullable — edge may have been deleted since snapshot
    source_type         = Column(String(30), nullable=False)
    source_id           = Column(String(50), nullable=False)
    target_type         = Column(String(30), nullable=False)
    target_id           = Column(String(50), nullable=False)
    matrix_type         = Column(String(10), nullable=False)

    # ── Scores at snapshot time ───────────────────────────────────────────
    impact              = Column(String(30), nullable=True)
    current_level       = Column(String(20), nullable=True)
    target_level        = Column(String(20), nullable=True)
    fulfillment         = Column(String(10), nullable=True)

    # ── Delta vs previous snapshot ────────────────────────────────────────
    delta_status        = Column(String(20), nullable=True)
    # new | changed | unchanged | removed
    previous_impact     = Column(String(30), nullable=True)
    previous_current    = Column(String(20), nullable=True)
    previous_target     = Column(String(20), nullable=True)
    previous_fulfillment = Column(String(10), nullable=True)

    # ── Audit ─────────────────────────────────────────────────────────────
    snapshot_at         = Column(DateTime, default=utcnow)
    tenant_id           = Column(String(50), default="default")

    # ── Relationships ──────────────────────────────────────────────────────
    project          = relationship("Project")
    collection_run   = relationship("CollectionRun")
    edge             = relationship("ProjectEdge", foreign_keys=[edge_id])

    __table_args__ = (
        __import__('sqlalchemy').Index(
            "ix_score_snapshot_run_edge",
            "collection_run_id", "source_id", "target_id"
        ),
    )

    def __repr__(self):
        return (f"<MatrixScoreSnapshot {self.source_id}→{self.target_id} "
                f"run={self.collection_run_id} delta={self.delta_status}>")


# ──────────────────────────────────────────────
# Project Nodes (editable STRADA levels)
# ──────────────────────────────────────────────

STRADA_LEVELS = ("business_target", "critical_capability", "business_process", "realization", "business_unit")

class ProjectNode(Base):
    """
    An item in one of the 4 editable STRADA levels.
    Supports hierarchical structures (parent_id) for multi-level BT/CC/BP trees.
    """
    __tablename__ = "project_nodes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    level = Column(String(30), nullable=False)           # one of STRADA_LEVELS
    parent_id = Column(Integer, ForeignKey("project_nodes.id"), nullable=True, index=True)  # hierarchical parent
    name = Column(String(500), nullable=False)
    description = Column(Text)
    external_ref = Column(String(200))                   # external ID from import source
    status = Column(String(50), default="draft")         # draft, validated, archived
    sort_order = Column(Integer, default=0)
    import_batch_id = Column(Integer, ForeignKey("import_batches.id"), nullable=True, index=True)
    created_at = Column(DateTime, default=utcnow)
    # Roadmap fields (v0.17)
    roadmap_status = Column(String(20))   # Planned / In Progress / Done / On Hold
    roadmap_start  = Column(String(10))   # "2026-Q1" or "2026"
    roadmap_end    = Column(String(10))   # "2027-Q2" or "2027"
    roadmap_notes  = Column(Text)

    # Temporal Evolution fields (v0.30)
    period_label        = Column(String(100), nullable=True)  # "Baseline 2020", "Q1 2021"
    collection_run_id   = Column(Integer, ForeignKey("collection_runs.id"), nullable=True, index=True)
    temporal_status     = Column(String(20), nullable=True)   # new | updated | unchanged | removed

    # RE semantic typing (v0.33 — m040)
    node_subtype  = Column(String(20), nullable=True)
    # programme | mvp | change_request | dc_initiative  (NULL = untyped / non-RE nodes)
    # CHECK constraint enforced at DB level in m040
    dc_node_id    = Column(String(50), ForeignKey("dom_nodes.id"), nullable=True, index=True)
    # For dc_initiative RE only: the DOM DC targeted by this initiative

    # Catalogue drift tracking (m073) — populated when node is modified
    last_catalogue_change      = Column(DateTime, nullable=True)
    catalogue_change_summary   = Column(Text, nullable=True)  # diff summary: "name: A → B"

    # RE stakeholder actors (m075) — populated for level=re nodes
    re_project_manager_id  = Column(Integer, ForeignKey("users.id"), nullable=True)
    re_architect_id        = Column(Integer, ForeignKey("users.id"), nullable=True)
    re_business_owner_id   = Column(Integer, ForeignKey("users.id"), nullable=True)
    re_sponsor_id          = Column(Integer, ForeignKey("users.id"), nullable=True)
    re_external_pm_email   = Column(String(200), nullable=True)   # PM external to STRADA
    re_external_arch_email = Column(String(200), nullable=True)   # External architect

    # Formal version tag (m076) — analyst-defined, e.g. "v1.0", "Q1-2026 Baseline"
    version_tag = Column(String(30), nullable=True)
    # Assessment of a BT / CC / BP: where the organisation stands today, the level wanted by
    # management for the future, and why (leading / on_par / basic; NULL = not assessed).
    current_level = Column(String(20), nullable=True)
    current_note  = Column(Text, nullable=True)
    target_level  = Column(String(20), nullable=True)
    target_note   = Column(Text, nullable=True)
    # BT / CC / BP: the person who carries the element in the organisation (a Head of, a manager...).
    # A Stakeholder (no STRADA account needed) or a project member; at most one of the two is set.
    carried_by_stakeholder_id = Column(Integer, ForeignKey("stakeholders.id"), nullable=True)
    carried_by_user_id        = Column(Integer, ForeignKey("users.id"), nullable=True)
    # Partial structure (F-07, m103): a CC or BP standing for capabilities / processes not modelled
    # yet, so a DC can be attached to a CC or a BT while the chain BT → CC → BP → DC stays uniform.
    is_dummy = Column(Boolean, nullable=False, default=False)

    project = relationship("Project", back_populates="nodes")
    parent = relationship("ProjectNode", remote_side=[id], backref="children")
    import_batch = relationship("ImportBatch", back_populates="nodes")
    collection_run = relationship("CollectionRun", foreign_keys=[collection_run_id])

    __table_args__ = (
        UniqueConstraint("project_id", "level", "name", "parent_id", name="uq_project_level_name_parent"),
    )

    def __repr__(self):
        return f"<ProjectNode {self.level}: {self.name}>"


# ──────────────────────────────────────────────
# Node History (full version lineage + rollback)
# ──────────────────────────────────────────────

NODE_CHANGE_TYPES = ("created", "updated", "rollback", "imported", "enriched")


class NodeHistory(Base):
    """
    Immutable version record for a ProjectNode.
    Every mutation (create, edit, rollback, import, AI-enrich) appends a row.
    To restore a past version, read the desired row and write its values
    back to ProjectNode (which triggers a new 'rollback' history entry).
    """
    __tablename__ = "node_history"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    node_id     = Column(Integer, ForeignKey("project_nodes.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id  = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    version     = Column(Integer, nullable=False)           # monotonic per node

    # Snapshot of node state at this version
    name        = Column(String(500), nullable=False)
    description = Column(Text)
    parent_id   = Column(Integer, nullable=True)
    status      = Column(String(50))

    # Change metadata
    change_type   = Column(String(20), nullable=False)      # created/updated/rollback/imported/enriched
    change_reason = Column(Text)                             # free text (analyst comment or AI source)
    changed_by    = Column(String(200))                     # username
    changed_at    = Column(DateTime, default=utcnow)

    # Diff (m076) — JSON dict {field: [old_value, new_value]} for changed fields only
    diff_json     = Column(Text, nullable=True)

    # Relationships
    node    = relationship("ProjectNode", backref="history")
    project = relationship("Project")

    __table_args__ = (
        UniqueConstraint("node_id", "version", name="uq_node_version"),
    )

    def __repr__(self):
        return f"<NodeHistory node={self.node_id} v{self.version} by={self.changed_by}>"


# ──────────────────────────────────────────────
# Project Members (role-based access per project)
# ──────────────────────────────────────────────

PROJECT_MEMBER_ROLES = ("admin", "analyst", "semantic_engineer", "readonly")


class ProjectMember(Base):
    """
    Associates a User with a Project at a specific role.
    STRADA global admins bypass this — they have full access to all projects.
    For all other users, access and permissions are determined by this table.

    Roles (ordered by privilege level):
    - admin:             full CRUD on project data, can manage members
    - analyst:           score matrices, validate nodes, validate signals,
                         submit reviews, read all project data
    - semantic_engineer: manage glossary, lexicon, SKOS mappings, and vocabulary;
                         access signal quality dashboard and LLM calibration
                         settings; read-only on matrices and decision cases
    - readonly:          view all project data, no mutations
    """
    __tablename__ = "project_members"

    project_id  = Column(Integer, ForeignKey("projects.id"), primary_key=True)
    user_id     = Column(Integer, ForeignKey("users.id"), primary_key=True)
    role        = Column(String(20), nullable=False, default="analyst")
    # The Chief Data Officer of the project: carries Level-2 validations and the AI policy.
    # Distinct from the project admin role (technical administration).
    is_cdo      = Column(Boolean, nullable=False, default=False)

    granted_by  = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    granted_at  = Column(DateTime, default=utcnow)
    notes       = Column(Text, nullable=True)

    # Relationships
    project     = relationship("Project", backref="members")
    user        = relationship("User", foreign_keys=[user_id])
    grantor     = relationship("User", foreign_keys=[granted_by])

    def __repr__(self):
        return f"<ProjectMember project={self.project_id} user={self.user_id} role={self.role}>"

class ImportBatch(Base):
    """
    Records each import operation for traceability and rollback.
    Stores the mapping configuration used, file metadata, and result counts.
    """
    __tablename__ = "import_batches"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    level = Column(String(30), nullable=False)           # which STRADA level was imported
    filename = Column(String(300), nullable=False)       # original filename
    sheet_name = Column(String(200))                     # worksheet used
    mapping_config = Column(Text)                        # JSON: column mapping + hierarchy config
    total_rows = Column(Integer, default=0)
    imported_count = Column(Integer, default=0)
    skipped_count = Column(Integer, default=0)           # duplicates / errors
    status = Column(String(30), default="completed")     # completed, rolled_back
    created_at = Column(DateTime, default=utcnow)
    rolled_back_at = Column(DateTime, nullable=True)

    project = relationship("Project")
    user = relationship("User")
    nodes = relationship("ProjectNode", back_populates="import_batch")


# ──────────────────────────────────────────────
# DOM Activation per project (hybrid L2/L3)
# ──────────────────────────────────────────────

ACTIVATION_DRIVERS = ("opportunity", "sensitivity", "baseline")

class DOMActivation(Base):
    """
    Controls which DOM nodes are active in a project and at what granularity.
    If a L2 node is activated without L3 drill-down, scoring happens at L2.
    If drill_down=True, scoring happens at L3 level for that L2's children.

    Collaboration fields (m042):
      - assigned_to / assigned_by / assigned_at : responsible analyst scope
      - created_by / updated_by / updated_at    : modification traceability
    """
    __tablename__ = "dom_activations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    dom_node_id = Column(String(20), ForeignKey("dom_nodes.id"), nullable=False)
    active = Column(Boolean, default=True)
    drill_down = Column(Boolean, default=False)          # True = score at L3 level
    driver = Column(String(30), default="baseline")      # opportunity, sensitivity, baseline
    driver_note = Column(Text)                           # why this driver was chosen
    created_at = Column(DateTime, default=utcnow)

    # ── Collaboration (m042) ─────────────────────────────────────────────────
    assigned_to  = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    assigned_by  = Column(Integer, ForeignKey("users.id"), nullable=True)
    assigned_at  = Column(DateTime, nullable=True)
    created_by   = Column(Integer, ForeignKey("users.id"), nullable=True)
    updated_by   = Column(Integer, ForeignKey("users.id"), nullable=True)
    updated_at   = Column(DateTime, nullable=True)

    project      = relationship("Project", back_populates="dom_activations")
    dom_node     = relationship("DOMNode")
    assignee     = relationship("User", foreign_keys=[assigned_to])
    assigner     = relationship("User", foreign_keys=[assigned_by])
    creator      = relationship("User", foreign_keys=[created_by])
    last_editor  = relationship("User", foreign_keys=[updated_by])

    __table_args__ = (
        UniqueConstraint("project_id", "dom_node_id", name="uq_project_dom"),
    )

    def __repr__(self):
        return f"<DOMActivation {self.dom_node_id} drill={self.drill_down} assigned_to={self.assigned_to}>"


# ──────────────────────────────────────────────
# Impact Edges (the 4 matrices)
# ──────────────────────────────────────────────

IMPACT_VALUES = ("critical", "highly_significant", "significant", "some_value", "no_value")
# Commitment level on a matrix link (CC->BP, BP->DC): wanted by management; "na" = not applicable
COMMITMENT_LEVELS = ("leading", "on_par", "basic", "na")
FULFILLMENT_LEVELS = ("100", "75", "50", "25", "0")

class ProjectEdge(Base):
    """
    A scored relationship between two adjacent STRADA levels.

    Matrix types:
        IMP: Business Targets → Critical Capabilities (impact only)
        ICT: Critical Capabilities → Business Processes (impact + current + target)
        ICT: Business Processes → Data Capabilities   (impact + current + target)
        IDF: Data Capabilities → Realization           (impact + fulfillment)

    source/target can reference either a ProjectNode.id or a DOMNode.id
    depending on the levels involved.
    """
    __tablename__ = "project_edges"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False)

    # Source and target identification
    source_type = Column(String(30), nullable=False)     # "project_node" or "dom_node"
    source_id = Column(String(50), nullable=False)       # ProjectNode.id (as str) or DOMNode.id
    target_type = Column(String(30), nullable=False)
    target_id = Column(String(50), nullable=False)

    # Matrix type
    matrix_type = Column(String(10), nullable=False)     # "IMP", "ICT", "IDF"

    # Scoring fields (all captured from stakeholder interviews, not computed)
    impact = Column(String(30))                          # critical, highly_significant, etc.
    impact_note = Column(Text)
    current_level = Column(String(20))                   # where the organisation stands today (analyst assessment)
    current_note = Column(Text)
    target_level = Column(String(20))                    # leading, on_par, basic (ICT only)
    target_note = Column(Text)
    fulfillment = Column(String(10))                     # 100, 75, 50, 25, 0 (IDF only)
    fulfillment_note = Column(Text)

    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    # ── Collaboration traceability (m042) ──────────────────────────────────
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    updated_by = Column(Integer, ForeignKey("users.id"), nullable=True)

    # ── Score Bridge (Section 11 — Design Document v1.1) ──────────────────
    # When a ScoreProposal is validated/amended, its ID is stored here.
    # The cell enters "pending" state until the analyst arbitrates.
    pending_proposal_id = Column(Integer, ForeignKey("score_proposals.id"), nullable=True, index=True)
    score_source = Column(String(20), nullable=True)  # manual / ai_applied / merged / None

    # Catalogue drift (m073) — set when the source/target node is modified
    stale        = Column(Boolean, default=False)
    stale_since  = Column(DateTime, nullable=True)
    stale_reason = Column(String(200), nullable=True)  # e.g. "node_scope_change:459"

    project = relationship("Project", back_populates="edges")
    pending_proposal = relationship("ScoreProposal", foreign_keys=[pending_proposal_id])

    __table_args__ = (
        UniqueConstraint("project_id", "source_type", "source_id",
                         "target_type", "target_id", name="uq_edge"),
    )

    def __repr__(self):
        return f"<ProjectEdge {self.source_id} → {self.target_id} ({self.matrix_type})>"


# ──────────────────────────────────────────────
# DC→RE Link — IDF edge metadata (v0.33 — m040)
# ──────────────────────────────────────────────

RE_SUBTYPES = ("programme", "mvp", "change_request", "dc_initiative")

DC_RE_CONTRIBUTION_TYPES = ("dependency", "enabler", "co_owner")   # legacy (pre-m085), read for old data only
DC_RE_RELIANCE_TYPES     = ("required", "helpful")                 # DC → RE: what the RE needs from the DC as it is
DC_RE_CRITICALITY_TYPES  = ("critical_path", "standard")           # only meaningful when reliance == required
DC_RE_ACTION_TYPES       = ("creation", "rescoping", "evolution", "decommission")   # RE → DC: what the RE does to the DC
DC_RE_OWNERSHIP_TYPES    = ("data_office", "shared")               # who carries the DC for this RE


class DCRELink(Base):
    """
    Qualitative metadata on a DC↔RE relationship in the IDF matrix (reworked in m085).

    Complements (does not replace) the ProjectEdge IDF score.
    One row per (project, dc_node, re_node) — upserted when the analyst
    qualifies the relationship from the matrix cell detail panel.

    The link answers three independent questions. A row must answer at least one.

    reliance — DC → RE, what the RE needs from the DC *as it stands today*:
        required : the RE cannot deliver without this DC (blocking)
        helpful  : the DC improves the outcome but is not blocking
        NULL     : the RE does not rely on this DC (typical for a creation)

    criticality — only when reliance == required (portfolio governance signal):
        critical_path : DC delay = RE delay (CDO must be at portfolio review)
        standard      : normal dependency, managed in programme governance
        NULL          : not applicable (no blocking reliance)

    dc_action — RE → DC, what the RE does to the DC:
        creation     : this RE instantiates a new DC
        rescoping    : this RE changes the perimeter of an existing DC
        evolution    : this RE raises the commitment level delivered on a DC without changing its perimeter
        decommission : this RE retires a DC
        NULL         : the DC is consumed, not transformed

    ownership — who carries the DC for this RE (independent of the two above):
        data_office  : the Data Office alone
        shared       : jointly with another organisational entity
        NULL         : not specified

    A RE may both rely on a DC and change it (build on what is, and change what is).

    contribution_type — LEGACY column kept for rollback and for old backups; new code
    neither writes nor reads it except through dc_re_link_service.effective_fields().
    """
    __tablename__ = "dc_re_links"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)

    # m121 (V75-2): the realization relies on / changes an anchor OR a native — exactly one of the two.
    dc_node_id = Column(String(50), ForeignKey("dom_nodes.id"), nullable=True, index=True)
    native_id  = Column(Integer, ForeignKey("dc_natives.id", ondelete="CASCADE"), nullable=True, index=True)
    re_node_id = Column(Integer, ForeignKey("project_nodes.id"), nullable=False, index=True)

    contribution_type = Column(String(20), nullable=True)    # legacy, see docstring
    reliance          = Column(String(20), nullable=True)
    criticality       = Column(String(20), nullable=True)
    dc_action         = Column(String(20), nullable=True)
    ownership         = Column(String(20), nullable=True)

    # F-01 (m101): percent (0–100) of the RE's budget counted for this DC — only when the RE changes
    # the DC (dc_action). NULL = equal split of what the explicit shares leave.
    budget_share = Column(Numeric(5, 2), nullable=True)
    # m108: commitment level the RE needs from the DC it relies on (RE_EFFECT_LEVELS); NULL = basic
    required_level = Column(String(10), nullable=True)

    notes      = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    project = relationship("Project")
    dc_node = relationship("DOMNode", foreign_keys=[dc_node_id])
    re_node = relationship("ProjectNode", foreign_keys=[re_node_id])
    creator = relationship("User", foreign_keys=[created_by])

    __table_args__ = (
        UniqueConstraint("project_id", "dc_node_id", "re_node_id",
                         name="uq_dc_re_link"),
        CheckConstraint("(dc_node_id IS NULL AND native_id IS NOT NULL) OR "
                        "(dc_node_id IS NOT NULL AND native_id IS NULL)", name="ck_dc_re_links_target"),
        Index("uq_dc_re_links_native", "project_id", "native_id", "re_node_id", unique=True,
              sqlite_where=text("native_id IS NOT NULL"), postgresql_where=text("native_id IS NOT NULL")),
    )

    def __repr__(self):
        return (
            f"<DCRELink dc={self.dc_node_id} re={self.re_node_id} "
            f"reliance={self.reliance} crit={self.criticality} "
            f"action={self.dc_action} owner={self.ownership}>"
        )


# ──────────────────────────────────────────────
# RE Import Staging + Dispatch (v0.35 — m041)
# ──────────────────────────────────────────────

RE_STAGING_AI_STATUSES  = ("pending", "processing", "done", "error")
RE_STAGING_STATUSES     = ("staged", "committed", "archived")
RE_ANALYST_DECISIONS    = ("selected", "rejected", "deferred")
RE_DISPATCH_CRITERIA    = ("domain", "re_type", "dc_score", "origin")
RE_ASSIGNMENT_MODES     = ("exclusive", "collaborative")


class REStaging(Base):
    """
    A staged RE candidate awaiting analyst qualification before commit to project_nodes.

    Lifecycle:
        staged      → AI qualification runs (ai_status: pending → processing → done)
        staged      → dispatch engine assigns to analyst
        staged      → analyst reviews (analyst_decision: selected | rejected | deferred)
        committed   → selected rows inserted into project_nodes; import_batch_id set
        archived    → rejected/deferred rows retained for audit trail

    source_origin format:
        "excel:<filename>"         — uploaded Excel/CSV
        "jira:<project-key>"       — Jira API pull
        "servicenow:<group-name>"  — ServiceNow API pull

    Assignment:
        assigned_to = NULL  → unassigned pool, visible to all analysts
        assignment_mode     → exclusive (single analyst) | collaborative (consensus)
    """
    __tablename__ = "re_staging"

    id                  = Column(Integer, primary_key=True, autoincrement=True)
    project_id          = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    import_batch_id     = Column(Integer, ForeignKey("import_batches.id"), nullable=True, index=True)

    # Raw fields from source
    raw_name            = Column(String(500), nullable=False)
    raw_description     = Column(Text, nullable=True)
    raw_external_ref    = Column(String(200), nullable=True)
    raw_source_domain   = Column(String(200), nullable=True)
    source_subtype      = Column(String(50), nullable=True)   # raw value from source column
    source_origin       = Column(String(200), nullable=True)  # "excel:file.xlsx" | "jira:KEY"

    # AI qualification (populated during staging batch)
    suggested_subtype   = Column(String(20), nullable=True)   # from RE_SUBTYPES
    dc_relevance_score  = Column(Float, default=0.0, nullable=False)
    dc_relevance_reason = Column(Text, nullable=True)
    ai_status           = Column(String(20), default="pending", nullable=False)
    # pending | processing | done | error
    ai_error            = Column(Text, nullable=True)

    # Dispatch
    assigned_to         = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    assignment_mode     = Column(String(20), default="exclusive", nullable=False)
    # exclusive | collaborative

    # Analyst decision
    analyst_subtype     = Column(String(20), nullable=True)   # override of suggested_subtype
    analyst_decision    = Column(String(20), nullable=True)   # selected | rejected | deferred
    reviewed_by         = Column(Integer, ForeignKey("users.id"), nullable=True)
    reviewed_at         = Column(DateTime, nullable=True)

    # Lifecycle
    status              = Column(String(20), default="staged", nullable=False)
    # staged | committed | archived

    created_at          = Column(DateTime, default=utcnow)
    updated_at          = Column(DateTime, default=utcnow, onupdate=utcnow)

    # Relationships
    project             = relationship("Project")
    import_batch        = relationship("ImportBatch")
    assignee            = relationship("User", foreign_keys=[assigned_to])
    reviewer            = relationship("User", foreign_keys=[reviewed_by])

    @property
    def effective_subtype(self) -> str:
        """Return analyst override if set, otherwise AI suggestion, else 'programme'."""
        return self.analyst_subtype or self.suggested_subtype or "programme"

    def __repr__(self):
        return (
            f"<REStaging '{self.raw_name[:40]}' "
            f"score={self.dc_relevance_score:.2f} "
            f"status={self.status} decision={self.analyst_decision}>"
        )


class REDispatchRule(Base):
    """
    Project-level rule for automatically assigning staged RE rows to analysts.

    Rules are evaluated in ascending priority order (lower = first).
    First matching rule wins per RE row.
    RE rows that match no rule go to the unassigned pool (assigned_to=NULL).

    criterion_type / criterion_value:
        domain    : "Finance"  → matches raw_source_domain (case-insensitive contains)
        re_type   : "programme" → matches suggested_subtype or source_subtype
        dc_score  : "0.6"      → matches dc_relevance_score >= float(value)
        origin    : "jira:PROJ" → matches source_origin (startswith)
    """
    __tablename__ = "re_dispatch_rules"

    id              = Column(Integer, primary_key=True, autoincrement=True)
    project_id      = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)

    rule_name       = Column(String(200), nullable=False)
    priority        = Column(Integer, nullable=False, default=10)
    # Evaluated ascending — lower priority number = evaluated first

    criterion_type  = Column(String(20), nullable=False)
    # domain | re_type | dc_score | origin
    criterion_value = Column(String(200), nullable=False)

    assignment_mode = Column(String(20), nullable=False, default="exclusive")
    # exclusive | collaborative
    assigned_to     = Column(Integer, ForeignKey("users.id"), nullable=True)
    # NULL = unassigned pool

    is_active       = Column(Boolean, default=True, nullable=False)
    created_by      = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at      = Column(DateTime, default=utcnow)

    # Relationships
    project         = relationship("Project")
    assignee        = relationship("User", foreign_keys=[assigned_to])
    creator         = relationship("User", foreign_keys=[created_by])

    __table_args__ = (
        UniqueConstraint("project_id", "rule_name", name="uq_re_dispatch_rule_name"),
    )

    def __repr__(self):
        return (
            f"<REDispatchRule '{self.rule_name}' "
            f"p={self.priority} {self.criterion_type}={self.criterion_value} "
            f"→ user={self.assigned_to}>"
        )

# ──────────────────────────────────────────────
# Users
# ──────────────────────────────────────────────


# ── Realization plan (m086) ──────────────────────────────────────────────────
RE_LIFECYCLE = ("proposed", "approved", "in_delivery", "delivered", "effect_verified", "on_hold", "cancelled")
RE_PLAN_GRAINS = ("month", "quarter", "year", "strategic")
RE_PLAN_SOURCES = ("charter", "pmo", "analyst", "ai_proposal")


class REPlan(Base):
    """
    The plan of one Realization: lifecycle, dates (at a grain chosen per RE), budget, tolerance.

    Dates are kept twice: the label the human wrote ("2026-Q3", "2027", "SP1") and the date range
    derived from it, which all arithmetic uses. ``baseline_*`` is frozen when the RE is approved;
    ``forecast_*`` is what is expected now, so slippage = forecast vs baseline stays measurable.
    Budget: build budget and running cost are separate. Running cost is ONE estimated amount over a
    3 or 5 year horizon, with its source recorded (PMO, project charter, analyst); it keeps
    counting in the DC budget after delivery.
    """
    __tablename__ = "re_plans"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    project_id  = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    re_node_id  = Column(Integer, ForeignKey("project_nodes.id"), nullable=False, unique=True)

    lifecycle   = Column(String(20), nullable=False, default="proposed")
    grain       = Column(String(10), nullable=True)

    baseline_start_label = Column(String(10), nullable=True)
    baseline_end_label   = Column(String(10), nullable=True)
    baseline_start       = Column(Date, nullable=True)
    baseline_end         = Column(Date, nullable=True)
    forecast_start_label = Column(String(10), nullable=True)
    forecast_end_label   = Column(String(10), nullable=True)
    forecast_start       = Column(Date, nullable=True)
    forecast_end         = Column(Date, nullable=True)

    currency             = Column(String(3), nullable=True)
    build_budget         = Column(Numeric(14, 2), nullable=True)
    running_cost         = Column(Numeric(14, 2), nullable=True)       # total over the horizon
    running_cost_years   = Column(Integer, nullable=True)              # 3 | 5
    running_cost_source  = Column(String(20), nullable=True)           # RE_PLAN_SOURCES
    running_cost_note    = Column(String(300), nullable=True)

    slippage_tolerance_days = Column(Integer, nullable=True)           # per RE; NULL = none declared

    approved_at = Column(DateTime, nullable=True)
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    delivered_at = Column(DateTime, nullable=True)                     # m089: running cost follow-up starts here
    updated_by  = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at  = Column(DateTime, default=utcnow)
    updated_at  = Column(DateTime, default=utcnow, onupdate=utcnow)

    re_node = relationship("ProjectNode", foreign_keys=[re_node_id])


class REPlanRevision(Base):
    """One saved state of a RE plan: nothing is overwritten without a trace."""
    __tablename__ = "re_plan_revisions"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    plan_id    = Column(Integer, ForeignKey("re_plans.id"), nullable=False, index=True)
    revised_at = Column(DateTime, default=utcnow)
    revised_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    source     = Column(String(20), nullable=True)      # RE_PLAN_SOURCES
    reason     = Column(String(300), nullable=True)
    snapshot   = Column(Text, nullable=False)           # JSON of the plan fields after the change


# ── Realization milestones (m114) ────────────────────────────────────────────
RE_MILESTONE_KINDS = ("start", "gate", "delivery", "go_live", "other")
RE_MILESTONE_STATUSES = ("planned", "achieved", "missed", "cancelled")


class REMilestone(Base):
    """
    A major milestone of a Realization (start, decision gate, delivery, go-live...).

    As for the plan, the date is kept as the label the human wrote (a day, a month, a quarter) and the date it
    designates (the last day of that period). ``baseline_date`` is frozen when the RE is approved (or when the
    milestone is added to an approved RE); a later change moves ``planned_date`` only, so slippage stays
    measurable. ``actual_date`` is recorded when the milestone is achieved. "Overdue" is derived, never stored.
    """
    __tablename__ = "re_milestones"

    id            = Column(Integer, primary_key=True, autoincrement=True)
    project_id    = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    re_node_id    = Column(Integer, ForeignKey("project_nodes.id"), nullable=False, index=True)
    name          = Column(String(200), nullable=False)
    kind          = Column(String(20), nullable=False, default="other")
    date_label    = Column(String(10), nullable=True)
    planned_date  = Column(Date, nullable=True)
    baseline_date = Column(Date, nullable=True)
    actual_date   = Column(Date, nullable=True)
    status        = Column(String(20), nullable=False, default="planned")
    note          = Column(String(300), nullable=True)
    created_by    = Column(Integer, ForeignKey("users.id"), nullable=True)
    updated_by    = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at    = Column(DateTime, default=utcnow)
    updated_at    = Column(DateTime, default=utcnow, onupdate=utcnow)


# ── Realization effects (m087) ───────────────────────────────────────────────
RE_EFFECT_DIMENSIONS = ("people", "process", "system", "data")        # PPSD
RE_EFFECT_LEVELS = ("absent", "basic", "on_par", "leading")           # commitment level the RE delivers on the capability


class REEffect(Base):
    """
    What a Realization is expected to do to a capability, on one PPSD dimension.

    ``dom_node_id`` may be a macro process (L1), an L2 capability or an L3 sub-capability depending on
    the RE (a three-year plan can implement Data Governance, a three-month project can deploy data
    quality for SCADA data). An effect on L1/L2 is shown on its own row and covers the capabilities
    below it; it never writes the indicators of a child DC.

    Effects are refined progressively (charter, PMO, analyst, accepted AI proposal): a refinement is
    a NEW row (``revision`` + 1) and the previous one is closed with ``superseded_at`` — the current
    effect is the row with ``superseded_at IS NULL``. At approval of the RE the current effects get
    ``baseline_level``/``baseline_date``; later revisions inherit them, so drift stays measurable.
    Verification after delivery (phase 4) is recorded on the row it verifies.
    """
    __tablename__ = "re_effects"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    project_id   = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    re_node_id   = Column(Integer, ForeignKey("project_nodes.id"), nullable=False, index=True)
    dom_node_id  = Column(String(50), ForeignKey("dom_nodes.id"), nullable=False, index=True)
    dimension    = Column(String(10), nullable=False)             # RE_EFFECT_DIMENSIONS
    from_level   = Column(String(10), nullable=True)              # level assumed to be delivered before (optional)
    to_level     = Column(String(10), nullable=False)             # RE_EFFECT_LEVELS
    effect_label = Column(String(10), nullable=True)              # when, at the grain of the RE plan
    effect_date  = Column(Date, nullable=True)                    # end of that period
    revision     = Column(Integer, nullable=False, default=1)
    superseded_at = Column(DateTime, nullable=True)
    source       = Column(String(20), nullable=True)              # RE_PLAN_SOURCES
    reason       = Column(String(300), nullable=True)
    baseline_level = Column(String(10), nullable=True)
    baseline_date  = Column(Date, nullable=True)
    verified_at    = Column(DateTime, nullable=True)
    verified_by    = Column(Integer, ForeignKey("users.id"), nullable=True)
    verified_level = Column(String(10), nullable=True)
    verification_note = Column(String(500), nullable=True)
    created_by   = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at   = Column(DateTime, default=utcnow)

    re_node  = relationship("ProjectNode", foreign_keys=[re_node_id])
    dom_node = relationship("DOMNode", foreign_keys=[dom_node_id])


# ── AI proposals on realizations (m088) ──────────────────────────────────────
RE_AI_KINDS = ("links", "effects", "dates", "slippage", "actors")
RE_AI_STATUSES = ("pending", "accepted", "rejected")


class REAIProposal(Base):
    """
    One thing the AI suggests about a Realization. The AI proposes, a human arbitrates: nothing is
    applied until an analyst accepts (as is or edited) — acceptance goes through the same services as
    manual entry, tagged source=ai_proposal. Every proposal carries a literal quote from its evidence
    (traceability), a confidence capped by the evidence tier, and the LLM provenance.
    Acceptance rate per kind is measured from the decided rows.
    """
    __tablename__ = "re_ai_proposals"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    project_id  = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    re_node_id  = Column(Integer, ForeignKey("project_nodes.id"), nullable=False, index=True)
    kind        = Column(String(12), nullable=False)             # RE_AI_KINDS
    payload     = Column(Text, nullable=False)                   # JSON, shape depends on kind
    rationale   = Column(Text, nullable=True)
    quote       = Column(Text, nullable=True)                    # literal excerpt of the evidence
    evidence_ref = Column(Text, nullable=True)                   # JSON: tier + passage ids
    confidence  = Column(String(8), nullable=False, default="low")
    status      = Column(String(10), nullable=False, default="pending")
    edited      = Column(Boolean, default=False)                 # accepted after the analyst changed it
    decided_by  = Column(Integer, ForeignKey("users.id"), nullable=True)
    decided_at  = Column(DateTime, nullable=True)
    decision_note = Column(String(300), nullable=True)
    applied_ref = Column(Text, nullable=True)                    # JSON: what the acceptance created
    llm_backend = Column(String(20), nullable=True)
    llm_model   = Column(String(100), nullable=True)
    prompt_version = Column(String(30), nullable=True)
    created_by  = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at  = Column(DateTime, default=utcnow)


# ── Running cost actuals (m089) ──────────────────────────────────────────────
class RERunningCostActual(Base):
    """What a delivered Realization actually costs to run in a calendar year (follow-up of the estimate)."""
    __tablename__ = "re_running_cost_actuals"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    re_node_id = Column(Integer, ForeignKey("project_nodes.id"), nullable=False, index=True)
    year       = Column(Integer, nullable=False)
    amount     = Column(Numeric(14, 2), nullable=False)
    note       = Column(String(300), nullable=True)
    recorded_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    recorded_at = Column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("re_node_id", "year", name="uq_re_running_cost_year"),)

