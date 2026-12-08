"""Approval gates. Without a configured gate every approval request is denied."""

from __future__ import annotations

from typing import Awaitable, Callable, Union

from .types import ActionRequest, ApprovalOutcome, Decision, SessionState

__all__ = ["CallbackApprovalGate", "DenyApprovalGate"]

ApprovalCallback = Callable[[ActionRequest, Decision, SessionState], Awaitable[Union[bool, ApprovalOutcome]]]


class DenyApprovalGate:
    """The default gate: fails closed."""

    async def request(self, request: ActionRequest, decision: Decision, state: SessionState) -> ApprovalOutcome:
        return ApprovalOutcome(approved=False, reason="no approval gate configured")


class CallbackApprovalGate:
    """Wraps an async callback returning a bool or an ApprovalOutcome."""

    def __init__(self, fn: ApprovalCallback) -> None:
        self.fn = fn

    async def request(self, request: ActionRequest, decision: Decision, state: SessionState) -> ApprovalOutcome:
        result = await self.fn(request, decision, state)
        if isinstance(result, ApprovalOutcome):
            return result
        if result is True:
            return ApprovalOutcome(approved=True)
        return ApprovalOutcome(approved=False, reason="denied by callback")
