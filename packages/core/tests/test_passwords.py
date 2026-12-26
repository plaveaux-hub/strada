"""Tests for packages.core.auth.passwords."""

import hashlib
import secrets

from packages.core.auth.passwords import hash_password, verify_password, needs_rehash


class TestHashPassword:
    def test_produces_argon2id_hash(self):
        result = hash_password("secret123")
        assert result.startswith("$argon2id$"), f"Expected argon2id prefix, got: {result[:20]}"

    def test_different_calls_produce_different_hashes(self):
        h1 = hash_password("same_password")
        h2 = hash_password("same_password")
        assert h1 != h2  # Different salts

    def test_empty_password(self):
        result = hash_password("")
        assert result.startswith("$argon2id$")


class TestVerifyPassword:
    def test_correct_password_returns_true(self):
        stored = hash_password("mypassword")
        assert verify_password("mypassword", stored) is True

    def test_wrong_password_returns_false(self):
        stored = hash_password("mypassword")
        assert verify_password("wrongpassword", stored) is False

    def test_empty_hash_returns_false(self):
        assert verify_password("anything", "") is False

    def test_malformed_hash_returns_false(self):
        assert verify_password("anything", "not-a-valid-hash") is False


class TestLegacySHA256BackwardCompat:
    """Existing SHA-256 hashes must still verify transparently."""

    def _make_legacy_hash(self, password: str) -> str:
        salt = secrets.token_hex(16)
        h = hashlib.sha256(f"{salt}:{password}".encode()).hexdigest()
        return f"{salt}${h}"

    def test_legacy_hash_verifies_correctly(self):
        legacy = self._make_legacy_hash("mypassword")
        assert verify_password("mypassword", legacy) is True

    def test_legacy_hash_wrong_password(self):
        legacy = self._make_legacy_hash("mypassword")
        assert verify_password("wrong", legacy) is False

    def test_legacy_missing_dollar_returns_false(self):
        assert verify_password("anything", "nodollarsignhere") is False


class TestNeedsRehash:
    def test_argon2_hash_does_not_need_rehash(self):
        h = hash_password("test")
        assert needs_rehash(h) is False

    def test_legacy_sha256_needs_rehash(self):
        salt = secrets.token_hex(16)
        legacy = f"{salt}${hashlib.sha256(f'{salt}:test'.encode()).hexdigest()}"
        assert needs_rehash(legacy) is True

    def test_empty_string_needs_rehash(self):
        assert needs_rehash("") is True
