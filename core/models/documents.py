from core.timeutil import utcnow
from sqlalchemy import (
    Column, Integer, String, Text, Float, DateTime,
    ForeignKey, Boolean, LargeBinary
)
from sqlalchemy.orm import relationship
from packages.core.models.base import Base


class DocumentTypeCatalog(Base):
    """
    Managed catalog of document categories for the Document Store.

    Replaces the hard-coded DOCUMENT_TYPES tuple. Supports CRUD by admins,
    soft-deletion (is_active=False), and per-tenant custom types.

    System types (is_system=True) are seeded by m011 and cannot be deleted
    via the UI, only deactivated.
    """
    __tablename__ = "document_type_catalog"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id   = Column(String(100), nullable=False, default="default")
    slug        = Column(String(100), nullable=False)             # machine key
    label       = Column(String(200), nullable=False)             # display name
    origin      = Column(String(50),  nullable=False, default="Internal")  # Internal/Regulatory/External
    relevance   = Column(Integer, nullable=False, default=2)      # 1-3
    description = Column(Text)                                     # tooltip / help
    sort_order  = Column(Integer, nullable=False, default=0)
    is_active   = Column(Integer, nullable=False, default=1)      # 0 = soft-deleted
    is_system   = Column(Integer, nullable=False, default=0)      # 1 = seeded, undeletable
    created_at  = Column(DateTime, default=utcnow)
    updated_at  = Column(DateTime, default=utcnow, onupdate=utcnow)

    def __repr__(self):
        return f"<DocumentTypeCatalog {self.slug}>"


class ProjectDocumentType(Base):
    """
    Per-project copy of the document type catalog.
    Seeded from DocumentTypeCatalog when a project is initialised.
    Each project can activate/deactivate types independently.
    """
    __tablename__ = "project_document_types"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    project_id  = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    slug        = Column(String(100), nullable=False)
    label       = Column(String(200), nullable=False)
    origin      = Column(String(50),  nullable=False, default="Internal")
    relevance   = Column(Integer, nullable=False, default=2)
    description = Column(Text)
    sort_order  = Column(Integer, nullable=False, default=0)
    is_active   = Column(Integer, nullable=False, default=1)
    is_system   = Column(Integer, nullable=False, default=0)
    created_at  = Column(DateTime, default=utcnow)

    project = relationship("Project")

    def __repr__(self):
        return f"<ProjectDocumentType {self.project_id}/{self.slug}>"


