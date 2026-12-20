"""Зависимости раннера одним объектом. Передаётся явно, без глобального состояния."""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from agent.config import Config, TaskSettings, settings_from_dict
from agent.db import Database
from agent.llm import LLM
from agent.models import Task
from agent.tools import Tool, build_tools


@dataclass
class RunContext:
    store: Database
    config: Config
    llm: LLM
    sleep: Callable[[float], None] = field(default=time.sleep)


def task_settings(task: Task) -> TaskSettings:
    return settings_from_dict(task.config)


def task_tools(task: Task) -> dict[str, Tool]:
    return build_tools(task_settings(task).tools)


def project_workdir(config: Config, project_id: int) -> Path:
    """Общая папка файлов проекта: в ней работают файловые инструменты всех его чатов."""
    path = config.workdir / f"project_{project_id}"
    path.mkdir(parents=True, exist_ok=True)
    return path
