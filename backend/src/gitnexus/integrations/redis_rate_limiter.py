"""Redis-backed atomic fixed-window rate-limit counter."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import re
import secrets
from typing import Literal


_POLICY_RE = re.compile(r"^[a-z][a-z0-9:_-]{0,31}$")
_MAX_SUBJECT_LENGTH = 512

_INCREMENT_WINDOW_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
  redis.call('PEXPIRE', KEYS[1], ARGV[1])
end
local ttl = redis.call('PTTL', KEYS[1])
return {count, ttl}
"""

_ACQUIRE_CONCURRENCY_SCRIPT = """
local time = redis.call('TIME')
local now_ms = (tonumber(time[1]) * 1000) + math.floor(tonumber(time[2]) / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now_ms)
local active = redis.call('ZCARD', KEYS[1])
local maximum = tonumber(ARGV[1])
local lease_ms = tonumber(ARGV[2])
if active >= maximum then
  local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  if #oldest == 0 then return {0, 1} end
  local retry = math.ceil((tonumber(oldest[2]) - now_ms) / 1000)
  if retry < 1 then retry = 1 end
  return {0, retry}
end
redis.call('ZADD', KEYS[1], now_ms + lease_ms, ARGV[3])
redis.call('PEXPIRE', KEYS[1], lease_ms)
return {1, 0}
"""

_RELEASE_CONCURRENCY_SCRIPT = """
local removed = redis.call('ZREM', KEYS[1], ARGV[1])
if redis.call('ZCARD', KEYS[1]) == 0 then
  redis.call('DEL', KEYS[1])
end
return removed
"""

_RENEW_CONCURRENCY_SCRIPT = """
local time = redis.call('TIME')
local now_ms = (tonumber(time[1]) * 1000) + math.floor(tonumber(time[2]) / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now_ms)
local current_expiry = redis.call('ZSCORE', KEYS[1], ARGV[1])
if not current_expiry then return {0, 0} end
local new_expiry = now_ms + tonumber(ARGV[2])
redis.call('ZADD', KEYS[1], new_expiry, ARGV[1])
local latest = redis.call('ZREVRANGE', KEYS[1], 0, 0, 'WITHSCORES')
if #latest == 0 then return {0, 0} end
local key_ttl_ms = math.ceil(tonumber(latest[2]) - now_ms)
if key_ttl_ms < 1 then key_ttl_ms = 1 end
redis.call('PEXPIRE', KEYS[1], key_ttl_ms)
return {1, key_ttl_ms}
"""


@dataclass(frozen=True)
class RateLimitPolicy:
    """A named fixed-window request limit."""

    name: str
    limit: int
    window_seconds: int

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _POLICY_RE.fullmatch(self.name):
            raise ValueError("rate-limit policy name is invalid")
        if isinstance(self.limit, bool) or not isinstance(self.limit, int) or not 1 <= self.limit <= 1_000_000:
            raise ValueError("rate-limit policy limit is invalid")
        if isinstance(self.window_seconds, bool) or not isinstance(self.window_seconds, int) or not 1 <= self.window_seconds <= 86_400:
            raise ValueError("rate-limit policy window is invalid")


@dataclass(frozen=True)
class RateLimitDecision:
    """Result of one atomic request-count check."""

    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int


class RateLimiterUnavailable(RuntimeError):
    """The shared limiter could not safely check a request."""


@dataclass(frozen=True)
class ConcurrencyPolicy:
    """A named per-subject concurrent-operation cap with expiring leases."""

    name: str
    limit: int
    lease_seconds: int

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _POLICY_RE.fullmatch(self.name):
            raise ValueError("concurrency policy name is invalid")
        if isinstance(self.limit, bool) or not isinstance(self.limit, int) or not 1 <= self.limit <= 1_000:
            raise ValueError("concurrency policy limit is invalid")
        if isinstance(self.lease_seconds, bool) or not isinstance(self.lease_seconds, int) or not 1 <= self.lease_seconds <= 600:
            raise ValueError("concurrency policy lease is invalid")


@dataclass(frozen=True, repr=False)
class ConcurrencyLease:
    """Opaque handle required to release one active concurrency slot."""

    key: str
    member: str
    lease_seconds: int


@dataclass(frozen=True)
class ConcurrencyDecision:
    acquired: bool
    retry_after_seconds: int
    lease: ConcurrencyLease | None


