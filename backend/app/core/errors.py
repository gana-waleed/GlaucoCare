"""One error shape for the whole API, as the contract defines it:

    {"error": {"code": "...", "message": "...", "details": [...]}, "request_id": "req_..."}
"""
import logging
import secrets

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("glaucocare")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: list | None = None, headers: dict | None = None):
        self.status, self.code, self.message, self.details, self.headers = status, code, message, details, headers


def not_found() -> ApiError:
    """Also used for objects of another organisation, so their existence is not revealed."""
    return ApiError(404, "not_found", "No such object.")


def _body(request: Request, code: str, message: str, details: list | None = None) -> dict:
    error = {"code": code, "message": message}
    if details:
        error["details"] = details
    return {"error": error, "request_id": getattr(request.state, "request_id", "req_unknown")}


def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_id(request: Request, call_next):
        request.state.request_id = "req_" + secrets.token_hex(8)
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError):
        return JSONResponse(_body(request, exc.code, exc.message, exc.details), exc.status, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        details = []
        for e in exc.errors():
            where = [str(p) for p in e["loc"] if p not in ("body", "query", "path")]
            details.append({"field": ".".join(where) or e["loc"][0], "issue": e["msg"]})
        return JSONResponse(_body(request, "validation_error", "The request is not valid.", details), 422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        codes = {401: "unauthorized", 403: "forbidden", 404: "not_found", 405: "not_found", 429: "rate_limited",
                 413: "request_too_large"}
        code = codes.get(exc.status_code, "validation_error" if exc.status_code < 500 else "internal_error")
        return JSONResponse(_body(request, code, str(exc.detail)), exc.status_code)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        # The real cause goes to the server log only; the client gets no internals.
        log.exception("unhandled error, request %s", getattr(request.state, "request_id", "?"))
        return JSONResponse(_body(request, "internal_error", "Something went wrong on the server."), 500)
