from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from gitnexus.core.contracts.errors import RepositoryDataError, RepositoryHealthError
from gitnexus.core.contracts.repo_health import RepoHealthRequest
from gitnexus.core.services.repo_health_check import RepositoryHealthService
from gitnexus.integrations.github.client import GitHubClient
from gitnexus.integrations.github.repository_health_source import GitHubRepositoryHealthSource

API_URL = "https://api.github.test/"
AS_OF = datetime(2025, 1, 31, tzinfo=timezone.utc)


def _json_response(
    request: httpx.Request,
    body: Any,
    *,
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return httpx.Response(status, json=body, headers=headers, request=request)


def _commit(number: int) -> dict[str, Any]:
    date = (AS_OF - timedelta(days=number)).isoformat().replace("+00:00", "Z")
    return {
        "sha": f"sha-{number}",
        "commit": {"committer": {"date": date}},
    }


def test_github_source_and_service_use_existing_client_and_bounded_pagination() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path == "/repos/octo/widget":
            return _json_response(
                request,
                {
                    "full_name": "octo/widget",
                    "default_branch": "main",
                    "description": "Fixture repository",
                    "created_at": "2020-01-01T00:00:00Z",
                    "updated_at": "2025-01-20T00:00:00Z",
                    "pushed_at": "2025-01-20T00:00:00Z",
                    "archived": False,
                    "disabled": False,
                    "license": {"key": "mit", "name": "MIT", "spdx_id": "MIT"},
                    "has_issues": True,
                    "has_discussions": False,
                    "open_issues_count": 1,
                    "stargazers_count": 4,
                    "forks_count": 1,
                    "watchers_count": 4,
                },
            )
        if path == "/repos/octo/widget/git/trees/main":
            assert request.url.params["recursive"] == "1"
            return _json_response(
                request,
                {
                    "tree": [
                        {"path": "README.md", "type": "blob"},
                        {"path": "LICENSE", "type": "blob"},
                        {"path": "src", "type": "tree"},
                        {"path": "src/main.py", "type": "blob"},
                    ],
                    "truncated": False,
                },
            )
        if path == "/repos/octo/widget/languages":
            return _json_response(request, {"Python": 2500})
        if path == "/repos/octo/widget/commits":
            assert request.url.params["sha"] == "main"
            assert request.url.params["per_page"] == "10"
            page = int(request.url.params["page"])
            if page == 1:
                return _json_response(
                    request,
                    [_commit(i) for i in range(10)],
                    headers={
                        "Link": (
                            '<https://api.github.test/repos/octo/widget/commits?'
                            'sha=main&per_page=10&page=2>; rel="next"'
                        )
                    },
                )
            return _json_response(
                request,
                [_commit(i) for i in range(10, 20)],
                headers={
                    "Link": (
                        '<https://api.github.test/repos/octo/widget/commits?'
                        'sha=main&per_page=10&page=3>; rel="next"'
                    )
                },
            )
        raise AssertionError(f"Unexpected request path: {path}")

    transport = httpx.MockTransport(handler)
    with GitHubClient(token="mock-only-token", base_url=API_URL, transport=transport) as client:
        source = GitHubRepositoryHealthSource(client)
        report = RepositoryHealthService(source).run(
            RepoHealthRequest("octo", "widget"), as_of=AS_OF
        )

    assert report.repository == "octo/widget"
    assert len(requests) == 5
    assert all(request.method == "GET" for request in requests)
    assert all(request.headers["Authorization"] == "Bearer mock-only-token" for request in requests)
    commit_source = next(item for item in report.sources if item.endpoint.endswith("/commits"))
    assert commit_source.status == "partial"
    assert commit_source.item_count == 20
    assert commit_source.truncated is True
    assert any("page cap" in item for item in report.limitations)
    assert next(
        item.value
        for item in next(f for f in report.findings if f.key == "recent_activity").evidence
        if item.field == "latest_commit_sha"
    ) == "sha-0"


@pytest.mark.parametrize(
    ("status", "headers", "category", "retry"),
    [
        (401, {}, "authentication_required", None),
        (403, {}, "permission_denied", None),
        (
            403,
            {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "9999999999"},
            "rate_limited",
            None,
        ),
    ],
)
def test_required_metadata_errors_are_mapped_to_safe_service_errors(
    status: int,
    headers: dict[str, str],
    category: str,
    retry: int | None,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(
            request,
            {"message": "mock response body must not escape"},
            status=status,
            headers=headers,
        )

    with GitHubClient(
        token="mock-only-token",
        base_url=API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        service = RepositoryHealthService(GitHubRepositoryHealthSource(client))
        with pytest.raises(RepositoryHealthError) as caught:
            service.run(RepoHealthRequest("octo", "widget"), as_of=AS_OF)

    assert caught.value.category == category
    if category == "rate_limited":
        assert caught.value.retry_after_seconds is not None
        assert caught.value.retry_after_seconds > 0
    else:
        assert caught.value.retry_after_seconds == retry
    assert "mock response body" not in str(caught.value)


def test_optional_github_404_and_permission_errors_produce_partial_report() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/octo/widget":
            return _json_response(
                request,
                {
                    "full_name": "octo/widget",
                    "default_branch": "main",
                    "archived": False,
                    "disabled": False,
                },
            )
        if request.url.path == "/repos/octo/widget/git/trees/main":
            return _json_response(
                request,
                {"tree": [{"path": "LICENSE", "type": "blob"}], "truncated": False},
            )
        if request.url.path == "/repos/octo/widget/languages":
            return _json_response(request, {"message": "Forbidden"}, status=403)
        if request.url.path == "/repos/octo/widget/commits":
            return _json_response(request, [])
        raise AssertionError(f"Unexpected request path: {request.url.path}")

    with GitHubClient(
        base_url=API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        report = RepositoryHealthService(GitHubRepositoryHealthSource(client)).run(
            RepoHealthRequest("octo", "widget"), as_of=AS_OF
        )

    findings = {item.key: item for item in report.findings}
    assert findings["readme_presence"].status == "missing"
    assert findings["documentation_presence"].status == "missing"
    assert findings["language_profile"].status == "unavailable"
    assert findings["recent_activity"].status == "unavailable"
    assert any(source.error_category == "permission_denied" for source in report.sources)


def test_optional_rate_limit_stops_additional_github_requests() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.url.path == "/repos/octo/widget":
            return _json_response(
                request,
                {
                    "full_name": "octo/widget",
                    "default_branch": "main",
                    "archived": False,
                    "disabled": False,
                },
            )
        if request.url.path == "/repos/octo/widget/git/trees/main":
            return _json_response(
                request,
                {"message": "rate limited"},
                status=403,
                headers={"Retry-After": "30"},
            )
        raise AssertionError("No further provider calls should follow a rate limit.")

    with GitHubClient(
        token="mock-only-token",
        base_url=API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        report = RepositoryHealthService(GitHubRepositoryHealthSource(client)).run(
            RepoHealthRequest("octo", "widget"), as_of=AS_OF
        )

    assert requests == [
        "/repos/octo/widget",
        "/repos/octo/widget/git/trees/main",
    ]
    assert all(
        source.error_category == "rate_limited"
        for source in report.sources
        if source.status == "unavailable"
    )
    assert all(
        source.retry_after_seconds == 30
        for source in report.sources
        if source.error_category == "rate_limited"
    )


def test_adapter_rejects_unexpected_payload_shape_with_safe_category() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(request, [])

    with GitHubClient(
        base_url=API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        source = GitHubRepositoryHealthSource(client)
        with pytest.raises(RepositoryDataError) as caught:
            source.get_repository("octo", "widget")

    assert caught.value.category == "invalid_response"
