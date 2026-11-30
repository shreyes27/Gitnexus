"""HTTP mapping for the shared Redis rate-limiter foundation."""

import ipaddress
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal

import asyncio
from fastapi import HTTPException
from fastapi.responses import JSONResponse

from gitnexus.integrations.redis_rate_limiter import (
    ConcurrencyDecision,
    ConcurrencyLease,
    ConcurrencyPolicy,
    RateLimitPolicy,
    RateLimiterUnavailable,
    RedisRateLimiter,
)


APPLICATION_RATE_LIMIT_CATEGORY = "application_rate_limited"
DASHBOARD_IP_POLICY = RateLimitPolicy("dashboard:ip", limit=60, window_seconds=60)
CONCURRENCY_LEASE_RENEW_INTERVAL_SECONDS = 30


@dataclass
class ConcurrencyLeaseStatus:
    """Whether this request still has a confirmed Redis concurrency lease."""

    guaranteed: bool = True
    reason: Literal["lease_lost", "limiter_unavailable"] | None = None


@asynccontextmanager
async def maintain_concurrency_lease(limiter, lease):
    """Renew a request-owned lease in a structured, awaited task group."""
    status = ConcurrencyLeaseStatus()

    async def renew_until_stopped():
        while True:
            await asyncio.sleep(CONCURRENCY_LEASE_RENEW_INTERVAL_SECONDS)
            try:
                renewed = await limiter.renew_concurrency(lease)
            except RateLimiterUnavailable:
                status.guaranteed = False
                status.reason = "limiter_unavailable"
                return
            if not renewed:
                status.guaranteed = False
                status.reason = "lease_lost"
                return

    renewal_task = asyncio.create_task(renew_until_stopped())
    try:
        yield status
    finally:
        renewal_task.cancel()
        try:
            await renewal_task
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise


async def enforce_rate_limit(
    limiter: RedisRateLimiter | None,
    *,
    scope: Literal["user", "ip"],
    subject: str,
    policy: RateLimitPolicy,
) -> None:
    """Fail closed with safe, structured HTTP errors."""
    if limiter is None:
        raise HTTPException(status_code=503, detail={"category": "service_unavailable"})
    try:
        decision = await limiter.check(scope=scope, subject=subject, policy=policy)
    except RateLimiterUnavailable:
        raise HTTPException(status_code=503, detail={"category": "service_unavailable"}) from None
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail={"category": APPLICATION_RATE_LIMIT_CATEGORY},
            headers={"Retry-After": str(decision.retry_after_seconds)},
        )


async def acquire_concurrency_slot(
    limiter: RedisRateLimiter | None,
    *,
    scope: Literal["user", "ip"],
    subject: str,
    policy: ConcurrencyPolicy,
) -> ConcurrencyLease:
    if limiter is None:
        raise HTTPException(status_code=503, detail={"category": "service_unavailable"})
    try:
        decision: ConcurrencyDecision = await limiter.acquire_concurrency(
            scope=scope,
            subject=subject,
            policy=policy,
        )
    except RateLimiterUnavailable:
        raise HTTPException(status_code=503, detail={"category": "service_unavailable"}) from None
    if not decision.acquired or decision.lease is None:
        raise HTTPException(
            status_code=429,
            detail={"category": APPLICATION_RATE_LIMIT_CATEGORY},
            headers={"Retry-After": str(decision.retry_after_seconds)},
        )
    return decision.lease


def _header_values(scope) -> dict[bytes, bytes]:
    return {key.lower(): value for key, value in scope.get("headers", ())}


def trusted_client_ip(scope) -> str | None:
    """Use Render's Cloudflare-generated address, never caller-controlled X-Forwarded-For."""
    headers = _header_values(scope)
    forwarded_ip = headers.get(b"cf-connecting-ip", b"").decode("ascii", errors="ignore").strip()
    cloudflare_ray = headers.get(b"cf-ray", b"").decode("ascii", errors="ignore").strip()
    app = scope.get("app")
    environment = getattr(getattr(app, "state", None), "settings", None)
    environment = getattr(environment, "environment", "development")

    # Render sets RENDER=true and (for Python services) may set
    # FORWARDED_ALLOW_IPS=*. Never derive a Render limit key from Uvicorn's
    # rewritten peer address or the caller-controlled X-Forwarded-For chain.
    on_render = os.getenv("RENDER", "").strip().lower() == "true"
    if environment == "production" or on_render:
        if not forwarded_ip or not cloudflare_ray:
            return None
        try:
            return str(ipaddress.ip_address(forwarded_ip))
        except ValueError:
            return None

    # Local/test mode uses the ASGI socket peer only. Forwarded headers are ignored.
    peer = scope.get("client")
    if not peer or not isinstance(peer[0], str):
        return None
    try:
        return str(ipaddress.ip_address(peer[0]))
    except ValueError:
        return None


class DashboardIPRateLimitMiddleware:
    """Apply a trusted-client-IP limit before FastAPI authentication dependencies."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (
            scope.get("type") != "http"
            or not path.startswith("/api/dashboard/")
            or scope.get("method", "").upper() == "OPTIONS"
        ):
            await self.app(scope, receive, send)
            return

        async def respond(status_code: int, category: str, retry_after: int | None = None):
            headers = {"Cache-Control": "no-store"}
            if retry_after is not None:
                headers["Retry-After"] = str(retry_after)
            response = JSONResponse(
                status_code=status_code,
                content={"detail": {"category": category}},
                headers=headers,
            )
            await response(scope, receive, send)

        client_ip = trusted_client_ip(scope)
        if client_ip is None:
            await respond(503, "service_unavailable")
            return
        app = scope.get("app")
        state = getattr(app, "state", None)
        limiter = getattr(state, "rate_limiter", None)
        if limiter is None:
            await respond(503, "service_unavailable")
            return
        try:
            decision = await limiter.check(scope="ip", subject=client_ip, policy=DASHBOARD_IP_POLICY)
        except RateLimiterUnavailable:
            await respond(503, "service_unavailable")
            return
        if not decision.allowed:
            await respond(429, APPLICATION_RATE_LIMIT_CATEGORY, decision.retry_after_seconds)
            return
        await self.app(scope, receive, send)
