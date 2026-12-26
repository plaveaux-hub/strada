"""
Entities inside translated strings ("&times;", "&nbsp;", "&amp;") must reach the browser as HTML,
not be escaped a second time and printed literally. The per-request gettext injected into the
template context behaves like Jinja's "newstyle" gettext.
"""
import re

import pytest
from jinja2 import Environment

from core.i18n import SUPPORTED_LANGUAGES, get_translation_globals
from core.models import Project, User

DOUBLE_ESCAPED = re.compile(r"&amp;(?:times|nbsp|amp|lt|gt|middot|mdash|ndash|hellip|rarr|larr);")


def _render(source, lang="en", **ctx):
    env = Environment(autoescape=True)
    return env.from_string(source).render(**get_translation_globals(lang), **ctx)


class TestGettextGlobals:
    @pytest.mark.parametrize("lang", sorted(SUPPORTED_LANGUAGES))
    def test_entities_are_not_double_escaped(self, lang):
        out = _render('{{ _("&times;") }}|{{ _("⏱ ETA&nbsp;") }}|{{ _("Export &amp; Archive") }}', lang)
        assert not DOUBLE_ESCAPED.search(out)
        assert out.startswith("&times;|")

    def test_variables_are_substituted_and_escaped(self):
        out = _render('{{ _("Hello %(name)s", name=name) }}', name="<script>x</script>")
        assert out == "Hello &lt;script&gt;x&lt;/script&gt;"

    def test_a_literal_percent_needs_no_doubling(self):
        assert _render('{{ _("Coverage 80 % reached") }}') == "Coverage 80 % reached"

    def test_ngettext_substitutes_the_count(self):
        out = _render('{{ ngettext("%(num)s item", "%(num)s items", 3) }}')
        assert out == "3 items"

    def test_untranslated_text_is_returned_as_is(self):
        assert _render('{{ _("Never translated string") }}') == "Never translated string"


class TestRenderedPages:
    def test_settings_page_has_no_double_escaped_entities(self, auth_client):
        html = auth_client.get("/admin/settings").text
        assert not DOUBLE_ESCAPED.search(html)
        assert "Project Backup &amp; Restore" in html

    def test_matrix_page_has_no_double_escaped_entities(self, auth_client, db_session):
        admin = db_session.query(User).filter(User.username == "admin").first()
        project = Project(name="Entities", client="A", description="", owner_id=admin.id)
        db_session.add(project); db_session.commit()
        for kind in ("bt_cc", "cc_bp", "bp_dc"):
            html = auth_client.get(f"/projects/{project.id}/matrix/{kind}").text
            assert not DOUBLE_ESCAPED.search(html), kind
