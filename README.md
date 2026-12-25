# 🔍 Dual Review AI

> Self-hosted AI code review: free static analysis plus an AI review pass on your own Gemini or OpenAI key.

[![Python 3.9+](https://img.shields.io/badge/python-3.9+-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-green.svg)](https://fastapi.tiangolo.com/)
[![CI](https://github.com/SomebodyIsEscipT2/dual-review-ai/actions/workflows/tests.yml/badge.svg)](https://github.com/SomebodyIsEscipT2/dual-review-ai/actions)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Give every change a careful second look.** Dual Review AI is a self-hosted review API that combines free static analysis with an AI review pass to help catch security flaws and logic bugs before they hit production.

## The Problem

Code reviews are inconsistent. Junior devs miss security flaws. Senior devs don't have time to review every PR. Static linters catch formatting issues but miss logic bugs, race conditions, and subtle vulnerabilities. Meanwhile, one missed SQL injection costs you months.

## The Solution

**Dual Review AI** combines free static analysis with an AI review pass to help catch what humans and linters miss. Call it from your CI pipeline, an editor, or a script: send code or a diff, get structured findings back. Static checks cost nothing; AI review runs on your own Gemini or OpenAI key.

### What It Does

- 🔍 **Static + AI Hybrid** — Static analysis catches the obvious stuff for free. AI handles nuanced logic, security, and architecture
- 🤖 **Dual AI Provider** — Choose Google Gemini or OpenAI as your review engine
- 🔒 **Security-First** — Static rules for hardcoded secrets, SQL built from values, eval/exec, unsafe deserialization and DOM XSS
- 🌐 **Multi-Language** — Specific rules for Python, JavaScript and TypeScript, basic checks for Go, Java, Rust and C++
- 📝 **Inline Comments** — Line-by-line comments from the static rules, with severity levels and suggestions
- 📊 **Git Diff Analysis** — Review only changed lines in a diff, focused and efficient
- 📈 **Review History & Analytics** — Track reviews, most common issues, languages analyzed (the latest 1,000, kept in memory and reset on restart)
- 🔗 **GitHub Webhook** — Verifies and acknowledges signed PR events. It does not fetch or review the PR yet; send the diff to `/review/diff` for that
- 📊 **Quality Scoring** — 0-100 score with severity breakdown

## Quick Start

```bash
git clone https://github.com/SomebodyIsEscipT2/dual-review-ai.git
cd dual-review-ai
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # optional: add GEMINI_API_KEY or OPENAI_API_KEY for AI review
python main.py
```

Server at `http://localhost:8000` — Interactive docs at `/docs`.

Static analysis works out of the box with **no API key**. Add a Gemini or OpenAI key to unlock full AI review.

### Security

The API has **no login**, so it listens on `127.0.0.1` only, in Docker too. Set `HOST=0.0.0.0` only behind a firewall or an authenticating proxy: anyone who can reach it can read your review history and spend your AI key. Browser access from other sites is off unless you list them in `CORS_ORIGINS`.

With an AI key set, submitted code is sent to that provider.

### Docker

```bash
docker compose up -d
```

## API Endpoints (11 Total)

### Code Review
| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/v1/review/code` | AI + static code review with quality score |
| `POST` | `/api/v1/review/inline` | Line-by-line static review comments (no AI cost) |
| `POST` | `/api/v1/review/diff` | AI + static review of a diff, with an approval recommendation |

### Static Analysis
| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/v1/analyze/static` | Free static analysis (no AI cost) |
| `POST` | `/api/v1/analyze/diff` | Analyze only changed lines in a unified diff |

### Languages
| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/v1/languages` | List supported languages and their rules |

### History & Analytics
| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/v1/history` | Code, diff and inline reviews, newest first. Filter by `review_type` and `language`, page with `limit` (1–1000) and `offset`; `total` counts the matches |
| `GET` | `/api/v1/analytics` | Aggregate stats over the stored history — top issues, languages, avg scores |
| `GET` | `/api/v1/stats` | Request counters since startup |

### Infrastructure
| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/v1/health` | Health check with version and AI provider |
| `POST` | `/api/v1/webhook/github` | Verifies and acknowledges GitHub PR events |

### Size limits

`code` can be up to 500,000 characters and `diff` up to 1,000,000; longer ones get a `422`. Any request body over 13 MB, the webhook's included, is refused with a `413` before it is read into memory. That leaves room for the longest diff however its JSON is escaped.

### When the AI review is incomplete

`/review/code` and `/review/diff` still answer with the static findings if the AI pass can't run. Check `ai_reviewed`: it is `true` only if the AI reviewed the whole input. Otherwise `ai_note` says why: no key, an error, a timeout, or input over the limit (the AI sees the first 10,000 characters of code or 15,000 of a diff; the static rules see all of it).

**`approve: true` with `ai_reviewed: false` means only that the static rules found nothing blocking.** A merge gate should require both to be `true`.

## Example: Static Analysis

```bash
curl -X POST http://localhost:8000/api/v1/analyze/static \
  -H "Content-Type: application/json" \
  -d '{
    "code": "import pickle\ndata = pickle.loads(user_input)\nquery = f\"SELECT * FROM users WHERE id = {user_id}\"",
    "language": "python"
  }'
```

Detects the unsafe deserialization on line 2 and the SQL injection on line 3.

## Example: Inline Review

```bash
curl -X POST http://localhost:8000/api/v1/review/inline \
  -H "Content-Type: application/json" \
  -d '{
    "code": "password = \"admin123\"\neval(user_input)",
    "language": "python"
  }'
```

Returns line-by-line comments with severity levels and suggestions.

## Example: Diff Analysis

```bash
curl -X POST http://localhost:8000/api/v1/analyze/diff \
  -H "Content-Type: application/json" \
  -d '{
    "diff": "--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,4 @@\n import os\n+import pickle\n+data = pickle.loads(request.data)\n query = \"SELECT * FROM users\""
  }'
```

Reports the unsafe `pickle.loads` at `app.py` line 3. Works with the output of `git diff` or `diff -u`.

## Architecture

```
dual-review-ai/
├── main.py                              # FastAPI server
├── config/
│   └── settings.py                      # Env-based configuration
├── src/
│   ├── api/
│   │   ├── body_limit.py                # Request size limit
│   │   └── routes.py                    # 11 API endpoints
│   ├── core/
│   │   ├── static_analyzer.py           # Pattern-based vulnerability detection
│   │   ├── inline_comments.py           # Line-by-line review engine
│   │   ├── language_rules.py            # Multi-language rule system
│   │   ├── diff_analyzer.py             # Git diff parsing & analysis
│   │   └── prompts.py                   # AI review prompt templates
│   ├── models/
│   │   └── schemas.py                   # Pydantic v2 schemas
│   └── services/
│       ├── review_service.py            # Review orchestration
│       └── history_service.py           # Review history & analytics
├── tests/
│   ├── test_static_analyzer.py
│   ├── test_static_accuracy.py
│   ├── test_inline_comments.py
│   ├── test_language_rules.py
│   ├── test_diff_analyzer.py
│   ├── test_history.py
│   ├── test_history_limits.py
│   ├── test_routes.py
│   ├── test_body_limit.py
│   ├── test_schemas.py
│   ├── test_review_service.py
│   ├── test_ai_replies.py
│   ├── test_deployment.py
│   └── test_prompts.py
├── .github/workflows/tests.yml          # CI/CD
├── Dockerfile                           # Multi-stage build
├── docker-compose.yml
├── requirements.txt
└── LICENSE
```

## Multi-Language Support

| Language | Static Analysis | AI Review | Rules |
|----------|:-:|:-:|---|
| Python | ✅ | ✅ | Security, style, imports, type hints |
| JavaScript | ✅ | ✅ | Security, equality, `var`, DOM issues |
| TypeScript | ✅ | ✅ | JS rules plus type safety |
| Go, Java, Rust, C++ | Basic | ✅ | Secrets, complexity; SQL injection for Java |

## Running Tests

```bash
python -m pytest tests/ -v
```

All tests run offline; no API keys needed.

## Use Cases

- **PR Review Automation** — Post each PR's diff to `/review/diff` from a CI job
- **Security Scanning** — Catch common vulnerabilities before they ship
- **Code Quality Gates** — Fail a CI job on the returned score or findings
- **Team Onboarding** — Consistent review standards for new developers
- **Diff-Focused Review** — Review only what changed, not the entire file

## License

MIT — see [LICENSE](LICENSE).

---

**Built by [VCorv](https://vcorv.com)** — a technology company building tools for the AI era.

