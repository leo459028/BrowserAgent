"""Map core action request ids to platform step numbers."""

from __future__ import annotations

__all__ = ["StepTracker"]


class StepTracker:
    def __init__(self) -> None:
        self._steps: dict[str, tuple[int, str]] = {}
        self.current: tuple[int, str] | None = None

    def bind(self, request_id: str, step_no: int, action: str) -> None:
        self._steps[request_id] = (step_no, action)
        self.current = (step_no, action)

    def step_for(self, request_id: str | None) -> tuple[int, str] | None:
        if request_id is None:
            return None
        return self._steps.get(request_id)
