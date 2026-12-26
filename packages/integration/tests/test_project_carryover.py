"""
Carrying the frame of a project over to a new one: documents, annotations, DOM scope,
glossary domains, business nodes, organisation, members, settings, document types,
decision levers. Results of the previous models never travel.

Runs against the shared integration app (in-memory SQLite) with a temporary upload dir.
"""
import os
from datetime import datetime, timedelta

import pytest

from core.models import (
    DOMActivation, DOMNode, Project, ProjectDocument, ProjectMember, User, get_setting, set_setting,
)
from packages.documents.services.annotation_service import compute_llm_weight
from packages.projects.services import project_carryover_service as carry

ALL = list(carry.COMPONENT_KEYS)
XHR = {"X-Requested-With": "XMLHttpRequest"}


def M(table):
    return carry._model(table)


@pytest.fixture(autouse=True)
def _upload_dir(tmp_path, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    before = get_setting(db_session, "paths.document_upload_dir", "")
    set_setting(db_session, "paths.document_upload_dir", str(tmp_path), admin.id)
    db_session.commit()
    yield
    set_setting(db_session, "paths.document_upload_dir", before, admin.id)
    db_session.commit()


@pytest.fixture
def admin(db_session):
    return db_session.query(User).filter(User.username == "admin").first()


@pytest.fixture
def people(db_session):
    from core.auth import hash_password
    users = {}
    for name, active in (("carry_ana", True), ("carry_bob", True), ("carry_gone", False)):
        u = db_session.query(User).filter(User.username == name).first()
        if u is None:
            u = User(username=name, display_name=name, password_hash=hash_password("x" * 10),
                     role="user", language="en", active=active)
            db_session.add(u)
    db_session.commit()
    return {n: db_session.query(User).filter(User.username == n).one() for n in ("carry_ana", "carry_bob", "carry_gone")}


@pytest.fixture
def dom(db_session):
    ids = ("TCARRY.L2.1", "TCARRY.L2.2")
    for i, node_id in enumerate(ids):
        if db_session.query(DOMNode).filter(DOMNode.id == node_id).first() is None:
            db_session.add(DOMNode(id=node_id, level="l2_capability", label_en=f"Capability {i}", label_fr=f"Capacité {i}"))
    db_session.commit()
    return ids


@pytest.fixture
def source(db_session, admin, people, dom, tmp_path):
    """A project with a full frame, plus results that must stay behind."""
    P = Project(name="Carry Source", client="ACME", description="", owner_id=admin.id,
                jira_url="https://jira.example", jira_token="SECRET-TOKEN", servicenow_url="https://snow.example",
                re_relevance_threshold=0.8, ann_marker_critical_bg="#112233")
    db_session.add(P)
    db_session.flush()
    pid = P.id

    # documents (one collection) + a passage produced by the old models
    run = M("collection_runs")(project_id=pid, period_label="Baseline", run_type="baseline", is_baseline=True,
                               status="active", created_by=admin.id)
    db_session.add(run)
    db_session.flush()
    doc = ProjectDocument(project_id=pid, uploaded_by=admin.id, filename="d.txt", file_type="txt", file_size=3,
                          file_hash="d" * 64, title="D", collection_run_id=run.id, status="parsed", passage_count=1)
    db_session.add(doc)
    db_session.flush()
    from core.models import DocumentPassage, get_project_upload_dir
    db_session.add(DocumentPassage(document_id=doc.id, content="old model output"))
    with open(os.path.join(get_project_upload_dir(db_session, P), f"{'d' * 16}_d.txt"), "w") as fh:
        fh.write("abc")

    # DOM scope: only the first capability active, with drill-down
    db_session.add(DOMActivation(project_id=pid, dom_node_id="TCARRY.L2.1", active=True, drill_down=True,
                                 driver="strategic", driver_note="why", assigned_to=people["carry_ana"].id))
    db_session.add(DOMActivation(project_id=pid, dom_node_id="TCARRY.L2.2", active=False, drill_down=False, driver="baseline"))

    # glossary domains, document types
    db_session.add(M("project_glossary_domains")(project_id=pid, domain="DOM", activated_by=admin.id))
    db_session.add(M("project_glossary_domains")(project_id=pid, domain="Finance", activated_by=admin.id))
    db_session.add(M("project_document_types")(project_id=pid, slug="charter", label="Charter"))

    # business nodes (tree) + mapping + RE link
    bt = M("project_nodes")(project_id=pid, level="BT", name="Grow", collection_run_id=run.id, import_batch_id=None,
                            catalogue_change_summary="old drift")
    db_session.add(bt)
    db_session.flush()
    cc = M("project_nodes")(project_id=pid, level="CC", name="Sell", parent_id=bt.id)
    db_session.add(cc)
    db_session.flush()
    re_node = M("project_nodes")(project_id=pid, level="RE", name="CRM roll-out", parent_id=cc.id)
    db_session.add(re_node)
    db_session.flush()
    mapping = M("dc_mappings")(project_id=pid, project_node_id=cc.id, ou_name="Sales", dom_dc_id="TCARRY.L2.1")
    db_session.add(mapping)
    db_session.add(M("dc_re_links")(project_id=pid, dc_node_id="TCARRY.L2.1", re_node_id=re_node.id,
                                    contribution_type="enables", criticality="high"))

    # organisation
    ou_a = M("org_units")(project_id=pid, name="Group")
    db_session.add(ou_a)
    db_session.flush()
    ou_b = M("org_units")(project_id=pid, name="Sales BU", parent_id=ou_a.id)
    db_session.add(ou_b)
    db_session.flush()
    db_session.add(M("org_unit_relations")(project_id=pid, source_ou_id=ou_b.id, target_ou_id=ou_a.id,
                                           relation_type="reports_to"))
    st = M("stakeholders")(project_id=pid, full_name="Jane Doe", org_unit_id=ou_b.id)
    db_session.add(st)
    db_session.flush()
    db_session.add(M("citizenship_raci")(stakeholder_id=st.id, dc_node_id="TCARRY.L2.1", raci_value="R"))
    db_session.add(M("dc_accountability")(project_id=pid, dc_anchor_id="TCARRY.L2.1", role="owner",
                                          party_type="org_unit", org_unit_id=ou_b.id))
    db_session.add(M("org_unit_dc_links")(project_id=pid, org_unit_id=ou_b.id, dom_dc_id="TCARRY.L2.1",
                                          dc_mapping_id=None, raci_role="A"))
    db_session.flush()
    link = db_session.query(M("org_unit_dc_links")).filter_by(project_id=pid).one()
    link.dc_mapping_id = mapping.id

    # members and scoped access
    db_session.add(ProjectMember(project_id=pid, user_id=admin.id, role="admin", granted_by=admin.id))
    db_session.add(ProjectMember(project_id=pid, user_id=people["carry_ana"].id, role="analyst", granted_by=admin.id))
    db_session.add(ProjectMember(project_id=pid, user_id=people["carry_gone"].id, role="analyst", granted_by=admin.id))
    db_session.add(M("project_member_scopes")(project_id=pid, user_id=people["carry_bob"].id, scope_type="dc",
                                              scope_value="TCARRY.L2.1", access_level="read"))
    db_session.add(M("project_member_scopes")(project_id=pid, user_id=people["carry_bob"].id, scope_type="dc",
                                              scope_value="EXPIRED", access_level="read",
                                              valid_until=datetime.utcnow() - timedelta(days=1)))

    # decision config
    lever = M("action_levers")(project_id=pid, lever_name="Hire")
    db_session.add(lever)
    db_session.flush()
    db_session.add(M("lever_action_templates")(lever_id=lever.id, project_id=pid, category="people", label="Recruit 2 FTE"))
    db_session.add(M("re_dispatch_rules")(project_id=pid, rule_name="Finance → Ana", criterion_type="domain",
                                          criterion_value="finance", assigned_to=people["carry_ana"].id))

    # expert annotations: on a capability (with a reply), on the document, on a node;
    # and the kinds that must stay behind (signal, passage)
    old = datetime.utcnow() - timedelta(days=200)
    WA = M("work_annotations")

    def ann(object_type, object_id, body, **kw):
        a = WA(project_id=pid, object_type=object_type, object_id=str(object_id), body=body, author_id=admin.id,
               llm_eligible=kw.pop("llm_eligible", True), llm_role=kw.pop("llm_role", "context"),
               created_at=kw.pop("created_at", old), **kw)
        db_session.add(a)
        db_session.flush()
        return a

    root = ann("dc_anchor", "TCARRY.L2.1", "Owned by sales since 2024", llm_role="rationale")
    ann("dc_anchor", "TCARRY.L2.1", "Agreed", parent_id=root.id, llm_eligible=False, llm_role=None)
    ann("document", doc.id, "This charter supersedes v1")
    ann("project_node", cc.id, "Be careful with this scope", stale=True)
    ann("signal", 999, "about a result")
    ann("passage", 999, "about a passage")
    db_session.commit()
    return {"project": P, "run": run, "doc": doc, "nodes": (bt, cc, re_node), "ous": (ou_a, ou_b),
            "root_ann": root}


@pytest.fixture
def target(db_session, admin):
    """A project as the wizard creates it: creator as admin, every L2 active by default."""
    P = Project(name="Carry Target", client="ACME", description="", owner_id=admin.id)
    db_session.add(P)
    db_session.flush()
    db_session.add(ProjectMember(project_id=P.id, user_id=admin.id, role="admin", granted_by=admin.id))
    for node in db_session.query(DOMNode).filter(DOMNode.level == "l2_capability"):
        db_session.add(DOMActivation(project_id=P.id, dom_node_id=node.id, active=True, drill_down=False, driver="baseline"))
    db_session.commit()
    return P


def _carry(db, source, target, admin, components=ALL, scope="all", **kw):
    result = carry.carry_over(db, source_project_id=source["project"].id, target_project=target, user=admin,
                              components=components, document_scope=scope, **kw)
    db.commit()
    return result


def _rows(db, table, project):
    return db.query(M(table)).filter(M(table).project_id == project.id).all()


# ── Wizard checklist ──────────────────────────────────────────────────────────

class TestDescribe:
    def test_every_block_is_listed_with_its_count(self, db_session, source):
        rows = {r["key"]: r for r in carry.describe(db_session, source["project"].id)}
        assert set(rows) == set(carry.COMPONENT_KEYS)
        assert rows["annotations"]["count"] == 4                       # signal / passage ones are not offered
        assert rows["taxonomy"]["count"] == 3 + 1 + 1
        assert rows["members"]["count"] == 3 + 2
        assert rows["dom_activation"]["count"] == 2
        assert all(r["default"] for r in rows.values())


# ── Blocks ────────────────────────────────────────────────────────────────────

class TestAnnotations:
    def test_follow_their_objects_with_threads_and_original_dates(self, db_session, admin, source, target):
        result = _carry(db_session, source, target, admin)
        anns = {(a.object_type, a.body): a for a in _rows(db_session, "work_annotations", target)}
        assert set(a.body for a in anns.values()) == {
            "Owned by sales since 2024", "Agreed", "This charter supersedes v1", "Be careful with this scope"}

        cap = anns[("dc_anchor", "Owned by sales since 2024")]
        assert cap.object_id == "TCARRY.L2.1" and cap.llm_eligible is True and cap.llm_role == "rationale"
        reply = anns[("dc_anchor", "Agreed")]
        assert reply.parent_id == cap.id and reply.llm_eligible is False

        new_doc = db_session.query(ProjectDocument).filter_by(project_id=target.id).one()
        assert anns[("document", "This charter supersedes v1")].object_id == str(new_doc.id)
        new_cc = db_session.query(M("project_nodes")).filter_by(project_id=target.id, level="CC").one()
        node_ann = anns[("project_node", "Be careful with this scope")]
        assert node_ann.object_id == str(new_cc.id) and node_ann.stale is False       # reset: fresh context

        # age is part of an annotation's weight: dates are carried over, not reset
        assert (datetime.utcnow() - cap.created_at).days >= 199
        assert cap.llm_weight == pytest.approx(compute_llm_weight(cap))
        assert result["components"]["annotations"]["skipped_by_type"] == {"signal": 1, "passage": 1}

    def test_without_the_documents_those_annotations_are_left_out(self, db_session, admin, source, target):
        _carry(db_session, source, target, admin, components=["annotations", "taxonomy"], scope="none")
        types = sorted(a.object_type for a in _rows(db_session, "work_annotations", target))
        assert types == ["dc_anchor", "dc_anchor", "project_node"]

    def test_without_the_nodes_node_annotations_are_left_out(self, db_session, admin, source, target):
        _carry(db_session, source, target, admin, components=["annotations"], scope="all")
        types = sorted(a.object_type for a in _rows(db_session, "work_annotations", target))
        assert types == ["dc_anchor", "dc_anchor", "document"]

    def test_the_source_keeps_its_own_annotations(self, db_session, admin, source, target):
        _carry(db_session, source, target, admin)
        assert len(_rows(db_session, "work_annotations", source["project"])) == 6


class TestDomScopeAndGlossary:
    def test_source_choices_replace_the_default_activation(self, db_session, admin, source, target):
        assert len(_rows(db_session, "dom_activations", target)) >= 2                     # defaults from creation
        _carry(db_session, source, target, admin, components=["dom_activation"], scope="none")
        rows = {r.dom_node_id: r for r in _rows(db_session, "dom_activations", target)}
        assert set(rows) == {"TCARRY.L2.1", "TCARRY.L2.2"}
        first = rows["TCARRY.L2.1"]
        assert (first.active, first.drill_down, first.driver, first.driver_note) == (True, True, "strategic", "why")
        assert rows["TCARRY.L2.2"].active is False
        assert first.assigned_by == admin.id

    def test_glossary_domains(self, db_session, admin, source, target):
        db_session.add(M("project_glossary_domains")(project_id=target.id, domain="Default", activated_by=admin.id))
        db_session.commit()
        _carry(db_session, source, target, admin, components=["glossary"], scope="none")
        assert {r.domain for r in _rows(db_session, "project_glossary_domains", target)} == {"DOM", "Finance"}


class TestTaxonomy:
    def test_tree_mappings_and_links_are_rebuilt_on_the_new_ids(self, db_session, admin, source, target):
        _carry(db_session, source, target, admin, components=["taxonomy"])
        nodes = {n.level: n for n in _rows(db_session, "project_nodes", target)}
        assert set(nodes) == {"BT", "CC", "RE"}
        assert nodes["CC"].parent_id == nodes["BT"].id and nodes["RE"].parent_id == nodes["CC"].id
        assert nodes["BT"].id != source["nodes"][0].id
        assert nodes["BT"].catalogue_change_summary is None                                 # old drift narrative dropped
        new_run = db_session.query(M("collection_runs")).filter_by(project_id=target.id).one()
        assert nodes["BT"].collection_run_id == new_run.id                                  # follows the copied collection
        mp = _rows(db_session, "dc_mappings", target)[0]
        assert mp.project_node_id == nodes["CC"].id and mp.dom_dc_id == "TCARRY.L2.1"
        link = _rows(db_session, "dc_re_links", target)[0]
        assert link.re_node_id == nodes["RE"].id

    def test_node_collection_is_empty_when_collections_are_not_copied(self, db_session, admin, source, target):
        _carry(db_session, source, target, admin, components=["taxonomy"], scope="none")
        assert all(n.collection_run_id is None for n in _rows(db_session, "project_nodes", target))


class TestOrganisation:
    def test_units_stakeholders_raci_and_links(self, db_session, admin, source, target):
        _carry(db_session, source, target, admin, components=["taxonomy", "organisation"])
        ous = {o.name: o for o in _rows(db_session, "org_units", target)}
        assert ous["Sales BU"].parent_id == ous["Group"].id
        rel = _rows(db_session, "org_unit_relations", target)[0]
        assert (rel.source_ou_id, rel.target_ou_id) == (ous["Sales BU"].id, ous["Group"].id)
        st = _rows(db_session, "stakeholders", target)[0]
        assert st.org_unit_id == ous["Sales BU"].id
        raci = db_session.query(M("citizenship_raci")).filter_by(stakeholder_id=st.id).one()
        assert (raci.dc_node_id, raci.raci_value) == ("TCARRY.L2.1", "R")
        acc = _rows(db_session, "dc_accountability", target)[0]
        assert acc.org_unit_id == ous["Sales BU"].id
        new_mapping = _rows(db_session, "dc_mappings", target)[0]
        assert _rows(db_session, "org_unit_dc_links", target)[0].dc_mapping_id == new_mapping.id

    def test_links_to_mappings_are_dropped_when_mappings_are_not_carried(self, db_session, admin, source, target):
        _carry(db_session, source, target, admin, components=["organisation"])
        assert _rows(db_session, "org_unit_dc_links", target)[0].dc_mapping_id is None


class TestMembers:
    def test_roles_and_live_scopes_only(self, db_session, admin, source, target, people):
        _carry(db_session, source, target, admin, components=["members"], scope="none")
        members = {m.user_id: m.role for m in _rows(db_session, "project_members", target)}
        assert members == {admin.id: "admin", people["carry_ana"].id: "analyst"}           # inactive user dropped, creator kept once
        scopes = _rows(db_session, "project_member_scopes", target)
        assert [(s.scope_value, s.access_level) for s in scopes] == [("TCARRY.L2.1", "read")]   # expired scope dropped

    def test_wizard_members_are_not_duplicated(self, db_session, admin, source, target, people):
        db_session.add(ProjectMember(project_id=target.id, user_id=people["carry_ana"].id, role="readonly", granted_by=admin.id))
        db_session.commit()
        _carry(db_session, source, target, admin, components=["members"], scope="none")
        roles = {m.user_id: m.role for m in _rows(db_session, "project_members", target)}
        assert roles[people["carry_ana"].id] == "readonly"                                  # the wizard's choice wins


class TestSettingsTypesAndDecisions:
    def test_settings_never_copy_secrets(self, db_session, admin, source, target):
        result = _carry(db_session, source, target, admin, components=["settings"], scope="none")
        db_session.refresh(target)
        assert target.jira_url == "https://jira.example" and target.servicenow_url == "https://snow.example"
        assert target.re_relevance_threshold == 0.8 and target.ann_marker_critical_bg == "#112233"
        assert target.jira_token is None
        assert result["components"]["settings"]["tokens_not_copied"] is True

    def test_document_types_without_duplicates(self, db_session, admin, source, target):
        db_session.add(M("project_document_types")(project_id=target.id, slug="charter", label="Charter (existing)"))
        db_session.add(M("project_document_types")(project_id=source["project"].id, slug="memo", label="Memo"))
        db_session.commit()
        _carry(db_session, source, target, admin, components=["document_types"], scope="none")
        slugs = sorted(r.slug for r in _rows(db_session, "project_document_types", target))
        assert slugs == ["charter", "memo"]

    def test_levers_templates_and_rules(self, db_session, admin, source, target, people):
        _carry(db_session, source, target, admin, components=["decision_config"], scope="none")
        lever = _rows(db_session, "action_levers", target)[0]
        tpl = _rows(db_session, "lever_action_templates", target)[0]
        assert lever.lever_name == "Hire" and tpl.lever_id == lever.id and tpl.label == "Recruit 2 FTE"
        assert _rows(db_session, "re_dispatch_rules", target)[0].assigned_to == people["carry_ana"].id


# ── What must stay behind ─────────────────────────────────────────────────────

class TestNothingProducedByTheOldModelsTravels:
    def test_documents_arrive_unparsed(self, db_session, admin, source, target):
        _carry(db_session, source, target, admin)
        doc = db_session.query(ProjectDocument).filter_by(project_id=target.id).one()
        assert (doc.status, doc.passage_count) == ("uploaded", 0)
        from core.models import DocumentPassage
        assert db_session.query(DocumentPassage).filter_by(document_id=doc.id).count() == 0

    def test_nothing_is_carried_unless_asked(self, db_session, admin, source, target):
        before = {t: len(_rows(db_session, t, target)) for t in ("work_annotations", "project_nodes", "org_units", "action_levers")}
        _carry(db_session, source, target, admin, components=[], scope="none")
        after = {t: len(_rows(db_session, t, target)) for t in before}
        assert before == after and set(before.values()) == {0}

    def test_the_source_project_is_unchanged(self, db_session, admin, source, target):
        counts = lambda: {t: len(_rows(db_session, t, source["project"])) for t in
                          ("work_annotations", "project_nodes", "org_units", "dom_activations", "project_members", "action_levers")}
        before = counts()
        _carry(db_session, source, target, admin)
        db_session.expire_all()
        assert counts() == before


class TestValidation:
    def test_unknown_component(self, db_session, admin, source, target):
        with pytest.raises(ValueError, match="Unknown component"):
            carry.carry_over(db_session, source_project_id=source["project"].id, target_project=target, user=admin,
                             components=["nope"])

    def test_same_project_and_missing_source(self, db_session, admin, source, target):
        with pytest.raises(ValueError):
            carry.carry_over(db_session, source_project_id=target.id, target_project=target, user=admin, components=["members"])
        with pytest.raises(LookupError):
            carry.carry_over(db_session, source_project_id=987654, target_project=target, user=admin, components=["members"])

    def test_summary_line(self, db_session, admin, source, target):
        text = carry.summarize(_carry(db_session, source, target, admin))
        assert "Documents: 1" in text and "Expert annotations: 4" in text and "Members & access rights: 2" in text


# ── Wizard end to end ─────────────────────────────────────────────────────────

class TestWizard:
    def test_sources_endpoint_lists_blocks_and_exclusions(self, auth_client, source):
        d = auth_client.get(f"/projects/{source['project'].id}/clone-sources", headers=XHR).json()
        assert {c["key"] for c in d["components"]} == set(carry.COMPONENT_KEYS)
        assert d["not_carried"] and any("Secrets" in t for t in d["not_carried"])

    def test_create_project_with_everything(self, auth_client, db_session, source):
        r = auth_client.post("/projects/new", data={
            "name": "Wizard Everything", "client": "ACME", "description": "", "version_label": "v1",
            "source_project_id": str(source["project"].id), "clone_scope": "all",
            "carry_components": ",".join(ALL)}, follow_redirects=False)
        assert r.status_code == 303
        project = db_session.query(Project).filter(Project.name == "Wizard Everything").one()
        loc = r.headers["location"]
        assert loc.startswith(f"/projects/{project.id}/documents?msg=cloned&count=1") and "carried=" in loc
        assert len(_rows(db_session, "work_annotations", project)) == 4
        assert len(_rows(db_session, "project_nodes", project)) == 3
        assert len(_rows(db_session, "org_units", project)) == 2
        # the creator is admin exactly once, and the source's analyst joined
        roles = {m.user_id: m.role for m in _rows(db_session, "project_members", project)}
        assert len(roles) == 2 and list(roles.values()).count("admin") == 1

    def test_blocks_only_no_documents(self, auth_client, db_session, source):
        r = auth_client.post("/projects/new", data={
            "name": "Wizard Frame Only", "client": "ACME", "description": "", "version_label": "",
            "source_project_id": str(source["project"].id), "clone_scope": "none",
            "carry_components": "taxonomy,organisation"}, follow_redirects=False)
        assert r.status_code == 303 and "count=0" in r.headers["location"]
        project = db_session.query(Project).filter(Project.name == "Wizard Frame Only").one()
        assert db_session.query(ProjectDocument).filter_by(project_id=project.id).count() == 0
        assert len(_rows(db_session, "project_nodes", project)) == 3

    def test_unknown_block_creates_nothing(self, auth_client, db_session, source):
        r = auth_client.post("/projects/new", data={
            "name": "Wizard Bad Block", "client": "", "description": "", "version_label": "",
            "source_project_id": str(source["project"].id), "clone_scope": "none",
            "carry_components": "taxonomy,bogus"}, follow_redirects=False)
        assert r.status_code == 303 and "error=clone" in r.headers["location"]
        db_session.expire_all()
        assert db_session.query(Project).filter(Project.name == "Wizard Bad Block").count() == 0

    def test_page_ships_the_checklist(self, auth_client, source):
        html = auth_client.get(f"/projects/new?from={source['project'].id}").text
        assert 'id="carry-list"' in html and 'name="carry_components"' in html and "What is never copied" in html

    def test_library_reports_what_was_carried(self, auth_client, source):
        html = auth_client.get(f"/projects/{source['project'].id}/documents?msg=cloned&count=0&carried=Expert%20annotations%3A%204").text
        assert "Carried over:" in html and "Expert annotations: 4" in html
