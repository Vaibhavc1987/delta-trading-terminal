"""
2-Leg Options Straddle / Strangle Laddered Strategy Engine.

Strategy-Level Decision Rules (Combined Spread):
  - Supports 2-leg Straddle (ATM Call + ATM Put) and Strangle (OTM Call + OTM Put)
    across multiple expiries (0 DTE, 1 DTE, 2 DTE, Weekly, Monthly).
  - Supports BUY (Long) and SELL (Short) spread deployment; ALL orders execute at MARKET.
  - Entry Spread: optional initial combined spread condition (blank/0 = immediate Market on Start).
  - Ladder Tranches (1..N, default 3):
      * Tranche 1 enters on Start (or when live combined spread meets Entry Spread).
      * Subsequent tranches trigger on specified % correction in combined premium from
        the previous tranche's entry spread.
      * Exact Capital Allocation Formula:
          Tranche t allocates `current_available_funds / (N - entered_tranches)`
          (e.g., for 3 tranches: avail/3 -> avail/2 -> avail/1) for combined 2-leg premium cost.
      * Insufficient Funds Rule:
          If at any tranche (>= 2, once >= 1 tranche is already open) available funds are
          insufficient for even 1 combined spread lot, entries are IMMEDIATELY deemed COMPLETE
          and the strategy switches to exit monitoring (enabling SL!).
  - Exit & Risk Rules (Tracked on Combined Premium + Per-Tranche Level):
      * Profit Target (% or $ P&L): ACTIVE AT ANY TIME once >= 1 tranche is entered.
      * Stop Loss (% or $ P&L): LOCKED until ALL tranches are entered (or deemed complete
        due to insufficient funds). Once complete, SL is enabled automatically.
      * Force Exit: User can force-exit BOTH legs at Market at any time regardless of SL lock.
      * Start / Stop: User can Start, Stop/Pause, and Force Exit cleanly at any time.
"""

from __future__ import annotations

import calendar
import concurrent.futures
import datetime
import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple


IST_TZ = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def get_btc_session_info(now_ts: Optional[float] = None) -> Dict[str, Any]:
    """
    Bitcoin trading session on Delta Exchange India runs 5:30 PM IST -> 5:30 PM IST (12:00 UTC -> 12:00 UTC).
    Returns:
      - session_id: 'YYYY-MM-DD' of the active session's 5:30 PM IST start date
      - next_resume_ts: epoch seconds of the next trading session auto-start at 5:31 PM IST
      - next_resume_label: formatted IST label e.g. '19 Dec 17:31 IST'
    """
    ts = now_ts if now_ts is not None else time.time()
    dt_ist = datetime.datetime.fromtimestamp(ts, tz=IST_TZ)
    cutoff_today = dt_ist.replace(hour=17, minute=30, second=0, microsecond=0)
    if dt_ist >= cutoff_today:
        sess_start = cutoff_today
        next_resume = (cutoff_today + datetime.timedelta(days=1)).replace(hour=17, minute=31, second=0, microsecond=0)
    else:
        sess_start = cutoff_today - datetime.timedelta(days=1)
        next_resume = cutoff_today.replace(hour=17, minute=31, second=0, microsecond=0)
    return {
        "session_id": sess_start.strftime("%Y-%m-%d"),
        "next_resume_ts": int(next_resume.timestamp()),
        "next_resume_label": next_resume.strftime("%d %b %H:%M IST"),
    }


def format_minutes_to_12h(total_mins: int) -> str:
    """Format minutes since midnight (0..1439) into canonical 'hh:mm AM/PM'."""
    m_all = int(total_mins) % 1440
    h24, m = divmod(m_all, 60)
    ampm = "AM" if h24 < 12 else "PM"
    h12 = h24 % 12
    if h12 == 0:
        h12 = 12
    return f"{h12:02d}:{m:02d} {ampm}"


_TIME_12H_RE = re.compile(r"^\s*(\d{1,2})\s*:\s*(\d{2})\s*(AM|PM)\s*$", re.IGNORECASE)
_TIME_24H_RE = re.compile(r"^\s*(\d{1,2})\s*:\s*(\d{2})\s*$")


def parse_12h_time_to_minutes(raw: Any, default_mins: int = 30) -> Tuple[int, str]:
    """Parse a 12-hour 'hh:mm AM/PM' string (or 24-hour 'HH:MM' fallback) into (mins_since_midnight, canonical_12h)."""
    s = str(raw or "").strip()
    m12 = _TIME_12H_RE.match(s)
    if m12:
        hr = int(m12.group(1))
        mn = int(m12.group(2))
        ap = m12.group(3).upper()
        if 1 <= hr <= 12 and 0 <= mn <= 59:
            h24 = (0 if hr == 12 else hr) if ap == "AM" else (12 if hr == 12 else hr + 12)
            total = h24 * 60 + mn
            return total, format_minutes_to_12h(total)
    m24 = _TIME_24H_RE.match(s)
    if m24:
        h24 = int(m24.group(1))
        mn = int(m24.group(2))
        if 0 <= h24 <= 23 and 0 <= mn <= 59:
            total = h24 * 60 + mn
            return total, format_minutes_to_12h(total)
    d = int(default_mins) % 1440
    return d, format_minutes_to_12h(d)


def evaluate_schedule_window(
    now_ts: Optional[float],
    enabled: bool,
    start_str: str,
    stop_str: str,
    days_filter: str = "all",
) -> Dict[str, Any]:
    """Evaluate whether current IST time falls inside the configured 12-hour AM/PM Start..Stop window & day filter."""
    ts = now_ts if now_ts is not None else time.time()
    dt_ist = datetime.datetime.fromtimestamp(ts, tz=IST_TZ)
    cur_mins = dt_ist.hour * 60 + dt_ist.minute
    start_mins, start_canon = parse_12h_time_to_minutes(start_str, 30)
    stop_mins, stop_canon = parse_12h_time_to_minutes(stop_str, 810)

    df = str(days_filter or "all").strip().lower()
    if df not in ("all", "weekdays", "weekends"):
        df = "all"

    if start_mins == stop_mins:
        is_overnight = False
        duration_mins = 1440
        time_in_window = True
    elif start_mins < stop_mins:
        is_overnight = False
        duration_mins = stop_mins - start_mins
        time_in_window = start_mins <= cur_mins < stop_mins
    else:
        is_overnight = True
        duration_mins = (1440 - start_mins) + stop_mins
        time_in_window = (cur_mins >= start_mins) or (cur_mins < stop_mins)

    # For overnight windows (e.g. 11:00 PM -> 12:30 PM), evaluate the day filter against the session's START day
    # so a Friday-night weekday entry isn't prematurely cut off at Saturday 12:00 AM IST.
    if is_overnight and cur_mins < stop_mins:
        eff_dt_ist = dt_ist - datetime.timedelta(days=1)
    else:
        eff_dt_ist = dt_ist
    eff_wd = eff_dt_ist.weekday()
    session_date_ist = eff_dt_ist.strftime("%Y-%m-%d")

    if df == "weekdays":
        day_allowed = eff_wd < 5
    elif df == "weekends":
        day_allowed = eff_wd >= 5
    else:
        day_allowed = True

    in_window_raw = bool(time_in_window and day_allowed)
    in_window = True if (not enabled) else in_window_raw
    return {
        "enabled": bool(enabled),
        "start_time": start_canon,
        "stop_time": stop_canon,
        "start_mins": start_mins,
        "stop_mins": stop_mins,
        "cur_mins": cur_mins,
        "days": df,
        "day_allowed": day_allowed,
        "session_date_ist": session_date_ist,
        "today_ist_day": dt_ist.strftime("%a"),
        "now_ist_12h": dt_ist.strftime("%I:%M %p IST"),
        "in_window": in_window,
        "in_window_raw": in_window_raw,
        "is_overnight": is_overnight,
        "duration_mins": duration_mins,
    }


def default_dual_sessions() -> List[Dict[str, Any]]:
    """Default backtest-validated dual-session auto-switch schedule (IST)."""
    return [
        {
            "id": "long_us",
            "name": "LONG US BREAKOUT",
            "enabled": True,
            "start_time": "06:00 PM",
            "stop_time": "10:00 PM",
            "days": "weekdays",
            "exit_on_stop": True,
            "strategy_type": "strangle",
            "side": "buy",
            "expiry_bucket": "1dte",
            "otm_pct": 3.0,
            "wing_pct": 2.0,
            "ratio_mult": 2,
            "leverage": 1,
            "max_tranches": 1,
            "ladder_step_pct": 10.0,
            "tp_mode": "pct",
            "tp_value": 200.0,
            "sl_mode": "pct",
            "sl_value": 40.0,
            "tsl_enabled": True,
            "tsl_activate_pct": 45.0,
            "tsl_trail_pct": 18.0,
            "short_option_margin_roe": True,
            "auto_reenter": False,
        },
        {
            "id": "short_asia",
            "name": "SHORT OVERNIGHT THETA",
            "enabled": True,
            "start_time": "11:00 PM",
            "stop_time": "12:30 PM",
            "days": "all",
            "exit_on_stop": True,
            "strategy_type": "strangle",
            "side": "sell",
            "expiry_bucket": "1dte",
            "otm_pct": 3.0,
            "wing_pct": 2.0,
            "ratio_mult": 2,
            "leverage": 15,
            "max_tranches": 1,
            "ladder_step_pct": 10.0,
            "tp_mode": "pct",
            "tp_value": 70.0,
            "sl_mode": "pct",
            "sl_value": 50.0,
            "tsl_enabled": False,
            "tsl_activate_pct": 10.0,
            "tsl_trail_pct": 5.0,
            "short_option_margin_roe": False,
            "auto_reenter": False,
        },
    ]


def _normalize_dual_sessions(raw: Any) -> List[Dict[str, Any]]:
    defaults = default_dual_sessions()
    if not isinstance(raw, list) or not raw:
        return defaults
    by_id = {str(r.get("id") or "").strip(): r for r in raw if isinstance(r, dict)}
    out: List[Dict[str, Any]] = []
    for idx, d in enumerate(defaults):
        src = by_id.get(d["id"])
        if src is None and idx < len(raw) and isinstance(raw[idx], dict):
            src = raw[idx]
        merged = dict(d)
        if isinstance(src, dict):
            for k in d.keys():
                if k == "id" or k not in src or src[k] is None or src[k] == "":
                    continue
                v = src[k]
                if k in ("enabled", "exit_on_stop", "tsl_enabled", "short_option_margin_roe", "auto_reenter"):
                    merged[k] = v.strip().lower() in ("1", "true", "yes", "on") if isinstance(v, str) else bool(v)
                elif k in ("start_time", "stop_time"):
                    _, merged[k] = parse_12h_time_to_minutes(v, 1080 if k == "start_time" else 1320)
                elif k == "days":
                    dv = str(v).strip().lower()
                    merged[k] = dv if dv in ("all", "weekdays", "weekends") else d["days"]
                elif k == "expiry_bucket":
                    eb = str(v).strip().lower()
                    merged[k] = eb if eb in ("0dte", "1dte", "2dte", "weekly", "monthly", "perp") else d["expiry_bucket"]
                elif k in ("tp_mode", "sl_mode"):
                    merged[k] = "pnl" if str(v).strip().lower() == "pnl" else "pct"
                elif k in ("max_tranches", "ratio_mult", "leverage"):
                    try:
                        iv = int(round(float(v)))
                        if k == "max_tranches":
                            merged[k] = max(1, min(10, iv))
                        elif k == "ratio_mult":
                            merged[k] = max(2, min(3, iv))
                        else:
                            merged[k] = max(1, min(200, iv))
                    except (TypeError, ValueError):
                        pass
                elif k in ("otm_pct", "wing_pct", "ladder_step_pct", "tp_value", "sl_value", "tsl_activate_pct", "tsl_trail_pct"):
                    try:
                        fv = float(v)
                        if k == "otm_pct":
                            merged[k] = max(-30.0, min(30.0, fv))
                        elif k == "wing_pct":
                            merged[k] = max(0.5, min(20.0, fv))
                        elif k == "ladder_step_pct":
                            merged[k] = max(0.1, min(90.0, fv))
                        elif k in ("tp_value", "sl_value"):
                            merged[k] = max(0.0, fv)
                        elif k == "tsl_activate_pct":
                            merged[k] = max(0.0, min(500.0, fv))
                        elif k == "tsl_trail_pct":
                            merged[k] = max(0.5, min(100.0, fv))
                    except (TypeError, ValueError):
                        pass
                else:
                    merged[k] = str(v).strip()
        merged["strategy_type"], merged["side"] = normalize_strategy_type(merged.get("strategy_type", "strangle"), merged.get("side", "buy"))
        if merged["side"] == "buy" and merged["strategy_type"] not in ("future", *MULTI_LEG_TYPES):
            merged["leverage"] = 1
        if merged["strategy_type"] in ("straddle", "future", "iron_butterfly"):
            merged["otm_pct"] = 0.0
        elif merged["strategy_type"] in ("strangle", "iron_condor"):
            merged["otm_pct"] = max(0.5, min(30.0, float(merged["otm_pct"] or 2.0)))
        out.append(merged)
    return out


