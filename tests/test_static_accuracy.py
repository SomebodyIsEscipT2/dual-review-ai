"""Accuracy and speed of the static rules on realistic code."""

import random
import time

import pytest

from src.core.inline_comments import generate_inline_comments
from src.core.static_analyzer import blank_comments_and_strings, run_static_checks
from src.models.schemas import MAX_CODE_LENGTH, Language, Severity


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


SECRET = "Hardcoded Secret Detected"
SQL = "Potential SQL Injection"


@pytest.mark.parametrize("line", [
    'cfg = {"password": "hunter2hunter2"}',
    "cfg = {'user': 'bob', 'password': 'S3cr3t-pass'}",
    'cfg = {"password": "changeit!"}',
    '    "db_password" : "it\'s-4-secret",',
    'cfg = {"password": "", "api_key": "a8f5f167f44f4964e6c998de"}',
    'cfg = {"apiKey": "a8f5f167f44f4964e6c998de"}',
])
def test_secret_in_a_dictionary_is_flagged(line):
    for language in Language:
        assert (1, SECRET) in _serious(line, language)


@pytest.mark.parametrize("line", [
    'cfg = {"password": password, "token": os.environ["TOKEN_V1"]}',
    'cfg = {"password": f"{prefix}12345678"}',
    'cfg = {"password": "short1"}',
    'schema = {"password": "string", "token": "access_token"}',
    'labels = {"password": "Enter your 8-digit password", "secret": "Contraseña"}',
    'cfg = {"password": "${DB_PASSWORD_1}", "token": "<token-1234>"}',
    'cfg = {"password": "********", "api_key": "your-api-key-123"}',
    'urls = {"token": "https://auth.test/oauth2/token", "password": "/v1/password"}',
    'hints = {"password_hint": "at least 8 characters!"}',
])
def test_other_dictionary_values_are_not_secrets(line):
    assert _serious(line) == []


DOCSTRING = '''def f(x):
    """Example:

    print("hi")
    assert x
    global y
    from os import *
    except:
        pass
{call}
    """
    return x
'''


def test_examples_in_docstrings_are_not_flagged():
    for quotes in ('"""', "'''"):
        code = DOCSTRING.replace('"""', quotes).replace("{call}", "print(f(1))")
        assert run_static_checks(code, Language.PYTHON) == []


@pytest.mark.parametrize("line,title", [
    ('print("hi")', "Print Statement in Production Code"),
    ("assert x", "Assert in Production Code"),
    ('assert "a" in x', "Assert in Production Code"),
    ("global y", "Global Variable Usage"),
    ("from os import *", "Wildcard Import"),
])
def test_statements_next_to_docstrings_are_flagged(line, title):
    code = f'def f(x):\n    """Do.\n\n    {line}\n    """\n    {line}\n    """x"""\n'
    found = [f.line for f in run_static_checks(code, Language.PYTHON) if f.title == title]
    assert found == [6]


@pytest.mark.parametrize("line", [
    'msg = "please select a file from the list" + name',
    'msg = "Select a file from the list: " + name',
    'msg = "Select one of the items from " + name',
    'msg = "Select 3 files from " + name',
    'msg = "please select items from " + name',
    'msg = "Please select {} from your cart".format(n)',
    'msg = f"Please select {n} items from {place}"',
    'msg = "Could not update the profile, set a name: " + e',
    'msg = "update the settings and set the value to " + v',
    'msg = "Failed to insert into " + name',
    'msg = "You cannot delete from this folder: %s" % name',
    'msg = "Delete from the archive: " + name',
])
def test_english_is_not_sql(line):
    assert _serious(line) == []


@pytest.mark.parametrize("line", [
    'q = "select * from " + table',
    'q = "select " + cols + " from users"',
    'q = "select id, name from users where id = " + uid',
    'q = "select u.name uname from users u where u.id = %s" % uid',
    'q = "select a from b a where a.id=" + uid',
    'q = "select distinct name from users order by " + col',
    'q = "select count(*) from t join a b on b.x = t.x and t.y = " + y',
    'q = "(select id from t) union select id from u limit " + n',
    'q = "explain select id from " + table',
    'q = "with t as (select id from u) select id from " + table',
    'q = "update users set name = \'" + name + "\'"',
    'q = "update " + table + " set a=1"',
    'q = "update users set " + column + " = 1"',
    'q = f"update {table} set a = 1"',
    'q = "insert into users values (" + v + ")"',
    'q = "insert into " + table',
    'q = "delete from " + table',
    'q = "delete from users where id = {}".format(uid)',
    'log("please select a file from the list"); q = "select id from " + table',
    'log("select one from the list"); q = "update t set a = " + v',
])
def test_lowercase_sql_is_flagged(line):
    assert _serious(line) == [(1, SQL)]


def test_sql_in_javascript_template_literal():
    code = "db.query(`SELECT * FROM users WHERE id = ${id}`)"
    assert _serious(code, Language.JAVASCRIPT) == [(1, "Potential SQL Injection")]
    safe = 'db.query("SELECT * FROM users WHERE id = ?", [id])'
    assert _serious(safe, Language.JAVASCRIPT) == []


def test_lone_docstring_end_does_not_hide_code():
    """Diffs often contain only the closing quotes of a docstring."""
    assert _serious('end of text."""\neval(x)') == [(2, "Dangerous eval/exec Usage")]


def test_code_between_a_docstring_end_and_a_whole_docstring_is_checked():
    code = 'end of text."""\nassert x\neval(x)\n"""Another."""'
    found = {(f.line, f.title) for f in run_static_checks(code, Language.PYTHON)}
    assert {(2, "Assert in Production Code"), (3, "Dangerous eval/exec Usage")} <= found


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
    " ", "select a from ", "select from ", "select a file from the ", "update a set b", "update ",
    " from ", " set ", "delete from ", "insert into the ", "where ", "where a ", "join a ", "a and ",
    "the ", 'password":"', "password': '", '"password":"aaaaaaaa",', "token =", "secret", "'", '"""',
    "sk-", ": any", "=a", "public a ", "def f(", "# type: ignore",
])
def test_long_lines_are_scanned_in_linear_time(unit):
    """One minified line used to block the server for minutes (quadratic regexes)."""
    code = (unit * MAX_CODE_LENGTH)[:MAX_CODE_LENGTH]
    for language in (Language.PYTHON, Language.TYPESCRIPT, Language.JAVA):
        start = time.perf_counter()
        generate_inline_comments(code, language)
        assert time.perf_counter() - start < 3
