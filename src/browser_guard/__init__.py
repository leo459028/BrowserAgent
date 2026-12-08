"""browser_guard: governance for browser automation, with no infrastructure.

The public API is unstable until the platform release that runs on it (v1.5.0).
"""

from .errors import (
    ActionFailed,
    ApprovalDenied,
    ApprovalTimeout,
    AuditUnavailable,
    BudgetExceeded,
    GuardError,
    NavigationBlocked,
    PolicyDenied,
    SessionAborted,
    VaultError,
)
from .ports import (
    ApprovalGate,
    ArtifactStore,
    BrowserProvider,
    ControlChannel,
    EventSink,
    FrameSink,
    KmsProvider,
    LocatorResolver,
    Policy,
    VaultStore,
)
from .types import (
    SECRET_PLACEHOLDER,
    ActionRequest,
    ActionResult,
    ApprovalOutcome,
    ControlCommand,
    Decision,
    Observation,
    SessionEvent,
    SessionState,
    StoredArtifact,
)

__all__ = [
    "SECRET_PLACEHOLDER",
    "ActionFailed",
    "ActionRequest",
    "ActionResult",
    "ApprovalDenied",
    "ApprovalGate",
    "ApprovalOutcome",
    "ApprovalTimeout",
    "ArtifactStore",
    "AuditUnavailable",
    "BrowserProvider",
    "BudgetExceeded",
    "ControlChannel",
    "ControlCommand",
    "Decision",
    "EventSink",
    "FrameSink",
    "GuardError",
    "KmsProvider",
    "LocatorResolver",
    "NavigationBlocked",
    "Observation",
    "Policy",
    "PolicyDenied",
    "SessionAborted",
    "SessionEvent",
    "SessionState",
    "StoredArtifact",
    "VaultError",
    "VaultStore",
]
