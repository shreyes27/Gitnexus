from __future__ import annotations

from typing import Any

import pytest

from gitnexus.core.contracts.commit_impact import (
    CommitChangedFileData,
    CommitImpactData,
    CommitImpactRequest,
)
from gitnexus.core.contracts.errors import CommitImpactError, RepositoryDataError
from gitnexus.core.services.commit_impact_analyzer import commit_impact_analyzer

SHA = "a" * 40
PARENT = "b" * 40
ENDPOINT = f"/repos/acme/ledger/commits/{SHA}"
COMMIT_URL = f"https://github.com/acme/ledger/commit/{SHA}"


def changed(
    path: str,
    status: str = "modified",
    *,
    previous_path: str | None = None,
    additions: int | None = 2,
    deletions: int | None = 1,
    changes: int | None = 3,
    patch_chars: int = 40,
    patch_available: bool = True,
    patch_truncated: bool = False,
) -> CommitChangedFileData:
    return CommitChangedFileData(
        path, status, previous_path, additions, deletions, changes,
        patch_chars, patch_available, patch_truncated,
    )


def commit_data(
    files: tuple[Any, ...] = (),
    *,
    files_available: bool = True,
    files_truncated: bool = False,
    pages_fetched: int = 1,
    parents: tuple[str, ...] = (PARENT,),
    message: str = "Update repository behavior",
    additions: int | None = 5,
    deletions: int | None = 2,
    changes: int | None = 7,
    file_limit: int = 200,
) -> CommitImpactData:
    return CommitImpactData(
        ENDPOINT, SHA, COMMIT_URL, message, "2025-01-01T00:00:00Z",
        "2025-01-01T00:00:00Z", parents, files, files_available,
        pages_fetched, files_truncated, file_limit, additions, deletions, changes,
    )


class FakeSource:
    def __init__(self, data: CommitImpactData | None = None) -> None:
        self.data = data or commit_data()
        self.error: RepositoryDataError | None = None
        self.calls: list[tuple[Any, ...]] = []

    def get_commit(self, owner: str, repository: str, commit_sha: str, **kwargs: Any) -> CommitImpactData:
        self.calls.append((owner, repository, commit_sha, kwargs))
        if self.error:
            raise self.error
        return self.data


def test_reports_direct_changes_and_path_based_areas_with_evidence() -> None:
    source = FakeSource(commit_data((
        changed("src/api/client.py", "modified", additions=8, deletions=2, changes=10),
        changed("src/api/routes.py", "added", additions=10, deletions=0, changes=10),
        changed("docs/guide.md", "deleted", additions=0, deletions=4, changes=4),
        changed("README", "modified", additions=None, deletions=None, changes=None, patch_available=False, patch_chars=0),
    )))
    report = commit_impact_analyzer(CommitImpactRequest("acme", "ledger", SHA), source)

    assert report.tool == "commit_impact_analyzer"
    assert report.commit_sha == SHA
    assert report.commit_url == COMMIT_URL
    assert report.message == "Update repository behavior"
    assert (report.commit_additions, report.commit_deletions, report.commit_changes) == (5, 2, 7)
    assert {item.path: item.status for item in report.directly_changed_files} == {
        "src/api/client.py": "modified",
        "src/api/routes.py": "added",
        "docs/guide.md": "deleted",
        "README": "modified",
    }
    by_path = {item.path: item for item in report.directly_changed_files}
    assert by_path["docs/guide.md"].directory == "docs"
    assert by_path["docs/guide.md"].extension == ".md"
    assert by_path["src/api/client.py"].patch_status == "available"
    assert by_path["README"].patch_status == "not_returned"
    assert any("binary content and omitted patch" in item for item in report.limitations)
    assert any("Per-file additions, deletions, or change counts were unavailable" in item for item in report.limitations)

    directory = next(area for area in report.potentially_impacted_areas if area.kind == "directory" and area.name == "src")
    assert directory.classification == "potentially_impacted_area"
    assert directory.commit_sha == SHA and directory.commit_url == COMMIT_URL
    assert directory.file_count == 2
    assert {item.path for item in directory.evidence} == {"src/api/client.py", "src/api/routes.py"}
    assert "directly changed paths" in directory.explanation
    assert "does not establish runtime" in directory.explanation
    extension = next(area for area in report.potentially_impacted_areas if area.kind == "extension" and area.name == ".py")
    assert extension.file_count == 2
    assert all(item.path for item in extension.evidence)
    assert source.calls[0][3] == {
        "max_files": 200,
        "max_patch_chars_per_file": 4_000,
        "max_total_patch_chars": 40_000,
    }


