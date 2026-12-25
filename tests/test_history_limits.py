"""History stays bounded, and /history reports what it holds correctly."""

import pytest
from fastapi.testclient import TestClient

from main import app
from src.services.history_service import MAX_RECORDS, ReviewHistoryStore, history_store


@pytest.fixture
def client():
    history_store.clear()
    yield TestClient(app)
    history_store.clear()


def _log(store, review_type="code", language="python", **extra):
    return store.log_review(
        review_type=review_type, language=language, score=80, finding_count=0,
        findings_by_severity={}, categories=[], lines_reviewed=1, **extra,
    )


def test_oldest_records_are_dropped_at_the_cap():
    store = ReviewHistoryStore()
    for _ in range(MAX_RECORDS + 5):
        _log(store)
    assert store.count == MAX_RECORDS
    records = store.get_history(limit=MAX_RECORDS)
    assert (records[0].id, records[-1].id) == (f"rev-{MAX_RECORDS + 5:06d}", "rev-000006")
    analytics = store.get_analytics()
    assert analytics.total_reviews == MAX_RECORDS
    assert analytics.recent_reviews[0].id == records[0].id


def test_long_filenames_are_not_kept_whole():
    record = _log(ReviewHistoryStore(), filename="a" * 1_000_000)
    assert len(record.filename) == 500


def test_total_counts_only_matching_records(client):
    for review_type, language in [
        ("code", "python"), ("code", "python"), ("code", "go"), ("diff", "python"),
    ]:
        _log(history_store, review_type, language)
    for query, total in [
        ("", 4), ("review_type=code", 3), ("language=python", 3),
        ("review_type=code&language=python", 2), ("review_type=code&limit=1&offset=1", 3),
        ("language=rust", 0),
    ]:
        assert client.get(f"/api/v1/history?{query}").json()["total"] == total, query


@pytest.mark.parametrize("query", [
    "limit=-1", "limit=0", f"limit={MAX_RECORDS + 1}", "limit=x", "offset=-1",
])
def test_bad_paging_is_rejected(client, query):
    assert client.get(f"/api/v1/history?{query}").status_code == 422


def test_paging_bounds_are_accepted(client):
    _log(history_store)
    assert len(client.get(f"/api/v1/history?limit={MAX_RECORDS}").json()["records"]) == 1
    past_the_end = client.get("/api/v1/history?offset=" + "9" * 30)
    assert past_the_end.status_code == 200
    assert past_the_end.json()["records"] == []


def test_inline_reviews_are_logged(client):
    reply = client.post("/api/v1/review/inline", json={
        "code": "x = eval(data)\n", "filename": "a.py",
    }).json()
    history = client.get("/api/v1/history?review_type=inline").json()
    assert history["total"] == 1
    record = history["records"][0]
    assert record["language"] == "python"
    assert record["filename"] == "a.py"
    assert record["score"] == reply["score"]
    assert record["finding_count"] == reply["total_comments"]
    assert record["findings_by_severity"] == reply["summary"]["by_severity"]
    assert "security" in record["categories"]
    assert record["lines_reviewed"] == 2
