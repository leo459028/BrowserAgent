"""Translate platform plan steps into browser_guard action requests."""

from __future__ import annotations

from dataclasses import replace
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
    request = _base_request(step)
    if step.get("require_approval") is True:
        request.context["require_approval"] = True
    if step.get("secret") is True and step.get("action") in {"fill", "select"}:
        request = replace(request, secret_args=frozenset({"value"}))
    return request


def _base_request(step: dict[str, Any]) -> ActionRequest:
    action = step.get("action")
    if action == "goto":
        return ActionRequest(kind="goto", target=step.get("url") or step.get("target"))
    if action == "click":
        return ActionRequest(kind="click", target=step.get("target"), args=_hints(step))
    if action == "fill":
        return ActionRequest(kind="fill", target=step.get("target"), args={"value": step.get("value"), **_hints(step)})
    if action == "press":
        return ActionRequest(kind="press", target=step.get("target"), args={"key": step.get("value"), **_hints(step)})
    if action == "select":
        return ActionRequest(kind="select", target=step.get("target"), args={"value": step.get("value"), **_hints(step)})
    if action == "wait_for":
        args = {"timeout_ms": step["timeout_ms"]} if "timeout_ms" in step else {}
        return ActionRequest(kind="wait_for", target=step.get("target"), args=args)
    if action == "wait":
        return ActionRequest(kind="wait_for", target=None, args={"ms": step.get("ms")})
    if action == "extract_text":
        return ActionRequest(kind="extract_text", target=step.get("target"))
    if action == "screenshot":
        return ActionRequest(kind="screenshot", args={"full_page": True})
    raise ValueError(f"unsupported plan action: {action!r}")
