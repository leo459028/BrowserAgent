"""Platform action policy: a plan step flagged ``require_approval`` needs an operator's approval."""

from __future__ import annotations

from browser_guard import ActionRequest, Decision, SessionState
from browser_guard.policy import RulePolicy

__all__ = ["StepApprovalPolicy"]


class StepApprovalPolicy:
    """``require_approval`` (rule ``plan_step``) for a flagged plan step, else the inner policy's decision.

    A deny from the inner policy still wins over the flag: the flag can only make a step stricter.
    """

    def __init__(self, inner=None) -> None:
        self.inner = inner if inner is not None else RulePolicy()

    @property
    def needs_target_text(self) -> bool:
        return bool(getattr(self.inner, "needs_target_text", False))

    async def evaluate(self, request: ActionRequest, state: SessionState) -> Decision:
        decision = await self.inner.evaluate(request, state)
        if decision.verdict != "deny" and request.context.get("require_approval") is True:
            return Decision("require_approval", reason="plan step requires approval", rule_id="plan_step")
        return decision
