"""
Verification suite for Delta Trading Terminal:
  1. SFC 3 Base strategy (Bullish/Bearish + Prev-C0 + C2 SL + R:R)
  2. Flexible N-Bar Range Breakout (N=3/N=5 + all-bullish/all-bearish formation filter + Server Algo firing)
  3. Algo % of Available Funds Sizing, tick snapping, & Server AlgoMonitorThread
  4. Paper Trading Bracket Order Execution + Mark-to-Market TP/SL triggers
  5. Delta Exchange India HMAC-SHA256 signing check
"""

from delta_client import DeltaExchangeClient, PaperTradingBroker
from sfc_engine import Sfc3BaseScanner, SfcConfig
from breakout_engine import BreakoutConfig, RangeBreakoutScanner
from supertrend_engine import SupertrendConfig, SupertrendScanner


def test_paper_broker_and_hmac():
    broker = PaperTradingBroker(100000.0)
    # Test resting limit order locks order_margin & populates used_margin (at 200x leverage)
    r1 = broker.place_order(
        {"symbol": "BTCUSD", "side": "buy", "order_type": "limit_order", "size": 100, "leverage": 200, "limit_price": 90000, "stop_loss": 88000, "take_profit": 95000},
        market_price=91000,
    )
    assert r1["success"] and r1["status"] == "OPEN"
    snap_open = broker.snapshot({"BTCUSD": 91000})
    # 100 * 0.001 BTC * 90000 / 200x = 45.00 USD order margin
    assert snap_open["balance_summary"]["used_margin"] == 45.0, f"Expected 45.0 used_margin, got {snap_open['balance_summary']}"
    assert snap_open["balance_summary"]["order_margin"] == 45.0

    # Test modifying resting order TP/SL (as via chart drag)
    m1 = broker.modify_order(r1["result"]["id"], take_profit=96000, stop_loss=87500)
    assert m1["success"] and m1["result"]["take_profit"] == 96000 and m1["result"]["stop_loss"] == 87500

    # Tick drops to 89900 -> fills limit
    broker.mark_to_market("BTCUSD", 89900)
    snap = broker.snapshot({"BTCUSD": 92000})
    assert len(snap["positions"]) == 1 and len(snap["open_orders"]) == 0
    pos = snap["positions"][0]
    assert pos["size_display"] == "+0.1 BTC"
    assert snap["unrealized_pnl_usd"] == 200.0  # 0.1 BTC * +$2000 = +$200.00
    assert snap["balance_summary"]["used_margin"] == 46.0  # 0.1 BTC * 92000 / 200x = 46.0 USD
    assert pos["liquidation_price"] is not None and pos["margin_usd"] == 46.0

    # Test updating active position TP/SL (as via chart drag or pencil icon)
    u1 = broker.update_position_tpsl(pos["id"], take_profit=95000, stop_loss=88500)
    assert u1["success"] and u1["result"]["take_profit"] == 95000 and u1["result"]["stop_loss"] == 88500

    # Tick hits TP 95100 -> closes position for +$500.00 (0.1 BTC * +$5000)
    broker.mark_to_market("BTCUSD", 95100)
    snap2 = broker.snapshot({"BTCUSD": 95100})
    assert len(snap2["positions"]) == 0
    assert snap2["realized_pnl_usd"] == 500.0
    assert snap2["balance_summary"]["used_margin"] == 0.0
    print("  OK PaperTradingBroker 200x leverage, used_margin, chart TP/SL edits, and fill/TP triggers verified.")

    # Verify HMAC signature format
    client = DeltaExchangeClient(api_key="test_key", api_secret="test_secret")
    sig = client._sign("POST", "1700000000", "/v2/orders", "", '{"size":1}')
    assert len(sig) == 64
    print("  OK DeltaExchangeClient HMAC-SHA256 signing verified.")


def test_sfc_3_base_long_short_and_rr():
    """
    Verify exact user 3-candle strategy rules:
      BULLISH: C1.close > C1.open AND C1.close > C2.close AND C3.close < C2.open -> Entry = C4.open, SL = C2.low
      BEARISH: C1.close < C1.open AND C1.close < C2.close AND C3.close > C2.open -> Entry = C4.open, SL = C2.high
    """
    base_t = 1700000000
    # Construct clean BULLISH setup:
    # C1 (idx 1): Bullish (60050 -> 60500)
    # C2 (idx 2): Open = 60480, Low = 60000 (SL!), Close = 60250 (< C1.close 60500)
    # C3 (idx 3): Close = 60100 (< C2.open 60480, and > C2.low 60000 so risk > 0)
    candles_long = [
        {"time": base_t + 0, "open": 60000, "high": 60100, "low": 59900, "close": 60050, "volume": 100},
        {"time": base_t + 1800, "open": 60050, "high": 60550, "low": 60000, "close": 60500, "volume": 200},
        {"time": base_t + 3600, "open": 60480, "high": 60520, "low": 60000, "close": 60250, "volume": 180},
        {"time": base_t + 5400, "open": 60250, "high": 60300, "low": 60050, "close": 60100, "volume": 250},
    ]
    cfg = SfcConfig(rr_ratio=2.5, rr_t2_ratio=4.0, sl_buffer_pct=0.0)

    # 1. While C3 is on the last bar (before C4 opens) -> IN-PROCESS (FORMING)
    res_form = Sfc3BaseScanner(cfg).scan(candles_long)
    assert len(res_form["in_process"]) == 1 and len(res_form["live"]) == 0, f"Expected 1 forming, got {res_form['summary']}"
    assert abs(res_form["in_process"][0]["levels"]["stop"] - 60000.0) < 1e-6  # Exact C2.low!

    # 2. The instant C4 opens at 60100 -> LIVE immediately with SL = C2.low (60000)!
    candles_long.append({"time": base_t + 7200, "open": 60100, "high": 60240, "low": 60060, "close": 60220, "volume": 400})
    res_live = Sfc3BaseScanner(cfg).scan(candles_long)
    assert len(res_live["live"]) == 1, f"Expected 1 live Bullish setup on C4 open, got {res_live['summary']}"
    s = res_live["live"][0]
    assert s["direction"] == "LONG"
    assert s["status_code"] == "LIVE_TARGETS_PENDING"
    assert abs(s["levels"]["entry"] - 60100.0) < 1e-6  # C4.open
    assert abs(s["levels"]["stop"] - 60000.0) < 1e-6   # Exact C2.low!
    assert abs(s["levels"]["t1"] - 60350.0) < 1e-6     # Risk 100 * 2.5 = 250 -> 60350!
    assert abs(s["levels"]["t2"] - 60500.0) < 1e-6     # Risk 100 * 4.0 = 400 -> 60500!

    # 3. Follow-through candle hitting T1 and T2 -> CONCLUDED SUCCESS_T2
    candles_long.append({"time": base_t + 9000, "open": 60220, "high": 60580, "low": 60200, "close": 60550, "volume": 300})
    res_done = Sfc3BaseScanner(cfg).scan(candles_long)
    assert len(res_done["concluded"]) == 1 and res_done["concluded"][0]["status_code"] == "SUCCESS_T2"

    # 4. Negative boundary checks for Bullish:
    # 4a) C3.close >= C2.open -> MUST NOT trigger
    bad_c3 = [dict(c) for c in candles_long[:5]]
    bad_c3[3]["close"] = 60480  # equal to C2.open
    assert len(Sfc3BaseScanner(cfg).scan(bad_c3)["live"]) == 0
    # 4b) C1.close <= C2.close -> MUST NOT trigger
    bad_c2 = [dict(c) for c in candles_long[:5]]
    bad_c2[2]["close"] = 60500  # equal to C1.close
    assert len(Sfc3BaseScanner(cfg).scan(bad_c2)["live"]) == 0
    # 4c) C4.open <= C2.low (entry already below SL) -> MUST NOT trigger
    bad_sl = [dict(c) for c in candles_long[:5]]
    bad_sl[4]["open"] = 59990  # below C2.low 60000
    assert len(Sfc3BaseScanner(cfg).scan(bad_sl)["live"]) == 0
    # 4d) Prev candle to C1 (C0) is bearish/flat -> MUST NOT trigger Bullish!
    bad_c0_bull = [dict(c) for c in candles_long[:5]]
    bad_c0_bull[0]["close"] = 59950  # bearish C0 (60000 -> 59950)
    assert len(Sfc3BaseScanner(cfg).scan(bad_c0_bull)["live"]) == 0
    bad_c0_flat = [dict(c) for c in candles_long[:5]]
    bad_c0_flat[0]["close"] = 60000  # doji C0 (60000 -> 60000)
    assert len(Sfc3BaseScanner(cfg).scan(bad_c0_flat)["live"]) == 0

    # 5. Exact Reverse BEARISH setup with R:R = 3.0 -> Entry = C4.open, SL = C2.high!
    candles_short = [
        {"time": base_t + 0, "open": 60500, "high": 60600, "low": 60400, "close": 60450, "volume": 100},  # C0 bearish!
        # C1: Bearish closing (60450 -> 60000)
        {"time": base_t + 1800, "open": 60450, "high": 60500, "low": 59950, "close": 60000, "volume": 200},
        # C2: Open = 60020, High = 60500 (SL!), Close = 60250 (> C1.close 60000)
        {"time": base_t + 3600, "open": 60020, "high": 60500, "low": 59980, "close": 60250, "volume": 180},
        # C3: Close = 60400 (> C2.open 60020, and < C2.high 60500 so risk > 0)
        {"time": base_t + 5400, "open": 60250, "high": 60450, "low": 60200, "close": 60400, "volume": 250},
        # C4: Opens at 60400 -> LIVE immediately (Entry=60400, SL=60500 = C2.high, T1=60100)
        {"time": base_t + 7200, "open": 60400, "high": 60430, "low": 60280, "close": 60310, "volume": 420},
    ]
    cfg_s = SfcConfig(rr_ratio=3.0, rr_t2_ratio=4.5, sl_buffer_pct=0.0)
    res_s = Sfc3BaseScanner(cfg_s).scan(candles_short)
    assert len(res_s["live"]) == 1
    sh = res_s["live"][0]
    assert sh["direction"] == "SHORT"
    assert abs(sh["levels"]["entry"] - 60400.0) < 1e-6  # C4.open
    assert abs(sh["levels"]["stop"] - 60500.0) < 1e-6   # Exact C2.high!
    assert abs(sh["levels"]["t1"] - 60100.0) < 1e-6     # Risk 100 * 3.0 = 300 -> 60100!

    # 5a) Negative boundaries for Short: C3.close <= C2.open OR C0 bullish -> MUST NOT trigger
    bad_sh = [dict(c) for c in candles_short]
    bad_sh[3]["close"] = 60020  # equal to C2.open
    assert len(Sfc3BaseScanner(cfg_s).scan(bad_sh)["live"]) == 0
    bad_c0_bear = [dict(c) for c in candles_short]
    bad_c0_bear[0]["close"] = 60550  # bullish C0 (60500 -> 60550)
    assert len(Sfc3BaseScanner(cfg_s).scan(bad_c0_bear)["live"]) == 0
    print("  OK New 3-Candle + Prev-C0 Rules (Bull: C0/C1 bull, C1.C>C2.C, C3.C<C2.O, SL=C2.L; Short reverse) verified.")


def test_algo_contract_sizing():
    from server import compute_algo_contract_size

    # BTCUSD @ 60,000, cv=0.001 (notional $60/cont), 200x leverage -> margin/cont = $0.30
    # 10% of $1000 avail = $100 usable margin -> floor(100 / 0.30) = 333 contracts
    s1 = compute_algo_contract_size(available_balance=1000.0, fund_pct=10.0, leverage=200, price=60000.0, contract_value=0.001)
    assert s1["contracts"] == 333, f"Expected 333 contracts, got {s1}"
    assert abs(s1["usable_margin"] - 100.0) < 1e-6

    # 25% of $12.00 avail = $3.00 usable margin -> floor(3.00 / 0.30) = 10 contracts
    s2 = compute_algo_contract_size(available_balance=12.0, fund_pct=25.0, leverage=200, price=60000.0, contract_value=0.001)
    assert s2["contracts"] == 10, f"Expected 10 contracts, got {s2}"

    # Insufficient funds (< 1 contract): 1% of $10 avail = $0.10 < $0.30 -> 0 contracts
    s3 = compute_algo_contract_size(available_balance=10.0, fund_pct=1.0, leverage=200, price=60000.0, contract_value=0.001)
    assert s3["contracts"] == 0, f"Expected 0 contracts when insufficient, got {s3}"

    # Verify AppState & DeltaExchangeClient live-algo methods + tick snapping
    from server import STATE, snap_price_to_tick
    assert hasattr(STATE, "fetch_candles_dual") and callable(STATE.fetch_candles_dual)
    assert hasattr(STATE.delta, "get_enriched_live_state") and callable(STATE.delta.get_enriched_live_state)
    assert snap_price_to_tick(60123.37, 0.5) == 60123.5
    assert snap_price_to_tick(3607.4228, 0.01) == 3607.42
    assert snap_price_to_tick(1695.07, 0.05) == 1695.05

    # Verify scrip-based Delta leverage persistence & max_leverage clamping in AppState
    from server import AppState
    st_lev = AppState()
    mock_metas = {
        "BTCUSD": {"symbol": "BTCUSD", "contract_value": 0.001, "tick_size": 0.5, "max_leverage": 200},
        "ALTUSD": {"symbol": "ALTUSD", "contract_value": 1.0, "tick_size": 0.01, "max_leverage": 50},
    }
    st_lev.delta.get_product_meta = lambda sym: mock_metas.get(sym, {"symbol": sym, "contract_value": 1.0, "tick_size": 0.01, "max_leverage": 20})  # type: ignore[method-assign]
    res_cfg = st_lev.update_algo_config({
        "enabled": False,
        "leverage": 150,
        "armed_charts": [
            {"pane": 0, "symbol": "BTCUSD", "resolution": "15m", "model": "sfc3", "leverage": 150},
            {"pane": 1, "symbol": "ALTUSD", "resolution": "15m", "model": "sfc3", "leverage": 200},
        ],
    })
    assert res_cfg["config"]["leverage"] == 150
    by_sym = {c["symbol"]: c["leverage"] for c in res_cfg["config"]["armed_charts"]}
    assert by_sym["BTCUSD"] == 150, f"Expected BTCUSD 150x, got {by_sym}"
    assert by_sym["ALTUSD"] == 50, f"Expected ALTUSD clamped to 50x, got {by_sym}"

    # Verify execute_algo_signal clamps leverage to product_meta['max_leverage'] before sizing
    st_lev.paper.balance_usd = 1000.0
    exec_res, code = st_lev.execute_algo_signal({
        "mode": "paper",
        "symbol": "ALTUSD",
        "resolution": "15m",
        "model": "sfc3",
        "pattern_id": "lev_clamp_test_1",
        "pattern_name": "Lev Test",
        "side": "buy",
        "order_type": "market_order",
        "fund_pct": 10.0,
        "leverage": 200,  # exceeds ALTUSD 50x max!
        "market_price": 100.0,
        "stop_loss": 95.0,
        "take_profit": 110.0,
    })
    assert code == 200 and exec_res["executed"] is True
    # 10% of $1000 = $100 usable margin; at clamped 50x -> margin/cont = $100/50 = $2 -> 50 contracts (NOT 200!)
    assert exec_res["size"] == 50, f"Expected 50 contracts at clamped 50x, got {exec_res['size']}"

    print("  OK Algo % of available funds sizing, scrip leverage clamping, tick snapping, & LIVE state binding verified.")


def test_server_algo_monitor_and_immutable_sfc_ids():
    """
    Regression test for BNBUSD 5m missed Candle 4 bug:
    1) Verify SFC pattern IDs are immutable candle timestamps (never shift on rolling windows).
    2) Verify Server-Side AlgoMonitorThread tick baselines on Tick 1, fires cleanly when C4 opens on Tick 2,
       and deduplicates against both Tick 3 and concurrent browser WS triggers!
    """
    from server import AppState

    base_t = 1796220000
    # Rolling window immutability test for SFC IDs (Short: C1 bear, C1.C < C2.C, C3.C > C2.O, SL = C2.H)
    c_win1 = [
        {"time": base_t + 0, "open": 571.0, "high": 571.2, "low": 570.2, "close": 570.5, "volume": 100},
        {"time": base_t + 300, "open": 570.5, "high": 570.8, "low": 567.0, "close": 567.2, "volume": 200},  # C1 bear (C=567.2)
        {"time": base_t + 600, "open": 567.4, "high": 569.8, "low": 567.1, "close": 568.2, "volume": 180},  # C2 (C=568.2>C1.C, H=569.8=SL!)
        {"time": base_t + 900, "open": 568.2, "high": 569.4, "low": 568.0, "close": 569.0, "volume": 220},  # C3 (C=569.0>C2.O 567.4)
        {"time": base_t + 1200, "open": 569.0, "high": 569.1, "low": 568.4, "close": 568.6, "volume": 120},  # C4 live! (O=569.0 < SL 569.8)
    ]
    c_win2 = [{"time": base_t - 300, "open": 571.2, "high": 571.5, "low": 570.8, "close": 571.0, "volume": 90}] + c_win1
    cfg = SfcConfig(rr_ratio=2.0, rr_t2_ratio=3.0, sl_buffer_pct=0.0)
    r1 = Sfc3BaseScanner(cfg).scan(c_win1)
    r2 = Sfc3BaseScanner(cfg).scan(c_win2)
    assert len(r1["live"]) == 1 and len(r2["live"]) == 1
    id1 = r1["live"][0]["id"]
    id2 = r2["live"][0]["id"]
    assert id1 == id2, f"SFC pattern ID shifted on rolling window! {id1} != {id2}"
    assert id1 == f"sfc_S_{base_t + 300}_{base_t + 1200}", f"Unexpected SFC ID format: {id1}"

    # Server-side AlgoMonitorThread end-to-end test in PAPER mode
    st = AppState()
    # Start with candles through C3 (FORMING)
    feed = {"candles": list(c_win1[:4])}

    def mock_fetch(sym, res, limit, bridge):
        return list(feed["candles"]), "MOCK", None

    st.fetch_candles_dual = mock_fetch  # type: ignore[method-assign]
    st.delta.get_product_meta = lambda sym: {"symbol": sym, "contract_value": 0.1, "tick_size": 0.001, "max_leverage": 100}  # type: ignore[method-assign]

    st.update_algo_config(
        {
            "enabled": True,
            "mode": "paper",
            "fund_pct": 10.0,
            "model": "sfc3",
            "model_scope": "active",
            "sfc_trigger": "c4_open",
            "order_type": "market_order",
            "target_slot": "t1",
            "dir_filter": "both",
            "max_positions": 3,
            "one_per_symbol": True,
            "sfc_config": {"rr_ratio": 2.0, "rr_t2_ratio": 3.0, "sl_buffer_pct": 0.0},
            "armed_charts": [{"pane": 0, "symbol": "BNBUSD", "resolution": "5m", "leverage": 50}],
        }
    )

    # Tick 1 (C3 forming): baselines BNBUSD 5m, 0 orders placed
    st.run_algo_monitor_tick()
    snap1 = st.paper.snapshot(st.last_prices)
    assert len(snap1["positions"]) == 0, "Should not enter before C4 opens!"

    # Tick 2 (C4 opens!): MUST automatically execute PAPER SHORT bracket order with exact SL = C2.high (569.8)!
    feed["candles"] = list(c_win1)
    st.run_algo_monitor_tick()
    snap2 = st.paper.snapshot(st.last_prices)
    assert len(snap2["positions"]) == 1, f"Expected 1 PAPER position on C4 open, got {snap2['positions']}"
    pos = snap2["positions"][0]
    assert pos["symbol"] == "BNBUSD" and pos["side"] == "sell"
    assert abs(pos["stop_loss"] - 569.8) < 1e-6, f"Expected exact C2.high SL 569.8, got {pos['stop_loss']}"
    assert pos["take_profit"] < pos["entry_price"]
    assert len(st.algo_executed_signals) == 1

    # Tick 3 (same C4 still open): MUST NOT double-fire
    st.run_algo_monitor_tick()
    assert len(st.paper.snapshot(st.last_prices)["positions"]) == 1

    # Concurrent browser WS trigger with identical immutable key: MUST return DUPLICATE_SIGNAL
    dup_key = st._algo_signal_key("BNBUSD", "5m", "sfc3", r1["live"][0])
    dup_res, dup_code = st.execute_algo_signal(
        {
            "mode": "paper",
            "symbol": "BNBUSD",
            "resolution": "5m",
            "model": "sfc3",
            "pattern_id": dup_key,
            "pattern_name": "Bearish SFC 3 Base",
            "side": "sell",
            "fund_pct": 10.0,
            "leverage": 50,
            "entry_price": 569.0,
            "stop_loss": 569.785,
            "take_profit": 567.43,
            "market_price": 568.6,
        }
    )
    assert dup_code == 200 and dup_res["skipped"] is True and dup_res["reason"] == "DUPLICATE_SIGNAL"

    # Regression test for XAUTUSD 15m stale/already-won trade bug:
    # 1) LIVE_T1_HIT status_code MUST be rejected with TARGET_ALREADY_HIT
    t1_res, t1_code = st.execute_algo_signal(
        {
            "mode": "paper",
            "symbol": "XAUTUSD",
            "resolution": "15m",
            "model": "sfc3",
            "pattern_id": "xaut_t1_hit_test",
            "pattern_name": "Bearish SFC 3 Base",
            "status_code": "LIVE_T1_HIT",
            "side": "sell",
            "fund_pct": 25.0,
            "leverage": 100,
            "entry_price": 3652.69,
            "stop_loss": 3662.1,
            "take_profit": 3643.28,
            "market_price": 3640.0,
        }
    )
    assert t1_code == 200 and t1_res["skipped"] is True and t1_res["reason"] == "TARGET_ALREADY_HIT"

    # 2) Live price already past original TP MUST skip with PRICE_PAST_TP (never re-invent TP 3617.9!)
    tp_res, tp_code = st.execute_algo_signal(
        {
            "mode": "paper",
            "symbol": "XAUTUSD",
            "resolution": "15m",
            "model": "sfc3",
            "pattern_id": "xaut_past_tp_test",
            "pattern_name": "Bearish SFC 3 Base",
            "status_code": "LIVE_TARGETS_PENDING",
            "side": "sell",
            "fund_pct": 25.0,
            "leverage": 100,
            "entry_price": 3652.69,
            "stop_loss": 3662.1,
            "take_profit": 3643.28,
            "market_price": 3640.0,
        }
    )
    assert tp_code == 200 and tp_res["skipped"] is True and tp_res["reason"] == "PRICE_PAST_TP"

    # 3) Server monitor MUST NOT fire on a stale previous bar (c4_bar == last_idx - 1)
    st_stale = AppState()
    c_stale = list(c_win1) + [
        {"time": base_t + 1500, "open": 568.6, "high": 568.8, "low": 568.2, "close": 568.5, "volume": 100},
    ]
    st_stale.fetch_candles_dual = lambda sym, res, limit, bridge: (list(c_stale), "MOCK", None)  # type: ignore[method-assign]
    st_stale.delta.get_product_meta = lambda sym: {"symbol": sym, "contract_value": 0.1, "tick_size": 0.001, "max_leverage": 100}  # type: ignore[method-assign]
    st_stale.update_algo_config(
        {
            "enabled": True,
            "mode": "paper",
            "fund_pct": 10.0,
            "model": "sfc3",
            "model_scope": "active",
            "sfc_trigger": "c4_open",
            "sfc_config": {"rr_ratio": 2.0, "rr_t2_ratio": 3.0, "sl_buffer_pct": 0.05},
            "armed_charts": [{"pane": 0, "symbol": "BNBUSD", "resolution": "5m", "leverage": 50}],
        }
    )
    # Force an empty baseline to test the c4_bar == last_idx guard directly
    st_stale.algo_baseline_keys["BNBUSD:5m:sfc3"] = set()
    st_stale.run_algo_monitor_tick()
    assert len(st_stale.paper.snapshot(st_stale.last_prices)["positions"]) == 0, "Stale c4_bar == last_idx - 1 MUST NOT fire!"

    print(f"  OK Immutable SFC IDs ({id1}) + Server AlgoMonitorThread C4 firing, dedupe, & stale/TP-chase guards verified.")


