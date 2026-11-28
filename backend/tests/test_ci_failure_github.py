from __future__ import annotations

import httpx
import pytest

from gitnexus.core.contracts.ci_failure import CIFailureRequest
from gitnexus.core.contracts.errors import CIFailureError
from gitnexus.core.services.ci_failure_diagnoser import ci_failure_diagnoser
from gitnexus.integrations.github.ci_failure_source import GitHubCIFailureSource
from gitnexus.integrations.github.client import GitHubClient


BASE = "https://api.github.test/"


def test_github_adapter_uses_shared_client_for_runs_jobs_and_safe_job_logs():
    seen = []

    def handler(request):
        seen.append(request)
        path = request.url.path
        if path.endswith("/actions/runs"):
            return httpx.Response(200, json={"workflow_runs": [{"id": 7, "name": "CI", "status": "completed", "conclusion": "failure", "html_url": "https://github.com/acme/repo/actions/runs/7"}]}, request=request)
        if path.endswith("/actions/runs/7/jobs"):
            return httpx.Response(200, json={"jobs": [{"id": 8, "name": "tests", "status": "completed", "conclusion": "failure", "steps": [{"name": "pytest", "number": 1, "status": "completed", "conclusion": "failure"}]}]}, request=request)
        if path.endswith("/actions/jobs/8/logs"):
            return httpx.Response(302, headers={"Location": "https://productionresultssa0.blob.core.windows.net/job.txt"}, request=request)
        return httpx.Response(200, content=b"Error: AssertionError\nProcess completed with exit code 1", request=request)

    with GitHubClient("mock-token", base_url=BASE, transport=httpx.MockTransport(handler)) as client:
        report = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), GitHubCIFailureSource(client))
    assert len(report.findings) == 1
    assert report.findings[0].possible_explanations[0].startswith("The log reports a failed assertion")
    assert [r.url.path for r in seen] == ["/repos/acme/repo/actions/runs", "/repos/acme/repo/actions/runs/7/jobs", "/repos/acme/repo/actions/jobs/8/logs", "/job.txt"]
    assert all(r.headers.get("Authorization") == "Bearer mock-token" for r in seen[:3])
    assert "Authorization" not in seen[3].headers
    assert all(r.method == "GET" for r in seen)


@pytest.mark.parametrize(("status", "category"), [(401, "authentication_required"), (403, "permission_denied"), (404, "not_found"), (429, "rate_limited"), (503, "provider_error")])
def test_provider_errors_are_mapped_without_response_body(status, category):
    def handler(request):
        return httpx.Response(status, json={"message": "private response text"}, headers={"Retry-After": "22"} if status == 429 else {}, request=request)
    with GitHubClient(base_url=BASE, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CIFailureError) as caught:
            ci_failure_diagnoser(CIFailureRequest("acme", "repo"), GitHubCIFailureSource(client))
    assert getattr(caught.value, "category", None) == category
    assert "private response text" not in str(caught.value)
    if status == 429:
        assert caught.value.retry_after_seconds == 22


def test_pagination_is_delegated_and_bounded():
    seen = []
    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"workflow_runs": []}, headers={"Link": '<https://api.github.test/repos/acme/repo/actions/runs?page=2>; rel="next"'}, request=request)
    with GitHubClient(base_url=BASE, transport=httpx.MockTransport(handler)) as client:
        data = GitHubCIFailureSource(client).list_runs("acme", "repo", limit=5, timeout_seconds=3)
    assert len(seen) == 1 and data.runs_truncated is True
    assert seen[0].url.params["per_page"] == "5"


@pytest.mark.parametrize(("log_status", "expected"), [(404, "unavailable"), (410, "unavailable"), (403, "unavailable")])
def test_missing_expired_and_forbidden_job_logs_are_partial_and_safe(log_status, expected):
    def handler(request):
        path = request.url.path
        if path.endswith("/actions/runs"):
            payload = {"workflow_runs": [{"id": 7, "name": "CI", "status": "completed", "conclusion": "failure", "html_url": "https://github.com/acme/repo/actions/runs/7"}]}
            return httpx.Response(200, json=payload, request=request)
        if path.endswith("/actions/runs/7/jobs"):
            payload = {"jobs": [{"id": 8, "name": "tests", "status": "completed", "conclusion": "failure", "steps": [{"name": "pytest", "number": 1, "status": "completed", "conclusion": "failure"}]}]}
            return httpx.Response(200, json=payload, request=request)
        return httpx.Response(log_status, json={"message": "private log detail"}, request=request)
    with GitHubClient(base_url=BASE, transport=httpx.MockTransport(handler)) as client:
        report = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), GitHubCIFailureSource(client))
    assert len(report.findings) == 1
    assert report.findings[0].log_status == expected
    assert report.findings[0].excerpts == ()
    assert report.findings[0].possible_explanations == ()
    assert "private log detail" not in repr(report.to_dict())
    assert report.provider_error is None
