"""Provider-neutral errors shared by core services and adapters."""

from __future__ import annotations


class RepositoryDataError(Exception):
    """Safe data-source failure with a stable category and optional retry hint."""

    def __init__(
        self,
        category: str,
        *,
        retry_after_seconds: int | None = None,
        source_endpoint: str | None = None,
    ) -> None:
        super().__init__(category)
        self.category = category
        self.retry_after_seconds = retry_after_seconds
        self.source_endpoint = source_endpoint


class RepositoryHealthError(Exception):
    """Predictable failure for a repository health analysis request."""

    def __init__(
        self,
        category: str,
        message: str,
        *,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.retry_after_seconds = retry_after_seconds


class DuplicateIssueError(Exception):
    """Predictable failure for duplicate issue analysis."""

    def __init__(self, category: str, message: str, *, retry_after_seconds: int | None = None) -> None:
        super().__init__(message)
        self.category = category
        self.retry_after_seconds = retry_after_seconds


class CommitImpactError(Exception):
    """Predictable failure for commit impact analysis."""

    def __init__(self, category: str, message: str, *, retry_after_seconds: int | None = None) -> None:
        super().__init__(message)
        self.category = category
        self.retry_after_seconds = retry_after_seconds


class CIFailureError(Exception):
    """Predictable failure for CI failure diagnosis."""

    def __init__(self, category: str, message: str, *, retry_after_seconds: int | None = None) -> None:
        super().__init__(message)
        self.category = category
        self.retry_after_seconds = retry_after_seconds


class PRReviewError(Exception):
    """Predictable failure for pull request review analysis."""

    def __init__(self, category: str, message: str, *, retry_after_seconds: int | None = None) -> None:
        super().__init__(message)
        self.category = category
        self.retry_after_seconds = retry_after_seconds


class ContributionAnalysisError(Exception):
    """Predictable failure for contribution analysis."""

    def __init__(self, category: str, message: str, *, retry_after_seconds: int | None = None) -> None:
        super().__init__(message)
        self.category = category
        self.retry_after_seconds = retry_after_seconds
