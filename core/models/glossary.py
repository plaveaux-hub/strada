from core.timeutil import utcnow
from sqlalchemy import (
    Column, Integer, String, Text, Float, DateTime,
    ForeignKey, Boolean, UniqueConstraint
)
from sqlalchemy.orm import relationship
from packages.core.models.base import Base


# ══════════════════════════════════════════════
# BUSINESS GLOSSARY (v0.10)
# ══════════════════════════════════════════════

# ──────────────────────────────────────────────
# Project ↔ Glossary Domain activation
# ──────────────────────────────────────────────

class ProjectGlossaryDomain(Base):
    """
    Links a project to activated glossary domains.
    Each domain (e.g. "DOM", "DAMA", "ERA") forms a corpus of terms.
    A project activates one or more domains to form its collection.
    DOM is always active by default (enforced at application level).
    """
    __tablename__ = "project_glossary_domains"

    project_id = Column(Integer, ForeignKey("projects.id"), primary_key=True)
    domain = Column(String(200), primary_key=True)            # matches GlossaryTerm.domain
    activated_at = Column(DateTime, default=utcnow)
    activated_by = Column(Integer, ForeignKey("users.id"), nullable=True)

    # Relationships
    project = relationship("Project", backref="glossary_domains")
    activator = relationship("User", foreign_keys=[activated_by])

    def __repr__(self):
        return f"<ProjectGlossaryDomain project={self.project_id} domain={self.domain}>"


# ──────────────────────────────────────────────
# Glossary Terms (centralized vocabulary)
# ──────────────────────────────────────────────

GLOSSARY_STATUSES = ("draft", "validated", "archived")
GLOSSARY_LANGUAGES = ("en", "fr", "nl", "de", "es", "it", "pt")


class GlossaryTerm(Base):
    """
    A business glossary term with official definitions, ownership, and workflow.
    Supports multilingual definitions, synonyms/aliases, and categorization.
    """
    __tablename__ = "glossary_terms"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String(100), nullable=False, default="default", index=True)
    
    # Core term info
    term = Column(String(300), nullable=False)                # Primary term (display name)
    term_type = Column(String(30), default="vocabulary")      # vocabulary | acronym | concept
    abbreviation = Column(String(50))                         # For acronyms: the short form
    
    # Ownership & governance
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    domain = Column(String(200))                              # Business domain / department
    status = Column(String(20), default="draft")              # draft, validated, archived
    validator_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    validated_at = Column(DateTime, nullable=True)
    
    # Categorization
    tags = Column(Text)                                       # JSON list of free-form tags
    
    # Principal term for synonyms (self-reference)
    principal_term_id = Column(Integer, ForeignKey("glossary_terms.id"), nullable=True)
    
    # Timestamps
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)
    
    # Relationships
    owner = relationship("User", foreign_keys=[owner_id])
    validator = relationship("User", foreign_keys=[validator_id])
    creator = relationship("User", foreign_keys=[created_by])
    principal_term = relationship("GlossaryTerm", remote_side=[id], backref="aliases")
    definitions = relationship("GlossaryDefinition", back_populates="term", 
                               cascade="all, delete-orphan", order_by="GlossaryDefinition.language")
    history = relationship("GlossaryHistory", back_populates="term", 
                           cascade="all, delete-orphan", order_by="GlossaryHistory.changed_at.desc()")
    comments = relationship("GlossaryComment", back_populates="term", 
                            cascade="all, delete-orphan", order_by="GlossaryComment.created_at.desc()")
    relations = relationship("GlossaryRelation", 
                             foreign_keys="GlossaryRelation.source_term_id",
                             back_populates="source_term", cascade="all, delete-orphan")

    __table_args__ = (
        UniqueConstraint("tenant_id", "domain", "term", "principal_term_id", name="uq_glossary_domain_term"),
    )

    def __repr__(self):
        return f"<GlossaryTerm {self.term} ({self.status})>"


class GlossaryDefinition(Base):
    """
    Multilingual definition for a glossary term.
    Each term can have definitions in multiple languages.
    """
    __tablename__ = "glossary_definitions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    term_id = Column(Integer, ForeignKey("glossary_terms.id"), nullable=False)
    language = Column(String(5), nullable=False, default="en")  # ISO language code
    
    # Definition content
    definition = Column(Text, nullable=False)                 # Official definition
    example = Column(Text)                                    # Usage example
    source = Column(String(500))                              # Source/reference for the definition

    # AI translation metadata (v0.15.5+)
    auto_translated = Column(Boolean, default=False, nullable=True)   # True if AI-generated
    translation_model = Column(String(100), nullable=True)             # e.g. "claude-sonnet-4-20250514"
    
    # Timestamps
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)
    updated_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    
    # Relationships
    term = relationship("GlossaryTerm", back_populates="definitions")
    updater = relationship("User")

    __table_args__ = (
        UniqueConstraint("term_id", "language", name="uq_glossary_definition_lang"),
    )

    def __repr__(self):
        return f"<GlossaryDefinition term={self.term_id} lang={self.language}>"


