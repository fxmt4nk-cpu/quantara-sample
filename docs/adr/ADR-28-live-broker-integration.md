# ADR-28: Live Broker Integration (cTrader)

## Status
SUPERSEDED by MT5 Transition (`docs/phases/MT5_MICRO_LIVE_TRANSITION.md`) and Cerberus MetaTrader 5 Adapter. Active live execution path is MetaTrader 5 (Wine MT5 bridge on Linux).

## Context
Transitioning to live capital requires integrating with a reliable broker that provides a programmable API for both Forex and Crypto, mapping perfectly to our phase requirements.

## Decision
We will use a single broker supporting the cTrader Open API (e.g., Pepperstone, IC Markets, or FTMO) as the foundational live execution venue. The adapter will inherit the provider-neutral `BrokerAdapter` abstraction defined in Phase 6.

## Consequences
- Requires mapping our canonical `OrderIntent` strictly to cTrader's protocol.
- Market, Limit, Stop Loss (SL), and Take Profit (TP) orders are fully supported natively.
- Demands robust handling of cTrader Open API idempotency, heartbeat, and reconnection logic.
