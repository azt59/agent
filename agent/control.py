"""Управляющие действия модели. Модель предлагает, бекенд проверяет и применяет.

Всё, что может случиться, перечислено здесь: таблица уровней свободы,
проверка ограничений и применение каждого действия.
"""

from dataclasses import asdict

from agent import db
from agent.config import TaskSettings
from agent.db import Database
from agent.events import EventType, log_event
from agent.lifecycle import create_steps, finish_task, planned_to_dict, wait_for_user
from agent.models import Step, Task
from agent.protocol import CONTROL_ACTIONS, Control, PlannedStep
from agent.states import transition_step, transition_task

# Какие действия применяются без подтверждения пользователя на каждом уровне.
AUTONOMY_ACTIONS: dict[str, set[str]] = {
    "strict": {"continue", "ask_user"},
    "normal": set(CONTROL_ACTIONS),
}


def control_to_dict(control: Control) -> dict:
    return asdict(control)


def control_from_dict(data: dict) -> Control:
    steps = [PlannedStep(**item) for item in data.get("steps", [])]
    return Control(**{**data, "steps": steps})


def check_control(
    store: Database, task: Task, step: Step | None, control: Control, settings: TaskSettings
) -> str:
    """Текст нарушения или пустая строка, если действие можно применить."""
    if control.action == "insert_steps":
        return _check_insert(store, task, step, control, settings)
    if control.action == "skip_steps":
        for n in control.skip:
            target = _find_step(store, task, n)
            if target is None or target.status != "pending":
                return f"шаг {n} нельзя пропустить: можно только невыполненные шаги"
    if control.action == "replan" and task.replans >= settings.max_replans:
        return f"исчерпан лимит перепланирований ({settings.max_replans})"
    return ""


def _check_insert(
    store: Database, task: Task, step: Step | None, control: Control, settings: TaskSettings
) -> str:
    after = _find_step(store, task, control.after)
    if after is None:
        return f"шага {control.after} нет"
    if step is not None and after.position < step.position:
        return "вставлять шаги можно только после текущего шага"
    if task.inserted_steps + len(control.steps) > settings.max_inserted:
        return f"превышен лимит вставленных шагов ({settings.max_inserted})"
    active = [s for s in db.list_steps(store, task.id) if s.status != "skipped"]
    if len(active) + len(control.steps) > settings.max_steps:
        return f"превышен лимит шагов ({settings.max_steps})"
    return ""


def _find_step(store: Database, task: Task, n: int) -> Step | None:
    for candidate in db.list_steps(store, task.id):
        if candidate.n == n:
            return candidate
    return None


def apply_control(
    store: Database,
    task: Task,
    step: Step | None,
    control: Control,
    settings: TaskSettings,
    approved_by_user: bool = False,
) -> Task:
    """Применяет действие или откладывает его до подтверждения (autonomy=strict)."""
    if control.action == "continue":
        return task
    if not approved_by_user and control.action not in AUTONOMY_ACTIONS[settings.autonomy]:
        text = f"Агент хочет выполнить действие {control.action}: {control.reason}. Разрешить?"
        pending = {
            "kind": "control",
            "text": text,
            "control": control_to_dict(control),
            "step_id": step.id if step else None,
        }
        return wait_for_user(store, task, pending)
    problem = check_control(store, task, step, control, settings)
    step_id = step.id if step else None
    if problem:
        log_event(
            store,
            task.id,
            EventType.CONTROL_REJECTED,
            {"action": control.action, "why": problem, "control": control_to_dict(control)},
            step_id,
        )
        return task
    log_event(
        store,
        task.id,
        EventType.CONTROL_APPLIED,
        {"action": control.action, "reason": control.reason, "control": control_to_dict(control)},
        step_id,
    )
    return _dispatch(store, task, control)


def _dispatch(store: Database, task: Task, control: Control) -> Task:
    if control.action == "insert_steps":
        return insert_steps(store, task, control)
    if control.action == "skip_steps":
        return skip_steps(store, task, control)
    if control.action == "replan":
        return transition_task(
            store, task, "planning", control.reason, {"replan_reason": control.reason}
        )
    if control.action == "ask_user":
        return wait_for_user(
            store, task, {"kind": "question", "text": control.question, "step_id": None}
        )
    if control.action == "finish":
        return finish_task(store, task, "done", control.answer)
    return finish_task(store, task, "failed", control.reason)


def insert_steps(store: Database, task: Task, control: Control) -> Task:
    """Вставляет шаги после шага control.after: дробные позиции между соседями."""
    ordered = db.list_steps(store, task.id)
    index = next(i for i, s in enumerate(ordered) if s.n == control.after)
    start = ordered[index].position
    end = ordered[index + 1].position if index + 1 < len(ordered) else start + 1
    count = len(control.steps)
    positions = [start + (end - start) * (i + 1) / (count + 1) for i in range(count)]
    version = task.plan_version + 1
    with store.transaction():
        create_steps(store, task, control.steps, version, positions)
        task = db.update_task(
            store, task.id, plan_version=version, inserted_steps=task.inserted_steps + count
        )
        log_event(
            store,
            task.id,
            EventType.PLAN_CREATED,
            {
                "version": version,
                "reason": control.reason,
                "change": "insert_steps",
                "steps": planned_to_dict(control.steps),
            },
        )
    return task


def skip_steps(store: Database, task: Task, control: Control) -> Task:
    version = task.plan_version + 1
    with store.transaction():
        for n in control.skip:
            target = db.get_step_by_number(store, task.id, n)
            transition_step(
                store, target, "skipped", EventType.STEP_SKIPPED, {"reason": control.reason}
            )
        task = db.update_task(store, task.id, plan_version=version)
        log_event(
            store,
            task.id,
            EventType.PLAN_CREATED,
            {
                "version": version,
                "reason": control.reason,
                "change": "skip_steps",
                "skipped": control.skip,
            },
        )
    return task