class ProjectDocument(Base):
    """
    A source document uploaded to a project's document store.
    Documents can arrive at any time (fil de l'eau) and are versioned.
    Parsed into passages for evidence extraction.
    """
    __tablename__ = "project_documents"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    uploaded_by = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)

    # File metadata
    filename = Column(String(500), nullable=False)
    file_type = Column(String(20))                        # pdf, docx, xlsx, pptx, etc.
    file_size = Column(Integer)                           # bytes
    file_hash = Column(String(64))                        # SHA-256 for deduplication

    # Classification
    document_type = Column(String(50), default="other")   # one of DOCUMENT_TYPES
    title = Column(String(500))                           # human-readable title
    description = Column(Text)
    source_date = Column(DateTime)                        # date of the original document
    version_label = Column(String(100))                   # e.g., "v2.1", "Q3 2024", "Final Draft"
    # The earlier version this document replaces (m100). Linking supersedes the earlier version's
    # current signals as of this document's date; their history before that date stands.
    supersedes_document_id = Column(Integer, ForeignKey("project_documents.id", ondelete="SET NULL"),
                                    nullable=True)

    # Processing state
    status = Column(String(20), default="uploaded")       # uploaded → parsing → parsed → error
    parse_error = Column(Text)
    passage_count = Column(Integer, default=0)

    # Corpus context (v0.15+)
    document_maturity = Column(String(20), nullable=True)  # draft/working/final/approved
    corpus_order = Column(Integer, nullable=True)          # position in a corpus run (1-based)

    # Language (v0.15.5+) — detected at triage via AI classification
    language = Column(String(10), nullable=True)           # ISO 639-1: "en", "fr", "de"…

    # AI metadata suggestions (v0.16.1) — set by triage, cleared on analyst confirm
    ai_suggested_type        = Column(String(100), nullable=True)  # suggested document_type slug
    ai_suggested_description = Column(Text, nullable=True)          # suggested summary
    metadata_status          = Column(String(20), default="confirmed")  # confirmed | needs_review

    # Temporal context (m013) — AI-inferred, analyst-confirmable
    # Format: "YYYY", "YYYY-QN", or "YYYY-MM"
    document_date   = Column(String(20), nullable=True)  # when produced/approved
    coverage_start  = Column(String(20), nullable=True)  # start of period covered
    coverage_end    = Column(String(20), nullable=True)  # end of period covered
    # Who produced the document (an author or an organisational unit, as written), and the unit it
    # matches in the project's organisation, when it matches one
    produced_by       = Column(String(200), nullable=True)
    produced_by_ou_id = Column(Integer, ForeignKey("org_units.id", ondelete="SET NULL"), nullable=True)
    # Where the proposed metadata came from: JSON {field: source}, shown in the library
    metadata_hints    = Column(Text, nullable=True)

    # Analytical period (v0.30) — which CollectionRun this doc belongs to
    collection_run_id = Column(Integer, ForeignKey("collection_runs.id"), nullable=True, index=True)
    period_label      = Column(String(100), nullable=True)  # denormalised for display

    # DOM metadata classification (v0.32) — set True after classify_chunk_metadata() completes
    metadata_ready = Column(Boolean, default=False, nullable=False)

    # E-mails (1 Dec 2026): identifiers to recognise a reply whose quoted history is already in the corpus
    email_message_id  = Column(String(300), nullable=True, index=True)
    email_in_reply_to = Column(String(300), nullable=True, index=True)

    # Background ingestion (1 Dec 2026): queued → running → done | failed; NULL for a file triaged at upload
    ingest_state = Column(String(20), nullable=True, index=True)
    ingest_key   = Column(String(40), nullable=True)      # processing order (e-mail sending date, else upload order)

    # Timestamps
    uploaded_at = Column(DateTime, default=utcnow)
    parsed_at = Column(DateTime)

    # Relationships
    project = relationship("Project")
    uploader = relationship("User")
    passages = relationship("DocumentPassage", back_populates="document", cascade="all, delete-orphan")
    collection_run = relationship("CollectionRun", foreign_keys=[collection_run_id])

    def __repr__(self):
        return f"<ProjectDocument {self.filename}>"


class IngestionEvent(Base):
    """
    Arrival journal (V75-1, m120): one append-only row per event in the life of a piece of evidence — when STRADA
    received it and through which channel, when it was parsed, set aside, re-parsed, superseded or deleted.
    Written only through ``core.journal.record``; there is no update or delete path. The row outlives the
    document (``document_id`` is set to NULL when the document is deleted).
    """
    __tablename__ = "ingestion_events"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    project_id   = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    document_id  = Column(Integer, ForeignKey("project_documents.id", ondelete="SET NULL"), nullable=True, index=True)
    event        = Column(String(20), nullable=False)       # see core.journal.EVENTS
    channel      = Column(String(20), nullable=True)        # see core.journal.CHANNELS
    source_ref   = Column(String(300), nullable=True)       # Message-ID, ticket key, path inside a zip — never a body
    content_hash = Column(String(64), nullable=True)        # SHA-256 of the file or normalised body
    written_at   = Column(String(20), nullable=True)        # when the source was written, as found in it
    occurred_at  = Column(DateTime, nullable=False, default=utcnow, index=True)  # set by the server
    batch_key    = Column(String(40), nullable=True, index=True)  # one zip, one mailbox fetch
    actor_id     = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    detail       = Column(Text, nullable=True)              # small, non-confidential JSON


