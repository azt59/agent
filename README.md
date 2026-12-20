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
