"""
Route coverage tests — exercise the major authenticated project page routes.

These were added for P1 #4 (audit ISO 25010): the HTTP layer was the weakest-
covered area. Each test drives a real request through the full middleware stack
(auth + CSRF) against a freshly created project, asserting the page renders.

The goal is breadth of route execution, not deep assertion: a 200 means the route,
its template, and the services it calls all ran without raising.
"""
import pytest
from core.models import Project


def _make_project(auth_client, db_session) -> int:
    """Create a project via the route and return its id."""
    auth_client.post(
        "/projects/new",
        data={"name": "Coverage Project", "client": "ACME",
              "description": "Route coverage", "version_label": "v0.1"},
        follow_redirects=False,
    )
    db_session.expire_all()
    proj = db_session.query(Project).order_by(Project.id.desc()).first()
    assert proj is not None
    return proj.id


@pytest.fixture(scope="function")
def project_id(auth_client, db_session):
    return _make_project(auth_client, db_session)


# ── Project landing & settings ──────────────────────────────────────────────────

class TestProjectCorePages:
    def test_dashboard(self, auth_client, project_id):
        r = auth_client.get(f"/projects/{project_id}", follow_redirects=False)
        assert r.status_code == 200

    def test_settings(self, auth_client, project_id):
        r = auth_client.get(f"/projects/{project_id}/settings", follow_redirects=False)
        assert r.status_code == 200

    def test_export(self, auth_client, project_id):
        r = auth_client.get(f"/projects/{project_id}/export", follow_redirects=False)
        assert r.status_code == 200


# ── Analytical surfaces ─────────────────────────────────────────────────────────

class TestProjectAnalyticsPages:
    def test_sdri(self, auth_client, project_id):
        r = auth_client.get(f"/projects/{project_id}/sdri", follow_redirects=False)
        assert r.status_code == 200

    def test_excom(self, auth_client, project_id):
        r = auth_client.get(f"/projects/{project_id}/excom", follow_redirects=False)
        assert r.status_code == 200

    def test_tif(self, auth_client, project_id):
        r = auth_client.get(f"/projects/{project_id}/tif", follow_redirects=False)
        assert r.status_code == 200

    def test_evolution(self, auth_client, project_id):
        r = auth_client.get(f"/projects/{project_id}/evolution", follow_redirects=False)
        assert r.status_code == 200


# ── DC / citizenship / workspace ────────────────────────────────────────────────

class TestProjectWorkspacePages:
    def test_citizenship(self, auth_client, project_id):
        r = auth_client.get(f"/projects/{project_id}/citizenship", follow_redirects=False)
        assert r.status_code == 200

    def test_dc_dashboard(self, auth_client, project_id):
        r = auth_client.get(f"/projects/{project_id}/dc-dashboard", follow_redirects=False)
        assert r.status_code == 200

    def test_my_workspace(self, auth_client, project_id):
        r = auth_client.get(f"/projects/{project_id}/my-workspace", follow_redirects=False)
        assert r.status_code == 200

    def test_admin_workspace(self, auth_client, project_id):
        r = auth_client.get(f"/projects/{project_id}/admin-workspace", follow_redirects=False)
        assert r.status_code == 200

    def test_my_realizations(self, auth_client, project_id):
        r = auth_client.get(f"/projects/{project_id}/my-realizations", follow_redirects=False)
        assert r.status_code == 200


# ── Documents & matrices ────────────────────────────────────────────────────────

class TestProjectDocumentPages:
    def test_documents(self, auth_client, project_id):
        r = auth_client.get(f"/projects/{project_id}/documents", follow_redirects=False)
        assert r.status_code == 200

    def test_matrix_bt_cc(self, auth_client, project_id):
        r = auth_client.get(f"/projects/{project_id}/matrix/bt_cc", follow_redirects=False)
        assert r.status_code == 200


# ── Authorisation guards ────────────────────────────────────────────────────────

