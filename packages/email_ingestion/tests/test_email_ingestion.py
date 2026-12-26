"""
Tests for packages/email_ingestion.

Run with: pytest packages/email_ingestion/tests/ -v
"""

from unittest.mock import MagicMock, patch


# ═══════════════════════════════════════════════════════════════════════════════
# email_parser tests
# ═══════════════════════════════════════════════════════════════════════════════

class TestEmailParser:
    """Tests for services/parser/email_parser.py"""

    def _make_raw(
        self,
        subject="Test subject",
        from_="sender@example.com",
        to="inbox@example.com",
        body="Hello world",
        message_id="<abc123@mail.example.com>",
    ) -> bytes:
        return (
            f"From: {from_}\r\n"
            f"To: {to}\r\n"
            f"Subject: {subject}\r\n"
            f"Message-ID: {message_id}\r\n"
            f"Date: Mon, 10 Mar 2025 09:00:00 +0000\r\n"
            f"Content-Type: text/plain; charset=utf-8\r\n"
            f"\r\n"
            f"{body}"
        ).encode("utf-8")

    def _make_multipart_raw(self) -> bytes:
        """Simple multipart email with text body and one attachment."""
        boundary = "BOUNDARY123"
        parts = [
            f"--{boundary}\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n\r\n"
            "This is the body.\r\n",
            f"--{boundary}\r\n"
            "Content-Type: application/pdf\r\n"
            'Content-Disposition: attachment; filename="report.pdf"\r\n'
            "Content-Transfer-Encoding: base64\r\n\r\n"
            "JVBERi0=\r\n",   # minimal base64 content
            f"--{boundary}--\r\n",
        ]
        header = (
            "From: boss@company.com\r\n"
            "To: strada@ingest.strada.app\r\n"
            "Subject: Q1 Report\r\n"
            "Message-ID: <report1@mail.company.com>\r\n"
            "Date: Tue, 11 Mar 2025 14:00:00 +0000\r\n"
            f"Content-Type: multipart/mixed; boundary={boundary}\r\n"
            "\r\n"
        )
        return (header + "".join(parts)).encode("utf-8")

    def test_parse_simple_email(self):
        from packages.email_ingestion.services.parser.email_parser import parse
        raw = self._make_raw(subject="Hello STRADA", from_="alice@corp.com")
        parsed = parse(raw)
        assert parsed.subject == "Hello STRADA"
        assert parsed.sender_address == "alice@corp.com"
        assert parsed.body_text.strip() == "Hello world"
        assert parsed.message_id == "<abc123@mail.example.com>"

    def test_parse_multipart_with_attachment(self):
        from packages.email_ingestion.services.parser.email_parser import parse
        raw = self._make_multipart_raw()
        parsed = parse(raw)
        assert parsed.subject == "Q1 Report"
        assert parsed.sender_address == "boss@company.com"
        assert "This is the body." in parsed.body_text
        assert len(parsed.attachments) == 1
        att = parsed.attachments[0]
        assert att.filename == "report.pdf"
        assert att.extension == "pdf"

    def test_parse_empty_body(self):
        from packages.email_ingestion.services.parser.email_parser import parse
        raw = self._make_raw(body="")
        parsed = parse(raw)
        assert parsed.body_text == ""
        assert parsed.attachments == []

    def test_is_allowed_all_mode(self):
        from packages.email_ingestion.services.parser.email_parser import parse, is_allowed
        raw = self._make_raw()
        parsed = parse(raw)
        cfg = MagicMock()
        cfg.routing_mode = "all"
        cfg.blocked_senders_list = []
        ok, reason = is_allowed(parsed, cfg)
        assert ok is True

    def test_is_allowed_subject_prefix_match(self):
        from packages.email_ingestion.services.parser.email_parser import parse, is_allowed
        raw = self._make_raw(subject="[STRADA] Important report")
        parsed = parse(raw)
        cfg = MagicMock()
        cfg.routing_mode = "subject_prefix"
        cfg.subject_prefix = "[STRADA]"
        cfg.blocked_senders_list = []
        ok, _ = is_allowed(parsed, cfg)
        assert ok is True

    def test_is_allowed_subject_prefix_no_match(self):
        from packages.email_ingestion.services.parser.email_parser import parse, is_allowed
        raw = self._make_raw(subject="Unrelated email")
        parsed = parse(raw)
        cfg = MagicMock()
        cfg.routing_mode = "subject_prefix"
        cfg.subject_prefix = "[STRADA]"
        cfg.blocked_senders_list = []
        ok, _ = is_allowed(parsed, cfg)
        assert ok is False

    def test_is_allowed_sender_whitelist_pass(self):
        from packages.email_ingestion.services.parser.email_parser import parse, is_allowed
        raw = self._make_raw(from_="trusted@corp.com")
        parsed = parse(raw)
        cfg = MagicMock()
        cfg.routing_mode = "sender_whitelist"
        cfg.allowed_senders_list = ["trusted@corp.com"]
        cfg.blocked_senders_list = []
        ok, _ = is_allowed(parsed, cfg)
        assert ok is True

    def test_is_allowed_sender_whitelist_fail(self):
        from packages.email_ingestion.services.parser.email_parser import parse, is_allowed
        raw = self._make_raw(from_="unknown@stranger.com")
        parsed = parse(raw)
        cfg = MagicMock()
        cfg.routing_mode = "sender_whitelist"
        cfg.allowed_senders_list = ["trusted@corp.com"]
        cfg.blocked_senders_list = []
        ok, _ = is_allowed(parsed, cfg)
        assert ok is False

    def test_blocked_sender_always_rejected(self):
        from packages.email_ingestion.services.parser.email_parser import parse, is_allowed
        raw = self._make_raw(from_="spam@bad.com")
        parsed = parse(raw)
        cfg = MagicMock()
        cfg.routing_mode = "all"
        cfg.blocked_senders_list = ["spam@bad.com"]
        ok, reason = is_allowed(parsed, cfg)
        assert ok is False
        assert "blocked" in reason


