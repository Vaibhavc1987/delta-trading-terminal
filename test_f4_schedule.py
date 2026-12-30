"""Unit tests for F4 FnO 12-hour AM/PM IST Trading Time Window."""

import datetime
import os
import tempfile
import unittest

from options_strategy import (
    IST_TZ,
    OptionsSpreadStrategyManager,
    evaluate_schedule_window,
    format_minutes_to_12h,
    parse_12h_time_to_minutes,
)


def _ist_ts(year: int, month: int, day: int, hour24: int, minute: int, second: int = 0) -> float:
    return datetime.datetime(year, month, day, hour24, minute, second, tzinfo=IST_TZ).timestamp()


class TestScheduleHelpers(unittest.TestCase):
    def test_format_and_parse_12h(self):
        cases = [
            (0, "12:00 AM"),
            (30, "12:30 AM"),
            (60, "01:00 AM"),
            (719, "11:59 AM"),
            (720, "12:00 PM"),
            (810, "01:30 PM"),
            (1051, "05:31 PM"),
            (1439, "11:59 PM"),
        ]
        for mins, label in cases:
            self.assertEqual(format_minutes_to_12h(mins), label)
            parsed_mins, parsed_lbl = parse_12h_time_to_minutes(label)
            self.assertEqual(parsed_mins, mins)
            self.assertEqual(parsed_lbl, label)

        # Case-insensitive & single-digit hour & no space
        self.assertEqual(parse_12h_time_to_minutes("1:30 pm"), (810, "01:30 PM"))
        self.assertEqual(parse_12h_time_to_minutes("9:05AM"), (545, "09:05 AM"))
        # 24-hour fallback
        self.assertEqual(parse_12h_time_to_minutes("00:30"), (30, "12:30 AM"))
        self.assertEqual(parse_12h_time_to_minutes("13:30"), (810, "01:30 PM"))
        # Invalid fallback
        self.assertEqual(parse_12h_time_to_minutes("13:99 PM", default_mins=30), (30, "12:30 AM"))
        self.assertEqual(parse_12h_time_to_minutes("bad", default_mins=810), (810, "01:30 PM"))

    def test_intraday_window(self):
        # 12:30 AM -> 01:30 PM IST (13h = 780m)
        w_before = evaluate_schedule_window(_ist_ts(2026, 12, 29, 0, 29), True, "12:30 AM", "01:30 PM")
        self.assertFalse(w_before["in_window"])
        self.assertFalse(w_before["is_overnight"])
        self.assertEqual(w_before["duration_mins"], 780)

        w_start = evaluate_schedule_window(_ist_ts(2026, 12, 29, 0, 30), True, "12:30 AM", "01:30 PM")
        self.assertTrue(w_start["in_window"])

        w_mid = evaluate_schedule_window(_ist_ts(2026, 12, 29, 10, 0), True, "12:30 AM", "01:30 PM")
        self.assertTrue(w_mid["in_window"])

        w_stop = evaluate_schedule_window(_ist_ts(2026, 12, 29, 13, 30), True, "12:30 AM", "01:30 PM")
        self.assertFalse(w_stop["in_window"])

        # Disabled always returns in_window=True
        w_off = evaluate_schedule_window(_ist_ts(2026, 12, 29, 20, 0), False, "12:30 AM", "01:30 PM")
        self.assertTrue(w_off["in_window"])
        self.assertFalse(w_off["in_window_raw"])

    def test_overnight_window(self):
        # 05:31 PM -> 01:30 PM IST next day (19h 59m = 1199m)
        w_late = evaluate_schedule_window(_ist_ts(2026, 12, 29, 17, 31), True, "05:31 PM", "01:30 PM")
        self.assertTrue(w_late["in_window"])
        self.assertTrue(w_late["is_overnight"])
        self.assertEqual(w_late["duration_mins"], 1199)

        w_midnight = evaluate_schedule_window(_ist_ts(2026, 12, 30, 0, 0), True, "05:31 PM", "01:30 PM")
        self.assertTrue(w_midnight["in_window"])

        w_morning = evaluate_schedule_window(_ist_ts(2026, 12, 30, 13, 29), True, "05:31 PM", "01:30 PM")
        self.assertTrue(w_morning["in_window"])

        w_gap = evaluate_schedule_window(_ist_ts(2026, 12, 30, 15, 0), True, "05:31 PM", "01:30 PM")
        self.assertFalse(w_gap["in_window"])

    def test_same_start_and_stop_is_24h(self):
        w = evaluate_schedule_window(_ist_ts(2026, 12, 29, 3, 15), True, "09:00 AM", "09:00 AM")
        self.assertTrue(w["in_window"])
        self.assertEqual(w["duration_mins"], 1440)


