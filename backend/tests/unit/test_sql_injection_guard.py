"""AST-based regression guard preventing unsafe SQL construction in production code.

Scans ``backend/app/``, ``backend/nqml/``, and ``backend/scripts/`` to ensure:
1. Every SQLAlchemy ``text()`` / ``_text()`` call receives a literal constant SQL string
   (parameters must be passed as bind arguments, never interpolated).
2. No ``execute()`` / ``executemany()`` / ``executescript()`` call passes an f-string,
   ``+``/``%`` concatenated string, or ``.format()`` result.
3. Every ORM ``like()`` / ``ilike()`` call explicitly specifies ``escape=`` so user-supplied
   ``%`` / ``_`` wildcards cannot bypass query semantics.
"""

from __future__ import annotations

import ast
import pathlib

BACKEND_ROOT = pathlib.Path(__file__).resolve().parents[2]
SCAN_DIRS = (
    BACKEND_ROOT / "app",
    BACKEND_ROOT / "nqml",
    BACKEND_ROOT / "scripts",
)


def _iter_python_files() -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for base in SCAN_DIRS:
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" not in path.parts:
                files.append(path)
    return files


def _is_constant_str_expr(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def test_no_dynamic_text_sql_calls():
    violations: list[str] = []
    for path in _iter_python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            name = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else node.func.attr
                if isinstance(node.func, ast.Attribute)
                else ""
            )
            if name in {"text", "_text", "executescript"} and not _is_constant_str_expr(
                node.args[0]
            ):
                violations.append(f"{path.relative_to(BACKEND_ROOT)}:{node.lineno} {name}()")
    assert violations == [], f"Non-constant SQL text() calls found: {violations}"


def test_no_interpolated_execute_calls():
    violations: list[str] = []
    for path in _iter_python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            name = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else node.func.attr
                if isinstance(node.func, ast.Attribute)
                else ""
            )
            if name not in {"execute", "executemany"}:
                continue
            arg0 = node.args[0]
            if isinstance(arg0, ast.JoinedStr):
                violations.append(f"{path.relative_to(BACKEND_ROOT)}:{node.lineno} f-string")
            elif isinstance(arg0, ast.BinOp) and isinstance(arg0.op, (ast.Add, ast.Mod)):
                violations.append(f"{path.relative_to(BACKEND_ROOT)}:{node.lineno} binop")
            elif (
                isinstance(arg0, ast.Call)
                and isinstance(arg0.func, ast.Attribute)
                and arg0.func.attr == "format"
            ):
                violations.append(f"{path.relative_to(BACKEND_ROOT)}:{node.lineno} str.format")
    assert violations == [], f"Interpolated execute() calls found: {violations}"


def test_all_like_and_ilike_calls_specify_escape():
    violations: list[str] = []
    for path in _iter_python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Attribute) and node.func.attr in {"like", "ilike"}:
                if not any(kw.arg == "escape" for kw in node.keywords):
                    violations.append(
                        f"{path.relative_to(BACKEND_ROOT)}:{node.lineno} {node.func.attr}()"
                    )
    assert violations == [], f"Unescaped like()/ilike() calls found: {violations}"