class RedisRateLimiter:
    """Apply shared fixed-window limits without retaining raw identities in Redis."""

    def __init__(self, client) -> None:
        self._client = client

    @staticmethod
    def _key(scope: Literal["user", "ip"], subject: str, policy: RateLimitPolicy) -> str:
        if scope not in {"user", "ip"}:
            raise ValueError("rate-limit scope is invalid")
        if not isinstance(subject, str) or not subject or len(subject) > _MAX_SUBJECT_LENGTH:
            raise ValueError("rate-limit subject is invalid")
        digest = hashlib.sha256(subject.encode("utf-8")).hexdigest()
        key = f"gitnexus:rl:v1:{scope}:{policy.name}:{digest}"
        if len(key) > 128:
            raise ValueError("rate-limit key is too long")
        return key

    @staticmethod
    def _concurrency_key(scope: Literal["user", "ip"], subject: str, policy: ConcurrencyPolicy) -> str:
        if scope not in {"user", "ip"}:
            raise ValueError("rate-limit scope is invalid")
        if not isinstance(subject, str) or not subject or len(subject) > _MAX_SUBJECT_LENGTH:
            raise ValueError("rate-limit subject is invalid")
        digest = hashlib.sha256(subject.encode("utf-8")).hexdigest()
        key = f"gitnexus:conc:v1:{scope}:{policy.name}:{digest}"
        if len(key) > 128:
            raise ValueError("concurrency key is too long")
        return key

    async def check(
        self,
        *,
        scope: Literal["user", "ip"],
        subject: str,
        policy: RateLimitPolicy,
    ) -> RateLimitDecision:
        """Atomically count a request; Redis errors never become an allow decision."""
        key = self._key(scope, subject, policy)
        try:
            result = await self._client.eval(
                _INCREMENT_WINDOW_SCRIPT,
                1,
                key,
                policy.window_seconds * 1000,
            )
            if not isinstance(result, (tuple, list)) or len(result) != 2:
                raise ValueError("malformed Redis limiter response")
            count, ttl_ms = result
            if isinstance(count, bool) or not isinstance(count, int) or count < 1:
                raise ValueError("malformed Redis limiter count")
            if isinstance(ttl_ms, bool) or not isinstance(ttl_ms, int) or ttl_ms < 0:
                raise ValueError("Redis limiter window has no expiry")
        except Exception:
            raise RateLimiterUnavailable("shared rate limiter unavailable") from None

        allowed = count <= policy.limit
        retry_after = 0 if allowed else max(1, math.ceil(ttl_ms / 1000))
        return RateLimitDecision(
            allowed=allowed,
            limit=policy.limit,
            remaining=max(0, policy.limit - count),
            retry_after_seconds=retry_after,
        )

    async def acquire_concurrency(
        self,
        *,
        scope: Literal["user", "ip"],
        subject: str,
        policy: ConcurrencyPolicy,
    ) -> ConcurrencyDecision:
        """Atomically reserve a slot whose lease expires if a worker disappears."""
        key = self._concurrency_key(scope, subject, policy)
        member = secrets.token_urlsafe(24)
        try:
            result = await self._client.eval(
                _ACQUIRE_CONCURRENCY_SCRIPT,
                1,
                key,
                policy.limit,
                policy.lease_seconds * 1000,
                member,
            )
            if not isinstance(result, (tuple, list)) or len(result) != 2:
                raise ValueError("malformed Redis concurrency response")
            acquired, retry_after = result
            if (
                isinstance(acquired, bool)
                or not isinstance(acquired, int)
                or acquired not in {0, 1}
                or isinstance(retry_after, bool)
                or not isinstance(retry_after, int)
                or retry_after < 0
            ):
                raise ValueError("malformed Redis concurrency result")
        except Exception:
            raise RateLimiterUnavailable("shared rate limiter unavailable") from None
        if not acquired:
            return ConcurrencyDecision(False, max(1, retry_after), None)
        return ConcurrencyDecision(True, 0, ConcurrencyLease(key, member, policy.lease_seconds))

    async def renew_concurrency(self, lease: ConcurrencyLease) -> bool:
        """Extend only the still-active member, never recreating an expired lease."""
        if not isinstance(lease, ConcurrencyLease):
            raise ValueError("concurrency lease is invalid")
        if isinstance(lease.lease_seconds, bool) or not isinstance(lease.lease_seconds, int) or not 1 <= lease.lease_seconds <= 600:
            raise ValueError("concurrency lease duration is invalid")
        try:
            result = await self._client.eval(
                _RENEW_CONCURRENCY_SCRIPT,
                1,
                lease.key,
                lease.member,
                lease.lease_seconds * 1000,
            )
            if not isinstance(result, (tuple, list)) or len(result) != 2:
                raise ValueError("malformed Redis concurrency renewal response")
            renewed, ttl_ms = result
            if (
                isinstance(renewed, bool)
                or not isinstance(renewed, int)
                or renewed not in {0, 1}
                or isinstance(ttl_ms, bool)
                or not isinstance(ttl_ms, int)
                or ttl_ms < 0
                or (renewed == 1 and ttl_ms < 1)
                or (renewed == 0 and ttl_ms != 0)
            ):
                raise ValueError("malformed Redis concurrency renewal result")
        except Exception:
            raise RateLimiterUnavailable("shared rate limiter unavailable") from None
        return renewed == 1

    async def release_concurrency(self, lease: ConcurrencyLease) -> None:
        """Release a reserved slot; its bounded lease remains a crash-safe fallback."""
        if not isinstance(lease, ConcurrencyLease):
            raise ValueError("concurrency lease is invalid")
        try:
            result = await self._client.eval(
                _RELEASE_CONCURRENCY_SCRIPT,
                1,
                lease.key,
                lease.member,
            )
            if isinstance(result, bool) or not isinstance(result, int) or result not in {0, 1}:
                raise ValueError("malformed Redis release response")
        except Exception:
            raise RateLimiterUnavailable("shared rate limiter unavailable") from None


def create_redis_client(redis_url: str):
    """Construct the official async redis-py client without connecting eagerly."""
    if not isinstance(redis_url, str) or not redis_url.strip():
        raise ValueError("Redis URL is not configured")
    # Keep the dependency import and client construction out of module import.
    from redis.asyncio import Redis

    return Redis.from_url(
        redis_url,
        decode_responses=True,
        max_connections=20,
        socket_connect_timeout=1.0,
        socket_timeout=1.0,
        retry_on_timeout=False,
        health_check_interval=15,
    )
