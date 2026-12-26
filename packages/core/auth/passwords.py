"""
Password hashing and verification.

Uses argon2-cffi (Argon2id) — the OWASP-recommended algorithm for password
hashing as of 2024. New hashes are prefixed with "$argon2id$".

Backward compatibility: hashes produced by the legacy SHA-256 scheme
(format "salt$hexdigest") are still verified transparently so that
existing user accounts continue to work. They will NOT be auto-upgraded
on login; an explicit password change will produce an argon2 hash.

Dependency: argon2-cffi (pip install argon2-cffi)
"""

import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error

# OWASP-recommended parameters (time_cost=2, memory_cost=65536, parallelism=1)
_ph = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=1)


def hash_password(password: str) -> str:
    """
    Hash a password using Argon2id.

    Returns an argon2 PHC string (starts with '$argon2id$').
    """
    return _ph.hash(password)


def verify_password(password: str, stored_hash: str) -> bool:
    """
    Verify a password against a stored hash.

    Supports both:
    - Argon2id hashes  (prefix '$argon2id$') — new format
    - Legacy SHA-256   (format 'salt$hexdigest') — backward compat only
    """
    if stored_hash.startswith("$argon2"):
        try:
            return _ph.verify(stored_hash, password)
        except Argon2Error:
            # Covers VerifyMismatchError, VerificationError, InvalidHash(Error)
            # across all argon2-cffi versions (pre-21.3 and post)
            return False

    # ── Legacy SHA-256 fallback (read-only, no auto-upgrade) ──
    if "$" not in stored_hash:
        return False
    salt, expected_hash = stored_hash.split("$", 1)
    actual_hash = hashlib.sha256(f"{salt}:{password}".encode()).hexdigest()
    return secrets.compare_digest(actual_hash, expected_hash)


def needs_rehash(stored_hash: str) -> bool:
    """
    Return True if the stored hash should be upgraded to the current algorithm.

    Call this after a successful login and re-hash if True.
    """
    return not stored_hash.startswith("$argon2")
