# GitHub REST API client and PAT checkpoint

This Layer 2 note records the read-only REST calls anticipated by the six analysis layers. The table remains a permission reference; service implementation status is tracked in `PROJECT_STATUS.md`. The Layer 2 manual PAT checkpoint was completed with read-only authentication and repository access checks. The shared client performs GET-only JSON requests and bounded, safe Actions job-log downloads. Layer 7 retrieves PR metadata and changed files through that shared client.

## Planned endpoint map

| Planned service | Read-only REST endpoints | Fine-grained repository permission |
|---|---|---|
| `repo_health_check` | `GET /repos/{owner}/{repo}`; `GET /repos/{owner}/{repo}/readme`; `GET /repos/{owner}/{repo}/contents/{path}` or `GET /repos/{owner}/{repo}/git/trees/{tree_sha}?recursive=1`; `GET /repos/{owner}/{repo}/languages`; optionally `GET /repos/{owner}/{repo}/commits` | Metadata: read for repository metadata/languages; Contents: read for README, structure, and commits |
| `duplicate_issue_detector` | `GET /repos/{owner}/{repo}/issues?state=all`; paginate with `per_page` and `page`; exclude entries containing `pull_request` when considering issues | Issues: read |
| `commit_impact_analyzer` | `GET /repos/{owner}/{repo}/commits/{ref}`; optionally `GET /repos/{owner}/{repo}/compare/{basehead}` | Contents: read |
| `ci_failure_diagnoser` | `GET /repos/{owner}/{repo}/actions/runs`; `GET /repos/{owner}/{repo}/actions/runs/{run_id}/jobs`; `GET /repos/{owner}/{repo}/actions/jobs/{job_id}/logs` | Actions: read |
| `pr_review_analyzer` | `GET /repos/{owner}/{repo}/pulls/{pull_number}`; `GET /repos/{owner}/{repo}/pulls/{pull_number}/files` (one bounded page; patch fields included) | Pull requests: read |
| `contribution_analyzer` | `GET /repos/{owner}/{repo}/commits?since={UTC}&until={UTC}` with bounded `per_page`/`page` pagination; uses the default-branch commit list and its linked/raw author metadata | Contents: read |

The endpoint permissions above follow GitHub's [fine-grained token permission reference](https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens) and the endpoint documentation for [repositories](https://docs.github.com/en/rest/repos/repos), [contents](https://docs.github.com/en/rest/repos/contents), [issues](https://docs.github.com/en/rest/issues/issues), [pull requests](https://docs.github.com/en/rest/pulls/pulls), [commits](https://docs.github.com/en/rest/commits/commits), and [Actions runs/jobs/logs](https://docs.github.com/en/rest/actions/workflow-runs). Public repository GET requests may be available without a token; private repository data requires the caller to have access and grant the token access.

## Minimum token permissions

For the combined planned endpoint set, create a **fine-grained personal access token** limited to only the repository or repositories you intend to analyze. Grant these repository permissions as **Read-only**:

- **Metadata: Read-only** — repository metadata and language data. GitHub requires repository metadata access for fine-grained repository access.
- **Contents: Read-only** — README and file/tree structure, commit details, commit history, and comparison data.
- **Issues: Read-only** — issue lists and issue content for candidate comparison.
- **Pull requests: Read-only** — pull request metadata and changed-file lists.
- **Actions: Read-only** — workflow runs, jobs, and eligible log retrieval.

No write permission, organization permission, account permission, or broad classic `repo` scope is required for the documented read-only request set. Fine-grained token availability and organization approval policies can limit access; a pending organization approval does not establish repository access. The GitHub endpoint permission reference is authoritative if GitHub later reports a missing permission.

## Client behavior

- Base API: `https://api.github.com`.
- Headers: `Accept: application/vnd.github+json`; `X-GitHub-Api-Version: 2026-03-10`; `Authorization: Bearer …` only when a token is configured. The API version is pinned explicitly per GitHub's [versioning guidance](https://docs.github.com/en/rest/about-the-rest-api/api-versions).
- Timeout: 10 seconds by default, configurable per client, with an enforced maximum of 120 seconds.
- Pagination: reads GitHub's `Link` response header and follows only `next` links on the configured API origin. Requests ask for at most 100 results per page. The client fetches at most 10 pages by default and returns `truncated=true` when more pages remain; callers must not treat capped results as complete.
- Rate limits: HTTP 429, primary-limit 403 (`X-RateLimit-Remaining: 0`), explicit `Retry-After`, and recognized secondary-limit responses become `GitHubRateLimitError`. It carries retry guidance from `Retry-After` or `X-RateLimit-Reset`, with GitHub's one-minute wait guidance as fallback for a secondary limit without a header. The client does not sleep or retry automatically. See GitHub's [rate-limit guidance](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api).
- Errors: 401 authentication, 403 permission, 404 missing or not visible, rate limits, timeout, transport failure, other non-success status, malformed JSON, and unsafe pagination links map to distinct safe exceptions. Response bodies are not copied to exception messages. A request ID may be attached for local diagnosis. No stack trace or credential is returned by the planned verification command.
- Redirects: ordinary API requests follow at most three 301/302/303/307/308 redirects, only over HTTPS to the exact `api.github.com` origin. For Actions job logs, `get_log_text()` accepts only an absolute HTTPS download location, downloads it through a separate client without GitHub Authorization headers, does not follow a second redirect, and streams no more than the caller's byte cap. The temporary URL is not returned. See the [job-log endpoint behavior](https://docs.github.com/en/rest/actions/workflow-jobs).

