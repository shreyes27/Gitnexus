"""Bounded deterministic CI diagnosis; observed facts and hypotheses stay distinct."""
from __future__ import annotations

import re
import time
from typing import Protocol, Any
from urllib.parse import urlsplit

from gitnexus.core.contracts.ci_failure import CIFailureData, CIFailureFinding, CIFailureLogData, CIFailureReport, CIFailureRequest
from gitnexus.core.contracts.errors import CIFailureError, RepositoryDataError


class CIFailureDataSource(Protocol):
    def list_runs(self, owner: str, repository: str, *, limit: int, timeout_seconds: float) -> CIFailureData: ...
    def get_jobs(self, owner: str, repository: str, run_id: int, *, limit: int, timeout_seconds: float) -> tuple[tuple[Any, ...], bool]: ...
    def get_job_log(self, owner: str, repository: str, job_id: int, *, max_bytes: int, timeout_seconds: float) -> CIFailureLogData: ...


_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r'''(?i)("?(?:token|password|passwd|secret|api[_-]?key|access[_-]?key|client[_-]?secret|private[_-]?key|authorization|credential|connection[_-]?string|database[_-]?url|dsn)"?\s*[:=]\s*)("[^"\r\n]*"|'[^'\r\n]*'|[^\s]+)'''),
    re.compile(r'''(?i)(\b[A-Z0-9_]*(?:TOKEN|PASSWORD|PASSWD|SECRET|API_KEY|ACCESS_KEY|CLIENT_SECRET|PRIVATE_KEY|CREDENTIAL)[A-Z0-9_]*\s*=\s*)("[^"\r\n]*"|'[^'\r\n]*'|[^\s]+)'''),
    re.compile(r"(?i)(https?://[^:/\s@]+:)[^@\s/]+@"),
    re.compile(r"(?i)([?&](?:token|access_token|signature|sig|x-amz-credential|x-amz-signature|x-goog-signature|se|sp|sv)=)[^&#\s]+"),
)
_PEM = re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----", re.S)
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ERROR = re.compile(r"(?i)(\b(error|fatal|exception|traceback|assertionerror|failed|failure)\b|ModuleNotFoundError|No module named|Cannot find module)")
_EXIT = re.compile(r"(?i)(?:exit(?:ed)?\s+with\s+(?:code|status)\s*|exit code\s*)(-?\d+)")
_COMMAND = re.compile(r"(?i)^\s*(?:\$\s+|Run\s+)(.{1,500})$")
_MAX_RAW_LINE = 8_192
_MAX_FINDINGS = 250
_FAILURES = {"failure", "failed", "cancelled", "timed_out", "action_required", "startup_failure"}


