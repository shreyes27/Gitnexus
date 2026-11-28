"""Read-only GitHub Actions data source implemented through GitHubClient."""
from __future__ import annotations

from urllib.parse import quote
from typing import Any

from gitnexus.core.contracts.ci_failure import CIFailureData, CIFailureLogData
from gitnexus.core.contracts.errors import RepositoryDataError
from gitnexus.integrations.github.client import (
    GitHubAPIError, GitHubAuthenticationError, GitHubClient, GitHubClientError,
    GitHubNotFoundError, GitHubPaginationError, GitHubPermissionError,
    GitHubRateLimitError, GitHubResponseError, GitHubTimeoutError,
    GitHubTransportError,
)


class GitHubCIFailureSource:
    def __init__(self, client: GitHubClient) -> None:
        self._client = client

    def list_runs(self, owner: str, repository: str, *, limit: int, timeout_seconds: float) -> CIFailureData:
        self._limit(limit, 50)
        endpoint = self._repo(owner, repository) + "/actions/runs"
        page = self._call(lambda: self._client.paginate(endpoint, params={"per_page": limit}, results_key="workflow_runs", per_page=limit, max_pages=1, timeout_seconds=timeout_seconds), endpoint)
        # Shared GitHubClient pagination is the only pagination implementation.
        runs = tuple(self._run(item) for item in page.items[:limit])
        return CIFailureData(runs, page.truncated or len(page.items) > limit, page.pages_fetched)

    def get_jobs(self, owner: str, repository: str, run_id: int, *, limit: int, timeout_seconds: float) -> tuple[tuple[Any, ...], bool]:
        self._limit(limit, 50)
        if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
            raise ValueError("run_id must be a positive integer")
        endpoint = f"{self._repo(owner, repository)}/actions/runs/{run_id}/jobs"
        page = self._call(lambda: self._client.paginate(endpoint, params={"per_page": limit}, results_key="jobs", per_page=limit, max_pages=1, timeout_seconds=timeout_seconds), endpoint)
        jobs = tuple(self._job(item) for item in page.items[:limit])
        return jobs, page.truncated or len(page.items) > limit

    def get_job_log(self, owner: str, repository: str, job_id: int, *, max_bytes: int, timeout_seconds: float) -> CIFailureLogData:
        if isinstance(job_id, bool) or not isinstance(job_id, int) or job_id <= 0:
            raise ValueError("job_id must be a positive integer")
        endpoint = f"{self._repo(owner, repository)}/actions/jobs/{job_id}/logs"
        try:
            text, truncated = self._client.get_log_text(endpoint, max_bytes=max_bytes, timeout_seconds=timeout_seconds)
            return CIFailureLogData(text, truncated, True)
        except GitHubNotFoundError:
            return CIFailureLogData("", False, False, "log_unavailable_or_expired")
        except GitHubPermissionError:
            return CIFailureLogData("", False, False, "permission_denied")
        except GitHubClientError as error:
            self._raise(error, endpoint)
        raise AssertionError("unreachable")

    @staticmethod
    def _run(raw: Any) -> Any:
        if not isinstance(raw, dict):
            return raw
        return {"id": raw.get("id"), "name": raw.get("name"), "status": raw.get("status"), "conclusion": raw.get("conclusion"), "html_url": raw.get("html_url"), "run_number": raw.get("run_number"), "event": raw.get("event"), "created_at": raw.get("created_at"), "updated_at": raw.get("updated_at")}

    @staticmethod
    def _job(raw: Any) -> Any:
        if not isinstance(raw, dict):
            return raw
        steps = raw.get("steps")
        steps_truncated = isinstance(steps, list) and len(steps) > 1_000
        if isinstance(steps, list):
            steps = tuple({"name": step.get("name"), "status": step.get("status"), "conclusion": step.get("conclusion"), "number": step.get("number")} if isinstance(step, dict) else step for step in steps[:1_000])
        return {"id": raw.get("id"), "name": raw.get("name"), "status": raw.get("status"), "conclusion": raw.get("conclusion"), "steps": steps, "steps_truncated": steps_truncated}

    @staticmethod
    def _repo(owner: str, repository: str) -> str:
        return f"repos/{quote(owner, safe='')}/{quote(repository, safe='')}"

    @staticmethod
    def _limit(value: int, maximum: int) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
            raise ValueError(f"limit must be between 1 and {maximum}")

    def _call(self, operation, endpoint: str):
        try:
            return operation()
        except GitHubClientError as error:
            self._raise(error, endpoint)

    @staticmethod
    def _raise(error: GitHubClientError, endpoint: str) -> None:
        if isinstance(error, GitHubAuthenticationError): category = "authentication_required"
        elif isinstance(error, GitHubPermissionError): category = "permission_denied"
        elif isinstance(error, GitHubNotFoundError): category = "not_found"
        elif isinstance(error, GitHubRateLimitError):
            raise RepositoryDataError("rate_limited", retry_after_seconds=error.retry_after_seconds, source_endpoint=endpoint) from None
        elif isinstance(error, GitHubTimeoutError): category = "timeout"
        elif isinstance(error, GitHubTransportError): category = "transport_error"
        elif isinstance(error, GitHubPaginationError): category = "pagination_error"
        elif isinstance(error, GitHubResponseError): category = "invalid_response"
        elif isinstance(error, GitHubAPIError): category = "provider_error"
        else: category = "provider_error"
        raise RepositoryDataError(category, source_endpoint=endpoint) from None
