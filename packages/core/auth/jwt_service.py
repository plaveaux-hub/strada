"""
packages/core/auth/jwt_service.py

AUTH-01: JWT access tokens + Personal API Keys for STRADA.

Strategy: dual-auth alongside the existing session cookie.
  - Session cookie  → unchanged (all HTML routes, existing API calls)
  - Bearer JWT      → stateless access token (TTL configurable via env)
  - X-API-Key       → long-lived personal key (stored hashed in api_keys table)

JWT is signed with HS256 using STRADA_JWT_SECRET (env var, falls back to a
derived value if not set — NOT for production without explicit secret).

Public API
----------
generate_jwt(user_id, username, role) -> str
validate_jwt(token) -> dict | None        # returns payload or None
generate_api_key() -> tuple[str, str]     # (raw_key, prefix)
hash_api_key(raw_key) -> str
verify_api_key(raw_key, stored_hash) -> bool
resolve_user_from_api_key(db, raw_key) -> User | None
create_api_key(db, user_id, name, expires_at) -> tuple[ApiKey, str]
list_api_keys(db, user_id) -> list[ApiKey]
revoke_api_key(db, key_id, user_id) -> bool
"""
from core.timeutil import utcnow

import hashlib
import hmac
import logging
import os
import secrets
import string
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

logger = logging.getLogger("strada.auth.jwt")

# ── Configuration ─────────────────────────────────────────────────────────────

_SECRET_CACHE: Optional[str] = None
_SECRET_FILE = ".strada_jwt_secret"


def _legacy_secret() -> str:
    """The secret earlier versions derived when STRADA_JWT_SECRET was unset (public: from the source).

    Kept only to recognise API keys created before 28 Nov 2026; they are re-hashed with the
    real secret at their next use. Never used to sign or accept a JWT.
    """
    seed = os.environ.get("STRADA_DB_URL", "strada-dev-secret")
    return hashlib.sha256(seed.encode()).hexdigest()


def _secret_path() -> str:
    try:
        from packages.core.config.settings import get_config
        folder = get_config().db_dir
    except Exception:
        folder = os.path.join(os.path.dirname(__file__), "..", "..", "..", "db")
    return os.path.join(folder, _SECRET_FILE)


def _jwt_secret() -> str:
    """
    Return the JWT signing secret (also the key of the API-key hashes).

    STRADA_JWT_SECRET wins when set. Otherwise a random 256-bit secret is created once and kept
    next to the database (db/.strada_jwt_secret, readable by the owner only). Earlier versions
    derived the fallback from a constant that anyone can read in the source, which let anybody
    sign a token for any user (ISO 25010 audit, 28 Nov 2026).
    """
    global _SECRET_CACHE
    env = os.environ.get("STRADA_JWT_SECRET", "")
    if env:
        return env
    if _SECRET_CACHE:
        return _SECRET_CACHE
    path = _secret_path()
    try:
        with open(path, "r", encoding="ascii") as fh:
            value = fh.read().strip()
        if len(value) >= 32:
            _SECRET_CACHE = value
            return value
    except FileNotFoundError:
        pass
    except OSError as e:
        logger.warning("JWT secret file unreadable (%s): using a secret valid until restart", e)
    value = secrets.token_hex(32)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fh.write(value)
        logger.info("JWT secret created in %s", path)
    except FileExistsError:            # another worker wrote it first: use theirs
        with open(path, "r", encoding="ascii") as fh:
            value = fh.read().strip() or value
    except OSError as e:
        logger.warning("JWT secret could not be saved (%s): tokens will not survive a restart", e)
    _SECRET_CACHE = value
    return value


def _jwt_ttl_seconds() -> int:
    """Access token TTL in seconds. Default 8 hours. Override via STRADA_JWT_TTL_SECONDS."""
    try:
        return int(os.environ.get("STRADA_JWT_TTL_SECONDS", "28800"))
    except ValueError:
        return 28800


# ── Minimal JWT implementation (no external dependency) ───────────────────────
# We implement HS256 manually to avoid adding PyJWT to requirements.
# This is a standard, well-defined algorithm.

import base64
import json as _json


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(s: str) -> bytes:
    padding = 4 - len(s) % 4
    return base64.urlsafe_b64decode(s + "=" * (padding % 4))


def _hs256_sign(header_b64: str, payload_b64: str, secret: str) -> str:
    msg = f"{header_b64}.{payload_b64}".encode()
    sig = hmac.new(secret.encode(), msg, hashlib.sha256).digest()
    return _b64url_encode(sig)


