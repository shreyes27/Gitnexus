"""GitHub adapter for bounded commit metadata and changed-file analysis."""

from __future__ import annotations

from math import ceil
from typing import Any
from urllib.parse import quote

from gitnexus.core.contracts.commit_impact import CommitChangedFileData, CommitImpactData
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
_MAX_FILES = 300
_MAX_PATCH_PER_FILE = 10_000
_MAX_TOTAL_PATCH = 100_000


class GitHubCommitImpactSource:
    """Fetch commit details through the existing shared GitHub client."""

    def __init__(self, client: GitHubClient) -> None:
        self._client = client

    def get_commit(
        self,
        owner: str,
        repository: str,
        commit_sha: str,
        *,
        max_files: int,
        max_patch_chars_per_file: int,
        max_total_patch_chars: int,
    ) -> CommitImpactData:
        self._validate_limits(max_files, max_patch_chars_per_file, max_total_patch_chars)
        if not isinstance(commit_sha, str) or not 7 <= len(commit_sha) <= 64 or any(
            char not in "0123456789abcdefABCDEF" for char in commit_sha
        ):
            raise ValueError("commit_sha must be a 7–64 character hexadecimal SHA")
        endpoint = self.source_endpoint(owner, repository, commit_sha)
        payload = self._call(lambda: self._client.get_json(endpoint.lstrip("/")), endpoint)
        if not isinstance(payload, dict):
            raise RepositoryDataError("invalid_response", source_endpoint=endpoint)

        raw_file_list = payload.get("files")
        files_available = isinstance(raw_file_list, list)
        if "files" in payload and raw_file_list is not None and not files_available:
            raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
        raw_files: tuple[Any, ...] = ()
        pages_fetched = 0
        files_truncated = False

        # GitHub returns Link pagination for very large commit file lists. The
        # ordinary JSON read retains metadata; use the shared paginator at the
        # documented 300-file boundary, then keep only the caller's bounded set.
        if files_available and len(raw_file_list) >= _MAX_FILES:
            paged = self._call(
                lambda: self._client.paginate(
                    endpoint.lstrip("/"),
                    results_key="files",
                    per_page=_PAGE_SIZE,
                    max_pages=ceil(max_files / _PAGE_SIZE),
                ),
                endpoint,
            )
            if not isinstance(paged, PageResult):
                raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
            raw_files = paged.items
            pages_fetched = paged.pages_fetched
            files_truncated = paged.truncated
        elif files_available:
            pages_fetched = 1
            raw_files = tuple(raw_file_list[:max_files])
            files_truncated = len(raw_file_list) > max_files

        if len(raw_files) > max_files:
            files_truncated = True
        selected_files = raw_files[:max_files]
        file_data: list[CommitChangedFileData] = []
        total_patch_chars = 0
        for raw in selected_files:
            if not isinstance(raw, dict):
                file_data.append(CommitChangedFileData(path=None, status=None))
                continue
            patch = raw.get("patch")
            if patch is not None and not isinstance(patch, str):
                raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
            available_patch = isinstance(patch, str)
            remaining_total = max_total_patch_chars - total_patch_chars
            allowed_chars = min(max_patch_chars_per_file, max(0, remaining_total))
            patch_chars = min(len(patch), allowed_chars) if available_patch else 0
            patch_truncated = available_patch and len(patch) > allowed_chars
            total_patch_chars += patch_chars
            status = raw.get("status")
            if status == "removed":
                status = "deleted"
            file_data.append(
                CommitChangedFileData(
                    path=raw.get("filename"),
                    previous_path=raw.get("previous_filename"),
                    status=status,
                    additions=raw.get("additions"),
                    deletions=raw.get("deletions"),
                    changes=raw.get("changes"),
                    patch_chars=patch_chars,
                    patch_available=available_patch,
                    patch_truncated=patch_truncated,
                )
            )

        commit = payload.get("commit")
        if not isinstance(commit, dict):
            raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
        author = commit.get("author")
        committer = commit.get("committer")
        stats = payload.get("stats")
        if not isinstance(author, dict) or not isinstance(committer, dict):
            author, committer = {}, {}
        if stats is not None and not isinstance(stats, dict):
            raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
        stats = stats or {}
        parents = payload.get("parents")
        if not isinstance(parents, list):
            raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
        bounded_parents = parents[:21]
        if any(
            not isinstance(parent, dict) or not isinstance(parent.get("sha"), str)
            for parent in bounded_parents
        ):
            raise RepositoryDataError("invalid_response", source_endpoint=endpoint)
        return CommitImpactData(
            endpoint=endpoint,
            sha=payload.get("sha"),
            html_url=payload.get("html_url"),
            message=commit.get("message"),
            author_date=author.get("date"),
            committer_date=committer.get("date"),
            parents=tuple(parent["sha"] for parent in bounded_parents),
            files=tuple(file_data),
            files_available=files_available,
            pages_fetched=pages_fetched,
            files_truncated=files_truncated,
            file_limit=max_files,
            additions=stats.get("additions"),
            deletions=stats.get("deletions"),
            changes=stats.get("total"),
        )

    @staticmethod
    def source_endpoint(owner: str, repository: str, commit_sha: str) -> str:
        return (
            f"/repos/{quote(owner, safe='')}/{quote(repository, safe='')}/commits/"
            f"{quote(commit_sha, safe='')}"
        )

    @staticmethod
    def _validate_limits(max_files: int, per_file: int, total: int) -> None:
        for name, value, maximum in (
            ("max_files", max_files, _MAX_FILES),
            ("max_patch_chars_per_file", per_file, _MAX_PATCH_PER_FILE),
            ("max_total_patch_chars", total, _MAX_TOTAL_PATCH),
        ):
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
