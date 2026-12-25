"""Static code analysis — catches issues without AI, zero cost.

These checks run first. AI only handles what static analysis can't.
This keeps costs down and latency low.
"""

import os
import re
from typing import Optional
from src.models.schemas import ReviewFinding, Severity, Language


_EXTENSIONS = {
    ".py": Language.PYTHON,
    ".js": Language.JAVASCRIPT,
    ".jsx": Language.JAVASCRIPT,
    ".mjs": Language.JAVASCRIPT,
    ".cjs": Language.JAVASCRIPT,
    ".ts": Language.TYPESCRIPT,
    ".tsx": Language.TYPESCRIPT,
    ".go": Language.GO,
    ".java": Language.JAVA,
    ".rs": Language.RUST,
    ".cpp": Language.CPP,
    ".cc": Language.CPP,
    ".c": Language.CPP,
    ".h": Language.CPP,
    ".hpp": Language.CPP,
}


def language_from_filename(filename: str) -> Optional[Language]:
    """Look up the language for a filename, or None if the type is unknown."""
    return _EXTENSIONS.get(os.path.splitext(filename)[1].lower())


def detect_language(code: str, filename: Optional[str] = None) -> Language:
    """Detect programming language from content and filename."""
    if filename:
        lang = language_from_filename(filename)
        if lang:
            return lang

    # Content-based detection
    if "def " in code and ("import " in code or "print(" in code):
        return Language.PYTHON
    if "func " in code and "package " in code:
        return Language.GO
    if "fn " in code and ("let mut" in code or "impl " in code):
        return Language.RUST
    if "const " in code or "let " in code or "=>" in code:
        if ": " in code and ("interface " in code or "type " in code):
            return Language.TYPESCRIPT
        return Language.JAVASCRIPT
    if "public class " in code or "private " in code:
        return Language.JAVA

    return Language.PYTHON  # Default fallback


_STRING_STARTS = {
    Language.PYTHON: re.compile(r'#|"""|\'\'\'|"|\''),
    Language.JAVASCRIPT: re.compile(r'//|/\*|"|\'|`'),
}
_CLOSERS = {'"""': '"""', "'''": "'''", "/*": "*/", "`": "`"}
_QUOTED_BODY = {
    '"': re.compile(r'(?:[^"\\\n]|\\.)*'),
    "'": re.compile(r"(?:[^'\\\n]|\\.)*"),
}


def blank_comments_and_strings(code: str, lang: Language) -> str:
    """Replace comment and string contents with spaces, keeping line numbers.

    Lets rules look for calls without tripping over prose. This is a light
    scanner, not a parser. When unsure it leaves the text alone, because a
    false alarm beats hiding real code: strings that interpolate values are
    kept, and so is everything after an opener that is never closed (common in
    diffs, which may hold only one end of a docstring). An odd number of triple
    quotes means one is missing, so none of them can be paired up safely.
    """
    starts = _STRING_STARTS.get(
        Language.PYTHON if lang == Language.PYTHON else Language.JAVASCRIPT
    )
    out: list[str] = []
    never_closed = {quotes for quotes in ('"""', "'''") if code.count(quotes) % 2}
    pos = 0

    def blank(text: str) -> str:
        return re.sub(r'[^\n]', ' ', text)

    while True:
        match = starts.search(code, pos)
        if not match:
            out.append(code[pos:])
            return "".join(out)
        opener, body = match.group(0), match.end()
        out.append(code[pos:body])

        if opener in ("#", "//"):
            end = code.find("\n", body)
            end = len(code) if end == -1 else end
            out.append(blank(code[body:end]))
            pos = end
            # The marker itself is not code either
            out[-2] = out[-2][:-len(opener)] + " " * len(opener)
            continue

        if opener in _QUOTED_BODY:
            end = _QUOTED_BODY[opener].match(code, body).end()
            closed = code.startswith(opener, end)
        else:
            closer = _CLOSERS[opener]
            end = -1 if opener in never_closed else code.find(closer, body)
            closed = end != -1
            if not closed:
                never_closed.add(opener)
                pos = body
                continue
            opener = closer

        content = code[body:end]
        is_fstring = lang == Language.PYTHON and re.search(
            r'(?i)(?<![a-z0-9_])(?:f|rf|fr)$', code[max(0, match.start() - 3):match.start()]
        )
        interpolates = ("{" in content) if is_fstring else (
            opener == "`" and "${" in content
        )
        out.append(content if interpolates or not closed else blank(content))
        pos = end
        if closed:
            out.append(opener)
            pos += len(opener)


