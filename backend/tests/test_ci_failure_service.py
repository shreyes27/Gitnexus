from __future__ import annotations

import pytest

from gitnexus.core.contracts.ci_failure import CIFailureData, CIFailureLogData, CIFailureRequest
from gitnexus.core.contracts.errors import CIFailureError, RepositoryDataError
from gitnexus.core.services.ci_failure_diagnoser import ci_failure_diagnoser


def run(conclusion="failure", ident=11):
    return {"id": ident, "name": "CI", "status": "completed", "conclusion": conclusion,
            "html_url": f"https://github.com/acme/repo/actions/runs/{ident}"}


def job(conclusion="failure", steps=None, ident=21):
    return {"id": ident, "name": "test", "status": "completed", "conclusion": conclusion,
            "steps": tuple(steps if steps is not None else [{"name": "Run tests", "number": 2,
                "status": "completed", "conclusion": "failure"}])}


class FakeSource:
    def __init__(self, *, runs=None, jobs=None, logs=None, error=None):
        self.runs = tuple(runs if runs is not None else [run()])
        self.jobs = tuple(jobs if jobs is not None else [job()])
        self.logs = logs if logs is not None else CIFailureLogData("ModuleNotFoundError: No module named 'acme'\nProcess completed with exit code 1.")
        self.error = error
        self.calls = []

    def list_runs(self, owner, repository, *, limit, timeout_seconds):
        self.calls.append("runs")
        if self.error: raise self.error
        return CIFailureData(self.runs[:limit], len(self.runs) > limit, 1)

    def get_jobs(self, owner, repository, run_id, *, limit, timeout_seconds):
        self.calls.append(("jobs", run_id))
        if self.error: raise self.error
        return self.jobs[:limit], len(self.jobs) > limit

    def get_job_log(self, owner, repository, job_id, *, max_bytes, timeout_seconds):
        self.calls.append(("log", job_id, max_bytes))
        if isinstance(self.logs, Exception): raise self.logs
        return self.logs


def test_failure_report_separates_observed_facts_from_hypotheses_and_suggestions():
    report = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), FakeSource())
    assert len(report.findings) == 1
    finding = report.findings[0]
    assert (finding.run_id, finding.run_status, finding.job_id, finding.step_number) == (11, "completed", 21, 2)
    assert finding.conclusion == "failure" and finding.log_status == "available"
    assert finding.excerpts[0].startswith("ModuleNotFoundError")
    assert finding.possible_explanations and finding.suggestions
    assert "confirmed" not in " ".join(finding.possible_explanations).lower()


@pytest.mark.parametrize("conclusion", ["cancelled", "timed_out", "action_required", "startup_failure"])
def test_relevant_failure_conclusions_are_preserved(conclusion):
    report = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), FakeSource(runs=[run(conclusion)], jobs=[job(conclusion)]))
    assert report.findings[0].conclusion == "failure"  # failed step remains the exact observed step outcome
    assert any(f"conclusion: {conclusion}." in fact for fact in report.findings[0].facts)


def test_nonfailure_runs_are_not_requested_for_jobs_and_null_conclusions_are_valid():
    source = FakeSource(runs=[run("success"), {**run(), "conclusion": None, "status": "in_progress"}])
    report = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), source)
    assert report.findings == ()
    assert source.calls == ["runs"]


@pytest.mark.parametrize("conclusion", ["success", "skipped", "neutral"])
def test_successful_skipped_and_neutral_runs_are_not_reported_as_failures(conclusion):
    source = FakeSource(runs=[run(conclusion)], jobs=[job("skipped", steps=[{
        "name": "conditional step", "number": 1, "status": "completed", "conclusion": "skipped"
    }])])
    report = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), source)
    assert report.findings == ()
    assert source.calls == ["runs"]


def test_failure_like_run_with_no_failed_jobs_keeps_run_level_outcome():
    skipped_job = job("success", steps=[{"name": "conditional", "number": 1,
                                         "status": "completed", "conclusion": "skipped"}])
    report = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), FakeSource(
        runs=[run("cancelled")], jobs=[skipped_job]))
    assert len(report.findings) == 1
    finding = report.findings[0]
    assert finding.conclusion == "cancelled"
    assert finding.status == "completed"
    assert finding.job_id is None and finding.step_number is None
    assert finding.log_status == "not_requested"
    assert finding.possible_explanations == ()


def test_log_secrets_are_redacted_before_excerpts_and_diagnosis():
    raw = (
        'Error: Bearer secret-value-12345; JSON={"password": "two words", '
        '"api_key":"json-api-secret"}\n'
        "APP_API_KEY='environment value with spaces'\n"
        "GITHUB_TOKEN=ghp_" + "A" * 35 + "\n"
        "Bearer\x1b[31m ansi-secret-value-123\x1b[0m\n"
    )
    source = FakeSource(logs=CIFailureLogData(raw))
    report = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), source)
    serialized = repr(report.to_dict())
    for secret in ("secret-value-12345", "two words", "json-api-secret",
                   "environment value with spaces", "ghp_" + "A" * 35,
                   "ansi-secret-value-123"):
        assert secret not in serialized


