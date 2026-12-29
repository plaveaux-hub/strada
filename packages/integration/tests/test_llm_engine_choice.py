"""The AI engine is an explicit choice: the settings page never saves nor preselects one in its place."""


def test_the_settings_form_refuses_an_unknown_engine_and_keeps_the_current_one(auth_client, db_session, monkeypatch):
    from core.models import get_setting, set_setting
    monkeypatch.delenv("STRADA_LLM_BACKEND", raising=False)
    set_setting(db_session, "llm.backend", "ollama", None)
    db_session.commit()
    try:
        for bad in ("vllm", ""):
            r = auth_client.post("/admin/settings/llm-backend", data={"llm_backend": bad}, follow_redirects=False)
            assert r.status_code == 303 and "llm_msg=invalid" in r.headers["location"]
            db_session.expire_all()
            assert get_setting(db_session, "llm.backend") == "ollama"
        set_setting(db_session, "llm.backend", "vllm", None)
        db_session.commit()
        page = auth_client.get("/admin/settings?tab=admin").text
        assert "nothing was sent" in page
        select = page.split('name="llm_backend"')[1].split("</select>")[0]
        assert 'value="anthropic" selected' not in " ".join(select.split())
    finally:
        set_setting(db_session, "llm.backend", "mock", None)
        db_session.commit()


def test_a_run_that_cannot_use_the_ai_says_why_instead_of_staying_pending(auth_client, db_session, monkeypatch):
    from core.models import AnalysisRun, Project, ProjectDocument, User
    import api.routes.corpus_routes as routes
    monkeypatch.setenv("STRADA_LLM_BACKEND", "vllm")
    monkeypatch.setattr(routes, "get_api_key", lambda db=None: "k")
    project = Project(name="Engine uncertain")
    db_session.add(project)
    db_session.flush()
    admin = db_session.query(User).filter(User.username == "admin").first()
    doc = ProjectDocument(project_id=project.id, uploaded_by=admin.id, filename="a.txt", title="A", status="parsed",
                          file_type="txt", file_size=1, file_hash="engine-uncertain", document_date="2024-01")
    db_session.add(doc)
    db_session.commit()
    auth_client.post(f"/projects/{project.id}/documents/corpus/launch",
                     data={"collection_run_id": "", "doc_order_1": str(doc.id)}, follow_redirects=False)
    db_session.expire_all()
    run = db_session.query(AnalysisRun).filter(AnalysisRun.project_id == project.id).one()
    assert run.status == "failed" and "vllm" in run.error_message and "nothing was sent" in run.error_message
