# Project status

## Current layer

- **Layer 11 — Web Dashboard and Authentication**
- **Status: VERIFIED — independent Layer 11 acceptance audit passed; user-reported live manual integration flow completed (not independently replayed)**

## Layer tracker

| Layer | Name | Status |
|---|---|---|
| 0 | Architecture, Contracts, and Project Rules | VERIFIED — user approved |
| 1 | Project Skeleton | VERIFIED — user approved |
| 2 | GitHub API Client and Manual Token Checkpoint | VERIFIED — mock tests passed; PAT authentication and canonical repository access confirmed |
| 3 | Repository Health Service | VERIFIED — independent audit, tests, and documentation checks passed |
| 4 | Duplicate Issue Service | VERIFIED — independent acceptance audit passed |
| 5 | Commit Impact Service | VERIFIED — independent final acceptance audit passed |
| 6 | CI Failure Service | VERIFIED — independent final acceptance and security audit passed |
| 7 | PR Review Service | VERIFIED — independent acceptance and security audit passed |
| 8 | Contribution Service | VERIFIED — independent final data integrity audit passed |
| 9 | Firebase Integration and Manual Setup Checkpoint | VERIFIED — independent security/data-integrity audit passed; no live Firebase access |
| 10 | MCP Server and Manual Client Configuration | VERIFIED — six MCP tools, shared services, read-only behavior, and documented stdio startup verified; no external client connection performed |
| 11 | Web Dashboard and Authentication | VERIFIED — independent acceptance audit passed; user-reported manual Firebase/GitHub OAuth, repository analysis, and Firestore report-history flow completed |
| 12 | End-to-End Testing, Security, and Deployment | NOT STARTED |

## Completed deliverables

### Layer 0 — VERIFIED

- User approved Layer 0. The approved architecture and documents remain unchanged.

### Layer 1 — VERIFIED

- User approved Layer 1. The backend, FastAPI health endpoint, empty FastMCP server, React/Vite/Tailwind shell, and development instructions remain in place.

### Layer 2 — VERIFIED

- Verified the documented isolated Python environment installation in `backend/.venv` using Python 3.13.3.
- Implemented a reusable synchronous, GET-only GitHub REST client with optional environment token loading, fixed API headers, bounded pagination, safe error types, timeout handling, and rate-limit guidance.
- Added mocked-response tests for request headers, authenticated/unauthenticated modes, environment loading, Link pagination, page caps, safe canonical redirects, external-host rejection, redirect loops/limits, authentication/permission/not-found/server errors, rate limits, timeouts, transport errors, invalid JSON, and bounds validation.
- Documented endpoint needs for all six planned analysis services, fine-grained token permissions, client behavior, and the exact PAT setup/verification checkpoint.
- Added a local verification CLI and completed the user's manual PAT checkpoint.
- Live read-only verification: `GET /user` returned HTTP 200 for `@shreyes27`; `GET /repos/facebook/react` returned HTTP 301 to `https://api.github.com/repositories/10270250`; the canonical endpoint returned HTTP 200 with `full_name=react/react` and `private=false`. The token was not printed, and no GitHub data was modified.
- At Layer 2 completion, no analysis service/tool, Firebase, OAuth, MCP exposure, dashboard integration, or deployment work had started. Layer 3 now contains only `repo_health_check`.

### Layer 3 — VERIFIED

- Added the reusable `repo_health_check` core service and transport-neutral request, finding, evidence, source, report, and domain-error contracts.
- Added a thin GitHub data-source adapter that delegates HTTP, authentication, pagination, timeouts, redirects, and provider errors to the existing `GitHubClient`.
- Reports repository metadata, archived/disabled and issue/discussion settings, README/documentation indicators, bounded root structure, language byte counts, and a bounded default-branch commit sample. Findings include endpoint/field evidence; no universal health score is calculated.
- Missing optional data remains explicit; invalid payloads are reported as unavailable. A rate limit preserves completed findings, carries retry guidance, and stops remaining provider calls for that analysis. Repository metadata failures raise a safe categorized domain error.
- Independent audit corrections: endpoint provenance now comes from the adapter; user input and evidence payloads have explicit limits; activity findings disclose both the time window and 20-commit maximum; README presence is derived from the capped tree so the service does not fetch unused README content.
- Documented the Layer 3 input/output contract, source endpoints, limitations, statuses, and interpretation rules in `docs/repo-health.md`.
- No other analysis tool, API route, MCP tool, Firebase, OAuth, dashboard, or deployment work was added.

### Layer 4 — VERIFIED

- Added the independent reusable `duplicate_issue_detector` core service behind a provider-neutral issue data-source protocol.
- Added a GitHub adapter that delegates issue retrieval and pagination to the existing `GitHubClient`; requests are read-only `GET /repos/{owner}/{repo}/issues?state=all` with at most two pages.
- Added deterministic Unicode NFKC/casefold token normalization and title/description Jaccard similarity. The default threshold is configurable; candidates always remain suggestions, not confirmed duplicates.
- Candidate output includes issue numbers/URLs, combined and field-level scores, bounded shared-term evidence, and an explicit explanation. Pull requests, deleted/malformed entries, duplicate issue numbers, and self-comparisons are excluded.
- Added request, fetch, description, comparison, and candidate limits; reports disclose pagination, issue truncation, description truncation, comparison truncation, and exclusions.
- Added safe provider error translation and retry guidance for rate limits. No retries or extra calls are added.
- Added mocked core/GitHub adapter tests and a small labeled benchmark fixture with reproducible expected candidate/non-candidate pairs. The benchmark test calculates its fixture precision/recall; it is not a general accuracy claim.
- Independent audit correction: low-information function and generic issue words no longer drive short-title matches by themselves; at least two distinct shared terms are required. Negation tokens are retained so phrases such as "does not" are not normalized as positive statements. Tests cover generic short titles, informative identical issues, and negation.
- Documented Layer 4 contract, endpoint/permission, algorithm, threshold, limits, benchmark, and limitations in `docs/duplicate-issues.md`.
- No other analysis service, AI dependency, Firebase, OAuth, MCP exposure, dashboard, or deployment feature was added.

### Layer 5 — VERIFIED

