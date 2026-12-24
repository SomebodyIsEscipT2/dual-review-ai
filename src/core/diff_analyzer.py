"""Git diff analysis — parses unified diffs and reviews only changed lines.

Extracts added/modified code from unified diff format, determines
language per file, and runs targeted analysis on just the changes.
This focuses review effort on what actually changed, reducing noise
from existing code.
"""

import re
from dataclasses import dataclass, field
from typing import Optional

from src.core.static_analyzer import (
    calculate_score,
    language_from_filename,
    run_security_checks,
    run_static_checks,
)
from src.models.schemas import Language, ReviewFinding, Severity


@dataclass
class DiffHunk:
    """A single hunk from a unified diff.

    Attributes:
        start_line: Starting line number in the new file.
        line_count: Number of lines in this hunk.
        lines: The actual diff lines (with +/- prefixes stripped).
        raw_lines: Original diff lines with prefixes.
    """
    start_line: int
    line_count: int
    lines: list[str] = field(default_factory=list)
    raw_lines: list[str] = field(default_factory=list)


@dataclass
class DiffFile:
    """A single file's changes extracted from a unified diff.

    Attributes:
        filename: Path of the changed file.
        language: Detected programming language.
        hunks: List of change hunks.
        additions: Lines added (prefixed with +).
        deletions: Lines removed (prefixed with -).
        added_code: Concatenated added lines as source code.
    """
    filename: str
    language: Language
    hunks: list[DiffHunk] = field(default_factory=list)
    additions: list[tuple[int, str]] = field(default_factory=list)
    deletions: list[tuple[int, str]] = field(default_factory=list)
    added_code: str = ""


@dataclass
class DiffAnalysisResult:
    """Complete result of analyzing a unified diff.

    Attributes:
        files: List of analyzed file diffs.
        findings: All findings from analyzing the changes.
        total_additions: Total lines added across all files.
        total_deletions: Total lines deleted across all files.
        files_changed: Number of files changed.
        score: Aggregate quality score for the changes.
        summary: Human-readable summary of the analysis.
    """
    files: list[DiffFile]
    findings: list[ReviewFinding]
    total_additions: int
    total_deletions: int
    files_changed: int
    score: int
    summary: str


_HUNK_HEADER = re.compile(r'^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')
_QUOTED_ESCAPE = re.compile(rb'\\([0-7]{3}|.)')
_ESCAPES = {b"n": b"\n", b"t": b"\t", b"r": b"\r"}


def _unquote_path(path: str) -> str:
    """Decode a path that git wrapped in quotes, e.g. ``"b/\\303\\274.py"``."""
    if len(path) < 2 or not (path.startswith('"') and path.endswith('"')):
        return path

    def decode(match: "re.Match[bytes]") -> bytes:
        escape = match.group(1)
        if len(escape) == 3:
            return bytes([int(escape, 8) & 0xFF])
        return _ESCAPES.get(escape, escape)

    raw = _QUOTED_ESCAPE.sub(decode, path[1:-1].encode("utf-8"))
    return raw.decode("utf-8", errors="replace")


def _strip_prefix(path: str, prefix: str) -> str:
    """Remove git's ``a/`` or ``b/`` prefix when present."""
    return path[len(prefix):] if path.startswith(prefix) else path


