"""LAB SCRIPTED PROVIDER -- NOT GITHUB. Independently checks the OAuth wire flow."""

import asyncio
import base64
import hashlib
import secrets
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx


class ScriptedGitHub:
    def __init__(self):
        self.codes = {}
        self.tokens = {}
        self.mode = "ok"
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0
        self.transport = httpx.MockTransport(self.handle)

    def authorize(self, url, *, user_id=101, login="demo-owner"):
        parsed = urlsplit(url)
        assert parsed.scheme == "https" and parsed.netloc == "github.com"
        assert parsed.path == "/login/oauth/authorize"
        query = parse_qs(parsed.query)
        assert query["client_id"] == ["synthetic-client"]
        assert query["code_challenge_method"] == ["S256"]
        assert not query.get("scope")
        assert len(query["state"]) == 1
        code = secrets.token_urlsafe(32)
        self.codes[code] = (query, user_id, login)
        return (
            query["redirect_uri"][0] + "?" + urlencode({"code": code, "state": query["state"][0]})
        )

    async def handle(self, request):
        self.calls += 1
        assert request.headers.get("user-agent")
        assert request.headers.get("accept") in {"application/json", "application/vnd.github+json"}
        self.entered.set()
        if self.mode == "hang":
            await self.release.wait()
        if self.mode == "outage":
            return httpx.Response(503, text="provider unavailable")
        if self.mode == "malformed":
            return httpx.Response(200, content=b"not-json")
        if self.mode == "nonobject":
            return httpx.Response(200, json=[])
        if self.mode == "oversize":
            return httpx.Response(200, content=b"x" * 40000)
        if self.mode == "redirect":
            return httpx.Response(302, headers={"Location": "https://attacker.invalid/"})
        if self.mode == "token-error":
            return httpx.Response(200, json={"error": "bad_verification_code"})
        if str(request.url) == "https://github.com/login/oauth/access_token":
            assert request.method == "POST"
            query = parse_qs(request.content.decode())
            assert query["client_id"] == ["synthetic-client"]
            assert query["client_secret"] == ["synthetic-oauth-secret"]
            attempt, user_id, login = self.codes.pop(query["code"][0])
            assert query["redirect_uri"] == attempt["redirect_uri"]
            challenge = (
                base64.urlsafe_b64encode(
                    hashlib.sha256(query["code_verifier"][0].encode()).digest()
                )
                .rstrip(b"=")
                .decode()
            )
            assert attempt["code_challenge"] == [challenge]
            token = secrets.token_urlsafe(32)
            self.tokens[token] = (user_id, login)
            return httpx.Response(200, json={"access_token": token, "token_type": "bearer"})
        assert str(request.url) == "https://api.github.com/user" and request.method == "GET"
        kind, token = request.headers["authorization"].split(" ", 1)
        assert kind.lower() == "bearer"
        user_id, login = self.tokens.pop(token)
        return httpx.Response(200, json={"id": user_id, "login": login})
