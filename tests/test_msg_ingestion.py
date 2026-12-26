"""Outlook .msg files are read whole by a corpus run: body, sender, recipients, date, attachments; an e-mail is dated by
its sending date and authored by its sender (30 Nov 2026)."""
from pathlib import Path

from core.pipeline.extract_service import extract_text
from packages.documents.services.metadata_hints_service import file_properties

SAMPLE = str(Path(__file__).parent / "fixtures" / "outlook_sample.msg")


def test_a_msg_file_is_read_with_its_metadata_and_attachments():
    r = extract_text(SAMPLE, "msg")
    assert r["error"] is None and r["attachment_count"] == 1
    body, att = r["pages"][0], r["pages"][1]
    meta = body["email_meta"]
    assert "Carnet de commandes" in meta["subject"] and "Céline Boulanger" in meta["from"]
    assert meta["date"].startswith("2024-03-21") and meta["message_id"].startswith("<")
    assert meta["cc"] == [] and len(meta["to"]) >= 3
    assert att["email_meta"]["is_attachment"] and att["email_meta"]["attachment_name"].endswith(".csv")
    assert "Ordre" in att["text"]


def test_an_email_is_dated_by_its_sending_date_and_authored_by_its_sender():
    props = file_properties(SAMPLE)
    assert props["created"] == "2024-03" and props["author"] == "Céline Boulanger"
    assert props["title"].startswith("Carnet de commandes")
