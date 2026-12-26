"""Expert diagnosis (SPEC-expert-diagnosis.md, lots X-2 and X-3).

X-2  Pattern catalogue of the project (starts empty, built by the Data Office), assessments that select
     patterns with a why, and the hypotheses they generate, confirmed or refuted by the analyst.
X-3  Versioned rule base (default rules copied on first use), diagnosis runs and their findings.

The OWL stays neutral: everything here is project data. Nothing here writes a DC state indicator,
approves a realization or accepts a risk.
"""
from core.timeutil import utcnow

from sqlalchemy import Numeric, Boolean, Column, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint

from packages.core.models.base import Base

PATTERN_KINDS = ("context", "starting_position", "external_change")
SIGNATURE_ROLES = ("typically_weak", "typically_solid", "adds_scope")
ASSESSMENT_STATUSES = ("draft", "confirmed", "superseded")
VERDICTS = ("unknown", "confirmed", "refuted")
SEVERITIES = ("low", "medium", "high", "critical")
FINDING_STATUSES = ("open", "addressed", "dismissed")


class DiagPattern(Base):
    """A situation the Data Office recognises: a transformation context, a starting position or an
    external change (regulation, threat, ESG demand). Per project; a project starts with none."""
    __tablename__ = "diag_patterns"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    kind = Column(String(20), nullable=False)                 # PATTERN_KINDS
    name = Column(String(200), nullable=False)
    category = Column(String(100), nullable=True)
    jurisdiction = Column(String(100), nullable=True)
    description = Column(Text, nullable=True)
    source_note = Column(Text, nullable=True)                 # where this knowledge comes from
    archived = Column(Boolean, nullable=False, default=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class DiagPatternObligation(Base):
    """What an external change obliges the organisation to do, on which capabilities, by when."""
    __tablename__ = "diag_pattern_obligations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    pattern_id = Column(Integer, ForeignKey("diag_patterns.id"), nullable=False, index=True)
    obligation = Column(String(300), nullable=False)
    what_to_do = Column(Text, nullable=True)
    evidence_expected = Column(Text, nullable=True)
    target_anchors = Column(Text, nullable=False, default="[]")    # JSON list of DOM node ids
    required_level = Column(String(20), nullable=False, default="basic")   # readiness the targets must reach
    due_date = Column(Date, nullable=True)                         # entered by the analyst


class DiagPatternSignature(Base):
    """A capability a pattern typically finds weak or solid, or adds to the scope, with a why."""
    __tablename__ = "diag_pattern_signatures"

    id = Column(Integer, primary_key=True, autoincrement=True)
    pattern_id = Column(Integer, ForeignKey("diag_patterns.id"), nullable=False, index=True)
    dc_anchor_id = Column(String(50), ForeignKey("dom_nodes.id"), nullable=False)
    role = Column(String(20), nullable=False)                 # SIGNATURE_ROLES
    why = Column(Text, nullable=False)

    __table_args__ = (UniqueConstraint("pattern_id", "dc_anchor_id", "role", name="uq_diag_signature"),)


class DiagAssessment(Base):
    """One assessment of the project: the patterns the Data Office selected, each with a why. Kept,
    never overwritten, so successive diagnoses stay comparable (draft → confirmed → superseded)."""
    __tablename__ = "diag_profiles"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    assessed_on = Column(Date, nullable=False)
    status = Column(String(20), nullable=False, default="draft")    # ASSESSMENT_STATUSES
    selected = Column(Text, nullable=False, default="[]")           # JSON [{"pattern_id", "why"}]
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)
    confirmed_at = Column(DateTime, nullable=True)


class DiagHypothesis(Base):
    """"This capability is typically weak (or solid) here", generated from a selected pattern, then
    confirmed or refuted by the analyst, ideally with a document. A verdict never sets a level."""
    __tablename__ = "diag_hypotheses"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    assessment_id = Column(Integer, ForeignKey("diag_profiles.id"), nullable=False, index=True)
    pattern_id = Column(Integer, ForeignKey("diag_patterns.id"), nullable=False)
    dc_anchor_id = Column(String(50), ForeignKey("dom_nodes.id"), nullable=False)
    expected = Column(String(10), nullable=False)             # weak | solid
    verdict = Column(String(10), nullable=False, default="unknown")  # VERDICTS
    verdict_note = Column(Text, nullable=True)
    evidence_document_id = Column(Integer, ForeignKey("project_documents.id"), nullable=True)
    decided_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    decided_at = Column(DateTime, nullable=True)

    __table_args__ = (UniqueConstraint("assessment_id", "pattern_id", "dc_anchor_id", "expected",
                                       name="uq_diag_hypothesis"),)


