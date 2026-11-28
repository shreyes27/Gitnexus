"""FastMCP adapter for GitNexus's existing read-only analysis services."""

from __future__ import annotations

from datetime import datetime
from functools import wraps
import os
import re
from typing import Annotated, Any, Callable, TypeVar

from dotenv import load_dotenv
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware
from pydantic import Field

from gitnexus.core.contracts.ci_failure import CIFailureRequest
from gitnexus.core.contracts.commit_impact import CommitImpactRequest
from gitnexus.core.contracts.contribution import ContributionRequest
from gitnexus.core.contracts.duplicate_issues import DuplicateIssueRequest
from gitnexus.core.contracts.errors import RepositoryDataError
from gitnexus.core.contracts.pr_review import PRReviewRequest
from gitnexus.core.contracts.repo_health import RepoHealthRequest
from gitnexus.core.services.ci_failure_diagnoser import ci_failure_diagnoser
from gitnexus.core.services.commit_impact_analyzer import commit_impact_analyzer
from gitnexus.core.services.contribution_analyzer import contribution_analyzer
from gitnexus.core.services.duplicate_issue_detector import duplicate_issue_detector
from gitnexus.core.services.pr_review_analyzer import pr_review_analyzer
from gitnexus.core.services.repo_health_check import repo_health_check
from gitnexus.integrations.github.ci_failure_source import GitHubCIFailureSource
from gitnexus.integrations.github.client import GitHubClient
from gitnexus.integrations.github.commit_impact_source import GitHubCommitImpactSource
from gitnexus.integrations.github.contribution_source import GitHubContributionSource
from gitnexus.integrations.github.duplicate_issue_source import GitHubDuplicateIssueSource
from gitnexus.integrations.github.pr_review_source import GitHubPRReviewSource
from gitnexus.integrations.github.repository_health_source import GitHubRepositoryHealthSource


_SECRET_PATTERNS = (
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\b[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*"),
    re.compile(
        r'''(?ix)(?P<prefix>["']?(?:[A-Z0-9_]*(?:TOKEN|PASSWORD|PASSWD|SECRET|API_KEY|ACCESS_KEY|CLIENT_SECRET|PRIVATE_KEY|CREDENTIAL|AUTHORIZATION)[A-Z0-9_]*|api[-_ ]?key|access[-_ ]?token)["']?\s*[:=]\s*)(?P<value>"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;]+)'''
    ),
)
_T = TypeVar("_T")
ClientFactory = Callable[[], GitHubClient]
OwnerArg = Annotated[Any, Field(description="GitHub repository owner", json_schema_extra={"type": "string", "minLength": 1, "maxLength": 39})]
RepositoryArg = Annotated[Any, Field(description="GitHub repository name", json_schema_extra={"type": "string", "minLength": 1, "maxLength": 100})]
IntegerArg = Annotated[Any, Field(json_schema_extra={"type": "integer"})]
NumberArg = Annotated[Any, Field(json_schema_extra={"type": "number", "minimum": 0, "maximum": 1})]
StringArg = Annotated[Any, Field(json_schema_extra={"type": "string"})]
DateTimeArg = Annotated[Any, Field(description="ISO 8601 timestamp with timezone", json_schema_extra={"type": "string", "format": "date-time"})]


class _MCPCallError(Exception):
    def __init__(self, category: str) -> None:
        self.category = category


def _default_client_factory() -> GitHubClient:
    """Require configured read-only GitHub credentials when a tool is called."""
    load_dotenv(override=False)
    token = os.getenv("GITHUB_TOKEN", "").strip()
    if not token:
        raise _MCPCallError("authentication_required")
    try:
        return GitHubClient(token=token)
    except Exception:
        # Never interpolate configuration or constructor exception details.
        raise _MCPCallError("invalid_configuration") from None


def _error_category(error: Exception) -> str:
    if isinstance(error, _MCPCallError):
        return error.category
    if isinstance(error, RepositoryDataError):
        return error.category
    category = getattr(error, "category", None)
    known = {
        "invalid_input", "authentication_required", "permission_denied", "not_found",
        "rate_limited", "timeout", "transport_error", "pagination_error",
        "invalid_response", "provider_error", "internal_error",
    }
    if isinstance(category, str) and category in known:
        return category
    if isinstance(error, (ValueError, TypeError)):
        return "invalid_input"
    return "internal_error"


def _redact_text(value: str) -> str:
    redacted = value
    for pattern in _SECRET_PATTERNS:
        if "prefix" in pattern.groupindex:
            redacted = pattern.sub(lambda match: match.group("prefix") + "[REDACTED]", redacted)
        else:
            redacted = pattern.sub("[REDACTED]", redacted)
    return redacted


def _safe_value(value: Any) -> Any:
    """Redact recognizable secrets from every string in returned contracts."""
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, dict):
        return {
            _redact_text(key) if isinstance(key, str) else key: _safe_value(item)
            for key, item in value.items()
        }
    if isinstance(value, (tuple, list)):
        return [_safe_value(item) for item in value]
    return value


