"""Fetch BTCUSD 1h (2025-12-15..2026-12-28) and 52 weekly Friday BTC option expiries (15m real MARK)."""

from __future__ import annotations

import datetime
import json
import os
import ssl
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

SCRATCH_DIR = "/Users/vaibhav/.gemini/antigravity/brain/5037c87d-0427-4403-beaf-21c385d4e859/scratch"
BTC_1H_OUT = os.path.join(SCRATCH_DIR, "btcusd_1h_2026.json")
WEEKLY_OUT = os.path.join(SCRATCH_DIR, "weekly_options_15m_2026.json")
BASE_URL = "https://api.india.delta.exchange/v2/history/candles"

SSL_CTX = ssl.create_default_context()


def _get_json(url: str, retries: int = 3) -> Optional[Dict[str, Any]]:
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20, context=SSL_CTX) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            if attempt == retries - 1:
                return None
            time.sleep(0.35 * (attempt + 1))
    return None


def fetch_btcusd_1h() -> List[Dict[str, Any]]:
    t_start = int(datetime.datetime(2025, 12, 15, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
    t_end = int(datetime.datetime(2026, 12, 28, 12, 0, tzinfo=datetime.timezone.utc).timestamp())
    by_ts: Dict[int, Dict[str, Any]] = {}
    cur = t_start
    while cur < t_end:
        nxt = min(t_end, cur + 86400 * 60)
        res = _get_json(f"{BASE_URL}?resolution=1h&symbol=BTCUSD&start={cur}&end={nxt}")
        if res and res.get("result"):
            for c in res["result"]:
                ts = int(c["time"])
                by_ts[ts] = {
                    "time": ts,
                    "open": float(c["open"]),
                    "high": float(c["high"]),
                    "low": float(c["low"]),
                    "close": float(c["close"]),
                    "volume": float(c.get("volume") or 0.0),
                }
        cur = nxt

    bars = [by_ts[t] for t in sorted(by_ts.keys())]
    with open(BTC_1H_OUT, "w", encoding="utf-8") as fh:
        json.dump(bars, fh)
    return bars


def _candidate_strikes(target: float, avoid_strike: Optional[float] = None, direction: int = 0) -> List[int]:
    cands: List[int] = []
    for step in (1000, 500, 2000):
        base = int(round(target / float(step)) * step)
        for mult in (0, 1, -1, 2, -2):
            k = base + mult * step
            if k <= 0:
                continue
            if avoid_strike is not None:
                if direction > 0 and k <= avoid_strike:
                    continue
                if direction < 0 and k >= avoid_strike:
                    continue
            if k not in cands:
                cands.append(k)
    cands.sort(key=lambda k: abs(k - target))
    return cands[:6]


def _fetch_leg_15m(opt_type: str, target_strike: float, code: str, t_start: int, t_end: int,
                   avoid_strike: Optional[float] = None, direction: int = 0) -> Optional[Tuple[int, Dict[int, Dict[str, Any]]]]:
    for k in _candidate_strikes(target_strike, avoid_strike=avoid_strike, direction=direction):
        sym = f"MARK:{opt_type}-BTC-{k}-{code}"
        res = _get_json(f"{BASE_URL}?resolution=15m&symbol={sym}&start={t_start}&end={t_end}")
        rows = (res or {}).get("result") or []
        if len(rows) >= 500:
            cmap = {int(r["time"]): r for r in rows}
            return k, cmap
    return None


def _find_spot_near(bars_by_ts: Dict[int, Dict[str, Any]], ts: int) -> Optional[float]:
    for off in (0, -3600, 3600, -7200, 7200):
        b = bars_by_ts.get(ts + off)
        if b:
            return float(b["open"])
    return None


def fetch_single_expiry(exp_date: datetime.date, bars_by_ts: Dict[int, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    expiry_ts = int(datetime.datetime(exp_date.year, exp_date.month, exp_date.day, 12, 0, tzinfo=datetime.timezone.utc).timestamp())
    t_start = expiry_ts - 7 * 86400
    t_end = expiry_ts - 2 * 3600
    spot_7d = _find_spot_near(bars_by_ts, t_start)
    spot_5d = _find_spot_near(bars_by_ts, expiry_ts - 5 * 86400)
    if not spot_7d or not spot_5d:
        return None
    code = exp_date.strftime("%d%m%y")

    atm_c = _fetch_leg_15m("C", spot_7d, code, t_start, t_end)
    if not atm_c:
        return None
    k_atm, map_atm_c = atm_c
    # Fetch exact matching strike for ATM put
    res_p = _get_json(f"{BASE_URL}?resolution=15m&symbol=MARK:P-BTC-{k_atm}-{code}&start={t_start}&end={t_end}")
    rows_p = (res_p or {}).get("result") or []
    if len(rows_p) < 500:
        return None
    map_atm_p = {int(r["time"]): r for r in rows_p}

    c3 = _fetch_leg_15m("C", spot_7d * 1.03, code, t_start, t_end, avoid_strike=k_atm, direction=1)
    p3 = _fetch_leg_15m("P", spot_7d * 0.97, code, t_start, t_end, avoid_strike=k_atm, direction=-1)
    c5 = _fetch_leg_15m("C", spot_7d * 1.05, code, t_start, t_end, avoid_strike=k_atm, direction=1)
    p5 = _fetch_leg_15m("P", spot_7d * 0.95, code, t_start, t_end, avoid_strike=k_atm, direction=-1)

    if not (c3 and p3 and c5 and p5):
        return None

    k_c3, map_c3 = c3
    k_p3, map_p3 = p3
    k_c5, map_c5 = c5
    k_p5, map_p5 = p5

    common = sorted(
        set(map_atm_c.keys())
        & set(map_atm_p.keys())
        & set(map_c3.keys())
        & set(map_p3.keys())
        & set(map_c5.keys())
        & set(map_p5.keys())
    )
    if len(common) < 500:
        return None

    def _pack(cmap: Dict[int, Dict[str, Any]]) -> Dict[str, Any]:
        return {
            "open0": round(float(cmap[common[0]]["open"]), 4),
            "closes": [round(float(cmap[t]["close"]), 4) for t in common],
        }

    return {
        "expiry_date": exp_date.isoformat(),
        "expiry_ts": expiry_ts,
        "spot_7d": round(spot_7d, 2),
        "spot_5d": round(spot_5d, 2),
        "strikes": {
            "atm": k_atm,
            "c3": k_c3,
            "p3": k_p3,
            "c5": k_c5,
            "p5": k_p5,
        },
        "ts": common,
        "legs": {
            "atm_c": _pack(map_atm_c),
            "atm_p": _pack(map_atm_p),
            "c3": _pack(map_c3),
            "p3": _pack(map_p3),
            "c5": _pack(map_c5),
            "p5": _pack(map_p5),
        },
    }


def main() -> None:
    os.makedirs(SCRATCH_DIR, exist_ok=True)
    bars = fetch_btcusd_1h()
    bars_by_ts = {b["time"]: b for b in bars}
    print(f"BTCUSD_1H: {len(bars)} bars ({datetime.datetime.utcfromtimestamp(bars[0]['time']).date()}..{datetime.datetime.utcfromtimestamp(bars[-1]['time']).date()})")

    # All Fridays from 2026-01-02 through 2026-12-25 (52 weeks)
    fridays: List[datetime.date] = []
    d = datetime.date(2026, 1, 2)
    while d <= datetime.date(2026, 12, 25):
        fridays.append(d)
        d += datetime.timedelta(days=7)

    results: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=12) as ex:
        futs = [ex.submit(fetch_single_expiry, fd, bars_by_ts) for fd in fridays]
        for f in as_completed(futs):
            rec = f.result()
            if rec:
                results.append(rec)

    results.sort(key=lambda r: r["expiry_date"])
    with open(WEEKLY_OUT, "w", encoding="utf-8") as fh:
        json.dump(results, fh)

    span = f"{results[0]['expiry_date']}..{results[-1]['expiry_date']}" if results else "NONE"
    print(f"WEEKLY_15M: {len(results)} / {len(fridays)} expiries fetched ({span})")


if __name__ == "__main__":
    main()
