"""
Tests for Phase 1b: PPTX-aware extraction pipeline.

Covers:
- _infer_content_type() heuristics
- segment_pptx_into_passages() structure and speaker notes splitting
- triage_document() routing to PPTX segmenter
- Signal persistence: signal_class, temporal_status, source_document_ids
"""

import pytest
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import (
    Base, User, Project, ProjectDocument, DocumentPassage,
)
from core.inference import (
    _infer_content_type,
    segment_pptx_into_passages,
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
    user = User(id=1, username="analyst", display_name="Analyst",
                password_hash="x", role="admin")
    session.add(user)
    project = Project(id=1, name="TW Digital", client="Thames Water",
                      tenant_id="default", owner_id=1)
    session.add(project)
    session.commit()
    yield session
    session.close()


@pytest.fixture
def pptx_doc(db):
    doc = ProjectDocument(
        project_id=1, uploaded_by=1,
        filename="digital_strategy.pptx", file_type="pptx",
    )
    db.add(doc)
    db.commit()
    return doc


# ══════════════════════════════════════════════════
# _infer_content_type
# ══════════════════════════════════════════════════

class TestInferContentType:

    def test_table_shape(self):
        page = {"shape_types": ["table", "text_box"], "text": "some text with table"}
        assert _infer_content_type(page) == "table"

    def test_architecture_diagram(self):
        page = {"shape_types": ["picture", "group"], "text": "Azure target architecture"}
        assert _infer_content_type(page) == "architecture_diagram"

    def test_data_model(self):
        page = {"shape_types": ["picture"], "text": "data model entity"}
        assert _infer_content_type(page) == "data_model"

    def test_roadmap_visual(self):
        page = {"shape_types": ["group"], "text": "roadmap 2025"}
        assert _infer_content_type(page) == "roadmap_visual"

    def test_org_chart(self):
        page = {"shape_types": ["group"], "text": "data chapter roles"}
        assert _infer_content_type(page) == "org_chart"

    def test_section_marker_short_text(self):
        page = {"shape_types": ["text_box"], "text": "Section 2"}
        assert _infer_content_type(page) == "section_marker"

    def test_text_default(self):
        page = {
            "shape_types": ["text_box"],
            "text": "This slide describes the Digital Ambition and the four pillars of our data strategy.",
        }
        assert _infer_content_type(page) == "text"

    def test_empty_slide(self):
        page = {"shape_types": [], "text": ""}
        assert _infer_content_type(page) == "section_marker"


# ══════════════════════════════════════════════════
# segment_pptx_into_passages
# ══════════════════════════════════════════════════

class TestSegmentPptxIntoPassages:

    def _make_pages(self):
        return [
            {
                "page": 1,
                "text": "Section 1",
                "speaker_notes": "",
                "shape_types": ["text_box"],
            },
            {
                "page": 2,
                "text": "Digital ambition: become data-driven by 2025. Four pillars: centricity, self-service, IAR, lean governance.",
                "speaker_notes": "Key point for ExCo: maturity is currently 1.0 on governance. Budget is £1.5m. Recruitment needed for 5 roles.",
                "shape_types": ["text_box"],
            },
            {
                "page": 3,
                "text": "Architecture diagram",
                "speaker_notes": "",
                "shape_types": ["picture", "group"],
            },
            {
                "page": 4,
                "text": "EY maturity scores: DG=1.0, DQ=2.0",
                "speaker_notes": "",
                "shape_types": ["table"],
            },
        ]

    def test_basic_passage_count(self):
        pages = self._make_pages()
        result = segment_pptx_into_passages(pages)
        # Page 1 (section marker): 1 passage
        # Page 2 (text with long notes): 2 passages (body + notes)
        # Page 3 (arch diagram, empty notes): 1 passage
        # Page 4 (table, no notes): 1 passage
        assert len(result) == 5

    def test_body_passage_fields(self):
        pages = self._make_pages()
        result = segment_pptx_into_passages(pages)
        body_p2 = result[1]  # page 2 body
        assert body_p2["page_number"] == 2
        assert body_p2["content_type"] == "text"
        assert body_p2["content_quality"] == "complete"
        assert body_p2["speaker_notes"] is not None
        assert "£1.5m" in body_p2["speaker_notes"]

    def test_notes_passage_created_for_long_notes(self):
        pages = self._make_pages()
        result = segment_pptx_into_passages(pages)
        notes_p2 = result[2]  # notes passage for page 2
        assert notes_p2["page_number"] == 2
        assert notes_p2["content_type"] == "text"
        assert notes_p2["content_quality"] == "complete"
        assert notes_p2["speaker_notes"] is None  # notes ARE the content
        assert "£1.5m" in notes_p2["content"]

    def test_notes_passage_not_created_for_short_notes(self):
        pages = [
            {
                "page": 1,
                "text": "Some slide with minimal notes",
                "speaker_notes": "Short note",  # < 80 chars
                "shape_types": ["text_box"],
            }
        ]
        result = segment_pptx_into_passages(pages)
        assert len(result) == 1
        assert result[0]["speaker_notes"] == "Short note"

    def test_section_marker_starts_group(self):
        pages = self._make_pages()
        result = segment_pptx_into_passages(pages)
        section = result[0]
        assert section["slide_group_role"] == "intro"
        assert section["slide_group_id"] is not None

    def test_instance_slide_inherits_group(self):
        pages = self._make_pages()
        result = segment_pptx_into_passages(pages)
        section = result[0]
        body_p2 = result[1]
        # page 2 should be in the same group as page 1 section marker
        assert body_p2["slide_group_id"] == section["slide_group_id"]
        assert body_p2["slide_group_role"] == "instance"

    def test_table_slide_content_type(self):
        pages = self._make_pages()
        result = segment_pptx_into_passages(pages)
        table_passage = result[-1]  # page 4
        assert table_passage["content_type"] == "table"

    def test_arch_diagram_content_type(self):
        pages = self._make_pages()
        result = segment_pptx_into_passages(pages)
        # Find page 3 passage
        p3 = next(p for p in result if p["page_number"] == 3)
        assert p3["content_type"] == "architecture_diagram"

    def test_placeholder_slide_quality(self):
        pages = [
            {
                "page": 1,
                "text": "[TBD]",
                "speaker_notes": "",
                "shape_types": ["text_box"],
            }
        ]
        result = segment_pptx_into_passages(pages)
        assert result[0]["content_quality"] == "placeholder"

    def test_paragraph_index_increments(self):
        pages = self._make_pages()
        result = segment_pptx_into_passages(pages)
        indices = [p["paragraph_index"] for p in result]
        assert indices == list(range(len(result)))


# ══════════════════════════════════════════════════
# triage_document routing
# ══════════════════════════════════════════════════

class TestTriageDocumentPptxRouting:

    def test_pptx_uses_pptx_segmenter(self, db, pptx_doc, tmp_path):
        """PPTX documents are routed to segment_pptx_into_passages."""
        fake_pages = [
            {
                "page": 1,
                "text": "Digital Strategy",
                "speaker_notes": "This is the main ambition slide with substantial notes content.",
                "shape_types": ["text_box"],
            }
        ]

        with patch("core.pipeline.classify_service.extract_text") as mock_extract, \
             patch("core.pipeline.classify_service.segment_pptx_into_passages") as mock_pptx_seg, \
             patch("core.pipeline.classify_service.segment_into_passages") as mock_generic_seg:

            mock_extract.return_value = {
                "text": "Digital Strategy",
                "pages": fake_pages,
                "error": None,
            }
            mock_pptx_seg.return_value = [{
                "page_number": 1,
                "section_title": "",
                "paragraph_index": 0,
                "content": "Digital Strategy",
                "content_type": "text",
                "content_quality": "complete",
                "speaker_notes": "Substantial notes content.",
                "slide_group_id": None,
                "slide_group_role": "instance",
            }]

            from core.inference import triage_document
            filepath = str(tmp_path / "test.pptx")
            open(filepath, "w").close()

            triage_document(db, pptx_doc, filepath)

            mock_pptx_seg.assert_called_once()
            mock_generic_seg.assert_not_called()

    def test_pdf_uses_generic_segmenter(self, db, tmp_path):
        """Non-PPTX documents use segment_into_passages."""
        pdf_doc = ProjectDocument(
            project_id=1, uploaded_by=1,
            filename="strategy.pdf", file_type="pdf",
        )
        db.add(pdf_doc)
        db.commit()

        with patch("core.pipeline.classify_service.extract_text") as mock_extract, \
             patch("core.pipeline.classify_service.segment_pptx_into_passages") as mock_pptx_seg, \
             patch("core.pipeline.classify_service.segment_into_passages") as mock_generic_seg:

            mock_extract.return_value = {
                "text": "Some PDF content with enough text here.",
                "pages": [{"page": 1, "text": "Some PDF content with enough text here."}],
                "error": None,
            }
            mock_generic_seg.return_value = [{
                "page_number": 1,
                "section_title": "",
                "paragraph_index": 0,
                "content": "Some PDF content with enough text here.",
            }]

            from core.inference import triage_document
            filepath = str(tmp_path / "test.pdf")
            open(filepath, "w").close()

            triage_document(db, pdf_doc, filepath)

            mock_generic_seg.assert_called_once()
            mock_pptx_seg.assert_not_called()

    def test_passage_slide_metadata_persisted(self, db, pptx_doc, tmp_path):
        """Slide metadata fields are written to DocumentPassage rows."""
        with patch("core.pipeline.classify_service.extract_text") as mock_extract, \
             patch("core.pipeline.classify_service.segment_pptx_into_passages") as mock_pptx_seg:

            mock_extract.return_value = {
                "text": "slide text",
                "pages": [{"page": 1, "text": "slide text", "speaker_notes": "", "shape_types": []}],
                "error": None,
            }
            mock_pptx_seg.return_value = [{
                "page_number": 1,
                "section_title": "Data Strategy",
                "paragraph_index": 0,
                "content": "Four pillars of data strategy",
                "content_type": "text",
                "content_quality": "complete",
                "speaker_notes": "ExCo presentation — April 2020",
                "slide_group_id": 1,
                "slide_group_role": "instance",
            }]

            from core.inference import triage_document
            filepath = str(tmp_path / "test.pptx")
            open(filepath, "w").close()

            triage_document(db, pptx_doc, filepath)
            db.refresh(pptx_doc)

            passages = db.query(DocumentPassage).filter(
                DocumentPassage.document_id == pptx_doc.id
            ).all()

            assert len(passages) == 1
            p = passages[0]
            assert p.content_type == "text"
            assert p.content_quality == "complete"
            assert p.speaker_notes == "ExCo presentation — April 2020"
            assert p.slide_group_id == 1
            assert p.slide_group_role == "instance"
