"""Unit & lifecycle tests for PureAlgosManager (isolated from F4 options_strategy.py)."""

from __future__ import annotations

import datetime
import json
import os
import tempfile
import time

from pure_algos import SYSTEM_PRESETS, PureAlgosManager


def _make_fake_env(dte_hours: float = 100.0, bear: bool = True, high_iv: bool = True):
    now = time.time()
    exp_dt = datetime.datetime.fromtimestamp(now + dte_hours * 3600.0, tz=datetime.timezone.utc)
    settlement = exp_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    spot = 50000.0
    # High IV straddle (~$4800 @ 100h -> ~68% IV, > trailing seed median) vs low IV (~$900 -> ~13% IV)
    atm_prem = 2400.0 if high_iv else 450.0
    quotes = {
        "C-BTC-50000-WK": {"best_bid": atm_prem - 5, "best_ask": atm_prem + 5, "mark_price": atm_prem, "spot_price": spot},
        "P-BTC-50000-WK": {"best_bid": atm_prem - 5, "best_ask": atm_prem + 5, "mark_price": atm_prem, "spot_price": spot},
        "C-BTC-51500-WK": {"best_bid": 900.0, "best_ask": 910.0, "mark_price": 905.0, "spot_price": spot},
        "P-BTC-48500-WK": {"best_bid": 890.0, "best_ask": 900.0, "mark_price": 895.0, "spot_price": spot},
        "C-BTC-52500-WK": {"best_bid": 495.0, "best_ask": 505.0, "mark_price": 500.0, "spot_price": spot},
        "P-BTC-47500-WK": {"best_bid": 495.0, "best_ask": 505.0, "mark_price": 500.0, "spot_price": spot},
    }
    orders = []
    lev_calls = []

    def make_leg(sym, k):
        q = quotes[sym]
        return {
            "symbol": sym,
            "strike": k,
            "contract_value": 0.001,
            "bid": q["best_bid"],
            "ask": q["best_ask"],
            "mark": q["mark_price"],
            "close": q["mark_price"],
            "greeks": {},
        }

    def get_chain(_u):
        return {
            "success": True,
            "spot_price": spot,
            "atm_strike": 50000.0,
            "selected_expiry": {
                "settlement_time": settlement,
                "label": f"WEEKLY · {exp_dt.strftime('%d %b %H:%M IST')}",
                "dte_hours": dte_hours,
                "bucket": "weekly",
            },
            "strikes": [
                {"strike": 47500.0, "call": None, "put": make_leg("P-BTC-47500-WK", 47500.0)},
                {"strike": 48500.0, "call": None, "put": make_leg("P-BTC-48500-WK", 48500.0)},
                {"strike": 50000.0, "call": make_leg("C-BTC-50000-WK", 50000.0), "put": make_leg("P-BTC-50000-WK", 50000.0)},
                {"strike": 51500.0, "call": make_leg("C-BTC-51500-WK", 51500.0), "put": None},
                {"strike": 52500.0, "call": make_leg("C-BTC-52500-WK", 52500.0), "put": None},
            ],
        }

    # Build monotonic 260 1h bars for deterministic EMA200 + Supertrend direction
    candles = []
    base = 65000.0 if bear else 35000.0
    step = -60.0 if bear else 60.0
    for i in range(260):
        c_open = base + i * step
        c_close = c_open + step * 0.8
        candles.append({
            "time": int(now - (260 - i) * 3600),
            "open": c_open,
            "high": max(c_open, c_close) + 120.0,
            "low": min(c_open, c_close) - 120.0,
            "close": c_close,
            "volume": 100.0,
        })

    def place_order(mode, sym, side, size, reduce_only=False):
        orders.append((mode, sym, side, size, reduce_only))
        return {"success": True, "order_id": len(orders)}

    def set_lev(mode, sym, lev):
        lev_calls.append((mode, sym, lev))
        return {"ok": True, "leverage": lev}

    return quotes, orders, lev_calls, get_chain, candles, place_order, set_lev, settlement


