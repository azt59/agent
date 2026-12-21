"""Цикл выполнения задачи: план, затем шаги по одному, перепланирование при ошибке.

run_task() крутит явный while, пока задача в planning или running.
Всё состояние лежит в базе, поэтому процесс можно убить в любой момент.
"""

import time

from agent import db
from agent.calls import call_json
from agent.config import TaskSettings
from agent.context import build_context
from agent.control import apply_control, control_from_dict
from agent.errors import (
    LLMOutputError,
    LLMRequestError,
    LLMTransientError,
    RejectedByUser,
    ToolError,
)
from agent.events import EventType, log_event
from agent.handlers import HANDLERS, StepResult, context_request
from agent.lifecycle import create_steps, finish_task, planned_to_dict, wait_for_user
from agent.models import Step, Task
from agent.protocol import parse_plan
from agent.runtime import RunContext, project_workdir, task_settings, task_tools
from agent.states import transition_step, transition_task
from agent.tools import build_tools
from agent.util import now, seconds_since

STEP_ERRORS = (ToolError, LLMOutputError, LLMRequestError, LLMTransientError)
PLAN_ERRORS = (LLMOutputError, LLMRequestError, LLMTransientError)


def run_task(run: RunContext, task_id: int) -> Task:
    """Выполняет задачу, пока она не завершится или не встанет на ожидание."""
    task = db.get_task(run.store, task_id)
    if task.status == "queued":
        next_status = "running" if task.plan_version > 0 else "planning"
        task = transition_task(run.store, task, next_status, None, {})
    while task.status in ("planning", "running"):
        task = advance(run, db.get_task(run.store, task.id))
    return task


def advance(run: RunContext, task: Task) -> Task:
    """Один шаг цикла: проверки, затем план или очередной шаг."""
    settings = task_settings(task)
    if task.cancel_requested:
        return finish_task(run.store, task, "cancelled", "отменено пользователем")
    problem = check_limits(run, task, settings)
    if problem:
        return finish_task(run.store, task, "failed", problem)
    if task.pending:
        return resume_pending(run, task, settings)
    if task.status == "planning":
        return make_plan(run, task)
    if task.pause_requested:
        return transition_task(
            run.store,
            task,
            "paused",
            EventType.TASK_PAUSED,
            {"reason": "пауза по запросу"},
            {"pause_requested": False},
        )
    step = next_pending_step(run, task)
    if step is None:
        return finish_task(run.store, task, "done", last_output(run, task))
    return execute_step(run, task, step, settings)


def check_limits(run: RunContext, task: Task, settings: TaskSettings) -> str:
    done = db.list_steps(run.store, task.id, ("done",))
    if len(done) >= settings.max_steps:
        return f"превышен лимит шагов ({settings.max_steps})"
    if task.tokens_used > settings.max_tokens:
        return f"превышен лимит токенов ({settings.max_tokens})"
    if seconds_since(task.created_at) > settings.max_seconds:
        return f"превышено время задачи ({settings.max_seconds} с)"
    return ""


def resume_pending(run: RunContext, task: Task, settings: TaskSettings) -> Task:
    """Отложенное действие, которое ждало подтверждения (autonomy=strict)."""
    pending = task.pending
    task = db.update_task(run.store, task.id, pending={})
    if pending.get("kind") != "control":
        return task
    control = control_from_dict(pending["control"])
    if pending.get("approved"):
        step = db.get_step(run.store, pending["step_id"]) if pending.get("step_id") else None
        return apply_control(run.store, task, step, control, settings, approved_by_user=True)
    log_event(
        run.store,
        task.id,
        EventType.CONTROL_REJECTED,
        {"action": control.action, "why": "пользователь не разрешил"},
    )
    return task


def make_plan(run: RunContext, task: Task) -> Task:
    """Первый план или перепланирование: старые невыполненные шаги -> skipped."""
    is_replan = task.plan_version > 0
    tools = task_tools(task)
    next_n = db.next_step_number(run.store, task.id)
    request = context_request(run.store, run.config, task, "replan" if is_replan else "plan", None)
    request.error = task.replan_reason
    try:
        plan = call_json(
            run,
            task,
            None,
            request.purpose,
            build_context(request),
            lambda data: parse_plan(data, tools, next_n),
        )
    except PLAN_ERRORS as error:
        return finish_task(run.store, task, "failed", f"не удалось составить план: {error}")
    version = task.plan_version + 1
    with run.store.transaction():
        # Отброшенные шаги перечислены в plan_created, отдельные записи не нужны.
        skipped = db.list_steps(run.store, task.id, ("pending",))
        for old in skipped:
            transition_step(run.store, old, "skipped", None, {})
        create_steps(run.store, task, plan.steps, version, [float(s.n) for s in plan.steps])
        task = db.update_task(
            run.store,
            task.id,
            plan_version=version,
            replans=task.replans + int(is_replan),
            replan_reason="",
        )
        plan_data = {
            "version": version,
            "thoughts": plan.thoughts,
            "reason": request.error or "первый план",
            "skipped": [old.n for old in skipped],
            "steps": planned_to_dict(plan.steps),
        }
        task = transition_task(run.store, task, "running", EventType.PLAN_CREATED, plan_data)
    return task