def ci_failure_diagnoser(request: CIFailureRequest, source: CIFailureDataSource) -> CIFailureReport:
    deadline = time.monotonic() + request.processing_timeout_seconds
    try:
        data = source.list_runs(request.owner, request.repository, limit=request.max_runs, timeout_seconds=_remaining(deadline))
    except RepositoryDataError as error:
        raise CIFailureError(error.category, "Workflow runs could not be retrieved.", retry_after_seconds=error.retry_after_seconds) from None
    if not _valid_data(data, request):
        raise CIFailureError("invalid_response", "Workflow provider returned an invalid bounded response.")

    findings: list[CIFailureFinding] = []
    limitations: list[str] = []
    if data.runs_truncated:
        limitations.append(f"Workflow run results were truncated at the configured {request.max_runs}-run limit or provider pagination cap.")
    jobs_truncated = logs_truncated = requests_limited = False
    provider_error = None
    retry_after = None
    total_log_bytes = 0
    logged_jobs = 0
    log_cache: dict[int, CIFailureLogData | RepositoryDataError] = {}
    for run in data.runs:
        if time.monotonic() >= deadline:
            requests_limited = True
            limitations.append("Processing time limit reached; remaining provider requests were not made.")
            break
        if len(findings) >= _MAX_FINDINGS:
            requests_limited = True
            limitations.append(f"Finding output was capped at {_MAX_FINDINGS} entries; remaining runs were not requested.")
            break
        if not isinstance(run, dict) or not _valid_run(run):
            limitations.append("A malformed workflow run entry was excluded.")
            continue
        conclusion = run["conclusion"]
        if conclusion not in _FAILURES:
            continue
        rid = run["id"]
        run_finding_count = len(findings)
        try:
            jobs, was_truncated = source.get_jobs(request.owner, request.repository, rid, limit=request.max_jobs_per_run, timeout_seconds=_remaining(deadline))
            if not isinstance(jobs, tuple) or len(jobs) > request.max_jobs_per_run or not isinstance(was_truncated, bool):
                raise RepositoryDataError("invalid_response")
            jobs_truncated |= was_truncated
            if was_truncated:
                limitations.append(f"Jobs for workflow run {rid} were truncated at the configured limit.")
        except RepositoryDataError as error:
            provider_error, retry_after = _provider_failure(error)
            limitations.append(f"Jobs for workflow run {rid} were unavailable ({provider_error}); later provider requests were stopped.")
            findings.append(_run_level_finding(request, run, "Job details could not be retrieved; the workflow-level outcome is observed, but job-level causes are unavailable."))
            break
        for job in jobs:
            if time.monotonic() >= deadline or len(findings) >= _MAX_FINDINGS:
                requests_limited = True
                break
            if not isinstance(job, dict) or not _valid_job(job):
                limitations.append(f"A malformed job in workflow run {rid} was excluded.")
                continue
            jc = job["conclusion"] or job["status"]
            if job.get("steps_truncated"):
                limitations.append(f"Step metadata for job {job['id']} was limited to the first 1,000 steps.")
            if jc not in _FAILURES:
                continue
            steps = job["steps"]
            relevant = [step for step in steps if isinstance(step, dict) and step.get("conclusion") in _FAILURES]
            if not relevant:
                relevant = [None]
            for step in relevant:
                if len(findings) >= _MAX_FINDINGS:
                    requests_limited = True
                    break
                facts = [f"Workflow run status: {run['status']}; conclusion: {conclusion}.", f"Job conclusion/status: {jc}."]
                if step:
                    facts.append(f"Step conclusion: {step['conclusion']}.")
                log_status = "not_requested"
                excerpts: tuple[str, ...] = ()
                explanations: tuple[str, ...] = ()
                suggestions: tuple[str, ...] = ()
                if job["id"] not in log_cache and logged_jobs < request.max_job_logs and total_log_bytes < request.max_total_log_bytes and _remaining(deadline) > 0:
                    room = min(request.max_log_bytes_per_job, request.max_total_log_bytes - total_log_bytes)
                    logged_jobs += 1
                    try:
                        log = source.get_job_log(request.owner, request.repository, job["id"], max_bytes=room, timeout_seconds=_remaining(deadline))
                        if not _valid_log(log, room):
                            raise RepositoryDataError("invalid_response")
                        log_cache[job["id"]] = log
                        total_log_bytes += len(log.text.encode("utf-8", errors="replace")) if log.available else 0
                        text = _redact(log.text) if log.available else ""
                        if log.truncated:
                            logs_truncated = True
                            limitations.append(f"Log data for job {job['id']} was truncated at the byte limit.")
                        if log.available and text.strip():
                            log_status = "available"
                            selected = _extract_lines(text, request.max_excerpt_chars)
                            excerpts = tuple(selected)
                            explanations, suggestions = _diagnose("\n".join(selected))
                            if any(_ERROR.search(line) for line in selected):
                                facts.append("Bounded log excerpt contains error-like text; this is observed text, not a confirmed cause.")
                            exit_codes = sorted(set(_EXIT.findall("\n".join(selected))))
                            if exit_codes:
                                facts.append("Observed process exit code(s): " + ", ".join(exit_codes) + ".")
                            commands = [match.group(1)[:300] for line in selected if (match := _COMMAND.match(line))]
                            if commands:
                                facts.append("Observed command line(s): " + " | ".join(commands)[:600])
                        elif log.available:
                            log_status = "empty"
                        else:
                            log_status = "unavailable"
                            limitations.append(f"Logs for job {job['id']} were unavailable ({log.unavailable_reason or 'provider did not provide them'}).")
                    except RepositoryDataError as error:
                        log_cache[job["id"]] = error
                        provider_error, retry_after = _provider_failure(error)
                        log_status = "unavailable"
                        limitations.append(f"Logs for job {job['id']} were unavailable ({provider_error}); later provider requests were stopped.")
                        # Keep the current finding, then terminate further source calls.
                        facts.append("Log retrieval failed; no cause was inferred from unavailable log data.")
                elif job["id"] in log_cache:
                    cached_log = log_cache[job["id"]]
                    if isinstance(cached_log, RepositoryDataError):
                        log_status = "unavailable"
                    elif not cached_log.available:
                        log_status = "unavailable"
                    elif not cached_log.text.strip():
                        log_status = "empty"
                    else:
                        log_status = "available"
                        selected = _extract_lines(_redact(cached_log.text), request.max_excerpt_chars)
                        excerpts = tuple(selected)
                        explanations, suggestions = _diagnose("\n".join(selected))
                if job["id"] not in log_cache and logged_jobs >= request.max_job_logs:
                    requests_limited = True
                if job["id"] not in log_cache and total_log_bytes >= request.max_total_log_bytes:
                    requests_limited = True
                    limitations.append(f"Aggregate job-log byte limit reached at {request.max_total_log_bytes} bytes; later logs were not requested.")
                if job["id"] not in log_cache and time.monotonic() >= deadline:
                    requests_limited = True
                    limitations.append("Processing time limit reached; remaining provider requests were not made.")
                endpoint = f"/repos/{request.owner}/{request.repository}/actions/jobs/{job['id']}/logs"
                findings.append(CIFailureFinding(
                    run_id=rid, run_status=run["status"], run_number=run.get("run_number"),
                    job_id=job["id"], step_number=step["number"] if step else None,
                    workflow_name=_redact(run["name"]), job_name=_redact(job["name"]), step_name=_redact(step["name"]) if step else None,
                    conclusion=step["conclusion"] if step else jc, status=step.get("status") if step else job["status"],
                    run_url=run["html_url"], source_endpoint=endpoint, facts=tuple(facts), excerpts=excerpts,
                    possible_explanations=explanations, suggestions=suggestions, log_status=log_status,
                ))
            if provider_error:
                break
        if len(findings) == run_finding_count and len(findings) < _MAX_FINDINGS:
            if time.monotonic() >= deadline:
                reason = "Processing time limit ended job review; job-level outcome details may be incomplete."
            else:
                reason = "No failed, cancelled, or timed-out job conclusion was present in the returned bounded job sample."
            if was_truncated:
                reason += " Additional jobs may have been omitted by pagination truncation."
            findings.append(_run_level_finding(request, run, reason))
            limitations.append(f"Workflow run {rid} had a failure-like run conclusion but no job-level finding was produced; only the run-level outcome is reported.")
        if provider_error or time.monotonic() >= deadline:
            break
    if requests_limited and not any("limit" in x.lower() for x in limitations):
        limitations.append("A configured processing or output limit stopped additional analysis; results are incomplete.")
    if logged_jobs >= request.max_job_logs:
        limitations.append(f"Log retrieval was limited to {request.max_job_logs} job log(s).")
    return CIFailureReport("ci_failure_diagnoser", f"{request.owner}/{request.repository}", tuple(findings), len(data.runs), data.runs_truncated, jobs_truncated, logs_truncated, requests_limited, provider_error, retry_after, tuple(dict.fromkeys(limitations)))