def _path_from_git_header(line: str) -> str:
    """Get the new path from a ``diff --git`` line.

    Only decisive for entries without ``+++`` (binary files, pure renames,
    mode changes); otherwise the ``+++`` line overrides it.
    """
    rest = line[len("diff --git "):]
    if rest.endswith('"'):
        quoted = re.search(r'"(?:[^"\\]|\\.)*"$', rest)
        if quoted:
            return _strip_prefix(_unquote_path(quoted.group(0)), "b/")
    # Unrenamed files repeat the path, which settles names containing " b/".
    old, new = rest[:len(rest) // 2], rest[len(rest) // 2 + 1:]
    if old.startswith("a/") and new.startswith("b/") and old[2:] == new[2:]:
        return new[2:]
    match = re.search(r' b/(.+)$', rest)
    return match.group(1) if match else rest.split(" ")[-1]


def _path_from_file_line(line: str, prefix: str) -> Optional[str]:
    """Get the path from a ``---``/``+++`` line, or None for /dev/null."""
    path = line[4:].split("\t")[0]  # Plain diffs append a tab and timestamp
    if path == "/dev/null":
        return None
    return _strip_prefix(_unquote_path(path), prefix)


def _new_file(filename: str) -> DiffFile:
    """Create a DiffFile; unknown file types get Language.AUTO."""
    language = language_from_filename(filename) or Language.AUTO
    return DiffFile(filename=filename, language=language)


def parse_unified_diff(diff_text: str) -> list[DiffFile]:
    """Parse a unified diff into structured file-level changes.

    Accepts git diffs and plain `---`/`+++` diffs. The line counts in each
    hunk header decide what is content, so changed lines that themselves start
    with `--` or `++` are not mistaken for file headers. Counts that don't add
    up (hand-edited diffs) are tolerated.

    Args:
        diff_text: Raw unified diff as a string.

    Returns:
        List of DiffFile objects, one per changed file.
    """
    files: list[DiffFile] = []
    current_file: Optional[DiffFile] = None
    current_hunk: Optional[DiffHunk] = None
    awaiting_paths = False  # Saw `diff --git`, not yet its `+++` line
    old_left = new_left = 0  # Lines the current hunk still expects
    new_line_num = 0

    # A trailing CR is a line ending, not content (CRLF files or pasted diffs)
    lines = [
        line[:-1] if line.endswith("\r") else line
        for line in diff_text.split("\n")
    ]

    i = 0
    while i < len(lines):
        line = lines[i]
        in_hunk = old_left > 0 or new_left > 0

        # New file in a git diff ("d" can never start a line inside a hunk)
        if line.startswith("diff --git "):
            current_file = _new_file(_path_from_git_header(line))
            files.append(current_file)
            current_hunk = None
            awaiting_paths = True
            old_left = new_left = 0

        # `---` / `+++` pair naming the file
        elif _is_file_header(lines, i, in_hunk, old_left, new_left):
            path = (
                _path_from_file_line(lines[i + 1], "b/")
                or _path_from_file_line(line, "a/")
                or "unknown"
            )
            named = _new_file(path)
            if awaiting_paths and files:
                files[-1] = named
            else:
                files.append(named)
            current_file = named
            current_hunk = None
            awaiting_paths = False
            old_left = new_left = 0
            i += 1  # Also consume the +++ line

        elif line.startswith("@@"):
            match = _HUNK_HEADER.match(line)
            if match and current_file is not None:
                old_left = int(match.group(1) or 1)
                new_line_num = int(match.group(2))
                new_left = int(match.group(3) or 1)
                current_hunk = DiffHunk(start_line=new_line_num, line_count=new_left)
                current_file.hunks.append(current_hunk)

        # Stray metadata outside a hunk
        elif not in_hunk and line.startswith(("---", "+++")):
            pass

        elif line.startswith("+") and current_file is not None:
            content = line[1:]
            current_file.additions.append((new_line_num, content))
            if current_hunk is not None:
                current_hunk.lines.append(content)
                current_hunk.raw_lines.append(line)
            new_line_num += 1
            new_left -= 1

        elif line.startswith("-") and current_file is not None:
            current_file.deletions.append((0, line[1:]))  # Line 0 = deleted
            if current_hunk is not None:
                current_hunk.raw_lines.append(line)
            old_left -= 1

        # Context line. Some tools strip the leading space from blank ones.
        elif current_hunk is not None and (
            line.startswith(" ") or (line == "" and in_hunk)
        ):
            new_line_num += 1
            old_left -= 1
            new_left -= 1

        i += 1

    # Build added_code for each file
    for f in files:
        f.added_code = "\n".join(content for _, content in f.additions)

    return files


def _is_file_header(
    lines: list[str], i: int, in_hunk: bool, old_left: int, new_left: int
) -> bool:
    """Tell whether lines i and i+1 are a `---`/`+++` file header.

    Inside a hunk the same text can be a removed `-- x` followed by an added
    `++ y`. It is only a header there if a hunk header comes next and the
    current hunk is not due to end on exactly these two lines.
    """
    if not (
        lines[i].startswith("--- ")
        and i + 1 < len(lines)
        and lines[i + 1].startswith("+++ ")
    ):
        return False
    if not in_hunk:
        return True
    followed_by_hunk = i + 2 < len(lines) and bool(_HUNK_HEADER.match(lines[i + 2]))
    return followed_by_hunk and not (old_left == 1 and new_left == 1)


def analyze_diff(diff_text: str) -> DiffAnalysisResult:
    """Analyze a unified diff — focuses review on changed lines only.

    Parses the diff, extracts added code per file, runs language-specific
    static analysis on just the new code, and maps findings back to
    original diff line numbers.

    Args:
        diff_text: Raw unified diff string.

    Returns:
        DiffAnalysisResult with per-file findings, score, and summary.
    """
    files = parse_unified_diff(diff_text)
    all_findings: list[ReviewFinding] = []
    total_additions = 0
    total_deletions = 0

    for diff_file in files:
        total_additions += len(diff_file.additions)
        total_deletions += len(diff_file.deletions)

        if not diff_file.added_code.strip():
            continue

        # Run static checks on the added code
        if diff_file.language == Language.AUTO:
            # Not a known source file (docs, config): code rules would misfire
            code = diff_file.added_code
            findings = run_security_checks(code, code.split("\n"), diff_file.language)
        else:
            findings = run_static_checks(diff_file.added_code, diff_file.language)

        # Map findings back to diff line numbers
        for finding in findings:
            if finding.line is None:
                continue  # Whole-file rules can't be judged from a fragment
            finding.file = diff_file.filename
            if finding.line and diff_file.additions:
                # Map to actual file line number from the diff
                if finding.line <= len(diff_file.additions):
                    finding.line = diff_file.additions[finding.line - 1][0]

            all_findings.append(finding)

    # Score based on findings in changed code
    score = calculate_score(all_findings)

    if not files:
        summary = "No file changes found. Is this a unified diff?"
        return DiffAnalysisResult([], [], 0, 0, 0, score, summary)

    # Build summary
    summary = _build_diff_summary(files, all_findings, score, total_additions, total_deletions)

    return DiffAnalysisResult(
        files=files,
        findings=all_findings,
        total_additions=total_additions,
        total_deletions=total_deletions,
        files_changed=len(files),
        score=score,
        summary=summary,
    )


def _build_diff_summary(
    files: list[DiffFile],
    findings: list[ReviewFinding],
    score: int,
    additions: int,
    deletions: int,
) -> str:
    """Build a human-readable summary of diff analysis.

    Args:
        files: Analyzed diff files.
        findings: All findings from analysis.
        score: Quality score.
        additions: Total added lines.
        deletions: Total deleted lines.

    Returns:
        Summary string describing the diff analysis results.
    """
    file_count = len(files)
    languages = set(f.language.value for f in files if f.language != Language.AUTO)
    critical = sum(1 for f in findings if f.severity == Severity.CRITICAL)
    high = sum(1 for f in findings if f.severity == Severity.HIGH)

    parts = [
        f"Analyzed {file_count} changed file(s): +{additions}/-{deletions} lines.",
    ]

    if languages:
        parts.append(f"Languages: {', '.join(sorted(languages))}.")

    parts.append(f"Quality score: {score}/100.")
    parts.append(f"Found {len(findings)} issue(s) in changed code.")

    if critical:
        parts.append(f"⚠️ {critical} CRITICAL issue(s) need immediate attention.")
    if high:
        parts.append(f"🔴 {high} HIGH severity issue(s) found.")

    if score >= 90 and not critical:
        parts.append("Changes look good! ✅")
    elif score < 50:
        parts.append("Significant issues in the changes — review carefully.")

    return " ".join(parts)
