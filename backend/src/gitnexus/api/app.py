"""FastAPI application and Layer 11 protected dashboard API."""

import os
import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse

from gitnexus.config.settings import get_settings
from gitnexus.integrations.firebase.admin import FirebaseAdminGateway
from gitnexus.integrations.github.client import GitHubClient
from gitnexus.api.dashboard import router as dashboard_router
from gitnexus.api.rate_limit import DashboardIPRateLimitMiddleware
from gitnexus.integrations.redis_rate_limiter import RedisRateLimiter, create_redis_client


SECURITY_RESPONSE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "X-Frame-Options": "DENY",
}


def _security_headers(scope) -> dict[str, str]:
    headers = dict(SECURITY_RESPONSE_HEADERS)
    production = (
        os.getenv("RENDER", "").lower() == "true"
        or os.getenv("GITNEXUS_ENV", "").lower() == "production"
    )
    if production and scope.get("scheme") == "https":
        headers["Strict-Transport-Security"] = "max-age=31536000"
    return headers


class SecurityHeadersMiddleware:
    """Apply baseline security headers without changing CORS or cache semantics."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers = _security_headers(scope)

        async def send_with_headers(message):
            if message.get("type") == "http.response.start":
                existing = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() not in {name.lower().encode("ascii") for name in headers}
                ]
                existing.extend(
                    (name.lower().encode("ascii"), value.encode("ascii"))
                    for name, value in headers.items()
                )
                message = {**message, "headers": existing}
            await send(message)

        await self.app(scope, receive, send_with_headers)


class DashboardRequestSizeLimit:
    """Bound dashboard request bodies without logging or retaining them."""

    MAX_BODY_BYTES = 1_048_576

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or not scope.get("path", "").startswith("/api/dashboard/"):
            await self.app(scope, receive, send)
            return

        async def no_store_send(message):
            if message.get("type") == "http.response.start":
                headers = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() != b"cache-control"
                ]
                headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        buffered = []
        total = 0
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                return
            if message.get("type") != "http.request":
                continue
            chunk = message.get("body", b"")
            total += len(chunk)
            if total > self.MAX_BODY_BYTES:
                payload = json.dumps({"detail": {"category": "invalid_input"}}).encode("utf-8")
                await no_store_send({"type": "http.response.start", "status": 413, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode("ascii"))]})
                await no_store_send({"type": "http.response.body", "body": payload})
                return
            buffered.append(message)
            if not message.get("more_body", False):
                break

        messages = iter(buffered)

        async def replay_receive():
            try:
                return next(messages)
            except StopIteration:
                return {"type": "http.request", "body": b"", "more_body": False}

        await self.app(scope, replay_receive, no_store_send)

@asynccontextmanager
async def lifespan(application: FastAPI):
    """Create the optional shared limiter client at startup and close it at shutdown."""
    redis_client = None
    application.state.redis_client = None
    application.state.rate_limiter = None
    redis_url = os.getenv("REDIS_URL")
    if redis_url:
        try:
            redis_client = create_redis_client(redis_url)
            application.state.redis_client = redis_client
            application.state.rate_limiter = RedisRateLimiter(redis_client)
        except Exception:
            # Keep startup safe; a future limiter check fails closed through the API adapter.
            application.state.redis_client = None
            application.state.rate_limiter = None
    try:
        yield
    finally:
        if redis_client is not None:
            try:
                await redis_client.aclose()
            except Exception:
                pass


settings = get_settings()
app = FastAPI(title="GitNexus API", version="0.1.0", lifespan=lifespan)
app.state.settings = settings
app.state.firebase_gateway = FirebaseAdminGateway()
app.state.github_client_factory = lambda token: GitHubClient(token=token)

configured_origins = os.getenv("GITNEXUS_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
app.add_middleware(DashboardRequestSizeLimit)
app.add_middleware(DashboardIPRateLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in configured_origins.split(",") if origin.strip()],
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=["Retry-After"],
)
app.add_middleware(SecurityHeadersMiddleware)


@app.get("/health", tags=["health"])
async def health() -> dict[str, str]:
    """Report that the local HTTP process is responding."""
    return {"status": "ok", "service": "gitnexus-api"}


app.include_router(dashboard_router)


@app.exception_handler(RequestValidationError)
async def safe_validation_error(_request: Request, _error: RequestValidationError) -> JSONResponse:
    """Do not echo rejected request values, which could contain credentials."""
    return JSONResponse(status_code=422, content={"detail": {"category": "invalid_input"}})


@app.exception_handler(Exception)
async def safe_unhandled_error(request: Request, _error: Exception):
    """Add no-store to dashboard 500s generated by outer ServerErrorMiddleware."""
    if request.url.path.startswith("/api/dashboard/"):
        headers = _security_headers(request.scope)
        headers["Cache-Control"] = "no-store"
        return JSONResponse(
            status_code=500,
            content={"detail": {"category": "provider_error"}},
            headers=headers,
        )
    return PlainTextResponse(
        "Internal Server Error",
        status_code=500,
        headers=_security_headers(request.scope),
    )
