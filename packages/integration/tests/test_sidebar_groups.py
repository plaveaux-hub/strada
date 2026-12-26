"""The project sidebar follows the CDO journey in nine folding groups, each screen listed once (UX-NAV-1)."""
import re

import pytest

from core.models import Project, User

GROUPS = ["organisation", "chain", "alignment", "evidence", "assess", "anticipate", "decide", "plan", "report"]


@pytest.fixture
def pid(client, db_session):
    admin = db_session.query(User).filter(User.username == "admin").first()
    p = Project(name="Sidebar", client="ACME", description="", owner_id=admin.id)
    db_session.add(p)
    db_session.commit()
    return p.id


def _sidebar(html):
    return html[html.index('id="project-sidebar"'):html.index("</aside>")]


def _groups(sb):
    return re.findall(r'<details class="sidebar-group" data-group="([a-z]+)"(.*?)</details>', sb, re.S)


def test_groups_in_order_and_no_duplicate(auth_client, pid):
    sb = _sidebar(auth_client.get(f"/projects/{pid}/readiness").text)
    groups = _groups(sb)
    assert [g for g, _ in groups] == GROUPS
    hrefs = re.findall(r'<a href="(/projects/\d+[^"]*)"', sb)
    assert len(hrefs) == len(set(hrefs)), "a screen is listed twice"
    assert all(not attrs.strip().startswith("open") for _, attrs in
               re.findall(r'<details class="sidebar-group" data-group="([a-z]+)"([^>]*)>', sb)), "groups start folded"
    assert "sidebar-details" not in sb and 'class="sidebar-section"' not in sb
    for name, body in groups:
        assert re.search(r'<a href="/projects/', body), f"group {name} is empty"
    placed = {name: re.findall(r'<a href="/projects/\d+([^"]*)"', body) for name, body in groups}
    assert "/readiness" in placed["assess"] and "/diagnosis" in placed["assess"]
    assert "/citizenship" in placed["organisation"] and "/critical-path" in placed["plan"]
    assert placed["report"] == ["/excom"]
    assert f'/projects/{pid}/settings' in sb                       # outside the groups, at the bottom


def test_one_active_entry(auth_client, pid):
    for path, group in (("/documents/signal-dashboard", "evidence"), ("/decisions/portfolio", "decide"),
                        ("/critical-path", "plan")):
        sb = _sidebar(auth_client.get(f"/projects/{pid}{path}").text)
        active = [name for name, body in _groups(sb) for a in re.findall(r"<a [^>]*>", body) if re.search(r"class=\"[^\"]*\bactive\b", a)]
        assert active == [group], (path, active)