- Added `commit_impact_analyzer` as an independent reusable core service using a provider-neutral `CommitImpactDataSource` protocol.
- Added `GitHubCommitImpactSource`, which delegates commit metadata requests to the existing `GitHubClient.get_json()` and large changed-file pagination to `GitHubClient.paginate()`; all calls are GET-only.
- The service reports a single requested commit's SHA, URL, bounded message, author/committer dates, parent SHAs, merge status, and available commit/file change statistics.
- Directly changed files preserve added, modified, deleted, renamed, copied, or changed status; renamed paths retain previous paths. Missing patches are represented as not returned, not assumed binary.
- Potential areas are separately classified as path-based directory and extension groups. Each carries commit identity, changed-file status/stat evidence, and the grouping explanation. The service does not claim runtime, dependency, execution, or broken-functionality impact.
- Added bounded file pagination, 4,000-character default per-file patch processing and 40,000-character aggregate patch processing (configurable within hard limits), 1,000-character paths, 4,000-character commit messages, and parent/file caps. Truncation and incomplete provider data are disclosed.
- Final contract audit correction: a provider-neutral changed-file record with the contract's default missing-patch fields remains a valid direct file change and is reported with `patch_status=not_returned` rather than excluded.
- Independent final audit additions: missing per-file statistics are explicitly disclosed; renamed entries without a previous path remain visible with a limitation; tests cover copied/changed statuses, parent caps, and provider pagination continuing beyond the local 300-file cap.
- Added mocked core and GitHub adapter tests covering normal changes, merge commits, renamed files, missing/binary-like patches, pagination, truncation, rate limits, provider errors, malformed data, and limits.
- Documented the Layer 5 contract, source endpoint, permissions, deterministic groupings, boundaries, limits, and known limitations in `docs/commit-impact.md`.
- No Layer 6 or later functionality, AI dependency, write operation, Firebase, OAuth, MCP exposure, dashboard, or deployment work was added.

### Layer 6 — VERIFIED

- Added `ci_failure_diagnoser` as a reusable deterministic core service behind the provider-neutral `CIFailureDataSource` protocol.
- Added `GitHubCIFailureSource`; workflow run and job pagination plus all API requests delegate to the existing GET-only `GitHubClient`. The adapter retrieves job logs through the new bounded client log-download method.
- Added the shared client's `get_log_text()` for GitHub's temporary HTTPS job-log redirect. It validates an absolute HTTPS URL on the documented log hosts (`results-receiver.actions.githubusercontent.com` or `*.blob.core.windows.net`), uses a separate unauthenticated HTTP client for the signed download, refuses a second redirect, applies the remaining request timeout, and streams no more than the byte cap. The URL and response body are not included in client errors or logs.
- Findings preserve run/job/step identifiers, workflow/job/step names, run URL, source endpoint, provider status/conclusion, observed command lines and exit codes where present, and bounded log excerpts. Observed facts are separate from evidence-matched possible explanations and suggestions; the service never confirms a root cause.
- Handles missing or unavailable logs, empty logs, malformed runs/jobs/steps, failed/cancelled/timed-out/action-required/startup-failure conclusions, pagination truncation, provider errors, and rate limits. Completed findings remain in partial reports when later jobs/logs fail, and subsequent provider requests stop after provider errors.
- Added hard request caps for runs, jobs per run, job logs, per-job and aggregate log bytes, excerpt characters, steps per job, returned findings, and processing/request timeouts. Truncation and limit use are disclosed.
- Redacts common GitHub token forms, bearer credentials, sensitive key/value assignments, signed URL query values, and PEM private-key blocks before excerpts and deterministic diagnosis are produced. Job display names are redacted before output.
- Added mocked core, adapter, and client tests for success, failure conclusions, parsing, redaction, limits, pagination, unavailable/empty logs, malformed responses, rate limits, safe external log download, and no Authorization forwarding.
- Documented endpoints, read permissions, contracts, diagnostic rules, limits, redaction, and limitations in `docs/ci-failure-diagnoser.md`; updated `docs/github-api.md` for the safe log-download behavior.
- No PR review/contribution service or Firebase, OAuth, MCP exposure, dashboard, deployment, workflow mutation, command execution, rerun/cancel operation, or write permission was added. No live GitHub requests were made for Layer 6.
- Independent final audit corrections: ANSI escapes are removed before redaction; quoted and JSON credential assignments, sensitive environment values, and URL user-info are redacted before all excerpts and diagnosis. Tests assert secrets are absent from the complete serialized report. Failure-like workflow runs with no failure-like job evidence now retain an explicit run-level finding rather than disappearing.
- Hardened log redirects against unsafe/malformed URLs and untrusted hosts; allowed destinations are limited to the documented Actions log hosts. External downloads receive no GitHub Authorization, additional redirects are rejected, and streamed data is retained only to the byte cap. Timeout, transport failure, log expiry, and permission behavior are covered by assertions.

### Layer 7 — VERIFIED

- Added `pr_review_analyzer` as an independent reusable core service behind the provider-neutral `PRReviewDataSource` protocol. Core contracts include validated request limits, metadata/file/page inputs, evidence-backed heuristic findings, file summaries, reports, and a safe domain error.
- Added `GitHubPRReviewSource`, which delegates metadata retrieval to `GitHubClient.get_json()` and changed-file retrieval/pagination to `GitHubClient.paginate()`. Both API calls are GET-only. It requests at most one page of up to 100 files, clips per-file and aggregate patch data before returning it, preserves pagination truncation, and translates provider errors safely.
- Implemented deterministic review prompts for credential-like literals, dynamic evaluation, shell-enabled process execution, selected unsafe deserialization, dynamic SQL formatting, sensitive auth/input-safety changes, broad exception suppression, removed error handling, test skip/TODO markers, and possible missing test-file changes. Findings include PR number/URL, file and prior rename path, status, line/diff reference, redacted diff evidence, severity, confidence, heuristic classification, explanation, and suggested reviewer action.
- Added redaction for likely GitHub tokens, AWS access-key IDs, bearer credentials, sensitive key/value and environment assignments, URL credentials/signatures, ANSI escapes, and PEM private-key blocks before evidence or excerpts are returned. Returned file paths are also passed through redaction. No raw patch is returned.
- Added hard caps for files, per-file and total patch characters, diff lines parsed, findings, and processing/request timeouts. Missing patches remain unknown rather than being classified as binary. Large, truncated, malformed, partial, unavailable, and rate-limited data is disclosed; the report does not claim a complete review or confirmed security finding.
- Documented contracts, endpoints/read permissions, rules, severity/confidence meanings, limits, redaction behavior, and limitations in `docs/pr-review-analyzer.md`; updated `docs/github-api.md` with the actual bounded endpoint use.
- Added mocked core and adapter tests for normal and malformed inputs, finding evidence and line numbers, safe-pattern false positives, renamed/deleted/missing-patch entries, credential/private-key redaction, page truncation, hard limits, rate limits and provider errors.
- No Contribution Analyzer, Firebase, OAuth, MCP exposure, dashboard, deployment, write permission, review comment/approval/merge action, or live GitHub request was added.

