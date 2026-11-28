# `repo_health_check` contract and limitations

Layer 3 implements one reusable core service: `repo_health_check`. It returns transparent observations and evidence; it does not calculate or imply a universal repository health score. There is no API route, MCP tool, Firebase persistence, OAuth flow, or dashboard integration in this layer.

## Input

Core type: `gitnexus.core.contracts.repo_health.RepoHealthRequest`. Canonical callable: `gitnexus.core.services.repo_health_check.repo_health_check(request, source, *, as_of=None)`.

```json
{
  "owner": "octo",
  "repository": "widget",
  "activity_window_days": 365
}
```

- `owner`: required ASCII account or organization name, 1–39 characters, letters/digits/hyphens, with an alphanumeric first and last character.
- `repository`: required ASCII name, 1–100 characters, letters/digits/periods/underscores/hyphens; `.` and `..` are rejected.
- `activity_window_days`: integer from 1 through 3650; defaults to 365. This explicit, configurable window is used only to describe observed commit recency.
- The caller must already have authorized access through its configured GitHub context. Repository names are identifiers, not authorization.

Invalid input raises `ValueError`. Required repository metadata failures raise `RepositoryHealthError` with a stable `category` (`authentication_required`, `not_found`, `permission_denied`, `rate_limited`, `timeout`, `transport_error`, `pagination_error`, `invalid_response`, or `provider_error`) and optional `retry_after_seconds`. Optional sources may additionally report `empty_or_unavailable` for an HTTP 409, `missing_default_branch` when metadata has no default branch, or `invalid_default_branch` when its branch value exceeds the service bound or contains control characters. Messages are safe and do not include provider response bodies or credentials.

## Output

Core type: `gitnexus.core.contracts.repo_health.RepoHealthReport`; `to_dict()` returns a JSON-compatible representation.

```text
tool: "repo_health_check"
repository: canonical GitHub full name when supplied, otherwise requested owner/name
analyzed_at: UTC ISO-8601 timestamp
activity_window_days: effective configured window
findings[]:
  key: repository_metadata | maintenance_state | readme_presence |
       repository_structure | documentation_presence | language_profile |
       recent_activity
  status: observed | attention | missing | partial | unavailable
  summary: concise interpretation limited to the evidence
  evidence[]: { source: API path, field: observed field, value: observed value }
sources[]:
  endpoint: actual API path, or an adapter-provided planned path when a call is skipped or a branch is unresolved
  status: ok | missing | partial | unavailable
  item_count?: count returned for this bounded response/sample
  truncated: whether a provider or client page/tree cap applies
  error_category?: safe category
  retry_after_seconds?: provider retry hint
limitations[]: partial-data, truncation, or unavailable-source notes
```

Every finding includes endpoint/field evidence, including unavailable observations. `attention` describes only a named signal (for example, an archived repository or a latest commit outside the configured window); it is not an overall quality judgement. No weighted sum or score is returned.

## GitHub data used

The service uses the existing `GitHubClient` through `GitHubRepositoryHealthSource`; the core service has no HTTP or GitHub client dependency and receives endpoint provenance through a provider-neutral data-source protocol. The adapter delegates all requests to the existing client. Calls are GET-only and use the existing client's authentication, timeout, safe error, and redirect behavior:

- `GET /repos/{owner}/{repo}` — canonical identity, default branch, description, timestamps, license, counts, archived/disabled state, and issue/discussion settings.
- `GET /repos/{owner}/{repo}/git/trees/{default_branch}?recursive=1` — README path, root structure, and selected documentation markers. At most 20,000 entries are inspected; the GitHub `truncated` flag and local cap are preserved, and absence of a path is not asserted for partial trees. README presence is derived from paths in this tree. The service deliberately avoids `GET /repos/{owner}/{repo}/readme`, whose response includes the README's encoded content, which the health indicators do not need ([GitHub Contents API](https://docs.github.com/en/rest/repos/contents)).
- `GET /repos/{owner}/{repo}/languages` — GitHub's language byte counts, not treated as a quality measure. At most 1,000 source entries are inspected; at most 25 language entries are returned, with truncation and omitted counts disclosed.
- `GET /repos/{owner}/{repo}/commits?sha={default_branch}` — bounded recent commit sample, two pages maximum at ten commits per page. The latest returned committer date is compared with the configured activity window. The sample cap and page truncation are included in source metadata.

The complete endpoint and minimum-permission plan is in [github-api.md](github-api.md). This service requires the existing read-only repository permissions; it adds no write access.

## Interpretation and limitations

- Metadata values, tree paths, GitHub language byte counts, and commit timestamps are observations from the authorized GitHub API. They may change between calls and may be unavailable due to repository visibility, permissions, or provider state.
- README presence is based on README-like filenames in the inspected tree. An inaccessible or truncated recursive tree does not prove that a README or other documentation files are absent.
- Documentation markers are filename-based signals (`LICENSE`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, and changelog variants). Their presence does not establish that their content is complete or current.
- Root structure counts include only entries returned by GitHub. The list of root directories in evidence is capped at 25 names; a truncated Git tree is reported as partial.
- Activity findings disclose the configured time window and the maximum 20-commit sample. Activity uses only the default branch; the window is a descriptive heuristic, not a maintenance standard, and the sample does not capture issues, releases, branches, or development context.
- Output is bounded: at most 20 commits are sampled, 20,000 tree entries are inspected, 25 languages are returned from at most 1,000 inspected entries, 25 root directory names and 10 paths per documentation marker are included, and repository/request names have explicit length limits.
- GitHub can return incomplete optional data. Failures of optional README/tree/language/commit sources preserve other findings and add a safe source error plus a limitation. Once an optional call is rate-limited, the service makes no further GitHub calls in that analysis and marks remaining sources unavailable with the same retry hint. Failure to retrieve required repository metadata fails the request with a predictable domain error. Rate-limit errors retain the client's retry hint.
- This report is not a security audit, code-quality assessment, project viability judgement, or substitute for human review.
