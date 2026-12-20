#!/usr/bin/env bash
# Установка агента в Termux (или любой Linux) одной командой:
#   curl -fsSL https://raw.githubusercontent.com/azt59/agent/main/install.sh | bash
# Делает пять вещей: ставит python и git, клонирует код, создаёт папку данных
# с файлом настроек, создаёт первый токен доступа, настраивает автозапуск.
set -euo pipefail

REPO="${REPO_URL:-https://github.com/azt59/agent.git}"  # не AGENT_*: такие имена проверяет config.py
CODE_DIR="$HOME/agent"
DATA_DIR="$HOME/.agent"
ENV_FILE="$DATA_DIR/env"

ask() {  # ask <вопрос> <по умолчанию>: вопрос и ответ идут через терминал,
         # даже когда скрипт пришёл через pipe; без терминала берётся умолчание
  local answer=""
  if { exec 3<>/dev/tty; } 2>/dev/null; then
    printf '%s [%s]: ' "$1" "$2" >&3
    read -r answer <&3 || true
    exec 3>&-
  fi
  echo "${answer:-$2}"
}

echo "1/5 Пакеты"
if command -v pkg >/dev/null 2>&1; then                       # Termux
  command -v python >/dev/null 2>&1 || pkg install -y python
  command -v git >/dev/null 2>&1 || pkg install -y git
elif command -v apt-get >/dev/null 2>&1; then                 # Ubuntu, Debian
  if ! command -v python3 >/dev/null 2>&1 || ! command -v git >/dev/null 2>&1 \
     || ! command -v curl >/dev/null 2>&1; then
    sudo apt-get update && sudo apt-get install -y python3 git curl
  fi
fi
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
  echo "Нужен Python 3.11 или новее, а установлен $(python3 --version 2>&1)."
  echo "На Ubuntu это версия 24.04 и новее; на 22.04: sudo apt install python3.11 и ссылка python3 на неё."
  exit 1
fi

echo "2/5 Код в $CODE_DIR"
if [ -d "$CODE_DIR/.git" ]; then git -C "$CODE_DIR" pull --ff-only; else git clone "$REPO" "$CODE_DIR"; fi

echo "3/5 Данные и настройки в $DATA_DIR"
mkdir -p "$DATA_DIR"
chmod 700 "$DATA_DIR"
if [ ! -f "$ENV_FILE" ]; then
  base_url=$(ask "Адрес OpenAI-совместимого API" "https://api.openai.com/v1")
  model=$(ask "Модель" "gpt-4.1-mini")
  api_key=$(ask "Ключ API (можно вписать позже в $ENV_FILE)" "")
  host="127.0.0.1"
  if [ ! -d "$HOME/.termux" ]; then
    echo "Адрес, на котором слушает агент: 127.0.0.1 — только этот компьютер,"
    echo "IP сервера в локальной сети (например 192.168.1.2) — страница откроется с телефона по Wi-Fi."
    host=$(ask "Адрес" "127.0.0.1")
  fi
  umask 077
  cat > "$ENV_FILE" <<ENV
AGENT_DATA_DIR=$DATA_DIR
LLM_BASE_URL=$base_url
LLM_MODEL=$model
LLM_API_KEY=$api_key
AGENT_HOST=$host
ENV
fi
chmod 600 "$ENV_FILE"

echo "4/5 Токен доступа"
(set -a; . "$ENV_FILE"; set +a; cd "$CODE_DIR" && python3 -m agent token create телефон)

echo "5/5 Автозапуск"
if [ -d "$HOME/.termux" ]; then
  mkdir -p "$HOME/.termux/boot"
  printf '#!/data/data/com.termux/files/usr/bin/sh\n"%s/agent.sh" start\n' "$CODE_DIR" \
    > "$HOME/.termux/boot/start-agent.sh"
  chmod +x "$HOME/.termux/boot/start-agent.sh"
fi
chmod +x "$CODE_DIR/agent.sh"

if [ -d "$HOME/.termux" ]; then
  cat <<TEXT

Готово. Запуск:   ~/agent/agent.sh start
Страница:         http://127.0.0.1:8080  (войти с токеном выше)

Чтобы Android не убивал агента:
  - отключите оптимизацию батареи для Termux в настройках Android;
  - установите приложение Termux:Boot и откройте его один раз (автозапуск после перезагрузки);
  - по желанию Termux:API и pkg install termux-api — для уведомлений.
TEXT
else
  host=$(grep '^AGENT_HOST=' "$ENV_FILE" | cut -d= -f2)
  cat <<TEXT

Готово. Запуск:   ~/agent/agent.sh start
Страница:         http://${host:-127.0.0.1}:8080  (войти с токеном выше)
Настройки:        $ENV_FILE  (после правки: ~/agent/agent.sh restart)
Автозапуск после перезагрузки, если понадобится: ~/agent/agent.sh install-service
TEXT
fi
