"""HTTP API на http.server. Все маршруты — одна таблица ROUTES.

Каждый обработчик одного вида: разбор запроса, вызов сервисной функции,
возврат данных. Обёртку {"ok": true, "data": ...} или
{"ok": false, "error": {"code", "message"}} делает только этот модуль.
"""

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any, TypeVar
from urllib.parse import parse_qs, urlsplit

from agent import auth, db, services
from agent.config import Config
from agent.db import Database
from agent.errors import AgentError, NotFound, Unauthorized, ValidationError
from agent.events import EVENT_META, EventType, log_event
from agent.models import TASK_FINAL_STATUSES

log = logging.getLogger("agent")
T = TypeVar("T")
COOKIE_NAME = "agent_token"
COOKIE_MAX_AGE = 30 * 24 * 3600
BRIEF_LIMIT = 300
MAX_BODY = 1_000_000


@dataclass
class App:
    """Всё, что нужно обработчикам. Создаётся один раз в main и передаётся явно."""

    store: Database
    config: Config
    wake: Callable[[int], None]
    busy_count: Callable[[], int]
    limiter: auth.LoginLimiter = field(default_factory=auth.LoginLimiter)


@dataclass
class Request:
    method: str
    path: str
    params: dict[str, str]
    query: dict[str, str]
    body: bytes
    client: str
    actor: str = ""

    def path_int(self, name: str) -> int:
        return int(self.params[name])

    def query_bool(self, name: str) -> bool:
        return self.query.get(name, "").lower() in ("1", "true", "yes")

    def query_int(self, name: str, default: int | None = None) -> int | None:
        value = self.query.get(name)
        if value is None:
            return default
        if not value.isdigit():
            raise ValidationError(f"параметр {name} должен быть числом")
        return int(value)

    def json_object(self) -> dict:
        if not self.body:
            return {}
        try:
            data = json.loads(self.body)
        except json.JSONDecodeError as error:
            raise ValidationError(f"тело запроса не JSON: {error}") from error
        if not isinstance(data, dict):
            raise ValidationError("тело запроса должно быть JSON-объектом")
        return data

    def json(self, schema: type[T]) -> T:
        """Разбирает тело в dataclass-схему: лишние и недостающие поля — ошибка."""
        data = self.json_object()
        known = {item.name: item for item in fields(schema)}
        unknown = set(data) - set(known)
        if unknown:
            raise ValidationError(f"неизвестные поля: {sorted(unknown)}")
        try:
            body = schema(**data)
        except TypeError as error:
            raise ValidationError(f"не хватает полей: {error}") from error
        for name, item in known.items():
            value = getattr(body, name)
            expected = _plain_type(item.type)
            if value is not None and expected is not None and not isinstance(value, expected):
                raise ValidationError(f"поле {name} должно быть типа {expected.__name__}")
        return body


def _plain_type(annotation: Any) -> type | None:
    if isinstance(annotation, type):
        return annotation
    args = [arg for arg in getattr(annotation, "__args__", ()) if arg is not type(None)]
    return args[0] if len(args) == 1 and isinstance(args[0], type) else None


@dataclass
class Response:
    """Особый ответ: свой статус или cookie. Обычно обработчик возвращает просто данные."""

    data: Any
    status: int = 200
    cookie: str | None = None


@dataclass
class StaticFile:
    name: str
    content_type: str


@dataclass
class EventStream:
    task_id: int
    after: int


# ---------- схемы тел запросов ----------


@dataclass
class LoginBody:
    token: str


@dataclass
class CreateProjectBody:
    name: str
    instructions: str = ""
    config: dict = field(default_factory=dict)


@dataclass
class CreateChatBody:
    title: str = ""


@dataclass
class PostMessageBody:
    text: str


@dataclass
class CreateTaskBody:
    goal: str
    config: dict = field(default_factory=dict)


@dataclass
class ReplyBody:
    text: str = ""
    approve: bool | None = None


@dataclass
class CreateTokenBody:
    name: str


# ---------- обработчики ----------


def page(app: App, req: Request) -> StaticFile:
    return StaticFile("index.html", "text/html; charset=utf-8")


def manifest(app: App, req: Request) -> StaticFile:
    return StaticFile("manifest.json", "application/manifest+json")


def login(app: App, req: Request) -> Response:
    app.limiter.check(req.client)
    body = req.json(LoginBody)
    try:
        token = auth.authenticate(app.store, body.token)
    except Unauthorized:
        app.limiter.record_failure(req.client)
        log_event(app.store, None, EventType.LOGIN_FAILED, {"client": req.client})
        raise
    app.limiter.reset(req.client)
    log_event(app.store, None, EventType.LOGIN, {"client": req.client, "token_id": token.id})
    return Response({"name": token.name}, cookie=body.token)


