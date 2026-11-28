"""Registrable domains from a Public Suffix List snapshot (MPL 2.0), with no network call."""

import ipaddress
from functools import lru_cache
from pathlib import Path

SNAPSHOT = Path(__file__).parent / "data" / "public_suffix_list.dat"


def to_ascii(host: str) -> str:
    """Lower case, no trailing dot, internationalised labels in punycode."""
    host = host.strip().rstrip(".").lower()
    if host.isascii():
        return host
    return host.encode("idna").decode("ascii")


@lru_cache(maxsize=1)
def _rules() -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    exact, wildcard, exception = set(), set(), set()
    for line in SNAPSHOT.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if not parts or parts[0].startswith("//"):
            continue
        rule, target = parts[0], exact
        if rule.startswith("!"):
            rule, target = rule[1:], exception
        elif rule.startswith("*."):
            rule, target = rule[2:], wildcard
        try:
            target.add(to_ascii(rule))
        except UnicodeError:
            continue
    return frozenset(exact), frozenset(wildcard), frozenset(exception)


def registrable_domain(host: str) -> str:
    """The public suffix plus one label. An unknown suffix falls back to the host."""
    try:
        ipaddress.ip_address(host.strip("[]"))
        return host
    except ValueError:
        pass
    exact, wildcard, exception = _rules()
    labels = host.split(".")
    # Longest candidate first, so the longest matching rule wins.
    for start in range(len(labels)):
        candidate = ".".join(labels[start:])
        if candidate in exception:
            suffix_start = start + 1
        elif candidate in exact:
            suffix_start = start
        elif ".".join(labels[start + 1 :]) in wildcard:
            suffix_start = start
        else:
            continue
        return ".".join(labels[suffix_start - 1 :]) if suffix_start > 0 else host
    return host
