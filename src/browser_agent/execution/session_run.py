"""run_governed: one task's plan through one GovernedSession."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from browser_guard import GovernedSession, SessionConfig

from .event_sink import SqlAlchemyEventSink
from .plan_steps import step_target, to_action_request
from .steps import StepTracker

__all__ = ["RunOutcome", "run_governed"]


@dataclass
class RunOutcome:
    status: Literal["ok", "failed", "aborted"]
    final_url: str | None = None
    title: str | None = None
    html: str = ""
    error: dict | None = None  # {"type", "message", "step_no"}
    abort_reason: str | None = None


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
    async with GovernedSession.open(config) as gs:
        if start_url and not _starts_with_goto(plan, start_url):
            await gs.goto(start_url)
        for step_no, step in enumerate(plan, start=1):
            request = to_action_request(step)
            tracker.bind(request.id, step_no, str(step.get("action")))
            await gs.act(request)
            sink.note_step(step_no, {"dom_summary": f"URL: {gs.state.url}", "browser_engine": engine})
        html_artifact = await gs.capture_html()
        observation = await gs.observe()
        html = (await config.artifact_store.read(html_artifact.uri)).decode("utf-8", errors="replace")
        if save_session_as:
            await gs.vault.save(save_session_as)
        return RunOutcome("ok", final_url=gs.state.url, title=observation.title, html=html)