def run_all() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        state_path = os.path.join(tmp, "pure_algos_state.json")
        quotes, orders, lev_calls, get_chain, candles, place_order, set_lev, settlement = _make_fake_env(
            dte_hours=100.0, bear=True, high_iv=True
        )
        mgr = PureAlgosManager(
            get_quote_fn=lambda s: quotes.get(s),
            get_available_balance_fn=lambda m: 1000.0,
            place_market_order_fn=place_order,
            get_spot_price_fn=lambda u: 50000.0,
            set_leverage_fn=set_lev,
            get_weekly_chain_fn=get_chain,
            get_btc_1h_candles_fn=lambda: candles,
            state_file=state_path,
        )

        # 1. Defaults: PAPER, running=False, 3 immutable presets
        snap = mgr.snapshot(force_refresh=True)
        assert len(snap["presets"]) == 3
        assert snap["telemetry"]["regime"]["trend"] == "BEAR"
        assert snap["telemetry"]["weekly_iv_rank"] is not None and snap["telemetry"]["weekly_iv_rank"] >= 50.0
        for p in snap["presets"]:
            assert p["config"]["mode"] == "paper"
            assert p["state"]["running"] is False

        # 2. Clamping & validation
        r_bad = mgr.update_preset_config("weekly_short_strangle_3pct", leverage=200)
        assert not r_bad["success"]
        r_ok = mgr.update_preset_config("weekly_short_strangle_3pct", leverage=10, alloc_pct=25.0)
        assert r_ok["success"] and r_ok["preset"]["leverage"] == 10
        assert not mgr.update_preset_config("weekly_trend_long_put", leverage=5)["success"]

        # 3. Start #1 (Short Strangle 3%): enters short call + short put
        assert mgr.start_preset("weekly_short_strangle_3pct")["success"]
        snap1 = mgr.snapshot(force_refresh=False)
        p1 = next(x for x in snap1["presets"] if x["spec"]["id"] == "weekly_short_strangle_3pct")
        assert p1["position"] is not None
        assert len(orders) == 2 and all(o[2] == "sell" for o in orders)
        assert any(lc[2] == 10 for lc in lev_calls)

        # Cannot switch mode or leverage while open
        assert not mgr.update_preset_config("weekly_short_strangle_3pct", mode="live")["success"]
        assert not mgr.update_preset_config("weekly_short_strangle_3pct", leverage=5)["success"]

        # 4. Simulate +65% TP decay -> auto-exits TP_HIT & prevents re-entry on same expiry
        quotes["C-BTC-50000-WK"] = quotes["C-BTC-50000-WK"]
        quotes["C-BTC-51500-WK"] = {"best_bid": 280.0, "best_ask": 290.0, "mark_price": 285.0, "spot_price": 50000.0}
        quotes["P-BTC-48500-WK"] = {"best_bid": 280.0, "best_ask": 290.0, "mark_price": 285.0, "spot_price": 50000.0}
        mgr.tick()
        snap2 = mgr.snapshot(force_refresh=False)
        p1_after = next(x for x in snap2["presets"] if x["spec"]["id"] == "weekly_short_strangle_3pct")
        assert p1_after["position"] is None
        assert snap2["history"][0]["reason"] == "TP_HIT"
        assert snap2["history"][0]["net_usd"] > 0.0
        # Calling tick again should NOT re-enter same expiry!
        cnt_before = len(orders)
        mgr.tick()
        assert len(orders) == cnt_before

        # 5. Start #2 (Trend Long Put, BEAR gated) -> enters ATM Put
        assert mgr.start_preset("weekly_trend_long_put")["success"]
        snap3 = mgr.snapshot(force_refresh=False)
        p2 = next(x for x in snap3["presets"] if x["spec"]["id"] == "weekly_trend_long_put")
        assert p2["position"] is not None and p2["position"]["legs"][0]["symbol"] == "P-BTC-50000-WK"

        # Force exit stops preset & closes leg
        fe = mgr.force_exit_preset("weekly_trend_long_put")
        assert fe["success"]
        snap4 = mgr.snapshot(force_refresh=False)
        p2_after = next(x for x in snap4["presets"] if x["spec"]["id"] == "weekly_trend_long_put")
        assert p2_after["position"] is None and p2_after["state"]["running"] is False

        # Reset clears expiry lock
        assert mgr.reset_preset("weekly_short_strangle_3pct")["success"]
        # Verify state persisted cleanly to isolated pure_algos_state.json
        assert os.path.exists(state_path)
        with open(state_path) as fh:
            saved = json.load(fh)
        assert "presets" in saved and "history" in saved

        # 6. Cutoff gate check (E-1h <= E-2h blocks entry)
        q2, o2, l2, gc2, cd2, po2, sl2, _ = _make_fake_env(dte_hours=1.0, bear=True, high_iv=True)
        mgr_cut = PureAlgosManager(
            get_quote_fn=lambda s: q2.get(s),
            get_available_balance_fn=lambda m: 1000.0,
            place_market_order_fn=po2,
            get_spot_price_fn=lambda u: 50000.0,
            set_leverage_fn=sl2,
            get_weekly_chain_fn=gc2,
            get_btc_1h_candles_fn=lambda: cd2,
            state_file=os.path.join(tmp, "pa2.json"),
        )
        mgr_cut.start_preset("weekly_long_strangle_5pct")
        assert len(o2) == 0, "Should block entry inside E-2h cutoff"

        # 7. Bullish regime blocks Trend Long Put
        q3, o3, l3, gc3, cd3, po3, sl3, _ = _make_fake_env(dte_hours=100.0, bear=False, high_iv=False)
        mgr_bull = PureAlgosManager(
            get_quote_fn=lambda s: q3.get(s),
            get_available_balance_fn=lambda m: 1000.0,
            place_market_order_fn=po3,
            get_spot_price_fn=lambda u: 50000.0,
            set_leverage_fn=sl3,
            get_weekly_chain_fn=gc3,
            get_btc_1h_candles_fn=lambda: cd3,
            state_file=os.path.join(tmp, "pa3.json"),
        )
        mgr_bull.start_preset("weekly_trend_long_put")
        assert len(o3) == 0, "Should block Trend Long Put when 1h regime is BULL"

        # 8. Minimum balance & top-up shortfall math (dynamic on lev / alloc / live bal)
        mgr_small = PureAlgosManager(
            get_quote_fn=lambda s: quotes.get(s),
            get_available_balance_fn=lambda m: 5.80 if m == "live" else 1000.0,
            place_market_order_fn=place_order,
            get_spot_price_fn=lambda u: 50000.0,
            set_leverage_fn=set_lev,
            get_weekly_chain_fn=get_chain,
            get_btc_1h_candles_fn=lambda: candles,
            state_file=os.path.join(tmp, "pa4.json"),
        )
        for pid in ("weekly_short_strangle_3pct", "weekly_trend_long_put", "weekly_long_strangle_5pct"):
            assert mgr_small.update_preset_config(pid, mode="live")["success"]
        sn_s = mgr_small.snapshot(force_refresh=True)
        p1_5x = next(x for x in sn_s["presets"] if x["spec"]["id"] == "weekly_short_strangle_3pct")["preview"]
        assert p1_5x["min_balance_usd"] > 5.80 and p1_5x["shortfall_usd"] == round(p1_5x["min_balance_usd"] - 5.80, 2)
        assert not p1_5x["funded"]
        # Increasing leverage 5x -> 10x drops required balance & shortfall
        assert mgr_small.update_preset_config("weekly_short_strangle_3pct", leverage=10)["success"]
        sn_s2 = mgr_small.snapshot(force_refresh=False)
        p1_10x = next(x for x in sn_s2["presets"] if x["spec"]["id"] == "weekly_short_strangle_3pct")["preview"]
        assert p1_10x["min_balance_usd"] < p1_5x["min_balance_usd"]
        assert p1_10x["shortfall_usd"] < p1_5x["shortfall_usd"]
        # Increasing alloc 3% -> 5% on Long Strangle drops required balance
        p3_3 = next(x for x in sn_s2["presets"] if x["spec"]["id"] == "weekly_long_strangle_5pct")["preview"]
        assert mgr_small.update_preset_config("weekly_long_strangle_5pct", alloc_pct=5.0)["success"]
        sn_s3 = mgr_small.snapshot(force_refresh=False)
        p3_5 = next(x for x in sn_s3["presets"] if x["spec"]["id"] == "weekly_long_strangle_5pct")["preview"]
        assert p3_5["min_balance_usd"] < p3_3["min_balance_usd"]
        fs = sn_s3["funding_summary"]
        assert fs["mode"] == "live" and fs["preset_count"] == 3 and fs["combined_shortfall_usd"] > 0.0 and not fs["funded"]

    print("PURE_ALGOS_TESTS_PASS (3 presets, clamping, gates, TP/anti-churn, force-exit, E-2h cutoff, funding/shortfall, isolation)")


if __name__ == "__main__":
    run_all()
