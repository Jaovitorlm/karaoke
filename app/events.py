"""Barramento de eventos thread-safe → Server-Sent Events.

O worker do pipeline roda numa thread comum; os clientes SSE vivem no event loop do uvicorn.
`publish` pode ser chamado de qualquer thread: entrega via loop.call_soon_threadsafe.
"""
import asyncio
import collections
import threading


class EventBus:
    def __init__(self) -> None:
        self._subs: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
        self._lock = threading.Lock()
        # Histórico numerado para quem não consegue manter o SSE aberto (o túnel gratuito do
        # Cloudflare não repassa SSE): esses clientes perguntam "o que houve depois do nº N?".
        self.seq = 0
        self._log: collections.deque[tuple[int, dict]] = collections.deque(maxlen=1000)

    def since(self, seq: int) -> tuple[int, list[dict]]:
        with self._lock:
            return self.seq, [e for n, e in self._log if n > seq]

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        with self._lock:
            self._subs.add((asyncio.get_running_loop(), q))
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subs = {s for s in self._subs if s[1] is not q}

    def publish(self, event: dict) -> None:
        with self._lock:
            self.seq += 1
            self._log.append((self.seq, event))
            subs = list(self._subs)
        for loop, q in subs:
            loop.call_soon_threadsafe(self._put, q, event)

    @staticmethod
    def _put(q: asyncio.Queue, event: dict) -> None:
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:  # cliente lento: descarta em vez de travar o worker
            pass


bus = EventBus()
