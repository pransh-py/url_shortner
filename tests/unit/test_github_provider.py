"""Exercise the actual OAuth client against a labelled protocol-checking provider."""

import asyncio
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from tests.support.scripted_github import ScriptedGitHub
from tests.unit.test_auth_config import config
from url_shortener.identity.github import GitHubProvider, ProviderUnavailable, SignInFailed


def test_provider_sends_pkce_then_revalidates_numeric_identity():
    async def scenario():
        scripted = ScriptedGitHub()
        provider = GitHubProvider(config(), transport=scripted.transport)
        url = await provider.authorization_url(state="s" * 43, verifier="v" * 43)
        callback = scripted.authorize(url)
        code = parse_qs(urlsplit(callback).query)["code"][0]
        identity = await provider.identify(code=code, verifier="v" * 43)
        assert (identity.id, identity.login) == (101, "demo-owner")
        assert scripted.calls == 2 and not scripted.tokens

    asyncio.run(scenario())


class Pieces(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.yielded = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.yielded += 1
            yield chunk

    async def aclose(self):
        self.closed = True


def test_full_identity_flow_reads_and_closes_streamed_responses():
    async def scenario():
        scripted = ScriptedGitHub()
        streams = []

        async def streaming(request):
            original = await scripted.handle(request)
            stream = Pieces([original.content[:5], original.content[5:]])
            streams.append(stream)
            return httpx.Response(original.status_code, headers=original.headers, stream=stream)

        provider = GitHubProvider(config(), transport=httpx.MockTransport(streaming))
        url = await provider.authorization_url(state="s" * 43, verifier="v" * 43)
        callback = scripted.authorize(url)
        code = parse_qs(urlsplit(callback).query)["code"][0]
        assert (await provider.identify(code=code, verifier="v" * 43)).id == 101
        assert len(streams) == 2 and all(stream.closed for stream in streams)
        assert all(stream.yielded == 2 for stream in streams)

    asyncio.run(scenario())


@pytest.mark.parametrize("compressed", [False, True])
def test_stream_rejection_stops_early_and_closes_response(compressed):
    async def scenario():
        stream = Pieces([b"x" * 4096] * 100)

        async def streaming(request):
            return httpx.Response(
                200,
                stream=stream,
                headers={"Content-Encoding": "gzip"} if compressed else {},
            )

        provider = GitHubProvider(config(), transport=httpx.MockTransport(streaming))
        with pytest.raises(ProviderUnavailable):
            await provider.identify(code="synthetic-code", verifier="v" * 43)
        assert stream.closed and stream.yielded < len(stream.chunks)
        if compressed:
            assert stream.yielded == 0
        assert provider.active == 0

    asyncio.run(scenario())


def test_default_provider_transport_ignores_environment_certificate_override(monkeypatch, tmp_path):
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "missing-lab-certificate.pem"))

    async def scenario():
        # No injected transport: exercise the same constructor a configured application uses.
        provider = GitHubProvider(config())
        url = await provider.authorization_url(state="s" * 43, verifier="v" * 43)
        assert urlsplit(url).netloc == "github.com"
        assert urlsplit(url).path == "/login/oauth/authorize"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "mode", ["outage", "malformed", "nonobject", "oversize", "redirect", "token-error"]
)
def test_provider_failures_are_bounded_safe_errors(mode):
    async def scenario():
        scripted = ScriptedGitHub()
        scripted.mode = mode
        provider = GitHubProvider(config(), transport=scripted.transport)
        with pytest.raises(SignInFailed if mode == "token-error" else ProviderUnavailable):
            await provider.identify(code="synthetic-code", verifier="v" * 43)
        assert provider.active == 0
        assert scripted.calls == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("user_id", [True, 0, -1, "101", 2**63])
def test_provider_rejects_unsuitable_identity_types(user_id):
    async def scenario():
        scripted = ScriptedGitHub()
        provider = GitHubProvider(config(), transport=scripted.transport)
        url = await provider.authorization_url(state="s" * 43, verifier="v" * 43)
        callback = scripted.authorize(url, user_id=user_id)
        code = parse_qs(urlsplit(callback).query)["code"][0]
        with pytest.raises(ProviderUnavailable):
            await provider.identify(code=code, verifier="v" * 43)

    asyncio.run(scenario())