def _remaining(deadline: float) -> float:
    return max(0.001, min(120.0, deadline - time.monotonic()))


def _valid_data(data: object, request: CIFailureRequest) -> bool:
    return isinstance(data, CIFailureData) and isinstance(data.runs, tuple) and len(data.runs) <= request.max_runs and isinstance(data.runs_truncated, bool) and isinstance(data.run_pages, int) and not isinstance(data.run_pages, bool) and 0 <= data.run_pages <= 10


def _valid_run(run: dict[str, Any]) -> bool:
    return (isinstance(run.get("id"), int) and not isinstance(run.get("id"), bool) and run["id"] > 0 and _safe_text(run.get("name"), 500) and _safe_text(run.get("status"), 100) and (run.get("conclusion") is None or _safe_text(run.get("conclusion"), 100)) and isinstance(run.get("html_url"), str) and _safe_url(run["html_url"]) and (run.get("run_number") is None or isinstance(run.get("run_number"), int) and not isinstance(run.get("run_number"), bool) and run["run_number"] > 0))


def _valid_job(job: dict[str, Any]) -> bool:
    return (isinstance(job.get("id"), int) and not isinstance(job.get("id"), bool) and job["id"] > 0 and _safe_text(job.get("name"), 500) and (job.get("conclusion") is None or _safe_text(job.get("conclusion"), 100)) and _safe_text(job.get("status"), 100) and isinstance(job.get("steps"), tuple) and len(job["steps"]) <= 1_000 and all(_valid_step(step) for step in job["steps"]) and isinstance(job.get("steps_truncated", False), bool))


