"""Unit tests for institutional Options Analytics & Option Chain engine."""

from __future__ import annotations

from options_analytics import analyze_option_chain_payload, compute_max_pain, compute_sd_bands


def _leg(sym: str, k: float, bid: float, ask: float, mark: float, oi: float, vol: float, iv: float, delta: float, gamma: float, theta: float, vega: float):
    return {
        "symbol": sym,
        "strike": k,
        "contract_value": 0.001,
        "bid": bid,
        "ask": ask,
        "bid_size": 100,
        "ask_size": 120,
        "mark": mark,
        "close": mark,
        "oi": oi,
        "oi_value_usd": oi * 50000.0,
        "oi_change_usd_6h": 500.0,
        "volume": vol,
        "turnover_usd": vol * 50000.0,
        "mark_iv": iv,
        "bid_iv": iv - 0.01,
        "ask_iv": iv + 0.01,
        "greeks": {"delta": delta, "gamma": gamma, "theta": theta, "vega": vega, "rho": 0.5},
    }


def run_tests() -> None:
    spot = 50000.0
    chain = {
        "success": True,
        "underlying": "BTC",
        "underlyings": ["BTC", "ETH"],
        "spot_price": spot,
        "atm_strike": 50000.0,
        "future": {"symbol": "BTCUSD", "mark": 50050.0, "funding_rate": 0.01},
        "expiries": [
            {"settlement_time": "2026-12-29T12:00:00Z", "label": "0 DTE", "bucket": "0dte", "dte_hours": 18.0, "expiry_code": "291226"},
            {"settlement_time": "2027-01-08T12:00:00Z", "label": "WEEKLY", "bucket": "weekly", "dte_hours": 258.0, "expiry_code": "080127"},
        ],
        "bucket_counts": {"0dte": 1, "weekly": 1},
        "selected_expiry": {"settlement_time": "2026-12-29T12:00:00Z", "label": "0 DTE", "bucket": "0dte", "dte_hours": 18.0},
        "contract_spec": {"contract_value": 0.001, "tick_size": 0.1},
        "strikes": [
            {
                "strike": 48000.0,
                "call": _leg("C-48000", 48000.0, 2290.0, 2310.0, 2300.0, 10.0, 5.0, 0.62, 0.85, 0.0002, -40.0, 12.0),
                "put": _leg("P-48000", 48000.0, 295.0, 305.0, 300.0, 120.0, 40.0, 0.65, -0.25, 0.0003, -55.0, 18.0),
            },
            {
                "strike": 50000.0,
                "call": _leg("C-50000", 50000.0, 990.0, 1010.0, 1000.0, 50.0, 30.0, 0.55, 0.50, 0.0006, -90.0, 25.0),
                "put": _leg("P-50000", 50000.0, 990.0, 1010.0, 1000.0, 60.0, 35.0, 0.55, -0.50, 0.0006, -90.0, 25.0),
            },
            {
                "strike": 52000.0,
                "call": _leg("C-52000", 52000.0, 245.0, 255.0, 250.0, 140.0, 50.0, 0.58, 0.25, 0.0003, -50.0, 17.0),
                "put": _leg("P-52000", 52000.0, 2240.0, 2260.0, 2250.0, 8.0, 4.0, 0.59, -0.82, 0.0002, -38.0, 11.0),
            },
        ],
    }
    products = [
        {"symbol": "C-50000-F", "underlying_asset": "BTC", "contract_type": "call_options", "settlement_time": "2026-12-29T12:00:00Z", "strike_price": 50000.0},
        {"symbol": "P-50000-F", "underlying_asset": "BTC", "contract_type": "put_options", "settlement_time": "2026-12-29T12:00:00Z", "strike_price": 50000.0},
        {"symbol": "C-50000-B", "underlying_asset": "BTC", "contract_type": "call_options", "settlement_time": "2027-01-08T12:00:00Z", "strike_price": 50000.0},
        {"symbol": "P-50000-B", "underlying_asset": "BTC", "contract_type": "put_options", "settlement_time": "2027-01-08T12:00:00Z", "strike_price": 50000.0},
    ]
    tickers = {
        "C-50000-F": {"oi": 50.0, "mark_iv": 0.62, "mark_price": 1000.0},
        "P-50000-F": {"oi": 60.0, "mark_iv": 0.62, "mark_price": 1000.0},
        "C-50000-B": {"oi": 80.0, "mark_iv": 0.52, "mark_price": 2400.0},
        "P-50000-B": {"oi": 90.0, "mark_iv": 0.52, "mark_price": 2400.0},
    }

    dash = analyze_option_chain_payload(chain, products=products, tickers=tickers)
    assert dash["success"]
    s = dash["summary"]

    # Basis & funding
    assert s["basis_usd"] == 50.0
    assert s["funding_rate_pct"] == 0.01
    # ATM straddle & implied move
    assert s["straddle_mark"] == 2000.0
    assert s["implied_move_pct"] == 4.0
    assert s["expected_low"] == 48000.0 and s["expected_high"] == 52000.0
    # PCR (OI = 188 / 200 = 0.94, Vol = 79 / 85 = 0.93)
    assert abs(s["pcr_oi"] - 0.94) < 1e-2
    assert abs(s["pcr_vol"] - 0.93) < 1e-2
    # Max Pain should pin at 50000 (loss = 0 vs huge losses at 48k/52k)
    assert s["max_pain_strike"] == 50000.0
    # Walls
    assert s["call_wall"]["strike"] == 52000.0
    assert s["put_wall"]["strike"] == 48000.0
    # 25Δ Risk Reversal = 65% - 58% = +7.0% ; Butterfly = 0.5*(65+58) - 55 = +6.5%
    assert abs(s["skew_25d_rr"] - 7.0) < 1e-2
    assert abs(s["butterfly_25d"] - 6.5) < 1e-2
    # Net GEX: (10*0.0002 + 50*0.0006 + 140*0.0003) - (120*0.0003 + 60*0.0006 + 8*0.0002) = 0.074 - 0.0736 = +0.0004 > 0
    assert s["net_gex_usd"] > 0.0 and "LONG GAMMA" in s["gamma_regime"]
    # Term structure: front 62% vs back 52% -> BACKWARDATION
    assert "BACKWARDATION" in s["term_structure_state"]
    assert len(dash["charts"]["term_structure"]) == 2
    # Intrinsic / Extrinsic & Spread %
    c48 = dash["strikes"][0]["call"]
    assert c48["intrinsic"] == 2000.0 and c48["extrinsic"] == 300.0 and c48["itm"] is True
    assert abs(c48["spread_pct"] - (20.0 / 2300.0 * 100.0)) < 0.05
    # Verify tags
    assert "PW" in dash["strikes"][0]["tags"]
    assert "MP" in dash["strikes"][1]["tags"]
    assert "CW" in dash["strikes"][2]["tags"]

    mp, _ = compute_max_pain([])
    assert mp is None

    # SD Bands verification (daily log-return sample SD scaled by sqrt(DTE_hours/24))
    import math
    synthetic_closes = [100.0 * math.exp(0.02 if i % 2 == 0 else -0.02) for i in range(15)]
    daily_candles = [
        {"time": 1700000000 + i * 86400, "close": px}
        for i, px in enumerate(synthetic_closes)
    ]
    sd14 = compute_sd_bands(daily_candles, spot=50000.0, dte_hours=24.0, lookback_days=14)
    assert sd14 is not None and sd14["actual_days"] == 14
    assert sd14["dte_days"] == 1.0
    # Log returns alternate between -0.04 and +0.04 -> sample SD > 0.04
    rets_14 = [math.log(synthetic_closes[i] / synthetic_closes[i - 1]) for i in range(1, 15)]
    mean_14 = sum(rets_14) / len(rets_14)
    exp_sd = math.sqrt(sum((r - mean_14) ** 2 for r in rets_14) / (len(rets_14) - 1))
    assert abs(sd14["daily_sd_pct"] - round(exp_sd * 100.0, 3)) < 1e-3
    # Linear scaling for 1σ, 2σ, 3σ
    l1, l2, l3 = sd14["levels"]["1"], sd14["levels"]["2"], sd14["levels"]["3"]
    assert abs(l2["move_usd"] - 2 * l1["move_usd"]) < 0.05
    assert abs(l3["move_usd"] - 3 * l1["move_usd"]) < 0.05
    assert abs((l1["upper_band"] - 50000.0) - l1["move_usd"]) < 0.05
    assert abs((50000.0 - l1["lower_band"]) - l1["move_usd"]) < 0.05
    # sqrt(DTE) scaling: 96h (4 days) should be exactly 2x 24h (1 day)
    sd_4d = compute_sd_bands(daily_candles, spot=50000.0, dte_hours=96.0, lookback_days=14)
    assert abs(sd_4d["expiry_sd_pct"] - 2.0 * sd14["expiry_sd_pct"]) < 0.01
    # Custom DTE override scales expiry SD independently of selected expiry DTE
    sd_custom = compute_sd_bands(daily_candles, spot=50000.0, dte_hours=24.0, lookback_days=14, custom_dte_days=4.0)
    assert sd_custom is not None and sd_custom["dte_is_custom"] is True
    assert abs(sd_custom["expiry_sd_pct"] - 2.0 * sd14["expiry_sd_pct"]) < 0.01
    assert sd14["dte_is_custom"] is False
    # 10-day lookback uses last 10 returns
    sd10 = compute_sd_bands(daily_candles, spot=50000.0, dte_hours=24.0, lookback_days=10)
    assert sd10["actual_days"] == 10
    # Embedded inside analyze_option_chain_payload
    dash_sd = analyze_option_chain_payload(chain, products=products, tickers=tickers, daily_candles=daily_candles, sd_days=10)
    assert dash_sd["sd_bands"] is not None and dash_sd["sd_bands"]["actual_days"] == 10
    assert compute_sd_bands(daily_candles[:2], spot=50000.0, dte_hours=24.0, lookback_days=14) is None

    print("OPTIONS_ANALYTICS_TESTS_PASS (max pain, PCR, walls, 25D skew/fly, GEX, term structure, intrinsic/extrinsic, spread%, SD bands)")


if __name__ == "__main__":
    run_tests()
