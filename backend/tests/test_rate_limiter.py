from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from redis.asyncio import Redis

from gitnexus.api import app as app_module
from gitnexus.api import dashboard as dashboard_module
from gitnexus.api import rate_limit as rate_limit_module
from gitnexus.api.rate_limit import enforce_rate_limit
from gitnexus.api.rate_limit import maintain_concurrency_lease
from gitnexus.integrations.redis_rate_limiter import (
    ConcurrencyPolicy,
    RateLimitPolicy,
    RateLimiterUnavailable,
    RedisRateLimiter,
    create_redis_client,
)


POLICY = RateLimitPolicy(name="test:policy", limit=2, window_seconds=10)


class FakeRedisServer:
    """Shared, deterministic Redis simulation; not a real Redis/Lua integration test."""

    def __init__(self):
        self.now_ms = 1_000
        self.values = {}
        self.zsets = {}
        self.key_expiries = {}

    def advance(self, milliseconds):
        self.now_ms += milliseconds


class FakeRedisClient:
    def __init__(self, server, failure=None):
        self.server = server
        self.failure = failure
        self.closed = False
        self.calls = []

    async def eval(self, script, number_of_keys, key, *args):
        assert number_of_keys == 1
        self.calls.append(key)
        if self.failure:
            raise self.failure
        if "ZSCORE" in script:
            member, lease_ms = args
            active = self.server.zsets.setdefault(key, {})
            for token, expiry in list(active.items()):
                if expiry <= self.server.now_ms:
                    active.pop(token)
            if member not in active:
                return [0, 0]
            active[member] = self.server.now_ms + lease_ms
            latest_expiry = max(active.values())
            self.server.key_expiries[key] = latest_expiry
            return [1, latest_expiry - self.server.now_ms]
        if "ZREMRANGEBYSCORE" in script:
            maximum, lease_ms, member = args
            active = self.server.zsets.setdefault(key, {})
            for token, expiry in list(active.items()):
                if expiry <= self.server.now_ms:
                    active.pop(token)
            if len(active) >= maximum:
                retry_ms = min(active.values()) - self.server.now_ms
                return [0, max(1, (retry_ms + 999) // 1000)]
            active[member] = self.server.now_ms + lease_ms
            self.server.key_expiries[key] = max(active.values())
            return [1, 0]
        if "ZREM" in script:
            (member,) = args
            active = self.server.zsets.setdefault(key, {})
            removed = int(member in active)
            active.pop(member, None)
            return removed

        assert "redis.call('INCR'" in script
        assert "redis.call('PEXPIRE'" in script
        (window_ms,) = args
        current = self.server.values.get(key)
        if current and current[1] <= self.server.now_ms:
            current = None
            self.server.values.pop(key, None)
        if current is None:
            count, expires_at = 1, self.server.now_ms + window_ms
        else:
            count, expires_at = current[0] + 1, current[1]
        self.server.values[key] = (count, expires_at)
        return [count, expires_at - self.server.now_ms]

    async def aclose(self):
        self.closed = True


def test_atomic_count_and_expiring_fixed_window():
    async def run():
        server = FakeRedisServer()
        limiter = RedisRateLimiter(FakeRedisClient(server))
        first, second = await asyncio.gather(*[
            limiter.check(scope="user", subject="uid-a", policy=POLICY)
            for _ in range(2)
        ])
        assert first.allowed and second.allowed
        third = await limiter.check(scope="user", subject="uid-a", policy=POLICY)
        assert not third.allowed
        server.advance(10_000)
        after_expiry = await limiter.check(scope="user", subject="uid-a", policy=POLICY)
        assert after_expiry.allowed and after_expiry.remaining == 1

    asyncio.run(run())


def test_limit_reached_returns_numeric_retry_after():
    async def run():
        server = FakeRedisServer()
        limiter = RedisRateLimiter(FakeRedisClient(server))
        await limiter.check(scope="ip", subject="192.0.2.10", policy=POLICY)
        await limiter.check(scope="ip", subject="192.0.2.10", policy=POLICY)
        server.advance(1_500)
        decision = await limiter.check(scope="ip", subject="192.0.2.10", policy=POLICY)
        assert decision.allowed is False
        assert decision.retry_after_seconds == 9

    asyncio.run(run())


def test_user_and_ip_scopes_and_subjects_have_independent_keys():
    async def run():
        client = FakeRedisClient(FakeRedisServer())
        limiter = RedisRateLimiter(client)
        await limiter.check(scope="user", subject="same-subject", policy=POLICY)
        await limiter.check(scope="ip", subject="same-subject", policy=POLICY)
        await limiter.check(scope="user", subject="another-user", policy=POLICY)
        assert len(set(client.calls)) == 3
        assert all("same-subject" not in key for key in client.calls)

    asyncio.run(run())


def test_invalid_policy_and_unbounded_subject_are_rejected_before_redis():
    with pytest.raises(ValueError):
        RateLimitPolicy(name="bad policy", limit=1, window_seconds=1)

    async def run():
        client = FakeRedisClient(FakeRedisServer())
        limiter = RedisRateLimiter(client)
        with pytest.raises(ValueError):
            await limiter.check(scope="user", subject="x" * 513, policy=POLICY)
        assert client.calls == []

    asyncio.run(run())


def test_dashboard_route_policies_match_the_audited_starting_limits():
    assert rate_limit_module.DASHBOARD_IP_POLICY.limit == 60
    assert rate_limit_module.DASHBOARD_IP_POLICY.window_seconds == 60
    assert (dashboard_module._SESSION_LIMIT.limit, dashboard_module._SESSION_LIMIT.window_seconds) == (60, 60)
    assert (dashboard_module._GITHUB_OPERATION_LIMIT.limit, dashboard_module._GITHUB_OPERATION_LIMIT.window_seconds) == (10, 60)
    assert (dashboard_module._READ_LIMIT.limit, dashboard_module._READ_LIMIT.window_seconds) == (60, 60)
    assert (dashboard_module._WRITE_LIMIT.limit, dashboard_module._WRITE_LIMIT.window_seconds) == (10, 60)
    assert (dashboard_module._ANALYSIS_MINUTE_LIMIT.limit, dashboard_module._ANALYSIS_MINUTE_LIMIT.window_seconds) == (5, 60)
    assert (dashboard_module._ANALYSIS_HOUR_LIMIT.limit, dashboard_module._ANALYSIS_HOUR_LIMIT.window_seconds) == (30, 3_600)
    assert dashboard_module._ANALYSIS_CONCURRENCY.limit == 2
    assert 120 < dashboard_module._ANALYSIS_CONCURRENCY.lease_seconds <= 600


def test_concurrency_is_shared_per_user_and_slots_are_released():
    async def run():
        server = FakeRedisServer()
        limiter = RedisRateLimiter(FakeRedisClient(server))
        policy = ConcurrencyPolicy("analysis", limit=2, lease_seconds=30)
        first, second = await asyncio.gather(*[
            limiter.acquire_concurrency(scope="user", subject="uid-a", policy=policy)
            for _ in range(2)
        ])
        assert first.acquired and second.acquired
        blocked = await limiter.acquire_concurrency(scope="user", subject="uid-a", policy=policy)
        assert not blocked.acquired and blocked.retry_after_seconds == 30
        other_user = await limiter.acquire_concurrency(scope="user", subject="uid-b", policy=policy)
        assert other_user.acquired

        await limiter.release_concurrency(first.lease)
        replacement = await limiter.acquire_concurrency(scope="user", subject="uid-a", policy=policy)
        assert replacement.acquired

    asyncio.run(run())


def test_concurrency_lease_expiry_recovers_abandoned_slots():
    async def run():
        server = FakeRedisServer()
        limiter = RedisRateLimiter(FakeRedisClient(server))
        policy = ConcurrencyPolicy("analysis", limit=1, lease_seconds=5)
        first = await limiter.acquire_concurrency(scope="user", subject="uid-a", policy=policy)
        assert first.acquired
        blocked = await limiter.acquire_concurrency(scope="user", subject="uid-a", policy=policy)
        assert not blocked.acquired
        server.advance(5_000)
        recovered = await limiter.acquire_concurrency(scope="user", subject="uid-a", policy=policy)
        assert recovered.acquired

    asyncio.run(run())


def test_concurrency_lease_renewal_extends_only_its_member_with_configured_duration():
    async def run():
        server = FakeRedisServer()
        limiter = RedisRateLimiter(FakeRedisClient(server))
        policy = ConcurrencyPolicy("analysis", limit=2, lease_seconds=10)
        acquired = await limiter.acquire_concurrency(scope="user", subject="uid-a", policy=policy)
        assert acquired.lease is not None
        server.advance(9_000)

        assert await limiter.renew_concurrency(acquired.lease) is True
        expected_expiry = server.now_ms + policy.lease_seconds * 1000
        assert server.zsets[acquired.lease.key][acquired.lease.member] == expected_expiry
        assert server.key_expiries[acquired.lease.key] == expected_expiry

    asyncio.run(run())


@pytest.mark.parametrize("expired", [False, True], ids=["missing", "expired"])
def test_concurrency_lease_renewal_does_not_recreate_missing_or_expired_member(expired):
    async def run():
        server = FakeRedisServer()
        limiter = RedisRateLimiter(FakeRedisClient(server))
        policy = ConcurrencyPolicy("analysis", limit=1, lease_seconds=5)
        acquired = await limiter.acquire_concurrency(scope="user", subject="uid-a", policy=policy)
        assert acquired.lease is not None
        if expired:
            server.advance(5_000)
        else:
            server.zsets[acquired.lease.key].pop(acquired.lease.member)

        assert await limiter.renew_concurrency(acquired.lease) is False
        assert acquired.lease.member not in server.zsets[acquired.lease.key]

    asyncio.run(run())


def test_concurrency_lease_renewal_preserves_other_members_and_latest_key_expiry():
    async def run():
        server = FakeRedisServer()
        limiter = RedisRateLimiter(FakeRedisClient(server))
        policy = ConcurrencyPolicy("analysis", limit=2, lease_seconds=10)
        first = await limiter.acquire_concurrency(scope="user", subject="uid-a", policy=policy)
        second = await limiter.acquire_concurrency(scope="user", subject="uid-a", policy=policy)
        assert first.lease is not None and second.lease is not None
        other_expiry = server.now_ms + 12_000
        server.zsets[first.lease.key][second.lease.member] = other_expiry

        assert await limiter.renew_concurrency(first.lease) is True
        assert server.zsets[first.lease.key][second.lease.member] == other_expiry
        assert server.key_expiries[first.lease.key] == other_expiry

    asyncio.run(run())


def test_concurrency_lease_renewal_errors_are_not_reported_as_success():
    async def run():
        server = FakeRedisServer()
        limiter = RedisRateLimiter(FakeRedisClient(server, failure=RuntimeError("offline")))
        policy = ConcurrencyPolicy("analysis", limit=1, lease_seconds=10)
        acquired = await RedisRateLimiter(FakeRedisClient(server)).acquire_concurrency(
            scope="user", subject="uid-a", policy=policy
        )
        with pytest.raises(RateLimiterUnavailable):
            await limiter.renew_concurrency(acquired.lease)

    asyncio.run(run())


def test_request_scoped_renewal_task_is_stopped_and_awaited(monkeypatch):
    class SlowRenewal:
        def __init__(self):
            self.finished = asyncio.Event()

        async def renew_concurrency(self, _lease):
            try:
                await asyncio.sleep(1)
                return True
            finally:
                self.finished.set()

    async def run():
        monkeypatch.setattr(rate_limit_module, "CONCURRENCY_LEASE_RENEW_INTERVAL_SECONDS", 0.001)
        limiter = SlowRenewal()
        lease = SimpleNamespace()
        async with maintain_concurrency_lease(limiter, lease):
            await asyncio.sleep(0.02)
        assert limiter.finished.is_set()

    asyncio.run(run())


def test_request_cancellation_awaits_renewal_cleanup_and_is_not_swallowed(monkeypatch):
    class SlowRenewal:
        def __init__(self):
            self.started = asyncio.Event()
            self.finished = asyncio.Event()

        async def renew_concurrency(self, _lease):
            self.started.set()
            try:
                await asyncio.sleep(1)
                return True
            finally:
                self.finished.set()

    async def run():
        monkeypatch.setattr(rate_limit_module, "CONCURRENCY_LEASE_RENEW_INTERVAL_SECONDS", 0.001)
        limiter = SlowRenewal()

        async def request_scope():
            async with maintain_concurrency_lease(limiter, SimpleNamespace()):
                await limiter.started.wait()
                await asyncio.Event().wait()

        request = asyncio.create_task(request_scope())
        await limiter.started.wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert limiter.finished.is_set()

    asyncio.run(run())


def test_request_scoped_renewal_marks_limiter_failure_as_unprotected(monkeypatch):
    class UnavailableRenewal:
        async def renew_concurrency(self, _lease):
            raise RateLimiterUnavailable("safe")

    async def run():
        monkeypatch.setattr(rate_limit_module, "CONCURRENCY_LEASE_RENEW_INTERVAL_SECONDS", 0.001)
        async with maintain_concurrency_lease(UnavailableRenewal(), SimpleNamespace()) as status:
            await asyncio.sleep(0.01)
            assert status.guaranteed is False
            assert status.reason == "limiter_unavailable"

    asyncio.run(run())


def test_async_redis_client_uses_bounded_pool_and_timeouts_without_connecting():
    client = create_redis_client("redis://127.0.0.1:6379")
    try:
        assert isinstance(client, Redis)
        assert client.connection_pool.max_connections == 20
        options = client.connection_pool.connection_kwargs
        assert options["socket_connect_timeout"] == 1.0
        assert options["socket_timeout"] == 1.0
        assert options["retry_on_timeout"] is False
        assert options["health_check_interval"] == 15
    finally:
        asyncio.run(client.aclose())


def test_two_fastapi_instances_share_redis_limiter_state(monkeypatch):
    server = FakeRedisServer()
    clients = []

    def client_factory(_url):
        client = FakeRedisClient(server)
        clients.append(client)
        return client

    monkeypatch.setattr(app_module, "create_redis_client", client_factory)
    monkeypatch.setenv("REDIS_URL", "redis://test.invalid")

    def build_app():
        instance = FastAPI(lifespan=app_module.lifespan)

        @instance.post("/test-limit")
        async def test_limit():
            await enforce_rate_limit(
                instance.state.rate_limiter,
                scope="user",
                subject="shared-user",
                policy=POLICY,
            )
            return {"ok": True}

        return instance

    first, second = build_app(), build_app()
    assert clients == []
    with TestClient(first) as first_client, TestClient(second) as second_client:
        assert first_client.post("/test-limit").status_code == 200
        assert first_client.post("/test-limit").status_code == 200
        limited = second_client.post("/test-limit")
        assert limited.status_code == 429
        assert limited.headers["retry-after"] == "10"
        assert limited.json() == {"detail": {"category": "application_rate_limited"}}
    assert len(clients) == 2
    assert all(client.closed for client in clients)


def test_redis_unavailable_returns_safe_503_and_health_stays_available(monkeypatch):
    server = FakeRedisServer()

    def client_factory(_url):
        return FakeRedisClient(server, failure=RuntimeError("redis://user:secret@host"))

    monkeypatch.setattr(app_module, "create_redis_client", client_factory)
    monkeypatch.setenv("REDIS_URL", "redis://test.invalid")
    instance = FastAPI(lifespan=app_module.lifespan)

    @instance.get("/health")
    async def health():
        return {"status": "ok"}

    @instance.get("/test-limit")
    async def test_limit():
        await enforce_rate_limit(
            instance.state.rate_limiter,
            scope="ip",
            subject="192.0.2.10",
            policy=POLICY,
        )
        return {"ok": True}

    with TestClient(instance) as client:
        health_response = client.get("/health")
        unavailable = client.get("/test-limit")
    assert health_response.status_code == 200
    assert unavailable.status_code == 503
    assert unavailable.json() == {"detail": {"category": "service_unavailable"}}
    assert "secret" not in unavailable.text
    assert "test.invalid" not in unavailable.text


def test_missing_redis_configuration_fails_closed_on_check(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    app_instance = FastAPI(lifespan=app_module.lifespan)

    @app_instance.get("/test-limit")
    async def test_limit():
        await enforce_rate_limit(
            app_instance.state.rate_limiter,
            scope="user",
            subject="uid-a",
            policy=POLICY,
        )
        return {"ok": True}

    with TestClient(app_instance) as client:
        response = client.get("/test-limit")
    assert response.status_code == 503
    assert response.json() == {"detail": {"category": "service_unavailable"}}


def test_trusted_proxy_ip_ignores_x_forwarded_for_and_returns_cors_retry_after(monkeypatch):
    from fastapi.middleware.cors import CORSMiddleware

    server = FakeRedisServer()
    clients = []
    monkeypatch.setattr(app_module, "create_redis_client", lambda _url: clients.append(FakeRedisClient(server)) or clients[-1])
    monkeypatch.setenv("REDIS_URL", "redis://test.invalid")
    monkeypatch.setattr(rate_limit_module, "DASHBOARD_IP_POLICY", RateLimitPolicy("dashboard:ip-test", 1, 60))
    instance = FastAPI(lifespan=app_module.lifespan)
    instance.state.settings = type("Settings", (), {"environment": "production"})()
    instance.add_middleware(rate_limit_module.DashboardIPRateLimitMiddleware)
    instance.add_middleware(
        CORSMiddleware,
        allow_origins=["https://frontend.example"],
        allow_methods=["GET", "OPTIONS"],
        allow_headers=["Authorization"],
        expose_headers=["Retry-After"],
    )

    @instance.get("/api/dashboard/probe")
    async def probe():
        return {"ok": True}

    headers = {
        "Origin": "https://frontend.example",
        "X-Forwarded-For": "198.51.100.99",
        "CF-Connecting-IP": "203.0.113.21",
        "CF-Ray": "test-ray-id",
    }
    with TestClient(instance) as client:
        first = client.get("/api/dashboard/probe", headers=headers)
        limited = client.get("/api/dashboard/probe", headers=headers)
    assert first.status_code == 200
    assert limited.status_code == 429
    assert limited.json() == {"detail": {"category": "application_rate_limited"}}
    assert limited.headers["retry-after"] == "60"
    assert limited.headers["cache-control"] == "no-store"
    assert limited.headers["access-control-allow-origin"] == "https://frontend.example"
    assert "retry-after" in limited.headers["access-control-expose-headers"].lower()
    trusted_digest = __import__("hashlib").sha256(b"203.0.113.21").hexdigest()
    spoofed_digest = __import__("hashlib").sha256(b"198.51.100.99").hexdigest()
    assert f":{trusted_digest}" in clients[0].calls[0]
    assert all(spoofed_digest not in key for key in clients[0].calls)


def test_render_missing_or_invalid_trusted_ip_fails_closed_without_using_xff(monkeypatch):
    server = FakeRedisServer()
    clients = []
    monkeypatch.setattr(app_module, "create_redis_client", lambda _url: clients.append(FakeRedisClient(server)) or clients[-1])
    monkeypatch.setenv("REDIS_URL", "redis://test.invalid")
    monkeypatch.setenv("RENDER", "true")
    instance = FastAPI(lifespan=app_module.lifespan)
    instance.state.settings = type("Settings", (), {"environment": "development"})()
    instance.add_middleware(rate_limit_module.DashboardIPRateLimitMiddleware)

    @instance.get("/api/dashboard/probe")
    async def probe():
        return {"ok": True}

    with TestClient(instance) as client:
        missing = client.get("/api/dashboard/probe", headers={"X-Forwarded-For": "203.0.113.8"})
        malformed = client.get(
            "/api/dashboard/probe",
            headers={"CF-Ray": "test-ray", "CF-Connecting-IP": "attacker-provided-value"},
        )
    assert missing.status_code == malformed.status_code == 503
    assert missing.json() == malformed.json() == {"detail": {"category": "service_unavailable"}}
    assert clients[0].calls == []


@pytest.mark.parametrize("app", [None, object()], ids=["missing-app", "missing-state"])
def test_dashboard_ip_middleware_returns_safe_503_when_app_or_state_is_missing(monkeypatch, app):
    from gitnexus.api.rate_limit import DashboardIPRateLimitMiddleware

    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("GITNEXUS_ENV", raising=False)
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/dashboard/probe",
        "raw_path": b"/api/dashboard/probe",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 4321),
        "server": ("testserver", 80),
    }
    if app is not None:
        scope["app"] = app

    async def run():
        events = []

        async def unused_downstream(*_args):
            pytest.fail("downstream should not run without app state/rate limiter")

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(event):
            events.append(event)

        middleware = DashboardIPRateLimitMiddleware(unused_downstream)
        await middleware(scope, receive, send)
        return events

    events = asyncio.run(run())
    response_start = next(event for event in events if event["type"] == "http.response.start")
    response_body = next(event for event in events if event["type"] == "http.response.body")
    headers = {key.decode().lower(): value.decode() for key, value in response_start["headers"]}
    assert response_start["status"] == 503
    assert headers["cache-control"] == "no-store"
    assert response_body["body"] == b'{"detail":{"category":"service_unavailable"}}'


def test_dashboard_ip_preflight_is_skipped():
    from gitnexus.api.rate_limit import DashboardIPRateLimitMiddleware

    async def run():
        server = FakeRedisServer()
        client = FakeRedisClient(server)
        limiter = RedisRateLimiter(client)
        app = FastAPI()
        app.state.settings = type("Settings", (), {"environment": "development"})()
        app.state.rate_limiter = limiter
        app.add_middleware(DashboardIPRateLimitMiddleware)

        @app.options("/api/dashboard/probe")
        async def preflight():
            return {"ok": True}

        with TestClient(app, client=("127.0.0.1", 4321)) as http:
            response = http.options("/api/dashboard/probe")
        assert response.status_code == 200
        assert client.calls == []

    asyncio.run(run())
