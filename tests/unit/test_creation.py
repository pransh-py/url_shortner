"""Validate the creation contract before any transaction or HTTP integration."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from url_shortener.domain.creation import NewLink, parse_creation_body
from url_shortener.domain.errors import ValidationFailed
from url_shortener.domain.fingerprint import request_fingerprint

SHORT_HOST = "s.example.test"
NOW = datetime(2030, 1, 1, 12, tzinfo=UTC)


def test_creation_input_normalizes_url_and_timezone():
    result = parse_creation_body(
        {"url": " HTTPS://Example.COM/Docs ", "expires_at": "2030-01-01T15:00:00+02:00"},
        short_host=SHORT_HOST,
        now=NOW,
    )
    assert result == NewLink("https://example.com/Docs", datetime(2030, 1, 1, 13, tzinfo=UTC))
    assert result.expires_at.tzinfo is UTC


@pytest.mark.parametrize("extra", [{}, {"expires_at": None}], ids=["omitted", "explicit-null"])
def test_no_expiry_when_omitted_or_null(extra):
    result = parse_creation_body(
        {"url": "https://example.com/a", **extra}, short_host=SHORT_HOST, now=NOW
    )
    assert result.expires_at is None


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("2030-01-01T14:00:00+02:00", id="same-instant"),
        pytest.param("2029-12-31T12:00:00Z", id="past"),
        pytest.param("2030-01-02T12:00:00", id="missing-timezone"),
        pytest.param("2030-01-02", id="date-only"),
        pytest.param(42, id="wrong-type"),
        pytest.param("tomorrow", id="invalid-date-text"),
        pytest.param("9999-12-31T23:59:59-01:00", id="utc-overflow"),
    ],
)
def test_rejects_expiry_with_safe_field_error(value):
    with pytest.raises(ValidationFailed) as caught:
        parse_creation_body(
            {"url": "https://example.com/a", "expires_at": value},
            short_host=SHORT_HOST,
            now=NOW,
        )
    assert [error.field for error in caught.value.errors] == ["expires_at"]


@pytest.mark.parametrize("body", [[], "x", None, 5], ids=["array", "string", "null", "number"])
def test_requires_a_json_object(body):
    with pytest.raises(ValidationFailed) as caught:
        parse_creation_body(body, short_host=SHORT_HOST, now=NOW)
    assert [error.field for error in caught.value.errors] == ["body"]


def test_collects_field_errors_without_echoing_unknown_field_names():
    marker = "unlogged-unknown-field"
    with pytest.raises(ValidationFailed) as caught:
        parse_creation_body({marker: 1, "expires_at": "tomorrow"}, short_host=SHORT_HOST, now=NOW)
    assert [error.field for error in caught.value.errors] == ["body", "url", "expires_at"]
    assert marker not in repr(caught.value.errors)


def test_validation_keeps_the_original_body_and_fingerprint():
    body = {"url": " HTTPS://Example.COM/A%2Fb?b=2&a=1#Frag ", "expires_at": None}
    original = deepcopy(body)
    fingerprint = request_fingerprint(body)
    result = parse_creation_body(body, short_host=SHORT_HOST, now=NOW)
    assert result.url == "https://example.com/A%2Fb?b=2&a=1#Frag"
    assert body == original
    assert request_fingerprint(body) == fingerprint
