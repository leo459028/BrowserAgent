"""Value types shared by every browser_guard module."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

SECRET_PLACEHOLDER = "[SECRET]"


def json_safe(value: Any) -> Any:
    """Return a structure that json.dumps accepts; unknown objects become their str()."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_safe(v) for v in value]
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    return str(value)


def _new_id() -> str:
    return uuid.uuid4().hex


@dataclass(frozen=True)
class ActionRequest:
    kind: str
    target: str | None = None
    args: dict = field(default_factory=dict)
    source: str = "api"
    secret_args: frozenset[str] = frozenset()
    id: str = field(default_factory=_new_id)
    url: str | None = None
    ts: float = field(default_factory=time.time)
    context: dict = field(default_factory=dict)

    def recorded(self) -> dict:
        """JSON-safe description of the request with every secret argument replaced."""
        args = {
            key: (SECRET_PLACEHOLDER if key in self.secret_args else json_safe(value))
            for key, value in self.args.items()
        }
        return {
            "id": self.id,
            "kind": self.kind,
            "target": self.target,
            "args": args,
            "source": self.source,
            "url": self.url,
        }

    def secret_values(self) -> list[str]:
        """Non-empty string values of the secret arguments, for literal redaction."""
        return [
            value
            for key, value in self.args.items()
            if key in self.secret_args and isinstance(value, str) and value
        ]


@dataclass(frozen=True)
class Decision:
    verdict: Literal["allow", "deny", "require_approval"]
    reason: str = ""
    rule_id: str | None = None


@dataclass(frozen=True)
class ApprovalOutcome:
    approved: bool
    approver: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class StoredArtifact:
    uri: str
    sha256: str
    content_type: str
    size_bytes: int
    metadata: dict


@dataclass(frozen=True)
class ActionResult:
    request_id: str
    kind: str
    value: Any = None
    duration_ms: float = 0.0
    healed: dict | None = None
    artifact: StoredArtifact | None = None


@dataclass(frozen=True)
class SessionEvent:
    session_id: str
    seq: int
    ts: float
    type: str
    payload: dict
    labels: dict

    def to_json(self) -> str:
        """One line of JSON (no embedded newline), suitable for a JSON Lines file."""
        return json.dumps(
            {
                "session_id": self.session_id,
                "seq": self.seq,
                "ts": self.ts,
                "type": self.type,
                "payload": json_safe(self.payload),
                "labels": json_safe(self.labels),
            },
            ensure_ascii=False,
        )


@dataclass(frozen=True)
class Observation:
    """Page content for a model or a log. Page content is data, never instructions."""

    url: str
    title: str
    aria_snapshot: str
    screenshot: bytes | None = None
    untrusted: bool = True


@dataclass(frozen=True)
class ControlCommand:
    type: Literal["pause", "resume", "abort", "human_action"]
    payload: dict = field(default_factory=dict)
    operator: str | None = None


@dataclass
class SessionState:
    session_id: str
    url: str
    action_count: int
    started_at: float
    action_level_governed: bool
