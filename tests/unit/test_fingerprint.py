"""The fingerprint is a stable contract: stored receipts depend on its exact bytes."""

import hashlib
import json

from url_shortener.domain.fingerprint import request_fingerprint


def test_canonical_form_ignores_order_layout_and_escapes():
    body = json.loads('{"b": [true, null],\n  "a": {"y": "\\u00e9", "x": 1}}')
    expected = hashlib.sha256(b'{"a":{"x":1,"y":"\\u00e9"},"b":[true,null]}').hexdigest()
    assert request_fingerprint(body) == expected
    assert request_fingerprint(json.loads('{"a":{"x":1,"y":"é"},"b":[true,null]}')) == expected


def test_values_and_explicit_presence_are_significant():
    base = {"url": "https://example.com/a"}
    assert request_fingerprint(base) != request_fingerprint({"url": "https://example.com/b"})
    assert request_fingerprint(base) != request_fingerprint({**base, "expires_at": None})


def test_unpaired_surrogate_string_still_fingerprints():
    # A parsed JSON string must not crash before validation can reject its value.
    assert len(request_fingerprint(json.loads('"\\ud800"'))) == 64
