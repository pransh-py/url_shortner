"""Bound raw bytes before decoding JSON, then reject ambiguous/non-JSON values."""

import json
import math

from starlette.requests import ClientDisconnect, Request

from url_shortener.api.problems import Problem

BODY_LIMIT = 16 * 1024
MAX_JSON_DEPTH = 64


def _invalid(*_):
    raise ValueError("invalid JSON")


def _check_depth(body):
    # Bound nesting independently of this Python build's JSON recursion threshold.
    depth, quoted, escaped = 0, False, False
    for char in body:
        if quoted:
            if escaped:
                escaped = False
            elif char == 92:
                escaped = True
            elif char == 34:
                quoted = False
        elif char == 34:
            quoted = True
        elif char in (91, 123):
            depth += 1
            if depth > MAX_JSON_DEPTH:
                _invalid()
        elif char in (93, 125):
            depth -= 1


def _float(value):
    result = float(value)
    if not math.isfinite(result):
        _invalid()
    return result


def _object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            _invalid()
        result[name] = value
    return result


async def read_json_bytes(request: Request) -> bytes:
    media = request.headers.get("content-type", "").lower().split(";")
    if (
        len(request.headers.getlist("content-type")) != 1
        or media[0].strip() != "application/json"
        or any(
            part.strip().replace('"', "") not in {"charset=utf-8", "charset=utf8"}
            for part in media[1:]
        )
    ):
        raise Problem(415, "unsupported_media_type", "Use application/json with UTF-8 encoding.")
    lengths = request.headers.getlist("content-length")
    if lengths:
        try:
            if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
                raise ValueError
            if int(lengths[0]) > BODY_LIMIT:
                raise Problem(413, "body_too_large", "The request body exceeds 16 KiB.")
        except ValueError:
            raise Problem(400, "malformed_json", "The request body is not valid JSON.") from None
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > BODY_LIMIT:
                raise Problem(413, "body_too_large", "The request body exceeds 16 KiB.")
            body.extend(chunk)
        return bytes(body)
    except ClientDisconnect:
        raise Problem(400, "malformed_json", "The request body is not valid JSON.") from None


def parse_json(body: bytes) -> object:
    try:
        _check_depth(body)
        return json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_object,
            parse_constant=_invalid,
            parse_float=_float,
        )
    except ValueError, RecursionError:
        raise Problem(400, "malformed_json", "The request body is not valid JSON.") from None


async def read_json_body(request: Request) -> object:
    return parse_json(await read_json_bytes(request))
