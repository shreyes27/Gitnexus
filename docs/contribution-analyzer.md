# Contribution analyzer (Layer 8)

`contribution_analyzer` is a deterministic summary of commit records returned for a repository's default-branch history. It describes recorded activity only. Commit counts do **not** measure lines changed, effort, quality, ownership, productivity, skill, seniority, or importance. The service does not rank personal performance or infer individual characteristics.

## Architecture and service contract

The reusable core entry point is `gitnexus.core.services.contribution_analyzer.contribution_analyzer(request, source)`. It depends on the provider-neutral `ContributionDataSource` protocol, which supplies a bounded `ContributionCommitPage`. The GitHub adapter, `GitHubContributionSource`, delegates HTTP, pagination, timeout behavior, and provider errors to the existing `GitHubClient`.

### Request

`ContributionRequest` requires an owner, repository, timezone-aware `since` and `until` datetimes, and accepts:

| Option | Default | Hard maximum |
|---|---:|---:|
| Bucket | `week` | `day` or `week` |
| Commits | 500 | 1,000 |
| Pages | 5 | 10 |
| Top identity groups | 10 | 25 |
| Unlinked author detail groups | 50 | 200 |
| Processing/request timeout | 30 seconds | 120 seconds |

The analysis window must be positive, at most 365 days, and fall within GitHub's supported commit-filter date range (1970–2099). Timestamps require whole-second precision. Inputs may use any timezone; they are converted to UTC before requests and reporting.

### Report

`ContributionReport` identifies the repository and window, timestamp and bucket semantics, observed commit total, completeness flags, contributor populations, distributions, activity periods and high/low observed periods, merge and duplicate counts, missing/malformed data counts, source endpoint, pages and limits, and limitations. A provider failure before a complete bounded page result is available raises `ContributionAnalysisError` with a sanitized category and optional retry guidance. Successfully returned but truncated pages produce partial reports. GitHub's HTTP 409 conflict for the commit list is represented as `empty_or_unavailable`, not asserted to mean an empty repository.

Contributor records expose `identity_type`, GitHub login (if linked), GitHub's explicit author `type` as `is_bot` when consistently available, commit author names and emails (when returned), count, percentage of all observed unique in-window commits, up to 20 evidence SHAs, and whether that evidence list was clipped. Bot status is never inferred from a login suffix or author name; missing or inconsistent types yield `null`. `top_contributors` ranks known identity groups together and labels unlinked metadata groups distinctly; it does not assert that an unlinked metadata group is a verified person. `contributors` lists all linked GitHub logins, while `unlinked_author_groups` is a separately capped detail list. The “other” aggregates cover identity groups outside the top list. Unknown author identity contributes to the unattributed count, not to a fabricated contributor.

## Metric definitions and policies

- **Observed commit count:** unique records with a full 40- or 64-character hexadecimal commit SHA returned by the default-branch commits endpoint, with a valid committer timestamp in `[since, until)`. Abbreviated/malformed SHAs and malformed records are excluded and make completeness false. Duplicate SHA records are ignored after the first returned record. A commit without a committer timestamp is excluded from the in-window count and disclosed.
- **Contributor commit count:** one count per observed commit, assigned using the commit's author identity, not committer identity. A linked GitHub login is grouped by case-insensitive login and rendered using a stable casing choice. When no linked login exists, author metadata is grouped by normalized email; only when email is absent is normalized author name used. The service never merges an email-only identity with a login, or different emails because their names match. These are metadata groups, not verified real-world people. Committer name/email do not participate in contributor attribution; only the committer timestamp is used for window membership and activity buckets. A missing committer date excludes that record from observed metrics, while missing committer identity does not replace or alter its author attribution.
- **Distinct contributors observed:** number of linked login groups plus unlinked metadata groups among valid, unique, in-window commits. Commits without usable author identity are not included in this number and are reported as unattributed. This count is complete only when the included commit population and identity data are not truncated or malformed.
- **Distribution percentage:** `identity group commit_count / total observed unique in-window commits * 100`, rounded to six decimal places. Unattributed commits also get a percentage against that same denominator. Top contributors rank all known identity groups by count, then linked login groups before unlinked metadata groups on ties, then case-insensitive identity fields. Remaining linked identities and remaining unlinked groups have separate aggregate summaries. `contributors` lists all linked identities; `unlinked_author_groups` lists at most its configured detail limit.
- **Activity periods:** each observed commit is placed into a UTC day or Monday-to-Monday UTC week based on `committer.date`. Periods are emitted only when at least one valid commit was observed; missing dates are never filled with zero-activity records. The first and last period boundaries are clipped to the requested window. Highest activity returns all observed periods tied for the largest nonzero count. Lowest nonzero activity returns all observed periods tied for the smallest nonzero count. These describe recorded commit volume, not productivity.
- **Merge commits:** records with more than one valid parent are counted as merge commits and included once by SHA. Their attribution uses the commit author metadata returned for the merge commit; parent commits are not expanded or re-attributed. Missing or malformed parent information is counted as unknown merge status.
- **Duplicate commit records:** duplicate SHA values are ignored after their first occurrence, and the ignored count is disclosed. API order determines which record is retained if duplicate records disagree; GitHub's commit list is expected to identify one immutable record per SHA. Contributor display metadata is sorted deterministically, and the bounded evidence SHA sample retains the lexically smallest observed SHAs so output does not vary with page ordering.

