"""
Tests for packages.import_wizard services.
"""

import os
import tempfile
import pytest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, User, Project, ProjectNode
from packages.import_wizard.services import import_service
from packages.import_wizard.models import LEVEL_LABELS, HIERARCHY_STRATEGIES


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    user = User(id=1, username="tester", display_name="Tester", password_hash="x", role="admin")
    session.add(user)
    project = Project(id=1, name="Test Project", client="ACME", tenant_id="default", owner_id=1)
    session.add(project)
    session.commit()

    yield session
    session.close()


@pytest.fixture
def sample_excel():
    """Create a minimal Excel file for testing."""
    import pandas as pd
    df = pd.DataFrame({
        "Name": ["BT Alpha", "BT Beta", "BT Gamma"],
        "Description": ["First target", "Second target", "Third target"],
        "Level": ["1", "1", "2"],
    })
    path = os.path.join(tempfile.gettempdir(), "test_import.xlsx")
    df.to_excel(path, index=False, sheet_name="Targets")
    yield path
    try:
        os.remove(path)
    except OSError:
        pass


@pytest.fixture
def multi_col_excel():
    """Create a multi-column hierarchy Excel file."""
    import pandas as pd
    df = pd.DataFrame({
        "L1": ["Strategic", "Strategic", "", "Operational"],
        "L2": ["", "Growth", "Efficiency", ""],
        "L3": ["", "", "Cost reduction", ""],
    })
    path = os.path.join(tempfile.gettempdir(), "test_multi.xlsx")
    df.to_excel(path, index=False, sheet_name="Hierarchy")
    yield path
    try:
        os.remove(path)
    except OSError:
        pass


# ══════════════════════════════════════════════════
# Constants
# ══════════════════════════════════════════════════

class TestConstants:
    def test_level_labels(self):
        assert "business_target" in LEVEL_LABELS
        assert "realization" in LEVEL_LABELS
        assert len(LEVEL_LABELS) == 4

    def test_hierarchy_strategies(self):
        assert "flat" in HIERARCHY_STRATEGIES
        assert "multi_column" in HIERARCHY_STRATEGIES
        assert len(HIERARCHY_STRATEGIES) == 5


# ══════════════════════════════════════════════════
# File Inspection
# ══════════════════════════════════════════════════

class TestInspectFile:
    def test_basic(self, sample_excel):
        result = import_service.inspect_file(sample_excel)
        assert "sheets" in result
        assert "Targets" in result["sheets"]
        sheet = result["sheets"]["Targets"]
        assert "Name" in sheet["columns"]
        assert "Description" in sheet["columns"]
        assert sheet["total_rows"] == 3

    def test_columns(self, sample_excel):
        result = import_service.inspect_file(sample_excel)
        cols = result["sheets"]["Targets"]["columns"]
        assert cols == ["Name", "Description", "Level"]


# ══════════════════════════════════════════════════
# Preview
# ══════════════════════════════════════════════════

class TestPreview:
    def test_flat(self, db, sample_excel):
        result = import_service.preview_import(
            db, project_id=1, level="business_target",
            filepath=sample_excel, sheet_name="Targets",
            mapping={"name_column": "Name", "description_column": "Description", "hierarchy_strategy": "flat"},
        )
        assert result["total_rows"] == 3
        assert len(result["preview_nodes"]) == 3
        assert result["preview_nodes"][0]["name"] == "BT Alpha"
        assert result["existing_count"] == 0

    def test_indent(self, db, sample_excel):
        result = import_service.preview_import(
            db, project_id=1, level="business_target",
            filepath=sample_excel, sheet_name="Targets",
            mapping={
                "name_column": "Name",
                "hierarchy_strategy": "indent_column",
                "level_column": "Level",
            },
        )
        nodes = result["preview_nodes"]
        assert nodes[0]["depth"] == 0  # Level 1 → depth 0
        assert nodes[2]["depth"] == 1  # Level 2 → depth 1


# ══════════════════════════════════════════════════
# Execute
# ══════════════════════════════════════════════════

