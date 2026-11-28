"""GitHub-backed data source for repo_health_check.

This adapter delegates all requests, authentication, timeouts, and pagination
to the shared GitHubClient and translates its errors to core-safe categories.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from gitnexus.core.contracts.errors import RepositoryDataError
from gitnexus.core.contracts.repo_health import (
    RepoHealthData,
    RepoHealthPage,
    RepoHealthResource,
)
from gitnexus.integrations.github.client import (
    GitHubAPIError,
    GitHubAuthenticationError,
    GitHubClient,
    GitHubClientError,
    GitHubNotFoundError,
    GitHubPaginationError,
    GitHubPermissionError,
    GitHubRateLimitError,
    GitHubResponseError,
    GitHubTimeoutError,
    GitHubTransportError,
    PageResult,
)

_RECENT_COMMIT_PAGE_SIZE = 10
_RECENT_COMMIT_MAX_PAGES = 2
_RECENT_COMMIT_SAMPLE_LIMIT = _RECENT_COMMIT_PAGE_SIZE * _RECENT_COMMIT_MAX_PAGES


class GitHubRepositoryHealthSource:
    """Narrow repository-health data adapter over the existing GitHub client."""

    def __init__(self, client: GitHubClient) -> None:
        self._client = client

    def get_repository(self, owner: str, repository: str) -> RepoHealthData[dict[str, Any]]:
        endpoint = self.source_endpoint("repository", owner, repository)
        result = self._call(lambda: self._client.get_json(endpoint.lstrip("/")), endpoint)
        return RepoHealthData(endpoint, self._require_object(result, endpoint))

    def get_tree(
        self, owner: str, repository: str, branch: str
    ) -> RepoHealthData[dict[str, Any]]:
        endpoint = self.source_endpoint("tree", owner, repository, ref=branch)
        result = self._call(
            lambda: self._client.get_json(endpoint.lstrip("/"), params={"recursive": 1}),
            endpoint,
        )
        return RepoHealthData(endpoint, self._require_object(result, endpoint))

    def get_languages(self, owner: str, repository: str) -> RepoHealthData[dict[str, int]]:
        endpoint = self.source_endpoint("languages", owner, repository)
        result = self._call(lambda: self._client.get_json(endpoint.lstrip("/")), endpoint)
        if not isinstance(result, dict) or any(
            not isinstance(name, str)
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
            for name, size in result.items()
        ):
            raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
        return RepoHealthData(endpoint, result)

    def get_recent_commits(
        self, owner: str, repository: str, branch: str
    ) -> RepoHealthData[RepoHealthPage]:
        endpoint = self.source_endpoint("commits", owner, repository)
        result = self._call(
            lambda: self._client.paginate(
                endpoint.lstrip("/"),
                params={"sha": branch},
                per_page=_RECENT_COMMIT_PAGE_SIZE,
                max_pages=_RECENT_COMMIT_MAX_PAGES,
            ),
            endpoint,
        )
        if not isinstance(result, PageResult):
            raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
        return RepoHealthData(
            endpoint,
            RepoHealthPage(
                result.items,
                result.pages_fetched,
                result.truncated,
                sample_limit=_RECENT_COMMIT_SAMPLE_LIMIT,
            ),
        )

    @staticmethod
    def source_endpoint(
        resource: RepoHealthResource,
        owner: str,
        repository: str,
        *,
        ref: str | None = None,
    ) -> str:
        """Return source provenance without making a request."""
        repo = GitHubRepositoryHealthSource._repo_path(owner, repository)
        suffixes = {
            "repository": "",
            "tree": f"/git/trees/{quote(ref, safe='')}" if ref else "/git/trees/{default_branch}",
            "languages": "/languages",
            "commits": "/commits",
        }
        return f"/{repo}{suffixes[resource]}"

    @staticmethod
    def _repo_path(owner: str, repository: str) -> str:
        return f"repos/{quote(owner, safe='')}/{quote(repository, safe='')}"

    @staticmethod
    def _require_object(value: Any, endpoint: str) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
        return value

    @staticmethod
    def _call(operation: Any, endpoint: str) -> Any:
        try:
            return operation()
        except GitHubAuthenticationError:
            raise RepositoryDataError("authentication_required", source_endpoint=endpoint) from None
        except GitHubPermissionError:
            raise RepositoryDataError("permission_denied", source_endpoint=endpoint) from None
        except GitHubNotFoundError:
            raise RepositoryDataError("not_found", source_endpoint=endpoint) from None
        except GitHubRateLimitError as error:
            raise RepositoryDataError(
                "rate_limited",
                retry_after_seconds=error.retry_after_seconds,
                source_endpoint=endpoint,
            ) from None
        except GitHubTimeoutError:
            raise RepositoryDataError("timeout", source_endpoint=endpoint) from None
        except GitHubTransportError:
            raise RepositoryDataError("transport_error", source_endpoint=endpoint) from None
        except GitHubPaginationError:
            raise RepositoryDataError("pagination_error", source_endpoint=endpoint) from None
        except GitHubResponseError:
            raise RepositoryDataError("invalid_response", source_endpoint=endpoint) from None
        except GitHubAPIError as error:
            category = "empty_or_unavailable" if error.status_code == 409 else "provider_error"
            raise RepositoryDataError(category, source_endpoint=endpoint) from None
        except GitHubClientError:
            raise RepositoryDataError("provider_error", source_endpoint=endpoint) from None