Independent final acceptance and security audit corrections:

- JSON-quoted credential keys such as `"password": "…"` now redact the value. Secret redaction assertions cover JSON and unquoted assignments, GitHub tokens, bearer values, AWS access-key IDs, ANSI-obfuscated token values, encoded URL query credentials, PEM material, title content, report serialization, and provider error/retry fields.
- Provider error categories are allowlisted and retry hints are accepted only as bounded integers, preventing malformed provider data from appearing in report/error fields.
- Processing that exhausts its deadline after file retrieval is explicitly marked partial; the analyzer no longer returns an empty/short diff result as if review completed.
- Sensitive-logic matching now recognizes underscore-separated identifiers such as `check_authorization`; rule regression assertions validate evidence, severity, and confidence. Comment-only exception examples are excluded, and a TODO marker in a test comment remains a heuristic signal.
- Diff evidence tests verify added lines use new-file line numbers and removed error paths use original-file line numbers. Adapter tests isolate per-file, total, file-count, and pagination caps.
- Review confirmed the core remains provider-neutral, the adapter uses only shared-client GET/pagination methods, and no Layer 0–6 implementation files or approved architecture were changed. The only shared contract edit is the Layer 7 `PRReviewError`; `docs/github-api.md` records Layer 7's endpoint use.

### Layer 8 — VERIFIED

- Added the provider-neutral `contribution_analyzer` core service and validated `ContributionRequest`, page, contributor, aggregate, period, report, and domain-error contracts.
- Added `GitHubContributionSource`, which delegates GET and Link pagination to the existing `GitHubClient` for bounded `GET /repos/{owner}/{repo}/commits?since=...&until=...` requests. It limits each page to at most 100 and enforces request commit/page caps; maps HTTP 409 to explicitly ambiguous `empty_or_unavailable`; and translates provider failures without exposing response bodies.
- Implemented unique SHA commit counts; author attribution using linked GitHub login first, otherwise unlinked normalized email/name groups; unattributed commit counts; percentages; deterministic top and remaining groups; sparse daily or Monday-based weekly UTC activity; high/low observed periods; merge and duplicate policies; evidence SHA samples; and completeness/truncation indicators.
- The service uses committer timestamps and exact UTC `[since, until)` membership. The API query begins one second before the requested start (except the 1970 minimum), and the core reapplies the exact lower and upper bounds. Requests are bounded to 365 days, 1,000 returned commits, 10 pages, and 120 seconds; unlinked identity detail and evidence samples have separate limits.
- Bot status is returned only from GitHub's linked author `type` field (`Bot`/`User`); missing or inconsistent values remain unknown. Bot status is not guessed from names or login suffixes.
- Independent audit corrections: only full 40- or 64-character hexadecimal SHAs are accepted; contributor login/name/email display and bounded SHA evidence ordering are deterministic across case variants and input ordering. The shared `GitHubClient.paginate()` now attaches prior successfully decoded pages to a later-page error; the contribution adapter returns them only as truncated partial reports with safe error categories/retry hints. Existing request, retry, authentication, and pagination behavior is otherwise unchanged.
- Added mocked tests for empty/unavailable history, one/multiple contributors, login and unlinked identity distinctions, missing identity/date/parent data, duplicate SHAs, merge commits, daily/weekly boundaries, timezone conversion, deterministic ordering, percentages, pagination, truncation, request caps, and safe provider errors. No live request is made by tests.
- Created `docs/contribution-analyzer.md` with contracts, metric definitions, identity and merge policies, timestamp/window semantics, limits, permissions, provider failure behavior, examples, and limitations. Updated the endpoint map in `docs/github-api.md` to match the implemented endpoint and permission.
- At Layer 8 completion, no Firebase, OAuth, MCP exposure, dashboard integration, deployment, or write permissions had been introduced; Layer 9 work is tracked separately below.

### Layer 9 — VERIFIED (independent security/data-integrity audit)

- Added optional Firebase Admin configuration and dependency injection. `firebase-admin` is an optional `firebase` extra and is loaded only when the Firebase gateway is explicitly used; the standard app and analysis services do not initialize Firebase.
- Added server-side Firebase ID-token verification with revocation checking, validated project configuration, project-bound verified identities, and safe categorized errors. No auth route, sign-in flow, frontend SDK, or OAuth provider was added.
- Added UID-scoped Firestore repository operations for minimal profile markers, saved repository metadata, and explicitly saved bounded analysis reports. Reports are capped at 512 KiB and rejected for credential-like fields or recognized secret patterns. No GitHub credentials or copied user profile PII are persisted.
- Documented the model, boundaries, ADC/service-account strategy, IAM permissions, production-mode Firestore setup, limitations, and manual setup steps in `docs/firebase-integration.md`. Updated architecture/security notes, root `.env.example`, and the README to reflect the optional implementation. Existing `.gitignore` already excludes env files, private keys, and common service-account/Firebase Admin credential names; it did not need changes.
- No Firebase project was created or contacted. Real-provider initialization and Firestore/Auth smoke verification remain pending the user's manual setup and confirmation; they are not represented as having run.

## Files created or modified in Layer 9

- `backend/src/gitnexus/config/firebase.py`
- `backend/src/gitnexus/integrations/firebase/__init__.py`
- `backend/src/gitnexus/integrations/firebase/admin.py`
- `backend/src/gitnexus/integrations/firebase/errors.py`
- `backend/src/gitnexus/integrations/firebase/firestore_repository.py`
- `backend/src/gitnexus/integrations/firebase/identity.py`
- `backend/tests/test_firebase_integration.py`
- `backend/pyproject.toml` — optional Firebase Admin extra; existing core dependencies remain unchanged.
- `.env.example` — blank Firebase project and ADC path variable names.
- `docs/firebase-integration.md`
- `docs/architecture.md`, `docs/contracts-and-security.md`, and `README.md` — status/boundary accuracy updates.
- `PROJECT_STATUS.md`

## Files created or modified in Layer 2

- `PROJECT_STATUS.md` — recorded Layer 1 approval and Layer 2 progress/checkpoint.
- `.env.example` — added the `GITHUB_TOKEN` variable name with an empty value; no credential value is present.
- `backend/pyproject.toml` — made `httpx` a runtime dependency for the client; retained pytest as a development dependency.
- `backend/src/gitnexus/integrations/__init__.py`
- `backend/src/gitnexus/integrations/github/__init__.py`
- `backend/src/gitnexus/integrations/github/client.py`
- `backend/src/gitnexus/integrations/github/verify.py`
- `backend/tests/test_github_client.py` — includes redirect safety, loop, and limit tests.
- `docs/github-api.md` — endpoint/permission matrix, manual PAT instructions, redirect behavior, and verified canonical endpoint.

