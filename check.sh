#!/usr/bin/env bash
# Проверка перед пушем: формат, линт, тесты. Тот же скрипт идёт в GitHub Actions.
set -euo pipefail
cd "$(dirname "$0")"
ruff format --check .
ruff check .
python3 -m unittest discover -s tests -t .
