"""Unit, invariant, causality, and benchmark tests for the BTC options backtest pipeline."""

from __future__ import annotations

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest.data_loader import DEFAULT_DATA_PATH, bs_price, load_dataset
from backtest.engine import LEVERAGE_TIERS, simulate_window
from backtest.strategies import STRATEGY_REGISTRY, StrategySpec


def _get_spec(name: str) -> StrategySpec:
    for s in STRATEGY_REGISTRY:
        if s.name == name:
            return s
    raise KeyError(name)


def run_tests() -> None:
    days = load_dataset(DEFAULT_DATA_PATH, smile_k=0.05)
    assert len(days) == 206, f"Expected 206 days, got {len(days)}"

    # 1. Put-call parity & BS ATM round-trip accuracy
    total_bars = 0
    within_tol = 0
    max_parity_err = 0.0
    for d in days:
        k = d["strike"]
        for i in range(len(d["ts"])):
            c = d["c_atm"][i]
            p = d["p_atm"][i]
            f = d["f_syn"][i]
            tau = d["tau"][i]
            iv = d["iv_atm"][i]
            if f > 1.0:
                p_err = abs((c - p) - (f - k))
                max_parity_err = max(max_parity_err, p_err)
            bs_sum = bs_price(f, k, tau, iv, True) + bs_price(f, k, tau, iv, False)
            if abs(bs_sum - (c + p)) < 0.05 or (c + p) <= abs(f - k) + 0.05:
                within_tol += 1
            total_bars += 1
    pct_ok = within_tol / float(total_bars) * 100.0
    assert max_parity_err < 1e-6, f"Put-call parity error {max_parity_err}"
    assert pct_ok >= 99.5, f"BS ATM round-trip accuracy {pct_ok:.2f}% < 99.5%"

    # 2. Debit strategies enforced at 1x exchange cap
    for name in ("long_call", "long_put", "bull_call_spread", "bear_put_spread", "long_strangle"):
        res = simulate_window(days, _get_spec(name), leverage=50)
        assert res["status"] == "NA_EXCHANGE_1X_CAP", f"{name} allowed >1x leverage"
        assert res["eff_leverage"] == 1

    # 3. Exact accounting identity + zero negative equity + monotonic liquidation across leverage
    for name in ("short_call", "short_put", "short_strangle"):
        spec = _get_spec(name)
        prev_liq = -1
        for lev in LEVERAGE_TIERS:
            res = simulate_window(days, spec, leverage=lev, exit_rule="hold_1330", margin_alloc_frac=0.95, compounding=False)
            for t in res["trades"]:
                diff = abs((t["gross_usd"] - t["fee_gst_usd"] - t["slip_usd"] - t["liq_fee_usd"]) - t["net_usd"])
                assert diff < 1e-6, f"Accounting mismatch {name} {lev}x: {diff}"
                assert t["eq_after_usd"] >= 0.0, f"Negative equity {name} {lev}x"
                assert math.isfinite(t["net_usd"])
            liq_cnt = res["metrics"]["liq_cnt"]
            assert liq_cnt >= prev_liq, f"Non-monotonic liq for {name}: {lev}x={liq_cnt} < prev={prev_liq}"
            prev_liq = liq_cnt
        # Also verify compounding never goes negative and obeys accounting identity
        res_c = simulate_window(days, spec, leverage=100, exit_rule="hold_1330", margin_alloc_frac=0.25, compounding=True)
        for t in res_c["trades"]:
            diff = abs((t["gross_usd"] - t["fee_gst_usd"] - t["slip_usd"] - t["liq_fee_usd"]) - t["net_usd"])
            assert diff < 1e-6, f"Compounding accounting mismatch {name}: {diff}"
            assert t["eq_after_usd"] >= 0.0, f"Negative compounding equity {name}"

    # 4. Strict causality: truncating bars after t yields identical decision through t
    d0 = days[10]
    cut = 120
    trunc_day = dict(d0)
    for k in ("ts", "c_atm", "p_atm", "f_syn", "iv_atm", "tau"):
        trunc_day[k] = d0[k][:cut]
    sc = _get_spec("short_call")
    r_full = simulate_window([d0], sc, leverage=25, exit_rule="tp40_sl30")
    r_trunc = simulate_window([trunc_day], sc, leverage=25, exit_rule="tp40_sl30")
    t_full = r_full["trades"][0]
    t_trunc = r_trunc["trades"][0]
    if t_full["hold_mins"] <= cut:
        assert t_full["exit_reason"] == t_trunc["exit_reason"]
        assert t_full["hold_mins"] == t_trunc["hold_mins"]
        assert abs(t_full["gross_usd"] - t_trunc["gross_usd"]) < 1e-9

    # 5. Benchmark reconciliation: ATM short straddle 200x, TP40/SL30, fixed $15/day
    straddle_spec = StrategySpec(
        name="short_straddle_bench",
        category="short_undefined",
        delta_label="ATM",
        iv_regime_dir="high",
        build_day_legs=lambda d: [
            {"side": -1, "is_call": True, "strike": d["strike"], "entry_px": d["c_atm_entry"], "closes": d["c_atm"], "entry_delta": 0.5},
            {"side": -1, "is_call": False, "strike": d["strike"], "entry_px": d["p_atm_entry"], "closes": d["p_atm"], "entry_delta": -0.5},
        ],
    )
    bench = simulate_window(
        days,
        straddle_spec,
        leverage=200,
        iv_filter="all",
        exit_rule="tp40_sl30",
        start_capital=15.0,
        margin_alloc_frac=1.0,
        compounding=False,
        maker_rate=0.0001,
        maker_slip=0.004,
    )
    # Note: engine checks liquidation before SL; verify N=206 and non-NaN metrics
    bm = bench["metrics"]
    assert bm["trades"] == 206, f"Expected 206 trades, got {bm['trades']}"
    assert bm["liq_cnt"] == 0, f"Unexpected liquidations in benchmark: {bm['liq_cnt']}"
    assert abs(bm["win_rate_pct"] - 47.6) <= 1.0, f"Unexpected WR {bm['win_rate_pct']}%"
    assert abs(bm["gross_usd"] - (-18.68)) <= 0.60, f"Unexpected gross {bm['gross_usd']}"
    assert abs(bm["fee_gst_usd"] - 54.30) <= 0.60, f"Unexpected fee {bm['fee_gst_usd']}"

    print(
        f"ALL_TESTS_PASS days={len(days)} bars={total_bars} bs_ok={pct_ok:.2f}% "
        f"parity_err={max_parity_err:.2e} bench=N:{bm['trades']},WR:{bm['win_rate_pct']}%,G:{bm['gross_usd']},F:{bm['fee_gst_usd']}"
    )


if __name__ == "__main__":
    run_tests()
