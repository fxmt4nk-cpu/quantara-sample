"""Unit tests for Discord bot commands and permissions."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest

from quantara.control.discord_bot import (
    FOUNDER_USER_ID,
    cmd_health,
    cmd_kill,
    cmd_positions,
    cmd_resume,
    cmd_soak,
)


@pytest.mark.anyio
async def test_cmd_health():
    interaction = AsyncMock()
    interaction.response.send_message = AsyncMock()

    await cmd_health.callback(interaction)

    interaction.response.send_message.assert_called_once()
    args, kwargs = interaction.response.send_message.call_args
    embed = kwargs.get("embed")
    assert embed is not None
    assert "ATLAS SENTINEL" in embed.title


@pytest.mark.anyio
async def test_cmd_positions():
    interaction = AsyncMock()
    interaction.response.send_message = AsyncMock()

    await cmd_positions.callback(interaction)

    interaction.response.send_message.assert_called_once()
    args, kwargs = interaction.response.send_message.call_args
    embed = kwargs.get("embed")
    assert embed is not None
    assert "CERBERUS" in embed.title


@pytest.mark.anyio
async def test_cmd_soak_empty(tmp_path, monkeypatch):
    non_existent = tmp_path / "soak_metrics.json"
    monkeypatch.setattr("quantara.control.discord_bot.SOAK_FILE", non_existent)

    interaction = AsyncMock()
    interaction.response.send_message = AsyncMock()

    await cmd_soak.callback(interaction)

    interaction.response.send_message.assert_called_once()
    args, kwargs = interaction.response.send_message.call_args
    embed = kwargs.get("embed")
    assert "No active soak metrics file" in embed.description


@pytest.mark.anyio
async def test_cmd_soak_with_data(tmp_path, monkeypatch):
    soak_file = tmp_path / "soak_metrics.json"
    soak_file.write_text(
        json.dumps(
            {
                "strategies": {
                    "scraped_diamond_xauusd": {
                        "trades": 12,
                        "win_rate": 0.583,
                        "realized_pnl": 34.20,
                        "max_drawdown": 0.018,
                        "drift_status": "healthy",
                    }
                }
            }
        )
    )
    monkeypatch.setattr("quantara.control.discord_bot.SOAK_FILE", soak_file)

    interaction = AsyncMock()
    interaction.response.send_message = AsyncMock()

    await cmd_soak.callback(interaction)

    interaction.response.send_message.assert_called_once()
    args, kwargs = interaction.response.send_message.call_args
    embed = kwargs.get("embed")
    assert len(embed.fields) == 1
    assert "scraped_diamond_xauusd" in embed.fields[0].name


@pytest.mark.anyio
async def test_cmd_kill_permissions():
    # 1. Unauthorized caller
    interaction = AsyncMock()
    interaction.user.id = 999999999  # Not founder
    interaction.guild.owner_id = 888888888
    interaction.response.send_message = AsyncMock()

    await cmd_kill.callback(interaction, reason="Test panic")

    interaction.response.send_message.assert_called_once()
    args, kwargs = interaction.response.send_message.call_args
    assert "PERMISSION DENIED" in args[0]
    assert kwargs.get("ephemeral") is True

    # 2. Authorized Founder
    founder_interaction = AsyncMock()
    founder_interaction.user.id = FOUNDER_USER_ID
    founder_interaction.response.send_message = AsyncMock()

    with patch("quantara.control.discord_bot.transport.post_incident") as mock_incident:
        await cmd_kill.callback(founder_interaction, reason="Founder override test")
        mock_incident.assert_called_once()
        founder_interaction.response.send_message.assert_called_once()
        _, f_kwargs = founder_interaction.response.send_message.call_args
        f_embed = f_kwargs.get("embed")
        assert "EMERGENCY KILL-SWITCH ACTIVATED" in f_embed.title


@pytest.mark.anyio
async def test_cmd_resume_permissions():
    # 1. Unauthorized
    interaction = AsyncMock()
    interaction.user.id = 999999999
    interaction.guild.owner_id = 888888888
    interaction.response.send_message = AsyncMock()

    await cmd_resume.callback(interaction)
    args, kwargs = interaction.response.send_message.call_args
    assert "PERMISSION DENIED" in args[0]

    # 2. Authorized Founder
    founder_interaction = AsyncMock()
    founder_interaction.user.id = FOUNDER_USER_ID
    founder_interaction.response.send_message = AsyncMock()

    await cmd_resume.callback(founder_interaction)
    _, f_kwargs = founder_interaction.response.send_message.call_args
    f_embed = f_kwargs.get("embed")
    assert "TRADING OPERATIONS RESUMED" in f_embed.title
