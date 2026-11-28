"""Provider-neutral contracts for bounded repository contribution analysis."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Literal


@dataclass(frozen=True)
class ContributionRequest:
    owner: str
    repository: str
    since: datetime
    until: datetime
    bucket: Literal["day", "week"] = "week"
    max_commits: int = 500
    max_pages: int = 5
    top_contributors: int = 10
    max_unlinked_author_groups: int = 50
    processing_timeout_seconds: int = 30

    def __post_init__(self) -> None:
        if (
            not isinstance(self.owner, str) or not 1 <= len(self.owner) <= 39
            or not self.owner.isascii() or not self.owner[0].isalnum()
            or not self.owner[-1].isalnum()
            or not all(char.isalnum() or char == "-" for char in self.owner)
        ):
            raise ValueError("owner must be a valid bounded GitHub owner name")
        if (
            not isinstance(self.repository, str) or not 1 <= len(self.repository) <= 100
            or not self.repository.isascii() or self.repository in {".", ".."}
            or not all(char.isalnum() or char in "._-" for char in self.repository)
        ):
            raise ValueError("repository must be a valid bounded repository name")
        start = _utc_datetime("since", self.since)
        end = _utc_datetime("until", self.until)
        if start.microsecond or end.microsecond:
            raise ValueError("since and until must have whole-second precision")
        if start >= end:
            raise ValueError("since must be earlier than until")
        if (end - start).total_seconds() > 365 * 24 * 60 * 60:
            raise ValueError("analysis window must not exceed 365 days")
        if start.year < 1970 or end.year > 2099:
            raise ValueError("analysis dates must be within GitHub's supported 1970–2099 range")
        if not isinstance(self.bucket, str) or self.bucket not in {"day", "week"}:
            raise ValueError("bucket must be 'day' or 'week'")
        for name, value, maximum in (
            ("max_commits", self.max_commits, 1_000),
            ("max_pages", self.max_pages, 10),
            ("top_contributors", self.top_contributors, 25),
            ("max_unlinked_author_groups", self.max_unlinked_author_groups, 200),
            ("processing_timeout_seconds", self.processing_timeout_seconds, 120),
        ):
            _bounded_int(name, value, 1, maximum)


def _utc_datetime(name: str, value: Any) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    try:
        offset = value.utcoffset()
        if offset is None:
            raise ValueError
        return value.astimezone(timezone.utc)
    except (OverflowError, TypeError, ValueError):
        raise ValueError(f"{name} must be a valid timezone-aware datetime") from None


def _bounded_int(name: str, value: Any, minimum: int, maximum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer between {minimum} and {maximum}")


@dataclass(frozen=True)
class ContributionCommitPage:
    endpoint: str
    items: tuple[Any, ...]
    pages_fetched: int
    truncated: bool
    commit_limit: int
    history_status: Literal["available", "empty_or_unavailable"] = "available"
    provider_error_category: str | None = None
    retry_after_seconds: int | None = None


@dataclass(frozen=True)
class ContributionContributor:
    identity_type: Literal["github_login", "unlinked_author_metadata"]
    github_login: str | None
    is_bot: bool | None
    author_names: tuple[str, ...]
    author_emails: tuple[str, ...]
    commit_count: int
    percent_of_observed_commits: float
    evidence_commit_shas: tuple[str, ...]
    evidence_truncated: bool


@dataclass(frozen=True)
class ContributionGroup:
    identity_type: Literal["other_github_contributors", "other_unlinked_author_groups"]
    identity_group_count: int
    commit_count: int
    percent_of_observed_commits: float


@dataclass(frozen=True)
class ContributionPeriod:
    start_utc: str
    end_utc: str
    commit_count: int


@dataclass(frozen=True)
class ContributionReport:
    tool: Literal["contribution_analyzer"]
    repository: str
    window_start_utc: str
    window_end_utc: str
    window_semantics: Literal["inclusive_start_exclusive_end"]
    activity_timestamp: Literal["committer_date"]
    timezone: Literal["UTC"]
    bucket: Literal["day", "week"]
    total_observed_commits: int
    commit_count_is_complete: bool
    distinct_contributors_observed: int
    distinct_contributors_definition: str
    contributors: tuple[ContributionContributor, ...]
    top_contributors: tuple[ContributionContributor, ...]
    other_github_contributors: ContributionGroup | None
    unlinked_author_identity_groups_observed: int
    unlinked_author_groups: tuple[ContributionContributor, ...]
    other_unlinked_author_groups: ContributionGroup | None
    unattributed_commit_count: int
    unattributed_percent: float
    activity_periods: tuple[ContributionPeriod, ...]
    highest_activity_periods: tuple[str, ...]
    highest_period_commit_count: int
    lowest_nonzero_activity_periods: tuple[str, ...]
    lowest_nonzero_period_commit_count: int
    merge_commits_observed: int
    merge_status_unknown_commits: int
    duplicate_commit_records_ignored: int
    malformed_commit_records: int
    malformed_identity_records: int
    commits_without_committer_date: int
    commits_truncated: bool
    contributor_details_truncated: bool
    identity_attribution_complete: bool
    history_status: Literal["available", "empty_or_unavailable"]
    provider_error_category: str | None
    retry_after_seconds: int | None
    source_endpoint: str
    pages_fetched: int
    page_limit: int
    commit_limit: int
    limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
