"""Run ownership: a run id as fencing token, and an abort injected when the task lock is lost.

When the runner moves a task to ``executing`` it writes a fresh ``metadata.reliability.run_id``.
A later write of that run first checks that the task still carries it (``owns_run``); a recovered
task has its ``run_id`` cleared, so the old run cannot overwrite the new one.
"""

from __future__ import annotations

import asyncio
import threading
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from browser_guard import ControlChannel, ControlCommand

from .. import models

__all__ = ["LockGuardedControl", "RunSuperseded", "new_run_id", "owns_run"]


class RunSuperseded(Exception):
    """This run no longer owns the task: its lock was lost or its run id was replaced."""


def new_run_id() -> str:
    return uuid.uuid4().hex


def owns_run(session: Session, task_id: uuid.UUID, run_id: str, *, for_update: bool = False) -> bool:
    """True when the task still carries run_id; read with a fresh SELECT, not the identity map.

    ``for_update`` locks the task row until the session's transaction ends (ignored by SQLite),
    so a write committed in that transaction is fenced by this check.
    """
    statement = select(models.Task.metadata_).where(models.Task.id == task_id)
    if for_update:
        statement = statement.with_for_update()
    metadata = session.execute(statement).scalar_one_or_none()
    reliability = (metadata or {}).get("reliability") or {}
    return reliability.get("run_id") == run_id


class LockGuardedControl:
    """A control channel that delivers an ``abort`` (reason ``lock_lost``) once ``lost`` is set.

    The flag is local to this process and never goes through the shared channel, so it cannot
    reach a later run of the same task.
    """

    def __init__(self, inner: ControlChannel | None, lost: threading.Event) -> None:
        self.inner = inner
        self.lost = lost

    async def receive(self, session_id: str, timeout: float) -> list[ControlCommand]:
        if self.lost.is_set():
            return [ControlCommand("abort", {"reason": "lock_lost"})]
        if self.inner is None:
            await asyncio.sleep(max(float(timeout), 0.0))
            return []
        return await self.inner.receive(session_id, timeout)

    def send(self, *args, **kwargs):
        if self.inner is not None:
            return self.inner.send(*args, **kwargs)
        return None

    def clear(self, *args, **kwargs):
        if self.inner is not None and hasattr(self.inner, "clear"):
            return self.inner.clear(*args, **kwargs)
        return None