## Files created or modified in Layer 3

- `PROJECT_STATUS.md` — Layer 3 status, deliverables, test results, and handoff.
- `backend/src/gitnexus/core/__init__.py`
- `backend/src/gitnexus/core/contracts/__init__.py`
- `backend/src/gitnexus/core/contracts/errors.py`
- `backend/src/gitnexus/core/contracts/repo_health.py`
- `backend/src/gitnexus/core/services/__init__.py`
- `backend/src/gitnexus/core/services/repo_health_check.py`
- `backend/src/gitnexus/integrations/github/repository_health_source.py`
- `backend/tests/test_repo_health_service.py`
- `backend/tests/test_repo_health_github.py`
- `docs/repo-health.md`

## Files created or modified in Layer 4

- `PROJECT_STATUS.md` — Layer 4 implementation status, deliverables, test results, and handoff.
- `backend/src/gitnexus/core/contracts/errors.py` — added the safe Layer 4 domain error.
- `backend/src/gitnexus/core/contracts/duplicate_issues.py`
- `backend/src/gitnexus/core/services/duplicate_issue_detector.py`
- `backend/src/gitnexus/integrations/github/duplicate_issue_source.py`
- `backend/tests/test_duplicate_issue_service.py`
- `backend/tests/test_duplicate_issue_github.py`
- `backend/tests/fixtures/duplicate_issue_benchmark.json`
- `docs/duplicate-issues.md`

## Files created or modified in Layer 5

- `PROJECT_STATUS.md` — Layer 5 implementation status, deliverables, tests, limitations, and handoff.
- `backend/src/gitnexus/core/contracts/errors.py` — added the safe Layer 5 domain error.
- `backend/src/gitnexus/core/contracts/commit_impact.py`
- `backend/src/gitnexus/core/services/commit_impact_analyzer.py`
- `backend/src/gitnexus/integrations/github/commit_impact_source.py`
- `backend/tests/test_commit_impact_service.py`
- `backend/tests/test_commit_impact_github.py`
- `docs/commit-impact.md`

## Files created or modified in Layer 6

- `PROJECT_STATUS.md` — Layer 6 implementation status, deliverables, checks, and handoff.
- `backend/src/gitnexus/core/contracts/ci_failure.py`
- `backend/src/gitnexus/core/contracts/errors.py` — added the safe Layer 6 domain error.
- `backend/src/gitnexus/core/services/ci_failure_diagnoser.py`
- `backend/src/gitnexus/integrations/github/ci_failure_source.py`
- `backend/src/gitnexus/integrations/github/client.py` — added bounded, unauthenticated redirected log download and per-call timeout support.
- `backend/tests/test_ci_failure_service.py`
- `backend/tests/test_ci_failure_github.py`
- `backend/tests/test_github_client.py` — added log redirect safety and byte-cap tests.
- `docs/ci-failure-diagnoser.md`
- `docs/github-api.md` — documented the implemented safe log-download boundary.

## Files created or modified in Layer 7

- `PROJECT_STATUS.md` — Layer 7 implementation status, files, checks, and handoff.
- `backend/src/gitnexus/core/contracts/pr_review.py`
- `backend/src/gitnexus/core/contracts/errors.py` — added `PRReviewError`.
- `backend/src/gitnexus/core/services/pr_review_analyzer.py`
- `backend/src/gitnexus/integrations/github/pr_review_source.py`
- `backend/tests/test_pr_review_service.py`
- `backend/tests/test_pr_review_github.py`
- `docs/pr-review-analyzer.md`
- `docs/github-api.md` — documented the PR endpoints and adapter bounds.

## Files created or modified in Layer 8

- `PROJECT_STATUS.md` — Layer 8 implementation status, results, limitations, and handoff.
- `backend/src/gitnexus/core/contracts/contribution.py`
- `backend/src/gitnexus/core/contracts/errors.py` — added `ContributionAnalysisError`.
- `backend/src/gitnexus/core/services/contribution_analyzer.py`
- `backend/src/gitnexus/integrations/github/contribution_source.py`
- `backend/src/gitnexus/integrations/github/client.py` — additive bounded pagination partial-result metadata used by Layer 8.
- `backend/tests/test_contribution_service.py`
- `backend/tests/test_contribution_github.py`
- `docs/contribution-analyzer.md`
- `docs/github-api.md` — updated contribution endpoint and least-permission descriptions to match implementation.

Layer 0 architecture and contracts, the README, Layer 1 component code, and `docs/development.md` were not changed.

## Tests and checks

- `backend\.venv\Scripts\python.exe --version` — Python 3.13.3.
- `backend\.venv\Scripts\python.exe -m pip install -e ".[dev]"` — succeeded; installed GitNexus and its declared dependencies into the isolated environment.
- `backend\.venv\Scripts\python.exe -m pytest tests\test_github_client.py -vv` — **27 passed in 0.45s**, including redirect safety, external-host rejection, redirect-loop, and redirect-limit tests.
- `backend\.venv\Scripts\python.exe -m pytest -vv` — **31 passed in 7.40s** (final full suite, including Layer 1 checks).
- `backend\.venv\Scripts\python.exe -m pip check` — `No broken requirements found.`
- Secret-pattern scan over client source/tests, GitHub documentation, and `.env.example` — no matches.
- `git status --short --branch` — could not run because `E:\GitNexus` is not initialized as a Git repository.

Layer 3 checks:

- `backend\.venv\Scripts\python.exe -m pytest tests\test_repo_health_service.py tests\test_repo_health_github.py -vv` — final focused audit run after the README-content request was removed: **36 passed in 0.54s**.
- `backend\.venv\Scripts\python.exe -m pytest -vv` — final complete backend suite after all audit corrections: **67 passed in 7.79s**.
- `backend\.venv\Scripts\python.exe -m pip check` — `No broken requirements found.`
- Layer 3 used mocked fixtures only; no live GitHub requests were made for this service.

Layer 4 checks:

