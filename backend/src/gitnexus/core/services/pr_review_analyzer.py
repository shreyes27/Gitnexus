"""Deterministic, bounded PR diff review with heuristic findings only."""

from __future__ import annotations

from dataclasses import dataclass
import re
import time
from typing import Any, Protocol
from urllib.parse import urlsplit

from gitnexus.core.contracts.errors import PRReviewError, RepositoryDataError
from gitnexus.core.contracts.pr_review import (
    PRReviewEvidence,
    PRReviewFileData,
    PRReviewFilePage,
    PRReviewFileSummary,
    PRReviewFinding,
    PRReviewMetadata,
    PRReviewReport,
    PRReviewRequest,
)


class PRReviewDataSource(Protocol):
    """Provider-neutral source for PR metadata and bounded changed files."""

    def get_pull_request(
        self, owner: str, repository: str, pull_number: int, *, timeout_seconds: float
    ) -> PRReviewMetadata: ...

    def list_pull_request_files(
        self,
        owner: str,
        repository: str,
        pull_number: int,
        *,
        max_files: int,
        max_patch_chars_per_file: int,
        max_total_patch_chars: int,
        timeout_seconds: float,
    ) -> PRReviewFilePage: ...


@dataclass(frozen=True)
class _DiffLine:
    patch_index: int
    side: str
    line_number: int | None
    text: str


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_SECRET_ASSIGNMENT = re.compile(
    r'''(?ix)(?P<prefix>["']?(?:\b(?:token|password|passwd|secret|api[_-]?key|access[_-]?key|client[_-]?secret|private[_-]?key|credential)\b|\b[A-Z0-9_]*(?:TOKEN|PASSWORD|SECRET|API_KEY|ACCESS_KEY|CLIENT_SECRET|PRIVATE_KEY|CREDENTIAL)[A-Z0-9_]*\b)["']?\s*[:=]\s*)(?P<value>"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;]+)'''
)
_GITHUB_TOKEN = re.compile(r"(?i)\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")
_AWS_ACCESS_KEY = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_PEM_BLOCK = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S | re.I)
_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----", re.I)
_PEM_END = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----", re.I)
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_MAX_PATH_CHARS = 1_024
_MAX_URL_CHARS = 2_048
_MAX_FINDING_EVIDENCE_CHARS = 400
_MAX_LINES_PER_FILE = 10_000
_MAX_FINDING_TEXT = 500
_MAX_STATS = 2**63 - 1
_FILE_STATUSES = {"added", "modified", "removed", "renamed", "copied", "changed"}
_SOURCE_EXTENSIONS = {
    ".c", ".cc", ".cpp", ".cs", ".go", ".h", ".hpp", ".java", ".js", ".jsx",
    ".kt", ".php", ".py", ".rb", ".rs", ".scala", ".sh", ".swift", ".ts", ".tsx",
}
_TEST_NAME = re.compile(r"(?i)(?:^|[/\\])(?:tests?|specs?)(?:[/\\._-]|$)|(?:^|[/\\])[^/\\]+(?:\.test|\.spec)\.[^.]+$|(?:^|[/\\])test_[^/\\]+\.py$|(?:^|[/\\])[^/\\]+_test\.go$")
_SENSITIVE_LOGIC = re.compile(r"(?i)(?<![a-z0-9])(?:authorize|authorization|authorise|authorisation|permission|access[_ -]?control|csrf|sanitize|escape|credential|authentication)(?![a-z0-9])")
_RULES: tuple[tuple[str, str, str, str, str], ...] = (
    ("dynamic_evaluation", r"\b(?:eval|exec)\s*\(", "medium", "medium", "Dynamic evaluation was added. Depending on the value source, this pattern can execute data as code."),
    ("shell_execution", r"(?:\bshell\s*=\s*True\b|\bshell\s*:\s*true\b)", "high", "medium", "A shell-enabled process invocation was added; interpolated or untrusted arguments may need extra validation."),
    ("unsafe_deserialization", r"\b(?:pickle\.loads?|yaml\.load)\s*\(", "high", "medium", "A deserialization call with format-dependent safety behavior was added; verify the input trust boundary and safe loader options."),
    ("dynamic_sql_concatenation", r"(?i)\b(?:execute|executemany|query|raw)\s*\([^\n]*(?:\+|\.format\s*\(|f[\"'])", "medium", "low", "A database call appears to combine a query with dynamically formatted text; verify parameter binding rather than string construction."),
)


