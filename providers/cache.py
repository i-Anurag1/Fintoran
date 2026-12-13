"""Thread-safe bounded TTL cache with hit/miss metrics for provider & query caching."""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable


class TTLCache:
    def __init__(self, maxsize: int = 512):
        self._maxsize = max(16, int(maxsize))
        self._store: OrderedDict[str, tuple[float, object]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: str):
        now = time.monotonic()
        with self._lock:
            item = self._store.get(key)
            if item is None:
                self.misses += 1
                return None
            expires_at, value = item
            if expires_at < now:
                self._store.pop(key, None)
                self.misses += 1
                return None
            self._store.move_to_end(key)
            self.hits += 1
            return value

    def set(self, key: str, value: object, ttl_seconds: float = 300.0) -> None:
        expires_at = time.monotonic() + max(1.0, float(ttl_seconds))
        with self._lock:
            self._store[key] = (expires_at, value)
            self._store.move_to_end(key)
            while len(self._store) > self._maxsize:
                self._store.popitem(last=False)

    def get_or_set(self, key: str, loader: Callable[[], object], ttl_seconds: float = 300.0):
        cached = self.get(key)
        if cached is not None:
            return cached
        val = loader()
        if isinstance(val, dict) and val.get("status") == "unavailable":
            return val
        self.set(key, val, ttl_seconds=ttl_seconds)
        return val

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
            self.hits = 0
            self.misses = 0

    def stats(self) -> dict:
        with self._lock:
            total = self.hits + self.misses
            return {
                "size": len(self._store),
                "hits": self.hits,
                "misses": self.misses,
                "hit_rate_pct": round((self.hits / total) * 100.0, 1) if total else 0.0,
            }


provider_cache = TTLCache(maxsize=512)
query_cache = TTLCache(maxsize=256)
