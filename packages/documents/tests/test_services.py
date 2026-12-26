"""
Tests for packages.documents services.
"""

import os
import tempfile
import pytest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import (
    Base, User, Project, DocumentPassage,
    ScoreProposal,
)
from packages.documents.services import document_service, analysis_service


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    # Seed user + project
    user = User(id=1, username="tester", display_name="Tester", password_hash="x", role="admin")
    session.add(user)
    project = Project(id=1, name="Test Project", client="ACME", tenant_id="default", owner_id=1)
    session.add(project)
    session.commit()

    yield session
    session.close()


@pytest.fixture
def upload_dir():
    d = tempfile.mkdtemp()
    yield d


# ══════════════════════════════════════════════════
# Document CRUD
# ══════════════════════════════════════════════════

class TestListDocuments:
    def test_empty(self, db):
        docs = document_service.list_documents(db, project_id=1)
        assert docs == []

    def test_returns_ordered(self, db, upload_dir):
        doc1, _, _ = document_service.create_document(
            db, project_id=1, uploaded_by=1, filename="a.pdf",
            content=b"content-a", upload_dir=upload_dir,
        )
        doc2, _, _ = document_service.create_document(
            db, project_id=1, uploaded_by=1, filename="b.pdf",
            content=b"content-b", upload_dir=upload_dir,
        )
        db.commit()
        docs = document_service.list_documents(db, project_id=1)
        assert len(docs) == 2


class TestCreateDocument:
    def test_basic(self, db, upload_dir):
        doc, path, is_dup = document_service.create_document(
            db, project_id=1, uploaded_by=1, filename="report.pdf",
            content=b"hello world", title="Q3 Report", upload_dir=upload_dir,
        )
        db.commit()
        assert doc.id is not None
        assert doc.title == "Q3 Report"
        assert doc.file_type == "pdf"
        assert doc.file_size == 11
        assert doc.status == "uploaded"
        assert os.path.exists(path)
        assert not is_dup

    def test_duplicate_hash_detected(self, db, upload_dir):
        document_service.create_document(
            db, project_id=1, uploaded_by=1, filename="a.pdf",
            content=b"same-content", upload_dir=upload_dir,
        )
        db.commit()
        _, _, is_dup = document_service.create_document(
            db, project_id=1, uploaded_by=1, filename="b.pdf",
            content=b"same-content", upload_dir=upload_dir,
        )
        assert is_dup is True

    def test_defaults_title_to_filename(self, db, upload_dir):
        doc, _, _ = document_service.create_document(
            db, project_id=1, uploaded_by=1, filename="data.xlsx",
            content=b"spreadsheet", upload_dir=upload_dir,
        )
        assert doc.title == "data.xlsx"


class TestUpdateDocument:
    def test_update_metadata(self, db, upload_dir):
        doc, _, _ = document_service.create_document(
            db, project_id=1, uploaded_by=1, filename="old.pdf",
            content=b"xxx", title="Old Title", upload_dir=upload_dir,
        )
        db.commit()
        changes = document_service.update_document(
            db, doc_id=doc.id, project_id=1,
            title="New Title", document_type="policy",
        )
        assert "title" in changes
        assert changes["title"]["new"] == "New Title"

    def test_not_found(self, db):
        result = document_service.update_document(
            db, doc_id=999, project_id=1, title="x",
        )
        assert result is None


class TestDeleteDocument:
    def test_delete(self, db, upload_dir):
        doc, _, _ = document_service.create_document(
            db, project_id=1, uploaded_by=1, filename="del.pdf",
            content=b"bye", title="Delete Me", upload_dir=upload_dir,
        )
        db.commit()
        title = document_service.delete_document(db, doc_id=doc.id, project_id=1)
        assert title == "Delete Me"
        assert document_service.get_document(db, doc_id=doc.id, project_id=1) is None

    def test_not_found(self, db):
        result = document_service.delete_document(db, doc_id=999, project_id=1)
        assert result is None


class TestDocumentDetail:
    def test_with_passages(self, db, upload_dir):
        doc, _, _ = document_service.create_document(
            db, project_id=1, uploaded_by=1, filename="test.pdf",
            content=b"content", title="Test Doc", upload_dir=upload_dir,
        )
        # Add passages manually
        p1 = DocumentPassage(document_id=doc.id, content="Passage 1", page_number=1)
        p2 = DocumentPassage(document_id=doc.id, content="Passage 2", page_number=2)
        db.add_all([p1, p2])
        db.commit()

        detail = document_service.get_document_detail(db, doc_id=doc.id, project_id=1)
        assert detail is not None
        assert detail["document"]["title"] == "Test Doc"
        assert len(detail["passages"]) == 2


class TestLibraryStats:
    def test_stats(self, db, upload_dir):
        doc, _, _ = document_service.create_document(
            db, project_id=1, uploaded_by=1, filename="s.pdf",
            content=b"xxx", upload_dir=upload_dir,
        )
        doc.passage_count = 5
        db.commit()

        stats = document_service.get_library_stats(db, project_id=1)
        assert stats["document_count"] == 1
        assert stats["total_passages"] == 5
        assert stats["evidence_count"] == 0


# ══════════════════════════════════════════════════
# Analysis Runs
# ══════════════════════════════════════════════════

class TestCreateRun:
    def test_basic(self, db):
        run = analysis_service.create_run(
            db, project_id=1, launched_by=1, label="Test Run",
        )
        db.commit()
        assert run.id is not None
        assert run.run_number == 1
        assert run.label == "Test Run"
        assert run.status == "pending"

    def test_auto_increment(self, db):
        analysis_service.create_run(db, project_id=1, launched_by=1)
        run2 = analysis_service.create_run(db, project_id=1, launched_by=1)
        db.commit()
        assert run2.run_number == 2


class TestListRuns:
    def test_empty(self, db):
        runs = analysis_service.list_runs(db, project_id=1)
        assert runs == []


class TestSubmitReview:
    def test_validate(self, db):
        run = analysis_service.create_run(db, project_id=1, launched_by=1)
        proposal = ScoreProposal(
            analysis_run_id=run.id, project_id=1,
            matrix_type="bt_cc", source_entity_id="1", target_entity_id="2",
            proposed_score=3, status="proposed",
        )
        db.add(proposal)
        db.commit()

        result = analysis_service.submit_review(
            db, proposal_id=proposal.id, project_id=1,
            reviewer_id=1, decision="validated",
        )
        assert result["status"] == "ok"
        assert result["final_score"] == 3

    def test_amend(self, db):
        run = analysis_service.create_run(db, project_id=1, launched_by=1)
        proposal = ScoreProposal(
            analysis_run_id=run.id, project_id=1,
            matrix_type="bt_cc", source_entity_id="1", target_entity_id="2",
            proposed_score=3, status="proposed",
        )
        db.add(proposal)
        db.commit()

        result = analysis_service.submit_review(
            db, proposal_id=proposal.id, project_id=1,
            reviewer_id=1, decision="amended", amended_score=4,
        )
        assert result["final_score"] == 4

    def test_invalid_decision(self, db):
        result = analysis_service.submit_review(
            db, proposal_id=1, project_id=1,
            reviewer_id=1, decision="invalid",
        )
        assert "error" in result
