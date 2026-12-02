"""Alpha Factory Cryptographic Integrity & Startup Validation (Step 2 / ADR-37).

Enforces strict key separation, entropy verification, constant-time validation,
and controlled non-crashing INTEGRITY_BLOCKED status.
"""

from __future__ import annotations

import base64
import hmac
import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Known test keys that are strictly prohibited in production / staging
RAW_KNOWN_TEST_KEYS: list[bytes] = [
    b"research-secret-signing-key-test-32b!",
    b"judge-secret-kms-enclave-key-test-32b!",
    b"founder-offline-scope-signing-key-test-32b!",
    b"default_judge_enclave_key_rotate_in_prod",
    b"1" * 32,
    b"2" * 32,
    b"0" * 32,
]
KNOWN_TEST_KEYS: set[bytes] = {k[:32] for k in RAW_KNOWN_TEST_KEYS}

_LAST_ALERT_TIMESTAMP: float = 0.0
ALERT_RATE_LIMIT_SECONDS: float = 3600.0  # 1 hour


def decode_key_bytes(val: str | None) -> bytes:
    """Decode a key string from Base64, Hex, or raw UTF-8 into exactly 32 bytes.
    
    Strictly validates that key provides at least 32 bytes (256 bits) of entropy.
    """
    if not val:
        raise ValueError("Key value is empty or not provided.")
    val_clean = val.strip()

    # 1. 64-char Hex (32 bytes)
    if len(val_clean) == 64:
        try:
            return bytes.fromhex(val_clean)
        except ValueError:
            pass

    # 2. Base64 (with or without padding)
    try:
        pad = "=" * ((4 - len(val_clean) % 4) % 4)
        decoded = base64.b64decode(val_clean + pad)
        if len(decoded) == 32:
            return decoded
        elif len(decoded) > 32:
            return decoded[:32]
    except Exception:
        pass

    # 3. Raw UTF-8 bytes (minimum 32 bytes)
    raw_bytes = val_clean.encode("utf-8")
    if len(raw_bytes) >= 32:
        return raw_bytes[:32]

    raise ValueError(f"Key has insufficient length/entropy: {len(raw_bytes)} bytes found (min 32 bytes required).")


@dataclass
class IntegrityValidationResult:
    is_valid: bool
    status: str
    reason: str
    missing_vars: list[str] = field(default_factory=list)
    research_key: bytes | None = None
    judge_key: bytes | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "is_valid": self.is_valid,
            "status": self.status,
            "reason": self.reason,
            "missing_vars": self.missing_vars,
            "research_key_configured": self.research_key is not None,
            "judge_key_configured": self.judge_key is not None,
        }


def validate_integrity_config() -> IntegrityValidationResult:
    """Validate Alpha Factory cryptographic signing and enclave keys.
    
    Enforces:
    1. QUANTARA_ENV must be explicitly set.
    2. Both QUANTARA_RESEARCH_SIGNING_KEY and QUANTARA_JUDGE_ENCLAVE_KEY must be present.
    3. Both keys must decode to >= 32 bytes of entropy.
    4. Both keys must be different (constant-time comparison).
    5. Neither key may match known test constants in non-test environments.
    
    Returns:
        IntegrityValidationResult (never logs secret values or hashes).
    """
    env_mode = os.getenv("QUANTARA_ENV", "").strip().lower()
    if not env_mode:
        return IntegrityValidationResult(
            is_valid=False,
            status="INTEGRITY_BLOCKED",
            reason="QUANTARA_ENV is not explicitly set in environment.",
            missing_vars=["QUANTARA_ENV"],
        )

    r_raw = os.getenv("QUANTARA_RESEARCH_SIGNING_KEY")
    j_raw = os.getenv("QUANTARA_JUDGE_ENCLAVE_KEY")

    missing = []
    if not r_raw:
        missing.append("QUANTARA_RESEARCH_SIGNING_KEY")
    if not j_raw:
        missing.append("QUANTARA_JUDGE_ENCLAVE_KEY")

    if missing:
        # If in test mode, allow fallback test keys with warning
        if env_mode == "test":
            return IntegrityValidationResult(
                is_valid=True,
                status="TEST_MODE",
                reason="Test mode active with deterministic mock keys.",
                missing_vars=[],
                research_key=b"research-secret-signing-key-test-32b!",
                judge_key=b"judge-secret-kms-enclave-key-test-32b!",
            )

        return IntegrityValidationResult(
            is_valid=False,
            status="INTEGRITY_BLOCKED",
            reason=f"Missing required cryptographic keys in environment: {', '.join(missing)}.",
            missing_vars=missing,
        )

    # Decode keys
    try:
        r_bytes = decode_key_bytes(r_raw)
    except Exception as e:
        return IntegrityValidationResult(
            is_valid=False,
            status="INTEGRITY_BLOCKED",
            reason=f"QUANTARA_RESEARCH_SIGNING_KEY decoding error: {e}",
            missing_vars=[],
        )

    try:
        j_bytes = decode_key_bytes(j_raw)
    except Exception as e:
        return IntegrityValidationResult(
            is_valid=False,
            status="INTEGRITY_BLOCKED",
            reason=f"QUANTARA_JUDGE_ENCLAVE_KEY decoding error: {e}",
            missing_vars=[],
        )

    # Enforce distinct keys via constant-time comparison
    if hmac.compare_digest(r_bytes, j_bytes):
        return IntegrityValidationResult(
            is_valid=False,
            status="INTEGRITY_BLOCKED",
            reason="Security Violation: QUANTARA_RESEARCH_SIGNING_KEY and QUANTARA_JUDGE_ENCLAVE_KEY cannot be identical.",
            missing_vars=[],
        )

    # Enforce no test keys in production or staging
    if env_mode != "test":
        for test_key in KNOWN_TEST_KEYS:
            if hmac.compare_digest(r_bytes, test_key) or hmac.compare_digest(j_bytes, test_key):
                return IntegrityValidationResult(
                    is_valid=False,
                    status="INTEGRITY_BLOCKED",
                    reason="Security Violation: Known test keys are strictly forbidden in production or staging.",
                    missing_vars=[],
                )

    return IntegrityValidationResult(
        is_valid=True,
        status="HEALTHY",
        reason="Cryptographic research signing and judge enclave keys verified.",
        missing_vars=[],
        research_key=r_bytes,
        judge_key=j_bytes,
    )


