from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import gitnexus.core.services.contribution_analyzer as analyzer_module
from gitnexus.core.contracts.contribution import ContributionCommitPage, ContributionRequest
from gitnexus.core.contracts.errors import ContributionAnalysisError, RepositoryDataError
from gitnexus.core.services.contribution_analyzer import contribution_analyzer

UTC = timezone.utc
START = datetime(2025, 1, 1, tzinfo=UTC)
END = datetime(2025, 1, 15, tzinfo=UTC)
ENDPOINT = "/repos/acme/repo/commits"


def commit(sha, date, *, login=None, account_type=None, name=None, email=None, parents=1, committer_date=None):
    return {
        "sha": sha * 40 if len(sha) == 1 else sha,
        "commit": {
            "author": {"name": name, "email": email, "date": date},
            "committer": {"name": "Committer Name", "email": "committer@example.test",
                          "date": committer_date or date},
        },
        "author": {"login": login, "type": account_type} if login else None,
        "parents": [{"sha": str(index + 1) * 40} for index in range(parents)] if parents is not None else None,
    }


class FakeSource:
    def __init__(self, items=(), *, truncated=False, pages=1, history_status="available", error=None):
        self.items = tuple(items)
        self.truncated = truncated
        self.pages = pages
        self.history_status = history_status
        self.error = error
        self.calls = []

    def list_commits(self, owner, repository, *, since, until, max_commits, max_pages, timeout_seconds):
        self.calls.append((owner, repository, since, until, max_commits, max_pages, timeout_seconds))
        if self.error:
            raise self.error
        return ContributionCommitPage(ENDPOINT, self.items[:max_commits], self.pages,
                                      self.truncated or len(self.items) > max_commits,
                                      max_commits, self.history_status)


def request(**kwargs):
    return ContributionRequest("acme", "repo", START, END, **kwargs)


def test_empty_repository_result_has_zero_counts_and_no_fabricated_periods():
    report = contribution_analyzer(request(), FakeSource())
    assert report.total_observed_commits == 0
    assert report.distinct_contributors_observed == 0
    assert report.activity_periods == () and report.contributors == ()
    assert report.unattributed_percent == 0
    assert report.commit_count_is_complete is True


def test_http_conflict_empty_or_unavailable_never_claims_complete_empty_repository():
    report = contribution_analyzer(request(), FakeSource(pages=0, history_status="empty_or_unavailable"))
    assert report.history_status == "empty_or_unavailable"
    assert report.commit_count_is_complete is False
    assert any("not asserted as fact" in item for item in report.limitations)


def test_single_contributor_counts_distribution_and_daily_buckets_are_calculated():
    values = [
        commit("a", "2025-01-01T12:00:00Z", login="Alice", name="Alice A", email="a@example.test"),
        commit("b", "2025-01-02T12:00:00Z", login="alice", name="Alice Alias", email="alias@example.test"),
        commit("c", "2025-01-08T12:00:00Z", login="alice", name="Alice A", email="a@example.test"),
    ]
    source = FakeSource(values)
    report = contribution_analyzer(request(bucket="day"), source)
    assert report.total_observed_commits == 3
    assert report.distinct_contributors_observed == 1
    contributor = report.contributors[0]
    assert contributor.github_login == "Alice"
    assert contributor.author_names == ("Alice A", "Alice Alias")
    assert contributor.author_emails == ("a@example.test", "alias@example.test")
    assert contributor.commit_count == 3 and contributor.percent_of_observed_commits == 100
    assert [item.commit_count for item in report.activity_periods] == [1, 1, 1]
    assert len(report.highest_activity_periods) == 3


