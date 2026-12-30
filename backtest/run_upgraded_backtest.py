"""70/30 IS/OOS validation backtest of the 5 upgraded/gated BTC options strategies.

Reuses:
  - pure_algos.py: exact causal 1h EMA(200) + Supertrend(10,3) + ADX(14) regime filter
  - backtest/data_loader.py: real 0 DTE 1m ATM mark candles + parity/IV engine
  - backtest/engine.py: exact Delta Exchange India fee+GST, slippage, isolated margin & liquidation math
"""

from __future__ import annotations

import bisect
import csv
import json
import math
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from pure_algos import _compute_ema, _compute_supertrend, _compute_wilder_adx
from backtest.data_loader import DEFAULT_DATA_PATH, SECONDS_PER_YEAR, invert_straddle_iv, load_dataset
from backtest.engine import (
    CV,
    GST,
    LIQ_PENALTY_RATE,
    MAKER_RATE,
    MAKER_SLIP_SIDE,
    PREM_CAP,
    SIZE_BUFFER,
    TAKER_RATE,
    TAKER_SLIP_SIDE,
    leg_fee_gst,
    leg_slip_usd,
)

SCRATCH_DIR = "/Users/vaibhav/.gemini/antigravity/brain/5037c87d-0427-4403-beaf-21c385d4e859/scratch"
BTC_1H_PATH = os.path.join(SCRATCH_DIR, "btcusd_1h_2026.json")
WEEKLY_PATH = os.path.join(SCRATCH_DIR, "weekly_options_15m_2026.json")
OUT_CSV = os.path.join(ROOT, "results", "upgraded_strategies_report.csv")


def build_1h_regime_lookup(path: str = BTC_1H_PATH) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        bars = json.load(fh)
    bars.sort(key=lambda b: b["time"])
    ts_list = [int(b["time"]) for b in bars]
    H = [float(b["high"]) for b in bars]
    L = [float(b["low"]) for b in bars]
    C = [float(b["close"]) for b in bars]

    _, st_dir, _ = _compute_supertrend(H, L, C, atr_period=10, multiplier=3.0)
    ema200 = _compute_ema(C, period=200)
    adx14 = _compute_wilder_adx(H, L, C, period=14)

    def get_regime(entry_ts: int) -> Dict[str, Any]:
        # Strictly closed 1h bar prior to entry_ts (bar opens at t and closes at t+3600 <= entry_ts)
        idx = bisect.bisect_right(ts_list, int(entry_ts) - 3600) - 1
        if idx < 0:
            return {"trend": "NEUTRAL", "adx": 99.0, "close": 0.0, "ema200": None, "st_dir": None}
        c_val = C[idx]
        e_val = ema200[idx]
        d_val = st_dir[idx]
        a_val = adx14[idx]
        if e_val is None or d_val is None:
            trend = "NEUTRAL"
        elif c_val > e_val and d_val == 1:
            trend = "BULL"
        elif c_val < e_val and d_val == -1:
            trend = "BEAR"
        else:
            trend = "NEUTRAL"
        return {
            "trend": trend,
            "adx": float(a_val) if a_val is not None else 99.0,
            "close": c_val,
            "ema200": e_val,
            "st_dir": d_val,
        }

    return {"bars": len(bars), "get": get_regime}


