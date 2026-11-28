# CI Failure Diagnoser (Layer 6)

`ci_failure_diagnoser` is a deterministic, read-only service that reports selected failed GitHub Actions workflow runs, jobs, failed steps, and bounded excerpts from job logs. It separates provider facts from possible explanations and debugging suggestions. A possible explanation is a heuristic, never a confirmed root cause.

## Data flow and permissions

The core accepts a provider-neutral `CIFailureDataSource`. The GitHub adapter delegates all API calls and pagination to the shared `GitHubClient`; the client owns authentication, timeouts, redirects, and provider error mapping. The adapter uses only GET requests:

| Purpose | Endpoint | Permission |
|---|---|---|
| Recent workflow runs | `GET /repos/{owner}/{repo}/actions/runs` | Fine-grained token: **Actions: read** |
| Jobs and step outcomes | `GET /repos/{owner}/{repo}/actions/runs/{run_id}/jobs` | Fine-grained token: **Actions: read** |
| One job's plain-text log | `GET /repos/{owner}/{repo}/actions/jobs/{job_id}/logs` | Repository read access; **Actions: read** for fine-grained tokens |

GitHub returns a temporary redirect for logs. The client accepts only absolute HTTPS destinations at `results-receiver.actions.githubusercontent.com` or under `*.blob.core.windows.net`, the hosts GitHub documents for Actions log/artifact traffic. It downloads the temporary URL with a separate client that has no GitHub Authorization header, does not follow another redirect, applies a request timeout, and streams no more than the configured byte cap. The temporary URL and raw log body are never returned or logged. GitHub documents the job-log redirect and short-lived download URL in its [workflow jobs REST documentation](https://docs.github.com/en/rest/actions/workflow-jobs), and lists the storage hosts in its [runner network reference](https://docs.github.com/en/actions/reference/runners/self-hosted-runners#communication-requirements-for-github-hosted-runners).

The adapter requests one bounded page per collection. It uses `GitHubClient.paginate()` and preserves its `truncated` signal. No automatic retries occur. If a later jobs/log request fails or hits a rate limit, already completed findings remain in the partial report and subsequent provider requests stop. The report carries a safe error category and retry delay when available.

## Input contract

`CIFailureRequest(owner, repository, ...)` validates the repository names and each integer limit. Defaults and hard maxima:

| Field | Default | Maximum |
|---|---:|---:|
| `max_runs` | 10 | 50 |
| `max_jobs_per_run` | 20 | 50 |
| `max_job_logs` | 10 | 20 |
| `max_log_bytes_per_job` | 16,000 | 64,000 |
| `max_total_log_bytes` | 64,000 | 256,000 |
| `max_excerpt_chars` | 1,200 | 4,000 |
| `processing_timeout_seconds` | 30 | 120 |

The service passes its remaining time budget as each request timeout, never requests additional pages beyond the single page appropriate to the requested count, limits step metadata to 1,000 steps/job, and caps returned findings at 250. A job log is retrieved at most once even when multiple failed steps refer to it. Results disclose relevant truncation and configured limits.

## Output and deterministic rules

`CIFailureReport` contains findings keyed to run ID, job ID, and step number when available. It preserves GitHub's conclusion/status values, workflow/job/step names, run URL, and job-log source endpoint. `facts` describe observed provider metadata and extracted log details. `excerpts` contain only redacted, bounded lines. `possible_explanations` and `suggestions` are populated only when a fixed rule matches explicit text, such as a missing module, permission denial, missing file, connection timeout/refusal, assertion failure, or nonzero process exit. Unmatched log text yields no diagnosis. Exit codes and visible command lines are reported as observed facts.

The log parser removes ANSI escape sequences before redaction, selects bounded error/failure/exception/traceback lines, visible command lines, and exit-code lines, then applies redaction before excerpts or rules are produced. It redacts common GitHub token forms, bearer credentials, quoted and unquoted sensitive key/value assignments (including JSON and environment values), URL user-info, signed URL query credentials, and PEM private-key blocks. The unredacted log remains transient in memory only while the service handles the provider response; it is not serialized in report contracts.

Run conclusions include failure, cancelled, timed out, action required, startup failure, and other returned failure-like states. Job/step conclusions are preserved independently, so a cancelled run can still show a failed step without changing either provider fact. When a failure-like run has no failure-like job in the returned sample, a run-level finding retains its exact status/conclusion and discloses the absence or truncation of job evidence. Unknown or nonfailure conclusions are not reclassified as failures. If logs are expired/unavailable or access is denied, the finding remains with explicit unavailable status and no log-based explanation.

## Limitations

- GitHub returns a job-level log file, not a structured stream with guaranteed step boundaries. The service uses job step metadata to identify affected steps but cannot reliably attribute every line to one step.
- Logs may expire, be disabled, or be inaccessible. An unavailable response does not prove that no logs exist or that the token alone is misconfigured.
- Redaction is pattern-based and cannot guarantee detection of every custom secret format. The service limits excerpts and applies common credential patterns, but log access should still be restricted to trusted callers.
- Heuristic explanations are suggestions for investigation, not root-cause determinations or fixes. Workflow-specific context, hidden values, and runner state may be missing.
- Run/job/page/log/output/time limits can omit older runs, jobs, log lines, or findings; reports carry truncation/limit disclosures.
- This layer does not execute commands, modify workflow files, rerun/cancel workflows, write to GitHub, or use an LLM.
