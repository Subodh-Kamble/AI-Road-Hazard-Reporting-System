"""Application error hierarchy and FastAPI exception handlers."""

import logging
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.logging import request_id_ctx

logger = logging.getLogger("app.exceptions")

_STATUS_TO_CODE: dict[int, str] = {
    status.HTTP_400_BAD_REQUEST: "BAD_REQUEST",
    status.HTTP_401_UNAUTHORIZED: "UNAUTHORIZED",
    status.HTTP_403_FORBIDDEN: "FORBIDDEN",
    status.HTTP_404_NOT_FOUND: "NOT_FOUND",
    status.HTTP_405_METHOD_NOT_ALLOWED: "METHOD_NOT_ALLOWED",
    status.HTTP_409_CONFLICT: "CONFLICT",
    status.HTTP_413_CONTENT_TOO_LARGE: "FILE_TOO_LARGE",
    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: "UNSUPPORTED_TYPE",
    status.HTTP_422_UNPROCESSABLE_CONTENT: "VALIDATION_ERROR",
    status.HTTP_429_TOO_MANY_REQUESTS: "RATE_LIMIT_EXCEEDED",
    status.HTTP_503_SERVICE_UNAVAILABLE: "SERVICE_UNAVAILABLE",
}


class AppError(Exception):
    """Base application exception rendered in the standard API error envelope."""

    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_code: str = "INTERNAL_SERVER_ERROR"
    default_message: str = "An unexpected error occurred."

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: Any = None,
    ) -> None:
        self.message = message or self.default_message
        self.code = code or self.default_code
        if status_code is not None:
            self.status_code = status_code
        self.details = details
        super().__init__(self.message)


class NotFoundError(AppError):
    """Raised when a requested resource cannot be found."""

    status_code = status.HTTP_404_NOT_FOUND
    default_code = "NOT_FOUND"
    default_message = "Resource not found."


class ConflictError(AppError):
    """Raised when a request conflicts with existing state."""

    status_code = status.HTTP_409_CONFLICT
    default_code = "CONFLICT"
    default_message = "Resource conflict."


class InvalidTransitionError(ConflictError):
    """Raised when a report status transition is not allowed."""

    default_code = "INVALID_TRANSITION"
    default_message = "Invalid status transition."


class ForbiddenError(AppError):
    """Raised when the caller lacks permission for an action."""

    status_code = status.HTTP_403_FORBIDDEN
    default_code = "FORBIDDEN"
    default_message = "You do not have permission to perform this action."


class UnauthorizedError(AppError):
    """Raised when authentication is missing or invalid."""

    status_code = status.HTTP_401_UNAUTHORIZED
    default_code = "UNAUTHORIZED"
    default_message = "Authentication required."


class ValidationError(AppError):
    """Raised when domain or request validation fails."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    default_code = "VALIDATION_ERROR"
    default_message = "Validation failed."


class ServiceUnavailableError(AppError):
    """Raised when a required downstream dependency is unavailable."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_code = "SERVICE_UNAVAILABLE"
    default_message = "Service temporarily unavailable."


class RateLimitError(AppError):
    """Raised when a caller exceeds an endpoint rate limit."""

    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    default_code = "RATE_LIMIT_EXCEEDED"
    default_message = "Too many requests. Please try again later."


class FileTooLargeError(AppError):
    """Raised when an uploaded file exceeds the maximum allowed byte limit."""

    status_code = status.HTTP_413_CONTENT_TOO_LARGE
    default_code = "FILE_TOO_LARGE"
    default_message = "Uploaded file exceeds maximum allowed size."


class UnsupportedMediaTypeError(AppError):
    """Raised when an uploaded file's decoded content type is not supported."""

    status_code = status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
    default_code = "UNSUPPORTED_TYPE"
    default_message = "Unsupported image format. Only JPEG, PNG, and WebP are accepted."


class InvalidImageError(ValidationError):
    """Raised when an uploaded image is empty, corrupt, animated, or exceeds pixel limits."""

    default_code = "INVALID_IMAGE"
    default_message = "Invalid image file."


class ImageTooSmallError(ValidationError):
    """Raised when an uploaded image does not meet minimum dimensions."""

    default_code = "IMAGE_TOO_SMALL"
    default_message = "Image dimensions must be at least 320x320 pixels."


class InvalidStorageKeyError(ValidationError, ValueError):
    """Raised when a storage key fails path-traversal or format validation."""

    default_code = "INVALID_STORAGE_KEY"
    default_message = "Invalid storage key."


def _get_request_id(request: Request) -> str:
    """Resolve the current request ID from request state or contextvar."""
    return getattr(request.state, "request_id", None) or request_id_ctx.get()


def error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    request: Request,
    details: Any = None,
) -> JSONResponse:
    """Build a JSONResponse matching the standard error envelope."""
    request_id = _get_request_id(request)
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": details,
                "request_id": request_id,
            }
        },
        headers={"X-Request-ID": request_id},
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Register global exception handlers for consistent error responses."""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        logger.warning(
            "Application error code=%s status=%s",
            exc.code,
            exc.status_code,
        )
        return error_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            request=request,
            details=exc.details,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        sanitized_details = [
            {
                "loc": [str(part) for part in err.get("loc", ())],
                "msg": str(err.get("msg", "Invalid value")),
                "type": str(err.get("type", "value_error")),
            }
            for err in exc.errors()
        ]
        logger.warning("Request validation error count=%d", len(sanitized_details))
        return error_response(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            request=request,
            details=sanitized_details,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        code = _STATUS_TO_CODE.get(exc.status_code, "HTTP_ERROR")
        message = str(exc.detail) if exc.detail else "Request failed."
        if exc.status_code == status.HTTP_404_NOT_FOUND and message == "Not Found":
            message = "Resource not found."
        return error_response(
            status_code=exc.status_code,
            code=code,
            message=message,
            request=request,
            details=None,
        )

    @app.exception_handler(Exception)
    async def handle_unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
        # Log only the exception class name to avoid leaking SQL, connection strings, or traces.
        logger.error("Unhandled exception type=%s", type(exc).__name__)
        return error_response(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code="INTERNAL_SERVER_ERROR",
            message="An unexpected internal error occurred.",
            request=request,
            details=None,
        )


class UnhandledExceptionMiddleware:
    """Catch unhandled exceptions inside CORS/RequestID middlewares without leaking traces."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def tracked_send(message: dict[str, Any]) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        except Exception as exc:
            logger.error("Unhandled exception type=%s", type(exc).__name__)
            if not response_started:
                request = Request(scope)
                response = error_response(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    code="INTERNAL_SERVER_ERROR",
                    message="An unexpected internal error occurred.",
                    request=request,
                    details=None,
                )
                await response(scope, receive, send)
