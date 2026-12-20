"""Журнал событий. log_event — единственный способ что-то записать в журнал."""

import json
import logging
from dataclasses import dataclass
from enum import StrEnum

from agent import db
from agent.db import Database
from agent.models import Event
from agent.util import now

log = logging.getLogger("agent")


class EventType(StrEnum):
    TASK_CREATED = "task_created"
    STATUS = "status"
    PLAN_CREATED = "plan_created"
    LLM_REQUEST = "llm_request"
    LLM_RESPONSE = "llm_response"
    LLM_ERROR = "llm_error"
    STEP_STARTED = "step_started"
    STEP_FINISHED = "step_finished"
    STEP_FAILED = "step_failed"
    STEP_SKIPPED = "step_skipped"
    STEP_INTERRUPTED = "step_interrupted"
    STEP_WAITING = "step_waiting"
    STEP_RESET = "step_reset"
    CONTROL_APPLIED = "control_applied"
    CONTROL_REJECTED = "control_rejected"
    WAITING_USER = "waiting_user"
    USER_MESSAGE = "user_message"
    USER_REPLIED = "user_replied"
    TASK_FINISHED = "task_finished"
    ERROR = "error"
    PROJECT_CHANGED = "project_changed"
    CHAT_CHANGED = "chat_changed"
    TOKEN_CHANGED = "token_changed"
    LOGIN = "login"
    LOGIN_FAILED = "login_failed"


@dataclass(frozen=True)
class EventMeta:
    """Как событие показывает страница отладки: знак, цвет полосы и фильтр."""

    sign: str
    color: str
    group: str


# Один источник правды для бекенда и страницы (GET /meta/event-types).
EVENT_META: dict[EventType, EventMeta] = {
    EventType.TASK_CREATED: EventMeta("◆", "gray", "state"),
    EventType.STATUS: EventMeta("◆", "gray", "state"),
    EventType.PLAN_CREATED: EventMeta("◆", "gray", "state"),
    EventType.LLM_REQUEST: EventMeta("→ LLM", "blue", "llm"),
    EventType.LLM_RESPONSE: EventMeta("← LLM", "violet", "llm"),
    EventType.LLM_ERROR: EventMeta("!", "red", "errors"),
    EventType.STEP_STARTED: EventMeta("→ инструмент", "green", "tools"),
    EventType.STEP_FINISHED: EventMeta("← инструмент", "teal", "tools"),
    EventType.STEP_FAILED: EventMeta("!", "red", "errors"),
    EventType.STEP_SKIPPED: EventMeta("◆", "gray", "state"),
    EventType.STEP_INTERRUPTED: EventMeta("!", "red", "errors"),
    EventType.STEP_WAITING: EventMeta("◆", "amber", "state"),
    EventType.STEP_RESET: EventMeta("◆", "gray", "state"),
    EventType.CONTROL_APPLIED: EventMeta("◆", "gray", "state"),
    EventType.CONTROL_REJECTED: EventMeta("!", "red", "errors"),
    EventType.WAITING_USER: EventMeta("◆", "amber", "state"),
    EventType.USER_MESSAGE: EventMeta("← пользователь", "amber", "state"),
    EventType.USER_REPLIED: EventMeta("← пользователь", "amber", "state"),
    EventType.TASK_FINISHED: EventMeta("◆", "gray", "state"),
    EventType.ERROR: EventMeta("!", "red", "errors"),
    EventType.PROJECT_CHANGED: EventMeta("◆", "gray", "state"),
    EventType.CHAT_CHANGED: EventMeta("◆", "gray", "state"),
    EventType.TOKEN_CHANGED: EventMeta("◆", "gray", "state"),
    EventType.LOGIN: EventMeta("◆", "gray", "state"),
    EventType.LOGIN_FAILED: EventMeta("!", "red", "errors"),
}


def log_event(
    store: Database,
    task_id: int | None,
    event_type: EventType,
    data: dict,
    step_id: int | None = None,
    call_id: int | None = None,
) -> Event:
    """Пишет событие в таблицу events и одну строку в лог процесса."""
    event = db.create_event(
        store,
        Event(
            id=None,
            task_id=task_id,
            type=event_type.value,
            data=data,
            step_id=step_id,
            call_id=call_id,
            ts=now(),
        ),
    )
    log.info("task=%s step=%s %s %s", task_id, step_id, event_type.value, _short(data))
    return event


def _short(data: dict) -> str:
    text = json.dumps(data, ensure_ascii=False)
    return text if len(text) <= 200 else text[:200] + "…"
