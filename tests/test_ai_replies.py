"""AI pass: provider requests, reply parsing, and failures being visible."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import AsyncMock, patch

import pytest

from src.models.schemas import CodeReviewRequest, DiffReviewRequest, Severity
from src.services import review_service
from src.services.review_service import (
    MAX_CODE_CHARS,
    MAX_DIFF_CHARS,
    _parse_ai_reply,
    review_code,
    review_diff,
)

DIFF = "--- a/a.py\n+++ b/a.py\n@@ -1 +1,2 @@\n x = 1\n+{}\n"
CLEAN = '{"findings": []}'


def _reply(text):
    return patch.object(review_service, "_call_ai", AsyncMock(return_value=text))


def _settings(**values):
    defaults = {"gemini_api_key": "", "openai_api_key": "", "default_provider": "gemini"}
    return patch.multiple(review_service.settings, **{**defaults, **values})


# ── Parsing ────────────────────────────────────────────────────────

FINDING = {
    "severity": "HIGH", "category": "Security", "file": "a.py", "line": 7,
    "title": "Injection", "description": "Bad query", "suggestion": "Bind it",
}


@pytest.mark.parametrize("wrap", ["{}", "```json\n{}\n```", "Here you go:\n\n{}\n\nDone."])
def test_json_reply(wrap):
    findings = _parse_ai_reply(wrap.replace("{}", json.dumps({"findings": [FINDING]})))
    assert [f.model_dump(exclude_none=True) for f in findings] == [
        {**FINDING, "severity": Severity.HIGH, "category": "security"}
    ]


def test_clean_reply_differs_from_unreadable_reply():
    assert _parse_ai_reply(CLEAN) == []
    truncated = '{"findings": [{"severity": "critical", "title": "SQL inj'
    for text in (None, "", "  ", "Sorry, I can't help with that.", truncated):
        assert _parse_ai_reply(text) is None


def test_odd_fields_are_tolerated():
    findings = _parse_ai_reply(json.dumps({"findings": [
        "nonsense", {}, {"title": "Kept", "severity": "blocker", "line": "12-14"},
        {"description": "Only a description", "line": -3},
    ]}))
    assert [(f.title, f.severity, f.line) for f in findings] == [
        ("Kept", Severity.MEDIUM, None), ("Only a description", Severity.MEDIUM, None),
    ]


def test_prose_remark_is_not_a_critical_finding():
    text = "No critical issues found. The code is clean and well structured."
    assert _parse_ai_reply(text) is None
    findings = _parse_ai_reply("## Summary\nNo critical issues, one low risk remark.")
    assert [f.severity for f in findings] == [Severity.LOW]


# ── A missing AI review is never presented as a clean one ──────────

@pytest.mark.asyncio
async def test_without_key_static_findings_still_block():
    with _settings():
        result = await review_diff(DiffReviewRequest(diff=DIFF.format("eval(data)")))
    assert result.approve is False
    assert [(f.file, f.line) for f in result.findings] == [("a.py", 2)]
    assert result.ai_reviewed is False
    assert "no API key" in result.ai_note


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome,expected", [
    (Exception("boom sk-secret"), "failed"), ("gibberish", "could not be read"),
])
async def test_failure_is_reported(outcome, expected):
    mock = AsyncMock(side_effect=[outcome, outcome])
    with patch.object(review_service, "_call_ai", mock):
        diff = await review_diff(DiffReviewRequest(diff=DIFF.format("y = 2")))
        code = await review_code(CodeReviewRequest(code="y = 2"))
    assert "AI review is incomplete" in diff.approval_reason
    for result in (diff, code):
        assert result.ai_reviewed is False
        assert expected in result.ai_note and expected in result.summary
        assert "sk-secret" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_slow_provider_times_out():
    async def hang(prompt):
        await asyncio.sleep(30)

    with _settings(ai_timeout_seconds=0.01), patch.object(review_service, "_call_ai", hang):
        result = await review_code(CodeReviewRequest(code="y = 2"))
    assert "timed out" in result.ai_note


@pytest.mark.asyncio
async def test_truncated_input_is_reported():
    with _reply(CLEAN):
        code = await review_code(CodeReviewRequest(code="y = 2\n" * MAX_CODE_CHARS))
        diff = await review_diff(DiffReviewRequest(diff=DIFF.format("#" * MAX_DIFF_CHARS)))
        whole = await review_code(CodeReviewRequest(code="y = 2"))
    assert "only the first 10,000 of 60,000" in code.ai_note
    assert "only the first 15,000" in diff.ai_note
    assert whole.ai_reviewed is True and whole.ai_note is None


# ── Providers ──────────────────────────────────────────────────────

class FakeOpenAI(BaseHTTPRequestHandler):
    """Local stand-in that enforces the parameter rules of GPT-5 models."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "max_tokens" in body or body.get("temperature", 1) != 1:
            status, reply = 400, {"error": {"message": "Unsupported parameter"}}
        else:
            status, reply = 200, {
                "id": "x", "object": "chat.completion", "created": 0, "model": body["model"],
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": CLEAN}}],
            }
        data = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.mark.asyncio
async def test_openai_request_is_valid_for_gpt5(monkeypatch):
    """GPT-5 models answer 400 to max_tokens or a non-default temperature."""
    server = HTTPServer(("127.0.0.1", 0), FakeOpenAI)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    try:
        with _settings(openai_api_key="test", default_provider="openai"):
            result = await review_code(CodeReviewRequest(code="y = 2"))
    finally:
        server.shutdown()
        server.server_close()
    assert result.ai_note is None
    assert result.ai_reviewed is True


@pytest.mark.asyncio
@pytest.mark.parametrize("preferred,key,used", [
    ("openai", "gemini_api_key", "_call_gemini"),
    ("gemini", "openai_api_key", "_call_openai"),
])
async def test_falls_back_to_the_provider_with_a_key(preferred, key, used):
    with _settings(default_provider=preferred, **{key: "test"}), \
            patch.object(review_service, used, AsyncMock(return_value=CLEAN)) as call:
        result = await review_code(CodeReviewRequest(code="y = 2"))
    call.assert_awaited_once()
    assert result.ai_reviewed is True
