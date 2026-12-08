"""Exception hierarchy of browser_guard. Every error the gate raises is a GuardError."""

from __future__ import annotations

from typing import Any


class GuardError(Exception):
    """Base class for every error raised by browser_guard."""


class PolicyDenied(GuardError):
    def __init__(self, message: str, *, request: Any = None, decision: Any = None) -> None:
        super().__init__(message)
        self.request = request
        self.decision = decision


class ApprovalDenied(GuardError):
    def __init__(self, message: str, *, request: Any = None, outcome: Any = None) -> None:
        super().__init__(message)
        self.request = request
        self.outcome = outcome


class ApprovalTimeout(ApprovalDenied):
    """The approval gate did not answer within approval_timeout_seconds."""


class NavigationBlocked(GuardError):
    def __init__(self, message: str, *, url: str | None = None) -> None:
        super().__init__(message)
        self.url = url


class SessionAborted(GuardError):
    def __init__(self, message: str, *, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason


class BudgetExceeded(GuardError):
    def __init__(self, message: str, *, budget: str | None = None) -> None:
        super().__init__(message)
        self.budget = budget


class AuditUnavailable(GuardError):
    """The event sink could not record an event and audit_failure is "block"."""


class ActionFailed(GuardError):
    def __init__(self, message: str, *, request: Any = None) -> None:
        super().__init__(message)
        self.request = request


class VaultError(GuardError):
    """A stored session is missing, cannot be decrypted, or is not encrypted."""
