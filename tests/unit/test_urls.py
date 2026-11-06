"""Destination policies and exact URL preservation at the public validation boundary."""

import pytest

from url_shortener.domain.errors import FieldError
from url_shortener.domain.urls import validate_destination

SHORT_HOST = "s.example.test"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(
            " HTTPS://Example.COM:08443/Docs/A%2Fb?b=2&a=1&a=#Frag ",
            "https://example.com:8443/Docs/A%2Fb?b=2&a=1&a=#Frag",
            id="preserve-path-escapes-query-order-and-fragment",
        ),
        pytest.param("https://example.com/?#", "https://example.com/?#", id="empty-delimiters"),
        pytest.param(
            "https://bücher.example/café",
            "https://xn--bcher-kva.example/caf%C3%A9",
            id="international-host-and-path",
        ),
        pytest.param(
            "http://[2001:DB8::1]:80/x",
            "http://[2001:db8::1]:80/x",
            id="ipv6-and-port",
        ),
        pytest.param("http://192.0.2.1/", "http://192.0.2.1/", id="strict-ipv4"),
        pytest.param("  https://example.com/  ", "https://example.com/", id="outer-spaces"),
    ],
)
def test_returns_exact_header_safe_destination(value, expected):
    assert validate_destination(value, short_host=SHORT_HOST) == expected


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(123, id="wrong-type"),
        pytest.param("", id="empty"),
        pytest.param("https://example.com/" + "x" * 2030, id="input-too-long"),
        pytest.param("https://example.com/" + "é" * 700, id="encoded-output-too-long"),
        pytest.param("ftp://example.com/a", id="wrong-scheme"),
        pytest.param("example.com/a", id="relative-url"),
        pytest.param("https:example.com", id="missing-authority-delimiter"),
        pytest.param("https:///a", id="missing-host"),
        pytest.param("https://u:p@example.com/a", id="credentials"),
        pytest.param("https://example.com/a b", id="internal-space"),
        pytest.param("https://example.com/a\tb", id="internal-tab"),
        pytest.param("\thttps://example.com/", id="leading-control"),
        pytest.param("https://example.com/\n", id="trailing-control"),
        pytest.param("https://example.com/\u202e", id="invisible-format-character"),
        pytest.param("https://example.com/\ud800", id="unpaired-surrogate"),
        pytest.param("https://example.com\\@s.example.test/a", id="backslash-ambiguity"),
        pytest.param("https://example.com:99999/a", id="out-of-range-port"),
        pytest.param("https://example.com:8x/a", id="nonnumeric-port"),
        pytest.param("https://[::1/a", id="unclosed-ipv6-bracket"),
        pytest.param("https://[::1]suffix/a", id="extra-after-ipv6-bracket"),
        pytest.param("https://[fe80::1%25en0]/a", id="ipv6-zone-id"),
        pytest.param("http://127.1/a", id="abbreviated-ipv4"),
        pytest.param("http://0x7f.0.0.1/a", id="hexadecimal-ipv4"),
        pytest.param("https://ex%61mple.com/a", id="escaped-host"),
        pytest.param("https://S.Example.Test/a", id="own-host-case"),
        pytest.param("https://s.example.test./a", id="own-host-root-dot"),
        pytest.param("https://s。example.test/a", id="own-host-alternate-dot"),
        pytest.param("https://ｓ.example.test/a", id="own-host-fullwidth-letter"),
        pytest.param("https://s.example.test:443/a", id="own-host-with-port"),
    ],
)
def test_rejects_invalid_destinations_with_safe_field_error(value):
    with pytest.raises(FieldError) as caught:
        validate_destination(value, short_host=SHORT_HOST)
    assert caught.value.field == "url"


def test_invalid_host_error_hides_the_rejected_input():
    marker = "unlogged-marker_123"
    with pytest.raises(FieldError) as caught:
        validate_destination(f"https://{marker}.example/", short_host=SHORT_HOST)
    assert marker not in str(caught.value)
    assert marker not in repr(caught.value)
    assert caught.value.__suppress_context__
