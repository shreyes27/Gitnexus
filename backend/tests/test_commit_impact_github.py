from __future__ import annotations

from typing import Any

import httpx
import pytest

from gitnexus.core.contracts.errors import RepositoryDataError
from gitnexus.core.contracts.commit_impact import CommitImpactRequest
from gitnexus.core.services.commit_impact_analyzer import commit_impact_analyzer
from gitnexus.integrations.github.client import GitHubClient
from gitnexus.integrations.github.commit_impact_source import GitHubCommitImpactSource

API_URL = "https://api.github.test/"
SHA = "a" * 40
PARENT = "b" * 40


def response(request: httpx.Request, payload: Any, *, status: int = 200, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json=payload, headers=headers, request=request)


def file_entry(
    number: int,
    *,
    filename: str | None = None,
    status: str = "modified",
    patch: str | None = "@@ -1 +1 @@\n-old\n+new",
) -> dict[str, Any]:
    return {
        "filename": filename or f"src/file{number}.py",
        "status": status,
        "additions": 1,
        "deletions": 1,
        "changes": 2,
        **({"patch": patch} if patch is not None else {}),
    }


def commit_payload(files: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "sha": SHA,
        "html_url": f"https://github.com/acme/ledger/commit/{SHA}",
        "commit": {
            "message": "Update src behavior",
            "author": {"date": "2025-02-03T12:00:00Z"},
            "committer": {"date": "2025-02-03T12:00:00Z"},
        },
        "parents": [{"sha": PARENT}],
        "stats": {"additions": 8, "deletions": 3, "total": 11},
        "files": files if files is not None else [file_entry(1)],
    }


def test_adapter_and_service_use_existing_client_and_translate_changes() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "GET"
        assert request.url.path == f"/repos/acme/ledger/commits/{SHA}"
        return response(
            request,
            commit_payload([
                file_entry(1, filename="src/new.py", status="added"),
                file_entry(2, filename="src/old.py", status="removed", patch=None),
                file_entry(3, filename="docs/current.md", status="renamed") | {"previous_filename": "src/old.md"},
            ]),
        )

    with GitHubClient(token="mock-only-token", base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        source = GitHubCommitImpactSource(client)
        report = commit_impact_analyzer(CommitImpactRequest("acme", "ledger", SHA), source)

    assert len(requests) == 1
    assert requests[0].headers["Authorization"] == "Bearer mock-only-token"
    assert report.source_endpoint == f"/repos/acme/ledger/commits/{SHA}"
    assert report.commit_additions == 8 and report.commit_deletions == 3 and report.commit_changes == 11
    by_path = {item.path: item for item in report.directly_changed_files}
    assert by_path["src/new.py"].status == "added"
    assert by_path["src/old.py"].status == "deleted"
    assert by_path["src/old.py"].patch_status == "not_returned"
    assert by_path["docs/current.md"].status == "renamed"
    assert by_path["docs/current.md"].previous_path == "src/old.md"
    assert {area.name for area in report.potentially_impacted_areas if area.kind == "directory"} == {"docs", "src"}
    assert report.commit_url.endswith(SHA)


def test_file_pagination_is_bounded_and_exposes_truncation() -> None:
    requests: list[httpx.Request] = []
    all_files = [file_entry(i) for i in range(1, 301)]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if "page" not in request.url.params:
            return response(request, commit_payload(all_files))
        assert request.url.params["per_page"] == "100"
        if request.url.params["page"] == "1":
            return response(
                request,
                {"files": all_files[:100]},
                headers={"Link": f'<https://api.github.test/repos/acme/ledger/commits/{SHA}?per_page=100&page=2>; rel="next"'},
            )
        return response(
            request,
            {"files": all_files[100:200]},
            headers={"Link": f'<https://api.github.test/repos/acme/ledger/commits/{SHA}?per_page=100&page=3>; rel="next"'},
        )

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        report = commit_impact_analyzer(
            CommitImpactRequest("acme", "ledger", SHA, max_files=200), GitHubCommitImpactSource(client)
        )

    assert len(requests) == 3  # metadata response plus two paginated file pages
    assert report.pages_fetched == 2
    assert len(report.directly_changed_files) == 200
    assert report.files_truncated is True
    assert any("incomplete" in item for item in report.limitations)


def test_provider_pagination_beyond_local_300_file_cap_is_never_reported_complete() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if "page" not in request.url.params:
            # The ordinary commit response reaches GitHub's documented 300-file boundary.
            return response(request, commit_payload([file_entry(i) for i in range(1, 301)]))
        page = int(request.url.params["page"])
        headers = {}
        if page < 30:  # GitHub's documented large-commit pagination can continue up to 3,000 files.
            headers["Link"] = (
                f'<https://api.github.test/repos/acme/ledger/commits/{SHA}?'
                f'per_page=100&page={page + 1}>; rel="next"'
            )
        start = (page - 1) * 100 + 1
        return response(request, {"files": [file_entry(i) for i in range(start, start + 100)]}, headers=headers)

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        report = commit_impact_analyzer(
            CommitImpactRequest("acme", "ledger", SHA, max_files=300), GitHubCommitImpactSource(client)
        )

    assert len(requests) == 4  # metadata request plus exactly three bounded file pages
    assert [int(request.url.params["page"]) for request in requests[1:]] == [1, 2, 3]
    assert report.pages_fetched == 3
    assert len(report.directly_changed_files) == 300
    assert report.files_truncated is True
    assert any("incomplete" in item for item in report.limitations)


def test_patch_and_total_character_caps_are_applied_in_adapter() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return response(request, commit_payload([
            file_entry(1, patch="x" * 30),
            file_entry(2, patch="y" * 30),
        ]))

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        data = GitHubCommitImpactSource(client).get_commit(
            "acme", "ledger", SHA, max_files=10,
            max_patch_chars_per_file=20, max_total_patch_chars=25,
        )
    assert [item.patch_chars for item in data.files] == [20, 5]
    assert [item.patch_truncated for item in data.files] == [True, True]


@pytest.mark.parametrize(
    ("status", "headers", "category"),
    [
        (401, {}, "authentication_required"),
        (403, {}, "permission_denied"),
        (404, {}, "not_found"),
        (500, {}, "provider_error"),
        (403, {"Retry-After": "31"}, "rate_limited"),
    ],
)
def test_github_errors_map_to_safe_provider_neutral_errors(
    status: int, headers: dict[str, str], category: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return response(request, {"message": "sensitive provider body"}, status=status, headers=headers)

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RepositoryDataError) as caught:
            GitHubCommitImpactSource(client).get_commit(
                "acme", "ledger", SHA, max_files=10,
                max_patch_chars_per_file=100, max_total_patch_chars=200,
            )
    assert caught.value.category == category
    assert "sensitive provider body" not in str(caught.value)
    if category == "rate_limited":
        assert caught.value.retry_after_seconds == 31


def test_rate_limit_during_file_pagination_stops_safely() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if "page" not in request.url.params:
            return response(request, commit_payload([file_entry(i) for i in range(1, 301)]))
        if request.url.params["page"] == "1":
            return response(
                request, {"files": [file_entry(i) for i in range(1, 101)]},
                headers={"Link": f'<https://api.github.test/repos/acme/ledger/commits/{SHA}?per_page=100&page=2>; rel="next"'},
            )
        return response(request, {"message": "limited"}, status=403, headers={"Retry-After": "20"})

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RepositoryDataError) as caught:
            GitHubCommitImpactSource(client).get_commit(
                "acme", "ledger", SHA, max_files=200,
                max_patch_chars_per_file=100, max_total_patch_chars=200,
            )
    assert len(requests) == 3
    assert caught.value.category == "rate_limited"
    assert caught.value.retry_after_seconds == 20


