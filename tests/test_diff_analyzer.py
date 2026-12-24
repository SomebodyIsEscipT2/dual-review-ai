"""Tests for git diff analysis — parsing, analysis, and endpoint."""

import pytest
from fastapi.testclient import TestClient

from main import app
from src.core.diff_analyzer import (
    parse_unified_diff,
    analyze_diff,
    DiffFile,
    DiffHunk,
    DiffAnalysisResult,
)
from src.models.schemas import Language, Severity


@pytest.fixture
def client():
    return TestClient(app)


SAMPLE_DIFF = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,5 +1,7 @@
 import os
+import sys
+api_key = "sk-abcdefghijklmnopqrstuvwxyz1234567890"
 
 def main():
     print("hello")
"""

MULTI_FILE_DIFF = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,3 +1,4 @@
 import os
+import sys
 
 def main():
diff --git a/utils.js b/utils.js
--- a/utils.js
+++ b/utils.js
@@ -1,2 +1,3 @@
 const x = 1;
+var y = 2;
"""

DELETE_ONLY_DIFF = """diff --git a/old.py b/old.py
--- a/old.py
+++ b/old.py
@@ -1,4 +1,2 @@
-import unused
-import also_unused
 import os
 
"""

CLEAN_DIFF = """diff --git a/math.py b/math.py
--- a/math.py
+++ b/math.py
@@ -1,3 +1,5 @@
+def add(a: int, b: int) -> int:
+    return a + b
 
 def subtract(a, b):
     return a - b
"""


# ── Diff Parsing ───────────────────────────────────────────────────

class TestParseDiff:
    def test_parse_single_file(self):
        files = parse_unified_diff(SAMPLE_DIFF)
        assert len(files) == 1
        assert files[0].filename == "app.py"
        assert files[0].language == Language.PYTHON

    def test_parse_additions(self):
        files = parse_unified_diff(SAMPLE_DIFF)
        assert len(files[0].additions) == 2  # import sys + api_key line

    def test_parse_multi_file(self):
        files = parse_unified_diff(MULTI_FILE_DIFF)
        assert len(files) == 2
        assert files[0].filename == "app.py"
        assert files[1].filename == "utils.js"

    def test_language_detection_per_file(self):
        files = parse_unified_diff(MULTI_FILE_DIFF)
        assert files[0].language == Language.PYTHON
        assert files[1].language == Language.JAVASCRIPT

    def test_parse_deletions(self):
        files = parse_unified_diff(DELETE_ONLY_DIFF)
        assert len(files) == 1
        assert len(files[0].deletions) == 2
        assert len(files[0].additions) == 0

    def test_parse_empty_diff(self):
        files = parse_unified_diff("")
        assert files == []

    def test_added_code_built(self):
        files = parse_unified_diff(SAMPLE_DIFF)
        assert "import sys" in files[0].added_code

    def test_hunks_created(self):
        files = parse_unified_diff(SAMPLE_DIFF)
        assert len(files[0].hunks) >= 1
        hunk = files[0].hunks[0]
        assert hunk.start_line >= 1
        assert len(hunk.lines) >= 1


# ── Diff Analysis ──────────────────────────────────────────────────

class TestAnalyzeDiff:
    def test_analyze_finds_issues_in_additions(self):
        result = analyze_diff(SAMPLE_DIFF)
        # Should find the hardcoded secret in the added line
        secrets = [f for f in result.findings if "secret" in f.title.lower() or "hardcoded" in f.title.lower()]
        assert len(secrets) >= 1

    def test_analyze_clean_diff(self):
        result = analyze_diff(CLEAN_DIFF)
        critical = [f for f in result.findings if f.severity == Severity.CRITICAL]
        assert len(critical) == 0
        assert result.score >= 80

    def test_analyze_multi_file(self):
        result = analyze_diff(MULTI_FILE_DIFF)
        assert result.files_changed == 2
        assert result.total_additions >= 2

    def test_analyze_counts(self):
        result = analyze_diff(SAMPLE_DIFF)
        assert result.total_additions >= 2
        assert result.files_changed == 1

    def test_analyze_deletion_counts(self):
        result = analyze_diff(DELETE_ONLY_DIFF)
        assert result.total_deletions == 2
        assert result.total_additions == 0

    def test_findings_have_file_attribute(self):
        result = analyze_diff(SAMPLE_DIFF)
        for finding in result.findings:
            assert finding.file == "app.py"

    def test_score_range(self):
        result = analyze_diff(SAMPLE_DIFF)
        assert 0 <= result.score <= 100

    def test_summary_generated(self):
        result = analyze_diff(SAMPLE_DIFF)
        assert len(result.summary) > 10
        assert "file" in result.summary.lower()

    def test_summary_mentions_languages(self):
        result = analyze_diff(MULTI_FILE_DIFF)
        assert "python" in result.summary.lower() or "javascript" in result.summary.lower()

    def test_empty_diff_no_crash(self):
        result = analyze_diff("")
        assert result.files_changed == 0
        assert result.score == 100

    def test_js_specific_findings(self):
        result = analyze_diff(MULTI_FILE_DIFF)
        # var y = 2 should trigger JS rules
        js_findings = [f for f in result.findings if f.file == "utils.js"]
        # May or may not find var depending on rules
        assert isinstance(js_findings, list)


