#!/usr/bin/env python3
"""One-time operator setup. Run from a reviewed checkout, never in GitHub Actions.

python3 infra/ssm/setup.py          # check the existing AWS and GitHub prerequisites
python3 infra/ssm/setup.py --apply  # install the helper and grant the restricted role
"""

import argparse
import base64
import gzip
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ACCOUNT = "550869127678"
REGION = "ap-south-1"
INSTANCE = "i-0d4b3fe07812d8d39"
DOCUMENT = "url-shortener-deploy"
ROLE = "url-shortener-github-production"
POLICY = "url-shortener-deploy"
ENV = "repos/pransh-py/url_shortner/environments/production"


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def aws(service, operation, *args, missing=None):
    result = subprocess.run(
        [
            "aws",
            service,
            operation,
            *args,
            "--region",
            REGION,
            "--output",
            "json",
            "--no-cli-pager",
        ],
        text=True,
        capture_output=True,
        env={**os.environ, "AWS_MAX_ATTEMPTS": "1" if operation == "send-command" else "3"},
    )
    if result.returncode:
        if missing and f"({missing})" in result.stderr:
            return None
        raise SystemExit(f"AWS {service} {operation} failed. Check login, access and region.")
    return json.loads(result.stdout or "{}")


def check_prerequisites():
    require(aws("sts", "get-caller-identity")["Account"] == ACCOUNT, "Unexpected AWS account")
    environment, branches = [
        json.loads(subprocess.check_output(["gh", "api", path]))
        for path in (ENV, ENV + "/deployment-branch-policies")
    ]
    require(
        environment["deployment_branch_policy"]["custom_branch_policies"]
        and branches["total_count"] == 1
        and [(p["type"], p["name"]) for p in branches["branch_policies"]] == [("branch", "main")],
        "GitHub production must be restricted to main",
    )
    print("Account and GitHub production branch restriction verified.")
    desc = aws("ssm", "describe-document", "--name", DOCUMENT, "--document-version", "1")[
        "Document"
    ]
    digest = hashlib.sha256((HERE / (DOCUMENT + ".json")).read_bytes().rstrip(b"\n")).hexdigest()
    require(
        desc["Owner"] == ACCOUNT
        and desc["Status"] == "Active"
        and desc["DocumentType"] == "Command"
        and desc["HashType"] == "Sha256"
        and desc["Hash"] == digest
        and desc["DefaultVersion"] == desc["LatestVersion"] == "1",
        "Unexpected SSM document, owner or version",
    )
    nodes = aws(
        "ssm", "describe-instance-information", "--filters", f"Key=InstanceIds,Values={INSTANCE}"
    )["InstanceInformationList"]
    require(
        len(nodes) == 1
        and nodes[0]["InstanceId"] == INSTANCE
        and nodes[0]["PlatformType"] == "Linux"
        and nodes[0]["PingStatus"] == "Online"
        and tuple(map(int, nodes[0]["AgentVersion"].split("."))) >= (3, 3, 2746, 0),
        "Expected one online Linux instance with ENV_VAR interpolation support",
    )
    print("SSM document v1, hash, instance and agent verified.")


def install_command():
    # Transfer only the reviewed source, with no S3 bucket or long-lived download URL.
    source = (HERE / "deploy.py").read_bytes()
    digest = hashlib.sha256(source).hexdigest()
    compressed = base64.b64encode(gzip.compress(source, mtime=0)).decode("ascii")
    return f"""set -eu
umask 077
cd /usr/local/sbin
target=url-shortener-deploy
tmp=$(mktemp .url-shortener-deploy.XXXXXXXX)
trap 'rm -f "$tmp"' EXIT
printf '%s' '{compressed}' | base64 -d | gzip -d > "$tmp"
printf '%s  %s\\n' '{digest}' "$tmp" | sha256sum -c - >/dev/null
test ! -L "$target"
if test -e "$target"; then
  test -f "$target" && cmp -s "$tmp" "$target" || exit 78
  test "$(stat -c '%u:%g:%a' "$target")" = '0:0:700'
fi
# Check the current release without requesting a different image or recovery.
python3 -I - "$tmp" <<'PYTHON'
import runpy,sys
deploy = runpy.run_path(sys.argv[1])
host = deploy['Host'](deploy['ROOT'])
if host.pending.exists():
    raise SystemExit('Pending recovery requires inspection')
values = [s.split('=', 1)[1].strip().strip(chr(34)+chr(39))
          for s in host.env.read_text().splitlines() if s.startswith('URLSHORT_IMAGE=')]
if len(values) != 1:
    raise SystemExit('Expected one configured image')
try:
    deploy['main'](values[0])
except Exception as error:
    raise SystemExit('Baseline check failed: ' + type(error).__name__)
PYTHON
if ! test -e "$target"; then
  chmod 700 "$tmp"
  ln "$tmp" "$target"
fi
printf '%s  %s\\n' '{digest}' "$target" | sha256sum -c - >/dev/null
echo 'INSTALLED {digest}'"""


