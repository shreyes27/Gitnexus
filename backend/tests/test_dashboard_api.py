from __future__ import annotations

import asyncio
from types import SimpleNamespace
import importlib
import math
from concurrent.futures import ThreadPoolExecutor
import threading

from fastapi import Depends
from fastapi.testclient import TestClient
import pytest

from gitnexus.api import dashboard
app_module = importlib.import_module("gitnexus.api.app")
from gitnexus.api.app import app
from gitnexus.integrations.firebase.errors import FirebaseIntegrationError
from gitnexus.integrations.firebase.identity import VerifiedFirebaseIdentity, _IDENTITY_ISSUER
from gitnexus.integrations.github.client import GitHubAuthenticationError, GitHubNotFoundError, GitHubRateLimitError, PageResult
from gitnexus.integrations.redis_rate_limiter import (
    ConcurrencyDecision,
    ConcurrencyLease,
    RateLimitDecision,
    RedisRateLimiter,
)


SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "strict-origin-when-cross-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
    "x-frame-options": "DENY",
}


def assert_security_headers(response, *, hsts=False):
    for name, value in SECURITY_HEADERS.items():
        assert response.headers[name] == value
    if hsts:
        assert response.headers["strict-transport-security"] == "max-age=31536000"
    else:
        assert "strict-transport-security" not in response.headers


class FakeAuth:
    def __init__(self, github_id="42"):
        self.github_id = github_id
        self.lookups = []

    def get_user(self, uid, *, app):
        self.lookups.append((uid, app.project_id))
        if uid == "firebase-user-a":
            provider = SimpleNamespace(provider_id="github.com", uid=self.github_id)
            return SimpleNamespace(provider_data=[provider])
        return SimpleNamespace(provider_data=[])


class FakeGateway:
    def __init__(self, github_id="42"):
        self.auth = FakeAuth(github_id)
        self.app = SimpleNamespace(project_id="gitnexus-test-123")
        self.initialize_calls = 0
        self.fail = None
        self.verification_calls = []

    def verify_id_token(self, token):
        self.verification_calls.append(token)
        if self.fail:
            raise self.fail
        if token == "expired-firebase-id":
            raise FirebaseIntegrationError("invalid_token", "safe")
        if token not in {"firebase-id-a", "firebase-id-b"}:
            raise FirebaseIntegrationError("invalid_token", "safe")
        uid = "firebase-user-a" if token == "firebase-id-a" else "firebase-user-b"
        return VerifiedFirebaseIdentity._from_verified_claims(uid, self.app.project_id, issuer=_IDENTITY_ISSUER)

    def initialize(self):
        self.initialize_calls += 1
        if self.fail:
            raise self.fail
        return SimpleNamespace(app=self.app, auth=self.auth)


class FakeGitHubClient:
    def __init__(self, token, *, account_id=42, fail=None):
        self.token = token
        self.account_id = account_id
        self.fail = fail
        self.repository_error = None
        self.closed = False
        self.calls = []

    def get_authenticated_user(self):
        self.calls.append(("user",))
        if self.fail:
            raise self.fail
        return {"id": self.account_id, "login": "octocat", "avatar_url": "https://avatars.example/a.png"}

    def paginate(self, endpoint, **kwargs):
        self.calls.append(("paginate", endpoint, kwargs))
        return PageResult((
            {"full_name": "octocat/public-one", "private": False, "html_url": "https://github.com/octocat/public-one", "description": "first", "default_branch": "main"},
            {"full_name": "octocat/public-two", "private": False, "html_url": "https://github.com/octocat/public-two", "description": None, "default_branch": "main"},
            {"full_name": "octocat/private-leak", "private": True, "html_url": "https://github.com/octocat/private-leak", "description": "must not appear", "default_branch": "main"},
        ), pages_fetched=1, truncated=True)

    def get_json(self, endpoint, **kwargs):
        self.calls.append(("get", endpoint))
        if self.repository_error:
            raise self.repository_error
        return {"full_name": endpoint.removeprefix("repos/")}

    def close(self):
        self.closed = True


