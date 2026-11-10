"""Pinned GitHub OAuth endpoints, PKCE and bounded identity verification."""

import asyncio
import re
from dataclasses import dataclass

import httpx
from authlib.integrations.base_client.errors import OAuthError
from authlib.integrations.httpx_client import AsyncOAuth2Client
from authlib.oauth2.rfc6749 import OAuth2Error

AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"
IDENTITY_URL = "https://api.github.com/user"
PROVIDER_DEADLINE = 6.0
PROVIDER_CONCURRENCY = 5
MAX_RESPONSE_BYTES = 32768


class ProviderUnavailable(Exception):
    pass


class SignInFailed(Exception):
    pass


@dataclass(frozen=True)
class GitHubIdentity:
    id: int
    login: str | None


class BoundedTransport(httpx.AsyncBaseTransport):
    """Bound even an error response before the OAuth client materializes its body."""

    def __init__(self, inner, *, owns_inner):
        self.inner, self.owns_inner = inner, owns_inner

    async def handle_async_request(self, request):
        request.headers["Accept-Encoding"] = "identity"
        result = await self.inner.handle_async_request(request)
        try:
            if result.headers.get("content-encoding", "identity").lower() != "identity":
                raise ProviderUnavailable
            if result.is_stream_consumed:
                content = result.content
            else:
                content = bytearray()
                async for part in result.aiter_raw():
                    if len(content) + len(part) > MAX_RESPONSE_BYTES:
                        raise ProviderUnavailable
                    content.extend(part)
            if len(content) > MAX_RESPONSE_BYTES:
                raise ProviderUnavailable
            return httpx.Response(
                result.status_code, headers=result.headers, content=bytes(content), request=request
            )
        finally:
            await result.aclose()

    async def aclose(self):
        if self.owns_inner:
            await self.inner.aclose()


class GitHubProvider:
    def __init__(self, settings, *, transport=None):
        self.settings, self.transport = settings, transport
        self.active = 0

    def client(self, **kwargs):
        return AsyncOAuth2Client(
            self.settings.github_client_id,
            self.settings.github_client_secret.get_secret_value(),
            redirect_uri=self.settings.github_callback_url,
            code_challenge_method="S256",
            token_endpoint_auth_method="client_secret_post",
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(2, connect=1),
            headers={"User-Agent": "url-shortener-stage3", "Accept": "application/json"},
            transport=BoundedTransport(
                self.transport or httpx.AsyncHTTPTransport(retries=0, trust_env=False),
                owns_inner=self.transport is None,
            ),
            **kwargs,
        )

    async def authorization_url(self, *, state: str, verifier: str) -> str:
        async with self.client() as client:
            url, _ = client.create_authorization_url(
                AUTHORIZE_URL, state=state, code_verifier=verifier
            )
        return url

    async def identify(self, *, code: str, verifier: str) -> GitHubIdentity:
        # The non-waiting admission check has no await between checking and incrementing.
        if self.active >= PROVIDER_CONCURRENCY:
            raise ProviderUnavailable
        self.active += 1
        try:
            async with asyncio.timeout(PROVIDER_DEADLINE), self.client() as client:
                token = await client.fetch_token(TOKEN_URL, code=code, code_verifier=verifier)
                if (
                    not isinstance(token.get("access_token"), str)
                    or not token["access_token"]
                    or str(token.get("token_type", "")).lower() != "bearer"
                ):
                    raise ProviderUnavailable
                result = await client.get(
                    IDENTITY_URL, headers={"Accept": "application/vnd.github+json"}
                )
                result.raise_for_status()
                identity = result.json()
                number = identity.get("id") if isinstance(identity, dict) else None
                if type(number) is not int or not 0 < number <= 9223372036854775807:
                    raise ProviderUnavailable
                login = identity.get("login")
                if not isinstance(login, str) or re.fullmatch(r"[A-Za-z0-9-]{1,39}", login) is None:
                    login = None
                return GitHubIdentity(number, login)
        except (OAuth2Error, OAuthError) as error:
            if error.error in {"bad_verification_code", "invalid_grant", "access_denied"}:
                raise SignInFailed from None
            raise ProviderUnavailable from None
        except httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError:
            raise ProviderUnavailable from None
        finally:
            self.active -= 1
