"""
Delta Exchange MCP (Model Context Protocol) Bridge.
Supports both:
  1. Remote Streamable HTTP / SSE MCP server (e.g., https://mcp.delta.exchange/mcp or custom URL)
  2. Local Stdio MCP subprocess (e.g., `uvx delta-exchange-mcp` with DELTA_ENVIRONMENT=india_prod)

Provides dynamic MCP tool discovery (`tools/list`), tool execution (`tools/call`),
candle/ticker/order routing, and full JSON-RPC trace logging for the Bloomberg terminal.
"""

from __future__ import annotations

import json
import os
import shutil
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_REMOTE_MCP_URL = "https://mcp.delta.exchange/mcp"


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


class DeltaMCPBridge:
    def __init__(
        self,
        transport: str = "http",
        remote_url: str = DEFAULT_REMOTE_MCP_URL,
        stdio_command: str = "uvx",
        stdio_args: Optional[List[str]] = None,
        environment: str = "india_prod",
    ):
        self.transport = transport  # "http" | "stdio"
        self.remote_url = remote_url
        self.stdio_command = stdio_command
        self.stdio_args = stdio_args if stdio_args is not None else ["delta-exchange-mcp"]
        self.environment = environment

        self.api_key = ""
        self.api_secret = ""

        self._lock = threading.Lock()
        self._rpc_id = 1
        self._session_id: Optional[str] = None
        self._proc: Optional[subprocess.Popen] = None
        self._connected = False
        self._last_error: Optional[str] = None
        self._server_info: Dict[str, Any] = {}
        self._tools: List[Dict[str, Any]] = []
        self._ssl_ctx = _build_ssl_context()
        self.trace_log: List[Dict[str, Any]] = []

    def configure(
        self,
        transport: Optional[str] = None,
        remote_url: Optional[str] = None,
        stdio_command: Optional[str] = None,
        stdio_args: Optional[List[str]] = None,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
    ) -> None:
        with self._lock:
            changed = False
            if transport and transport != self.transport:
                self.transport = transport
                changed = True
            if remote_url and remote_url != self.remote_url:
                self.remote_url = remote_url.strip()
                changed = True
            if stdio_command and stdio_command != self.stdio_command:
                self.stdio_command = stdio_command.strip()
                changed = True
            if stdio_args is not None:
                self.stdio_args = stdio_args
                changed = True
            if api_key is not None:
                self.api_key = api_key.strip()
                changed = True
            if api_secret is not None:
                self.api_secret = api_secret.strip()
                changed = True
            if changed:
                self._disconnect_locked()

    def _disconnect_locked(self) -> None:
        self._connected = False
        self._session_id = None
        self._tools = []
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    def _next_id(self) -> int:
        self._rpc_id += 1
        return self._rpc_id

    def _log(self, method: str, detail: str, latency_ms: float, ok: bool, note: str = "") -> None:
        entry = {
            "ts": int(time.time() * 1000),
            "source": f"DELTA_MCP_{self.transport.upper()}",
            "method": method,
            "endpoint": detail,
            "status": 200 if ok else 500,
            "latency_ms": round(latency_ms, 1),
            "ok": ok,
            "note": note,
        }
        self.trace_log.insert(0, entry)
        if len(self.trace_log) > 120:
            del self.trace_log[120:]

    def status(self) -> Dict[str, Any]:
        with self._lock:
            uvx_path = shutil.which(self.stdio_command)
            return {
                "connected": self._connected,
                "transport": self.transport,
                "environment": self.environment,
                "remote_url": self.remote_url,
                "stdio_command": self.stdio_command,
                "stdio_args": self.stdio_args,
                "stdio_available": bool(uvx_path),
                "stdio_binary": uvx_path,
                "server_info": self._server_info,
                "tools_count": len(self._tools),
                "tools": [
                    {
                        "name": t.get("name"),
                        "description": (t.get("description") or "")[:140],
                    }
                    for t in self._tools
                ],
                "last_error": self._last_error,
                "config_snippet": {
                    "mcpServers": {
                        "delta-exchange": {
                            "command": self.stdio_command,
                            "args": self.stdio_args,
                            "env": {
                                "DELTA_ENVIRONMENT": self.environment,
                                "DELTA_API_KEY": "<YOUR_INDIA_PROD_API_KEY>",
                                "DELTA_API_SECRET": "<YOUR_INDIA_PROD_API_SECRET>",
                            },
                        }
                    }
                },
            }

    def connect(self) -> Dict[str, Any]:
        with self._lock:
            self._disconnect_locked()
            self._last_error = None
            t0 = time.time()
            try:
                if self.transport == "stdio":
                    self._start_stdio_locked()
                init_resp = self._rpc_locked(
                    "initialize",
                    {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "delta-trading-terminal", "version": "1.0.0"},
                    },
                )
                if "error" in init_resp:
                    raise RuntimeError(str(init_resp["error"]))

                result = init_resp.get("result") or {}
                self._server_info = result.get("serverInfo") or {"name": "delta-exchange-mcp"}

                # Send initialized notification
                self._notify_locked("notifications/initialized", {})

                # Discover tools
                tools_resp = self._rpc_locked("tools/list", {})
                if "result" in tools_resp:
                    self._tools = tools_resp["result"].get("tools") or []

                self._connected = True
                self._log("initialize", self.remote_url if self.transport == "http" else self.stdio_command, (time.time() - t0) * 1000.0, True, f"{len(self._tools)} tools")
                return {"success": True, "status": self.status()}
            except Exception as exc:
                self._last_error = str(exc)
                self._connected = False
                self._log("initialize", self.remote_url if self.transport == "http" else self.stdio_command, (time.time() - t0) * 1000.0, False, str(exc))
                return {"success": False, "error": str(exc), "status": self.status()}

    def _start_stdio_locked(self) -> None:
        binary = shutil.which(self.stdio_command)
        if not binary:
            raise FileNotFoundError(
                f"'{self.stdio_command}' binary not found on PATH. Install uv (`curl -LsSf https://astral.sh/uv/install.sh | sh`) or switch MCP transport to Streamable HTTP."
            )
        env = os.environ.copy()
        env["DELTA_ENVIRONMENT"] = self.environment
        if self.api_key:
            env["DELTA_API_KEY"] = self.api_key
        if self.api_secret:
            env["DELTA_API_SECRET"] = self.api_secret

        self._proc = subprocess.Popen(
            [binary, *self.stdio_args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
            bufsize=1,
        )

    def _rpc_locked(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        req_id = self._next_id()
        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params,
        }
        if self.transport == "stdio":
            if self._proc is None or self._proc.stdin is None or self._proc.stdout is None:
                raise RuntimeError("MCP stdio process is not running")
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()
            deadline = time.time() + 12.0
            while time.time() < deadline:
                line = self._proc.stdout.readline()
                if not line:
                    err_out = ""
                    if self._proc.stderr:
                        try:
                            err_out = self._proc.stderr.read()
                        except Exception:
                            pass
                    raise RuntimeError(f"MCP stdio closed unexpectedly. {err_out[:300]}")
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                    if msg.get("id") == req_id:
                        return msg
                except json.JSONDecodeError:
                    continue
            raise TimeoutError(f"MCP stdio timeout waiting for {method}")

        # Streamable HTTP / SSE transport
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "DeltaTerminal/1.0",
        }
        if self._session_id:
            headers["mcp-session-id"] = self._session_id
        if self.api_key:
            headers["x-delta-api-key"] = self.api_key
        if self.api_secret:
            headers["x-delta-api-secret"] = self.api_secret

        req = urllib.request.Request(self.remote_url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=12.0, context=self._ssl_ctx) as resp:
            sid = resp.headers.get("mcp-session-id")
            if sid:
                self._session_id = sid
            ctype = (resp.headers.get("Content-Type") or "").lower()
            raw = resp.read().decode("utf-8")
            if "text/event-stream" in ctype:
                return _parse_sse_jsonrpc(raw, req_id)
            return json.loads(raw)

    def _notify_locked(self, method: str, params: Dict[str, Any]) -> None:
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        try:
            if self.transport == "stdio" and self._proc and self._proc.stdin:
                self._proc.stdin.write(json.dumps(payload) + "\n")
                self._proc.stdin.flush()
            elif self.transport == "http":
                headers = {
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                }
                if self._session_id:
                    headers["mcp-session-id"] = self._session_id
                req = urllib.request.Request(
                    self.remote_url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5.0, context=self._ssl_ctx):
                    pass
        except Exception:
            pass

    def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        t0 = time.time()
        with self._lock:
            if not self._connected:
                return {"success": False, "error": "MCP bridge is not connected"}
            try:
                resp = self._rpc_locked(
                    "tools/call",
                    {"name": tool_name, "arguments": arguments},
                )
                latency = (time.time() - t0) * 1000.0
                if "error" in resp:
                    self._log("tools/call", tool_name, latency, False, str(resp["error"]))
                    return {"success": False, "error": resp["error"]}
                result = resp.get("result") or {}
                extracted = _extract_mcp_content(result)
                self._log("tools/call", tool_name, latency, True)
                return {"success": True, "result": extracted, "raw": result}
            except Exception as exc:
                latency = (time.time() - t0) * 1000.0
                self._log("tools/call", tool_name, latency, False, str(exc))
                return {"success": False, "error": str(exc)}

    def find_tool(self, keywords: List[str]) -> Optional[str]:
        with self._lock:
            for t in self._tools:
                name = (t.get("name") or "").lower()
                if all(kw in name for kw in keywords):
                    return t.get("name")
            for t in self._tools:
                name = (t.get("name") or "").lower()
                if any(kw in name for kw in keywords):
                    return t.get("name")
        return None

    def fetch_candles_via_mcp(
        self, symbol: str, resolution: str, start_ts: int, end_ts: int
    ) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
        if not self._connected:
            return None, "MCP bridge disconnected"
        tool = self.find_tool(["candle"]) or self.find_tool(["ohlc"]) or self.find_tool(["history"])
        if not tool:
            return None, "No candle tool exposed by connected MCP server"
        res = self.call_tool(
            tool,
            {
                "symbol": symbol,
                "resolution": resolution,
                "start": start_ts,
                "end": end_ts,
            },
        )
        if not res.get("success"):
            return None, str(res.get("error"))
        data = res.get("result")
        rows = data.get("result") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            return None, "Unexpected candle structure returned by MCP tool"
        candles = []
        for c in rows:
            if isinstance(c, dict) and "close" in c:
                candles.append(
                    {
                        "time": int(c.get("time") or c.get("timestamp") or 0),
                        "open": float(c["open"]),
                        "high": float(c["high"]),
                        "low": float(c["low"]),
                        "close": float(c["close"]),
                        "volume": float(c.get("volume") or 0.0),
                    }
                )
        candles.sort(key=lambda x: x["time"])
        return candles, None

    def place_order_via_mcp(self, order_req: Dict[str, Any]) -> Dict[str, Any]:
        if not self._connected:
            return {"success": False, "error": "MCP bridge disconnected"}
        tool = self.find_tool(["place", "order"]) or self.find_tool(["create", "order"])
        if not tool:
            return {"success": False, "error": "No order placement tool exposed by connected MCP server"}
        return self.call_tool(tool, order_req)


def _parse_sse_jsonrpc(raw: str, req_id: int) -> Dict[str, Any]:
    last_obj: Dict[str, Any] = {}
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            chunk = line[5:].strip()
            if not chunk or chunk == "[DONE]":
                continue
            try:
                obj = json.loads(chunk)
                last_obj = obj
                if obj.get("id") == req_id:
                    return obj
            except json.JSONDecodeError:
                continue
    return last_obj


def _extract_mcp_content(result: Dict[str, Any]) -> Any:
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                txt = item.get("text", "")
                try:
                    return json.loads(txt)
                except json.JSONDecodeError:
                    return txt
    return result
