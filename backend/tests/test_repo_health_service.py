from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from gitnexus.core.contracts.errors import RepositoryDataError, RepositoryHealthError
from gitnexus.core.contracts.repo_health import (
    RepoHealthData,
    RepoHealthPage,
    RepoHealthRequest,
)
from gitnexus.core.services.repo_health_check import RepositoryHealthService

AS_OF = datetime(2025, 1, 31, tzinfo=timezone.utc)


def _commit(when: datetime, sha: str = "abc123456789") -> dict[str, Any]:
    return {
        "sha": sha,
        "commit": {"committer": {"date": when.isoformat().replace("+00:00", "Z")}},
    }


class FakeSource:
    def __init__(self) -> None:
        self.metadata: Any = {
            "full_name": "octo/widget",
            "default_branch": "main",
            "description": "A test repository",
            "created_at": "2020-01-01T00:00:00Z",
            "updated_at": "2025-01-30T00:00:00Z",
            "pushed_at": "2025-01-30T00:00:00Z",
            "archived": False,
            "disabled": False,
            "license": {"key": "mit", "name": "MIT License", "spdx_id": "MIT"},
            "open_issues_count": 2,
            "stargazers_count": 20,
            "forks_count": 3,
            "watchers_count": 20,
            "has_issues": True,
            "has_discussions": False,
        }
        self.tree: Any = {
            "tree": [
                {"path": "README.md", "type": "blob"},
                {"path": "LICENSE", "type": "blob"},
                {"path": "CONTRIBUTING.md", "type": "blob"},
                {"path": "src", "type": "tree"},
                {"path": "src/app.py", "type": "blob"},
            ],
            "truncated": False,
        }
        self.languages: Any = {"Python": 1300, "TypeScript": 200}
        self.commits: Any = RepoHealthPage((_commit(AS_OF - timedelta(days=3)),), 1, False)
        self.failures: dict[str, RepositoryDataError] = {}
        self.calls: list[tuple[str, str | None]] = []

    @staticmethod
    def source_endpoint(
        resource: str,
        owner: str,
        repository: str,
        *,
        ref: str | None = None,
    ) -> str:
        suffix = {
            "repository": "",
            "tree": f"/git/trees/{ref}" if ref else "/git/trees/{default_branch}",
            "languages": "/languages",
            "commits": "/commits",
        }[resource]
        return f"/repos/{owner}/{repository}{suffix}"

    def _get(self, key: str, value: Any) -> Any:
        self.calls.append((key, None))
        if key in self.failures:
            raise self.failures[key]
        return value

    def get_repository(self, owner: str, repository: str) -> RepoHealthData[dict[str, Any]]:
        self.calls.append(("repository", f"{owner}/{repository}"))
        if "repository" in self.failures:
            raise self.failures["repository"]
        return RepoHealthData(f"/repos/{owner}/{repository}", self.metadata)

    def get_tree(
        self, owner: str, repository: str, branch: str
    ) -> RepoHealthData[dict[str, Any]]:
        return RepoHealthData(
            f"/repos/{owner}/{repository}/git/trees/{branch}",
            self._get("tree", self.tree),
        )

    def get_languages(
        self, owner: str, repository: str
    ) -> RepoHealthData[dict[str, int]]:
        return RepoHealthData(
            f"/repos/{owner}/{repository}/languages",
            self._get("languages", self.languages),
        )

    def get_recent_commits(
        self, owner: str, repository: str, branch: str
    ) -> RepoHealthData[RepoHealthPage]:
        return RepoHealthData(
            f"/repos/{owner}/{repository}/commits",
            self._get("commits", self.commits),
        )


def _finding(report: Any, key: str) -> Any:
    return next(item for item in report.findings if item.key == key)


def test_service_reports_evidence_for_metadata_structure_docs_languages_and_activity() -> None:
    source = FakeSource()
    report = RepositoryHealthService(source).run(
        RepoHealthRequest("octo", "widget"), as_of=AS_OF
    )

    assert report.tool == "repo_health_check"
    assert report.repository == "octo/widget"
    assert report.analyzed_at == "2025-01-31T00:00:00Z"
    assert not hasattr(report, "score")
    assert _finding(report, "maintenance_state").status == "observed"
    assert _finding(report, "readme_presence").evidence[0].value == ["readme.md"]
    docs = _finding(report, "documentation_presence")
    assert docs.status == "observed"
    assert {item.field for item in docs.evidence} >= {
        "readme_paths_in_tree",
        "license",
        "contributing_guidance",
        "security_policy",
    }
    structure = _finding(report, "repository_structure")
    assert structure.status == "observed"
    assert next(
        item.value
        for item in structure.evidence
        if item.field == "root_entry_count_sample"
    ) == 4
    assert _finding(report, "language_profile").evidence[0].value == {
        "Python": 1300,
        "TypeScript": 200,
    }
    activity = _finding(report, "recent_activity")
    assert activity.status == "observed"
    assert next(item.value for item in activity.evidence if item.field == "latest_commit_sha") == "abc123456789"
    assert next(item.value for item in activity.evidence if item.field == "commit_sample_limit") == 20
    assert "20" in activity.summary
    assert all(item.evidence for item in report.findings)
    assert all(source.status == "ok" for source in report.sources)
    assert report.to_dict()["tool"] == "repo_health_check"


