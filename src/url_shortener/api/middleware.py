"""Separate local host surfaces and bound work without a waiting admission queue."""

import asyncio
import logging
import re
import time
from collections import Counter
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from starlette.requests import Request

from url_shortener.api.problems import Problem, not_found, response, unavailable
from url_shortener.api.web import is_web_path
from url_shortener.storage.db import DB_DEADLINE

MANAGEMENT_DEADLINE = 3.0
CALLBACK_DEADLINE = 8.0
REDIRECT_DEADLINE = 1.0
MANAGEMENT_ADMISSION = 50
REDIRECT_ADMISSION = 200
logger = logging.getLogger("url_shortener.requests")

Surface = Literal["management", "redirect"]
SURFACES = ("management", "redirect")


class SurfaceMiddleware:
    def __init__(self, app, *, settings, state, surface: Surface | None = None):
        if surface is not None and surface not in SURFACES:
            raise ValueError(f"Unknown surface: {surface!r}")
        self.app = app
        self.settings = settings
        self.state = state
        self.surface = surface
        self.hosts = {}
        if surface in (None, "management"):
            self.hosts[urlsplit(settings.app_origin).netloc] = "management"
        if surface in (None, "redirect"):
            self.hosts[urlsplit(settings.short_origin).netloc] = "redirect"
        self.state.admission = {"management": 0, "redirect": 0}
        if not hasattr(self.state, "request_metrics"):
            self.state.request_metrics = Counter()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False
        status = 500
        begin = time.monotonic()
        request_id = uuid4().hex
        request = Request(scope, receive)

        async def safe_send(message):
            nonlocal started, status
            if message["type"] == "http.response.start":
                started, status = True, message["status"]
                headers = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() not in {b"cache-control", b"x-request-id"}
                ]
                if surface == "management" and scope["path"].startswith("/api/v1/"):
                    headers += [
                        (b"x-content-type-options", b"nosniff"),
                        (b"content-security-policy", b"frame-ancestors 'none'"),
                    ]
                message = {
                    **message,
                    "headers": headers
                    + [(b"cache-control", b"no-store"), (b"x-request-id", request_id.encode())],
                }
            if request.method == "HEAD" and message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        surface = None
        admitted = False
        deadline_token = None
        try:
            hosts = request.headers.getlist("host")
            surface = self.hosts.get(hosts[0]) if len(hosts) == 1 else None
            path = scope["path"]
            if surface is None:
                raise not_found()
            health = path in {"/livez", "/metrics"}
            if surface == "management":
                if not (
                    path.startswith("/api/v1/")
                    or path in {"/livez", "/readyz", "/metrics"}
                    or is_web_path(path)
                ):
                    raise not_found()
                cap, budget = (
                    getattr(self.settings, "admission_limit", MANAGEMENT_ADMISSION),
                    getattr(self.settings, "request_deadline", MANAGEMENT_DEADLINE),
                )
                if path == "/api/v1/auth/github/callback" and request.method == "GET":
                    budget = getattr(self.settings, "callback_deadline", CALLBACK_DEADLINE)
            else:
                # Readiness uses normal admission; only liveness bypasses it.
                readiness = self.surface == "redirect" and path == "/readyz"
                if not (health or readiness) and re.fullmatch(r"/[a-z0-9]{8}", path) is None:
                    raise not_found()
                cap, budget = (
                    getattr(self.settings, "admission_limit", REDIRECT_ADMISSION),
                    getattr(self.settings, "request_deadline", REDIRECT_DEADLINE),
                )
            if not health:
                if self.state.admission[surface] >= cap:
                    self.state.metrics["admission_rejects"] += 1
                    raise unavailable()
                self.state.admission[surface] += 1
                admitted = True
            scope.setdefault("state", {})["deadline"] = asyncio.get_running_loop().time() + budget
            deadline_token = DB_DEADLINE.set(scope["state"]["deadline"])
            async with asyncio.timeout(budget):
                await self.app(scope, receive, safe_send)
        except Problem as error:
            if not started:
                await response(error)(scope, receive, safe_send)
        except (psycopg.Error, TimeoutError) as error:
            self.state.metrics[f"unavailable_{type(error).__name__}"] += 1
            if not started:
                await response(unavailable())(scope, receive, safe_send)
        except Exception as error:
            self.state.metrics["internal_errors"] += 1
            # Only the exception class is safe; driver messages can contain submitted values.
            logger.error(
                "internal_error",
                extra={
                    "event": "internal_error",
                    "error_class": type(error).__name__,
                    "request_id": request_id,
                },
            )
            if not started:
                await response(Problem(500, "internal_error", "An internal error occurred."))(
                    scope, receive, safe_send
                )
        finally:
            if deadline_token is not None:
                DB_DEADLINE.reset(deadline_token)
            if admitted:
                self.state.admission[surface] -= 1
            route = getattr(scope.get("route"), "path", "unmatched")
            method = (
                request.method
                if request.method in {"GET", "HEAD", "POST", "PATCH", "DELETE", "OPTIONS"}
                else "OTHER"
            )
            elapsed = (time.monotonic() - begin) * 1000
            status_class = f"{status // 100}xx"
            self.state.request_metrics[("count", method, route, status_class)] += 1
            self.state.request_metrics[("seconds_sum", method, route, status_class)] += (
                elapsed / 1000
            )
            logger.info(
                "request",
                extra={
                    "event": "request",
                    "method": method,
                    "route": route,
                    "status": status,
                    "ms": round(elapsed, 3),
                    "request_id": request_id,
                },
            )
