"""Токены доступа и защита входа от перебора.

В базе лежит только SHA-256 токена. Сам токен показывается один раз.
Браузер получает тот же токен в cookie с HttpOnly и SameSite=Strict,
поэтому отзыв токена сразу закрывает и сессию браузера.
"""

import hashlib
import secrets
import threading
import time

from agent import db
from agent.db import Database
from agent.errors import NotFound, TooManyAttempts, Unauthorized
from agent.events import EventType, log_event
from agent.models import ApiToken
from agent.util import now

MAX_FAILURES = 5
BLOCK_SECONDS = 15 * 60


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def create_token(store: Database, name: str) -> tuple[ApiToken, str]:
    raw = secrets.token_urlsafe(32)
    token = db.create_api_token(
        store, ApiToken(id=None, name=name, token_hash=hash_token(raw), created_at=now())
    )
    log_event(store, None, EventType.TOKEN_CHANGED, {"action": "create", "token_id": token.id})
    return token, raw


def revoke_token(store: Database, token_id: int) -> ApiToken:
    token = db.update_api_token(store, db.get_api_token(store, token_id).id, revoked_at=now())
    log_event(store, None, EventType.TOKEN_CHANGED, {"action": "revoke", "token_id": token_id})
    return token


def authenticate(store: Database, raw: str) -> ApiToken:
    """Проверяет токен. Неизвестный или отозванный — Unauthorized."""
    if not raw:
        raise Unauthorized("нужен токен: заголовок Authorization: Bearer <token>")
    try:
        token = db.get_api_token_by_hash(store, hash_token(raw))
    except NotFound as error:
        raise Unauthorized("неверный токен") from error
    if token.revoked_at is not None:
        raise Unauthorized("токен отозван")
    return db.update_api_token(store, token.id, last_used_at=now())


class LoginLimiter:
    """После MAX_FAILURES неверных попыток адрес блокируется на BLOCK_SECONDS."""

    def __init__(self) -> None:
        self.failures: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def check(self, address: str) -> None:
        with self.lock:
            recent = self._recent(address)
            if len(recent) >= MAX_FAILURES:
                raise TooManyAttempts("слишком много неверных попыток, подождите 15 минут")

    def record_failure(self, address: str) -> None:
        with self.lock:
            self.failures[address] = [*self._recent(address), time.monotonic()]

    def reset(self, address: str) -> None:
        with self.lock:
            self.failures.pop(address, None)

    def _recent(self, address: str) -> list[float]:
        border = time.monotonic() - BLOCK_SECONDS
        return [moment for moment in self.failures.get(address, []) if moment > border]