def test_flexible_n_candle_range_breakout():
    """
    Verify Flexible N-Candle Range Breakout Screener (default N=3, flexible N=5):
      - Long: 4th candle High breaks highest high of previous 3 candles -> Entry=RangeHigh, SL=RangeLow, T1/T2 by R:R
      - Short: Exact reverse (4th candle Low breaks lowest low of previous 3 candles -> Entry=RangeLow, SL=RangeHigh)
      - Forming Box Watch when 4th candle stays inside the N-candle range
      - Flexible N=5 candles (6th candle breakout)
    """
    base_t = 1796300000
    # 3 base candles: Range High = 105.0 (bar 1), Range Low = 100.0 (bar 2) -> Risk = 5.0
    candles_long = [
        {"time": base_t + 0, "open": 102.0, "high": 104.0, "low": 101.0, "close": 103.0, "volume": 100},
        {"time": base_t + 300, "open": 103.0, "high": 105.0, "low": 102.0, "close": 104.0, "volume": 120},
        {"time": base_t + 600, "open": 104.0, "high": 104.5, "low": 100.0, "close": 102.5, "volume": 150},
        # 4th candle trading INSIDE the 3-candle box [100.0 .. 105.0] -> FORMING / BOX WATCH
        {"time": base_t + 900, "open": 102.5, "high": 104.2, "low": 101.5, "close": 103.8, "volume": 90},
    ]
    cfg = BreakoutConfig(lookback_candles=3, rr_ratio=2.0, rr_t2_ratio=3.0, sl_buffer_pct=0.0)
    r_watch = RangeBreakoutScanner(cfg).scan(candles_long)
    assert len(r_watch["live"]) == 0 and len(r_watch["in_process"]) == 2
    assert r_watch["in_process"][0]["bull"] is True  # closer to 105.0 than 100.0!
    assert abs(r_watch["in_process"][0]["levels"]["entry"] - 105.0) < 1e-6
    assert abs(r_watch["in_process"][0]["levels"]["stop"] - 100.0) < 1e-6

    # Now 4th candle breaks HIGH (> 105.0) -> LIVE LONG BREAKOUT!
    candles_long[3]["high"] = 106.2
    candles_long[3]["close"] = 105.8
    r_long = RangeBreakoutScanner(cfg).scan(candles_long)
    assert len(r_long["live"]) == 1
    lg = r_long["live"][0]
    assert lg["direction"] == "LONG" and lg["status_code"] == "LIVE_TARGETS_PENDING"
    assert abs(lg["levels"]["entry"] - 105.0) < 1e-6
    assert abs(lg["levels"]["stop"] - 100.0) < 1e-6
    assert abs(lg["levels"]["t1"] - 115.0) < 1e-6  # 105 + 5*2 = 115
    assert abs(lg["levels"]["t2"] - 120.0) < 1e-6  # 105 + 5*3 = 120

    # Exact reverse SHORT breakout on 4th candle (Low < 100.0)
    candles_short = [dict(c) for c in candles_long[:3]] + [
        {"time": base_t + 900, "open": 101.0, "high": 101.5, "low": 99.2, "close": 99.5, "volume": 180},
    ]
    r_short = RangeBreakoutScanner(cfg).scan(candles_short)
    assert len(r_short["live"]) == 1
    sh = r_short["live"][0]
    assert sh["direction"] == "SHORT" and sh["status_code"] == "LIVE_TARGETS_PENDING"
    assert abs(sh["levels"]["entry"] - 100.0) < 1e-6
    assert abs(sh["levels"]["stop"] - 105.0) < 1e-6
    assert abs(sh["levels"]["t1"] - 90.0) < 1e-6   # 100 - 5*2 = 90
    assert abs(sh["levels"]["t2"] - 85.0) < 1e-6   # 100 - 5*3 = 85

    # Flexible N = 5 candles -> 6th candle breaks 5-bar high (108.0), SL = 5-bar low (98.0), R:R 1:1.5 -> T1 = 123.0
    candles_5 = [
        {"time": base_t + 0, "open": 100.0, "high": 108.0, "low": 99.0, "close": 104.0, "volume": 100},
        {"time": base_t + 300, "open": 104.0, "high": 106.0, "low": 98.0, "close": 102.0, "volume": 100},
        {"time": base_t + 600, "open": 102.0, "high": 105.0, "low": 100.0, "close": 103.0, "volume": 100},
        {"time": base_t + 900, "open": 103.0, "high": 106.5, "low": 101.0, "close": 105.0, "volume": 100},
        {"time": base_t + 1200, "open": 105.0, "high": 107.0, "low": 103.0, "close": 106.5, "volume": 100},
        {"time": base_t + 1500, "open": 106.5, "high": 109.2, "low": 106.0, "close": 108.8, "volume": 220},
    ]
    cfg5 = BreakoutConfig(lookback_candles=5, rr_ratio=1.5, rr_t2_ratio=0.0, sl_buffer_pct=0.0)
    r5 = RangeBreakoutScanner(cfg5).scan(candles_5)
    assert len(r5["live"]) == 1
    b5 = r5["live"][0]
    assert b5["breakout"]["lookback_candles"] == 5
    assert abs(b5["levels"]["entry"] - 108.0) < 1e-6
    assert abs(b5["levels"]["stop"] - 98.0) < 1e-6
    assert abs(b5["levels"]["t1"] - 123.0) < 1e-6  # 108 + 10*1.5 = 123
    assert b5["levels"]["t2"] is None

    # Validation 1: ALL N formation bars bullish -> MUST NOT enter Long (nor show Bullish Watch), Short IS allowed!
    all_bull_3 = [
        {"time": base_t + 0,   "open": 100.0, "high": 103.0, "low": 99.5,  "close": 102.0, "volume": 100},  # bull
        {"time": base_t + 300, "open": 102.0, "high": 105.0, "low": 101.5, "close": 104.0, "volume": 100},  # bull
        {"time": base_t + 600, "open": 104.0, "high": 106.0, "low": 103.5, "close": 105.5, "volume": 100},  # bull
        {"time": base_t + 900, "open": 105.5, "high": 107.2, "low": 105.0, "close": 106.8, "volume": 150},  # breaks High!
    ]
    r_no_long = RangeBreakoutScanner(cfg).scan(all_bull_3)
    assert len(r_no_long["live"]) == 0, f"All-bullish formation MUST block Long entry! Got {r_no_long['live']}"
    assert all(not p["bull"] for p in r_no_long["in_process"]), "All-bullish formation MUST NOT show Bullish watch!"
    # Short breakdown on same all-bullish 3-bar base IS allowed!
    all_bull_short = [dict(c) for c in all_bull_3[:3]] + [
        {"time": base_t + 900, "open": 100.5, "high": 101.0, "low": 98.8, "close": 99.0, "volume": 150},
    ]
    r_ok_short = RangeBreakoutScanner(cfg).scan(all_bull_short)
    assert len(r_ok_short["live"]) == 1 and r_ok_short["live"][0]["direction"] == "SHORT"

    # Validation 2: ALL N formation bars bearish -> MUST NOT enter Short (nor show Bearish Watch), Long IS allowed!
    all_bear_3 = [
        {"time": base_t + 0,   "open": 106.0, "high": 106.5, "low": 103.0, "close": 104.0, "volume": 100},  # bear
        {"time": base_t + 300, "open": 104.0, "high": 104.5, "low": 101.0, "close": 102.0, "volume": 100},  # bear
        {"time": base_t + 600, "open": 102.0, "high": 102.5, "low": 100.0, "close": 100.5, "volume": 100},  # bear
        {"time": base_t + 900, "open": 100.5, "high": 101.0, "low": 99.0,  "close": 99.2,  "volume": 150},  # breaks Low!
    ]
    r_no_short = RangeBreakoutScanner(cfg).scan(all_bear_3)
    assert len(r_no_short["live"]) == 0, f"All-bearish formation MUST block Short entry! Got {r_no_short['live']}"
    assert all(p["bull"] for p in r_no_short["in_process"]), "All-bearish formation MUST NOT show Bearish watch!"
    # Long breakout on same all-bearish 3-bar base IS allowed!
    all_bear_long = [dict(c) for c in all_bear_3[:3]] + [
        {"time": base_t + 900, "open": 105.5, "high": 107.2, "low": 105.0, "close": 106.9, "volume": 150},
    ]
    r_ok_long = RangeBreakoutScanner(cfg).scan(all_bear_long)
    assert len(r_ok_long["live"]) == 1 and r_ok_long["live"][0]["direction"] == "LONG"

    # End-to-end Server AlgoMonitorThread firing test for N-Bar Breakout (mixed 3-bar box):
    # Even if a stale model_scope="sfc3" is present, an explicitly armed [BREAKOUT] chart MUST fire!
    from server import AppState
    st_brk = AppState()
    btc_box = [
        {"time": base_t + 0,   "open": 54100.0, "high": 54400.0, "low": 54024.5, "close": 54350.0, "volume": 100},
        {"time": base_t + 300, "open": 54350.0, "high": 54580.0, "low": 54200.0, "close": 54500.0, "volume": 120},
        {"time": base_t + 600, "open": 54550.0, "high": 54675.0, "low": 54380.0, "close": 54480.0, "volume": 140},  # pullback bear bar
        # Candle 4 initially INSIDE the 3-candle box [54024.5 .. 54675.0]
        {"time": base_t + 900, "open": 54480.0, "high": 54650.0, "low": 54420.0, "close": 54620.0, "volume": 80},
    ]
    feed_brk = {"candles": [dict(c) for c in btc_box]}
    st_brk.fetch_candles_dual = lambda sym, res, lim, br: ([dict(c) for c in feed_brk["candles"]], "MOCK", None)  # type: ignore[method-assign]
    st_brk.delta.get_product_meta = lambda sym: {"symbol": sym, "contract_value": 0.001, "tick_size": 0.5, "max_leverage": 200}  # type: ignore[method-assign]
    st_brk.update_algo_config(
        {
            "enabled": True,
            "mode": "paper",
            "fund_pct": 25.0,
            "model": "breakout",
            "model_scope": "sfc3",  # Stale legacy scope MUST NOT block explicitly armed breakout!
            "order_type": "market_order",
            "target_slot": "t1",
            "dir_filter": "both",
            "max_positions": 3,
            "one_per_symbol": True,
            "breakout_config": {"lookback_candles": 3, "rr_ratio": 1.0, "rr_t2_ratio": 2.0, "sl_buffer_pct": 0.0},
            "armed_charts": [{"pane": 0, "symbol": "BTCUSD", "resolution": "5m", "model": "breakout", "leverage": 200}],
        }
    )

    # Tick 1 (Candle 4 still inside box): baselines cleanly, 0 positions
    st_brk.run_algo_monitor_tick()
    assert len(st_brk.paper.snapshot(st_brk.last_prices)["positions"]) == 0
    assert "[BREAKOUT]" in st_brk.algo_last_summary

    # Tick 2 (Candle 4 High breaks above 54675.0!): MUST auto-enter BUY with SL=54024.5 and TP=55325.5!
    feed_brk["candles"][3]["high"] = 54720.0
    feed_brk["candles"][3]["close"] = 54700.0
    st_brk.run_algo_monitor_tick()
    snap_brk = st_brk.paper.snapshot(st_brk.last_prices)
    assert len(snap_brk["positions"]) == 1, f"Expected 1 N-Bar Breakout position, got {snap_brk['positions']}"
    p_brk = snap_brk["positions"][0]
    assert p_brk["symbol"] == "BTCUSD" and p_brk["side"] == "buy"
    assert abs(p_brk["stop_loss"] - 54024.5) < 1e-6, f"Expected SL 54024.5, got {p_brk['stop_loss']}"
    assert abs(p_brk["take_profit"] - 55325.5) < 1e-6, f"Expected TP 55325.5, got {p_brk['take_profit']}"

    # Tick 3 (same Candle 4 continues): MUST NOT double-fire
    st_brk.run_algo_monitor_tick()
    assert len(st_brk.paper.snapshot(st_brk.last_prices)["positions"]) == 1
    print("  OK Flexible N-Candle Range Breakout (N=3/N=5 + Server Algo C4 breakout auto-entry) verified.")


