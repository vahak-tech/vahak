"""Request ids, the JSON body cap and the dashboard security headers."""

import logging
import uuid

from vahak.api.errors import ApiError, error_response
from vahak_protocol.errors import ErrorCode

log = logging.getLogger("vahak")
MAX_BODY = 1_000_000
# Only the bundle upload takes a larger body: an archive of up to 20 MB.
MAX_UPLOAD = 21_000_000

SECURITY_HEADERS = [
    (
        b"content-security-policy",
        b"default-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; "
        b"form-action 'self'; frame-ancestors 'none'",
    ),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
]


class _BodyTooLarge(BaseException):
    pass


def _content_length(headers: list[tuple[bytes, bytes]]) -> int | None:
    for name, value in headers:
        if name.lower() == b"content-length":
            try:
                parsed = int(value.decode("ascii").strip())
                return parsed if parsed >= 0 else None
            except (UnicodeDecodeError, ValueError):
                return None
    return None


class EdgeMiddleware:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request_id = uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        started = False

        async def send_with_headers(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = list(message.get("headers", []))
                headers += SECURITY_HEADERS + [(b"x-request-id", request_id.encode())]
                if scope["path"].startswith(("/api/", "/v1/")):
                    if not any(k.lower() == b"cache-control" for k, _ in headers):
                        headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        upload = scope["method"] == "POST" and scope["path"] == "/api/bundles"
        limit = MAX_UPLOAD if upload else MAX_BODY
        declared = _content_length(scope.get("headers", []))
        if declared is not None and declared > limit:
            too_large = ApiError(ErrorCode.payload_too_large, "The request body is too large.")
            return await error_response(too_large)(scope, receive, send_with_headers)

        size = 0

        async def bounded_receive():
            nonlocal size
            message = await receive()
            if message["type"] == "http.request":
                size += len(message.get("body", b""))
                if size > limit:
                    raise _BodyTooLarge()
            return message

        try:
            await self.app(scope, bounded_receive, send_with_headers)
        except _BodyTooLarge:
            if started:
                return
            too_large = ApiError(ErrorCode.payload_too_large, "The request body is too large.")
            await error_response(too_large)(scope, receive, send_with_headers)
        except Exception:
            # The id traces a failure without logging what was sent.
            log.exception("request %s failed", request_id)
            if started:
                raise
            internal = ApiError(ErrorCode.internal, "Something went wrong on the server.")
            await error_response(internal)(scope, receive, send_with_headers)