During Layer 2 live verification, GitHub returned `301 Location: https://api.github.com/repositories/10270250` for `/repos/facebook/react`; the canonical resource returned HTTP 200 with `full_name=react/react` and `private=false`. Thus the old slug resolves to the public canonical repository `react/react` (repository ID `10270250`).

The client is read-only by construction: it exposes GET only. There are no writes, retries, or implicit token validation against a live service in this layer.

The PR review adapter requests at most 100 changed files in one page, caps patch characters before passing data to the core, and preserves pagination truncation. GitHub's changed-files endpoint has a 3,000-file boundary; the analyzer reports incomplete coverage rather than implying a complete review. See [PR review analyzer contract and limitations](pr-review-analyzer.md).

The contribution analyzer uses only the bounded default-branch commit list endpoint with `since`/`until` UTC bounds and the existing client's pagination. If a later page fails, previously decoded pages may be returned only as explicitly truncated partial data with a sanitized error category; no retry is performed. See [contribution analyzer contract and metric definitions](contribution-analyzer.md).

The Layer 11 dashboard adds read-only account/repository context calls through the same client: `GET /user`, `GET /users/{login}/repos` (up to five pages of 100), and `GET /repos/{owner}/{repo}` to validate a selected repository before saving it. The Firebase GitHub provider requests `read:user` only, so this flow supports public repositories; it does not request GitHub write permissions or the broader private-repository `repo` scope. See [dashboard authentication setup](dashboard-authentication.md) for account binding and the manual OAuth checkpoint.

## Manual setup required — GitHub PAT

**Why:** an authorized, least-privilege credential is needed to verify access to a repository that is not public. Mock tests are complete before this checkpoint; no real authenticated integration request has been sent.

**Recommended token:** a fine-grained personal access token, restricted to selected repositories and the read permissions listed above. GitHub recommends fine-grained tokens where possible; organization owners may require approval. See [GitHub's token management instructions](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens).

**Official settings URL:** [https://github.com/settings/personal-access-tokens/new](https://github.com/settings/personal-access-tokens/new)

**Dashboard steps:**

1. In GitHub, click your profile picture → **Settings** → **Developer settings** → **Personal access tokens** → **Fine-grained tokens** → **Generate new token**.
2. Give the token a descriptive name and choose the shortest expiration permitted by your own requirements or organization policy.
3. Select the account or organization that owns the repository as **Resource owner**. Under **Repository access**, choose **Only select repositories** and select only the repository you will use for verification (and any additional repositories you explicitly intend to analyze).
4. Under **Repository permissions**, set **Contents: Read-only**, **Issues: Read-only**, **Pull requests: Read-only**, and **Actions: Read-only**. Confirm **Metadata: Read-only** is present. Leave all write permissions and all organization/account permissions unset.
5. Generate the token and copy it directly into the local file below. If GitHub marks an organization token as pending, ask that organization's administrator to approve it before requesting verification.

**Environment variable:** `GITHUB_TOKEN`.

**Exact local file:** `E:\GitNexus\backend\.env`. Create it locally if absent, and add `GITHUB_TOKEN=` followed by the token value. This `.env` file is ignored by Git. `.env.example` lists the variable name only; never put the token value there, commit it, print it, or paste it into Codex chat.

**After configuring it, tell Codex that local setup is complete.** The safe verification procedure, after that confirmation, will be:

```powershell
Set-Location 'E:\GitNexus\backend'
$Owner = 'your-repository-owner'
$Repo = 'your-selected-repository'
.\.venv\Scripts\python.exe -m gitnexus.integrations.github.verify $Owner $Repo
```

The command makes two read-only requests: `GET /user` to identify the authenticated account and `GET /repos/{owner}/{repo}` to confirm the selected repository is visible. The fine-grained token needs no extra permission for `GET /user`; repository visibility is governed by the selected repository and the read permissions above. Success prints the account login, repository full name, and whether GitHub marks that repository private. It never prints or logs the token. No verification request is run until you confirm the local setup.

**Do not paste any secret into chat.** Keep the token in the ignored local `backend/.env` file or an approved local secret manager.
