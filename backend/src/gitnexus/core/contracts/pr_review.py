"""Transport-neutral contracts for deterministic pull request review."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class PRReviewRequest:
    owner: str
    repository: str
    pull_number: int
    max_files: int = 100
    max_patch_chars_per_file: int = 3_000
    max_total_patch_chars: int = 30_000
    max_findings: int = 100
    processing_timeout_seconds: int = 30

    def __post_init__(self) -> None:
        if (
            not isinstance(self.owner, str)
            or not 1 <= len(self.owner) <= 39
            or not self.owner.isascii()
            or not self.owner[0].isalnum()
            or not self.owner[-1].isalnum()
            or not all(char.isalnum() or char == "-" for char in self.owner)
        ):
            raise ValueError("owner must be a valid bounded repository owner")
        if (
            not isinstance(self.repository, str)
            or not 1 <= len(self.repository) <= 100
            or not self.repository.isascii()
            or self.repository in {".", ".."}
            or not all(char.isalnum() or char in "._-" for char in self.repository)
        ):
            raise ValueError("repository must be a valid bounded repository name")
        _bounded_int("pull_number", self.pull_number, 1, 2**31 - 1)
        for name, value, upper in (
            ("max_files", self.max_files, 100),
            ("max_patch_chars_per_file", self.max_patch_chars_per_file, 10_000),
            ("max_total_patch_chars", self.max_total_patch_chars, 100_000),
            ("max_findings", self.max_findings, 200),
            ("processing_timeout_seconds", self.processing_timeout_seconds, 120),
        ):
            _bounded_int(name, value, 1, upper)


def _bounded_int(name: str, value: Any, lower: int, upper: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not lower <= value <= upper:
        raise ValueError(f"{name} must be an integer between {lower} and {upper}")


@dataclass(frozen=True)
class PRReviewMetadata:
    endpoint: str
    number: Any
    html_url: Any
    title: Any
    state: Any
    draft: Any
    merged: Any
    base_sha: Any
    head_sha: Any
    changed_files: Any
    additions: Any = None
    deletions: Any = None


@dataclass(frozen=True)
class PRReviewFileData:
    path: Any
    status: Any
    previous_path: Any = None
    additions: Any = None
    deletions: Any = None
    changes: Any = None
    patch: Any = None
    patch_available: Any = False
    patch_truncated: Any = False
    patch_chars: Any = 0


@dataclass(frozen=True)
class PRReviewFilePage:
    endpoint: str
    files: tuple[Any, ...]
    pages_fetched: int
    truncated: bool
    file_limit: int
    files_available: bool = True


@dataclass(frozen=True)
class PRReviewEvidence:
    side: Literal["old", "new", "diff"]
    line_number: int | None
    excerpt: str


@dataclass(frozen=True)
class PRReviewFinding:
    pull_number: int
    pull_url: str
    finding_type: str
    path: str
    previous_path: str | None
    file_status: str
    line_number: int | None
    diff_reference: str
    severity: Literal["high", "medium", "low", "info"]
    confidence: Literal["high", "medium", "low"]
    classification: Literal["heuristic"]
    evidence: tuple[PRReviewEvidence, ...]
    explanation: str
    suggested_action: str


@dataclass(frozen=True)
class PRReviewFileSummary:
    path: str
    previous_path: str | None
    status: Literal["added", "modified", "removed", "renamed", "copied", "changed"]
    additions: int | None
    deletions: int | None
    changes: int | None
    patch_status: Literal["available", "truncated", "not_returned"]
    patch_chars_processed: int


@dataclass(frozen=True)
class PRReviewReport:
    tool: Literal["pr_review_analyzer"]
    repository: str
    pull_number: int
    pull_url: str
    title: str
    state: str
    draft: bool
    merged: bool
    base_sha: str | None
    head_sha: str | None
    changed_files_reported: int | None
    additions_reported: int | None
    deletions_reported: int | None
    files: tuple[PRReviewFileSummary, ...]
    findings: tuple[PRReviewFinding, ...]
    metadata_endpoint: str
    files_endpoint: str
    pages_fetched: int
    file_limit: int
    findings_limit: int
    patch_chars_processed: int
    files_truncated: bool
    findings_truncated: bool
    provider_error: str | None
    retry_after_seconds: int | None
    limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
