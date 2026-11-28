"""Bounded, read-only GitHub REST API access with safe error mapping."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import os
import time
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from dotenv import load_dotenv

GITHUB_API_VERSION = "2026-03-10"
GITHUB_API_URL = "https://api.github.com/"
_ACCEPT = "application/vnd.github+json"
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_MAX_REDIRECTS = 3
_ACTIONS_LOG_HOST_SUFFIXES = (
    "blob.core.windows.net",
)
_ACTIONS_LOG_HOSTS = {"results-receiver.actions.githubusercontent.com"}


class GitHubClientError(Exception):
    """Base class for safe, transport-independent GitHub errors."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.request_id = request_id
        # Populated by paginate() when a later page fails after earlier pages
        # were successfully decoded. Consumers may use the data only as an
        # explicitly incomplete result.
        self.partial_result: PageResult | None = None


class GitHubAuthenticationError(GitHubClientError):
    """GitHub did not accept the supplied authentication."""


class GitHubPermissionError(GitHubClientError):
    """The authenticated principal cannot access the requested resource."""


class GitHubNotFoundError(GitHubClientError):
    """The resource is missing or is not visible to this credential."""


class GitHubRateLimitError(GitHubClientError):
    """GitHub asked the client to slow down."""

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: int | None,
        status_code: int,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message, status_code=status_code, request_id=request_id)
        self.retry_after_seconds = retry_after_seconds


class GitHubTimeoutError(GitHubClientError):
    """The configured request timeout elapsed."""


class GitHubTransportError(GitHubClientError):
    """The client could not complete an HTTP request."""


class GitHubAPIError(GitHubClientError):
    """GitHub returned an unsuccessful status or an unexpected redirect."""


class GitHubRedirectError(GitHubAPIError):
    """GitHub returned a redirect that was unsafe, repeated, or excessive."""


class GitHubResponseError(GitHubClientError):
    """A successful response did not match the expected JSON shape."""


class GitHubPaginationError(GitHubClientError):
    """A pagination link was invalid or crossed the configured API origin."""


@dataclass(frozen=True)
class PageResult:
    """Paginated results with an explicit signal when the safety cap applies."""

    items: tuple[Any, ...]
    pages_fetched: int
    truncated: bool


