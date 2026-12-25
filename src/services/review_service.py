"""Review service — orchestrates static analysis + AI for comprehensive reviews.

Dual-provider: supports both Google Gemini and OpenAI.
Static analysis runs first (free), AI fills the gaps.
"""

import asyncio
import json
import logging
import re
from datetime import datetime
from typing import NamedTuple, Optional

from config import settings
from src.core.static_analyzer import run_static_checks, detect_language, calculate_score
from src.core.diff_analyzer import analyze_diff
from src.core.prompts import SYSTEM_PROMPT, CODE_REVIEW_PROMPT, DIFF_REVIEW_PROMPT
from src.models.schemas import (
    CodeReviewRequest, CodeReviewResponse,
    DiffReviewRequest, DiffReviewResponse,
    ReviewFinding, Severity, Language,
)

logger = logging.getLogger(__name__)

# How much of the input is sent to the AI, to bound token cost
MAX_CODE_CHARS = 10_000
MAX_DIFF_CHARS = 15_000

# Includes the reasoning tokens that current models spend before answering
MAX_OUTPUT_TOKENS = 16_000


class AIReview(NamedTuple):
    """Outcome of the AI pass. `note` says why it is missing or partial."""
    findings: list[ReviewFinding]
    note: Optional[str] = None


class AINotConfigured(ValueError):
    """No API key is set for any provider."""


async def review_code(request: CodeReviewRequest) -> CodeReviewResponse:
    """Full code review: static analysis + AI."""
    # Detect language
    lang = request.language
    if lang == Language.AUTO:
        lang = detect_language(request.code, request.filename)

    lines = request.code.split("\n")

    # Static analysis first (free, instant)
    static_findings = run_static_checks(request.code, lang)

    # AI review for deeper issues
    ai_findings, ai_note = await _ai_review(
        code=request.code,
        language=lang.value,
        static_findings=static_findings,
        context=request.context,
        focus_areas=request.focus_areas,
    )

    all_findings = static_findings + ai_findings
    # Sort by severity
    severity_order = {Severity.CRITICAL: 0, Severity.HIGH: 1, Severity.MEDIUM: 2, Severity.LOW: 3, Severity.INFO: 4}
    all_findings.sort(key=lambda f: severity_order.get(f.severity, 5))

    score = calculate_score(all_findings)

    # Metrics
    metrics = {
        "static_findings": len(static_findings),
        "ai_findings": len(ai_findings),
        "total_findings": len(all_findings),
        "critical_count": sum(1 for f in all_findings if f.severity == Severity.CRITICAL),
        "high_count": sum(1 for f in all_findings if f.severity == Severity.HIGH),
        "medium_count": sum(1 for f in all_findings if f.severity == Severity.MEDIUM),
        "low_count": sum(1 for f in all_findings if f.severity == Severity.LOW),
        "language": lang.value,
    }

    summary = _generate_summary(all_findings, score, lang.value, len(lines))
    if ai_note:
        summary += f" {ai_note}"

    return CodeReviewResponse(
        findings=all_findings,
        summary=summary,
        score=score,
        metrics=metrics,
        reviewed_at=datetime.now(),
        language_detected=lang.value,
        lines_reviewed=len(lines),
        ai_reviewed=ai_note is None,
        ai_note=ai_note,
    )


async def review_diff(request: DiffReviewRequest) -> DiffReviewResponse:
    """Review a git diff / PR."""
    static = analyze_diff(request.diff)
    files_reviewed = static.files_changed
    additions, deletions = static.total_additions, static.total_deletions
    if not static.files:
        # Bare +/- lines without file headers: nothing to analyze, only count
        lines = request.diff.split("\n")
        additions = sum(line.startswith("+") for line in lines)
        deletions = sum(line.startswith("-") for line in lines)

    ai_findings, ai_note = await _ai_diff_review(
        diff=request.diff,
        pr_title=request.pr_title,
        pr_description=request.pr_description,
    )

    findings = static.findings + ai_findings
    has_critical = any(f.severity == Severity.CRITICAL for f in findings)
    has_high = any(f.severity == Severity.HIGH for f in findings)
    # Minor static findings are too common to hold up a merge by number alone
    notable = len(ai_findings) + sum(
        f.severity == Severity.MEDIUM for f in static.findings
    )

    if has_critical:
        approve = False
        reason = "Critical issues found — must be fixed before merging."
        risk = Severity.CRITICAL
    elif has_high:
        approve = False
        reason = "High-severity issues found — recommend fixes before merging."
        risk = Severity.HIGH
    elif notable > 5:
        approve = False
        reason = "Multiple issues found — consider addressing before merge."
        risk = Severity.MEDIUM
    else:
        approve = True
        reason = "No blocking issues found. Minor suggestions provided."
        risk = Severity.LOW
        if ai_note:
            reason = f"Static checks found nothing blocking, but the AI review is incomplete. {ai_note}"

    summary = f"Reviewed {files_reviewed} file(s), {additions} additions, {deletions} deletions. " \
              f"Found {len(findings)} issue(s)."
    if ai_note:
        summary += f" {ai_note}"

    return DiffReviewResponse(
        findings=findings,
        summary=summary,
        approve=approve,
        approval_reason=reason,
        risk_level=risk,
        files_reviewed=files_reviewed,
        additions_reviewed=additions,
        deletions_reviewed=deletions,
        ai_reviewed=ai_note is None,
        ai_note=ai_note,
    )


