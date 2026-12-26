"""BT / CC / BP assessment inferred from the document collections (decision of 17 November 2026).

The organisation defines its Business Targets, Critical Capabilities and Business Processes outside
the data organisational unit. When a passage STATES where an element stands, the level wanted,
why, or who carries it, the signal proposes it; it reaches the node only when the analyst
validates the signal, and keeps its lineage (source in the note, evidence link, node history).
"""
from core.models import (
    AnalysisRun, DocumentPassage, EvidenceLink, NodeHistory, Project, ProjectDocument, ProjectNode,
    Signal, Stakeholder, User,
)
from core.pipeline.signal_service import (
    NODE_DETECTION_SYSTEM_PROMPT, NODE_DETECTION_USER_PROMPT, extract_node_assessment,
)

X = {"X-Requested-With": "XMLHttpRequest"}


# ── extraction from the model output ──────────────────────────────────────────

def test_only_stated_valid_values_for_bt_cc_bp_are_kept():
    raw = {"target_level": "CC", "current_level": "Basic", "current_level_why": "  Pricing   runs on spreadsheets. ",
           "target_level_wanted": "on par", "target_level_why": "Needed for the 2027 margin target.",
           "carried_by": "Ann Head"}
    assert extract_node_assessment(raw) == {
        "assess_current_level": "basic", "assess_current_note": "Pricing runs on spreadsheets.",
        "assess_target_level": "on_par", "assess_target_note": "Needed for the 2027 margin target.",
        "assess_carried_by": "Ann Head"}
    # a 1-to-5 value, a "why" without its level, a team or a long sentence instead of a name: dropped
    assert extract_node_assessment({"target_level": "BT", "current_level": "3", "current_level_why": "x",
                                    "target_level_wanted": None, "carried_by": "the Finance team of 2026"}) == {}
    assert extract_node_assessment({"target_level": "BP", "carried_by": "Head of Claims Operations Europe North"}) == {}
    # never for DC or RE
    assert extract_node_assessment({"target_level": "DC", "current_level": "basic", "carried_by": "Ann Head"}) == {}
    assert extract_node_assessment(None) == {}


def test_the_prompt_asks_for_stated_values_only_and_its_version_covers_the_schema():
    assert "target_level_wanted" in NODE_DETECTION_USER_PROMPT and "never infer" in NODE_DETECTION_USER_PROMPT
    from core.pipeline.signal_service import _compute_prompt_version
    assert _compute_prompt_version(NODE_DETECTION_SYSTEM_PROMPT + NODE_DETECTION_USER_PROMPT) != \
        _compute_prompt_version(NODE_DETECTION_SYSTEM_PROMPT)


# ── application on validation ─────────────────────────────────────────────────

def _world(db, name):
    user = db.query(User).first()
    p = Project(name=name)
    db.add(p)
    db.commit()
    doc = ProjectDocument(project_id=p.id, uploaded_by=user.id, filename="strategy.pdf", title="Strategy 2027", document_date="2026-09",
                          status="analysed")
    db.add(doc)
    db.commit()
    passage = DocumentPassage(document_id=doc.id, content="Pricing, led by Ann Head, is basic today ...", page_number=4)
    run = AnalysisRun(project_id=p.id, launched_by=user.id, run_number=1)
    db.add_all([passage, run])
    db.commit()
    return p, passage, run


def _signal(db, p, passage, run, **kw):
    sig = Signal(project_id=p.id, analysis_run_id=run.id, source_passage_id=passage.id, description="Pricing",
                 ppsd_dimension="process", status="proposed", action_type="create", target_level="CC",
                 proposed_name="Pricing", proposed_desc="Pricing capability.", **kw)
    db.add(sig)
    db.commit()
    return sig


