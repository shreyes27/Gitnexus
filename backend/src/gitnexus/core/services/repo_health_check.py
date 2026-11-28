"""Evidence-backed repository metadata and maintenance indicators."""

from __future__ import annotations

from datetime import datetime, timezone
from itertools import islice
from typing import Any, Protocol

from gitnexus.core.contracts.errors import RepositoryDataError, RepositoryHealthError
from gitnexus.core.contracts.repo_health import (
    RepoHealthData,
    RepoHealthEvidence,
    RepoHealthFinding,
    RepoHealthPage,
    RepoHealthReport,
    RepoHealthRequest,
    RepoHealthResource,
    RepoHealthSource,
)


class RepositoryHealthDataSource(Protocol):
    """Provider adapter required by the core health analysis service."""

    def source_endpoint(
        self,
        resource: RepoHealthResource,
        owner: str,
        repository: str,
        *,
        ref: str | None = None,
    ) -> str: ...

    def get_repository(self, owner: str, repository: str) -> RepoHealthData[dict[str, Any]]: ...

    def get_tree(
        self, owner: str, repository: str, branch: str
    ) -> RepoHealthData[dict[str, Any]]: ...

    def get_languages(self, owner: str, repository: str) -> RepoHealthData[dict[str, int]]: ...

    def get_recent_commits(
        self, owner: str, repository: str, branch: str
    ) -> RepoHealthData[RepoHealthPage]: ...


_METADATA_FIELDS = (
    "description",
    "default_branch",
    "created_at",
    "updated_at",
    "pushed_at",
    "archived",
    "disabled",
    "license",
    "open_issues_count",
    "stargazers_count",
    "forks_count",
    "watchers_count",
    "has_issues",
    "has_discussions",
)
_DOCUMENTS = {
    "license": lambda path: path == "license" or path.startswith("license."),
    "contributing_guidance": lambda path: path.endswith("contributing.md"),
    "code_of_conduct": lambda path: path.endswith("code_of_conduct.md"),
    "security_policy": lambda path: path.endswith("security.md"),
    "changelog": lambda path: path in {"changelog", "changes"}
    or path.startswith(("changelog.", "changes.")),
}
_MAX_ROOT_DIRECTORIES = 25
_MAX_TREE_ENTRIES = 20_000
_MAX_LANGUAGES = 25
_MAX_LANGUAGE_INPUT_ITEMS = 1_000
_MAX_COMMIT_SAMPLE = 20
_MAX_COMMIT_PAGES = 2