class TestExecute:
    def test_flat_import(self, db, sample_excel):
        result = import_service.execute(
            db, project_id=1, user_id=1, level="business_target",
            filepath=sample_excel, filename="test.xlsx",
            sheet_name="Targets",
            mapping={"name_column": "Name", "description_column": "Description", "hierarchy_strategy": "flat"},
        )
        db.commit()
        assert result["imported"] == 3
        assert result["skipped"] == 0
        assert result["batch_id"] is not None

        # Verify nodes created
        nodes = db.query(ProjectNode).filter(
            ProjectNode.project_id == 1,
            ProjectNode.level == "business_target",
        ).all()
        assert len(nodes) == 3

    def test_duplicate_skip(self, db, sample_excel):
        # First import
        import_service.execute(
            db, project_id=1, user_id=1, level="business_target",
            filepath=sample_excel, filename="test.xlsx", sheet_name="Targets",
            mapping={"name_column": "Name", "hierarchy_strategy": "flat"},
        )
        db.commit()

        # Second import — same data, should skip
        result = import_service.execute(
            db, project_id=1, user_id=1, level="business_target",
            filepath=sample_excel, filename="test2.xlsx", sheet_name="Targets",
            mapping={"name_column": "Name", "hierarchy_strategy": "flat"},
            duplicate_strategy="skip",
        )
        db.commit()
        assert result["skipped"] == 3
        assert result["imported"] == 0

    def test_multi_column(self, db, multi_col_excel):
        result = import_service.execute(
            db, project_id=1, user_id=1, level="business_target",
            filepath=multi_col_excel, filename="multi.xlsx",
            sheet_name="Hierarchy",
            mapping={
                "hierarchy_strategy": "multi_column",
                "level_columns": ["L1", "L2", "L3"],
            },
        )
        db.commit()
        assert result["imported"] >= 3  # Strategic, Growth, Efficiency, Cost reduction, Operational


# ══════════════════════════════════════════════════
# Rollback
# ══════════════════════════════════════════════════

class TestRollback:
    def test_rollback(self, db, sample_excel):
        result = import_service.execute(
            db, project_id=1, user_id=1, level="business_target",
            filepath=sample_excel, filename="test.xlsx", sheet_name="Targets",
            mapping={"name_column": "Name", "hierarchy_strategy": "flat"},
        )
        db.commit()
        batch_id = result["batch_id"]

        # Verify nodes exist
        nodes_before = db.query(ProjectNode).filter(ProjectNode.project_id == 1).count()
        assert nodes_before == 3

        # Rollback
        rb = import_service.rollback(db, batch_id=batch_id, project_id=1)
        db.commit()
        assert rb["deleted"] == 3

        nodes_after = db.query(ProjectNode).filter(ProjectNode.project_id == 1).count()
        assert nodes_after == 0

    def test_rollback_not_found(self, db):
        result = import_service.rollback(db, batch_id=999, project_id=1)
        assert result.get("error")


# ══════════════════════════════════════════════════
# Batches
# ══════════════════════════════════════════════════

class TestBatches:
    def test_list_empty(self, db):
        batches = import_service.list_batches(db, project_id=1)
        assert batches == []

    def test_list_after_import(self, db, sample_excel):
        import_service.execute(
            db, project_id=1, user_id=1, level="business_target",
            filepath=sample_excel, filename="test.xlsx", sheet_name="Targets",
            mapping={"name_column": "Name", "hierarchy_strategy": "flat"},
        )
        db.commit()
        batches = import_service.list_batches(db, project_id=1, level="business_target")
        assert len(batches) == 1
        assert batches[0].imported_count == 3

    def test_get_batch(self, db, sample_excel):
        result = import_service.execute(
            db, project_id=1, user_id=1, level="business_target",
            filepath=sample_excel, filename="test.xlsx", sheet_name="Targets",
            mapping={"name_column": "Name", "hierarchy_strategy": "flat"},
        )
        db.commit()
        batch = import_service.get_batch(db, batch_id=result["batch_id"], project_id=1)
        assert batch is not None
        assert batch.filename == "test.xlsx"
