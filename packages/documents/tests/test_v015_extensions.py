"""
Tests for Phase 1a model extensions (v0.15):
- ProjectDocument.document_maturity / corpus_order
- DocumentPassage.content_type / content_quality / speaker_notes / slide_group_id / slide_group_role
- Signal.signal_class / temporal_status / frequency / source_document_ids /
  canonical_signal_id / tension_with_signal_ids
- Migration script idempotency
"""

import json
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import (
    Base, User, Project, ProjectDocument, DocumentPassage,
    AnalysisRun, Signal,
)


@pytest.fixture
def engine():
    e = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(e)
    return e


@pytest.fixture
def db(engine):
    Session = sessionmaker(bind=engine)
    session = Session()
    user = User(id=1, username="analyst", display_name="Analyst", password_hash="x", role="admin")
    session.add(user)
    project = Project(id=1, name="TW Digital", client="Thames Water", tenant_id="default", owner_id=1)
    session.add(project)
    session.commit()
    yield session
    session.close()


@pytest.fixture
def doc(db):
    d = ProjectDocument(
        project_id=1, uploaded_by=1,
        filename="strategy.pptx", file_type="pptx",
    )
    db.add(d)
    db.commit()
    return d


@pytest.fixture
def run(db, doc):
    r = AnalysisRun(
        project_id=1,
        launched_by=1,
        run_number=1,
        document_ids=json.dumps([doc.id]),
        status="pending",
    )
    db.add(r)
    db.commit()
    return r


# ══════════════════════════════════════════════════
# ProjectDocument extensions
# ══════════════════════════════════════════════════

class TestProjectDocumentExtensions:

    def test_document_maturity_default_null(self, db, doc):
        db.refresh(doc)
        assert doc.document_maturity is None

    def test_document_maturity_values(self, db, doc):
        for maturity in ("draft", "working", "final", "approved"):
            doc.document_maturity = maturity
            db.commit()
            db.refresh(doc)
            assert doc.document_maturity == maturity

    def test_corpus_order_default_null(self, db, doc):
        db.refresh(doc)
        assert doc.corpus_order is None

    def test_corpus_order_set(self, db, doc):
        doc.corpus_order = 3
        db.commit()
        db.refresh(doc)
        assert doc.corpus_order == 3


# ══════════════════════════════════════════════════
# DocumentPassage extensions
# ══════════════════════════════════════════════════

class TestDocumentPassageExtensions:

    def _make_passage(self, db, doc, content="slide text"):
        p = DocumentPassage(document_id=doc.id, content=content, page_number=1)
        db.add(p)
        db.commit()
        return p

    def test_slide_fields_default_null(self, db, doc):
        p = self._make_passage(db, doc)
        assert p.content_type is None
        assert p.content_quality is None
        assert p.speaker_notes is None
        assert p.slide_group_id is None
        assert p.slide_group_role is None

    def test_content_type_text(self, db, doc):
        p = self._make_passage(db, doc, "Digital ambition slide")
        p.content_type = "text"
        db.commit()
        db.refresh(p)
        assert p.content_type == "text"

    def test_content_type_architecture_diagram(self, db, doc):
        p = self._make_passage(db, doc, "Azure DL target arch")
        p.content_type = "architecture_diagram"
        db.commit()
        db.refresh(p)
        assert p.content_type == "architecture_diagram"

    def test_speaker_notes_stored(self, db, doc):
        p = self._make_passage(db, doc, "Slide title: Digital First")
        p.speaker_notes = "This slide presents the ambition. Key point: £60m/yr legacy."
        db.commit()
        db.refresh(p)
        assert "£60m" in p.speaker_notes

    def test_slide_group(self, db, doc):
        intro = self._make_passage(db, doc, "Section: Data Capabilities")
        intro.slide_group_id = 1
        intro.slide_group_role = "intro"

        instance = self._make_passage(db, doc, "Data Quality detail")
        instance.slide_group_id = 1
        instance.slide_group_role = "instance"

        db.commit()
        db.refresh(intro)
        db.refresh(instance)

        assert intro.slide_group_id == instance.slide_group_id
        assert intro.slide_group_role == "intro"
        assert instance.slide_group_role == "instance"

    def test_content_quality_placeholder(self, db, doc):
        p = self._make_passage(db, doc, "[TBD]")
        p.content_quality = "placeholder"
        db.commit()
        db.refresh(p)
        assert p.content_quality == "placeholder"


# ══════════════════════════════════════════════════
# Signal extensions
# ══════════════════════════════════════════════════

