"""Async wrapper over the platform's synchronous artifact stores (core ArtifactStore port)."""

from __future__ import annotations

import asyncio

from browser_guard import StoredArtifact

from ..storage import ArtifactStore

__all__ = ["AsyncArtifactStore"]


class AsyncArtifactStore:
    def __init__(self, store: ArtifactStore) -> None:
        self.store = store
        self.backend: str = getattr(store, "backend", "local")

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
        stored = await asyncio.to_thread(
            self.store.write_bytes, session_id, artifact_type, data, suffix, content_type
        )
        return StoredArtifact(
            uri=stored.uri,
            sha256=stored.sha256,
            content_type=stored.content_type,
            size_bytes=stored.size_bytes,
            metadata={**(stored.metadata or {}), **(metadata or {})},
        )

    async def read(self, uri: str) -> bytes:
        return await asyncio.to_thread(self.store.read_bytes, uri)
