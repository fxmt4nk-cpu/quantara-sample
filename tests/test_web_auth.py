"""Unit tests for Quantara Dashboard Web Auth Gate (verify_founder_token)."""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from quantara.control.web import create_app


@pytest.fixture
def test_client() -> TestClient:
    app = create_app()
    return TestClient(app)


def test_health_endpoint_unauthenticated(test_client: TestClient) -> None:
    """Health check must be public for monitoring infrastructure."""
    response = test_client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "UP"
    assert "broker_connected" in data
    assert "engine_uptime_seconds" in data


def test_dashboard_root_without_token_returns_401(test_client: TestClient) -> None:
    """Dashboard root without auth token must be rejected with 401."""
    response = test_client.get("/")
    assert response.status_code == 401
    assert "Unauthorized" in response.json()["detail"]


def test_dashboard_root_with_invalid_token_returns_401(test_client: TestClient) -> None:
    """Dashboard root with invalid token must be rejected."""
    response = test_client.get("/?token=invalid_token_12345")
    assert response.status_code == 401


def test_dashboard_root_with_valid_query_token_returns_200(test_client: TestClient) -> None:
    """Dashboard root with valid ?token= query parameter serves 200 HTML."""
    response = test_client.get("/?token=CHANGE_ME_DEV_DASHBOARD_TOKEN")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "Quantara Terminal" in response.text


def test_dashboard_root_with_valid_header_token_returns_200(test_client: TestClient) -> None:
    """Dashboard root with valid X-Quantara-Key header serves 200 HTML."""
    response = test_client.get(
        "/",
        headers={"X-Quantara-Key": "CHANGE_ME_DEV_DASHBOARD_TOKEN"},
    )
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]


def test_custom_env_token_override(test_client: TestClient) -> None:
    """Verify QUANTARA_DASHBOARD_TOKEN environment variable override."""
    with patch.dict(os.environ, {"QUANTARA_DASHBOARD_TOKEN": "custom_founder_secret_999"}):
        # Default token fails
        res_fail = test_client.get("/?token=CHANGE_ME_DEV_DASHBOARD_TOKEN")
        assert res_fail.status_code == 401

        # Custom token passes
        res_ok = test_client.get("/?token=custom_founder_secret_999")
        assert res_ok.status_code == 200
