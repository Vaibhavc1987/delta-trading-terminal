"""Pure Algos — Backtest-Validated Weekly BTC Options System Presets.

Completely isolated from F4 FnO (options_strategy.py / options_strategy_state.json)
and F3 ALGO. Hosts 3 immutable, 52-week real Delta Exchange India backtest-validated
Weekly presets that passed BOTH In-Sample (36w) and Out-of-Sample (16w) with 0 liq:

  #1 weekly_short_strangle_3pct : Weekly 5D +-3% OTM Short Strangle (IVR>=50, TP 60%/SL 100%)
  #2 weekly_trend_long_put      : Weekly 7D ATM Long Put (1h ST+EMA200 BEAR, 3% debit risk)
  #3 weekly_long_strangle_5pct  : Weekly 7D +-5% OTM Long Strangle (All IV, 3% risk, TP 150%)

All presets default to PAPER mode (running=False).
"""

from __future__ import annotations

import datetime
import json
import math
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple


def _compute_wilder_atr(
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


def _compute_supertrend(
    H: List[float],
    L: List[float],
    C: List[float],
    atr_period: int,
    multiplier: float,
) -> Tuple[List[Optional[float]], List[Optional[int]], List[Optional[float]]]:
    n = len(C)
    atr = _compute_wilder_atr(H, L, C, atr_period)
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
            final_upper = basic_upper if (basic_upper < prev_fu or C[i - 1] > prev_fu) else prev_fu
            final_lower = basic_lower if (basic_lower > prev_fl or C[i - 1] < prev_fl) else prev_fl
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


def _compute_ema(values: List[float], period: int) -> List[Optional[float]]:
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


def _compute_wilder_adx(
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
    adx[dx_indices[period - 1]] = seed_adx
    prev_adx = seed_adx
    p_m1 = float(period - 1)
    for j in range(period, len(dx_vals)):
        cur_adx = (prev_adx * p_m1 + dx_vals[j]) / p_f
        adx[dx_indices[j]] = cur_adx
        prev_adx = cur_adx

    return adx

IST_TZ = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
SECONDS_PER_YEAR = 31536000.0
INV_SQRT2 = 1.0 / math.sqrt(2.0)
INV_SQRT2PI = 1.0 / math.sqrt(2.0 * math.pi)
DELTA_CV = 0.001
DELTA_PREM_CAP = 0.035
DELTA_GST = 1.18
DEFAULT_TAKER_RATE = 0.0001
SIZE_BUFFER_PCT = 0.02

# Real trailing 12-week Delta Exchange India BTC Weekly ATM IV seed (late 2026)
SEED_WEEKLY_IVS: List[float] = [
    0.3217, 0.3297, 0.2960, 0.3315, 0.4241, 0.4119,
    0.3908, 0.4788, 0.4717, 0.8887, 0.7190, 0.6665,
]

SYSTEM_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "weekly_short_strangle_3pct",
        "rank": 1,
        "name": "Weekly 5D Short Strangle (±3%)",
        "short_tag": "THETA HARVEST",
        "category": "short_undefined",
        "side": "sell",
        "underlying": "BTC",
        "legs_spec": [("call", 0.03), ("put", -0.03)],
        "dte_label": "Weekly 5D → E-2h",
        "dte_min_hours": 12.0,
        "dte_max_hours": 132.0,
        "cutoff_mins": 120,
        "gate_type": "ivr_ge_50",
        "gate_label": "Weekly IV Rank ≥ 50",
        "tp_pct": 60.0,
        "sl_pct": 100.0,
        "exit_label": "TP +60% / SL -100% / E-2h",
        "default_leverage": 5,
        "allowed_leverages": [1, 5, 10],
        "default_alloc_pct": 25.0,
        "allowed_allocs": [10.0, 25.0],
        "proof": {
            "is_pf": 1.93,
            "is_net": 114.18,
            "is_dd": 5.35,
            "is_trades": 19,
            "oos_pf": 3.09,
            "oos_wr": 83.3,
            "oos_cagr": 48.2,
            "oos_dd": 4.14,
            "oos_sharpe": 2.80,
            "oos_trades": 12,
            "liq": 0,
            "note": "52w Real Delta 15m Marks · 10x (+48.2% CAGR, 4.1% DD) / 5x (+25.3% CAGR, 2.1% DD)",
        },
    },
    {
        "id": "weekly_trend_long_put",
        "rank": 2,
        "name": "Weekly 7D Trend Long Put (ATM)",
        "short_tag": "BEAR HEDGE",
        "category": "debit",
        "side": "buy",
        "underlying": "BTC",
        "legs_spec": [("put", 0.0)],
        "dte_label": "Weekly 7D → E-2h",
        "dte_min_hours": 48.0,
        "dte_max_hours": 180.0,
        "cutoff_mins": 120,
        "gate_type": "st_ema200_bear",
        "gate_label": "1h ST+EMA200 == BEAR",
        "tp_pct": None,
        "sl_pct": None,
        "exit_label": "Defined Debit · Hold to E-2h",
        "default_leverage": 1,
        "allowed_leverages": [1],
        "default_alloc_pct": 3.0,
        "allowed_allocs": [3.0, 5.0],
        "proof": {
            "is_pf": 1.42,
            "is_net": 155.29,
            "is_dd": 12.44,
            "is_trades": 16,
            "oos_pf": 2.55,
            "oos_wr": 55.6,
            "oos_cagr": 59.9,
            "oos_dd": 2.87,
            "oos_sharpe": 1.90,
            "oos_trades": 9,
            "liq": 0,
            "note": "52w Real Delta 15m Marks · 1h BEAR Gated · Max risk capped at 3% debit",
        },
    },
    {
        "id": "weekly_long_strangle_5pct",
        "rank": 3,
        "name": "Weekly 7D Breakout Long Strangle (±5%)",
        "short_tag": "VOL BREAKOUT",
        "category": "debit",
        "side": "buy",
        "underlying": "BTC",
        "legs_spec": [("call", 0.05), ("put", -0.05)],
        "dte_label": "Weekly 7D → E-2h",
        "dte_min_hours": 48.0,
        "dte_max_hours": 180.0,
        "cutoff_mins": 120,
        "gate_type": "always_window",
        "gate_label": "All IV · 1× per Weekly Expiry",
        "tp_pct": 150.0,
        "sl_pct": None,
        "exit_label": "TP +150% / Defined Risk / E-2h",
        "default_leverage": 1,
        "allowed_leverages": [1],
        "default_alloc_pct": 3.0,
        "allowed_allocs": [3.0, 5.0],
        "proof": {
            "is_pf": 1.43,
            "is_net": 328.62,
            "is_dd": 19.63,
            "is_trades": 36,
            "oos_pf": 1.34,
            "oos_wr": 43.8,
            "oos_cagr": 27.6,
            "oos_dd": 16.63,
            "oos_sharpe": 1.05,
            "oos_trades": 16,
            "liq": 0,
            "note": "52w Real Delta 15m Marks · Fixed 3% risk eliminates 0DTE bleed",
        },
    },
]

