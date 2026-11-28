"""Read-only GitHub REST API client."""

from gitnexus.integrations.github.client import (
    GITHUB_API_VERSION,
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

__all__ = [
    "GITHUB_API_VERSION",
    "GitHubAPIError",
    "GitHubAuthenticationError",
    "GitHubClient",
    "GitHubClientError",
    "GitHubNotFoundError",
    "GitHubPaginationError",
    "GitHubPermissionError",
    "GitHubRateLimitError",
    "GitHubResponseError",
    "GitHubTimeoutError",
    "GitHubTransportError",
    "PageResult",
]
