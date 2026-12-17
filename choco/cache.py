"""Small in-process TTL cache used by the routers and providers.

The cache is intentionally process-local: the current deployment model does
not require cross-instance coherence, and keeping the implementation here
avoids every router inventing a slightly different dictionary/TTL scheme.
"""

from __future__ import annotations

import asyncio
import copy
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable
from typing import Generic, TypeVar

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")


class TTLCache(Generic[K, V]):
    """TTL cache with LRU eviction and async single-flight loading."""

    def __init__(
        self,
        *,
        default_ttl: float | None = None,
        max_entries: int | None = None,
        copy_values: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_entries is not None and max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self.default_ttl = default_ttl
        self.max_entries = max_entries
        self.copy_values = copy_values
        self._clock = clock
        self._entries: OrderedDict[K, tuple[float | None, V]] = OrderedDict()
        self._inflight: dict[K, asyncio.Task[V]] = {}

    def _copy(self, value: V) -> V:
        return copy.deepcopy(value) if self.copy_values else value

    def _is_fresh(self, expires_at: float | None) -> bool:
        return expires_at is None or self._clock() < expires_at

    def get(self, key: K, default: V | None = None) -> V | None:
        entry = self._entries.get(key)
        if entry is None:
            return default
        expires_at, value = entry
        if not self._is_fresh(expires_at):
            # Keep the expired entry available for peek_stale() fallbacks;
            # max_entries/LRU still bounds total memory use.
            return default
        self._entries.move_to_end(key)
        return self._copy(value)

    def peek_stale(self, key: K, default: V | None = None) -> V | None:
        """Return a value even if it has expired, without refreshing LRU order."""

        entry = self._entries.get(key)
        if entry is None:
            return default
        return self._copy(entry[1])

    def set(self, key: K, value: V, ttl: float | None = None) -> V:
        effective_ttl = self.default_ttl if ttl is None else ttl
        expires_at = None if effective_ttl is None else self._clock() + effective_ttl
        self._entries[key] = (expires_at, self._copy(value))
        self._entries.move_to_end(key)
        if self.max_entries is not None:
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
        return value

    def delete(self, key: K) -> None:
        self._entries.pop(key, None)

    def clear(self) -> None:
        self._entries.clear()

    def __contains__(self, key: object) -> bool:
        return self.get(key) is not None  # type: ignore[arg-type]

    def __len__(self) -> int:
        return sum(
            1 for expires_at, _value in self._entries.values() if self._is_fresh(expires_at)
        )

    async def get_or_load(
        self,
        key: K,
        loader: Callable[[], Awaitable[V]],
        *,
        ttl: float | None = None,
        cache_if: Callable[[V], bool] | None = None,
    ) -> V:
        """Return a cached value or load it once for concurrent callers."""

        cached = self.get(key)
        if cached is not None:
            return cached

        task = self._inflight.get(key)
        if task is None:
            task = asyncio.create_task(self._load_and_cache(key, loader, ttl, cache_if))
            self._inflight[key] = task
            task.add_done_callback(lambda done, k=key: self._finish_load(k, done))
        return await asyncio.shield(task)

    async def _load_and_cache(
        self,
        key: K,
        loader: Callable[[], Awaitable[V]],
        ttl: float | None,
        cache_if: Callable[[V], bool] | None,
    ) -> V:
        value = await loader()
        if cache_if is None or cache_if(value):
            self.set(key, value, ttl=ttl)
        return self._copy(value)

    def _finish_load(self, key: K, task: asyncio.Task[V]) -> None:
        if self._inflight.get(key) is task:
            self._inflight.pop(key, None)
        if not task.cancelled():
            # Mark the exception as retrieved even if the original caller was
            # cancelled; other awaiters still receive it from the task.
            task.exception()