def next_pending_step(run: RunContext, task: Task) -> Step | None:
    pending = db.list_steps(run.store, task.id, ("pending",))
    return pending[0] if pending else None


def last_output(run: RunContext, task: Task) -> str:
    done = db.list_steps(run.store, task.id, ("done",))
    return done[-1].output if done else "План выполнен."


def execute_step(run: RunContext, task: Task, step: Step, settings: TaskSettings) -> Task:
    step, started = transition_step(
        run.store,
        step,
        "running",
        EventType.STEP_STARTED,
        {
            "kind": step.kind,
            "tool": step.tool,
            "args": step.args,
            "description": step.description,
            "attempt": step.attempts + 1,
        },
        {"attempts": step.attempts + 1, "started_at": now()},
    )
    began = time.monotonic()
    try:
        result = HANDLERS[step.kind].execute(run, task, step)
    except STEP_ERRORS as error:
        return handle_step_failure(run, task, step, error, settings, started.id)
    if result.wait is not None:
        # Шаг снова ждёт своей очереди; что именно он ждёт — в событии waiting_user.
        transition_step(run.store, step, "pending", None, {}, {"attempts": step.attempts - 1})
        return wait_for_user(run.store, db.get_task(run.store, task.id), result.wait)
    elapsed_ms = int((time.monotonic() - began) * 1000)
    return complete_step(run, task, step, result, settings, started.id, elapsed_ms)


def complete_step(
    run: RunContext,
    task: Task,
    step: Step,
    result: StepResult,
    settings: TaskSettings,
    call_id: int,
    elapsed_ms: int,
) -> Task:
    outcome = result.outcome
    if len(result.output) > settings.output_limit:
        path = save_large_output(run, task, step, result.output)
        outcome = f"{outcome} Полный вывод в файле {path}."
    transition_step(
        run.store,
        step,
        "done",
        EventType.STEP_FINISHED,
        {
            "kind": step.kind,
            "outcome": outcome,
            "output": result.output[:2000],
            "output_size": len(result.output),
            "ms": elapsed_ms,
            **result.details,
        },
        {"output": result.output, "outcome": outcome, "error": "", "finished_at": now()},
        call_id=call_id,
    )
    task = db.get_task(run.store, task.id)
    for note in result.notes:
        task = db.update_task(run.store, task.id, notes=f"{task.notes}\n{note}".strip())
    if result.answer is not None:
        return finish_task(run.store, task, "done", result.answer)
    if result.control is not None:
        task = apply_control(run.store, task, step, result.control, settings)
    if settings.step_mode and task.status == "running":
        task = transition_task(
            run.store, task, "paused", EventType.TASK_PAUSED, {"reason": "пошаговый режим"}
        )
    return task


def save_large_output(run: RunContext, task: Task, step: Step, output: str) -> str:
    """Большой вывод — в файл рабочей папки, модель читает его через read_file."""
    relative = f".outputs/task_{task.id}_step_{step.n}.txt"
    path = project_workdir(run.config, task.project_id) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(output, encoding="utf-8")
    return relative


def handle_step_failure(
    run: RunContext,
    task: Task,
    step: Step,
    error: Exception,
    settings: TaskSettings,
    call_id: int,
) -> Task:
    """Повтор, если можно; иначе перепланирование; иначе задача падает."""
    if is_retryable(step, error) and step.attempts < settings.step_attempts:
        transition_step(
            run.store,
            step,
            "pending",
            EventType.STEP_FAILED,
            {"error": str(error), "retry": True},
            {"error": str(error)},
            call_id,
        )
        return db.get_task(run.store, task.id)
    transition_step(
        run.store,
        step,
        "failed",
        EventType.STEP_FAILED,
        {"error": str(error), "retry": False},
        {"error": str(error), "finished_at": now()},
        call_id,
    )
    task = db.get_task(run.store, task.id)
    if isinstance(error, LLMRequestError):
        return finish_task(run.store, task, "failed", f"модель недоступна: {error}")
    if task.replans >= settings.max_replans:
        return finish_task(
            run.store, task, "failed", f"шаг {step.n} «{step.title}» не удался: {error}"
        )
    reason = f"шаг {step.n} «{step.title}» не удался: {error}"
    # Ошибка уже записана в step_failed, причина попадёт в plan_created.
    return transition_task(run.store, task, "planning", None, {}, {"replan_reason": reason})


def is_retryable(step: Step, error: Exception) -> bool:
    """Повторяем только упавшие идемпотентные инструменты. Ошибки модели уже повторены."""
    if step.kind != "tool" or isinstance(error, RejectedByUser):
        return False
    tool = build_tools().get(step.tool)
    return isinstance(error, ToolError) and tool is not None and tool.idempotent
