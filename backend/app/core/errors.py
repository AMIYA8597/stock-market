import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.structured_logging import request_id_var
from app.schemas.errors import ErrorCode, ErrorDetail, ErrorResponse

logger = logging.getLogger(__name__)


def _active_request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None) or request_id_var.get() or None


def _error_code_for_status(status_code: int) -> ErrorCode:
    mapping = {
        400: ErrorCode.VALIDATION_ERROR,
        401: ErrorCode.UNAUTHORIZED,
        403: ErrorCode.FORBIDDEN,
        404: ErrorCode.RESOURCE_NOT_FOUND,
        409: ErrorCode.ALREADY_EXISTS,
        429: ErrorCode.RATE_LIMIT_EXCEEDED,
    }
    return mapping.get(status_code, ErrorCode.INTERNAL_SERVER_ERROR)


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    details = []
    for error in exc.errors():
        location = error.get("loc") or []
        field = (
            ".".join(
                str(part) for part in location if part not in {"body", "query", "path", "header"}
            )
            or None
        )
        details.append(
            ErrorDetail(
                field=field,
                message=str(error.get("msg", "Invalid value"))[:256],
                code=str(error.get("type", "invalid_request")).upper(),
            )
        )

    req_id = _active_request_id(request)
    payload = ErrorResponse.create(
        code=ErrorCode.VALIDATION_ERROR,
        message="Validation failed. Please check your input.",
        details=details,
        request_id=req_id,
    ).model_dump(mode="json")
    headers = {"X-Request-ID": req_id} if req_id else None
    return JSONResponse(status_code=422, content=payload, headers=headers)


async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    req_id = _active_request_id(request)
    headers = dict(exc.headers or {})
    if req_id:
        headers.setdefault("X-Request-ID", req_id)
    if isinstance(exc.detail, dict) and {"success", "error", "request_id"}.issubset(
        exc.detail.keys()
    ):
        return JSONResponse(status_code=exc.status_code, content=exc.detail, headers=headers or None)

    code = _error_code_for_status(exc.status_code)
    message = exc.detail if isinstance(exc.detail, str) else "Request failed."
    payload = ErrorResponse.create(
        code=code, message=message, request_id=req_id
    ).model_dump(mode="json")
    return JSONResponse(status_code=exc.status_code, content=payload, headers=headers or None)


async def generic_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    req_id = _active_request_id(request)
    logger.error(
        "Unhandled exception on %s %s [req:%s]: %s",
        request.method,
        request.url.path,
        req_id or "-",
        exc,
        exc_info=True,
    )
    payload = ErrorResponse.create(
        code=ErrorCode.INTERNAL_SERVER_ERROR,
        message="An internal server error occurred.",
        request_id=req_id,
    ).model_dump(mode="json")
    headers = {"X-Request-ID": req_id} if req_id else None
    return JSONResponse(status_code=500, content=payload, headers=headers)


def register_exception_handlers(app: FastAPI):
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(HTTPException, http_exception_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(Exception, generic_exception_handler)
