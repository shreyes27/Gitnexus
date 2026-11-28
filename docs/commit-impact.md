# `commit_impact_analyzer` contract and limitations

Layer 5 implements one independent, reusable core service: `commit_impact_analyzer`. It uses deterministic metadata and changed-path rules. It does not infer runtime dependency effects, code execution effects, or that a feature is broken.

## Input

Core type: `gitnexus.core.contracts.commit_impact.CommitImpactRequest`. Canonical callable: `gitnexus.core.services.commit_impact_analyzer.commit_impact_analyzer(request, source)`.

```json
{
  "owner": "acme",
  "repository": "ledger",
  "commit_sha": "0123456789abcdef0123456789abcdef01234567",
  "max_files": 200,
  "max_patch_chars_per_file": 4000,
  "max_total_patch_chars": 40000
}
```

- `owner`: ASCII GitHub owner, 1–39 characters, alphanumeric at both ends, letters/digits/hyphens only.
- `repository`: ASCII repository name, 1–100 characters, letters/digits/periods/underscores/hyphens; `.` and `..` are rejected.
- `commit_sha`: 7–64 hexadecimal characters; the returned full SHA must match the requested prefix.
- `max_files`: 1–300 changed-file entries, default 200.
- `max_patch_chars_per_file`: 1–10,000 characters, default 4,000.
- `max_total_patch_chars`: 1–100,000 characters, default 40,000.

Invalid request fields raise `ValueError`. Provider failures are exposed as `CommitImpactError` with a stable safe category and optional rate-limit retry hint; provider response bodies are not included.

The request analyzes exactly one identified commit. It does not fetch a commit-history list or choose a commit on the caller's behalf.

## Output and evidence

`CommitImpactReport.to_dict()` is JSON-compatible and contains:

```text
tool: "commit_impact_analyzer"
repository, commit_sha, commit_url, bounded commit message
author_date, committer_date, parent_shas, is_merge_commit
commit_additions / commit_deletions / commit_changes: nullable statistics
directly_changed_files[]:
  path, previous_path, status, additions, deletions, changes
  extension, top-level directory, patch_status
potentially_impacted_areas[]:
  kind: directory | extension
  name, classification: "potentially_impacted_area"
  commit_sha, commit_url, file_count, evidence[], explanation
source_endpoint, pages_fetched (changed-file pages), file_limit, files_available, files_truncated
limitations[]
```

Each area evidence entry identifies the changed path (and old path for a rename), status, and available file statistics. Every area also carries the commit SHA and URL. Directly changed files are separate from inferred groupings. Explanations say the grouping is path-based and does not establish runtime, dependency, or execution impact.

## GitHub source boundary

The core depends on the provider-neutral `CommitImpactDataSource` protocol. `GitHubCommitImpactSource` delegates requests and pagination to the existing `GitHubClient` and maps its safe errors into provider-neutral categories. The adapter uses read-only `GET /repos/{owner}/{repo}/commits/{sha}` and needs the repository's **Contents: read-only** permission.

GitHub returns commit metadata and changed-file entries from this endpoint. Its documentation states that large commit file lists include pagination links beyond the first 300 files, up to 3,000. The adapter retains metadata from the JSON response and invokes the shared bounded paginator when it reaches that boundary. For a commit with fewer than 300 entries, the response is already within GitHub's documented first-page boundary. [GitHub REST commit endpoint documentation](https://docs.github.com/en/rest/commits/commits#get-a-commit)

The existing client owns authentication, HTTPS requests, timeouts, pagination-link validation, and safe errors. `pages_fetched` counts changed-file pages, not the separate metadata request. The adapter performs one metadata request and, only at the 300-file boundary, up to `ceil(max_files / 100)` additional paginated requests. It makes no write requests and does not retry automatically.

## Deterministic analysis rules

- Commit metadata reports the returned SHA, message, dates, parents, merge classification, and available aggregate statistics. The message is capped at 4,000 characters; parent evidence is capped at 20 SHA values.
- GitHub status `removed` is represented as directly changed status `deleted`; `added`, `modified`, `renamed`, `copied`, and `changed` are retained.
- A path is grouped under its first directory component, or `[repository root]` when it has no directory. Extension groups use the lowercased final filename suffix; dotfiles with no additional suffix use `[no extension]`.
- Rename evidence preserves `previous_filename`; the old and new paths contribute to their respective directory and extension groupings.
- If GitHub omits `previous_filename` for a `renamed` entry, the report retains the current path and explicitly discloses that the old path is unavailable.
- Every changed file belongs to path-based potential areas only. These groups describe where the commit changed files; they do not traverse imports, build graphs, dependency manifests, or runtime behavior.

## Limits and incomplete data

- At most 300 files are returned; the default request processes at most 200. More files or a provider pagination cap set `files_truncated` and add a limitation.
- Paths are limited to 1,024 characters and reject absolute paths, traversal components, backslashes, and control characters. Commit URLs are HTTPS and capped at 2,048 characters.
- Patch content is never returned. The adapter processes at most the configured characters per file and aggregate; report `patch_status` is `available`, `truncated`, or `not_returned`. GitHub omits patches for binary files and may omit them for other reasons, so the service does not label a missing patch as definitely binary.
- Per-file additions/deletions/change counts and commit-level statistics are nullable when GitHub does not provide them, and the report adds a limitation when any are unavailable. Malformed file entries are excluded and disclosed. Missing file lists are reported as unavailable, not as proof that no files changed.
- Merge commits are identified from multiple parent SHAs. The service reports GitHub's returned file view and does not compare the change separately against each parent.
- Rate limits, authentication/permission errors, missing commits, timeouts, pagination failures, malformed JSON, and other provider errors produce safe errors. The service does not return a partial impact report after the source request fails.
- Large diffs may have patches omitted or truncated by GitHub; a path and its status can still be present without patch text. The analysis uses paths and statistics, not patch semantics.

## Known limitations

- A directory or extension grouping is an organizational hint, not proof that all code in that area is affected.
- Renames may show different old/new directory and extension groups, while file-level counts still count one changed file.
- GitHub may cap changed-file details; `files_truncated` and limitations must be considered before interpreting the result.
- The service does not parse source code, discover imports, evaluate build/runtime graphs, or assert regressions or broken behavior.
- No LLM, AI dependency, commit mutation, CI diagnosis, persistence, API route, MCP tool, Firebase, OAuth, dashboard, or deployment functionality is part of Layer 5.
