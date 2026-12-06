"""The API reference must describe the real session policy without enforcing it."""

import asyncio
import warnings

import httpx
import pytest

from url_shortener.api.app import create_management_app
from url_shortener.config import ManagementSettings
from url_shortener.redirector.app import create_redirect_app
from url_shortener.redirector.settings import RedirectSettings

READ = [{"sessionCookie": []}]
WRITE = [{"sessionCookie": [], "csrfHeader": []}]
OPTIONAL = [{}, {"sessionCookie": []}]
LOGOUT = [{}, {"sessionCookie": [], "csrfHeader": []}]
POLICY = {
    ("get", "/api/v1/public/config"): None,
    ("post", "/api/v1/public/links"): None,
    ("get", "/api/v1/session"): OPTIONAL,
    ("get", "/api/v1/auth/github/start"): None,
    ("get", "/api/v1/auth/github/callback"): None,
    ("post", "/api/v1/auth/logout"): LOGOUT,
    ("get", "/api/v1/links"): READ,
    ("post", "/api/v1/links"): WRITE,
    ("get", "/api/v1/links/{id}"): READ,
    ("patch", "/api/v1/links/{id}"): WRITE,
    ("delete", "/api/v1/links/{id}"): WRITE,
    ("get", "/api/v1/links/{id}/stats"): READ,
    ("post", "/api/v1/admin/links/{id}/block"): WRITE,
    ("post", "/api/v1/admin/links/{id}/unblock"): WRITE,
    ("post", "/api/v1/admin/users/{id}/suspend"): WRITE,
    ("post", "/api/v1/admin/users/{id}/reinstate"): WRITE,
    ("get", "/livez"): None,
    ("get", "/readyz"): None,
}
PRIVATE = [(method, path) for (method, path), policy in POLICY.items() if policy in (READ, WRITE)]


def settings(kind=ManagementSettings, **changes):
    return kind(
        _env_file=None,
        _secrets_dir=(),
        pg_password="synthetic-unused-documentation-password",
        ip_hash_key="synthetic-documentation-key-0000000000000000",
        **changes,
    )


def operations(schema):
    methods = {"get", "head", "post", "put", "patch", "delete", "options", "trace"}
    return {
        (method, path): operation
        for path, item in schema["paths"].items()
        for method, operation in item.items()
        if method in methods
    }


def test_security_schemes_are_cookie_and_csrf_with_no_global_requirement():
    app = create_management_app(settings())
    schema = app.openapi()
    schemes = schema.get("components", {}).get("securitySchemes", {})
    assert set(schemes) == {"sessionCookie", "csrfHeader"}
    for name, location, field in (
        ("sessionCookie", "cookie", "__Host-session"),
        ("csrfHeader", "header", "X-CSRF-Token"),
    ):
        assert {key: schemes[name][key] for key in ("type", "in", "name")} == {
            "type": "apiKey",
            "in": location,
            "name": field,
        }
        assert schemes[name]["description"]
    assert "security" not in schema
    assert app.openapi() is schema


def test_every_management_operation_has_an_explicit_policy_decision():
    documented = operations(create_management_app(settings()).openapi())
    assert set(documented) == set(POLICY)
    for key, expected in POLICY.items():
        if expected in (OPTIONAL, LOGOUT):
            assert "optional" in documented[key]["summary"]
        if expected is None:
            assert "security" not in documented[key], key
        else:
            assert documented[key]["security"] == expected, key
            for requirement in documented[key]["security"]:
                assert all(scopes == [] for scopes in requirement.values())
        if key[0] == "get":
            assert all("csrfHeader" not in item for item in documented[key].get("security", []))


def test_private_operations_describe_errors_ownership_and_admin_authority():
    documented = operations(create_management_app(settings()).openapi())
    for method, path in PRIVATE:
        operation = documented[method, path]
        assert "401" in operation["responses"]
        assert "403" in operation["responses"]
        assert "application/problem+json" in operation["responses"]["401"]["content"]
        if "{id}" in path:
            assert "404" in operation["responses"]
        if method != "get":
            assert "Origin" in operation["description"]
            assert "CSRF" in operation["description"]
        if "/admin/" in path:
            assert operation["x-required-role"] == "admin"
            assert "admin" in operation["tags"]
            assert "administrator" in operation["summary"]
        elif "{id}" in path:
            assert "owner" in operation["responses"]["404"]["description"]


def test_fixture_mode_does_not_advertise_an_alternative_public_authentication_scheme():
    normal = create_management_app(settings()).openapi()
    fixture = create_management_app(
        settings(
            local_fixture_auth=True, local_fixture_key="synthetic-fixture-key-00000000000000000"
        )
    ).openapi()
    assert fixture["components"]["securitySchemes"] == normal["components"]["securitySchemes"]
    assert {key: op.get("security") for key, op in operations(fixture).items()} == {
        key: op.get("security") for key, op in operations(normal).items()
    }
    assert "fixture" in normal["info"]["description"]


def test_redirects_and_operational_routes_remain_public_in_the_reference():
    with warnings.catch_warnings():
        # Existing GET/HEAD operation-ID duplication is separate from security metadata.
        warnings.filterwarnings("ignore", message="Duplicate Operation ID")
        schema = create_redirect_app(settings(RedirectSettings)).openapi()
    assert "security" not in schema
    assert not schema.get("components", {}).get("securitySchemes")
    assert all("security" not in operation for operation in operations(schema).values())


@pytest.mark.parametrize(("method", "path"), PRIVATE)
def test_documented_private_operations_still_reject_anonymous_requests(method, path):
    app = create_management_app(settings())

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url=app.state.settings.app_origin
        ) as client:
            response = await client.request(
                method,
                path.replace("{id}", "00000000-0000-0000-0000-000000000001"),
                headers={"Origin": app.state.settings.app_origin},
            )
            assert response.status_code == 401
            assert response.json()["code"] == "authentication_required"

    asyncio.run(check())


def test_public_session_and_conditional_logout_keep_their_runtime_behavior():
    app = create_management_app(settings())

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url=app.state.settings.app_origin
        ) as client:
            session = await client.get("/api/v1/session")
            assert session.status_code == 200 and session.json()["user"] is None
            assert (
                await client.post(
                    "/api/v1/auth/logout", headers={"Origin": app.state.settings.app_origin}
                )
            ).status_code == 204
            for method, path in PRIVATE:
                if method == "get":
                    continue
                response = await client.request(
                    method, path.replace("{id}", "00000000-0000-0000-0000-000000000001")
                )
                assert response.status_code == 403
                assert response.json()["code"] == "origin_rejected"

    asyncio.run(check())