def generate_jwt(user_id: int, username: str, role: str) -> str:
    """
    Generate a signed JWT access token for a STRADA user.
    Payload: sub (user_id), username, role, iat, exp.
    """
    now = int(utcnow().timestamp())
    header = _b64url_encode(_json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64url_encode(_json.dumps({
        "sub":      str(user_id),
        "username": username,
        "role":     role,
        "iat":      now,
        "exp":      now + _jwt_ttl_seconds(),
    }).encode())
    sig = _hs256_sign(header, payload, _jwt_secret())
    return f"{header}.{payload}.{sig}"


def validate_jwt(token: str) -> Optional[dict]:
    """
    Validate a JWT token. Returns the payload dict or None if invalid/expired.
    """
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        header_b64, payload_b64, sig = parts
        expected_sig = _hs256_sign(header_b64, payload_b64, _jwt_secret())
        if not hmac.compare_digest(sig, expected_sig):
            return None
        payload = _json.loads(_b64url_decode(payload_b64))
        if payload.get("exp", 0) < int(utcnow().timestamp()):
            return None
        return payload
    except Exception as exc:
        logger.debug("JWT validation failed: %s", exc)
        return None


# ── API Key generation & verification ─────────────────────────────────────────

_KEY_ALPHABET = string.ascii_letters + string.digits
_KEY_LENGTH   = 40   # chars after prefix
_KEY_PREFIX   = "sk-"


def generate_api_key() -> tuple:
    """
    Generate a raw API key and its prefix.
    Format: sk-<40 random alphanumeric chars>
    Returns (raw_key, prefix) where prefix = first 8 chars (including sk-).
    """
    body = "".join(secrets.choice(_KEY_ALPHABET) for _ in range(_KEY_LENGTH))
    raw_key = f"{_KEY_PREFIX}{body}"
    prefix = raw_key[:8]
    return raw_key, prefix


def hash_api_key(raw_key: str) -> str:
    """
    Hash an API key using HMAC-SHA256 with the JWT secret as the HMAC key.
    Faster than Argon2 for high-frequency verification while still being
    secret-dependent (not reversible without the server secret).
    """
    return hmac.new(
        _jwt_secret().encode(),
        raw_key.encode(),
        hashlib.sha256,
    ).hexdigest()


def verify_api_key(raw_key: str, stored_hash: str) -> bool:
    """Constant-time comparison of raw key against stored hash."""
    expected = hash_api_key(raw_key)
    return hmac.compare_digest(expected, stored_hash)


# ── Database operations ───────────────────────────────────────────────────────

def resolve_user_from_api_key(db: Session, raw_key: str):
    """
    Look up a User by a raw API key string.
    Updates last_used_at on successful match.
    Returns User ORM object or None.
    """
    if not raw_key or not raw_key.startswith(_KEY_PREFIX):
        return None

    prefix = raw_key[:8]

    # Load candidates by prefix (fast index lookup)
    from sqlalchemy import text
    rows = db.execute(text(
        "SELECT id, key_hash, user_id, expires_at, is_active "
        "FROM api_keys "
        "WHERE prefix = :prefix AND is_active = true"
    ), {"prefix": prefix}).fetchall()

    for row in rows:
        key_id, key_hash, user_id, expires_at, is_active = row
        # Check expiry
        if expires_at and expires_at < utcnow():
            continue
        # Constant-time hash comparison
        if not verify_api_key(raw_key, key_hash):
            legacy = hmac.new(_legacy_secret().encode(), raw_key.encode(), hashlib.sha256).hexdigest()
            if os.environ.get("STRADA_JWT_SECRET") or not hmac.compare_digest(legacy, key_hash):
                continue
            # Key created under the old public fallback secret: re-hash it with the real one.
            try:
                db.execute(text("UPDATE api_keys SET key_hash = :h WHERE id = :id"),
                           {"h": hash_api_key(raw_key), "id": key_id})
                db.commit()
            except Exception:
                db.rollback()
        # Update last_used_at
        try:
            db.execute(text(
                "UPDATE api_keys SET last_used_at = :now WHERE id = :id"
            ), {"now": utcnow(), "id": key_id})
            db.commit()
        except Exception:
            db.rollback()

        from core.models import User
        return db.query(User).filter(User.id == user_id, User.active == True).first()

    return None


def create_api_key(db: Session, user_id: int, name: str,
                   expires_at: Optional[datetime] = None) -> tuple:
    """
    Create a new API key for a user.
    Returns (api_key_row_dict, raw_key). The raw key is shown only once.
    """
    from sqlalchemy import text
    raw_key, prefix = generate_api_key()
    key_hash = hash_api_key(raw_key)

    result = db.execute(text("""
        INSERT INTO api_keys (user_id, name, prefix, key_hash, expires_at)
        VALUES (:user_id, :name, :prefix, :key_hash, :expires_at)
        RETURNING id, created_at
    """), {
        "user_id":    user_id,
        "name":       name[:100],
        "prefix":     prefix,
        "key_hash":   key_hash,
        "expires_at": expires_at,
    }).fetchone()
    db.commit()

    return {
        "id":         result[0],
        "user_id":    user_id,
        "name":       name,
        "prefix":     prefix,
        "created_at": result[1],
        "expires_at": expires_at,
        "is_active":  True,
    }, raw_key


def list_api_keys(db: Session, user_id: int) -> list:
    """Return all API keys for a user (no key_hash exposed)."""
    from sqlalchemy import text
    rows = db.execute(text("""
        SELECT id, name, prefix, created_at, last_used_at, expires_at, is_active
        FROM api_keys
        WHERE user_id = :user_id
        ORDER BY created_at DESC
    """), {"user_id": user_id}).fetchall()
    return [
        {
            "id":           r[0],
            "name":         r[1],
            "prefix":       r[2],
            "created_at":   r[3],
            "last_used_at": r[4],
            "expires_at":   r[5],
            "is_active":    r[6],
        }
        for r in rows
    ]


def revoke_api_key(db: Session, key_id: int, user_id: int) -> bool:
    """
    Soft-revoke an API key (sets is_active=False).
    Only the owning user (or admin) should call this.
    Returns True if a row was updated.
    """
    from sqlalchemy import text
    result = db.execute(text("""
        UPDATE api_keys SET is_active = false
        WHERE id = :key_id AND user_id = :user_id
    """), {"key_id": key_id, "user_id": user_id})
    db.commit()
    return result.rowcount > 0
