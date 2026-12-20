"""Общие заготовки тестов: временная база, конфиг и фейковая модель."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from agent import db, services
from agent.config import Config, config_from_env
from agent.llm import ScriptedLLM
from agent.models import Task
from agent.runner import run_task
from agent.runtime import RunContext


def make_config(data_dir: Path, **task_overrides: object) -> Config:
    config = config_from_env({"AGENT_DATA_DIR": str(data_dir), "LLM_MODEL": "test-model"})
    return replace(config, task_defaults=replace(config.task_defaults, **task_overrides))


def plan(*steps: dict) -> dict:
    return {"thoughts": "тестовый план", "steps": list(steps)}


def step(n: int, kind: str, **extra: object) -> dict:
    return {"n": n, "title": f"Шаг {n}", "description": f"Описание шага {n}", "kind": kind, **extra}


def finish_step(n: int, uses: list | None = None) -> dict:
    return step(n, "finish", uses=uses or [])


class AgentTestCase(unittest.TestCase):
    """База для тестов: своя временная папка и база на каждый тест."""

    task_overrides: dict = {}

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.config = make_config(self.data_dir, **self.task_overrides)
        self.store = db.open_database(self.config.db_path)
        self.woken: list[int] = []
        self.sleeps: list[float] = []

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def wake(self, task_id: int) -> None:
        self.woken.append(task_id)

    def make_run(self, replies: list) -> RunContext:
        self.llm = ScriptedLLM(replies)
        return RunContext(
            store=self.store, config=self.config, llm=self.llm, sleep=self.sleeps.append
        )

    def new_task(self, goal: str = "тестовая цель", **request_config: object) -> Task:
        return services.create_task(self.store, self.config, self.wake, goal, request_config)

    def run_with(self, replies: list, task: Task | None = None) -> Task:
        task = task or self.new_task()
        return run_task(self.make_run(replies), task.id)

    def event_types(self, task_id: int) -> list[str]:
        return [event.type for event in db.list_events(self.store, task_id)]

    def steps(self, task_id: int) -> list:
        return db.list_steps(self.store, task_id)
