"""Test transport dispatches to two genuine apps with separate resources."""

from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI

from url_shortener.api.app import create_management_app
from url_shortener.config import ManagementSettings
from url_shortener.redirector.app import create_redirect_app
from url_shortener.redirector.settings import RedirectSettings


@dataclass
class Applications:
    management: FastAPI
    redirect: FastAPI


class ServiceTransport(httpx.AsyncBaseTransport):
    def __init__(self, apps: Applications):
        self.transports = {
            urlsplit(apps.management.state.settings.app_origin).netloc: httpx.ASGITransport(
                app=apps.management, client=("127.0.0.1", 12345)
            ),
            urlsplit(apps.redirect.state.settings.short_origin).netloc: httpx.ASGITransport(
                app=apps.redirect, client=("127.0.0.1", 12345)
            ),
        }

    async def handle_async_request(self, request):
        transport = self.transports.get(request.url.netloc.decode("ascii"))
        if transport is None:
            raise AssertionError("Test request left the configured application origins")
        return await transport.handle_async_request(request)

    async def aclose(self):
        for transport in self.transports.values():
            await transport.aclose()


def client(apps: Applications, *, headers=None):
    return httpx.AsyncClient(
        transport=ServiceTransport(apps),
        base_url=apps.management.state.settings.app_origin,
        follow_redirects=False,
        trust_env=False,
        headers=headers,
    )


@asynccontextmanager
async def opened(
    settings: ManagementSettings,
    redirect_settings: RedirectSettings,
    *,
    transport=None,
    wait_for_pools: bool = True,
):
    apps = Applications(
        create_management_app(settings, github_transport=transport),
        create_redirect_app(redirect_settings),
    )
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(apps.management.router.lifespan_context(apps.management))
        await stack.enter_async_context(apps.redirect.router.lifespan_context(apps.redirect))
        # Lifespans open pools in the background. Keep startup out of request timeouts.
        if wait_for_pools:
            await apps.management.state.pool.wait(timeout=5)
            await apps.redirect.state.redirect_pool.wait(timeout=5)
        yield apps