def test_limits_are_propagated_and_reported():
    source = FakeSource(logs=CIFailureLogData("x" * 32, truncated=True))
    request = CIFailureRequest("acme", "repo", max_runs=1, max_jobs_per_run=1,
                               max_job_logs=1, max_log_bytes_per_job=32,
                               max_total_log_bytes=32, max_excerpt_chars=10)
    report = ci_failure_diagnoser(request, source)
    assert source.calls[-1] == ("log", 21, 32)
    assert report.logs_truncated
    assert any("byte limit" in item for item in report.limitations)


def test_provider_failure_at_jobs_preserves_earlier_findings_and_stops_requests():
    class RateSource(FakeSource):
        def get_jobs(self, owner, repository, run_id, *, limit, timeout_seconds):
            if len([x for x in self.calls if isinstance(x, tuple) and x[0] == "jobs"]):
                raise RepositoryDataError("rate_limited", retry_after_seconds=47)
            return super().get_jobs(owner, repository, run_id, limit=limit, timeout_seconds=timeout_seconds)
    source = RateSource(runs=[run(ident=11), run(ident=12)])
    report = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), source)
    assert len(report.findings) == 2
    assert report.findings[0].job_id == 21
    assert report.findings[1].job_id is None and report.findings[1].run_id == 12
    assert report.provider_error == "rate_limited" and report.retry_after_seconds == 47
    assert source.calls.count("runs") == 1
    assert not any(call[0] == "log" and call[1] == 12 for call in source.calls if isinstance(call, tuple))


def test_log_failure_is_partial_and_no_explanation_is_invented():
    source = FakeSource(logs=RepositoryDataError("permission_denied"))
    report = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), source)
    finding = report.findings[0]
    assert finding.log_status == "unavailable"
    assert finding.possible_explanations == ()
    assert report.provider_error == "permission_denied"


def test_empty_and_unavailable_logs_have_explicit_status_without_diagnosis():
    empty = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), FakeSource(logs=CIFailureLogData("")))
    assert empty.findings[0].log_status == "empty"
    assert empty.findings[0].possible_explanations == ()
    unavailable = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), FakeSource(
        logs=CIFailureLogData("", available=False, unavailable_reason="log_unavailable_or_expired")))
    assert unavailable.findings[0].log_status == "unavailable"
    assert unavailable.findings[0].possible_explanations == ()


def test_redacts_signed_url_values_and_private_key_blocks():
    private = "-----BEGIN RSA PRIVATE KEY-----\n" + "k" * 30 + "\n-----END RSA PRIVATE KEY-----"
    raw = f"Error: download https://example.test/file?X-Amz-Signature=signed-value&x=1 {private}"
    finding = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), FakeSource(logs=CIFailureLogData(raw))).findings[0]
    excerpt = " ".join(finding.excerpts)
    assert "signed-value" not in excerpt
    assert "k" * 30 not in excerpt


def test_multiple_failed_steps_share_one_bounded_job_log_request():
    steps = [
        {"name": "test one", "number": 2, "status": "completed", "conclusion": "failure"},
        {"name": "test two", "number": 3, "status": "completed", "conclusion": "timed_out"},
    ]
    source = FakeSource(jobs=[job(steps=steps)])
    report = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), source)
    assert len(report.findings) == 2
    assert [finding.step_number for finding in report.findings] == [2, 3]
    assert [call for call in source.calls if isinstance(call, tuple) and call[0] == "log"] == [("log", 21, 16_000)]


def test_aggregate_log_byte_limit_is_reported_and_stops_later_log_requests():
    jobs = [job(ident=21), job(ident=22)]
    source = FakeSource(jobs=jobs, logs=CIFailureLogData("123456"))
    request = CIFailureRequest("acme", "repo", max_jobs_per_run=2, max_job_logs=2,
                               max_log_bytes_per_job=6, max_total_log_bytes=6)
    report = ci_failure_diagnoser(request, source)
    log_calls = [call for call in source.calls if isinstance(call, tuple) and call[0] == "log"]
    assert log_calls == [("log", 21, 6)]
    assert report.requests_limited
    assert any("Aggregate job-log byte limit" in item for item in report.limitations)


def test_malformed_step_metadata_is_excluded_safely():
    source = FakeSource(jobs=[job(steps=[{"name": "bad", "number": "two", "status": "completed", "conclusion": "failure"}])])
    report = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), source)
    assert len(report.findings) == 1
    assert report.findings[0].job_id is None
    assert any("malformed job" in item for item in report.limitations)


@pytest.mark.parametrize("bad", [
    {"max_runs": 0}, {"max_runs": True}, {"max_job_logs": 21}, {"max_log_bytes_per_job": 64_001},
    {"max_total_log_bytes": 0}, {"max_excerpt_chars": 4_001},
])
def test_request_rejects_malformed_limits(bad):
    with pytest.raises(ValueError):
        CIFailureRequest("acme", "repo", **bad)


def test_malformed_provider_payloads_fail_safely():
    report = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), FakeSource(runs=["bad"]))
    assert report.findings == ()
    assert any("malformed workflow run" in item for item in report.limitations)


def test_unknown_log_lines_do_not_generate_diagnosis():
    report = ci_failure_diagnoser(CIFailureRequest("acme", "repo"), FakeSource(logs=CIFailureLogData("plain output")))
    assert report.findings[0].possible_explanations == ()
    assert report.findings[0].suggestions == ()
