"""Institutional Options Analytics & Option Chain Dashboard Engine (pure Python 3.9 stdlib).

Computes full SME-grade options desk metrics from cached Delta Exchange India
products + tickers (zero extra HTTP calls):
  - Enriched per-leg pricing, intrinsic/extrinsic split, bid-ask spread %, depth, Greeks, IV%, P(ITM), GEX
  - Expiry KPIs: Spot/Basis/Funding, ATM Straddle & 1σ Implied Move, PCR (OI & Vol),
    exact Max Pain, Call/Put OI Walls, 25Δ Risk Reversal Skew & Butterfly, Net GEX & Gamma Regime
  - Full-curve IV Term Structure (Contango / Backwardation / Flat) across all live expiries
  - Chart-ready arrays for OI Profile, IV Smile/Skew, and Term Structure
"""

from __future__ import annotations

import datetime
import math
import time
from typing import Any, Dict, List, Optional, Tuple

IST_TZ = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
DELTA_TAKER_RATE = 0.0001
DELTA_PREM_CAP = 0.035
DELTA_GST = 1.18
_DAILY_CANDLES_CACHE: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
_DAILY_CANDLES_TTL_SEC = 300.0


def _get_cached_daily_candles(delta_client: Any, underlying: str, limit: int = 180) -> List[Dict[str, Any]]:
    sym = f"{str(underlying or 'BTC').upper()}USD"
    now = time.time()
    cached = _DAILY_CANDLES_CACHE.get(sym)
    if cached and (now - cached[0]) < _DAILY_CANDLES_TTL_SEC and cached[1]:
        return cached[1]
    try:
        candles, _err = delta_client.get_candles(symbol=sym, resolution="1d", limit=limit)
    except Exception:
        candles = []
    if candles:
        _DAILY_CANDLES_CACHE[sym] = (now, candles)
        return candles
    return cached[1] if cached else []


