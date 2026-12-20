"""Правило «одно действие — один способ», проверенное разбором исходников через ast."""

import ast
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent / "agent"
SQL_WORDS = ("SELECT ", "INSERT INTO", "DELETE FROM", "CREATE TABLE", "UPDATE ")


def modules() -> dict[str, ast.Module]:
    return {
        path.name: ast.parse(path.read_text(encoding="utf-8"))
        for path in sorted(PACKAGE.glob("*.py"))
    }


def imported_names(tree: ast.Module) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


class ArchitectureTest(unittest.TestCase):
    def assert_only_in(self, allowed: set[str], found: dict[str, bool], rule: str) -> None:
        offenders = sorted(name for name, hit in found.items() if hit and name not in allowed)
        self.assertEqual(offenders, [], rule)

    def test_sqlite_only_in_db(self) -> None:
        found = {name: "sqlite3" in imported_names(tree) for name, tree in modules().items()}
        self.assert_only_in({"db.py"}, found, "sqlite3 импортируется только в db.py")

    def test_sql_strings_only_in_db(self) -> None:
        found = {}
        for name, tree in modules().items():
            strings = [
                node.value
                for node in ast.walk(tree)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
            ]
            found[name] = any(text.lstrip().startswith(SQL_WORDS) for text in strings)
        self.assert_only_in({"db.py"}, found, "SQL пишется только в db.py")

    def test_environment_only_in_config(self) -> None:
        found = {}
        for name, tree in modules().items():
            found[name] = any(
                isinstance(n, ast.Attribute) and n.attr in ("environ", "getenv")
                for n in ast.walk(tree)
            )
        self.assert_only_in({"config.py"}, found, "переменные окружения читает только config.py")

    def test_http_client_only_in_adapters_and_tools(self) -> None:
        found = {name: "urllib.request" in imported_names(tree) for name, tree in modules().items()}
        self.assert_only_in(
            {"llm.py", "tools.py"}, found, "HTTP-запросы только в llm.py и tools.py"
        )

    def test_status_changes_only_through_states(self) -> None:
        found = {}
        for name, tree in modules().items():
            found[name] = any(
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr in ("update_task", "update_step")
                and any(keyword.arg == "status" for keyword in n.keywords)
                for n in ast.walk(tree)
            )
        self.assert_only_in({"states.py"}, found, "status меняется только через states.py")

    def test_time_only_through_util(self) -> None:
        found = {}
        for name, tree in modules().items():
            found[name] = any(
                isinstance(n, ast.Attribute)
                and n.attr in ("now", "utcnow")
                and isinstance(n.value, ast.Name)
                and n.value.id == "datetime"
                for n in ast.walk(tree)
            )
        self.assert_only_in({"util.py"}, found, "текущее время только через util.now()")

    def test_print_only_in_entry_point(self) -> None:
        found = {}
        for name, tree in modules().items():
            found[name] = any(
                isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "print"
                for n in ast.walk(tree)
            )
        self.assert_only_in({"__main__.py"}, found, "print только в точке входа")

    def test_exceptions_come_from_errors_module(self) -> None:
        found = {}
        for name, tree in modules().items():
            found[name] = any(
                isinstance(n, ast.ClassDef)
                and any(
                    isinstance(b, ast.Name) and b.id in ("Exception", "AgentError") for b in n.bases
                )
                for n in ast.walk(tree)
            )
        self.assert_only_in({"errors.py"}, found, "классы исключений только в errors.py")
