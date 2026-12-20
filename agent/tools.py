"""Инструменты агента. Каждый — класс с общим интерфейсом Tool.

Реестр собирается явно в build_tools(): без декораторов-регистраторов.
Файловые инструменты работают только внутри рабочей папки проекта.
"""

import re
import shutil
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from agent import db
from agent.config import TaskSettings
from agent.db import Database
from agent.errors import ToolError
from agent.models import Task

PLACEHOLDER = re.compile(r"\{\{step\.(\d+)\.output\}\}")
HTTP_MAX_BYTES = 2_000_000
READ_MAX_CHARS = 100_000


@dataclass(frozen=True)
class ArgSpec:
    type: type
    description: str
    required: bool = True


@dataclass
class ToolContext:
    store: Database
    task: Task
    workdir: Path
    settings: TaskSettings


class Tool:
    """Общий интерфейс инструмента."""

    name = ""
    description = ""
    args: dict[str, ArgSpec] = {}
    idempotent = True
    needs_approval = False

    def run(self, args: dict, context: ToolContext) -> str:
        raise NotImplementedError

    def describe(self, args: dict, result: str) -> str:
        """outcome шага для человека, без вызова модели."""
        return f"Готово, {len(result)} символов."


def validate_args(tool: Tool, args: dict, allow_placeholders: bool = False) -> str:
    """Возвращает текст проблемы или пустую строку, если аргументы верны."""
    unknown = set(args) - set(tool.args)
    if unknown:
        return f"{tool.name}: неизвестные аргументы {sorted(unknown)}"
    for name, spec in tool.args.items():
        if name not in args:
            if spec.required:
                return f"{tool.name}: нет обязательного аргумента {name}"
            continue
        value = args[name]
        if allow_placeholders and isinstance(value, str) and PLACEHOLDER.search(value):
            continue
        if spec.type is int and isinstance(value, bool) or not isinstance(value, spec.type):
            return f"{tool.name}: аргумент {name} должен быть типа {spec.type.__name__}"
    return ""


def describe_tools(tools: dict[str, "Tool"]) -> str:
    """Текст для модели: имя, описание и аргументы каждого инструмента."""
    lines = []
    for tool in tools.values():
        flags = " [нужно подтверждение пользователя]" if tool.needs_approval else ""
        lines.append(f"- {tool.name}: {tool.description}{flags}")
        for name, spec in tool.args.items():
            required = "обязательный" if spec.required else "необязательный"
            lines.append(f"    {name} ({spec.type.__name__}, {required}): {spec.description}")
    return "\n".join(lines)


def safe_path(workdir: Path, relative: str) -> Path:
    """Путь внутри рабочей папки. Выход за её пределы — ошибка."""
    root = workdir.resolve()
    target = (root / relative).resolve()
    if target != root and root not in target.parents:
        raise ToolError(f"путь {relative!r} выходит за пределы рабочей папки")
    return target


class HttpGet(Tool):
    name = "http_get"
    description = "Скачать страницу или ответ API по URL (GET). Возвращает текст."
    args = {"url": ArgSpec(str, "адрес http:// или https://")}

    def run(self, args: dict, context: ToolContext) -> str:
        url = args["url"]
        if not url.startswith(("http://", "https://")):
            raise ToolError("поддерживаются только адреса http:// и https://")
        request = urllib.request.Request(url, headers={"User-Agent": "agent/0.1"})
        try:
            with urllib.request.urlopen(request, timeout=context.settings.tool_timeout) as resp:
                body = resp.read(HTTP_MAX_BYTES)
                charset = resp.headers.get_content_charset() or "utf-8"
        except urllib.error.HTTPError as error:
            raise ToolError(f"сайт ответил {error.code}") from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise ToolError(f"не удалось скачать: {error}") from error
        return body.decode(charset, "replace")

    def describe(self, args: dict, result: str) -> str:
        return f"Получено {len(result) // 1024} КБ с {args['url']}."