class FakeReport:
    def to_dict(self):
        return {"tool": "repo_health_check", "repository": "octocat/public-one", "findings": []}


class FakeFirestoreRepository:
    identities = []
    repositories = {}
    reports = {}

    def __init__(self, session):
        self.session = session

    def save_repository(self, identity, owner, repository):
        self.identities.append(identity.uid)
        value = SimpleNamespace(owner=owner, repository=repository)
        self.repositories.setdefault(identity.uid, []).append(value)
        return value

    def list_repositories(self, identity, *, limit):
        self.identities.append(identity.uid)
        return tuple(self.repositories.get(identity.uid, []))

    def save_report(self, identity, report):
        self.identities.append(identity.uid)
        stored = self.reports.setdefault(identity.uid, [])
        existing = next((item for item in stored if item.report == report), None)
        if existing is not None:
            return SimpleNamespace(**{**vars(existing), "already_saved": True})
        report_id = f"report-{len(stored) + 1}"
        value = SimpleNamespace(report_id=report_id, tool=report["tool"], repository=report["repository"], created_at=None, report=report, already_saved=False)
        stored.append(value)
        return value

    def get_report(self, identity, report_id):
        self.identities.append(identity.uid)
        return next((item for item in self.reports.get(identity.uid, []) if item.report_id == report_id), None)

    def list_reports(self, identity, *, limit):
        self.identities.append(identity.uid)
        return tuple(self.reports.get(identity.uid, [])[:limit])

    def delete_report(self, identity, report_id):
        self.identities.append(identity.uid)
        stored = self.reports.get(identity.uid, [])
        for index, item in enumerate(stored):
            if item.report_id == report_id:
                stored.pop(index)
                return True
        return False


class FakeRateLimitRedis:
    """Per-test Redis simulation used only by route dependency tests."""

    def __init__(self, store):
        self.store = store
        self.closed = False
        self.failure = None
        self.fail_after = None
        self.calls = 0

    async def eval(self, script, number_of_keys, key, *args):
        self.calls += 1
        if self.failure and (self.fail_after is None or self.calls > self.fail_after):
            raise self.failure
        if "ZSCORE" in script:
            member, lease_ms = args
            now = self.store["now"]
            active = self.store["leases"].setdefault(key, {})
            for token, expiry in list(active.items()):
                if expiry <= now:
                    active.pop(token)
            if member not in active:
                return [0, 0]
            active[member] = now + lease_ms
            return [1, max(active.values()) - now]
        if "ZREMRANGEBYSCORE" in script:
            maximum, lease_ms, member = args
            now = self.store["now"]
            active = self.store["leases"].setdefault(key, {})
            for token, expiry in list(active.items()):
                if expiry <= now:
                    active.pop(token)
            if len(active) >= maximum:
                return [0, max(1, math.ceil((min(active.values()) - now) / 1000))]
            active[member] = now + lease_ms
            return [1, 0]
        if "ZREM" in script:
            member, = args
            active = self.store["leases"].setdefault(key, {})
            removed = int(member in active)
            active.pop(member, None)
            return removed

        window_ms, = args
        now = self.store["now"]
        current = self.store["windows"].get(key)
        if current and current[1] <= now:
            current = None
            self.store["windows"].pop(key, None)
        if current is None:
            count, expiry = 1, now + window_ms
        else:
            count, expiry = current[0] + 1, current[1]
        self.store["windows"][key] = (count, expiry)
        return [count, expiry - now]

    async def aclose(self):
        self.closed = True


