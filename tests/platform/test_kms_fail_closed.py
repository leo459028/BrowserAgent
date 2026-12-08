import base64
import json
import secrets
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from starlette.testclient import TestClient

import browser_agent.api as api
from browser_agent import models
from browser_agent.auth import ActorContext, create_access_token
from browser_agent.config import get_settings
from browser_agent.crypto.kms import (
    AwsKmsProvider,
    KmsError,
    LocalKmsProvider,
    VaultKmsProvider,
    decrypt_session_vault_payload,
    encrypt_session_vault_payload,
)

TENANT = uuid.UUID("00000000-0000-0000-0000-000000000001")
KEY32 = "01234567890123456789012345678901"


def headers(role):
    actor = ActorContext(user_id=uuid.UUID("00000000-0000-0000-0000-000000000002"), tenant_id=TENANT,
                         email="u@example.com", roles=(role,))
    return {"Authorization": f"Bearer {create_access_token(actor, settings=get_settings())}"}


def fake_transit(calls):
    """A stand-in for Vault Transit: wraps data keys with a local AES key."""
    kek = LocalKmsProvider(KEY32)

    def post(url, headers, body):
        calls.append((url, headers, body))
        if "/transit/datakey/plaintext/" in url:
            dek, wrapped = kek.generate_data_key("ba-key")
            return {"data": {"plaintext": base64.b64encode(dek).decode(),
                             "ciphertext": "vault:v1:" + base64.b64encode(wrapped).decode()}}
        if "/transit/decrypt/" in url:
            wrapped = base64.b64decode(body["ciphertext"].removeprefix("vault:v1:"))
            return {"data": {"plaintext": base64.b64encode(kek.decrypt_data_key(wrapped, "ba-key")).decode()}}
        raise AssertionError(url)

    return post


def test_local_key_must_be_exactly_32_bytes():
    for bad in ("short", "x" * 33):
        with pytest.raises(KmsError):
            LocalKmsProvider(bad)
    assert LocalKmsProvider(KEY32).status()["status"] == "active"


def test_aws_failure_raises_and_never_returns_a_key():
    client = Mock()
    client.generate_data_key.side_effect = RuntimeError("no credentials")
    client.decrypt.side_effect = RuntimeError("no credentials")
    provider = AwsKmsProvider("arn:key", client=client)
    with pytest.raises(KmsError):
        provider.generate_data_key("arn:key")
    with pytest.raises(KmsError):
        provider.decrypt_data_key(b"x" * 40, "arn:key")


def test_aws_round_trip_uses_the_client():
    dek = secrets.token_bytes(32)
    client = Mock()
    client.generate_data_key.return_value = {"Plaintext": dek, "CiphertextBlob": b"wrapped"}
    client.decrypt.return_value = {"Plaintext": dek}
    provider = AwsKmsProvider("arn:key", client=client)
    assert provider.generate_data_key("arn:key") == (dek, b"wrapped")
    assert provider.decrypt_data_key(b"wrapped", "arn:key") == dek
    client.generate_data_key.assert_called_once_with(KeyId="arn:key", KeySpec="AES_256")
    client.decrypt.assert_called_once_with(CiphertextBlob=b"wrapped", KeyId="arn:key")
    assert provider.status()["status"] == "active"


def test_vault_transit_calls_and_round_trip():
    calls = []
    provider = VaultKmsProvider("http://vault:8200", "tok", "ba-key", post=fake_transit(calls))
    dek, wrapped = provider.generate_data_key("ba-key")
    assert calls[0][0] == "http://vault:8200/v1/transit/datakey/plaintext/ba-key"
    assert calls[0][1]["X-Vault-Token"] == "tok" and calls[0][2] == {"bits": 256}
    assert len(dek) == 32 and wrapped.startswith(b"vault:v1:")
    assert provider.decrypt_data_key(wrapped, "ba-key") == dek
    assert calls[1][0] == "http://vault:8200/v1/transit/decrypt/ba-key"
    assert calls[1][2] == {"ciphertext": wrapped.decode()}


def test_vault_without_token_or_with_http_error_raises():
    with pytest.raises(KmsError):
        VaultKmsProvider("http://vault:8200", "", "ba-key", post=fake_transit([])).generate_data_key("ba-key")

    def failing(url, headers, body):
        raise OSError("connection refused")

    provider = VaultKmsProvider("http://vault:8200", "tok", "ba-key", post=failing)
    with pytest.raises(KmsError):
        provider.generate_data_key("ba-key")
    with pytest.raises(KmsError):
        provider.decrypt_data_key(b"vault:v1:abc", "ba-key")

    bad = VaultKmsProvider("http://vault:8200", "tok", "ba-key", post=lambda u, h, b: {"errors": ["denied"]})
    with pytest.raises(KmsError):
        bad.generate_data_key("ba-key")


def test_no_mock_key_strings_remain():
    assert "mock-master-key" not in Path("src/browser_agent/crypto/kms.py").read_text(encoding="utf-8")


def test_status_reports_unavailable_instead_of_raising():
    client = Mock()
    client.generate_data_key.side_effect = RuntimeError("no credentials")
    status = AwsKmsProvider("arn:key", client=client).status()
    assert status["status"] == "unavailable" and "no credentials" in status["error"]
    assert status["provider"] == "aws" and status["key_id"] == "arn:key"
    vault = VaultKmsProvider("http://vault:8200", "", "ba-key", post=fake_transit([])).status()
    assert vault["status"] == "unavailable" and vault["error"]
    calls = []
    ok = VaultKmsProvider("http://vault:8200", "tok", "ba-key", post=fake_transit(calls)).status()
    assert ok["status"] == "active" and len(calls) == 2


