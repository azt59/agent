"""Точка входа: python -m agent <команда>.

serve                 запустить сервер и воркеры
token create <имя>    создать токен доступа (печатается один раз)
token list            список токенов
token revoke <id>     отозвать токен
dump <task_id>        журнал задачи в JSONL
replay <task_id>      повторить задачу на ответах модели из журнала, без сети к LLM
"""

import argparse
import json
import logging
import sys

from agent import auth, db, services
from agent.api import AgentServer, App, to_jsonable
from agent.config import Config, load_config
from agent.db import Database
from agent.errors import AgentError
from agent.events import EventType
from agent.llm import ReplayLLM, make_llm
from agent.runner import run_task
from agent.runtime import RunContext
from agent.worker import Workers, recover_interrupted

log = logging.getLogger("agent")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config()
        config.data_dir.mkdir(parents=True, exist_ok=True)
        store = db.open_database(config.db_path)
        return args.command_function(config, store, args)
    except AgentError as error:
        print(f"ошибка: {error}", file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m agent", description="Легковесный ИИ-агент")
    commands = parser.add_subparsers(required=True)
    commands.add_parser("serve", help="запустить сервер").set_defaults(command_function=serve)
    token = commands.add_parser("token", help="токены доступа")
    token_commands = token.add_subparsers(required=True)
    create = token_commands.add_parser("create")
    create.add_argument("name")
    create.set_defaults(command_function=token_create)
    token_commands.add_parser("list").set_defaults(command_function=token_list)
    revoke = token_commands.add_parser("revoke")
    revoke.add_argument("token_id", type=int)
    revoke.set_defaults(command_function=token_revoke)
    dump = commands.add_parser("dump", help="журнал задачи в JSONL")
    dump.add_argument("task_id", type=int)
    dump.set_defaults(command_function=dump_task)
    replay = commands.add_parser("replay", help="повтор задачи по журналу")
    replay.add_argument("task_id", type=int)
    replay.set_defaults(command_function=replay_task)
    return parser


def serve(config: Config, store: Database, args: argparse.Namespace) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run = RunContext(store=store, config=config, llm=make_llm(config))
    recovered = recover_interrupted(run)
    if recovered:
        log.info("восстановлены задачи после перезапуска: %s", recovered)
    workers = Workers(run, config.workers, config.poll_seconds)
    workers.start()
    app = App(store=store, config=config, wake=workers.submit, busy_count=workers.busy_count)
    server = AgentServer(app)
    log.info("агент слушает http://%s:%s", config.host, config.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("остановка")
    finally:
        server.server_close()
        workers.stop()
    return 0


def token_create(config: Config, store: Database, args: argparse.Namespace) -> int:
    token, raw = auth.create_token(store, args.name)
    print(f"токен {token.id} «{token.name}»: {raw}")
    print("сохраните его: показывается один раз")
    return 0


def token_list(config: Config, store: Database, args: argparse.Namespace) -> int:
    for token in db.list_api_tokens(store):
        state = f"отозван {token.revoked_at}" if token.revoked_at else "активен"
        print(f"{token.id}\t{token.name}\t{state}\tпоследний вход {token.last_used_at}")
    return 0


def token_revoke(config: Config, store: Database, args: argparse.Namespace) -> int:
    auth.revoke_token(store, args.token_id)
    print(f"токен {args.token_id} отозван")
    return 0


def dump_task(config: Config, store: Database, args: argparse.Namespace) -> int:
    db.get_task(store, args.task_id)
    for event in db.list_events(store, args.task_id):
        print(json.dumps(event, ensure_ascii=False, default=to_jsonable))
    return 0


def replay_task(config: Config, store: Database, args: argparse.Namespace) -> int:
    """Новая задача с той же целью; модель отвечает текстами из журнала старой."""
    source = db.get_task(store, args.task_id)
    responses = db.list_events_by_type(store, source.id, EventType.LLM_RESPONSE.value)
    llm = ReplayLLM([event.data["text"] for event in responses])
    run = RunContext(store=store, config=config, llm=llm)
    task = services.create_task(store, config, lambda task_id: None, source.goal, source.config)
    task = run_task(run, task.id)
    print(services.task_summary(store, task.id))
    return 0


if __name__ == "__main__":
    sys.exit(main())
