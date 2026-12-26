"""
packages/notifications/tests/test_notifications_smoke.py
=========================================================
Smoke tests for the notifications package (email digest + webhooks).
Validates import structure and key function signatures without network calls.
"""


def test_email_digest_service_importable():
    from packages.notifications.services.email_digest_service import send_digests
    assert callable(send_digests)


def test_webhook_service_importable():
    from packages.notifications.services.webhook_service import dispatch_event, _deliver
    assert callable(dispatch_event)
    assert callable(_deliver)


def test_scheduler_importable():
    from packages.notifications.services.email_digest_scheduler import (
        start_scheduler,
    )
    assert callable(start_scheduler)


def test_hmac_signature_format():
    """Webhook HMAC-SHA256 signature must match the service's _sign output."""
    from packages.notifications.services.webhook_service import _sign
    sig = _sign("test_secret", b'{"event": "test"}')
    assert sig.startswith("sha256=")
    assert len(sig) == 71  # sha256= (7) + 64 hex chars
