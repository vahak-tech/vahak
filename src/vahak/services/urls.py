from urllib.parse import urlsplit, urlunsplit

from vahak.services.psl import to_ascii

MAX_URL = 2048


def host_of(url: str) -> str:
    return to_ascii(urlsplit(url).hostname or "")


def check_url(url: str) -> str:
    """Accept an http or https endpoint and drop its fragment. ValueError otherwise."""
    url = url.strip()
    if len(url) > MAX_URL or any(c.isspace() or ord(c) < 32 for c in url):
        raise ValueError("the URL is too long or has spaces")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ValueError("only http and https URLs are allowed")
    if not parts.hostname or "@" in parts.netloc:
        raise ValueError("the URL needs a host and may not carry credentials")
    _ = parts.port  # raises ValueError when the port is not a valid number
    host_of(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))
