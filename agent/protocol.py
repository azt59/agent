"""Формат общения модели с бекендом: разбор и проверка JSON-ответов.

Модель всегда отвечает одним JSON-объектом. Любое нарушение схемы —
LLMOutputError с текстом, который уходит модели при повторе.
"""

import json
import re
from dataclasses import dataclass, field

from agent.errors import LLMOutputError
from agent.models import STEP_KINDS
from agent.tools import Tool, validate_args

CONTROL_ACTIONS = ("continue", "insert_steps", "skip_steps", "replan", "ask_user", "finish", "fail")
CATALOG_PREFIXES = ("step", "file", "note", "user", "msg", "task")
DESCRIPTION_LIMIT = 300


@dataclass
class PlannedStep:
    n: int
    title: str
    description: str
    kind: str
    tool: str = ""
    args: dict = field(default_factory=dict)
    instruction: str = ""
    uses: list[str] = field(default_factory=list)


@dataclass
class Plan:
    thoughts: str
    steps: list[PlannedStep]


@dataclass
class Control:
    action: str
    reason: str = ""
    after: int = 0
    steps: list[PlannedStep] = field(default_factory=list)
    skip: list[int] = field(default_factory=list)
    question: str = ""
    answer: str = ""


@dataclass
class StepReply:
    result: str
    outcome: str = ""
    note: str = ""
    need_context: list[str] = field(default_factory=list)
    control: Control | None = None


def extract_json(text: str) -> dict:
    """Достаёт JSON-объект из ответа, допускает обёртку ```json ... ```."""
    cleaned = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.DOTALL)
    if fenced:
        cleaned = fenced.group(1).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end < start:
        raise LLMOutputError("в ответе нет JSON-объекта")
    try:
        data = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as error:
        raise LLMOutputError(f"невалидный JSON: {error}") from error
    if not isinstance(data, dict):
        raise LLMOutputError("ответ должен быть JSON-объектом")
    return data


def parse_plan(data: dict, tools: dict[str, Tool], first_n: int) -> Plan:
    steps = parse_planned_steps(data.get("steps"), tools, first_n)
    if not steps:
        raise LLMOutputError("план пуст: нужен хотя бы один шаг")
    return Plan(thoughts=_optional_str(data, "thoughts"), steps=steps)


def parse_planned_steps(items: object, tools: dict[str, Tool], first_n: int) -> list[PlannedStep]:
    if not isinstance(items, list):
        raise LLMOutputError("поле steps должно быть списком")
    steps = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise LLMOutputError(f"шаг #{index + 1} должен быть объектом")
        steps.append(_parse_step(item, tools, expected_n=first_n + index))
    return steps


def _parse_step(item: dict, tools: dict[str, Tool], expected_n: int) -> PlannedStep:
    n = item.get("n", expected_n)
    if n != expected_n:
        raise LLMOutputError(f"шаги нумеруются подряд: ожидался n={expected_n}, получен {n}")
    where = f"шаг {n}"
    step = PlannedStep(
        n=n,
        title=_required_str(item, "title", where),
        description=_required_str(item, "description", where),
        kind=_required_str(item, "kind", where),
        tool=_optional_str(item, "tool"),
        args=item.get("args") or {},
        instruction=_optional_str(item, "instruction"),
        uses=parse_uses(item.get("uses", []), where),
    )
    if len(step.description) > DESCRIPTION_LIMIT:
        raise LLMOutputError(f"{where}: description длиннее {DESCRIPTION_LIMIT} символов")
    if step.kind not in STEP_KINDS:
        raise LLMOutputError(f"{where}: kind должен быть одним из {STEP_KINDS}")
    if step.kind == "tool":
        _check_tool_step(step, tools, where)
    if step.kind in ("llm", "ask_user") and not step.instruction:
        raise LLMOutputError(f"{where}: для kind={step.kind} нужно поле instruction")
    return step


def _check_tool_step(step: PlannedStep, tools: dict[str, Tool], where: str) -> None:
    if step.tool not in tools:
        raise LLMOutputError(f"{where}: неизвестный инструмент {step.tool!r}")
    if not isinstance(step.args, dict):
        raise LLMOutputError(f"{where}: args должен быть объектом")
    problem = validate_args(tools[step.tool], step.args, allow_placeholders=True)
    if problem:
        raise LLMOutputError(f"{where}: {problem}")


def parse_uses(value: object, where: str) -> list[str]:
    """uses: номера шагов или идентификаторы каталога ("step:2", "file:a.txt")."""
    if not isinstance(value, list):
        raise LLMOutputError(f"{where}: uses должен быть списком")
    result = []
    for item in value:
        if isinstance(item, int) and not isinstance(item, bool):
            result.append(f"step:{item}")
        elif isinstance(item, str) and item.split(":", 1)[0] in CATALOG_PREFIXES and ":" in item:
            result.append(item)
        else:
            raise LLMOutputError(f"{where}: неверный идентификатор в uses: {item!r}")
    return result


def parse_control(value: object, tools: dict[str, Tool], next_n: int) -> Control | None:
    """Проверяет только схему действия. Ограничения проверяет control.py."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise LLMOutputError("control должен быть объектом")
    action = value.get("action")
    if action not in CONTROL_ACTIONS:
        raise LLMOutputError(f"control.action должен быть одним из {CONTROL_ACTIONS}")
    control = Control(action=action, reason=_optional_str(value, "reason"))
    if action != "continue" and not control.reason:
        raise LLMOutputError("у управляющего действия обязательно поле reason")
    if action == "insert_steps":
        control.after = _required_int(value, "after")
        control.steps = parse_planned_steps(value.get("steps"), tools, next_n)
    elif action == "skip_steps":
        skip = value.get("steps")
        if not isinstance(skip, list) or not all(isinstance(n, int) for n in skip):
            raise LLMOutputError("control.steps для skip_steps — список номеров шагов")
        control.skip = skip
    elif action == "ask_user":
        control.question = _required_str(value, "question", "control")
    elif action == "finish":
        control.answer = _required_str(value, "answer", "control")
    return control


def parse_step_reply(data: dict, tools: dict[str, Tool], next_n: int) -> StepReply:
    need = data.get("need_context")
    if need is not None:
        return StepReply(result="", need_context=parse_uses(need, "need_context"))
    result = data.get("result")
    if result is None:
        raise LLMOutputError("нужно поле result (или need_context)")
    if not isinstance(result, str):
        result = json.dumps(result, ensure_ascii=False)
    return StepReply(
        result=result,
        outcome=_optional_str(data, "outcome"),
        note=_optional_str(data, "note"),
        control=parse_control(data.get("control"), tools, next_n),
    )


def parse_answer(data: dict) -> str:
    return _required_str(data, "answer", "ответ")


def _required_str(data: dict, key: str, where: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise LLMOutputError(f"{where}: нужно непустое строковое поле {key}")
    return value.strip()


def _optional_str(data: dict, key: str) -> str:
    value = data.get(key, "")
    return value.strip() if isinstance(value, str) else str(value)


def _required_int(data: dict, key: str) -> int:
    value = data.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise LLMOutputError(f"control: нужно целое поле {key}")
    return value