class DiagRule(Base):
    """A rule of the project's rule base. A change is a new version; the previous one is closed."""
    __tablename__ = "diag_rules"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    rule_id = Column(String(10), nullable=False)              # D-01 ... D-07
    version = Column(Integer, nullable=False, default=1)
    enabled = Column(Boolean, nullable=False, default=True)
    severity = Column(String(10), nullable=True)              # NULL: the rule decides per finding
    params = Column(Text, nullable=False, default="{}")       # JSON
    why = Column(Text, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)
    superseded_at = Column(DateTime, nullable=True)


class DiagRun(Base):
    """One diagnosis run: the assessment and the rule versions it used."""
    __tablename__ = "diag_runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    assessment_id = Column(Integer, ForeignKey("diag_profiles.id"), nullable=True)
    rules = Column(Text, nullable=False, default="{}")        # JSON {rule_id: version}
    summary = Column(Text, nullable=False, default="{}")      # JSON counts
    run_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    run_at = Column(DateTime, default=utcnow)


class DiagFinding(Base):
    """What a rule concluded, with the facts it used. Its status is carried to the next run when the
    same finding (same key) comes back."""
    __tablename__ = "diag_findings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("diag_runs.id"), nullable=False, index=True)
    rule_id = Column(String(10), nullable=False)
    rule_version = Column(Integer, nullable=False)
    key = Column(String(300), nullable=False)                 # rule + anchors: identity across runs
    dc_anchor_id = Column(String(50), nullable=True)
    related = Column(Text, nullable=False, default="[]")      # JSON list of DOM node ids
    facts = Column(Text, nullable=False, default="{}")        # JSON: the inputs used
    severity = Column(String(10), nullable=False)
    message = Column(Text, nullable=False)
    status = Column(String(10), nullable=False, default="open")     # FINDING_STATUSES
    status_why = Column(Text, nullable=True)
    decided_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    decided_at = Column(DateTime, nullable=True)


# ── X-4 Sequencing (SPEC §7) ─────────────────────────────────────────────────

class DiagSequence(Base):
    """One sequencing run: increments layered into waves by their start thresholds (no tunnel effect)."""
    __tablename__ = "diag_sequences"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    assessment_id = Column(Integer, ForeignKey("diag_profiles.id"), nullable=True)
    params = Column(Text, nullable=False, default="{}")       # JSON: capacity cap, threshold, rule versions
    summary = Column(Text, nullable=False, default="{}")      # JSON: waves, increments, clusters, warnings
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)


class DiagWave(Base):
    """A wave of a sequence: the increments that can start together, with why and the constraints applied."""
    __tablename__ = "diag_waves"

    id = Column(Integer, primary_key=True, autoincrement=True)
    sequence_id = Column(Integer, ForeignKey("diag_sequences.id"), nullable=False, index=True)
    number = Column(Integer, nullable=False)
    increments = Column(Text, nullable=False, default="[]")   # JSON [{dc, from, to, dimensions, reason, ...}]
    constraints = Column(Text, nullable=False, default="[]")  # JSON [text]


class DiagStartArbitration(Base):
    """
    The analyst's arbitration of one start condition (author, 30 Nov 2026: every prerequisite holds — AND —
    "sous réserve du nécessaire et suffisant arbitré par un analyste").

    For the increment of ``target_dc`` to ``for_level``, the enabler ``enabler_dc`` must hold ``min_level``;
    ``min_level`` NULL means "not necessary for this step". It overrides the default rule and the project
    refinements for that step only, and can also make necessary a relation the engine does not gate (a data flow,
    a contribution below the threshold). A new arbitration supersedes the previous one; the history is kept.
    """
    __tablename__ = "diag_start_arbitrations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    enabler_dc = Column(String(50), nullable=False)
    target_dc = Column(String(50), nullable=False)
    for_level = Column(String(20), nullable=False)              # basic | on_par | leading
    min_level = Column(String(20), nullable=True)               # NULL = not necessary for this step
    perimeter = Column(String(200), nullable=True)              # m117: sufficient on this perimeter only
    why = Column(Text, nullable=False)
    decided_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    decided_at = Column(DateTime, default=utcnow)
    superseded_at = Column(DateTime, nullable=True)


