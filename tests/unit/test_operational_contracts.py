"""Configuration bounds, privacy-safe logs and publisher accounting are contracts."""

import asyncio
import json
import logging
import time
from uuid import uuid7

import pytest
from pydantic import ValidationError

from url_shortener.config import ManagementSettings
from url_shortener.observability import SafeFormatter
from url_shortener.redirector.publisher import EventPublisher
from url_shortener.redirector.settings import RedirectSettings

KEY = "synthetic-private-test-ip-key-000000000000"


def settings(kind, **values):
    return kind(
        _env_file=None,
        _secrets_dir=(),
        pg_password="synthetic-test-only",
        ip_hash_key=KEY,
        **values,
    )


def test_operational_defaults_preserve_the_documented_budgets():
    management, redirect = settings(ManagementSettings), settings(RedirectSettings)
    assert (
        management.admission_limit,
        management.request_deadline,
        management.uvicorn_concurrency,
    ) == (50, 3, 64)
    assert (redirect.admission_limit, redirect.request_deadline, redirect.uvicorn_concurrency) == (
        200,
        1,
        256,
    )
    assert (
        redirect.pool_acquire_timeout,
        redirect.redis_timeout,
        redirect.redis_failure_threshold,
        redirect.redis_open_seconds,
        redirect.publisher_capacity,
        redirect.max_flights,
    ) == (0.1, 0.05, 5, 15, 10000, 200)
    assert KEY not in repr(management) and KEY not in repr(redirect)


@pytest.mark.parametrize(
    "values",
    [
        {"redis_timeout": 0},
        {"request_deadline": float("nan")},
        {"admission_limit": 256},
        {"max_flights": 201},
        {"trusted_proxy_cidrs": ["0.0.0.0/0"]},
    ],
)
def test_invalid_runtime_bounds_are_rejected(values):
    with pytest.raises(ValidationError):
        settings(RedirectSettings, **values)


def test_formatter_never_formats_the_original_message_or_exception():
    canary = "fake-credential-canary-67"
    record = logging.LogRecord(
        "httpx", logging.ERROR, "", 0, "https://example.com/?secret=%s", (canary,), None
    )
    record.exc_text = canary
    rendered = SafeFormatter().format(record)
    assert canary not in rendered and "example.com" not in rendered
    assert json.loads(rendered)["event"] == "dependency_log"
    record.metrics = object()
    assert canary not in SafeFormatter().format(record)


def test_mid_flush_snapshot_accounts_for_the_event_being_assembled():
    class Client:
        def send_message_batch(self, **kwargs):
            return {"Successful": [{"Id": entry["Id"]} for entry in kwargs["Entries"]]}

        def close(self):
            pass

    publisher = EventPublisher(Client(), "local-test", flush_seconds=1)
    try:
        publisher.offer(uuid7())
        deadline = time.monotonic() + 0.5
        while publisher.buffer.qsize() and time.monotonic() < deadline:
            time.sleep(0.001)
        values = publisher.snapshot()
        assert values["offered"] == values["buffer_depth"] + values["inflight"]
        assert values["publisher_alive"] == 1
    finally:
        asyncio.run(publisher.aclose())


def test_runtime_settings_are_consumed_or_explicitly_validation_only():
    """A configurable knob must affect runtime work, not just parse successfully."""
    import ast
    from pathlib import Path

    from url_shortener.runtime import RuntimeSettings
    from url_shortener.worker.settings import WorkerSettings

    root = Path(__file__).resolve().parents[2] / "src/url_shortener"
    declarations = {"runtime.py", "config.py", "redirector/settings.py", "worker/settings.py"}
    reads = set()
    for path in root.rglob("*.py"):
        if path.relative_to(root).as_posix() in declarations:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                reads.add(node.attr)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "getattr"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
            ):
                reads.add(node.args[1].value)
    # This is a consistency constraint on the sum of separately enforced drains.
    validation_only = {"api_shutdown_seconds"}
    fields = set().union(
        *(kind.model_fields for kind in (RuntimeSettings, RedirectSettings, WorkerSettings))
    )
    assert fields - reads - validation_only == set()


def test_callback_budget_requires_room_for_safe_response():
    with pytest.raises(ValidationError):
        settings(ManagementSettings, callback_deadline=0.5)
