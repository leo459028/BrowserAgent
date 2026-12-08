"""Action-level approval: the worker's core ApprovalGate and the broker it shares with the API.

The worker's session asks the gate for a decision on one action; the gate stores a *redacted*
pending record (``ba:approval:pending:{task_id}``) and waits for the operator's decision
(``ba:approval:decision:{task_id}:{request_id}``). The API's ``decide`` is first-wins and atomic:
it succeeds only for the pending ``request_id`` and only once (``ba:approval:decided:{task_id}:{request_id}``);
the gate marks a request it stops waiting for as decided too, so a late decision is refused.
With ``RELIABILITY_STORE=redis`` the two sides meet in Redis; otherwise an in-process broker is used.

The core hands the gate the raw request (it redacts only in its own event recorder), so the
record is built from ``ActionRequest.recorded()`` and every string goes through the task's
``Redactor`` with the request's secret values before it leaves the worker. A secret value is
shown as the placeholder plus its length (``value_length``) only.

Every broker call the gate makes runs in a daemon thread behind a bounded wait, so a stalled
Redis can neither outlast the core's approval timeout by more than a few seconds nor block
``asyncio.run`` from returning.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
from typing import Any, Callable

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
REDIS_SOCKET_TIMEOUT_SECONDS = 5.0
_POLL_SLICE = 0.05
_BLOCK_SLICE = 1.0  # BLPOP slice; must stay below REDIS_SOCKET_TIMEOUT_SECONDS
_CALL_TIMEOUT = REDIS_SOCKET_TIMEOUT_SECONDS + 1.0  # bound on one broker call made by the gate
_CLEANUP_TIMEOUT = 2.0  # bound on the gate's clean-up (also runs while the core cancels the gate)

assert _BLOCK_SLICE < REDIS_SOCKET_TIMEOUT_SECONDS


def _arg_name(kind: str) -> str | None:
    if kind in ("fill", "select"):
        return "value"
    if kind == "press":
        return "key"
    return None


def build_pending_record(request: ActionRequest, decision: Decision, *, step_no: int | None, redactor,
                         timeout_seconds: float, now: float) -> dict:
    """The pending record shown to approvers; nothing secret survives (secret args are placeholders).

    ``value_length`` is the length of the raw value when it is a secret argument, else ``None``.
    """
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
    name = _arg_name(request.kind)
    value = (recorded.get("args") or {}).get(name) if name else None
    if value is not None and not isinstance(value, str):
        value = str(value)
    value_length = None
    if name and name in request.secret_args and request.args.get(name) is not None:
        value_length = len(str(request.args.get(name)))
    return {
        "request_id": request.id,  # an identifier the decision binds to: never rewritten
        "step_no": step_no,
        "kind": clean(request.kind),
        "target": clean(recorded.get("target")),
        "original_target": clean(healed.get("original_target")) if healed else None,
        "strategy": clean(healed.get("strategy")) if healed else None,
        "confidence": healed.get("confidence") if healed else None,
        "value": clean(value),
        "value_length": value_length,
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
        self._decided: dict[tuple[str, str], float] = {}

    def _live_pending(self, task_id: str) -> dict | None:
        entry = self._pending.get(task_id)
        if entry is None:
            return None
        if entry[0] <= time.monotonic():
            self._pending.pop(task_id, None)
            return None
        return json.loads(entry[1])

    def _purge(self, now: float) -> None:
        for key in [k for k, (expires, _) in self._decisions.items() if expires <= now]:
            del self._decisions[key]
        for key in [k for k, expires in self._decided.items() if expires <= now]:
            del self._decided[key]

    def put_pending(self, task_id: str, record: dict, ttl_seconds: int) -> None:
        with self._lock:
            self._pending[str(task_id)] = (time.monotonic() + int(ttl_seconds), json.dumps(record))

    def get_pending(self, task_id: str) -> dict | None:
        with self._lock:
            return self._live_pending(str(task_id))

    def clear_pending(self, task_id: str, request_id: str) -> None:
        """Delete the pending record only while it is still ``request_id``'s (a newer run's stays)."""
        with self._lock:
            entry = self._pending.get(str(task_id))
            if entry is not None and json.loads(entry[1]).get("request_id") == request_id:
                del self._pending[str(task_id)]

    def decide(self, task_id: str, request_id: str, outcome: dict) -> bool:
        """First wins: True once for the pending request_id; False for any other id, a second decision,
        an expired record or a request the gate stopped waiting for."""
        now = time.monotonic()
        key = (str(task_id), str(request_id))
        with self._lock:
            self._purge(now)
            record = self._live_pending(str(task_id))
            if record is None or record.get("request_id") != request_id or key in self._decided:
                return False
            self._decided[key] = now + DECISION_TTL_SECONDS
            self._decisions[key] = (now + DECISION_TTL_SECONDS, json.dumps(outcome))
            return True

    def mark_expired(self, task_id: str, request_id: str) -> bool:
        """Close the request to decisions. False when a decision already won (the caller should read it)."""
        now = time.monotonic()
        key = (str(task_id), str(request_id))
        with self._lock:
            self._purge(now)
            if key in self._decided:
                return False
            self._decided[key] = now + DECISION_TTL_SECONDS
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


# KEYS: pending, decided, decision. ARGV: request_id, outcome JSON, ttl.
_DECIDE_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
if not raw then return 0 end
local ok, rec = pcall(cjson.decode, raw)
if not ok or type(rec) ~= 'table' or rec['request_id'] ~= ARGV[1] then return 0 end
if not redis.call('SET', KEYS[2], 'decided', 'NX', 'EX', tonumber(ARGV[3])) then return 0 end
redis.call('RPUSH', KEYS[3], ARGV[2])
redis.call('EXPIRE', KEYS[3], tonumber(ARGV[3]))
return 1
"""