def test_multiple_linked_unlinked_and_unattributed_identities_are_separate():
    values = [
        commit("a", "2025-01-01T12:00:00Z", login="zoe", name="Zoe", email="z@e.test"),
        commit("b", "2025-01-02T12:00:00Z", login="amy", name="Amy", email="a@e.test"),
        commit("c", "2025-01-03T12:00:00Z", name="Pat", email="pat@e.test"),
        commit("d", "2025-01-04T12:00:00Z", name="Pat 2", email="pat@e.test"),
        commit("e", "2025-01-05T12:00:00Z"),
    ]
    report = contribution_analyzer(request(top_contributors=1), FakeSource(values))
    assert report.total_observed_commits == 5
    assert report.distinct_contributors_observed == 3
    assert report.top_contributors[0].identity_type == "unlinked_author_metadata"
    assert report.top_contributors[0].commit_count == 2
    assert report.other_github_contributors.commit_count == 2
    assert report.other_github_contributors.percent_of_observed_commits == 40
    assert len(report.unlinked_author_groups) == 1
    assert report.unlinked_author_groups[0].commit_count == 2
    assert report.unattributed_commit_count == 1 and report.unattributed_percent == 20
    assert sum(item.commit_count for item in report.contributors) + report.unlinked_author_groups[0].commit_count + report.unattributed_commit_count == 5
    assert sum(item.commit_count for item in report.activity_periods) == report.total_observed_commits
    assert len(report.contributors) + report.unlinked_author_identity_groups_observed == report.distinct_contributors_observed
    assert sum(item.percent_of_observed_commits for item in report.contributors) + sum(
        item.percent_of_observed_commits for item in report.unlinked_author_groups
    ) + report.unattributed_percent == 100


def test_unlinked_identity_groups_use_email_then_name_without_guessing_cross_identity():
    values = [
        commit("a", "2025-01-01T12:00:00Z", name="Taylor", email="first@example.test"),
        commit("b", "2025-01-02T12:00:00Z", name="Taylor", email="second@example.test"),
        commit("c", "2025-01-03T12:00:00Z", name="No Email"),
        commit("d", "2025-01-04T12:00:00Z", name=" no email "),
    ]
    report = contribution_analyzer(request(), FakeSource(values))
    assert report.unlinked_author_identity_groups_observed == 3
    assert sorted(item.commit_count for item in report.unlinked_author_groups) == [1, 1, 2]
    assert all(item.github_login is None for item in report.unlinked_author_groups)


def test_bot_classification_uses_only_explicit_github_author_type():
    report = contribution_analyzer(request(), FakeSource([
        commit("a", "2025-01-01T00:00:00Z", login="build-bot[bot]", account_type="Bot"),
        commit("b", "2025-01-02T00:00:00Z", login="ordinary-login", account_type="User"),
        commit("c", "2025-01-03T00:00:00Z", name="release-bot", email="bot@example.test"),
    ]))
    by_login = {item.github_login: item for item in report.contributors}
    assert by_login["build-bot[bot]"].is_bot is True
    assert by_login["ordinary-login"].is_bot is False
    assert report.unlinked_author_groups[0].is_bot is None


def test_inconsistent_bot_type_for_one_login_remains_unknown():
    report = contribution_analyzer(request(), FakeSource([
        commit("a", "2025-01-01T00:00:00Z", login="service", account_type="Bot"),
        commit("b", "2025-01-02T00:00:00Z", login="SERVICE", account_type="User"),
    ]))
    assert len(report.contributors) == 1
    assert report.contributors[0].is_bot is None


def test_duplicate_commit_sha_is_counted_once_and_merge_commit_included_once():
    first = commit("a", "2025-01-01T12:00:00Z", login="merge-author", parents=2)
    duplicate = commit("a", "2025-01-01T12:00:00Z", login="other-author", parents=1)
    report = contribution_analyzer(request(), FakeSource([first, duplicate]))
    assert report.total_observed_commits == 1
    assert report.duplicate_commit_records_ignored == 1
    assert report.merge_commits_observed == 1
    assert report.contributors[0].github_login == "merge-author"