class _SafeInputValidationMiddleware(Middleware):
    """Prevent FastMCP/Pydantic errors from echoing rejected argument values."""

    async def on_call_tool(self, context: Any, call_next: Any) -> Any:
        try:
            return await call_next(context)
        except Exception as error:
            if isinstance(error, ToolError) and str(error) in {
                "invalid_input", "authentication_required", "permission_denied", "not_found",
                "rate_limited", "timeout", "transport_error", "pagination_error",
                "invalid_response", "provider_error", "internal_error",
            }:
                raise
            raise ToolError("invalid_input") from None


def _execute(
    request: Any,
    adapter_type: type,
    service: Callable[..., Any],
    client_factory: ClientFactory,
) -> dict[str, Any]:
    client: GitHubClient | None = None
    try:
        client = client_factory()
        result = service(request, adapter_type(client))
        serialized = result.to_dict()
        if not isinstance(serialized, dict):
            raise _MCPCallError("internal_error")
        return _safe_value(serialized)
    except ToolError:
        raise
    except Exception as error:
        raise ToolError(_error_category(error)) from None
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                # Close errors must not mask a result or expose client details.
                pass


def _guard(function: Callable[..., _T]) -> Callable[..., _T]:
    @wraps(function)
    def wrapped(*args: Any, **kwargs: Any) -> _T:
        try:
            return function(*args, **kwargs)
        except ToolError:
            raise
        except Exception as error:
            raise ToolError(_error_category(error)) from None
    return wrapped


def _parse_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise ValueError("timestamp must be an ISO 8601 string")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("timestamp must be a valid ISO 8601 string") from None


