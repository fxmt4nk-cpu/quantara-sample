"""Structured failure features, evidence-backed rule provenance, and A/B control testing (Phase 7).

Transforms unstructured LLM post-mortems into an empirical learning loop:
1. Rules must have explicit provenance (originating trial IDs) and support counts.
2. Only rules with >= K (default 5) supporting trials advance from 'candidate' to 'supported'.
3. Near-identical rules are deduplicated and capped per instrument/theme.
4. A/B check: exactly 20% of sprints run WITHOUT injected rules as an unadulterated control group.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger("quantara.factory.learning")


@dataclass
class DistilledRule:
    rule_id: str
    rule_text: str
    instrument: str
    theme: str
    status: str = "candidate"  # "candidate" | "supported" | "rejected"
    support_count: int = 1
    supporting_trial_ids: list[str] = field(default_factory=list)
    expressibility: str = "expressible"  # "expressible" | "advisory"
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


ADVISORY_PATTERNS = re.compile(
    r"\b(fold|folds|fold-level|stability|robustness|generalization|sharpe|dispersion|"
    r"walk-forward|wfo|placebo|monte carlo|percentile|iqr|unaligned|mixed/transition|"
    r"meta-rule|drawdown|pnl)\b",
    re.IGNORECASE,
)


def tag_rule_expressibility(rule_text: str) -> str:
    """Deterministically classify a rule as 'expressible' or 'advisory'.
    
    Advisory rules describe walk-forward stability, Sharpe hurdles, or meta-heuristics
    that cannot be evaluated in closed-bar DSL conditions.
    """
    cleaned = rule_text.lower()
    if "atr_percentile_rank" in cleaned:
        cleaned = cleaned.replace("atr_percentile_rank", "")
    if ADVISORY_PATTERNS.search(cleaned):
        return "advisory"
    return "expressible"


def normalize_rule_text(text: str) -> str:
    """Normalize rule string by stripping whitespace, bullets, and boilerplate."""
    cleaned = text.strip()
    cleaned = re.sub(r"^[\s•\-\*\d\.]+", "", cleaned).strip()
    # Normalize common abbreviations and whitespace
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.lower()


def compute_rule_id(rule_text: str, instrument: str, theme: str) -> str:
    norm = normalize_rule_text(rule_text)
    raw = f"{instrument.upper()}:{theme.upper()}:{norm}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class RuleProvenanceEngine:
    """Tracks rule lifecycle, trial provenance, support thresholds, and A/B allocation."""

    def __init__(
        self,
        min_support_trials: int = 5,
        max_rules_per_cell: int = 5,
        persistence_path: Path | str | None = None,
    ) -> None:
        self.min_support_trials = min_support_trials
        self.max_rules_per_cell = max_rules_per_cell
        self.persistence_path = Path(persistence_path) if persistence_path else None
        self.rules: dict[str, DistilledRule] = {}
        self._load_state()

    def record_rule_observation(
        self,
        rule_text: str,
        trial_id: str,
        instrument: str,
        theme: str,
    ) -> DistilledRule:
        """Register a distilled rule observation from a research trial."""
        norm_text = normalize_rule_text(rule_text)
        if len(norm_text) < 10:
            # Reject trivial/empty fragments
            raise ValueError(f"Rule text too short or uninformative: '{rule_text}'")

        rule_id = compute_rule_id(norm_text, instrument, theme)
        exp_tag = tag_rule_expressibility(rule_text)

        if rule_id in self.rules:
            rule = self.rules[rule_id]
            rule.expressibility = exp_tag
            if trial_id not in rule.supporting_trial_ids:
                rule.supporting_trial_ids.append(trial_id)
                rule.support_count = len(rule.supporting_trial_ids)
                rule.updated_at = datetime.now(UTC).isoformat()
        else:
            rule = DistilledRule(
                rule_id=rule_id,
                rule_text=rule_text.strip(),
                instrument=instrument,
                theme=theme,
                status="candidate",
                support_count=1,
                supporting_trial_ids=[trial_id],
                expressibility=exp_tag,
            )
            self.rules[rule_id] = rule

        # Promote to 'supported' if support threshold reached
        if rule.support_count >= self.min_support_trials and rule.status == "candidate":
            rule.status = "supported"
            logger.info(
                "🎓 Rule '%s' promoted to SUPPORTED status (%d supporting trials)",
                rule.rule_id,
                rule.support_count,
            )

        self._save_state()
        return rule

    def get_injected_rules(
        self,
        instrument: str,
        theme: str,
        is_control: bool = False,
    ) -> list[str]:
        """Fetch active rules for LLM prompt injection. Returns [] if control sprint."""
        if is_control:
            logger.info("A/B Control Group sprint: rules injection suppressed.")
            return []

        theme_u = theme.upper().strip()
        match_all_themes = theme_u in ("ALL", "*", "")
        matching: list[DistilledRule] = [
            r for r in self.rules.values()
            if r.instrument.upper() == instrument.upper()
            and (match_all_themes or r.theme.upper() == theme_u)
            and r.status == "supported"
            and getattr(r, "expressibility", "expressible") == "expressible"
        ]

        # Sort by support count descending
        matching.sort(key=lambda r: r.support_count, reverse=True)
        top_rules = matching[: self.max_rules_per_cell]
        return [r.rule_text for r in top_rules]

    @staticmethod
    def is_control_sprint(sprint_idx: int, control_fraction: float = 0.20) -> bool:
        """Deterministic 20% control group allocation based on sprint index."""
        # E.g. every 5th sprint (sprint_idx % 5 == 0) is a control sprint
        interval = int(round(1.0 / max(0.01, min(1.0, control_fraction))))
        return (sprint_idx % interval) == 0

    def _save_state(self) -> None:
        if not self.persistence_path:
            return
        try:
            self.persistence_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "min_support_trials": self.min_support_trials,
                "rules": {k: asdict(v) for k, v in self.rules.items()},
            }
            with open(self.persistence_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
        except Exception as e:
            logger.warning("Failed to persist rules to %s: %s", self.persistence_path, e)

    def audit_and_tag_existing_rules(self) -> dict[str, int]:
        """Audit all loaded rules, tagging each as 'expressible' or 'advisory' without deleting any."""
        counts = {"expressible": 0, "advisory": 0}
        for rule in self.rules.values():
            rule.expressibility = tag_rule_expressibility(rule.rule_text)
            counts[rule.expressibility] += 1
        self._save_state()
        return counts

    def _load_state(self) -> None:
        if not self.persistence_path or not self.persistence_path.exists():
            return
        try:
            with open(self.persistence_path, encoding="utf-8") as f:
                data = json.load(f)
            rules_data = data.get("rules", {})
            for k, r_dict in rules_data.items():
                if "expressibility" not in r_dict:
                    r_dict["expressibility"] = tag_rule_expressibility(r_dict.get("rule_text", ""))
                self.rules[k] = DistilledRule(**r_dict)
        except Exception as e:
            logger.warning("Failed to load rules from %s: %s", self.persistence_path, e)


def build_structured_failure_features(
    outcome_class: str,
    metrics: dict[str, Any],
    parameters: dict[str, Any],
    fold_sharpes: list[float] | None = None,
) -> dict[str, Any]:
    """Extract fine-grained diagnostic failure features for KB persistence."""
    sharpes = fold_sharpes or metrics.get("fold_sharpes", [])
    dispersion = 0.0
    if len(sharpes) > 1:
        mean_s = sum(sharpes) / len(sharpes)
        var = sum((s - mean_s) ** 2 for s in sharpes) / (len(sharpes) - 1)
        dispersion = round(var ** 0.5, 4)

    return {
        "outcome_class": outcome_class,
        "mean_test_sharpe": metrics.get("mean_test_sharpe", 0.0),
        "holdout_sharpe": metrics.get("holdout_sharpe", 0.0),
        "wfo_efficiency": metrics.get("generalization_ratio", 0.0),
        "fold_sharpe_dispersion": dispersion,
        "total_trades": metrics.get("total_trades", 0),
        "cost_stress_expectancy": metrics.get("cost_stress_expectancy", 0.0),
        "placebo_margin": metrics.get("placebo_margin", 0.0),
        "parameters": parameters,
    }
