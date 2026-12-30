"""One refused element never takes the others with it, and what is shared between projects stays shared.

Fixed on 29 Dec 2026: an import row in error rolled back every row
already created in the same import, which was still counted; removing a glossary domain from one project
deleted relations of the glossary, which belongs to every project.
"""
import pandas as pd
import pytest
from sqlalchemy import event

from core.models import GlossaryTerm, ImportBatch, Project, ProjectNode, User
from packages.glossary.models import GlossaryRelation


@pytest.fixture
def pid(client, db_session):
    p = Project(name="Partial failures", owner_id=db_session.query(User).first().id)
    db_session.add(p)
    db_session.commit()
    return p.id


@pytest.fixture
def refuse():
    """refuse(Model, attribute, value): the database refuses the rows that hold this value."""
    added = []

    def _refuse(model, attribute, value):
        def check(mapper, connection, target):
            if getattr(target, attribute) == value:
                raise ValueError("refused by the database")
        event.listen(model, "before_insert", check)
        added.append((model, check))

    yield _refuse
    for model, check in added:
        event.remove(model, "before_insert", check)


def _import(db, pid, tmp_path, rows, mapping):
    from core.importer import execute_import
    path = tmp_path / "import.xlsx"
    pd.DataFrame(rows).to_excel(path, sheet_name="S", index=False)
    result = execute_import(db, project_id=pid, user_id=db.query(User).first().id, level="business_process",
                            filepath=str(path), filename="import.xlsx", sheet_name="S", mapping=mapping)
    db.commit()
    db.expire_all()
    nodes = db.query(ProjectNode).filter(ProjectNode.project_id == pid).all()
    return result, {n.name: n for n in nodes}


def test_a_refused_row_leaves_the_other_rows_imported(db_session, pid, refuse, tmp_path):
    refuse(ProjectNode, "name", "Bad")
    result, nodes = _import(db_session, pid, tmp_path, {"Name": ["One", "Bad", "Two"]},
                            {"hierarchy_strategy": "flat", "name_column": "Name"})
    assert sorted(nodes) == ["One", "Two"]
    assert result["imported"] == 2 and len(result["errors"]) == 1 and "Row 3" in result["errors"][0]
    batch = db_session.get(ImportBatch, result["batch_id"])
    assert batch.imported_count == 2 and {n.import_batch_id for n in nodes.values()} == {batch.id}


def test_the_children_of_a_refused_element_are_reported_not_attached_elsewhere(db_session, pid, refuse, tmp_path):
    refuse(ProjectNode, "name", "Bad")
    result, nodes = _import(db_session, pid, tmp_path,
                            {"L1": ["One", "Bad", "", "Two"], "L2": ["a", "b", "c", "d"]},
                            {"hierarchy_strategy": "multi_column", "level_columns": ["L1", "L2"]})
    assert sorted(nodes) == ["One", "Two", "a", "d"]
    assert nodes["a"].parent_id == nodes["One"].id and nodes["d"].parent_id == nodes["Two"].id
    assert result["imported"] == 4 and len(result["errors"]) == 3


def test_removing_a_domain_from_a_project_keeps_the_relations_of_the_glossary(db_session, pid):
    from packages.glossary.services import domain_service, relation_service
    db, uid = db_session, db_session.query(User).first().id
    other = Project(name="Other project", owner_id=uid)
    terms = [GlossaryTerm(term=f"Shared {i}", domain="SHARED", created_by=uid) for i in (1, 2)]
    db.add_all([other, *terms])
    db.flush()
    for p in (pid, other.id):
        domain_service.activate_domain(db, p, "SHARED")
        domain_service.activate_domain(db, p, "DOM")
    for source in ("auto_definition", "auto_ontology"):
        db.add(GlossaryRelation(source_term_id=terms[0].id, target_term_id=terms[1].id, source=source,
                                relation_type="uses" if source == "auto_definition" else "broader"))
    db.commit()

    def shown(project_id):
        return len(relation_service.get_project_graph_data(db, tenant_id="default", project_id=project_id)["links"])

    assert shown(other.id) > 0 and shown(pid) == shown(other.id)
    before = shown(other.id)
    assert domain_service.deactivate_domain(db, pid, "SHARED")
    db.commit()
    assert shown(pid) == 0                 # gone from this project…
    assert shown(other.id) == before       # …and still in the other
    assert domain_service.activate_domain(db, pid, "SHARED")
    db.commit()
    assert shown(pid) == before            # and back when the domain is