class TestScheduleLifecycle(unittest.TestCase):
    def _make_mgr(self, clock_box, state_file=None, resolve_fn=None):
        quotes = {
            "C-BTC-90000-311226": {"best_bid": 100.0, "best_ask": 102.0, "last_price": 101.0, "mark_price": 101.0},
            "P-BTC-90000-311226": {"best_bid": 98.0, "best_ask": 100.0, "last_price": 99.0, "mark_price": 99.0},
        }
        orders = []

        def get_quote(sym):
            return dict(quotes[sym])

        def get_bal(_mode):
            return 100.0

        def place_order(mode, symbol, side, size, price, reduce_only):
            orders.append(
                {
                    "mode": mode,
                    "symbol": symbol,
                    "side": side,
                    "size": size,
                    "price": price,
                    "reduce_only": reduce_only,
                }
            )
            return {"success": True, "avg_fill_price": price}

        mgr = OptionsSpreadStrategyManager(
            get_quote_fn=get_quote,
            get_available_balance_fn=get_bal,
            place_market_order_fn=place_order,
            get_spot_price_fn=lambda _u: 90000.0,
            resolve_fresh_legs_fn=resolve_fn,
            state_file=state_file,
            now_fn=lambda: clock_box[0],
        )
        return mgr, quotes, orders

    def _base_cfg(self, **overrides):
        cfg = {
            "mode": "paper",
            "underlying": "BTC",
            "strategy_type": "straddle",
            "side": "buy",
            "expiry_bucket": "weekly",
            "settlement_time": "2026-12-31T12:00:00Z",
            "call_symbol": "C-BTC-90000-311226",
            "put_symbol": "P-BTC-90000-311226",
            "call_strike": 90000.0,
            "put_strike": 90000.0,
            "contract_value": 0.001,
            "entry_spread": 0.0,
            "max_tranches": 2,
            "ladder_step_pct": 10.0,
            "tp_mode": "pct",
            "tp_value": 20.0,
            "sl_mode": "pct",
            "sl_value": 25.0,
            "auto_reenter": True,
            "schedule_enabled": False,
            "schedule_start_time": "12:30 AM",
            "schedule_stop_time": "01:30 PM",
            "schedule_exit_on_stop": True,
        }
        cfg.update(overrides)
        return cfg

    def test_toggle_off_trades_24_7(self):
        clock = [_ist_ts(2026, 12, 29, 20, 0)]  # 08:00 PM IST (outside 12:30 AM -> 01:30 PM)
        mgr, _, orders = self._make_mgr(clock)
        snap = mgr.start(self._base_cfg(schedule_enabled=False))
        self.assertTrue(snap["running"])
        self.assertEqual(snap["metrics"]["entered_tranches"], 1)
        self.assertEqual(len(orders), 2)

    def test_wait_outside_window_then_auto_start_and_stop_exit(self):
        clock = [_ist_ts(2026, 12, 29, 0, 15)]  # 12:15 AM IST
        resolved_calls = []

        def resolve_fn(cfg):
            resolved_calls.append(cfg.strategy_type)
            return {
                "strategy_type": "straddle",
                "call_symbol": "C-BTC-90000-311226",
                "put_symbol": "P-BTC-90000-311226",
                "call_strike": 90000.0,
                "put_strike": 90000.0,
                "settlement_time": "2026-12-31T12:00:00Z",
                "expiry_bucket": "weekly",
                "contract_value": 0.001,
                "tick_size": 0.1,
                "spot_price": 90000.0,
            }

        mgr, _, orders = self._make_mgr(clock, resolve_fn=resolve_fn)
        snap = mgr.start(self._base_cfg(schedule_enabled=True, max_session_sls=2))
        self.assertTrue(snap["running"])
        self.assertEqual(snap["status"], "PAUSED_SCHEDULE_WINDOW")
        self.assertEqual(len(orders), 0)
        self.assertFalse(snap["schedule"]["in_window"])

        # Advance to 12:30 AM IST -> auto-enters Tranche 1
        clock[0] = _ist_ts(2026, 12, 29, 0, 30)
        snap = mgr.tick()
        self.assertEqual(snap["metrics"]["entered_tranches"], 1)
        self.assertEqual(len(orders), 2)
        self.assertTrue(snap["schedule"]["in_window"])

        # Advance to 01:30 PM IST -> auto-exits at stop time, does NOT count as Daily SL
        clock[0] = _ist_ts(2026, 12, 29, 13, 30)
        snap = mgr.tick()
        self.assertEqual(len(orders), 4)
        self.assertTrue(snap["running"])
        self.assertEqual(snap["status"], "PAUSED_SCHEDULE_WINDOW")
        self.assertEqual(snap["metrics"]["entered_tranches"], 0)
        self.assertEqual(snap["session"]["sl_count"], 0)
        self.assertEqual(snap["exit_summary"]["status_code"], "EXITED_SCHEDULE_STOP")

        # Next day 12:30 AM IST -> auto-reenters fresh legs
        clock[0] = _ist_ts(2026, 12, 30, 0, 30)
        snap = mgr.tick()
        self.assertEqual(len(resolved_calls), 1)
        self.assertEqual(snap["metrics"]["entered_tranches"], 1)
        self.assertEqual(len(orders), 6)

    def test_exit_on_stop_false_blocks_laddering_and_reentry(self):
        clock = [_ist_ts(2026, 12, 29, 1, 0)]  # Inside window
        mgr, quotes, orders = self._make_mgr(clock)
        snap = mgr.start(
            self._base_cfg(
                schedule_enabled=True,
                schedule_exit_on_stop=False,
                max_tranches=2,
                ladder_step_pct=10.0,
                tp_value=20.0,
            )
        )
        self.assertEqual(snap["metrics"]["entered_tranches"], 1)
        self.assertEqual(len(orders), 2)

        # Past stop time + sharp dip (would normally trigger Tranche 2) -> stays open, NO ladder order
        clock[0] = _ist_ts(2026, 12, 29, 14, 0)
        quotes["C-BTC-90000-311226"] = {"best_bid": 80.0, "best_ask": 82.0, "last_price": 81.0, "mark_price": 81.0}
        quotes["P-BTC-90000-311226"] = {"best_bid": 80.0, "best_ask": 82.0, "last_price": 81.0, "mark_price": 81.0}
        snap = mgr.tick()
        self.assertEqual(snap["metrics"]["entered_tranches"], 1)
        self.assertEqual(len(orders), 2)

        # Now hit TP outside window -> exits cleanly and parks in PAUSED_SCHEDULE_WINDOW (no re-entry)
        quotes["C-BTC-90000-311226"] = {"best_bid": 160.0, "best_ask": 162.0, "last_price": 161.0, "mark_price": 161.0}
        quotes["P-BTC-90000-311226"] = {"best_bid": 160.0, "best_ask": 162.0, "last_price": 161.0, "mark_price": 161.0}
        snap = mgr.tick()
        self.assertEqual(len(orders), 4)
        self.assertTrue(snap["running"])
        self.assertEqual(snap["status"], "PAUSED_SCHEDULE_WINDOW")
        self.assertEqual(snap["metrics"]["entered_tranches"], 0)

    def test_live_toggle_persistence_and_stop(self):
        clock = [_ist_ts(2026, 12, 29, 16, 0)]  # 04:00 PM IST
        with tempfile.TemporaryDirectory() as tmp:
            sf = os.path.join(tmp, "state.json")
            mgr, _, orders = self._make_mgr(clock, state_file=sf)
            mgr.start(self._base_cfg(schedule_enabled=True, schedule_start_time="5:31 pm", schedule_stop_time="1:30 pm"))
            self.assertEqual(mgr.status, "PAUSED_SCHEDULE_WINDOW")
            self.assertEqual(mgr.config.schedule_start_time, "05:31 PM")
            self.assertEqual(mgr.config.schedule_stop_time, "01:30 PM")
            self.assertEqual(len(orders), 0)

            # Reload from disk preserves PAUSED_SCHEDULE_WINDOW and canonical 12hr times
            mgr2, _, _ = self._make_mgr(clock, state_file=sf)
            self.assertEqual(mgr2.status, "PAUSED_SCHEDULE_WINDOW")
            self.assertTrue(mgr2.running)
            self.assertTrue(mgr2.config.schedule_enabled)
            self.assertEqual(mgr2.config.schedule_start_time, "05:31 PM")

            # Live toggle OFF immediately resumes entry monitoring
            res = mgr2.update_live_settings({"schedule_enabled": False})
            self.assertFalse(res["config"]["schedule_enabled"])
            self.assertEqual(res["status"], "ARMED_WAITING_T1")

            # Re-enable and verify stop() cancels schedule cleanly
            mgr2.update_live_settings({"schedule_enabled": True})
            mgr2.tick()
            self.assertEqual(mgr2.status, "PAUSED_SCHEDULE_WINDOW")
            stopped = mgr2.stop()
            self.assertFalse(stopped["running"])
            self.assertEqual(stopped["status"], "STOPPED")

    def test_schedule_days_filter_and_overnight_boundary(self):
        # 2026-12-25 is Friday, 2026-12-26 is Saturday, 2026-12-27 is Sunday, 2026-12-28 is Monday
        # 1) Intraday Mon-Fri (06:00 PM -> 10:00 PM IST)
        w_fri = evaluate_schedule_window(_ist_ts(2026, 12, 25, 19, 0), True, "06:00 PM", "10:00 PM", "weekdays")
        self.assertTrue(w_fri["in_window"])
        self.assertTrue(w_fri["day_allowed"])
        w_sat = evaluate_schedule_window(_ist_ts(2026, 12, 26, 19, 0), True, "06:00 PM", "10:00 PM", "weekdays")
        self.assertFalse(w_sat["in_window"])
        self.assertFalse(w_sat["day_allowed"])
        w_sat_wknd = evaluate_schedule_window(_ist_ts(2026, 12, 26, 19, 0), True, "06:00 PM", "10:00 PM", "weekends")
        self.assertTrue(w_sat_wknd["in_window"])
        self.assertTrue(w_sat_wknd["day_allowed"])
        w_mon_wknd = evaluate_schedule_window(_ist_ts(2026, 12, 28, 19, 0), True, "06:00 PM", "10:00 PM", "weekends")
        self.assertFalse(w_mon_wknd["in_window"])

        # 2) Overnight weekday window (11:00 PM -> 12:30 PM IST):
        # Friday 11:30 PM -> Saturday 02:00 AM MUST STAY ALLOWED (started on Friday!)
        w_fri_late = evaluate_schedule_window(_ist_ts(2026, 12, 25, 23, 30), True, "11:00 PM", "12:30 PM", "weekdays")
        self.assertTrue(w_fri_late["in_window"])
        w_sat_early = evaluate_schedule_window(_ist_ts(2026, 12, 26, 2, 0), True, "11:00 PM", "12:30 PM", "weekdays")
        self.assertTrue(w_sat_early["in_window"])
        # Saturday 11:30 PM -> Sunday 02:00 AM MUST BE BLOCKED for weekdays!
        w_sat_late = evaluate_schedule_window(_ist_ts(2026, 12, 26, 23, 30), True, "11:00 PM", "12:30 PM", "weekdays")
        self.assertFalse(w_sat_late["in_window"])
        w_sun_early = evaluate_schedule_window(_ist_ts(2026, 12, 27, 2, 0), True, "11:00 PM", "12:30 PM", "weekdays")
        self.assertFalse(w_sun_early["in_window"])
        # "all" allows every day
        w_sat_all = evaluate_schedule_window(_ist_ts(2026, 12, 26, 23, 30), True, "11:00 PM", "12:30 PM", "all")
        self.assertTrue(w_sat_all["in_window"])

    def test_dual_session_auto_switch_full_rotation(self):
        # 2026-12-25 = Friday, 2026-12-26 = Saturday
        clock = [_ist_ts(2026, 12, 25, 14, 0)]  # Friday 02:00 PM IST (outside both windows)
        resolved = []

        def resolve_fn(cfg):
            resolved.append((cfg.side, cfg.strategy_type, cfg.expiry_bucket, cfg.leverage, cfg.otm_pct, cfg.tp_value, cfg.sl_value, cfg.tsl_enabled, cfg.short_option_margin_roe))
            return {
                "strategy_type": cfg.strategy_type,
                "otm_pct": cfg.otm_pct,
                "call_symbol": "C-BTC-90000-311226",
                "put_symbol": "P-BTC-90000-311226",
                "call_strike": 90000.0,
                "put_strike": 90000.0,
                "settlement_time": "2026-12-31T12:00:00Z",
                "expiry_bucket": cfg.expiry_bucket,
                "contract_value": 0.001,
                "tick_size": 0.1,
                "spot_price": 90000.0,
            }

        mgr, quotes, orders = self._make_mgr(clock, resolve_fn=resolve_fn)
        snap = mgr.start(self._base_cfg(dual_schedule_enabled=True, fee_buffer_pct=0.0))
        self.assertTrue(snap["running"])
        self.assertEqual(snap["status"], "PAUSED_SCHEDULE_WINDOW")
        self.assertEqual(len(orders), 0)
        self.assertEqual(snap["dual_schedule"]["next_session"]["id"], "long_us")

        # 1) Friday 06:00 PM IST -> auto-switches to Session A (LONG 1DTE ±3% Strangle, 1x, TSL 45/18)
        clock[0] = _ist_ts(2026, 12, 25, 18, 0)
        snap = mgr.tick()
        self.assertEqual(len(orders), 2)
        self.assertEqual(orders[0]["side"], "buy")
        self.assertEqual(snap["config"]["side"], "buy")
        self.assertEqual(snap["config"]["leverage"], 1)
        self.assertTrue(snap["config"]["tsl_enabled"])
        self.assertEqual(snap["dual_schedule"]["active_session_id"], "long_us")

        # 2) Hit TP (+200%) at Friday 07:30 PM IST -> exits & stays FLAT (does NOT re-enter long_us same day!)
        clock[0] = _ist_ts(2026, 12, 25, 19, 30)
        quotes["C-BTC-90000-311226"] = {"best_bid": 350.0, "best_ask": 352.0, "last_price": 351.0, "mark_price": 351.0}
        quotes["P-BTC-90000-311226"] = {"best_bid": 350.0, "best_ask": 352.0, "last_price": 351.0, "mark_price": 351.0}
        snap = mgr.tick()
        self.assertTrue(snap["running"])
        self.assertEqual(snap["status"], "PAUSED_SCHEDULE_WINDOW")
        self.assertEqual(snap["metrics"]["entered_tranches"], 0)
        self.assertEqual(len(orders), 4)
        # Tick again at 08:00 PM IST -> still flat!
        clock[0] = _ist_ts(2026, 12, 25, 20, 0)
        snap = mgr.tick()
        self.assertEqual(len(orders), 4)

        # 3) Friday 11:00 PM IST -> automatically switches to Session B (SHORT 1DTE ±3% Strangle, 15x, TP 70/SL 50, margin ROE OFF)
        quotes["C-BTC-90000-311226"] = {"best_bid": 100.0, "best_ask": 102.0, "last_price": 101.0, "mark_price": 101.0}
        quotes["P-BTC-90000-311226"] = {"best_bid": 98.0, "best_ask": 100.0, "last_price": 99.0, "mark_price": 99.0}
        clock[0] = _ist_ts(2026, 12, 25, 23, 0)
        snap = mgr.tick()
        self.assertEqual(len(orders), 6)
        self.assertEqual(orders[4]["side"], "sell")
        self.assertEqual(snap["config"]["side"], "sell")
        self.assertEqual(snap["config"]["leverage"], 15)
        self.assertEqual(snap["config"]["tp_value"], 70.0)
        self.assertEqual(snap["config"]["sl_value"], 50.0)
        self.assertFalse(snap["config"]["short_option_margin_roe"])
        self.assertEqual(snap["dual_schedule"]["active_session_id"], "short_asia")

        # 4) Saturday 12:30 PM IST -> closes SHORT at stop time, stays running for next window
        clock[0] = _ist_ts(2026, 12, 26, 12, 30)
        snap = mgr.tick()
        self.assertEqual(len(orders), 8)
        self.assertTrue(snap["running"])
        self.assertEqual(snap["status"], "PAUSED_SCHEDULE_WINDOW")
        self.assertEqual(snap["exit_summary"]["status_code"], "EXITED_SCHEDULE_STOP")

        # 5) Saturday 06:00 PM IST -> SKIPS Session A (weekdays only!)
        clock[0] = _ist_ts(2026, 12, 26, 18, 0)
        snap = mgr.tick()
        self.assertEqual(len(orders), 8)
        self.assertEqual(snap["status"], "PAUSED_SCHEDULE_WINDOW")

        # 6) Saturday 11:00 PM IST -> enters Session B (SHORT) again (all days!)
        clock[0] = _ist_ts(2026, 12, 26, 23, 0)
        snap = mgr.tick()
        self.assertEqual(len(orders), 10)
        self.assertEqual(orders[8]["side"], "sell")
        self.assertEqual(snap["dual_schedule"]["active_session_id"], "short_asia")

        # 7) Manual FORCE EXIT halts dual rotation completely (running = False)
        snap = mgr.force_exit()
        self.assertFalse(snap["running"])
        self.assertEqual(snap["status"], "EXITED_MANUAL")
        self.assertEqual(len(orders), 12)


if __name__ == "__main__":
    unittest.main(verbosity=2)