def evaluate_dual_schedule(
    now_ts: Optional[float],
    enabled: bool,
    sessions: List[Dict[str, Any]],
    completed_keys: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Evaluate dual-session schedule (e.g., LONG US 6PM–10PM Mon–Fri <-> SHORT Asia 11PM–12:30PM All Days)."""
    ts = now_ts if now_ts is not None else time.time()
    norm_sessions = _normalize_dual_sessions(sessions)
    ck = completed_keys or {}
    evals: List[Dict[str, Any]] = []
    active_sess: Optional[Dict[str, Any]] = None
    runnable_sess: Optional[Dict[str, Any]] = None

    for s in norm_sessions:
        ev = evaluate_schedule_window(ts, bool(s.get("enabled", True)), s["start_time"], s["stop_time"], s["days"])
        inst_key = f"{s['id']}:{ev['session_date_ist']}"
        done_today = bool(ck.get(s["id"]) == inst_key)
        entry = {
            **s,
            "in_window_raw": bool(s.get("enabled", True) and ev["in_window_raw"]),
            "day_allowed": ev["day_allowed"],
            "is_overnight": ev["is_overnight"],
            "duration_mins": ev["duration_mins"],
            "session_date_ist": ev["session_date_ist"],
            "instance_key": inst_key,
            "completed_today": done_today,
        }
        evals.append(entry)
        if entry["in_window_raw"] and active_sess is None:
            active_sess = entry
        if entry["in_window_raw"] and not done_today and runnable_sess is None:
            runnable_sess = entry

    # Compute the next chronological session start across the upcoming 7 days
    dt_ist = datetime.datetime.fromtimestamp(ts, tz=IST_TZ)
    next_sess: Optional[Dict[str, Any]] = None
    best_delta: Optional[float] = None
    for day_off in range(0, 8):
        base_d = (dt_ist + datetime.timedelta(days=day_off)).date()
        wd = base_d.weekday()
        for s in evals:
            if not s.get("enabled", True):
                continue
            df = s["days"]
            if df == "weekdays" and wd >= 5:
                continue
            if df == "weekends" and wd < 5:
                continue
            s_mins, _ = parse_12h_time_to_minutes(s["start_time"], 1080)
            sh, sm = divmod(s_mins, 60)
            cand_dt = datetime.datetime(base_d.year, base_d.month, base_d.day, sh, sm, 0, tzinfo=IST_TZ)
            delta_s = cand_dt.timestamp() - ts
            if delta_s > 0 and (best_delta is None or delta_s < best_delta):
                best_delta = delta_s
                next_sess = {
                    "id": s["id"],
                    "name": s["name"],
                    "side": s["side"],
                    "strategy_type": s["strategy_type"],
                    "start_time": s["start_time"],
                    "stop_time": s["stop_time"],
                    "days": s["days"],
                    "start_ts": int(cand_dt.timestamp()),
                    "start_label": cand_dt.strftime("%a %I:%M %p IST"),
                }

    return {
        "enabled": bool(enabled),
        "now_ist_12h": dt_ist.strftime("%I:%M %p IST"),
        "active_session": active_sess,
        "runnable_session": runnable_sess,
        "next_session": next_sess,
        "sessions": evals,
    }


def classify_expiry_bucket(settlement_iso: str, now_utc: Optional[datetime.datetime] = None) -> Dict[str, Any]:
    """Classify a Delta Exchange ISO settlement_time into 0dte / 1dte / 2dte / weekly / monthly."""
    now = now_utc or datetime.datetime.utcnow()
    try:
        dt = datetime.datetime.strptime(settlement_iso[:19], "%Y-%m-%dT%H:%M:%S")
    except Exception:
        return {
            "settlement_time": settlement_iso,
            "dte_hours": 9999.0,
            "dte_days": 999,
            "bucket": "weekly",
            "buckets": ["weekly"],
            "label": settlement_iso,
            "expiry_code": "",
        }

    delta_sec = max(0.0, (dt - now).total_seconds())
    dte_hours = delta_sec / 3600.0
    dte_days = int(dte_hours // 24.0)

    # Check if Friday & last Friday of month (monthly expiry on Delta Exchange)
    is_friday = dt.weekday() == 4
    last_day = calendar.monthrange(dt.year, dt.month)[1]
    is_last_friday = is_friday and (dt.day + 7 > last_day)

    buckets: List[str] = []
    if dte_hours <= 24.0:
        primary = "0dte"
        buckets.append("0dte")
    elif dte_hours <= 48.0:
        primary = "1dte"
        buckets.append("1dte")
    elif dte_hours <= 72.0:
        primary = "2dte"
        buckets.append("2dte")
    elif is_last_friday:
        primary = "monthly"
        buckets.append("monthly")
    else:
        primary = "weekly"
        buckets.append("weekly")

    # Also tag Friday expiries as weekly/monthly so filtering by Weekly or Monthly always finds a match
    if is_last_friday and "monthly" not in buckets:
        buckets.append("monthly")
    if is_friday and not is_last_friday and "weekly" not in buckets:
        buckets.append("weekly")

    ist_dt = dt + datetime.timedelta(hours=5, minutes=30)
    tag_map = {"0dte": "0 DTE", "1dte": "1 DTE", "2dte": "2 DTE", "weekly": "WEEKLY", "monthly": "MONTHLY"}
    time_rem = f"{int(dte_hours)}h" if dte_hours < 48 else f"{int(round(dte_hours / 24.0))}d"
    label = f"{tag_map.get(primary, primary.upper())} · {ist_dt.strftime('%d %b %H:%M IST')} ({time_rem})"
    expiry_code = dt.strftime("%d%m%y")

    return {
        "settlement_time": settlement_iso,
        "expiry_ts": int((dt - datetime.datetime(1970, 1, 1)).total_seconds()),
        "dte_hours": round(dte_hours, 2),
        "dte_days": dte_days,
        "bucket": primary,
        "buckets": buckets,
        "label": label,
        "expiry_code": expiry_code,
    }


MULTI_LEG_TYPES: Tuple[str, ...] = (
    "vertical_call",
    "vertical_put",
    "iron_condor",
    "iron_butterfly",
    "ratio_call",
    "ratio_put",
)


def _normalize_leg_dict(raw: Dict[str, Any], idx: int = 0) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    sym = str(raw.get("symbol") or "").strip().upper()
    role = str(raw.get("role") or ("call" if sym.startswith("C-") else ("put" if sym.startswith("P-") else "call"))).strip().lower()
    if role not in ("call", "put", "future"):
        role = "call"
    side = "sell" if str(raw.get("side") or "buy").strip().lower() == "sell" else "buy"
    try:
        strike = max(0.0, float(raw.get("strike") or 0.0))
    except (TypeError, ValueError):
        strike = 0.0
    try:
        qty_mult = max(1, min(5, int(round(float(raw.get("qty_mult") or 1)))))
    except (TypeError, ValueError):
        qty_mult = 1
    leg_id = str(raw.get("id") or f"leg_{idx + 1}").strip()
    label = str(raw.get("label") or f"{'CE' if role == 'call' else ('PE' if role == 'put' else 'FUT')} {idx + 1}").strip()
    return {
        "id": leg_id,
        "role": role,
        "label": label,
        "symbol": sym,
        "strike": strike,
        "side": side,
        "qty_mult": qty_mult,
    }


def normalize_strategy_type(raw_type: str, raw_side: str = "") -> Tuple[str, str]:
    """Normalize strategy aliases into canonical (strategy_type, side).
    Canonical strategy_type:
      'straddle' | 'strangle' | 'call' | 'put' | 'future' |
      'vertical_call' | 'vertical_put' | 'iron_condor' | 'iron_butterfly' | 'ratio_call' | 'ratio_put'.
    """
    st = str(raw_type or "straddle").strip().lower().replace(" ", "_")
    sd = "sell" if str(raw_side or "").strip().lower() == "sell" else "buy"
    if st in ("long_future", "long-future", "buy_future", "long_fut"):
        return "future", "buy"
    if st in ("short_future", "short-future", "sell_future", "short_fut"):
        return "future", "sell"
    if st in ("future", "fut", "perp", "perpetual"):
        return "future", sd
    if st in ("long_call", "long-call", "buy_call"):
        return "call", "buy"
    if st in ("short_call", "short-call", "sell_call"):
        return "call", "sell"
    if st in ("long_put", "long-put", "buy_put"):
        return "put", "buy"
    if st in ("short_put", "short-put", "sell_put"):
        return "put", "sell"
    if st in ("call", "ce", "single_call"):
        return "call", sd
    if st in ("put", "pe", "single_put"):
        return "put", sd
    if st in ("bull_call", "bull_call_spread", "bull-call"):
        return "vertical_call", "buy"
    if st in ("bear_call", "bear_call_spread", "bear-call"):
        return "vertical_call", "sell"
    if st in ("vertical_call", "vertical-call", "call_spread"):
        return "vertical_call", sd
    if st in ("bear_put", "bear_put_spread", "bear-put"):
        return "vertical_put", "buy"
    if st in ("bull_put", "bull_put_spread", "bull-put"):
        return "vertical_put", "sell"
    if st in ("vertical_put", "vertical-put", "put_spread"):
        return "vertical_put", sd
    if st in ("short_condor", "short_iron_condor", "credit_condor"):
        return "iron_condor", "sell"
    if st in ("long_condor", "long_iron_condor", "debit_condor"):
        return "iron_condor", "buy"
    if st in ("iron_condor", "iron-condor", "condor"):
        return "iron_condor", sd
    if st in ("short_butterfly", "short_iron_butterfly", "short_iron_fly", "credit_butterfly"):
        return "iron_butterfly", "sell"
    if st in ("long_butterfly", "long_iron_butterfly", "long_iron_fly", "debit_butterfly"):
        return "iron_butterfly", "buy"
    if st in ("iron_butterfly", "iron-butterfly", "butterfly", "iron_fly", "iron-fly"):
        return "iron_butterfly", sd
    if st in ("call_backspread", "call-backspread", "long_ratio_call"):
        return "ratio_call", "buy"
    if st in ("ratio_call", "ratio-call", "call_ratio", "call_ratio_spread"):
        return "ratio_call", sd
    if st in ("put_backspread", "put-backspread", "long_ratio_put"):
        return "ratio_put", "buy"
    if st in ("ratio_put", "ratio-put", "put_ratio", "put_ratio_spread"):
        return "ratio_put", sd
    if st == "strangle":
        return "strangle", sd
    return "straddle", sd


UPCOMING_RULE_FIELDS = (
    "entry_spread",
    "max_tranches",
    "ladder_step_pct",
    "tp_mode",
    "tp_value",
    "sl_mode",
    "sl_value",
    "tsl_enabled",
    "tsl_activate_pct",
    "tsl_trail_pct",
    "price_source",
)

_FLOAT_RULE_FIELDS = (
    "entry_spread",
    "ladder_step_pct",
    "tp_value",
    "sl_value",
    "tsl_activate_pct",
    "tsl_trail_pct",
)


def _normalize_rule_field(key: str, val: Any) -> Tuple[bool, Any]:
    """Normalize and clamp a single editable strategy rule field. Returns (ok, normalized_value)."""
    if key in ("tp_mode", "sl_mode"):
        return True, ("pnl" if str(val).strip().lower() == "pnl" else "pct")
    if key == "price_source":
        return True, ("ltp" if str(val).strip().lower() == "ltp" else "bid_ask")
    if key in ("tsl_enabled", "auto_resume_next_session", "fee_adjust_pnl", "short_option_margin_roe", "schedule_enabled", "schedule_exit_on_stop"):
        if isinstance(val, str):
            return True, val.strip().lower() in ("1", "true", "yes", "on")
        return True, bool(val)
    if key == "schedule_start_time":
        _, canon = parse_12h_time_to_minutes(val, 30)
        return True, canon
    if key == "schedule_stop_time":
        _, canon = parse_12h_time_to_minutes(val, 810)
        return True, canon
    if key == "schedule_days":
        dv = str(val or "all").strip().lower()
        return True, (dv if dv in ("all", "weekdays", "weekends") else "all")
    try:
        if key == "entry_spread":
            return True, max(0.0, float(val))
        if key == "max_tranches":
            return True, max(1, min(10, int(round(float(val)))))
        if key == "ladder_step_pct":
            return True, max(0.1, min(90.0, float(val)))
        if key in ("tp_value", "sl_value"):
            return True, max(0.0, float(val))
        if key == "tsl_activate_pct":
            return True, max(0.0, min(500.0, float(val)))
        if key == "tsl_trail_pct":
            return True, max(0.5, min(100.0, float(val)))
        if key == "max_session_sls":
            return True, max(0, min(20, int(round(float(val)))))
        if key == "expiry_cutoff_mins":
            return True, max(15, min(360, int(round(float(val)))))
        if key == "emergency_sl_pct":
            return True, max(0.0, min(200.0, float(val)))
    except (TypeError, ValueError):
        return False, None
    return False, None


def _rule_values_equal(key: str, a: Any, b: Any) -> bool:
    if key in _FLOAT_RULE_FIELDS:
        try:
            return abs(float(a) - float(b)) <= 1e-9
        except (TypeError, ValueError):
            return a == b
    return a == b


@dataclass
class OptionsStrategyConfig:
    mode: str = "paper"                  # "paper" | "live"
    underlying: str = "BTC"              # "BTC" | "ETH" | "XAUT"
    strategy_type: str = "straddle"      # "straddle" | "strangle" | "call" | "put" | "future"
    side: str = "buy"                    # "buy" | "sell"
    expiry_bucket: str = "0dte"          # "0dte" | "1dte" | "2dte" | "weekly" | "monthly" | "perp"
    settlement_time: str = ""            # Exact ISO settlement_time from Delta contract spec
    future_symbol: str = ""              # Perpetual future symbol (e.g. BTCUSD) when strategy_type == "future"
    call_symbol: str = ""
    put_symbol: str = ""
    call_strike: float = 0.0
    put_strike: float = 0.0
    contract_value: float = 0.001
    tick_size: float = 0.1
    initial_margin_pct: float = 2.0      # Used as fallback if leverage not specified
    leverage: int = 100                  # Shorting leverage (1x..200x, capped by contract max_leverage; BUY always 1x)
    entry_spread: float = 0.0            # 0 = immediate Market on Start; >0 = wait for combined spread threshold
    max_tranches: int = 3                # Flexible 1..10
    ladder_step_pct: float = 10.0        # % premium correction from previous tranche entry to trigger next tranche
    tp_mode: str = "pct"                 # "pct" | "pnl"
    tp_value: float = 20.0               # % or USD P&L target (active anytime >= 1 tranche open)
    sl_mode: str = "pct"                 # "pct" | "pnl"
    sl_value: float = 25.0               # % or USD P&L stop loss (ONLY active once all tranches filled / funds complete)
    fee_buffer_pct: float = 2.0          # Slippage cushion on base premium/margin (0 = exact zero-fee mode)
    taker_commission_rate: float = 0.00015  # Delta India option taker commission rate on notional
    auto_reenter: bool = True            # Re-enter fresh strategy at prevailing underlying rate after TP/SL exit while in START mode
    otm_pct: float = 0.0                 # Strike offset % (0 = ATM, >0 = OTM, <0 = ITM for single-leg Call/Put)
    reenter_strategy_type: str = ""      # Optional next-cycle override ("straddle"|"strangle"|"call"|"put") queued while active
    reenter_otm_pct: Optional[float] = None  # Optional next-cycle OTM% override (None = use otm_pct)
    reenter_side: str = ""               # Optional next-cycle direction override ("buy"|"sell") queued while a cycle is active
    reenter_expiry_bucket: str = ""      # Optional next-cycle expiry bucket override queued while a cycle is active
    reenter_underlying: str = ""         # Optional next-cycle underlying asset override queued while a cycle is active
    price_source: str = "bid_ask"        # "bid_ask" (Ask for Buy, Bid for Sell) | "ltp" (Last Traded Price)
    tsl_enabled: bool = False            # Trailing SL: locks profit on pullback once strategy reaches +tsl_activate_pct%
    tsl_activate_pct: float = 10.0       # Profit % threshold to arm Trailing SL (0 = immediate on profit)
    tsl_trail_pct: float = 5.0           # Pullback % behind Peak Profit % to trigger Trailing SL exit
    max_session_sls: int = 0             # Max Stop Losses allowed per 5:30 PM–5:30 PM IST BTC session (0 = Unlimited)
    auto_resume_next_session: bool = True  # Auto-start fresh next session at 5:31 PM IST after hitting max_session_sls
    fee_adjust_pnl: bool = True          # Deduct estimated Delta India RT taker fee + 18% GST from live PnL & TSL floor
    short_option_margin_roe: bool = True # Use posted short-option margin as ROE% denominator instead of raw premium
    expiry_cutoff_mins: int = 120        # Safety cutoff (min) before expiry: blocks T1, laddering & re-entry (15..360)
    emergency_sl_pct: float = 60.0       # Hard max-loss kill-switch active EVEN while entries_complete=False (0 = Off)
    schedule_enabled: bool = False       # Enable toggleable Start/Stop IST trading time window (12hr AM/PM)
    schedule_start_time: str = "12:30 AM"  # Window start time (IST, 12-hour AM/PM)
    schedule_stop_time: str = "01:30 PM"   # Window stop time (IST, 12-hour AM/PM)
    schedule_days: str = "all"           # "all" | "weekdays" | "weekends"
    schedule_exit_on_stop: bool = True   # Exit open positions at Market at Stop Time (False = hold for TP/SL, block new entries)
    dual_schedule_enabled: bool = False  # Auto-rotate between 2 configured time-window sessions (e.g. LONG 6PM–10PM <-> SHORT 11PM–12:30PM)
    dual_sessions: List[Dict[str, Any]] = field(default_factory=default_dual_sessions)
    legs: List[Dict[str, Any]] = field(default_factory=list)  # Normalized multi-leg definitions for MULTI_LEG_TYPES
    wing_pct: float = 2.0                # Wing width % for vertical/condor/butterfly/ratio spreads (0.5..20)
    ratio_mult: int = 2                  # Ratio multiplier for ratio_call/ratio_put (2..3)
    reenter_wing_pct: Optional[float] = None
    reenter_ratio_mult: Optional[int] = None
    next_rules: Dict[str, Any] = field(default_factory=dict)  # Queued rule overrides for upcoming cycle only

    def resolved_upcoming_rules(self) -> Dict[str, Any]:
        return {
            k: (self.next_rules[k] if k in self.next_rules else getattr(self, k))
            for k in UPCOMING_RULE_FIELDS
        }

    def upcoming_rules_diff_count(self) -> int:
        count = 0
        for k in UPCOMING_RULE_FIELDS:
            if k in self.next_rules and not _rule_values_equal(k, self.next_rules[k], getattr(self, k)):
                count += 1
        return count

    @property
    def is_multi_leg(self) -> bool:
        return self.strategy_type in MULTI_LEG_TYPES

    def resolved_legs(self) -> List[Dict[str, Any]]:
        if self.is_multi_leg and self.legs:
            return list(self.legs)
        if self.is_future:
            return [{
                "id": "fut",
                "role": "future",
                "label": "FUT",
                "symbol": self.future_symbol,
                "strike": 0.0,
                "side": self.side,
                "qty_mult": 1,
            }]
        out: List[Dict[str, Any]] = []
        if self.has_call and self.call_symbol:
            out.append({
                "id": "call",
                "role": "call",
                "label": "CE",
                "symbol": self.call_symbol,
                "strike": self.call_strike,
                "side": self.side,
                "qty_mult": 1,
            })
        if self.has_put and self.put_symbol:
            out.append({
                "id": "put",
                "role": "put",
                "label": "PE",
                "symbol": self.put_symbol,
                "strike": self.put_strike,
                "side": self.side,
                "qty_mult": 1,
            })
        return out

    @property
    def has_short_leg(self) -> bool:
        if self.is_multi_leg:
            return any(l.get("side") == "sell" for l in self.legs) if self.legs else True
        return self.side == "sell"

    @property
    def has_call(self) -> bool:
        if self.is_multi_leg:
            return any(l.get("role") == "call" for l in self.legs)
        return self.strategy_type in ("straddle", "strangle", "call")

    @property
    def has_put(self) -> bool:
        if self.is_multi_leg:
            return any(l.get("role") == "put" for l in self.legs)
        return self.strategy_type in ("straddle", "strangle", "put")

    @property
    def is_future(self) -> bool:
        return self.strategy_type == "future"

    @property
    def has_future(self) -> bool:
        return self.strategy_type == "future"

    @property
    def is_single_leg(self) -> bool:
        return self.strategy_type in ("call", "put", "future")

    @property
    def leg_count(self) -> int:
        if self.is_multi_leg:
            return max(2, len(self.legs))
        return 1 if self.is_single_leg else 2

    def active_symbols(self) -> List[str]:
        if self.is_multi_leg:
            syms: List[str] = []
            for l in self.legs:
                s = str(l.get("symbol") or "").strip()
                if s and s not in syms:
                    syms.append(s)
            return syms
        if self.is_future:
            return [self.future_symbol] if self.future_symbol else []
        syms = []
        if self.has_call and self.call_symbol:
            syms.append(self.call_symbol)
        if self.has_put and self.put_symbol:
            syms.append(self.put_symbol)
        return syms

    def strategy_label(self) -> str:
        if self.is_multi_leg:
            st = self.strategy_type
            sd = self.side
            rm = max(2, min(3, int(self.ratio_mult or 2)))
            if st == "vertical_call":
                return "BULL CALL SPREAD" if sd == "buy" else "BEAR CALL SPREAD"
            if st == "vertical_put":
                return "BEAR PUT SPREAD" if sd == "buy" else "BULL PUT SPREAD"
            if st == "iron_condor":
                return "LONG IRON CONDOR" if sd == "buy" else "IRON CONDOR"
            if st == "iron_butterfly":
                return "LONG IRON BUTTERFLY" if sd == "buy" else "IRON BUTTERFLY"
            if st == "ratio_call":
                return f"CALL BACKSPREAD 1x{rm}" if sd == "buy" else f"CALL RATIO 1x{rm}"
            if st == "ratio_put":
                return f"PUT BACKSPREAD 1x{rm}" if sd == "buy" else f"PUT RATIO 1x{rm}"
        if self.is_future:
            return "LONG FUTURE" if self.side == "buy" else "SHORT FUTURE"
        if self.strategy_type == "call":
            return "LONG CALL" if self.side == "buy" else "SHORT CALL"
        if self.strategy_type == "put":
            return "LONG PUT" if self.side == "buy" else "SHORT PUT"
        return f"{self.side.upper()} {self.strategy_type.upper()}"

    def contracts_label(self) -> str:
        if self.is_multi_leg and self.legs:
            parts = []
            for l in self.legs:
                sgn = "+" if l.get("side") == "buy" else "-"
                q = int(l.get("qty_mult") or 1)
                parts.append(f"{sgn}{q} {l.get('symbol')}")
            return " ".join(parts)
        return " + ".join(self.active_symbols())

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "OptionsStrategyConfig":
        cfg = cls()
        if not data:
            return cfg
        for k, v in data.items():
            if k in ("next_rules", "legs", "dual_sessions"):
                continue
            if hasattr(cfg, k) and v is not None and v != "":
                if k in ("reenter_otm_pct", "reenter_wing_pct"):
                    try:
                        setattr(cfg, k, float(v))
                    except (TypeError, ValueError):
                        setattr(cfg, k, None)
                    continue
                if k == "reenter_ratio_mult":
                    try:
                        setattr(cfg, k, max(2, min(3, int(round(float(v))))))
                    except (TypeError, ValueError):
                        setattr(cfg, k, None)
                    continue
                ft = type(getattr(cfg, k))
                if ft is bool:
                    if isinstance(v, str):
                        setattr(cfg, k, v.strip().lower() in ("1", "true", "yes", "on"))
                    else:
                        setattr(cfg, k, bool(v))
                elif ft is int:
                    setattr(cfg, k, int(round(float(v))))
                elif ft is float:
                    setattr(cfg, k, float(v))
                else:
                    setattr(cfg, k, str(v).strip())
        cfg.mode = "live" if cfg.mode.lower() == "live" else "paper"
        cfg.underlying = cfg.underlying.upper() or "BTC"
        raw_st = str(data.get("strategy_type") or cfg.strategy_type or "straddle")
        raw_sd = str(data.get("side") or cfg.side or "buy")
        cfg.strategy_type, cfg.side = normalize_strategy_type(raw_st, raw_sd)
        raw_legs = data.get("legs")
        norm_legs: List[Dict[str, Any]] = []
        if isinstance(raw_legs, list):
            for idx, rl in enumerate(raw_legs):
                nl = _normalize_leg_dict(rl, idx)
                if nl:
                    norm_legs.append(nl)
        if cfg.is_multi_leg:
            cfg.legs = norm_legs
            cfg.future_symbol = ""
            cfg.call_symbol = ""
            cfg.put_symbol = ""
            cfg.call_strike = 0.0
            cfg.put_strike = 0.0
            cfg.expiry_bucket = cfg.expiry_bucket.lower()
        elif cfg.is_future:
            cfg.legs = []
            cfg.call_symbol = ""
            cfg.put_symbol = ""
            cfg.call_strike = 0.0
            cfg.put_strike = 0.0
            cfg.settlement_time = ""
            cfg.otm_pct = 0.0
            cfg.future_symbol = (cfg.future_symbol or f"{cfg.underlying}USD").upper()
            cfg.expiry_bucket = "perp"
        else:
            cfg.legs = []
            cfg.future_symbol = ""
            if not cfg.has_call:
                cfg.call_symbol = ""
                cfg.call_strike = 0.0
            if not cfg.has_put:
                cfg.put_symbol = ""
                cfg.put_strike = 0.0
            cfg.expiry_bucket = cfg.expiry_bucket.lower()
        cfg.wing_pct = max(0.5, min(20.0, float(cfg.wing_pct if cfg.wing_pct is not None else 2.0)))
        cfg.ratio_mult = max(2, min(3, int(round(float(cfg.ratio_mult if cfg.ratio_mult is not None else 2)))))
        cfg.max_tranches = max(1, min(10, cfg.max_tranches))
        cfg.ladder_step_pct = max(0.1, min(90.0, cfg.ladder_step_pct))
        cfg.entry_spread = max(0.0, cfg.entry_spread)
        cfg.tp_mode = "pnl" if cfg.tp_mode.lower() == "pnl" else "pct"
        cfg.sl_mode = "pnl" if cfg.sl_mode.lower() == "pnl" else "pct"
        cfg.tp_value = max(0.0, cfg.tp_value)
        cfg.sl_value = max(0.0, cfg.sl_value)
        cfg.fee_buffer_pct = max(0.0, min(10.0, cfg.fee_buffer_pct))
        cfg.taker_commission_rate = max(0.0, min(0.01, float(cfg.taker_commission_rate or 0.0)))
        cfg.contract_value = max(1e-6, cfg.contract_value)
        cfg.leverage = max(1, min(200, int(cfg.leverage or 100)))
        if cfg.side == "buy" and not cfg.is_future and not cfg.has_short_leg:
            cfg.leverage = 1
        if cfg.strategy_type in ("straddle", "iron_butterfly") or cfg.is_future:
            cfg.otm_pct = 0.0
        elif cfg.strategy_type == "strangle":
            cfg.otm_pct = max(0.0, min(30.0, float(cfg.otm_pct)))
            if cfg.otm_pct <= 0.0:
                if cfg.call_strike > 0 and cfg.put_strike > 0 and abs(cfg.call_strike - cfg.put_strike) > 1e-6:
                    mid = 0.5 * (cfg.call_strike + cfg.put_strike)
                    cfg.otm_pct = round(max(0.5, min(30.0, abs(cfg.call_strike - cfg.put_strike) / (2.0 * mid) * 100.0)), 2)
                else:
                    cfg.otm_pct = 2.0
        elif cfg.strategy_type == "iron_condor":
            cfg.otm_pct = max(0.5, min(30.0, float(cfg.otm_pct or 2.0)))
        else:
            cfg.otm_pct = max(-30.0, min(30.0, float(cfg.otm_pct)))
        rs = str(cfg.reenter_side or "").strip().lower()
        cfg.reenter_side = rs if rs in ("buy", "sell") else ""
        rt_raw = str(cfg.reenter_strategy_type or "").strip().lower().replace(" ", "_")
        valid_rt = (
            "straddle", "strangle", "call", "ce", "put", "pe",
            "long_call", "short_call", "long_put", "short_put",
            "long-call", "short-call", "long-put", "short-put",
            "buy_call", "sell_call", "buy_put", "sell_put",
            "single_call", "single_put",
            "future", "fut", "perp", "perpetual",
            "long_future", "short_future", "long-future", "short-future",
            "buy_future", "sell_future", "long_fut", "short_fut",
            "vertical_call", "vertical-call", "call_spread", "bull_call", "bull_call_spread", "bull-call", "bear_call", "bear_call_spread", "bear-call",
            "vertical_put", "vertical-put", "put_spread", "bear_put", "bear_put_spread", "bear-put", "bull_put", "bull_put_spread", "bull-put",
            "iron_condor", "iron-condor", "condor", "short_condor", "short_iron_condor", "credit_condor", "long_condor", "long_iron_condor", "debit_condor",
            "iron_butterfly", "iron-butterfly", "butterfly", "iron_fly", "iron-fly", "short_butterfly", "short_iron_butterfly", "short_iron_fly", "credit_butterfly", "long_butterfly", "long_iron_butterfly", "long_iron_fly", "debit_butterfly",
            "ratio_call", "ratio-call", "call_ratio", "call_ratio_spread", "call_backspread", "call-backspread", "long_ratio_call",
            "ratio_put", "ratio-put", "put_ratio", "put_ratio_spread", "put_backspread", "put-backspread", "long_ratio_put",
        )
        side_rt = (
            "long_call", "short_call", "long_put", "short_put",
            "long-call", "short-call", "long-put", "short-put",
            "buy_call", "sell_call", "buy_put", "sell_put",
            "long_future", "short_future", "long-future", "short-future",
            "buy_future", "sell_future", "long_fut", "short_fut",
            "bull_call", "bull_call_spread", "bull-call", "bear_call", "bear_call_spread", "bear-call",
            "bear_put", "bear_put_spread", "bear-put", "bull_put", "bull_put_spread", "bull-put",
            "short_condor", "short_iron_condor", "credit_condor", "long_condor", "long_iron_condor", "debit_condor",
            "short_butterfly", "short_iron_butterfly", "short_iron_fly", "credit_butterfly", "long_butterfly", "long_iron_butterfly", "long_iron_fly", "debit_butterfly",
            "call_backspread", "call-backspread", "long_ratio_call",
            "put_backspread", "put-backspread", "long_ratio_put",
        )
        if rt_raw:
            rt_norm, rt_side = normalize_strategy_type(rt_raw, cfg.reenter_side or cfg.side)
            if rt_raw in valid_rt:
                cfg.reenter_strategy_type = rt_norm
                if rt_raw in side_rt and not data.get("reenter_side"):
                    cfg.reenter_side = rt_side
            else:
                cfg.reenter_strategy_type = ""
        else:
            cfg.reenter_strategy_type = ""
        if cfg.reenter_otm_pct is not None:
            target_st = cfg.reenter_strategy_type or cfg.strategy_type
            if target_st in ("straddle", "strangle") and float(cfg.reenter_otm_pct) < 0.0:
                cfg.reenter_otm_pct = None
            else:
                cfg.reenter_otm_pct = max(-30.0, min(30.0, float(cfg.reenter_otm_pct)))
        rb = str(cfg.reenter_expiry_bucket or "").strip().lower()
        cfg.reenter_expiry_bucket = rb if rb in ("0dte", "1dte", "2dte", "weekly", "monthly", "perp") else ""
        ru = str(cfg.reenter_underlying or "").strip().upper()
        cfg.reenter_underlying = ru if ru in ("BTC", "ETH", "XAUT") else ""
        cfg.price_source = "ltp" if str(cfg.price_source).strip().lower() == "ltp" else "bid_ask"
        cfg.tsl_activate_pct = max(0.0, min(500.0, float(cfg.tsl_activate_pct)))
        cfg.tsl_trail_pct = max(0.5, min(100.0, float(cfg.tsl_trail_pct)))
        cfg.max_session_sls = max(0, min(20, int(cfg.max_session_sls or 0)))
        cfg.expiry_cutoff_mins = max(15, min(360, int(round(float(cfg.expiry_cutoff_mins if cfg.expiry_cutoff_mins is not None else 120)))))
        cfg.emergency_sl_pct = max(0.0, min(200.0, float(cfg.emergency_sl_pct if cfg.emergency_sl_pct is not None else 60.0)))
        cfg.fee_adjust_pnl = bool(cfg.fee_adjust_pnl)
        cfg.short_option_margin_roe = bool(cfg.short_option_margin_roe)
        cfg.schedule_enabled = bool(cfg.schedule_enabled)
        cfg.schedule_exit_on_stop = bool(cfg.schedule_exit_on_stop)
        cfg.dual_schedule_enabled = bool(cfg.dual_schedule_enabled)
        cfg.dual_sessions = _normalize_dual_sessions(data.get("dual_sessions"))
        if cfg.dual_schedule_enabled:
            cfg.schedule_enabled = True
        sd_norm = str(cfg.schedule_days or "all").strip().lower()
        cfg.schedule_days = sd_norm if sd_norm in ("all", "weekdays", "weekends") else "all"
        _, cfg.schedule_start_time = parse_12h_time_to_minutes(cfg.schedule_start_time, 30)
        _, cfg.schedule_stop_time = parse_12h_time_to_minutes(cfg.schedule_stop_time, 810)
        raw_nr = data.get("next_rules")
        parsed_nr: Dict[str, Any] = {}
        if isinstance(raw_nr, dict):
            for rk, rv in raw_nr.items():
                if rk in UPCOMING_RULE_FIELDS and rv is not None and rv != "":
                    ok, norm_v = _normalize_rule_field(rk, rv)
                    if ok:
                        parsed_nr[rk] = norm_v
        cfg.next_rules = parsed_nr
        return cfg

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "underlying": self.underlying,
            "strategy_type": self.strategy_type,
            "side": self.side,
            "expiry_bucket": self.expiry_bucket,
            "settlement_time": self.settlement_time,
            "future_symbol": self.future_symbol,
            "call_symbol": self.call_symbol,
            "put_symbol": self.put_symbol,
            "call_strike": self.call_strike,
            "put_strike": self.put_strike,
            "contract_value": self.contract_value,
            "tick_size": self.tick_size,
            "initial_margin_pct": self.initial_margin_pct,
            "leverage": self.leverage,
            "entry_spread": self.entry_spread,
            "max_tranches": self.max_tranches,
            "ladder_step_pct": self.ladder_step_pct,
            "tp_mode": self.tp_mode,
            "tp_value": self.tp_value,
            "sl_mode": self.sl_mode,
            "sl_value": self.sl_value,
            "fee_buffer_pct": self.fee_buffer_pct,
            "taker_commission_rate": self.taker_commission_rate,
            "auto_reenter": self.auto_reenter,
            "otm_pct": self.otm_pct,
            "reenter_strategy_type": self.reenter_strategy_type,
            "reenter_otm_pct": self.reenter_otm_pct,
            "reenter_side": self.reenter_side,
            "reenter_expiry_bucket": self.reenter_expiry_bucket,
            "reenter_underlying": self.reenter_underlying,
            "price_source": self.price_source,
            "tsl_enabled": self.tsl_enabled,
            "tsl_activate_pct": self.tsl_activate_pct,
            "tsl_trail_pct": self.tsl_trail_pct,
            "max_session_sls": self.max_session_sls,
            "auto_resume_next_session": self.auto_resume_next_session,
            "fee_adjust_pnl": self.fee_adjust_pnl,
            "short_option_margin_roe": self.short_option_margin_roe,
            "expiry_cutoff_mins": self.expiry_cutoff_mins,
            "emergency_sl_pct": self.emergency_sl_pct,
            "schedule_enabled": self.schedule_enabled,
            "schedule_start_time": self.schedule_start_time,
            "schedule_stop_time": self.schedule_stop_time,
            "schedule_days": self.schedule_days,
            "schedule_exit_on_stop": self.schedule_exit_on_stop,
            "dual_schedule_enabled": self.dual_schedule_enabled,
            "dual_sessions": [dict(s) for s in self.dual_sessions],
            "legs": [dict(l) for l in self.legs],
            "wing_pct": self.wing_pct,
            "ratio_mult": self.ratio_mult,
            "reenter_wing_pct": self.reenter_wing_pct,
            "reenter_ratio_mult": self.reenter_ratio_mult,
            "next_rules": dict(self.next_rules),
        }


class OptionsSpreadStrategyManager:
    """
    Thread-safe 2-leg Option Straddle/Strangle Strategy Manager.

    All broker & market data dependencies are injected as callables so the engine is
    100% deterministic and unit-testable in addition to running live inside server.py.
    """

    def __init__(
        self,
        get_quote_fn: Callable[[str], Optional[Dict[str, Any]]],
        get_available_balance_fn: Callable[[str], Optional[float]],
        place_market_order_fn: Callable[..., Dict[str, Any]],
        get_spot_price_fn: Optional[Callable[[str], float]] = None,
        get_leg_open_size_fn: Optional[Callable[[str, str], Optional[int]]] = None,
        resolve_fresh_legs_fn: Optional[Callable[[OptionsStrategyConfig], Optional[Dict[str, Any]]]] = None,
        set_leverage_fn: Optional[Callable[[str, str, int], Any]] = None,
        check_cross_lock_fn: Optional[Callable[[OptionsStrategyConfig, str], Optional[Dict[str, Any]]]] = None,
        state_file: Optional[str] = None,
        now_fn: Optional[Callable[[], float]] = None,
    ):
        self._get_quote = get_quote_fn
        self._get_avail_balance = get_available_balance_fn
        self._place_market_order = place_market_order_fn
        self._get_spot_price = get_spot_price_fn or (lambda _u: 0.0)
        self._get_leg_open_size = get_leg_open_size_fn
        self._resolve_fresh_legs = resolve_fresh_legs_fn
        self._set_leverage = set_leverage_fn
        self._check_cross_lock = check_cross_lock_fn
        self._last_reenter_blocked_by_lock: bool = False
        self._state_file = state_file
        self._now = now_fn or time.time

        self._lock = threading.RLock()
        self.config: Optional[OptionsStrategyConfig] = None
        self.status: str = "IDLE"
        # IDLE | ARMED_WAITING_T1 | LADDERING | ENTRIES_COMPLETE | EXITING_RETRY | PAUSED_SESSION_SL | PAUSED_NEXT_SESSION | STOPPED | EXITED_TP | EXITED_TSL | EXITED_SL | EXITED_MANUAL
        self.running: bool = False
        self.entries_complete: bool = False
        self.entries_complete_reason: str = ""
        self.tranches: List[Dict[str, Any]] = []
        self.realized_pnl_usd: float = 0.0
        self.exit_summary: Optional[Dict[str, Any]] = None
        self.pending_exit: Optional[Dict[str, Any]] = None
        self.cycle_no: int = 1
        self.cycle_history: List[Dict[str, Any]] = []
        self.last_quotes: Dict[str, Any] = {}
        self.last_tick_ts: int = 0
        self._last_bal_warn_ts: int = 0
        self._last_liq_warn_ts: int = 0
        self._last_quote_warn_ts: int = 0
        self._consecutive_call_errors: int = 0
        # Trailing SL state (per active cycle)
        self.peak_pnl_pct: float = 0.0
        self.tsl_active: bool = False
        self.trailing_sl_pnl_pct: Optional[float] = None
        # BTC 5:30 PM -> 5:30 PM IST Daily Session SL Limit state
        self.session_id: str = get_btc_session_info(self._now())["session_id"]
        self.session_sl_count: int = 0
        self.session_resume_ts: int = 0
        self.session_resume_label: str = ""
        self.session_pause_reason: str = ""
        self._schedule_fresh_on_open: bool = False
        self.active_dual_session_id: str = ""
        self.active_dual_instance_key: str = ""
        self.dual_completed_keys: Dict[str, str] = {}
        self.logs: List[Dict[str, Any]] = []
        self._load_state_locked()

    def _schedule_next_session_locked(self, pause_reason: str, status: str = "PAUSED_NEXT_SESSION") -> Dict[str, Any]:
        """Pause the strategy and schedule an automatic fresh start at the next 5:31 PM IST BTC session."""
        s_info = get_btc_session_info(self._now())
        self.running = False
        self.status = status
        self.session_resume_ts = s_info["next_resume_ts"]
        self.session_resume_label = s_info["next_resume_label"]
        self.session_pause_reason = pause_reason
        return s_info

    def _clear_session_resume_locked(self) -> None:
        self.session_resume_ts = 0
        self.session_resume_label = ""
        self.session_pause_reason = ""

    def _sync_session_window_locked(self) -> None:
        info = get_btc_session_info(self._now())
        if info["session_id"] != self.session_id:
            self.session_id = info["session_id"]
            self.session_sl_count = 0

    def _reset_tsl_state_locked(self) -> None:
        self.peak_pnl_pct = 0.0
        self.tsl_active = False
        self.trailing_sl_pnl_pct = None

    def _tsl_effective_activate_pct(self, cfg: OptionsStrategyConfig) -> float:
        """Trailing Profit SL never activates below DROP % so the initial locked floor is ALWAYS >= 0% (at least cost-to-cost)."""
        return max(float(cfg.tsl_activate_pct or 0.0), float(cfg.tsl_trail_pct or 0.0))

    def _reconcile_tsl_state_locked(self) -> None:
        """Ensure TSL armed state and floor always obey the profit-only (>= 0% cost-to-cost) invariant."""
        if not self.config or not self.config.tsl_enabled or len(self.tranches) == 0:
            self.tsl_active = False
            self.trailing_sl_pnl_pct = None
            return
        eff_act = self._tsl_effective_activate_pct(self.config)
        if self.tsl_active:
            if self.peak_pnl_pct < eff_act:
                self.tsl_active = False
                self.trailing_sl_pnl_pct = None
            else:
                self.trailing_sl_pnl_pct = max(0.0, round(self.peak_pnl_pct - float(self.config.tsl_trail_pct), 4))

    def _save_state_locked(self) -> None:
        if not self._state_file:
            return
        try:
            payload = {
                "config": self.config.to_dict() if self.config else None,
                "status": self.status,
                "running": self.running,
                "entries_complete": self.entries_complete,
                "entries_complete_reason": self.entries_complete_reason,
                "tranches": list(self.tranches),
                "realized_pnl_usd": self.realized_pnl_usd,
                "exit_summary": dict(self.exit_summary) if self.exit_summary else None,
                "pending_exit": dict(self.pending_exit) if self.pending_exit else None,
                "cycle_no": self.cycle_no,
                "cycle_history": list(self.cycle_history[:30]),
                "last_quotes": dict(self.last_quotes),
                "last_tick_ts": self.last_tick_ts,
                "peak_pnl_pct": round(self.peak_pnl_pct, 4),
                "tsl_active": self.tsl_active,
                "trailing_sl_pnl_pct": round(self.trailing_sl_pnl_pct, 4) if self.trailing_sl_pnl_pct is not None else None,
                "session_id": self.session_id,
                "session_sl_count": self.session_sl_count,
                "session_resume_ts": self.session_resume_ts,
                "session_resume_label": self.session_resume_label,
                "session_pause_reason": self.session_pause_reason,
                "schedule_fresh_on_open": self._schedule_fresh_on_open,
                "active_dual_session_id": self.active_dual_session_id,
                "active_dual_instance_key": self.active_dual_instance_key,
                "dual_completed_keys": dict(self.dual_completed_keys),
                "logs": list(self.logs[:120]),
            }
            tmp_path = f"{self._state_file}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
            os.replace(tmp_path, self._state_file)
        except Exception:
            pass

    def _load_state_locked(self) -> None:
        if not self._state_file or not os.path.isfile(self._state_file):
            return
        try:
            with open(self._state_file, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                return
            cfg_d = data.get("config")
            self.config = OptionsStrategyConfig.from_dict(cfg_d) if isinstance(cfg_d, dict) else None
            self.status = str(data.get("status") or "IDLE")
            self.running = bool(data.get("running", False))
            self.entries_complete = bool(data.get("entries_complete", False))
            self.entries_complete_reason = str(data.get("entries_complete_reason") or "")
            self.tranches = list(data.get("tranches") or [])
            self.realized_pnl_usd = float(data.get("realized_pnl_usd") or 0.0)
            self.exit_summary = data.get("exit_summary")
            self.pending_exit = data.get("pending_exit")
            self.cycle_no = max(1, int(data.get("cycle_no") or 1))
            self.cycle_history = list(data.get("cycle_history") or [])
            self.last_quotes = dict(data.get("last_quotes") or {})
            self.last_tick_ts = int(data.get("last_tick_ts") or 0)
            self.peak_pnl_pct = float(data.get("peak_pnl_pct") or 0.0)
            self.tsl_active = bool(data.get("tsl_active", False))
            tsl_v = data.get("trailing_sl_pnl_pct")
            self.trailing_sl_pnl_pct = float(tsl_v) if tsl_v is not None else None
            self.session_id = str(data.get("session_id") or get_btc_session_info(self._now())["session_id"])
            self.session_sl_count = max(0, int(data.get("session_sl_count") or 0))
            self.session_resume_ts = max(0, int(data.get("session_resume_ts") or 0))
            self.session_resume_label = str(data.get("session_resume_label") or "")
            self.session_pause_reason = str(data.get("session_pause_reason") or "")
            self._schedule_fresh_on_open = bool(data.get("schedule_fresh_on_open", False))
            self.active_dual_session_id = str(data.get("active_dual_session_id") or "")
            self.active_dual_instance_key = str(data.get("active_dual_instance_key") or "")
            raw_dck = data.get("dual_completed_keys")
            self.dual_completed_keys = dict(raw_dck) if isinstance(raw_dck, dict) else {}
            self.logs = list(data.get("logs") or [])
            if self.status in ("PAUSED_SESSION_SL", "PAUSED_NEXT_SESSION", "PAUSED_SCHEDULE_WINDOW", "EXITED_TP", "EXITED_TSL", "EXITED_SL", "EXITED_MANUAL", "EXITED_SCHEDULE_STOP", "IDLE"):
                self.tranches = []
                self.entries_complete = False
                self.entries_complete_reason = ""
                self._reset_tsl_state_locked()
            if self.status not in ("PAUSED_SESSION_SL", "PAUSED_NEXT_SESSION"):
                self._sync_session_window_locked()
            self._reconcile_tsl_state_locked()
        except Exception:
            pass

    def update_live_settings(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Update strategy rules with strict scope isolation:
        - When a cycle has open tranches (len(tranches) > 0):
            * Default / scope='upcoming': queues changes ONLY in cfg.next_rules (never amends running cycle).
            * scope='running': amends ONLY the running cycle and preserves prior values in cfg.next_rules
              so the upcoming cycle rules stay unchanged.
        - When no tranches are open (IDLE / ARMED_WAITING_T1 / STOPPED 0 lots / PAUSED_*): updates cfg directly.
        """
        with self._lock:
            if self.config is not None:
                cfg = self.config
                changes: List[str] = []
                running_rule_changes: List[str] = []
                raw_scope = str(body.get("scope") or "").strip().lower()
                has_open_cycle = len(self.tranches) > 0
                apply_to_running = (not has_open_cycle) or (raw_scope == "running")

                def _fmt_rule_change(key: str, val: Any, tp_mode_ref: str, sl_mode_ref: str) -> str:
                    if key == "tp_mode":
                        return f"TP Mode {str(val).upper()}"
                    if key == "tp_value":
                        return f"TP {float(val):g}{'%' if tp_mode_ref == 'pct' else ' USD'}"
                    if key == "sl_mode":
                        return f"SL Mode {str(val).upper()}"
                    if key == "sl_value":
                        return f"SL {float(val):g}{'%' if sl_mode_ref == 'pct' else ' USD'}"
                    if key == "ladder_step_pct":
                        return f"Step {float(val):g}%"
                    if key == "max_tranches":
                        return f"Tranches {int(val)}"
                    if key == "entry_spread":
                        return f"Entry Spread {float(val):g}"
                    if key == "price_source":
                        return f"Pricing {'LTP' if val == 'ltp' else 'BID/ASK'}"
                    if key == "tsl_enabled":
                        return f"Trailing SL {'ON' if val else 'OFF'}"
                    if key == "tsl_activate_pct":
                        return f"TSL Arm +{float(val):g}%"
                    if key == "tsl_trail_pct":
                        return f"TSL Trail {float(val):g}%"
                    if key == "max_session_sls":
                        return f"Max Session SLs {'OFF' if int(val) == 0 else int(val)}"
                    if key == "auto_resume_next_session":
                        return f"Auto-Start 5:31 PM IST {'ON' if val else 'OFF'}"
                    return f"{key} {val}"

                if "auto_reenter" in body and body["auto_reenter"] is not None:
                    v = body["auto_reenter"]
                    new_ar = v.strip().lower() in ("1", "true", "yes", "on") if isinstance(v, str) else bool(v)
                    if new_ar != cfg.auto_reenter:
                        cfg.auto_reenter = new_ar
                        changes.append(f"Auto Re-Enter {'ON' if cfg.auto_reenter else 'OFF'}")

                # Global Daily Session Risk Guardrail — ALWAYS independent of current & upcoming cycle rules!
                if "max_session_sls" in body and body["max_session_sls"] not in (None, ""):
                    ok, new_ms = _normalize_rule_field("max_session_sls", body["max_session_sls"])
                    if ok:
                        cfg.next_rules.pop("max_session_sls", None)
                        if new_ms != cfg.max_session_sls:
                            cfg.max_session_sls = new_ms
                            changes.append(f"Daily Max SLs {'OFF' if new_ms == 0 else new_ms}")

                if "auto_resume_next_session" in body and body["auto_resume_next_session"] is not None:
                    ok, new_res = _normalize_rule_field("auto_resume_next_session", body["auto_resume_next_session"])
                    if ok:
                        cfg.next_rules.pop("auto_resume_next_session", None)
                        if new_res != cfg.auto_resume_next_session:
                            cfg.auto_resume_next_session = new_res
                            changes.append(f"Daily Auto-Start 5:31 PM IST {'ON' if new_res else 'OFF'}")
                            if not new_res and self.status in ("PAUSED_SESSION_SL", "PAUSED_NEXT_SESSION"):
                                self.status = "STOPPED"
                                self._clear_session_resume_locked()
                                changes.append("Scheduled 5:31 PM IST auto-start cancelled")

                # Global P0 Risk Safety Guardrails (apply immediately across current & upcoming cycles)
                if "fee_adjust_pnl" in body and body["fee_adjust_pnl"] is not None:
                    ok, new_fa = _normalize_rule_field("fee_adjust_pnl", body["fee_adjust_pnl"])
                    if ok and new_fa != cfg.fee_adjust_pnl:
                        cfg.fee_adjust_pnl = new_fa
                        changes.append(f"Fee-Adjusted PnL/TSL {'ON' if new_fa else 'OFF'}")

                if "short_option_margin_roe" in body and body["short_option_margin_roe"] is not None:
                    ok, new_sm = _normalize_rule_field("short_option_margin_roe", body["short_option_margin_roe"])
                    if ok and new_sm != cfg.short_option_margin_roe:
                        cfg.short_option_margin_roe = new_sm
                        changes.append(f"Short-Option Margin ROE% {'ON' if new_sm else 'OFF'}")

                if "expiry_cutoff_mins" in body and body["expiry_cutoff_mins"] not in (None, ""):
                    ok, new_ec = _normalize_rule_field("expiry_cutoff_mins", body["expiry_cutoff_mins"])
                    if ok and new_ec != cfg.expiry_cutoff_mins:
                        cfg.expiry_cutoff_mins = new_ec
                        changes.append(f"Expiry Cutoff {new_ec}m")

                if "emergency_sl_pct" in body and body["emergency_sl_pct"] not in (None, ""):
                    ok, new_esl = _normalize_rule_field("emergency_sl_pct", body["emergency_sl_pct"])
                    if ok and abs(float(new_esl) - float(cfg.emergency_sl_pct)) > 1e-9:
                        cfg.emergency_sl_pct = new_esl
                        changes.append(f"Emergency SL {'OFF' if new_esl <= 0 else f'-{new_esl:g}%'}")

                # Global Trading Time Window (IST, 12-hour AM/PM) — applies immediately across current & upcoming cycles
                sched_changed = False
                if "schedule_enabled" in body and body["schedule_enabled"] is not None:
                    ok, new_se = _normalize_rule_field("schedule_enabled", body["schedule_enabled"])
                    if ok and new_se != cfg.schedule_enabled:
                        cfg.schedule_enabled = new_se
                        sched_changed = True
                if "schedule_start_time" in body and body["schedule_start_time"] not in (None, ""):
                    ok, new_sst = _normalize_rule_field("schedule_start_time", body["schedule_start_time"])
                    if ok and new_sst != cfg.schedule_start_time:
                        cfg.schedule_start_time = new_sst
                        sched_changed = True
                if "schedule_stop_time" in body and body["schedule_stop_time"] not in (None, ""):
                    ok, new_spt = _normalize_rule_field("schedule_stop_time", body["schedule_stop_time"])
                    if ok and new_spt != cfg.schedule_stop_time:
                        cfg.schedule_stop_time = new_spt
                        sched_changed = True
                if "schedule_exit_on_stop" in body and body["schedule_exit_on_stop"] is not None:
                    ok, new_eos = _normalize_rule_field("schedule_exit_on_stop", body["schedule_exit_on_stop"])
                    if ok and new_eos != cfg.schedule_exit_on_stop:
                        cfg.schedule_exit_on_stop = new_eos
                        changes.append(f"Exit at Stop {'ON' if new_eos else 'OFF'}")
                if "schedule_days" in body and body["schedule_days"] not in (None, ""):
                    ok, new_sd = _normalize_rule_field("schedule_days", body["schedule_days"])
                    if ok and new_sd != cfg.schedule_days:
                        cfg.schedule_days = new_sd
                        sched_changed = True
                if "dual_schedule_enabled" in body and body["dual_schedule_enabled"] is not None:
                    ok, new_de = _normalize_rule_field("schedule_enabled", body["dual_schedule_enabled"])
                    if ok and new_de != cfg.dual_schedule_enabled:
                        cfg.dual_schedule_enabled = new_de
                        if new_de:
                            cfg.schedule_enabled = True
                        changes.append(f"Dual Auto-Switch {'ON' if new_de else 'OFF'}")
                        if (not new_de) and self.running and self.status == "PAUSED_SCHEDULE_WINDOW" and (not cfg.schedule_enabled):
                            self.active_dual_session_id = ""
                            self.status = "ARMED_WAITING_T1"
                if "dual_sessions" in body and isinstance(body["dual_sessions"], list):
                    cfg.dual_sessions = _normalize_dual_sessions(body["dual_sessions"])
                    changes.append("Dual Sessions updated")
                if sched_changed:
                    day_lbl_map = {"all": "All Days", "weekdays": "Mon–Fri", "weekends": "Sat–Sun"}
                    changes.append(
                        f"Trading Window {'ON' if cfg.schedule_enabled else 'OFF'} "
                        f"({cfg.schedule_start_time} – {cfg.schedule_stop_time} IST · {day_lbl_map.get(cfg.schedule_days, 'All Days')})"
                    )
                    if (not cfg.schedule_enabled) and self.running and self.status == "PAUSED_SCHEDULE_WINDOW":
                        self._schedule_fresh_on_open = False
                        self.status = "ARMED_WAITING_T1"
                        changes.append("Schedule pause cleared — resuming entry monitoring")

                # Pre-process TP/SL modes so value unit formatting matches the target scope's mode
                ordered_rule_keys = (
                    "tp_mode",
                    "tp_value",
                    "sl_mode",
                    "sl_value",
                    "ladder_step_pct",
                    "max_tranches",
                    "entry_spread",
                    "price_source",
                    "tsl_enabled",
                    "tsl_activate_pct",
                    "tsl_trail_pct",
                )

                if has_open_cycle and not apply_to_running:
                    # Case B: Panel 2 edit while a cycle is active -> queue ONLY for upcoming cycle!
                    eff_tp_mode = str(cfg.next_rules.get("tp_mode", cfg.tp_mode))
                    eff_sl_mode = str(cfg.next_rules.get("sl_mode", cfg.sl_mode))
                    for rk in ordered_rule_keys:
                        if rk not in body:
                            continue
                        raw_v = body[rk]
                        if rk == "tsl_enabled":
                            if raw_v is None:
                                continue
                        elif raw_v in (None, ""):
                            continue
                        ok, new_v = _normalize_rule_field(rk, raw_v)
                        if not ok:
                            continue
                        if rk == "tp_mode":
                            eff_tp_mode = str(new_v)
                        elif rk == "sl_mode":
                            eff_sl_mode = str(new_v)
                        cur_up = cfg.next_rules.get(rk, getattr(cfg, rk))
                        if not _rule_values_equal(rk, new_v, cur_up):
                            cfg.next_rules[rk] = new_v
                            changes.append(f"Next Cycle {_fmt_rule_change(rk, new_v, eff_tp_mode, eff_sl_mode)}")
                else:
                    # Case A (no open cycle) or Case C (explicit scope="running" from Edit Running Rules pop-up)
                    for rk in ordered_rule_keys:
                        if rk not in body:
                            continue
                        if rk == "entry_spread" and has_open_cycle:
                            continue
                        raw_v = body[rk]
                        if rk == "tsl_enabled":
                            if raw_v is None:
                                continue
                        elif raw_v in (None, ""):
                            continue
                        ok, new_v = _normalize_rule_field(rk, raw_v)
                        if not ok:
                            continue
                        old_v = getattr(cfg, rk)
                        changed = not _rule_values_equal(rk, new_v, old_v)
                        if not has_open_cycle:
                            cfg.next_rules.pop(rk, None)
                        if not changed:
                            continue
                        # CRITICAL ISOLATION: preserve previous value for upcoming cycle before mutating running cycle
                        if has_open_cycle and rk not in cfg.next_rules:
                            cfg.next_rules[rk] = old_v
                        setattr(cfg, rk, new_v)

                        # Running-cycle side effects
                        if rk == "max_tranches" and has_open_cycle:
                            if self.status not in ("EXITED_TP", "EXITED_SL", "EXITED_MANUAL", "EXITING_RETRY"):
                                if len(self.tranches) >= cfg.max_tranches:
                                    self.entries_complete = True
                                    self.entries_complete_reason = "ALL_TRANCHES_FILLED"
                                    if self.running:
                                        self.status = "ENTRIES_COMPLETE"
                                elif self.entries_complete_reason != "INSUFFICIENT_FUNDS":
                                    self.entries_complete = False
                                    self.entries_complete_reason = ""
                                    if self.running:
                                        self.status = "LADDERING"
                        elif rk == "price_source":
                            try:
                                q = self._combined_quotes(cfg)
                                if q.get("ok"):
                                    self.last_quotes = q
                            except Exception:
                                pass
                        elif rk == "tsl_enabled":
                            if not cfg.tsl_enabled:
                                self._reset_tsl_state_locked()
                            else:
                                self._reconcile_tsl_state_locked()
                        elif rk in ("tsl_activate_pct", "tsl_trail_pct"):
                            self._reconcile_tsl_state_locked()

                        lbl = _fmt_rule_change(rk, new_v, cfg.tp_mode, cfg.sl_mode)
                        if has_open_cycle:
                            running_rule_changes.append(lbl)
                        else:
                            changes.append(lbl)

                if "side" in body and body["side"] not in (None, ""):
                    new_side = "sell" if str(body["side"]).strip().lower() == "sell" else "buy"
                    if len(self.tranches) == 0:
                        if new_side != cfg.side or cfg.reenter_side:
                            cfg.side = new_side
                            cfg.reenter_side = ""
                            if new_side == "buy" and not cfg.is_future:
                                cfg.leverage = 1
                            else:
                                if "leverage" in body and body["leverage"] not in (None, ""):
                                    try:
                                        cfg.leverage = max(1, min(200, int(round(float(body["leverage"])))))
                                    except (TypeError, ValueError):
                                        if cfg.leverage <= 1:
                                            cfg.leverage = 100
                                elif cfg.leverage <= 1:
                                    cfg.leverage = 100
                            changes.append(f"Direction {'NET LONG (BUY)' if new_side == 'buy' else 'NET SHORT (SELL)'}")
                    else:
                        next_override = "" if new_side == cfg.side else new_side
                        if next_override != cfg.reenter_side:
                            cfg.reenter_side = next_override
                            changes.append(f"Next Cycle {'NET LONG (BUY)' if new_side == 'buy' else 'NET SHORT (SELL)'}")

                if "expiry_bucket" in body and body["expiry_bucket"] not in (None, ""):
                    new_eb = str(body["expiry_bucket"]).strip().lower()
                    if new_eb in ("0dte", "1dte", "2dte", "weekly", "monthly", "perp"):
                        if len(self.tranches) == 0:
                            if new_eb != cfg.expiry_bucket or cfg.reenter_expiry_bucket:
                                cfg.expiry_bucket = new_eb
                                cfg.settlement_time = ""
                                cfg.reenter_expiry_bucket = ""
                                changes.append(f"Expiry {new_eb.upper()}")
                        else:
                            next_eb = "" if new_eb == cfg.expiry_bucket else new_eb
                            if next_eb != cfg.reenter_expiry_bucket:
                                cfg.reenter_expiry_bucket = next_eb
                                changes.append(f"Next Cycle Expiry {new_eb.upper()}")

                if "underlying" in body and body["underlying"] not in (None, ""):
                    new_u = str(body["underlying"]).strip().upper()
                    if new_u in ("BTC", "ETH", "XAUT"):
                        if len(self.tranches) == 0:
                            if new_u != cfg.underlying or cfg.reenter_underlying:
                                cfg.underlying = new_u
                                cfg.settlement_time = ""
                                cfg.reenter_underlying = ""
                                if cfg.is_future:
                                    cfg.future_symbol = f"{new_u}USD"
                                changes.append(f"Asset {new_u}")
                        else:
                            next_u = "" if new_u == cfg.underlying else new_u
                            if next_u != cfg.reenter_underlying:
                                cfg.reenter_underlying = next_u
                                changes.append(f"Next Cycle Asset {new_u}")

                if "leverage" in body and body["leverage"] not in (None, "") and (cfg.side == "sell" or cfg.reenter_side == "sell" or cfg.is_future or cfg.is_multi_leg or cfg.reenter_strategy_type in ("future", *MULTI_LEG_TYPES)):
                    try:
                        old_lev = int(cfg.leverage)
                        new_lev = max(1, min(200, int(round(float(body["leverage"])))))
                        if new_lev != old_lev:
                            cfg.leverage = new_lev
                            lev_lbl = "Leverage" if cfg.is_future else "Short Leverage"
                            if (cfg.side == "sell" or cfg.is_future or cfg.has_short_leg) and (len(self.tranches) > 0 or self.running):
                                eff_lev = self._apply_short_leverage_locked(cfg)
                                cfg.leverage = eff_lev
                                if eff_lev != old_lev:
                                    cap_note = " (capped at contract max)" if eff_lev < new_lev else ""
                                    changes.append(f"{lev_lbl} {eff_lev}x{cap_note}")
                                elif eff_lev < new_lev:
                                    ref_sym = cfg.future_symbol if cfg.is_future else (cfg.call_symbol or cfg.put_symbol)
                                    self._log(
                                        "SETTINGS",
                                        f"{lev_lbl} remains {eff_lev}x (Delta India max for {ref_sym} is {eff_lev}x; requested {new_lev}x).",
                                    )
                                    self._save_state_locked()
                            else:
                                changes.append(f"{lev_lbl} {new_lev}x")
                    except (TypeError, ValueError):
                        pass

                if "wing_pct" in body and body["wing_pct"] not in (None, ""):
                    try:
                        new_wp = max(0.5, min(20.0, float(body["wing_pct"])))
                        if len(self.tranches) == 0:
                            if abs(new_wp - float(cfg.wing_pct or 2.0)) > 1e-6:
                                cfg.wing_pct = new_wp
                                cfg.reenter_wing_pct = None
                                changes.append(f"Wing Width {new_wp:g}%")
                        else:
                            cfg.reenter_wing_pct = None if abs(new_wp - float(cfg.wing_pct or 2.0)) <= 1e-6 else new_wp
                            changes.append(f"Next Cycle Wing {new_wp:g}%")
                    except (TypeError, ValueError):
                        pass

                if "ratio_mult" in body and body["ratio_mult"] not in (None, ""):
                    try:
                        new_rm = max(2, min(3, int(round(float(body["ratio_mult"])))))
                        if len(self.tranches) == 0:
                            if new_rm != int(cfg.ratio_mult or 2):
                                cfg.ratio_mult = new_rm
                                cfg.reenter_ratio_mult = None
                                changes.append(f"Ratio 1x{new_rm}")
                        else:
                            cfg.reenter_ratio_mult = None if new_rm == int(cfg.ratio_mult or 2) else new_rm
                            changes.append(f"Next Cycle Ratio 1x{new_rm}")
                    except (TypeError, ValueError):
                        pass

                if "strategy_type" in body and body["strategy_type"] not in (None, ""):
                    raw_st_in = str(body["strategy_type"]).strip().lower().replace(" ", "_")
                    implied_side_aliases = (
                        "long_call", "short_call", "long_put", "short_put",
                        "long-call", "short-call", "long-put", "short-put",
                        "buy_call", "sell_call", "buy_put", "sell_put",
                        "long_future", "short_future", "long-future", "short-future",
                        "buy_future", "sell_future", "long_fut", "short_fut",
                        "bull_call", "bull_call_spread", "bear_call", "bear_call_spread",
                        "bear_put", "bear_put_spread", "bull_put", "bull_put_spread",
                        "short_condor", "short_iron_condor", "long_condor", "long_iron_condor",
                        "short_butterfly", "short_iron_butterfly", "long_butterfly", "long_iron_butterfly",
                        "call_backspread", "put_backspread",
                    )
                    base_side_for_norm = str(body.get("side") or cfg.reenter_side or cfg.side)
                    new_st, norm_side = normalize_strategy_type(raw_st_in, base_side_for_norm)
                    if raw_st_in in implied_side_aliases and body.get("side") in (None, ""):
                        if len(self.tranches) == 0:
                            if norm_side != cfg.side:
                                cfg.side = norm_side
                                cfg.reenter_side = ""
                                if norm_side == "buy" and new_st not in ("future", *MULTI_LEG_TYPES):
                                    cfg.leverage = 1
                                elif cfg.leverage <= 1:
                                    cfg.leverage = 100
                        else:
                            cfg.reenter_side = "" if norm_side == cfg.side else norm_side
                    raw_otm = body.get("otm_pct")
                    if cfg.reenter_otm_pct is not None:
                        fallback_otm = float(cfg.reenter_otm_pct)
                    elif new_st in ("strangle", "iron_condor"):
                        fallback_otm = cfg.otm_pct if cfg.otm_pct > 0 else 2.0
                    elif new_st in ("straddle", "future", "iron_butterfly"):
                        fallback_otm = 0.0
                    else:
                        fallback_otm = float(cfg.otm_pct or 0.0)
                    try:
                        if new_st in ("straddle", "future", "iron_butterfly"):
                            new_otm = 0.0
                        elif new_st in ("strangle", "iron_condor"):
                            new_otm = max(0.5, min(30.0, float(raw_otm if raw_otm not in (None, "") else (fallback_otm if fallback_otm > 0 else 2.0))))
                        else:
                            new_otm = max(-30.0, min(30.0, float(raw_otm if raw_otm not in (None, "") else fallback_otm)))
                    except (TypeError, ValueError):
                        new_otm = 0.0 if new_st not in ("strangle", "iron_condor") else 2.0
                    cur_eff_st = cfg.reenter_strategy_type or cfg.strategy_type
                    cur_eff_otm = cfg.reenter_otm_pct if cfg.reenter_otm_pct is not None else cfg.otm_pct
                    if new_st != cur_eff_st or abs(new_otm - float(cur_eff_otm or 0.0)) > 1e-6:
                        if len(self.tranches) == 0:
                            old_has_c, old_has_p, old_is_fut = cfg.has_call, cfg.has_put, cfg.is_future
                            cfg.strategy_type = new_st
                            cfg.otm_pct = new_otm
                            cfg.reenter_strategy_type = ""
                            cfg.reenter_otm_pct = None
                            if cfg.is_future:
                                cfg.future_symbol = f"{cfg.underlying}USD"
                                cfg.expiry_bucket = "perp"
                                cfg.settlement_time = ""
                                cfg.legs = []
                                if cfg.leverage <= 1:
                                    cfg.leverage = 100
                            elif cfg.is_multi_leg:
                                cfg.future_symbol = ""
                                cfg.call_symbol = ""
                                cfg.put_symbol = ""
                                cfg.call_strike = 0.0
                                cfg.put_strike = 0.0
                                if cfg.leverage <= 1:
                                    cfg.leverage = 100
                            else:
                                cfg.legs = []
                                cfg.future_symbol = ""
                                if old_is_fut and cfg.side == "buy":
                                    cfg.leverage = 1
                            if not cfg.is_multi_leg:
                                if not cfg.has_call:
                                    cfg.call_symbol = ""
                                    cfg.call_strike = 0.0
                                if not cfg.has_put:
                                    cfg.put_symbol = ""
                                    cfg.put_strike = 0.0
                            if cfg.has_call != old_has_c or cfg.has_put != old_has_p or cfg.is_future != old_is_fut:
                                cfg.settlement_time = ""
                        else:
                            cfg.reenter_strategy_type = "" if (new_st == cfg.strategy_type and abs(new_otm - float(cfg.otm_pct or 0.0)) <= 1e-6) else new_st
                            cfg.reenter_otm_pct = None if cfg.reenter_strategy_type == "" else new_otm
                        if new_st in ("strangle", "iron_condor"):
                            otm_lbl = f" (±{new_otm:g}% OTM)"
                        elif new_st == "future":
                            otm_lbl = " (PERP)"
                        elif new_st in ("call", "put"):
                            otm_lbl = " (ATM)" if abs(new_otm) < 1e-6 else (f" ({new_otm:g}% OTM)" if new_otm > 0 else f" ({abs(new_otm):g}% ITM)")
                        else:
                            otm_lbl = ""
                        eff_s = cfg.reenter_side or cfg.side
                        st_disp = (
                            f"{'LONG' if eff_s == 'buy' else 'SHORT'} {new_st.upper()}"
                            if new_st in ("call", "put", "future")
                            else new_st.upper()
                        )
                        prefix = "Strategy" if len(self.tranches) == 0 else "Next Cycle"
                        changes.append(f"{prefix} {st_disp}{otm_lbl}")

                if running_rule_changes:
                    self._log(
                        "SETTINGS",
                        f"Running Cycle #{self.cycle_no} rules updated: {' · '.join(running_rule_changes)} (Upcoming cycle unchanged).",
                    )
                if changes:
                    self._log("SETTINGS", f"Live rules updated: {' · '.join(changes)}.")
                if running_rule_changes or changes:
                    self._save_state_locked()
            return self.snapshot()

    def _log(self, event: str, message: str, extra: Optional[Dict[str, Any]] = None) -> None:
        rec: Dict[str, Any] = {
            "ts": int(time.time()),
            "event": event,
            "message": message,
        }
        if extra:
            rec.update(extra)
        self.logs.insert(0, rec)
        if len(self.logs) > 150:
            self.logs = self.logs[:150]

    def _resolve_leg_prices(
        self, q: Optional[Dict[str, Any]], action: str, price_source: str = "bid_ask"
    ) -> Tuple[float, float, float, float, float]:
        """
        Return (exec_px, bid, ask, ltp, mark) for an option quote.
          - price_source == "bid_ask": Ask for BUY, Bid for SELL (falls back to LTP/Mark only if book side is empty/0).
          - price_source == "ltp": Last Traded Price (close) for both BUY and SELL (falls back to Mark/Book if LTP is 0).
        """
        if not q:
            return 0.0, 0.0, 0.0, 0.0, 0.0
        bid = float(q.get("best_bid") or 0.0)
        ask = float(q.get("best_ask") or 0.0)
        ltp = float(q.get("close") or 0.0)
        mark = float(q.get("mark_price") or ltp or 0.0)
        if price_source == "ltp":
            px = ltp if ltp > 0 else (mark or (ask if action == "buy" else bid))
        elif action == "buy":
            px = ask if ask > 0 else (ltp or mark or bid)
        else:
            px = bid if bid > 0 else (ltp or mark or ask)
        return px, bid, ask, ltp, mark

    def _cost_divisor(self, cfg: OptionsStrategyConfig) -> float:
        """Margin divisor for ROE % math: Futures divide notional by leverage; Options pay/post 1x cost basis."""
        if cfg.is_future:
            return max(1.0, float(cfg.leverage or 1))
        return 1.0

    def _combined_quotes(self, cfg: OptionsStrategyConfig) -> Dict[str, Any]:
        entry_action = cfg.side  # "buy" or "sell"
        exit_action = "sell" if cfg.side == "buy" else "buy"
        ps = cfg.price_source

        if cfg.is_future:
            fq = self._get_quote(cfg.future_symbol) if cfg.future_symbol else None
            f_ent, f_bid, f_ask, f_ltp, f_mark = self._resolve_leg_prices(fq, entry_action, ps)
            f_ext = self._resolve_leg_prices(fq, exit_action, ps)[0]
            f_trk = f_mark if f_mark > 0 else f_ext
            spot = float((fq or {}).get("spot_price") or f_trk or self._get_spot_price(cfg.underlying) or 0.0)
            return {
                "ok": f_ent > 0 and bool(cfg.future_symbol),
                "price_source": ps,
                "spot_price": spot,
                "future_entry_px": f_ent,
                "future_exit_px": f_ext if f_ext > 0 else f_trk,
                "future_bid": f_bid,
                "future_ask": f_ask,
                "future_ltp": f_ltp,
                "future_mark": f_mark,
                "funding_rate": (fq or {}).get("funding_rate"),
                "call_entry_px": 0.0,
                "put_entry_px": 0.0,
                "call_exit_px": 0.0,
                "put_exit_px": 0.0,
                "call_bid": 0.0,
                "call_ask": 0.0,
                "call_ltp": 0.0,
                "call_mark": 0.0,
                "put_bid": 0.0,
                "put_ask": 0.0,
                "put_ltp": 0.0,
                "put_mark": 0.0,
                "call_greeks": {"delta": None, "gamma": None, "theta": None, "vega": None},
                "put_greeks": {"delta": None, "gamma": None, "theta": None, "vega": None},
                "combined_entry_px": round(f_ent, 4),
                "combined_exit_px": round(f_ext if f_ext > 0 else f_trk, 4),
                "combined_ask_px": round(f_ask if f_ask > 0 else (f_ltp or f_mark), 4),
                "combined_bid_px": round(f_bid if f_bid > 0 else (f_ltp or f_mark), 4),
                "combined_ltp_px": round(f_ltp if f_ltp > 0 else f_trk, 4),
                "combined_mark_px": round(f_trk, 4),
            }

        if cfg.is_multi_leg:
            r_legs = cfg.resolved_legs()
            orient = 1.0 if cfg.side == "buy" else -1.0
            leg_quotes: List[Dict[str, Any]] = []
            spot = 0.0
            comb_ent = 0.0
            comb_ext = 0.0
            comb_mark = 0.0
            all_ok = len(r_legs) >= 2
            def _mgfloat(d: Dict[str, Any], k: str) -> Optional[float]:
                v = d.get(k)
                if v is None or v == "":
                    return None
                try:
                    return float(v)
                except (TypeError, ValueError):
                    return None
            for l in r_legs:
                sym = str(l.get("symbol") or "").strip().upper()
                l_side = "sell" if l.get("side") == "sell" else "buy"
                l_exit_side = "sell" if l_side == "buy" else "buy"
                qm = int(l.get("qty_mult") or 1)
                lq = self._get_quote(sym) if sym else None
                ent_px, bid, ask, ltp, mark = self._resolve_leg_prices(lq, l_side, ps)
                ext_px = self._resolve_leg_prices(lq, l_exit_side, ps)[0]
                trk_px = mark if mark > 0 else ext_px
                eff_ext = ext_px if ext_px > 0 else trk_px
                if spot <= 0.0 and lq:
                    spot = float(lq.get("spot_price") or 0.0)
                if ent_px <= 0.0 or not sym:
                    all_ok = False
                g_raw = (lq or {}).get("greeks") or {}
                lsgn = 1.0 if l_side == "buy" else -1.0
                comb_ent += orient * lsgn * qm * ent_px
                comb_ext += orient * lsgn * qm * eff_ext
                comb_mark += orient * lsgn * qm * trk_px
                leg_quotes.append({
                    "id": l["id"],
                    "role": l["role"],
                    "label": l["label"],
                    "symbol": sym,
                    "strike": float(l.get("strike") or 0.0),
                    "side": l_side,
                    "qty_mult": qm,
                    "entry_px": ent_px,
                    "exit_px": eff_ext,
                    "bid": bid,
                    "ask": ask,
                    "ltp": ltp,
                    "mark": mark,
                    "greeks": {
                        "delta": _mgfloat(g_raw, "delta"),
                        "gamma": _mgfloat(g_raw, "gamma"),
                        "theta": _mgfloat(g_raw, "theta"),
                        "vega": _mgfloat(g_raw, "vega"),
                    },
                })
            if spot <= 0.0:
                spot = float(self._get_spot_price(cfg.underlying) or 0.0)
            return {
                "ok": all_ok,
                "is_multi_leg": True,
                "price_source": ps,
                "spot_price": spot,
                "legs": leg_quotes,
                "call_entry_px": 0.0,
                "put_entry_px": 0.0,
                "call_exit_px": 0.0,
                "put_exit_px": 0.0,
                "call_bid": 0.0,
                "call_ask": 0.0,
                "call_ltp": 0.0,
                "call_mark": 0.0,
                "put_bid": 0.0,
                "put_ask": 0.0,
                "put_ltp": 0.0,
                "put_mark": 0.0,
                "call_greeks": {"delta": None, "gamma": None, "theta": None, "vega": None},
                "put_greeks": {"delta": None, "gamma": None, "theta": None, "vega": None},
                "combined_entry_px": round(comb_ent, 4),
                "combined_exit_px": round(comb_ext, 4),
                "combined_ask_px": round(comb_ent, 4),
                "combined_bid_px": round(comb_ext, 4),
                "combined_ltp_px": round(comb_mark, 4),
                "combined_mark_px": round(comb_mark, 4),
            }

        cq = self._get_quote(cfg.call_symbol) if (cfg.has_call and cfg.call_symbol) else None
        pq = self._get_quote(cfg.put_symbol) if (cfg.has_put and cfg.put_symbol) else None

        c_ent, c_bid, c_ask, c_ltp, c_mark = self._resolve_leg_prices(cq, entry_action, ps) if cfg.has_call else (0.0, 0.0, 0.0, 0.0, 0.0)
        p_ent, p_bid, p_ask, p_ltp, p_mark = self._resolve_leg_prices(pq, entry_action, ps) if cfg.has_put else (0.0, 0.0, 0.0, 0.0, 0.0)
        c_ext = self._resolve_leg_prices(cq, exit_action, ps)[0] if cfg.has_call else 0.0
        p_ext = self._resolve_leg_prices(pq, exit_action, ps)[0] if cfg.has_put else 0.0

        c_trk = (c_mark if c_mark > 0 else c_ext) if cfg.has_call else 0.0
        p_trk = (p_mark if p_mark > 0 else p_ext) if cfg.has_put else 0.0
        spot = float((cq or {}).get("spot_price") or (pq or {}).get("spot_price") or self._get_spot_price(cfg.underlying) or 0.0)

        comb_ask = round(
            ((c_ask if c_ask > 0 else (c_ltp or c_mark)) if cfg.has_call else 0.0)
            + ((p_ask if p_ask > 0 else (p_ltp or p_mark)) if cfg.has_put else 0.0),
            4,
        )
        comb_bid = round(
            ((c_bid if c_bid > 0 else (c_ltp or c_mark)) if cfg.has_call else 0.0)
            + ((p_bid if p_bid > 0 else (p_ltp or p_mark)) if cfg.has_put else 0.0),
            4,
        )
        comb_ltp = round(
            ((c_ltp if c_ltp > 0 else c_trk) if cfg.has_call else 0.0)
            + ((p_ltp if p_ltp > 0 else p_trk) if cfg.has_put else 0.0),
            4,
        )

        cg = (cq or {}).get("greeks") or {}
        pg = (pq or {}).get("greeks") or {}

        def _gfloat(d: Dict[str, Any], k: str) -> Optional[float]:
            v = d.get(k)
            if v is None or v == "":
                return None
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        c_ok = (c_ent > 0) if cfg.has_call else True
        p_ok = (p_ent > 0) if cfg.has_put else True
        return {
            "ok": c_ok and p_ok and (cfg.has_call or cfg.has_put),
            "price_source": ps,
            "spot_price": spot,
            "call_entry_px": c_ent,
            "put_entry_px": p_ent,
            "call_exit_px": (c_ext if c_ext > 0 else c_trk) if cfg.has_call else 0.0,
            "put_exit_px": (p_ext if p_ext > 0 else p_trk) if cfg.has_put else 0.0,
            "call_bid": c_bid,
            "call_ask": c_ask,
            "call_ltp": c_ltp,
            "call_mark": c_mark,
            "put_bid": p_bid,
            "put_ask": p_ask,
            "put_ltp": p_ltp,
            "put_mark": p_mark,
            "call_greeks": {
                "delta": _gfloat(cg, "delta"),
                "gamma": _gfloat(cg, "gamma"),
                "theta": _gfloat(cg, "theta"),
                "vega": _gfloat(cg, "vega"),
            },
            "put_greeks": {
                "delta": _gfloat(pg, "delta"),
                "gamma": _gfloat(pg, "gamma"),
                "theta": _gfloat(pg, "theta"),
                "vega": _gfloat(pg, "vega"),
            },
            "combined_entry_px": round(c_ent + p_ent, 4),
            "combined_exit_px": round(
                ((c_ext if c_ext > 0 else c_trk) if cfg.has_call else 0.0)
                + ((p_ext if p_ext > 0 else p_trk) if cfg.has_put else 0.0),
                4,
            ),
            "combined_ask_px": comb_ask,
            "combined_bid_px": comb_bid,
            "combined_ltp_px": comb_ltp,
            "combined_mark_px": round(c_trk + p_trk, 4),
        }

    def _apply_short_leverage_locked(self, cfg: OptionsStrategyConfig) -> int:
        """Apply user-selected leverage on short options or perpetual futures (capped by exchange max_leverage)."""
        if cfg.is_multi_leg:
            if not cfg.has_short_leg:
                return 1
            syms = []
            for l in cfg.resolved_legs():
                if l.get("side") == "sell":
                    s = str(l.get("symbol") or "").strip().upper()
                    if s and s not in syms:
                        syms.append(s)
        elif cfg.side != "sell" and not cfg.is_future:
            return 1
        else:
            syms = cfg.active_symbols()
        req_lev = max(1, min(200, int(cfg.leverage or 100)))
        if self._set_leverage is None or not syms:
            return req_lev
        applied: List[int] = []
        for sym in syms:
            try:
                res = self._set_leverage(cfg.mode, sym, req_lev)
                if isinstance(res, dict):
                    if res.get("ok") is False and res.get("error"):
                        self._log("LEVERAGE_WARN", f"{sym} set leverage {req_lev}x rejected: {res.get('error')}")
                    val = res.get("leverage")
                    if val is not None and int(round(float(val))) >= 1:
                        applied.append(int(round(float(val))))
                elif res is not None and int(round(float(res))) >= 1:
                    applied.append(int(round(float(res))))
            except Exception as exc:
                self._log("LEVERAGE_WARN", f"{sym} set leverage {req_lev}x error: {exc}")
        return min(applied) if applied else req_lev

    def _cost_per_spread_lot(self, cfg: OptionsStrategyConfig, quotes: Dict[str, Any]) -> float:
        comb_px = quotes["combined_entry_px"]
        cv = cfg.contract_value
        if cfg.is_multi_leg:
            leg_qs = quotes.get("legs") or []
            spot = float(quotes.get("spot_price") or max([float(l.get("strike") or 0.0) for l in leg_qs] or [0.0]))
            lev = max(1.0, float(cfg.leverage or (100.0 / max(0.5, cfg.initial_margin_pct))))
            total = 0.0
            for lq in leg_qs:
                qm = float(int(lq.get("qty_mult") or 1))
                px = max(0.0, float(lq.get("entry_px") or 0.0))
                if lq.get("side") == "buy":
                    total += qm * px * cv
                else:
                    total += qm * ((spot * cv / lev) + (px * cv))
            return max(total, 1e-6)
        if cfg.is_future:
            lev = max(1.0, float(cfg.leverage or (100.0 / max(0.5, cfg.initial_margin_pct))))
            return (comb_px * cv) / lev
        if cfg.side == "buy":
            return comb_px * cv
        spot = quotes.get("spot_price") or max(cfg.call_strike, cfg.put_strike, 0.0)
        lev = max(1.0, float(cfg.leverage or (100.0 / max(0.5, cfg.initial_margin_pct))))
        leg_mult = float(cfg.leg_count)
        est_short_margin = (leg_mult * spot * cv / lev) + (comb_px * cv)
        return max(comb_px * cv, est_short_margin)

    def _precalc_lot_requirement(self, cfg: OptionsStrategyConfig, quotes: Dict[str, Any]) -> Dict[str, float]:
        """
        Pre-calculate total wallet requirement per 1 strategy lot BEFORE placing any leg order:
          - base_cost_per_lot: premium (BUY option), Delta short option margin (SELL option), or initial margin (Futures)
          - est_commission_per_lot: notional taker fee reserve (entry + exit) * 1.18 GST
          - slippage_buffer_per_lot: base_cost * fee_buffer_pct / 100
          - total_required_per_lot: base + slippage_buffer + est_commission
        When fee_buffer_pct == 0.0 (zero-fee test mode), returns exact base_cost_per_lot with 0 buffers.
        """
        base_cost = self._cost_per_spread_lot(cfg, quotes)
        if cfg.fee_buffer_pct <= 0.0:
            return {
                "base_cost_per_lot": base_cost,
                "est_commission_per_lot": 0.0,
                "slippage_buffer_per_lot": 0.0,
                "total_required_per_lot": base_cost,
            }
        cv = cfg.contract_value
        if cfg.is_multi_leg:
            leg_qs = quotes.get("legs") or []
            spot = float(quotes.get("spot_price") or max([float(l.get("strike") or 0.0) for l in leg_qs] or [0.0]))
            eff_rate = max(float(cfg.taker_commission_rate or 0.0), 0.00015) * 2.0
            est_comm = 0.0
            for lq in leg_qs:
                qm = float(int(lq.get("qty_mult") or 1))
                leg_px = max(0.0, float(lq.get("entry_px") or 0.0))
                leg_prem = leg_px * cv
                notional_fee = eff_rate * spot * cv
                cap_fee = (0.20 * leg_prem) if leg_prem > 0.0 else notional_fee
                est_comm += qm * min(notional_fee, cap_fee) * 1.18
            est_comm = round(est_comm, 6)
        elif cfg.is_future:
            comb_px = float(quotes.get("combined_entry_px") or quotes.get("spot_price") or 0.0)
            rate = float(cfg.taker_commission_rate) if float(cfg.taker_commission_rate or 0.0) > 0.0 else 0.0005
            est_comm = round(rate * 2.0 * comb_px * cv * 1.18, 6)
        else:
            spot = float(quotes.get("spot_price") or max(cfg.call_strike, cfg.put_strike, 0.0))
            eff_rate = max(float(cfg.taker_commission_rate or 0.0), 0.00015) * 2.0
            est_comm = 0.0
            for active, px_key in ((cfg.has_call, "call_entry_px"), (cfg.has_put, "put_entry_px")):
                if not active:
                    continue
                leg_px = max(0.0, float(quotes.get(px_key) or 0.0))
                leg_prem = leg_px * cv
                notional_fee = eff_rate * spot * cv
                cap_fee = (0.20 * leg_prem) if leg_prem > 0.0 else notional_fee
                est_comm += min(notional_fee, cap_fee) * 1.18
            est_comm = round(est_comm, 6)
        slip_buf = round(base_cost * (cfg.fee_buffer_pct / 100.0), 6)
        total_req = round(base_cost + slip_buf + est_comm, 6)
        return {
            "base_cost_per_lot": round(base_cost, 6),
            "est_commission_per_lot": est_comm,
            "slippage_buffer_per_lot": slip_buf,
            "total_required_per_lot": total_req,
        }

    def _compute_next_ladder_trigger(self, cfg: OptionsStrategyConfig) -> Optional[float]:
        if self.entries_complete or len(self.tranches) >= cfg.max_tranches:
            return None
        if not self.tranches:
            return cfg.entry_spread if cfg.entry_spread > 0 else None
        prev_px = float(self.tranches[-1]["combined_entry_px"])
        step = cfg.ladder_step_pct / 100.0
        if cfg.side == "buy":
            return round(prev_px * (1.0 - step), 4)
        return round(prev_px * (1.0 + step), 4)

    def _estimate_position_rt_fee_usd(
        self,
        cfg: OptionsStrategyConfig,
        total_lots: int,
        avg_entry: float,
        q: Dict[str, Any],
        recorded_fee_sum: float = 0.0,
    ) -> float:
        """Estimate Delta Exchange India round-trip taker commission + 18% GST for the open position."""
        if cfg.fee_buffer_pct <= 0.0 or total_lots <= 0:
            return 0.0
        cv = float(cfg.contract_value or 0.0)
        if cfg.is_multi_leg:
            leg_qs = q.get("legs") or []
            spot = float(q.get("spot_price") or max([float(l.get("strike") or 0.0) for l in leg_qs] or [0.0]))
            eff_rate = max(float(cfg.taker_commission_rate or 0.0), 0.00015) * 2.0
            est_comm = 0.0
            for lq in leg_qs:
                qm = float(int(lq.get("qty_mult") or 1))
                leg_px = max(0.0, float(lq.get("entry_px") or 0.0))
                leg_prem = leg_px * cv
                notional_fee = eff_rate * spot * cv
                cap_fee = (0.20 * leg_prem) if leg_prem > 0.0 else notional_fee
                est_comm += qm * min(notional_fee, cap_fee) * 1.18
            calc = est_comm * float(total_lots)
            return round(calc if calc > 0.0 else recorded_fee_sum, 6)
        if cfg.is_future:
            rate = float(cfg.taker_commission_rate) if float(cfg.taker_commission_rate or 0.0) > 0.0 else 0.0005
            ref_px = avg_entry if avg_entry > 0 else float(q.get("combined_entry_px") or q.get("spot_price") or 0.0)
            if ref_px > 0 and cv > 0:
                return round(rate * 2.0 * ref_px * cv * 1.18 * float(total_lots), 6)
            return round(recorded_fee_sum, 6)
        spot = float(q.get("spot_price") or max(cfg.call_strike, cfg.put_strike, 0.0))
        eff_rate = max(float(cfg.taker_commission_rate or 0.0), 0.00015) * 2.0
        est_comm = 0.0
        for active, px_key in ((cfg.has_call, "call_entry_px"), (cfg.has_put, "put_entry_px")):
            if not active:
                continue
            leg_px = max(0.0, float(q.get(px_key) or 0.0))
            if leg_px <= 0.0 and avg_entry > 0.0:
                leg_px = avg_entry / float(max(1, cfg.leg_count))
            leg_prem = leg_px * cv
            notional_fee = eff_rate * spot * cv
            cap_fee = (0.20 * leg_prem) if leg_prem > 0.0 else notional_fee
            est_comm += min(notional_fee, cap_fee) * 1.18
        calc = est_comm * float(total_lots)
        return round(calc if calc > 0.0 else recorded_fee_sum, 6)

    def _compute_metrics_locked(self) -> Dict[str, Any]:
        cfg = self.config
        if not cfg:
            return {
                "total_lots": 0,
                "entered_tranches": 0,
                "max_tranches": 0,
                "avg_combined_entry": 0.0,
                "live_combined_px": 0.0,
                "total_entry_cost": 0.0,
                "combined_pnl_usd": 0.0,
                "combined_pnl_pct": 0.0,
                "gross_pnl_usd": 0.0,
                "est_rt_fee_usd": 0.0,
                "fee_adjust_active": False,
                "breakeven_fee_pct": 0.0,
                "total_margin_usd": 0.0,
                "margin_roe_pct": 0.0,
                "emergency_sl_pct": 0.0,
                "expiry_cutoff_mins": 120,
                "next_tranche_trigger": None,
                "sl_enabled": False,
                "tp_enabled": False,
                "tranches": [],
            }

        q = self.last_quotes or {}
        if cfg.is_multi_leg:
            if q.get("combined_exit_px") is not None:
                live_comb = float(q["combined_exit_px"])
            elif q.get("combined_mark_px") is not None:
                live_comb = float(q["combined_mark_px"])
            else:
                live_comb = 0.0
        else:
            live_comb = float(q.get("combined_exit_px") or q.get("combined_mark_px") or 0.0)
        cv = cfg.contract_value
        cost_div = self._cost_divisor(cfg)

        total_lots = sum(int(t["lots"]) for t in self.tranches)
        total_cost = sum(float(t["lots"]) * float(t["combined_entry_px"]) * cv / cost_div for t in self.tranches)
        avg_entry = (sum(float(t["lots"]) * float(t["combined_entry_px"]) for t in self.tranches) / total_lots) if total_lots > 0 else 0.0
        recorded_fee_sum = sum(float(t.get("est_rt_fee_usd") or 0.0) for t in self.tranches)
        fallback_lot_margin = self._cost_per_spread_lot(cfg, q) if (q.get("combined_entry_px") or 0) > 0 else 0.0
        total_margin_usd = sum(
            float(t["margin_cost_usd"])
            if t.get("margin_cost_usd") not in (None, "")
            else (
                (float(t["lots"]) * float(t["combined_entry_px"]) * cv / cost_div)
                if cfg.is_future or cfg.side == "buy"
                else (float(t["lots"]) * max(fallback_lot_margin, float(t["combined_entry_px"]) * cv))
            )
            for t in self.tranches
        )
        use_short_opt_margin_basis = bool(
            cfg.is_multi_leg
            or (
                (not cfg.is_future)
                and cfg.side == "sell"
                and cfg.short_option_margin_roe
                and cfg.fee_buffer_pct > 0.0
                and total_margin_usd > 0.0
            )
        )
        eff_cost_basis = total_margin_usd if (use_short_opt_margin_basis and total_margin_usd > 0.0) else total_cost
        fee_adj_active = bool(cfg.fee_adjust_pnl and cfg.fee_buffer_pct > 0.0 and total_lots > 0)
        est_rt_fee_usd = self._estimate_position_rt_fee_usd(cfg, total_lots, avg_entry, q, recorded_fee_sum) if (cfg.fee_buffer_pct > 0.0 and total_lots > 0) else 0.0

        live_leg_exit: Dict[str, float] = {}
        if cfg.is_multi_leg:
            for lq in (q.get("legs") or []):
                lid = str(lq.get("id") or "")
                if lid:
                    live_leg_exit[lid] = float(lq.get("exit_px") or lq.get("mark") or 0.0)

        enriched_tranches: List[Dict[str, Any]] = []
        multi_gross_total = 0.0
        for t in self.tranches:
            t_lots = int(t["lots"])
            t_ent = float(t["combined_entry_px"])
            t_cost = t_lots * t_ent * cv / cost_div
            t_margin = float(t["margin_cost_usd"]) if t.get("margin_cost_usd") not in (None, "") else (t_lots * max(fallback_lot_margin, t_ent * cv) if (not cfg.is_future and (cfg.side == "sell" or cfg.is_multi_leg)) else t_cost)
            t_basis = t_margin if use_short_opt_margin_basis and t_margin > 0 else t_cost
            t_fee = (est_rt_fee_usd * (float(t_lots) / float(total_lots))) if (fee_adj_active and total_lots > 0) else 0.0
            if cfg.is_multi_leg and t.get("legs"):
                t_gross_pnl = 0.0
                for tl in t["legs"]:
                    lid = str(tl.get("id") or "")
                    l_ext = live_leg_exit.get(lid, 0.0)
                    l_ent = float(tl.get("fill_px") or 0.0)
                    l_qm = float(int(tl.get("qty_mult") or 1))
                    l_sgn = 1.0 if tl.get("side") == "buy" else -1.0
                    if l_ext > 0.0:
                        t_gross_pnl += l_sgn * (l_ext - l_ent) * t_lots * l_qm * cv
                multi_gross_total += t_gross_pnl
                t_pnl = (t_gross_pnl - t_fee) if fee_adj_active else t_gross_pnl
                t_pct = (t_pnl / t_basis * 100.0) if t_basis > 0 else 0.0
            elif live_comb > 0:
                if cfg.side == "buy":
                    t_gross_pnl = (live_comb - t_ent) * t_lots * cv
                else:
                    t_gross_pnl = (t_ent - live_comb) * t_lots * cv
                t_pnl = (t_gross_pnl - t_fee) if fee_adj_active else t_gross_pnl
                t_pct = (t_pnl / t_basis * 100.0) if t_basis > 0 else 0.0
            else:
                t_gross_pnl = 0.0
                t_pnl = 0.0
                t_pct = 0.0
            enriched_tranches.append(
                {
                    **t,
                    "live_combined_px": round(live_comb, 4),
                    "cost_usd": round(t_basis, 4),
                    "margin_cost_usd": round(t_margin, 4),
                    "est_rt_fee_usd": round(t_fee, 4),
                    "gross_pnl_usd": round(t_gross_pnl, 4),
                    "pnl_usd": round(t_pnl, 4),
                    "pnl_pct": round(t_pct, 2),
                }
            )

        if cfg.is_multi_leg and total_lots > 0 and live_leg_exit:
            gross_pnl = multi_gross_total
            comb_pnl = (gross_pnl - est_rt_fee_usd) if fee_adj_active else gross_pnl
            comb_pct = (comb_pnl / eff_cost_basis * 100.0) if eff_cost_basis > 0 else 0.0
        elif total_lots > 0 and live_comb > 0:
            if cfg.side == "buy":
                gross_pnl = (live_comb - avg_entry) * total_lots * cv
            else:
                gross_pnl = (avg_entry - live_comb) * total_lots * cv
            comb_pnl = (gross_pnl - est_rt_fee_usd) if fee_adj_active else gross_pnl
            comb_pct = (comb_pnl / eff_cost_basis * 100.0) if eff_cost_basis > 0 else 0.0
        else:
            gross_pnl = 0.0
            comb_pnl = 0.0
            comb_pct = 0.0
        breakeven_fee_pct = round((est_rt_fee_usd / eff_cost_basis * 100.0), 2) if (eff_cost_basis > 0 and est_rt_fee_usd > 0) else 0.0
        margin_roe_pct = round((comb_pnl / total_margin_usd * 100.0), 2) if total_margin_usd > 0 else 0.0

        # Compute Strategy-Level Greeks (per 1 underlying unit AND scaled for open position lots * contract_value)
        if cfg.is_multi_leg:
            leg_qs = q.get("legs") or []
            if leg_qs and all(((lq.get("greeks") or {}).get("delta") is not None) for lq in leg_qs):
                u_delta = u_gamma = u_theta = u_vega = 0.0
                g_legs = []
                for lq in leg_qs:
                    lg = lq.get("greeks") or {}
                    lsgn = 1.0 if lq.get("side") == "buy" else -1.0
                    qm = float(int(lq.get("qty_mult") or 1))
                    d_v = float(lg.get("delta") or 0.0)
                    gm_v = float(lg.get("gamma") or 0.0)
                    th_v = float(lg.get("theta") or 0.0)
                    vg_v = float(lg.get("vega") or 0.0)
                    u_delta += lsgn * qm * d_v
                    u_gamma += lsgn * qm * gm_v
                    u_theta += lsgn * qm * th_v
                    u_vega += lsgn * qm * vg_v
                    g_legs.append({
                        "id": lq.get("id"),
                        "symbol": lq.get("symbol"),
                        "side": lq.get("side"),
                        "qty_mult": int(qm),
                        "delta": round(d_v, 6),
                        "gamma": round(gm_v, 8),
                        "theta": round(th_v, 4),
                        "vega": round(vg_v, 4),
                    })
                scale = float(total_lots) * cv
                greeks_out = {
                    "available": True,
                    "unit_delta": round(u_delta, 6),
                    "unit_gamma": round(u_gamma, 8),
                    "unit_theta": round(u_theta, 4),
                    "unit_vega": round(u_vega, 4),
                    "pos_delta": round(u_delta * scale, 6),
                    "pos_gamma": round(u_gamma * scale, 8),
                    "pos_theta": round(u_theta * scale, 4),
                    "pos_vega": round(u_vega * scale, 4),
                    "legs": g_legs,
                }
            else:
                greeks_out = {"available": False}
        elif cfg.is_future:
            f_delta = 1.0 if cfg.side == "buy" else -1.0
            scale = float(total_lots) * cv
            greeks_out: Dict[str, Any] = {
                "available": True,
                "unit_delta": f_delta,
                "unit_gamma": 0.0,
                "unit_theta": 0.0,
                "pos_delta": round(f_delta * scale, 6),
                "pos_gamma": 0.0,
                "pos_theta": 0.0,
                "future_delta": f_delta,
            }
        else:
            cg = q.get("call_greeks") or {}
            pg = q.get("put_greeks") or {}
            has_c_g = (not cfg.has_call) or (cg.get("delta") is not None)
            has_p_g = (not cfg.has_put) or (pg.get("delta") is not None)
            has_greeks = has_c_g and has_p_g and (cfg.has_call or cfg.has_put)
            if has_greeks:
                sign = 1.0 if cfg.side == "buy" else -1.0
                c_d = float(cg.get("delta") or 0.0) if cfg.has_call else 0.0
                p_d = float(pg.get("delta") or 0.0) if cfg.has_put else 0.0
                c_g = float(cg.get("gamma") or 0.0) if cfg.has_call else 0.0
                p_g = float(pg.get("gamma") or 0.0) if cfg.has_put else 0.0
                c_t = float(cg.get("theta") or 0.0) if cfg.has_call else 0.0
                p_t = float(pg.get("theta") or 0.0) if cfg.has_put else 0.0
                c_v = float(cg.get("vega") or 0.0) if cfg.has_call else 0.0
                p_v = float(pg.get("vega") or 0.0) if cfg.has_put else 0.0
                u_delta = sign * (c_d + p_d)
                u_gamma = sign * (c_g + p_g)
                u_theta = sign * (c_t + p_t)
                scale = float(total_lots) * cv
                greeks_out = {
                    "available": True,
                    "unit_delta": round(u_delta, 6),
                    "unit_gamma": round(u_gamma, 8),
                    "unit_theta": round(u_theta, 4),
                    "pos_delta": round(u_delta * scale, 6),
                    "pos_gamma": round(u_gamma * scale, 8),
                    "pos_theta": round(u_theta * scale, 4),
                    "call_delta": round(c_d, 6),
                    "put_delta": round(p_d, 6),
                    "call_gamma": round(c_g, 8),
                    "put_gamma": round(p_g, 8),
                    "call_theta": round(c_t, 4),
                    "put_theta": round(p_t, 4),
                    "call_vega": round(c_v, 4),
                    "put_vega": round(p_v, 4),
                }
            else:
                greeks_out = {"available": False}

        fee_px_offset = (est_rt_fee_usd / (float(total_lots) * float(cv))) if (fee_adj_active and total_lots > 0 and cv > 0) else 0.0
        tp_px, sl_px = self._compute_target_sl_spreads(cfg, avg_entry, total_lots, cv, cost_basis_usd=eff_cost_basis, fee_px_offset=fee_px_offset)
        tsl_spread_px: Optional[float] = None
        tsl_locked_usd: Optional[float] = None
        if total_lots > 0 and avg_entry > 0 and cfg.tsl_enabled and self.tsl_active and self.trailing_sl_pnl_pct is not None:
            locked_usd = eff_cost_basis * (self.trailing_sl_pnl_pct / 100.0)
            req_px_delta = (locked_usd / (float(total_lots) * float(cv))) + fee_px_offset
            if cfg.side == "buy":
                tsl_spread_px = round(max(0.0, avg_entry + req_px_delta), 2)
            else:
                tsl_spread_px = round(max(0.0, avg_entry - req_px_delta), 2)
            tsl_locked_usd = round(locked_usd, 4)

        tsl_valid_active = bool(
            cfg.tsl_enabled
            and self.tsl_active
            and total_lots > 0
            and self.trailing_sl_pnl_pct is not None
            and self.trailing_sl_pnl_pct >= 0.0
        )
        sl_trailed_active, eff_sl_pnl_pct, eff_sl_spread_px, eff_sl_loss_usd = self._compute_phase1_trailed_sl_locked(
            cfg, avg_entry, total_lots, eff_cost_basis, tsl_valid_active, fee_px_offset=fee_px_offset
        )
        return {
            "leg_count": cfg.leg_count,
            "is_single_leg": cfg.is_single_leg,
            "is_multi_leg": cfg.is_multi_leg,
            "is_future": cfg.is_future,
            "total_lots": total_lots,
            "entered_tranches": len(self.tranches),
            "max_tranches": cfg.max_tranches,
            "avg_combined_entry": round(avg_entry, 4),
            "live_combined_px": round(live_comb, 4),
            "price_source": cfg.price_source,
            "entry_px_basis": "LTP" if cfg.price_source == "ltp" else ("BID/ASK" if cfg.is_multi_leg else ("ASK" if cfg.side == "buy" else "BID")),
            "exit_px_basis": "LTP" if cfg.price_source == "ltp" else ("BID/ASK" if cfg.is_multi_leg else ("BID" if cfg.side == "buy" else "ASK")),
            "total_entry_cost": round(eff_cost_basis, 4),
            "total_margin_usd": round(total_margin_usd, 4),
            "margin_roe_pct": margin_roe_pct,
            "gross_pnl_usd": round(gross_pnl, 4),
            "est_rt_fee_usd": round(est_rt_fee_usd, 4),
            "fee_adjust_active": fee_adj_active,
            "short_option_margin_roe_active": use_short_opt_margin_basis,
            "breakeven_fee_pct": breakeven_fee_pct,
            "emergency_sl_pct": cfg.emergency_sl_pct,
            "expiry_cutoff_mins": cfg.expiry_cutoff_mins,
            "combined_pnl_usd": round(comb_pnl, 4),
            "combined_pnl_pct": round(comb_pct, 2),
            "target_spread_px": tp_px,
            "sl_spread_px": sl_px,
            "sl_trailed_active": sl_trailed_active,
            "effective_sl_pnl_pct": round(eff_sl_pnl_pct, 2) if sl_trailed_active and eff_sl_pnl_pct is not None else None,
            "effective_sl_spread_px": eff_sl_spread_px if sl_trailed_active else None,
            "effective_sl_loss_usd": eff_sl_loss_usd if sl_trailed_active else None,
            "next_tranche_trigger": self._compute_next_ladder_trigger(cfg),
            "sl_enabled": bool(self.entries_complete and total_lots > 0 and cfg.sl_value > 0),
            "tp_enabled": bool(total_lots > 0 and cfg.tp_value > 0),
            "tsl_enabled": bool(cfg.tsl_enabled),
            "tsl_active": tsl_valid_active,
            "tsl_effective_activate_pct": round(self._tsl_effective_activate_pct(cfg), 2),
            "peak_pnl_pct": round(self.peak_pnl_pct, 2) if total_lots > 0 else 0.0,
            "trailing_sl_pnl_pct": round(self.trailing_sl_pnl_pct, 2) if tsl_valid_active else None,
            "tsl_spread_px": tsl_spread_px if tsl_valid_active else None,
            "tsl_locked_usd": tsl_locked_usd if tsl_valid_active else None,
            "greeks": greeks_out,
            "tranches": enriched_tranches,
        }

    def _compute_phase1_trailed_sl_locked(
        self,
        cfg: OptionsStrategyConfig,
        avg_entry: float,
        total_lots: int,
        total_cost: float,
        tsl_valid_active: bool,
        fee_px_offset: float = 0.0,
    ) -> Tuple[bool, Optional[float], Optional[float], Optional[float]]:
        """Phase 1 continuous SL trail: shifts regular SL upward 1:1 with peak_pnl_pct from 0% up to eff_act%."""
        if not cfg.tsl_enabled or tsl_valid_active or cfg.sl_value <= 0 or total_lots <= 0 or avg_entry <= 0 or total_cost <= 0:
            return False, None, None, None
        if self.peak_pnl_pct <= 0.0:
            return False, None, None, None
        base_sl_pct = float(cfg.sl_value) if cfg.sl_mode == "pct" else (float(cfg.sl_value) / total_cost) * 100.0
        if base_sl_pct <= 0.0:
            return False, None, None, None
        eff_sl_pnl_pct = round(min(0.0, -base_sl_pct + float(self.peak_pnl_pct)), 4)
        eff_sl_loss_usd = total_cost * (eff_sl_pnl_pct / 100.0)
        px_delta = (eff_sl_loss_usd / (float(total_lots) * float(cfg.contract_value))) + fee_px_offset
        if cfg.side == "buy":
            eff_sl_spread_px = round(max(0.0, avg_entry + px_delta), 2)
        else:
            eff_sl_spread_px = round(max(0.0, avg_entry - px_delta), 2)
        return True, eff_sl_pnl_pct, eff_sl_spread_px, round(eff_sl_loss_usd, 4)

    def _compute_target_sl_spreads(
        self,
        cfg: OptionsStrategyConfig,
        avg_entry: float,
        total_lots: int,
        cv: float,
        cost_basis_usd: Optional[float] = None,
        fee_px_offset: float = 0.0,
    ) -> Tuple[Optional[float], Optional[float]]:
        if (avg_entry <= 0 and not cfg.is_multi_leg) or (cfg.is_multi_leg and avg_entry == 0) or total_lots <= 0 or cv <= 0:
            return None, None
        tp_px: Optional[float] = None
        sl_px: Optional[float] = None
        denom = float(total_lots) * float(cv)
        cost_div = self._cost_divisor(cfg)
        basis = float(cost_basis_usd) if (cost_basis_usd is not None and cost_basis_usd > 0) else (abs(avg_entry) * denom / cost_div)
        if cfg.tp_value > 0:
            tp_usd = (basis * (cfg.tp_value / 100.0)) if cfg.tp_mode == "pct" else float(cfg.tp_value)
            tp_delta = (tp_usd / denom) + fee_px_offset
            tp_px = (avg_entry + tp_delta) if cfg.side == "buy" else (avg_entry - tp_delta if cfg.is_multi_leg else max(0.0, avg_entry - tp_delta))
            tp_px = round(tp_px, 2)
        if cfg.sl_value > 0:
            sl_usd = (basis * (cfg.sl_value / 100.0)) if cfg.sl_mode == "pct" else float(cfg.sl_value)
            sl_delta = (sl_usd / denom) - fee_px_offset
            sl_px = (avg_entry - sl_delta if cfg.is_multi_leg else max(0.0, avg_entry - sl_delta)) if cfg.side == "buy" else (avg_entry + sl_delta)
            sl_px = round(sl_px, 2)
        return tp_px, sl_px

    def _check_cross_lock_locked(self, cfg: OptionsStrategyConfig, context: str) -> Optional[Dict[str, Any]]:
        if self._check_cross_lock is None:
            return None
        try:
            res = self._check_cross_lock(cfg, context)
            if isinstance(res, dict) and res.get("conflict"):
                return res
        except Exception as exc:
            self._log("CROSS_LOCK_ERR", f"Cross-strategy lock check failed ({context}): {exc}")
        return None

    def _apply_dual_session_to_cfg_locked(self, base_cfg: OptionsStrategyConfig, sess: Dict[str, Any]) -> OptionsStrategyConfig:
        """Build a clean OptionsStrategyConfig for the active dual-schedule session while preserving global guards."""
        st, sd = normalize_strategy_type(sess.get("strategy_type", "strangle"), sess.get("side", "buy"))
        is_fut = st == "future"
        lev = max(1, min(200, int(sess.get("leverage") or 1)))
        if sd == "buy" and (not is_fut) and st not in MULTI_LEG_TYPES:
            lev = 1
        return OptionsStrategyConfig.from_dict(
            {
                **base_cfg.to_dict(),
                "strategy_type": st,
                "side": sd,
                "expiry_bucket": "perp" if is_fut else str(sess.get("expiry_bucket") or "1dte"),
                "settlement_time": "",
                "otm_pct": 0.0 if st in ("straddle", "future", "iron_butterfly") else float(sess.get("otm_pct") if sess.get("otm_pct") is not None else 3.0),
                "wing_pct": float(sess.get("wing_pct") or 2.0),
                "ratio_mult": int(sess.get("ratio_mult") or 2),
                "leverage": lev,
                "max_tranches": max(1, min(10, int(sess.get("max_tranches") or 1))),
                "ladder_step_pct": max(0.1, min(90.0, float(sess.get("ladder_step_pct") or 10.0))),
                "tp_mode": str(sess.get("tp_mode") or "pct"),
                "tp_value": float(sess.get("tp_value") if sess.get("tp_value") is not None else 0.0),
                "sl_mode": str(sess.get("sl_mode") or "pct"),
                "sl_value": float(sess.get("sl_value") if sess.get("sl_value") is not None else 0.0),
                "tsl_enabled": bool(sess.get("tsl_enabled", False)),
                "tsl_activate_pct": float(sess.get("tsl_activate_pct") if sess.get("tsl_activate_pct") is not None else 10.0),
                "tsl_trail_pct": float(sess.get("tsl_trail_pct") if sess.get("tsl_trail_pct") is not None else 5.0),
                "short_option_margin_roe": bool(sess.get("short_option_margin_roe", True)),
                "auto_reenter": bool(sess.get("auto_reenter", False)),
                "entry_spread": 0.0,
                "schedule_enabled": True,
                "schedule_start_time": str(sess.get("start_time") or "06:00 PM"),
                "schedule_stop_time": str(sess.get("stop_time") or "10:00 PM"),
                "schedule_days": str(sess.get("days") or "all"),
                "schedule_exit_on_stop": bool(sess.get("exit_on_stop", True)),
                "dual_schedule_enabled": True,
                "dual_sessions": [dict(s) for s in base_cfg.dual_sessions],
                "reenter_strategy_type": "",
                "reenter_otm_pct": None,
                "reenter_wing_pct": None,
                "reenter_ratio_mult": None,
                "reenter_side": "",
                "reenter_expiry_bucket": "",
                "reenter_underlying": "",
                "next_rules": {},
            }
        )

    def start(self, body: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            cfg = OptionsStrategyConfig.from_dict(body)
            if cfg.is_multi_leg:
                if len(cfg.legs) < 2 or any(not l.get("symbol") for l in cfg.legs):
                    return {"success": False, "error": "Multi-leg spread requires at least 2 valid option leg symbols."}
            elif cfg.is_future and not cfg.future_symbol:
                return {"success": False, "error": "Perpetual future symbol is required."}
            elif not cfg.is_future:
                if cfg.has_call and not cfg.call_symbol:
                    return {"success": False, "error": "Call option symbol is required."}
                if cfg.has_put and not cfg.put_symbol:
                    return {"success": False, "error": "Put option symbol is required."}

            # If resuming a stopped strategy on the exact same contracts with open tranches, keep tranches intact!
            same_open = (
                self.config is not None
                and self.status == "STOPPED"
                and len(self.tranches) > 0
                and self.config.strategy_type == cfg.strategy_type
                and self.config.future_symbol == cfg.future_symbol
                and self.config.call_symbol == cfg.call_symbol
                and self.config.put_symbol == cfg.put_symbol
                and self.config.active_symbols() == cfg.active_symbols()
                and self.config.mode == cfg.mode
                and self.config.side == cfg.side
            )
            if not same_open and not body.get("cross_lock_override"):
                conflict = self._check_cross_lock_locked(cfg, "start")
                if conflict:
                    summary = str(conflict.get("summary") or "Blocked by Cross-Strategy Symbol Lock.")
                    self._log("CROSS_LOCK_BLOCKED", f"Start blocked by Cross-Strategy Lock: {summary}")
                    self._save_state_locked()
                    return {
                        "success": False,
                        "error": summary,
                        "cross_lock_conflict": conflict,
                    }
            self.config = cfg
            if cfg.side == "sell" or cfg.is_future or cfg.has_short_leg:
                cfg.leverage = self._apply_short_leverage_locked(cfg)
            if self.status == "PAUSED_SESSION_SL":
                self.session_sl_count = 0
            self._clear_session_resume_locked()
            self._sync_session_window_locked()

            if not same_open:
                self.tranches = []
                self.entries_complete = False
                self.entries_complete_reason = ""
                self.realized_pnl_usd = 0.0
                self.exit_summary = None
                self.pending_exit = None
                self._schedule_fresh_on_open = False
                self.active_dual_session_id = ""
                self.dual_completed_keys = {}
                self._reset_tsl_state_locked()
                self.status = "ARMED_WAITING_T1"
            else:
                # Re-evaluate completion if user changed max_tranches
                if len(self.tranches) >= cfg.max_tranches:
                    self.entries_complete = True
                    self.entries_complete_reason = "ALL_TRANCHES_FILLED"
                    self.status = "ENTRIES_COMPLETE"
                else:
                    self.status = "ENTRIES_COMPLETE" if self.entries_complete else "LADDERING"

            self.running = True
            self._consecutive_call_errors = 0
            lev_note = f" · Lev {cfg.leverage}x" if (cfg.side == "sell" or cfg.is_future or cfg.has_short_leg) else ""
            win_note = (
                f" · Window {cfg.schedule_start_time}–{cfg.schedule_stop_time} IST ({cfg.schedule_days.upper()})"
                if cfg.schedule_enabled
                else ""
            )
            self._log(
                "START",
                f"Started Cycle #{self.cycle_no} {cfg.mode.upper()} {cfg.strategy_label()} "
                f"({cfg.contracts_label()}){lev_note}{win_note} · {cfg.max_tranches} tranches (step {cfg.ladder_step_pct}%) · "
                f"TP {cfg.tp_value}{'%' if cfg.tp_mode == 'pct' else ' USD'} · "
                f"SL {cfg.sl_value}{'%' if cfg.sl_mode == 'pct' else ' USD'} (locked until entries complete) · "
                f"Auto Re-Enter: {'ON' if cfg.auto_reenter else 'OFF'}",
            )
            self._save_state_locked()

        # Immediately evaluate Tick 1 so Tranche 1 enters right away if Entry Spread is 0 / already met!
        self.tick()
        return self.snapshot()

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            had_pending = self.pending_exit is not None or self.status == "EXITING_RETRY"
            if self.running or self.status in ("PAUSED_SESSION_SL", "PAUSED_NEXT_SESSION", "PAUSED_SCHEDULE_WINDOW", "EXITING_RETRY") or self.pending_exit is not None:
                was_sched = self.status in ("PAUSED_SESSION_SL", "PAUSED_NEXT_SESSION")
                was_win = self.status == "PAUSED_SCHEDULE_WINDOW"
                self.running = False
                self.pending_exit = None
                self._schedule_fresh_on_open = False
                self.active_dual_session_id = ""
                self._clear_session_resume_locked()
                if self.status not in ("EXITED_TP", "EXITED_TSL", "EXITED_SL", "EXITED_MANUAL", "EXITED_SCHEDULE_STOP", "IDLE"):
                    self.status = "STOPPED"
                if had_pending:
                    msg = "Strategy stopped by user — pending exit retries halted. Open tranches (if any) remain on exchange until closed or Force Exited."
                elif was_win:
                    msg = "Trading time window schedule stopped by user."
                elif was_sched:
                    msg = "Scheduled 5:31 PM IST session auto-start cancelled by user."
                else:
                    msg = "Strategy monitor paused/stopped by user. Open tranches (if any) remain open until resumed or Force Exited."
                self._log("STOP", msg)
                self._save_state_locked()
            return self.snapshot()

    def reset(self) -> Dict[str, Any]:
        with self._lock:
            if self.running:
                return {"success": False, "error": "Stop or Force Exit the running strategy before resetting."}
            self.config = None
            self.status = "IDLE"
            self.entries_complete = False
            self.entries_complete_reason = ""
            self.tranches = []
            self.realized_pnl_usd = 0.0
            self.exit_summary = None
            self.pending_exit = None
            self.cycle_no = 1
            self.last_quotes = {}
            self._consecutive_call_errors = 0
            self._reset_tsl_state_locked()
            self.session_sl_count = 0
            self._schedule_fresh_on_open = False
            self.active_dual_session_id = ""
            self.dual_completed_keys = {}
            self._clear_session_resume_locked()
            self.logs = []
            self._save_state_locked()
            return self.snapshot()

    def _enter_tranche_locked(self, cfg: OptionsStrategyConfig, quotes: Dict[str, Any]) -> bool:
        if len(self.tranches) == 0:
            conflict = self._check_cross_lock_locked(cfg, "tranche_1")
            if conflict:
                summary = str(conflict.get("summary") or "Blocked by Cross-Strategy Symbol Lock.")
                self.running = False
                self.status = "STOPPED"
                self._clear_session_resume_locked()
                self._log("CROSS_LOCK_BLOCKED", f"Tranche 1 blocked by Cross-Strategy Lock: {summary}")
                self._save_state_locked()
                return False
        tranche_no = len(self.tranches) + 1
        remaining = max(1, cfg.max_tranches - len(self.tranches))
        avail_raw = self._get_avail_balance(cfg.mode)
        if avail_raw is None:
            # Transient network/sleep/API failure fetching wallet balance — NEVER falsely stop strategy or unlock SL!
            now_ts = int(time.time())
            if now_ts - self._last_bal_warn_ts >= 30:
                self._last_bal_warn_ts = now_ts
                self._log(
                    "BALANCE_RETRY",
                    f"Transient API/network error fetching {cfg.mode.upper()} wallet balance for Tranche {tranche_no}/{cfg.max_tranches}. "
                    f"Strategy remains active and will retry automatically.",
                )
                self._save_state_locked()
            return False
        avail = float(avail_raw)
        raw_budget = avail / float(remaining)
        req = self._precalc_lot_requirement(cfg, quotes)
        req_per_lot = req["total_required_per_lot"]
        base_per_lot = req["base_cost_per_lot"]
        comm_per_lot = req["est_commission_per_lot"]
        req_detail = (
            f"req ${req_per_lot:.4f}/lot (Base ${base_per_lot:.4f} + Fee/GST ${comm_per_lot:.4f} + Slip {cfg.fee_buffer_pct:g}%)"
            if cfg.fee_buffer_pct > 0.0
            else f"${req_per_lot:.4f}/lot"
        )

        lots = int(math.floor(raw_budget / req_per_lot)) if req_per_lot > 0 and raw_budget > 0 else 0
        used_total_funds_fallback = False
        alloc_divisor = remaining

        # EXACT USER RULE: On any subsequent tranche (Tranche >= 2), if Avail/remaining < 1 strategy lot,
        # check TOTAL available funds (Avail/1) to place the final order and immediately activate SL!
        if lots < 1 and len(self.tranches) >= 1 and remaining > 1:
            fallback_lots = int(math.floor(avail / req_per_lot)) if req_per_lot > 0 and avail > 0 else 0
            if fallback_lots >= 1:
                lots = fallback_lots
                raw_budget = avail
                alloc_divisor = 1
                used_total_funds_fallback = True
                self._log(
                    "TOTAL_FUNDS_FALLBACK",
                    f"Tranche {tranche_no}/{cfg.max_tranches}: Avail/${remaining} (${avail / float(remaining):.2f}) < 1 lot ({req_detail}). "
                    f"Using TOTAL available funds (${avail:.2f}) for {lots} lot(s) and activating Stop Loss.",
                )

        # Hard pre-order safety guard: total estimated requirement across ALL active legs must never exceed available balance
        while lots >= 1 and (lots * req_per_lot) > avail + 1e-9:
            lots -= 1

        if lots < 1:
            if len(self.tranches) >= 1:
                # Even total available funds cannot cover 1 strategy lot + commission/GST -> entries deemed COMPLETE, enable SL!
                self.entries_complete = True
                self.entries_complete_reason = "INSUFFICIENT_FUNDS"
                self.status = "ENTRIES_COMPLETE"
                self._log(
                    "ENTRIES_COMPLETE",
                    f"Insufficient funds for Tranche {tranche_no}/{cfg.max_tranches} "
                    f"(total avail ${avail:.2f} < 1 lot {req_detail}). "
                    f"Entries deemed COMPLETE — Stop Loss exit is now ENABLED.",
                )
            else:
                self.running = False
                self.status = "STOPPED"
                self._log(
                    "INSUFFICIENT_FUNDS",
                    f"Insufficient funds for Tranche 1/{cfg.max_tranches}: avail ${avail:.2f} / {remaining} = ${raw_budget:.2f} "
                    f"< 1 lot {req_detail}. No order placed — strategy stopped.",
                )
            self._save_state_locked()
            return False

        # Pre-flight Guard 1: Expiry gamma safety cutoff (blocks T1 AND laddering within expiry_cutoff_mins of settlement)
        if (not cfg.is_future) and cfg.settlement_time:
            exp_info = classify_expiry_bucket(
                cfg.settlement_time,
                now_utc=datetime.datetime.utcfromtimestamp(self._now()),
            )
            cutoff_mins = max(15, int(cfg.expiry_cutoff_mins or 120))
            cutoff_hrs = float(cutoff_mins) / 60.0
            if float(exp_info.get("dte_hours", 99.0)) < cutoff_hrs:
                mins_left = int(round(float(exp_info.get("dte_hours", 0.0)) * 60))
                if len(self.tranches) >= 1:
                    self.entries_complete = True
                    self.entries_complete_reason = "EXPIRY_CUTOFF"
                    self.status = "ENTRIES_COMPLETE"
                    self._log(
                        "ENTRIES_COMPLETE",
                        f"Blocked Tranche {tranche_no}/{cfg.max_tranches} on {cfg.contracts_label()}: contract expires in {mins_left} min (< {cutoff_mins} min cutoff). "
                        f"Entries deemed COMPLETE — Stop Loss exit is now ENABLED.",
                    )
                elif cfg.auto_resume_next_session:
                    s_info = self._schedule_next_session_locked("EXPIRY_CUTOFF")
                    self._log(
                        "EXPIRY_CUTOFF",
                        f"Refused Tranche 1 on {cfg.contracts_label()}: contract expires in {mins_left} min (< {cutoff_mins} min safety cutoff). "
                        f"Auto-paused — will auto-start fresh next session at {s_info['next_resume_label']}.",
                    )
                else:
                    self.running = False
                    self.status = "STOPPED"
                    self._clear_session_resume_locked()
                    self._log(
                        "EXPIRY_CUTOFF",
                        f"Refused Tranche 1 on {cfg.contracts_label()}: contract expires in {mins_left} min (< {cutoff_mins} min safety cutoff). Strategy stopped cleanly.",
                    )
                self._save_state_locked()
                return False

        # Pre-flight Guard 2: Verify active leg(s) have live actionable book liquidity before firing orders!
        if cfg.is_multi_leg:
            leg_qs = list(quotes.get("legs") or [])
            missing_liq = []
            for lq in leg_qs:
                side_b = "ASK" if lq.get("side") == "buy" else "BID"
                px_b = float(lq.get("ask") if lq.get("side") == "buy" else lq.get("bid") or 0.0)
                if px_b <= 0.0:
                    missing_liq.append(f"{lq.get('symbol')} ({side_b}=0)")
            if missing_liq:
                now_ts = int(time.time())
                if now_ts - self._last_liq_warn_ts >= 30:
                    self._last_liq_warn_ts = now_ts
                    self._log(
                        "LIQUIDITY_WAIT",
                        f"Skipping Tranche {tranche_no}/{cfg.max_tranches} entry — empty order book on {', '.join(missing_liq)}. "
                        f"Waiting for full multi-leg liquidity (no partial entry placed).",
                    )
                    self._save_state_locked()
                return False

            # Snapshot open sizes for transient retry safety
            open_before: Dict[str, Optional[int]] = {}
            if self._get_leg_open_size is not None:
                for lq in leg_qs:
                    sym = lq["symbol"]
                    if sym not in open_before:
                        try:
                            open_before[sym] = self._get_leg_open_size(cfg.mode, sym)
                        except Exception:
                            open_before[sym] = None

            # Execute BUY (protective) legs FIRST, then SELL (short risk) legs!
            ordered_legs = sorted(leg_qs, key=lambda l: (0 if l.get("side") == "buy" else 1))
            filled_legs: List[Tuple[Dict[str, Any], int, float]] = []
            failed_leg: Optional[Dict[str, Any]] = None
            failed_res: Optional[Dict[str, Any]] = None

            for lq in ordered_legs:
                sym = lq["symbol"]
                l_side = lq["side"]
                l_qty = lots * int(lq.get("qty_mult") or 1)
                ent_px = float(lq.get("entry_px") or 0.0)
                res = self._place_market_order(cfg.mode, sym, l_side, l_qty, ent_px, False)
                if not self._order_filled_ok(res) and self._is_transient_transport_error(res):
                    time.sleep(0.35)
                    already = False
                    before_sz = open_before.get(sym)
                    if self._get_leg_open_size is not None and before_sz is not None:
                        now_sz = self._get_leg_open_size(cfg.mode, sym)
                        if now_sz is not None and now_sz >= before_sz + l_qty:
                            already = True
                            res = {"success": True, "result": {"fill_price": ent_px}}
                    if not already:
                        res = self._place_market_order(cfg.mode, sym, l_side, l_qty, ent_px, False)
                if not self._order_filled_ok(res):
                    failed_leg = lq
                    failed_res = res
                    break
                filled_legs.append((lq, l_qty, self._extract_fill_px(res, ent_px)))

            if failed_leg is not None:
                msg = self._extract_order_error(failed_res, f"{failed_leg['symbol']} order rejected")
                unwind_errs = []
                for flq, fqty, _ in reversed(filled_legs):
                    u_side = "sell" if flq["side"] == "buy" else "buy"
                    u_ok = False
                    for _ in range(3):
                        u_res = self._place_market_order(cfg.mode, flq["symbol"], u_side, fqty, float(flq.get("exit_px") or flq.get("entry_px") or 0.0), True)
                        if self._order_filled_ok(u_res):
                            u_ok = True
                            break
                        time.sleep(0.35)
                    if not u_ok:
                        unwind_errs.append(flq["symbol"])
                self._log(
                    "ORDER_ERROR",
                    f"Tranche {tranche_no} leg ({failed_leg['symbol']}) rejected ({msg}); "
                    + (
                        f"rolled back {len(filled_legs)} filled leg(s) cleanly."
                        if not unwind_errs
                        else f"WARNING: rollback failed on {', '.join(unwind_errs)} — verify exchange positions!"
                    ),
                )
                if len(self.tranches) >= 1:
                    self.entries_complete = True
                    self.entries_complete_reason = "INSUFFICIENT_FUNDS" if "insufficient" in msg.lower() else "LEG_REJECTED_HALTED"
                    self.status = "ENTRIES_COMPLETE"
                    self._log("ENTRIES_COMPLETE", f"Circuit breaker: halted further entries after {failed_leg['symbol']} rejection — SL now ENABLED on open tranches.")
                else:
                    fatal_auth = self._is_fatal_auth_error(failed_res)
                    if cfg.auto_resume_next_session and not fatal_auth:
                        s_info = self._schedule_next_session_locked("ENTRY_HALTED")
                        self._log("ENTRY_HALTED", f"Circuit breaker: multi-leg entry failed ({msg}). Auto-paused until {s_info['next_resume_label']}.")
                    else:
                        self.running = False
                        self.status = "STOPPED"
                        self._clear_session_resume_locked()
                        self._log("ENTRY_HALTED", f"Circuit breaker: strategy stopped after {failed_leg['symbol']} failed ({msg}).")
                self._save_state_locked()
                return False

            self._consecutive_call_errors = 0
            fill_by_id = {flq["id"]: fpx for flq, _, fpx in filled_legs}
            orient = 1.0 if cfg.side == "buy" else -1.0
            comb_fill = 0.0
            tranche_legs_rec: List[Dict[str, Any]] = []
            for lq in leg_qs:
                fpx = float(fill_by_id[lq["id"]])
                lsgn = 1.0 if lq["side"] == "buy" else -1.0
                qm = int(lq.get("qty_mult") or 1)
                comb_fill += orient * lsgn * qm * fpx
                tranche_legs_rec.append({
                    "id": lq["id"],
                    "role": lq["role"],
                    "label": lq["label"],
                    "symbol": lq["symbol"],
                    "strike": float(lq.get("strike") or 0.0),
                    "side": lq["side"],
                    "qty_mult": qm,
                    "fill_px": round(fpx, 4),
                })
            comb_fill = round(comb_fill, 4)
            tranche_rec = {
                "tranche_no": tranche_no,
                "ts": int(time.time()),
                "lots": lots,
                "call_symbol": "",
                "put_symbol": "",
                "call_fill_px": 0.0,
                "put_fill_px": 0.0,
                "legs": tranche_legs_rec,
                "combined_entry_px": comb_fill,
                "available_at_entry": round(avail, 2),
                "allocation_divisor": alloc_divisor,
                "budget_usd": round(raw_budget, 2),
                "margin_cost_usd": round(base_per_lot * lots, 4),
                "est_rt_fee_usd": round(comm_per_lot * lots, 6),
                "total_funds_fallback": used_total_funds_fallback,
            }
            self.tranches.append(tranche_rec)
            if len(self.tranches) > 1 and not self.tsl_active:
                self.peak_pnl_pct = 0.0
            if used_total_funds_fallback:
                self.entries_complete = True
                self.entries_complete_reason = "TOTAL_FUNDS_DEPLOYED"
                self.status = "ENTRIES_COMPLETE"
                sl_note = "Total available funds deployed — entries COMPLETE & Stop Loss exit is now ENABLED."
            elif len(self.tranches) >= cfg.max_tranches:
                self.entries_complete = True
                self.entries_complete_reason = "ALL_TRANCHES_FILLED"
                self.status = "ENTRIES_COMPLETE"
                sl_note = "ALL tranches filled — Stop Loss exit is now ENABLED."
            else:
                self.status = "LADDERING"
                nxt = self._compute_next_ladder_trigger(cfg)
                sl_note = f"Next ladder trigger: {nxt} · SL locked until all {cfg.max_tranches} tranches enter."
            legs_str = " ".join(f"{'+' if tl['side']=='buy' else '-'}{tl['qty_mult']} {tl['symbol']}@{tl['fill_px']:.2f}" for tl in tranche_legs_rec)
            self._log(
                "TRANCHE_FILL",
                f"Tranche {tranche_no}/{cfg.max_tranches} {cfg.strategy_label()} {lots} lots (Net {comb_fill:+.2f} · {legs_str} "
                f"· Budget ${raw_budget:.2f} = avail/{alloc_divisor}). {sl_note}",
            )
            self._save_state_locked()
            return True

        if cfg.is_future:
            side_book = "BID" if cfg.side == "sell" else "ASK"
            f_liq = float(quotes.get("future_bid") if cfg.side == "sell" else quotes.get("future_ask") or 0.0)
            if f_liq <= 0.0:
                now_ts = int(time.time())
                if now_ts - self._last_liq_warn_ts >= 30:
                    self._last_liq_warn_ts = now_ts
                    self._log(
                        "LIQUIDITY_WAIT",
                        f"Skipping Tranche {tranche_no}/{cfg.max_tranches} entry — empty order book on {cfg.future_symbol} ({side_book}=0). Waiting for live liquidity.",
                    )
                    self._save_state_locked()
                return False

            fut_open_before: Optional[int] = None
            if self._get_leg_open_size is not None:
                try:
                    fut_open_before = self._get_leg_open_size(cfg.mode, cfg.future_symbol)
                except Exception:
                    fut_open_before = None

            f_res = self._place_market_order(cfg.mode, cfg.future_symbol, cfg.side, lots, quotes["future_entry_px"], False)
            if not self._order_filled_ok(f_res) and self._is_transient_transport_error(f_res):
                time.sleep(0.35)
                filled_already = False
                if self._get_leg_open_size is not None and fut_open_before is not None:
                    f_now = self._get_leg_open_size(cfg.mode, cfg.future_symbol)
                    if f_now is not None and f_now >= fut_open_before + lots:
                        filled_already = True
                        f_res = {"success": True, "result": {"fill_price": quotes["future_entry_px"]}}
                if not filled_already:
                    f_res = self._place_market_order(cfg.mode, cfg.future_symbol, cfg.side, lots, quotes["future_entry_px"], False)

            if not self._order_filled_ok(f_res):
                msg = self._extract_order_error(f_res, "Future order rejected/unfilled")
                self._consecutive_call_errors += 1
                self._log("ORDER_ERROR", f"Tranche {tranche_no} Future ({cfg.future_symbol}) rejected: {msg}")
                is_transient = self._is_transient_transport_error(f_res)
                is_hard_err = ("insufficient" in msg.lower()) or ("expired" in msg.lower()) or ("inactive" in msg.lower())
                if len(self.tranches) >= 1 and (is_hard_err or (not is_transient and self._consecutive_call_errors >= 2)):
                    self.entries_complete = True
                    self.entries_complete_reason = "INSUFFICIENT_FUNDS" if "insufficient" in msg.lower() else "LEG_REJECTED_HALTED"
                    self.status = "ENTRIES_COMPLETE"
                    self._log(
                        "ENTRIES_COMPLETE",
                        f"Halted further ladder entries after Future rejection ({msg}) — SL now ENABLED on open tranches.",
                    )
                elif len(self.tranches) == 0 and (is_hard_err or (not is_transient and self._consecutive_call_errors >= 2)):
                    fatal_auth = self._is_fatal_auth_error(f_res)
                    if cfg.auto_resume_next_session and not fatal_auth:
                        s_info = self._schedule_next_session_locked("ENTRY_HALTED")
                        self._log(
                            "ENTRY_HALTED",
                            f"Strategy auto-paused after Future rejection ({msg}). "
                            f"Auto-paused — will auto-start fresh next session at {s_info['next_resume_label']}.",
                        )
                    else:
                        self.running = False
                        self.status = "STOPPED"
                        self._clear_session_resume_locked()
                        self._log(
                            "ENTRY_HALTED",
                            f"Strategy auto-stopped after Future rejection ({msg}) to prevent repeated order retries.",
                        )
                self._save_state_locked()
                return False

            self._consecutive_call_errors = 0
            f_fill = self._extract_fill_px(f_res, quotes["future_entry_px"])
            tranche_rec = {
                "tranche_no": tranche_no,
                "ts": int(time.time()),
                "lots": lots,
                "future_symbol": cfg.future_symbol,
                "future_fill_px": round(f_fill, 4),
                "call_symbol": "",
                "put_symbol": "",
                "call_fill_px": 0.0,
                "put_fill_px": 0.0,
                "combined_entry_px": round(f_fill, 4),
                "available_at_entry": round(avail, 2),
                "allocation_divisor": alloc_divisor,
                "budget_usd": round(raw_budget, 2),
                "margin_cost_usd": round(base_per_lot * lots, 4),
                "est_rt_fee_usd": round(comm_per_lot * lots, 6),
                "total_funds_fallback": used_total_funds_fallback,
            }
            self.tranches.append(tranche_rec)
            if len(self.tranches) > 1 and not self.tsl_active:
                self.peak_pnl_pct = 0.0
            if used_total_funds_fallback:
                self.entries_complete = True
                self.entries_complete_reason = "TOTAL_FUNDS_DEPLOYED"
                self.status = "ENTRIES_COMPLETE"
                sl_note = "Total available funds deployed — entries COMPLETE & Stop Loss exit is now ENABLED."
            elif len(self.tranches) >= cfg.max_tranches:
                self.entries_complete = True
                self.entries_complete_reason = "ALL_TRANCHES_FILLED"
                self.status = "ENTRIES_COMPLETE"
                sl_note = "ALL tranches filled — Stop Loss exit is now ENABLED."
            else:
                self.status = "LADDERING"
                nxt = self._compute_next_ladder_trigger(cfg)
                sl_note = f"Next ladder trigger: {nxt} · SL locked until all {cfg.max_tranches} tranches enter."
            self._log(
                "TRANCHE_FILL",
                f"Tranche {tranche_no}/{cfg.max_tranches} {cfg.side.upper()} {lots} lots @ {f_fill:.2f} (FUT:{cfg.future_symbol} · {cfg.leverage}x "
                f"· Budget ${raw_budget:.2f} = avail/{alloc_divisor}). {sl_note}",
            )
            self._save_state_locked()
            return True

        if cfg.side == "sell":
            c_liq = float(quotes.get("call_bid") or 0.0)
            p_liq = float(quotes.get("put_bid") or 0.0)
            side_book = "BID"
        else:
            c_liq = float(quotes.get("call_ask") or 0.0)
            p_liq = float(quotes.get("put_ask") or 0.0)
            side_book = "ASK"
        c_liq_bad = cfg.has_call and c_liq <= 0.0
        p_liq_bad = cfg.has_put and p_liq <= 0.0
        if c_liq_bad or p_liq_bad:
            now_ts = int(time.time())
            if now_ts - self._last_liq_warn_ts >= 30:
                self._last_liq_warn_ts = now_ts
                missing = []
                if c_liq_bad:
                    missing.append(f"{cfg.call_symbol} ({side_book}=0)")
                if p_liq_bad:
                    missing.append(f"{cfg.put_symbol} ({side_book}=0)")
                liq_note = "two-sided liquidity (no single-leg entry placed)" if not cfg.is_single_leg else "live liquidity"
                self._log(
                    "LIQUIDITY_WAIT",
                    f"Skipping Tranche {tranche_no}/{cfg.max_tranches} entry — empty order book on {', '.join(missing)}. "
                    f"Waiting for {liq_note}.",
                )
                self._save_state_locked()
            return False

        # Snapshot current open sizes before entry so any transient network error can be reconciled safely (no duplicate fills!)
        call_open_before: Optional[int] = None
        put_open_before: Optional[int] = None
        if self._get_leg_open_size is not None:
            try:
                if cfg.has_call:
                    call_open_before = self._get_leg_open_size(cfg.mode, cfg.call_symbol)
                if cfg.has_put:
                    put_open_before = self._get_leg_open_size(cfg.mode, cfg.put_symbol)
            except Exception:
                call_open_before = None
                put_open_before = None

        # Place Call leg at MARKET (if active)
        c_res: Optional[Dict[str, Any]] = None
        if cfg.has_call:
            c_res = self._place_market_order(cfg.mode, cfg.call_symbol, cfg.side, lots, quotes["call_entry_px"], False)
            if not self._order_filled_ok(c_res) and self._is_transient_transport_error(c_res):
                time.sleep(0.35)
                filled_already = False
                if self._get_leg_open_size is not None and call_open_before is not None:
                    c_now = self._get_leg_open_size(cfg.mode, cfg.call_symbol)
                    if c_now is not None and c_now >= call_open_before + lots:
                        filled_already = True
                        c_res = {"success": True, "result": {"fill_price": quotes["call_entry_px"]}}
                if not filled_already:
                    c_res = self._place_market_order(cfg.mode, cfg.call_symbol, cfg.side, lots, quotes["call_entry_px"], False)

            if not self._order_filled_ok(c_res):
                msg = self._extract_order_error(c_res, "Call order rejected/unfilled")
                self._consecutive_call_errors += 1
                self._log("ORDER_ERROR", f"Tranche {tranche_no} Call leg ({cfg.call_symbol}) rejected: {msg}")
                is_transient = self._is_transient_transport_error(c_res)
                is_hard_err = ("insufficient" in msg.lower()) or ("expired" in msg.lower()) or ("inactive" in msg.lower())
                if len(self.tranches) >= 1 and (is_hard_err or (not is_transient and self._consecutive_call_errors >= 2)):
                    self.entries_complete = True
                    self.entries_complete_reason = "INSUFFICIENT_FUNDS" if "insufficient" in msg.lower() else "LEG_REJECTED_HALTED"
                    self.status = "ENTRIES_COMPLETE"
                    self._log(
                        "ENTRIES_COMPLETE",
                        f"Halted further ladder entries after Call rejection ({msg}) — SL now ENABLED on open tranches.",
                    )
                elif len(self.tranches) == 0 and (is_hard_err or (not is_transient and self._consecutive_call_errors >= 2)):
                    fatal_auth = self._is_fatal_auth_error(c_res)
                    if cfg.auto_resume_next_session and not fatal_auth:
                        s_info = self._schedule_next_session_locked("ENTRY_HALTED")
                        self._log(
                            "ENTRY_HALTED",
                            f"Strategy auto-paused after Call leg rejection ({msg}) to prevent repeated order retries. "
                            f"Auto-paused — will auto-start fresh next session at {s_info['next_resume_label']}.",
                        )
                    else:
                        self.running = False
                        self.status = "STOPPED"
                        self._clear_session_resume_locked()
                        self._log(
                            "ENTRY_HALTED",
                            f"Strategy auto-stopped after Call leg rejection ({msg}) to prevent repeated order retries.",
                        )
                self._save_state_locked()
                return False

        # Place Put leg at MARKET (if active; with transient retry & atomic Call unwind only on 2-leg spreads!)
        p_res: Optional[Dict[str, Any]] = None
        if cfg.has_put:
            p_res = self._place_market_order(cfg.mode, cfg.put_symbol, cfg.side, lots, quotes["put_entry_px"], False)
            if not self._order_filled_ok(p_res) and self._is_transient_transport_error(p_res):
                for wait_s in (0.35, 0.7):
                    time.sleep(wait_s)
                    if self._get_leg_open_size is not None and put_open_before is not None:
                        p_now = self._get_leg_open_size(cfg.mode, cfg.put_symbol)
                        if p_now is not None and p_now >= put_open_before + lots:
                            p_res = {"success": True, "result": {"fill_price": quotes["put_entry_px"]}}
                            break
                    p_res = self._place_market_order(cfg.mode, cfg.put_symbol, cfg.side, lots, quotes["put_entry_px"], False)
                    if self._order_filled_ok(p_res) or not self._is_transient_transport_error(p_res):
                        break

            if not self._order_filled_ok(p_res):
                msg = self._extract_order_error(p_res, "Put order rejected/unfilled")
                if cfg.has_call:
                    # Atomic protection: unwind filled Call leg immediately at market (with retry)
                    unwind_side = "sell" if cfg.side == "buy" else "buy"
                    unwound = False
                    for _ in range(3):
                        u_res = self._place_market_order(cfg.mode, cfg.call_symbol, unwind_side, lots, quotes["call_exit_px"], True)
                        if self._order_filled_ok(u_res):
                            unwound = True
                            break
                        time.sleep(0.4)
                    self._log(
                        "ORDER_ERROR",
                        f"Tranche {tranche_no} Put leg ({cfg.put_symbol}) rejected ({msg}); "
                        + ("unwound Call leg cleanly." if unwound else "WARNING: Call unwind retry failed — verify exchange positions!"),
                    )
                else:
                    self._log("ORDER_ERROR", f"Tranche {tranche_no} Put leg ({cfg.put_symbol}) rejected: {msg}")
                # HARD CIRCUIT BREAKER: NEVER loop retrying/unwinding on subsequent ticks!
                if len(self.tranches) >= 1:
                    self.entries_complete = True
                    self.entries_complete_reason = "INSUFFICIENT_FUNDS" if "insufficient" in msg.lower() else "LEG_REJECTED_HALTED"
                    self.status = "ENTRIES_COMPLETE"
                    self._log(
                        "ENTRIES_COMPLETE",
                        f"Circuit breaker: halted further ladder entries after Put leg failed ({msg}) — SL now ENABLED on open tranches.",
                    )
                else:
                    fatal_auth = self._is_fatal_auth_error(p_res)
                    if cfg.auto_resume_next_session and not fatal_auth:
                        s_info = self._schedule_next_session_locked("ENTRY_HALTED")
                        self._log(
                            "ENTRY_HALTED",
                            f"Circuit breaker: Put leg ({cfg.put_symbol}) failed ({msg}). "
                            f"Auto-paused — will auto-start fresh next session at {s_info['next_resume_label']}.",
                        )
                    else:
                        self.running = False
                        self.status = "STOPPED"
                        self._clear_session_resume_locked()
                        self._log(
                            "ENTRY_HALTED",
                            f"Circuit breaker: strategy auto-stopped after Put leg ({cfg.put_symbol}) failed ({msg}).",
                        )
                self._save_state_locked()
                return False

        self._consecutive_call_errors = 0

        c_fill = self._extract_fill_px(c_res, quotes["call_entry_px"]) if cfg.has_call else 0.0
        p_fill = self._extract_fill_px(p_res, quotes["put_entry_px"]) if cfg.has_put else 0.0
        comb_fill = round(c_fill + p_fill, 4)

        tranche_rec = {
            "tranche_no": tranche_no,
            "ts": int(time.time()),
            "lots": lots,
            "call_symbol": cfg.call_symbol,
            "put_symbol": cfg.put_symbol,
            "call_fill_px": round(c_fill, 4),
            "put_fill_px": round(p_fill, 4),
            "combined_entry_px": comb_fill,
            "available_at_entry": round(avail, 2),
            "allocation_divisor": alloc_divisor,
            "budget_usd": round(raw_budget, 2),
            "margin_cost_usd": round(base_per_lot * lots, 4),
            "est_rt_fee_usd": round(comm_per_lot * lots, 6),
            "total_funds_fallback": used_total_funds_fallback,
        }
        self.tranches.append(tranche_rec)
        # Reset pre-average Phase-1 peak when laddering adds a new tranche so SL trails from the new cost basis
        if len(self.tranches) > 1 and not self.tsl_active:
            self.peak_pnl_pct = 0.0

        if used_total_funds_fallback:
            self.entries_complete = True
            self.entries_complete_reason = "TOTAL_FUNDS_DEPLOYED"
            self.status = "ENTRIES_COMPLETE"
            sl_note = "Total available funds deployed — entries COMPLETE & Stop Loss exit is now ENABLED."
        elif len(self.tranches) >= cfg.max_tranches:
            self.entries_complete = True
            self.entries_complete_reason = "ALL_TRANCHES_FILLED"
            self.status = "ENTRIES_COMPLETE"
            sl_note = "ALL tranches filled — Stop Loss exit is now ENABLED."
        else:
            self.status = "LADDERING"
            nxt = self._compute_next_ladder_trigger(cfg)
            sl_note = f"Next ladder trigger: {nxt} · SL locked until all {cfg.max_tranches} tranches enter."

        fill_desc = (
            f"Combined {comb_fill:.2f} (C:{c_fill:.2f} + P:{p_fill:.2f}"
            if not cfg.is_single_leg
            else f"{comb_fill:.2f} ({'CE' if cfg.has_call else 'PE'}:{comb_fill:.2f}"
        )
        self._log(
            "TRANCHE_FILL",
            f"Tranche {tranche_no}/{cfg.max_tranches} {cfg.side.upper()} {lots} lots @ {fill_desc} "
            f"· Budget ${raw_budget:.2f} = avail/{alloc_divisor}). {sl_note}",
        )
        self._save_state_locked()
        return True

    def _extract_order_error(self, res: Optional[Dict[str, Any]], fallback: str = "Order rejected") -> str:
        """Extract a human-readable error/cancellation reason from Delta Exchange order responses (never returns 'None')."""
        if not res:
            return fallback
        err = res.get("error")
        if isinstance(err, dict):
            msg = err.get("message")
            code = err.get("code")
            ctx = err.get("context")
            parts = []
            if code:
                parts.append(str(code))
            if msg:
                parts.append(str(msg))
            ctx_str = ""
            if isinstance(ctx, dict) and ctx:
                ctx_str = ", ".join(f"{k}={v}" for k, v in ctx.items())
            elif ctx and not msg:
                ctx_str = str(ctx)
            if parts:
                base = ": ".join(parts)
                return f"{base} ({ctx_str})" if ctx_str else base
            if ctx_str:
                return ctx_str
        elif err:
            return str(err)
        inner = res.get("result")
        if isinstance(inner, dict):
            c_reason = inner.get("cancellation_reason")
            st = inner.get("state")
            sz = inner.get("size")
            unfilled = inner.get("unfilled_size")
            if c_reason:
                return f"state={st or 'cancelled'} ({c_reason}, unfilled {unfilled}/{sz})"
            if st == "cancelled" or (sz is not None and unfilled is not None):
                return f"state={st or 'unfilled'} (unfilled {unfilled}/{sz})"
        return fallback

    def _is_fatal_auth_error(self, res: Optional[Dict[str, Any]]) -> bool:
        """Return True for non-retryable auth/credential/IP-whitelist rejections."""
        if not res:
            return False
        status = int(res.get("status") or 0)
        if status in (401, 403):
            return True
        err = res.get("error")
        code = str((err.get("code") if isinstance(err, dict) else "") or "").lower()
        msg = str((err.get("message") if isinstance(err, dict) else err) or "").lower()
        combined = f"{code} {msg}"
        for needle in (
            "ip_not_whitelisted",
            "invalid_api_key",
            "unauthorized",
            "missing_credentials",
            "invalid_signature",
            "signature_expired",
            "api_key",
            "forbidden",
        ):
            if needle in combined:
                return True
        return False

    def _is_transient_transport_error(self, res: Optional[Dict[str, Any]]) -> bool:
        """Return True only for transport/proxy/5xx failures (never exchange rejections like insufficient_margin)."""
        if not res:
            return True
        status = int(res.get("status") or 0)
        if status in (0, 500, 502, 503, 504):
            err = res.get("error")
            code = (err.get("code") if isinstance(err, dict) else "").upper()
            msg = (err.get("message") if isinstance(err, dict) else str(err or "")).lower()
            if "insufficient" in msg or "invalid" in msg or "rejected" in msg:
                return False
            if status in (500, 502, 503, 504) or code in ("NETWORK_ERROR", "HTTP_500", "HTTP_502", "HTTP_503", "HTTP_504"):
                return True
            for needle in ("cannot rewind body", "connection loss", "connection reset", "timed out", "eof", "tunnel", "temporarily unavailable"):
                if needle in msg:
                    return True
        return False

    def _order_filled_ok(self, res: Optional[Dict[str, Any]]) -> bool:
        if not res or not res.get("success"):
            return False
        inner = res.get("result")
        if isinstance(inner, dict):
            st = str(inner.get("state") or "").lower()
            if st == "cancelled":
                return False
            # If exchange returned size & unfilled_size, confirm at least filled (unfilled == 0)
            if inner.get("size") is not None and inner.get("unfilled_size") is not None:
                try:
                    if int(float(inner["unfilled_size"])) >= int(float(inner["size"])) and int(float(inner["size"])) > 0:
                        return False
                except Exception:
                    pass
        return True

    def _extract_fill_px(self, res: Optional[Dict[str, Any]], fallback: float) -> float:
        inner = (res or {}).get("result")
        if isinstance(inner, dict):
            for k in ("fill_price", "average_fill_price", "entry_price"):
                v = inner.get(k)
                if v not in (None, "", 0, "0"):
                    try:
                        fv = float(v)
                        if fv > 0:
                            return fv
                    except Exception:
                        pass
        return float(fallback)

    def _dispatch_parallel_exit(
        self,
        cfg: OptionsStrategyConfig,
        exit_side: str,
        call_lots: int,
        put_lots: int,
        c_px: float,
        p_px: float,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """Dispatch both Call and Put market reduce-only exits concurrently so both legs hit exchange together."""
        c_res: Optional[Dict[str, Any]] = None
        p_res: Optional[Dict[str, Any]] = None

        def _send_call() -> Dict[str, Any]:
            sym = cfg.future_symbol if cfg.is_future else cfg.call_symbol
            return self._place_market_order(cfg.mode, sym, exit_side, call_lots, c_px, True)

        def _send_put() -> Dict[str, Any]:
            return self._place_market_order(cfg.mode, cfg.put_symbol, exit_side, put_lots, p_px, True)

        if call_lots > 0 and put_lots > 0:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                fc = pool.submit(_send_call)
                fp = pool.submit(_send_put)
                c_res = fc.result()
                p_res = fp.result()
        elif call_lots > 0:
            c_res = _send_call()
        elif put_lots > 0:
            p_res = _send_put()
        return c_res, p_res

    def _dispatch_parallel_multileg_exit(
        self,
        cfg: OptionsStrategyConfig,
        legs_to_close: List[Dict[str, Any]],
    ) -> Dict[str, Dict[str, Any]]:
        """Dispatch all unclosed multi-leg reduce-only market exits concurrently."""
        results: Dict[str, Dict[str, Any]] = {}
        if not legs_to_close:
            return results

        def _send(item: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
            r = self._place_market_order(
                cfg.mode,
                item["symbol"],
                item["exit_side"],
                int(item["qty"]),
                float(item["px"]),
                True,
            )
            return item["id"], r

        if len(legs_to_close) == 1:
            lid, res = _send(legs_to_close[0])
            results[lid] = res
            return results

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(legs_to_close)) as pool:
            futs = [pool.submit(_send, it) for it in legs_to_close]
            for f in futs:
                lid, res = f.result()
                results[lid] = res
        return results

    def _finalize_exit_locked(
        self,
        cfg: OptionsStrategyConfig,
        reason: str,
        status_code: str,
        total_lots: int,
        c_fill: float,
        p_fill: float,
        allow_reenter: bool,
        legs_fill: Optional[Dict[str, float]] = None,
    ) -> Dict[str, Any]:
        cv = cfg.contract_value
        cost_div = self._cost_divisor(cfg)
        avg_ent = (sum(float(t["lots"]) * float(t["combined_entry_px"]) for t in self.tranches) / total_lots) if total_lots > 0 else 0.0
        exit_legs_rec: List[Dict[str, Any]] = []
        if cfg.is_multi_leg and legs_fill is not None:
            orient = 1.0 if cfg.side == "buy" else -1.0
            comb_exit_v = 0.0
            pnl_usd = 0.0
            total_cost = sum(float(t.get("margin_cost_usd") or 0.0) for t in self.tranches)
            for l in cfg.resolved_legs():
                lid = str(l["id"])
                qm = int(l.get("qty_mult") or 1)
                lsgn = 1.0 if l.get("side") == "buy" else -1.0
                ex_px = float(legs_fill.get(lid) or 0.0)
                comb_exit_v += orient * lsgn * qm * ex_px
                # Weighted average fill price for this leg across tranches
                l_num = 0.0
                l_den = 0.0
                for t in self.tranches:
                    tl = next((x for x in (t.get("legs") or []) if x.get("id") == lid), None)
                    if tl:
                        l_num += float(t["lots"]) * float(tl.get("fill_px") or 0.0)
                        l_den += float(t["lots"])
                l_avg_ent = (l_num / l_den) if l_den > 0 else 0.0
                l_pnl = lsgn * (ex_px - l_avg_ent) * float(total_lots) * float(qm) * cv
                pnl_usd += l_pnl
                exit_legs_rec.append({
                    "id": lid,
                    "symbol": l.get("symbol"),
                    "side": l.get("side"),
                    "qty_mult": qm,
                    "avg_entry_px": round(l_avg_ent, 4),
                    "exit_px": round(ex_px, 4),
                    "pnl_usd": round(l_pnl, 4),
                })
            comb_exit = round(comb_exit_v, 4)
        else:
            comb_exit = round(c_fill if cfg.is_future else ((c_fill if cfg.has_call else 0.0) + (p_fill if cfg.has_put else 0.0)), 4)
            total_cost = sum(float(t["lots"]) * float(t["combined_entry_px"]) * cv / cost_div for t in self.tranches)
            if cfg.side == "buy":
                pnl_usd = (comb_exit - avg_ent) * total_lots * cv
            else:
                pnl_usd = (avg_ent - comb_exit) * total_lots * cv
        pnl_pct = (pnl_usd / total_cost * 100.0) if total_cost > 0 else 0.0

        self.realized_pnl_usd = round(pnl_usd, 4)
        summary = {
            "cycle_no": self.cycle_no,
            "ts": int(time.time()),
            "reason": reason,
            "status_code": status_code,
            "strategy_type": cfg.strategy_type,
            "side": cfg.side,
            "future_symbol": cfg.future_symbol,
            "call_symbol": cfg.call_symbol,
            "put_symbol": cfg.put_symbol,
            "legs": exit_legs_rec,
            "tranches_entered": len(self.tranches),
            "total_lots": total_lots,
            "avg_combined_entry": round(avg_ent, 4),
            "combined_exit_px": comb_exit,
            "future_exit_px": round(c_fill, 4) if cfg.is_future else 0.0,
            "call_exit_px": round(c_fill, 4) if cfg.has_call and not cfg.is_multi_leg else 0.0,
            "put_exit_px": round(p_fill, 4) if cfg.has_put and not cfg.is_multi_leg else 0.0,
            "realized_pnl_usd": round(pnl_usd, 4),
            "realized_pnl_pct": round(pnl_pct, 2),
            "call_ok": True,
            "put_ok": True,
        }
        self.exit_summary = summary
        self.cycle_history.insert(0, summary)
        if len(self.cycle_history) > 30:
            self.cycle_history = self.cycle_history[:30]
        self.pending_exit = None
        self.tranches = []
        self.entries_complete = False
        self.entries_complete_reason = ""
        self._reset_tsl_state_locked()

        close_desc = (
            f"All {len(exit_legs_rec)} legs confirmed closed ({total_lots} lots · Net Exit {comb_exit:+.2f}, Avg Ent {avg_ent:+.2f})"
            if cfg.is_multi_leg
            else (
                f"Future confirmed closed ({total_lots} lots @ {comb_exit:.2f}, FUT:{cfg.future_symbol}, Avg Ent {avg_ent:.2f})"
                if cfg.is_future
                else (
                    f"Both legs confirmed closed ({total_lots} lots @ Combined {comb_exit:.2f}, C:{c_fill:.2f} + P:{p_fill:.2f}, Avg Ent {avg_ent:.2f})"
                    if not cfg.is_single_leg
                    else f"Leg confirmed closed ({total_lots} lots @ {comb_exit:.2f}, {'CE' if cfg.has_call else 'PE'}:{comb_exit:.2f}, Avg Ent {avg_ent:.2f})"
                )
            )
        )
        self._log(
            status_code,
            f"Cycle #{self.cycle_no} {reason}: {close_desc} · Realized PnL: ${pnl_usd:+.2f} ({pnl_pct:+.2f}%).",
        )

        # Daily BTC Session (5:30 PM – 5:30 PM IST) Max SL Limit tracking
        self._sync_session_window_locked()
        # Only actual Stop Loss exits (regular -SL% or Phase-1 loss-trailed SL, both emitted as EXITED_SL)
        # count toward Daily Max SLs. Phase-2 Trailing Profit SL (EXITED_TSL) only arms at >= 0% cost-to-cost /
        # locked profit — fast-wick market slippage on a profit-locked TSL must NOT count as a Daily SL!
        is_loss_sl = status_code == "EXITED_SL"
        if is_loss_sl:
            self.session_sl_count += 1
            if cfg.max_session_sls > 0 and self.session_sl_count >= cfg.max_session_sls:
                self.running = False
                self._reset_tsl_state_locked()
                if cfg.auto_resume_next_session:
                    s_info = self._schedule_next_session_locked("SESSION_SL_LIMIT", status="PAUSED_SESSION_SL")
                    self._log(
                        "SESSION_SL_LIMIT",
                        f"Daily Session SL limit reached ({self.session_sl_count}/{cfg.max_session_sls} SLs in 5:30 PM–5:30 PM IST session). "
                        f"Algo auto-paused — will auto-start fresh next session at {s_info['next_resume_label']}.",
                    )
                else:
                    self.status = "STOPPED"
                    self._clear_session_resume_locked()
                    self._log(
                        "SESSION_SL_LIMIT",
                        f"Daily Session SL limit reached ({self.session_sl_count}/{cfg.max_session_sls} SLs in 5:30 PM–5:30 PM IST session). "
                        f"Algo stopped automatically.",
                    )
                self._save_state_locked()
                return self.snapshot()

        # Dual-Session Auto-Switch Exit Handling (manual Force Exit always stops!)
        if cfg.dual_schedule_enabled and status_code != "EXITED_MANUAL":
            dual_now = evaluate_dual_schedule(self._now(), True, cfg.dual_sessions, self.dual_completed_keys)
            own = next((s for s in dual_now["sessions"] if s["id"] == self.active_dual_session_id), None) or dual_now.get("active_session")
            if status_code != "EXITED_SCHEDULE_STOP":
                # Only stamp completion when exited mid-window (TP/TSL/SL) using the exact started instance key!
                if own is not None:
                    self.dual_completed_keys[own["id"]] = self.active_dual_instance_key or own["instance_key"]
            still_same = bool(own is not None and own["in_window_raw"])
            if allow_reenter and cfg.auto_reenter and still_same and status_code != "EXITED_SCHEDULE_STOP":
                # Explicitly allow same-session re-entry if user enabled auto_reenter inside that dual slot
                self.dual_completed_keys.pop(own["id"], None)
                if self._auto_reenter_locked(cfg):
                    return self.snapshot()
            self.active_dual_session_id = ""
            self.active_dual_instance_key = ""
            self.running = True
            self.status = "PAUSED_SCHEDULE_WINDOW"
            self._reset_tsl_state_locked()
            self._clear_session_resume_locked()
            dual_after = evaluate_dual_schedule(self._now(), True, cfg.dual_sessions, self.dual_completed_keys)
            nxt = dual_after.get("next_session")
            nxt_txt = f"{nxt['name']} ({nxt['start_time']} IST · {nxt['days'].upper()})" if nxt else "next scheduled session"
            self._log(
                "SCHEDULE_WAIT",
                f"Dual session complete ({status_code}). Standby until {nxt_txt}.",
            )
            self._save_state_locked()
            return self.snapshot()

        # Trading Time Window (IST, 12-hour AM/PM) pause on stop-time close or out-of-window exit
        sched = evaluate_schedule_window(self._now(), cfg.schedule_enabled, cfg.schedule_start_time, cfg.schedule_stop_time, cfg.schedule_days)
        if status_code == "EXITED_SCHEDULE_STOP":
            self.running = True
            self._schedule_fresh_on_open = True
            self.status = "PAUSED_SCHEDULE_WINDOW"
            self._reset_tsl_state_locked()
            self._clear_session_resume_locked()
            self._log(
                "SCHEDULE_WAIT",
                f"Position closed at Stop Time ({sched['stop_time']} IST). Waiting for next window start at {sched['start_time']} IST.",
            )
            self._save_state_locked()
            return self.snapshot()
        if allow_reenter and cfg.auto_reenter and cfg.schedule_enabled and not sched["in_window"]:
            self.running = True
            self._schedule_fresh_on_open = True
            self.status = "PAUSED_SCHEDULE_WINDOW"
            self._reset_tsl_state_locked()
            self._clear_session_resume_locked()
            self._log(
                "SCHEDULE_WAIT",
                f"Cycle #{self.cycle_no} exited outside trading window ({sched['start_time']} – {sched['stop_time']} IST). "
                f"Auto-reentry paused until {sched['start_time']} IST.",
            )
            self._save_state_locked()
            return self.snapshot()

        # Auto Re-Enter fresh strategy at prevailing underlying rate if still in START mode (TP/TSL/SL only, NEVER Manual Force Exit!)
        if allow_reenter and cfg.auto_reenter:
            reentered = self._auto_reenter_locked(cfg)
            if reentered:
                return self.snapshot()
            if not self._last_reenter_blocked_by_lock and cfg.auto_resume_next_session and self._resolve_fresh_legs is not None:
                self._reset_tsl_state_locked()
                s_info = self._schedule_next_session_locked("REENTER_UNAVAILABLE")
                self._log(
                    "REENTER_DEFERRED",
                    f"Auto re-entry deferred — will auto-start fresh next session at {s_info['next_resume_label']}.",
                )
                self._save_state_locked()
                return self.snapshot()

        self.running = False
        self._reset_tsl_state_locked()
        self.status = status_code
        self._clear_session_resume_locked()
        self._save_state_locked()
        return self.snapshot()

    def _auto_reenter_locked(self, prev_cfg: OptionsStrategyConfig, force_fresh_expiry: bool = False) -> bool:
        """Roll into a brand-new cycle at the prevailing underlying spot rate while in START mode."""
        self._last_reenter_blocked_by_lock = False
        eff_side = prev_cfg.reenter_side or prev_cfg.side
        eff_st = prev_cfg.reenter_strategy_type or prev_cfg.strategy_type
        eff_otm_val = prev_cfg.reenter_otm_pct if prev_cfg.reenter_otm_pct is not None else prev_cfg.otm_pct
        eff_underlying = prev_cfg.reenter_underlying or prev_cfg.underlying
        eff_bucket = prev_cfg.reenter_expiry_bucket or prev_cfg.expiry_bucket
        changed_contract_scope = (eff_underlying != prev_cfg.underlying) or (eff_bucket != prev_cfg.expiry_bucket) or (eff_st != prev_cfg.strategy_type)
        resolve_cfg = OptionsStrategyConfig.from_dict(
            {
                **prev_cfg.to_dict(),
                "strategy_type": eff_st,
                "otm_pct": eff_otm_val,
                "side": eff_side,
                "underlying": eff_underlying,
                "expiry_bucket": eff_bucket,
                "settlement_time": "" if (changed_contract_scope or force_fresh_expiry) else prev_cfg.settlement_time,
            }
        )

        fresh: Optional[Dict[str, Any]] = None
        if self._resolve_fresh_legs is not None:
            try:
                fresh = self._resolve_fresh_legs(resolve_cfg)
            except Exception as exc:
                self._log("REENTER_ERROR", f"Failed resolving prevailing contracts for auto re-entry: {exc}")
                return False

        res_st = str((fresh or {}).get("strategy_type") or eff_st or "straddle").lower()
        is_fut = res_st == "future"
        is_multi = res_st in MULTI_LEG_TYPES
        need_c = (not is_multi) and res_st in ("straddle", "strangle", "call")
        need_p = (not is_multi) and res_st in ("straddle", "strangle", "put")
        if (
            not fresh
            or (is_fut and not fresh.get("future_symbol"))
            or (is_multi and len(fresh.get("legs") or []) < 2)
            or (need_c and not fresh.get("call_symbol"))
            or (need_p and not fresh.get("put_symbol"))
        ):
            self._log("REENTER_SKIP", "Auto Re-Enter could not resolve fresh contract(s) at prevailing rate — stopping cleanly.")
            return False

        eff_otm = fresh.get("otm_pct")
        if eff_otm is None:
            eff_otm = eff_otm_val
        up_rules = prev_cfg.resolved_upcoming_rules()
        next_entry_spread = float(prev_cfg.next_rules["entry_spread"]) if "entry_spread" in prev_cfg.next_rules else 0.0
        new_cfg = OptionsStrategyConfig.from_dict(
            {
                **prev_cfg.to_dict(),
                **up_rules,
                "side": eff_side,
                "underlying": eff_underlying,
                "leverage": max(1, int(prev_cfg.leverage or 100)) if (eff_side == "sell" or is_fut or is_multi) else 1,
                "strategy_type": res_st,
                "otm_pct": 0.0 if res_st in ("straddle", "future", "iron_butterfly") else float(eff_otm if eff_otm is not None else (2.0 if res_st in ("strangle", "iron_condor") else 0.0)),
                "wing_pct": float(fresh.get("wing_pct") or prev_cfg.reenter_wing_pct or prev_cfg.wing_pct or 2.0),
                "ratio_mult": int(fresh.get("ratio_mult") or prev_cfg.reenter_ratio_mult or prev_cfg.ratio_mult or 2),
                "legs": list(fresh.get("legs") or []) if is_multi else [],
                "reenter_strategy_type": "",
                "reenter_otm_pct": None,
                "reenter_wing_pct": None,
                "reenter_ratio_mult": None,
                "reenter_side": "",
                "reenter_expiry_bucket": "",
                "reenter_underlying": "",
                "next_rules": {},
                "future_symbol": fresh.get("future_symbol", f"{eff_underlying}USD") if is_fut else "",
                "call_symbol": fresh.get("call_symbol", "") if need_c else "",
                "put_symbol": fresh.get("put_symbol", "") if need_p else "",
                "call_strike": fresh.get("call_strike", 0.0) if need_c else 0.0,
                "put_strike": fresh.get("put_strike", 0.0) if need_p else 0.0,
                "settlement_time": "" if is_fut else fresh.get("settlement_time", "" if changed_contract_scope else prev_cfg.settlement_time),
                "expiry_bucket": "perp" if is_fut else fresh.get("expiry_bucket", eff_bucket),
                "contract_value": fresh.get("contract_value", prev_cfg.contract_value),
                "tick_size": fresh.get("tick_size", prev_cfg.tick_size),
                "initial_margin_pct": fresh.get("initial_margin_pct", prev_cfg.initial_margin_pct),
                "taker_commission_rate": fresh.get("taker_commission_rate", prev_cfg.taker_commission_rate),
                "entry_spread": next_entry_spread,
            }
        )
        lock_ctx = "session_auto_start" if force_fresh_expiry else "auto_reenter"
        conflict = self._check_cross_lock_locked(new_cfg, lock_ctx)
        if conflict:
            self._last_reenter_blocked_by_lock = True
            summary = str(conflict.get("summary") or "Blocked by Cross-Strategy Symbol Lock.")
            self._log("CROSS_LOCK_BLOCKED", f"Auto re-entry blocked by Cross-Strategy Lock: {summary}")
            self._save_state_locked()
            return False
        self.cycle_no += 1
        self.config = new_cfg
        if new_cfg.side == "sell" or new_cfg.is_future or new_cfg.has_short_leg:
            new_cfg.leverage = self._apply_short_leverage_locked(new_cfg)
        self.tranches = []
        self.entries_complete = False
        self.entries_complete_reason = ""
        self.pending_exit = None
        self.running = True
        self._consecutive_call_errors = 0
        self._reset_tsl_state_locked()
        self.status = "ARMED_WAITING_T1"
        spot = float(fresh.get("spot_price") or 0.0)
        self._log(
            "AUTO_REENTER",
            f"Cycle #{self.cycle_no} Auto Re-Entering at prevailing {new_cfg.underlying} spot ${spot:,.2f} -> "
            f"{new_cfg.contracts_label()} ({new_cfg.strategy_label()} · MARKET).",
        )
        self._save_state_locked()

        # Immediately fetch quotes & enter Tranche 1 if entry_spread allows
        quotes = self._combined_quotes(new_cfg)
        if quotes["ok"]:
            self.last_quotes = quotes
            comb_ent_px = quotes["combined_entry_px"]
            should_enter = (
                new_cfg.entry_spread <= 0
                or (new_cfg.side == "buy" and comb_ent_px <= new_cfg.entry_spread)
                or (new_cfg.side == "sell" and comb_ent_px >= new_cfg.entry_spread)
            )
            if should_enter:
                self._enter_tranche_locked(new_cfg, quotes)
        return True

    def _retry_pending_exit_locked(self) -> Dict[str, Any]:
        """Reconcile against live exchange positions and retry closing any unclosed leg until BOTH legs are flat."""
        cfg = self.config
        pe = self.pending_exit
        if not cfg or not pe:
            return self.snapshot()

        quotes = self._combined_quotes(cfg)
        if quotes["ok"]:
            self.last_quotes = quotes

        exit_side = pe["exit_side"]
        total_lots = int(pe["total_lots"])
        if cfg.is_multi_leg and pe.get("is_multi_leg"):
            legs_closed = dict(pe.get("legs_closed") or {})
            legs_fill = dict(pe.get("legs_fill") or {})
            q_by_id = {str(lq.get("id")): lq for lq in (quotes.get("legs") or [])}
            r_legs = cfg.resolved_legs()
            unique_syms = len({l["symbol"] for l in r_legs}) == len(r_legs)
            to_close: List[Dict[str, Any]] = []
            for l in r_legs:
                lid = str(l["id"])
                if legs_closed.get(lid):
                    continue
                l_qty = total_lots * int(l.get("qty_mult") or 1)
                lq = q_by_id.get(lid) or {}
                l_px = float(lq.get("exit_px") or legs_fill.get(lid) or 0.0)
                if self._get_leg_open_size is not None and unique_syms:
                    sz = self._get_leg_open_size(cfg.mode, l["symbol"])
                    if sz is not None:
                        l_qty = max(0, int(sz))
                        if l_qty == 0:
                            legs_closed[lid] = True
                            pe["legs_closed"] = legs_closed
                            continue
                to_close.append({
                    "id": lid,
                    "symbol": l["symbol"],
                    "exit_side": "sell" if l.get("side") == "buy" else "buy",
                    "qty": l_qty,
                    "px": l_px,
                })
            res_map: Dict[str, Dict[str, Any]] = {}
            if to_close:
                pe["attempts"] = int(pe.get("attempts") or 0) + 1
                res_map = self._dispatch_parallel_multileg_exit(cfg, to_close)
                for it in to_close:
                    r = res_map.get(it["id"])
                    if self._order_filled_ok(r):
                        legs_closed[it["id"]] = True
                        legs_fill[it["id"]] = self._extract_fill_px(r, it["px"])
                pe["legs_closed"] = legs_closed
                pe["legs_fill"] = legs_fill
            if all(legs_closed.get(str(l["id"])) for l in r_legs):
                return self._finalize_exit_locked(
                    cfg=cfg,
                    reason=pe["reason"],
                    status_code=pe["status_code"],
                    total_lots=total_lots,
                    c_fill=0.0,
                    p_fill=0.0,
                    allow_reenter=bool(pe.get("allow_reenter", False)),
                    legs_fill=legs_fill,
                )
            errs = [self._extract_order_error(res_map[it["id"]], f"{it['symbol']} exit rejected") for it in to_close if not legs_closed.get(it["id"]) and it["id"] in res_map]
            err_detail = " | ".join(dict.fromkeys(e for e in errs if e)) or "No close confirmation"
            fatal_auth = any(self._is_fatal_auth_error(res_map.get(it["id"])) for it in to_close if not legs_closed.get(it["id"]))
            is_manual = bool(pe.get("manual_force")) or pe.get("status_code") == "EXITED_MANUAL"
            if fatal_auth or (is_manual and int(pe.get("attempts") or 0) >= 5):
                self.pending_exit = None
                self.running = False
                self._clear_session_resume_locked()
                self.status = "STOPPED"
                err_msg = f"FORCE EXIT {'blocked by exchange' if fatal_auth else 'exceeded retries'}: {err_detail}"
                self._log("EXIT_ERROR", f"{err_msg}. Strategy STOPPED — check F6 KEYS / Delta positions.")
                self._save_state_locked()
                snap = self.snapshot()
                snap["success"] = False
                snap["error"] = err_msg
                return snap
            open_syms = [l["symbol"] for l in r_legs if not legs_closed.get(str(l["id"]))]
            self.status = "EXITING_RETRY"
            self.running = True
            self._log("EXIT_PARTIAL_RETRY", f"Retry #{pe['attempts']}: Still closing {', '.join(open_syms)}. Reason: {err_detail}. Retrying every 2s.")
            self._save_state_locked()
            return self.snapshot()

        c_closed = bool(pe.get("call_closed"))
        p_closed = bool(pe.get("put_closed"))
        c_px = (
            quotes.get("future_exit_px") or (self.last_quotes or {}).get("future_exit_px") or float(pe.get("call_fill") or 0.0)
            if cfg.is_future
            else (quotes.get("call_exit_px") or (self.last_quotes or {}).get("call_exit_px") or float(pe.get("call_fill") or 0.0))
        )
        p_px = quotes.get("put_exit_px") or (self.last_quotes or {}).get("put_exit_px") or float(pe.get("put_fill") or 0.0)

        # Reconcile live open sizes first so we never over-close a leg that already filled on the exchange
        call_rem = 0 if c_closed else total_lots
        put_rem = 0 if p_closed else total_lots
        primary_sym = cfg.future_symbol if cfg.is_future else cfg.call_symbol
        if self._get_leg_open_size is not None:
            if not c_closed and primary_sym:
                sz = self._get_leg_open_size(cfg.mode, primary_sym)
                if sz is not None:
                    call_rem = max(0, int(sz))
                    if call_rem == 0:
                        c_closed = True
                        pe["call_closed"] = True
            if not p_closed and cfg.has_put:
                sz = self._get_leg_open_size(cfg.mode, cfg.put_symbol)
                if sz is not None:
                    put_rem = max(0, int(sz))
                    if put_rem == 0:
                        p_closed = True
                        pe["put_closed"] = True

        c_res: Optional[Dict[str, Any]] = None
        p_res: Optional[Dict[str, Any]] = None
        if not c_closed or not p_closed:
            pe["attempts"] = int(pe.get("attempts") or 0) + 1
            c_res, p_res = self._dispatch_parallel_exit(cfg, exit_side, call_rem, put_rem, c_px, p_px)
            if not c_closed and self._order_filled_ok(c_res):
                c_closed = True
                pe["call_closed"] = True
                pe["call_fill"] = self._extract_fill_px(c_res, c_px)
            if not p_closed and self._order_filled_ok(p_res):
                p_closed = True
                pe["put_closed"] = True
                pe["put_fill"] = self._extract_fill_px(p_res, p_px)

        if c_closed and p_closed:
            return self._finalize_exit_locked(
                cfg=cfg,
                reason=pe["reason"],
                status_code=pe["status_code"],
                total_lots=total_lots,
                c_fill=float(pe.get("call_fill") or c_px),
                p_fill=float(pe.get("put_fill") or p_px),
                allow_reenter=bool(pe.get("allow_reenter", False)),
            )

        errs = []
        if not c_closed and c_res is not None:
            errs.append(self._extract_order_error(c_res, "Call exit rejected"))
        if not p_closed and p_res is not None:
            errs.append(self._extract_order_error(p_res, "Put exit rejected"))
        err_detail = " | ".join(dict.fromkeys(e for e in errs if e)) or "No close confirmation"
        fatal_auth = (not c_closed and self._is_fatal_auth_error(c_res)) or (not p_closed and self._is_fatal_auth_error(p_res))
        is_manual = bool(pe.get("manual_force")) or pe.get("status_code") == "EXITED_MANUAL"

        if fatal_auth or (is_manual and int(pe.get("attempts") or 0) >= 5):
            self.pending_exit = None
            self.running = False
            self._clear_session_resume_locked()
            self.status = "STOPPED"
            reason_lbl = "blocked by exchange" if fatal_auth else f"exceeded {pe.get('attempts')} retries"
            err_msg = f"FORCE EXIT {reason_lbl}: {err_detail}"
            self._log(
                "EXIT_ERROR",
                f"{err_msg}. Strategy STOPPED — whitelist IP / check F6 KEYS and retry Force Exit (or close manually on Delta).",
            )
            self._save_state_locked()
            snap = self.snapshot()
            snap["success"] = False
            snap["error"] = err_msg
            return snap

        still_open = []
        if not c_closed:
            still_open.append(f"FUTURE ({cfg.future_symbol})" if cfg.is_future else f"CALL ({cfg.call_symbol})")
        if not p_closed:
            still_open.append(f"PUT ({cfg.put_symbol})")
        self.status = "EXITING_RETRY"
        self.running = True
        self._log(
            "EXIT_PARTIAL_RETRY",
            f"Retry #{pe['attempts']}: Still awaiting exchange close confirmation on {', '.join(still_open)}. "
            f"Reason: {err_detail}. Retrying automatically every 2s.",
        )
        self._save_state_locked()
        return self.snapshot()

    def _exit_all_locked(self, reason: str, status_code: str, allow_reenter: bool = False) -> Dict[str, Any]:
        cfg = self.config
        if not cfg:
            return {"success": False, "error": "No strategy configured."}

        total_lots = sum(int(t["lots"]) for t in self.tranches)
        if total_lots <= 0:
            self.running = False
            self.status = status_code
            self.pending_exit = None
            self._clear_session_resume_locked()
            self._log(status_code, f"{reason} (0 open lots).")
            self._save_state_locked()
            return self.snapshot()

        quotes = self._combined_quotes(cfg)
        if quotes["ok"]:
            self.last_quotes = quotes

        if cfg.is_multi_leg:
            r_legs = cfg.resolved_legs()
            q_by_id = {str(lq.get("id")): lq for lq in (quotes.get("legs") or [])}
            last_tr_legs = {str(tl.get("id")): tl for tl in (self.tranches[-1].get("legs") or [])}
            unique_syms = len({l["symbol"] for l in r_legs}) == len(r_legs)
            legs_closed: Dict[str, bool] = {str(l["id"]): False for l in r_legs}
            legs_fill: Dict[str, float] = {}
            to_close = []
            for l in r_legs:
                lid = str(l["id"])
                lq = q_by_id.get(lid) or {}
                ltl = last_tr_legs.get(lid) or {}
                px = float(lq.get("exit_px") or ltl.get("fill_px") or 0.0)
                legs_fill[lid] = px
                to_close.append({
                    "id": lid,
                    "symbol": l["symbol"],
                    "exit_side": "sell" if l.get("side") == "buy" else "buy",
                    "qty": total_lots * int(l.get("qty_mult") or 1),
                    "px": px,
                })
            res_map = self._dispatch_parallel_multileg_exit(cfg, to_close)
            for it in to_close:
                r = res_map.get(it["id"])
                if self._order_filled_ok(r):
                    legs_closed[it["id"]] = True
                    legs_fill[it["id"]] = self._extract_fill_px(r, it["px"])
            fatal_auth = any(self._is_fatal_auth_error(res_map.get(it["id"])) for it in to_close if not legs_closed.get(it["id"]))
            if not all(legs_closed.values()) and not fatal_auth:
                for wait_s in (0.4, 0.8):
                    time.sleep(wait_s)
                    retry_list = []
                    for it in to_close:
                        lid = it["id"]
                        if legs_closed.get(lid):
                            continue
                        rem_q = it["qty"]
                        if self._get_leg_open_size is not None and unique_syms:
                            sz = self._get_leg_open_size(cfg.mode, it["symbol"])
                            if sz is not None:
                                rem_q = max(0, int(sz))
                                if rem_q == 0:
                                    legs_closed[lid] = True
                                    continue
                        retry_list.append({**it, "qty": rem_q})
                    if not retry_list:
                        break
                    rm2 = self._dispatch_parallel_multileg_exit(cfg, retry_list)
                    for it in retry_list:
                        res_map[it["id"]] = rm2.get(it["id"], {})
                        if self._order_filled_ok(rm2.get(it["id"])):
                            legs_closed[it["id"]] = True
                            legs_fill[it["id"]] = self._extract_fill_px(rm2[it["id"]], it["px"])
                    if any(self._is_fatal_auth_error(res_map.get(it["id"])) for it in retry_list if not legs_closed.get(it["id"])):
                        fatal_auth = True
                        break
                    if all(legs_closed.values()):
                        break
            if all(legs_closed.values()):
                return self._finalize_exit_locked(
                    cfg=cfg,
                    reason=reason,
                    status_code=status_code,
                    total_lots=total_lots,
                    c_fill=0.0,
                    p_fill=0.0,
                    allow_reenter=allow_reenter,
                    legs_fill=legs_fill,
                )
            errs = [self._extract_order_error(res_map.get(it["id"]), f"{it['symbol']} exit rejected") for it in to_close if not legs_closed.get(it["id"])]
            err_detail = " | ".join(dict.fromkeys(e for e in errs if e)) or "No close confirmation"
            if fatal_auth:
                self.pending_exit = None
                self.running = False
                self._clear_session_resume_locked()
                self.status = "STOPPED"
                err_msg = f"FORCE EXIT blocked by exchange: {err_detail}"
                self._log("EXIT_ERROR", f"{err_msg}. Strategy STOPPED — check F6 KEYS / Delta positions.")
                self._save_state_locked()
                snap = self.snapshot()
                snap["success"] = False
                snap["error"] = err_msg
                return snap
            self.pending_exit = {
                "is_multi_leg": True,
                "reason": reason,
                "status_code": status_code,
                "allow_reenter": allow_reenter,
                "manual_force": status_code == "EXITED_MANUAL",
                "exit_side": "",
                "total_lots": total_lots,
                "legs_closed": legs_closed,
                "legs_fill": legs_fill,
                "attempts": 1,
            }
            self.status = "EXITING_RETRY"
            self.running = True
            open_syms = [l["symbol"] for l in r_legs if not legs_closed.get(str(l["id"]))]
            self._log("EXIT_PARTIAL_RETRY", f"{reason}: Incomplete exit ({', '.join(open_syms)}). Reason: {err_detail}. Retrying every 2s.")
            self._save_state_locked()
            return self.snapshot()

        exit_side = "sell" if cfg.side == "buy" else "buy"
        c_lots = total_lots if (cfg.has_call or cfg.is_future) else 0
        p_lots = total_lots if cfg.has_put else 0
        primary_sym = cfg.future_symbol if cfg.is_future else cfg.call_symbol
        c_px = (
            (quotes.get("future_exit_px") or (self.last_quotes or {}).get("future_exit_px") or float(self.tranches[-1].get("future_fill_px") or self.tranches[-1].get("combined_entry_px") or 0.0))
            if cfg.is_future
            else ((quotes.get("call_exit_px") or (self.last_quotes or {}).get("call_exit_px") or float(self.tranches[-1]["call_fill_px"])) if cfg.has_call else 0.0)
        )
        p_px = (quotes.get("put_exit_px") or (self.last_quotes or {}).get("put_exit_px") or float(self.tranches[-1]["put_fill_px"])) if cfg.has_put else 0.0

        # Step 1: Dispatch active leg(s) simultaneously in parallel!
        c_res, p_res = self._dispatch_parallel_exit(cfg, exit_side, c_lots, p_lots, c_px, p_px)
        c_ok = True if not (cfg.has_call or cfg.is_future) else self._order_filled_ok(c_res)
        p_ok = True if not cfg.has_put else self._order_filled_ok(p_res)
        c_fill = (self._extract_fill_px(c_res, c_px) if c_ok else c_px) if (cfg.has_call or cfg.is_future) else 0.0
        p_fill = (self._extract_fill_px(p_res, p_px) if p_ok else p_px) if cfg.has_put else 0.0

        fatal_auth = ((cfg.has_call or cfg.is_future) and not c_ok and self._is_fatal_auth_error(c_res)) or (cfg.has_put and not p_ok and self._is_fatal_auth_error(p_res))

        # Step 2: Immediate fast retries (up to 2 quick attempts) ONLY for non-fatal errors
        if not (c_ok and p_ok) and not fatal_auth:
            for wait_s in (0.4, 0.8):
                time.sleep(wait_s)
                c_rem = 0 if (c_ok or not (cfg.has_call or cfg.is_future)) else total_lots
                p_rem = 0 if (p_ok or not cfg.has_put) else total_lots
                if self._get_leg_open_size is not None:
                    if (cfg.has_call or cfg.is_future) and not c_ok:
                        sz = self._get_leg_open_size(cfg.mode, primary_sym)
                        if sz is not None:
                            c_rem = max(0, int(sz))
                            if c_rem == 0:
                                c_ok = True
                    if cfg.has_put and not p_ok:
                        sz = self._get_leg_open_size(cfg.mode, cfg.put_symbol)
                        if sz is not None:
                            p_rem = max(0, int(sz))
                            if p_rem == 0:
                                p_ok = True
                if c_ok and p_ok:
                    break
                rc, rp = self._dispatch_parallel_exit(cfg, exit_side, c_rem, p_rem, c_px, p_px)
                if (cfg.has_call or cfg.is_future) and not c_ok:
                    c_res = rc
                    if self._order_filled_ok(rc):
                        c_ok = True
                        c_fill = self._extract_fill_px(rc, c_px)
                if cfg.has_put and not p_ok:
                    p_res = rp
                    if self._order_filled_ok(rp):
                        p_ok = True
                        p_fill = self._extract_fill_px(rp, p_px)
                if ((cfg.has_call or cfg.is_future) and not c_ok and self._is_fatal_auth_error(c_res)) or (cfg.has_put and not p_ok and self._is_fatal_auth_error(p_res)):
                    fatal_auth = True
                    break
                if c_ok and p_ok:
                    break

        if c_ok and p_ok:
            return self._finalize_exit_locked(
                cfg=cfg,
                reason=reason,
                status_code=status_code,
                total_lots=total_lots,
                c_fill=c_fill,
                p_fill=p_fill,
                allow_reenter=allow_reenter,
            )

        errs = []
        if not c_ok and c_res is not None:
            errs.append(self._extract_order_error(c_res, "Call exit rejected"))
        if not p_ok and p_res is not None:
            errs.append(self._extract_order_error(p_res, "Put exit rejected"))
        err_detail = " | ".join(dict.fromkeys(e for e in errs if e)) or "No close confirmation"

        if fatal_auth:
            self.pending_exit = None
            self.running = False
            self._clear_session_resume_locked()
            self.status = "STOPPED"
            err_msg = f"FORCE EXIT blocked by exchange: {err_detail}"
            self._log(
                "EXIT_ERROR",
                f"{err_msg}. Strategy STOPPED — whitelist IP / check F6 KEYS and retry Force Exit (or close manually on Delta).",
            )
            self._save_state_locked()
            snap = self.snapshot()
            snap["success"] = False
            snap["error"] = err_msg
            return snap

        # Step 3: NEVER abandon an open leg on transient errors! Enter EXITING_RETRY until both legs confirm closed!
        self.pending_exit = {
            "reason": reason,
            "status_code": status_code,
            "allow_reenter": allow_reenter,
            "manual_force": status_code == "EXITED_MANUAL",
            "exit_side": exit_side,
            "total_lots": total_lots,
            "call_closed": c_ok,
            "put_closed": p_ok,
            "call_fill": c_fill,
            "put_fill": p_fill,
            "attempts": 1,
        }
        self.status = "EXITING_RETRY"
        self.running = True
        failed_leg = (
            cfg.future_symbol
            if cfg.is_future
            else (cfg.put_symbol if (c_ok and not p_ok) else (cfg.call_symbol if (p_ok and not c_ok) else f"{cfg.call_symbol} & {cfg.put_symbol}"))
        )
        self._log(
            "EXIT_PARTIAL_RETRY",
            f"{reason}: Leg exit incomplete ({failed_leg} did not confirm closed). Reason: {err_detail}. "
            f"Keeping strategy in EXITING_RETRY and retrying every 2s until BOTH legs confirm flat!",
        )
        self._save_state_locked()
        return self.snapshot()

    def force_exit(self) -> Dict[str, Any]:
        """Force-close BOTH legs immediately at MARKET at any time (even if SL is locked). Stops strategy & never auto re-enters."""
        with self._lock:
            self._clear_session_resume_locked()
            if self.pending_exit is not None:
                self.pending_exit["allow_reenter"] = False
                self.pending_exit["status_code"] = "EXITED_MANUAL"
                self.pending_exit["manual_force"] = True
                return self._retry_pending_exit_locked()
            return self._exit_all_locked("FORCE EXIT (Manual Market Close)", "EXITED_MANUAL", allow_reenter=False)

    def tick(self) -> Dict[str, Any]:
        """Run one deterministic strategy evaluation cycle (called every 2s by server monitor)."""
        with self._lock:
            cfg = self.config
            if not cfg:
                return self.snapshot()

            # Priority 0: Complete any partial exit retry before anything else!
            if self.pending_exit is not None:
                self.last_tick_ts = int(self._now())
                return self._retry_pending_exit_locked()

            # Priority 0.5: Auto-start fresh trading session at 5:31 PM IST after hitting Daily Session SL limit or scheduled pause!
            if self.status in ("PAUSED_SESSION_SL", "PAUSED_NEXT_SESSION") and self.session_resume_ts > 0 and self._now() >= self.session_resume_ts:
                self.last_tick_ts = int(self._now())
                prev_status = self.status
                prev_reason = self.session_pause_reason
                s_info = get_btc_session_info(self._now())
                self.session_id = s_info["session_id"]
                self.session_sl_count = 0
                self._clear_session_resume_locked()
                pause_desc = f" (after {prev_reason})" if prev_reason and prev_status == "PAUSED_NEXT_SESSION" else ""
                sched = evaluate_schedule_window(self._now(), cfg.schedule_enabled, cfg.schedule_start_time, cfg.schedule_stop_time, cfg.schedule_days)
                if cfg.schedule_enabled and not sched["in_window"]:
                    self.running = True
                    self._schedule_fresh_on_open = True
                    self.status = "PAUSED_SCHEDULE_WINDOW"
                    self._log(
                        "SCHEDULE_WAIT",
                        f"New BTC session (5:31 PM IST) started{pause_desc} — Session SL count reset (0/{cfg.max_session_sls}). "
                        f"Waiting for trading window start at {sched['start_time']} IST.",
                    )
                    self._save_state_locked()
                    return self.snapshot()
                self._log(
                    "SESSION_AUTO_START",
                    f"New BTC trading session (5:31 PM IST) started{pause_desc} — Session SL count reset (0/{cfg.max_session_sls}). "
                    f"Auto-starting fresh contracts at prevailing market rate.",
                )
                reentered = self._auto_reenter_locked(cfg, force_fresh_expiry=True)
                if not reentered:
                    if self._last_reenter_blocked_by_lock:
                        self.running = False
                        self.status = "STOPPED"
                        self._clear_session_resume_locked()
                        self._save_state_locked()
                        return self.snapshot()
                    # Retry cleanly 15s later if exchange contracts/quotes were momentarily unavailable
                    self.running = False
                    self.status = prev_status
                    self.session_pause_reason = prev_reason
                    self.session_resume_ts = int(self._now()) + 15
                    self.session_resume_label = "retrying in 15s"
                    self._save_state_locked()
                return self.snapshot()

            # Keep session SL counter fresh across 5:30 PM IST boundary while running
            if self.status not in ("PAUSED_SESSION_SL", "PAUSED_NEXT_SESSION"):
                self._sync_session_window_locked()
            self._reconcile_tsl_state_locked()

            # Priority 0.75: Dual-Session Auto-Switch OR Single Trading Time Window Enforcement (IST, 12-hour AM/PM)
            if self.running and cfg.dual_schedule_enabled:
                dual = evaluate_dual_schedule(self._now(), True, cfg.dual_sessions, self.dual_completed_keys)
                if len(self.tranches) > 0:
                    own = next((s for s in dual["sessions"] if s["id"] == self.active_dual_session_id), None) or dual.get("active_session")
                    if own is not None and not own["in_window_raw"]:
                        if own.get("exit_on_stop", True):
                            self.last_tick_ts = int(self._now())
                            self._exit_all_locked(
                                f"DUAL SESSION STOP ({own['name']} · {own['stop_time']} IST)",
                                "EXITED_SCHEDULE_STOP",
                                allow_reenter=False,
                            )
                            return self.snapshot()
                        # exit_on_stop == False: monitor TP/TSL/SL below, block new ladder entries
                        sched = {"in_window": False}
                    else:
                        sched = {"in_window": True}
                else:
                    runnable = dual.get("runnable_session")
                    if runnable is not None:
                        self.active_dual_session_id = runnable["id"]
                        self.active_dual_instance_key = runnable["instance_key"]
                        target_cfg = self._apply_dual_session_to_cfg_locked(cfg, runnable)
                        otm_note = f" ±{target_cfg.otm_pct:g}%" if target_cfg.strategy_type in ("strangle", "iron_condor") else ""
                        lev_note = f" · {target_cfg.leverage}x" if (target_cfg.side == "sell" or target_cfg.is_future or target_cfg.has_short_leg) else ""
                        self._log(
                            "DUAL_SESSION_SWITCH",
                            f"Auto-switching to {runnable['name']}: {target_cfg.strategy_label()}{otm_note} "
                            f"({target_cfg.expiry_bucket.upper()}{lev_note} · TP {target_cfg.tp_value:g}% / SL {target_cfg.sl_value:g}%"
                            f"{' · TSL ON' if target_cfg.tsl_enabled else ''}) · Window {runnable['start_time']}–{runnable['stop_time']} IST.",
                        )
                        if self._resolve_fresh_legs is not None:
                            self.last_tick_ts = int(self._now())
                            reentered = self._auto_reenter_locked(target_cfg, force_fresh_expiry=True)
                            if reentered:
                                return self.snapshot()
                            if self._last_reenter_blocked_by_lock:
                                self.running = False
                                self.active_dual_session_id = ""
                                self.status = "STOPPED"
                                self._save_state_locked()
                                return self.snapshot()
                            # Keep waiting on retry if contracts/quotes temporarily unavailable
                            self.active_dual_session_id = ""
                            self.status = "PAUSED_SCHEDULE_WINDOW"
                            self._save_state_locked()
                            return self.snapshot()
                        # No resolver injected (e.g., deterministic unit tests): apply session params keeping existing legs
                        self.config = target_cfg
                        cfg = target_cfg
                        self.status = "ARMED_WAITING_T1"
                        self._save_state_locked()
                        sched = {"in_window": True}
                    else:
                        if self.status != "PAUSED_SCHEDULE_WINDOW":
                            self.status = "PAUSED_SCHEDULE_WINDOW"
                            nxt = dual.get("next_session")
                            nxt_txt = f"Next: {nxt['name']} at {nxt['start_time']} IST ({nxt['start_label']})" if nxt else "No upcoming enabled session"
                            self._log("SCHEDULE_WAIT", f"Dual Auto-Switch standby (now {dual['now_ist_12h']}). {nxt_txt}.")
                            self._save_state_locked()
                        self.last_tick_ts = int(self._now())
                        return self.snapshot()
            else:
                sched = evaluate_schedule_window(
                    self._now(), cfg.schedule_enabled, cfg.schedule_start_time, cfg.schedule_stop_time, cfg.schedule_days
                )
                if self.running and cfg.schedule_enabled:
                    if not sched["in_window"]:
                        if len(self.tranches) == 0:
                            if self.status != "PAUSED_SCHEDULE_WINDOW":
                                self.status = "PAUSED_SCHEDULE_WINDOW"
                                self._log(
                                    "SCHEDULE_WAIT",
                                    f"Outside trading window ({sched['start_time']} – {sched['stop_time']} IST, now {sched['now_ist_12h']}). "
                                    f"Waiting to auto-start at {sched['start_time']} IST.",
                                )
                                self._save_state_locked()
                            self.last_tick_ts = int(self._now())
                            return self.snapshot()
                        elif cfg.schedule_exit_on_stop:
                            self.last_tick_ts = int(self._now())
                            self._exit_all_locked(
                                f"TRADING WINDOW STOP ({sched['stop_time']} IST)",
                                "EXITED_SCHEDULE_STOP",
                                allow_reenter=False,
                            )
                            return self.snapshot()
                        # else: schedule_exit_on_stop == False -> allow TP/TSL/SL monitoring below, but block new ladder tranches!
                    elif self.status == "PAUSED_SCHEDULE_WINDOW":
                        need_fresh = bool(self._schedule_fresh_on_open)
                        self._schedule_fresh_on_open = False
                        self._log(
                            "SCHEDULE_START",
                            f"Trading window OPEN ({sched['start_time']} – {sched['stop_time']} IST, now {sched['now_ist_12h']}) — starting strategy.",
                        )
                        if need_fresh and self._resolve_fresh_legs is not None:
                            reentered = self._auto_reenter_locked(cfg, force_fresh_expiry=True)
                            if reentered:
                                return self.snapshot()
                            if self._last_reenter_blocked_by_lock:
                                self.running = False
                                self.status = "STOPPED"
                                self._save_state_locked()
                                return self.snapshot()
                        self.status = "ARMED_WAITING_T1"
                        self._save_state_locked()
                elif self.running and (not cfg.schedule_enabled) and self.status == "PAUSED_SCHEDULE_WINDOW":
                    self._schedule_fresh_on_open = False
                    self.status = "ARMED_WAITING_T1"
                    self._save_state_locked()

            quotes = self._combined_quotes(cfg)
            if quotes["ok"]:
                self.last_quotes = quotes
            self.last_tick_ts = int(self._now())

            if not self.running or not quotes["ok"]:
                if self.running and not quotes["ok"] and len(self.tranches) == 0:
                    now_ts = int(self._now())
                    if now_ts - self._last_quote_warn_ts >= 30:
                        self._last_quote_warn_ts = now_ts
                        missing = []
                        if cfg.is_future and float(quotes.get("future_entry_px") or 0.0) <= 0.0:
                            missing.append(cfg.future_symbol)
                        if cfg.has_call and float(quotes.get("call_entry_px") or 0.0) <= 0.0:
                            missing.append(cfg.call_symbol)
                        if cfg.has_put and float(quotes.get("put_entry_px") or 0.0) <= 0.0:
                            missing.append(cfg.put_symbol)
                        self._log(
                            "QUOTE_WAIT",
                            f"Waiting for live quotes before Tranche 1 entry — missing/empty quote on {', '.join(missing) or cfg.contracts_label()}. Retrying every 2s.",
                        )
                        self._save_state_locked()
                return self.snapshot()

            comb_ent_px = quotes["combined_entry_px"]

            # 1) Check Tranche 1 Entry (if no tranches entered yet)
            if len(self.tranches) == 0:
                should_enter_t1 = False
                if cfg.entry_spread <= 0:
                    should_enter_t1 = True
                elif cfg.side == "buy":
                    should_enter_t1 = comb_ent_px <= cfg.entry_spread
                else:
                    should_enter_t1 = comb_ent_px >= cfg.entry_spread

                if should_enter_t1:
                    self._enter_tranche_locked(cfg, quotes)
                return self.snapshot()

            # 2) Compute live combined metrics for open tranches
            metrics = self._compute_metrics_locked()
            comb_pnl_usd = metrics["combined_pnl_usd"]
            comb_pnl_pct = metrics["combined_pnl_pct"]

            # 3) PROFIT TARGET CHECK — ACTIVE AT ANY TIME once >= 1 tranche is entered!
            if cfg.tp_value > 0:
                tp_hit = (comb_pnl_pct >= cfg.tp_value) if cfg.tp_mode == "pct" else (comb_pnl_usd >= cfg.tp_value)
                if tp_hit:
                    tp_lbl = f"+{cfg.tp_value:.2f}%" if cfg.tp_mode == "pct" else f"+${cfg.tp_value:.2f}"
                    self._exit_all_locked(f"PROFIT TARGET HIT ({tp_lbl})", "EXITED_TP", allow_reenter=True)
                    return self.snapshot()

            # 3.5) TRAILING PROFIT SL (TSL) — strictly profit-only (>= 0% cost-to-cost)!
            # Never activates below max(START +%, DROP %), never sets a negative floor, and never overrides regular SL on losses.
            if cfg.tsl_enabled and cfg.tsl_trail_pct > 0:
                eff_act = self._tsl_effective_activate_pct(cfg)
                tsl_state_changed = False
                if comb_pnl_pct > self.peak_pnl_pct:
                    self.peak_pnl_pct = comb_pnl_pct
                    tsl_state_changed = True
                if not self.tsl_active and comb_pnl_pct >= eff_act:
                    self.tsl_active = True
                    floor_pct = max(0.0, round(self.peak_pnl_pct - cfg.tsl_trail_pct, 4))
                    self.trailing_sl_pnl_pct = floor_pct
                    lock_desc = "COST-TO-COST (0.00%)" if floor_pct <= 1e-6 else f"+{floor_pct:.2f}% profit"
                    self._log(
                        "TSL_ARMED",
                        f"Trailing Profit SL ARMED at +{comb_pnl_pct:.2f}% profit — locking {lock_desc} "
                        f"(Drop {cfg.tsl_trail_pct:g}% behind peak).",
                    )
                    tsl_state_changed = True
                elif self.tsl_active:
                    cand_floor = max(0.0, round(self.peak_pnl_pct - cfg.tsl_trail_pct, 4))
                    if self.trailing_sl_pnl_pct is None or cand_floor > self.trailing_sl_pnl_pct:
                        self.trailing_sl_pnl_pct = cand_floor
                        tsl_state_changed = True
                if tsl_state_changed:
                    self._save_state_locked()

                if self.tsl_active and self.trailing_sl_pnl_pct is not None and self.trailing_sl_pnl_pct >= 0.0:
                    if comb_pnl_pct <= self.trailing_sl_pnl_pct:
                        tsl_lbl = f"Locked +{self.trailing_sl_pnl_pct:.2f}% · Peak +{self.peak_pnl_pct:.2f}% · Drop {cfg.tsl_trail_pct:g}%"
                        self._exit_all_locked(f"TRAILING SL HIT ({tsl_lbl})", "EXITED_TSL", allow_reenter=True)
                        return self.snapshot()

            # 4) LADDER ENTRY CHECK (if entries are not yet complete and inside trading window)
            if (not cfg.schedule_enabled or sched["in_window"]) and (not self.entries_complete) and len(self.tranches) < cfg.max_tranches:
                trig = self._compute_next_ladder_trigger(cfg)
                if trig is not None:
                    ladder_hit = (comb_ent_px <= trig) if cfg.side == "buy" else (comb_ent_px >= trig)
                    if ladder_hit:
                        self._enter_tranche_locked(cfg, quotes)
                        # Recompute metrics right after tranche fill (or insufficient-funds completion)
                        metrics = self._compute_metrics_locked()
                        comb_pnl_usd = metrics["combined_pnl_usd"]
                        comb_pnl_pct = metrics["combined_pnl_pct"]

            # 4.5) EMERGENCY MAX-LOSS KILL-SWITCH — active EVEN while entries_complete == False!
            # Prevents runaway liquidation drawdowns when laddering hasn't filled all tranches yet.
            if (not self.entries_complete) and len(self.tranches) >= 1 and cfg.emergency_sl_pct > 0:
                if comb_pnl_pct <= -cfg.emergency_sl_pct:
                    self._exit_all_locked(
                        f"EMERGENCY SL HIT ({comb_pnl_pct:.2f}% <= -{cfg.emergency_sl_pct:g}% while tranches incomplete)",
                        "EXITED_SL",
                        allow_reenter=False,
                    )
                    return self.snapshot()

            # 5) STOP LOSS CHECK — STRICTLY LOCKED UNTIL ALL TRANCHES ARE ENTERED (or insufficient funds)!
            # Uses Phase 1 continuously trailed SL when TSL is enabled and peak > 0% (prior to Phase 2 profit-lock).
            if self.entries_complete and cfg.sl_value > 0:
                if metrics.get("sl_trailed_active") and metrics.get("effective_sl_pnl_pct") is not None:
                    eff_sl_pct = float(metrics["effective_sl_pnl_pct"])
                    if comb_pnl_pct <= eff_sl_pct:
                        if eff_sl_pct >= 0.0:
                            self._exit_all_locked("TRAILING SL HIT (Cost-to-Cost 0.00%)", "EXITED_TSL", allow_reenter=True)
                        else:
                            sl_lbl = f"Trailed {eff_sl_pct:.2f}% from -{cfg.sl_value:g}%, Peak +{self.peak_pnl_pct:.2f}%"
                            self._exit_all_locked(f"STOP LOSS HIT ({sl_lbl} · {self.entries_complete_reason})", "EXITED_SL", allow_reenter=True)
                        return self.snapshot()
                else:
                    sl_hit = (comb_pnl_pct <= -cfg.sl_value) if cfg.sl_mode == "pct" else (comb_pnl_usd <= -cfg.sl_value)
                    if sl_hit:
                        sl_lbl = f"-{cfg.sl_value:.2f}%" if cfg.sl_mode == "pct" else f"-${cfg.sl_value:.2f}"
                        self._exit_all_locked(f"STOP LOSS HIT ({sl_lbl} · {self.entries_complete_reason})", "EXITED_SL", allow_reenter=True)
                        return self.snapshot()

            return self.snapshot()

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            if self.status not in ("PAUSED_SESSION_SL", "PAUSED_NEXT_SESSION"):
                self._sync_session_window_locked()
            self._reconcile_tsl_state_locked()
            metrics = self._compute_metrics_locked()
            cfg = self.config
            return {
                "success": True,
                "running": self.running,
                "status": self.status,
                "entries_complete": self.entries_complete,
                "entries_complete_reason": self.entries_complete_reason,
                "cycle_no": self.cycle_no,
                "cycle_history": list(self.cycle_history[:20]),
                "pending_exit": dict(self.pending_exit) if self.pending_exit else None,
                "config": cfg.to_dict() if cfg else None,
                "upcoming_rules": cfg.resolved_upcoming_rules() if cfg else None,
                "upcoming_rules_diff_count": cfg.upcoming_rules_diff_count() if cfg else 0,
                "quotes": dict(self.last_quotes),
                "metrics": metrics,
                "session": {
                    "session_id": self.session_id,
                    "sl_count": self.session_sl_count,
                    "max_sls": cfg.max_session_sls if cfg else 0,
                    "auto_resume_next_session": cfg.auto_resume_next_session if cfg else True,
                    "resume_ts": self.session_resume_ts,
                    "resume_label": self.session_resume_label,
                    "pause_reason": self.session_pause_reason,
                },
                "schedule": {
                    **evaluate_schedule_window(
                        self._now(),
                        cfg.schedule_enabled if cfg else False,
                        cfg.schedule_start_time if cfg else "12:30 AM",
                        cfg.schedule_stop_time if cfg else "01:30 PM",
                        cfg.schedule_days if cfg else "all",
                    ),
                    "exit_on_stop": bool(cfg.schedule_exit_on_stop) if cfg else True,
                },
                "dual_schedule": {
                    **evaluate_dual_schedule(
                        self._now(),
                        cfg.dual_schedule_enabled if cfg else False,
                        cfg.dual_sessions if cfg else default_dual_sessions(),
                        self.dual_completed_keys,
                    ),
                    "active_session_id": self.active_dual_session_id,
                },
                "realized_pnl_usd": self.realized_pnl_usd,
                "exit_summary": dict(self.exit_summary) if self.exit_summary else None,
                "last_tick_ts": self.last_tick_ts,
                "logs": list(self.logs[:80]),
            }