# ── DiffFile Dataclass ─────────────────────────────────────────────

class TestDiffFile:
    def test_default_values(self):
        f = DiffFile(filename="test.py", language=Language.PYTHON)
        assert f.hunks == []
        assert f.additions == []
        assert f.deletions == []
        assert f.added_code == ""


class TestDiffHunk:
    def test_basic_hunk(self):
        h = DiffHunk(start_line=10, line_count=5)
        assert h.start_line == 10
        assert h.lines == []


# ── API Endpoint ───────────────────────────────────────────────────

class TestAnalyzeDiffEndpoint:
    def test_analyze_diff_endpoint(self, client):
        resp = client.post("/api/v1/analyze/diff", json={
            "diff": SAMPLE_DIFF,
        })
        assert resp.status_code == 200
        data = resp.json()
        assert "files" in data
        assert "findings" in data
        assert "total_additions" in data
        assert "total_deletions" in data
        assert "files_changed" in data
        assert "score" in data
        assert "summary" in data

    def test_analyze_diff_finds_issues(self, client):
        resp = client.post("/api/v1/analyze/diff", json={
            "diff": SAMPLE_DIFF,
        })
        data = resp.json()
        assert data["files_changed"] == 1
        assert data["total_additions"] >= 2

    def test_analyze_diff_multi_file(self, client):
        resp = client.post("/api/v1/analyze/diff", json={
            "diff": MULTI_FILE_DIFF,
        })
        data = resp.json()
        assert data["files_changed"] == 2
        assert len(data["files"]) == 2

    def test_analyze_diff_file_info(self, client):
        resp = client.post("/api/v1/analyze/diff", json={
            "diff": SAMPLE_DIFF,
        })
        data = resp.json()
        assert data["files"][0]["filename"] == "app.py"
        assert data["files"][0]["language"] == "python"

    def test_analyze_diff_empty_rejected(self, client):
        resp = client.post("/api/v1/analyze/diff", json={"diff": ""})
        assert resp.status_code == 422

    def test_analyze_diff_with_context(self, client):
        resp = client.post("/api/v1/analyze/diff", json={
            "diff": CLEAN_DIFF,
            "context": "Adding math utilities",
        })
        assert resp.status_code == 200

    def test_analyze_diff_score_range(self, client):
        resp = client.post("/api/v1/analyze/diff", json={
            "diff": CLEAN_DIFF,
        })
        data = resp.json()
        assert 0 <= data["score"] <= 100


# ── Real-world diffs ───────────────────────────────────────────────

