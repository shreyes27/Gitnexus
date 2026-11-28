# `duplicate_issue_detector` contract and limitations

Layer 4 implements `duplicate_issue_detector` as an independent reusable core service. It uses deterministic text similarity; no LLM or AI dependency is required. A flagged item is always a **potential duplicate candidate**, never a confirmed duplicate.

## Input

Core type: `gitnexus.core.contracts.duplicate_issues.DuplicateIssueRequest`. Canonical callable: `gitnexus.core.services.duplicate_issue_detector.duplicate_issue_detector(request, source)`.

```json
{
  "owner": "acme",
  "repository": "ledger",
  "similarity_threshold": 0.65,
  "max_issues": 200,
  "max_comparisons": 10000
}
```

- `owner`: ASCII GitHub owner name, 1–39 characters; alphanumeric first and last character, letters/digits/hyphens only.
- `repository`: ASCII repository name, 1–100 characters; letters/digits/periods/underscores/hyphens; `.` and `..` are rejected.
- `similarity_threshold`: inclusive float from 0 to 1; default `0.65`.
- `max_issues`: requested and returned issue sample limit, integer 1–200; default 200. GitHub pagination can fetch at most 100 entries per page, so the final page may return a bounded excess which the adapter trims and reports as truncation.
- `max_comparisons`: maximum pair comparisons, integer 1–20,000; default 10,000. At most 500 candidates are returned.

Malformed input raises `ValueError`. Provider failures become `DuplicateIssueError` with a safe stable category and optional retry hint. The service does not include provider response bodies in errors.

## Output

`DuplicateIssueReport.to_dict()` returns a JSON-compatible object:

```text
tool: "duplicate_issue_detector"
repository: requested owner/repository
similarity_threshold: effective threshold
issues_considered: valid issue entries after exclusions
comparisons_performed: actual bounded pair count
comparison_limit / issue_limit: configured caps
candidates[]:
  issue_number / issue_url
  compared_issue_number / compared_issue_url
  similarity_score: combined score in [0, 1]
  title_similarity: title token Jaccard score
  description_similarity: description score, or null when either description is absent
  evidence[]: field, similarity, shared normalized terms, explanation
  explanation: explicit potential-candidate language and threshold reason
source_endpoint: /repos/{owner}/{repo}/issues?state=all
pages_fetched / truncated / limitations
```

Each pair is emitted once in ascending issue-number order, never against itself. Candidate output is sorted by descending score, then issue numbers. Pull requests (GitHub issue-list entries containing `pull_request`), deleted, malformed, and duplicate-number entries are excluded. An issue with no description remains comparable by title; descriptions are not treated as empty matching text.

## Similarity method

1. Normalize text using Unicode NFKC, then `casefold()`.
2. Extract Unicode alphanumeric word tokens; punctuation and underscores are separators. Tokens are compared as sets, so repeated words do not increase weight. Remove the fixed low-information set `a an and are as at be been being but by can could did do does for from had has have if in into is it its may might of on or our should so than that the then this those to too under until was we were what when where which who will with would you your issue issues bug bugs error errors problem problems failure failures fail fails failed broken`. Negation terms such as `no` and `not` are deliberately retained because they can change the reported behavior. There is no stemming, embedding, or semantic model.
3. For each field, calculate Jaccard similarity: `|shared tokens| / |union tokens|`. Empty token sets have similarity 0.
4. When both descriptions are present and nonblank, combine as `0.7 * title_similarity + 0.3 * description_similarity`. If either description is absent/blank, use title similarity alone.
5. Require at least two distinct shared terms across title and description evidence; one-word/generic matches alone are insufficient. Return a potential candidate when the combined score is greater than or equal to the configured threshold and this evidence minimum is met. Evidence includes the per-field scores and up to the first 12 sorted shared terms for each field.

The default threshold is a user-configurable starting point, not a calibrated universal boundary. Set it higher for fewer, closer textual candidates or lower to surface broader review candidates. The generic token filter and two-term evidence minimum reduce matches from short boilerplate titles, but can also suppress legitimate one-word matches. Shared vocabulary does not prove the reports describe the same defect; different wording can also describe the same issue and be missed.

## GitHub boundary, pagination, and limits

The provider-neutral `DuplicateIssueDataSource` port is implemented by `GitHubDuplicateIssueSource`. The adapter calls only the existing `GitHubClient.paginate()` method; the core service has no HTTP or GitHub dependency. It requests read-only `GET /repos/{owner}/{repo}/issues?state=all`, with up to 100 entries per page and at most two pages for the 200-issue maximum. GitHub's `Link` pagination, configured client timeout, auth, rate-limit detection, and safe errors stay in the existing client. Fine-grained tokens need **Issues: read-only** for issue data, plus the existing required Metadata permission for repository selection/access; no write permission is needed. See [github-api.md](github-api.md) for the project's endpoint permission plan.

Hard processing bounds: 200 issues fetched/returned, 20,000 issue pairs, 4,000 description characters and 1,000 title characters considered per issue, at most 12 shared terms per evidence field, and 500 returned candidates. Token sets are built once per issue rather than repeatedly for every pair. The service marks truncated samples/comparisons and lists the applicable caps. Fetching and pair processing are sequential and deterministic. This does not guarantee coverage of all issues when the repository exceeds the sample limit.

Rate limits, authentication/permission failures, timeouts, pagination failures, malformed JSON, and other provider failures are translated through the adapter to safe provider-neutral data errors and then to `DuplicateIssueError`. The core reports retry guidance for a rate limit and does not retry or make extra calls. A GitHub issue-list response that omits a deleted issue cannot be distinguished from an issue that was never returned; explicit deleted-state entries and malformed records are skipped. Private repository visibility remains determined by the user's configured GitHub authorization.

## Benchmark fixture

`backend/tests/fixtures/duplicate_issue_benchmark.json` contains four fixed issue records: one expected candidate pair and five expected non-candidate pairs at threshold `0.5`. `test_documented_benchmark_expected_candidates` runs the implementation against this fixture and calculates precision and recall from the explicit pair labels. This is a tiny deterministic regression fixture, not representative validation of GitHub repositories or a claim of general detection accuracy. The test asserts the observed fixture result; broader quality claims are not made.

## Limitations

- Text overlap is lexical, not semantic. It can miss paraphrases and flag separate reports that share common terms.
- Descriptions can contain templates, logs, or quoted material that dominate lexical overlap.
- Results depend on the selected threshold and the bounded set returned by GitHub; omitted issues cannot be compared.
- A candidate is only a prompt for human review. The service never confirms, closes, links, or modifies issues.
- No issue labels, comments, code, embeddings, LLM, persistence, API route, MCP tool, Firebase, OAuth, dashboard, or deployment behavior is implemented in Layer 4.
