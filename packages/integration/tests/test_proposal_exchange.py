"""V75-8 steps 1 and 2 (24 December 2026) — a proposal to the DOM model is shared with every semantic engineer without
naming its project, gets one opinion per project, notes and messages, the validation of a CDO, and e-mails to the
holders of the capabilities concerned."""
from unittest.mock import patch

import pytest

from core.models import (
    DOMActivation, Project, ProjectNotification, ProposalMessage, ProposalOpinion, ReferenceProposal,
)
from packages.integration.tests.test_reference_proposals import DQ, MD, ref  # noqa: F401 — fixture
from packages.integration.tests.test_semantic_journey import _login, _post, w  # noqa: F401 — fixture
from packages.integration.tests.test_setup_and_cdo import _member, _user
from packages.readiness.services import proposal_exchange_service as pex
from packages.readiness.services import reference_proposal_service as rps

SECRET = "Internal: the Petronor refinery runs it without MDM."
SHARED = "Quality rules are applied without master data."


@pytest.fixture
def x(db_session, ref):  # noqa: F811
    """A proposal of sj_semantic's project, another project with its own engineer, CDOs and holders."""
    db_session.query(ProposalMessage).delete()
    db_session.query(ProposalOpinion).delete()
    db_session.query(ReferenceProposal).delete()
    db_session.query(ProjectNotification).filter_by(type="reference_proposal").delete()
    db_session.commit()
    pid = ref["pid"]
    ref["p"].name = "Petronor secret project"
    other = Project(name="Other world")
    db_session.add(other)
    db_session.commit()
    eng2 = _user(db_session, "px_engineer", "Olga", "semantic_engineer")
    cdo, cdo2 = _user(db_session, "px_cdo1", "Cleo"), _user(db_session, "px_cdo2", "Carl")
    analyst, holder = _user(db_session, "px_analyst", "Paul", "analyst"), _user(db_session, "px_holder", "Hugo")
    holder.email = "hugo@example.org"
    _member(db_session, other.id, eng2, "semantic_engineer")
    _member(db_session, other.id, analyst, "analyst")
    _member(db_session, other.id, holder, "analyst")
    _member(db_session, pid, cdo, "readonly", cdo=True)
    _member(db_session, pid, cdo2, "readonly", cdo=True)
    db_session.add(DOMActivation(project_id=other.id, dom_node_id=DQ, active=True, assigned_to=holder.id))
    p = rps.create(db_session, project_id=pid, user_id=ref["u"].id, kind="does_not_hold", source=DQ, target=MD,
                   relation_type="depends_on", reason=SECRET, evidence={"notes": "secret excerpt"})
    db_session.commit()
    return {"pid": pid, "oid": other.id, "p": p, "id": p.id, "holder": holder, "eng2": eng2, "analyst": analyst}


def _url(pid, x, tail=""):
    return f"/projects/{pid}/reference-proposals/{x['id']}{tail}"


def _share(client, x):
    _login(client, "sj_semantic")
    r = _post(client, _url(x["pid"], x, "/share"), data={"reason": SHARED})
    assert r.status_code == 303 and "error" not in r.headers["location"], r.headers
    return r


def test_a_proposal_stays_private_until_shared_and_then_names_nobody(client, db_session, x):
    _login(client, "px_engineer")
    assert client.get(_url(x["oid"], x)).status_code == 404
    assert _post(client, _url(x["oid"], x, "/share"), data={"reason": SHARED}).status_code == 404
    _login(client, "sj_semantic")
    page = client.get(_url(x["pid"], x))
    assert page.status_code == 200 and SECRET in page.text and "/share" in page.text
    assert "error" in _post(client, _url(x["pid"], x, "/share"), data={"reason": "short"}).headers["location"]
    _share(client, x)
    _login(client, "px_engineer")
    for url in (_url(x["oid"], x), f"/projects/{x['oid']}/vocabulary-work"):
        r = client.get(url)
        assert r.status_code == 200 and SHARED in r.text, url
        for hidden in ("Petronor", "secret excerpt", "Nadia"):
            if url.endswith("vocabulary-work") or hidden != "Nadia":
                assert hidden not in r.text, (url, hidden)
    notes = db_session.query(ProjectNotification).filter_by(type="reference_proposal").all()
    assert {x["eng2"].id, x["holder"].id} <= {n.recipient_id for n in notes}
    assert all(n.sender_id is None and "Petronor" not in n.message for n in notes)


def test_one_opinion_per_project_by_its_engineers_only(client, db_session, x):
    _share(client, x)
    assert "error" in _post(client, _url(x["pid"], x, "/opinion"), data={"opinion": "confirm"}).headers["location"]
    _login(client, "px_analyst")
    assert client.get(_url(x["oid"], x)).status_code == 200              # an analyst reads
    assert _post(client, _url(x["oid"], x, "/opinion"), data={"opinion": "confirm"}).status_code == 403
    _login(client, "px_engineer")
    assert "error" in _post(client, _url(x["oid"], x, "/opinion"), data={"opinion": "contest"}).headers["location"]
    _post(client, _url(x["oid"], x, "/opinion"), data={"opinion": "contest", "reason": "We need master data for it."})
    _post(client, _url(x["oid"], x, "/opinion"), data={"opinion": "confirm"})
    db_session.expire_all()
    rows = db_session.query(ProposalOpinion).filter_by(proposal_id=x["id"]).all()
    assert [(o.project_id, o.opinion) for o in rows] == [(x["oid"], "confirm")]
    assert next(r for r in rps.listing(db_session, project_id=x["pid"]) if r["id"] == x["id"])["projects"] == 2


