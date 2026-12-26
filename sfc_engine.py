"""
SFC 3 Base Model — Pattern Recognition, Prediction, and Backtesting Engine.

4-Candle Structure & Pure Candle-4 Open Entry (Zero Lookahead):
  BULLISH (LONG) SETUP:
    0. Prev candle to C1 (C0) is Positive closing: C0.close > C0.open
    1. C1 is Bullish closing: C1.close > C1.open
    2. C1 close > C2 close:   C1.close > C2.close
    3. C3 close < C2 open:    C3.close < C2.open
    4. Entry:                 C4.open (Open of 4th candle)
    5. Stop Loss:             C2.low  (Low of 2nd candle, with optional SL buffer %)
    6. Targets (T1 / T2):     Defined dynamically via user Risk-to-Reward ratio (e.g. 1:1, 1:2, 1:3).

  BEARISH (SHORT) SETUP (Exact Reverse):
    0. Prev candle to C1 (C0) is Bearish closing: C0.close < C0.open
    1. C1 is Bearish closing: C1.close < C1.open
    2. C1 close < C2 close:   C1.close < C2.close
    3. C3 close > C2 open:    C3.close > C2.open
    4. Entry:                 C4.open (Open of 4th candle)
    5. Stop Loss:             C2.high (High of 2nd candle, with optional SL buffer %)
    6. Targets (T1 / T2):     Defined dynamically via user Risk-to-Reward ratio.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class SfcConfig:
    bull_on: bool = True
    bear_on: bool = True
    inc_on: bool = True
    rr_ratio: float = 2.0        # User-defined Risk-to-Reward ratio for Target 1 (e.g., 2.0 => 1:2)
    rr_t2_ratio: float = 3.0     # Secondary expansion target R:R (0 disables T2)
    sl_buffer_pct: float = 0.0   # Optional buffer % beyond C2 low/high (0 = exact C2 low/high)
    strict_gap: bool = False     # Optional strict mode: also require C2 & C3 body color match pullback direction
    max_hold_bars: int = 48      # Bars after C4 before an unresolved trade times out
    use_lookback: bool = False
    lookback_bars: int = 200

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "SfcConfig":
        if not data:
            return cls()
        cfg = cls()
        for k, v in data.items():
            if hasattr(cfg, k) and v is not None:
                ft = type(getattr(cfg, k))
                if ft is bool:
                    setattr(cfg, k, bool(v))
                elif ft is int:
                    setattr(cfg, k, int(v))
                elif ft is float:
                    setattr(cfg, k, float(v))
                else:
                    setattr(cfg, k, str(v))
        cfg.rr_ratio = max(0.5, min(20.0, cfg.rr_ratio))
        if cfg.rr_t2_ratio > 0:
            cfg.rr_t2_ratio = max(cfg.rr_ratio + 0.5, min(30.0, cfg.rr_t2_ratio))
        cfg.sl_buffer_pct = max(0.0, min(5.0, cfg.sl_buffer_pct))
        cfg.max_hold_bars = max(6, min(500, cfg.max_hold_bars))
        return cfg


class Sfc3BaseScanner:
    def __init__(self, cfg: Optional[SfcConfig] = None):
        self.cfg = cfg or SfcConfig()

    def scan(self, candles: List[Dict[str, Any]]) -> Dict[str, Any]:
        n = len(candles)
        cfg = self.cfg
        if n < 4:
            return self._empty_result(candles)

        O = [float(c["open"]) for c in candles]
        H = [float(c["high"]) for c in candles]
        L = [float(c["low"]) for c in candles]
        C = [float(c["close"]) for c in candles]
        T = [int(c["time"]) for c in candles]
        last_idx = n - 1
        current_price = C[-1]

        start_i = 4
        if cfg.use_lookback:
            start_i = max(4, n - cfg.lookback_bars)

        live_list: List[Dict[str, Any]] = []
        in_process_list: List[Dict[str, Any]] = []
        concluded_list: List[Dict[str, Any]] = []

        # Track stats separately for Long & Short
        stats_bucket: Dict[str, Dict[str, Any]] = {
            "LONG": {"patterns": 0, "trades": 0, "t1_wins": 0, "t2_wins": 0, "returns": []},
            "SHORT": {"patterns": 0, "trades": 0, "t1_wins": 0, "t2_wins": 0, "returns": []},
        }

        def check_long_base(i1: int, i2: int, i3: int) -> Tuple[bool, float]:
            """
            Validate Bullish Base:
              0) Previous candle to C1 (C0) has positive/bullish closing: C0.close > C0.open
              1) C1 is bullish closing: C1.close > C1.open
              2) C1 close > C2 close
              3) C3 close < C2 open
            """
            i0 = i1 - 1
            if i0 < 0:
                return False, 0.0
            if not (C[i0] > O[i0] and C[i1] > O[i1] and C[i1] > C[i2] and C[i3] < O[i2]):
                return False, 0.0

            if cfg.strict_gap:
                if not (C[i2] < O[i2] and C[i3] < O[i3]):
                    return False, 0.0

            # Quality score (0..100): C1 impulse strength + clean pullback depth below C2 open
            base_range = max(max(H[i1], H[i2], H[i3]) - min(L[i1], L[i2], L[i3]), C[i1] * 0.0005)
            c1_c2_drop = (C[i1] - C[i2]) / base_range
            c3_below_c2o = (O[i2] - C[i3]) / base_range
            c1_body = abs(C[i1] - O[i1]) / max(H[i1] - L[i1], 1e-9)
            score = min(99.5, max(78.0, 82.0 + c1_c2_drop * 25.0 + c3_below_c2o * 25.0 + c1_body * 10.0))
            return True, round(score, 2)

        def check_short_base(i1: int, i2: int, i3: int) -> Tuple[bool, float]:
            """
            Validate Bearish Base (exact reverse of Bullish):
              0) Previous candle to C1 (C0) has bearish closing: C0.close < C0.open
              1) C1 is bearish closing: C1.close < C1.open
              2) C1 close < C2 close
              3) C3 close > C2 open
            """
            i0 = i1 - 1
            if i0 < 0:
                return False, 0.0
            if not (C[i0] < O[i0] and C[i1] < O[i1] and C[i1] < C[i2] and C[i3] > O[i2]):
                return False, 0.0

            if cfg.strict_gap:
                if not (C[i2] > O[i2] and C[i3] > O[i3]):
                    return False, 0.0

            base_range = max(max(H[i1], H[i2], H[i3]) - min(L[i1], L[i2], L[i3]), C[i1] * 0.0005)
            c1_c2_rise = (C[i2] - C[i1]) / base_range
            c3_above_c2o = (C[i3] - O[i2]) / base_range
            c1_body = abs(C[i1] - O[i1]) / max(H[i1] - L[i1], 1e-9)
            score = min(99.5, max(78.0, 82.0 + c1_c2_rise * 25.0 + c3_above_c2o * 25.0 + c1_body * 10.0))
            return True, round(score, 2)

        def evaluate_confirmed(
            bull: bool, i1: int, i2: int, i3: int, i4: int, base_score: float
        ) -> Optional[Dict[str, Any]]:
            entry = O[i4]
            buf = cfg.sl_buffer_pct / 100.0
            if bull:
                stop = L[i2] * (1.0 - buf)
                risk = entry - stop
                if risk <= 0:
                    return None
                t1 = entry + risk * cfg.rr_ratio
                t2 = (entry + risk * cfg.rr_t2_ratio) if cfg.rr_t2_ratio > 0 else None
                base_break_lvl = max(H[i2], H[i3], C[i1])
                sweep_ref = O[i2]
                sweep_extreme = L[i2]
            else:
                stop = H[i2] * (1.0 + buf)
                risk = stop - entry
                if risk <= 0:
                    return None
                t1 = entry - risk * cfg.rr_ratio
                t2 = (entry - risk * cfg.rr_t2_ratio) if cfg.rr_t2_ratio > 0 else None
                base_break_lvl = min(L[i2], L[i3], C[i1])
                sweep_ref = O[i2]
                sweep_extreme = H[i2]

            # Score is strictly derived from the confirmed 3-candle base (zero C4 lookahead)
            c4_body = abs(C[i4] - O[i4]) / max(H[i4] - L[i4], 1e-9)
            score = round(min(99.5, base_score), 2)

            # Evaluate trade outcome strictly causally from Entry = C4.open (O[i4]):
            # Conservative ordering on every bar k >= i4: check Stop Loss FIRST; if SL was NOT
            # touched on bar k, then any Target touch on bar k happened after C4.open cleanly.
            t1_hit = False
            t2_hit = False
            stop_hit = False
            t1_bar: Optional[int] = None
            t2_bar: Optional[int] = None
            stop_bar: Optional[int] = None

            end_eval = min(last_idx, i4 + cfg.max_hold_bars)
            for k in range(i4, end_eval + 1):
                sl_touched = (L[k] <= stop) if bull else (H[k] >= stop)
                if sl_touched and not t1_hit:
                    stop_hit = True
                    stop_bar = k
                    break

                t1_touched = (H[k] >= t1) if bull else (L[k] <= t1)
                if t1_touched and not t1_hit:
                    t1_hit = True
                    t1_bar = k

                if t2 is not None:
                    t2_touched = (H[k] >= t2) if bull else (L[k] <= t2)
                    if t2_touched and t1_hit and not t2_hit:
                        t2_hit = True
                        t2_bar = k
                        break

                if sl_touched and t1_hit:
                    stop_hit = True
                    stop_bar = k
                    break

            active_window = last_idx <= (i4 + cfg.max_hold_bars)
            bars_left = max(0, (i4 + cfg.max_hold_bars) - last_idx)

            if t2_hit:
                category = "concluded"
                status_code = "SUCCESS_T2"
                status_label = "Success - T1 & T2"
            elif t1_hit and (t2 is None or stop_hit or not active_window):
                category = "concluded"
                status_code = "SUCCESS_T1"
                status_label = "Success - Target 1"
            elif t1_hit and active_window:
                category = "live"
                status_code = "LIVE_T1_HIT"
                status_label = "Live - T1 Hit (T2 Pending)"
            elif stop_hit:
                category = "concluded"
                status_code = "FAILED"
                status_label = "Failed (Stop Hit)"
            elif active_window:
                category = "live"
                status_code = "LIVE_TARGETS_PENDING"
                status_label = "Live - Targets Pending"
            else:
                category = "concluded"
                status_code = "TIMED_OUT"
                status_label = "Timed Out"

            ret_pct: Optional[float] = None
            unrealized_pct: Optional[float] = None
            if t2_hit and t2 is not None:
                ret_pct = ((t2 / entry) - 1.0) * 100.0 if bull else ((entry / t2) - 1.0) * 100.0
            elif t1_hit:
                ret_pct = ((t1 / entry) - 1.0) * 100.0 if bull else ((entry / t1) - 1.0) * 100.0
            elif stop_hit:
                ret_pct = ((stop / entry) - 1.0) * 100.0 if bull else ((entry / stop) - 1.0) * 100.0
            elif category == "live":
                unrealized_pct = ((current_price / entry) - 1.0) * 100.0 if bull else ((entry / current_price) - 1.0) * 100.0

            # Update backtest stats
            dir_key = "LONG" if bull else "SHORT"
            stats_bucket[dir_key]["patterns"] += 1
            if t1_hit or stop_hit:
                stats_bucket[dir_key]["trades"] += 1
                if t1_hit:
                    stats_bucket[dir_key]["t1_wins"] += 1
                if t2_hit:
                    stats_bucket[dir_key]["t2_wins"] += 1
                if ret_pct is not None:
                    stats_bucket[dir_key]["returns"].append(ret_pct)

            base_hi = max(H[i1], H[i2], H[i3])
            base_lo = min(L[i1], L[i2], L[i3])
            risk_pct = (risk / entry) * 100.0

            return {
                "id": f"sfc_{'L' if bull else 'S'}_{T[i1]}_{T[i4]}",
                "model": "sfc3",
                "tp": 101 if bull else 102,
                "type_name": "SFC 3 Base",
                "symbol_code": "SFC3",
                "name": f"{'Bullish' if bull else 'Bearish'} SFC 3 Base",
                "bull": bull,
                "direction": dir_key,
                "category": category,
                "status_code": status_code,
                "status_label": status_label,
                "is_incomplete": False,
                "invalid_d": False,
                "score": score,
                "score_retracement": round(min(100.0, c4_body * 100.0), 1),
                "risk_pct": round(risk_pct, 2),
                "rr_t1": round(cfg.rr_ratio, 2),
                "points": {
                    "X": {"bar": i1, "time": T[i1], "price": C[i1]},
                    "A": {"bar": i2, "time": T[i2], "price": O[i2]},
                    "B": {"bar": i2, "time": T[i2], "price": L[i2] if bull else H[i2]},
                    "C": {"bar": i3, "time": T[i3], "price": C[i3]},
                    "D": {"bar": i4, "time": T[i4], "price": C[i4]},
                    "E": {"bar": i4, "time": T[i4], "price": entry},
                },
                "sfc": {
                    "c0": {"bar": i1 - 1, "time": T[i1 - 1], "o": O[i1 - 1], "h": H[i1 - 1], "l": L[i1 - 1], "c": C[i1 - 1]},
                    "c1": {"bar": i1, "time": T[i1], "o": O[i1], "h": H[i1], "l": L[i1], "c": C[i1]},
                    "c2": {"bar": i2, "time": T[i2], "o": O[i2], "h": H[i2], "l": L[i2], "c": C[i2]},
                    "c3": {"bar": i3, "time": T[i3], "o": O[i3], "h": H[i3], "l": L[i3], "c": C[i3]},
                    "c4": {"bar": i4, "time": T[i4], "o": O[i4], "h": H[i4], "l": L[i4], "c": C[i4]},
                    "base_high": base_hi,
                    "base_low": base_lo,
                    "breakout_level": base_break_lvl,
                    "sweep_ref": sweep_ref,
                    "sweep_extreme": sweep_extreme,
                    "risk_abs": round(risk, 6),
                    "risk_pct": round(risk_pct, 2),
                    "rr_t1": cfg.rr_ratio,
                    "rr_t2": cfg.rr_t2_ratio if cfg.rr_t2_ratio > 0 else None,
                },
                "ratios": [
                    {
                        "leg": "C1 Direction",
                        "actual": round(C[i1], 4),
                        "err_pct": 0.0,
                        "theoretical": "Bullish (C1.C > C1.O)" if bull else "Bearish (C1.C < C1.O)",
                    },
                    {
                        "leg": "C2 Close & SL",
                        "actual": round(C[i2], 4),
                        "err_pct": round(abs(C[i1] - C[i2]) / max(C[i1], 1e-9) * 100.0, 2),
                        "theoretical": f"C1.C > C2.C · SL=C2.L ({L[i2]:.2f})" if bull else f"C1.C < C2.C · SL=C2.H ({H[i2]:.2f})",
                    },
                    {
                        "leg": "C3 Trigger Close",
                        "actual": round(C[i3], 4),
                        "err_pct": round(abs(O[i2] - C[i3]) / max(O[i2], 1e-9) * 100.0, 2),
                        "theoretical": f"C3.C < C2.O ({O[i2]:.2f})" if bull else f"C3.C > C2.O ({O[i2]:.2f})",
                    },
                    {
                        "leg": "C4 Open Entry",
                        "actual": round(entry, 4),
                        "err_pct": round(risk_pct, 2),
                        "theoretical": f"Enter C4.O · SL={stop:.2f}",
                    },
                ],
                "zone": {
                    "upper": base_hi,
                    "lower": base_lo,
                },
                "levels": {
                    "entry": entry,
                    "entry_after_c": entry,
                    "entry_after_d": entry,
                    "stop": stop,
                    "t1": t1,
                    "t2": t2,
                },
                "execution": {
                    "entry_hit": True,
                    "t1_hit": t1_hit,
                    "t2_hit": t2_hit,
                    "stop_hit": stop_hit,
                    "t1_bar": t1_bar,
                    "t2_bar": t2_bar,
                    "stop_bar": stop_bar,
                    "return_pct": None if ret_pct is None else round(ret_pct, 2),
                    "unrealized_pct": None if unrealized_pct is None else round(unrealized_pct, 2),
                    "rr_t1": round(cfg.rr_ratio, 2),
                    "rr_t2": round(cfg.rr_t2_ratio, 2) if cfg.rr_t2_ratio > 0 else None,
                    "bars_remaining": bars_left,
                    "pivot_len": 4,
                },
            }

        # Scan confirmed 3-candle bases where Candle 4 has opened (Option A: Pure C4 Open Entry, zero lookahead)
        for i4 in range(start_i, n):
            i1, i2, i3 = i4 - 3, i4 - 2, i4 - 1

            # Long SFC 3 Base: C1-C3 confirmed -> Live immediately at C4.open
            if cfg.bull_on:
                ok_base, base_score = check_long_base(i1, i2, i3)
                if ok_base:
                    item = evaluate_confirmed(True, i1, i2, i3, i4, base_score)
                    if item:
                        if item["category"] == "live":
                            live_list.append(item)
                        else:
                            concluded_list.append(item)

            # Short SFC 3 Base: C1-C3 confirmed -> Live immediately at C4.open
            if cfg.bear_on:
                ok_base, base_score = check_short_base(i1, i2, i3)
                if ok_base:
                    item = evaluate_confirmed(False, i1, i2, i3, i4, base_score)
                    if item:
                        if item["category"] == "live":
                            live_list.append(item)
                        else:
                            concluded_list.append(item)

        # Check for Forming / In-Process 3-Candle Base while Candle 3 (n-1) is still forming (awaiting C4 open!)
        if cfg.inc_on and n >= 4:
            forming_candidates = [(n - 3, n - 2, n - 1, None)]
            seen_forming = set()
            for i1, i2, i3, i4_live in forming_candidates:
                if i1 < 1:
                    continue
                for bull in (True, False):
                    if bull and not cfg.bull_on:
                        continue
                    if (not bull) and not cfg.bear_on:
                        continue
                    # Skip if already confirmed at i4_live
                    if i4_live is not None and any(
                        p["id"] == f"sfc_{'L' if bull else 'S'}_{T[i1]}_{T[i4_live]}"
                        for p in live_list
                    ):
                        continue

                    ok_base, base_score = check_long_base(i1, i2, i3) if bull else check_short_base(i1, i2, i3)
                    if not ok_base:
                        continue
                    key = (bull, i1, i2, i3)
                    if key in seen_forming:
                        continue
                    seen_forming.add(key)

                    buf = cfg.sl_buffer_pct / 100.0
                    proj_entry = O[i4_live] if i4_live is not None else C[i3]
                    if bull:
                        stop = L[i2] * (1.0 - buf)
                        risk = proj_entry - stop
                        if risk <= 0:
                            continue
                        t1 = proj_entry + risk * cfg.rr_ratio
                        t2 = (proj_entry + risk * cfg.rr_t2_ratio) if cfg.rr_t2_ratio > 0 else None
                        break_lvl = max(H[i2], H[i3], C[i1])
                        sweep_ref, sweep_ext = O[i2], L[i2]
                    else:
                        stop = H[i2] * (1.0 + buf)
                        risk = stop - proj_entry
                        if risk <= 0:
                            continue
                        t1 = proj_entry - risk * cfg.rr_ratio
                        t2 = (proj_entry - risk * cfg.rr_t2_ratio) if cfg.rr_t2_ratio > 0 else None
                        break_lvl = min(L[i2], L[i3], C[i1])
                        sweep_ref, sweep_ext = O[i2], H[i2]

                    base_hi = max(H[i1], H[i2], H[i3])
                    base_lo = min(L[i1], L[i2], L[i3])
                    risk_pct = (risk / proj_entry) * 100.0

                    in_process_list.append(
                        {
                            "id": f"sfc_inc_{'L' if bull else 'S'}_{T[i1]}_{T[i3]}",
                            "model": "sfc3",
                            "tp": 101 if bull else 102,
                            "type_name": "SFC 3 Base",
                            "symbol_code": "SFC3",
                            "name": f"{'Bullish' if bull else 'Bearish'} SFC 3 Base",
                            "bull": bull,
                            "direction": "LONG" if bull else "SHORT",
                            "category": "in_process",
                            "status_code": "FORMING",
                            "status_label": "3-Candle Base Forming — Entry at C4 Open",
                            "is_incomplete": True,
                            "invalid_d": True,
                            "score": base_score,
                            "score_retracement": base_score,
                            "risk_pct": round(risk_pct, 2),
                            "rr_t1": round(cfg.rr_ratio, 2),
                            "points": {
                                "X": {"bar": i1, "time": T[i1], "price": C[i1]},
                                "A": {"bar": i2, "time": T[i2], "price": O[i2]},
                                "B": {"bar": i2, "time": T[i2], "price": L[i2] if bull else H[i2]},
                                "C": {"bar": i3, "time": T[i3], "price": C[i3]},
                                "D": None,
                                "E": None,
                            },
                            "sfc": {
                                "c0": {"bar": i1 - 1, "time": T[i1 - 1], "o": O[i1 - 1], "h": H[i1 - 1], "l": L[i1 - 1], "c": C[i1 - 1]},
                                "c1": {"bar": i1, "time": T[i1], "o": O[i1], "h": H[i1], "l": L[i1], "c": C[i1]},
                                "c2": {"bar": i2, "time": T[i2], "o": O[i2], "h": H[i2], "l": L[i2], "c": C[i2]},
                                "c3": {"bar": i3, "time": T[i3], "o": O[i3], "h": H[i3], "l": L[i3], "c": C[i3]},
                                "c4": None,
                                "base_high": base_hi,
                                "base_low": base_lo,
                                "breakout_level": break_lvl,
                                "sweep_ref": sweep_ref,
                                "sweep_extreme": sweep_ext,
                                "risk_abs": round(risk, 6),
                                "risk_pct": round(risk_pct, 2),
                                "rr_t1": cfg.rr_ratio,
                                "rr_t2": cfg.rr_t2_ratio if cfg.rr_t2_ratio > 0 else None,
                            },
                            "ratios": [
                                {"leg": "C1 Direction", "actual": round(C[i1], 4), "err_pct": 0.0, "theoretical": "Bullish (C1.C > C1.O)" if bull else "Bearish (C1.C < C1.O)"},
                                {"leg": "C2 Close & SL", "actual": round(C[i2], 4), "err_pct": round(abs(C[i1] - C[i2]) / max(C[i1], 1e-9) * 100.0, 2), "theoretical": f"C1.C > C2.C · SL=C2.L ({L[i2]:.2f})" if bull else f"C1.C < C2.C · SL=C2.H ({H[i2]:.2f})"},
                                {"leg": "C3 Trigger Close", "actual": round(C[i3], 4), "err_pct": round(abs(O[i2] - C[i3]) / max(O[i2], 1e-9) * 100.0, 2), "theoretical": f"C3.C < C2.O ({O[i2]:.2f})" if bull else f"C3.C > C2.O ({O[i2]:.2f})"},
                                {"leg": "C4 Trigger", "actual": None, "err_pct": None, "theoretical": f"Enter C4 Open · SL={stop:.2f}"},
                            ],
                            "zone": {"upper": base_hi, "lower": base_lo},
                            "levels": {
                                "entry": proj_entry,
                                "entry_after_c": proj_entry,
                                "entry_after_d": break_lvl,
                                "stop": stop,
                                "t1": t1,
                                "t2": t2,
                            },
                            "execution": {
                                "entry_hit": False,
                                "t1_hit": False,
                                "t2_hit": False,
                                "stop_hit": False,
                                "t1_bar": None,
                                "t2_bar": None,
                                "stop_bar": None,
                                "return_pct": None,
                                "unrealized_pct": None,
                                "rr_t1": round(cfg.rr_ratio, 2),
                                "rr_t2": round(cfg.rr_t2_ratio, 2) if cfg.rr_t2_ratio > 0 else None,
                                "bars_remaining": 1,
                                "pivot_len": 3,
                            },
                        }
                    )

        # Sort most recent first
        live_list.sort(key=lambda x: x["sfc"]["c4"]["bar"], reverse=True)
        in_process_list.sort(key=lambda x: x["sfc"]["c3"]["bar"], reverse=True)
        concluded_list.sort(key=lambda x: x["sfc"]["c4"]["bar"], reverse=True)

        # Build Backtest Stats Matrix
        rows = []
        all_trades = 0
        all_patterns = 0
        all_t1_wins = 0
        all_t2_wins = 0
        all_returns: List[float] = []

        for dir_key, sym_code, label in [
            ("LONG", "SFC-L", f"SFC 3 Base Long (1:{cfg.rr_ratio:g})"),
            ("SHORT", "SFC-S", f"SFC 3 Base Short (1:{cfg.rr_ratio:g})"),
        ]:
            b = stats_bucket[dir_key]
            tr = b["trades"]
            all_patterns += b["patterns"]
            all_trades += tr
            all_t1_wins += b["t1_wins"]
            all_t2_wins += b["t2_wins"]
            all_returns.extend(b["returns"])
            rows.append(
                {
                    "tp": 101 if dir_key == "LONG" else 102,
                    "symbol": sym_code,
                    "name": label,
                    "patterns": b["patterns"],
                    "trades": tr,
                    "t1_success_pct": round((b["t1_wins"] / tr) * 100.0, 2) if tr > 0 else None,
                    "t2_success_pct": round((b["t2_wins"] / tr) * 100.0, 2) if tr > 0 else None,
                    "avg_return_pct": round(sum(b["returns"]) / len(b["returns"]), 2) if b["returns"] else None,
                    "total_return_pct": round(sum(b["returns"]), 2) if b["returns"] else None,
                }
            )

        tot_row = {
            "symbol": "TOTAL",
            "name": "Total",
            "patterns": all_patterns,
            "trades": all_trades,
            "t1_success_pct": round((all_t1_wins / all_trades) * 100.0, 2) if all_trades > 0 else None,
            "t2_success_pct": round((all_t2_wins / all_trades) * 100.0, 2) if all_trades > 0 else None,
            "avg_return_pct": round(sum(all_returns) / len(all_returns), 2) if all_returns else None,
            "total_return_pct": round(sum(all_returns), 2) if all_returns else None,
        }

        concluded_wins = sum(1 for x in concluded_list if x["status_code"] in ("SUCCESS_T1", "SUCCESS_T2"))
        concluded_losses = sum(1 for x in concluded_list if x["status_code"] == "FAILED")

        return {
            "model": "sfc3",
            "summary": {
                "total_detected": len(live_list) + len(concluded_list) + len(in_process_list),
                "completed_total": len(live_list) + len(concluded_list),
                "live_count": len(live_list),
                "live_entry_pending": 0,
                "live_targets_active": len(live_list),
                "in_process_count": len(in_process_list),
                "concluded_count": len(concluded_list),
                "concluded_wins": concluded_wins,
                "concluded_losses": concluded_losses,
                "concluded_other": len(concluded_list) - concluded_wins - concluded_losses,
                "t1_win_rate": tot_row["t1_success_pct"],
                "t2_win_rate": tot_row["t2_success_pct"],
                "avg_return_pct": tot_row["avg_return_pct"],
                "total_return_pct": tot_row["total_return_pct"],
                "bars_analyzed": n,
                "last_price": current_price,
                "last_bar_time": T[-1],
                "rr_ratio": cfg.rr_ratio,
            },
            "live": live_list,
            "in_process": in_process_list,
            "concluded": concluded_list,
            "stats_matrix": {
                "rows": rows,
                "total": tot_row,
            },
        }

    def _empty_result(self, candles: List[Dict[str, Any]]) -> Dict[str, Any]:
        return {
            "model": "sfc3",
            "summary": {
                "total_detected": 0,
                "completed_total": 0,
                "live_count": 0,
                "live_entry_pending": 0,
                "live_targets_active": 0,
                "in_process_count": 0,
                "concluded_count": 0,
                "concluded_wins": 0,
                "concluded_losses": 0,
                "concluded_other": 0,
                "t1_win_rate": None,
                "t2_win_rate": None,
                "avg_return_pct": None,
                "total_return_pct": None,
                "bars_analyzed": len(candles),
                "last_price": float(candles[-1]["close"]) if candles else None,
                "last_bar_time": int(candles[-1]["time"]) if candles else None,
                "rr_ratio": self.cfg.rr_ratio,
            },
            "live": [],
            "in_process": [],
            "concluded": [],
            "stats_matrix": {
                "rows": [
                    {"tp": 101, "symbol": "SFC-L", "name": "SFC 3 Base Long", "patterns": 0, "trades": 0, "t1_success_pct": None, "t2_success_pct": None, "avg_return_pct": None, "total_return_pct": None},
                    {"tp": 102, "symbol": "SFC-S", "name": "SFC 3 Base Short", "patterns": 0, "trades": 0, "t1_success_pct": None, "t2_success_pct": None, "avg_return_pct": None, "total_return_pct": None},
                ],
                "total": {"symbol": "TOTAL", "name": "Total", "patterns": 0, "trades": 0, "t1_success_pct": None, "t2_success_pct": None, "avg_return_pct": None, "total_return_pct": None},
            },
        }
