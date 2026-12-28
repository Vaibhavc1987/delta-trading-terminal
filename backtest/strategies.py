"""Canonical BTC 0 DTE options strategy registry and exact per-lot margin formulas."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List

CV = 0.001  # Delta Exchange India BTC option contract value (BTC per lot)
DTE_LABEL = "0 DTE (17h->4h, 00:30-13:30 IST)"


@dataclass(frozen=True)
class StrategySpec:
    name: str
    category: str          # "debit" | "credit_spread" | "short_undefined"
    delta_label: str
    iv_regime_dir: str     # "high" (iv_rank >= 50) | "low" (iv_rank <= 50)
    build_day_legs: Callable[[Dict[str, Any]], List[Dict[str, Any]]]
    dte_label: str = DTE_LABEL


def _atm_call_leg(day: Dict[str, Any], side: int) -> Dict[str, Any]:
    return {
        "side": side,
        "is_call": True,
        "strike": day["strike"],
        "entry_px": day["c_atm_entry"],
        "closes": day["c_atm"],
        "entry_delta": day["c_atm_delta"],
    }


def _atm_put_leg(day: Dict[str, Any], side: int) -> Dict[str, Any]:
    return {
        "side": side,
        "is_call": False,
        "strike": day["strike"],
        "entry_px": day["p_atm_entry"],
        "closes": day["p_atm"],
        "entry_delta": day["p_atm_delta"],
    }


def _otm_call_leg(day: Dict[str, Any], offset: float, side: int) -> Dict[str, Any]:
    w = day["otm_calls"][offset]
    return {
        "side": side,
        "is_call": True,
        "strike": w["strike"],
        "entry_px": w["entry_px"],
        "closes": w["closes"],
        "entry_delta": w["entry_delta"],
    }


def _otm_put_leg(day: Dict[str, Any], offset: float, side: int) -> Dict[str, Any]:
    w = day["otm_puts"][offset]
    return {
        "side": side,
        "is_call": False,
        "strike": w["strike"],
        "entry_px": w["entry_px"],
        "closes": w["closes"],
        "entry_delta": w["entry_delta"],
    }


STRATEGY_REGISTRY: List[StrategySpec] = [
    StrategySpec(
        name="long_call",
        category="debit",
        delta_label="+0.50Δ ATM CE",
        iv_regime_dir="low",
        build_day_legs=lambda d: [_atm_call_leg(d, +1)],
    ),
    StrategySpec(
        name="short_call",
        category="short_undefined",
        delta_label="-0.50Δ ATM CE",
        iv_regime_dir="high",
        build_day_legs=lambda d: [_atm_call_leg(d, -1)],
    ),
    StrategySpec(
        name="long_put",
        category="debit",
        delta_label="-0.50Δ ATM PE",
        iv_regime_dir="low",
        build_day_legs=lambda d: [_atm_put_leg(d, +1)],
    ),
    StrategySpec(
        name="short_put",
        category="short_undefined",
        delta_label="+0.50Δ ATM PE",
        iv_regime_dir="high",
        build_day_legs=lambda d: [_atm_put_leg(d, -1)],
    ),
    StrategySpec(
        name="bull_call_spread",
        category="debit",
        delta_label="+0.50Δ / +0.25Δ CE",
        iv_regime_dir="low",
        build_day_legs=lambda d: [_atm_call_leg(d, +1), _otm_call_leg(d, 0.015, -1)],
    ),
    StrategySpec(
        name="bear_put_spread",
        category="debit",
        delta_label="-0.50Δ / -0.25Δ PE",
        iv_regime_dir="low",
        build_day_legs=lambda d: [_atm_put_leg(d, +1), _otm_put_leg(d, -0.015, -1)],
    ),
    StrategySpec(
        name="bull_put_spread",
        category="credit_spread",
        delta_label="-0.33Δ / -0.13Δ PE",
        iv_regime_dir="high",
        build_day_legs=lambda d: [_otm_put_leg(d, -0.010, -1), _otm_put_leg(d, -0.025, +1)],
    ),
    StrategySpec(
        name="bear_call_spread",
        category="credit_spread",
        delta_label="+0.33Δ / +0.13Δ CE",
        iv_regime_dir="high",
        build_day_legs=lambda d: [_otm_call_leg(d, 0.010, -1), _otm_call_leg(d, 0.025, +1)],
    ),
    StrategySpec(
        name="short_strangle",
        category="short_undefined",
        delta_label="±0.25Δ OTM CE+PE",
        iv_regime_dir="high",
        build_day_legs=lambda d: [_otm_call_leg(d, 0.015, -1), _otm_put_leg(d, -0.015, -1)],
    ),
    StrategySpec(
        name="long_strangle",
        category="debit",
        delta_label="±0.25Δ OTM CE+PE",
        iv_regime_dir="low",
        build_day_legs=lambda d: [_otm_call_leg(d, 0.015, +1), _otm_put_leg(d, -0.015, +1)],
    ),
]


def spread_max_loss_per_lot(legs: List[Dict[str, Any]]) -> float:
    """Defined max loss (USD/lot) for a 2-leg credit vertical spread."""
    if len(legs) != 2:
        return float("inf")
    width = abs(legs[0]["strike"] - legs[1]["strike"])
    net_credit = -sum(leg["side"] * leg["entry_px"] for leg in legs)
    return max(0.01, (width - max(0.0, net_credit)) * CV)


def lot_margin_usd(
    spec: StrategySpec,
    legs: List[Dict[str, Any]],
    spot: float,
    leverage: int,
    no_spread_offset: bool = False,
) -> float:
    """Compute Delta Exchange India isolated margin requirement per 1 strategy lot (USD)."""
    lev = max(1.0, float(leverage))
    if spec.category == "debit":
        net_debit = sum(leg["side"] * leg["entry_px"] for leg in legs)
        return max(0.01, net_debit * CV)

    short_legs = [leg for leg in legs if leg["side"] == -1]
    short_leg_margin = (
        len(short_legs) * (spot * CV / lev) + sum(leg["entry_px"] * CV for leg in short_legs)
    )
    if spec.category == "credit_spread" and not no_spread_offset:
        max_loss = spread_max_loss_per_lot(legs)
        return min(short_leg_margin, max_loss)
    return short_leg_margin