def pr_review_analyzer(request: PRReviewRequest, source: PRReviewDataSource) -> PRReviewReport:
    """Return bounded review signals with redacted evidence and explicit limitations."""
    if not isinstance(request, PRReviewRequest):
        raise PRReviewError("invalid_input", "A valid pull request review request is required.")
    deadline = time.monotonic() + request.processing_timeout_seconds
    try:
        metadata = source.get_pull_request(
            request.owner, request.repository, request.pull_number,
            timeout_seconds=_remaining(deadline),
        )
    except RepositoryDataError as error:
        raise PRReviewError(_provider_category(error.category), "Pull request metadata could not be retrieved.", retry_after_seconds=_safe_retry_after(error.retry_after_seconds)) from None
    if not _valid_metadata(metadata, request):
        raise PRReviewError("invalid_response", "Pull request provider returned invalid metadata.")

    limitations = [
        "Review findings are deterministic heuristics for human review; they do not establish that code is vulnerable, broken, or incorrect.",
        "This report is not a complete security audit and does not parse or execute the changed code.",
    ]
    page: PRReviewFilePage | None = None
    file_error: str | None = None
    retry_after: int | None = None
    findings_truncated = False
    if time.monotonic() >= deadline:
        file_error = "timeout"
        limitations.append("Processing time limit expired before changed-file retrieval; only PR metadata is available.")
    else:
        try:
            page = source.list_pull_request_files(
                request.owner, request.repository, request.pull_number,
                max_files=request.max_files,
                max_patch_chars_per_file=request.max_patch_chars_per_file,
                max_total_patch_chars=request.max_total_patch_chars,
                timeout_seconds=_remaining(deadline),
            )
        except RepositoryDataError as error:
            file_error = _provider_category(error.category)
            retry_after = _safe_retry_after(error.retry_after_seconds)
            limitations.append(f"Changed-file data could not be retrieved ({file_error}); no diff-based findings were generated.")

    if page is not None and not _valid_page(page, request):
        page = None
        file_error = "invalid_response"
        limitations.append("Changed-file provider returned invalid or unbounded data; no diff-based findings were generated.")

    processing_deadline_exhausted = page is not None and time.monotonic() >= deadline
    if processing_deadline_exhausted:
        findings_truncated = True
        limitations.append("Processing time limit expired after changed-file retrieval; diff analysis was not completed.")

    if page is not None and page.truncated:
        limitations.append(f"Changed-file results are partial at the configured {request.max_files}-file cap or provider pagination boundary.")
    if page is not None and not page.files_available:
        limitations.append("The provider did not return a changed-file list; no diff-based findings were generated.")
    if metadata.changed_files is not None and page is not None and metadata.changed_files > len(page.files):
        limitations.append(f"The PR metadata reports {metadata.changed_files} changed files, but only {len(page.files)} were available within this request; review coverage is incomplete.")
    if metadata.changed_files is not None and metadata.changed_files > 3_000:
        limitations.append("GitHub's pull-request files endpoint has a documented 3,000-file response boundary; files beyond that boundary are not available from this endpoint.")

    files: list[PRReviewFileSummary] = []
    findings: list[PRReviewFinding] = []
    malformed_files = 0
    missing_patches = 0
    patch_chars_processed = 0
    test_paths = tuple(
        item.path for item in page.files
        if isinstance(item, PRReviewFileData) and _valid_path(item.path) and _is_test_path(item.path)
    ) if page is not None else ()
    usable = []

    if page is not None and page.files_available and not processing_deadline_exhausted:
        for raw in page.files:
            if time.monotonic() >= deadline:
                limitations.append("Processing time limit reached while reviewing diffs; remaining files were not analyzed.")
                findings_truncated = True
                break
            remaining_patch_chars = max(0, request.max_total_patch_chars - patch_chars_processed)
            parsed = _parse_file(raw, request, remaining_patch_chars)
            if parsed is None:
                malformed_files += 1
                continue
            file_summary, bounded_patch = parsed
            files.append(file_summary)
            if file_summary.patch_status == "not_returned":
                missing_patches += 1
                continue
            patch_chars_processed += len(bounded_patch)
            usable.append((file_summary, bounded_patch))
        if malformed_files:
            limitations.append(f"{malformed_files} malformed changed-file entries were excluded.")
        if missing_patches:
            limitations.append(f"{missing_patches} changed files had no patch text; binary content and omitted diff data cannot be distinguished.")
        if any(item.patch_status == "truncated" for item in files):
            limitations.append("One or more per-file patches were clipped at the configured character limit.")
        if patch_chars_processed >= request.max_total_patch_chars:
            limitations.append(f"Aggregate diff processing reached the configured {request.max_total_patch_chars}-character cap.")

    source_files = [(item, patch_text) for item, patch_text in usable if _is_source_path(item.path) and item.status != "removed" and _has_added_code(patch_text)]
    tests_changed = bool(test_paths)
    for summary, patch_text in usable:
        if len(findings) >= request.max_findings:
            findings_truncated = True
            break
        generated, file_limit_reached = _review_file(
            request, metadata, summary, patch_text,
            max_new_findings=request.max_findings - len(findings),
            deadline=deadline,
        )
        findings.extend(generated)
        if file_limit_reached:
            findings_truncated = True
            break
    if source_files and not tests_changed:
        for summary, patch_text in source_files:
            if time.monotonic() >= deadline:
                findings_truncated = True
                limitations.append("Processing time limit reached while generating test-coverage indicators.")
                break
            if len(findings) >= request.max_findings:
                findings_truncated = True
                break
            first_added = next((line for line in _parse_patch(patch_text) if line.side == "new" and line.text.strip()), None)
            if first_added is None:
                continue
            findings.append(_finding(
                request, metadata, summary,
                "possible_missing_test_changes", "low", "low",
                "Changed source code has no corresponding test-file path in the returned PR file sample. This is only a coverage indicator; tests may exist elsewhere or be unnecessary for this change.",
                "Check whether an existing test covers this behavior or whether a focused test should be added.",
                (_evidence(patch_text, first_added),), first_added,
            ))
        if not tests_changed:
            limitations.append("No test-file path appeared in the returned PR file sample; possible missing-coverage findings are heuristic and may be incomplete when file results are truncated.")

    if page is not None and time.monotonic() >= deadline and not processing_deadline_exhausted:
        findings_truncated = True
        limitations.append("Processing time limit was reached before all review analysis completed.")

    return PRReviewReport(
        tool="pr_review_analyzer",
        repository=f"{request.owner}/{request.repository}",
        pull_number=metadata.number,
        pull_url=metadata.html_url,
        title=_redact(metadata.title),
        state=metadata.state,
        draft=metadata.draft,
        merged=metadata.merged,
        base_sha=metadata.base_sha if _valid_sha(metadata.base_sha) else None,
        head_sha=metadata.head_sha if _valid_sha(metadata.head_sha) else None,
        changed_files_reported=metadata.changed_files,
        additions_reported=_stat(metadata.additions),
        deletions_reported=_stat(metadata.deletions),
        files=tuple(files),
        findings=tuple(findings),
        metadata_endpoint=metadata.endpoint,
        files_endpoint=page.endpoint if page is not None else _files_endpoint(request),
        pages_fetched=page.pages_fetched if page is not None else 0,
        file_limit=request.max_files,
        findings_limit=request.max_findings,
        patch_chars_processed=patch_chars_processed,
        files_truncated=(page.truncated if page is not None else False) or (page is not None and not page.files_available) or processing_deadline_exhausted or file_error is not None or bool(malformed_files) or bool(metadata.changed_files is not None and metadata.changed_files > len(files)),
        findings_truncated=findings_truncated,
        provider_error=file_error,
        retry_after_seconds=retry_after,
        limitations=tuple(dict.fromkeys(limitations)),
    )


