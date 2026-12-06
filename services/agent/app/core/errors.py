"""One error envelope for every failure: {"code", "message", "request_id"} (contracts/conventions.md)."""
import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

log = logging.getLogger("errors")

_CODES = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
          409: "conflict", 422: "validation_error", 429: "rate_limited", 503: "unavailable"}


def _envelope(request: Request, status: int, message: str, code: str | None = None) -> JSONResponse:
    rid = getattr(request.state, "request_id", "")
    return JSONResponse(status_code=status,
                        content={"code": code or _CODES.get(status, "error"), "message": message, "request_id": rid},
                        headers={"X-Request-ID": rid})


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        resp = _envelope(request, exc.status_code, str(exc.detail))
        if exc.headers:
            resp.headers.update(exc.headers)
        return resp

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", []))
        return _envelope(request, 422, f"{where}: {first.get('msg', 'invalid input')}")

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("unhandled error")
        return _envelope(request, 500, "internal error", "internal_error")