# ═══════════════════════════════════════════════════════════════════════════════
# config_service tests
# ═══════════════════════════════════════════════════════════════════════════════

class TestConfigService:
    """Tests for services/config_service.py (split system/project config — v0.6x)."""

    def _make_db(self):
        """In-memory SQLite session for tests."""
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import sessionmaker
        from core.database import Base
        from packages.email_ingestion.models import (
            EmailIngestionSystemConfig, EmailIngestionProjectConfig,
            EmailIngestionPermission, EmailIngestionLog,
        )

        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        # Minimal Project table required by FK
        with engine.connect() as conn:
            conn.execute(text(
                "CREATE TABLE projects (id INTEGER PRIMARY KEY, name VARCHAR(200), "
                "client VARCHAR(200), tenant_id VARCHAR(50) DEFAULT 'default')"
            ))
            conn.execute(text("INSERT INTO projects (id, name) VALUES (1, 'Test Project')"))
            conn.commit()

        Base.metadata.create_all(engine, tables=[
            EmailIngestionSystemConfig.__table__,
            EmailIngestionProjectConfig.__table__,
            EmailIngestionPermission.__table__,
            EmailIngestionLog.__table__,
        ])
        Session = sessionmaker(bind=engine)
        return Session()

    # ── System config ──────────────────────────────────────────────────────

    def test_get_system_config_creates_singleton(self):
        from packages.email_ingestion.services.config_service import get_system_config
        db = self._make_db()
        cfg = get_system_config(db)
        assert cfg.id == 1
        # Idempotent: second call returns the same row
        assert get_system_config(db).id == 1

    def test_upsert_system_config(self):
        from packages.email_ingestion.services.config_service import (
            get_system_config, upsert_system_config,
        )
        db = self._make_db()
        cfg = upsert_system_config(
            db, connector_type="imap", imap_host="imap.example.com",
            imap_user="user@example.com", imap_password="secret",
        )
        assert cfg.imap_host == "imap.example.com"
        assert get_system_config(db).imap_user == "user@example.com"

    def test_system_password_preserved_when_blank(self):
        from packages.email_ingestion.services.config_service import (
            get_system_config, upsert_system_config,
        )
        db = self._make_db()
        upsert_system_config(db, imap_password="original_secret")
        upsert_system_config(db, imap_password="")   # blank → keep original
        assert get_system_config(db).imap_password == "original_secret"

    def test_enable_disable_project(self):
        from packages.email_ingestion.services.config_service import (
            enable_project, disable_project, is_project_enabled,
        )
        db = self._make_db()
        assert is_project_enabled(db, 1) is False
        enable_project(db, 1)
        assert is_project_enabled(db, 1) is True
        disable_project(db, 1)
        assert is_project_enabled(db, 1) is False

    # ── Project config ─────────────────────────────────────────────────────

    def test_get_project_config_returns_none_when_absent(self):
        from packages.email_ingestion.services.config_service import get_project_config
        db = self._make_db()
        assert get_project_config(db, 1) is None

    def test_upsert_creates_project_config(self):
        from packages.email_ingestion.services.config_service import upsert_project_config
        db = self._make_db()
        cfg = upsert_project_config(db, 1, routing_mode="all", subject_prefix="[DATA]")
        assert cfg.project_id == 1
        assert cfg.subject_prefix == "[DATA]"
        assert cfg.generated_address is not None
        assert cfg.webhook_url is not None

    def test_upsert_updates_existing(self):
        from packages.email_ingestion.services.config_service import (
            get_project_config, upsert_project_config,
        )
        db = self._make_db()
        upsert_project_config(db, 1, subject_prefix="old")
        first_addr = get_project_config(db, 1).generated_address
        upsert_project_config(db, 1, subject_prefix="new")
        cfg = get_project_config(db, 1)
        assert cfg.subject_prefix == "new"
        # generated address is stable across updates
        assert cfg.generated_address == first_addr

    def test_delete_config(self):
        from packages.email_ingestion.services.config_service import (
            get_project_config, upsert_project_config, delete_project_config,
        )
        db = self._make_db()
        upsert_project_config(db, 1)
        assert delete_project_config(db, 1) is True
        assert get_project_config(db, 1) is None

    def test_delete_nonexistent_returns_false(self):
        from packages.email_ingestion.services.config_service import delete_project_config
        db = self._make_db()
        assert delete_project_config(db, 99) is False

    def test_allowed_senders_list_roundtrip(self):
        from packages.email_ingestion.services.config_service import upsert_project_config
        db = self._make_db()
        cfg = upsert_project_config(db, 1, allowed_senders=["a@x.com", "b@y.com"])
        assert set(cfg.allowed_senders_list) == {"a@x.com", "b@y.com"}

    def test_generate_inbox_address(self):
        from packages.email_ingestion.services.config_service import generate_inbox_address
        addr = generate_inbox_address(42)
        assert "42" in addr
        assert "@" in addr

    def test_generate_webhook_credentials(self):
        from packages.email_ingestion.services.config_service import generate_webhook_credentials
        tok, sec = generate_webhook_credentials()
        assert len(tok) > 10
        assert len(sec) == 64  # 32 bytes hex