_SQL_UPPERCASE = re.compile(r'\b(?:SELECT|INSERT|UPDATE|DELETE)\b')  # Reads as SQL by itself
_SQL_INSERT_DELETE = re.compile(r'(?i)\b(?:insert\s+into|delete\s+from)\b')
_SQL_CLAUSE_PAIRS = tuple(
    (re.compile(rf'(?i)\b{verb}(?=\s)'), re.compile(rf'(?i)(?<=\s){clause}(?=\s)'))
    for verb, clause in (("select", "from"), ("update", "set"))
)
# Clauses that ordinary English does not produce
_SQL_CONDITION = re.compile(
    r'(?i)\bwhere\s+(?:\S+\s*(?:[=<>!]|\blike\b|\bbetween\b|\bin\s*\(|\bis\s+(?:not\s+)?null\b)|["\'{$%])'
    r'|\b(?:order|group)\s+by\b'
    r'|\bjoin\s+\S+\s+(?:(?:as\s+)?\w+\s+)?(?:on|using)\b'
)
_WORD_BEFORE = re.compile(r'([A-Za-z]+),?\s+$')
_WORDS_BEFORE_SQL = frozenset(
    "union all distinct except intersect minus as exists explain analyze verbose plan "
    "begin then for returning".split()
)
# "from the list", "from a file"; but not an alias, as in "from a where ..."
_ENGLISH_OBJECT = re.compile(
    r'(?i)\s*(?:(?:the|your|this|that|these|those|our|my|their)\b(?!\.)'
    r'|an?\s+(?!(?:where|set|values|join|inner|left|right|full|cross|limit|as|union)\b)[a-z])'
)
_ENGLISH_COLUMNS = re.compile(
    r'(?i)(?:^|[^\w.])(?:(?:the|your|this|that|these|those|an?|any|some|which|at|one|\d+)\s+(?!as\b)[a-z]'
    r'|[a-z]+\s+(?:of|or|and|to|with)\s+[a-z])'
)
_SET_VALUE = re.compile(r'\s*(?:["\'`{$%\\]|[\w.\[\]]+\s*["\'=])')
_SQL_CONCAT = re.compile(
    r'["\']\s*(?:\+|%(?!=))\s*[\w(\[{]'  # "..." + value, "..." % value
    r'|\+\s*(?:request|req|user|input|params)'
    r'|["\']\.format\('
)


def _sql_start(line: str) -> int:
    """Find where SQL starts in a line, or -1.

    "select", "update" and the like are also ordinary English, as in "please
    select a file from the list", so in lowercase the wording around them
    decides. When it could be either, it counts as SQL.
    """
    found = _SQL_UPPERCASE.search(line)
    if found:
        return found.start()

    certain = bool(_SQL_CONDITION.search(line))

    def in_a_sentence(pos: int) -> bool:
        word = _WORD_BEFORE.search(line[max(0, pos - 40):pos])
        return bool(word) and word.group(1).lower() not in _WORDS_BEFORE_SQL

    for verb in _SQL_INSERT_DELETE.finditer(line):
        if certain or not (
            in_a_sentence(verb.start()) or _ENGLISH_OBJECT.match(line, verb.end())
        ):
            return verb.start()

    for verb_pattern, clause_pattern in _SQL_CLAUSE_PAIRS:
        # Pair each clause with the closest verb before it. The stretches in
        # between never overlap, which keeps this linear.
        verbs = list(verb_pattern.finditer(line))
        used = 0
        for clause in clause_pattern.finditer(line):
            verb = None
            while used < len(verbs) and verbs[used].end() < clause.start():
                verb = verbs[used]
                used += 1
            if verb is None:
                continue
            if certain:
                return verbs[0].start()
            between = line[verb.end():clause.start()].strip()
            if (
                not between
                or in_a_sentence(verb.start())
                or _ENGLISH_OBJECT.match(line, clause.end())
                or _ENGLISH_COLUMNS.search(between)
            ):
                continue
            if clause.group(0).lower() == "set" and not _SET_VALUE.match(line, clause.end()):
                continue
            return verbs[0].start()
    return -1