def test_plaintext_legacy_session_is_rejected():
    legacy = json.dumps({"cookies": [], "origins": []}).encode()
    for metadata in ({}, None, {"encryption": {"encrypted": False}}):
        with pytest.raises(ValueError):
            decrypt_session_vault_payload(legacy, metadata, tenant_id=str(TENANT))


class _ReadySession:
    def execute(self, stmt):
        return None


@pytest.fixture
def ready_client():
    app = api.create_app()
    app.dependency_overrides[api.get_session] = lambda: _ReadySession()
    return TestClient(app)


def _settings(monkeypatch, **update):
    settings = get_settings().model_copy(update={"allowlist_domains": "example.com", **update})
    monkeypatch.setattr(api, "get_settings", lambda: settings)
    return settings


def test_readyz_flags_a_wrong_length_local_key(monkeypatch, ready_client):
    _settings(monkeypatch, kms_provider="local", kms_master_key="too-short")
    body = ready_client.get("/readyz").json()
    assert body["checks"]["kms"]["ready"] is False and body["checks"]["kms"]["provider"] == "local"
    assert body["status"] == "degraded"
    assert "KMS_MASTER_KEY must be exactly 32 bytes" in body["warnings"]

    _settings(monkeypatch, kms_provider="local", kms_master_key=KEY32)
    body = ready_client.get("/readyz").json()
    assert body["checks"]["kms"]["ready"] is True and body["status"] == "ready"

    _settings(monkeypatch, kms_provider="vault", kms_master_key="ignored")
    kms = ready_client.get("/readyz").json()["checks"]["kms"]
    assert kms == {"ready": True, "provider": "vault", "message": "checked by GET /v1/ops/kms/status"}


def _storage_artifact(name, uri, metadata):
    return models.TaskArtifact(id=uuid.uuid4(), task_id=uuid.uuid4(), artifact_type="storage_state", uri=uri,
                               sha256="h", metadata_={"session_name": name, **metadata},
                               created_at=__import__("datetime").datetime.now())


def test_sessions_list_marks_undecryptable_sessions_invalid(monkeypatch):
    _settings(monkeypatch, kms_provider="local", kms_master_key=KEY32)
    provider = LocalKmsProvider(KEY32)
    good_bytes, good_meta = encrypt_session_vault_payload({"cookies": [], "origins": []}, tenant_id=str(TENANT),
                                                          provider=provider, key_id="local-kek-v1")
    blobs = {"mem://good": good_bytes, "mem://bad": b"\x00" * 64, "mem://revoked": b"\x00" * 64}
    artifacts = [
        _storage_artifact("good", "mem://good", {**good_meta, "status": "valid"}),
        _storage_artifact("bad", "mem://bad", {**good_meta, "status": "valid"}),
        _storage_artifact("old", "mem://revoked", {**good_meta, "status": "revoked"}),
    ]
    monkeypatch.setattr(api, "build_artifact_store_from_settings",
                        lambda s: SimpleNamespace(read_bytes=lambda uri: blobs[uri]))
    fake_db = SimpleNamespace(execute=lambda stmt: SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: artifacts)), close=lambda: None)
    app = api.create_app()
    app.dependency_overrides[api.get_session] = lambda: fake_db
    res = TestClient(app).get("/v1/sessions", headers=headers("operator"))
    assert res.status_code == 200
    by_name = {s["session_name"]: s for s in res.json()}
    assert by_name["good"]["status"] == "valid" and "invalid_reason" not in by_name["good"]
    assert by_name["bad"]["status"] == "invalid" and by_name["bad"]["invalid_reason"]
    assert by_name["old"]["status"] == "revoked" and "invalid_reason" not in by_name["old"]


def test_trace_artifact_download_needs_operator_or_admin(monkeypatch, tmp_path):
    _settings(monkeypatch, artifact_base_path=str(tmp_path))
    (tmp_path / "trace.zip").write_bytes(b"PK trace")
    (tmp_path / "shot.png").write_bytes(b"png")
    task = models.Task(id=uuid.uuid4(), tenant_id=TENANT, title="t", instructions="i", status="completed")
    arts = {}
    for kind, uri in (("trace", "trace.zip"), ("screenshot", "shot.png")):
        art = models.TaskArtifact(id=uuid.uuid4(), task_id=task.id, artifact_type=kind, uri=uri, sha256="h",
                                  metadata_={})
        art.task = task
        arts[kind] = art
    by_id = {a.id: a for a in arts.values()}
    fake_db = SimpleNamespace(get=lambda entity, eid: by_id.get(eid), close=lambda: None)
    app = api.create_app()
    app.dependency_overrides[api.get_session] = lambda: fake_db
    client = TestClient(app)
    trace_url = f"/v1/artifacts/{arts['trace'].id}/content"
    assert client.get(trace_url, headers=headers("creator")).status_code == 403
    assert client.get(trace_url, headers=headers("approver")).status_code == 403
    assert client.get(trace_url, headers=headers("operator")).status_code == 200
    assert client.get(trace_url, headers=headers("admin")).status_code == 200
    assert client.get(f"/v1/artifacts/{arts['screenshot'].id}/content", headers=headers("creator")).status_code == 200
