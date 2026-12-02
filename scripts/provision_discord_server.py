"""Automated Discord Server Provisioner for Quantara Labs.

Builds roles, categories, channels, permissions, and incoming webhooks
per ARCH-2026-10-28-DISCORD-NIM-MASTER.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DISCORD_API = "https://discord.com/api/v10"

# Bot token and guild id passed from CLI or environment
BOT_TOKEN = os.getenv(
    "DISCORD_BOT_TOKEN", "YOUR_DISCORD_BOT_TOKEN"
)
GUILD_ID = os.getenv("DISCORD_GUILD_ID", "1000000000000000000")

SECRETS_DIR = Path(__file__).resolve().parent.parent / "secrets"
CONFIG_FILE = SECRETS_DIR / "discord_config.json"


def api_call(endpoint: str, method: str = "GET", data: dict[str, Any] | None = None) -> Any:
    """Execute authenticated Discord REST API request with rate-limit backoff."""
    url = f"{DISCORD_API}{endpoint}"
    headers = {
        "Authorization": f"Bot {BOT_TOKEN}",
        "User-Agent": "QuantaraProvisioner/1.0",
        "Content-Type": "application/json",
    }
    body = json.dumps(data).encode("utf-8") if data is not None else None

    for attempt in range(6):
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req) as resp:
                status = resp.status
                if status == 204:
                    return None
                resp_bytes = resp.read()
                if resp_bytes:
                    return json.loads(resp_bytes.decode("utf-8"))
                return None
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                err_body = exc.read().decode("utf-8")
                try:
                    payload = json.loads(err_body)
                    retry_after = float(payload.get("retry_after", 1.0))
                except Exception:
                    retry_after = 2.0
                print(f"  [Rate Limited] Retrying after {retry_after:.2f}s...")
                time.sleep(retry_after + 0.1)
                continue
            else:
                err_msg = exc.read().decode("utf-8")
                raise RuntimeError(f"HTTP {exc.code} for {method} {url}: {err_msg}") from exc
        except Exception:
            if attempt == 5:
                raise
            time.sleep(1.0)
    raise RuntimeError("Exhausted retries on Discord API")


def cleanup_default_channels() -> None:
    """Delete default starter channels."""
    channels = api_call(f"/guilds/{GUILD_ID}/channels")
    for ch in channels:
        name = ch["name"].lower()
        if name in ("general", "general", "text channels", "voice channels"):
            print(f"  [Cleanup] Removing default channel '{ch['name']}' ({ch['id']})...")
            try:
                api_call(f"/channels/{ch['id']}", method="DELETE")
                time.sleep(0.3)
            except Exception as e:
                print(f"    Failed to remove: {e}")


def create_roles() -> dict[str, str]:
    """Create Quantara core RBAC roles."""
    print("--> Creating RBAC Roles...")
    existing = api_call(f"/guilds/{GUILD_ID}/roles")
    role_map: dict[str, str] = {r["name"]: r["id"] for r in existing}

    roles_spec = [
        {
            "name": "Founder",
            "color": 0xE03131,
            "hoist": True,
            "mentionable": True,
            "permissions": "8",
        },  # Admin
        {
            "name": "Council",
            "color": 0x9775FA,
            "hoist": True,
            "mentionable": True,
            "permissions": "104324161",
        },
        {
            "name": "Trader",
            "color": 0xF59F00,
            "hoist": True,
            "mentionable": True,
            "permissions": "104324161",
        },
        {
            "name": "Quant",
            "color": 0x1098AD,
            "hoist": True,
            "mentionable": True,
            "permissions": "104324161",
        },
    ]

    for spec in roles_spec:
        name = spec["name"]
        if name in role_map:
            print(f"  Role '{name}' already exists ({role_map[name]}).")
            continue
        created = api_call(
            f"/guilds/{GUILD_ID}/roles",
            method="POST",
            data={
                "name": spec["name"],
                "color": spec["color"],
                "hoist": spec["hoist"],
                "mentionable": spec["mentionable"],
                "permissions": spec["permissions"],
            },
        )
        role_map[name] = created["id"]
        print(f"  Created Role: @{name} (ID: {created['id']})")
        time.sleep(0.4)

    # Assign Founder role to Server Owner
    guild_info = api_call(f"/guilds/{GUILD_ID}")
    owner_id = guild_info.get("owner_id")
    if owner_id and "Founder" in role_map:
        try:
            api_call(
                f"/guilds/{GUILD_ID}/members/{owner_id}/roles/{role_map['Founder']}", method="PUT"
            )
            print(f"  Assigned @Founder role to Server Owner ({owner_id}).")
        except Exception as e:
            print(f"  Could not assign @Founder to owner: {e}")

    return role_map


def build_channel_tree(everyone_role_id: str) -> dict[str, Any]:
    """Build all categories, channels, and webhooks."""
    print("\n--> Building Categories & Channels...")

    # Permission Bitflags
    # VIEW_CHANNEL = 1 << 10 (1024)
    # SEND_MESSAGES = 1 << 11 (2048)
    # READ_MESSAGE_HISTORY = 1 << 16 (65536)
    # USE_APPLICATION_COMMANDS = 1 << 31 (2147483648)

    # Spec hierarchy
    categories_spec = [
        {
            "name": "🛡️ CRITICAL OPERATIONS",
            "channels": [
                {
                    "name": "ops-announcements",
                    "topic": "System operational announcements, node lifecycles & daemon heartbeats",
                    "read_only": True,
                    "webhook": "Atlas Sentinel",
                },
                {
                    "name": "admin-console",
                    "topic": "ATLAS interactive slash command console: /kill, /resume, /approve-trade",
                    "read_only": False,
                    "webhook": None,
                },
                {
                    "name": "incident-room",
                    "topic": "Critical incidents: heartbeat loss, drawdown locks, broker disconnects",
                    "read_only": True,
                    "webhook": "Atlas Sentinel",
                },
            ],
        },
        {
            "name": "⚡ LIVE EXECUTION LOGS",
            "channels": [
                {
                    "name": "live-executions",
                    "topic": "Cerberus live order fills, execution latency & slippage telemetry",
                    "read_only": True,
                    "webhook": "Cerberus Guardian",
                },
                {
                    "name": "paper-executions",
                    "topic": "Phase 6 paper simulation fills & strategy soak evaluations",
                    "read_only": True,
                    "webhook": "Cerberus Guardian",
                },
                {
                    "name": "fortress-risk",
                    "topic": "Fortress real-time drawdown, margin utilization & exposure limits",
                    "read_only": True,
                    "webhook": "Fortress Risk",
                },
                {
                    "name": "reconciliation-audit",
                    "topic": "ADR-20 broker state reconciliation and position discrepancy audits",
                    "read_only": True,
                    "webhook": "Cerberus Guardian",
                },
            ],
        },
        {
            "name": "🌐 MARKET & MACRO CHRONOS",
            "channels": [
                {
                    "name": "session-feed",
                    "topic": "Global session kill zones: Asia, London Open, NY Overlap",
                    "read_only": True,
                    "webhook": "Chronos Oracle",
                },
                {
                    "name": "macro-calendar",
                    "topic": "High-impact macroeconomic calendar events & blackout countdowns",
                    "read_only": True,
                    "webhook": "Chronos Oracle",
                },
                {
                    "name": "regime-radar",
                    "topic": "Real-time market regimes: ADX trend tags, ATR percentiles, volatility tiers",
                    "read_only": True,
                    "webhook": "Chronos Oracle",
                },
            ],
        },
        {
            "name": "🧪 ALPHA FACTORY LAB",
            "channels": [
                {
                    "name": "hypothesis-intake",
                    "topic": "Prometheus registered hypotheses and economic premise lineage",
                    "read_only": True,
                    "webhook": "Prometheus Engine",
                },
                {
                    "name": "discovery-feed",
                    "topic": "Autonomous candidate strategy cards passing WFO Sharpe and Max DD gates",
                    "read_only": True,
                    "webhook": "Prometheus Engine",
                },
                {
                    "name": "scraped-strategies",
                    "topic": "GitHub & TradingView parsed StrategySpecs from automated crawler",
                    "read_only": True,
                    "webhook": "Prometheus Engine",
                },
                {
                    "name": "lab-terminal",
                    "topic": "Interactive Alpha Factory commands: /hypothesize, /crawl, /backtest",
                    "read_only": False,
                    "webhook": None,
                },
            ],
        },
        {
            "name": "⚖️ VALIDATION COUNCIL",
            "channels": [
                {
                    "name": "judge-verdicts",
                    "topic": "Cryptographic single-shot holdout burns, registry promotions, lineage burn notices",
                    "read_only": True,
                    "webhook": "Judge & Sentinel",
                },
                {
                    "name": "quarantine-feed",
                    "topic": "ADR-09 quarantine notices, KS-test performance decay & drift alarms",
                    "read_only": True,
                    "webhook": "Judge & Sentinel",
                },
                {
                    "name": "overfitting-audits",
                    "topic": "Circular block shift placebo tests, parameter plateau stress curves, DSR tables",
                    "read_only": True,
                    "webhook": "Judge & Sentinel",
                },
            ],
        },
        {
            "name": "🧠 AI QUANT ANALYST",
            "channels": [
                {
                    "name": "quant-terminal",
                    "topic": "Interactive NEXUS AI Quant Analyst powered by NVIDIA NIM (/ask, /deep-dive)",
                    "read_only": False,
                    "webhook": None,
                },
                {
                    "name": "macro-briefings",
                    "topic": "Daily and session macro synthesis briefs generated via NVIDIA NIM",
                    "read_only": True,
                    "webhook": "Nexus Analyst",
                },
            ],
        },
    ]

    manifest: dict[str, Any] = {
        "guild_id": GUILD_ID,
        "categories": {},
        "channels": {},
        "webhooks": {},
    }

    for cat_idx, cat in enumerate(categories_spec):
        print(f"\n[Category {cat_idx + 1}/6] Creating '{cat['name']}'...")
        cat_data = api_call(
            f"/guilds/{GUILD_ID}/channels",
            method="POST",
            data={
                "name": cat["name"],
                "type": 4,  # GUILD_CATEGORY
                "position": cat_idx,
            },
        )
        cat_id = cat_data["id"]
        manifest["categories"][cat["name"]] = cat_id
        time.sleep(0.4)

        for ch in cat["channels"]:
            # Setup permission overwrites
            # Type 0 = role
            # For read-only channels: deny SEND_MESSAGES (2048) for @everyone
            # For terminal channels: allow SEND_MESSAGES (2048)
            overwrites = [
                {
                    "id": everyone_role_id,
                    "type": 0,
                    "allow": "66560",  # VIEW_CHANNEL (1024) + READ_MESSAGE_HISTORY (65536)
                    "deny": "2048" if ch["read_only"] else "0",
                }
            ]

            print(f"  Creating #{ch['name']} (read_only={ch['read_only']})...")
            ch_data = api_call(
                f"/guilds/{GUILD_ID}/channels",
                method="POST",
                data={
                    "name": ch["name"],
                    "type": 0,  # GUILD_TEXT
                    "parent_id": cat_id,
                    "topic": ch["topic"],
                    "permission_overwrites": overwrites,
                },
            )
            ch_id = ch_data["id"]
            manifest["channels"][ch["name"]] = {
                "id": ch_id,
                "category": cat["name"],
                "read_only": ch["read_only"],
            }
            time.sleep(0.4)

            # Create Webhook if specified
            if ch["webhook"]:
                print(f"    Creating Webhook '{ch['webhook']}' in #{ch['name']}...")
                wh_data = api_call(
                    f"/channels/{ch_id}/webhooks",
                    method="POST",
                    data={"name": ch["webhook"]},
                )
                webhook_url = (
                    wh_data.get("url")
                    or f"https://discord.com/api/webhooks/YOUR_WEBHOOK_ID/YOUR_WEBHOOK_TOKEN'id']}/{wh_data['token']}"
                )
                manifest["webhooks"][ch["name"]] = {
                    "name": ch["webhook"],
                    "url": webhook_url,
                    "channel_id": ch_id,
                }
                time.sleep(0.4)

                # Send initial greeting card from webhook
                post_welcome_embed(webhook_url, ch["webhook"], ch["name"], ch["topic"])
                time.sleep(0.3)

    return manifest


def post_welcome_embed(webhook_url: str, bot_name: str, channel_name: str, topic: str) -> None:
    """Post an initialization embed into the feed channel."""
    color_map = {
        "Atlas Sentinel": 0xE03131,
        "Cerberus Guardian": 0xF59F00,
        "Fortress Risk": 0xE03131,
        "Chronos Oracle": 0x1C7ED6,
        "Prometheus Engine": 0x9775FA,
        "Judge & Sentinel": 0x1098AD,
        "Nexus Analyst": 0x40C057,
    }
    color = color_map.get(bot_name, 0x00D2FF)

    embed = {
        "title": f"🛰️ {bot_name} // Channel Initialized",
        "description": f"**Scope:** #{channel_name}\n**Mission:** {topic}",
        "color": color,
        "fields": [
            {"name": "Status", "value": "🟢 ACTIVE", "inline": True},
            {"name": "Security Mode", "value": "🔒 ADR-23 Outbound Only", "inline": True},
            {"name": "Transport", "value": "HTTP Webhook / JSON Payload", "inline": True},
        ],
        "footer": {"text": "Quantara Labs Autonomous Telemetry Matrix"},
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

    req = urllib.request.Request(
        webhook_url,
        data=json.dumps({"embeds": [embed]}).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "QuantaraProvisioner/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            pass
    except Exception as e:
        print(f"    Failed to send welcome embed: {e}")


def main() -> None:
    print("=" * 60)
    print(" QUANTARA LABS DISCORD SERVER PROVISIONER ")
    print(" Guild ID: ", GUILD_ID)
    print("=" * 60)

    # 1. Clean defaults
    cleanup_default_channels()

    # 2. Roles
    roles = create_roles()
    everyone_id = GUILD_ID  # @everyone role id is always the guild id

    # 3. Channels & Webhooks
    manifest = build_channel_tree(everyone_id)
    manifest["roles"] = roles

    # 4. Save configuration
    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    os.chmod(CONFIG_FILE, 0o600)
    print(f"\n[Done] Saved full server configuration to {CONFIG_FILE}")

    # Write .env entry
    env_file = Path(__file__).resolve().parent.parent / ".env"
    with open(env_file, "a", encoding="utf-8") as f:
        f.write(
            f"\n# Discord Provisioning\nDISCORD_BOT_TOKEN={BOT_TOKEN}\nDISCORD_GUILD_ID={GUILD_ID}\n"
        )

    print(f"[Done] Appended DISCORD_BOT_TOKEN and DISCORD_GUILD_ID to {env_file}")
    print("Server provisioning completed successfully!")


if __name__ == "__main__":
    main()
