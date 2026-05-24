# -*- coding: utf-8 -*-
"""
KMGroup 生产管理系统 - 内存 TTL 缓存

仅用于读密集、对实时性要求不高的聚合接口（如 /production/progress）。
写接口（process-state / order-state / 新增日志 等）调用 invalidate() 主动失效。
"""

import asyncio
import time
from typing import Any, Callable, Awaitable


class TTLCache:
    """简单的 asyncio-safe 内存 TTL 缓存。

    key -> (expire_ts, value)
    """

    def __init__(self, ttl_seconds: float = 60.0):
        self._ttl = float(ttl_seconds)
        self._store: dict[Any, tuple[float, Any]] = {}
        self._lock = asyncio.Lock()
        # 防止同 key 并发回源：同一 key 的多个等待者共享同一个计算 Future
        self._inflight: dict[Any, asyncio.Future] = {}

    def _now(self) -> float:
        return time.monotonic()

    def get(self, key: Any) -> tuple[bool, Any]:
        entry = self._store.get(key)
        if not entry:
            return False, None
        expire_ts, value = entry
        if expire_ts < self._now():
            self._store.pop(key, None)
            return False, None
        return True, value

    def set(self, key: Any, value: Any, ttl: float | None = None) -> None:
        ttl_value = self._ttl if ttl is None else float(ttl)
        self._store[key] = (self._now() + ttl_value, value)

    def invalidate(self, key: Any) -> None:
        self._store.pop(key, None)

    def invalidate_prefix(self, predicate: Callable[[Any], bool]) -> None:
        """删除所有 predicate(key) 为 True 的条目。"""
        doomed = [k for k in self._store if predicate(k)]
        for k in doomed:
            self._store.pop(k, None)

    def clear(self) -> None:
        self._store.clear()

    async def get_or_set(
        self,
        key: Any,
        loader: Callable[[], Awaitable[Any]],
        ttl: float | None = None,
    ) -> Any:
        """命中即返回；未命中则调用 loader 并写入。同 key 并发只回源一次。"""
        hit, value = self.get(key)
        if hit:
            return value

        async with self._lock:
            hit, value = self.get(key)
            if hit:
                return value
            future = self._inflight.get(key)
            if future is None:
                future = asyncio.get_event_loop().create_future()
                self._inflight[key] = future
                owner = True
            else:
                owner = False

        if owner:
            try:
                value = await loader()
                self.set(key, value, ttl=ttl)
                if not future.done():
                    future.set_result(value)
                return value
            except Exception as exc:
                if not future.done():
                    future.set_exception(exc)
                raise
            finally:
                async with self._lock:
                    self._inflight.pop(key, None)
        else:
            return await future
