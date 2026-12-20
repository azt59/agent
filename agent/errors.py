"""Все исключения агента. У каждого класса есть машинный code и HTTP-статус."""


class AgentError(Exception):
    """Базовая ошибка агента. API превращает её в ответ без особых случаев."""

    code = "internal"
    http_status = 500


class NotFound(AgentError):
    code = "not_found"
    http_status = 404

    def __init__(self, entity: str, entity_id: int | str) -> None:
        super().__init__(f"{entity} {entity_id} не найден")


class ValidationError(AgentError):
    code = "invalid"
    http_status = 400


class Unauthorized(AgentError):
    code = "unauthorized"
    http_status = 401


class TooManyAttempts(AgentError):
    code = "too_many_attempts"
    http_status = 429


class Conflict(AgentError):
    code = "conflict"
    http_status = 409


class LimitExceeded(AgentError):
    code = "limit"
    http_status = 409


class ConfigError(AgentError):
    code = "config"


class LLMTransientError(AgentError):
    """Таймаут, 429, 5xx, обрыв сети: запрос можно повторить."""

    code = "llm_transient"
    http_status = 502


class LLMRequestError(AgentError):
    """400, 401, неверная модель: повтор не поможет."""

    code = "llm_request"
    http_status = 502


class LLMOutputError(AgentError):
    """Пустой, обрезанный или неразбираемый ответ модели."""

    code = "llm_output"
    http_status = 502


class ToolError(AgentError):
    """Инструмент не смог выполниться. Текст увидит модель."""

    code = "tool"


class RejectedByUser(ToolError):
    """Пользователь не разрешил выполнить шаг. Повторять такой шаг нельзя."""

    code = "rejected"
