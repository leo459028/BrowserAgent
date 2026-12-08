"""Session vault over task_artifacts: the platform's storage for the core SessionVault."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from sqlalchemy import select

from browser_guard import SessionVault
from browser_guard.vault import encrypt_payload

from .. import models
from ..crypto.kms import KmsProvider, get_kms_provider
from ..storage import ArtifactStore

__all__ = ["AsyncKms", "PlatformSessionVault", "TaskArtifactVaultStore", "build_session_vault"]


class AsyncKms:
    """The core's async KmsProvider port over a synchronous platform provider."""

    def __init__(self, provider: KmsProvider) -> None:
        self.provider = provider
        self.name: str = provider.provider_name

    async def generate_data_key(self, key_id: str) -> tuple[bytes, bytes]:
        return await asyncio.to_thread(self.provider.generate_data_key, key_id)

    async def decrypt_data_key(self, wrapped: bytes, key_id: str) -> bytes:
        return await asyncio.to_thread(self.provider.decrypt_data_key, wrapped, key_id)


class TaskArtifactVaultStore:
    """VaultStore port: one storage_state task artifact per save, scoped to a tenant."""

    def __init__(self, session_factory, store: ArtifactStore, *, tenant_id: uuid.UUID, task_id: uuid.UUID) -> None:
        self.session_factory = session_factory
        self.store = store
        self.tenant_id = tenant_id
        self.task_id = task_id

    def _check_scope(self, scope: str) -> None:
        if scope != str(self.tenant_id):
            raise ValueError("vault scope must be the task's tenant id")

    def _matching(self, session, name: str) -> list[models.TaskArtifact]:
        rows = session.execute(
            select(models.TaskArtifact)
            .join(models.Task, models.Task.id == models.TaskArtifact.task_id)
            .where(models.Task.tenant_id == self.tenant_id, models.TaskArtifact.artifact_type == "storage_state")
            .order_by(models.TaskArtifact.created_at.desc())
        ).scalars().all()
        return [row for row in rows if (row.metadata_ or {}).get("session_name") == name]

    async def get(self, scope: str, name: str) -> tuple[bytes, dict] | None:
        self._check_scope(scope)
        with self.session_factory() as session:
            rows = self._matching(session, name)
            if not rows:
                return None
            newest = rows[0]
            meta = dict(newest.metadata_ or {})
            uri = newest.uri
        if meta.get("status") == "revoked":
            return None
        blob = await asyncio.to_thread(self.store.read_bytes, uri)
        return blob, meta

    async def put(self, scope: str, name: str, blob: bytes, meta: dict) -> None:
        self._check_scope(scope)
        stored = await asyncio.to_thread(
            self.store.write_bytes, str(self.task_id), "storage_state", blob, ".enc", "application/octet-stream"
        )
        with self.session_factory() as session:
            session.add(models.TaskArtifact(
                task_id=self.task_id,
                artifact_type="storage_state",
                uri=stored.uri,
                sha256=stored.sha256,
                metadata_={**(stored.metadata or {}), **meta, "session_name": name},
            ))
            session.commit()

    async def delete(self, scope: str, name: str) -> bool:
        self._check_scope(scope)
        with self.session_factory() as session:
            rows = self._matching(session, name)
            for row in rows:
                row.metadata_ = {**(row.metadata_ or {}), "status": "revoked"}
            session.commit()
            return bool(rows)


class PlatformSessionVault(SessionVault):
    """SessionVault that also records the cookie count in the artifact metadata."""

    async def save_state(self, name: str, storage_state: dict) -> dict:
        if not name:
            raise ValueError("name is required")
        dek, wrapped = await self.kms.generate_data_key(self.key_id)
        blob, meta = encrypt_payload(storage_state, self.scope, self.kms.name, self.key_id, dek, wrapped)
        meta = {**meta, "cookies_count": len(storage_state.get("cookies", []) or [])}
        await self.store.put(self.scope, name, blob, meta)
        return meta


def build_session_vault(session_factory, store: ArtifactStore, settings: Any, *, tenant_id: uuid.UUID,
                        task_id: uuid.UUID) -> PlatformSessionVault:
    return PlatformSessionVault(
        TaskArtifactVaultStore(session_factory, store, tenant_id=tenant_id, task_id=task_id),
        AsyncKms(get_kms_provider(settings)),
        scope=str(tenant_id),
        key_id=settings.kms_key_id,
    )
