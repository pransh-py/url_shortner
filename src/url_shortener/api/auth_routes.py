"""Browser-bound sign-in, current session and idempotent logout."""

import re
from datetime import UTC, datetime

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from url_shortener.api.auth import require_csrf, require_origin, resolve_session, session_actor
from url_shortener.api.openapi_security import (
    LOGOUT,
    LOGOUT_RESPONSES,
    SESSION_OPTIONAL,
    SESSION_STATUS_RESPONSES,
)
from url_shortener.api.problems import Problem, response, unavailable
from url_shortener.identity.github import ProviderUnavailable, SignInFailed
from url_shortener.identity.tokens import (
    OAUTH_COOKIE,
    SECRET_SHAPE,
    SESSION_COOKIE,
    clear_cookie,
    cookie_value,
    digest,
    new_secret,
    set_cookie,
)
from url_shortener.storage.db import db_deadline
from url_shortener.storage.rate_limit import RateLimitExceeded
from url_shortener.storage.redis_guard import RedisUnavailable
from url_shortener.storage.sessions import (
    consume_attempt,
    establish_session,
    revoke_session,
    save_attempt,
)

router = APIRouter(prefix="/api/v1", tags=["session"])


async def sign_in_limit(request: Request, scope: str) -> None:
    if request.app.state.settings.github_client_id is None:
        raise Problem(
            503, "sign_in_unconfigured", "GitHub sign-in is not configured.", retry_after=1
        )
    try:
        if scope == "start":
            await request.app.state.ip_limiter.consume_request(
                request,
                datetime.now(UTC),
                request.app.state.settings.sign_in_ip_rate_per_minute,
                scope="ip-oauth-start",
            )
        await request.app.state.limiter.consume(
            "global",
            datetime.now(UTC),
            request.app.state.settings.sign_in_rate_per_minute,
            scope=f"oauth-{scope}",
        )
    except RateLimitExceeded as error:
        raise Problem(
            429,
            "sign_in_rate_exceeded",
            "The sign-in limit was reached.",
            retry_after=error.retry_after,
        ) from None
    except RedisUnavailable:
        raise unavailable() from None


@router.get(
    "/session",
    summary="Read the current session (sign-in optional)",
    description=(
        "Public session check. Anonymous or invalid sessions return 200 with "
        "user:null and csrf_token:null; a stale cookie is cleared. A live session "
        "returns its user and CSRF token. A suspended session returns 403."
    ),
    responses=SESSION_STATUS_RESPONSES,
    openapi_extra={"security": SESSION_OPTIONAL},
)
async def current_session(request: Request):
    session = await resolve_session(request)
    if session is None:
        result = JSONResponse({"user": None, "csrf_token": None})
        if request.headers.getlist("cookie"):
            clear_cookie(result, SESSION_COOKIE)
        return result
    actor = session_actor(session, request.app.state.settings)
    return JSONResponse(
        {
            "user": {"id": str(actor.id), "role": actor.role, "login": session.login},
            "csrf_token": session.csrf_token,
        }
    )


@router.get(
    "/auth/github/start",
    summary="Start GitHub sign-in (public)",
    description=(
        "No existing session is required. Starts a browser-bound sign-in attempt "
        "and sets the HttpOnly __Host-oauth nonce cookie. Follow sign-in in the same browser."
    ),
)
async def start(request: Request):
    await sign_in_limit(request, "start")
    state, nonce, verifier = new_secret(), new_secret(), new_secret()
    location = await request.app.state.github_provider.authorization_url(
        state=state, verifier=verifier
    )
    async with request.app.state.pool.connection() as connection:
        await save_attempt(
            connection, state_hash=digest(state), nonce_hash=digest(nonce), verifier=verifier
        )
    result = RedirectResponse(location, status_code=302, headers={"Referrer-Policy": "no-referrer"})
    set_cookie(result, OAUTH_COOKIE, nonce, max_age=600)
    return result