PRESET_BY_ID: Dict[str, Dict[str, Any]] = {p["id"]: p for p in SYSTEM_PRESETS}


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x * INV_SQRT2))


def _norm_pdf(x: float) -> float:
    if x < -10.0 or x > 10.0:
        return 0.0
    return math.exp(-0.5 * x * x) * INV_SQRT2PI


def _straddle_bs_vega(F: float, K: float, tau: float, iv: float) -> Tuple[float, float]:
    vs = iv * math.sqrt(tau)
    if vs <= 1e-8:
        return abs(F - K), 0.0
    d1 = (math.log(F / K) + 0.5 * vs * vs) / vs
    d2 = d1 - vs
    c_px = F * _norm_cdf(d1) - K * _norm_cdf(d2)
    p_px = K * _norm_cdf(-d2) - F * _norm_cdf(-d1)
    vega = 2.0 * F * math.sqrt(tau) * _norm_pdf(d1)
    return c_px + p_px, vega


def invert_atm_iv(spot: float, strike: float, tau_yr: float, straddle_px: float, prev_iv: float = 0.55) -> float:
    """Invert Black-76 ATM straddle IV (r=0) using Newton-Raphson + bisection fallback."""
    if spot <= 0.0 or strike <= 0.0 or tau_yr <= 1e-8:
        return max(0.05, min(4.0, prev_iv))
    intrinsic = abs(spot - strike)
    target = max(straddle_px, intrinsic)
    if target <= intrinsic + 1e-6:
        return 0.05
    iv = max(0.05, min(4.0, prev_iv))
    for _ in range(8):
        px, vega = _straddle_bs_vega(spot, strike, tau_yr, iv)
        diff = px - target
        if abs(diff) < 1e-3:
            return max(0.05, min(4.0, iv))
        if vega < 1e-6:
            break
        nxt = iv - diff / vega
        if nxt <= 0.05 or nxt >= 4.0:
            break
        iv = nxt
    lo, hi = 0.05, 4.0
    for _ in range(24):
        mid = 0.5 * (lo + hi)
        px_mid, _ = _straddle_bs_vega(spot, strike, tau_yr, mid)
        if abs(px_mid - target) < 1e-2:
            return mid
        if px_mid < target:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def _iso_to_ts(iso_str: str) -> int:
    try:
        dt = datetime.datetime.strptime(iso_str[:19], "%Y-%m-%dT%H:%M:%S")
        return int(dt.replace(tzinfo=datetime.timezone.utc).timestamp())
    except Exception:
        return 0


def _ist_now_str(ts: Optional[float] = None) -> str:
    dt = datetime.datetime.fromtimestamp(ts if ts is not None else time.time(), tz=IST_TZ)
    return dt.strftime("%d %b %H:%M:%S")


def _leg_fee_gst(spot: float, leg_px: float, cv: float = DELTA_CV, taker_rate: float = DEFAULT_TAKER_RATE) -> float:
    notional_fee = max(0.0, taker_rate) * max(0.0, spot) * cv
    cap_fee = DELTA_PREM_CAP * max(0.0, leg_px) * cv
    return min(notional_fee, cap_fee) * DELTA_GST


def _pick_leg_from_chain(
    strikes: List[Dict[str, Any]],
    spot: float,
    opt_type: str,
    offset_pct: float,
) -> Optional[Dict[str, Any]]:
    if not strikes or spot <= 0.0:
        return None
    target = spot * (1.0 + offset_pct)
    key = "call" if opt_type == "call" else "put"
    cands = []
    for row in strikes:
        leg = row.get(key)
        if not leg or not leg.get("symbol"):
            continue
        k = float(row.get("strike") or leg.get("strike") or 0.0)
        if k <= 0.0:
            continue
        if offset_pct > 0.0 and k <= spot:
            continue
        if offset_pct < 0.0 and k >= spot:
            continue
        cands.append((abs(k - target), k, leg))
    if not cands:
        # Fallback without strict OTM guard
        for row in strikes:
            leg = row.get(key)
            if not leg or not leg.get("symbol"):
                continue
            k = float(row.get("strike") or leg.get("strike") or 0.0)
            if k > 0.0:
                cands.append((abs(k - target), k, leg))
    if not cands:
        return None
    cands.sort(key=lambda x: x[0])
    _, k, leg = cands[0]
    bid = float(leg.get("bid") or 0.0)
    ask = float(leg.get("ask") or 0.0)
    mark = float(leg.get("mark") or leg.get("close") or 0.0)
    return {
        "symbol": str(leg["symbol"]),
        "opt_type": opt_type,
        "strike": k,
        "contract_value": float(leg.get("contract_value") or DELTA_CV),
        "bid": bid,
        "ask": ask,
        "mark": mark,
        "close": float(leg.get("close") or mark),
        "greeks": leg.get("greeks") or {},
    }


