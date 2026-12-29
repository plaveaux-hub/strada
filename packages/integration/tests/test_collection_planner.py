"""Collections planned by when documents were written (decided 17 November 2026).

* a document goes to the collection in which it was written; the period it covers dates its signals;
* a document belongs to one collection only;
* undated documents cannot be planned nor read.
"""
import pytest

from core.models import CollectionRun, Project, ProjectDocument, User
from packages.collection_runs.services import collection_planner_service as cp

X = {"X-Requested-With": "XMLHttpRequest"}


def _project(db, name):
    p = Project(name=name)
    db.add(p)
    db.commit()
    return p


def _doc(db, p, title, written=None, cov=(None, None), passages=3, collection=None):
    user = db.query(User).first()
    d = ProjectDocument(project_id=p.id, uploaded_by=user.id, filename=f"{title}.docx", title=title,
                        file_type="docx", file_size=1000, status="parsed", passage_count=passages,
                        document_date=written, coverage_start=cov[0], coverage_end=cov[1],
                        collection_run_id=collection)
    db.add(d)
    db.commit()
    return d


@pytest.fixture
def corpus(db_session):
    p = _project(db_session, "Planner")
    docs = {
        "strategy": _doc(db_session, p, "Workforce Strategy", "2023-02", ("2023", "2026")),
        "charter": _doc(db_session, p, "PdM Charter", "2023-11-14", ("2024", "2025")),
        "metrics": _doc(db_session, p, "Financial metrics 2020-2025", "2025", ("2020", "2025")),
        "review": _doc(db_session, p, "Q2 review", "2024-Q2", ("2024-Q2", "2024-Q2")),
        "org": _doc(db_session, p, "Org structure", "2024-09"),
        "nodate": _doc(db_session, p, "Index", None, ("2021", "2026")),
        "empty": _doc(db_session, p, "Empty", "2025-03", passages=0),
    }
    return p, docs


def test_documents_are_grouped_by_the_period_they_were_written_in(db_session, corpus):
    p, d = corpus
    rows = cp.project_documents(db_session, p.id)
    assert rows[-1]["id"] == d["nodate"].id                      # undated last
    prop = cp.propose(rows, "year")
    groups = {c["key"]: [r["id"] for r in c["docs"]] for c in prop["collections"]}
    assert groups == {"2023": [d["strategy"].id, d["charter"].id],
                      "2024": [d["review"].id, d["org"].id],
                      "2025": [d["empty"].id, d["metrics"].id]}
    first = prop["collections"][0]
    assert first["is_baseline"] and first["label"] == "Baseline 2023"
    assert [r["id"] for r in prop["undated"]] == [d["nodate"].id]
    # the 2020-2025 metrics, written in 2025, are not re-read in 2020..2024: one collection only
    assert sum(d["metrics"].id in ids for ids in groups.values()) == 1


def test_quarters_flag_dates_coarser_than_the_grouping_and_a_baseline_can_span_years(db_session, corpus):
    p, d = corpus
    rows = cp.project_documents(db_session, p.id)
    prop = cp.propose(rows, "quarter")
    q4_2025 = next(c for c in prop["collections"] if c["key"] == "2025-Q4")
    assert q4_2025["docs"][0]["id"] == d["metrics"].id and d["metrics"].id in q4_2025["imprecise"]
    prop = cp.propose(rows, "year", baseline_until="2024")
    base = prop["collections"][0]
    assert base["key"] == "baseline" and base["period_start"] == "2023" and base["period_end"] == "2024"
    assert {r["id"] for r in base["docs"]} == {d["strategy"].id, d["charter"].id, d["review"].id, d["org"].id}
    assert [c["key"] for c in prop["collections"]] == ["baseline", "2025"]
    # with a baseline already in place, everything proposed is incremental
    assert not any(c["is_baseline"] for c in cp.propose(rows, "year", "2024", has_baseline=True)["collections"])


def test_creating_collections_assigns_each_document_once(db_session, corpus):
    p, d = corpus
    with pytest.raises(ValueError, match="no date"):
        cp.create_collections(db_session, p.id, [{"label": "x", "doc_ids": [d["nodate"].id]}])
    with pytest.raises(ValueError, match="two collections"):
        cp.create_collections(db_session, p.id, [{"label": "a", "doc_ids": [d["org"].id]},
                                                 {"label": "b", "doc_ids": [d["org"].id]}])
    runs = cp.create_collections(db_session, p.id, [
        {"label": "Baseline 2023", "period_start": "2023", "period_end": "2023",
         "doc_ids": [d["strategy"].id, d["charter"].id]},
        {"label": "2024", "period_start": "2024", "period_end": "2024", "doc_ids": [d["review"].id]},
        {"label": "empty group", "doc_ids": []},
    ])
    db_session.commit()
    assert [(r.period_label, r.is_baseline, r.status) for r in runs] == [
        ("Baseline 2023", True, "draft"), ("2024", False, "draft")]
    assert runs[1].baseline_run_id == runs[0].id
    db_session.expire_all()
    assert db_session.get(ProjectDocument, d["charter"].id).collection_run_id == runs[0].id
    with pytest.raises(ValueError, match="already in a collection"):
        cp.create_collections(db_session, p.id, [{"label": "again", "doc_ids": [d["charter"].id]}])