def test_committer_timestamp_controls_window_and_timezone_boundaries():
    values = [
        commit("a", "2024-12-30T23:00:00-02:00", login="early", committer_date="2025-01-01T00:00:00Z"),
        commit("b", "2025-01-10T00:00:00Z", login="before", committer_date="2024-12-31T23:59:59Z"),
        commit("c", "2025-01-14T23:59:59Z", login="last"),
        commit("d", "2025-01-15T00:00:00Z", login="end"),
    ]
    source = FakeSource(values)
    report = contribution_analyzer(request(bucket="day"), source)
    assert report.total_observed_commits == 2
    assert [item.start_utc for item in report.activity_periods] == ["2025-01-01T00:00:00Z", "2025-01-14T00:00:00Z"]
    assert report.window_semantics == "inclusive_start_exclusive_end"
    assert source.calls[0][2] == "2024-12-31T23:59:59Z"  # bounded lookback; core reapplies start
    assert source.calls[0][3] == "2025-01-15T00:00:00Z"


def test_week_buckets_are_monday_utc_and_clipped_to_requested_window():
    window_start = datetime(2025, 1, 8, 12, tzinfo=UTC)
    window_end = datetime(2025, 1, 20, tzinfo=UTC)
    req = ContributionRequest("acme", "repo", window_start, window_end, bucket="week")
    report = contribution_analyzer(req, FakeSource([
        commit("a", "2025-01-08T13:00:00Z", login="x"),
        commit("b", "2025-01-13T13:00:00Z", login="y"),
    ]))
    assert [(p.start_utc, p.end_utc, p.commit_count) for p in report.activity_periods] == [
        ("2025-01-08T12:00:00Z", "2025-01-13T00:00:00Z", 1),
        ("2025-01-13T00:00:00Z", "2025-01-20T00:00:00Z", 1),
    ]


def test_missing_author_committer_parent_and_invalid_timestamps_are_disclosed():
    values = [
        commit("a", "2025-01-02T00:00:00Z", parents=None),
        {**commit("b", "not-a-date", login="x"), "commit": {"author": {"name": "X"}, "committer": {"date": "bad"}}},
        {"sha": "c" * 40, "commit": {"author": {"name": "Y"}, "committer": {"date": "2025-01-03T00:00:00Z"}}, "author": "unexpected", "parents": []},
    ]
    report = contribution_analyzer(request(), FakeSource(values))
    assert report.total_observed_commits == 2
    assert report.commits_without_committer_date == 1
    assert report.merge_status_unknown_commits == 1
    assert report.unattributed_commit_count == 1
    assert report.malformed_identity_records == 2
    assert not report.commit_count_is_complete and not report.identity_attribution_complete


def test_truncated_page_and_top_limit_preserve_partial_results_and_percentages():
    values = [commit(ch, "2025-01-01T00:00:00Z", login=login) for ch, login in zip("abc", ["z", "y", "x"])]
    report = contribution_analyzer(request(top_contributors=1), FakeSource(values, truncated=True, pages=2))
    assert report.total_observed_commits == 3 and report.commits_truncated
    assert report.commit_count_is_complete is False
    assert report.contributors[0].github_login == "x"  # deterministic tie order
    assert report.other_github_contributors.commit_count == 2
    assert report.top_contributors[0].percent_of_observed_commits + report.other_github_contributors.percent_of_observed_commits == 100


def test_limits_provider_errors_and_malformed_page_are_safe():
    with pytest.raises(ContributionAnalysisError) as caught:
        contribution_analyzer(request(), FakeSource(error=RepositoryDataError("rate_limited", retry_after_seconds=37)))
    assert caught.value.category == "rate_limited" and caught.value.retry_after_seconds == 37

    bad = FakeSource([commit("a", "2025-01-01T00:00:00Z")])
    bad.list_commits = lambda *args, **kwargs: ContributionCommitPage("/bad?token=secret", (), 0, False, kwargs["max_commits"])
    with pytest.raises(ContributionAnalysisError) as invalid:
        contribution_analyzer(request(), bad)
    assert invalid.value.category == "invalid_response" and "secret" not in str(invalid.value)

    class UnexpectedSource(FakeSource):
        def list_commits(self, *args, **kwargs):
            raise RuntimeError("password=provider-secret")

    with pytest.raises(ContributionAnalysisError) as provider_error:
        contribution_analyzer(request(), UnexpectedSource())
    assert provider_error.value.category == "provider_error"
    assert "provider-secret" not in str(provider_error.value)