# KEYS: pending. ARGV: request_id. Compare-and-delete: a newer run's record is left in place.
_CLEAR_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
if not raw then return 0 end
local ok, rec = pcall(cjson.decode, raw)
if not ok or type(rec) ~= 'table' or rec['request_id'] ~= ARGV[1] then return 0 end
return redis.call('DEL', KEYS[1])
"""


class RedisApprovalBroker:
    """Pending record ``ba:approval:pending:{task_id}`` (JSON, EX ttl); decisions in the list
    ``ba:approval:decision:{task_id}:{request_id}`` (EX 600), guarded by the first-wins marker
    ``ba:approval:decided:{task_id}:{request_id}`` (SET NX, EX 600) in one Lua script."""

    def __init__(self, redis_url: str) -> None:
        from redis import Redis

        self.redis_url = redis_url
        self.client = Redis.from_url(redis_url, decode_responses=True, socket_connect_timeout=2,
                                     socket_timeout=REDIS_SOCKET_TIMEOUT_SECONDS)
        self._decide = self.client.register_script(_DECIDE_SCRIPT)
        self._clear = self.client.register_script(_CLEAR_SCRIPT)

    @staticmethod
    def pending_key(task_id: str) -> str:
        return f"ba:approval:pending:{task_id}"

    @staticmethod
    def decision_key(task_id: str, request_id: str) -> str:
        return f"ba:approval:decision:{task_id}:{request_id}"

    @staticmethod
    def decided_key(task_id: str, request_id: str) -> str:
        return f"ba:approval:decided:{task_id}:{request_id}"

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

    def clear_pending(self, task_id: str, request_id: str) -> None:
        """Delete the pending record only while it is still ``request_id``'s (a newer run's stays)."""
        try:
            self._clear(keys=[self.pending_key(task_id)], args=[str(request_id)])
        except Exception as exc:
            raise self._unavailable(exc) from exc

    def decide(self, task_id: str, request_id: str, outcome: dict) -> bool:
        try:
            won = self._decide(
                keys=[self.pending_key(task_id), self.decided_key(task_id, request_id),
                      self.decision_key(task_id, request_id)],
                args=[str(request_id), json.dumps(outcome), DECISION_TTL_SECONDS],
            )
        except Exception as exc:
            raise self._unavailable(exc) from exc
        return int(won or 0) == 1

    def mark_expired(self, task_id: str, request_id: str) -> bool:
        try:
            marked = self.client.set(self.decided_key(task_id, request_id), "expired", nx=True,
                                     ex=DECISION_TTL_SECONDS)
        except Exception as exc:
            raise self._unavailable(exc) from exc
        return bool(marked)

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
                raw = await _off_loop(self._pop, key, min(_BLOCK_SLICE, max(remaining, 0.0)),
                                      timeout=_CALL_TIMEOUT)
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


async def _off_loop(fn: Callable, *args, timeout: float):
    """Run fn in a daemon thread and wait at most ``timeout`` seconds for it.

    Not the loop's default executor: asyncio.run waits for that one at shutdown, so a stalled
    call would hold the run open. A call that outlives the wait finishes (or fails) on its own.
    """
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def settle(result, error) -> None:
        if future.done():
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(result)

    def runner() -> None:
        result, error = None, None
        try:
            result = fn(*args)
        except BaseException as exc:  # noqa: BLE001 - handed to the awaiting coroutine
            error = exc
        try:
            loop.call_soon_threadsafe(settle, result, error)
        except RuntimeError:  # the loop is closed: nobody waits any more
            pass

    threading.Thread(target=runner, daemon=True, name="approval-broker-call").start()
    return await asyncio.wait_for(future, timeout)


# --------------------------------------------------------------------------- core gate


class BrokerApprovalGate:
    """Implements the core ApprovalGate port on an approval broker.

    ``aborted_request_ids`` holds the requests that ``POST /abort`` denied (outcome key
    ``"aborted": true``, which the decision route never sets); ``run_governed`` ends such a task
    ``aborted`` instead of ``failed``.
    """

    def __init__(self, broker, *, task_id: str, redactor, tracker: StepTracker, live_hub,
                 timeout_seconds: float) -> None:
        self.broker = broker
        self.task_id = str(task_id)
        self.redactor = redactor
        self.tracker = tracker
        self.live_hub = live_hub
        self.timeout_seconds = float(timeout_seconds)
        self.aborted_request_ids: set[str] = set()

    async def _publish(self, pending: bool, request_id: str) -> None:
        if self.live_hub is None:
            return
        payload = {"type": "approval_state", "pending": pending, "request_id": request_id,
                   "task_id": self.task_id, "timestamp": time.time()}
        try:
            await _off_loop(self.live_hub.publish_event, self.task_id, payload, timeout=_CLEANUP_TIMEOUT)
        except Exception as exc:  # a missed panel update never counts as a denial
            logger.warning("task %s: approval_state not published: %s", self.task_id, type(exc).__name__)

    def _close(self, request_id: str, mark: bool) -> None:
        if mark:
            self.broker.mark_expired(self.task_id, request_id)
        self.broker.clear_pending(self.task_id, request_id)

    async def request(self, request: ActionRequest, decision: Decision, state: SessionState) -> ApprovalOutcome:
        bound = self.tracker.step_for(request.id)
        record = build_pending_record(request, decision, step_no=bound[0] if bound else None,
                                      redactor=self.redactor, timeout_seconds=self.timeout_seconds,
                                      now=time.time())
        ttl = int(math.ceil(self.timeout_seconds)) + RECORD_TTL_MARGIN_SECONDS
        outcome: dict | None = None
        closed = False
        try:
            try:
                await _off_loop(self.broker.put_pending, self.task_id, record, ttl, timeout=_CALL_TIMEOUT)
            except asyncio.TimeoutError as exc:  # a stalled broker is a gate error, not an approval timeout
                raise ControlUnavailable("approval broker did not answer") from exc
            await self._publish(True, request.id)
            outcome = await self.broker.wait_decision(self.task_id, request.id, self.timeout_seconds)
            if outcome is None:
                closed = True
                try:
                    won = await _off_loop(self.broker.mark_expired, self.task_id, request.id,
                                          timeout=_CLEANUP_TIMEOUT)
                except Exception as exc:
                    logger.warning("task %s: approval not closed: %s", self.task_id, type(exc).__name__)
                    won = True
                if not won:  # a decision arrived just as the wait ended: honour it
                    outcome = await self.broker.wait_decision(self.task_id, request.id, 0)
        finally:
            # Bounded and never raised: also runs while the core cancels the gate at its timeout.
            try:
                await _off_loop(self._close, request.id, not closed and outcome is None,
                                timeout=_CLEANUP_TIMEOUT)
            except Exception as exc:  # the record expires on its own (timeout + 60 s)
                logger.warning("task %s: pending approval not cleared: %s", self.task_id, type(exc).__name__)
            await self._publish(False, request.id)
        if outcome is None:
            raise asyncio.TimeoutError("approval timed out")
        approved = outcome.get("approved") is True
        if not approved and outcome.get("aborted") is True:
            self.aborted_request_ids.add(request.id)
        approver = outcome.get("approver")
        return ApprovalOutcome(approved=approved,
                               approver=str(approver) if approver is not None else None,
                               reason=str(outcome.get("reason") or ""))
