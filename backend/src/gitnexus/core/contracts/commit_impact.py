"""Transport-neutral contract for commit impact analysis."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class CommitImpactRequest:
    owner: str
    repository: str
    commit_sha: str
    max_files: int = 200
    max_patch_chars_per_file: int = 4_000
    max_total_patch_chars: int = 40_000

    def __post_init__(self) -> None:
        if not isinstance(self.owner, str) or not 1 <= len(self.owner) <= 39 or not self.owner.isascii() or not self.owner[0].isalnum() or not self.owner[-1].isalnum() or not all(c.isalnum() or c == "-" for c in self.owner):
            raise ValueError("owner must be a valid bounded repository owner")
        if not isinstance(self.repository, str) or not 1 <= len(self.repository) <= 100 or not self.repository.isascii() or self.repository in {".", ".."} or not all(c.isalnum() or c in "._-" for c in self.repository):
            raise ValueError("repository must be a valid bounded repository name")
        if not isinstance(self.commit_sha, str) or not 7 <= len(self.commit_sha) <= 64 or any(c not in "0123456789abcdefABCDEF" for c in self.commit_sha):
            raise ValueError("commit_sha must be a 7–64 character hexadecimal SHA")
        for field_name, value, maximum in (
            ("max_files", self.max_files, 300),
            ("max_patch_chars_per_file", self.max_patch_chars_per_file, 10_000),
            ("max_total_patch_chars", self.max_total_patch_chars, 100_000),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
                raise ValueError(f"{field_name} must be an integer between 1 and {maximum}")


@dataclass(frozen=True)
class CommitChangedFileData:
    """Provider-neutral changed-file fields; patch content is never returned."""

    path: Any
    status: Any
    previous_path: Any = None
    additions: Any = None
    deletions: Any = None
    changes: Any = None
    patch_chars: Any = None
    patch_available: Any = False
    patch_truncated: Any = False


@dataclass(frozen=True)
class CommitImpactData:
    endpoint: str
    sha: Any
    html_url: Any
    message: Any
    author_date: Any
    committer_date: Any
    parents: Any
    files: tuple[CommitChangedFileData, ...]
    files_available: bool
    pages_fetched: int
    files_truncated: bool
    file_limit: int
    additions: Any = None
    deletions: Any = None
    changes: Any = None


@dataclass(frozen=True)
class CommitChangedFile:
    path: str
    previous_path: str | None
    status: Literal["added", "modified", "deleted", "renamed", "copied", "changed"]
    additions: int | None
    deletions: int | None
    changes: int | None
    extension: str
    directory: str
    patch_status: Literal["available", "truncated", "not_returned"]


@dataclass(frozen=True)
class CommitFileEvidence:
    path: str
    previous_path: str | None
    status: str
    additions: int | None
    deletions: int | None
    changes: int | None


@dataclass(frozen=True)
class CommitImpactArea:
    kind: Literal["directory", "extension"]
    name: str
    commit_sha: str
    commit_url: str
    file_count: int
    evidence: tuple[CommitFileEvidence, ...]
    explanation: str
    classification: Literal["potentially_impacted_area"] = "potentially_impacted_area"


@dataclass(frozen=True)
class CommitImpactReport:
    tool: Literal["commit_impact_analyzer"]
    repository: str
    commit_sha: str
    commit_url: str
    message: str
    author_date: str | None
    committer_date: str | None
    parent_shas: tuple[str, ...]
    is_merge_commit: bool
    commit_additions: int | None
    commit_deletions: int | None
    commit_changes: int | None
    directly_changed_files: tuple[CommitChangedFile, ...]
    potentially_impacted_areas: tuple[CommitImpactArea, ...]
    source_endpoint: str
    pages_fetched: int
    file_limit: int
    files_truncated: bool
    files_available: bool
    limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
