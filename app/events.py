"""Tiny in-process pub/sub used to push live updates to the rider app and the hub console."""
from __future__ import annotations

import asyncio
import time
from typing import Any


class Bus:
    def __init__(self) -> None:
        self._subs: set[asyncio.Queue] = set()
        self.log: list[dict[str, Any]] = []  # recent events for late joiners
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def publish(self, event: dict[str, Any]) -> dict[str, Any]:
        event.setdefault("ts", time.time())
        self.log.append(event)
        del self.log[:-300]
        for q in list(self._subs):
            self._put(q, event)
        return event

    def _put(self, q: asyncio.Queue, event: dict[str, Any]) -> None:
        def put() -> None:
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(event)

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if self._loop is not None and running is not self._loop:
            self._loop.call_soon_threadsafe(put)
        else:
            put()


BUS = Bus()
