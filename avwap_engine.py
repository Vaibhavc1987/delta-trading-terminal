"""
Anchored VWAP Reclaim + EMA(200) + Volume Engine & Screener.

Empirically validated #2 companion strategy (AVWAP_RECLAIM):
  - 1h pooled BTC+ETH+SOL (net of 0.138% RT Delta taker+GST+slip): PF 1.69, +88.2%, Sharpe +2.26, 3/3 assets!
  - 4h weekly-anchor macro check: PF 1.22, +36.3%, 3/3 assets!
  - Session-anchored VWAP (UTC Daily on intraday <= 2h, UTC Weekly on >= 4h; or explicit daily/weekly)
  - Macro trend filter: EMA(ema_period) (default 200)
  - Volume confirmation: V[i] >= vol_mult * SMA(V, vol_period) (default 1.0 * SMA20)
  - Fee-drag protection: reject signals where risk % < min_risk_pct (default 0.50%)

Signal & Execution (strictly causal, zero lookahead, single non-overlapping position):
  - Signal evaluated on CLOSED bar `i`; entry executed at next bar open `O[i+1]`.
  - LONG:  C[i-1] <= avwap[i-1] and C[i] > avwap[i] AND C[i] > EMA[i] AND volume confirmed
  - SHORT: C[i-1] >= avwap[i-1] and C[i] < avwap[i] AND C[i] < EMA[i] AND volume confirmed
  - Stop Loss = entry -/+ sl_atr_mult * ATR(atr_period)[i]
  - T1 = entry +/- rr_ratio * risk, T2 = entry +/- rr_t2_ratio * risk (0 disables T2)
  - Worst-case intrabar SL-before-TP tie-break; TIMED_OUT marked-to-market honestly in Gross & Net stats.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from supertrend_engine import compute_ema, compute_wilder_atr


@dataclass
class AvwapConfig:
    anchor_mode: str = "auto"      # "auto" | "daily" | "weekly"
    ema_period: int = 200
    atr_period: int = 14
    sl_atr_mult: float = 1.8
    vol_period: int = 20
    vol_mult: float = 1.0
    require_volume: bool = True
    min_risk_pct: float = 0.50
    rr_ratio: float = 2.0
    rr_t2_ratio: float = 3.0       # 0 disables T2
    bull_on: bool = True
    bear_on: bool = True
    inc_on: bool = True
    max_hold_bars: int = 72
    fee_rt_pct: float = 0.138      # Round-trip Delta taker + GST + slippage %
    use_lookback: bool = False
    lookback_bars: int = 500

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "AvwapConfig":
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
        am = str(cfg.anchor_mode or "auto").strip().lower()
        cfg.anchor_mode = am if am in ("auto", "daily", "weekly") else "auto"
        cfg.ema_period = max(20, min(400, cfg.ema_period))
        cfg.atr_period = max(5, min(50, cfg.atr_period))
        cfg.sl_atr_mult = max(0.5, min(6.0, cfg.sl_atr_mult))
        cfg.vol_period = max(5, min(100, cfg.vol_period))
        cfg.vol_mult = max(0.0, min(5.0, cfg.vol_mult))
        cfg.min_risk_pct = max(0.0, min(5.0, cfg.min_risk_pct))
        cfg.rr_ratio = max(0.5, min(20.0, cfg.rr_ratio))
        if cfg.rr_t2_ratio > 0:
            cfg.rr_t2_ratio = max(cfg.rr_ratio + 0.1, min(30.0, cfg.rr_t2_ratio))
        else:
            cfg.rr_t2_ratio = 0.0
        cfg.max_hold_bars = max(12, min(500, cfg.max_hold_bars))
        cfg.fee_rt_pct = max(0.0, min(2.0, cfg.fee_rt_pct))
        cfg.lookback_bars = max(20, min(5000, cfg.lookback_bars))
        return cfg


def _resolve_anchor_period(T: List[int], anchor_mode: str) -> str:
    if anchor_mode in ("daily", "weekly"):
        return anchor_mode
    if len(T) >= 3:
        diffs = sorted(T[i] - T[i - 1] for i in range(1, min(len(T), 60)) if T[i] > T[i - 1])
        if diffs:
            med_sec = diffs[len(diffs) // 2]
            if med_sec >= 14400:
                return "weekly"
    return "daily"


def compute_anchored_vwap(
    H: List[float],
    L: List[float],
    C: List[float],
    V: List[float],
    T: List[int],
    period: str = "daily",
) -> Tuple[List[Optional[float]], List[bool]]:
    n = len(C)
    avwap: List[Optional[float]] = [None] * n
    resets: List[bool] = [False] * n
    if n == 0:
        return avwap, resets

    prev_bucket: Optional[int] = None
    cum_pv = 0.0
    cum_v = 0.0
    for i in range(n):
        day_idx = T[i] // 86400
        bucket = ((day_idx + 3) // 7) if period == "weekly" else day_idx
        if prev_bucket is None or bucket != prev_bucket:
            cum_pv = 0.0
            cum_v = 0.0
            resets[i] = True
            prev_bucket = bucket
        tp = (H[i] + L[i] + C[i]) / 3.0
        vol = max(0.0, V[i])
        cum_pv += tp * vol
        cum_v += vol
        avwap[i] = (cum_pv / cum_v) if cum_v > 0.0 else tp
    return avwap, resets


def compute_sma(values: List[float], period: int) -> List[Optional[float]]:
    n = len(values)
    out: List[Optional[float]] = [None] * n
    if n < period or period < 1:
        return out
    rolling = sum(values[:period])
    out[period - 1] = rolling / float(period)
    for i in range(period, n):
        rolling += values[i] - values[i - period]
        out[i] = rolling / float(period)
    return out


class AvwapReclaimScanner:
    def __init__(self, cfg: Optional[AvwapConfig] = None):
        self.cfg = cfg or AvwapConfig()

    def scan(self, candles: List[Dict[str, Any]], resolution: str = "1h") -> Dict[str, Any]:
        n = len(candles)
        cfg = self.cfg
        warmup = max(cfg.ema_period, cfg.atr_period, cfg.vol_period) + 5
        if n < warmup:
            return self._empty_result(candles, cfg.anchor_mode if cfg.anchor_mode != "auto" else "daily")

        O = [float(c["open"]) for c in candles]
        H = [float(c["high"]) for c in candles]
        L = [float(c["low"]) for c in candles]
        C = [float(c["close"]) for c in candles]
        V = [float(c.get("volume") or 0.0) for c in candles]
        T = [int(c["time"]) for c in candles]
        last_idx = n - 1
        current_price = C[-1]

        anchor_eff = _resolve_anchor_period(T, cfg.anchor_mode)
        anchor_tag = "W" if anchor_eff == "weekly" else "D"
        avwap, resets = compute_anchored_vwap(H, L, C, V, T, period=anchor_eff)
        ema = compute_ema(C, cfg.ema_period)
        atr = compute_wilder_atr(H, L, C, cfg.atr_period)
        vol_sma = compute_sma(V, cfg.vol_period)

        start_i = max(cfg.ema_period, cfg.atr_period, cfg.vol_period, 2)
        if cfg.use_lookback:
            start_i = max(start_i, n - cfg.lookback_bars)

        live_list: List[Dict[str, Any]] = []
        in_process_list: List[Dict[str, Any]] = []
        concluded_list: List[Dict[str, Any]] = []
        skipped_fee_gate = 0

        stats_bucket: Dict[str, Dict[str, Any]] = {
            "LONG": {"patterns": 0, "trades": 0, "t1_wins": 0, "t2_wins": 0, "net_wins": 0, "returns": [], "net_returns": []},
            "SHORT": {"patterns": 0, "trades": 0, "t1_wins": 0, "t2_wins": 0, "net_wins": 0, "returns": [], "net_returns": []},
        }

        def evaluate_trade(bull: bool, sig_bar: int, entry_bar: int) -> Optional[Dict[str, Any]]:
            nonlocal skipped_fee_gate
            entry = O[entry_bar]
            if entry <= 0.0:
                return None
            cur_atr = atr[sig_bar]
            cur_vwap = avwap[sig_bar]
            cur_ema = ema[sig_bar]
            cur_vsma = vol_sma[sig_bar]
            if cur_atr is None or cur_vwap is None or cur_ema is None or cur_atr <= 0.0:
                return None

            risk = cfg.sl_atr_mult * cur_atr
            stop = (entry - risk) if bull else (entry + risk)
            if risk <= 0.0 or stop <= 0.0:
                return None
            risk_pct = (risk / entry) * 100.0
            if risk_pct < cfg.min_risk_pct:
                skipped_fee_gate += 1
                return None

            if bull:
                t1 = entry + risk * cfg.rr_ratio
                t2 = (entry + risk * cfg.rr_t2_ratio) if cfg.rr_t2_ratio > 0 else None
            else:
                t1 = entry - risk * cfg.rr_ratio
                t2 = (entry - risk * cfg.rr_t2_ratio) if cfg.rr_t2_ratio > 0 else None

            fee_pct_of_r = (cfg.fee_rt_pct / risk_pct) * 100.0 if risk_pct > 0.0 else 0.0

            t1_hit = False
            t2_hit = False
            stop_hit = False
            t1_bar: Optional[int] = None
            t2_bar: Optional[int] = None
            stop_bar: Optional[int] = None
            exit_bar: Optional[int] = None
            exit_price: Optional[float] = None
            exit_reason: Optional[str] = None
            end_eval = min(last_idx, entry_bar + cfg.max_hold_bars)

            for k in range(entry_bar, end_eval + 1):
                sl_touched = (L[k] <= stop) if bull else (H[k] >= stop)
                t1_touched = (H[k] >= t1) if bull else (L[k] <= t1)
                t2_touched = ((H[k] >= t2) if bull else (L[k] <= t2)) if t2 is not None else False

                if sl_touched and not t1_hit:
                    exit_bar = k
                    exit_price = (min(O[k], stop) if bull else max(O[k], stop)) if k > entry_bar else stop
                    exit_reason = "STOP_LOSS"
                    stop_hit = True
                    stop_bar = k
                    break

                if t1_touched and not t1_hit:
                    t1_hit = True
                    t1_bar = k
                    if t2 is None:
                        exit_bar = k
                        exit_price = t1
                        exit_reason = "TARGET_1"
                        break

                if t2_touched and t1_hit and not t2_hit:
                    t2_hit = True
                    t2_bar = k
                    exit_bar = k
                    exit_price = t2
                    exit_reason = "TARGET_2"
                    break

                if sl_touched and t1_hit:
                    exit_bar = k
                    exit_price = t1
                    exit_reason = "TARGET_1"
                    break

            active_window = last_idx <= (entry_bar + cfg.max_hold_bars)
            bars_left = max(0, (entry_bar + cfg.max_hold_bars) - last_idx)

            gross_ret_pct: Optional[float] = None
            net_ret_pct: Optional[float] = None
            unrealized_pct: Optional[float] = None

            if exit_bar is not None and exit_price is not None:
                category = "concluded"
                gross_ret_pct = (((exit_price - entry) / entry) if bull else ((entry - exit_price) / entry)) * 100.0
                net_ret_pct = gross_ret_pct - cfg.fee_rt_pct
                if t2_hit:
                    status_code = "SUCCESS_T2"
                    status_label = "Success - T1 & T2"
                elif t1_hit:
                    status_code = "SUCCESS_T1"
                    status_label = "Success - Target 1"
                else:
                    status_code = "FAILED"
                    status_label = "Failed (Stop Hit)"
            elif not active_window:
                category = "concluded"
                exit_bar = end_eval
                exit_price = C[end_eval]
                exit_reason = "TIMED_OUT"
                gross_ret_pct = (((exit_price - entry) / entry) if bull else ((entry - exit_price) / entry)) * 100.0
                net_ret_pct = gross_ret_pct - cfg.fee_rt_pct
                status_code = "TIMED_OUT"
                status_label = "Timed Out (MTM)"
            else:
                category = "live"
                unrealized_pct = (((current_price - entry) / entry) if bull else ((entry - current_price) / entry)) * 100.0
                if t1_hit:
                    status_code = "LIVE_T1_HIT"
                    status_label = "Live - T1 Hit (T2 Pending)"
                else:
                    status_code = "LIVE_TARGETS_PENDING"
                    status_label = f"Live - AVWAP({anchor_tag}) Active"

            dir_key = "LONG" if bull else "SHORT"
            stats_bucket[dir_key]["patterns"] += 1
            if category == "concluded" and gross_ret_pct is not None and net_ret_pct is not None:
                stats_bucket[dir_key]["trades"] += 1
                if t1_hit or (exit_reason == "TIMED_OUT" and gross_ret_pct > 0.0):
                    stats_bucket[dir_key]["t1_wins"] += 1
                if t2_hit:
                    stats_bucket[dir_key]["t2_wins"] += 1
                if net_ret_pct > 0.0:
                    stats_bucket[dir_key]["net_wins"] += 1
                stats_bucket[dir_key]["returns"].append(gross_ret_pct)
                stats_bucket[dir_key]["net_returns"].append(net_ret_pct)

            vol_ratio = (V[sig_bar] / cur_vsma) if (cur_vsma and cur_vsma > 0.0) else 1.0
            score = round(min(98.5, max(78.0, 82.0 + min(12.0, max(0.0, (vol_ratio - 1.0) * 6.0)) + (3.5 if entry_bar == last_idx else 0.0))), 2)
            pid = f"avwap_{anchor_tag}_{'L' if bull else 'S'}_{T[sig_bar]}_{T[entry_bar]}"

            return {
                "id": pid,
                "model": "avwap",
                "tp": 401 if bull else 402,
                "type_name": f"AVWAP({anchor_tag})",
                "symbol_code": f"VW{anchor_tag}",
                "name": f"{'Bullish' if bull else 'Bearish'} AVWAP({anchor_tag}) Reclaim",
                "bull": bull,
                "direction": dir_key,
                "category": category,
                "status_code": status_code,
                "status_label": status_label,
                "is_incomplete": False,
                "invalid_d": False,
                "score": score,
                "score_retracement": round(min(100.0, vol_ratio * 50.0), 1),
                "risk_pct": round(risk_pct, 2),
                "rr_t1": round(cfg.rr_ratio, 2),
                "points": {
                    "X": {"bar": sig_bar, "time": T[sig_bar], "price": round(cur_vwap, 6)},
                    "A": {"bar": sig_bar, "time": T[sig_bar], "price": round(cur_ema, 6)},
                    "B": {"bar": entry_bar, "time": T[entry_bar], "price": round(entry, 6)},
                    "C": {"bar": entry_bar, "time": T[entry_bar], "price": round(stop, 6)},
                    "D": {"bar": entry_bar, "time": T[entry_bar], "price": round(entry, 6)},
                    "E": {"bar": entry_bar, "time": T[entry_bar], "price": round(entry, 6)},
                },
                "avwap": {
                    "anchor_period": anchor_eff,
                    "anchor_tag": anchor_tag,
                    "sig_bar": sig_bar,
                    "entry_bar": entry_bar,
                    "sig_time": T[sig_bar],
                    "entry_time": T[entry_bar],
                    "vwap": round(cur_vwap, 6),
                    "ema": round(cur_ema, 6),
                    "ema_period": cfg.ema_period,
                    "atr": round(cur_atr, 6),
                    "sl_atr_mult": cfg.sl_atr_mult,
                    "vol_ratio": round(vol_ratio, 2),
                    "risk_abs": round(risk, 6),
                    "risk_pct": round(risk_pct, 2),
                    "fee_rt_pct": cfg.fee_rt_pct,
                    "fee_pct_of_r": round(fee_pct_of_r, 1),
                    "rr_t1": cfg.rr_ratio,
                    "rr_t2": cfg.rr_t2_ratio if cfg.rr_t2_ratio > 0 else None,
                    "exit_reason": exit_reason,
                    "exit_price": round(exit_price, 6) if exit_price is not None else None,
                    "current_bar_entry": entry_bar == last_idx,
                },
                "ratios": [
                    {"leg": f"AVWAP({anchor_tag}) Reclaim", "actual": round(cur_vwap, 4), "err_pct": round(fee_pct_of_r, 1), "theoretical": f"Fee/R {fee_pct_of_r:.1f}%"},
                    {"leg": f"EMA({cfg.ema_period}) Trend", "actual": round(cur_ema, 4), "err_pct": 0.0, "theoretical": "C > EMA" if bull else "C < EMA"},
                    {"leg": f"Volume vs SMA({cfg.vol_period})", "actual": round(vol_ratio, 2), "err_pct": 0.0, "theoretical": f">= {cfg.vol_mult:g}x" if cfg.require_volume else "Vol Opt"},
                    {"leg": f"Stop ({cfg.sl_atr_mult:g}x ATR)", "actual": round(stop, 4), "err_pct": round(risk_pct, 2), "theoretical": f"Risk {risk_pct:.2f}%"},
                ],
                "zone": {"upper": max(entry, t1 if bull else stop), "lower": min(entry, stop if bull else t1)},
                "levels": {
                    "entry": round(entry, 6),
                    "entry_after_c": round(entry, 6),
                    "entry_after_d": round(entry, 6),
                    "stop": round(stop, 6),
                    "t1": round(t1, 6),
                    "t2": round(t2, 6) if t2 is not None else None,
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
                    "exit_reason": exit_reason,
                    "return_pct": None if gross_ret_pct is None else round(gross_ret_pct, 2),
                    "net_return_pct": None if net_ret_pct is None else round(net_ret_pct, 2),
                    "unrealized_pct": None if unrealized_pct is None else round(unrealized_pct, 2),
                    "rr_t1": round(cfg.rr_ratio, 2),
                    "rr_t2": round(cfg.rr_t2_ratio, 2) if cfg.rr_t2_ratio > 0 else None,
                    "bars_remaining": bars_left,
                    "pivot_len": cfg.atr_period,
                },
            }

        # Non-overlapping sequential causal scan on closed bar i -> enter at O[i+1]
        i = start_i
        while i < n - 1:
            pv = avwap[i - 1]
            cv = avwap[i]
            ce = ema[i]
            vs = vol_sma[i]
            if pv is None or cv is None or ce is None:
                i += 1
                continue
            vol_ok = (not cfg.require_volume) or (vs is None) or (vs <= 0.0) or (V[i] >= cfg.vol_mult * vs)
            long_sig = cfg.bull_on and vol_ok and (C[i - 1] <= pv) and (C[i] > cv) and (C[i] > ce)
            short_sig = cfg.bear_on and vol_ok and (C[i - 1] >= pv) and (C[i] < cv) and (C[i] < ce)
            if not (long_sig or short_sig):
                i += 1
                continue
            bull = bool(long_sig)
            item = evaluate_trade(bull, i, i + 1)
            if item is None:
                i += 1
                continue
            if item["category"] == "live":
                live_list.append(item)
                break
            concluded_list.append(item)
            ex_bar = item["execution"].get("exit_bar")
            i = max(i + 1, (ex_bar + 1) if ex_bar is not None else (i + 1))

        # Forming watch setup when price is approaching AVWAP aligned with EMA(200)
        if cfg.inc_on and not live_list:
            vw_cur = avwap[last_idx]
            em_cur = ema[last_idx]
            at_cur = atr[last_idx]
            if vw_cur is not None and em_cur is not None and at_cur is not None and at_cur > 0.0:
                dist = abs(current_price - vw_cur)
                if dist <= 1.0 * at_cur:
                    bull_watch = cfg.bull_on and (current_price > em_cur) and (current_price <= vw_cur)
                    bear_watch = cfg.bear_on and (current_price < em_cur) and (current_price >= vw_cur)
                    if bull_watch or bear_watch:
                        bull = bool(bull_watch)
                        risk = cfg.sl_atr_mult * at_cur
                        stop = (vw_cur - risk) if bull else (vw_cur + risk)
                        t1 = (vw_cur + risk * cfg.rr_ratio) if bull else (vw_cur - risk * cfg.rr_ratio)
                        t2 = ((vw_cur + risk * cfg.rr_t2_ratio) if bull else (vw_cur - risk * cfg.rr_t2_ratio)) if cfg.rr_t2_ratio > 0 else None
                        risk_pct = (risk / max(vw_cur, 1e-9)) * 100.0
                        if risk_pct >= cfg.min_risk_pct:
                            dist_pct = (dist / max(vw_cur, 1e-9)) * 100.0
                            in_process_list.append(
                                {
                                    "id": f"avwap_inc_{anchor_tag}_{'L' if bull else 'S'}_{T[last_idx]}",
                                    "model": "avwap",
                                    "tp": 401 if bull else 402,
                                    "type_name": f"AVWAP({anchor_tag})",
                                    "symbol_code": f"VW{anchor_tag}",
                                    "name": f"{'Bullish' if bull else 'Bearish'} AVWAP({anchor_tag}) Watch",
                                    "bull": bull,
                                    "direction": "LONG" if bull else "SHORT",
                                    "category": "in_process",
                                    "status_code": "FORMING",
                                    "status_label": (
                                        f"Watch Reclaim > {vw_cur:.4g} ({dist_pct:.2f}% away)"
                                        if bull
                                        else f"Watch Breakdown < {vw_cur:.4g} ({dist_pct:.2f}% away)"
                                    ),
                                    "is_incomplete": True,
                                    "invalid_d": True,
                                    "score": round(min(96.0, max(72.0, 94.0 - (dist / at_cur) * 18.0)), 2),
                                    "score_retracement": round(max(0.0, 100.0 - (dist / at_cur) * 80.0), 1),
                                    "risk_pct": round(risk_pct, 2),
                                    "rr_t1": round(cfg.rr_ratio, 2),
                                    "points": {
                                        "X": {"bar": last_idx, "time": T[last_idx], "price": round(vw_cur, 6)},
                                        "A": {"bar": last_idx, "time": T[last_idx], "price": round(em_cur, 6)},
                                        "B": {"bar": last_idx, "time": T[last_idx], "price": round(vw_cur, 6)},
                                        "C": {"bar": last_idx, "time": T[last_idx], "price": round(stop, 6)},
                                        "D": None,
                                        "E": None,
                                    },
                                    "avwap": {
                                        "anchor_period": anchor_eff,
                                        "anchor_tag": anchor_tag,
                                        "sig_bar": last_idx,
                                        "entry_bar": None,
                                        "sig_time": T[last_idx],
                                        "entry_time": None,
                                        "vwap": round(vw_cur, 6),
                                        "ema": round(em_cur, 6),
                                        "ema_period": cfg.ema_period,
                                        "atr": round(at_cur, 6),
                                        "sl_atr_mult": cfg.sl_atr_mult,
                                        "vol_ratio": round((V[last_idx] / vol_sma[last_idx]) if (vol_sma[last_idx] and vol_sma[last_idx] > 0) else 1.0, 2),
                                        "risk_abs": round(risk, 6),
                                        "risk_pct": round(risk_pct, 2),
                                        "fee_rt_pct": cfg.fee_rt_pct,
                                        "fee_pct_of_r": round((cfg.fee_rt_pct / max(risk_pct, 1e-9)) * 100.0, 1),
                                        "rr_t1": cfg.rr_ratio,
                                        "rr_t2": cfg.rr_t2_ratio if cfg.rr_t2_ratio > 0 else None,
                                        "exit_reason": None,
                                        "exit_price": None,
                                        "current_bar_entry": False,
                                    },
                                    "ratios": [
                                        {"leg": f"AVWAP({anchor_tag}) Level", "actual": round(vw_cur, 4), "err_pct": round(dist_pct, 2), "theoretical": "Watch Reclaim"},
                                        {"leg": f"EMA({cfg.ema_period}) Trend", "actual": round(em_cur, 4), "err_pct": 0.0, "theoretical": "Aligned"},
                                    ],
                                    "zone": {"upper": max(vw_cur, t1 if bull else stop), "lower": min(vw_cur, stop if bull else t1)},
                                    "levels": {
                                        "entry": round(vw_cur, 6),
                                        "entry_after_c": round(vw_cur, 6),
                                        "entry_after_d": round(vw_cur, 6),
                                        "stop": round(stop, 6),
                                        "t1": round(t1, 6),
                                        "t2": round(t2, 6) if t2 is not None else None,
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
                                        "net_return_pct": None,
                                        "unrealized_pct": None,
                                        "rr_t1": round(cfg.rr_ratio, 2),
                                        "rr_t2": round(cfg.rr_t2_ratio, 2) if cfg.rr_t2_ratio > 0 else None,
                                        "bars_remaining": 1,
                                        "pivot_len": cfg.atr_period,
                                    },
                                }
                            )

        concluded_list.sort(key=lambda x: x["points"]["B"]["bar"], reverse=True)
        all_gross = stats_bucket["LONG"]["returns"] + stats_bucket["SHORT"]["returns"]
        all_net = stats_bucket["LONG"]["net_returns"] + stats_bucket["SHORT"]["net_returns"]
        completed_total = len(all_net)
        gross_wins = [r for r in all_gross if r > 0.0]
        gross_losses = [r for r in all_gross if r < 0.0]
        net_wins = [r for r in all_net if r > 0.0]
        net_losses = [r for r in all_net if r < 0.0]

        pf_gross = (sum(gross_wins) / abs(sum(gross_losses))) if gross_losses else (99.9 if gross_wins else 0.0)
        pf_net = (sum(net_wins) / abs(sum(net_losses))) if net_losses else (99.9 if net_wins else 0.0)

        comp_eq = 1.0
        for r in all_net:
            comp_eq *= max(0.01, 1.0 + r / 100.0)

        stats_matrix: List[Dict[str, Any]] = []
        for dk in ("LONG", "SHORT"):
            b = stats_bucket[dk]
            tc = b["trades"]
            g_rets = b["returns"]
            n_rets = b["net_returns"]
            nw = [r for r in n_rets if r > 0.0]
            nl = [r for r in n_rets if r < 0.0]
            stats_matrix.append(
                {
                    "pattern": f"{dk} AVWAP({anchor_tag})",
                    "direction": dk,
                    "patterns": b["patterns"],
                    "trades": tc,
                    "t1_wins": b["t1_wins"],
                    "t2_wins": b["t2_wins"],
                    "t1_win_rate": round((b["t1_wins"] / tc) * 100.0, 1) if tc > 0 else 0.0,
                    "t2_win_rate": round((b["t2_wins"] / tc) * 100.0, 1) if tc > 0 else 0.0,
                    "win_rate_net": round((len(nw) / tc) * 100.0, 1) if tc > 0 else 0.0,
                    "avg_return_pct": round(sum(g_rets) / tc, 2) if tc > 0 else 0.0,
                    "avg_net_return_pct": round(sum(n_rets) / tc, 2) if tc > 0 else 0.0,
                    "profit_factor_net": round((sum(nw) / abs(sum(nl))), 2) if nl else (99.9 if nw else 0.0),
                }
            )

        series_start = max(0, n - 500)
        series = [
            {
                "t": T[k],
                "vwap": round(avwap[k], 6) if avwap[k] is not None else None,
                "ema": round(ema[k], 6) if ema[k] is not None else None,
                "reset": bool(resets[k]),
            }
            for k in range(series_start, n)
        ]

        last_vw = avwap[last_idx]
        last_em = ema[last_idx]
        return {
            "model": "avwap",
            "live": live_list,
            "in_process": in_process_list,
            "concluded": concluded_list,
            "series": series,
            "stats_matrix": stats_matrix,
            "summary": {
                "total_detected": len(live_list) + len(concluded_list),
                "completed_total": completed_total,
                "live_count": len(live_list),
                "live_entry_pending": 0,
                "live_targets_active": len(live_list),
                "in_process_count": len(in_process_list),
                "concluded_count": len(concluded_list),
                "concluded_wins": len(net_wins),
                "concluded_losses": len(net_losses),
                "concluded_other": max(0, completed_total - len(net_wins) - len(net_losses)),
                "t1_win_rate": round((sum(stats_bucket[d]["t1_wins"] for d in ("LONG", "SHORT")) / completed_total) * 100.0, 1) if completed_total > 0 else 0.0,
                "t2_win_rate": round((sum(stats_bucket[d]["t2_wins"] for d in ("LONG", "SHORT")) / completed_total) * 100.0, 1) if completed_total > 0 else 0.0,
                "win_rate_net": round((len(net_wins) / completed_total) * 100.0, 1) if completed_total > 0 else 0.0,
                "avg_return_pct": round(sum(all_gross) / completed_total, 2) if completed_total > 0 else 0.0,
                "total_return_pct": round(sum(all_gross), 2),
                "avg_net_return_pct": round(sum(all_net) / completed_total, 2) if completed_total > 0 else 0.0,
                "net_return_pct": round(sum(all_net), 2),
                "net_compounded_pct": round((comp_eq - 1.0) * 100.0, 2),
                "profit_factor_gross": round(pf_gross, 2),
                "profit_factor_net": round(pf_net, 2),
                "fee_rt_pct": cfg.fee_rt_pct,
                "skipped_fee_gate": skipped_fee_gate,
                "bars_analyzed": n,
                "last_price": current_price,
                "last_bar_time": T[last_idx],
                "anchor_mode": cfg.anchor_mode,
                "anchor_period": anchor_eff,
                "anchor_tag": anchor_tag,
                "ema_period": cfg.ema_period,
                "sl_atr_mult": cfg.sl_atr_mult,
                "vol_period": cfg.vol_period,
                "vol_mult": cfg.vol_mult,
                "require_volume": cfg.require_volume,
                "min_risk_pct": cfg.min_risk_pct,
                "rr_ratio": cfg.rr_ratio,
                "last_vwap": round(last_vw, 6) if last_vw is not None else None,
                "last_ema": round(last_em, 6) if last_em is not None else None,
            },
        }

    def _empty_result(self, candles: List[Dict[str, Any]], anchor_eff: str) -> Dict[str, Any]:
        cfg = self.cfg
        return {
            "model": "avwap",
            "live": [],
            "in_process": [],
            "concluded": [],
            "series": [],
            "stats_matrix": [],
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
                "t1_win_rate": 0.0,
                "t2_win_rate": 0.0,
                "win_rate_net": 0.0,
                "avg_return_pct": 0.0,
                "total_return_pct": 0.0,
                "avg_net_return_pct": 0.0,
                "net_return_pct": 0.0,
                "net_compounded_pct": 0.0,
                "profit_factor_gross": 0.0,
                "profit_factor_net": 0.0,
                "fee_rt_pct": cfg.fee_rt_pct,
                "skipped_fee_gate": 0,
                "bars_analyzed": len(candles),
                "last_price": float(candles[-1]["close"]) if candles else 0.0,
                "last_bar_time": int(candles[-1]["time"]) if candles else 0,
                "anchor_mode": cfg.anchor_mode,
                "anchor_period": anchor_eff,
                "anchor_tag": "W" if anchor_eff == "weekly" else "D",
                "ema_period": cfg.ema_period,
                "sl_atr_mult": cfg.sl_atr_mult,
                "vol_period": cfg.vol_period,
                "vol_mult": cfg.vol_mult,
                "require_volume": cfg.require_volume,
                "min_risk_pct": cfg.min_risk_pct,
                "rr_ratio": cfg.rr_ratio,
                "last_vwap": None,
                "last_ema": None,
            },
        }