def test_validating_the_signal_creates_the_node_with_its_assessment_and_lineage(auth_client, db_session):
    p, passage, run = _world(db_session, "Assessment from documents")
    db_session.add(Stakeholder(project_id=p.id, full_name="Ann Head", data_role="Other", status="active"))
    db_session.commit()
    sig = _signal(db_session, p, passage, run, assess_current_level="basic",
                  assess_current_note="Pricing runs on spreadsheets.", assess_target_level="on_par",
                  assess_target_note="Needed for the margin target.", assess_carried_by="Ann Head")

    page = auth_client.get(f"/projects/{p.id}/documents/analysis/{run.id}/review", headers=X)
    assert page.status_code == 200                               # the summary is shown before validation
    assert 'data-assess-cur="basic"' in page.text and "👤 Ann Head" in page.text and 'id="rf-assess-group"' in page.text

    r = auth_client.post(f"/projects/{p.id}/documents/signals/{sig.id}/validate", headers=X, follow_redirects=False)
    assert r.status_code in (200, 303)
    db_session.expire_all()
    sig = db_session.get(Signal, sig.id)
    node = db_session.get(ProjectNode, int(sig.created_node_id))
    assert (node.level, node.current_level, node.target_level) == ("critical_capability", "basic", "on_par")
    assert node.current_note == "Pricing runs on spreadsheets. [Source: Strategy 2027, p. 4]"
    assert node.target_note.endswith("[Source: Strategy 2027, p. 4]")
    ann = db_session.query(Stakeholder).filter_by(project_id=p.id, full_name="Ann Head").one()
    assert node.carried_by_stakeholder_id == ann.id                     # matched, not duplicated
    link = db_session.query(EvidenceLink).filter_by(entity_type="critical_capability", entity_id=str(node.id)).one()
    assert link.passage_id == passage.id and "current_level" in link.relevance_note
    assert db_session.query(NodeHistory).filter(NodeHistory.node_id == node.id,
                                                NodeHistory.change_reason.like(f"%signal #{sig.id}%")).count() == 1


def test_the_analyst_corrects_or_removes_the_assessment_when_reformulating(auth_client, db_session):
    p, passage, run = _world(db_session, "Assessment corrected")
    sig = _signal(db_session, p, passage, run, assess_current_level="basic", assess_target_level="leading",
                  assess_carried_by="Bob Newcomer")
    form = {"final_name": "Pricing", "final_desc": "Pricing capability.", "assess_form": "1",
            "assess_current_level": "basic", "assess_current_note": "Confirmed in the steering committee",
            "assess_target_level": "on_par", "assess_target_note": "", "assess_carried_by": "Bob Newcomer"}
    r = auth_client.post(f"/projects/{p.id}/documents/signals/{sig.id}/reformulate", data=form, headers=X,
                         follow_redirects=False)
    assert r.status_code in (200, 303)
    db_session.expire_all()
    sig = db_session.get(Signal, sig.id)
    node = db_session.get(ProjectNode, int(sig.created_node_id))
    assert (node.current_level, node.target_level) == ("basic", "on_par")         # the correction wins
    assert node.current_note.startswith("Confirmed in the steering committee [Source:")
    assert node.target_note == "[Source: Strategy 2027, p. 4]"                    # no why, still the source
    assert sig.assess_target_level == "on_par"                                     # the signal records what was validated
    bob = db_session.query(Stakeholder).filter_by(project_id=p.id, full_name="Bob Newcomer").one()
    assert node.carried_by_stakeholder_id == bob.id and bob.source == "ai_proposal"

    # removing everything in the dialog applies nothing
    sig2 = _signal(db_session, p, passage, run, assess_current_level="leading")
    auth_client.post(f"/projects/{p.id}/documents/signals/{sig2.id}/reformulate", headers=X, follow_redirects=False,
                     data={"final_name": "Quoting", "final_desc": "x", "assess_form": "1", "assess_current_level": ""})
    db_session.expire_all()
    node2 = db_session.get(ProjectNode, int(db_session.get(Signal, sig2.id).created_node_id))
    assert node2.current_level is None


def test_nothing_is_applied_to_a_dc_or_an_unassessed_signal(db_session):
    from packages.documents.services.node_assessment_service import apply_signal_assessment
    p, passage, run = _world(db_session, "No assessment")
    re_ = ProjectNode(project_id=p.id, level="realization", name="Hub")
    cc = ProjectNode(project_id=p.id, level="critical_capability", name="Claims")
    db_session.add_all([re_, cc])
    db_session.commit()
    sig = _signal(db_session, p, passage, run, assess_current_level="basic")
    assert apply_signal_assessment(db_session, sig=sig, node=re_, analyst="a")["applied"] == []
    plain = _signal(db_session, p, passage, run)
    assert apply_signal_assessment(db_session, sig=plain, node=cc, analyst="a")["applied"] == []
    assert db_session.get(ProjectNode, cc.id).current_level is None
