from __future__ import annotations

import math
import time
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    reset_in_seconds: int


class RateLimitExceeded(Exception):
    """Raised when a client exceeds an endpoint's configured rate limit."""

    def __init__(self, status: RateLimitResult) -> None:
        self.status = status
        super().__init__(
            f'Rate limit exceeded ({status.limit} requests per window). '
            f'Retry in {status.reset_in_seconds}s.'
        )


def get_client_identifier(request) -> str:
    """Identify caller by authenticated user ID or first X-Forwarded-For / REMOTE_ADDR IP."""
    user = getattr(request, 'auth', None)
    if user is not None and getattr(user, 'is_authenticated', False):
        return f'user:{user.id}'

    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '').strip()
    if forwarded:
        ip = forwarded.split(',')[0].strip()
        if ip:
            return f'ip:{ip}'

    return f"ip:{request.META.get('REMOTE_ADDR', 'unknown')}"


def check_rate_limit(
    scope: str,
    identifier: str,
    limit: int,
    window_seconds: int = 60,
) -> RateLimitResult:
    """Sliding-window counter rate limiter backed by atomic cache counters."""
    now = time.time()
    bucket = int(now // window_seconds)
    elapsed = now - (bucket * window_seconds)
    reset_in = max(1, int(math.ceil(window_seconds - elapsed)))

    curr_key = f'rl:{scope}:{identifier}:{bucket}'
    prev_key = f'rl:{scope}:{identifier}:{bucket - 1}'

    # Keep current window key alive across the next window so sliding overlap stays accurate.
    added = cache.add(curr_key, 1, timeout=window_seconds * 2 + 2)
    if added:
        curr_count = 1
    else:
        try:
            curr_count = int(cache.incr(curr_key))
        except ValueError:
            cache.set(curr_key, 1, timeout=window_seconds * 2 + 2)
            curr_count = 1

    prev_count = int(cache.get(prev_key) or 0)
    prev_weight = max(0.0, (window_seconds - elapsed) / window_seconds)
    estimated = (prev_count * prev_weight) + curr_count

    allowed = estimated <= limit
    remaining = max(0, int(math.floor(limit - estimated)))
    return RateLimitResult(
        allowed=allowed,
        limit=limit,
        remaining=remaining,
        reset_in_seconds=reset_in,
    )


def attach_rate_limit_headers(response, res: RateLimitResult | None) -> None:
    """Attach standard rate-limit headers onto an HttpResponse if available."""
    if response is not None and res is not None:
        response['X-RateLimit-Limit'] = str(res.limit)
        response['X-RateLimit-Remaining'] = str(res.remaining)
        response['X-RateLimit-Reset'] = str(res.reset_in_seconds)


def apply_rate_limit(
    request,
    response,
    scope: str,
    limit: int | None = None,
    window_seconds: int = 60,
) -> RateLimitResult:
    """Check rate limit, attach X-RateLimit headers to response, or raise RateLimitExceeded."""
    resolved_limit = (
        limit
        if limit is not None
        else settings.RATE_LIMITS.get(scope, 60)
    )
    identifier = get_client_identifier(request)
    if not settings.RATE_LIMIT_ENABLED:
        res = RateLimitResult(
            allowed=True,
            limit=resolved_limit,
            remaining=resolved_limit,
            reset_in_seconds=window_seconds,
        )
    else:
        res = check_rate_limit(scope, identifier, limit=resolved_limit, window_seconds=window_seconds)

    request._rate_limit_status = res
    attach_rate_limit_headers(response, res)

    if not res.allowed:
        raise RateLimitExceeded(res)
    return res
