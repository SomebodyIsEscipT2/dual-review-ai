"""Accuracy and speed of the static rules on realistic code."""

import random
import time

import pytest

from src.core.inline_comments import generate_inline_comments
from src.core.static_analyzer import blank_comments_and_strings, run_static_checks
from src.models.schemas import Language, Severity


def _serious(code, language=Language.PYTHON):
    return [
        (f.line, f.title)
        for f in run_static_checks(code, language)
        if f.severity in (Severity.CRITICAL, Severity.HIGH)
    ]


@pytest.mark.parametrize("code", [
    "model.eval()",
    "app.exec()",
    "# never call eval(x) here",
    '"""\nDo not call eval(x) or pickle.loads(x).\n"""',
    'print("eval(x) is unsafe")',
    "yaml.load(f, Loader=yaml.SafeLoader)",
    'log.info(f"Please select {n} items")',
    'log.info(f"Failed to update {name}")',
    'cur.execute("SELECT a FROM t WHERE b = %s", (b,))',
    "cur.execute(\"SELECT a FROM t WHERE b LIKE '%foo%'\")",
    '# "SELECT a FROM t WHERE b = " + value',
])
def test_safe_code_is_not_flagged(code):
    assert _serious(code) == []


@pytest.mark.parametrize("code,title", [
    ("x = eval(data)", "Dangerous eval/exec Usage"),
    ("x = builtins.exec(data)", "Dangerous eval/exec Usage"),
    ('x = f"{eval(data)}"', "Dangerous eval/exec Usage"),
    ("yaml.load(f)", "Unsafe Deserialization"),
    ("yaml.load(f)  # should use SafeLoader", "Unsafe Deserialization"),
    ('cur.execute("SELECT a FROM t WHERE b = %s" % b)', "Potential SQL Injection"),
    ('cur.execute("SELECT a FROM t WHERE b = " + b)', "Potential SQL Injection"),
    ('cur.execute("select a from t where b = {}".format(b))', "Potential SQL Injection"),
    ('cur.execute(f"delete from t where b = {b}")', "Potential SQL Injection"),
])
def test_unsafe_code_is_flagged(code, title):
    assert _serious(code) == [(1, title)]


def test_sql_in_javascript_template_literal():
    code = "db.query(`SELECT * FROM users WHERE id = ${id}`)"
    assert _serious(code, Language.JAVASCRIPT) == [(1, "Potential SQL Injection")]
    safe = 'db.query("SELECT * FROM users WHERE id = ?", [id])'
    assert _serious(safe, Language.JAVASCRIPT) == []


def test_lone_docstring_end_does_not_hide_code():
    """Diffs often contain only the closing quotes of a docstring."""
    assert _serious('end of text."""\neval(x)') == [(2, "Dangerous eval/exec Usage")]


def test_blanking_keeps_every_line_and_column():
    rng = random.Random(0)
    pieces = ['"', "'", '"""', "'''", "`", "\\", "#", "//", "/*", "*/", "\n", "f", "{x}", "${x}", "é", "a "]
    for _ in range(3000):
        code = "".join(rng.choice(pieces) for _ in range(30))
        for language in (Language.PYTHON, Language.TYPESCRIPT):
            result = blank_comments_and_strings(code, language)
            assert [len(l) for l in result.split("\n")] == [len(l) for l in code.split("\n")]


@pytest.mark.parametrize("unit", [
    "a", "if ", "except", 'f"', "%s", "SELECT ", "select ", '\\"', "`", "/*", "x+=", "return 1 ",
])
def test_long_lines_are_scanned_in_linear_time(unit):
    """One minified line used to block the server for minutes (quadratic regexes)."""
    code = (unit * 200_000)[:200_000]
    for language in (Language.PYTHON, Language.TYPESCRIPT):
        start = time.perf_counter()
        generate_inline_comments(code, language)
        assert time.perf_counter() - start < 3
