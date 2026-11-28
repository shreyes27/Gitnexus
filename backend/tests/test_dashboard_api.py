from __future__ import annotations

from types import SimpleNamespace

from fastapi import Depends
from fastapi.testclient import TestClient
import pytest

from gitnexus.api import dashboard
from gitnexus.api.app import app
from gitnexus.integrations.firebase.errors import FirebaseIntegrationError
from gitnexus.integrations.firebase.identity import VerifiedFirebaseIdentity, _IDENTITY_ISSUER
from gitnexus.integrations.github.client import GitHubAuthenticationError, GitHubNotFoundError, GitHubRateLimitError, PageResult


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

    def verify_id_token(self, token):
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


def setup_client(monkeypatch, *, github_id="42", github_client=None):
    gateway = FakeGateway(github_id)
    clients = []

    def factory(token):
        value = github_client or FakeGitHubClient(token)
        clients.append(value)
        return value

    monkeypatch.setattr(app.state, "firebase_gateway", gateway, raising=False)
    monkeypatch.setattr(app.state, "github_client_factory", factory, raising=False)
    FakeFirestoreRepository.identities = []
    FakeFirestoreRepository.repositories = {}
    FakeFirestoreRepository.reports = {}
    monkeypatch.setattr(dashboard, "FirestoreRepository", FakeFirestoreRepository)
    return TestClient(app), gateway, clients


def auth_headers(token="firebase-id-a"):
    return {"Authorization": f"Bearer {token}"}


def test_health_endpoint_stays_public_and_does_not_initialize_firebase(monkeypatch):
    client, gateway, _ = setup_client(monkeypatch)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "gitnexus-api"}
    assert response.headers.get("cache-control") != "no-store"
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
    client = TestClient(app, raise_server_exceptions=False)
    failed = client.get("/api/dashboard/test-unhandled-error", headers=auth_headers())
    assert failed.status_code == 500
    assert failed.headers["cache-control"] == "no-store"
    assert failed.json() == {"detail": {"category": "provider_error"}}
    assert "synthetic internal failure" not in failed.text

    health = client.get("/health")
    assert health.status_code == 200
    assert health.headers.get("cache-control") != "no-store"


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
