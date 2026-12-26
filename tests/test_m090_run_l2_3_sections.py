"""m090 fills RUN.L2.3 section items on a database seeded before the fiches existed."""
from sqlalchemy import create_engine, text

from migrations import m090_run_l2_3_sections as m090


def _engine():
    e = create_engine("sqlite://")
    with e.connect() as c:
        c.execute(text("CREATE TABLE dom_nodes (id VARCHAR(20) PRIMARY KEY)"))
        c.execute(text("CREATE TABLE dom_sections (id INTEGER PRIMARY KEY AUTOINCREMENT, dom_node_id VARCHAR(20), "
                       "section_number INTEGER, section_label VARCHAR(200), section_category VARCHAR(50), "
                       "primary_dimension VARCHAR(50))"))
        c.execute(text("CREATE TABLE dom_section_items (id INTEGER PRIMARY KEY AUTOINCREMENT, section_id INTEGER, "
                       "item_order INTEGER, item_text TEXT, tool_category VARCHAR(100), tool_example VARCHAR(200), "
                       "kpi_target VARCHAR(100))"))
        c.execute(text("INSERT INTO dom_nodes VALUES ('RUN.L2.3')"))
        c.commit()
    return e


def test_migration_fills_sections_and_is_idempotent():
    e = _engine()
    first = m090.run(e)
    assert first["inserted"] > 50
    second = m090.run(e)
    assert second["inserted"] == 0
    with e.connect() as c:
        n = c.execute(text("SELECT COUNT(*) FROM dom_sections WHERE dom_node_id='RUN.L2.3'")).scalar()
        kpi = c.execute(text("SELECT kpi_target FROM dom_section_items WHERE kpi_target IS NOT NULL LIMIT 1")).scalar()
    assert n == 15
    assert kpi
