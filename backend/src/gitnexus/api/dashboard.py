"""Authenticated, bounded dashboard endpoints; analysis remains in core services."""

from __future__ import annotations

from dataclasses import fields
from datetime import datetime
from typing import Any, AsyncIterator, Callable

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from gitnexus.core.contracts.ci_failure import CIFailureRequest
from gitnexus.core.contracts.commit_impact import CommitImpactRequest
from gitnexus.core.contracts.contribution import ContributionRequest
from gitnexus.core.contracts.duplicate_issues import DuplicateIssueRequest
from gitnexus.core.contracts.errors import RepositoryDataError
from gitnexus.core.contracts.pr_review import PRReviewRequest
from gitnexus.core.contracts.repo_health import RepoHealthRequest
from gitnexus.core.services.ci_failure_diagnoser import ci_failure_diagnoser
from gitnexus.core.services.commit_impact_analyzer import commit_impact_analyzer
from gitnexus.core.services.contribution_analyzer import contribution_analyzer
from gitnexus.core.services.duplicate_issue_detector import duplicate_issue_detector
from gitnexus.core.services.pr_review_analyzer import pr_review_analyzer
from gitnexus.core.services.repo_health_check import repo_health_check
from gitnexus.integrations.firebase.admin import FirebaseAdminGateway
from gitnexus.integrations.firebase.errors import FirebaseIntegrationError
from gitnexus.integrations.firebase.firestore_repository import FirestoreRepository
from gitnexus.integrations.firebase.identity import VerifiedFirebaseIdentity
from gitnexus.integrations.github.ci_failure_source import GitHubCIFailureSource
from gitnexus.integrations.github.client import GitHubClient, GitHubClientError, GitHubRateLimitError
from gitnexus.integrations.github.commit_impact_source import GitHubCommitImpactSource
from gitnexus.integrations.github.contribution_source import GitHubContributionSource
from gitnexus.integrations.github.dashboard_source import GitHubDashboardSource
from gitnexus.integrations.github.duplicate_issue_source import GitHubDuplicateIssueSource
from gitnexus.integrations.github.pr_review_source import GitHubPRReviewSource
from gitnexus.integrations.github.repository_health_source import GitHubRepositoryHealthSource
from gitnexus.integrations.redis_rate_limiter import (
    ConcurrencyPolicy,
    RateLimitPolicy,
    RateLimiterUnavailable,
)
from gitnexus.api.rate_limit import (
    acquire_concurrency_slot,
    enforce_rate_limit,
    maintain_concurrency_lease,
)


router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])

_SESSION_LIMIT = RateLimitPolicy("session", 60, 60)
_GITHUB_OPERATION_LIMIT = RateLimitPolicy("github", 10, 60)
_READ_LIMIT = RateLimitPolicy("report-read", 60, 60)
_WRITE_LIMIT = RateLimitPolicy("report-write", 10, 60)
_ANALYSIS_MINUTE_LIMIT = RateLimitPolicy("analysis-minute", 5, 60)
_ANALYSIS_HOUR_LIMIT = RateLimitPolicy("analysis-hour", 30, 3_600)
_ANALYSIS_CONCURRENCY = ConcurrencyPolicy("analysis", limit=2, lease_seconds=180)


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class GitHubBody(StrictBody):
    github_access_token: StrictStr = Field(min_length=1, max_length=8192)


class AnalyzeBody(GitHubBody):
    owner: StrictStr
    repository: StrictStr
    parameters: dict[str, Any] = Field(default_factory=dict)


class SaveRepositoryBody(GitHubBody):
    owner: StrictStr
    repository: StrictStr


class SaveReportBody(StrictBody):
    report: dict[str, Any]


_ANALYZERS: dict[str, tuple[type, str, type]] = {
    "repo_health_check": (RepoHealthRequest, "repo_health_check", GitHubRepositoryHealthSource),
    "duplicate_issue_detector": (DuplicateIssueRequest, "duplicate_issue_detector", GitHubDuplicateIssueSource),
    "commit_impact_analyzer": (CommitImpactRequest, "commit_impact_analyzer", GitHubCommitImpactSource),
    "ci_failure_diagnoser": (CIFailureRequest, "ci_failure_diagnoser", GitHubCIFailureSource),
    "pr_review_analyzer": (PRReviewRequest, "pr_review_analyzer", GitHubPRReviewSource),
    "contribution_analyzer": (ContributionRequest, "contribution_analyzer", GitHubContributionSource),
}


