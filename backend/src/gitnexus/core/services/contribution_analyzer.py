"""Deterministic, bounded contributor and commit-activity summaries."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
import re
import time as monotonic_time
from typing import Any, Protocol
from urllib.parse import urlsplit

from gitnexus.core.contracts.contribution import (
    ContributionCommitPage,
    ContributionContributor,
    ContributionGroup,
    ContributionPeriod,
    ContributionReport,
    ContributionRequest,
)
from gitnexus.core.contracts.errors import ContributionAnalysisError, RepositoryDataError


class ContributionDataSource(Protocol):
    """Provider-neutral port for bounded commit history in a time window."""

    def list_commits(
        self, owner: str, repository: str, *, since: str, until: str,
        max_commits: int, max_pages: int, timeout_seconds: float,
    ) -> ContributionCommitPage: ...


_SHA = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")
_MAX_NAME = 200
_MAX_EMAIL = 254
_MAX_LOGIN = 39
_MAX_SHA_EVIDENCE = 20
_MAX_SOURCE_ENDPOINT = 2_048


def contribution_analyzer(
    request: ContributionRequest, source: ContributionDataSource
) -> ContributionReport:
    """Summarize bounded commits; counts describe recorded activity only."""
    if not isinstance(request, ContributionRequest):
        raise ContributionAnalysisError("invalid_input", "A valid contribution analysis request is required.")
    deadline = monotonic_time.monotonic() + request.processing_timeout_seconds
    since_utc = request.since.astimezone(timezone.utc)
    until_utc = request.until.astimezone(timezone.utc)
    try:
        page = source.list_commits(
            request.owner,
            request.repository,
            # GitHub's `since` filter is phrased as strictly after; fetch one
            # second early, then apply the exact inclusive lower bound below.
            since=(since_utc - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
            if since_utc > datetime(1970, 1, 1, tzinfo=timezone.utc)
            else since_utc.isoformat().replace("+00:00", "Z"),
            until=until_utc.isoformat().replace("+00:00", "Z"),
            max_commits=request.max_commits,
            max_pages=request.max_pages,
            timeout_seconds=_remaining(deadline),
        )
    except RepositoryDataError as error:
        raise ContributionAnalysisError(
            _safe_category(error.category),
            "Commit activity could not be retrieved.",
            retry_after_seconds=_safe_retry_after(error.retry_after_seconds),
        ) from None
    except Exception:
        raise ContributionAnalysisError("provider_error", "Commit activity could not be retrieved.") from None
    if not _valid_page(page, request):
        raise ContributionAnalysisError("invalid_response", "Commit provider returned invalid bounded data.")

    limitations = [
        "Commit counts describe commits recorded in the selected repository history; they do not measure lines of code, effort, quality, ownership, productivity, skill, seniority, or importance.",
        "Activity dates use the commit's committer timestamp, interpreted in UTC; the requested window includes its start and excludes its end.",
        "Commit author metadata can be unlinked or incomplete. Unlinked records are grouped only by normalized email, or by normalized name when email is absent; this does not prove identity.",
        "Merge commits are included once per unique commit SHA and attributed to the commit author metadata GitHub returned; a merge commit is not expanded into its parents' contributions.",
    ]
    if page.truncated:
        limitations.append("Commit history was truncated by the configured commit/page limit; contributor populations and activity counts are incomplete.")
    if page.history_status == "empty_or_unavailable":
        limitations.append("GitHub did not provide commit history (HTTP 409); the repository may be empty or history may otherwise be unavailable. Empty history is not asserted as fact.")
    if page.provider_error_category:
        limitations.append(
            f"Pagination stopped after {page.pages_fetched} completed page(s) due to {page.provider_error_category}; "
            "the report contains only safe partial results and is incomplete."
        )

    seen: set[str] = set()
    records: list[dict[str, Any]] = []
    duplicates = malformed = malformed_identity = missing_dates = 0
    merge_count = merge_unknown = 0
    deadline_exceeded = False
    if monotonic_time.monotonic() >= deadline:
        deadline_exceeded = True
        limitations.append("Processing time limit expired after history retrieval; no commit records were analyzed.")
    for index, raw in enumerate(page.items):
        if deadline_exceeded:
            break
        if index % 32 == 0 and monotonic_time.monotonic() >= deadline:
            deadline_exceeded = True
            limitations.append("Processing time limit reached; remaining commit records were not analyzed.")
            break
        parsed = _parse_commit(raw)
        if parsed is None:
            malformed += 1
            continue
        if parsed["sha"] in seen:
            duplicates += 1
            continue
        seen.add(parsed["sha"])
        data = parsed
        if data["committer_date"] is None:
            missing_dates += 1
            continue
        if not (since_utc <= data["committer_date"] < until_utc):
            # API timestamp boundaries are broad filters; core semantics are exact.
            continue
        if data["identity_malformed"]:
            malformed_identity += 1
        if data["parents"] is None:
            merge_unknown += 1
        elif data["parents"] > 1:
            merge_count += 1
        if not data["login"] and not data["author_email"] and not data["author_name"]:
            data["identity_key"] = None
            if not data["identity_malformed"]:
                malformed_identity += 1
        elif data["login"]:
            data["identity_key"] = ("github_login", data["login"].casefold())
        elif data["author_email"]:
            data["identity_key"] = ("unlinked_author_metadata", "email", data["author_email"].strip().casefold())
        else:
            data["identity_key"] = ("unlinked_author_metadata", "name", data["author_name"].strip().casefold())
        records.append(data)

    if deadline_exceeded:
        page_truncated = True
    else:
        page_truncated = page.truncated
    total = len(records)

    buckets: dict[date, int] = defaultdict(int)
    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    unattributed = 0
    for record in records:
        committer_date: datetime = record["committer_date"]
        bucket_start = _bucket_start(committer_date.date(), request.bucket)
        buckets[bucket_start] += 1
        key = record["identity_key"]
        if key is None:
            unattributed += 1
            continue
        group = groups.setdefault(key, {
            "identity_type": key[0],
            "github_login": record["login"] if key[0] == "github_login" else None,
            "github_logins": set(),
            "bot_states": set(),
            "author_names": set(),
            "author_emails": set(),
            "commit_count": 0,
            "evidence_commit_shas": [],
            "evidence_truncated": False,
        })
        group["commit_count"] += 1
        if record["account_type"] in {"User", "Bot"}:
            group["bot_states"].add(record["account_type"] == "Bot")
        if record["login"]:
            group["github_logins"].add(record["login"])
        if record["author_name"]:
            group["author_names"].add(record["author_name"])
        if record["author_email"]:
            group["author_emails"].add(record["author_email"])
        if len(group["evidence_commit_shas"]) < _MAX_SHA_EVIDENCE:
            group["evidence_commit_shas"].append(record["sha"])
            group["evidence_commit_shas"].sort()
        else:
            group["evidence_truncated"] = True
            if record["sha"] < group["evidence_commit_shas"][-1]:
                group["evidence_commit_shas"][-1] = record["sha"]
                group["evidence_commit_shas"].sort()

    linked = [value for key, value in groups.items() if key[0] == "github_login"]
    unlinked = [value for key, value in groups.items() if key[0] == "unlinked_author_metadata"]
    for group in linked:
        group["github_login"] = min(
            group["github_logins"], key=lambda value: (value.casefold(), value)
        )
    linked.sort(key=lambda item: (-item["commit_count"], (item["github_login"] or "").casefold()))
    unlinked.sort(key=lambda item: (
        -item["commit_count"],
        min((x.casefold() for x in item["author_emails"]), default=""),
        min((x.casefold() for x in item["author_names"]), default=""),
    ))
    contributor_details_truncated = len(unlinked) > request.max_unlinked_author_groups
    if contributor_details_truncated:
        limitations.append(f"Unlinked author metadata groups were capped at {request.max_unlinked_author_groups}; remaining groups are summarized.")
    displayed_unlinked = unlinked[:request.max_unlinked_author_groups]
    contributor_values = [_contributor(item, total) for item in linked]
    unlinked_values = [_contributor(item, total) for item in displayed_unlinked]
    all_groups = linked + unlinked
    all_groups.sort(key=lambda item: (
        -item["commit_count"],
        0 if item["identity_type"] == "github_login" else 1,
        (item["github_login"] or "").casefold(),
        min((x.casefold() for x in item["author_emails"]), default=""),
        min((x.casefold() for x in item["author_names"]), default=""),
    ))
    top_group_keys = {
        _group_identity_key(item) for item in all_groups[:request.top_contributors]
    }
    top = tuple(_contributor(item, total) for item in all_groups[:request.top_contributors])
    other_linked_groups = [item for item in linked if _group_identity_key(item) not in top_group_keys]
    other_unlinked_groups = [item for item in unlinked if _group_identity_key(item) not in top_group_keys]
    other_linked = _other_group("other_github_contributors", other_linked_groups, total)
    other_unlinked = _other_group(
        "other_unlinked_author_groups", other_unlinked_groups, total
    )

    periods = _periods(buckets, request.bucket, since_utc, until_utc)
    highest_count = max((item.commit_count for item in periods), default=0)
    nonzero = [item.commit_count for item in periods if item.commit_count > 0]
    lowest_count = min(nonzero, default=0)
    highest = tuple(item.start_utc for item in periods if highest_count and item.commit_count == highest_count)
    lowest = tuple(item.start_utc for item in periods if lowest_count and item.commit_count == lowest_count)
    identity_complete = not page_truncated and not malformed_identity and not malformed and not missing_dates and page.history_status == "available"
    if malformed:
        limitations.append(f"{malformed} malformed commit records were excluded.")
    if malformed_identity:
        limitations.append(f"{malformed_identity} commits lacked usable author identity and are counted as unattributed.")
    if missing_dates:
        limitations.append(f"{missing_dates} unique commits lacked a valid committer timestamp and could not be assigned to the requested window or activity periods.")
    if duplicates:
        limitations.append(f"{duplicates} duplicate commit records with the same SHA were ignored after their first occurrence.")
    if merge_unknown:
        limitations.append(f"Merge status was unavailable for {merge_unknown} observed commits because parent metadata was missing or malformed.")
    return ContributionReport(
        tool="contribution_analyzer",
        repository=f"{request.owner}/{request.repository}",
        window_start_utc=_iso(since_utc),
        window_end_utc=_iso(until_utc),
        window_semantics="inclusive_start_exclusive_end",
        activity_timestamp="committer_date",
        timezone="UTC",
        bucket=request.bucket,
        total_observed_commits=total,
        commit_count_is_complete=not page_truncated and not missing_dates and not malformed and page.history_status == "available",
        distinct_contributors_observed=len(groups),
        distinct_contributors_definition="Unique GitHub login groups plus separately keyed unlinked author-metadata groups among valid, unique, in-window commits; unknown identities are excluded and no cross-group identity merging is inferred.",
        contributors=tuple(contributor_values),
        top_contributors=tuple(top),
        other_github_contributors=other_linked,
        unlinked_author_identity_groups_observed=len(unlinked),
        unlinked_author_groups=tuple(unlinked_values),
        other_unlinked_author_groups=other_unlinked,
        unattributed_commit_count=unattributed,
        unattributed_percent=_percent(unattributed, total),
        activity_periods=tuple(periods),
        highest_activity_periods=highest,
        highest_period_commit_count=highest_count,
        lowest_nonzero_activity_periods=lowest,
        lowest_nonzero_period_commit_count=lowest_count,
        merge_commits_observed=merge_count,
        merge_status_unknown_commits=merge_unknown,
        duplicate_commit_records_ignored=duplicates,
        malformed_commit_records=malformed,
        malformed_identity_records=malformed_identity,
        commits_without_committer_date=missing_dates,
        commits_truncated=page_truncated,
        contributor_details_truncated=contributor_details_truncated,
        identity_attribution_complete=identity_complete,
        history_status=page.history_status,
        provider_error_category=page.provider_error_category,
        retry_after_seconds=page.retry_after_seconds,
        source_endpoint=page.endpoint,
        pages_fetched=page.pages_fetched,
        page_limit=request.max_pages,
        commit_limit=request.max_commits,
        limitations=tuple(dict.fromkeys(limitations)),
    )


def _parse_commit(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("sha"), str) or not _SHA.fullmatch(raw["sha"]):
        return None
    commit = raw.get("commit")
    if not isinstance(commit, dict):
        return None
    raw_author_data = commit.get("author")
    committer_data = commit.get("committer")
    author_data = raw_author_data if isinstance(raw_author_data, dict) else {}
    committer_data = committer_data if isinstance(committer_data, dict) else {}
    author_link = raw.get("author")
    login = author_link.get("login") if isinstance(author_link, dict) else None
    account_type = author_link.get("type") if isinstance(author_link, dict) else None
    if not isinstance(account_type, str) or account_type not in {"User", "Bot"}:
        account_type = None
    raw_login = login
    if not _valid_optional_text(login, _MAX_LOGIN):
        login = None
    name = author_data.get("name")
    email = author_data.get("email")
    if not _valid_optional_text(name, _MAX_NAME):
        name = None
    if not _valid_optional_text(email, _MAX_EMAIL):
        email = None
    date_value = committer_data.get("date")
    parsed_date = _parse_datetime(date_value)
    parents = raw.get("parents")
    parent_count: int | None = None
    if isinstance(parents, list) and len(parents) <= 100 and all(
        isinstance(item, dict) and isinstance(item.get("sha"), str) and _SHA.fullmatch(item["sha"])
        for item in parents
    ):
        parent_count = len(parents)
    return {
        "sha": raw["sha"].casefold(),
        "login": login.strip() if isinstance(login, str) else None,
        "account_type": account_type,
        "author_name": name.strip() if isinstance(name, str) and name.strip() else None,
        "author_email": email.strip() if isinstance(email, str) and email.strip() else None,
        "committer_date": parsed_date,
        "parents": parent_count,
        "identity_malformed": (
            (raw_author_data is not None and not isinstance(raw_author_data, dict))
            or (isinstance(author_link, dict) and raw_login is not None and login is None)
            or (author_data.get("name") is not None and name is None)
            or (author_data.get("email") is not None and email is None)
            or (raw.get("author") is not None and not isinstance(raw.get("author"), dict))
        ),
    }


def _valid_page(page: Any, request: ContributionRequest) -> bool:
    return (
        isinstance(page, ContributionCommitPage)
        and _valid_source_endpoint(page.endpoint)
        and isinstance(page.items, tuple)
        and len(page.items) <= request.max_commits
        and isinstance(page.pages_fetched, int) and not isinstance(page.pages_fetched, bool)
        and 0 <= page.pages_fetched <= request.max_pages
        and isinstance(page.truncated, bool)
        and isinstance(page.commit_limit, int) and not isinstance(page.commit_limit, bool)
        and page.commit_limit == request.max_commits
        and isinstance(page.history_status, str)
        and page.history_status in {"available", "empty_or_unavailable"}
        and (page.history_status != "empty_or_unavailable" or (not page.items and page.pages_fetched == 0 and not page.truncated))
        and (page.provider_error_category is None or (
            page.truncated and page.pages_fetched > 0
            and page.history_status == "available"
            and page.provider_error_category in {
                "authentication_required", "permission_denied", "not_found", "rate_limited",
                "timeout", "transport_error", "pagination_error", "invalid_response", "provider_error",
            }
        ))
        and (page.retry_after_seconds is None or (
            isinstance(page.retry_after_seconds, int) and not isinstance(page.retry_after_seconds, bool)
            and 0 <= page.retry_after_seconds <= 86_400
        ))
        and (bool(page.items) or page.history_status == "empty_or_unavailable" or page.pages_fetched > 0)
    )


def _valid_source_endpoint(value: Any) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= _MAX_SOURCE_ENDPOINT:
        return False
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    if parsed.scheme or parsed.netloc:
        return (
            parsed.scheme == "https" and bool(parsed.hostname)
            and not parsed.username and not parsed.password
            and not parsed.query and not parsed.fragment
        )
    return value.startswith("/") and not parsed.query and not parsed.fragment and ".." not in parsed.path.split("/")


def _periods(buckets: dict[date, int], bucket: str, since: datetime, until: datetime) -> list[ContributionPeriod]:
    result: list[ContributionPeriod] = []
    for start_date, count in sorted(buckets.items()):
        end_date = start_date + (timedelta(days=1) if bucket == "day" else timedelta(days=7))
        start = max(datetime.combine(start_date, time.min, timezone.utc), since)
        end = min(datetime.combine(end_date, time.min, timezone.utc), until)
        if start < end:
            result.append(ContributionPeriod(_iso(start), _iso(end), count))
    return result


def _bucket_start(value: date, bucket: str) -> date:
    return value if bucket == "day" else value - timedelta(days=value.weekday())


def _contributor(value: dict[str, Any], total: int) -> ContributionContributor:
    return ContributionContributor(
        identity_type=value["identity_type"],
        github_login=value["github_login"],
        is_bot=(next(iter(value["bot_states"])) if len(value["bot_states"]) == 1 else None),
        author_names=tuple(sorted(value["author_names"], key=lambda item: (item.casefold(), item))),
        author_emails=tuple(sorted(value["author_emails"], key=lambda item: (item.casefold(), item))),
        commit_count=value["commit_count"],
        percent_of_observed_commits=_percent(value["commit_count"], total),
        evidence_commit_shas=tuple(value["evidence_commit_shas"]),
        evidence_truncated=value["evidence_truncated"],
    )


def _other_group(identity_type: str, values: list[dict[str, Any]], total: int) -> ContributionGroup | None:
    if not values:
        return None
    return ContributionGroup(
        identity_type=identity_type,
        identity_group_count=len(values),
        commit_count=sum(value["commit_count"] for value in values),
        percent_of_observed_commits=_percent(sum(value["commit_count"] for value in values), total),
    )


def _group_identity_key(value: dict[str, Any]) -> tuple[Any, ...]:
    if value["identity_type"] == "github_login":
        return ("github_login", (value["github_login"] or "").casefold())
    if value["author_emails"]:
        return ("unlinked_author_metadata", "email", min(value["author_emails"], key=str.casefold).casefold())
    return ("unlinked_author_metadata", "name", min(value["author_names"], key=str.casefold).casefold())


def _percent(value: int, total: int) -> float:
    return round((100.0 * value / total), 6) if total else 0.0


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not 1 <= len(value) <= 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(timezone.utc)
    except (OverflowError, TypeError, ValueError):
        return None


def _valid_optional_text(value: Any, maximum: int) -> bool:
    return value is None or (
        isinstance(value, str) and len(value) <= maximum
        and not any(ord(char) < 32 or ord(char) == 127 for char in value)
    )


def _safe_category(value: Any) -> str:
    allowed = {"authentication_required", "permission_denied", "not_found", "rate_limited", "timeout", "transport_error", "pagination_error", "invalid_response", "provider_error"}
    return value if isinstance(value, str) and value in allowed else "provider_error"


def _safe_retry_after(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 86_400 else None


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _remaining(deadline: float) -> float:
    return max(0.001, min(120.0, deadline - monotonic_time.monotonic()))
