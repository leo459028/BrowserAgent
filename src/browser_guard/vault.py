"""Session vault: envelope-encrypted browser storage state, bound to a scope.

The wire format is byte-compatible with browser_agent.crypto.kms (version "v1.3"):
blob = 12-byte nonce + AES-256-GCM(JSON) with AAD = scope; the data key is wrapped as
12-byte nonce + AES-256-GCM(dek) under the master key with AAD = key_id.

Deliberate differences from the platform code: the local master key must be exactly 32
bytes (no padding or truncation), the scope is required, and unencrypted entries are
rejected instead of being parsed as plaintext.
"""

from __future__ import annotations

import asyncio
import base64
import json
import secrets
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .errors import VaultError
from .ports import KmsProvider, VaultStore

__all__ = [
    "FileVaultStore",
    "InMemoryVaultStore",
    "LocalKmsProvider",
    "SessionVault",
    "decrypt_payload",
    "encrypt_payload",
]

_FORMAT_VERSION = "v1.3"


class LocalKmsProvider:
    """Wraps data keys with a local 32-byte master key (AES-256-GCM)."""

    name = "local"

    def __init__(self, master_key: bytes) -> None:
        if not isinstance(master_key, (bytes, bytearray)) or len(master_key) != 32:
            raise ValueError("master key must be exactly 32 bytes")
        self._kek = bytes(master_key)

    async def generate_data_key(self, key_id: str) -> tuple[bytes, bytes]:
        dek = secrets.token_bytes(32)
        nonce = secrets.token_bytes(12)
        wrapped = nonce + AESGCM(self._kek).encrypt(nonce, dek, key_id.encode("utf-8"))
        return dek, wrapped

    async def decrypt_data_key(self, wrapped: bytes, key_id: str) -> bytes:
        if len(wrapped) < 28:
            raise ValueError("invalid wrapped data key length")
        return AESGCM(self._kek).decrypt(wrapped[:12], wrapped[12:], key_id.encode("utf-8"))


def encrypt_payload(
    payload: dict, scope: str, kms_name: str, key_id: str, dek: bytes, wrapped_dek: bytes
) -> tuple[bytes, dict]:
    if not scope:
        raise ValueError("scope is required")
    nonce = secrets.token_bytes(12)
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    blob = nonce + AESGCM(dek).encrypt(nonce, data, scope.encode("utf-8"))
    meta = {
        "encryption": {
            "encrypted": True,
            "algorithm": "AES-256-GCM",
            "kms_provider": kms_name,
            "kms_key_id": key_id,
            "encrypted_dek": base64.b64encode(wrapped_dek).decode("ascii"),
            "aad_tenant_bound": True,
            "version": _FORMAT_VERSION,
        }
    }
    return blob, meta


def decrypt_payload(blob: bytes, meta: dict, scope: str, dek: bytes) -> dict:
    if not scope:
        raise ValueError("scope is required")
    info = (meta or {}).get("encryption") or {}
    if info.get("encrypted") is not True or info.get("aad_tenant_bound") is not True:
        raise VaultError("stored session is not encrypted and scope-bound")
    if len(blob) < 28:
        raise VaultError("invalid ciphertext length")
    try:
        data = AESGCM(dek).decrypt(blob[:12], blob[12:], scope.encode("utf-8"))
        return json.loads(data.decode("utf-8"))
    except Exception as exc:
        raise VaultError("stored session cannot be decrypted (wrong scope, key or corrupted data)") from exc


class InMemoryVaultStore:
    def __init__(self) -> None:
        self._items: dict[tuple[str, str], tuple[bytes, dict]] = {}

    async def put(self, scope: str, name: str, blob: bytes, meta: dict) -> None:
        self._items[(scope, name)] = (bytes(blob), json.loads(json.dumps(meta)))

    async def get(self, scope: str, name: str) -> tuple[bytes, dict] | None:
        item = self._items.get((scope, name))
        return (item[0], json.loads(json.dumps(item[1]))) if item else None

    async def delete(self, scope: str, name: str) -> bool:
        return self._items.pop((scope, name), None) is not None


def _check_part(label: str, value: str) -> None:
    if not value or "/" in value or "\\" in value or ".." in value or ":" in value or "\x00" in value:
        raise ValueError(f"{label} must not be empty or contain path separators or '..': {value!r}")


class FileVaultStore:
    """Stores <base>/<scope>/<name>.bin and <name>.meta.json."""

    def __init__(self, base_path: str | Path) -> None:
        self.base_path = Path(base_path)

    def _paths(self, scope: str, name: str) -> tuple[Path, Path]:
        _check_part("scope", scope)
        _check_part("name", name)
        folder = self.base_path / scope
        return folder / f"{name}.bin", folder / f"{name}.meta.json"

    async def put(self, scope: str, name: str, blob: bytes, meta: dict) -> None:
        blob_path, meta_path = self._paths(scope, name)

        def _write() -> None:
            blob_path.parent.mkdir(parents=True, exist_ok=True)
            blob_path.write_bytes(blob)
            meta_path.write_text(json.dumps(meta), encoding="utf-8")

        await asyncio.to_thread(_write)

    async def get(self, scope: str, name: str) -> tuple[bytes, dict] | None:
        blob_path, meta_path = self._paths(scope, name)

        def _read() -> tuple[bytes, dict] | None:
            if not blob_path.is_file() or not meta_path.is_file():
                return None
            return blob_path.read_bytes(), json.loads(meta_path.read_text(encoding="utf-8"))

        return await asyncio.to_thread(_read)

    async def delete(self, scope: str, name: str) -> bool:
        blob_path, meta_path = self._paths(scope, name)

        def _delete() -> bool:
            existed = blob_path.is_file()
            blob_path.unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)
            return existed

        return await asyncio.to_thread(_delete)


class SessionVault:
    """Saves, loads and revokes named storage states within one scope."""

    def __init__(self, store: VaultStore, kms: KmsProvider, scope: str, key_id: str = "local-kek-v1") -> None:
        if not scope:
            raise ValueError("scope is required")
        self.store = store
        self.kms = kms
        self.scope = scope
        self.key_id = key_id

    async def save_state(self, name: str, storage_state: dict) -> dict:
        if not name:
            raise ValueError("name is required")
        dek, wrapped = await self.kms.generate_data_key(self.key_id)
        blob, meta = encrypt_payload(storage_state, self.scope, self.kms.name, self.key_id, dek, wrapped)
        await self.store.put(self.scope, name, blob, meta)
        return meta

    async def load_state(self, name: str) -> dict:
        item = await self.store.get(self.scope, name)
        if item is None:
            raise VaultError(f"no stored session named {name!r} in this scope")
        blob, meta = item
        info: dict[str, Any] = (meta or {}).get("encryption") or {}
        if info.get("encrypted") is not True:
            raise VaultError("stored session is not encrypted")
        if info.get("kms_provider") != self.kms.name:
            raise VaultError(f"stored session was encrypted by KMS provider {info.get('kms_provider')!r}")
        try:
            wrapped = base64.b64decode(info["encrypted_dek"], validate=True)
            dek = await self.kms.decrypt_data_key(wrapped, str(info.get("kms_key_id") or self.key_id))
        except Exception as exc:
            raise VaultError("stored session's data key cannot be unwrapped") from exc
        return decrypt_payload(blob, meta, self.scope, dek)

    async def revoke(self, name: str) -> bool:
        return await self.store.delete(self.scope, name)