# ═══════════════════════════════════════════════════════════════════════════════
# ingestion_service tests (mocked DB and connectors)
# ═══════════════════════════════════════════════════════════════════════════════

class TestIngestionService:
    """Tests for services/ingestion_service.py"""

    def _simple_raw_email(self, subject="Report", sender="boss@corp.com") -> bytes:
        return (
            f"From: {sender}\r\n"
            f"To: strada@ingest.strada.app\r\n"
            f"Subject: {subject}\r\n"
            "Message-ID: <test@mail.corp.com>\r\n"
            "Date: Mon, 10 Mar 2025 09:00:00 +0000\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n"
            "\r\n"
            "Some body text."
        ).encode("utf-8")

    @staticmethod
    def _sys_cfg():
        sys_cfg = MagicMock()
        sys_cfg.max_attachment_mb = 25
        sys_cfg.allowed_filetypes_list = ["pdf"]
        return sys_cfg

    @staticmethod
    def _proj_cfg(**over):
        cfg = MagicMock()
        cfg.project_id = 1
        cfg.routing_mode = "all"
        cfg.subject_prefix = ""
        cfg.blocked_senders_list = []
        cfg.allowed_senders_list = []
        cfg.allowed_filetypes_list = []
        cfg.store_email_body = False
        cfg.store_thread = False
        cfg.store_attachments = False
        for k, v in over.items():
            setattr(cfg, k, v)
        return cfg

    def test_process_raw_skips_blocked_sender(self):
        from packages.email_ingestion.services.ingestion_service import process_raw_email
        db = MagicMock()
        db.add = MagicMock()
        db.commit = MagicMock()
        db.refresh = MagicMock()

        proj_cfg = self._proj_cfg(blocked_senders_list=["boss@corp.com"])

        raw = self._simple_raw_email(sender="boss@corp.com")
        entry = process_raw_email(db, self._sys_cfg(), proj_cfg, raw)
        assert entry.status == "skipped"

    def test_process_raw_stores_body(self):
        from packages.email_ingestion.services.ingestion_service import process_raw_email

        mock_doc = MagicMock()
        mock_doc.id = 99

        db = MagicMock()
        db.add = MagicMock()
        db.commit = MagicMock()
        db.refresh = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = None     # not yet in the project

        proj_cfg = self._proj_cfg(store_email_body=True)

        raw = self._simple_raw_email()

        # document_service is imported inside process_raw_email — patch at source
        with patch(
            "packages.documents.services.document_service.create_document"
        ) as mock_create, patch("packages.documents.services.ingestion_queue.start") as mock_start:
            mock_create.return_value = (mock_doc, "/tmp/x.eml", False)
            entry = process_raw_email(db, self._sys_cfg(), proj_cfg, raw)

        assert entry.status == "stored"
        mock_create.assert_called_once()
        assert mock_create.call_args.kwargs["filename"].endswith(".eml")         # the message, not a bare body
        assert mock_create.call_args.kwargs["content"] == raw
        mock_start.assert_called_once()                                          # queued for parsing

    def test_run_project_returns_early_when_disabled(self):
        from packages.email_ingestion.services.ingestion_service import run_project
        db = MagicMock()

        sys_cfg = MagicMock()
        sys_cfg.is_project_enabled.return_value = False

        with patch(
            "packages.email_ingestion.services.ingestion_service.config_service"
        ) as mock_cs:
            mock_cs.get_system_config.return_value = sys_cfg
            mock_cs.get_project_config.return_value = None
            result = run_project(db, project_id=1)

        assert result.emails_fetched == 0
        assert result.emails_stored == 0

    def test_run_project_connector_error_captured(self):
        from packages.email_ingestion.services.ingestion_service import run_project
        db = MagicMock()

        sys_cfg = MagicMock()
        sys_cfg.is_project_enabled.return_value = True
        sys_cfg.connector_type = "imap"
        sys_cfg.enabled_project_ids_list = [1]      # the fetch is dispatched to every enabled project
        proj_cfg = MagicMock()
        proj_cfg.project_id = 1

        with patch(
            "packages.email_ingestion.services.ingestion_service.config_service"
        ) as mock_cs, patch(
            "packages.email_ingestion.services.ingestion_service.imap_connector"
        ) as mock_imap:
            mock_cs.get_system_config.return_value = sys_cfg
            mock_cs.get_project_config.return_value = proj_cfg
            mock_imap.fetch_unseen.side_effect = Exception("Connection refused")
            result = run_project(db, project_id=1)

        assert result.emails_error == 0   # error captured in result.errors
        assert len(result.errors) == 1
        assert "Connection refused" in result.errors[0]


