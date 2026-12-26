"""V75-8 — proposals to change the DOM reference (SPEC-reference-relation-proposals, decided 15 December 2026):
the semantic engineer proposes, nobody changes the reference or a project's relations from a proposal, the field
evidence counts projects, the export marks proposals sent, the pool pack carries no confidential text, and an OWL
load carrying an accepted change closes it."""
import csv
import io
import json

import pytest

from core.models import DCDOMEdge, DCRelationRefinement, DOMNode, Project, ReferenceProposal
from packages.integration.tests.test_semantic_journey import _login, _post, w  # noqa: F401 — fixture
from packages.readiness.services import reference_proposal_service as rps
from packages.readiness.services import relations_service as rs

DQ, MD = "SJ.L3.DQ", "SJ.L3.MD"


@pytest.fixture
def ref(db_session, w):  # noqa: F811
    if rps.reference_edge(db_session, DQ, MD, "depends_on") is None:
        db_session.add(DCDOMEdge(source_dc_id=DQ, target_dc_id=MD, relation_type="depends_on", weight=3,
                                 direction="unidirectional", source_section="OWL", status="validated"))
        db_session.commit()
    return w


def test_a_semantic_engineer_flags_and_proposes_but_changes_no_relation(client, db_session, ref):
    pid = ref["pid"]
    before = [(r["source"], r["target"], r["type"], r["weight"]) for r in rs.effective(db_session, pid)]
    _login(client, "sj_semantic")
    r = _post(client, f"/projects/{pid}/reference-proposals",
              json={"kind": "does_not_hold", "source": DQ, "target": MD, "type": "depends_on",
                    "reason": "Quality checks here run without master data.", "pool_reason": "Seen at a refinery.",
                    "evidence": "S13 excerpt: …"})
    assert r.status_code == 200, r.text
    r = _post(client, f"/projects/{pid}/reference-proposals",
              json={"kind": "missing", "source": MD, "target": DQ, "type": "feeds", "proposed_weight": 4,
                    "reason": "Master data feeds every quality rule."})
    assert r.status_code == 200, r.text
    r = _post(client, f"/projects/{pid}/dc-matrix/dom-edges/remove-reference",
              data={"source": DQ, "target": MD, "relation_type": "depends_on"})
    assert r.status_code == 403                                           # project relations: analyst or admin
    after = [(r["source"], r["target"], r["type"], r["weight"]) for r in rs.effective(db_session, pid)]
    assert before == after and rps.reference_edge(db_session, DQ, MD, "depends_on") is not None
    rows = rps.listing(db_session, project_id=pid)
    assert {x["kind"] for x in rows} == {"does_not_hold", "missing"} and all(x["status"] == "proposed" for x in rows)


def test_proposals_are_checked_against_the_reference(db_session, ref):
    pid = ref["pid"]
    with pytest.raises(ValueError, match="15"):
        rps.create(db_session, project_id=pid, user_id=None, kind="does_not_hold", source=DQ, target=MD,
                   relation_type="depends_on", reason="short")
    with pytest.raises(ValueError, match="already in the DOM reference"):
        rps.create(db_session, project_id=pid, user_id=None, kind="missing", source=DQ, target=MD,
                   relation_type="depends_on", reason="A reason long enough to be read.")
    with pytest.raises(ValueError, match="not in the DOM reference"):
        rps.create(db_session, project_id=pid, user_id=None, kind="weight", source=MD, target=DQ,
                   relation_type="feeds", proposed_weight=2, reason="A reason long enough to be read.")
    p = rps.create(db_session, project_id=pid, user_id=None, kind="mistyped", source=DQ, target=MD,
                   relation_type="depends_on", proposed_type="feeds", reason="It is a flow, not a precedence.")
    assert rps.describe(p) == "retype depends_on as feeds"
    q = rps.create(db_session, project_id=pid, user_id=None, object="readiness_profile", kind="level", source=DQ,
                   relation_type="on_par", proposed_level={"data": "on_par", "process": "basic"},
                   reason="On par needs on-par data in every project we saw.")
    assert q.target_dc_id is None and "readiness profile" in rps.describe(q)