def _builds_sql_from_values(line: str, code_only: str) -> bool:
    """Tell whether a line puts values into a SQL string.

    `code_only` is the same line with string contents blanked, so that SQL
    such as LIKE '%x%' is not mistaken for Python's % operator.

    Searches run one after another instead of as a single `.*` pattern, which
    would take quadratic time on long lines.
    """
    start = _sql_start(line)
    if start == -1:
        return False

    before, after = line[:start], line[start:]
    if "{" in after and re.search(r'(?i)(?<![a-z0-9_])(?:f|rf|fr)["\']', before):
        return True
    if "${" in after and "`" in before:
        return True
    return bool(_SQL_CONCAT.search(code_only[start:]))


_SECRET_ENTRY = re.compile(
    r"""(?i)(?:api[_-]?key|secret|password|token)["']\s*:\s*(?:"([^"]{8,})"|'([^']{8,})')"""
)
_NOT_A_SECRET = re.compile(
    r'(?i)\s|://|^/[a-z]|^[<{]|\$\{|\{\{|^\$[a-z_]+$|^%\(|\*{3}|x{4}|\.{3}'
    r'|your[-_]|example|placeholder|redacted'
)


def _has_secret_entry(line: str) -> bool:
    """Tell whether a line has an entry such as {"password": "hunter2!x"}.

    Mappings also use these keys for labels, field names and types, so unlike
    with an assignment the value has to look like a secret: it needs a digit
    or a symbol.
    """
    for entry in _SECRET_ENTRY.finditer(line):
        value = entry.group(1) or entry.group(2)
        if re.search(r'\d|[^\w.\-:?…]', value) and not _NOT_A_SECRET.search(value):
            return True
    return False


def run_static_checks(code: str, language: Language) -> list[ReviewFinding]:
    """Run language-aware static checks. Fast, free, deterministic."""
    from src.core.language_rules import run_language_rules

    findings = []
    lines = code.split("\n")

    # Universal checks (all languages)
    findings.extend(run_security_checks(code, lines, language))
    findings.extend(_check_complexity(code, lines, language))
    findings.extend(_check_quality(code, lines, language))

    # Language-specific extended rules
    findings.extend(run_language_rules(code, lines, language))

    return findings


