"""Only a configured TCP peer can contribute the forwarding chain."""

from url_shortener.api.client_ip import bucket, client_ip


def scope(peer, *headers):
    return {"client": (peer, 1234), "headers": list(headers)}


def test_untrusted_peer_cannot_invent_its_address_or_scheme():
    value = client_ip(
        scope("192.0.2.20", (b"x-forwarded-for", b"198.51.100.40")), ("127.0.0.1/32",)
    )
    assert str(value) == "192.0.2.20"


def test_trusted_chain_is_scanned_from_the_nearest_proxy_backwards():
    value = client_ip(
        scope("127.0.0.1", (b"x-forwarded-for", b"192.0.2.9, 127.0.0.1")), ("127.0.0.1/32",)
    )
    assert str(value) == "192.0.2.9"
    malformed = client_ip(
        scope("127.0.0.1", (b"x-forwarded-for", b"for=192.0.2.9")), ("127.0.0.1/32",)
    )
    assert str(malformed) == "127.0.0.1"


def test_ipv6_addresses_in_one_64_share_the_same_privacy_bucket():
    assert bucket("2001:db8:1234:5678::1") == bucket("2001:db8:1234:5678::ffff")
    assert bucket("192.0.2.1") != bucket("192.0.2.2")
