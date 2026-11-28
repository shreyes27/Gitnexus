from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from gitnexus.core.contracts.duplicate_issues import DuplicateIssueDataPage, DuplicateIssueRequest
from gitnexus.core.contracts.errors import DuplicateIssueError, RepositoryDataError
from gitnexus.core.services.duplicate_issue_detector import duplicate_issue_detector

ENDPOINT = "/repos/acme/ledger/issues?state=all"


def issue(number: int, title: str, body: str | None = "") -> dict[str, Any]:
    return {
        "number": number,
        "title": title,
        "body": body,
        "html_url": f"https://github.com/acme/ledger/issues/{number}",
    }


class FakeSource:
    def __init__(self, items: tuple[Any, ...], *, truncated: bool = False) -> None:
        self.items = items
        self.truncated = truncated
        self.calls: list[tuple[str, str, int]] = []
        self.error: RepositoryDataError | None = None

    def get_issues(self, owner: str, repository: str, *, limit: int) -> DuplicateIssueDataPage:
        self.calls.append((owner, repository, limit))
        if self.error:
            raise self.error
        return DuplicateIssueDataPage(self.items, ENDPOINT, 1, self.truncated, limit)


def test_finds_candidate_with_urls_scores_and_field_evidence() -> None:
    source = FakeSource((
        issue(1, "CSV export omits archived projects", "The generated CSV report leaves archived projects out."),
        issue(2, "Archived projects missing from CSV export", "Archived projects are not included in the generated CSV report."),
        issue(3, "Document local setup", "Add developer installation instructions."),
    ))

    report = duplicate_issue_detector(DuplicateIssueRequest("acme", "ledger", similarity_threshold=0.55), source)

    assert report.tool == "duplicate_issue_detector"
    assert [(c.issue_number, c.compared_issue_number) for c in report.candidates] == [(1, 2)]
    candidate = report.candidates[0]
    assert candidate.issue_url.endswith("/1")
    assert candidate.compared_issue_url.endswith("/2")
    assert 0 <= candidate.similarity_score <= 1
    assert candidate.title_similarity > 0
    assert candidate.description_similarity is not None
    assert {e.field for e in candidate.evidence} == {"title", "description"}
    assert all(e.shared_terms for e in candidate.evidence)
    assert "potential duplicate" in candidate.explanation
    assert "not a confirmed duplicate" in candidate.explanation
    assert source.calls == [("acme", "ledger", 200)]


def test_normalization_is_casefolded_nfkc_and_punctuation_insensitive() -> None:
    source = FakeSource((issue(1, "ＲＥＳＥＴ: LOGIN!", None), issue(2, "reset login", None)))
    report = duplicate_issue_detector(DuplicateIssueRequest("acme", "ledger", similarity_threshold=1), source)
    assert len(report.candidates) == 1
    assert report.candidates[0].similarity_score == 1.0
    assert report.candidates[0].evidence[0].shared_terms == ("login", "reset")


def test_short_generic_titles_and_common_issue_terms_are_not_enough_evidence() -> None:
    source = FakeSource((
        issue(1, "Bug", None),
        issue(2, "BUG!", ""),
        issue(3, "The issue is broken", "This issue is broken"),
    ))
    report = duplicate_issue_detector(DuplicateIssueRequest("acme", "ledger"), source)
    assert report.candidates == ()


def test_negation_is_preserved_in_similarity_tokens() -> None:
    source = FakeSource((
        issue(1, "Search does not refresh", None),
        issue(2, "Search refreshes", None),
    ))
    report = duplicate_issue_detector(DuplicateIssueRequest("acme", "ledger"), source)
    assert report.candidates == ()


def test_identical_informative_issues_remain_candidates() -> None:
    source = FakeSource((
        issue(1, "OAuth callback fails after renewal", "Callback fails when renewing an expired session."),
        issue(2, "OAuth callback fails after renewal", "Callback fails when renewing an expired session."),
    ))
    report = duplicate_issue_detector(DuplicateIssueRequest("acme", "ledger"), source)
    assert len(report.candidates) == 1
    assert report.candidates[0].similarity_score == 1.0
    assert len(report.candidates[0].evidence[0].shared_terms) >= 2


def test_missing_or_empty_descriptions_use_title_similarity_only() -> None:
    source = FakeSource((issue(1, "Fix the broken search index", None), issue(2, "Fix broken search index", "")))
    report = duplicate_issue_detector(DuplicateIssueRequest("acme", "ledger", similarity_threshold=0.5), source)
    candidate = report.candidates[0]
    assert candidate.description_similarity is None
    assert [e.field for e in candidate.evidence] == ["title"]
    assert candidate.similarity_score == candidate.title_similarity


def test_long_description_is_bounded_and_disclosed() -> None:
    source = FakeSource((
        issue(1, "shared title", "common " * 5_000),
        issue(2, "shared title", "common " * 5_000),
    ))
    report = duplicate_issue_detector(DuplicateIssueRequest("acme", "ledger"), source)
    assert any("descriptions were truncated to 4000 characters" in item for item in report.limitations)