async def _ai_review(
    code: str,
    language: str,
    static_findings: list[ReviewFinding],
    context: Optional[str] = None,
    focus_areas: Optional[list[str]] = None,
) -> AIReview:
    """Get AI-powered findings beyond static analysis."""
    static_text = "\n".join(
        f"- [{f.severity.value}] Line {f.line}: {f.title}" for f in static_findings
    ) if static_findings else "None detected."

    context_section = f"Context: {context}" if context else ""
    focus = ", ".join(focus_areas) if focus_areas else "security, correctness, performance, maintainability"

    prompt = CODE_REVIEW_PROMPT.format(
        language=language,
        code=code[:MAX_CODE_CHARS],
        context_section=context_section,
        static_findings=static_text,
        focus_areas=focus,
    )

    return await _run_ai(prompt, len(code), MAX_CODE_CHARS)


async def _ai_diff_review(
    diff: str,
    pr_title: Optional[str] = None,
    pr_description: Optional[str] = None,
) -> AIReview:
    """AI review of a diff."""
    desc_section = f"PR Description: {pr_description}" if pr_description else ""

    prompt = DIFF_REVIEW_PROMPT.format(
        pr_title=pr_title or "Untitled PR",
        pr_description_section=desc_section,
        diff=diff[:MAX_DIFF_CHARS],
    )

    return await _run_ai(prompt, len(diff), MAX_DIFF_CHARS)


async def _run_ai(prompt: str, input_chars: int, max_chars: int) -> AIReview:
    """Call the AI and explain any reason its review is missing or partial.

    A failed review must never look like a clean one, so every path that
    didn't cover the whole input returns a note for the caller to show.
    """
    timeout = settings.ai_timeout_seconds
    try:
        reply = await asyncio.wait_for(_call_ai(prompt), timeout)
        findings = _parse_ai_reply(reply)
    except AINotConfigured:
        return AIReview([], "AI review did not run: no API key is configured.")
    except asyncio.TimeoutError:
        logger.error("AI review timed out after %gs", timeout)
        return AIReview([], f"AI review timed out after {timeout:g} seconds.")
    except Exception as e:
        logger.error(f"AI review failed: {type(e).__name__}: {e}")
        return AIReview([], "AI review failed; see the server logs.")

    if findings is None:
        logger.error("AI reply was not in the expected format (%d characters)", len(reply or ""))
        return AIReview([], "AI review failed: the reply could not be read.")
    if input_chars > max_chars:
        return AIReview(findings, (
            f"AI review covered only the first {max_chars:,} of {input_chars:,} characters."
        ))
    return AIReview(findings)


async def _call_ai(prompt: str) -> str:
    """Call the configured AI provider."""
    if settings.default_provider == "gemini" and settings.gemini_api_key:
        return await _call_gemini(prompt)
    elif settings.openai_api_key:
        return await _call_openai(prompt)
    elif settings.gemini_api_key:
        return await _call_gemini(prompt)
    else:
        raise AINotConfigured("No AI provider configured — set GEMINI_API_KEY or OPENAI_API_KEY")


async def _call_gemini(prompt: str) -> str:
    """Call Google Gemini API."""
    from google import genai
    from google.genai import types

    client = genai.Client(
        api_key=settings.gemini_api_key,
        vertexai=False,  # Else an environment variable can send code elsewhere
        http_options=types.HttpOptions(
            # Off by default; an overloaded model is worth another try
            retry_options=types.HttpRetryOptions(attempts=5, http_status_codes=[503]),
        ),
    )
    async with client.aio as session:
        response = await session.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                temperature=0.2,
                max_output_tokens=MAX_OUTPUT_TOKENS,
            ),
        )
    return response.text


