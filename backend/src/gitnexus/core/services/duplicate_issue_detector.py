"""Deterministic, evidence-backed duplicate issue candidate analysis."""

from __future__ import annotations

from itertools import combinations
import re
import unicodedata
from typing import Any, Protocol

from gitnexus.core.contracts.duplicate_issues import (
    DuplicateIssueCandidate,
    DuplicateIssueDataPage,
    DuplicateIssueEvidence,
    DuplicateIssueReport,
    DuplicateIssueRequest,
)
from gitnexus.core.contracts.errors import DuplicateIssueError, RepositoryDataError


class DuplicateIssueDataSource(Protocol):
    """Provider-neutral port that supplies a bounded issue sample."""

    def get_issues(self, owner: str, repository: str, *, limit: int) -> DuplicateIssueDataPage: ...


_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
# Generic English function words and issue-template labels carry little
# distinguishing evidence in short reports, so they do not contribute to
# similarity. This small deterministic list is intentionally not a stemmer.
_LOW_INFORMATION_TOKENS = frozenset(
    "a an and are as at be been being but by can could did do does for from had has have if in into is it its may might of on or our should so than that the then this those to too under until was we were what when where which who will with would you your issue issues bug bugs error errors problem problems failure failures fail fails failed broken".split()
)
_MAX_TITLE_CHARS = 1_000
_MAX_DESCRIPTION_CHARS = 4_000
_MAX_URL_CHARS = 2_048
_MAX_CANDIDATES = 500


def duplicate_issue_detector(
    request: DuplicateIssueRequest, source: DuplicateIssueDataSource
) -> DuplicateIssueReport:
    """Return potential matches; similarity is a heuristic, never confirmation."""
    try:
        page = source.get_issues(request.owner, request.repository, limit=request.max_issues)
    except RepositoryDataError as error:
        raise DuplicateIssueError(
            error.category,
            "Issue data could not be retrieved.",
            retry_after_seconds=error.retry_after_seconds,
        ) from None
    if (
        not isinstance(page, DuplicateIssueDataPage)
        or not isinstance(page.endpoint, str)
        or not 1 <= len(page.endpoint) <= 2_048
        or any(ord(char) < 32 or ord(char) == 127 for char in page.endpoint)
        or not isinstance(page.items, tuple)
        or isinstance(page.pages_fetched, bool)
        or not isinstance(page.pages_fetched, int)
        or not 1 <= page.pages_fetched <= (1 if request.max_issues <= 100 else 2)
        or not isinstance(page.truncated, bool)
        or isinstance(page.fetch_limit, bool)
        or not isinstance(page.fetch_limit, int)
        or not 1 <= page.fetch_limit <= 200
        or page.fetch_limit != request.max_issues
        or len(page.items) > request.max_issues
    ):
        raise DuplicateIssueError("invalid_response", "Issue provider returned an invalid bounded response.")

    limitations: list[str] = [
        "Candidates are deterministic text-similarity suggestions, not confirmed duplicates.",
        "Only issues returned by the authorized provider and within the configured fetch limit were compared.",
    ]
    if page.truncated:
        limitations.append("Issue retrieval was truncated by the configured issue or pagination limit.")
    issues, skipped, truncated_descriptions = _usable_issues(page.items)
    if skipped:
        limitations.append(f"{skipped} malformed, deleted, or pull-request entries were excluded.")
    if truncated_descriptions:
        limitations.append(
            f"{truncated_descriptions} issue descriptions were truncated to {_MAX_DESCRIPTION_CHARS} characters before tokenization."
        )

    candidates: list[DuplicateIssueCandidate] = []
    comparisons = 0
    comparison_truncated = False
    for left, right in combinations(issues, 2):
        if comparisons >= request.max_comparisons:
            comparison_truncated = True
            break
        comparisons += 1
        candidate = _compare(left, right)
        if candidate is not None and candidate.similarity_score >= request.similarity_threshold:
            candidates.append(candidate)
            if len(candidates) >= _MAX_CANDIDATES:
                comparison_truncated = comparisons < len(issues) * (len(issues) - 1) // 2
                break
    if comparison_truncated:
        limitations.append(
            f"Pairwise comparison processing stopped at the configured {request.max_comparisons}-comparison limit or {_MAX_CANDIDATES}-candidate output cap."
        )
    candidates.sort(key=lambda item: (-item.similarity_score, item.issue_number, item.compared_issue_number))
    return DuplicateIssueReport(
        tool="duplicate_issue_detector",
        repository=f"{request.owner}/{request.repository}",
        similarity_threshold=float(request.similarity_threshold),
        issues_considered=len(issues),
        comparisons_performed=comparisons,
        comparison_limit=request.max_comparisons,
        issue_limit=request.max_issues,
        candidates=tuple(candidates),
        source_endpoint=page.endpoint,
        pages_fetched=page.pages_fetched,
        truncated=page.truncated or comparison_truncated,
        limitations=tuple(limitations),
    )


