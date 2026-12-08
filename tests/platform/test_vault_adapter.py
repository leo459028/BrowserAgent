import uuid

import pytest
from sqlalchemy import select

from browser_agent import models
from browser_agent.crypto.kms import LocalKmsProvider as PlatformLocalKms, encrypt_session_vault_payload
from browser_agent.execution.vault import TaskArtifactVaultStore, build_session_vault
from browser_agent.storage import LocalArtifactStore
from browser_guard import VaultError
from tests.platform.conftest import TENANT

OTHER_TENANT = uuid.UUID("00000000-0000-0000-0000-0000000000aa")


def storage_rows(db):
    with db() as s:
        return list(s.execute(select(models.TaskArtifact).where(models.TaskArtifact.artifact_type == "storage_state")
                              .order_by(models.TaskArtifact.created_at)).scalars())


async def test_save_then_load_round_trip_and_row_shape(db, seed_task, tmp_path, settings32):
    vault = build_session_vault(db, LocalArtifactStore(tmp_path), settings32, tenant_id=TENANT, task_id=seed_task(db))
    await vault.save_state("portal", {"cookies": [{"name": "sid", "value": "v"}], "origins": []})
    row = storage_rows(db)[0]
    assert row.metadata_["session_name"] == "portal" and row.metadata_["cookies_count"] == 1
    assert row.metadata_["encryption"]["kms_provider"] == "local" and row.metadata_["backend"] == "local"
    assert row.uri.endswith(".enc")
    assert (await vault.load_state("portal"))["cookies"][0]["name"] == "sid"


async def test_newest_session_of_a_name_wins(db, seed_task, tmp_path, settings32):
    vault = build_session_vault(db, LocalArtifactStore(tmp_path), settings32, tenant_id=TENANT, task_id=seed_task(db))
    await vault.save_state("portal", {"cookies": [{"name": "old", "value": "1"}], "origins": []})
    await vault.save_state("portal", {"cookies": [{"name": "new", "value": "2"}], "origins": []})
    assert (await vault.load_state("portal"))["cookies"][0]["name"] == "new"


async def test_session_written_by_the_old_platform_code_still_loads(db, seed_task, tmp_path, settings32):
    task_id = seed_task(db)
    store = LocalArtifactStore(tmp_path)
    payload = {"cookies": [{"name": "legacy", "value": "x"}], "origins": []}
    blob, meta = encrypt_session_vault_payload(
        payload, tenant_id=str(TENANT), provider=PlatformLocalKms(settings32.kms_master_key), key_id="local-kek-v1"
    )
    stored = store.write_bytes(str(task_id), "storage_state", blob, ".enc", "application/octet-stream")
    with db() as s:
        s.add(models.TaskArtifact(task_id=task_id, artifact_type="storage_state", uri=stored.uri, sha256=stored.sha256,
                                  metadata_={**stored.metadata, **meta, "session_name": "legacy", "cookies_count": 1}))
        s.commit()
    vault = build_session_vault(db, store, settings32, tenant_id=TENANT, task_id=task_id)
    assert await vault.load_state("legacy") == payload


async def test_revoked_session_is_not_found(db, seed_task, tmp_path, settings32):  # Review Focus 3
    vault = build_session_vault(db, LocalArtifactStore(tmp_path), settings32, tenant_id=TENANT, task_id=seed_task(db))
    await vault.save_state("portal", {"cookies": [], "origins": []})
    assert await vault.revoke("portal") is True
    assert storage_rows(db)[0].metadata_["status"] == "revoked"
    with pytest.raises(VaultError):
        await vault.load_state("portal")


async def test_other_tenant_cannot_load(db, seed_task, tmp_path, settings32):
    store = LocalArtifactStore(tmp_path)
    vault = build_session_vault(db, store, settings32, tenant_id=TENANT, task_id=seed_task(db))
    await vault.save_state("portal", {"cookies": [], "origins": []})
    other = build_session_vault(db, store, settings32, tenant_id=OTHER_TENANT, task_id=uuid.uuid4())
    with pytest.raises(VaultError):
        await other.load_state("portal")
    wrong_scope = TaskArtifactVaultStore(db, store, tenant_id=TENANT, task_id=uuid.uuid4())
    with pytest.raises(ValueError):
        await wrong_scope.get(str(OTHER_TENANT), "portal")


async def test_unencrypted_legacy_artifact_is_rejected(db, seed_task, tmp_path, settings32):
    task_id = seed_task(db)
    store = LocalArtifactStore(tmp_path)
    stored = store.write_bytes(str(task_id), "storage_state", b'{"cookies": [], "origins": []}', ".json",
                               "application/json")
    with db() as s:
        s.add(models.TaskArtifact(task_id=task_id, artifact_type="storage_state", uri=stored.uri,
                                  metadata_={**stored.metadata, "session_name": "plain"}))
        s.commit()
    vault = build_session_vault(db, store, settings32, tenant_id=TENANT, task_id=task_id)
    with pytest.raises(VaultError):
        await vault.load_state("plain")
