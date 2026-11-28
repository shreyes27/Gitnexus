from __future__ import annotations

import pytest

import gitnexus.core.services.pr_review_analyzer as analyzer_module
from gitnexus.core.contracts.errors import PRReviewError, RepositoryDataError
from gitnexus.core.contracts.pr_review import (
    PRReviewFileData, PRReviewFilePage, PRReviewMetadata, PRReviewRequest,
)
from gitnexus.core.services.pr_review_analyzer import pr_review_analyzer

SHA = "a" * 40


def review_file(path, status, *, patch=None, **kwargs):
    return PRReviewFileData(path, status, patch=patch, patch_available=patch is not None, **kwargs)


class FakeSource:
    def __init__(self, *, files=None, metadata=None, file_error=None):
        self.files = files if files is not None else (
            review_file("src/app.py", "modified", additions=1, deletions=0, changes=1,
                             patch="@@ -1,0 +1 @@\n+value = eval(user_input)"),
            review_file("tests/test_app.py", "added", additions=1, deletions=0, changes=1,
                             patch="@@ -0,0 +1 @@\n+def test_app(): pass"),
        )
        self.metadata = metadata or PRReviewMetadata(
            "/repos/acme/repo/pulls/7", 7, "https://github.com/acme/repo/pull/7",
            "Review this", "open", False, False, SHA, "b" * 40,
            len(self.files), 1, 0,
        )
        self.file_error = file_error
        self.calls = []

    def get_pull_request(self, owner, repository, pull_number, *, timeout_seconds):
        self.calls.append(("metadata", owner, repository, pull_number, timeout_seconds))
        return self.metadata

    def list_pull_request_files(self, owner, repository, pull_number, *, max_files,
                                max_patch_chars_per_file, max_total_patch_chars, timeout_seconds):
        self.calls.append(("files", max_files, max_patch_chars_per_file, max_total_patch_chars))
        if self.file_error:
            raise self.file_error
        return PRReviewFilePage("/repos/acme/repo/pulls/7/files", tuple(self.files), 1, False, max_files)


def test_reports_heuristic_evidence_with_pr_and_line_references():
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7), FakeSource())
    finding = next(item for item in report.findings if item.finding_type == "dynamic_evaluation")
    assert (finding.pull_number, finding.pull_url, finding.path) == (7, "https://github.com/acme/repo/pull/7", "src/app.py")
    assert finding.line_number == 1 and finding.diff_reference == "new line 1"
    assert finding.evidence[0].excerpt == "value = eval(user_input)"
    assert finding.classification == "heuristic"
    assert "vulnerable" not in finding.explanation


def test_removed_error_path_uses_original_line_number_and_removed_diff_evidence():
    patch = "@@ -41,2 +41,2 @@\n-    raise ValueError('invalid input')\n+    return None"
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7),
                                FakeSource(files=[review_file("src/guard.py", "modified", patch=patch)]))
    finding = next(item for item in report.findings if item.finding_type == "error_handling_removed")
    assert finding.line_number == 41
    assert finding.diff_reference == "old line 41"
    assert finding.evidence[0].side == "old"
    assert finding.evidence[0].excerpt == "raise ValueError('invalid input')"
    assert finding.path == "src/guard.py" and finding.pull_number == 7


def test_secret_values_are_redacted_from_entire_report_before_return():
    secret = "multi word secret value"
    patch = "@@ -0,0 +1,4 @@\n+PASSWORD=\"multi word secret value\"\n+API_KEY='json-api-secret'\n+GITHUB_TOKEN=ghp_" + "A" * 35 + "\n+print('safe')"
    source = FakeSource(files=[review_file("src/app.py", "added", patch=patch)])
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7), source)
    serialized = repr(report.to_dict())
    for value in (secret, "json-api-secret", "ghp_" + "A" * 35):
        assert value not in serialized
    finding = next(item for item in report.findings if item.finding_type == "hardcoded_credential")
    assert "[REDACTED]" in finding.evidence[0].excerpt


def test_private_key_material_is_redacted_across_diff_lines():
    patch = "@@ -0,0 +1,3 @@\n+-----BEGIN PRIVATE KEY-----\n+" + "K" * 30 + "\n+-----END PRIVATE KEY-----"
    source = FakeSource(files=[review_file("src/key.py", "added", patch=patch)])
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7), source)
    assert "K" * 30 not in repr(report.to_dict())
    assert any(item.finding_type == "hardcoded_credential" for item in report.findings)


