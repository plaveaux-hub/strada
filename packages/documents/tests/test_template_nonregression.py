"""
Non-regression tests for critical Jinja2 templates.

These tests verify that key templates parse correctly and that
Jinja2 variable usage follows the | tojson convention for JS contexts.

Run: python -m pytest packages/documents/tests/test_template_nonregression.py -v
"""
import os
import re
import pytest

TEMPLATE_DIR = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "web", "templates"
)

CRITICAL_TEMPLATES = [
    "base.html",
    "matrix/view.html",
    "documents/library.html",
    "projects/settings.html",
    "decisions/detail.html",
]


def _read_template(name: str) -> str:
    path = os.path.join(TEMPLATE_DIR, name)
    with open(path, encoding="utf-8") as f:
        return f.read()


def _find_script_blocks(content: str) -> list[str]:
    """Extract content of all <script>…</script> blocks."""
    return re.findall(r"<script[^>]*>(.*?)</script>", content, re.DOTALL)


class TestBaseHtml:
    """base.html non-regression checks."""

    def test_file_exists(self):
        path = os.path.join(TEMPLATE_DIR, "base.html")
        assert os.path.exists(path), "base.html not found"

    def test_no_unescaped_jinja_in_js_strings(self):
        """Variables in JS string literals must use | tojson, not raw {{ }}."""
        content = _read_template("base.html")
        scripts = _find_script_blocks(content)
        raw_in_string = re.compile(
            r"""(['"]).*?\{\{(?!\s*[\w.]+\s*\|\s*tojson).*?\}\}.*?\1"""
        )
        # {{ project.id }} / {{ node.id }} are trusted integer IDs interpolated
        # into URL paths — the established safe idiom across the codebase.
        id_path  = re.compile(r"\{\{\s*\w+\.id\s*\}\}")
        # Any interpolation that ends in '| tojson' is correctly escaped,
        # including gettext-wrapped ones like {{ _("X") | tojson }}.
        tojson_ok = re.compile(r"\{\{.*?\|\s*tojson\s*\}\}")
        violations = []
        for block in scripts:
            for m in raw_in_string.finditer(block):
                snippet = m.group(0)
                # Remove safe integer-id paths and all tojson-escaped interpolations,
                # then flag only genuinely raw {{ ... }} left inside the JS string.
                residue = id_path.sub("", snippet)
                residue = tojson_ok.sub("", residue)
                if re.search(r"\{\{.*?\}\}", residue):
                    violations.append(snippet[:80])
        assert not violations, (
            f"Unescaped Jinja2 in JS string literals:\n" + "\n".join(violations[:5])
        )

    def test_apifetch_defined(self):
        content = _read_template("base.html")
        assert "window.apiFetch" in content, "apiFetch not defined in base.html"

    def test_csrf_inject_present(self):
        content = _read_template("base.html")
        assert "_csrf_token" in content, "CSRF inject missing from base.html"

    def test_no_bare_script_src_to_deleted_uikit(self):
        """ui-kit JS files that no longer exist must not be referenced."""
        content = _read_template("base.html")
        deleted_files = [
            "command-palette.js",
            "dom-info-modal.js",
            "lexicon-highlighter.js",
            "theme-toggle.js",
            "toast.js",
        ]
        for f in deleted_files:
            assert f'src="/static/js/ui-kit/{f}"' not in content, (
                f"Deleted ui-kit file still referenced: {f}"
            )

    def test_annotation_drawer_partial_exists(self):
        # The annotation drawer is a per-page include, not a global base.html
        # element — pages that need it include ui-kit/_annotation_drawer.html.
        path = os.path.join(TEMPLATE_DIR, "ui-kit", "_annotation_drawer.html")
        assert os.path.exists(path), (
            "Annotation drawer partial ui-kit/_annotation_drawer.html missing"
        )


class TestNoJinjaControlInAnyScript:
    """Repo-wide guard: no Jinja control-flow tags ({% if/for/elif/else %}) inside
    any <script> block. This anti-pattern breaks JS silently and has recurred across
    templates; building data server-side and injecting via `{{ var | tojson }}` is
    the required idiom. Pure expressions ({{ x | tojson }}) remain allowed."""

    def test_no_jinja_control_flow_in_scripts(self):
        control = re.compile(r"\{%\s*(if|for|elif|else|endif|endfor)\b")
        violations = []
        for root, _dirs, files in os.walk(TEMPLATE_DIR):
            for fn in files:
                if not fn.endswith(".html"):
                    continue
                full = os.path.join(root, fn)
                content = open(full, encoding="utf-8").read()
                for block in _find_script_blocks(content):
                    if control.search(block):
                        rel = os.path.relpath(full, TEMPLATE_DIR)
                        # surface the first offending tag for the failure message
                        m = control.search(block)
                        snippet = block[max(0, m.start() - 20):m.start() + 40].replace("\n", " ")
                        violations.append(f"{rel}: …{snippet}…")
                        break
        assert not violations, (
            "Jinja control-flow tags found inside <script> blocks "
            "(build data server-side + inject via {{ var | tojson }}):\n  "
            + "\n  ".join(violations)
        )


