"""DC readiness (F-06, SPEC-dc-readiness.md): project layer of the readiness profiles, and the
acceptance of the risk of using a DC below the readiness its Critical Capabilities expect."""
from core.timeutil import utcnow

from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint

from packages.core.models.base import Base

READINESS_LEVELS = ("basic", "on_par", "leading")              # the levels a profile is defined for
PROFILE_MIN_LEVELS = ("absent", "basic", "on_par", "leading")  # a minimum on a PPSD dimension
RISK_NATURES = ("regulatory", "financial", "operational", "reputational", "other")


class ReadinessProfile(Base):
    """Project refinement of the necessary and sufficient PPSD profile of a readiness level of a DC.
    Overrides the taxonomy default (or the generic profile) for that DC and level."""
    __tablename__ = "readiness_profiles"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    dc_anchor_id = Column(String(50), ForeignKey("dom_nodes.id"), nullable=False, index=True)
    level = Column(String(20), nullable=False)               # basic | on_par | leading
    min_people = Column(String(20), nullable=True)           # NULL = no minimum on the dimension
    min_process = Column(String(20), nullable=True)
    min_system = Column(String(20), nullable=True)
    min_data = Column(String(20), nullable=True)
    why = Column(Text, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (UniqueConstraint("project_id", "dc_anchor_id", "level", name="uq_readiness_profile"),)


class RiskAcceptance(Base):
    """A responsible person of the organisation accepts the risk of using a DC below its required
    readiness. Everything can be accepted (regulatory included); an acceptance always expires."""
    __tablename__ = "risk_acceptances"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    dc_anchor_id = Column(String(50), ForeignKey("dom_nodes.id"), nullable=False, index=True)
    required_level = Column(String(20), nullable=True)       # snapshot at acceptance
    attained_level = Column(String(20), nullable=True)
    gap = Column(Text, nullable=True)                        # JSON {dimension: [current, minimum]}
    exposure = Column(Text, nullable=True)                   # JSON {cc: [...], bp: [...], bt: [...], downstream: [...]}
    statement = Column(Text, nullable=False)                 # the risk, in words
    nature = Column(String(20), nullable=False, default="operational")
    compensating_measures = Column(Text, nullable=True)
    owner_stakeholder_id = Column(Integer, ForeignKey("stakeholders.id"), nullable=True)
    accepted_by_stakeholder_id = Column(Integer, ForeignKey("stakeholders.id"), nullable=False)
    accepted_by_ou_id = Column(Integer, ForeignKey("org_units.id"), nullable=True)
    evidence_document_id = Column(Integer, ForeignKey("project_documents.id"), nullable=True)
    accepted_on = Column(Date, nullable=False)
    valid_until = Column(Date, nullable=False)
    covers_inherited = Column(Boolean, nullable=False, default=False)
    decision_case_id = Column(Integer, ForeignKey("decision_cases.id"), nullable=True)
    status = Column(String(20), nullable=False, default="active")   # active | withdrawn
    withdrawn_at = Column(DateTime, nullable=True)
    withdraw_reason = Column(Text, nullable=True)
    recorded_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)


RELATION_ACTIONS = ("add", "remove", "reweight")
REFINEMENT_STATUSES = ("proposed", "accepted", "rejected")   # proposals come from AI extraction or drift learning
REFINEMENT_ORIGINS = ("manual", "ai_extraction", "drift", "migrated")


class DCRelationRefinement(Base):
    """Project layer of the DC-DC relations (the taxonomy layer is the validated DCDOMEdge rows, loaded
    from the DOM OWL since v2.3: dom:DCRelation and dom:EnablerContribution).

    add       a relation the taxonomy does not know
    remove    a taxonomy relation that does not hold here
    reweight  change the weight of a taxonomy relation
    A precedence relation (depends_on) may carry a readiness condition: the dependent DC cannot be
    ready at ``for_level`` unless the DC it depends on is ready at least at ``min_source_level``."""
    __tablename__ = "dc_relation_refinements"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    source_dc_id = Column(String(50), ForeignKey("dom_nodes.id"), nullable=False)
    target_dc_id = Column(String(50), ForeignKey("dom_nodes.id"), nullable=False)
    relation_type = Column(String(30), nullable=False)
    action = Column(String(10), nullable=False, default="add")
    weight = Column(Integer, nullable=True)
    for_level = Column(String(20), nullable=True)           # readiness condition (depends_on only)
    min_source_level = Column(String(20), nullable=True)
    why = Column(Text, nullable=False)
    # Only "accepted" refinements are in force. AI extraction and drift learning create "proposed"
    # ones that an analyst accepts or rejects (a rejected proposal is kept so it is not proposed again).
    status = Column(String(20), nullable=False, default="accepted")
    origin = Column(String(20), nullable=False, default="manual")
    excerpt = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("project_id", "source_dc_id", "target_dc_id", "relation_type",
                                       name="uq_dc_relation_refinement"),)


