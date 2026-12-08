"""Translate platform plan steps into browser_guard action requests."""

from __future__ import annotations

from typing import Any

from browser_guard import ActionRequest

__all__ = ["step_target", "to_action_request"]

# Optional hints the core resolver reads from ActionRequest.args.
_HEALING_HINTS = ("fallback_selectors", "instruction")


def step_target(step: dict[str, Any]) -> str | None:
    return step.get("target") or step.get("url")


def _hints(step: dict[str, Any]) -> dict[str, Any]:
    return {key: step[key] for key in _HEALING_HINTS if key in step}


def to_action_request(step: dict[str, Any]) -> ActionRequest:
    action = step.get("action")
    if action == "goto":
        return ActionRequest(kind="goto", target=step.get("url") or step.get("target"))
    if action == "click":
        return ActionRequest(kind="click", target=step.get("target"), args=_hints(step))
    if action == "fill":
        return ActionRequest(kind="fill", target=step.get("target"), args={"value": step.get("value"), **_hints(step)})
    if action == "press":
        return ActionRequest(kind="press", target=step.get("target"), args={"key": step.get("value"), **_hints(step)})
    if action == "wait":
        return ActionRequest(kind="wait_for", target=None, args={"ms": step.get("ms")})
    if action == "extract_text":
        return ActionRequest(kind="extract_text", target=step.get("target"))
    if action == "screenshot":
        return ActionRequest(kind="screenshot", args={"full_page": True})
    raise ValueError(f"unsupported plan action: {action!r}")