def _valid_step(step: object) -> bool:
    return isinstance(step, dict) and _safe_text(step.get("name"), 500) and isinstance(step.get("number"), int) and not isinstance(step.get("number"), bool) and 1 <= step["number"] <= 10_000 and _safe_text(step.get("status"), 100) and (step.get("conclusion") is None or _safe_text(step.get("conclusion"), 100))


def _safe_text(value: object, maximum: int) -> bool:
    return isinstance(value, str) and len(value) <= maximum and not any(ord(char) < 32 or ord(char) == 127 for char in value)


def _safe_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return len(value) <= 2_048 and parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment and not any(ord(c) < 32 for c in value)
    except ValueError:
        return False


def _valid_log(log: object, maximum: int) -> bool:
    return isinstance(log, CIFailureLogData) and isinstance(log.available, bool) and isinstance(log.truncated, bool) and (not log.available or isinstance(log.text, str) and len(log.text) <= maximum and len(log.text.encode("utf-8", errors="replace")) <= maximum) and (log.unavailable_reason is None or isinstance(log.unavailable_reason, str) and len(log.unavailable_reason) <= 100)


def _redact(text: str) -> str:
    text = _ANSI.sub("", text)
    text = _PEM.sub("[REDACTED PRIVATE KEY]", text)
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda match: (match.group(1) + "[REDACTED]") if match.lastindex else "[REDACTED]", text)
    return text


def _extract_lines(text: str, cap: int) -> list[str]:
    selected: list[str] = []
    used = 0
    for raw in text.splitlines()[:10_000]:
        line = raw[:_MAX_RAW_LINE]
        if _ERROR.search(line) or _EXIT.search(line) or _COMMAND.match(line):
            remaining = cap - used
            if remaining <= 0:
                break
            line = line[:remaining]
            selected.append(line)
            used += len(line) + 1
    return selected


def _diagnose(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    rules = (
        (r"ModuleNotFoundError|No module named|Cannot find module", "The log reports a module or package that could not be resolved; this is a possible dependency/import issue.", "Check the dependency declaration and the workflow's install step."),
        (r"Permission denied|EACCES", "The log reports a permission denial; this may indicate an access or file permission problem.", "Check the specific operation's required permissions and file ownership."),
        (r"No such file or directory|file not found", "The log reports a missing path; this may indicate a path, checkout, or artifact availability issue.", "Check the referenced path and the preceding checkout or artifact steps."),
        (r"Connection refused|ECONNREFUSED|ETIMEDOUT|timed out", "The log reports a connection failure or timeout; this may indicate service availability or network conditions.", "Check the named endpoint/service and whether it was available during this run."),
        (r"AssertionError|assertion failed|test failed", "The log reports a failed assertion or test; it does not establish why the expected behavior differed.", "Inspect the reported assertion and related test inputs."),
        (r"exit(?:ed)? with (?:code|status)\s+[1-9]", "The log reports a non-zero process exit; the process failure is observed, while its underlying cause is not established.", "Inspect the command output immediately preceding the exit status."),
    )
    explanations: list[str] = []
    suggestions: list[str] = []
    for pattern, explanation, suggestion in rules:
        if re.search(pattern, text, re.I):
            explanations.append(explanation)
            suggestions.append(suggestion)
    return tuple(explanations), tuple(suggestions)


def _provider_failure(error: RepositoryDataError) -> tuple[str, int | None]:
    allowed = {"rate_limited", "permission_denied", "authentication_required", "not_found", "timeout", "transport_error", "provider_error", "invalid_response", "pagination_error"}
    return (error.category if error.category in allowed else "provider_error", error.retry_after_seconds)


def _run_level_finding(request: CIFailureRequest, run: dict[str, Any], reason: str) -> CIFailureFinding:
    return CIFailureFinding(
        run_id=run["id"], run_status=run["status"], run_number=run.get("run_number"),
        job_id=None, step_number=None, workflow_name=_redact(run["name"]), job_name=None,
        step_name=None, conclusion=run["conclusion"], status=run["status"], run_url=run["html_url"],
        source_endpoint=f"/repos/{request.owner}/{request.repository}/actions/runs",
        facts=(f"Workflow run status: {run['status']}; conclusion: {run['conclusion']}.", reason),
        excerpts=(), possible_explanations=(), suggestions=(), log_status="not_requested",
    )
