# BTC Options Backtest Pipeline — Plan (`PLAN.md`)

Lean, stdlib-only Python 3.9 backtest pipeline for BTC **0 DTE** options (`00:30–13:30 IST`, `206` days: `2026-06-06 → 2026-12-28`) comparing **9 strategy variants** across **7 fixed leverage tiers** using existing cached Delta Exchange India data.

- **Strategies (9):** `long_call`, `short_call`, `long_put`, `short_put`, `bull_call_spread`, `bear_put_spread`, `bull_put_spread`, `bear_call_spread`, `short_strangle`
- **Leverage Tiers (7):** `1x`, `5x`, `10x`, `25x`, `50x`, `100x`, `200x`
- **Non-goal in this phase:** No scripts written, no `backtest/` directory created, no backtests executed yet.

---

## 1. Data Schema

### Existing Local Input Files
- **Primary options dataset:** `/Users/vaibhav/.gemini/antigravity/brain/5037c87d-0427-4403-beaf-21c385d4e859/scratch/straddle_0dte_1m.json` (`11.1 MB`, `206` days × `781` synchronized 1-minute ATM `MARK:C-BTC` + `MARK:P-BTC` bars = `160,886` ticks)
  - Day record: `{date, weekday, strike, spot_entry, csym, psym, series}`
  - Bar tuple: `[ts, c_open, c_close, p_open, p_close]`
- **Secondary cached datasets:**
  - `straddle_0dte_data.json` (`2.26 MB`, `206` days × `157` 5-minute bars) — used for `--fast` smoke runs
  - `delta_candles_cache.json` (`2.32 MB`, `BTCUSD` OHLCV `{time, open, high, low, close, volume}` across `5m`, `15m`, `1h`, `4h`; `1,800` bars each) — volatility/trend regime tagging
  - `raw_products_map.json` (`1.15 MB`, `1,371` Delta BTC option specs) — confirms `contract_value = 0.001`, `tick_size = 0.1`, `taker_commission_rate = 0.0001`

### Derived Causal 1-Minute Fields (100% Offline, Zero Network Calls)
- `tau_yr = (expiry_ts - ts) / 31536000.0` (settlement `12:00 UTC` on `date`)
- `F_syn = strike + c_close - p_close` (exact 0 DTE put-call parity synthetic underlying)
- `iv_atm`: Black-Scholes Newton-Raphson implied volatility inverted from `c_close + p_close` at `(F_syn, strike, tau_yr, r=0)`
- **ATM legs** (`long_call`, `short_call`, `long_put`, `short_put`): use real Delta `c_close` / `p_close` directly (zero model error)
- **OTM legs** (`±1%` / `±2%` wings on `$200` strike grid for vertical spreads & short strangles): priced offline via BS `(F_syn, K_otm, tau_yr, iv_atm)` with optional smile wing bump (`--smile-k`, default `0.0`); optional `--fetch-otm` extension can later cache real Delta `MARK:` OTM candles in the same day/series schema

### Output Schemas (`backtest/results/`)
- **`trades.csv`:**
  `strategy, side, legs, leverage, eff_leverage, date, strike_desc, lots, posted_margin_usd, entry_px, exit_px, exit_reason, hold_mins, gross_usd, fee_gst_usd, slip_usd, liq_fee_usd, net_usd, eq_after_usd`
- **`summary.csv` & `summary.json`:** per `(strategy, leverage)` row:
  `trades, skipped, winners, losers, win_rate_pct, tp_cnt, sl_cnt, time_cnt, liq_cnt, gross_usd, fee_gst_usd, slip_usd, liq_fee_usd, net_usd, profit_factor, max_dd_usd, max_dd_pct, avg_lots, sharpe_daily`

---

## 2. Fee, Slippage, Margin & Liquidation Assumptions (Delta Exchange India)

- **Contract spec:** `contract_value = 0.001 BTC/lot`, `tick_size = 0.1`, integer lots (`>= 1`; skip day if `avail < req_per_lot`)
- **Taker commission + 18% GST:** per active leg, per side:
  `min(taker_rate * spot * 0.001, prem_cap * leg_px * 0.001) * 1.18`
  - Baseline (live Delta spec): `taker_rate = 0.0001`, `prem_cap = 0.035`
  - Conservative sensitivity: `taker_rate = 0.00015`, `prem_cap = 0.10`