class ReadFile(Tool):
    name = "read_file"
    description = "Прочитать текстовый файл из рабочей папки, целиком или диапазон строк."
    args = {
        "path": ArgSpec(str, "путь относительно рабочей папки"),
        "start_line": ArgSpec(int, "первая строка, с 1", required=False),
        "end_line": ArgSpec(int, "последняя строка включительно", required=False),
    }

    def run(self, args: dict, context: ToolContext) -> str:
        path = safe_path(context.workdir, args["path"])
        if not path.is_file():
            raise ToolError(f"файла {args['path']} нет")
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(args.get("start_line", 1), 1)
        end = args.get("end_line", len(lines))
        text = "\n".join(lines[start - 1 : end])
        if len(text) > READ_MAX_CHARS:
            raise ToolError(f"фрагмент больше {READ_MAX_CHARS} символов, укажите диапазон строк")
        return text

    def describe(self, args: dict, result: str) -> str:
        return f"Прочитано {len(result.splitlines())} строк из {args['path']}."


class WriteFile(Tool):
    name = "write_file"
    description = "Записать текст в файл рабочей папки (перезаписывает файл)."
    args = {
        "path": ArgSpec(str, "путь относительно рабочей папки"),
        "content": ArgSpec(str, "содержимое файла"),
    }

    def run(self, args: dict, context: ToolContext) -> str:
        path = safe_path(context.workdir, args["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(args["content"], encoding="utf-8")
        return f"записано {len(args['content'])} символов в {args['path']}"

    def describe(self, args: dict, result: str) -> str:
        return f"Записан файл {args['path']}."


class ListDir(Tool):
    name = "list_dir"
    description = "Список файлов и папок в рабочей папке."
    args = {"path": ArgSpec(str, "папка относительно рабочей, по умолчанию .", required=False)}

    def run(self, args: dict, context: ToolContext) -> str:
        path = safe_path(context.workdir, args.get("path", "."))
        if not path.is_dir():
            raise ToolError(f"папки {args.get('path', '.')} нет")
        entries = []
        for item in sorted(path.iterdir()):
            suffix = "/" if item.is_dir() else f"  {item.stat().st_size} байт"
            entries.append(f"{item.name}{suffix}")
        return "\n".join(entries) or "(пусто)"

    def describe(self, args: dict, result: str) -> str:
        return f"В папке {len(result.splitlines())} элементов."


class RunShell(Tool):
    name = "run_shell"
    description = "Выполнить команду оболочки в рабочей папке с таймаутом."
    args = {"command": ArgSpec(str, "команда sh")}
    idempotent = False
    needs_approval = True

    def run(self, args: dict, context: ToolContext) -> str:
        try:
            completed = subprocess.run(
                args["command"],
                shell=True,
                cwd=context.workdir,
                capture_output=True,
                text=True,
                timeout=context.settings.tool_timeout,
            )
        except subprocess.TimeoutExpired as error:
            raise ToolError(f"команда не уложилась в {context.settings.tool_timeout} с") from error
        output = f"код выхода {completed.returncode}\n{completed.stdout}{completed.stderr}"
        if completed.returncode != 0:
            raise ToolError(output)
        return output

    def describe(self, args: dict, result: str) -> str:
        return f"Команда выполнена, вывод {len(result)} символов."


class Note(Tool):
    name = "note"
    description = (
        "Записать короткий факт в заметки задачи (scope=task) или проекта (scope=project). "
        "Заметки всегда видны модели; заметки проекта видны во всех чатах."
    )
    args = {
        "text": ArgSpec(str, "факт или решение, одна-две строки"),
        "scope": ArgSpec(str, "task или project", required=False),
    }

    def run(self, args: dict, context: ToolContext) -> str:
        scope = args.get("scope", "task")
        line = args["text"].strip()
        if scope == "task":
            task = db.get_task(context.store, context.task.id)
            db.update_task(context.store, task.id, notes=_append_line(task.notes, line))
        elif scope == "project":
            project = db.get_project(context.store, context.task.project_id)
            db.update_project(context.store, project.id, notes=_append_line(project.notes, line))
        else:
            raise ToolError("scope должен быть task или project")
        return f"заметка сохранена ({scope})"

    def describe(self, args: dict, result: str) -> str:
        return f"Заметка: {args['text'][:80]}"


class Recall(Tool):
    name = "recall"
    description = "Найти текст в результатах шагов, заметках и файлах задачи. Возвращает id."
    args = {"query": ArgSpec(str, "что искать")}

    def run(self, args: dict, context: ToolContext) -> str:
        query = args["query"]
        lines = []
        for step in db.search_steps(context.store, context.task.id, query):
            lines.append(f"step:{step.n}  {_snippet(step.output, query)}")
        task = db.get_task(context.store, context.task.id)
        if query.lower() in task.notes.lower():
            lines.append(f"note:*  {_snippet(task.notes, query)}")
        lines.extend(_search_files(context.workdir, query))
        return "\n".join(lines) or "ничего не найдено"

    def describe(self, args: dict, result: str) -> str:
        return f"Поиск «{args['query']}»: {len(result.splitlines())} совпадений."


class Pin(Tool):
    name = "pin"
    description = "Закрепить элемент каталога (например step:2), чтобы он был во всех вызовах."
    args = {"id": ArgSpec(str, "идентификатор из каталога")}

    def run(self, args: dict, context: ToolContext) -> str:
        task = db.get_task(context.store, context.task.id)
        if args["id"] in task.pins:
            return f"{args['id']} уже закреплён"
        if len(task.pins) >= context.settings.pin_limit:
            raise ToolError(f"закреплено максимум {context.settings.pin_limit} элементов")
        db.update_task(context.store, task.id, pins=[*task.pins, args["id"]])
        return f"{args['id']} закреплён"


class Unpin(Tool):
    name = "unpin"
    description = "Открепить элемент каталога."
    args = {"id": ArgSpec(str, "идентификатор из каталога")}

    def run(self, args: dict, context: ToolContext) -> str:
        task = db.get_task(context.store, context.task.id)
        pins = [item for item in task.pins if item != args["id"]]
        db.update_task(context.store, task.id, pins=pins)
        return f"{args['id']} откреплён"


class Notify(Tool):
    name = "notify"
    description = "Показать уведомление на телефоне (Termux:API). Без него — только журнал."
    args = {"text": ArgSpec(str, "текст уведомления")}

    def run(self, args: dict, context: ToolContext) -> str:
        if shutil.which("termux-notification") is None:
            return "termux-notification не найден, уведомление только в журнале"
        subprocess.run(
            ["termux-notification", "--title", "Агент", "--content", args["text"]],
            timeout=context.settings.tool_timeout,
            check=False,
        )
        return "уведомление показано"


def build_tools(allowed: list[str] | None = None) -> dict[str, Tool]:
    """Реестр инструментов. allowed — список имён из настроек проекта (пусто = все)."""
    every = [
        HttpGet(),
        ReadFile(),
        WriteFile(),
        ListDir(),
        RunShell(),
        Note(),
        Recall(),
        Pin(),
        Unpin(),
        Notify(),
    ]
    return {tool.name: tool for tool in every if not allowed or tool.name in allowed}


def _append_line(text: str, line: str) -> str:
    return f"{text}\n{line}".strip()


def _snippet(text: str, query: str, width: int = 80) -> str:
    position = text.lower().find(query.lower())
    start = max(position - width // 2, 0)
    return text[start : start + width].replace("\n", " ")


def _search_files(workdir: Path, query: str, limit: int = 10) -> list[str]:
    if not workdir.is_dir():
        return []
    hits = []
    for path in sorted(workdir.rglob("*")):
        if len(hits) >= limit:
            break
        if not path.is_file() or path.stat().st_size > 1_000_000:
            continue
        relative = path.relative_to(workdir).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        if query.lower() in relative.lower() or query.lower() in text.lower():
            hits.append(f"file:{relative}  {_snippet(text, query)}")
    return hits
