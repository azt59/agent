"""Мелкие общие функции: время и обрезка текста."""

from datetime import UTC, datetime


def now() -> str:
    """Текущее время в UTC, ISO 8601 с миллисекундами и суффиксом Z."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def seconds_since(timestamp: str) -> float:
    """Сколько секунд прошло с момента timestamp (строка из now())."""
    return (datetime.now(UTC) - datetime.fromisoformat(timestamp)).total_seconds()


def shorten(text: str, limit: int) -> str:
    """Обрезает текст до limit символов с явной пометкой."""
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n[обрезано, всего {len(text)} символов]"
