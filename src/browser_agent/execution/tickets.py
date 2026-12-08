"""Single-use tickets that authenticate the live-stream WebSocket, plus its Origin check.

A browser cannot set an ``Authorization`` header on a WebSocket, so the page first asks
``POST /v1/tasks/{id}/live-stream/ticket`` (a normal authenticated route) for a short-lived,
single-use ticket and passes it as ``?ticket=``. With ``RELIABILITY_STORE=redis`` tickets live in
Redis (``ba:ws-ticket:{ticket}``) so any API replica can consume them; otherwise in this process.
Ticket values are credentials: never log them.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from urllib.parse import urlsplit

from .control import ControlUnavailable

__all__ = ["MemoryTicketStore", "RedisTicketStore", "get_ticket_store", "origin_allowed"]


def _new_ticket() -> str:
    return secrets.token_urlsafe(32)


def _record(task_id: str, tenant_id: str, email: str) -> dict:
    return {"task_id": str(task_id), "tenant_id": str(tenant_id), "email": email}


class MemoryTicketStore:
    """Thread-safe in-process store (one per process)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tickets: dict[str, tuple[float, dict]] = {}

    def issue(self, task_id: str, tenant_id: str, email: str, ttl_seconds: int) -> str:
        ticket = _new_ticket()
        now = time.monotonic()
        with self._lock:
            # Drop expired tickets so unused ones do not accumulate.
            for key in [k for k, (expires, _) in self._tickets.items() if expires <= now]:
                del self._tickets[key]
            self._tickets[ticket] = (now + int(ttl_seconds), _record(task_id, tenant_id, email))
        return ticket

    def consume(self, ticket: str) -> dict | None:
        with self._lock:
            entry = self._tickets.pop(ticket, None)
        if entry is None or entry[0] <= time.monotonic():
            return None
        return dict(entry[1])


class RedisTicketStore:
    """Tickets as ``ba:ws-ticket:{ticket}`` → JSON, with ``EX ttl``; consumed atomically with GETDEL."""

    def __init__(self, redis_url: str) -> None:
        from redis import Redis

        self.redis_url = redis_url
        self.client = Redis.from_url(redis_url, decode_responses=True, socket_connect_timeout=2)

    @staticmethod
    def key(ticket: str) -> str:
        return f"ba:ws-ticket:{ticket}"

    def issue(self, task_id: str, tenant_id: str, email: str, ttl_seconds: int) -> str:
        ticket = _new_ticket()
        try:
            self.client.set(self.key(ticket), json.dumps(_record(task_id, tenant_id, email)), ex=int(ttl_seconds))
        except Exception as exc:
            raise ControlUnavailable(f"ticket store unavailable: {type(exc).__name__}") from exc
        return ticket

    def consume(self, ticket: str) -> dict | None:
        try:
            raw = self.client.getdel(self.key(ticket))
        except Exception as exc:
            raise ControlUnavailable(f"ticket store unavailable: {type(exc).__name__}") from exc
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None


_memory_store = MemoryTicketStore()
_redis_stores: dict[str, RedisTicketStore] = {}


def get_ticket_store(settings):
    if str(getattr(settings, "reliability_store", "memory")).lower() == "redis":
        store = _redis_stores.get(settings.redis_url)
        if store is None:
            store = _redis_stores[settings.redis_url] = RedisTicketStore(settings.redis_url)
        return store
    return _memory_store


def _normalise_origin(value: str) -> str:
    return value.strip().rstrip("/").lower()


def origin_allowed(origin: str | None, host: str | None, allowed: str) -> bool:
    """May a WebSocket with this ``Origin`` header connect?

    A missing Origin (a non-browser client) is allowed: the ticket is still required. With an empty
    allow list the origin's host[:port] must equal the request's ``Host``; otherwise the origin
    (scheme://host[:port], case-insensitive, no trailing slash) must be in the comma list.
    """
    if origin is None:
        return True
    entries = {_normalise_origin(item) for item in (allowed or "").split(",") if item.strip()}
    if entries:
        return _normalise_origin(origin) in entries
    if not host:
        return False
    try:
        netloc = urlsplit(origin.strip()).netloc
    except ValueError:
        return False
    return bool(netloc) and netloc.lower() == host.strip().lower()