def setup_client(monkeypatch, *, github_id="42", github_client=None):
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("GITNEXUS_ENV", raising=False)
    gateway = FakeGateway(github_id)
    clients = []

    def factory(token):
        value = github_client or FakeGitHubClient(token)
        clients.append(value)
        return value

    monkeypatch.setattr(app.state, "firebase_gateway", gateway, raising=False)
    monkeypatch.setattr(app.state, "github_client_factory", factory, raising=False)
    store = {"now": 1_000, "windows": {}, "leases": {}}
    redis_client = FakeRateLimitRedis(store)
    monkeypatch.setattr(app.state, "redis_client", redis_client, raising=False)
    monkeypatch.setattr(app.state, "rate_limiter", RedisRateLimiter(redis_client), raising=False)
    FakeFirestoreRepository.identities = []
    FakeFirestoreRepository.repositories = {}
    FakeFirestoreRepository.reports = {}
    monkeypatch.setattr(dashboard, "FirestoreRepository", FakeFirestoreRepository)
    return TestClient(app, client=("127.0.0.1", 52_000)), gateway, clients


def auth_headers(token="firebase-id-a"):
    return {"Authorization": f"Bearer {token}"}


def test_health_endpoint_stays_public_and_does_not_initialize_firebase(monkeypatch):
    client, gateway, _ = setup_client(monkeypatch)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "gitnexus-api"}
    assert response.headers.get("cache-control") != "no-store"
    assert_security_headers(response)
    assert gateway.initialize_calls == 0


def test_dashboard_report_delete_cors_preflight_allows_delete(monkeypatch):
    client, _gateway, _clients = setup_client(monkeypatch)
    response = client.options(
        "/api/dashboard/reports/report-test",
        headers={
            "Origin": "http://127.0.0.1:5173",
            "Access-Control-Request-Method": "DELETE",
            "Access-Control-Request-Headers": "authorization",
        },
    )
    assert response.status_code == 200, response.text
    assert "DELETE" in response.headers["access-control-allow-methods"]
    assert_security_headers(response)
    assert app.state.redis_client.store["windows"] == {}


def test_unhandled_dashboard_500_is_no_store_and_health_behavior_is_unchanged(monkeypatch):
    setup_client(monkeypatch)

    def raise_unhandled_error():
        raise RuntimeError("synthetic internal failure")

    app.add_api_route(
        "/api/dashboard/test-unhandled-error",
        raise_unhandled_error,
        methods=["GET"],
        dependencies=[Depends(dashboard.current_identity)],
    )
    client = TestClient(app, raise_server_exceptions=False, client=("127.0.0.1", 52_000))
    failed = client.get("/api/dashboard/test-unhandled-error", headers=auth_headers())
    assert failed.status_code == 500
    assert failed.headers["cache-control"] == "no-store"
    assert_security_headers(failed)
    assert failed.json() == {"detail": {"category": "provider_error"}}
    assert "synthetic internal failure" not in failed.text

    health = client.get("/health")
    assert health.status_code == 200
    assert health.headers.get("cache-control") != "no-store"
    assert_security_headers(health)


def test_security_headers_cover_success_validation_and_authentication_errors(monkeypatch):
    client, _gateway, _clients = setup_client(monkeypatch)
    success = client.get("/api/dashboard/session", headers=auth_headers())
    invalid = client.post("/api/dashboard/repositories", headers=auth_headers(), json={"uid": "untrusted"})
    unauthenticated = client.get("/api/dashboard/session")

    assert success.status_code == 200
    assert invalid.status_code == 422
    assert unauthenticated.status_code == 401
    for response in (success, invalid, unauthenticated):
        assert_security_headers(response)


def test_hsts_is_added_only_for_https_production_requests(monkeypatch):
    http_client, _gateway, _clients = setup_client(monkeypatch)
    # setup_client clears production mode so restore it after fixture setup.
    monkeypatch.setenv("GITNEXUS_ENV", "production")
    http_response = http_client.get("/health")
    https_client = TestClient(app, base_url="https://testserver", client=("127.0.0.1", 52_000))
    https_response = https_client.get("/health")

    assert_security_headers(http_response)
    assert_security_headers(https_response, hsts=True)


