"""Selecting a corpus run's documents by filter: year written, organisational unit, kind, text (1 Dec 2026)."""
import json
import re

from core.models import DocumentPassage, OrgUnit, Project, ProjectDocument, Stakeholder, User
from packages.collection_runs.services.corpus_selection_service import facets


def _world(db):
    p = Project(name="Corpus selection")
    db.add(p)
    db.commit()
    uid = db.query(User).first().id
    ops = OrgUnit(project_id=p.id, name="Operations")
    db.add(ops)
    db.commit()
    maint = OrgUnit(project_id=p.id, name="Maintenance", parent_id=ops.id)
    data = OrgUnit(project_id=p.id, name="Data Office")
    db.add_all([maint, data])
    db.commit()
    db.add(Stakeholder(project_id=p.id, full_name="Didier Haquette", org_unit_id=maint.id))
    mk = lambda i, **kw: ProjectDocument(project_id=p.id, uploaded_by=uid, file_size=100, file_hash=f"cs{p.id}-{i}",  # noqa: E731
                                         status="parsed", **kw)
    d1 = mk(1, filename="a.msg", file_type="msg", title="Backlog", produced_by="Didier Haquette", document_date="2020-03")
    d2 = mk(2, filename="b.msg", file_type="msg", title="Menu", produced_by="Canteen", document_date="2021-05")
    d3 = mk(3, filename="c.docx", file_type="docx", title="Data plan", produced_by="Data Office", produced_by_ou_id=data.id,
            document_date="2020-11")
    db.add_all([d1, d2, d3])
    db.commit()
    db.add(DocumentPassage(document_id=d2.id, content="The Data Office asked for the menu data.",
                           ou_mentions=json.dumps([{"ou_id": data.id, "ou_name": "Data Office"}])))
    db.commit()
    return p, (ops, maint, data), (d1, d2, d3)


def test_documents_get_the_units_they_relate_to_and_how(client, db_session):
    p, (ops, maint, data), (d1, d2, d3) = _world(db_session)
    f = facets(db_session, p.id, [d1, d2, d3])
    assert f["docs"][d1.id]["ous"] == {str(maint.id): ["sender"]} and f["docs"][d1.id]["kind"] == "mail"
    assert f["docs"][d2.id]["ous"] == {str(data.id): ["mention"]}
    assert f["docs"][d3.id]["ous"] == {str(data.id): ["producer"]} and f["docs"][d3.id]["kind"] == "doc"
    assert {u["name"]: u["parent"] for u in f["units"]}["Maintenance"] == ops.id


def test_the_corpus_run_page_carries_the_filters_and_their_data(auth_client, db_session):
    p, (ops, maint, data), (d1, d2, d3) = _world(db_session)
    r = auth_client.get(f"/projects/{p.id}/documents/corpus")
    assert r.status_code == 200
    assert "Select by filter" in r.text and 'id="flt-ou"' in r.text and "Select only these" in r.text
    docs = json.loads(re.search(r"const ALL_DOCS = (\[.*?\]);\n", r.text).group(1))
    by_title = {d["title"]: d for d in docs}
    assert by_title["Backlog"]["ous"] == {str(maint.id): ["sender"]} and by_title["Backlog"]["sender"] == "Didier Haquette"
    assert by_title["Data plan"]["kind"] == "doc" and by_title["Backlog"]["written_to"].startswith("2020-03")
    units = json.loads(re.search(r"const ORG_UNITS = (\[.*?\]);\n", r.text).group(1))
    assert {u["name"] for u in units} == {"Operations", "Maintenance", "Data Office"}


def test_launching_a_run_with_more_than_a_thousand_documents_reaches_the_route(auth_client, db_session, monkeypatch):
    """Starlette parses at most 1,000 form fields by default: a filter-made selection easily goes beyond."""
    import api.routes.corpus_routes as routes
    monkeypatch.setattr(routes, "get_api_key", lambda db=None: "")
    monkeypatch.setenv("STRADA_LLM_BACKEND", "anthropic")          # without its key: no run starts in the background
    p, _units, _docs = _world(db_session)
    data = {"collection_run_id": "", **{f"doc_order_{i + 1}": str(900000 + i) for i in range(1500)}}
    r = auth_client.post(f"/projects/{p.id}/documents/corpus/launch", data=data, follow_redirects=False)
    assert r.status_code in (302, 303), r.text[:300]


def test_a_locked_database_delays_a_document_instead_of_failing_it(monkeypatch):
    from packages.documents.services import ingestion_queue as iq
    calls = []

    def flaky(doc_id):
        calls.append(doc_id)
        if len(calls) < 3:
            raise RuntimeError("(sqlite3.OperationalError) database is locked")
        return iq.DONE

    monkeypatch.setattr(iq, "_process_once", flaky)
    monkeypatch.setattr(iq.time, "sleep", lambda s: None)
    assert iq.process(7) == iq.DONE and calls == [7, 7, 7]

    requeued = []
    monkeypatch.setattr(iq, "_process_once", lambda d: (_ for _ in ()).throw(RuntimeError("database is locked")))
    monkeypatch.setattr(iq, "_requeue_later", requeued.append)
    assert iq.process(8) == iq.QUEUED and requeued == [8]
