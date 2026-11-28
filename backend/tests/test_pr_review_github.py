from __future__ import annotations

from typing import Any

import httpx
import pytest

from gitnexus.core.contracts.errors import RepositoryDataError
from gitnexus.integrations.github.client import GitHubClient
from gitnexus.integrations.github.pr_review_source import GitHubPRReviewSource

API_URL = "https://api.github.test/"


def response(request: httpx.Request, payload: Any, *, status: int = 200, headers=None):
    return httpx.Response(status, json=payload, headers=headers or {}, request=request)


def pr_payload():
    return {"number": 9, "html_url": "https://github.com/acme/repo/pull/9", "title": "Update",
            "state": "open", "draft": False, "merged": False, "changed_files": 1,
            "additions": 2, "deletions": 1, "base": {"sha": "a" * 40}, "head": {"sha": "b" * 40}}


def test_adapter_delegates_read_only_endpoints_to_existing_client_and_bounds_patch():
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "GET"
        if request.url.path.endswith("/files"):
            assert request.url.params["per_page"] == "10"
            return response(request, [{"filename": "src/a.py", "status": "renamed",
                "previous_filename": "src/old.py", "additions": 1, "deletions": 0,
                "changes": 1, "patch": "x" * 50}])
        return response(request, pr_payload())

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        source = GitHubPRReviewSource(client)
        meta = source.get_pull_request("acme", "repo", 9, timeout_seconds=4)
        page = source.list_pull_request_files("acme", "repo", 9, max_files=10,
            max_patch_chars_per_file=20, max_total_patch_chars=15, timeout_seconds=4)
    assert len(requests) == 2 and all(item.method == "GET" for item in requests)
    assert requests[0].url.path.endswith("/pulls/9")
    assert requests[1].url.path.endswith("/pulls/9/files")
    assert meta.head_sha == "b" * 40
    assert page.files[0].previous_path == "src/old.py"
    assert page.files[0].patch == "x" * 15 and page.files[0].patch_truncated


def test_file_pagination_truncation_is_retained_without_extra_page_request():
    calls = []

    def handler(request):
        calls.append(request)
        payload = [{"filename": f"src/{i}.py", "status": "modified", "patch": ""} for i in range(2)]
        return response(request, payload, headers={"Link": f'<{API_URL}repos/acme/repo/pulls/9/files?page=2&per_page=2>; rel="next"'})

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        page = GitHubPRReviewSource(client).list_pull_request_files("acme", "repo", 9,
            max_files=2, max_patch_chars_per_file=10, max_total_patch_chars=20, timeout_seconds=2)
    assert len(calls) == 1
    assert page.truncated is True and page.pages_fetched == 1


def test_adapter_enforces_per_file_and_file_count_caps_independently():
    def handler(request):
        payload = [
            {"filename": f"src/{i}.py", "status": "modified", "patch": "p" * 40}
            for i in range(3)
        ]
        # A malformed/mock provider may return more entries than requested.
        return response(request, payload)

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        page = GitHubPRReviewSource(client).list_pull_request_files("acme", "repo", 9,
            max_files=2, max_patch_chars_per_file=10, max_total_patch_chars=100, timeout_seconds=2)
    assert len(page.files) == 2
    assert [len(item.patch) for item in page.files] == [10, 10]
    assert all(item.patch_truncated for item in page.files)
    assert page.truncated


@pytest.mark.parametrize(("status", "headers", "category"), [
    (401, {}, "authentication_required"), (403, {}, "permission_denied"),
    (404, {}, "not_found"), (403, {"Retry-After": "19"}, "rate_limited"),
    (500, {}, "provider_error"),
])
def test_provider_errors_are_safely_mapped(status, headers, category):
    def handler(request):
        return response(request, {"message": "private response body"}, status=status, headers=headers)

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RepositoryDataError) as caught:
            GitHubPRReviewSource(client).get_pull_request("acme", "repo", 9, timeout_seconds=3)
    assert caught.value.category == category
    assert "private response body" not in str(caught.value)
    if category == "rate_limited":
        assert caught.value.retry_after_seconds == 19


@pytest.mark.parametrize("value", [0, 101, True])
def test_adapter_rejects_invalid_file_limits(value):
    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(lambda request: response(request, []))) as client:
        with pytest.raises(ValueError):
            GitHubPRReviewSource(client).list_pull_request_files("acme", "repo", 9,
                max_files=value, max_patch_chars_per_file=1, max_total_patch_chars=1, timeout_seconds=3)


def test_malformed_patch_type_maps_to_provider_neutral_error():
    def handler(request):
        return response(request, [{"filename": "a.py", "status": "modified", "patch": []}])

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RepositoryDataError) as caught:
            GitHubPRReviewSource(client).list_pull_request_files("acme", "repo", 9,
                max_files=10, max_patch_chars_per_file=10, max_total_patch_chars=20, timeout_seconds=3)
    assert caught.value.category == "invalid_response"