def test_options_straddle_strangle_strategy():
    print("Running 2-Leg Options Straddle/Strangle Strategy tests...")
    import datetime
    import time
    from options_strategy import OptionsSpreadStrategyManager, classify_expiry_bucket
    from delta_client import PaperTradingBroker

    # 1. Expiry classification (0 DTE, 1 DTE, 2 DTE, Weekly, Monthly)
    now = datetime.datetime(2026, 12, 4, 16, 0, 0)
    assert classify_expiry_bucket("2026-12-05T12:00:00Z", now)["bucket"] == "0dte"
    assert classify_expiry_bucket("2026-12-06T12:00:00Z", now)["bucket"] == "1dte"
    assert classify_expiry_bucket("2026-12-07T12:00:00Z", now)["bucket"] == "2dte"
    assert classify_expiry_bucket("2026-12-11T12:00:00Z", now)["bucket"] == "weekly"
    assert classify_expiry_bucket("2026-12-25T12:00:00Z", now)["bucket"] == "monthly"

    # Helper to build a live PaperTradingBroker-backed OptionsSpreadStrategyManager
    def make_env(initial_usd: float = 3000.0):
        broker = PaperTradingBroker(initial_balance_usd=initial_usd)
        quotes = {
            "C-BTC-90000-051226": {"mark_price": 500.0, "best_bid": 498.0, "best_ask": 500.0, "spot_price": 90000.0},
            "P-BTC-90000-051226": {"mark_price": 500.0, "best_bid": 498.0, "best_ask": 500.0, "spot_price": 90000.0},
            "C-BTC-92000-051226": {"mark_price": 250.0, "best_bid": 248.0, "best_ask": 250.0, "spot_price": 90000.0},
            "P-BTC-88000-051226": {"mark_price": 250.0, "best_bid": 248.0, "best_ask": 250.0, "spot_price": 90000.0},
        }
        orders_sent = []

        def get_q(sym):
            return dict(quotes[sym])

        def get_avail(mode):
            px_map = {k: v["mark_price"] for k, v in quotes.items()}
            return float(broker.snapshot(prices=px_map)["balance_summary"]["available_balance"])

        def place_mkt(mode, sym, side, lots, ref_px, reduce_only=False):
            orders_sent.append((sym, side, lots, ref_px, reduce_only))
            return broker.place_order(
                {
                    "symbol": sym,
                    "side": side,
                    "order_type": "market_order",
                    "size": lots,
                    "leverage": 1 if side == "buy" else 10,
                    "contract_value": 0.001,
                    "reduce_only": reduce_only,
                },
                ref_px,
            )

        mgr = OptionsSpreadStrategyManager(
            get_quote_fn=get_q,
            get_available_balance_fn=get_avail,
            place_market_order_fn=place_mkt,
            get_spot_price_fn=lambda _u: 90000.0,
        )
        return mgr, broker, quotes, orders_sent

    # 2. BUY Straddle 3-Tranche Ladder: Exact avail/3 -> avail/2 -> avail/1 + SL LOCKED until 3/3!
    mgr, broker, quotes, orders = make_env(initial_usd=3000.0)
    snap = mgr.start(
        {
            "mode": "paper",
            "underlying": "BTC",
            "strategy_type": "straddle",
            "side": "buy",
            "expiry_bucket": "0dte",
            "call_symbol": "C-BTC-90000-051226",
            "put_symbol": "P-BTC-90000-051226",
            "call_strike": 90000,
            "put_strike": 90000,
            "contract_value": 0.001,
            "entry_spread": 0,          # immediate market on Start
            "max_tranches": 3,
            "ladder_step_pct": 10.0,
            "tp_mode": "pct",
            "tp_value": 25.0,
            "sl_mode": "pct",
            "sl_value": 15.0,           # 15% SL (MUST STAY LOCKED until all 3 tranches enter!)
            "fee_buffer_pct": 0.0,
        }
    )
    # T1: avail=$3000 / 3 = $1000; combined = $1000 * 0.001 = $1.00/lot -> 1000 lots!
    assert snap["status"] == "LADDERING"
    assert snap["metrics"]["entered_tranches"] == 1
    assert snap["metrics"]["tranches"][0]["lots"] == 1000
    assert snap["metrics"]["tranches"][0]["allocation_divisor"] == 3
    assert snap["entries_complete"] is False
    assert snap["metrics"]["sl_enabled"] is False
    assert snap["metrics"]["tp_enabled"] is True
    assert abs(snap["metrics"]["next_tranche_trigger"] - 900.0) < 1e-6

    # Drop combined spread by 16% (to 840) — deeper than 15% SL!
    # MUST NOT EXIT SL because only 1/3 tranches entered; instead MUST enter Tranche 2 (avail=$2000 / 2 = $1000)!
    quotes["C-BTC-90000-051226"].update({"mark_price": 420.0, "best_bid": 420.0, "best_ask": 420.0})
    quotes["P-BTC-90000-051226"].update({"mark_price": 420.0, "best_bid": 420.0, "best_ask": 420.0})
    snap2 = mgr.tick()
    assert snap2["status"] == "LADDERING", f"SL must NOT fire on T2! Got {snap2['status']}"
    assert snap2["metrics"]["entered_tranches"] == 2
    assert snap2["metrics"]["tranches"][1]["allocation_divisor"] == 2
    # Avail after T1 ($1000 spent) = $2000 -> Budget = $2000 / 2 = $1000; 1 lot @ 840 = $0.84 -> floor(1000/0.84) = 1190 lots!
    assert snap2["metrics"]["tranches"][1]["lots"] == 1190, f"Expected 1190 lots, got {snap2['metrics']['tranches'][1]['lots']}"
    assert snap2["metrics"]["sl_enabled"] is False

    # Drop combined spread another 10% (below 840 * 0.9 = 756 -> 750): enters Tranche 3 (avail/1) -> ENTRIES_COMPLETE!
    quotes["C-BTC-90000-051226"].update({"mark_price": 375.0, "best_bid": 375.0, "best_ask": 375.0})
    quotes["P-BTC-90000-051226"].update({"mark_price": 375.0, "best_bid": 375.0, "best_ask": 375.0})
    snap3 = mgr.tick()
    assert snap3["entries_complete"] is True
    assert snap3["entries_complete_reason"] == "ALL_TRANCHES_FILLED"
    assert snap3["metrics"]["entered_tranches"] == 3
    assert snap3["metrics"]["tranches"][2]["allocation_divisor"] == 1
    assert snap3["metrics"]["sl_enabled"] is True
    assert snap3["status"] == "ENTRIES_COMPLETE"

    # Now drop combined spread deeply to 600 (past -15% combined SL) -> SL MUST FIRE & CLOSE ALL LOTS!
    quotes["C-BTC-90000-051226"].update({"mark_price": 300.0, "best_bid": 300.0, "best_ask": 300.0})
    quotes["P-BTC-90000-051226"].update({"mark_price": 300.0, "best_bid": 300.0, "best_ask": 300.0})
    snap4 = mgr.tick()
    assert snap4["status"] == "EXITED_SL", f"Expected EXITED_SL after all 3 tranches, got {snap4['status']}"
    assert snap4["running"] is False
    assert len(broker.snapshot()["positions"]) == 0, "All paper option positions must be closed cleanly!"

    # 3. TP ACTIVE ANYTIME: Book profit immediately on Tranche 1/3 (without waiting for T2/T3!)
    mgr_tp, broker_tp, q_tp, _ = make_env(initial_usd=3000.0)
    mgr_tp.start(
        {
            "mode": "paper",
            "call_symbol": "C-BTC-90000-051226",
            "put_symbol": "P-BTC-90000-051226",
            "contract_value": 0.001,
            "max_tranches": 3,
            "tp_mode": "pnl",
            "tp_value": 150.0,   # +$150 USD target
            "sl_mode": "pnl",
            "sl_value": 200.0,
            "fee_buffer_pct": 0.0,
        }
    )
    assert mgr_tp.snapshot()["metrics"]["entered_tranches"] == 1
    # Combined jumps from 1000 -> 1200 (+$200 USD on 1000 lots >= +$150 target)
    q_tp["C-BTC-90000-051226"].update({"mark_price": 600.0, "best_bid": 600.0, "best_ask": 600.0})
    q_tp["P-BTC-90000-051226"].update({"mark_price": 600.0, "best_bid": 600.0, "best_ask": 600.0})
    s_tp = mgr_tp.tick()
    assert s_tp["status"] == "EXITED_TP", f"TP must book profit on T1/3! Got {s_tp['status']}"
    assert s_tp["realized_pnl_usd"] >= 150.0
    assert len(broker_tp.snapshot()["positions"]) == 0

    # 4A. TOTAL AVAILABLE FUNDS FALLBACK ON TRANCHE 2 -> Avail/2 < 1 lot, but Total Avail >= 1 lot -> Places T2 with Total Avail & ACTIVATES SL!
    mgr_tf, broker_tf, q_tf, _ = make_env(initial_usd=3.0)
    # T1 budget = $3/3 = $1.00 -> buys 1 lot @ combined $1000 ($1.00 cost), leaving $2.00 avail.
    mgr_tf.start(
        {
            "mode": "paper",
            "call_symbol": "C-BTC-90000-051226",
            "put_symbol": "P-BTC-90000-051226",
            "contract_value": 0.001,
            "max_tranches": 3,
            "ladder_step_pct": 10.0,
            "tp_mode": "pct",
            "tp_value": 50.0,
            "sl_mode": "pct",
            "sl_value": 20.0,
            "fee_buffer_pct": 0.0,
        }
    )
    assert mgr_tf.snapshot()["metrics"]["entered_tranches"] == 1
    # Reduce balance so avail = $1.20: Avail/2 = $0.60 < $0.88 (1 lot), BUT Total Avail = $1.20 >= $0.88 (1 lot)!
    broker_tf.balance_usd = 2.20  # $2.20 - $1.00 T1 margin = $1.20 avail
    q_tf["C-BTC-90000-051226"].update({"mark_price": 440.0, "best_bid": 440.0, "best_ask": 440.0})
    q_tf["P-BTC-90000-051226"].update({"mark_price": 440.0, "best_bid": 440.0, "best_ask": 440.0})
    s_tf = mgr_tf.tick()
    assert s_tf["metrics"]["entered_tranches"] == 2, f"Expected T2 placed using Total Avail! Got {s_tf}"
    assert s_tf["metrics"]["tranches"][1]["lots"] == 1
    assert s_tf["metrics"]["tranches"][1]["allocation_divisor"] == 1
    assert s_tf["metrics"]["tranches"][1]["total_funds_fallback"] is True
    assert s_tf["entries_complete"] is True
    assert s_tf["entries_complete_reason"] == "TOTAL_FUNDS_DEPLOYED"
    assert s_tf["metrics"]["sl_enabled"] is True, "SL must activate immediately after total-funds fallback order!"
    assert s_tf["status"] == "ENTRIES_COMPLETE"

    # 4B. INSUFFICIENT TOTAL FUNDS ON TRANCHE 2 -> Even Total Avail < 1 lot -> Entries deemed COMPLETE & SL UNLOCKED!
    mgr_if, broker_if, q_if, _ = make_env(initial_usd=3.0)
    # T1 budget = $3/3 = $1.00 -> buys 1 lot @ combined $1000 ($1.00 cost), leaving $2.00 avail.
    mgr_if.start(
        {
            "mode": "paper",
            "call_symbol": "C-BTC-90000-051226",
            "put_symbol": "P-BTC-90000-051226",
            "contract_value": 0.001,
            "max_tranches": 3,
            "ladder_step_pct": 10.0,
            "tp_mode": "pct",
            "tp_value": 50.0,
            "sl_mode": "pct",
            "sl_value": 20.0,
            "fee_buffer_pct": 0.0,
        }
    )
    assert mgr_if.snapshot()["metrics"]["entered_tranches"] == 1
    # Spend remaining balance externally so even Total Avail ($0.50) < 1 lot ($0.88)
    broker_if.balance_usd = 1.5  # avail = $0.50 < $0.88 per lot
    q_if["C-BTC-90000-051226"].update({"mark_price": 440.0, "best_bid": 440.0, "best_ask": 440.0})
    q_if["P-BTC-90000-051226"].update({"mark_price": 440.0, "best_bid": 440.0, "best_ask": 440.0})
    s_if = mgr_if.tick()
    assert s_if["entries_complete"] is True, "Insufficient total funds on T2 must deem entries COMPLETE!"
    assert s_if["entries_complete_reason"] == "INSUFFICIENT_FUNDS"
    assert s_if["metrics"]["sl_enabled"] is True, "SL must auto-enable once insufficient funds completes entries!"
    assert s_if["status"] == "ENTRIES_COMPLETE"
    # Now drop past -20% SL (to 750) -> SL MUST trigger!
    q_if["C-BTC-90000-051226"].update({"mark_price": 375.0, "best_bid": 375.0, "best_ask": 375.0})
    q_if["P-BTC-90000-051226"].update({"mark_price": 375.0, "best_bid": 375.0, "best_ask": 375.0})
    assert mgr_if.tick()["status"] == "EXITED_SL"

    # 5. FORCE EXIT while SL is locked + ENTRY SPREAD wait + SELL Strangle
    mgr_fe, broker_fe, q_fe, _ = make_env(initial_usd=5000.0)
    s_wait = mgr_fe.start(
        {
            "mode": "paper",
            "strategy_type": "strangle",
            "side": "sell",
            "call_symbol": "C-BTC-92000-051226",
            "put_symbol": "P-BTC-88000-051226",
            "contract_value": 0.001,
            "entry_spread": 520.0,   # Live SELL combined bid is 248+248=496 < 520 -> MUST WAIT!
            "max_tranches": 3,
            "ladder_step_pct": 10.0,
            "tp_mode": "pct",
            "tp_value": 20.0,
            "sl_mode": "pct",
            "sl_value": 25.0,
            "fee_buffer_pct": 0.0,
            "auto_reenter": True,
        }
    )
    assert s_wait["status"] == "ARMED_WAITING_T1" and s_wait["metrics"]["entered_tranches"] == 0
    # Combined rises to 530 (>= 520) -> SELL Strangle Tranche 1 enters!
    q_fe["C-BTC-92000-051226"].update({"mark_price": 265.0, "best_bid": 265.0, "best_ask": 266.0})
    q_fe["P-BTC-88000-051226"].update({"mark_price": 265.0, "best_bid": 265.0, "best_ask": 266.0})
    s_ent = mgr_fe.tick()
    assert s_ent["status"] == "LADDERING" and s_ent["metrics"]["entered_tranches"] == 1
    assert s_ent["metrics"]["sl_enabled"] is False
    # Verify exact Target Spread & SL Spread for SELL Strangle (avg=530: TP -20% = 424.0, SL +25% = 662.5)
    assert abs(s_ent["metrics"]["target_spread_px"] - 424.0) < 1e-6, f"Expected SELL TP spread 424.0, got {s_ent['metrics']['target_spread_px']}"
    assert abs(s_ent["metrics"]["sl_spread_px"] - 662.5) < 1e-6, f"Expected SELL SL spread 662.5, got {s_ent['metrics']['sl_spread_px']}"
    # Force exit while SL is locked -> MUST close immediately AND NEVER auto re-enter!
    s_force = mgr_fe.force_exit()
    assert s_force["status"] == "EXITED_MANUAL"
    assert s_force["running"] is False
    assert len(broker_fe.snapshot()["positions"]) == 0

    # 6. PARTIAL-EXIT FAILURE & PERSISTENT EXITING_RETRY RECOVERY + AUTO RE-ENTRY AT PREVAILING SPOT!
    import tempfile, os
    broker_r = PaperTradingBroker(initial_balance_usd=3000.0)
    q_r = {
        "C-BTC-90000-051226": {"mark_price": 500.0, "best_bid": 500.0, "best_ask": 500.0, "spot_price": 90000.0},
        "P-BTC-90000-051226": {"mark_price": 500.0, "best_bid": 500.0, "best_ask": 500.0, "spot_price": 90000.0},
        "C-BTC-84000-051226": {"mark_price": 450.0, "best_bid": 450.0, "best_ask": 450.0, "spot_price": 84000.0},
        "P-BTC-84000-051226": {"mark_price": 450.0, "best_bid": 450.0, "best_ask": 450.0, "spot_price": 84000.0},
    }
    fail_put_exit_left = {"count": 3}  # Fail initial + 2 quick retries on Put exit to force EXITING_RETRY!

    def get_open_sz(_mode, sym):
        return sum(int(abs(p["size"])) for p in broker_r.snapshot()["positions"] if p["symbol"] == sym)

    def place_mkt_r(_mode, sym, side, lots, ref_px, reduce_only=False):
        if reduce_only and sym == "P-BTC-90000-051226" and fail_put_exit_left["count"] > 0:
            fail_put_exit_left["count"] -= 1
            return {"success": False, "error": {"code": "NETWORK_ERROR", "message": "Simulated sleep/network drop"}}
        return broker_r.place_order(
            {"symbol": sym, "side": side, "order_type": "market_order", "size": lots, "leverage": 1, "contract_value": 0.001, "reduce_only": reduce_only},
            ref_px,
        )

    def resolve_fresh_r(prev_cfg):
        return {
            "call_symbol": "C-BTC-84000-051226",
            "put_symbol": "P-BTC-84000-051226",
            "call_strike": 84000.0,
            "put_strike": 84000.0,
            "settlement_time": prev_cfg.settlement_time,
            "expiry_bucket": prev_cfg.expiry_bucket,
            "contract_value": 0.001,
            "tick_size": 0.1,
            "initial_margin_pct": 1.0,
            "spot_price": 84000.0,
        }

    with tempfile.TemporaryDirectory() as td:
        st_file = os.path.join(td, "opt_state.json")
        mgr_r = OptionsSpreadStrategyManager(
            get_quote_fn=lambda sym: dict(q_r[sym]),
            get_available_balance_fn=lambda _m: float(broker_r.snapshot()["balance_summary"]["available_balance"]),
            place_market_order_fn=place_mkt_r,
            get_spot_price_fn=lambda _u: 84000.0,
            get_leg_open_size_fn=get_open_sz,
            resolve_fresh_legs_fn=resolve_fresh_r,
            state_file=st_file,
        )
        s0 = mgr_r.start(
            {
                "mode": "paper",
                "call_symbol": "C-BTC-90000-051226",
                "put_symbol": "P-BTC-90000-051226",
                "contract_value": 0.001,
                "max_tranches": 3,
                "tp_mode": "pct",
                "tp_value": 20.0,
                "sl_mode": "pct",
                "sl_value": 25.0,
                "fee_buffer_pct": 0.0,
                "auto_reenter": True,
            }
        )
        # BUY Straddle avg=1000: TP +20% = 1200.0, SL -25% = 750.0
        assert abs(s0["metrics"]["target_spread_px"] - 1200.0) < 1e-6
        assert abs(s0["metrics"]["sl_spread_px"] - 750.0) < 1e-6

        # Live rule modification while active: change TP to 15% & SL to 18% -> Target/SL spreads must update immediately!
        s_upd = mgr_r.update_live_settings({"scope": "running", "tp_value": 15.0, "sl_value": 18.0, "ladder_step_pct": 12.0})
        assert abs(s_upd["metrics"]["target_spread_px"] - 1150.0) < 1e-6
        assert abs(s_upd["metrics"]["sl_spread_px"] - 820.0) < 1e-6
        assert abs(s_upd["metrics"]["next_tranche_trigger"] - 880.0) < 1e-6
        # Restore TP 20% / SL 25% for remaining recovery/re-entry assertions
        mgr_r.update_live_settings({"scope": "running", "tp_value": 20.0, "sl_value": 25.0, "ladder_step_pct": 10.0})

        # Test state persistence recovery BEFORE exit
        mgr_reloaded = OptionsSpreadStrategyManager(
            get_quote_fn=lambda sym: dict(q_r[sym]),
            get_available_balance_fn=lambda _m: float(broker_r.snapshot()["balance_summary"]["available_balance"]),
            place_market_order_fn=place_mkt_r,
            get_spot_price_fn=lambda _u: 84000.0,
            get_leg_open_size_fn=get_open_sz,
            resolve_fresh_legs_fn=resolve_fresh_r,
            state_file=st_file,
        )
        assert mgr_reloaded.running is True and len(mgr_reloaded.tranches) == 1
        assert mgr_reloaded.config.call_symbol == "C-BTC-90000-051226"

        # Trigger +20% TP while Put exit is failing -> Call closes, Put stays open -> MUST enter EXITING_RETRY!
        q_r["C-BTC-90000-051226"].update({"mark_price": 200.0, "best_bid": 200.0, "best_ask": 200.0})
        q_r["P-BTC-90000-051226"].update({"mark_price": 1050.0, "best_bid": 1050.0, "best_ask": 1050.0})
        s_partial = mgr_reloaded.tick()
        assert s_partial["status"] == "EXITING_RETRY", f"Expected EXITING_RETRY when Put fails, got {s_partial['status']}"
        assert s_partial["running"] is True
        assert get_open_sz("paper", "C-BTC-90000-051226") == 0
        assert get_open_sz("paper", "P-BTC-90000-051226") == 1000

        # Next tick: network recovers -> Put closes automatically -> Cycle #1 finalized -> Auto Re-Enters Cycle #2 @ 84000!
        s_reentered = mgr_reloaded.tick()
        assert get_open_sz("paper", "P-BTC-90000-051226") == 0, "Put leg MUST be closed on retry!"
        assert s_reentered["cycle_no"] == 2, f"Expected auto re-entry into Cycle #2, got {s_reentered}"
        assert s_reentered["running"] is True and s_reentered["status"] == "LADDERING"
        assert s_reentered["config"]["call_symbol"] == "C-BTC-84000-051226"
        assert s_reentered["config"]["put_symbol"] == "P-BTC-84000-051226"
        assert len(s_reentered["cycle_history"]) == 1 and s_reentered["cycle_history"][0]["status_code"] == "EXITED_TP"
        assert s_reentered["metrics"]["entered_tranches"] == 1

    # 7. TRANSIENT PROXY CONNECTION LOSS ON 2ND LEG ENTRY (exact 12:48 scenario!) -> Retries Put & fills cleanly without unwinding Call!
    broker_t = PaperTradingBroker(initial_balance_usd=3000.0)
    q_t = {
        "C-BTC-90000-051226": {"mark_price": 500.0, "best_bid": 500.0, "best_ask": 500.0, "spot_price": 90000.0},
        "P-BTC-90000-051226": {"mark_price": 500.0, "best_bid": 500.0, "best_ask": 500.0, "spot_price": 90000.0},
    }
    put_drop_once = {"left": 1}

    def get_open_t(_mode, sym):
        return sum(int(abs(p["size"])) for p in broker_t.snapshot()["positions"] if p["symbol"] == sym)

    def place_mkt_t(_mode, sym, side, lots, ref_px, reduce_only=False):
        if not reduce_only and sym == "P-BTC-90000-051226" and put_drop_once["left"] > 0:
            put_drop_once["left"] -= 1
            return {
                "success": False,
                "status": 502,
                "error": {
                    "code": "HTTP_502",
                    "message": "Backend error: net/http: cannot rewind body after connection loss (tunnel api.india.delta.exchange:443)",
                },
            }
        return broker_t.place_order(
            {"symbol": sym, "side": side, "order_type": "market_order", "size": lots, "leverage": 1, "contract_value": 0.001, "reduce_only": reduce_only},
            ref_px,
        )

    mgr_t = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q_t[sym]),
        get_available_balance_fn=lambda _m: float(broker_t.snapshot()["balance_summary"]["available_balance"]),
        place_market_order_fn=place_mkt_t,
        get_spot_price_fn=lambda _u: 90000.0,
        get_leg_open_size_fn=get_open_t,
    )
    st_t = mgr_t.start(
        {
            "mode": "paper",
            "call_symbol": "C-BTC-90000-051226",
            "put_symbol": "P-BTC-90000-051226",
            "contract_value": 0.001,
            "max_tranches": 3,
            "fee_buffer_pct": 0.0,
        }
    )
    assert st_t["metrics"]["entered_tranches"] == 1, f"Expected Put transient drop to recover on retry! Got {st_t}"
    assert get_open_t("paper", "C-BTC-90000-051226") == 1000 and get_open_t("paper", "P-BTC-90000-051226") == 1000

    # 8. BID/ASK vs LTP PRICING BASIS (Ask for Buy, Bid for Sell; live toggle to LTP and back) + STRATEGY GREEKS
    broker_p = PaperTradingBroker(initial_balance_usd=3000.0)
    q_p = {
        "C-BTC-90000-051226": {
            "best_bid": 490.0, "best_ask": 510.0, "close": 500.0, "mark_price": 502.0, "spot_price": 90000.0,
            "greeks": {"delta": 0.54, "gamma": 0.00008, "theta": -130.0, "vega": 28.0},
        },
        "P-BTC-90000-051226": {
            "best_bid": 480.0, "best_ask": 500.0, "close": 495.0, "mark_price": 493.0, "spot_price": 90000.0,
            "greeks": {"delta": -0.46, "gamma": 0.00007, "theta": -120.0, "vega": 28.0},
        },
    }
    mgr_p = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q_p[sym]),
        get_available_balance_fn=lambda _m: float(broker_p.snapshot()["balance_summary"]["available_balance"]),
        place_market_order_fn=lambda _m, sym, side, lots, px, ro=False: broker_p.place_order(
            {"symbol": sym, "side": side, "order_type": "market_order", "size": lots, "leverage": 1, "contract_value": 0.001, "reduce_only": ro},
            px,
        ),
        get_spot_price_fn=lambda _u: 90000.0,
    )
    sp1 = mgr_p.start(
        {
            "mode": "paper",
            "side": "buy",
            "call_symbol": "C-BTC-90000-051226",
            "put_symbol": "P-BTC-90000-051226",
            "contract_value": 0.001,
            "max_tranches": 3,
            "price_source": "bid_ask",
            "fee_buffer_pct": 0.0,
        }
    )
    # BUY in bid_ask mode: Entry = Ask+Ask (510+500 = 1010), Live/Exit = Bid+Bid (490+480 = 970)
    assert abs(sp1["metrics"]["avg_combined_entry"] - 1010.0) < 1e-6, f"Expected BUY Ask entry 1010, got {sp1['metrics']['avg_combined_entry']}"
    assert abs(sp1["metrics"]["live_combined_px"] - 970.0) < 1e-6, f"Expected BUY Bid exit 970, got {sp1['metrics']['live_combined_px']}"
    assert sp1["metrics"]["entry_px_basis"] == "ASK" and sp1["metrics"]["exit_px_basis"] == "BID"

    # Toggle live to LTP: Live/Exit = close+close (500+495 = 995)
    sp_ltp = mgr_p.update_live_settings({"scope": "running", "price_source": "ltp"})
    assert abs(sp_ltp["metrics"]["live_combined_px"] - 995.0) < 1e-6, f"Expected LTP live 995, got {sp_ltp['metrics']['live_combined_px']}"
    assert sp_ltp["metrics"]["entry_px_basis"] == "LTP" and sp_ltp["metrics"]["exit_px_basis"] == "LTP"

    # Toggle back to BID/ASK: Live/Exit immediately returns to Bid+Bid (970)
    sp_ba = mgr_p.update_live_settings({"scope": "running", "price_source": "bid_ask"})
    assert abs(sp_ba["metrics"]["live_combined_px"] - 970.0) < 1e-6
    # Verify Strategy Greeks (unit_delta=+0.08, unit_gamma=+0.00015, unit_theta=-250.0, scaled by lots*0.001)
    g_ba = sp_ba["metrics"]["greeks"]
    assert g_ba["available"] is True
    assert abs(g_ba["unit_delta"] - 0.08) < 1e-6
    assert abs(g_ba["unit_gamma"] - 0.00015) < 1e-8
    assert abs(g_ba["unit_theta"] - (-250.0)) < 1e-6
    scale_ba = sp_ba["metrics"]["total_lots"] * 0.001
    assert abs(g_ba["pos_delta"] - (0.08 * scale_ba)) < 1e-6
    assert abs(g_ba["pos_theta"] - (-250.0 * scale_ba)) < 1e-4

    # 9. SHORT LEVERAGE (1x..200x) EXACT MARGIN SIZING, LIVE LEVERAGE APPLICATION & EVENT LOGS
    lev_calls = []
    lev_cap = {"max": 200, "reject_msg": ""}
    broker_sl = PaperTradingBroker(initial_balance_usd=270.0)
    q_sl = {
        "C-BTC-50000-121226": {"best_bid": 2000.0, "best_ask": 2010.0, "mark_price": 2005.0, "spot_price": 50000.0},
        "P-BTC-50000-121226": {"best_bid": 2000.0, "best_ask": 2010.0, "mark_price": 2005.0, "spot_price": 50000.0},
    }

    def set_lev_mock(mode, sym, lev):
        eff = min(lev_cap["max"], int(lev))
        lev_calls.append((mode, sym, lev, eff))
        if lev_cap["reject_msg"]:
            return {"ok": False, "leverage": eff, "error": lev_cap["reject_msg"]}
        return {"ok": True, "leverage": eff, "max_leverage": lev_cap["max"]}

    with tempfile.TemporaryDirectory() as td_lev:
        lev_state_file = os.path.join(td_lev, "opt_lev_state.json")
        mgr_sl = OptionsSpreadStrategyManager(
            get_quote_fn=lambda sym: dict(q_sl[sym]),
            get_available_balance_fn=lambda _m: float(broker_sl.snapshot()["balance_summary"]["available_balance"]),
            place_market_order_fn=lambda _m, sym, side, lots, px, ro=False: broker_sl.place_order(
                {"symbol": sym, "side": side, "order_type": "market_order", "size": lots, "leverage": 200, "contract_value": 0.001, "reduce_only": ro},
                px,
            ),
            get_spot_price_fn=lambda _u: 50000.0,
            set_leverage_fn=set_lev_mock,
            state_file=lev_state_file,
        )
        # 200x Short Straddle: margin/lot = (2*50000*0.001/200) + (4000*0.001) = 0.5 + 4.0 = $4.50/lot.
        # T1 Budget = 270 / 3 = $90 -> exactly 20 spread lots!
        s_lev200 = mgr_sl.start(
            {
                "mode": "paper",
                "side": "sell",
                "strategy_type": "straddle",
                "call_symbol": "C-BTC-50000-121226",
                "put_symbol": "P-BTC-50000-121226",
                "contract_value": 0.001,
                "max_tranches": 3,
                "leverage": 250,  # Should clamp to 200
                "fee_buffer_pct": 0.0,
            }
        )
        assert s_lev200["config"]["leverage"] == 200, f"Expected clamped leverage 200, got {s_lev200['config']['leverage']}"
        assert s_lev200["metrics"]["total_lots"] == 20, f"Expected 20 lots @ $4.50/lot margin for $90 budget, got {s_lev200['metrics']['total_lots']}"
        assert ("paper", "C-BTC-50000-121226", 200, 200) in lev_calls and ("paper", "P-BTC-50000-121226", 200, 200) in lev_calls
        start_logs = [l for l in s_lev200["logs"] if l["event"] == "START"]
        assert start_logs and "Lev 200x" in start_logs[0]["message"], f"START log missing Lev 200x: {start_logs}"

        # Live leverage update 200x -> 50x: pushes to both legs, updates config, writes SETTINGS event log & persists to disk!
        lev_calls.clear()
        s_lev50 = mgr_sl.update_live_settings({"leverage": 50})
        assert s_lev50["config"]["leverage"] == 50
        assert ("paper", "C-BTC-50000-121226", 50, 50) in lev_calls and ("paper", "P-BTC-50000-121226", 50, 50) in lev_calls
        assert s_lev50["logs"][0]["event"] == "SETTINGS" and "Short Leverage 50x" in s_lev50["logs"][0]["message"], f"Unexpected log: {s_lev50['logs'][0]}"
        # Margin per lot at 50x = (2*50000*0.001/50) + 4.0 = 2.0 + 4.0 = $6.00/lot
        assert abs(mgr_sl._cost_per_spread_lot(mgr_sl.config, {"combined_entry_px": 4000.0, "spot_price": 50000.0}) - 6.0) < 1e-6

        # Verify persisted JSON on disk captures leverage=50 and SETTINGS log
        import json as _json
        with open(lev_state_file, "r", encoding="utf-8") as fh:
            persisted = _json.load(fh)
        assert persisted["config"]["leverage"] == 50
        assert any(l["event"] == "SETTINGS" and "Short Leverage 50x" in l["message"] for l in persisted["logs"])

        # Live update 50x -> 200x on a 100x-capped contract -> logs capped 100x clearly
        lev_cap["max"] = 100
        s_cap = mgr_sl.update_live_settings({"leverage": 200})
        assert s_cap["config"]["leverage"] == 100
        assert s_cap["logs"][0]["event"] == "SETTINGS" and "Short Leverage 100x (capped at contract max)" in s_cap["logs"][0]["message"], f"Unexpected cap log: {s_cap['logs'][0]}"

        # Requesting 200x again while already at 100x cap -> logs clear explanation instead of misleading "updated: 100x"
        s_cap2 = mgr_sl.update_live_settings({"leverage": 200})
        assert s_cap2["config"]["leverage"] == 100
        assert s_cap2["logs"][0]["event"] == "SETTINGS" and "Short Leverage remains 100x" in s_cap2["logs"][0]["message"], f"Unexpected repeat-cap log: {s_cap2['logs'][0]}"

        # Exchange rejection on set_order_leverage -> logs LEVERAGE_WARN
        lev_cap["max"] = 200
        lev_cap["reject_msg"] = "insufficient margin for lower leverage"
        s_rej = mgr_sl.update_live_settings({"leverage": 25})
        assert any(l["event"] == "LEVERAGE_WARN" and "insufficient margin" in l["message"] for l in s_rej["logs"]), f"Expected LEVERAGE_WARN log: {s_rej['logs'][:4]}"

    # BUY always forces leverage = 1
    from options_strategy import OptionsStrategyConfig
    cfg_buy = OptionsStrategyConfig.from_dict({"side": "buy", "leverage": 200})
    assert cfg_buy.leverage == 1

    # 10. STRADDLE -> STRANGLE LIVE SWITCH QUEUES STRANGLE FOR NEXT AUTO RE-ENTRY (NEVER FALLS BACK TO STRADDLE!)
    cfg_str_custom = OptionsStrategyConfig.from_dict({"strategy_type": "strangle", "call_strike": 46000.0, "put_strike": 44000.0, "otm_pct": 0.0})
    assert cfg_str_custom.otm_pct > 0.0, f"Expected derived OTM% > 0 for custom Strangle strikes, got {cfg_str_custom.otm_pct}"

    broker_sw = PaperTradingBroker(initial_balance_usd=3000.0)
    q_sw = {
        "C-BTC-45000-161226": {"best_bid": 500.0, "best_ask": 505.0, "mark_price": 502.0, "spot_price": 45000.0},
        "P-BTC-45000-161226": {"best_bid": 500.0, "best_ask": 505.0, "mark_price": 502.0, "spot_price": 45000.0},
        "C-BTC-46000-161226": {"best_bid": 220.0, "best_ask": 225.0, "mark_price": 222.0, "spot_price": 45000.0},
        "P-BTC-44000-161226": {"best_bid": 210.0, "best_ask": 215.0, "mark_price": 212.0, "spot_price": 45000.0},
    }

    def resolve_sw(prev_cfg):
        eff_st = (prev_cfg.reenter_strategy_type or prev_cfg.strategy_type or "straddle").lower()
        eff_otm = prev_cfg.reenter_otm_pct if prev_cfg.reenter_otm_pct >= 0.0 else prev_cfg.otm_pct
        if eff_st == "strangle":
            return {
                "strategy_type": "strangle",
                "otm_pct": eff_otm or 2.0,
                "call_symbol": "C-BTC-46000-161226",
                "put_symbol": "P-BTC-44000-161226",
                "call_strike": 46000.0,
                "put_strike": 44000.0,
                "contract_value": 0.001,
                "spot_price": 45000.0,
            }
        return {
            "strategy_type": "straddle",
            "otm_pct": 0.0,
            "call_symbol": "C-BTC-45000-161226",
            "put_symbol": "P-BTC-45000-161226",
            "call_strike": 45000.0,
            "put_strike": 45000.0,
            "contract_value": 0.001,
            "spot_price": 45000.0,
        }

    mgr_sw = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q_sw[sym]),
        get_available_balance_fn=lambda _m: float(broker_sw.snapshot()["balance_summary"]["available_balance"]),
        place_market_order_fn=lambda _m, sym, side, lots, px, ro=False: broker_sw.place_order(
            {"symbol": sym, "side": side, "order_type": "market_order", "size": lots, "leverage": 200, "contract_value": 0.001, "reduce_only": ro},
            px,
        ),
        get_spot_price_fn=lambda _u: 45000.0,
        resolve_fresh_legs_fn=resolve_sw,
    )
    mgr_sw.start({
        "mode": "paper", "side": "sell", "strategy_type": "straddle",
        "call_symbol": "C-BTC-45000-161226", "put_symbol": "P-BTC-45000-161226",
        "call_strike": 45000.0, "put_strike": 45000.0,
        "contract_value": 0.001, "leverage": 200, "max_tranches": 2,
        "tp_mode": "pct", "tp_value": 20.0, "auto_reenter": True, "fee_buffer_pct": 0.0,
    })
    # While Straddle Cycle #1 is open, switch STRATEGY to STRANGLE (±2% OTM)
    s_q = mgr_sw.update_live_settings({"strategy_type": "strangle", "otm_pct": 2.0})
    assert s_q["config"]["strategy_type"] == "straddle"  # Current open position remains honestly labeled STRADDLE
    assert s_q["config"]["reenter_strategy_type"] == "strangle" and abs(s_q["config"]["reenter_otm_pct"] - 2.0) < 1e-6
    assert "Next Cycle STRANGLE (±2% OTM)" in s_q["logs"][0]["message"]

    # Trigger +20% TP on Cycle #1 SELL Straddle (entry 1000 -> exit ask drops to 780)
    q_sw["C-BTC-45000-161226"].update({"best_bid": 385.0, "best_ask": 390.0, "mark_price": 388.0})
    q_sw["P-BTC-45000-161226"].update({"best_bid": 385.0, "best_ask": 390.0, "mark_price": 388.0})
    s_next = mgr_sw.tick()
    assert s_next["cycle_no"] == 2
    assert s_next["config"]["strategy_type"] == "strangle", f"Expected Cycle #2 to auto re-enter as STRANGLE, got {s_next['config']}"
    assert s_next["config"]["call_symbol"] == "C-BTC-46000-161226" and s_next["config"]["put_symbol"] == "P-BTC-44000-161226"
    assert abs(s_next["config"]["otm_pct"] - 2.0) < 1e-6
    assert s_next["config"]["reenter_strategy_type"] == ""

    # 11. TRANSIENT BALANCE FETCH FAILURE (None) MUST NEVER STOP STRATEGY OR UNLOCK SL — RETRIES AUTOMATICALLY!
    broker_br = PaperTradingBroker(initial_balance_usd=25.0)
    q_br = {
        "C-BTC-45400-171226": {"best_bid": 120.0, "best_ask": 125.0, "mark_price": 122.0, "spot_price": 45000.0},
        "P-BTC-44400-171226": {"best_bid": 110.0, "best_ask": 115.0, "mark_price": 112.0, "spot_price": 45000.0},
    }
    bal_outage = {"down": True}

    def avail_flaky(_m):
        if bal_outage["down"]:
            return None  # Simulated transient API/sleep failure
        return float(broker_br.snapshot()["balance_summary"]["available_balance"])

    mgr_br = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q_br[sym]),
        get_available_balance_fn=avail_flaky,
        place_market_order_fn=lambda _m, sym, side, lots, px, ro=False: broker_br.place_order(
            {"symbol": sym, "side": side, "order_type": "market_order", "size": lots, "leverage": 200, "contract_value": 0.001, "reduce_only": ro},
            px,
        ),
        get_spot_price_fn=lambda _u: 45000.0,
    )
    # Start while balance API is down -> MUST remain running (ARMED_WAITING_T1) & log BALANCE_RETRY (NOT STOPPED!)
    s_down = mgr_br.start({
        "mode": "paper", "side": "sell", "strategy_type": "strangle", "expiry_bucket": "1dte",
        "call_symbol": "C-BTC-45400-171226", "put_symbol": "P-BTC-44400-171226",
        "call_strike": 45400.0, "put_strike": 44400.0,
        "contract_value": 0.001, "leverage": 200, "max_tranches": 2, "ladder_step_pct": 25.0,
        "tp_mode": "pct", "tp_value": 20.0, "sl_mode": "pct", "sl_value": 20.0, "fee_buffer_pct": 0.0,
    })
    assert s_down["running"] is True and s_down["status"] == "ARMED_WAITING_T1", f"Strategy must NOT stop on transient balance outage! Got {s_down}"
    assert s_down["metrics"]["entered_tranches"] == 0
    assert any(l["event"] == "BALANCE_RETRY" for l in s_down["logs"])

    # Network recovers -> next tick automatically enters Tranche 1!
    bal_outage["down"] = False
    s_rec = mgr_br.tick()
    assert s_rec["running"] is True and s_rec["status"] == "LADDERING" and s_rec["metrics"]["entered_tranches"] == 1
    assert s_rec["metrics"]["sl_enabled"] is False

    # Now simulate balance outage right when Tranche 2 triggers -> MUST NOT falsely complete entries or unlock SL!
    bal_outage["down"] = True
    q_br["C-BTC-45400-171226"].update({"best_bid": 160.0, "best_ask": 165.0})
    q_br["P-BTC-44400-171226"].update({"best_bid": 150.0, "best_ask": 155.0})  # comb=310 >= 230*1.25=287.5
    s_t2_down = mgr_br.tick()
    assert s_t2_down["running"] is True and s_t2_down["entries_complete"] is False and s_t2_down["metrics"]["sl_enabled"] is False

    # Network recovers -> Tranche 2 enters cleanly & unlocks SL!
    bal_outage["down"] = False
    s_t2_ok = mgr_br.tick()
    assert s_t2_ok["metrics"]["entered_tranches"] == 2 and s_t2_ok["entries_complete"] is True and s_t2_ok["metrics"]["sl_enabled"] is True

    # 12. 1 DTE EXPIRY BUCKET PRESERVATION ON AUTO RE-ENTRY (MUST ROLL TO CURRENT 1 DTE, NEVER DECAY TO 0 DTE!)
    from server import AppState
    dummy_state = object.__new__(AppState)

    class _FakeDelta:
        def __init__(self):
            self.calls = []

        def get_option_chain(self, underlying="BTC", expiry_bucket=None, settlement_time=None, force_refresh=False):
            self.calls.append((expiry_bucket, settlement_time))
            return {
                "spot_price": 45000.0,
                "selected_expiry": {"settlement_time": "2026-12-18T12:00:00Z", "bucket": "1dte"},
                "contract_spec": {"contract_value": 0.001, "tick_size": 0.1, "initial_margin": 0.5},
                "strikes": [
                    {"strike": 44400.0, "call": None, "put": {"symbol": "P-BTC-44400-181226", "strike": 44400.0, "contract_value": 0.001, "tick_size": 0.1}},
                    {"strike": 45400.0, "call": {"symbol": "C-BTC-45400-181226", "strike": 45400.0, "contract_value": 0.001, "tick_size": 0.1}, "put": None},
                ],
            }

    dummy_state.delta = _FakeDelta()
    prev_1dte = OptionsStrategyConfig.from_dict({
        "underlying": "BTC", "strategy_type": "strangle", "side": "sell",
        "expiry_bucket": "1dte", "settlement_time": "2026-12-16T12:00:00Z",  # Aged contract now < 24h!
        "otm_pct": 1.0, "call_strike": 45400.0, "put_strike": 44400.0,
    })
    fresh_1dte = dummy_state._opt_resolve_fresh_legs(prev_1dte)
    assert dummy_state.delta.calls[0] == ("1dte", None), f"Rolling 1 DTE must pass settlement_time=None, got {dummy_state.delta.calls}"
    assert fresh_1dte["expiry_bucket"] == "1dte"
    assert fresh_1dte["settlement_time"] == "2026-12-18T12:00:00Z"
    assert fresh_1dte["call_symbol"] == "C-BTC-45400-181226" and fresh_1dte["put_symbol"] == "P-BTC-44400-181226"

    # 13. CALL-ONLY UNWIND LOOP CIRCUIT BREAKER, EMPTY BOOK PRE-FLIGHT GUARD & <45-MIN EXPIRY CUTOFF
    # 13a) Exact incident: Call fills, Put returns IOC cancelled / error without "message" key -> unwind Call ONCE & HALT!
    broker_cb = PaperTradingBroker(initial_balance_usd=20.0)
    q_cb = {
        "C-BTC-44500-181226": {"best_bid": 55.0, "best_ask": 60.0, "mark_price": 57.0, "spot_price": 44500.0},
        "P-BTC-44500-181226": {"best_bid": 20.0, "best_ask": 24.0, "mark_price": 22.0, "spot_price": 44500.0},
    }
    cb_orders = []

    def place_cb(_m, sym, side, lots, px, ro=False):
        cb_orders.append((sym, side, lots, ro))
        if not ro and sym == "P-BTC-44500-181226":
            return {"success": False, "status": 400, "error": {"code": "immediate_or_cancel"}}
        return broker_cb.place_order(
            {"symbol": sym, "side": side, "order_type": "market_order", "size": lots, "leverage": 200, "contract_value": 0.001, "reduce_only": ro},
            px,
        )

    mgr_cb = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q_cb[sym]),
        get_available_balance_fn=lambda _m: float(broker_cb.snapshot()["balance_summary"]["available_balance"]),
        place_market_order_fn=place_cb,
        get_spot_price_fn=lambda _u: 44500.0,
    )
    s_cb = mgr_cb.start({
        "mode": "paper", "side": "sell", "strategy_type": "straddle", "expiry_bucket": "0dte",
        "call_symbol": "C-BTC-44500-181226", "put_symbol": "P-BTC-44500-181226",
        "call_strike": 44500.0, "put_strike": 44500.0,
        "contract_value": 0.001, "leverage": 200, "max_tranches": 1, "fee_buffer_pct": 0.0,
        "auto_resume_next_session": False,
    })
    assert s_cb["running"] is False and s_cb["status"] == "STOPPED" and s_cb["session"]["resume_ts"] == 0, f"Circuit breaker MUST stop after Call unwind! Got {s_cb}"
    assert any(l["event"] == "ENTRY_HALTED" for l in s_cb["logs"])
    assert any(l["event"] == "ORDER_ERROR" and "immediate_or_cancel" in l["message"] and "(None)" not in l["message"] for l in s_cb["logs"])
    orders_after_first = len(cb_orders)
    assert orders_after_first == 3, f"Expected exactly 1 Call sell + 1 Put reject + 1 Call unwind = 3 orders, got {cb_orders}"
    # 5 more ticks MUST place ZERO additional orders!
    for _ in range(5):
        mgr_cb.tick()
    assert len(cb_orders) == orders_after_first, "Circuit breaker failed — additional orders placed after halt!"
    assert len(broker_cb.snapshot()["positions"]) == 0

    # 13b) Empty Put bid book pre-flight guard -> ZERO Call orders placed!
    cb_orders.clear()
    q_cb["P-BTC-44500-181226"]["best_bid"] = 0.0
    s_liq = mgr_cb.start({
        "mode": "paper", "side": "sell", "strategy_type": "straddle", "expiry_bucket": "0dte",
        "call_symbol": "C-BTC-44500-181226", "put_symbol": "P-BTC-44500-181226",
        "call_strike": 44500.0, "put_strike": 44500.0,
        "contract_value": 0.001, "leverage": 200, "max_tranches": 1, "fee_buffer_pct": 0.0,
    })
    assert len(cb_orders) == 0, f"Must place ZERO Call orders when Put BID=0! Got {cb_orders}"
    assert any(l["event"] == "LIQUIDITY_WAIT" for l in s_liq["logs"])

    # 13c) Auto Re-Entry < 45 min expiry cutoff rolls forward to next expiry!
    class _FakeExpiringDelta:
        def __init__(self):
            self.calls = []

        def get_option_chain(self, underlying="BTC", expiry_bucket=None, settlement_time=None, force_refresh=False):
            self.calls.append((expiry_bucket, settlement_time))
            if settlement_time == "2026-12-19T12:00:00Z":
                return {
                    "spot_price": 44500.0,
                    "selected_expiry": {"settlement_time": "2026-12-19T12:00:00Z", "bucket": "1dte", "dte_hours": 24.4},
                    "expiries": [{"settlement_time": "2026-12-19T12:00:00Z", "bucket": "1dte", "dte_hours": 24.4}],
                    "contract_spec": {"contract_value": 0.001, "tick_size": 0.1, "initial_margin": 0.5},
                    "strikes": [{"strike": 44500.0, "call": {"symbol": "C-BTC-44500-191226", "strike": 44500.0}, "put": {"symbol": "P-BTC-44500-191226", "strike": 44500.0}}],
                }
            return {
                "spot_price": 44500.0,
                "selected_expiry": {"settlement_time": "2026-12-18T12:00:00Z", "bucket": "0dte", "dte_hours": 0.43},
                "expiries": [
                    {"settlement_time": "2026-12-18T12:00:00Z", "bucket": "0dte", "dte_hours": 0.43},
                    {"settlement_time": "2026-12-19T12:00:00Z", "bucket": "1dte", "dte_hours": 24.4},
                ],
                "contract_spec": {"contract_value": 0.001, "tick_size": 0.1, "initial_margin": 0.5},
                "strikes": [{"strike": 44500.0, "call": {"symbol": "C-BTC-44500-181226", "strike": 44500.0}, "put": {"symbol": "P-BTC-44500-181226", "strike": 44500.0}}],
            }

    dummy_state.delta = _FakeExpiringDelta()
    prev_0dte = OptionsStrategyConfig.from_dict({
        "underlying": "BTC", "strategy_type": "straddle", "side": "sell",
        "expiry_bucket": "0dte", "settlement_time": "2026-12-18T12:00:00Z",
    })
    fresh_rolled = dummy_state._opt_resolve_fresh_legs(prev_0dte)
    assert fresh_rolled["call_symbol"] == "C-BTC-44500-191226" and fresh_rolled["put_symbol"] == "P-BTC-44500-191226", f"Expected roll past <45min expiring contract, got {fresh_rolled}"

    # 14. TRAILING STOP LOSS (MONOTONIC PROFIT LOCK ON PULLBACK) & DAILY BTC SESSION (5:30 PM–5:30 PM IST) MAX SL + 5:31 PM AUTO-START
    import datetime as _dt
    from options_strategy import IST_TZ, get_btc_session_info

    # Verify BTC 5:30 PM -> 5:30 PM IST session window math
    t_2200 = _dt.datetime(2026, 12, 18, 22, 0, 0, tzinfo=IST_TZ).timestamp()
    t_next_1000 = _dt.datetime(2026, 12, 19, 10, 0, 0, tzinfo=IST_TZ).timestamp()
    t_next_1731 = _dt.datetime(2026, 12, 19, 17, 31, 0, tzinfo=IST_TZ).timestamp()
    si_1 = get_btc_session_info(t_2200)
    si_2 = get_btc_session_info(t_next_1000)
    assert si_1["session_id"] == "2026-12-18" and si_2["session_id"] == "2026-12-18"
    assert si_1["next_resume_ts"] == int(t_next_1731) and si_2["next_resume_ts"] == int(t_next_1731)

    sim_clock = {"now": t_2200}
    broker_tsl = PaperTradingBroker(initial_balance_usd=200.0)
    q_tsl = {
        "C-BTC-45000-191226": {"best_bid": 500.0, "best_ask": 500.0, "mark_price": 500.0, "spot_price": 45000.0},
        "P-BTC-45000-191226": {"best_bid": 500.0, "best_ask": 500.0, "mark_price": 500.0, "spot_price": 45000.0},
    }

    def resolve_tsl(prev_cfg):
        return {
            "strategy_type": prev_cfg.strategy_type,
            "otm_pct": prev_cfg.otm_pct,
            "call_symbol": "C-BTC-45000-191226",
            "put_symbol": "P-BTC-45000-191226",
            "call_strike": 45000.0,
            "put_strike": 45000.0,
            "contract_value": 0.001,
            "spot_price": 45000.0,
        }

    mgr_tsl = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q_tsl[sym]),
        get_available_balance_fn=lambda _m: float(broker_tsl.snapshot()["balance_summary"]["available_balance"]),
        place_market_order_fn=lambda _m, sym, side, lots, px, ro=False: broker_tsl.place_order(
            {"symbol": sym, "side": side, "order_type": "market_order", "size": lots, "leverage": 200, "contract_value": 0.001, "reduce_only": ro},
            px,
        ),
        get_spot_price_fn=lambda _u: 45000.0,
        resolve_fresh_legs_fn=resolve_tsl,
        now_fn=lambda: sim_clock["now"],
    )
    # 14a) Trailing SL: Short Straddle @ 1000, Arm @ +10%, Trail 5%
    mgr_tsl.start({
        "mode": "paper", "side": "sell", "strategy_type": "straddle", "expiry_bucket": "0dte",
        "call_symbol": "C-BTC-45000-191226", "put_symbol": "P-BTC-45000-191226",
        "call_strike": 45000.0, "put_strike": 45000.0,
        "contract_value": 0.001, "leverage": 200, "max_tranches": 1,
        "tp_mode": "pct", "tp_value": 80.0, "sl_mode": "pct", "sl_value": 30.0,
        "tsl_enabled": True, "tsl_activate_pct": 10.0, "tsl_trail_pct": 5.0,
        "max_session_sls": 2, "auto_resume_next_session": True, "auto_reenter": True, "fee_buffer_pct": 0.0,
    })
    # Profit reaches +12% (comb=880) -> TSL ARMS & locks +7% (tsl_spread=930)
    q_tsl["C-BTC-45000-191226"].update({"best_bid": 440.0, "best_ask": 440.0, "mark_price": 440.0})
    q_tsl["P-BTC-45000-191226"].update({"best_bid": 440.0, "best_ask": 440.0, "mark_price": 440.0})
    s_arm = mgr_tsl.tick()
    assert s_arm["metrics"]["tsl_active"] is True
    assert abs(s_arm["metrics"]["peak_pnl_pct"] - 12.0) < 1e-6
    assert abs(s_arm["metrics"]["trailing_sl_pnl_pct"] - 7.0) < 1e-6
    assert abs(s_arm["metrics"]["tsl_spread_px"] - 930.0) < 1e-6

    # Profit climbs to +28% (comb=720) -> TSL trails up & locks +23% (tsl_spread=770)
    q_tsl["C-BTC-45000-191226"].update({"best_bid": 360.0, "best_ask": 360.0, "mark_price": 360.0})
    q_tsl["P-BTC-45000-191226"].update({"best_bid": 360.0, "best_ask": 360.0, "mark_price": 360.0})
    s_pk = mgr_tsl.tick()
    assert abs(s_pk["metrics"]["peak_pnl_pct"] - 28.0) < 1e-6
    assert abs(s_pk["metrics"]["trailing_sl_pnl_pct"] - 23.0) < 1e-6
    assert abs(s_pk["metrics"]["tsl_spread_px"] - 770.0) < 1e-6

    # Pullback to +22% (comb=780) -> EXITED_TSL locks profit, does NOT increment session SL count, auto re-enters Cycle #2!
    q_tsl["C-BTC-45000-191226"].update({"best_bid": 390.0, "best_ask": 390.0, "mark_price": 390.0})
    q_tsl["P-BTC-45000-191226"].update({"best_bid": 390.0, "best_ask": 390.0, "mark_price": 390.0})
    s_tsl_exit = mgr_tsl.tick()
    assert s_tsl_exit["cycle_no"] == 2 and s_tsl_exit["running"] is True
    assert s_tsl_exit["cycle_history"][0]["status_code"] == "EXITED_TSL"
    assert s_tsl_exit["cycle_history"][0]["realized_pnl_usd"] > 0
    assert s_tsl_exit["session"]["sl_count"] == 0, "Profit-locking TSL must NOT count against Daily Max SL limit!"
    assert s_tsl_exit["metrics"]["tsl_active"] is False

    # 14b) Daily Session SL Limit (max_session_sls = 2):
    # Hit SL #1 on Cycle #2 (entry 780 -> loss -35% @ comb 1060) -> sl_count=1, still auto re-enters Cycle #3!
    q_tsl["C-BTC-45000-191226"].update({"best_bid": 530.0, "best_ask": 530.0, "mark_price": 530.0})
    q_tsl["P-BTC-45000-191226"].update({"best_bid": 530.0, "best_ask": 530.0, "mark_price": 530.0})
    s_sl1 = mgr_tsl.tick()
    assert s_sl1["session"]["sl_count"] == 1 and s_sl1["cycle_no"] == 3 and s_sl1["running"] is True

    # Hit SL #2 on Cycle #3 (entry 1060 -> loss -35% @ comb 1440) -> sl_count=2 == max_session_sls -> PAUSED_SESSION_SL!
    q_tsl["C-BTC-45000-191226"].update({"best_bid": 720.0, "best_ask": 720.0, "mark_price": 720.0})
    q_tsl["P-BTC-45000-191226"].update({"best_bid": 720.0, "best_ask": 720.0, "mark_price": 720.0})
    s_sl2 = mgr_tsl.tick()
    assert s_sl2["session"]["sl_count"] == 2
    assert s_sl2["status"] == "PAUSED_SESSION_SL" and s_sl2["running"] is False
    assert s_sl2["metrics"]["tranches"] == [] and s_sl2["metrics"]["total_lots"] == 0 and s_sl2["metrics"]["combined_pnl_usd"] == 0.0
    assert s_sl2["session"]["resume_ts"] == int(t_next_1731)
    assert any(l["event"] == "SESSION_SL_LIMIT" for l in s_sl2["logs"])

    # Still paused at 19 Dec 17:30:30 IST (30s before 5:31 PM IST)
    sim_clock["now"] = t_next_1731 - 30
    s_pre = mgr_tsl.tick()
    assert s_pre["status"] == "PAUSED_SESSION_SL" and s_pre["running"] is False

    # Reaches 19 Dec 17:31:05 IST -> AUTO-STARTS fresh session Cycle #4 with sl_count reset to 0!
    sim_clock["now"] = t_next_1731 + 5
    s_resumed = mgr_tsl.tick()
    assert s_resumed["running"] is True and s_resumed["cycle_no"] == 4
    assert s_resumed["session"]["session_id"] == "2026-12-19"
    assert s_resumed["session"]["sl_count"] == 0
    assert any(l["event"] == "SESSION_AUTO_START" for l in s_resumed["logs"])

    # 14c) Two-Phase Trailing SL invariant (SL = 25%, START +% = 0, DROP % = 5):
    #   Phase 1 (0% < peak < 5%): regular SL trails up 1:1 (-25% -> -22% at +3% peak), respects SL lock, EXITED_SL if hit.
    #   Phase 2 (profit >= 5%): switches to Profit-Lock TSL (0% cost-to-cost at +5%, +4% at +9%), EXITED_TSL on pullback.
    q_tsl2 = {
        "C-BTC-45000-191226": {"best_bid": 500.0, "best_ask": 500.0, "mark_price": 500.0, "spot_price": 45000.0},
        "P-BTC-45000-191226": {"best_bid": 500.0, "best_ask": 500.0, "mark_price": 500.0, "spot_price": 45000.0},
    }
    broker_tsl2 = PaperTradingBroker(initial_balance_usd=5000.0)
    mgr_tsl2 = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q_tsl2[sym]),
        get_available_balance_fn=lambda _m: float(broker_tsl2.snapshot()["balance_summary"]["available_balance"]),
        place_market_order_fn=lambda _m, sym, side, lots, px, ro=False: broker_tsl2.place_order(
            {"symbol": sym, "side": side, "order_type": "market_order", "size": lots, "leverage": 200, "contract_value": 0.001, "reduce_only": ro},
            px,
        ),
        get_spot_price_fn=lambda _u: 45000.0,
        resolve_fresh_legs_fn=None,
    )
    mgr_tsl2.start({
        "mode": "paper", "side": "buy", "strategy_type": "straddle", "expiry_bucket": "0dte",
        "call_symbol": "C-BTC-45000-191226", "put_symbol": "P-BTC-45000-191226",
        "call_strike": 45000.0, "put_strike": 45000.0,
        "contract_value": 0.001, "max_tranches": 1,
        "tp_mode": "pct", "tp_value": 80.0, "sl_mode": "pct", "sl_value": 25.0,
        "tsl_enabled": True, "tsl_activate_pct": 0.0, "tsl_trail_pct": 5.0,
        "max_session_sls": 2, "auto_reenter": False, "fee_buffer_pct": 0.0,
    })
    assert mgr_tsl2.snapshot()["metrics"]["tsl_effective_activate_pct"] == 5.0
    # At +3.0% profit (< 5% DROP %) -> Phase 1 active (-25% + 3% = -22%), Phase 2 still disarmed!
    q_tsl2["C-BTC-45000-191226"].update({"best_bid": 515.0, "best_ask": 515.0, "mark_price": 515.0})
    q_tsl2["P-BTC-45000-191226"].update({"best_bid": 515.0, "best_ask": 515.0, "mark_price": 515.0})
    s_3pct = mgr_tsl2.tick()
    assert s_3pct["metrics"]["tsl_active"] is False and s_3pct["metrics"]["trailing_sl_pnl_pct"] is None
    assert s_3pct["metrics"]["sl_trailed_active"] is True
    assert abs(s_3pct["metrics"]["effective_sl_pnl_pct"] - (-22.0)) < 1e-6
    assert abs(s_3pct["metrics"]["effective_sl_spread_px"] - 780.0) < 1e-6
    # Dropping back to -2.0% MUST NOT exit (trailed SL is -22%, NOT -2%)
    q_tsl2["C-BTC-45000-191226"].update({"best_bid": 490.0, "best_ask": 490.0, "mark_price": 490.0})
    q_tsl2["P-BTC-45000-191226"].update({"best_bid": 490.0, "best_ask": 490.0, "mark_price": 490.0})
    s_m2 = mgr_tsl2.tick()
    assert s_m2["status"] == "ENTRIES_COMPLETE" and s_m2["metrics"]["sl_trailed_active"] is True
    # Dropping to -22.5% (worse than trailed -22%, still above original -25%) triggers EXITED_SL!
    q_tsl2["C-BTC-45000-191226"].update({"best_bid": 387.5, "best_ask": 387.5, "mark_price": 387.5})
    q_tsl2["P-BTC-45000-191226"].update({"best_bid": 387.5, "best_ask": 387.5, "mark_price": 387.5})
    s_p1_exit = mgr_tsl2.tick()
    assert s_p1_exit["status"] == "EXITED_SL" and s_p1_exit["session"]["sl_count"] == 1

    # Fresh position: Phase 1 respects SL lock while laddering (1/2 tranches)
    q_tsl2["C-BTC-45000-191226"].update({"best_bid": 500.0, "best_ask": 500.0, "mark_price": 500.0})
    q_tsl2["P-BTC-45000-191226"].update({"best_bid": 500.0, "best_ask": 500.0, "mark_price": 500.0})
    mgr_tsl2.start({
        "mode": "paper", "side": "buy", "strategy_type": "straddle", "expiry_bucket": "0dte",
        "call_symbol": "C-BTC-45000-191226", "put_symbol": "P-BTC-45000-191226",
        "call_strike": 45000.0, "put_strike": 45000.0,
        "contract_value": 0.001, "max_tranches": 2, "ladder_step_pct": 40.0,
        "tp_mode": "pct", "tp_value": 80.0, "sl_mode": "pct", "sl_value": 25.0,
        "tsl_enabled": True, "tsl_activate_pct": 0.0, "tsl_trail_pct": 5.0,
        "max_session_sls": 2, "auto_reenter": False, "fee_buffer_pct": 0.0,
    })
    q_tsl2["C-BTC-45000-191226"].update({"best_bid": 515.0, "best_ask": 515.0, "mark_price": 515.0})
    q_tsl2["P-BTC-45000-191226"].update({"best_bid": 515.0, "best_ask": 515.0, "mark_price": 515.0})
    mgr_tsl2.tick()  # peak +3% -> trailed SL -22%
    q_tsl2["C-BTC-45000-191226"].update({"best_bid": 380.0, "best_ask": 380.0, "mark_price": 380.0})
    q_tsl2["P-BTC-45000-191226"].update({"best_bid": 380.0, "best_ask": 380.0, "mark_price": 380.0})
    assert mgr_tsl2.tick()["status"] == "LADDERING", "Phase 1 trailed SL must remain LOCKED while laddering!"

    # At +5.0% profit (== DROP % 5%) -> Phase 2 ARMS at COST-TO-COST (0.0%) and clears Phase 1!
    q_tsl2["C-BTC-45000-191226"].update({"best_bid": 525.0, "best_ask": 525.0, "mark_price": 525.0})
    q_tsl2["P-BTC-45000-191226"].update({"best_bid": 525.0, "best_ask": 525.0, "mark_price": 525.0})
    s_5pct = mgr_tsl2.tick()
    assert s_5pct["metrics"]["tsl_active"] is True and s_5pct["metrics"]["sl_trailed_active"] is False
    assert abs(s_5pct["metrics"]["trailing_sl_pnl_pct"] - 0.0) < 1e-6
    # Climbs to +9.0% -> floor trails up to +4.0%
    q_tsl2["C-BTC-45000-191226"].update({"best_bid": 545.0, "best_ask": 545.0, "mark_price": 545.0})
    q_tsl2["P-BTC-45000-191226"].update({"best_bid": 545.0, "best_ask": 545.0, "mark_price": 545.0})
    s_9pct = mgr_tsl2.tick()
    assert abs(s_9pct["metrics"]["trailing_sl_pnl_pct"] - 4.0) < 1e-6
    # Raising DROP % to 10% while peak==+9% returns to Phase 1 (-16% trailed SL, no negative TSL floor!) without mutating START +% or SL
    s_chg = mgr_tsl2.update_live_settings({"scope": "running", "tsl_trail_pct": 10.0})
    assert s_chg["metrics"]["tsl_active"] is False and s_chg["metrics"]["trailing_sl_pnl_pct"] is None
    assert s_chg["metrics"]["sl_trailed_active"] is True and abs(s_chg["metrics"]["effective_sl_pnl_pct"] - (-16.0)) < 1e-6
    assert s_chg["config"]["tsl_activate_pct"] == 0.0 and s_chg["config"]["sl_value"] == 25.0
    # Back to DROP % = 5% -> re-arms Phase 2 at peak=9% -> DROP 9% sets floor=0.0% -> exits cleanly at cost-to-cost
    mgr_tsl2.update_live_settings({"scope": "running", "tsl_trail_pct": 5.0})
    mgr_tsl2.tick()
    mgr_tsl2.update_live_settings({"scope": "running", "tsl_trail_pct": 9.0})
    q_tsl2["C-BTC-45000-191226"].update({"best_bid": 500.0, "best_ask": 500.0, "mark_price": 500.0})
    q_tsl2["P-BTC-45000-191226"].update({"best_bid": 500.0, "best_ask": 500.0, "mark_price": 500.0})
    s_c2c = mgr_tsl2.tick()
    assert s_c2c["status"] == "EXITED_TSL" and s_c2c["cycle_history"][0]["realized_pnl_usd"] >= 0.0
    assert s_c2c["session"]["sl_count"] == 1  # only the Phase 1 EXITED_SL counted, NOT the cost-to-cost EXITED_TSL!

    # Regression: Profit-locked Trailing Profit SL (EXITED_TSL) that suffers fast-wick slippage below entry
    # MUST NOT increment Daily Max SLs or pause the strategy!
    q_tsl2["C-BTC-45000-191226"].update({"best_bid": 500.0, "best_ask": 500.0, "mark_price": 500.0})
    q_tsl2["P-BTC-45000-191226"].update({"best_bid": 500.0, "best_ask": 500.0, "mark_price": 500.0})
    mgr_tsl2.start({
        "mode": "paper", "side": "buy", "strategy_type": "straddle", "expiry_bucket": "0dte",
        "call_symbol": "C-BTC-45000-191226", "put_symbol": "P-BTC-45000-191226",
        "call_strike": 45000.0, "put_strike": 45000.0,
        "contract_value": 0.001, "max_tranches": 1, "ladder_step_pct": 10.0,
        "tp_mode": "pct", "tp_value": 80.0, "sl_mode": "pct", "sl_value": 25.0,
        "tsl_enabled": True, "tsl_activate_pct": 0.0, "tsl_trail_pct": 5.0,
        "max_session_sls": 2, "auto_reenter": False, "fee_buffer_pct": 0.0,
    })
    # Peak climbs to +15% -> locked profit floor = +10%
    q_tsl2["C-BTC-45000-191226"].update({"best_bid": 575.0, "best_ask": 575.0, "mark_price": 575.0})
    q_tsl2["P-BTC-45000-191226"].update({"best_bid": 575.0, "best_ask": 575.0, "mark_price": 575.0})
    s_pk15 = mgr_tsl2.tick()
    assert s_pk15["metrics"]["tsl_active"] is True and abs(s_pk15["metrics"]["trailing_sl_pnl_pct"] - 10.0) < 1e-6
    # Sudden fast wick slips quote below entry (-2%) -> EXITED_TSL with negative fill, MUST NOT count as Daily SL!
    q_tsl2["C-BTC-45000-191226"].update({"best_bid": 490.0, "best_ask": 490.0, "mark_price": 490.0})
    q_tsl2["P-BTC-45000-191226"].update({"best_bid": 490.0, "best_ask": 490.0, "mark_price": 490.0})
    s_slip = mgr_tsl2.tick()
    assert s_slip["status"] == "EXITED_TSL"
    assert s_slip["cycle_history"][0]["realized_pnl_usd"] < 0.0
    assert s_slip["session"]["sl_count"] == 1, f"Slipped EXITED_TSL must NOT increment Daily Max SLs! Got {s_slip['session']['sl_count']}"
    assert s_slip["status"] != "PAUSED_SESSION_SL"

    # 15) Force Exit regression tests:
    import time
    from options_strategy import OptionsSpreadStrategyManager
    # 15a) 0-lot armed strategy -> Force Exit stops immediately & clears scheduled resume
    mgr_fe2 = OptionsSpreadStrategyManager(
        get_quote_fn=lambda _s: {"mark_price": 300.0, "best_bid": 300.0, "best_ask": 300.0, "spot_price": 47000.0},
        get_available_balance_fn=lambda _m: 500.0,
        place_market_order_fn=lambda _m, sym, side, lots, ref_px, reduce_only=False: {
            "success": True,
            "result": {"state": "closed", "size": lots, "unfilled_size": 0, "fill_price": ref_px},
        },
        resolve_fresh_legs_fn=None,
    )
    mgr_fe2.start({
        "mode": "paper",
        "underlying": "BTC",
        "strategy_type": "strangle",
        "side": "buy",
        "call_symbol": "C-BTC-47800-201226",
        "put_symbol": "P-BTC-46800-201226",
        "contract_value": 0.001,
        "entry_spread": 200.0,  # wait for lower spread -> 0 open lots
        "max_tranches": 2,
        "auto_reenter": True,
    })
    mgr_fe2.session_resume_ts = int(time.time()) + 3600
    s_fe_zero = mgr_fe2.force_exit()
    assert s_fe_zero["running"] is False and s_fe_zero["status"] == "EXITED_MANUAL"
    assert s_fe_zero["session"]["resume_ts"] == 0

    # 15b) Fatal 401 ip_not_whitelisted_for_api_key -> halts immediately, stops strategy, preserves open tranches, logs EXIT_ERROR with client_ip
    mgr_401 = OptionsSpreadStrategyManager(
        get_quote_fn=lambda _s: {"mark_price": 250.0, "best_bid": 250.0, "best_ask": 250.0, "spot_price": 47250.0},
        get_available_balance_fn=lambda _m: 500.0,
        place_market_order_fn=lambda _m, sym, side, lots, ref_px, reduce_only=False: (
            {
                "success": False,
                "status": 401,
                "error": {"code": "ip_not_whitelisted_for_api_key", "context": {"client_ip": "160.238.78.37"}},
            }
            if reduce_only
            else {"success": True, "result": {"state": "closed", "size": lots, "unfilled_size": 0, "fill_price": ref_px}}
        ),
        resolve_fresh_legs_fn=None,
    )
    mgr_401.start({
        "mode": "live",
        "underlying": "BTC",
        "strategy_type": "strangle",
        "side": "buy",
        "call_symbol": "C-BTC-47800-201226",
        "put_symbol": "P-BTC-46800-201226",
        "contract_value": 0.001,
        "entry_spread": 0.0,
        "max_tranches": 2,
        "auto_reenter": True,
    })
    assert mgr_401.snapshot()["metrics"]["total_lots"] > 0
    res_401 = mgr_401.force_exit()
    assert res_401["success"] is False
    assert res_401["running"] is False and res_401["status"] == "STOPPED"
    assert mgr_401.pending_exit is None
    assert "160.238.78.37" in res_401.get("error", "")
    assert res_401["metrics"]["total_lots"] > 0, "Open exchange tranches must be preserved when Force Exit is blocked!"
    assert any(l["event"] == "EXIT_ERROR" and "160.238.78.37" in l["message"] for l in res_401["logs"])

    # 15c) stop() during EXITING_RETRY clears pending_exit and prevents tick() from re-entering retry loop
    exit_calls = {"n": 0}
    mgr_stop = OptionsSpreadStrategyManager(
        get_quote_fn=lambda _s: {"mark_price": 250.0, "best_bid": 250.0, "best_ask": 250.0, "spot_price": 47250.0},
        get_available_balance_fn=lambda _m: 500.0,
        place_market_order_fn=lambda _m, sym, side, lots, ref_px, reduce_only=False: (
            (exit_calls.__setitem__("n", exit_calls["n"] + 1) or {"success": False, "error": {"code": "NETWORK_ERROR", "message": "Transient drop"}})
            if reduce_only
            else {"success": True, "result": {"state": "closed", "size": lots, "unfilled_size": 0, "fill_price": ref_px}}
        ),
        resolve_fresh_legs_fn=None,
    )
    mgr_stop.start({
        "mode": "paper",
        "underlying": "BTC",
        "strategy_type": "strangle",
        "side": "buy",
        "call_symbol": "C-BTC-47800-201226",
        "put_symbol": "P-BTC-46800-201226",
        "contract_value": 0.001,
        "entry_spread": 0.0,
        "max_tranches": 2,
    })
    s_retry = mgr_stop.force_exit()
    assert s_retry["status"] == "EXITING_RETRY" and s_retry["running"] is True
    s_stopped = mgr_stop.stop()
    assert s_stopped["status"] == "STOPPED" and s_stopped["running"] is False
    assert mgr_stop.pending_exit is None
    before_n = exit_calls["n"]
    s_after = mgr_stop.tick()
    assert s_after["status"] == "STOPPED" and exit_calls["n"] == before_n, "tick() must NOT retry after stop()!"

    print("  OK 2-Leg Options Straddle/Strangle Strategy (expiries, Avail/3->2->1, TP anytime, SL lock, Target/SL spreads, BID/ASK vs LTP, short 1x..200x leverage & margin, EXITING_RETRY recovery, 2nd-leg transient retry, force-exit stop/401-halt, auto re-entry, state persistence) verified.")