def test_excludes_pull_requests_deleted_and_malformed_items() -> None:
    pr = issue(2, "same issue title") | {"pull_request": {"url": "https://api.github.com/pulls/2"}}
    deleted = issue(3, "same issue title") | {"state": "deleted"}
    malformed = {"number": 4, "title": "same issue title", "html_url": "javascript:bad"}
    source = FakeSource((issue(1, "same issue title"), pr, deleted, malformed))
    report = duplicate_issue_detector(DuplicateIssueRequest("acme", "ledger", similarity_threshold=0), source)
    assert report.issues_considered == 1
    assert report.candidates == ()
    assert any("3 malformed, deleted, or pull-request" in x for x in report.limitations)


def test_does_not_compare_issue_with_itself_and_deduplicates_issue_numbers() -> None:
    same_number = issue(1, "repeated title")
    source = FakeSource((same_number, same_number, issue(2, "different words")))
    report = duplicate_issue_detector(DuplicateIssueRequest("acme", "ledger", similarity_threshold=0), source)
    assert report.issues_considered == 2
    assert report.comparisons_performed == 1
    assert not any(c.issue_number == c.compared_issue_number for c in report.candidates)


def test_fetch_and_comparison_caps_are_reported() -> None:
    source = FakeSource(tuple(issue(i, f"repeated common title {i}") for i in range(1, 8)), truncated=True)
    report = duplicate_issue_detector(
        DuplicateIssueRequest("acme", "ledger", similarity_threshold=0, max_issues=7, max_comparisons=3),
        source,
    )
    assert source.calls[0][2] == 7
    assert report.issues_considered == 7
    assert report.comparisons_performed == 3
    assert report.truncated is True
    assert any("issue or pagination limit" in item for item in report.limitations)
    assert any("comparison processing stopped" in item for item in report.limitations)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"owner": "bad/name", "repository": "repo"},
        {"owner": "acme", "repository": ".."},
        {"owner": "acme", "repository": "repo", "similarity_threshold": -0.1},
        {"owner": "acme", "repository": "repo", "similarity_threshold": 1.1},
        {"owner": "acme", "repository": "repo", "similarity_threshold": True},
        {"owner": "acme", "repository": "repo", "max_issues": 201},
        {"owner": "acme", "repository": "repo", "max_issues": True},
        {"owner": "acme", "repository": "repo", "max_comparisons": 50_001},
        {"owner": "acme", "repository": "repo", "max_comparisons": 20_001},
        {"owner": "acme", "repository": "repo", "max_comparisons": 0},
    ],
)
def test_request_rejects_malformed_or_unbounded_inputs(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        DuplicateIssueRequest(**kwargs)


def test_provider_error_becomes_safe_domain_error_with_retry_guidance() -> None:
    source = FakeSource(())
    source.error = RepositoryDataError("rate_limited", retry_after_seconds=45)
    with pytest.raises(DuplicateIssueError) as caught:
        duplicate_issue_detector(DuplicateIssueRequest("acme", "ledger"), source)
    assert caught.value.category == "rate_limited"
    assert caught.value.retry_after_seconds == 45
    assert "Issue data could not be retrieved" in str(caught.value)


def test_rejects_malformed_or_unbounded_provider_response() -> None:
    class InvalidSource:
        def get_issues(self, owner: str, repository: str, *, limit: int) -> Any:
            return DuplicateIssueDataPage(tuple(issue(i, "title") for i in range(1, limit + 2)), ENDPOINT, 1, False, limit)

    with pytest.raises(DuplicateIssueError) as caught:
        duplicate_issue_detector(DuplicateIssueRequest("acme", "ledger", max_issues=2), InvalidSource())
    assert caught.value.category == "invalid_response"


def test_rejects_provider_response_with_unbounded_provenance() -> None:
    class InvalidSource:
        def get_issues(self, owner: str, repository: str, *, limit: int) -> Any:
            return DuplicateIssueDataPage((), "x" * 2_049, 1, False, limit)

    with pytest.raises(DuplicateIssueError) as caught:
        duplicate_issue_detector(DuplicateIssueRequest("acme", "ledger"), InvalidSource())
    assert caught.value.category == "invalid_response"


def test_documented_benchmark_expected_candidates() -> None:
    path = Path(__file__).parent / "fixtures" / "duplicate_issue_benchmark.json"
    benchmark = json.loads(path.read_text(encoding="utf-8"))
    source = FakeSource(tuple(benchmark["issues"]))
    report = duplicate_issue_detector(
        DuplicateIssueRequest("acme", "ledger", similarity_threshold=benchmark["threshold"]), source
    )
    actual = [[candidate.issue_number, candidate.compared_issue_number] for candidate in report.candidates]
    assert actual == benchmark["expected_candidate_pairs"]
    expected = {tuple(pair) for pair in benchmark["expected_candidate_pairs"]}
    negatives = {tuple(pair) for pair in benchmark["expected_non_candidate_pairs"]}
    predicted = {tuple(pair) for pair in actual}
    true_positives = len(predicted & expected)
    false_positives = len(predicted & negatives)
    false_negatives = len(expected - predicted)
    precision = true_positives / (true_positives + false_positives)
    recall = true_positives / (true_positives + false_negatives)
    assert (precision, recall) == (1.0, 1.0)