def test_merge_commit_metadata_and_limitations_are_explicit() -> None:
    report = commit_impact_analyzer(
        CommitImpactRequest("acme", "ledger", SHA),
        FakeSource(commit_data((changed("src/main.py"),), parents=(PARENT, "c" * 40))),
    )
    assert report.is_merge_commit is True
    assert report.parent_shas == (PARENT, "c" * 40)
    assert any("not compared separately against each parent" in item for item in report.limitations)


def test_parent_list_is_capped_and_disclosed() -> None:
    parent_shas = tuple(f"{index:040x}" for index in range(1, 24))
    report = commit_impact_analyzer(
        CommitImpactRequest("acme", "ledger", SHA),
        FakeSource(commit_data((), parents=parent_shas)),
    )
    assert len(report.parent_shas) == 20
    assert report.is_merge_commit is True
    assert any("first 20 parent SHAs" in item for item in report.limitations)


@pytest.mark.parametrize("status", ["copied", "changed"])
def test_copied_and_changed_statuses_are_preserved(status: str) -> None:
    report = commit_impact_analyzer(
        CommitImpactRequest("acme", "ledger", SHA),
        FakeSource(commit_data((changed("src/copied.py", status),))),
    )
    assert report.directly_changed_files[0].status == status


def test_oversized_message_and_invalid_dates_are_bounded_and_disclosed() -> None:
    data = commit_data(message="m" * 5_000)
    invalid_dates = CommitImpactData(
        data.endpoint, data.sha, data.html_url, data.message, "not-a-date", None,
        data.parents, data.files, data.files_available, data.pages_fetched,
        data.files_truncated, data.file_limit, data.additions, data.deletions, data.changes,
    )
    report = commit_impact_analyzer(CommitImpactRequest("acme", "ledger", SHA), FakeSource(invalid_dates))
    assert len(report.message) == 4_000
    assert report.author_date is None and report.committer_date is None
    assert any("message was truncated" in item for item in report.limitations)
    assert any("timestamp was not provided" in item for item in report.limitations)


def test_renames_are_direct_changes_and_group_old_and_new_paths() -> None:
    report = commit_impact_analyzer(
        CommitImpactRequest("acme", "ledger", SHA),
        FakeSource(commit_data((changed("docs/renamed.md", "renamed", previous_path="src/old.py"),))),
    )
    file_change = report.directly_changed_files[0]
    assert file_change.status == "renamed"
    assert file_change.previous_path == "src/old.py"
    directories = {area.name for area in report.potentially_impacted_areas if area.kind == "directory"}
    extensions = {area.name for area in report.potentially_impacted_areas if area.kind == "extension"}
    assert directories == {"docs", "src"}
    assert extensions == {".md", ".py"}


def test_rename_without_previous_path_is_kept_but_disclosed() -> None:
    report = commit_impact_analyzer(
        CommitImpactRequest("acme", "ledger", SHA),
        FakeSource(commit_data((changed("docs/current.md", "renamed"),))),
    )
    assert report.directly_changed_files[0].status == "renamed"
    assert report.directly_changed_files[0].previous_path is None
    assert any("without its previous path" in item for item in report.limitations)


def test_missing_file_list_is_unavailable_not_an_empty_impact_claim() -> None:
    report = commit_impact_analyzer(
        CommitImpactRequest("acme", "ledger", SHA),
        FakeSource(commit_data((), files_available=False, pages_fetched=0)),
    )
    assert report.files_available is False
    assert report.directly_changed_files == ()
    assert report.potentially_impacted_areas == ()
    assert any("did not return a changed-file list" in item for item in report.limitations)


def test_contract_default_missing_patch_keeps_the_direct_change() -> None:
    report = commit_impact_analyzer(
        CommitImpactRequest("acme", "ledger", SHA),
        FakeSource(commit_data((CommitChangedFileData("src/main.py", "modified"),))),
    )
    assert len(report.directly_changed_files) == 1
    assert report.directly_changed_files[0].patch_status == "not_returned"
    assert any("patch text" in item for item in report.limitations)


