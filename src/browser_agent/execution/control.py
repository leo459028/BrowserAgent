"""Control channels: operator commands (pause, resume, abort, human actions) from the API to a session.

The API side calls ``send`` synchronously; the worker's session drains commands through the core
ControlChannel port (``receive``). With ``RELIABILITY_STORE=redis`` the two run in different
processes and meet in a Redis list; otherwise an in-process channel is used.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from typing import Any

from browser_guard import ControlCommand

__all__ = [
    "ControlUnavailable",
    "MemoryControlChannel",
    "RedisControlChannel",
    "get_control_channel",
]

logger = logging.getLogger(__name__)

COMMAND_TTL_SECONDS = 3600
_POLL_SLICE = 0.05


class ControlUnavailable(RuntimeError):
    """The control channel (Redis) cannot be reached."""


def _encode(command: ControlCommand) -> str:
    return json.dumps({"type": command.type, "payload": command.payload or {}, "operator": command.operator})


def _decode(raw: str | bytes) -> ControlCommand:
    data: dict[str, Any] = json.loads(raw)
    return ControlCommand(str(data.get("type")), dict(data.get("payload") or {}), operator=data.get("operator"))


class MemoryControlChannel:
    """Thread-safe in-process channel (one per process)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, list[ControlCommand]] = {}

    def send(self, task_id: str, command: ControlCommand) -> None:
        with self._lock:
            self._pending.setdefault(str(task_id), []).append(command)

    def _drain(self, task_id: str) -> list[ControlCommand]:
        with self._lock:
            return self._pending.pop(str(task_id), [])

    async def receive(self, session_id: str, timeout: float) -> list[ControlCommand]:
        deadline = time.monotonic() + max(float(timeout), 0.0)
        while True:
            items = self._drain(session_id)
            remaining = deadline - time.monotonic()
            if items or remaining <= 0:
                return items
            await asyncio.sleep(min(_POLL_SLICE, remaining))

    def clear(self, task_id: str) -> None:
        self._drain(task_id)


class RedisControlChannel:
    """Commands in the Redis list ``ba:control:{task_id}``; they expire after an hour."""

    def __init__(self, redis_url: str) -> None:
        from redis import Redis

        self.redis_url = redis_url
        self.client = Redis.from_url(redis_url, decode_responses=True, socket_connect_timeout=2)

    @staticmethod
    def key(task_id: str) -> str:
        return f"ba:control:{task_id}"

    def send(self, task_id: str, command: ControlCommand) -> None:
        try:
            pipe = self.client.pipeline()
            pipe.rpush(self.key(task_id), _encode(command))
            pipe.expire(self.key(task_id), COMMAND_TTL_SECONDS)
            pipe.execute()
        except Exception as exc:
            raise ControlUnavailable(f"control channel unavailable: {exc}") from exc

    def _receive_sync(self, session_id: str, timeout: float) -> list[ControlCommand]:
        key = self.key(session_id)
        raw: list[str] = []
        if timeout > 0:  # BLPOP with a zero timeout would block forever
            popped = self.client.blpop([key], timeout=timeout)
            if popped:
                raw.append(popped[1])
        while True:
            item = self.client.lpop(key)
            if item is None:
                break
            raw.append(item)
        return [_decode(item) for item in raw]

    async def receive(self, session_id: str, timeout: float) -> list[ControlCommand]:
        try:
            return await asyncio.to_thread(self._receive_sync, session_id, float(timeout))
        except Exception as exc:
            raise ControlUnavailable(f"control channel unavailable: {exc}") from exc

    def clear(self, task_id: str) -> None:
        try:
            self.client.delete(self.key(task_id))
        except Exception as exc:
            raise ControlUnavailable(f"control channel unavailable: {exc}") from exc


_memory_channel = MemoryControlChannel()
_redis_channels: dict[str, RedisControlChannel] = {}


def get_control_channel(settings):
    if str(getattr(settings, "reliability_store", "memory")).lower() == "redis":
        channel = _redis_channels.get(settings.redis_url)
        if channel is None:
            channel = _redis_channels[settings.redis_url] = RedisControlChannel(settings.redis_url)
        return channel
    return _memory_channel