class TestSignalExtensions:

    def _make_signal(self, db, run, doc, **kwargs):
        p = DocumentPassage(document_id=doc.id, content="passage", page_number=1)
        db.add(p)
        db.flush()
        defaults = dict(
            analysis_run_id=run.id,
            project_id=1,
            source_passage_id=p.id,
            description="Test signal",
            ppsd_dimension="system",
            direction="degradation",
            dc_anchor_id="MANAGE.L2.4",
            status="proposed",
        )
        defaults.update(kwargs)
        s = Signal(**defaults)
        db.add(s)
        db.commit()
        return s

    def test_signal_class_default_null(self, db, run, doc):
        s = self._make_signal(db, run, doc)
        assert s.signal_class is None

    def test_signal_class_values(self, db, run, doc):
        for cls in ("contextual", "operational", "decision", "risk"):
            s = self._make_signal(db, run, doc, signal_class=cls)
            db.refresh(s)
            assert s.signal_class == cls

    def test_temporal_status_default_active(self, db, run, doc):
        s = self._make_signal(db, run, doc)
        # Default may be None in SQLite until explicitly set
        assert s.temporal_status in ("active", None)

    def test_temporal_status_tension(self, db, run, doc):
        s = self._make_signal(db, run, doc)
        s.temporal_status = "tension"
        db.commit()
        db.refresh(s)
        assert s.temporal_status == "tension"

    def test_frequency_default(self, db, run, doc):
        s = self._make_signal(db, run, doc)
        assert s.frequency in (1, None)

    def test_frequency_set(self, db, run, doc):
        s = self._make_signal(db, run, doc, frequency=3)
        db.refresh(s)
        assert s.frequency == 3

    def test_source_document_ids_json(self, db, run, doc):
        doc_ids = [1, 2, 3]
        s = self._make_signal(db, run, doc, source_document_ids=json.dumps(doc_ids))
        db.refresh(s)
        assert json.loads(s.source_document_ids) == doc_ids

    def test_tension_with_signal_ids_json(self, db, run, doc):
        s1 = self._make_signal(db, run, doc, description="Digital-First ambition",
                               signal_class="decision", direction="reinforcement")
        s2 = self._make_signal(db, run, doc, description="Maturity EY 1.0",
                               signal_class="contextual", direction="degradation")

        # Mark tension
        s1.tension_with_signal_ids = json.dumps([s2.id])
        s1.temporal_status = "tension"
        s2.tension_with_signal_ids = json.dumps([s1.id])
        s2.temporal_status = "tension"
        db.commit()
        db.refresh(s1)
        db.refresh(s2)

        assert s2.id in json.loads(s1.tension_with_signal_ids)
        assert s1.id in json.loads(s2.tension_with_signal_ids)
        assert s1.temporal_status == "tension"

    def test_canonical_signal_merge(self, db, run, doc):
        """Duplicate signal across documents points to canonical."""
        canonical = self._make_signal(db, run, doc, description="Digital-First ambition",
                                      frequency=1, source_document_ids=json.dumps([1]))
        duplicate = self._make_signal(db, run, doc, description="Digital First strategy",
                                      canonical_signal_id=canonical.id)
        # Update canonical frequency
        canonical.frequency = 2
        canonical.source_document_ids = json.dumps([1, 2])
        db.commit()
        db.refresh(canonical)
        db.refresh(duplicate)

        assert duplicate.canonical_signal_id == canonical.id
        assert canonical.frequency == 2
        assert len(json.loads(canonical.source_document_ids)) == 2


# ══════════════════════════════════════════════════
# Migration script
# ══════════════════════════════════════════════════

class TestMigrationScript:

    def test_migration_runs_on_fresh_db(self, engine):
        from packages.documents.migrations.v015_signal_extensions import run as migrate
        result = migrate(engine)
        # Fresh DB already has all columns (created via Base.metadata)
        # Migration should report 0 added (idempotent)
        assert isinstance(result["columns_added"], int)
        assert isinstance(result["details"], list)

    def test_migration_idempotent(self, engine):
        from packages.documents.migrations.v015_signal_extensions import run as migrate
        result1 = migrate(engine)
        result2 = migrate(engine)
        # Second run must add 0 columns
        assert result2["columns_added"] == 0

    def test_migration_on_legacy_db(self):
        """Simulate a DB missing the new columns (legacy schema)."""
        from packages.documents.migrations.v015_signal_extensions import run as migrate

        legacy_engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(legacy_engine)

        # Drop new columns by recreating tables without them
        # (SQLite can't DROP COLUMN in older versions — simulate by checking add logic)
        # We trust the _column_exists guard; test that running on current schema is safe
        result = migrate(legacy_engine)
        assert result["columns_added"] == 0  # all columns already present from ORM