def _review_file(request, metadata, summary, patch_text, *, max_new_findings, deadline):
    lines = _parse_patch(patch_text)
    findings: list[PRReviewFinding] = []
    for index, line in enumerate(lines):
        if index % 128 == 0 and time.monotonic() >= deadline:
            return findings, True
        if line.side != "new":
            continue
        raw = line.text
        code = _code_text(raw)
        comment_test_marker = _is_test_path(summary.path) and not code.strip() and re.search(r"(?i)\b(?:TODO|FIXME)\b", raw)
        if not code.strip() and not comment_test_marker:
            continue
        rules: list[tuple[str, str, str, str, str]] = []
        if _contains_secret(raw):
            rules.append(("hardcoded_credential", "high", "medium", "A changed line contains a credential-like literal. The value is redacted; verify that it is a placeholder and rotate it if it was real.", "Remove the literal, use the approved secret store, and rotate any real credential."))
        for kind, pattern, severity, confidence, explanation in _RULES:
            if kind == "unsafe_deserialization" and re.search(
                r"(?i)\b(?:yaml\.safe_load|Loader\s*=\s*(?:SafeLoader|CSafeLoader))\b", code
            ):
                continue
            if re.search(pattern, code):
                rules.append((kind, severity, confidence, explanation, _suggestion(kind)))
        if _SENSITIVE_LOGIC.search(code):
            rules.append(("sensitive_logic_changed", "low", "medium", "Changed lines mention authentication, authorization, permissions, or input-safety logic; this is a review prompt, not evidence of a defect.", "Review the changed control path, its callers, and relevant boundary tests."))
        if _is_test_path(summary.path) and _looks_like_test_skip(code):
            rules.append(("test_disabled_or_skipped", "low", "high", "A changed test file adds a skip/disable marker that may reduce executed test coverage.", "Confirm the skip is temporary or justified and ensure the behavior remains covered."))
        if _is_test_path(summary.path) and (comment_test_marker or re.search(r"(?i)\b(?:TODO|FIXME)\b", code)):
            rules.append(("unfinished_test_marker", "info", "high", "A changed test line contains an explicit TODO/FIXME marker.", "Check whether the deferred assertion is tracked and whether the current test still verifies the intended behavior."))
        if not rules:
            continue
        evidence = _evidence(patch_text, line)
        for kind, severity, confidence, explanation, action in rules:
            if len(findings) >= max_new_findings:
                return findings, True
            findings.append(_finding(request, metadata, summary, kind, severity, confidence, explanation, action, (evidence,), line))

    # Detect a swallowed broad exception only when the diff shows the handler
    # and an adjacent added no-op/empty return, not from a keyword alone.
    new_lines = [line for line in lines if line.side == "new"]
    for index, line in enumerate(new_lines):
        code_line = _code_text(line.text)
        if not code_line or not re.search(r"(?i)\bexcept\s+(?:Exception|BaseException)\b|\bcatch\s*\([^)]*(?:Exception|Throwable)[^)]*\)", code_line):
            continue
        nearby = next((candidate for candidate in new_lines[index + 1:index + 4]
                       if _code_text(candidate.text) and re.search(r"(?i)^\s*(?:pass\b|return\s+(?:None|null)?\s*;?\s*\}?|}\s*;?\s*$)", candidate.text)), None)
        if nearby is None:
            continue
        if len(findings) >= max_new_findings:
            return findings, True
        findings.append(_finding(
            request, metadata, summary, "broad_exception_suppressed", "medium", "medium",
            "The diff shows a broad exception handler followed by an empty/no-op response. The surrounding control flow may still handle the error elsewhere.",
            "Review whether the exception should be propagated, logged safely, or converted to an explicit result.",
            (_evidence(patch_text, line), _evidence(patch_text, nearby)), line,
        ))

    # Removing explicit error paths can be intentional; keep the signal low and
    # point to the deleted line rather than describing it as a defect.
    for line in lines:
        if line.side != "old" or not _code_text(line.text) or not re.search(r"(?i)\b(?:raise|throw|except|catch|return\s+Err)\b", line.text):
            continue
        if len(findings) >= max_new_findings:
            return findings, True
        findings.append(_finding(
            request, metadata, summary, "error_handling_removed", "low", "low",
            "A line containing an explicit error-handling construct was removed. The change may be valid, but the affected failure path deserves review.",
            "Check how this operation now reports or propagates failures and add/adjust a regression test if needed.",
            (_evidence(patch_text, line),), line,
        ))
        break
    return findings, False


