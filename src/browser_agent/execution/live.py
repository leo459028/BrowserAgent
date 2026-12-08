"""Live hubs: frames from the worker's session to Operations Center viewers, plus API-side events.

The worker publishes frames through the core FrameSink port (``publish``); the API publishes
takeover / abort events (``publish_event``), reads the latest frame and subscribes viewers.
With ``RELIABILITY_STORE=redis`` they meet in Redis pub/sub; otherwise in this process.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
import time
from typing import Any, AsyncIterator

from .control import ControlUnavailable
from .steps import StepTracker

__all__ = ["MemoryLiveHub", "RedisLiveHub", "get_live_hub"]

logger = logging.getLogger(__name__)

LATEST_FRAME_TTL_SECONDS = 600


def build_frame(task_id: str, jpeg: bytes, meta: dict, tracker: StepTracker | None) -> dict:
    paused = bool(meta.get("paused"))
    step = tracker.step_for(meta.get("request_id")) if tracker is not None else None
    step_no, action = (step if step else (None, None))
    if paused and tracker is not None and tracker.current is not None:
        step_no, action = tracker.current[0], "human_takeover"
    return {
        "type": "frame",
        "task_id": str(task_id),
        "timestamp": time.time(),
        "step_no": step_no,
        "action": action,
        "url": meta.get("url"),
        "data": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii"),
        "paused": paused,
    }


class MemoryLiveHub:
    """In-process hub. Publishers may run on any thread or event loop."""

    def __init__(self) -> None:
        self.tracker: StepTracker | None = None
        self._lock = threading.Lock()
        self._latest: dict[str, dict] = {}
        self._subscribers: dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]]] = {}

    def _broadcast(self, task_id: str, payload: dict) -> None:
        with self._lock:
            targets = list(self._subscribers.get(str(task_id), ()))
        for loop, queue in targets:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, payload)
            except RuntimeError:  # the subscriber's loop is closed
                pass

    async def publish(self, session_id: str, jpeg: bytes, meta: dict) -> None:
        frame = build_frame(session_id, jpeg, meta, self.tracker)
        with self._lock:
            self._latest[str(session_id)] = frame
        self._broadcast(session_id, frame)

    def publish_event(self, task_id: str, payload: dict) -> None:
        self._broadcast(task_id, payload)

    def latest_frame(self, task_id: str) -> dict | None:
        with self._lock:
            return self._latest.get(str(task_id))

    async def subscribe(self, task_id: str) -> AsyncIterator[dict]:
        queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        entry = (asyncio.get_running_loop(), queue)
        with self._lock:
            self._subscribers.setdefault(str(task_id), set()).add(entry)
            latest = self._latest.get(str(task_id))
        try:
            if latest is not None:
                yield latest
            while True:
                yield await queue.get()
        finally:
            with self._lock:
                subs = self._subscribers.get(str(task_id))
                if subs is not None:
                    subs.discard(entry)
                    if not subs:
                        self._subscribers.pop(str(task_id), None)


class RedisLiveHub:
    """Frames and events on ``ba:live:{task_id}``; the latest frame in ``ba:live:latest:{task_id}``."""

    def __init__(self, redis_url: str) -> None:
        from redis import Redis

        self.redis_url = redis_url
        self.tracker: StepTracker | None = None
        self.client = Redis.from_url(redis_url, decode_responses=True, socket_connect_timeout=2)

    @staticmethod
    def channel(task_id: str) -> str:
        return f"ba:live:{task_id}"

    @staticmethod
    def latest_key(task_id: str) -> str:
        return f"ba:live:latest:{task_id}"

    def _publish_frame_sync(self, task_id: str, frame: dict) -> None:
        data = json.dumps(frame)
        pipe = self.client.pipeline()
        pipe.set(self.latest_key(task_id), data, ex=LATEST_FRAME_TTL_SECONDS)
        pipe.publish(self.channel(task_id), data)
        pipe.execute()

    async def publish(self, session_id: str, jpeg: bytes, meta: dict) -> None:
        frame = build_frame(session_id, jpeg, meta, self.tracker)
        try:
            await asyncio.to_thread(self._publish_frame_sync, str(session_id), frame)
        except Exception as exc:  # a frame is not worth failing an action
            logger.warning("live frame for task %s not published: %s", session_id, exc)

    def publish_event(self, task_id: str, payload: dict) -> None:
        try:
            self.client.publish(self.channel(task_id), json.dumps(payload))
        except Exception as exc:
            raise ControlUnavailable(f"live hub unavailable: {exc}") from exc

    def latest_frame(self, task_id: str) -> dict | None:
        try:
            raw = self.client.get(self.latest_key(task_id))
        except Exception as exc:
            raise ControlUnavailable(f"live hub unavailable: {exc}") from exc
        return json.loads(raw) if raw else None

    async def subscribe(self, task_id: str) -> AsyncIterator[dict]:
        try:
            pubsub = self.client.pubsub(ignore_subscribe_messages=True)
            await asyncio.to_thread(pubsub.subscribe, self.channel(task_id))
            latest = await asyncio.to_thread(self.client.get, self.latest_key(task_id))
        except Exception as exc:
            raise ControlUnavailable(f"live hub unavailable: {exc}") from exc
        try:
            if latest:
                yield json.loads(latest)
            while True:
                try:
                    message = await asyncio.to_thread(pubsub.get_message, timeout=1.0)
                except Exception as exc:
                    raise ControlUnavailable(f"live hub unavailable: {exc}") from exc
                if message and message.get("type") == "message":
                    yield json.loads(message["data"])
        finally:
            try:
                pubsub.close()
            except Exception:
                pass


_memory_hub = MemoryLiveHub()
_redis_hubs: dict[str, RedisLiveHub] = {}


def get_live_hub(settings):
    if str(getattr(settings, "reliability_store", "memory")).lower() == "redis":
        hub = _redis_hubs.get(settings.redis_url)
        if hub is None:
            hub = _redis_hubs[settings.redis_url] = RedisLiveHub(settings.redis_url)
        return hub
    return _memory_hub
