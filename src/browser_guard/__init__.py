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
from .approval import CallbackApprovalGate, DenyApprovalGate
from .artifacts import LocalArtifactStore
from .browser import LocalBrowserProvider, RemoteBrowserProvider
from .control import InProcessControlChannel
from .events import EventRecorder, InMemoryEventSink, JsonlEventSink
from .healing import HeuristicLocatorResolver
from .policy import Rule, RulePolicy, host_allowed
from .redaction import DEFAULT_RULES, RedactionRule, Redactor
from .session import GovernedSession, SessionConfig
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
from .vault import FileVaultStore, InMemoryVaultStore, LocalKmsProvider, SessionVault

__all__ = [
    "DEFAULT_RULES",
    "CallbackApprovalGate",
    "DenyApprovalGate",
    "EventRecorder",
    "FileVaultStore",
    "GovernedSession",
    "HeuristicLocatorResolver",
    "InMemoryEventSink",
    "InMemoryVaultStore",
    "InProcessControlChannel",
    "JsonlEventSink",
    "LocalArtifactStore",
    "LocalBrowserProvider",
    "LocalKmsProvider",
    "RedactionRule",
    "Redactor",
    "RemoteBrowserProvider",
    "Rule",
    "RulePolicy",
    "SessionConfig",
    "SessionVault",
    "host_allowed",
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