def test_options_paused_session_side_change_and_531pm_auto_start() -> None:
    """Changing side/expiry/strategy while in PAUSED_SESSION_SL updates cfg directly and fires at 5:31 PM IST."""
    import datetime
    from options_strategy import OptionsSpreadStrategyManager

    ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    # Start at 20 Dec 2026 16:00 IST (before 17:30 cutoff -> next resume is 20 Dec 2026 17:31:00 IST)
    clk = {"ts": datetime.datetime(2026, 12, 20, 16, 0, 0, tzinfo=ist).timestamp()}
    q = {
        "C-BTC-47000-201226": {"best_bid": 200.0, "best_ask": 200.0, "mark_price": 200.0, "spot_price": 46500.0},
        "P-BTC-46000-201226": {"best_bid": 200.0, "best_ask": 200.0, "mark_price": 200.0, "spot_price": 46500.0},
        "C-BTC-46500-211226": {"best_bid": 300.0, "best_ask": 300.0, "mark_price": 300.0, "spot_price": 46500.0},
        "P-BTC-46500-211226": {"best_bid": 300.0, "best_ask": 300.0, "mark_price": 300.0, "spot_price": 46500.0},
    }
    orders = []

    def place_order(_mode, sym, side, lots, ref_px, reduce_only=False):
        orders.append((sym, side, lots, reduce_only))
        return {"success": True, "result": {"state": "closed", "size": lots, "unfilled_size": 0, "fill_price": ref_px}}

    resolve_seen = []

    def resolve_fresh(cfg):
        resolve_seen.append((cfg.side, cfg.expiry_bucket, cfg.strategy_type, cfg.settlement_time))
        return {
            "strategy_type": cfg.strategy_type,
            "otm_pct": 0.0,
            "call_symbol": "C-BTC-46500-211226",
            "put_symbol": "P-BTC-46500-211226",
            "call_strike": 46500.0,
            "put_strike": 46500.0,
            "settlement_time": "2099-12-21T12:00:00Z",
            "expiry_bucket": cfg.expiry_bucket,
            "contract_value": 0.001,
            "tick_size": 0.1,
            "initial_margin_pct": 0.5,
            "spot_price": 46500.0,
        }

    mgr = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q[sym]),
        get_available_balance_fn=lambda _m: 500.0,
        place_market_order_fn=place_order,
        get_spot_price_fn=lambda _u: 46500.0,
        resolve_fresh_legs_fn=resolve_fresh,
        now_fn=lambda: clk["ts"],
    )
    s1 = mgr.start({
        "mode": "paper",
        "underlying": "BTC",
        "strategy_type": "strangle",
        "side": "sell",
        "expiry_bucket": "0dte",
        "settlement_time": "",
        "call_symbol": "C-BTC-47000-201226",
        "put_symbol": "P-BTC-46000-201226",
        "call_strike": 47000.0,
        "put_strike": 46000.0,
        "contract_value": 0.001,
        "leverage": 200,
        "max_tranches": 1,
        "sl_mode": "pct",
        "sl_value": 20.0,
        "tp_mode": "pct",
        "tp_value": 80.0,
        "max_session_sls": 1,
        "auto_resume_next_session": True,
        "auto_reenter": True,
        "fee_buffer_pct": 0.0,
    })
    assert s1["status"] == "ENTRIES_COMPLETE" and s1["config"]["side"] == "sell"

    # Trigger SL on SELL (entry 400 -> exit ask 500 = -25% loss) -> hits 1/1 SL -> PAUSED_SESSION_SL
    q["C-BTC-47000-201226"].update({"best_bid": 250.0, "best_ask": 250.0, "mark_price": 250.0})
    q["P-BTC-46000-201226"].update({"best_bid": 250.0, "best_ask": 250.0, "mark_price": 250.0})
    s_paused = mgr.tick()
    assert s_paused["status"] == "PAUSED_SESSION_SL" and s_paused["running"] is False
    expected_resume_ts = int(datetime.datetime(2026, 12, 20, 17, 31, 0, tzinfo=ist).timestamp())
    assert mgr.session_resume_ts == expected_resume_ts, f"Expected 17:31 IST resume, got {mgr.session_resume_ts}"

    # User switches to BUY (Net Long), 1dte, straddle while paused in PAUSED_SESSION_SL
    s_upd = mgr.update_live_settings({"side": "buy", "expiry_bucket": "1dte", "strategy_type": "straddle"})
    assert mgr.config.side == "buy" and mgr.config.leverage == 1
    assert mgr.config.expiry_bucket == "1dte" and mgr.config.strategy_type == "straddle"
    assert mgr.config.settlement_time == ""
    assert s_upd["logs"][0]["event"] == "SETTINGS" and "NET LONG (BUY)" in s_upd["logs"][0]["message"]

    # Advance clock to exactly 17:31:00 IST -> auto-starts Cycle #2 as BUY 1dte STRADDLE!
    orders.clear()
    clk["ts"] = float(expected_resume_ts)
    s_auto = mgr.tick()
    assert resolve_seen == [("buy", "1dte", "straddle", "")], f"Unexpected resolve args: {resolve_seen}"
    assert s_auto["cycle_no"] == 2 and s_auto["running"] is True
    assert s_auto["config"]["side"] == "buy" and s_auto["config"]["leverage"] == 1
    assert s_auto["config"]["expiry_bucket"] == "1dte" and s_auto["config"]["strategy_type"] == "straddle"
    assert s_auto["metrics"]["entered_tranches"] == 1
    assert mgr.last_tick_ts >= expected_resume_ts
    assert orders and all(o[1] == "buy" and o[3] is False for o in orders), f"Expected BUY entry orders, got {orders}"
    print("  OK PAUSED_SESSION_SL side/expiry/strategy persistence & 5:31 PM IST auto-start verified.")


