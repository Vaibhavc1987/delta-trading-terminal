# Delta Trading Terminal — Bloomberg-Style Dashboard (India Production)

Real-time setup scanner, multi-symbol screener, backtester, and bracket-order execution terminal connected directly to **Delta Exchange India Production** (`https://api.india.delta.exchange` & `wss://socket.india.delta.exchange`).

## Quick Start

```bash
cd /Users/vaibhav/.gemini/antigravity/scratch/delta-harmonic-terminal
python3 server.py --port 8765
```

Open `http://127.0.0.1:8765` in your browser. Zero external Python or Node dependencies required.

## Core Capabilities
- **SFC 3 Base Engine (`sfc_engine.py`)**:
  - Bullish setup: Prev candle (`C0`) bullish, `C1` bullish, `C1.close > C2.close`, `C3.close < C2.open` → Enter at `C4.open` with `SL = C2.low` and dynamic `R:R` targets.
  - Bearish setup: Exact reverse (`C0` bearish, `C1` bearish, `C1.close < C2.close`, `C3.close > C2.open` → Enter at `C4.open` with `SL = C2.high`).
- **Flexible N-Bar Range Breakout Engine & Screener (`breakout_engine.py`)**:
  - Flexible `N` formation candles (`2..50`, default `3`), entering Long when Candle `N+1` High breaks the `N`-candle High (`SL = N`-candle Low) and Short in exact reverse, with dynamic `R:R` targets.
  - Includes formation filter blocking Long on all-bullish formation bars and blocking Short on all-bearish formation bars.
- **Server-Side 3-Second Algo Engine (`F3 ALGO`)**:
  - Independent per-chart, per-strategy (`SFC 3 BASE` / `N-BAR BRK`) auto-execution with live strategy-pill armed indicators, `% of Available Funds` contract sizing, immutable candle-timestamp deduplication, and `PAPER` / `LIVE INDIA PROD` modes.
- **Fee-Aware Backtest Reality Bar**:
  - `BACKTEST` blotter tab reports Gross %, estimated Maker (`0.04% RT`), estimated Delta India Taker (`0.10% RT`), Taker Profit Factor, and median stop-loss width across all 3 strategies.
- **Interactive Multi-Chart & Bracket OMS**:
  - Instant timeframe switching (`1m` to `1w`), live WebSocket candles/tickers, multi-symbol `F2 SCANNER`, and draggable chart Entry/SL/TP overlays.
