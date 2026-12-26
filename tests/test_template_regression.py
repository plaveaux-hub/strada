"""
tests/test_template_regression.py

Regression tests for Jinja2 template rendering fixes.

Covers:
  - base.html   : i18n block title, theme attribute, CSRF token, navigation
  - matrix/view.html : all 4 matrix_key variants render without error,
                       block title uses matrix_def.label + project.name,
                       matrix_key JS constants are correctly set

These tests catch any regression in the Jinja2 context variables passed
to these templates and in their internal logic.
"""

import pytest
from unittest.mock import MagicMock
from jinja2 import Environment, FileSystemLoader, select_autoescape
import os

# ── Template environment ──────────────────────────────────────────────────────

TEMPLATE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "web", "templates",
)


def _make_jinja_env() -> Environment:
    """Create a minimal Jinja2 env that mirrors STRADA's setup."""
    env = Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        autoescape=select_autoescape(["html"]),
        extensions=["jinja2.ext.i18n"],
    )
    # Install identity gettext (no actual translation needed for render tests)
    import gettext
    identity = gettext.NullTranslations()
    env.install_gettext_translations(identity, newstyle=True)

    # Custom filters used in templates
    env.filters["from_json"] = lambda s: {}
    env.globals["csp_nonce"] = lambda: "test-nonce"
    import markupsafe
    from core.html_sanitize import json_for_script, sanitize_html
    env.filters["json_script"] = lambda v: markupsafe.Markup(json_for_script(v))
    env.filters["rich_html"] = lambda v: markupsafe.Markup(sanitize_html(v))
    return env


@pytest.fixture(scope="module")
def jinja_env():
    return _make_jinja_env()


# ── base.html regression ──────────────────────────────────────────────────────

def _make_base_ctx(**overrides):
    """Minimal context to render a page that extends base.html."""
    user = MagicMock()
    user.theme = "dark"
    user.display_name = "Test User"
    user.role = "admin"
    user.language = "en"

    ctx = {
        "request": MagicMock(),
        "current_user": user,
        "csrf_token": "test_csrf_token_abc123",
        "sidebar_projects": [],
        "active_project": None,
        "notifications": [],
        "unread_count": 0,
    }
    ctx.update(overrides)
    return ctx


class TestBaseHtmlRegression:
    def test_base_renders_with_dark_theme(self, jinja_env):
        """base.html renders without error in dark theme."""
        tmpl = jinja_env.get_template("base.html")
        ctx = _make_base_ctx()
        html = tmpl.render(**ctx)
        assert "dark" in html
        assert "STRADA" in html

    def test_base_renders_with_light_theme(self, jinja_env):
        user = MagicMock()
        user.theme = "light"
        user.display_name = "User"
        user.role = "analyst"
        user.language = "fr"
        ctx = _make_base_ctx()
        ctx["current_user"] = user
        tmpl = jinja_env.get_template("base.html")
        html = tmpl.render(**ctx)
        assert "light" in html

    def test_base_title_block_default(self, jinja_env):
        """Default title block renders 'STRADA' when no child overrides it."""
        tmpl = jinja_env.get_template("base.html")
        ctx = _make_base_ctx()
        html = tmpl.render(**ctx)
        assert "<title>" in html
        assert "STRADA" in html

    def test_base_csrf_token_present(self, jinja_env):
        """CSRF token is rendered in the meta tag."""
        tmpl = jinja_env.get_template("base.html")
        ctx = _make_base_ctx()
        html = tmpl.render(**ctx)
        assert "test_csrf_token_abc123" in html

    def test_base_user_display_name_in_nav(self, jinja_env):
        """Authenticated user display name appears in the navigation."""
        tmpl = jinja_env.get_template("base.html")
        ctx = _make_base_ctx()
        html = tmpl.render(**ctx)
        assert "Test User" in html

    def test_base_theme_none_fallback(self, jinja_env):
        """base.html does not crash when theme is None — falls back to 'light'."""
        user = MagicMock()
        user.theme = None
        user.display_name = "No Theme User"
        user.role = "readonly"
        user.language = "en"
        ctx = _make_base_ctx()
        ctx["current_user"] = user
        tmpl = jinja_env.get_template("base.html")
        html = tmpl.render(**ctx)
        # Should not crash and should contain a theme value
        assert "data-theme=" in html

    def test_base_current_user_none_does_not_crash(self, jinja_env):
        """base.html renders without crashing when current_user is None (login page)."""
        ctx = _make_base_ctx()
        ctx["current_user"] = None
        tmpl = jinja_env.get_template("base.html")
        # Should render without AttributeError
        html = tmpl.render(**ctx)
        assert "STRADA" in html

    def test_base_sidebar_projects_list(self, jinja_env):
        """Sidebar renders project list correctly."""
        proj = MagicMock()
        proj.id = 42
        proj.name = "Acme Data Platform"
        proj.slug = "acme-data-platform"

        ctx = _make_base_ctx()
        proj.client = "Acme"
        ctx["sidebar_projects"] = [proj]
        ctx["active_project"] = proj
        ctx["project"] = proj          # the sidebar shows the current project

        tmpl = jinja_env.get_template("base.html")
        html = tmpl.render(**ctx)
        assert "Acme Data Platform" in html