class TestRouteAuthGuards:
    def test_unauthenticated_redirects_to_login(self, client, project_id):
        # A bare client with no session must be bounced from a project page.
        # (client is the underlying TestClient — re-create without auth cookies.)
        client.cookies.clear()
        r = client.get(f"/projects/{project_id}", follow_redirects=False)
        assert r.status_code in (302, 303)
        assert "login" in r.headers.get("location", "")

    def test_nonexistent_project_404(self, auth_client):
        r = auth_client.get("/projects/999999", follow_redirects=False)
        assert r.status_code == 404


# ── Auth / admin pages ──────────────────────────────────────────────────────────

class TestAuthAdminPages:
    def test_profile(self, auth_client):
        assert auth_client.get("/profile", follow_redirects=False).status_code == 200

    def test_admin_users(self, auth_client):
        assert auth_client.get("/admin/users", follow_redirects=False).status_code == 200

    def test_admin_audit(self, auth_client):
        assert auth_client.get("/admin/audit", follow_redirects=False).status_code == 200

    def test_admin_settings(self, auth_client):
        # Regression guard: this page 500'd before get_api_key was imported.
        assert auth_client.get("/admin/settings", follow_redirects=False).status_code == 200

    def test_admin_settings_import(self, auth_client):
        # Regression guard: this page 500'd before get_sidebar_context was imported.
        assert auth_client.get("/admin/settings/import", follow_redirects=False).status_code == 200

    def test_admin_project_members(self, auth_client):
        assert auth_client.get("/admin/project-members", follow_redirects=False).status_code == 200

    def test_admin_restore(self, auth_client):
        assert auth_client.get("/admin/restore", follow_redirects=False).status_code == 200

    def test_global_workspace(self, auth_client):
        assert auth_client.get("/workspace", follow_redirects=False).status_code == 200

    def test_api_keys_list(self, auth_client):
        assert auth_client.get("/api/v1/auth/api-keys", follow_redirects=False).status_code == 200

    def test_maintenance_health(self, auth_client):
        assert auth_client.get("/admin/settings/maintenance", follow_redirects=False).status_code == 200


# ── Decisions pages (regression: deprecated TemplateResponse signature 500'd these) ──

class TestDecisionsPages:
    def test_decisions_list(self, auth_client, project_id):
        assert auth_client.get(f"/projects/{project_id}/decisions", follow_redirects=False).status_code == 200

    def test_decisions_portfolio(self, auth_client, project_id):
        assert auth_client.get(f"/projects/{project_id}/decisions/portfolio", follow_redirects=False).status_code == 200

    def test_decisions_quality(self, auth_client, project_id):
        assert auth_client.get(f"/projects/{project_id}/decisions/quality", follow_redirects=False).status_code == 200

    def test_decisions_reviews(self, auth_client, project_id):
        assert auth_client.get(f"/projects/{project_id}/decisions/reviews", follow_redirects=False).status_code == 200


class TestDecisionCaseSubPages:
    """Detail sub-pages for a real case — these exercise decision_page_routes
    deeply (enrichment, causal tree, brief, decision record)."""

    @pytest.fixture(scope="function")
    def case_id(self, auth_client, db_session, project_id):
        from core.models import DecisionCase
        case = DecisionCase(project_id=project_id, title="Coverage case",
                            status="qualified")
        db_session.add(case)
        db_session.commit()
        return case.id

    def test_case_detail(self, auth_client, project_id, case_id):
        assert auth_client.get(f"/projects/{project_id}/decisions/{case_id}", follow_redirects=False).status_code == 200

    def test_case_causal_tree(self, auth_client, project_id, case_id):
        assert auth_client.get(f"/projects/{project_id}/decisions/{case_id}/causal-tree", follow_redirects=False).status_code == 200

    def test_case_brief(self, auth_client, project_id, case_id):
        assert auth_client.get(f"/projects/{project_id}/decisions/{case_id}/brief", follow_redirects=False).status_code == 200

    def test_case_record(self, auth_client, project_id, case_id):
        assert auth_client.get(f"/projects/{project_id}/decisions/{case_id}/record", follow_redirects=False).status_code == 200