def callback_input(request: Request):
    states = request.query_params.getlist("state")
    nonce = cookie_value(request, OAUTH_COOKIE)
    codes = request.query_params.getlist("code")
    errors = request.query_params.getlist("error")
    if (
        len(states) != 1
        or SECRET_SHAPE.fullmatch(states[0]) is None
        or nonce is None
        or bool(codes) == bool(errors)
        or len(codes) > 1
        or len(errors) > 1
        or (codes and re.fullmatch(r"[A-Za-z0-9_-]{1,512}", codes[0]) is None)
        or (errors and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", errors[0]) is None)
    ):
        raise Problem(400, "oauth_state_invalid", "Start sign-in again in this browser.")
    return states[0], nonce, codes[0] if codes else None, errors[0] if errors else None


@router.get(
    "/auth/github/callback",
    summary="Complete GitHub sign-in (public callback)",
    description=(
        "No existing session is required. Requires valid OAuth state and the "
        "__Host-oauth nonce cookie set by /api/v1/auth/github/start in the same browser. "
        "That cookie binds the sign-in attempt; it is not an API session credential."
    ),
)
async def callback(request: Request):
    consumed = False
    settings = request.app.state.settings
    try:
        # Preserve the safe-response/cookie cleanup margin even with a lower backstop.
        async with db_deadline(settings.callback_deadline - 0.5):
            state, nonce, code, error = callback_input(request)
            await sign_in_limit(request, "callback")
            async with request.app.state.pool.connection() as connection:
                verifier = await consume_attempt(
                    connection, state_hash=digest(state), nonce_hash=digest(nonce)
                )
            if verifier is None:
                raise Problem(400, "oauth_state_invalid", "Start sign-in again in this browser.")
            consumed = True
            if error is not None:
                raise Problem(403, "access_denied", "GitHub sign-in was not authorized.")
            # The attempt is committed and its connection released before external I/O.
            identity = await request.app.state.github_provider.identify(
                code=code, verifier=verifier
            )
            settings = request.app.state.settings
            if identity.id not in settings.github_allowed_ids:
                raise Problem(403, "access_denied", "This GitHub account is not allowed.")
            role = "admin" if identity.id in settings.github_admin_ids else "user"
            token, csrf = new_secret(), new_secret()
            old_token = cookie_value(request, SESSION_COOKIE)
            async with request.app.state.pool.connection() as connection:
                async with connection.transaction():
                    await connection.execute("SET LOCAL lock_timeout = '500ms'")
                    user_id = await establish_session(
                        connection, identity, role=role, token_hash=digest(token), csrf=csrf
                    )
                    if user_id is None:
                        raise Problem(403, "account_suspended", "This account is not active.")
                    if old_token is not None:
                        await connection.execute(
                            "UPDATE identity.sessions SET revoked_at = clock_timestamp() "
                            "WHERE token_hash = %s AND revoked_at IS NULL",
                            (digest(old_token),),
                        )
            result = RedirectResponse("/", status_code=302)
            set_cookie(result, SESSION_COOKIE, token, max_age=604800)
    except SignInFailed:
        result = response(Problem(400, "sign_in_failed", "Start sign-in again."))
    except ProviderUnavailable:
        request.app.state.metrics["oauth_provider_errors"] += 1
        result = response(
            Problem(
                503,
                "identity_provider_unavailable",
                "GitHub sign-in is temporarily unavailable.",
                retry_after=1,
            )
        )
    except psycopg.Error, TimeoutError:
        result = response(unavailable())
    except Problem as error:
        result = response(error)
    if consumed:
        clear_cookie(result, OAUTH_COOKIE)
    result.headers["Referrer-Policy"] = "no-referrer"
    return result


@router.post(
    "/auth/logout",
    summary="Sign out (sign-in optional)",
    description=(
        "Idempotent: returns 204 when already signed out. An exact app Origin is "
        "always required. A live session additionally requires its matching "
        "X-CSRF-Token; a suspended session is treated as anonymous."
    ),
    responses=LOGOUT_RESPONSES,
    openapi_extra={"security": LOGOUT},
)
async def logout(request: Request):
    require_origin(request)
    try:
        session = await resolve_session(request)
    except Problem as error:
        if error.code != "account_suspended":
            raise
        session = None
    if session is not None:
        require_csrf(request, session.csrf_token)
        async with request.app.state.pool.connection() as connection:
            async with connection.transaction():
                await connection.execute("SET LOCAL lock_timeout = '500ms'")
                await revoke_session(connection, session.id)
    result = Response(status_code=204)
    clear_cookie(result, SESSION_COOKIE)
    return result
