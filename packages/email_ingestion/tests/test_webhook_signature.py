"""With a secret configured, only a signed message enters (25 December 2026): leaving the signature out was a way in."""
import asyncio
import hashlib
import hmac
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from packages.email_ingestion.api import v1

URL = "/api/v1/projects/1/email-ingestion/webhook/tok"


def _post(form: dict, secret="s3cret"):
    async def read_form():
        return form
    cfg = SimpleNamespace(webhook_secret=secret)
    with patch.object(v1.config_service, "get_system_config", return_value=cfg), \
         patch.object(v1.config_service, "get_project_config", return_value=SimpleNamespace(webhook_url=URL)), \
         patch.object(v1.config_service, "is_project_enabled", return_value=True), \
         patch.object(v1.ingestion_service, "process_raw_email", return_value=SimpleNamespace(id=7, status="stored")):
        return asyncio.run(v1.api_inbound_webhook(SimpleNamespace(form=read_form), project_id=1, token="tok", db=None))


def _signed(secret="s3cret"):
    sig = hmac.new(secret.encode(), b"1700000000abc", hashlib.sha256).hexdigest()
    return {"timestamp": "1700000000", "token": "abc", "signature": sig, "subject": "Hello"}


@pytest.mark.parametrize("drop", [("signature",), ("timestamp",), ("token",), ("timestamp", "token", "signature")])
def test_incomplete_signature_is_refused(drop):
    with pytest.raises(HTTPException) as e:
        _post({k: v for k, v in _signed().items() if k not in drop})
    assert e.value.status_code == 403


def test_wrong_signature_is_refused_and_right_one_accepted():
    with pytest.raises(HTTPException):
        _post(_signed("other"))
    assert _post(_signed())["log_id"] == 7


def test_without_secret_the_token_alone_is_enough():
    assert _post({"subject": "Hello"}, secret=None)["ok"] is True


def test_the_tab_is_hidden_unless_already_chosen():
    import pathlib
    page = (pathlib.Path(v1.__file__).resolve().parents[3] / "web/templates/auth/settings.html").read_text(encoding="utf-8")
    line = next(ln for ln in page.splitlines() if 'eiTab",["webhook"' in ln)
    assert line.strip().startswith("{% if ct == 'webhook' %}")
