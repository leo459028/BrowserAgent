"""Ports: the protocols through which a session reaches everything outside itself."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from .types import (
    ActionRequest,
    ApprovalOutcome,
    ControlCommand,
    Decision,
    SessionEvent,
    SessionState,
    StoredArtifact,
)

if TYPE_CHECKING:  # pragma: no cover
    from playwright.async_api import Browser, Page


@runtime_checkable
class Policy(Protocol):
    async def evaluate(self, request: ActionRequest, state: SessionState) -> Decision: ...


@runtime_checkable
class ApprovalGate(Protocol):
    async def request(
        self, request: ActionRequest, decision: Decision, state: SessionState
    ) -> ApprovalOutcome: ...


@runtime_checkable
class EventSink(Protocol):
    async def emit(self, event: SessionEvent) -> None: ...


@runtime_checkable
class ArtifactStore(Protocol):
    async def write(
        self,
        session_id: str,
        artifact_type: str,
        data: bytes,
        *,
        suffix: str = "",
        content_type: str = "application/octet-stream",
        metadata: dict | None = None,
    ) -> StoredArtifact: ...

    async def read(self, uri: str) -> bytes: ...


@runtime_checkable
class VaultStore(Protocol):
    async def put(self, scope: str, name: str, blob: bytes, meta: dict) -> None: ...

    async def get(self, scope: str, name: str) -> tuple[bytes, dict] | None: ...

    async def delete(self, scope: str, name: str) -> bool: ...


@runtime_checkable
class KmsProvider(Protocol):
    name: str

    async def generate_data_key(self, key_id: str) -> tuple[bytes, bytes]:
        """Return (plaintext 32-byte data key, wrapped data key)."""
        ...

    async def decrypt_data_key(self, wrapped: bytes, key_id: str) -> bytes: ...


@runtime_checkable
class ControlChannel(Protocol):
    async def receive(self, session_id: str, timeout: float) -> list[ControlCommand]:
        """Drain pending commands; wait up to timeout seconds when none are pending."""
        ...


@runtime_checkable
class FrameSink(Protocol):
    async def publish(self, session_id: str, jpeg: bytes, meta: dict) -> None: ...


@runtime_checkable
class BrowserProvider(Protocol):
    async def acquire(self) -> "Browser": ...

    async def release(self, browser: "Browser") -> None: ...


@runtime_checkable
class LocatorResolver(Protocol):
    async def resolve(self, page: "Page", request: ActionRequest, timeout_ms: int) -> dict[str, Any] | None:
        """None means no substitute; otherwise target, strategy, confidence, original_target."""
        ...