# ──────────────────────────────────────────────
# Glossary Relations (term-to-term links)
# ──────────────────────────────────────────────

RELATION_TYPES = (
    "broader",           # More generic term (hypernym) - inverse: narrower
    "narrower",          # More specific term (hyponym) - inverse: broader
    "related",           # Non-hierarchical association
    "synonym",           # Equivalent / alias
    "abbreviation_of",   # Est l'acronyme de - inverse: has_abbreviation
    "has_abbreviation",  # A pour acronyme - inverse: abbreviation_of
    "part_of",           # Fait partie de - inverse: has_part
    "has_part",          # Contient - inverse: part_of
    "defined_by",        # Defined by (norm, standard) - inverse: defines
    "defines",           # Defines - inverse: defined_by
    "used_in",           # Used in (context, process) - inverse: uses
    "uses",              # Utilise - inverse: used_in
)


class GlossaryRelation(Base):
    """
    Directed relationship between two glossary terms.
    Used to build the concept graph.
    
    source field distinguishes manual (user-created) from auto-detected relations:
    - "manual": created by a user through the UI or API
    - "auto_definition": detected by scanning glossary definitions
    - "auto_document": detected by scanning document passages
    
    For directed pairs (broader/narrower, uses/used_in, etc.), only the forward
    direction is stored. The inverse is inferred at query time.
    """
    __tablename__ = "glossary_relations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    source_term_id = Column(Integer, ForeignKey("glossary_terms.id"), nullable=False, index=True)
    target_term_id = Column(Integer, ForeignKey("glossary_terms.id"), nullable=False, index=True)
    relation_type = Column(String(30), nullable=False, default="related_to")
    description = Column(Text)                                # Optional explanation
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)
    
    # Auto-detection metadata (Phase 1: Semantic Usage Graph)
    source = Column(String(20), default="manual")             # manual | auto_definition | auto_document
    confidence = Column(Float, nullable=True)                  # 0.0–1.0 for auto-detected
    match_context = Column(Text, nullable=True)                # JSON: snippet showing where match occurred
    needs_rescan = Column(Boolean, default=False)              # True when source/target definition changed
    last_scanned_at = Column(DateTime, nullable=True)          # When this relation was last verified
    
    # Relationships
    source_term = relationship("GlossaryTerm", foreign_keys=[source_term_id], back_populates="relations")
    target_term = relationship("GlossaryTerm", foreign_keys=[target_term_id])
    creator = relationship("User")

    __table_args__ = (
        UniqueConstraint("source_term_id", "target_term_id", "relation_type", name="uq_glossary_relation"),
    )

    def __repr__(self):
        return f"<GlossaryRelation {self.source_term_id} --{self.relation_type}--> {self.target_term_id}>"


# ──────────────────────────────────────────────
# SKOS Inter-Schema Mapping (v0.32)
# Cross-schema alignment: DOM taxonomy ↔ enterprise model
# ──────────────────────────────────────────────

SKOS_RELATION_TYPES = (
    "closeMatch",    # Strong alignment, minor scope differences — default for Phase 1 scaffold
    "exactMatch",    # Fully interchangeable — reserved for Phase 2 Spotlight
    "broadMatch",    # DOM DC covers broader scope than enterprise concept
    "narrowMatch",   # DOM DC is a specialisation of an enterprise concept
    "relatedMatch",  # Associated but not hierarchically related
)

SKOS_SOURCE_TYPES  = ("dom_node", "glossary_term")
SKOS_TARGET_TYPES  = ("dc_mapping", "org_unit", "free_concept")
SKOS_MAPPING_STATUSES = ("active", "rejected")