@pytest.mark.parametrize("kwargs", [
    {"since": datetime(2025, 1, 1)},
    {"until": datetime(2025, 1, 1)},
    {"since": END, "until": START},
    {"until": START + timedelta(days=366)},
    {"bucket": []},
    {"max_commits": 1_001},
    {"max_pages": True},
    {"top_contributors": 0},
])
def test_invalid_or_excessive_request_options_are_rejected(kwargs):
    values = {"owner": "acme", "repository": "repo", "since": START, "until": END}
    values.update(kwargs)
    with pytest.raises(ValueError):
        ContributionRequest(**values)


def test_datetime_microseconds_are_rejected_to_preserve_exact_report_boundaries():
    with pytest.raises(ValueError, match="whole-second"):
        ContributionRequest("acme", "repo", START.replace(microsecond=1), END)


def test_provider_timeout_is_passed_and_post_fetch_deadline_is_partial(monkeypatch):
    ticks = iter((0.0, 0.2, 1.2))
    monkeypatch.setattr(analyzer_module.monotonic_time, "monotonic", lambda: next(ticks))
    source = FakeSource([commit("a", "2025-01-01T00:00:00Z", login="x")])
    report = contribution_analyzer(request(processing_timeout_seconds=1), source)
    assert source.calls[0][-1] == pytest.approx(0.8)
    assert report.commits_truncated and report.total_observed_commits == 0
    assert any("after history retrieval" in item for item in report.limitations)


def test_deterministic_identity_and_activity_ordering():
    values = [
        commit("a", "2025-01-03T00:00:00Z", login="z"),
        commit("b", "2025-01-02T00:00:00Z", login="a"),
        commit("c", "2025-01-01T00:00:00Z", login="m"),
    ]
    first = contribution_analyzer(request(), FakeSource(values)).to_dict()
    second = contribution_analyzer(request(), FakeSource(reversed(values))).to_dict()
    assert first["contributors"] == second["contributors"]
    assert first["activity_periods"] == second["activity_periods"]


def test_case_variants_have_canonical_login_and_stable_metadata_order():
    values = [
        commit("a", "2025-01-01T00:00:00Z", login="Alice", name="ALICE", email="ALICE@EXAMPLE.TEST"),
        commit("b", "2025-01-02T00:00:00Z", login="alice", name="Alice", email="alice@example.test"),
    ]
    forward = contribution_analyzer(request(), FakeSource(values)).to_dict()
    reverse = contribution_analyzer(request(), FakeSource(reversed(values))).to_dict()
    assert forward["contributors"] == reverse["contributors"]
    assert forward["contributors"][0]["github_login"] == "Alice"
    assert forward["contributors"][0]["author_names"] == ("ALICE", "Alice")
    assert forward["contributors"][0]["author_emails"] == ("ALICE@EXAMPLE.TEST", "alice@example.test")
    assert forward["contributors"][0]["evidence_commit_shas"] == reverse["contributors"][0]["evidence_commit_shas"]


def test_abbreviated_or_malformed_sha_is_excluded_and_makes_count_incomplete():
    values = [
        commit("a", "2025-01-01T00:00:00Z", login="valid"),
        {"sha": "abcdef1", "commit": {"committer": {"date": "2025-01-02T00:00:00Z"}}},
    ]
    report = contribution_analyzer(request(), FakeSource(values))
    assert report.total_observed_commits == 1
    assert report.malformed_commit_records == 1
    assert report.commit_count_is_complete is False

