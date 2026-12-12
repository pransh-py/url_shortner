#!/usr/bin/python3 -I
"""Host-side release command for the single EC2 production stack. Python 3.9+."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path("/opt/url-shortener")
REGION = "ap-south-1"
REGISTRY = f"550869127678.dkr.ecr.{REGION}.amazonaws.com"
REPO = REGISTRY + "/url-shortener"
APPS = ("management", "redirect-a", "worker")
PROTECTED = ("postgres", "redis-cache", "redis-limits", "caddy")
COMPOSE = "098ede24627b8e910c285e168b70cab3e20da71fa45f2299618d35df9fc078f1"
# The existing smoke link has a controlled destination. Never log its Location header.
CANARY = "7a5e27b6bad1a259aa0047e8d11e09d5e9696705ffbbd437611a540e40407bdb"
# Changes to the approved migration set require an explicit compatibility review.
SCHEMA = "394b9ed8ac18996a52d3dc2e74f825974fde3d254ea1fd475c78a7ac23d1a879"
SCHEMA_CHECK = r"""
import hashlib
from importlib.resources import files
h = hashlib.sha256()
for p in sorted((files('url_shortener')/'migrations').iterdir(), key=lambda p:p.name):
    if p.name.endswith('.sql'):
        h.update(p.name.encode()+b'\0'+p.read_bytes()+b'\0')
print(h.hexdigest())
"""
WORKER_CHECK = """
import json,time
from pathlib import Path
s=json.loads(Path('.local/run/worker-metrics.json').read_text())
if not (0 <= time.time()-s['snapshot_at'] <= 60 and not s['stopping']
        and s['queue_ready'] == s['database_ready'] == 1 and s['receive_calls'] > 0):
    raise SystemExit(1)
"""
READY_CHECK = """
import sys,urllib.request
req=urllib.request.Request('http://127.0.0.1:'+sys.argv[1]+'/readyz',headers={'Host':sys.argv[2]})
with urllib.request.urlopen(req,timeout=3) as response:
    if response.status != 200: raise SystemExit(1)
