"""Network egress boundaries and environment security guards for Research Nodes (Phase 5, ADR-23).

Enforces physical and network isolation for Alpha Factory research workers:
1. Zero broker credentials in worker environment (MT5, cTrader, broker tokens).
2. Zero network egress routes to Live Gateway node (203.0.113.10) or broker ports (8001, 5035, 5036).
3. Allowlisted destinations only (approved market data lakes and JUDGE mTLS endpoints).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Final

__all__ = [
    "FORBIDDEN_BROKER_ENV_VARS",
    "FORBIDDEN_DESTINATION_IPS",
    "FORBIDDEN_DESTINATION_PORTS",
    "NetworkEgressPolicy",
    "assert_clean_worker_environment",
]

FORBIDDEN_BROKER_ENV_VARS: Final[tuple[str, ...]] = (
    "MT5_PASSWORD",
    "MT5_LOGIN",
    "MT5_SERVER",
    "MT5_PATH",
    "CTRADER_TOKEN",
    "CTRADER_ACCOUNT_ID",
    "CTRADER_CLIENT_ID",
    "CTRADER_CLIENT_SECRET",
    "BROKER_API_KEY",
    "BROKER_SECRET",
    "LIVE_GATEWAY_URL",
    "LIVE_GATEWAY_TOKEN",
    "LIVE_BROKER_PASS",
)

FORBIDDEN_DESTINATION_IPS: Final[tuple[str, ...]] = (
    "203.0.113.10",  # LIVE_GATEWAY_NODE (legacy)
    "203.0.113.11",    # LIVE_GATEWAY_NODE (current external)
    "127.0.0.1",     # LIVE_GATEWAY_NODE (internal VPC)
)


def get_forbidden_destination_ips() -> tuple[str, ...]:
    """Retrieve set of forbidden gateway IPs, dynamically incorporating configured environment variables."""
    ips = set(FORBIDDEN_DESTINATION_IPS)
    for env_var in (
        "QUANTARA_GATEWAY_HOST",
        "QUANTARA_GATEWAY_INTERNAL_IP",
        "QUANTARA_LEGACY_GATEWAY_HOST",
        "GATEWAY_VPS_IP",
    ):
        val = os.getenv(env_var, "").strip()
        if val:
            ips.add(val)
    return tuple(sorted(ips))


FORBIDDEN_DESTINATION_PORTS: Final[tuple[int, ...]] = (
    8001,  # MT5 Wine headless bridge
    5035,  # cTrader Open API live trade
    5036,  # cTrader Open API quote
)

DEFAULT_ALLOWLISTED_HOSTS: Final[tuple[str, ...]] = (
    "localhost",
    "127.0.0.1",
    "::1",
    "judge.quantara.internal",
    "judge-enclave.internal",
    "market-data.quantara.internal",
    "data-lake.quantara.internal",
)


def assert_clean_worker_environment(environ: dict[str, str] | None = None) -> None:
    """Validate that research worker process environment contains zero broker credentials.

    Raises PermissionError immediately if any forbidden environment variable is present.
    """
    env = os.environ if environ is None else environ
    found_violations: list[str] = [
        var for var in FORBIDDEN_BROKER_ENV_VARS if var in env and env[var]
    ]

    if found_violations:
        raise PermissionError(
            f"Security Boundary Violation: Research worker environment contains forbidden "
            f"broker/live credentials: {', '.join(found_violations)}. Research nodes must "
            f"operate with zero broker credentials."
        )


@dataclass(frozen=True, slots=True)
class NetworkEgressPolicy:
    """Network egress firewall policy for unattended Alpha Factory research workers."""

    allowlisted_hosts: tuple[str, ...] = DEFAULT_ALLOWLISTED_HOSTS
    forbidden_ips: tuple[str, ...] = FORBIDDEN_DESTINATION_IPS
    forbidden_ports: tuple[int, ...] = FORBIDDEN_DESTINATION_PORTS
    enforce_strict_allowlist: bool = True

    def __post_init__(self) -> None:
        if self.forbidden_ips == FORBIDDEN_DESTINATION_IPS:
            object.__setattr__(self, "forbidden_ips", get_forbidden_destination_ips())

    def validate_destination(self, host: str, port: int) -> bool:
        """Validate destination against forbidden targets and allowed endpoints.

        Raises PermissionError if target is forbidden or not on allowlist.
        """
        clean_host = host.strip().lower()

        # 1. Check forbidden IP addresses
        if clean_host in self.forbidden_ips:
            raise PermissionError(
                f"Security Egress Violation: Direct connection to Live Gateway IP '{host}' "
                f"is strictly prohibited for research workers."
            )

        # 2. Check forbidden broker ports
        if port in self.forbidden_ports:
            raise PermissionError(
                f"Security Egress Violation: Connection to broker execution port {port} "
                f"is strictly prohibited for research workers."
            )

        # 3. Check strict allowlist if enabled
        if self.enforce_strict_allowlist:
            is_allowed = any(
                clean_host == allowed.lower() or clean_host.endswith(f".{allowed.lower()}")
                for allowed in self.allowlisted_hosts
            )
            if not is_allowed:
                raise PermissionError(
                    f"Security Egress Violation: Destination '{host}' is not on the "
                    f"approved market data / JUDGE endpoint allowlist."
                )

        return True