def test_dashboard_requires_verified_firebase_bearer_and_does_not_echo_token(monkeypatch):
    client, _gateway, _clients = setup_client(monkeypatch)
    missing = client.get("/api/dashboard/session")
    assert missing.status_code == 401
    assert missing.headers["cache-control"] == "no-store"
    assert missing.json() == {"detail": {"category": "unauthenticated"}}

    secret = "expired-firebase-id"
    response = client.get("/api/dashboard/session", headers=auth_headers(secret))
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"
    assert secret not in response.text
    assert response.json() == {"detail": {"category": "invalid_token"}}


@pytest.mark.parametrize("category", ["project_mismatch", "initialization_failed", "auth_service_unavailable"])
def test_firebase_configuration_and_verifier_service_failures_are_not_reported_as_expired_tokens(monkeypatch, category):
    client, gateway, _clients = setup_client(monkeypatch)
    gateway.fail = FirebaseIntegrationError(category, "safe diagnostic")

    response = client.get("/api/dashboard/session", headers=auth_headers())

    assert response.status_code == 503
    assert response.json() == {"detail": {"category": category}}


def test_verified_identity_not_caller_uid_is_used_for_dashboard_session(monkeypatch):
    client, _gateway, _clients = setup_client(monkeypatch)
    response = client.get("/api/dashboard/session", headers=auth_headers(), params={"uid": "attacker"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"authenticated": "true"}
    keys = app.state.redis_client.store["windows"]
    verified_digest = __import__("hashlib").sha256(b"firebase-user-a").hexdigest()
    attacker_digest = __import__("hashlib").sha256(b"attacker").hexdigest()
    assert any(f":user:session:{verified_digest}" in key for key in keys)
    assert all(attacker_digest not in key for key in keys)


def test_client_ip_limit_runs_before_firebase_verification(monkeypatch):
    client, gateway, _clients = setup_client(monkeypatch)
    first_sixty = [
        client.get("/api/dashboard/session", headers=auth_headers("invalid-firebase-token"))
        for _ in range(60)
    ]
    assert all(response.status_code == 401 for response in first_sixty)
    assert len(gateway.verification_calls) == 60

    blocked_before_auth = client.get("/api/dashboard/session", headers=auth_headers("invalid-firebase-token"))
    assert blocked_before_auth.status_code == 429
    assert blocked_before_auth.json() == {"detail": {"category": "application_rate_limited"}}
    assert blocked_before_auth.headers["retry-after"].isdigit()
    assert len(gateway.verification_calls) == 60


def test_github_operation_user_limit_and_uid_isolation(monkeypatch):
    client, _gateway, clients = setup_client(monkeypatch)
    responses = [
        client.post(
            "/api/dashboard/github/account",
            headers={**auth_headers(), "Origin": "http://127.0.0.1:5173"},
            json={"github_access_token": "synthetic-oauth-token"},
        )
        for _ in range(11)
    ]
    assert all(response.status_code == 200 for response in responses[:10])
    limited = responses[10]
    assert limited.status_code == 429
    assert limited.json() == {"detail": {"category": "application_rate_limited"}}
    assert limited.headers["retry-after"].isdigit()
    assert limited.headers["cache-control"] == "no-store"
    assert_security_headers(limited)
    assert limited.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"
    assert "retry-after" in limited.headers["access-control-expose-headers"].lower()
    assert len(clients) == 10

    # A different verified Firebase UID has an independent user bucket.
    other_user = client.post(
        "/api/dashboard/github/account",
        headers=auth_headers("firebase-id-b"),
        json={"github_access_token": "synthetic-oauth-token"},
    )
    assert other_user.status_code == 403


@pytest.mark.parametrize("fail_after", [None, 1], ids=["pre-auth-ip-check", "post-auth-user-check"])
def test_limiter_redis_outage_is_safe_503_with_cors_and_no_store(monkeypatch, fail_after):
    client, gateway, _clients = setup_client(monkeypatch)
    redis_client = app.state.redis_client
    redis_client.failure = RuntimeError("redis://test-secret@private-host")
    redis_client.fail_after = fail_after

    response = client.get(
        "/api/dashboard/session",
        headers={**auth_headers(), "Origin": "http://127.0.0.1:5173"},
    )

    assert response.status_code == 503
    assert response.json() == {"detail": {"category": "service_unavailable"}}
    assert response.headers["cache-control"] == "no-store"
    assert_security_headers(response)
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"
    assert "test-secret" not in response.text
    assert "private-host" not in response.text
    assert len(gateway.verification_calls) == (0 if fail_after is None else 1)


def test_analysis_concurrency_is_two_per_uid_and_released_after_completion(monkeypatch):
    setup_client(monkeypatch)
    entered = threading.Event()
    release = threading.Event()
    guard = threading.Lock()
    entered_count = 0

    def blocking_service(_analysis_request, _source):
        nonlocal entered_count
        with guard:
            entered_count += 1
            if entered_count == 2:
                entered.set()
        if not release.wait(timeout=8):
            raise RuntimeError("synthetic test wait timed out")
        return FakeReport()

    monkeypatch.setattr(dashboard, "repo_health_check", blocking_service)
    request_body = {
        "owner": "octocat",
        "repository": "public-one",
        "github_access_token": "synthetic-oauth-token",
        "parameters": {"activity_window_days": 30},
    }
    clients = [TestClient(app, client=("127.0.0.1", 52_000)) for _ in range(3)]
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(clients[0].post, "/api/dashboard/analyze/repo_health_check", headers=auth_headers(), json=request_body)
            second = pool.submit(clients[1].post, "/api/dashboard/analyze/repo_health_check", headers=auth_headers(), json=request_body)
            assert entered.wait(timeout=5)
            blocked = clients[2].post("/api/dashboard/analyze/repo_health_check", headers=auth_headers(), json=request_body)
            assert blocked.status_code == 429
            assert blocked.json() == {"detail": {"category": "application_rate_limited"}}
            assert blocked.headers["retry-after"] == "180"
            release.set()
            assert first.result(timeout=8).status_code == 200
            assert second.result(timeout=8).status_code == 200
        after_release = clients[2].post("/api/dashboard/analyze/repo_health_check", headers=auth_headers(), json=request_body)
        assert after_release.status_code == 200
    finally:
        release.set()
        for client in clients:
            client.close()


def test_analysis_concurrency_slot_releases_when_service_raises(monkeypatch):
    client, _gateway, _clients = setup_client(monkeypatch)
    calls = 0

    def fail_once(_analysis_request, _source):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("synthetic analysis failure")
        return FakeReport()

    monkeypatch.setattr(dashboard, "repo_health_check", fail_once)
    body = {
        "owner": "octocat", "repository": "public-one",
        "github_access_token": "synthetic-oauth-token",
        "parameters": {"activity_window_days": 30},
    }
    failed = client.post("/api/dashboard/analyze/repo_health_check", headers=auth_headers(), json=body)
    recovered = client.post("/api/dashboard/analyze/repo_health_check", headers=auth_headers(), json=body)
    assert failed.status_code == 502
    assert recovered.status_code == 200


def test_analysis_dependency_awaits_renewal_shutdown_before_releasing_lease(monkeypatch):
    from gitnexus.api import rate_limit

    events = []

    class LifecycleLimiter:
        def __init__(self):
            self.renewal_started = asyncio.Event()
            self.renewal_stopped = asyncio.Event()

        async def check(self, **_kwargs):
            return RateLimitDecision(True, 5, 4, 0)

        async def acquire_concurrency(self, **_kwargs):
            return ConcurrencyDecision(True, 0, ConcurrencyLease("test-key", "owner", 180))

        async def renew_concurrency(self, _lease):
            self.renewal_started.set()
            try:
                await asyncio.sleep(30)
                return True
            finally:
                events.append("renewal-stopped")
                self.renewal_stopped.set()

        async def release_concurrency(self, _lease):
            assert self.renewal_stopped.is_set()
            events.append("lease-released")

    async def run():
        monkeypatch.setattr(rate_limit, "CONCURRENCY_LEASE_RENEW_INTERVAL_SECONDS", 0.001)
        limiter = LifecycleLimiter()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(rate_limiter=limiter)))
        identity = VerifiedFirebaseIdentity._from_verified_claims(
            "firebase-user-a", "gitnexus-test-123", issuer=_IDENTITY_ISSUER
        )
        dependency = dashboard._analysis_identity(request, identity)
        assert await anext(dependency) is identity
        await limiter.renewal_started.wait()
        await dependency.aclose()
        assert events == ["renewal-stopped", "lease-released"]

    asyncio.run(run())


