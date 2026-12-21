"""Пул воркеров и восстановление после перезапуска.

HTTP-обработчики только пишут в базу и будят воркер через submit().
Если сигнал потерян, воркер всё равно найдёт задачу опросом базы.
"""

import logging
import queue
import threading
import traceback

from agent import db
from agent.errors import AgentError
from agent.events import EventType, log_event
from agent.lifecycle import finish_task, wait_for_user
from agent.models import TASK_FINAL_STATUSES
from agent.runner import run_task
from agent.runtime import RunContext, task_tools
from agent.states import transition_step, transition_task

log = logging.getLogger("agent")


class Workers:
    def __init__(self, run: RunContext, count: int, poll_seconds: float) -> None:
        self.run = run
        self.count = count
        self.poll_seconds = poll_seconds
        self.signals: queue.Queue[int] = queue.Queue()
        self.active: set[int] = set()
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.threads: list[threading.Thread] = []

    def start(self) -> None:
        for index in range(self.count):
            thread = threading.Thread(target=self._loop, name=f"worker-{index}", daemon=True)
            thread.start()
            self.threads.append(thread)

    def stop(self) -> None:
        self.stopped.set()
        for thread in self.threads:
            thread.join(timeout=5)

    def submit(self, task_id: int) -> None:
        """Сигнал «есть работа». Сам по себе ничего не выполняет."""
        self.signals.put(task_id)

    def busy_count(self) -> int:
        with self.lock:
            return len(self.active)

    def _loop(self) -> None:
        while not self.stopped.is_set():
            try:
                candidates = [self.signals.get(timeout=self.poll_seconds)]
            except queue.Empty:
                candidates = [t.id for t in db.list_tasks(self.run.store, statuses=("queued",))]
            for task_id in candidates:
                if self._claim(task_id):
                    self._run_claimed(task_id)

    def _claim(self, task_id: int) -> bool:
        with self.lock:
            if task_id in self.active:
                return False
            if db.get_task(self.run.store, task_id).status != "queued":
                return False
            self.active.add(task_id)
            return True

    def _run_claimed(self, task_id: int) -> None:
        try:
            run_task(self.run, task_id)
        except Exception as error:  # noqa: BLE001 - любая ошибка задачи пишется в журнал
            fail_unexpected(self.run, task_id, error)
        finally:
            with self.lock:
                self.active.discard(task_id)


def fail_unexpected(run: RunContext, task_id: int, error: Exception) -> None:
    """Непредвиденная ошибка: журнал с трейсбеком и задача в failed, если ещё можно."""
    log_event(
        run.store,
        task_id,
        EventType.ERROR,
        {"error": str(error), "traceback": traceback.format_exc()},
    )
    task = db.get_task(run.store, task_id)
    if task.status not in TASK_FINAL_STATUSES:
        try:
            finish_task(run.store, task, "failed", f"внутренняя ошибка: {error}")
        except AgentError as second:
            log.error("task=%s не удалось перевести в failed: %s", task_id, second)


def recover_interrupted(run: RunContext) -> list[int]:
    """При старте: задачи, прерванные посреди работы, возвращаются в очередь.
    Прерванный неидемпотентный инструмент требует подтверждения повтора."""
    recovered = []
    for task in db.list_tasks(run.store, statuses=("planning", "running")):
        tools = task_tools(task)
        needs_question = None
        interrupted: list[int] = []
        for step in db.list_steps(run.store, task.id, ("running",)):
            tool = tools.get(step.tool)
            safe = step.kind != "tool" or (tool is not None and tool.idempotent)
            transition_step(
                run.store,
                step,
                "pending",
                None,
                {},
                {"approved": False, "attempts": step.attempts - 1},
            )
            interrupted.append(step.n)
            if not safe:
                needs_question = step
        task = db.get_task(run.store, task.id)
        log_event(
            run.store,
            task.id,
            EventType.TASK_RECOVERED,
            {"interrupted_steps": interrupted, "was": task.status},
        )
        if needs_question is not None:
            text = (
                f"Шаг {needs_question.n} «{needs_question.title}» прерван перезапуском. "
                "Выполнить его ещё раз?"
            )
            wait_for_user(
                run.store, task, {"kind": "approval", "text": text, "step_id": needs_question.id}
            )
        else:
            transition_task(run.store, task, "queued", None, {})  # видно по task_recovered
        recovered.append(task.id)
    return recovered
