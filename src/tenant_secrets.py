"""Secret hygiene for the control plane — references only, never material.

Phase 1 stores **no** secret material. This module provides:
- ``SecretReference`` — an opaque pointer (e.g. a Vault secret id) with no value;
- ``redact`` / ``redact_mapping`` — scrub secret-shaped keys/values for logs;
- ``assert_no_secret_material`` — a test/guard that fails if a string carries a
  token/JWT/PAT/private-key shape.

The activation flow deliberately sends the admin an **invitation** (they set
their own password); this module asserts no password/token ever appears in a
serialized artifact.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import control_plane as cp

_REDACTED = "[REDACTED]"

# Value shapes that must never appear in logs/audit/serialized output.
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{0,}")
_PAT_RE = re.compile(r"sbp_[A-Za-z0-9]{16,}")
_GOOGLE_SECRET_RE = re.compile(r"GOCSPX-[A-Za-z0-9_-]{10,}")
_MOYASAR_RE = re.compile(r"sk_(?:live|test)_[A-Za-z0-9]{10,}")
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")
_LONG_OPAQUE_RE = re.compile(r"^[A-Za-z0-9+/_=-]{40,}$")

_MATERIAL_PATTERNS = (_JWT_RE, _PAT_RE, _GOOGLE_SECRET_RE, _MOYASAR_RE,
                      _PRIVATE_KEY_RE)


@dataclass(frozen=True)
class SecretReference:
    """An opaque reference to a secret held elsewhere (e.g. Supabase Vault).

    Holds an id/name only. Constructing one from anything that looks like real
    secret material raises immediately (fail closed).
    """
    vault_secret_id: str
    name: str = ""

    def __post_init__(self) -> None:
        assert_no_secret_material(self.vault_secret_id, where="vault_secret_id")
        assert_no_secret_material(self.name, where="secret_reference_name")

    def safe_dict(self) -> dict[str, str]:
        return {"vault_secret_id": self.vault_secret_id, "name": self.name}


def looks_like_secret_material(value: Any) -> bool:
    text = str(value or "")
    if any(pattern.search(text) for pattern in _MATERIAL_PATTERNS):
        return True
    # A bare high-entropy blob is treated as material unless it is a UUID or a
    # plain hex digest reference (those are safe identifiers).
    stripped = text.strip()
    if _LONG_OPAQUE_RE.fullmatch(stripped):
        if re.fullmatch(r"[0-9a-fA-F-]{32,64}", stripped):
            return False  # uuid / sha-256 hex reference
        return True
    return False


def assert_no_secret_material(value: Any, *, where: str = "value") -> None:
    if looks_like_secret_material(value):
        raise ValueError(f"SECRET_MATERIAL_FORBIDDEN:{where}")


def redact(value: Any) -> Any:
    if isinstance(value, str) and looks_like_secret_material(value):
        return _REDACTED
    return value


def redact_mapping(data: Any) -> Any:
    """Recursively redact secret-shaped keys and values for safe logging."""
    if isinstance(data, dict):
        result: dict[str, Any] = {}
        for key, item in data.items():
            if cp.field_name_is_secret(str(key)):
                result[str(key)] = _REDACTED
            else:
                result[str(key)] = redact_mapping(item)
        return result
    if isinstance(data, (list, tuple)):
        return [redact_mapping(item) for item in data]
    return redact(data)


def assert_no_password_in(artifact: Any) -> None:
    """Fail if a serialized artifact carries a password/temporary_password.

    Used by admin-invitation tests to prove no credential is ever delivered.
    """
    import json
    text = json.dumps(artifact, ensure_ascii=False, default=str).lower()
    for marker in ("password", "temporary_password", "temp_password", "passwd"):
        if marker in text:
            raise AssertionError(f"PASSWORD_PRESENT_IN_ARTIFACT:{marker}")


__all__ = [
    "SecretReference", "looks_like_secret_material", "assert_no_secret_material",
    "redact", "redact_mapping", "assert_no_password_in",
]