def test_service_flags_configured_stale_activity_window_without_global_score() -> None:
    source = FakeSource()
    source.commits = RepoHealthPage((_commit(AS_OF - timedelta(days=46)),), 1, False)

    report = RepositoryHealthService(source).run(
        RepoHealthRequest("octo", "widget", activity_window_days=30), as_of=AS_OF
    )

    activity = _finding(report, "recent_activity")
    assert activity.status == "attention"
    assert "30-day" in activity.summary
    assert report.activity_window_days == 30


def test_archived_or_disabled_repository_is_reported_with_metadata_evidence() -> None:
    source = FakeSource()
    source.metadata["archived"] = True

    report = RepositoryHealthService(source).run(
        RepoHealthRequest("octo", "widget"), as_of=AS_OF
    )

    maintenance = _finding(report, "maintenance_state")
    assert maintenance.status == "attention"
    assert any(item.field == "archived" and item.value is True for item in maintenance.evidence)


def test_missing_readme_and_truncated_tree_are_reported_without_false_absence() -> None:
    source = FakeSource()
    source.tree["tree"] = [
        entry for entry in source.tree["tree"] if entry["path"] != "README.md"
    ]
    source.tree["truncated"] = True

    report = RepositoryHealthService(source).run(
        RepoHealthRequest("octo", "widget"), as_of=AS_OF
    )

    assert _finding(report, "readme_presence").status == "unavailable"
    assert _finding(report, "repository_structure").status == "partial"
    docs = _finding(report, "documentation_presence")
    assert docs.status == "partial"
    assert next(item.value for item in docs.evidence if item.field == "security_policy") == "unknown_tree_truncated"
    assert any(source.truncated for source in report.sources)
    assert any("tree evidence is partial" in limitation for limitation in report.limitations)


def test_optional_rate_limit_preserves_other_findings_and_retry_hint() -> None:
    source = FakeSource()
    source.failures["languages"] = RepositoryDataError(
        "rate_limited", retry_after_seconds=42
    )

    report = RepositoryHealthService(source).run(
        RepoHealthRequest("octo", "widget"), as_of=AS_OF
    )

    assert _finding(report, "repository_metadata").status == "observed"
    assert _finding(report, "language_profile").status == "unavailable"
    language_source = next(item for item in report.sources if item.endpoint.endswith("/languages"))
    assert language_source.error_category == "rate_limited"
    assert language_source.retry_after_seconds == 42
    assert not any(call[0] == "commits" for call in source.calls)


def test_missing_branch_and_empty_commit_sample_are_not_reported_as_healthy_activity() -> None:
    source = FakeSource()
    source.metadata["default_branch"] = None
    report = RepositoryHealthService(source).run(
        RepoHealthRequest("octo", "widget"), as_of=AS_OF
    )
    assert _finding(report, "repository_structure").status == "unavailable"
    assert _finding(report, "recent_activity").status == "unavailable"
    assert not any(call[0] in {"tree", "commits"} for call in source.calls)

    source = FakeSource()
    source.commits = RepoHealthPage((), 1, False)
    report = RepositoryHealthService(source).run(
        RepoHealthRequest("octo", "widget"), as_of=AS_OF
    )
    assert _finding(report, "recent_activity").status == "unavailable"


def test_invalid_oversized_default_branch_is_not_requested_or_echoed_unbounded() -> None:
    source = FakeSource()
    source.metadata["default_branch"] = "branch" * 2_000

    report = RepositoryHealthService(source).run(
        RepoHealthRequest("octo", "widget"), as_of=AS_OF
    )

    assert _finding(report, "repository_structure").status == "unavailable"
    assert _finding(report, "recent_activity").status == "unavailable"
    assert not any(call[0] in {"tree", "commits"} for call in source.calls)
    branch_evidence = next(
        item.value
        for item in _finding(report, "repository_metadata").evidence
        if item.field == "default_branch"
    )
    assert branch_evidence["truncated"] is True
    assert branch_evidence["original_length"] == 12_000