def test_options_active_cycle_reenter_side_override() -> None:
    """Changing side/expiry while holding open tranches queues reenter_* overrides without corrupting Cycle #1."""
    from options_strategy import OptionsSpreadStrategyManager

    q = {
        "C-BTC-47000-201226": {"best_bid": 250.0, "best_ask": 250.0, "mark_price": 250.0, "spot_price": 46500.0},
        "P-BTC-46000-201226": {"best_bid": 250.0, "best_ask": 250.0, "mark_price": 250.0, "spot_price": 46500.0},
        "C-BTC-47500-271226": {"best_bid": 400.0, "best_ask": 400.0, "mark_price": 400.0, "spot_price": 46500.0},
        "P-BTC-45500-271226": {"best_bid": 400.0, "best_ask": 400.0, "mark_price": 400.0, "spot_price": 46500.0},
    }
    orders = []

    def place_order(_mode, sym, side, lots, ref_px, reduce_only=False):
        orders.append((sym, side, lots, reduce_only))
        return {"success": True, "result": {"state": "closed", "size": lots, "unfilled_size": 0, "fill_price": ref_px}}

    def resolve_fresh(cfg):
        return {
            "strategy_type": cfg.strategy_type,
            "otm_pct": cfg.otm_pct,
            "call_symbol": "C-BTC-47500-271226",
            "put_symbol": "P-BTC-45500-271226",
            "call_strike": 47500.0,
            "put_strike": 45500.0,
            "settlement_time": "2026-12-27T12:00:00Z",
            "expiry_bucket": cfg.expiry_bucket,
            "contract_value": 0.001,
            "tick_size": 0.1,
            "initial_margin_pct": 0.5,
            "spot_price": 46500.0,
        }

    mgr = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q[sym]),
        get_available_balance_fn=lambda _m: 500.0,
        place_market_order_fn=place_order,
        get_spot_price_fn=lambda _u: 46500.0,
        resolve_fresh_legs_fn=resolve_fresh,
    )
    mgr.start({
        "mode": "paper",
        "underlying": "BTC",
        "strategy_type": "strangle",
        "side": "sell",
        "expiry_bucket": "0dte",
        "settlement_time": "",
        "call_symbol": "C-BTC-47000-201226",
        "put_symbol": "P-BTC-46000-201226",
        "call_strike": 47000.0,
        "put_strike": 46000.0,
        "otm_pct": 1.0,
        "contract_value": 0.001,
        "leverage": 200,
        "max_tranches": 1,
        "tp_mode": "pct",
        "tp_value": 20.0,
        "sl_mode": "pct",
        "sl_value": 25.0,
        "auto_reenter": True,
        "fee_buffer_pct": 0.0,
    })
    assert mgr.config.side == "sell" and len(mgr.tranches) == 1

    # Queue BUY + weekly while SELL Cycle #1 is open
    s_q = mgr.update_live_settings({"side": "buy", "expiry_bucket": "weekly"})
    assert mgr.config.side == "sell", "Active open short position side MUST NOT be mutated!"
    assert mgr.config.reenter_side == "buy"
    assert mgr.config.reenter_expiry_bucket == "weekly"
    assert "Next Cycle NET LONG (BUY)" in s_q["logs"][0]["message"]
    assert "Next Cycle Expiry WEEKLY" in s_q["logs"][0]["message"]

    # Trigger +20% TP on Cycle #1 SELL (entry 500 -> exit ask 380 = +24% profit)
    orders.clear()
    q["C-BTC-47000-201226"].update({"best_bid": 190.0, "best_ask": 190.0, "mark_price": 190.0})
    q["P-BTC-46000-201226"].update({"best_bid": 190.0, "best_ask": 190.0, "mark_price": 190.0})
    s_next = mgr.tick()

    # First 2 orders close Cycle #1 short legs with reduce_only=True; next 2 open Cycle #2 BUY legs with reduce_only=False
    assert len(orders) == 4, f"Expected 2 close + 2 open orders, got {orders}"
    assert all(o[1] == "buy" and o[3] is True for o in orders[:2]), f"Cycle #1 close mismatch: {orders[:2]}"
    assert all(o[0].endswith("271226") and o[1] == "buy" and o[3] is False for o in orders[2:]), f"Cycle #2 open mismatch: {orders[2:]}"
    assert s_next["cycle_no"] == 2
    assert s_next["config"]["side"] == "buy" and s_next["config"]["leverage"] == 1
    assert s_next["config"]["expiry_bucket"] == "weekly"
    assert s_next["config"]["reenter_side"] == "" and s_next["config"]["reenter_expiry_bucket"] == ""
    assert s_next["metrics"]["entered_tranches"] == 1
    print("  OK Active-cycle reenter_side & reenter_expiry_bucket override verified.")


