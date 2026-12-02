"""Unit tests for Step 2: Key Separation, Startup Integrity Validation & Non-Crash Behavior."""

from __future__ import annotations

import os
import time
from unittest.mock import patch

from quantara.factory.integrity import (
    IntegrityValidationResult,
    decode_key_bytes,
    record_integrity_heartbeat,
    send_rate_limited_integrity_alert,
    validate_integrity_config,
)


def test_decode_key_bytes_formats():
    """Verify key decoding supports base64 (padded and unpadded), hex, and utf-8 bytes."""
    # 64-char hex
    hex_key = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90"
    decoded_hex = decode_key_bytes(hex_key)
    assert len(decoded_hex) == 32
    assert decoded_hex == bytes.fromhex(hex_key)

    # Base64 with padding
    b64_key = "LKwmAHkstjN7yYeQivfLyin8cBWG2h+7TjhIZ6yWXww="
    decoded_b64 = decode_key_bytes(b64_key)
    assert len(decoded_b64) == 32

    # Base64 unpadded (43 chars)
    b64_unpadded = "LKwmAHkstjN7yYeQivfLyin8cBWG2h+7TjhIZ6yWXww"
    decoded_unpadded = decode_key_bytes(b64_unpadded)
    assert len(decoded_unpadded) == 32
    assert decoded_unpadded == decoded_b64

    # Raw 32 bytes UTF-8
    raw_key = "12345678901234567890123456789012"
    decoded_raw = decode_key_bytes(raw_key)
    assert len(decoded_raw) == 32


def test_decode_key_bytes_insufficient_entropy():
    """Verify decoding rejects keys shorter than 32 bytes."""
    import pytest
    with pytest.raises(ValueError, match="insufficient length/entropy"):
        decode_key_bytes("short-secret-key")


def test_validate_integrity_missing_env():
    """Verify missing QUANTARA_ENV triggers INTEGRITY_BLOCKED."""
    with patch.dict(os.environ, {}, clear=True):
        res = validate_integrity_config()
        assert res.is_valid is False
        assert res.status == "INTEGRITY_BLOCKED"
        assert "QUANTARA_ENV" in res.missing_vars


def test_validate_integrity_missing_keys():
    """Verify missing keys in production mode triggers INTEGRITY_BLOCKED and reports variable names."""
    with patch.dict(os.environ, {"QUANTARA_ENV": "production"}, clear=True):
        res = validate_integrity_config()
        assert res.is_valid is False
        assert res.status == "INTEGRITY_BLOCKED"
        assert "QUANTARA_RESEARCH_SIGNING_KEY" in res.missing_vars
        assert "QUANTARA_JUDGE_ENCLAVE_KEY" in res.missing_vars


def test_validate_integrity_equal_keys():
    """Verify using identical keys for research and judge triggers security violation."""
    key = "LKwmAHkstjN7yYeQivfLyin8cBWG2h+7TjhIZ6yWXww"
    with patch.dict(
        os.environ,
        {
            "QUANTARA_ENV": "production",
            "QUANTARA_RESEARCH_SIGNING_KEY": key,
            "QUANTARA_JUDGE_ENCLAVE_KEY": key,
        },
        clear=True,
    ):
        res = validate_integrity_config()
        assert res.is_valid is False
        assert res.status == "INTEGRITY_BLOCKED"
        assert "cannot be identical" in res.reason


def test_validate_integrity_test_constants_rejected_in_prod():
    """Verify hardcoded test keys are rejected when QUANTARA_ENV != 'test'."""
    with patch.dict(
        os.environ,
        {
            "QUANTARA_ENV": "production",
            "QUANTARA_RESEARCH_SIGNING_KEY": "research-secret-signing-key-test-32b!",
            "QUANTARA_JUDGE_ENCLAVE_KEY": "judge-secret-kms-enclave-key-test-32b!",
        },
        clear=True,
    ):
        res = validate_integrity_config()
        assert res.is_valid is False
        assert res.status == "INTEGRITY_BLOCKED"
        assert "Known test keys are strictly forbidden" in res.reason


def test_validate_integrity_valid_keys():
    """Verify valid distinct high-entropy keys succeed."""
    r_key = "LKwmAHkstjN7yYeQivfLyin8cBWG2h+7TjhIZ6yWXww"
    j_key = "X5wyGZdw1QQSB8jBXgbo7qP4uZfuBLf5wI3SfbGDQdI"
    with patch.dict(
        os.environ,
        {
            "QUANTARA_ENV": "production",
            "QUANTARA_RESEARCH_SIGNING_KEY": r_key,
            "QUANTARA_JUDGE_ENCLAVE_KEY": j_key,
        },
        clear=True,
    ):
        res = validate_integrity_config()
        assert res.is_valid is True
        assert res.status == "HEALTHY"
        assert res.research_key is not None
        assert res.judge_key is not None
        assert res.research_key != res.judge_key


def test_alert_rate_limiting_one_per_hour():
    """Verify rate-limiting allows at most 1 alert per hour."""
    import quantara.factory.integrity as integrity_mod

    integrity_mod._LAST_ALERT_TIMESTAMP = 0.0
    res = IntegrityValidationResult(
        is_valid=False,
        status="INTEGRITY_BLOCKED",
        reason="Missing keys",
        missing_vars=["QUANTARA_RESEARCH_SIGNING_KEY"],
    )

    # First alert should succeed
    sent_1 = send_rate_limited_integrity_alert(res)
    assert sent_1 is True

    # Immediate second alert should be throttled
    sent_2 = send_rate_limited_integrity_alert(res)
    assert sent_2 is False

    # After 3601 seconds, next alert should succeed
    with patch("time.time", return_value=time.time() + 3605.0):
        sent_3 = send_rate_limited_integrity_alert(res)
        assert sent_3 is True


def test_heartbeat_recording(tmp_path):
    """Verify integrity status is recorded into heartbeat without crashing."""
    hb_file = tmp_path / "factory_heartbeat.json"
    res = IntegrityValidationResult(
        is_valid=False,
        status="INTEGRITY_BLOCKED",
        reason="Missing keys",
        missing_vars=["QUANTARA_RESEARCH_SIGNING_KEY"],
    )
    record_integrity_heartbeat(res, heartbeat_path=hb_file)

    import json
    with open(hb_file, encoding="utf-8") as f:
        data = json.load(f)
    assert data["status"] == "INTEGRITY_BLOCKED"
    assert data["integrity_status"] == "INTEGRITY_BLOCKED"
    assert data["missing_vars"] == ["QUANTARA_RESEARCH_SIGNING_KEY"]