REVERSIBILITY = ("easy", "hard")


class DiagIncrementEstimate(Base):
    """
    The analyst's estimate of one increment (a capability moving to one level): duration in months, build cost,
    and how hard it is to reverse (DOM-DL P5). Without an estimate an increment lasts one wave and has no cost.
    A new estimate supersedes the previous one; the history and the why are kept (m117).
    """
    __tablename__ = "diag_increment_estimates"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    dc_anchor_id = Column(String(50), nullable=False)
    to_level = Column(String(20), nullable=False)               # basic | on_par | leading
    months = Column(Integer, nullable=True)                     # 1-60
    cost = Column(Numeric(14, 2), nullable=True)
    currency = Column(String(3), nullable=True)
    reversibility = Column(String(10), nullable=True)           # easy | hard
    why = Column(Text, nullable=False)
    decided_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    decided_at = Column(DateTime, default=utcnow)
    superseded_at = Column(DateTime, nullable=True)


# ── X-5 Risk register (SPEC §8) ──────────────────────────────────────────────

RISK_NATURES = ("regulatory", "financial", "operational", "reputational", "other")
RISK_STATUSES = ("open", "treated", "accepted", "closed")


class DiagRiskScale(Base):
    """The project's risk scale: bands, appetite and evidence window. A change is a new version."""
    __tablename__ = "diag_risk_scales"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    version = Column(Integer, nullable=False, default=1)
    params = Column(Text, nullable=False, default="{}")       # JSON: bands, appetite, evidence_window_months
    why = Column(Text, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)
    superseded_at = Column(DateTime, nullable=True)


class DiagRisk(Base):
    """A risk of the register: computed probability and impact with their components, and the analyst's
    override (always with a why). Acceptance goes through the existing RiskAcceptance."""
    __tablename__ = "diag_risks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    key = Column(String(300), nullable=True)                  # finding key for generated risks
    finding_id = Column(Integer, ForeignKey("diag_findings.id"), nullable=True, index=True)
    statement = Column(Text, nullable=False)
    nature = Column(String(20), nullable=False, default="operational")   # RISK_NATURES
    due_date = Column(Date, nullable=True)                    # regulatory deadline, when there is one
    dc_anchor_id = Column(String(50), nullable=True, index=True)
    probability = Column(Integer, nullable=False, default=1)  # computed, 1-5
    impact = Column(Integer, nullable=False, default=1)       # computed, 1-5
    components = Column(Text, nullable=False, default="{}")   # JSON: P and I components, formula inputs
    probability_override = Column(Integer, nullable=True)
    impact_override = Column(Integer, nullable=True)
    override_why = Column(Text, nullable=True)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    status = Column(String(10), nullable=False, default="open")          # RISK_STATUSES
    acceptance_id = Column(Integer, ForeignKey("risk_acceptances.id"), nullable=True)
    decision_case_id = Column(Integer, ForeignKey("decision_cases.id"), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


# ── X-7 AI suggestions (SPEC §10) — proposals only, never verdicts ──────────

AI_SUGGESTION_KINDS = ("hypothesis_evidence", "pattern", "narrative")


class DiagAISuggestion(Base):
    """What the AI proposed, with its quote, provenance and capped confidence. The analyst decides."""
    __tablename__ = "diag_ai_suggestions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    kind = Column(String(30), nullable=False)                 # AI_SUGGESTION_KINDS
    hypothesis_id = Column(Integer, ForeignKey("diag_hypotheses.id"), nullable=True, index=True)
    pattern_id = Column(Integer, ForeignKey("diag_patterns.id"), nullable=True)
    stance = Column(String(12), nullable=True)                # supports | contradicts | suggests
    content = Column(Text, nullable=False)                    # proposal text or narrative
    quote = Column(Text, nullable=True)                       # literal excerpt from the source
    document_id = Column(Integer, ForeignKey("project_documents.id"), nullable=True)
    passage_id = Column(Integer, ForeignKey("document_passages.id"), nullable=True)
    confidence = Column(String(10), nullable=True)            # low | medium | high (capped)
    provenance = Column(Text, nullable=False, default="{}")   # JSON: backend, model, prompt version
    status = Column(String(10), nullable=False, default="open")          # open | used | ignored
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)