"""


class DeployError(Exception):
    pass


# A deployment is single-threaded. Bound whole phases, including all subprocesses,
# so a hung Docker call cannot use up SSM's 900 seconds before rollback starts.
_deadline = None


@contextmanager
def budget(seconds):
    global _deadline
    previous = _deadline
    _deadline = time.monotonic() + seconds
    try:
        yield
    finally:
        _deadline = previous


def validate(image):
    if not re.fullmatch(re.escape(REPO) + r"@sha256:[a-f0-9]{64}", image):
        raise DeployError("invalid pinned image")


def run(*cmd, timeout=15, data=None, **env):
    if _deadline is not None:
        timeout = min(timeout, _deadline - time.monotonic())
        if timeout <= 0:
            raise DeployError("phase timed out")
    # A clean environment keeps caller-supplied Docker, AWS and Compose overrides out.
    result = subprocess.run(
        cmd,
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/root",
            "AWS_REGION": REGION,
            "AWS_PAGER": "",
            "AWS_MAX_ATTEMPTS": "2",
            **env,
        },
        input=data,
        text=True,
        capture_output=True,
        check=True,
        timeout=timeout,
    )
    return result.stdout.strip()


def write(path, text):
    """Replace a private file atomically, including after abrupt machine shutdown."""
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(tmp).unlink(missing_ok=True)


def check_public():
    def request(name, path, *extra):
        return run(
            "curl",
            "-fsS",
            "--noproxy",
            "*",
            "--max-time",
            "5",
            "--resolve",
            f"{name}:443:127.0.0.1",
            *extra,
            f"https://{name}{path}",
        )

    page = request("app.url-ly.in", "/", "--write-out", "%{response_code}")
    if "<title>URL Shortener</title>" not in page or not page.endswith("200"):
        raise DeployError("homepage check failed")
    # HEAD exercises the redirect without following it or creating a click event.
    headers = request("s.url-ly.in", "/d60vd4ir", "--head").splitlines()
    targets = [h[9:].strip() for h in headers if h.lower().startswith("location:")]
    if (
        not headers
        or headers[0].split()[1] != "302"
        or len(targets) != 1
        or hashlib.sha256(targets[0].encode()).hexdigest() != CANARY
    ):
        raise DeployError("redirect check failed")


class Host:
    def __init__(self, root):
        self.env = root / "production.env.pending"
        self.compose = root / "compose.production.yaml"
        self.pending = root / "release-pending.json"
        self.manifest = root / "release.json"
        self.base = (
            "docker",
            "compose",
            "--project-directory",
            str(root),
            "--env-file",
            str(self.env),
            "-f",
            str(self.compose),
            "--profile",
            "ops",
        )

    def dc(self, *args, image=None, timeout=15):
        env = {"URLSHORT_IMAGE": image} if image else {}
        return run(*self.base, *args, timeout=timeout, **env)

    def protected(self):
        ids = {}
        for service in PROTECTED:
            cid = self.dc("ps", "--status", "running", "-q", service)
            if not re.fullmatch(r"[0-9a-f]{12,64}", cid):
                raise DeployError("missing infrastructure container")
            ids[service] = cid
        if self.dc("ps", "--status", "running", "-q", "redirect-b"):
            raise DeployError("unexpected second redirector requires a rollout plan")
        return ids

    def prepare(self, image):
        print("Downloading the pinned ARM64 image", flush=True)
        if shutil.disk_usage("/var/lib/docker").free < 1024**3:
            raise DeployError("less than 1 GiB free on the Docker disk")
        with tempfile.TemporaryDirectory() as cfg:
            password = run("aws", "ecr", "get-login-password", "--region", REGION, timeout=30)
            run(
                "docker",
                "login",
                "--username",
                "AWS",
                "--password-stdin",
                REGISTRY,
                data=password + "\n",
                DOCKER_CONFIG=cfg,
                timeout=30,
            )
            run(
                "docker", "pull", "--platform", "linux/arm64", image, DOCKER_CONFIG=cfg, timeout=120
            )
        platform = run("docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image)
        if platform != "linux/arm64":
            raise DeployError("unexpected image platform")
        schema = run(
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--user",
            "10001:10001",
            "--memory",
            "128m",
            "--pids-limit",
            "64",
            "--entrypoint",
            "python",
            image,
            "-c",
            SCHEMA_CHECK,
        )
        if schema != SCHEMA:
            raise DeployError("migration bundle requires compatibility review")
        # Reuse the existing transaction, advisory lock and applied-checksum validation.
        self.dc(
            "run", "--rm", "--no-deps", "-T", "--pull", "never", "migrate", image=image, timeout=60
        )

    def switch(self, image):
        self.dc(
            "up",
            "-d",
            "--no-deps",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "75",
            *APPS,
            image=image,
            timeout=110,
        )

    def verify(self, image):
        # The previous image must still be runnable without ECR during rollback.
        run("docker", "image", "inspect", "--format", "{{.Id}}", image)
        for name in APPS:
            cid = self.dc("ps", "--status", "running", "-q", name)
            actual = run("docker", "inspect", "--format", "{{.Config.Image}}", cid)
            if actual != image:
                raise DeployError("unexpected service image")
        for service, port, domain in (
            ("management", "8101", "app.url-ly.in"),
            ("redirect-a", "8201", "s.url-ly.in"),
        ):
            self.dc("exec", "-T", service, "python", "-c", READY_CHECK, port, domain)
        self.dc("exec", "-T", "worker", "python", "-m", "url_shortener.worker.health", timeout=25)
        self.dc("exec", "-T", "worker", "python", "-c", WORKER_CHECK)
        check_public()

    def wait_healthy(self, image):
        until = time.monotonic() + 75
        while True:
            try:
                self.verify(image)
                return
            except (DeployError, subprocess.SubprocessError):
                if time.monotonic() >= min(until, _deadline or until):
                    raise
                time.sleep(4)

    def recover(self, previous, config):
        with budget(180):
            self.switch(previous)
            self.wait_healthy(previous)
        if self.env.read_text() != config:
            raise DeployError("configuration changed during recovery")
        record = json.loads(self.pending.read_text())
        write(self.manifest, json.dumps(record["baseline"]) + "\n")
        self.pending.unlink()
        print("Restored and verified the last accepted release", flush=True)

    def release(self, image):
        validate(image)
        config = self.env.read_text()
        lines = re.findall(r"^URLSHORT_IMAGE=(.*)$", config, re.MULTILINE)
        if len(lines) != 1:
            raise DeployError("expected one image setting")
        previous = lines[0].strip().strip("\"'")
        validate(previous)
        # The private env file is the commit point. A previous interrupted switch
        # must be reconciled before attempting another deployment.
        if self.pending.exists():
            pending = json.loads(self.pending.read_text())
            if previous == pending["candidate"]:
                with budget(50):
                    self.verify(previous)
                self.pending.unlink()
            elif previous == pending["baseline"]["current"]["services"]["management"]:
                self.recover(previous, config)
            else:
                raise DeployError("release journal does not match configuration")
        with budget(350):
            self.verify(previous)
            protected = self.protected()
            if previous == image:
                return
            self.prepare(image)
        if config != self.env.read_text():
            raise DeployError("configuration changed during preparation")
        revision = hashlib.sha256(self.compose.read_bytes()).hexdigest()

        def entry(ref):
            return {
                "services": dict.fromkeys(APPS, ref),
                "compose_sha256": revision,
                "schema_sha256": SCHEMA,
            }

        baseline = {"current": entry(previous), "previous": None}
        if self.manifest.exists():
            baseline = json.loads(self.manifest.read_text())
            if baseline["current"] != entry(previous):
                raise DeployError("release manifest drift")
        write(self.pending, json.dumps({"baseline": baseline, "candidate": image}) + "\n")
        try:
            print("Switching management, redirect-a and worker", flush=True)
            with budget(120):
                self.switch(image)
                self.wait_healthy(image)
                if self.protected() != protected:
                    raise DeployError("infrastructure containers changed")
            if config != self.env.read_text():
                raise DeployError("configuration changed during rollout")
            record = {"current": entry(image), "previous": baseline["current"]}
            write(self.manifest, json.dumps(record) + "\n")
            write(
                self.env,
                re.sub(
                    r"^URLSHORT_IMAGE=.*$", "URLSHORT_IMAGE=" + image, config, flags=re.MULTILINE
                ),
            )
        except BaseException as exc:
            try:
                self.recover(previous, config)
            except BaseException as recovery:
                raise DeployError("rollback failed, operator check required") from recovery
            raise DeployError(f"release failed ({type(exc).__name__}), rolled back") from exc
        self.pending.unlink()


def stop(*_):
    raise DeployError("interrupted")


def main(image):
    validate(image)
    if os.geteuid() != 0:
        raise DeployError("root required")
    os.umask(0o077)
    host = Host(ROOT)
    for path in (ROOT, host.env, host.compose):
        meta = path.lstat()
        expected = stat.S_ISDIR if path == ROOT else stat.S_ISREG
        if not expected(meta.st_mode) or meta.st_uid or meta.st_mode & 0o022:
            raise DeployError("unsafe production configuration")
    if host.env.stat().st_mode & 0o077:
        raise DeployError("environment file must be private")
    signal.signal(signal.SIGTERM, stop)
    if hashlib.sha256(host.compose.read_bytes()).hexdigest() != COMPOSE:
        raise DeployError("unreviewed production Compose file")
    with os.fdopen(
        os.open(ROOT / "release.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), "w"
    ) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        host.release(image)
    print("VERIFIED " + image.split("@")[1], flush=True)


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2:
            raise DeployError("expected one image")
        main(sys.argv[1])
    except Exception as error:
        # Do not forward commands, environment, response headers or raw stderr to SSM.
        print("FAILED", str(error) if isinstance(error, DeployError) else type(error).__name__)
        sys.exit(1)