def _safe_http_error(category: str) -> HTTPException:
    status = {
        "unauthenticated": 401,
        "invalid_token": 401,
        "github_authorization_failed": 401,
        "auth_service_unavailable": 503,
        "dependency_missing": 503,
        "dependency_unavailable": 503,
        "invalid_configuration": 503,
        "initialization_failed": 503,
        "project_mismatch": 503,
        "permission_denied": 403,
        "not_found": 404,
        "rate_limited": 429,
        "application_rate_limited": 429,
        "timeout": 504,
        "provider_error": 502,
        "service_unavailable": 503,
        "invalid_data": 502,
        "invalid_input": 422,
    }.get(category, 500)
    return HTTPException(status_code=status, detail={"category": category})


def _firebase_category(error: FirebaseIntegrationError) -> str:
    allowed = {
        "invalid_token", "unauthenticated", "permission_denied", "auth_service_unavailable",
        "dependency_missing", "dependency_unavailable", "invalid_configuration",
        "initialization_failed", "project_mismatch", "provider_error", "not_found",
        "service_unavailable", "invalid_data", "invalid_input", "size_limit", "sensitive_data",
    }
    return error.category if error.category in allowed else "provider_error"


def current_identity(
    request: Request,
    authorization: str | None = Header(default=None),
) -> VerifiedFirebaseIdentity:
    if not isinstance(authorization, str):
        raise _safe_http_error("unauthenticated")
    scheme, separator, token = authorization.partition(" ")
    if scheme.casefold() != "bearer" or not separator or not token.strip():
        raise _safe_http_error("unauthenticated")
    gateway: FirebaseAdminGateway = request.app.state.firebase_gateway
    try:
        return gateway.verify_id_token(token.strip())
    except FirebaseIntegrationError as error:
        raise _safe_http_error(_firebase_category(error)) from None
    except Exception:
        raise _safe_http_error("auth_service_unavailable") from None


def _identity_with_limit(policy: RateLimitPolicy):
    async def dependency(
        request: Request,
        identity: VerifiedFirebaseIdentity = Depends(current_identity),
    ) -> VerifiedFirebaseIdentity:
        await enforce_rate_limit(
            getattr(request.app.state, "rate_limiter", None),
            scope="user",
            subject=identity.uid,
            policy=policy,
        )
        return identity

    return dependency


async def _analysis_identity(
    request: Request,
    identity: VerifiedFirebaseIdentity = Depends(current_identity),
) -> AsyncIterator[VerifiedFirebaseIdentity]:
    limiter = getattr(request.app.state, "rate_limiter", None)
    await enforce_rate_limit(limiter, scope="user", subject=identity.uid, policy=_ANALYSIS_MINUTE_LIMIT)
    await enforce_rate_limit(limiter, scope="user", subject=identity.uid, policy=_ANALYSIS_HOUR_LIMIT)
    lease = await acquire_concurrency_slot(
        limiter,
        scope="user",
        subject=identity.uid,
        policy=_ANALYSIS_CONCURRENCY,
    )
    try:
        async with maintain_concurrency_lease(limiter, lease):
            yield identity
    finally:
        try:
            await limiter.release_concurrency(lease)
        except RateLimiterUnavailable:
            # The lease expires automatically if Redis is temporarily unavailable.
            pass


def _firestore(request: Request) -> FirestoreRepository:
    gateway: FirebaseAdminGateway = request.app.state.firebase_gateway
    try:
        return FirestoreRepository(gateway.initialize())
    except FirebaseIntegrationError as error:
        raise _safe_http_error(_firebase_category(error)) from None
    except Exception:
        raise _safe_http_error("provider_error") from None


def _github_client(
    request: Request,
    token: str,
    identity: VerifiedFirebaseIdentity,
) -> tuple[GitHubClient, dict[str, Any]]:
    try:
        client = request.app.state.github_client_factory(token)
    except Exception:
        raise _safe_http_error("invalid_input") from None
    try:
        session = request.app.state.firebase_gateway.initialize()
        firebase_user = session.auth.get_user(identity.uid, app=session.app)
        linked_github_ids = {
            str(provider.uid)
            for provider in getattr(firebase_user, "provider_data", ())
            if getattr(provider, "provider_id", None) == "github.com"
            and isinstance(getattr(provider, "uid", None), (str, int))
        }
        if not linked_github_ids:
            raise _safe_http_error("permission_denied")
        account = GitHubDashboardSource(client).authenticated_account()
        github_id = account.get("id")
        if isinstance(github_id, bool) or not isinstance(github_id, (str, int)):
            raise _safe_http_error("provider_error")
        if str(github_id) not in linked_github_ids:
            raise _safe_http_error("permission_denied")
    except HTTPException:
        _safe_close(client)
        raise
    except FirebaseIntegrationError as error:
        _safe_close(client)
        raise _safe_http_error(_firebase_category(error)) from None
    except Exception as error:
        _safe_close(client)
        if isinstance(error, GitHubClientError):
            raise _github_error(error) from None
        raise _safe_http_error("provider_error") from None
    return client, account


