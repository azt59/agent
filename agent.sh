#!/usr/bin/env bash
# Управление агентом:
#   start | stop | restart | status | logs | update | token <имя> | install-service | remove-service
# Если установлена служба systemd (install-service, для серверов Ubuntu), команды
# start/stop/restart/status управляют ею. Иначе агент работает фоновым процессом
# с циклом перезапуска (Termux и машины без systemd).
set -euo pipefail

CODE_DIR="$(cd "$(dirname "$0")" && pwd)"
DATA_DIR="${AGENT_DATA_DIR:-$HOME/.agent}"
ENV_FILE="$DATA_DIR/env"
PID_FILE="$DATA_DIR/agent.pid"
LOG_FILE="$DATA_DIR/agent.log"
SERVICE_NAME="agent"
SERVICE_FILE="/etc/systemd/system/$SERVICE_NAME.service"

load_env() {
  [ -f "$ENV_FILE" ] || { echo "нет $ENV_FILE: запустите install.sh"; exit 1; }
  set -a; . "$ENV_FILE"; set +a
}

has_service() {
  [ -f "$SERVICE_FILE" ] && command -v systemctl >/dev/null 2>&1
}

is_running() {
  [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null
}

start() {
  if has_service; then sudo systemctl start "$SERVICE_NAME"; echo "служба запущена"; return; fi
  if is_running; then echo "уже запущен (pid $(cat "$PID_FILE"))"; return; fi
  load_env
  if command -v termux-wake-lock >/dev/null 2>&1; then termux-wake-lock; fi
  cd "$CODE_DIR"
  # Цикл перезапуска: при падении ждём 2 секунды и запускаем снова.
  nohup bash -c 'while true; do python3 -m agent serve; echo "агент упал, перезапуск через 2 с"; sleep 2; done' \
    >> "$LOG_FILE" 2>&1 &
  echo $! > "$PID_FILE"
  echo "запущен (pid $!), лог: $LOG_FILE"
}

stop() {
  if has_service; then sudo systemctl stop "$SERVICE_NAME"; echo "служба остановлена"; return; fi
  if ! is_running; then echo "не запущен"; rm -f "$PID_FILE"; return; fi
  local pid children
  pid="$(cat "$PID_FILE")"
  children="$(pgrep -P "$pid" || true)"
  kill "$pid" 2>/dev/null || true          # сначала цикл перезапуска, потом сам сервер
  if [ -n "$children" ]; then kill $children 2>/dev/null || true; fi
  rm -f "$PID_FILE"
  if command -v termux-wake-unlock >/dev/null 2>&1; then termux-wake-unlock; fi
  echo "остановлен"
}

status() {
  if has_service; then
    systemctl is-active "$SERVICE_NAME" || true
  elif is_running; then
    echo "процесс жив (pid $(cat "$PID_FILE"))"
  else
    echo "не запущен"
  fi
  load_env
  curl -fsS "http://${AGENT_HOST:-127.0.0.1}:${AGENT_PORT:-8080}/health" && echo || echo "сервер не отвечает"
}

install_service() {
  command -v systemctl >/dev/null 2>&1 || { echo "systemd не найден"; exit 1; }
  load_env
  if is_running; then stop; fi
  local python
  python="$(command -v python3)"
  touch "$LOG_FILE"          # файл лога создаётся от имени пользователя, а не root
  sudo tee "$SERVICE_FILE" > /dev/null <<UNIT
[Unit]
Description=Агент: легковесный ИИ-агент
After=network-online.target tailscaled.service
Wants=network-online.target

[Service]
User=$(id -un)
WorkingDirectory=$CODE_DIR
EnvironmentFile=$ENV_FILE
ExecStart=$python -m agent serve
Restart=always
RestartSec=2
StandardOutput=append:$LOG_FILE
StandardError=append:$LOG_FILE
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNIT
  sudo systemctl daemon-reload
  sudo systemctl enable --now "$SERVICE_NAME"
  echo "служба $SERVICE_NAME установлена и запущена, переживёт перезагрузку сервера"
}

remove_service() {
  has_service || { echo "служба не установлена"; return; }
  sudo systemctl disable --now "$SERVICE_NAME"
  sudo rm -f "$SERVICE_FILE"
  sudo systemctl daemon-reload
  echo "служба удалена"
}

case "${1:-}" in
  start) start ;;
  stop) stop ;;
  restart) stop; start ;;
  status) status ;;
  logs) tail -n 100 -f "$LOG_FILE" ;;
  update) git -C "$CODE_DIR" pull --ff-only && stop && start ;;
  token) load_env; cd "$CODE_DIR" && python3 -m agent token create "${2:-телефон}" ;;
  install-service) install_service ;;
  remove-service) remove_service ;;
  *) echo "использование: agent.sh start|stop|restart|status|logs|update|token <имя>|install-service|remove-service"
     exit 1 ;;
esac
