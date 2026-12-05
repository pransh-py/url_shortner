"""Render scoped ACLs from private files; never put passwords in arguments or output."""

import argparse
import hashlib
import os
from pathlib import Path


def render_acl(kind: str, passwords: dict[str, str]) -> str:
    if kind not in {"cache", "limits"} or passwords.keys() != {"management", "redirect"}:
        raise ValueError("Expected cache/limits and both service accounts")
    lines = ["user default off resetpass -@all resetchannels"]
    for service in ("management", "redirect"):
        password = passwords[service]
        if len(password) < 32 or not password.strip():
            raise ValueError("Redis passwords need at least32characters")
        digest = hashlib.sha256(password.encode()).hexdigest()
        if kind == "limits":
            permissions = "~rl:v1:* -@all +eval +incr +pexpire +ping"
        elif service == "management":
            permissions = "~link:v1:* -@all +del +ping"
        else:
            permissions = "~link:v1:* -@all +get +set +ping"
        lines.append(f"user {service} on #{digest} resetchannels {permissions}")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("cache", "limits"))
    parser.add_argument("--management-password-file", required=True, type=Path)
    parser.add_argument("--redirect-password-file", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        passwords = {
            service: getattr(args, f"{service}_password_file").read_text().strip()
            for service in ("management", "redirect")
        }
        rendered = render_acl(args.kind, passwords)
        # Refuse overwriting live rules or following a symlink; file begins private.
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
        with os.fdopen(fd, "w") as stream:
            stream.write(rendered)
        print("OK Redis ACL created; password values withheld")
        return 0
    except Exception as error:
        print(f"FAIL Redis ACL: {type(error).__name__}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
