"""Интерфейс модели и адаптеры. Ядро знает только LLM.complete().

Адаптер делает ровно один HTTP-запрос и переводит ошибки провайдера
в три исключения ядра. Повторы живут в ядре (calls.py), чтобы каждая
попытка была видна в журнале.
"""

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from agent.config import Config
from agent.errors import ConfigError, LLMOutputError, LLMRequestError, LLMTransientError


@dataclass
class Completion:
    text: str
    input_tokens: int
    output_tokens: int
    model: str
    raw: dict = field(default_factory=dict)


class LLM:
    """Общий интерфейс всех адаптеров."""

    name = "base"

    def complete(
        self, messages: list[dict], *, json_mode: bool = False, max_tokens: int | None = None
    ) -> Completion:
        raise NotImplementedError

    def describe_request(self, messages: list[dict], json_mode: bool) -> dict:
        """Тело запроса к провайдеру без ключа, для журнала."""
        return {"messages": messages, "json_mode": json_mode}


class OpenAICompatibleLLM(LLM):
    """Chat Completions API: OpenAI, OpenRouter, DeepSeek, Groq, Ollama, vLLM и другие."""

    name = "openai"

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        *,
        json_mode: bool = False,
        timeout: int = 120,
        extra: dict | None = None,
    ) -> None:
        if not model:
            raise ConfigError("не задана модель: LLM_MODEL")
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.api_key = api_key
        self.model = model
        self.json_mode_supported = json_mode
        self.timeout = timeout
        self.extra = extra or {}

    def describe_request(self, messages: list[dict], json_mode: bool) -> dict:
        body = {"model": self.model, "messages": messages, **self.extra}
        if json_mode and self.json_mode_supported:
            body["response_format"] = {"type": "json_object"}
        return body

    def complete(
        self, messages: list[dict], *, json_mode: bool = False, max_tokens: int | None = None
    ) -> Completion:
        body = self.describe_request(messages, json_mode)
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        raw = self._post(body)
        return self._parse(raw)

    def _post(self, body: dict) -> dict:
        request = urllib.request.Request(
            self.url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")[:1000]
            if error.code == 429 or error.code >= 500:
                raise LLMTransientError(f"HTTP {error.code}: {detail}") from error
            raise LLMRequestError(f"HTTP {error.code}: {detail}") from error
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            raise LLMTransientError(f"сеть: {error}") from error
        except json.JSONDecodeError as error:
            raise LLMOutputError(f"ответ провайдера не JSON: {error}") from error

    def _parse(self, raw: dict) -> Completion:
        try:
            choice = raw["choices"][0]
            text = choice["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as error:
            raise LLMOutputError(f"неожиданный формат ответа: {str(raw)[:500]}") from error
        if not text.strip():
            raise LLMOutputError("пустой ответ модели")
        if choice.get("finish_reason") == "length":
            raise LLMOutputError("ответ обрезан по длине (finish_reason=length)")
        usage = raw.get("usage") or {}
        return Completion(
            text=text,
            input_tokens=int(usage.get("prompt_tokens", 0)),
            output_tokens=int(usage.get("completion_tokens", 0)),
            model=str(raw.get("model", self.model)),
            raw=raw,
        )


class ScriptedLLM(LLM):
    """Фейковая модель для тестов: отдаёт заранее заданные ответы по порядку.
    Элемент списка — текст ответа или исключение, которое нужно бросить."""

    name = "scripted"

    def __init__(self, replies: list[str | dict | Exception]) -> None:
        self.replies = list(replies)
        self.requests: list[list[dict]] = []

    def complete(
        self, messages: list[dict], *, json_mode: bool = False, max_tokens: int | None = None
    ) -> Completion:
        self.requests.append(messages)
        if not self.replies:
            raise LLMRequestError("ScriptedLLM: ответы закончились")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        return Completion(text=text, input_tokens=10, output_tokens=5, model="scripted")


class ReplayLLM(ScriptedLLM):
    """Повтор прогона без сети: ответы берутся из журнала старой задачи."""

    name = "replay"


def make_llm(config: Config) -> LLM:
    """Создаёт адаптер по LLM_ADAPTER."""
    if config.llm_adapter == "openai":
        return OpenAICompatibleLLM(
            config.llm_base_url,
            config.llm_api_key,
            config.llm_model,
            json_mode=config.llm_json_mode,
            timeout=config.llm_timeout,
            extra=config.llm_extra,
        )
    raise ConfigError(f"неизвестный адаптер LLM_ADAPTER={config.llm_adapter!r}")