def test_file_and_patch_limits_are_enforced_and_truncation_disclosed() -> None:
    request = CommitImpactRequest(
        "acme", "ledger", SHA, max_files=2,
        max_patch_chars_per_file=10, max_total_patch_chars=12,
    )
    data = commit_data((
        changed("src/one.py", patch_chars=10, patch_truncated=True),
        changed("src/two.py", patch_chars=2, patch_truncated=True),
    ), files_truncated=True, file_limit=2)
    report = commit_impact_analyzer(request, FakeSource(data))
    assert len(report.directly_changed_files) == 2
    assert report.files_truncated is True
    assert all(item.patch_status == "truncated" for item in report.directly_changed_files)
    assert any("configured 2-file limit" in item for item in report.limitations)
    assert any("patches were truncated" in item for item in report.limitations)


def test_total_patch_budget_overrun_from_provider_is_rejected() -> None:
    data = commit_data((
        changed("src/one.py", patch_chars=4),
        changed("src/two.py", patch_chars=4),
    ))
    with pytest.raises(CommitImpactError) as caught:
        commit_impact_analyzer(
            CommitImpactRequest("acme", "ledger", SHA, max_total_patch_chars=6), FakeSource(data)
        )
    assert caught.value.category == "invalid_response"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"owner": "bad/name", "repository": "repo", "commit_sha": SHA},
        {"owner": "acme", "repository": "..", "commit_sha": SHA},
        {"owner": "acme", "repository": "repo", "commit_sha": "not-a-sha"},
        {"owner": "acme", "repository": "repo", "commit_sha": "a" * 6},
        {"owner": "acme", "repository": "repo", "commit_sha": SHA, "max_files": 301},
        {"owner": "acme", "repository": "repo", "commit_sha": SHA, "max_files": True},
        {"owner": "acme", "repository": "repo", "commit_sha": SHA, "max_patch_chars_per_file": 10_001},
        {"owner": "acme", "repository": "repo", "commit_sha": SHA, "max_total_patch_chars": 100_001},
    ],
)
def test_request_rejects_malformed_or_unbounded_values(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        CommitImpactRequest(**kwargs)


@pytest.mark.parametrize(
    "file_data",
    [
        CommitChangedFileData("../secret.py", "modified"),
        CommitChangedFileData("/root.py", "modified"),
        CommitChangedFileData("src\\bad.py", "modified"),
        CommitChangedFileData("src/main.py", "unknown"),
        CommitChangedFileData("src/main.py", "modified", additions=-1),
        CommitChangedFileData("src/main.py", "renamed", previous_path="../old.py"),
        CommitChangedFileData("src/main.py", "modified", patch_chars=4_001, patch_available=True),
        CommitChangedFileData("s" * 1_025, "modified"),
    ],
)
def test_malformed_file_entries_are_excluded_and_disclosed(file_data: CommitChangedFileData) -> None:
    report = commit_impact_analyzer(
        CommitImpactRequest("acme", "ledger", SHA), FakeSource(commit_data((file_data,)))
    )
    assert report.directly_changed_files == ()
    assert report.files_truncated is True
    assert any("malformed changed-file entries were excluded" in item for item in report.limitations)


def test_rejects_response_for_a_different_commit() -> None:
    data = commit_data()
    wrong = CommitImpactData(
        data.endpoint, "c" * 40, data.html_url, data.message, data.author_date,
        data.committer_date, data.parents, data.files, data.files_available,
        data.pages_fetched, data.files_truncated, data.file_limit,
    )
    with pytest.raises(CommitImpactError, match="did not match"):
        commit_impact_analyzer(CommitImpactRequest("acme", "ledger", SHA), FakeSource(wrong))


def test_rate_limit_and_provider_errors_are_safe() -> None:
    source = FakeSource()
    source.error = RepositoryDataError("rate_limited", retry_after_seconds=37)
    with pytest.raises(CommitImpactError) as caught:
        commit_impact_analyzer(CommitImpactRequest("acme", "ledger", SHA), source)
    assert caught.value.category == "rate_limited"
    assert caught.value.retry_after_seconds == 37
    assert "Commit data could not be retrieved" in str(caught.value)
