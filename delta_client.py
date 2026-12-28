"""
Delta Exchange India Production API v2 Client (Zero external dependencies).
Supports:
  - Public Market Data: products catalog, live tickers, historical OHLCV candles
  - Authenticated Account & Trading (HMAC-SHA256): balances, positions, open orders,
    bracket order execution (Buy/Sell with Stop Loss & Take Profit), order cancellation
  - Safe built-in Paper Trading Simulator (tracks live-priced orders/positions when
    API keys are not set or when user selects PAPER mode)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple


INDIA_PROD_REST = "https://api.india.delta.exchange"
INDIA_PROD_WS = "wss://socket.india.delta.exchange"

RESOLUTION_SECONDS: Dict[str, int] = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "2h": 7200,
    "4h": 14400,
    "6h": 21600,
    "12h": 43200,
    "1d": 86400,
    "1w": 604800,
}


def _build_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    for ca_path in (
        "/etc/ssl/cert.pem",
        "/private/etc/ssl/cert.pem",
        os.environ.get("SSL_CERT_FILE"),
        os.environ.get("REQUESTS_CA_BUNDLE"),
        os.environ.get("CURL_CA_BUNDLE"),
    ):
        if ca_path and os.path.isfile(ca_path):
            try:
                ctx.load_verify_locations(cafile=ca_path)
            except Exception:
                pass
    return ctx


class DeltaExchangeClient:
    def __init__(
        self,
        base_url: str = INDIA_PROD_REST,
        api_key: str = "",
        api_secret: str = "",
        timeout: float = 12.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip()
        self.api_secret = api_secret.strip()
        self.timeout = timeout
        self._ssl_ctx = _build_ssl_context()

        # In-memory caches
        self._lock = threading.Lock()
        self._products_cache: List[Dict[str, Any]] = []
        self._products_by_symbol: Dict[str, Dict[str, Any]] = {}
        self._products_ts: float = 0.0
        self._tickers_cache: Dict[str, Dict[str, Any]] = {}
        self._tickers_ts: float = 0.0

        # Request trace log for Bloomberg API/MCP log pane
        self.trace_log: List[Dict[str, Any]] = []

    def set_credentials(self, api_key: str, api_secret: str) -> None:
        with self._lock:
            self.api_key = api_key.strip()
            self.api_secret = api_secret.strip()

    @property
    def has_credentials(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def _log_trace(
        self,
        source: str,
        method: str,
        endpoint: str,
        status: int,
        latency_ms: float,
        ok: bool,
        note: str = "",
    ) -> None:
        entry = {
            "ts": int(time.time() * 1000),
            "source": source,
            "method": method,
            "endpoint": endpoint,
            "status": status,
            "latency_ms": round(latency_ms, 1),
            "ok": ok,
            "note": note,
        }
        with self._lock:
            self.trace_log.insert(0, entry)
            if len(self.trace_log) > 120:
                del self.trace_log[120:]

    def _sign(self, method: str, timestamp: str, path: str, query_string: str, payload: str) -> str:
        message = f"{method.upper()}{timestamp}{path}{query_string}{payload}"
        return hmac.new(
            self.api_secret.encode("utf-8"),
            message.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        body: Optional[Dict[str, Any]] = None,
        auth: bool = False,
    ) -> Dict[str, Any]:
        query_string = ""
        if params:
            encoded = urllib.parse.urlencode(
                {k: v for k, v in params.items() if v is not None}
            )
            if encoded:
                query_string = f"?{encoded}"

        url = f"{self.base_url}{path}{query_string}"
        payload_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        data_bytes = payload_str.encode("utf-8") if payload_str else None

        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "DeltaTerminal/1.0",
        }
        # Force fresh TCP/TLS connection on write/order requests so proxy/upstream
        # never tries to reuse a stale idle keep-alive socket ("cannot rewind body after connection loss").
        if method.upper() != "GET":
            headers["Connection"] = "close"
            headers["Proxy-Connection"] = "close"
        if auth:
            if not self.has_credentials:
                return {
                    "success": False,
                    "error": {
                        "code": "MISSING_CREDENTIALS",
                        "message": "Delta Exchange India API Key & Secret are required for live account/trading calls.",
                    },
                }
            ts = str(int(time.time()))
            sig = self._sign(method, ts, path, query_string, payload_str)
            headers["api-key"] = self.api_key
            headers["timestamp"] = ts
            headers["signature"] = sig

        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method.upper())
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl_ctx) as resp:
                raw = resp.read().decode("utf-8")
                latency = (time.time() - t0) * 1000.0
                parsed = json.loads(raw)
                ok = bool(parsed.get("success", True))
                self._log_trace("DIRECT_API", method.upper(), f"{path}{query_string}", resp.status, latency, ok)
                return parsed
        except urllib.error.HTTPError as exc:
            latency = (time.time() - t0) * 1000.0
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8")
                err_json = json.loads(err_body)
            except Exception:
                err_json = {"error": {"code": f"HTTP_{exc.code}", "message": err_body or str(exc)}}
            self._log_trace("DIRECT_API", method.upper(), f"{path}{query_string}", exc.code, latency, False, str(exc.reason))
            return {"success": False, "status": exc.code, **err_json}
        except Exception as exc:
            latency = (time.time() - t0) * 1000.0
            self._log_trace("DIRECT_API", method.upper(), f"{path}{query_string}", 0, latency, False, str(exc))
            return {"success": False, "error": {"code": "NETWORK_ERROR", "message": str(exc)}}

    # ------------------------------------------------------------------
    # Public Market Data
    # ------------------------------------------------------------------

    def get_products(self, force_refresh: bool = False) -> List[Dict[str, Any]]:
        now = time.time()
        with self._lock:
            if not force_refresh and self._products_cache and (now - self._products_ts) < 300:
                return self._products_cache

        res = self.request("GET", "/v2/products", params={"states": "live"})
        if not res.get("success"):
            return self._products_cache

        items = res.get("result") or []
        normalized: List[Dict[str, Any]] = []
        by_sym: Dict[str, Dict[str, Any]] = {}
        for p in items:
            sym = p.get("symbol")
            if not sym:
                continue
            max_lev, def_lev, lev_opts, init_margin = _extract_leverage_info(p)
            item = {
                "id": p.get("id"),
                "symbol": sym,
                "description": p.get("description") or sym,
                "contract_type": p.get("contract_type") or "",
                "tick_size": float(p.get("tick_size") or 0.01),
                "contract_value": str(p.get("contract_value") or "1"),
                "strike_price": _safe_float(p.get("strike_price")),
                "settlement_time": p.get("settlement_time") or "",
                "taker_commission_rate": _safe_float(p.get("taker_commission_rate")) or 0.0003,
                "settling_asset": (p.get("settling_asset") or {}).get("symbol", "USD"),
                "quoting_asset": (p.get("quoting_asset") or {}).get("symbol", "USD"),
                "underlying_asset": (p.get("underlying_asset") or {}).get("symbol", ""),
                "is_quanto": bool(p.get("is_quanto", False)),
                "initial_margin": init_margin,
                "default_leverage": def_lev,
                "max_leverage": max_lev,
                "leverage_options": lev_opts,
            }
            normalized.append(item)
            by_sym[sym] = item

        # Put perpetual futures first, then futures, then options
        rank = {"perpetual_futures": 0, "futures": 1, "spot": 2, "call_options": 3, "put_options": 4}
        normalized.sort(key=lambda x: (rank.get(x["contract_type"], 9), x["symbol"]))

        with self._lock:
            self._products_cache = normalized
            self._products_by_symbol = by_sym
            self._products_ts = now
        return normalized

    def get_tickers(self, force_refresh: bool = False, max_age: float = 10.0) -> Dict[str, Dict[str, Any]]:
        now = time.time()
        with self._lock:
            if not force_refresh and self._tickers_cache and (now - self._tickers_ts) < max(0.2, float(max_age)):
                return self._tickers_cache

        res = self.request("GET", "/v2/tickers")
        if not res.get("success"):
            return self._tickers_cache

        by_sym: Dict[str, Dict[str, Any]] = {}
        for t in res.get("result") or []:
            sym = t.get("symbol")
            if not sym:
                continue
            quotes = t.get("quotes") or {}
            g_raw = t.get("greeks") or {}
            by_sym[sym] = {
                "symbol": sym,
                "product_id": t.get("product_id"),
                "close": _safe_float(t.get("close")),
                "open": _safe_float(t.get("open")),
                "high": _safe_float(t.get("high")),
                "low": _safe_float(t.get("low")),
                "mark_price": _safe_float(t.get("mark_price")),
                "spot_price": _safe_float(t.get("spot_price")),
                "volume": _safe_float(t.get("volume")),
                "turnover_usd": _safe_float(t.get("turnover_usd")),
                "oi": _safe_float(t.get("oi")),
                "oi_contracts": _safe_float(t.get("oi_contracts")),
                "oi_value_usd": _safe_float(t.get("oi_value_usd")),
                "oi_change_usd_6h": _safe_float(t.get("oi_change_usd_6h")),
                "funding_rate": _safe_float(t.get("funding_rate")),
                "mark_change_24h": _safe_float(t.get("mark_change_24h")),
                "ltp_change_24h": _safe_float(t.get("ltp_change_24h")),
                "best_bid": _safe_float(quotes.get("best_bid")),
                "best_ask": _safe_float(quotes.get("best_ask")),
                "bid_size": _safe_float(quotes.get("bid_size")),
                "ask_size": _safe_float(quotes.get("ask_size")),
                "mark_iv": _safe_float(quotes.get("mark_iv")) or _safe_float(t.get("mark_vol")),
                "bid_iv": _safe_float(quotes.get("bid_iv")),
                "ask_iv": _safe_float(quotes.get("ask_iv")),
                "greeks": {
                    "delta": _safe_float(g_raw.get("delta")),
                    "gamma": _safe_float(g_raw.get("gamma")),
                    "theta": _safe_float(g_raw.get("theta")),
                    "vega": _safe_float(g_raw.get("vega")),
                    "rho": _safe_float(g_raw.get("rho")),
                } if g_raw else None,
            }

        with self._lock:
            self._tickers_cache = by_sym
            self._tickers_ts = now
        return by_sym

    def get_ticker(self, symbol: str) -> Optional[Dict[str, Any]]:
        res = self.request("GET", f"/v2/tickers/{urllib.parse.quote(symbol)}")
        if not res.get("success") or not res.get("result"):
            return None
        t = res["result"]
        quotes = t.get("quotes") or {}
        g_raw = t.get("greeks") or {}
        return {
            "symbol": t.get("symbol", symbol),
            "product_id": t.get("product_id"),
            "close": _safe_float(t.get("close")),
            "open": _safe_float(t.get("open")),
            "high": _safe_float(t.get("high")),
            "low": _safe_float(t.get("low")),
            "mark_price": _safe_float(t.get("mark_price")),
            "spot_price": _safe_float(t.get("spot_price")),
            "volume": _safe_float(t.get("volume")),
            "turnover_usd": _safe_float(t.get("turnover_usd")),
            "oi": _safe_float(t.get("oi")),
            "funding_rate": _safe_float(t.get("funding_rate")),
            "mark_change_24h": _safe_float(t.get("mark_change_24h")),
            "best_bid": _safe_float(quotes.get("best_bid")),
            "best_ask": _safe_float(quotes.get("best_ask")),
            "greeks": {
                "delta": _safe_float(g_raw.get("delta")),
                "gamma": _safe_float(g_raw.get("gamma")),
                "theta": _safe_float(g_raw.get("theta")),
                "vega": _safe_float(g_raw.get("vega")),
            } if g_raw else None,
        }

    def search_symbols(
        self, query: str = "", contract_type: str = "all", limit: int = 60
    ) -> List[Dict[str, Any]]:
        products = self.get_products()
        tickers = self.get_tickers()
        q = query.strip().upper()
        ct = contract_type.strip().lower()

        results: List[Dict[str, Any]] = []
        for p in products:
            if ct and ct != "all":
                if ct == "perp" and p["contract_type"] != "perpetual_futures":
                    continue
                elif ct == "fut" and p["contract_type"] != "futures":
                    continue
                elif ct == "opt" and p["contract_type"] not in ("call_options", "put_options"):
                    continue
                elif ct not in ("perp", "fut", "opt") and p["contract_type"] != ct:
                    continue

            sym = p["symbol"]
            desc = p["description"].upper()
            if q and (q not in sym.upper()) and (q not in desc):
                continue

            tk = tickers.get(sym) or {}
            results.append(
                {
                    **p,
                    "price": tk.get("close") or tk.get("mark_price"),
                    "mark_price": tk.get("mark_price"),
                    "change_24h": tk.get("mark_change_24h"),
                    "volume": tk.get("volume"),
                    "turnover_usd": tk.get("turnover_usd") or 0.0,
                    "funding_rate": tk.get("funding_rate"),
                    "best_bid": tk.get("best_bid"),
                    "best_ask": tk.get("best_ask"),
                }
            )

        # Prioritize exact prefix match & highest 24h turnover
        def sort_key(item: Dict[str, Any]) -> Tuple[int, float, str]:
            exact = 0 if (q and item["symbol"].upper() == q) else (
                1 if (q and item["symbol"].upper().startswith(q)) else 2
            )
            return (exact, -(item.get("turnover_usd") or 0.0), item["symbol"])

        results.sort(key=sort_key)
        return results[:limit]

    def get_option_chain(
        self,
        underlying: str = "BTC",
        expiry_bucket: Optional[str] = None,
        settlement_time: Optional[str] = None,
        force_refresh: bool = False,
        max_age: float = 10.0,
    ) -> Dict[str, Any]:
        """
        Build a live Delta Exchange India option chain for an underlying asset,
        grouped by live expiries (0 DTE, 1 DTE, 2 DTE, Weekly, Monthly) and strikes
        with live Bid / Ask / Mark / Combined Spread quotes and contract specifications.
        """
        from options_strategy import classify_expiry_bucket

        products = self.get_products()
        tickers = self.get_tickers(force_refresh=force_refresh, max_age=max_age)
        u_req = (underlying or "BTC").strip().upper()

        all_opt_products = [
            p for p in products if p.get("contract_type") in ("call_options", "put_options")
        ]
        avail_underlyings = sorted(
            {str(p.get("underlying_asset") or "").upper() for p in all_opt_products if p.get("underlying_asset")}
        )
        # Prioritize BTC, ETH first
        prio = {"BTC": 0, "ETH": 1, "XAUT": 2}
        avail_underlyings.sort(key=lambda x: (prio.get(x, 9), x))
        if u_req not in avail_underlyings and avail_underlyings:
            u_req = avail_underlyings[0]

        u_opts = [
            p for p in all_opt_products if str(p.get("underlying_asset") or "").upper() == u_req
        ]

        # Group by settlement_time
        exp_map: Dict[str, List[Dict[str, Any]]] = {}
        for p in u_opts:
            st = str(p.get("settlement_time") or "")
            if not st:
                continue
            exp_map.setdefault(st, []).append(p)

        expiries: List[Dict[str, Any]] = []
        for st, plist in exp_map.items():
            info = classify_expiry_bucket(st)
            info["contract_count"] = len(plist)
            expiries.append(info)
        expiries.sort(key=lambda e: e.get("expiry_ts", 0))

        # Determine selected expiry
        selected_exp: Optional[Dict[str, Any]] = None
        if settlement_time:
            selected_exp = next((e for e in expiries if e["settlement_time"] == settlement_time), None)
        if selected_exp is None and expiry_bucket:
            b = expiry_bucket.strip().lower()
            selected_exp = next((e for e in expiries if e["bucket"] == b), None)
            if selected_exp is None:
                selected_exp = next((e for e in expiries if b in (e.get("buckets") or [])), None)
        if selected_exp is None and expiries:
            selected_exp = expiries[0]

        # Resolve live spot price & perpetual future contract spec/quote for the same underlying
        fut_p = next(
            (p for p in products if p.get("symbol") == f"{u_req}USD" and p.get("contract_type") == "perpetual_futures"),
            None,
        )
        if fut_p is None:
            fut_p = next(
                (p for p in products if p.get("contract_type") == "perpetual_futures" and str(p.get("underlying_asset") or "").upper() == u_req),
                None,
            )
        perp_sym = fut_p["symbol"] if fut_p else f"{u_req}USD"
        perp_tk = tickers.get(perp_sym) or tickers.get(f"{u_req}USD") or {}
        spot_px = float(perp_tk.get("spot_price") or perp_tk.get("mark_price") or perp_tk.get("close") or 0.0)
        future_info: Optional[Dict[str, Any]] = None
        if fut_p:
            future_info = {
                "id": fut_p.get("id"),
                "symbol": fut_p["symbol"],
                "contract_type": fut_p.get("contract_type") or "perpetual_futures",
                "contract_value": float(fut_p.get("contract_value") or 0.001),
                "tick_size": float(fut_p.get("tick_size") or 0.5),
                "initial_margin": float(fut_p.get("initial_margin") or 0.5),
                "max_leverage": int(fut_p.get("max_leverage") or 200),
                "default_leverage": int(fut_p.get("default_leverage") or 100),
                "leverage_options": list(fut_p.get("leverage_options") or [1, 5, 10, 25, 50, 100, 200]),
                "taker_commission_rate": float(fut_p.get("taker_commission_rate") or 0.0005),
                "bid": float(perp_tk.get("best_bid") or 0.0),
                "ask": float(perp_tk.get("best_ask") or 0.0),
                "mark": float(perp_tk.get("mark_price") or perp_tk.get("close") or 0.0),
                "close": float(perp_tk.get("close") or 0.0),
                "spot_price": float(perp_tk.get("spot_price") or spot_px or 0.0),
                "funding_rate": perp_tk.get("funding_rate"),
                "oi": float(perp_tk.get("oi") or 0.0),
                "volume": float(perp_tk.get("volume") or 0.0),
            }

        strikes_map: Dict[float, Dict[str, Any]] = {}
        sample_spec: Optional[Dict[str, Any]] = None

        if selected_exp:
            sel_st = selected_exp["settlement_time"]
            for p in exp_map.get(sel_st, []):
                strike = p.get("strike_price")
                if strike is None or strike <= 0:
                    continue
                if sample_spec is None:
                    sample_spec = p
                tk = tickers.get(p["symbol"]) or {}
                if spot_px <= 0 and tk.get("spot_price"):
                    spot_px = float(tk["spot_price"])
                mark_px = float(tk.get("mark_price") or tk.get("close") or 0.0)
                bid_px = float(tk.get("best_bid") or 0.0)
                ask_px = float(tk.get("best_ask") or 0.0)
                leg_info = {
                    "id": p.get("id"),
                    "symbol": p["symbol"],
                    "strike": float(strike),
                    "contract_value": float(p.get("contract_value") or 0.001),
                    "tick_size": float(p.get("tick_size") or 0.1),
                    "bid": bid_px,
                    "ask": ask_px,
                    "bid_size": float(tk.get("bid_size") or 0.0),
                    "ask_size": float(tk.get("ask_size") or 0.0),
                    "mark": mark_px,
                    "close": float(tk.get("close") or 0.0),
                    "ltp_change_24h": tk.get("ltp_change_24h"),
                    "oi": float(tk.get("oi") or 0.0),
                    "oi_contracts": float(tk.get("oi_contracts") or 0.0),
                    "oi_value_usd": float(tk.get("oi_value_usd") or 0.0),
                    "oi_change_usd_6h": float(tk.get("oi_change_usd_6h") or 0.0),
                    "volume": float(tk.get("volume") or 0.0),
                    "turnover_usd": float(tk.get("turnover_usd") or 0.0),
                    "mark_iv": tk.get("mark_iv"),
                    "bid_iv": tk.get("bid_iv"),
                    "ask_iv": tk.get("ask_iv"),
                    "greeks": tk.get("greeks"),
                }
                row = strikes_map.setdefault(float(strike), {"strike": float(strike), "call": None, "put": None})
                if p["contract_type"] == "call_options":
                    row["call"] = leg_info
                else:
                    row["put"] = leg_info

        strikes_list: List[Dict[str, Any]] = []
        atm_strike: Optional[float] = None
        best_atm_dist = float("inf")

        for k in sorted(strikes_map.keys()):
            row = strikes_map[k]
            c = row["call"]
            p = row["put"]
            c_m = (c["mark"] if c else 0.0)
            p_m = (p["mark"] if p else 0.0)
            c_l = (c["close"] or c_m) if c else 0.0
            p_l = (p["close"] or p_m) if p else 0.0
            c_a = (c["ask"] or c_l or c_m) if c else 0.0
            p_a = (p["ask"] or p_l or p_m) if p else 0.0
            c_b = (c["bid"] or c_l or c_m) if c else 0.0
            p_b = (p["bid"] or p_l or p_m) if p else 0.0
            dist_pct = ((k - spot_px) / spot_px * 100.0) if spot_px > 0 else 0.0
            row["combined_mark"] = round(c_m + p_m, 4) if (c and p) else 0.0
            row["combined_ltp"] = round(c_l + p_l, 4) if (c and p) else 0.0
            row["combined_ask"] = round(c_a + p_a, 4) if (c and p) else 0.0
            row["combined_bid"] = round(c_b + p_b, 4) if (c and p) else 0.0
            row["distance_pct"] = round(dist_pct, 2)
            strikes_list.append(row)
            if c and p and spot_px > 0:
                d = abs(k - spot_px)
                if d < best_atm_dist:
                    best_atm_dist = d
                    atm_strike = k

        if atm_strike is None and strikes_list:
            atm_strike = strikes_list[len(strikes_list) // 2]["strike"]

        bucket_counts: Dict[str, int] = {"0dte": 0, "1dte": 0, "2dte": 0, "weekly": 0, "monthly": 0}
        for e in expiries:
            for b in e.get("buckets") or [e.get("bucket")]:
                if b in bucket_counts:
                    bucket_counts[b] += 1

        contract_spec = {
            "underlying": u_req,
            "contract_value": float((sample_spec or {}).get("contract_value") or _default_contract_value(f"C-{u_req}-0")),
            "tick_size": float((sample_spec or {}).get("tick_size") or 0.1),
            "initial_margin": float((sample_spec or {}).get("initial_margin") or 2.0),
            "max_leverage": int((sample_spec or {}).get("max_leverage") or 100),
            "default_leverage": int((sample_spec or {}).get("default_leverage") or 100),
            "leverage_options": list((sample_spec or {}).get("leverage_options") or [1, 2, 5, 10, 25, 50, 100]),
            "taker_commission_rate": float((sample_spec or {}).get("taker_commission_rate") or 0.0003),
            "settling_asset": (sample_spec or {}).get("settling_asset") or "USD",
            "settlement_time": (selected_exp or {}).get("settlement_time") or "",
            "expiry_label": (selected_exp or {}).get("label") or "",
            "expiry_bucket": (selected_exp or {}).get("bucket") or "",
            "dte_hours": (selected_exp or {}).get("dte_hours") or 0.0,
        }

        return {
            "success": True,
            "underlying": u_req,
            "underlyings": avail_underlyings,
            "spot_price": round(spot_px, 2),
            "expiries": expiries,
            "bucket_counts": bucket_counts,
            "selected_expiry": selected_exp,
            "atm_strike": atm_strike,
            "contract_spec": contract_spec,
            "strikes": strikes_list,
            "future": future_info,
        }

    def get_candles(
        self, symbol: str, resolution: str = "15m", limit: int = 500
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        res_sec = RESOLUTION_SECONDS.get(resolution, 900)
        bars = max(50, min(limit, 1500))
        end_ts = int(time.time())
        start_ts = end_ts - bars * res_sec

        resp = self.request(
            "GET",
            "/v2/history/candles",
            params={
                "symbol": symbol,
                "resolution": resolution,
                "start": start_ts,
                "end": end_ts,
            },
        )
        if not resp.get("success"):
            err = resp.get("error") or {}
            msg = err.get("message") or err.get("code") or "Failed to fetch candles from Delta Exchange"
            return [], str(msg)

        raw = resp.get("result") or []
        candles: List[Dict[str, Any]] = []
        for c in raw:
            try:
                candles.append(
                    {
                        "time": int(c["time"]),
                        "open": float(c["open"]),
                        "high": float(c["high"]),
                        "low": float(c["low"]),
                        "close": float(c["close"]),
                        "volume": float(c.get("volume") or 0.0),
                    }
                )
            except (KeyError, TypeError, ValueError):
                continue

        # Delta Exchange returns newest first -> sort oldest first for scanner loop
        candles.sort(key=lambda x: x["time"])
        return candles, None

    def resolve_product_id(self, symbol: str) -> Optional[int]:
        if not self._products_by_symbol:
            self.get_products()
        prod = self._products_by_symbol.get(symbol)
        if prod and prod.get("id"):
            return int(prod["id"])
        tk = self.get_ticker(symbol)
        if tk and tk.get("product_id"):
            return int(tk["product_id"])
        return None

    # ------------------------------------------------------------------
    # Authenticated Live Account & Bracket Orders
    # ------------------------------------------------------------------

    def get_balances(self) -> Dict[str, Any]:
        return self.request("GET", "/v2/wallet/balances", auth=True)

    def get_positions(self) -> Dict[str, Any]:
        return self.request("GET", "/v2/positions/margined", auth=True)

    def get_open_orders(self) -> Dict[str, Any]:
        return self.request("GET", "/v2/orders", params={"state": "open"}, auth=True)

    def get_order_leverage(self, product_id: int) -> Dict[str, Any]:
        return self.request("GET", f"/v2/products/{int(product_id)}/orders/leverage", auth=True)

    def set_order_leverage(self, product_id: int, leverage: int) -> Dict[str, Any]:
        return self.request(
            "POST",
            f"/v2/products/{int(product_id)}/orders/leverage",
            body={"leverage": str(int(leverage))},
            auth=True,
        )

    def place_order(self, order_req: Dict[str, Any]) -> Dict[str, Any]:
        symbol = str(order_req.get("symbol") or "").strip().upper()
        product_id = order_req.get("product_id") or self.resolve_product_id(symbol)
        if not product_id:
            return {"success": False, "error": {"code": "UNKNOWN_SYMBOL", "message": f"Could not resolve product_id for {symbol}"}}

        side = str(order_req.get("side", "buy")).lower()
        order_type = str(order_req.get("order_type", "limit_order")).lower()
        size = int(float(order_req.get("size", 1)))
        if size <= 0:
            return {"success": False, "error": {"code": "INVALID_SIZE", "message": "Order size must be >= 1 contract"}}

        meta = self.get_product_meta(symbol)
        tick = _safe_float(meta.get("tick_size")) or (0.5 if symbol.startswith("BTC") else 0.01)

        def _snap_str(val: Any) -> str:
            px = _safe_float(val)
            if px is None or px <= 0:
                return str(val)
            snapped = round(px / tick) * tick
            tk_s = f"{tick:.10f}".rstrip("0").rstrip(".")
            dec = len(tk_s.split(".")[1]) if "." in tk_s else 0
            return f"{snapped:.{dec}f}"

        payload: Dict[str, Any] = {
            "product_id": int(product_id),
            "product_symbol": symbol,
            "size": size,
            "side": side,
            "order_type": order_type,
        }
        if order_req.get("reduce_only"):
            payload["reduce_only"] = True
        if order_type == "limit_order":
            lp = order_req.get("limit_price")
            if lp is None or str(lp).strip() == "":
                return {"success": False, "error": {"code": "MISSING_LIMIT_PRICE", "message": "Limit price is required for limit_order"}}
            payload["limit_price"] = _snap_str(lp)
            payload["time_in_force"] = str(order_req.get("time_in_force") or "gtc")

        stop_loss = order_req.get("stop_loss")
        take_profit = order_req.get("take_profit")
        trigger_method = str(order_req.get("stop_trigger_method") or "mark_price")

        if (stop_loss is not None and str(stop_loss).strip() != "") or (
            take_profit is not None and str(take_profit).strip() != ""
        ):
            payload["stop_trigger_method"] = trigger_method

        if stop_loss is not None and str(stop_loss).strip() != "":
            payload["bracket_stop_loss_price"] = _snap_str(stop_loss)
            sl_limit = order_req.get("stop_loss_limit_price")
            if sl_limit is not None and str(sl_limit).strip() != "":
                payload["bracket_stop_loss_limit_price"] = _snap_str(sl_limit)

        if take_profit is not None and str(take_profit).strip() != "":
            payload["bracket_take_profit_price"] = _snap_str(take_profit)
            tp_limit = order_req.get("take_profit_limit_price")
            if tp_limit is not None and str(tp_limit).strip() != "":
                payload["bracket_take_profit_limit_price"] = _snap_str(tp_limit)

        return self.request("POST", "/v2/orders", body=payload, auth=True)

    def cancel_order(self, order_id: int, product_id: int) -> Dict[str, Any]:
        return self.request(
            "DELETE",
            "/v2/orders",
            body={"id": int(order_id), "product_id": int(product_id)},
            auth=True,
        )

    def edit_order(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Edit an open order or child SL/TP order via PUT /v2/orders."""
        return self.request("PUT", "/v2/orders", body=payload, auth=True)

    def place_position_bracket(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Attach bracket SL/TP to an existing open position via POST /v2/orders/bracket."""
        return self.request("POST", "/v2/orders/bracket", body=payload, auth=True)

    def edit_bracket_order(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Edit bracket SL/TP on an open pending parent order via PUT /v2/orders/bracket."""
        return self.request("PUT", "/v2/orders/bracket", body=payload, auth=True)

    def update_position_tpsl(
        self,
        symbol: str,
        product_id: Optional[int],
        take_profit: Optional[float] = None,
        stop_loss: Optional[float] = None,
        tp_order_id: Optional[int] = None,
        sl_order_id: Optional[int] = None,
        trigger_method: str = "mark_price",
    ) -> Dict[str, Any]:
        """
        Update TP and/or SL on a live open Delta Exchange India position:
          - If child order ID exists -> PUT /v2/orders with updated stop_price
          - Otherwise -> POST /v2/orders/bracket to attach bracket TP/SL to the open position
        """
        pid = product_id or self.resolve_product_id(symbol)
        if not pid:
            return {"success": False, "error": {"code": "UNKNOWN_SYMBOL", "message": f"Cannot resolve product_id for {symbol}"}}

        results: List[Dict[str, Any]] = []
        attach_body: Dict[str, Any] = {
            "product_id": int(pid),
            "product_symbol": symbol,
            "bracket_stop_trigger_method": trigger_method,
        }
        need_attach = False

        if take_profit is not None:
            if tp_order_id:
                r = self.edit_order(
                    {
                        "id": int(tp_order_id),
                        "product_id": int(pid),
                        "stop_price": str(take_profit),
                    }
                )
                results.append({"leg": "tp", "action": "edit_order", **r})
            else:
                attach_body["take_profit_order"] = {
                    "order_type": "market_order",
                    "stop_price": str(take_profit),
                }
                need_attach = True

        if stop_loss is not None:
            if sl_order_id:
                r = self.edit_order(
                    {
                        "id": int(sl_order_id),
                        "product_id": int(pid),
                        "stop_price": str(stop_loss),
                    }
                )
                results.append({"leg": "sl", "action": "edit_order", **r})
            else:
                attach_body["stop_loss_order"] = {
                    "order_type": "market_order",
                    "stop_price": str(stop_loss),
                }
                need_attach = True

        if need_attach:
            r = self.place_position_bracket(attach_body)
            results.append({"leg": "bracket", "action": "attach_bracket", **r})

        all_ok = bool(results) and all(item.get("success") for item in results)
        return {
            "success": all_ok,
            "mode": "LIVE",
            "results": results,
            "error": None if all_ok else (results[-1].get("error") if results else {"message": "No TP/SL provided"}),
        }

    def get_product_meta(self, symbol: str) -> Dict[str, Any]:
        if not self._products_by_symbol:
            self.get_products()
        found = self._products_by_symbol.get(symbol.upper())
        if found:
            return dict(found)
        return {
            "symbol": symbol.upper(),
            "contract_value": "0.001" if symbol.upper().startswith("BTC") else ("0.01" if symbol.upper().startswith("ETH") else "1"),
            "underlying_asset": symbol.upper().replace("USD", "").replace("USDT", "") or symbol.upper(),
            "quoting_asset": "USD",
            "tick_size": 0.5 if symbol.upper().startswith("BTC") else 0.01,
            "initial_margin": 5.0,
            "default_leverage": 20,
            "max_leverage": 20,
            "leverage_options": [1, 2, 5, 10, 20],
        }

    def get_enriched_live_state(self) -> Dict[str, Any]:
        """
        Fetch live India Production wallet balances, margined positions (enriched with
        Index Price, Mark Price, Notional, Est. Liq. Price + %, Margin, UPNL + ROE %,
        and linked TP/SL child orders), and decoupled open orders.
        """
        bal_resp = self.get_balances()
        pos_resp = self.get_positions()
        ord_resp = self.get_open_orders()

        products = self.get_products()
        tickers = self.get_tickers()
        prod_by_id = {p["id"]: p for p in products if p.get("id") is not None}

        open_orders_raw = ord_resp.get("result") or []
        # Map open reduce-only/bracket TP & SL child orders per product_id
        tpsl_by_pid: Dict[int, Dict[str, Any]] = {}
        decoupled_orders: List[Dict[str, Any]] = []

        for o in open_orders_raw:
            st = (o.get("state") or "open").lower()
            if st not in ("open", "pending"):
                continue
            unfilled = int(float(o.get("unfilled_size") if o.get("unfilled_size") is not None else (o.get("size") or 0)))
            if unfilled <= 0:
                continue
            pid = o.get("product_id")
            sym = o.get("product_symbol") or (prod_by_id.get(pid, {}).get("symbol") if pid else "")
            stype = (o.get("stop_order_type") or "").lower()
            stop_px = _safe_float(o.get("stop_price"))
            limit_px = _safe_float(o.get("limit_price"))
            is_bracket_child = bool(o.get("bracket_order")) or stype in ("take_profit_order", "stop_loss_order")

            if pid and is_bracket_child and stype == "take_profit_order":
                tpsl_by_pid.setdefault(int(pid), {})["take_profit"] = stop_px or limit_px
                tpsl_by_pid[int(pid)]["tp_order_id"] = o.get("id")
            elif pid and is_bracket_child and stype == "stop_loss_order":
                tpsl_by_pid.setdefault(int(pid), {})["stop_loss"] = stop_px or limit_px
                tpsl_by_pid[int(pid)]["sl_order_id"] = o.get("id")

            decoupled_orders.append(
                {
                    "id": o.get("id"),
                    "product_id": pid,
                    "symbol": sym,
                    "side": (o.get("side") or "").lower(),
                    "order_type": o.get("order_type") or "",
                    "stop_order_type": o.get("stop_order_type") or "",
                    "size": int(float(o.get("size") or 0)),
                    "unfilled_size": int(float(o.get("unfilled_size") or o.get("size") or 0)),
                    "limit_price": limit_px,
                    "stop_price": stop_px,
                    "stop_loss": _safe_float(o.get("bracket_stop_loss_price")),
                    "take_profit": _safe_float(o.get("bracket_take_profit_price")),
                    "trigger_method": o.get("stop_trigger_method") or "mark_price",
                    "reduce_only": bool(o.get("reduce_only")),
                    "bracket_order": bool(o.get("bracket_order")),
                    "state": o.get("state") or "open",
                    "created_at": o.get("created_at") or "",
                    "mode": "LIVE",
                }
            )

        enriched_positions: List[Dict[str, Any]] = []
        total_upnl = 0.0
        for p in pos_resp.get("result") or []:
            raw_size = float(p.get("size") or 0)
            if raw_size == 0:
                continue
            pid = int(p.get("product_id") or 0)
            sym = p.get("product_symbol") or (prod_by_id.get(pid, {}).get("symbol") if pid else "")
            meta = prod_by_id.get(pid) or self.get_product_meta(sym)
            tk = tickers.get(sym) or {}

            cv = _safe_float(meta.get("contract_value")) or 1.0
            underlying = meta.get("underlying_asset") or sym.replace("USD", "")
            side = "buy" if raw_size > 0 else "sell"
            signed_underlying = raw_size * cv

            entry_px = _safe_float(p.get("entry_price")) or 0.0
            mark_px = _safe_float(p.get("mark_price")) or tk.get("mark_price") or tk.get("close") or entry_px
            index_px = tk.get("spot_price") or _safe_float(p.get("spot_price")) or mark_px
            liq_px = _safe_float(p.get("liquidation_price"))
            margin_usd = _safe_float(p.get("margin")) or 0.0
            notional_usd = abs(signed_underlying) * mark_px

            # Use exchange unrealized_pnl if supplied, else compute from mark vs entry
            upnl = _safe_float(p.get("unrealized_pnl"))
            if upnl is None:
                upnl = (mark_px - entry_px) * signed_underlying
            total_upnl += upnl
            roe_pct = (upnl / margin_usd * 100.0) if margin_usd > 0 else 0.0
            liq_dist_pct = (abs(liq_px - mark_px) / mark_px * 100.0) if (liq_px and mark_px > 0) else None

            linked = tpsl_by_pid.get(pid) or {}
            enriched_positions.append(
                {
                    "id": pid or sym,
                    "product_id": pid,
                    "symbol": sym,
                    "side": side,
                    "contracts": int(abs(raw_size)),
                    "signed_contracts": int(raw_size),
                    "contract_value": cv,
                    "underlying_asset": underlying,
                    "size_underlying": round(signed_underlying, 6),
                    "size_display": _fmt_underlying_size(signed_underlying, underlying),
                    "notional_usd": round(notional_usd, 2),
                    "entry_price": entry_px,
                    "take_profit": linked.get("take_profit"),
                    "tp_order_id": linked.get("tp_order_id"),
                    "stop_loss": linked.get("stop_loss"),
                    "sl_order_id": linked.get("sl_order_id"),
                    "index_price": index_px,
                    "mark_price": mark_px,
                    "liquidation_price": liq_px,
                    "liq_distance_pct": round(liq_dist_pct, 2) if liq_dist_pct is not None else None,
                    "margin_usd": round(margin_usd, 2),
                    "unrealized_pnl_usd": round(upnl, 2),
                    "roe_pct": round(roe_pct, 2),
                    "mode": "LIVE",
                }
            )

        # Normalize wallet balances (prioritize USD / USDT derivatives margin wallet over INR)
        raw_wallets = bal_resp.get("result") or []
        wallets = []
        asset_priority = {"USD": 0, "USDT": 1, "INR": 2}
        primary = None
        primary_rank = 99
        sum_pos_margins = sum(float(p.get("margin_usd") or 0.0) for p in enriched_positions)

        for w in raw_wallets:
            bal = _safe_float(w.get("balance")) or 0.0
            avail = _safe_float(w.get("available_balance")) or 0.0
            pos_m = (
                _safe_float(w.get("position_margin"))
                or _safe_float(w.get("cross_position_margin"))
                or 0.0
            )
            ord_m = (
                _safe_float(w.get("order_margin"))
                or _safe_float(w.get("cross_order_margin"))
                or 0.0
            )
            blocked_m = (
                _safe_float(w.get("blocked_margin"))
                or _safe_float(w.get("portfolio_margin"))
                or 0.0
            )
            asset = (w.get("asset_symbol") or "USD").upper()
            # On Delta Exchange India unified/cross wallets, position_margin & order_margin
            # may report 0 while locked funds appear in blocked_margin or (balance - available_balance).
            derived_used = max(0.0, bal - avail)
            asset_pos_m = sum_pos_margins if asset in ("USD", "USDT") else 0.0
            used_m = max(pos_m + ord_m, blocked_m, asset_pos_m, derived_used)
            eff_pos_m = max(pos_m, asset_pos_m)
            eff_ord_m = max(ord_m, max(0.0, used_m - eff_pos_m))

            item = {
                "asset_symbol": asset,
                "balance": round(bal, 4),
                "available_balance": round(avail, 4),
                "position_margin": round(eff_pos_m, 4),
                "order_margin": round(eff_ord_m, 4),
                "used_margin": round(used_m, 4),
                "unrealized_pnl": round(total_upnl, 2),
            }
            wallets.append(item)
            rank = asset_priority.get(asset, 50)
            if rank < primary_rank or (rank == primary_rank and (primary is None or bal > primary["balance"])):
                primary = item
                primary_rank = rank

        if primary is None and wallets:
            primary = wallets[0]

        errors = [
            r.get("error")
            for r in (bal_resp, pos_resp, ord_resp)
            if not r.get("success") and r.get("error")
        ]

        return {
            "success": bool(bal_resp.get("success") or pos_resp.get("success") or ord_resp.get("success")),
            "balance_ok": bool(bal_resp.get("success") and len(raw_wallets) > 0),
            "mode": "LIVE",
            "balance_summary": primary or {
                "asset_symbol": "USD",
                "balance": 0.0,
                "available_balance": 0.0,
                "position_margin": 0.0,
                "order_margin": 0.0,
                "used_margin": 0.0,
                "unrealized_pnl": round(total_upnl, 2),
            },
            "wallets": wallets,
            "positions": enriched_positions,
            "open_orders": decoupled_orders,
            "errors": errors,
        }


# ---------------------------------------------------------------------------
# Built-in Safe Paper Trading Engine (evaluates live India Prod ticks)
# ---------------------------------------------------------------------------

def _default_contract_value(sym: str) -> float:
    s = sym.upper()
    if s.startswith("BTC") or "-BTC-" in s:
        return 0.001
    if s.startswith("ETH") or "-ETH-" in s:
        return 0.01
    if s.startswith("XAUT") or "-XAUT-" in s:
        return 0.01
    return 1.0


def _is_option_symbol(sym: str) -> bool:
    s = sym.upper()
    return s.startswith("C-") or s.startswith("P-")


class PaperTradingBroker:
    def __init__(self, initial_balance_usd: float = 100000.0):
        self._lock = threading.Lock()
        self.balance_usd = initial_balance_usd
        self.realized_pnl = 0.0
        self._next_id = 1001
        self.open_orders: List[Dict[str, Any]] = []
        self.positions: List[Dict[str, Any]] = []
        self.history: List[Dict[str, Any]] = []

    def place_order(self, order_req: Dict[str, Any], market_price: Optional[float]) -> Dict[str, Any]:
        with self._lock:
            oid = self._next_id
            self._next_id += 1
            symbol = str(order_req.get("symbol", "BTCUSD")).upper()
            side = str(order_req.get("side", "buy")).lower()
            order_type = str(order_req.get("order_type", "limit_order")).lower()
            size = int(float(order_req.get("size", 1)))
            limit_price = _safe_float(order_req.get("limit_price"))
            sl = _safe_float(order_req.get("stop_loss"))
            tp = _safe_float(order_req.get("take_profit"))
            tp2 = _safe_float(order_req.get("take_profit_2"))
            leverage = max(1.0, min(200.0, _safe_float(order_req.get("leverage")) or (1.0 if _is_option_symbol(symbol) else 20.0)))
            cv_override = _safe_float(order_req.get("contract_value"))
            reduce_only = bool(order_req.get("reduce_only", False))
            pattern_ref = order_req.get("pattern_ref") or ""
            now_ms = int(time.time() * 1000)

            fill_price = market_price if order_type == "market_order" else limit_price
            if fill_price is None or fill_price <= 0:
                return {"success": False, "error": {"code": "NO_PRICE", "message": "Unable to determine execution price"}}

            # Immediate fill for market orders or marketable limit orders
            should_fill = (
                order_type == "market_order"
                or (market_price is not None and side == "buy" and fill_price >= market_price)
                or (market_price is not None and side == "sell" and fill_price <= market_price)
            )

            if should_fill:
                exec_px = market_price if (order_type == "market_order" and market_price) else fill_price
                if reduce_only:
                    # Net/close matching opposite-side open positions FIFO
                    opp_side = "sell" if side == "buy" else "buy"
                    rem = size
                    closed_qty = 0
                    total_realized = 0.0
                    new_positions: List[Dict[str, Any]] = []
                    for pos in reversed(self.positions):
                        if rem > 0 and pos["symbol"] == symbol and pos["side"] == opp_side:
                            p_sz = int(pos["size"])
                            take = min(rem, p_sz)
                            cv = float(pos.get("contract_value") or cv_override or _default_contract_value(symbol))
                            entry = float(pos["entry_price"])
                            pnl_usd = (exec_px - entry) * take * cv * (1.0 if opp_side == "buy" else -1.0)
                            pnl_pct = ((exec_px / entry) - 1.0) * 100.0 if opp_side == "buy" else ((entry / exec_px) - 1.0) * 100.0
                            self.realized_pnl += pnl_usd
                            self.balance_usd += pnl_usd
                            total_realized += pnl_usd
                            closed_qty += take
                            rem -= take
                            self.history.insert(
                                0,
                                {
                                    **pos,
                                    "size": take,
                                    "exit_price": exec_px,
                                    "closed_at": now_ms,
                                    "close_reason": pattern_ref or "STRATEGY_EXIT",
                                    "pnl_pct": round(pnl_pct, 2),
                                    "pnl_usd": round(pnl_usd, 2),
                                    "status": "CLOSED",
                                },
                            )
                            if p_sz > take:
                                pos_copy = dict(pos)
                                pos_copy["size"] = p_sz - take
                                new_positions.append(pos_copy)
                        else:
                            new_positions.append(pos)
                    new_positions.reverse()
                    self.positions = new_positions
                    return {
                        "success": True,
                        "mode": "PAPER",
                        "status": "FILLED",
                        "result": {
                            "id": oid,
                            "symbol": symbol,
                            "side": side,
                            "size": closed_qty,
                            "fill_price": exec_px,
                            "realized_pnl_usd": round(total_realized, 4),
                            "reduce_only": True,
                        },
                    }

                pos = {
                    "id": oid,
                    "symbol": symbol,
                    "side": side,
                    "size": size,
                    "leverage": leverage,
                    "contract_value": cv_override or _default_contract_value(symbol),
                    "entry_price": exec_px,
                    "fill_price": exec_px,
                    "stop_loss": sl,
                    "take_profit": tp,
                    "take_profit_2": tp2,
                    "pattern_ref": pattern_ref,
                    "opened_at": now_ms,
                    "mode": "PAPER",
                    "status": "OPEN",
                }
                self.positions.insert(0, pos)
                return {"success": True, "mode": "PAPER", "status": "FILLED", "result": pos}

            order = {
                "id": oid,
                "symbol": symbol,
                "side": side,
                "order_type": order_type,
                "size": size,
                "leverage": leverage,
                "limit_price": fill_price,
                "stop_loss": sl,
                "take_profit": tp,
                "take_profit_2": tp2,
                "pattern_ref": pattern_ref,
                "created_at": now_ms,
                "mode": "PAPER",
                "state": "open",
            }
            self.open_orders.insert(0, order)
            return {"success": True, "mode": "PAPER", "status": "OPEN", "result": order}

    def mark_to_market(self, symbol: str, price: float) -> None:
        """Evaluate paper open orders & SL/TP brackets against live Delta India ticks."""
        if not price or price <= 0:
            return
        sym = symbol.upper()
        now_ms = int(time.time() * 1000)
        with self._lock:
            # 1. Check resting limit orders
            remaining_orders = []
            for o in self.open_orders:
                if o["symbol"] != sym:
                    remaining_orders.append(o)
                    continue
                filled = (o["side"] == "buy" and price <= o["limit_price"]) or (
                    o["side"] == "sell" and price >= o["limit_price"]
                )
                if filled:
                    self.positions.insert(
                        0,
                        {
                            "id": o["id"],
                            "symbol": o["symbol"],
                            "side": o["side"],
                            "size": o["size"],
                            "leverage": o.get("leverage", 20.0),
                            "entry_price": o["limit_price"],
                            "stop_loss": o["stop_loss"],
                            "take_profit": o["take_profit"],
                            "take_profit_2": o["take_profit_2"],
                            "pattern_ref": o["pattern_ref"],
                            "opened_at": now_ms,
                            "mode": "PAPER",
                            "status": "OPEN",
                        },
                    )
                else:
                    remaining_orders.append(o)
            self.open_orders = remaining_orders

            # 2. Check active positions SL / TP
            remaining_pos = []
            for pos in self.positions:
                if pos["symbol"] != sym:
                    remaining_pos.append(pos)
                    continue
                entry = pos["entry_price"]
                sl = pos.get("stop_loss")
                tp = pos.get("take_profit")
                hit_reason = None
                exit_px = price
                if pos["side"] == "buy":
                    if sl is not None and price <= sl:
                        hit_reason = "STOP_LOSS"
                        exit_px = sl
                    elif tp is not None and price >= tp:
                        hit_reason = "TAKE_PROFIT"
                        exit_px = tp
                else:
                    if sl is not None and price >= sl:
                        hit_reason = "STOP_LOSS"
                        exit_px = sl
                    elif tp is not None and price <= tp:
                        hit_reason = "TAKE_PROFIT"
                        exit_px = tp

                if hit_reason:
                    cv = _default_contract_value(pos["symbol"])
                    pnl_pct = ((exit_px / entry) - 1.0) * 100.0 if pos["side"] == "buy" else ((entry / exit_px) - 1.0) * 100.0
                    pnl_usd = (exit_px - entry) * pos["size"] * cv * (1.0 if pos["side"] == "buy" else -1.0)
                    self.realized_pnl += pnl_usd
                    self.balance_usd += pnl_usd
                    self.history.insert(
                        0,
                        {
                            **pos,
                            "exit_price": exit_px,
                            "closed_at": now_ms,
                            "close_reason": hit_reason,
                            "pnl_pct": round(pnl_pct, 2),
                            "pnl_usd": round(pnl_usd, 2),
                            "status": "CLOSED",
                        },
                    )
                else:
                    remaining_pos.append(pos)
            self.positions = remaining_pos

    def cancel_order(self, order_id: int) -> Dict[str, Any]:
        with self._lock:
            before = len(self.open_orders)
            self.open_orders = [o for o in self.open_orders if o["id"] != int(order_id)]
            if len(self.open_orders) < before:
                return {"success": True, "mode": "PAPER", "cancelled_id": int(order_id)}
            return {"success": False, "error": {"code": "NOT_FOUND", "message": f"Paper order {order_id} not found"}}

    def close_position(self, pos_id: int, market_price: float) -> Dict[str, Any]:
        with self._lock:
            for idx, pos in enumerate(self.positions):
                if pos["id"] == int(pos_id):
                    entry = pos["entry_price"]
                    cv = _default_contract_value(pos["symbol"])
                    pnl_pct = ((market_price / entry) - 1.0) * 100.0 if pos["side"] == "buy" else ((entry / market_price) - 1.0) * 100.0
                    pnl_usd = (market_price - entry) * pos["size"] * cv * (1.0 if pos["side"] == "buy" else -1.0)
                    self.realized_pnl += pnl_usd
                    self.balance_usd += pnl_usd
                    closed = {
                        **pos,
                        "exit_price": market_price,
                        "closed_at": int(time.time() * 1000),
                        "close_reason": "MANUAL_CLOSE",
                        "pnl_pct": round(pnl_pct, 2),
                        "pnl_usd": round(pnl_usd, 2),
                        "status": "CLOSED",
                    }
                    self.history.insert(0, closed)
                    self.positions.pop(idx)
                    return {"success": True, "mode": "PAPER", "result": closed}
            return {"success": False, "error": {"code": "NOT_FOUND", "message": f"Paper position {pos_id} not found"}}

    def update_position_tpsl(
        self,
        pos_id: int,
        take_profit: Optional[float] = None,
        stop_loss: Optional[float] = None,
        clear_tp: bool = False,
        clear_sl: bool = False,
    ) -> Dict[str, Any]:
        with self._lock:
            for pos in self.positions:
                if int(pos["id"]) == int(pos_id):
                    if clear_tp:
                        pos["take_profit"] = None
                    elif take_profit is not None:
                        pos["take_profit"] = float(take_profit)
                    if clear_sl:
                        pos["stop_loss"] = None
                    elif stop_loss is not None:
                        pos["stop_loss"] = float(stop_loss)
                    return {"success": True, "mode": "PAPER", "result": dict(pos)}
            return {"success": False, "error": {"code": "NOT_FOUND", "message": f"Paper position {pos_id} not found"}}

    def modify_order(
        self,
        order_id: int,
        limit_price: Optional[float] = None,
        take_profit: Optional[float] = None,
        stop_loss: Optional[float] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            for o in self.open_orders:
                if int(o["id"]) == int(order_id):
                    if limit_price is not None:
                        o["limit_price"] = float(limit_price)
                    if take_profit is not None:
                        o["take_profit"] = float(take_profit)
                    if stop_loss is not None:
                        o["stop_loss"] = float(stop_loss)
                    return {"success": True, "mode": "PAPER", "result": dict(o)}
            return {"success": False, "error": {"code": "NOT_FOUND", "message": f"Paper order {order_id} not found"}}

    def snapshot(
        self,
        prices: Optional[Dict[str, float]] = None,
        tickers: Optional[Dict[str, Dict[str, Any]]] = None,
        product_lookup=None,
    ) -> Dict[str, Any]:
        px_map = prices or {}
        tk_map = tickers or {}
        with self._lock:
            enriched_pos = []
            unrealized_total = 0.0
            position_margin_total = 0.0
            order_margin_total = 0.0
            default_leverage = 20.0

            for pos in self.positions:
                sym = pos["symbol"]
                tk = tk_map.get(sym) or {}
                meta = product_lookup(sym) if product_lookup else {}
                cv = _safe_float(pos.get("contract_value")) or _safe_float(meta.get("contract_value")) or _default_contract_value(sym)
                underlying = meta.get("underlying_asset") or sym.replace("USD", "").replace("USDT", "") or sym

                entry = float(pos["entry_price"])
                mark = tk.get("mark_price") or px_map.get(sym) or entry
                index_px = tk.get("spot_price") or mark
                contracts = int(abs(pos["size"]))
                lev = max(1.0, float(pos.get("leverage") or (1.0 if _is_option_symbol(sym) else default_leverage)))
                sign = 1.0 if pos["side"] == "buy" else -1.0
                signed_underlying = sign * contracts * cv
                notional_usd = abs(signed_underlying) * mark
                if _is_option_symbol(sym) and pos["side"] == "buy":
                    # Long option pays full entry premium upfront
                    margin_usd = max(abs(signed_underlying) * entry, 0.01)
                else:
                    margin_usd = max(notional_usd / lev, 0.01)
                position_margin_total += margin_usd

                upnl_usd = (mark - entry) * signed_underlying
                unrealized_total += upnl_usd
                roe_pct = (upnl_usd / margin_usd * 100.0) if margin_usd > 0 else 0.0

                # Realistic isolated est. liquidation price (~95% of initial margin loss)
                liq_px = entry * (1.0 - (0.95 / lev)) if pos["side"] == "buy" else entry * (1.0 + (0.95 / lev))
                liq_dist_pct = abs(liq_px - mark) / mark * 100.0 if mark > 0 else 0.0

                enriched_pos.append(
                    {
                        **pos,
                        "product_id": meta.get("id") or pos["id"],
                        "contracts": contracts,
                        "signed_contracts": int(sign * contracts),
                        "contract_value": cv,
                        "underlying_asset": underlying,
                        "size_underlying": round(signed_underlying, 6),
                        "size_display": f"{signed_underlying:+.4g} {underlying}",
                        "notional_usd": round(notional_usd, 2),
                        "index_price": index_px,
                        "mark_price": mark,
                        "liquidation_price": round(liq_px, 2 if liq_px >= 10 else 4),
                        "liq_distance_pct": round(liq_dist_pct, 2),
                        "margin_usd": round(margin_usd, 2),
                        "unrealized_pnl_usd": round(upnl_usd, 2),
                        "roe_pct": round(roe_pct, 2),
                    }
                )

            for o in self.open_orders:
                sym = o["symbol"]
                meta = product_lookup(sym) if product_lookup else {}
                cv = _safe_float(meta.get("contract_value")) or (
                    0.001 if sym.startswith("BTC") else (0.01 if sym.startswith("ETH") else 1.0)
                )
                lev = max(1.0, float(o.get("leverage") or default_leverage))
                order_margin_total += (abs(o["size"]) * cv * float(o.get("limit_price") or 0)) / lev

            used_total = position_margin_total + order_margin_total
            avail = max(0.0, self.balance_usd - used_total)
            balance_summary = {
                "asset_symbol": "USD",
                "balance": round(self.balance_usd, 2),
                "available_balance": round(avail, 2),
                "position_margin": round(position_margin_total, 2),
                "order_margin": round(order_margin_total, 2),
                "used_margin": round(used_total, 2),
                "unrealized_pnl": round(unrealized_total, 2),
            }
            return {
                "mode": "PAPER",
                "balance_summary": balance_summary,
                "balance_usd": round(self.balance_usd, 2),
                "realized_pnl_usd": round(self.realized_pnl, 2),
                "unrealized_pnl_usd": round(unrealized_total, 2),
                "positions": enriched_pos,
                "open_orders": list(self.open_orders),
                "history": self.history[:50],
            }


def _extract_leverage_info(p: Dict[str, Any]) -> Tuple[int, int, List[int], Optional[float]]:
    """
    Extract dynamic per-product leverage rules directly from Delta Exchange /v2/products:
      - ui_config.leverage_slider_values (exact slider ticks if provided by Delta)
      - initial_margin (% string, e.g. '0.5' -> 200x, '1.0' -> 100x, '2.0' -> 50x)
      - default_leverage (string, e.g. '10', '20', '100', '200')
    Returns (max_leverage, default_leverage, leverage_options, initial_margin_pct).
    """
    ui_cfg = p.get("ui_config") or {}
    slider_raw = ui_cfg.get("leverage_slider_values") or p.get("leverage_slider_values")
    slider_vals: List[int] = []
    if isinstance(slider_raw, list):
        for v in slider_raw:
            fv = _safe_float(v)
            if fv and fv >= 1:
                slider_vals.append(int(round(fv)))
        slider_vals = sorted(set(slider_vals))

    im_pct = _safe_float(p.get("initial_margin"))
    def_lev_f = _safe_float(p.get("default_leverage"))
    def_lev = int(round(def_lev_f)) if (def_lev_f and def_lev_f >= 1) else 10

    im_max: Optional[int] = None
    if im_pct and im_pct > 0:
        # Delta Exchange returns initial_margin as percentage (e.g., 0.5 => 0.5% => 200x, 1.0 => 100x).
        # Guard in case a product ever returns fraction (e.g., 0.005) instead of percentage.
        if im_pct < 0.1 and def_lev <= 500:
            calc = 1.0 / im_pct
        else:
            calc = 100.0 / im_pct
        if 1 <= calc <= 500:
            im_max = int(round(calc))

    if slider_vals:
        max_lev = max(slider_vals)
        if im_max and im_max > max_lev and im_max <= 500:
            max_lev = im_max
            slider_vals = sorted(set(slider_vals + [max_lev]))
        opts = slider_vals
    else:
        candidates = [v for v in (im_max, def_lev) if v and v >= 1]
        max_lev = max(candidates) if candidates else 20
        base_tiers = [1, 2, 3, 5, 10, 15, 20, 25, 30, 50, 75, 100, 125, 150, 200]
        opts = [x for x in base_tiers if x <= max_lev]
        if max_lev not in opts:
            opts.append(max_lev)
        opts = sorted(set(opts))

    def_lev = min(max_lev, max(1, def_lev))
    return max_lev, def_lev, opts, im_pct


def _fmt_underlying_size(val: float, asset: str) -> str:
    sign = "+" if val >= 0 else "-"
    a = abs(val)
    if a >= 100:
        num = f"{a:,.2f}".rstrip("0").rstrip(".")
    elif a >= 1:
        num = f"{a:.4f}".rstrip("0").rstrip(".")
    else:
        num = f"{a:.6f}".rstrip("0").rstrip(".")
    return f"{sign}{num} {asset}"


def _safe_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None
