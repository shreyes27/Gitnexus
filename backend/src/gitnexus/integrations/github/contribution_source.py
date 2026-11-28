"""GitHub adapter for bounded read-only contribution history."""

from __future__ import annotations

from math import ceil
from urllib.parse import quote

from gitnexus.core.contracts.contribution import ContributionCommitPage
from gitnexus.core.contracts.errors import RepositoryDataError
from gitnexus.integrations.github.client import (
    GitHubAPIError, GitHubAuthenticationError, GitHubClient, GitHubClientError,
    GitHubNotFoundError, GitHubPaginationError, GitHubPermissionError,
    GitHubRateLimitError, GitHubResponseError, GitHubTimeoutError,
    GitHubTransportError, PageResult,
)

_PAGE_SIZE = 100
_MAX_COMMITS = 1_000
_MAX_PAGES = 10


class GitHubContributionSource:
    """Fetch bounded commit records through the shared GitHub REST client."""

    def __init__(self, client: GitHubClient) -> None:
        self._client = client

    def list_commits(
        self,
        owner: str,
        repository: str,
        *,
        since: str,
        until: str,
        max_commits: int,
        max_pages: int,
        timeout_seconds: float,
    ) -> ContributionCommitPage:
        self._validate_limits(max_commits, max_pages)
        endpoint = self.source_endpoint(owner, repository)
        per_page = min(_PAGE_SIZE, max_commits)
        page_cap = min(max_pages, ceil(max_commits / per_page))
        try:
            result = self._client.paginate(
                endpoint.lstrip("/"),
                params={"since": since, "until": until},
                per_page=per_page,
                max_pages=page_cap,
                timeout_seconds=timeout_seconds,
            )
        except GitHubAPIError as error:
            # GitHub returns 409 Conflict when commit history cannot be listed
            # (commonly an uninitialized/empty repository). The response body
            # is intentionally not inspected or surfaced.
            if error.status_code == 409 and error.partial_result is None:
                return ContributionCommitPage(
                    endpoint, (), 0, False, max_commits, "empty_or_unavailable"
                )
            partial = self._partial_page(error, endpoint, max_commits)
            if partial is not None:
                return partial
            raise self._translate(error, endpoint) from None
        except GitHubClientError as error:
            partial = self._partial_page(error, endpoint, max_commits)
            if partial is not None:
                return partial
            raise self._translate(error, endpoint) from None
        if not isinstance(result, PageResult) or not isinstance(result.items, tuple):
            raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
        items = result.items[:max_commits]
        return ContributionCommitPage(
            endpoint=endpoint,
            items=items,
            pages_fetched=result.pages_fetched,
            truncated=result.truncated or len(result.items) > max_commits,
            commit_limit=max_commits,
        )

    @staticmethod
    def source_endpoint(owner: str, repository: str) -> str:
        return f"/repos/{quote(owner, safe='')}/{quote(repository, safe='')}/commits"

    @staticmethod
    def _validate_limits(max_commits: int, max_pages: int) -> None:
        if isinstance(max_commits, bool) or not isinstance(max_commits, int) or not 1 <= max_commits <= _MAX_COMMITS:
            raise ValueError(f"max_commits must be an integer between 1 and {_MAX_COMMITS}")
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or not 1 <= max_pages <= _MAX_PAGES:
            raise ValueError(f"max_pages must be an integer between 1 and {_MAX_PAGES}")

    @staticmethod
    def _translate(error: GitHubClientError, endpoint: str) -> RepositoryDataError:
        if isinstance(error, GitHubAuthenticationError):
            category = "authentication_required"
        elif isinstance(error, GitHubPermissionError):
            category = "permission_denied"
        elif isinstance(error, GitHubNotFoundError):
            category = "not_found"
        elif isinstance(error, GitHubRateLimitError):
            return RepositoryDataError(
                "rate_limited", retry_after_seconds=error.retry_after_seconds,
                source_endpoint=endpoint,
            )
        elif isinstance(error, GitHubTimeoutError):
            category = "timeout"
        elif isinstance(error, GitHubTransportError):
            category = "transport_error"
        elif isinstance(error, GitHubPaginationError):
            category = "pagination_error"
        elif isinstance(error, GitHubResponseError):
            category = "invalid_response"
        else:
            category = "provider_error"
        return RepositoryDataError(category, source_endpoint=endpoint)

    @classmethod
    def _partial_page(
        cls, error: GitHubClientError, endpoint: str, max_commits: int
    ) -> ContributionCommitPage | None:
        partial = error.partial_result
        if not isinstance(partial, PageResult) or partial.pages_fetched < 1:
            return None
        translated = cls._translate(error, endpoint)
        return ContributionCommitPage(
            endpoint=endpoint,
            items=partial.items[:max_commits],
            pages_fetched=partial.pages_fetched,
            truncated=True,
            commit_limit=max_commits,
            provider_error_category=translated.category,
            retry_after_seconds=translated.retry_after_seconds,
        )
