"""DOM Taxonomy > DC-DC relations graph: page, JSON data and tab navigation."""


def test_relations_graph_page_renders_with_tabs(auth_client):
    r = auth_client.get("/taxonomy/relations")
    assert r.status_code == 200
    html = r.text
    assert "/static/js/vendor/d3-7.9.0.min.js" in html
    assert 'href="/taxonomy/relations"' in html and 'href="/taxonomy"' in html
    assert 'id="rg-reset"' in html
    # translations reach the script through tojson only, no Jinja control tag inside the script
    import re
    script = re.split(r'<script[^>]*src="/static/js/vendor/d3-7.9.0.min.js"[^>]*></script>', html, maxsplit=1)[1]
    script = script.split("</script>", 1)[0]
    assert "{%" not in script and '"relied_by"' in script


def test_taxonomy_page_links_to_the_graph(auth_client):
    r = auth_client.get("/taxonomy")
    assert r.status_code == 200
    assert 'href="/taxonomy/relations"' in r.text


def test_relations_graph_data_comes_from_the_owl(auth_client):
    from core.taxonomy_prerequisites import default_dc_relations

    r = auth_client.get("/api/taxonomy/relations")
    assert r.status_code == 200
    data = r.json()
    rels = default_dc_relations()
    assert len(data["links"]) == len(rels) > 0
    ids = {n["id"] for n in data["nodes"]}
    assert all(link["s"] in ids and link["t"] in ids for link in data["links"])
    assert all(link["ex"] for link in data["links"])          # every reference relation has its excerpt
    assert sum(link["cyc"] for link in data["links"]) == sum("cycle broken" in r["basis"] for r in rels)
    assert {n["dom"] for n in data["nodes"]} <= {"GOVERN", "MANAGE", "BUILD", "RUN"}


def test_relations_graph_needs_a_session(client):
    client.cookies.clear()
    r = client.get("/api/taxonomy/relations")
    assert r.status_code in (401, 403)


# ── project scope ───────────────────────────────────────────────────────────────

import pytest

from core.models import DCDOMEdge, DOMActivation, DOMNode, Project, User
from packages.readiness.services import relations_service as rs


def _reference_pair(db):
    """Two L3 under different L2, linked by a validated reference depends_on, plus a third L3 elsewhere."""
    edges = (db.query(DCDOMEdge).filter(DCDOMEdge.status == "validated", DCDOMEdge.source_section == "OWL",
                                        DCDOMEdge.relation_type == "depends_on").all())
    for e in edges:
        a, b = db.get(DOMNode, e.source_dc_id), db.get(DOMNode, e.target_dc_id)
        if a and b and a.level == b.level == "l3_sub_capability" and a.parent_id != b.parent_id:
            others = [n for n in db.query(DOMNode).filter(DOMNode.level == "l3_sub_capability").all()
                      if n.parent_id not in (a.parent_id, b.parent_id)]
            return a, b, others[0]
    pytest.skip("no reference relation loaded")


@pytest.fixture
def project_graph_setup(auth_client, db_session):
    rs.sync_taxonomy_from_owl(db_session)
    a, b, c = _reference_pair(db_session)
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="Graph scope", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    # a and c selected as L3; b only through its L2 (no drill-down)
    for nid in (a.id, c.id, b.parent_id, c.parent_id):
        db_session.add(DOMActivation(project_id=p.id, dom_node_id=nid, active=True))
    db_session.commit()
    return p.id, a, b, c


def test_project_graph_rolls_unselected_l3_up_to_their_l2(auth_client, project_graph_setup):
    pid, a, b, c = project_graph_setup
    data = auth_client.get(f"/projects/{pid}/dc-matrix/graph/data").json()
    ids = {n["id"] for n in data["nodes"]}
    assert a.id in ids and c.id in ids and b.parent_id in ids and b.id not in ids
    assert any(n["id"] == b.parent_id and n["rolled"] for n in data["nodes"])
    link = next(x for x in data["links"] if x["s"] == a.id and x["t"] == b.parent_id and x["type"] == "depends_on")
    assert link["origin"] == "taxonomy" and link["ex"]
    assert all(x["s"] in ids and x["t"] in ids and x["s"] != x["t"] for x in data["links"])


def test_project_graph_shows_project_changes(auth_client, db_session, project_graph_setup):
    pid, a, b, c = project_graph_setup
    rs.save_refinement(db_session, pid, source=a.id, target=c.id, relation_type="feeds", action="add",
                       weight=4, why="Shared quality rules in this organisation")
    rs.save_refinement(db_session, pid, source=a.id, target=b.id, relation_type="depends_on", action="remove",
                       why="Does not hold here")
    db_session.commit()
    data = auth_client.get(f"/projects/{pid}/dc-matrix/graph/data").json()
    added = [x for x in data["links"] if x["origin"] == "project"]
    assert any(x["s"] == a.id and x["t"] == c.id and x["type"] == "feeds" and x["w"] == 4 for x in added)
    assert not any(x["s"] == a.id and x["t"] == b.parent_id and x["type"] == "depends_on" and x["n"] == 1
                   and "Does not hold" in x["ex"] for x in data["links"])
    assert any(r["s"] == a.id and r["t"] == b.id and r["why"] == "Does not hold here" for r in data["removed"])


def test_project_graph_page_renders(auth_client, project_graph_setup):
    pid = project_graph_setup[0]
    r = auth_client.get(f"/projects/{pid}/dc-matrix/graph")
    assert r.status_code == 200
    assert f"/projects/{pid}/dc-matrix/graph/data" in r.text and '"scope": "project"' in r.text
    assert f'href="/projects/{pid}/dc-matrix/graph"' in auth_client.get(f"/projects/{pid}/dc-matrix").text


def test_project_graph_empty_project(auth_client, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="Empty scope", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    data = auth_client.get(f"/projects/{p.id}/dc-matrix/graph/data").json()
    assert data["nodes"] == [] and data["links"] == []