- `backend\.venv\Scripts\python.exe -m pytest tests\test_duplicate_issue_service.py tests\test_duplicate_issue_github.py -q` — **33 passed in 0.30s** (final independent audit run).
- `backend\.venv\Scripts\python.exe -m pytest -vv` — **100 passed in 6.87s** (complete backend suite after audit corrections).
- `backend\.venv\Scripts\python.exe -m pip check` — `No broken requirements found.`
- Benchmark fixture calculation: **precision 1.00, recall 1.00** on its explicitly labeled one-positive/five-negative pair set; this is only the four-issue regression fixture result, not a general accuracy claim.
- The Layer 4 GitHub adapter is tested with mocked responses only; no live GitHub requests were made for this service.

Layer 5 checks:

- `backend\.venv\Scripts\python.exe -m pytest tests\test_commit_impact_service.py tests\test_commit_impact_github.py -q` — **43 passed in 0.30s** (focused final acceptance audit run).
- `backend\.venv\Scripts\python.exe -m pytest -vv` — **143 passed in 6.29s** (complete backend suite after final audit corrections).
- `backend\.venv\Scripts\python.exe -m pip check` — `No broken requirements found.`
- Architecture audit confirmed the core has no HTTP/GitHub client dependency and the adapter delegates to the existing client. No live GitHub request was made for Layer 5.

Layer 6 checks:

- `backend\.venv\Scripts\python.exe -m pytest tests\test_ci_failure_service.py tests\test_ci_failure_github.py tests\test_github_client.py -q` — **78 passed in 0.47s** (focused CI service, adapter, and shared client checks after independent audit corrections).
- `backend\.venv\Scripts\python.exe -m pytest -q` — **194 passed in 5.27s** (complete backend suite after independent audit corrections).
- `backend\.venv\Scripts\python.exe -m pip check` — `No broken requirements found.`
- Static architecture review confirmed the core service/contracts contain no HTTP or GitHub client imports and the GitHub adapter delegates all API requests/pagination to `GitHubClient`. Mocked assertions verified no Authorization on log-download requests, no second redirect, bounded stream consumption, sanitized timeout/transport errors, and no tested secrets in serialized reports. No live provider request was made.

Layer 7 checks:

- `backend\.venv\Scripts\python.exe -m pytest tests\test_pr_review_service.py tests\test_pr_review_github.py -q` — **45 passed in 0.43s** (focused mocked service/adapter suite after final audit fixes).
- `backend\.venv\Scripts\python.exe -m pytest -q` — **239 passed in 5.88s** (complete backend suite, including Layers 0–6 regression tests).
- `backend\.venv\Scripts\python.exe -m pip check` — `No broken requirements found.`
- Architecture review confirmed the core service/contracts import no HTTP, GitHub SDK, or provider-specific modules; the adapter delegates API requests and pagination to the existing shared client. Secret assertions inspect full serialized reports and exposed errors. No live provider request was made.

Layer 8 checks:

- `backend\.venv\Scripts\python.exe -m pytest tests\test_contribution_service.py tests\test_contribution_github.py -q` — **43 passed in 0.38s** (focused mocked service/adapter suite after final audit corrections).
- `backend\.venv\Scripts\python.exe -m pytest -q` — **282 passed in 5.05s** (complete backend suite, including Layers 0–7 regression tests).
- `backend\.venv\Scripts\python.exe -m pip check` — `No broken requirements found.`
- Architecture review confirmed the core contracts/service contain no HTTP, GitHub SDK, or provider-specific imports. The adapter delegates to `GitHubClient.get_json`/`paginate` only through the read-only commits endpoint. Tests use mocked `httpx` responses and no live GitHub request was made.
- Independent audit found and corrected abbreviated SHA acceptance, provider-order-dependent contributor/evidence rendering, and loss of already-decoded pages when a later pagination request failed. Regression tests cover these cases and partial report counts.
- Calculation review covered exact UTC window membership, author versus committer identities, explicit GitHub Bot/User metadata handling, linked/unlinked/unattributed counts, percentages, sparse periods, ties, duplicate SHAs, merge-parent counts, and incomplete/truncated indicators. Scope review found no API/MCP/frontend exposure or later-layer integration. No accuracy or performance metrics are claimed.

Layer 9 checks:

- `backend\\.venv\\Scripts\\python.exe -m pytest tests\\test_firebase_integration.py -q` — **35 passed in 0.19s** (independent security/data-integrity audit).
- `backend\\.venv\\Scripts\\python.exe -m pytest -q` — **317 passed in 6.00s**, including regression tests for Layers 0–8.
- `backend\\.venv\\Scripts\\python.exe -m pip check` — `No broken requirements found.` (Firebase Admin remains an optional, uninstalled extra.)
- Firebase initialization, Firestore, and Auth were tested with injected mocks only. No SDK credentials or live Firebase service were used.
- Audit corrections: identity issuance now requires the verifier-held internal capability; tests reject direct caller construction/factory use. Secret-key scanning normalizes camelCase and punctuation recursively through mappings and arrays, with value-pattern checks for GitHub/Firebase/AWS tokens, JWTs, bearer credentials, PEM keys, and credential assignments. Stored reports are bounded on writes and reads, checked against exact top-level tool contract fields, and unexpected stored record fields are rejected. Configured credential files resolving inside the checkout are rejected.
- Architecture and secret review confirmed no Firebase imports in core services, no Firebase Admin initialization on app import, no client-side secrets, no credential values in `.env.example`, and all Firestore paths derive from a verifier-issued UID and matching project. The checkout has no `.git` metadata, so `git check-ignore` could not run; ignore patterns were inspected directly.
- IAM audit: predefined `roles/datastore.user` includes `datastore.entities.delete`, which the repository does not use. `roles/firebaseauth.viewer` permits Auth/config/client metadata reads beyond `firebaseauth.users.get`. The docs now recommend narrower custom roles and explicitly state Admin SDK calls bypass Security Rules. A proposed 90-day retention/deletion policy is documented but not implemented.
- Independent audit regression coverage includes direct identity forgery attempts, cross-user data separation, nested/camelCase/punctuated credential fields, common token/JWT/PEM patterns, oversized/malformed reports, project/path validation, auth failures, and provider permission/service failures.
- Authentication audit confirmed the Firebase Admin SDK is responsible for signature, issuer, audience, expiry, and subject validation; revocation checking is enabled. Firebase UID is derived only from SDK-verified claims. Invalid, expired, revoked, malformed, disabled-user, wrong-project, and provider failures return sanitized errors. No JWT decoding or token logging is used.
- Firestore isolation audit confirmed all paths derive from verifier-issued identity and matching Firebase project; repository APIs take no standalone UID, and no delete method exists. Firestore Security Rules do not protect Admin SDK calls; IAM remains essential.
- IAM review found `roles/datastore.user` includes entity deletion and `roles/firebaseauth.viewer` includes extra Auth/config/client metadata reads. Documentation now recommends narrower custom roles. A proposed 90-day retention/deletion policy is documented but not implemented; no destructive cleanup was added.
- **Layer 9 is VERIFIED for implementation and mocked security/data-integrity criteria.** Live Firebase setup/verification is pending user approval and was not performed. Layers 0–8 remain VERIFIED.

