"""
Supertrend + EMA(200) + ADX(14) Trend-Following Engine & Screener.

Empirically validated #1 strategy (ST_EMA200_ADX) net of 0.138% RT Delta taker+GST+slip:
  - Causal Wilder ATR(atr_period) & Supertrend(atr_period, multiplier)
  - Macro regime filter: EMA(ema_period) (default 200)
  - Trend strength filter: Wilder ADX(adx_period) >= adx_min (default 20.0; 0 disables)
  - Fee-drag protection: reject signals where risk % < min_risk_pct (default 0.50%)

Signal & Execution (strictly causal, zero lookahead, single non-overlapping position):
  - Signal evaluated on CLOSED bar `i`; entry executed at next bar open `O[i+1]`.
  - LONG:  st_dir[i-1] == -1 and st_dir[i] == 1  AND C[i] > EMA[i] AND (adx_min <= 0 or ADX[i] >= adx_min)
  - SHORT: st_dir[i-1] == 1  and st_dir[i] == -1 AND C[i] < EMA[i] AND (adx_min <= 0 or ADX[i] >= adx_min)
  - Initial SL = st_val[i] (fallback entry -/+ 2.0 * ATR[i] if wrong side of entry).
  - Exit modes:
      * "trail" (default): strictly causal dynamic Supertrend trailing stop from prior closed bar `k-1`
                           plus opposite flip exit from `st_dir[k-1]` at `O[k]`.
      * "rr":              fixed T1/T2 R:R exits with worst-case SL-before-TP intrabar tie-break.
  - TIMED_OUT positions are marked-to-market honestly and included in Gross & Net stats.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class SupertrendConfig:
    atr_period: int = 10
    multiplier: float = 3.0
    ema_period: int = 200
    adx_period: int = 14
    adx_min: float = 20.0
    min_risk_pct: float = 0.50
    exit_mode: str = "trail"       # "trail" | "rr"
    rr_ratio: float = 2.0
    rr_t2_ratio: float = 3.5       # 0 disables T2
    bull_on: bool = True
    bear_on: bool = True
    inc_on: bool = True
    max_hold_bars: int = 96
    fee_rt_pct: float = 0.138      # Round-trip Delta taker + GST + slippage %
    use_lookback: bool = False
    lookback_bars: int = 500

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "SupertrendConfig":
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
        cfg.atr_period = max(3, min(50, cfg.atr_period))
        cfg.multiplier = max(1.0, min(10.0, cfg.multiplier))
        cfg.ema_period = max(20, min(400, cfg.ema_period))
        cfg.adx_period = max(5, min(50, cfg.adx_period))
        cfg.adx_min = max(0.0, min(60.0, cfg.adx_min))
        cfg.min_risk_pct = max(0.0, min(5.0, cfg.min_risk_pct))
        em = str(cfg.exit_mode or "trail").strip().lower()
        cfg.exit_mode = "rr" if em == "rr" else "trail"
        cfg.rr_ratio = max(0.5, min(20.0, cfg.rr_ratio))
        if cfg.rr_t2_ratio > 0:
            cfg.rr_t2_ratio = max(cfg.rr_ratio + 0.1, min(30.0, cfg.rr_t2_ratio))
        else:
            cfg.rr_t2_ratio = 0.0
        cfg.max_hold_bars = max(12, min(500, cfg.max_hold_bars))
        cfg.fee_rt_pct = max(0.0, min(2.0, cfg.fee_rt_pct))
        cfg.lookback_bars = max(20, min(5000, cfg.lookback_bars))
        return cfg


def compute_wilder_atr(
    H: List[float], L: List[float], C: List[float], period: int
) -> List[Optional[float]]:
    n = len(C)
    atr: List[Optional[float]] = [None] * n
    if n < period or period < 1:
        return atr
    tr = [0.0] * n
    tr[0] = H[0] - L[0]
    for i in range(1, n):
        tr[i] = max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))
    seed = sum(tr[:period]) / float(period)
    atr[period - 1] = seed
    prev = seed
    p_m1 = float(period - 1)
    p_f = float(period)
    for i in range(period, n):
        cur = (prev * p_m1 + tr[i]) / p_f
        atr[i] = cur
        prev = cur
    return atr


def compute_supertrend(
    H: List[float],
    L: List[float],
    C: List[float],
    atr_period: int,
    multiplier: float,
) -> Tuple[List[Optional[float]], List[Optional[int]], List[Optional[float]]]:
    n = len(C)
    atr = compute_wilder_atr(H, L, C, atr_period)
    st_val: List[Optional[float]] = [None] * n
    st_dir: List[Optional[int]] = [None] * n
    if n < atr_period:
        return st_val, st_dir, atr

    prev_fu = 0.0
    prev_fl = 0.0
    prev_dir = 1
    initialized = False

    for i in range(atr_period - 1, n):
        a = atr[i]
        if a is None:
            continue
        hl2 = (H[i] + L[i]) * 0.5
        basic_upper = hl2 + multiplier * a
        basic_lower = hl2 - multiplier * a

        if not initialized:
            final_upper = basic_upper
            final_lower = basic_lower
            cur_dir = 1 if C[i] >= hl2 else -1
            initialized = True
        else:
            if basic_upper < prev_fu or C[i - 1] > prev_fu:
                final_upper = basic_upper
            else:
                final_upper = prev_fu

            if basic_lower > prev_fl or C[i - 1] < prev_fl:
                final_lower = basic_lower
            else:
                final_lower = prev_fl

            if prev_dir == -1 and C[i] > final_upper:
                cur_dir = 1
            elif prev_dir == 1 and C[i] < final_lower:
                cur_dir = -1
            else:
                cur_dir = prev_dir

        st_dir[i] = cur_dir
        st_val[i] = final_lower if cur_dir == 1 else final_upper
        prev_fu = final_upper
        prev_fl = final_lower
        prev_dir = cur_dir

    return st_val, st_dir, atr


def compute_ema(values: List[float], period: int) -> List[Optional[float]]:
    n = len(values)
    ema: List[Optional[float]] = [None] * n
    if n < period or period < 1:
        return ema
    seed = sum(values[:period]) / float(period)
    ema[period - 1] = seed
    k = 2.0 / float(period + 1)
    one_m_k = 1.0 - k
    prev = seed
    for i in range(period, n):
        cur = values[i] * k + prev * one_m_k
        ema[i] = cur
        prev = cur
    return ema


def compute_wilder_adx(
    H: List[float], L: List[float], C: List[float], period: int
) -> List[Optional[float]]:
    n = len(C)
    adx: List[Optional[float]] = [None] * n
    if n < (period * 2) or period < 2:
        return adx

    tr = [0.0] * n
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    for i in range(1, n):
        up_move = H[i] - H[i - 1]
        down_move = L[i - 1] - L[i]
        plus_dm[i] = up_move if (up_move > down_move and up_move > 0.0) else 0.0
        minus_dm[i] = down_move if (down_move > up_move and down_move > 0.0) else 0.0
        tr[i] = max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))

    tr_s = sum(tr[1 : period + 1])
    pdm_s = sum(plus_dm[1 : period + 1])
    mdm_s = sum(minus_dm[1 : period + 1])

    dx_vals: List[float] = []
    dx_indices: List[int] = []

    def _dx(ts: float, ps: float, ms: float) -> float:
        if ts <= 1e-12:
            return 0.0
        pdi = 100.0 * (ps / ts)
        mdi = 100.0 * (ms / ts)
        denom = pdi + mdi
        if denom <= 1e-12:
            return 0.0
        return 100.0 * abs(pdi - mdi) / denom

    dx_vals.append(_dx(tr_s, pdm_s, mdm_s))
    dx_indices.append(period)

    p_f = float(period)
    for i in range(period + 1, n):
        tr_s = tr_s - (tr_s / p_f) + tr[i]
        pdm_s = pdm_s - (pdm_s / p_f) + plus_dm[i]
        mdm_s = mdm_s - (mdm_s / p_f) + minus_dm[i]
        dx_vals.append(_dx(tr_s, pdm_s, mdm_s))
        dx_indices.append(i)

    if len(dx_vals) < period:
        return adx

    seed_adx = sum(dx_vals[:period]) / p_f
    first_idx = dx_indices[period - 1]
    adx[first_idx] = seed_adx
    prev_adx = seed_adx
    p_m1 = float(period - 1)
    for j in range(period, len(dx_vals)):
        cur_adx = (prev_adx * p_m1 + dx_vals[j]) / p_f
        adx[dx_indices[j]] = cur_adx
        prev_adx = cur_adx

    return adx


def _profit_factor(returns: List[float]) -> Optional[float]:
    if not returns:
        return None
    gross_win = sum(r for r in returns if r > 0.0)
    gross_loss = sum(-r for r in returns if r < 0.0)
    if gross_loss <= 1e-12:
        return 99.0 if gross_win > 0.0 else 0.0
    return round(gross_win / gross_loss, 2)


def _net_return_pct(gross_ret_pct: float, fee_rt_pct: float) -> float:
    return ((1.0 + gross_ret_pct / 100.0) * (1.0 - fee_rt_pct / 100.0) - 1.0) * 100.0


def _compounded_pct(returns: List[float]) -> Optional[float]:
    if not returns:
        return None
    eq = 1.0
    for r in returns:
        eq *= max(0.0, 1.0 + r / 100.0)
    return round((eq - 1.0) * 100.0, 2)


class SupertrendScanner:
    def __init__(self, cfg: Optional[SupertrendConfig] = None):
        self.cfg = cfg or SupertrendConfig()

    def scan(self, candles: List[Dict[str, Any]]) -> Dict[str, Any]:
        n = len(candles)
        cfg = self.cfg
        warmup_min = max(cfg.ema_period, cfg.atr_period, cfg.adx_period) + 5
        if n < warmup_min:
            return self._empty_result(candles)

        O = [float(c["open"]) for c in candles]
        H = [float(c["high"]) for c in candles]
        L = [float(c["low"]) for c in candles]
        C = [float(c["close"]) for c in candles]
        T = [int(c["time"]) for c in candles]
        last_idx = n - 1
        current_price = C[-1]

        st_val, st_dir, atr = compute_supertrend(H, L, C, cfg.atr_period, cfg.multiplier)
        ema = compute_ema(C, cfg.ema_period)
        adx = compute_wilder_adx(H, L, C, cfg.adx_period)

        # Compact chart overlay series (last 500 bars)
        series_start = max(0, n - 500)
        series: List[Dict[str, Any]] = []
        for k in range(series_start, n):
            series.append(
                {
                    "t": T[k],
                    "st": round(st_val[k], 6) if st_val[k] is not None else None,
                    "dir": st_dir[k],
                    "ema": round(ema[k], 6) if ema[k] is not None else None,
                    "adx": round(adx[k], 2) if adx[k] is not None else None,
                }
            )

        start_i = max(cfg.ema_period - 1, cfg.atr_period, 1)
        if cfg.adx_min > 0:
            start_i = max(start_i, cfg.adx_period * 2 - 1)
        if cfg.use_lookback:
            start_i = max(start_i, n - cfg.lookback_bars)

        live_list: List[Dict[str, Any]] = []
        in_process_list: List[Dict[str, Any]] = []
        concluded_list: List[Dict[str, Any]] = []
        skipped_fee_gate = 0
        mult_tag = int(round(cfg.multiplier * 10.0))

        stats_bucket: Dict[str, Dict[str, Any]] = {
            "LONG": {
                "patterns": 0,
                "trades": 0,
                "t1_wins": 0,
                "t2_wins": 0,
                "net_wins": 0,
                "returns": [],
                "net_returns": [],
            },
            "SHORT": {
                "patterns": 0,
                "trades": 0,
                "t1_wins": 0,
                "t2_wins": 0,
                "net_wins": 0,
                "returns": [],
                "net_returns": [],
            },
        }

        def evaluate_signal(bull: bool, sig_bar: int) -> Optional[Dict[str, Any]]:
            nonlocal skipped_fee_gate
            entry_bar = sig_bar + 1
            if entry_bar > last_idx:
                return None

            entry = O[entry_bar]
            if entry <= 0.0:
                return None

            raw_st = st_val[sig_bar]
            cur_atr = atr[sig_bar]
            cur_ema = ema[sig_bar]
            cur_adx = adx[sig_bar]
            if raw_st is None or cur_atr is None or cur_ema is None:
                return None

            init_stop = raw_st
            if bull and init_stop >= entry:
                init_stop = entry - 2.0 * cur_atr
            elif (not bull) and init_stop <= entry:
                init_stop = entry + 2.0 * cur_atr

            risk = (entry - init_stop) if bull else (init_stop - entry)
            if risk <= 0.0:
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

            stop = init_stop
            trail_points: List[Dict[str, Any]] = [
                {"bar": entry_bar, "time": T[entry_bar], "stop": round(stop, 6)}
            ]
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

            if cfg.exit_mode == "trail":
                for k in range(entry_bar, end_eval + 1):
                    if k > entry_bar:
                        prev_dir = st_dir[k - 1]
                        if (bull and prev_dir == -1) or ((not bull) and prev_dir == 1):
                            exit_bar = k
                            exit_price = O[k]
                            exit_reason = "FLIP_EXIT"
                            break
                        prev_st = st_val[k - 1]
                        if prev_st is not None:
                            new_stop = max(stop, prev_st) if bull else min(stop, prev_st)
                            if new_stop != stop:
                                stop = new_stop
                            trail_points.append(
                                {"bar": k, "time": T[k], "stop": round(stop, 6)}
                            )

                    sl_touched = (L[k] <= stop) if bull else (H[k] >= stop)
                    if sl_touched:
                        if k > entry_bar:
                            fill = min(O[k], stop) if bull else max(O[k], stop)
                        else:
                            fill = stop
                        exit_bar = k
                        exit_price = fill
                        moved = (stop > init_stop + 1e-12) if bull else (stop < init_stop - 1e-12)
                        exit_reason = "TRAIL_SL" if moved else "STOP_LOSS"
                        stop_hit = True
                        stop_bar = k
                        break

                    if not t1_hit:
                        t1_touched = (H[k] >= t1) if bull else (L[k] <= t1)
                        if t1_touched:
                            t1_hit = True
                            t1_bar = k
                    if t1_hit and (t2 is not None) and (not t2_hit):
                        t2_touched = (H[k] >= t2) if bull else (L[k] <= t2)
                        if t2_touched:
                            t2_hit = True
                            t2_bar = k
            else:
                # Fixed R:R mode with worst-case SL-before-TP intrabar tie-break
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
                        stop_hit = True
                        stop_bar = k
                        break

            active_window = last_idx <= (entry_bar + cfg.max_hold_bars)
            bars_left = max(0, (entry_bar + cfg.max_hold_bars) - last_idx)

            gross_ret_pct: Optional[float] = None
            net_ret_pct: Optional[float] = None
            unrealized_pct: Optional[float] = None
            unrealized_net_pct: Optional[float] = None

            if exit_bar is not None and exit_price is not None:
                category = "concluded"
                if bull:
                    gross_ret_pct = ((exit_price / entry) - 1.0) * 100.0
                else:
                    gross_ret_pct = ((entry - exit_price) / entry) * 100.0
                net_ret_pct = _net_return_pct(gross_ret_pct, cfg.fee_rt_pct)

                if exit_reason == "TARGET_2":
                    status_code = "SUCCESS_T2"
                    status_label = "Success - T1 & T2"
                elif exit_reason == "TARGET_1":
                    status_code = "SUCCESS_T1"
                    status_label = "Success - Target 1"
                elif exit_reason in ("TRAIL_SL", "FLIP_EXIT"):
                    if net_ret_pct > 0.0:
                        if t2_hit:
                            status_code = "SUCCESS_T2"
                            status_label = "Trail Win (Past T2)"
                        elif t1_hit:
                            status_code = "SUCCESS_T1"
                            status_label = "Trail Win (Past T1)"
                        else:
                            status_code = "SUCCESS_TRAIL"
                            status_label = "Trail Win" if exit_reason == "TRAIL_SL" else "Flip Exit Win"
                    else:
                        status_code = "FAILED"
                        status_label = "Trail Stop Loss" if exit_reason == "TRAIL_SL" else "Flip Exit Loss"
                else:
                    status_code = "FAILED"
                    status_label = "Failed (Stop Hit)"
            elif active_window:
                category = "live"
                if t1_hit:
                    status_code = "LIVE_T1_HIT"
                    status_label = "Live - T1 Hit (Trailing)" if cfg.exit_mode == "trail" else "Live - T1 Hit (T2 Pending)"
                else:
                    status_code = "LIVE_TARGETS_PENDING"
                    status_label = "Live - ST Trail Active" if cfg.exit_mode == "trail" else "Live - ST Trend Active"
                if bull:
                    unrealized_pct = ((current_price / entry) - 1.0) * 100.0
                else:
                    unrealized_pct = ((entry - current_price) / entry) * 100.0
                unrealized_net_pct = _net_return_pct(unrealized_pct, cfg.fee_rt_pct)
            else:
                # Timed-out trade: mark-to-market honestly and include in stats!
                category = "concluded"
                exit_bar = end_eval
                exit_price = C[end_eval]
                exit_reason = "TIMED_OUT"
                if bull:
                    gross_ret_pct = ((exit_price / entry) - 1.0) * 100.0
                else:
                    gross_ret_pct = ((entry - exit_price) / entry) * 100.0
                net_ret_pct = _net_return_pct(gross_ret_pct, cfg.fee_rt_pct)
                status_code = "TIMED_OUT"
                status_label = "Timed Out (MTM)"

            dir_key = "LONG" if bull else "SHORT"
            stats_bucket[dir_key]["patterns"] += 1
            if category == "concluded" and gross_ret_pct is not None and net_ret_pct is not None:
                stats_bucket[dir_key]["trades"] += 1
                stats_bucket[dir_key]["returns"].append(gross_ret_pct)
                stats_bucket[dir_key]["net_returns"].append(net_ret_pct)
                if net_ret_pct > 0.0:
                    stats_bucket[dir_key]["net_wins"] += 1
                if t1_hit or (cfg.exit_mode == "trail" and gross_ret_pct > 0.0):
                    stats_bucket[dir_key]["t1_wins"] += 1
                if t2_hit:
                    stats_bucket[dir_key]["t2_wins"] += 1

            adx_val = round(cur_adx, 2) if cur_adx is not None else None
            adx_bonus = min(10.0, max(0.0, ((cur_adx or 0.0) - 15.0) * 0.4))
            ema_gap_pct = abs(C[sig_bar] - cur_ema) / max(cur_ema, 1e-9) * 100.0
            score = round(min(99.5, max(72.0, 82.0 + adx_bonus + min(4.0, ema_gap_pct * 0.8) + (3.0 if entry_bar == last_idx else 0.0))), 2)

            pid = f"st_{cfg.atr_period}_{mult_tag}_{'L' if bull else 'S'}_{T[sig_bar]}_{T[entry_bar]}"
            return {
                "id": pid,
                "model": "supertrend",
                "tp": 301 if bull else 302,
                "type_name": f"ST({cfg.atr_period},{cfg.multiplier:g})+EMA{cfg.ema_period}",
                "symbol_code": "ST-L" if bull else "ST-S",
                "name": f"{'Bullish' if bull else 'Bearish'} ST+EMA{cfg.ema_period} Flip",
                "bull": bull,
                "direction": dir_key,
                "category": category,
                "status_code": status_code,
                "status_label": status_label,
                "is_incomplete": False,
                "invalid_d": False,
                "score": score,
                "score_retracement": round(adx_val or 0.0, 1),
                "risk_pct": round(risk_pct, 2),
                "fee_pct_of_r": round(fee_pct_of_r, 1),
                "rr_t1": round(cfg.rr_ratio, 2),
                "adx": adx_val,
                "ema": round(cur_ema, 6),
                "st_val": round(raw_st, 6),
                "net_return_pct": None if net_ret_pct is None else round(net_ret_pct, 2),
                "points": {
                    "X": {"bar": sig_bar, "time": T[sig_bar], "price": C[sig_bar]},
                    "A": {"bar": sig_bar, "time": T[sig_bar], "price": raw_st},
                    "B": {"bar": entry_bar, "time": T[entry_bar], "price": entry},
                    "C": {"bar": sig_bar, "time": T[sig_bar], "price": cur_ema},
                    "D": {"bar": entry_bar, "time": T[entry_bar], "price": C[entry_bar]},
                    "E": {"bar": entry_bar, "time": T[entry_bar], "price": entry},
                },
                "supertrend": {
                    "atr_period": cfg.atr_period,
                    "multiplier": cfg.multiplier,
                    "ema_period": cfg.ema_period,
                    "adx_period": cfg.adx_period,
                    "adx_min": cfg.adx_min,
                    "exit_mode": cfg.exit_mode,
                    "sig_bar": sig_bar,
                    "entry_bar": entry_bar,
                    "sig_time": T[sig_bar],
                    "entry_time": T[entry_bar],
                    "st_val": round(raw_st, 6),
                    "active_stop": round(stop, 6),
                    "ema": round(cur_ema, 6),
                    "adx": adx_val,
                    "atr": round(cur_atr, 6),
                    "risk_abs": round(risk, 6),
                    "risk_pct": round(risk_pct, 2),
                    "fee_rt_pct": cfg.fee_rt_pct,
                    "fee_pct_of_r": round(fee_pct_of_r, 1),
                    "rr_t1": cfg.rr_ratio,
                    "rr_t2": cfg.rr_t2_ratio if cfg.rr_t2_ratio > 0 else None,
                    "exit_reason": exit_reason,
                    "exit_price": None if exit_price is None else round(exit_price, 6),
                    "current_bar_entry": entry_bar == last_idx,
                    "trail_points": trail_points[-120:],
                },
                "ratios": [
                    {"leg": f"Supertrend ({cfg.atr_period},{cfg.multiplier:g})", "actual": round(raw_st, 4), "err_pct": round(risk_pct, 2), "theoretical": "Initial Stop"},
                    {"leg": f"EMA({cfg.ema_period}) Trend", "actual": round(cur_ema, 4), "err_pct": round(ema_gap_pct, 2), "theoretical": "Close > EMA" if bull else "Close < EMA"},
                    {"leg": f"ADX({cfg.adx_period})", "actual": round(adx_val or 0.0, 2), "err_pct": 0.0, "theoretical": f">= {cfg.adx_min:g}" if cfg.adx_min > 0 else "Filter Off"},
                    {"leg": "Fee Drag (% of R)", "actual": round(fee_pct_of_r, 1), "err_pct": round(cfg.fee_rt_pct, 3), "theoretical": f"Min SL {cfg.min_risk_pct:g}%"},
                ],
                "zone": {"upper": max(entry, init_stop), "lower": min(entry, init_stop)},
                "levels": {
                    "entry": entry,
                    "entry_after_c": entry,
                    "entry_after_d": entry,
                    "stop": stop if category == "live" else init_stop,
                    "init_stop": init_stop,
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
                    "exit_reason": exit_reason,
                    "return_pct": None if gross_ret_pct is None else round(gross_ret_pct, 2),
                    "net_return_pct": None if net_ret_pct is None else round(net_ret_pct, 2),
                    "unrealized_pct": None if unrealized_pct is None else round(unrealized_pct, 2),
                    "unrealized_net_pct": None if unrealized_net_pct is None else round(unrealized_net_pct, 2),
                    "rr_t1": round(cfg.rr_ratio, 2),
                    "rr_t2": round(cfg.rr_t2_ratio, 2) if cfg.rr_t2_ratio > 0 else None,
                    "bars_remaining": bars_left,
                    "pivot_len": cfg.atr_period,
                },
            }

        # Non-overlapping causal sequential scan (signal on closed bar i, entry on O[i+1])
        i = start_i
        while i < last_idx:
            d_prev = st_dir[i - 1]
            d_cur = st_dir[i]
            e_cur = ema[i]
            a_cur = adx[i]
            if d_prev is None or d_cur is None or e_cur is None:
                i += 1
                continue
            if cfg.adx_min > 0 and (a_cur is None or a_cur < cfg.adx_min):
                i += 1
                continue

            long_sig = cfg.bull_on and d_prev == -1 and d_cur == 1 and C[i] > e_cur
            short_sig = cfg.bear_on and d_prev == 1 and d_cur == -1 and C[i] < e_cur
            if not (long_sig or short_sig):
                i += 1
                continue

            item = evaluate_signal(long_sig, i)
            if item is None:
                i += 1
                continue

            if item["category"] == "live":
                live_list.append(item)
                break
            concluded_list.append(item)
            ex_bar = item["execution"].get("exit_bar")
            i = max(i + 1, (ex_bar + 1) if ex_bar is not None else (i + 1))

        # Forming / In-Process watch setup when price approaches a Supertrend flip aligned with EMA
        if cfg.inc_on and not live_list:
            d_last = st_dir[last_idx]
            st_last = st_val[last_idx]
            ema_last = ema[last_idx]
            atr_last = atr[last_idx]
            adx_last = adx[last_idx]
            if d_last is not None and st_last is not None and ema_last is not None and atr_last is not None and atr_last > 0:
                watch_bull: Optional[bool] = None
                dist_abs = 0.0
                if cfg.bull_on and d_last == -1 and C[last_idx] > ema_last:
                    d_up = st_last - C[last_idx]
                    if 0.0 <= d_up <= 1.5 * atr_last:
                        watch_bull = True
                        dist_abs = d_up
                elif cfg.bear_on and d_last == 1 and C[last_idx] < ema_last:
                    d_dn = C[last_idx] - st_last
                    if 0.0 <= d_dn <= 1.5 * atr_last:
                        watch_bull = False
                        dist_abs = d_dn

                if watch_bull is not None:
                    entry = st_last
                    stop = (entry - 2.0 * atr_last) if watch_bull else (entry + 2.0 * atr_last)
                    risk = abs(entry - stop)
                    risk_pct = (risk / max(entry, 1e-9)) * 100.0
                    dist_pct = (dist_abs / max(current_price, 1e-9)) * 100.0
                    fee_pct_of_r = (cfg.fee_rt_pct / risk_pct) * 100.0 if risk_pct > 0.0 else 0.0
                    t1 = (entry + risk * cfg.rr_ratio) if watch_bull else (entry - risk * cfg.rr_ratio)
                    t2 = ((entry + risk * cfg.rr_t2_ratio) if watch_bull else (entry - risk * cfg.rr_t2_ratio)) if cfg.rr_t2_ratio > 0 else None
                    adx_ok = (cfg.adx_min <= 0) or (adx_last is not None and adx_last >= cfg.adx_min)
                    prox_score = round(min(97.0, max(70.0, 92.0 - dist_pct * 10.0 + (4.0 if adx_ok else -6.0))), 2)
                    adx_val = round(adx_last, 2) if adx_last is not None else None
                    adx_txt = f"ADX {adx_val:.1f}" if adx_val is not None else "ADX --"

                    in_process_list.append(
                        {
                            "id": f"st_inc_{cfg.atr_period}_{mult_tag}_{'L' if watch_bull else 'S'}_{T[last_idx]}",
                            "model": "supertrend",
                            "tp": 301 if watch_bull else 302,
                            "type_name": f"ST({cfg.atr_period},{cfg.multiplier:g})+EMA{cfg.ema_period}",
                            "symbol_code": "ST-L" if watch_bull else "ST-S",
                            "name": f"{'Bullish' if watch_bull else 'Bearish'} ST Flip Watch",
                            "bull": watch_bull,
                            "direction": "LONG" if watch_bull else "SHORT",
                            "category": "in_process",
                            "status_code": "FORMING",
                            "status_label": (
                                f"Watch Flip > {st_last:.4g} ({dist_pct:.2f}% · {adx_txt})"
                                if watch_bull
                                else f"Watch Flip < {st_last:.4g} ({dist_pct:.2f}% · {adx_txt})"
                            ),
                            "is_incomplete": True,
                            "invalid_d": True,
                            "score": prox_score,
                            "score_retracement": round(adx_val or 0.0, 1),
                            "risk_pct": round(risk_pct, 2),
                            "fee_pct_of_r": round(fee_pct_of_r, 1),
                            "rr_t1": round(cfg.rr_ratio, 2),
                            "adx": adx_val,
                            "ema": round(ema_last, 6),
                            "st_val": round(st_last, 6),
                            "net_return_pct": None,
                            "points": {
                                "X": {"bar": last_idx, "time": T[last_idx], "price": C[last_idx]},
                                "A": {"bar": last_idx, "time": T[last_idx], "price": st_last},
                                "B": {"bar": last_idx, "time": T[last_idx], "price": entry},
                                "C": {"bar": last_idx, "time": T[last_idx], "price": ema_last},
                                "D": None,
                                "E": None,
                            },
                            "supertrend": {
                                "atr_period": cfg.atr_period,
                                "multiplier": cfg.multiplier,
                                "ema_period": cfg.ema_period,
                                "adx_period": cfg.adx_period,
                                "adx_min": cfg.adx_min,
                                "exit_mode": cfg.exit_mode,
                                "sig_bar": last_idx,
                                "entry_bar": last_idx,
                                "sig_time": T[last_idx],
                                "entry_time": T[last_idx],
                                "st_val": round(st_last, 6),
                                "active_stop": round(stop, 6),
                                "ema": round(ema_last, 6),
                                "adx": adx_val,
                                "atr": round(atr_last, 6),
                                "dist_pct": round(dist_pct, 3),
                                "risk_abs": round(risk, 6),
                                "risk_pct": round(risk_pct, 2),
                                "fee_rt_pct": cfg.fee_rt_pct,
                                "fee_pct_of_r": round(fee_pct_of_r, 1),
                                "rr_t1": cfg.rr_ratio,
                                "rr_t2": cfg.rr_t2_ratio if cfg.rr_t2_ratio > 0 else None,
                                "current_bar_entry": False,
                                "trail_points": [],
                            },
                            "ratios": [
                                {"leg": f"Flip Trigger (ST)", "actual": round(st_last, 4), "err_pct": round(dist_pct, 2), "theoretical": f"<= 1.5 ATR ({atr_last:.4g})"},
                                {"leg": f"EMA({cfg.ema_period}) Trend", "actual": round(ema_last, 4), "err_pct": 0.0, "theoretical": "Aligned Bull" if watch_bull else "Aligned Bear"},
                                {"leg": f"ADX({cfg.adx_period})", "actual": round(adx_val or 0.0, 2), "err_pct": 0.0, "theoretical": f">= {cfg.adx_min:g}" if cfg.adx_min > 0 else "Filter Off"},
                            ],
                            "zone": {"upper": max(current_price, st_last), "lower": min(current_price, st_last)},
                            "levels": {
                                "entry": entry,
                                "entry_after_c": entry,
                                "entry_after_d": entry,
                                "stop": stop,
                                "init_stop": stop,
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
                                "exit_bar": None,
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

        live_list.sort(key=lambda x: x["supertrend"]["entry_bar"], reverse=True)
        concluded_list.sort(key=lambda x: x["supertrend"]["entry_bar"], reverse=True)

        rows: List[Dict[str, Any]] = []
        all_patterns = 0
        all_trades = 0
        all_t1_wins = 0
        all_t2_wins = 0
        all_net_wins = 0
        all_returns: List[float] = []
        all_net_returns: List[float] = []

        mode_lbl = "Trail" if cfg.exit_mode == "trail" else f"1:{cfg.rr_ratio:g}R"
        for dir_key, sym_code, label in [
            ("LONG", "ST-L", f"ST({cfg.atr_period},{cfg.multiplier:g})+EMA{cfg.ema_period} Long ({mode_lbl})"),
            ("SHORT", "ST-S", f"ST({cfg.atr_period},{cfg.multiplier:g})+EMA{cfg.ema_period} Short ({mode_lbl})"),
        ]:
            b = stats_bucket[dir_key]
            tr = b["trades"]
            all_patterns += b["patterns"]
            all_trades += tr
            all_t1_wins += b["t1_wins"]
            all_t2_wins += b["t2_wins"]
            all_net_wins += b["net_wins"]
            all_returns.extend(b["returns"])
            all_net_returns.extend(b["net_returns"])
            rows.append(
                {
                    "tp": 301 if dir_key == "LONG" else 302,
                    "symbol": sym_code,
                    "name": label,
                    "patterns": b["patterns"],
                    "trades": tr,
                    "t1_success_pct": round((b["t1_wins"] / tr) * 100.0, 2) if tr > 0 else None,
                    "t2_success_pct": round((b["t2_wins"] / tr) * 100.0, 2) if tr > 0 else None,
                    "win_rate_net": round((b["net_wins"] / tr) * 100.0, 2) if tr > 0 else None,
                    "avg_return_pct": round(sum(b["returns"]) / len(b["returns"]), 2) if b["returns"] else None,
                    "total_return_pct": round(sum(b["returns"]), 2) if b["returns"] else None,
                    "avg_net_return_pct": round(sum(b["net_returns"]) / len(b["net_returns"]), 2) if b["net_returns"] else None,
                    "net_return_pct": round(sum(b["net_returns"]), 2) if b["net_returns"] else None,
                    "net_compounded_pct": _compounded_pct(b["net_returns"]),
                    "profit_factor_gross": _profit_factor(b["returns"]),
                    "profit_factor_net": _profit_factor(b["net_returns"]),
                }
            )

        pf_gross = _profit_factor(all_returns)
        pf_net = _profit_factor(all_net_returns)
        tot_row = {
            "symbol": "TOTAL",
            "name": "Total",
            "patterns": all_patterns,
            "trades": all_trades,
            "t1_success_pct": round((all_t1_wins / all_trades) * 100.0, 2) if all_trades > 0 else None,
            "t2_success_pct": round((all_t2_wins / all_trades) * 100.0, 2) if all_trades > 0 else None,
            "win_rate_net": round((all_net_wins / all_trades) * 100.0, 2) if all_trades > 0 else None,
            "avg_return_pct": round(sum(all_returns) / len(all_returns), 2) if all_returns else None,
            "total_return_pct": round(sum(all_returns), 2) if all_returns else None,
            "avg_net_return_pct": round(sum(all_net_returns) / len(all_net_returns), 2) if all_net_returns else None,
            "net_return_pct": round(sum(all_net_returns), 2) if all_net_returns else None,
            "net_compounded_pct": _compounded_pct(all_net_returns),
            "profit_factor_gross": pf_gross,
            "profit_factor_net": pf_net,
        }

        concluded_wins = sum(1 for x in concluded_list if x["status_code"] in ("SUCCESS_T1", "SUCCESS_T2", "SUCCESS_TRAIL"))
        concluded_losses = sum(1 for x in concluded_list if x["status_code"] == "FAILED")

        return {
            "model": "supertrend",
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
                "win_rate_net": tot_row["win_rate_net"],
                "avg_return_pct": tot_row["avg_return_pct"],
                "total_return_pct": tot_row["total_return_pct"],
                "avg_net_return_pct": tot_row["avg_net_return_pct"],
                "net_return_pct": tot_row["net_return_pct"],
                "net_compounded_pct": tot_row["net_compounded_pct"],
                "profit_factor_gross": pf_gross,
                "profit_factor_net": pf_net,
                "fee_rt_pct": cfg.fee_rt_pct,
                "skipped_fee_gate": skipped_fee_gate,
                "bars_analyzed": n,
                "last_price": current_price,
                "last_bar_time": T[-1],
                "rr_ratio": cfg.rr_ratio,
                "atr_period": cfg.atr_period,
                "multiplier": cfg.multiplier,
                "ema_period": cfg.ema_period,
                "adx_period": cfg.adx_period,
                "adx_min": cfg.adx_min,
                "min_risk_pct": cfg.min_risk_pct,
                "exit_mode": cfg.exit_mode,
                "last_adx": round(adx[last_idx], 2) if adx[last_idx] is not None else None,
                "last_ema": round(ema[last_idx], 6) if ema[last_idx] is not None else None,
                "last_st_val": round(st_val[last_idx], 6) if st_val[last_idx] is not None else None,
                "last_st_dir": st_dir[last_idx],
            },
            "series": series,
            "live": live_list,
            "in_process": in_process_list,
            "concluded": concluded_list,
            "stats_matrix": {
                "rows": rows,
                "total": tot_row,
            },
        }

    def _empty_result(self, candles: List[Dict[str, Any]]) -> Dict[str, Any]:
        cfg = self.cfg
        return {
            "model": "supertrend",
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
                "win_rate_net": None,
                "avg_return_pct": None,
                "total_return_pct": None,
                "avg_net_return_pct": None,
                "net_return_pct": None,
                "net_compounded_pct": None,
                "profit_factor_gross": None,
                "profit_factor_net": None,
                "fee_rt_pct": cfg.fee_rt_pct,
                "skipped_fee_gate": 0,
                "bars_analyzed": len(candles),
                "last_price": float(candles[-1]["close"]) if candles else None,
                "last_bar_time": int(candles[-1]["time"]) if candles else None,
                "rr_ratio": cfg.rr_ratio,
                "atr_period": cfg.atr_period,
                "multiplier": cfg.multiplier,
                "ema_period": cfg.ema_period,
                "adx_period": cfg.adx_period,
                "adx_min": cfg.adx_min,
                "min_risk_pct": cfg.min_risk_pct,
                "exit_mode": cfg.exit_mode,
                "last_adx": None,
                "last_ema": None,
                "last_st_val": None,
                "last_st_dir": None,
            },
            "series": [],
            "live": [],
            "in_process": [],
            "concluded": [],
            "stats_matrix": {
                "rows": [
                    {"tp": 301, "symbol": "ST-L", "name": f"ST({cfg.atr_period},{cfg.multiplier:g})+EMA{cfg.ema_period} Long", "patterns": 0, "trades": 0, "t1_success_pct": None, "t2_success_pct": None, "win_rate_net": None, "avg_return_pct": None, "total_return_pct": None, "avg_net_return_pct": None, "net_return_pct": None, "net_compounded_pct": None, "profit_factor_gross": None, "profit_factor_net": None},
                    {"tp": 302, "symbol": "ST-S", "name": f"ST({cfg.atr_period},{cfg.multiplier:g})+EMA{cfg.ema_period} Short", "patterns": 0, "trades": 0, "t1_success_pct": None, "t2_success_pct": None, "win_rate_net": None, "avg_return_pct": None, "total_return_pct": None, "avg_net_return_pct": None, "net_return_pct": None, "net_compounded_pct": None, "profit_factor_gross": None, "profit_factor_net": None},
                ],
                "total": {"symbol": "TOTAL", "name": "Total", "patterns": 0, "trades": 0, "t1_success_pct": None, "t2_success_pct": None, "win_rate_net": None, "avg_return_pct": None, "total_return_pct": None, "avg_net_return_pct": None, "net_return_pct": None, "net_compounded_pct": None, "profit_factor_gross": None, "profit_factor_net": None},
            },
        }
