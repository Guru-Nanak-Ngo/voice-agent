"""Response envelope + error rendering, mirroring backend/docs/README.md."""

import re
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from voice_agent.ids import ulid

STATUS_MESSAGES = {
    401: "Unauthenticated.",
    403: "You do not have permission to perform this action.",
    404: "Resource not found.",
    405: "Method not allowed.",
    409: "Conflict.",
    422: "The given data was invalid.",
    429: "Too many requests. Please slow down.",
    500: "Server error.",
}

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def envelope(
    data: Any = None,
    message: str = "OK",
    *,
    success: bool = True,
    meta: dict | None = None,
    errors: dict | None = None,
) -> dict:
    return {"success": success, "message": message, "data": data, "meta": meta or {}, "errors": errors}


def ok(data: Any = None, message: str = "OK", status: int = 200) -> JSONResponse:
    return JSONResponse(envelope(data, message), status_code=status)


def error(status: int, message: str | None = None, errors: dict | None = None) -> JSONResponse:
    return JSONResponse(
        envelope(None, message or STATUS_MESSAGES.get(status, "Error."), success=False, errors=errors),
        status_code=status,
    )


class ApiError(Exception):
    def __init__(self, status: int, message: str | None = None, errors: dict | None = None):
        self.status, self.message, self.errors = status, message, errors


def _validation_errors(exc: RequestValidationError) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for err in exc.errors():
        loc = [str(p) for p in err["loc"] if p not in ("body", "query", "path")]
        out.setdefault(".".join(loc) or "body", []).append(err["msg"].removeprefix("Value error, "))
    return out


def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_id(request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if _REQUEST_ID_RE.match(incoming) else ulid()
        request.state.request_id = rid
        response = await call_next(request)
        response.headers["X-Request-Id"] = rid
        return response

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return error(exc.status, exc.message, exc.errors)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        return error(422, errors=_validation_errors(exc))

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException):
        msg = STATUS_MESSAGES.get(exc.status_code) if exc.detail in (None, "", "Not Found") else str(exc.detail)
        return error(exc.status_code, msg)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception):
        return error(500)