def test_selection_checks(db_session, corpus):
    p, d = corpus
    run = cp.create_collections(db_session, p.id, [
        {"label": "2023", "period_start": "2023", "period_end": "2023", "doc_ids": [d["strategy"].id]}])[0]
    other = cp.create_collections(db_session, p.id, [
        {"label": "2024", "period_start": "2024", "period_end": "2024", "doc_ids": [d["org"].id]}])[0]
    res = cp.check_selection(db_session, p.id, run, [d["strategy"].id, d["nodate"].id, d["org"].id,
                                                     d["metrics"].id, d["empty"].id])
    assert any("Index" in e and "no date" in e for e in res["errors"])
    assert any("Org structure" in e and "another collection" in e for e in res["errors"])
    assert any("Financial metrics" in w and "after the end" in w for w in res["warnings"])
    assert any("Empty" in w and "no passage" in w for w in res["warnings"])
    assert cp.check_selection(db_session, p.id, other, [d["org"].id]) == {"errors": [], "warnings": []}


def test_planner_page_and_creation(auth_client, db_session, corpus):
    p, d = corpus
    page = auth_client.get(f"/projects/{p.id}/documents/collections/plan")
    assert page.status_code == 200
    assert "Documents on the timeline" in page.text and "Baseline 2023" in page.text
    assert "Undated documents" in page.text and "Index" in page.text
    page = auth_client.get(f"/projects/{p.id}/documents/collections/plan?granularity=quarter&baseline_until=2024")
    assert "date less precise than the grouping" in page.text

    form = {"c0_label": "Baseline 2023", "c0_start": "2023", "c0_end": "2023",
            "c0_doc": [str(d["strategy"].id), str(d["charter"].id)],
            "c1_label": "2024", "c1_start": "2024", "c1_end": "2024", "c1_doc": [str(d["review"].id)]}
    r = auth_client.post(f"/projects/{p.id}/documents/collections/plan", data=form, follow_redirects=False)
    assert r.status_code == 303 and "/documents/corpus?collection=" in r.headers["location"]
    runs = db_session.query(CollectionRun).filter_by(project_id=p.id).order_by(CollectionRun.id).all()
    assert [c.period_label for c in runs] == ["Baseline 2023", "2024"]

    r = auth_client.post(f"/projects/{p.id}/documents/collections/plan",
                         data={"c0_label": "x", "c0_doc": [str(d["strategy"].id)]}, follow_redirects=False)
    assert "error=" in r.headers["location"]                       # already in a collection

    corpus_page = auth_client.get(r.headers["location"].replace("collections/plan", "corpus").split("?")[0]
                                  + f"?collection={runs[0].id}")
    assert corpus_page.status_code == 200
    assert "Plan collections" in corpus_page.text and "✍ 2023-02" in corpus_page.text
    assert "⚠ undated" in corpus_page.text and "○ planned" in corpus_page.text


def test_launch_enforces_one_collection_and_dates(auth_client, db_session, corpus, monkeypatch):
    import api.routes.corpus_routes as routes
    monkeypatch.setattr(routes, "get_api_key", lambda db=None: "")
    monkeypatch.setenv("STRADA_LLM_BACKEND", "anthropic")          # without its key: no run starts in the background
    p, d = corpus
    base, y2024 = cp.create_collections(db_session, p.id, [
        {"label": "Baseline 2023", "period_start": "2023", "period_end": "2023",
         "doc_ids": [d["strategy"].id, d["charter"].id]},
        {"label": "2024", "period_start": "2024", "period_end": "2024", "doc_ids": [d["review"].id]}])
    db_session.commit()
    url = f"/projects/{p.id}/documents/corpus/launch"

    def launch(cr, *ids, **extra):
        data = {"collection_run_id": str(cr), **{f"doc_order_{i + 1}": str(x) for i, x in enumerate(ids)}, **extra}
        return auth_client.post(url, data=data, follow_redirects=False)

    r = launch(base.id, d["strategy"].id, d["review"].id)            # review belongs to 2024
    assert "error=" in r.headers["location"] and "another+collection" in r.headers["location"].replace("%20", "+")
    r = launch(base.id, d["strategy"].id, d["nodate"].id)
    assert "error=" in r.headers["location"]

    r = launch(base.id, d["strategy"].id, d["charter"].id)
    assert "/documents/corpus/" in r.headers["location"] and "error" not in r.headers["location"]
    db_session.expire_all()
    assert db_session.get(CollectionRun, base.id).status == "active"   # planned → active when read

    # "+ New period…": a new collection, and the free documents join it
    r = launch("__new__", d["org"].id, d["empty"].id, period_label="H2 2024 – 2025", period_start="2024-H2",
               period_end="2025")
    assert "error" not in r.headers["location"]
    db_session.expire_all()
    new = db_session.query(CollectionRun).filter_by(project_id=p.id, period_label="H2 2024 – 2025").one()
    assert (new.period_start, new.period_end, new.is_baseline) == ("2024-H2", "2025", False)
    assert db_session.get(ProjectDocument, d["org"].id).collection_run_id == new.id
