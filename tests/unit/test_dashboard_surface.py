"""Serve only the dashboard files and routes intended for the management host."""

import asyncio

import httpx

from url_shortener.api.app import create_management_app
from url_shortener.config import ManagementSettings


def test_web_shell_headers_and_host_boundary():
    async def scenario():
        settings = ManagementSettings(
            ip_hash_key="synthetic-private-test-ip-key-000000000000",
            _env_file=None,
            _secrets_dir=(),
            pg_password="synthetic",
        )
        app = create_management_app(settings)
        detail = "/links/7ac484b4-d163-4ccb-8f5d-77351cb3231e"
        files = {
            "/": "text/html",
            detail: "text/html",
            "/assets/app.js": "text/javascript",
            "/assets/app.css": "text/css",
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=settings.app_origin
        ) as client:
            for path, media_type in files.items():
                get = await client.get(path)
                head = await client.head(path)
                assert get.status_code == head.status_code == 200
                assert get.headers["content-type"].startswith(media_type)
                assert head.headers["content-type"] == get.headers["content-type"]
                assert head.content == b"" and get.content
                assert get.headers["cache-control"] == "no-store"
                assert get.headers["x-content-type-options"] == "nosniff"
                if media_type == "text/html":
                    policy = get.headers["content-security-policy"]
                    assert "frame-ancestors 'none'" in policy
                    assert "script-src 'self'" in policy and "'unsafe-inline'" not in policy
                    assert get.headers["referrer-policy"] == "same-origin"
                    assert get.headers["cross-origin-opener-policy"] == "same-origin"
                for origin in (settings.short_origin, "http://unknown.localhost:8000"):
                    assert (await client.get(origin + path)).status_code == 404

            for path in (
                "/abcdefgh",
                "/links/not-a-uuid",
                "/assets/",
                "/assets/../app.py",
                "/assets/%2e%2e/app.py",
                "/assets/%2e%2e%2fapp.js",
                "/assets/app.js/anything",
            ):
                assert (await client.get(path)).status_code == 404, path
            session = await client.get("/api/v1/session")
            assert session.json() == {"user": None, "csrf_token": None}
            assert session.headers["content-security-policy"] == "frame-ancestors 'none'"
            assert session.headers["x-content-type-options"] == "nosniff"

    asyncio.run(scenario())
