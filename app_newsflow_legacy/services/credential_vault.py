"""Encrypted credential vault.

File: app/services/credential_vault.py
Purpose: Encrypt and decrypt account/session credentials at rest using
    symmetric Fernet encryption. Plaintext credentials are never persisted or
    logged (Correctness Property 10 / Requirement 13.7).
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

import base64
import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from app_newsflow_legacy.core.exceptions import ConfigError, CredentialVaultError

# Iterations for passphrase-based key derivation. High enough to slow brute
# force while remaining instant for a single unlock at startup.
_PBKDF2_ITERATIONS = 480_000
# Fixed application salt namespace. A per-install salt may be supplied to
# ``from_passphrase`` for stronger isolation; this default keeps derivation
# deterministic when only a passphrase is configured.
_DEFAULT_SALT = b"newsflow-ai-credential-vault-v1"


class CredentialVault:
    """Symmetric encryption boundary for account credentials.

    The vault wraps a :class:`~cryptography.fernet.Fernet` (or
    :class:`~cryptography.fernet.MultiFernet` for key rotation) instance. All
    credential material crosses this boundary as ciphertext when persisted and
    is only decrypted transiently in memory when an upload integration needs it.

    Security:
        - Plaintext is never written to disk or logs by this class.
        - ``__repr__`` deliberately hides the key.
    """

    def __init__(self, fernet: Fernet | MultiFernet) -> None:
        """Initialize with a configured Fernet engine.

        Args:
            fernet: A ``Fernet`` or ``MultiFernet`` used for encrypt/decrypt.
        """
        self._fernet = fernet

    @classmethod
    def from_key(cls, key: str | bytes) -> CredentialVault:
        """Build a vault from a urlsafe-base64 Fernet key.

        Args:
            key: A 32-byte urlsafe-base64-encoded key (44 characters), as
                produced by :meth:`generate_key`.

        Returns:
            A ready-to-use :class:`CredentialVault`.

        Raises:
            ConfigError: If the key is not a valid Fernet key.
        """
        raw = key.encode("ascii") if isinstance(key, str) else key
        try:
            return cls(Fernet(raw))
        except (ValueError, TypeError) as exc:
            raise ConfigError(f"Invalid vault key: {exc}") from exc

    @classmethod
    def from_keys(cls, keys: list[str | bytes]) -> CredentialVault:
        """Build a vault supporting key rotation from multiple keys.

        Decryption is attempted with each key in order; encryption always uses
        the first key. This enables rotating keys without re-encrypting all
        stored credentials at once.

        Args:
            keys: One or more Fernet keys, newest first.

        Returns:
            A :class:`CredentialVault` backed by a ``MultiFernet``.

        Raises:
            ConfigError: If no keys are supplied or any key is invalid.
        """
        if not keys:
            raise ConfigError("At least one vault key is required.")
        fernets: list[Fernet] = []
        for key in keys:
            raw = key.encode("ascii") if isinstance(key, str) else key
            try:
                fernets.append(Fernet(raw))
            except (ValueError, TypeError) as exc:
                raise ConfigError(f"Invalid vault key: {exc}") from exc
        return cls(MultiFernet(fernets))

    @classmethod
    def from_passphrase(
        cls, passphrase: str, *, salt: bytes | None = None
    ) -> CredentialVault:
        """Derive a vault key from a human passphrase via PBKDF2-HMAC-SHA256.

        Args:
            passphrase: The secret passphrase. Must be non-empty.
            salt: Optional salt; a fixed application salt is used if omitted.

        Returns:
            A :class:`CredentialVault` whose key is derived from the passphrase.

        Raises:
            ConfigError: If the passphrase is empty.
        """
        if not passphrase:
            raise ConfigError("Vault passphrase must not be empty.")
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt or _DEFAULT_SALT,
            iterations=_PBKDF2_ITERATIONS,
        )
        derived = kdf.derive(passphrase.encode("utf-8"))
        key = base64.urlsafe_b64encode(derived)
        return cls(Fernet(key))

    @staticmethod
    def generate_key() -> str:
        """Generate a new random Fernet key.

        Returns:
            A urlsafe-base64-encoded 32-byte key as an ASCII string.
        """
        return Fernet.generate_key().decode("ascii")

    def encrypt(self, plaintext: str) -> str:
        """Encrypt a plaintext string.

        Args:
            plaintext: The secret string to encrypt.

        Returns:
            A urlsafe-base64 ciphertext token (safe to persist).
        """
        token = self._fernet.encrypt(plaintext.encode("utf-8"))
        return token.decode("ascii")

    def decrypt(self, token: str) -> str:
        """Decrypt a ciphertext token produced by :meth:`encrypt`.

        Args:
            token: The ciphertext token.

        Returns:
            The recovered plaintext string.

        Raises:
            CredentialVaultError: If the token is invalid, tampered with, or was
                encrypted with a different key.
        """
        try:
            plaintext = self._fernet.decrypt(token.encode("ascii"))
        except (InvalidToken, ValueError, TypeError) as exc:
            # Do not include token or key material in the error message.
            raise CredentialVaultError("Failed to decrypt credentials.") from exc
        return plaintext.decode("utf-8")

    def encrypt_credentials(self, credentials: dict[str, Any]) -> str:
        """Encrypt a credentials mapping to a single ciphertext token.

        The mapping is serialized to compact JSON before encryption.

        Args:
            credentials: Credential fields (tokens, ids, secrets).

        Returns:
            A ciphertext token suitable for storing account/session credentials.
        """
        payload = json.dumps(credentials, separators=(",", ":"), sort_keys=True)
        return self.encrypt(payload)

    def decrypt_credentials(self, token: str) -> dict[str, Any]:
        """Decrypt a credentials token back into a mapping.

        Args:
            token: The ciphertext token.

        Returns:
            The decrypted credentials mapping.

        Raises:
            CredentialVaultError: If decryption fails or the payload is not a JSON object.
        """
        payload = self.decrypt(token)
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise CredentialVaultError("Decrypted credentials are not valid JSON.") from exc
        if not isinstance(data, dict):
            raise CredentialVaultError("Decrypted credentials are not a JSON object.")
        return data

    def __repr__(self) -> str:
        """Return a representation that never exposes key material."""
        return "CredentialVault(key=<redacted>)"


def build_vault_from_config(vault_key: str | None) -> CredentialVault:
    """Construct a :class:`CredentialVault` from a configured key/passphrase.

    A value that parses as a valid Fernet key is used directly; otherwise it is
    treated as a passphrase and a key is derived from it.

    Args:
        vault_key: The configured ``vault_key`` value (key or passphrase).

    Returns:
        A ready-to-use :class:`CredentialVault`.

    Raises:
        ConfigError: If no vault key/passphrase is configured.
    """
    if not vault_key:
        raise ConfigError(
            "Credential vault is not configured: set 'vault_key' to a Fernet "
            "key or passphrase."
        )
    try:
        return CredentialVault.from_key(vault_key)
    except ConfigError:
        # Not a raw Fernet key; treat the configured value as a passphrase.
        return CredentialVault.from_passphrase(vault_key)
