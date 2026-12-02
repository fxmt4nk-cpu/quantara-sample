"""Runtime cryptographic key resolution for Alpha Factory worker durability.

Provides secure key injection without persisting plaintext credentials in PostgreSQL.
Keys are resolved from environment variables or secure vault at worker startup.
"""

from __future__ import annotations

import os
from typing import Protocol

__all__ = ["KeyProvider", "EnvironmentKeyProvider"]


class KeyProvider(Protocol):
    """Protocol for runtime resolution of Alpha Factory cryptographic keys."""

    def resolve_keys(self, research_key_id: str, judge_key_id: str) -> tuple[bytes, bytes]:
        """Resolve research signing key and judge enclave key at runtime.
        
        Args:
            research_key_id: Key identifier for research worker signing (e.g., "research_worker_primary_2026")
            judge_key_id: Key identifier for judge enclave signing (e.g., "judge_kms_primary_2026")
            
        Returns:
            Tuple of (research_signing_key, judge_enclave_key) as bytes
            
        Raises:
            KeyError: If requested key_id cannot be resolved
        """
        ...


class EnvironmentKeyProvider:
    """Development key provider resolving from environment variables with key ID validation.
    
    Production deployments should use a secure vault (HashiCorp Vault, AWS Secrets Manager, etc.)
    with key rotation and audit logging.
    """

    # Supported key IDs in development environment
    SUPPORTED_KEY_IDS = {
        "research_worker_primary_2026": "QUANTARA_RESEARCH_KEY",
        "judge_kms_primary_2026": "QUANTARA_JUDGE_KEY",
    }

    def resolve_keys(self, research_key_id: str, judge_key_id: str) -> tuple[bytes, bytes]:
        """Resolve keys from environment with key ID binding and validation."""
        # Validate key IDs are supported
        if research_key_id not in self.SUPPORTED_KEY_IDS:
            raise KeyError(
                f"Unsupported research key ID '{research_key_id}'. "
                f"Supported IDs: {list(self.SUPPORTED_KEY_IDS.keys())}"
            )
        if judge_key_id not in self.SUPPORTED_KEY_IDS:
            raise KeyError(
                f"Unsupported judge key ID '{judge_key_id}'. "
                f"Supported IDs: {list(self.SUPPORTED_KEY_IDS.keys())}"
            )

        # Resolve keys from bound environment variables
        research_env_var = self.SUPPORTED_KEY_IDS[research_key_id]
        judge_env_var = self.SUPPORTED_KEY_IDS[judge_key_id]

        research_key_hex = os.environ.get(research_env_var)
        judge_key_hex = os.environ.get(judge_env_var)

        if not research_key_hex:
            raise KeyError(
                f"Research key '{research_key_id}' not found in environment. "
                f"Set {research_env_var}=<hex_encoded_key>"
            )
        if not judge_key_hex:
            raise KeyError(
                f"Judge key '{judge_key_id}' not found in environment. "
                f"Set {judge_env_var}=<hex_encoded_key>"
            )

        try:
            research_key = bytes.fromhex(research_key_hex)
            judge_key = bytes.fromhex(judge_key_hex)
        except ValueError as e:
            raise KeyError(f"Invalid hex-encoded key in environment: {e}") from e

        if len(research_key) < 32 or len(judge_key) < 32:
            raise KeyError("Keys must be at least 32 bytes for cryptographic security")

        return research_key, judge_key