- **Bid-ask slippage (market orders):** `0.4%` per side (`0.8%` RT) on traded leg premium, floored at `1 tick` (`$0.10/BTC` per leg per side); sensitivity also runs `0%` mark-to-mark
- **Leverage & margin semantics** across `L ∈ {1, 5, 10, 25, 50, 100, 200}`:
  - **Long debit strategies** (`long_call`, `long_put`, `bull_call_spread`, `bear_put_spread`): Delta India requires `100%` debit upfront (`eff_leverage = 1x`); tiers `>1x` are flagged `N/A (1x exchange cap)` — no synthetic margin borrowing
  - **Short undefined-risk** (`short_call`, `short_put`, `short_strangle`): isolated margin/lot = `short_legs * (spot * 0.001 / L) + sum(short_leg_prem * 0.001)` (`+ 2%` buffer + est. RT fee for lot sizing)
  - **Credit vertical spreads** (`bull_put_spread`, `bear_call_spread`): default isolated margin/lot = `min(short_leg_margin_at_L, max_loss_per_lot)` where `max_loss_per_lot = (|K_short - K_long| - net_credit) * 0.001`; conservative `--no-spread-offset` mode also supported
- **Liquidation (isolated margin, checked every 1-minute close *before* SL):**
  - `equity_t = posted_margin + unrealized_pnl_t - entry_fee_gst`
  - `MM_t = 0.50 * sum(notional_short / L)` (floored at `0.25%` of short notional per short leg) + adverse mark-to-market liability beyond entry credit
  - Trigger: `equity_t <= MM_t` → `exit_reason = LIQUIDATED`, force-close at bar mark + `0.50%` short-notional liquidation penalty × `1.18` GST; isolated position equity floored at `$0.00`
- **Exit & capital configs:**
  - Capital: default fixed `$15/day` (non-compounding) + optional `--compounding` mode
  - Exits: evaluates both hold-to-`13:30 IST` (no TP/SL) and `40% TP / 30% SL` (premium-based)

---

## 3. Exact Scripts to Write (`backtest/`, Pure Python 3.9 Stdlib)

1. `backtest/data_loader.py` (~140 LOC) — Load `straddle_0dte_1m.json` / `5m`, compute put-call parity `F_syn(t)`, invert `iv_atm(t)` via Newton-Raphson, provide stdlib Black-Scholes pricer for OTM wings, validate monotonic timestamps & non-negative marks.
2. `backtest/strategies.py` (~180 LOC) — Registry of all 9 strategies, `00:30 IST` strike selection (`$200` grid), bar-by-bar combined leg valuation, and per-lot margin / max-loss formulas.
3. `backtest/engine.py` (~220 LOC) — Causal 1-minute simulator: integer lot sizing, isolated equity & liquidation-before-SL check, TP/SL/Time exits, fee+GST+slippage accounting, fixed & compounding equity curves.
4. `backtest/run_matrix.py` (~150 LOC) — CLI runner executing the `9 × 7` strategy-by-leverage matrix, writing `backtest/results/{summary.csv,summary.json,trades.csv}` and printing a compact terminal summary table.
5. `backtest/test_backtest.py` (~160 LOC) — Automated unit, invariant, causality, and benchmark reconciliation tests.

---

## 4. Verifiable Pass Criteria

- **Zero external dependencies & clean compile:** `python3 -m py_compile backtest/*.py` exits `0` using stock Python 3.9 stdlib only.
- **Test suite (`python3 backtest/test_backtest.py`) passes all checks:**
  - Put-call parity residual `|(C - P) - (F_syn - K)| < 1e-6` and BS ATM round-trip `|BS(F_syn, K, tau, iv_atm) - mark| < 0.05` on `>= 99.5%` of bars.
  - Exact per-trade accounting identity: `abs((gross_usd - fee_gst_usd - slip_usd - liq_fee_usd) - net_usd) < 1e-6`.
  - Zero negative isolated equity (`eq_after_usd >= 0.0`) and `eff_leverage == 1` enforced on all debit strategies.
  - Monotonic liquidation rate across leverage: for each short strategy, `liq_cnt(200x) >= liq_cnt(100x) >= ... >= liq_cnt(1x)`.
  - Strict causality: truncating bars after `t` yields identical fills/decisions through `t`.
  - Benchmark reconciliation: ATM `short_call + short_put` (`200x`, `40% TP / 30% SL`, `$15` fixed) matches `N=206`, `W/L=98/108` (`47.6%`), `Gross=-$18.68 ± $0.50`, `Fees=$54.30 ± $0.50`.
- **Matrix execution (`python3 backtest/run_matrix.py`):** completes all `9 × 7` cells across `206` days in `< 15s`, produces non-empty `summary.csv`, `summary.json`, and `trades.csv` with zero `NaN` / `Inf` values.
