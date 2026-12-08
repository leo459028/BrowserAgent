from __future__ import annotations

import base64
import json
import os
import secrets
from abc import ABC, abstractmethod
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..config import Settings, get_settings


class KmsError(RuntimeError):
    """A KMS provider could not produce or unwrap a data key. Providers never fall back."""


class KmsProvider(ABC):
    @property
    @abstractmethod
    def provider_name(self) -> str:
        pass

    @property
    @abstractmethod
    def default_key_id(self) -> str:
        pass

    @abstractmethod
    def generate_data_key(self, key_id: str) -> tuple[bytes, bytes]:
        """Return (plaintext_dek 32 bytes, encrypted_dek bytes); raise KmsError on any failure."""

    @abstractmethod
    def decrypt_data_key(self, encrypted_dek: bytes, key_id: str) -> bytes:
        """Return the 32-byte plaintext DEK; raise KmsError on any failure."""

    def _status_details(self) -> dict[str, Any]:
        return {}

    def status(self) -> dict[str, Any]:
        """Generate-then-decrypt round trip; reports unavailable instead of raising."""
        result: dict[str, Any] = {"provider": self.provider_name, "key_id": self.default_key_id,
                                  **self._status_details()}
        try:
            dek, wrapped = self.generate_data_key(self.default_key_id)
            if self.decrypt_data_key(wrapped, self.default_key_id) != dek:
                raise KmsError("data key round trip returned a different key")
        except Exception as exc:  # noqa: BLE001 - status reports, never raises
            result.update(status="unavailable", error=str(exc) or type(exc).__name__)
            return result
        result["status"] = "active"
        return result


class LocalKmsProvider(KmsProvider):
    """Development KMS: an AES-256-GCM key-encryption key wraps each data key."""

    def __init__(self, master_key: str | bytes, default_key_id: str = "local-kek-v1"):
        master_key_bytes = master_key.encode("utf-8") if isinstance(master_key, str) else bytes(master_key)
        if len(master_key_bytes) != 32:
            raise KmsError("KMS_MASTER_KEY must be exactly 32 bytes")
        self._kek = master_key_bytes
        self._default_key_id = default_key_id

    @property
    def provider_name(self) -> str:
        return "local"

    @property
    def default_key_id(self) -> str:
        return self._default_key_id

    def generate_data_key(self, key_id: str) -> tuple[bytes, bytes]:
        plaintext_dek = secrets.token_bytes(32)
        nonce = secrets.token_bytes(12)
        ciphertext = AESGCM(self._kek).encrypt(nonce, plaintext_dek, associated_data=key_id.encode("utf-8"))
        return plaintext_dek, nonce + ciphertext

    def decrypt_data_key(self, encrypted_dek: bytes, key_id: str) -> bytes:
        if len(encrypted_dek) < 28:
            raise KmsError("invalid encrypted_dek payload length")
        try:
            return AESGCM(self._kek).decrypt(encrypted_dek[:12], encrypted_dek[12:],
                                             associated_data=key_id.encode("utf-8"))
        except Exception as exc:
            raise KmsError(f"failed to decrypt data key: {exc}") from exc

    def _status_details(self) -> dict[str, Any]:
        return {"algorithm": "AES-256-GCM", "key_length_bits": 256}


class AwsKmsProvider(KmsProvider):
    """AWS KMS GenerateDataKey / Decrypt. No fallback: every failure raises KmsError."""

    def __init__(self, key_id: str, region_name: str = "us-east-1", client: Any = None):
        self.key_id = key_id
        self.region_name = region_name
        self._client = client

    @property
    def provider_name(self) -> str:
        return "aws"

    @property
    def default_key_id(self) -> str:
        return self.key_id

    def _kms(self):
        if self._client is None:
            try:
                import boto3
                self._client = boto3.client("kms", region_name=self.region_name)
            except Exception as exc:
                raise KmsError(f"AWS KMS client unavailable: {exc}") from exc
        return self._client

    def generate_data_key(self, key_id: str) -> tuple[bytes, bytes]:
        try:
            resp = self._kms().generate_data_key(KeyId=key_id or self.key_id, KeySpec="AES_256")
            return resp["Plaintext"], resp["CiphertextBlob"]
        except KmsError:
            raise
        except Exception as exc:
            raise KmsError(f"AWS KMS GenerateDataKey failed: {exc}") from exc

    def decrypt_data_key(self, encrypted_dek: bytes, key_id: str) -> bytes:
        try:
            return self._kms().decrypt(CiphertextBlob=encrypted_dek, KeyId=key_id or self.key_id)["Plaintext"]
        except KmsError:
            raise
        except Exception as exc:
            raise KmsError(f"AWS KMS Decrypt failed: {exc}") from exc

    def _status_details(self) -> dict[str, Any]:
        return {"region": self.region_name}


def _urllib_post(url: str, headers: dict, body: dict) -> dict:
    import urllib.request

    request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310 - operator-configured VAULT_ADDR
        return json.loads(response.read().decode("utf-8"))


