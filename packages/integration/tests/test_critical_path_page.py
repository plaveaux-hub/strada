"""Critical path page on the UAT-volume demo scenario."""
import time

import pytest

from packages.matrices.services.roadmap_demo_seed import seed


@pytest.fixture(scope="module")
def demo(client, db_session):
    from packages.readiness.services import relations_service as rs
    rs.sync_taxonomy_from_owl(db_session)
    return seed(db_session, name="Roadmap demo (test)")


def test_scenario_computes_quickly(auth_client, demo):
    t = time.perf_counter()
    r = auth_client.get(f"/projects/{demo}/critical-path/data")
    elapsed = time.perf_counter() - t
    assert r.status_code == 200
    d = r.json()
    assert len(d["res"]) == 31 and len(d["unplanned"]) == 2
    plan, hon = d["plan"], d["honoured"]
    conflicts = [x for x in plan["deps"] if x["status"] == "dep" and x["rel"] == "required" and x["slack"] < 0]
    assert conflicts and not [x for x in hon["deps"] if x["status"] == "dep" and x["rel"] == "required" and x["slack"] < 0 and not x.get("co")]
    assert hon["end"] >= d["plan_end"] and len(hon["chain"]) >= 2
    assert all(hon["float"][str(i)] == 0 for i in hon["chain"])
    assert elapsed < 5, elapsed


def test_what_if_delay(auth_client, demo):
    base = auth_client.get(f"/projects/{demo}/critical-path/data").json()
    first = base["honoured"]["chain"][0]
    later = auth_client.get(f"/projects/{demo}/critical-path/data?delay={first}:3").json()
    assert later["honoured"]["end"] == base["honoured"]["end"] + 3


def test_page_and_navigation(auth_client, demo):
    r = auth_client.get(f"/projects/{demo}/critical-path")
    assert r.status_code == 200 and f"/projects/{demo}/critical-path/data" not in r.text  # built in JS from PID
    script = r.text.split("const PID = ", 1)[1].split("</script>", 1)[0]
    assert "{%" not in script
    assert f'href="/projects/{demo}/critical-path"' in auth_client.get(f"/projects/{demo}/nodes/roadmap").text


def test_bad_delay_is_ignored(auth_client, demo):
    assert auth_client.get(f"/projects/{demo}/critical-path/data?delay=abc;DROP").status_code == 200
