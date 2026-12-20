"""Сервисные функции: всё, что делает пользователь через API.

Обработчики HTTP только разбирают запрос и вызывают функцию отсюда.
wake — сигнал воркерам «есть работа» (Workers.submit), передаётся явно.
"""

import time
from collections.abc import Callable

from agent import db
from agent.config import Config, TaskSettings, merge_task_settings, settings_to_dict
from agent.context import build_context
from agent.db import Database
from agent.errors import Conflict, ValidationError
from agent.events import EventType, log_event
from agent.handlers import context_request
from agent.lifecycle import finish_task
from agent.models import TASK_ACTIVE_STATUSES, Chat, Message, Project, Task
from agent.states import transition_step, transition_task
from agent.util import now

Wake = Callable[[int], None]
DEFAULT_PROJECT_ID = 1
CANCEL_WAIT_SECONDS = 30


# ---------- проекты ----------


def create_project(
    store: Database, actor: str, name: str, instructions: str, config: dict
) -> Project:
    merge_task_settings(TaskSettings(), config)
    project = db.create_project(
        store,
        Project(
            id=None,
            name=_required(name, "name"),
            instructions=instructions,
            config=config,
            created_at=now(),
        ),
    )
    _audit(store, actor, EventType.PROJECT_CHANGED, "create", project.id, {"name": name})
    return project


def update_project(store: Database, actor: str, project_id: int, changes: dict) -> Project:
    allowed = {"name", "instructions", "config", "notes"}
    _check_keys(changes, allowed)
    if "config" in changes:
        merge_task_settings(TaskSettings(), changes["config"])
    project = db.update_project(store, db.get_project(store, project_id).id, **changes)
    _audit(
        store, actor, EventType.PROJECT_CHANGED, "update", project_id, {"fields": sorted(changes)}
    )
    return project


def delete_project(store: Database, actor: str, project_id: int, hard: bool, cancel: bool) -> None:
    if project_id == DEFAULT_PROJECT_ID:
        raise Conflict("служебный проект default удалить нельзя")
    db.get_project(store, project_id)
    _stop_active_tasks(store, db.list_tasks(store, project_id=project_id), cancel)
    if hard:
        db.delete_project(store, project_id)
    else:
        db.update_project(store, project_id, archived_at=now())
    _audit(store, actor, EventType.PROJECT_CHANGED, "delete", project_id, {"hard": hard})


def restore_project(store: Database, actor: str, project_id: int) -> Project:
    project = db.update_project(store, db.get_project(store, project_id).id, archived_at=None)
    _audit(store, actor, EventType.PROJECT_CHANGED, "restore", project_id, {})
    return project


# ---------- чаты ----------


def create_chat(store: Database, actor: str, project_id: int, title: str) -> Chat:
    project = db.get_project(store, project_id)
    if project.archived_at is not None:
        raise Conflict("проект в архиве")
    chat = db.create_chat(
        store, Chat(id=None, project_id=project.id, title=title or "Новый чат", created_at=now())
    )
    _audit(store, actor, EventType.CHAT_CHANGED, "create", chat.id, {"project_id": project_id})
    return chat


def update_chat(store: Database, actor: str, chat_id: int, changes: dict) -> Chat:
    _check_keys(changes, {"title", "project_id"})
    if "project_id" in changes:
        db.get_project(store, changes["project_id"])
    chat = db.update_chat(store, db.get_chat(store, chat_id).id, **changes)
    _audit(store, actor, EventType.CHAT_CHANGED, "update", chat_id, {"fields": sorted(changes)})
    return chat


def delete_chat(store: Database, actor: str, chat_id: int, hard: bool, cancel: bool) -> None:
    db.get_chat(store, chat_id)
    _stop_active_tasks(store, db.list_tasks(store, chat_id=chat_id), cancel)
    if hard:
        db.delete_chat(store, chat_id)
    else:
        db.update_chat(store, chat_id, archived_at=now())
    _audit(store, actor, EventType.CHAT_CHANGED, "delete", chat_id, {"hard": hard})