def test_field_evidence_counts_projects(db_session, ref):
    fe = []
    for i in range(2):
        p = Project(name=f"FE {i}")
        db_session.add(p)
        db_session.flush()
        fe.append(p.id)
        db_session.add(DCRelationRefinement(project_id=p.id, source_dc_id=DQ, target_dc_id=MD, relation_type="depends_on",
                                            action="remove", why=f"Does not hold in project {i}", status="accepted"))
    db_session.commit()
    ev = rps.field_evidence(db_session)
    row = next(e for e in ev["removed"] if (e["source"], e["target"]) == (DQ, MD))
    assert row["projects"] >= 2 and any("Does not hold" in r for r in row["reasons"])
    assert db_session.query(ReferenceProposal).filter(ReferenceProposal.project_id.in_(fe)).count() == 0   # none made


def test_export_marks_sent_and_the_pool_pack_is_confidential(db_session, ref):
    pid = ref["pid"]
    rps.create(db_session, project_id=pid, user_id=ref["admin"].id, kind="does_not_hold", source=DQ, target=MD,
               relation_type="depends_on", reason="Internal: the Petronor refinery runs it without MDM.",
               pool_reason="Quality rules applied without master data.", evidence={"excerpt": "secret text"})
    rps.create(db_session, project_id=pid, user_id=None, kind="missing", source=MD, target=DQ, relation_type="feeds",
               reason="No reason for the pool on this one.")
    db_session.commit()
    assert len(list(csv.reader(io.StringIO(rps.export_csv(db_session, project_id=pid))))) == 1   # no CDO validated any
    for p in rps.proposals(db_session, project_id=pid):
        p.cdo_decision = "validated"
    db_session.commit()
    body = rps.export_csv(db_session, project_id=pid)
    lines = list(csv.reader(io.StringIO(body)))
    assert lines[0] == list(rps.CSV_COLUMNS) and len(lines) == 3
    assert {p.status for p in rps.proposals(db_session, project_id=pid)} == {"sent"}
    pack = rps.pool_pack(db_session, mark_pooled=True)
    text = json.dumps(pack)
    assert pack["left_out_without_pool_reason"] >= 1
    assert all(x["reason"] for x in pack["proposals"]) and all(x["ref"].startswith("RP-") for x in pack["proposals"])
    assert "Petronor" not in text and "secret" not in text and "No reason for the pool" not in text
    assert any(x["source"] == DQ and x["kind"] == "does_not_hold" for x in pack["proposals"])


def test_an_owl_load_closes_an_accepted_change(db_session, ref):
    p = rps.create(db_session, project_id=ref["pid"], user_id=None, kind="weight", source=DQ, target=MD,
                   relation_type="depends_on", proposed_weight=5, reason="Stronger than the model says.")
    with pytest.raises(ValueError, match="CDO"):
        rps.decide(db_session, proposal_id=p.id, decision="accepted")
    p.cdo_decision = "validated"
    rps.decide(db_session, proposal_id=p.id, decision="accepted", note="v2.4")
    db_session.commit()
    assert rps.close_on_owl_load(db_session, "2.3.1") == 0               # not in the reference yet
    rps.reference_edge(db_session, DQ, MD, "depends_on").weight = 5       # the new OWL carries it
    db_session.commit()
    assert rps.close_on_owl_load(db_session, "2.4") == 1
    assert db_session.get(ReferenceProposal, p.id).owl_version_closed == "2.4"


def test_only_a_strada_admin_decides(client, db_session, ref):
    p = rps.create(db_session, project_id=ref["pid"], user_id=None, kind="does_not_hold", source=DQ, target=MD,
                   relation_type="depends_on", reason="Does not hold in this refinery.")
    db_session.commit()
    _login(client, "sj_semantic")
    r = _post(client, f"/admin/reference-proposals/{p.id}/decision", data={"decision": "accepted"})
    assert r.status_code == 403 and db_session.get(ReferenceProposal, p.id).status == "proposed"
    assert db_session.get(DOMNode, DQ) is not None