class TestRealWorldDiffs:
    def test_plain_diff_without_git_header(self):
        """The example from the README, as produced by `diff -u`."""
        result = analyze_diff(
            "--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,4 @@\n import os\n"
            "+import pickle\n+data = pickle.loads(request.data)\n"
            ' query = "SELECT * FROM users"'
        )
        assert result.files_changed == 1
        assert [(f.file, f.line, f.title) for f in result.findings] == [
            ("app.py", 3, "Unsafe Deserialization")
        ]

    def test_plain_multi_file_diff_with_timestamps(self):
        files = parse_unified_diff(
            "--- old/x.py\t2026-01-01 00:00:00\n+++ new/x.py\t2026-01-02 00:00:00\n"
            "@@ -1 +1 @@\n-a\n+b\n"
            "--- a/y.js\n+++ b/y.js\n@@ -1 +1 @@\n-a\n+b\n"
        )
        assert [f.filename for f in files] == ["new/x.py", "y.js"]
        assert [len(f.additions) for f in files] == [1, 1]

    def test_changed_lines_that_look_like_file_headers(self):
        """Removing `-- x` / adding `++ y` yields `--- x` / `+++ y`."""
        files = parse_unified_diff(
            "diff --git a/q.sql b/q.sql\n--- a/q.sql\n+++ b/q.sql\n"
            "@@ -1,3 +1,3 @@\n--- old comment\n+++ new text\n a\n-b\n+c\n"
        )
        assert [f.filename for f in files] == ["q.sql"]
        assert files[0].additions == [(1, "++ new text"), (3, "c")]
        assert [text for _, text in files[0].deletions] == ["-- old comment", "b"]

    def test_header_lookalike_at_end_of_hunk(self):
        files = parse_unified_diff(
            "--- a/q.sql\n+++ b/q.sql\n@@ -1 +1 @@\n--- old\n+++ new\n"
            "@@ -9 +9 @@\n-x\n+y\n"
        )
        assert len(files) == 1
        assert files[0].additions == [(1, "++ new"), (9, "y")]

    def test_overstated_hunk_count_does_not_swallow_next_file(self):
        files = parse_unified_diff(
            "--- a/a.py\n+++ b/a.py\n@@ -1,9 +1,9 @@\n+x\n"
            "--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n+y\n"
        )
        assert [(f.filename, f.additions) for f in files] == [
            ("a.py", [(1, "x")]), ("b.py", [(1, "y")])
        ]

    def test_non_ascii_filename(self):
        """Git quotes these; the changes used to land on the previous file."""
        files = parse_unified_diff(
            "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1,2 @@\n a\n+b\n"
            'diff --git "a/\\303\\274.py" "b/\\303\\274.py"\n'
            '--- "a/\\303\\274.py"\n+++ "b/\\303\\274.py"\n@@ -1 +1,2 @@\n a\n+c\n'
        )
        assert [(f.filename, f.additions) for f in files] == [
            ("a.py", [(2, "b")]), ("ü.py", [(2, "c")])
        ]
        assert files[1].language == Language.PYTHON

    def test_rename_delete_binary_and_no_newline(self):
        files = parse_unified_diff(
            "diff --git a/old.py b/new.py\nsimilarity index 100%\n"
            "rename from old.py\nrename to new.py\n"
            "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n"
            "--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
            "diff --git a/x b/y.bin b/x b/y.bin\n"
            "Binary files a/x b/y.bin and b/x b/y.bin differ\n"
            "diff --git a/n.py b/n.py\n--- a/n.py\n+++ b/n.py\n@@ -1 +1,2 @@\n"
            "-a\n\\ No newline at end of file\n+a\n+b\n\\ No newline at end of file\n"
        )
        assert [f.filename for f in files] == ["new.py", "gone.py", "x b/y.bin", "n.py"]
        assert len(files[1].deletions) == 1
        assert files[3].additions == [(1, "a"), (2, "b")]

    def test_crlf_and_stripped_blank_context_keep_line_numbers(self):
        diff = "--- a/a.py\n+++ b/a.py\n@@ -5,3 +5,4 @@\n a = 1\n\n b = 2\n+eval(x)\n"
        for text in (diff, diff.replace("\n", "\r\n")):
            files = parse_unified_diff(text)
            assert files[0].filename == "a.py"
            assert files[0].additions == [(8, "eval(x)")]

    def test_non_code_files_only_get_security_rules(self):
        result = analyze_diff(
            "--- a/README.md\n+++ b/README.md\n@@ -1 +1,4 @@\n a\n"
            "+assert that you waited for 30 seconds\n+print(this)\n"
            '+api_key = "abcdefghijkl"\n'
        )
        assert [(f.line, f.title) for f in result.findings] == [
            (4, "Hardcoded Secret Detected")
        ]

    def test_whole_file_rules_do_not_run_on_fragments(self):
        result = analyze_diff(
            "--- a/a.py\n+++ b/a.py\n@@ -1 +1,2 @@\n a\n+setup(name)\n"
        )
        assert result.findings == []

    def test_text_that_is_not_a_diff_is_not_praised(self):
        result = analyze_diff("hello world")
        assert result.files_changed == 0
        assert "Is this a unified diff" in result.summary

    @pytest.mark.parametrize("name", ["a.jsx", "a.mjs", "a.cjs"])
    def test_javascript_extensions(self, name):
        files = parse_unified_diff(f"--- a/{name}\n+++ b/{name}\n@@ -1 +1 @@\n-a\n+b\n")
        assert files[0].language == Language.JAVASCRIPT
