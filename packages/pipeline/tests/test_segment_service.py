"""
Tests for core.pipeline.segment_service

Fully offline — no API calls, no DB.
"""

from core.pipeline.segment_service import (
    segment_into_passages,
    segment_pptx_into_passages,
    _infer_content_type,
)


class TestSegmentIntoPassages:
    def test_basic_paragraph_split(self):
        pages = [{"page": 1, "text": "First paragraph.\n\nSecond paragraph with enough content here."}]
        passages = segment_into_passages("", pages, min_length=20)
        assert len(passages) >= 1
        assert all(p["content"] for p in passages)

    def test_short_blocks_filtered(self):
        pages = [{"page": 1, "text": "Hi.\n\nThis is a long enough paragraph to be included as a passage."}]
        passages = segment_into_passages("", pages, min_length=40)
        # "Hi." is too short — should be excluded
        assert not any(p["content"] == "Hi." for p in passages)

    def test_page_numbers_preserved(self):
        pages = [
            {"page": 1, "text": "First page content with enough text to pass the minimum length filter."},
            {"page": 2, "text": "Second page content with enough text to pass the minimum length filter."},
        ]
        passages = segment_into_passages("", pages, min_length=30)
        page_nums = [p["page_number"] for p in passages]
        assert 1 in page_nums
        assert 2 in page_nums

    def test_long_block_split(self):
        # A very long block should be split into multiple passages
        long_text = ("This is a sentence with enough content. " * 50).strip()
        pages = [{"page": 1, "text": long_text}]
        passages = segment_into_passages("", pages, min_length=50, max_length=200)
        assert len(passages) > 1
        for p in passages:
            assert len(p["content"]) <= 300  # generous upper bound

    def test_passage_index_monotonic(self):
        pages = [{"page": 1, "text": "\n\n".join([f"Paragraph {i} with enough content to pass." for i in range(5)])}]
        passages = segment_into_passages("", pages, min_length=20)
        indices = [p["paragraph_index"] for p in passages]
        assert indices == sorted(indices)

    def test_empty_pages(self):
        passages = segment_into_passages("", [], min_length=50)
        assert passages == []

    def test_required_keys_present(self):
        pages = [{"page": 1, "text": "A sufficiently long paragraph that will pass the minimum length threshold."}]
        passages = segment_into_passages("", pages, min_length=20)
        for p in passages:
            assert "page_number"     in p
            assert "section_title"   in p
            assert "paragraph_index" in p
            assert "content"         in p


class TestInferContentType:
    def test_table_wins_over_all(self):
        page = {"shape_types": ["table", "picture"], "text": "some text"}
        assert _infer_content_type(page) == "table"

    def test_architecture_diagram(self):
        page = {"shape_types": ["picture"], "text": "azure platform architecture"}
        assert _infer_content_type(page) == "architecture_diagram"

    def test_roadmap_visual(self):
        page = {"shape_types": ["group"], "text": "roadmap 2024 2025"}
        assert _infer_content_type(page) == "roadmap_visual"

    def test_section_marker(self):
        page = {"shape_types": ["text_box"], "text": "Intro"}
        assert _infer_content_type(page) == "section_marker"

    def test_default_text(self):
        page = {"shape_types": ["text_box"], "text": "This is a detailed paragraph about data governance frameworks and their implementation challenges in enterprise environments."}
        assert _infer_content_type(page) == "text"


class TestSegmentPptxIntoPassages:
    def _make_slide(self, page, text="", notes="", shape_types=None):
        return {
            "page":          page,
            "text":          text,
            "speaker_notes": notes,
            "shape_types":   shape_types or ["text_box"],
        }

    def test_basic_slide_creates_passage(self):
        pages = [self._make_slide(1, text="This is slide content about data governance.")]
        passages = segment_pptx_into_passages(pages)
        assert len(passages) >= 1
        assert passages[0]["page_number"] == 1

    def test_notes_create_extra_passage_when_long(self):
        long_notes = "This speaker note is definitely long enough to warrant its own passage in the segmentation. " * 2
        pages = [self._make_slide(1, text="Slide body", notes=long_notes)]
        passages = segment_pptx_into_passages(pages)
        contents = [p["content"] for p in passages]
        assert any(long_notes[:50] in c for c in contents)

    def test_short_notes_not_extra_passage(self):
        pages = [self._make_slide(1, text="Slide body", notes="Short note")]
        passages = segment_pptx_into_passages(pages)
        # Should only have 1 passage (body), not 2
        assert len(passages) == 1

    def test_required_pptx_keys(self):
        pages = [self._make_slide(1, text="Slide with content")]
        passages = segment_pptx_into_passages(pages)
        for p in passages:
            assert "content_type"  in p
            assert "content_quality" in p
            assert "slide_group_role" in p

    def test_paragraph_index_monotonic(self):
        pages = [self._make_slide(i + 1, text=f"Slide {i+1} content about data.") for i in range(5)]
        passages = segment_pptx_into_passages(pages)
        indices = [p["paragraph_index"] for p in passages]
        assert indices == sorted(indices)

    def test_empty_slide_gets_stub(self):
        pages = [self._make_slide(1, text="", shape_types=["picture"])]
        passages = segment_pptx_into_passages(pages)
        assert len(passages) == 1
        assert "visual content" in passages[0]["content"].lower()
