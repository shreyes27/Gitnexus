from __future__ import annotations

from typing import Any
from datetime import datetime, timezone

import httpx
import pytest

from gitnexus.core.contracts.errors import RepositoryDataError
from gitnexus.core.contracts.contribution import ContributionRequest
from gitnexus.core.services.contribution_analyzer import contribution_analyzer
from gitnexus.integrations.github.client import GitHubClient
from gitnexus.integrations.github.contribution_source import GitHubContributionSource

API_URL = "https://api.github.test/"


def response(request: httpx.Request, payload: Any, *, status=200, headers=None):
    return httpx.Response(status, json=payload, headers=headers or {}, request=request)


def test_adapter_uses_shared_client_and_passes_date_bounds_and_read_only_pagination():
    seen = []

    def handler(request):
        seen.append(request)
        assert request.method == "GET"
        assert request.url.path == "/repos/acme/repo/commits"
        assert request.url.params["since"] == "2025-01-01T00:00:00Z"
        assert request.url.params["until"] == "2025-01-10T00:00:00Z"
        assert request.url.params["per_page"] == "100"
        assert request.headers["Authorization"] == "Bearer mocked-token"
        return response(request, [{"sha": "a" * 40}])

    with GitHubClient(token="mocked-token", base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        page = GitHubContributionSource(client).list_commits(
            "acme", "repo", since="2025-01-01T00:00:00Z", until="2025-01-10T00:00:00Z",
            max_commits=500, max_pages=5, timeout_seconds=8,
        )
    assert len(seen) == 1
    assert page.endpoint == "/repos/acme/repo/commits"
    assert page.items[0]["sha"] == "a" * 40 and page.pages_fetched == 1
    assert page.truncated is False


def test_adapter_respects_smaller_page_limit_and_retains_truncation():
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.params["per_page"] == "100"
        assert request.url.params["page"] == "1"
        return response(request, [{"sha": f"{index:040x}"} for index in range(100)], headers={
            "Link": f'<{API_URL}repos/acme/repo/commits?per_page=100&page=2>; rel="next"'
        })

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        page = GitHubContributionSource(client).list_commits(
            "acme", "repo", since="2025-01-01T00:00:00Z", until="2025-01-10T00:00:00Z",
            max_commits=500, max_pages=1, timeout_seconds=4,
        )
    assert len(requests) == 1
    assert len(page.items) == 100 and page.truncated


def test_commit_limit_below_page_size_is_enforced():
    def handler(request):
        assert request.url.params["per_page"] == "10"
        return response(request, [{"sha": f"{index:040x}"} for index in range(10)])

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        page = GitHubContributionSource(client).list_commits(
            "acme", "repo", since="2025-01-01T00:00:00Z", until="2025-01-10T00:00:00Z",
            max_commits=10, max_pages=3, timeout_seconds=4,
        )
    assert len(page.items) == 10 and page.pages_fetched == 1


def test_adapter_follows_bounded_successful_pagination_and_preserves_page_count():
    requested_pages = []

    def handler(request):
        page_number = int(request.url.params["page"])
        requested_pages.append(page_number)
        headers = {}
        if page_number == 1:
            headers["Link"] = f'<{API_URL}repos/acme/repo/commits?per_page=100&page=2>; rel="next"'
        start = (page_number - 1) * 100
        count = 100 if page_number == 1 else 50
        return response(request, [{"sha": f"{index:040x}"} for index in range(start, start + count)], headers=headers)

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        page = GitHubContributionSource(client).list_commits(
            "acme", "repo", since="2025-01-01T00:00:00Z", until="2025-01-10T00:00:00Z",
            max_commits=150, max_pages=5, timeout_seconds=4,
        )
    assert requested_pages == [1, 2]
    assert len(page.items) == 150 and page.pages_fetched == 2
    assert page.truncated is False


@pytest.mark.parametrize(("status", "headers", "category", "retry_after"), [
    (403, {}, "permission_denied", None),
    (429, {"Retry-After": "23"}, "rate_limited", 23),
])
def test_later_page_failure_returns_explicit_partial_report(status, headers, category, retry_after):
    first_commit = {
        "sha": "a" * 40,
        "commit": {
            "author": {"name": "A", "email": "a@example.test"},
            "committer": {"date": "2025-01-02T00:00:00Z"},
        },
        "author": {"login": "alice", "type": "User"},
        "parents": [],
    }

    def handler(request):
        if request.url.params.get("page") == "1":
            return response(request, [first_commit], headers={
                "Link": f'<{API_URL}repos/acme/repo/commits?per_page=100&page=2>; rel="next"'
            })
        return response(request, {"message": "sensitive provider details"}, status=status, headers=headers)

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        source = GitHubContributionSource(client)
        page = source.list_commits(
            "acme", "repo", since="2025-01-01T00:00:00Z", until="2025-01-10T00:00:00Z",
            max_commits=200, max_pages=2, timeout_seconds=4,
        )

    assert page.truncated is True
    assert page.provider_error_category == category
    assert page.retry_after_seconds == retry_after
    assert page.pages_fetched == 1 and len(page.items) == 1
    request = ContributionRequest(
        "acme", "repo", datetime(2025, 1, 1, tzinfo=timezone.utc),
        datetime(2025, 1, 10, tzinfo=timezone.utc), max_commits=200, max_pages=2,
    )
    # Run the provider-neutral core against the page captured by the adapter.
    class CapturedPageSource:
        def list_commits(self, *args, **kwargs):
            return page

    report = contribution_analyzer(request, CapturedPageSource())
    assert report.total_observed_commits == 1
    assert report.commit_count_is_complete is False
    assert report.provider_error_category == category
    assert report.retry_after_seconds == retry_after
    assert any("safe partial results" in item for item in report.limitations)
    assert "sensitive provider details" not in str(report.to_dict())


def test_http_409_is_reported_as_ambiguous_empty_or_unavailable_history():
    def handler(request):
        return response(request, {"message": "private response detail"}, status=409)

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        page = GitHubContributionSource(client).list_commits(
            "acme", "repo", since="2025-01-01T00:00:00Z", until="2025-01-10T00:00:00Z",
            max_commits=10, max_pages=1, timeout_seconds=4,
        )
    assert page.history_status == "empty_or_unavailable" and page.pages_fetched == 0
    assert page.items == ()


@pytest.mark.parametrize(("status", "headers", "category"), [
    (401, {}, "authentication_required"), (403, {}, "permission_denied"),
    (404, {}, "not_found"), (403, {"Retry-After": "29"}, "rate_limited"),
    (500, {}, "provider_error"),
])
def test_auth_permission_rate_limit_and_provider_errors_map_safely(status, headers, category):
    def handler(request):
        return response(request, {"message": "do not disclose this"}, status=status, headers=headers)

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RepositoryDataError) as caught:
            GitHubContributionSource(client).list_commits(
                "acme", "repo", since="2025-01-01T00:00:00Z", until="2025-01-10T00:00:00Z",
                max_commits=10, max_pages=1, timeout_seconds=4,
            )
    assert caught.value.category == category
    assert "do not disclose" not in str(caught.value)
    if category == "rate_limited":
        assert caught.value.retry_after_seconds == 29


@pytest.mark.parametrize("kwargs", [
    {"max_commits": 0, "max_pages": 1}, {"max_commits": 1_001, "max_pages": 1},
    {"max_commits": 1, "max_pages": 0}, {"max_commits": 1, "max_pages": True},
])
def test_adapter_rejects_invalid_limits(kwargs):
    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(lambda req: response(req, []))) as client:
        with pytest.raises(ValueError):
            GitHubContributionSource(client).list_commits(
                "acme", "repo", since="2025-01-01T00:00:00Z", until="2025-01-10T00:00:00Z",
                timeout_seconds=4, **kwargs,
            )


def test_malformed_paginated_response_is_safe():
    def handler(request):
        return response(request, {"unexpected": "object"})

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RepositoryDataError) as caught:
            GitHubContributionSource(client).list_commits(
                "acme", "repo", since="2025-01-01T00:00:00Z", until="2025-01-10T00:00:00Z",
                max_commits=10, max_pages=1, timeout_seconds=4,
            )
    assert caught.value.category == "invalid_response"
