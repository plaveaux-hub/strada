"""
Tests for core.pipeline.eml_service

Fully offline — no API calls, no DB, no external packages required.
Covers: extract_eml, chain splitting, attachments (15 tests).
"""

import os
import tempfile

from core.pipeline.eml_service import (
    extract_eml,
    _extract_email_chain,
    _strip_html,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_eml(subject="Test", body="Body text", from_="alice@test.com",
              to="bob@test.com", extra_headers="", reply_to=None) -> str:
    headers = (
        f"From: {from_}\r\n"
        f"To: {to}\r\n"
        f"Subject: {subject}\r\n"
        f"Date: Mon, 7 Apr 2026 10:00:00 +0200\r\n"
        f"MIME-Version: 1.0\r\n"
        f"Content-Type: text/plain; charset=utf-8\r\n"
    )
    if reply_to:
        headers += f"In-Reply-To: {reply_to}\r\n"
    headers += extra_headers
    headers += "\r\n"
    return headers + body

def _write_eml(content: str) -> str:
    f = tempfile.NamedTemporaryFile(delete=False, suffix=".eml",
                                    mode="w", encoding="utf-8", newline="")   # keep the CRLF as written, on Windows too
    f.write(content)
    f.close()
    return f.name


# ── extract_eml — basic ───────────────────────────────────────────────────────

class TestExtractEml:
    def test_returns_standard_dict_keys(self):
        path = _write_eml(_make_eml(body="Hello world."))
        try:
            result = extract_eml(path)
            assert "text" in result
            assert "pages" in result
            assert "error" in result
            assert "chain_length" in result
            assert "attachment_count" in result
        finally:
            os.unlink(path)

    def test_body_text_extracted(self):
        path = _write_eml(_make_eml(body="Bonjour, voici le rapport trimestriel."))
        try:
            result = extract_eml(path)
            assert "rapport trimestriel" in result["text"]
        finally:
            os.unlink(path)

    def test_page_1_has_email_meta(self):
        path = _write_eml(_make_eml(subject="Rapport Q4", from_="pascal@strada.com"))
        try:
            result = extract_eml(path)
            assert len(result["pages"]) >= 1
            meta = result["pages"][0]["email_meta"]
            assert "from" in meta
            assert "to" in meta
            assert "subject" in meta
            assert "chain_position" in meta
            assert meta["chain_position"] == 0
        finally:
            os.unlink(path)

    def test_from_header_preserved(self):
        path = _write_eml(_make_eml(from_="pascal.laveaux@example.com"))
        try:
            result = extract_eml(path)
            assert "pascal.laveaux" in result["pages"][0]["email_meta"]["from"]
        finally:
            os.unlink(path)

    def test_subject_in_meta(self):
        from email.header import Header
        encoded_subject = Header("Comité de Pilotage Data", "utf-8").encode()
        path = _write_eml(_make_eml(subject=encoded_subject))
        try:
            result = extract_eml(path)
            assert "Comité de Pilotage Data" in result["pages"][0]["email_meta"]["subject"]
        finally:
            os.unlink(path)

    def test_in_reply_to_detected(self):
        path = _write_eml(_make_eml(reply_to="<msg001@test.com>"))
        try:
            result = extract_eml(path)
            meta = result["pages"][0]["email_meta"]
            assert meta["in_reply_to"] is not None
        finally:
            os.unlink(path)

    def test_missing_file_returns_error(self):
        result = extract_eml("/nonexistent/file.eml")
        assert result["error"] is not None
        assert result["pages"] == []
        assert result["text"] == ""

    def test_no_error_on_valid_file(self):
        path = _write_eml(_make_eml(body="Valid content here."))
        try:
            result = extract_eml(path)
            assert result["error"] is None
        finally:
            os.unlink(path)

    def test_chain_length_1_for_simple_email(self):
        path = _write_eml(_make_eml(body="Single message, no chain."))
        try:
            result = extract_eml(path)
            assert result["chain_length"] == 1
        finally:
            os.unlink(path)

    def test_attachment_count_zero_for_simple(self):
        path = _write_eml(_make_eml(body="No attachments here."))
        try:
            result = extract_eml(path)
            assert result["attachment_count"] == 0
        finally:
            os.unlink(path)


# ── Chain splitting ───────────────────────────────────────────────────────────

class TestEmailChainSplit:
    def test_simple_body_no_split(self):
        body = "Just a regular email body with no replies."
        result = _extract_email_chain(body)
        assert result == [body]

    def test_split_on_wrote_pattern(self):
        body = (
            "My reply to your email.\n\n"
            "On Mon, 7 Apr 2026, Alice wrote:\n"
            "> Original message content here."
        )
        result = _extract_email_chain(body)
        assert len(result) >= 2

    def test_split_on_dash_separator(self):
        body = (
            "Current message.\n"
            "------- Original Message -------\n"
            "Older content in the chain."
        )
        result = _extract_email_chain(body)
        assert len(result) >= 2

    def test_empty_body_returns_list(self):
        result = _extract_email_chain("")
        assert isinstance(result, list)

    def test_parts_are_non_empty_strings(self):
        body = "Part one.\n\n--- Original Message ---\nPart two."
        result = _extract_email_chain(body)
        assert all(isinstance(p, str) for p in result)
        assert all(p for p in result)  # no empty strings


# ── HTML stripping ────────────────────────────────────────────────────────────

class TestStripHtml:
    def test_removes_tags(self):
        html = "<p>Hello <b>world</b>.</p>"
        result = _strip_html(html)
        assert "<" not in result
        assert "Hello" in result
        assert "world" in result

    def test_decodes_entities(self):
        html = "<p>Tom &amp; Jerry &lt;cartoon&gt;</p>"
        result = _strip_html(html)
        assert "&amp;" not in result
        assert "Tom & Jerry" in result

    def test_removes_script_blocks(self):
        html = "<p>Content</p><script>alert('xss')</script><p>More</p>"
        result = _strip_html(html)
        assert "alert" not in result
        assert "Content" in result
