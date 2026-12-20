"""Dataclass на каждую таблицу. Поля совпадают с колонками один в один.

JSON_FIELDS — колонки, которые в базе лежат JSON-строкой, а в коде
являются dict или list. Перевод делает только db.py.
"""

from dataclasses import dataclass, field
from typing import ClassVar

TASK_ACTIVE_STATUSES = ("queued", "planning", "running", "waiting_user", "paused")
TASK_FINAL_STATUSES = ("done", "failed", "cancelled")
STEP_KINDS = ("tool", "llm", "ask_user", "finish")


@dataclass
class Project:
    TABLE: ClassVar[str] = "projects"
    JSON_FIELDS: ClassVar[tuple[str, ...]] = ("config",)
    id: int | None
    name: str
    instructions: str = ""
    config: dict = field(default_factory=dict)
    notes: str = ""
    created_at: str = ""
    archived_at: str | None = None


@dataclass
class Chat:
    TABLE: ClassVar[str] = "chats"
    JSON_FIELDS: ClassVar[tuple[str, ...]] = ()
    id: int | None
    project_id: int
    title: str
    created_at: str = ""
    archived_at: str | None = None


@dataclass
class Message:
    TABLE: ClassVar[str] = "messages"
    JSON_FIELDS: ClassVar[tuple[str, ...]] = ()
    id: int | None
    chat_id: int
    role: str
    text: str
    task_id: int | None = None
    created_at: str = ""


@dataclass
class Task:
    """Задача. pending — то, чего ждёт задача в статусе waiting_user:
    {"kind": "question" | "approval" | "interrupted" | "control", "text": ..., ...}.
    replies — ответы пользователя [{"question", "answer"}], всегда в контексте.
    """

    TABLE: ClassVar[str] = "tasks"
    JSON_FIELDS: ClassVar[tuple[str, ...]] = ("config", "pins", "pending", "replies")
    id: int | None
    project_id: int
    goal: str
    chat_id: int | None = None
    status: str = "queued"
    plan_version: int = 0
    replans: int = 0
    inserted_steps: int = 0
    tokens_used: int = 0
    replan_reason: str = ""
    result: str = ""
    error: str = ""
    notes: str = ""
    config: dict = field(default_factory=dict)
    pins: list = field(default_factory=list)
    pending: dict = field(default_factory=dict)
    replies: list = field(default_factory=list)
    cancel_requested: bool = False
    pause_requested: bool = False
    created_at: str = ""
    updated_at: str = ""


@dataclass
class Step:
    """Шаг плана. n — номер для людей и ссылок (step:N), уникален в задаче.
    position — порядок выполнения: вставленные шаги получают дробную позицию."""

    TABLE: ClassVar[str] = "steps"
    JSON_FIELDS: ClassVar[tuple[str, ...]] = ("args", "uses")
    id: int | None
    task_id: int
    plan_version: int
    n: int
    position: float
    title: str
    description: str
    kind: str
    tool: str = ""
    args: dict = field(default_factory=dict)
    instruction: str = ""
    uses: list = field(default_factory=list)
    status: str = "pending"
    outcome: str = ""
    output: str = ""
    error: str = ""
    attempts: int = 0
    approved: bool = False
    started_at: str | None = None
    finished_at: str | None = None


@dataclass
class Event:
    """Запись журнала. task_id пуст у событий вне задач (проекты, чаты, вход)."""

    TABLE: ClassVar[str] = "events"
    JSON_FIELDS: ClassVar[tuple[str, ...]] = ("data",)
    id: int | None
    task_id: int | None
    type: str
    data: dict = field(default_factory=dict)
    step_id: int | None = None
    call_id: int | None = None
    ts: str = ""


@dataclass
class ApiToken:
    TABLE: ClassVar[str] = "api_tokens"
    JSON_FIELDS: ClassVar[tuple[str, ...]] = ()
    id: int | None
    name: str
    token_hash: str
    created_at: str = ""
    last_used_at: str | None = None
    revoked_at: str | None = None