def _finding(request, metadata, summary, kind, severity, confidence, explanation, action, evidence, line) -> PRReviewFinding:
    side = "new" if line.side == "new" else "old"
    ref = f"{side} line {line.line_number}" if line.line_number is not None else f"diff line {line.patch_index + 1}"
    return PRReviewFinding(
        pull_number=metadata.number,
        pull_url=metadata.html_url,
        finding_type=kind,
        path=summary.path,
        previous_path=summary.previous_path,
        file_status=summary.status,
        line_number=line.line_number,
        diff_reference=ref,
        severity=severity,
        confidence=confidence,
        classification="heuristic",
        evidence=tuple(evidence),
        explanation=explanation[:_MAX_FINDING_TEXT],
        suggested_action=action[:_MAX_FINDING_TEXT],
    )


def _evidence(patch_text: str, line: _DiffLine) -> PRReviewEvidence:
    safe_lines = _safe_patch_lines(patch_text)
    text = safe_lines[line.patch_index] if line.patch_index < len(safe_lines) else "[REDACTED]"
    if text and text[0] in "+- " and not text.startswith(("+++", "---")):
        text = text[1:]
    text = text.strip()[:_MAX_FINDING_EVIDENCE_CHARS]
    return PRReviewEvidence(line.side, line.line_number, text)


