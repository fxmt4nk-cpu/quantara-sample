# FORTRESS-PROP RULE ENGINE SPECIFICATION
## Institutional Risk Firewall for Prop Firm Capital & Evaluations

**Specification Version:** 2.1.0  
**Target Node:** Dedicated Risk & Execution Process  
**Binding Decision Records:** ADR-12 (Decimal Math), ADR-18 (Deterministic Authority), ADR-24 (Kill-Switch Hierarchy)  
**Status:** Implemented & Verified  

---

### 1. Architectural Philosophy: The 50% Buffer Doctrine

Prop firm challenge rules operate on razor-thin violation margins. In standard prop firm contracts (e.g., FTMO, FundedNext, Alpha Capital), a single tick penetrating a daily loss or maximum trailing drawdown boundary results in **instant, irrevocable account liquidation**.

To guarantee that network latency, adverse market slippage, broker spread expansion, or weekend gap risk can **never** trigger a contractual breach, `FORTRESS-PROP` establishes the **50% Buffer Doctrine**:

$$\text{Internal Risk Barrier} \equiv \frac{1}{2} \times \text{Contractual Breach Barrier}$$

```
   Contractual Threshold: $250.00 Max Daily Loss (5.00%)
======================================================================== [INSTANT BREACH]
   SAFETY BUFFER ZONE (Unreachable in normal operation)
------------------------------------------------------------------------
   FORTRESS-PROP Hard Cutoff: $125.00 Daily Loss (2.50%)
======================================================================== [HALT & FLATTEN]
   ALLOWABLE OPERATIONAL CORRIDOR: $0.00 to $125.00
======================================================================== [NORMAL TRADING]
```

By imposing hard halts at $50\%$ of the contractual ceiling:
1. Even under an extreme $3\times$ adverse slippage scenario on exit orders, the terminal account loss remains safely below the contractual fail boundary.
2. The account preserves equity to trade another day without forfeiting the evaluation fee or the funded account.

---

### 2. Mathematical Formalization of Rules

All evaluations are executed using `Decimal(38,18)` bit-exact financial arithmetic.

#### 2.1 Rule 1: Daily Equity Loss Cutoff

Let:
- $E_0$ = Daily starting equity recorded at 00:00:00 UTC (or broker server day roll).
- $B_t$ = Current account balance at time $t$.
- $U_t$ = Current unrealized profit/loss (floating PnL) at time $t$.
- $E_t = B_t + U_t$ = Current total equity at time $t$.
- $\Delta E_{\text{daily}} = E_0 - E_t$ = Daily loss accumulated so far.
- $L_{\text{daily, contract}} = 0.05 \times E_{\text{nominal}}$ = Contractual 5% daily loss (\$250.00 for \$5,000 nominal).
- $L_{\text{daily, internal}} = 0.025 \times E_{\text{nominal}}$ = Internal 2.50% daily loss buffer (\$125.00 for \$5,000 nominal).

$$\text{Condition: If } \Delta E_{\text{daily}} \ge L_{\text{daily, internal}} \implies \begin{cases} \text{Emit } \texttt{DAILY\_LOSS\_BREACH} \\ \text{Cancel all pending orders} \\ \text{Flatten all open positions immediately} \\ \text{Lock account until next 00:00:00 UTC reset} \end{cases}$$

Furthermore, any new `OrderIntent` whose prospective stop-loss risk $R_{\text{trade}}$ would cause potential daily loss to exceed the internal buffer is rejected pre-trade:

$$\text{Pre-Trade Rejection If: } (\Delta E_{\text{daily}} + R_{\text{trade}}) > L_{\text{daily, internal}}$$

#### 2.2 Rule 2: Maximum Drawdown (Static & Trailing Equity)

The engine supports three drawdown calculation modes configurable per account rule profile:
1. `STATIC`: Measured from initial starting nominal capital ($E_{\text{nominal}}$).
2. `TRAILING_BALANCE`: High-water mark tracks highest closed balance $B_{\text{HWM}}$.
3. `TRAILING_EQUITY`: High-water mark tracks highest recorded equity $E_{\text{HWM}}$ (including floating profit).

For a trailing equity contract:
$$\text{DD}_t = \max(0, E_{\text{HWM}} - E_t)$$

