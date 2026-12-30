"""Unit tests for F4 FnO multi-leg options spreads (Vertical, Iron Condor, Iron Butterfly, Ratio)."""

import os
import tempfile
import unittest

from options_strategy import OptionsSpreadStrategyManager, OptionsStrategyConfig, normalize_strategy_type


class TestMultiLegSpreads(unittest.TestCase):
    def _make_quotes(self):
        return {
            "C-BTC-90000-311226": {"best_bid": 1200.0, "best_ask": 1220.0, "close": 1210.0, "mark_price": 1210.0, "spot_price": 90000.0, "greeks": {"delta": 0.50, "gamma": 0.0002, "theta": -120.0, "vega": 40.0}},
            "P-BTC-90000-311226": {"best_bid": 1180.0, "best_ask": 1200.0, "close": 1190.0, "mark_price": 1190.0, "spot_price": 90000.0, "greeks": {"delta": -0.50, "gamma": 0.0002, "theta": -118.0, "vega": 40.0}},
            "C-BTC-92000-311226": {"best_bid": 600.0, "best_ask": 610.0, "close": 605.0, "mark_price": 605.0, "spot_price": 90000.0, "greeks": {"delta": 0.30, "gamma": 0.00018, "theta": -95.0, "vega": 34.0}},
            "C-BTC-94000-311226": {"best_bid": 260.0, "best_ask": 270.0, "close": 265.0, "mark_price": 265.0, "spot_price": 90000.0, "greeks": {"delta": 0.15, "gamma": 0.00012, "theta": -60.0, "vega": 22.0}},
            "P-BTC-88000-311226": {"best_bid": 580.0, "best_ask": 590.0, "close": 585.0, "mark_price": 585.0, "spot_price": 90000.0, "greeks": {"delta": -0.30, "gamma": 0.00018, "theta": -92.0, "vega": 34.0}},
            "P-BTC-86000-311226": {"best_bid": 250.0, "best_ask": 260.0, "close": 255.0, "mark_price": 255.0, "spot_price": 90000.0, "greeks": {"delta": -0.15, "gamma": 0.00012, "theta": -58.0, "vega": 22.0}},
        }

    def _make_mgr(self, quotes, balance=50.0, fail_symbols=None, fail_exit_symbols=None, resolve_fn=None):
        orders = []
        fail_symbols = set(fail_symbols or [])
        fail_exit_symbols = set(fail_exit_symbols or [])

        def place(mode, symbol, side, size, price, reduce_only):
            orders.append({"symbol": symbol, "side": side, "size": size, "price": price, "reduce_only": reduce_only})
            if (not reduce_only) and symbol in fail_symbols:
                return {"success": False, "error": {"code": "rejected", "message": f"Mock reject {symbol}"}}
            if reduce_only and symbol in fail_exit_symbols:
                return {"success": False, "error": {"code": "temp_err", "message": "Temporary exit failure"}, "status": 503}
            return {"success": True, "result": {"fill_price": price, "size": size, "unfilled_size": 0}}

        mgr = OptionsSpreadStrategyManager(
            get_quote_fn=lambda s: dict(quotes[s]) if s in quotes else None,
            get_available_balance_fn=lambda _m: balance,
            place_market_order_fn=place,
            get_spot_price_fn=lambda _u: 90000.0,
            resolve_fresh_legs_fn=resolve_fn,
        )
        return mgr, orders

    def test_aliases_and_labels(self):
        self.assertEqual(normalize_strategy_type("bull_call"), ("vertical_call", "buy"))
        self.assertEqual(normalize_strategy_type("bear_call"), ("vertical_call", "sell"))
        self.assertEqual(normalize_strategy_type("bear_put"), ("vertical_put", "buy"))
        self.assertEqual(normalize_strategy_type("bull_put"), ("vertical_put", "sell"))
        self.assertEqual(normalize_strategy_type("iron_condor", "sell"), ("iron_condor", "sell"))
        self.assertEqual(normalize_strategy_type("long_butterfly"), ("iron_butterfly", "buy"))
        self.assertEqual(normalize_strategy_type("call_ratio"), ("ratio_call", "buy"))
        self.assertEqual(normalize_strategy_type("put_backspread"), ("ratio_put", "buy"))

        c = OptionsStrategyConfig.from_dict({"strategy_type": "iron_condor", "side": "sell", "leverage": 20, "legs": [
            {"id": "p_wing", "role": "put", "symbol": "P-BTC-86000-311226", "strike": 86000, "side": "buy", "qty_mult": 1},
            {"id": "p_body", "role": "put", "symbol": "P-BTC-88000-311226", "strike": 88000, "side": "sell", "qty_mult": 1},
            {"id": "c_body", "role": "call", "symbol": "C-BTC-92000-311226", "strike": 92000, "side": "sell", "qty_mult": 1},
            {"id": "c_wing", "role": "call", "symbol": "C-BTC-94000-311226", "strike": 94000, "side": "buy", "qty_mult": 1},
        ]})
        self.assertTrue(c.is_multi_leg)
        self.assertTrue(c.has_short_leg)
        self.assertEqual(c.leverage, 20)
        self.assertEqual(c.strategy_label(), "IRON CONDOR")
        self.assertEqual(c.leg_count, 4)

    def test_iron_condor_buy_first_order_and_exit(self):
        quotes = self._make_quotes()
        mgr, orders = self._make_mgr(quotes, balance=200.0)
        payload = {
            "mode": "paper",
            "underlying": "BTC",
            "strategy_type": "iron_condor",
            "side": "sell",
            "leverage": 15,
            "expiry_bucket": "weekly",
            "settlement_time": "2026-12-31T12:00:00Z",
            "contract_value": 0.001,
            "max_tranches": 1,
            "tp_mode": "pct",
            "tp_value": 50.0,
            "sl_mode": "pct",
            "sl_value": 50.0,
            "fee_buffer_pct": 0.0,
            "auto_reenter": False,
            "legs": [
                {"id": "p_body", "role": "put", "label": "PE BODY", "symbol": "P-BTC-88000-311226", "strike": 88000, "side": "sell", "qty_mult": 1},
                {"id": "p_wing", "role": "put", "label": "PE WING", "symbol": "P-BTC-86000-311226", "strike": 86000, "side": "buy", "qty_mult": 1},
                {"id": "c_body", "role": "call", "label": "CE BODY", "symbol": "C-BTC-92000-311226", "strike": 92000, "side": "sell", "qty_mult": 1},
                {"id": "c_wing", "role": "call", "label": "CE WING", "symbol": "C-BTC-94000-311226", "strike": 94000, "side": "buy", "qty_mult": 1},
            ],
        }
        snap = mgr.start(payload)
        self.assertTrue(snap["running"])
        self.assertEqual(snap["metrics"]["entered_tranches"], 1)
        self.assertEqual(len(orders), 4)
        # Verify protective BUY legs executed BEFORE SELL legs!
        self.assertEqual([o["side"] for o in orders], ["buy", "buy", "sell", "sell"])
        # Net credit = (580 + 600) - (260 + 270) = +650
        self.assertAlmostEqual(snap["metrics"]["avg_combined_entry"], 650.0, places=2)
        self.assertTrue(snap["metrics"]["greeks"]["available"])

        # Force exit closes all 4 legs in parallel with opposite sides
        ex_snap = mgr.force_exit()
        self.assertEqual(ex_snap["status"], "EXITED_MANUAL")
        self.assertEqual(len(orders), 8)
        self.assertEqual(ex_snap["metrics"]["total_lots"], 0)
        self.assertEqual(len(ex_snap["exit_summary"]["legs"]), 4)

    def test_atomic_rollback_on_short_leg_reject(self):
        quotes = self._make_quotes()
        mgr, orders = self._make_mgr(quotes, balance=200.0, fail_symbols=["C-BTC-92000-311226"])
        payload = {
            "mode": "paper",
            "underlying": "BTC",
            "strategy_type": "vertical_call",
            "side": "sell",
            "leverage": 15,
            "expiry_bucket": "weekly",
            "settlement_time": "2026-12-31T12:00:00Z",
            "contract_value": 0.001,
            "max_tranches": 1,
            "fee_buffer_pct": 0.0,
            "auto_resume_next_session": False,
            "legs": [
                {"id": "c_short", "role": "call", "label": "SHORT CE", "symbol": "C-BTC-92000-311226", "strike": 92000, "side": "sell", "qty_mult": 1},
                {"id": "c_long", "role": "call", "label": "CE WING", "symbol": "C-BTC-94000-311226", "strike": 94000, "side": "buy", "qty_mult": 1},
            ],
        }
        snap = mgr.start(payload)
        self.assertFalse(snap["running"])
        self.assertEqual(snap["status"], "STOPPED")
        self.assertEqual(snap["metrics"]["entered_tranches"], 0)
        # Order sequence: BUY wing -> SELL short (rejected) -> SELL wing (atomic rollback!)
        self.assertEqual([(o["symbol"], o["side"], o["reduce_only"]) for o in orders], [
            ("C-BTC-94000-311226", "buy", False),
            ("C-BTC-92000-311226", "sell", False),
            ("C-BTC-94000-311226", "sell", True),
        ])

    def test_zero_cost_ratio_spread_uses_margin_roe(self):
        quotes = self._make_quotes()
        # Force near call ask == 2 * far call bid so net entry = 0.00!
        quotes["C-BTC-92000-311226"]["best_ask"] = 520.0
        quotes["C-BTC-94000-311226"]["best_bid"] = 260.0
        mgr, orders = self._make_mgr(quotes, balance=200.0)
        payload = {
            "mode": "paper",
            "underlying": "BTC",
            "strategy_type": "ratio_call",
            "side": "sell",
            "leverage": 15,
            "ratio_mult": 2,
            "expiry_bucket": "weekly",
            "settlement_time": "2026-12-31T12:00:00Z",
            "contract_value": 0.001,
            "max_tranches": 1,
            "tp_mode": "pct",
            "tp_value": 50.0,
            "sl_mode": "pct",
            "sl_value": 50.0,
            "fee_buffer_pct": 0.0,
            "auto_reenter": False,
            "legs": [
                {"id": "c_near", "role": "call", "label": "NEAR CE", "symbol": "C-BTC-92000-311226", "strike": 92000, "side": "buy", "qty_mult": 1},
                {"id": "c_far", "role": "call", "label": "FAR CE", "symbol": "C-BTC-94000-311226", "strike": 94000, "side": "sell", "qty_mult": 2},
            ],
        }
        snap = mgr.start(payload)
        self.assertTrue(snap["running"])
        # Verify exact 1:2 lot sizing (BUY 1x lots, SELL 2x lots)
        lots = snap["metrics"]["total_lots"]
        self.assertGreater(lots, 0)
        self.assertEqual(orders[0]["side"], "buy")
        self.assertEqual(orders[0]["size"], lots)
        self.assertEqual(orders[1]["side"], "sell")
        self.assertEqual(orders[1]["size"], lots * 2)
        # Cost basis MUST be strictly positive margin (never 0!) even when net credit == 0.0
        self.assertAlmostEqual(snap["metrics"]["avg_combined_entry"], 0.0, places=2)
        self.assertGreater(snap["metrics"]["total_margin_usd"], 0.0)
        self.assertGreater(snap["metrics"]["total_entry_cost"], 0.0)

    def test_partial_exit_retry_recovers_cleanly(self):
        quotes = self._make_quotes()
        fail_exit = {"P-BTC-86000-311226"}
        mgr, _ = self._make_mgr(quotes, balance=200.0, fail_exit_symbols=fail_exit)
        # Wrap place_market_order so we can clear the failure on retry
        orig_place = mgr._place_market_order
        calls = {"n": 0}
        def flaky_place(mode, symbol, side, size, price, reduce_only):
            if reduce_only and symbol == "P-BTC-86000-311226":
                calls["n"] += 1
                if calls["n"] <= 3:
                    return {"success": False, "error": {"code": "temp", "message": "503"}, "status": 503}
                return {"success": True, "result": {"fill_price": price, "size": size, "unfilled_size": 0}}
            return orig_place(mode, symbol, side, size, price, reduce_only)
        mgr._place_market_order = flaky_place

        payload = {
            "mode": "paper",
            "underlying": "BTC",
            "strategy_type": "vertical_put",
            "side": "sell",
            "leverage": 15,
            "expiry_bucket": "weekly",
            "settlement_time": "2026-12-31T12:00:00Z",
            "contract_value": 0.001,
            "max_tranches": 1,
            "fee_buffer_pct": 0.0,
            "auto_reenter": False,
            "legs": [
                {"id": "p_short", "role": "put", "label": "SHORT PE", "symbol": "P-BTC-88000-311226", "strike": 88000, "side": "sell", "qty_mult": 1},
                {"id": "p_long", "role": "put", "label": "PE WING", "symbol": "P-BTC-86000-311226", "strike": 86000, "side": "buy", "qty_mult": 1},
            ],
        }
        mgr.start(payload)
        s1 = mgr.force_exit()
        self.assertEqual(s1["status"], "EXITING_RETRY")
        s2 = mgr.tick()
        self.assertEqual(s2["status"], "EXITED_MANUAL")
        self.assertEqual(s2["metrics"]["total_lots"], 0)

    def test_auto_reenter_resolves_fresh_multileg(self):
        quotes = self._make_quotes()
        resolved = []
        def resolve_fn(cfg):
            resolved.append(cfg.strategy_type)
            return {
                "strategy_type": "iron_butterfly",
                "wing_pct": 2.0,
                "legs": [
                    {"id": "p_wing", "role": "put", "label": "PE WING", "symbol": "P-BTC-88000-311226", "strike": 88000, "side": "buy", "qty_mult": 1},
                    {"id": "p_body", "role": "put", "label": "ATM PE", "symbol": "P-BTC-90000-311226", "strike": 90000, "side": "sell", "qty_mult": 1},
                    {"id": "c_body", "role": "call", "label": "ATM CE", "symbol": "C-BTC-90000-311226", "strike": 90000, "side": "sell", "qty_mult": 1},
                    {"id": "c_wing", "role": "call", "label": "CE WING", "symbol": "C-BTC-92000-311226", "strike": 92000, "side": "buy", "qty_mult": 1},
                ],
                "settlement_time": "2026-12-31T12:00:00Z",
                "expiry_bucket": "weekly",
                "contract_value": 0.001,
                "spot_price": 90000.0,
            }
        mgr, _ = self._make_mgr(quotes, balance=200.0, resolve_fn=resolve_fn)
        payload = {
            "mode": "paper",
            "underlying": "BTC",
            "strategy_type": "iron_butterfly",
            "side": "sell",
            "leverage": 15,
            "expiry_bucket": "weekly",
            "settlement_time": "2026-12-31T12:00:00Z",
            "contract_value": 0.001,
            "max_tranches": 1,
            "tp_mode": "pct",
            "tp_value": 5.0,
            "sl_mode": "pct",
            "sl_value": 50.0,
            "fee_buffer_pct": 0.0,
            "auto_reenter": True,
            "legs": [
                {"id": "p_wing", "role": "put", "label": "PE WING", "symbol": "P-BTC-88000-311226", "strike": 88000, "side": "buy", "qty_mult": 1},
                {"id": "p_body", "role": "put", "label": "ATM PE", "symbol": "P-BTC-90000-311226", "strike": 90000, "side": "sell", "qty_mult": 1},
                {"id": "c_body", "role": "call", "label": "ATM CE", "symbol": "C-BTC-90000-311226", "strike": 90000, "side": "sell", "qty_mult": 1},
                {"id": "c_wing", "role": "call", "label": "CE WING", "symbol": "C-BTC-92000-311226", "strike": 92000, "side": "buy", "qty_mult": 1},
            ],
        }
        mgr.start(payload)
        # Drop ATM body prices sharply to hit TP
        quotes["C-BTC-90000-311226"]["best_ask"] = 500.0
        quotes["P-BTC-90000-311226"]["best_ask"] = 500.0
        snap = mgr.tick()
        self.assertEqual(resolved, ["iron_butterfly"])
        self.assertEqual(snap["cycle_no"], 2)
        self.assertEqual(snap["metrics"]["entered_tranches"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
