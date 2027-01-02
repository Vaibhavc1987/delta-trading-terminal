#!/usr/bin/env python3
"""
Delta Exchange India Production — Bloomberg-Style Trading Terminal Server (SFC 3 Base & N-Bar Breakout).
Zero external dependencies (Python 3.9+ standard library).

Run:
    python3 server.py --port 8765
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import mimetypes
import os
import subprocess
import sys
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from delta_client import (
    INDIA_PROD_REST,
    INDIA_PROD_WS,
    RESOLUTION_SECONDS,
    DeltaExchangeClient,
    PaperTradingBroker,
)
from breakout_engine import BreakoutConfig, RangeBreakoutScanner
from mcp_bridge import DEFAULT_REMOTE_MCP_URL, DeltaMCPBridge
from options_strategy import OptionsSpreadStrategyManager
from options_analytics import build_options_dashboard
from pure_algos import PureAlgosManager
from sfc_engine import Sfc3BaseScanner, SfcConfig


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


def _load_dotenv() -> None:
    env_path = BASE_DIR / ".env"
    if not env_path.is_file():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except Exception:
        pass


_load_dotenv()


def snap_price_to_tick(price: Optional[float], tick_size: float) -> Optional[float]:
    """Snap a price to the exact exchange tick_size without floating-point artifacts."""
    if price is None:
        return None
    try:
        px = float(price)
        tk = float(tick_size or 0.01)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(px) or px <= 0:
        return None
    if not math.isfinite(tk) or tk <= 0:
        return round(px, 6)
    steps = round(px / tk)
    snapped = steps * tk
    # Determine clean decimal places from tick_size string
    tk_str = f"{tk:.10f}".rstrip("0").rstrip(".")
    decimals = len(tk_str.split(".")[1]) if "." in tk_str else 0
    return round(snapped, decimals)


def compute_algo_contract_size(
    available_balance: float,
    fund_pct: float,
    leverage: float,
    price: float,
    contract_value: float,
) -> Dict[str, Any]:
    """
    Compute exact integer contract size from % of available funds.
    margin_per_contract = (price * contract_value) / leverage
    contracts = floor((available_balance * fund_pct / 100) / margin_per_contract)
    """
    avail = max(0.0, float(available_balance or 0.0))
    pct = max(0.5, min(100.0, float(fund_pct or 10.0)))
    lev = max(1.0, float(leverage or 1.0))
    px = max(0.0, float(price or 0.0))
    cv = max(1e-9, float(contract_value or 1.0))

    usable_margin = avail * (pct / 100.0)
    notional_per_contract = px * cv
    margin_per_contract = (notional_per_contract / lev) if notional_per_contract > 0 else 0.0
    contracts = int(math.floor(usable_margin / margin_per_contract)) if margin_per_contract > 0 else 0
    est_margin = contracts * margin_per_contract
    est_notional = contracts * notional_per_contract

    return {
        "contracts": contracts,
        "usable_margin": round(usable_margin, 4),
        "margin_per_contract": round(margin_per_contract, 6),
        "est_margin": round(est_margin, 4),
        "est_notional": round(est_notional, 2),
        "fund_pct": pct,
        "leverage": lev,
    }


class AppState:
    def __init__(self) -> None:
        api_key = os.environ.get("DELTA_API_KEY", "")
        api_secret = os.environ.get("DELTA_API_SECRET", "")
        self.delta = DeltaExchangeClient(
            base_url=INDIA_PROD_REST,
            api_key=api_key,
            api_secret=api_secret,
        )
        self.mcp = DeltaMCPBridge(
            transport="http",
            remote_url=os.environ.get("DELTA_MCP_URL", DEFAULT_REMOTE_MCP_URL),
            environment="india_prod",
        )
        if api_key or api_secret:
            self.mcp.configure(api_key=api_key, api_secret=api_secret)
        self.paper = PaperTradingBroker(initial_balance_usd=100000.0)
        self.last_prices: Dict[str, float] = {}
        self.algo_lock = threading.RLock()
        self.algo_executed_signals: Dict[str, Dict[str, Any]] = {}
        self.algo_log: List[Dict[str, Any]] = []
        self.algo_baseline_keys: Dict[str, set] = {}
        self.algo_last_tick_ts: int = 0
        self.algo_last_summary: str = "IDLE"
        self._algo_thread_started: bool = False
        self._options_thread_started: bool = False
        self._pure_algos_thread_started: bool = False
        self._last_live_avail_balance: Optional[float] = None
        self._guards_lock = threading.RLock()
        self._guards_file: str = str(BASE_DIR / "terminal_guards.json")
        self.cross_strategy_lock: str = "lock"  # "lock" | "allow_both"
        self._load_guards_locked()
        self.options_strategy = OptionsSpreadStrategyManager(
            get_quote_fn=self._opt_get_quote,
            get_available_balance_fn=self._opt_get_available_balance,
            place_market_order_fn=self._opt_place_market_order,
            get_spot_price_fn=self._opt_get_spot_price,
            get_leg_open_size_fn=self._opt_get_leg_open_size,
            resolve_fresh_legs_fn=self._opt_resolve_fresh_legs,
            set_leverage_fn=self._opt_set_leverage,
            check_cross_lock_fn=self._opt_check_cross_lock,
            state_file=str(BASE_DIR / "options_strategy_state.json"),
        )
        self.pure_algos = PureAlgosManager(
            get_quote_fn=self._opt_get_quote,
            get_available_balance_fn=self._opt_get_available_balance,
            place_market_order_fn=self._pa_place_market_order,
            get_spot_price_fn=self._opt_get_spot_price,
            set_leverage_fn=self._opt_set_leverage,
            get_weekly_chain_fn=self._pa_get_weekly_chain,
            get_btc_1h_candles_fn=self._pa_get_btc_1h_candles,
            check_cross_lock_fn=self._pa_check_cross_lock,
            state_file=str(BASE_DIR / "pure_algos_state.json"),
        )
        self.algo_config: Dict[str, Any] = {
            "enabled": False,
            "mode": "paper",
            "bridge_mode": "auto",
            "fund_pct": 10.0,
            "model": "sfc3",
            "model_scope": "active",
            "sfc_trigger": "c4_open",
            "order_type": "market_order",
            "target_slot": "t1",
            "dir_filter": "both",
            "max_positions": 3,
            "one_per_symbol": True,
            "leverage": 20,
            "stop_trigger_method": "mark_price",
            "sfc_config": {},
            "breakout_config": {},
            "armed_charts": [],
        }

    def _load_guards_locked(self) -> None:
        if not self._guards_file:
            return
        try:
            p = Path(self._guards_file)
            if p.exists():
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    mode = str(raw.get("cross_strategy_lock") or "lock").strip().lower()
                    self.cross_strategy_lock = "allow_both" if mode in ("allow_both", "both", "off", "disabled") else "lock"
        except Exception:
            self.cross_strategy_lock = "lock"

    def _save_guards_locked(self) -> None:
        if not self._guards_file:
            return
        try:
            p = Path(self._guards_file)
            tmp = p.with_suffix(".tmp")
            payload = {"cross_strategy_lock": self.cross_strategy_lock, "updated_ts": int(time.time())}
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp, p)
        except Exception:
            pass

    def get_cross_strategy_lock(self) -> str:
        with self._guards_lock:
            return self.cross_strategy_lock

    def set_cross_strategy_lock(self, mode: str) -> Dict[str, Any]:
        norm = str(mode or "lock").strip().lower()
        target = "allow_both" if norm in ("allow_both", "both", "off", "disabled") else "lock"
        with self._guards_lock:
            self.cross_strategy_lock = target
            self._save_guards_locked()
        with self.algo_lock:
            self.record_algo_event(
                {
                    "mode": str(self.algo_config.get("mode") or "paper").upper(),
                    "symbol": "GLOBAL",
                    "resolution": "--",
                    "model": "GUARD",
                    "pattern": "CROSS-STRATEGY LOCK",
                    "side": "--",
                    "size": 0,
                    "fund_pct": float(self.algo_config.get("fund_pct") or 10.0),
                    "entry": None,
                    "stop_loss": None,
                    "take_profit": None,
                    "status": "ARMED" if target == "lock" else "DISARMED",
                    "reason": target.upper(),
                    "message": (
                        "Cross-Strategy Symbol Lock enabled: F3 ALGO and F4 FnO will block/prompt on same-symbol conflicts."
                        if target == "lock"
                        else "Cross-Strategy Symbol Lock set to ALLOW BOTH: F3 ALGO and F4 FnO may trade the same symbol independently."
                    ),
                }
            )
        return {"success": True, "mode": target, "cross_strategy_lock": target}

    def _f4_occupied_info(self) -> Dict[str, Any]:
        with self.options_strategy._lock:
            cfg = self.options_strategy.config
            running = bool(self.options_strategy.running)
            tranches_cnt = len(self.options_strategy.tranches)
            status = str(self.options_strategy.status or "IDLE")
            scheduled = status in ("PAUSED_SESSION_SL", "PAUSED_NEXT_SESSION")
            active = bool(cfg) and (running or tranches_cnt > 0 or scheduled or status == "EXITING_RETRY")
            f4_syms: set = set()
            if cfg:
                if cfg.is_future and cfg.future_symbol:
                    f4_syms.add(str(cfg.future_symbol).strip().upper())
                else:
                    if cfg.has_call and cfg.call_symbol:
                        f4_syms.add(str(cfg.call_symbol).strip().upper())
                    if cfg.has_put and cfg.put_symbol:
                        f4_syms.add(str(cfg.put_symbol).strip().upper())
                if str(getattr(cfg, "reenter_strategy_type", "") or "").lower() == "future":
                    ru = str(getattr(cfg, "reenter_underlying", "") or cfg.underlying or "").strip().upper()
                    if ru:
                        f4_syms.add(f"{ru}USD")
            return {
                "active": active,
                "running": running,
                "tranches_cnt": tranches_cnt,
                "scheduled": scheduled,
                "status": status,
                "mode": str(cfg.mode).lower() if cfg else "paper",
                "label": cfg.strategy_label() if cfg else "",
                "cycle_no": int(self.options_strategy.cycle_no or 1),
                "symbols": f4_syms,
                "resume_label": str(self.options_strategy.session_resume_label or ""),
            }

    def _f3_occupied_info(self) -> Dict[str, Any]:
        with self.algo_lock:
            enabled = bool(self.algo_config.get("enabled"))
            f3_mode = str(self.algo_config.get("mode") or "paper").lower()
            charts = list(self.algo_config.get("armed_charts") or [])
            f3_syms = {str(c.get("symbol") or "").strip().upper() for c in charts if c.get("symbol")}
            return {"enabled": enabled, "mode": f3_mode, "charts": charts, "symbols": f3_syms}

    def check_cross_lock_conflict(
        self,
        target_strategy: str,
        symbols: List[str],
        trade_mode: str = "paper",
        ignore_mode_setting: bool = False,
        include_open_positions: bool = True,
    ) -> Dict[str, Any]:
        target = str(target_strategy or "").strip().lower()
        tmode = str(trade_mode or "paper").strip().lower()
        sym_list = sorted({str(s or "").strip().upper() for s in (symbols or []) if str(s or "").strip()})
        sym_set = set(sym_list)
        lock_mode = self.get_cross_strategy_lock()
        empty_res: Dict[str, Any] = {
            "success": True,
            "conflict": False,
            "lock_mode": lock_mode,
            "target": target,
            "trade_mode": tmode,
            "symbols": sym_list,
            "conflicting_symbols": [],
            "conflicts": [],
            "has_strategy_conflict": False,
            "has_open_position_conflict": False,
            "summary": "",
        }
        if not sym_set or (not ignore_mode_setting and lock_mode != "lock"):
            return empty_res

        conflicts: List[Dict[str, Any]] = []
        conflicting_syms: set = set()
        has_strategy_conflict = False
        has_open_position_conflict = False

        if target == "f4":
            f3 = self._f3_occupied_info()
            f4 = self._f4_occupied_info()
            if f3["enabled"] and f3["mode"] == tmode:
                overlap = sorted(sym_set & f3["symbols"])
                if overlap:
                    has_strategy_conflict = True
                    conflicting_syms.update(overlap)
                    matching_charts = [
                        f"{str(c.get('symbol') or '').upper()} {c.get('resolution') or ''} [{str(c.get('model') or 'sfc3').upper()}]"
                        for c in f3["charts"]
                        if str(c.get("symbol") or "").strip().upper() in sym_set
                    ]
                    conflicts.append(
                        {
                            "type": "f3_algo",
                            "strategy": "F3 ALGO",
                            "symbols": overlap,
                            "charts": matching_charts,
                            "message": f"F3 ALGO ({tmode.upper()}) is armed on {', '.join(overlap)} ({', '.join(matching_charts)}).",
                        }
                    )

            owns_all = f4["tranches_cnt"] > 0 and f4["mode"] == tmode and sym_set.issubset(f4["symbols"])
            if include_open_positions and not owns_all:
                open_positions: List[Dict[str, Any]] = []
                open_orders: List[Dict[str, Any]] = []
                if tmode == "paper":
                    snap = self.paper.snapshot(self.last_prices)
                    open_positions = [p for p in (snap.get("positions") or []) if abs(float(p.get("contracts") or p.get("size") or 0)) > 0]
                    open_orders = [o for o in (snap.get("open_orders") or []) if str(o.get("state") or "open").lower() in ("open", "pending")]
                elif self.delta.has_credentials:
                    try:
                        acc = self.delta.get_enriched_live_state()
                        open_positions = [p for p in (acc.get("positions") or []) if abs(float(p.get("contracts") or p.get("size") or 0)) > 0]
                        open_orders = [o for o in (acc.get("open_orders") or []) if str(o.get("state") or "open").lower() in ("open", "pending")]
                    except Exception:
                        pass

                for sym in sym_list:
                    m_pos = [p for p in open_positions if str(p.get("symbol") or "").strip().upper() == sym]
                    m_ord = [o for o in open_orders if str(o.get("symbol") or "").strip().upper() == sym]
                    if m_pos or m_ord:
                        has_open_position_conflict = True
                        conflicting_syms.add(sym)
                        parts: List[str] = []
                        if m_pos:
                            total_sz = sum(abs(float(p.get("contracts") or p.get("size") or 0)) for p in m_pos)
                            sz_disp = int(total_sz) if total_sz == int(total_sz) else round(total_sz, 4)
                            first_side = str(m_pos[0].get("side") or "").upper()
                            parts.append(f"{sz_disp} lot {first_side}".strip() if first_side else f"{sz_disp} lot open")
                        if m_ord:
                            parts.append(f"{len(m_ord)} open order{'s' if len(m_ord) != 1 else ''}")
                        detail_str = ", ".join(parts)
                        conflicts.append(
                            {
                                "type": "open_position",
                                "strategy": "EXCHANGE POSITION",
                                "symbols": [sym],
                                "position_count": len(m_pos),
                                "order_count": len(m_ord),
                                "message": f"Existing open {tmode.upper()} position/order on {sym} ({detail_str}). Delta Exchange nets same-symbol orders into this position.",
                            }
                        )
        elif target == "f3":
            f4 = self._f4_occupied_info()
            if f4["active"] and f4["mode"] == tmode:
                overlap = sorted(sym_set & f4["symbols"])
                if overlap:
                    has_strategy_conflict = True
                    conflicting_syms.update(overlap)
                    if f4["running"]:
                        state_desc = "RUNNING"
                    elif f4["scheduled"]:
                        state_desc = f"SCHEDULED ({f4['resume_label'] or '5:31 PM IST'})"
                    else:
                        state_desc = f4["status"]
                    tranche_note = f" · {f4['tranches_cnt']} open tranche{'s' if f4['tranches_cnt'] != 1 else ''}" if f4["tranches_cnt"] > 0 else ""
                    conflicts.append(
                        {
                            "type": "f4_strategy",
                            "strategy": "F4 FnO STRATEGY",
                            "symbols": overlap,
                            "running": f4["running"],
                            "has_tranches": f4["tranches_cnt"] > 0,
                            "scheduled": f4["scheduled"],
                            "status": f4["status"],
                            "message": f"F4 FnO Strategy Cycle #{f4['cycle_no']} ({tmode.upper()} · {f4['label']} · {state_desc}{tranche_note}) is active on {', '.join(overlap)}.",
                        }
                    )

        if not conflicts:
            return empty_res
        summary = " | ".join(c["message"] for c in conflicts)
        return {
            "success": True,
            "conflict": True,
            "lock_mode": lock_mode,
            "target": target,
            "trade_mode": tmode,
            "symbols": sym_list,
            "conflicting_symbols": sorted(conflicting_syms),
            "conflicts": conflicts,
            "has_strategy_conflict": has_strategy_conflict,
            "has_open_position_conflict": has_open_position_conflict,
            "summary": summary,
        }

    def _opt_check_cross_lock(self, cfg: OptionsStrategyConfig, context: str) -> Optional[Dict[str, Any]]:
        if cfg.is_future:
            syms = [cfg.future_symbol] if cfg.future_symbol else []
        else:
            syms = []
            if cfg.has_call and cfg.call_symbol:
                syms.append(cfg.call_symbol)
            if cfg.has_put and cfg.put_symbol:
                syms.append(cfg.put_symbol)
        include_pos = context in ("start", "tranche_1", "session_auto_start", "auto_reenter")
        res = self.check_cross_lock_conflict("f4", syms, cfg.mode, include_open_positions=include_pos)
        return res if res.get("conflict") else None

    def resolve_cross_lock_conflict(self, body: Dict[str, Any]) -> Dict[str, Any]:
        action = str(body.get("action") or "").strip().lower()
        target = str(body.get("target") or "").strip().lower()
        symbols = {str(s or "").strip().upper() for s in (body.get("symbols") or []) if str(s or "").strip()}
        if action == "allow_both":
            res = self.set_cross_strategy_lock("allow_both")
            res["action"] = "allow_both"
            return res
        if action == "pause_other":
            if target == "f4":
                removed: List[str] = []
                with self.algo_lock:
                    cur = list(self.algo_config.get("armed_charts") or [])
                    if symbols:
                        kept = []
                        for c in cur:
                            csym = str(c.get("symbol") or "").strip().upper()
                            if csym in symbols:
                                removed.append(f"{csym} {c.get('resolution') or ''} [{str(c.get('model') or 'sfc3').upper()}]")
                            else:
                                kept.append(c)
                    else:
                        removed = [
                            f"{str(c.get('symbol') or '').upper()} {c.get('resolution') or ''} [{str(c.get('model') or 'sfc3').upper()}]"
                            for c in cur
                        ]
                        kept = []
                    self.algo_config["armed_charts"] = kept
                    if not kept:
                        self.algo_config["enabled"] = False
                        self.algo_last_summary = "PAUSED (CROSS-LOCK FOR F4 FnO)"
                    self.record_algo_event(
                        {
                            "mode": str(self.algo_config.get("mode") or "paper").upper(),
                            "symbol": ", ".join(sorted(symbols)) if symbols else "ALL",
                            "resolution": "--",
                            "model": "GUARD",
                            "pattern": "ALGO_PAUSED_CROSS_LOCK",
                            "side": "--",
                            "size": 0,
                            "fund_pct": float(self.algo_config.get("fund_pct") or 10.0),
                            "entry": None,
                            "stop_loss": None,
                            "take_profit": None,
                            "status": "DISARMED",
                            "reason": "CROSS_LOCK",
                            "message": f"Disarmed {', '.join(removed) or 'F3 ALGO'} under Cross-Strategy Lock for F4 FnO.",
                        }
                    )
                    algo_snap = self.algo_status_snapshot_locked()
                return {
                    "success": True,
                    "action": "pause_other",
                    "cross_strategy_lock": self.get_cross_strategy_lock(),
                    "algo_status": algo_snap,
                }
            if target == "f3":
                opt_snap = self.options_strategy.stop()
                opt_snap["cross_strategy_lock"] = self.get_cross_strategy_lock()
                return {
                    "success": True,
                    "action": "pause_other",
                    "cross_strategy_lock": self.get_cross_strategy_lock(),
                    "options_status": opt_snap,
                }
        return {"success": False, "error": "Invalid cross-lock action."}

    def record_algo_event(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        rec = {"ts": int(time.time()), **entry}
        self.algo_log.insert(0, rec)
        if len(self.algo_log) > 120:
            self.algo_log = self.algo_log[:120]
        return rec

    def _algo_signal_key(self, symbol: str, resolution: str, model: str, pat: Dict[str, Any]) -> str:
        """Build an immutable timestamp-based signal key that never shifts on rolling windows."""
        direction = "L" if pat.get("bull") else "S"
        if model == "breakout" and pat.get("breakout"):
            b = pat["breakout"]
            n_bars = int(b.get("lookback_candles") or 3)
            st_t = b.get("start_time", 0)
            tr_t = b.get("trig_time", 0)
            return f"breakout:{n_bars}:{symbol}:{resolution}:{direction}:{st_t}:{tr_t}"
        sfc = pat.get("sfc") or {}
        c1_t = (sfc.get("c1") or {}).get("time", 0)
        c4_t = (sfc.get("c4") or {}).get("time", 0)
        return f"sfc3:{symbol}:{resolution}:{direction}:{c1_t}:{c4_t}"

    def update_algo_config(self, body: Dict[str, Any]) -> Dict[str, Any]:
        with self.algo_lock:
            was_enabled = bool(self.algo_config.get("enabled"))
            cfg = dict(self.algo_config)
            for k in (
                "enabled",
                "mode",
                "bridge_mode",
                "fund_pct",
                "model",
                "model_scope",
                "sfc_trigger",
                "order_type",
                "target_slot",
                "dir_filter",
                "max_positions",
                "one_per_symbol",
                "leverage",
                "stop_trigger_method",
                "sfc_config",
                "breakout_config",
                "armed_charts",
            ):
                if k in body and body[k] is not None:
                    cfg[k] = body[k]
            cfg["enabled"] = bool(cfg.get("enabled"))
            cfg["mode"] = str(cfg.get("mode") or "paper").strip().lower()
            cfg["fund_pct"] = max(0.5, min(100.0, float(cfg.get("fund_pct") or 10.0)))
            cfg["max_positions"] = max(1, min(20, int(cfg.get("max_positions") or 3)))
            cfg["one_per_symbol"] = bool(cfg.get("one_per_symbol", True))
            cfg["leverage"] = max(1, min(200, int(round(float(cfg.get("leverage") or 20)))))
            cleaned_charts: List[Dict[str, Any]] = []
            default_model = str(cfg.get("model") or "sfc3").strip().lower()
            for ch in cfg.get("armed_charts") or []:
                sym = str(ch.get("symbol") or "").strip().upper()
                res = str(ch.get("resolution") or "15m").strip()
                ch_m = str(ch.get("model") or default_model).strip().lower()
                if ch_m not in ("sfc3", "breakout"):
                    ch_m = default_model if default_model in ("sfc3", "breakout") else "sfc3"
                if sym:
                    pm_ch = self.delta.get_product_meta(sym)
                    max_ch_lev = max(1, int(pm_ch.get("max_leverage") or 200))
                    raw_ch_lev = int(round(float(ch.get("leverage") or cfg["leverage"] or 20)))
                    cleaned_charts.append(
                        {
                            "pane": int(ch.get("pane") or 0),
                            "symbol": sym,
                            "resolution": res,
                            "model": ch_m,
                            "leverage": max(1, min(max_ch_lev, raw_ch_lev)),
                        }
                    )
            cfg["armed_charts"] = cleaned_charts
            self.algo_config = cfg

            if not cfg["enabled"]:
                self.algo_baseline_keys.clear()
                self.algo_last_summary = "DISABLED"
                if was_enabled:
                    self.record_algo_event(
                        {
                            "mode": cfg["mode"].upper(),
                            "symbol": "--",
                            "resolution": "--",
                            "model": str(cfg.get("model") or "sfc3").upper(),
                            "pattern": "MASTER ALGO",
                            "side": "--",
                            "size": 0,
                            "fund_pct": cfg["fund_pct"],
                            "entry": None,
                            "stop_loss": None,
                            "take_profit": None,
                            "status": "DISARMED",
                            "reason": "USER_STOP",
                            "message": "Server-side Algo monitor stopped.",
                        }
                    )
            else:
                # Each armed chart carries its own explicit model (sfc3 / breakout);
                # never let a stale global model_scope silently override an explicitly armed chart!
                active_ckeys = {f"{c['symbol']}:{c['resolution']}:{c['model']}" for c in cleaned_charts}
                for stale in list(self.algo_baseline_keys.keys()):
                    if stale not in active_ckeys:
                        del self.algo_baseline_keys[stale]
                ch_desc = ", ".join(f"{c['symbol']} {c['resolution']} [{c['model'].upper()}]" for c in cleaned_charts) or "no charts armed"
                if not was_enabled:
                    self.algo_baseline_keys.clear()
                    self.algo_last_summary = f"ARMED ({cfg['mode'].upper()}) · {ch_desc}"
                    self.record_algo_event(
                        {
                            "mode": cfg["mode"].upper(),
                            "symbol": cleaned_charts[0]["symbol"] if len(cleaned_charts) == 1 else f"{len(cleaned_charts)} CHRTS",
                            "resolution": cleaned_charts[0]["resolution"] if len(cleaned_charts) == 1 else "MULTI",
                            "model": (cleaned_charts[0]["model"] if len(cleaned_charts) == 1 else "MULTI").upper(),
                            "pattern": "SERVER ALGO ARMED",
                            "side": "--",
                            "size": 0,
                            "fund_pct": cfg["fund_pct"],
                            "entry": None,
                            "stop_loss": None,
                            "take_profit": None,
                            "status": "ARMED",
                            "reason": "WATCHING",
                            "message": f"Watching {ch_desc} every 3s ({cfg['fund_pct']}% avail · {cfg['sfc_trigger']})",
                        }
                    )
                else:
                    self.algo_last_summary = f"WATCHING ({cfg['mode'].upper()}) · {ch_desc}"
            return self.algo_status_snapshot_locked()

    def algo_status_snapshot_locked(self) -> Dict[str, Any]:
        return {
            "success": True,
            "config": dict(self.algo_config),
            "running": bool(self.algo_config.get("enabled")),
            "last_tick_ts": self.algo_last_tick_ts,
            "last_summary": self.algo_last_summary,
            "executed_count": len(self.algo_executed_signals),
            "logs": list(self.algo_log[:80]),
            "cross_strategy_lock": self.get_cross_strategy_lock(),
        }

    def algo_status_snapshot(self) -> Dict[str, Any]:
        with self.algo_lock:
            return self.algo_status_snapshot_locked()

    def execute_algo_signal(self, body: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        mode = str(body.get("mode") or "paper").strip().lower()
        bridge_mode = str(body.get("bridge_mode") or "auto").strip().lower()
        symbol = str(body.get("symbol") or "BTCUSD").strip().upper()
        resolution = str(body.get("resolution") or "15m").strip()
        model = str(body.get("model") or "sfc3").strip().lower()
        pattern_id = str(body.get("pattern_id") or "").strip()
        pattern_name = str(body.get("pattern_name") or "Setup").strip()
        side = str(body.get("side") or "buy").strip().lower()
        order_type = str(body.get("order_type") or "market_order").strip().lower()
        fund_pct = float(body.get("fund_pct") or 10.0)
        leverage = max(1, int(round(float(body.get("leverage") or 20))))
        one_per_symbol = bool(body.get("one_per_symbol", True))
        max_open_positions = max(1, int(body.get("max_open_positions") or 3))
        entry_price = body.get("entry_price")
        stop_loss = body.get("stop_loss")
        take_profit = body.get("take_profit")
        trigger_method = str(body.get("stop_trigger_method") or "mark_price")

        signal_key = f"{mode}:{symbol}:{resolution}:{model}:{pattern_id or int(time.time())}"

        with self.algo_lock:
            if pattern_id and signal_key in self.algo_executed_signals:
                return (
                    {
                        "success": True,
                        "executed": False,
                        "skipped": True,
                        "reason": "DUPLICATE_SIGNAL",
                        "message": f"Signal {pattern_id} already processed.",
                    },
                    200,
                )
            if pattern_id:
                self.algo_executed_signals[signal_key] = {"ts": int(time.time()), "status": "PROCESSING"}

        def _finish_skip(reason: str, msg: str, extra: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, Any], int]:
            with self.algo_lock:
                rec = self.record_algo_event(
                    {
                        "mode": mode.upper(),
                        "symbol": symbol,
                        "resolution": resolution,
                        "model": model.upper(),
                        "pattern": pattern_name,
                        "side": side.upper(),
                        "size": 0,
                        "fund_pct": fund_pct,
                        "entry": entry_price,
                        "stop_loss": stop_loss,
                        "take_profit": take_profit,
                        "status": "SKIPPED",
                        "reason": reason,
                        "message": msg,
                    }
                )
            payload: Dict[str, Any] = {
                "success": True,
                "executed": False,
                "skipped": True,
                "reason": reason,
                "message": msg,
                "log_entry": rec,
            }
            if extra:
                payload.update(extra)
            return payload, 200

        # Fetch live reference price, contract value & tick_size
        product_meta = self.delta.get_product_meta(symbol)
        max_lev = max(1, int(product_meta.get("max_leverage") or 200))
        leverage = max(1, min(max_lev, leverage))
        contract_value = float(product_meta.get("contract_value") or (0.001 if symbol.startswith("BTC") else 0.01 if symbol.startswith("ETH") else 1.0))
        tick_size = float(product_meta.get("tick_size") or (0.5 if symbol.startswith("BTC") else 0.01))
        mkt_px = float(body.get("market_price") or self.last_prices.get(symbol) or 0)
        if mkt_px <= 0:
            tk = self.delta.get_ticker(symbol)
            mkt_px = float((tk.get("close") or tk.get("mark_price") or 0) if tk else 0)
        ref_px = float(entry_price) if (order_type == "limit_order" and entry_price) else (mkt_px or float(entry_price or 0))

        if ref_px <= 0:
            return _finish_skip("NO_PRICE", f"Unable to resolve reference price for {symbol}.")

        # Validate SL & TP against live reference price (and snap to exchange tick_size)
        rr_fallback = max(0.5, float(body.get("rr_ratio") or 2.0))
        sl_val = float(stop_loss) if stop_loss not in (None, "") else None
        tp_val = float(take_profit) if take_profit not in (None, "") else None

        if sl_val is not None:
            sl_bad = (side == "buy" and sl_val >= ref_px) or (side == "sell" and sl_val <= ref_px)
            if sl_bad:
                return _finish_skip(
                    "PRICE_PAST_SL",
                    f"Live price {ref_px:.4f} already past setup SL {sl_val:.4f} for {side.upper()} {symbol}.",
                )

        # Defense-in-depth: never enter a setup whose Target 1 was already hit
        status_code_in = str(body.get("status_code") or "").strip().upper()
        if status_code_in == "LIVE_T1_HIT":
            return _finish_skip(
                "TARGET_ALREADY_HIT",
                f"Setup {pattern_name} on {symbol} {resolution} already hit Target 1 — refusing late entry.",
            )

        if tp_val is not None:
            tp_bad = (side == "buy" and tp_val <= ref_px) or (side == "sell" and tp_val >= ref_px)
            if tp_bad:
                return _finish_skip(
                    "PRICE_PAST_TP",
                    f"Live price {ref_px:.4f} already beyond setup TP {tp_val:.4f} for {side.upper()} {symbol} — refusing to chase.",
                )

        entry_snapped = snap_price_to_tick(entry_price, tick_size) if entry_price not in (None, "") else None
        sl_snapped = snap_price_to_tick(sl_val, tick_size)
        tp_snapped = snap_price_to_tick(tp_val, tick_size)

        # Fetch current account available funds & open positions/orders for sizing & safety checks
        if mode == "paper":
            snap = self.paper.snapshot(self.last_prices)
            avail_bal = float((snap.get("balance_summary") or {}).get("available_balance") or 0.0)
            open_positions = [p for p in (snap.get("positions") or []) if abs(float(p.get("contracts") or p.get("size") or 0)) > 0]
            open_orders = [o for o in (snap.get("open_orders") or []) if (o.get("state") or "open").lower() in ("open", "pending")]
        else:
            if not self.delta.has_credentials:
                return _finish_skip("MISSING_CREDENTIALS", "Delta India Prod API keys required for LIVE algo execution.")
            acc = self.delta.get_enriched_live_state()
            avail_bal = float((acc.get("balance_summary") or {}).get("available_balance") or 0.0)
            open_positions = [p for p in (acc.get("positions") or []) if abs(float(p.get("contracts") or p.get("size") or 0)) > 0]
            open_orders = [o for o in (acc.get("open_orders") or []) if (o.get("state") or "open").lower() in ("open", "pending")]

        # Safety guard 0: Cross-Strategy Symbol Lock (F3 ALGO vs F4 FnO)
        xlock = self.check_cross_lock_conflict("f3", [symbol], mode)
        if xlock.get("conflict"):
            return _finish_skip("CROSS_STRATEGY_LOCKED", xlock["summary"], {"cross_lock_conflict": xlock})

        # Safety guard 1: one active trade/order per symbol
        if one_per_symbol:
            has_pos = any(str(p.get("symbol") or "").upper() == symbol for p in open_positions)
            has_ord = any(str(o.get("symbol") or "").upper() == symbol for o in open_orders)
            if has_pos or has_ord:
                return _finish_skip("SYMBOL_ALREADY_ACTIVE", f"Active position or open order already exists on {symbol}.")

        # Safety guard 2: max concurrent open positions
        if len(open_positions) >= max_open_positions:
            return _finish_skip("MAX_POSITIONS_REACHED", f"Max concurrent positions ({max_open_positions}) reached.")

        # Compute exact contract size from % of available funds
        sizing = compute_algo_contract_size(
            available_balance=avail_bal,
            fund_pct=fund_pct,
            leverage=leverage,
            price=ref_px,
            contract_value=contract_value,
        )
        contracts = sizing["contracts"]
        if contracts < 1:
            return _finish_skip(
                "INSUFFICIENT_FUNDS",
                f"{fund_pct:.1f}% of avail ${avail_bal:.2f} at {leverage}x < 1 contract of {symbol} (needs ~${sizing['margin_per_contract']:.4f}).",
                {"sizing": sizing},
            )

        order_payload: Dict[str, Any] = {
            "mode": mode,
            "bridge_mode": bridge_mode,
            "symbol": symbol,
            "side": side,
            "order_type": order_type,
            "size": contracts,
            "leverage": leverage,
            "limit_price": entry_snapped if order_type == "limit_order" else None,
            "stop_loss": sl_snapped,
            "take_profit": tp_snapped,
            "stop_trigger_method": trigger_method,
            "pattern_ref": f"ALGO:{model.upper()} {pattern_name}",
        }

        if mode == "paper":
            res = self.paper.place_order(order_payload, mkt_px or ref_px)
        else:
            if self.delta.has_credentials and product_meta.get("id"):
                try:
                    self.delta.set_order_leverage(int(product_meta["id"]), leverage)
                except Exception:
                    pass
            if bridge_mode == "mcp" and self.mcp.status()["connected"]:
                res = self.mcp.place_order_via_mcp(order_payload)
            else:
                res = self.delta.place_order(order_payload)

        ok = bool(res.get("success"))
        err_msg = ""
        if not ok:
            err_obj = res.get("error")
            err_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj or "Order rejected")

        with self.algo_lock:
            rec = self.record_algo_event(
                {
                    "mode": mode.upper(),
                    "symbol": symbol,
                    "resolution": resolution,
                    "model": model.upper(),
                    "pattern": pattern_name,
                    "side": side.upper(),
                    "size": contracts,
                    "fund_pct": fund_pct,
                    "entry": entry_snapped if order_type == "limit_order" else (mkt_px or ref_px),
                    "stop_loss": sl_snapped,
                    "take_profit": tp_snapped,
                    "status": "EXECUTED" if ok else "ERROR",
                    "reason": "OK" if ok else "ORDER_REJECTED",
                    "message": (
                        f"{side.upper()} {contracts} {symbol} ({fund_pct:.1f}% avail · SL {sl_snapped} · TP {tp_snapped})"
                        if ok
                        else f"Rejected: {err_msg}"
                    ),
                }
            )
            if pattern_id:
                self.algo_executed_signals[signal_key] = {"ts": int(time.time()), "status": rec["status"]}

        return (
            {
                "success": ok,
                "executed": ok,
                "skipped": False,
                "size": contracts,
                "sizing": sizing,
                "order_result": res,
                "log_entry": rec,
                "error": None if ok else res.get("error"),
            },
            200 if ok else 400,
        )

    def start_algo_monitor(self) -> None:
        with self.algo_lock:
            if self._algo_thread_started:
                return
            self._algo_thread_started = True
        t = threading.Thread(target=self._algo_monitor_loop, name="AlgoMonitorThread", daemon=True)
        t.start()

    def _algo_monitor_loop(self) -> None:
        while True:
            time.sleep(3.0)
            try:
                self.run_algo_monitor_tick()
            except Exception as exc:
                with self.algo_lock:
                    self.algo_last_summary = f"ERR: {exc}"

    def run_algo_monitor_tick(self) -> None:
        with self.algo_lock:
            cfg = dict(self.algo_config)
            if not cfg.get("enabled"):
                return
            charts = list(cfg.get("armed_charts") or [])
        if not charts:
            return

        default_model = str(cfg.get("model") or "sfc3").lower()

        seen_triples = set()
        candle_cache: Dict[Tuple[str, str], Tuple[List[Dict[str, Any]], Optional[str]]] = {}
        summaries: List[str] = []
        for ch in charts:
            sym = ch["symbol"]
            res = ch["resolution"]
            active_model = str(ch.get("model") or default_model).lower()
            triple = (sym, res, active_model)
            if triple in seen_triples:
                continue
            seen_triples.add(triple)

            pair = (sym, res)
            need_limit = 200
            cached_pair = candle_cache.get(pair)
            if cached_pair is None or (len(cached_pair[0] or []) < need_limit and need_limit > 200):
                fetched, _, ferr = self.fetch_candles_dual(sym, res, need_limit, str(cfg.get("bridge_mode") or "auto"))
                candle_cache[pair] = (fetched, ferr)

            candles, err = candle_cache[pair]
            if err or not candles:
                summaries.append(f"{sym} {res} [{active_model.upper()}]: fetch err")
                continue

            last_px = float(candles[-1]["close"])
            self.last_prices[sym] = last_px
            self.paper.mark_to_market(sym, last_px)

            if active_model == "breakout":
                brk_cfg = BreakoutConfig.from_dict(cfg.get("breakout_config"))
                analysis = RangeBreakoutScanner(brk_cfg).scan(candles)
            else:
                sfc_cfg = SfcConfig.from_dict(cfg.get("sfc_config"))
                analysis = Sfc3BaseScanner(sfc_cfg).scan(candles)

            chart_key = f"{sym}:{res}:{active_model}"
            live_list = analysis.get("live") or []
            conc_list = analysis.get("concluded") or []
            last_idx = len(candles) - 1

            with self.algo_lock:
                # Re-check still enabled before acting
                if not self.algo_config.get("enabled"):
                    return
                if chart_key not in self.algo_baseline_keys:
                    base_set = set()
                    for p in live_list + conc_list:
                        if p.get("status_code") != "LIVE_ENTRY_PENDING":
                            base_set.add(self._algo_signal_key(sym, res, active_model, p))
                    self.algo_baseline_keys[chart_key] = base_set
                    summaries.append(f"{sym} {res} [{active_model.upper()}]: baselined ({len(live_list)} live)")
                    continue
                known_keys = self.algo_baseline_keys[chart_key]

            # Evaluate brand-new LIVE setups on the latest bar(s)
            fired_here = 0
            for p in live_list:
                sig_key = self._algo_signal_key(sym, res, active_model, p)
                if sig_key in known_keys:
                    continue

                dir_filter = str(cfg.get("dir_filter") or "both").lower()
                if dir_filter == "long" and not p.get("bull"):
                    continue
                if dir_filter == "short" and p.get("bull"):
                    continue

                entry_ready = False
                if active_model == "sfc3":
                    c4 = (p.get("sfc") or {}).get("c4") or {}
                    c4_bar = int(c4.get("bar", -1))
                    ex = p.get("execution") or {}
                    st_code = str(p.get("status_code") or "")
                    sfc_trig = str(cfg.get("sfc_trigger") or "c4_open").lower()
                    dir_ok = True
                    if sfc_trig == "c4_direction":
                        dir_ok = (c4.get("c", 0) > c4.get("o", 0)) if p.get("bull") else (c4.get("c", 0) < c4.get("o", 0))
                    # Strict guard: ONLY fire on the currently open Candle 4 (c4_bar == last_idx)
                    # AND ONLY while targets are still pending (never LIVE_T1_HIT / stale previous bar).
                    entry_ready = (
                        st_code == "LIVE_TARGETS_PENDING"
                        and bool(ex.get("entry_hit"))
                        and not bool(ex.get("t1_hit"))
                        and c4_bar == last_idx
                        and dir_ok
                    )
                elif active_model == "breakout":
                    b_info = p.get("breakout") or {}
                    trig_bar = int(b_info.get("trig_bar", -1))
                    ex = p.get("execution") or {}
                    st_code = str(p.get("status_code") or "")
                    entry_ready = (
                        st_code == "LIVE_TARGETS_PENDING"
                        and bool(ex.get("entry_hit"))
                        and not bool(ex.get("t1_hit"))
                        and trig_bar == last_idx
                    )

                if not entry_ready:
                    continue

                with self.algo_lock:
                    self.algo_baseline_keys.setdefault(chart_key, set()).add(sig_key)

                lv = p.get("levels") or {}
                tgt_slot = str(cfg.get("target_slot") or "t1").lower()
                tp_px = lv.get("t2") if (tgt_slot == "t2" and lv.get("t2")) else lv.get("t1")
                sl_px = lv.get("stop")
                ent_px = lv.get("entry") or last_px
                if active_model == "breakout":
                    rr_used = float((cfg.get("breakout_config") or {}).get("rr_ratio") or 2.0)
                else:
                    rr_used = float((cfg.get("sfc_config") or {}).get("rr_ratio") or 2.0)

                # Resolve contract leverage clamped to Delta Exchange per-scrip max_leverage
                pm = self.delta.get_product_meta(sym)
                max_lev = max(1, int(pm.get("max_leverage") or 200))
                req_lev = int(ch.get("leverage") or cfg.get("leverage") or 0)
                if req_lev > 0:
                    lev = max(1, min(max_lev, req_lev))
                else:
                    lev = min(max_lev, 20)
                    if cfg.get("mode") == "live" and self.delta.has_credentials and pm.get("id"):
                        try:
                            lr = self.delta.get_order_leverage(int(pm["id"]))
                            if lr.get("success") and lr.get("result") and lr["result"].get("leverage"):
                                lev = max(1, min(max_lev, int(round(float(lr["result"]["leverage"])))))
                        except Exception:
                            pass

                self.execute_algo_signal(
                    {
                        "mode": cfg.get("mode", "paper"),
                        "bridge_mode": cfg.get("bridge_mode", "auto"),
                        "symbol": sym,
                        "resolution": res,
                        "model": active_model,
                        "pattern_id": sig_key,
                        "pattern_name": p.get("name") or "Setup",
                        "status_code": p.get("status_code") or "",
                        "side": "buy" if p.get("bull") else "sell",
                        "order_type": cfg.get("order_type", "market_order"),
                        "fund_pct": cfg.get("fund_pct", 10.0),
                        "leverage": lev,
                        "rr_ratio": rr_used,
                        "one_per_symbol": cfg.get("one_per_symbol", True),
                        "max_open_positions": cfg.get("max_positions", 3),
                        "entry_price": ent_px,
                        "stop_loss": sl_px,
                        "take_profit": tp_px,
                        "market_price": last_px,
                        "stop_trigger_method": cfg.get("stop_trigger_method", "mark_price"),
                    }
                )
                fired_here += 1

            summaries.append(f"{sym} {res} [{active_model.upper()}]: ok" + (f" ({fired_here} fired)" if fired_here else ""))

        with self.algo_lock:
            self.algo_last_tick_ts = int(time.time())
            self.algo_last_summary = " | ".join(summaries) if summaries else "WATCHING"

    def start_options_monitor(self) -> None:
        with self.algo_lock:
            if self._options_thread_started:
                return
            self._options_thread_started = True
        t = threading.Thread(target=self._options_monitor_loop, name="OptionsStrategyMonitorThread", daemon=True)
        t.start()

    def _options_monitor_loop(self) -> None:
        while True:
            is_active = bool(self.options_strategy.running and len(self.options_strategy.tranches) > 0)
            time.sleep(0.5 if is_active else 2.0)
            try:
                if self.options_strategy.config is not None:
                    self.options_strategy.tick()
            except Exception:
                pass

    def start_pure_algos_monitor(self) -> None:
        with self.algo_lock:
            if self._pure_algos_thread_started:
                return
            self._pure_algos_thread_started = True
        t = threading.Thread(target=self._pure_algos_monitor_loop, name="PureAlgosMonitorThread", daemon=True)
        t.start()

    def _pure_algos_monitor_loop(self) -> None:
        while True:
            time.sleep(2.0)
            try:
                self.pure_algos.tick()
            except Exception:
                pass

    def _pa_get_weekly_chain(self, underlying: str = "BTC") -> Optional[Dict[str, Any]]:
        """Fetch the active Friday Weekly BTC option chain (prefers 2..8.5d DTE, else nearest weekly)."""
        u = (underlying or "BTC").strip().upper()
        base_chain = self.delta.get_option_chain(underlying=u, expiry_bucket="weekly", force_refresh=False)
        if not base_chain or not base_chain.get("success"):
            return base_chain
        expiries = base_chain.get("expiries") or []
        chosen = None
        for e in expiries:
            dte_h = float(e.get("dte_hours") or 0.0)
            if 12.0 <= dte_h <= 204.0 and ("weekly" in (e.get("buckets") or []) or e.get("bucket") == "weekly"):
                chosen = e
                break
        if chosen is None:
            for e in expiries:
                dte_h = float(e.get("dte_hours") or 0.0)
                if 12.0 <= dte_h <= 204.0:
                    chosen = e
                    break
        if chosen and chosen.get("settlement_time") != ((base_chain.get("selected_expiry") or {}).get("settlement_time")):
            return self.delta.get_option_chain(
                underlying=u,
                settlement_time=str(chosen["settlement_time"]),
                force_refresh=False,
            )
        return base_chain

    def _pa_get_btc_1h_candles(self) -> List[Dict[str, Any]]:
        candles, err = self.delta.get_candles("BTCUSD", resolution="1h", limit=260)
        if err or not candles:
            return []
        return candles

    def _pa_check_cross_lock(self, symbols: List[str], mode: str) -> Optional[Dict[str, Any]]:
        if (mode or "paper").strip().lower() != "live":
            return None
        res = self.check_cross_lock_conflict("f4", symbols, mode, include_open_positions=True)
        return res if res.get("blocked") else None

    def _pa_place_market_order(
        self,
        mode: str,
        symbol: str,
        side: str,
        lots: int,
        reduce_only: bool = False,
    ) -> Dict[str, Any]:
        """Dedicated Pure Algos market-order wrapper (never touches F4 options_strategy.config)."""
        m = (mode or "paper").strip().lower()
        sym = symbol.strip().upper()
        meta = self.delta.get_product_meta(sym)
        cv = float(meta.get("contract_value") or (0.001 if "-BTC-" in sym else 0.01))
        tk = self._opt_get_quote(sym) or {}
        if side == "buy":
            ref_px = float(tk.get("best_ask") or tk.get("mark_price") or tk.get("close") or 0.0)
        else:
            ref_px = float(tk.get("best_bid") or tk.get("mark_price") or tk.get("close") or 0.0)
        payload: Dict[str, Any] = {
            "symbol": sym,
            "side": side,
            "order_type": "market_order",
            "size": int(lots),
            "contract_value": cv,
            "reduce_only": bool(reduce_only),
            "pattern_ref": "PURE_ALGOS_EXIT" if reduce_only else "PURE_ALGOS_ENTRY",
        }
        if m == "paper":
            if ref_px <= 0.0:
                return {"success": False, "error": f"No live mark price for {sym}"}
            return self.paper.place_order(payload, ref_px)
        if not self.delta.has_credentials:
            return {
                "success": False,
                "error": {
                    "code": "MISSING_CREDENTIALS",
                    "message": "Delta India Prod API keys required for LIVE Pure Algos.",
                },
            }
        return self.delta.place_order(payload)

    def _opt_get_quote(self, symbol: str) -> Optional[Dict[str, Any]]:
        tk = self.delta.get_ticker(symbol)
        if tk and (tk.get("mark_price") or tk.get("close")):
            px = float(tk.get("mark_price") or tk.get("close") or 0.0)
            if px > 0:
                self.last_prices[symbol] = px
        return tk

    def _opt_get_spot_price(self, underlying: str) -> float:
        u = (underlying or "BTC").strip().upper()
        tk = self.delta.get_ticker(f"{u}USD")
        if tk:
            return float(tk.get("spot_price") or tk.get("mark_price") or tk.get("close") or 0.0)
        return 0.0

    def _opt_get_available_balance(self, mode: str) -> Optional[float]:
        """Return live/paper available balance, or None if LIVE wallet balance API call failed transiently."""
        m = (mode or "paper").strip().lower()
        if m == "live":
            if not self.delta.has_credentials:
                return 0.0
            live = self.delta.get_enriched_live_state()
            if not live.get("balance_ok"):
                return None
            val = float((live.get("balance_summary") or {}).get("available_balance") or 0.0)
            self._last_live_avail_balance = val
            return val
        snap = self.paper.snapshot(
            prices=self.last_prices,
            product_lookup=self.delta.get_product_meta,
        )
        return float((snap.get("balance_summary") or {}).get("available_balance") or 0.0)

    def _opt_display_balance(self, mode: str) -> float:
        val = self._opt_get_available_balance(mode)
        if val is not None:
            return round(val, 2)
        if (mode or "").strip().lower() == "live" and self._last_live_avail_balance is not None:
            return round(self._last_live_avail_balance, 2)
        return 0.0

    def _opt_set_leverage(self, mode: str, symbol: str, leverage: int) -> Dict[str, Any]:
        """Apply short option leverage on Delta Exchange India (clamped to contract's live max_leverage)."""
        m = (mode or "paper").strip().lower()
        sym = symbol.strip().upper()
        meta = self.delta.get_product_meta(sym)
        max_lev = max(1, int(meta.get("max_leverage") or 100))
        eff_lev = max(1, min(max_lev, int(leverage or 100)))
        if m == "live" and self.delta.has_credentials:
            pid = meta.get("id") or self.delta.resolve_product_id(sym)
            if pid:
                try:
                    res = self.delta.set_order_leverage(int(pid), eff_lev)
                    if res.get("success"):
                        r = res.get("result") or {}
                        confirmed = r.get("leverage")
                        if confirmed is not None:
                            eff_lev = max(1, min(max_lev, int(round(float(confirmed)))))
                        return {"ok": True, "leverage": eff_lev, "max_leverage": max_lev}
                    err = res.get("error") or {}
                    err_msg = err.get("message") or err.get("code") or str(res)
                    return {"ok": False, "leverage": eff_lev, "max_leverage": max_lev, "error": str(err_msg)}
                except Exception as exc:
                    return {"ok": False, "leverage": eff_lev, "max_leverage": max_lev, "error": str(exc)}
        return {"ok": True, "leverage": eff_lev, "max_leverage": max_lev}

    def _opt_place_market_order(
        self,
        mode: str,
        symbol: str,
        side: str,
        lots: int,
        ref_px: float,
        reduce_only: bool = False,
    ) -> Dict[str, Any]:
        m = (mode or "paper").strip().lower()
        meta = self.delta.get_product_meta(symbol)
        cv = float(meta.get("contract_value") or (0.001 if "-BTC-" in symbol else 0.01))
        cfg = self.options_strategy.config
        is_fut = bool(cfg and getattr(cfg, "is_future", False))
        eff_lev = (
            1
            if (side == "buy" and not is_fut)
            else max(1, min(int(meta.get("max_leverage") or 200), int((cfg.leverage if cfg else 100) or 100)))
        )
        payload: Dict[str, Any] = {
            "symbol": symbol,
            "side": side,
            "order_type": "market_order",
            "size": int(lots),
            "leverage": eff_lev,
            "contract_value": cv,
            "reduce_only": bool(reduce_only),
            "pattern_ref": "OPT_SPREAD_EXIT" if reduce_only else "OPT_SPREAD_ENTRY",
        }
        if m == "paper":
            return self.paper.place_order(payload, ref_px)
        if not self.delta.has_credentials:
            return {
                "success": False,
                "error": {
                    "code": "MISSING_CREDENTIALS",
                    "message": "Delta India Prod API keys required for LIVE options strategy.",
                },
            }
        return self.delta.place_order(payload)

    def _opt_get_leg_open_size(self, mode: str, symbol: str) -> Optional[int]:
        """Return live open contract size for a specific option leg (0 if flat, None if API failed)."""
        m = (mode or "paper").strip().lower()
        sym = symbol.strip().upper()
        if m == "paper":
            snap = self.paper.snapshot(prices=self.last_prices, product_lookup=self.delta.get_product_meta)
            total = sum(int(abs(float(p.get("contracts") or p.get("size") or 0))) for p in (snap.get("positions") or []) if str(p.get("symbol") or "").upper() == sym)
            return total
        if not self.delta.has_credentials:
            return None
        resp = self.delta.get_positions()
        if not resp.get("success"):
            return None
        total = 0
        for p in resp.get("result") or []:
            psym = str(p.get("product_symbol") or "").upper()
            if psym == sym:
                total += int(abs(float(p.get("size") or 0)))
        return total

    def _opt_resolve_fresh_legs(self, prev_cfg: Any) -> Optional[Dict[str, Any]]:
        """
        Resolve fresh ATM (Straddle) or ±OTM% (Strangle) legs at the prevailing underlying spot price.
        Preserves the user's selected expiry_bucket (e.g., 1 DTE always rolls onto the live 1 DTE expiry
        instead of staying pinned to an aging contract that decays into 0 DTE!).
        """
        from options_strategy import normalize_strategy_type
        raw_st = str(getattr(prev_cfg, "reenter_strategy_type", "") or prev_cfg.strategy_type or "straddle")
        raw_sd = str(getattr(prev_cfg, "reenter_side", "") or prev_cfg.side or "buy")
        eff_type, _ = normalize_strategy_type(raw_st, raw_sd)

        if eff_type == "future":
            u_req = str(getattr(prev_cfg, "underlying", "BTC") or "BTC").strip().upper()
            fut_sym = f"{u_req}USD"
            meta = self.delta.get_product_meta(fut_sym)
            if not meta or meta.get("contract_type") != "perpetual_futures":
                for p in self.delta.get_products():
                    if p.get("contract_type") == "perpetual_futures" and str(p.get("underlying_asset") or "").upper() == u_req:
                        fut_sym = str(p["symbol"]).upper()
                        meta = p
                        break
            tks = self.delta.get_tickers(force_refresh=True)
            tk = tks.get(fut_sym) or {}
            spot = float(tk.get("spot_price") or tk.get("mark_price") or tk.get("close") or 0.0)
            return {
                "strategy_type": "future",
                "otm_pct": 0.0,
                "future_symbol": fut_sym,
                "call_symbol": "",
                "put_symbol": "",
                "call_strike": 0.0,
                "put_strike": 0.0,
                "settlement_time": "",
                "expiry_bucket": "perp",
                "contract_value": float(meta.get("contract_value") or prev_cfg.contract_value),
                "tick_size": float(meta.get("tick_size") or prev_cfg.tick_size),
                "initial_margin_pct": float(meta.get("initial_margin") or prev_cfg.initial_margin_pct),
                "taker_commission_rate": float(meta.get("taker_commission_rate") or 0.0005),
                "spot_price": spot,
            }

        req_bucket = str(getattr(prev_cfg, "expiry_bucket", "") or "").strip().lower()
        if req_bucket == "perp":
            req_bucket = "0dte"
        # Rolling DTE buckets (0dte / 1dte / 2dte) ALWAYS resolve by live bucket so 1 DTE stays 1 DTE across days.
        # Weekly / Monthly keep settlement_time only while that expiry is still classified in the same bucket.
        use_st: Optional[str] = None
        if req_bucket not in ("0dte", "1dte", "2dte") and prev_cfg.settlement_time:
            from options_strategy import classify_expiry_bucket
            info = classify_expiry_bucket(prev_cfg.settlement_time)
            if info.get("dte_hours", 0.0) > 24.0 and (
                info.get("bucket") == req_bucket or req_bucket in (info.get("buckets") or [])
            ):
                use_st = prev_cfg.settlement_time

        chain = self.delta.get_option_chain(
            underlying=prev_cfg.underlying,
            expiry_bucket=req_bucket or "0dte",
            settlement_time=use_st,
            force_refresh=True,
        )
        # Expiry Cutoff Guard: respect configured expiry_cutoff_mins (default 120m = 2.0h, floor 0.75h)
        min_dte_hrs = max(0.75, float(getattr(prev_cfg, "expiry_cutoff_mins", 120) or 120) / 60.0)
        sel_exp_check = chain.get("selected_expiry") or {}
        if float(sel_exp_check.get("dte_hours") or 99.0) < min_dte_hrs:
            next_exps = [
                e for e in (chain.get("expiries") or [])
                if float(e.get("dte_hours") or 0.0) >= min_dte_hrs and e.get("settlement_time")
            ]
            if next_exps:
                chain = self.delta.get_option_chain(
                    underlying=prev_cfg.underlying,
                    expiry_bucket=req_bucket or "0dte",
                    settlement_time=str(next_exps[0]["settlement_time"]),
                    force_refresh=True,
                )

        strikes = chain.get("strikes") or []
        if len(strikes) < 2 and use_st is not None:
            # Expiry settled or aged out — roll to current expiry_bucket automatically
            chain = self.delta.get_option_chain(
                underlying=prev_cfg.underlying,
                expiry_bucket=req_bucket or "0dte",
                settlement_time=None,
                force_refresh=True,
            )
            strikes = chain.get("strikes") or []
        if not strikes:
            return None

        spot = float(chain.get("spot_price") or chain.get("atm_strike") or 0.0)
        raw_otm = getattr(prev_cfg, "reenter_otm_pct", None)
        if raw_otm is None or (eff_type in ("straddle", "strangle") and float(raw_otm) < 0.0):
            raw_otm = getattr(prev_cfg, "otm_pct", 0.0)
        otm_pct = float(raw_otm or 0.0)
        spec = chain.get("contract_spec") or {}
        sel_exp = chain.get("selected_expiry") or {}

        from options_strategy import MULTI_LEG_TYPES
        if eff_type in MULTI_LEG_TYPES:
            c_rows = sorted([r for r in strikes if r.get("call")], key=lambda r: float(r["strike"]))
            p_rows = sorted([r for r in strikes if r.get("put")], key=lambda r: float(r["strike"]))
            both_rows = sorted([r for r in strikes if r.get("call") and r.get("put")], key=lambda r: float(r["strike"]))
            wing_pct = max(0.5, min(20.0, float(getattr(prev_cfg, "reenter_wing_pct", None) or getattr(prev_cfg, "wing_pct", 2.0) or 2.0)))
            ratio_mult = max(2, min(3, int(getattr(prev_cfg, "reenter_ratio_mult", None) or getattr(prev_cfg, "ratio_mult", 2) or 2)))

            def _pick_higher_call(target_k: float, min_k_excl: float) -> Optional[Dict[str, Any]]:
                cands = [r for r in c_rows if float(r["strike"]) > min_k_excl + 1e-6]
                if not cands:
                    return None
                return min(cands, key=lambda r: abs(float(r["strike"]) - target_k))["call"]

            def _pick_lower_put(target_k: float, max_k_excl: float) -> Optional[Dict[str, Any]]:
                cands = [r for r in p_rows if float(r["strike"]) < max_k_excl - 1e-6]
                if not cands:
                    return None
                return min(cands, key=lambda r: abs(float(r["strike"]) - target_k))["put"]

            legs_out: List[Dict[str, Any]] = []
            if eff_type == "vertical_call":
                if len(c_rows) < 2:
                    return None
                c_near = min(c_rows, key=lambda r: abs(float(r["strike"]) - spot * (1.0 + otm_pct / 100.0)))["call"]
                c_far = _pick_higher_call(spot * (1.0 + (otm_pct + wing_pct) / 100.0), float(c_near["strike"]))
                if not c_far:
                    return None
                if raw_sd == "buy":
                    legs_out = [
                        {"id": "c_long", "role": "call", "label": "LONG CE", "symbol": c_near["symbol"], "strike": float(c_near["strike"]), "side": "buy", "qty_mult": 1},
                        {"id": "c_short", "role": "call", "label": "SHORT CE", "symbol": c_far["symbol"], "strike": float(c_far["strike"]), "side": "sell", "qty_mult": 1},
                    ]
                else:
                    legs_out = [
                        {"id": "c_short", "role": "call", "label": "SHORT CE", "symbol": c_near["symbol"], "strike": float(c_near["strike"]), "side": "sell", "qty_mult": 1},
                        {"id": "c_long", "role": "call", "label": "LONG CE WING", "symbol": c_far["symbol"], "strike": float(c_far["strike"]), "side": "buy", "qty_mult": 1},
                    ]
            elif eff_type == "vertical_put":
                if len(p_rows) < 2:
                    return None
                p_near = min(p_rows, key=lambda r: abs(float(r["strike"]) - spot * (1.0 - otm_pct / 100.0)))["put"]
                p_far = _pick_lower_put(spot * (1.0 - (otm_pct + wing_pct) / 100.0), float(p_near["strike"]))
                if not p_far:
                    return None
                if raw_sd == "buy":
                    legs_out = [
                        {"id": "p_long", "role": "put", "label": "LONG PE", "symbol": p_near["symbol"], "strike": float(p_near["strike"]), "side": "buy", "qty_mult": 1},
                        {"id": "p_short", "role": "put", "label": "SHORT PE", "symbol": p_far["symbol"], "strike": float(p_far["strike"]), "side": "sell", "qty_mult": 1},
                    ]
                else:
                    legs_out = [
                        {"id": "p_short", "role": "put", "label": "SHORT PE", "symbol": p_near["symbol"], "strike": float(p_near["strike"]), "side": "sell", "qty_mult": 1},
                        {"id": "p_long", "role": "put", "label": "LONG PE WING", "symbol": p_far["symbol"], "strike": float(p_far["strike"]), "side": "buy", "qty_mult": 1},
                    ]
            elif eff_type == "iron_condor":
                if len(c_rows) < 2 or len(p_rows) < 2:
                    return None
                inner_pct = max(1.0, abs(otm_pct) if otm_pct > 0 else 2.0)
                c_in = min(c_rows, key=lambda r: abs(float(r["strike"]) - spot * (1.0 + inner_pct / 100.0)))["call"]
                p_in = min(p_rows, key=lambda r: abs(float(r["strike"]) - spot * (1.0 - inner_pct / 100.0)))["put"]
                if float(c_in["strike"]) <= float(p_in["strike"]):
                    hi_c = [r for r in c_rows if float(r["strike"]) > spot]
                    lo_p = [r for r in p_rows if float(r["strike"]) < spot]
                    if hi_c:
                        c_in = hi_c[0]["call"]
                    if lo_p:
                        p_in = lo_p[-1]["put"]
                c_out = _pick_higher_call(spot * (1.0 + (inner_pct + wing_pct) / 100.0), float(c_in["strike"]))
                p_out = _pick_lower_put(spot * (1.0 - (inner_pct + wing_pct) / 100.0), float(p_in["strike"]))
                if not c_out or not p_out:
                    return None
                body_side = "sell" if raw_sd == "sell" else "buy"
                wing_side = "buy" if body_side == "sell" else "sell"
                legs_out = [
                    {"id": "p_wing", "role": "put", "label": "PE WING", "symbol": p_out["symbol"], "strike": float(p_out["strike"]), "side": wing_side, "qty_mult": 1},
                    {"id": "p_body", "role": "put", "label": "PE BODY", "symbol": p_in["symbol"], "strike": float(p_in["strike"]), "side": body_side, "qty_mult": 1},
                    {"id": "c_body", "role": "call", "label": "CE BODY", "symbol": c_in["symbol"], "strike": float(c_in["strike"]), "side": body_side, "qty_mult": 1},
                    {"id": "c_wing", "role": "call", "label": "CE WING", "symbol": c_out["symbol"], "strike": float(c_out["strike"]), "side": wing_side, "qty_mult": 1},
                ]
                otm_pct = inner_pct
            elif eff_type == "iron_butterfly":
                if not both_rows or len(c_rows) < 2 or len(p_rows) < 2:
                    return None
                atm_row = min(both_rows, key=lambda r: abs(float(r["strike"]) - spot))
                c_atm = atm_row["call"]
                p_atm = atm_row["put"]
                c_out = _pick_higher_call(float(c_atm["strike"]) * (1.0 + wing_pct / 100.0), float(c_atm["strike"]))
                p_out = _pick_lower_put(float(p_atm["strike"]) * (1.0 - wing_pct / 100.0), float(p_atm["strike"]))
                if not c_out or not p_out:
                    return None
                body_side = "sell" if raw_sd == "sell" else "buy"
                wing_side = "buy" if body_side == "sell" else "sell"
                legs_out = [
                    {"id": "p_wing", "role": "put", "label": "PE WING", "symbol": p_out["symbol"], "strike": float(p_out["strike"]), "side": wing_side, "qty_mult": 1},
                    {"id": "p_body", "role": "put", "label": "ATM PE", "symbol": p_atm["symbol"], "strike": float(p_atm["strike"]), "side": body_side, "qty_mult": 1},
                    {"id": "c_body", "role": "call", "label": "ATM CE", "symbol": c_atm["symbol"], "strike": float(c_atm["strike"]), "side": body_side, "qty_mult": 1},
                    {"id": "c_wing", "role": "call", "label": "CE WING", "symbol": c_out["symbol"], "strike": float(c_out["strike"]), "side": wing_side, "qty_mult": 1},
                ]
                otm_pct = 0.0
            elif eff_type == "ratio_call":
                if len(c_rows) < 2:
                    return None
                c_near = min(c_rows, key=lambda r: abs(float(r["strike"]) - spot * (1.0 + otm_pct / 100.0)))["call"]
                c_far = _pick_higher_call(spot * (1.0 + (otm_pct + wing_pct) / 100.0), float(c_near["strike"]))
                if not c_far:
                    return None
                if raw_sd == "sell":
                    legs_out = [
                        {"id": "c_near", "role": "call", "label": "BUY 1x CE", "symbol": c_near["symbol"], "strike": float(c_near["strike"]), "side": "buy", "qty_mult": 1},
                        {"id": "c_far", "role": "call", "label": f"SELL {ratio_mult}x CE", "symbol": c_far["symbol"], "strike": float(c_far["strike"]), "side": "sell", "qty_mult": ratio_mult},
                    ]
                else:
                    legs_out = [
                        {"id": "c_near", "role": "call", "label": "SELL 1x CE", "symbol": c_near["symbol"], "strike": float(c_near["strike"]), "side": "sell", "qty_mult": 1},
                        {"id": "c_far", "role": "call", "label": f"BUY {ratio_mult}x CE", "symbol": c_far["symbol"], "strike": float(c_far["strike"]), "side": "buy", "qty_mult": ratio_mult},
                    ]
            elif eff_type == "ratio_put":
                if len(p_rows) < 2:
                    return None
                p_near = min(p_rows, key=lambda r: abs(float(r["strike"]) - spot * (1.0 - otm_pct / 100.0)))["put"]
                p_far = _pick_lower_put(spot * (1.0 - (otm_pct + wing_pct) / 100.0), float(p_near["strike"]))
                if not p_far:
                    return None
                if raw_sd == "sell":
                    legs_out = [
                        {"id": "p_near", "role": "put", "label": "BUY 1x PE", "symbol": p_near["symbol"], "strike": float(p_near["strike"]), "side": "buy", "qty_mult": 1},
                        {"id": "p_far", "role": "put", "label": f"SELL {ratio_mult}x PE", "symbol": p_far["symbol"], "strike": float(p_far["strike"]), "side": "sell", "qty_mult": ratio_mult},
                    ]
                else:
                    legs_out = [
                        {"id": "p_near", "role": "put", "label": "SELL 1x PE", "symbol": p_near["symbol"], "strike": float(p_near["strike"]), "side": "sell", "qty_mult": 1},
                        {"id": "p_far", "role": "put", "label": f"BUY {ratio_mult}x PE", "symbol": p_far["symbol"], "strike": float(p_far["strike"]), "side": "buy", "qty_mult": ratio_mult},
                    ]

            return {
                "strategy_type": eff_type,
                "otm_pct": otm_pct,
                "wing_pct": wing_pct,
                "ratio_mult": ratio_mult,
                "legs": legs_out,
                "settlement_time": str(sel_exp.get("settlement_time") or spec.get("settlement_time") or ""),
                "expiry_bucket": req_bucket or str(sel_exp.get("bucket") or prev_cfg.expiry_bucket),
                "contract_value": float(spec.get("contract_value") or prev_cfg.contract_value),
                "tick_size": float(spec.get("tick_size") or prev_cfg.tick_size),
                "initial_margin_pct": float(spec.get("initial_margin") or prev_cfg.initial_margin_pct),
                "taker_commission_rate": float(spec.get("taker_commission_rate") or getattr(prev_cfg, "taker_commission_rate", 0.00015)),
                "spot_price": spot,
            }

        if eff_type == "call":
            c_rows = sorted([r for r in strikes if r.get("call")], key=lambda r: float(r["strike"]))
            if not c_rows:
                return None
            c_target = spot * (1.0 + otm_pct / 100.0)
            c_best = min(c_rows, key=lambda r: abs(float(r["strike"]) - c_target))
            call_leg = c_best["call"]
            return {
                "strategy_type": "call",
                "otm_pct": otm_pct,
                "call_symbol": call_leg["symbol"],
                "put_symbol": "",
                "call_strike": float(call_leg["strike"]),
                "put_strike": 0.0,
                "settlement_time": str(sel_exp.get("settlement_time") or spec.get("settlement_time") or ""),
                "expiry_bucket": req_bucket or str(sel_exp.get("bucket") or prev_cfg.expiry_bucket),
                "contract_value": float(call_leg.get("contract_value") or spec.get("contract_value") or prev_cfg.contract_value),
                "tick_size": float(call_leg.get("tick_size") or spec.get("tick_size") or prev_cfg.tick_size),
                "initial_margin_pct": float(spec.get("initial_margin") or prev_cfg.initial_margin_pct),
                "taker_commission_rate": float(spec.get("taker_commission_rate") or getattr(prev_cfg, "taker_commission_rate", 0.00015)),
                "spot_price": spot,
            }

        if eff_type == "put":
            p_rows = sorted([r for r in strikes if r.get("put")], key=lambda r: float(r["strike"]))
            if not p_rows:
                return None
            p_target = spot * (1.0 - otm_pct / 100.0)
            p_best = min(p_rows, key=lambda r: abs(float(r["strike"]) - p_target))
            put_leg = p_best["put"]
            return {
                "strategy_type": "put",
                "otm_pct": otm_pct,
                "call_symbol": "",
                "put_symbol": put_leg["symbol"],
                "call_strike": 0.0,
                "put_strike": float(put_leg["strike"]),
                "settlement_time": str(sel_exp.get("settlement_time") or spec.get("settlement_time") or ""),
                "expiry_bucket": req_bucket or str(sel_exp.get("bucket") or prev_cfg.expiry_bucket),
                "contract_value": float(put_leg.get("contract_value") or spec.get("contract_value") or prev_cfg.contract_value),
                "tick_size": float(put_leg.get("tick_size") or spec.get("tick_size") or prev_cfg.tick_size),
                "initial_margin_pct": float(spec.get("initial_margin") or prev_cfg.initial_margin_pct),
                "taker_commission_rate": float(spec.get("taker_commission_rate") or getattr(prev_cfg, "taker_commission_rate", 0.00015)),
                "spot_price": spot,
            }

        is_strangle = eff_type == "strangle"
        if is_strangle and otm_pct <= 0.0:
            # Derive from previous Strangle strikes if custom strikes were used, else default 2.0%
            if prev_cfg.call_strike > 0 and prev_cfg.put_strike > 0 and abs(prev_cfg.call_strike - prev_cfg.put_strike) > 1e-6 and spot > 0:
                otm_pct = round(max(0.5, abs(prev_cfg.call_strike - prev_cfg.put_strike) / (2.0 * spot) * 100.0), 2)
            else:
                otm_pct = 2.0

        call_leg = None
        put_leg = None
        if not is_strangle:
            both = [r for r in strikes if r.get("call") and r.get("put")]
            if not both:
                return None
            best = min(both, key=lambda r: abs(float(r["strike"]) - spot))
            call_leg = best["call"]
            put_leg = best["put"]
        else:
            c_rows = sorted([r for r in strikes if r.get("call")], key=lambda r: float(r["strike"]))
            p_rows = sorted([r for r in strikes if r.get("put")], key=lambda r: float(r["strike"]))
            if not c_rows or not p_rows:
                return None
            c_target = spot * (1.0 + otm_pct / 100.0)
            p_target = spot * (1.0 - otm_pct / 100.0)
            c_best = min(c_rows, key=lambda r: abs(float(r["strike"]) - c_target))
            p_best = min(p_rows, key=lambda r: abs(float(r["strike"]) - p_target))
            # Guarantee Strangle never collapses onto the same strike as a Straddle
            if float(c_best["strike"]) <= float(p_best["strike"]):
                higher_c = [r for r in c_rows if float(r["strike"]) > spot]
                lower_p = [r for r in p_rows if float(r["strike"]) < spot]
                if higher_c:
                    c_best = higher_c[0]
                if lower_p:
                    p_best = lower_p[-1]
            call_leg = c_best["call"]
            put_leg = p_best["put"]

        return {
            "strategy_type": eff_type,
            "otm_pct": 0.0 if not is_strangle else otm_pct,
            "call_symbol": call_leg["symbol"],
            "put_symbol": put_leg["symbol"],
            "call_strike": float(call_leg["strike"]),
            "put_strike": float(put_leg["strike"]),
            "settlement_time": str(sel_exp.get("settlement_time") or spec.get("settlement_time") or ""),
            "expiry_bucket": req_bucket or str(sel_exp.get("bucket") or prev_cfg.expiry_bucket),
            "contract_value": float(call_leg.get("contract_value") or spec.get("contract_value") or prev_cfg.contract_value),
            "tick_size": float(call_leg.get("tick_size") or spec.get("tick_size") or prev_cfg.tick_size),
            "initial_margin_pct": float(spec.get("initial_margin") or prev_cfg.initial_margin_pct),
            "taker_commission_rate": float(spec.get("taker_commission_rate") or getattr(prev_cfg, "taker_commission_rate", 0.00015)),
            "spot_price": spot,
        }

    def fetch_candles_dual(
        self, symbol: str, resolution: str, limit: int, bridge_mode: str
    ) -> Tuple[List[Dict[str, Any]], str, Optional[str]]:
        """
        bridge_mode: 'direct' | 'mcp' | 'auto'
        Returns (candles, source_used, error_message)
        """
        res_sec = RESOLUTION_SECONDS.get(resolution, 900)
        bars = max(50, min(limit, 1500))
        end_ts = int(time.time())
        start_ts = end_ts - bars * res_sec

        if bridge_mode in ("mcp", "auto"):
            if self.mcp.status()["connected"]:
                mcp_candles, mcp_err = self.mcp.fetch_candles_via_mcp(
                    symbol, resolution, start_ts, end_ts
                )
                if mcp_candles:
                    return mcp_candles, f"DELTA_MCP_{self.mcp.transport.upper()}", None
                if bridge_mode == "mcp":
                    return [], f"DELTA_MCP_{self.mcp.transport.upper()}", mcp_err or "MCP candle fetch failed"
            elif bridge_mode == "mcp":
                return (
                    [],
                    "DELTA_MCP_DISCONNECTED",
                    "Delta MCP Bridge is not connected. Open F5 MCP panel to connect or switch to AUTO / DIRECT API.",
                )

        candles, err = self.delta.get_candles(symbol, resolution, bars)
        return candles, "DIRECT_API_INDIA_PROD", err


STATE = AppState()


class TerminalHandler(BaseHTTPRequestHandler):
    server_version = "DeltaTerminal/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep console output crisp
        pass

    def _send_json(self, data: Any, status: int = 200) -> None:
        raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {}

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            self._send_json(
                {
                    "ok": True,
                    "environment": "india_prod",
                    "rest_url": INDIA_PROD_REST,
                    "ws_url": INDIA_PROD_WS,
                    "has_credentials": STATE.delta.has_credentials,
                    "mcp": STATE.mcp.status(),
                    "resolutions": list(RESOLUTION_SECONDS.keys()),
                    "server_time": int(time.time() * 1000),
                }
            )
            return

        if path == "/api/symbols":
            q = (qs.get("q") or [""])[0]
            ct = (qs.get("type") or ["all"])[0]
            limit = int((qs.get("limit") or ["60"])[0])
            items = STATE.delta.search_symbols(query=q, contract_type=ct, limit=min(limit, 200))
            self._send_json({"success": True, "count": len(items), "symbols": items})
            return

        if path == "/api/ticker":
            symbol = (qs.get("symbol") or ["BTCUSD"])[0].upper()
            tk = STATE.delta.get_ticker(symbol)
            if tk and (tk.get("close") or tk.get("mark_price")):
                px = tk.get("close") or tk.get("mark_price")
                STATE.last_prices[symbol] = px
                STATE.paper.mark_to_market(symbol, px)
            self._send_json({"success": tk is not None, "ticker": tk})
            return

        if path == "/api/candles":
            symbol = (qs.get("symbol") or ["BTCUSD"])[0].strip().upper() or "BTCUSD"
            resolution = (qs.get("resolution") or ["15m"])[0].strip()
            if resolution not in RESOLUTION_SECONDS:
                resolution = "15m"
            try:
                limit = max(50, min(1000, int((qs.get("limit") or ["300"])[0])))
            except (TypeError, ValueError):
                limit = 300
            bridge_mode = (qs.get("bridge_mode") or ["auto"])[0].strip().lower()
            candles, source, err = STATE.fetch_candles_dual(symbol, resolution, limit, bridge_mode)
            if not candles and (symbol.startswith("C-") or symbol.startswith("P-")) and not symbol.startswith("MARK:"):
                c2, s2, e2 = STATE.fetch_candles_dual(f"MARK:{symbol}", resolution, limit, bridge_mode)
                if c2:
                    candles, source, err = c2, s2, e2
            base_sym = symbol[5:] if symbol.startswith("MARK:") else symbol
            tk = STATE.delta.get_ticker(base_sym)
            self._send_json(
                {
                    "success": len(candles) > 0,
                    "symbol": symbol,
                    "resolution": resolution,
                    "source": source,
                    "candles": candles,
                    "ticker": tk,
                    "error": err if not candles else None,
                }
            )
            return

        if path in ("/api/account", "/api/balances", "/api/positions", "/api/orders/book"):
            mode = (qs.get("mode") or ["paper"])[0].lower()
            if mode == "live":
                if not STATE.delta.has_credentials:
                    self._send_json(
                        {
                            "success": False,
                            "mode": "LIVE",
                            "needs_credentials": True,
                            "error": "Add your Delta Exchange India Production API Key & Secret in F6 KEYS to view live account data.",
                        }
                    )
                    return
                live_state = STATE.delta.get_enriched_live_state()
                if path == "/api/balances":
                    self._send_json(
                        {
                            "success": live_state["success"],
                            "mode": "LIVE",
                            "balance_summary": live_state["balance_summary"],
                            "wallets": live_state["wallets"],
                            "errors": live_state["errors"],
                        }
                    )
                elif path == "/api/positions":
                    self._send_json(
                        {
                            "success": live_state["success"],
                            "mode": "LIVE",
                            "positions": live_state["positions"],
                            "balance_summary": live_state["balance_summary"],
                            "errors": live_state["errors"],
                        }
                    )
                elif path == "/api/orders/book":
                    self._send_json(
                        {
                            "success": live_state["success"],
                            "mode": "LIVE",
                            "open_orders": live_state["open_orders"],
                            "history": [],
                            "errors": live_state["errors"],
                        }
                    )
                else:
                    self._send_json(live_state)
                return

            tickers = STATE.delta.get_tickers()
            snap = STATE.paper.snapshot(
                prices=STATE.last_prices,
                tickers=tickers,
                product_lookup=STATE.delta.get_product_meta,
            )
            # If user has API keys configured, also attach live wallet summary for reference
            live_wallet = None
            if STATE.delta.has_credentials:
                try:
                    bal_r = STATE.delta.get_balances()
                    if bal_r.get("success") and bal_r.get("result"):
                        raw_w = bal_r["result"]
                        w0 = next(
                            (w for w in raw_w if (w.get("asset_symbol") or "").upper() in ("USD", "USDT", "INR")),
                            raw_w[0],
                        )
                        live_wallet = {
                            "asset_symbol": (w0.get("asset_symbol") or "USD").upper(),
                            "balance": round(float(w0.get("balance") or 0), 2),
                            "available_balance": round(float(w0.get("available_balance") or 0), 2),
                            "position_margin": round(float(w0.get("position_margin") or 0), 2),
                            "order_margin": round(float(w0.get("order_margin") or 0), 2),
                        }
                except Exception:
                    live_wallet = None

            if path == "/api/balances":
                self._send_json(
                    {
                        "success": True,
                        "mode": "PAPER",
                        "balance_summary": snap["balance_summary"],
                        "live_wallet": live_wallet,
                    }
                )
            elif path == "/api/positions":
                self._send_json(
                    {
                        "success": True,
                        "mode": "PAPER",
                        "positions": snap["positions"],
                        "balance_summary": snap["balance_summary"],
                    }
                )
            elif path == "/api/orders/book":
                self._send_json(
                    {
                        "success": True,
                        "mode": "PAPER",
                        "open_orders": snap["open_orders"],
                        "history": snap["history"],
                    }
                )
            else:
                self._send_json({"success": True, **snap, "live_wallet": live_wallet})
            return

        if path == "/api/mcp/status":
            self._send_json({"success": True, "mcp": STATE.mcp.status()})
            return

        if path == "/api/logs":
            combined = STATE.delta.trace_log[:60] + STATE.mcp.trace_log[:60]
            combined.sort(key=lambda x: x["ts"], reverse=True)
            self._send_json({"success": True, "logs": combined[:80]})
            return

        if path == "/api/algo/log":
            with STATE.algo_lock:
                self._send_json(
                    {
                        "success": True,
                        "logs": list(STATE.algo_log[:80]),
                        "executed_count": len(STATE.algo_executed_signals),
                    }
                )
            return

        if path == "/api/algo/status":
            self._send_json(STATE.algo_status_snapshot())
            return

        if path == "/api/guards/cross-lock":
            self._send_json({"success": True, "mode": STATE.get_cross_strategy_lock()})
            return

        if path == "/api/options/chain":
            underlying = (qs.get("underlying") or ["BTC"])[0].upper()
            expiry_bucket = (qs.get("expiry_bucket") or [""])[0].strip().lower() or None
            settlement_time = (qs.get("settlement_time") or [""])[0].strip() or None
            mode = (qs.get("mode") or ["paper"])[0].strip().lower()
            force_flag = (qs.get("force") or ["0"])[0].strip().lower() in ("1", "true", "yes")
            chain = STATE.delta.get_option_chain(
                underlying=underlying,
                expiry_bucket=expiry_bucket,
                settlement_time=settlement_time,
                force_refresh=force_flag,
            )
            chain["available_balance"] = STATE._opt_display_balance(mode)
            chain["mode"] = mode.upper()
            self._send_json(chain)
            return

        if path == "/api/options/strategy/status":
            snap = STATE.options_strategy.snapshot()
            mode = (qs.get("mode") or [(snap.get("config") or {}).get("mode") or "paper"])[0].strip().lower()
            snap["available_balance"] = STATE._opt_display_balance(mode)
            snap["cross_strategy_lock"] = STATE.get_cross_strategy_lock()
            self._send_json(snap)
            return

        if path == "/api/pure-algos/status":
            force_flag = (qs.get("refresh") or ["0"])[0].strip().lower() in ("1", "true", "yes")
            self._send_json(STATE.pure_algos.snapshot(force_refresh=force_flag))
            return

        if path == "/api/options/dashboard":
            underlying = (qs.get("underlying") or ["BTC"])[0].upper()
            expiry_bucket = (qs.get("expiry_bucket") or [""])[0].strip().lower() or None
            settlement_time = (qs.get("settlement_time") or [""])[0].strip() or None
            force_flag = (qs.get("force") or ["0"])[0].strip().lower() in ("1", "true", "yes")
            try:
                sd_days = max(2, min(150, int((qs.get("sd_days") or ["14"])[0])))
            except (TypeError, ValueError):
                sd_days = 14
            raw_dte = (qs.get("sd_dte_days") or [""])[0].strip()
            custom_dte_days = None
            if raw_dte:
                try:
                    dte_val = float(raw_dte)
                    if dte_val > 0.0:
                        custom_dte_days = max(1.0 / 24.0, min(365.0, dte_val))
                except (TypeError, ValueError):
                    custom_dte_days = None
            self._send_json(
                build_options_dashboard(
                    STATE.delta,
                    underlying=underlying,
                    expiry_bucket=expiry_bucket,
                    settlement_time=settlement_time,
                    force_refresh=force_flag,
                    max_age=0.9,
                    sd_days=sd_days,
                    custom_dte_days=custom_dte_days,
                )
            )
            return

        # Serve static frontend files
        self._serve_static(path)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self._read_json()

        if path == "/api/scan":
            self._handle_scan(body)
            return

        if path == "/api/rescan-candles":
            self._handle_rescan_candles(body)
            return

        if path == "/api/scan/watchlist":
            self._handle_watchlist_scan(body)
            return

        if path == "/api/orders":
            self._handle_place_order(body)
            return

        if path == "/api/algo/execute":
            self._handle_algo_execute(body)
            return

        if path == "/api/algo/config":
            snap = STATE.update_algo_config(body)
            self._send_json(snap)
            return

        if path == "/api/algo/clear-log":
            with STATE.algo_lock:
                STATE.algo_log.clear()
            self._send_json({"success": True})
            return

        if path == "/api/guards/cross-lock":
            self._send_json(STATE.set_cross_strategy_lock(str(body.get("mode") or "lock")))
            return

        if path == "/api/guards/cross-lock/check":
            res = STATE.check_cross_lock_conflict(
                str(body.get("target") or ""),
                body.get("symbols") or [],
                str(body.get("mode") or "paper"),
            )
            self._send_json(res)
            return

        if path == "/api/guards/cross-lock/resolve":
            res = STATE.resolve_cross_lock_conflict(body)
            self._send_json(res, 200 if res.get("success") else 400)
            return

        if path == "/api/options/strategy/start":
            mode = str(body.get("mode") or "paper").strip().lower()
            if mode == "live" and not STATE.delta.has_credentials:
                self._send_json(
                    {
                        "success": False,
                        "error": "Add your Delta Exchange India Production API Key & Secret in F6 KEYS before starting a LIVE options strategy.",
                    },
                    401,
                )
                return
            fut_sym = str(body.get("future_symbol") or "").strip().upper()
            call_sym = str(body.get("call_symbol") or "").strip().upper()
            put_sym = str(body.get("put_symbol") or "").strip().upper()
            enriched = dict(body)
            if isinstance(enriched.get("legs"), list) and enriched.get("legs"):
                enriched_legs = []
                for l_raw in enriched["legs"]:
                    if not isinstance(l_raw, dict):
                        continue
                    lsym = str(l_raw.get("symbol") or "").strip().upper()
                    l_copy = dict(l_raw)
                    if lsym:
                        l_meta = STATE.delta.get_product_meta(lsym) or {}
                        if not enriched.get("contract_value") and l_meta.get("contract_value"):
                            enriched["contract_value"] = float(l_meta["contract_value"])
                        if not enriched.get("tick_size") and l_meta.get("tick_size"):
                            enriched["tick_size"] = float(l_meta["tick_size"])
                        if not enriched.get("initial_margin_pct") and l_meta.get("initial_margin"):
                            enriched["initial_margin_pct"] = float(l_meta["initial_margin"])
                        if not enriched.get("taker_commission_rate") and l_meta.get("taker_commission_rate"):
                            enriched["taker_commission_rate"] = float(l_meta["taker_commission_rate"])
                        if not enriched.get("settlement_time") and l_meta.get("settlement_time"):
                            enriched["settlement_time"] = str(l_meta["settlement_time"])
                        if not l_copy.get("strike") and l_meta.get("strike_price"):
                            l_copy["strike"] = float(l_meta["strike_price"])
                    enriched_legs.append(l_copy)
                enriched["legs"] = enriched_legs
            if fut_sym:
                f_meta = STATE.delta.get_product_meta(fut_sym)
                if not enriched.get("contract_value") and f_meta.get("contract_value"):
                    enriched["contract_value"] = float(f_meta["contract_value"])
                if not enriched.get("tick_size") and f_meta.get("tick_size"):
                    enriched["tick_size"] = float(f_meta["tick_size"])
                if not enriched.get("initial_margin_pct") and f_meta.get("initial_margin"):
                    enriched["initial_margin_pct"] = float(f_meta["initial_margin"])
                if not enriched.get("taker_commission_rate") and f_meta.get("taker_commission_rate"):
                    enriched["taker_commission_rate"] = float(f_meta["taker_commission_rate"])
            if call_sym:
                c_meta = STATE.delta.get_product_meta(call_sym)
                if not enriched.get("contract_value") and c_meta.get("contract_value"):
                    enriched["contract_value"] = float(c_meta["contract_value"])
                if not enriched.get("tick_size") and c_meta.get("tick_size"):
                    enriched["tick_size"] = float(c_meta["tick_size"])
                if not enriched.get("initial_margin_pct") and c_meta.get("initial_margin"):
                    enriched["initial_margin_pct"] = float(c_meta["initial_margin"])
                if not enriched.get("taker_commission_rate") and c_meta.get("taker_commission_rate"):
                    enriched["taker_commission_rate"] = float(c_meta["taker_commission_rate"])
                if not enriched.get("settlement_time") and c_meta.get("settlement_time"):
                    enriched["settlement_time"] = str(c_meta["settlement_time"])
                if not enriched.get("call_strike") and c_meta.get("strike_price"):
                    enriched["call_strike"] = float(c_meta["strike_price"])
            if put_sym:
                p_meta = STATE.delta.get_product_meta(put_sym)
                if not enriched.get("contract_value") and p_meta.get("contract_value"):
                    enriched["contract_value"] = float(p_meta["contract_value"])
                if not enriched.get("tick_size") and p_meta.get("tick_size"):
                    enriched["tick_size"] = float(p_meta["tick_size"])
                if not enriched.get("initial_margin_pct") and p_meta.get("initial_margin"):
                    enriched["initial_margin_pct"] = float(p_meta["initial_margin"])
                if not enriched.get("taker_commission_rate") and p_meta.get("taker_commission_rate"):
                    enriched["taker_commission_rate"] = float(p_meta["taker_commission_rate"])
                if not enriched.get("settlement_time") and p_meta.get("settlement_time"):
                    enriched["settlement_time"] = str(p_meta["settlement_time"])
                if not enriched.get("put_strike") and p_meta.get("strike_price"):
                    enriched["put_strike"] = float(p_meta["strike_price"])
            res = STATE.options_strategy.start(enriched)
            res["available_balance"] = STATE._opt_display_balance(mode)
            res["cross_strategy_lock"] = STATE.get_cross_strategy_lock()
            self._send_json(res, 200 if res.get("success") else 400)
            return

        if path == "/api/options/strategy/stop":
            res = STATE.options_strategy.stop()
            mode = ((res.get("config") or {}).get("mode") or "paper")
            res["available_balance"] = STATE._opt_display_balance(mode)
            res["cross_strategy_lock"] = STATE.get_cross_strategy_lock()
            self._send_json(res)
            return

        if path == "/api/options/strategy/exit":
            res = STATE.options_strategy.force_exit()
            mode = ((res.get("config") or {}).get("mode") or "paper")
            res["available_balance"] = STATE._opt_display_balance(mode)
            res["cross_strategy_lock"] = STATE.get_cross_strategy_lock()
            self._send_json(res, 200 if res.get("success") else 400)
            return

        if path == "/api/options/strategy/reset":
            res = STATE.options_strategy.reset()
            res["cross_strategy_lock"] = STATE.get_cross_strategy_lock()
            self._send_json(res, 200 if res.get("success") else 400)
            return

        if path == "/api/options/strategy/settings":
            res = STATE.options_strategy.update_live_settings(body)
            mode = ((res.get("config") or {}).get("mode") or "paper")
            res["available_balance"] = STATE._opt_display_balance(mode)
            res["cross_strategy_lock"] = STATE.get_cross_strategy_lock()
            self._send_json(res)
            return

        if path == "/api/pure-algos/preset/config":
            res = STATE.pure_algos.update_preset_config(
                preset_id=str(body.get("preset_id") or ""),
                mode=body.get("mode"),
                leverage=body.get("leverage"),
                alloc_pct=body.get("alloc_pct"),
            )
            snap = STATE.pure_algos.snapshot(force_refresh=False)
            snap["action_result"] = res
            self._send_json(snap, 200 if res.get("success") else 400)
            return

        if path == "/api/pure-algos/preset/start":
            req_mode = str(body.get("mode") or "").strip().lower() or None
            pid = str(body.get("preset_id") or "")
            eff_mode = req_mode
            if eff_mode is None:
                cur_snap = STATE.pure_algos.snapshot(force_refresh=False)
                match = next((p for p in cur_snap["presets"] if p["spec"]["id"] == pid), None)
                eff_mode = (match["config"]["mode"] if match else "paper")
            if eff_mode == "live" and not STATE.delta.has_credentials:
                self._send_json(
                    {
                        "success": False,
                        "error": "Add Delta Exchange India Prod API keys in F6 KEYS before starting a LIVE Pure Algo.",
                    },
                    401,
                )
                return
            res = STATE.pure_algos.start_preset(pid, mode=req_mode)
            snap = STATE.pure_algos.snapshot(force_refresh=False)
            snap["action_result"] = res
            self._send_json(snap, 200 if res.get("success") else 400)
            return

        if path == "/api/pure-algos/preset/stop":
            res = STATE.pure_algos.stop_preset(str(body.get("preset_id") or ""))
            snap = STATE.pure_algos.snapshot(force_refresh=False)
            snap["action_result"] = res
            self._send_json(snap, 200 if res.get("success") else 400)
            return

        if path == "/api/pure-algos/preset/exit":
            res = STATE.pure_algos.force_exit_preset(str(body.get("preset_id") or ""))
            snap = STATE.pure_algos.snapshot(force_refresh=False)
            snap["action_result"] = res
            self._send_json(snap, 200 if res.get("success") else 400)
            return

        if path == "/api/pure-algos/preset/reset":
            res = STATE.pure_algos.reset_preset(str(body.get("preset_id") or ""))
            snap = STATE.pure_algos.snapshot(force_refresh=False)
            snap["action_result"] = res
            self._send_json(snap, 200 if res.get("success") else 400)
            return

        if path == "/api/orders/cancel":
            self._handle_cancel_order(body)
            return

        if path == "/api/positions/close":
            self._handle_close_position(body)
            return

        if path == "/api/positions/tpsl":
            self._handle_update_position_tpsl(body)
            return

        if path == "/api/orders/modify":
            self._handle_modify_order(body)
            return

        if path == "/api/leverage":
            self._handle_set_leverage(body)
            return

        if path == "/api/credentials":
            api_key = str(body.get("api_key") or "").strip()
            api_secret = str(body.get("api_secret") or "").strip()
            STATE.delta.set_credentials(api_key, api_secret)
            STATE.mcp.configure(api_key=api_key, api_secret=api_secret)
            self._send_json(
                {
                    "success": True,
                    "has_credentials": STATE.delta.has_credentials,
                    "masked_key": (api_key[:4] + "••••" + api_key[-4:]) if len(api_key) >= 8 else ("SET" if api_key else ""),
                }
            )
            return

        if path == "/api/mcp/connect":
            STATE.mcp.configure(
                transport=body.get("transport"),
                remote_url=body.get("remote_url"),
                stdio_command=body.get("stdio_command"),
                stdio_args=body.get("stdio_args"),
            )
            res = STATE.mcp.connect()
            self._send_json(res)
            return

        if path == "/api/mcp/call":
            tool_name = str(body.get("tool") or "").strip()
            args = body.get("arguments") or {}
            if not tool_name:
                self._send_json({"success": False, "error": "Missing tool name"}, 400)
                return
            res = STATE.mcp.call_tool(tool_name, args)
            self._send_json(res)
            return

        self._send_json({"success": False, "error": f"Unknown endpoint {path}"}, 404)

    def _run_model_analysis(self, model: str, candles: List[Dict[str, Any]], body: Dict[str, Any]) -> Dict[str, Any]:
        m = (model or "sfc3").strip().lower()
        if m == "breakout":
            brk_cfg = BreakoutConfig.from_dict(body.get("breakout_config"))
            return RangeBreakoutScanner(brk_cfg).scan(candles)
        sfc_cfg = SfcConfig.from_dict(body.get("sfc_config"))
        return Sfc3BaseScanner(sfc_cfg).scan(candles)

    def _handle_scan(self, body: Dict[str, Any]) -> None:
        t0 = time.time()
        symbol = str(body.get("symbol") or "BTCUSD").strip().upper()
        resolution = str(body.get("resolution") or "15m").strip()
        limit = int(body.get("limit") or 500)
        bridge_mode = str(body.get("bridge_mode") or "auto").lower()
        model = str(body.get("model") or "sfc3").strip().lower()

        candles, source_used, err = STATE.fetch_candles_dual(symbol, resolution, limit, bridge_mode)
        if err and not candles:
            self._send_json(
                {
                    "success": False,
                    "symbol": symbol,
                    "resolution": resolution,
                    "model": model,
                    "source_used": source_used,
                    "error": err,
                },
                502,
            )
            return

        # Optional live WebSocket candle merge
        live_candle = body.get("live_candle")
        if isinstance(live_candle, dict) and live_candle.get("time"):
            candles = _merge_live_candle(candles, live_candle)

        if candles:
            last_px = float(candles[-1]["close"])
            STATE.last_prices[symbol] = last_px
            STATE.paper.mark_to_market(symbol, last_px)

        analysis = self._run_model_analysis(model, candles, body)
        ticker = STATE.delta.get_ticker(symbol)
        if ticker and (ticker.get("close") or ticker.get("mark_price")):
            px = ticker.get("close") or ticker.get("mark_price")
            STATE.last_prices[symbol] = px
            STATE.paper.mark_to_market(symbol, px)

        elapsed_ms = round((time.time() - t0) * 1000.0, 1)
        product_meta = STATE.delta.get_product_meta(symbol)
        # Fetch live account leverage for this exact scrip when credentials are present
        if STATE.delta.has_credentials and product_meta.get("id"):
            try:
                lev_resp = STATE.delta.get_order_leverage(int(product_meta["id"]))
                if lev_resp.get("success") and lev_resp.get("result"):
                    cur_lev = lev_resp["result"].get("leverage")
                    if cur_lev is not None:
                        product_meta["current_leverage"] = int(round(float(cur_lev)))
            except Exception:
                pass
        self._send_json(
            {
                "success": True,
                "symbol": symbol,
                "resolution": resolution,
                "model": model,
                "source_used": source_used,
                "scan_ms": elapsed_ms,
                "product": product_meta,
                "ticker": ticker,
                "candles": candles,
                "analysis": analysis,
            }
        )

    def _handle_rescan_candles(self, body: Dict[str, Any]) -> None:
        t0 = time.time()
        symbol = str(body.get("symbol") or "BTCUSD").strip().upper()
        candles = body.get("candles") or []
        model = str(body.get("model") or "sfc3").strip().lower()
        if not candles:
            self._send_json({"success": False, "error": "Empty candles buffer"}, 400)
            return

        last_px = float(candles[-1]["close"])
        STATE.last_prices[symbol] = last_px
        STATE.paper.mark_to_market(symbol, last_px)

        analysis = self._run_model_analysis(model, candles, body)
        self._send_json(
            {
                "success": True,
                "symbol": symbol,
                "model": model,
                "scan_ms": round((time.time() - t0) * 1000.0, 1),
                "analysis": analysis,
            }
        )

    def _handle_watchlist_scan(self, body: Dict[str, Any]) -> None:
        t0 = time.time()
        symbols = body.get("symbols") or ["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD", "BNBUSD", "DOGEUSD"]
        symbols = [str(s).strip().upper() for s in symbols if str(s).strip()][:20]
        resolution = str(body.get("resolution") or "15m").strip()
        limit = int(body.get("limit") or 500)
        bridge_mode = str(body.get("bridge_mode") or "auto").lower()
        model = str(body.get("model") or "sfc3").strip().lower()

        def scan_one(sym: str) -> Dict[str, Any]:
            candles, src, err = STATE.fetch_candles_dual(sym, resolution, limit, bridge_mode)
            if err or not candles:
                return {"symbol": sym, "ok": False, "error": err or "No data"}
            res = self._run_model_analysis(model, candles, body)
            top_live = res["live"][0] if res["live"] else None
            top_inc = res["in_process"][0] if res["in_process"] else None
            return {
                "symbol": sym,
                "ok": True,
                "source_used": src,
                "last_price": res["summary"]["last_price"],
                "total_detected": res["summary"]["total_detected"],
                "live_count": res["summary"]["live_count"],
                "in_process_count": res["summary"]["in_process_count"],
                "concluded_count": res["summary"]["concluded_count"],
                "t1_win_rate": res["summary"]["t1_win_rate"],
                "top_live": top_live,
                "top_in_process": top_inc,
            }

        results: List[Dict[str, Any]] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(scan_one, sym) for sym in symbols]
            for f in futs:
                results.append(f.result())

        self._send_json(
            {
                "success": True,
                "resolution": resolution,
                "scan_ms": round((time.time() - t0) * 1000.0, 1),
                "results": results,
            }
        )

    def _handle_place_order(self, body: Dict[str, Any]) -> None:
        mode = str(body.get("mode") or "paper").lower()
        bridge_mode = str(body.get("bridge_mode") or "direct").lower()
        symbol = str(body.get("symbol") or "BTCUSD").strip().upper()

        if mode == "paper":
            mkt_px = STATE.last_prices.get(symbol)
            if not mkt_px:
                tk = STATE.delta.get_ticker(symbol)
                mkt_px = (tk.get("close") or tk.get("mark_price")) if tk else None
            res = STATE.paper.place_order(body, mkt_px)
            self._send_json(res, 200 if res.get("success") else 400)
            return

        # Live India Production order execution
        if not STATE.delta.has_credentials:
            self._send_json(
                {
                    "success": False,
                    "error": {
                        "code": "MISSING_CREDENTIALS",
                        "message": "Set your Delta Exchange India Production API Key & Secret in F6 KEYS before submitting live orders.",
                    },
                },
                401,
            )
            return

        if bridge_mode == "mcp" and STATE.mcp.status()["connected"]:
            res = STATE.mcp.place_order_via_mcp(body)
            self._send_json(res, 200 if res.get("success") else 400)
            return

        res = STATE.delta.place_order(body)
        self._send_json(res, 200 if res.get("success") else 400)

    def _handle_algo_execute(self, body: Dict[str, Any]) -> None:
        payload, status_code = STATE.execute_algo_signal(body)
        self._send_json(payload, status_code)

    def _handle_cancel_order(self, body: Dict[str, Any]) -> None:
        mode = str(body.get("mode") or "paper").lower()
        order_id = int(body.get("order_id") or 0)
        if mode == "paper":
            res = STATE.paper.cancel_order(order_id)
            self._send_json(res)
            return
        product_id = int(body.get("product_id") or 0)
        res = STATE.delta.cancel_order(order_id, product_id)
        self._send_json(res, 200 if res.get("success") else 400)

    def _handle_close_position(self, body: Dict[str, Any]) -> None:
        mode = str(body.get("mode") or "paper").lower()
        symbol = str(body.get("symbol") or "BTCUSD").upper()
        if mode == "paper":
            pos_id = int(body.get("position_id") or 0)
            px = float(body.get("market_price") or STATE.last_prices.get(symbol) or 0)
            if px <= 0:
                tk = STATE.delta.get_ticker(symbol)
                px = float((tk.get("close") or tk.get("mark_price") or 0) if tk else 0)
            res = STATE.paper.close_position(pos_id, px)
            self._send_json(res)
            return

        # Live market close via reduce-only opposite side
        side = "sell" if str(body.get("side", "buy")).lower() == "buy" else "buy"
        size = abs(int(float(body.get("size") or 1)))
        res = STATE.delta.place_order(
            {
                "symbol": symbol,
                "product_id": body.get("product_id"),
                "side": side,
                "size": size,
                "order_type": "market_order",
            }
        )
        self._send_json(res, 200 if res.get("success") else 400)

    def _handle_update_position_tpsl(self, body: Dict[str, Any]) -> None:
        mode = str(body.get("mode") or "paper").lower()
        tp = body.get("take_profit")
        sl = body.get("stop_loss")
        tp_val = float(tp) if tp not in (None, "") else None
        sl_val = float(sl) if sl not in (None, "") else None
        clear_tp = bool(body.get("clear_tp", False))
        clear_sl = bool(body.get("clear_sl", False))

        if mode == "paper":
            pos_id = int(body.get("position_id") or 0)
            res = STATE.paper.update_position_tpsl(
                pos_id=pos_id,
                take_profit=tp_val,
                stop_loss=sl_val,
                clear_tp=clear_tp,
                clear_sl=clear_sl,
            )
            self._send_json(res, 200 if res.get("success") else 400)
            return

        if not STATE.delta.has_credentials:
            self._send_json({"success": False, "error": {"message": "API keys required for LIVE TP/SL update"}}, 401)
            return

        symbol = str(body.get("symbol") or "").upper()
        product_id = body.get("product_id")
        tp_oid = body.get("tp_order_id")
        sl_oid = body.get("sl_order_id")
        trigger = str(body.get("trigger_method") or "mark_price")

        # Handle clearing existing child order via cancel
        if clear_tp and tp_oid and product_id:
            STATE.delta.cancel_order(int(tp_oid), int(product_id))
        if clear_sl and sl_oid and product_id:
            STATE.delta.cancel_order(int(sl_oid), int(product_id))

        if tp_val is None and sl_val is None and (clear_tp or clear_sl):
            self._send_json({"success": True, "mode": "LIVE", "cleared": True})
            return

        res = STATE.delta.update_position_tpsl(
            symbol=symbol,
            product_id=int(product_id) if product_id else None,
            take_profit=tp_val,
            stop_loss=sl_val,
            tp_order_id=int(tp_oid) if tp_oid else None,
            sl_order_id=int(sl_oid) if sl_oid else None,
            trigger_method=trigger,
        )
        self._send_json(res, 200 if res.get("success") else 400)

    def _handle_modify_order(self, body: Dict[str, Any]) -> None:
        mode = str(body.get("mode") or "paper").lower()
        order_id = int(body.get("order_id") or 0)
        lp = body.get("limit_price")
        tp = body.get("take_profit")
        sl = body.get("stop_loss")
        lp_val = float(lp) if lp not in (None, "") else None
        tp_val = float(tp) if tp not in (None, "") else None
        sl_val = float(sl) if sl not in (None, "") else None

        if mode == "paper":
            res = STATE.paper.modify_order(
                order_id=order_id,
                limit_price=lp_val,
                take_profit=tp_val,
                stop_loss=sl_val,
            )
            self._send_json(res, 200 if res.get("success") else 400)
            return

        if not STATE.delta.has_credentials:
            self._send_json({"success": False, "error": {"message": "API keys required for LIVE order edit"}}, 401)
            return

        product_id = int(body.get("product_id") or 0)
        if lp_val is not None and tp_val is None and sl_val is None:
            res = STATE.delta.edit_order(
                {"id": order_id, "product_id": product_id, "limit_price": str(lp_val)}
            )
            self._send_json(res, 200 if res.get("success") else 400)
            return

        payload: Dict[str, Any] = {"id": order_id, "product_id": product_id}
        if tp_val is not None:
            payload["bracket_take_profit_price"] = str(tp_val)
        if sl_val is not None:
            payload["bracket_stop_loss_price"] = str(sl_val)
        res = STATE.delta.edit_bracket_order(payload)
        self._send_json(res, 200 if res.get("success") else 400)

    def _handle_set_leverage(self, body: Dict[str, Any]) -> None:
        mode = str(body.get("mode") or "paper").lower()
        symbol = str(body.get("symbol") or "").strip().upper()
        leverage = int(float(body.get("leverage") or 1))
        meta = STATE.delta.get_product_meta(symbol)
        max_lev = int(meta.get("max_leverage") or 200)
        if leverage < 1 or leverage > max_lev:
            self._send_json(
                {
                    "success": False,
                    "error": {
                        "code": "LEVERAGE_OUT_OF_RANGE",
                        "message": f"{symbol} allows leverage between 1x and {max_lev}x on Delta Exchange India.",
                    },
                },
                400,
            )
            return

        if mode != "live":
            self._send_json({"success": True, "mode": "PAPER", "symbol": symbol, "leverage": leverage, "max_leverage": max_lev})
            return

        if not STATE.delta.has_credentials:
            self._send_json({"success": False, "error": {"message": "API keys required for LIVE leverage update"}}, 401)
            return

        pid = body.get("product_id") or meta.get("id") or STATE.delta.resolve_product_id(symbol)
        if not pid:
            self._send_json({"success": False, "error": {"message": f"Unknown product_id for {symbol}"}}, 400)
            return

        res = STATE.delta.set_order_leverage(int(pid), leverage)
        self._send_json(res, 200 if res.get("success") else 400)

    def _serve_static(self, path: str) -> None:
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        target = (STATIC_DIR / rel).resolve()
        if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
            return
        ctype, _ = mimetypes.guess_type(str(target))
        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(data)