def test_options_single_leg_strategies() -> None:
    """Verify Long Call, Short Call, Long Put, Short Put end-to-end (quotes, margin, leverage, Greeks, exit, re-entry, strike resolution)."""
    from options_strategy import OptionsStrategyConfig, OptionsSpreadStrategyManager
    from server import AppState

    # 1) LONG CALL: normalizes alias, quotes/orders ONLY Call, leverage=1, positive delta, TP exit & auto re-entry
    q_lc = {
        "C-BTC-47000-221226": {"best_bid": 490.0, "best_ask": 500.0, "mark_price": 495.0, "spot_price": 46500.0,
                               "greeks": {"delta": 0.48, "gamma": 0.0002, "theta": -110.0, "vega": 12.0}},
        "C-BTC-47500-221226": {"best_bid": 390.0, "best_ask": 400.0, "mark_price": 395.0, "spot_price": 47200.0,
                               "greeks": {"delta": 0.47, "gamma": 0.0002, "theta": -105.0, "vega": 11.5}},
    }
    quote_calls = []
    orders = []
    lev_calls = []

    def get_q(sym):
        quote_calls.append(sym)
        return dict(q_lc[sym]) if sym in q_lc else None

    def place_ord(_mode, sym, side, lots, ref_px, reduce_only=False):
        orders.append((sym, side, lots, reduce_only))
        return {"success": True, "result": {"state": "closed", "size": lots, "unfilled_size": 0, "fill_price": ref_px}}

    def resolve_lc(cfg):
        assert cfg.strategy_type == "call" and cfg.side == "buy"
        return {
            "strategy_type": "call", "otm_pct": cfg.otm_pct,
            "call_symbol": "C-BTC-47500-221226", "put_symbol": "",
            "call_strike": 47500.0, "put_strike": 0.0,
            "settlement_time": "2099-12-22T12:00:00Z", "expiry_bucket": "0dte",
            "contract_value": 0.001, "tick_size": 0.1, "initial_margin_pct": 0.5, "spot_price": 47200.0,
        }

    mgr_lc = OptionsSpreadStrategyManager(
        get_quote_fn=get_q,
        get_available_balance_fn=lambda _m: 10.0,
        place_market_order_fn=place_ord,
        get_spot_price_fn=lambda _u: 46500.0,
        resolve_fresh_legs_fn=resolve_lc,
        set_leverage_fn=lambda m, s, l: lev_calls.append((m, s, l)) or {"ok": True, "leverage": l},
    )
    s_lc = mgr_lc.start({
        "mode": "paper", "underlying": "BTC", "strategy_type": "long_call", "side": "sell",  # alias overrides side -> buy
        "call_symbol": "C-BTC-47000-221226", "put_symbol": "P-SHOULD-BE-CLEARED",
        "call_strike": 47000.0, "put_strike": 46000.0,
        "contract_value": 0.001, "leverage": 200, "max_tranches": 2, "ladder_step_pct": 10.0,
        "tp_mode": "pct", "tp_value": 20.0, "sl_mode": "pct", "sl_value": 25.0,
        "auto_reenter": True, "fee_buffer_pct": 0.0,
    })
    assert s_lc["config"]["strategy_type"] == "call" and s_lc["config"]["side"] == "buy"
    assert s_lc["config"]["leverage"] == 1 and s_lc["config"]["put_symbol"] == "" and s_lc["config"]["put_strike"] == 0.0
    assert s_lc["metrics"]["leg_count"] == 1 and s_lc["metrics"]["is_single_leg"] is True
    # Avail/2 = $5.00; 1 lot cost = 500 * 0.001 = $0.50 -> 10 lots!
    assert s_lc["metrics"]["total_lots"] == 10
    assert orders == [("C-BTC-47000-221226", "buy", 10, False)], f"Unexpected orders: {orders}"
    assert all(sym.startswith("C-") for sym in quote_calls), f"Must never quote Put leg: {quote_calls}"
    assert s_lc["metrics"]["greeks"]["available"] is True and abs(s_lc["metrics"]["greeks"]["unit_delta"] - 0.48) < 1e-6

    # Hit +20% TP (entry 500 -> exit bid 610 = +22%) -> closes Call & auto re-enters Cycle #2 fresh Call!
    orders.clear()
    q_lc["C-BTC-47000-221226"].update({"best_bid": 610.0, "best_ask": 620.0, "mark_price": 615.0})
    s_lc2 = mgr_lc.tick()
    assert orders[0] == ("C-BTC-47000-221226", "sell", 10, True)
    assert orders[1][0] == "C-BTC-47500-221226" and orders[1][1] == "buy" and orders[1][3] is False
    assert s_lc2["cycle_no"] == 2 and s_lc2["config"]["strategy_type"] == "call" and s_lc2["config"]["put_symbol"] == ""

    # 2) SHORT CALL (200x): 1-leg short margin = (1 * spot * cv / lev) + (call_px * cv)
    # spot=50000, cv=0.001, lev=200, call_bid=2000 -> (50/200) + 2.0 = $2.25/lot (vs $4.50/lot for 2-leg)
    q_sc = {"C-BTC-50000-221226": {"best_bid": 2000.0, "best_ask": 2010.0, "mark_price": 2005.0, "spot_price": 50000.0,
                                   "greeks": {"delta": 0.50, "gamma": 0.0001, "theta": -150.0, "vega": 15.0}}}
    lev_calls.clear()
    orders.clear()
    mgr_sc = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q_sc[sym]),
        get_available_balance_fn=lambda _m: 45.0,
        place_market_order_fn=place_ord,
        get_spot_price_fn=lambda _u: 50000.0,
        set_leverage_fn=lambda m, s, l: lev_calls.append((m, s, l)) or {"ok": True, "leverage": l},
    )
    s_sc = mgr_sc.start({
        "mode": "paper", "underlying": "BTC", "strategy_type": "short_call",
        "call_symbol": "C-BTC-50000-221226", "call_strike": 50000.0,
        "contract_value": 0.001, "leverage": 200, "max_tranches": 2, "ladder_step_pct": 10.0,
        "tp_mode": "pct", "tp_value": 50.0, "sl_mode": "pct", "sl_value": 20.0,
        "tsl_enabled": True, "tsl_activate_pct": 0.0, "tsl_trail_pct": 5.0,
        "auto_reenter": False, "fee_buffer_pct": 0.0,
    })
    assert s_sc["config"]["strategy_type"] == "call" and s_sc["config"]["side"] == "sell"
    assert lev_calls == [("paper", "C-BTC-50000-221226", 200)]
    # T1 Budget = 45/2 = $22.50 / $2.25 = 10 lots!
    assert s_sc["metrics"]["total_lots"] == 10, f"Expected 10 lots on 1-leg short margin $2.25, got {s_sc['metrics']['total_lots']}"
    assert abs(s_sc["metrics"]["greeks"]["unit_delta"] - (-0.50)) < 1e-6

    # 3) LONG PUT (ITM -1% offset preserved!) & SHORT PUT (+2% OTM) + _opt_resolve_fresh_legs strike math
    q_lp = {"P-BTC-47000-221226": {"best_bid": 700.0, "best_ask": 710.0, "mark_price": 705.0, "spot_price": 46500.0,
                                   "greeks": {"delta": -0.60, "gamma": 0.0001, "theta": -90.0, "vega": 10.0}}}
    orders.clear()
    mgr_lp = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q_lp[sym]),
        get_available_balance_fn=lambda _m: 7.1,
        place_market_order_fn=place_ord,
        get_spot_price_fn=lambda _u: 46500.0,
    )
    s_lp = mgr_lp.start({
        "mode": "paper", "underlying": "BTC", "strategy_type": "long_put", "otm_pct": -1.0,
        "put_symbol": "P-BTC-47000-221226", "put_strike": 47000.0, "call_symbol": "C-CLEAR-ME",
        "contract_value": 0.001, "max_tranches": 1, "tp_mode": "pct", "tp_value": 30.0, "sl_mode": "pct", "sl_value": 25.0,
        "auto_reenter": False, "fee_buffer_pct": 0.0,
    })
    assert s_lp["config"]["strategy_type"] == "put" and s_lp["config"]["side"] == "buy" and s_lp["config"]["call_symbol"] == ""
    assert abs(s_lp["config"]["otm_pct"] - (-1.0)) < 1e-6, "Negative ITM offset must be preserved for single-leg Put!"
    assert s_lp["metrics"]["total_lots"] == 10
    assert orders == [("P-BTC-47000-221226", "buy", 10, False)]
    assert abs(s_lp["metrics"]["greeks"]["unit_delta"] - (-0.60)) < 1e-6

    # Short Put has positive delta (+0.30) and closes cleanly with single BUY reduce-only order
    q_sp = {"P-BTC-45500-221226": {"best_bid": 200.0, "best_ask": 205.0, "mark_price": 202.0, "spot_price": 46500.0,
                                   "greeks": {"delta": -0.30, "gamma": 0.0001, "theta": -60.0, "vega": 8.0}}}
    orders.clear()
    mgr_sp = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q_sp[sym]),
        get_available_balance_fn=lambda _m: 10.0,
        place_market_order_fn=place_ord,
        get_spot_price_fn=lambda _u: 46500.0,
    )
    s_sp = mgr_sp.start({
        "mode": "paper", "underlying": "BTC", "strategy_type": "short_put", "otm_pct": 2.0,
        "put_symbol": "P-BTC-45500-221226", "put_strike": 45500.0,
        "contract_value": 0.001, "leverage": 200, "max_tranches": 1, "tp_mode": "pct", "tp_value": 50.0, "sl_mode": "pct", "sl_value": 25.0,
        "auto_reenter": False, "fee_buffer_pct": 0.0,
    })
    assert abs(s_sp["metrics"]["greeks"]["unit_delta"] - 0.30) < 1e-6
    orders.clear()
    s_sp_exit = mgr_sp.force_exit()
    assert s_sp_exit["status"] == "EXITED_MANUAL" and orders == [("P-BTC-45500-221226", "buy", s_sp["metrics"]["total_lots"], True)]

    # Verify _opt_resolve_fresh_legs resolves Call ITM (-1%), Put OTM (+2%) accurately
    dummy = object.__new__(AppState)

    class _FakeChainDelta:
        def get_option_chain(self, underlying="BTC", expiry_bucket=None, settlement_time=None, force_refresh=False):
            return {
                "spot_price": 50000.0,
                "selected_expiry": {"settlement_time": "2099-12-22T12:00:00Z", "bucket": expiry_bucket},
                "contract_spec": {"contract_value": 0.001, "tick_size": 0.1, "initial_margin": 0.5},
                "strikes": [
                    {"strike": 49000.0, "call": {"symbol": "C-BTC-49000-221226", "strike": 49000.0}, "put": {"symbol": "P-BTC-49000-221226", "strike": 49000.0}},
                    {"strike": 49500.0, "call": {"symbol": "C-BTC-49500-221226", "strike": 49500.0}, "put": {"symbol": "P-BTC-49500-221226", "strike": 49500.0}},
                    {"strike": 50000.0, "call": {"symbol": "C-BTC-50000-221226", "strike": 50000.0}, "put": {"symbol": "P-BTC-50000-221226", "strike": 50000.0}},
                    {"strike": 51000.0, "call": {"symbol": "C-BTC-51000-221226", "strike": 51000.0}, "put": {"symbol": "P-BTC-51000-221226", "strike": 51000.0}},
                ],
            }

    dummy.delta = _FakeChainDelta()
    f_c = dummy._opt_resolve_fresh_legs(OptionsStrategyConfig.from_dict({"strategy_type": "long_call", "otm_pct": -1.0}))
    assert f_c["call_symbol"] == "C-BTC-49500-221226" and f_c["put_symbol"] == ""
    f_p = dummy._opt_resolve_fresh_legs(OptionsStrategyConfig.from_dict({"strategy_type": "short_put", "otm_pct": 2.0}))
    assert f_p["put_symbol"] == "P-BTC-49000-221226" and f_p["call_symbol"] == ""

    # 4) Active 2-leg SELL STRANGLE -> live queue 'long_call' -> Cycle #2 opens as LONG CALL cleanly!
    q_mix = {
        "C-BTC-51000-221226": {"best_bid": 200.0, "best_ask": 200.0, "mark_price": 200.0, "spot_price": 50000.0},
        "P-BTC-49000-221226": {"best_bid": 200.0, "best_ask": 200.0, "mark_price": 200.0, "spot_price": 50000.0},
        "C-BTC-50000-221226": {"best_bid": 500.0, "best_ask": 500.0, "mark_price": 500.0, "spot_price": 50000.0},
    }
    orders.clear()
    mgr_mix = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q_mix[sym]),
        get_available_balance_fn=lambda _m: 50.0,
        place_market_order_fn=place_ord,
        get_spot_price_fn=lambda _u: 50000.0,
        resolve_fresh_legs_fn=dummy._opt_resolve_fresh_legs,
    )
    mgr_mix.start({
        "mode": "paper", "underlying": "BTC", "strategy_type": "strangle", "side": "sell", "otm_pct": 2.0,
        "call_symbol": "C-BTC-51000-221226", "put_symbol": "P-BTC-49000-221226",
        "call_strike": 51000.0, "put_strike": 49000.0,
        "contract_value": 0.001, "leverage": 200, "max_tranches": 1,
        "tp_mode": "pct", "tp_value": 20.0, "sl_mode": "pct", "sl_value": 25.0,
        "auto_reenter": True, "fee_buffer_pct": 0.0,
    })
    s_queued = mgr_mix.update_live_settings({"strategy_type": "long_call", "otm_pct": 0.0})
    assert s_queued["config"]["strategy_type"] == "strangle" and s_queued["config"]["side"] == "sell"
    assert s_queued["config"]["reenter_strategy_type"] == "call" and s_queued["config"]["reenter_side"] == "buy"
    assert s_queued["config"]["reenter_otm_pct"] == 0.0

    # Hit TP on Cycle #1 short strangle (400 -> 300 = +25% profit) -> Cycle #2 opens as LONG CALL @ 50000!
    orders.clear()
    q_mix["C-BTC-51000-221226"].update({"best_bid": 150.0, "best_ask": 150.0, "mark_price": 150.0})
    q_mix["P-BTC-49000-221226"].update({"best_bid": 150.0, "best_ask": 150.0, "mark_price": 150.0})
    s_cyc2 = mgr_mix.tick()
    assert len(orders) == 3, f"Expected 2 close + 1 Call open order, got {orders}"
    assert s_cyc2["cycle_no"] == 2
    assert s_cyc2["config"]["strategy_type"] == "call" and s_cyc2["config"]["side"] == "buy"
    assert s_cyc2["config"]["leverage"] == 1 and s_cyc2["config"]["put_symbol"] == ""
    assert s_cyc2["config"]["call_symbol"] == "C-BTC-50000-221226"
    print("  OK Single-leg Long/Short Call & Put (quotes, 1-leg margin, leverage, Greeks, ITM/ATM/OTM resolution, exit & cross-switch re-entry) verified.")


def test_options_precalc_commission_and_gst_sizing() -> None:
    """Reproduce exact 21 Dec 15:50:30 insufficient_commission scenario and verify pre-order sizing prevents partial leg rejections."""
    from options_strategy import OptionsSpreadStrategyManager

    spot = 45214.50
    cv = 0.001
    q = {
        "C-BTC-45200-211226": {"best_bid": 148.0, "best_ask": 150.0, "mark_price": 149.0, "spot_price": spot},
        "P-BTC-45200-211226": {"best_bid": 148.0, "best_ask": 150.0, "mark_price": 149.0, "spot_price": spot},
    }
    bal = {"usd": 3.15}
    orders = []

    def place_with_commission(_mode, sym, side, lots, ref_px, reduce_only=False):
        orders.append((sym, side, lots, reduce_only))
        prem = ref_px * lots * cv
        # Simulate Delta India charging notional taker commission + 18% GST per leg
        comm = min(0.00015 * spot * lots * cv, 0.10 * prem) * 1.18
        total_need = prem + comm
        if bal["usd"] < total_need:
            return {
                "success": False,
                "status": 400,
                "error": {
                    "code": "insufficient_commission",
                    "context": {
                        "available_balance": round(bal["usd"], 7),
                        "margin_mode": "cross",
                        "required_additional_balance": round(total_need - bal["usd"], 8),
                    },
                },
            }
        bal["usd"] -= total_need
        return {"success": True, "result": {"state": "closed", "size": lots, "unfilled_size": 0, "fill_price": ref_px}}

    mgr = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q[sym]),
        get_available_balance_fn=lambda _m: bal["usd"],
        place_market_order_fn=place_with_commission,
        get_spot_price_fn=lambda _u: spot,
    )
    # Default fee_buffer_pct=2.0, taker_commission_rate=0.00015:
    # base=$0.30/lot, slip=$0.006/lot, fee/GST (entry+exit reserve * 1.18 * 2 legs) ≈ $0.03201/lot -> req ≈ $0.33801/lot
    # $3.15 / $0.33801 = 9 lots (previously floor(3.15*0.99/0.30) = 10 lots -> Put rejected insufficient_commission!)
    s = mgr.start({
        "mode": "paper", "underlying": "BTC", "strategy_type": "straddle", "side": "buy",
        "call_symbol": "C-BTC-45200-211226", "put_symbol": "P-BTC-45200-211226",
        "call_strike": 45200.0, "put_strike": 45200.0, "contract_value": cv,
        "max_tranches": 1, "tp_mode": "pct", "tp_value": 50.0, "sl_mode": "pct", "sl_value": 40.0,
        "auto_reenter": False,
    })
    assert s["status"] == "ENTRIES_COMPLETE", f"Expected clean fill, got {s}"
    assert s["metrics"]["total_lots"] == 9, f"Expected 9 lots with fee/GST precalc, got {s['metrics']['total_lots']}"
    assert bal["usd"] > 0.0, f"Wallet must remain positive after both legs + commission/GST: {bal['usd']}"
    assert not any(l["event"] in ("ORDER_ERROR", "ENTRY_HALTED") for l in s["logs"]), f"Unexpected errors: {s['logs']}"
    assert len(orders) == 2

    # When avail=$0.31 (enough for $0.30 pure premium, NOT enough for ~$0.338 incl. fee/GST), refuse BEFORE placing Leg 1!
    bal["usd"] = 0.31
    orders.clear()
    mgr2 = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q[sym]),
        get_available_balance_fn=lambda _m: bal["usd"],
        place_market_order_fn=place_with_commission,
        get_spot_price_fn=lambda _u: spot,
    )
    s2 = mgr2.start({
        "mode": "paper", "underlying": "BTC", "strategy_type": "straddle", "side": "buy",
        "call_symbol": "C-BTC-45200-211226", "put_symbol": "P-BTC-45200-211226",
        "call_strike": 45200.0, "put_strike": 45200.0, "contract_value": cv,
        "max_tranches": 1, "tp_mode": "pct", "tp_value": 50.0, "sl_mode": "pct", "sl_value": 40.0,
        "auto_reenter": False,
    })
    assert s2["status"] == "STOPPED" and s2["running"] is False
    assert len(orders) == 0, f"Must place ZERO orders when avail < req incl. commission/GST! Got {orders}"
    assert s2["logs"][0]["event"] == "INSUFFICIENT_FUNDS" and "Fee/GST" in s2["logs"][0]["message"]
    print("  OK Pre-order strategy requirement calculation (base + taker commission + 18% GST + slippage buffer) verified.")


def test_options_expiry_cutoff_and_entry_halted_531pm_auto_resume():
    """Verify EXPIRY_CUTOFF and non-fatal ENTRY_HALTED auto-pause into PAUSED_NEXT_SESSION and resume at 5:31 PM IST."""
    import datetime
    from options_strategy import OptionsSpreadStrategyManager, get_btc_session_info

    ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    # 21 Dec 2026 17:20 IST (10 min before 17:30 IST expiry -> triggers EXPIRY_CUTOFF)
    t_before_exp = datetime.datetime(2026, 12, 21, 17, 20, 0, tzinfo=ist).timestamp()
    t_after_531 = datetime.datetime(2026, 12, 21, 17, 31, 5, tzinfo=ist).timestamp()
    expected_resume_ts = get_btc_session_info(t_before_exp)["next_resume_ts"]
    assert expected_resume_ts == int(datetime.datetime(2026, 12, 21, 17, 31, 0, tzinfo=ist).timestamp())

    q = {
        "C-BTC-45000-211226": {"best_bid": 100.0, "best_ask": 105.0, "mark_price": 102.0, "spot_price": 45000.0},
        "P-BTC-45000-211226": {"best_bid": 95.0, "best_ask": 100.0, "mark_price": 98.0, "spot_price": 45000.0},
        "C-BTC-45000-221226": {"best_bid": 500.0, "best_ask": 510.0, "mark_price": 505.0, "spot_price": 45000.0},
        "P-BTC-45000-221226": {"best_bid": 490.0, "best_ask": 500.0, "mark_price": 495.0, "spot_price": 45000.0},
    }
    fresh_calls = []

    def _resolve_fresh(prev_cfg):
        fresh_calls.append(prev_cfg.settlement_time)
        return {
            "strategy_type": "straddle",
            "otm_pct": 0.0,
            "call_symbol": "C-BTC-45000-221226",
            "put_symbol": "P-BTC-45000-221226",
            "call_strike": 45000.0,
            "put_strike": 45000.0,
            "settlement_time": "2026-12-22T12:00:00Z",
            "expiry_bucket": "0dte",
            "contract_value": 0.001,
            "tick_size": 0.1,
            "initial_margin_pct": 0.5,
            "taker_commission_rate": 0.00015,
            "spot_price": 45000.0,
        }

    # 1) EXPIRY_CUTOFF (< 15 min before 5:30 PM IST) -> PAUSED_NEXT_SESSION -> auto-starts at 17:31:05 IST
    clock = {"ts": t_before_exp}
    broker1 = PaperTradingBroker(initial_balance_usd=20.0)
    orders1 = []

    def _place1(_m, sym, side, lots, px, ro=False):
        orders1.append((sym, side, lots, ro))
        return broker1.place_order(
            {"symbol": sym, "side": side, "order_type": "market_order", "size": lots, "leverage": 1, "contract_value": 0.001, "reduce_only": ro},
            px,
        )

    mgr1 = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q[sym]),
        get_available_balance_fn=lambda _m: float(broker1.snapshot()["balance_summary"]["available_balance"]),
        place_market_order_fn=_place1,
        get_spot_price_fn=lambda _u: 45000.0,
        resolve_fresh_legs_fn=_resolve_fresh,
        now_fn=lambda: clock["ts"],
    )
    s_exp = mgr1.start({
        "mode": "paper", "side": "buy", "strategy_type": "straddle", "expiry_bucket": "0dte",
        "settlement_time": "2026-12-21T12:00:00Z",
        "call_symbol": "C-BTC-45000-211226", "put_symbol": "P-BTC-45000-211226",
        "call_strike": 45000.0, "put_strike": 45000.0, "contract_value": 0.001,
        "max_tranches": 1, "fee_buffer_pct": 0.0, "auto_resume_next_session": True, "auto_reenter": True,
    })
    assert s_exp["status"] == "PAUSED_NEXT_SESSION" and s_exp["running"] is False, f"Expected PAUSED_NEXT_SESSION, got {s_exp}"
    assert s_exp["session"]["pause_reason"] == "EXPIRY_CUTOFF"
    assert s_exp["session"]["resume_ts"] == expected_resume_ts
    assert len(orders1) == 0
    # Tick before 17:31 IST -> stays paused with 0 orders
    clock["ts"] = expected_resume_ts - 30
    s_wait = mgr1.tick()
    assert s_wait["status"] == "PAUSED_NEXT_SESSION" and len(orders1) == 0
    # Advance past 17:31 IST -> auto-starts fresh next-session contracts!
    clock["ts"] = t_after_531
    s_res = mgr1.tick()
    assert s_res["running"] is True and s_res["metrics"]["entered_tranches"] == 1, f"Expected auto-resume fill, got {s_res}"
    assert s_res["config"]["call_symbol"] == "C-BTC-45000-221226"
    assert fresh_calls[-1] == "", f"5:31 PM auto-start must force fresh expiry (settlement_time=''), got {fresh_calls}"
    assert any(l["event"] == "SESSION_AUTO_START" for l in s_res["logs"])

    # 2) Non-fatal ENTRY_HALTED (Put rejected with immediate_or_cancel) -> PAUSED_NEXT_SESSION -> 0 loops -> resumes at 17:31 IST
    t_midday = datetime.datetime(2026, 12, 21, 15, 50, 30, tzinfo=ist).timestamp()
    clock2 = {"ts": t_midday}
    broker2 = PaperTradingBroker(initial_balance_usd=20.0)
    orders2 = []
    fail_once = {"put": True}

    def _place2(_m, sym, side, lots, px, ro=False):
        orders2.append((sym, side, lots, ro))
        if not ro and fail_once["put"] and sym.startswith("P-"):
            fail_once["put"] = False
            return {"success": False, "status": 400, "error": {"code": "immediate_or_cancel"}}
        return broker2.place_order(
            {"symbol": sym, "side": side, "order_type": "market_order", "size": lots, "leverage": 1, "contract_value": 0.001, "reduce_only": ro},
            px,
        )

    mgr2 = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q[sym]),
        get_available_balance_fn=lambda _m: float(broker2.snapshot()["balance_summary"]["available_balance"]),
        place_market_order_fn=_place2,
        get_spot_price_fn=lambda _u: 45000.0,
        resolve_fresh_legs_fn=_resolve_fresh,
        now_fn=lambda: clock2["ts"],
    )
    s_eh = mgr2.start({
        "mode": "paper", "side": "buy", "strategy_type": "straddle", "expiry_bucket": "0dte",
        "settlement_time": "2026-12-22T12:00:00Z",
        "call_symbol": "C-BTC-45000-211226", "put_symbol": "P-BTC-45000-211226",
        "call_strike": 45000.0, "put_strike": 45000.0, "contract_value": 0.001,
        "max_tranches": 1, "fee_buffer_pct": 0.0, "auto_resume_next_session": True, "auto_reenter": True,
    })
    assert s_eh["status"] == "PAUSED_NEXT_SESSION" and s_eh["running"] is False, f"Expected PAUSED_NEXT_SESSION, got {s_eh}"
    assert s_eh["session"]["pause_reason"] == "ENTRY_HALTED"
    assert s_eh["session"]["resume_ts"] == expected_resume_ts
    n_ord = len(orders2)
    assert n_ord == 3  # Call buy + Put reject + Call unwind
    for _ in range(5):
        mgr2.tick()
    assert len(orders2) == n_ord, "Must place ZERO additional orders while PAUSED_NEXT_SESSION"
    clock2["ts"] = t_after_531
    s_eh_res = mgr2.tick()
    assert s_eh_res["running"] is True and s_eh_res["metrics"]["entered_tranches"] == 1
    assert any(l["event"] == "SESSION_AUTO_START" for l in s_eh_res["logs"])

    # 3) Fatal auth ENTRY_HALTED (401 / ip_not_whitelisted) MUST stay hard STOPPED with resume_ts=0
    clock3 = {"ts": t_midday}
    mgr3 = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q[sym]),
        get_available_balance_fn=lambda _m: 20.0,
        place_market_order_fn=lambda *_a, **_kw: {"success": False, "status": 401, "error": {"code": "ip_not_whitelisted_for_api_key"}},
        get_spot_price_fn=lambda _u: 45000.0,
        resolve_fresh_legs_fn=_resolve_fresh,
        now_fn=lambda: clock3["ts"],
    )
    mgr3.start({
        "mode": "paper", "side": "buy", "strategy_type": "call", "expiry_bucket": "0dte",
        "settlement_time": "2026-12-22T12:00:00Z",
        "call_symbol": "C-BTC-45000-221226", "call_strike": 45000.0, "contract_value": 0.001,
        "max_tranches": 1, "fee_buffer_pct": 0.0, "auto_resume_next_session": True,
    })
    s_auth = mgr3.tick()  # 2nd consecutive non-transient Call error triggers ENTRY_HALTED
    assert s_auth["status"] == "STOPPED" and s_auth["running"] is False and s_auth["session"]["resume_ts"] == 0, f"Fatal auth must stay STOPPED! Got {s_auth}"

    # 4) stop() and toggling auto_resume_next_session=False both cancel PAUSED_NEXT_SESSION cleanly
    clock4 = {"ts": t_before_exp}
    mgr4 = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q[sym]),
        get_available_balance_fn=lambda _m: 20.0,
        place_market_order_fn=lambda *_a, **_kw: {"success": False},
        get_spot_price_fn=lambda _u: 45000.0,
        resolve_fresh_legs_fn=_resolve_fresh,
        now_fn=lambda: clock4["ts"],
    )
    mgr4.start({
        "mode": "paper", "side": "buy", "strategy_type": "straddle", "expiry_bucket": "0dte",
        "settlement_time": "2026-12-21T12:00:00Z",
        "call_symbol": "C-BTC-45000-211226", "put_symbol": "P-BTC-45000-211226",
        "call_strike": 45000.0, "put_strike": 45000.0, "contract_value": 0.001,
        "max_tranches": 1, "fee_buffer_pct": 0.0, "auto_resume_next_session": True,
    })
    s_stopped = mgr4.stop()
    assert s_stopped["status"] == "STOPPED" and s_stopped["session"]["resume_ts"] == 0 and s_stopped["session"]["pause_reason"] == ""
    mgr4.start({
        "mode": "paper", "side": "buy", "strategy_type": "straddle", "expiry_bucket": "0dte",
        "settlement_time": "2026-12-21T12:00:00Z",
        "call_symbol": "C-BTC-45000-211226", "put_symbol": "P-BTC-45000-211226",
        "call_strike": 45000.0, "put_strike": 45000.0, "contract_value": 0.001,
        "max_tranches": 1, "fee_buffer_pct": 0.0, "auto_resume_next_session": True,
    })
    s_toggled = mgr4.update_live_settings({"auto_resume_next_session": False})
    assert s_toggled["status"] == "STOPPED" and s_toggled["session"]["resume_ts"] == 0 and s_toggled["session"]["pause_reason"] == ""
    print("  OK PAUSED_NEXT_SESSION auto-resume (EXPIRY_CUTOFF, non-fatal ENTRY_HALTED, fatal auth guard, cancel paths) verified.")


