"""Read-only local alarms. Real CloudWatch alarms and message-age metrics are Stage8."""

import argparse
import ipaddress
import json
import os
import re
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx
import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from url_shortener.contracts.queue import sqs_client
from url_shortener.worker.settings import WorkerSettings


def local_url(value):
    parsed = urlsplit(value)
    if (
        parsed.scheme != "http"
        or not ipaddress.ip_address(parsed.hostname).is_loopback
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Alarm probes require plain HTTP loopback URLs")
    return value


def metric_values(text):
    values = {}
    for line in text.splitlines():
        match = re.fullmatch(r"([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{[^\n]*\})? ([0-9.eE+\-]+)", line)
        if match:
            # Alarm rules consume unlabelled gauges or sum bounded label sets.
            values[match[1]] = values.get(match[1], 0) + float(match[2])
    return values


def inspect(arguments, settings):
    alarms, current = [], {"apis": {}}
    try:
        previous = json.loads(arguments.state_file.read_text())
    except OSError, ValueError:
        previous = {}
    endpoints = [("management", arguments.management_url, arguments.app_host)] + [
        (f"redirect-{index + 1}", url, arguments.short_host)
        for index, url in enumerate(
            arguments.redirect_url
            or ["http://127.0.0.1:8201/metrics", "http://127.0.0.1:8202/metrics"]
        )
    ]
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=2) as client:
        for name, url, host in endpoints:
            try:
                local_url(url)
                headers = {"Host": host}
                response = client.get(url, headers=headers)
                response.raise_for_status()
                values = metric_values(response.text)
                if "urlshort_admission" not in values:
                    raise ValueError("Not an application metrics response")
                current["apis"][name] = values
                parsed = urlsplit(url)
                readiness = urlunsplit((parsed.scheme, parsed.netloc, "/readyz", "", ""))
                if client.get(readiness, headers=headers).status_code != 200:
                    alarms.append(name + ":readiness")
                if values.get("urlshort_pool_requests_waiting", 0) > 0:
                    alarms.append(name + ":pool_waiting")
                if values.get("urlshort_breaker_open", 0) > 0:
                    alarms.append(name + ":dependency_breaker")
                if (
                    name.startswith("redirect")
                    and values.get("urlshort_publisher_publisher_alive", 0) != 1
                ):
                    alarms.append(name + ":publisher_not_running")
                old = previous.get("apis", {}).get(name, {})
                same_process = old.get("urlshort_process_start_seconds") == values.get(
                    "urlshort_process_start_seconds"
                )
                for metric, value in values.items():
                    if any(
                        part in metric
                        for part in (
                            "dropped_",
                            "unknown_at_shutdown",
                            "limiter_unavailable",
                            "cache_errors",
                            "limits_errors",
                            "thread_errors",
                        )
                    ):
                        if value > (old.get(metric, 0) if same_process else 0):
                            alarms.append(name + ":" + metric)
            except ValueError, httpx.HTTPError:
                alarms.append(name + ":unavailable")
    now = time.time()
    for name, port in (
        ("cache", arguments.redis_cache_port),
        ("limits", arguments.redis_limits_port),
    ):
        try:
            with redis.Redis(
                host="127.0.0.1",
                port=port,
                socket_connect_timeout=0.1,
                socket_timeout=0.1,
                retry=Retry(NoBackoff(), 0),
                protocol=2,
            ) as store:
                if not store.ping():
                    raise ValueError("Redis ping failed")
                memory = store.info("memory")
            current["redis_" + name] = {key: memory[key] for key in ("used_memory", "maxmemory")}
            if memory["maxmemory"] and memory["used_memory"] > memory["maxmemory"] * 0.85:
                alarms.append("redis-" + name + ":memory_pressure")
        except OSError, ValueError, redis.RedisError:
            alarms.append("redis-" + name + ":unavailable")
    try:
        snapshot = json.loads(arguments.worker_snapshot.read_text())
        current["worker"] = snapshot
        if not 0 <= now - snapshot["snapshot_at"] <= arguments.worker_stale_seconds:
            alarms.append("worker:stale_snapshot")
        if (
            snapshot.get("stopping")
            or not snapshot.get("database_ready")
            or not snapshot.get("queue_ready")
        ):
            alarms.append("worker:not_ready")
        if snapshot.get("snapshot_errors", 0) > previous.get("worker", {}).get(
            "snapshot_errors", 0
        ):
            alarms.append("worker:snapshot_errors")
    except OSError, ValueError, KeyError, TypeError:
        snapshot = {}
        alarms.append("worker:missing_snapshot")
    try:
        with closing(sqs_client(settings)) as client:
            dlq_url = arguments.dlq_url
            if not dlq_url:
                raise ValueError("Configure the DLQ URL")
            local_url(dlq_url)

            def depth(url):
                attributes = client.get_queue_attributes(
                    QueueUrl=url,
                    AttributeNames=[
                        "ApproximateNumberOfMessages",
                        "ApproximateNumberOfMessagesNotVisible",
                        "ApproximateNumberOfMessagesDelayed",
                    ],
                )["Attributes"]
                return sum(int(value) for value in attributes.values())

            current["queue_depth"] = depth(settings.queue_url)
            current["dlq_depth"] = depth(dlq_url)
        if current["dlq_depth"]:
            alarms.append("queue:dead_letters")
        if current["queue_depth"] > arguments.queue_depth:
            alarms.append("queue:depth")
        progress = (snapshot.get("pid"), snapshot.get("recorded", 0), snapshot.get("duplicates", 0))
        old_progress = previous.get("progress")
        stalled = previous.get("no_progress_since", now) if list(progress) == old_progress else now
        current["progress"] = progress
        current["no_progress_since"] = stalled if current["queue_depth"] else now
        # GetQueueAttributes has no oldest-message age. Never receive messages
        # just to monitor them: that would spend delivery attempts. This measures
        # observed backlog without consumer progress; real age is a CloudWatch metric.
        current["backlog_without_progress_seconds"] = max(0, now - current["no_progress_since"])
        if (
            current["queue_depth"]
            and current["backlog_without_progress_seconds"] > arguments.lag_seconds
        ):
            alarms.append("worker:backlog_without_progress")
    except Exception:
        alarms.append("queue:unavailable")
    arguments.state_file.parent.mkdir(parents=True, exist_ok=True)
    temporary = arguments.state_file.with_name(f".{arguments.state_file.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(current, separators=(",", ":")))
    temporary.chmod(0o600)
    temporary.replace(arguments.state_file)
    return sorted(set(alarms)), current


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", required=True)
    parser.add_argument("--management-url", default="http://127.0.0.1:8101/metrics")
    parser.add_argument("--redirect-url", action="append")
    parser.add_argument("--app-host", default="app.localhost:8000")
    parser.add_argument("--short-host", default="s.localhost:8000")
    parser.add_argument(
        "--worker-snapshot", type=Path, default=Path(".local/run/worker-metrics.json")
    )
    parser.add_argument("--state-file", type=Path, default=Path(".local/run/alarms.json"))
    parser.add_argument("--dlq-url")
    parser.add_argument("--queue-depth", type=int, default=1000)
    parser.add_argument("--worker-stale-seconds", type=float, default=60)
    parser.add_argument("--lag-seconds", type=float, default=60)
    parser.add_argument("--redis-cache-port", type=int, default=16379)
    parser.add_argument("--redis-limits-port", type=int, default=16380)
    args = parser.parse_args()
    try:
        if not 1 <= args.queue_depth <= 1000000 or not all(
            1 <= value <= 3600 for value in (args.worker_stale_seconds, args.lag_seconds)
        ):
            raise ValueError("Invalid alarm thresholds")
        if not all(
            1 <= value <= 65535 for value in (args.redis_cache_port, args.redis_limits_port)
        ):
            raise ValueError("Invalid Redis probe ports")
        alarms, _ = inspect(args, WorkerSettings())
        print(json.dumps({"status": "ALARM" if alarms else "OK", "alarms": alarms}))
        return 1 if alarms else 0
    except Exception as error:
        print(f"FAIL alarms: {type(error).__name__}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
