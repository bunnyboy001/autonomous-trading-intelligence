"""Evidence-aware strategy arbitration and trade-idea construction."""
from __future__ import annotations

from dataclasses import dataclass
from .features import FeatureRow
from .models import TradeIdea
from .regime import classify_regime
from .scoring import Evidence, score_evidence
from .strategies import StrategySignal, evaluate_strategies


@dataclass(frozen=True)
class CandidateAssessment:
    strategy: str
    side: str
    raw_score: float
    context_score: float
    combined_score: float
    accepted: bool
    reason: str


@dataclass(frozen=True)
class Decision:
    idea: TradeIdea | None
    regime: str
    reason: str
    selected_strategy: str | None = None
    quality_score: float = 0.0
    assessments: tuple[CandidateAssessment, ...] = ()


def _context_evidence(row: FeatureRow, candidate: StrategySignal, regime_label: str) -> Evidence:
    directional = "trending_up" if candidate.side.value == "long" else "trending_down"
    trend = 1.0 if regime_label == directional else 0.65 if regime_label == "range_or_neutral" else 0.25
    if row.rsi is None:
        momentum = 0.5
    elif candidate.side.value == "long":
        momentum = min(1.0, max(0.0, (row.rsi - 35) / 40))
    else:
        momentum = min(1.0, max(0.0, (65 - row.rsi) / 40))

    structure = 0.5
    if row.prior_high is not None and row.candle.close > row.prior_high and candidate.side.value == "long":
        structure = 1.0
    elif row.prior_low is not None and row.candle.close < row.prior_low and candidate.side.value == "short":
        structure = 1.0

    # Actual liquidity, macro and order-flow feeds are not connected. Neutral
    # placeholders prevent the engine from pretending those inputs were observed.
    liquidity = 0.5
    macro_alignment = 0.5

    if row.atr is None or row.candle.close <= 0:
        volatility_quality = 0.5
    else:
        normalized_atr = row.atr / row.candle.close
        volatility_quality = 1.0 if normalized_atr <= 0.02 else 0.65 if normalized_atr <= 0.04 else 0.2

    return Evidence(trend, momentum, structure, liquidity, volatility_quality, macro_alignment)


def make_decision(
    symbol: str,
    row: FeatureRow,
    minimum_score: float = 0.72,
    maximum_volatility_atr_fraction: float = 0.04,
) -> Decision:
    """Select at most one candidate using strategy and context evidence.

    The combined score is 65% strategy score and 35% context evidence. Unknown
    liquidity/macro inputs are neutral, not fabricated. High-volatility regimes
    are blocked pending a dedicated volatility-aware risk model.
    """
    if not 0 <= minimum_score <= 1:
        raise ValueError("minimum_score must be between 0 and 1")
    if maximum_volatility_atr_fraction <= 0:
        raise ValueError("maximum_volatility_atr_fraction must be positive")

    regime = classify_regime(row)
    if regime.label in {"warming_up", "unknown"}:
        return Decision(None, regime.label, regime.rationale)

    if regime.label.startswith("high_volatility_"):
        return Decision(None, regime.label, "Rejected: high-volatility regime requires a dedicated risk model.")

    candidates = evaluate_strategies(row)
    if not candidates:
        return Decision(None, regime.label, "No strategy produced a valid candidate.")

    assessments: list[CandidateAssessment] = []
    eligible: list[tuple[float, StrategySignal]] = []
    for candidate in candidates:
        directional_regime = regime.label
        if candidate.strategy == "mean_reversion" and directional_regime in {"trending_up", "trending_down"}:
            assessments.append(CandidateAssessment(
                candidate.strategy, candidate.side.value, candidate.score, 0.0, 0.0,
                False, "Mean reversion is blocked in a directional trend."
            ))
            continue

        if row.atr is not None and row.candle.close > 0:
            if row.atr / row.candle.close > maximum_volatility_atr_fraction:
                assessments.append(CandidateAssessment(
                    candidate.strategy, candidate.side.value, candidate.score, 0.0, 0.0,
                    False, "ATR fraction exceeds the configured volatility ceiling."
                ))
                continue

        evidence = _context_evidence(row, candidate, directional_regime)
        context_score = score_evidence(evidence)
        combined = 0.65 * candidate.score + 0.35 * context_score
        accepted = combined >= minimum_score
        reason = ("Passed strategy and context threshold." if accepted
                  else "Combined strategy/context score below threshold.")
        assessments.append(CandidateAssessment(
            candidate.strategy, candidate.side.value, candidate.score,
            context_score, combined, accepted, reason
        ))
        if accepted:
            eligible.append((combined, candidate))

    if not eligible:
        return Decision(
            None, regime.label, "All candidates rejected by regime, volatility or evidence threshold.",
            assessments=tuple(assessments)
        )

    eligible.sort(key=lambda item: (item[0], item[1].strategy == "trend_breakout"), reverse=True)
    quality_score, selected = eligible[0]
    entry = row.candle.close
    if selected.side.value == "long":
        stop = entry - selected.stop_distance
        target = entry + selected.stop_distance * selected.reward_risk
    else:
        stop = entry + selected.stop_distance
        target = entry - selected.stop_distance * selected.reward_risk

    idea = TradeIdea(
        symbol=symbol, side=selected.side, entry=entry, stop=stop,
        target=target, score=quality_score,
        rationale=(f"{selected.strategy}: {selected.reason} Regime={regime.label}; "
                   f"context_score={next(a.context_score for a in assessments if a.strategy == selected.strategy):.3f}.")
    )
    return Decision(
        idea, regime.label, "Highest-scoring candidate passed context and risk filters.",
        selected.strategy, quality_score, tuple(assessments)
    )
