import asyncio
import json

import pytest

from browser_guard import VaultError
from browser_guard.vault import FileVaultStore, InMemoryVaultStore, LocalKmsProvider, SessionVault
from tests.core.conftest import close, events

KEY = bytes(range(32))


def vault(scope="tenant-a", store=None):
    return SessionVault(store or InMemoryVaultStore(), LocalKmsProvider(KEY), scope)


async def test_round_trip_and_revoke():
    v = vault()
    await v.save_state("portal", {"cookies": [{"name": "sid", "value": "abc"}], "origins": []})
    assert (await v.load_state("portal"))["cookies"][0]["value"] == "abc"
    assert await v.revoke("portal") is True
    with pytest.raises(VaultError):
        await v.load_state("portal")


async def test_other_scope_and_other_key_cannot_decrypt():
    store = InMemoryVaultStore()
    await vault("tenant-a", store).save_state("s", {"cookies": [], "origins": []})
    blob, meta = await store.get("tenant-a", "s")
    await store.put("tenant-b", "s", blob, meta)
    with pytest.raises(VaultError):
        await vault("tenant-b", store).load_state("s")
    other = SessionVault(store, LocalKmsProvider(bytes(32)), "tenant-a")
    with pytest.raises(VaultError):
        await other.load_state("s")


def test_key_length_and_scope_are_enforced():
    for bad in [b"short", bytes(33)]:
        with pytest.raises(ValueError):
            LocalKmsProvider(bad)
    with pytest.raises(ValueError):
        SessionVault(InMemoryVaultStore(), LocalKmsProvider(KEY), "")


async def test_plaintext_meta_is_rejected():
    store = InMemoryVaultStore()
    await store.put("tenant-a", "s", b'{"cookies":[]}', {})
    with pytest.raises(VaultError):
        await vault(store=store).load_state("s")


async def test_stored_blob_contains_no_plaintext():
    store = InMemoryVaultStore()
    await vault(store=store).save_state("s", {"cookies": [{"value": "topsecretcookie"}], "origins": []})
    blob, meta = await store.get("tenant-a", "s")
    assert b"topsecretcookie" not in blob and "topsecretcookie" not in json.dumps(meta)


async def test_reads_payload_written_by_existing_platform_code():
    from browser_agent.crypto.kms import LocalKmsProvider as Old
    from browser_agent.crypto.kms import encrypt_session_vault_payload

    blob, meta = encrypt_session_vault_payload(
        {"cookies": [], "origins": []}, tenant_id="tenant-a", provider=Old(KEY, "local-kek-v1"), key_id="local-kek-v1"
    )
    store = InMemoryVaultStore()
    await store.put("tenant-a", "s", blob, meta)
    assert await vault(store=store).load_state("s") == {"cookies": [], "origins": []}


def test_file_store_rejects_traversal(tmp_path):
    with pytest.raises(ValueError):
        asyncio.run(FileVaultStore(tmp_path).put("../x", "s", b"", {}))


async def test_file_store_round_trip(tmp_path):
    v = vault(store=FileVaultStore(tmp_path))
    await v.save_state("portal", {"cookies": [], "origins": [{"origin": "http://localhost", "localStorage": []}]})
    assert (await v.load_state("portal"))["origins"][0]["origin"] == "http://localhost"
    assert await v.revoke("portal") is True and await v.revoke("portal") is False


async def test_session_saves_and_reuses_login_state(make_session, site):
    v = vault()
    gs = await make_session(vault=v)
    await gs.goto(site.allowed + "/index.html")
    await gs.raw_page().evaluate("localStorage.setItem('who', 'alice')")
    await gs.vault.save("portal")
    await close(gs)
    written = [e.payload for e in events(gs) if e.type == "artifact.written"]
    assert written[0]["artifact_type"] == "storage_state" and "alice" not in json.dumps(written)
    gs2 = await make_session(vault=v, use_session="portal")
    await gs2.goto(site.allowed + "/index.html")
    assert await gs2.raw_page().evaluate("localStorage.getItem('who')") == "alice"


async def test_use_session_missing_fails_closed(make_session):
    with pytest.raises(VaultError):
        await make_session(vault=vault(), use_session="nope")


async def test_use_session_requires_a_vault(make_session):
    with pytest.raises(ValueError):
        await make_session(use_session="portal")