def run_security_checks(code: str, lines: list[str], lang: Language) -> list[ReviewFinding]:
    """Security-focused static checks."""
    findings = []
    code_only = blank_comments_and_strings(code, lang).split("\n")

    # Hardcoded secrets
    secret_patterns = [
        (r'(?:api[_-]?key|secret|password|token)\s*=\s*["\'][^"\']{8,}["\']', "Possible hardcoded secret"),
        (r'(?:sk-[a-zA-Z0-9]{20,})', "Possible OpenAI API key"),
        (r'(?:ghp_[a-zA-Z0-9]{36})', "Possible GitHub token"),
        (r'(?:AKIA[0-9A-Z]{16})', "Possible AWS access key"),
    ]
    for pattern, msg in secret_patterns:
        for i, line in enumerate(lines):
            if re.search(pattern, line, re.IGNORECASE) or (
                pattern is secret_patterns[0][0] and _has_secret_entry(line)
            ):
                findings.append(ReviewFinding(
                    severity=Severity.CRITICAL,
                    category="security",
                    line=i + 1,
                    title="Hardcoded Secret Detected",
                    description=f"{msg} found on line {i + 1}. Secrets must come from environment variables.",
                    suggestion="Move to .env file and use os.getenv() or equivalent.",
                    code_snippet=line.strip()[:80],
                ))

    # SQL injection patterns
    if lang in (Language.PYTHON, Language.JAVASCRIPT, Language.TYPESCRIPT, Language.JAVA):
        for i, line in enumerate(lines):
            if code_only[i].strip() and _builds_sql_from_values(line, code_only[i]):
                findings.append(ReviewFinding(
                    severity=Severity.CRITICAL,
                    category="security",
                    line=i + 1,
                    title="Potential SQL Injection",
                    description="String interpolation in SQL query. Use parameterized queries.",
                    suggestion="Use query parameters (?, %s) instead of string formatting.",
                    code_snippet=line.strip()[:80],
                ))

    # eval/exec usage
    if lang == Language.PYTHON:
        for i, line in enumerate(lines):
            # Not methods such as PyTorch's model.eval() or cursor.exec()
            if re.search(r'(?<![\w.])(?:builtins\.)?(?:eval|exec)\s*\(', code_only[i]):
                findings.append(ReviewFinding(
                    severity=Severity.CRITICAL,
                    category="security",
                    line=i + 1,
                    title="Dangerous eval/exec Usage",
                    description="eval() and exec() can execute arbitrary code. Avoid unless absolutely necessary.",
                    suggestion="Use ast.literal_eval() for safe parsing, or refactor to avoid dynamic code execution.",
                    code_snippet=line.strip()[:80],
                ))

    # Unsafe deserialization
    if lang == Language.PYTHON:
        for i, line in enumerate(lines):
            if re.search(r'pickle\.loads?\(', code_only[i]) or (
                re.search(r'\byaml\.load\(', code_only[i])
                and not re.search(r'\bC?(?:Safe|Base)Loader\b', code_only[i])
            ):
                findings.append(ReviewFinding(
                    severity=Severity.HIGH,
                    category="security",
                    line=i + 1,
                    title="Unsafe Deserialization",
                    description="pickle/yaml.load can execute arbitrary code from untrusted data.",
                    suggestion="Use json for data interchange. If YAML needed, use yaml.safe_load().",
                    code_snippet=line.strip()[:80],
                ))

    return findings


def _check_complexity(code: str, lines: list[str], lang: Language) -> list[ReviewFinding]:
    """Complexity and performance checks."""
    findings = []

    # Long functions
    func_pattern = {
        Language.PYTHON: r'^(?:def |async def )\w+',
        Language.JAVASCRIPT: r'(?:function |const \w+ = (?:async )?\(|\b\w+\s*\()',
        Language.TYPESCRIPT: r'(?:function |const \w+ = (?:async )?\(|\b\w+\s*\()',
        Language.GO: r'^func ',
        Language.JAVA: r'(?:public|private|protected)\s+\w+\s+\w+\s*\(',
        Language.RUST: r'^(?:pub )?fn ',
    }.get(lang, r'^def ')

    current_func_start = None
    current_func_name = ""
    for i, line in enumerate(lines):
        if re.search(func_pattern, line.strip()):
            if current_func_start and (i - current_func_start) > 50:
                findings.append(ReviewFinding(
                    severity=Severity.MEDIUM,
                    category="maintainability",
                    line=current_func_start + 1,
                    title=f"Long Function: {current_func_name}",
                    description=f"Function is {i - current_func_start} lines. Functions over 50 lines are harder to test and maintain.",
                    suggestion="Break into smaller, focused functions. Each function should do one thing.",
                ))
            current_func_start = i
            current_func_name = line.strip()[:60]

    # Deeply nested code (>4 levels)
    for i, line in enumerate(lines):
        indent = len(line) - len(line.lstrip())
        indent_level = indent // 4 if lang != Language.GO else indent // 4
        if indent_level >= 5 and line.strip():
            findings.append(ReviewFinding(
                severity=Severity.MEDIUM,
                category="maintainability",
                line=i + 1,
                title="Deep Nesting",
                description=f"Code is nested {indent_level} levels deep. Hard to read and maintain.",
                suggestion="Use early returns, guard clauses, or extract helper functions.",
                code_snippet=line.rstrip()[:80],
            ))
            break  # Only flag once

    # TODO/FIXME/HACK comments
    for i, line in enumerate(lines):
        if re.search(r'\b(?:TODO|FIXME|HACK|XXX|BUG)\b', line):
            findings.append(ReviewFinding(
                severity=Severity.LOW,
                category="maintainability",
                line=i + 1,
                title="Unresolved TODO/FIXME",
                description="Code has unresolved markers that should be addressed before production.",
                suggestion="Resolve the issue or create a tracking ticket.",
                code_snippet=line.strip()[:80],
            ))

    return findings


