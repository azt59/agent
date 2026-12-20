#!/usr/bin/env bash
# Управление агентом: start | stop | restart | status | logs | update | token <имя>
set -euo pipefail

CODE_DIR="$(cd "$(dirname "$0")" && pwd)"
DATA_DIR="${AGENT_DATA_DIR:-$HOME/.agent}"
ENV_FILE="$DATA_DIR/env"
PID_FILE="$DATA_DIR/agent.pid"
LOG_FILE="$DATA_DIR/agent.log"

load_env() {
  [ -f "$ENV_FILE" ] || { echo "нет $ENV_FILE: запустите install.sh"; exit 1; }
  set -a; . "$ENV_FILE"; set +a
}

is_running() {
  [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null
}

start() {
  if is_running; then echo "уже запущен (pid $(cat "$PID_FILE"))"; return; fi
  load_env
  command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock
  cd "$CODE_DIR"
  # Цикл перезапуска: при падении ждём 2 секунды и запускаем снова.
  nohup bash -c 'while true; do python3 -m agent serve; echo "агент упал, перезапуск через 2 с"; sleep 2; done' \
    >> "$LOG_FILE" 2>&1 &
  echo $! > "$PID_FILE"
  echo "запущен (pid $!), лог: $LOG_FILE"
}

stop() {
  if ! is_running; then echo "не запущен"; rm -f "$PID_FILE"; return; fi
  local pid
  pid="$(cat "$PID_FILE")"
  local children
  children="$(pgrep -P "$pid" || true)"
  kill "$pid" 2>/dev/null || true          # сначала цикл перезапуска, потом сам сервер
  [ -n "$children" ] && kill $children 2>/dev/null || true
  rm -f "$PID_FILE"
  command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock
  echo "остановлен"
}

status() {
  if is_running; then echo "процесс жив (pid $(cat "$PID_FILE"))"; else echo "не запущен"; fi
  load_env
  curl -fsS "http://127.0.0.1:${AGENT_PORT:-8080}/health" && echo || echo "сервер не отвечает"
}

case "${1:-}" in
  start) start ;;
  stop) stop ;;
  restart) stop; start ;;
  status) status ;;
  logs) tail -n 100 -f "$LOG_FILE" ;;
  update) git -C "$CODE_DIR" pull --ff-only && stop && start ;;
  token) load_env; cd "$CODE_DIR" && python3 -m agent token create "${2:-телефон}" ;;
  *) echo "использование: agent.sh start|stop|restart|status|logs|update|token <имя>"; exit 1 ;;
esac
