"""The document library stays usable with thousands of documents (1 Dec 2026)."""
import time

from core.models import Project, ProjectDocument, User


def test_the_library_is_paginated_and_fast_with_thousands_of_documents(auth_client, db_session):
    p = Project(name="Library at scale")
    db_session.add(p)
    db_session.commit()
    uid = db_session.query(User).first().id
    db_session.add_all([ProjectDocument(project_id=p.id, uploaded_by=uid, filename=f"mail_{i:04d}.msg", file_type="msg", file_size=4096, file_hash=f"h{p.id}-{i}",
                                        title=f"RE: Weekly maintenance backlog {i}", status="parsed", document_date="2025-03")
                        for i in range(2500)]
                       + [ProjectDocument(project_id=p.id, uploaded_by=uid, filename="Plan qualité v1.docx", file_type="docx", file_size=20480, file_hash=f"v1-{p.id}",
                                          title="Plan qualité v1", status="parsed", document_date="2024-01"),
                          ProjectDocument(project_id=p.id, uploaded_by=uid, filename="Plan qualité v2.docx", file_type="docx", file_size=20480, file_hash=f"v2-{p.id}",
                                          title="Plan qualité v2", status="parsed", document_date="2025-01")])
    db_session.commit()
    t0 = time.monotonic()
    r = auth_client.get(f"/projects/{p.id}/documents")
    elapsed = time.monotonic() - t0
    print("library page", round(elapsed, 2), "s,", len(r.content) // 1024, "KB")
    assert r.status_code == 200 and elapsed < 20, elapsed
    assert "2502" in r.text and "1–100 / 2502" in r.text            # all counted, one page shown
    assert r.text.count('class="map-select js-version-select"') == 100
    assert len(r.content) < 6_000_000                               # one shared list, not one per row
    r2 = auth_client.get(f"/projects/{p.id}/documents?q=plan+qualit%C3%A9")
    assert "1–2 / 2" in r2.text and "★ Plan qualité v1" in r2.text   # the earlier version is still proposed


def test_an_administrator_validates_all_metadata_suggestions_at_once(auth_client, client, db_session):
    p = Project(name="Validate all")
    db_session.add(p)
    db_session.commit()
    uid = db_session.query(User).first().id
    db_session.add_all([ProjectDocument(project_id=p.id, uploaded_by=uid, filename=f"d{i}.msg", file_type="msg", file_size=10,
                                        file_hash=f"va{p.id}-{i}", title=f"Doc {i}", status="parsed", metadata_status="needs_review",
                                        ai_suggested_type="internal_communication", ai_suggested_description="Weekly e-mail")
                        for i in range(30)])
    db_session.commit()
    page = auth_client.get(f"/projects/{p.id}/documents")
    assert "Validate all" in page.text
    r = auth_client.post(f"/projects/{p.id}/documents/confirm-all-metadata", follow_redirects=False)
    assert r.status_code == 303 and "confirmed=30" in r.headers["location"]
    db_session.expire_all()
    docs = db_session.query(ProjectDocument).filter(ProjectDocument.project_id == p.id).all()
    assert all(d.metadata_status == "confirmed" and d.ai_suggested_type is None for d in docs)
    assert all(d.description == "Weekly e-mail" for d in docs)