def load_weekly_dataset(path: str = WEEKLY_PATH) -> List[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    raw.sort(key=lambda r: r["expiry_date"])

    prior_iv7: List[float] = []
    prior_iv5: List[float] = []
    out: List[Dict[str, Any]] = []

    for rec in raw:
        ts_list = rec["ts"]
        exp_ts = int(rec["expiry_ts"])
        k_atm = float(rec["strikes"]["atm"])

        # 7 DTE entry (bar 0)
        c7 = float(rec["legs"]["atm_c"]["open0"])
        p7 = float(rec["legs"]["atm_p"]["open0"])
        tau7 = max(1e-6, (exp_ts - int(ts_list[0])) / SECONDS_PER_YEAR)
        f7 = max(1.0, k_atm + c7 - p7)
        iv7 = invert_straddle_iv(f7, k_atm, tau7, c7 + p7, prev_iv=prior_iv7[-1] if prior_iv7 else 0.55)
        win7 = prior_iv7[-12:]
        iv_rank7 = 50.0 if not win7 else (sum(1 for v in win7 if v <= iv7) / float(len(win7)) * 100.0)
        prior_iv7.append(iv7)

        # 5 DTE entry index
        t5 = exp_ts - 5 * 86400
        idx5 = bisect.bisect_left(ts_list, t5)
        idx5 = min(max(0, idx5), len(ts_list) - 20)
        c5 = float(rec["legs"]["atm_c"]["closes"][idx5])
        p5 = float(rec["legs"]["atm_p"]["closes"][idx5])
        tau5 = max(1e-6, (exp_ts - int(ts_list[idx5])) / SECONDS_PER_YEAR)
        f5 = max(1.0, k_atm + c5 - p5)
        iv5 = invert_straddle_iv(f5, k_atm, tau5, c5 + p5, prev_iv=prior_iv5[-1] if prior_iv5 else 0.55)
        win5 = prior_iv5[-12:]
        iv_rank5 = 50.0 if not win5 else (sum(1 for v in win5 if v <= iv5) / float(len(win5)) * 100.0)
        prior_iv5.append(iv5)

        out.append(
            {
                "expiry_date": rec["expiry_date"],
                "expiry_ts": exp_ts,
                "spot_7d": float(rec["spot_7d"]),
                "spot_5d": float(rec["spot_5d"]),
                "strikes": rec["strikes"],
                "ts": ts_list,
                "legs": rec["legs"],
                "iv_rank_7d": iv_rank7,
                "iv_rank_5d": iv_rank5,
                "idx5": idx5,
            }
        )
    return out


def _compute_metrics(
    trades: List[Dict[str, Any]],
    period_returns: List[float],
    periods_per_year: float,
    start_capital: float,
    end_equity: float,
    max_dd_usd: float,
    max_dd_pct: float,
    skipped: int,
) -> Dict[str, Any]:
    n = len(trades)
    n_p = max(1, len(period_returns))
    wins = [t for t in trades if t["net_usd"] > 0.0]
    losses = [t for t in trades if t["net_usd"] <= 0.0]
    sum_win = sum(t["net_usd"] for t in wins)
    sum_loss = abs(sum(t["net_usd"] for t in losses))
    pf = 99.99 if (sum_win > 0.0 and sum_loss == 0.0) else ((sum_win / sum_loss) if sum_loss > 0.0 else 0.0)

    mean_r = sum(period_returns) / float(n_p)
    var_r = sum((r - mean_r) ** 2 for r in period_returns) / float(n_p)
    std_r = math.sqrt(var_r)
    sharpe = (mean_r / std_r) * math.sqrt(periods_per_year) if std_r > 1e-12 else 0.0

    ds_sq = sum((min(0.0, r)) ** 2 for r in period_returns) / float(n_p)
    ds_std = math.sqrt(ds_sq)
    sortino = (mean_r / ds_std) * math.sqrt(periods_per_year) if ds_std > 1e-12 else (99.99 if mean_r > 0.0 else 0.0)

    eq_ratio = max(1e-9, end_equity) / max(1e-9, start_capital)
    exp_v = periods_per_year / float(n_p)
    raw_cagr = (eq_ratio ** exp_v - 1.0) * 100.0 if eq_ratio < 1e4 else 99999.0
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
        "time_cnt": sum(1 for t in trades if t["exit_reason"] == "TIME"),
        "liq_cnt": sum(1 for t in trades if t["exit_reason"] == "LIQUIDATED"),
        "gross_usd": round(sum(t["gross_usd"] for t in trades), 4),
        "fee_gst_usd": round(sum(t["fee_gst_usd"] for t in trades), 4),
        "slip_usd": round(sum(t["slip_usd"] for t in trades), 4),
        "net_usd": round(sum(t["net_usd"] for t in trades), 4),
        "profit_factor": round(min(99.99, pf), 4),
        "sharpe": round(max(-99.0, min(99.0, sharpe)), 4),
        "sortino": round(max(-99.0, min(99.0, sortino)), 4),
        "calmar": round(calmar, 4),
        "max_dd_usd": round(max_dd_usd, 4),
        "max_dd_pct": round(max_dd_pct, 2),
        "cagr_pct": round(cagr_pct, 2),
        "avg_lots": round((sum(t["lots"] for t in trades) / float(n)) if n > 0 else 0.0, 2),
    }