# ── Training hub (regression: same deprecated signature) ─────────────────────────

class TestTrainingPages:
    def test_training_hub(self, auth_client):
        assert auth_client.get("/training", follow_redirects=False).status_code == 200

    def test_persona_analyst(self, auth_client):
        assert auth_client.get("/training/analyst", follow_redirects=False).status_code == 200

    def test_persona_semantic_engineer(self, auth_client):
        assert auth_client.get("/training/semantic-engineer", follow_redirects=False).status_code == 200


# ── Node / matrix / DC-matrix pages ──────────────────────────────────────────────

class TestNodeAndMatrixPages:
    def test_roadmap(self, auth_client, project_id):
        # Regression guard: roadmap_view 500'd when RM_ROWS referenced a Jinja
        # variable that had become a JS const (Undefined not JSON serializable).
        assert auth_client.get(f"/projects/{project_id}/nodes/roadmap", follow_redirects=False).status_code == 200

    def test_nodes_business_target(self, auth_client, project_id):
        assert auth_client.get(f"/projects/{project_id}/nodes/business_target", follow_redirects=True).status_code == 200

    def test_nodes_critical_capability(self, auth_client, project_id):
        assert auth_client.get(f"/projects/{project_id}/nodes/critical_capability", follow_redirects=True).status_code == 200

    def test_matrix_cc_bp(self, auth_client, project_id):
        assert auth_client.get(f"/projects/{project_id}/matrix/cc_bp", follow_redirects=False).status_code == 200

    def test_matrix_bp_dc(self, auth_client, project_id):
        assert auth_client.get(f"/projects/{project_id}/matrix/bp_dc", follow_redirects=False).status_code == 200

    def test_matrix_dc_re(self, auth_client, project_id):
        assert auth_client.get(f"/projects/{project_id}/matrix/dc_re", follow_redirects=False).status_code == 200

    def test_dc_matrix(self, auth_client, project_id):
        assert auth_client.get(f"/projects/{project_id}/dc-matrix", follow_redirects=False).status_code == 200


# ── Org-units pages ──────────────────────────────────────────────────────────────

class TestOrgUnitsPages:
    def test_org_units_tree(self, auth_client, project_id):
        assert auth_client.get(f"/projects/{project_id}/org/units/tree", follow_redirects=True).status_code == 200

    def test_org_graph(self, auth_client, project_id):
        assert auth_client.get(f"/projects/{project_id}/org/graph", follow_redirects=True).status_code == 200

    def test_org_import_page(self, auth_client, project_id):
        assert auth_client.get(f"/projects/{project_id}/org/import", follow_redirects=True).status_code == 200


# ── Glossary pages ───────────────────────────────────────────────────────────────

class TestGlossaryPages:
    def test_glossary_list(self, auth_client, project_id):
        assert auth_client.get("/glossary/", follow_redirects=True).status_code == 200

    def test_glossary_new(self, auth_client, project_id):
        assert auth_client.get("/glossary/new", follow_redirects=True).status_code == 200

    def test_glossary_notifications(self, auth_client, project_id):
        assert auth_client.get("/glossary/notifications", follow_redirects=True).status_code == 200

    def test_glossary_graph_data(self, auth_client, project_id):
        assert auth_client.get("/glossary/graph-data", follow_redirects=True).status_code == 200

    def test_glossary_import(self, auth_client, project_id):
        assert auth_client.get("/glossary/import", follow_redirects=True).status_code == 200


# ── Mutations (POST/PATCH/DELETE) — the write surface ────────────────────────────
# These exercise the mutation paths end-to-end and assert persistence. Several
# guard real production bugs found while writing them (see comments).

class TestNodeMutations:
    def test_add_business_target_persists(self, auth_client, db_session, project_id):
        from core.models import ProjectNode
        r = auth_client.post(
            f"/projects/{project_id}/nodes/business_target/add",
            data={"name": "BT Coverage", "description": "added by test"},
            follow_redirects=False,
        )
        assert r.status_code in (200, 303)
        db_session.expire_all()
        n = (db_session.query(ProjectNode)
             .filter(ProjectNode.project_id == project_id,
                     ProjectNode.level == "business_target",
                     ProjectNode.name == "BT Coverage").count())
        assert n == 1, "business target was not persisted"