def test_github_token_must_match_verified_firebase_link_and_is_closed_on_mismatch(monkeypatch):
    wrong_account = FakeGitHubClient("gho_never-return-this", account_id=999)
    client, _gateway, clients = setup_client(monkeypatch, github_client=wrong_account)
    response = client.post(
        "/api/dashboard/github/account",
        headers=auth_headers(),
        json={"github_access_token": "gho_never-return-this"},
    )
    assert response.status_code == 403
    assert "gho_never-return-this" not in response.text
    assert wrong_account.closed is True
    assert clients == [wrong_account]


def test_github_account_and_public_repository_picker_use_shared_client_safely(monkeypatch):
    client, _gateway, clients = setup_client(monkeypatch)
    account = client.post("/api/dashboard/github/account", headers=auth_headers(), json={"github_access_token": "synthetic-oauth-token"})
    assert account.status_code == 200
    assert account.json() == {"login": "octocat", "avatar_url": "https://avatars.example/a.png"}
    assert clients[-1].closed is True

    repos = client.post("/api/dashboard/repositories", headers=auth_headers(), json={"github_access_token": "synthetic-oauth-token"})
    assert repos.status_code == 200
    payload = repos.json()
    assert [item["full_name"] for item in payload["repositories"]] == ["octocat/public-one", "octocat/public-two"]
    assert payload["truncated"] is True
    assert payload["pages_fetched"] == 1
    endpoint = next(call[1] for call in clients[-1].calls if call[0] == "paginate")
    assert endpoint == "users/octocat/repos"
    assert clients[-1].closed is True


