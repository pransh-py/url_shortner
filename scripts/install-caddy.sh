#!/usr/bin/env bash
# Install a pinned official release locally, checking its digest before extraction.
set -euo pipefail
project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_root"
.venv/bin/python - <<'PY'
import hashlib
import io
import os
import platform
import tarfile
from pathlib import Path

import httpx

version = '2.11.9'
# Digests from the official GitHub release asset metadata for v2.11.9.
digests = {
    ('Darwin', 'arm64'): ('mac_arm64', 'd075afc620376679a77b453399bf7ada264cab3280b2833e4ed1372abc0c1c13'),
    ('Darwin', 'x86_64'): ('mac_amd64', '22af256a2cc45606f6bfa8786cd89130529331319665926f4e972234a658fb30'),
    ('Linux', 'aarch64'): ('linux_arm64', '5e377cff994fc9362a6fcf695c53f226cfca3a3ef85bd3a3687cf252d6310165'),
    ('Linux', 'x86_64'): ('linux_amd64', '5b8cb7faf8726a2028ad96a66e54e6e81e8f361bc6175e5d22bbd997cc5177fb'),
}
try:
    target, expected = digests[platform.system(), platform.machine()]
except KeyError:
    raise SystemExit('Unsupported host platform; no binary was installed.') from None
directory = Path('.local/tools/caddy')
directory.mkdir(parents=True, exist_ok=True)
archive = directory / f'caddy_{version}_{target}.tar.gz'
if archive.exists():
    data = archive.read_bytes()
else:
    url = f'https://github.com/caddyserver/caddy/releases/download/v{version}/{archive.name}'
    with httpx.Client(follow_redirects=True, timeout=60) as client:
        response = client.get(url)
        response.raise_for_status()
        data = response.content
if hashlib.sha256(data).hexdigest() != expected:
    raise SystemExit('Caddy archive checksum mismatch; nothing was executed or installed.')
archive.write_bytes(data)
with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as bundle:
    member = bundle.getmember('caddy')
    if not member.isfile():
        raise SystemExit('Expected a regular caddy executable.')
    binary = bundle.extractfile(member).read()
temporary = directory / 'caddy.tmp'
temporary.write_bytes(binary)
temporary.chmod(0o755)
os.replace(temporary, directory / 'caddy')
print(f'Installed Caddy {version} ({target}); SHA-256 matched the pinned official archive.')
PY