def test_bad_optional_payloads_become_safe_partial_findings() -> None:
    source = FakeSource()
    source.languages = {"Python": "many"}
    source.tree = {"tree": "unexpected", "truncated": False}

    report = RepositoryHealthService(source).run(
        RepoHealthRequest("octo", "widget"), as_of=AS_OF
    )

    assert _finding(report, "language_profile").status == "unavailable"
    assert _finding(report, "repository_structure").status == "unavailable"
    assert _finding(report, "documentation_presence").status == "unavailable"
    assert {item.error_category for item in report.sources if item.status == "unavailable"} == {
        "invalid_response"
    }


def test_unavailable_tree_makes_readme_and_documentation_status_unavailable() -> None:
    source = FakeSource()
    source.failures["tree"] = RepositoryDataError("permission_denied")

    report = RepositoryHealthService(source).run(
        RepoHealthRequest("octo", "widget"), as_of=AS_OF
    )

    assert _finding(report, "readme_presence").status == "unavailable"
    docs = _finding(report, "documentation_presence")
    assert docs.status == "unavailable"


def test_complete_tree_without_readme_reports_readme_as_missing() -> None:
    source = FakeSource()
    source.tree["tree"] = [
        entry for entry in source.tree["tree"] if entry["path"] != "README.md"
    ]

    report = RepositoryHealthService(source).run(
        RepoHealthRequest("octo", "widget"), as_of=AS_OF
    )

    assert _finding(report, "readme_presence").status == "missing"
    assert _finding(report, "documentation_presence").status == "missing"


def test_language_output_and_tree_processing_are_capped_and_disclosed() -> None:
    source = FakeSource()
    source.languages = {f"Language{i:03}": i for i in range(30)}
    source.tree = {
        "tree": [
            {"path": f"directory-{index:05}", "type": "tree"}
            for index in range(20_005)
        ],
        "truncated": False,
    }

    report = RepositoryHealthService(source).run(
        RepoHealthRequest("octo", "widget"), as_of=AS_OF
    )

    languages = _finding(report, "language_profile")
    assert languages.status == "partial"
    assert len(languages.evidence[0].value) == 25
    assert next(item.value for item in languages.evidence if item.field == "language_count") == 30
    assert next(item.value for item in languages.evidence if item.field == "omitted_language_count") == 5
    structure = _finding(report, "repository_structure")
    assert structure.status == "partial"
    assert next(item.value for item in structure.evidence if item.field == "tree_entry_sample_count") == 20_000
    assert len(next(item.value for item in structure.evidence if item.field == "root_directories_sample")) == 25
    tree_source = next(item for item in report.sources if item.endpoint.endswith("/git/trees/main"))
    assert tree_source.item_count == 20_005
    assert tree_source.truncated is True


@pytest.mark.parametrize(
    ("category", "retry"),
    [("not_found", None), ("permission_denied", None), ("rate_limited", 15), ("timeout", None)],
)
def test_required_metadata_failure_raises_stable_safe_error(category: str, retry: int | None) -> None:
    source = FakeSource()
    source.failures["repository"] = RepositoryDataError(category, retry_after_seconds=retry)

    with pytest.raises(RepositoryHealthError) as caught:
        RepositoryHealthService(source).run(
            RepoHealthRequest("octo", "widget"), as_of=AS_OF
        )

    assert caught.value.category == category
    assert caught.value.retry_after_seconds == retry
    assert "Repository metadata" in str(caught.value)
    assert "token" not in str(caught.value).lower()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"owner": "", "repository": "widget"},
        {"owner": " octo", "repository": "widget"},
        {"owner": "octo/path", "repository": "widget"},
        {"owner": "bad owner", "repository": "widget"},
        {"owner": "-octo", "repository": "widget"},
        {"owner": "a" * 40, "repository": "widget"},
        {"owner": "octo", "repository": ""},
        {"owner": "octo", "repository": "widget/name"},
        {"owner": "octo", "repository": "bad name"},
        {"owner": "octo", "repository": "r" * 101},
        {"owner": "octo", "repository": "widget", "activity_window_days": 0},
        {"owner": "octo", "repository": "widget", "activity_window_days": 3651},
        {"owner": "octo", "repository": "widget", "activity_window_days": True},
    ],
)
def test_request_validation_rejects_invalid_input(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        RepoHealthRequest(**kwargs)


def test_service_rejects_naive_as_of_datetime() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        RepositoryHealthService(FakeSource()).run(
            RepoHealthRequest("octo", "widget"), as_of=datetime(2025, 1, 31)
        )