def test_analysis_uses_existing_contract_adapter_and_service_and_closes_client(monkeypatch):
    client, _gateway, clients = setup_client(monkeypatch)
    captured = {}

    def fake_service(analysis_request, source):
        captured["request"] = analysis_request
        captured["source"] = source
        return FakeReport()

    monkeypatch.setattr(dashboard, "repo_health_check", fake_service)
    response = client.post(
        "/api/dashboard/analyze/repo_health_check",
        headers=auth_headers(),
        json={
            "owner": "octocat", "repository": "public-one",
            "github_access_token": "synthetic-oauth-token",
            "parameters": {"activity_window_days": 30},
        },
    )
    assert response.status_code == 200
    assert response.json()["tool"] == "repo_health_check"
    assert captured["request"].activity_window_days == 30
    assert type(captured["source"]).__name__ == "GitHubRepositoryHealthSource"
    assert captured["source"]._client is clients[0]
    assert clients[0].closed is True


def test_analysis_response_redacts_exact_github_token_from_upstream_text(monkeypatch):
    secret = "synthetic-github-oauth-token"
    client, _gateway, _clients = setup_client(monkeypatch)
    monkeypatch.setattr(
        dashboard,
        "repo_health_check",
        lambda _request, _source: type("Report", (), {"to_dict": lambda self: {
            "tool": "repo_health_check", "repository": "octocat/public-one",
            "evidence": [{"value": f"provider text accidentally echoed {secret}"}],
        }})(),
    )
    response = client.post(
        "/api/dashboard/analyze/repo_health_check",
        headers=auth_headers(),
        json={"owner": "octocat", "repository": "public-one", "github_access_token": secret},
    )
    assert response.status_code == 200
    assert secret not in response.text
    assert "[REDACTED]" in response.text