def _parse_patch(patch_text: str) -> list[_DiffLine]:
    result: list[_DiffLine] = []
    old_line: int | None = None
    new_line: int | None = None
    for patch_index, raw in enumerate(patch_text.splitlines()[:_MAX_LINES_PER_FILE]):
        if raw.startswith(("+++", "---")):
            continue
        hunk = _HUNK.match(raw)
        if hunk:
            old_match = re.match(r"^@@ -(\d+)", raw)
            old_line = int(old_match.group(1)) if old_match else None
            new_line = int(hunk.group(1))
            continue
        if old_line is None or new_line is None or not raw:
            continue
        if raw.startswith("+"):
            result.append(_DiffLine(patch_index, "new", new_line, raw[1:]))
            new_line += 1
        elif raw.startswith("-"):
            result.append(_DiffLine(patch_index, "old", old_line, raw[1:]))
            old_line += 1
        elif raw.startswith(" "):
            old_line += 1
            new_line += 1
    return result


def _safe_patch_lines(patch_text: str) -> list[str]:
    lines = patch_text.splitlines()
    safe: list[str] = []
    private_key_active = False
    for raw in lines:
        prefix = raw[:1] if raw.startswith(("+", "-", " ")) else ""
        content = raw[1:] if prefix else raw
        if private_key_active:
            safe.append(prefix + "[REDACTED PRIVATE KEY MATERIAL]")
            if _PEM_END.search(content):
                private_key_active = False
            continue
        if _PEM_BEGIN.search(content):
            safe.append(prefix + "[REDACTED PRIVATE KEY MATERIAL]")
            if not _PEM_END.search(content):
                private_key_active = True
            continue
        safe.append(prefix + _redact(content))
    return safe


def _redact(value: str) -> str:
    value = _ANSI.sub("", value)
    value = _PEM_BLOCK.sub("[REDACTED PRIVATE KEY MATERIAL]", value)
    value = _GITHUB_TOKEN.sub("[REDACTED TOKEN]", value)
    value = _AWS_ACCESS_KEY.sub("[REDACTED KEY]", value)
    value = _BEARER.sub("Bearer [REDACTED]", value)
    value = _SECRET_ASSIGNMENT.sub(_replace_secret_assignment, value)
    value = re.sub(r"(?i)(https?://[^:/\s@]+:)[^@\s/]+@", r"\1[REDACTED]@", value)
    value = re.sub(r"(?i)([?&](?:token|access_token|signature|sig|x-amz-credential|x-amz-signature|x-goog-signature)=)[^&#\s]+", r"\1[REDACTED]", value)
    return value


