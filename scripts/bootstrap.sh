#!/usr/bin/env bash
# Install project-local tooling; never replace global Python or overwrite secrets.
set -euo pipefail

project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_root"
umask 077
uv_version=0.13.1
tool_dir="$project_root/.local/tools/uv"

if ! command -v python3 >/dev/null 2>&1; then
  printf '%s\n' 'Python 3.14.8 is required. Install it, then rerun this script.' >&2
  exit 1
fi
python3 - <<'PY'
import sys
if sys.version_info[:3] != (3, 14, 8):
    raise SystemExit('This scaffold is pinned to Python 3.14.8; install that patch first.')
PY

if [[ ! -x "$tool_dir/bin/uv" ]]; then
  python3 -m venv "$tool_dir"
  "$tool_dir/bin/python" -m pip install --disable-pip-version-check \
    --only-binary=:all: --index-url https://pypi.org/simple "uv==$uv_version"
fi
read -r tool_name tool_version _ <<< "$("$tool_dir/bin/uv" --version)"
if [[ "$tool_name" != uv || "$tool_version" != "$uv_version" ]]; then
  printf '%s\n' "Expected project-local uv $uv_version; update the tool environment deliberately." >&2
  exit 1
fi

python3 - <<'PY'
from pathlib import Path
import os
import secrets

directory = Path('.local/secrets')
directory.mkdir(parents=True, exist_ok=True)
directory.chmod(0o700)
for name in ('pg_superuser_password', 'URLSHORT_PG_PASSWORD', 'URLSHORT_LOCAL_FIXTURE_KEY'):
    target = directory / name
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if not target.is_file() or not target.read_text().strip():
            raise SystemExit(f'Existing secret file {name} is invalid; it was not overwritten.')
        continue
    with os.fdopen(fd, 'w') as stream:
        stream.write(secrets.token_hex(24) + '\n')
try:
    fd = os.open('.env', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
except FileExistsError:
    pass
else:
    with os.fdopen(fd, 'w') as stream:
        stream.write(Path('.env.example').read_text())
print('Local configuration and password files are ready; existing values were preserved.')
PY

export UV_PYTHON_DOWNLOADS=never
export UV_CACHE_DIR="$project_root/.local/cache/uv"
"$tool_dir/bin/uv" --no-config sync --frozen --no-build --default-index https://pypi.org/simple
.venv/bin/python -m url_shortener.doctor --config-only
printf '%s\n' 'Ready. Start the three local services with: docker compose up -d --wait'