class GitHubClient:
    """Synchronous GitHub REST client; all exposed methods use HTTP GET only."""

    def __init__(
        self,
        token: str | None = None,
        *,
        timeout_seconds: float = 10.0,
        per_page: int = 100,
        max_pages: int = 10,
        base_url: str = GITHUB_API_URL,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not 0 < timeout_seconds <= 120:
            raise ValueError("timeout_seconds must be greater than 0 and at most 120")
        if not 1 <= per_page <= 100:
            raise ValueError("per_page must be between 1 and 100")
        if not 1 <= max_pages <= 100:
            raise ValueError("max_pages must be between 1 and 100")
        parsed_base = urlsplit(base_url)
        if parsed_base.scheme != "https" or not parsed_base.netloc:
            raise ValueError("base_url must use HTTPS and include a host")
        if parsed_base.query or parsed_base.fragment:
            raise ValueError("base_url must not include a query or fragment")
        if token is not None:
            token = token.strip()
            if not token:
                token = None
            elif "\r" in token or "\n" in token:
                raise ValueError("token must be a single-line value")

        headers = {
            "Accept": _ACCEPT,
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": "GitNexus",
        }
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"

        normalized_base = base_url.rstrip("/") + "/"
        self._origin = (parsed_base.scheme.lower(), parsed_base.netloc.lower())
        self._transport = transport
        self._http = httpx.Client(
            base_url=normalized_base,
            headers=headers,
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=False,
            transport=transport,
        )
        self._per_page = per_page
        self._max_pages = max_pages

    @classmethod
    def from_environment(cls, **kwargs: Any) -> GitHubClient:
        """Read optional GITHUB_TOKEN from process environment or local .env."""
        load_dotenv(override=False)
        return cls(token=os.getenv("GITHUB_TOKEN"), **kwargs)

    def __enter__(self) -> GitHubClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def get_log_text(self, endpoint: str, *, max_bytes: int = 16_000,
                     timeout_seconds: float | None = None) -> tuple[str, bool]:
        """Fetch one Actions log through GitHub's temporary HTTPS redirect.

        The signed download URL is accepted only on GitHub Actions log host
        families and requested by a client with no GitHub headers. Content is
        streamed and bounded; the URL is never returned.
        """
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1 <= max_bytes <= 64_000:
            raise ValueError("max_bytes must be between 1 and 64000")
        timeout = self._http.timeout.read if timeout_seconds is None else timeout_seconds
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 120:
            raise ValueError("timeout_seconds must be greater than 0 and at most 120")
        try:
            response = self._request(endpoint, _return_redirect=True, timeout_seconds=float(timeout))
        except GitHubAPIError as error:
            if error.status_code == 410:
                raise GitHubNotFoundError("GitHub Actions log is unavailable or expired", status_code=410) from None
            raise
        location = response.headers.get("Location")
        if not location:
            raise GitHubRedirectError("GitHub log response omitted its download location", status_code=response.status_code)
        try:
            if len(location) > 16_384:
                raise ValueError("location too long")
            location_parts = urlsplit(location)
            if not location_parts.scheme or not location_parts.netloc:
                raise ValueError("relative location")
            target = urljoin(str(response.url), location)
            parts = urlsplit(target)
            host = (parts.hostname or "").lower().rstrip(".")
            port = parts.port
        except ValueError:
            raise GitHubRedirectError("GitHub log download redirect was malformed", status_code=response.status_code) from None
        trusted_log_host = host in _ACTIONS_LOG_HOSTS or any(
            host.endswith("." + suffix) for suffix in _ACTIONS_LOG_HOST_SUFFIXES
        )
        if (
            parts.scheme.lower() != "https"
            or not trusted_log_host
            or port not in {None, 443}
            or parts.username
            or parts.password
        ):
            raise GitHubRedirectError("GitHub log download redirect was not a safe HTTPS URL", status_code=response.status_code)
        downloader = httpx.Client(timeout=httpx.Timeout(float(timeout)), follow_redirects=False, transport=self._transport)
        try:
            with downloader.stream("GET", target) as download:
                if download.status_code != 200:
                    if download.status_code in {403, 404, 410}:
                        raise GitHubNotFoundError("GitHub Actions log is unavailable", status_code=download.status_code)
                    raise GitHubAPIError("GitHub Actions log download failed", status_code=download.status_code)
                content = bytearray()
                truncated = False
                # One-byte headroom distinguishes exact-cap content from a
                # longer stream without buffering an unbounded response.
                for chunk in download.iter_bytes(chunk_size=max_bytes + 1):
                    remaining = max_bytes - len(content)
                    content.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        truncated = True
                        break
                return bytes(content).decode("utf-8", errors="replace"), truncated
        except httpx.TimeoutException:
            raise GitHubTimeoutError("GitHub Actions log request timed out") from None
        except httpx.InvalidURL:
            raise GitHubRedirectError("GitHub Actions log download URL was invalid") from None
        except httpx.RequestError:
            raise GitHubTransportError("GitHub Actions log request failed") from None
        finally:
            downloader.close()

    def get_json(
        self,
        endpoint: str,
        *,
        params: dict[str, Any] | None = None,
        timeout_seconds: float | None = None,
    ) -> Any:
        """Fetch one JSON response using a relative GitHub REST endpoint."""
        response = self._request(endpoint, params=params, timeout_seconds=timeout_seconds)
        try:
            return response.json()
        except (ValueError, UnicodeDecodeError):
            raise GitHubResponseError(
                "GitHub returned an invalid JSON response",
                status_code=response.status_code,
                request_id=response.headers.get("X-GitHub-Request-Id"),
            ) from None

    def get_authenticated_user(self) -> dict[str, Any]:
        """Return the minimum `/user` response for local token verification."""
        result = self.get_json("user")
        if not isinstance(result, dict) or not isinstance(result.get("login"), str):
            raise GitHubResponseError("GitHub returned an invalid user response")
        return result

    def paginate(
        self,
        endpoint: str,
        *,
        params: dict[str, Any] | None = None,
        results_key: str | None = None,
        per_page: int | None = None,
        max_pages: int | None = None,
        timeout_seconds: float | None = None,
    ) -> PageResult:
        """Fetch Link-header pages up to a bounded cap and report truncation."""
        page_size = self._per_page if per_page is None else per_page
        page_cap = self._max_pages if max_pages is None else max_pages
        if not 1 <= page_size <= 100:
            raise ValueError("per_page must be between 1 and 100")
        if not 1 <= page_cap <= 100:
            raise ValueError("max_pages must be between 1 and 100")

        query_params: dict[str, Any] | None = dict(params or {})
        query_params["per_page"] = page_size
        query_params.setdefault("page", 1)
        url = endpoint
        items: list[Any] = []

        completed_pages = 0
        for pages_fetched in range(1, page_cap + 1):
            try:
                response = self._request(url, params=query_params, timeout_seconds=timeout_seconds)
                try:
                    payload = response.json()
                except (ValueError, UnicodeDecodeError):
                    raise GitHubResponseError(
                        "GitHub returned an invalid JSON response",
                        status_code=response.status_code,
                        request_id=response.headers.get("X-GitHub-Request-Id"),
                    ) from None

                page_items = self._extract_items(payload, results_key)
                items.extend(page_items)
                completed_pages = pages_fetched
                next_link = response.links.get("next", {}).get("url")
                if not next_link:
                    return PageResult(tuple(items), pages_fetched, False)
                self._validate_next_link(next_link)
                if pages_fetched == page_cap:
                    return PageResult(tuple(items), pages_fetched, True)
                url = next_link
                query_params = None
            except GitHubClientError as error:
                if completed_pages:
                    error.partial_result = PageResult(tuple(items), completed_pages, True)
                raise

        raise AssertionError("pagination loop must return before exhausting its cap")

    def _request(
        self,
        endpoint_or_url: str,
        *,
        params: dict[str, Any] | None = None,
        _return_redirect: bool = False,
        timeout_seconds: float | None = None,
    ) -> httpx.Response:
        if timeout_seconds is not None and (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not 0 < timeout_seconds <= 120
        ):
            raise ValueError("timeout_seconds must be greater than 0 and at most 120")
        parsed = urlsplit(endpoint_or_url)
        if parsed.scheme or parsed.netloc or endpoint_or_url.startswith("//"):
            self._validate_next_link(endpoint_or_url)
            url = endpoint_or_url
        else:
            if parsed.query or parsed.fragment or ".." in parsed.path.split("/"):
                raise ValueError("endpoint must be a relative REST path without query or traversal")
            url = endpoint_or_url.lstrip("/")
            if not url:
                raise ValueError("endpoint must not be empty")

        visited: set[str] = set()
        redirect_count = 0
        request_params = params
        while True:
            request_url = str(self._http.build_request("GET", url, params=request_params).url)
            if request_url in visited:
                raise GitHubRedirectError("GitHub returned a redirect loop")
            visited.add(request_url)
            try:
                response = self._http.get(url, params=request_params, timeout=timeout_seconds)
            except httpx.TimeoutException:
                raise GitHubTimeoutError("GitHub request timed out") from None
            except httpx.RequestError:
                raise GitHubTransportError("GitHub API request failed") from None

            if response.status_code not in _REDIRECT_STATUSES:
                break

            if _return_redirect:
                return response

            location = response.headers.get("Location")
            if not location:
                raise GitHubRedirectError(
                    "GitHub returned a redirect without a Location header",
                    status_code=response.status_code,
                    request_id=response.headers.get("X-GitHub-Request-Id"),
                )
            target = urljoin(str(response.url), location)
            target_parts = urlsplit(target)
            # Only follow the canonical GitHub API origin. This prevents the
            # client's default Authorization header from reaching another host.
            if (
                target_parts.scheme.lower() != "https"
                or target_parts.netloc.lower() != "api.github.com"
                or target_parts.username
                or target_parts.password
                or self._origin != ("https", "api.github.com")
            ):
                raise GitHubRedirectError(
                    "GitHub returned a redirect outside https://api.github.com",
                    status_code=response.status_code,
                    request_id=response.headers.get("X-GitHub-Request-Id"),
                )
            if target in visited:
                raise GitHubRedirectError(
                    "GitHub returned a redirect loop",
                    status_code=response.status_code,
                    request_id=response.headers.get("X-GitHub-Request-Id"),
                )
            if redirect_count >= _MAX_REDIRECTS:
                raise GitHubRedirectError(
                    "GitHub redirect limit exceeded",
                    status_code=response.status_code,
                    request_id=response.headers.get("X-GitHub-Request-Id"),
                )
            redirect_count += 1
            url = target
            request_params = None

        if response.is_success:
            return response

        request_id = response.headers.get("X-GitHub-Request-Id")
        status_code = response.status_code
        if status_code == 401:
            raise GitHubAuthenticationError(
                "GitHub rejected authentication (HTTP 401)",
                status_code=status_code,
                request_id=request_id,
            )
        if status_code == 404:
            raise GitHubNotFoundError(
                "GitHub resource was not found or is not visible to this token (HTTP 404)",
                status_code=status_code,
                request_id=request_id,
            )
        if status_code in {403, 429} and self._is_rate_limited(response):
            raise GitHubRateLimitError(
                "GitHub rate limit reached; wait before retrying",
                retry_after_seconds=self._retry_after(response),
                status_code=status_code,
                request_id=request_id,
            )
        if status_code == 403:
            raise GitHubPermissionError(
                "GitHub denied access (HTTP 403); check repository selection and read permissions",
                status_code=status_code,
                request_id=request_id,
            )
        raise GitHubAPIError(
            f"GitHub API returned HTTP {status_code}",
            status_code=status_code,
            request_id=request_id,
        )

    @staticmethod
    def _extract_items(payload: Any, results_key: str | None) -> list[Any]:
        if results_key is None:
            if isinstance(payload, list):
                return payload
            raise GitHubResponseError("Expected a JSON array for paginated results")
        if not isinstance(payload, dict) or not isinstance(payload.get(results_key), list):
            raise GitHubResponseError("GitHub response is missing the expected result list")
        return payload[results_key]

    def _validate_next_link(self, url: str) -> None:
        parsed = urlsplit(url)
        origin = (parsed.scheme.lower(), parsed.netloc.lower())
        if origin != self._origin or parsed.username or parsed.password:
            raise GitHubPaginationError("GitHub pagination link left the configured API origin")

    @staticmethod
    def _is_rate_limited(response: httpx.Response) -> bool:
        if response.status_code == 429:
            return True
        if response.headers.get("Retry-After"):
            return True
        if response.headers.get("X-RateLimit-Remaining") == "0":
            return True
        try:
            message = response.json().get("message", "")
        except (ValueError, AttributeError):
            return False
        message = message.lower() if isinstance(message, str) else ""
        return "secondary rate limit" in message or "abuse detection" in message

    @staticmethod
    def _retry_after(response: httpx.Response) -> int | None:
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                return max(0, int(retry_after))
            except ValueError:
                try:
                    retry_date = parsedate_to_datetime(retry_after)
                    if retry_date.tzinfo is None:
                        retry_date = retry_date.replace(tzinfo=timezone.utc)
                    return max(0, int((retry_date - datetime.now(timezone.utc)).total_seconds()))
                except (TypeError, ValueError, OverflowError):
                    pass

        reset_at = response.headers.get("X-RateLimit-Reset")
        if reset_at:
            try:
                return max(0, int(float(reset_at) - time.time()))
            except (TypeError, ValueError, OverflowError):
                return None

        if response.status_code == 403 and response.headers.get("X-RateLimit-Remaining") == "0":
            return None
        if response.status_code in {403, 429}:
            return 60
        return None