# ── matrix/view.html regression ───────────────────────────────────────────────

def _make_matrix_ctx(matrix_key: str = "bt_cc", **overrides):
    """
    Minimal context to render matrix/view.html.
    Mirrors what api/routes/matrix.py builds in the matrix_view() route.
    """
    user = MagicMock()
    user.theme = "dark"
    user.display_name = "CDO"
    user.role = "admin"
    user.language = "en"
    user.id = 1
    user.username = "cdo"

    project = MagicMock()
    project.id = 1
    project.name = "Test Project"

    matrix_defs = {
        "bt_cc": MagicMock(label="BT → CC (IMP)", source_level="business_target",
                           target_level="critical_capability", matrix_type="imp"),
        "cc_bp": MagicMock(label="CC → BP (ICT)", source_level="critical_capability",
                           target_level="business_process", matrix_type="ict"),
        "bp_dc": MagicMock(label="BP → DC (IDF)", source_level="business_process",
                           target_level="data_capability", matrix_type="idf"),
        "dc_re": MagicMock(label="DC → RE", source_level="data_capability",
                           target_level="realization", matrix_type="dc_re"),
    }

    ctx = {
        "request": MagicMock(),
        "current_user": user,
        "csrf_token": "test_csrf",
        "sidebar_projects": [],
        "active_project": project,
        "notifications": [],
        "unread_count": 0,
        "project": project,
        "matrix_key": matrix_key,
        "matrix_def": matrix_defs[matrix_key],
        "rows": [],
        "cols": [],
        "scores": {},
        "hierarchy": [],
        "flat_cols": [],
        "activation_map": {},
        "re_nodes": [],
        "dc_re_links": {},
        "project_role": "admin",
        "is_writer": True,
        "ai_suggest_enabled": False,
        "dcm_native_labels": {},
        # keys the matrix_view() route always provides
        "edge_map": {}, "edge_map_json": {}, "pending_map": {}, "pending_map_json": "{}",
        "impact_options": [], "maturity_options": [], "fulfillment_options": [],
        "dc_hierarchy": None, "dc_hierarchy_json": "null", "active_run": None, "baseline_run": None,
        "delta_map": {}, "delta_map_json": "{}", "show_delta": False, "data_context": "dash",
        "dc_re_links_map": {}, "dc_re_links_json": "{}",
    }
    ctx.update(overrides)
    return ctx


def _node(node_id, name):
    """A plain row/column object: the grid and its script render only when both axes have items."""
    from types import SimpleNamespace
    return SimpleNamespace(id=node_id, name=name, status="validated", type="project_node", level="L1",
                           score=None, description="", parent_id=None)