class SKOSInterMapping(Base):
    """
    Cross-schema SKOS mapping between STRADA DOM vocabulary and enterprise model concepts.

    Bridges two previously disconnected referentials:
      Source (DOM side):        DOMNode DC or GlossaryTerm
      Target (enterprise side): DCMapping.ou_name, OrgUnit, or free-text concept

    Scope: project-level (NOT CollectionRun-scoped).
    DC-DC vocabulary alignment is stable across analytical periods.

    Phase 1 — Scaffold: LLM-generated, full coverage, validated=False, discount=confidence*0.6
    Phase 2 — Spotlight: higher resolution on high-signal DCs, discount=confidence*0.8

    discount_factor is the SDRI scoring multiplier:
      1.0  — validated exactMatch / closeMatch
      0.9  — validated broadMatch / narrowMatch
      conf*0.8 — unvalidated Phase 2 (conf >= 0.65)
      conf*0.6 — unvalidated Phase 1 (conf >= 0.60)
      0.5  — no mapping at all (applied externally, not stored here)
    """
    __tablename__ = "skos_inter_mappings"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id  = Column(String(50), default="default", nullable=False)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)

    # Source (DOM side)
    source_type  = Column(String(20), nullable=False)   # dom_node | glossary_term
    source_id    = Column(String(50),  nullable=False)   # DOMNode.id or str(GlossaryTerm.id)
    source_label = Column(String(300), nullable=False)   # denormalised for display

    # Target (enterprise side)
    target_type  = Column(String(20),  nullable=False)   # dc_mapping | org_unit | free_concept
    target_id    = Column(String(200), nullable=False)   # DCMapping.id, OrgUnit.id, or slug
    target_label = Column(String(300), nullable=False)   # denormalised for display

    # Mapping semantics
    relation_type = Column(String(30), nullable=False)   # one of SKOS_RELATION_TYPES

    # AI provenance
    confidence   = Column(Float, nullable=False)         # 0.0–1.0, LLM-assigned, immutable after creation
    ai_rationale = Column(Text, nullable=True)           # LLM justification

    # Analyst arbitration
    validated    = Column(Boolean, default=False, nullable=False)
    validated_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    validated_at = Column(DateTime, nullable=True)
    status       = Column(String(20), default="active", nullable=False)  # active | rejected

    # Lifecycle
    phase           = Column(Integer, default=1, nullable=False)  # 1=scaffold, 2+=spotlight
    discount_factor = Column(Float, default=0.5, nullable=False)  # computed, updated on arbitration
    notes           = Column(Text, nullable=True)                 # analyst clarification

    # Audit
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    # Relationships
    project       = relationship("Project")
    validator     = relationship("User", foreign_keys=[validated_by])

    __table_args__ = (
        UniqueConstraint(
            "project_id", "source_id", "target_label", "relation_type",
            name="uq_skos_inter_mapping",
        ),
    )

    def __repr__(self):
        status = "✓" if self.validated else "?"
        return (
            f"<SKOSInterMapping [{status}] {self.source_label} "
            f"--{self.relation_type}--> {self.target_label} "
            f"(conf={self.confidence:.2f} discount={self.discount_factor:.2f})>"
        )


# ──────────────────────────────────────────────
# Term Mentions (term ↔ document passage cross-refs)
# ──────────────────────────────────────────────

MENTION_SOURCES = ("auto_scan", "analyst_tagged")


class TermMention(Base):
    """
    Records where a glossary term is mentioned in a document passage.
    Auto-detected by scanning passage content against glossary terms.
    One record per unique term↔passage pair (not per occurrence).
    
    Part of the Semantic Usage Graph feature — provides the
    document evidence layer in the term relationship graph.
    """
    __tablename__ = "term_mentions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    term_id = Column(Integer, ForeignKey("glossary_terms.id"), nullable=False, index=True)
    passage_id = Column(Integer, ForeignKey("document_passages.id"), nullable=False, index=True)

    # Detection metadata
    match_text = Column(String(500))                          # exact text that matched
    confidence = Column(Float, default=1.0)                   # 0.0–1.0
    source = Column(String(20), default="auto_scan")          # auto_scan | analyst_tagged
    needs_rescan = Column(Boolean, default=False)              # True when passage or term changed

    created_at = Column(DateTime, default=utcnow)

    # Relationships
    term = relationship("GlossaryTerm")
    passage = relationship("DocumentPassage")

    __table_args__ = (
        UniqueConstraint("term_id", "passage_id", name="uq_term_mention"),
    )

    def __repr__(self):
        return f"<TermMention term={self.term_id} passage={self.passage_id}>"


# ──────────────────────────────────────────────
# Glossary History (version control)
# ──────────────────────────────────────────────

HISTORY_ACTIONS = ("created", "updated", "status_changed", "definition_changed", 
                   "owner_changed", "relation_added", "relation_removed", "restored")


