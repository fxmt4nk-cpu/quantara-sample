"""Unit tests for NVIDIA NIM client."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from quantara.ai.nim_client import NimClient, NimModel


def test_nim_client_init_and_config():
    client = NimClient(api_key="nvapi-testkey")
    assert client.is_configured() is True
    assert client.api_key == "nvapi-testkey"

    client_empty = NimClient(api_key="")
    assert client_empty.is_configured() is False


def test_nim_client_sync_completion():
    client = NimClient(api_key="nvapi-testkey")

    mock_response = MagicMock()
    mock_response.read.return_value = json.dumps(
        {
            "choices": [
                {"message": {"role": "assistant", "content": "ICT liquidity sweep identified."}}
            ]
        }
    ).encode("utf-8")
    mock_response.__enter__.return_value = mock_response

    with patch("urllib.request.urlopen", return_value=mock_response):
        res = client.chat_completion_sync(
            messages=[{"role": "user", "content": "Analyze USDJPY"}],
            model=NimModel.FAST_CHAT,
        )
        assert res == "ICT liquidity sweep identified."


@pytest.mark.anyio
async def test_nim_client_async_completion():
    client = NimClient(api_key="nvapi-testkey")

    mock_response = MagicMock()
    mock_response.read.return_value = json.dumps(
        {"choices": [{"message": {"role": "assistant", "content": "Risk within Fortress bounds."}}]}
    ).encode("utf-8")
    mock_response.__enter__.return_value = mock_response

    with patch("urllib.request.urlopen", return_value=mock_response):
        res = await client.chat_completion(
            messages=[{"role": "user", "content": "Risk status"}],
            model=NimModel.FAST_CHAT,
        )
        assert res == "Risk within Fortress bounds."