def test_options_long_and_short_futures_strategy():
    """Verify Long Future & Short Future (margin sizing, leverage, ROE% TP/SL/TSL, Delta +/-1, auto re-entry, and option->future switch)."""
    from options_strategy import OptionsSpreadStrategyManager

    spot = 45000.0
    cv = 0.001
    q = {
        "BTCUSD": {"best_bid": 44999.0, "best_ask": 45000.0, "mark_price": 45000.0, "close": 45000.0, "spot_price": spot},
        "P-BTC-45000-221226": {"best_bid": 500.0, "best_ask": 510.0, "mark_price": 505.0, "close": 505.0, "spot_price": spot, "greeks": {"delta": -0.5, "gamma": 0.0003, "theta": -250.0, "vega": 8.0}},
    }

    # 1) LONG FUTURE (BUY BTCUSD, 100x leverage)
    broker1 = PaperTradingBroker(initial_balance_usd=5.0)
    orders1 = []

    def _place1(_m, sym, side, lots, px, ro=False):
        orders1.append((sym, side, lots, ro))
        return broker1.place_order(
            {"symbol": sym, "side": side, "order_type": "market_order", "size": lots, "leverage": 100, "contract_value": cv, "reduce_only": ro},
            px,
        )

    def _resolve_fut(prev_cfg):
        return {
            "strategy_type": "future",
            "otm_pct": 0.0,
            "future_symbol": "BTCUSD",
            "call_symbol": "",
            "put_symbol": "",
            "call_strike": 0.0,
            "put_strike": 0.0,
            "settlement_time": "",
            "expiry_bucket": "perp",
            "contract_value": cv,
            "tick_size": 0.5,
            "initial_margin_pct": 0.5,
            "taker_commission_rate": 0.0005,
            "spot_price": spot,
        }

    mgr1 = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q[sym]),
        get_available_balance_fn=lambda _m: 5.0,
        place_market_order_fn=_place1,
        get_spot_price_fn=lambda _u: spot,
        resolve_fresh_legs_fn=_resolve_fut,
    )
    s1 = mgr1.start({
        "mode": "paper", "underlying": "BTC", "strategy_type": "long_future",
        "future_symbol": "BTCUSD", "contract_value": cv, "leverage": 100,
        "max_tranches": 1, "tp_mode": "pct", "tp_value": 20.0, "sl_mode": "pct", "sl_value": 25.0,
        "fee_buffer_pct": 0.0, "auto_reenter": True,
    })
    assert s1["status"] == "ENTRIES_COMPLETE" and s1["running"] is True, f"Long Future failed to start: {s1}"
    assert s1["config"]["strategy_type"] == "future" and s1["config"]["side"] == "buy" and s1["config"]["leverage"] == 100
    assert s1["config"]["expiry_bucket"] == "perp"
    # 1 lot margin @ 100x = 45000 * 0.001 / 100 = $0.45 => $5.00 / $0.45 = 11 lots!
    assert s1["metrics"]["total_lots"] == 11, f"Expected 11 lots @ 100x margin, got {s1['metrics']['total_lots']}"
    assert s1["metrics"]["greeks"]["unit_delta"] == 1.0
    assert abs(s1["metrics"]["target_spread_px"] - 45090.0) < 0.01, f"Expected TP +20% ROE = 45090.0, got {s1['metrics']['target_spread_px']}"
    assert abs(s1["metrics"]["sl_spread_px"] - 44887.5) < 0.01, f"Expected SL -25% ROE = 44887.5, got {s1['metrics']['sl_spread_px']}"
    # Trigger TP (+20% ROE @ bid 45095) -> auto re-enters Cycle #2 LONG FUTURE
    q["BTCUSD"].update({"best_bid": 45095.0, "best_ask": 45096.0, "mark_price": 45095.0})
    s1_tp = mgr1.tick()
    assert s1_tp["cycle_no"] == 2 and s1_tp["config"]["strategy_type"] == "future" and s1_tp["config"]["leverage"] == 100
    assert any(l["event"] == "EXITED_TP" for l in s1_tp["logs"])

    # 2) SHORT FUTURE (SELL BTCUSD, 200x leverage)
    q["BTCUSD"].update({"best_bid": 45000.0, "best_ask": 45001.0, "mark_price": 45000.0})
    broker2 = PaperTradingBroker(initial_balance_usd=4.5)
    mgr2 = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q[sym]),
        get_available_balance_fn=lambda _m: 4.5,
        place_market_order_fn=lambda _m, sym, side, lots, px, ro=False: broker2.place_order(
            {"symbol": sym, "side": side, "order_type": "market_order", "size": lots, "leverage": 200, "contract_value": cv, "reduce_only": ro},
            px,
        ),
        get_spot_price_fn=lambda _u: spot,
        resolve_fresh_legs_fn=_resolve_fut,
    )
    s2 = mgr2.start({
        "mode": "paper", "underlying": "BTC", "strategy_type": "short_future",
        "future_symbol": "BTCUSD", "contract_value": cv, "leverage": 200,
        "max_tranches": 1, "tp_mode": "pct", "tp_value": 40.0, "sl_mode": "pct", "sl_value": 20.0,
        "fee_buffer_pct": 0.0, "auto_reenter": False,
    })
    assert s2["status"] == "ENTRIES_COMPLETE" and s2["config"]["side"] == "sell" and s2["config"]["leverage"] == 200
    # 1 lot margin @ 200x = 45000 * 0.001 / 200 = $0.225 => $4.50 / $0.225 = 20 lots!
    assert s2["metrics"]["total_lots"] == 20, f"Expected 20 lots @ 200x margin, got {s2['metrics']['total_lots']}"
    assert s2["metrics"]["greeks"]["unit_delta"] == -1.0
    assert abs(s2["metrics"]["target_spread_px"] - 44910.0) < 0.01, f"Expected Short TP 44910.0, got {s2['metrics']['target_spread_px']}"
    assert abs(s2["metrics"]["sl_spread_px"] - 45045.0) < 0.01, f"Expected Short SL 45045.0, got {s2['metrics']['sl_spread_px']}"
    s2_fe = mgr2.force_exit()
    assert s2_fe["status"] == "EXITED_MANUAL" and s2_fe["running"] is False

    # 3) Queue switch from active Option (Long Put) -> Long Future via update_live_settings
    mgr3 = OptionsSpreadStrategyManager(
        get_quote_fn=lambda sym: dict(q[sym]),
        get_available_balance_fn=lambda _m: 5.0,
        place_market_order_fn=lambda _m, sym, side, lots, px, ro=False: {"success": True, "result": {"fill_price": px}},
        get_spot_price_fn=lambda _u: spot,
        resolve_fresh_legs_fn=_resolve_fut,
    )
    mgr3.start({
        "mode": "paper", "underlying": "BTC", "strategy_type": "long_put",
        "put_symbol": "P-BTC-45000-221226", "put_strike": 45000.0, "contract_value": cv,
        "max_tranches": 1, "fee_buffer_pct": 0.0, "auto_reenter": True,
    })
    s3 = mgr3.update_live_settings({"strategy_type": "long_future", "leverage": 150})
    assert s3["config"]["reenter_strategy_type"] == "future" and s3["config"]["reenter_side"] == ""
    print("  OK Long/Short Perpetual Futures (100x/200x margin, ROE% TP/SL, Delta +/-1, auto re-entry, option->future switch) verified.")


def test_options_upcoming_vs_running_rules_isolation():
    import tempfile, os
    from options_strategy import OptionsSpreadStrategyManager

    spot = 46000.0
    cv = 0.001
    q = {
        "BTCUSD": {"best_bid": 46000.0, "best_ask": 46000.0, "close": 46000.0, "mark_price": 46000.0, "spot_price": spot},
    }

    def _resolve(_cfg):
        return {
            "strategy_type": "future",
            "future_symbol": "BTCUSD",
            "contract_value": cv,
            "tick_size": 0.5,
            "spot_price": spot,
            "otm_pct": 0.0,
        }

    with tempfile.TemporaryDirectory() as td:
        sf = os.path.join(td, "state.json")
        mgr = OptionsSpreadStrategyManager(
            get_quote_fn=lambda sym: dict(q[sym]),
            get_available_balance_fn=lambda _m: 5.0,
            place_market_order_fn=lambda _m, sym, side, lots, px, ro=False: {"success": True, "result": {"fill_price": px}},
            get_spot_price_fn=lambda _u: spot,
            resolve_fresh_legs_fn=_resolve,
            state_file=sf,
        )
        # Start Cycle #1: SHORT BTCUSD @ 46000, 100x, 4 tranches, 0.5% step, TP 50%, SL 20%, TSL ON (0% arm, 4% drop), Max SLs 3
        s1 = mgr.start({
            "mode": "paper", "underlying": "BTC", "strategy_type": "short_future",
            "future_symbol": "BTCUSD", "contract_value": cv, "tick_size": 0.5,
            "leverage": 100, "max_tranches": 4, "ladder_step_pct": 0.5,
            "tp_mode": "pct", "tp_value": 50.0, "sl_mode": "pct", "sl_value": 20.0,
            "tsl_enabled": True, "tsl_activate_pct": 0.0, "tsl_trail_pct": 4.0,
            "max_session_sls": 3, "auto_resume_next_session": True,
            "price_source": "bid_ask", "auto_reenter": True, "fee_buffer_pct": 0.0,
        })
        assert len(mgr.tranches) == 1 and mgr.status == "LADDERING"
        assert s1["upcoming_rules_diff_count"] == 0

        # 1) Default scope (omitted) while open cycle exists -> per-cycle rules queue ONLY for upcoming cycle!
        #    max_session_sls is GLOBAL and applies IMMEDIATELY, independent of current/upcoming cycle config!
        s_def = mgr.update_live_settings({
            "tp_value": 30.0,
            "sl_value": 15.0,
            "max_tranches": 2,
            "ladder_step_pct": 1.5,
            "tsl_enabled": False,
            "max_session_sls": 1,
            "price_source": "ltp",
        })
        # Running Cycle #1 per-cycle rules MUST be 100% unchanged!
        assert s_def["config"]["tp_value"] == 50.0
        assert s_def["config"]["sl_value"] == 20.0
        assert s_def["config"]["max_tranches"] == 4
        assert s_def["config"]["ladder_step_pct"] == 0.5
        assert s_def["config"]["tsl_enabled"] is True
        assert s_def["config"]["price_source"] == "bid_ask"
        assert s_def["status"] == "LADDERING" and s_def["entries_complete"] is False
        # Global Daily Max SLs MUST update immediately and MUST NOT live inside upcoming_rules!
        assert s_def["config"]["max_session_sls"] == 1 and s_def["session"]["max_sls"] == 1
        up = s_def["upcoming_rules"]
        assert "max_session_sls" not in up and "auto_resume_next_session" not in up
        assert up["tp_value"] == 30.0 and up["sl_value"] == 15.0 and up["max_tranches"] == 2
        assert up["ladder_step_pct"] == 1.5 and up["tsl_enabled"] is False
        assert up["price_source"] == "ltp"
        assert s_def["upcoming_rules_diff_count"] == 6

        # 2) Explicit scope="upcoming" queues entry_spread=46050 too; max_session_sls/auto_resume stay global
        s_up2 = mgr.update_live_settings({
            "scope": "upcoming",
            "entry_spread": 46050.0,
            "tp_mode": "pnl",
            "tp_value": 2.5,
            "max_session_sls": 2,
            "auto_resume_next_session": False,
        })
        assert s_up2["config"]["entry_spread"] == 0.0 and s_up2["config"]["tp_mode"] == "pct"
        assert s_up2["upcoming_rules"]["entry_spread"] == 46050.0 and s_up2["upcoming_rules"]["tp_mode"] == "pnl"
        assert s_up2["upcoming_rules"]["tp_value"] == 2.5
        assert s_up2["config"]["max_session_sls"] == 2 and s_up2["session"]["max_sls"] == 2
        assert s_up2["config"]["auto_resume_next_session"] is False and s_up2["session"]["auto_resume_next_session"] is False
        assert "max_session_sls" not in s_up2["upcoming_rules"] and "auto_resume_next_session" not in s_up2["upcoming_rules"]

        # 3) Explicit scope="running" amends ONLY Cycle #1 per-cycle rules; upcoming rules stay untouched;
        #    and global auto_resume_next_session=True applies globally across all cycles!
        s_run = mgr.update_live_settings({
            "scope": "running",
            "max_tranches": 1,
            "tp_value": 10.0,
            "sl_value": 40.0,
            "tsl_trail_pct": 6.0,
            "auto_resume_next_session": True,
        })
        assert s_run["config"]["max_tranches"] == 1
        assert s_run["entries_complete"] is True and s_run["status"] == "ENTRIES_COMPLETE"
        assert s_run["config"]["tp_value"] == 10.0 and s_run["config"]["sl_value"] == 40.0
        assert s_run["config"]["tsl_trail_pct"] == 6.0
        assert s_run["config"]["auto_resume_next_session"] is True and s_run["session"]["auto_resume_next_session"] is True
        # Upcoming rules MUST still keep earlier values (and preserved originals for newly edited keys!)
        up_after = s_run["upcoming_rules"]
        assert up_after["max_tranches"] == 2, f"Upcoming max_tranches overwritten: {up_after}"
        assert up_after["tp_mode"] == "pnl" and up_after["tp_value"] == 2.5
        assert up_after["sl_value"] == 15.0 and up_after["ladder_step_pct"] == 1.5
        assert up_after["tsl_enabled"] is False
        assert up_after["tsl_trail_pct"] == 4.0, f"Upcoming tsl_trail_pct should preserve original 4.0: {up_after}"
        assert "max_session_sls" not in up_after and "auto_resume_next_session" not in up_after
        assert up_after["entry_spread"] == 46050.0 and up_after["price_source"] == "ltp"
        assert any("Running Cycle #1 rules updated:" in l["message"] for l in s_run["logs"])

        # 4) Verify persistence across reload
        mgr_reload = OptionsSpreadStrategyManager(
            get_quote_fn=lambda sym: dict(q[sym]),
            get_available_balance_fn=lambda _m: 5.0,
            place_market_order_fn=lambda _m, sym, side, lots, px, ro=False: {"success": True, "result": {"fill_price": px}},
            get_spot_price_fn=lambda _u: spot,
            resolve_fresh_legs_fn=_resolve,
            state_file=sf,
        )
        assert mgr_reload.config.tp_value == 10.0 and mgr_reload.config.max_tranches == 1
        assert mgr_reload.config.max_session_sls == 2 and mgr_reload.config.auto_resume_next_session is True
        assert mgr_reload.config.resolved_upcoming_rules()["tp_value"] == 2.5
        assert mgr_reload.config.resolved_upcoming_rules()["tsl_trail_pct"] == 4.0

        # 5) Trigger TP on Cycle #1 (short @ 46000, 100x, +10% ROE = 0.1% move = -46 pts -> 45954)
        #    Cycle #2 MUST inherit the queued UPCOMING rules AND preserve global Daily Max SLs!
        q["BTCUSD"].update({"best_bid": 45950.0, "best_ask": 45950.0, "close": 45950.0, "mark_price": 45950.0})
        s_re = mgr_reload.tick()
        assert s_re["cycle_no"] == 2
        assert s_re["status"] == "ARMED_WAITING_T1" and s_re["metrics"]["entered_tranches"] == 0
        c2 = s_re["config"]
        assert c2["tp_mode"] == "pnl" and c2["tp_value"] == 2.5
        assert c2["sl_mode"] == "pct" and c2["sl_value"] == 15.0
        assert c2["max_tranches"] == 2 and c2["ladder_step_pct"] == 1.5
        assert c2["tsl_enabled"] is False and c2["tsl_trail_pct"] == 4.0
        assert c2["max_session_sls"] == 2 and c2["auto_resume_next_session"] is True
        assert c2["price_source"] == "ltp" and c2["entry_spread"] == 46050.0
        assert c2["next_rules"] == {} and s_re["upcoming_rules_diff_count"] == 0
        # Price climbs to 46060 >= 46050 -> Cycle #2 T1 enters!
        q["BTCUSD"].update({"best_bid": 46060.0, "best_ask": 46060.0, "close": 46060.0, "mark_price": 46060.0})
        s_c2_ent = mgr_reload.tick()
        assert s_c2_ent["status"] == "LADDERING" and s_c2_ent["metrics"]["entered_tranches"] == 1
        print("  OK Upcoming vs Running Cycle rule isolation (default upcoming, explicit running, reload, next-cycle apply & entry_spread) verified.")


def test_model_analysis_isolation():
    """Verify TerminalHandler._run_model_analysis strictly isolates sfc3 and breakout payloads."""
    from server import TerminalHandler

    base_t = 1797000000
    candles = []
    px = 50000.0
    for i in range(60):
        px += 10.0 if (i % 3 == 0) else -6.0
        candles.append({"time": base_t + i * 900, "open": px, "high": px + 25.0, "low": px - 25.0, "close": px + 5.0, "volume": 100.0})

    for mdl in ("sfc3", "breakout", "supertrend", "avwap"):
        res_m = TerminalHandler._run_model_analysis(None, mdl, candles, {})
        assert res_m.get("model") == mdl, f"Expected analysis model {mdl}, got {res_m.get('model')}"
        for bucket in ("live", "in_process", "concluded"):
            for item in res_m.get(bucket) or []:
                assert item.get("model") == mdl, f"Cross-model leak in {mdl}.{bucket}: {item.get('model')}"
    print("  OK TerminalHandler._run_model_analysis isolation (sfc3 vs breakout vs supertrend) verified.")


def test_supertrend_ema200_adx_engine():
    """Verify Supertrend + EMA(200) + ADX(14) causal signals, fee gate, trail vs RR exits, net stats & real cache smoke test."""
    import json
    import os
    from pathlib import Path
    from server import TerminalHandler

    base_t = 1790000000

    def _mk_bar(idx, o, h, l, c, v=100.0):
        return {"time": base_t + idx * 3600, "open": float(o), "high": float(h), "low": float(l), "close": float(c), "volume": float(v)}

    # 1. Warm-up guard returns clean empty result when insufficient candles
    short_candles = [_mk_bar(i, 100, 102, 99, 101) for i in range(60)]
    res_empty = SupertrendScanner(SupertrendConfig(ema_period=200)).scan(short_candles)
    assert res_empty["model"] == "supertrend"
    assert res_empty["summary"]["total_detected"] == 0
    assert res_empty["series"] == []

    # 2. Deterministic Long flip gated by EMA & ADX
    # Build gentle uptrend -> sharp pullback to flip ST bearish -> rebound to flip ST bullish above EMA
    candles = []
    px = 100.0
    idx = 0
    # 100 bars slow climb (EMA well below price)
    for _ in range(100):
        o = px
        c = px + 0.5
        candles.append(_mk_bar(idx, o, max(o, c) + 0.4, min(o, c) - 0.4, c))
        px = c
        idx += 1
    # Pullback 6 bars (flips ST bearish while staying ABOVE EMA50!)
    for _ in range(6):
        o = px
        c = px - 1.5
        candles.append(_mk_bar(idx, o, max(o, c) + 0.4, min(o, c) - 0.4, c))
        px = c
        idx += 1
    # Strong breakout recovery 25 bars (triggers ST bullish flip above EMA50)
    for _ in range(25):
        o = px
        c = px + 2.5
        candles.append(_mk_bar(idx, o, max(o, c) + 0.5, min(o, c) - 0.5, c))
        px = c
        idx += 1

    cfg_long = SupertrendConfig(atr_period=10, multiplier=2.5, ema_period=50, adx_period=14, adx_min=15.0, min_risk_pct=0.5, exit_mode="trail", max_hold_bars=40)
    res_long = SupertrendScanner(cfg_long).scan(candles)
    assert res_long["model"] == "supertrend"
    assert len(res_long["series"]) == len(candles)
    all_long = res_long["live"] + res_long["concluded"]
    assert any(p["direction"] == "LONG" for p in all_long), f"Expected deterministic LONG flip, got {res_long['summary']}"
    for p in all_long:
        assert p["id"].startswith("st_10_25_")
        assert p["ema"] is not None and p["adx"] is not None and p["fee_pct_of_r"] >= 0.0
        # Verify causal entry at O[sig_bar + 1]
        sb = p["supertrend"]["sig_bar"]
        eb = p["supertrend"]["entry_bar"]
        assert eb == sb + 1
        assert abs(p["levels"]["entry"] - candles[eb]["open"]) < 1e-6

    # 3. Deterministic Short flip (exact mirror!)
    inv_candles = []
    px = 200.0
    idx = 0
    for _ in range(100):
        o = px
        c = px - 0.5
        inv_candles.append(_mk_bar(idx, o, max(o, c) + 0.4, min(o, c) - 0.4, c))
        px = c
        idx += 1
    # Pullback 6 bars (flips ST bullish while staying BELOW EMA50!)
    for _ in range(6):
        o = px
        c = px + 1.5
        inv_candles.append(_mk_bar(idx, o, max(o, c) + 0.4, min(o, c) - 0.4, c))
        px = c
        idx += 1
    for _ in range(25):
        o = px
        c = px - 2.5
        inv_candles.append(_mk_bar(idx, o, max(o, c) + 0.5, min(o, c) - 0.5, c))
        px = c
        idx += 1
    res_short = SupertrendScanner(cfg_long).scan(inv_candles)
    all_short = res_short["live"] + res_short["concluded"]
    assert any(p["direction"] == "SHORT" for p in all_short), f"Expected deterministic SHORT flip, got {res_short['summary']}"

    # 3b. Verify EMA filter strictly blocks a bullish flip below EMA50!
    ema_block_candles = []
    px = 100.0
    idx = 0
    for _ in range(100):
        o = px
        c = px + 0.5
        ema_block_candles.append(_mk_bar(idx, o, max(o, c) + 0.4, min(o, c) - 0.4, c))
        px = c
        idx += 1
    for _ in range(10):
        o = px
        c = px - 2.2
        ema_block_candles.append(_mk_bar(idx, o, max(o, c) + 0.5, min(o, c) - 0.5, c))
        px = c
        idx += 1
    for _ in range(25):
        o = px
        c = px + 2.5
        ema_block_candles.append(_mk_bar(idx, o, max(o, c) + 0.5, min(o, c) - 0.5, c))
        px = c
        idx += 1
    res_ema_blk = SupertrendScanner(cfg_long).scan(ema_block_candles)
    assert res_ema_blk["summary"]["completed_total"] == 0, "Expected EMA(50) filter to block flip below EMA"

    # 4. ADX filter strictly blocks low-ADX choppy flips (ADX ~9.8)
    adx_candles = []
    px = 100.0
    for k in range(120):
        d = 3.0 if (k % 8 in (0, 1, 2, 3)) else -3.0
        o = px
        c = px + d
        adx_candles.append(_mk_bar(k, o, max(o, c) + 1.0, min(o, c) - 1.0, c))
        px = c
    res_adx_open = SupertrendScanner(SupertrendConfig(atr_period=10, multiplier=1.5, ema_period=50, adx_period=14, adx_min=0.0, min_risk_pct=0.0, exit_mode="trail")).scan(adx_candles)
    open_sigs = res_adx_open["live"] + res_adx_open["concluded"]
    assert len(open_sigs) >= 5 and all(p["adx"] is not None and p["adx"] < 20.0 for p in open_sigs)
    cfg_hi_adx = SupertrendConfig(atr_period=10, multiplier=1.5, ema_period=50, adx_period=14, adx_min=20.0, min_risk_pct=0.0, exit_mode="trail")
    res_adx_blocked = SupertrendScanner(cfg_hi_adx).scan(adx_candles)
    assert res_adx_blocked["summary"]["completed_total"] == 0, "Expected ADX>=20 filter to block choppy flips"

    # 5. Fee-drag min_risk_pct gate strictly rejects signals & counts skipped_fee_gate
    cfg_hi_risk = SupertrendConfig(atr_period=10, multiplier=2.5, ema_period=50, adx_period=14, adx_min=0.0, min_risk_pct=4.99, exit_mode="trail")
    res_fee_gate = SupertrendScanner(cfg_hi_risk).scan(candles)
    assert res_fee_gate["summary"]["skipped_fee_gate"] >= 1, "Expected min_risk_pct gate to skip tight signals"

    # 6. Fixed R:R mode + Net-of-fee stats (0.138% RT) + TIMED_OUT MTM honesty
    cfg_rr = SupertrendConfig(atr_period=10, multiplier=2.5, ema_period=50, adx_period=14, adx_min=0.0, min_risk_pct=0.5, exit_mode="rr", rr_ratio=2.0, rr_t2_ratio=3.5, max_hold_bars=12, fee_rt_pct=0.138)
    # Add 30 flat continuation bars so trade definitely concludes/times out
    flat_tail = list(candles)
    for k in range(30):
        c_last = flat_tail[-1]["close"]
        flat_tail.append(_mk_bar(len(flat_tail), c_last, c_last + 0.3, c_last - 0.3, c_last + 0.05))
    res_rr = SupertrendScanner(cfg_rr).scan(flat_tail)
    sm_rr = res_rr["summary"]
    assert sm_rr["concluded_count"] >= 1
    assert sm_rr["profit_factor_net"] is not None
    assert sm_rr["total_return_pct"] is not None and sm_rr["net_return_pct"] is not None
    assert sm_rr["net_return_pct"] < sm_rr["total_return_pct"], "Net return must be strictly less than gross after 0.138% RT fee"
    for p in res_rr["concluded"]:
        assert p["net_return_pct"] is not None
        assert p["execution"]["return_pct"] is not None
        assert p["net_return_pct"] <= p["execution"]["return_pct"] + 0.01

    # 7. Real worst-case SL-before-TP check: in RR mode, bar hitting BOTH SL and TP on same candle resolves as FAILED
    rr_tie_candles = list(candles)
    # Find where first entry happens when scanning without tail
    res_find = SupertrendScanner(SupertrendConfig(atr_period=10, multiplier=2.5, ema_period=50, adx_period=14, adx_min=0.0, min_risk_pct=0.5, exit_mode="rr", rr_ratio=1.5, rr_t2_ratio=0.0)).scan(rr_tie_candles)
    target_p = (res_find["live"] + res_find["concluded"])[0]
    eb = target_p["supertrend"]["entry_bar"]
    sl_px = target_p["levels"]["init_stop"]
    t1_px = target_p["levels"]["t1"]
    rr_tie_candles[eb] = _mk_bar(eb, target_p["levels"]["entry"], max(t1_px, sl_px) + 5.0, min(t1_px, sl_px) - 5.0, target_p["levels"]["entry"])
    res_tie = SupertrendScanner(SupertrendConfig(atr_period=10, multiplier=2.5, ema_period=50, adx_period=14, adx_min=0.0, min_risk_pct=0.5, exit_mode="rr", rr_ratio=1.5, rr_t2_ratio=0.0)).scan(rr_tie_candles)
    tie_p = next(x for x in res_tie["concluded"] if x["id"] == target_p["id"])
    assert tie_p["status_code"] == "FAILED", f"Expected worst-case SL-before-TP on simultaneous bar, got {tie_p['status_code']}"

    # 8. Real candle cache smoke test (if delta_candles_cache.json is present)
    cache_candidates = [
        Path(__file__).resolve().parent / "delta_candles_cache.json",
        Path("/Users/vaibhav/.gemini/antigravity/brain/5037c87d-0427-4403-beaf-21c385d4e859/scratch/delta_candles_cache.json"),
    ]
    cache_path = None
    for cand in cache_candidates:
        try:
            if cand.exists() and os.access(cand, os.R_OK):
                cache_path = cand
                break
        except OSError:
            continue
    if cache_path:
        raw_cache = json.loads(cache_path.read_text(encoding="utf-8"))
        cd = raw_cache.get("candles", raw_cache)
        for sym in ("BTCUSD", "ETHUSD", "SOLUSD"):
            for tf in ("1h", "4h"):
                c_list = cd.get(f"{sym}_{tf}") or (cd.get(sym, {}).get(tf) if isinstance(cd.get(sym), dict) else None) or []
                if len(c_list) >= 210:
                    r_real = SupertrendScanner(SupertrendConfig()).scan(c_list)
                    sm_r = r_real["summary"]
                    print(f"    [CACHE] {sym} {tf}: N={sm_r['concluded_count']} WR_N={sm_r['win_rate_net']}% PF_N={sm_r['profit_factor_net']} Net={sm_r['net_return_pct']}% Skip={sm_r['skipped_fee_gate']}")
    else:
        print("    [CACHE] delta_candles_cache.json not accessible in sandbox; synthetic checks complete.")

    print("  OK Supertrend + EMA(200) + ADX(14) engine (warmup, Long/Short, ADX gate, fee gate, trail vs RR, SL-before-TP, net stats) verified.")