# ── Proposals to change the DOM reference (V75-8, m127, SPEC-reference-relation-proposals) ───────────────
PROPOSAL_OBJECTS = ("relation", "prerequisite", "readiness_profile")
PROPOSAL_KINDS = ("does_not_hold", "mistyped", "weight", "missing", "level")
REFERENCE_PROPOSAL_STATUSES = ("proposed", "sent", "pooled", "accepted", "declined")


class ReferenceProposal(Base):
    """A proposal to the author of the DOM model to change its reference layer: a relation that does not hold,
    is mistyped or misweighted, a missing relation, a default prerequisite (C-07) or a readiness profile (C-08).
    Decided 15 December 2026: nobody in an installation changes the reference; the semantic engineer (also an
    analyst or an admin) proposes with evidence, the author decides in an OWL release. ``reason`` and ``evidence``
    stay in the installation; only ``pool_reason`` and the DOM ids leave it, in the pool pack."""
    __tablename__ = "reference_proposals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True)
    object = Column(String(20), nullable=False, default="relation")          # PROPOSAL_OBJECTS
    kind = Column(String(20), nullable=False)                                # PROPOSAL_KINDS
    source_dc_id = Column(String(50), ForeignKey("dom_nodes.id"), nullable=False)
    target_dc_id = Column(String(50), ForeignKey("dom_nodes.id"), nullable=True)
    relation_type = Column(String(30), nullable=True)
    proposed_type = Column(String(30), nullable=True)
    proposed_weight = Column(Integer, nullable=True)
    proposed_level = Column(Text, nullable=True)                             # JSON {dimension: level}
    reason = Column(Text, nullable=False)
    pool_reason = Column(Text, nullable=True)
    evidence = Column(Text, nullable=True)                                   # JSON
    status = Column(String(20), nullable=False, default="proposed", index=True)
    pool_ref = Column(String(40), nullable=True)
    owl_version_closed = Column(String(40), nullable=True)
    proposed_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)
    sent_at = Column(DateTime, nullable=True)
    decided_at = Column(DateTime, nullable=True)
    decided_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    decision_note = Column(Text, nullable=True)
    # m129 — the exchange (proposal_exchange_service): shared with every semantic engineer, then the CDO, then the author
    shared_at = Column(DateTime, nullable=True)
    shared_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    submitted_at = Column(DateTime, nullable=True)
    submitted_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    cdo_decision = Column(String(20), nullable=True)                         # validated | returned
    cdo_at = Column(DateTime, nullable=True)
    cdo_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    cdo_note = Column(Text, nullable=True)                                   # stays in the project



OPINIONS = ("confirm", "contest", "none")


class ProposalOpinion(Base):
    """What another project's semantic engineers say of a shared proposal: one opinion per project (m129)."""
    __tablename__ = "proposal_opinions"
    __table_args__ = (UniqueConstraint("proposal_id", "project_id", name="uq_proposal_opinion"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    proposal_id = Column(Integer, ForeignKey("reference_proposals.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    opinion = Column(String(10), nullable=False)                             # OPINIONS
    reason = Column(Text, nullable=True)                                     # required to contest; read by all
    updated_at = Column(DateTime, default=utcnow)


class ProposalMessage(Base):
    """A note (read in its writer's project only) or a message between semantic engineers (m129)."""
    __tablename__ = "proposal_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    proposal_id = Column(Integer, ForeignKey("reference_proposals.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    recipient_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    kind = Column(String(10), nullable=False, default="message")             # note | message
    body = Column(Text, nullable=False)
    removed = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=utcnow)
