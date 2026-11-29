"""The observed client address and the rate-limit key made from it."""

import ipaddress

from starlette.requests import Request


def _parse(value: str):
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    if address.version == 6 and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def client_ip(request: Request, trusted_proxies: list[str]) -> str:
    """The socket address, unless it is a trusted proxy that names the client.

    X-Forwarded-For is read from the right, past trusted hops, so values a client
    puts at the left are never believed. CF-Connecting-IP is used only when every
    forwarded hop is trusted.
    """
    peer = request.client.host if request.client else "0.0.0.0"
    networks = [ipaddress.ip_network(n, strict=False) for n in trusted_proxies]

    def trusted(value: str) -> bool:
        address = _parse(value)
        return address is not None and any(address in n for n in networks)

    if not trusted(peer):
        return str(_parse(peer) or peer)
    forwarded = ",".join(request.headers.getlist("x-forwarded-for"))
    for hop in reversed([h for h in forwarded.split(",") if h.strip()]):
        if _parse(hop) is None:
            return str(_parse(peer) or peer)
        if not trusted(hop):
            return str(_parse(hop))
    connecting = _parse(request.headers.get("cf-connecting-ip", ""))
    return str(connecting or _parse(peer) or peer)


def egress_key(ip: str) -> str:
    """IPv4 as is, IPv6 by its /64.

    A proxy_id sent by a Vahan is not used. No proxy can be assigned yet, so believing
    one would let a device leave behind every wait and block on its address.
    """
    address = _parse(ip)
    if address is not None and address.version == 6:
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address or ip)
