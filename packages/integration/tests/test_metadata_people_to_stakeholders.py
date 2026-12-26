"""People named in a document's metadata join the stakeholder list (25 Nov 2026)."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, OrgUnit, Project, ProjectDocument, Stakeholder, User
from packages.documents.services.metadata_hints_service import looks_like_person, register_people


@pytest.mark.parametrize("name,ok", [
    ("Javier Ortega", True), ("María del Carmen López", True), ("Jean-Luc De Smet", True),
    ("Pieter van den Berg", True), ("Data Office", False), ("Finance Department", False),
    ("Petronor S.A.", False), ("Admin", False), ("john.doe@corp.com", False), ("Q3 Report 2024", False),
])
def test_looks_like_person(name, ok):
    assert looks_like_person(name) is ok


def test_register_people_adds_only_new_persons():
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    u = User(username="u", display_name="U", password_hash="x"); db.add(u); db.flush()
    p = Project(name="P"); db.add(p); db.flush()
    db.add(OrgUnit(project_id=p.id, name="Data Office")) if hasattr(OrgUnit, "name") else None
    db.add(Stakeholder(project_id=p.id, full_name="Ana Ruiz", data_role="Other", status="inactive"))
    doc = ProjectDocument(project_id=p.id, filename="plan.docx", title="Plan", uploaded_by=u.id)
    db.add(doc); db.flush()

    made = register_people(db, doc, ["Javier Ortega", "javier  ortega", "Ana Ruiz", "Data Office", "Admin", None])
    assert [s.full_name for s in made] == ["Javier Ortega"]
    assert made[0].source == "document" and "plan" in made[0].notes.lower()
    assert db.query(Stakeholder).count() == 2