@pytest.mark.parametrize(
    ("tool", "parameters", "adapter_name"),
    [
        ("repo_health_check", {"activity_window_days": 30}, "GitHubRepositoryHealthSource"),
        ("duplicate_issue_detector", {"similarity_threshold": 0.7}, "GitHubDuplicateIssueSource"),
        ("commit_impact_analyzer", {"commit_sha": "a" * 40}, "GitHubCommitImpactSource"),
        ("ci_failure_diagnoser", {"max_runs": 2}, "GitHubCIFailureSource"),
        ("pr_review_analyzer", {"pull_number": 9}, "GitHubPRReviewSource"),
        ("contribution_analyzer", {"since": "2025-01-01T00:00:00Z", "until": "2025-02-01T00:00:00Z"}, "GitHubContributionSource"),
    ],
)
def test_all_six_dashboard_analysis_routes_delegate_to_existing_services(monkeypatch, tool, parameters, adapter_name):
    client, _gateway, clients = setup_client(monkeypatch)
    captured = {}

    def fake_service(analysis_request, source):
        captured["request"] = analysis_request
        captured["source"] = source
        return type("Report", (), {"to_dict": lambda self: {"tool": tool, "repository": "octocat/public-one"}})()

    monkeypatch.setattr(dashboard, tool, fake_service)
    response = client.post(
        f"/api/dashboard/analyze/{tool}",
        headers=auth_headers(),
        json={"owner": "octocat", "repository": "public-one", "github_access_token": "ephemeral-token", "parameters": parameters},
    )
    assert response.status_code == 200
    assert response.json()["tool"] == tool
    assert type(captured["source"]).__name__ == adapter_name
    assert captured["source"]._client is clients[0]
    if tool == "contribution_analyzer":
        assert captured["request"].since.tzinfo is not None
        assert captured["request"].until.tzinfo is not None
    assert clients[0].closed is True


def test_invalid_analysis_parameters_fail_before_github_client_creation(monkeypatch):
    client, _gateway, clients = setup_client(monkeypatch)
    response = client.post(
        "/api/dashboard/analyze/repo_health_check",
        headers=auth_headers(),
        json={"owner": "octocat", "repository": "public-one", "github_access_token": "synthetic", "parameters": {"unexpected": "secret"}},
    )
    assert response.status_code == 422
    assert response.json() == {"detail": {"category": "invalid_input"}}
    assert clients == []


def test_malformed_body_and_uid_substitution_are_safely_rejected(monkeypatch):
    client, _gateway, _clients = setup_client(monkeypatch)
    secret = "gho_synthetic_token_secret"
    response = client.post(
        "/api/dashboard/repositories",
        headers=auth_headers(),
        json={"github_access_token": secret, "uid": "someone-else"},
    )
    assert response.status_code == 422
    assert secret not in response.text
    assert "someone-else" not in response.text


def test_malformed_repository_path_is_rejected_before_github_access(monkeypatch):
    client, _gateway, clients = setup_client(monkeypatch)
    response = client.post(
        "/api/dashboard/repositories/saved",
        headers=auth_headers(),
        json={"owner": "../other", "repository": "repo", "github_access_token": "synthetic"},
    )
    assert response.status_code == 422
    assert response.json() == {"detail": {"category": "invalid_input"}}
    assert clients == []


def test_inaccessible_repository_is_reported_without_persisting_selection(monkeypatch):
    fake = FakeGitHubClient("synthetic-oauth-token")
    fake.repository_error = GitHubNotFoundError("private repository response must not leak", status_code=404)
    client, _gateway, clients = setup_client(monkeypatch, github_client=fake)
    response = client.post(
        "/api/dashboard/repositories/saved",
        headers=auth_headers(),
        json={"owner": "octocat", "repository": "not-visible", "github_access_token": "synthetic-oauth-token"},
    )
    assert response.status_code == 404
    assert response.json() == {"detail": {"category": "not_found"}}
    assert "private repository response must not leak" not in response.text
    assert FakeFirestoreRepository.identities == []
    assert clients == [fake] and fake.closed is True


