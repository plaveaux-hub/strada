"""
Tests for packages/org_units/services/ou_import_service.py

Run:
    python -m pytest packages/org_units/tests/test_ou_import_service.py -v
"""
import io
import pytest


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _make_xlsx(rows: list[list], sheet_name="Sheet1") -> bytes:
    """Helper: build an in-memory xlsx from a list of lists."""
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_csv(rows: list[list], sep=",") -> bytes:
    lines = [sep.join(str(c) for c in row) for row in rows]
    return "\n".join(lines).encode()


def _mock_db(existing_names: list[str] | None = None):
    """Return a minimal SQLAlchemy session mock with controllable OrgUnit fixtures."""
    from unittest.mock import MagicMock
    db = MagicMock()
    existing = []
    for name in (existing_names or []):
        ou = MagicMock()
        ou.name = name
        ou.id = hash(name) & 0xFFFF
        ou.status = "active"
        ou.description = None
        ou.parent_id = None
        ou.notes = None
        ou.responsible_name = None
        existing.append(ou)
    # db.query(...).filter(...).all() → existing list
    db.query.return_value.filter.return_value.all.return_value = existing
    # Track objects added via db.add() and assign sequential IDs on flush()
    _id_counter = [100]
    _pending: list = []

    def _add(obj):
        _pending.append(obj)

    def _flush():
        for obj in _pending:
            if hasattr(obj, "id") and obj.id is None:
                _id_counter[0] += 1
                obj.id = _id_counter[0]
        _pending.clear()

    db.add.side_effect = _add
    db.add_all.side_effect = lambda objs: [_add(o) for o in objs]
    db.flush.side_effect = _flush
    return db


# ── _normalise_col ────────────────────────────────────────────────────────────

def test_normalise_col_alias_resolution():
    from packages.org_units.services.ou_import_service import _normalise_col
    assert _normalise_col("  Département  ") == "name"
    assert _normalise_col("Responsable fictif") == "person_name"
    assert _normalise_col("Direction") == "direction"
    assert _normalise_col("Missions principales") == "description"
    assert _normalise_col("NOTES") == "notes"


def test_normalise_col_passthrough():
    from packages.org_units.services.ou_import_service import _normalise_col
    # Unknown column → returned as-is (lowercased)
    assert _normalise_col("Custom Column XYZ") == "custom column xyz"


# ── _infer_type ───────────────────────────────────────────────────────────────

def test_infer_type_direction():
    from packages.org_units.services.ou_import_service import _infer_type
    assert _infer_type("Direction des opérations") == "division"
    assert _infer_type("CDO Office") == "cdo_office"
    assert _infer_type("Data Office") == "data_office"
    assert _infer_type("Finance team") == "team"
    assert _infer_type("Bureau random") == "department"


# ── _detect_layout ────────────────────────────────────────────────────────────

def test_detect_layout_A():
    from packages.org_units.services.ou_import_service import _detect_layout
    assert _detect_layout(["Direction", "Département", "Responsable", "Missions"]) == "A"


def test_detect_layout_C():
    from packages.org_units.services.ou_import_service import _detect_layout
    assert _detect_layout(["full_name", "job_title", "department"]) == "C"


def test_detect_layout_B_default():
    from packages.org_units.services.ou_import_service import _detect_layout
    assert _detect_layout(["name", "type", "parent", "description"]) == "B"


# ── import_org_units — Layout A ───────────────────────────────────────────────

def test_layout_a_creates_direction_and_children():
    from packages.org_units.services.ou_import_service import import_org_units
    xlsx = _make_xlsx([
        ["Direction", "Département", "Responsable fictif", "Missions principales"],
        ["Dir générale", "Dir générale", "Marc D.", "Définit la stratégie."],
        ["Dir générale", "Finance", "Alice B.", "Gère les budgets."],
        ["Dir générale", "RH", "Bob C.", "Gère les ressources."],
    ])
    db = _mock_db()
    result = import_org_units(db, project_id=1, file_bytes=xlsx,
                               filename="test.xlsx", user_id=42)
    assert result["layout"] == "A"
    # 1 direction + 2 children = 3 created
    assert result["created"] == 3
    assert result["updated"] == 0
    assert result["skipped"] == 0
    assert len(result["errors"]) == 0
    # Units list should have 3 entries
    assert len(result["units"]) == 3