def _github_error(error: Exception) -> HTTPException:
    if isinstance(error, GitHubRateLimitError):
        retry_after = error.retry_after_seconds
        headers = {}
        if isinstance(retry_after, int) and not isinstance(retry_after, bool):
            headers["Retry-After"] = str(min(86_400, max(0, retry_after)))
        return HTTPException(
            status_code=429,
            detail={"category": "rate_limited"},
            headers=headers,
        )
    if isinstance(error, GitHubClientError):
        name = type(error).__name__
        return _safe_http_error({
            "GitHubAuthenticationError": "github_authorization_failed",
            "GitHubPermissionError": "permission_denied",
            "GitHubNotFoundError": "not_found",
            "GitHubRateLimitError": "rate_limited",
            "GitHubTimeoutError": "timeout",
            "GitHubTransportError": "provider_error",
            "GitHubResponseError": "provider_error",
            "GitHubPaginationError": "provider_error",
            "GitHubRedirectError": "provider_error",
        }.get(name, "provider_error"))
    category = getattr(error, "category", None)
    if isinstance(category, str) and category in {
        "invalid_input", "authentication_required", "permission_denied", "not_found",
        "rate_limited", "timeout", "transport_error", "pagination_error", "invalid_response",
    }:
        return _safe_http_error(category)
    return _safe_http_error("provider_error")


def _safe_close(client: GitHubClient) -> None:
    try:
        client.close()
    except Exception:
        pass


def _saved_report_payload(value: Any) -> dict[str, Any]:
    created = value.created_at
    if hasattr(created, "isoformat"):
        created = created.isoformat()
    else:
        created = None
    return {
        "report_id": value.report_id,
        "tool": value.tool,
        "repository": value.repository,
        "created_at": created,
        "report": value.report,
        "already_saved": bool(getattr(value, "already_saved", False)),
    }