def sim_periods(
    periods: List[Dict[str, Any]],
    periods_per_year: float,
    build_trade_fn,
    leverage: int,
    alloc_frac: float,
    tp_pct: Optional[float],
    sl_pct: Optional[float],
    start_capital: float = 1000.0,
) -> Dict[str, Any]:
    """Generic causal bar-by-bar simulator supporting both 0 DTE (1m) and Weekly (15m)."""
    equity = float(start_capital)
    peak_eq = equity
    max_dd_usd = 0.0
    max_dd_pct = 0.0
    period_rets: List[float] = []
    trades: List[Dict[str, Any]] = []
    skipped = 0

    for p in periods:
        eq_start = equity
        spec = build_trade_fn(p)
        if spec is None:
            period_rets.append(0.0)
            continue

        legs = spec["legs"]
        category = spec["category"]  # "debit" | "short_undefined"
        spot = float(spec["spot"])
        start_idx = int(spec["start_idx"])
        n_bars = len(legs[0]["closes"])
        eff_lev = 1 if category == "debit" else int(leverage)

        net_entry_signed = sum(l["side"] * l["entry_px"] for l in legs)
        if category == "debit" and net_entry_signed <= 1e-6:
            skipped += 1
            period_rets.append(0.0)
            continue
        if category != "debit" and net_entry_signed >= -1e-6:
            skipped += 1
            period_rets.append(0.0)
            continue

        if category == "debit":
            base_margin_lot = max(0.01, net_entry_signed * CV)
        else:
            short_legs = [l for l in legs if l["side"] == -1]
            base_margin_lot = len(short_legs) * (spot * CV / float(eff_lev)) + sum(l["entry_px"] * CV for l in short_legs)

        entry_fee_lot = sum(leg_fee_gst(spot, l["entry_px"], TAKER_RATE, PREM_CAP) for l in legs)
        req_per_lot = base_margin_lot * (1.0 + SIZE_BUFFER) + entry_fee_lot * 2.0

        budget = equity * alloc_frac
        lots = int(math.floor(budget / req_per_lot)) if req_per_lot > 0.0 else 0
        if lots < 1:
            skipped += 1
            period_rets.append(0.0)
            continue

        posted_margin = lots * base_margin_lot
        entry_fee_usd = entry_fee_lot * lots
        entry_slip_usd = sum(leg_slip_usd(l["entry_px"], TAKER_SLIP_SIDE) for l in legs) * lots
        short_notional_lot = sum(spot * CV for l in legs if l["side"] == -1)
        mm_base = max(0.50 * short_notional_lot / float(eff_lev), 0.0025 * short_notional_lot) * lots
        denom = abs(net_entry_signed) * CV * lots

        exit_idx = n_bars - 1
        exit_reason = "TIME"
        for i in range(start_idx, n_bars):
            unreal = sum(l["side"] * (l["closes"][i] - l["entry_px"]) for l in legs) * CV * lots
            if category != "debit":
                iso_eq = posted_margin + unreal - entry_fee_usd - entry_slip_usd
                if iso_eq <= mm_base:
                    exit_idx = i
                    exit_reason = "LIQUIDATED"
                    break
            if denom > 0.0:
                pnl_pct = (unreal / denom) * 100.0
                if tp_pct is not None and pnl_pct >= tp_pct:
                    exit_idx = i
                    exit_reason = "TP"
                    break
                if sl_pct is not None and pnl_pct <= -sl_pct:
                    exit_idx = i
                    exit_reason = "SL"
                    break

        exit_pxs = [l["closes"][exit_idx] for l in legs]
        gross_usd = sum(l["side"] * (exit_pxs[j] - l["entry_px"]) for j, l in enumerate(legs)) * CV * lots
        ex_rate = MAKER_RATE if exit_reason == "TP" else TAKER_RATE
        ex_slip = MAKER_SLIP_SIDE if exit_reason == "TP" else TAKER_SLIP_SIDE
        exit_fee_usd = sum(leg_fee_gst(spot, exit_pxs[j], ex_rate, PREM_CAP) for j in range(len(legs))) * lots
        exit_slip_usd = sum(leg_slip_usd(exit_pxs[j], ex_slip) for j in range(len(legs))) * lots
        fee_gst_usd = entry_fee_usd + exit_fee_usd
        slip_usd = entry_slip_usd + exit_slip_usd

        if exit_reason == "LIQUIDATED":
            raw_liq_fee = LIQ_PENALTY_RATE * short_notional_lot * lots * GST
            net_usd = max(-posted_margin, gross_usd - fee_gst_usd - slip_usd - raw_liq_fee)
        else:
            net_usd = gross_usd - fee_gst_usd - slip_usd

        equity = max(0.0, equity + net_usd)
        if equity > peak_eq:
            peak_eq = equity
        dd_usd = peak_eq - equity
        dd_pct = (dd_usd / peak_eq * 100.0) if peak_eq > 0.0 else 100.0
        max_dd_usd = max(max_dd_usd, dd_usd)
        max_dd_pct = max(max_dd_pct, dd_pct)
        period_rets.append((net_usd / eq_start) if eq_start > 1e-9 else 0.0)

        trades.append(
            {
                "lots": lots,
                "exit_reason": exit_reason,
                "gross_usd": gross_usd,
                "fee_gst_usd": fee_gst_usd,
                "slip_usd": slip_usd,
                "net_usd": net_usd,
            }
        )

    return _compute_metrics(trades, period_rets, periods_per_year, start_capital, equity, max_dd_usd, max_dd_pct, skipped)