async def _call_openai(prompt: str) -> str:
    """Call OpenAI API."""
    from openai import AsyncOpenAI
    client = AsyncOpenAI(api_key=settings.openai_api_key)
    response = await client.chat.completions.create(
        model="gpt-5-mini",
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        # GPT-5 models reject max_tokens and any non-default temperature
        max_completion_tokens=MAX_OUTPUT_TOKENS,
    )
    return response.choices[0].message.content


def _parse_ai_findings(text: str) -> list[ReviewFinding]:
    """Parse an AI reply into findings; unreadable replies give none."""
    return _parse_ai_reply(text) or []


def _parse_ai_reply(text: Optional[str]) -> Optional[list[ReviewFinding]]:
    """Parse an AI reply, telling "no findings" ([]) from "unreadable" (None).

    The prompt asks for JSON. Numbered or headed lists of findings are still
    accepted from models that ignore that.
    """
    if not text or not text.strip():
        return None
    start = re.search(r'\{\s*"findings"\s*:', text)
    if start:
        try:
            data, _ = json.JSONDecoder().raw_decode(text, start.start())
        except ValueError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("findings"), list):
            items = data["findings"]
            findings = [f for f in map(_finding_from_json, items) if f]
            return findings[:20] if findings or not items else None
    return _parse_prose_findings(text) or None


def _finding_from_json(item: object) -> Optional[ReviewFinding]:
    """Build a finding from one JSON item, tolerating wrong or missing fields."""
    if not isinstance(item, dict):
        return None

    def text(key: str, limit: int) -> str:
        value = item.get(key)
        return str(value).strip()[:limit] if value is not None else ""

    description = text("description", 2000)
    title = text("title", 200) or description[:100]
    if not title:
        return None
    try:
        severity = Severity(text("severity", 20).lower())
    except ValueError:
        severity = Severity.MEDIUM
    line = text("line", 10)
    return ReviewFinding(
        severity=severity,
        category=text("category", 50).lower() or "general",
        file=text("file", 500) or None,
        line=int(line) if re.fullmatch(r"[1-9][0-9]*", line) else None,
        title=title,
        description=description or title,
        suggestion=text("suggestion", 2000) or "See description.",
    )


def _parse_prose_findings(text: str) -> list[ReviewFinding]:
    """Read findings from a numbered, headed or bold list."""
    findings = []
    marker = r'(?:\d+\.|#{1,3}\s|\*\*(?:Finding|Issue))'

    for section in re.split(rf'\n(?={marker})', text):
        section = section.strip()
        # Skip introductions and remarks such as "No critical issues found"
        if len(section) < 20 or not re.match(marker, section):
            continue

        severity = Severity.MEDIUM
        stated = re.search(
            r'(?i)(?<!no )\b(critical|high|medium|low|info)\b', section[:100]
        )
        if stated:
            severity = Severity(stated.group(1).lower())

        category = "general"
        for cat in ["security", "performance", "logic", "maintainability", "style"]:
            if cat in section.lower():
                category = cat
                break

        line_match = re.search(r'[Ll]ine\s*(\d+)', section)
        title = re.sub(r'^[\d.#*\-\s]+', '', section.split("\n")[0])[:100].strip()

        if len(title) > 5:
            findings.append(ReviewFinding(
                severity=severity,
                category=category,
                line=int(line_match.group(1)) if line_match else None,
                title=title,
                description=section[:500],
                suggestion="See description for recommended fix.",
            ))

    return findings[:20]  # Cap at 20 AI findings


def _generate_summary(findings: list[ReviewFinding], score: int, language: str, lines: int) -> str:
    """Generate a human-readable summary."""
    critical = sum(1 for f in findings if f.severity == Severity.CRITICAL)
    high = sum(1 for f in findings if f.severity == Severity.HIGH)

    if score >= 90:
        verdict = "Excellent code quality."
    elif score >= 70:
        verdict = "Good code with some issues to address."
    elif score >= 50:
        verdict = "Significant issues found — needs attention before production."
    else:
        verdict = "Major issues detected — not production-ready."

    parts = [
        f"Reviewed {lines} lines of {language}. Quality score: {score}/100. {verdict}",
        f"Found {len(findings)} total issue(s)",
    ]
    if critical:
        parts.append(f"including {critical} CRITICAL")
    if high:
        parts.append(f"and {high} HIGH severity")

    return ". ".join(parts) + "."