def install():
    command = aws(
        "ssm",
        "send-command",
        "--document-name",
        "AWS-RunShellScript",
        "--instance-ids",
        INSTANCE,
        "--timeout-seconds",
        "60",
        "--parameters",
        json.dumps({"commands": [install_command()], "executionTimeout": ["180"]}),
    )["Command"]["CommandId"]
    print(f"One-time installation command {command}", flush=True)
    for _ in range(65):
        result = aws(
            "ssm",
            "get-command-invocation",
            "--command-id",
            command,
            "--instance-id",
            INSTANCE,
            missing="InvocationDoesNotExist",
        )
        if not result or result["Status"] in {"Pending", "InProgress", "Delayed"}:
            time.sleep(4)
            continue
        digest = hashlib.sha256((HERE / "deploy.py").read_bytes()).hexdigest()
        require(
            result["Status"] == "Success"
            and result["ResponseCode"] == 0
            and "INSTALLED " + digest in result["StandardOutputContent"].splitlines(),
            "Installation not confirmed. Inspect the SSM command before proceeding.",
        )
        print("Current release healthy. Installed and verified helper SHA-256", digest)
        return
    raise SystemExit("Installation still unconfirmed. Inspect the existing command.")


def read_role(trust, permissions):
    args = ("--role-name", ROLE)
    role = aws("iam", "get-role", *args, missing="NoSuchEntity")
    if role is None:
        return False, False
    require(
        role["Role"]["AssumeRolePolicyDocument"] == trust and role["Role"]["Path"] == "/",
        "Existing role differs from the expected trust policy or path",
    )
    require(
        not aws("iam", "list-attached-role-policies", *args)["AttachedPolicies"],
        "Unexpected managed permissions",
    )
    names = aws("iam", "list-role-policies", *args)["PolicyNames"]
    if not names:
        return True, False
    require(
        names == [POLICY]
        and aws("iam", "get-role-policy", *args, "--policy-name", POLICY)["PolicyDocument"]
        == permissions,
        "Existing inline permissions differ",
    )
    return True, True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    require(not os.environ.get("GITHUB_ACTIONS"), "Operator credentials only")
    check_prerequisites()
    trust = json.loads((HERE / "github-trust.json").read_text())
    permissions = json.loads((HERE / "github-permissions.json").read_text())
    exists, granted = read_role(trust, permissions)
    if not args.apply:
        print("Read-only checks passed. Deployment role configured:", granted)
        return
    install()
    if not exists:
        aws(
            "iam",
            "create-role",
            "--role-name",
            ROLE,
            "--assume-role-policy-document",
            json.dumps(trust),
        )
        aws("iam", "wait", "role-exists", "--role-name", ROLE)
    if not granted:
        aws(
            "iam",
            "put-role-policy",
            "--role-name",
            ROLE,
            "--policy-name",
            POLICY,
            "--policy-document",
            json.dumps(permissions),
        )
    for _ in range(12):
        if read_role(trust, permissions) == (True, True):
            print("Verified production role, trust and inline permissions.")
            return
        time.sleep(3)
    sys.exit("Role policy not confirmed. Inspect IAM before proceeding.")


if __name__ == "__main__":
    main()