class DocumentPassage(Base):
    """
    A meaningful segment extracted from a document.
    Unit of evidence — can be linked to STRADA entities.
    """
    __tablename__ = "document_passages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    document_id = Column(Integer, ForeignKey("project_documents.id"), nullable=False, index=True)

    # Location in source
    page_number = Column(Integer)                          # for PDF
    section_title = Column(String(500))                    # heading / section name
    paragraph_index = Column(Integer)                      # position within section

    # Content
    content = Column(Text, nullable=False)                 # the actual text passage
    content_summary = Column(Text)                         # AI-generated summary (shorter)
    language = Column(String(10), default="en")

    # Slide-specific metadata (v0.15+ — populated for PPTX documents)
    content_type = Column(String(30), nullable=True)       # text/table/data_model/roadmap_visual/org_chart/architecture_diagram/section_marker
    content_quality = Column(String(20), nullable=True)    # complete/placeholder/empty
    speaker_notes = Column(Text, nullable=True)            # slide speaker notes (primary signal source)
    slide_group_id = Column(Integer, nullable=True)        # groups related slides (e.g. section intro + instances)
    slide_group_role = Column(String(20), nullable=True)   # intro/instance/summary

    # Extracted metadata
    mentions_entities = Column(Text)                       # JSON list of entity names detected
    keywords = Column(Text)                                # JSON list of keywords

    # DOM metadata classification (v0.32) — populated by classify_chunk_metadata() at parse time
    # chunk_metadata: JSON with 8 fields (dom_dimension, dom_subdomain, signal_class,
    #   evidence_type, maturity_relevance, doc_section_type, metadata_confidence, rejection_gate_passed)
    chunk_metadata      = Column(Text, nullable=True)      # full JSON metadata object
    metadata_skipped    = Column(Boolean, default=False, nullable=True)  # True when maturity_relevance=0
    metadata_confidence = Column(Float, nullable=True)     # denormalised for query performance

    # Semantic segmentation fields (m051, v0.44)
    ou_mentions          = Column(Text, nullable=True)      # JSON list[OUMention] — OU/OSU detected in passage
    anchor_candidates    = Column(Text, nullable=True)      # JSON list[AnchorCandidate] — DC resolved via DCMapping
    anchor_annotation    = Column(Text, nullable=True)      # JSON AnchorAnnotation (primary_entity, dimension, signals) — v0.44-rev
    attachment_parent_id = Column(Integer, ForeignKey("document_passages.id"), nullable=True)
    email_chain_position = Column(Integer, nullable=True)   # position in email chain (0 = main message)
    email_meta           = Column(Text, nullable=True)      # JSON {from, to, date, subject, ...}

    created_at = Column(DateTime, default=utcnow)

    # Relationships
    document = relationship("ProjectDocument", back_populates="passages")
    evidence_links = relationship("EvidenceLink", back_populates="passage", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Passage doc={self.document_id} p{self.page_number}>"


# ──────────────────────────────────────────────
# Evidence Links (passage → STRADA entity)
# ──────────────────────────────────────────────

EVIDENCE_ENTITY_TYPES = ("business_target", "critical_capability", "business_process", "dom_capability")
EVIDENCE_SOURCES = ("ai_extracted", "analyst_tagged")


class EvidenceLink(Base):
    """
    Links a document passage to a STRADA entity (BT, CC, BP, or DOM capability).
    Can be created by AI extraction or manual analyst tagging.
    Provides the traceability chain: claim → evidence → source document.
    """
    __tablename__ = "evidence_links"

    id = Column(Integer, primary_key=True, autoincrement=True)
    passage_id = Column(Integer, ForeignKey("document_passages.id"), nullable=False, index=True)

    # What entity does this passage relate to?
    entity_type = Column(String(30), nullable=False)      # one of EVIDENCE_ENTITY_TYPES
    entity_id = Column(String(50), nullable=False)        # ProjectNode.id (int as str) or DOMNode.id

    # How was this link created?
    source = Column(String(20), default="ai_extracted")   # ai_extracted or analyst_tagged
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)  # null if AI
    analysis_run_id = Column(Integer, ForeignKey("analysis_runs.id"), nullable=True, index=True)

    # AI confidence
    confidence = Column(Float)                            # 0.0 to 1.0
    relevance_note = Column(Text)                         # why this passage relates to this entity

    created_at = Column(DateTime, default=utcnow)

    # Relationships
    passage = relationship("DocumentPassage", back_populates="evidence_links")
    created_by_user = relationship("User")
    analysis_run = relationship("AnalysisRun")

    def __repr__(self):
        return f"<Evidence passage={self.passage_id} → {self.entity_type}:{self.entity_id}>"


# ══════════════════════════════════════════════
# ANALYSIS RUNS & SCORE PROPOSALS
# ══════════════════════════════════════════════

# ──────────────────────────────────────────────
# Analysis Runs (versioned AI analysis sessions)
# ──────────────────────────────────────────────

RUN_STATUSES = ("pending", "running", "completed", "failed")