class RepositoryHealthService:
    """Reusable repo_health_check implementation over a narrow data source."""

    def __init__(self, source: RepositoryHealthDataSource) -> None:
        self._source = source

    def run(
        self,
        request: RepoHealthRequest,
        *,
        as_of: datetime | None = None,
    ) -> RepoHealthReport:
        """Analyze one repository, preserving partial results and provenance."""
        now = as_of or datetime.now(timezone.utc)
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        now = now.astimezone(timezone.utc)

        metadata_endpoint = self._source.source_endpoint(
            "repository", request.owner, request.repository
        )
        try:
            metadata_result = self._source.get_repository(request.owner, request.repository)
        except RepositoryDataError as error:
            raise RepositoryHealthError(
                error.category,
                "Repository metadata could not be retrieved.",
                retry_after_seconds=error.retry_after_seconds,
            ) from None
        if (
            not isinstance(metadata_result, RepoHealthData)
            or not isinstance(metadata_result.endpoint, str)
            or not metadata_result.endpoint
            or metadata_result.endpoint != metadata_endpoint
            or not isinstance(metadata_result.value, dict)
            or not isinstance(metadata_result.value.get("full_name", ""), str)
            or len(metadata_result.value.get("full_name", "")) > 255
        ):
            raise RepositoryHealthError("invalid_response", "GitHub returned invalid repository metadata.")

        metadata_endpoint = metadata_result.endpoint
        metadata = metadata_result.value
        full_name = metadata.get("full_name") or f"{request.owner}/{request.repository}"
        raw_branch = metadata.get("default_branch")
        branch_is_valid = (
            isinstance(raw_branch, str)
            and 1 <= len(raw_branch) <= 255
            and not any(ord(char) < 32 or ord(char) == 127 for char in raw_branch)
        )
        branch = raw_branch if branch_is_valid else None
        branch_error_category = (
            "missing_default_branch"
            if raw_branch in (None, "")
            else "invalid_default_branch"
        )
        findings: list[RepoHealthFinding] = []
        sources: list[RepoHealthSource] = [RepoHealthSource(metadata_endpoint, "ok", item_count=1)]
        limitations: list[str] = []
        rate_limit_error: RepositoryDataError | None = None

        metadata_evidence = tuple(
            RepoHealthEvidence(metadata_endpoint, field, self._metadata_value(metadata, field))
            for field in _METADATA_FIELDS
        )
        findings.append(
            RepoHealthFinding(
                "repository_metadata",
                "observed",
                "Repository metadata was retrieved; values are observations, not a composite score.",
                metadata_evidence,
            )
        )
        archived = metadata.get("archived") is True
        disabled = metadata.get("disabled") is True
        maintenance_status = "attention" if archived or disabled else "observed"
        findings.append(
            RepoHealthFinding(
                "maintenance_state",
                maintenance_status,
                self._maintenance_summary(metadata),
                tuple(
                    RepoHealthEvidence(
                        metadata_endpoint, field, self._metadata_value(metadata, field)
                    )
                    for field in ("archived", "disabled", "has_issues", "has_discussions", "pushed_at")
                ),
            )
        )

        tree_endpoint = self._source.source_endpoint(
            "tree",
            request.owner,
            request.repository,
            ref=branch if isinstance(branch, str) and branch else None,
        )
        tree_entries: list[dict[str, Any]] | None = None
        tree_truncated: bool | None = None
        if not isinstance(branch, str) or not branch:
            error = RepositoryDataError(branch_error_category)
            self._record_unavailable(
                sources,
                limitations,
                tree_endpoint,
                error,
            )
        elif rate_limit_error is not None:
            self._record_unavailable(sources, limitations, tree_endpoint, rate_limit_error)
        else:
            try:
                tree_result = self._source.get_tree(request.owner, request.repository, branch)
                if (
                    not isinstance(tree_result, RepoHealthData)
                    or tree_result.endpoint != tree_endpoint
                    or not isinstance(tree_result.value, dict)
                ):
                    raise RepositoryDataError(
                        "invalid_response", source_endpoint=tree_endpoint
                    )
                tree = tree_result.value
                raw_entries = tree.get("tree")
                raw_truncated = tree.get("truncated")
                if not isinstance(raw_entries, list) or not isinstance(raw_truncated, bool):
                    raise RepositoryDataError("invalid_response")
                entries_to_validate = raw_entries[:_MAX_TREE_ENTRIES]
                if any(
                    not isinstance(entry, dict)
                    or not isinstance(entry.get("path"), str)
                    or len(entry.get("path", "")) > 4096
                    or not isinstance(entry.get("type"), str)
                    or any(
                        ord(char) < 32 or ord(char) == 127
                        for char in entry.get("path", "")
                    )
                    for entry in entries_to_validate
                ):
                    raise RepositoryDataError("invalid_response")
                tree_entries = raw_entries[:_MAX_TREE_ENTRIES]
                tree_truncated = raw_truncated or len(raw_entries) > _MAX_TREE_ENTRIES
                sources.append(
                    RepoHealthSource(
                        tree_endpoint,
                        "partial" if tree_truncated else "ok",
                        item_count=len(raw_entries),
                        truncated=tree_truncated,
                    )
                )
                if tree_truncated:
                    limitations.append(
                        f"Repository tree evidence is partial (GitHub truncation or the {_MAX_TREE_ENTRIES}-entry processing cap)."
                    )
            except RepositoryDataError as error:
                self._record_unavailable(sources, limitations, tree_endpoint, error)
                if error.category == "rate_limited":
                    rate_limit_error = error

        tree_readmes = (
            self._tree_readme_paths(tree_entries) if tree_entries is not None else []
        )
        if tree_entries is None:
            readme_status = "unavailable"
            readme_summary = "README presence could not be determined because the repository tree was unavailable."
            readme_paths_value: Any = "unavailable"
        elif tree_readmes:
            readme_status = "observed"
            readme_summary = f"README-like path found in the inspected repository tree: {tree_readmes[0]}."
            readme_paths_value = tree_readmes[:10]
        elif tree_truncated:
            readme_status = "unavailable"
            readme_summary = "No README-like path appeared in the inspected partial tree; absence cannot be concluded."
            readme_paths_value = "unknown_tree_truncated"
        else:
            readme_status = "missing"
            readme_summary = "No README-like file was found in the complete inspected repository tree."
            readme_paths_value = []
        findings.append(
            RepoHealthFinding(
                "readme_presence",
                readme_status,
                readme_summary,
                (
                    RepoHealthEvidence(tree_endpoint, "readme_paths", readme_paths_value),
                    RepoHealthEvidence(tree_endpoint, "tree_truncated", tree_truncated),
                ),
            )
        )
        findings.append(self._structure_finding(tree_endpoint, tree_entries, tree_truncated))
        findings.append(
            self._documentation_finding(tree_endpoint, tree_entries, tree_truncated)
        )

        languages_endpoint = self._source.source_endpoint(
            "languages", request.owner, request.repository
        )
        try:
            if rate_limit_error is not None:
                raise rate_limit_error
            language_result = self._source.get_languages(request.owner, request.repository)
            if (
                not isinstance(language_result, RepoHealthData)
                or language_result.endpoint != languages_endpoint
                or not isinstance(language_result.value, dict)
            ):
                raise RepositoryDataError(
                    "invalid_response", source_endpoint=languages_endpoint
                )
            languages = language_result.value
            if not isinstance(languages, dict):
                raise RepositoryDataError(
                    "invalid_response", source_endpoint=languages_endpoint
                )
            language_count = len(languages)
            sampled_language_items = list(
                islice(languages.items(), _MAX_LANGUAGE_INPUT_ITEMS)
            )
            if any(
                not isinstance(name, str)
                or not name
                or len(name) > 100
                or any(ord(char) < 32 or ord(char) == 127 for char in name)
                or not isinstance(size, int)
                or isinstance(size, bool)
                or size < 0
                or size > 2**63 - 1
                for name, size in sampled_language_items
            ):
                raise RepositoryDataError(
                    "invalid_response", source_endpoint=languages_endpoint
                )
            source_truncated = language_count > _MAX_LANGUAGE_INPUT_ITEMS
            visible_languages = sorted(
                sampled_language_items, key=lambda item: (-item[1], item[0].casefold())
            )[:_MAX_LANGUAGES]
            language_truncated = source_truncated or language_count > _MAX_LANGUAGES
            sources.append(
                RepoHealthSource(
                    languages_endpoint,
                    "partial" if language_truncated else "ok",
                    item_count=language_count,
                    truncated=language_truncated,
                )
            )
            if language_truncated:
                limitations.append(
                    f"Language evidence was capped at {_MAX_LANGUAGE_INPUT_ITEMS} inspected and {_MAX_LANGUAGES} returned entries."
                )
            findings.append(
                RepoHealthFinding(
                    "language_profile",
                    "partial" if language_truncated else "observed",
                    "GitHub language byte counts are reported as supplied; they are not a quality measure."
                    + (
                        f" Showing up to {_MAX_LANGUAGES} languages, sorted by bytes within the first {_MAX_LANGUAGE_INPUT_ITEMS} source entries."
                        if language_truncated
                        else ""
                    ),
                    (
                        RepoHealthEvidence(
                            languages_endpoint,
                            "bytes_by_language",
                            dict(visible_languages),
                        ),
                        RepoHealthEvidence(languages_endpoint, "language_count", language_count),
                        RepoHealthEvidence(
                            languages_endpoint,
                            "language_input_sample_limit",
                            _MAX_LANGUAGE_INPUT_ITEMS,
                        ),
                        RepoHealthEvidence(
                            languages_endpoint,
                            "language_input_sample_count",
                            len(sampled_language_items),
                        ),
                        RepoHealthEvidence(
                            languages_endpoint,
                            "omitted_language_count",
                            language_count - len(visible_languages),
                        ),
                    ),
                )
            )
        except RepositoryDataError as error:
            self._record_unavailable(sources, limitations, languages_endpoint, error)
            if error.category == "rate_limited":
                rate_limit_error = error
            findings.append(
                RepoHealthFinding(
                    "language_profile",
                    "unavailable",
                    "Language data could not be retrieved from GitHub.",
                    (RepoHealthEvidence(languages_endpoint, "error_category", error.category),),
                )
            )

        commits_endpoint = self._source.source_endpoint(
            "commits", request.owner, request.repository
        )
        if not isinstance(branch, str) or not branch:
            error = RepositoryDataError(branch_error_category)
            self._record_unavailable(sources, limitations, commits_endpoint, error)
            findings.append(self._unavailable_activity(commits_endpoint, error.category))
        else:
            try:
                if rate_limit_error is not None:
                    raise rate_limit_error
                commit_result = self._source.get_recent_commits(
                    request.owner, request.repository, branch
                )
                if (
                    not isinstance(commit_result, RepoHealthData)
                    or commit_result.endpoint != commits_endpoint
                    or not isinstance(commit_result.value, RepoHealthPage)
                ):
                    raise RepositoryDataError(
                        "invalid_response", source_endpoint=commits_endpoint
                    )
                commit_page = commit_result.value
                if (
                    not isinstance(commit_page.items, tuple)
                    or not isinstance(commit_page.pages_fetched, int)
                    or isinstance(commit_page.pages_fetched, bool)
                    or not 1 <= commit_page.pages_fetched <= _MAX_COMMIT_PAGES
                    or not isinstance(commit_page.truncated, bool)
                    or not isinstance(commit_page.sample_limit, int)
                    or isinstance(commit_page.sample_limit, bool)
                    or not 1 <= commit_page.sample_limit <= _MAX_COMMIT_SAMPLE
                    or len(commit_page.items) > commit_page.sample_limit
                    or any(not isinstance(item, dict) for item in commit_page.items)
                ):
                    raise RepositoryDataError(
                        "invalid_response", source_endpoint=commits_endpoint
                    )
                sources.append(
                    RepoHealthSource(
                        commits_endpoint,
                        "partial" if commit_page.truncated else "ok",
                        item_count=len(commit_page.items),
                        truncated=commit_page.truncated,
                    )
                )
                if commit_page.truncated:
                    limitations.append("Recent commit sample reached its configured page cap.")
                findings.append(
                    self._activity_finding(
                        commits_endpoint,
                        commit_page.items,
                        commit_page.sample_limit,
                        request.activity_window_days,
                        now,
                    )
                )
            except RepositoryDataError as error:
                self._record_unavailable(sources, limitations, commits_endpoint, error)
                findings.append(self._unavailable_activity(commits_endpoint, error.category))

        return RepoHealthReport(
            tool="repo_health_check",
            repository=full_name,
            analyzed_at=now.isoformat().replace("+00:00", "Z"),
            activity_window_days=request.activity_window_days,
            findings=tuple(findings),
            sources=tuple(sources),
            limitations=tuple(dict.fromkeys(limitations)),
        )

    @staticmethod
    def _metadata_value(metadata: dict[str, Any], field: str) -> Any:
        value = metadata.get(field)
        if field == "license" and isinstance(value, dict):
            return {
                key: RepositoryHealthService._bounded_text(value.get(key))
                for key in ("key", "name", "spdx_id")
            }
        return RepositoryHealthService._bounded_text(value)

    @staticmethod
    def _bounded_text(value: Any) -> Any:
        if isinstance(value, str) and len(value) > 512:
            return {
                "preview": value[:512],
                "truncated": True,
                "original_length": len(value),
            }
        if isinstance(value, (dict, list, tuple)):
            return {"invalid_value_type": type(value).__name__}
        return value

    @staticmethod
    def _maintenance_summary(metadata: dict[str, Any]) -> str:
        state = "archived" if metadata.get("archived") is True else "not reported as archived"
        if metadata.get("disabled") is True:
            state += " and disabled"
        elif metadata.get("disabled") is False:
            state += " and enabled"
        return f"Repository is {state}; issue and discussion settings are reported as metadata evidence."

    @staticmethod
    def _record_unavailable(
        sources: list[RepoHealthSource],
        limitations: list[str],
        endpoint: str,
        error: RepositoryDataError,
    ) -> None:
        status = "missing" if error.category == "not_found" else "unavailable"
        sources.append(
            RepoHealthSource(
                endpoint,
                status,
                error_category=error.category,
                retry_after_seconds=error.retry_after_seconds,
            )
        )
        limitations.append(f"{endpoint} was unavailable ({error.category}).")

    @staticmethod
    def _structure_finding(
        endpoint: str | None,
        entries: list[dict[str, Any]] | None,
        truncated: bool | None,
    ) -> RepoHealthFinding:
        if endpoint is None or entries is None:
            source = endpoint or "unavailable source"
            return RepoHealthFinding(
                "repository_structure",
                "unavailable",
                "Repository structure could not be inspected.",
                (RepoHealthEvidence(source, "tree", "unavailable"),),
            )
        root_entries = [
            entry
            for entry in entries
            if isinstance(entry.get("path"), str) and "/" not in entry["path"].strip("/")
        ]
        directories = sorted(
            entry["path"]
            for entry in root_entries
            if entry.get("type") == "tree" and isinstance(entry.get("path"), str)
        )
        visible = directories[:_MAX_ROOT_DIRECTORIES]
        limitation = len(directories) > _MAX_ROOT_DIRECTORIES
        status = "partial" if truncated or limitation else "observed"
        message = "Root-level file and directory counts describe the inspected recursive-tree sample."
        if truncated:
            message += " GitHub marked the tree response truncated."
        if limitation:
            message += f" The displayed directory list is limited to {_MAX_ROOT_DIRECTORIES} entries."
        return RepoHealthFinding(
            "repository_structure",
            status,
            message,
            (
                RepoHealthEvidence(endpoint, "root_entry_count_sample", len(root_entries)),
                RepoHealthEvidence(endpoint, "root_directory_count_sample", len(directories)),
                RepoHealthEvidence(endpoint, "root_directories_sample", visible),
                RepoHealthEvidence(endpoint, "tree_entry_sample_count", len(entries)),
                RepoHealthEvidence(endpoint, "tree_entry_sample_limit", _MAX_TREE_ENTRIES),
                RepoHealthEvidence(endpoint, "tree_truncated", truncated),
            ),
        )

    @staticmethod
    def _tree_readme_paths(entries: list[dict[str, Any]]) -> list[str]:
        paths = [
            entry["path"].lower()
            for entry in entries
            if isinstance(entry.get("path"), str) and entry.get("type") == "blob"
        ]
        return sorted(
            path
            for path in paths
            if path.rsplit("/", 1)[-1] == "readme"
            or path.rsplit("/", 1)[-1].startswith("readme.")
        )

    @staticmethod
    def _documentation_finding(
        tree_endpoint: str,
        entries: list[dict[str, Any]] | None,
        tree_truncated: bool | None,
    ) -> RepoHealthFinding:
        evidence: list[RepoHealthEvidence] = []
        if entries is None:
            evidence.append(RepoHealthEvidence(tree_endpoint, "documentation_files", "unavailable"))
            return RepoHealthFinding(
                "documentation_presence",
                "unavailable",
                "Documentation presence could not be determined because the repository tree was unavailable.",
                tuple(evidence),
            )

        paths = [
            entry["path"].lower()
            for entry in entries
            if isinstance(entry.get("path"), str) and entry.get("type") == "blob"
        ]
        tree_readmes = RepositoryHealthService._tree_readme_paths(entries)
        evidence.append(
            RepoHealthEvidence(tree_endpoint, "readme_paths_in_tree", tree_readmes[:10])
        )
        for key, predicate in _DOCUMENTS.items():
            found = sorted(path for path in paths if predicate(path))
            value: Any
            if found:
                value = found[:10]
            elif tree_truncated:
                value = "unknown_tree_truncated"
            else:
                value = []
            evidence.append(RepoHealthEvidence(tree_endpoint, key, value))
        if tree_truncated:
            evidence.append(RepoHealthEvidence(tree_endpoint, "tree_truncated", True))
            status = "partial"
            summary = "Documentation paths found are listed; absent paths are uncertain because the inspected tree is partial."
        elif not tree_readmes:
            status = "missing"
            summary = "No README-like file was found in the complete inspected tree; other documentation indicators are listed as evidence."
        else:
            status = "observed"
            summary = "README and selected repository guidance files are reported as present or absent; absence is not a quality score."
        return RepoHealthFinding(
            "documentation_presence", status, summary, tuple(evidence)
        )

    @staticmethod
    def _activity_finding(
        endpoint: str,
        commits: tuple[Any, ...],
        sample_limit: int,
        window_days: int,
        now: datetime,
    ) -> RepoHealthFinding:
        if not commits:
            return RepoHealthFinding(
                "recent_activity",
                "unavailable",
                f"No commits were returned for the default branch within the {sample_limit}-commit sample; activity timing is unknown.",
                (
                    RepoHealthEvidence(endpoint, "commit_sample_count", 0),
                    RepoHealthEvidence(endpoint, "commit_sample_limit", sample_limit),
                    RepoHealthEvidence(endpoint, "activity_window_days", window_days),
                ),
            )
        first = commits[0] if isinstance(commits[0], dict) else {}
        timestamp = RepositoryHealthService._commit_timestamp(first)
        raw_sha = first.get("sha")
        sha = raw_sha if isinstance(raw_sha, str) and len(raw_sha) <= 64 else None
        if timestamp is None:
            return RepoHealthFinding(
                "recent_activity",
                "unavailable",
                f"The latest returned commit in the {sample_limit}-commit maximum sample did not include a parseable commit timestamp.",
                (
                    RepoHealthEvidence(endpoint, "latest_commit_sha", sha),
                    RepoHealthEvidence(endpoint, "commit_sample_count", len(commits)),
                    RepoHealthEvidence(endpoint, "commit_sample_limit", sample_limit),
                    RepoHealthEvidence(endpoint, "activity_window_days", window_days),
                ),
            )
        delta_days = (now - timestamp).total_seconds() / 86400
        if delta_days < 0:
            status = "unavailable"
            summary = f"The latest commit in a maximum {sample_limit}-commit sample has a future timestamp; activity recency cannot be classified."
        elif delta_days <= window_days:
            status = "observed"
            summary = f"A commit was observed within the configured {window_days}-day activity window (latest of at most {sample_limit} sampled commits)."
        else:
            status = "attention"
            summary = f"No commit was observed within the configured {window_days}-day activity window in a sample of at most {sample_limit} commits."
        return RepoHealthFinding(
            "recent_activity",
            status,
            summary,
            (
                RepoHealthEvidence(endpoint, "latest_commit_sha", sha),
                RepoHealthEvidence(endpoint, "latest_commit_date", timestamp.isoformat().replace("+00:00", "Z")),
                RepoHealthEvidence(endpoint, "days_since_latest_commit", round(delta_days, 2)),
                RepoHealthEvidence(endpoint, "activity_window_days", window_days),
                RepoHealthEvidence(endpoint, "commit_sample_limit", sample_limit),
                RepoHealthEvidence(endpoint, "commit_sample_count", len(commits)),
            ),
        )

    @staticmethod
    def _commit_timestamp(commit: dict[str, Any]) -> datetime | None:
        commit_data = commit.get("commit")
        if not isinstance(commit_data, dict):
            return None
        for identity_key in ("committer", "author"):
            identity = commit_data.get(identity_key)
            date_value = identity.get("date") if isinstance(identity, dict) else None
            if isinstance(date_value, str) and len(date_value) <= 64:
                try:
                    parsed = datetime.fromisoformat(date_value.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if parsed.tzinfo is not None and parsed.utcoffset() is not None:
                    return parsed.astimezone(timezone.utc)
        return None

    @staticmethod
    def _unavailable_activity(endpoint: str, category: str) -> RepoHealthFinding:
        return RepoHealthFinding(
            "recent_activity",
            "unavailable",
            "Recent activity could not be determined from the commit endpoint.",
            (RepoHealthEvidence(endpoint, "error_category", category),),
        )


def repo_health_check(
    request: RepoHealthRequest,
    source: RepositoryHealthDataSource,
    *,
    as_of: datetime | None = None,
) -> RepoHealthReport:
    """Canonical callable for the `repo_health_check` core service."""
    return RepositoryHealthService(source).run(request, as_of=as_of)