## Time and pagination semantics

The analysis window is UTC `[start, end)`: the start instant is included and the end instant excluded. The API adapter sends GitHub's `since` filter one second before the requested start (except at the earliest supported 1970 boundary) to account for the endpoint's “after” filter wording, then the core reapplies the exact requested boundary. It sends `until` at the requested end. GitHub list-commits filters use ISO-8601 timestamps and the commit timestamp fields; see [GitHub REST endpoints for commits](https://docs.github.com/en/rest/commits/commits).

Requests use `GET /repos/{owner}/{repo}/commits`, default branch, `per_page` up to 100, and a page cap limited by both request options and the commit limit. `Link` pagination is followed only through `GitHubClient`. `truncated=true` is preserved. The shared client does not retry after rate limits; rate-limit errors include a retry hint and no uncontrolled follow-up calls occur. If a later page fails after earlier pages were decoded, the client attaches those pages to the safe error as an explicitly incomplete result; the adapter returns those records with the sanitized provider category and retry hint. The report calculates only from returned pages and marks all relevant completeness fields false. A failure before the first usable page remains a safe domain error. The adapter maps HTTP 409 with no prior pages to ambiguous `empty_or_unavailable` history without exposing the provider body. Authentication, permission, not-found, timeout, transport, malformed response, and pagination failures use safe provider-neutral categories.

The endpoint requires **Contents: read** for fine-grained tokens; public repository data may be available without authentication. Repository access remains governed by GitHub visibility and the credential's access. No write permission or mutation endpoint is used.

## Completeness and limitations

- A capped page set makes commit counts, contributor distribution, and activity trends partial. The report does not claim the entire repository contributor population unless the returned history is complete for the selected endpoint/window.
- GitHub's list commits endpoint is history from the repository's default branch unless a `sha` is supplied. This service does not query every branch, all refs, or the contributors statistics endpoint.
- GitHub may return an unlinked author (`author: null`) while still providing raw commit author name/email. Email and names may be missing, inconsistent, private/no-reply addresses, shared, or changed. Metadata grouping cannot establish that two records belong to the same person or different people.
- Commits without committer timestamps cannot be placed in the window. Malformed records and identity fields are excluded or counted as unattributed with a limitation.
- GitHub HTTP 409 indicates a conflict and can occur when history is unavailable; this service does not equate it with a proven empty repository.
- Activity buckets are sparse and contain only observed periods. Higher/lower volume does not imply productivity, effort, quality, or value.
- Merge commits are included as records, so a repository's merge strategy affects counts. The service does not compare against parent histories or eliminate changes that may also exist in parent commits.
- The service makes no performance or accuracy claims. It performs no live calls in automated tests.

## Example interpretation

A result with 12 observed commits, 2 GitHub login groups, 1 unlinked email group, and 1 unattributed commit means the endpoint returned 12 unique in-window commit records. It does not mean exactly three people contributed or that those people performed a measured amount of work. If the report is truncated, even those observed groups may not represent all contributors in the selected default-branch history.
