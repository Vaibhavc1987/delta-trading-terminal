"""Causal 1-minute isolated-margin BTC options backtest engine."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from .strategies import CV, StrategySpec, lot_margin_usd, spread_max_loss_per_lot

TICK = 0.10
TAKER_RATE = 0.0001
MAKER_RATE = 0.0001
PREM_CAP = 0.035
GST = 1.18
TAKER_SLIP_SIDE = 0.004
MAKER_SLIP_SIDE = 0.001
LIQ_PENALTY_RATE = 0.005
SIZE_BUFFER = 0.02
LEVERAGE_TIERS = (1, 5, 10, 25, 50, 100, 200)


def leg_fee_gst(spot: float, leg_px: float, rate: float = TAKER_RATE, prem_cap: float = PREM_CAP) -> float:
    notional_fee = rate * spot * CV
    cap_fee = prem_cap * max(0.0, leg_px) * CV if prem_cap > 0.0 else notional_fee
    return min(notional_fee, cap_fee) * GST


def leg_slip_usd(leg_px: float, slip_frac: float) -> float:
    if slip_frac <= 0.0:
        return 0.0
    return max(TICK, max(0.0, leg_px) * slip_frac) * CV


def _passes_iv_filter(day: Dict[str, Any], spec: StrategySpec, iv_filter: str) -> bool:
    if iv_filter == "all":
        return True
    if iv_filter == "iv_regime":
        return (day["iv_rank"] >= 50.0) if spec.iv_regime_dir == "high" else (day["iv_rank"] <= 50.0)
    raise ValueError(f"Unknown iv_filter: {iv_filter}")


def _compute_metrics(
    trades: List[Dict[str, Any]],
    daily_returns: List[float],
    start_capital: float,
    end_equity: float,
    max_dd_usd: float,
    max_dd_pct: float,
    skipped: int,
) -> Dict[str, Any]:
    n = len(trades)
    n_days = max(1, len(daily_returns))
    wins = [t for t in trades if t["net_usd"] > 0.0]
    losses = [t for t in trades if t["net_usd"] <= 0.0]
    sum_win = sum(t["net_usd"] for t in wins)
    sum_loss = abs(sum(t["net_usd"] for t in losses))
    if sum_win > 0.0 and sum_loss == 0.0:
        pf = 99.99
    elif sum_loss > 0.0:
        pf = sum_win / sum_loss
    else:
        pf = 0.0

    mean_r = sum(daily_returns) / float(n_days)
    var_r = sum((r - mean_r) ** 2 for r in daily_returns) / float(n_days)
    std_r = math.sqrt(var_r)
    sharpe = (mean_r / std_r) * math.sqrt(365.0) if std_r > 1e-12 else 0.0

    downside_sq = sum((min(0.0, r)) ** 2 for r in daily_returns) / float(n_days)
    downside_std = math.sqrt(downside_sq)
    sortino = (mean_r / downside_std) * math.sqrt(365.0) if downside_std > 1e-12 else (
        99.99 if mean_r > 0.0 else 0.0
    )

    eq_ratio = max(1e-9, end_equity) / max(1e-9, start_capital)
    # Guard exponent overflow for tiny/huge equity ratios
    exponent = 365.0 / float(n_days)
    raw_cagr = (eq_ratio ** exponent - 1.0) * 100.0 if eq_ratio < 1e6 else 99999.0
    cagr_pct = max(-100.0, min(99999.0, raw_cagr))
    calmar = (cagr_pct / max_dd_pct) if max_dd_pct > 1e-6 else (cagr_pct if cagr_pct > 0.0 else 0.0)
    calmar = max(-999.0, min(999.0, calmar))

    return {
        "trades": n,
        "skipped": skipped,
        "winners": len(wins),
        "losers": len(losses),
        "win_rate_pct": round((len(wins) / float(n) * 100.0) if n > 0 else 0.0, 2),
        "tp_cnt": sum(1 for t in trades if t["exit_reason"] == "TP"),
        "sl_cnt": sum(1 for t in trades if t["exit_reason"] == "SL"),
        "time_cnt": sum(1 for t in trades if t["exit_reason"] == "TIME_1330"),
        "liq_cnt": sum(1 for t in trades if t["exit_reason"] == "LIQUIDATED"),
        "gross_usd": round(sum(t["gross_usd"] for t in trades), 4),
        "fee_gst_usd": round(sum(t["fee_gst_usd"] for t in trades), 4),
        "slip_usd": round(sum(t["slip_usd"] for t in trades), 4),
        "liq_fee_usd": round(sum(t["liq_fee_usd"] for t in trades), 4),
        "net_usd": round(sum(t["net_usd"] for t in trades), 4),
        "end_equity_usd": round(end_equity, 4),
        "profit_factor": round(min(99.99, pf), 4),
        "sharpe": round(max(-99.0, min(99.0, sharpe)), 4),
        "sortino": round(max(-99.0, min(99.0, sortino)), 4),
        "calmar": round(calmar, 4),
        "max_dd_usd": round(max_dd_usd, 4),
        "max_dd_pct": round(max_dd_pct, 2),
        "cagr_pct": round(cagr_pct, 2),
        "avg_lots": round((sum(t["lots"] for t in trades) / float(n)) if n > 0 else 0.0, 2),
    }


def simulate_window(
    days: List[Dict[str, Any]],
    spec: StrategySpec,
    leverage: int,
    iv_filter: str = "all",
    exit_rule: str = "tp40_sl30",
    start_capital: float = 1000.0,
    margin_alloc_frac: float = 0.25,
    compounding: bool = True,
    taker_rate: float = TAKER_RATE,
    maker_rate: float = MAKER_RATE,
    prem_cap: float = PREM_CAP,
    taker_slip: float = TAKER_SLIP_SIDE,
    maker_slip: float = MAKER_SLIP_SIDE,
    no_spread_offset: bool = False,
    record_trades: bool = True,
    tp_pct: float = 40.0,
    sl_pct: float = 30.0,
) -> Dict[str, Any]:
    """Run causal 1-minute backtest over a chronological list of day dicts."""
    if spec.category == "debit" and leverage > 1:
        return {
            "status": "NA_EXCHANGE_1X_CAP",
            "eff_leverage": 1,
            "metrics": _compute_metrics([], [0.0] * max(1, len(days)), start_capital, start_capital, 0.0, 0.0, len(days)),
            "trades": [],
        }

    eff_leverage = 1 if spec.category == "debit" else int(leverage)
    equity = float(start_capital)
    peak_eq = equity
    max_dd_usd = 0.0
    max_dd_pct = 0.0
    daily_returns: List[float] = []
    trades: List[Dict[str, Any]] = []
    skipped = 0

    for day in days:
        eq_start_day = equity
        if not _passes_iv_filter(day, spec, iv_filter):
            daily_returns.append(0.0)
            continue

        legs = spec.build_day_legs(day)
        spot = day["spot_entry"]
        net_entry_signed = sum(leg["side"] * leg["entry_px"] for leg in legs)
        # Debit strategies must have positive net debit; short/credit must have positive net credit
        if spec.category == "debit" and net_entry_signed <= 1e-6:
            skipped += 1
            daily_returns.append(0.0)
            continue
        if spec.category != "debit" and net_entry_signed >= -1e-6:
            skipped += 1
            daily_returns.append(0.0)
            continue

        base_margin_lot = lot_margin_usd(spec, legs, spot, eff_leverage, no_spread_offset=no_spread_offset)
        entry_fee_lot = sum(leg_fee_gst(spot, leg["entry_px"], taker_rate, prem_cap) for leg in legs)
        est_rt_fee_lot = entry_fee_lot * 2.0
        req_per_lot = base_margin_lot * (1.0 + SIZE_BUFFER) + est_rt_fee_lot

        base_capital = equity if compounding else start_capital
        budget = base_capital * margin_alloc_frac
        lots = int(math.floor(budget / req_per_lot)) if req_per_lot > 0.0 else 0
        if lots < 1:
            skipped += 1
            daily_returns.append(0.0)
            continue

        posted_margin = lots * base_margin_lot
        entry_fee_usd = entry_fee_lot * lots
        entry_slip_usd = sum(leg_slip_usd(leg["entry_px"], taker_slip) for leg in legs) * lots

        short_notional_lot = sum(spot * CV for leg in legs if leg["side"] == -1)
        mm_base = max(0.50 * short_notional_lot / float(eff_leverage), 0.0025 * short_notional_lot) * lots
        if spec.category == "credit_spread" and not no_spread_offset:
            max_loss_lot = spread_max_loss_per_lot(legs)
            mm_base = min(mm_base, max_loss_lot * lots * 0.50)

        denom = abs(net_entry_signed) * CV * lots
        n_bars = len(day["ts"])
        exit_idx = n_bars - 1
        exit_reason = "TIME_1330"

        for i in range(n_bars):
            unrealized = 0.0
            for leg in legs:
                unrealized += leg["side"] * (leg["closes"][i] - leg["entry_px"])
            unrealized *= CV * lots

            # Liquidation check FIRST (before SL/TP) for short / credit positions
            if spec.category != "debit":
                isolated_eq = posted_margin + unrealized - entry_fee_usd - entry_slip_usd
                if isolated_eq <= mm_base:
                    exit_idx = i
                    exit_reason = "LIQUIDATED"
                    break

            if exit_rule == "tp40_sl30" and denom > 0.0:
                pnl_pct = (unrealized / denom) * 100.0
                if pnl_pct >= tp_pct:
                    exit_idx = i
                    exit_reason = "TP"
                    break
                if pnl_pct <= -sl_pct:
                    exit_idx = i
                    exit_reason = "SL"
                    break

        exit_px_list = [leg["closes"][exit_idx] for leg in legs]
        gross_usd = sum(leg["side"] * (exit_px_list[j] - leg["entry_px"]) for j, leg in enumerate(legs)) * CV * lots

        if exit_reason == "TP":
            exit_rate = maker_rate
            exit_slip_rate = maker_slip
        else:
            exit_rate = taker_rate
            exit_slip_rate = taker_slip

        exit_fee_usd = sum(leg_fee_gst(spot, exit_px_list[j], exit_rate, prem_cap) for j in range(len(legs))) * lots
        exit_slip_usd = sum(leg_slip_usd(exit_px_list[j], exit_slip_rate) for j in range(len(legs))) * lots

        fee_gst_usd = entry_fee_usd + exit_fee_usd
        slip_usd = entry_slip_usd + exit_slip_usd

        if exit_reason == "LIQUIDATED":
            raw_liq_fee = LIQ_PENALTY_RATE * short_notional_lot * lots * GST
            raw_net = gross_usd - fee_gst_usd - slip_usd - raw_liq_fee
            # Isolated margin cannot lose more than posted margin
            net_usd = max(-posted_margin, raw_net)
            liq_fee_usd = gross_usd - fee_gst_usd - slip_usd - net_usd
        else:
            liq_fee_usd = 0.0
            net_usd = gross_usd - fee_gst_usd - slip_usd

        equity = max(0.0, equity + net_usd)
        if equity > peak_eq:
            peak_eq = equity
        dd_usd = peak_eq - equity
        dd_pct = (dd_usd / peak_eq * 100.0) if peak_eq > 0.0 else 100.0
        if dd_usd > max_dd_usd:
            max_dd_usd = dd_usd
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct

        daily_ret = (net_usd / eq_start_day) if eq_start_day > 1e-9 else 0.0
        daily_returns.append(daily_ret)

        if record_trades:
            entry_net_px = abs(net_entry_signed)
            exit_net_px = abs(sum(leg["side"] * exit_px_list[j] for j, leg in enumerate(legs)))
            strike_desc = "/".join(
                f"{'C' if l['is_call'] else 'P'}{int(l['strike'])}" for l in legs
            )
            trades.append(
                {
                    "strategy": spec.name,
                    "leverage": leverage,
                    "eff_leverage": eff_leverage,
                    "date": day["date"],
                    "strike_desc": strike_desc,
                    "lots": lots,
                    "posted_margin_usd": posted_margin,
                    "entry_px": entry_net_px,
                    "exit_px": exit_net_px,
                    "exit_reason": exit_reason,
                    "hold_mins": exit_idx + 1,
                    "gross_usd": gross_usd,
                    "fee_gst_usd": fee_gst_usd,
                    "slip_usd": slip_usd,
                    "liq_fee_usd": liq_fee_usd,
                    "net_usd": net_usd,
                    "eq_after_usd": equity,
                }
            )

    metrics = _compute_metrics(trades, daily_returns, start_capital, equity, max_dd_usd, max_dd_pct, skipped)
    return {
        "status": "OK",
        "eff_leverage": eff_leverage,
        "metrics": metrics,
        "trades": trades,
    }