### Layer 10 — VERIFIED

- Replaced the empty Layer 1 FastMCP shell with six tools registered under the existing core service names. Each thin handler constructs the existing validated request contract, uses the matching existing GitHub adapter with the shared `GitHubClient`, invokes the existing core service, and returns its structured report. No analyzer logic or GitHub transport is duplicated.
- The MCP process requires `GITHUB_TOKEN` only when a tool is called, reads it from the process environment or local dotenv, and creates/closes one shared GitHub client per call. Missing credentials fail before requests. Firebase remains optional and is not initialized or imported by the MCP server.
- Errors are reduced to safe stable categories. MCP serialization redacts recognizable credential patterns recursively from returned strings and keys. A regression test confirmed malformed argument errors do not echo credential-like input; JSON schemas retain field types while existing request contracts perform authoritative runtime validation.
- Registered tools: `repo_health_check`, `duplicate_issue_detector`, `commit_impact_analyzer`, `ci_failure_diagnoser`, `pr_review_analyzer`, and `contribution_analyzer`. They expose only existing contract parameters and bounds. No write, comment, approval, merge, dispatch, or rerun tool is registered.
- Added `docs/mcp-server.md` with actual parameters/defaults/limits, token requirements, stdio startup, Claude Desktop configuration, security boundaries, and limitations. Updated `docs/development.md`, `README.md`, `docs/architecture.md`, and `docs/contracts-and-security.md` to remove stale Layer 0 and empty-server claims.
- Registered exactly six MCP tools: `repo_health_check`, `duplicate_issue_detector`, `commit_impact_analyzer`, `ci_failure_diagnoser`, `pr_review_analyzer`, and `contribution_analyzer`. The handlers reuse the corresponding existing analysis services and adapters; no analysis logic is duplicated, and exposed operations are read-only.
- Exact documented module startup `python -m gitnexus.mcp.server` from `backend` was verified through an MCP stdio initialization handshake and tool listing. The subprocess regression test also verifies clean transport shutdown.
- Focused MCP suite: `backend\\.venv\\Scripts\\python.exe -m pytest tests\\test_mcp.py -q` — **10 passed**, including exact module startup and tool-schema checks.
- Complete backend suite: `backend\\.venv\\Scripts\\python.exe -m pytest -q` — **326 passed**, including previous-layer regression tests.
- `backend\\.venv\\Scripts\\python.exe -m pip check` — `No broken requirements found.`
- Tests use mocked services/clients and the FastMCP local test client; no external MCP client connection, live GitHub request, or Firebase connection was performed. No dependency was added or installed.
- Layer 10 files created/modified: `backend/src/gitnexus/mcp/server.py`, `backend/tests/test_mcp.py`, `docs/mcp-server.md`, `docs/development.md`, `docs/architecture.md`, `docs/contracts-and-security.md`, `README.md`, `backend/pyproject.toml` (package description only), and `PROJECT_STATUS.md`.
- **Layer 10 is VERIFIED** based on the acceptance evidence above and the user's approval. No external MCP client connection is claimed. Layer 11 is VERIFIED below; its user-reported manual live integration evidence is recorded there.

### Layer 11 — VERIFIED

- Added the React dashboard workspace with GitNexus branding, responsive navigation, authenticated route gating, repository selection, six parameter-driven analysis workflows, evidence/limitation-aware result rendering, explicit saved reports/history, account settings, loading/empty/error/success states, and sign-out cleanup. No sample repositories, reports, or fabricated success states are included.
- Added Firebase Web Auth through the Firebase modular App/Auth SDK, IndexedDB local persistence for Firebase's signed-in user state, GitHub sign-in/link/reauthentication, and the `read:user` scope. The GitHub access token is held only in component memory and passed in protected JSON request bodies; error messages and UI never render it. It must be reacquired after refresh. Persistence initialization failures are surfaced as a generic safe auth state error.
- Added protected `/api/dashboard` FastAPI endpoints for session check, GitHub account validation, public repository listing/selection, all six analyses, and UID-scoped saved reports/repositories. The routes use the existing Firebase Admin verifier, derive ownership only from its `VerifiedFirebaseIdentity`, check that the ephemeral GitHub token's account ID matches the GitHub provider linked to that Firebase UID, and use the existing shared GitHub client, adapters, analysis services, and Firestore repository. Each GitHub client is closed per request.
- GitHub scope is deliberately limited to `read:user`; the repository picker and checks support public repositories only. Private repositories, org/collaborator access, and writes are not supported. User analysis calls reuse existing validated contracts; no analysis logic is duplicated.
- Added a dashboard request-body cap (1 MiB), stable safe error categories, validation responses that do not echo rejected values, credential-free `.env.example` placeholders, and the local CORS configuration variable. `/health` and FastMCP behavior remain unchanged. Firebase Admin remains optional/lazy; imports and mocked tests do not connect to Firebase.
- Saved reports are explicit and pass through Layer 9's exact report schema, size/depth, credential scanning, project, and verified UID boundaries. History returns bounded report metadata and loads selected report contents separately. No report expiration or deletion is implemented; the Layer 9 retention limitation remains.
- Added `docs/dashboard-authentication.md` with the Firebase Console/GitHub OAuth App callback setup, authorized domains, web/backend environment variables, ADC and least-privilege IAM guidance, public-only scope, data behavior, and manual checkpoint. Updated architecture, contracts, Firebase/GitHub API, README, and development docs where Layer 11 made earlier statements stale.
- Frontend tests (run from `frontend`): `npm test -- --reporter=dot` — **13 tests passed** across 2 files (authentication states, protected routes, loading/empty/error states, secret non-rendering, safe errors, and all six workflow form-to-API paths using mocks).
- Frontend production build (run from `frontend`): `npm run build` — **passed**; Vite produced the production bundle.
- Focused dashboard API tests: `backend\.venv\Scripts\python.exe -m pytest tests\test_dashboard_api.py -q` — **21 passed**.
- Complete backend tests: `backend\.venv\Scripts\python.exe -m pytest -q` — **347 passed**.
- Dependency check: `backend\.venv\Scripts\python.exe -m pip check` — `No broken requirements found.`
- Frontend dependency review found the umbrella Firebase dependency pulled in an unused Firestore/gRPC dependency chain with high-severity audit advisories. It was replaced by the official modular `@firebase/app` and `@firebase/auth` dependencies. `npm install` reported **0 vulnerabilities**, and `npm audit --omit=dev` returned **found 0 vulnerabilities**; no Firebase Firestore web code is used.
- At implementation time, no live Firebase connection, Firebase resource creation, GitHub OAuth sign-in, live GitHub request, or deployment was performed. No application authentication credential was requested or configured by the implementation work.
- Files added: `backend/src/gitnexus/api/dashboard.py`, `backend/src/gitnexus/integrations/github/dashboard_source.py`, `backend/tests/test_dashboard_api.py`, `docs/dashboard-authentication.md`, `frontend/.env.example`, `frontend/src/App.jsx`, `frontend/src/firebase.js`, `frontend/src/api.js`, `frontend/src/App.test.jsx`, `frontend/src/api.test.js`.
- Files modified: `backend/src/gitnexus/api/app.py`, `backend/tests/test_dashboard_api.py`, `frontend/package.json`, `frontend/package-lock.json`, `frontend/vite.config.js`, `frontend/src/main.jsx`, `frontend/src/styles.css`, `.env.example`, `README.md`, `docs/architecture.md`, `docs/contracts-and-security.md`, `docs/development.md`, `docs/firebase-integration.md`, `docs/github-api.md`, and `PROJECT_STATUS.md`.
- Layers 0–10 remain marked VERIFIED; their analyzer, Firebase Admin/Firestore, and MCP implementation contracts were reused rather than rewritten. Layer 12 remains NOT STARTED.
- **Layer 11 is VERIFIED** based on the independent code/security acceptance audit and the subsequent user-reported manual live flow. The user reports successful Firebase GitHub sign-in, GitHub account validation after correcting CORS, public repository discovery, live `repo_health_check` analysis of `shreyes27/ai-codebase-onboarder` with GitHub evidence, and explicit report save followed by its appearance in saved reports/history. This is user-observed evidence, not independently reproduced; no request/response logs or artifacts were found in the repository. The normal protected flow demonstrates that Firebase ID-token verification with revocation checking enabled accepted the session; invalid/expired/revoked-token live rejection was not separately exercised.

