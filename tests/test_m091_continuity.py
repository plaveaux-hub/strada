"""m091 creates the continuity tables and the CDO flag, and is idempotent."""
from sqlalchemy import create_engine, inspect, text

from migrations import m091_continuity as m091


def test_m091_creates_objects_once():
    e = create_engine("sqlite://")
    with e.connect() as c:
        c.execute(text("CREATE TABLE project_members (project_id INTEGER, user_id INTEGER, role VARCHAR(20))"))
        c.commit()
    first = m091.run(e)
    assert "project_members.is_cdo" in first["created"]
    insp = inspect(e)
    for t in ("operating_model_epochs", "legacy_items", "frameworks", "framework_coverages", "excom_decisions"):
        assert t in insp.get_table_names()
    assert m091.run(e)["created"] == []
