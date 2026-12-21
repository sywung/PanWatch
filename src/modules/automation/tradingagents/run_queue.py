"""本機模型的深度分析排隊。

本機模型同時只算得動一份深度分析；多檔並行會互相拖慢到全部逾時。同一台本機
模型服務的分析因此依送出順序逐一執行，雲端模型不受影響。

手動觸發的每一檔各有自己的執行緒與 event loop，所以隊伍以執行緒鎖保護，
等待端用短暫 sleep 輪詢，不佔用任何 event loop。
"""

from __future__ import annotations

import asyncio
import ipaddress
import threading
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import copy_context
from typing import Any, Callable
from urllib.parse import urlparse

__all__ = ["LocalRunSlot", "is_tracked", "local_queue_key", "run_in_worker"]

POLL_SECONDS = 1.0
_LOCAL_HOSTS = {"localhost", "host.docker.internal", "host.containers.internal"}

_lock = threading.Lock()
# 每台本機模型服務一條隊伍，隊首就是正在執行的那一檔。
_queues: dict[str, deque["LocalRunSlot"]] = {}


def reset() -> None:
    """清空隊伍（測試隔離用）。"""
    with _lock:
        _queues.clear()


def local_queue_key(base_url: Any) -> str | None:
    """本機／區網模型服務回傳隊伍鍵；雲端或無法辨識時回傳 None（不排隊）。"""
    if not isinstance(base_url, str) or not base_url:
        return None
    try:
        parsed = urlparse(base_url)
        host, port = (parsed.hostname or "").lower(), parsed.port
    except ValueError:
        return None
    if not host:
        return None
    is_local = host in _LOCAL_HOSTS or host.endswith(".local")
    if not is_local:
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return None
        is_local = address.is_private or address.is_loopback
    return f"{host}:{port or ''}" if is_local else None


def is_tracked(trace_id: str) -> bool:
    """該次分析是否仍在本程序的隊伍中（排隊或執行中）。"""
    with _lock:
        return any(slot.trace_id == trace_id for queue in _queues.values() for slot in queue)


class LocalRunSlot:
    """一次分析在隊伍中的位置。雲端模型的 acquire／release 都是空操作。"""

    def __init__(self, base_url: Any, trace_id: str):
        self.key = local_queue_key(base_url)
        self.trace_id = trace_id
        self._worker: Future | None = None

    async def acquire(self, on_wait: Callable[[int], None] | None = None) -> None:
        """排到隊首才返回；前方檔數改變時呼叫 on_wait。"""
        if self.key is None:
            return
        with _lock:
            _queues.setdefault(self.key, deque()).append(self)
        reported = None
        try:
            while (ahead := self._ahead()) > 0:
                if on_wait is not None and ahead != reported:
                    on_wait(ahead)
                    reported = ahead
                await asyncio.sleep(POLL_SECONDS)
        except BaseException:
            self._leave()
            raise

    def release(self) -> None:
        """讓出位置。背景執行緒還沒停時，等它真正結束才讓下一檔開始。"""
        if self._worker is None:
            self._leave()
        else:
            self._worker.add_done_callback(lambda _future: self._leave())

    def attach_worker(self, worker: Future) -> None:
        self._worker = worker

    def _ahead(self) -> int:
        with _lock:
            queue = _queues.get(self.key or "")
            return queue.index(self) if queue and self in queue else 0

    def _leave(self) -> None:
        with _lock:
            queue = _queues.get(self.key or "")
            if not queue or self not in queue:
                return
            queue.remove(self)
            if not queue:
                del _queues[self.key or ""]


async def run_in_worker(slot: LocalRunSlot | None, fn: Callable, /, *args, **kwargs) -> Any:
    """同 asyncio.to_thread，但把背景工作登記到 slot，逾時後仍追蹤到它結束。"""
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tradingagents")
    try:
        worker = executor.submit(copy_context().run, lambda: fn(*args, **kwargs))
    finally:
        executor.shutdown(wait=False)
    if slot is not None:
        slot.attach_worker(worker)
    return await asyncio.wrap_future(worker)
