"""Forwarding is data from a trusted peer, never authority over scheme or Origin."""

from ipaddress import IPv6Address, ip_address, ip_network


def address(value):
    if not isinstance(value, str) or "%" in value:
        raise ValueError("Invalid address")
    result = ip_address(value)
    return result.ipv4_mapped if isinstance(result, IPv6Address) and result.ipv4_mapped else result


def client_ip(scope, trusted_cidrs, metrics=None):
    try:
        peer = address(scope["client"][0])
    except ValueError, TypeError, KeyError, IndexError:
        if metrics is not None:
            metrics["proxy_peer_invalid"] += 1
        return address("0.0.0.0")
    trusted = tuple(ip_network(value) for value in trusted_cidrs)
    if not any(peer in network for network in trusted):
        return peer
    values = [value for key, value in scope.get("headers", []) if key.lower() == b"x-forwarded-for"]
    try:
        if len(values) != 1 or len(values[0]) > 2048:
            raise ValueError
        parts = values[0].decode("ascii").split(",")
        if not 1 <= len(parts) <= 16:
            raise ValueError
        chain = [address(value.strip()) for value in parts]
        for item in reversed(chain):
            if not any(item in network for network in trusted):
                return item
        return chain[0]
    except ValueError, UnicodeError:
        if metrics is not None:
            metrics["proxy_chain_invalid"] += 1
        return peer


def bucket(value) -> str:
    parsed = address(str(value))
    return str(ip_network(f"{parsed}/{32 if parsed.version == 4 else 64}", strict=False))