def test_cross_strategy_lock():
    import os
    import tempfile
    import server
    from options_strategy import OptionsSpreadStrategyManager

    with tempfile.TemporaryDirectory() as tmpdir:
        guards_path = os.path.join(tmpdir, "terminal_guards.json")
        opt_state_path = os.path.join(tmpdir, "options_strategy_state.json")

        st = server.AppState()
        st._guards_file = guards_path
        st.cross_strategy_lock = "lock"
        st.paper.balance_usd = 10000.0
        st.last_prices["BTCUSD"] = 50000.0

        # Stub Delta product meta & ticker so test is 100% offline/deterministic
        st.delta.get_product_meta = lambda sym: {
            "id": 27 if sym == "BTCUSD" else 999,
            "symbol": sym,
            "contract_value": 0.001,
            "tick_size": 0.5,
            "max_leverage": 200,
        }
        st.delta.get_ticker = lambda sym: {"close": 50000.0, "mark_price": 50000.0}

        placed_opt_orders = []
        now_box = [1766000000.0]

        def fake_quote(sym):
            if sym == "BTCUSD":
                return {
                    "bid": 49999.0,
                    "ask": 50001.0,
                    "best_bid": 49999.0,
                    "best_ask": 50001.0,
                    "close": 50000.0,
                    "ltp": 50000.0,
                    "mark_price": 50000.0,
                    "spot_price": 50000.0,
                }
            return {
                "bid": 1000.0,
                "ask": 1010.0,
                "best_bid": 1000.0,
                "best_ask": 1010.0,
                "close": 1005.0,
                "ltp": 1005.0,
                "mark_price": 1005.0,
                "spot_price": 50000.0,
            }

        def fake_place_opt(mode, symbol, side, size, price=None, reduce_only=False):
            placed_opt_orders.append({"mode": mode, "symbol": symbol, "side": side, "size": size, "reduce_only": reduce_only})
            return {"success": True, "fill_price": 50000.0 if symbol == "BTCUSD" else 1005.0, "order_id": f"ORD-{len(placed_opt_orders)}"}

        def fake_resolve_fresh(cfg):
            if cfg.is_future:
                return {"strategy_type": "future", "future_symbol": "BTCUSD", "spot_price": 50000.0, "contract_value": 0.001, "tick_size": 0.5}
            return {"strategy_type": "straddle", "call_symbol": "C-BTC-50000-251226", "put_symbol": "P-BTC-50000-251226", "spot_price": 50000.0}

        st.options_strategy = OptionsSpreadStrategyManager(
            get_quote_fn=fake_quote,
            get_available_balance_fn=lambda _m: 1000.0,
            place_market_order_fn=fake_place_opt,
            get_spot_price_fn=lambda _u: 50000.0,
            resolve_fresh_legs_fn=fake_resolve_fresh,
            set_leverage_fn=lambda _m, _s, _l: {"success": True},
            check_cross_lock_fn=st._opt_check_cross_lock,
            state_file=opt_state_path,
            now_fn=lambda: now_box[0],
        )

        # 1. Default mode is "lock" and persists across reload
        assert st.get_cross_strategy_lock() == "lock"
        st.set_cross_strategy_lock("allow_both")
        assert st.get_cross_strategy_lock() == "allow_both"
        st2 = server.AppState()
        st2._guards_file = guards_path
        st2._load_guards_locked()
        assert st2.get_cross_strategy_lock() == "allow_both", "Expected allow_both to persist across reload"
        st.set_cross_strategy_lock("lock")
        assert st.get_cross_strategy_lock() == "lock"

        # 2. F3 ALGO armed on BTCUSD blocks F4 FnO BTCUSD future start(), but ALLOWS BTC options!
        st.update_algo_config({
            "enabled": True,
            "mode": "paper",
            "fund_pct": 10.0,
            "armed_charts": [{"pane": 0, "symbol": "BTCUSD", "resolution": "15m", "model": "breakout"}],
        })
        fut_payload = {
            "mode": "paper",
            "underlying": "BTC",
            "strategy_type": "long_future",
            "future_symbol": "BTCUSD",
            "side": "buy",
            "leverage": 100,
            "max_tranches": 1,
            "entry_spread": 0,
            "tp_mode": "pct",
            "tp_value": 20,
            "sl_mode": "pct",
            "sl_value": 25,
            "auto_reenter": True,
            "contract_value": 0.001,
            "tick_size": 0.5,
        }
        blocked = st.options_strategy.start(fut_payload)
        assert not blocked["success"] and blocked.get("cross_lock_conflict", {}).get("conflict") is True
        assert blocked["cross_lock_conflict"]["has_strategy_conflict"] is True
        assert len(placed_opt_orders) == 0, "Blocked F4 start must not place orders"

        # Options on BTC should NOT be blocked by F3 BTCUSD futures!
        opt_check = st.check_cross_lock_conflict("f4", ["C-BTC-50000-251226", "P-BTC-50000-251226"], "paper")
        assert opt_check["conflict"] is False, f"Expected options not to conflict with BTCUSD future, got {opt_check}"

        # 3. F4 FnO 5:31 PM IST SESSION_AUTO_START is blocked cleanly when F3 ALGO is armed on BTCUSD
        from options_strategy import OptionsStrategyConfig
        st.options_strategy.config = OptionsStrategyConfig.from_dict(fut_payload)
        st.options_strategy.status = "PAUSED_SESSION_SL"
        st.options_strategy.running = False
        st.options_strategy.session_resume_ts = int(now_box[0]) - 1
        snap_sched = st.options_strategy.tick()
        assert snap_sched["status"] == "STOPPED", f"Expected STOPPED (no 15s loop) on locked 5:31 PM resume, got {snap_sched['status']}"
        assert snap_sched["running"] is False
        assert any(l["event"] == "CROSS_LOCK_BLOCKED" for l in snap_sched["logs"])
        assert len(placed_opt_orders) == 0

        # 4. F4 FnO AUTO_REENTER is blocked cleanly when F3 ALGO becomes armed on BTCUSD
        with st.options_strategy._lock:
            st.options_strategy._last_reenter_blocked_by_lock = False
            re_ok = st.options_strategy._auto_reenter_locked(st.options_strategy.config, force_fresh_expiry=False)
            assert re_ok is False and st.options_strategy._last_reenter_blocked_by_lock is True
        assert len(placed_opt_orders) == 0

        # 5. Pause F3 via resolve_cross_lock_conflict keeps Cross-Lock ON and allows F4 start
        res_pause_f3 = st.resolve_cross_lock_conflict({"action": "pause_other", "target": "f4", "symbols": ["BTCUSD"]})
        assert res_pause_f3["success"] and res_pause_f3["cross_strategy_lock"] == "lock"
        assert st.algo_config["enabled"] is False and len(st.algo_config["armed_charts"]) == 0
        started_f4 = st.options_strategy.start(fut_payload)
        assert started_f4["success"] and started_f4["running"] is True
        assert len(placed_opt_orders) == 1

        # 6. With F4 active on BTCUSD, F3 execute_algo_signal skips with CROSS_STRATEGY_LOCKED
        sig_res, sig_code = st.execute_algo_signal({
            "mode": "paper",
            "symbol": "BTCUSD",
            "resolution": "15m",
            "model": "breakout",
            "pattern_id": "xlock-test-1",
            "pattern_name": "N-BAR TEST",
            "side": "buy",
            "entry_price": 50000.0,
            "stop_loss": 49500.0,
            "take_profit": 51000.0,
        })
        assert sig_code == 200 and sig_res["skipped"] is True and sig_res["reason"] == "CROSS_STRATEGY_LOCKED", sig_res

        # 7. F3 resolve_cross_lock_conflict("pause_other", "f3") stops F4 monitor without force-closing open tranches!
        res_pause_f4 = st.resolve_cross_lock_conflict({"action": "pause_other", "target": "f3", "symbols": ["BTCUSD"]})
        assert res_pause_f4["success"] and res_pause_f4["cross_strategy_lock"] == "lock"
        assert st.options_strategy.running is False
        assert len(st.options_strategy.tranches) == 1, "Stopping F4 under cross-lock must NOT force-close open tranches"

        # 8. Unowned open PAPER position on BTCUSD blocks F4 start with has_open_position_conflict == True
        st.options_strategy.status = "EXITED_MANUAL"
        st.options_strategy.tranches = []
        r_pos = st.paper.place_order(
            {"symbol": "BTCUSD", "side": "buy", "order_type": "market_order", "size": 1, "leverage": 50, "stop_loss": 49000.0, "take_profit": 52000.0},
            market_price=50000.0,
        )
        assert r_pos["success"]
        pos_blocked = st.options_strategy.start(fut_payload)
        assert not pos_blocked["success"] and pos_blocked["cross_lock_conflict"]["has_open_position_conflict"] is True

        # 9. Switching to allow_both permits F4 and F3 simultaneously on BTCUSD
        st.resolve_cross_lock_conflict({"action": "allow_both", "target": "f4", "symbols": ["BTCUSD"]})
        assert st.get_cross_strategy_lock() == "allow_both"
        started_both = st.options_strategy.start(fut_payload)
        assert started_both["success"] and started_both["running"] is True
        st.update_algo_config({
            "enabled": True,
            "mode": "paper",
            "one_per_symbol": False,
            "fund_pct": 10.0,
            "armed_charts": [{"pane": 0, "symbol": "BTCUSD", "resolution": "15m", "model": "breakout"}],
        })
        chk_both = st.check_cross_lock_conflict("f3", ["BTCUSD"], "paper")
        assert chk_both["conflict"] is False
        sig_res2, _ = st.execute_algo_signal({
            "mode": "paper",
            "symbol": "BTCUSD",
            "resolution": "15m",
            "model": "breakout",
            "pattern_id": "xlock-test-2",
            "pattern_name": "N-BAR ALLOW BOTH",
            "side": "buy",
            "one_per_symbol": False,
            "entry_price": 50000.0,
            "stop_loss": 49500.0,
            "take_profit": 51000.0,
        })
        assert sig_res2.get("reason") != "CROSS_STRATEGY_LOCKED", sig_res2
        assert sig_res2.get("executed") is True, sig_res2

    print("  OK Cross-Strategy Symbol Lock (lock/allow_both, F3↔F4 blocking, 5:31 PM resume, auto re-enter, open pos, resolve) verified.")


def test_options_p0_safety_fixes():
    import datetime as _dt
    from options_strategy import OptionsSpreadStrategyManager

    # 1. Fee-adjusted PnL & TSL floor on 150x perpetual future (breakeven ~17.7% ROE)
    now_ts = [_dt.datetime(2026, 12, 26, 10, 0, 0, tzinfo=_dt.timezone.utc).timestamp()]
    fut_px = [50000.0]
    orders = []

    def q_fut(sym):
        return {
            "best_bid": fut_px[0],
            "best_ask": fut_px[0],
            "close": fut_px[0],
            "mark_price": fut_px[0],
            "spot_price": fut_px[0],
        }

    def place_fut(mode, sym, side, size, price=None, reduce_only=False):
        orders.append({"sym": sym, "side": side, "size": size, "reduce_only": reduce_only})
        return {"success": True, "fill_price": fut_px[0], "order_id": f"F-{len(orders)}"}

    mgr = OptionsSpreadStrategyManager(
        get_quote_fn=q_fut,
        get_available_balance_fn=lambda _m: 100.0,
        place_market_order_fn=place_fut,
        get_spot_price_fn=lambda _u: fut_px[0],
        now_fn=lambda: now_ts[0],
    )
    snap = mgr.start({
        "mode": "paper",
        "underlying": "BTC",
        "strategy_type": "long_future",
        "future_symbol": "BTCUSD",
        "side": "buy",
        "leverage": 150,
        "contract_value": 0.001,
        "taker_commission_rate": 0.0005,
        "fee_buffer_pct": 2.0,
        "fee_adjust_pnl": True,
        "max_tranches": 1,
        "tp_mode": "pct",
        "tp_value": 100.0,
        "sl_mode": "pct",
        "sl_value": 50.0,
        "tsl_enabled": True,
        "tsl_activate_pct": 10.0,
        "tsl_trail_pct": 9.0,
        "auto_reenter": False,
    })
    assert snap["success"] and snap["metrics"]["fee_adjust_active"] is True
    assert 17.0 <= snap["metrics"]["breakeven_fee_pct"] <= 18.5, snap["metrics"]

    # Move BTC +0.08% (+12% GROSS ROE, still NEGATIVE net after 17.7% fee breakeven!)
    fut_px[0] = 50040.0
    s_neg = mgr.tick()
    assert s_neg["metrics"]["gross_pnl_usd"] > 0.0
    assert s_neg["metrics"]["combined_pnl_usd"] < 0.0, "Net PnL must be negative below fee breakeven!"
    assert s_neg["metrics"]["tsl_active"] is False, "TSL must NOT falsely arm on gross +12% when fee breakeven is ~17.7%!"

    # Move BTC +0.20% (+30% GROSS ROE -> ~+12.3% NET ROE >= 10% arm threshold!)
    fut_px[0] = 50100.0
    s_arm = mgr.tick()
    assert s_arm["metrics"]["combined_pnl_pct"] >= 10.0
    assert s_arm["metrics"]["tsl_active"] is True, "TSL should arm once NET ROE crosses threshold!"

    # 2. Short-option posted-margin ROE% denominator (prevents raw-premium ROE% overstatement)
    opt_px = [1000.0]

    def q_opt(sym):
        return {
            "best_bid": opt_px[0],
            "best_ask": opt_px[0],
            "close": opt_px[0],
            "mark_price": opt_px[0],
            "spot_price": 50000.0,
        }

    def place_opt(mode, sym, side, size, price=None, reduce_only=False):
        return {"success": True, "fill_price": opt_px[0], "order_id": "O-1"}

    mgr_o = OptionsSpreadStrategyManager(
        get_quote_fn=q_opt,
        get_available_balance_fn=lambda _m: 500.0,
        place_market_order_fn=place_opt,
        get_spot_price_fn=lambda _u: 50000.0,
        now_fn=lambda: now_ts[0],
    )
    so = mgr_o.start({
        "mode": "paper",
        "underlying": "BTC",
        "strategy_type": "straddle",
        "side": "sell",
        "call_symbol": "C-BTC-50000-020127",
        "put_symbol": "P-BTC-50000-020127",
        "settlement_time": "2027-01-02T12:00:00Z",
        "leverage": 100,
        "contract_value": 0.001,
        "fee_buffer_pct": 2.0,
        "short_option_margin_roe": True,
        "max_tranches": 1,
        "tp_mode": "pct",
        "tp_value": 90.0,
        "sl_mode": "pct",
        "sl_value": 90.0,
        "auto_reenter": False,
    })
    assert so["metrics"]["short_option_margin_roe_active"] is True
    # Margin per lot = 2 * 50000 * 0.001 / 100 + 2.0 = $3.00 (larger than raw premium $2.00)
    assert so["metrics"]["total_entry_cost"] > so["metrics"]["total_lots"] * 2.0, so["metrics"]

    # 3. Emergency SL kill-switch while entries_complete == False (prevents runaway -165% drawdown)
    fut2 = [50000.0]
    mgr_e = OptionsSpreadStrategyManager(
        get_quote_fn=lambda _s: {"best_bid": fut2[0], "best_ask": fut2[0], "close": fut2[0], "mark_price": fut2[0], "spot_price": fut2[0]},
        get_available_balance_fn=lambda _m: 100.0,
        place_market_order_fn=lambda mode, sym, side, size, price=None, reduce_only=False: {"success": True, "fill_price": fut2[0], "order_id": "E-1"},
        get_spot_price_fn=lambda _u: fut2[0],
        now_fn=lambda: now_ts[0],
    )
    se = mgr_e.start({
        "mode": "paper",
        "underlying": "BTC",
        "strategy_type": "long_future",
        "future_symbol": "BTCUSD",
        "side": "buy",
        "leverage": 10,
        "contract_value": 0.001,
        "fee_buffer_pct": 0.0,
        "max_tranches": 3,
        "ladder_step_pct": 10.0,  # T2 won't trigger until -10% drop (=-100% ROE)
        "sl_mode": "pct",
        "sl_value": 25.0,
        "emergency_sl_pct": 60.0,
        "auto_reenter": True,  # Must NOT auto-reenter on emergency kill-switch!
    })
    assert se["entries_complete"] is False
    # Normal -20% ROE pullback (-2% price) must NOT trip emergency SL
    fut2[0] = 49000.0
    se_mid = mgr_e.tick()
    assert se_mid["running"] is True and se_mid["status"] == "LADDERING"
    # Runaway -65% ROE drop (-6.5% price) MUST trip emergency SL and STOP (allow_reenter=False)
    fut2[0] = 46750.0
    se_em = mgr_e.tick()
    assert se_em["status"] == "EXITED_SL" and se_em["running"] is False
    assert any("EMERGENCY SL HIT" in l["message"] for l in se_em["logs"])

    # 4. 2-hour expiry_cutoff_mins blocks BOTH Tranche 1 AND laddering of existing tranches
    now_cut = _dt.datetime(2026, 12, 26, 11, 0, 0, tzinfo=_dt.timezone.utc).timestamp()  # 60 min before 12:00Z expiry
    mgr_c = OptionsSpreadStrategyManager(
        get_quote_fn=lambda _s: {"best_bid": 500.0, "best_ask": 500.0, "close": 500.0, "mark_price": 500.0, "spot_price": 50000.0},
        get_available_balance_fn=lambda _m: 500.0,
        place_market_order_fn=lambda mode, sym, side, size, price=None, reduce_only=False: {"success": True, "fill_price": 500.0, "order_id": "C-1"},
        get_spot_price_fn=lambda _u: 50000.0,
        now_fn=lambda: now_cut,
    )
    sc = mgr_c.start({
        "mode": "paper",
        "underlying": "BTC",
        "strategy_type": "straddle",
        "side": "sell",
        "call_symbol": "C-BTC-50000-261226",
        "put_symbol": "P-BTC-50000-261226",
        "settlement_time": "2026-12-26T12:00:00Z",
        "fee_buffer_pct": 0.0,
        "expiry_cutoff_mins": 120,
        "auto_resume_next_session": False,
    })
    assert sc["running"] is False and any(l["event"] == "EXPIRY_CUTOFF" for l in sc["logs"])

    print("  OK options_strategy P0 safety fixes (fee-adjusted PnL/TSL, short-option margin ROE%, emergency SL kill-switch, 2h expiry cutoff) verified.")


def test_avwap_reclaim_engine():
    import json
    import os
    from avwap_engine import AvwapConfig, AvwapReclaimScanner, compute_anchored_vwap

    # 1. Warm-up empty handling
    scanner = AvwapReclaimScanner(AvwapConfig())
    empty = scanner.scan([{"time": 1700000000 + i * 3600, "open": 100, "high": 101, "low": 99, "close": 100, "volume": 10} for i in range(50)])
    assert empty["model"] == "avwap" and len(empty["live"]) == 0 and len(empty["concluded"]) == 0

    # 2. UTC Daily & Weekly anchor reset checks
    day0 = 1766016000  # 2025-12-18 00:00 UTC (Thursday)
    T = [day0, day0 + 3600, day0 + 86400, day0 + 86400 * 5]  # +1d, +5d (next Tuesday -> weekly reset)
    H = [101.0, 102.0, 201.0, 301.0]
    L = [99.0, 100.0, 199.0, 299.0]
    C = [100.0, 101.0, 200.0, 300.0]
    V = [10.0, 10.0, 10.0, 10.0]
    vw_d, rst_d = compute_anchored_vwap(H, L, C, V, T, "daily")
    assert rst_d == [True, False, True, True]
    assert abs(vw_d[2] - 200.0) < 1e-6, vw_d
    _, rst_w = compute_anchored_vwap(H, L, C, V, T, "weekly")
    assert rst_w == [True, False, False, True], rst_w

    # 3. Real Delta India 1h smoke test (positive net PF across 3/3 assets!)
    cache_path = "/Users/vaibhav/.gemini/antigravity/brain/5037c87d-0427-4403-beaf-21c385d4e859/scratch/delta_candles_cache.json"
    if os.path.exists(cache_path):
        cache = json.load(open(cache_path))
        cfg = AvwapConfig()
        sc = AvwapReclaimScanner(cfg)
        wins_n = 0
        for sym in ("BTCUSD", "ETHUSD", "SOLUSD"):
            bars = cache["candles"][sym]["1h"]
            res = sc.scan(bars, resolution="1h")
            sm = res["summary"]
            print(f"    [CACHE] AVWAP {sym} 1h: N={sm['completed_total']} WR_N={sm['win_rate_net']}% PF_N={sm['profit_factor_net']} Net={sm['net_return_pct']}% Skip={sm['skipped_fee_gate']}")
            assert res["model"] == "avwap"
            assert sm["completed_total"] >= 10, f"Too few trades on {sym} 1h: {sm}"
            assert sm["profit_factor_net"] > 1.0, f"Expected positive net PF on {sym} 1h, got {sm}"
            wins_n += 1
        assert wins_n == 3
        print("  OK AVWAP Reclaim engine (warm-up, daily/weekly anchor resets, 3/3 positive net PF on real BTC/ETH/SOL 1h) verified.")
    else:
        print("  OK AVWAP Reclaim engine (warm-up & anchor resets) verified (cache skipped).")


if __name__ == "__main__":
    test_sfc_3_base_long_short_and_rr()
    test_flexible_n_candle_range_breakout()
    test_model_analysis_isolation()
    test_supertrend_ema200_adx_engine()
    test_avwap_reclaim_engine()
    test_options_straddle_strangle_strategy()
    test_options_p0_safety_fixes()
    test_options_paused_session_side_change_and_531pm_auto_start()
    test_options_expiry_cutoff_and_entry_halted_531pm_auto_resume()
    test_options_active_cycle_reenter_side_override()
    test_options_single_leg_strategies()
    test_options_long_and_short_futures_strategy()
    test_options_upcoming_vs_running_rules_isolation()
    test_options_precalc_commission_and_gst_sizing()
    test_algo_contract_sizing()
    test_server_algo_monitor_and_immutable_sfc_ids()
    test_cross_strategy_lock()
    test_paper_broker_and_hmac()
    print("\nALL TESTS PASSED!")