def restore_chat(store: Database, actor: str, chat_id: int) -> Chat:
    chat = db.update_chat(store, db.get_chat(store, chat_id).id, archived_at=None)
    _audit(store, actor, EventType.CHAT_CHANGED, "restore", chat_id, {})
    return chat


def post_message(
    store: Database, config: Config, wake: Wake, chat_id: int, text: str
) -> tuple[Message, Task]:
    """Сообщение пользователя в чате создаёт одну задачу."""
    chat = db.get_chat(store, chat_id)
    if chat.archived_at is not None:
        raise Conflict("чат в архиве")
    busy = db.list_tasks(store, chat_id=chat_id, statuses=TASK_ACTIVE_STATUSES)
    if busy:
        raise Conflict(f"в чате уже идёт задача {busy[0].id}: дождитесь её или отмените")
    with store.transaction():
        task = _new_task(store, config, chat.project_id, chat.id, _required(text, "text"), {})
        message = db.create_message(
            store,
            Message(
                id=None, chat_id=chat.id, role="user", text=text, task_id=task.id, created_at=now()
            ),
        )
        log_event(store, task.id, EventType.USER_MESSAGE, {"text": text, "message_id": message.id})
    wake(task.id)
    return message, task


# ---------- задачи ----------


def create_task(
    store: Database, config: Config, wake: Wake, goal: str, request_config: dict
) -> Task:
    """Разовая задача без чата: попадает в служебный проект default."""
    task = _new_task(
        store, config, DEFAULT_PROJECT_ID, None, _required(goal, "goal"), request_config
    )
    wake(task.id)
    return task


def _new_task(
    store: Database,
    config: Config,
    project_id: int,
    chat_id: int | None,
    goal: str,
    request_config: dict,
) -> Task:
    """Конфиг задачи: умолчания сервера, затем config проекта, затем запрос."""
    project = db.get_project(store, project_id)
    settings = merge_task_settings(config.task_defaults, project.config)
    settings = merge_task_settings(settings, request_config)
    stamp = now()
    with store.transaction():
        task = db.create_task(
            store,
            Task(
                id=None,
                project_id=project_id,
                chat_id=chat_id,
                goal=goal,
                config=settings_to_dict(settings),
                created_at=stamp,
                updated_at=stamp,
            ),
        )
        log_event(
            store,
            task.id,
            EventType.TASK_CREATED,
            {
                "goal": goal,
                "config": task.config,
                "sources": {
                    "server": settings_to_dict(config.task_defaults),
                    "project": project.config,
                    "request": request_config,
                },
            },
        )
    return task


def reply_task(store: Database, wake: Wake, task_id: int, text: str, approve: bool | None) -> Task:
    """Ответ на вопрос агента или решение по подтверждению."""
    task = db.get_task(store, task_id)
    if task.status != "waiting_user":
        raise Conflict(f"задача {task_id} не ждёт ответа (статус {task.status})")
    pending = dict(task.pending)
    kind = pending.get("kind")
    if kind in ("approval", "control") and approve is None:
        raise ValidationError("нужно поле approve: true или false")
    answer = text or ("да" if approve else "нет")
    reply = {
        "question": pending.get("text", ""),
        "answer": answer,
        "step_id": pending.get("step_id"),
        "approved": approve,
    }
    changes: dict = {"replies": [*task.replies, reply], "pending": {}}
    if kind == "control":
        changes["pending"] = {**pending, "approved": approve}
    with store.transaction():
        if kind == "approval" and approve:
            db.update_step(store, pending["step_id"], approved=True)
        log_event(store, task.id, EventType.USER_REPLIED, reply, pending.get("step_id"))
        task = transition_task(store, task, "queued", "пользователь ответил", changes)
    wake(task.id)
    return task


def cancel_task(store: Database, task_id: int) -> Task:
    """Ждущая задача отменяется сразу, идущая — перед следующим шагом."""
    task = db.get_task(store, task_id)
    if task.status in ("queued", "waiting_user", "paused"):
        return finish_task(store, task, "cancelled", "отменено пользователем")
    if task.status in ("planning", "running"):
        return db.update_task(store, task.id, cancel_requested=True)
    raise Conflict(f"задача уже завершена ({task.status})")


