"""
Fernet symmetric encryption helpers for Naukri credentials.

Security rules:
- Always load ENCRYPTION_KEY from environment variables or Streamlit secrets.
- Never log, print, or persist plaintext passwords.
"""

from __future__ import annotations

import os
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken


class EncryptionConfigError(RuntimeError):
    """Raised when ENCRYPTION_KEY is missing or invalid."""


def _get_fernet(key: Optional[str] = None) -> Fernet:
    raw_key = key or os.environ.get("ENCRYPTION_KEY", "").strip()
    if not raw_key:
        raise EncryptionConfigError(
            "ENCRYPTION_KEY is not set. Generate one with `python crypto_utils.py` "
            "and store it in your environment variables / Streamlit secrets / GitHub Secrets."
        )
    try:
        return Fernet(raw_key.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise EncryptionConfigError(
            "ENCRYPTION_KEY is invalid. Expected a 32-byte URL-safe base64-encoded Fernet key."
        ) from exc


def generate_key() -> str:
    """Generate a new Fernet key suitable for ENCRYPTION_KEY."""
    return Fernet.generate_key().decode("utf-8")


def encrypt_password(plaintext: str, key: Optional[str] = None) -> str:
    """Encrypt a plaintext password and return a UTF-8 Fernet token."""
    if not plaintext:
        raise ValueError("Password cannot be empty.")
    fernet = _get_fernet(key)
    return fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_password(token: str, key: Optional[str] = None) -> str:
    """Decrypt a Fernet token back into plaintext in memory."""
    if not token:
        raise ValueError("Encrypted token cannot be empty.")
    fernet = _get_fernet(key)
    try:
        return fernet.decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise EncryptionConfigError(
            "Failed to decrypt password. Verify that ENCRYPTION_KEY matches the key used during registration."
        ) from exc


if __name__ == "__main__":
    print(generate_key())