class AnalysisRun(Base):
    """
    A versioned analysis session.
    Each run operates on the current document corpus and produces:
    - EvidenceLinks (passage → entity associations)
    - ScoreProposals (suggested matrix cell scores with evidence)

    New documents can be added between runs; each run captures
    the corpus state at execution time. Previous runs are preserved.
    """
    __tablename__ = "analysis_runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    launched_by = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)

    # Version & scope
    run_number = Column(Integer, nullable=False)           # auto-incremented per project
    label = Column(String(200))                            # optional human label ("Post Q3 docs", "Final")
    description = Column(Text)

    # Corpus snapshot: which documents were included
    document_ids = Column(Text)                            # JSON list of document IDs in this run
    document_count = Column(Integer, default=0)
    passage_count = Column(Integer, default=0)             # total passages analyzed
    doc_type_filter = Column(Text, nullable=True)          # JSON list of type slugs — NULL = all types (m012)

    # Target scope
    matrix_type = Column(String(30))                       # bt_cc, cc_bp, bp_dc, dc_re or null for all
    target_entities = Column(Text)                         # JSON: specific entity IDs to analyze, null = all

    # Results
    status = Column(String(20), default="pending")
    evidence_links_created = Column(Integer, default=0)
    score_proposals_created = Column(Integer, default=0)  # legacy — kept for backward compat
    signals_created = Column(Integer, default=0)           # Signal model (v0.14+)
    error_message = Column(Text)

    # Live progress (updated during execution for the progress bar)
    passages_total    = Column(Integer, default=0)   # set at start of run
    passages_done     = Column(Integer, default=0)   # incremented per passage
    cancel_requested  = Column(Boolean, default=False)  # set by /cancel endpoint

    # GAP-02 — glossary grounding toggle (v0.20)
    glossary_grounding_enabled = Column(Boolean, default=True)

    # Temporal Evolution (v0.30)
    collection_run_id = Column(Integer, ForeignKey("collection_runs.id"), nullable=True, index=True)
    # Which CollectionRun this analysis belongs to

    # UX-CORPUS-01 — analysis mode (m062)
    analysis_mode = Column(String(20), nullable=True, default=None)
    # "baselining" | "signal_detection" | None (legacy runs)
    # Default pre-selected from CollectionRun.run_type at creation time:
    #   baseline  → baselining
    #   incremental → signal_detection
    # Analyst can override before launching.

    # V75-1 step 3 (m126): a replay is a shadow run of another run — its signals are seen only in the
    # comparison report and the replay's own page, never in the review, SDRI, matrices, tensions or TIF.
    is_shadow    = Column(Boolean, default=False, nullable=True)
    replay_of_id = Column(Integer, ForeignKey("analysis_runs.id", ondelete="SET NULL"), nullable=True, index=True)

    # Timestamps
    created_at = Column(DateTime, default=utcnow)
    started_at = Column(DateTime)
    completed_at = Column(DateTime)

    # Relationships
    project = relationship("Project")
    launcher = relationship("User")
    score_proposals = relationship("ScoreProposal", back_populates="analysis_run", cascade="all, delete-orphan")
    collection_run  = relationship("CollectionRun", foreign_keys=[collection_run_id])

    def __repr__(self):
        return f"<AnalysisRun #{self.run_number} project={self.project_id}>"


REPLAY_MODES = ("model", "context", "resume", "chronological")
ORDER_RULES = ("upload", "written_asc", "corpus_order", "replay")


class AnalysisRunManifest(Base):
    """V75-1 step 2 (m126, SPEC-arrival-journal-and-replay §5): what a corpus run read, in the order it read it,
    written once at start — passages ``[passage_id, document_id, sha256 of the text sent]``, the order rule, the
    LLM and prompt version, and hashes of the context. The run loop follows it. ``processed`` is the number of
    passages whose document was committed (resume restarts after it); ``passage_notes`` keeps per-passage facts
    a replay needs to separate (retry at a higher temperature, text changed since the original)."""
    __tablename__ = "analysis_run_manifests"

    run_id         = Column(Integer, ForeignKey("analysis_runs.id", ondelete="CASCADE"), primary_key=True)
    passages       = Column(Text, nullable=False)                 # JSON [[passage_id, document_id, sha256], ...]
    order_rule     = Column(String(30), nullable=False, default="corpus_order")
    llm            = Column(Text, nullable=True)                  # JSON backend, model, parameters
    prompt_ver     = Column(String(16), nullable=True)
    context_hashes = Column(Text, nullable=True)                  # JSON {input: sha256}
    replay_of      = Column(Integer, ForeignKey("analysis_runs.id", ondelete="SET NULL"), nullable=True)
    replay_mode    = Column(String(20), nullable=True)            # REPLAY_MODES
    processed      = Column(Integer, default=0)
    passage_notes  = Column(Text, nullable=True)                  # JSON {passage_id: {...}}
    usage          = Column(Text, nullable=True)                  # JSON calls, tokens in / out, retries
    created_at     = Column(DateTime, default=utcnow)


