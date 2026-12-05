"""Allowlisted logs and bounded-label metrics; no per-request cloud API calls."""

import asyncio
import json
import logging
import re
import time
from datetime import UTC, datetime

FIELDS = frozenset(
    {
        "event",
        "method",
        "route",
        "status",
        "ms",
        "request_id",
        "error_class",
        "actor_id",
        "action",
        "code",
        "user_id",
        "version",
        "metrics",
    }
)


class SafeFormatter(logging.Formatter):
    def format(self, record):
        data = {
            "time": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name
            if record.name.startswith(
                ("url_shortener", "uvicorn", "psycopg", "httpx", "httpcore", "botocore", "boto3")
            )
            else "dependency",
        }
        data.update({key: record.__dict__[key] for key in FIELDS if key in record.__dict__})
        data.setdefault("event", "dependency_log")
        # Deliberately omit msg/args/exception text: library errors may contain
        # a request URL, a cookie or SQL parameters even when ordinary logs do not.
        try:
            return json.dumps(data, separators=(",", ":"))
        except TypeError, ValueError:
            # logging.handleError would otherwise print the original msg/args.
            return '{"event":"logging_value_redacted"}'


def configure_logging():
    formatter = SafeFormatter()
    root = logging.getLogger()
    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    for handler in root.handlers:
        handler.setFormatter(formatter)
    for name in ("uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            handler.setFormatter(formatter)
    for name in ("url_shortener.requests", "url_shortener.audit", "url_shortener.metrics"):
        logging.getLogger(name).setLevel(logging.INFO)


def audit(actor, action, *, code=None, user_id=None, version=None):
    if action not in {"create", "patch", "delete", "block", "unblock", "suspend", "reinstate"}:
        raise ValueError("Unknown audit action")
    values = {"event": "audit", "actor_id": str(actor.id), "action": action}
    if code is not None:
        values["code"] = code
    if user_id is not None:
        values["user_id"] = str(user_id)
    if version is not None:
        values["version"] = version
    logging.getLogger("url_shortener.audit").info("audit", extra=values)


def samples(state):
    """Metric names and route templates come from code, never submitted identities."""
    values = []
    values.append(("urlshort_process_start_seconds", {}, getattr(state, "started_at", 0)))
    for key, value in (*state.metrics.items(), *getattr(state, "request_metrics", {}).items()):
        if isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", key):
            values.append(("urlshort_" + key.replace("-", "_") + "_total", {}, value))
        elif isinstance(key, tuple) and len(key) == 4:
            kind, method, route, status = key
            values.append(
                (
                    f"urlshort_request_{kind}",
                    {"method": method, "route": route, "status_class": status},
                    value,
                )
            )
    values.append(("urlshort_admission", {}, sum(getattr(state, "admission", {}).values())))
    pool = getattr(state, "pool", None) or getattr(state, "redirect_pool", None)
    if pool is not None:
        for key, value in pool.get_stats().items():
            values.append(("urlshort_pool_" + key, {}, value))
    resolver = getattr(state, "resolver", None)
    values.append(("urlshort_flights", {}, len(resolver.flights) if resolver else 0))
    for kind in ("cache", "limits"):
        guard = getattr(state, kind + "_guard", None)
        opened = guard is not None and (guard.probing or guard.open_until > time.monotonic())
        values.append(("urlshort_breaker_open", {"kind": kind}, int(opened)))
    publisher = getattr(state, "publisher", None)
    if publisher is not None:
        for key, value in publisher.snapshot().items():
            values.append(("urlshort_publisher_" + key, {}, value))
    return values


def render_metrics(state):
    lines = []
    for name, labels, value in samples(state):
        label = (
            "{" + ",".join(f"{key}={json.dumps(value)}" for key, value in labels.items()) + "}"
            if labels
            else ""
        )
        lines.append(f"{name}{label} {float(value):g}")
    return "\n".join(lines) + "\n"


class MetricsReporter:
    def __init__(self, state):
        self.state = state
        self.stop = asyncio.Event()
        self.task = asyncio.create_task(self.run())

    def emit(self):
        # One compact aggregate per interval, including bounded route labels.
        data = [
            {"name": name, "labels": labels, "value": value}
            for name, labels, value in samples(self.state)
        ]
        logging.getLogger("url_shortener.metrics").info(
            "metrics_snapshot", extra={"event": "metrics_snapshot", "metrics": data}
        )

    async def run(self):
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.stop.wait(), self.state.settings.metrics_interval)
            except TimeoutError:
                self.emit()
        self.emit()

    async def aclose(self):
        self.stop.set()
        await self.task
