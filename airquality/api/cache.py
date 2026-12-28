from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

from django.core.cache import cache

_VERSION_KEY = 'obs_cache_version'


def get_cache_version() -> int:
    """Return the active observation cache version, initializing it to 1 if missing."""
    cache.add(_VERSION_KEY, 1, timeout=None)
    version = cache.get(_VERSION_KEY)
    return int(version) if version is not None else 1


def bump_cache_version() -> int:
    """Invalidate all observation/location read caches in O(1) by incrementing the version key."""
    try:
        return int(cache.incr(_VERSION_KEY))
    except ValueError:
        cache.set(_VERSION_KEY, 2, timeout=None)
        return 2


def build_versioned_key(namespace: str, params: dict[str, Any]) -> str:
    """Build a deterministic cache key scoped by current observation cache version."""
    version = get_cache_version()
    canonical = json.dumps(params, sort_keys=True, default=str)
    digest = hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:16]
    return f'v{version}:{namespace}:{digest}'


def cached_json_fetch(
    namespace: str,
    params: dict[str, Any],
    ttl_seconds: int,
    builder: Callable[[], Any],
) -> tuple[Any, bool]:
    """Fetch JSON-serializable payload from cache or compute and store it on miss."""
    key = build_versioned_key(namespace, params)
    cached_value = cache.get(key)
    if cached_value is not None:
        return cached_value, True

    data = builder()
    cache.set(key, data, timeout=ttl_seconds)
    return data, False