def test_oversized_dashboard_request_is_rejected_before_json_validation(monkeypatch):
    client, _gateway, clients = setup_client(monkeypatch)
    response = client.post(
        "/api/dashboard/repositories",
        headers={**auth_headers(), "Content-Type": "application/json"},
        content=b"{" + (b" " * (1_048_577)) + b"}",
    )
    assert response.status_code == 413
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": {"category": "invalid_input"}}
    assert clients == []


def test_saved_repository_and_report_operations_receive_verified_uid_only(monkeypatch):
    client, _gateway, _clients = setup_client(monkeypatch)
    saved_repo = client.post(
        "/api/dashboard/repositories/saved",
        headers=auth_headers(),
        json={"owner": "octocat", "repository": "public-one", "github_access_token": "synthetic-oauth-token"},
    )
    assert saved_repo.status_code == 200
    assert FakeFirestoreRepository.identities[-1] == "firebase-user-a"

    saved_report = client.post(
        "/api/dashboard/reports",
        headers=auth_headers(),
        json={"report": {"tool": "repo_health_check", "repository": "octocat/public-one", "findings": []}},
    )
    assert saved_report.status_code == 200
    report_id = saved_report.json()["report_id"]
    duplicate_report = client.post(
        "/api/dashboard/reports",
        headers=auth_headers(),
        json={"report": {"tool": "repo_health_check", "repository": "octocat/public-one", "findings": []}},
    )
    assert duplicate_report.status_code == 200
    assert duplicate_report.json()["report_id"] == report_id
    assert duplicate_report.json()["already_saved"] is True
    assert FakeFirestoreRepository.identities[-1] == "firebase-user-a"
    assert client.delete(f"/api/dashboard/reports/{report_id}").status_code == 401
    assert client.get(f"/api/dashboard/reports/{report_id}", headers=auth_headers("firebase-id-b")).status_code == 404
    other_user_delete = client.delete(f"/api/dashboard/reports/{report_id}", headers=auth_headers("firebase-id-b"))
    assert other_user_delete.status_code == 404
    assert other_user_delete.json() == {"detail": {"category": "not_found"}}
    deleted = client.delete(f"/api/dashboard/reports/{report_id}", headers=auth_headers())
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True}
    assert client.get(f"/api/dashboard/reports/{report_id}", headers=auth_headers()).status_code == 404


def test_provider_rate_limit_maps_to_safe_category_without_raw_error(monkeypatch):
    failure = GitHubRateLimitError("sensitive upstream detail", retry_after_seconds=60, status_code=429)
    fake = FakeGitHubClient("synthetic-oauth-token", fail=failure)
    client, _gateway, _clients = setup_client(monkeypatch, github_client=fake)
    response = client.post("/api/dashboard/github/account", headers=auth_headers(), json={"github_access_token": "synthetic-oauth-token"})
    assert response.status_code == 429
    assert response.json() == {"detail": {"category": "rate_limited"}}
    assert response.headers["retry-after"] == "60"
    assert "sensitive upstream detail" not in response.text
    assert "synthetic-oauth-token" not in response.text
    assert fake.closed is True


def test_revoked_github_authorization_maps_to_safe_reconnect_category(monkeypatch):
    failure = GitHubAuthenticationError("sensitive token/provider response", status_code=401)
    fake = FakeGitHubClient("synthetic-oauth-token", fail=failure)
    client, _gateway, _clients = setup_client(monkeypatch, github_client=fake)
    response = client.post(
        "/api/dashboard/github/account",
        headers=auth_headers(),
        json={"github_access_token": "synthetic-oauth-token"},
    )
    assert response.status_code == 401
    assert response.json() == {"detail": {"category": "github_authorization_failed"}}
    assert "sensitive token/provider response" not in response.text
    assert "synthetic-oauth-token" not in response.text
    assert fake.closed is True