def pause_task(store: Database, task_id: int) -> Task:
    task = db.get_task(store, task_id)
    if task.status not in ("queued", "planning", "running"):
        raise Conflict(f"паузу можно поставить только идущей задаче (статус {task.status})")
    return db.update_task(store, task.id, pause_requested=True)


def resume_task(store: Database, wake: Wake, task_id: int) -> Task:
    task = db.get_task(store, task_id)
    if task.status != "paused":
        return db.update_task(store, task.id, pause_requested=False)
    task = transition_task(store, task, "queued", "продолжить по запросу")
    wake(task.id)
    return task


def retry_step(store: Database, wake: Wake, task_id: int, n: int) -> Task:
    """Перезапуск упавшего шага: шаг снова pending, упавшая задача снова в очереди."""
    task = db.get_task(store, task_id)
    step = db.get_step_by_number(store, task_id, n)
    if step.status != "failed":
        raise Conflict(f"перезапустить можно только упавший шаг (статус {step.status})")
    if task.status not in ("failed", "paused"):
        raise Conflict(f"задача должна быть failed или paused (статус {task.status})")
    with store.transaction():
        transition_step(
            store,
            step,
            "pending",
            EventType.STEP_RESET,
            {"by": "user"},
            {"attempts": 0, "error": ""},
        )
        task = transition_task(store, task, "queued", f"перезапуск шага {n}", {"error": ""})
    wake(task.id)
    return task


def task_view(store: Database, task_id: int) -> dict:
    task = db.get_task(store, task_id)
    return {"task": task, "steps": db.list_steps(store, task.id)}


def task_summary(store: Database, task_id: int) -> str:
    """План и ход работы обычным текстом, строка на шаг."""
    task = db.get_task(store, task_id)
    lines = [f"Задача {task.id}: {task.goal}", f"Статус: {task.status}"]
    for step in db.list_steps(store, task.id):
        detail = step.outcome or step.error or step.description
        lines.append(f"{step.n}. [{step.status}] {step.title} — {detail}")
    if task.result:
        lines.append(f"Итог: {task.result}")
    if task.error:
        lines.append(f"Ошибка: {task.error}")
    return "\n".join(lines)


def preview_context(store: Database, config: Config, task_id: int, n: int | None) -> dict:
    """Какой промпт получит модель на шаге n, без вызова модели."""
    task = db.get_task(store, task_id)
    step = db.get_step_by_number(store, task_id, n) if n is not None else None
    purpose = "plan" if step is None else ("finish" if step.kind == "finish" else "step")
    built = build_context(context_request(store, config, task, purpose, step))
    return {"purpose": purpose, "layers": built.layout(), "messages": built.messages}


# ---------- помощники ----------


def _stop_active_tasks(store: Database, tasks: list[Task], cancel: bool) -> None:
    active = [task for task in tasks if task.status in TASK_ACTIVE_STATUSES]
    if not active:
        return
    if not cancel:
        ids = ", ".join(str(task.id) for task in active)
        raise Conflict(f"есть активные задачи: {ids}. Повторите с ?cancel=true")
    for task in active:
        cancel_task(store, task.id)
    deadline = time.monotonic() + CANCEL_WAIT_SECONDS
    while time.monotonic() < deadline:
        statuses = [db.get_task(store, task.id).status for task in active]
        if not any(status in TASK_ACTIVE_STATUSES for status in statuses):
            return
        time.sleep(0.5)
    raise Conflict("задачи не остановились за 30 с, повторите позже")


def _audit(
    store: Database, actor: str, event_type: EventType, action: str, object_id: int, data: dict
) -> None:
    log_event(
        store, None, event_type, {"actor": actor, "action": action, "object_id": object_id, **data}
    )


def _required(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"поле {name} обязательно")
    return value.strip()


def _check_keys(changes: dict, allowed: set[str]) -> None:
    unknown = set(changes) - allowed
    if unknown:
        raise ValidationError(f"нельзя менять поля {sorted(unknown)}")
    if not changes:
        raise ValidationError("нет полей для изменения")
