"""Document metadata proposed from the file itself and its own words (UAT feedback, 17 November 2026):
period covered from the title ("... for 2023-2026"), version, and who produced it (author or unit)."""
import json
import zipfile

import pytest

from core.models import OrgUnit, Project, ProjectDocument, User
from packages.documents.services import metadata_hints_service as mh

X = {"X-Requested-With": "XMLHttpRequest"}


def _office(path, creator="Marie Dupont", company="Petronor France SAS", version=None, created="2023-02-14T09:00:00Z"):
    core = ('<?xml version="1.0"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/">'
            f'<dc:creator>{creator}</dc:creator><dcterms:created>{created}</dcterms:created>'
            + (f'<cp:version>{version}</cp:version>' if version else '') + '</cp:coreProperties>')
    app = ('<?xml version="1.0"?><Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
           f'<Company>{company}</Company></Properties>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("docProps/core.xml", core)
        z.writestr("docProps/app.xml", app)
        z.writestr("word/document.xml", "<w:document/>")
    return str(path)


def test_period_is_read_from_the_words_of_the_document():
    assert mh.period_from_text("HR Plan of Skills and Employment Management for 2023-2026") == ("2023", "2026")
    assert mh.period_from_text("P&L Consolidated Model for Petronor France SAS (2020-2025)") == ("2020", "2025")
    assert mh.period_from_text("Fuel consumption data ... from 2020 to 2025") == ("2020", "2025")
    assert mh.period_from_text("Plan stratégique de 2024 à 2027") == ("2024", "2027")
    assert mh.period_from_text("Budget FY2025/FY2026") == ("2025", "2026")
    assert mh.period_from_text(None, "HSE Framework 2025", "range 2026-2020", "1990-2025") is None   # no range, reversed, too long


def test_version_is_read_from_the_file_name_or_title():
    assert mh.version_from_text("Data_Policy_v2.1.docx") == "v2.1"
    assert mh.version_from_text("Charter", "Data Charter Version 3") == "v3"
    assert mh.version_from_text("report_2025.pdf", "Annual report") is None


def test_file_properties_and_generic_authors(tmp_path):
    props = mh.file_properties(_office(tmp_path / "a.docx", version="1.4"))
    assert props["author"] == "Marie Dupont" and props["company"] == "Petronor France SAS" and props["version"] == "1.4"
    assert mh.file_properties(str(tmp_path / "missing.docx")) == {}
    assert mh._real_name("python-docx") is None and mh._real_name("Microsoft Office User") is None


@pytest.fixture()
def world(db_session):
    user = db_session.query(User).first()
    p = Project(name="Hints")
    db_session.add(p)
    db_session.commit()
    db_session.add(OrgUnit(project_id=p.id, name="Human Resources", type="department"))
    db_session.commit()
    return p, user


def test_hints_fill_only_empty_fields_and_say_where_they_come_from(db_session, world, tmp_path):
    p, user = world
    doc = ProjectDocument(project_id=p.id, uploaded_by=user.id, filename="HR_plan_v2.docx",
                          title="HR Plan of Skills and Employment Management for 2023-2026",
                          description="Planned workforce management for 2023 to 2026.", coverage_end="2027")
    db_session.add(doc)
    db_session.commit()
    path = _office(tmp_path / "f.docx", creator="python-docx", company="Petronor France SAS")
    hints = mh.compute_hints(db_session, doc, path, {"produced_by": "Human Resources", "version": None})
    assert hints["coverage_start"] == {"value": "2023", "source": "title"}
    assert "coverage_end" not in hints                               # already set: never overwritten
    assert hints["version_label"]["value"] == "v2"
    assert hints["produced_by"] == {"value": "Human Resources", "source": "content"}   # content beats file
    ou = db_session.query(OrgUnit).filter_by(project_id=p.id, name="Human Resources").one()
    assert hints["produced_by_ou_id"]["value"] == ou.id
    assert hints["document_date"] == {"value": "2023-02", "source": "file properties (date)"}
    filled = mh.apply_hints(doc, hints)
    assert set(filled) >= {"coverage_start", "version_label", "produced_by", "produced_by_ou_id"}
    assert doc.coverage_end == "2027"

    # no content producer: the file's author is used, unless it is a tool name; then the company
    doc2 = ProjectDocument(project_id=p.id, uploaded_by=user.id, filename="x.docx", title="Note")
    assert mh.compute_hints(db_session, doc2, path)["produced_by"] == {
        "value": "Petronor France SAS", "source": "file properties (company)"}


def test_suggest_route_and_saving_the_producer(auth_client, db_session, world):
    p, user = world
    doc = ProjectDocument(project_id=p.id, uploaded_by=user.id, filename="plan.docx", file_hash="0" * 64, file_size=1000, file_type="docx",
                          title="HR Plan for 2023-2026", status="parsed")
    db_session.add(doc)
    db_session.commit()
    r = auth_client.post(f"/projects/{p.id}/documents/{doc.id}/suggest-metadata", headers=X)
    assert r.status_code == 200
    assert r.json()["hints"]["coverage_end"] == {"value": "2026", "source": "title"}
    db_session.expire_all()
    assert db_session.get(ProjectDocument, doc.id).coverage_start is None      # nothing saved by a suggestion

    page = auth_client.get(f"/projects/{p.id}/documents", headers=X).text
    assert "js-suggest-meta" in page and 'name="produced_by"' in page and '<option value="Human Resources">' in page

    auth_client.post(f"/projects/{p.id}/documents/{doc.id}/update", headers=X, follow_redirects=False, data={
        "title": doc.title, "document_type": "other", "description": "", "produced_by": "human resources",
        "coverage_start": "2023", "coverage_end": "2026"})
    db_session.expire_all()
    doc = db_session.get(ProjectDocument, doc.id)
    ou = db_session.query(OrgUnit).filter_by(project_id=p.id, name="Human Resources").one()
    assert (doc.produced_by, doc.produced_by_ou_id, doc.coverage_start) == ("human resources", ou.id, "2023")
    assert auth_client.post(f"/projects/{p.id}/documents/999999/suggest-metadata", headers=X).status_code == 404


def test_triage_records_the_sources_of_the_hints(db_session, world, tmp_path, monkeypatch):
    from core.pipeline import classify_service as cs
    p, user = world
    path = tmp_path / "Strategy_v3.txt"
    path.write_text("Data strategy for 2025-2028.\n\n" + "The data office will deliver. " * 40)
    doc = ProjectDocument(project_id=p.id, uploaded_by=user.id, filename="Strategy_v3.txt", file_type="txt",
                          title="Strategy_v3.txt")
    db_session.add(doc)
    db_session.commit()
    monkeypatch.setattr(cs, "classify_document", lambda text, key, filename="": {
        "error": None, "document_type": "strategic_document", "title": "Data strategy 2025-2028",
        "summary": "The data strategy.", "produced_by": "Human Resources", "version": None})
    monkeypatch.setattr(cs, "_classify_dom_metadata", lambda *a, **k: None)   # passage tagging: not under test
    res = cs.triage_document(db_session, doc, str(path), api_key="k")
    assert res["status"] == "ok", res
    db_session.commit()
    db_session.refresh(doc)
    assert (doc.coverage_start, doc.coverage_end, doc.version_label, doc.produced_by) == ("2025", "2028", "v3", "Human Resources")
    assert json.loads(doc.metadata_hints)["coverage_start"] == "title"
    assert doc.title == "Data strategy 2025-2028"     # the classification's title survives the passage reset
