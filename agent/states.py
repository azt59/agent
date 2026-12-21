"""Переходы состояний задачи и шага. Единственный способ сменить status.

Каждый переход проверяется по таблице, пишется в базу и в журнал
в одной транзакции.
"""

from typing import Any

from agent import db
from agent.db import Database
from agent.errors import Conflict
from agent.events import EventType, log_event
from agent.models import Event, Step, Task
from agent.util import now

TASK_TRANSITIONS: dict[str, set[str]] = {
    "queued": {"planning", "running", "cancelled"},
    "planning": {"running", "waiting_user", "failed", "cancelled", "queued"},
    "running": {"waiting_user", "planning", "paused", "done", "failed", "cancelled", "queued"},
    "waiting_user": {"queued", "cancelled"},
    "paused": {"queued", "cancelled"},
    "failed": {"queued"},
}

STEP_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"running", "skipped"},
    "running": {"done", "failed", "pending", "skipped"},
    "failed": {"pending"},
}


def transition_task(
    store: Database,
    task: Task,
    new_status: str,
    event_type: EventType | None,
    data: dict,
    changes: dict[str, Any] | None = None,
    step_id: int | None = None,
) -> Task:
    """Меняет статус задачи и пишет одно событие о действии, которое его сменило.

    В данные события добавляется поле status — по нему страница меняет ярлычок.
    event_type=None — переход виден по следующему событию (например, задача
    начала работу и сразу пошёл запрос к модели), отдельная запись не нужна.
    changes — другие поля задачи, которые меняются вместе со статусом."""
    allowed = TASK_TRANSITIONS.get(task.status, set())
    if new_status not in allowed:
        raise Conflict(f"задача {task.id}: переход {task.status} -> {new_status} запрещён")
    with store.transaction():
        updated = db.update_task(
            store, task.id, status=new_status, updated_at=now(), **(changes or {})
        )
        if event_type is not None:
            log_event(store, task.id, event_type, {**data, "status": new_status}, step_id)
    return updated


def transition_step(
    store: Database,
    step: Step,
    new_status: str,
    event_type: EventType | None,
    data: dict,
    changes: dict[str, Any] | None = None,
    call_id: int | None = None,
) -> tuple[Step, Event | None]:
    """Меняет статус шага и пишет событие event_type (None — без записи, как у задачи).
    Возвращает и событие: его id связывает начало вызова инструмента с концом (call_id)."""
    allowed = STEP_TRANSITIONS.get(step.status, set())
    if new_status not in allowed:
        raise Conflict(f"шаг {step.n}: переход {step.status} -> {new_status} запрещён")
    event = None
    with store.transaction():
        updated = db.update_step(store, step.id, status=new_status, **(changes or {}))
        if event_type is not None:
            event = log_event(
                store,
                step.task_id,
                event_type,
                {"n": step.n, "title": step.title, **data, "status": new_status},
                step_id=step.id,
                call_id=call_id,
            )
    return updated, event