class GlossaryHistory(Base):
    """
    Audit trail for glossary term changes.
    Stores snapshots for rollback capability.
    """
    __tablename__ = "glossary_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    term_id = Column(Integer, ForeignKey("glossary_terms.id"), nullable=False, index=True)
    action = Column(String(30), nullable=False)               # created, updated, etc.
    changed_by = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    changed_at = Column(DateTime, default=utcnow, nullable=False)
    
    # What was changed
    field_changed = Column(String(100))                       # e.g., "definition", "status", "owner"
    old_value = Column(Text)                                  # Previous value (JSON for complex)
    new_value = Column(Text)                                  # New value
    
    # Full snapshot for restore (JSON)
    snapshot = Column(Text)                                   # Complete term state at this point
    
    # Lineage: link to upstream/source changes
    parent_history_id = Column(Integer, ForeignKey("glossary_history.id"), nullable=True)
    
    # Relationships
    term = relationship("GlossaryTerm", back_populates="history")
    changer = relationship("User")
    parent = relationship("GlossaryHistory", remote_side=[id], backref="children")

    def __repr__(self):
        return f"<GlossaryHistory term={self.term_id} {self.action} at {self.changed_at}>"


# ──────────────────────────────────────────────
# Glossary Comments (collaborative discussion)
# ──────────────────────────────────────────────

COMMENT_TYPES = ("comment", "suggestion", "question", "approval", "rejection")


class GlossaryComment(Base):
    """
    Discussion thread on a glossary term.
    Supports suggestions, questions, and workflow feedback.
    """
    __tablename__ = "glossary_comments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    term_id = Column(Integer, ForeignKey("glossary_terms.id"), nullable=False)
    author_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    
    comment_type = Column(String(20), default="comment")      # comment, suggestion, question, etc.
    content = Column(Text, nullable=False)
    
    # Threading
    parent_comment_id = Column(Integer, ForeignKey("glossary_comments.id"), nullable=True)
    
    # Suggestion specifics
    suggested_change = Column(Text)                           # JSON: proposed edits
    suggestion_status = Column(String(20))                    # pending, accepted, rejected
    
    # Timestamps
    created_at = Column(DateTime, default=utcnow)
    resolved_at = Column(DateTime, nullable=True)
    resolved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    
    # Relationships
    term = relationship("GlossaryTerm", back_populates="comments")
    author = relationship("User", foreign_keys=[author_id])
    resolver = relationship("User", foreign_keys=[resolved_by])
    parent = relationship("GlossaryComment", remote_side=[id], backref="replies")

    def __repr__(self):
        return f"<GlossaryComment term={self.term_id} by={self.author_id}>"


# ──────────────────────────────────────────────
# Glossary Workflow (approval notifications)
# ──────────────────────────────────────────────

NOTIFICATION_TYPES = ("validation_requested", "validation_complete", "comment_added", 
                      "suggestion_received", "term_updated", "mention")


class GlossaryNotification(Base):
    """
    Notification for glossary workflow events.
    Used to alert validators and owners of pending actions.
    """
    __tablename__ = "glossary_notifications"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String(100), nullable=False, default="default", index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    term_id = Column(Integer, ForeignKey("glossary_terms.id"), nullable=True)
    
    notification_type = Column(String(30), nullable=False)
    title = Column(String(300), nullable=False)
    message = Column(Text)
    
    # State
    read = Column(Boolean, default=False)
    read_at = Column(DateTime, nullable=True)
    
    created_at = Column(DateTime, default=utcnow)
    
    # Relationships
    user = relationship("User")
    term = relationship("GlossaryTerm")

    def __repr__(self):
        return f"<GlossaryNotification {self.notification_type} for user={self.user_id}>"


# ──────────────────────────────────────────────
# Glossary Import Batch (Excel import tracking)
# ──────────────────────────────────────────────

class GlossaryImportBatch(Base):
    """
    Records import operations for glossary terms from Excel/CSV.
    Supports mapping configuration and conflict resolution.
    """
    __tablename__ = "glossary_import_batches"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String(100), nullable=False, default="default", index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    
    # File metadata
    filename = Column(String(500), nullable=False)
    file_type = Column(String(20))                            # xlsx, xls, csv
    
    # Mapping configuration (JSON)
    column_mapping = Column(Text)                             # {"term": "Column A", "definition": "Column B", ...}
    
    # Results
    total_rows = Column(Integer, default=0)
    imported_count = Column(Integer, default=0)
    updated_count = Column(Integer, default=0)
    skipped_count = Column(Integer, default=0)
    conflict_count = Column(Integer, default=0)
    
    # Conflict details (JSON list)
    conflicts = Column(Text)                                  # [{row: 5, term: "X", reason: "synonym exists"}, ...]
    
    # Status
    status = Column(String(30), default="pending")            # pending, processing, completed, failed
    error_message = Column(Text)
    
    created_at = Column(DateTime, default=utcnow)
    completed_at = Column(DateTime, nullable=True)
    
    # Relationships
    user = relationship("User")

    def __repr__(self):
        return f"<GlossaryImportBatch {self.filename} by user={self.user_id}>"


# ──────────────────────────────────────────────
