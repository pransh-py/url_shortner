#!/usr/bin/env bash
# Use the same project-local tooling and index as bootstrap.
set -euo pipefail

project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_root"
uv="$project_root/.local/tools/uv/bin/uv"
if [[ ! -x "$uv" ]]; then
  printf '%s\n' 'Run ./scripts/bootstrap.sh first.' >&2
  exit 1
fi
export UV_PYTHON_DOWNLOADS=never
export UV_CACHE_DIR="$project_root/.local/cache/uv"
"$uv" --no-config lock --check --default-index https://pypi.org/simple
"$uv" --no-config sync --frozen --no-build --default-index https://pypi.org/simple
.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests
.venv/bin/python -m compileall -q src
.venv/bin/python -c 'import fastapi, psycopg, redis, uvicorn; from url_shortener import config, doctor, migrate; print("Application and dependency imports OK")'
.venv/bin/python -m pytest
