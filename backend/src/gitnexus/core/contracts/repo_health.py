"""Transport-neutral input and output contract for repo_health_check."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Generic, Literal, TypeVar


FindingStatus = Literal["observed", "attention", "missing", "partial", "unavailable"]
SourceStatus = Literal["ok", "missing", "partial", "unavailable"]
RepoHealthResource = Literal["repository", "tree", "languages", "commits"]
T = TypeVar("T")


@dataclass(frozen=True)
class RepoHealthRequest:
    """Repository identity and an explicit window for the activity indicator."""

    owner: str
    repository: str
    activity_window_days: int = 365

    def __post_init__(self) -> None:
        if (
            not isinstance(self.owner, str)
            or not 1 <= len(self.owner) <= 39
            or not self.owner.isascii()
            or not self.owner[0].isalnum()
            or not self.owner[-1].isalnum()
            or not all(char.isalnum() or char == "-" for char in self.owner)
        ):
            raise ValueError("owner must be a valid bounded GitHub owner name")
        if (
            not isinstance(self.repository, str)
            or not 1 <= len(self.repository) <= 100
            or not self.repository.isascii()
            or self.repository in {".", ".."}
            or not all(char.isalnum() or char in "._-" for char in self.repository)
        ):
            raise ValueError("repository must be a valid bounded repository name")
        if not isinstance(self.activity_window_days, int) or isinstance(self.activity_window_days, bool):
            raise ValueError("activity_window_days must be an integer")
        if not 1 <= self.activity_window_days <= 3650:
            raise ValueError("activity_window_days must be between 1 and 3650")


@dataclass(frozen=True)
class RepoHealthEvidence:
    """A source endpoint and the exact field/value supporting a finding."""

    source: str
    field: str
    value: Any


@dataclass(frozen=True)
class RepoHealthFinding:
    """One explainable indicator; statuses are not combined into a score."""

    key: str
    status: FindingStatus
    summary: str
    evidence: tuple[RepoHealthEvidence, ...]


@dataclass(frozen=True)
class RepoHealthSource:
    """Availability and pagination metadata for one provider endpoint."""

    endpoint: str
    status: SourceStatus
    item_count: int | None = None
    truncated: bool = False
    error_category: str | None = None
    retry_after_seconds: int | None = None


@dataclass(frozen=True)
class RepoHealthPage:
    """Provider-neutral bounded page sample returned by a data-source port."""

    items: tuple[Any, ...]
    pages_fetched: int
    truncated: bool
    sample_limit: int = 20


@dataclass(frozen=True)
class RepoHealthData(Generic[T]):
    """Provider response payload paired with its source endpoint provenance."""

    endpoint: str
    value: T


@dataclass(frozen=True)
class RepoHealthReport:
    """Evidence-backed repository health indicators without a composite score."""

    tool: Literal["repo_health_check"]
    repository: str
    analyzed_at: str
    activity_window_days: int
    findings: tuple[RepoHealthFinding, ...]
    sources: tuple[RepoHealthSource, ...]
    limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible representation for future thin adapters."""
        return asdict(self)
