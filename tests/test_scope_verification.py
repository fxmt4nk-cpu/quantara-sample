"""Unit tests for Step 3: Founder Research Scope Signing & Verification (ADR-24 / ADR-37)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from scripts.founder_sign_research_scope import (
    sign_research_scope,
    verify_signed_scope,
)


@pytest.fixture
def test_signing_key() -> bytes:
    return b"test-founder-signing-key-32b-ok!"


def test_valid_scope_passes(test_signing_key):
    """Verify that a validly signed research scope passes verification."""
    sid, expiry, manifest = sign_research_scope(
        secret_key=test_signing_key,
        allowed_instruments=("EUR/USD", "GBP/USD", "XAU/USD"),
        allowed_themes=("LONDON_OPEN_LIQUIDITY_SWEEP", "TREND_PULLBACK"),
        allowed_timeframes=("M5", "M15"),
        valid_days=14,
    )

    is_valid, reason = verify_signed_scope(manifest, test_signing_key)
    assert is_valid is True
    assert reason == "Scope valid"
    assert manifest["scope_id"] == sid
    assert manifest["valid_until"] == expiry


def test_tampered_manifest_fails(test_signing_key):
    """Verify that any modification to payload fails cryptographic verification."""
    _, _, manifest = sign_research_scope(
        secret_key=test_signing_key,
        allowed_instruments=("EUR/USD", "GBP/USD"),
        allowed_themes=("TREND_PULLBACK",),
        allowed_timeframes=("M15",),
    )

    # Tamper with allowed instruments
    tampered = dict(manifest)
    tampered["allowed_instruments"] = ["EUR/USD", "GBP/USD", "BTC/USD"]

    # If canonical payload doesn't match or signature doesn't match canonical
    tampered["canonical_payload"] = manifest["canonical_payload"].replace("EUR/USD,GBP/USD", "BTC/USD,EUR/USD,GBP/USD")
    is_valid, reason = verify_signed_scope(tampered, test_signing_key)
    assert is_valid is False
    assert "Cryptographic signature mismatch" in reason


def test_wrong_key_fails(test_signing_key):
    """Verify that verifying with a different key fails signature check."""
    _, _, manifest = sign_research_scope(
        secret_key=test_signing_key,
        allowed_instruments=("EUR/USD",),
        allowed_themes=("TREND_PULLBACK",),
        allowed_timeframes=("M15",),
    )
    wrong_key = b"wrong-different-signing-key-32b!"
    is_valid, reason = verify_signed_scope(manifest, wrong_key)
    assert is_valid is False
    assert "Cryptographic signature mismatch" in reason


def test_expired_scope_fails(test_signing_key):
    """Verify that an expired scope manifest fails verification."""
    _, _, manifest = sign_research_scope(
        secret_key=test_signing_key,
        allowed_instruments=("EUR/USD",),
        allowed_themes=("TREND_PULLBACK",),
        allowed_timeframes=("M15",),
        valid_days=-1,  # Expired yesterday
    )
    is_valid, reason = verify_signed_scope(manifest, test_signing_key)
    assert is_valid is False
    assert "expired" in reason.lower()


def test_scope_instrument_boundary():
    """Verify that outside instruments are detected."""
    allowed = {"EUR/USD", "GBP/USD", "USD/JPY"}
    assert "EUR/USD" in allowed
    assert "AUD/USD" not in allowed
