"""Вызов модели из ядра: журнал, повторы временных ошибок, проверка JSON.

Каждая попытка — отдельная пара событий llm_request / llm_response.
"""

from collections.abc import Callable
from typing import TypeVar

from agent import db
from agent.context import BuiltContext
from agent.errors import LLMOutputError, LLMTransientError
from agent.events import EventType, log_event
from agent.llm import Completion
from agent.models import Step, Task
from agent.protocol import extract_json
from agent.runtime import RunContext

T = TypeVar("T")
RETRY_DELAYS = (1, 4, 16)


def call_llm(
    run: RunContext,
    task: Task,
    step: Step | None,
    purpose: str,
    messages: list[dict],
    built: BuiltContext,
) -> Completion:
    """Один логический вызов: повторяет временные ошибки с паузами 1, 4, 16 с."""
    step_id = step.id if step else None
    for attempt, delay in enumerate((*RETRY_DELAYS, None), start=1):
        request = log_event(
            run.store,
            task.id,
            EventType.LLM_REQUEST,
            {
                "purpose": purpose,
                "attempt": attempt,
                "adapter": run.llm.name,
                "layers": built.layout(),
                "messages": messages,
                "request": run.llm.describe_request(messages, json_mode=True),
            },
            step_id=step_id,
        )
        try:
            completion = run.llm.complete(messages, json_mode=True)
        except LLMTransientError as error:
            log_event(
                run.store,
                task.id,
                EventType.LLM_ERROR,
                {"error": str(error), "retry_in": delay},
                step_id,
                request.id,
            )
            if delay is None:
                raise
            run.sleep(delay)
            continue
        _record_response(run, task, step_id, request.id, completion)
        return completion
    raise AssertionError("недостижимо")


def _record_response(
    run: RunContext, task: Task, step_id: int | None, call_id: int, completion: Completion
) -> None:
    used = completion.input_tokens + completion.output_tokens
    current = db.get_task(run.store, task.id)
    db.update_task(run.store, task.id, tokens_used=current.tokens_used + used)
    log_event(
        run.store,
        task.id,
        EventType.LLM_RESPONSE,
        {
            "text": completion.text,
            "model": completion.model,
            "input_tokens": completion.input_tokens,
            "output_tokens": completion.output_tokens,
        },
        step_id,
        call_id,
    )


def call_json(
    run: RunContext,
    task: Task,
    step: Step | None,
    purpose: str,
    built: BuiltContext,
    parse: Callable[[dict], T],
) -> T:
    """Вызов, ответ которого проверяется parse(). Одна повторная попытка с текстом ошибки."""
    messages = list(built.messages)
    completion = call_llm(run, task, step, purpose, messages, built)
    try:
        return parse(extract_json(completion.text))
    except LLMOutputError as error:
        log_event(
            run.store,
            task.id,
            EventType.LLM_ERROR,
            {"error": str(error), "retry": True},
            step.id if step else None,
        )
        messages += [
            {"role": "assistant", "content": completion.text},
            {
                "role": "user",
                "content": f"Ответ не прошёл проверку: {error}. "
                "Ответь заново одним JSON-объектом по схеме.",
            },
        ]
    completion = call_llm(run, task, step, purpose, messages, built)
    return parse(extract_json(completion.text))
