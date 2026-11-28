"""Provider-neutral contracts for bounded CI failure diagnosis."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class CIFailureRequest:
    owner: str
    repository: str
    max_runs: int = 10
    max_jobs_per_run: int = 20
    max_job_logs: int = 10
    max_log_bytes_per_job: int = 16_000
    max_total_log_bytes: int = 64_000
    max_excerpt_chars: int = 1_200
    processing_timeout_seconds: int = 30

    def __post_init__(self) -> None:
        if not isinstance(self.owner, str) or not 1 <= len(self.owner) <= 39 or not self.owner.isascii() or not self.owner[0].isalnum() or not self.owner[-1].isalnum() or not all(c.isalnum() or c == "-" for c in self.owner):
            raise ValueError("owner must be a valid repository owner")
        if not isinstance(self.repository, str) or not 1 <= len(self.repository) <= 100 or not self.repository.isascii() or self.repository in {".", ".."} or not all(c.isalnum() or c in "._-" for c in self.repository):
            raise ValueError("repository must be a valid repository name")
        for name, value, ceiling in (("max_runs", self.max_runs, 50), ("max_jobs_per_run", self.max_jobs_per_run, 50), ("max_job_logs", self.max_job_logs, 20), ("max_log_bytes_per_job", self.max_log_bytes_per_job, 64_000), ("max_total_log_bytes", self.max_total_log_bytes, 256_000), ("max_excerpt_chars", self.max_excerpt_chars, 4_000), ("processing_timeout_seconds", self.processing_timeout_seconds, 120)):
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= ceiling:
                raise ValueError(f"{name} must be an integer between 1 and {ceiling}")


@dataclass(frozen=True)
class CIFailureLogData:
    text: Any
    truncated: Any = False
    available: Any = True
    unavailable_reason: Any = None


@dataclass(frozen=True)
class CIFailureData:
    runs: tuple[Any, ...]
    runs_truncated: bool
    run_pages: int


@dataclass(frozen=True)
class CIFailureFinding:
    run_id: int
    run_status: str
    run_number: int | None
    job_id: int | None
    step_number: int | None
    workflow_name: str
    job_name: str | None
    step_name: str | None
    conclusion: str
    status: str | None
    run_url: str
    source_endpoint: str
    facts: tuple[str, ...]
    excerpts: tuple[str, ...]
    possible_explanations: tuple[str, ...]
    suggestions: tuple[str, ...]
    log_status: Literal["available", "empty", "unavailable", "not_requested"]


@dataclass(frozen=True)
class CIFailureReport:
    tool: Literal["ci_failure_diagnoser"]
    repository: str
    findings: tuple[CIFailureFinding, ...]
    runs_analyzed: int
    runs_truncated: bool
    jobs_truncated: bool
    logs_truncated: bool
    requests_limited: bool
    provider_error: str | None
    retry_after_seconds: int | None
    limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