def _replace_secret_assignment(match: re.Match[str]) -> str:
    raw_value = match.group("value")
    value = raw_value.strip("\"'")
    if _is_placeholder(value):
        return match.group(0)
    return match.group("prefix") + "[REDACTED]"


def _contains_secret(line: str) -> bool:
    if _GITHUB_TOKEN.search(line) or _AWS_ACCESS_KEY.search(line) or _BEARER.search(line) or _PEM_BEGIN.search(line):
        return True
    match = _SECRET_ASSIGNMENT.search(line)
    if match:
        value = match.group("value").strip("\"'")
        return not _is_placeholder(value)
    return False


def _is_placeholder(value: str) -> bool:
    normalized = value.strip().strip("\"'").casefold()
    return not normalized or normalized in {"example", "placeholder", "changeme", "change-me", "your-token", "your_api_key", "<redacted>", "***"} or normalized.startswith(("${{ secrets.", "${", "process.env.", "os.getenv(", "env[") )


def _code_text(line: str) -> str:
    stripped = line.lstrip()
    if stripped.startswith(("#", "//", "/*", "*", "-- ")):
        return ""
    return line


def _suggestion(kind: str) -> str:
    return {
        "dynamic_evaluation": "Trace the value source and prefer a parser or explicit dispatch over evaluating arbitrary text.",
        "shell_execution": "Check whether arguments can contain untrusted text and whether shell invocation can be avoided or safely parameterized.",
        "unsafe_deserialization": "Verify the expected input format and choose a safe loader or constrained data format where appropriate.",
        "dynamic_sql_concatenation": "Use the database driver's parameterized query interface and test values containing SQL metacharacters.",
    }.get(kind, "Review the changed behavior against its intended call paths and focused tests.")


def _looks_like_test_skip(line: str) -> bool:
    return bool(re.search(r"(?i)(?:pytest\.mark\.skip|\b(?:it|test|describe|context)\.skip\s*\(|\bx(?:it|test|describe)\s*\(|\bskip\s*=\s*True)", line))


def _has_added_code(patch_text: str) -> bool:
    return any(line.side == "new" and line.text.strip() for line in _parse_patch(patch_text))


def _is_test_path(path: str) -> bool:
    return bool(_TEST_NAME.search(path))


def _is_source_path(path: str) -> bool:
    return "." + path.rsplit(".", 1)[-1].casefold() in _SOURCE_EXTENSIONS if "." in path.rsplit("/", 1)[-1] else False


def _valid_metadata(metadata: object, request: PRReviewRequest) -> bool:
    expected_endpoint = f"/repos/{request.owner}/{request.repository}/pulls/{request.pull_number}"
    expected_url_path = f"/{request.owner}/{request.repository}/pull/{request.pull_number}"
    return (
        isinstance(metadata, PRReviewMetadata)
        and metadata.endpoint == expected_endpoint
        and isinstance(metadata.number, int) and not isinstance(metadata.number, bool) and metadata.number == request.pull_number
        and isinstance(metadata.html_url, str) and _safe_url(metadata.html_url)
        and urlsplit(metadata.html_url).hostname == "github.com"
        and urlsplit(metadata.html_url).path.casefold() == expected_url_path.casefold()
        and isinstance(metadata.title, str) and _safe_text(metadata.title, 2_000)
        and isinstance(metadata.state, str) and metadata.state in {"open", "closed"}
        and isinstance(metadata.draft, bool) and isinstance(metadata.merged, bool)
        and (metadata.base_sha is None or _valid_sha(metadata.base_sha))
        and (metadata.head_sha is None or _valid_sha(metadata.head_sha))
        and (metadata.changed_files is None or _stat(metadata.changed_files) is not None)
        and (metadata.additions is None or _stat(metadata.additions) is not None)
        and (metadata.deletions is None or _stat(metadata.deletions) is not None)
    )


