"""15 Dec 2026: the log of received e-mails was reachable only when the project had a dedicated address."""
from core.models import Project


def test_the_received_emails_are_reachable_from_the_project_settings(auth_client, db_session):
    p = Project(name="Mail log")
    db_session.add(p)
    db_session.commit()
    page = auth_client.get(f"/projects/{p.id}/settings/email-ingestion")
    assert page.status_code == 200 and f'href="/projects/{p.id}/email-ingestion"' in page.text
    assert "View the received e-mails" in page.text
    assert auth_client.get(f"/projects/{p.id}/email-ingestion").status_code == 200


def test_the_project_settings_always_show_the_email_tab(auth_client, db_session):
    p = Project(name="Mail tab")
    db_session.add(p)
    db_session.commit()
    page = auth_client.get(f"/projects/{p.id}/settings?tab=email").text
    assert 'id="stg-email"' in page and "Not enabled for this project" in page
    assert "/admin/settings?tab=email" in page and "RE Connectors" in page


def test_an_admin_enables_a_project_without_any_mailbox_yet(auth_client, db_session):
    """15 Dec 2026: the switch toggled twice per click (label + click relay) and never moved."""
    from packages.email_ingestion.services import config_service
    p = Project(name="Mail enable")
    db_session.add(p)
    db_session.commit()
    page = auth_client.get("/admin/settings?tab=email").text
    assert 'class="ei-switch"' in page and '"sibling","prev","click"' not in page
    r = auth_client.post("/admin/settings/email-ingestion", follow_redirects=False,
                         data={"connector_type": "imap", "imap_port": "", "poll_schedule_minutes": "",
                               "max_attachment_mb": "", "enabled_project_ids": str(p.id)})
    assert r.status_code == 303 and "msg=saved" in r.headers["location"]
    db_session.expire_all()
    assert config_service.is_project_enabled(db_session, p.id)
    assert "Not enabled for this project" not in auth_client.get(f"/projects/{p.id}/settings?tab=email").text


def test_a_received_email_is_uploaded_by_a_real_user(db_session):
    """15 Dec 2026: uploaded_by = 0 broke the foreign key of every e-mail stored from the mailbox."""
    from core.models import ProjectMember, User
    from packages.email_ingestion.services.ingestion_service import _ingestion_user_id
    p = Project(name="Mail uploader")
    db_session.add(p)
    db_session.commit()
    uid = _ingestion_user_id(db_session, p.id)
    assert uid and db_session.get(User, uid).role == "admin"          # no project admin: a STRADA admin
    other = db_session.query(User).filter(User.id != uid).first()
    if other is not None:
        db_session.add(ProjectMember(project_id=p.id, user_id=other.id, role="admin"))
        db_session.commit()
        if other.active:
            assert _ingestion_user_id(db_session, p.id) == other.id   # the project admin comes first