class AnalysisRunContextSnapshot(Base):
    """V75-1 step 2 (m126, §6.2, option B decided 13 December 2026): every context input of the signal prompt, as
    built at run start, compressed JSON. A replay re-injects it."""
    __tablename__ = "analysis_run_context_snapshots"

    run_id          = Column(Integer, ForeignKey("analysis_runs.id", ondelete="CASCADE"), primary_key=True)
    snapshot        = Column(LargeBinary, nullable=False)          # zlib-compressed JSON
    sha256          = Column(String(64), nullable=False)
    embedding_model = Column(String(200), nullable=True)
    created_at      = Column(DateTime, default=utcnow)


# ──────────────────────────────────────────────
# Score Proposals (AI-suggested matrix scores)
# ──────────────────────────────────────────────

CONFIDENCE_LEVELS = ("high", "medium", "low")
PROPOSAL_STATUSES = ("proposed", "validated", "amended", "rejected")


class ScoreProposal(Base):
    """
    An AI-generated score suggestion for a matrix cell.
    Attached to an AnalysisRun with supporting evidence.

    The proposal is a *suggestion* — analysts validate, amend, or reject it.
    Multiple analysts can review the same proposal (collaborative review).
    The final accepted score is written to ImpactEdge by the analyst.
    """
    __tablename__ = "score_proposals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    analysis_run_id = Column(Integer, ForeignKey("analysis_runs.id"), nullable=False, index=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)

    # Which matrix cell?
    matrix_type = Column(String(20), nullable=False)       # bt_cc, cc_bp, bp_dc, dc_re
    source_entity_id = Column(String(50), nullable=False)  # row entity (e.g., BT node id)
    target_entity_id = Column(String(50), nullable=False)  # column entity (e.g., CC node id)

    # AI suggestion
    proposed_score = Column(Integer, nullable=False)       # 0-4 impact scale
    confidence_level = Column(String(10), default="medium") # high, medium, low
    reasoning = Column(Text)                               # AI explanation of why this score

    # Supporting evidence (references to evidence_links)
    evidence_link_ids = Column(Text)                       # JSON list of EvidenceLink IDs
    evidence_count = Column(Integer, default=0)
    evidence_summary = Column(Text)                        # AI-generated summary of evidence

    # Review state
    status = Column(String(20), default="proposed")        # proposed → validated/amended/rejected
    final_score = Column(Integer)                          # the score after analyst review (may differ)

    # ── Score Bridge fields ────────────────────────────────────────────────
    applied_at = Column(DateTime, nullable=True)           # when arbitration action was taken
    applied_by = Column(String(100), nullable=True)        # analyst username
    application_action = Column(String(20), nullable=True) # applied / kept / merged

    created_at = Column(DateTime, default=utcnow)

    # Relationships
    analysis_run = relationship("AnalysisRun", back_populates="score_proposals")
    reviews = relationship("ProposalReview", back_populates="proposal", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<ScoreProposal {self.matrix_type} {self.source_entity_id}→{self.target_entity_id}: {self.proposed_score}>"


# ──────────────────────────────────────────────
# Proposal Reviews (analyst validation workflow)
# ──────────────────────────────────────────────

REVIEW_DECISIONS = ("validated", "amended", "rejected")


class ProposalReview(Base):
    """
    An analyst's review of a ScoreProposal.
    Multiple analysts can review the same proposal.
    Each review records the decision, optional amended score, and commentary.
    """
    __tablename__ = "proposal_reviews"

    id = Column(Integer, primary_key=True, autoincrement=True)
    proposal_id = Column(Integer, ForeignKey("score_proposals.id"), nullable=False, index=True)
    reviewer_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)

    # Decision
    decision = Column(String(20), nullable=False)          # validated, amended, rejected
    amended_score = Column(Integer)                        # only if decision = amended
    comment = Column(Text)                                 # analyst's rationale

    # Additional evidence the analyst wants to cite
    additional_evidence_ids = Column(Text)                 # JSON: extra EvidenceLink IDs
    additional_notes = Column(Text)                        # free-text analyst notes

    created_at = Column(DateTime, default=utcnow)

    # Relationships
    proposal = relationship("ScoreProposal", back_populates="reviews")
    reviewer = relationship("User")

    def __repr__(self):
        return f"<Review proposal={self.proposal_id} by={self.reviewer_id}: {self.decision}>"