class TestAccessibilityBaseline:
    """Guards the WCAG baseline of the global layout (added in the P2 a11y pass).
    These are cheap structural guarantees screen readers rely on."""

    def test_html_has_lang(self):
        content = _read_template("base.html")
        assert 'lang="en"' in content or "lang=" in content, "html lang attribute missing"

    def test_skip_nav_link_present(self):
        content = _read_template("base.html")
        assert "#main-content" in content and "skip-nav-link" in content, (
            "skip-to-main-content link missing"
        )

    def test_main_landmark_present(self):
        content = _read_template("base.html")
        assert 'id="main-content"' in content and 'role="main"' in content, (
            "main landmark (role=main on #main-content) missing"
        )

    def test_nav_landmark_labelled(self):
        content = _read_template("base.html")
        assert 'role="navigation"' in content and "aria-label" in content, (
            "navigation landmark or its aria-label missing"
        )


class TestMatrixViewHtml:
    """matrix/view.html non-regression checks."""

    def test_file_exists(self):
        path = os.path.join(TEMPLATE_DIR, "matrix/view.html")
        assert os.path.exists(path), "matrix/view.html not found"

    def test_no_unclosed_jinja_blocks(self):
        content = _read_template("matrix/view.html")
        for_count = len(re.findall(r"\{%-?\s*for\s", content))
        endfor_count = len(re.findall(r"\{%-?\s*endfor\s*-?%\}", content))
        assert for_count == endfor_count, (
            f"Unbalanced for/endfor in matrix/view.html: "
            f"{for_count} for vs {endfor_count} endfor"
        )
        if_count = len(re.findall(r"\{%-?\s*if\s", content))
        endif_count = len(re.findall(r"\{%-?\s*endif\s*-?%\}", content))
        assert if_count == endif_count, (
            f"Unbalanced if/endif: {if_count} if vs {endif_count} endif"
        )

    def test_csrf_token_in_forms(self):
        content = _read_template("matrix/view.html")
        post_forms = len(re.findall(r'method=["\']POST["\']', content, re.I))
        csrf_tokens = len(re.findall(r'_csrf_token', content))
        assert csrf_tokens >= post_forms, (
            f"Some POST forms may lack _csrf_token: {post_forms} forms, {csrf_tokens} tokens"
        )


class TestProjectsSettingsHtml:
    """projects/settings.html non-regression checks."""

    def test_file_exists(self):
        path = os.path.join(TEMPLATE_DIR, "projects/settings.html")
        assert os.path.exists(path), "projects/settings.html not found"

    def test_ai_tab_present(self):
        content = _read_template("projects/settings.html")
        assert "stg-ai" in content, "AI tab missing from project settings"

    def test_hs_weights_present(self):
        content = _read_template("projects/settings.html")
        assert "hs_weights" in content or "hs-weights" in content, (
            "PPSD HS weights config missing from project settings"
        )

    def test_decay_lambda_present(self):
        content = _read_template("projects/settings.html")
        assert "decay-lambda" in content or "lam-" in content, (
            "Decay λ config missing from AI tab"
        )

    def test_coverage_gaps_present(self):
        content = _read_template("projects/settings.html")
        assert "coverage-gaps" in content or "ai-gap-list" in content, (
            "Coverage gaps UI missing from AI tab"
        )


class TestAllCriticalTemplates:
    """Smoke test: all critical templates have balanced Jinja2 blocks."""

    @pytest.mark.parametrize("template_name", CRITICAL_TEMPLATES)
    def test_jinja2_blocks_balanced(self, template_name):
        content = _read_template(template_name)
        for tag in ("for", "if", "block", "macro"):
            open_count = len(re.findall(rf"\{{%-?\s*{tag}\s", content))
            close_count = len(re.findall(rf"\{{%-?\s*end{tag}\s*-?%\}}", content))
            assert open_count == close_count, (
                f"{template_name}: unbalanced {tag}/end{tag} "
                f"({open_count} open vs {close_count} close)"
            )

    @pytest.mark.parametrize("template_name", CRITICAL_TEMPLATES)
    def test_file_exists(self, template_name):
        path = os.path.join(TEMPLATE_DIR, template_name)
        assert os.path.exists(path), f"{template_name} not found"