class VaultKmsProvider(KmsProvider):
    """HashiCorp Vault Transit: datakey/plaintext and decrypt. No fallback: every failure raises KmsError."""

    def __init__(self, vault_addr: str, token: str, key_id: str = "browser-agent-session-key", post=None):
        self.vault_addr = (vault_addr or "").rstrip("/")
        self.token = token
        self.key_id = key_id
        self._post = post or _urllib_post

    @property
    def provider_name(self) -> str:
        return "vault"

    @property
    def default_key_id(self) -> str:
        return self.key_id

    def _call(self, path: str, body: dict) -> dict:
        if not self.token:
            raise KmsError("VAULT_TOKEN is empty")
        try:
            response = self._post(f"{self.vault_addr}/v1/transit/{path}", {"X-Vault-Token": self.token}, body)
        except Exception as exc:
            raise KmsError(f"Vault Transit request failed: {exc}") from exc
        data = (response or {}).get("data") if isinstance(response, dict) else None
        if not isinstance(data, dict):
            raise KmsError(f"Vault Transit returned no data: {response}")
        return data

    def generate_data_key(self, key_id: str) -> tuple[bytes, bytes]:
        data = self._call(f"datakey/plaintext/{key_id or self.key_id}", {"bits": 256})
        try:
            return base64.b64decode(data["plaintext"]), data["ciphertext"].encode("utf-8")
        except Exception as exc:
            raise KmsError(f"Vault Transit datakey response malformed: {exc}") from exc

    def decrypt_data_key(self, encrypted_dek: bytes, key_id: str) -> bytes:
        data = self._call(f"decrypt/{key_id or self.key_id}", {"ciphertext": encrypted_dek.decode("utf-8")})
        try:
            return base64.b64decode(data["plaintext"])
        except Exception as exc:
            raise KmsError(f"Vault Transit decrypt response malformed: {exc}") from exc

    def _status_details(self) -> dict[str, Any]:
        return {"vault_addr": self.vault_addr}


def get_kms_provider(settings: Settings | None = None) -> KmsProvider:
    settings = settings or get_settings()
    provider_type = (getattr(settings, "kms_provider", "local") or "local").lower()
    if provider_type == "aws":
        return AwsKmsProvider(settings.kms_key_id, settings.kms_region)
    elif provider_type == "vault":
        return VaultKmsProvider(settings.vault_addr, settings.vault_token, settings.kms_key_id)
    return LocalKmsProvider(settings.kms_master_key, settings.kms_key_id)


def encrypt_session_vault_payload(
    payload: dict,
    tenant_id: str,
    provider: KmsProvider | None = None,
    key_id: str | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """
    使用信封加密對 Session 憑證進行落盤密文化
    回傳 (ciphertext_bytes, encryption_metadata)
    """
    settings = get_settings()
    provider = provider or get_kms_provider(settings)
    target_key_id = key_id or getattr(settings, "kms_key_id", "local-kek-v1")

    plaintext_dek, encrypted_dek = provider.generate_data_key(target_key_id)

    json_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    nonce = secrets.token_bytes(12)
    aesgcm = AESGCM(plaintext_dek)

    # AAD 綁定 tenant_id，防止跨租戶竄改或替換
    associated_data = tenant_id.encode("utf-8") if tenant_id else b""
    ciphertext = aesgcm.encrypt(nonce, json_bytes, associated_data=associated_data)

    stored_bytes = nonce + ciphertext

    metadata = {
        "encryption": {
            "encrypted": True,
            "algorithm": "AES-256-GCM",
            "kms_provider": provider.provider_name,
            "kms_key_id": target_key_id,
            "encrypted_dek": base64.b64encode(encrypted_dek).decode("ascii"),
            "aad_tenant_bound": bool(tenant_id),
            "version": "v1.3",
        }
    }
    return stored_bytes, metadata


def decrypt_session_vault_payload(
    stored_bytes: bytes,
    metadata: dict[str, Any] | None,
    tenant_id: str,
    provider: KmsProvider | None = None,
) -> dict:
    """Decrypt a Session Vault payload. Metadata not marked encrypted is rejected: no plaintext parsing."""
    meta = metadata or {}
    encryption_info = meta.get("encryption") or {}
    if not encryption_info.get("encrypted"):
        raise ValueError("session payload is not encrypted; plaintext sessions are rejected")

    settings = get_settings()
    provider = provider or get_kms_provider(settings)

    key_id = encryption_info.get("kms_key_id") or getattr(settings, "kms_key_id", "local-kek-v1")
    encrypted_dek_b64 = encryption_info.get("encrypted_dek")
    if not encrypted_dek_b64:
        raise ValueError("missing encrypted_dek in session encryption metadata")

    encrypted_dek = base64.b64decode(encrypted_dek_b64)
    plaintext_dek = provider.decrypt_data_key(encrypted_dek, key_id)

    if len(stored_bytes) < 28:
        raise ValueError("invalid ciphertext length")

    nonce = stored_bytes[:12]
    ciphertext = stored_bytes[12:]
    aesgcm = AESGCM(plaintext_dek)

    associated_data = tenant_id.encode("utf-8") if encryption_info.get("aad_tenant_bound") and tenant_id else b""
    try:
        decrypted_bytes = aesgcm.decrypt(nonce, ciphertext, associated_data=associated_data)
        return json.loads(decrypted_bytes.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"failed to decrypt session vault payload: authentication tag mismatch or corrupted data ({exc})") from exc
