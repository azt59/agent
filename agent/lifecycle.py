"""Общие действия над задачей: дождаться пользователя, завершить, сохранить шаги плана."""

from dataclasses import asdict

from agent import db
from agent.db import Database
from agent.events import EventType, log_event
from agent.models import Message, Step, Task
from agent.protocol import PlannedStep
from agent.states import transition_task
from agent.util import now


def wait_for_user(store: Database, task: Task, pending: dict) -> Task:
    """Переводит задачу в waiting_user. pending — что именно она ждёт."""
    with store.transaction():
        task = transition_task(store, task, "waiting_user", pending["text"], {"pending": pending})
        log_event(store, task.id, EventType.WAITING_USER, pending, pending.get("step_id"))
    return task


def finish_task(store: Database, task: Task, status: str, text: str) -> Task:
    """Завершает задачу (done, failed, cancelled) и пишет ответ в её чат."""
    changes = {"result": text} if status == "done" else {"error": text}
    changes.update(pending={}, cancel_requested=False, pause_requested=False)
    with store.transaction():
        task = transition_task(store, task, status, text[:200], changes)
        if task.chat_id is not None:
            reply = text if status == "done" else _failure_text(status, text)
            db.create_message(
                store,
                Message(
                    id=None,
                    chat_id=task.chat_id,
                    role="agent",
                    text=reply,
                    task_id=task.id,
                    created_at=now(),
                ),
            )
        log_event(
            store,
            task.id,
            EventType.TASK_FINISHED,
            {"status": status, "text": text, "tokens_used": task.tokens_used},
        )
    return task


def _failure_text(status: str, text: str) -> str:
    if status == "cancelled":
        return "Задача отменена."
    return f"Не получилось выполнить задачу: {text}"


def create_steps(
    store: Database,
    task: Task,
    planned: list[PlannedStep],
    plan_version: int,
    positions: list[float],
) -> list[Step]:
    """Сохраняет шаги плана в заданных позициях выполнения."""
    steps = []
    for item, position in zip(planned, positions, strict=True):
        steps.append(
            db.create_step(
                store,
                Step(
                    id=None,
                    task_id=task.id,
                    plan_version=plan_version,
                    n=item.n,
                    position=position,
                    title=item.title,
                    description=item.description,
                    kind=item.kind,
                    tool=item.tool,
                    args=item.args,
                    instruction=item.instruction,
                    uses=item.uses,
                ),
            )
        )
    return steps


def planned_to_dict(planned: list[PlannedStep]) -> list[dict]:
    return [asdict(item) for item in planned]