def create_mcp_server(client_factory: ClientFactory | None = None) -> FastMCP:
    """Build a testable stdio MCP server exposing the six core services."""
    make_client = client_factory or _default_client_factory
    server = FastMCP("GitNexus")
    server.add_middleware(_SafeInputValidationMiddleware())

    @server.tool(
        name="repo_health_check",
        description="Inspect bounded repository metadata, structure, documentation, and activity indicators. Findings are evidence-backed signals, not a universal score.",
    )
    @_guard
    def repo_health_tool(owner: OwnerArg, repository: RepositoryArg, activity_window_days: IntegerArg = 365) -> dict[str, Any]:
        request = RepoHealthRequest(owner, repository, activity_window_days)
        return _execute(request, GitHubRepositoryHealthSource, repo_health_check, make_client)

    @server.tool(
        name="duplicate_issue_detector",
        description="Compare a bounded issue sample using deterministic text similarity. Results are potential candidates, never confirmed duplicates.",
    )
    @_guard
    def duplicate_issues_tool(
        owner: OwnerArg, repository: RepositoryArg, similarity_threshold: NumberArg = 0.65,
        max_issues: IntegerArg = 200, max_comparisons: IntegerArg = 10_000,
    ) -> dict[str, Any]:
        request = DuplicateIssueRequest(owner, repository, similarity_threshold, max_issues, max_comparisons)
        return _execute(request, GitHubDuplicateIssueSource, duplicate_issue_detector, make_client)

    @server.tool(
        name="commit_impact_analyzer",
        description="Summarize one commit's metadata and bounded changed-file evidence; inferred areas do not claim runtime impact.",
    )
    @_guard
    def commit_impact_tool(
        owner: OwnerArg, repository: RepositoryArg, commit_sha: StringArg, max_files: IntegerArg = 200,
        max_patch_chars_per_file: IntegerArg = 4_000, max_total_patch_chars: IntegerArg = 40_000,
    ) -> dict[str, Any]:
        request = CommitImpactRequest(
            owner, repository, commit_sha, max_files,
            max_patch_chars_per_file, max_total_patch_chars,
        )
        return _execute(request, GitHubCommitImpactSource, commit_impact_analyzer, make_client)

    @server.tool(
        name="ci_failure_diagnoser",
        description="Diagnose bounded GitHub Actions run/job logs with redaction. Explanations are evidence-based hypotheses; no workflow is modified or rerun.",
    )
    @_guard
    def ci_failure_tool(
        owner: OwnerArg, repository: RepositoryArg, max_runs: IntegerArg = 10, max_jobs_per_run: IntegerArg = 20,
        max_job_logs: IntegerArg = 10, max_log_bytes_per_job: IntegerArg = 16_000,
        max_total_log_bytes: IntegerArg = 64_000, max_excerpt_chars: IntegerArg = 1_200,
        processing_timeout_seconds: IntegerArg = 30,
    ) -> dict[str, Any]:
        request = CIFailureRequest(
            owner, repository, max_runs, max_jobs_per_run, max_job_logs,
            max_log_bytes_per_job, max_total_log_bytes, max_excerpt_chars,
            processing_timeout_seconds,
        )
        return _execute(request, GitHubCIFailureSource, ci_failure_diagnoser, make_client)

    @server.tool(
        name="pr_review_analyzer",
        description="Review a bounded pull request diff using deterministic heuristics. Findings are review prompts, not confirmed defects or a complete security audit.",
    )
    @_guard
    def pr_review_tool(
        owner: OwnerArg, repository: RepositoryArg, pull_number: IntegerArg, max_files: IntegerArg = 100,
        max_patch_chars_per_file: IntegerArg = 3_000, max_total_patch_chars: IntegerArg = 30_000,
        max_findings: IntegerArg = 100, processing_timeout_seconds: IntegerArg = 30,
    ) -> dict[str, Any]:
        request = PRReviewRequest(
            owner, repository, pull_number, max_files, max_patch_chars_per_file,
            max_total_patch_chars, max_findings, processing_timeout_seconds,
        )
        return _execute(request, GitHubPRReviewSource, pr_review_analyzer, make_client)

    @server.tool(
        name="contribution_analyzer",
        description="Summarize bounded commit counts and UTC activity trends. Commit counts do not measure effort, quality, or productivity.",
    )
    @_guard
    def contribution_tool(
        owner: OwnerArg, repository: RepositoryArg, since: DateTimeArg, until: DateTimeArg,
        bucket: StringArg = "week", max_commits: IntegerArg = 500, max_pages: IntegerArg = 5,
        top_contributors: IntegerArg = 10, max_unlinked_author_groups: IntegerArg = 50,
        processing_timeout_seconds: IntegerArg = 30,
    ) -> dict[str, Any]:
        since = _parse_datetime(since)
        until = _parse_datetime(until)
        request = ContributionRequest(
            owner, repository, since, until, bucket, max_commits, max_pages,
            top_contributors, max_unlinked_author_groups, processing_timeout_seconds,
        )
        return _execute(request, GitHubContributionSource, contribution_analyzer, make_client)

    return server


mcp = create_mcp_server()


if __name__ == "__main__":
    mcp.run(transport="stdio")
