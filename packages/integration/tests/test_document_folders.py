"""Documents are stored where triage and re-parse read them, never in the system temporary folder (13 Dec 2026)."""
import os

from core.models import Project, User, get_project_upload_dir, set_setting
from core.models import users as users_mod


def _project(db, name):
    p = Project(name=name)
    db.add(p)
    db.commit()
    return p


def test_default_folder_is_uploads_in_the_strada_folder(db_session, tmp_path, monkeypatch):
    import tempfile
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    p = _project(db_session, "Folder default")
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    path = get_project_upload_dir(db_session, p)
    assert os.path.normpath(path).startswith(os.path.join(root, "uploads"))
    assert "strada_docstore" not in path


def test_a_project_already_in_the_temporary_folder_is_still_found(db_session, tmp_path, monkeypatch):
    import tempfile
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    p = _project(db_session, "Folder legacy")
    legacy = tmp_path / "strada_docstore" / users_mod.slugify_project(p.name)
    legacy.mkdir(parents=True)
    (legacy / "old.pdf").write_bytes(b"x")
    assert get_project_upload_dir(db_session, p) == str(legacy)


def test_e_mail_documents_are_stored_where_re_parse_reads_them(db_session, tmp_path):
    from packages.documents.services import document_service, triage_service
    p = _project(db_session, "Folder mail")
    set_setting(db_session, "paths.document_upload_dir", str(tmp_path))
    db_session.commit()
    uid = db_session.query(User).first().id
    doc, path, _ = document_service.create_document(db_session, project_id=p.id, uploaded_by=uid,
                                                    filename="note.txt", content=b"Budget approved.")
    db_session.commit()
    assert os.path.dirname(path) == get_project_upload_dir(db_session, p)
    out = triage_service.reparse_document(db_session, doc_id=doc.id, project_id=p.id, api_key="")
    assert out.get("error") != "Source file not found"
