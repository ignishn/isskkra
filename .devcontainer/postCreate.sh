#!/usr/bin/env sh

set -e

uv sync
export VIRTUAL_ENV_DISABLE_PROMPT=1
export PYTHONPATH="generated:$PYTHONPATH"
. .venv/bin/activate
./scripts/generate_yandex_stt.sh