def test_unsafe_pagination_link_is_rejected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "page" not in request.url.params:
            return response(request, commit_payload([file_entry(i) for i in range(1, 301)]))
        return response(
            request,
            {"files": [file_entry(i) for i in range(1, 101)]},
            headers={"Link": f'<https://evil.example/commits/{SHA}?page=2>; rel="next"'},
        )

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RepositoryDataError) as caught:
            GitHubCommitImpactSource(client).get_commit(
                "acme", "ledger", SHA, max_files=200,
                max_patch_chars_per_file=100, max_total_patch_chars=200,
            )
    assert caught.value.category == "pagination_error"


def test_missing_patches_and_missing_file_list_are_not_claimed_as_no_changes() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = commit_payload([file_entry(1, patch=None)])
        payload.pop("files")
        return response(request, payload)

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        report = commit_impact_analyzer(
            CommitImpactRequest("acme", "ledger", SHA), GitHubCommitImpactSource(client)
        )
    assert report.files_available is False
    assert report.directly_changed_files == ()
    assert any("did not return a changed-file list" in item for item in report.limitations)


def test_adapter_rejects_invalid_commit_payload_and_limits() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = commit_payload()
        payload["parents"] = "unexpected"
        return response(request, payload)

    with GitHubClient(base_url=API_URL, transport=httpx.MockTransport(handler)) as client:
        source = GitHubCommitImpactSource(client)
        with pytest.raises(RepositoryDataError) as caught:
            source.get_commit("acme", "ledger", SHA, max_files=10, max_patch_chars_per_file=100, max_total_patch_chars=200)
        assert caught.value.category == "invalid_response"
        with pytest.raises(ValueError):
            source.get_commit("acme", "ledger", SHA, max_files=301, max_patch_chars_per_file=100, max_total_patch_chars=200)