def test_notes_stay_in_the_project_and_messages_travel(client, db_session, x):
    _login(client, "sj_semantic")
    _post(client, _url(x["pid"], x, "/messages"), data={"kind": "note", "body": "Ask the refinery first"})
    assert "error" in _post(client, _url(x["pid"], x, "/messages"),
                            data={"kind": "message", "body": "Too early"}).headers["location"]
    _share(client, x)
    _post(client, _url(x["pid"], x, "/messages"),
          data={"kind": "message", "body": "Do you <b>see</b> it too?", "recipient_id": str(x["eng2"].id)})
    db_session.expire_all()
    told = [n.recipient_id for n in db_session.query(ProjectNotification).filter_by(type="reference_proposal")
            if n.message.startswith("New message")]
    assert told == [x["eng2"].id]
    _login(client, "px_engineer")
    page = client.get(_url(x["oid"], x)).text
    assert "Do you &lt;b&gt;see&lt;/b&gt; it too?" in page and "Ask the refinery first" not in page
    m = db_session.query(ProposalMessage).filter_by(proposal_id=x["id"], kind="message").first()
    assert "error" in _post(client, _url(x["oid"], x, f"/messages/{m.id}/remove")).headers["location"]   # not hers
    _login(client, "px_analyst")
    assert _post(client, _url(x["oid"], x, "/messages"), data={"kind": "message", "body": "Me too"}).status_code == 403
    _login(client, "sj_semantic")
    _post(client, _url(x["pid"], x, f"/messages/{m.id}/remove"))
    db_session.expire_all()
    assert db_session.get(ProposalMessage, m.id).body == ""


def test_any_cdo_validates_before_the_author_decides(client, db_session, x):
    from packages.decisions.services.cdo_queue_service import queue
    _login(client, "sj_semantic")
    assert "error" in _post(client, _url(x["pid"], x, "/submit")).headers["location"]                     # not shared
    _share(client, x)
    _post(client, _url(x["pid"], x, "/submit"))
    assert _post(client, _url(x["pid"], x, "/cdo"), data={"decision": "validated"}).status_code == 403
    db_session.expire_all()
    assert [r["id"] for r in queue(db_session, x["pid"])["proposals"]] == [x["id"]]
    _login(client, "px_cdo1")
    assert "Send it back" in client.get(_url(x["pid"], x)).text
    assert client.get(f"/projects/{x['pid']}/my-workspace").text.count(f"/reference-proposals/{x['id']}") == 1
    assert "error" in _post(client, _url(x["pid"], x, "/cdo"), data={"decision": "returned"}).headers["location"]
    _post(client, _url(x["pid"], x, "/cdo"), data={"decision": "returned", "note": "Measure it on two more sites."})
    _login(client, "sj_semantic")
    _post(client, _url(x["pid"], x, "/submit"))
    _login(client, "px_cdo2")                                                                             # the other CDO
    _post(client, _url(x["pid"], x, "/cdo"), data={"decision": "validated"})
    db_session.expire_all()
    p = db_session.get(ReferenceProposal, x["id"])
    assert p.cdo_decision == "validated" and rps.ready_for_author(p) and pex.stage(p) == "with_author"
    assert not queue(db_session, x["pid"])["proposals"]


def test_holders_get_an_email_that_carries_only_what_is_shared(client, db_session, x):
    cfg = {"host": "h", "port": 25, "user": "", "password": "", "from": "s@x", "tls": False}
    sent = []
    with patch("packages.notifications.services.email_digest_service._get_smtp_config", return_value=cfg), \
            patch("packages.notifications.services.email_digest_service._send_smtp",
                  side_effect=lambda c, to, subject, html, plain: sent.append((to, subject, html, plain)) or True):
        _share(client, x)
    assert [s[0] for s in sent] == ["hugo@example.org"]
    text = " ".join(sent[0])
    assert SHARED in text and f"/reference-proposals/{x['id']}" in text
    assert not any(h in text for h in ("Petronor", "secret excerpt", "Nadia"))


def test_the_author_decides_and_everybody_is_told(auth_client, db_session, x):
    p = db_session.get(ReferenceProposal, x["id"])
    pex.share(db_session, p, user_id=p.proposed_by, reason=SHARED)
    pex.give_opinion(db_session, p, project_id=x["oid"], user_id=x["eng2"].id, opinion="contest",
                     reason="We need master data for it.")
    db_session.commit()
    page = auth_client.get("/admin/reference-proposals").text
    assert "We need master data for it." in page and "disabled" in page
    url = f"/admin/reference-proposals/{x['id']}/decision"
    assert _post(auth_client, url, data={"decision": "accepted"}).status_code == 400
    p.cdo_decision = "validated"
    db_session.commit()
    assert _post(auth_client, url, data={"decision": "accepted", "note": "In v2.4"}).status_code == 303
    db_session.expire_all()
    assert x["eng2"].id in {n.recipient_id for n in db_session.query(ProjectNotification)
                            .filter_by(type="reference_proposal") if "accepted a proposal" in n.message}
    r = next(r for r in pex.shared_elsewhere(db_session, x["oid"]) if r["id"] == x["id"])
    assert r["stage"] == "accepted" and r["decision_note"] == "In v2.4"
    with pytest.raises(ValueError):
        pex.give_opinion(db_session, db_session.get(ReferenceProposal, x["id"]), project_id=x["oid"],
                         user_id=x["eng2"].id, opinion="none")
