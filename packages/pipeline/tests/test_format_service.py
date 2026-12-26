"""
Tests for core.pipeline.format_service

Fully offline — no API calls, no DB, no langdetect required.
Covers: detect_format, detect_language, get_segmentation_params (12 tests).
"""

import os
import tempfile
import pytest

from core.pipeline.format_service import (
    detect_format,
    detect_language,
    get_segmentation_params,
    FormatInfo,
    LanguageInfo,
    SegmentationParams,
    HEADING_PATTERNS,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _write_tmp(content: bytes, suffix: str) -> str:
    f = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    f.write(content)
    f.close()
    return f.name


@pytest.fixture
def pdf_file():
    path = _write_tmp(b"%PDF-1.4 fake pdf content", ".pdf")
    yield path
    os.unlink(path)


@pytest.fixture
def eml_file():
    content = (
        b"From: alice@example.com\r\n"
        b"To: bob@example.com\r\n"
        b"Subject: Q4 Data Review\r\n"
        b"Date: Mon, 1 Apr 2026 10:00:00 +0200\r\n"
        b"MIME-Version: 1.0\r\n"
        b"Content-Type: text/plain\r\n"
        b"\r\n"
        b"Bonjour, voici le rapport Q4.\r\n"
    )
    path = _write_tmp(content, ".eml")
    yield path
    os.unlink(path)


@pytest.fixture
def txt_file():
    path = _write_tmp(b"Hello world, this is a plain text file.", ".txt")
    yield path
    os.unlink(path)


# ── detect_format ─────────────────────────────────────────────────────────────

class TestDetectFormat:
    def test_pdf_by_magic(self, pdf_file):
        result = detect_format(pdf_file, "pdf")
        assert result.format == "pdf"
        assert result.mime_type == "application/pdf"
        assert result.confidence >= 0.99
        assert not result.is_email

    def test_eml_by_header(self, eml_file):
        result = detect_format(eml_file, "eml")
        assert result.format == "eml"
        assert result.is_email is True
        assert result.mime_type == "message/rfc822"

    def test_txt_by_extension_fallback(self, txt_file):
        result = detect_format(txt_file, "txt")
        assert result.format == "txt"
        assert result.confidence >= 0.70

    def test_extension_override_on_unknown_magic(self, txt_file):
        # File content is plain text — extension should resolve it
        result = detect_format(txt_file, "docx")
        assert result.format == "docx"

    def test_missing_file_does_not_raise(self):
        result = detect_format("/nonexistent/file.pdf", "pdf")
        # Should fall back to extension
        assert result.format == "pdf"
        assert result.confidence == 0.70

    def test_eml_chain_detected(self, eml_file):
        # Write a chain EML
        content = (
            b"From: alice@example.com\r\n"
            b"To: bob@example.com\r\n"
            b"Subject: Re: Q4\r\n"
            b"In-Reply-To: <msg001@example.com>\r\n"
            b"MIME-Version: 1.0\r\n"
            b"Content-Type: text/plain\r\n"
            b"\r\n"
            b"Suite de la conversation.\r\n"
        )
        path = _write_tmp(content, ".eml")
        try:
            result = detect_format(path, "eml")
            assert result.is_email is True
            assert result.is_email_chain is True
        finally:
            os.unlink(path)


# ── detect_language ───────────────────────────────────────────────────────────

class TestDetectLanguage:
    def test_french_text(self):
        text = ("La gouvernance des données est essentielle pour la Direction des Systèmes "
                "d'Information. Les processus métier doivent être alignés sur les capacités "
                "de données disponibles dans l'entreprise.")
        result = detect_language(text)
        assert result.primary == "fr"
        assert result.script == "latin"
        assert result.confidence > 0

    def test_english_text(self):
        text = ("Data governance is essential for the Information Systems Department. "
                "Business processes must be aligned with the available data capabilities "
                "within the organisation.")
        result = detect_language(text)
        assert result.primary == "en"
        assert result.script == "latin"

    def test_german_text(self):
        text = ("Die Datenverwaltung ist wesentlich für die Informationssysteme. "
                "Die Geschäftsprozesse müssen mit den verfügbaren Datenkapazitäten "
                "im Unternehmen abgestimmt werden.")
        result = detect_language(text)
        assert result.primary == "de"

    def test_dutch_text(self):
        text = ("Gegevensbeheer is essentieel voor de informatiesystemen. "
                "De bedrijfsprocessen moeten worden afgestemd op de beschikbare "
                "gegevenscapaciteiten binnen de organisatie.")
        result = detect_language(text)
        assert result.primary == "nl"

    def test_italian_text(self):
        text = ("La governance dei dati è essenziale per i sistemi informativi. "
                "I processi aziendali devono essere allineati con le capacità "
                "di dati disponibili nell'organizzazione.")
        result = detect_language(text)
        assert result.primary == "it"

    def test_spanish_text(self):
        text = ("La gobernanza de datos es esencial para los sistemas de información. "
                "Los procesos de negocio deben alinearse con las capacidades de datos "
                "disponibles en la organización.")
        result = detect_language(text)
        assert result.primary == "es"

    def test_empty_text_returns_en_fallback(self):
        result = detect_language("")
        assert result.primary == "en"
        assert result.confidence == 0.0

    def test_returns_languageinfo(self):
        result = detect_language("Hello world this is a test")
        assert isinstance(result, LanguageInfo)
        assert hasattr(result, "primary")
        assert hasattr(result, "secondary")
        assert hasattr(result, "is_mixed")
        assert hasattr(result, "script")
        assert hasattr(result, "confidence")


# ── get_segmentation_params ───────────────────────────────────────────────────

class TestGetSegmentationParams:
    def _make_format(self, fmt="txt", is_email=False, is_chain=False):
        return FormatInfo(
            format=fmt, mime_type="text/plain",
            is_email=is_email, is_email_chain=is_chain,
            has_attachments=False, confidence=0.9,
        )

    def _make_lang(self, primary="en"):
        return LanguageInfo(primary=primary, secondary=[], is_mixed=False,
                            script="latin", confidence=0.9)

    def test_strategic_document_params(self):
        p = get_segmentation_params(self._make_format(), self._make_lang(), "strategic_document")
        assert p.min_length == 150
        assert p.max_length == 1500
        assert p.strategy == "standard"

    def test_email_format_overrides_doctype(self):
        # Even if document_type says "report", email format wins
        p = get_segmentation_params(self._make_format("eml", is_email=True), self._make_lang(), "report")
        assert p.strategy == "email"
        assert p.max_length == 600

    def test_email_chain_strategy(self):
        p = get_segmentation_params(
            self._make_format("eml", is_email=True, is_chain=True),
            self._make_lang(), "other"
        )
        assert p.strategy == "email_chain"

    def test_meeting_minutes_params(self):
        p = get_segmentation_params(self._make_format(), self._make_lang(), "meeting_minutes")
        assert p.min_length == 80
        assert p.max_length == 800
        assert p.merge_threshold == 0.70

    def test_unknown_doctype_falls_back_to_other(self):
        p = get_segmentation_params(self._make_format(), self._make_lang(), "unknown_type")
        assert p.min_length == 80
        assert p.strategy == "standard"

    def test_params_include_heading_patterns(self):
        p = get_segmentation_params(self._make_format(), self._make_lang(), "report")
        assert isinstance(p.heading_patterns, list)
        assert len(p.heading_patterns) > 0

    def test_context_window_is_200(self):
        p = get_segmentation_params(self._make_format(), self._make_lang(), "report")
        assert p.context_window == 200

    def test_returns_segmentation_params(self):
        p = get_segmentation_params(self._make_format(), self._make_lang(), "report")
        assert isinstance(p, SegmentationParams)


# ── Heading patterns ──────────────────────────────────────────────────────────

class TestHeadingPatterns:
    def _matches_any(self, text: str) -> bool:
        return any(pat.match(text) for pat in HEADING_PATTERNS)

    def test_numbered_heading_en(self):
        assert self._matches_any("1. Introduction")
        assert self._matches_any("3.2 Data Governance")

    def test_markdown_heading(self):
        assert self._matches_any("## Section title")
        assert self._matches_any("### Sous-section")

    def test_allcaps_fr(self):
        assert self._matches_any("GOUVERNANCE DES DONNÉES")

    def test_email_header_pattern(self):
        assert self._matches_any("From: alice@example.com")
        assert self._matches_any("Sujet: Rapport Q4")
        assert self._matches_any("De: pascal@example.com")

    def test_normal_paragraph_does_not_match(self):
        assert not self._matches_any("This is a regular paragraph that should not be treated as a heading.")