# ═══════════════════════════════════════════════════════════════════════════════
# webhook_connector tests
# ═══════════════════════════════════════════════════════════════════════════════

class TestWebhookConnector:

    def test_verify_signature_valid(self):
        import hmac as hmac_lib
        import hashlib
        from packages.email_ingestion.services.connector.webhook_connector import verify_signature

        secret    = "my_secret"
        timestamp = "1678000000"
        token_val = "random_token"
        sig       = hmac_lib.new(
            secret.encode(), f"{timestamp}{token_val}".encode(), hashlib.sha256
        ).hexdigest()

        assert verify_signature(
            secret=secret, timestamp=timestamp, token=token_val, signature=sig
        ) is True

    def test_verify_signature_invalid(self):
        from packages.email_ingestion.services.connector.webhook_connector import verify_signature
        assert verify_signature(
            secret="secret", timestamp="ts", token="tok", signature="bad"
        ) is False

    def test_verify_signature_missing_secret(self):
        from packages.email_ingestion.services.connector.webhook_connector import verify_signature
        assert verify_signature(
            secret="", timestamp="ts", token="tok", signature="sig"
        ) is False

    def test_reconstruct_raw_email(self):
        from packages.email_ingestion.services.connector.webhook_connector import reconstruct_raw_email
        form = {
            "from": "alice@example.com",
            "to": "inbox@strada.app",
            "subject": "Webhook test",
            "body-plain": "Hello from webhook",
        }
        raw = reconstruct_raw_email(form, {})
        assert b"Webhook test" in raw
        assert b"alice@example.com" in raw

        # Body parts are MIME-encoded (base64) — verify through parsing
        import email as email_lib
        msg = email_lib.message_from_bytes(raw)
        payloads = [
            part.get_payload(decode=True)
            for part in msg.walk()
            if part.get_content_type() == "text/plain"
        ]
        assert any(b"Hello from webhook" in (pl or b"") for pl in payloads)