def logout(app: App, req: Request) -> Response:
    return Response({}, cookie="")


def health(app: App, req: Request) -> dict:
    return {"alive": True, "busy_tasks": app.busy_count()}


def event_types(app: App, req: Request) -> dict:
    return {kind.value: asdict(meta) for kind, meta in EVENT_META.items()}


def list_projects(app: App, req: Request) -> list:
    return db.list_projects(app.store, include_archived=req.query_bool("archived"))


def get_project(app: App, req: Request) -> dict:
    project = db.get_project(app.store, req.path_int("id"))
    chats = db.list_chats(app.store, project.id, include_archived=req.query_bool("archived"))
    return {"project": project, "chats": [_chat_card(app, chat) for chat in chats]}


def _chat_card(app: App, chat: Any) -> dict:
    """Чат для списка: пометка, идёт ли задача или агент ждёт ответа."""
    tasks = db.list_tasks(app.store, chat_id=chat.id, limit=1)
    return {**asdict(chat), "last_task_status": tasks[0].status if tasks else None}


def create_project(app: App, req: Request) -> Response:
    body = req.json(CreateProjectBody)
    project = services.create_project(
        app.store, req.actor, body.name, body.instructions, body.config
    )
    return Response(project, status=201)


def update_project(app: App, req: Request) -> Any:
    return services.update_project(app.store, req.actor, req.path_int("id"), req.json_object())


def delete_project(app: App, req: Request) -> dict:
    services.delete_project(
        app.store, req.actor, req.path_int("id"), req.query_bool("hard"), req.query_bool("cancel")
    )
    return {"deleted": True}


def restore_project(app: App, req: Request) -> Any:
    return services.restore_project(app.store, req.actor, req.path_int("id"))


def create_chat(app: App, req: Request) -> Response:
    body = req.json(CreateChatBody)
    return Response(services.create_chat(app.store, req.actor, req.path_int("id"), body.title), 201)


def get_chat(app: App, req: Request) -> dict:
    chat = db.get_chat(app.store, req.path_int("id"))
    return {
        "chat": chat,
        "messages": db.list_messages(app.store, chat.id),
        "tasks": db.list_tasks(app.store, chat_id=chat.id, limit=20),
    }


def update_chat(app: App, req: Request) -> Any:
    return services.update_chat(app.store, req.actor, req.path_int("id"), req.json_object())


def delete_chat(app: App, req: Request) -> dict:
    services.delete_chat(
        app.store, req.actor, req.path_int("id"), req.query_bool("hard"), req.query_bool("cancel")
    )
    return {"deleted": True}


def restore_chat(app: App, req: Request) -> Any:
    return services.restore_chat(app.store, req.actor, req.path_int("id"))


def post_message(app: App, req: Request) -> Response:
    body = req.json(PostMessageBody)
    message, task = services.post_message(
        app.store, app.config, app.wake, req.path_int("id"), body.text
    )
    return Response({"message_id": message.id, "task_id": task.id}, status=201)


def create_task(app: App, req: Request) -> Response:
    body = req.json(CreateTaskBody)
    task = services.create_task(app.store, app.config, app.wake, body.goal, body.config)
    return Response({"id": task.id, "status": task.status}, status=201)


def list_tasks(app: App, req: Request) -> list:
    statuses = tuple(filter(None, req.query.get("status", "").split(",")))
    return db.list_tasks(
        app.store,
        chat_id=req.query_int("chat_id"),
        statuses=statuses,
        limit=req.query_int("limit", 50),
    )


def get_task(app: App, req: Request) -> dict:
    return services.task_view(app.store, req.path_int("id"))


def task_summary(app: App, req: Request) -> dict:
    return {"text": services.task_summary(app.store, req.path_int("id"))}


def task_events(app: App, req: Request) -> list:
    """Краткая сводка событий: большие поля урезаны, целиком — GET /events/{id}."""
    db.get_task(app.store, req.path_int("id"))
    events = db.list_events(app.store, req.path_int("id"), after=req.query_int("after", 0))
    return [brief_event(event) for event in events]


def task_stream(app: App, req: Request) -> EventStream:
    db.get_task(app.store, req.path_int("id"))
    return EventStream(req.path_int("id"), req.query_int("after", 0) or 0)


