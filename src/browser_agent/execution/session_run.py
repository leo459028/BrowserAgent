"""run_governed: one task's plan through one GovernedSession."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal

from browser_guard import (
    ActionFailed,
    ApprovalDenied,
    ApprovalTimeout,
    AuditUnavailable,
    GovernedSession,
    GuardError,
    NavigationBlocked,
    SessionAborted,
    SessionConfig,
)

from .event_sink import SqlAlchemyEventSink
from .plan_steps import step_target, to_action_request
from .steps import StepTracker

__all__ = ["RunOutcome", "run_governed"]

logger = logging.getLogger(__name__)

# The error type Playwright reports when the browser or page went away under an action.
_INFRASTRUCTURE_ERROR_TYPES = frozenset({"TargetClosedError"})


@dataclass
class RunOutcome:
    status: Literal["ok", "failed", "aborted"]
    final_url: str | None = None
    title: str | None = None
    html: str = ""
    error: dict | None = None  # {"type", "message", "step_no"}
    abort_reason: str | None = None


def is_infrastructure(exc: BaseException, sink: SqlAlchemyEventSink) -> bool:
    """True when the error is the platform's or the browser's, not the plan's: retry, then DLQ."""
    if not isinstance(exc, GuardError) or isinstance(exc, AuditUnavailable):
        return True
    if isinstance(exc, ActionFailed):
        return (sink.last_error or {}).get("type") in _INFRASTRUCTURE_ERROR_TYPES
    return False


def _failure(exc: GuardError, sink: SqlAlchemyEventSink) -> dict:
    error = dict(sink.last_error) if sink.last_error else {"type": type(exc).__name__, "message": str(exc),
                                                            "step_no": None}
    if isinstance(exc, NavigationBlocked):
        error["type"] = "NavigationBlocked"
    return error


def _aborted_approval(exc: BaseException, config: SessionConfig) -> bool:
    """An approval denied by POST /abort ends the task aborted.

    The gate records such requests in ``aborted_request_ids`` (from the outcome key ``"aborted": true``,
    which the decision route never sets), so an approver's denial with any reason stays a failure.
    """
    if not isinstance(exc, ApprovalDenied) or isinstance(exc, ApprovalTimeout):
        return False
    request_id = getattr(getattr(exc, "request", None), "id", None)
    return request_id is not None and request_id in getattr(config.approval_gate, "aborted_request_ids", ())


def _starts_with_goto(plan: list[dict], url: str) -> bool:
    return bool(plan) and plan[0].get("action") == "goto" and step_target(plan[0]) == url


async def run_governed(
    *,
    config: SessionConfig,
    plan: list[dict],
    start_url: str | None,
    save_session_as: str | None,
    sink: SqlAlchemyEventSink,
    tracker: StepTracker,
) -> RunOutcome:
    engine = str(getattr(config.browser, "engine", None) or "unknown")
    try:
        async with GovernedSession.open(config) as gs:
            try:
                if start_url and not _starts_with_goto(plan, start_url):
                    await gs.goto(start_url)
                for step_no, step in enumerate(plan, start=1):
                    request = to_action_request(step)
                    tracker.bind(request.id, step_no, str(step.get("action")))
                    await gs.act(request)
                    sink.note_step(step_no, {"dom_summary": f"URL: {gs.state.url}", "browser_engine": engine})
                await gs.checkpoint()  # a command sent during the last step is applied before the run ends
            except GuardError as exc:
                if (not isinstance(exc, SessionAborted) and not _aborted_approval(exc, config)
                        and not is_infrastructure(exc, sink)):
                    try:  # end-of-run HTML for a deterministic failure, once
                        await gs.capture_html()
                    except Exception as capture_exc:
                        logger.warning("task %s: no HTML after a failed step: %s", config.session_id, capture_exc)
                raise
            html_artifact = await gs.capture_html()
            observation = await gs.observe()
            html = (await config.artifact_store.read(html_artifact.uri)).decode("utf-8", errors="replace")
            if save_session_as:
                await gs.vault.save(save_session_as)
            return RunOutcome("ok", final_url=gs.state.url, title=observation.title, html=html)
    except SessionAborted as exc:
        return RunOutcome("aborted", abort_reason=exc.reason)
    except ApprovalDenied as exc:
        if _aborted_approval(exc, config):
            return RunOutcome("aborted", abort_reason=f"Aborted by {exc.outcome.approver}")
        return RunOutcome("failed", error=_failure(exc, sink))
    except GuardError as exc:
        if is_infrastructure(exc, sink):
            raise
        return RunOutcome("failed", error=_failure(exc, sink))