# ═══════════════════════════════════════════════════════════════════════════════
# 15 Dec 2026 — one shared mailbox; a received e-mail is uploaded by a real user
# ═══════════════════════════════════════════════════════════════════════════════

class TestSharedMailbox:

    def test_one_fetch_serves_every_enabled_project(self):
        from packages.email_ingestion.services import ingestion_service as svc
        db = MagicMock()
        sys_cfg = MagicMock()
        sys_cfg.is_project_enabled.return_value = True
        sys_cfg.connector_type = "imap"
        sys_cfg.enabled_project_ids_list = [1, 2]
        cfgs = {1: MagicMock(project_id=1), 2: MagicMock(project_id=2)}
        seen = []

        def _process(db_, sys_, proj_cfg, raw, upload_dir, batch_key=None):
            seen.append((proj_cfg.project_id, raw))
            return MagicMock(id=len(seen), status="stored")
        with patch.object(svc, "config_service") as cs, patch.object(svc, "imap_connector") as imap, \
                patch.object(svc, "process_raw_email", side_effect=_process):
            cs.get_system_config.return_value = sys_cfg
            cs.get_project_config.side_effect = lambda db_, pid: cfgs[pid]
            imap.fetch_unseen.return_value = [b"mail-a"]
            result = svc.run_project(db, 1)
        assert imap.fetch_unseen.call_count == 1
        assert seen == [(1, b"mail-a"), (2, b"mail-a")]      # project 2 does not lose the e-mail
        assert result.project_id == 1 and result.emails_stored == 1

    def test_a_failing_email_does_not_poison_the_next(self):
        from packages.email_ingestion.services import ingestion_service as svc
        db = MagicMock()
        sys_cfg = MagicMock(enabled_project_ids_list=[1], connector_type="imap")
        sys_cfg.is_project_enabled.return_value = True
        calls = iter([RuntimeError("FOREIGN KEY constraint failed"), MagicMock(id=7, status="stored")])

        def _process(*a, **k):
            r = next(calls)
            if isinstance(r, Exception):
                raise r
            return r
        with patch.object(svc, "config_service") as cs, patch.object(svc, "imap_connector") as imap, \
                patch.object(svc, "process_raw_email", side_effect=_process):
            cs.get_system_config.return_value = sys_cfg
            cs.get_project_config.return_value = MagicMock(project_id=1)
            imap.fetch_unseen.return_value = [b"bad", b"good"]
            result = svc.run_project(db, 1)
        db.rollback.assert_called()
        assert (result.emails_error, result.emails_stored) == (1, 1)
