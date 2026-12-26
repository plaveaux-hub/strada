"""Encryption at rest for stored credentials (ISO 25010 audit, REC-03).

Credentials STRADA must use again later — the Anthropic key, Jira / ServiceNow tokens, IMAP
passwords, OAuth tokens, webhook signing keys — are stored encrypted (Fernet: AES-128-CBC +
HMAC-SHA256). The key lives outside the database: STRADA_DATA_KEY when set, otherwise
db/.strada_data_key, created once and readable by the owner only. A copy of the database alone
no longer reveals any credential.

Stored form: "enc:v1:<token>". A value without the prefix is read as is (rows written before this
change); it is encrypted the next time it is saved, and migration m112 encrypts existing rows.
Without the `cryptography` package values stay in clear and a warning is logged once.
"""
from __future__ import annotations

import logging
import os
from typing import Optional

from sqlalchemy.types import Text, TypeDecorator

logger = logging.getLogger("strada.crypto_store")

PREFIX = "enc:v1:"
_KEY_FILE = ".strada_data_key"
_fernet = None
_warned = False


def _key_path() -> str:
    try:
        from packages.core.config.settings import get_config
        folder = get_config().db_dir
    except Exception:
        folder = os.path.join(os.path.dirname(__file__), "..", "db")
    return os.path.join(folder, _KEY_FILE)


def _get_fernet():
    global _fernet, _warned
    if _fernet is not None:
        return _fernet
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        if not _warned:
            logger.warning("cryptography is not installed: credentials are stored in clear "
                           "(pip install cryptography)")
            _warned = True
        return None
    key = os.environ.get("STRADA_DATA_KEY", "").strip().encode()
    if not key:
        path = _key_path()
        try:
            with open(path, "rb") as fh:
                key = fh.read().strip()
        except FileNotFoundError:
            key = Fernet.generate_key()
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(key)
                logger.info("Data encryption key created in %s — keep it with the database backups", path)
            except FileExistsError:
                with open(path, "rb") as fh:
                    key = fh.read().strip()
    _fernet = Fernet(key)
    return _fernet


def is_encrypted(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt(value: Optional[str]) -> Optional[str]:
    if value is None or value == "" or is_encrypted(value):
        return value
    f = _get_fernet()
    if f is None:
        return value
    return PREFIX + f.encrypt(str(value).encode()).decode()


def decrypt(value: Optional[str]) -> Optional[str]:
    if not is_encrypted(value):
        return value
    f = _get_fernet()
    if f is None:
        logger.error("An encrypted credential cannot be read: cryptography is not installed")
        return ""
    try:
        return f.decrypt(value[len(PREFIX):].encode()).decode()
    except Exception:
        logger.error("An encrypted credential cannot be read with the current data key "
                     "(was db/.strada_data_key or STRADA_DATA_KEY changed?)")
        return ""


class EncryptedText(TypeDecorator):
    """Text column encrypted at rest, clear in Python."""
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return encrypt(value)

    def process_result_value(self, value, dialect):
        return decrypt(value)


# ── Settings whose key names a credential (app_settings is a key / value table) ──

import re as _re

_SECRET_NAME = _re.compile(r"(password|passwd|secret|api_key|apikey|key_hash|credential|(^|[._])token$)")


def is_secret_name(name: str) -> bool:
    """Setting keys and column names that hold credentials. "jira_token" or "llm.api_key" match;
    usage counters such as "input_tokens" do not."""
    return bool(_SECRET_NAME.search((name or "").lower()))


def _is_secret_key(key: str) -> bool:
    return is_secret_name(key or "")


def protect_secret_settings(model_cls) -> None:
    """Encrypt `value` of rows whose key is a credential name, transparently for the ORM."""
    from sqlalchemy import event
    from sqlalchemy.orm.attributes import set_committed_value

    def _before_write(mapper, connection, target):
        if _is_secret_key(target.key) and target.value and not is_encrypted(target.value):
            target.value = encrypt(target.value)

    def _clear(target, *args):
        if is_encrypted(getattr(target, "value", None)):
            set_committed_value(target, "value", decrypt(target.value))

    def _after_write(mapper, connection, target):
        _clear(target)

    if not event.contains(model_cls, "before_insert", _before_write):
        event.listen(model_cls, "before_insert", _before_write)
        event.listen(model_cls, "before_update", _before_write)
        event.listen(model_cls, "after_insert", _after_write)
        event.listen(model_cls, "after_update", _after_write)
        event.listen(model_cls, "load", _clear)
        event.listen(model_cls, "refresh", _clear)
