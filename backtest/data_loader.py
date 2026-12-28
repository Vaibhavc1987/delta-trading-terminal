"""Pure-stdlib data loader, put-call parity engine, and Black-76 option pricer."""

from __future__ import annotations

import datetime
import json
import math
from typing import Any, Dict, List, Tuple

DEFAULT_DATA_PATH = (
    "/Users/vaibhav/.gemini/antigravity/brain/5037c87d-0427-4403-beaf-21c385d4e859"
    "/scratch/straddle_0dte_1m.json"
)
SECONDS_PER_YEAR = 31536000.0
INV_SQRT2 = 1.0 / math.sqrt(2.0)
INV_SQRT2PI = 1.0 / math.sqrt(2.0 * math.pi)
OTM_OFFSETS: Tuple[float, ...] = (-0.025, -0.015, -0.010, 0.010, 0.015, 0.025)


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x * INV_SQRT2))


def norm_pdf(x: float) -> float:
    if x < -10.0 or x > 10.0:
        return 0.0
    return math.exp(-0.5 * x * x) * INV_SQRT2PI


def bs_price(F: float, K: float, tau: float, iv: float, is_call: bool) -> float:
    """Black-76 / Black-Scholes price with r = 0 for crypto 0 DTE options."""
    if F <= 0.0 or K <= 0.0:
        return 0.0
    intrinsic = max(0.0, F - K) if is_call else max(0.0, K - F)
    if tau <= 1e-10 or iv <= 1e-6:
        return intrinsic
    vol_sqrt_t = iv * math.sqrt(tau)
    if vol_sqrt_t <= 1e-8:
        return intrinsic
    d1 = (math.log(F / K) + 0.5 * vol_sqrt_t * vol_sqrt_t) / vol_sqrt_t
    d2 = d1 - vol_sqrt_t
    if is_call:
        px = F * norm_cdf(d1) - K * norm_cdf(d2)
    else:
        px = K * norm_cdf(-d2) - F * norm_cdf(-d1)
    return max(intrinsic, px)


def bs_delta(F: float, K: float, tau: float, iv: float, is_call: bool) -> float:
    if F <= 0.0 or K <= 0.0:
        return 0.0
    if tau <= 1e-10 or iv <= 1e-6:
        if is_call:
            return 1.0 if F > K else (0.5 if F == K else 0.0)
        return -1.0 if F < K else (-0.5 if F == K else 0.0)
    vol_sqrt_t = iv * math.sqrt(tau)
    d1 = (math.log(F / K) + 0.5 * vol_sqrt_t * vol_sqrt_t) / vol_sqrt_t
    cd = norm_cdf(d1)
    return cd if is_call else (cd - 1.0)


def _straddle_bs_and_vega(F: float, K: float, tau: float, iv: float) -> Tuple[float, float]:
    vol_sqrt_t = iv * math.sqrt(tau)
    if vol_sqrt_t <= 1e-8:
        return abs(F - K), 0.0
    d1 = (math.log(F / K) + 0.5 * vol_sqrt_t * vol_sqrt_t) / vol_sqrt_t
    d2 = d1 - vol_sqrt_t
    c_px = F * norm_cdf(d1) - K * norm_cdf(d2)
    p_px = K * norm_cdf(-d2) - F * norm_cdf(-d1)
    vega = 2.0 * F * math.sqrt(tau) * norm_pdf(d1)
    return c_px + p_px, vega