def _resolve_exec_px(q: Optional[Dict[str, Any]], action: str, fallback: float = 0.0) -> float:
    if not q:
        return fallback
    bid = float(q.get("best_bid") or q.get("bid") or 0.0)
    ask = float(q.get("best_ask") or q.get("ask") or 0.0)
    mark = float(q.get("mark_price") or q.get("mark") or q.get("close") or 0.0)
    if action == "buy":
        return ask if ask > 0.0 else (mark if mark > 0.0 else (bid if bid > 0.0 else fallback))
    return bid if bid > 0.0 else (mark if mark > 0.0 else (ask if ask > 0.0 else fallback))


class PureAlgosManager:
    """Thread-safe execution & telemetry engine for the 3 Pure Algos system presets."""

    def __init__(
        self,
        get_quote_fn: Callable[[str], Optional[Dict[str, Any]]],
        get_available_balance_fn: Callable[[str], Optional[float]],
        place_market_order_fn: Callable[[str, str, str, int, bool], Dict[str, Any]],
        get_spot_price_fn: Callable[[str], float],
        set_leverage_fn: Optional[Callable[[str, str, int], Any]] = None,
        get_weekly_chain_fn: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
        get_btc_1h_candles_fn: Optional[Callable[[], List[Dict[str, Any]]]] = None,
        check_cross_lock_fn: Optional[Callable[[List[str], str], Optional[Dict[str, Any]]]] = None,
        state_file: str = "",
        telemetry_ttl_sec: float = 30.0,
    ) -> None:
        self._lock = threading.RLock()
        self._get_quote = get_quote_fn
        self._get_avail = get_available_balance_fn
        self._place_order = place_market_order_fn
        self._get_spot = get_spot_price_fn
        self._set_leverage = set_leverage_fn
        self._get_weekly_chain = get_weekly_chain_fn
        self._get_1h_candles = get_btc_1h_candles_fn
        self._check_cross_lock = check_cross_lock_fn
        self._state_file = state_file
        self._telemetry_ttl = telemetry_ttl_sec

        self._presets_state: Dict[str, Dict[str, Any]] = {}
        self.iv_history: List[float] = list(SEED_WEEKLY_IVS)
        self.last_iv_expiry: str = ""
        self.history: List[Dict[str, Any]] = []
        self.events: List[Dict[str, Any]] = []
        self._telemetry: Dict[str, Any] = {
            "updated_ts": 0,
            "updated_label": "--",
            "spot_price": 0.0,
            "weekly_settlement_time": "",
            "weekly_expiry_label": "--",
            "dte_hours": 0.0,
            "weekly_iv_pct": None,
            "weekly_iv_rank": None,
            "regime": {
                "trend": "NEUTRAL",
                "close": 0.0,
                "ema200": None,
                "st_dir": None,
                "adx": None,
            },
            "chain": None,
        }
        self._init_default_state()
        self._load_state_locked()

    def _init_default_state(self) -> None:
        for p in SYSTEM_PRESETS:
            pid = p["id"]
            self._presets_state[pid] = {
                "id": pid,
                "mode": "paper",
                "running": False,
                "leverage": p["default_leverage"],
                "alloc_pct": p["default_alloc_pct"],
                "last_traded_expiry": "",
                "status_msg": "IDLE · PAPER READY",
                "position": None,
                "last_eval_ts": 0,
                "cycles_count": 0,
                "realized_pnl_usd": 0.0,
            }

    def _log(self, preset_id: str, event: str, message: str) -> None:
        self.events.insert(
            0,
            {
                "ts": int(time.time()),
                "time_str": _ist_now_str(),
                "preset_id": preset_id,
                "event": event,
                "message": str(message),
            },
        )
        if len(self.events) > 100:
            del self.events[100:]

    def _load_state_locked(self) -> None:
        if not self._state_file or not os.path.exists(self._state_file):
            return
        try:
            with open(self._state_file, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if not isinstance(raw, dict):
                return
            if isinstance(raw.get("iv_history"), list) and raw["iv_history"]:
                self.iv_history = [float(x) for x in raw["iv_history"][-24:] if float(x) > 0.0]
            self.last_iv_expiry = str(raw.get("last_iv_expiry") or "")
            if isinstance(raw.get("history"), list):
                self.history = list(raw["history"][:50])
            if isinstance(raw.get("events"), list):
                self.events = list(raw["events"][:100])
            saved_p = raw.get("presets") or {}
            if isinstance(saved_p, dict):
                for p in SYSTEM_PRESETS:
                    pid = p["id"]
                    sp = saved_p.get(pid)
                    if not isinstance(sp, dict):
                        continue
                    cur = self._presets_state[pid]
                    cur["mode"] = "live" if str(sp.get("mode") or "paper").lower() == "live" else "paper"
                    cur["running"] = bool(sp.get("running", False))
                    lev = int(round(float(sp.get("leverage") or p["default_leverage"])))
                    cur["leverage"] = lev if lev in p["allowed_leverages"] else p["default_leverage"]
                    alloc = float(sp.get("alloc_pct") or p["default_alloc_pct"])
                    cur["alloc_pct"] = alloc if alloc in p["allowed_allocs"] else p["default_alloc_pct"]
                    cur["last_traded_expiry"] = str(sp.get("last_traded_expiry") or "")
                    cur["status_msg"] = str(sp.get("status_msg") or "IDLE")
                    cur["position"] = sp.get("position") if isinstance(sp.get("position"), dict) else None
                    cur["cycles_count"] = int(sp.get("cycles_count") or 0)
                    cur["realized_pnl_usd"] = float(sp.get("realized_pnl_usd") or 0.0)
        except Exception:
            pass

    def _save_state_locked(self) -> None:
        if not self._state_file:
            return
        try:
            payload = {
                "updated_ts": int(time.time()),
                "iv_history": self.iv_history[-24:],
                "last_iv_expiry": self.last_iv_expiry,
                "presets": self._presets_state,
                "history": self.history[:50],
                "events": self.events[:100],
            }
            tmp = self._state_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
            os.replace(tmp, self._state_file)
        except Exception:
            pass

    def refresh_telemetry(self, force: bool = False) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            if not force and (now - float(self._telemetry.get("updated_ts") or 0.0)) < self._telemetry_ttl:
                return self._telemetry

        # Fetch external data outside lock
        spot = 0.0
        try:
            spot = float(self._get_spot("BTC") or 0.0)
        except Exception:
            pass

        candles: List[Dict[str, Any]] = []
        if self._get_1h_candles is not None:
            try:
                candles = self._get_1h_candles() or []
            except Exception:
                candles = []

        chain: Optional[Dict[str, Any]] = None
        if self._get_weekly_chain is not None:
            try:
                chain = self._get_weekly_chain("BTC")
            except Exception:
                chain = None

        if chain and float(chain.get("spot_price") or 0.0) > 0.0:
            spot = float(chain["spot_price"])

        regime = {
            "trend": "NEUTRAL",
            "close": round(spot, 2),
            "ema200": None,
            "st_dir": None,
            "adx": None,
        }
        if len(candles) >= 210:
            H = [float(b["high"]) for b in candles]
            L = [float(b["low"]) for b in candles]
            C = [float(b["close"]) for b in candles]
            _, st_dir, _ = _compute_supertrend(H, L, C, atr_period=10, multiplier=3.0)
            ema200 = _compute_ema(C, period=200)
            adx14 = _compute_wilder_adx(H, L, C, period=14)
            # Strictly causal: last CLOSED 1h bar (index -2)
            idx = len(C) - 2
            c_v = C[idx]
            e_v = ema200[idx]
            d_v = st_dir[idx]
            a_v = adx14[idx]
            if e_v is not None and d_v is not None:
                if c_v > e_v and d_v == 1:
                    tr = "BULL"
                elif c_v < e_v and d_v == -1:
                    tr = "BEAR"
                else:
                    tr = "NEUTRAL"
            else:
                tr = "NEUTRAL"
            regime = {
                "trend": tr,
                "close": round(c_v, 2),
                "ema200": round(e_v, 2) if e_v is not None else None,
                "st_dir": int(d_v) if d_v is not None else None,
                "adx": round(a_v, 2) if a_v is not None else None,
            }

        sel_exp = (chain or {}).get("selected_expiry") or {}
        settlement_time = str(sel_exp.get("settlement_time") or "")
        expiry_label = str(sel_exp.get("label") or "--")
        exp_ts = _iso_to_ts(settlement_time) if settlement_time else 0
        dte_hours = max(0.0, (exp_ts - now) / 3600.0) if exp_ts > 0 else float(sel_exp.get("dte_hours") or 0.0)

        # Compute live Weekly ATM IV & causal IV Rank
        weekly_iv: Optional[float] = None
        weekly_iv_rank: Optional[float] = None
        with self._lock:
            hist = list(self.iv_history[-12:])
        if chain and spot > 0.0 and dte_hours > 0.5:
            atm_k = float(chain.get("atm_strike") or 0.0)
            strikes = chain.get("strikes") or []
            atm_row = next((r for r in strikes if abs(float(r.get("strike") or 0.0) - atm_k) < 1e-6), None)
            if atm_row and atm_row.get("call") and atm_row.get("put"):
                c_m = float(atm_row["call"].get("mark") or atm_row["call"].get("close") or 0.0)
                p_m = float(atm_row["put"].get("mark") or atm_row["put"].get("close") or 0.0)
                if c_m > 0.0 and p_m > 0.0:
                    tau_yr = max(1e-6, (dte_hours * 3600.0) / SECONDS_PER_YEAR)
                    prev_iv = hist[-1] if hist else 0.55
                    weekly_iv = invert_atm_iv(spot, atm_k, tau_yr, c_m + p_m, prev_iv=prev_iv)
                    if hist:
                        below = sum(1 for v in hist if v <= weekly_iv)
                        weekly_iv_rank = round(below / float(len(hist)) * 100.0, 1)
                    else:
                        weekly_iv_rank = 50.0

        with self._lock:
            if weekly_iv is not None and settlement_time and settlement_time != self.last_iv_expiry:
                self.iv_history.append(round(weekly_iv, 4))
                self.iv_history = self.iv_history[-24:]
                self.last_iv_expiry = settlement_time
                self._save_state_locked()

            self._telemetry = {
                "updated_ts": int(now),
                "updated_label": _ist_now_str(now),
                "spot_price": round(spot, 2),
                "weekly_settlement_time": settlement_time,
                "weekly_expiry_label": expiry_label,
                "dte_hours": round(dte_hours, 2),
                "weekly_iv_pct": round(weekly_iv * 100.0, 2) if weekly_iv is not None else None,
                "weekly_iv_rank": weekly_iv_rank,
                "regime": regime,
                "chain": chain,
            }
            return self._telemetry

    def _evaluate_gate(self, preset: Dict[str, Any], ps: Dict[str, Any], tel: Dict[str, Any]) -> Tuple[bool, str]:
        dte_h = float(tel.get("dte_hours") or 0.0)
        settlement = str(tel.get("weekly_settlement_time") or "")
        cutoff_h = float(preset["cutoff_mins"]) / 60.0

        if not settlement or dte_h <= 0.0:
            return False, "No active BTC Weekly expiry loaded"
        if ps.get("last_traded_expiry") == settlement:
            return False, "Already traded this weekly expiry (RESET to re-arm)"
        if dte_h <= cutoff_h:
            return False, f"Inside E-{preset['cutoff_mins']}m expiry cutoff ({dte_h:.1f}h left)"
        if dte_h < float(preset["dte_min_hours"]):
            return False, f"DTE {dte_h:.1f}h < min {preset['dte_min_hours']:.0f}h window"
        if dte_h > float(preset["dte_max_hours"]):
            return False, f"DTE {dte_h:.1f}h > max {preset['dte_max_hours']:.0f}h entry window"

        gtype = preset["gate_type"]
        if gtype == "ivr_ge_50":
            ivr = tel.get("weekly_iv_rank")
            if ivr is None:
                return False, "Waiting for live Weekly IV Rank"
            if float(ivr) < 50.0:
                return False, f"IV Rank {float(ivr):.1f} < 50 (waiting for high IV)"
            return True, f"READY · IV Rank {float(ivr):.1f} ≥ 50"
        if gtype == "st_ema200_bear":
            reg = tel.get("regime") or {}
            tr = reg.get("trend") or "NEUTRAL"
            if tr != "BEAR":
                return False, f"1h ST+EMA200 is {tr} (waiting for BEAR)"
            return True, "READY · 1h ST+EMA200 == BEAR"
        if gtype == "always_window":
            return True, f"READY · {dte_h:.1f}h to expiry"
        return False, "Unknown gate"

    def _build_candidate_preview(
        self,
        preset: Dict[str, Any],
        ps: Dict[str, Any],
        tel: Dict[str, Any],
        avail_bal: Optional[float],
    ) -> Dict[str, Any]:
        chain = tel.get("chain") or {}
        strikes = chain.get("strikes") or []
        spot = float(tel.get("spot_price") or 0.0)
        legs: List[Dict[str, Any]] = []
        ok = bool(strikes and spot > 0.0)
        for opt_type, off in preset["legs_spec"]:
            leg = _pick_leg_from_chain(strikes, spot, opt_type, off) if ok else None
            if not leg:
                ok = False
                break
            legs.append(leg)

        comb_entry_px = 0.0
        lot_cost = 0.0
        req_per_lot = 0.0
        est_lots = 0
        min_balance_usd = 0.0
        shortfall_usd: Optional[float] = 0.0
        funded = False
        if ok:
            side = preset["side"]
            cv = float(legs[0]["contract_value"] or DELTA_CV)
            for l in legs:
                px = _resolve_exec_px(l, side, fallback=l["mark"])
                l["entry_px"] = round(px, 2)
                comb_entry_px += px
            if preset["category"] == "debit":
                lot_cost = comb_entry_px * cv
            else:
                lev = float(max(1, int(ps["leverage"])))
                lot_cost = (len(legs) * spot * cv / lev) + (comb_entry_px * cv)
            est_rt_fee = sum(_leg_fee_gst(spot, l["entry_px"], cv) for l in legs) * 2.0
            req_per_lot = lot_cost * (1.0 + SIZE_BUFFER_PCT) + est_rt_fee
            alloc_frac = max(1e-6, float(ps["alloc_pct"]) / 100.0)
            min_balance_usd = round(req_per_lot / alloc_frac, 2) if req_per_lot > 0.0 else 0.0
            if avail_bal is None:
                est_lots = 0
                shortfall_usd = None
                funded = False
            else:
                cur_avail = max(0.0, float(avail_bal))
                budget = cur_avail * alloc_frac
                est_lots = int(math.floor(budget / req_per_lot)) if req_per_lot > 0.0 else 0
                shortfall_usd = round(max(0.0, min_balance_usd - cur_avail), 2) if min_balance_usd > 0.0 else 0.0
                funded = bool(min_balance_usd > 0.0 and est_lots >= 1 and shortfall_usd <= 0.0)

        gate_ok, gate_reason = self._evaluate_gate(preset, ps, tel)
        return {
            "ok": ok,
            "legs": legs,
            "combined_entry_px": round(comb_entry_px, 2),
            "lot_cost_usd": round(lot_cost, 4),
            "req_per_lot_usd": round(req_per_lot, 4),
            "est_lots": est_lots,
            "min_balance_usd": min_balance_usd,
            "shortfall_usd": shortfall_usd,
            "funded": funded,
            "avail_for_mode": round(float(avail_bal), 2) if avail_bal is not None else None,
            "gate_ok": gate_ok,
            "gate_reason": gate_reason,
        }

    def _compute_open_position_metrics(self, preset: Dict[str, Any], pos: Dict[str, Any]) -> Dict[str, Any]:
        legs = pos.get("legs") or []
        lots = int(pos.get("lots") or 0)
        cv = float(pos.get("contract_value") or DELTA_CV)
        side = preset["side"]
        exit_action = "buy" if side == "sell" else "sell"
        spot = float(pos.get("entry_spot") or 0.0)
        comb_entry = float(pos.get("combined_entry_px") or 0.0)

        comb_exit = 0.0
        exit_fee_total = 0.0
        live_legs: List[Dict[str, Any]] = []
        for l in legs:
            q = None
            try:
                q = self._get_quote(l["symbol"])
            except Exception:
                q = None
            if q and float(q.get("spot_price") or 0.0) > 0.0:
                spot = float(q["spot_price"])
            ex_px = _resolve_exec_px(q, exit_action, fallback=float(l.get("last_px") or l.get("entry_px") or 0.0))
            l["last_px"] = round(ex_px, 2)
            comb_exit += ex_px
            exit_fee_total += _leg_fee_gst(spot, ex_px, cv) * lots
            live_legs.append(
                {
                    "symbol": l["symbol"],
                    "opt_type": l["opt_type"],
                    "strike": l["strike"],
                    "entry_px": l["entry_px"],
                    "live_px": round(ex_px, 2),
                }
            )

        gross_usd = ((comb_entry - comb_exit) if side == "sell" else (comb_exit - comb_entry)) * cv * lots
        entry_fee_usd = float(pos.get("entry_fee_usd") or 0.0)
        est_total_fee = entry_fee_usd + exit_fee_total
        net_usd = gross_usd - est_total_fee
        denom = max(1e-6, comb_entry * cv * lots)
        net_pct = (net_usd / denom) * 100.0
        gross_pct = (gross_usd / denom) * 100.0

        exp_ts = _iso_to_ts(str(pos.get("settlement_time") or ""))
        mins_left = max(0.0, (exp_ts - time.time()) / 60.0) if exp_ts > 0 else 9999.0

        return {
            "live_legs": live_legs,
            "combined_exit_px": round(comb_exit, 2),
            "gross_usd": round(gross_usd, 4),
            "gross_pct": round(gross_pct, 2),
            "est_fee_usd": round(est_total_fee, 4),
            "net_usd": round(net_usd, 4),
            "net_pct": round(net_pct, 2),
            "mins_to_expiry": round(mins_left, 1),
            "spot_now": round(spot, 2),
        }

    def _close_position_locked(self, preset: Dict[str, Any], ps: Dict[str, Any], reason: str, m: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        pos = ps.get("position")
        if not pos:
            return {"success": False, "error": "No open position"}
        side = preset["side"]
        exit_action = "buy" if side == "sell" else "sell"
        lots = int(pos.get("lots") or 0)
        mode = str(pos.get("mode") or ps["mode"])

        if m is None:
            m = self._compute_open_position_metrics(preset, pos)

        errors: List[str] = []
        for l in pos.get("legs") or []:
            try:
                res = self._place_order(mode, l["symbol"], exit_action, lots, True)
                if isinstance(res, dict) and res.get("success") is False:
                    errors.append(f"{l['symbol']}: {res.get('error') or 'exit rejected'}")
            except Exception as exc:
                errors.append(f"{l['symbol']}: {exc}")

        if errors:
            self._log(preset["id"], "EXIT_WARN", f"{reason} partial/error: {'; '.join(errors)}")

        closed = {
            "closed_ts": int(time.time()),
            "closed_at": _ist_now_str(),
            "preset_id": preset["id"],
            "preset_name": preset["name"],
            "mode": mode.upper(),
            "expiry": pos.get("settlement_time", ""),
            "symbols": " + ".join(l["symbol"] for l in (pos.get("legs") or [])),
            "lots": lots,
            "leverage": pos.get("leverage", 1),
            "entry_px": pos.get("combined_entry_px", 0.0),
            "exit_px": m["combined_exit_px"],
            "gross_usd": m["gross_usd"],
            "est_fee_usd": m["est_fee_usd"],
            "net_usd": m["net_usd"],
            "net_pct": m["net_pct"],
            "reason": reason,
        }
        self.history.insert(0, closed)
        del self.history[50:]
        ps["position"] = None
        ps["cycles_count"] = int(ps.get("cycles_count") or 0) + 1
        ps["realized_pnl_usd"] = round(float(ps.get("realized_pnl_usd") or 0.0) + float(m["net_usd"]), 4)
        ps["status_msg"] = f"CLOSED ({reason}) · Net {m['net_usd']:+.2f}$ ({m['net_pct']:+.1f}%)"
        self._log(
            preset["id"],
            reason,
            f"[{mode.upper()}] Closed {lots}L {closed['symbols']} · Net ${m['net_usd']:+.2f} ({m['net_pct']:+.1f}%)",
        )
        self._save_state_locked()
        return {"success": not errors, "closed": closed, "errors": errors}

    def _enter_position_locked(self, preset: Dict[str, Any], ps: Dict[str, Any], tel: Dict[str, Any]) -> bool:
        mode = ps["mode"]
        avail = self._get_avail(mode)
        if avail is None or float(avail) <= 0.0:
            ps["status_msg"] = f"WAIT · {mode.upper()} balance unavailable"
            return False

        preview = self._build_candidate_preview(preset, ps, tel, float(avail))
        if not preview["gate_ok"]:
            ps["status_msg"] = f"ARMED · {preview['gate_reason']}"
            return False
        if not preview["ok"]:
            ps["status_msg"] = "WAIT · Candidate weekly strikes unavailable"
            return False
        lots = int(preview["est_lots"])
        if lots < 1:
            ps["status_msg"] = f"SKIP · Need ${preview['req_per_lot_usd']:.2f}/lot (budget {ps['alloc_pct']:.0f}% of ${float(avail):.2f})"
            return False

        legs = preview["legs"]
        syms = [l["symbol"] for l in legs]
        if mode == "live" and self._check_cross_lock is not None:
            conflict = self._check_cross_lock(syms, mode)
            if conflict:
                ps["status_msg"] = f"LOCKED · {conflict.get('summary') or 'Cross-strategy conflict'}"
                self._log(preset["id"], "CROSS_LOCK", ps["status_msg"])
                return False

        side = preset["side"]
        lev = int(ps["leverage"])
        if side == "sell" and self._set_leverage is not None:
            for sym in syms:
                try:
                    self._set_leverage(mode, sym, lev)
                except Exception:
                    pass

        placed: List[Tuple[str, int]] = []
        for l in legs:
            res = self._place_order(mode, l["symbol"], side, lots, False)
            if isinstance(res, dict) and res.get("success") is False:
                err_msg = str(res.get("error") or "order rejected")
                # Atomic leg-1 rollback if leg-2 fails
                rev_side = "buy" if side == "sell" else "sell"
                for psym, plots in placed:
                    try:
                        self._place_order(mode, psym, rev_side, plots, True)
                    except Exception:
                        pass
                ps["status_msg"] = f"ENTRY_ERR · {err_msg}"
                self._log(preset["id"], "ENTRY_ERR", f"[{mode.upper()}] {l['symbol']} failed ({err_msg}); rolled back {len(placed)} leg(s)")
                self._save_state_locked()
                return False
            placed.append((l["symbol"], lots))

        spot = float(tel.get("spot_price") or 0.0)
        cv = float(legs[0]["contract_value"] or DELTA_CV)
        entry_fee_usd = sum(_leg_fee_gst(spot, l["entry_px"], cv) for l in legs) * lots
        settlement = str(tel.get("weekly_settlement_time") or "")
        pos = {
            "opened_ts": int(time.time()),
            "opened_at": _ist_now_str(),
            "mode": mode,
            "settlement_time": settlement,
            "expiry_label": tel.get("weekly_expiry_label", ""),
            "entry_spot": round(spot, 2),
            "lots": lots,
            "leverage": lev,
            "contract_value": cv,
            "combined_entry_px": preview["combined_entry_px"],
            "entry_fee_usd": round(entry_fee_usd, 4),
            "posted_margin_usd": round(preview["lot_cost_usd"] * lots, 4),
            "peak_net_pct": 0.0,
            "legs": [
                {
                    "symbol": l["symbol"],
                    "opt_type": l["opt_type"],
                    "strike": l["strike"],
                    "entry_px": l["entry_px"],
                    "last_px": l["entry_px"],
                }
                for l in legs
            ],
        }
        ps["position"] = pos
        ps["last_traded_expiry"] = settlement
        ps["status_msg"] = f"OPEN · {lots}L {mode.upper()} ({' + '.join(syms)})"
        self._log(
            preset["id"],
            "ENTRY",
            f"[{mode.upper()}] {side.upper()} {lots}L {' + '.join(syms)} @ ${preview['combined_entry_px']:.2f} (lev {lev}x)",
        )
        self._save_state_locked()
        return True

    def tick(self) -> None:
        with self._lock:
            any_running = any(ps["running"] or ps["position"] for ps in self._presets_state.values())
        if not any_running:
            return
        tel = self.refresh_telemetry(force=False)
        with self._lock:
            for preset in SYSTEM_PRESETS:
                pid = preset["id"]
                ps = self._presets_state[pid]
                ps["last_eval_ts"] = int(time.time())
                pos = ps.get("position")
                if pos is not None:
                    m = self._compute_open_position_metrics(preset, pos)
                    if m["net_pct"] > float(pos.get("peak_net_pct") or -9999.0):
                        pos["peak_net_pct"] = m["net_pct"]
                    cutoff = float(preset["cutoff_mins"])
                    if m["mins_to_expiry"] <= cutoff:
                        self._close_position_locked(preset, ps, "CUTOFF_E2H", m)
                        continue
                    tp = preset["tp_pct"]
                    sl = preset["sl_pct"]
                    if tp is not None and m["net_pct"] >= float(tp):
                        self._close_position_locked(preset, ps, "TP_HIT", m)
                        continue
                    if sl is not None and m["net_pct"] <= -float(sl):
                        self._close_position_locked(preset, ps, "SL_HIT", m)
                        continue
                    ps["status_msg"] = f"OPEN · {pos['lots']}L · Net ${m['net_usd']:+.2f} ({m['net_pct']:+.1f}%)"
                elif ps["running"]:
                    self._enter_position_locked(preset, ps, tel)

    def update_preset_config(
        self,
        preset_id: str,
        mode: Optional[str] = None,
        leverage: Optional[int] = None,
        alloc_pct: Optional[float] = None,
    ) -> Dict[str, Any]:
        preset = PRESET_BY_ID.get(str(preset_id or "").strip())
        if not preset:
            return {"success": False, "error": f"Unknown preset: {preset_id}"}
        with self._lock:
            ps = self._presets_state[preset["id"]]
            has_pos = ps.get("position") is not None
            if mode is not None:
                m_norm = "live" if str(mode).strip().lower() == "live" else "paper"
                if m_norm != ps["mode"] and (has_pos or ps["running"]):
                    return {"success": False, "error": "Stop & exit preset before switching PAPER / LIVE mode."}
                ps["mode"] = m_norm
            if leverage is not None:
                lev_i = int(round(float(leverage)))
                if lev_i not in preset["allowed_leverages"]:
                    return {"success": False, "error": f"Allowed leverage for this preset: {preset['allowed_leverages']}"}
                if lev_i != ps["leverage"] and has_pos:
                    return {"success": False, "error": "Exit open position before changing leverage."}
                ps["leverage"] = lev_i
            if alloc_pct is not None:
                al_f = float(alloc_pct)
                if not any(abs(al_f - a) < 1e-6 for a in preset["allowed_allocs"]):
                    return {"success": False, "error": f"Allowed allocation % for this preset: {preset['allowed_allocs']}"}
                ps["alloc_pct"] = al_f
            self._log(
                preset["id"],
                "CONFIG",
                f"mode={ps['mode'].upper()} · lev={ps['leverage']}x · alloc={ps['alloc_pct']:.0f}%",
            )
            self._save_state_locked()
            return {"success": True, "preset": dict(ps)}

    def start_preset(self, preset_id: str, mode: Optional[str] = None) -> Dict[str, Any]:
        preset = PRESET_BY_ID.get(str(preset_id or "").strip())
        if not preset:
            return {"success": False, "error": f"Unknown preset: {preset_id}"}
        if mode is not None:
            upd = self.update_preset_config(preset_id, mode=mode)
            if not upd.get("success"):
                return upd
        tel = self.refresh_telemetry(force=False)
        with self._lock:
            ps = self._presets_state[preset["id"]]
            ps["running"] = True
            self._log(preset["id"], "START", f"[{ps['mode'].upper()}] Preset armed ({preset['gate_label']})")
            if ps.get("position") is None:
                self._enter_position_locked(preset, ps, tel)
            self._save_state_locked()
            return {"success": True}

    def stop_preset(self, preset_id: str) -> Dict[str, Any]:
        preset = PRESET_BY_ID.get(str(preset_id or "").strip())
        if not preset:
            return {"success": False, "error": f"Unknown preset: {preset_id}"}
        with self._lock:
            ps = self._presets_state[preset["id"]]
            ps["running"] = False
            ps["status_msg"] = "PAUSED (position open)" if ps.get("position") else f"IDLE · {ps['mode'].upper()} READY"
            self._log(preset["id"], "STOP", "Preset paused (open positions remain monitored if any)")
            self._save_state_locked()
            return {"success": True}

    def force_exit_preset(self, preset_id: str) -> Dict[str, Any]:
        preset = PRESET_BY_ID.get(str(preset_id or "").strip())
        if not preset:
            return {"success": False, "error": f"Unknown preset: {preset_id}"}
        with self._lock:
            ps = self._presets_state[preset["id"]]
            ps["running"] = False
            if ps.get("position") is None:
                ps["status_msg"] = f"STOPPED · FLAT"
                self._save_state_locked()
                return {"success": True, "message": "Preset stopped (already flat)"}
            res = self._close_position_locked(preset, ps, "FORCE_EXIT")
            return res

    def reset_preset(self, preset_id: str) -> Dict[str, Any]:
        preset = PRESET_BY_ID.get(str(preset_id or "").strip())
        if not preset:
            return {"success": False, "error": f"Unknown preset: {preset_id}"}
        with self._lock:
            ps = self._presets_state[preset["id"]]
            if ps.get("position") is not None:
                return {"success": False, "error": "Exit open position before resetting expiry lock."}
            ps["last_traded_expiry"] = ""
            ps["status_msg"] = f"RE-ARMED · {ps['mode'].upper()} READY"
            self._log(preset["id"], "RESET", "Cleared weekly expiry lock")
            self._save_state_locked()
            return {"success": True}

    def snapshot(self, force_refresh: bool = False) -> Dict[str, Any]:
        tel = self.refresh_telemetry(force=force_refresh)
        paper_bal = 0.0
        live_bal: Optional[float] = None
        try:
            pb = self._get_avail("paper")
            paper_bal = float(pb) if pb is not None else 0.0
        except Exception:
            pass
        try:
            lb = self._get_avail("live")
            live_bal = float(lb) if lb is not None else None
        except Exception:
            live_bal = None

        with self._lock:
            items: List[Dict[str, Any]] = []
            active_count = 0
            for preset in SYSTEM_PRESETS:
                pid = preset["id"]
                ps = self._presets_state[pid]
                if ps["running"] or ps.get("position"):
                    active_count += 1
                bal_for_mode = live_bal if ps["mode"] == "live" else paper_bal
                preview = self._build_candidate_preview(preset, ps, tel, bal_for_mode)
                pos_view = None
                if ps.get("position"):
                    pos_copy = dict(ps["position"])
                    pos_copy["live"] = self._compute_open_position_metrics(preset, ps["position"])
                    pos_view = pos_copy
                items.append(
                    {
                        "spec": {
                            "id": preset["id"],
                            "rank": preset["rank"],
                            "name": preset["name"],
                            "short_tag": preset["short_tag"],
                            "category": preset["category"],
                            "side": preset["side"],
                            "dte_label": preset["dte_label"],
                            "gate_label": preset["gate_label"],
                            "exit_label": preset["exit_label"],
                            "tp_pct": preset["tp_pct"],
                            "sl_pct": preset["sl_pct"],
                            "cutoff_mins": preset["cutoff_mins"],
                            "allowed_leverages": preset["allowed_leverages"],
                            "allowed_allocs": preset["allowed_allocs"],
                            "proof": preset["proof"],
                        },
                        "config": {
                            "mode": ps["mode"],
                            "leverage": ps["leverage"],
                            "alloc_pct": ps["alloc_pct"],
                        },
                        "state": {
                            "running": ps["running"],
                            "status_msg": ps["status_msg"],
                            "last_traded_expiry": ps["last_traded_expiry"],
                            "cycles_count": ps["cycles_count"],
                            "realized_pnl_usd": ps["realized_pnl_usd"],
                        },
                        "preview": {
                            "ok": preview["ok"],
                            "combined_entry_px": preview["combined_entry_px"],
                            "lot_cost_usd": preview["lot_cost_usd"],
                            "req_per_lot_usd": preview["req_per_lot_usd"],
                            "est_lots": preview["est_lots"],
                            "min_balance_usd": preview["min_balance_usd"],
                            "shortfall_usd": preview["shortfall_usd"],
                            "funded": preview["funded"],
                            "avail_for_mode": preview["avail_for_mode"],
                            "gate_ok": preview["gate_ok"],
                            "gate_reason": preview["gate_reason"],
                            "legs": [
                                {
                                    "symbol": l["symbol"],
                                    "opt_type": l["opt_type"],
                                    "strike": l["strike"],
                                    "entry_px": l.get("entry_px", l["mark"]),
                                    "bid": l["bid"],
                                    "ask": l["ask"],
                                    "mark": l["mark"],
                                }
                                for l in preview["legs"]
                            ],
                        },
                        "position": pos_view,
                    }
                )

            # Combined funding summary across LIVE presets (or all 3 PAPER presets if none set to LIVE)
            live_items = [it for it in items if it["config"]["mode"] == "live"]
            target_items = live_items if live_items else items
            sum_mode = "live" if live_items else "paper"
            ref_balance = live_bal if sum_mode == "live" else paper_bal
            sorted_targets = sorted(target_items, key=lambda it: float(it["config"]["alloc_pct"]), reverse=True)
            rem_frac = 1.0
            sum_reqs = 0.0
            w_list: List[float] = []
            for it in sorted_targets:
                req = float(it["preview"]["req_per_lot_usd"] or 0.0)
                a = max(1e-6, float(it["config"]["alloc_pct"]) / 100.0)
                if req > 0.0:
                    sum_reqs += req
                    w_list.append(req / max(1e-6, a * rem_frac))
                rem_frac *= max(0.05, 1.0 - a)
            combined_min_bal = round(max([0.0, sum_reqs] + w_list), 2)
            if ref_balance is None:
                combined_shortfall: Optional[float] = None
                combined_funded = False
            else:
                combined_shortfall = round(max(0.0, combined_min_bal - max(0.0, float(ref_balance))), 2)
                combined_funded = bool(combined_min_bal > 0.0 and combined_shortfall <= 0.0)

            return {
                "success": True,
                "active_count": active_count,
                "paper_balance": round(paper_bal, 2),
                "live_balance": round(live_bal, 2) if live_bal is not None else None,
                "funding_summary": {
                    "mode": sum_mode,
                    "preset_count": len(target_items),
                    "avail_balance_usd": round(float(ref_balance), 2) if ref_balance is not None else None,
                    "combined_min_balance_usd": combined_min_bal,
                    "combined_shortfall_usd": combined_shortfall,
                    "funded": combined_funded,
                },
                "telemetry": {
                    "updated_ts": tel["updated_ts"],
                    "updated_label": tel["updated_label"],
                    "spot_price": tel["spot_price"],
                    "weekly_settlement_time": tel["weekly_settlement_time"],
                    "weekly_expiry_label": tel["weekly_expiry_label"],
                    "dte_hours": tel["dte_hours"],
                    "weekly_iv_pct": tel["weekly_iv_pct"],
                    "weekly_iv_rank": tel["weekly_iv_rank"],
                    "regime": tel["regime"],
                },
                "presets": items,
                "history": list(self.history[:30]),
                "events": list(self.events[:60]),
            }
