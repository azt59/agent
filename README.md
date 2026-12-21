# Агент

Легковесный прозрачный ИИ-агент: принимает задачу по HTTP, просит модель составить план из шагов и выполняет шаги по одному, записывая каждое действие в журнал. Python 3.11+, только стандартная библиотека, SQLite, любой OpenAI-совместимый API.

## Установка на телефон (Termux)

```sh
curl -fsSL https://raw.githubusercontent.com/azt59/agent/main/install.sh | bash
~/agent/agent.sh start
```

Затем откройте в браузере телефона http://127.0.0.1:8080 и войдите с токеном, который напечатал install.sh. Настройки (адрес API, модель, ключ) лежат в `~/.agent/env`.

| Команда | Что делает |
|---|---|
| `agent.sh start` / `stop` / `restart` | запуск в фоне с wake-lock и автоперезапуском / остановка |
| `agent.sh status` | жив ли процесс, сколько задач в работе |
| `agent.sh logs` | хвост лога `~/.agent/agent.log` |
| `agent.sh update` | `git pull` и перезапуск, миграции базы применяются сами |
| `agent.sh token <имя>` | новый токен доступа |
| `agent.sh install-service` / `remove-service` | служба systemd на сервере (см. ниже) |

## Сервер Ubuntu (24.04 и новее)

Нужен Python 3.11+: на Ubuntu 24.04 он стоит из коробки, на 22.04 его придётся поставить отдельно. Ставьте агента под обычным пользователем, не root: инструмент `run_shell` выполняет команды от имени этого пользователя.

```sh
curl -fsSL https://raw.githubusercontent.com/azt59/agent/main/install.sh | bash
~/agent/agent.sh install-service
~/agent/agent.sh status
```

`install-service` создаёт службу systemd `agent`: она запускается при загрузке сервера и перезапускается при падении. После этого `agent.sh start|stop|restart|status` управляют службой, а `agent.sh logs` показывает лог `~/.agent/agent.log`. Убрать службу можно командой `agent.sh remove-service`.

**Сервер в домашней сети.** Если сервер и телефон в одной сети Wi-Fi, а порты в интернет не открыты, укажите в установщике адрес сервера в локальной сети (или впишите `AGENT_HOST=192.168.1.2` в `~/.agent/env` и выполните `agent.sh restart`). Страница откроется с телефона по адресу http://192.168.1.2:8080. Трафик в локальной сети не шифруется, поэтому так стоит делать только в своей домашней сети.

По умолчанию сервер слушает только `127.0.0.1:8080`. Вне домашней сети страницу открывают одним из двух способов. Порт 8080 в интернет не открывайте: тогда агента защищает только токен.

**Способ 1. SSH-туннель из Termux.** На сервере ничего не меняется. На телефоне:

```sh
pkg install openssh
ssh -N -L 8080:127.0.0.1:8080 пользователь@адрес-сервера
```

Пока команда работает, страница открывается в браузере телефона по адресу http://127.0.0.1:8080.

**Способ 2. Tailscale (частная сеть).** Работает без Termux и без открытых портов. Поставьте Tailscale на сервер и приложение Tailscale на телефон под одним аккаунтом:

```sh
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
echo "AGENT_HOST=$(tailscale ip -4)" >> ~/.agent/env
~/agent/agent.sh restart
```

Страница: `http://<адрес из tailscale ip -4>:8080`. Агент слушает только адрес в сети Tailscale, а трафик шифруется самим Tailscale.

## Настройки (`~/.agent/env`)

| Переменная | Пример |
|---|---|
| `LLM_BASE_URL` | `https://api.openai.com/v1`, `https://openrouter.ai/api/v1`, `http://localhost:11434/v1` |
| `LLM_API_KEY` | ключ провайдера |
| `LLM_MODEL` | `gpt-4.1-mini` |
| `LLM_JSON_MODE` | `true`, если провайдер поддерживает `response_format` |
| `LLM_EXTRA` | `{"temperature": 0}` |
| `AGENT_PORT`, `AGENT_HOST`, `AGENT_WORKERS` | `8080`, `127.0.0.1`, `2` |
| `AGENT_TASK_<ЛИМИТ>` | `AGENT_TASK_MAX_STEPS=30`, `AGENT_TASK_AUTONOMY="strict"` (значение в JSON) |

## API

Все ответы: `{"ok": true, "data": ...}` или `{"ok": false, "error": {"code", "message"}}`. Авторизация: `Authorization: Bearer <token>`.

```sh
curl -H "Authorization: Bearer $T" -d '{"name": "Дом"}' localhost:8080/projects
curl -H "Authorization: Bearer $T" -d '{"title": "Покупки"}' localhost:8080/projects/2/chats
curl -H "Authorization: Bearer $T" -d '{"text": "Привет"}' localhost:8080/chats/1/messages
curl -H "Authorization: Bearer $T" localhost:8080/tasks/1/summary
```

Полный список маршрутов — таблица `ROUTES` в `agent/api.py`.

## Отладка

- Страница, режим «Отладка»: каждое событие задачи, промпт по слоям, ответы модели.
- `python -m agent dump <task_id>` — журнал задачи в JSONL.
- `python -m agent replay <task_id>` — повтор задачи на ответах модели из журнала.
- `GET /tasks/{id}/context?step=N` — какой промпт получит модель, без её вызова.

## Разработка

`./check.sh` — ruff и тесты. Правила кода — в [CLAUDE.md](CLAUDE.md).