def invert_straddle_iv(
    F: float,
    K: float,
    tau: float,
    straddle_px: float,
    prev_iv: float = 0.55,
) -> float:
    """Invert ATM Black-76 IV from combined straddle mark using Newton + bisection."""
    if F <= 0.0 or K <= 0.0 or tau <= 1e-10:
        return max(0.05, min(4.0, prev_iv))
    intrinsic = abs(F - K)
    target = max(straddle_px, intrinsic)
    if target <= intrinsic + 1e-6:
        return 0.05

    iv = max(0.05, min(4.0, prev_iv))
    for _ in range(8):
        px, vega = _straddle_bs_and_vega(F, K, tau, iv)
        diff = px - target
        if abs(diff) < 1e-4:
            return max(0.05, min(4.0, iv))
        if vega < 1e-6:
            break
        nxt = iv - diff / vega
        if nxt <= 0.05 or nxt >= 4.0:
            break
        iv = nxt

    # Fallback bisection on [0.05, 4.0]
    lo, hi = 0.05, 4.0
    px_lo, _ = _straddle_bs_and_vega(F, K, tau, lo)
    if target <= px_lo:
        return lo
    px_hi, _ = _straddle_bs_and_vega(F, K, tau, hi)
    if target >= px_hi:
        return hi
    for _ in range(28):
        mid = 0.5 * (lo + hi)
        px_mid, _ = _straddle_bs_and_vega(F, K, tau, mid)
        if abs(px_mid - target) < 1e-3:
            return mid
        if px_mid < target:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def smile_iv(iv_atm: float, F: float, K: float, tau: float, smile_k: float = 0.05) -> float:
    """Apply symmetric wing convexity; leaves ATM (K == F) unchanged."""
    if smile_k == 0.0 or F <= 0.0 or K <= 0.0 or tau <= 1e-10:
        return iv_atm
    denom = max(1e-4, iv_atm * math.sqrt(tau))
    z = math.log(K / F) / denom
    z2 = min(9.0, z * z)
    return max(0.05, min(4.5, iv_atm * (1.0 + smile_k * z2)))


def _pick_otm_strike(spot_entry: float, atm_strike: float, offset: float) -> float:
    raw = round((spot_entry * (1.0 + offset)) / 200.0) * 200.0
    if offset > 0.0:
        return max(raw, atm_strike + 200.0)
    return min(raw, atm_strike - 200.0)


