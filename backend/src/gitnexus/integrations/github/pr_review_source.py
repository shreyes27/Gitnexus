"""GitHub adapter for bounded read-only pull request review inputs."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from gitnexus.core.contracts.errors import RepositoryDataError
from gitnexus.core.contracts.pr_review import PRReviewFileData, PRReviewFilePage, PRReviewMetadata
from gitnexus.integrations.github.client import (
    GitHubAPIError, GitHubAuthenticationError, GitHubClient, GitHubClientError,
    GitHubNotFoundError, GitHubPaginationError, GitHubPermissionError,
    GitHubRateLimitError, GitHubResponseError, GitHubTimeoutError,
    GitHubTransportError, PageResult,
)

_MAX_FILES = 100
_MAX_PATCH_PER_FILE = 10_000
_MAX_TOTAL_PATCH = 100_000


class GitHubPRReviewSource:
    """Translate provider responses while delegating transport to GitHubClient."""

    def __init__(self, client: GitHubClient) -> None:
        self._client = client

    def get_pull_request(self, owner: str, repository: str, pull_number: int,
                         *, timeout_seconds: float) -> PRReviewMetadata:
        endpoint = self.metadata_endpoint(owner, repository, pull_number)
        payload = self._call(lambda: self._client.get_json(endpoint.lstrip("/"), timeout_seconds=timeout_seconds), endpoint)
        if not isinstance(payload, dict):
            raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
        base = payload.get("base")
        head = payload.get("head")
        base_sha = base.get("sha") if isinstance(base, dict) else None
        head_sha = head.get("sha") if isinstance(head, dict) else None
        return PRReviewMetadata(
            endpoint=endpoint, number=payload.get("number"), html_url=payload.get("html_url"),
            title=payload.get("title"), state=payload.get("state"), draft=payload.get("draft"),
            merged=payload.get("merged"), base_sha=base_sha, head_sha=head_sha,
            changed_files=payload.get("changed_files"), additions=payload.get("additions"),
            deletions=payload.get("deletions"),
        )

    def list_pull_request_files(self, owner: str, repository: str, pull_number: int, *,
                                max_files: int, max_patch_chars_per_file: int,
                                max_total_patch_chars: int, timeout_seconds: float) -> PRReviewFilePage:
        self._validate_limits(max_files, max_patch_chars_per_file, max_total_patch_chars)
        endpoint = self.files_endpoint(owner, repository, pull_number)
        # A single bounded page preserves partial results and surfaces a Link
        # continuation as truncation; the core never receives unbounded data.
        paged = self._call(lambda: self._client.paginate(
            endpoint.lstrip("/"), per_page=max_files, max_pages=1, timeout_seconds=timeout_seconds,
        ), endpoint)
        if not isinstance(paged, PageResult):
            raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
        result: list[PRReviewFileData] = []
        total = 0
        for raw in paged.items[:max_files]:
            if not isinstance(raw, dict):
                result.append(PRReviewFileData(path=None, status=None))
                continue
            patch = raw.get("patch")
            if patch is not None and not isinstance(patch, str):
                raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
            available = isinstance(patch, str)
            original_size = len(patch) if available else 0
            room = max(0, max_total_patch_chars - total)
            allowed = min(max_patch_chars_per_file, room)
            bounded = patch[:allowed] if available else None
            used = len(bounded) if available else 0
            total += used
            result.append(PRReviewFileData(
                path=raw.get("filename"), status=raw.get("status"),
                previous_path=raw.get("previous_filename"), additions=raw.get("additions"),
                deletions=raw.get("deletions"), changes=raw.get("changes"), patch=bounded,
                patch_available=available,
                patch_truncated=available and original_size > allowed,
                patch_chars=used,
            ))
        return PRReviewFilePage(
            endpoint=endpoint, files=tuple(result), pages_fetched=paged.pages_fetched,
            truncated=paged.truncated or len(paged.items) > max_files,
            file_limit=max_files, files_available=True,
        )

    @staticmethod
    def metadata_endpoint(owner: str, repository: str, pull_number: int) -> str:
        return f"/repos/{quote(owner, safe='')}/{quote(repository, safe='')}/pulls/{pull_number}"

    @staticmethod
    def files_endpoint(owner: str, repository: str, pull_number: int) -> str:
        return f"/repos/{quote(owner, safe='')}/{quote(repository, safe='')}/pulls/{pull_number}/files"

    @staticmethod
    def _validate_limits(files: int, per_file: int, total: int) -> None:
        for name, value, maximum in (("max_files", files, _MAX_FILES),
                                     ("max_patch_chars_per_file", per_file, _MAX_PATCH_PER_FILE),
                                     ("max_total_patch_chars", total, _MAX_TOTAL_PATCH)):
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
                raise ValueError(f"{name} must be an integer between 1 and {maximum}")

    @staticmethod
    def _call(operation, endpoint: str) -> Any:
        try:
            return operation()
        except GitHubAuthenticationError:
            raise RepositoryDataError("authentication_required", source_endpoint=endpoint) from None
        except GitHubPermissionError:
            raise RepositoryDataError("permission_denied", source_endpoint=endpoint) from None
        except GitHubNotFoundError:
            raise RepositoryDataError("not_found", source_endpoint=endpoint) from None
        except GitHubRateLimitError as error:
            raise RepositoryDataError("rate_limited", retry_after_seconds=error.retry_after_seconds,
                                      source_endpoint=endpoint) from None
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