def _merge_live_candle(candles: List[Dict[str, Any]], live: Dict[str, Any]) -> List[Dict[str, Any]]:
    t = int(live["time"])
    # Delta WS sends microseconds for candle_start_time -> normalize to seconds
    if t > 10**12:
        t = t // 1_000_000
    elif t > 10**10:
        t = t // 1_000
    merged = {
        "time": t,
        "open": float(live["open"]),
        "high": float(live["high"]),
        "low": float(live["low"]),
        "close": float(live["close"]),
        "volume": float(live.get("volume") or 0.0),
    }
    if not candles:
        return [merged]
    if candles[-1]["time"] == t:
        candles[-1] = merged
    elif t > candles[-1]["time"]:
        candles.append(merged)
    return candles


def main() -> None:
    parser = argparse.ArgumentParser(description="Delta Exchange India Trading Terminal Server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default 8765)")
    args = parser.parse_args()

    httpd = ThreadingHTTPServer((args.host, args.port), TerminalHandler)
    if sys.platform == "darwin" and os.path.exists("/usr/bin/caffeinate"):
        try:
            subprocess.Popen(
                ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass
    STATE.start_algo_monitor()
    STATE.start_options_monitor()
    STATE.start_pure_algos_monitor()
    print(f"DELTA TRADING TERMINAL listening on http://{args.host}:{args.port} (Delta Exchange India Production)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
        httpd.server_close()


if __name__ == "__main__":
    main()