def task_context(app: App, req: Request) -> dict:
    return services.preview_context(
        app.store, app.config, req.path_int("id"), req.query_int("step")
    )


def reply_task(app: App, req: Request) -> Any:
    body = req.json(ReplyBody)
    return services.reply_task(app.store, app.wake, req.path_int("id"), body.text, body.approve)


def cancel_task(app: App, req: Request) -> Any:
    return services.cancel_task(app.store, req.path_int("id"))


def pause_task(app: App, req: Request) -> Any:
    return services.pause_task(app.store, req.path_int("id"))


def resume_task(app: App, req: Request) -> Any:
    return services.resume_task(app.store, app.wake, req.path_int("id"))


def retry_step(app: App, req: Request) -> Any:
    return services.retry_step(app.store, app.wake, req.path_int("id"), req.path_int("n"))


def get_event(app: App, req: Request) -> Any:
    return db.get_event(app.store, req.path_int("id"))


def list_tokens(app: App, req: Request) -> list:
    return [_token_view(token) for token in db.list_api_tokens(app.store)]


def create_token(app: App, req: Request) -> Response:
    body = req.json(CreateTokenBody)
    token, raw = auth.create_token(app.store, body.name)
    return Response({**_token_view(token), "token": raw}, status=201)


def revoke_token(app: App, req: Request) -> dict:
    return _token_view(auth.revoke_token(app.store, req.path_int("id")))


def _token_view(token: Any) -> dict:
    view = asdict(token)
    view.pop("token_hash")
    return view


# (метод, путь, обработчик, нужен ли токен)
ROUTES: list[tuple[str, str, Callable[[App, Request], Any], bool]] = [
    ("GET", "/", page, False),
    ("GET", "/manifest.json", manifest, False),
    ("POST", "/login", login, False),
    ("POST", "/logout", logout, False),
    ("GET", "/health", health, False),
    ("GET", "/meta/event-types", event_types, True),
    ("GET", "/projects", list_projects, True),
    ("POST", "/projects", create_project, True),
    ("GET", "/projects/{id}", get_project, True),
    ("PATCH", "/projects/{id}", update_project, True),
    ("DELETE", "/projects/{id}", delete_project, True),
    ("POST", "/projects/{id}/restore", restore_project, True),
    ("POST", "/projects/{id}/chats", create_chat, True),
    ("GET", "/chats/{id}", get_chat, True),
    ("PATCH", "/chats/{id}", update_chat, True),
    ("DELETE", "/chats/{id}", delete_chat, True),
    ("POST", "/chats/{id}/restore", restore_chat, True),
    ("POST", "/chats/{id}/messages", post_message, True),
    ("POST", "/tasks", create_task, True),
    ("GET", "/tasks", list_tasks, True),
    ("GET", "/tasks/{id}", get_task, True),
    ("GET", "/tasks/{id}/summary", task_summary, True),
    ("GET", "/tasks/{id}/events", task_events, True),
    ("GET", "/tasks/{id}/stream", task_stream, True),
    ("GET", "/tasks/{id}/context", task_context, True),
    ("POST", "/tasks/{id}/reply", reply_task, True),
    ("POST", "/tasks/{id}/cancel", cancel_task, True),
    ("POST", "/tasks/{id}/pause", pause_task, True),
    ("POST", "/tasks/{id}/resume", resume_task, True),
    ("POST", "/tasks/{id}/steps/{n}/retry", retry_step, True),
    ("GET", "/events/{id}", get_event, True),
    ("GET", "/tokens", list_tokens, True),
    ("POST", "/tokens", create_token, True),
    ("DELETE", "/tokens/{id}", revoke_token, True),
]


def _compile(pattern: str) -> re.Pattern[str]:
    return re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>\\d+)", pattern) + "$")


COMPILED_ROUTES = [
    (method, _compile(path), handler, private) for method, path, handler, private in ROUTES
]


def match_route(method: str, path: str) -> tuple[Callable, dict[str, str], bool]:
    path_found = False
    for route_method, pattern, handler, private in COMPILED_ROUTES:
        found = pattern.match(path)
        if found:
            path_found = True
            if route_method == method:
                return handler, found.groupdict(), private
    if path_found:
        raise ValidationError(f"метод {method} не поддерживается для {path}")
    raise NotFound("маршрут", path)


# ---------- сериализация ----------


