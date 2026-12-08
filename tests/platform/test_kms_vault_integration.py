"""Vault Transit against a real dev server. Skipped unless TEST_VAULT_ADDR and TEST_VAULT_TOKEN are set
(docker compose -f docker-compose.vault.yml up -d; address http://localhost:18200, token dev-root-token)."""

import json
import os
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from browser_agent.crypto.kms import KmsError, VaultKmsProvider, get_kms_provider
from browser_agent.execution.vault import build_session_vault
from browser_agent.storage import LocalArtifactStore
from tests.platform.conftest import TENANT

VAULT_ADDR = os.environ.get("TEST_VAULT_ADDR")
VAULT_TOKEN = os.environ.get("TEST_VAULT_TOKEN")
pytestmark = pytest.mark.skipif(not (VAULT_ADDR and VAULT_TOKEN),
                                reason="TEST_VAULT_ADDR and TEST_VAULT_TOKEN are not set")
KEY_NAME = "browser-agent-it-key"


def _vault_post(path: str, body: dict) -> None:
    request = urllib.request.Request(f"{VAULT_ADDR.rstrip('/')}/v1/{path}", data=json.dumps(body).encode(),
                                     method="POST", headers={"X-Vault-Token": VAULT_TOKEN,
                                                             "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5):  # noqa: S310 - test-configured address
        pass


@pytest.fixture(scope="module", autouse=True)
def transit_key():
    try:
        _vault_post("sys/mounts/transit", {"type": "transit"})
    except urllib.error.HTTPError as exc:
        if "path is already in use" not in exc.read().decode("utf-8", "replace"):
            raise
    _vault_post(f"transit/keys/{KEY_NAME}", {})


def _settings(token: str | None = None):
    return SimpleNamespace(kms_provider="vault", kms_key_id=KEY_NAME, kms_master_key="", kms_region="us-east-1",
                           vault_addr=VAULT_ADDR, vault_token=VAULT_TOKEN if token is None else token)


def test_vault_data_key_round_trip():
    provider = get_kms_provider(_settings())
    assert isinstance(provider, VaultKmsProvider)
    dek, wrapped = provider.generate_data_key(KEY_NAME)
    assert len(dek) == 32 and wrapped.startswith(b"vault:v1:")
    assert provider.decrypt_data_key(wrapped, KEY_NAME) == dek


def test_vault_status_is_active():
    status = get_kms_provider(_settings()).status()
    assert status["status"] == "active" and status["provider"] == "vault" and status["key_id"] == KEY_NAME


async def test_session_save_and_load_through_vault(db, seed_task, tmp_path):
    vault = build_session_vault(db, LocalArtifactStore(tmp_path), _settings(), tenant_id=TENANT, task_id=seed_task(db))
    state = {"cookies": [{"name": "sid", "value": "v"}], "origins": []}
    meta = await vault.save_state("portal", state)
    assert meta["encryption"]["kms_provider"] == "vault" and meta["encryption"]["kms_key_id"] == KEY_NAME
    assert await vault.load_state("portal") == state


def test_wrong_token_fails_closed():
    provider = get_kms_provider(_settings(token="not-the-token"))
    with pytest.raises(KmsError):
        provider.generate_data_key(KEY_NAME)
    with pytest.raises(KmsError):
        provider.decrypt_data_key(b"vault:v1:AAAA", KEY_NAME)
    assert provider.status()["status"] == "unavailable"