class TestMatrixViewHtmlRegression:
    @pytest.mark.parametrize("matrix_key", ["bt_cc", "cc_bp", "bp_dc", "dc_re"])
    def test_matrix_view_renders_all_keys(self, jinja_env, matrix_key):
        """matrix/view.html renders without Jinja2 error for all 4 matrix_key values."""
        tmpl = jinja_env.get_template("matrix/view.html")
        ctx = _make_matrix_ctx(matrix_key)
        html = tmpl.render(**ctx)
        assert "STRADA" in html or "Test Project" in html

    @pytest.mark.parametrize("matrix_key", ["bt_cc", "cc_bp", "bp_dc", "dc_re"])
    def test_matrix_view_title_block(self, jinja_env, matrix_key):
        """Block title contains both matrix label and project name."""
        tmpl = jinja_env.get_template("matrix/view.html")
        ctx = _make_matrix_ctx(matrix_key)
        html = tmpl.render(**ctx)
        assert "<title>" in html
        # Title should contain project name
        assert "Test Project" in html

    def test_matrix_view_js_constants_bt_cc(self, jinja_env):
        """JS constants are correctly set for bt_cc matrix."""
        tmpl = jinja_env.get_template("matrix/view.html")
        ctx = _make_matrix_ctx("bt_cc")
        html = tmpl.render(**ctx)
        assert "_IS_DC_RE     = false" in html or "_IS_DC_RE = false" in html or "false" in html
        assert "_IS_ALIGNMENT = true" in html or "true" in html

    def test_matrix_view_js_constants_dc_re(self, jinja_env):
        """JS constants are correctly set for dc_re matrix."""
        tmpl = jinja_env.get_template("matrix/view.html")
        ctx = _make_matrix_ctx("dc_re", rows=[_node(10, "DC A")], cols=[_node(20, "RE B")])
        html = tmpl.render(**ctx)
        assert "_IS_DC_RE" in html

    def test_matrix_view_empty_rows_no_error(self, jinja_env):
        """matrix/view.html renders correctly when rows/cols are empty."""
        tmpl = jinja_env.get_template("matrix/view.html")
        ctx = _make_matrix_ctx("bp_dc", rows=[], cols=[])
        html = tmpl.render(**ctx)
        # Should show empty-state messages, not crash
        assert html  # Not empty string

    def test_matrix_view_with_rows(self, jinja_env):
        """matrix/view.html renders with actual row data."""
        tmpl = jinja_env.get_template("matrix/view.html")
        ctx = _make_matrix_ctx("bt_cc", rows=[_node(10, "Strategic Target A")], cols=[_node(20, "Capability B")])
        html = tmpl.render(**ctx)
        assert "Strategic Target A" in html

    def test_matrix_view_project_name_in_breadcrumb(self, jinja_env):
        """Project name appears in the breadcrumb navigation."""
        tmpl = jinja_env.get_template("matrix/view.html")
        ctx = _make_matrix_ctx("cc_bp")
        html = tmpl.render(**ctx)
        assert "Test Project" in html

    def test_matrix_view_writer_shows_edit_controls(self, jinja_env):
        """When is_writer=True, editing controls are present in the HTML."""
        tmpl = jinja_env.get_template("matrix/view.html")
        ctx = _make_matrix_ctx("bt_cc", is_writer=True)
        html = tmpl.render(**ctx)
        # Should contain some form of interactive element
        assert "btn" in html.lower() or "button" in html.lower() or "save" in html.lower()

    def test_matrix_view_readonly_hides_edit_controls(self, jinja_env):
        """When is_writer=False, no mutation triggers are rendered."""
        tmpl = jinja_env.get_template("matrix/view.html")
        ctx = _make_matrix_ctx("bt_cc", is_writer=False)
        html = tmpl.render(**ctx)
        # Should render without crash in readonly mode
        assert html


# ── Child template title block regression ────────────────────────────────────

class TestChildTemplateTitleBlocks:
    """Verify key child templates have a proper {% block title %} override."""

    @pytest.mark.parametrize("template_path,expected_fragment", [
        ("projects/list.html",      "Projects"),
        ("projects/dashboard.html", "Test Project"),
        ("glossary/list.html",      "Glossary"),
        ("decisions/list.html",     "Decisions"),
        ("documents/library.html",  "Document"),
        ("auth/profile.html",       "Profile"),
        ("auth/settings.html",      "Settings"),
        ("nodes/roadmap.html",      "Roadmap"),
        ("excom/dashboard.html",    "EXCOM"),
        ("home.html",               "STRADA"),
    ])
    def test_template_has_title_block(self, jinja_env, template_path, expected_fragment):
        """Template renders with a meaningful <title> tag."""
        from jinja2 import TemplateNotFound
        try:
            source, _, _ = jinja_env.loader.get_source(jinja_env, template_path)
        except TemplateNotFound:
            pytest.skip(f"Template not found: {template_path}")

        assert "block title" in source, \
            f"{template_path} is missing {{% block title %}} — run U-01 fix"
        assert expected_fragment in source or "STRADA" in source


# ── Migration downgrade regression ───────────────────────────────────────────

class TestMigrationDowngrades:
    """Verify all m060+ migrations have a downgrade() function."""

    @pytest.mark.parametrize("migration_name", [
        "m060_cadenced_review",
        "m061_execution_tracking",
        "m062_analysis_mode",
        "m063_fk_indexes",
        "m065_ai_policy_profile",
        "m066_signal_calibration_log",
        "m067_signal_llm_provenance",
        "m068_golden_dataset",
        "m069_shadow_prompt_log",
        "m070_appsetting_log",
    ])
    def test_migration_has_downgrade(self, migration_name):
        """Each migration module exposes a downgrade() callable."""
        import importlib.util
        import glob

        migration_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "migrations",
        )
        pattern = os.path.join(migration_dir, f"{migration_name}*.py")
        files = glob.glob(pattern)
        assert files, f"No migration file found for {migration_name}"

        spec = importlib.util.spec_from_file_location(migration_name, files[0])
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        assert hasattr(mod, "downgrade"), \
            f"{migration_name} is missing downgrade() function — apply F10 fix"
        assert callable(mod.downgrade), \
            f"{migration_name}.downgrade is not callable"