def _valid_page(page: PRReviewFilePage, request: PRReviewRequest) -> bool:
    expected_endpoint = _files_endpoint(request)
    return (
        isinstance(page, PRReviewFilePage)
        and page.endpoint == expected_endpoint
        and isinstance(page.files, tuple) and len(page.files) <= request.max_files
        and isinstance(page.pages_fetched, int) and not isinstance(page.pages_fetched, bool)
        and page.pages_fetched == (1 if page.files_available else 0)
        and isinstance(page.truncated, bool)
        and isinstance(page.file_limit, int) and not isinstance(page.file_limit, bool) and page.file_limit == request.max_files
        and isinstance(page.files_available, bool)
        and (page.files_available or not page.files)
    )


def _parse_file(raw: Any, request: PRReviewRequest, remaining_total_chars: int) -> tuple[PRReviewFileSummary, str] | None:
    if not isinstance(raw, PRReviewFileData) or not _valid_path(raw.path) or not isinstance(raw.status, str) or raw.status not in _FILE_STATUSES:
        return None
    if raw.previous_path is not None and not _valid_path(raw.previous_path):
        return None
    stats = (_stat(raw.additions), _stat(raw.deletions), _stat(raw.changes))
    if any(original is not None and parsed is None for original, parsed in zip((raw.additions, raw.deletions, raw.changes), stats, strict=True)):
        return None
    if not isinstance(raw.patch_available, bool) or not isinstance(raw.patch_truncated, bool):
        return None
    safe_path = _redact(raw.path)
    safe_previous_path = _redact(raw.previous_path) if raw.previous_path else None
    if not raw.patch_available:
        if raw.patch is not None or raw.patch_truncated:
            return None
        summary = PRReviewFileSummary(safe_path, safe_previous_path, raw.status, *stats, "not_returned", 0)
        return summary, ""
    if not isinstance(raw.patch, str) or isinstance(raw.patch_chars, bool) or not isinstance(raw.patch_chars, int) or raw.patch_chars < 0:
        return None
    if len(raw.patch) > request.max_patch_chars_per_file or raw.patch_chars > request.max_patch_chars_per_file:
        return None
    bounded_patch = raw.patch[:remaining_total_chars]
    was_clipped = len(bounded_patch) < len(raw.patch)
    summary = PRReviewFileSummary(
        safe_path, safe_previous_path, raw.status, *stats,
        "truncated" if raw.patch_truncated or was_clipped else "available", len(bounded_patch),
    )
    return summary, bounded_patch


def _valid_path(value: object) -> bool:
    return (
        isinstance(value, str) and 1 <= len(value) <= _MAX_PATH_CHARS
        and not value.startswith("/") and "\\" not in value
        and all(part not in {"", ".", ".."} for part in value.split("/"))
        and not any(ord(char) < 32 or ord(char) == 127 for char in value)
    )


def _safe_text(value: object, maximum: int) -> bool:
    return isinstance(value, str) and len(value) <= maximum and not any(ord(char) < 32 or ord(char) == 127 for char in value)


def _safe_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return len(value) <= _MAX_URL_CHARS and parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment and not any(ord(char) < 32 or ord(char) == 127 for char in value)
    except ValueError:
        return False


def _valid_sha(value: object) -> bool:
    return isinstance(value, str) and 7 <= len(value) <= 64 and all(char in "0123456789abcdefABCDEF" for char in value)


def _stat(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= _MAX_STATS else None


def _provider_category(category: str) -> str:
    allowed = {"rate_limited", "permission_denied", "authentication_required", "not_found", "timeout", "transport_error", "provider_error", "invalid_response", "pagination_error"}
    return category if isinstance(category, str) and category in allowed else "provider_error"


def _safe_retry_after(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 86_400:
        return value
    return None


def _files_endpoint(request: PRReviewRequest) -> str:
    return f"/repos/{request.owner}/{request.repository}/pulls/{request.pull_number}/files"


def _remaining(deadline: float) -> float:
    return max(0.001, min(120.0, deadline - time.monotonic()))
