"""
Flexible N-Candle High/Low Range Breakout Engine & Screener.

Strategy Rules (Flexible N candles, default N = 3):
  Given N consecutive candles [i_start .. i_end] (e.g., Candles 1..3 when N=3):
    - Range High = highest high across the N candles
    - Range Low  = lowest low across the N candles

  LONG (BUY) SETUP — Triggered on the (N+1)-th candle (e.g., Candle 4):
    - Validation: NOT all N formation candles have a bullish close (at least one C <= O)
    - Condition:  High of candle (N+1) breaks above Range High (H[i_trig] > Range High)
    - Entry:      Range High (or Open of candle N+1 if gapped above)
    - Stop Loss:  Range Low (lowest point among the N candles, with optional SL buffer %)
    - Target 1:   Entry + (Entry - SL) * R:R
    - Target 2:   Entry + (Entry - SL) * R:R_T2 (optional; 0 disables T2)

  SHORT (SELL) SETUP — Exact Reverse on the (N+1)-th candle:
    - Validation: NOT all N formation candles have a bearish close (at least one C >= O)
    - Condition:  Low of candle (N+1) breaks below Range Low (L[i_trig] < Range Low)
    - Entry:     Range Low (or Open of candle N+1 if gapped below)
    - Stop Loss: Range High (highest point among the N candles, with optional SL buffer %)
    - Target 1:  Entry - (SL - Entry) * R:R
    - Target 2:  Entry - (SL - Entry) * R:R_T2 (optional)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass
class BreakoutConfig:
    lookback_candles: int = 3    # Flexible N base candles (2..50; default 3 -> trigger on 4th candle)
    bull_on: bool = True
    bear_on: bool = True
    inc_on: bool = True
    rr_ratio: float = 2.0        # User-defined Risk-to-Reward ratio for Target 1
    rr_t2_ratio: float = 3.0     # Optional secondary target R:R (0 disables T2)
    sl_buffer_pct: float = 0.0   # Optional buffer % beyond N-candle Low/High (0 = exact)
    max_hold_bars: int = 48      # Bars after trigger before unresolved trade times out
    use_lookback: bool = False
    lookback_bars: int = 200

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "BreakoutConfig":
        if not data:
            return cls()
        cfg = cls()
        for k, v in data.items():
            if hasattr(cfg, k) and v is not None:
                ft = type(getattr(cfg, k))
                if ft is bool:
                    setattr(cfg, k, bool(v))
                elif ft is int:
                    setattr(cfg, k, int(round(float(v))))
                elif ft is float:
                    setattr(cfg, k, float(v))
                else:
                    setattr(cfg, k, str(v))
        cfg.lookback_candles = max(2, min(50, cfg.lookback_candles))
        cfg.rr_ratio = max(0.5, min(20.0, cfg.rr_ratio))
        if cfg.rr_t2_ratio > 0:
            cfg.rr_t2_ratio = max(cfg.rr_ratio + 0.1, min(30.0, cfg.rr_t2_ratio))
        cfg.sl_buffer_pct = max(0.0, min(5.0, cfg.sl_buffer_pct))
        cfg.max_hold_bars = max(6, min(500, cfg.max_hold_bars))
        return cfg


class RangeBreakoutScanner:
    def __init__(self, cfg: Optional[BreakoutConfig] = None):
        self.cfg = cfg or BreakoutConfig()

    def scan(self, candles: List[Dict[str, Any]]) -> Dict[str, Any]:
        n = len(candles)
        cfg = self.cfg
        N = cfg.lookback_candles
        if n < N + 1:
            return self._empty_result(candles)

        O = [float(c["open"]) for c in candles]
        H = [float(c["high"]) for c in candles]
        L = [float(c["low"]) for c in candles]
        C = [float(c["close"]) for c in candles]
        T = [int(c["time"]) for c in candles]
        last_idx = n - 1
        current_price = C[-1]
        buf = cfg.sl_buffer_pct / 100.0

        start_i = N
        if cfg.use_lookback:
            start_i = max(N, n - cfg.lookback_bars)

        live_list: List[Dict[str, Any]] = []
        in_process_list: List[Dict[str, Any]] = []
        concluded_list: List[Dict[str, Any]] = []
        seen_ids = set()

        stats_bucket: Dict[str, Dict[str, Any]] = {
            "LONG": {"patterns": 0, "trades": 0, "t1_wins": 0, "t2_wins": 0, "returns": []},
            "SHORT": {"patterns": 0, "trades": 0, "t1_wins": 0, "t2_wins": 0, "returns": []},
        }

        def evaluate_breakout(bull: bool, i_start: int, i_end: int, i_trig: int) -> Optional[Dict[str, Any]]:
            range_high = max(H[i_start : i_end + 1])
            range_low = min(L[i_start : i_end + 1])
            if range_high <= range_low:
                return None

            high_bar = i_start
            low_bar = i_start
            for b in range(i_start, i_end + 1):
                if H[b] == range_high:
                    high_bar = b
                if L[b] == range_low:
                    low_bar = b

            if bull:
                entry = max(O[i_trig], range_high)
                stop = range_low * (1.0 - buf)
                risk = entry - stop
                if risk <= 0:
                    return None
                t1 = entry + risk * cfg.rr_ratio
                t2 = (entry + risk * cfg.rr_t2_ratio) if cfg.rr_t2_ratio > 0 else None
            else:
                entry = min(O[i_trig], range_low)
                stop = range_high * (1.0 + buf)
                risk = stop - entry
                if risk <= 0:
                    return None
                t1 = entry - risk * cfg.rr_ratio
                t2 = (entry - risk * cfg.rr_t2_ratio) if cfg.rr_t2_ratio > 0 else None

            # Causal outcome evaluation from trigger bar onward
            t1_hit = False
            t2_hit = False
            stop_hit = False
            t1_bar: Optional[int] = None
            t2_bar: Optional[int] = None
            stop_bar: Optional[int] = None

            end_eval = min(last_idx, i_trig + cfg.max_hold_bars)
            for k in range(i_trig, end_eval + 1):
                sl_touched = (L[k] <= stop) if bull else (H[k] >= stop)
                t1_touched = (H[k] >= t1) if bull else (L[k] <= t1)
                t2_touched = ((H[k] >= t2) if bull else (L[k] <= t2)) if t2 is not None else False

                if k == i_trig:
                    # On breakout candle itself: if outside reversal closed against direction and hit SL -> stop_hit
                    if sl_touched and ((bull and C[k] < entry) or ((not bull) and C[k] > entry)):
                        stop_hit = True
                        stop_bar = k
                        break
                    if t1_touched and not t1_hit:
                        t1_hit = True
                        t1_bar = k
                    if t2_touched and t1_hit and not t2_hit:
                        t2_hit = True
                        t2_bar = k
                        break
                    continue

                if sl_touched and not t1_hit:
                    stop_hit = True
                    stop_bar = k
                    break

                if t1_touched and not t1_hit:
                    t1_hit = True
                    t1_bar = k

                if t2_touched and t1_hit and not t2_hit:
                    t2_hit = True
                    t2_bar = k
                    break

                if sl_touched and t1_hit:
                    stop_hit = True
                    stop_bar = k
                    break

            active_window = last_idx <= (i_trig + cfg.max_hold_bars)
            bars_left = max(0, (i_trig + cfg.max_hold_bars) - last_idx)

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
                status_label = "Live - Breakout Active"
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

            range_pct = ((range_high - range_low) / max(range_low, 1e-9)) * 100.0
            risk_pct = (risk / max(entry, 1e-9)) * 100.0
            brk_ext = ((H[i_trig] - range_high) / max(range_high - range_low, 1e-9)) if bull else ((range_low - L[i_trig]) / max(range_high - range_low, 1e-9))
            score = round(min(99.5, max(78.0, 84.0 + min(1.0, max(0.0, brk_ext)) * 12.0 + (3.5 if i_trig == last_idx else 0.0))), 2)

            exit_bar = t2_bar or stop_bar or (t1_bar if t2 is None else None)
            if exit_bar is None and category == "concluded":
                exit_bar = end_eval

            pid = f"brk_{N}_{'L' if bull else 'S'}_{T[i_start]}_{T[i_trig]}"
            return {
                "id": pid,
                "model": "breakout",
                "tp": 201 if bull else 202,
                "type_name": f"{N}-Bar Breakout",
                "symbol_code": f"BRK{N}",
                "name": f"{'Bullish' if bull else 'Bearish'} {N}-Bar Breakout",
                "bull": bull,
                "direction": dir_key,
                "category": category,
                "status_code": status_code,
                "status_label": status_label,
                "is_incomplete": False,
                "invalid_d": False,
                "score": score,
                "score_retracement": round(min(100.0, max(0.0, brk_ext * 100.0)), 1),
                "risk_pct": round(risk_pct, 2),
                "rr_t1": round(cfg.rr_ratio, 2),
                "points": {
                    "X": {"bar": i_start, "time": T[i_start], "price": range_low if bull else range_high},
                    "A": {"bar": low_bar, "time": T[low_bar], "price": range_low},
                    "B": {"bar": high_bar, "time": T[high_bar], "price": range_high},
                    "C": {"bar": i_end, "time": T[i_end], "price": C[i_end]},
                    "D": {"bar": i_trig, "time": T[i_trig], "price": C[i_trig]},
                    "E": {"bar": i_trig, "time": T[i_trig], "price": entry},
                },
                "breakout": {
                    "lookback_candles": N,
                    "start_bar": i_start,
                    "end_bar": i_end,
                    "trig_bar": i_trig,
                    "start_time": T[i_start],
                    "end_time": T[i_end],
                    "trig_time": T[i_trig],
                    "high_bar": high_bar,
                    "low_bar": low_bar,
                    "range_high": range_high,
                    "range_low": range_low,
                    "range_pct": round(range_pct, 2),
                    "risk_abs": round(risk, 6),
                    "risk_pct": round(risk_pct, 2),
                    "rr_t1": cfg.rr_ratio,
                    "rr_t2": cfg.rr_t2_ratio if cfg.rr_t2_ratio > 0 else None,
                    "current_bar_breakout": i_trig == last_idx,
                    "trig_ohlc": {"bar": i_trig, "time": T[i_trig], "o": O[i_trig], "h": H[i_trig], "l": L[i_trig], "c": C[i_trig]},
                },
                "ratios": [
                    {"leg": f"{N}-Candle High", "actual": round(range_high, 4), "err_pct": 0.0, "theoretical": "Breakout Entry" if bull else "Stop Loss"},
                    {"leg": f"{N}-Candle Low", "actual": round(range_low, 4), "err_pct": round(range_pct, 2), "theoretical": "Stop Loss" if bull else "Breakdown Entry"},
                    {"leg": f"Candle {N+1} Trigger", "actual": round(H[i_trig] if bull else L[i_trig], 4), "err_pct": round(risk_pct, 2), "theoretical": f"H > {range_high:.2f}" if bull else f"L < {range_low:.2f}"},
                    {"leg": f"Target 1 (1:{cfg.rr_ratio:g}R)", "actual": round(t1, 4), "err_pct": 0.0, "theoretical": f"Risk {risk:.4f} × {cfg.rr_ratio:g}"},
                ],
                "zone": {"upper": range_high, "lower": range_low},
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
                    "exit_bar": exit_bar,
                    "return_pct": None if ret_pct is None else round(ret_pct, 2),
                    "unrealized_pct": None if unrealized_pct is None else round(unrealized_pct, 2),
                    "rr_t1": round(cfg.rr_ratio, 2),
                    "rr_t2": round(cfg.rr_t2_ratio, 2) if cfg.rr_t2_ratio > 0 else None,
                    "bars_remaining": bars_left,
                    "pivot_len": N + 1,
                },
            }

        # Non-overlapping sequential scan across history
        i_trig = start_i
        while i_trig < n:
            i_start = i_trig - N
            i_end = i_trig - 1
            rh = max(H[i_start : i_trig])
            rl = min(L[i_start : i_trig])
            all_bull_form = all(C[b] > O[b] for b in range(i_start, i_trig))
            all_bear_form = all(C[b] < O[b] for b in range(i_start, i_trig))
            long_brk = cfg.bull_on and (not all_bull_form) and (H[i_trig] > rh)
            short_brk = cfg.bear_on and (not all_bear_form) and (L[i_trig] < rl)
            if not (long_brk or short_brk):
                i_trig += 1
                continue

            if long_brk and short_brk:
                bull = C[i_trig] >= O[i_trig]
            else:
                bull = long_brk

            item = evaluate_breakout(bull, i_start, i_end, i_trig)
            if item:
                seen_ids.add(item["id"])
                if item["category"] == "live":
                    live_list.append(item)
                    # Stop historical loop once we hit a live trade; we'll still inspect last_idx independently below
                    break
                else:
                    concluded_list.append(item)
                    ex_bar = item["execution"].get("exit_bar")
                    i_trig = max(i_trig + 1, (ex_bar + 1) if ex_bar is not None else (i_trig + 1))
                    continue
            i_trig += 1

        # Always evaluate the CURRENT live candle (last_idx) against its immediate preceding N closed candles
        # so the Screener & Algo never miss a fresh live (N+1)-th candle breakout!
        cur_start = last_idx - N
        cur_end = last_idx - 1
        cur_rh = max(H[cur_start:last_idx])
        cur_rl = min(L[cur_start:last_idx])
        cur_all_bull = all(C[b] > O[b] for b in range(cur_start, last_idx))
        cur_all_bear = all(C[b] < O[b] for b in range(cur_start, last_idx))
        cur_long = cfg.bull_on and (not cur_all_bull) and (H[last_idx] > cur_rh)
        cur_short = cfg.bear_on and (not cur_all_bear) and (L[last_idx] < cur_rl)

        if cur_long or cur_short:
            cur_bull = (C[last_idx] >= O[last_idx]) if (cur_long and cur_short) else cur_long
            cur_pid = f"brk_{N}_{'L' if cur_bull else 'S'}_{T[cur_start]}_{T[last_idx]}"
            if cur_pid not in seen_ids:
                item = evaluate_breakout(cur_bull, cur_start, cur_end, last_idx)
                if item:
                    seen_ids.add(item["id"])
                    if item["category"] == "live":
                        live_list.append(item)
                    else:
                        concluded_list.append(item)
        elif cfg.inc_on and cur_rh > cur_rl:
            # Current candle is trading INSIDE the preceding N-candle box -> FORMING / WATCHING BREAKOUT!
            high_bar = cur_start
            low_bar = cur_start
            for b in range(cur_start, cur_end + 1):
                if H[b] == cur_rh:
                    high_bar = b
                if L[b] == cur_rl:
                    low_bar = b
            range_pct = ((cur_rh - cur_rl) / max(cur_rl, 1e-9)) * 100.0
            dist_long = max(0.0, (cur_rh - current_price) / max(cur_rh, 1e-9) * 100.0)
            dist_short = max(0.0, (current_price - cur_rl) / max(cur_rl, 1e-9) * 100.0)

            candidates: List[tuple] = []
            if cfg.bull_on and (not cur_all_bull) and H[last_idx] <= cur_rh:
                candidates.append((dist_long, True))
            if cfg.bear_on and (not cur_all_bear) and L[last_idx] >= cur_rl:
                candidates.append((dist_short, False))
            candidates.sort(key=lambda x: x[0])

            for dist_pct, bull in candidates:
                if bull:
                    entry = cur_rh
                    stop = cur_rl * (1.0 - buf)
                    risk = entry - stop
                    t1 = entry + risk * cfg.rr_ratio
                    t2 = (entry + risk * cfg.rr_t2_ratio) if cfg.rr_t2_ratio > 0 else None
                else:
                    entry = cur_rl
                    stop = cur_rh * (1.0 + buf)
                    risk = stop - entry
                    t1 = entry - risk * cfg.rr_ratio
                    t2 = (entry - risk * cfg.rr_t2_ratio) if cfg.rr_t2_ratio > 0 else None

                if risk <= 0:
                    continue
                risk_pct = (risk / max(entry, 1e-9)) * 100.0
                prox_score = round(min(98.5, max(72.0, 96.0 - dist_pct * 25.0)), 2)

                in_process_list.append(
                    {
                        "id": f"brk_inc_{N}_{'L' if bull else 'S'}_{T[cur_start]}_{T[cur_end]}",
                        "model": "breakout",
                        "tp": 201 if bull else 202,
                        "type_name": f"{N}-Bar Breakout",
                        "symbol_code": f"BRK{N}",
                        "name": f"{'Bullish' if bull else 'Bearish'} {N}-Bar Box Watch",
                        "bull": bull,
                        "direction": "LONG" if bull else "SHORT",
                        "category": "in_process",
                        "status_code": "FORMING",
                        "status_label": (
                            f"Watch Break > {cur_rh:.4g} ({dist_pct:.2f}% away)"
                            if bull
                            else f"Watch Break < {cur_rl:.4g} ({dist_pct:.2f}% away)"
                        ),
                        "is_incomplete": True,
                        "invalid_d": True,
                        "score": prox_score,
                        "score_retracement": round(max(0.0, 100.0 - dist_pct * 20.0), 1),
                        "risk_pct": round(risk_pct, 2),
                        "rr_t1": round(cfg.rr_ratio, 2),
                        "points": {
                            "X": {"bar": cur_start, "time": T[cur_start], "price": cur_rl if bull else cur_rh},
                            "A": {"bar": low_bar, "time": T[low_bar], "price": cur_rl},
                            "B": {"bar": high_bar, "time": T[high_bar], "price": cur_rh},
                            "C": {"bar": cur_end, "time": T[cur_end], "price": C[cur_end]},
                            "D": None,
                            "E": None,
                        },
                        "breakout": {
                            "lookback_candles": N,
                            "start_bar": cur_start,
                            "end_bar": cur_end,
                            "trig_bar": last_idx,
                            "start_time": T[cur_start],
                            "end_time": T[cur_end],
                            "trig_time": T[last_idx],
                            "high_bar": high_bar,
                            "low_bar": low_bar,
                            "range_high": cur_rh,
                            "range_low": cur_rl,
                            "range_pct": round(range_pct, 2),
                            "dist_pct": round(dist_pct, 3),
                            "risk_abs": round(risk, 6),
                            "risk_pct": round(risk_pct, 2),
                            "rr_t1": cfg.rr_ratio,
                            "rr_t2": cfg.rr_t2_ratio if cfg.rr_t2_ratio > 0 else None,
                            "current_bar_breakout": False,
                            "trig_ohlc": None,
                        },
                        "ratios": [
                            {"leg": f"{N}-Candle High", "actual": round(cur_rh, 4), "err_pct": round(dist_long, 2), "theoretical": "Buy Trigger" if bull else "Stop Loss"},
                            {"leg": f"{N}-Candle Low", "actual": round(cur_rl, 4), "err_pct": round(dist_short, 2), "theoretical": "Stop Loss" if bull else "Sell Trigger"},
                            {"leg": f"Target 1 (1:{cfg.rr_ratio:g}R)", "actual": round(t1, 4), "err_pct": round(risk_pct, 2), "theoretical": f"Risk {risk:.4f} × {cfg.rr_ratio:g}"},
                        ],
                        "zone": {"upper": cur_rh, "lower": cur_rl},
                        "levels": {
                            "entry": entry,
                            "entry_after_c": entry,
                            "entry_after_d": entry,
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
                            "pivot_len": N,
                        },
                    }
                )

        # Sort most recent first (current-bar live breakouts at the very top!)
        live_list.sort(key=lambda x: x["breakout"]["trig_bar"], reverse=True)
        concluded_list.sort(key=lambda x: x["breakout"]["trig_bar"], reverse=True)

        rows = []
        all_trades = 0
        all_patterns = 0
        all_t1_wins = 0
        all_t2_wins = 0
        all_returns: List[float] = []

        for dir_key, sym_code, label in [
            ("LONG", f"BRK{N}-L", f"{N}-Bar Breakout Long (1:{cfg.rr_ratio:g})"),
            ("SHORT", f"BRK{N}-S", f"{N}-Bar Breakout Short (1:{cfg.rr_ratio:g})"),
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
                    "tp": 201 if dir_key == "LONG" else 202,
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
            "model": "breakout",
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
                "lookback_candles": N,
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
        N = self.cfg.lookback_candles
        return {
            "model": "breakout",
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
                "lookback_candles": N,
            },
            "live": [],
            "in_process": [],
            "concluded": [],
            "stats_matrix": {
                "rows": [
                    {"tp": 201, "symbol": f"BRK{N}-L", "name": f"{N}-Bar Breakout Long", "patterns": 0, "trades": 0, "t1_success_pct": None, "t2_success_pct": None, "avg_return_pct": None, "total_return_pct": None},
                    {"tp": 202, "symbol": f"BRK{N}-S", "name": f"{N}-Bar Breakout Short", "patterns": 0, "trades": 0, "t1_success_pct": None, "t2_success_pct": None, "avg_return_pct": None, "total_return_pct": None},
                ],
                "total": {"symbol": "TOTAL", "name": "Total", "patterns": 0, "trades": 0, "t1_success_pct": None, "t2_success_pct": None, "avg_return_pct": None, "total_return_pct": None},
            },
        }