class TestGlossaryMutations:
    def test_create_term_persists(self, auth_client, db_session, project_id):
        from core.models import GlossaryTerm
        r = auth_client.post(
            "/glossary/new",
            data={"term": "CoverageTerm", "definition": "a term created by test",
                  "term_type": "vocabulary"},
            follow_redirects=False,
        )
        assert r.status_code in (200, 302, 303)
        db_session.expire_all()
        t = db_session.query(GlossaryTerm).filter(GlossaryTerm.term == "CoverageTerm").count()
        assert t == 1, "glossary term was not persisted"


class TestOrgUnitMutations:
    """Regression: the entire OrgUnit write surface was 500-ing in production.
    log_action was not imported (NameError on create/edit/delete/dc-link), and
    the lifecycle OrgUnitRelation inserts omitted the NOT NULL source_ou_id /
    target_ou_id columns (IntegrityError on create-relation, move, closure)."""

    def _create(self, auth_client, project_id, name="Dept"):
        r = auth_client.post(f"/projects/{project_id}/org/units",
                             json={"name": name}, follow_redirects=False)
        return r

    def test_create_persists(self, auth_client, db_session, project_id):
        from core.models import OrgUnit
        r = self._create(auth_client, project_id, "Engineering")
        assert r.status_code == 200, "org unit create regressed"
        assert r.json().get("created") is True
        db_session.expire_all()
        o = db_session.query(OrgUnit).filter(OrgUnit.project_id == project_id,
                                             OrgUnit.name == "Engineering").count()
        assert o == 1

    def test_patch_renames(self, auth_client, db_session, project_id):
        from core.models import OrgUnit
        uid = self._create(auth_client, project_id, "Before").json()["id"]
        r = auth_client.patch(f"/projects/{project_id}/org/units/{uid}",
                              json={"name": "After"}, follow_redirects=False)
        assert r.status_code == 200
        db_session.expire_all()
        ou = db_session.query(OrgUnit).filter(OrgUnit.id == uid).first()
        assert ou.name == "After"

    def test_close_dissolves(self, auth_client, db_session, project_id):
        from core.models import OrgUnit
        uid = self._create(auth_client, project_id, "ToClose").json()["id"]
        r = auth_client.post(
            f"/projects/{project_id}/org/units/{uid}/close",
            json={"valid_to": "2026", "change_type": "dissolved", "reason": "test"},
            follow_redirects=False,
        )
        assert r.status_code == 200, "org unit closure regressed"
        db_session.expire_all()
        ou = db_session.query(OrgUnit).filter(OrgUnit.id == uid).first()
        assert ou.status == "inactive"


class TestMatrixMutations:
    """Matrix cell scoring — a core DOM-DL alignment path."""

    def _two_nodes(self, auth_client, db_session, project_id):
        from core.models import ProjectNode
        auth_client.post(f"/projects/{project_id}/nodes/business_target/add",
                         data={"name": "BT-M", "description": ""}, follow_redirects=False)
        auth_client.post(f"/projects/{project_id}/nodes/critical_capability/add",
                         data={"name": "CC-M", "description": ""}, follow_redirects=False)
        db_session.expire_all()
        bt = db_session.query(ProjectNode).filter_by(project_id=project_id, level="business_target").first()
        cc = db_session.query(ProjectNode).filter_by(project_id=project_id, level="critical_capability").first()
        return bt, cc

    def test_score_cell_persists_edge(self, auth_client, db_session, project_id):
        from core.models import ProjectEdge
        bt, cc = self._two_nodes(auth_client, db_session, project_id)
        r = auth_client.post(
            f"/projects/{project_id}/matrix/bt_cc/score",
            data={"source_type": "business_target", "source_id": str(bt.id),
                  "target_type": "critical_capability", "target_id": str(cc.id),
                  "impact": "significant", "impact_note": "scored by test"},
            follow_redirects=False,
        )
        assert r.status_code in (200, 303)
        db_session.expire_all()
        e = (db_session.query(ProjectEdge)
             .filter(ProjectEdge.project_id == project_id,
                     ProjectEdge.source_id == str(bt.id),
                     ProjectEdge.target_id == str(cc.id)).first())
        assert e is not None and e.impact == "significant"


