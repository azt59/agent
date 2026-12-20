"""Настройки сервера. Единственное место, где читаются переменные окружения.

Config создаётся один раз при старте и дальше передаётся явно.
TaskSettings — лимиты и флаги одной задачи: умолчания из Config,
затем config проекта, затем параметры запроса.
"""

import json
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path

from agent.errors import ConfigError, ValidationError

AUTONOMY_LEVELS = ("strict", "normal")


@dataclass(frozen=True)
class TaskSettings:
    max_steps: int = 30
    max_replans: int = 3
    max_inserted: int = 10
    max_tokens: int = 200_000
    max_seconds: int = 1800
    tool_timeout: int = 60
    output_limit: int = 8000
    context_budget: int = 24_000
    chat_history_messages: int = 10
    step_attempts: int = 2
    pin_limit: int = 5
    autonomy: str = "normal"
    step_mode: bool = False
    tools: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Config:
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8080
    workers: int = 2
    poll_seconds: float = 3.0
    llm_adapter: str = "openai"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_json_mode: bool = False
    llm_timeout: int = 120
    llm_extra: dict = field(default_factory=dict)
    cookie_secure: bool = False
    task_defaults: TaskSettings = field(default_factory=TaskSettings)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "agent.db"

    @property
    def workdir(self) -> Path:
        return self.data_dir / "workdir"


# Переменная окружения -> (поле Config, тип). Неизвестные AGENT_*/LLM_* -> ошибка.
ENV_FIELDS: dict[str, tuple[str, type]] = {
    "AGENT_DATA_DIR": ("data_dir", Path),
    "AGENT_HOST": ("host", str),
    "AGENT_PORT": ("port", int),
    "AGENT_WORKERS": ("workers", int),
    "AGENT_POLL_SECONDS": ("poll_seconds", float),
    "AGENT_COOKIE_SECURE": ("cookie_secure", bool),
    "LLM_ADAPTER": ("llm_adapter", str),
    "LLM_BASE_URL": ("llm_base_url", str),
    "LLM_API_KEY": ("llm_api_key", str),
    "LLM_MODEL": ("llm_model", str),
    "LLM_JSON_MODE": ("llm_json_mode", bool),
    "LLM_TIMEOUT": ("llm_timeout", int),
    "LLM_EXTRA": ("llm_extra", dict),
}
TASK_ENV_PREFIX = "AGENT_TASK_"


def load_config() -> Config:
    """Читает настройки из окружения процесса."""
    return config_from_env(os.environ)


def config_from_env(env: Mapping[str, str]) -> Config:
    """Собирает Config из словаря переменных. Ошибка — сразу при старте."""
    values: dict[str, object] = {}
    task_values: dict[str, object] = {}
    for name, raw in env.items():
        if name in ENV_FIELDS:
            field_name, field_type = ENV_FIELDS[name]
            values[field_name] = _convert(name, raw, field_type)
        elif name.startswith(TASK_ENV_PREFIX):
            task_values[name.removeprefix(TASK_ENV_PREFIX).lower()] = json.loads(raw)
        elif name.startswith(("AGENT_", "LLM_")):
            raise ConfigError(f"неизвестная переменная окружения {name}")
    if "data_dir" not in values:
        values["data_dir"] = Path.home() / ".agent"
    try:
        task_defaults = merge_task_settings(TaskSettings(), task_values)
    except ValidationError as error:
        raise ConfigError(str(error)) from error
    return Config(task_defaults=task_defaults, **values)


def _convert(name: str, raw: str, field_type: type) -> object:
    try:
        if field_type is bool:
            if raw.lower() not in ("1", "0", "true", "false", "yes", "no"):
                raise ValueError(raw)
            return raw.lower() in ("1", "true", "yes")
        if field_type is dict:
            parsed = json.loads(raw) if raw else {}
            if not isinstance(parsed, dict):
                raise ValueError(raw)
            return parsed
        return field_type(raw)
    except ValueError as error:
        raise ConfigError(f"неверное значение {name}={raw!r}") from error


def merge_task_settings(base: TaskSettings, overrides: Mapping[str, object]) -> TaskSettings:
    """Накладывает словарь поверх настроек задачи с проверкой имён и типов."""
    known = {item.name: item for item in fields(TaskSettings)}
    checked: dict[str, object] = {}
    for key, value in overrides.items():
        if key not in known:
            raise ValidationError(f"неизвестная настройка задачи {key!r}")
        expected = type(getattr(base, key))
        if expected is int and isinstance(value, bool) or not isinstance(value, expected):
            raise ValidationError(f"настройка {key!r} должна быть типа {expected.__name__}")
        checked[key] = value
    merged = replace(base, **checked)
    if merged.autonomy not in AUTONOMY_LEVELS:
        raise ValidationError(f"autonomy должно быть одним из {AUTONOMY_LEVELS}")
    return merged


def settings_to_dict(settings: TaskSettings) -> dict:
    return asdict(settings)


def settings_from_dict(data: Mapping[str, object]) -> TaskSettings:
    return merge_task_settings(TaskSettings(), data)