$$\text{Condition: If } \text{DD}_t \ge L_{\text{max\_dd, internal}} \implies \begin{cases} \text{Emit } \texttt{MAX\_DRAWDOWN\_BREACH} \\ \text{Immediate emergency liquidation} \\ \text{Permanent account suspension pending manual audit} \end{cases}$$

Where $L_{\text{max\_dd, internal}} = \$250.00$ ($5.00\%$) against the contractual \$500.00 ($10.00\%$) limit.

#### 2.3 Rule 3: Economic Calendar News Blackout

Prop firms strictly ban trading during high-impact news releases, or penalize profits generated during news volatility spikes.
Let $T_{\text{news}}$ be the scheduled release timestamp of any **HIGH** impact event on USD, EUR, GBP, or JPY (e.g., Non-Farm Payrolls, CPI, FOMC Interest Rate Decision):

$$\text{Blackout Window: } [T_{\text{news}} - 2 \text{ minutes}, \; T_{\text{news}} + 2 \text{ minutes}]$$

$$\text{If } t \in [T_{\text{news}} - \Delta t, T_{\text{news}} + \Delta t] \implies \text{Reject OrderIntent with } \texttt{REJECTED\_NEWS\_BLACKOUT}$$

#### 2.4 Rule 4: Mandatory Weekend Flattening

Holding foreign exchange or index exposures over the weekend introduces unhedged gap risk on Sunday 21:00 UTC market open. Prop firms frequently forbid weekend holding or levy severe penalties.

- **Order Intake Cutoff:** Friday 20:00:00 UTC. Zero new order intents accepted.
- **Mandatory Flatten Threshold:** Friday 20:45:00 UTC.
- At 20:45:00 UTC, `FORTRESS-PROP` generates market close orders for any lingering open position on Track 2 accounts.

```
Friday Timeline (UTC):
  00:00:00 -----------------> 20:00:00 -------------> 20:45:00 -----------> 21:00:00
      [Normal Execution]         [No New Entries]     [FORCE FLATTEN]       [FX Closes]
```

#### 2.5 Rule 5: Lot Sizing & Concentration Invariant

To satisfy consistency rules and prevent martingale or revenge-trading behavior:
1. Risk per trade is locked at $\le 0.50\%$ of nominal equity (\$25.00 on \$5,000).
2. Maximum position size per trade is strictly capped based on instrument stop-loss distance:
   $$\text{Lots} = \min\left(\text{Sizer}(\text{Risk}, \text{SL}), \; \text{MaxAllowedLots}\right)$$
3. Adverse rounding (`ROUND_DOWN`) guarantees the position size never rounds up to an extra micro-lot.

---

### 3. Order Authorization & Cryptographic Stamping

Under ADR-18, the execution adapter will reject any order lacking a valid `ApprovedOrderIntent` cryptographic stamp.

```python
@dataclass(frozen=True)
class ApprovedOrderIntent:
    intent: OrderIntent
    evaluation_id: UUID
    policy_version: str
    approved_at: datetime
    signature: str  # HMAC-SHA256 of intent_id + account_id + approved_at
```

1. `FortressPropEngine.evaluate(intent, account, market_state)` performs all 5 rule checks.
2. If all pass, it generates a unique `evaluation_id` and timestamps the approval.
3. The resulting `ApprovedOrderIntent` is signed with the node's local security key.
4. The Prop Execution Adapter validates the signature before translating the intent into an MT5/Fix API order packet.

---

### 4. Failure Mode Matrix & Fail-Closed Protocols

| Failure Event | System Response | Recovery Procedure |
| :--- | :--- | :--- |
| **Market Data Feed Disconnect** | Fail-Closed: All new orders rejected (`REJECTED_STALE_TICK`). Existing SL/TP orders remain managed server-side. | Auto-reconnect with exponential backoff. Alert Discord `#ops-telemetry`. |
| **Economic Calendar Unavailable** | Fail-Closed: News filter enters high-caution mode; all non-Asian-session entries rejected. | Failover to secondary calendar mirror. |
| **Broker State Desynchronization** | Account marked `UNKNOWN`; trading halted on Track 2. Reconciler scans open tickets. | Run `AccountReconciler.reconcile()`. If orphan position found, adopt or close. |
| **Internal Safety Buffer Reached** | Daily trading halted. Telemetry alarm triggered. | Zero manual intervention required; engine automatically re-arms at 00:00 UTC. |
