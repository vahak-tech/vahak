"""Every failure uses the same body, and no body ever echoes what was sent."""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from vahak_protocol.errors import HTTP_STATUS, ErrorCode

log = logging.getLogger("vahak")


class ApiError(Exception):
    """``code`` is a protocol ErrorCode, or a dashboard-only code with ``status`` given."""

    def __init__(
        self,
        code: ErrorCode | str,
        message: str,
        *,
        status: int | None = None,
        details: dict | None = None,
        retry_after_s: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code.value if isinstance(code, ErrorCode) else code
        self.status = status or HTTP_STATUS[ErrorCode(self.code)]
        self.message = message
        self.details = details or {}
        self.retry_after_s = retry_after_s


def not_found() -> ApiError:
    # Also used for another device's or org's object, so ids cannot be probed.
    return ApiError(ErrorCode.not_found, "Not found.")


def too_many(retry_after_s: int) -> ApiError:
    return ApiError(ErrorCode.rate_limited, "Too many requests.", retry_after_s=retry_after_s)


def error_response(error: ApiError) -> JSONResponse:
    headers = {}
    if error.retry_after_s is not None:
        headers["Retry-After"] = str(error.retry_after_s)
    body = {"error": {"code": error.code, "message": error.message, "details": error.details}}
    return JSONResponse(body, status_code=error.status, headers=headers)


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, error: ApiError):
        return error_response(error)

    @app.exception_handler(RequestValidationError)
    async def _validation(_request: Request, error: RequestValidationError):
        # Only where and why. "input" could hold a password or a pairing code.
        fields = [
            {"field": ".".join(str(p) for p in e["loc"]), "problem": e["msg"]}
            for e in error.errors()
        ]
        return error_response(
            ApiError(
                ErrorCode.invalid_request, "The request is not valid.", details={"fields": fields}
            )
        )

    @app.exception_handler(HTTPException)
    async def _http(_request: Request, error: HTTPException):
        code = ErrorCode.not_found if error.status_code == 404 else ErrorCode.invalid_request
        return error_response(ApiError(code, str(error.detail), status=error.status_code))