def test_layout_a_children_have_parent():
    from packages.org_units.services.ou_import_service import import_org_units
    xlsx = _make_xlsx([
        ["Direction", "Département", "Responsable fictif", "Missions"],
        ["Dir ops", "Dir ops", "Claire V.", "Dirige la production."],
        ["Dir ops", "Exploitation", "Olivier P.", "Pilote la prod."],
    ])
    db = _mock_db()
    result = import_org_units(db, project_id=1, file_bytes=xlsx,
                               filename="test.xlsx", user_id=42)
    child = next(u for u in result["units"] if u["name"] == "Exploitation")
    assert child["parent_name"] == "Dir ops"


def test_layout_a_root_has_no_parent():
    from packages.org_units.services.ou_import_service import import_org_units
    xlsx = _make_xlsx([
        ["Direction", "Département", "Responsable fictif", "Missions"],
        ["Dir ops", "Dir ops", "Claire V.", "Dirige."],
        ["Dir ops", "Exploitation", "Olivier P.", "Pilote."],
    ])
    db = _mock_db()
    result = import_org_units(db, project_id=1, file_bytes=xlsx,
                               filename="test.xlsx", user_id=42)
    root = next(u for u in result["units"] if u["name"] == "Dir ops")
    assert root["parent_name"] is None


# ── import_org_units — Layout B ───────────────────────────────────────────────

def test_layout_b_flat_with_parents():
    from packages.org_units.services.ou_import_service import import_org_units
    xlsx = _make_xlsx([
        ["Name", "Type", "Parent", "Description"],
        ["Corporate", "enterprise", "", "Group HQ"],
        ["Finance", "division", "Corporate", "Finance div"],
        ["Tax", "department", "Finance", "Tax dept"],
    ])
    db = _mock_db()
    result = import_org_units(db, project_id=1, file_bytes=xlsx,
                               filename="test.xlsx", user_id=42)
    assert result["layout"] == "B"
    assert result["created"] == 3
    tax = next(u for u in result["units"] if u["name"] == "Tax")
    assert tax["parent_name"] == "Finance"


def test_layout_b_missing_parent_creates_root_with_warning():
    from packages.org_units.services.ou_import_service import import_org_units
    xlsx = _make_xlsx([
        ["Name", "Type", "Parent"],
        ["Orphan Dept", "department", "NonExistent"],
    ])
    db = _mock_db()
    result = import_org_units(db, project_id=1, file_bytes=xlsx,
                               filename="test.xlsx", user_id=42)
    assert result["created"] == 1
    assert len(result["errors"]) == 1
    assert "not found" in result["errors"][0]["message"]


# ── import_org_units — Layout C ───────────────────────────────────────────────

def test_layout_c_creates_departments_then_persons():
    from packages.org_units.services.ou_import_service import import_org_units
    xlsx = _make_xlsx([
        ["full_name", "job_title", "department"],
        ["Alice Moy", "CDO", "Data Office"],
        ["Bob Smith", "Data Engineer", "Data Office"],
    ])
    db = _mock_db()
    result = import_org_units(db, project_id=1, file_bytes=xlsx,
                               filename="test.xlsx", user_id=42)
    assert result["layout"] == "C"
    # 1 department + 2 persons = 3
    assert result["created"] == 3
    dept = next(u for u in result["units"] if u["name"] == "Data Office")
    alice = next(u for u in result["units"] if u["name"] == "Alice Moy")
    assert dept["parent_name"] is None
    assert alice["parent_name"] == "Data Office"


# ── Idempotence — existing units ──────────────────────────────────────────────

