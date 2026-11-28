"""Transport-neutral contract for deterministic duplicate issue candidates."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class DuplicateIssueRequest:
    owner: str
    repository: str
    similarity_threshold: float = 0.65
    max_issues: int = 200
    max_comparisons: int = 10_000

    def __post_init__(self) -> None:
        if not isinstance(self.owner, str) or not 1 <= len(self.owner) <= 39 or not self.owner.isascii() or not self.owner[0].isalnum() or not self.owner[-1].isalnum() or not all(c.isalnum() or c == "-" for c in self.owner):
            raise ValueError("owner must be a valid bounded GitHub owner name")
        if not isinstance(self.repository, str) or not 1 <= len(self.repository) <= 100 or not self.repository.isascii() or self.repository in {".", ".."} or not all(c.isalnum() or c in "._-" for c in self.repository):
            raise ValueError("repository must be a valid bounded repository name")
        if isinstance(self.similarity_threshold, bool) or not isinstance(self.similarity_threshold, (int, float)) or not 0.0 <= self.similarity_threshold <= 1.0:
            raise ValueError("similarity_threshold must be between 0 and 1")
        if isinstance(self.max_issues, bool) or not isinstance(self.max_issues, int) or not 1 <= self.max_issues <= 200:
            raise ValueError("max_issues must be an integer between 1 and 200")
        if isinstance(self.max_comparisons, bool) or not isinstance(self.max_comparisons, int) or not 1 <= self.max_comparisons <= 20_000:
            raise ValueError("max_comparisons must be an integer between 1 and 20000")


@dataclass(frozen=True)
class DuplicateIssueDataPage:
    items: tuple[Any, ...]
    endpoint: str
    pages_fetched: int
    truncated: bool
    fetch_limit: int


@dataclass(frozen=True)
class DuplicateIssueEvidence:
    field: Literal["title", "description"]
    similarity: float
    shared_terms: tuple[str, ...]
    explanation: str


@dataclass(frozen=True)
class DuplicateIssueCandidate:
    issue_number: int
    issue_url: str
    compared_issue_number: int
    compared_issue_url: str
    similarity_score: float
    title_similarity: float
    description_similarity: float | None
    evidence: tuple[DuplicateIssueEvidence, ...]
    explanation: str


@dataclass(frozen=True)
class DuplicateIssueReport:
    tool: Literal["duplicate_issue_detector"]
    repository: str
    similarity_threshold: float
    issues_considered: int
    comparisons_performed: int
    comparison_limit: int
    issue_limit: int
    candidates: tuple[DuplicateIssueCandidate, ...]
    source_endpoint: str
    pages_fetched: int
    truncated: bool
    limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
