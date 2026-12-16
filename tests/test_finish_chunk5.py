"""Finish chunk 5: the database doc names every table the code creates.

Spec: finish_spec_v1.md#FN.25
"""
import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DOC = REPO / "docs" / "database.md"

_CREATE = re.compile(r"CREATE TABLE IF NOT EXISTS\s+(\{[\w.]+\}|\w+)\s*\(")


def _string_constants(tree):
    """Every `NAME = "text"` (module or class level), and `A = B` aliases."""
    found, aliases = {}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if not isinstance(target, ast.Name):
                continue
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                found.setdefault(target.id, set()).add(node.value.value)
            elif isinstance(node.value, ast.Name):
                aliases.setdefault(target.id, set()).add(node.value.id)
    for name, sources in aliases.items():
        for src in sources:
            found.setdefault(name, set()).update(found.get(src, set()))
    return found


def schema_tables():
    """The tables the shipped code creates, read from its CREATE statements."""
    tables = {}
    for path in sorted(REPO.glob("*.py")):
        if path.name.startswith("test_") or path.name == "conftest.py":
            continue
        source = path.read_text(encoding="utf-8")
        matches = _CREATE.findall(source)
        if not matches:
            continue
        constants = _string_constants(ast.parse(source))
        for raw in matches:
            if raw.startswith("{"):
                name = raw.strip("{}").split(".")[-1]
                names = constants.get(name)
                assert names, f"{path.name}: cannot resolve table name {raw}"
            else:
                names = {raw}
            for table in names:
                tables.setdefault(table, path.name)
    return tables


def doc_tables():
    text = DOC.read_text(encoding="utf-8")
    section = text.split("Every table the code creates", 1)[1].split("\n\n", 2)[1]
    return {name for row in re.findall(r"^\| (`[^|]+`) \|", section, flags=re.M)
            for name in re.findall(r"`(\w+)`", row)}


def test_database_doc_lists_every_table():
    in_code = schema_tables()
    documented = doc_tables()
    missing = sorted(t for t in in_code if t not in documented)
    stale = sorted(documented - set(in_code))
    assert not missing, f"tables the code creates that docs/database.md omits: " \
        f"{[(t, in_code[t]) for t in missing]}"
    assert not stale, f"docs/database.md names tables no code creates: {stale}"


def test_schema_scan_finds_the_known_tables():
    """Guards the scanner itself: if it stops resolving names it would pass vacuously."""
    tables = schema_tables()
    for known in ("runs", "keywords", "moz_intent_cache", "moz_keyword_cache",
                  "ai_visibility_probes", "gsc_demand_score"):
        assert known in tables
