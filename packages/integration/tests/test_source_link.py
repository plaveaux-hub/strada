"""AGPL-3.0 §13: every page offers the source of the running STRADA (13 Dec 2026)."""
import io
import zipfile


def test_pages_link_to_the_source(auth_client):
    assert 'href="/source"' in auth_client.get("/workspace", follow_redirects=True).text


def test_the_source_archive_holds_code_and_no_data(auth_client, monkeypatch):
    monkeypatch.delenv("STRADA_SOURCE_URL", raising=False)
    r = auth_client.get("/source")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert any(n.endswith("/LICENSE") for n in names) and any(n.endswith("/api/main.py") for n in names)
    assert not any(n.endswith((".db", ".env", ".pyc")) or "/db/" in n or "/logs/" in n for n in names)


def test_the_source_archive_holds_a_dom_ontology_that_loads(auth_client, monkeypatch):
    import rdflib
    from packages.core.config.settings import get_config
    monkeypatch.delenv("STRADA_SOURCE_URL", raising=False)
    r = auth_client.get("/source")
    assert " " not in r.headers["content-disposition"].split("filename=")[1]
    z = zipfile.ZipFile(io.BytesIO(r.content))
    owl = [n for n in z.namelist() if n.endswith("/data/" + get_config().owl_filename)]
    assert len(owl) == 1
    g = rdflib.Graph().parse(data=z.read(owl[0]), format="xml")
    dom = "http://strategic-advisory.com/ontology/dom/2.0#"
    assert len(set(g.subjects(rdflib.RDF.type, rdflib.URIRef(dom + "L3SubCapability")))) == 84


def test_a_published_repository_is_preferred(auth_client, monkeypatch):
    monkeypatch.setenv("STRADA_SOURCE_URL", "https://example.org/strada")
    r = auth_client.get("/source", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "https://example.org/strada"
