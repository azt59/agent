"""Хранилище SQLite. Весь SQL проекта живёт только здесь.

Публичные функции названы get_/list_/create_/update_/delete_<сущность>,
принимают и возвращают dataclass из models.py. Внутри они опираются на
несколько общих приватных помощников, поэтому SQL у всех одинаковый.
Значения всегда идут через параметры «?», имена колонок — из полей dataclass.
"""

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import fields
from importlib import resources
from pathlib import Path
from typing import Any, TypeVar

from agent.errors import NotFound, ValidationError
from agent.models import ApiToken, Chat, Event, Message, Project, Step, Task

T = TypeVar("T")


class Database:
    """Одно соединение на процесс. Блокировка делает его безопасным для потоков:
    поток, открывший транзакцию, держит блокировку до её конца."""

    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        self._connection = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._connection.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._depth = 0
        self._connection.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            self._connection.execute("PRAGMA journal_mode = WAL")

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Несколько записей атомарно. Вложенные вызовы входят во внешнюю транзакцию."""
        with self._lock:
            if self._depth == 0:
                self._connection.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if self._depth == 0:
                    self._connection.execute("ROLLBACK")
                raise
            self._depth -= 1
            if self._depth == 0:
                self._connection.execute("COMMIT")

    def execute(self, sql: str, params: tuple | list = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._connection.execute(sql, params).fetchall()

    def insert(self, sql: str, params: tuple | list) -> int:
        with self._lock:
            cursor = self._connection.execute(sql, params)
            return int(cursor.lastrowid or 0)

    def close(self) -> None:
        with self._lock:
            self._connection.close()


def open_database(path: Path | str) -> Database:
    """Открывает базу и применяет недостающие миграции по порядку."""
    store = Database(path)
    migrate(store)
    return store


def migrate(store: Database) -> list[str]:
    store.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    rows = store.execute("SELECT MAX(version) AS version FROM schema_version")
    current = rows[0]["version"] or 0
    applied = []
    files = sorted(
        item
        for item in resources.files("agent").joinpath("migrations").iterdir()
        if item.name.endswith(".sql")
    )
    for item in files:
        version = int(item.name.split("_", 1)[0])
        if version <= current:
            continue
        with store._lock:
            store._connection.executescript(
                "BEGIN;\n"
                + item.read_text(encoding="utf-8")
                + f"\nINSERT INTO schema_version (version) VALUES ({version});\nCOMMIT;"
            )
        applied.append(item.name)
    return applied


# ---------- общие помощники ----------


def _to_row(obj: Any) -> dict[str, Any]:
    row = {}
    for item in fields(obj):
        value = getattr(obj, item.name)
        row[item.name] = _encode(type(obj), item.name, value)
    return row


def _encode(model: type, name: str, value: Any) -> Any:
    if name in model.JSON_FIELDS:
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return int(value)
    return value


def _from_row(model: type[T], row: sqlite3.Row) -> T:
    values = {}
    for item in fields(model):
        value = row[item.name]
        if item.name in model.JSON_FIELDS:
            value = json.loads(value)
        elif item.type is bool:
            value = bool(value)
        values[item.name] = value
    return model(**values)


def _check_fields(model: type, names: Any) -> None:
    known = {item.name for item in fields(model)} - {"id"}
    unknown = set(names) - known
    if unknown:
        raise ValidationError(f"неизвестные поля {model.TABLE}: {sorted(unknown)}")


def _insert(store: Database, obj: T) -> T:
    row = _to_row(obj)
    row.pop("id")
    columns = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    new_id = store.insert(
        f"INSERT INTO {obj.TABLE} ({columns}) VALUES ({marks})", list(row.values())
    )
    return _get(store, type(obj), new_id)


def _get(store: Database, model: type[T], entity_id: int) -> T:
    rows = store.execute(f"SELECT * FROM {model.TABLE} WHERE id = ?", (entity_id,))
    if not rows:
        raise NotFound(model.TABLE, entity_id)
    return _from_row(model, rows[0])


def _select(
    store: Database,
    model: type[T],
    where: str = "1 = 1",
    params: tuple = (),
    order: str = "id",
    limit: int | None = None,
) -> list[T]:
    sql = f"SELECT * FROM {model.TABLE} WHERE {where} ORDER BY {order}"
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    return [_from_row(model, row) for row in store.execute(sql, params)]


def _update(store: Database, model: type[T], entity_id: int, changes: dict[str, Any]) -> T:
    _check_fields(model, changes)
    if changes:
        sets = ", ".join(f"{name} = ?" for name in changes)
        values = [_encode(model, name, value) for name, value in changes.items()]
        store.execute(f"UPDATE {model.TABLE} SET {sets} WHERE id = ?", (*values, entity_id))
    return _get(store, model, entity_id)


def _delete(store: Database, model: type, entity_id: int) -> None:
    _get(store, model, entity_id)
    store.execute(f"DELETE FROM {model.TABLE} WHERE id = ?", (entity_id,))


def _archived_filter(include_archived: bool) -> str:
    return "1 = 1" if include_archived else "archived_at IS NULL"


def _in_clause(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join('?' for _ in values)})"


# ---------- проекты ----------


def get_project(store: Database, project_id: int) -> Project:
    return _get(store, Project, project_id)


def list_projects(store: Database, include_archived: bool = False) -> list[Project]:
    return _select(store, Project, _archived_filter(include_archived))


def create_project(store: Database, project: Project) -> Project:
    return _insert(store, project)


def update_project(store: Database, project_id: int, **changes: Any) -> Project:
    return _update(store, Project, project_id, changes)


def delete_project(store: Database, project_id: int) -> None:
    _delete(store, Project, project_id)


# ---------- чаты ----------


def get_chat(store: Database, chat_id: int) -> Chat:
    return _get(store, Chat, chat_id)


def list_chats(store: Database, project_id: int, include_archived: bool = False) -> list[Chat]:
    where = f"project_id = ? AND {_archived_filter(include_archived)}"
    return _select(store, Chat, where, (project_id,), order="id DESC")


def create_chat(store: Database, chat: Chat) -> Chat:
    return _insert(store, chat)


def update_chat(store: Database, chat_id: int, **changes: Any) -> Chat:
    return _update(store, Chat, chat_id, changes)


def delete_chat(store: Database, chat_id: int) -> None:
    _delete(store, Chat, chat_id)


# ---------- сообщения ----------


def get_message(store: Database, message_id: int) -> Message:
    return _get(store, Message, message_id)


def list_messages(store: Database, chat_id: int, before_id: int | None = None) -> list[Message]:
    if before_id is None:
        return _select(store, Message, "chat_id = ?", (chat_id,))
    return _select(store, Message, "chat_id = ? AND id < ?", (chat_id, before_id))


def create_message(store: Database, message: Message) -> Message:
    return _insert(store, message)


# ---------- задачи ----------


def get_task(store: Database, task_id: int) -> Task:
    return _get(store, Task, task_id)


def list_tasks(
    store: Database,
    *,
    project_id: int | None = None,
    chat_id: int | None = None,
    statuses: tuple[str, ...] = (),
    limit: int | None = None,
) -> list[Task]:
    conditions, params = ["1 = 1"], []
    if project_id is not None:
        conditions.append("project_id = ?")
        params.append(project_id)
    if chat_id is not None:
        conditions.append("chat_id = ?")
        params.append(chat_id)
    if statuses:
        conditions.append(_in_clause("status", statuses))
        params.extend(statuses)
    where = " AND ".join(conditions)
    return _select(store, Task, where, tuple(params), order="id DESC", limit=limit)


def create_task(store: Database, task: Task) -> Task:
    return _insert(store, task)


def update_task(store: Database, task_id: int, **changes: Any) -> Task:
    return _update(store, Task, task_id, changes)


# ---------- шаги ----------


def get_step(store: Database, step_id: int) -> Step:
    return _get(store, Step, step_id)


def get_step_by_number(store: Database, task_id: int, n: int) -> Step:
    steps = _select(store, Step, "task_id = ? AND n = ?", (task_id, n))
    if not steps:
        raise NotFound("step", f"{task_id}/{n}")
    return steps[0]


def list_steps(store: Database, task_id: int, statuses: tuple[str, ...] = ()) -> list[Step]:
    if not statuses:
        return _select(store, Step, "task_id = ?", (task_id,), order="position")
    where = f"task_id = ? AND {_in_clause('status', statuses)}"
    return _select(store, Step, where, (task_id, *statuses), order="position")


def create_step(store: Database, step: Step) -> Step:
    return _insert(store, step)


def update_step(store: Database, step_id: int, **changes: Any) -> Step:
    return _update(store, Step, step_id, changes)


def next_step_number(store: Database, task_id: int) -> int:
    rows = store.execute("SELECT MAX(n) AS n FROM steps WHERE task_id = ?", (task_id,))
    return (rows[0]["n"] or 0) + 1


def search_steps(store: Database, task_id: int, query: str, limit: int = 10) -> list[Step]:
    """Простой поиск по выводу и описанию шагов задачи (для инструмента recall)."""
    pattern = f"%{query}%"
    where = "task_id = ? AND (output LIKE ? OR outcome LIKE ? OR title LIKE ?)"
    return _select(store, Step, where, (task_id, pattern, pattern, pattern), "n", limit)


# ---------- события ----------


def get_event(store: Database, event_id: int) -> Event:
    return _get(store, Event, event_id)


def list_events(
    store: Database, task_id: int, after: int = 0, limit: int | None = None
) -> list[Event]:
    return _select(store, Event, "task_id = ? AND id > ?", (task_id, after), limit=limit)


def list_events_by_type(store: Database, task_id: int, event_type: str) -> list[Event]:
    return _select(store, Event, "task_id = ? AND type = ?", (task_id, event_type))


def create_event(store: Database, event: Event) -> Event:
    return _insert(store, event)


# ---------- токены доступа ----------


def get_api_token(store: Database, token_id: int) -> ApiToken:
    return _get(store, ApiToken, token_id)


def get_api_token_by_hash(store: Database, token_hash: str) -> ApiToken:
    tokens = _select(store, ApiToken, "token_hash = ?", (token_hash,))
    if not tokens:
        raise NotFound("api_token", "?")
    return tokens[0]


def list_api_tokens(store: Database) -> list[ApiToken]:
    return _select(store, ApiToken)


def create_api_token(store: Database, token: ApiToken) -> ApiToken:
    return _insert(store, token)


def update_api_token(store: Database, token_id: int, **changes: Any) -> ApiToken:
    return _update(store, ApiToken, token_id, changes)