### Layer 11 minimal security corrections (2026-11-15)

- Firebase Auth persistence uses the installed modular SDK's `indexedDBLocalPersistence`. GitHub OAuth access tokens remain React-memory-only; they are not stored in Firebase Auth persistence, IndexedDB, localStorage, or sessionStorage. Persistence failures return a generic error without SDK diagnostic text. `docs/dashboard-authentication.md` now states this distinction.
- `DashboardRequestSizeLimit` adds/replaces `Cache-Control: no-store` on every `/api/dashboard/` response, including middleware-generated 413 responses. The public `/health` response is outside this middleware policy. Backend tests assert the header on protected success, auth failures, and oversized requests while checking `/health` does not receive `no-store`.
- GitHub connection state is cleared at the start of an attempted connection and committed only after account validation and repository listing both succeed. Failure clears token, account, repository selection/list, truncation, analysis, and stale notices. Frontend regressions cover account-link mismatch and repository-list failure.
- Settings now always reports Firebase sign-in separately and shows `BACKEND SESSION VERIFIED` only after a protected API response succeeds. The state resets on Firebase auth-state changes, sign-out, and authentication verification failures. Frontend tests cover pending/successful verification, expired-token failure, and sign-out.
- Focused persistence tests verify IndexedDB persistence is configured before observing auth state and that failure messages do not expose SDK details.
- Correction files: `backend/src/gitnexus/api/app.py`, `backend/tests/test_dashboard_api.py`, `frontend/src/App.jsx`, `frontend/src/App.test.jsx`, `frontend/src/firebase.js`, `frontend/src/firebase.test.js`, `docs/dashboard-authentication.md`, and `PROJECT_STATUS.md`.
- Final checks (2026-11-15): from `backend`, `.\\.venv\\Scripts\\python.exe -m pytest -q` — **347 passed** and `.\\.venv\\Scripts\\python.exe -m pip check` — **No broken requirements found**; from `frontend`, `npm test -- --reporter=dot` — **20 passed** across 3 files, `npm run build` — **passed**, and `npm audit --omit=dev` — **found 0 vulnerabilities**.
- Follow-up audit fixes: the FastAPI server-error handler now adds `Cache-Control: no-store` to otherwise unhandled `/api/dashboard/` 500 responses while retaining the generic default 500 response for other paths. The Firebase auth observer error callback now clears backend verification and displays its fixed safe auth-state message.
- Follow-up verification (2026-11-15): from `backend`, `.\\.venv\\Scripts\\python.exe -m pytest -q` — **348 passed**; from `frontend`, `npm test -- --reporter=dot` — **21 passed** across 3 files; `npm run build` — **passed**; `pip check` — **No broken requirements found**; `npm audit --omit=dev` — **found 0 vulnerabilities**. The unhandled dashboard 500 regression asserts status 500, `no-store`, and no exception text; the auth-observer regression asserts the badge clears and the safe message appears.
- Independent final acceptance audit: **PASS**. Layer 11 is VERIFIED. The audit confirmed unhandled dashboard 500 responses include `Cache-Control: no-store`, `/health` remains unchanged, and Firebase auth observer errors clear backend verification and show a safe message. Previous authentication, account matching, token handling, Firestore UID isolation, six analyzer workflows, read-only behavior, and request/report bounds were rechecked. Audit commands: backend `pytest -q` — **348 passed**; frontend `npm test -- --reporter=dot` — **21 passed**; `npm run build` — **passed**; `pip check` — **No broken requirements found**; `npm audit --omit=dev` — **found 0 vulnerabilities**.
- Manual live integration evidence was supplied by the user on 2026-11-16 as recorded above. During the audit, local `FirebaseSettings.from_environment()` loaded a configured project ID, and `google.auth.default()` discovered ADC with no credential values displayed. This confirms local configuration discovery only; Firebase/IAM operations were not independently performed in this audit. Layer 12 remains NOT STARTED.

Layer 2's live authenticated requests were limited to the documented read-only checks and same-host canonical redirect. Layer 3 used mocked GitHub responses only.

## Manual integrations

- **GitHub PAT: VERIFIED.** The token was configured locally in `backend/.env`. `GET /user` returned HTTP 200; the repository route redirected to its canonical resource, which returned HTTP 200. The token was never printed. See `docs/github-api.md` for permissions and redirect behavior.
- No external MCP client connection or Firebase connection has been performed.

