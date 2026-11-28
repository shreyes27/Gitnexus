from __future__ import annotations

import httpx
import pytest

from gitnexus.integrations.github.client import (
    GITHUB_API_VERSION,
    GitHubAPIError,
    GitHubAuthenticationError,
    GitHubClientError,
    GitHubClient,
    GitHubNotFoundError,
    GitHubPaginationError,
    GitHubPermissionError,
    GitHubRateLimitError,
    GitHubRedirectError,
    GitHubResponseError,
    GitHubTimeoutError,
    GitHubTransportError,
)

API_URL = "https://api.github.test/"
CANONICAL_API_URL = "https://api.github.com/"


def response(
    request: httpx.Request,
    *,
    status: int = 200,
    body: object = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return httpx.Response(status, json=body, headers=headers, request=request)


def test_client_sends_expected_headers_and_returns_json() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response(request, body={"full_name": "acme/widget"})

    with GitHubClient(
        token="mock-credential",
        base_url=API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        result = client.get_json("repos/acme/widget")

    assert result == {"full_name": "acme/widget"}
    assert seen[0].headers["Authorization"] == "Bearer mock-credential"
    assert seen[0].headers["Accept"] == "application/vnd.github+json"
    assert seen[0].headers["X-GitHub-Api-Version"] == GITHUB_API_VERSION
    assert seen[0].method == "GET"


def test_client_can_request_public_data_without_auth_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response(request, body={"id": 1})

    with GitHubClient(
        base_url=API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        assert client.get_json("repos/acme/widget") == {"id": 1}

    assert "Authorization" not in seen[0].headers


def test_client_follows_safe_canonical_github_redirect() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/repos/facebook/react":
            return response(
                request,
                status=301,
                headers={"Location": "https://api.github.com/repositories/10270250"},
            )
        return response(request, body={"full_name": "facebook/react", "id": 10270250})

    with GitHubClient(
        token="mock-credential",
        base_url=CANONICAL_API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        result = client.get_json("repos/facebook/react")

    assert result["full_name"] == "facebook/react"
    assert [request.url.path for request in seen] == [
        "/repos/facebook/react",
        "/repositories/10270250",
    ]
    assert all(request.url.scheme == "https" for request in seen)
    assert all(request.url.host == "api.github.com" for request in seen)
    assert all(request.headers["Authorization"] == "Bearer mock-credential" for request in seen)


def test_client_rejects_external_redirect_without_forwarding_authorization() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response(
            request,
            status=302,
            headers={"Location": "https://attacker.invalid/collect"},
        )

    with GitHubClient(
        token="mock-credential",
        base_url=CANONICAL_API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(GitHubRedirectError):
            client.get_json("repos/facebook/react")

    assert len(seen) == 1
    assert seen[0].headers["Authorization"] == "Bearer mock-credential"


def test_client_rejects_redirect_loop() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return response(
            request,
            status=301,
            headers={"Location": str(request.url)},
        )

    with GitHubClient(
        base_url=CANONICAL_API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(GitHubRedirectError, match="loop"):
            client.get_json("repos/facebook/react")


def test_client_enforces_redirect_limit() -> None:
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        next_path = f"/redirect-{len(requested_paths)}"
        return response(
            request,
            status=302,
            headers={"Location": f"https://api.github.com{next_path}"},
        )

    with GitHubClient(
        base_url=CANONICAL_API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(GitHubRedirectError, match="limit"):
            client.get_json("repos/facebook/react")

    assert requested_paths == [
        "/repos/facebook/react",
        "/redirect-1",
        "/redirect-2",
        "/redirect-3",
    ]


@pytest.mark.parametrize("download_host", ["productionresultssa0.blob.core.windows.net", "results-receiver.actions.githubusercontent.com"])
def test_job_log_download_never_forwards_github_authorization_and_is_bounded(download_host: str) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "api.github.com":
            return response(request, status=302, headers={"Location": f"https://{download_host}/signed?token=temporary"})
        return httpx.Response(200, content=b"abcdefghij", request=request)

    transport = httpx.MockTransport(handler)
    with GitHubClient(token="mock-only-token", base_url=CANONICAL_API_URL, transport=transport) as client:
        text, truncated = client.get_log_text("repos/acme/repo/actions/jobs/3/logs", max_bytes=5)
    assert (text, truncated) == ("abcde", True)
    assert seen[0].headers["Authorization"] == "Bearer mock-only-token"
    assert "Authorization" not in seen[1].headers
    assert seen[1].url.host == download_host


@pytest.mark.parametrize("location", ["http://download.example.test/log", "https://user:pass@download.example.test/log", "https://productionresultssa0.blob.core.windows.net:99999/log", "/relative"])
def test_job_log_download_rejects_unsafe_redirect_locations(location: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return response(request, status=302, headers={"Location": location})
    with GitHubClient(token="mock-token", base_url=CANONICAL_API_URL, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(GitHubRedirectError):
            client.get_log_text("repos/acme/repo/actions/jobs/3/logs")


@pytest.mark.parametrize("host", ["attacker.invalid", "blob.core.windows.net", "actions.githubusercontent.com", "attacker.actions.githubusercontent.com"])
def test_job_log_download_rejects_untrusted_https_hosts(host: str) -> None:
    seen: list[httpx.Request] = []
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response(request, status=302, headers={"Location": f"https://{host}/collect"})
    with GitHubClient(token="mock-token", base_url=CANONICAL_API_URL, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(GitHubRedirectError):
            client.get_log_text("repos/acme/repo/actions/jobs/3/logs")
    assert len(seen) == 1


def test_job_log_second_redirect_is_rejected_without_following_it() -> None:
    seen: list[httpx.Request] = []
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "api.github.com":
            return response(request, status=302, headers={"Location": "https://productionresultssa0.blob.core.windows.net/job"})
        return response(request, status=302, headers={"Location": "https://productionresultssa1.blob.core.windows.net/other"})
    with GitHubClient(token="mock-token", base_url=CANONICAL_API_URL, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(GitHubAPIError) as caught:
            client.get_log_text("repos/acme/repo/actions/jobs/3/logs")
    assert caught.value.status_code == 302
    assert len(seen) == 2
    assert "Authorization" not in seen[1].headers


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (httpx.ReadTimeout, GitHubTimeoutError),
        (httpx.ConnectError, GitHubTransportError),
    ],
)
def test_job_log_timeout_and_transport_errors_are_sanitized(failure, expected) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.github.com":
            return response(request, status=302, headers={"Location": "https://productionresultssa0.blob.core.windows.net/signed-secret"})
        raise failure("signed-secret must not escape", request=request)
    with GitHubClient(token="mock-token", base_url=CANONICAL_API_URL, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(expected) as caught:
            client.get_log_text("repos/acme/repo/actions/jobs/3/logs")
    assert "signed-secret" not in str(caught.value)


def test_job_log_stream_stops_reading_after_a_bounded_chunk() -> None:
    consumed = 0
    class LargeStream(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal consumed
            for _ in range(100_000):
                consumed += 1
                yield b"x"
        def close(self) -> None:
            pass
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.github.com":
            return response(request, status=302, headers={"Location": "https://productionresultssa0.blob.core.windows.net/large"})
        return httpx.Response(200, stream=LargeStream(), request=request)
    with GitHubClient(base_url=CANONICAL_API_URL, transport=httpx.MockTransport(handler)) as client:
        text, truncated = client.get_log_text("repos/acme/repo/actions/jobs/3/logs", max_bytes=20)
    assert len(text.encode()) == 20 and truncated
    assert consumed <= 21
    assert consumed < 102_400


def test_from_environment_reads_token_without_echoing_it(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    monkeypatch.setenv("GITHUB_TOKEN", "mock-env-credential")

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response(request, body={"login": "sample-user"})

    with GitHubClient.from_environment(
        base_url=API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        assert client.get_authenticated_user() == {"login": "sample-user"}

    assert seen[0].url.path == "/user"
    assert seen[0].headers["Authorization"] == "Bearer mock-env-credential"


def test_paginate_follows_github_link_header() -> None:
    pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        pages.append(page)
        if page == 1:
            return response(
                request,
                body=[{"number": 1}, {"number": 2}],
                headers={
                    "Link": (
                        '<https://api.github.test/repos/acme/widget/issues?'
                        'per_page=2&page=2>; rel="next"'
                    )
                },
            )
        return response(request, body=[{"number": 3}])

    with GitHubClient(
        base_url=API_URL,
        per_page=2,
        transport=httpx.MockTransport(handler),
    ) as client:
        result = client.paginate("repos/acme/widget/issues")

    assert [item["number"] for item in result.items] == [1, 2, 3]
    assert pages == [1, 2]
    assert result.pages_fetched == 2
    assert result.truncated is False


def test_paginate_supports_nested_list_and_reports_page_cap() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        return response(
            request,
            body={"workflow_runs": [{"id": page}]},
            headers={
                "Link": (
                    f'<https://api.github.test/repos/acme/widget/actions/runs?'
                    f'per_page=1&page={page + 1}>; rel="next"'
                )
            },
        )

    with GitHubClient(
        base_url=API_URL,
        per_page=1,
        max_pages=1,
        transport=httpx.MockTransport(handler),
    ) as client:
        result = client.paginate(
            "repos/acme/widget/actions/runs", results_key="workflow_runs"
        )

    assert result.items == ({"id": 1},)
    assert result.pages_fetched == 1
    assert result.truncated is True


def test_paginate_rejects_cross_origin_next_link() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return response(
            request,
            body=[1],
            headers={"Link": '<https://attacker.invalid/steal?page=2>; rel="next"'},
        )

    with GitHubClient(
        base_url=API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(GitHubPaginationError):
            client.paginate("repos/acme/widget/issues")


@pytest.mark.parametrize(
    ("status", "expected_error"),
    [
        (401, GitHubAuthenticationError),
        (403, GitHubPermissionError),
        (404, GitHubNotFoundError),
        (503, GitHubAPIError),
    ],
)
def test_http_errors_are_mapped_without_response_body(
    status: int,
    expected_error: type[GitHubClientError],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return response(
            request,
            status=status,
            body={"message": "private response detail must not escape"},
        )

    with GitHubClient(
        base_url=API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(expected_error) as caught:
            client.get_json("repos/acme/widget")

    assert "private response detail" not in str(caught.value)
    assert caught.value.status_code == status


@pytest.mark.parametrize(
    ("status", "headers", "body", "expected_wait"),
    [
        (403, {"Retry-After": "17"}, {"message": "slow down"}, 17),
        (403, {}, {"message": "You have exceeded a secondary rate limit."}, 60),
        (429, {}, {"message": "rate limited"}, 60),
    ],
)
def test_rate_limit_errors_provide_safe_retry_guidance(
    status: int,
    headers: dict[str, str],
    body: dict[str, str],
    expected_wait: int,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return response(request, status=status, headers=headers, body=body)

    with GitHubClient(
        base_url=API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(GitHubRateLimitError) as caught:
            client.get_json("repos/acme/widget")

    assert caught.value.retry_after_seconds == expected_wait
    assert "exceeded a secondary" not in str(caught.value)


def test_primary_limit_uses_reset_header() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return response(
            request,
            status=403,
            headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "9999999999"},
            body={"message": "API rate limit exceeded"},
        )

    with GitHubClient(
        base_url=API_URL,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(GitHubRateLimitError) as caught:
            client.get_json("repos/acme/widget")

    assert caught.value.retry_after_seconds is not None
    assert caught.value.retry_after_seconds > 0


def test_timeout_and_transport_failures_are_sanitized() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("private timeout detail", request=request)

    with GitHubClient(
        base_url=API_URL,
        transport=httpx.MockTransport(timeout_handler),
    ) as client:
        with pytest.raises(GitHubTimeoutError) as caught:
            client.get_json("repos/acme/widget")
    assert "private timeout detail" not in str(caught.value)

    def transport_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("private transport detail", request=request)

    with GitHubClient(
        base_url=API_URL,
        transport=httpx.MockTransport(transport_handler),
    ) as client:
        with pytest.raises(GitHubTransportError) as caught:
            client.get_json("repos/acme/widget")
    assert "private transport detail" not in str(caught.value)


def test_invalid_json_and_invalid_paths_are_rejected_safely() -> None:
    def invalid_json_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"not-json",
            headers={"Content-Type": "application/json"},
            request=request,
        )

    with GitHubClient(
        base_url=API_URL,
        transport=httpx.MockTransport(invalid_json_handler),
    ) as client:
        with pytest.raises(GitHubResponseError, match="invalid JSON"):
            client.get_json("repos/acme/widget")
        with pytest.raises(ValueError, match="relative REST path"):
            client.get_json("../other-host")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"timeout_seconds": 0},
        {"timeout_seconds": 121},
        {"per_page": 0},
        {"per_page": 101},
        {"max_pages": 0},
        {"max_pages": 101},
        {"base_url": "http://api.github.test/"},
    ],
)
def test_client_rejects_unbounded_or_unsafe_configuration(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        GitHubClient(**kwargs)