def _usable_issues(items: tuple[Any, ...]) -> tuple[list[dict[str, Any]], int, int]:
    usable: list[dict[str, Any]] = []
    seen: set[int] = set()
    skipped = 0
    truncated_descriptions = 0
    for item in items:
        if not isinstance(item, dict):
            skipped += 1
            continue
        if "pull_request" in item or item.get("state") == "deleted":
            skipped += 1
            continue
        number, title, url = item.get("number"), item.get("title"), item.get("html_url")
        body = item.get("body")
        if (
            isinstance(number, bool)
            or not isinstance(number, int)
            or number < 1
            or number in seen
            or not isinstance(title, str)
            or not title.strip()
            or len(title) > _MAX_TITLE_CHARS
            or not isinstance(url, str)
            or len(url) > _MAX_URL_CHARS
            or not url.startswith("https://")
            or (body is not None and not isinstance(body, str))
        ):
            skipped += 1
            continue
        seen.add(number)
        if isinstance(body, str) and len(body) > _MAX_DESCRIPTION_CHARS:
            truncated_descriptions += 1
        usable.append(
            {
                "number": number,
                "title": title[:_MAX_TITLE_CHARS],
                "body": body[:_MAX_DESCRIPTION_CHARS] if isinstance(body, str) else None,
                "url": url,
                "title_tokens": _tokens(title[:_MAX_TITLE_CHARS]),
                "body_tokens": _tokens(body[:_MAX_DESCRIPTION_CHARS])
                if isinstance(body, str)
                else None,
            }
        )
    usable.sort(key=lambda issue: issue["number"])
    return usable, skipped, truncated_descriptions


def _tokens(value: str | None) -> set[str]:
    if not value:
        return set()
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return {token for token in _TOKEN.findall(normalized) if token not in _LOW_INFORMATION_TOKENS}


def _jaccard(left: set[str], right: set[str]) -> tuple[float, tuple[str, ...]]:
    all_shared = left & right
    union = left | right
    return (len(all_shared) / len(union) if union else 0.0), tuple(sorted(all_shared)[:12])


def _compare(left: dict[str, Any], right: dict[str, Any]) -> DuplicateIssueCandidate | None:
    title_score, title_terms = _jaccard(left["title_tokens"], right["title_tokens"])
    left_body, right_body = left["body"], right["body"]
    description_score: float | None = None
    description_terms: tuple[str, ...] = ()
    if isinstance(left_body, str) and left_body.strip() and isinstance(right_body, str) and right_body.strip():
        description_score, description_terms = _jaccard(left["body_tokens"], right["body_tokens"])
        score = 0.7 * title_score + 0.3 * description_score
    else:
        score = title_score
    if score == 0:
        return None
    if len(set(title_terms) | set(description_terms)) < 2:
        return None

    evidence: list[DuplicateIssueEvidence] = []
    if title_terms:
        evidence.append(
            DuplicateIssueEvidence(
                "title", title_score, title_terms,
                f"Titles share normalized terms: {', '.join(title_terms[:12])}.",
            )
        )
    if description_score is not None and description_terms:
        evidence.append(
            DuplicateIssueEvidence(
                "description", description_score, description_terms,
                f"Descriptions share normalized terms: {', '.join(description_terms[:12])}.",
            )
        )
    reason = (
        "Flagged as a potential duplicate because the normalized title/description token similarity "
        f"is {score:.3f}, meeting the configured threshold. This is a review candidate, not a confirmed duplicate."
    )
    return DuplicateIssueCandidate(
        issue_number=left["number"],
        issue_url=left["url"],
        compared_issue_number=right["number"],
        compared_issue_url=right["url"],
        similarity_score=round(score, 6),
        title_similarity=round(title_score, 6),
        description_similarity=round(description_score, 6) if description_score is not None else None,
        evidence=tuple(evidence),
        explanation=reason,
    )
