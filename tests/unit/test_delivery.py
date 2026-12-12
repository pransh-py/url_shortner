"""Release transitions use fake host operations and an isolated filesystem."""

import json
import subprocess
from pathlib import Path

import pytest

from infra.ssm import deploy

HERE = Path(__file__).resolve().parents[2] / "infra/ssm"
OLD = deploy.REPO + "@sha256:" + "a" * 64
NEW = deploy.REPO + "@sha256:" + "b" * 64


def test_ssm_input_is_one_pinned_reference(tmp_path):
    doc = json.loads((HERE / "url-shortener-deploy.json").read_text())
    assert list(doc["parameters"]) == ["ImageDigest"]
    helper = tmp_path / "helper"
    script = "\n".join(doc["mainSteps"][0]["inputs"]["runCommand"]).replace(
        "/usr/local/sbin/url-shortener-deploy", str(helper)
    )

    def submit(value):
        return subprocess.run(
            ["/bin/sh", "-c", script],
            env={"SSM_ImageDigest": value},
            capture_output=True,
            text=True,
        )

    digest = NEW.split("@")[1]
    assert submit(digest).returncode == 78
    helper.write_text('#!/bin/sh\n[ "$#" = 1 ] && printf %s "$1"\n')
    helper.chmod(0o700)
    assert submit(digest).stdout == NEW
    for invalid in ("", "latest", NEW, digest + "\n", digest[:-1], digest + "0"):
        assert submit(invalid).returncode == 64


@pytest.fixture
def host(tmp_path, monkeypatch):
    instance = deploy.Host(tmp_path)
    instance.env.write_text(f"URLSHORT_IMAGE={OLD}\nKEEP=unchanged\n")
    instance.env.chmod(0o600)
    instance.compose.write_text("test configuration")
    instance.changes = []
    monkeypatch.setattr(instance, "prepare", lambda image: None)
    monkeypatch.setattr(instance, "switch", instance.changes.append)
    monkeypatch.setattr(instance, "verify", lambda image: None)
    monkeypatch.setattr(instance, "protected", lambda: {})
    monkeypatch.setattr(instance, "wait_healthy", lambda image: instance.verify(image))
    return instance


def test_only_promote_after_checks_and_keep_previous(host):
    host.release(NEW)
    host.release(NEW)
    assert host.changes == [NEW]
    assert host.env.read_text() == f"URLSHORT_IMAGE={NEW}\nKEEP=unchanged\n"
    record = json.loads(host.manifest.read_text())
    assert record["current"]["services"]["worker"] == NEW
    assert record["previous"]["services"]["redirect-a"] == OLD
    assert host.env.stat().st_mode & 0o777 == 0o600


def test_partial_update_fails_and_restores_all_three_services(host, monkeypatch):
    def partial(image):
        host.changes.append(image)
        if image == NEW:
            raise TimeoutError

    monkeypatch.setattr(host, "switch", partial)
    with pytest.raises(deploy.DeployError, match="rolled back"):
        host.release(NEW)
    assert host.changes == [NEW, OLD]
    assert NEW not in host.env.read_text()
    assert not host.pending.exists()


def test_failed_readiness_and_failed_recovery_stay_visible(host, monkeypatch):
    def fail_after_update(image):
        if host.changes:
            raise deploy.DeployError("unhealthy")

    monkeypatch.setattr(host, "verify", fail_after_update)
    with pytest.raises(deploy.DeployError, match="rollback failed"):
        host.release(NEW)
    assert host.pending.exists()
    assert host.changes == [NEW, OLD]
    monkeypatch.setattr(host, "verify", lambda image: None)
    host.release(OLD)
    assert host.changes == [NEW, OLD, OLD]
    assert not host.pending.exists()


def test_invalid_or_unprepared_image_cannot_replace_a_service(host, monkeypatch):
    def rejected(image):
        raise deploy.DeployError("preparation failed")

    monkeypatch.setattr(host, "prepare", rejected)
    for image in (NEW + "\n", NEW.replace("url-shortener", "other"), NEW):
        with pytest.raises(deploy.DeployError):
            host.release(image)
    assert not host.changes
    assert OLD in host.env.read_text()


def test_failed_canary_restores_without_losing_prior_manifest(host, monkeypatch):
    host.release(NEW)
    baseline = host.manifest.read_bytes()
    candidate = deploy.REPO + "@sha256:" + "c" * 64

    def check(image):
        if image == candidate:
            raise deploy.DeployError("redirect check failed")

    monkeypatch.setattr(host, "verify", check)
    with pytest.raises(deploy.DeployError, match="rolled back"):
        host.release(candidate)
    assert host.manifest.read_bytes() == baseline
    assert host.changes == [NEW, candidate, NEW]
    assert NEW in host.env.read_text()


def test_interrupted_release_reconciles_before_new_promotion(host):
    host.release(NEW)
    record = json.loads(host.manifest.read_bytes())
    # Process died after writing the new manifest but before committing the env.
    host.pending.write_text(
        json.dumps(
            {"baseline": {"current": record["previous"], "previous": None}, "candidate": NEW}
        )
    )
    host.env.write_text(f"URLSHORT_IMAGE={OLD}\n")
    host.release(OLD)
    assert host.changes == [NEW, OLD]
    assert not host.pending.exists()
    assert json.loads(host.manifest.read_bytes())["current"] == record["previous"]


def test_duplicate_settings_and_commented_out_image(host):
    host.env.write_text(f"URLSHORT_IMAGE={OLD}\nURLSHORT_IMAGE={NEW}\n")
    with pytest.raises(deploy.DeployError, match="one image"):
        host.release(NEW)
    assert not host.changes
    host.env.write_text(f"# URLSHORT_IMAGE={OLD}\nURLSHORT_IMAGE={OLD}\n")
    host.release(NEW)
    assert host.env.read_text() == f"# URLSHORT_IMAGE={OLD}\nURLSHORT_IMAGE={NEW}\n"


def test_deployment_files_match_pins_and_schema():
    import hashlib
    import sys

    root = HERE.parents[1]
    workflow = (root / ".github/workflows/ci.yml").read_text()
    doc = (HERE / "url-shortener-deploy.json").read_bytes().rstrip(b"\n")
    assert "--document-hash " + hashlib.sha256(doc).hexdigest() in workflow
    assert (
        hashlib.sha256((root / "compose.production.yaml").read_bytes()).hexdigest()
        == deploy.COMPOSE
    )
    schema = subprocess.check_output([sys.executable, "-c", deploy.SCHEMA_CHECK], text=True)
    assert schema.strip() == deploy.SCHEMA


def test_setup_refuses_to_grant_permissions_if_ec2_install_fails(monkeypatch):
    import sys

    from infra.ssm import setup

    monkeypatch.setattr(sys, "argv", ["setup.py", "--apply"])
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(setup, "check_prerequisites", lambda: None)
    monkeypatch.setattr(setup, "read_role", lambda *_: (False, False))

    def refuse():
        raise SystemExit("baseline failed")

    monkeypatch.setattr(setup, "install", refuse)
    monkeypatch.setattr(setup, "aws", lambda *_: pytest.fail("unexpected AWS write"))
    with pytest.raises(SystemExit, match="baseline failed"):
        setup.main()
