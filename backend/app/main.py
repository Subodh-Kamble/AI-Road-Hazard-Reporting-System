"""FastAPI application factory and ASGI entrypoint."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.exceptions import UnhandledExceptionMiddleware, register_exception_handlers
from app.core.logging import RequestIDMiddleware, configure_logging
from app.services.severity_service import validate_priority_rules


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.LOG_LEVEL)
    validate_priority_rules(resolved_settings)

    # Keep Starlette debug=False so unhandled errors never expose stack traces.
    application = FastAPI(
        title=resolved_settings.APP_NAME,
        version=resolved_settings.APP_VERSION,
        debug=False,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )

    register_exception_handlers(application)

    # Middleware order (added inside-out): UnhandledException -> CORS -> RequestID (outermost).
    application.add_middleware(UnhandledExceptionMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.add_middleware(RequestIDMiddleware)

    application.include_router(api_v1_router, prefix=resolved_settings.API_V1_PREFIX)
    if settings is not None:
        application.dependency_overrides[get_settings] = lambda: resolved_settings
    return application


app = create_app()