def _remove_exact_secret(value: Any, secret: str) -> Any:
    """Prevent an upstream text field from reflecting this request's credential."""
    if isinstance(value, str):
        return value.replace(secret, "[REDACTED]")
    if isinstance(value, dict):
        return {
            _remove_exact_secret(key, secret) if isinstance(key, str) else key:
            _remove_exact_secret(child, secret)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [_remove_exact_secret(child, secret) for child in value]
    if isinstance(value, tuple):
        return tuple(_remove_exact_secret(child, secret) for child in value)
    return value


@router.get("/session")
def session(identity: VerifiedFirebaseIdentity = Depends(_identity_with_limit(_SESSION_LIMIT))) -> dict[str, str]:
    # Ownership stays server-side; the dashboard needs only the auth status.
    return {"authenticated": "true"}


@router.post("/github/account")
def github_account(
    body: GitHubBody,
    request: Request,
    identity: VerifiedFirebaseIdentity = Depends(_identity_with_limit(_GITHUB_OPERATION_LIMIT)),
) -> dict[str, str | None]:
    client, account = _github_client(request, body.github_access_token, identity)
    try:
        login = account.get("login")
        if not isinstance(login, str):
            raise _safe_http_error("provider_error")
        avatar = account.get("avatar_url")
        return _remove_exact_secret(
            {"login": login, "avatar_url": avatar if isinstance(avatar, str) and avatar.startswith("https://") else None},
            body.github_access_token,
        )
    except HTTPException:
        raise
    except Exception as error:
        raise _github_error(error) from None
    finally:
        _safe_close(client)


@router.post("/repositories")
def list_accessible_repositories(
    body: GitHubBody,
    request: Request,
    identity: VerifiedFirebaseIdentity = Depends(_identity_with_limit(_GITHUB_OPERATION_LIMIT)),
) -> dict[str, Any]:
    client, account = _github_client(request, body.github_access_token, identity)
    try:
        source = GitHubDashboardSource(client)
        login = account.get("login")
        if not isinstance(login, str):
            raise _safe_http_error("provider_error")
        result = source.repositories(login)
        return _remove_exact_secret({**result, "limit": 500}, body.github_access_token)
    except Exception as error:
        raise _github_error(error) from None
    finally:
        _safe_close(client)


@router.post("/repositories/saved")
def save_repository(
    body: SaveRepositoryBody,
    request: Request,
    identity: VerifiedFirebaseIdentity = Depends(_identity_with_limit(_GITHUB_OPERATION_LIMIT)),
) -> dict[str, str]:
    try:
        # Reuse the repository identity contract before it becomes a path
        # segment in the read-only GitHub request.
        RepoHealthRequest(owner=body.owner, repository=body.repository)
    except ValueError:
        raise _safe_http_error("invalid_input") from None
    client, _account = _github_client(request, body.github_access_token, identity)
    try:
        GitHubDashboardSource(client).verify_repository(body.owner, body.repository)
    except Exception as error:
        raise _github_error(error) from None
    finally:
        # The client is per-call and its token is never persisted.
        _safe_close(client)
    try:
        saved = _firestore(request).save_repository(identity, body.owner, body.repository)
    except FirebaseIntegrationError as error:
        raise _safe_http_error(_firebase_category(error)) from None
    return {"owner": saved.owner, "repository": saved.repository}


@router.get("/repositories/saved")
def saved_repositories(
    request: Request,
    identity: VerifiedFirebaseIdentity = Depends(_identity_with_limit(_READ_LIMIT)),
) -> dict[str, Any]:
    try:
        values = _firestore(request).list_repositories(identity, limit=100)
    except FirebaseIntegrationError as error:
        raise _safe_http_error(_firebase_category(error)) from None
    return {"repositories": [{"owner": item.owner, "repository": item.repository} for item in values]}


@router.post("/analyze/{tool}")
def analyze(
    tool: str,
    body: AnalyzeBody,
    request: Request,
    _identity: VerifiedFirebaseIdentity = Depends(_analysis_identity),
) -> dict[str, Any]:
    definition = _ANALYZERS.get(tool)
    if definition is None:
        raise _safe_http_error("not_found")
    contract, service_name, adapter = definition
    service = globals()[service_name]
    permitted = {item.name for item in fields(contract)} - {"owner", "repository"}
    if set(body.parameters) - permitted:
        raise _safe_http_error("invalid_input")
    parameters = dict(body.parameters)
    if tool == "contribution_analyzer":
        for field_name in ("since", "until"):
            value = parameters.get(field_name)
            if isinstance(value, str):
                try:
                    parameters[field_name] = datetime.fromisoformat(value.replace("Z", "+00:00"))
                except ValueError:
                    raise _safe_http_error("invalid_input") from None
    try:
        analysis_request = contract(owner=body.owner, repository=body.repository, **parameters)
    except (TypeError, ValueError):
        raise _safe_http_error("invalid_input") from None
    client, _account = _github_client(request, body.github_access_token, _identity)
    try:
        report = service(analysis_request, adapter(client))
        return _remove_exact_secret(report.to_dict(), body.github_access_token)
    except RepositoryDataError as error:
        raise _safe_http_error(error.category) from None
    except Exception as error:
        raise _github_error(error) from None
    finally:
        _safe_close(client)


@router.get("/reports")
def reports(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    identity: VerifiedFirebaseIdentity = Depends(_identity_with_limit(_READ_LIMIT)),
) -> dict[str, Any]:
    try:
        values = _firestore(request).list_reports(identity, limit=limit)
    except FirebaseIntegrationError as error:
        raise _safe_http_error(_firebase_category(error)) from None
    # History returns bounded metadata only; the user loads a selected report separately.
    return {"reports": [
        {
            "report_id": item.report_id,
            "tool": item.tool,
            "repository": item.repository,
            "created_at": _saved_report_payload(item)["created_at"],
        }
        for item in values
    ]}


@router.get("/reports/{report_id}")
def report(
    report_id: str,
    request: Request,
    identity: VerifiedFirebaseIdentity = Depends(_identity_with_limit(_READ_LIMIT)),
) -> dict[str, Any]:
    try:
        value = _firestore(request).get_report(identity, report_id)
    except FirebaseIntegrationError as error:
        raise _safe_http_error(_firebase_category(error)) from None
    if value is None:
        raise _safe_http_error("not_found")
    return _saved_report_payload(value)


@router.post("/reports")
def save_report(
    body: SaveReportBody,
    request: Request,
    identity: VerifiedFirebaseIdentity = Depends(_identity_with_limit(_WRITE_LIMIT)),
) -> dict[str, Any]:
    try:
        value = _firestore(request).save_report(identity, body.report)
    except FirebaseIntegrationError as error:
        raise _safe_http_error(_firebase_category(error)) from None
    return _saved_report_payload(value)


@router.delete("/reports/{report_id}")
def delete_report(
    report_id: str,
    request: Request,
    identity: VerifiedFirebaseIdentity = Depends(_identity_with_limit(_WRITE_LIMIT)),
) -> dict[str, bool]:
    try:
        deleted = _firestore(request).delete_report(identity, report_id)
    except FirebaseIntegrationError as error:
        raise _safe_http_error(_firebase_category(error)) from None
    if not deleted:
        raise _safe_http_error("not_found")
    return {"deleted": True}
