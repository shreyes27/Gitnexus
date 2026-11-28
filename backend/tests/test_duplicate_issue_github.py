from __future__ import annotations

from typing import Any

import httpx
import pytest

from gitnexus.core.contracts.errors import RepositoryDataError
from gitnexus.core.contracts.duplicate_issues import DuplicateIssueRequest
from gitnexus.core.services.duplicate_issue_detector import duplicate_issue_detector
from gitnexus.integrations.github.client import GitHubClient
from gitnexus.integrations.github.duplicate_issue_source import GitHubDuplicateIssueSource

API_URL = "https://api.github.test/"


def _response(request: httpx.Request, payload: Any, *, status: int = 200, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json=payload, headers=headers, request=request)


def _issue(number: int, title: str, *, pull_request: bool = False) -> dict[str, Any]:
    result: dict[str, Any] = {
        "number": number,
        "title": title,
        "body": "The same search behavior fails for this report.",
        "html_url": f"https://github.com/octo/widget/issues/{number}",
        "state": "open",
    }
    if pull_request:
        result["pull_request"] = {"url": f"https://api.github.test/repos/octo/widget/pulls/{number}"}
    return result


def test_adapter_uses_existing_client_pagination_and_excludes_pull_requests() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.method == "GET"
        assert request.url.params["state"] == "all"
        assert request.url.params["per_page"] == "100"
        if request.url.params["page"] == "1":
            return _response(
                request,
                [
                    _issue(1, "Search returns old results") | {"body": "Old search results fail for query"},
                    _issue(2, "Search returns stale results") | {"body": "Stale search results fail for query"},
                    *[_issue(i, f"alpha{i} beta{i} gamma{i}") | {"body": f"delta{i} epsilon{i} zeta{i}"} for i in range(3, 101)],
                ],
                headers={"Link": '<https://api.github.test/repos/octo/widget/issues?state=all&per_page=100&page=2>; rel="next"'},
            )
        return _response(request, [_issue(101, "Search results are wrong", pull_request=True)])

    with GitHubClient(token="mock-only-token", base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        source = GitHubDuplicateIssueSource(client)
        report = duplicate_issue_detector(
            DuplicateIssueRequest("octo", "widget", similarity_threshold=0.4, max_issues=101), source
        )

    assert len(seen) == 2
    assert all(request.headers["Authorization"] == "Bearer mock-only-token" for request in seen)
    assert report.source_endpoint == "/repos/octo/widget/issues?state=all"
    assert report.pages_fetched == 2
    assert report.issues_considered == 100
    assert [(item.issue_number, item.compared_issue_number) for item in report.candidates] == [(1, 2)]


def test_adapter_caps_page_fetch_and_preserves_truncation() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _response(
            request,
            [_issue(i, f"Issue title {i}") for i in range(1, 101)],
            headers={"Link": '<https://api.github.test/repos/octo/widget/issues?state=all&per_page=100&page=2>; rel="next"'},
        )

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        page = GitHubDuplicateIssueSource(client).get_issues("octo", "widget", limit=3)

    assert len(requests) == 1
    assert requests[0].url.params["per_page"] == "3"
    assert len(page.items) == 3
    assert page.truncated is True
    assert page.fetch_limit == 3


@pytest.mark.parametrize(
    ("status", "headers", "category"),
    [
        (401, {}, "authentication_required"),
        (403, {}, "permission_denied"),
        (404, {}, "not_found"),
        (500, {}, "provider_error"),
        (403, {"Retry-After": "30"}, "rate_limited"),
    ],
)
def test_provider_errors_are_mapped_without_response_body(
    status: int, headers: dict[str, str], category: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _response(request, {"message": "private provider body"}, status=status, headers=headers)

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RepositoryDataError) as caught:
            GitHubDuplicateIssueSource(client).get_issues("octo", "widget", limit=10)

    assert caught.value.category == category
    assert "private provider body" not in str(caught.value)
    if category == "rate_limited":
        assert caught.value.retry_after_seconds == 30


def test_invalid_json_shape_is_rejected_by_existing_client() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _response(request, {"not": "an issue array"})

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RepositoryDataError) as caught:
            GitHubDuplicateIssueSource(client).get_issues("octo", "widget", limit=10)
    assert caught.value.category == "invalid_response"


def test_adapter_rejects_invalid_limits_before_request() -> None:
    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(lambda request: pytest.fail("request should not run"))) as client:
        source = GitHubDuplicateIssueSource(client)
        with pytest.raises(ValueError):
            source.get_issues("octo", "widget", limit=201)