Layer 4 required no manual credential checkpoint. The mocked GitHub adapter verification did not use a live GitHub request.

No new Layer 3 manual setup is required.

## Known limitations and unresolved issues

- GitHub resolves the `facebook/react` route to canonical public repository `react/react` (repository ID `10270250`); access to that canonical resource was confirmed.
- The shared client does not automatically retry. It serves GET-only JSON requests and now supports bounded Actions job-log download through a separate unauthenticated HTTPS redirect client.
- Pagination is capped (10 pages by default) and returns `truncated=true` if more results remain; callers must preserve this signal.
- The workspace is not initialized as a Git repository.

Layer 3 limitations:

- Activity is based on a configurable time window and a maximum 20-commit sample from the default branch; it is a descriptive heuristic, not a universal maintenance standard.
- GitHub may truncate recursive trees; the service inspects at most 20,000 tree entries. Missing documentation paths are marked uncertain when the tree is partial; directory evidence is capped at 25 displayed names.
- Language output is limited to 25 values after inspecting up to 1,000 source entries. A report discloses omitted and truncated data.
- Documentation detection is based on selected filename patterns in the recursive tree; it intentionally does not fetch or assess README/document content.
- Optional provider failures yield partial reports; metadata retrieval is required. No live GitHub request was made for Layer 3; output was verified against deterministic repository fixtures and mocked API responses.

Layer 4 limitations:

- Lexical Jaccard similarity can miss paraphrases and flag separate issues that share informative words; threshold values are configurable heuristics, not calibrated universal boundaries. A generic-term filter and two-distinct-term evidence minimum reduce short-title matches but can suppress legitimate one-word duplicates. Negation is retained.
- At most 200 issues, 20,000 pairs, 4,000 description characters and 1,000 title characters per issue, 12 shared terms per field, and 500 candidates are processed/returned. Larger or truncated issue sets may omit candidate pairs.
- The documented benchmark has four fixture records and five explicit negative pairs. Its reproducible fixture result is only a regression check and does not establish general repository accuracy.
- Deleted issues omitted by GitHub cannot be distinguished from issues not returned by the API.

Layer 5 limitations:

- The service analyzes one caller-selected commit; it does not retrieve commit history or select commits.
- At most 300 changed files are supported, with a 200-file default. GitHub's large-diff response can be paginated, but the local file cap can make the report partial.
- Patch text is processed only within the configured per-file and aggregate character limits and is not returned. A missing patch may be binary data or omitted provider data; the service cannot distinguish those cases.
- Directory and extension groups are deterministic path hints, not dependency graphs. No code parsing or runtime/build impact analysis is performed.
- Merge commits are identified by parent count, but changed files are not compared separately against each parent.
- Provider request errors fail the analysis safely instead of returning a partial report.

Layer 6 limitations:

- GitHub job logs are job-level plain text and do not guarantee structured step boundaries; log lines cannot always be attributed to a specific step.
- Log redirects can expire or be unavailable, and redaction is pattern-based rather than a guarantee for every custom secret format. Unavailable logs never support an inferred explanation.
- Deterministic diagnosis rules provide investigation suggestions only; workflow-specific context may be absent, and no root cause is confirmed.
- Bounded runs/jobs/log bytes, excerpts, per-request timeouts, and processing limits can omit older or larger data; the report discloses limits and truncation.

Layer 7 limitations:

- Lexical checks may miss behavior outside their patterns and may flag safe context; safe shell flags, parameterized SQL placeholders, and recognized safe YAML loaders are excluded from their matching rules. Findings remain review prompts, not defect determinations.
- The analyzer does not parse languages, resolve control flow, inspect tests outside the PR, execute code, or establish vulnerability, correctness, or runtime impact. It is not a complete security audit.
- GitHub omits patch text for some files; missing data is disclosed but cannot be identified as binary versus omitted. At most 100 files and 100,000 total patch characters are processed, and GitHub's endpoint has a 3,000-file boundary. Any capped or partial response may miss findings.
- Redaction is pattern-based and cannot guarantee removal of every custom secret format. No accuracy or security-detection metrics are claimed.

Layer 8 limitations:

- Counts cover only the default-branch history returned by GitHub's list-commits endpoint, not every branch or ref. Page and commit caps can truncate the population and all derived distributions/trends.
- GitHub HTTP 409 is ambiguous: it can indicate an empty repository or unavailable history. The service reports `empty_or_unavailable` and does not assert an empty repository.
- Linked GitHub logins are grouped case-insensitively. Unlinked authors are grouped by normalized email, then by name only if email is absent. These groups do not prove real-world identity; distinct emails are never merged by matching names. Unknown identity is unattributed.
- The service includes each unique commit SHA once; merge commits count once using their author metadata. Different repository merge strategies can affect the reported count. Missing committer dates and malformed records are disclosed and can make metrics incomplete.
- Daily/weekly periods are sparse and use committer timestamps in UTC. They report recorded commit volume only, not effort or productivity. Bot status is available only when GitHub explicitly identifies the linked author; it remains unknown otherwise.
- If a provider error interrupts a later page, already decoded pages are retained only as clearly truncated partial results with a safe error category and optional retry hint. A failure before the first usable page raises a safe categorized error. No automatic retry occurs.

Layer 9 limitations:

- Firebase Admin is optional and not installed by this implementation. Real Firebase initialization and Firestore/Auth verification await the manual setup checkpoint; no live provider checks have run.
- Layer 11 protected dashboard routes use the verifier and UID-scoped data repository. The user reports successful live dashboard use and Firestore report save/history; implementation-level invalid/revoked-token handling remains covered by mocked tests, not separate live rejection checks.
- Firestore report storage is explicit and may retain repository evidence, including GitHub author names/emails in contribution reports. A proposed 90-day retention/deletion policy is documented but not implemented; no delete operation or automatic expiry exists. Secret detection is pattern-based and not comprehensive.
- Firestore has no application-deployed rules file; manual setup must select Production mode. Admin SDK requests bypass Firestore Security Rules and rely on IAM plus the backend UID/project boundary.

## Exact next authorized action

- Layer 11 is VERIFIED by independent acceptance audit and is supported by the user-reported manual live flow documented in `docs/dashboard-authentication.md`. This audit did not repeat provider requests or Firestore writes; repository logs/artifacts do not independently capture the reported flow. No external MCP client connection or deployment was performed. Layer 12 has not started.
- Do not start Layer 12 without explicit user approval. Layers 0–10 remain VERIFIED and Layer 12 remains NOT STARTED.
