"""Обработчики шагов: по классу на каждый вид шага с общим интерфейсом.

Раннер знает только HANDLERS[step.kind].execute(). Обработчик возвращает
StepResult или бросает исключение из errors.py — тогда шаг считается упавшим.
"""

import re
from dataclasses import dataclass, field

from agent import db
from agent.calls import call_json
from agent.config import Config
from agent.context import ContextRequest, build_context
from agent.db import Database
from agent.errors import LLMOutputError, RejectedByUser, ToolError
from agent.models import Step, Task
from agent.protocol import Control, parse_answer, parse_step_reply
from agent.runtime import RunContext, project_workdir, task_settings, task_tools
from agent.tools import PLACEHOLDER, ToolContext, validate_args
from agent.util import shorten


@dataclass
class StepResult:
    """Итог шага. wait — шаг ждёт пользователя (вопрос или подтверждение)."""

    output: str = ""
    outcome: str = ""
    details: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    control: Control | None = None
    wait: dict | None = None
    answer: str | None = None


class StepHandler:
    kind = ""

    def execute(self, run: RunContext, task: Task, step: Step) -> StepResult:
        raise NotImplementedError


def find_reply(task: Task, step: Step) -> dict | None:
    """Последний ответ пользователя, относящийся к этому шагу."""
    for reply in reversed(task.replies):
        if reply.get("step_id") == step.id:
            return reply
    return None


def context_request(
    store: Database, config: Config, task: Task, purpose: str, step: Step | None
) -> ContextRequest:
    return ContextRequest(
        store=store,
        task=task,
        purpose=purpose,
        settings=task_settings(task),
        tools=task_tools(task),
        workdir=project_workdir(config, task.project_id),
        step=step,
    )


def substitute_args(run: RunContext, task: Task, args: dict) -> dict:
    """Подставляет {{step.N.output}} в строковые аргументы."""

    def replace(match: re.Match[str]) -> str:
        n = int(match.group(1))
        source = db.get_step_by_number(run.store, task.id, n)
        if source.status != "done":
            raise ToolError(f"аргумент ссылается на невыполненный шаг {n}")
        return source.output

    return {
        name: PLACEHOLDER.sub(replace, value) if isinstance(value, str) else value
        for name, value in args.items()
    }


class ToolHandler(StepHandler):
    kind = "tool"

    def execute(self, run: RunContext, task: Task, step: Step) -> StepResult:
        tools = task_tools(task)
        tool = tools.get(step.tool)
        if tool is None:
            raise ToolError(f"инструмент {step.tool!r} недоступен в этом проекте")
        args = substitute_args(run, task, step.args)
        if tool.needs_approval and not step.approved:
            reply = find_reply(task, step)
            if reply is not None and reply.get("approved") is False:
                raise RejectedByUser(f"пользователь не разрешил шаг {step.n}: {reply['answer']}")
            text = f"Разрешить шаг {step.n} «{step.title}»? {tool.name}: {args}"
            return StepResult(wait={"kind": "approval", "text": text, "step_id": step.id})
        problem = validate_args(tool, args)
        if problem:
            raise ToolError(problem)
        context = ToolContext(
            store=run.store,
            task=task,
            workdir=project_workdir(run.config, task.project_id),
            settings=task_settings(task),
        )
        output = tool.run(args, context)
        return StepResult(
            output=output, outcome=tool.describe(args, output), details={"args": args}
        )


class LlmHandler(StepHandler):
    kind = "llm"

    def execute(self, run: RunContext, task: Task, step: Step) -> StepResult:
        tools = task_tools(task)
        next_n = db.next_step_number(run.store, task.id)
        for attempt in (1, 2):
            request = context_request(run.store, run.config, task, "step", step)
            reply = call_json(
                run,
                task,
                step,
                "step",
                build_context(request),
                lambda data: parse_step_reply(data, tools, next_n),
            )
            if not reply.need_context:
                notes = [reply.note] if reply.note else []
                outcome = reply.outcome or shorten(reply.result, 120)
                return StepResult(reply.result, outcome, notes=notes, control=reply.control)
            if attempt == 2:
                raise LLMOutputError("модель повторно запросила контекст вместо результата")
            uses = step.uses + [item for item in reply.need_context if item not in step.uses]
            step = db.update_step(run.store, step.id, uses=uses)
        raise AssertionError("недостижимо")


class AskUserHandler(StepHandler):
    kind = "ask_user"

    def execute(self, run: RunContext, task: Task, step: Step) -> StepResult:
        reply = find_reply(task, step)
        if reply is None:
            return StepResult(
                wait={"kind": "question", "text": step.instruction, "step_id": step.id}
            )
        return StepResult(output=reply["answer"], outcome=f"Ответ: {shorten(reply['answer'], 100)}")


class FinishHandler(StepHandler):
    kind = "finish"

    def execute(self, run: RunContext, task: Task, step: Step) -> StepResult:
        request = context_request(run.store, run.config, task, "finish", step)
        answer = call_json(run, task, step, "finish", build_context(request), parse_answer)
        return StepResult(output=answer, outcome="Итоговый ответ готов.", answer=answer)


HANDLERS: dict[str, StepHandler] = {
    handler.kind: handler
    for handler in (ToolHandler(), LlmHandler(), AskUserHandler(), FinishHandler())
}
