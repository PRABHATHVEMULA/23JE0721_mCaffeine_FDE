"""FastAPI application entrypoint, middleware, and global friendly error handling."""

from __future__ import annotations

import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from fastapi.templating import Jinja2Templates

from app.api_routes import router as api_router
from app.config import generate_request_id
from app.logging_config import logger
from app.seed import init_db_and_seed
from app.web_routes import router as web_router

templates = Jinja2Templates(directory="app/templates")


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info("Starting PEP Brands Purchase Order Portal")
    init_db_and_seed()
    yield
    logger.info("Shutting down PEP Brands Purchase Order Portal")


def create_app() -> FastAPI:
    app = FastAPI(
        title="PEP Brands Purchase Order Portal",
        description="Internal Purchase Order extraction, validation, and approval workflow for mCaffeine & HYPHEN.",
        version="1.0.0",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def request_logging_middleware(request: Request, call_next):
        req_id = generate_request_id()
        request.state.request_id = req_id
        start = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - start) * 1000
        logger.info(
            "req_id=%s method=%s path=%s status=%d duration_ms=%.1f",
            req_id,
            request.method,
            request.url.path,
            response.status_code,
            elapsed_ms,
        )
        response.headers["X-Request-ID"] = req_id
        return response

    @app.exception_handler(Exception)
    async def friendly_unhandled_exception_handler(request: Request, exc: Exception):
        req_id = getattr(request.state, "request_id", "unknown")
        logger.exception("Unhandled error req_id=%s path=%s: %s", req_id, request.url.path, exc)
        if request.url.path.startswith("/api/") or "application/json" in request.headers.get("accept", ""):
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content={
                    "detail": "An unexpected internal error occurred. Please try again or contact support.",
                    "request_id": req_id,
                },
            )
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                "status_code": 500,
                "title": "Something went wrong",
                "message": "An unexpected error occurred while processing your request. No data was lost.",
                "request_id": req_id,
            },
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    @app.exception_handler(HTTPException)
    async def friendly_http_exception_handler(request: Request, exc: HTTPException):
        if request.url.path.startswith("/api/") or "application/json" in request.headers.get("accept", ""):
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            from fastapi.responses import RedirectResponse

            return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
        detail = exc.detail if isinstance(exc.detail, str) else exc.detail.get("message", "Request error")
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                "status_code": exc.status_code,
                "title": f"Error {exc.status_code}",
                "message": detail,
                "request_id": getattr(request.state, "request_id", "n/a"),
            },
            status_code=exc.status_code,
        )

    app.include_router(api_router)
    app.include_router(web_router)
    return app


app = create_app()