def to_jsonable(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    raise TypeError(f"не сериализуется: {type(value).__name__}")


def encode(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, default=to_jsonable).encode("utf-8")


def brief_event(event: Any) -> dict:
    view = asdict(event)
    view["data"] = _brief(view["data"])
    return view


def _brief(value: Any) -> Any:
    if isinstance(value, str) and len(value) > BRIEF_LIMIT:
        return value[:BRIEF_LIMIT] + f"… [{len(value)} символов]"
    if isinstance(value, dict):
        return {
            key: _brief(item) for key, item in value.items() if key not in ("messages", "request")
        }
    if isinstance(value, list):
        return [_brief(item) for item in value[:50]]
    return value


# ---------- сервер ----------


class AgentServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, app: App) -> None:
        self.app = app
        super().__init__((app.config.host, app.config.port), RequestHandler)


class RequestHandler(BaseHTTPRequestHandler):
    server: AgentServer
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802 - имена задаёт http.server
        self.handle_request()

    def do_POST(self) -> None:  # noqa: N802
        self.handle_request()

    def do_PATCH(self) -> None:  # noqa: N802
        self.handle_request()

    def do_DELETE(self) -> None:  # noqa: N802
        self.handle_request()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        log.debug("http %s", format % args)

    def handle_request(self) -> None:
        app = self.server.app
        try:
            request = self.parse_request_data()
            handler, params, private = match_route(request.method, request.path)
            request.params = params
            if private:
                request.actor = auth.authenticate(app.store, self.read_token()).name
            result = handler(app, request)
        except AgentError as error:
            self.send_json(
                {"ok": False, "error": {"code": error.code, "message": str(error)}},
                error.http_status,
            )
            return
        except Exception as error:  # noqa: BLE001 - пишем в журнал и отвечаем 500
            log_event(app.store, None, EventType.ERROR, {"path": self.path, "error": repr(error)})
            self.send_json({"ok": False, "error": {"code": "internal", "message": str(error)}}, 500)
            return
        self.send_result(result)

    def parse_request_data(self) -> Request:
        parts = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ValidationError("слишком большое тело запроса")
        query = {key: values[-1] for key, values in parse_qs(parts.query).items()}
        return Request(
            method=self.command,
            path=parts.path.rstrip("/") or "/",
            params={},
            query=query,
            body=self.rfile.read(length) if length else b"",
            client=self.client_address[0],
        )

    def read_token(self) -> str:
        header = self.headers.get("Authorization", "")
        if header.startswith("Bearer "):
            return header.removeprefix("Bearer ").strip()
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        return cookie[COOKIE_NAME].value if COOKIE_NAME in cookie else ""

    def send_result(self, result: Any) -> None:
        if isinstance(result, StaticFile):
            self.send_static(result)
        elif isinstance(result, EventStream):
            self.send_stream(result)
        elif isinstance(result, Response):
            self.send_json({"ok": True, "data": result.data}, result.status, result.cookie)
        else:
            self.send_json({"ok": True, "data": result}, 200)

    def send_json(self, payload: dict, status: int, cookie: str | None = None) -> None:
        body = encode(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cookie is not None:
            self.send_header("Set-Cookie", self.cookie_header(cookie))
        self.end_headers()
        self.wfile.write(body)

    def cookie_header(self, value: str) -> str:
        max_age = COOKIE_MAX_AGE if value else 0
        secure = "; Secure" if self.server.app.config.cookie_secure else ""
        return (
            f"{COOKIE_NAME}={value}; Max-Age={max_age}; Path=/; HttpOnly; SameSite=Strict{secure}"
        )

    def send_static(self, static: StaticFile) -> None:
        body = resources.files("agent").joinpath("static", static.name).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", static.content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_stream(self, stream: EventStream) -> None:
        """SSE: события задачи по мере появления. Last-Event-ID — продолжить с места обрыва."""
        app = self.server.app
        last = int(self.headers.get("Last-Event-ID") or stream.after)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        idle = 0.0
        try:
            while True:
                events = db.list_events(app.store, stream.task_id, after=last)
                for event in events:
                    data = json.dumps(brief_event(event), ensure_ascii=False, default=to_jsonable)
                    self.wfile.write(
                        f"id: {event.id}\nevent: {event.type}\ndata: {data}\n\n".encode()
                    )
                    last = event.id
                if events:
                    idle = 0.0
                elif db.get_task(app.store, stream.task_id).status in TASK_FINAL_STATUSES:
                    self.wfile.write(b"event: end\ndata: {}\n\n")
                    break
                elif idle >= 15:
                    self.wfile.write(b": ping\n\n")
                    idle = 0.0
                self.wfile.flush()
                time.sleep(1)
                idle += 1
        except (BrokenPipeError, ConnectionResetError):
            return
