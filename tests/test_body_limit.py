"""Oversized request bodies are refused before they fill the memory."""

import asyncio
import importlib
import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import main
from config.settings import settings
from src.api.body_limit import MAX_BODY_BYTES
from src.models.schemas import MAX_DIFF_LENGTH

ROUTES = ["/api/v1/analyze/static", "/api/v1/webhook/github"]
CHUNK = b"a" * 1_000_000


def _post(path, headers=(), chunks=1000):
    """POST straight to the app; return (status, body bytes it took in)."""
    taken = 0
    sent = []

    async def receive():
        nonlocal taken
        taken += len(CHUNK)
        return {"type": "http.request", "body": CHUNK, "more_body": taken < chunks * len(CHUNK)}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80),
        "headers": [(b"content-type", b"application/json"), *headers],
    }
    with patch.object(settings, "github_webhook_secret", "s3cret"):
        asyncio.run(main.app(scope, receive, send))
    return sent[0]["status"], taken


@pytest.mark.parametrize("path", ROUTES)
def test_declared_oversize_is_refused_unread(path):
    length = str(MAX_BODY_BYTES + 1).encode()
    assert _post(path, [(b"content-length", length)]) == (413, 0)


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize("headers", [
    [], [(b"transfer-encoding", b"chunked")], [(b"content-length", b"10")],
    [(b"content-length", b"nonsense")],
])
def test_undeclared_oversize_is_cut_off_at_the_limit(path, headers):
    status, taken = _post(path, headers)
    assert status == 413
    assert taken <= MAX_BODY_BYTES + len(CHUNK)


def test_longest_diff_fits_however_it_is_escaped():
    body = json.dumps({"diff": "😀" * MAX_DIFF_LENGTH})  # 12 bytes per character
    assert len(body) > 12 * MAX_DIFF_LENGTH
    resp = TestClient(main.app).post(
        "/api/v1/analyze/diff", content=body, headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 200


def test_browsers_may_read_the_refusal():
    """Without CORS headers a browser reports a network error instead of the 413."""
    origin = "https://a.example"
    try:
        with patch.object(settings, "cors_origins", origin):
            client = TestClient(importlib.reload(main).app)
        resp = client.post(ROUTES[0], content=b"{}", headers={
            "Origin": origin, "Content-Length": str(MAX_BODY_BYTES + 1),
        })
        assert resp.status_code == 413
        assert resp.headers["access-control-allow-origin"] == origin
    finally:
        importlib.reload(main)
