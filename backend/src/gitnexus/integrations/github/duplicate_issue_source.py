"""GitHub issues adapter for duplicate_issue_detector."""

from __future__ import annotations

from math import ceil
from urllib.parse import quote

from gitnexus.core.contracts.duplicate_issues import DuplicateIssueDataPage
from gitnexus.core.contracts.errors import RepositoryDataError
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

_PAGE_SIZE = 100
_MAX_ISSUES = 200


class GitHubDuplicateIssueSource:
    """Fetch a bounded, paginated issue sample through the shared client."""

    def __init__(self, client: GitHubClient) -> None:
        self._client = client

    def get_issues(self, owner: str, repository: str, *, limit: int) -> DuplicateIssueDataPage:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_ISSUES:
            raise ValueError("limit must be an integer between 1 and 200")
        endpoint = self.source_endpoint(owner, repository)
        page_size = min(limit, _PAGE_SIZE)
        page_cap = ceil(limit / page_size)
        result = self._call(
            lambda: self._client.paginate(
                endpoint.split("?", 1)[0].lstrip("/"),
                params={"state": "all"},
                per_page=page_size,
                max_pages=page_cap,
            ),
            endpoint,
        )
        if not isinstance(result, PageResult):
            raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
        items = result.items[:limit]
        return DuplicateIssueDataPage(
            items=items,
            endpoint=endpoint,
            pages_fetched=result.pages_fetched,
            truncated=result.truncated or len(result.items) > limit,
            fetch_limit=limit,
        )

    @staticmethod
    def source_endpoint(owner: str, repository: str) -> str:
        return (
            f"/repos/{quote(owner, safe='')}/{quote(repository, safe='')}/issues"
            "?state=all"
        )

    @staticmethod
    def _call(operation, endpoint: str) -> PageResult:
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
                "rate_limited", retry_after_seconds=error.retry_after_seconds,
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
        except GitHubAPIError:
            raise RepositoryDataError("provider_error", source_endpoint=endpoint) from None
        except GitHubClientError:
            raise RepositoryDataError("provider_error", source_endpoint=endpoint) from None
