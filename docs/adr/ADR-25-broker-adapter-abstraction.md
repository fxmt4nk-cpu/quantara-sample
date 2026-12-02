# ADR-25: Broker Adapter Abstraction & Provider Neutrality

Status: PROPOSED (Pending DEC-007)
Date: 2026-10-08

## Context

Coupling execution logic to specific exchange APIs creates brittle monolithic code, complicates testing, and leaks exchange-specific idiosyncrasies into core risk and strategy domains.

## Decision

1. **Provider-Neutral `BrokerAdapter` Protocol:**
   All execution venues implement a strict, runtime-checkable protocol (`BrokerAdapter`):
   ```python
   class BrokerAdapter(Protocol):
       async def submit_order(self, intent: ApprovedOrderIntent) -> BrokerOrderAck: ...
       async def cancel_order(self, client_order_id: str) -> BrokerCancelAck: ...
       async def query_order(self, client_order_id: str) -> BrokerOrderStatus: ...
       async def fetch_open_positions(self) -> Sequence[BrokerPosition]: ...
       async def fetch_account_balances(self) -> Sequence[BrokerBalance]: ...
   ```
2. **Encapsulation of Vendor Quirks:**
   - Adapters handle venue-specific JSON payloads, header authentication, rate-limiting, and error codes.
   - Adapters normalize external statuses into canonical Quantara states (`BrokerOrderStatus.OPEN`, `FILLED`, `REJECTED`, etc.).
   - Adapters **never** make risk decisions, mutate orders, or interact with AI models.
3. **Pluggable Paper & Sandbox Adapters:**
   Phase 6 introduces two initial implementations:
   - `SimulatedPaperAdapter`: In-memory realistic execution simulator injecting `ADR-21` latency, queue priority, and slippage.
   - `CoinbaseSandboxAdapter`: Live network adapter interfacing with Coinbase Advanced Sandbox endpoints.
4. **Adapter Isolation:**
   Adapters operate purely as transport translation workers under CERBERUS supervision.

## Consequences

- Core CERBERUS and FORTRESS logic remain 100% vendor-agnostic.
- Adding future venues (e.g., Kraken, Interactive Brokers) requires implementing an isolated adapter without touching risk or strategy logic.