def load_dataset(
    path: str = DEFAULT_DATA_PATH,
    smile_k: float = 0.05,
    max_days: int = 0,
) -> List[Dict[str, Any]]:
    """Load cached Delta 0 DTE straddle bars and precompute parity, IV, and OTM wings."""
    with open(path, "r", encoding="utf-8") as fh:
        raw_days = json.load(fh)

    if not isinstance(raw_days, list) or not raw_days:
        raise ValueError(f"Invalid dataset at {path}")

    raw_days.sort(key=lambda d: d["date"])
    if max_days > 0:
        raw_days = raw_days[:max_days]

    processed: List[Dict[str, Any]] = []
    prior_ivs: List[float] = []

    for rec in raw_days:
        dt_str = rec["date"]
        dt = datetime.date.fromisoformat(dt_str)
        expiry_ts = int(
            datetime.datetime(dt.year, dt.month, dt.day, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp()
        )
        strike = float(rec["strike"])
        spot_entry = float(rec["spot_entry"])
        ser = rec["series"]
        if not ser:
            raise ValueError(f"Empty bar series on {dt_str}")

        # Validate monotonic timestamps & non-negative marks
        prev_ts = -1
        for row in ser:
            ts_i = int(row[0])
            if ts_i <= prev_ts:
                raise ValueError(f"Non-monotonic timestamp on {dt_str}: {ts_i} <= {prev_ts}")
            prev_ts = ts_i
            if row[1] < 0.0 or row[2] < 0.0 or row[3] < 0.0 or row[4] < 0.0:
                raise ValueError(f"Negative mark price on {dt_str}")

        ts0, c_open, _, p_open, _ = ser[0]
        c_open = float(c_open)
        p_open = float(p_open)
        tau0 = max(1e-6, (expiry_ts - int(ts0)) / SECONDS_PER_YEAR)
        f_syn0 = max(1.0, strike + c_open - p_open)
        iv0 = invert_straddle_iv(f_syn0, strike, tau0, c_open + p_open, prev_iv=prior_ivs[-1] if prior_ivs else 0.55)

        # Strictly causal trailing 30-day IV rank (prior days only, excluding today after computation)
        window = prior_ivs[-30:]
        if not window:
            iv_rank = 50.0
        else:
            below = sum(1 for v in window if v <= iv0)
            iv_rank = (below / float(len(window))) * 100.0
        prior_ivs.append(iv0)

        n_bars = len(ser)
        ts_list = [0] * n_bars
        c_atm = [0.0] * n_bars
        p_atm = [0.0] * n_bars
        f_syn_list = [0.0] * n_bars
        iv_list = [0.0] * n_bars
        tau_list = [0.0] * n_bars

        prev_iv = iv0
        for i, row in enumerate(ser):
            ts_i = int(row[0])
            cc = float(row[2])
            pc = float(row[4])
            tau_i = max(1e-6, (expiry_ts - ts_i) / SECONDS_PER_YEAR)
            f_i = max(1.0, strike + cc - pc)
            iv_i = invert_straddle_iv(f_i, strike, tau_i, cc + pc, prev_iv=prev_iv)
            prev_iv = iv_i

            ts_list[i] = ts_i
            c_atm[i] = cc
            p_atm[i] = pc
            f_syn_list[i] = f_i
            iv_list[i] = iv_i
            tau_list[i] = tau_i

        # Precompute OTM strike series offline via Black-76 + symmetric smile
        otm_strikes: Dict[float, float] = {}
        otm_calls: Dict[float, Dict[str, Any]] = {}
        otm_puts: Dict[float, Dict[str, Any]] = {}

        for off in OTM_OFFSETS:
            k_otm = _pick_otm_strike(spot_entry, strike, off)
            otm_strikes[off] = k_otm

            iv0_w = smile_iv(iv0, f_syn0, k_otm, tau0, smile_k=smile_k)
            c_ent_w = bs_price(f_syn0, k_otm, tau0, iv0_w, True)
            p_ent_w = bs_price(f_syn0, k_otm, tau0, iv0_w, False)
            c_del0 = bs_delta(f_syn0, k_otm, tau0, iv0_w, True)
            p_del0 = bs_delta(f_syn0, k_otm, tau0, iv0_w, False)

            c_series = [0.0] * n_bars
            p_series = [0.0] * n_bars
            for i in range(n_bars):
                iv_w = smile_iv(iv_list[i], f_syn_list[i], k_otm, tau_list[i], smile_k=smile_k)
                c_series[i] = bs_price(f_syn_list[i], k_otm, tau_list[i], iv_w, True)
                p_series[i] = bs_price(f_syn_list[i], k_otm, tau_list[i], iv_w, False)

            otm_calls[off] = {"strike": k_otm, "entry_px": c_ent_w, "entry_delta": c_del0, "closes": c_series}
            otm_puts[off] = {"strike": k_otm, "entry_px": p_ent_w, "entry_delta": p_del0, "closes": p_series}

        processed.append(
            {
                "date": dt_str,
                "weekday": int(rec.get("weekday", dt.weekday())),
                "strike": strike,
                "spot_entry": spot_entry,
                "f_syn_entry": f_syn0,
                "tau_entry": tau0,
                "iv_atm_entry": iv0,
                "iv_rank": iv_rank,
                "c_atm_entry": c_open,
                "p_atm_entry": p_open,
                "c_atm_delta": bs_delta(f_syn0, strike, tau0, iv0, True),
                "p_atm_delta": bs_delta(f_syn0, strike, tau0, iv0, False),
                "ts": ts_list,
                "c_atm": c_atm,
                "p_atm": p_atm,
                "f_syn": f_syn_list,
                "iv_atm": iv_list,
                "tau": tau_list,
                "otm_calls": otm_calls,
                "otm_puts": otm_puts,
            }
        )

    return processed
