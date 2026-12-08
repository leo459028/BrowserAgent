"""Local file artifact store, the default ArtifactStore."""

from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path

from .types import StoredArtifact

__all__ = ["LocalArtifactStore"]

_SAFE_PART = re.compile(r"^[A-Za-z0-9_.-]+$")


def _check_part(name: str, value: str) -> None:
    if not value or not _SAFE_PART.match(value) or value in (".", ".."):
        raise ValueError(f"{name} must be a plain file name part, got {value!r}")


class LocalArtifactStore:
    """Writes <base>/<session_id>/<artifact_type>-<sha256[:12]><suffix>; the uri is the absolute path."""

    def __init__(self, base_path: str | Path) -> None:
        self.base_path = Path(base_path).resolve()

    async def write(
        self,
        session_id: str,
        artifact_type: str,
        data: bytes,
        *,
        suffix: str = "",
        content_type: str = "application/octet-stream",
        metadata: dict | None = None,
    ) -> StoredArtifact:
        _check_part("session_id", session_id)
        _check_part("artifact_type", artifact_type)
        if suffix:
            _check_part("suffix", suffix)
        digest = hashlib.sha256(data).hexdigest()
        path = self.base_path / session_id / f"{artifact_type}-{digest[:12]}{suffix}"

        def _write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        await asyncio.to_thread(_write)
        return StoredArtifact(
            uri=str(path),
            sha256=digest,
            content_type=content_type,
            size_bytes=len(data),
            metadata=dict(metadata or {}),
        )

    async def read(self, uri: str) -> bytes:
        path = Path(uri).resolve()
        if path != self.base_path and self.base_path not in path.parents:
            raise ValueError("artifact uri is outside the store's base path")
        return await asyncio.to_thread(path.read_bytes)
