"""Action-level approval: the worker's core ApprovalGate and the broker it shares with the API.

The worker's session asks the gate for a decision on one action; the gate stores a *redacted*
pending record (``ba:approval:pending:{task_id}``) and waits for the operator's decision
(``ba:approval:decision:{task_id}:{request_id}``), which the API pushes after checking that the
decision names the pending ``request_id``. With ``RELIABILITY_STORE=redis`` the two sides meet in
Redis; otherwise an in-process broker is used.

The core hands the gate the raw request (it redacts only in its own event recorder), so the
record is built from ``ActionRequest.recorded()`` and every string goes through the task's
``Redactor`` with the request's secret values before it leaves the worker.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
from typing import Any

from browser_guard import ActionRequest, ApprovalOutcome, Decision, SessionState
from browser_guard.types import json_safe

from .control import ControlUnavailable
from .steps import StepTracker

__all__ = [
    "BrokerApprovalGate",
    "MemoryApprovalBroker",
    "RedisApprovalBroker",
    "build_pending_record",
    "get_approval_broker",
]

logger = logging.getLogger(__name__)

DECISION_TTL_SECONDS = 600
RECORD_TTL_MARGIN_SECONDS = 60
_POLL_SLICE = 0.05
_BLOCK_SLICE = 1.0  # a Redis wait blocks in short slices so a cancelled wait frees its thread quickly


def _value_of(request: ActionRequest, recorded: dict) -> Any:
    args = recorded.get("args") or {}
    if request.kind in ("fill", "select"):
        return args.get("value")
    if request.kind == "press":
        return args.get("key")
    return None


def build_pending_record(request: ActionRequest, decision: Decision, *, step_no: int | None, redactor,
                         timeout_seconds: float, now: float) -> dict:
    """The pending record shown to approvers; nothing secret survives (secret args are placeholders)."""
    secrets = request.secret_values()

    def clean(value: Any) -> Any:
        if value is None or isinstance(value, (bool, int, float)):
            return value
        if not isinstance(value, str):
            value = json.dumps(json_safe(value))
        return redactor.text(value, extra_secrets=secrets)

    recorded = request.recorded()
    healed = request.context.get("healed")
    healed = healed if isinstance(healed, dict) else {}
    value = _value_of(request, recorded)
    if value is not None and not isinstance(value, str):
        value = str(value)
    return {
        "request_id": request.id,  # an identifier the decision binds to: never rewritten
        "step_no": step_no,
        "kind": clean(request.kind),
        "target": clean(recorded.get("target")),
        "original_target": clean(healed.get("original_target")) if healed else None,
        "strategy": clean(healed.get("strategy")) if healed else None,
        "confidence": healed.get("confidence") if healed else None,
        "value": clean(value),
        "url": clean(recorded.get("url")),
        "reason": clean(decision.reason),
        "rule_id": clean(decision.rule_id),
        "requested_at": now,
        "expires_at": now + float(timeout_seconds),
    }


# --------------------------------------------------------------------------- brokers


class MemoryApprovalBroker:
    """Thread-safe in-process broker (one per process)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[float, str]] = {}
        self._decisions: dict[tuple[str, str], tuple[float, str]] = {}

    def _live_pending(self, task_id: str) -> dict | None:
        entry = self._pending.get(task_id)
        if entry is None:
            return None
        if entry[0] <= time.monotonic():
            self._pending.pop(task_id, None)
            return None
        return json.loads(entry[1])

    def put_pending(self, task_id: str, record: dict, ttl_seconds: int) -> None:
        with self._lock:
            self._pending[str(task_id)] = (time.monotonic() + int(ttl_seconds), json.dumps(record))

    def get_pending(self, task_id: str) -> dict | None:
        with self._lock:
            return self._live_pending(str(task_id))

    def clear_pending(self, task_id: str) -> None:
        with self._lock:
            self._pending.pop(str(task_id), None)

    def decide(self, task_id: str, request_id: str, outcome: dict) -> bool:
        now = time.monotonic()
        with self._lock:
            record = self._live_pending(str(task_id))
            if record is None or record.get("request_id") != request_id:
                return False
            for key in [k for k, (expires, _) in self._decisions.items() if expires <= now]:
                del self._decisions[key]
            self._decisions[(str(task_id), str(request_id))] = (now + DECISION_TTL_SECONDS, json.dumps(outcome))
            return True

    async def wait_decision(self, task_id: str, request_id: str, timeout: float) -> dict | None:
        key = (str(task_id), str(request_id))
        deadline = time.monotonic() + max(float(timeout), 0.0)
        while True:
            with self._lock:
                entry = self._decisions.pop(key, None)
            if entry is not None:
                return json.loads(entry[1])
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            await asyncio.sleep(min(_POLL_SLICE, remaining))


