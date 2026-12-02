"""Sealed holdout evaluation enclave service (Phase 5, ADR-13, ADR-18).

Physically isolated authority for evaluating out-of-sample holdout partitions:
1. Research workers NEVER receive holdout data or holdout decryption keys.
2. The enclave verifies the single-use ticket and burns it permanently before evaluation.
3. Evaluates frozen candidate specification inside isolated memory.
4. Generates cryptographically signed HoldoutEvaluationProof.
5. Only a verified, passing HoldoutEvaluationProof allows transition to OOS_VALIDATED.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID, uuid4

from quantara.judge.tickets import HoldoutTicketIssuer, HoldoutTicketValidationError
from quantara.judge.types import HoldoutTicket, HoldoutTicketState
from quantara.market_data import InstrumentSpecification, NormalizedCandle
from quantara.strategies.spec import StrategySpec

__all__ = [
    "HoldoutEnclaveService",
    "HoldoutEvaluationProof",
    "HoldoutSimulator",
    "verify_enclave_proof",
]


class HoldoutSimulator(Protocol):
    """Protocol for injected simulation engine to preserve JUDGE architectural decoupling."""

    def run(
        self,
        spec: StrategySpec,
        candles: Sequence[NormalizedCandle],
        instrument: InstrumentSpecification,
    ) -> Any: ...


@dataclass(frozen=True, slots=True)
class HoldoutEvaluationProof:
    """Cryptographically signed proof of sealed holdout execution emitted exclusively by JUDGE."""

    evaluation_id: UUID
    ticket_id: UUID
    strategy_id: str
    hypothesis_lineage_id: UUID
    partition_epoch: str
    holdout_trades: int
    holdout_sharpe: Decimal
    holdout_return_pct: Decimal
    holdout_expectancy: Decimal
    passes_holdout: bool
    evaluated_at: datetime
    signer_key_id: str
    signature: str

    def canonical_string(self) -> str:
        parts = [
            f"eval_id={self.evaluation_id}",
            f"ticket_id={self.ticket_id}",
            f"strategy_id={self.strategy_id}",
            f"lineage_id={self.hypothesis_lineage_id}",
            f"epoch={self.partition_epoch}",
            f"trades={self.holdout_trades}",
            f"sharpe={self.holdout_sharpe}",
            f"return_pct={self.holdout_return_pct}",
            f"expectancy={self.holdout_expectancy}",
            f"passed={str(self.passes_holdout).lower()}",
            f"evaluated_at={self.evaluated_at.isoformat()}",
            f"signer_key_id={self.signer_key_id}",
        ]
        return "|".join(parts)


def verify_enclave_proof(proof: HoldoutEvaluationProof, secret_key: bytes) -> bool:
    """Verify cryptographic signature on HoldoutEvaluationProof."""
    if not proof.signature or not proof.signer_key_id:
        return False
    payload = proof.canonical_string().encode("utf-8")
    expected_sig = hmac.new(secret_key, payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(proof.signature, expected_sig)


class HoldoutEnclaveService:
    """Isolated holdout authority service operating inside the JUDGE security boundary."""

    def __init__(
        self,
        ticket_issuer: HoldoutTicketIssuer,
        holdout_store: Mapping[str, Sequence[NormalizedCandle]] | None = None,
        signing_key: bytes | None = None,
        key_id: str = "judge_kms_primary_2026",
        simulator: HoldoutSimulator | None = None,
    ) -> None:
        self.ticket_issuer = ticket_issuer
        self.holdout_store = dict(holdout_store or {})
        self.signing_key = signing_key or b"default_judge_enclave_key_rotate_in_prod"
        self.key_id = key_id
        self.simulator = simulator
        self._access_log: list[dict[str, Any]] = []

    def load_sealed_partition(
        self,
        partition_epoch: str,
        candles: Sequence[NormalizedCandle],
    ) -> None:
        """Load sealed partition data into the isolated enclave store."""
        self.holdout_store[partition_epoch] = tuple(candles)

    def evaluate_holdout(
        self,
        ticket: HoldoutTicket,
        ticket_secret: str,
        frozen_spec: StrategySpec,
        instrument: InstrumentSpecification,
        actor: str = "quantara_judge_enclave",
        simulator: HoldoutSimulator | None = None,
    ) -> HoldoutEvaluationProof:
        """Burn ticket and execute out-of-sample holdout evaluation in enclave memory."""
        # 1. Cryptographic validation of ticket secret
        secret_hash = hashlib.sha256(ticket_secret.encode("utf-8")).hexdigest()
        if secret_hash != ticket.ticket_token_hash:
            raise HoldoutTicketValidationError(
                "Holdout verification failed: ticket secret token hash mismatch"
            )

        # 2. Check ticket state in issuer
        current_ticket = self.ticket_issuer.get_ticket(
            ticket.partition_epoch, ticket.hypothesis_lineage_id
        )
        if current_ticket is None:
            raise HoldoutTicketValidationError("Ticket does not exist in JUDGE authority")
        if current_ticket.state != HoldoutTicketState.ISSUED:
            raise HoldoutTicketValidationError(
                f"Ticket is not valid for use (current state: {current_ticket.state.value})"
            )

        # 3. Permanently burn ticket BEFORE running simulation
        self.ticket_issuer.consume_ticket(ticket.partition_epoch, ticket.hypothesis_lineage_id)

        # 4. Fetch sealed partition
        if ticket.partition_epoch not in self.holdout_store:
            raise HoldoutTicketValidationError(
                f"Sealed holdout epoch '{ticket.partition_epoch}' not loaded in enclave"
            )
        holdout_candles = self.holdout_store[ticket.partition_epoch]
        if not holdout_candles:
            raise HoldoutTicketValidationError(
                f"Sealed holdout epoch '{ticket.partition_epoch}' has zero candles"
            )

        # 5. Run simulation inside isolated enclave memory via injected simulator
        sim_engine = simulator or self.simulator
        if sim_engine is None:
            raise HoldoutTicketValidationError("No holdout simulator configured in enclave")
        sim_result = sim_engine.run(frozen_spec, holdout_candles, instrument)

        trades = sim_result.metrics.total_trades
        trade_returns = sim_result.trade_returns
        expectancy = (
            sum(trade_returns, Decimal("0")) / Decimal(len(trade_returns))
            if trade_returns
            else Decimal("0")
        )

        import math

        if len(trade_returns) >= 2:
            float_returns = [float(r) for r in trade_returns]
            n = len(float_returns)
            mean_ret = math.fsum(float_returns) / n
            variance = math.fsum((x - mean_ret) ** 2 for x in float_returns) / (n - 1)
            std_dev = math.sqrt(variance)
            sharpe = (
                Decimal(str(round((mean_ret / std_dev) * math.sqrt(252), 6)))
                if std_dev > 0
                else Decimal("0")
            )
        else:
            sharpe = Decimal("0")

        # Acceptance: Positive out-of-sample Sharpe, positive expectancy, at least 1 trade
        passes = (trades >= 1) and (sharpe > Decimal("0")) and (expectancy > Decimal("0"))

        eval_id = uuid4()
        now_dt = datetime.now(tz=UTC)

        # Create unsigned proof
        raw_proof = HoldoutEvaluationProof(
            evaluation_id=eval_id,
            ticket_id=ticket.ticket_id,
            strategy_id=frozen_spec.strategy_id,
            hypothesis_lineage_id=ticket.hypothesis_lineage_id,
            partition_epoch=ticket.partition_epoch,
            holdout_trades=trades,
            holdout_sharpe=sharpe,
            holdout_return_pct=sim_result.metrics.total_return_pct,
            holdout_expectancy=expectancy,
            passes_holdout=passes,
            evaluated_at=now_dt,
            signer_key_id=self.key_id,
            signature="",
        )

        # 6. Cryptographically sign proof
        sig = hmac.new(
            self.signing_key, raw_proof.canonical_string().encode("utf-8"), hashlib.sha256
        ).hexdigest()

        signed_proof = HoldoutEvaluationProof(
            evaluation_id=eval_id,
            ticket_id=ticket.ticket_id,
            strategy_id=frozen_spec.strategy_id,
            hypothesis_lineage_id=ticket.hypothesis_lineage_id,
            partition_epoch=ticket.partition_epoch,
            holdout_trades=trades,
            holdout_sharpe=sharpe,
            holdout_return_pct=sim_result.metrics.total_return_pct,
            holdout_expectancy=expectancy,
            passes_holdout=passes,
            evaluated_at=now_dt,
            signer_key_id=self.key_id,
            signature=sig,
        )

        # 7. Record immutable audit log
        self._access_log.append(
            {
                "log_id": uuid4(),
                "epoch_id": ticket.partition_epoch,
                "ticket_id": ticket.ticket_id,
                "strategy_id": frozen_spec.strategy_id,
                "actor": actor,
                "access_kind": "EVALUATION_AND_BURN",
                "evaluated_at": now_dt,
                "passes_holdout": passes,
            }
        )

        return signed_proof