def test_json_unquoted_bearer_and_encoded_url_credentials_are_redacted_everywhere():
    secrets = ("json-password-value", "json-api-value", "unquoted-secret-value",
              "bearer-secret-value-1234", "encoded-query-secret", "AKIA1234567890123456",
              "ansitokenvalue12345678901234567890")
    patch = (
        '@@ -0,0 +1,7 @@\n'
        '+config = {"password": "json-password-value", "api_key": "json-api-value"}\n'
        '+APP_SECRET=unquoted-secret-value\n'
        '+Authorization: Bearer bearer-secret-value-1234\n'
        '+download("https://example.test/?access_token=encoded-query-secret%2Bpart")\n'
        '+AWS_ACCESS_KEY_ID=AKIA1234567890123456\n'
        '+GITHUB_TOKEN=ghp_\x1b[31m' + "ansitokenvalue12345678901234567890" + '\x1b[0m\n'
        '+print("review me")'
    )
    source = FakeSource(files=[review_file("src/config.py", "added", patch=patch)],
                        metadata=PRReviewMetadata("/repos/acme/repo/pulls/7", 7,
                            "https://github.com/acme/repo/pull/7",
                            '{"password":"title-password-secret"}', "open", False, False,
                            SHA, "b" * 40, 1))
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7), source)
    serialized = repr(report.to_dict())
    for secret in (*secrets, "title-password-secret"):
        assert secret not in serialized
    assert all(secret not in item.explanation for item in report.findings for secret in secrets)


def test_rename_deleted_and_missing_patch_data_are_explicit():
    files = [
        review_file("new/name.py", "renamed", previous_path="old/name.py", patch="@@ -1 +1 @@\n-old\n+new"),
        review_file("src/gone.py", "removed"),
    ]
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7), FakeSource(files=files))
    by_path = {item.path: item for item in report.files}
    assert by_path["new/name.py"].previous_path == "old/name.py"
    assert by_path["src/gone.py"].status == "removed"
    assert by_path["src/gone.py"].patch_status == "not_returned"
    assert any("cannot be distinguished" in item for item in report.limitations)


def test_truncation_and_missing_test_indicator_are_disclosed():
    files = [review_file("src/new.py", "added", patch="@@ -0,0 +1 @@\n+def risky(): return 1")]
    source = FakeSource(files=files)
    source.metadata = PRReviewMetadata(source.metadata.endpoint, 7, source.metadata.html_url,
        "title", "open", False, False, SHA, "b" * 40, 3)
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7), source)
    assert report.files_truncated is True
    assert any(item.finding_type == "possible_missing_test_changes" for item in report.findings)
    assert any("coverage is incomplete" in item for item in report.limitations)


def test_file_provider_error_preserves_metadata_without_diff_findings():
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7),
                                FakeSource(file_error=RepositoryDataError("rate_limited", retry_after_seconds=22)))
    assert report.pull_number == 7 and report.files == () and report.findings == ()
    assert report.provider_error == "rate_limited" and report.retry_after_seconds == 22
    assert report.files_truncated is True


def test_error_categories_and_retry_hints_cannot_expose_provider_text():
    report = pr_review_analyzer(
        PRReviewRequest("acme", "repo", 7),
        FakeSource(file_error=RepositoryDataError("password=error-secret", retry_after_seconds="token=retry-secret")),
    )
    assert report.provider_error == "provider_error"
    assert report.retry_after_seconds is None
    assert "error-secret" not in repr(report.to_dict())
    assert "retry-secret" not in repr(report.to_dict())

    class MetadataFailure(FakeSource):
        def get_pull_request(self, *args, **kwargs):
            raise RepositoryDataError("password=metadata-secret", retry_after_seconds="token=metadata-retry-secret")

    with pytest.raises(PRReviewError) as caught:
        pr_review_analyzer(PRReviewRequest("acme", "repo", 7), MetadataFailure())
    assert caught.value.category == "provider_error"
    assert caught.value.retry_after_seconds is None
    assert "metadata-secret" not in str(caught.value)
    assert "metadata-retry-secret" not in str(caught.value)


@pytest.mark.parametrize("bad", [
    PRReviewMetadata("x", 8, "https://github.com/acme/repo/pull/7", "t", "open", False, False, None, None, 0),
    PRReviewMetadata("x", 7, "javascript:alert(1)", "t", "open", False, False, None, None, 0),
    PRReviewMetadata("x", 7, "https://github.com/acme/repo/pull/7", "t", [], False, False, None, None, 0),
])
def test_malformed_metadata_fails_safely(bad):
    source = FakeSource(metadata=bad)
    with pytest.raises(PRReviewError) as caught:
        pr_review_analyzer(PRReviewRequest("acme", "repo", 7), source)
    assert caught.value.category == "invalid_response"


@pytest.mark.parametrize("kwargs", [
    {"pull_number": 0}, {"max_files": 101}, {"max_findings": 201},
    {"max_patch_chars_per_file": 10_001}, {"max_total_patch_chars": 100_001},
    {"processing_timeout_seconds": True},
])
def test_request_rejects_invalid_input(kwargs):
    values = {"owner": "acme", "repository": "repo", "pull_number": 7}
    values.update(kwargs)
    with pytest.raises(ValueError):
        PRReviewRequest(**values)


def test_malformed_file_entries_and_self_referential_paths_are_excluded():
    source = FakeSource(files=["oops", review_file("../secret.py", "modified", patch="x"),
                               review_file("src/ok.py", [], patch="x")])
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7), source)
    assert report.files == () and report.findings == ()
    assert any("malformed" in item for item in report.limitations)