# ──────────────────────────────────────────────
# Node Proposals (AI-detected structural signals)
# ──────────────────────────────────────────────

NODE_PROPOSAL_STATUSES = ("proposed", "validated", "reformulated", "rejected")
NODE_PROPOSAL_ACTIONS = ("create", "enrich")
STRADA_LEVELS_ALL = ("BT", "CC", "BP", "DC", "RE")


class NodeProposal(Base):
    """
    An AI-detected structural signal: a passage that suggests a new STRADA node
    should be created, or an existing node's description should be enriched.

    Two action types:
    - "create": passage describes an entity not yet in the project model
    - "enrich": passage provides additional context for an existing node

    For DC level, "create" means activating a DOMNode in the project taxonomy,
    not creating a free node outside the DOM.

    Description enrichment uses RTF-style lineage format:
    existing description + separator + source info + AI contribution.
    """
    __tablename__ = "node_proposals"

    id                  = Column(Integer, primary_key=True, autoincrement=True)
    analysis_run_id     = Column(Integer, ForeignKey("analysis_runs.id"), nullable=False, index=True)
    project_id          = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)

    # Signal context
    source_passage_id   = Column(Integer, ForeignKey("document_passages.id"), nullable=True, index=True)
    raw_excerpt         = Column(Text)          # exact text that triggered the signal
    temporality         = Column(String(20))    # past/present/planned/uncertain
    ppsd_dimension      = Column(String(10))    # people/process/system/data
    motivation          = Column(String(30))    # risk/lost_value/value_capture/constraint/opportunity
    direction           = Column(String(20))    # reinforcement/degradation/uncertain
    ai_confidence       = Column(String(10))    # high/medium/low
    glossary_terms_matched = Column(Text)       # JSON list of glossary terms that informed this signal

    # Structural signal
    target_level        = Column(String(5), nullable=False)   # BT/CC/BP/DC/RE
    action_type         = Column(String(10), nullable=False)  # create/enrich

    # For "enrich": existing node that was recognised
    existing_node_id    = Column(String(50), nullable=True)   # ProjectNode.id or DOMNode.id
    existing_node_type  = Column(String(20), nullable=True)   # project_node / dom_node

    # AI proposal
    proposed_name       = Column(String(300), nullable=True)  # null if enrich
    proposed_desc       = Column(Text, nullable=True)         # AI-generated description / enrichment text
    parent_node_id      = Column(String(50), nullable=True)   # suggested hierarchy (BT/CC/BP)

    # Review state
    status              = Column(String(20), default="proposed")
    final_name          = Column(String(300), nullable=True)  # analyst correction of name
    final_desc          = Column(Text, nullable=True)         # analyst-arbitrated description

    # Result after validation
    created_node_id     = Column(String(50), nullable=True)   # ID of created ProjectNode / activated DOMNode
    created_node_type   = Column(String(20), nullable=True)   # project_node / dom_activation

    # Lineage / audit
    applied_at          = Column(DateTime, nullable=True)
    applied_by          = Column(String(100), nullable=True)
    application_action  = Column(String(20), nullable=True)   # validated/reformulated/rejected

    created_at          = Column(DateTime, default=utcnow)

    # Relationships
    analysis_run        = relationship("AnalysisRun", backref="node_proposals")
    source_passage      = relationship("DocumentPassage")

    def __repr__(self):
        return f"<NodeProposal {self.action_type} {self.target_level}: {self.proposed_name or self.existing_node_id}>"


# ══════════════════════════════════════════════
# SIGNAL MODEL (v0.14) — unified analytical unit
# ══════════════════════════════════════════════

# Signal vocabularies live with the Signal model; re-exported here for legacy imports.
from core.models.signals import (  # noqa: E402,F401
    SIGNAL_PPSD, SIGNAL_TEMPORALITIES, SIGNAL_MOTIVATIONS, SIGNAL_DIRECTIONS, SIGNAL_AI_CONFIDENCE,
    SIGNAL_STATUSES, SIGNAL_INTENSITIES, SIGNAL_CLASSES, SIGNAL_TEMPORAL_STATUSES,
    SIGNAL_ASSERTION_TYPES, SIGNAL_STRONG_CLASSES,
)


