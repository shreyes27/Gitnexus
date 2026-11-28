# Pull request review analyzer (Layer 7)

`pr_review_analyzer` is a deterministic, read-only review aid. It reports **heuristic prompts for human review**, not confirmed defects and not a complete security audit. It does not execute code, post comments, approve/reject/merge a pull request, or modify repository data.

## Architecture and contract

The reusable core is `gitnexus.core.services.pr_review_analyzer.pr_review_analyzer(request, source)`. It depends only on the provider-neutral `PRReviewDataSource` protocol. The GitHub adapter `GitHubPRReviewSource` delegates metadata retrieval to `GitHubClient.get_json()` and changed-file pagination to `GitHubClient.paginate()`.

Inputs use `PRReviewRequest(owner, repository, pull_number, ...)`. The owner, repository and positive pull number are validated. Configurable request limits have hard maxima:

| Limit | Default | Maximum |
|---|---:|---:|
| Returned PR files | 100 | 100 |
| Patch characters per file | 3,000 | 10,000 |
| Total patch characters | 30,000 | 100,000 |
| Findings | 100 | 200 |
| Processing timeout | 30 seconds | 120 seconds |

The adapter requests one page only (`per_page=max_files`, `max_pages=1`). A next-page link sets `files_truncated`; metadata count mismatches, malformed entries, API failures, and GitHub's 3,000-file endpoint boundary are disclosed. It does not fetch patches from another endpoint or infer omitted patch content. Patch lines are capped at 10,000 per file during parsing. Findings are capped independently from files. The core checks a monotonic processing deadline while traversing files and diff lines; the shared client receives the remaining timeout for each request. If a provider call returns after that deadline, diff analysis is omitted or marked partial instead of producing a complete-looking result. The caller's synchronous provider must honor the supplied timeout to bound its own blocking time.

The `PRReviewReport` contains PR identity and state, base/head SHAs, provider-reported aggregate counts, the returned file summaries, findings, source endpoints, pagination/limit state, safe provider error category, retry guidance, and limitations. Each finding has the PR number and URL, current and prior path for renames, file status, redacted excerpts from the actual patch, severity, confidence, classification (`heuristic`), explanation, and suggested review action. For added lines, `line_number` is the new-file line and `diff_reference` is `new line N`; for removed lines they refer to the original-file line as `old line N`. Evidence side identifies `new` or `old` accordingly. The service does not fabricate line references when a hunk cannot be parsed. A missing patch is `not_returned`; it is not assumed to mean a binary file. Deleted files remain visible as summaries, while only actual returned diff lines can support findings.

Malformed required PR metadata raises a safe `PRReviewError`. A file-list failure returns metadata with no diff-based findings and a sanitized error category. No automatic retry is performed; rate limits include retry guidance, and no extra provider calls follow an error.

## Deterministic review rules

Rules inspect added diff lines for credential-like literals, dynamic evaluation (`eval`/`exec`), shell-enabled process calls, selected unsafe deserialization calls, dynamic SQL construction, and changes mentioning authentication/authorization/input-safety terms. They also flag explicit test skip markers and TODO/FIXME markers in test paths. Broad exception suppression is flagged only when added code shows a broad handler followed by a nearby no-op/empty return. Removed explicit error-handling constructs get a low-confidence review prompt. If source paths are changed without a test-file path in the returned sample, a possible test-coverage indicator is emitted.

These are lexical rules, not language parsers or control-flow/security analyses. Comment-only lines are excluded for code-pattern rules; strings, generated code, wrappers, aliases, safe contexts, project-specific conventions, and language differences can still cause false positives or misses. The test-coverage indicator does not establish that tests are absent: tests may be elsewhere, covered indirectly, or unnecessary. No precision, recall, vulnerability-detection, or performance metric is claimed.

### Severity and confidence

- **Severity**: relative review urgency assigned by a rule, not measured risk. `high` asks for prompt verification (for example, a newly added credential-like value or shell-enabled invocation); `medium` signals behavior with context-dependent risk; `low` is a broad review prompt; `info` records an explicit unfinished-test marker.
- **Confidence**: confidence that the stated lexical pattern appears in the shown diff, not confidence that a defect exists. `high` is a direct marker; `medium` is a recognizable construct whose context matters; `low` is a broad/indirect indicator.

| Finding type | Severity | Confidence |
|---|---|---|
| Credential-like literal | high | medium |
| Shell-enabled process call | high | medium |
| Dynamic evaluation; selected unsafe deserialization | medium for evaluation, high for deserialization | medium |
| Dynamic SQL formatting | medium | low |
| Auth/input-safety term changed | low | medium |
| Broad exception followed by no-op | medium | medium |
| Explicit error-handling line removed | low | low |
| Test skip/disable marker | low | high |
| TODO/FIXME marker in a test path | info | high |
| Source changes without a test-file path in the sample | low | low |

Every finding is labeled heuristic and explains its evidence. Suggested actions ask a reviewer to inspect context or tests. The analyzer never describes a candidate as confirmed vulnerable, broken, or incorrect.

## Data safety and permissions

GitHub calls are read-only:

- `GET /repos/{owner}/{repo}/pulls/{pull_number}` — PR metadata.
- `GET /repos/{owner}/{repo}/pulls/{pull_number}/files` — changed paths, statuses, statistics and patch text.

For a fine-grained token, GitHub documents **Pull requests: read** for listing changed files; metadata retrieval accepts Pull requests: read (Contents: read is another documented option). Repository visibility and organization policy still apply. No write permission is used. See [GitHub REST pull request endpoints](https://docs.github.com/en/rest/pulls/pulls).

Likely GitHub tokens, AWS access key IDs, bearer credentials, quoted or unquoted sensitive assignments (including JSON keys), URL credentials/signatures, ANSI escapes, and PEM private-key material are redacted before evidence or excerpts are returned. Provider error text is not copied into reports; only allowlisted categories and bounded numeric retry hints are returned. Raw patches are not included in the report. Redaction is pattern-based and cannot guarantee recognition of every custom secret format; repository content should still be treated as sensitive input.

## Known limits

- Large PRs may exceed the local 100-file cap or GitHub's 3,000-file response boundary; the report must be treated as partial when truncation is signaled.
- GitHub may omit patch text for binary, very large, or otherwise unavailable diffs. The API response alone does not let this service distinguish those cases.
- Unified diff line references apply only to lines present in the returned patch. Context outside the patch is unavailable.
- A timeout, permission error, rate limit, malformed response, or missing patch can reduce coverage. Partial metadata is not a complete review.
- Findings are deterministic prompts and do not replace code review, tests, static analysis, or a dedicated security audit.
