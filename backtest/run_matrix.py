"""CLI matrix runner: 10 strategies x 2 IV filters x 2 exit rules x 7 leverage tiers."""

from __future__ import annotations

import argparse
import csv
import math
import os
import sys
import time
from typing import Any, Dict, List

if __package__ is None or __package__ == "":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest.data_loader import DEFAULT_DATA_PATH, load_dataset
from backtest.engine import LEVERAGE_TIERS, simulate_window
from backtest.strategies import STRATEGY_REGISTRY

DEFAULT_OUT_CSV = "/Users/vaibhav/.gemini/antigravity/scratch/delta-harmonic-terminal/results/btc_options_report.csv"


def _pct_ranks(values: List[float]) -> List[float]:
    n = len(values)
    if n <= 1:
        return [1.0] * n
    order = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg_rank = 0.5 * (i + j) / float(n - 1)
        for k in range(i, j + 1):
            ranks[order[k]] = avg_rank
        i = j + 1
    return ranks


def _finite(val: Any) -> bool:
    if isinstance(val, (int, float)):
        return math.isfinite(val)
    return True


def run_grid(
    data_path: str = DEFAULT_DATA_PATH,
    out_csv: str = DEFAULT_OUT_CSV,
    start_capital: float = 1000.0,
    margin_alloc_frac: float = 0.25,
    smile_k: float = 0.05,
) -> Dict[str, Any]:
    t0 = time.time()
    days = load_dataset(data_path, smile_k=smile_k)
    split_idx = int(round(len(days) * 0.70))
    is_days = days[:split_idx]
    oos_days = days[split_idx:]

    rows: List[Dict[str, Any]] = []
    iv_filters = ("all", "iv_regime")
    exit_rules = ("tp40_sl30", "hold_1330")

    for spec in STRATEGY_REGISTRY:
        for iv_filter in iv_filters:
            for exit_rule in exit_rules:
                for lev in LEVERAGE_TIERS:
                    res_is = simulate_window(
                        is_days,
                        spec,
                        lev,
                        iv_filter=iv_filter,
                        exit_rule=exit_rule,
                        start_capital=start_capital,
                        margin_alloc_frac=margin_alloc_frac,
                        compounding=True,
                    )
                    res_oos = simulate_window(
                        oos_days,
                        spec,
                        lev,
                        iv_filter=iv_filter,
                        exit_rule=exit_rule,
                        start_capital=start_capital,
                        margin_alloc_frac=margin_alloc_frac,
                        compounding=True,
                    )
                    m_is = res_is["metrics"]
                    m_oos = res_oos["metrics"]

                    if res_is["status"] == "NA_EXCHANGE_1X_CAP":
                        status = "NA_EXCHANGE_1X_CAP"
                    elif (m_is["liq_cnt"] + m_oos["liq_cnt"]) > 0:
                        status = "REJECTED_LIQUIDATION"
                    elif m_is["trades"] < 20 or m_oos["trades"] < 10:
                        status = "REJECTED_LOW_SAMPLE"
                    else:
                        status = "ELIGIBLE"

                    stop_tp_label = "40% TP / 30% SL" if exit_rule == "tp40_sl30" else "Hold to 13:30 IST (No TP/SL)"
                    iv_label = "All Days" if iv_filter == "all" else (
                        "IV Rank >= 50" if spec.iv_regime_dir == "high" else "IV Rank <= 50"
                    )

                    rows.append(
                        {
                            "rank": "",
                            "status": status,
                            "composite_oos_score": 0.0,
                            "strategy": spec.name,
                            "category": spec.category,
                            "dte": spec.dte_label,
                            "delta": spec.delta_label,
                            "leverage": f"{lev}x",
                            "eff_leverage": f"{res_oos['eff_leverage']}x",
                            "iv_filter": iv_label,
                            "exit_rule": stop_tp_label,
                            "is_trades": m_is["trades"],
                            "is_win_rate_pct": m_is["win_rate_pct"],
                            "is_liq_cnt": m_is["liq_cnt"],
                            "is_gross_usd": m_is["gross_usd"],
                            "is_fee_gst_usd": m_is["fee_gst_usd"],
                            "is_slip_usd": m_is["slip_usd"],
                            "is_net_usd": m_is["net_usd"],
                            "is_pf": m_is["profit_factor"],
                            "is_sharpe": m_is["sharpe"],
                            "is_sortino": m_is["sortino"],
                            "is_calmar": m_is["calmar"],
                            "is_max_dd_pct": m_is["max_dd_pct"],
                            "is_cagr_pct": m_is["cagr_pct"],
                            "oos_trades": m_oos["trades"],
                            "oos_skipped": m_oos["skipped"],
                            "oos_winners": m_oos["winners"],
                            "oos_losers": m_oos["losers"],
                            "oos_win_rate_pct": m_oos["win_rate_pct"],
                            "oos_tp_cnt": m_oos["tp_cnt"],
                            "oos_sl_cnt": m_oos["sl_cnt"],
                            "oos_time_cnt": m_oos["time_cnt"],
                            "oos_liq_cnt": m_oos["liq_cnt"],
                            "oos_avg_lots": m_oos["avg_lots"],
                            "oos_gross_usd": m_oos["gross_usd"],
                            "oos_fee_gst_usd": m_oos["fee_gst_usd"],
                            "oos_slip_usd": m_oos["slip_usd"],
                            "oos_liq_fee_usd": m_oos["liq_fee_usd"],
                            "oos_net_usd": m_oos["net_usd"],
                            "oos_pf": m_oos["profit_factor"],
                            "oos_sharpe": m_oos["sharpe"],
                            "oos_sortino": m_oos["sortino"],
                            "oos_calmar": m_oos["calmar"],
                            "oos_max_dd_usd": m_oos["max_dd_usd"],
                            "oos_max_dd_pct": m_oos["max_dd_pct"],
                            "oos_cagr_pct": m_oos["cagr_pct"],
                        }
                    )

    eligible = [r for r in rows if r["status"] == "ELIGIBLE"]
    if eligible:
        r_pf = _pct_ranks([r["oos_pf"] for r in eligible])
        r_sh = _pct_ranks([r["oos_sharpe"] for r in eligible])
        r_so = _pct_ranks([r["oos_sortino"] for r in eligible])
        r_ca = _pct_ranks([r["oos_calmar"] for r in eligible])
        r_dd = _pct_ranks([-r["oos_max_dd_pct"] for r in eligible])
        r_cg = _pct_ranks([r["oos_cagr_pct"] for r in eligible])

        for i, r in enumerate(eligible):
            score = 100.0 * (
                0.20 * r_pf[i]
                + 0.20 * (0.5 * r_sh[i] + 0.5 * r_so[i])
                + 0.20 * r_ca[i]
                + 0.20 * r_dd[i]
                + 0.20 * r_cg[i]
            )
            r["composite_oos_score"] = round(score, 2)

        eligible.sort(
            key=lambda r: (
                1 if r["oos_net_usd"] > 0.0 else 0,
                r["composite_oos_score"],
                r["oos_calmar"],
                r["oos_pf"],
            ),
            reverse=True,
        )
        for idx, r in enumerate(eligible, 1):
            r["rank"] = idx

    status_order = {
        "ELIGIBLE": 0,
        "REJECTED_LIQUIDATION": 1,
        "REJECTED_LOW_SAMPLE": 2,
        "NA_EXCHANGE_1X_CAP": 3,
    }
    others = [r for r in rows if r["status"] != "ELIGIBLE"]
    others.sort(key=lambda r: (status_order[r["status"]], r["strategy"], int(r["leverage"][:-1])))
    ordered = eligible + others

    # Verify no NaN / Inf values before saving
    for r in ordered:
        for k, v in r.items():
            if not _finite(v):
                raise ValueError(f"Non-finite value in {r['strategy']} {r['leverage']} {k}={v}")

    os.makedirs(os.path.dirname(os.path.abspath(out_csv)), exist_ok=True)
    fieldnames = list(ordered[0].keys())
    with open(out_csv, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(ordered)

    elapsed = time.time() - t0
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in status_order}
    winner = eligible[0] if eligible else None
    summary = {
        "elapsed_s": round(elapsed, 2),
        "is_range": f"{is_days[0]['date']}..{is_days[-1]['date']} ({len(is_days)}d)",
        "oos_range": f"{oos_days[0]['date']}..{oos_days[-1]['date']} ({len(oos_days)}d)",
        "total": len(rows),
        "counts": counts,
        "winner": winner,
        "out_csv": out_csv,
    }
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="BTC 0 DTE options matrix backtest")
    parser.add_argument("--data", default=DEFAULT_DATA_PATH)
    parser.add_argument("--out", default=DEFAULT_OUT_CSV)
    parser.add_argument("--capital", type=float, default=1000.0)
    parser.add_argument("--alloc", type=float, default=0.25)
    parser.add_argument("--smile-k", type=float, default=0.05)
    args = parser.parse_args()

    s = run_grid(
        data_path=args.data,
        out_csv=args.out,
        start_capital=args.capital,
        margin_alloc_frac=args.alloc,
        smile_k=args.smile_k,
    )
    w = s["winner"]
    print(f"RUN_OK elapsed={s['elapsed_s']}s total={s['total']} counts={s['counts']}")
    print(f"SPLIT IS={s['is_range']} OOS={s['oos_range']}")
    if w:
        print(
            f"WINNER #{w['rank']}: {w['strategy']} | {w['dte']} | {w['delta']} | "
            f"lev={w['leverage']} (eff {w['eff_leverage']}) | {w['iv_filter']} | {w['exit_rule']} | score={w['composite_oos_score']}"
        )
        print(
            f"OOS_METRICS: PF={w['oos_pf']} | Sharpe/Sortino={w['oos_sharpe']}/{w['oos_sortino']} | "
            f"Calmar={w['oos_calmar']} | MaxDD={w['oos_max_dd_pct']}% (${w['oos_max_dd_usd']}) | "
            f"CAGR={w['oos_cagr_pct']}% | Net=${w['oos_net_usd']} | Trades={w['oos_trades']} (WR {w['oos_win_rate_pct']}%) | Liq={w['oos_liq_cnt']}"
        )
        print(
            f"IS_REF: Net=${w['is_net_usd']} PF={w['is_pf']} DD={w['is_max_dd_pct']}% Trades={w['is_trades']} Liq={w['is_liq_cnt']}"
        )
    else:
        print("WINNER: NONE (0 eligible configs)")
    print(f"CSV={s['out_csv']}")


if __name__ == "__main__":
    main()
