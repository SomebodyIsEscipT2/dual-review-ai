"""Defaults that matter when someone clones the repo and runs it."""

import hashlib
import hmac
import importlib
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import main
from config.settings import Settings, settings

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def client():
    return TestClient(main.app, raise_server_exceptions=False)


def test_example_env_contains_no_placeholder_credentials(monkeypatch):
    """Copied unedited, placeholders were used as real keys and a public secret."""
    for name in ("GEMINI_API_KEY", "OPENAI_API_KEY", "GITHUB_WEBHOOK_SECRET", "HOST"):
        monkeypatch.delenv(name, raising=False)
    loaded = Settings(_env_file=ROOT / ".env.example")
    assert not loaded.gemini_api_key
    assert not loaded.openai_api_key
    assert not loaded.github_webhook_secret
    assert loaded.host == "127.0.0.1"


def test_unrelated_variables_in_env_file_are_ignored(tmp_path, monkeypatch):
    monkeypatch.delenv("PORT", raising=False)
    env = tmp_path / ".env"
    env.write_text("SOMETHING_ELSE=1\nPORT=9001\n")
    assert Settings(_env_file=env).port == 9001


def test_other_websites_cannot_call_the_api_by_default(client):
    resp = client.get("/api/v1/history", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in resp.headers


def test_configured_origins_are_allowed():
    try:
        with patch.object(settings, "cors_origins", "https://a.example, https://b.example"):
            client = TestClient(importlib.reload(main).app)
        for origin, allowed in (("https://b.example", "https://b.example"), ("https://c.example", None)):
            resp = client.get("/api/v1/health", headers={"Origin": origin})
            assert resp.headers.get("access-control-allow-origin") == allowed
    finally:
        importlib.reload(main)


@pytest.mark.parametrize("body", [b"not json", b"[]", b"payload=%7B%7D", b"\xff"])
def test_signed_webhook_with_bad_body_is_a_client_error(client, body):
    signature = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    with patch.object(settings, "github_webhook_secret", "s3cret"):
        resp = client.post(
            "/api/v1/webhook/github", content=body,
            headers={"X-Hub-Signature-256": signature, "X-GitHub-Event": "pull_request"},
        )
    assert resp.status_code == 400


def test_webhook_with_non_ascii_signature_is_rejected(client):
    with patch.object(settings, "github_webhook_secret", "s3cret"):
        resp = client.post(
            "/api/v1/webhook/github", content=b"{}",
            headers={"X-Hub-Signature-256": "sha256=é".encode()},
        )
    assert resp.status_code == 401
