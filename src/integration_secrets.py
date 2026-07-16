"""Secret-store boundary for tenant OAuth credentials.

Only opaque Vault UUIDs may cross back into public tables.  The module does not
read ``.env``, create Supabase clients, log values, or expose token-bearing
objects through ``repr``.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any, Protocol


class IntegrationSecretError(RuntimeError):
    def __init__(self, error_code: str):
        self.error_code = error_code
        super().__init__(error_code)


@dataclass(frozen=True, repr=False)
class OAuthSecretMaterial:
    refresh_token: str
    token_uri: str
    client_id_hint: str | None = None

    def __repr__(self) -> str:
        return "OAuthSecretMaterial(<redacted>)"

    def serialize_for_vault(self) -> str:
        token = str(self.refresh_token or "")
        if not 20 <= len(token) <= 8192:
            raise IntegrationSecretError("REFRESH_TOKEN_INVALID")
        uri = str(self.token_uri or "")
        if not uri.startswith("https://") or len(uri) > 300:
            raise IntegrationSecretError("TOKEN_URI_INVALID")
        return json.dumps({
            "refresh_token": token,
            "token_uri": uri,
            "client_id_hint": str(self.client_id_hint or "")[:120] or None,
        }, separators=(",", ":"))


class SecretStore(Protocol):
    def put_oauth_secret(self, *, organization_id: str, integration_id: str,
                         material: OAuthSecretMaterial) -> str: ...

    def get_oauth_secret(self, *, organization_id: str, integration_id: str,
                         vault_secret_id: str) -> OAuthSecretMaterial: ...

    def delete_oauth_secret(self, *, organization_id: str,
                            integration_id: str,
                            vault_secret_id: str) -> None: ...


def _uuid(value: Any, error_code: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise IntegrationSecretError(error_code) from None


def vault_secret_name(organization_id: str, integration_id: str) -> str:
    org_id = _uuid(organization_id, "ORGANIZATION_ID_INVALID")
    int_id = _uuid(integration_id, "INTEGRATION_ID_INVALID")
    return f"hirelens/oauth/{org_id}/{int_id}"


def _vault_name_matches(stored_name: Any, expected_base: str) -> bool:
    """Accept the legacy base name or one tenant-scoped version UUID."""
    value = str(stored_name or "")
    if value == expected_base:
        return True
    prefix = f"{expected_base}/"
    if not value.startswith(prefix):
        return False
    try:
        return str(uuid.UUID(value[len(prefix):])) == value[len(prefix):].lower()
    except (ValueError, TypeError, AttributeError):
        return False


class VaultSecretStore:
    """Adapter over a trusted Vault implementation.

    ``vault_adapter`` must expose ``create_secret(value, name)``,
    ``read_secret(id)`` and ``delete_secret(id)``. It belongs only in a trusted
    worker/Edge process, never the Streamlit browser process.
    """

    def __init__(self, vault_adapter: Any):
        self._vault = vault_adapter

    def __repr__(self) -> str:
        return "VaultSecretStore(<redacted-adapter>)"

    def put_oauth_secret(self, *, organization_id: str, integration_id: str,
                         material: OAuthSecretMaterial) -> str:
        # Versioning avoids overwriting a credential still used by an in-flight
        # worker; the trusted finalizer swaps the opaque reference atomically.
        name = f"{vault_secret_name(organization_id, integration_id)}/{uuid.uuid4()}"
        serialized = material.serialize_for_vault()
        try:
            result = self._vault.create_secret(serialized, name)
        except Exception:
            raise IntegrationSecretError("VAULT_WRITE_FAILED") from None
        secret_id = getattr(result, "id", None)
        if secret_id is None and isinstance(result, dict):
            secret_id = result.get("id")
        return _uuid(secret_id, "VAULT_REFERENCE_INVALID")

    def get_oauth_secret(self, *, organization_id: str, integration_id: str,
                         vault_secret_id: str) -> OAuthSecretMaterial:
        expected_name = vault_secret_name(organization_id, integration_id)
        secret_id = _uuid(vault_secret_id, "VAULT_REFERENCE_INVALID")
        try:
            result = self._vault.read_secret(secret_id)
            stored_name = getattr(result, "name", None)
            if stored_name is None and isinstance(result, dict):
                stored_name = result.get("name")
            if not _vault_name_matches(stored_name, expected_name):
                raise IntegrationSecretError("VAULT_SCOPE_MISMATCH")
            value = getattr(result, "decrypted_secret", None)
            if value is None and isinstance(result, dict):
                value = result.get("decrypted_secret")
            payload = json.loads(str(value or ""))
            material = OAuthSecretMaterial(
                refresh_token=str(payload.get("refresh_token") or ""),
                token_uri=str(payload.get("token_uri") or ""),
                client_id_hint=payload.get("client_id_hint"),
            )
            material.serialize_for_vault()  # validation only; value is discarded
            return material
        except IntegrationSecretError:
            raise
        except Exception:
            raise IntegrationSecretError("VAULT_READ_FAILED") from None

    def delete_oauth_secret(self, *, organization_id: str,
                            integration_id: str,
                            vault_secret_id: str) -> None:
        expected_name = vault_secret_name(organization_id, integration_id)
        secret_id = _uuid(vault_secret_id, "VAULT_REFERENCE_INVALID")
        try:
            result = self._vault.read_secret(secret_id)
            stored_name = getattr(result, "name", None)
            if stored_name is None and isinstance(result, dict):
                stored_name = result.get("name")
            if not _vault_name_matches(stored_name, expected_name):
                raise IntegrationSecretError("VAULT_SCOPE_MISMATCH")
            self._vault.delete_secret(secret_id)
        except IntegrationSecretError:
            raise
        except Exception:
            raise IntegrationSecretError("VAULT_DELETE_FAILED") from None


__all__ = [
    "IntegrationSecretError", "OAuthSecretMaterial", "SecretStore",
    "VaultSecretStore", "vault_secret_name",
]