def _exit_label(tp: Optional[float], sl: Optional[float], end_lbl: str) -> str:
    t_s = "No TP" if tp is None else f"TP {int(tp)}%"
    s_s = "No SL" if sl is None else f"SL {int(sl)}%"
    return f"{t_s} / {s_s} (or {end_lbl})"


def main() -> None:
    t0 = time.time()
    regime = build_1h_regime_lookup()
    get_reg = regime["get"]

    d0_all = load_dataset(DEFAULT_DATA_PATH, smile_k=0.05)
    for d in d0_all:
        d["regime"] = get_reg(d["ts"][0])

    wk_all = load_weekly_dataset(WEEKLY_PATH)
    for w in wk_all:
        w["regime_7d"] = get_reg(w["ts"][0])
        w["regime_5d"] = get_reg(w["ts"][w["idx5"]])

    split_d0 = int(round(len(d0_all) * 0.70))
    d0_is, d0_oos = d0_all[:split_d0], d0_all[split_d0:]

    split_wk = int(round(len(wk_all) * 0.70))
    wk_is, wk_oos = wk_all[:split_wk], wk_all[split_wk:]

    rows: List[Dict[str, Any]] = []

    def eval_cfg(
        group: str,
        name: str,
        dte: str,
        filter_lbl: str,
        exit_lbl: str,
        leverage: int,
        alloc: float,
        is_periods,
        oos_periods,
        ppy: float,
        builder,
        tp,
        sl,
        min_is: int,
        min_oos: int,
    ) -> None:
        m_is = sim_periods(is_periods, ppy, builder, leverage, alloc, tp, sl)
        m_oos = sim_periods(oos_periods, ppy, builder, leverage, alloc, tp, sl)
        if m_is["liq_cnt"] + m_oos["liq_cnt"] > 0:
            status = "REJECTED_LIQUIDATION"
        elif m_is["trades"] < min_is or m_oos["trades"] < min_oos:
            status = "REJECTED_LOW_SAMPLE"
        elif m_is["net_usd"] > 0.0 and m_oos["net_usd"] > 0.0 and m_is["max_dd_pct"] <= 25.0 and m_oos["max_dd_pct"] <= 25.0:
            status = "AUTOMATION_READY"
        else:
            status = "FAILED_IS_OOS"

        rows.append(
            {
                "group": group,
                "status": status,
                "strategy": name,
                "dte": dte,
                "filter": filter_lbl,
                "exit_rule": exit_lbl,
                "leverage": f"{leverage}x",
                "alloc_pct": int(round(alloc * 100)),
                "is_trades": m_is["trades"],
                "is_wr_pct": m_is["win_rate_pct"],
                "is_liq": m_is["liq_cnt"],
                "is_gross": m_is["gross_usd"],
                "is_fees": m_is["fee_gst_usd"],
                "is_net": m_is["net_usd"],
                "is_pf": m_is["profit_factor"],
                "is_sharpe": m_is["sharpe"],
                "is_dd_pct": m_is["max_dd_pct"],
                "is_cagr_pct": m_is["cagr_pct"],
                "oos_trades": m_oos["trades"],
                "oos_wr_pct": m_oos["win_rate_pct"],
                "oos_liq": m_oos["liq_cnt"],
                "oos_gross": m_oos["gross_usd"],
                "oos_fees": m_oos["fee_gst_usd"],
                "oos_net": m_oos["net_usd"],
                "oos_pf": m_oos["profit_factor"],
                "oos_sharpe": m_oos["sharpe"],
                "oos_sortino": m_oos["sortino"],
                "oos_calmar": m_oos["calmar"],
                "oos_dd_pct": m_oos["max_dd_pct"],
                "oos_cagr_pct": m_oos["cagr_pct"],
            }
        )

    # Helper builders for 0 DTE & Weekly
    def _d0_leg(d, side: int, opt: str, off: float = 0.0):
        if off == 0.0:
            if opt == "C":
                return {"side": side, "entry_px": d["c_atm_entry"], "closes": d["c_atm"]}
            return {"side": side, "entry_px": d["p_atm_entry"], "closes": d["p_atm"]}
        src = d["otm_calls"][off] if opt == "C" else d["otm_puts"][off]
        return {"side": side, "entry_px": src["entry_px"], "closes": src["closes"]}

    def _wk_leg(w, side: int, key: str, idx: int):
        lg = w["legs"][key]
        ep = lg["open0"] if idx == 0 else lg["closes"][idx]
        return {"side": side, "entry_px": ep, "closes": lg["closes"]}

    # ============================================================
    # STRAT 1: Regime-Gated Short Call (BEAR) / Short Put (BULL)
    # ============================================================
    for iv_mode in ("All", "IVR>=50"):
        for tp, sl in ((40.0, 30.0), (50.0, 50.0), (60.0, 75.0)):
            for lev in (1, 5, 10, 25):
                def _b_s1_d0(d, ivm=iv_mode):
                    if ivm == "IVR>=50" and d["iv_rank"] < 50.0:
                        return None
                    tr = d["regime"]["trend"]
                    if tr == "BEAR":
                        return {"category": "short_undefined", "spot": d["spot_entry"], "start_idx": 0, "legs": [_d0_leg(d, -1, "C")]}
                    if tr == "BULL":
                        return {"category": "short_undefined", "spot": d["spot_entry"], "start_idx": 0, "legs": [_d0_leg(d, -1, "P")]}
                    return None
                eval_cfg("1_REGIME_SHORT_OPT", "regime_short_call_put", "0 DTE", f"ST+EMA200 + {iv_mode}", _exit_label(tp, sl, "13:30"), lev, 0.25, d0_is, d0_oos, 365.0, _b_s1_d0, tp, sl, 20, 10)

                def _b_s1_wk(w, ivm=iv_mode):
                    if ivm == "IVR>=50" and w["iv_rank_7d"] < 50.0:
                        return None
                    tr = w["regime_7d"]["trend"]
                    if tr == "BEAR":
                        return {"category": "short_undefined", "spot": w["spot_7d"], "start_idx": 0, "legs": [_wk_leg(w, -1, "atm_c", 0)]}
                    if tr == "BULL":
                        return {"category": "short_undefined", "spot": w["spot_7d"], "start_idx": 0, "legs": [_wk_leg(w, -1, "atm_p", 0)]}
                    return None
                eval_cfg("1_REGIME_SHORT_OPT", "regime_short_call_put", "Weekly 7D", f"ST+EMA200 + {iv_mode}", _exit_label(tp, sl, "E-2h"), lev, 0.25, wk_is, wk_oos, 52.0, _b_s1_wk, tp, sl, 10, 5)

    # ============================================================
    # STRAT 2: Low-IV Breakout Long Strangle (1x, 3% / 5% risk)
    # ============================================================
    for iv_mode in ("IVR<=50", "All"):
        for tp, sl in ((100.0, 50.0), (150.0, None), (None, None)):
            for alloc in (0.03, 0.05):
                def _b_s2_d0(d, ivm=iv_mode):
                    if ivm == "IVR<=50" and d["iv_rank"] > 50.0:
                        return None
                    return {"category": "debit", "spot": d["spot_entry"], "start_idx": 0, "legs": [_d0_leg(d, +1, "C", 0.015), _d0_leg(d, +1, "P", -0.015)]}
                eval_cfg("2_LONG_STRANGLE", "long_strangle_1.5pct", "0 DTE", iv_mode, _exit_label(tp, sl, "13:30"), 1, alloc, d0_is, d0_oos, 365.0, _b_s2_d0, tp, sl, 20, 10)

                for wing in (3, 5):
                    ck, pk = f"c{wing}", f"p{wing}"
                    def _b_s2_wk(w, ivm=iv_mode, c_key=ck, p_key=pk):
                        if ivm == "IVR<=50" and w["iv_rank_7d"] > 50.0:
                            return None
                        return {"category": "debit", "spot": w["spot_7d"], "start_idx": 0, "legs": [_wk_leg(w, +1, c_key, 0), _wk_leg(w, +1, p_key, 0)]}
                    eval_cfg("2_LONG_STRANGLE", f"long_strangle_{wing}pct", "Weekly 7D", iv_mode, _exit_label(tp, sl, "E-2h"), 1, alloc, wk_is, wk_oos, 52.0, _b_s2_wk, tp, sl, 10, 5)

    # ============================================================
    # STRAT 3: Trend-Gated Long Call (BULL regime, 1x, 3% / 5% risk)
    # ============================================================
    for iv_mode in ("IVR<=50", "All"):
        for tp, sl in ((80.0, 40.0), (150.0, 50.0), (None, None)):
            for alloc in (0.03, 0.05):
                def _b_s3_d0(d, ivm=iv_mode):
                    if d["regime"]["trend"] != "BULL":
                        return None
                    if ivm == "IVR<=50" and d["iv_rank"] > 50.0:
                        return None
                    return {"category": "debit", "spot": d["spot_entry"], "start_idx": 0, "legs": [_d0_leg(d, +1, "C")]}
                eval_cfg("3_TREND_LONG_CALL", "trend_long_call", "0 DTE", f"BULL + {iv_mode}", _exit_label(tp, sl, "13:30"), 1, alloc, d0_is, d0_oos, 365.0, _b_s3_d0, tp, sl, 20, 10)

                def _b_s3_wk(w, ivm=iv_mode):
                    if w["regime_7d"]["trend"] != "BULL":
                        return None
                    if ivm == "IVR<=50" and w["iv_rank_7d"] > 50.0:
                        return None
                    return {"category": "debit", "spot": w["spot_7d"], "start_idx": 0, "legs": [_wk_leg(w, +1, "atm_c", 0)]}
                eval_cfg("3_TREND_LONG_CALL", "trend_long_call", "Weekly 7D", f"BULL + {iv_mode}", _exit_label(tp, sl, "E-2h"), 1, alloc, wk_is, wk_oos, 52.0, _b_s3_wk, tp, sl, 10, 5)

    # ============================================================
    # STRAT 4: Trend-Gated Long Put (BEAR regime, 1x, 3% / 5% risk)
    # ============================================================
    for iv_mode in ("IVR<=50", "All"):
        for tp, sl in ((80.0, 40.0), (150.0, 50.0), (None, None)):
            for alloc in (0.03, 0.05):
                def _b_s4_d0(d, ivm=iv_mode):
                    if d["regime"]["trend"] != "BEAR":
                        return None
                    if ivm == "IVR<=50" and d["iv_rank"] > 50.0:
                        return None
                    return {"category": "debit", "spot": d["spot_entry"], "start_idx": 0, "legs": [_d0_leg(d, +1, "P")]}
                eval_cfg("4_TREND_LONG_PUT", "trend_long_put", "0 DTE", f"BEAR + {iv_mode}", _exit_label(tp, sl, "13:30"), 1, alloc, d0_is, d0_oos, 365.0, _b_s4_d0, tp, sl, 20, 10)

                def _b_s4_wk(w, ivm=iv_mode):
                    if w["regime_7d"]["trend"] != "BEAR":
                        return None
                    if ivm == "IVR<=50" and w["iv_rank_7d"] > 50.0:
                        return None
                    return {"category": "debit", "spot": w["spot_7d"], "start_idx": 0, "legs": [_wk_leg(w, +1, "atm_p", 0)]}
                eval_cfg("4_TREND_LONG_PUT", "trend_long_put", "Weekly 7D", f"BEAR + {iv_mode}", _exit_label(tp, sl, "E-2h"), 1, alloc, wk_is, wk_oos, 52.0, _b_s4_wk, tp, sl, 10, 5)

    # ============================================================
    # STRAT 5: High-IV Weekly Short Strangle (Real 15m ±3% / ±5% marks)
    # ============================================================
    for flt in ("All", "IVR>=50", "ADX<25"):
        for tp, sl in ((40.0, 30.0), (50.0, 50.0), (60.0, 100.0), (None, None)):
            for lev in (1, 5, 10, 25):
                # 0 DTE baseline
                def _b_s5_d0(d, fm=flt):
                    if fm == "IVR>=50" and d["iv_rank"] < 50.0:
                        return None
                    if fm == "ADX<25" and d["regime"]["adx"] >= 25.0:
                        return None
                    return {"category": "short_undefined", "spot": d["spot_entry"], "start_idx": 0, "legs": [_d0_leg(d, -1, "C", 0.015), _d0_leg(d, -1, "P", -0.015)]}
                eval_cfg("5_WEEKLY_SHORT_STRANGLE", "short_strangle_1.5pct", "0 DTE", flt, _exit_label(tp, sl, "13:30"), lev, 0.25, d0_is, d0_oos, 365.0, _b_s5_d0, tp, sl, 20, 10)

                for wing in (3, 5):
                    ck, pk = f"c{wing}", f"p{wing}"
                    def _b_s5_wk7(w, fm=flt, c_key=ck, p_key=pk):
                        if fm == "IVR>=50" and w["iv_rank_7d"] < 50.0:
                            return None
                        if fm == "ADX<25" and w["regime_7d"]["adx"] >= 25.0:
                            return None
                        return {"category": "short_undefined", "spot": w["spot_7d"], "start_idx": 0, "legs": [_wk_leg(w, -1, c_key, 0), _wk_leg(w, -1, p_key, 0)]}
                    eval_cfg("5_WEEKLY_SHORT_STRANGLE", f"short_strangle_{wing}pct", "Weekly 7D", flt, _exit_label(tp, sl, "E-2h"), lev, 0.25, wk_is, wk_oos, 52.0, _b_s5_wk7, tp, sl, 10, 5)

                    def _b_s5_wk5(w, fm=flt, c_key=ck, p_key=pk):
                        if fm == "IVR>=50" and w["iv_rank_5d"] < 50.0:
                            return None
                        if fm == "ADX<25" and w["regime_5d"]["adx"] >= 25.0:
                            return None
                        i5 = w["idx5"]
                        return {"category": "short_undefined", "spot": w["spot_5d"], "start_idx": i5, "legs": [_wk_leg(w, -1, c_key, i5), _wk_leg(w, -1, p_key, i5)]}
                    eval_cfg("5_WEEKLY_SHORT_STRANGLE", f"short_strangle_{wing}pct", "Weekly 5D", flt, _exit_label(tp, sl, "E-2h"), lev, 0.25, wk_is, wk_oos, 52.0, _b_s5_wk5, tp, sl, 10, 5)

    # Validate zero NaN/Inf
    for r in rows:
        for k, v in r.items():
            if isinstance(v, (int, float)) and not math.isfinite(v):
                raise ValueError(f"Non-finite {k}={v} in {r}")

    status_ord = {"AUTOMATION_READY": 0, "FAILED_IS_OOS": 1, "REJECTED_LOW_SAMPLE": 2, "REJECTED_LIQUIDATION": 3}
    rows.sort(
        key=lambda r: (
            status_ord[r["status"]],
            -min(r["is_pf"], r["oos_pf"]),
            -(r["oos_sharpe"] + r["is_sharpe"]) * 0.5,
            -r["oos_net"],
        )
    )

    os.makedirs(os.path.dirname(OUT_CSV), exist_ok=True)
    with open(OUT_CSV, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    counts = {s: sum(1 for r in rows if r["status"] == s) for s in status_ord}
    print(
        f"UPGRADED_RUN_OK elapsed={time.time()-t0:.2f}s btc_1h={regime['bars']} "
        f"d0={len(d0_is)}/{len(d0_oos)} wk={len(wk_is)}/{len(wk_oos)} total={len(rows)} counts={counts}"
    )
    print(f"CSV={OUT_CSV}")
    print("\n=== BEST CONFIG PER STRATEGY GROUP ===")
    for grp in (
        "1_REGIME_SHORT_OPT",
        "2_LONG_STRANGLE",
        "3_TREND_LONG_CALL",
        "4_TREND_LONG_PUT",
        "5_WEEKLY_SHORT_STRANGLE",
    ):
        g_rows = [r for r in rows if r["group"] == grp]
        ready = [r for r in g_rows if r["status"] == "AUTOMATION_READY"]
        pick = ready[0] if ready else g_rows[0]
        print(
            f"[{grp}] ({len(ready)} ready / {len(g_rows)}) -> {pick['status']} | "
            f"{pick['strategy']} | {pick['dte']} | {pick['filter']} | {pick['exit_rule']} | "
            f"lev={pick['leverage']} alloc={pick['alloc_pct']}% | "
            f"IS(N={pick['is_trades']},PF={pick['is_pf']},Net=${pick['is_net']},DD={pick['is_dd_pct']}%,Sh={pick['is_sharpe']}) | "
            f"OOS(N={pick['oos_trades']},WR={pick['oos_wr_pct']}%,PF={pick['oos_pf']},Net=${pick['oos_net']},DD={pick['oos_dd_pct']}%,Sh={pick['oos_sharpe']},So={pick['oos_sortino']},Cal={pick['oos_calmar']},CAGR={pick['oos_cagr_pct']}%,Liq={pick['oos_liq']})"
        )

    ready_all = [r for r in rows if r["status"] == "AUTOMATION_READY"]
    if ready_all:
        print(f"\n=== TOP 10 AUTOMATION_READY ({len(ready_all)} total) ===")
        for r in ready_all[:10]:
            print(
                f"  {r['group']:23s} | {r['strategy']:21s} | {r['dte']:9s} | {r['filter']:18s} | {r['exit_rule']:24s} | "
                f"{r['leverage']:>3s} {r['alloc_pct']:>2d}% | IS PF={r['is_pf']:>5} Net=${r['is_net']:>7} DD={r['is_dd_pct']:>5}% | "
                f"OOS PF={r['oos_pf']:>5} Net=${r['oos_net']:>7} DD={r['oos_dd_pct']:>5}% Sh={r['oos_sharpe']:>5} CAGR={r['oos_cagr_pct']:>6}%"
            )


if __name__ == "__main__":
    main()
