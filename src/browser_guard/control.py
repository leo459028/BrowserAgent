"""In-process control channel: pause, resume, abort and human actions for a session."""

from __future__ import annotations

import asyncio

from .types import ControlCommand

__all__ = ["InProcessControlChannel"]


class InProcessControlChannel:
    """Commands for a session wait here until the session drains them, in arrival order."""

    def __init__(self) -> None:
        self._pending: dict[str, list[ControlCommand]] = {}
        self._signals: dict[str, asyncio.Event] = {}

    def _signal(self, session_id: str) -> asyncio.Event:
        return self._signals.setdefault(session_id, asyncio.Event())

    async def send(self, session_id: str, command: ControlCommand) -> None:
        self._pending.setdefault(session_id, []).append(command)
        self._signal(session_id).set()

    async def receive(self, session_id: str, timeout: float) -> list[ControlCommand]:
        if not self._pending.get(session_id):
            signal = self._signal(session_id)
            signal.clear()
            if timeout > 0 and not self._pending.get(session_id):
                try:
                    await asyncio.wait_for(signal.wait(), timeout)
                except asyncio.TimeoutError:
                    return []
        return self._pending.pop(session_id, [])
