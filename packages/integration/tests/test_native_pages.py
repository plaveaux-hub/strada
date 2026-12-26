"""Native DCs on the pages (V75-2 step 2): coverage share per component and perimeter on a mapping, realizations
linked to a native, and the DC page of an anchor read through its natives (no level of its own)."""
import pytest

from core.models import DCMapping, DCRELink, DOMNode, Project, ProjectNode, User
from packages.dc_dashboard.services import native_service as ns
from packages.whatif.services import scenario_service as svc

DQ, SUP = "NTV.L3.DQ", "NTV.L3.SUP"


@pytest.fixture
def world(auth_client, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    for nid, label in ((DQ, "Data Quality Management"), (SUP, "External Data Supplier Management")):
        if db_session.get(DOMNode, nid) is None:
            db_session.add(DOMNode(id=nid, level="l3_sub_capability", label_en=label, label_fr=label))
    p = Project(name="Natives", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    re_ = ProjectNode(project_id=p.id, level="realization", name="Supplier onboarding", node_subtype="programme")
    db_session.add(re_)
    db_session.commit()
    third = svc.save_native(db_session, p.id, native_id=None, name="Third-Party Data Quality", description=None,
                            owner_ou_id=None, user_id=admin.id)
    product = svc.save_native(db_session, p.id, native_id=None, name="Product Data Quality", description=None,
                              owner_ou_id=None, user_id=admin.id)
    svc.map_native(db_session, p.id, third, dc_id=DQ, components=["people", "process", "system", "data"],
                   perimeter="third-party and supplier data")
    svc.map_native(db_session, p.id, third, dc_id=SUP, components=["process", "people"])
    svc.map_native(db_session, p.id, product, dc_id=DQ, components=["people", "process", "data"])
    svc.set_native_levels(db_session, third, {"people": {"current": "basic", "target": "on_par"}}, admin.id)
    db_session.commit()
    return {"pid": p.id, "re": re_, "third": third, "product": product, "admin": admin}


def _mapping(db, native, dc):
    return db.query(DCMapping).filter(DCMapping.native_id == native.id, DCMapping.dom_dc_id == dc).one()


def test_coverage_share_is_25_percent_per_component(db_session, world):
    full, sup = _mapping(db_session, world["third"], DQ), _mapping(db_session, world["third"], SUP)
    prod = _mapping(db_session, world["product"], DQ)
    assert (ns.coverage_share(full), full.coverage, full.perimeter) == (1.0, "full", "third-party and supplier data")
    assert (ns.coverage_share(sup), sup.coverage) == (0.5, "partial")
    assert ns.coverage_share(prod) == 0.75 and ns.covered_components(prod) == ["people", "process", "data"]
    with pytest.raises(ValueError):
        ns.set_coverage(prod, [])


def test_a_legacy_partial_mapping_has_unknown_components(db_session, world):
    m = _mapping(db_session, world["product"], DQ)
    for c in ns.COVERS.values():
        setattr(m, c, None)
    assert ns.coverage_share(m) is None and ns.covered_components(m) is None


def test_a_realization_relies_on_a_native(db_session, world):
    pid, re_, third = world["pid"], world["re"], world["third"]
    lk = ns.upsert_native_link(db_session, project_id=pid, native_id=third.id, re_node_id=re_.id,
                               reliance="required", required_level="on_par")
    db_session.commit()
    assert (lk.native_id, lk.dc_node_id, lk.criticality, lk.required_level) == (third.id, None, "standard", "on_par")
    ns.upsert_native_link(db_session, project_id=pid, native_id=third.id, re_node_id=re_.id, dc_action="evolution")
    db_session.commit()
    assert db_session.query(DCRELink).filter(DCRELink.native_id == third.id).count() == 1      # updated, not added
    with pytest.raises(ValueError):
        ns.upsert_native_link(db_session, project_id=pid, native_id=third.id, re_node_id=re_.id)
    assert ns.delete_native_link(db_session, project_id=pid, native_id=third.id, re_node_id=re_.id)
    db_session.commit()


def test_an_anchor_with_natives_is_read_through_them(db_session, world):
    pic = ns.anchor_picture(db_session, world["pid"], DQ)
    assert pic["mode"] == "natives"
    by_name = {x["native"].name: x for x in pic["natives"]}
    third = by_name["Third-Party Data Quality"]
    assert third["levels"]["people"].current_level == "basic" and third["status"]["people"] == "partially_met"
    assert by_name["Product Data Quality"]["share"] == 0.75
    assert ns.anchor_picture(db_session, world["pid"], "NO.SUCH.DC")["mode"] == "own"


def test_pages(auth_client, db_session, world):
    pid, third, re_ = world["pid"], world["third"], world["re"]
    page = auth_client.get(f"/projects/{pid}/whatif/natives")
    assert page.status_code == 200 and "75 %" in page.text and "third-party and supplier data" in page.text
    r = auth_client.post(f"/projects/{pid}/whatif/natives/{third.id}/realizations",
                         data={"re_node_id": str(re_.id), "reliance": "required", "required_level": "on_par"},
                         follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"]
    assert "Supplier onboarding" in auth_client.get(f"/projects/{pid}/whatif/natives").text
    detail = auth_client.get(f"/projects/{pid}/dc-dashboard/{DQ}")
    assert detail.status_code == 200
    assert "Native capabilities on this anchor" in detail.text and "Third-Party Data Quality" in detail.text
    r = auth_client.post(f"/projects/{pid}/whatif/natives/{third.id}/realizations/remove",
                         data={"re_node_id": str(re_.id)}, follow_redirects=False)
    assert r.status_code == 303
    assert db_session.query(DCRELink).filter(DCRELink.native_id == third.id).count() == 0