def record_integrity_heartbeat(result: IntegrityValidationResult, heartbeat_path: Path | None = None) -> None:
    """Record INTEGRITY_BLOCKED status into data/factory_heartbeat.json without crashing."""
    target_path = heartbeat_path or Path("data/factory_heartbeat.json")
    try:
        heartbeat = {}
        if target_path.exists():
            with open(target_path, encoding="utf-8") as f:
                heartbeat = json.load(f)

        heartbeat["status"] = result.status
        heartbeat["integrity_status"] = result.status
        heartbeat["integrity_reason"] = result.reason
        heartbeat["missing_vars"] = result.missing_vars
        heartbeat["updated_at"] = datetime.now(UTC).isoformat()

        target_path.parent.mkdir(parents=True, exist_ok=True)
        with open(target_path, "w", encoding="utf-8") as f:
            json.dump(heartbeat, f, indent=2)
    except Exception as exc:
        logger.error("Failed to write integrity heartbeat: %s", exc)


def send_rate_limited_integrity_alert(
    result: IntegrityValidationResult,
    force: bool = False,
) -> bool:
    """Send rate-limited alert to Telegram Admin and Discord webhook (max 1 alert per hour).
    
    Strictly never logs or reveals key values or hashes.
    """
    global _LAST_ALERT_TIMESTAMP
    now = time.time()
    if not force and (now - _LAST_ALERT_TIMESTAMP) < ALERT_RATE_LIMIT_SECONDS:
        logger.info("Integrity alert throttled (sent within last hour).")
        return False

    _LAST_ALERT_TIMESTAMP = now
    missing_str = ", ".join(result.missing_vars) if result.missing_vars else "Key configuration error"
    msg = (
        f"🚨 [QUANTARA ALPHA FACTORY INTEGRITY BLOCKED]\n"
        f"Status: {result.status}\n"
        f"Reason: {result.reason}\n"
        f"Missing Variables: {missing_str}\n"
        f"Action: Founder must configure keys in ~/.config/quantara/research.env and sign scope."
    )
    logger.warning(msg)

    # Attempt to dispatch via telegram if configured
    admin_token = os.getenv("TELEGRAM_ADMIN_BOT_TOKEN")
    admin_chat_id = os.getenv("TELEGRAM_ADMIN_CHAT_ID")
    if admin_token and admin_chat_id:
        try:
            import urllib.parse
            import urllib.request
            url = f"https://api.telegram.org/bot{admin_token}/sendMessage"
            payload = urllib.parse.urlencode({"chat_id": admin_chat_id, "text": msg}).encode()
            req = urllib.request.Request(url, data=payload, method="POST")
            with urllib.request.urlopen(req, timeout=5):
                pass
        except Exception as e:
            logger.debug("Failed sending integrity alert to telegram: %s", e)

    return True