def compute_sd_bands(
    candles: Optional[List[Dict[str, Any]]],
    spot: float,
    dte_hours: float,
    lookback_days: int = 14,
    custom_dte_days: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Compute historical daily log-return Standard Deviation Upper/Lower bands scaled to expiry DTE (or custom DTE override)."""
    if not candles or spot <= 0.0:
        return None
    req_days = max(2, min(150, int(lookback_days or 14)))
    ordered = sorted(
        (c for c in candles if isinstance(c, dict) and _f(c.get("close")) > 0.0),
        key=lambda c: int(_f(c.get("time"))),
    )
    closes = [_f(c.get("close")) for c in ordered]
    if len(closes) < 3:
        return None
    window = closes[-(req_days + 1):] if len(closes) >= req_days + 1 else closes
    rets = [math.log(window[i] / window[i - 1]) for i in range(1, len(window)) if window[i - 1] > 0.0 and window[i] > 0.0]
    n = len(rets)
    if n < 2:
        return None
    mean_r = sum(rets) / n
    var = sum((r - mean_r) ** 2 for r in rets) / (n - 1)
    daily_sd = math.sqrt(max(0.0, var))
    annual_hv_pct = daily_sd * math.sqrt(365.0) * 100.0
    if custom_dte_days is not None and float(custom_dte_days) > 0.0:
        dte_days = max(1.0 / 24.0, min(365.0, float(custom_dte_days)))
        dte_is_custom = True
    else:
        dte_days = max(float(dte_hours or 0.0) / 24.0, 1.0 / 24.0)
        dte_is_custom = False
    expiry_sd = daily_sd * math.sqrt(dte_days)
    levels: Dict[str, Dict[str, Any]] = {}
    for k in (1, 2, 3):
        move_pct = expiry_sd * k * 100.0
        move_usd = spot * expiry_sd * k
        levels[str(k)] = {
            "mult": k,
            "move_pct": round(move_pct, 2),
            "move_usd": round(move_usd, 2),
            "upper_band": round(spot + move_usd, 2),
            "lower_band": round(max(0.0, spot - move_usd), 2),
            "upper_pct": round(move_pct, 2),
            "lower_pct": round(-move_pct, 2),
        }
    return {
        "lookback_days": req_days,
        "actual_days": n,
        "dte_hours": round(float(dte_hours or 0.0), 2),
        "dte_days": round(dte_days, 4),
        "dte_is_custom": dte_is_custom,
        "daily_sd_pct": round(daily_sd * 100.0, 3),
        "expiry_sd_pct": round(expiry_sd * 100.0, 3),
        "annual_hv_pct": round(annual_hv_pct, 2),
        "spot_price": round(spot, 2),
        "levels": levels,
    }


def _f(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _f_opt(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        out = float(val)
        return out if out == out else None
    except (TypeError, ValueError):
        return None


def _enrich_leg(leg: Optional[Dict[str, Any]], strike: float, spot: float, is_call: bool) -> Optional[Dict[str, Any]]:
    if not leg or not leg.get("symbol"):
        return None
    cv = max(1e-6, _f(leg.get("contract_value"), 0.001))
    bid = _f(leg.get("bid"))
    ask = _f(leg.get("ask"))
    mark = _f(leg.get("mark") or leg.get("close"))
    ltp = _f(leg.get("close") or mark)
    mid = 0.5 * (bid + ask) if (bid > 0.0 and ask > 0.0) else (mark if mark > 0.0 else ltp)

    intrinsic = max(0.0, spot - strike) if is_call else max(0.0, strike - spot)
    extrinsic = max(0.0, mark - intrinsic)
    itm = (strike < spot) if is_call else (strike > spot)

    if bid > 0.0 and ask >= bid and mid > 0.0:
        spread_usd = ask - bid
        spread_pct = (spread_usd / mid) * 100.0
    else:
        spread_usd = 0.0
        spread_pct = None

    g = leg.get("greeks") or {}
    delta = _f_opt(g.get("delta"))
    gamma = _f_opt(g.get("gamma"))
    theta = _f_opt(g.get("theta"))
    vega = _f_opt(g.get("vega"))
    rho = _f_opt(g.get("rho"))

    mark_iv = _f_opt(leg.get("mark_iv"))
    bid_iv = _f_opt(leg.get("bid_iv"))
    ask_iv = _f_opt(leg.get("ask_iv"))
    mark_iv_pct = (mark_iv * 100.0) if (mark_iv is not None and 0.001 < mark_iv < 10.0) else None
    bid_iv_pct = (bid_iv * 100.0) if (bid_iv is not None and 0.015 < bid_iv < 10.0) else None
    ask_iv_pct = (ask_iv * 100.0) if (ask_iv is not None and 0.015 < ask_iv < 10.0) else None

    oi = _f(leg.get("oi"))
    oi_usd = _f(leg.get("oi_value_usd")) or (oi * spot)
    oi_chg_6h = _f(leg.get("oi_change_usd_6h"))
    vol = _f(leg.get("volume"))
    turnover_usd = _f(leg.get("turnover_usd"))

    # Dealer Gamma Exposure proxy: OI(BTC) * Gamma * Spot^2 * 0.01 (+call / -put)
    gex_usd = 0.0
    if gamma is not None and spot > 0.0 and oi > 0.0:
        sign = 1.0 if is_call else -1.0
        gex_usd = sign * oi * gamma * spot * spot * 0.01

    prob_itm_pct = min(100.0, abs(delta) * 100.0) if delta is not None else None
    breakeven = (strike + mark) if is_call else (strike - mark)

    # Pre-calculated 1-lot fees + margins (Delta India prod formula)
    def _rt_fee(px: float) -> float:
        return min(DELTA_TAKER_RATE * spot * cv, DELTA_PREM_CAP * max(0.0, px) * cv) * 2.0 * DELTA_GST

    exec_buy_px = ask if ask > 0.0 else mark
    exec_sell_px = bid if bid > 0.0 else mark
    long_debit_usd = exec_buy_px * cv
    short_margin_10x = (spot * cv / 10.0) + (exec_sell_px * cv)
    short_margin_50x = (spot * cv / 50.0) + (exec_sell_px * cv)
    est_rt_fee_usd = _rt_fee(mark)

    return {
        "symbol": str(leg["symbol"]),
        "strike": strike,
        "contract_value": cv,
        "bid": round(bid, 2),
        "ask": round(ask, 2),
        "bid_size": _f(leg.get("bid_size")),
        "ask_size": _f(leg.get("ask_size")),
        "mark": round(mark, 2),
        "ltp": round(ltp, 2),
        "ltp_change_24h": _f_opt(leg.get("ltp_change_24h")),
        "spread_usd": round(spread_usd, 2),
        "spread_pct": round(spread_pct, 2) if spread_pct is not None else None,
        "intrinsic": round(intrinsic, 2),
        "extrinsic": round(extrinsic, 2),
        "itm": itm,
        "oi": round(oi, 4),
        "oi_contracts": _f(leg.get("oi_contracts")),
        "oi_usd": round(oi_usd, 2),
        "oi_chg_6h": round(oi_chg_6h, 2),
        "volume": round(vol, 4),
        "turnover_usd": round(turnover_usd, 2),
        "mark_iv_pct": round(mark_iv_pct, 2) if mark_iv_pct is not None else None,
        "bid_iv_pct": round(bid_iv_pct, 2) if bid_iv_pct is not None else None,
        "ask_iv_pct": round(ask_iv_pct, 2) if ask_iv_pct is not None else None,
        "delta": round(delta, 4) if delta is not None else None,
        "gamma": round(gamma, 6) if gamma is not None else None,
        "theta": round(theta, 2) if theta is not None else None,
        "vega": round(vega, 2) if vega is not None else None,
        "rho": round(rho, 2) if rho is not None else None,
        "prob_itm_pct": round(prob_itm_pct, 1) if prob_itm_pct is not None else None,
        "breakeven": round(breakeven, 2),
        "gex_usd": round(gex_usd, 2),
        "long_debit_usd": round(long_debit_usd, 4),
        "short_margin_10x_usd": round(short_margin_10x, 4),
        "short_margin_50x_usd": round(short_margin_50x, 4),
        "est_rt_fee_usd": round(est_rt_fee_usd, 4),
        "oi_pct_of_max": 0.0,
    }


def compute_max_pain(strikes_rows: List[Dict[str, Any]]) -> Tuple[Optional[float], float]:
    """Return (max_pain_strike, min_payout_usd) minimizing total intrinsic value owed at expiry."""
    if not strikes_rows:
        return None, 0.0
    levels: List[Tuple[float, float, float]] = []
    for r in strikes_rows:
        k = float(r["strike"])
        c_oi = float((r.get("call") or {}).get("oi") or 0.0)
        p_oi = float((r.get("put") or {}).get("oi") or 0.0)
        levels.append((k, c_oi, p_oi))
    if sum(c + p for _, c, p in levels) <= 0.0:
        return None, 0.0
    best_k = None
    best_loss = float("inf")
    for test_k, _, _ in levels:
        loss = 0.0
        for k, c_oi, p_oi in levels:
            if test_k > k and c_oi > 0.0:
                loss += (test_k - k) * c_oi
            elif test_k < k and p_oi > 0.0:
                loss += (k - test_k) * p_oi
        if loss < best_loss:
            best_loss = loss
            best_k = test_k
    return best_k, round(best_loss, 2)


def _compute_term_structure(
    products: List[Dict[str, Any]],
    tickers: Dict[str, Dict[str, Any]],
    expiries: List[Dict[str, Any]],
    underlying: str,
    spot: float,
) -> Tuple[List[Dict[str, Any]], str]:
    u = underlying.upper()
    exp_map: Dict[str, List[Dict[str, Any]]] = {}
    for p in products:
        if p.get("contract_type") not in ("call_options", "put_options"):
            continue
        if str(p.get("underlying_asset") or "").upper() != u:
            continue
        st = str(p.get("settlement_time") or "")
        if st:
            exp_map.setdefault(st, []).append(p)

    out: List[Dict[str, Any]] = []
    for e in expiries:
        st = e.get("settlement_time") or ""
        plist = exp_map.get(st) or []
        if not plist:
            continue
        by_k: Dict[float, Dict[str, Any]] = {}
        total_oi_usd = 0.0
        c_oi = 0.0
        p_oi = 0.0
        for p in plist:
            k = _f(p.get("strike_price"))
            if k <= 0.0:
                continue
            tk = tickers.get(p["symbol"]) or {}
            oi = _f(tk.get("oi"))
            oi_usd = _f(tk.get("oi_value_usd")) or (oi * spot)
            total_oi_usd += oi_usd
            slot = by_k.setdefault(k, {"call": None, "put": None})
            if p["contract_type"] == "call_options":
                c_oi += oi
                slot["call"] = tk
            else:
                p_oi += oi
                slot["put"] = tk
        if not by_k:
            continue
        atm_k = min(by_k.keys(), key=lambda x: abs(x - spot)) if spot > 0.0 else sorted(by_k.keys())[len(by_k) // 2]
        ac = by_k[atm_k]["call"] or {}
        ap = by_k[atm_k]["put"] or {}
        ivs = [v * 100.0 for v in (_f_opt(ac.get("mark_iv")), _f_opt(ap.get("mark_iv"))) if v is not None and 0.01 < v < 10.0]
        atm_iv_pct = round(sum(ivs) / len(ivs), 2) if ivs else None
        straddle_m = _f(ac.get("mark_price") or ac.get("close")) + _f(ap.get("mark_price") or ap.get("close"))
        straddle_pct = round((straddle_m / spot) * 100.0, 2) if (spot > 0.0 and straddle_m > 0.0) else None
        pcr = round(p_oi / c_oi, 2) if c_oi > 0.0 else None
        out.append(
            {
                "settlement_time": st,
                "label": e.get("label") or st,
                "short_label": (e.get("expiry_code") or st[:10]),
                "bucket": e.get("bucket") or "",
                "dte_hours": round(_f(e.get("dte_hours")), 1),
                "atm_strike": atm_k,
                "atm_iv_pct": atm_iv_pct,
                "straddle_pct": straddle_pct,
                "total_oi_usd": round(total_oi_usd, 2),
                "pcr_oi": pcr,
            }
        )

    out.sort(key=lambda x: x["dte_hours"])

    front_ivs = [x["atm_iv_pct"] for x in out if x["dte_hours"] <= 48.0 and x["atm_iv_pct"] is not None]
    back_ivs = [x["atm_iv_pct"] for x in out if x["dte_hours"] >= 72.0 and x["atm_iv_pct"] is not None]
    if front_ivs and back_ivs:
        diff = front_ivs[0] - back_ivs[0]
        if diff > 2.0:
            ts_state = "BACKWARDATION (FRONT RICH)"
        elif diff < -2.0:
            ts_state = "CONTANGO (NORMAL)"
        else:
            ts_state = "FLAT"
    else:
        ts_state = "FLAT"

    return out, ts_state


def analyze_option_chain_payload(
    chain: Dict[str, Any],
    products: Optional[List[Dict[str, Any]]] = None,
    tickers: Optional[Dict[str, Dict[str, Any]]] = None,
    daily_candles: Optional[List[Dict[str, Any]]] = None,
    sd_days: int = 14,
    custom_dte_days: Optional[float] = None,
) -> Dict[str, Any]:
    """Pure computation layer (unit-testable without network)."""
    underlying = str(chain.get("underlying") or "BTC").upper()
    spot = _f(chain.get("spot_price"))
    fut = chain.get("future") or {}
    perp_mark = _f(fut.get("mark") or fut.get("close") or spot)
    basis_usd = (perp_mark - spot) if (spot > 0.0 and perp_mark > 0.0) else 0.0
    basis_pct = (basis_usd / spot * 100.0) if spot > 0.0 else 0.0
    funding_raw = _f_opt(fut.get("funding_rate"))
    # Delta Exchange India /v2/tickers returns funding_rate already in % (e.g. 0.01 == 0.01%)
    funding_pct = funding_raw if funding_raw is not None else None

    raw_strikes = chain.get("strikes") or []
    rows: List[Dict[str, Any]] = []
    total_c_oi = total_p_oi = 0.0
    total_c_oi_usd = total_p_oi_usd = 0.0
    total_c_oi_chg = total_p_oi_chg = 0.0
    total_c_vol = total_p_vol = 0.0
    net_gex_usd = 0.0
    max_c_oi = 0.0
    max_p_oi = 0.0
    call_wall_row: Optional[Dict[str, Any]] = None
    put_wall_row: Optional[Dict[str, Any]] = None

    c_25_best: Optional[Tuple[float, Dict[str, Any]]] = None
    p_25_best: Optional[Tuple[float, Dict[str, Any]]] = None

    for rs in raw_strikes:
        k = _f(rs.get("strike"))
        c = _enrich_leg(rs.get("call"), k, spot, True)
        p = _enrich_leg(rs.get("put"), k, spot, False)
        if not c and not p:
            continue
        if c:
            total_c_oi += c["oi"]
            total_c_oi_usd += c["oi_usd"]
            total_c_oi_chg += c["oi_chg_6h"]
            total_c_vol += c["volume"]
            net_gex_usd += c["gex_usd"]
            if c["oi"] > max_c_oi:
                max_c_oi = c["oi"]
                call_wall_row = c
            if c["delta"] is not None and c["mark_iv_pct"] is not None and k >= spot:
                dist = abs(c["delta"] - 0.25)
                if c_25_best is None or dist < c_25_best[0]:
                    c_25_best = (dist, c)
        if p:
            total_p_oi += p["oi"]
            total_p_oi_usd += p["oi_usd"]
            total_p_oi_chg += p["oi_chg_6h"]
            total_p_vol += p["volume"]
            net_gex_usd += p["gex_usd"]
            if p["oi"] > max_p_oi:
                max_p_oi = p["oi"]
                put_wall_row = p
            if p["delta"] is not None and p["mark_iv_pct"] is not None and k <= spot:
                dist = abs(p["delta"] - (-0.25))
                if p_25_best is None or dist < p_25_best[0]:
                    p_25_best = (dist, p)

        rows.append(
            {
                "strike": k,
                "distance_pct": round(((k - spot) / spot * 100.0) if spot > 0.0 else 0.0, 2),
                "is_atm": False,
                "tags": [],
                "call": c,
                "put": p,
            }
        )

    # Normalize OI bar percentages per side
    for r in rows:
        if r["call"] and max_c_oi > 0.0:
            r["call"]["oi_pct_of_max"] = round(r["call"]["oi"] / max_c_oi * 100.0, 1)
        if r["put"] and max_p_oi > 0.0:
            r["put"]["oi_pct_of_max"] = round(r["put"]["oi"] / max_p_oi * 100.0, 1)

    atm_k = _f(chain.get("atm_strike"))
    if atm_k <= 0.0 and rows and spot > 0.0:
        atm_k = min(rows, key=lambda r: abs(r["strike"] - spot))["strike"]
    atm_row = next((r for r in rows if abs(r["strike"] - atm_k) < 1e-6), None)
    if atm_row:
        atm_row["is_atm"] = True

    max_pain_k, max_pain_loss = compute_max_pain(rows)
    call_wall_k = call_wall_row["strike"] if call_wall_row and call_wall_row["oi"] > 0 else None
    put_wall_k = put_wall_row["strike"] if put_wall_row and put_wall_row["oi"] > 0 else None

    for r in rows:
        if max_pain_k is not None and abs(r["strike"] - max_pain_k) < 1e-6:
            r["tags"].append("MP")
        if call_wall_k is not None and abs(r["strike"] - call_wall_k) < 1e-6:
            r["tags"].append("CW")
        if put_wall_k is not None and abs(r["strike"] - put_wall_k) < 1e-6:
            r["tags"].append("PW")

    ac = (atm_row or {}).get("call") or {}
    ap = (atm_row or {}).get("put") or {}
    straddle_mark = _f(ac.get("mark")) + _f(ap.get("mark"))
    straddle_bid = _f(ac.get("bid")) + _f(ap.get("bid"))
    straddle_ask = _f(ac.get("ask")) + _f(ap.get("ask"))
    atm_ivs = [v for v in (ac.get("mark_iv_pct"), ap.get("mark_iv_pct")) if v is not None]
    atm_iv_pct = round(sum(atm_ivs) / len(atm_ivs), 2) if atm_ivs else None

    implied_move_pct = (straddle_mark / spot * 100.0) if (spot > 0.0 and straddle_mark > 0.0) else 0.0
    pcr_oi = round(total_p_oi / total_c_oi, 2) if total_c_oi > 0.0 else None
    pcr_vol = round(total_p_vol / total_c_vol, 2) if total_c_vol > 0.0 else None

    skew_25d_rr: Optional[float] = None
    butterfly_25d: Optional[float] = None
    if c_25_best and p_25_best:
        c25_iv = c_25_best[1]["mark_iv_pct"]
        p25_iv = p_25_best[1]["mark_iv_pct"]
        skew_25d_rr = round(p25_iv - c25_iv, 2)
        if atm_iv_pct is not None:
            butterfly_25d = round(0.5 * (p25_iv + c25_iv) - atm_iv_pct, 2)

    term_structure: List[Dict[str, Any]] = []
    ts_state = "FLAT"
    if products is not None and tickers is not None:
        term_structure, ts_state = _compute_term_structure(
            products, tickers, chain.get("expiries") or [], underlying, spot
        )

    # Chart series centered around ATM
    atm_idx = next((i for i, r in enumerate(rows) if r["is_atm"]), len(rows) // 2 if rows else 0)
    lo = max(0, atm_idx - 12)
    hi = min(len(rows), atm_idx + 13)
    oi_profile = [
        {
            "strike": r["strike"],
            "call_oi": (r["call"]["oi"] if r["call"] else 0.0),
            "put_oi": (r["put"]["oi"] if r["put"] else 0.0),
            "call_oi_chg_6h": (r["call"]["oi_chg_6h"] if r["call"] else 0.0),
            "put_oi_chg_6h": (r["put"]["oi_chg_6h"] if r["put"] else 0.0),
        }
        for r in rows[lo:hi]
    ]
    vol_smile = [
        {
            "strike": r["strike"],
            "call_iv_pct": r["call"]["mark_iv_pct"] if r["call"] else None,
            "put_iv_pct": r["put"]["mark_iv_pct"] if r["put"] else None,
            "call_delta": r["call"]["delta"] if r["call"] else None,
            "put_delta": r["put"]["delta"] if r["put"] else None,
        }
        for r in rows[lo:hi]
        if (r["call"] and r["call"]["mark_iv_pct"] is not None)
        or (r["put"] and r["put"]["mark_iv_pct"] is not None)
    ]

    sel_exp = chain.get("selected_expiry") or {}
    sd_bands = compute_sd_bands(
        daily_candles,
        spot=spot,
        dte_hours=_f(sel_exp.get("dte_hours")),
        lookback_days=sd_days,
        custom_dte_days=custom_dte_days,
    ) if daily_candles else None

    now_ist = datetime.datetime.fromtimestamp(time.time(), tz=IST_TZ).strftime("%d %b %H:%M:%S IST")
    return {
        "success": True,
        "updated_label": now_ist,
        "underlying": underlying,
        "underlyings": chain.get("underlyings") or ["BTC", "ETH", "XAUT"],
        "expiries": chain.get("expiries") or [],
        "bucket_counts": chain.get("bucket_counts") or {},
        "selected_expiry": chain.get("selected_expiry"),
        "contract_spec": chain.get("contract_spec") or {},
        "sd_bands": sd_bands,
        "summary": {
            "spot_price": round(spot, 2),
            "perp_mark": round(perp_mark, 2),
            "basis_usd": round(basis_usd, 2),
            "basis_pct": round(basis_pct, 3),
            "funding_rate_pct": round(funding_pct, 4) if funding_pct is not None else None,
            "atm_strike": atm_k,
            "atm_iv_pct": atm_iv_pct,
            "straddle_mark": round(straddle_mark, 2),
            "straddle_bid": round(straddle_bid, 2),
            "straddle_ask": round(straddle_ask, 2),
            "implied_move_usd": round(straddle_mark, 2),
            "implied_move_pct": round(implied_move_pct, 2),
            "expected_low": round(max(0.0, spot - straddle_mark), 1),
            "expected_high": round(spot + straddle_mark, 1),
            "total_call_oi": round(total_c_oi, 4),
            "total_put_oi": round(total_p_oi, 4),
            "total_call_oi_usd": round(total_c_oi_usd, 2),
            "total_put_oi_usd": round(total_p_oi_usd, 2),
            "total_call_oi_chg_6h": round(total_c_oi_chg, 2),
            "total_put_oi_chg_6h": round(total_p_oi_chg, 2),
            "total_call_vol": round(total_c_vol, 4),
            "total_put_vol": round(total_p_vol, 4),
            "pcr_oi": pcr_oi,
            "pcr_vol": pcr_vol,
            "max_pain_strike": max_pain_k,
            "max_pain_dist_pct": round(((max_pain_k - spot) / spot * 100.0), 2) if (max_pain_k and spot > 0) else None,
            "max_pain_loss": max_pain_loss,
            "call_wall": {
                "strike": call_wall_k,
                "oi": call_wall_row["oi"],
                "oi_usd": call_wall_row["oi_usd"],
                "dist_pct": round(((call_wall_k - spot) / spot * 100.0), 2) if (call_wall_k and spot > 0) else None,
            } if call_wall_k is not None else None,
            "put_wall": {
                "strike": put_wall_k,
                "oi": put_wall_row["oi"],
                "oi_usd": put_wall_row["oi_usd"],
                "dist_pct": round(((put_wall_k - spot) / spot * 100.0), 2) if (put_wall_k and spot > 0) else None,
            } if put_wall_k is not None else None,
            "skew_25d_rr": skew_25d_rr,
            "butterfly_25d": butterfly_25d,
            "call_25d_strike": c_25_best[1]["strike"] if c_25_best else None,
            "put_25d_strike": p_25_best[1]["strike"] if p_25_best else None,
            "net_gex_usd": round(net_gex_usd, 2),
            "gamma_regime": "LONG GAMMA (PINNING)" if net_gex_usd >= 0.0 else "SHORT GAMMA (VOLATILE)",
            "term_structure_state": ts_state,
        },
        "strikes": rows,
        "charts": {
            "oi_profile": oi_profile,
            "vol_smile": vol_smile,
            "term_structure": term_structure,
        },
    }


def build_options_dashboard(
    delta_client: Any,
    underlying: str = "BTC",
    expiry_bucket: Optional[str] = None,
    settlement_time: Optional[str] = None,
    force_refresh: bool = False,
    max_age: float = 0.9,
    sd_days: int = 14,
    custom_dte_days: Optional[float] = None,
) -> Dict[str, Any]:
    chain = delta_client.get_option_chain(
        underlying=underlying,
        expiry_bucket=expiry_bucket,
        settlement_time=settlement_time,
        force_refresh=force_refresh,
        max_age=max_age,
    )
    if not chain or not chain.get("success"):
        return {"success": False, "error": (chain or {}).get("error") or "Failed to load option chain"}
    products = delta_client.get_products()
    tickers = delta_client.get_tickers(force_refresh=False, max_age=max(max_age, 1.0))
    daily_candles = _get_cached_daily_candles(delta_client, underlying=underlying, limit=max(180, int(sd_days or 14) + 10))
    return analyze_option_chain_payload(
        chain,
        products=products,
        tickers=tickers,
        daily_candles=daily_candles,
        sd_days=sd_days,
        custom_dte_days=custom_dte_days,
    )