class RedisApprovalBroker:
    """Pending record ``ba:approval:pending:{task_id}`` (JSON, EX ttl); decisions in the list
    ``ba:approval:decision:{task_id}:{request_id}`` (EX 600)."""

    def __init__(self, redis_url: str) -> None:
        from redis import Redis

        self.redis_url = redis_url
        self.client = Redis.from_url(redis_url, decode_responses=True, socket_connect_timeout=2)

    @staticmethod
    def pending_key(task_id: str) -> str:
        return f"ba:approval:pending:{task_id}"

    @staticmethod
    def decision_key(task_id: str, request_id: str) -> str:
        return f"ba:approval:decision:{task_id}:{request_id}"

    @staticmethod
    def _unavailable(exc: Exception) -> ControlUnavailable:
        return ControlUnavailable(f"approval broker unavailable: {type(exc).__name__}")

    def put_pending(self, task_id: str, record: dict, ttl_seconds: int) -> None:
        try:
            self.client.set(self.pending_key(task_id), json.dumps(record), ex=int(ttl_seconds))
        except Exception as exc:
            raise self._unavailable(exc) from exc

    def get_pending(self, task_id: str) -> dict | None:
        try:
            raw = self.client.get(self.pending_key(task_id))
        except Exception as exc:
            raise self._unavailable(exc) from exc
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def clear_pending(self, task_id: str) -> None:
        try:
            self.client.delete(self.pending_key(task_id))
        except Exception as exc:
            raise self._unavailable(exc) from exc

    def decide(self, task_id: str, request_id: str, outcome: dict) -> bool:
        record = self.get_pending(task_id)
        if record is None or record.get("request_id") != request_id:
            return False
        key = self.decision_key(task_id, request_id)
        try:
            pipe = self.client.pipeline()
            pipe.rpush(key, json.dumps(outcome))
            pipe.expire(key, DECISION_TTL_SECONDS)
            pipe.execute()
        except Exception as exc:
            raise self._unavailable(exc) from exc
        return True

    def _pop(self, key: str, block_seconds: float) -> str | None:
        if block_seconds >= 0.01:  # BLPOP with a zero timeout would block forever
            popped = self.client.blpop([key], timeout=block_seconds)
            return popped[1] if popped else None
        return self.client.lpop(key)

    async def wait_decision(self, task_id: str, request_id: str, timeout: float) -> dict | None:
        key = self.decision_key(task_id, request_id)
        deadline = time.monotonic() + max(float(timeout), 0.0)
        while True:
            remaining = deadline - time.monotonic()
            try:
                raw = await asyncio.to_thread(self._pop, key, min(_BLOCK_SLICE, max(remaining, 0.0)))
            except Exception as exc:
                raise self._unavailable(exc) from exc
            if raw is not None:
                try:
                    data = json.loads(raw)
                except ValueError:
                    data = None
                return data if isinstance(data, dict) else {"approved": False, "reason": "malformed decision"}
            if deadline - time.monotonic() <= 0:
                return None


_memory_broker = MemoryApprovalBroker()
_redis_brokers: dict[str, RedisApprovalBroker] = {}


def get_approval_broker(settings):
    if str(getattr(settings, "reliability_store", "memory")).lower() == "redis":
        broker = _redis_brokers.get(settings.redis_url)
        if broker is None:
            broker = _redis_brokers[settings.redis_url] = RedisApprovalBroker(settings.redis_url)
        return broker
    return _memory_broker


# --------------------------------------------------------------------------- core gate


class BrokerApprovalGate:
    """Implements the core ApprovalGate port on an approval broker."""

    def __init__(self, broker, *, task_id: str, redactor, tracker: StepTracker, live_hub,
                 timeout_seconds: float) -> None:
        self.broker = broker
        self.task_id = str(task_id)
        self.redactor = redactor
        self.tracker = tracker
        self.live_hub = live_hub
        self.timeout_seconds = float(timeout_seconds)

    def _publish(self, pending: bool, request_id: str) -> None:
        if self.live_hub is None:
            return
        try:
            self.live_hub.publish_event(self.task_id, {"type": "approval_state", "pending": pending,
                                                       "request_id": request_id, "task_id": self.task_id,
                                                       "timestamp": time.time()})
        except Exception as exc:  # a missed panel update never counts as a denial
            logger.warning("task %s: approval_state not published: %s", self.task_id, type(exc).__name__)

    async def request(self, request: ActionRequest, decision: Decision, state: SessionState) -> ApprovalOutcome:
        bound = self.tracker.step_for(request.id)
        record = build_pending_record(request, decision, step_no=bound[0] if bound else None,
                                      redactor=self.redactor, timeout_seconds=self.timeout_seconds,
                                      now=time.time())
        ttl = int(math.ceil(self.timeout_seconds)) + RECORD_TTL_MARGIN_SECONDS
        try:
            # Off the event loop, so a stalled Redis cannot outlast the core's approval timeout.
            await asyncio.to_thread(self.broker.put_pending, self.task_id, record, ttl)
            self._publish(True, request.id)
            outcome = await self.broker.wait_decision(self.task_id, request.id, self.timeout_seconds)
        finally:
            try:
                self.broker.clear_pending(self.task_id)
            except Exception as exc:  # the record expires on its own (timeout + 60 s)
                logger.warning("task %s: pending approval not cleared: %s", self.task_id, type(exc).__name__)
            self._publish(False, request.id)
        if outcome is None:
            raise asyncio.TimeoutError("approval timed out")
        approver = outcome.get("approver")
        return ApprovalOutcome(approved=outcome.get("approved") is True,
                               approver=str(approver) if approver is not None else None,
                               reason=str(outcome.get("reason") or ""))
