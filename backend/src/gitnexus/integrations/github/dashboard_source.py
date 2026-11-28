"""Read-only GitHub data access for the authenticated dashboard adapter."""

from __future__ import annotations

from typing import Any

from gitnexus.integrations.github.client import GitHubClient


class GitHubDashboardSource:
    """Small adapter for repository picker and account-context data."""

    def __init__(self, client: GitHubClient) -> None:
        self._client = client

    def authenticated_account(self) -> dict[str, Any]:
        return self._client.get_authenticated_user()

    def repositories(self, login: str) -> dict[str, Any]:
        page = self._client.paginate(
            f"users/{login}/repos",
            params={
                "type": "owner",
                "sort": "updated",
                "direction": "desc",
            },
            per_page=100,
            max_pages=5,
        )
        repositories: list[dict[str, Any]] = []
        for item in page.items[:500]:
            if not isinstance(item, dict):
                continue
            # The Firebase GitHub provider requests only read:user. Keep the
            # picker explicitly limited to public repositories even if a
            # malformed or future provider response includes a private entry.
            if item.get("private") is True:
                continue
            full_name = item.get("full_name")
            html_url = item.get("html_url")
            if not isinstance(full_name, str) or full_name.count("/") != 1:
                continue
            owner, name = full_name.split("/", 1)
            if not owner or not name:
                continue
            repositories.append({
                "owner": owner,
                "repository": name,
                "full_name": full_name,
                "private": item.get("private") is True,
                "html_url": html_url if isinstance(html_url, str) and html_url.startswith("https://github.com/") else None,
                "description": item.get("description", "")[:300] if isinstance(item.get("description"), str) else None,
                "default_branch": item.get("default_branch", "")[:255] if isinstance(item.get("default_branch"), str) else None,
            })
        return {
            "repositories": tuple(repositories),
            "pages_fetched": page.pages_fetched,
            "truncated": page.truncated or len(page.items) > 500,
        }

    def verify_repository(self, owner: str, repository: str) -> dict[str, Any]:
        value = self._client.get_json(f"repos/{owner}/{repository}")
        if not isinstance(value, dict) or value.get("full_name", "").casefold() != f"{owner}/{repository}".casefold():
            raise ValueError("GitHub returned an invalid repository response")
        return value
