"""Deterministic, path-based analysis of directly changed commit files."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Protocol
from urllib.parse import urlsplit

from gitnexus.core.contracts.commit_impact import (
    CommitChangedFile,
    CommitChangedFileData,
    CommitFileEvidence,
    CommitImpactArea,
    CommitImpactData,
    CommitImpactReport,
    CommitImpactRequest,
)
from gitnexus.core.contracts.errors import CommitImpactError, RepositoryDataError


class CommitImpactDataSource(Protocol):
    """Provider-neutral port for one commit and a bounded changed-file sample."""

    def get_commit(
        self,
        owner: str,
        repository: str,
        commit_sha: str,
        *,
        max_files: int,
        max_patch_chars_per_file: int,
        max_total_patch_chars: int,
    ) -> CommitImpactData: ...


_MAX_MESSAGE_CHARS = 4_000
_MAX_PATH_CHARS = 1_024
_MAX_URL_CHARS = 2_048
_MAX_PARENTS = 20
_MAX_STAT = 2**63 - 1
_STATUSES = {"added", "modified", "deleted", "renamed", "copied", "changed"}


def commit_impact_analyzer(
    request: CommitImpactRequest, source: CommitImpactDataSource
) -> CommitImpactReport:
    """Describe direct commit changes and conservative path-based areas."""
    try:
        data = source.get_commit(
            request.owner,
            request.repository,
            request.commit_sha,
            max_files=request.max_files,
            max_patch_chars_per_file=request.max_patch_chars_per_file,
            max_total_patch_chars=request.max_total_patch_chars,
        )
    except RepositoryDataError as error:
        raise CommitImpactError(
            error.category,
            "Commit data could not be retrieved.",
            retry_after_seconds=error.retry_after_seconds,
        ) from None
    if not _valid_source_result(data, request):
        raise CommitImpactError("invalid_response", "Commit provider returned an invalid bounded response.")

    sha = data.sha.lower()
    if not sha.startswith(request.commit_sha.lower()):
        raise CommitImpactError("invalid_response", "Commit response did not match the requested SHA.")
    if not _safe_https_url(data.html_url):
        raise CommitImpactError("invalid_response", "Commit response did not include a valid HTTPS URL.")
    if not isinstance(data.message, str):
        raise CommitImpactError("invalid_response", "Commit response did not include a valid message.")

    limitations: list[str] = []
    message = data.message[:_MAX_MESSAGE_CHARS]
    if len(data.message) > _MAX_MESSAGE_CHARS:
        limitations.append(f"Commit message was truncated to {_MAX_MESSAGE_CHARS} characters.")
    author_date = _safe_date(data.author_date)
    committer_date = _safe_date(data.committer_date)
    if author_date is None or committer_date is None:
        limitations.append("Author or committer timestamp was not provided in a valid timezone-aware format.")
    if data.files_truncated:
        limitations.append(f"Changed-file data is incomplete at the configured {request.max_files}-file limit or provider pagination cap.")
    if not data.files_available:
        limitations.append("GitHub did not return a changed-file list; no file-level impact areas were inferred.")

    parents, parents_truncated = _validated_parents(data.parents)
    if parents is None:
        raise CommitImpactError("invalid_response", "Commit response contained invalid parent metadata.")
    if parents_truncated:
        limitations.append(f"Parent metadata is limited to the first {_MAX_PARENTS} parent SHAs.")
    if len(parents) > 1:
        limitations.append("This is a merge commit; changed-file data follows GitHub's commit response and is not compared separately against each parent.")

    total_patch_chars = 0
    changed_files: list[CommitChangedFile] = []
    skipped_files = 0
    if data.files_available:
        for raw_file in data.files:
            parsed = _parse_file(raw_file, request)
            if parsed is None:
                skipped_files += 1
                continue
            total_patch_chars += parsed[0]
            file_change = parsed[1]
            if total_patch_chars > request.max_total_patch_chars:
                raise CommitImpactError("invalid_response", "Commit source exceeded the configured aggregate patch limit.")
            changed_files.append(file_change)
    if skipped_files:
        limitations.append(f"{skipped_files} malformed changed-file entries were excluded.")
    if any(item.patch_status == "truncated" for item in changed_files):
        limitations.append("One or more returned patches were truncated by the per-file or aggregate patch-character limit.")
    if any(item.patch_status == "not_returned" for item in changed_files):
        limitations.append("One or more files had no patch text; binary content and omitted patch data cannot be distinguished from this response.")
    if any(item.status == "renamed" and item.previous_path is None for item in changed_files):
        limitations.append("A renamed file was returned without its previous path; only its current path can be grouped.")
    if any(
        value is None
        for item in changed_files
        for value in (item.additions, item.deletions, item.changes)
    ):
        limitations.append("Per-file additions, deletions, or change counts were unavailable for one or more files; null is not interpreted as zero.")
    if data.pages_fetched > 1:
        limitations.append(f"Changed-file details were retrieved across {data.pages_fetched} bounded pages.")

    commit_additions = _stat(data.additions)
    commit_deletions = _stat(data.deletions)
    commit_changes = _stat(data.changes)
    if any(value is not None for value in (data.additions, data.deletions, data.changes)) and all(
        value is None for value in (commit_additions, commit_deletions, commit_changes)
    ):
        limitations.append("Commit-level change statistics were invalid and are omitted.")
    if any(value is None for value in (commit_additions, commit_deletions, commit_changes)):
        limitations.append("One or more commit-level change statistics were not provided.")

    areas = _group_areas(changed_files, sha, data.html_url)
    return CommitImpactReport(
        tool="commit_impact_analyzer",
        repository=f"{request.owner}/{request.repository}",
        commit_sha=sha,
        commit_url=data.html_url,
        message=message,
        author_date=author_date,
        committer_date=committer_date,
        parent_shas=parents,
        is_merge_commit=len(parents) > 1,
        commit_additions=commit_additions,
        commit_deletions=commit_deletions,
        commit_changes=commit_changes,
        directly_changed_files=tuple(changed_files),
        potentially_impacted_areas=areas,
        source_endpoint=data.endpoint,
        pages_fetched=data.pages_fetched,
        file_limit=request.max_files,
        files_truncated=data.files_truncated or bool(skipped_files),
        files_available=data.files_available,
        limitations=tuple(limitations),
    )


def _valid_source_result(data: CommitImpactData, request: CommitImpactRequest) -> bool:
    return (
        isinstance(data, CommitImpactData)
        and isinstance(data.endpoint, str)
        and 1 <= len(data.endpoint) <= _MAX_URL_CHARS
        and not any(ord(char) < 32 or ord(char) == 127 for char in data.endpoint)
        and isinstance(data.sha, str)
        and 7 <= len(data.sha) <= 64
        and all(char in "0123456789abcdefABCDEF" for char in data.sha)
        and isinstance(data.files, tuple)
        and len(data.files) <= request.max_files
        and isinstance(data.files_available, bool)
        and isinstance(data.pages_fetched, int)
        and not isinstance(data.pages_fetched, bool)
        and 0 <= data.pages_fetched <= (request.max_files + 99) // 100
        and isinstance(data.files_truncated, bool)
        and isinstance(data.file_limit, int)
        and not isinstance(data.file_limit, bool)
        and data.file_limit == request.max_files
        and (data.files_available or not data.files)
        and (data.pages_fetched > 0 if data.files_available else data.pages_fetched == 0)
    )


def _validated_parents(value: object) -> tuple[tuple[str, ...] | None, bool]:
    if not isinstance(value, tuple):
        return None, False
    if any(
        not isinstance(sha, str)
        or not 7 <= len(sha) <= 64
        or any(char not in "0123456789abcdefABCDEF" for char in sha)
        for sha in value
    ):
        return None, False
    return tuple(sha.lower() for sha in value[:_MAX_PARENTS]), len(value) > _MAX_PARENTS


def _safe_date(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 64 or any(ord(char) < 32 for char in value):
        return None
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def _safe_https_url(value: object) -> bool:
    if not isinstance(value, str) or len(value) > _MAX_URL_CHARS or any(
        ord(char) < 32 or ord(char) == 127 for char in value
    ):
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return parsed.scheme.lower() == "https" and bool(parsed.hostname) and not parsed.username and not parsed.password


def _stat(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _MAX_STAT:
        return None
    return value


def _valid_path(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= _MAX_PATH_CHARS
        and not value.startswith("/")
        and "\\" not in value
        and all(part not in {"", ".", ".."} for part in value.split("/"))
        and not any(ord(char) < 32 or ord(char) == 127 for char in value)
    )


def _parse_file(
    raw: CommitChangedFileData, request: CommitImpactRequest
) -> tuple[int, CommitChangedFile] | None:
    if (
        not isinstance(raw, CommitChangedFileData)
        or not _valid_path(raw.path)
        or not isinstance(raw.status, str)
        or raw.status not in _STATUSES
    ):
        return None
    previous_path = raw.previous_path
    if previous_path is not None and not _valid_path(previous_path):
        return None
    values = [_stat(raw.additions), _stat(raw.deletions), _stat(raw.changes)]
    for original, parsed in zip((raw.additions, raw.deletions, raw.changes), values, strict=True):
        if original is not None and parsed is None:
            return None
    if not isinstance(raw.patch_available, bool) or not isinstance(raw.patch_truncated, bool):
        return None
    if raw.patch_chars is None and not raw.patch_available and not raw.patch_truncated:
        patch_chars = 0
    elif (
        isinstance(raw.patch_chars, bool)
        or not isinstance(raw.patch_chars, int)
        or raw.patch_chars < 0
    ):
        return None
    else:
        patch_chars = raw.patch_chars
    if patch_chars > request.max_patch_chars_per_file:
        return None
    patch_status = "not_returned"
    if raw.patch_available:
        patch_status = "truncated" if raw.patch_truncated else "available"
    elif patch_chars or raw.patch_truncated:
        return None
    path = raw.path
    extension = _extension(path)
    directory = path.split("/", 1)[0] if "/" in path else "[repository root]"
    file_change = CommitChangedFile(
        path=path,
        previous_path=previous_path,
        status=raw.status,
        additions=values[0],
        deletions=values[1],
        changes=values[2],
        extension=extension,
        directory=directory,
        patch_status=patch_status,
    )
    return patch_chars, file_change


def _group_areas(
    files: list[CommitChangedFile], commit_sha: str, commit_url: str
) -> tuple[CommitImpactArea, ...]:
    directory_groups: dict[str, list[CommitFileEvidence]] = defaultdict(list)
    extension_groups: dict[str, list[CommitFileEvidence]] = defaultdict(list)
    for item in files:
        evidence = CommitFileEvidence(
            item.path, item.previous_path, item.status, item.additions, item.deletions, item.changes
        )
        paths = [item.path]
        if item.previous_path:
            paths.append(item.previous_path)
        directories = {
            path.split("/", 1)[0] if "/" in path else "[repository root]"
            for path in paths
        }
        extensions = {_extension(path) for path in paths}
        for label in directories:
            directory_groups[label].append(evidence)
        for label in extensions:
            extension_groups[label].append(evidence)

    groups: list[CommitImpactArea] = []
    for kind, collection in (("directory", directory_groups), ("extension", extension_groups)):
        for name in sorted(collection, key=str.casefold):
            evidence = tuple(collection[name])
            description = (
                f"{len(evidence)} directly changed file(s) are under the top-level directory {name}."
                if kind == "directory"
                else f"{len(evidence)} directly changed file(s) use the {name} extension group."
            )
            groups.append(
                CommitImpactArea(
                    kind=kind,
                    name=name,
                    commit_sha=commit_sha,
                    commit_url=commit_url,
                    file_count=len(evidence),
                    evidence=evidence,
                    explanation=(
                        f"Potential area inferred only from directly changed paths: {description} "
                        "This grouping does not establish runtime, dependency, or execution impact."
                    ),
                )
            )
    return tuple(groups)


def _extension(path: str) -> str:
    filename = path.rsplit("/", 1)[-1]
    if "." not in filename or filename.startswith(".") and filename.count(".") == 1:
        return "[no extension]"
    suffix = filename.rsplit(".", 1)[-1]
    return f".{suffix.casefold()}" if suffix else "[no extension]"