def test_comment_text_does_not_trigger_code_pattern():
    source = FakeSource(files=[review_file("src/app.py", "modified",
        patch="@@ -0,0 +1 @@\n+# eval(user_input) is intentionally not executed")])
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7), source)
    assert not any(item.finding_type == "dynamic_evaluation" for item in report.findings)


def test_safe_shell_flag_parameterized_sql_and_safe_yaml_loader_are_not_flagged():
    patch = (
        "@@ -0,0 +1,3 @@\n"
        "+subprocess.run(args, shell=False)\n"
        "+cursor.execute(\"SELECT * FROM items WHERE id=%s\", (item_id,))\n"
        "+yaml.load(payload, Loader=SafeLoader)"
    )
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7),
                                FakeSource(files=[review_file("src/safe.py", "added", patch=patch)]))
    assert not {item.finding_type for item in report.findings} & {
        "shell_execution", "dynamic_sql_concatenation", "unsafe_deserialization"
    }


def test_exception_handling_comments_do_not_create_a_suppression_finding():
    patch = "@@ -0,0 +1,2 @@\n+# except Exception: pass is an example in documentation\n+# do not suppress errors"
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7),
                                FakeSource(files=[review_file("src/example.py", "modified", patch=patch)]))
    assert not any(item.finding_type == "broad_exception_suppressed" for item in report.findings)


@pytest.mark.parametrize(("path", "patch", "finding_type", "severity", "confidence"), [
    ("src/proc.py", "@@ -0,0 +1 @@\n+subprocess.run(args, shell=True)", "shell_execution", "high", "medium"),
    ("src/data.py", "@@ -0,0 +1 @@\n+payload = pickle.loads(raw)", "unsafe_deserialization", "high", "medium"),
    ("src/query.py", "@@ -0,0 +1 @@\n+cursor.execute(\"SELECT * FROM t \" + suffix)", "dynamic_sql_concatenation", "medium", "low"),
    ("src/auth.py", "@@ -0,0 +1 @@\n+check_authorization(user)", "sensitive_logic_changed", "low", "medium"),
    ("tests/test_auth.py", "@@ -0,0 +1 @@\n+@pytest.mark.skip(reason='temporary')", "test_disabled_or_skipped", "low", "high"),
    ("tests/test_auth.py", "@@ -0,0 +1 @@\n+# TODO: assert access denied", "unfinished_test_marker", "info", "high"),
    ("src/errors.py", "@@ -0,0 +1,2 @@\n+except Exception:\n+    pass", "broad_exception_suppressed", "medium", "medium"),
])
def test_deterministic_rules_have_expected_evidence_severity_and_confidence(
    path, patch, finding_type, severity, confidence
):
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7),
                                FakeSource(files=[review_file(path, "modified", patch=patch)]))
    finding = next(item for item in report.findings if item.finding_type == finding_type)
    assert finding.severity == severity and finding.confidence == confidence
    assert finding.evidence and finding.evidence[0].excerpt
    assert finding.path == path and finding.pull_number == 7
    assert finding.classification == "heuristic"


def test_finding_limit_is_enforced_and_reported():
    patch = "@@ -0,0 +1,2 @@\n+value = eval(source)\n+subprocess.run(command, shell=True)"
    source = FakeSource(files=[review_file("src/a.py", "added", patch=patch)])
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7, max_findings=1), source)
    assert len(report.findings) == 1
    assert report.findings_truncated


def test_core_enforces_aggregate_patch_limit_even_for_provider_neutral_source():
    files = [review_file("src/a.py", "added", patch="@@ -0,0 +1,2 @@\n+" + "a" * 20),
             review_file("src/b.py", "added", patch="@@ -0,0 +1,2 @@\n+" + "b" * 20)]
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7, max_total_patch_chars=10),
                                FakeSource(files=files))
    assert report.patch_chars_processed == 10
    assert sum(item.patch_chars_processed for item in report.files) == 10
    assert any(item.patch_status == "truncated" for item in report.files)


def test_processing_deadline_after_provider_return_is_disclosed(monkeypatch):
    ticks = iter((0.0, 0.3, 0.6, 0.9, 1.2, 1.5))
    monkeypatch.setattr(analyzer_module.time, "monotonic", lambda: next(ticks))
    source = FakeSource(files=[review_file("src/a.py", "added", patch="@@ -0,0 +1 @@\n+value = 1")])
    report = pr_review_analyzer(PRReviewRequest("acme", "repo", 7, processing_timeout_seconds=1), source)
    assert report.files == () and report.findings == ()
    assert report.files_truncated and report.findings_truncated
    assert any("after changed-file retrieval" in item for item in report.limitations)


def test_untrusted_source_endpoint_is_rejected_before_it_can_enter_report():
    source = FakeSource()
    source.metadata = PRReviewMetadata("https://attacker.test/?token=secret", 7,
        "https://github.com/acme/repo/pull/7", "title", "open", False, False,
        SHA, "b" * 40, len(source.files))
    with pytest.raises(PRReviewError) as caught:
        pr_review_analyzer(PRReviewRequest("acme", "repo", 7), source)
    assert caught.value.category == "invalid_response"
    assert "secret" not in str(caught.value)