def _check_quality(code: str, lines: list[str], lang: Language) -> list[ReviewFinding]:
    """Code quality checks."""
    findings = []
    if lang == Language.PYTHON:  # Examples in docstrings are not statements
        code_only = blank_comments_and_strings(code, lang).split("\n")

    # Empty catch/except blocks
    if lang == Language.PYTHON:
        for i, line in enumerate(lines):
            if re.match(r'except\b.*:', code_only[i].strip()):
                if i + 1 < len(lines) and re.search(r'^\s*pass\s*$', lines[i + 1]):
                    findings.append(ReviewFinding(
                        severity=Severity.HIGH,
                        category="logic",
                        line=i + 1,
                        title="Silent Exception Swallowing",
                        description="Empty except:pass hides errors. Bugs become invisible.",
                        suggestion="Log the exception, re-raise it, or handle it specifically.",
                        code_snippet=f"{line.strip()} → {lines[i+1].strip()}",
                    ))

    # Bare except
    if lang == Language.PYTHON:
        for i, line in enumerate(lines):
            if re.search(r'^\s*except\s*:', code_only[i]):
                findings.append(ReviewFinding(
                    severity=Severity.MEDIUM,
                    category="logic",
                    line=i + 1,
                    title="Bare Except Clause",
                    description="Catches ALL exceptions including SystemExit and KeyboardInterrupt.",
                    suggestion="Catch specific exceptions: except ValueError, except HTTPError, etc.",
                    code_snippet=line.strip(),
                ))

    # Magic numbers
    for i, line in enumerate(lines):
        keyword = re.search(r'(?<!=\s)(?<![<>!=])\b(?:if|while|for|return)\b', line)
        if keyword and re.search(r'\b\d{2,}\b', line[keyword.end():]):
            if not re.search(r'(?:#|//|/\*)', line):  # Skip commented lines
                findings.append(ReviewFinding(
                    severity=Severity.LOW,
                    category="maintainability",
                    line=i + 1,
                    title="Magic Number",
                    description="Unnamed numeric constants make code harder to understand and maintain.",
                    suggestion="Extract to a named constant with a descriptive name.",
                    code_snippet=line.strip()[:80],
                ))

    # Print statements in production code
    if lang == Language.PYTHON:
        for i, line in enumerate(lines):
            if re.search(r'^\s*print\(', code_only[i]) and "test" not in (lines[0] if lines else "").lower():
                findings.append(ReviewFinding(
                    severity=Severity.LOW,
                    category="quality",
                    line=i + 1,
                    title="Print Statement in Production Code",
                    description="Use logging module instead of print() for production code.",
                    suggestion="Replace with logging.info(), logging.debug(), etc.",
                    code_snippet=line.strip()[:80],
                ))
                break  # Flag once

    return findings


def calculate_score(findings: list[ReviewFinding]) -> int:
    """Calculate a 0-100 quality score based on findings."""
    score = 100
    penalty = {
        Severity.CRITICAL: 25,
        Severity.HIGH: 15,
        Severity.MEDIUM: 8,
        Severity.LOW: 3,
        Severity.INFO: 0,
    }
    for f in findings:
        score -= penalty.get(f.severity, 0)
    return max(0, min(100, score))