def test_existing_unit_is_not_duplicated():
    from packages.org_units.services.ou_import_service import import_org_units
    xlsx = _make_xlsx([
        ["Direction", "Département", "Responsable fictif", "Missions"],
        ["Finance", "Finance", "Jean D.", "Stratégie."],
    ])
    db = _mock_db(existing_names=["Finance"])
    # The existing unit already carries the same description and responsible —
    # the row brings no change, so the upsert must report 'skipped'.
    existing = db.query.return_value.filter.return_value.all.return_value[0]
    existing.description = "Stratégie."
    existing.responsible_name = "Jean D."
    result = import_org_units(db, project_id=1, file_bytes=xlsx,
                               filename="test.xlsx", user_id=42)
    # Direction "Finance" already exists → skipped (no desc/parent change)
    assert result["created"] == 0
    assert result["skipped"] == 1


# ── CSV input ─────────────────────────────────────────────────────────────────

def test_csv_layout_b():
    from packages.org_units.services.ou_import_service import import_org_units
    csv_bytes = _make_csv([
        ["Name", "Type", "Parent"],
        ["Group", "enterprise", ""],
        ["Finance", "division", "Group"],
    ])
    db = _mock_db()
    result = import_org_units(db, project_id=1, file_bytes=csv_bytes,
                               filename="orgs.csv", user_id=42)
    assert result["layout"] == "B"
    assert result["created"] == 2


# ── Dry-run / preview ─────────────────────────────────────────────────────────

def test_dry_run_does_not_commit():
    from packages.org_units.services.ou_import_service import import_org_units
    xlsx = _make_xlsx([
        ["Direction", "Département", "Responsable", "Missions"],
        ["Dir A", "Dir A", "Alice", "Mission A."],
        ["Dir A", "Dept B", "Bob", "Mission B."],
    ])
    db = _mock_db()
    result = import_org_units(db, project_id=1, file_bytes=xlsx,
                               filename="test.xlsx", user_id=42, dry_run=True)
    # Dry run: commit must NOT have been called
    db.commit.assert_not_called()
    # But stats should still reflect what would be created
    assert result["created"] >= 2


def test_preview_wraps_dry_run():
    from packages.org_units.services.ou_import_service import preview_import
    xlsx = _make_xlsx([
        ["Name", "Type"],
        ["Corp", "enterprise"],
    ])
    db = _mock_db()
    result = preview_import(db, project_id=1, file_bytes=xlsx, filename="t.xlsx")
    db.commit.assert_not_called()
    assert "created" in result


# ── Error handling ────────────────────────────────────────────────────────────

def test_empty_file_returns_error():
    from packages.org_units.services.ou_import_service import import_org_units
    xlsx = _make_xlsx([])  # empty workbook
    db = _mock_db()
    result = import_org_units(db, project_id=1, file_bytes=xlsx,
                               filename="empty.xlsx", user_id=42)
    assert len(result["errors"]) >= 1


def test_unsupported_content_graceful():
    """Garbage bytes should not raise — return error in result dict."""
    from packages.org_units.services.ou_import_service import import_org_units
    db = _mock_db()
    result = import_org_units(db, project_id=1, file_bytes=b"NOT_AN_EXCEL",
                               filename="bad.xlsx", user_id=42)
    assert len(result["errors"]) >= 1
    assert result["created"] == 0


# ── Full-file smoke test (against the provided sample) ────────────────────────

def test_smoke_provided_sample():
    """
    Smoke test against the real Organisation_Design_-_Basline_2020_V2.xlsx file.
    Skipped if the file is not present (CI environment).
    """
    import os
    sample = "/mnt/user-data/uploads/Organisation_Design_-_Basline_2020_V2.xlsx"
    if not os.path.exists(sample):
        pytest.skip("Sample file not present")
    with open(sample, "rb") as fh:
        file_bytes = fh.read()
    db = _mock_db()
    from packages.org_units.services.ou_import_service import import_org_units
    result = import_org_units(db, project_id=1, file_bytes=file_bytes,
                               filename="Organisation_Design_-_Basline_2020_V2.xlsx",
                               user_id=1)
    # 17 directions + 133-17=116 departments = 133 rows minus 1 header = 133 units
    # (some directions have 1 self-row + N children)
    assert result["layout"] == "A"
    assert result["created"] > 50
    assert result["errors"] == []
    # All units must have an action
    for u in result["units"]:
        assert u["action"] in ("created", "updated", "skipped")
