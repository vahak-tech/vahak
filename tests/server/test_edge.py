import pytest
from starlette.requests import Request

from vahak.api.netutil import client_ip, egress_key


def request(peer, **headers):
    return Request(
        {
            "type": "http",
            "client": (peer, 1),
            "headers": [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()],
        }
    )


@pytest.mark.parametrize(
    "peer,headers,trusted,expected",
    [
        # Forwarded headers from an untrusted socket are ignored.
        (
            "203.0.113.5",
            {"x_forwarded_for": "1.2.3.4", "cf_connecting_ip": "5.6.7.8"},
            [],
            "203.0.113.5",
        ),
        ("10.0.0.2", {"x_forwarded_for": "198.51.100.7"}, ["10.0.0.0/8"], "198.51.100.7"),
        # What the client wrote on the left is never believed.
        (
            "10.0.0.2",
            {"x_forwarded_for": "6.6.6.6, 198.51.100.7, 10.0.0.9"},
            ["10.0.0.0/8"],
            "198.51.100.7",
        ),
        ("10.0.0.2", {"x_forwarded_for": "junk"}, ["10.0.0.0/8"], "10.0.0.2"),
        ("10.0.0.2", {"cf_connecting_ip": "198.51.100.8"}, ["10.0.0.0/8"], "198.51.100.8"),
        ("10.0.0.2", {}, ["10.0.0.0/8"], "10.0.0.2"),
        ("::ffff:203.0.113.5", {}, [], "203.0.113.5"),
    ],
)
def test_client_ip(peer, headers, trusted, expected):
    assert client_ip(request(peer, **headers), trusted) == expected


def test_egress_key():
    assert egress_key("203.0.113.5") == "203.0.113.5"
    assert (
        egress_key("2001:db8:1:2:aaaa::1") == egress_key("2001:db8:1:2::9") == "2001:db8:1:2::/64"
    )