class TestDecisionCaseLifecycle:
    """Decision-case create, PATCH, and the full state machine — the spine of the
    DOM-DL decision loop. These run against the JSON API mounted at /api/v1."""

    API = "/api/v1/projects"

    def _create_case(self, auth_client, project_id, title="Lifecycle case"):
        return auth_client.post(f"{self.API}/{project_id}/decisions",
                                json={"title": title}, follow_redirects=False)

    def test_create_case(self, auth_client, db_session, project_id):
        from core.models import DecisionCase
        r = self._create_case(auth_client, project_id, "New case")
        assert r.status_code == 201
        assert r.json()["status"] == "draft"
        db_session.expire_all()
        c = db_session.query(DecisionCase).filter_by(project_id=project_id, title="New case").first()
        assert c is not None

    def test_patch_case(self, auth_client, db_session, project_id):
        from core.models import DecisionCase
        cid = self._create_case(auth_client, project_id).json()["id"]
        r = auth_client.patch(f"{self.API}/{project_id}/decisions/{cid}",
                              json={"title": "Patched", "description": "d"},
                              follow_redirects=False)
        assert r.status_code == 200
        db_session.expire_all()
        assert db_session.query(DecisionCase).get(cid).title == "Patched"

    def test_full_lifecycle_transitions(self, auth_client, db_session, project_id):
        from core.models import DecisionCase
        cid = self._create_case(auth_client, project_id).json()["id"]
        from packages.decisions.services import evaluation_service as ev, selection_service as sel
        from core.models import DecisionOption, User
        r = auth_client.post(f"{self.API}/{project_id}/decisions/{cid}/transition", json={"to_status": "qualified"})
        assert r.json()["status"] == "options_ready"            # the case is prepared
        case, admin = db_session.get(DecisionCase, cid), db_session.query(User).filter_by(username="admin").one()
        option = db_session.query(DecisionOption).filter_by(case_id=cid).first()
        for criterion in ev.CRITERIA:
            ev.assess(db_session, option, criterion, 1, "checked", admin)
        ev.rerun_case(db_session, cid, admin.id)
        sel.select_option(db_session, case, option, admin.id)
        db_session.commit()
        r = auth_client.post(f"{self.API}/{project_id}/decisions/{cid}/validate", json={"action": "approve", "reason": "ok"})
        assert r.status_code == 200, r.text
        for status in ["executing", "monitoring", "closed"]:
            r = auth_client.post(f"{self.API}/{project_id}/decisions/{cid}/transition",
                                 json={"to_status": status}, follow_redirects=False)
            assert r.status_code == 200, f"transition to {status} failed"
        db_session.expire_all()
        assert db_session.query(DecisionCase).get(cid).status == "closed"

    def test_invalid_transition_rejected(self, auth_client, project_id):
        cid = self._create_case(auth_client, project_id).json()["id"]
        r = auth_client.post(f"{self.API}/{project_id}/decisions/{cid}/transition",
                             json={"to_status": "not_a_state"}, follow_redirects=False)
        assert r.status_code == 400

    def test_abandon_case(self, auth_client, db_session, project_id):
        from core.models import DecisionCase
        cid = self._create_case(auth_client, project_id).json()["id"]
        r = auth_client.post(f"{self.API}/{project_id}/decisions/{cid}/transition",
                             json={"to_status": "abandoned", "reason": "test"},
                             follow_redirects=False)
        assert r.status_code == 200
        db_session.expire_all()
        assert db_session.query(DecisionCase).get(cid).status == "abandoned"
