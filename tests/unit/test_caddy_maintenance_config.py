"""A maintenance edge must preserve the data services and certificate storage."""

import json
import os
import subprocess
from pathlib import Path


def test_maintenance_override_only_changes_the_caddyfile(tmp_path):
    root = Path(__file__).resolve().parents[2]
    env = {key: value for key, value in os.environ.items() if not key.startswith("URLSHORT_")}
    env.update(
        URLSHORT_IMAGE="example.invalid/reviewed@sha256:" + "a" * 64,
        URLSHORT_SECRETS_DIR=str(tmp_path / "private"),
        URLSHORT_CADDY_DATA_DIR=str(tmp_path / "data"),
        URLSHORT_CADDY_CONFIG_DIR=str(tmp_path / "config"),
        URLSHORT_ROOT_HOST="url-ly.in",
        URLSHORT_APP_HOST="app.url-ly.in",
        URLSHORT_SHORT_HOST="s.url-ly.in",
        URLSHORT_QUEUE_REGION="ap-south-1",
        URLSHORT_QUEUE_URL="https://sqs.ap-south-1.amazonaws.com/000000000001/events",
        URLSHORT_CADDY_TLS="operator@example.com",
        URLSHORT_ACME_CA="https://acme-staging-v02.api.letsencrypt.org/directory",
    )
    command = [
        "docker",
        "compose",
        "--env-file",
        os.devnull,
        "-f",
        str(root / "compose.production.yaml"),
    ]
    missing = subprocess.run(
        [*command, "config", "--quiet"],
        env={key: value for key, value in env.items() if key != "URLSHORT_ROOT_HOST"},
        capture_output=True,
        text=True,
    )
    assert missing.returncode != 0 and "URLSHORT_ROOT_HOST" in missing.stderr

    def model(*files):
        return json.loads(
            subprocess.run(
                [*command, *files, "config", "--format", "json"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        )

    base = model()
    merged = model("-f", str(root / "compose.maintenance.yaml"))
    for name, service in base["services"].items():
        if name != "caddy":
            assert merged["services"][name] == service
    caddy = merged["services"]["caddy"]
    assert caddy["environment"]["URLSHORT_ROOT_HOST"] == "url-ly.in"
    mounts = {item["target"]: item for item in caddy["volumes"]}
    assert len(mounts) == len(caddy["volumes"]) == 3
    assert mounts["/etc/caddy/Caddyfile"]["source"] == str(
        root / "infra/caddy/Caddyfile.maintenance"
    )
    assert mounts["/etc/caddy/Caddyfile"]["read_only"] is True
    original_mounts = {item["target"]: item for item in base["services"]["caddy"]["volumes"]}
    for target in ("/data", "/config"):
        assert mounts[target] == original_mounts[target]
    assert {(item["target"], item["published"], item["protocol"]) for item in caddy["ports"]} == {
        (80, "80", "tcp"),
        (443, "443", "tcp"),
    }
    assert caddy["networks"] == {"edge": {"ipv4_address": "10.89.1.2"}}
