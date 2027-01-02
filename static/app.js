/**
 * DELTA TRADING TERMINAL — Main Client Controller
 * - Real-time Delta Exchange India Production WebSocket (wss://socket.india.delta.exchange)
 * - Live Symbol Search + Multi-Symbol Market Screener (SFC 3 Base & Flexible N-Bar Breakout)
 * - Instant Timeframe Switching (1m..1w) + Real-time Incremental Rescanning
 * - Order Execution Ticket (Buy/Sell + Market/Limit + Bracket SL & Target) for PAPER & LIVE INDIA PROD
 * - Dual Data & Execution Support: Direct Delta API + Delta Exchange MCP Bridge
 */
(function () {
  const WS_URL = "wss://socket.india.delta.exchange";

  const DEFAULT_SFC_CONFIG = {
    bull_on: true,
    bear_on: true,
    inc_on: true,
    rr_ratio: 2.0,
    rr_t2_ratio: 3.0,
    sl_buffer_pct: 0.0,
    strict_gap: false,
    max_hold_bars: 48,
  };

  function loadSavedSfcConfig() {
    try {
      const raw = localStorage.getItem("delta_sfc_config");
      if (raw) {
        const parsed = JSON.parse(raw);
        // One-time migration to exact Candle 2 Low/High SL (0% buffer default)
        if (localStorage.getItem("delta_sfc_rule_ver") !== "v2_c2sl") {
          localStorage.setItem("delta_sfc_rule_ver", "v2_c2sl");
          if (Number(parsed.sl_buffer_pct) === 0.05) {
            parsed.sl_buffer_pct = 0.0;
            localStorage.setItem("delta_sfc_config", JSON.stringify({ ...DEFAULT_SFC_CONFIG, ...parsed }));
          }
        }
        return { ...DEFAULT_SFC_CONFIG, ...parsed };
      }
    } catch (_) {}
    return { ...DEFAULT_SFC_CONFIG };
  }

  const DEFAULT_BREAKOUT_CONFIG = {
    lookback_candles: 3,
    bull_on: true,
    bear_on: true,
    inc_on: true,
    rr_ratio: 2.0,
    rr_t2_ratio: 3.0,
    sl_buffer_pct: 0.0,
    max_hold_bars: 48,
  };

  function loadSavedBreakoutConfig() {
    try {
      const raw = localStorage.getItem("delta_breakout_config");
      if (raw) {
        const parsed = JSON.parse(raw);
        return { ...DEFAULT_BREAKOUT_CONFIG, ...parsed };
      }
    } catch (_) {}
    return { ...DEFAULT_BREAKOUT_CONFIG };
  }

  function loadSavedModel() {
    const m = localStorage.getItem("delta_setup_model");
    if (m === "breakout") return m;
    if (m !== "sfc3") {
      try {
        localStorage.setItem("delta_setup_model", "sfc3");
      } catch (_) {}
    }
    return "sfc3";
  }

  const ALL_MODELS = ["sfc3", "breakout"];

  function emptyChartAutoByModel() {
    return {
      sfc3: [false, false, false, false],
      breakout: [false, false, false, false],
    };
  }

  const DEFAULT_ALGO_CONFIG = {
    enabled: false, // Always boots disabled on page reload for safety
    fundPct: 10,
    modelScope: "active", // "active" | "sfc3" | "breakout"
    sfcTrigger: "c4_open", // "c4_open" | "c4_direction"
    orderType: "market_order", // "market_order" | "limit_order"
    targetSlot: "t1", // "t1" | "t2"
    dirFilter: "both", // "both" | "long" | "short"
    maxPositions: 3,
    onePerSymbol: true,
    leverage: null, // null = follow active scrip/Order Pad leverage
    leverageBySymbol: {},
    chartAutoByModel: emptyChartAutoByModel(),
  };

  function loadSavedAlgoConfig() {
    try {
      const raw = localStorage.getItem("delta_algo_config");
      if (raw) {
        const parsed = JSON.parse(raw);
        const byModel = emptyChartAutoByModel();
        if (parsed.chartAutoByModel && typeof parsed.chartAutoByModel === "object") {
          for (const m of ALL_MODELS) {
            const arr = parsed.chartAutoByModel[m];
            if (Array.isArray(arr) && arr.length === 4) {
              byModel[m] = arr.map((v) => !!v);
            }
          }
        }
        const levBySym =
          parsed.leverageBySymbol && typeof parsed.leverageBySymbol === "object" && !Array.isArray(parsed.leverageBySymbol)
            ? { ...parsed.leverageBySymbol }
            : {};
        return {
          ...DEFAULT_ALGO_CONFIG,
          ...parsed,
          enabled: false, // Never auto-arm on cold reload
          modelScope: "active", // Per-chart independent model toggles are authoritative
          leverage: Number(parsed.leverage) >= 1 ? Math.round(Number(parsed.leverage)) : null,
          leverageBySymbol: levBySym,
          chartAutoByModel: byModel,
        };
      }
    } catch (_) {}
    return { ...DEFAULT_ALGO_CONFIG, leverageBySymbol: {}, chartAutoByModel: emptyChartAutoByModel() };
  }

  function isPaneModelAuto(paneIdx, model = state.model) {
    return !!(state.algo?.chartAutoByModel?.[model]?.[paneIdx]);
  }

  function setPaneModelAuto(paneIdx, model, val) {
    if (!state.algo.chartAutoByModel) state.algo.chartAutoByModel = emptyChartAutoByModel();
    if (!state.algo.chartAutoByModel[model]) state.algo.chartAutoByModel[model] = [false, false, false, false];
    state.algo.chartAutoByModel[model][paneIdx] = !!val;
  }

  function hasAnyArmedChart() {
    for (const m of ALL_MODELS) {
      const arr = state.algo?.chartAutoByModel?.[m] || [];
      for (let i = 0; i < state.layoutCount; i++) {
        if (arr[i]) return true;
      }
    }
    return false;
  }

  function modelShortTag(m) {
    if (m === "breakout") return "BRK";
    return "SFC3";
  }

  function loadSavedCrossLock() {
    try {
      const v = localStorage.getItem("delta_cross_strategy_lock");
      return v === "allow_both" ? "allow_both" : "lock";
    } catch (_) {
      return "lock";
    }
  }

  function saveAlgoConfig() {
    try {
      const toSave = { ...state.algo, enabled: false };
      localStorage.setItem("delta_algo_config", JSON.stringify(toSave));
    } catch (_) {}
  }

  const state = {
    symbol: "BTCUSD",
    resolution: "15m",
    model: loadSavedModel(), // "sfc3" | "breakout"
    wlModel: loadSavedModel(),
    ticketSymbol: null,
    overlayMode: "selected",
    futDrawMode: null, // null | "trendline" | "long_pos" | "short_pos"
    bridgeMode: "auto", // "auto" | "direct" | "mcp"
    execMode: "paper",  // "paper" | "live"
    side: "buy",
    candles: [],
    analysis: null,
    ticker: null,
    productMeta: null,
    selectedPattern: null,
    positions: [],
    openOrders: [],
    orderHistory: [],
    balanceSummary: null,
    showTradeOverlays: true,
    editingPosition: null,
    orderBookView: "open",
    symbolFilterType: "all",
    symbolSearchTimer: null,
    hasCredentials: false,
    mcpConnected: false,
    ws: null,
    wsReconnectTimer: null,
    rescanDebounceTimer: null,
    pendingLiveOrder: null,
    candleLimit: 500,
    layoutCount: 1,
    activePaneIdx: 0,
    panes: [
      { index: 0, canvasId: "terminalChart", symbol: "BTCUSD", resolution: "15m", candles: [], candlesSymRes: "", scanSeq: 0, analysis: null, ticker: null, productMeta: null, selectedPattern: null, chart: null, loaded: false, rescanTimer: null, algoSeenIds: new Set(), algoBaselineKey: "", lastWsCandleTs: 0 },
      { index: 1, canvasId: "terminalChart1", symbol: "ETHUSD", resolution: "15m", candles: [], candlesSymRes: "", scanSeq: 0, analysis: null, ticker: null, productMeta: null, selectedPattern: null, chart: null, loaded: false, rescanTimer: null, algoSeenIds: new Set(), algoBaselineKey: "", lastWsCandleTs: 0 },
      { index: 2, canvasId: "terminalChart2", symbol: "SOLUSD", resolution: "15m", candles: [], candlesSymRes: "", scanSeq: 0, analysis: null, ticker: null, productMeta: null, selectedPattern: null, chart: null, loaded: false, rescanTimer: null, algoSeenIds: new Set(), algoBaselineKey: "", lastWsCandleTs: 0 },
      { index: 3, canvasId: "terminalChart3", symbol: "DOGEUSD", resolution: "15m", candles: [], candlesSymRes: "", scanSeq: 0, analysis: null, ticker: null, productMeta: null, selectedPattern: null, chart: null, loaded: false, rescanTimer: null, algoSeenIds: new Set(), algoBaselineKey: "", lastWsCandleTs: 0 },
    ],
    sfcConfig: loadSavedSfcConfig(),
    breakoutConfig: loadSavedBreakoutConfig(),
    algo: loadSavedAlgoConfig(),
    crossStrategyLock: loadSavedCrossLock(),
    algoServerStatus: { running: false, last_tick_ts: 0, last_summary: "IDLE", executed_count: 0 },
    lastKnownAlgoExecCount: null,
    activeView: (() => {
      const v = localStorage.getItem("delta_active_view");
      return (v === "options" || v === "pure_algos" || v === "chain") ? v : "futures";
    })(),
    opt: {
      underlying: "BTC",
      strategyType: "straddle",
      side: "buy",
      expiryBucket: "0dte",
      settlementTime: "",
      chain: null,
      callSymbol: "",
      putSymbol: "",
      callStrike: 0,
      putStrike: 0,
      statusSnap: null,
      availBalance: 0,
      pendingLivePayload: null,
      lastTrancheCount: 0,
      lastStatus: "IDLE",
      lastCycleNo: 1,
      chainSeq: 0,
      autoRefreshEnabled: true,
      autoRefreshSec: 15,
      autoReenter: true,
      otmPct: 0,
      manualStrikePinned: false,
      lastChainSyncTime: "",
      liveSettingsTimer: null,
      priceSource: "bid_ask", // "bid_ask" | "ltp"
      leverage: 100,
      maxLeverage: 200,
      wingPct: 2,
      ratioMult: 2,
      multiLegs: [],
      dualScheduleEnabled: false,
      dualSessions: null,
      autoResumeNextSession: true,
      analyticsTab: "pnl",
      analyticsMode: "active",
      analyticsLotsMult: null,
      runEditPriceSource: "bid_ask",
      runEditCycleNo: null,
      sessionSlsTimer: null,
    },
    quickChart: {
      layoutCount: 2,
      activePaneIdx: 0,
      drawMode: null, // null | "trendline" | "long_pos" | "short_pos"
      drawColor: "#f5a623",
      drawWidth: 2,
      inited: false,
      ws: null,
      reconnectTimer: null,
      panes: [
        { symbol: "BTCUSD", candleSym: "BTCUSD", resolution: "5m", chart: null, candles: [], seq: 0, searchTimer: null, loaded: false },
        { symbol: "ETHUSD", candleSym: "ETHUSD", resolution: "15m", chart: null, candles: [], seq: 0, searchTimer: null, loaded: false },
        { symbol: "SOLUSD", candleSym: "SOLUSD", resolution: "1h", chart: null, candles: [], seq: 0, searchTimer: null, loaded: false },
        { symbol: "XRPUSD", candleSym: "XRPUSD", resolution: "4h", chart: null, candles: [], seq: 0, searchTimer: null, loaded: false },
      ],
    },
    config: {
      bull_on: true,
      bear_on: true,
      inc_on: true,
      use_lookback: false,
      lookback_bars: 200,
    },
  };

  let chart = null;

  // =========================================================================
  // INITIALIZATION
  // =========================================================================
  document.addEventListener("DOMContentLoaded", async () => {
    // Initialize all 4 independent TerminalChart instances
    loadMaIndicators();
    state.panes.forEach((pane) => {
      const canvas = document.getElementById(pane.canvasId);
      if (!canvas) return;
      pane.chart = new window.TerminalChart(
        canvas,
        (c) => {
          if (pane.index === state.activePaneIdx) updateOhlcHud(c);
        },
        handleChartLineDragged,
        (isAuto) => {
          if (pane.index === state.activePaneIdx) {
            const autoBtn = document.getElementById("btnYAuto");
            if (autoBtn) autoBtn.classList.toggle("active-toggle", !!isAuto);
          }
        },
        (vp) => {},
        handleChartLineClose
      );
      pane.chart.setMovingAverages(state.maIndicators);
      pane.chart.setSupertrends(state.supertrends || []);
      pane.chart.setVwaps(state.vwaps || []);
      pane.chart.setVolumeProfiles(state.volumeProfiles || []);
      pane.chart.setDrawStyle({ color: state.quickChart.drawColor || "#f5a623", width: state.quickChart.drawWidth || 2 });
      pane.chart.setDrawingCallbacks({
        onDrawingsChange: (lines) => {
          saveQuickChartTrendlinesForSymbol(pane.symbol, lines);
          syncSymbolDrawingsAcrossCharts(pane.symbol, pane.chart);
          syncFutDrawToolbar();
        },
        onPositionDrawingsChange: (positions) => {
          savePositionDrawingsForSymbol(pane.symbol, positions);
          syncSymbolDrawingsAcrossCharts(pane.symbol, pane.chart);
          syncFutDrawToolbar();
        },
        onDrawingSelect: (sel) => {
          if (sel) {
            state.panes.forEach((other) => {
              if (other.index !== pane.index && other.chart?.hasSelectedDrawing?.()) {
                other.chart.selectTrendline(null);
                other.chart.selectPositionDrawing(null);
              }
            });
          }
          syncFutDrawToolbar();
        },
        onDrawModeChange: (mode) => {
          setFutDrawMode(mode);
        },
      });
    });
    chart = state.panes[0].chart;
    syncMaIndicatorsToCharts();

    initVerticalSplitResizer();
    bindUI();
    syncSfcControlsFromState();
    syncBreakoutControlsFromState();
    syncCrossLockUI();
    syncAlgoUI();
    setActiveModel(state.model, false);
    syncMaIndicatorsToCharts();
    await loadHealth();
    await loadCrossLockSetting();
    await hydrateAlgoStatusFromServer(true);
    syncAlgoUI();

    const savedLayout = Math.max(1, Math.min(4, Number(localStorage.getItem("delta_chart_layout") || 1)));
    if (savedLayout > 1) {
      await setLayoutCount(savedLayout, false);
    }
    await scanPane(0, state.panes[0].symbol, state.panes[0].resolution);
    if (savedLayout > 1) {
      for (let i = 1; i < savedLayout; i++) {
        scanPane(i, state.panes[i].symbol, state.panes[i].resolution);
      }
    }

    connectDeltaWS();
    refreshAccount();
    refreshLogs();
    setInterval(refreshAccount, 5000);
    setInterval(() => hydrateAlgoStatusFromServer(false), 5000);
    setInterval(pollArmedAlgoPanes, 8000);
    setInterval(() => {
      const optVisible = state.activeView === "options";
      if (optVisible || state.opt.statusSnap?.running || (state.opt.statusSnap?.metrics?.total_lots || 0) > 0) {
        pollOptionsStrategyStatus(false);
      }
    }, 2500);
    // 1-second tick for 15-second live Options Chain & Strike Auto-Refresh
    setInterval(() => {
      if (state.activeView !== "options" || !state.opt.autoRefreshEnabled) return;
      state.opt.autoRefreshSec -= 1;
      if (state.opt.autoRefreshSec <= 0) {
        state.opt.autoRefreshSec = 15;
        // Always calibrate Panel 1 strikes to prevailing live Spot unless user manually pinned a custom strike
        const dynamicShift = !state.opt.manualStrikePinned;
        loadOptionsChain(dynamicShift, true);
      }
      renderOptionsAutoRefreshBtn();
    }, 1000);
    pollOptionsStrategyStatus(true);
    pollPureAlgosStatus(false);
    setActiveView(state.activeView, false);
  });

  async function apiGet(url) {
    const res = await fetch(url);
    return res.json();
  }

  async function apiPost(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    return res.json();
  }

  async function loadHealth() {
    try {
      const h = await apiGet("/api/health");
      state.hasCredentials = !!h.has_credentials;
      state.mcpConnected = !!(h.mcp && h.mcp.connected);
      if (state.hasCredentials) {
        state.execMode = "live";
        document.querySelectorAll(".em-btn").forEach((b) => {
          b.classList.toggle("active", b.dataset.mode === "live");
        });
        document.getElementById("liveWarningBar").classList.remove("hidden");
        updateSubmitButtonLabel();
        syncOptionsModePill();
      }
      updateStatusLeds();
      renderMcpStatus(h.mcp);
    } catch (err) {
      console.error("Health check failed:", err);
    }
  }

  function updateStatusLeds() {
    const keysLed = document.getElementById("keysLed");
    keysLed.className = `led ${state.hasCredentials ? "led-on" : "led-off"}`;
    const mcpLed = document.getElementById("mcpLed");
    mcpLed.className = `led ${state.mcpConnected ? "led-on" : "led-off"}`;
    document.getElementById("execRouteBadge").textContent =
      state.bridgeMode === "mcp"
        ? "DELTA MCP"
        : state.bridgeMode === "direct"
        ? "DIRECT API"
        : state.mcpConnected
        ? "AUTO (MCP)"
        : "AUTO (API)";
  }

  // =========================================================================
  // MULTI-CHART LAYOUT & CORE SETUP SCAN
  // =========================================================================
  function getActivePane() {
    return state.panes[state.activePaneIdx] || state.panes[0];
  }

  function getPanePatterns(pane) {
    if (!pane || !pane.analysis) return [];
    if (pane.analysis.model && pane.analysis.model !== state.model) return [];
    const matchesModel = (p) => p && (!p.model || p.model === state.model);
    return [
      ...(pane.analysis.live || []),
      ...(pane.analysis.in_process || []),
      ...(pane.analysis.concluded || []),
    ].filter(matchesModel);
  }

  function updateTileHeader(pane) {
    const idx = pane.index;
    const symEl = document.querySelector(`[data-pane-sym="${idx}"]`);
    if (symEl && document.activeElement !== symEl) symEl.value = pane.symbol;
    const tfEl = document.querySelector(`[data-pane-tf="${idx}"]`);
    if (tfEl) tfEl.value = pane.resolution;

    const px = pane.ticker?.close || (pane.candles.length ? pane.candles[pane.candles.length - 1].close : null);
    const pxEl = document.getElementById(`tilePx${idx}`);
    if (pxEl) pxEl.textContent = fmtPx(px);

    // Update One-Click Buy (Ask) / Sell (Bid) prices on this chart pane
    const bidPx = pane.ticker?.best_bid || px;
    const askPx = pane.ticker?.best_ask || px;
    const bidEl = document.getElementById(`ocBid${idx}`);
    const askEl = document.getElementById(`ocAsk${idx}`);
    if (bidEl) bidEl.textContent = fmtPx(bidPx);
    if (askEl) askEl.textContent = fmtPx(askPx);

    const statEl = document.getElementById(`tileStat${idx}`);
    if (statEl && pane.analysis?.summary) {
      const s = pane.analysis.summary;
      const parts = [];
      if (s.live_count > 0) parts.push(`<span class="green">${s.live_count} LIVE</span>`);
      if (s.in_process_count > 0) parts.push(`<span class="cyan">${s.in_process_count} INC</span>`);
      if (!parts.length) parts.push(`<span style="color:#56657a">${s.total_detected} PAT</span>`);
      statEl.innerHTML = parts.join(" · ");
    }
  }

  function setActivePane(idx) {
    if (idx < 0 || idx >= state.layoutCount) return;
    state.activePaneIdx = idx;
    const pane = state.panes[idx];
    chart = pane.chart;

    document.querySelectorAll(".chart-tile").forEach((el) => {
      el.classList.toggle("active-tile", Number(el.dataset.pane) === idx);
    });

    // Move toast banner into the active pane wrapper
    const banner = document.getElementById("chartBanner");
    const activeWrap = document.getElementById(`chartWrap${idx}`);
    if (banner && activeWrap && banner.parentElement !== activeWrap) {
      activeWrap.appendChild(banner);
    }

    syncActivePaneToState();
    syncFutDrawToolbar();
  }

  function formatChartTitle(pane) {
    if (state.model === "breakout") {
      return `${pane.symbol} · ${pane.resolution.toUpperCase()} · ${state.breakoutConfig.lookback_candles}-BAR BREAKOUT (1:${state.breakoutConfig.rr_ratio}R)`;
    }
    return `${pane.symbol} · ${pane.resolution.toUpperCase()} · SFC 3 BASE (1:${state.sfcConfig.rr_ratio}R)`;
  }

  function updateOverlayDropLabel() {
    const lbl = document.getElementById("overlayDropLabel");
    if (!lbl) return;
    const prefix = state.model === "breakout" ? `${state.breakoutConfig.lookback_candles}B BRK` : "SFC3";
    lbl.textContent = `${prefix}: ${(state.overlayMode || "selected").toUpperCase()}`;
  }

  function syncBreakoutControlsFromState() {
    const c = state.breakoutConfig;
    const setV = (id, val) => {
      const el = document.getElementById(id);
      if (el && document.activeElement !== el) el.value = val;
    };
    setV("brkCandlesInput", c.lookback_candles);
    setV("brkRrInput", c.rr_ratio);
    setV("brkRrT2Input", c.rr_t2_ratio);
    setV("brkSlBufInput", c.sl_buffer_pct);
    setV("wlBrkCandles", c.lookback_candles);
    setV("wlBrkRr", c.rr_ratio);
    setV("wlBrkRrT2", c.rr_t2_ratio);
    setV("wlBrkSlBuf", c.sl_buffer_pct);

    const brkPill = document.getElementById("brkIndPill");
    if (brkPill) brkPill.textContent = `${c.lookback_candles}-BAR RANGE BOX`;
    document.querySelectorAll(".brk-rr-preset-btn").forEach((b) => {
      const val = Number(b.dataset.brkRr);
      b.classList.toggle("active", Math.abs(val - Number(c.rr_ratio)) < 0.001);
    });
    document.querySelectorAll(".wl-n-preset-btn").forEach((b) => {
      const val = Number(b.dataset.wlN);
      b.classList.toggle("active", val === Number(c.lookback_candles));
    });
  }

  function syncSfcControlsFromState() {
    const c = state.sfcConfig;
    const rrEl = document.getElementById("sfcRrInput");
    const rr2El = document.getElementById("sfcRrT2Input");
    const slBufEl = document.getElementById("sfcSlBufInput");
    const strictEl = document.getElementById("sfcStrictGap");
    const holdEl = document.getElementById("cfg_sfc_max_hold");
    if (rrEl) rrEl.value = c.rr_ratio;
    if (rr2El) rr2El.value = c.rr_t2_ratio;
    if (slBufEl) slBufEl.value = c.sl_buffer_pct;
    if (strictEl) strictEl.checked = !!c.strict_gap;
    if (holdEl) holdEl.value = c.max_hold_bars;

    document.querySelectorAll(".rr-preset-btn").forEach((b) => {
      const val = Number(b.dataset.sfcRr);
      b.classList.toggle("active", Math.abs(val - Number(c.rr_ratio)) < 0.001);
    });
  }

  async function setActiveModel(model, triggerRescan = true) {
    const next = model === "breakout" ? "breakout" : "sfc3";
    state.model = next;
    localStorage.setItem("delta_setup_model", next);

    document.querySelectorAll(".mdl-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.model === next);
    });
    document.getElementById("sfcRrBar")?.classList.toggle("hidden", next !== "sfc3");
    document.getElementById("brkConfigBar")?.classList.toggle("hidden", next !== "breakout");

    const fZone = document.getElementById("formingZoneHdr");
    const fEntry = document.getElementById("formingEntryHdr");
    const sCol = document.getElementById("statsColHdr");
    const ovForm = document.getElementById("ovFormingOpt");
    if (fZone) {
      fZone.textContent =
        next === "breakout"
          ? `${state.breakoutConfig.lookback_candles}-BAR BOX (LO – HI)`
          : "3-BASE ZONE (LO – HI)";
    }
    if (fEntry) {
      fEntry.textContent = next === "breakout" ? "BREAKOUT ENTRY" : "EST C4 ENTRY";
    }
    if (sCol) {
      sCol.textContent = next === "breakout" ? "BREAKOUT DIR" : "SFC 3 BASE DIR";
    }
    if (ovForm) {
      ovForm.textContent =
        next === "breakout"
          ? "FORMING (Watching N-Bar Box)"
          : "FORMING (All In-Process 3-Base)";
    }

    updateOverlayDropLabel();
    state.panes.forEach((p) => p.chart?.setActiveModel?.(next));
    syncMaIndicatorsToCharts();

    // Immediately invalidate pending scans and clear stale patterns from any previous model
    let activeCleared = false;
    state.panes.forEach((p) => {
      if (!p) return;
      p.scanSeq = (p.scanSeq || 0) + 1;
      if (p.rescanTimer) {
        clearTimeout(p.rescanTimer);
        p.rescanTimer = null;
      }
      if (p.analysis && p.analysis.model && p.analysis.model !== next) {
        p.analysis = null;
        p.selectedPattern = null;
        if (p.index === state.activePaneIdx) activeCleared = true;
      }
      p.chart?.setActiveModel?.(next);
      if (p.candles && p.candles.length && (!p.analysis || p.analysis.model !== next)) {
        p.chart?.setData(p.candles, [], null, true);
      }
    });
    if (activeCleared || (state.analysis && state.analysis.model && state.analysis.model !== next)) {
      state.analysis = null;
      state.selectedPattern = null;
      renderAnalysis();
      renderInspector(null);
    }

    const activePane = getActivePane();
    if (activePane) {
      document.getElementById("chartTitle").textContent = formatChartTitle(activePane);
    }
    syncAlgoUI();

    if (triggerRescan) {
      await rescanAllVisiblePanesFast(true);
    }
    if (state.algo.enabled) {
      syncAlgoConfigToServer();
    }
  }

  async function applyBreakoutConfigChange(fromModal = false) {
    const nEl = document.getElementById(fromModal ? "wlBrkCandles" : "brkCandlesInput");
    const rrEl = document.getElementById(fromModal ? "wlBrkRr" : "brkRrInput");
    const rr2El = document.getElementById(fromModal ? "wlBrkRrT2" : "brkRrT2Input");
    const slEl = document.getElementById(fromModal ? "wlBrkSlBuf" : "brkSlBufInput");

    const nCandles = Math.max(2, Math.min(50, Math.round(Number(nEl?.value || state.breakoutConfig.lookback_candles || 3))));
    const rr1 = Math.max(0.5, Math.min(20, Number(rrEl?.value || state.breakoutConfig.rr_ratio || 2.0)));
    const rr2Raw = Number(rr2El?.value ?? state.breakoutConfig.rr_t2_ratio ?? 3.0);
    const rr2 = isFinite(rr2Raw) && rr2Raw > 0 ? Math.max(rr1 + 0.1, Math.min(30, rr2Raw)) : 0;
    const slBuf = Math.max(0, Math.min(5, Number(slEl?.value ?? state.breakoutConfig.sl_buffer_pct ?? 0.0)));

    state.breakoutConfig = {
      ...state.breakoutConfig,
      lookback_candles: nCandles,
      rr_ratio: Number(rr1.toFixed(2)),
      rr_t2_ratio: rr2 > 0 ? Number(rr2.toFixed(2)) : 0,
      sl_buffer_pct: Number(slBuf.toFixed(3)),
    };
    localStorage.setItem("delta_breakout_config", JSON.stringify(state.breakoutConfig));
    syncBreakoutControlsFromState();
    updateOverlayDropLabel();

    const activePane = getActivePane();
    if (activePane) {
      document.getElementById("chartTitle").textContent = formatChartTitle(activePane);
    }
    const fZone = document.getElementById("formingZoneHdr");
    if (fZone && state.model === "breakout") {
      fZone.textContent = `${state.breakoutConfig.lookback_candles}-BAR BOX (LO – HI)`;
    }
    if (state.model === "breakout" && !fromModal) {
      await rescanAllVisiblePanesFast(false);
    }
    if (state.algo.enabled) {
      syncAlgoConfigToServer();
    }
  }

  async function applySfcConfigChange() {
    const rr1 = Math.max(0.5, Math.min(20, Number(document.getElementById("sfcRrInput")?.value || 2.0)));
    const rr2Raw = Number(document.getElementById("sfcRrT2Input")?.value ?? 3.0);
    const rr2 = isFinite(rr2Raw) && rr2Raw > 0 ? Math.max(rr1 + 0.1, Math.min(30, rr2Raw)) : 0;
    const slBuf = Math.max(0, Math.min(2, Number(document.getElementById("sfcSlBufInput")?.value ?? 0.05)));
    const strictGap = !!document.getElementById("sfcStrictGap")?.checked;

    state.sfcConfig = {
      ...state.sfcConfig,
      rr_ratio: Number(rr1.toFixed(2)),
      rr_t2_ratio: rr2 > 0 ? Number(rr2.toFixed(2)) : 0,
      sl_buffer_pct: Number(slBuf.toFixed(3)),
      strict_gap: strictGap,
    };
    localStorage.setItem("delta_sfc_config", JSON.stringify(state.sfcConfig));
    syncSfcControlsFromState();

    const activePane = getActivePane();
    if (activePane) {
      document.getElementById("chartTitle").textContent = formatChartTitle(activePane);
    }
    if (state.model === "sfc3") {
      await rescanAllVisiblePanesFast(false);
    }
    if (state.algo.enabled) {
      syncAlgoConfigToServer();
    }
  }

  async function rescanAllVisiblePanesFast(focusTop = false) {
    const reqModel = state.model;
    const tasks = [];
    for (let i = 0; i < state.layoutCount; i++) {
      const pane = state.panes[i];
      if (!pane) continue;
      if (!pane.candles || !pane.candles.length) {
        tasks.push(scanPane(i, pane.symbol, pane.resolution));
        continue;
      }
      const mySeq = pane.scanSeq || 0;
      tasks.push(
        (async () => {
          try {
            const res = await apiPost("/api/rescan-candles", {
              symbol: pane.symbol,
              candles: pane.candles,
              model: reqModel,
              config: state.config,
              sfc_config: state.sfcConfig,
              breakout_config: state.breakoutConfig,
            });
            if (state.model !== reqModel || (pane.scanSeq || 0) !== mySeq) return;
            if (res.success && res.analysis) {
              if (res.analysis.model && res.analysis.model !== reqModel) {
                console.warn(`Ignoring mismatched rescan model: expected ${reqModel}, got ${res.analysis.model}`);
                return;
              }
              const prevId = pane.selectedPattern ? pane.selectedPattern.id : null;
              pane.analysis = res.analysis;
              const allPats = getPanePatterns(pane);
              pane.selectedPattern =
                (!focusTop && allPats.find((p) => p.id === prevId)) ||
                (pane.analysis.live || []).find((p) => !p.model || p.model === reqModel) ||
                (pane.analysis.in_process || []).find((p) => !p.model || p.model === reqModel) ||
                null;
              pane.chart.setStrategySeries?.(null);
              pane.chart.setData(pane.candles, allPats, pane.selectedPattern, !focusTop);
              if (focusTop && pane.selectedPattern) {
                pane.chart.setSelectedPattern(pane.selectedPattern, true);
              }
              snapshotPaneAlgoBaselineIfChanged(pane);
              updateTileHeader(pane);
              if (pane.index === state.activePaneIdx) {
                state.analysis = pane.analysis;
                state.selectedPattern = pane.selectedPattern;
                document.getElementById("chartTitle").textContent = formatChartTitle(pane);
                renderAnalysis();
                renderInspector(state.selectedPattern);
                const mdlTag =
                  state.model === "breakout"
                    ? `${state.breakoutConfig.lookback_candles}-BAR BRK (1:${state.breakoutConfig.rr_ratio}R)`
                    : `SFC 3 BASE (1:${state.sfcConfig.rr_ratio}R)`;
                document.getElementById("scanMeta").textContent = `${mdlTag} · ${res.scan_ms}ms`;
              }
            }
          } catch (err) {
            console.error("Fast rescan error:", err);
          }
        })()
      );
    }
    await Promise.all(tasks);
  }

  function syncOrderPadLtpForSymbol(pane) {
    if (!pane) return;
    const ltp = pane.ticker?.close || (pane.candles.length ? pane.candles[pane.candles.length - 1].close : null);
    const limInput = document.getElementById("ordLimitPrice");
    if (!limInput) return;

    const switchedSymbol = state.ticketSymbol !== pane.symbol;
    if (switchedSymbol) {
      state.ticketSymbol = pane.symbol;
      limInput.value = ltp ? cleanPriceInput(ltp) : "";
      const slInput = document.getElementById("ordStopLoss");
      const tpInput = document.getElementById("ordTakeProfit");
      const refEl = document.getElementById("patternRefTag");
      if (slInput) slInput.value = "";
      if (tpInput) tpInput.value = "";
      if (refEl) refEl.classList.add("hidden");
      updateRiskReward();
    } else if (!limInput.value && ltp) {
      limInput.value = cleanPriceInput(ltp);
      updateRiskReward();
    }
  }

  function syncActivePaneToState() {
    const pane = getActivePane();
    chart = pane.chart;
    state.symbol = pane.symbol;
    state.resolution = pane.resolution;
    state.candles = pane.candles;
    state.analysis = pane.analysis;
    state.ticker = pane.ticker;
    state.productMeta = pane.productMeta;
    state.selectedPattern = pane.selectedPattern;

    document.getElementById("symbolSearchInput").value = pane.symbol;
    document.getElementById("execSymbol").textContent = pane.symbol;
    document.getElementById("chartTitle").textContent = formatChartTitle(pane);

    const tfValEl = document.getElementById("tfCurrentVal");
    if (tfValEl) tfValEl.textContent = pane.resolution;
    document.querySelectorAll(".tf-opt").forEach((b) => {
      b.classList.toggle("active", b.dataset.tf === pane.resolution);
    });

    const autoBtn = document.getElementById("btnYAuto");
    if (autoBtn && chart) autoBtn.classList.toggle("active-toggle", !!chart.yAuto);

    renderQuote(state.ticker, state.candles);
    syncOrderPadLtpForSymbol(pane);
    syncLeverageControlForProduct(state.productMeta);
    updateOrderSizeHint();
    syncAlgoUI();
    renderAnalysis();
    renderPositionsTable();
    renderInspector(state.selectedPattern);
  }

  async function setLayoutCount(count, triggerScans = true) {
    const n = Math.max(1, Math.min(4, Number(count) || 1));
    state.layoutCount = n;
    localStorage.setItem("delta_chart_layout", String(n));

    const grid = document.getElementById("chartGrid");
    if (grid) {
      grid.className = `chart-grid layout-${n}`;
    }
    const layoutLabels = { 1: "▣ 1 CHART", 2: "◫ 2 CHARTS", 3: "⬓ 3 CHARTS", 4: "⊞ 4 CHARTS" };
    const dropLbl = document.getElementById("layoutDropLabel");
    if (dropLbl) dropLbl.textContent = layoutLabels[n] || `▣ ${n} CHARTS`;
    document.querySelectorAll("[data-layout]").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.layout) === n);
    });

    for (let i = 0; i < 4; i++) {
      const tile = document.getElementById(`chartTile${i}`);
      if (tile) tile.classList.toggle("hidden", i >= n);
    }

    if (state.activePaneIdx >= n) {
      setActivePane(0);
    }

    // Resize all visible canvases after layout reflow
    requestAnimationFrame(() => {
      for (let i = 0; i < n; i++) {
        state.panes[i].chart?.resize();
      }
      syncTradeOverlaysToChart();
    });

    if (triggerScans) {
      const toLoad = [];
      for (let i = 0; i < n; i++) {
        if (!state.panes[i].loaded) {
          toLoad.push(scanPane(i, state.panes[i].symbol, state.panes[i].resolution));
        }
      }
      if (toLoad.length) await Promise.all(toLoad);
      resubscribeDeltaWS();
    }
    if (state.algo.enabled) {
      syncAlgoConfigToServer();
    }
  }

  async function runScan(symbol, resolution) {
    return scanPane(state.activePaneIdx, symbol, resolution);
  }

  async function scanPane(paneIdx, symbol, resolution) {
    const pane = state.panes[paneIdx];
    if (!pane) return;

    // Bump scan sequence & cancel any pending WS rescan so old-TF candles can NEVER fire under new TF
    pane.scanSeq = (pane.scanSeq || 0) + 1;
    const mySeq = pane.scanSeq;
    if (pane.rescanTimer) {
      clearTimeout(pane.rescanTimer);
      pane.rescanTimer = null;
    }

    const nextSym = symbol.trim().toUpperCase();
    const nextRes = resolution;
    if (`${pane.symbol}:${pane.resolution}` !== `${nextSym}:${nextRes}`) {
      pane.candlesSymRes = "";
    }
    pane.symbol = nextSym;
    pane.resolution = nextRes;
    updateTileHeader(pane);

    const isActive = paneIdx === state.activePaneIdx;
    if (isActive) {
      state.symbol = pane.symbol;
      state.resolution = pane.resolution;
      document.getElementById("symbolSearchInput").value = pane.symbol;
      document.getElementById("execSymbol").textContent = pane.symbol;
      document.getElementById("chartTitle").textContent = formatChartTitle(pane);
      document.getElementById("scanMeta").textContent = `SCANNING ${pane.symbol} ${pane.resolution}...`;
      showChartBanner(`QUERYING DELTA EXCHANGE INDIA PROD (${pane.symbol} ${pane.resolution})...`);
    }

    try {
      const reqModel = state.model;
      const data = await apiPost("/api/scan", {
        symbol: pane.symbol,
        resolution: pane.resolution,
        limit: state.candleLimit,
        bridge_mode: state.bridgeMode,
        model: reqModel,
        config: state.config,
        sfc_config: state.sfcConfig,
        breakout_config: state.breakoutConfig,
      });

      // Discard stale response if user switched symbol/TF/model again while request was in flight
      if (pane.scanSeq !== mySeq || state.model !== reqModel) return;

      if (!data.success) {
        if (isActive) {
          document.getElementById("scanMeta").textContent = `ERR: ${data.error || "SCAN FAILED"}`;
          showChartBanner(`ERROR: ${data.error || "Failed to fetch candles"}`);
        }
        refreshLogs();
        return;
      }

      if (data.analysis && data.analysis.model && data.analysis.model !== reqModel) {
        console.warn(`Ignoring mismatched scan model: expected ${reqModel}, got ${data.analysis.model}`);
        pane.loaded = true;
        pane.candles = data.candles || [];
        pane.candlesSymRes = `${pane.symbol}:${pane.resolution}`;
        pane.analysis = null;
        pane.selectedPattern = null;
        pane.ticker = data.ticker;
        pane.productMeta = data.product || null;
        pane.chart.setResolution(pane.resolution);
        pane.chart.setData(pane.candles, [], null, false);
        pane.chart.setTrendlines(loadQuickChartTrendlinesForSymbol(pane.symbol));
        pane.chart.setPositionDrawings(loadPositionDrawingsForSymbol(pane.symbol));
        pane.chart.setDrawMode(state.futDrawMode);
        updateTileHeader(pane);
        if (paneIdx === state.activePaneIdx) {
          showChartBanner(`BACKEND MODEL MISMATCH (expected ${reqModel}, got ${data.analysis.model}) — restart server`);
          syncActivePaneToState();
          syncFutDrawToolbar();
        }
        return;
      }

      pane.loaded = true;
      pane.candles = data.candles || [];
      pane.candlesSymRes = `${pane.symbol}:${pane.resolution}`;
      pane.analysis = data.analysis;
      pane.ticker = data.ticker;
      pane.productMeta = data.product || null;

      const allPatterns = getPanePatterns(pane);
      pane.selectedPattern =
        ((pane.analysis.live || []).find((p) => !p.model || p.model === reqModel)) ||
        ((pane.analysis.in_process || []).find((p) => !p.model || p.model === reqModel)) ||
        null;

      pane.chart.setResolution(pane.resolution);
      pane.chart.setStrategySeries?.(null);
      pane.chart.setData(pane.candles, allPatterns, pane.selectedPattern, false);
      pane.chart.setTrendlines(loadQuickChartTrendlinesForSymbol(pane.symbol));
      pane.chart.setPositionDrawings(loadPositionDrawingsForSymbol(pane.symbol));
      pane.chart.setDrawMode(state.futDrawMode);
      const baselineChanged = snapshotPaneAlgoBaselineIfChanged(pane);
      syncPaneTradeOverlays(pane);
      updateTileHeader(pane);

      if (paneIdx === state.activePaneIdx) {
        hideChartBanner();
        syncActivePaneToState();
        syncFutDrawToolbar();
        document.getElementById("scanMeta").textContent = `${data.source_used} · ${data.scan_ms}ms`;
      }

      if (state.algo.enabled && ALL_MODELS.some((m) => isPaneModelAuto(pane.index, m))) {
        syncAlgoConfigToServer();
        if (!baselineChanged && isPaneModelAuto(pane.index, state.model)) {
          evaluatePaneAlgoSignals(pane);
        }
      }

      resubscribeDeltaWS();
      refreshLogs();
    } catch (err) {
      if (pane.scanSeq !== mySeq) return;
      if (paneIdx === state.activePaneIdx) {
        document.getElementById("scanMeta").textContent = `ERR: ${err.message}`;
        showChartBanner(`NETWORK ERROR: ${err.message}`);
      }
    }
  }

  function schedulePaneRealtimeRescan(pane) {
    if (pane.rescanTimer) return;
    const expectedKey = `${pane.symbol}:${pane.resolution}`;
    if (pane.candlesSymRes !== expectedKey) return;
    const mySeq = pane.scanSeq || 0;
    const mySym = pane.symbol;
    const myRes = pane.resolution;
    const reqModel = state.model;
    const delayMs = state.algo.enabled && isPaneModelAuto(pane.index, reqModel) ? 600 : 1500;
    pane.rescanTimer = setTimeout(async () => {
      pane.rescanTimer = null;
      if ((pane.scanSeq || 0) !== mySeq || pane.symbol !== mySym || pane.resolution !== myRes || state.model !== reqModel) return;
      if (pane.candlesSymRes !== `${mySym}:${myRes}` || !pane.candles.length) return;
      try {
        const res = await apiPost("/api/rescan-candles", {
          symbol: mySym,
          candles: pane.candles,
          model: reqModel,
          config: state.config,
          sfc_config: state.sfcConfig,
          breakout_config: state.breakoutConfig,
        });
        // Guard against symbol/TF/model change while /api/rescan-candles was in flight
        if ((pane.scanSeq || 0) !== mySeq || pane.symbol !== mySym || pane.resolution !== myRes || state.model !== reqModel) return;
        if (pane.candlesSymRes !== `${mySym}:${myRes}`) return;
        if (res.success && res.analysis) {
          if (res.analysis.model && res.analysis.model !== reqModel) {
            console.warn(`Ignoring mismatched WS rescan model: expected ${reqModel}, got ${res.analysis.model}`);
            return;
          }
          const prevId = pane.selectedPattern ? pane.selectedPattern.id : null;
          pane.analysis = res.analysis;
          const allPats = getPanePatterns(pane);
          pane.selectedPattern =
            allPats.find((p) => p.id === prevId) ||
            (pane.analysis.live || []).find((p) => !p.model || p.model === reqModel) ||
            (pane.analysis.in_process || []).find((p) => !p.model || p.model === reqModel) ||
            null;
          pane.chart.setStrategySeries?.(null);
          pane.chart.setData(pane.candles, allPats, pane.selectedPattern, true);
          updateTileHeader(pane);
          if (pane.index === state.activePaneIdx) {
            state.analysis = pane.analysis;
            state.selectedPattern = pane.selectedPattern;
            renderAnalysis();
            renderInspector(state.selectedPattern);
            document.getElementById("scanMeta").textContent = `LIVE WS RESCAN · ${res.scan_ms}ms`;
          }
          // Evaluate newly triggered entries for Algo Auto-Execution
          evaluatePaneAlgoSignals(pane);
        }
      } catch (_) {}
    }, delayMs);
  }

  function getAllPatterns() {
    return getPanePatterns(getActivePane());
  }

  // =========================================================================
  // REAL-TIME DELTA EXCHANGE INDIA PRODUCTION WEBSOCKET (ALL VISIBLE PANES)
  // =========================================================================
  function connectDeltaWS() {
    if (state.ws) {
      try { state.ws.close(); } catch (_) {}
    }
    setWsStatus("warn", "WS CONN...");
    try {
      const ws = new WebSocket(WS_URL);
      state.ws = ws;

      ws.onopen = () => {
        setWsStatus("on", "WS LIVE");
        subscribeChannels(ws);
      };

      ws.onmessage = (evt) => {
        try {
          const msg = JSON.parse(evt.data);
          handleWsMessage(msg);
        } catch (_) {}
      };

      ws.onerror = () => {
        setWsStatus("err", "WS ERR");
      };

      ws.onclose = () => {
        setWsStatus("warn", "WS RETRY");
        clearTimeout(state.wsReconnectTimer);
        state.wsReconnectTimer = setTimeout(connectDeltaWS, 3500);
      };
    } catch (err) {
      setWsStatus("err", "WS OFF");
    }
  }

  function subscribeChannels(ws) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    const tickerSyms = new Set();
    const candleByRes = {};
    for (let i = 0; i < state.layoutCount; i++) {
      const p = state.panes[i];
      if (!p || !p.symbol) continue;
      tickerSyms.add(p.symbol);
      const ch = `candlestick_${p.resolution}`;
      if (!candleByRes[ch]) candleByRes[ch] = new Set();
      candleByRes[ch].add(p.symbol);
    }

    const channels = [];
    for (const [name, symSet] of Object.entries(candleByRes)) {
      channels.push({ name, symbols: Array.from(symSet) });
    }
    if (tickerSyms.size) {
      channels.push({ name: "v2/ticker", symbols: Array.from(tickerSyms) });
    }
    if (!channels.length) return;

    ws.send(JSON.stringify({ type: "subscribe", payload: { channels } }));
  }

  function resubscribeDeltaWS() {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify({ type: "unsubscribe", payload: { channels: [] } }));
      subscribeChannels(state.ws);
    }
  }

  function handleWsMessage(msg) {
    if (!msg || !msg.type) return;

    // Live ticker update across all visible panes matching msg.symbol
    if (msg.type === "v2/ticker" && msg.symbol) {
      const q = msg.quotes || {};
      for (let i = 0; i < state.layoutCount; i++) {
        const pane = state.panes[i];
        if (pane.symbol !== msg.symbol) continue;
        pane.ticker = {
          ...(pane.ticker || {}),
          symbol: msg.symbol,
          close: numOr(msg.close, pane.ticker?.close),
          mark_price: numOr(msg.mark_price, pane.ticker?.mark_price),
          funding_rate: numOr(msg.funding_rate, pane.ticker?.funding_rate),
          volume: numOr(msg.volume, pane.ticker?.volume),
          mark_change_24h: numOr(msg.mark_change_24h, pane.ticker?.mark_change_24h),
          best_bid: numOr(q.best_bid, pane.ticker?.best_bid),
          best_ask: numOr(q.best_ask, pane.ticker?.best_ask),
        };
        updateTileHeader(pane);
        if (i === state.activePaneIdx) {
          state.ticker = pane.ticker;
          renderQuote(state.ticker, state.candles);
          updateRiskReward();
        }
      }
      return;
    }

    // Live candlestick update across all visible panes matching (symbol, resolution)
    if (msg.type.startsWith("candlestick_") && msg.symbol) {
      let t = Number(msg.candle_start_time || msg.timestamp || 0);
      if (t > 1e12) t = Math.floor(t / 1e6);
      else if (t > 1e10) t = Math.floor(t / 1e3);
      if (!t || !msg.close) return;

      const liveCandle = {
        time: t,
        open: Number(msg.open),
        high: Number(msg.high),
        low: Number(msg.low),
        close: Number(msg.close),
        volume: Number(msg.volume || 0),
      };

      for (let i = 0; i < state.layoutCount; i++) {
        const pane = state.panes[i];
        if (pane.symbol !== msg.symbol || msg.type !== `candlestick_${pane.resolution}`) continue;
        if (pane.candlesSymRes !== `${pane.symbol}:${pane.resolution}`) continue;
        pane.lastWsCandleTs = Date.now();
        pane.chart.updateLiveCandle(liveCandle);
        updateTileHeader(pane);
        if (i === state.activePaneIdx) {
          renderQuote({ ...(pane.ticker || {}), close: liveCandle.close }, pane.candles);
        }
        schedulePaneRealtimeRescan(pane);
      }
    }
  }

  function setWsStatus(level, label) {
    const led = document.getElementById("wsLed");
    led.className = `led ${level === "on" ? "led-on" : level === "err" ? "led-err" : "led-warn"}`;
    document.getElementById("wsLabel").textContent = label;
  }

  // =========================================================================
  // RENDERING: QUOTES, KPIs, BLOTTER TABLES, INSPECTOR
  // =========================================================================
  function renderQuote(tk, candles) {
    const last = tk?.close || (candles.length ? candles[candles.length - 1].close : null);
    const mark = tk?.mark_price || last;
    const chg = tk?.mark_change_24h;
    const bid = tk?.best_bid;
    const ask = tk?.best_ask;
    const fund = tk?.funding_rate;
    const vol = tk?.volume;

    document.getElementById("qLast").textContent = fmtPx(last);
    document.getElementById("execLivePx").textContent = fmtPx(last);

    const chgEl = document.getElementById("qChg");
    if (chg !== null && chg !== undefined && isFinite(chg)) {
      chgEl.textContent = `${chg >= 0 ? "+" : ""}${Number(chg).toFixed(2)}%`;
      chgEl.className = `q-val ${chg >= 0 ? "green" : "red"}`;
    } else {
      chgEl.textContent = "--";
      chgEl.className = "q-val";
    }

    document.getElementById("qMark").textContent = fmtPx(mark);
    document.getElementById("qBidAsk").textContent =
      bid && ask ? `${fmtPx(bid)} / ${fmtPx(ask)}` : "--";

    const fundEl = document.getElementById("qFunding");
    if (fund !== null && fund !== undefined && isFinite(fund)) {
      const fPct = Number(fund) * 100;
      fundEl.textContent = `${fPct >= 0 ? "+" : ""}${fPct.toFixed(4)}%`;
      fundEl.className = `q-val ${fPct >= 0 ? "green" : "red"}`;
    } else {
      fundEl.textContent = "--";
      fundEl.className = "q-val";
    }

    document.getElementById("qVol").textContent = vol ? fmtCompact(vol) : "--";
  }

  function updateOhlcHud(c) {
    // OHLC & Time data is now rendered directly in the top-left corner of each chart canvas
    const el = document.getElementById("ohlcHud");
    if (!el || !c) return;
    const dt = new Date(c.time * 1000).toISOString().replace("T", " ").slice(0, 16);
    el.textContent =
      `${dt} UTC  O:${fmtPx(c.open)}  H:${fmtPx(c.high)}  L:${fmtPx(c.low)}  C:${fmtPx(c.close)}  V:${fmtCompact(c.volume)}`;
  }

  function renderAnalysis() {
    if (!state.analysis || (state.analysis.model && state.analysis.model !== state.model)) {
      document.getElementById("tabBadgeLive").textContent = "0";
      document.getElementById("tabBadgeForming").textContent = "0";
      document.getElementById("tabBadgeConcluded").textContent = "0";
      renderLiveTable([]);
      renderFormingTable([]);
      renderConcludedTable([]);
      const stBody = document.getElementById("tbodyStats");
      if (stBody) stBody.innerHTML = "";
      ["stFeeTrades", "stFeeGross", "stFeeMaker", "stFeeTaker", "stFeePf", "stFeeMedSl"].forEach((id) => {
        const el = document.getElementById(id);
        if (el) {
          el.textContent = id === "stFeeTrades" ? "0" : "--";
          el.className = "";
        }
      });
      return;
    }
    const dirFilter = document.getElementById("filterDirSelect").value;

    const filterFn = (p) =>
      p && (!p.model || p.model === state.model) && (dirFilter === "all" || p.direction === dirFilter);
    const liveList = (state.analysis.live || []).filter(filterFn);
    const incList = (state.analysis.in_process || []).filter(filterFn);
    const concList = (state.analysis.concluded || []).filter(filterFn);

    document.getElementById("tabBadgeLive").textContent = liveList.length;
    document.getElementById("tabBadgeForming").textContent = incList.length;
    document.getElementById("tabBadgeConcluded").textContent = concList.length;

    renderLiveTable(liveList);
    renderFormingTable(incList);
    renderConcludedTable(concList);
    renderStatsMatrix(state.analysis.stats_matrix);
  }

  function renderLiveTable(rows) {
    const tbody = document.getElementById("tbodyLive");
    if (!rows.length) {
      const emptyMsg =
        state.model === "breakout"
          ? `No active LIVE ${state.breakoutConfig.lookback_candles}-Bar Breakout setups on ${state.symbol} ${state.resolution}. Check IN-PROCESS for active box watches or switch timeframe.`
          : `No active LIVE SFC 3 Base setups on ${state.symbol} ${state.resolution}. Try 30m timeframe, unchecking STRICT, or inspecting CONCLUDED / IN-PROCESS tabs.`;
      tbody.innerHTML = `<tr><td colspan="12" class="empty-td">${emptyMsg}</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map((p) => {
        const sel = state.selectedPattern && state.selectedPattern.id === p.id ? "selected-row" : "";
        const dirPill = p.bull ? `<span class="pill pill-long">LONG</span>` : `<span class="pill pill-short">SHORT</span>`;
        const stPill =
          p.status_code === "LIVE_T1_HIT"
            ? `<span class="pill pill-long">✅ T1 HIT</span>`
            : p.status_code === "LIVE_TARGETS_PENDING"
            ? `<span class="pill pill-amber">⏳ ACTIVE</span>`
            : `<span class="pill pill-forming">⏳ ENTRY WAIT</span>`;
        const uPnl = p.execution.unrealized_pct;
        const pnlHtml =
          uPnl === null
            ? `<span class="txt-muted">--</span>`
            : `<span class="${uPnl >= 0 ? "green" : "red"}">${uPnl >= 0 ? "+" : ""}${uPnl.toFixed(2)}%</span>`;

        return `<tr class="${sel}" data-pid="${p.id}">
          <td><strong>${p.name}</strong></td>
          <td>${dirPill}</td>
          <td>${stPill}</td>
          <td class="num amber">${p.score.toFixed(1)}</td>
          <td class="num amber">${fmtPx(p.levels.entry)}</td>
          <td class="num red">${fmtPx(p.levels.stop)}</td>
          <td class="num green">${fmtPx(p.levels.t1)}</td>
          <td class="num green">${fmtPx(p.levels.t2)}</td>
          <td class="num">${p.execution.rr_t1 ? "1:" + p.execution.rr_t1 : "--"}</td>
          <td class="num">${pnlHtml}</td>
          <td class="num">${p.execution.bars_remaining}b</td>
          <td class="act">
            <div class="act-group">
              <button class="act-btn info-btn" data-open-inspector="${p.id}" title="Open Pattern Geometry Inspector">INFO</button>
              <button class="act-btn" data-load-exec="${p.id}">TRADE</button>
            </div>
          </td>
        </tr>`;
      })
      .join("");
  }

  function renderFormingTable(rows) {
    const tbody = document.getElementById("tbodyForming");
    if (!rows.length) {
      const emptyMsg =
        state.model === "breakout"
          ? `No ${state.breakoutConfig.lookback_candles}-Bar Range Box watches forming right now on ${state.symbol} ${state.resolution}.`
          : `No Forming 3-Candle Base setups awaiting C4 open right now on ${state.symbol} ${state.resolution}.`;
      tbody.innerHTML = `<tr><td colspan="11" class="empty-td">${emptyMsg}</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map((p) => {
        const sel = state.selectedPattern && state.selectedPattern.id === p.id ? "selected-row" : "";
        const dirPill = p.bull ? `<span class="pill pill-long">LONG</span>` : `<span class="pill pill-short">SHORT</span>`;
        const isSfc = p.model === "sfc3";
        const stageLbl = isSfc ? "3-BASE → C4 WAIT" : "BOX WATCH";
        const entryPx = p.levels.entry;
        const zone = p.zone || {};
        return `<tr class="${sel}" data-pid="${p.id}">
          <td class="cyan"><strong>${isSfc ? "Forming " : ""}${p.name}</strong></td>
          <td>${dirPill}</td>
          <td><span class="pill pill-forming">${stageLbl}</span></td>
          <td class="num cyan">${p.score.toFixed(1)}</td>
          <td class="num">${fmtPx(zone.lower)} – ${fmtPx(zone.upper)}</td>
          <td class="num amber">${fmtPx(entryPx)}</td>
          <td class="num red">${fmtPx(p.levels.stop)}</td>
          <td class="num green">${fmtPx(p.levels.t1)}</td>
          <td class="num green">${fmtPx(p.levels.t2)}</td>
          <td class="num">${p.execution.bars_remaining}b</td>
          <td class="act">
            <div class="act-group">
              <button class="act-btn info-btn" data-open-inspector="${p.id}" title="Open Setup Inspector">INFO</button>
              <button class="act-btn" data-load-exec="${p.id}">STAGE</button>
            </div>
          </td>
        </tr>`;
      })
      .join("");
  }

  function renderConcludedTable(rows) {
    const tbody = document.getElementById("tbodyConcluded");
    const trEl = document.getElementById("concPerfTrades");
    const wEl = document.getElementById("concPerfWins");
    const lEl = document.getElementById("concPerfLosses");
    const wrEl = document.getElementById("concPerfWinRate");
    const avgEl = document.getElementById("concPerfAvgRet");
    const netEl = document.getElementById("concPerfNetRet");

    let executed = 0;
    let wins = 0;
    let losses = 0;
    let netRet = 0;
    for (const p of rows) {
      const rPct = p.execution?.return_pct;
      if (rPct !== null && rPct !== undefined && isFinite(rPct)) {
        executed += 1;
        netRet += Number(rPct);
        if (p.status_code === "SUCCESS_T1" || p.status_code === "SUCCESS_T2" || p.status_code === "SUCCESS_TRAIL") wins += 1;
        else if (p.status_code === "FAILED") losses += 1;
      }
    }
    const winRate = executed > 0 ? (wins / executed) * 100 : null;
    const avgRet = executed > 0 ? netRet / executed : null;
    const fmtSignedPct = (v) =>
      v === null || v === undefined || !isFinite(v) ? "--" : `${v >= 0 ? "+" : ""}${v.toFixed(2)}%`;

    if (trEl) trEl.textContent = String(executed);
    if (wEl) wEl.textContent = String(wins);
    if (lEl) lEl.textContent = String(losses);
    if (wrEl) {
      wrEl.textContent = winRate === null ? "--" : `${winRate.toFixed(1)}%`;
      wrEl.className = winRate !== null && winRate >= 50 ? "green" : "amber";
    }
    if (avgEl) {
      avgEl.textContent = fmtSignedPct(avgRet);
      avgEl.className = avgRet === null ? "" : avgRet >= 0 ? "green" : "red";
    }
    if (netEl) {
      netEl.textContent = fmtSignedPct(executed > 0 ? netRet : null);
      netEl.className = executed === 0 ? "" : netRet >= 0 ? "green" : "red";
    }

    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="11" class="empty-td">No concluded setups found in the current candle lookback window.</td></tr>`;
      return;
    }
    const rowsHtml = rows
      .map((p) => {
        const sel = state.selectedPattern && state.selectedPattern.id === p.id ? "selected-row" : "";
        const dirPill = p.bull ? `<span class="pill pill-long">LONG</span>` : `<span class="pill pill-short">SHORT</span>`;
        let outPill = `<span class="pill pill-muted">🕝 TIMED OUT</span>`;
        if (p.status_code === "SUCCESS_T2") outPill = `<span class="pill pill-long">✓✓ T1+T2</span>`;
        else if (p.status_code === "SUCCESS_T1") outPill = `<span class="pill pill-long">✓ T1</span>`;
        else if (p.status_code === "SUCCESS_TRAIL") outPill = `<span class="pill pill-long">✓ TRAIL</span>`;
        else if (p.status_code === "FAILED") outPill = `<span class="pill pill-short">✕ SL</span>`;
        else if (p.status_code === "MISSED_ENTRY") outPill = `<span class="pill pill-muted">⛔ MISSED</span>`;
        else if (p.status_code === "NO_ENTRY") outPill = `<span class="pill pill-muted">⛔ LOW SCORE</span>`;

        const rPct = p.execution.return_pct;
        const retHtml =
          rPct === null
            ? `--`
            : `<span class="${rPct >= 0 ? "green" : "red"}">${rPct >= 0 ? "+" : ""}${rPct.toFixed(2)}%</span>`;

        return `<tr class="${sel}" data-pid="${p.id}">
          <td>${p.name}</td>
          <td>${dirPill}</td>
          <td>${outPill}</td>
          <td class="num">${p.score.toFixed(1)}</td>
          <td class="num">${fmtPx(p.levels.entry)}</td>
          <td class="num red">${fmtPx(p.levels.stop)}</td>
          <td class="num green">${fmtPx(p.levels.t1)}</td>
          <td class="num green">${fmtPx(p.levels.t2)}</td>
          <td class="num">${retHtml}</td>
          <td class="num">L${p.execution.pivot_len}</td>
          <td class="act">
            <div class="act-group">
              <button class="act-btn info-btn" data-open-inspector="${p.id}" title="Open Setup Inspector">INFO</button>
              <button class="micro-btn" data-focus-pid="${p.id}">VIEW</button>
            </div>
          </td>
        </tr>`;
      })
      .join("");

    const netCls = executed === 0 ? "" : netRet >= 0 ? "green" : "red";
    const totalRow = `<tr class="total-row">
      <td colspan="3" class="amber"><strong>TOTAL / NET PERFORMANCE (${executed} TRADES · ${wins}W / ${losses}L)</strong></td>
      <td class="num">${winRate === null ? "--" : winRate.toFixed(1) + "%"}</td>
      <td colspan="4" class="num" style="color:#8a9bb2">AVG: ${fmtSignedPct(avgRet)}</td>
      <td class="num ${netCls}"><strong>${fmtSignedPct(executed > 0 ? netRet : null)}</strong></td>
      <td colspan="2"></td>
    </tr>`;

    tbody.innerHTML = rowsHtml + totalRow;
  }

  function renderStatsMatrix(matrix) {
    const tbody = document.getElementById("tbodyStats");
    if (!matrix || !matrix.rows) return;
    const fmtPct = (v, signed = false) =>
      v === null || v === undefined ? "NA" : `${signed && v > 0 ? "+" : ""}${v.toFixed(2)}%`;

    const htmlRows = matrix.rows
      .map(
        (r) => `<tr>
          <td><strong class="amber">${r.symbol}</strong> <span style="color:#8a9bb2">(${r.name})</span></td>
          <td class="num">${r.patterns}</td>
          <td class="num">${r.trades}</td>
          <td class="num ${r.t1_success_pct >= 50 ? "green" : ""}">${fmtPct(r.t1_success_pct)}</td>
          <td class="num ${r.t2_success_pct >= 30 ? "green" : ""}">${fmtPct(r.t2_success_pct)}</td>
          <td class="num ${r.avg_return_pct > 0 ? "green" : r.avg_return_pct < 0 ? "red" : ""}">${fmtPct(r.avg_return_pct, true)}</td>
          <td class="num ${r.total_return_pct > 0 ? "green" : r.total_return_pct < 0 ? "red" : ""}">${fmtPct(r.total_return_pct, true)}</td>
        </tr>`
      )
      .join("");

    const t = matrix.total;
    const totRow = `<tr class="total-row">
      <td class="amber">TOTAL</td>
      <td class="num">${t.patterns}</td>
      <td class="num">${t.trades}</td>
      <td class="num ${t.t1_success_pct >= 50 ? "green" : ""}">${fmtPct(t.t1_success_pct)}</td>
      <td class="num ${t.t2_success_pct >= 30 ? "green" : ""}">${fmtPct(t.t2_success_pct)}</td>
      <td class="num ${t.avg_return_pct > 0 ? "green" : t.avg_return_pct < 0 ? "red" : ""}">${fmtPct(t.avg_return_pct, true)}</td>
      <td class="num ${t.total_return_pct > 0 ? "green" : t.total_return_pct < 0 ? "red" : ""}">${fmtPct(t.total_return_pct, true)}</td>
    </tr>`;

    tbody.innerHTML = htmlRows + totRow;

    // Fee-Adjusted Reality Bar (estimates Maker 0.04% RT & Delta India Taker 0.10% RT on concluded trades)
    const conc = (state.analysis?.concluded || []).filter((p) => p && (!p.model || p.model === state.model));
    let fTrades = 0;
    let fGross = 0;
    let fMaker = 0;
    let fTaker = 0;
    let tkPos = 0;
    let tkNeg = 0;
    const slList = [];
    for (const p of conc) {
      const rPct = p.execution?.return_pct;
      if (rPct === null || rPct === undefined || !isFinite(rPct)) continue;
      const g = Number(rPct);
      const mk = g - 0.04;
      const tk = g - 0.10;
      fTrades += 1;
      fGross += g;
      fMaker += mk;
      fTaker += tk;
      if (tk > 0) tkPos += tk;
      else if (tk < 0) tkNeg += Math.abs(tk);
      if (typeof p.risk_pct === "number" && isFinite(p.risk_pct) && p.risk_pct > 0) {
        slList.push(p.risk_pct);
      }
    }
    slList.sort((a, b) => a - b);
    const medSl = slList.length ? slList[Math.floor(slList.length / 2)] : null;
    const tkPf = tkNeg > 0 ? tkPos / tkNeg : (tkPos > 0 ? 99.0 : null);
    const fmtS = (v) => (v === null || !isFinite(v) ? "--" : `${v >= 0 ? "+" : ""}${v.toFixed(2)}%`);
    const setFee = (id, txt, cls = "") => {
      const el = document.getElementById(id);
      if (!el) return;
      el.textContent = txt;
      el.className = cls;
    };
    setFee("stFeeTrades", String(fTrades));
    setFee("stFeeGross", fTrades ? fmtS(fGross) : "--", fTrades ? (fGross >= 0 ? "green" : "red") : "");
    setFee("stFeeMaker", fTrades ? fmtS(fMaker) : "--", fTrades ? (fMaker >= 0 ? "green" : "red") : "");
    setFee("stFeeTaker", fTrades ? fmtS(fTaker) : "--", fTrades ? (fTaker >= 0 ? "green" : "red") : "");
    setFee("stFeePf", tkPf === null ? "--" : tkPf >= 99 ? "∞" : tkPf.toFixed(2), tkPf !== null && tkPf >= 1.15 ? "green" : tkPf !== null && tkPf < 1 ? "red" : "amber");
    setFee("stFeeMedSl", medSl === null ? "--" : `${medSl.toFixed(2)}%`, medSl !== null && medSl >= 0.7 ? "green" : "amber");
  }

  function renderInspector(p) {
    state.inspectedPattern = p || null;
    const body = document.getElementById("inspectorBody");
    const titleEl = document.getElementById("modalInspectorTitle");
    if (!body) return;
    if (!p) {
      if (titleEl) titleEl.textContent = "SETUP INSPECTOR";
      body.innerHTML = `<div class="empty-state">Select any Live, In-Process, or Concluded setup's INFO CTA to inspect its candle structure, entry, stop loss, and target levels.</div>`;
      return;
    }
    if (titleEl) {
      const prefix = p.model === "breakout" ? "N-BAR BREAKOUT INSPECTOR" : "SFC 3 BASE INSPECTOR";
      titleEl.textContent = `${prefix} // ${state.symbol} ${state.resolution.toUpperCase()} — ${p.is_incomplete ? "FORMING " : ""}${p.name.toUpperCase()}`;
    }

    if (p.model === "breakout" && p.breakout) {
      const b = p.breakout;
      const isLong = !!p.bull;
      const trigTxt = b.trig_ohlc
        ? `<span>O:${fmtPx(b.trig_ohlc.o)}</span><span>H:${fmtPx(b.trig_ohlc.h)}</span><span>L:${fmtPx(b.trig_ohlc.l)}</span><span>C:${fmtPx(b.trig_ohlc.c)}</span>`
        : `<span>Watching live bar for break ${isLong ? "> " + fmtPx(b.range_high) : "< " + fmtPx(b.range_low)}</span>`;
      body.innerHTML = `
        <div class="insp-title">
          <span class="insp-name ${p.is_incomplete ? "cyan" : isLong ? "green" : "red"}">
            ${p.is_incomplete ? "Watching " : ""}${p.name}
          </span>
          <span class="pill ${isLong ? "pill-long" : "pill-short"}">${p.status_label}</span>
        </div>
        <div class="insp-scores">
          <div class="insp-kv"><span>BASE CANDLES</span><span class="amber">${b.lookback_candles} BARS</span></div>
          <div class="insp-kv"><span>TARGET 1 R:R</span><span class="cyan">1 : ${b.rr_t1}</span></div>
          <div class="insp-kv"><span>TARGET 2 R:R</span><span class="cyan">${b.rr_t2 ? "1 : " + b.rr_t2 : "OFF"}</span></div>
          <div class="insp-kv"><span>STOP RISK</span><span class="red">${fmtPx(b.risk_abs)} (${b.risk_pct.toFixed(2)}%)</span></div>
        </div>
        <div class="sfc-candle-grid">
          <div class="sfc-candle-card">
            <div class="sfc-card-hdr"><span class="amber">${b.lookback_candles}-CANDLE HIGH</span><span class="${isLong ? "green" : "red"}">${isLong ? "BUY BREAK" : "SL ANCHOR"}</span></div>
            <div class="sfc-card-rule">Highest high across base bars #${b.start_bar}–#${b.end_bar}</div>
            <div class="sfc-card-ohlc"><span class="amber">${fmtPx(b.range_high)}</span><span>Range ${b.range_pct.toFixed(2)}%</span></div>
          </div>
          <div class="sfc-candle-card c3-sweep">
            <div class="sfc-card-hdr"><span class="amber">${b.lookback_candles}-CANDLE LOW</span><span class="${isLong ? "red" : "green"}">${isLong ? "SL ANCHOR" : "SELL BREAK"}</span></div>
            <div class="sfc-card-rule">Lowest low across base bars #${b.start_bar}–#${b.end_bar}</div>
            <div class="sfc-card-ohlc"><span class="amber">${fmtPx(b.range_low)}</span></div>
          </div>
          <div class="sfc-candle-card ${b.trig_ohlc ? (isLong ? "c4-exp" : "c4-exp short") : "c4-wait"}" style="grid-column: span 2;">
            <div class="sfc-card-hdr"><span class="${b.trig_ohlc ? (isLong ? "green" : "red") : "cyan"}">CANDLE ${b.lookback_candles + 1} BREAKOUT</span><span>${b.trig_ohlc ? "TRIGGERED" : "WATCHING"}</span></div>
            <div class="sfc-card-rule">${isLong ? `High breaks above ${fmtPx(b.range_high)} · SL = ${fmtPx(p.levels.stop)}` : `Low breaks below ${fmtPx(b.range_low)} · SL = ${fmtPx(p.levels.stop)}`}</div>
            <div class="sfc-card-ohlc">${trigTxt}</div>
          </div>
        </div>
        <div class="insp-scores">
          <div class="insp-kv"><span>ENTRY</span><span class="amber">${fmtPx(p.levels.entry)}</span></div>
          <div class="insp-kv"><span>STOP LOSS (${b.lookback_candles}B ${isLong ? "LOW" : "HIGH"})</span><span class="red">${fmtPx(p.levels.stop)}</span></div>
          <div class="insp-kv"><span>TARGET 1 (1:${b.rr_t1}R)</span><span class="green">${fmtPx(p.levels.t1)}</span></div>
          <div class="insp-kv"><span>TARGET 2 (${b.rr_t2 ? "1:" + b.rr_t2 + "R" : "OFF"})</span><span class="green">${fmtPx(p.levels.t2)}</span></div>
        </div>
      `;
      return;
    }

    if (p.model === "sfc3" && p.sfc) {
      const s = p.sfc;
      const fmtCandleOhlc = (c) =>
        c
          ? `<span>O:${fmtPx(c.o)}</span><span>H:${fmtPx(c.h)}</span><span>L:${fmtPx(c.l)}</span><span>C:${fmtPx(c.c)}</span>`
          : `<span>Awaiting live expansion candle breakout...</span>`;
      const isLong = !!p.bull;
      const c0Info = s.c0 ? ` · Prev C0 ${isLong ? "Bull" : "Bear"} (${fmtPx(s.c0.o)}→${fmtPx(s.c0.c)})` : "";
      const c1Rule = (isLong ? "Bullish closing (C1.C > C1.O)" : "Bearish closing (C1.C < C1.O)") + c0Info;
      const c2Rule = isLong
        ? `C1 Close (${fmtPx(s.c1.c)}) > C2 Close (${fmtPx(s.c2.c)}) · SL at C2 Low (${fmtPx(s.c2.l)})`
        : `C1 Close (${fmtPx(s.c1.c)}) < C2 Close (${fmtPx(s.c2.c)}) · SL at C2 High (${fmtPx(s.c2.h)})`;
      const c3Rule = isLong
        ? `C3 Close (${fmtPx(s.c3.c)}) < C2 Open (${fmtPx(s.c2.o)})`
        : `C3 Close (${fmtPx(s.c3.c)}) > C2 Open (${fmtPx(s.c2.o)})`;
      const c4Rule = s.c4
        ? `Enter at C4 Open (${fmtPx(p.levels.entry)}) · SL = ${isLong ? "C2 Low" : "C2 High"} (${fmtPx(p.levels.stop)})`
        : `Awaiting C4 Open entry · SL = ${isLong ? "C2 Low" : "C2 High"} (${fmtPx(p.levels.stop)})`;

      body.innerHTML = `
        <div class="insp-title">
          <span class="insp-name ${p.is_incomplete ? "cyan" : isLong ? "green" : "red"}">
            ${p.is_incomplete ? "Forming " : ""}${p.name}
          </span>
          <span class="pill ${isLong ? "pill-long" : "pill-short"}">${p.status_label}</span>
        </div>
        <div class="insp-scores">
          <div class="insp-kv"><span>MODEL SCORE</span><span class="amber">${p.score.toFixed(1)}</span></div>
          <div class="insp-kv"><span>TARGET 1 R:R</span><span class="cyan">1 : ${s.rr_t1}</span></div>
          <div class="insp-kv"><span>TARGET 2 R:R</span><span class="cyan">${s.rr_t2 ? "1 : " + s.rr_t2 : "OFF"}</span></div>
          <div class="insp-kv"><span>STOP RISK</span><span class="red">${fmtPx(s.risk_abs)} (${s.risk_pct.toFixed(2)}%)</span></div>
        </div>
        <div class="sfc-candle-grid">
          <div class="sfc-candle-card">
            <div class="sfc-card-hdr"><span class="amber">1 · CANDLE 1 (C1)</span><span class="${isLong ? "green" : "red"}">${isLong ? "BULL" : "BEAR"}</span></div>
            <div class="sfc-card-rule">${c1Rule}</div>
            <div class="sfc-card-ohlc">${fmtCandleOhlc(s.c1)}</div>
          </div>
          <div class="sfc-candle-card c3-sweep">
            <div class="sfc-card-hdr"><span class="amber">2 · CANDLE 2 (C2)</span><span class="amber">SL ANCHOR</span></div>
            <div class="sfc-card-rule">${c2Rule}</div>
            <div class="sfc-card-ohlc">${fmtCandleOhlc(s.c2)}</div>
          </div>
          <div class="sfc-candle-card">
            <div class="sfc-card-hdr"><span class="amber">3 · CANDLE 3 (C3)</span><span class="cyan">CONFIRM</span></div>
            <div class="sfc-card-rule">${c3Rule}</div>
            <div class="sfc-card-ohlc">${fmtCandleOhlc(s.c3)}</div>
          </div>
          <div class="sfc-candle-card ${s.c4 ? (isLong ? "c4-exp" : "c4-exp short") : "c4-wait"}">
            <div class="sfc-card-hdr"><span class="${s.c4 ? (isLong ? "green" : "red") : "cyan"}">4 · ENTRY (C4 OPEN)</span><span>${s.c4 ? "TRIGGERED" : "PENDING"}</span></div>
            <div class="sfc-card-rule">${c4Rule}</div>
            <div class="sfc-card-ohlc">${fmtCandleOhlc(s.c4)}</div>
          </div>
        </div>
        <div class="insp-scores">
          <div class="insp-kv"><span>ENTRY (C4 OPEN)</span><span class="amber">${fmtPx(p.levels.entry)}</span></div>
          <div class="insp-kv"><span>STOP LOSS (${isLong ? "C2 LOW" : "C2 HIGH"})</span><span class="red">${fmtPx(p.levels.stop)}</span></div>
          <div class="insp-kv"><span>TARGET 1 (1:${s.rr_t1}R)</span><span class="green">${fmtPx(p.levels.t1)}</span></div>
          <div class="insp-kv"><span>TARGET 2 (${s.rr_t2 ? "1:" + s.rr_t2 + "R" : "OFF"})</span><span class="green">${fmtPx(p.levels.t2)}</span></div>
          <div class="insp-kv"><span>3-BASE LOW</span><span class="cyan">${fmtPx(s.base_low)}</span></div>
          <div class="insp-kv"><span>3-BASE HIGH</span><span class="cyan">${fmtPx(s.base_high)}</span></div>
        </div>
      `;
      return;
    }
  }

  // =========================================================================
  // ORDER EXECUTION TICKET (BUY/SELL + SL & TARGET)
  // =========================================================================
  function loadPatternIntoTicket(p, targetSlot = "t1") {
    if (!p) return;
    setSide(p.bull ? "buy" : "sell");
    const entryPx = p.levels.entry || p.levels.entry_after_c;
    const stopPx = p.levels.stop;
    const tgtPx = targetSlot === "t2" && p.levels.t2 ? p.levels.t2 : p.levels.t1;

    document.getElementById("ordType").value = "limit_order";
    document.getElementById("limitPriceGroup").classList.remove("hidden");
    if (entryPx) document.getElementById("ordLimitPrice").value = cleanPriceInput(entryPx);
    if (stopPx) document.getElementById("ordStopLoss").value = cleanPriceInput(stopPx);
    if (tgtPx) document.getElementById("ordTakeProfit").value = cleanPriceInput(tgtPx);

    const refEl = document.getElementById("patternRefTag");
    if (p.model === "sfc3" && p.sfc) {
      refEl.textContent = `LOADED: ${p.is_incomplete ? "Forming " : ""}${p.name} (1:${p.sfc.rr_t1}R · SL ${fmtPx(stopPx)})`;
    } else if (p.model === "breakout" && p.breakout) {
      refEl.textContent = `LOADED: ${p.name} (1:${p.breakout.rr_t1}R · SL ${fmtPx(stopPx)})`;
    } else {
      refEl.textContent = `LOADED: ${p.is_incomplete ? "Potential " : ""}${p.name} (Score ${p.score.toFixed(1)})`;
    }
    refEl.classList.remove("hidden");
    updateRiskReward();
  }

  function setSide(side) {
    state.side = side;
    document.getElementById("btnSideBuy").classList.toggle("active", side === "buy");
    document.getElementById("btnSideSell").classList.toggle("active", side === "sell");
    updateSubmitButtonLabel();
    updateRiskReward();
  }

  function updateSubmitButtonLabel() {
    const btn = document.getElementById("btnSubmitOrder");
    const sideTxt = state.side === "buy" ? "BUY / LONG" : "SELL / SHORT";
    const modeTxt = state.execMode === "live" ? "LIVE INDIA PROD" : "PAPER SIM";
    btn.textContent = `SUBMIT ${sideTxt} BRACKET (${modeTxt})`;
    btn.className = `submit-order-btn ${state.side}`;
  }

  function updateRiskReward() {
    const ordType = document.getElementById("ordType").value;
    const lastPx = state.ticker?.close || (state.candles.length ? state.candles[state.candles.length - 1].close : 0);
    const entry = ordType === "market_order" ? lastPx : parseFloat(document.getElementById("ordLimitPrice").value);
    const sl = parseFloat(document.getElementById("ordStopLoss").value);
    const tp = parseFloat(document.getElementById("ordTakeProfit").value);

    const slHint = document.getElementById("slPctHint");
    const tpHint = document.getElementById("tpPctHint");
    const rrEl = document.getElementById("rrRatio");
    const riskEl = document.getElementById("rrRisk");
    const rewEl = document.getElementById("rrReward");

    if (!entry || !isFinite(entry)) {
      slHint.textContent = "--";
      tpHint.textContent = "--";
      rrEl.textContent = "--";
      riskEl.textContent = "--";
      rewEl.textContent = "--";
      return;
    }

    let risk = null;
    let reward = null;
    if (isFinite(sl) && sl > 0) {
      const pct = ((sl - entry) / entry) * 100;
      slHint.textContent = `${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%`;
      risk = Math.abs(entry - sl);
      riskEl.textContent = fmtPx(risk);
    } else {
      slHint.textContent = "--";
      riskEl.textContent = "--";
    }

    if (isFinite(tp) && tp > 0) {
      const pct = ((tp - entry) / entry) * 100;
      tpHint.textContent = `${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%`;
      reward = Math.abs(tp - entry);
      rewEl.textContent = fmtPx(reward);
    } else {
      tpHint.textContent = "--";
      rewEl.textContent = "--";
    }

    if (risk && reward && risk > 0) {
      rrEl.textContent = `1 : ${(reward / risk).toFixed(2)}`;
    } else {
      rrEl.textContent = "--";
    }
  }

  async function handleOrderSubmit() {
    const orderPayload = {
      mode: state.execMode,
      bridge_mode: state.bridgeMode,
      symbol: state.symbol,
      side: state.side,
      order_type: document.getElementById("ordType").value,
      size: Number(document.getElementById("ordSize").value || 1),
      leverage: Number(document.getElementById("ordLeverage")?.value || 20),
      limit_price: document.getElementById("ordLimitPrice").value || null,
      stop_loss: document.getElementById("ordStopLoss").value || null,
      take_profit: document.getElementById("ordTakeProfit").value || null,
      stop_trigger_method: document.getElementById("ordTriggerMethod").value,
      pattern_ref: state.selectedPattern ? `${state.selectedPattern.name} (${state.selectedPattern.score.toFixed(1)})` : "",
    };

    if (state.execMode === "live") {
      if (!state.hasCredentials) {
        showOrderFeedback(false, "API Keys required for LIVE INDIA PROD. Open F6 KEYS first.");
        openModal("modalKeys");
        return;
      }
      state.pendingLiveOrder = orderPayload;
      document.getElementById("confirmOrderSummary").innerHTML = `
        <div><strong>ENVIRONMENT:</strong> <span class="red">DELTA EXCHANGE INDIA PRODUCTION (LIVE)</span></div>
        <div><strong>SYMBOL:</strong> <span class="amber">${orderPayload.symbol}</span> &nbsp;|&nbsp; <strong>SIDE:</strong> <span class="${orderPayload.side === "buy" ? "green" : "red"}">${orderPayload.side.toUpperCase()}</span></div>
        <div><strong>TYPE:</strong> ${orderPayload.order_type.toUpperCase()} &nbsp;|&nbsp; <strong>QTY:</strong> ${orderPayload.size} contracts</div>
        <div><strong>LIMIT ENTRY:</strong> ${orderPayload.order_type === "market_order" ? "MARKET" : orderPayload.limit_price || "--"}</div>
        <div><strong>BRACKET STOP LOSS:</strong> <span class="red">${orderPayload.stop_loss || "NONE"}</span></div>
        <div><strong>BRACKET TAKE PROFIT:</strong> <span class="green">${orderPayload.take_profit || "NONE"}</span></div>
        <div><strong>TRIGGER METHOD:</strong> ${orderPayload.stop_trigger_method}</div>
      `;
      openModal("modalConfirmOrder");
      return;
    }

    await executeOrder(orderPayload);
  }

  async function executeOrder(payload) {
    try {
      const res = await apiPost("/api/orders", payload);
      if (res.success) {
        showOrderFeedback(true, `${res.mode || payload.mode.toUpperCase()} ORDER ${res.status || "SUBMITTED"} — ${payload.side.toUpperCase()} ${payload.size} ${payload.symbol}`);
        refreshAccount();
        refreshLogs();
      } else {
        const msg = res.error?.message || res.error?.code || JSON.stringify(res.error || res);
        showOrderFeedback(false, `ORDER REJECTED: ${msg}`);
      }
    } catch (err) {
      showOrderFeedback(false, `EXECUTION ERROR: ${err.message}`);
    }
  }

  function showOrderFeedback(ok, msg) {
    const el = document.getElementById("orderFeedback");
    el.textContent = msg;
    el.className = `order-feedback ${ok ? "ok" : "err"}`;
  }

  // =========================================================================
  // ACCOUNT / LIVE FUND BALANCE / DECOUPLED POSITIONS & ORDER BOOK
  // =========================================================================
  async function refreshAccount() {
    try {
      const acc = await apiGet(`/api/account?mode=${state.execMode}`);
      const modeText = state.execMode === "live" ? "LIVE INDIA PROD" : "PAPER SIM";
      document.getElementById("posModeLbl").textContent = modeText;
      document.getElementById("ordModeLbl").textContent = modeText;

      if (!acc.success && acc.needs_credentials) {
        state.positions = [];
        state.openOrders = [];
        state.orderHistory = [];
        state.balanceSummary = null;
        renderFundBalance(null, true);
        syncTradeOverlaysToChart();
        document.getElementById("tabBadgePos").textContent = "0";
        document.getElementById("tabBadgeOrd").textContent = "0";
        document.getElementById("tbodyPositions").innerHTML = `<tr><td colspan="13" class="empty-td">${acc.error}</td></tr>`;
        document.getElementById("tbodyOpenOrders").innerHTML = `<tr><td colspan="11" class="empty-td">Open F6 KEYS to connect Delta Exchange India Prod order book.</td></tr>`;
        return;
      }

      state.positions = acc.positions || [];
      state.openOrders = acc.open_orders || [];
      state.orderHistory = acc.history || [];
      state.balanceSummary = acc.balance_summary || null;

      renderFundBalance(state.balanceSummary, false, acc.live_wallet);
      updateOrderSizeHint();
      renderPositionsTable();
      renderOrderBookTable();
      syncTradeOverlaysToChart();
    } catch (_) {}
  }

  function renderFundBalance(bal, needsKeys, liveWallet) {
    const fBal = document.getElementById("fundBalVal");
    const fAvail = document.getElementById("fundAvailVal");
    const fMargin = document.getElementById("fundMarginVal");
    const pBal = document.getElementById("posBalLbl");
    const pAvail = document.getElementById("posAvailLbl");
    const pMargin = document.getElementById("posMarginLbl");
    const pUpnl = document.getElementById("posUnrealizedLbl");

    if (needsKeys || !bal) {
      fBal.textContent = "KEY REQ";
      fAvail.textContent = "--";
      fMargin.textContent = "--";
      pBal.textContent = "KEY REQUIRED";
      pAvail.textContent = "--";
      pMargin.textContent = "--";
      pUpnl.textContent = "--";
      return;
    }

    const asset = bal.asset_symbol || "USD";
    const fmtAmt = (v) =>
      `${Number(v || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ${asset}`;
    const totalMargin =
      bal.used_margin !== undefined && bal.used_margin !== null
        ? Number(bal.used_margin)
        : Number(bal.position_margin || 0) + Number(bal.order_margin || 0);
    const upnl = Number(bal.unrealized_pnl || 0);

    // If in PAPER mode but user connected live keys, show live India balance tag as tooltip
    const liveNote = liveWallet ? ` (Live: ${liveWallet.balance} ${liveWallet.asset_symbol})` : "";
    fBal.textContent = fmtAmt(bal.balance);
    fBal.title = `Total Fund Balance${liveNote}`;
    fAvail.textContent = fmtAmt(bal.available_balance);
    fMargin.textContent = fmtAmt(totalMargin);

    pBal.textContent = fmtAmt(bal.balance);
    pAvail.textContent = fmtAmt(bal.available_balance);
    pMargin.textContent = fmtAmt(totalMargin);
    pUpnl.textContent = `${upnl >= 0 ? "+" : ""}${upnl.toFixed(2)} ${asset}`;
    pUpnl.className = upnl >= 0 ? "green" : "red";
    updateAlgoSizingPreview();
  }

  function renderPositionsTable() {
    const posTbody = document.getElementById("tbodyPositions");
    const positions = state.positions || [];
    document.getElementById("tabBadgePos").textContent = positions.length;

    if (!positions.length) {
      posTbody.innerHTML = `<tr><td colspan="13" class="empty-td">No open positions (${state.execMode === "live" ? "LIVE INDIA PROD" : "PAPER SIM"}). Place a Market or marketable Limit order to see live positions mapped here and plotted on the chart.</td></tr>`;
      return;
    }

    posTbody.innerHTML = positions
      .map((p) => {
        const sym = p.symbol || "--";
        const isLong = p.side === "buy";
        const isCurrent = sym.toUpperCase() === state.symbol.toUpperCase();
        const sizeStr = p.size_display || `${isLong ? "+" : "-"}${p.contracts || p.size}`;
        const notional = Number(p.notional_usd || 0);
        const entry = Number(p.entry_price || 0);
        const tp = p.take_profit;
        const sl = p.stop_loss;
        const idxPx = p.index_price;
        const markPx = p.mark_price;
        const liqPx = p.liquidation_price;
        const liqDist = p.liq_distance_pct;
        const margin = Number(p.margin_usd || 0);
        const upnl = Number(p.unrealized_pnl_usd || 0);
        const roe = Number(p.roe_pct || 0);
        const upnlCls = upnl >= 0 ? "green" : "red";

        return `<tr data-pos-row="${p.id}">
          <td style="text-align:center;"><input type="checkbox" class="pos-row-chk" data-pos-id="${p.id}" /></td>
          <td>
            <div class="pos-sym-cell" data-switch-sym="${sym}" title="Click to open ${sym} on chart">
              <span class="pos-side-bar ${isLong ? "long" : "short"}"></span>
              <div class="pos-sym-stack">
                ${isCurrent ? `<span class="pos-current-tag">Current</span>` : ""}
                <span class="pos-sym-name">${sym}</span>
              </div>
            </div>
          </td>
          <td class="num ${isLong ? "green" : "red"}"><strong>${sizeStr}</strong></td>
          <td class="num">${notional.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} <span style="color:#6e8098">USD</span></td>
          <td class="num">${fmtPx(entry)}</td>
          <td>
            <div class="tpsl-cell">
              <div class="tpsl-lines">
                <div><span class="lbl">TP (USD):</span> <span class="${tp ? "green" : ""}">${tp ? fmtPx(Number(tp)) : "--"}</span></div>
                <div><span class="lbl">SL (USD):</span> <span class="${sl ? "red" : ""}">${sl ? fmtPx(Number(sl)) : "--"}</span></div>
              </div>
              <div class="tpsl-actions">
                <button class="icon-sq-btn" data-edit-tpsl="${p.id}" title="Edit TP / SL (or drag lines directly on chart)">✎</button>
                <button class="icon-sq-btn" data-focus-pos-chart="${sym}" title="Show & drag TP/SL on chart">◎</button>
              </div>
            </div>
          </td>
          <td class="num">${fmtPx(Number(idxPx))}</td>
          <td class="num">${fmtPx(Number(markPx))}</td>
          <td class="num">
            <div class="stack-num">
              <span class="red">${liqPx ? fmtPx(Number(liqPx)) : "--"}</span>
              <span class="stack-sub red">${liqDist !== null && liqDist !== undefined ? liqDist.toFixed(2) + "%" : "--"}</span>
            </div>
          </td>
          <td class="num">${margin.toFixed(2)} <span style="color:#6e8098">USD</span></td>
          <td class="num">
            <div class="stack-num">
              <span class="${upnlCls}"><strong>${upnl >= 0 ? "+" : ""}${upnl.toFixed(2)} USD</strong></span>
              <span class="stack-sub ${upnlCls}">${roe >= 0 ? "+" : ""}${roe.toFixed(2)}%</span>
            </div>
          </td>
          <td class="act"><button class="icon-sq-btn" data-share-pos="${p.id}" title="Copy position PnL snapshot">⤴</button></td>
          <td class="act"><button class="icon-sq-btn close-x" data-close-pos="${p.id}" data-pos-sym="${sym}" data-pos-side="${p.side}" data-pos-sz="${p.contracts || p.size}" data-pos-pid="${p.product_id || 0}" title="Close Position at Market">✕</button></td>
        </tr>`;
      })
      .join("");
  }

  function renderOrderBookTable() {
    const ordTbody = document.getElementById("tbodyOpenOrders");
    const histTbody = document.getElementById("tbodyOrderHistory");
    const openOrders = state.openOrders || [];
    const history = state.orderHistory || [];

    document.getElementById("tabBadgeOrd").textContent = openOrders.length;
    document.getElementById("ordOpenCount").textContent = openOrders.length;
    document.getElementById("ordHistCount").textContent = history.length;

    ordTbody.innerHTML = openOrders.length
      ? openOrders
          .map((o) => {
            const sym = o.symbol || o.product_symbol || "--";
            const px = o.limit_price || o.stop_price;
            const oType = (o.stop_order_type || o.order_type || "limit").replace(/_/g, " ").toUpperCase();
            return `<tr>
              <td>#${o.id}</td>
              <td class="amber" style="cursor:pointer" data-switch-sym="${sym}"><strong>${sym}</strong></td>
              <td><span class="pill ${o.side === "buy" ? "pill-long" : "pill-short"}">${(o.side || "").toUpperCase()}</span></td>
              <td>${oType}</td>
              <td class="num">${o.size}</td>
              <td class="num amber">${fmtPx(Number(px))}</td>
              <td>${(o.trigger_method || "mark_price").replace("_price", "").toUpperCase()}</td>
              <td class="num green">${o.take_profit ? fmtPx(Number(o.take_profit)) : "--"}</td>
              <td class="num red">${o.stop_loss ? fmtPx(Number(o.stop_loss)) : "--"}</td>
              <td><span class="pill pill-forming">${(o.state || "OPEN").toUpperCase()}</span></td>
              <td class="act">
                <button class="micro-btn" data-focus-pos-chart="${sym}" title="Plot on chart">CHART</button>
                <button class="act-btn danger" data-cancel-ord="${o.id}" data-ord-pid="${o.product_id || 0}">CXL</button>
              </td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="11" class="empty-td">No open resting orders in Order Book.</td></tr>`;

    histTbody.innerHTML = history.length
      ? history
          .map((h) => {
            const pnl = Number(h.pnl_usd || 0);
            const pct = Number(h.pnl_pct || 0);
            const cls = pnl >= 0 ? "green" : "red";
            return `<tr>
              <td>#${h.id}</td>
              <td class="amber">${h.symbol}</td>
              <td><span class="pill ${h.side === "buy" ? "pill-long" : "pill-short"}">${(h.side || "").toUpperCase()}</span></td>
              <td class="num">${h.size}</td>
              <td class="num">${fmtPx(Number(h.entry_price))}</td>
              <td class="num">${fmtPx(Number(h.exit_price))}</td>
              <td><span class="pill pill-muted">${h.close_reason || "CLOSED"}</span></td>
              <td class="num ${cls}">${pnl >= 0 ? "+" : ""}${pnl.toFixed(2)}</td>
              <td class="num ${cls}">${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%</td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="9" class="empty-td">No filled/closed executions yet.</td></tr>`;
  }

  function syncPaneTradeOverlays(pane) {
    if (!pane || !pane.chart) return;
    const sym = (pane.symbol || "").toUpperCase();
    // Plot ONLY open positions (size > 0, not closed)
    const symPos = (state.positions || []).filter((p) => {
      if ((p.symbol || "").toUpperCase() !== sym) return false;
      if ((p.status || "OPEN").toUpperCase() === "CLOSED") return false;
      return Math.abs(Number(p.contracts ?? p.size ?? 0)) > 0;
    });
    // Collect child TP/SL order IDs already attached to open positions so they are not duplicated
    const attachedChildIds = new Set();
    for (const p of symPos) {
      if (p.tp_order_id) attachedChildIds.add(String(p.tp_order_id));
      if (p.sl_order_id) attachedChildIds.add(String(p.sl_order_id));
    }
    // Plot ONLY pending / unfilled orders (never executed/filled/cancelled orders)
    const symOrd = (state.openOrders || []).filter((o) => {
      if ((o.symbol || "").toUpperCase() !== sym) return false;
      const st = (o.state || "open").toLowerCase();
      if (st !== "open" && st !== "pending") return false;
      if (o.unfilled_size !== undefined && Number(o.unfilled_size) <= 0) return false;
      if (attachedChildIds.has(String(o.id))) return false;
      return true;
    });
    pane.chart.setShowTradeOverlays(state.showTradeOverlays);
    pane.chart.setTradeOverlays(symPos, symOrd);
  }

  function syncTradeOverlaysToChart() {
    for (let i = 0; i < state.layoutCount; i++) {
      syncPaneTradeOverlays(state.panes[i]);
    }
  }

  function initVerticalSplitResizer() {
    const mainCol = document.querySelector(".bb-main-col");
    const handle = document.getElementById("mainSplitResizer");
    if (!mainCol || !handle) return;

    const saved = localStorage.getItem("delta_chart_split_pct");
    if (saved) {
      const pct = Math.max(20, Math.min(82, parseFloat(saved)));
      if (isFinite(pct)) mainCol.style.setProperty("--chart-split", `${pct}%`);
    }

    let dragging = false;

    handle.addEventListener("mousedown", (e) => {
      e.preventDefault();
      dragging = true;
      handle.classList.add("dragging");
      document.body.style.cursor = "row-resize";
      document.body.style.userSelect = "none";
    });

    window.addEventListener("mousemove", (e) => {
      if (!dragging) return;
      const rect = mainCol.getBoundingClientRect();
      if (rect.height <= 0) return;
      const relY = e.clientY - rect.top;
      const pct = Math.max(20, Math.min(82, (relY / rect.height) * 100));
      mainCol.style.setProperty("--chart-split", `${pct.toFixed(1)}%`);
      localStorage.setItem("delta_chart_split_pct", pct.toFixed(1));
    });

    window.addEventListener("mouseup", () => {
      if (!dragging) return;
      dragging = false;
      handle.classList.remove("dragging");
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    });

    handle.addEventListener("dblclick", () => {
      mainCol.style.setProperty("--chart-split", "54%");
      localStorage.setItem("delta_chart_split_pct", "54");
    });
  }

  function updateHorizontalScrollbar(vp) {
    const thumb = document.getElementById("hscrollThumb");
    const rangeEl = document.getElementById("hscrollRange");
    if (!thumb || !rangeEl || !vp || !vp.total) return;

    const widthPct = Math.max(8, Math.min(100, vp.widthFrac * 100));
    const maxLeft = Math.max(0, 100 - widthPct);
    const leftPct = Math.max(0, Math.min(maxLeft, vp.startFrac * 100));
    thumb.style.width = `${widthPct.toFixed(2)}%`;
    thumb.style.left = `${leftPct.toFixed(2)}%`;

    if (vp.startTime && vp.endTime) {
      const fmtDt = (sec) => {
        const d = new Date(sec * 1000);
        const mo = String(d.getMonth() + 1).padStart(2, "0");
        const da = String(d.getDate()).padStart(2, "0");
        const hr = String(d.getHours()).padStart(2, "0");
        const mn = String(d.getMinutes()).padStart(2, "0");
        return `${mo}/${da} ${hr}:${mn}`;
      };
      rangeEl.textContent = `${fmtDt(vp.startTime)} → ${fmtDt(vp.endTime)}`;
    } else {
      rangeEl.textContent = "--";
    }
  }

  function initHorizontalScrollbar() {
    const track = document.getElementById("hscrollTrack");
    const thumb = document.getElementById("hscrollThumb");
    const btnL = document.getElementById("btnScrollLeft");
    const btnR = document.getElementById("btnScrollRight");
    const bar = document.getElementById("chartHScrollBar");
    if (!track || !thumb) return;

    let dragging = false;
    let dragStartX = 0;
    let dragStartLeftPct = 0;

    thumb.addEventListener("mousedown", (e) => {
      e.preventDefault();
      e.stopPropagation();
      dragging = true;
      dragStartX = e.clientX;
      dragStartLeftPct = parseFloat(thumb.style.left) || 0;
      thumb.classList.add("dragging");
      document.body.style.cursor = "grabbing";
    });

    window.addEventListener("mousemove", (e) => {
      if (!dragging || !chart) return;
      const rect = track.getBoundingClientRect();
      if (rect.width <= 0) return;
      const widthPct = parseFloat(thumb.style.width) || 20;
      const maxLeft = Math.max(0.001, 100 - widthPct);
      const dxPct = ((e.clientX - dragStartX) / rect.width) * 100;
      const nextLeft = Math.max(0, Math.min(maxLeft, dragStartLeftPct + dxPct));
      chart.setScrollFraction(nextLeft / maxLeft);
    });

    window.addEventListener("mouseup", () => {
      if (!dragging) return;
      dragging = false;
      thumb.classList.remove("dragging");
      document.body.style.cursor = "";
    });

    track.addEventListener("mousedown", (e) => {
      if (e.target === thumb || !chart) return;
      const rect = track.getBoundingClientRect();
      const clickFrac = (e.clientX - rect.left) / Math.max(1, rect.width);
      const widthFrac = (parseFloat(thumb.style.width) || 20) / 100;
      const maxLeftFrac = Math.max(0.001, 1 - widthFrac);
      const target = Math.max(0, Math.min(1, (clickFrac - widthFrac / 2) / maxLeftFrac));
      chart.setScrollFraction(target);
    });

    btnL?.addEventListener("click", () => {
      if (chart) chart.scrollHorizontal(-Math.max(8, Math.round(chart.viewCount * 0.2)));
    });
    btnR?.addEventListener("click", () => {
      if (chart) chart.scrollHorizontal(Math.max(8, Math.round(chart.viewCount * 0.2)));
    });

    bar?.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        if (!chart) return;
        const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
        chart.scrollHorizontal(Math.sign(delta) * Math.max(4, Math.round(chart.viewCount * 0.1)));
      },
      { passive: false }
    );
  }

  function getScripLeverageSpec(meta, sym = state.symbol) {
    const maxLev = Math.max(1, Math.round(Number(meta?.max_leverage || 20)));
    const defaultLev = Math.max(1, Math.min(maxLev, Math.round(Number(meta?.default_leverage || Math.min(20, maxLev)))));
    const currentLev = Number(meta?.current_leverage || 0);
    const initialMargin = meta?.initial_margin || null;
    const optsRaw =
      Array.isArray(meta?.leverage_options) && meta.leverage_options.length
        ? meta.leverage_options
        : [1, 2, 5, 10, 20].filter((x) => x <= maxLev);
    const options = Array.from(
      new Set(optsRaw.map((v) => Math.max(1, Math.round(Number(v)))).filter((v) => v <= maxLev))
    ).sort((a, b) => a - b);
    if (!options.includes(maxLev)) options.push(maxLev);

    const savedForSym = Number(state.algo?.leverageBySymbol?.[sym] || 0);
    const prevOrdVal = Number(document.getElementById("ordLeverage")?.value || 0);
    let targetLev = 0;
    if (savedForSym >= 1 && savedForSym <= maxLev) targetLev = Math.round(savedForSym);
    else if (currentLev >= 1 && currentLev <= maxLev) targetLev = Math.round(currentLev);
    else if (prevOrdVal >= 1 && prevOrdVal <= maxLev) targetLev = Math.round(prevOrdVal);
    else targetLev = defaultLev;

    if (!options.includes(targetLev) && targetLev >= 1 && targetLev <= maxLev) {
      options.push(targetLev);
      options.sort((a, b) => a - b);
    }
    return { maxLev, defaultLev, currentLev: currentLev > 0 ? Math.round(currentLev) : 0, initialMargin, options, targetLev };
  }

  function resolvePaneLeverage(pane) {
    const sym = pane?.symbol || state.symbol;
    const meta = pane?.productMeta;
    const maxLev = Math.max(1, Math.round(Number(meta?.max_leverage || 200)));
    const raw =
      Number(state.algo?.leverageBySymbol?.[sym] || 0) ||
      Number(meta?.current_leverage || 0) ||
      (pane && pane.index === state.activePaneIdx ? Number(document.getElementById("ordLeverage")?.value || 0) : 0) ||
      Number(state.algo?.leverage || 0) ||
      Number(meta?.default_leverage || 0) ||
      20;
    return Math.max(1, Math.min(maxLev, Math.round(raw)));
  }

  function syncLeverageControlForProduct(meta) {
    const sel = document.getElementById("ordLeverage");
    const lbl = document.getElementById("ordLeverageLabel");
    const cfgSel = document.getElementById("cfg_leverage");
    const cfgSym = document.getElementById("cfgLevSymbol");
    const cfgLbl = document.getElementById("cfgLevLabel");
    const cfgHint = document.getElementById("cfgLevHint");
    const algoSel = document.getElementById("algoLeverage");
    const algoLbl = document.getElementById("algoLeverageLabel");
    if (!sel && !cfgSel && !algoSel) return;

    const spec = getScripLeverageSpec(meta, state.symbol);
    const optHtml = spec.options.map((v) => `<option value="${v}">${v}x</option>`).join("");
    const titleTxt = `${state.symbol}: Delta Exchange max leverage is ${spec.maxLev}x${spec.initialMargin ? ` (Init Margin ${spec.initialMargin}%)` : ""}`;

    [sel, cfgSel, algoSel].forEach((el) => {
      if (!el) return;
      el.innerHTML = optHtml;
      el.value = String(spec.options.includes(spec.targetLev) ? spec.targetLev : spec.options[spec.options.length - 1]);
      el.title = titleTxt;
    });

    if (lbl) lbl.textContent = `LEVERAGE (MAX ${spec.maxLev}X)`;
    if (cfgSym) cfgSym.textContent = state.symbol;
    if (cfgLbl) cfgLbl.textContent = `Order Leverage (Max ${spec.maxLev}x)`;
    if (cfgHint) {
      cfgHint.textContent = `${state.symbol}: Delta Exchange tiers 1x–${spec.maxLev}x${spec.initialMargin ? ` · Init Margin ${spec.initialMargin}%` : ""}${spec.currentLev ? ` · Exchange Live: ${spec.currentLev}x` : ""}`;
    }
    if (algoLbl) algoLbl.textContent = `Algo Leverage (${state.symbol} · Max ${spec.maxLev}x)`;

    state.algo.leverage = Number(sel?.value || cfgSel?.value || spec.targetLev);
    updateAlgoSizingPreview();
    renderAlgoChartToggles();
  }

  async function applyScripLeverage(rawLev, { syncExchange = true, source = "ui" } = {}) {
    const spec = getScripLeverageSpec(state.productMeta, state.symbol);
    const parsed = Math.round(Number(rawLev || spec.targetLev || 1));
    const effLev = Math.max(1, Math.min(spec.maxLev, isFinite(parsed) ? parsed : spec.defaultLev));

    ["ordLeverage", "cfg_leverage", "algoLeverage"].forEach((id) => {
      const el = document.getElementById(id);
      if (!el) return;
      const hasOpt = Array.from(el.options).some((o) => Number(o.value) === effLev);
      if (!hasOpt) {
        const opt = document.createElement("option");
        opt.value = String(effLev);
        opt.textContent = `${effLev}x`;
        el.appendChild(opt);
      }
      el.value = String(effLev);
    });

    if (!state.algo.leverageBySymbol || typeof state.algo.leverageBySymbol !== "object") {
      state.algo.leverageBySymbol = {};
    }
    state.algo.leverage = effLev;
    state.algo.leverageBySymbol[state.symbol] = effLev;
    const activePane = getActivePane();
    if (state.execMode !== "live") {
      if (state.productMeta) state.productMeta.current_leverage = effLev;
      if (activePane?.productMeta) activePane.productMeta.current_leverage = effLev;
    }

    const activePct = document.querySelector(".pct-chip.active");
    if (activePct) {
      applyFundPercentage(Number(activePct.dataset.fundPct));
    } else {
      updateOrderSizeHint();
    }
    saveAlgoConfig();
    updateAlgoSizingPreview();
    renderAlgoChartToggles();

    if (syncExchange && state.execMode === "live" && state.hasCredentials) {
      const res = await apiPost("/api/leverage", {
        mode: "live",
        symbol: state.symbol,
        product_id: state.productMeta?.id || null,
        leverage: effLev,
      });
      if (res.success) {
        if (state.productMeta) state.productMeta.current_leverage = effLev;
        if (activePane?.productMeta) activePane.productMeta.current_leverage = effLev;
        flashChartToast(`DELTA ${state.symbol} LEVERAGE SET TO ${effLev}X (LIVE)`);
        refreshLogs();
      } else {
        const msg = res.error?.message || res.error?.code || "Leverage update rejected";
        showOrderFeedback(false, `LEVERAGE ERR: ${msg}`);
      }
    } else if (source === "params" || source === "algo") {
      flashChartToast(`${state.symbol} LEVERAGE SET TO ${effLev}X`);
    }

    if (state.algo.enabled && syncExchange) {
      syncAlgoConfigToServer();
    }
    return effLev;
  }

  function getActiveContractValue() {
    const cv = parseFloat(state.productMeta?.contract_value);
    if (isFinite(cv) && cv > 0) return cv;
    const s = (state.symbol || "").toUpperCase();
    if (s.startsWith("BTC")) return 0.001;
    if (s.startsWith("ETH")) return 0.01;
    return 1.0;
  }

  function getOrderRefPrice() {
    const ordType = document.getElementById("ordType")?.value;
    const lim = parseFloat(document.getElementById("ordLimitPrice")?.value);
    const live = state.ticker?.close || state.ticker?.mark_price || (state.candles.length ? state.candles[state.candles.length - 1].close : 0);
    if (ordType === "limit_order" && isFinite(lim) && lim > 0) return lim;
    return live || 0;
  }

  function applyFundPercentage(pct) {
    const avail = Number(state.balanceSummary?.available_balance || 0);
    const px = getOrderRefPrice();
    const cv = getActiveContractValue();
    const lev = Math.max(1, Number(document.getElementById("ordLeverage")?.value || 20));

    if (avail <= 0 || px <= 0 || cv <= 0) {
      showOrderFeedback(false, "Available funds or live market price unavailable for % sizing.");
      return;
    }

    const marginPerContract = (px * cv) / lev;
    const usableFunds = avail * (pct / 100) * 0.995; // 0.5% fee/buffer
    const contracts = Math.floor(usableFunds / marginPerContract);
    const finalQty = Math.max(1, contracts);

    document.getElementById("ordSize").value = finalQty;
    document.querySelectorAll(".pct-chip").forEach((c) => {
      c.classList.toggle("active", Number(c.dataset.fundPct) === pct);
    });
    updateOrderSizeHint(contracts < 1 ? `Min 1 (>${pct}% avail)` : null);
    updateRiskReward();
  }

  function updateOrderSizeHint(overrideNote = null) {
    const hint = document.getElementById("ordSizeHint");
    if (!hint) return;
    if (overrideNote) {
      hint.textContent = overrideNote;
      return;
    }
    const qty = Math.max(0, Number(document.getElementById("ordSize")?.value || 0));
    const px = getOrderRefPrice();
    const cv = getActiveContractValue();
    const lev = Math.max(1, Number(document.getElementById("ordLeverage")?.value || 20));
    const underlying = state.productMeta?.underlying_asset || state.symbol.replace(/USD.*$/, "") || state.symbol;
    if (!qty || !px) {
      hint.textContent = "--";
      return;
    }
    const underQty = qty * cv;
    const reqMargin = (underQty * px) / lev;
    const asset = state.balanceSummary?.asset_symbol || "USD";
    hint.textContent = `${Number(underQty.toFixed(4))} ${underlying} · ~${reqMargin.toFixed(2)} ${asset}`;
  }

  async function handleChartLineDragged(dragged, newPrice) {
    const kind = dragged.kind;
    const item = dragged.item;
    try {
      if (kind === "pos_tp" || kind === "pos_sl") {
        const body = {
          mode: state.execMode,
          position_id: item.id,
          symbol: item.symbol,
          product_id: item.product_id,
          tp_order_id: item.tp_order_id,
          sl_order_id: item.sl_order_id,
        };
        if (kind === "pos_tp") body.take_profit = newPrice;
        if (kind === "pos_sl") body.stop_loss = newPrice;

        const res = await apiPost("/api/positions/tpsl", body);
        if (res.success) {
          flashChartToast(`UPDATED ${item.symbol} ${kind === "pos_tp" ? "TARGET (TP)" : "STOP LOSS (SL)"} → ${fmtPx(newPrice)} (${state.execMode.toUpperCase()})`);
          await refreshAccount();
          refreshLogs();
        } else {
          flashChartToast(`TP/SL UPDATE FAILED: ${res.error?.message || "Rejected"}`);
          syncTradeOverlaysToChart();
        }
        return;
      }

      if (kind === "ord_limit" || kind === "ord_tp" || kind === "ord_sl") {
        const body = {
          mode: state.execMode,
          order_id: item.id,
          product_id: item.product_id || 0,
        };
        if (kind === "ord_limit") body.limit_price = newPrice;
        if (kind === "ord_tp") body.take_profit = newPrice;
        if (kind === "ord_sl") body.stop_loss = newPrice;

        const res = await apiPost("/api/orders/modify", body);
        if (res.success) {
          const lbl = kind === "ord_limit" ? "LIMIT" : kind === "ord_tp" ? "TP" : "SL";
          flashChartToast(`MODIFIED ORD #${item.id} ${lbl} → ${fmtPx(newPrice)} (${state.execMode.toUpperCase()})`);
          await refreshAccount();
          refreshLogs();
        } else {
          flashChartToast(`ORDER MODIFY FAILED: ${res.error?.message || "Rejected"}`);
          syncTradeOverlaysToChart();
        }
      }
    } catch (err) {
      flashChartToast(`CHART EDIT ERROR: ${err.message}`);
    }
  }

  function flashChartToast(msg) {
    showChartBanner(msg);
    clearTimeout(state._toastTimer);
    state._toastTimer = setTimeout(hideChartBanner, 3200);
  }

  async function handleChartLineClose(btn) {
    const { kind, item } = btn;
    if (!item) return;

    if (kind === "pos_entry") {
      if (state.execMode === "live") {
        const ok = window.confirm(`CLOSE LIVE ${item.symbol} POSITION (${item.size_display || item.contracts}) AT MARKET?`);
        if (!ok) return;
      }
      const res = await apiPost("/api/positions/close", {
        mode: state.execMode,
        position_id: item.id,
        symbol: item.symbol,
        side: item.side,
        size: item.contracts || item.size,
        product_id: item.product_id || 0,
      });
      if (res.success) {
        flashChartToast(`CLOSED ${item.symbol} POSITION (${state.execMode.toUpperCase()})`);
        refreshAccount();
        refreshLogs();
      } else {
        flashChartToast(`CLOSE FAILED: ${res.error?.message || "Rejected"}`);
      }
      return;
    }

    if (kind === "pos_tp" || kind === "pos_sl") {
      if (state.execMode === "live") {
        const lbl = kind === "pos_tp" ? "Take Profit (TP)" : "Stop Loss (SL)";
        if (!window.confirm(`CANCEL LIVE ${item.symbol} ${lbl}?`)) return;
      }
      const res = await apiPost("/api/positions/tpsl", {
        mode: state.execMode,
        position_id: item.id,
        symbol: item.symbol,
        product_id: item.product_id,
        tp_order_id: item.tp_order_id,
        sl_order_id: item.sl_order_id,
        clear_tp: kind === "pos_tp",
        clear_sl: kind === "pos_sl",
      });
      if (res.success) {
        flashChartToast(`REMOVED ${item.symbol} ${kind === "pos_tp" ? "TARGET (TP)" : "STOP LOSS (SL)"}`);
        refreshAccount();
        refreshLogs();
      }
      return;
    }

    if (kind === "ord_limit") {
      if (state.execMode === "live") {
        if (!window.confirm(`CANCEL LIVE ORDER #${item.id} (${item.symbol})?`)) return;
      }
      const res = await apiPost("/api/orders/cancel", {
        mode: state.execMode,
        order_id: item.id,
        product_id: item.product_id || 0,
      });
      if (res.success) {
        flashChartToast(`CANCELLED ORDER #${item.id} (${item.symbol})`);
        refreshAccount();
        refreshLogs();
      }
      return;
    }

    if (kind === "ord_tp" || kind === "ord_sl") {
      const body = { mode: state.execMode, order_id: item.id, product_id: item.product_id || 0 };
      if (kind === "ord_tp") body.take_profit = null;
      if (kind === "ord_sl") body.stop_loss = null;
      // Clear bracket leg on paper order
      if (state.execMode === "paper") {
        const res = await apiPost("/api/orders/cancel", { mode: "paper", order_id: item.id });
        if (res.success) {
          flashChartToast(`CANCELLED ORDER #${item.id}`);
          refreshAccount();
        }
      }
    }
  }

  function openEditTpSlModal(pos) {
    state.editingPosition = pos;
    document.getElementById("editTpSlTitle").textContent = `EDIT TP / SL // ${pos.symbol} (${pos.side === "buy" ? "LONG" : "SHORT"})`;
    document.getElementById("editTpSlMeta").innerHTML = `
      <strong>Size:</strong> ${pos.size_display || pos.contracts} &nbsp;|&nbsp;
      <strong>Entry:</strong> ${fmtPx(pos.entry_price)} &nbsp;|&nbsp;
      <strong>Mark:</strong> ${fmtPx(pos.mark_price)} &nbsp;|&nbsp;
      <strong>Est. Liq:</strong> <span class="red">${pos.liquidation_price ? fmtPx(pos.liquidation_price) : "--"}</span>
    `;
    document.getElementById("editTpInput").value = pos.take_profit ? cleanPriceInput(pos.take_profit) : "";
    document.getElementById("editSlInput").value = pos.stop_loss ? cleanPriceInput(pos.stop_loss) : "";
    openModal("modalEditTpSl");
  }

  async function refreshLogs() {
    try {
      const res = await apiGet("/api/logs");
      const tbody = document.getElementById("tbodyLogs");
      const logs = res.logs || [];
      tbody.innerHTML = logs.length
        ? logs
            .map((l) => {
              const t = new Date(l.ts).toTimeString().slice(0, 8);
              return `<tr>
                <td>${t}</td>
                <td class="${l.source.includes("MCP") ? "cyan" : "amber"}">${l.source}</td>
                <td>${l.method}</td>
                <td>${l.endpoint}</td>
                <td class="num ${l.ok ? "green" : "red"}">${l.status}</td>
                <td class="num">${l.latency_ms}ms</td>
                <td style="color:#8a9bb2">${l.note || ""}</td>
              </tr>`;
            })
            .join("")
        : `<tr><td colspan="7" class="empty-td">No API or MCP calls recorded yet.</td></tr>`;
    } catch (_) {}
  }

  // =========================================================================
  // SYMBOL SEARCH DROPDOWN
  // =========================================================================
  async function fetchSymbolDropdown(q) {
    const note = document.getElementById("symCountNote");
    const list = document.getElementById("symbolList");
    note.textContent = "Querying India Prod...";
    try {
      const res = await apiGet(`/api/symbols?q=${encodeURIComponent(q)}&type=${state.symbolFilterType}&limit=60`);
      const items = res.symbols || [];
      note.textContent = `${items.length} matches`;
      list.innerHTML = items.length
        ? items
            .map((s) => {
              const ctShort = (s.contract_type || "").replace("perpetual_futures", "PERP").replace("call_options", "CALL").replace("put_options", "PUT").replace("futures", "FUT");
              const chg = s.change_24h;
              const chgTxt = chg !== null && chg !== undefined ? `${chg >= 0 ? "+" : ""}${Number(chg).toFixed(2)}%` : "--";
              return `<div class="sym-item" data-pick-sym="${s.symbol}">
                <span class="sym-item-code">${s.symbol}</span>
                <span class="sym-item-type">${ctShort}</span>
                <span class="sym-item-desc">${s.description}</span>
                <span class="sym-item-px">${fmtPx(s.price)}</span>
                <span class="sym-item-chg ${chg >= 0 ? "green" : "red"}">${chgTxt}</span>
              </div>`;
            })
            .join("")
        : `<div class="empty-state" style="padding:12px">No matching symbols on Delta Exchange India.</div>`;
    } catch (err) {
      note.textContent = "Error loading symbols";
    }
  }

  // =========================================================================
  // MCP BRIDGE MODAL
  // =========================================================================
  function renderMcpStatus(mcp) {
    if (!mcp) return;
    state.mcpConnected = !!mcp.connected;
    updateStatusLeds();
    const banner = document.getElementById("mcpStatusBanner");
    banner.innerHTML = mcp.connected
      ? `<span class="green">● CONNECTED</span> to <strong>${mcp.server_info?.name || "delta-exchange-mcp"}</strong> (${mcp.transport.toUpperCase()} · ${mcp.environment}) · <strong>${mcp.tools_count} tools ready</strong>`
      : `<span class="amber">○ STANDBY</span> (${mcp.transport.toUpperCase()} · ${mcp.environment}) · Local stdio binary (${mcp.stdio_command}): <strong>${mcp.stdio_available ? "INSTALLED" : "NOT ON PATH"}</strong>${mcp.last_error ? `<div class="red" style="margin-top:4px">${mcp.last_error}</div>` : ""}`;

    const toolsEl = document.getElementById("mcpToolsList");
    toolsEl.innerHTML =
      mcp.tools && mcp.tools.length
        ? mcp.tools.map((t) => `<div><strong class="cyan">${t.name}</strong> — ${t.description}</div>`).join("")
        : "Not connected yet. Direct India Production API remains active in AUTO/API mode.";

    document.getElementById("mcpConfigSnippet").textContent = JSON.stringify(mcp.config_snippet, null, 2);
  }

  // =========================================================================
  // EVENT BINDING
  // =========================================================================
  function bindUI() {
    // Symbol search bar
    const symInput = document.getElementById("symbolSearchInput");
    const symDrop = document.getElementById("symbolDropdown");

    symInput.addEventListener("focus", () => {
      symDrop.classList.remove("hidden");
      fetchSymbolDropdown(symInput.value.trim());
    });
    symInput.addEventListener("input", () => {
      symDrop.classList.remove("hidden");
      clearTimeout(state.symbolSearchTimer);
      state.symbolSearchTimer = setTimeout(() => fetchSymbolDropdown(symInput.value.trim()), 180);
    });
    symInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        symDrop.classList.add("hidden");
        runScan(symInput.value || "BTCUSD", state.resolution);
      } else if (e.key === "Escape") {
        symDrop.classList.add("hidden");
      }
    });
    document.getElementById("scanGoBtn").addEventListener("click", () => {
      symDrop.classList.add("hidden");
      runScan(symInput.value || "BTCUSD", state.resolution);
    });
    document.addEventListener("click", (e) => {
      if (!document.getElementById("symbolSearchWrap").contains(e.target)) {
        symDrop.classList.add("hidden");
      }
      const tfWrap = document.getElementById("tfDropdownWrap");
      if (tfWrap && !tfWrap.contains(e.target)) {
        document.getElementById("tfDropdownMenu")?.classList.add("hidden");
      }
      const lyWrap = document.getElementById("layoutDropdownWrap");
      if (lyWrap && !lyWrap.contains(e.target)) {
        document.getElementById("layoutDropMenu")?.classList.add("hidden");
      }
      const ovWrap = document.getElementById("overlayDropdownWrap");
      if (ovWrap && !ovWrap.contains(e.target)) {
        document.getElementById("overlayDropMenu")?.classList.add("hidden");
      }
    });
    document.querySelectorAll(".sym-filter-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".sym-filter-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.symbolFilterType = btn.dataset.type;
        fetchSymbolDropdown(symInput.value.trim());
      });
    });
    document.getElementById("symbolList").addEventListener("click", (e) => {
      const row = e.target.closest("[data-pick-sym]");
      if (!row) return;
      symDrop.classList.add("hidden");
      runScan(row.dataset.pickSym, state.resolution);
    });

    // Timeframe dropdown selector
    const tfSelectBtn = document.getElementById("tfSelectBtn");
    const tfMenu = document.getElementById("tfDropdownMenu");
    tfSelectBtn?.addEventListener("click", (e) => {
      e.stopPropagation();
      tfMenu?.classList.toggle("hidden");
    });
    document.querySelectorAll(".tf-opt").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tf = btn.dataset.tf;
        document.getElementById("tfCurrentVal").textContent = tf;
        document.querySelectorAll(".tf-opt").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        tfMenu?.classList.add("hidden");
        runScan(state.symbol, tf);
      });
    });
    document.getElementById("btnRescan").addEventListener("click", () => runScan(state.symbol, state.resolution));

    // Model Switcher (SFC 3 BASE | N-BAR BREAKOUT)
    document.querySelectorAll(".mdl-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.dataset.model !== state.model) {
          setActiveModel(btn.dataset.model, true);
        }
      });
    });

    // SFC 3 Base Risk-to-Reward Quick Presets & Custom Inputs
    document.querySelectorAll(".rr-preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const rr = Number(btn.dataset.sfcRr);
        const rrInput = document.getElementById("sfcRrInput");
        if (rrInput) rrInput.value = rr;
        const rr2Input = document.getElementById("sfcRrT2Input");
        if (rr2Input && Number(rr2Input.value) > 0 && Number(rr2Input.value) <= rr) {
          rr2Input.value = Number((rr + 1.0).toFixed(1));
        }
        applySfcConfigChange();
      });
    });
    ["sfcRrInput", "sfcRrT2Input", "sfcSlBufInput", "sfcStrictGap"].forEach((id) => {
      document.getElementById(id)?.addEventListener("change", applySfcConfigChange);
    });
    document.getElementById("sfcRrBar")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-step-target]");
      if (!btn) return;
      e.preventDefault();
      const inp = document.getElementById(btn.dataset.stepTarget);
      if (!inp) return;
      const step = Number(inp.step || 0.1);
      const min = inp.min !== "" ? Number(inp.min) : -Infinity;
      const max = inp.max !== "" ? Number(inp.max) : Infinity;
      const cur = Number(inp.value || 0);
      const delta = btn.dataset.stepDir === "up" ? step : -step;
      const decimals = (String(inp.step || "0.1").split(".")[1] || "").length;
      const next = Math.max(min, Math.min(max, Number((cur + delta).toFixed(decimals))));
      inp.value = next;
      applySfcConfigChange();
    });
    document.getElementById("btnSfc30m")?.addEventListener("click", () => {
      document.getElementById("tfCurrentVal").textContent = "30m";
      document.querySelectorAll(".tf-opt").forEach((b) => {
        b.classList.toggle("active", b.dataset.tf === "30m");
      });
      runScan(state.symbol, "30m");
    });

    // N-Bar Breakout Config Controls (Main Subbar)
    document.querySelectorAll(".brk-rr-preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const rr = Number(btn.dataset.brkRr);
        const rrInput = document.getElementById("brkRrInput");
        if (rrInput) rrInput.value = rr;
        const rr2Input = document.getElementById("brkRrT2Input");
        if (rr2Input && Number(rr2Input.value) > 0 && Number(rr2Input.value) <= rr) {
          rr2Input.value = Number((rr + 1.0).toFixed(1));
        }
        applyBreakoutConfigChange(false);
      });
    });
    ["brkCandlesInput", "brkRrInput", "brkRrT2Input", "brkSlBufInput"].forEach((id) => {
      document.getElementById(id)?.addEventListener("change", () => applyBreakoutConfigChange(false));
    });
    document.getElementById("brkConfigBar")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-brk-step]");
      if (!btn) return;
      e.preventDefault();
      const inp = document.getElementById(btn.dataset.brkStep);
      if (!inp) return;
      const step = Number(inp.step || 1);
      const min = inp.min !== "" ? Number(inp.min) : -Infinity;
      const max = inp.max !== "" ? Number(inp.max) : Infinity;
      const cur = Number(inp.value || 0);
      const delta = btn.dataset.stepDir === "up" ? step : -step;
      const decimals = (String(inp.step || "1").split(".")[1] || "").length;
      inp.value = Math.max(min, Math.min(max, Number((cur + delta).toFixed(decimals))));
      applyBreakoutConfigChange(false);
    });

    // Data source switch (AUTO | API | MCP)
    document.querySelectorAll(".src-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".src-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.bridgeMode = btn.dataset.src;
        updateStatusLeds();
        runScan(state.symbol, state.resolution);
      });
    });

    // Multi-Chart Layout Dropdown CTA (1, 2, 3, 4 simultaneous charts)
    const layoutDropBtn = document.getElementById("layoutDropBtn");
    const layoutDropMenu = document.getElementById("layoutDropMenu");
    layoutDropBtn?.addEventListener("click", (e) => {
      e.stopPropagation();
      document.getElementById("overlayDropMenu")?.classList.add("hidden");
      layoutDropMenu?.classList.toggle("hidden");
    });
    document.querySelectorAll("[data-layout]").forEach((btn) => {
      btn.addEventListener("click", () => {
        layoutDropMenu?.classList.add("hidden");
        setLayoutCount(Number(btn.dataset.layout), true);
      });
    });

    function setOverlayModeUI(mode) {
      state.overlayMode = mode;
      document.querySelectorAll("[data-ov]").forEach((b) => b.classList.toggle("active", b.dataset.ov === mode));
      updateOverlayDropLabel();
      state.panes.forEach((p) => {
        if (!p.chart) return;
        p.chart.setOverlayMode(mode);
      });
    }

    // Setup Overlay Mode Dropdown CTA (SELECTED | LIVE | FORMING | ALL)
    const overlayDropBtn = document.getElementById("overlayDropBtn");
    const overlayDropMenu = document.getElementById("overlayDropMenu");
    overlayDropBtn?.addEventListener("click", (e) => {
      e.stopPropagation();
      layoutDropMenu?.classList.add("hidden");
      overlayDropMenu?.classList.toggle("hidden");
    });
    document.querySelectorAll("[data-ov]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mode = btn.dataset.ov;
        overlayDropMenu?.classList.add("hidden");
        // Keep active pane's selectedPattern coherent with the chosen filter mode
        const pane = getActivePane();
        if (pane && pane.analysis) {
          if (mode === "live") {
            pane.selectedPattern = pane.analysis.live?.[0] || null;
          } else if (mode === "forming") {
            pane.selectedPattern = pane.analysis.in_process?.[0] || null;
          } else if (mode === "all" && !pane.selectedPattern) {
            pane.selectedPattern = pane.analysis.live?.[0] || pane.analysis.in_process?.[0] || null;
          }
          state.selectedPattern = pane.selectedPattern;
          pane.chart?.setSelectedPattern(pane.selectedPattern, false);
          renderAnalysis();
          renderInspector(state.selectedPattern);
        }
        setOverlayModeUI(mode);
      });
    });

    // Click any chart tile to make it the active pane
    document.querySelectorAll(".chart-tile").forEach((tile) => {
      tile.addEventListener("mousedown", () => {
        const idx = Number(tile.dataset.pane);
        if (idx !== state.activePaneIdx) setActivePane(idx);
      });
    });

    // Per-pane inline Symbol input (press Enter to scan that pane)
    document.querySelectorAll("[data-pane-sym]").forEach((inp) => {
      inp.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          const idx = Number(inp.dataset.paneSym);
          const sym = inp.value.trim().toUpperCase();
          if (sym) {
            setActivePane(idx);
            scanPane(idx, sym, state.panes[idx].resolution);
            inp.blur();
          }
        }
      });
    });

    // Per-pane inline Timeframe selector
    document.querySelectorAll("[data-pane-tf]").forEach((sel) => {
      sel.addEventListener("change", () => {
        const idx = Number(sel.dataset.paneTf);
        setActivePane(idx);
        scanPane(idx, state.panes[idx].symbol, sel.value);
      });
    });

    // Chart controls
    document.getElementById("btnToggleOneClick")?.addEventListener("click", (e) => {
      const hidden = e.target.classList.toggle("active-toggle");
      e.target.textContent = hidden ? "1-CLICK: ON" : "1-CLICK: OFF";
      document.querySelectorAll(".chart-oneclick").forEach((el) => {
        el.classList.toggle("hidden", !hidden);
      });
    });

    // Prevent clicks/drags on the floating One-Click overlay from panning the canvas
    document.querySelectorAll(".chart-oneclick").forEach((oc) => {
      oc.addEventListener("mousedown", (e) => e.stopPropagation());
    });

    // One-Click Market Buy / Sell directly on each chart pane
    document.querySelectorAll("[data-oc-side]").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const paneIdx = Number(btn.dataset.ocPane || 0);
        const side = btn.dataset.ocSide;
        const pane = state.panes[paneIdx] || getActivePane();
        if (paneIdx !== state.activePaneIdx) setActivePane(paneIdx);

        const lotsInput = document.getElementById(`ocLots${paneIdx}`);
        const size = Math.max(1, Math.round(Number(lotsInput?.value || 1)));
        if (lotsInput) lotsInput.value = size;

        if (state.execMode === "live" && !state.hasCredentials) {
          flashChartToast("API KEYS REQUIRED FOR LIVE 1-CLICK TRADING (OPEN F6 KEYS)");
          openModal("modalKeys");
          return;
        }

        const payload = {
          mode: state.execMode,
          bridge_mode: state.bridgeMode,
          symbol: pane.symbol,
          side,
          order_type: "market_order",
          size,
          leverage: Number(document.getElementById("ordLeverage")?.value || pane.productMeta?.current_leverage || 20),
          stop_loss: null,
          take_profit: null,
          stop_trigger_method: document.getElementById("ordTriggerMethod")?.value || "mark_price",
          pattern_ref: "ONE_CLICK_CHART",
        };

        flashChartToast(`1-CLICK ${side.toUpperCase()} ${size} ${pane.symbol} (${state.execMode.toUpperCase()})...`);
        await executeOrder(payload);
      });
    });

    document.getElementById("btnToggleTradeOverlays").addEventListener("click", (e) => {
      state.showTradeOverlays = !state.showTradeOverlays;
      e.target.textContent = state.showTradeOverlays ? "POS/ORD: ON" : "POS/ORD: OFF";
      e.target.classList.toggle("active-toggle", state.showTradeOverlays);
      syncTradeOverlaysToChart();
    });
    document.getElementById("btnZoomIn").addEventListener("click", () => chart.zoom(0.88));
    document.getElementById("btnZoomOut").addEventListener("click", () => chart.zoom(1.14));
    document.getElementById("btnYExpand").addEventListener("click", () => chart.zoomY(0.88));
    document.getElementById("btnYCompress").addEventListener("click", () => chart.zoomY(1.14));
    document.getElementById("btnYAuto").addEventListener("click", () => chart.resetYScale());
    document.getElementById("btnZoomFit").addEventListener("click", () => chart.fitToRecent());
    bindFutDrawUI();

    // Blotter tabs
    document.querySelectorAll(".btab").forEach((tab) => {
      tab.addEventListener("click", () => {
        document.querySelectorAll(".btab").forEach((t) => t.classList.remove("active"));
        document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
        tab.classList.add("active");
        document.getElementById(`pane-${tab.dataset.tab}`).classList.add("active");
        if (tab.dataset.tab === "positions" || tab.dataset.tab === "orders") refreshAccount();
        if (tab.dataset.tab === "logs") refreshLogs();
      });
    });

    // Order Book Open / History sub-tabs
    document.querySelectorAll("[data-ordview]").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("[data-ordview]").forEach((b) => b.classList.remove("active-toggle"));
        btn.classList.add("active-toggle");
        const view = btn.dataset.ordview;
        state.orderBookView = view;
        document.getElementById("ordOpenWrap").classList.toggle("hidden", view !== "open");
        document.getElementById("ordHistWrap").classList.toggle("hidden", view !== "history");
      });
    });

    // Select-all positions checkbox & bulk close
    document.getElementById("chkPosSelectAll").addEventListener("change", (e) => {
      document.querySelectorAll(".pos-row-chk").forEach((chk) => {
        chk.checked = e.target.checked;
      });
    });
    document.getElementById("btnCloseSelectedPos").addEventListener("click", async () => {
      const checked = Array.from(document.querySelectorAll(".pos-row-chk:checked"));
      for (const chk of checked) {
        const pos = state.positions.find((p) => String(p.id) === String(chk.dataset.posId));
        if (pos) {
          await apiPost("/api/positions/close", {
            mode: state.execMode,
            position_id: pos.id,
            symbol: pos.symbol,
            side: pos.side,
            size: pos.contracts || pos.size,
            product_id: pos.product_id || 0,
          });
        }
      }
      document.getElementById("chkPosSelectAll").checked = false;
      refreshAccount();
    });

    // Save TP/SL from Edit Modal
    document.getElementById("btnSaveTpSl").addEventListener("click", async () => {
      const pos = state.editingPosition;
      if (!pos) return;
      const tpRaw = document.getElementById("editTpInput").value.trim();
      const slRaw = document.getElementById("editSlInput").value.trim();
      const res = await apiPost("/api/positions/tpsl", {
        mode: state.execMode,
        position_id: pos.id,
        symbol: pos.symbol,
        product_id: pos.product_id,
        tp_order_id: pos.tp_order_id,
        sl_order_id: pos.sl_order_id,
        take_profit: tpRaw === "" ? null : Number(tpRaw),
        stop_loss: slRaw === "" ? null : Number(slRaw),
        clear_tp: tpRaw === "" && !!pos.take_profit,
        clear_sl: slRaw === "" && !!pos.stop_loss,
      });
      closeModal("modalEditTpSl");
      if (res.success) {
        flashChartToast(`UPDATED ${pos.symbol} TP/SL (${state.execMode.toUpperCase()})`);
        refreshAccount();
        refreshLogs();
      } else {
        flashChartToast(`TP/SL UPDATE ERROR: ${res.error?.message || "Failed"}`);
      }
    });

    // Blotter filters
    document.getElementById("filterDirSelect").addEventListener("change", renderAnalysis);

    function selectAndFocusPattern(pat, shouldFocus = true) {
      if (!pat) return;
      state.selectedPattern = pat;
      getActivePane().selectedPattern = pat;
      // Ensure the active overlay filter doesn't hide the setup the user just clicked
      if (
        (state.overlayMode === "live" && pat.category !== "live") ||
        (state.overlayMode === "forming" && pat.category !== "in_process")
      ) {
        setOverlayModeUI("selected");
      }
      chart.setSelectedPattern(pat, shouldFocus);
      renderInspector(pat);
      renderAnalysis();
    }

    // Clicking rows & INFO / TRADE / STAGE / VIEW buttons inside blotter
    document.querySelector(".blotter-body").addEventListener("click", async (e) => {
      const infoBtn = e.target.closest("[data-open-inspector]");
      if (infoBtn) {
        e.stopPropagation();
        const pat = getAllPatterns().find((p) => p.id === infoBtn.dataset.openInspector);
        if (pat) {
          selectAndFocusPattern(pat, false);
          openModal("modalInspector");
        }
        return;
      }

      const loadBtn = e.target.closest("[data-load-exec]");
      if (loadBtn) {
        e.stopPropagation();
        const pat = getAllPatterns().find((p) => p.id === loadBtn.dataset.loadExec);
        if (pat) {
          selectAndFocusPattern(pat, true);
          loadPatternIntoTicket(pat, "t1");
        }
        return;
      }

      const focusBtn = e.target.closest("[data-focus-pid]");
      if (focusBtn) {
        e.stopPropagation();
        const pat = getAllPatterns().find((p) => p.id === focusBtn.dataset.focusPid);
        if (pat) {
          selectAndFocusPattern(pat, true);
        }
        return;
      }

      const editTpSlBtn = e.target.closest("[data-edit-tpsl]");
      if (editTpSlBtn) {
        e.stopPropagation();
        const pos = state.positions.find((p) => String(p.id) === String(editTpSlBtn.dataset.editTpSl || editTpSlBtn.getAttribute("data-edit-tpsl")));
        if (pos) openEditTpSlModal(pos);
        return;
      }

      const focusChartSym = e.target.closest("[data-focus-pos-chart]");
      if (focusChartSym) {
        e.stopPropagation();
        const sym = focusChartSym.dataset.focusPosChart;
        if (sym && sym.toUpperCase() !== state.symbol.toUpperCase()) {
          await runScan(sym, state.resolution);
        }
        state.showTradeOverlays = true;
        const tBtn = document.getElementById("btnToggleTradeOverlays");
        tBtn.textContent = "POS/ORD: ON";
        tBtn.classList.add("active-toggle");
        syncTradeOverlaysToChart();
        chart.fitToRecent();
        flashChartToast(`${sym} POSITIONS & ORDERS PLOTTED — DRAG TP / SL LINES VERTICALLY TO MODIFY`);
        return;
      }

      const switchSym = e.target.closest("[data-switch-sym]");
      if (switchSym) {
        e.stopPropagation();
        const sym = switchSym.dataset.switchSym;
        if (sym && sym.toUpperCase() !== state.symbol.toUpperCase()) {
          runScan(sym, state.resolution);
        }
        return;
      }

      const shareBtn = e.target.closest("[data-share-pos]");
      if (shareBtn) {
        e.stopPropagation();
        const pos = state.positions.find((p) => String(p.id) === String(shareBtn.dataset.sharePos));
        if (pos) {
          const txt = `${pos.symbol} ${pos.side === "buy" ? "LONG" : "SHORT"} ${pos.size_display} | Entry ${fmtPx(pos.entry_price)} | Mark ${fmtPx(pos.mark_price)} | uPnL ${pos.unrealized_pnl_usd >= 0 ? "+" : ""}${pos.unrealized_pnl_usd} USD (${pos.roe_pct >= 0 ? "+" : ""}${pos.roe_pct}%)`;
          navigator.clipboard?.writeText(txt).catch(() => {});
          flashChartToast(`COPIED: ${txt}`);
        }
        return;
      }

      const cxlBtn = e.target.closest("[data-cancel-ord]");
      if (cxlBtn) {
        await apiPost("/api/orders/cancel", {
          mode: state.execMode,
          order_id: Number(cxlBtn.dataset.cancelOrd),
          product_id: Number(cxlBtn.dataset.ordPid || 0),
        });
        refreshAccount();
        return;
      }

      const closeBtn = e.target.closest("[data-close-pos]");
      if (closeBtn) {
        await apiPost("/api/positions/close", {
          mode: state.execMode,
          position_id: Number(closeBtn.dataset.closePos),
          symbol: closeBtn.dataset.posSym,
          side: closeBtn.dataset.posSide,
          size: Number(closeBtn.dataset.posSz),
          product_id: Number(closeBtn.dataset.posPid || 0),
        });
        refreshAccount();
        return;
      }

      const row = e.target.closest("tr[data-pid]");
      if (row) {
        const pat = getAllPatterns().find((p) => p.id === row.dataset.pid);
        if (pat) {
          selectAndFocusPattern(pat, true);
        }
      }
    });

    // Order Execution Ticket controls
    document.querySelectorAll(".em-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const prevMode = state.execMode;
        document.querySelectorAll(".em-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.execMode = btn.dataset.mode;
        // Safety: automatically disarm Master Algo when switching into LIVE PROD
        if (prevMode !== "live" && state.execMode === "live" && state.algo.enabled) {
          setAlgoMasterEnabled(false);
          flashChartToast("ALGO AUTO-DISARMED ON SWITCH TO LIVE INDIA PROD — RE-ARM IN F3 ALGO TO CONFIRM");
        }
        document.getElementById("liveWarningBar").classList.toggle("hidden", state.execMode !== "live");
        updateSubmitButtonLabel();
        syncAlgoUI();
        syncOptionsModePill();
        if (state.activeView === "options") {
          loadOptionsChain(false);
        }
        refreshAccount();
      });
    });

    document.getElementById("btnSideBuy").addEventListener("click", () => setSide("buy"));
    document.getElementById("btnSideSell").addEventListener("click", () => setSide("sell"));

    document.getElementById("ordType").addEventListener("change", (e) => {
      document.getElementById("limitPriceGroup").classList.toggle("hidden", e.target.value === "market_order");
      updateRiskReward();
    });

    document.querySelectorAll(".pct-chip").forEach((c) => {
      c.addEventListener("click", () => {
        applyFundPercentage(Number(c.dataset.fundPct));
      });
    });

    document.getElementById("ordSize").addEventListener("input", () => {
      document.querySelectorAll(".pct-chip").forEach((c) => c.classList.remove("active"));
      updateOrderSizeHint();
      updateRiskReward();
    });

    document.getElementById("ordLeverage").addEventListener("change", async () => {
      const lev = Number(document.getElementById("ordLeverage").value || 1);
      await applyScripLeverage(lev, { syncExchange: true, source: "order_pad" });
    });

    document.getElementById("btnFillBid").addEventListener("click", () => {
      if (state.ticker?.best_bid) {
        document.getElementById("ordLimitPrice").value = cleanPriceInput(state.ticker.best_bid);
        updateRiskReward();
      }
    });
    document.getElementById("btnFillLast").addEventListener("click", () => {
      const px = state.ticker?.close || (state.candles.length ? state.candles[state.candles.length - 1].close : null);
      if (px) {
        document.getElementById("ordLimitPrice").value = cleanPriceInput(px);
        updateRiskReward();
      }
    });
    document.getElementById("btnFillAsk").addEventListener("click", () => {
      if (state.ticker?.best_ask) {
        document.getElementById("ordLimitPrice").value = cleanPriceInput(state.ticker.best_ask);
        updateRiskReward();
      }
    });
    document.getElementById("btnFillPatEntry").addEventListener("click", () => {
      if (state.selectedPattern?.levels?.entry) {
        document.getElementById("ordLimitPrice").value = cleanPriceInput(state.selectedPattern.levels.entry);
        updateRiskReward();
      }
    });
    document.getElementById("btnUseT1").addEventListener("click", () => {
      if (state.selectedPattern?.levels?.t1) {
        document.getElementById("ordTakeProfit").value = cleanPriceInput(state.selectedPattern.levels.t1);
        updateRiskReward();
      }
    });
    document.getElementById("btnUseT2").addEventListener("click", () => {
      if (state.selectedPattern?.levels?.t2) {
        document.getElementById("ordTakeProfit").value = cleanPriceInput(state.selectedPattern.levels.t2);
        updateRiskReward();
      }
    });

    ["ordLimitPrice", "ordStopLoss", "ordTakeProfit"].forEach((id) => {
      document.getElementById(id).addEventListener("input", () => {
        updateOrderSizeHint();
        updateRiskReward();
      });
    });

    document.getElementById("btnSubmitOrder").addEventListener("click", handleOrderSubmit);
    document.getElementById("btnConfirmLiveExec").addEventListener("click", async () => {
      closeModal("modalConfirmOrder");
      if (state.pendingLiveOrder) {
        const p = state.pendingLiveOrder;
        state.pendingLiveOrder = null;
        await executeOrder(p);
      }
    });
    document.getElementById("btnInspectFocusChart")?.addEventListener("click", () => {
      const p = state.inspectedPattern || state.selectedPattern;
      if (p) {
        state.selectedPattern = p;
        getActivePane().selectedPattern = p;
        chart.setSelectedPattern(p, true);
        closeModal("modalInspector");
      }
    });
    document.getElementById("btnInspectLoadExec")?.addEventListener("click", () => {
      const p = state.inspectedPattern || state.selectedPattern;
      if (p) {
        loadPatternIntoTicket(p, "t1");
        closeModal("modalInspector");
      }
    });
    document.getElementById("btnRefreshPositions").addEventListener("click", refreshAccount);
    document.getElementById("btnRefreshOrders").addEventListener("click", refreshAccount);

    function syncWatchlistModalControls(syncFromMain = false) {
      if (syncFromMain) {
        state.wlModel = state.model;
        const tfSel = document.getElementById("wlTimeframeSelect");
        if (tfSel) tfSel.value = state.resolution;
        syncBreakoutControlsFromState();
          }
      document.querySelectorAll(".wl-mdl-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.wlModel === state.wlModel);
      });
      document.getElementById("wlBreakoutControls")?.classList.toggle("hidden", state.wlModel !== "breakout");
      const rrBadge = document.getElementById("wlRrBadge");
      if (rrBadge) {
        rrBadge.classList.toggle("hidden", state.wlModel !== "sfc3");
        rrBadge.textContent = `SFC R:R 1:${state.sfcConfig.rr_ratio}${state.sfcConfig.rr_t2_ratio > 0 ? " / 1:" + state.sfcConfig.rr_t2_ratio : ""}`;
      }
      const titleEl = document.getElementById("wlModalTitle");
      if (titleEl) {
        titleEl.textContent =
          state.wlModel === "breakout"
            ? `F2 // ${state.breakoutConfig.lookback_candles}-CANDLE RANGE BREAKOUT SCREENER (1:${state.breakoutConfig.rr_ratio}R · DELTA INDIA PROD)`
            : "F2 // MULTI-SYMBOL SFC 3 BASE SCANNER (DELTA INDIA PROD)";
      }
    }

    // Modals open/close
    document.getElementById("btnOpenParams").addEventListener("click", () => {
      syncLeverageControlForProduct(state.productMeta);
      openModal("modalParams");
    });
    document.getElementById("btnOpenWatchlist").addEventListener("click", () => {
      syncWatchlistModalControls(true);
      openModal("modalWatchlist");
    });
    document.getElementById("btnOpenAlgo")?.addEventListener("click", () => {
      syncLeverageControlForProduct(state.productMeta);
      syncAlgoUI();
      hydrateAlgoStatusFromServer(false);
      openModal("modalAlgo");
    });
    document.getElementById("btnOpenStrategyNotes")?.addEventListener("click", () => {
      openStrategyNotesModal(state.activeView === "pure_algos" ? "pure_algos" : (state.activeView === "options" ? "fno" : state.model));
    });
    document.getElementById("stratNotesTabs")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-note-tab]");
      if (!btn) return;
      renderStrategyNotesTab(btn.dataset.noteTab);
    });
    document.getElementById("btnNotesActivateModel")?.addEventListener("click", () => {
      const tab = currentStrategyNoteTab;
      closeModal("modalStrategyNotes");
      if (tab === "fno") {
        setActiveView("options");
      } else if (tab === "pure_algos") {
        setActiveView("pure_algos", true);
      } else if (ALL_MODELS.includes(tab)) {
        setActiveView("futures");
        setActiveModel(tab, true);
      }
    });
    document.getElementById("modalStrategyNotes")?.addEventListener("click", (e) => {
      if (e.target.id === "modalStrategyNotes") closeModal("modalStrategyNotes");
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !document.getElementById("modalStrategyNotes")?.classList.contains("hidden")) {
        closeModal("modalStrategyNotes");
      }
    });
    document.getElementById("btnViewFutures")?.addEventListener("click", () => {
      setActiveView("futures", true);
    });
    document.getElementById("btnViewOptions")?.addEventListener("click", () => {
      setActiveView("options", true);
    });
    document.getElementById("btnViewPureAlgos")?.addEventListener("click", () => {
      setActiveView("pure_algos", true);
    });
    document.getElementById("btnViewChain")?.addEventListener("click", () => {
      setActiveView("chain", true);
    });
    bindOptionsStrategyUI();
    bindQuickChartUI();

    // Active Chart Header Auto-Exec Toggle (independent per setup model: SFC3 / Breakout!)
    document.getElementById("btnToggleChartAlgo")?.addEventListener("click", () => {
      const idx = state.activePaneIdx;
      const m = state.model;
      const isTrulyLive = state.algo.enabled && isPaneModelAuto(idx, m);
      if (isTrulyLive) {
        togglePaneAutoExec(idx, false, m);
      } else {
        const sym = state.panes[idx]?.symbol || state.symbol;
        guardCrossLockActivation({
          target: "f3",
          symbols: [sym],
          mode: state.execMode,
          onProceed: () => {
            setPaneModelAuto(idx, m, true);
            snapshotPaneAlgoBaseline(state.panes[idx]);
            saveAlgoConfig();
            if (!state.algo.enabled) {
              syncAlgoUI();
              requestSetAlgoMasterEnabled(true, true);
            } else {
              togglePaneAutoExec(idx, true, m, true);
            }
          },
        });
      }
    });

    // Per-Pane Tile Header Auto-Exec Toggle (independent for currently active setup model)
    document.querySelectorAll("[data-pane-auto]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const idx = Number(btn.dataset.paneAuto);
        const m = state.model;
        const isTrulyLive = state.algo.enabled && isPaneModelAuto(idx, m);
        if (isTrulyLive) {
          togglePaneAutoExec(idx, false, m);
        } else {
          const sym = state.panes[idx]?.symbol || state.symbol;
          guardCrossLockActivation({
            target: "f3",
            symbols: [sym],
            mode: state.execMode,
            onProceed: () => {
              setPaneModelAuto(idx, m, true);
              snapshotPaneAlgoBaseline(state.panes[idx]);
              saveAlgoConfig();
              if (!state.algo.enabled) {
                syncAlgoUI();
                requestSetAlgoMasterEnabled(true, true);
              } else {
                togglePaneAutoExec(idx, true, m, true);
              }
            },
          });
        }
      });
    });

    // F3 Algo Modal Controls
    document.getElementById("btnAlgoMasterToggle")?.addEventListener("click", () => {
      readAlgoConfigFromModal();
      requestSetAlgoMasterEnabled(!state.algo.enabled);
    });
    document.getElementById("btnAlgoKillSwitch")?.addEventListener("click", () => {
      setAlgoMasterEnabled(false);
      flashChartToast("MASTER ALGO DISABLED (KILL SWITCH)");
    });
    document.getElementById("btnSaveAlgoConfig")?.addEventListener("click", async () => {
      readAlgoConfigFromModal();
      await applyScripLeverage(state.algo.leverage, { syncExchange: true, source: "algo" });
      saveAlgoConfig();
      syncAlgoUI();
      syncAlgoConfigToServer();
      closeModal("modalAlgo");
      flashChartToast(`ALGO SETTINGS SAVED (${state.algo.fundPct}% AVAIL · ${state.algo.leverage || 20}x · ${state.algo.targetSlot.toUpperCase()} · ${state.algo.orderType === "market_order" ? "MKT" : "LMT"})`);
    });
    document.getElementById("algoLeverage")?.addEventListener("change", () => {
      const lev = Number(document.getElementById("algoLeverage")?.value || 1);
      applyScripLeverage(lev, { syncExchange: false, source: "algo_preview" });
    });
    document.getElementById("btnConfirmArmLiveAlgo")?.addEventListener("click", () => {
      closeModal("modalConfirmLiveAlgo");
      setAlgoMasterEnabled(true);
      flashChartToast("LIVE INDIA PROD ALGO ARMED — SERVER MONITORING ARMED CHARTS EVERY 3S");
    });
    document.querySelectorAll("[data-algo-pct]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const pct = Number(btn.dataset.algoPct);
        const inp = document.getElementById("algoFundPct");
        if (inp) inp.value = pct;
        state.algo.fundPct = pct;
        saveAlgoConfig();
        syncAlgoUI();
        if (state.algo.enabled) syncAlgoConfigToServer();
      });
    });
    document.getElementById("algoFundPct")?.addEventListener("input", () => {
      const pct = Math.max(0.5, Math.min(100, Number(document.getElementById("algoFundPct").value || 10)));
      state.algo.fundPct = pct;
      saveAlgoConfig();
      syncAlgoUI();
      if (state.algo.enabled) syncAlgoConfigToServer();
    });
    ["algoModelScope", "algoSfcTrigger", "algoOrderType", "algoTargetSlot", "algoDirFilter", "algoMaxPositions", "algoOnePerSymbol"].forEach((id) => {
      document.getElementById(id)?.addEventListener("change", () => {
        readAlgoConfigFromModal();
        saveAlgoConfig();
        syncAlgoUI();
        if (state.algo.enabled) syncAlgoConfigToServer();
      });
    });
    document.getElementById("algoChartList")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-modal-pane-auto]");
      if (!btn) return;
      const idx = Number(btn.dataset.modalPaneAuto);
      const mdl = btn.dataset.modalPaneModel || state.model;
      togglePaneAutoExec(idx, !isPaneModelAuto(idx, mdl), mdl);
    });
    document.getElementById("algoCrossLockSelect")?.addEventListener("change", (e) => {
      updateCrossLockMode(e.target.value);
    });
    document.getElementById("optCrossLockSelect")?.addEventListener("change", (e) => {
      updateCrossLockMode(e.target.value);
    });
    document.getElementById("btnCrossLockCancel")?.addEventListener("click", () => {
      const pending = pendingCrossLockPrompt;
      pendingCrossLockPrompt = null;
      closeModal("modalCrossLockWarn");
      pending?.onCancel?.();
    });
    document.querySelector('[data-close="modalCrossLockWarn"]')?.addEventListener("click", () => {
      const pending = pendingCrossLockPrompt;
      pendingCrossLockPrompt = null;
      pending?.onCancel?.();
    });
    document.getElementById("btnCrossLockAllowBoth")?.addEventListener("click", async () => {
      const pending = pendingCrossLockPrompt;
      pendingCrossLockPrompt = null;
      closeModal("modalCrossLockWarn");
      if (!pending) return;
      try {
        const res = await apiPost("/api/guards/cross-lock/resolve", {
          action: "allow_both",
          target: pending.target,
          symbols: pending.symbols,
        });
        if (res && res.success) {
          state.crossStrategyLock = "allow_both";
          try {
            localStorage.setItem("delta_cross_strategy_lock", "allow_both");
          } catch (_) {}
          syncCrossLockUI();
          flashChartToast("CROSS-STRATEGY LOCK SET TO ALLOW BOTH");
          pending.onProceed?.();
        } else {
          flashChartToast(`CROSS-LOCK ERR: ${res?.error || "Failed"}`);
        }
      } catch (err) {
        flashChartToast(`CROSS-LOCK ERR: ${err.message}`);
      }
    });
    document.getElementById("btnCrossLockPrimary")?.addEventListener("click", async () => {
      const pending = pendingCrossLockPrompt;
      pendingCrossLockPrompt = null;
      closeModal("modalCrossLockWarn");
      if (!pending) return;
      try {
        const res = await apiPost("/api/guards/cross-lock/resolve", {
          action: "pause_other",
          target: pending.target,
          symbols: pending.symbols,
        });
        if (!res || !res.success) {
          flashChartToast(`CROSS-LOCK ERR: ${res?.error || "Failed"}`);
          return;
        }
        if (pending.target === "f4" && res.algo_status) {
          applyServerAlgoStatus(res.algo_status, false);
          if (res.algo_status.config) {
            state.algo.enabled = !!res.algo_status.config.enabled;
            const armed = Array.isArray(res.algo_status.config.armed_charts) ? res.algo_status.config.armed_charts : [];
            state.algo.chartAutoByModel = emptyChartAutoByModel();
            armed.forEach((ch) => {
              const ci = Math.max(0, Math.min(3, Number(ch.pane || 0)));
              const cm = ALL_MODELS.includes(ch.model) ? ch.model : state.model;
              setPaneModelAuto(ci, cm, true);
            });
            saveAlgoConfig();
            syncAlgoUI();
          }
        } else if (pending.target === "f3" && res.options_status) {
          state.opt.statusSnap = res.options_status;
          renderOptionsStrategyStatus(res.options_status);
        }
        if (pending.primaryStartsTarget) {
          pending.onProceed?.();
        } else {
          flashChartToast("F3 ALGO PAUSED — EXISTING OPEN POSITION KEPT SAFE");
        }
      } catch (err) {
        flashChartToast(`CROSS-LOCK ERR: ${err.message}`);
      }
    });
    document.getElementById("btnClearAlgoLog")?.addEventListener("click", async () => {
      await apiPost("/api/algo/clear-log", {});
      refreshAlgoLog();
    });
    document.getElementById("btnOpenMcp").addEventListener("click", async () => {
      openModal("modalMcp");
      const r = await apiGet("/api/mcp/status");
      renderMcpStatus(r.mcp);
    });
    document.getElementById("btnOpenKeys").addEventListener("click", () => openModal("modalKeys"));

    document.querySelectorAll("[data-close]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.dataset.close === "modalQuickChart") {
          closeQuickChartModal();
        } else {
          closeModal(btn.dataset.close);
        }
      });
    });

    // F1 Params Apply & Reset
    document.getElementById("btnApplyParams").addEventListener("click", async () => {
      readConfigFromModal();
      const chosenLev = Number(document.getElementById("cfg_leverage")?.value || 0);
      if (chosenLev >= 1) {
        await applyScripLeverage(chosenLev, { syncExchange: true, source: "params" });
      }
      closeModal("modalParams");
      runScan(state.symbol, state.resolution);
    });
    document.getElementById("btnResetParams").addEventListener("click", () => {
      document.getElementById("cfg_bull_on").checked = true;
      document.getElementById("cfg_bear_on").checked = true;
      document.getElementById("cfg_inc_on").checked = true;
      document.getElementById("cfg_use_lookback").checked = false;
      document.getElementById("cfg_lookback_bars").value = 200;
      document.getElementById("cfg_candle_limit").value = 500;
      const holdEl = document.getElementById("cfg_sfc_max_hold");
      if (holdEl) holdEl.value = 48;
      const cfgLev = document.getElementById("cfg_leverage");
      if (cfgLev) {
        const spec = getScripLeverageSpec(state.productMeta, state.symbol);
        cfgLev.value = String(spec.options.includes(spec.defaultLev) ? spec.defaultLev : spec.options[spec.options.length - 1]);
      }
    });

    // F2 Watchlist Multi-Symbol Scanner (Model Toggle + Timeframe + Flexible Controls)
    document.querySelectorAll(".wl-mdl-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const m = btn.dataset.wlModel;
        state.wlModel = m === "breakout" ? "breakout" : "sfc3";
        syncWatchlistModalControls(false);
      });
    });

    document.querySelectorAll(".wl-n-preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const inp = document.getElementById("wlBrkCandles");
        if (inp) inp.value = Number(btn.dataset.wlN);
        applyBreakoutConfigChange(true);
        syncWatchlistModalControls(false);
      });
    });
    ["wlBrkCandles", "wlBrkRr", "wlBrkRrT2", "wlBrkSlBuf"].forEach((id) => {
      document.getElementById(id)?.addEventListener("change", () => {
        applyBreakoutConfigChange(true);
        syncWatchlistModalControls(false);
      });
    });
    document.getElementById("wlBreakoutControls")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-wl-step]");
      if (!btn) return;
      e.preventDefault();
      const inp = document.getElementById(btn.dataset.wlStep);
      if (!inp) return;
      const step = Number(inp.step || 1);
      const min = inp.min !== "" ? Number(inp.min) : -Infinity;
      const max = inp.max !== "" ? Number(inp.max) : Infinity;
      const cur = Number(inp.value || 0);
      const delta = btn.dataset.stepDir === "up" ? step : -step;
      const decimals = (String(inp.step || "1").split(".")[1] || "").length;
      inp.value = Math.max(min, Math.min(max, Number((cur + delta).toFixed(decimals))));
      applyBreakoutConfigChange(true);
      syncWatchlistModalControls(false);
    });

    document.getElementById("btnRunWatchlist").addEventListener("click", async () => {
      if (state.wlModel === "breakout") {
        await applyBreakoutConfigChange(true);
      }
      const raw = document.getElementById("wlSymbolsInput").value;
      const syms = raw.split(/[,\s]+/).map((s) => s.trim().toUpperCase()).filter(Boolean);
      const wlTf = document.getElementById("wlTimeframeSelect")?.value || state.resolution;
      const wlModel = state.wlModel || state.model;
      const mdlLbl =
        wlModel === "breakout"
          ? `${state.breakoutConfig.lookback_candles}-BAR BREAKOUT (1:${state.breakoutConfig.rr_ratio}R)`
          : `SFC 3 BASE (1:${state.sfcConfig.rr_ratio}R)`;
      const tbody = document.getElementById("tbodyWatchlist");
      tbody.innerHTML = `<tr><td colspan="9" class="empty-td">Scanning ${syms.length} symbols (${mdlLbl}) on ${wlTf} across Delta India Prod...</td></tr>`;
      const res = await apiPost("/api/scan/watchlist", {
        symbols: syms,
        resolution: wlTf,
        limit: state.candleLimit,
        bridge_mode: state.bridgeMode,
        model: wlModel,
        config: state.config,
        sfc_config: state.sfcConfig,
        breakout_config: state.breakoutConfig,
      });
      const rows = (res.results || []).slice();
      if (wlModel === "breakout") {
        rows.sort((a, b) => (b.live_count || 0) - (a.live_count || 0));
      }
      tbody.innerHTML = rows
        .map((r) => {
          if (!r.ok) {
            return `<tr><td class="amber">${r.symbol}</td><td colspan="7" class="red">${r.error}</td><td></td></tr>`;
          }
          const top = r.top_live || r.top_in_process;
          let topTxt = `<span style="color:#56657a">No active/forming setup</span>`;
          if (top) {
            if (top.model === "breakout" && top.breakout) {
              const b = top.breakout;
              if (top.is_incomplete) {
                topTxt = `<span class="cyan">BOX [${fmtPx(b.range_low)}–${fmtPx(b.range_high)}] · ${top.bull ? "BUY>" + fmtPx(b.range_high) : "SELL<" + fmtPx(b.range_low)} (${(b.dist_pct ?? 0).toFixed(2)}%)</span>`;
              } else {
                const tag = b.current_bar_breakout ? "⚡ NOW " : "";
                topTxt = `<span class="${top.bull ? "green" : "red"}"><strong>${tag}${top.bull ? "LONG" : "SHORT"}</strong> E:${fmtPx(top.levels.entry)} · SL:${fmtPx(top.levels.stop)} · T1:${fmtPx(top.levels.t1)}</span>`;
              }
            } else {
              topTxt = `<span class="${top.is_incomplete ? "cyan" : top.bull ? "green" : "red"}">${top.is_incomplete ? "FORMING " : ""}${top.name} (${top.score.toFixed(1)}) · E:${fmtPx(top.levels.entry)}</span>`;
            }
          }
          return `<tr>
            <td class="amber"><strong>${r.symbol}</strong></td>
            <td class="num">${fmtPx(r.last_price)}</td>
            <td class="num">${r.total_detected}</td>
            <td class="num green"><strong>${r.live_count}</strong></td>
            <td class="num cyan">${r.in_process_count}</td>
            <td class="num">${r.concluded_count}</td>
            <td class="num">${r.t1_win_rate !== null ? r.t1_win_rate.toFixed(1) + "%" : "NA"}</td>
            <td>${topTxt}</td>
            <td class="act"><button class="act-btn" data-wl-open="${r.symbol}" data-wl-tf="${wlTf}" data-wl-model="${wlModel}">LOAD</button></td>
          </tr>`;
        })
        .join("");
    });
    document.getElementById("tbodyWatchlist").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-wl-open]");
      if (!btn) return;
      const targetSym = btn.dataset.wlOpen;
      const targetTf = btn.dataset.wlTf || document.getElementById("wlTimeframeSelect")?.value || state.resolution;
      const targetModel = btn.dataset.wlModel || state.wlModel || state.model;
      closeModal("modalWatchlist");
      if (targetModel !== state.model) {
        await setActiveModel(targetModel, false);
      }
      await runScan(targetSym, targetTf);
      const pane = getActivePane();
      if (pane && pane.selectedPattern) {
        // Ensure active overlay filter doesn't hide the setup loaded from Scanner
        if (
          (state.overlayMode === "live" && pane.selectedPattern.category !== "live") ||
          (state.overlayMode === "forming" && pane.selectedPattern.category !== "in_process")
        ) {
          setOverlayModeUI("selected");
        }
        pane.chart?.setSelectedPattern(pane.selectedPattern, true);
        // Switch blotter tab cleanly to LIVE or IN-PROCESS to match the loaded setup
        const targetTab = pane.selectedPattern.category === "in_process" ? "in_process" : "live";
        document.querySelector(`.btab[data-tab="${targetTab}"]`)?.click();
      }
    });

    // F5 MCP Connect
    document.getElementById("mcpTransport").addEventListener("change", (e) => {
      document.getElementById("mcpHttpGroup").classList.toggle("hidden", e.target.value !== "http");
      document.getElementById("mcpStdioGroup").classList.toggle("hidden", e.target.value !== "stdio");
    });
    document.getElementById("btnConnectMcp").addEventListener("click", async () => {
      const transport = document.getElementById("mcpTransport").value;
      const remote_url = document.getElementById("mcpRemoteUrl").value.trim();
      const cmdParts = document.getElementById("mcpStdioCmd").value.trim().split(/\s+/);
      document.getElementById("mcpStatusBanner").textContent = "Connecting to Delta Exchange MCP...";
      const res = await apiPost("/api/mcp/connect", {
        transport,
        remote_url,
        stdio_command: cmdParts[0] || "uvx",
        stdio_args: cmdParts.slice(1),
      });
      renderMcpStatus(res.status);
      refreshLogs();
    });

    // F6 Keys Save / Clear
    document.getElementById("btnSaveKeys").addEventListener("click", async () => {
      const api_key = document.getElementById("inputApiKey").value.trim();
      const api_secret = document.getElementById("inputApiSecret").value.trim();
      const res = await apiPost("/api/credentials", { api_key, api_secret });
      state.hasCredentials = !!res.has_credentials;
      updateStatusLeds();
      closeModal("modalKeys");
      refreshAccount();
    });
    document.getElementById("btnClearKeys").addEventListener("click", async () => {
      document.getElementById("inputApiKey").value = "";
      document.getElementById("inputApiSecret").value = "";
      await apiPost("/api/credentials", { api_key: "", api_secret: "" });
      state.hasCredentials = false;
      updateStatusLeds();
      closeModal("modalKeys");
      refreshAccount();
    });

    // Bloomberg Keyboard Shortcuts (/, F1, F2, F5, F6, Esc)
    window.addEventListener("keydown", (e) => {
      if (e.key === "/" && document.activeElement.tagName !== "INPUT") {
        e.preventDefault();
        symInput.focus();
        symInput.select();
      } else if (e.key === "F1") {
        e.preventDefault();
        openModal("modalParams");
      } else if (e.key === "F2") {
        e.preventDefault();
        syncWatchlistModalControls(true);
        openModal("modalWatchlist");
      } else if (e.key === "F3") {
        e.preventDefault();
        syncAlgoUI();
        hydrateAlgoStatusFromServer(false);
        openModal("modalAlgo");
      } else if (e.key === "F4") {
        e.preventDefault();
        setActiveView(state.activeView === "options" ? "futures" : "options", true);
      } else if (e.key === "F8") {
        e.preventDefault();
        setActiveView(state.activeView === "pure_algos" ? "futures" : "pure_algos", true);
      } else if (e.key === "F9") {
        e.preventDefault();
        setActiveView(state.activeView === "chain" ? "futures" : "chain", true);
      } else if (e.key === "F5") {
        e.preventDefault();
        document.getElementById("btnOpenMcp").click();
      } else if (e.key === "F6") {
        e.preventDefault();
        openModal("modalKeys");
      } else if (e.key === "F7") {
        e.preventDefault();
        const qm = document.getElementById("modalQuickChart");
        if (qm && qm.classList.contains("hidden")) {
          openQuickChartModal();
        } else {
          closeQuickChartModal();
        }
      } else if (e.key === "Delete" || e.key === "Backspace") {
        const tag = (document.activeElement?.tagName || "").toUpperCase();
        if (tag !== "INPUT" && tag !== "SELECT" && tag !== "TEXTAREA") {
          if (isQuickChartOpen()) {
            const targetIdx = getQuickChartSelectedPaneIdx();
            if (targetIdx >= 0 && state.quickChart.panes[targetIdx]?.chart?.deleteSelectedDrawing?.()) {
              syncQuickChartDrawToolbar();
              e.preventDefault();
            }
          } else if (state.activeView === "futures") {
            const anyModalOpen = Array.from(document.querySelectorAll(".bb-modal-backdrop")).some((m) => !m.classList.contains("hidden"));
            if (!anyModalOpen) {
              const targetIdx = getMainSelectedPaneIdx();
              if (targetIdx >= 0 && state.panes[targetIdx]?.chart?.deleteSelectedDrawing?.()) {
                syncFutDrawToolbar();
                e.preventDefault();
              }
            }
          }
        }
      } else if (e.key === "Escape") {
        const maModal = document.getElementById("modalMaIndicators");
        if (maModal && !maModal.classList.contains("hidden")) {
          closeModal("modalMaIndicators");
          e.preventDefault();
          return;
        }
        if (isQuickChartOpen()) {
          let consumed = false;
          for (let i = 0; i < state.quickChart.layoutCount; i++) {
            if (state.quickChart.panes[i]?.chart?.cancelActiveDrawing?.()) {
              consumed = true;
            }
          }
          if (state.quickChart.drawMode) {
            setQuickChartDrawMode(null);
            consumed = true;
          }
          if (consumed) {
            e.preventDefault();
            return;
          }
        } else if (state.activeView === "futures") {
          const anyModalOpen = Array.from(document.querySelectorAll(".bb-modal-backdrop")).some((m) => !m.classList.contains("hidden"));
          if (!anyModalOpen) {
            let consumed = false;
            for (let i = 0; i < state.layoutCount; i++) {
              if (state.panes[i]?.chart?.cancelActiveDrawing?.()) {
                consumed = true;
              }
            }
            if (state.futDrawMode) {
              setFutDrawMode(null);
              consumed = true;
            }
            if (consumed) {
              e.preventDefault();
              return;
            }
          }
        }
        closeQuickChartModal();
        document.querySelectorAll(".bb-modal-backdrop").forEach((m) => m.classList.add("hidden"));
      }
    });
  }

  // =========================================================================
  // ALGO AUTO-EXECUTION ENGINE (SERVER-SIDE 3S MONITOR + WS FAST TRIGGER)
  // =========================================================================
  function algoSignalKey(symbol, resolution, model, p) {
    const dir = p?.bull ? "L" : "S";
    if (model === "breakout" && p?.breakout) {
      const nBars = Number(p.breakout.lookback_candles || 3);
      const st = p.breakout.start_time || 0;
      const tr = p.breakout.trig_time || 0;
      return `breakout:${nBars}:${symbol}:${resolution}:${dir}:${st}:${tr}`;
    }
    const c1t = p?.sfc?.c1?.time || 0;
    const c4t = p?.sfc?.c4?.time || 0;
    return `sfc3:${symbol}:${resolution}:${dir}:${c1t}:${c4t}`;
  }

  function buildArmedChartsPayload() {
    const armed = [];
    for (let i = 0; i < state.layoutCount; i++) {
      const p = state.panes[i];
      if (!p || !p.symbol) continue;
      const lev = resolvePaneLeverage(p);
      for (const m of ALL_MODELS) {
        if (!isPaneModelAuto(i, m)) continue;
        armed.push({
          pane: i,
          symbol: p.symbol,
          resolution: p.resolution,
          model: m,
          leverage: lev,
        });
      }
    }
    return armed;
  }

  async function syncAlgoConfigToServer() {
    try {
      const res = await apiPost("/api/algo/config", {
        enabled: !!state.algo.enabled,
        mode: state.execMode,
        bridge_mode: state.bridgeMode,
        fund_pct: state.algo.fundPct,
        model: state.model,
        model_scope: state.algo.modelScope,
        sfc_trigger: state.algo.sfcTrigger,
        order_type: state.algo.orderType,
        target_slot: state.algo.targetSlot,
        dir_filter: state.algo.dirFilter,
        max_positions: state.algo.maxPositions,
        one_per_symbol: state.algo.onePerSymbol,
        leverage: Number(state.algo.leverage || document.getElementById("algoLeverage")?.value || document.getElementById("ordLeverage")?.value || 20),
        stop_trigger_method: document.getElementById("ordTriggerMethod")?.value || "mark_price",
        sfc_config: state.sfcConfig,
        breakout_config: state.breakoutConfig,
        armed_charts: buildArmedChartsPayload(),
      });
      if (res && res.success) {
        applyServerAlgoStatus(res, false);
      }
    } catch (err) {
      console.error("Failed to sync algo config to server:", err);
    }
  }

  function applyServerAlgoStatus(res, isInit = false) {
    if (!res || !res.success) return;
    if (res.cross_strategy_lock === "lock" || res.cross_strategy_lock === "allow_both") {
      if (state.crossStrategyLock !== res.cross_strategy_lock) {
        state.crossStrategyLock = res.cross_strategy_lock;
        try {
          localStorage.setItem("delta_cross_strategy_lock", state.crossStrategyLock);
        } catch (_) {}
        syncCrossLockUI();
      }
    }
    const prevExecCount = state.lastKnownAlgoExecCount;
    const nextExecCount = Number(res.executed_count || 0);
    state.algoServerStatus = {
      running: !!res.running,
      last_tick_ts: Number(res.last_tick_ts || 0),
      last_summary: res.last_summary || "IDLE",
      executed_count: nextExecCount,
    };

    // On page reload, hydrate live running server algo state so UI never desyncs from the background engine
    if (isInit && res.running && res.config) {
      const cfg = res.config;
      state.algo.enabled = true;
      if (cfg.fund_pct) state.algo.fundPct = Number(cfg.fund_pct);
      if (cfg.model_scope) state.algo.modelScope = cfg.model_scope;
      if (cfg.sfc_trigger) state.algo.sfcTrigger = cfg.sfc_trigger;
      if (cfg.order_type) state.algo.orderType = cfg.order_type;
      if (cfg.target_slot) state.algo.targetSlot = cfg.target_slot;
      if (cfg.dir_filter) state.algo.dirFilter = cfg.dir_filter;
      if (cfg.max_positions) state.algo.maxPositions = Number(cfg.max_positions);
      if (cfg.one_per_symbol !== undefined) state.algo.onePerSymbol = !!cfg.one_per_symbol;
      if (Array.isArray(cfg.armed_charts) && cfg.armed_charts.length) {
        state.algo.chartAutoByModel = emptyChartAutoByModel();
        cfg.armed_charts.forEach((ch) => {
          const idx = Math.max(0, Math.min(3, Number(ch.pane || 0)));
          const m = ALL_MODELS.includes(ch.model) ? ch.model : (ALL_MODELS.includes(cfg.model) ? cfg.model : state.model);
          setPaneModelAuto(idx, m, true);
          if (state.panes[idx] && ch.symbol) {
            state.panes[idx].symbol = ch.symbol;
            if (ch.resolution) state.panes[idx].resolution = ch.resolution;
          }
        });
      }
      if (cfg.mode === "live" || cfg.mode === "paper") {
        state.execMode = cfg.mode;
        document.querySelectorAll(".em-btn").forEach((b) => {
          b.classList.toggle("active", b.dataset.mode === state.execMode);
        });
        document.getElementById("liveWarningBar")?.classList.toggle("hidden", state.execMode !== "live");
        updateSubmitButtonLabel();
      }
    }

    if (Array.isArray(res.logs)) {
      renderAlgoLogRows(res.logs);
    }

    if (!isInit && prevExecCount !== null && nextExecCount > prevExecCount) {
      refreshAccount();
      refreshLogs();
      const topEv = (res.logs || []).find((r) => r.status === "EXECUTED" || r.status === "SKIPPED" || r.status === "ERROR");
      if (topEv) {
        if (topEv.status === "EXECUTED") {
          flashChartToast(`⚡ SERVER ALGO ${topEv.side} ${topEv.size} ${topEv.symbol} (${topEv.fund_pct}%) · SL ${fmtPx(topEv.stop_loss)} · TP ${fmtPx(topEv.take_profit)}`);
        } else {
          flashChartToast(`SERVER ALGO ${topEv.status} (${topEv.symbol}): ${topEv.reason || topEv.message}`);
        }
      }
    }
    state.lastKnownAlgoExecCount = nextExecCount;
    updateAlgoServerSubBanner();
    if (isInit && res.running) {
      syncAlgoUI();
    }
  }

  async function hydrateAlgoStatusFromServer(isInit = false) {
    try {
      const res = await apiGet("/api/algo/status");
      if (res && res.success) {
        applyServerAlgoStatus(res, isInit);
      }
    } catch (_) {}
  }

  function updateAlgoServerSubBanner() {
    const subEl = document.getElementById("algoMasterSub");
    if (!subEl) return;
    const srv = state.algoServerStatus;
    if (state.algo.enabled || srv.running) {
      const ageSec = srv.last_tick_ts ? Math.max(0, Math.round(Date.now() / 1000 - srv.last_tick_ts)) : null;
      const hb = ageSec !== null ? `checked ${ageSec}s ago` : "starting 3s monitor...";
      subEl.innerHTML = `<span class="green">● SERVER 3S ENGINE ACTIVE</span> · ${srv.last_summary || "WATCHING"} · <span class="cyan">${hb}</span> (runs even if tab is backgrounded)`;
    } else {
      subEl.textContent = "Only newly triggered entries after arming will auto-execute with setup SL & Target. Existing history is never replayed.";
    }
  }

  function snapshotPaneAlgoBaseline(pane) {
    if (!pane) return;
    if (!pane.algoSeenIds) pane.algoSeenIds = new Set();
    pane.algoSeenIds.clear();
    const activeModel = pane.analysis?.model || state.model;
    pane.algoBaselineKey = `${pane.symbol}:${pane.resolution}:${activeModel}`;
    if (!pane.analysis) return;
    // Only snapshot setups whose entry has ALREADY happened (or concluded), using immutable timestamp keys.
    for (const p of [...(pane.analysis.live || []), ...(pane.analysis.concluded || [])]) {
      if (p) {
        pane.algoSeenIds.add(algoSignalKey(pane.symbol, pane.resolution, activeModel, p));
      }
    }
  }

  function snapshotPaneAlgoBaselineIfChanged(pane) {
    if (!pane) return false;
    const key = `${pane.symbol}:${pane.resolution}:${state.model}`;
    if (pane.algoBaselineKey !== key) {
      snapshotPaneAlgoBaseline(pane);
      return true;
    }
    return false;
  }

  function snapshotAllPanesAlgoBaseline() {
    state.panes.forEach((p) => snapshotPaneAlgoBaseline(p));
  }

  async function pollArmedAlgoPanes() {
    if (!state.algo.enabled) return;
    const now = Date.now();
    for (let i = 0; i < state.layoutCount; i++) {
      const pane = state.panes[i];
      if (!pane || !pane.loaded || !isPaneModelAuto(i, state.model)) continue;
      // Fallback REST poll if no WS candlestick arrived for > 8s (e.g., quiet market or bar rollover)
      if (now - (pane.lastWsCandleTs || 0) < 7500) continue;
      const mySeq = pane.scanSeq || 0;
      const mySym = pane.symbol;
      const myRes = pane.resolution;
      const reqModel = state.model;
      if (pane.candlesSymRes !== `${mySym}:${myRes}`) continue;
      try {
        const data = await apiPost("/api/scan", {
          symbol: mySym,
          resolution: myRes,
          limit: state.candleLimit,
          bridge_mode: state.bridgeMode,
          model: reqModel,
          config: state.config,
          sfc_config: state.sfcConfig,
          breakout_config: state.breakoutConfig,
        });
        if ((pane.scanSeq || 0) !== mySeq || pane.symbol !== mySym || pane.resolution !== myRes || state.model !== reqModel) continue;
        if (!data.success || !data.analysis) continue;
        if (data.analysis.model && data.analysis.model !== reqModel) {
          console.warn(`Ignoring mismatched algo poll model: expected ${reqModel}, got ${data.analysis.model}`);
          continue;
        }
        pane.candles = data.candles || pane.candles;
        pane.candlesSymRes = `${mySym}:${myRes}`;
        pane.analysis = data.analysis;
        if (data.ticker) pane.ticker = data.ticker;
        const allPats = getPanePatterns(pane);
        const prevId = pane.selectedPattern ? pane.selectedPattern.id : null;
        pane.selectedPattern =
          allPats.find((p) => p.id === prevId) ||
          (pane.analysis.live || []).find((p) => !p.model || p.model === reqModel) ||
          (pane.analysis.in_process || []).find((p) => !p.model || p.model === reqModel) ||
          null;
        pane.chart.setStrategySeries?.(null);
        pane.chart.setData(pane.candles, allPats, pane.selectedPattern, true);
        updateTileHeader(pane);
        if (pane.index === state.activePaneIdx) {
          state.candles = pane.candles;
          state.analysis = pane.analysis;
          state.selectedPattern = pane.selectedPattern;
          renderAnalysis();
          renderInspector(state.selectedPattern);
        }
        evaluatePaneAlgoSignals(pane);
      } catch (_) {}
    }
  }

  function readAlgoConfigFromModal() {
    const pct = Math.max(0.5, Math.min(100, Number(document.getElementById("algoFundPct")?.value || state.algo.fundPct || 10)));
    state.algo.fundPct = Number(pct.toFixed(1));
    state.algo.modelScope = document.getElementById("algoModelScope")?.value || state.algo.modelScope;
    state.algo.sfcTrigger = document.getElementById("algoSfcTrigger")?.value || state.algo.sfcTrigger || "c4_open";
    state.algo.orderType = document.getElementById("algoOrderType")?.value || state.algo.orderType;
    state.algo.targetSlot = document.getElementById("algoTargetSlot")?.value || state.algo.targetSlot;
    state.algo.dirFilter = document.getElementById("algoDirFilter")?.value || state.algo.dirFilter;
    state.algo.maxPositions = Math.max(1, Math.min(20, Math.round(Number(document.getElementById("algoMaxPositions")?.value || 3))));
    const oneChk = document.getElementById("algoOnePerSymbol");
    if (oneChk) state.algo.onePerSymbol = !!oneChk.checked;
    const algoLevEl = document.getElementById("algoLeverage");
    if (algoLevEl && Number(algoLevEl.value) >= 1) {
      const levVal = Math.round(Number(algoLevEl.value));
      state.algo.leverage = levVal;
      if (!state.algo.leverageBySymbol || typeof state.algo.leverageBySymbol !== "object") {
        state.algo.leverageBySymbol = {};
      }
      state.algo.leverageBySymbol[state.symbol] = levVal;
    }
  }

  function setAlgoMasterEnabled(enabled) {
    state.algo.enabled = !!enabled;
    if (state.algo.enabled) {
      snapshotAllPanesAlgoBaseline();
      // If user enables Master Algo while no chart/setup is armed yet, auto-arm ONLY the active chart + active setup model
      if (!hasAnyArmedChart()) {
        setPaneModelAuto(state.activePaneIdx, state.model, true);
      }
    }
    saveAlgoConfig();
    syncAlgoUI();
    syncAlgoConfigToServer();
  }

  let pendingCrossLockPrompt = null;

  function escCrossLockHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function syncCrossLockUI() {
    const mode = state.crossStrategyLock === "allow_both" ? "allow_both" : "lock";
    const algoSel = document.getElementById("algoCrossLockSelect");
    if (algoSel) {
      algoSel.value = mode;
      algoSel.classList.toggle("is-allow-both", mode === "allow_both");
    }
    const optSel = document.getElementById("optCrossLockSelect");
    if (optSel) {
      optSel.value = mode;
    }
    const optWrap = document.getElementById("optCrossLockWrap");
    if (optWrap) {
      optWrap.classList.toggle("is-allow-both", mode === "allow_both");
    }
  }

  async function loadCrossLockSetting() {
    try {
      const res = await apiGet("/api/guards/cross-lock");
      if (res && res.success && (res.mode === "lock" || res.mode === "allow_both")) {
        state.crossStrategyLock = res.mode;
        try {
          localStorage.setItem("delta_cross_strategy_lock", res.mode);
        } catch (_) {}
        syncCrossLockUI();
      }
    } catch (_) {}
  }

  async function updateCrossLockMode(mode) {
    const norm = mode === "allow_both" ? "allow_both" : "lock";
    try {
      const res = await apiPost("/api/guards/cross-lock", { mode: norm });
      if (res && res.success) {
        state.crossStrategyLock = res.mode === "allow_both" ? "allow_both" : "lock";
        try {
          localStorage.setItem("delta_cross_strategy_lock", state.crossStrategyLock);
        } catch (_) {}
        syncCrossLockUI();
        flashChartToast(
          state.crossStrategyLock === "lock"
            ? "CROSS-STRATEGY LOCK: ON (BLOCK SAME SYMBOL)"
            : "CROSS-STRATEGY LOCK: ALLOW BOTH (INDEPENDENT)"
        );
      } else {
        flashChartToast(`CROSS-LOCK ERR: ${res?.error || "Failed"}`);
        syncCrossLockUI();
      }
    } catch (err) {
      flashChartToast(`CROSS-LOCK ERR: ${err.message}`);
      syncCrossLockUI();
    }
  }

  function openCrossLockWarnModal({ target, symbols, conflictData, onProceed, onCancel }) {
    const leadEl = document.getElementById("crossLockWarnLead");
    const listEl = document.getElementById("crossLockWarnList");
    const noteEl = document.getElementById("crossLockWarnNote");
    const btnPrimary = document.getElementById("btnCrossLockPrimary");
    const btnAllowBoth = document.getElementById("btnCrossLockAllowBoth");
    const symTxt = (conflictData?.conflicting_symbols || symbols || []).join(", ") || "this symbol";
    const conflicts = Array.isArray(conflictData?.conflicts) ? conflictData.conflicts : [];
    const hasStrat = !!conflictData?.has_strategy_conflict;
    const hasPos = !!conflictData?.has_open_position_conflict;

    if (leadEl) {
      const activatingLabel = target === "f4" ? "F4 FnO STRATEGY" : "F3 ALGO";
      leadEl.innerHTML = `Cannot activate <strong>${escCrossLockHtml(activatingLabel)}</strong> on <strong class="amber">${escCrossLockHtml(symTxt)}</strong> under <strong>Cross-Strategy Lock ON</strong>. Choose how to proceed:`;
    }

    if (listEl) {
      listEl.innerHTML = conflicts
        .map((c) => {
          const bCls = c.type === "f3_algo" ? "f3" : c.type === "f4_strategy" ? "f4" : "pos";
          const bLbl = c.type === "f3_algo" ? "F3 ALGO" : c.type === "f4_strategy" ? "F4 FnO" : "OPEN POS";
          return `<div class="cross-lock-warn-item"><span class="cross-lock-badge ${bCls}">${bLbl}</span><span>${escCrossLockHtml(c.message || "")}</span></div>`;
        })
        .join("");
    }

    let primaryStartsTarget = true;
    if (target === "f4") {
      if (hasPos) {
        if (noteEl) {
          noteEl.textContent = "Delta Exchange nets same-symbol futures orders into the existing open position. Pausing F3 ALGO will NOT close your live exchange position or cancel its bracket orders.";
        }
        if (btnPrimary) {
          if (hasStrat) {
            btnPrimary.style.display = "";
            btnPrimary.textContent = "PAUSE F3 ALGO (KEEP POSITION SAFE)";
            primaryStartsTarget = false;
          } else {
            btnPrimary.style.display = "none";
          }
        }
        if (btnAllowBoth) btnAllowBoth.textContent = "SWITCH TO ALLOW BOTH & START ANYWAY";
      } else {
        if (noteEl) {
          noteEl.textContent = "Pausing F3 ALGO on the conflicting symbol keeps Cross-Strategy Lock ON so only F4 FnO trades it.";
        }
        if (btnPrimary) {
          btnPrimary.style.display = "";
          btnPrimary.textContent = "PAUSE F3 ALGO & START F4";
          primaryStartsTarget = true;
        }
        if (btnAllowBoth) btnAllowBoth.textContent = "SWITCH TO ALLOW BOTH & START";
      }
    } else {
      const f4HasTranches = conflicts.some((c) => c.has_tranches);
      if (noteEl) {
        noteEl.textContent = f4HasTranches
          ? "Stopping F4 FnO pauses its monitor and cancels any 5:31 PM auto-resume WITHOUT force-closing open F4 tranches."
          : "Stopping F4 FnO cancels its monitor / 5:31 PM auto-resume and keeps Cross-Strategy Lock ON for F3 ALGO.";
      }
      if (btnPrimary) {
        btnPrimary.style.display = "";
        btnPrimary.textContent = "STOP F4 FnO & ENABLE F3";
        primaryStartsTarget = true;
      }
      if (btnAllowBoth) btnAllowBoth.textContent = "SWITCH TO ALLOW BOTH & ENABLE F3";
    }

    pendingCrossLockPrompt = { target, symbols: conflictData?.conflicting_symbols || symbols || [], primaryStartsTarget, onProceed, onCancel };
    openModal("modalCrossLockWarn");
  }

  async function guardCrossLockActivation({ target, symbols, mode, onProceed }) {
    const cleanSyms = [...new Set((symbols || []).map((s) => String(s || "").trim().toUpperCase()).filter(Boolean))];
    if (state.crossStrategyLock !== "lock" || !cleanSyms.length) {
      onProceed?.();
      return;
    }
    try {
      const res = await apiPost("/api/guards/cross-lock/check", {
        target,
        symbols: cleanSyms,
        mode: mode || state.execMode || "paper",
      });
      if (res && res.conflict) {
        openCrossLockWarnModal({ target, symbols: cleanSyms, conflictData: res, onProceed });
        return;
      }
    } catch (err) {
      console.warn("Cross-lock pre-check failed:", err);
    }
    onProceed?.();
  }

  function requestSetAlgoMasterEnabled(enable, skipCrossLockCheck = false) {
    if (!enable) {
      setAlgoMasterEnabled(false);
      flashChartToast("MASTER ALGO DISABLED");
      return;
    }
    if (!skipCrossLockCheck) {
      const targetSyms = [];
      const anyArmed = hasAnyArmedChart();
      for (let i = 0; i < state.layoutCount; i++) {
        for (const m of ALL_MODELS) {
          if (isPaneModelAuto(i, m) || (!anyArmed && i === state.activePaneIdx && m === state.model)) {
            targetSyms.push(state.panes[i].symbol);
          }
        }
      }
      guardCrossLockActivation({
        target: "f3",
        symbols: targetSyms,
        mode: state.execMode,
        onProceed: () => requestSetAlgoMasterEnabled(true, true),
      });
      return;
    }
    if (state.execMode === "live") {
      if (!state.hasCredentials) {
        flashChartToast("API KEYS REQUIRED FOR LIVE ALGO (OPEN F6 KEYS)");
        openModal("modalKeys");
        return;
      }
      const armedCharts = [];
      const anyArmed = hasAnyArmedChart();
      for (let i = 0; i < state.layoutCount; i++) {
        for (const m of ALL_MODELS) {
          if (isPaneModelAuto(i, m) || (!anyArmed && i === state.activePaneIdx && m === state.model)) {
            armedCharts.push(`Chart ${i + 1}: ${state.panes[i].symbol} ${state.panes[i].resolution} [${modelShortTag(m)}]`);
          }
        }
      }
      document.getElementById("confirmLiveAlgoSummary").innerHTML = `
        <div><strong>ENVIRONMENT:</strong> <span class="red">DELTA EXCHANGE INDIA PRODUCTION (LIVE REAL FUNDS)</span></div>
        <div><strong>POSITION SIZING:</strong> <span class="amber">${state.algo.fundPct}% OF AVAILABLE FUNDS</span></div>
        <div><strong>SETUP TRIGGER:</strong> ${state.algo.modelScope === "active" ? "PER-CHART INDEPENDENT SETUPS" : state.algo.modelScope.toUpperCase()} · ${state.algo.dirFilter.toUpperCase()}</div>
        <div><strong>ORDER &amp; BRACKET:</strong> ${state.algo.orderType === "market_order" ? "MARKET ENTRY" : "LIMIT ENTRY"} + SETUP SL + ${state.algo.targetSlot.toUpperCase()}</div>
        <div><strong>SAFETY GUARDS:</strong> Max ${state.algo.maxPositions} open · ${state.algo.onePerSymbol ? "1 trade per symbol" : "Multi per symbol"}</div>
        <div><strong>ARMED CHARTS:</strong> <span class="green">${armedCharts.join(", ")}</span></div>
      `;
      openModal("modalConfirmLiveAlgo");
      return;
    }
    setAlgoMasterEnabled(true);
    flashChartToast(`PAPER ALGO ARMED (${state.algo.fundPct}% AVAIL · ${state.algo.targetSlot.toUpperCase()})`);
  }

  function togglePaneAutoExec(paneIdx, enable, model = state.model, skipCrossLockCheck = false) {
    if (paneIdx < 0 || paneIdx >= 4) return;
    const m = ALL_MODELS.includes(model) ? model : state.model;
    if (enable && state.algo.enabled && !skipCrossLockCheck) {
      const sym = state.panes[paneIdx]?.symbol || state.symbol;
      guardCrossLockActivation({
        target: "f3",
        symbols: [sym],
        mode: state.execMode,
        onProceed: () => togglePaneAutoExec(paneIdx, true, m, true),
      });
      return;
    }
    setPaneModelAuto(paneIdx, m, !!enable);
    if (enable && state.algo.modelScope !== "active" && state.algo.modelScope !== m) {
      state.algo.modelScope = "active";
    }
    if (enable && m === state.model) {
      snapshotPaneAlgoBaseline(state.panes[paneIdx]);
    }
    saveAlgoConfig();
    syncAlgoUI();
    syncAlgoConfigToServer();
    const p = state.panes[paneIdx];
    const tag = modelShortTag(m);
    if (enable) {
      if (state.algo.enabled) {
        flashChartToast(`CHART ${paneIdx + 1} (${p.symbol} ${p.resolution}) ${tag} AUTO ON (${state.algo.fundPct}% AVAIL)`);
      } else {
        flashChartToast(`CHART ${paneIdx + 1} ${tag} ARMED — ENABLE MASTER ALGO IN F3 ALGO TO EXECUTE`);
      }
    } else {
      flashChartToast(`CHART ${paneIdx + 1} (${p.symbol}) ${tag} AUTO OFF`);
    }
  }

  function updateAlgoSizingPreview() {
    const el = document.getElementById("algoSizingPreview");
    if (!el) return;
    const pane = getActivePane();
    const sym = pane?.symbol || state.symbol;
    const ltp = pane?.ticker?.close || (pane?.candles?.length ? pane.candles[pane.candles.length - 1].close : 0);
    const cv = Number(pane?.productMeta?.contract_value || (sym.startsWith("BTC") ? 0.001 : sym.startsWith("ETH") ? 0.01 : 1));
    const lev = resolvePaneLeverage(pane);
    const avail = Number(state.balanceSummary?.available_balance || 0);
    const asset = state.balanceSummary?.asset_symbol || "USD";
    const pct = Number(state.algo.fundPct || 10);

    if (!ltp || avail <= 0) {
      el.innerHTML = `<span style="color:#8a9bb2">Awaiting live balance &amp; quote for <strong>${sym}</strong>...</span>`;
      return;
    }
    const usableMargin = avail * (pct / 100);
    const notionalPerCont = ltp * cv;
    const marginPerCont = notionalPerCont / lev;
    const contracts = marginPerCont > 0 ? Math.floor(usableMargin / marginPerCont) : 0;
    const estMargin = contracts * marginPerCont;
    const qtyCls = contracts >= 1 ? "green" : "red";

    el.innerHTML = `
      <div><strong>${sym}</strong> @ <span class="amber">${fmtPx(ltp)}</span> · <strong>${pct}%</strong> of <span class="cyan">${avail.toFixed(2)} ${asset}</span> × <strong>${lev}x</strong></div>
      <div>Auto Size: <strong class="${qtyCls}">${contracts.toLocaleString()} contracts</strong> · Est Margin: <strong>${estMargin.toFixed(2)} ${asset}</strong> (1 cont ≈ ${marginPerCont.toFixed(4)} ${asset})</div>
    `;
  }

  function renderAlgoChartToggles() {
    const wrap = document.getElementById("algoChartList");
    if (!wrap) return;
    const rows = [];
    for (let i = 0; i < state.layoutCount; i++) {
      const p = state.panes[i];
      const btns = ALL_MODELS.map((m) => {
        const on = isPaneModelAuto(i, m);
        const cls = on ? (state.algo.enabled ? "tile-auto-btn algo-live" : "tile-auto-btn algo-armed") : "tile-auto-btn";
        const lbl = `${modelShortTag(m)}: ${on ? (state.algo.enabled ? "ON" : "PAUSED") : "OFF"}`;
        return `<button class="${cls}" data-modal-pane-auto="${i}" data-modal-pane-model="${m}" type="button">${lbl}</button>`;
      }).join("");
      rows.push(`
        <div class="algo-chart-row">
          <span><strong>Chart ${i + 1}:</strong> <span class="amber">${p.symbol}</span> · ${p.resolution} · <span class="cyan">${resolvePaneLeverage(p)}x</span></span>
          <span style="display:inline-flex; gap:4px; flex-wrap:wrap;">${btns}</span>
        </div>
      `);
    }
    wrap.innerHTML = rows.join("");
  }

  function syncAlgoUI() {
    const masterOn = !!state.algo.enabled;
    const anyChartOn = hasAnyArmedChart();
    const activeModel = state.model;
    const activeTag = modelShortTag(activeModel);
    const activeChartOn = isPaneModelAuto(state.activePaneIdx, activeModel);

    // Topbar F3 ALGO LED
    const led = document.getElementById("algoLed");
    if (led) {
      led.className = `led ${masterOn && anyChartOn ? "led-on" : masterOn || anyChartOn ? "led-warn" : "led-off"}`;
    }

    // Strategy Switcher pill dots showing which strategies are armed across visible charts
    for (const m of ALL_MODELS) {
      const dot = document.querySelector(`[data-mdl-dot="${m}"]`);
      if (!dot) continue;
      let armedForM = false;
      for (let i = 0; i < state.layoutCount; i++) {
        if (isPaneModelAuto(i, m)) {
          armedForM = true;
          break;
        }
      }
      dot.classList.toggle("hidden", !armedForM);
      dot.classList.toggle("paused", armedForM && !masterOn);
    }

    // Active Chart Header Button (independent per setup model: SFC3 / BRK)
    const hdrBtn = document.getElementById("btnToggleChartAlgo");
    if (hdrBtn) {
      hdrBtn.classList.remove("algo-live", "algo-armed");
      if (activeChartOn && masterOn) {
        hdrBtn.textContent = `⚡ ${activeTag} AUTO: ON (${state.algo.fundPct}%)`;
        hdrBtn.classList.add("algo-live");
      } else if (activeChartOn) {
        hdrBtn.textContent = `${activeTag} AUTO: PAUSED`;
        hdrBtn.classList.add("algo-armed");
      } else {
        hdrBtn.textContent = `${activeTag} AUTO: OFF`;
      }
      hdrBtn.title = `Toggle auto-execution independently for ${activeTag} on Chart ${state.activePaneIdx + 1}`;
    }

    // Per-Pane Tile Header Buttons (independent for active setup model)
    for (let i = 0; i < 4; i++) {
      const tBtn = document.querySelector(`[data-pane-auto="${i}"]`);
      if (!tBtn) continue;
      const on = isPaneModelAuto(i, activeModel);
      tBtn.classList.remove("algo-live", "algo-armed");
      if (on && masterOn) {
        tBtn.textContent = `⚡ ${activeTag}: ON`;
        tBtn.classList.add("algo-live");
      } else if (on) {
        tBtn.textContent = `${activeTag}: PAUSED`;
        tBtn.classList.add("algo-armed");
      } else {
        tBtn.textContent = `${activeTag}: OFF`;
      }
    }

    // Modal Master Banner & Form Inputs
    const mBar = document.getElementById("algoMasterBar");
    const mLed = document.getElementById("algoModalLed");
    const mTitle = document.getElementById("algoMasterStatus");
    const mBtn = document.getElementById("btnAlgoMasterToggle");
    const mPill = document.getElementById("algoExecModePill");
    if (mBar) mBar.classList.toggle("enabled", masterOn);
    if (mLed) mLed.className = `led ${masterOn ? "led-on" : "led-off"}`;
    if (mTitle) {
      mTitle.textContent = masterOn
        ? `ALGO EXECUTION: ENABLED (${state.algo.fundPct}% AVAIL)`
        : "ALGO EXECUTION: DISABLED";
      mTitle.className = `algo-master-title ${masterOn ? "green" : ""}`;
    }
    if (mBtn) {
      mBtn.textContent = masterOn ? "DISABLE ALGO" : "ENABLE ALGO";
      mBtn.className = `algo-power-btn ${masterOn ? "on" : "off"}`;
    }
    if (mPill) {
      mPill.textContent = state.execMode === "live" ? "LIVE INDIA PROD" : "PAPER SIM";
      mPill.className = `algo-mode-pill ${state.execMode === "live" ? "live" : ""}`;
    }

    const pctEl = document.getElementById("algoFundPct");
    if (pctEl && document.activeElement !== pctEl) pctEl.value = state.algo.fundPct;
    document.querySelectorAll("[data-algo-pct]").forEach((b) => {
      b.classList.toggle("active", Math.abs(Number(b.dataset.algoPct) - Number(state.algo.fundPct)) < 0.01);
    });
    const setVal = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.value = v;
    };
    setVal("algoModelScope", state.algo.modelScope);
    setVal("algoSfcTrigger", state.algo.sfcTrigger === "c4_direction" ? "c4_direction" : "c4_open");
    setVal("algoOrderType", state.algo.orderType);
    setVal("algoTargetSlot", state.algo.targetSlot);
    setVal("algoDirFilter", state.algo.dirFilter);
    setVal("algoMaxPositions", state.algo.maxPositions);
    const oneChk = document.getElementById("algoOnePerSymbol");
    if (oneChk) oneChk.checked = !!state.algo.onePerSymbol;

    renderAlgoChartToggles();
    updateAlgoSizingPreview();
    updateAlgoServerSubBanner();
  }

  function renderAlgoLogRows(logs) {
    const tbody = document.getElementById("tbodyAlgoLog");
    if (!tbody) return;
    if (!logs || !logs.length) {
      tbody.innerHTML = `<tr><td colspan="10" class="empty-td">No algo signals executed yet. Enable Master Algo and toggle AUTO: ON on any chart.</td></tr>`;
      return;
    }
    tbody.innerHTML = logs
      .map((r) => {
        const tStr = new Date((r.ts || 0) * 1000).toISOString().slice(11, 19);
        const stCls =
          r.status === "EXECUTED"
            ? "pill-long"
            : r.status === "ARMED"
            ? "pill-cyan"
            : r.status === "SKIPPED" || r.status === "DISARMED"
            ? "pill-amber"
            : "pill-short";
        const sideHtml =
          r.side === "BUY" || r.side === "SELL"
            ? `<span class="pill ${r.side === "BUY" ? "pill-long" : "pill-short"}">${r.side}</span>`
            : `<span style="color:#758ba6">--</span>`;
        return `<tr>
          <td>${tStr}</td>
          <td><span class="${r.mode === "LIVE" ? "red" : "cyan"}">${r.mode}</span></td>
          <td><strong>${r.symbol}</strong> ${r.resolution}</td>
          <td>${r.pattern}</td>
          <td>${sideHtml}</td>
          <td class="num">${r.size || 0} <span style="color:#758ba6">(${r.fund_pct}%)</span></td>
          <td class="num amber">${r.entry ? fmtPx(r.entry) : "--"}</td>
          <td class="num red">${r.stop_loss ? fmtPx(r.stop_loss) : "--"}</td>
          <td class="num green">${r.take_profit ? fmtPx(r.take_profit) : "--"}</td>
          <td title="${r.message || ""}"><span class="pill ${stCls}">${r.status}${r.reason && r.reason !== "OK" ? " · " + r.reason : ""}</span></td>
        </tr>`;
      })
      .join("");
  }

  async function refreshAlgoLog() {
    try {
      const res = await apiGet("/api/algo/log");
      renderAlgoLogRows(res.logs || []);
    } catch (_) {}
  }

  async function evaluatePaneAlgoSignals(pane) {
    if (!pane || !state.algo.enabled) return;
    if (!pane.analysis || !pane.candles.length) return;
    if (pane.candlesSymRes !== `${pane.symbol}:${pane.resolution}`) return;

    const activeModel = pane.analysis.model || state.model;
    if (!isPaneModelAuto(pane.index, activeModel)) return;

    // Never evaluate signals without a matching baseline for this exact symbol + timeframe + model
    if (pane.algoBaselineKey !== `${pane.symbol}:${pane.resolution}:${activeModel}`) {
      snapshotPaneAlgoBaseline(pane);
      return;
    }

    const lastIdx = pane.candles.length - 1;
    const lastPx = pane.ticker?.close || pane.candles[lastIdx].close;
    const lev = resolvePaneLeverage(pane);

    const dispatchAlgoOrder = async (p, dedupeKey, customLabel = null) => {
      pane.algoSeenIds.add(dedupeKey);
      const tpPx = state.algo.targetSlot === "t2" && p.levels.t2 ? p.levels.t2 : p.levels.t1;
      const slPx = p.levels.stop;
      const entryPx = p.levels.entry || lastPx;
      const activeRrCfg = activeModel === "breakout" ? state.breakoutConfig : state.sfcConfig;
      const rrRatio =
        state.algo.targetSlot === "t2" && activeRrCfg.rr_t2_ratio > 0
          ? activeRrCfg.rr_t2_ratio
          : activeRrCfg.rr_ratio;

      try {
        const res = await apiPost("/api/algo/execute", {
          mode: state.execMode,
          bridge_mode: state.bridgeMode,
          symbol: pane.symbol,
          resolution: pane.resolution,
          model: activeModel,
          pattern_id: dedupeKey,
          pattern_name: customLabel || p.name,
          status_code: p.status_code || "",
          side: p.bull ? "buy" : "sell",
          order_type: state.algo.orderType,
          fund_pct: state.algo.fundPct,
          leverage: lev,
          rr_ratio: rrRatio,
          one_per_symbol: state.algo.onePerSymbol,
          max_open_positions: state.algo.maxPositions,
          entry_price: cleanPriceInput(entryPx),
          stop_loss: cleanPriceInput(slPx),
          take_profit: cleanPriceInput(tpPx),
          market_price: lastPx,
          stop_trigger_method: document.getElementById("ordTriggerMethod")?.value || "mark_price",
        });

        if (res.executed) {
          flashChartToast(
            `⚡ ALGO ${res.log_entry?.side || ""} ${res.size} ${pane.symbol} (${state.algo.fundPct}%) · SL ${fmtPx(res.log_entry?.stop_loss || slPx)} · TP ${fmtPx(res.log_entry?.take_profit || tpPx)}`
          );
          refreshAccount();
          refreshLogs();
        } else if (res.skipped && res.reason !== "DUPLICATE_SIGNAL") {
          flashChartToast(`ALGO SKIPPED (${pane.symbol}): ${res.reason}`);
        } else if (!res.skipped) {
          flashChartToast(`ALGO ORDER ERR (${pane.symbol}): ${res.error?.message || "Rejected"}`);
        }
        refreshAlgoLog();
      } catch (err) {
        console.error("Algo execute error:", err);
      }
    };

    // Confirmed LIVE Setups (SFC 3 Base C4 Open Entry + N-Bar Breakout Trigger)
    for (const p of pane.analysis.live || []) {
      if (!p) continue;
      const sigKey = algoSignalKey(pane.symbol, pane.resolution, activeModel, p);
      if (pane.algoSeenIds.has(sigKey)) continue;

      // Direction filter check
      if (state.algo.dirFilter === "long" && !p.bull) continue;
      if (state.algo.dirFilter === "short" && p.bull) continue;

      const isSfc = p.model === "sfc3";
      const isBrk = p.model === "breakout";
      let entryReady = false;
      if (isSfc) {
        const c4 = p.sfc?.c4;
        const c4Bar = c4?.bar ?? -1;
        const dirOk =
          state.algo.sfcTrigger === "c4_direction"
            ? (c4 ? (p.bull ? c4.c > c4.o : c4.c < c4.o) : false)
            : true;
        // Strict guard: ONLY enter on currently open Candle 4 (c4Bar === lastIdx) while targets are still pending
        entryReady =
          p.status_code === "LIVE_TARGETS_PENDING" &&
          !!p.execution?.entry_hit &&
          !p.execution?.t1_hit &&
          c4Bar === lastIdx &&
          dirOk;
      } else if (isBrk) {
        const trigBar = p.breakout?.trig_bar ?? -1;
        entryReady =
          p.status_code === "LIVE_TARGETS_PENDING" &&
          !!p.execution?.entry_hit &&
          !p.execution?.t1_hit &&
          trigBar === lastIdx;
      }
      if (!entryReady) continue;

      await dispatchAlgoOrder(p, sigKey);
    }
  }

  function readConfigFromModal() {
    const maxHold = Math.max(5, Math.min(300, Number(document.getElementById("cfg_sfc_max_hold")?.value || 48)));
    state.config = {
      bull_on: document.getElementById("cfg_bull_on").checked,
      bear_on: document.getElementById("cfg_bear_on").checked,
      inc_on: document.getElementById("cfg_inc_on").checked,
      use_lookback: document.getElementById("cfg_use_lookback").checked,
      lookback_bars: Number(document.getElementById("cfg_lookback_bars").value || 200),
    };
    state.candleLimit = Number(document.getElementById("cfg_candle_limit").value || 500);
    state.sfcConfig = {
      ...state.sfcConfig,
      bull_on: state.config.bull_on,
      bear_on: state.config.bear_on,
      inc_on: state.config.inc_on,
      use_lookback: state.config.use_lookback,
      lookback_bars: state.config.lookback_bars,
      max_hold_bars: maxHold,
    };
    state.breakoutConfig = {
      ...state.breakoutConfig,
      bull_on: state.config.bull_on,
      bear_on: state.config.bear_on,
      inc_on: state.config.inc_on,
      use_lookback: state.config.use_lookback,
      lookback_bars: state.config.lookback_bars,
      max_hold_bars: maxHold,
    };
    localStorage.setItem("delta_sfc_config", JSON.stringify(state.sfcConfig));
    localStorage.setItem("delta_breakout_config", JSON.stringify(state.breakoutConfig));
    syncMaIndicatorsToCharts();
  }

  let currentStrategyNoteTab = "sfc3";

  const STRATEGY_PRODUCT_NOTES = {
    sfc3: {
      title: "SFC 3 BASE — 3-Candle Base + C4 Open Reversal",
      subtitle: "Price-action reversal setup built around a 3-candle impulse-pullback-retrace sequence confirmed against the prior bar (C0), entering at the open of Candle 4.",
      badges: [
        { cls: "info", text: "TYPE: Mean-Reversion / Pullback" },
        { cls: "danger", text: "TAKER AUDIT: NEGATIVE (5m–4h)" },
        { cls: "warn", text: "BEST USE: Maker Limits / Discretionary" },
      ],
      longRules: [
        "C0 & C1 close bullish (C1.close > C1.open).",
        "C2 pulls back below C1 (C1.close > C2.close).",
        "C3 retraces deeper below C2.open (still holding C2.low).",
        "<strong>Entry:</strong> C4 open (immediate or C4 direction filter in F3 ALGO).",
        "<strong>Stop Loss:</strong> Exact C2.low (plus optional SL buffer %).",
        "<strong>Targets:</strong> T1 = Entry + Risk × R:R, T2 = Entry + Risk × R:R T2.",
      ],
      shortRules: [
        "Exact reverse of Long rules.",
        "C0 & C1 close bearish; C2 bounces above C1 (C1.close < C2.close).",
        "C3 closes above C2.open while holding below C2.high.",
        "<strong>Entry:</strong> C4 open · <strong>SL:</strong> Exact C2.high.",
        "<strong>Targets:</strong> T1 = Entry − Risk × R:R, T2 = Entry − Risk × R:R T2.",
      ],
      params: [
        ["R:R T1 / T2", "2.0 / 3.0", "Risk-to-reward multiples from Entry-to-C2 stop distance."],
        ["SL Buffer %", "0.0%", "Optional wick cushion beyond exact C2 low/high."],
        ["Strict Gap", "OFF", "Stricter separation filter between base candles."],
        ["Max Hold Bars", "48", "Bars before unresolved setup times out."],
        ["F3 Entry Timing", "C4 Open", "Enter immediately on C4 open or wait for C4 direction."],
      ],
      calloutCls: "danger",
      callout: "<strong>Delta India Fee Reality (21,600 candles @ 0.138% RT taker+GST+slip):</strong> Median 5m stop distance is only <strong>0.087%</strong> — taker fees consume <strong>120% of 1R on 5m</strong> and <strong>78% of 1R on 15m</strong>. Net returns were negative on every timeframe (5m −76.9%, 15m −71.2%, 1h −76.2%, 4h −123.6%). Avoid automated taker market orders on SFC 3 Base; prefer <strong>N=5 Breakout on 4h</strong> or <strong>F8 Pure Algos</strong>.",
      ctaLabel: "SWITCH TO SFC 3 BASE",
    },
    breakout: {
      title: "N-BAR BRK — Flexible N-Candle Range Breakout",
      subtitle: "Consolidation box breakout engine tracking the highest high and lowest low of the prior N consecutive candles (default N=3 or N=5), with a built-in same-direction formation filter.",
      badges: [
        { cls: "info", text: "TYPE: Range Breakout" },
        { cls: "ok", text: "OPTIMAL: N=5 on 4h (+159.8%, PF 1.41)" },
        { cls: "warn", text: "AVOID: 5m / 15m (Fee Drag)" },
      ],
      longRules: [
        "Box formed by prior N closed candles: Range High = max(H), Range Low = min(L).",
        "<strong>Direction Filter:</strong> Blocked if ALL N formation bars closed bullish (close > open) — requires at least one pullback/doji bar.",
        "<strong>Entry:</strong> Candle N+1 breaks above Range High (or opens above).",
        "<strong>Stop Loss:</strong> Range Low (opposite box edge + optional buffer %).",
        "<strong>Targets:</strong> T1 / T2 computed strictly from Risk × R:R.",
      ],
      shortRules: [
        "Exact reverse of Long rules on the same N-bar box.",
        "<strong>Direction Filter:</strong> Blocked if ALL N formation bars closed bearish (close < open).",
        "<strong>Entry:</strong> Candle N+1 breaks below Range Low (or opens below).",
        "<strong>Stop Loss:</strong> Range High (opposite box edge + optional buffer %).",
        "<strong>Targets:</strong> T1 / T2 computed strictly from Risk × R:R.",
      ],
      params: [
        ["Candles (N)", "3 (use 5 for 4h)", "Lookback box length (2–50). N=5 filters intrabar noise."],
        ["R:R T1 / T2", "2.0 / 3.0", "Target multiples from Entry-to-box-edge risk."],
        ["SL Buffer %", "0.0%", "Optional cushion beyond opposite box edge."],
        ["Max Hold Bars", "48", "Timeout window after breakout candle."],
      ],
      calloutCls: "warn",
      callout: "<strong>Backtest Reality (Net of 0.138% RT):</strong> On <strong>5m/15m</strong>, taker fees flip breakouts negative (BRK3 15m −50.8%, BRK5 15m −31.0%). Only <strong>N=5 on 4h</strong> survives cleanly across all 3 assets: <strong>BTC +54.5% (PF 1.50)</strong>, <strong>ETH +40.9% (PF 1.32)</strong>, <strong>SOL +64.4% (PF 1.43)</strong> — avg SL 4.07%, so fees are just 3.4% of 1R.",
      ctaLabel: "SWITCH TO N-BAR BRK",
    },
    fno: {
      title: "F4 FnO — Options Spread, Single-Leg & Perpetual Ladder Engine",
      subtitle: "Strategy-level execution manager for 2-leg Straddles/Strangles, 1-leg Call/Put options, and Perpetual Futures — with ladder tranches (Avail/N → Avail/1), combined-spread TP/SL/TSL, Daily Max SLs, Cross-Lock, and P0 Risk Guards.",
      badges: [
        { cls: "ok", text: "2–7DTE WEEKLY: +$6.34 (PF 1.67)" },
        { cls: "danger", text: "0DTE/1DTE: −$38.96 (AVOID)" },
        { cls: "warn", text: "CHECK FEE BREAKEVEN ROE%" },
      ],
      longRules: [
        "<strong>Tranche Allocation:</strong> T1 = Avail/N → T2 = Avail/(N−1) → final = Avail/1 (falls back to total avail if Avail/k &lt; 1 lot).",
        "<strong>TP Active Anytime:</strong> Books combined profit immediately even on Tranche 1.",
        "<strong>SL Lock + Emergency Kill-Switch:</strong> Regular SL unlocks once all tranches fill (or funds exhaust / 0DTE cutoff hit). <strong>EMERG SL %</strong> stays active even while incomplete.",
        "<strong>Trailing Profit SL (TSL):</strong> Phase 1 trails regular SL up from +0% toward Start+%. Phase 2 locks profit ≥ 0% (net of fees when FEE-ADJ is ON).",
      ],
      shortRules: [
        "<strong>P0 Risk Guards (Global):</strong> <em>FEE-ADJ PnL/TSL</em> deducts RT taker+18% GST from live PnL &amp; TSL floor; <em>SHORT MARGIN ROE</em> uses posted margin instead of raw premium.",
        "<strong>0DTE Cutoff (120m):</strong> Blocks new T1, laddering into gamma spikes, and auto re-entry within 2 hours of expiry.",
        "<strong>Cross-Strategy Lock:</strong> Prevents F4 FnO Futures from colliding with F3 ALGO or existing open positions on the same symbol.",
        "<strong>BTC Session Guard:</strong> Tracks SLs across 5:30 PM–5:30 PM IST (only net-loss exits count) and can auto-resume fresh at 5:31 PM IST.",
      ],
      params: [
        ["Fee Breakeven ROE", "0.118% × Lev", "50x = 5.9% · 100x = 11.8% · 150x = 17.7% · 200x = 23.6%."],
        ["EMERG SL %", "60% (0 = Off)", "Hard max-loss stop active even before all tranches fill (no auto-reenter)."],
        ["0DTE CUT (m)", "120 min", "Prevents entering or laddering in extreme final-2h expiry gamma."],
        ["TSL Drop %", "&gt; Fee Breakeven", "Never set drop % below fee breakeven ROE (live amber warning alerts you)."],
        ["Auto Re-Enter", "ON / OFF", "Rolls into fresh contracts at prevailing spot on TP/SL/TSL (never Manual Force Exit)."],
      ],
      calloutCls: "danger",
      callout: "<strong>Live Forensic Audit Lessons (740 fills):</strong> <strong>98.5% taker market orders</strong> burned <strong>$69.97 (59.8% of capital)</strong>. At 150x, a 9% ROE drop is only a <strong>0.06% spot move</strong> (&lt; 0.118% RT fee!) — flipping 14/20 gross TSL wins negative. Restrict short options to <strong>2–7DTE Weekly</strong>, keep futures leverage ≤20x, and always obey the live fee-breakeven warning.",
      ctaLabel: "OPEN F4 FnO STRATEGY",
    },
    pure_algos: {
      title: "F8 PURE ALGOS — Simple Guide (Plain English)",
      subtitle: "3 ready-made auto-pilot bots built from 1 full year (52 weeks) of real Bitcoin option history. Unlike F4 FnO (where you build custom rules), these bots follow fixed, tested rules automatically.",
      badges: [
        { cls: "ok", text: "3 TESTED WEEKLY BOTS" },
        { cls: "ok", text: "STARTS IN PRACTICE (PAPER) MODE" },
        { cls: "warn", text: "SEPARATE FROM F4 FnO" },
      ],
      longRules: [
        "<strong>Bot #1 — Rent Collector (Weekly Short Strangle ±3%):</strong> When option prices are expensive, it bets Bitcoin stays calm inside ±3% for the week. If calm, it books +60% profit; if Bitcoin jumps too far, it cuts loss at -100%. Uses 25% of your wallet.",
        "<strong>Bot #2 — Crash Insurance (Weekly Trend Long Put):</strong> Stays asleep until Bitcoin's 1-hour trend turns clearly DOWN. Then it spends just 3% of your wallet on a Put option that makes money if Bitcoin falls further. Can never be liquidated — max loss is that 3%.",
        "<strong>Bot #3 — Big-Move Ticket (Weekly Long Strangle ±5%):</strong> Once a week, spends 3% of your wallet on cheap outer Up (+5%) and Down (-5%) options. If Bitcoin makes a huge move either way, it books +150% profit; if quiet, max loss is capped at that 3%.",
      ],
      shortRules: [
        "<strong>Yes, all 3 can run together safely:</strong> Each bot checks its own condition independently and enters as soon as its trigger turns green. Because they trade different prices (±3%, ATM, ±5%), they never fight each other — and Bots #2 &amp; #3 naturally cushion Bot #1 during sudden crashes or spikes.",
        "<strong>Max Wallet Used (~31% total):</strong> Even if all 3 enter at once, they allocate roughly 25% + 3% + 3% (~31%), leaving ~69% cash buffer in your wallet.",
        "<strong>Minimum Balance Rule (1 Whole Lot):</strong> Delta requires at least 1 full lot (0.001 BTC). If a bot's slice (e.g. 3% or 25%) is smaller than 1 lot's cost, it shows 'Est 0L' and safely skips instead of failing.",
        "<strong>4 Built-In Safety Nets:</strong> Starts in PAPER practice mode ($100k virtual); asks confirmation before LIVE; takes at most 1 trade per week per bot; auto-exits 2 hours before Friday 5:30 PM IST expiry (E-2h).",
      ],
      params: [
        ["Bot #1 Min Wallet (1 lot)", "~$45 (10x) / ~$85 (5x)", "25% sleeve needs ~$11.15/lot @ 10x or ~$21.06/lot @ 5x."],
        ["Bot #2 Min Wallet (1 lot)", "~$23 (5%) / ~$38 (3%)", "1 lot costs ~$1.14; small debit risk, zero liquidation risk."],
        ["Bot #3 Min Wallet (1 lot)", "~$15 (5%) / ~$25 (3%)", "1 lot costs ~$0.76; small debit risk, zero liquidation risk."],
        ["Trade Frequency", "Max 1× / Week / Bot", "No repeat churn on the same Friday expiry unless you click RESET."],
        ["Expiry Safety Exit", "Friday 3:30 PM IST", "Auto-closes 2 hours before 5:30 PM IST settlement (E-2h) to avoid expiry chaos."],
      ],
      calloutCls: "ok",
      callout: "<strong>Beginner Tip:</strong> Keep all 3 bots in <strong>PAPER</strong> mode first to watch them enter, manage profit/loss, and exit automatically with zero risk. Once comfortable and your live wallet covers 1+ lot for the bot(s) you want, switch only those bots to <strong>LIVE</strong>.",
      ctaLabel: "OPEN F8 PURE ALGOS",
    },
  };

  function openStrategyNotesModal(tabKey) {
    const valid = STRATEGY_PRODUCT_NOTES[tabKey] ? tabKey : (state.activeView === "pure_algos" ? "pure_algos" : (state.activeView === "options" ? "fno" : state.model || "sfc3"));
    renderStrategyNotesTab(valid);
    openModal("modalStrategyNotes");
  }

  function renderStrategyNotesTab(tabKey) {
    const key = STRATEGY_PRODUCT_NOTES[tabKey] ? tabKey : "sfc3";
    currentStrategyNoteTab = key;
    const note = STRATEGY_PRODUCT_NOTES[key];

    document.querySelectorAll("[data-note-tab]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.noteTab === key);
    });

    const body = document.getElementById("stratNotesBody");
    if (body) {
      const badgesHtml = note.badges
        .map((b) => `<span class="sn-badge ${b.cls}">${b.text}</span>`)
        .join("");
      const longHtml = note.longRules.map((r) => `<li>${r}</li>`).join("");
      const shortHtml = note.shortRules.map((r) => `<li>${r}</li>`).join("");
      const paramsHtml = note.params
        .map(([k, d, desc]) => `<tr><td><strong>${k}</strong></td><td class="amber">${d}</td><td>${desc}</td></tr>`)
        .join("");
      const col1Title = key === "pure_algos"
        ? "HOW EACH BOT WORKS (SIMPLE ANALOGY)"
        : (key === "fno" ? "EXECUTION &amp; LADDER MECHANICS" : "LONG (BUY) RULES");
      const col2Title = key === "pure_algos"
        ? "DO THEY OVERLAP? BALANCE &amp; SAFETY"
        : (key === "fno" ? "P0 SAFETY &amp; SESSION GUARDS" : "SHORT (SELL) RULES");

      body.innerHTML = `
        <div class="sn-hero">
          <div class="sn-title">${note.title}</div>
          <div class="sn-subtitle">${note.subtitle}</div>
          <div class="sn-badges">${badgesHtml}</div>
        </div>
        <div class="sn-grid-2">
          <div class="sn-card">
            <h5>${col1Title}</h5>
            <ul class="sn-rule-list">${longHtml}</ul>
          </div>
          <div class="sn-card">
            <h5>${col2Title}</h5>
            <ul class="sn-rule-list">${shortHtml}</ul>
          </div>
        </div>
        <div class="sn-card">
          <h5>KEY PARAMETERS &amp; DEFAULTS</h5>
          <table class="sn-param-table">
            <thead>
              <tr><th>Parameter</th><th>Default / Rule</th><th>Purpose &amp; Notes</th></tr>
            </thead>
            <tbody>${paramsHtml}</tbody>
          </table>
        </div>
        <div class="sn-callout ${note.calloutCls}">${note.callout}</div>
      `;
    }

    const cta = document.getElementById("btnNotesActivateModel");
    if (cta) {
      const alreadyActive = (key === "fno" && state.activeView === "options")
        || (key === "pure_algos" && state.activeView === "pure_algos")
        || (key !== "fno" && key !== "pure_algos" && state.activeView === "futures" && state.model === key);
      cta.classList.toggle("hidden", alreadyActive);
      cta.textContent = note.ctaLabel;
    }
  }

  function openModal(id) {
    document.getElementById(id).classList.remove("hidden");
  }
  function closeModal(id) {
    document.getElementById(id).classList.add("hidden");
  }
  function showChartBanner(txt) {
    const el = document.getElementById("chartBanner");
    el.textContent = txt;
    el.classList.remove("hidden");
  }
  function hideChartBanner() {
    document.getElementById("chartBanner").classList.add("hidden");
  }

  function fmtPx(v) {
    return window.formatPrice(v);
  }
  function cleanPriceInput(v) {
    if (v === null || v === undefined || !isFinite(v)) return "";
    return Number(v.toFixed(v >= 100 ? 2 : v >= 1 ? 4 : 6));
  }
  function fmtCompact(n) {
    if (n === null || n === undefined || !isFinite(n)) return "--";
    const abs = Math.abs(n);
    if (abs >= 1e9) return (n / 1e9).toFixed(2) + "B";
    if (abs >= 1e6) return (n / 1e6).toFixed(2) + "M";
    if (abs >= 1e3) return (n / 1e3).toFixed(2) + "K";
    return Number(n).toFixed(1);
  }
  function numOr(v, fallback) {
    const n = Number(v);
    return isFinite(n) && v !== null && v !== "" ? n : fallback;
  }

  // =========================================================================
  // FULL-SCREEN WORKSPACE VIEW SWITCHER (FUTURES | F4 FnO | F8 PURE ALGOS | F9 CHAIN)
  // =========================================================================
  function setActiveView(view, persist = true) {
    const next = (view === "options" || view === "pure_algos" || view === "chain") ? view : "futures";
    state.activeView = next;
    if (persist) {
      localStorage.setItem("delta_active_view", next);
    }

    const futEl = document.getElementById("futuresView");
    const optEl = document.getElementById("optionsView");
    const paEl = document.getElementById("pureAlgosView");
    const ocEl = document.getElementById("chainView");
    if (futEl) futEl.classList.toggle("hidden", next !== "futures");
    if (optEl) optEl.classList.toggle("hidden", next !== "options");
    if (paEl) paEl.classList.toggle("hidden", next !== "pure_algos");
    if (ocEl) ocEl.classList.toggle("hidden", next !== "chain");
    document.body.classList.toggle("options-view-active", next === "options");
    document.body.classList.toggle("pure-algos-view-active", next === "pure_algos");
    document.body.classList.toggle("chain-view-active", next === "chain");

    document.getElementById("btnViewFutures")?.classList.toggle("active", next === "futures");
    document.getElementById("btnViewOptions")?.classList.toggle("active", next === "options");
    document.getElementById("btnViewPureAlgos")?.classList.toggle("active", next === "pure_algos");
    document.getElementById("btnViewChain")?.classList.toggle("active", next === "chain");

    if (next === "options") {
      stopPureAlgosPoller();
      stopChainPoller();
      activateOptionsView();
    } else if (next === "pure_algos") {
      stopChainPoller();
      activatePureAlgosView();
    } else if (next === "chain") {
      stopPureAlgosPoller();
      activateChainView();
    } else {
      stopPureAlgosPoller();
      stopChainPoller();
      // Ensure all visible HTML5 charts re-measure cleanly after unhiding Futures view
      requestAnimationFrame(() => {
        for (let i = 0; i < state.layoutCount; i++) {
          state.panes[i]?.chart?.resize?.();
        }
      });
    }
  }

  function setExecModeFromAnywhere(mode) {
    const target = mode === "live" ? "live" : "paper";
    const btn = document.querySelector(`.em-btn[data-mode="${target}"]`);
    if (btn) {
      btn.click();
    } else {
      state.execMode = target;
      syncOptionsModePill();
      loadOptionsChain(false);
    }
  }

  // =========================================================================
  // F4 // 2-LEG OPTIONS STRADDLE & STRANGLE COMBINED SPREAD STRATEGY
  // =========================================================================
  function syncOptionsModePill() {
    const pill = document.getElementById("optExecModePill");
    const activeCfgMode = state.opt.statusSnap?.running ? state.opt.statusSnap?.config?.mode : null;
    const effMode = activeCfgMode || state.execMode;
    if (pill) {
      pill.textContent = effMode === "live" ? "LIVE INDIA PROD" : "PAPER SIM";
      pill.className = effMode === "live" ? "red" : "cyan";
    }
    document.querySelectorAll(".opt-em-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.optMode === effMode);
      b.disabled = !!activeCfgMode;
      b.title = activeCfgMode ? "Stop or Force Exit running strategy before switching PAPER/LIVE" : "";
    });
  }

  async function activateOptionsView() {
    syncOptionsModePill();
    renderOptionsAutoRefreshBtn();
    renderOptionsAutoReenterBtn();
    await pollOptionsStrategyStatus(true);
    const cfg = state.opt.statusSnap?.config;
    if (cfg && (state.opt.statusSnap?.running || state.opt.statusSnap?.status === "PAUSED_SESSION_SL" || state.opt.statusSnap?.status === "PAUSED_NEXT_SESSION" || (state.opt.statusSnap?.metrics?.total_lots || 0) > 0)) {
      state.opt.underlying = cfg.reenter_underlying || cfg.underlying || "BTC";
      state.opt.strategyType = cfg.reenter_strategy_type || cfg.strategy_type || "straddle";
      state.opt.side = cfg.reenter_side || cfg.side || "buy";
      state.opt.expiryBucket = cfg.reenter_expiry_bucket || cfg.expiry_bucket || "0dte";
      state.opt.settlementTime = (cfg.reenter_expiry_bucket || cfg.reenter_underlying) ? "" : (cfg.settlement_time || "");
      state.opt.otmPct = Number(cfg.reenter_otm_pct !== null && cfg.reenter_otm_pct !== undefined && Number(cfg.reenter_otm_pct) >= 0 ? cfg.reenter_otm_pct : (cfg.otm_pct || 0));
      const up = state.opt.statusSnap?.upcoming_rules || cfg;
      if (cfg.auto_reenter !== undefined) state.opt.autoReenter = !!cfg.auto_reenter;
      if (up.price_source) state.opt.priceSource = up.price_source === "ltp" ? "ltp" : "bid_ask";
      if ((state.opt.side === "sell" || optIsFuture(state.opt.strategyType)) && Number(cfg.leverage) >= 1) {
        state.opt.leverage = Math.max(1, Math.min(200, Math.round(Number(cfg.leverage))));
      }
      hydrateGlobalSessionControls(state.opt.statusSnap);
      hydrateOptionsRuleInputsFromConfig(up);
      syncOptionsSelectorPills();
      syncOptionsLeverageControl();
      renderOptionsAutoReenterBtn();
      renderOptionsPriceSourceBtns();
    }
    state.opt.manualStrikePinned = false;
    state.opt.autoRefreshSec = 15;
    renderOptionsAutoRefreshBtn();
    await loadOptionsChain(true, true);
  }

  function renderOptionsAutoRefreshBtn() {
    const btn = document.getElementById("btnOptToggleAutoRefresh");
    if (!btn) return;
    const on = !!state.opt.autoRefreshEnabled;
    btn.classList.toggle("active", on);
    btn.textContent = on ? `⟳ AUTO 15s: ON (${state.opt.autoRefreshSec}s)` : "⏸ AUTO 15s: OFF";
  }

  function renderOptionsAutoReenterBtn() {
    const btn = document.getElementById("btnOptAutoReenter");
    if (!btn) return;
    const on = !!state.opt.autoReenter;
    btn.classList.toggle("active", on);
    btn.textContent = on ? "↻ AUTO RE-ENTER: ON" : "⏸ AUTO RE-ENTER: OFF";
  }

  function renderOptionsSessionAutoResumeBtn() {
    const btn = document.getElementById("btnOptSessionAutoResume");
    if (!btn) return;
    const on = !!state.opt.autoResumeNextSession;
    btn.classList.toggle("active", on);
    btn.textContent = on ? "⏰ 5:31 PM: ON" : "⏸ 5:31 PM: OFF";
  }

  function renderOptionsPriceSourceBtns() {
    document.querySelectorAll("[data-opt-px]").forEach((b) => {
      b.classList.toggle("active", b.dataset.optPx === state.opt.priceSource);
    });
  }

  function hydrateGlobalSessionControls(snap) {
    if (!snap) return;
    const sess = snap.session || {};
    const cfg = snap.config || {};
    const maxEl = document.getElementById("optMaxSessionSls");
    const maxVal = sess.max_sls ?? cfg.max_session_sls;
    if (maxEl && document.activeElement !== maxEl && maxVal !== undefined && maxVal !== null) {
      maxEl.value = String(maxVal);
    }
    const autoResVal = sess.auto_resume_next_session ?? cfg.auto_resume_next_session;
    if (autoResVal !== undefined && autoResVal !== null) {
      state.opt.autoResumeNextSession = !!autoResVal;
      renderOptionsSessionAutoResumeBtn();
    }
    const feeChk = document.getElementById("optFeeAdjustPnl");
    if (feeChk && cfg.fee_adjust_pnl !== undefined && cfg.fee_adjust_pnl !== null) {
      feeChk.checked = !!cfg.fee_adjust_pnl;
      const badge = document.getElementById("optFeeGuardBadge");
      if (badge) {
        badge.textContent = feeChk.checked ? "FEE-ADJ ON" : "GROSS ONLY";
        badge.className = `opt-rule-badge ${feeChk.checked ? "ok" : "locked"}`;
      }
    }
    const smChk = document.getElementById("optShortOptMarginRoe");
    if (smChk && cfg.short_option_margin_roe !== undefined && cfg.short_option_margin_roe !== null) {
      smChk.checked = !!cfg.short_option_margin_roe;
    }
    const eslEl = document.getElementById("optEmergencySlPct");
    if (eslEl && document.activeElement !== eslEl && cfg.emergency_sl_pct !== undefined && cfg.emergency_sl_pct !== null) {
      eslEl.value = String(cfg.emergency_sl_pct);
    }
    const ecEl = document.getElementById("optExpiryCutoffMins");
    if (ecEl && document.activeElement !== ecEl && cfg.expiry_cutoff_mins !== undefined && cfg.expiry_cutoff_mins !== null) {
      ecEl.value = String(cfg.expiry_cutoff_mins);
    }
    const schedChk = document.getElementById("optScheduleEnabled");
    if (schedChk && document.activeElement !== schedChk && cfg.schedule_enabled !== undefined && cfg.schedule_enabled !== null) {
      schedChk.checked = !!cfg.schedule_enabled;
    }
    if (cfg.schedule_start_time) {
      apply12hTimeToSelects("optSchedStart", cfg.schedule_start_time);
    }
    if (cfg.schedule_stop_time) {
      apply12hTimeToSelects("optSchedStop", cfg.schedule_stop_time);
    }
    const schedExitChk = document.getElementById("optScheduleExitOnStop");
    if (schedExitChk && document.activeElement !== schedExitChk && cfg.schedule_exit_on_stop !== undefined && cfg.schedule_exit_on_stop !== null) {
      schedExitChk.checked = !!cfg.schedule_exit_on_stop;
    }
    const schedDaysEl = document.getElementById("optScheduleDays");
    if (schedDaysEl && document.activeElement !== schedDaysEl && cfg.schedule_days) {
      schedDaysEl.value = ["all", "weekdays", "weekends"].includes(cfg.schedule_days) ? cfg.schedule_days : "all";
    }
    if (cfg.dual_schedule_enabled !== undefined) {
      state.opt.dualScheduleEnabled = !!cfg.dual_schedule_enabled;
    }
    if (Array.isArray(cfg.dual_sessions) && cfg.dual_sessions.length >= 2) {
      state.opt.dualSessions = cfg.dual_sessions.map((s) => ({ ...s }));
    }
    renderOptionsScheduleUI(snap);
  }

  function populateScheduleMinuteSelects() {
    ["optSchedStartMin", "optSchedStopMin"].forEach((id) => {
      const sel = document.getElementById(id);
      if (!sel || sel.options.length === 60) return;
      const frag = document.createDocumentFragment();
      for (let m = 0; m < 60; m++) {
        const opt = document.createElement("option");
        const val = String(m).padStart(2, "0");
        opt.value = val;
        opt.textContent = val;
        if (m === 30) opt.selected = true;
        frag.appendChild(opt);
      }
      sel.appendChild(frag);
    });
  }

  function apply12hTimeToSelects(prefix, timeStr) {
    const hrEl = document.getElementById(`${prefix}Hr`);
    const minEl = document.getElementById(`${prefix}Min`);
    const apEl = document.getElementById(`${prefix}AmPm`);
    if (!hrEl || !minEl || !apEl) return;
    const ae = document.activeElement;
    if (ae === hrEl || ae === minEl || ae === apEl) return;
    const m = String(timeStr || "").trim().match(/^(\d{1,2})\s*:\s*(\d{2})\s*(AM|PM)$/i);
    if (!m) return;
    const hr = Math.max(1, Math.min(12, Number(m[1])));
    const mn = Math.max(0, Math.min(59, Number(m[2])));
    const ap = m[3].toUpperCase();
    hrEl.value = String(hr).padStart(2, "0");
    minEl.value = String(mn).padStart(2, "0");
    apEl.value = ap;
  }

  function readOptionsScheduleFromUI() {
    const enabled = !!document.getElementById("optScheduleEnabled")?.checked;
    const exitOnStop = document.getElementById("optScheduleExitOnStop")
      ? !!document.getElementById("optScheduleExitOnStop").checked
      : true;
    const sh = document.getElementById("optSchedStartHr")?.value || "12";
    const sm = document.getElementById("optSchedStartMin")?.value || "30";
    const sap = document.getElementById("optSchedStartAmPm")?.value || "AM";
    const eh = document.getElementById("optSchedStopHr")?.value || "01";
    const em = document.getElementById("optSchedStopMin")?.value || "30";
    const eap = document.getElementById("optSchedStopAmPm")?.value || "PM";
    const daysEl = document.getElementById("optScheduleDays")?.value || "all";
    const days = ["all", "weekdays", "weekends"].includes(daysEl) ? daysEl : "all";
    return {
      schedule_enabled: enabled,
      schedule_start_time: `${String(sh).padStart(2, "0")}:${String(sm).padStart(2, "0")} ${sap.toUpperCase()}`,
      schedule_stop_time: `${String(eh).padStart(2, "0")}:${String(em).padStart(2, "0")} ${eap.toUpperCase()}`,
      schedule_days: days,
      schedule_exit_on_stop: exitOnStop,
    };
  }

  function parse12hToMinsClient(str, fallbackMins) {
    const m = String(str || "").trim().match(/^(\d{1,2})\s*:\s*(\d{2})\s*(AM|PM)$/i);
    if (!m) return fallbackMins;
    const hr = Number(m[1]);
    const mn = Number(m[2]);
    const ap = m[3].toUpperCase();
    if (hr < 1 || hr > 12 || mn < 0 || mn > 59) return fallbackMins;
    const h24 = ap === "AM" ? (hr === 12 ? 0 : hr) : (hr === 12 ? 12 : hr + 12);
    return h24 * 60 + mn;
  }

  function evalClientScheduleWindowIST(enabled, startStr, stopStr, daysFilter = "all") {
    const nowUtcMs = Date.now();
    const istDate = new Date(nowUtcMs + 5.5 * 3600 * 1000);
    const curH24 = istDate.getUTCHours();
    const curM = istDate.getUTCMinutes();
    const curMins = curH24 * 60 + curM;
    const curAp = curH24 < 12 ? "AM" : "PM";
    const curH12 = curH24 % 12 === 0 ? 12 : curH24 % 12;
    const nowIst12h = `${String(curH12).padStart(2, "0")}:${String(curM).padStart(2, "0")} ${curAp} IST`;

    const df = ["all", "weekdays", "weekends"].includes(daysFilter) ? daysFilter : "all";
    const sMins = parse12hToMinsClient(startStr, 30);
    const eMins = parse12hToMinsClient(stopStr, 810);
    let isOvernight = false;
    let durationMins = 1440;
    let timeInWindow = true;
    if (sMins === eMins) {
      isOvernight = false;
      durationMins = 1440;
      timeInWindow = true;
    } else if (sMins < eMins) {
      isOvernight = false;
      durationMins = eMins - sMins;
      timeInWindow = curMins >= sMins && curMins < eMins;
    } else {
      isOvernight = true;
      durationMins = (1440 - sMins) + eMins;
      timeInWindow = curMins >= sMins || curMins < eMins;
    }
    // JS getUTCDay(): 0=Sun..6=Sat -> map to Python weekday 0=Mon..6=Sun
    let jsDay = istDate.getUTCDay();
    if (isOvernight && curMins < eMins) {
      jsDay = (jsDay + 6) % 7;
    }
    const pyWd = (jsDay + 6) % 7;
    const dayAllowed = df === "all" ? true : df === "weekdays" ? pyWd < 5 : pyWd >= 5;
    const inWindowRaw = timeInWindow && dayAllowed;
    return {
      enabled: !!enabled,
      start_time: startStr,
      stop_time: stopStr,
      days: df,
      day_allowed: dayAllowed,
      now_ist_12h: nowIst12h,
      in_window: !enabled || inWindowRaw,
      in_window_raw: inWindowRaw,
      is_overnight: isOvernight,
      duration_mins: durationMins,
    };
  }

  const DEFAULT_DUAL_SESSIONS = [
    {
      id: "long_us", name: "LONG US BREAKOUT", enabled: true,
      start_time: "06:00 PM", stop_time: "10:00 PM", days: "weekdays", exit_on_stop: true,
      strategy_type: "strangle", side: "buy", expiry_bucket: "1dte", otm_pct: 3, wing_pct: 2, ratio_mult: 2,
      leverage: 1, max_tranches: 1, ladder_step_pct: 10, tp_mode: "pct", tp_value: 200, sl_mode: "pct", sl_value: 40,
      tsl_enabled: true, tsl_activate_pct: 45, tsl_trail_pct: 18, short_option_margin_roe: true, auto_reenter: false,
    },
    {
      id: "short_asia", name: "SHORT OVERNIGHT THETA", enabled: true,
      start_time: "11:00 PM", stop_time: "12:30 PM", days: "all", exit_on_stop: true,
      strategy_type: "strangle", side: "sell", expiry_bucket: "1dte", otm_pct: 3, wing_pct: 2, ratio_mult: 2,
      leverage: 15, max_tranches: 1, ladder_step_pct: 10, tp_mode: "pct", tp_value: 70, sl_mode: "pct", sl_value: 50,
      tsl_enabled: false, tsl_activate_pct: 10, tsl_trail_pct: 5, short_option_margin_roe: false, auto_reenter: false,
    },
  ];

  function getDualSessions() {
    if (Array.isArray(state.opt.dualSessions) && state.opt.dualSessions.length >= 2) {
      return state.opt.dualSessions;
    }
    return DEFAULT_DUAL_SESSIONS.map((s) => ({ ...s }));
  }

  function saveDualSchedLocal() {
    try {
      localStorage.setItem("delta_opt_dual_sched_v1", JSON.stringify({
        dual_schedule_enabled: !!state.opt.dualScheduleEnabled,
        dual_sessions: getDualSessions(),
      }));
    } catch (_) {}
  }

  function fmtDualChipText(prefix, s) {
    const dayTxt = s.days === "weekdays" ? "Mon–Fri" : s.days === "weekends" ? "Sat–Sun" : "All Days";
    const sd = s.side === "sell" ? "SHORT" : "LONG";
    const lev = s.side === "sell" ? ` ${s.leverage}x` : "";
    const otm = s.strategy_type === "strangle" ? ` ±${s.otm_pct}%` : "";
    const tsl = s.tsl_enabled ? ` · TSL ${s.tsl_activate_pct}/${s.tsl_trail_pct}` : "";
    return `${prefix}: ${sd} ${s.start_time.replace(":00 ", " ")}–${s.stop_time.replace(":00 ", " ")} (${dayTxt}) · ${s.expiry_bucket.toUpperCase()}${otm}${lev} · TP${s.tp_value}/SL${s.sl_value}${tsl}`;
  }

  function renderOptionsScheduleUI(snap) {
    const box = document.getElementById("optScheduleBox");
    const badge = document.getElementById("optScheduleBadge");
    const hint = document.getElementById("optScheduleHint");
    const dualBtn = document.getElementById("btnOptDualAutoSwitch");
    const singleRow = document.getElementById("optScheduleControlsRow");
    const dualSum = document.getElementById("optDualSchedSummary");
    const isDual = !!state.opt.dualScheduleEnabled;
    if (dualBtn) {
      dualBtn.classList.toggle("active", isDual);
      dualBtn.textContent = isDual ? "⇄ AUTO-SWITCH: ON" : "⇄ AUTO-SWITCH: OFF";
    }
    if (singleRow) singleRow.classList.toggle("hidden", isDual);
    if (dualSum) dualSum.classList.toggle("hidden", !isDual);

    if (isDual) {
      const ds = getDualSessions();
      const srvDual = snap?.dual_schedule;
      const chipA = document.getElementById("optDualSlotChipA");
      const chipB = document.getElementById("optDualSlotChipB");
      const activeId = srvDual?.active_session_id || srvDual?.active_session?.id || "";
      if (chipA && ds[0]) {
        chipA.textContent = fmtDualChipText("A", ds[0]);
        chipA.title = chipA.textContent;
        chipA.classList.toggle("live-now", activeId === ds[0].id);
      }
      if (chipB && ds[1]) {
        chipB.textContent = fmtDualChipText("B", ds[1]);
        chipB.title = chipB.textContent;
        chipB.classList.toggle("live-now", activeId === ds[1].id);
      }
      if (box) box.classList.add("sched-on");
      if (badge && hint) {
        const nowLabel = srvDual?.now_ist_12h || evalClientScheduleWindowIST(false, "12:30 AM", "01:30 PM", "all").now_ist_12h;
        if (srvDual?.active_session) {
          const a = srvDual.active_session;
          badge.textContent = `ACTIVE: ${a.side === "sell" ? "SHORT" : "LONG"}`;
          badge.className = "opt-rule-badge ok";
          hint.innerHTML = `<span class="green">Running ${a.name} (${a.start_time}–${a.stop_time} IST)</span> · Now ${nowLabel} · Auto-rotates when window closes`;
        } else {
          const nxt = srvDual?.next_session;
          badge.textContent = "DUAL AUTO";
          badge.className = "opt-rule-badge armed";
          hint.innerHTML = nxt
            ? `<span class="cyan">Auto-Switch ON</span> · Now ${nowLabel} · Next: <strong>${nxt.name}</strong> (${nxt.start_time} IST · ${nxt.days.toUpperCase()})`
            : `<span class="cyan">Auto-Switch ON</span> · Now ${nowLabel} · Enable at least one session in ✎ EDIT`;
        }
      }
      return;
    }

    const cur = readOptionsScheduleFromUI();
    const ev = evalClientScheduleWindowIST(cur.schedule_enabled, cur.schedule_start_time, cur.schedule_stop_time, cur.schedule_days);
    const nowLabel = (snap && snap.schedule && snap.schedule.now_ist_12h) || ev.now_ist_12h;
    const dayTag = cur.schedule_days === "weekdays" ? "Mon–Fri" : cur.schedule_days === "weekends" ? "Sat–Sun" : "All Days";
    if (box) box.classList.toggle("sched-on", cur.schedule_enabled);
    if (!badge || !hint) return;
    if (!cur.schedule_enabled) {
      badge.textContent = "OFF";
      badge.className = "opt-rule-badge locked";
      hint.textContent = `OFF · Runs 24/7 — enable for ${cur.schedule_start_time} – ${cur.schedule_stop_time} IST (${dayTag} · Now ${nowLabel})`;
      return;
    }
    const hrs = Math.floor(ev.duration_mins / 60);
    const mins = ev.duration_mins % 60;
    const durTxt = `${hrs}h ${String(mins).padStart(2, "0")}m`;
    const ovTxt = ev.is_overnight ? " · overnight" : "";
    const stopAct = cur.schedule_exit_on_stop ? "Auto-exits at Stop" : "Holds for TP/SL";
    if (ev.in_window_raw) {
      badge.textContent = "IN WINDOW";
      badge.className = "opt-rule-badge ok";
      hint.innerHTML = `<span class="green">Active ${cur.schedule_start_time} – ${cur.schedule_stop_time} IST · ${dayTag} (${durTxt}${ovTxt})</span> · Now ${nowLabel} · ${stopAct}`;
    } else {
      badge.textContent = "OUTSIDE WINDOW";
      badge.className = "opt-rule-badge armed";
      const why = !ev.day_allowed ? `day filtered (${dayTag})` : `outside hours`;
      hint.innerHTML = `<span class="amber">Paused — ${why} (${cur.schedule_start_time} – ${cur.schedule_stop_time} IST · ${dayTag})</span> · Now ${nowLabel}`;
    }
  }

  function hydrateOptionsRuleInputsFromConfig(cfg) {
    if (!cfg) return;
    const setIf = (id, val) => {
      const el = document.getElementById(id);
      if (el && document.activeElement !== el && val !== undefined && val !== null) {
        el.value = String(val);
      }
    };
    setIf("optTpMode", cfg.tp_mode || "pct");
    setIf("optTpValue", cfg.tp_value ?? 20);
    setIf("optSlMode", cfg.sl_mode || "pct");
    setIf("optSlValue", cfg.sl_value ?? 25);
    setIf("optMaxTranches", cfg.max_tranches ?? 3);
    setIf("optLadderStepPct", cfg.ladder_step_pct ?? 10);
    setIf("optTslActivate", cfg.tsl_activate_pct ?? 10);
    setIf("optTslTrail", cfg.tsl_trail_pct ?? 5);
    const tslChk = document.getElementById("optTslEnabled");
    if (tslChk && document.activeElement !== tslChk && cfg.tsl_enabled !== undefined) {
      tslChk.checked = !!cfg.tsl_enabled;
    }
    if (rulesObjEntrySpreadVal(cfg) > 0) {
      setIf("optEntrySpread", rulesObjEntrySpreadVal(cfg));
    } else {
      setIf("optEntrySpread", "");
    }
  }

  function rulesObjEntrySpreadVal(cfg) {
    return Number(cfg?.entry_spread || 0);
  }

  function optHasActiveOpenCycle(snap) {
    const s = snap || state.opt.statusSnap;
    if (!s || !s.config) return false;
    const totalLots = Number(s.metrics?.total_lots || 0);
    const status = s.status || "IDLE";
    return totalLots > 0 && (!!s.running || status === "STOPPED" || status === "EXITING_RETRY");
  }

  async function pushLiveOptionsRules(immediate = false) {
    if (!state.opt.statusSnap?.config) return;
    const status = state.opt.statusSnap?.status || "IDLE";
    if (status === "IDLE" || status.startsWith("EXITED_")) return;

    const sendNow = async () => {
      const tpValRaw = document.getElementById("optTpValue")?.value;
      const slValRaw = document.getElementById("optSlValue")?.value;
      const maxTRaw = document.getElementById("optMaxTranches")?.value;
      const stepRaw = document.getElementById("optLadderStepPct")?.value;
      const entRaw = document.getElementById("optEntrySpread")?.value;
      const payload = {
        scope: "upcoming",
        tp_mode: document.getElementById("optTpMode")?.value || "pct",
        sl_mode: document.getElementById("optSlMode")?.value || "pct",
      };
      if (tpValRaw !== "" && tpValRaw !== undefined && isFinite(Number(tpValRaw))) {
        payload.tp_value = Math.max(0, Number(tpValRaw));
      }
      if (slValRaw !== "" && slValRaw !== undefined && isFinite(Number(slValRaw))) {
        payload.sl_value = Math.max(0, Number(slValRaw));
      }
      if (maxTRaw !== "" && maxTRaw !== undefined && isFinite(Number(maxTRaw)) && Number(maxTRaw) >= 1) {
        payload.max_tranches = Math.max(1, Math.min(10, Math.round(Number(maxTRaw))));
      }
      if (stepRaw !== "" && stepRaw !== undefined && isFinite(Number(stepRaw)) && Number(stepRaw) >= 0.1) {
        payload.ladder_step_pct = Math.max(0.1, Math.min(90, Number(stepRaw)));
      }
      if (entRaw === "" || entRaw === undefined) {
        payload.entry_spread = 0;
      } else if (isFinite(Number(entRaw))) {
        payload.entry_spread = Math.max(0, Number(entRaw));
      }
      const tslChk = document.getElementById("optTslEnabled");
      if (tslChk) payload.tsl_enabled = !!tslChk.checked;
      const tslActRaw = document.getElementById("optTslActivate")?.value;
      if (tslActRaw !== "" && tslActRaw !== undefined && isFinite(Number(tslActRaw))) {
        payload.tsl_activate_pct = Math.max(0, Math.min(500, Number(tslActRaw)));
      }
      const tslTrRaw = document.getElementById("optTslTrail")?.value;
      if (tslTrRaw !== "" && tslTrRaw !== undefined && isFinite(Number(tslTrRaw)) && Number(tslTrRaw) >= 0.5) {
        payload.tsl_trail_pct = Math.max(0.5, Math.min(100, Number(tslTrRaw)));
      }
      try {
        const res = await apiPost("/api/options/strategy/settings", payload);
        if (res && res.success) {
          state.opt.statusSnap = res;
          renderOptionsStrategyStatus(res);
        }
      } catch (_) {}
    };

    if (state.opt.liveSettingsTimer) {
      clearTimeout(state.opt.liveSettingsTimer);
      state.opt.liveSettingsTimer = null;
    }
    if (immediate) {
      await sendNow();
    } else {
      state.opt.liveSettingsTimer = setTimeout(sendNow, 750);
    }
  }

  const MULTI_LEG_TYPES = ["vertical_call", "vertical_put", "iron_condor", "iron_butterfly", "ratio_call", "ratio_put"];

  function optIsMultiLeg(st) {
    return MULTI_LEG_TYPES.includes(st);
  }

  function optIsFuture(st) {
    return st === "future";
  }

  function optHasCall(st) {
    if (optIsMultiLeg(st)) return st !== "vertical_put" && st !== "ratio_put";
    return st === "straddle" || st === "strangle" || st === "call";
  }

  function optHasPut(st) {
    if (optIsMultiLeg(st)) return st !== "vertical_call" && st !== "ratio_call";
    return st === "straddle" || st === "strangle" || st === "put";
  }

  function optIsSingleLeg(st) {
    return st === "call" || st === "put" || st === "future";
  }

  function optLegCount(st) {
    if (st === "iron_condor" || st === "iron_butterfly") return 4;
    if (optIsMultiLeg(st)) return 2;
    return optIsSingleLeg(st) ? 1 : 2;
  }

  function optSelectValueOf(st, side) {
    if (optIsMultiLeg(st)) return st;
    if (st === "future") return side === "sell" ? "short_future" : "long_future";
    if (st === "call") return side === "sell" ? "short_call" : "long_call";
    if (st === "put") return side === "sell" ? "short_put" : "long_put";
    return st === "strangle" ? "strangle" : "straddle";
  }

  function optStrategyDisplayName(st, side) {
    if (st === "vertical_call") return side === "sell" ? "BEAR CALL SPREAD" : "BULL CALL SPREAD";
    if (st === "vertical_put") return side === "sell" ? "BULL PUT SPREAD" : "BEAR PUT SPREAD";
    if (st === "iron_condor") return side === "sell" ? "IRON CONDOR" : "LONG IRON CONDOR";
    if (st === "iron_butterfly") return side === "sell" ? "IRON BUTTERFLY" : "LONG IRON BUTTERFLY";
    if (st === "ratio_call") return side === "sell" ? `CALL RATIO 1×${state.opt.ratioMult || 2}` : `CALL BACKSPREAD 1×${state.opt.ratioMult || 2}`;
    if (st === "ratio_put") return side === "sell" ? `PUT RATIO 1×${state.opt.ratioMult || 2}` : `PUT BACKSPREAD 1×${state.opt.ratioMult || 2}`;
    if (st === "future") return side === "sell" ? "SHORT FUTURE" : "LONG FUTURE";
    if (st === "call") return side === "sell" ? "SHORT CALL" : "LONG CALL";
    if (st === "put") return side === "sell" ? "SHORT PUT" : "LONG PUT";
    return `${side === "sell" ? "SELL" : "BUY"} ${(st || "straddle").toUpperCase()}`;
  }

  function optDirLabel(side, st = null) {
    if (st === "vertical_call") return side === "sell" ? "BEAR CALL" : "BULL CALL";
    if (st === "vertical_put") return side === "sell" ? "BULL PUT" : "BEAR PUT";
    if (st === "iron_condor") return side === "sell" ? "CREDIT CONDOR" : "DEBIT CONDOR";
    if (st === "iron_butterfly") return side === "sell" ? "CREDIT FLY" : "DEBIT FLY";
    if (st === "ratio_call") return side === "sell" ? "CALL RATIO" : "CALL BACKSPRD";
    if (st === "ratio_put") return side === "sell" ? "PUT RATIO" : "PUT BACKSPRD";
    if (st === "future") return side === "sell" ? "SHORT FUT" : "LONG FUT";
    if (st === "call") return side === "sell" ? "SHORT CALL" : "LONG CALL";
    if (st === "put") return side === "sell" ? "SHORT PUT" : "LONG PUT";
    return side === "sell" ? "NET SHORT" : "NET LONG";
  }

  function optDirBadgeHtml(side, st = null) {
    const isShort = side === "sell";
    const lbl = optDirLabel(side, st);
    return `<span class="opt-dir-badge ${isShort ? "short" : "long"}">${lbl}</span>`;
  }

  function syncOptionsLeverageControl() {
    const row1 = document.getElementById("optRow1");
    const levField = document.getElementById("optLevField");
    const numEl = document.getElementById("optLevInput");
    const maxBadge = document.getElementById("optLevMaxBadge");

    const isFut = optIsFuture(state.opt.strategyType);
    const spec = isFut ? (state.opt.chain?.future || state.opt.chain?.contract_spec || {}) : (state.opt.chain?.contract_spec || {});
    const maxLev = Math.max(1, Math.min(200, Math.round(Number(spec.max_leverage || state.opt.maxLeverage || (isFut ? 200 : 100)))));
    state.opt.maxLeverage = maxLev;

    const cur = Math.max(1, Math.min(maxLev, Math.round(Number(state.opt.leverage || spec.default_leverage || Math.min(100, maxLev)))));
    state.opt.leverage = cur;

    const showLev = state.opt.side === "sell" || isFut || optIsMultiLeg(state.opt.strategyType);
    if (row1) row1.classList.toggle("has-lev", showLev);
    if (levField) levField.classList.toggle("hidden", !showLev);
    if (maxBadge) maxBadge.textContent = `MAX ${maxLev}x`;
    if (numEl) {
      numEl.min = "1";
      numEl.max = String(maxLev);
      if (document.activeElement !== numEl) numEl.value = String(cur);
    }
  }

  function applyOptionsLeverageValue(val, pushImmediate = false, notifyCap = false) {
    const isFut = optIsFuture(state.opt.strategyType);
    const maxLev = Math.max(1, state.opt.maxLeverage || 200);
    const raw = Math.round(Number(val) || 1);
    const clamped = Math.max(1, Math.min(maxLev, raw));
    state.opt.leverage = clamped;
    const numEl = document.getElementById("optLevInput");
    if (numEl && (document.activeElement !== numEl || notifyCap)) {
      numEl.value = String(clamped);
    }
    if (notifyCap && raw > maxLev) {
      const expLbl = isFut ? "PERP" : (state.opt.expiryBucket || "").toUpperCase();
      const hint = !isFut && state.opt.underlying === "BTC" && maxLev < 200 ? " (BTC 0 DTE / 1 DTE supports up to 200x)" : "";
      flashChartToast(`Delta India max leverage for ${state.opt.underlying} ${expLbl} is ${maxLev}x${hint}`);
    }
    updateOptionsSpecAndPreview();
    const activeCfg = state.opt.statusSnap?.config;
    const selC = document.getElementById("optCallSelect")?.value || state.opt.callSymbol;
    const selP = document.getElementById("optPutSelect")?.value || state.opt.putSymbol;
    const matchC = isFut || !activeCfg || !optHasCall(activeCfg.strategy_type) || selC === activeCfg.call_symbol;
    const matchP = isFut || !activeCfg || !optHasPut(activeCfg.strategy_type) || selP === activeCfg.put_symbol;
    if (activeCfg && (activeCfg.side === "sell" || isFut) && matchC && matchP) {
      const levToPush = clamped;
      const sendLev = async () => {
        try {
          const res = await apiPost("/api/options/strategy/settings", { leverage: levToPush });
          if (res && res.success) {
            state.opt.statusSnap = res;
            renderOptionsStrategyStatus(res);
          }
        } catch (_) {}
      };
      if (state.opt.levPushTimer) {
        clearTimeout(state.opt.levPushTimer);
        state.opt.levPushTimer = null;
      }
      if (pushImmediate) {
        sendLev();
      } else {
        state.opt.levPushTimer = setTimeout(sendLev, 400);
      }
    }
  }

  function syncOptionsSelectorPills() {
    const st = state.opt.strategyType || "straddle";
    const isFut = optIsFuture(st);
    const isMulti = optIsMultiLeg(st);
    const hasC = optHasCall(st);
    const hasP = optHasPut(st);
    const is1L = optIsSingleLeg(st);

    const uSel = document.getElementById("optUnderlyingSelect");
    if (uSel) uSel.value = state.opt.underlying;
    const tSel = document.getElementById("optTypeSelect");
    if (tSel) tSel.value = optSelectValueOf(st, state.opt.side);
    const bSel = document.getElementById("optExpiryBucketSelect");
    if (bSel && !isFut) bSel.value = state.opt.expiryBucket;
    const oSel = document.getElementById("optOtmSelect");
    if (oSel) {
      if (isFut || st === "iron_butterfly") {
        if (oSel.dataset.presetMode !== "fut") {
          oSel.innerHTML = st === "iron_butterfly" ? '<option value="0">ATM BODY</option>' : '<option value="0">PERP (N/A)</option>';
          oSel.dataset.presetMode = st === "iron_butterfly" ? "fly" : "fut";
        }
        oSel.value = "0";
        oSel.disabled = true;
      } else {
        oSel.disabled = false;
        const modeKey = is1L ? "1l" : isMulti ? "ml" : "2l";
        if (oSel.dataset.presetMode !== modeKey) {
          const opts = is1L
            ? [
                ["-2", "2% ITM"],
                ["-1", "1% ITM"],
                ["0", "ATM (0%)"],
                ["1", "1% OTM"],
                ["2", "2% OTM"],
                ["3", "3% OTM"],
                ["5", "5% OTM"],
                ["custom", "Custom"],
              ]
            : isMulti
            ? [
                ["0", "ATM Anchor"],
                ["1", "±1% OTM"],
                ["2", "±2% OTM"],
                ["3", "±3% OTM"],
                ["5", "±5% OTM"],
                ["custom", "Custom"],
              ]
            : [
                ["0", "ATM (0%)"],
                ["1", "±1% OTM"],
                ["2", "±2% OTM"],
                ["3", "±3% OTM"],
                ["5", "±5% OTM"],
                ["custom", "Custom"],
              ];
          oSel.innerHTML = opts.map(([v, l]) => `<option value="${v}">${l}</option>`).join("");
          oSel.dataset.presetMode = modeKey;
        }
        if (state.opt.manualStrikePinned) {
          oSel.value = "custom";
        } else {
          const key = String(state.opt.otmPct ?? 0);
          const valid = is1L ? ["-2", "-1", "0", "1", "2", "3", "5"] : ["0", "1", "2", "3", "5"];
          oSel.value = valid.includes(key) ? key : "custom";
        }
      }
    }
    const sideLbl = document.getElementById("optSideLabel");
    if (sideLbl) {
      sideLbl.textContent = isFut ? "SIDE (1 FUT)" : isMulti ? (st === "iron_condor" || st === "iron_butterfly" ? "SIDE (4L)" : "SIDE (DEBIT/CRED)") : is1L ? "SIDE (1 LEG)" : "SIDE (2 LEGS)";
    }
    const buyBtn = document.querySelector('[data-opt-side="buy"]');
    const sellBtn = document.querySelector('[data-opt-side="sell"]');
    if (buyBtn && sellBtn) {
      if (isMulti) {
        if (st === "vertical_call") { buyBtn.textContent = "BULL CALL"; sellBtn.textContent = "BEAR CALL"; }
        else if (st === "vertical_put") { buyBtn.textContent = "BEAR PUT"; sellBtn.textContent = "BULL PUT"; }
        else if (st === "ratio_call" || st === "ratio_put") { buyBtn.textContent = "BACKSPREAD"; sellBtn.textContent = "RATIO"; }
        else { buyBtn.textContent = "LONG"; sellBtn.textContent = "SHORT"; }
      } else {
        buyBtn.textContent = "BUY";
        sellBtn.textContent = "SELL";
      }
    }
    document.getElementById("optExpiryRow")?.classList.toggle("hidden", isFut);
    document.getElementById("optMultiParamsRow")?.classList.toggle("hidden", !isMulti);
    document.getElementById("optRatioMultField")?.classList.toggle("hidden", !(st === "ratio_call" || st === "ratio_put"));
    const wpSel = document.getElementById("optWingPctSelect");
    if (wpSel) wpSel.value = String(state.opt.wingPct || 2);
    const rmSel = document.getElementById("optRatioMultSelect");
    if (rmSel) rmSel.value = String(state.opt.ratioMult || 2);

    const legsGrid = document.getElementById("optLegsGrid");
    if (legsGrid) {
      legsGrid.classList.toggle("hidden", isFut || isMulti);
      legsGrid.classList.toggle("single-leg", is1L && !isFut);
    }
    document.getElementById("optMultiLegsGrid")?.classList.toggle("hidden", !isMulti);
    document.getElementById("optCallField")?.classList.toggle("hidden", !hasC || isMulti);
    document.getElementById("optPutField")?.classList.toggle("hidden", !hasP || isMulti);
    document.getElementById("optSpecFutRow")?.classList.toggle("hidden", !isFut);
    document.getElementById("optSpecCallRow")?.classList.toggle("hidden", !hasC || isMulti);
    document.getElementById("optSpecPutRow")?.classList.toggle("hidden", !hasP || isMulti);
    document.getElementById("optSpecMultiLegs")?.classList.toggle("hidden", !isMulti);
    const entLbl = document.getElementById("optEntrySpreadLbl");
    if (entLbl) entLbl.textContent = isFut ? "ENTRY PRICE (0 = IMMEDIATE MKT)" : isMulti ? "NET SPREAD LIMIT (0 = MKT)" : is1L ? "ENTRY PREMIUM (0 = IMMEDIATE MKT)" : "ENTRY SPREAD (0 = IMMEDIATE MKT)";
    const tpPctOpt = document.querySelector('#optTpMode option[value="pct"]');
    const slPctOpt = document.querySelector('#optSlMode option[value="pct"]');
    if (tpPctOpt) tpPctOpt.textContent = isFut || isMulti ? "% of Margin (ROE)" : "% of Combined Cost";
    if (slPctOpt) slPctOpt.textContent = isFut || isMulti ? "% of Margin (ROE)" : "% of Combined Cost";

    document.querySelectorAll("[data-opt-side]").forEach((b) => {
      b.classList.toggle("active", b.dataset.optSide === state.opt.side);
    });
    syncOptionsLeverageControl();
  }

  function bindOptionsStrategyUI() {
    populateScheduleMinuteSelects();
    try {
      const savedSched = JSON.parse(localStorage.getItem("delta_opt_schedule_cfg") || "null");
      if (savedSched && typeof savedSched === "object") {
        const sc = document.getElementById("optScheduleEnabled");
        if (sc && savedSched.schedule_enabled !== undefined) sc.checked = !!savedSched.schedule_enabled;
        if (savedSched.schedule_start_time) apply12hTimeToSelects("optSchedStart", savedSched.schedule_start_time);
        if (savedSched.schedule_stop_time) apply12hTimeToSelects("optSchedStop", savedSched.schedule_stop_time);
        const se = document.getElementById("optScheduleExitOnStop");
        if (se && savedSched.schedule_exit_on_stop !== undefined) se.checked = !!savedSched.schedule_exit_on_stop;
        const sd = document.getElementById("optScheduleDays");
        if (sd && savedSched.schedule_days) sd.value = ["all", "weekdays", "weekends"].includes(savedSched.schedule_days) ? savedSched.schedule_days : "all";
      }
      const savedDual = JSON.parse(localStorage.getItem("delta_opt_dual_sched_v1") || "null");
      if (savedDual && typeof savedDual === "object") {
        state.opt.dualScheduleEnabled = !!savedDual.dual_schedule_enabled;
        if (Array.isArray(savedDual.dual_sessions) && savedDual.dual_sessions.length >= 2) {
          state.opt.dualSessions = savedDual.dual_sessions;
        }
      }
    } catch (_) {}
    renderOptionsScheduleUI(state.opt.statusSnap);

    document.querySelectorAll(".opt-em-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        setExecModeFromAnywhere(btn.dataset.optMode);
      });
    });

    document.getElementById("optUnderlyingSelect")?.addEventListener("change", (e) => {
      state.opt.underlying = e.target.value;
      state.opt.settlementTime = "";
      state.opt.callSymbol = "";
      state.opt.putSymbol = "";
      state.opt.manualStrikePinned = false;
      syncOptionsSelectorPills();
      loadOptionsChain(true, true);
      syncOptionsBuilderToServer();
    });

    async function syncOptionsBuilderToServer() {
      const snap = state.opt.statusSnap;
      const cfg = snap?.config;
      const st = snap?.status || "IDLE";
      if (!cfg || st === "IDLE" || st.startsWith("EXITED_")) return;
      const rawSt = state.opt.strategyType || "straddle";
      const isFut = optIsFuture(rawSt);
      const stType = isFut ? "future" : optIsMultiLeg(rawSt) ? rawSt : optIsSingleLeg(rawSt) ? rawSt : rawSt === "strangle" ? "strangle" : "straddle";
      const otm =
        stType === "straddle" || isFut || stType === "iron_butterfly"
          ? 0
          : stType === "strangle" || stType === "iron_condor"
          ? Math.max(0.5, Number(state.opt.otmPct || 2))
          : Number(state.opt.otmPct || 0);
      const payload = {
        side: state.opt.side === "sell" ? "sell" : "buy",
        strategy_type: stType,
        otm_pct: otm,
        wing_pct: Number(state.opt.wingPct || 2),
        ratio_mult: Number(state.opt.ratioMult || 2),
        expiry_bucket: isFut ? "perp" : (state.opt.expiryBucket || "0dte"),
        underlying: state.opt.underlying || "BTC",
      };
      if ((payload.side === "sell" || isFut || optIsMultiLeg(stType)) && state.opt.leverage >= 1) {
        payload.leverage = Math.max(1, Math.min(state.opt.maxLeverage || 200, Math.round(Number(state.opt.leverage))));
      }
      try {
        const res = await apiPost("/api/options/strategy/settings", payload);
        if (res && res.success) {
          state.opt.statusSnap = res;
          renderOptionsStrategyStatus(res);
          const dispName = optStrategyDisplayName(stType, payload.side);
          const otmNote = isFut
            ? " (PERP)"
            : stType === "strangle"
            ? ` (±${otm}% OTM)`
            : optIsSingleLeg(stType)
            ? otm === 0
              ? " (ATM)"
              : otm > 0
              ? ` (${otm}% OTM)`
              : ` (${Math.abs(otm)}% ITM)`
            : " (ATM)";
          const hasOpen = (snap.metrics?.total_lots || 0) > 0;
          if (hasOpen) {
            flashChartToast(`NEXT AUTO RE-ENTRY QUEUED: ${dispName}${otmNote} · ${payload.underlying} ${payload.expiry_bucket.toUpperCase()} (Current open cycle stays intact)`);
          } else {
            flashChartToast(`SAVED FOR 5:31 PM / NEXT ENTRY: ${dispName}${otmNote} (${payload.underlying} · ${payload.expiry_bucket.toUpperCase()})`);
          }
        }
      } catch (_) {}
    }

    document.getElementById("optTypeSelect")?.addEventListener("change", (e) => {
      const val = e.target.value;
      state.opt.manualStrikePinned = false;
      if (val === "long_future") {
        state.opt.strategyType = "future";
        state.opt.side = "buy";
        state.opt.otmPct = 0;
        syncOptionsSelectorPills();
        updateOptionsSpecAndPreview();
        syncOptionsBuilderToServer();
        return;
      } else if (val === "short_future") {
        state.opt.strategyType = "future";
        state.opt.side = "sell";
        state.opt.otmPct = 0;
        syncOptionsSelectorPills();
        updateOptionsSpecAndPreview();
        syncOptionsBuilderToServer();
        return;
      } else if (optIsMultiLeg(val)) {
        state.opt.strategyType = val;
        if (val === "iron_condor") {
          state.opt.side = "sell";
          state.opt.otmPct = Math.max(1, Number(state.opt.otmPct || 2));
        } else if (val === "iron_butterfly") {
          state.opt.side = "sell";
          state.opt.otmPct = 0;
        } else if (val === "ratio_call" || val === "ratio_put") {
          state.opt.side = "sell";
          if (![0, 1, 2, 3, 5].includes(Number(state.opt.otmPct))) state.opt.otmPct = 0;
        } else {
          // vertical_call defaults to bull (buy); vertical_put defaults to bear (buy)
          state.opt.side = "buy";
          if (![0, 1, 2, 3, 5].includes(Number(state.opt.otmPct))) state.opt.otmPct = 0;
        }
        syncOptionsSelectorPills();
        applyOptionsOtmPreset(Number(state.opt.otmPct || 0));
        syncOptionsBuilderToServer();
        return;
      } else if (val === "long_call") {
        state.opt.strategyType = "call";
        state.opt.side = "buy";
        if (![-2, -1, 0, 1, 2, 3, 5].includes(Number(state.opt.otmPct))) state.opt.otmPct = 0;
      } else if (val === "short_call") {
        state.opt.strategyType = "call";
        state.opt.side = "sell";
        if (![-2, -1, 0, 1, 2, 3, 5].includes(Number(state.opt.otmPct))) state.opt.otmPct = 0;
      } else if (val === "long_put") {
        state.opt.strategyType = "put";
        state.opt.side = "buy";
        if (![-2, -1, 0, 1, 2, 3, 5].includes(Number(state.opt.otmPct))) state.opt.otmPct = 0;
      } else if (val === "short_put") {
        state.opt.strategyType = "put";
        state.opt.side = "sell";
        if (![-2, -1, 0, 1, 2, 3, 5].includes(Number(state.opt.otmPct))) state.opt.otmPct = 0;
      } else if (val === "straddle") {
        state.opt.strategyType = "straddle";
        state.opt.otmPct = 0;
      } else {
        state.opt.strategyType = "strangle";
        state.opt.otmPct = Number(state.opt.otmPct) > 0 ? Number(state.opt.otmPct) : 2;
      }
      syncOptionsSelectorPills();
      applyOptionsOtmPreset(Number(state.opt.otmPct || 0));
      syncOptionsBuilderToServer();
    });

    document.getElementById("optOtmSelect")?.addEventListener("change", (e) => {
      const val = e.target.value;
      if (val === "custom") {
        state.opt.manualStrikePinned = true;
        return;
      }
      const pct = Number(val || 0);
      state.opt.otmPct = pct;
      state.opt.manualStrikePinned = false;
      if (!optIsSingleLeg(state.opt.strategyType)) {
        state.opt.strategyType = pct === 0 ? "straddle" : "strangle";
      }
      syncOptionsSelectorPills();
      applyOptionsOtmPreset(pct);
      syncOptionsBuilderToServer();
    });

    document.querySelectorAll("[data-opt-side]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.opt.side = btn.dataset.optSide;
        state.opt.manualStrikePinned = false;
        syncOptionsSelectorPills();
        if (optIsMultiLeg(state.opt.strategyType)) {
          applyOptionsOtmPreset(Number(state.opt.otmPct || 0));
        } else {
          updateOptionsSpecAndPreview();
        }
        syncOptionsBuilderToServer();
      });
    });

    document.getElementById("optWingPctSelect")?.addEventListener("change", (e) => {
      state.opt.wingPct = Math.max(0.5, Math.min(20, Number(e.target.value || 2)));
      state.opt.manualStrikePinned = false;
      applyOptionsOtmPreset(Number(state.opt.otmPct || 0));
    });

    document.getElementById("optRatioMultSelect")?.addEventListener("change", (e) => {
      state.opt.ratioMult = Math.max(2, Math.min(3, Math.round(Number(e.target.value || 2))));
      state.opt.manualStrikePinned = false;
      applyOptionsOtmPreset(Number(state.opt.otmPct || 0));
    });

    document.getElementById("optLevInput")?.addEventListener("input", (e) => {
      if (e.target.value === "") return;
      applyOptionsLeverageValue(e.target.value, false, false);
    });
    document.getElementById("optLevInput")?.addEventListener("change", (e) => {
      applyOptionsLeverageValue(e.target.value, true, true);
    });

    document.getElementById("optExpiryBucketSelect")?.addEventListener("change", (e) => {
      state.opt.expiryBucket = e.target.value;
      state.opt.settlementTime = "";
      state.opt.callSymbol = "";
      state.opt.putSymbol = "";
      state.opt.manualStrikePinned = false;
      syncOptionsSelectorPills();
      loadOptionsChain(true, true);
      syncOptionsBuilderToServer();
    });

    document.getElementById("optExpirySelect")?.addEventListener("change", (e) => {
      state.opt.settlementTime = e.target.value;
      const exp = (state.opt.chain?.expiries || []).find((x) => x.settlement_time === state.opt.settlementTime);
      if (exp && exp.bucket) {
        state.opt.expiryBucket = exp.bucket;
        syncOptionsSelectorPills();
      }
      state.opt.callSymbol = "";
      state.opt.putSymbol = "";
      state.opt.manualStrikePinned = false;
      loadOptionsChain(true, true);
      syncOptionsBuilderToServer();
    });

    document.getElementById("btnOptToggleAutoRefresh")?.addEventListener("click", () => {
      state.opt.autoRefreshEnabled = !state.opt.autoRefreshEnabled;
      if (state.opt.autoRefreshEnabled) {
        state.opt.autoRefreshSec = 15;
        state.opt.manualStrikePinned = false;
        loadOptionsChain(true, true);
        flashChartToast("OPTIONS AUTO-REFRESH STARTED (15s DYNAMIC LIVE SPOT CALIBRATION)");
      } else {
        flashChartToast("OPTIONS AUTO-REFRESH PAUSED");
      }
      renderOptionsAutoRefreshBtn();
    });

    document.querySelectorAll("[data-opt-px]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextPs = btn.dataset.optPx === "ltp" ? "ltp" : "bid_ask";
        if (nextPs === state.opt.priceSource) return;
        state.opt.priceSource = nextPs;
        renderOptionsPriceSourceBtns();
        updateOptionsSpecAndPreview();
        if (state.opt.statusSnap?.config) {
          const res = await apiPost("/api/options/strategy/settings", { scope: "upcoming", price_source: nextPs });
          if (res && res.success) {
            state.opt.statusSnap = res;
            renderOptionsStrategyStatus(res);
          }
        }
        const scopeNote = optHasActiveOpenCycle() ? " (Upcoming cycle)" : "";
        flashChartToast(`SPREAD PRICING BASIS${scopeNote}: ${nextPs === "ltp" ? "LTP (LAST TRADED)" : "BID/ASK (ASK FOR BUY · BID FOR SELL)"}`);
      });
    });

    document.getElementById("btnOptAutoReenter")?.addEventListener("click", async () => {
      state.opt.autoReenter = !state.opt.autoReenter;
      renderOptionsAutoReenterBtn();
      if (state.opt.statusSnap?.config) {
        const res = await apiPost("/api/options/strategy/settings", { auto_reenter: state.opt.autoReenter });
        if (res && res.success) {
          state.opt.statusSnap = res;
          renderOptionsStrategyStatus(res);
        }
      }
      flashChartToast(`AUTO RE-ENTER AT PREVAILING RATE: ${state.opt.autoReenter ? "ON" : "OFF"}`);
    });

    document.getElementById("btnOptRefreshChain")?.addEventListener("click", () => {
      state.opt.autoRefreshSec = 15;
      state.opt.manualStrikePinned = false;
      renderOptionsAutoRefreshBtn();
      loadOptionsChain(true, true);
    });

    document.getElementById("optCallSelect")?.addEventListener("change", (e) => {
      state.opt.callSymbol = e.target.value;
      state.opt.manualStrikePinned = true;
      syncOptionsSelectorPills();
      if (state.opt.strategyType === "straddle") {
        const row = (state.opt.chain?.strikes || []).find((r) => r.call?.symbol === state.opt.callSymbol);
        if (row && row.put) {
          state.opt.putSymbol = row.put.symbol;
          const pSel = document.getElementById("optPutSelect");
          if (pSel) pSel.value = row.put.symbol;
        }
      }
      updateOptionsSpecAndPreview();
    });

    document.getElementById("optPutSelect")?.addEventListener("change", (e) => {
      state.opt.putSymbol = e.target.value;
      state.opt.manualStrikePinned = true;
      syncOptionsSelectorPills();
      if (state.opt.strategyType === "straddle") {
        const row = (state.opt.chain?.strikes || []).find((r) => r.put?.symbol === state.opt.putSymbol);
        if (row && row.call) {
          state.opt.callSymbol = row.call.symbol;
          const cSel = document.getElementById("optCallSelect");
          if (cSel) cSel.value = row.call.symbol;
        }
      }
      updateOptionsSpecAndPreview();
    });

    document.getElementById("btnOptUseLiveSpread")?.addEventListener("click", () => {
      const legs = getSelectedOptionLegs();
      if (legs.combEntry > 0) {
        const el = document.getElementById("optEntrySpread");
        if (el) el.value = Number(legs.combEntry.toFixed(2));
      }
    });

    ["optMaxTranches", "optLadderStepPct", "optEntrySpread", "optTpMode", "optTpValue", "optSlMode", "optSlValue", "optTslActivate", "optTslTrail"].forEach((id) => {
      document.getElementById(id)?.addEventListener("input", () => {
        updateOptionsSpecAndPreview();
        pushLiveOptionsRules(false);
      });
      document.getElementById(id)?.addEventListener("change", () => {
        updateOptionsSpecAndPreview();
        pushLiveOptionsRules(true);
      });
    });

    document.getElementById("optTslEnabled")?.addEventListener("change", () => {
      updateOptionsTslHint();
      pushLiveOptionsRules(true);
      const on = !!document.getElementById("optTslEnabled")?.checked;
      const actRaw = document.getElementById("optTslActivate")?.value;
      const act = actRaw !== "" && actRaw !== undefined ? Math.max(0, Number(actRaw)) : 10;
      const trRaw = document.getElementById("optTslTrail")?.value;
      const tr = trRaw !== "" && trRaw !== undefined ? Math.max(0.5, Number(trRaw)) : 5;
      const effAct = Math.max(act, tr);
      const minLock = Math.max(0, effAct - tr);
      const scopeTag = optHasActiveOpenCycle() ? " (UPCOMING CYCLE)" : "";
      flashChartToast(
        on
          ? `TRAILING PROFIT SL ON${scopeTag}: Starts at +${effAct}% profit (${minLock <= 0.001 ? "cost-to-cost" : `locks +${minLock}% min`}) · Exits on ${tr}% drop`
          : `TRAILING PROFIT SL OFF${scopeTag}`
      );
    });

    const pushGlobalSessionMaxSls = (immediate = false) => {
      const sendNow = async () => {
        const raw = document.getElementById("optMaxSessionSls")?.value;
        if (raw === "" || raw === undefined || !isFinite(Number(raw))) return;
        const val = Math.max(0, Math.min(20, Math.round(Number(raw))));
        if (state.opt.statusSnap?.config) {
          try {
            const res = await apiPost("/api/options/strategy/settings", { max_session_sls: val });
            if (res && res.success) {
              state.opt.statusSnap = res;
              renderOptionsStrategyStatus(res);
            }
          } catch (_) {}
        }
        if (immediate) {
          flashChartToast(`DAILY MAX SLs (GLOBAL): ${val <= 0 ? "UNLIMITED" : val}`);
        }
      };
      if (state.opt.sessionSlsTimer) {
        clearTimeout(state.opt.sessionSlsTimer);
        state.opt.sessionSlsTimer = null;
      }
      if (immediate) {
        sendNow();
      } else {
        state.opt.sessionSlsTimer = setTimeout(sendNow, 500);
      }
    };
    document.getElementById("optMaxSessionSls")?.addEventListener("input", () => pushGlobalSessionMaxSls(false));
    document.getElementById("optMaxSessionSls")?.addEventListener("change", () => pushGlobalSessionMaxSls(true));

    document.getElementById("btnOptSessionAutoResume")?.addEventListener("click", async () => {
      state.opt.autoResumeNextSession = !state.opt.autoResumeNextSession;
      renderOptionsSessionAutoResumeBtn();
      if (state.opt.statusSnap?.config) {
        const res = await apiPost("/api/options/strategy/settings", {
          auto_resume_next_session: state.opt.autoResumeNextSession,
        });
        if (res && res.success) {
          state.opt.statusSnap = res;
          renderOptionsStrategyStatus(res);
        }
      }
      flashChartToast(`DAILY 5:31 PM IST AUTO-START (GLOBAL): ${state.opt.autoResumeNextSession ? "ON" : "OFF"}`);
    });

    const pushP0SafetyGuards = async () => {
      updateOptionsTslHint();
      const feeAdj = !!document.getElementById("optFeeAdjustPnl")?.checked;
      const shortRoe = !!document.getElementById("optShortOptMarginRoe")?.checked;
      const emergSl = Math.max(0, Math.min(200, Number(document.getElementById("optEmergencySlPct")?.value ?? 60)));
      const expCut = Math.max(15, Math.min(360, Math.round(Number(document.getElementById("optExpiryCutoffMins")?.value ?? 120))));
      const badge = document.getElementById("optFeeGuardBadge");
      if (badge) {
        badge.textContent = feeAdj ? "FEE-ADJ ON" : "GROSS ONLY";
        badge.className = `opt-rule-badge ${feeAdj ? "ok" : "locked"}`;
      }
      if (state.opt.statusSnap?.config) {
        const res = await apiPost("/api/options/strategy/settings", {
          fee_adjust_pnl: feeAdj,
          short_option_margin_roe: shortRoe,
          emergency_sl_pct: emergSl,
          expiry_cutoff_mins: expCut,
        });
        if (res && res.success) {
          state.opt.statusSnap = res;
          renderOptionsStrategyStatus(res);
        }
      }
    };
    ["optFeeAdjustPnl", "optShortOptMarginRoe", "optEmergencySlPct", "optExpiryCutoffMins"].forEach((id) => {
      document.getElementById(id)?.addEventListener("change", () => pushP0SafetyGuards());
    });

    const pushScheduleSettings = async () => {
      const payload = readOptionsScheduleFromUI();
      try {
        localStorage.setItem("delta_opt_schedule_cfg", JSON.stringify(payload));
      } catch (_) {}
      renderOptionsScheduleUI(state.opt.statusSnap);
      if (state.opt.statusSnap?.config) {
        const res = await apiPost("/api/options/strategy/settings", payload);
        if (res && res.success) {
          state.opt.statusSnap = res;
          renderOptionsStrategyStatus(res);
        }
      }
      flashChartToast(
        payload.schedule_enabled
          ? `TRADING WINDOW ON: ${payload.schedule_start_time} – ${payload.schedule_stop_time} IST`
          : "TRADING WINDOW: OFF (24/7)"
      );
    };
    [
      "optScheduleEnabled",
      "optSchedStartHr",
      "optSchedStartMin",
      "optSchedStartAmPm",
      "optSchedStopHr",
      "optSchedStopMin",
      "optSchedStopAmPm",
      "optScheduleDays",
      "optScheduleExitOnStop",
    ].forEach((id) => {
      document.getElementById(id)?.addEventListener("change", () => pushScheduleSettings());
    });

    const applyTimePreset = async (preset) => {
      state.opt.dualScheduleEnabled = false;
      saveDualSchedLocal();
      const isShort = preset === "short";
      state.opt.strategyType = "strangle";
      state.opt.side = isShort ? "sell" : "buy";
      state.opt.otmPct = 3;
      state.opt.expiryBucket = "1dte";
      state.opt.settlementTime = "";
      state.opt.manualStrikePinned = false;
      state.opt.leverage = isShort ? 15 : 1;
      state.opt.autoReenter = false;
      renderOptionsAutoReenterBtn();
      const setV = (id, v) => { const el = document.getElementById(id); if (el) el.value = String(v); };
      setV("optMaxTranches", 1);
      setV("optEntrySpread", "");
      setV("optTpMode", "pct");
      setV("optTpValue", isShort ? 70 : 200);
      setV("optSlMode", "pct");
      setV("optSlValue", isShort ? 50 : 40);
      const tslChk = document.getElementById("optTslEnabled");
      if (tslChk) tslChk.checked = !isShort;
      setV("optTslActivate", 45);
      setV("optTslTrail", 18);
      const smChk = document.getElementById("optShortOptMarginRoe");
      if (smChk && isShort) smChk.checked = false;
      const scChk = document.getElementById("optScheduleEnabled");
      if (scChk) scChk.checked = true;
      apply12hTimeToSelects("optSchedStart", isShort ? "11:00 PM" : "06:00 PM");
      apply12hTimeToSelects("optSchedStop", isShort ? "12:30 PM" : "10:00 PM");
      setV("optScheduleDays", isShort ? "all" : "weekdays");
      const eosChk = document.getElementById("optScheduleExitOnStop");
      if (eosChk) eosChk.checked = true;
      syncOptionsSelectorPills();
      updateOptionsTslHint();
      await loadOptionsChain(true, true);
      await pushScheduleSettings();
      flashChartToast(
        isShort
          ? "PRESET: SHORT 1DTE ±3% STRANGLE · 11:00 PM–12:30 PM IST (ALL DAYS) · 15x · TP 70% / SL 50%"
          : "PRESET: LONG 1DTE ±3% STRANGLE · 06:00 PM–10:00 PM IST (MON–FRI) · TP 200% / SL 40% / TSL +45%/18%"
      );
    };
    document.getElementById("btnOptSchedPresetShort")?.addEventListener("click", () => applyTimePreset("short"));
    document.getElementById("btnOptSchedPresetLong")?.addEventListener("click", () => applyTimePreset("long"));

    const pushDualScheduleSettings = async () => {
      saveDualSchedLocal();
      renderOptionsScheduleUI(state.opt.statusSnap);
      if (state.opt.statusSnap?.config) {
        const res = await apiPost("/api/options/strategy/settings", {
          dual_schedule_enabled: !!state.opt.dualScheduleEnabled,
          schedule_enabled: state.opt.dualScheduleEnabled ? true : !!document.getElementById("optScheduleEnabled")?.checked,
          dual_sessions: getDualSessions(),
        });
        if (res && res.success) {
          state.opt.statusSnap = res;
          renderOptionsStrategyStatus(res);
        }
      }
    };

    document.getElementById("btnOptDualAutoSwitch")?.addEventListener("click", async () => {
      state.opt.dualScheduleEnabled = !state.opt.dualScheduleEnabled;
      if (state.opt.dualScheduleEnabled) {
        const scChk = document.getElementById("optScheduleEnabled");
        if (scChk) scChk.checked = true;
      }
      await pushDualScheduleSettings();
      flashChartToast(
        state.opt.dualScheduleEnabled
          ? "⇄ DUAL AUTO-SWITCH ON: LONG 6PM–10PM (Mon–Fri) ⇄ SHORT 11PM–12:30PM (All Days)"
          : "⇄ DUAL AUTO-SWITCH OFF (Single Window Mode)"
      );
    });

    const openDualSchedModal = () => {
      const grid = document.getElementById("optDualModalGrid");
      if (!grid) return;
      const ds = getDualSessions();
      grid.innerHTML = ds
        .map((s, idx) => {
          const isS = s.side === "sell";
          return `<div class="opt-dual-card ${isS ? "short" : "long"}" data-ds-idx="${idx}">
            <div class="opt-dual-card-hdr">
              <span class="${isS ? "red" : "green"}">SESSION ${idx === 0 ? "A" : "B"} · ${s.name}</span>
              <label style="display:flex;align-items:center;gap:4px;font-size:9.5px;color:#e2e8f0;">
                <input type="checkbox" data-ds-f="enabled"${s.enabled !== false ? " checked" : ""} /> ON
              </label>
            </div>
            <div class="opt-dual-fg">
              <label>START (12H IST)<input type="text" data-ds-f="start_time" value="${s.start_time}" /></label>
              <label>STOP (12H IST)<input type="text" data-ds-f="stop_time" value="${s.stop_time}" /></label>
              <label>DAYS<select data-ds-f="days">
                <option value="all"${s.days === "all" ? " selected" : ""}>ALL DAYS</option>
                <option value="weekdays"${s.days === "weekdays" ? " selected" : ""}>MON–FRI</option>
                <option value="weekends"${s.days === "weekends" ? " selected" : ""}>SAT–SUN</option>
              </select></label>
              <label>EXPIRY<select data-ds-f="expiry_bucket">
                <option value="0dte"${s.expiry_bucket === "0dte" ? " selected" : ""}>0 DTE</option>
                <option value="1dte"${s.expiry_bucket === "1dte" ? " selected" : ""}>1 DTE</option>
                <option value="2dte"${s.expiry_bucket === "2dte" ? " selected" : ""}>2 DTE</option>
                <option value="weekly"${s.expiry_bucket === "weekly" ? " selected" : ""}>WEEKLY</option>
              </select></label>
              <label>STRATEGY<select data-ds-f="strategy_type">
                <option value="strangle"${s.strategy_type === "strangle" ? " selected" : ""}>STRANGLE</option>
                <option value="straddle"${s.strategy_type === "straddle" ? " selected" : ""}>STRADDLE</option>
                <option value="iron_condor"${s.strategy_type === "iron_condor" ? " selected" : ""}>IRON CONDOR</option>
                <option value="iron_butterfly"${s.strategy_type === "iron_butterfly" ? " selected" : ""}>IRON BUTTERFLY</option>
              </select></label>
              <label>SIDE<select data-ds-f="side">
                <option value="buy"${s.side === "buy" ? " selected" : ""}>LONG (BUY)</option>
                <option value="sell"${s.side === "sell" ? " selected" : ""}>SHORT (SELL)</option>
              </select></label>
              <label>OTM %<input type="number" data-ds-f="otm_pct" step="0.5" min="0" max="30" value="${s.otm_pct}" /></label>
              <label>LEVERAGE<input type="number" data-ds-f="leverage" step="1" min="1" max="200" value="${s.leverage}" /></label>
              <label>TP %<input type="number" data-ds-f="tp_value" step="1" min="0" value="${s.tp_value}" /></label>
              <label>SL %<input type="number" data-ds-f="sl_value" step="1" min="0" value="${s.sl_value}" /></label>
              <label>TSL START +%<input type="number" data-ds-f="tsl_activate_pct" step="1" min="0" value="${s.tsl_activate_pct}" /></label>
              <label>TSL DROP %<input type="number" data-ds-f="tsl_trail_pct" step="1" min="0.5" value="${s.tsl_trail_pct}" /></label>
            </div>
            <div class="opt-dual-chks">
              <label><input type="checkbox" data-ds-f="tsl_enabled"${s.tsl_enabled ? " checked" : ""} /> TSL ON</label>
              <label><input type="checkbox" data-ds-f="exit_on_stop"${s.exit_on_stop !== false ? " checked" : ""} /> EXIT AT STOP</label>
              <label><input type="checkbox" data-ds-f="short_option_margin_roe"${s.short_option_margin_roe ? " checked" : ""} /> MARGIN ROE</label>
              <label><input type="checkbox" data-ds-f="auto_reenter"${s.auto_reenter ? " checked" : ""} /> RE-ENTER</label>
            </div>
          </div>`;
        })
        .join("");
      openModal("modalOptDualSchedule");
    };
    document.getElementById("btnOptEditDualSched")?.addEventListener("click", openDualSchedModal);
    document.getElementById("btnDualSchedReset")?.addEventListener("click", () => {
      state.opt.dualSessions = DEFAULT_DUAL_SESSIONS.map((s) => ({ ...s }));
      openDualSchedModal();
    });
    document.getElementById("btnDualSchedSave")?.addEventListener("click", async () => {
      const ds = getDualSessions().map((s) => ({ ...s }));
      document.querySelectorAll("#optDualModalGrid .opt-dual-card").forEach((card) => {
        const idx = Number(card.dataset.dsIdx);
        if (!ds[idx]) return;
        card.querySelectorAll("[data-ds-f]").forEach((el) => {
          const f = el.dataset.dsF;
          if (el.type === "checkbox") ds[idx][f] = !!el.checked;
          else if (el.type === "number") ds[idx][f] = Number(el.value || 0);
          else ds[idx][f] = String(el.value || "").trim();
        });
      });
      state.opt.dualSessions = ds;
      state.opt.dualScheduleEnabled = true;
      const scChk = document.getElementById("optScheduleEnabled");
      if (scChk) scChk.checked = true;
      await pushDualScheduleSettings();
      closeModal("modalOptDualSchedule");
      flashChartToast("✓ DUAL-SESSION AUTO-SWITCH SAVED & ENABLED");
    });

    document.getElementById("btnOptStart")?.addEventListener("click", () => handleOptionsStartClick());
    document.getElementById("btnOptEditRunningRules")?.addEventListener("click", () => openEditRunningRulesModal());
    document.getElementById("btnSaveRunningRules")?.addEventListener("click", () => saveRunningCycleRules());
    document.querySelectorAll("[data-opt-run-px]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.opt.runEditPriceSource = btn.dataset.optRunPx === "ltp" ? "ltp" : "bid_ask";
        updateRunEditModalPreview();
      });
    });
    [
      "optRunMaxTranches",
      "optRunLadderStepPct",
      "optRunTpMode",
      "optRunTpValue",
      "optRunSlMode",
      "optRunSlValue",
      "optRunTslEnabled",
      "optRunTslActivate",
      "optRunTslTrail",
    ].forEach((id) => {
      document.getElementById(id)?.addEventListener("input", () => updateRunEditModalPreview());
      document.getElementById(id)?.addEventListener("change", () => updateRunEditModalPreview());
    });
    document.getElementById("btnOptAnalytics")?.addEventListener("click", () => openOptionsAnalyticsModal("active"));
    document.getElementById("btnOptAnalyticsInline")?.addEventListener("click", () => openOptionsAnalyticsModal("active"));
    document.getElementById("btnOptAnalyticsPreview")?.addEventListener("click", () => openOptionsAnalyticsModal("preview"));
    const applyAnalyticsLotsMult = (raw) => {
      const n = Math.max(1, Math.min(10000, Math.round(Number(raw) || 1)));
      state.opt.analyticsLotsMult = n;
      renderOptionsAnalyticsModal();
    };
    document.getElementById("optAnLotsMult")?.addEventListener("input", (e) => {
      const v = Number(e.target.value);
      if (isFinite(v) && v >= 1) {
        state.opt.analyticsLotsMult = Math.max(1, Math.min(10000, Math.round(v)));
        renderOptionsAnalyticsModal();
      }
    });
    document.getElementById("optAnLotsMult")?.addEventListener("change", (e) => {
      applyAnalyticsLotsMult(e.target.value);
    });
    document.getElementById("btnOptAnLotsMinus")?.addEventListener("click", () => {
      const cur = state.opt.analyticsLotsMult || state.opt.analyticsModel?.lots || 1;
      applyAnalyticsLotsMult(cur - 1);
    });
    document.getElementById("btnOptAnLotsPlus")?.addEventListener("click", () => {
      const cur = state.opt.analyticsLotsMult || state.opt.analyticsModel?.lots || 1;
      applyAnalyticsLotsMult(cur + 1);
    });
    document.getElementById("btnOptAnLotsReset")?.addEventListener("click", () => {
      state.opt.analyticsLotsMult = null;
      renderOptionsAnalyticsModal();
    });
    document.getElementById("optAnLotsPresets")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-an-lots]");
      if (!btn) return;
      applyAnalyticsLotsMult(Number(btn.dataset.anLots));
    });
    document.getElementById("optAnalyticsTabs")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-an-tab]");
      if (!btn) return;
      setOptionsAnalyticsTab(btn.dataset.anTab);
    });
    const payoffCanvas = document.getElementById("optPayoffCanvas");
    if (payoffCanvas) {
      payoffCanvas.addEventListener("mousemove", (e) => {
        const rect = payoffCanvas.getBoundingClientRect();
        const x = e.clientX - rect.left;
        if (state.opt.analyticsModel) {
          drawOptionsPayoffChart(state.opt.analyticsModel, x);
        }
      });
      payoffCanvas.addEventListener("mouseleave", () => {
        if (state.opt.analyticsModel) {
          drawOptionsPayoffChart(state.opt.analyticsModel, null);
        }
      });
    }
    document.getElementById("btnConfirmStartLiveOpt")?.addEventListener("click", async () => {
      closeModal("modalConfirmLiveOptions");
      if (state.opt.pendingLivePayload) {
        const payload = state.opt.pendingLivePayload;
        state.opt.pendingLivePayload = null;
        await executeOptionsStart(payload);
      }
    });
    document.getElementById("btnOptStop")?.addEventListener("click", async () => {
      const res = await apiPost("/api/options/strategy/stop", {});
      if (res.success) {
        state.opt.statusSnap = res;
        renderOptionsStrategyStatus(res);
        flashChartToast("FnO STRATEGY STOPPED / PAUSED");
      }
    });
    document.getElementById("btnOptForceExit")?.addEventListener("click", async () => {
      const btn = document.getElementById("btnOptForceExit");
      const origTxt = btn ? btn.textContent : "✕ FORCE EXIT";
      if (btn) {
        btn.disabled = true;
        btn.textContent = "EXITING...";
      }
      try {
        const res = await apiPost("/api/options/strategy/exit", {});
        if (res && (res.status || res.config)) {
          state.opt.statusSnap = res;
          renderOptionsStrategyStatus(res);
        }
        refreshAccount();
        if (res && res.success && res.status === "EXITED_MANUAL") {
          flashChartToast("FnO STRATEGY FORCE EXITED & STOPPED");
        } else if (res && res.status === "EXITING_RETRY") {
          flashChartToast("FORCE EXIT RETRYING — CHECK STRATEGY LOG");
        } else {
          flashChartToast(`FORCE EXIT FAILED (STOPPED): ${(res && res.error) || "Exchange rejected order"}`);
        }
      } finally {
        if (btn) {
          btn.textContent = origTxt;
          renderOptionsStrategyStatus(state.opt.statusSnap);
        }
      }
    });
    document.getElementById("btnOptReset")?.addEventListener("click", async () => {
      const res = await apiPost("/api/options/strategy/reset", {});
      if (res.success) {
        state.opt.statusSnap = res;
        state.opt.lastTrancheCount = 0;
        state.opt.lastStatus = "IDLE";
        renderOptionsStrategyStatus(res);
        updateOptionsSpecAndPreview();
        flashChartToast("FnO STRATEGY RESET");
      } else {
        flashChartToast(res.error || "Stop strategy before resetting");
      }
    });
  }

  async function loadOptionsChain(autoSelectLegs = true, forceRefresh = false) {
    const seq = ++state.opt.chainSeq;
    try {
      const activeCfgMode = state.opt.statusSnap?.running ? state.opt.statusSnap?.config?.mode : null;
      const effMode = activeCfgMode || state.execMode;
      const params = new URLSearchParams({
        underlying: state.opt.underlying,
        mode: effMode,
      });
      if (forceRefresh) params.set("force", "1");
      if (state.opt.settlementTime) {
        params.set("settlement_time", state.opt.settlementTime);
      } else if (state.opt.expiryBucket) {
        params.set("expiry_bucket", state.opt.expiryBucket);
      }
      const data = await apiGet(`/api/options/chain?${params.toString()}`);
      if (!data.success || seq !== state.opt.chainSeq) return;

      state.opt.chain = data;
      state.opt.availBalance = Number(data.available_balance || 0);
      state.opt.lastChainSyncTime = new Date().toLocaleTimeString([], { hour12: false });
      if (data.selected_expiry) {
        state.opt.settlementTime = data.selected_expiry.settlement_time;
        state.opt.expiryBucket = data.selected_expiry.bucket || state.opt.expiryBucket;
      }
      syncOptionsSelectorPills();

      // Update Expiry Type dropdown option labels with live contract counts
      const counts = data.bucket_counts || {};
      const bucketLabels = { "0dte": "0 DTE", "1dte": "1 DTE", "2dte": "2 DTE", weekly: "WEEKLY", monthly: "MONTHLY" };
      const bSel = document.getElementById("optExpiryBucketSelect");
      if (bSel) {
        Array.from(bSel.options).forEach((opt) => {
          const bk = opt.value;
          const cnt = Number(counts[bk] || 0);
          opt.textContent = cnt > 0 ? `${bucketLabels[bk] || bk.toUpperCase()} (${cnt})` : `${bucketLabels[bk] || bk.toUpperCase()} (—)`;
          opt.disabled = cnt === 0;
        });
        bSel.value = state.opt.expiryBucket;
      }

      // Populate exact expiry dropdown (concise single-line label)
      const expSel = document.getElementById("optExpirySelect");
      if (expSel) {
        expSel.innerHTML = "";
        for (const e of data.expiries || []) {
          const opt = document.createElement("option");
          opt.value = e.settlement_time;
          opt.textContent = `${e.label} · ${e.contract_count} legs`;
          if (e.settlement_time === state.opt.settlementTime) opt.selected = true;
          expSel.appendChild(opt);
        }
      }

      // Spot display
      const spotEl = document.getElementById("optSpotVal");
      if (spotEl) spotEl.textContent = data.spot_price ? `$${Number(data.spot_price).toLocaleString()}` : "--";

      // Populate Call & Put selects
      const cSel = document.getElementById("optCallSelect");
      const pSel = document.getElementById("optPutSelect");
      if (cSel && pSel) {
        cSel.innerHTML = "";
        pSel.innerHTML = "";
        for (const row of data.strikes || []) {
          const distTag = row.distance_pct >= 0 ? `+${row.distance_pct}%` : `${row.distance_pct}%`;
          if (row.call) {
            const co = document.createElement("option");
            co.value = row.call.symbol;
            const px = row.call.ask || row.call.mark || 0;
            co.textContent = `${row.strike} CE (${distTag}) · M:${fmtPx(row.call.mark)} A:${fmtPx(px)}`;
            cSel.appendChild(co);
          }
          if (row.put) {
            const po = document.createElement("option");
            po.value = row.put.symbol;
            const px = row.put.ask || row.put.mark || 0;
            po.textContent = `${row.strike} PE (${distTag}) · M:${fmtPx(row.put.mark)} A:${fmtPx(px)}`;
            pSel.appendChild(po);
          }
        }
      }

      // Dynamic strike calibration: always calibrate Call & Put strikes to prevailing live Spot
      // whenever autoSelectLegs is true and the user hasn't manually pinned custom strikes!
      const st = state.opt.strategyType || "straddle";
      const validCall = !optHasCall(st) || (data.strikes || []).some((r) => r.call?.symbol === state.opt.callSymbol);
      const validPut = !optHasPut(st) || (data.strikes || []).some((r) => r.put?.symbol === state.opt.putSymbol);
      const targetOtm = st === "straddle" ? 0 : st === "strangle" ? (state.opt.otmPct || 2) : Number(state.opt.otmPct || 0);
      if (autoSelectLegs && !state.opt.manualStrikePinned) {
        applyOptionsOtmPreset(targetOtm);
      } else if (validCall && validPut) {
        if (cSel && state.opt.callSymbol) cSel.value = state.opt.callSymbol;
        if (pSel && state.opt.putSymbol) pSel.value = state.opt.putSymbol;
      } else {
        applyOptionsOtmPreset(targetOtm);
      }

      updateOptionsSpecAndPreview();
    } catch (err) {
      console.error("Failed loading option chain:", err);
    }
  }

  function renderMultiLegSelectors(chain) {
    const grid = document.getElementById("optMultiLegsGrid");
    if (!grid) return;
    const legs = state.opt.multiLegs || [];
    if (!legs.length || !chain || !chain.strikes) {
      grid.innerHTML = "";
      return;
    }
    const strikes = chain.strikes;
    grid.innerHTML = legs
      .map((l, idx) => {
        const isCall = l.role === "call";
        const rows = strikes.filter((r) => (isCall ? !!r.call : !!r.put));
        const optsHtml = rows
          .map((r) => {
            const legObj = isCall ? r.call : r.put;
            const distTag = r.distance_pct >= 0 ? `+${r.distance_pct}%` : `${r.distance_pct}%`;
            const px = l.side === "buy" ? (legObj.ask || legObj.mark || 0) : (legObj.bid || legObj.mark || 0);
            const sel = legObj.symbol === l.symbol ? " selected" : "";
            return `<option value="${legObj.symbol}" data-strike="${r.strike}"${sel}>${r.strike} ${isCall ? "CE" : "PE"} (${distTag}) · ${fmtPx(px)}</option>`;
          })
          .join("");
        const sideCls = l.side === "buy" ? "buy" : "sell";
        const qTag = l.qty_mult > 1 ? `${l.side.toUpperCase()} ${l.qty_mult}×` : `${l.side.toUpperCase()} 1×`;
        return `<div class="p-field opt-compact-field opt-multi-leg-field">
          <label><span class="opt-leg-side-pill ${sideCls}">${qTag}</span> ${l.label}</label>
          <select data-ml-idx="${idx}">${optsHtml}</select>
        </div>`;
      })
      .join("");
    grid.querySelectorAll("select[data-ml-idx]").forEach((sel) => {
      sel.addEventListener("change", (e) => {
        const i = Number(e.target.dataset.mlIdx);
        const leg = state.opt.multiLegs[i];
        if (!leg) return;
        const opt = e.target.selectedOptions?.[0];
        leg.symbol = e.target.value;
        leg.strike = Number(opt?.dataset?.strike || leg.strike || 0);
        state.opt.manualStrikePinned = true;
        syncOptionsSelectorPills();
        updateOptionsSpecAndPreview();
      });
    });
  }

  function applyOptionsOtmPreset(otmPct) {
    const chain = state.opt.chain;
    if (!chain || !chain.strikes || !chain.strikes.length) return;
    const spot = Number(chain.spot_price || chain.atm_strike || 0);
    const st = state.opt.strategyType || "straddle";
    const callTarget = spot * (1 + Number(otmPct || 0) / 100);
    const putTarget = spot * (1 - Number(otmPct || 0) / 100);

    const callRows = chain.strikes.filter((r) => !!r.call).sort((a, b) => a.strike - b.strike);
    const putRows = chain.strikes.filter((r) => !!r.put).sort((a, b) => a.strike - b.strike);
    const cSel = document.getElementById("optCallSelect");
    const pSel = document.getElementById("optPutSelect");

    if (optIsMultiLeg(st)) {
      const wingPct = Math.max(0.5, Number(state.opt.wingPct || 2));
      const ratioMult = Math.max(2, Math.min(3, Math.round(Number(state.opt.ratioMult || 2))));
      const sd = state.opt.side === "sell" ? "sell" : "buy";
      const pickNearest = (rows, target) => rows.reduce((best, r) => (Math.abs(r.strike - target) < Math.abs(best.strike - target) ? r : best), rows[0]);
      const pickHigherCall = (target, minK) => {
        const cands = callRows.filter((r) => r.strike > minK + 1e-6);
        return cands.length ? pickNearest(cands, target) : null;
      };
      const pickLowerPut = (target, maxK) => {
        const cands = putRows.filter((r) => r.strike < maxK - 1e-6);
        return cands.length ? pickNearest(cands, target) : null;
      };
      const bothRows = chain.strikes.filter((r) => r.call && r.put).sort((a, b) => a.strike - b.strike);
      let built = [];
      if (st === "vertical_call" && callRows.length >= 2) {
        const cNear = pickNearest(callRows, callTarget);
        const cFar = pickHigherCall(spot * (1 + (Number(otmPct || 0) + wingPct) / 100), cNear.strike);
        if (cNear && cFar) {
          built = sd === "buy"
            ? [
                { id: "c_long", role: "call", label: "LONG CE", symbol: cNear.call.symbol, strike: cNear.strike, side: "buy", qty_mult: 1 },
                { id: "c_short", role: "call", label: "SHORT CE", symbol: cFar.call.symbol, strike: cFar.strike, side: "sell", qty_mult: 1 },
              ]
            : [
                { id: "c_short", role: "call", label: "SHORT CE", symbol: cNear.call.symbol, strike: cNear.strike, side: "sell", qty_mult: 1 },
                { id: "c_long", role: "call", label: "CE WING", symbol: cFar.call.symbol, strike: cFar.strike, side: "buy", qty_mult: 1 },
              ];
        }
      } else if (st === "vertical_put" && putRows.length >= 2) {
        const pNear = pickNearest(putRows, putTarget);
        const pFar = pickLowerPut(spot * (1 - (Number(otmPct || 0) + wingPct) / 100), pNear.strike);
        if (pNear && pFar) {
          built = sd === "buy"
            ? [
                { id: "p_long", role: "put", label: "LONG PE", symbol: pNear.put.symbol, strike: pNear.strike, side: "buy", qty_mult: 1 },
                { id: "p_short", role: "put", label: "SHORT PE", symbol: pFar.put.symbol, strike: pFar.strike, side: "sell", qty_mult: 1 },
              ]
            : [
                { id: "p_short", role: "put", label: "SHORT PE", symbol: pNear.put.symbol, strike: pNear.strike, side: "sell", qty_mult: 1 },
                { id: "p_long", role: "put", label: "PE WING", symbol: pFar.put.symbol, strike: pFar.strike, side: "buy", qty_mult: 1 },
              ];
        }
      } else if (st === "iron_condor" && callRows.length >= 2 && putRows.length >= 2) {
        const inPct = Math.max(1, Number(otmPct || 2));
        let cIn = pickNearest(callRows, spot * (1 + inPct / 100));
        let pIn = pickNearest(putRows, spot * (1 - inPct / 100));
        if (cIn.strike <= pIn.strike) {
          const hiC = callRows.filter((r) => r.strike > spot);
          const loP = putRows.filter((r) => r.strike < spot);
          if (hiC.length) cIn = hiC[0];
          if (loP.length) pIn = loP[loP.length - 1];
        }
        const cOut = pickHigherCall(spot * (1 + (inPct + wingPct) / 100), cIn.strike);
        const pOut = pickLowerPut(spot * (1 - (inPct + wingPct) / 100), pIn.strike);
        const bodySide = sd === "sell" ? "sell" : "buy";
        const wingSide = bodySide === "sell" ? "buy" : "sell";
        if (pOut && pIn && cIn && cOut) {
          built = [
            { id: "p_wing", role: "put", label: "PE WING", symbol: pOut.put.symbol, strike: pOut.strike, side: wingSide, qty_mult: 1 },
            { id: "p_body", role: "put", label: "PE BODY", symbol: pIn.put.symbol, strike: pIn.strike, side: bodySide, qty_mult: 1 },
            { id: "c_body", role: "call", label: "CE BODY", symbol: cIn.call.symbol, strike: cIn.strike, side: bodySide, qty_mult: 1 },
            { id: "c_wing", role: "call", label: "CE WING", symbol: cOut.call.symbol, strike: cOut.strike, side: wingSide, qty_mult: 1 },
          ];
        }
      } else if (st === "iron_butterfly" && bothRows.length >= 1 && callRows.length >= 2 && putRows.length >= 2) {
        const atm = pickNearest(bothRows, spot);
        const cOut = pickHigherCall(atm.strike * (1 + wingPct / 100), atm.strike);
        const pOut = pickLowerPut(atm.strike * (1 - wingPct / 100), atm.strike);
        const bodySide = sd === "sell" ? "sell" : "buy";
        const wingSide = bodySide === "sell" ? "buy" : "sell";
        if (pOut && atm && cOut) {
          built = [
            { id: "p_wing", role: "put", label: "PE WING", symbol: pOut.put.symbol, strike: pOut.strike, side: wingSide, qty_mult: 1 },
            { id: "p_body", role: "put", label: "ATM PE", symbol: atm.put.symbol, strike: atm.strike, side: bodySide, qty_mult: 1 },
            { id: "c_body", role: "call", label: "ATM CE", symbol: atm.call.symbol, strike: atm.strike, side: bodySide, qty_mult: 1 },
            { id: "c_wing", role: "call", label: "CE WING", symbol: cOut.call.symbol, strike: cOut.strike, side: wingSide, qty_mult: 1 },
          ];
        }
      } else if (st === "ratio_call" && callRows.length >= 2) {
        const cNear = pickNearest(callRows, callTarget);
        const cFar = pickHigherCall(spot * (1 + (Number(otmPct || 0) + wingPct) / 100), cNear.strike);
        if (cNear && cFar) {
          built = sd === "sell"
            ? [
                { id: "c_near", role: "call", label: "NEAR CE", symbol: cNear.call.symbol, strike: cNear.strike, side: "buy", qty_mult: 1 },
                { id: "c_far", role: "call", label: "FAR CE", symbol: cFar.call.symbol, strike: cFar.strike, side: "sell", qty_mult: ratioMult },
              ]
            : [
                { id: "c_near", role: "call", label: "NEAR CE", symbol: cNear.call.symbol, strike: cNear.strike, side: "sell", qty_mult: 1 },
                { id: "c_far", role: "call", label: "FAR CE", symbol: cFar.call.symbol, strike: cFar.strike, side: "buy", qty_mult: ratioMult },
              ];
        }
      } else if (st === "ratio_put" && putRows.length >= 2) {
        const pNear = pickNearest(putRows, putTarget);
        const pFar = pickLowerPut(spot * (1 - (Number(otmPct || 0) + wingPct) / 100), pNear.strike);
        if (pNear && pFar) {
          built = sd === "sell"
            ? [
                { id: "p_near", role: "put", label: "NEAR PE", symbol: pNear.put.symbol, strike: pNear.strike, side: "buy", qty_mult: 1 },
                { id: "p_far", role: "put", label: "FAR PE", symbol: pFar.put.symbol, strike: pFar.strike, side: "sell", qty_mult: ratioMult },
              ]
            : [
                { id: "p_near", role: "put", label: "NEAR PE", symbol: pNear.put.symbol, strike: pNear.strike, side: "sell", qty_mult: 1 },
                { id: "p_far", role: "put", label: "FAR PE", symbol: pFar.put.symbol, strike: pFar.strike, side: "buy", qty_mult: ratioMult },
              ];
        }
      }
      state.opt.multiLegs = built;
      renderMultiLegSelectors(chain);
      updateOptionsSpecAndPreview();
      return;
    }

    if (st === "call") {
      if (!callRows.length) return;
      let bestCall = callRows[0];
      let bestCDist = Infinity;
      for (const r of callRows) {
        const d = Math.abs(r.strike - callTarget);
        if (d < bestCDist) {
          bestCDist = d;
          bestCall = r;
        }
      }
      state.opt.callSymbol = bestCall.call.symbol;
      if (cSel) cSel.value = state.opt.callSymbol;
      updateOptionsSpecAndPreview();
      return;
    }

    if (st === "put") {
      if (!putRows.length) return;
      let bestPut = putRows[0];
      let bestPDist = Infinity;
      for (const r of putRows) {
        const d = Math.abs(r.strike - putTarget);
        if (d < bestPDist) {
          bestPDist = d;
          bestPut = r;
        }
      }
      state.opt.putSymbol = bestPut.put.symbol;
      if (pSel) pSel.value = state.opt.putSymbol;
      updateOptionsSpecAndPreview();
      return;
    }

    if (!callRows.length || !putRows.length) return;

    let bestCall = callRows[0];
    let bestCDist = Infinity;
    for (const r of callRows) {
      const d = Math.abs(r.strike - callTarget);
      if (d < bestCDist) {
        bestCDist = d;
        bestCall = r;
      }
    }

    let bestPut = putRows[0];
    let bestPDist = Infinity;
    for (const r of putRows) {
      const d = Math.abs(r.strike - putTarget);
      if (d < bestPDist) {
        bestPDist = d;
        bestPut = r;
      }
    }

    // For Straddle, enforce identical strike where both CE & PE exist
    if (otmPct === 0) {
      const bothRows = chain.strikes.filter((r) => r.call && r.put);
      if (bothRows.length) {
        let bestBoth = bothRows[0];
        let bd = Infinity;
        for (const r of bothRows) {
          const d = Math.abs(r.strike - spot);
          if (d < bd) {
            bd = d;
            bestBoth = r;
          }
        }
        bestCall = bestBoth;
        bestPut = bestBoth;
      }
    } else if (bestCall.strike <= bestPut.strike) {
      // Guarantee Strangle never collapses onto the same strike as a Straddle
      const higherC = callRows.filter((r) => r.strike > spot).sort((a, b) => a.strike - b.strike);
      const lowerP = putRows.filter((r) => r.strike < spot).sort((a, b) => b.strike - a.strike);
      if (higherC.length) bestCall = higherC[0];
      if (lowerP.length) bestPut = lowerP[0];
    }

    state.opt.callSymbol = bestCall.call.symbol;
    state.opt.putSymbol = bestPut.put.symbol;
    if (cSel) cSel.value = state.opt.callSymbol;
    if (pSel) pSel.value = state.opt.putSymbol;
    updateOptionsSpecAndPreview();
  }

  function getSelectedOptionLegs() {
    const chain = state.opt.chain;
    const strikes = chain?.strikes || [];
    const st = state.opt.strategyType || "straddle";
    const isFut = optIsFuture(st);
    const hasCall = optHasCall(st);
    const hasPut = optHasPut(st);
    const legCount = optLegCount(st);
    const ps = state.opt.priceSource || "bid_ask";
    const exitSide = state.opt.side === "buy" ? "sell" : "buy";
    const resolvePx = (leg, side, pSrc) => {
      if (!leg) return 0;
      const m = Number(leg.mark || 0);
      const ltp = Number(leg.close || 0);
      const a = Number(leg.ask || 0);
      const b = Number(leg.bid || 0);
      if (pSrc === "ltp") return ltp > 0 ? ltp : m || (side === "buy" ? a : b);
      if (side === "buy") return a > 0 ? a : ltp || m || b;
      return b > 0 ? b : ltp || m || a;
    };

    if (optIsMultiLeg(st)) {
      const spec = chain?.contract_spec || {};
      const cv = Number(spec.contract_value || (state.opt.underlying === "ETH" ? 0.01 : 0.001));
      const tick = Number(spec.tick_size || 0.1);
      const spot = Number(chain?.spot_price || 0);
      const maxLev = Math.max(1, Math.min(200, Math.round(Number(spec.max_leverage || state.opt.maxLeverage || 100))));
      const lev = Math.max(1, Math.min(maxLev, Math.round(Number(state.opt.leverage || spec.default_leverage || Math.min(100, maxLev)))));
      const orient = state.opt.side === "buy" ? 1 : -1;
      const takerRate = Math.max(Number(spec.taker_commission_rate || 0), 0.00015) * 2;
      let combEntry = 0;
      let combExit = 0;
      let combMark = 0;
      let costPerLot = 0;
      let estFeePerLot = 0;
      const enrichedLegs = (state.opt.multiLegs || []).map((l) => {
        const row = strikes.find((r) => (l.role === "call" ? r.call?.symbol === l.symbol : r.put?.symbol === l.symbol));
        const obj = row ? (l.role === "call" ? row.call : row.put) : null;
        const ePx = resolvePx(obj, l.side, ps);
        const xPx = resolvePx(obj, l.side === "buy" ? "sell" : "buy", ps);
        const mPx = Number(obj?.mark || obj?.close || ePx || 0);
        const sgn = l.side === "buy" ? 1 : -1;
        const qm = Math.max(1, Number(l.qty_mult || 1));
        combEntry += orient * sgn * qm * ePx;
        combExit += orient * sgn * qm * xPx;
        combMark += orient * sgn * qm * mPx;
        if (l.side === "buy") {
          costPerLot += qm * ePx * cv;
        } else {
          costPerLot += qm * ((spot * cv) / lev + ePx * cv);
        }
        if (ePx > 0) {
          const prem = ePx * cv;
          estFeePerLot += qm * Math.min(takerRate * spot * cv, 0.2 * prem) * 1.18;
        }
        return { ...l, obj, entryPx: ePx, exitPx: xPx, markPx: mPx, bid: Number(obj?.bid || 0), ask: Number(obj?.ask || 0), ltp: Number(obj?.close || mPx), greeks: obj?.greeks || {} };
      });
      const reqPerLot = costPerLot * 1.02 + estFeePerLot;
      return {
        future: null, call: null, put: null, spec, cv, tick,
        cPx: 0, pPx: 0, cExitPx: 0, pExitPx: 0, fPx: 0, fExitPx: 0,
        combEntry, combExit, combMark, costPerLot, estFeePerLot, reqPerLot, spot, ps, lev, maxLev,
        hasCall: optHasCall(st), hasPut: optHasPut(st), isFuture: false, isMultiLeg: true, multiLegs: enrichedLegs, legCount: enrichedLegs.length,
      };
    }

    if (isFut) {
      const fut = chain?.future || null;
      const cv = Number(fut?.contract_value || (state.opt.underlying === "ETH" ? 0.01 : 0.001));
      const tick = Number(fut?.tick_size || 0.5);
      const fPx = resolvePx(fut, state.opt.side, ps);
      const fExitPx = resolvePx(fut, exitSide, ps);
      const spot = Number(fut?.spot_price || chain?.spot_price || fut?.mark || 0);
      const maxLev = Math.max(1, Math.min(200, Math.round(Number(fut?.max_leverage || state.opt.maxLeverage || 200))));
      const lev = Math.max(1, Math.min(maxLev, Math.round(Number(state.opt.leverage || fut?.default_leverage || Math.min(100, maxLev)))));
      const costPerLot = fPx > 0 ? (fPx * cv) / lev : 0;
      const takerRate = Number(fut?.taker_commission_rate || 0) > 0 ? Number(fut.taker_commission_rate) : 0.0005;
      const estFeePerLot = fPx > 0 ? takerRate * 2 * fPx * cv * 1.18 : 0;
      const reqPerLot = costPerLot * 1.02 + estFeePerLot;
      return { future: fut, call: null, put: null, spec: fut || {}, cv, tick, cPx: 0, pPx: 0, cExitPx: 0, pExitPx: 0, fPx, fExitPx, combEntry: fPx, combExit: fExitPx, combMark: Number(fut?.mark || 0), costPerLot, estFeePerLot, reqPerLot, spot, ps, lev, maxLev, hasCall: false, hasPut: false, isFuture: true, legCount: 1 };
    }

    const cSym = hasCall ? (document.getElementById("optCallSelect")?.value || state.opt.callSymbol) : "";
    const pSym = hasPut ? (document.getElementById("optPutSelect")?.value || state.opt.putSymbol) : "";
    const cRow = hasCall ? strikes.find((r) => r.call?.symbol === cSym) : null;
    const pRow = hasPut ? strikes.find((r) => r.put?.symbol === pSym) : null;
    const call = cRow?.call || null;
    const put = pRow?.put || null;
    const spec = chain?.contract_spec || {};
    const cv = Number(call?.contract_value || put?.contract_value || spec.contract_value || 0.001);
    const tick = Number(call?.tick_size || put?.tick_size || spec.tick_size || 0.1);
    const cPx = hasCall ? resolvePx(call, state.opt.side, ps) : 0;
    const pPx = hasPut ? resolvePx(put, state.opt.side, ps) : 0;
    const cExitPx = hasCall ? resolvePx(call, exitSide, ps) : 0;
    const pExitPx = hasPut ? resolvePx(put, exitSide, ps) : 0;
    const combEntry = cPx + pPx;
    const combExit = cExitPx + pExitPx;
    const combMark = (hasCall ? Number(call?.mark || 0) : 0) + (hasPut ? Number(put?.mark || 0) : 0);
    const spot = Number(chain?.spot_price || 0);
    const maxLev = Math.max(1, Math.min(200, Math.round(Number(spec.max_leverage || state.opt.maxLeverage || 100))));
    const lev =
      state.opt.side === "sell"
        ? Math.max(1, Math.min(maxLev, Math.round(Number(state.opt.leverage || spec.default_leverage || Math.min(100, maxLev)))))
        : 1;
    const costPerLot =
      state.opt.side === "buy"
        ? combEntry * cv
        : Math.max(combEntry * cv, (legCount * spot * cv) / lev + combEntry * cv);
    const takerRate = Math.max(Number(spec.taker_commission_rate || 0), 0.00015) * 2;
    let estFeePerLot = 0;
    if (hasCall && cPx > 0) {
      const prem = cPx * cv;
      estFeePerLot += Math.min(takerRate * spot * cv, 0.2 * prem) * 1.18;
    }
    if (hasPut && pPx > 0) {
      const prem = pPx * cv;
      estFeePerLot += Math.min(takerRate * spot * cv, 0.2 * prem) * 1.18;
    }
    const reqPerLot = costPerLot * 1.02 + estFeePerLot;

    return { future: null, call, put, spec, cv, tick, cPx, pPx, cExitPx, pExitPx, fPx: 0, fExitPx: 0, combEntry, combExit, combMark, costPerLot, estFeePerLot, reqPerLot, spot, ps, lev, maxLev, hasCall, hasPut, isFuture: false, legCount };
  }

  function updateOptionsSpecAndPreview() {
    const legs = getSelectedOptionLegs();
    const { future, call, put, spec, cv, tick, combEntry, combExit, costPerLot, ps, lev, maxLev, legCount, isFuture } = legs;

    const elFutSym = document.getElementById("optSpecFutSym");
    const elFutPx = document.getElementById("optSpecFutPx");
    const elCallSym = document.getElementById("optSpecCallSym");
    const elCallPx = document.getElementById("optSpecCallPx");
    const elPutSym = document.getElementById("optSpecPutSym");
    const elPutPx = document.getElementById("optSpecPutPx");
    const elDirBadge = document.getElementById("optSpecDirBadge");
    const elCombLbl = document.getElementById("optSpecCombLbl");
    const elComb = document.getElementById("optSpecCombPx");
    const elCostLbl = document.getElementById("optSpecLotCostLbl");
    const elCost = document.getElementById("optSpecLotCost");
    const elMeta = document.getElementById("optSpecMeta");

    const entTag = ps === "ltp" ? "LTP" : state.opt.side === "buy" ? "ASK" : "BID";
    const extTag = ps === "ltp" ? "LTP" : state.opt.side === "buy" ? "BID" : "ASK";

    if (legs.isMultiLeg) {
      const mlBox = document.getElementById("optSpecMultiLegs");
      if (mlBox) {
        mlBox.innerHTML = (legs.multiLegs || [])
          .map((l) => {
            const sideCls = l.side === "buy" ? "buy" : "sell";
            const qTag = `${l.side === "buy" ? "+" : "-"}${l.qty_mult}`;
            return `<div class="opt-spec-multileg-row">
              <span class="opt-leg-side-pill ${sideCls}">${qTag}</span>
              <strong>${l.symbol}</strong>
              <span class="opt-spec-px">B:${fmtPx(l.bid)} / A:${fmtPx(l.ask)} / LTP:${fmtPx(l.ltp)}</span>
            </div>`;
          })
          .join("");
      }
      if (elDirBadge) elDirBadge.innerHTML = optDirBadgeHtml(state.opt.side, state.opt.strategyType);
      if (elCombLbl) elCombLbl.textContent = state.opt.side === "sell" ? "NET CREDIT / EXIT" : "NET DEBIT / EXIT";
      if (elComb) {
        elComb.textContent = (legs.multiLegs || []).length ? `${combEntry >= 0 ? "+" : "-"}$${Math.abs(combEntry).toFixed(2)} / ${combExit >= 0 ? "+" : "-"}$${Math.abs(combExit).toFixed(2)}` : "--";
      }
      if (elCostLbl) elCostLbl.textContent = `1 LOT MARGIN (${lev}x)`;
      if (elCost) elCost.textContent = costPerLot > 0 ? `$${costPerLot.toFixed(4)}` : "--";
      if (elMeta) {
        const syncTag = state.opt.lastChainSyncTime ? ` · Synced ${state.opt.lastChainSyncTime}` : "";
        elMeta.textContent = `CV: ${cv} ${state.opt.underlying} · ${legCount} Legs · BUY legs first · Short Lev: ${lev}x (Max ${maxLev}x) · No spread offset${syncTag}`;
      }
      const nTranches = Math.max(1, Math.min(10, Math.round(Number(document.getElementById("optMaxTranches")?.value || 3))));
      const stepPct = Math.max(0.1, Math.min(90, Number(document.getElementById("optLadderStepPct")?.value || 10)));
      const avail = Number(state.opt.availBalance || state.balanceSummary?.available_balance || 0);
      const t1Budget = avail / nTranches;
      const reqPerLot = Number(legs.reqPerLot || costPerLot || 0);
      const estFeePerLot = Number(legs.estFeePerLot || 0);
      const t1Lots = reqPerLot > 0 ? Math.floor(t1Budget / reqPerLot) : 0;
      const previewEl = document.getElementById("optAllocPreview");
      if (previewEl) {
        const schedTxt = nTranches > 1 ? `Avail/${nTranches}→/1 · Step ${stepPct}%` : "Single entry (Avail/1)";
        previewEl.innerHTML = `<div>T1 Budget: <strong class="cyan">$${t1Budget.toFixed(2)}</strong> (~<strong>${t1Lots.toLocaleString()}</strong> lot${t1Lots === 1 ? "" : "s"} @ $${reqPerLot.toFixed(4)} incl. ${legCount}-leg fee/GST $${estFeePerLot.toFixed(4)}) · ${schedTxt}</div>`;
      }
      updateOptionsTslHint();
      if (!document.getElementById("modalOptAnalytics")?.classList.contains("hidden")) {
        renderOptionsAnalyticsModal();
      }
      return;
    }

    if (elFutSym) elFutSym.textContent = future ? future.symbol : `${state.opt.underlying}USD`;
    if (elFutPx) {
      const fr = future?.funding_rate !== undefined && future?.funding_rate !== null ? ` · F:${(Number(future.funding_rate) * 100).toFixed(4)}%` : "";
      elFutPx.textContent = future ? `B:${fmtPx(future.bid)} / A:${fmtPx(future.ask)} / LTP:${fmtPx(future.close || future.mark)}${fr}` : "--";
    }
    if (elCallSym) elCallSym.textContent = call ? call.symbol : "--";
    if (elCallPx) elCallPx.textContent = call ? `B:${fmtPx(call.bid)} / A:${fmtPx(call.ask)} / LTP:${fmtPx(call.close || call.mark)}` : "--";
    if (elPutSym) elPutSym.textContent = put ? put.symbol : "--";
    if (elPutPx) elPutPx.textContent = put ? `B:${fmtPx(put.bid)} / A:${fmtPx(put.ask)} / LTP:${fmtPx(put.close || put.mark)}` : "--";
    if (elDirBadge) elDirBadge.innerHTML = optDirBadgeHtml(state.opt.side, state.opt.strategyType);
    if (elCombLbl) {
      elCombLbl.textContent =
        ps === "ltp"
          ? isFuture ? "PRICE (LTP)" : legCount === 1 ? "PREMIUM (LTP)" : "SPREAD (LTP)"
          : `ENTRY (${entTag}) / EXIT (${extTag})`;
    }
    if (elComb) {
      if (combEntry > 0) {
        elComb.textContent = ps === "ltp" ? `$${combEntry.toFixed(2)}` : `$${combEntry.toFixed(2)} / $${combExit.toFixed(2)}`;
      } else {
        elComb.textContent = "--";
      }
    }
    if (elCostLbl) {
      elCostLbl.textContent = isFuture || state.opt.side === "sell" ? `1 LOT MARGIN (${lev}x)` : "1 LOT COST";
    }
    if (elCost) elCost.textContent = costPerLot > 0 ? `$${costPerLot.toFixed(4)}` : "--";
    if (elMeta) {
      const syncTag = state.opt.lastChainSyncTime ? ` · Synced ${state.opt.lastChainSyncTime}` : "";
      if (isFuture) {
        elMeta.textContent = `Contract Value: ${cv} ${state.opt.underlying} · Tick: ${tick} · Perpetual Future · Lev: ${lev}x (Max ${maxLev}x) · Order Type: MARKET${syncTag}`;
      } else {
        const levTag = state.opt.side === "sell" ? ` · Short Lev: ${lev}x (Max ${maxLev}x)` : "";
        const legWord = legCount === 1 ? "1 Leg" : "2 Legs";
        elMeta.textContent = `Contract Value: ${cv} ${state.opt.underlying} · Tick: ${tick} · Expiry: ${spec.expiry_label || "--"}${levTag} · Order Type: MARKET (${legWord})${syncTag}`;
      }
    }

    // Allocation schedule preview (Avail/N -> Avail/(N-1) -> ... -> Avail/1)
    const nTranches = Math.max(1, Math.min(10, Math.round(Number(document.getElementById("optMaxTranches")?.value || 3))));
    const stepPct = Math.max(0.1, Math.min(90, Number(document.getElementById("optLadderStepPct")?.value || 10)));
    const effMode = (state.opt.statusSnap?.running && state.opt.statusSnap?.config?.mode) || state.execMode;
    const avail = Number(state.opt.availBalance || state.balanceSummary?.available_balance || 0);
    const t1Budget = avail / nTranches;
    const reqPerLot = Number(legs.reqPerLot || costPerLot || 0);
    const estFeePerLot = Number(legs.estFeePerLot || 0);
    const t1Lots = reqPerLot > 0 ? Math.floor(t1Budget / reqPerLot) : 0;

    const parts = [];
    for (let i = 0; i < nTranches; i++) {
      const div = nTranches - i;
      parts.push(i === 0 ? `Avail/${div}` : `/${div}`);
    }
    const previewEl = document.getElementById("optAllocPreview");
    if (previewEl) {
      const schedTxt = nTranches > 1 ? `${parts.join("→")} · Step ${stepPct}%` : "Single entry (Avail/1)";
      previewEl.title = `Per-lot precalc: Base $${costPerLot.toFixed(4)} + Fee/GST $${estFeePerLot.toFixed(4)} + 2% Slippage = $${reqPerLot.toFixed(4)}/lot. If Avail/k < 1 lot on Tranche ≥ 2, uses Total Available Funds (Avail/1) to place final order and activates SL.`;
      previewEl.innerHTML =
        `<div>T1 Budget: <strong class="cyan">$${t1Budget.toFixed(2)}</strong> (~<strong>${t1Lots.toLocaleString()}</strong> lot${t1Lots === 1 ? "" : "s"} @ $${reqPerLot.toFixed(4)} incl. fee/GST) · ${schedTxt}</div>`;
    }
    updateOptionsTslHint();

    // Preview projected Target & SL spread values when IDLE (no open lots yet)
    const activeLots = Number(state.opt.statusSnap?.metrics?.total_lots || 0);
    if (activeLots <= 0 && combEntry > 0) {
      const entryRaw = Number(document.getElementById("optEntrySpread")?.value || 0);
      const basePx = entryRaw > 0 ? entryRaw : combEntry;
      const tpMode = document.getElementById("optTpMode")?.value || "pct";
      const tpVal = Math.max(0, Number(document.getElementById("optTpValue")?.value || 0));
      const slMode = document.getElementById("optSlMode")?.value || "pct";
      const slVal = Math.max(0, Number(document.getElementById("optSlValue")?.value || 0));
      const estLots = Math.max(1, t1Lots);
      const denom = estLots * cv;
      const costDiv = isFuture ? Math.max(1, lev) : 1;
      const tpPx =
        tpVal > 0
          ? state.opt.side === "buy"
            ? tpMode === "pct" ? basePx * (1 + tpVal / 100 / costDiv) : basePx + tpVal / denom
            : Math.max(0, tpMode === "pct" ? basePx * (1 - tpVal / 100 / costDiv) : basePx - tpVal / denom)
          : null;
      const slPx =
        slVal > 0
          ? state.opt.side === "buy"
            ? Math.max(0, slMode === "pct" ? basePx * (1 - slVal / 100 / costDiv) : basePx - slVal / denom)
            : slMode === "pct" ? basePx * (1 + slVal / 100 / costDiv) : basePx + slVal / denom
          : null;
      const tpEl = document.getElementById("optKpiTargetSpread");
      const slEl = document.getElementById("optKpiSlSpread");
      const expProfEl = document.getElementById("optKpiExpProfit");
      const expLossEl = document.getElementById("optKpiExpLoss");
      const estCost = (estLots * basePx * cv) / costDiv;
      const expProf = tpVal > 0 ? (tpMode === "pnl" ? tpVal : estCost * (tpVal / 100)) : null;
      const expLoss = slVal > 0 ? (slMode === "pnl" ? slVal : estCost * (slVal / 100)) : null;
      if (tpEl) tpEl.textContent = tpPx !== null ? `$${tpPx.toFixed(2)}` : "--";
      if (slEl) slEl.textContent = slPx !== null ? `$${slPx.toFixed(2)}` : "--";
      if (expProfEl) expProfEl.textContent = expProf !== null ? `+$${expProf.toFixed(2)}` : "--";
      if (expLossEl) expLossEl.textContent = expLoss !== null ? `-$${expLoss.toFixed(2)}` : "--";
    }
    if (!document.getElementById("modalOptAnalytics")?.classList.contains("hidden")) {
      renderOptionsAnalyticsModal();
    }
  }

  function fmtDateTimeShort(tsSec) {
    if (!tsSec) return "--";
    const d = new Date(tsSec * 1000);
    const mon = d.toLocaleString("en-GB", { month: "short" });
    const day = String(d.getDate()).padStart(2, "0");
    const tm = d.toLocaleTimeString([], { hour12: false });
    return `${day} ${mon} ${tm}`;
  }

  // Standard normal CDF (Abramowitz & Stegun 7.1.26) for live T+0 Black-Scholes curve
  function normCdf(x) {
    const sign = x < 0 ? -1 : 1;
    const ax = Math.abs(x) / Math.SQRT2;
    const t = 1.0 / (1.0 + 0.3275911 * ax);
    const y = 1.0 - (((((1.061405429 * t - 1.453152027) * t + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t) * Math.exp(-ax * ax);
    return 0.5 * (1.0 + sign * y);
  }

  function bsOptionPrice(S, K, T, sigma, isCall) {
    if (T <= 1e-6 || sigma <= 1e-6 || S <= 0 || K <= 0) {
      return isCall ? Math.max(0, S - K) : Math.max(0, K - S);
    }
    const sqrtT = Math.sqrt(T);
    const d1 = (Math.log(S / K) + 0.5 * sigma * sigma * T) / (sigma * sqrtT);
    const d2 = d1 - sigma * sqrtT;
    if (isCall) return Math.max(0, S * normCdf(d1) - K * normCdf(d2));
    return Math.max(0, K * normCdf(-d2) - S * normCdf(-d1));
  }

  function inferImpliedVol(S, K, T, marketPx, isCall) {
    if (!S || !K || !marketPx || marketPx <= 0 || T <= 1e-6) return 0.65;
    const intrinsic = isCall ? Math.max(0, S - K) : Math.max(0, K - S);
    if (marketPx <= intrinsic * 1.001) return 0.35;
    let lo = 0.05;
    let hi = 3.0;
    for (let i = 0; i < 24; i++) {
      const mid = 0.5 * (lo + hi);
      const px = bsOptionPrice(S, K, T, mid, isCall);
      if (px > marketPx) hi = mid;
      else lo = mid;
    }
    return 0.5 * (lo + hi);
  }

  function parseStrikeFromSymbol(sym) {
    const parts = String(sym || "").split("-");
    if (parts.length >= 3) {
      const n = Number(parts[2]);
      if (isFinite(n) && n > 0) return n;
    }
    return 0;
  }

  function getOptionsAnalyticsModel() {
    const snap = state.opt.statusSnap;
    const m = snap?.metrics || {};
    const cfg = snap?.config || null;
    const q = snap?.quotes || {};
    const totalLots = Number(m.total_lots || 0);
    const isActive = state.opt.analyticsMode !== "preview" && !!(cfg && (snap?.running || totalLots > 0));
    const availBalance = Number(state.opt.availBalance || state.balanceSummary?.available_balance || 0);
    const resolveEffectiveLots = (defLots) => {
      const custom = Number(state.opt.analyticsLotsMult);
      if (isFinite(custom) && custom >= 1) return Math.max(1, Math.min(10000, Math.round(custom)));
      return Math.max(1, Math.round(defLots || 1));
    };

    if (isActive) {
      const st = cfg.strategy_type || "straddle";
      const isFuture = optIsFuture(st);
      const isMulti = optIsMultiLeg(st) && Array.isArray(cfg.legs) && cfg.legs.length >= 2;
      if (isMulti) {
        const cv = Number(cfg.contract_value || 0.001);
        const defaultLots = Math.max(1, totalLots);
        const lots = defaultLots;
        const lotRatio = 1;
        const avgEntry = Number(m.avg_combined_entry || q.combined_entry_px || 0);
        const spot = Number(q.spot_price || state.opt.chain?.spot_price || cfg.legs[0]?.strike || 0);
        const trs = Array.isArray(m.tranches) ? m.tranches : [];
        const qById = {};
        for (const lq of (q.legs || [])) qById[lq.id] = lq;
        const gById = {};
        for (const gl of (m.greeks?.legs || [])) gById[gl.id] = gl;
        const lev = Math.max(1, Number(cfg.leverage || state.opt.leverage || 100));
        const specTaker = Number(cfg.taker_commission_rate || state.opt.chain?.contract_spec?.taker_commission_rate || 0);
        const takerRate = Math.max(specTaker, 0.00015) * 2;
        let calcBaseMarginPerLot = 0;
        let calcFeePerLot = 0;
        const mLegs = cfg.legs.map((l) => {
          const lq = qById[l.id] || {};
          const gl = gById[l.id] || lq.greeks || {};
          let num = 0, den = 0;
          for (const t of trs) {
            const tl = (t.legs || []).find((x) => x.id === l.id);
            if (tl) { num += Number(t.lots || 0) * Number(tl.fill_px || 0); den += Number(t.lots || 0); }
          }
          const avgFill = den > 0 ? num / den : Number(lq.entry_px || 0);
          const qm = Math.max(1, Number(l.qty_mult || 1));
          if (l.side === "buy") {
            calcBaseMarginPerLot += qm * avgFill * cv;
          } else {
            calcBaseMarginPerLot += qm * ((spot * cv) / lev + avgFill * cv);
          }
          if (avgFill > 0) {
            const prem = avgFill * cv;
            calcFeePerLot += qm * Math.min(takerRate * spot * cv, 0.2 * prem) * 1.18;
          }
          return {
            id: l.id,
            role: l.role,
            label: l.label,
            symbol: l.symbol,
            strike: Number(l.strike || parseStrikeFromSymbol(l.symbol) || 0),
            side: l.side,
            qty_mult: qm,
            entryPx: avgFill,
            exitPx: Number(lq.exit_px || lq.mark || avgFill),
            markPx: Number(lq.mark || lq.ltp || avgFill),
            greeks: gl,
          };
        });
        const actualMarginBase = Number(m.total_margin_usd || m.total_entry_cost || 0);
        const baseMarginPerLot = actualMarginBase > 0 ? actualMarginBase / defaultLots : calcBaseMarginPerLot;
        const estFeePerLot = Number(m.est_rt_fee_usd || 0) > 0 ? Number(m.est_rt_fee_usd) / defaultLots : calcFeePerLot;
        const reqMarginPerLot = baseMarginPerLot * 1.02 + estFeePerLot;
        const baseMarginUsd = lots * baseMarginPerLot;
        const reqMarginUsd = lots * reqMarginPerLot;
        return {
          isPreview: false,
          isFuture: false,
          isMultiLeg: true,
          hasCall: mLegs.some((l) => l.role === "call"),
          hasPut: mLegs.some((l) => l.role === "put"),
          isSingleLeg: false,
          legs: mLegs,
          titleTag: `ACTIVE POSITION (CYCLE #${snap.cycle_no || 1})`,
          mode: cfg.mode || "paper",
          side: cfg.side || "buy",
          leverage: lev,
          strategyType: st,
          underlying: cfg.underlying || "BTC",
          expiryBucket: cfg.expiry_bucket || "",
          settlementTime: cfg.settlement_time || "",
          cv,
          defaultLots,
          lots,
          scale: lots * cv,
          avgEntry,
          liveComb: Number(m.live_combined_px || 0),
          premiumUsd: lots * avgEntry * cv,
          marginUsd: baseMarginUsd,
          baseMarginPerLot,
          estFeePerLot,
          reqMarginPerLot,
          reqMarginUsd,
          availBalance,
          totalCost: baseMarginUsd,
          feeAdjustActive: !!(m.fee_adjust_active ?? cfg?.fee_adjust_pnl ?? false),
          shortOptMarginRoeActive: true,
          estRtFeeUsd: Number(m.est_rt_fee_usd || 0) * lotRatio,
          spot,
          exitBasis: m.exit_px_basis || "EXIT",
          greeks: { available: !!(m.greeks?.available) },
        };
      }
      const hasCall = optHasCall(st);
      const hasPut = optHasPut(st);
      const isSingleLeg = optIsSingleLeg(st);
      const callStrike = hasCall ? Number(cfg.call_strike || parseStrikeFromSymbol(cfg.call_symbol) || 0) : 0;
      const putStrike = hasPut ? Number(cfg.put_strike || parseStrikeFromSymbol(cfg.put_symbol) || 0) : 0;
      const cv = Number(cfg.contract_value || 0.001);
      const defaultLots = Math.max(1, totalLots);
      const lots = defaultLots;
      const lotRatio = 1;
      const avgEntry = Number(m.avg_combined_entry || q.combined_entry_px || 0);
      const spot = Number(q.spot_price || state.opt.chain?.spot_price || (isFuture ? avgEntry : (callStrike || putStrike || 0)));
      const cg = q.call_greeks || {};
      const pg = q.put_greeks || {};
      const g = m.greeks || {};
      const trs = Array.isArray(m.tranches) ? m.tranches : [];
      const sumLots = trs.reduce((acc, t) => acc + Number(t.lots || 0), 0);
      const callAvgEntry = hasCall
        ? sumLots > 0
          ? trs.reduce((acc, t) => acc + Number(t.lots || 0) * Number(t.call_fill_px || 0), 0) / sumLots
          : Number(q.call_entry_px || 0)
        : 0;
      const putAvgEntry = hasPut
        ? sumLots > 0
          ? trs.reduce((acc, t) => acc + Number(t.lots || 0) * Number(t.put_fill_px || 0), 0) / sumLots
          : Number(q.put_entry_px || 0)
        : 0;
      const callLiveExit = hasCall ? Number(q.call_exit_px || (cfg.side === "buy" ? q.call_bid : q.call_ask) || q.call_mark || 0) : 0;
      const putLiveExit = hasPut ? Number(q.put_exit_px || (cfg.side === "buy" ? q.put_bid : q.put_ask) || q.put_mark || 0) : 0;
      const futLiveExit = isFuture ? Number(q.future_exit_px || q.combined_exit_px || q.future_mark || spot || 0) : 0;
      const exitBasis = m.exit_px_basis || (cfg.price_source === "ltp" ? "LTP" : cfg.side === "buy" ? "BID" : "ASK");
      const lev = isFuture || cfg.side === "sell" ? Math.max(1, Number(cfg.leverage || state.opt.leverage || 100)) : 1;
      const gAvail = isFuture
        ? true
        : !!g.available ||
          ((!hasCall || (cg.delta !== undefined && cg.delta !== null)) && (!hasPut || (pg.delta !== undefined && pg.delta !== null)));
      const legCount = optLegCount(st);
      const calcBaseMarginPerLot = isFuture
        ? (avgEntry * cv) / lev
        : cfg.side === "sell"
        ? Math.max(avgEntry * cv, (legCount * spot * cv) / lev + avgEntry * cv)
        : avgEntry * cv;
      const actualMarginBase = Number(m.total_margin_usd || 0);
      const baseMarginPerLot = actualMarginBase > 0 ? actualMarginBase / defaultLots : calcBaseMarginPerLot;
      const futTaker = Number(cfg.taker_commission_rate || 0) > 0 ? Number(cfg.taker_commission_rate) : 0.0005;
      const optTaker = Math.max(Number(cfg.taker_commission_rate || state.opt.chain?.contract_spec?.taker_commission_rate || 0), 0.00015) * 2;
      let calcFeePerLot = 0;
      if (isFuture && avgEntry > 0) {
        calcFeePerLot = futTaker * 2 * avgEntry * cv * 1.18;
      } else {
        if (hasCall && callAvgEntry > 0) calcFeePerLot += Math.min(optTaker * spot * cv, 0.2 * callAvgEntry * cv) * 1.18;
        if (hasPut && putAvgEntry > 0) calcFeePerLot += Math.min(optTaker * spot * cv, 0.2 * putAvgEntry * cv) * 1.18;
      }
      const estFeePerLot = Number(m.est_rt_fee_usd || 0) > 0 ? Number(m.est_rt_fee_usd) / defaultLots : calcFeePerLot;
      const reqMarginPerLot = baseMarginPerLot * 1.02 + estFeePerLot;
      const baseMarginUsd = lots * baseMarginPerLot;
      const reqMarginUsd = lots * reqMarginPerLot;
      const baseTotalCost = Number(m.total_entry_cost || (isFuture ? (defaultLots * avgEntry * cv) / lev : defaultLots * avgEntry * cv));
      return {
        isPreview: false,
        isFuture,
        hasCall,
        hasPut,
        isSingleLeg,
        titleTag: `ACTIVE POSITION (CYCLE #${snap.cycle_no || 1})`,
        mode: cfg.mode || "paper",
        side: cfg.side || "buy",
        leverage: lev,
        strategyType: st,
        underlying: cfg.underlying || "BTC",
        expiryBucket: cfg.expiry_bucket || "",
        settlementTime: isFuture ? "" : (cfg.settlement_time || ""),
        futureSymbol: isFuture ? (cfg.future_symbol || `${cfg.underlying || "BTC"}USD`) : "",
        callSymbol: hasCall ? (cfg.call_symbol || "") : "",
        putSymbol: hasPut ? (cfg.put_symbol || "") : "",
        callStrike,
        putStrike,
        cv,
        defaultLots,
        lots,
        scale: lots * cv,
        avgEntry,
        liveComb: Number(m.live_combined_px || 0),
        premiumUsd: isFuture ? 0 : lots * avgEntry * cv,
        marginUsd: baseMarginUsd,
        baseMarginPerLot,
        estFeePerLot,
        reqMarginPerLot,
        reqMarginUsd,
        availBalance,
        totalCost: baseTotalCost * lotRatio,
        feeAdjustActive: !!(m.fee_adjust_active ?? cfg?.fee_adjust_pnl ?? false),
        shortOptMarginRoeActive: !!(m.short_option_margin_roe_active ?? (cfg?.side === "sell" && !isFuture && cfg?.short_option_margin_roe)),
        estRtFeeUsd: Number(m.est_rt_fee_usd || 0) * lotRatio,
        spot,
        futureAvgEntry: isFuture ? avgEntry : 0,
        futureLiveExit: futLiveExit,
        callAvgEntry,
        putAvgEntry,
        callLiveExit,
        putLiveExit,
        exitBasis,
        callMark: hasCall ? Number(q.call_mark || q.call_ltp || 0) : 0,
        putMark: hasPut ? Number(q.put_mark || q.put_ltp || 0) : 0,
        greeks: {
          available: gAvail,
          call_delta: hasCall ? Number(g.call_delta ?? cg.delta ?? 0) : 0,
          put_delta: hasPut ? Number(g.put_delta ?? pg.delta ?? 0) : 0,
          call_gamma: hasCall ? Number(g.call_gamma ?? cg.gamma ?? 0) : 0,
          put_gamma: hasPut ? Number(g.put_gamma ?? pg.gamma ?? 0) : 0,
          call_theta: hasCall ? Number(g.call_theta ?? cg.theta ?? 0) : 0,
          put_theta: hasPut ? Number(g.put_theta ?? pg.theta ?? 0) : 0,
          call_vega: hasCall ? Number(g.call_vega ?? cg.vega ?? 0) : 0,
          put_vega: hasPut ? Number(g.put_vega ?? pg.vega ?? 0) : 0,
        },
      };
    }

    // IDLE Pre-Entry Preview using Panel 1 selected leg(s) or perpetual future
    const legs = getSelectedOptionLegs();
    const st = state.opt.strategyType || "straddle";
    const isFuture = optIsFuture(st);
    if (optIsMultiLeg(st) && legs.isMultiLeg && (legs.multiLegs || []).length >= 2) {
      const nTranches = Math.max(1, Math.min(10, Math.round(Number(document.getElementById("optMaxTranches")?.value || 3))));
      const defaultLots = legs.costPerLot > 0 ? Math.max(1, Math.floor(((availBalance / nTranches) * 0.99) / legs.costPerLot)) : 1;
      const lots = resolveEffectiveLots(defaultLots);
      const baseMarginPerLot = Number(legs.costPerLot || 0);
      const estFeePerLot = Number(legs.estFeePerLot || 0);
      const reqMarginPerLot = Number(legs.reqPerLot || (baseMarginPerLot * 1.02 + estFeePerLot));
      const baseMarginUsd = lots * baseMarginPerLot;
      const reqMarginUsd = lots * reqMarginPerLot;
      const mLegs = legs.multiLegs.map((l) => ({
        id: l.id,
        role: l.role,
        label: l.label,
        symbol: l.symbol,
        strike: Number(l.strike || parseStrikeFromSymbol(l.symbol) || 0),
        side: l.side,
        qty_mult: Math.max(1, Number(l.qty_mult || 1)),
        entryPx: Number(l.entryPx || 0),
        exitPx: Number(l.exitPx || l.entryPx || 0),
        markPx: Number(l.markPx || l.entryPx || 0),
        greeks: l.greeks || {},
      }));
      return {
        isPreview: true,
        isFuture: false,
        isMultiLeg: true,
        hasCall: mLegs.some((l) => l.role === "call"),
        hasPut: mLegs.some((l) => l.role === "put"),
        isSingleLeg: false,
        legs: mLegs,
        titleTag: "PRE-ENTRY PREVIEW (T1 ESTIMATE)",
        mode: state.execMode,
        side: state.opt.side || "buy",
        leverage: Math.max(1, Number(legs.lev || state.opt.leverage || 100)),
        strategyType: st,
        underlying: state.opt.underlying || "BTC",
        expiryBucket: state.opt.expiryBucket || "",
        settlementTime: state.opt.settlementTime || legs.spec?.settlement_time || "",
        cv: legs.cv,
        defaultLots,
        lots,
        scale: lots * legs.cv,
        avgEntry: Number(legs.combEntry || 0),
        liveComb: Number(legs.combExit || legs.combEntry || 0),
        premiumUsd: lots * Number(legs.combEntry || 0) * legs.cv,
        marginUsd: baseMarginUsd,
        baseMarginPerLot,
        estFeePerLot,
        reqMarginPerLot,
        reqMarginUsd,
        availBalance,
        totalCost: baseMarginUsd,
        feeAdjustActive: false,
        shortOptMarginRoeActive: true,
        estRtFeeUsd: 0,
        spot: Number(legs.spot || mLegs[0]?.strike || 0),
        exitBasis: legs.ps === "ltp" ? "LTP" : "EXIT",
        greeks: { available: mLegs.every((l) => l.greeks && l.greeks.delta !== undefined && l.greeks.delta !== null) },
      };
    }
    const hasCall = optHasCall(st);
    const hasPut = optHasPut(st);
    const isSingleLeg = optIsSingleLeg(st);
    const nTranches = Math.max(1, Math.min(10, Math.round(Number(document.getElementById("optMaxTranches")?.value || 3))));
    const defaultLots = legs.costPerLot > 0 ? Math.max(1, Math.floor(((availBalance / nTranches) * 0.99) / legs.costPerLot)) : 1;
    const lots = resolveEffectiveLots(defaultLots);
    const callStrike = hasCall ? Number(legs.call?.strike || parseStrikeFromSymbol(legs.call?.symbol) || 0) : 0;
    const putStrike = hasPut ? Number(legs.put?.strike || parseStrikeFromSymbol(legs.put?.symbol) || 0) : 0;
    const cg = hasCall ? (legs.call?.greeks || {}) : {};
    const pg = hasPut ? (legs.put?.greeks || {}) : {};
    const gAvail = isFuture ? true : (!hasCall || (cg.delta !== undefined && cg.delta !== null)) && (!hasPut || (pg.delta !== undefined && pg.delta !== null));
    const lev = isFuture || state.opt.side === "sell" ? Math.max(1, Number(legs.lev || state.opt.leverage || 100)) : 1;
    const baseMarginPerLot = isFuture
      ? (Number(legs.combEntry || 0) * legs.cv) / lev
      : state.opt.side === "sell"
      ? Number(legs.costPerLot || 0)
      : Number(legs.combEntry || 0) * legs.cv;
    const estFeePerLot = Number(legs.estFeePerLot || 0);
    const reqMarginPerLot = Number(legs.reqPerLot || (baseMarginPerLot * 1.02 + estFeePerLot));
    const baseMarginUsd = lots * baseMarginPerLot;
    const reqMarginUsd = lots * reqMarginPerLot;
    return {
      isPreview: true,
      isFuture,
      hasCall,
      hasPut,
      isSingleLeg,
      titleTag: "PRE-ENTRY PREVIEW (T1 ESTIMATE)",
      mode: state.execMode,
      side: state.opt.side || "buy",
      leverage: lev,
      strategyType: st,
      underlying: state.opt.underlying || "BTC",
      expiryBucket: isFuture ? "perp" : (state.opt.expiryBucket || ""),
      settlementTime: isFuture ? "" : (state.opt.settlementTime || legs.spec?.settlement_time || ""),
      futureSymbol: isFuture ? (legs.future?.symbol || `${state.opt.underlying || "BTC"}USD`) : "",
      callSymbol: hasCall ? (legs.call?.symbol || "--") : "",
      putSymbol: hasPut ? (legs.put?.symbol || "--") : "",
      callStrike,
      putStrike,
      cv: legs.cv,
      defaultLots,
      lots,
      scale: lots * legs.cv,
      avgEntry: Number(legs.combEntry || 0),
      liveComb: Number(legs.combExit || legs.combEntry || 0),
      premiumUsd: isFuture ? 0 : lots * Number(legs.combEntry || 0) * legs.cv,
      marginUsd: baseMarginUsd,
      baseMarginPerLot,
      estFeePerLot,
      reqMarginPerLot,
      reqMarginUsd,
      availBalance,
      totalCost: (() => {
        const prem = lots * Number(legs.combEntry || 0) * legs.cv;
        const useShortRoe = state.opt.side === "sell" && !isFuture && !!document.getElementById("optShortOptMarginRoe")?.checked;
        return isFuture || useShortRoe ? baseMarginUsd : prem;
      })(),
      feeAdjustActive: false,
      shortOptMarginRoeActive: state.opt.side === "sell" && !isFuture && !!document.getElementById("optShortOptMarginRoe")?.checked,
      estRtFeeUsd: 0,
      spot: Number(legs.spot || (isFuture ? legs.combEntry : (callStrike || putStrike || 0))),
      futureAvgEntry: isFuture ? Number(legs.fPx || legs.combEntry || 0) : 0,
      futureLiveExit: isFuture ? Number(legs.fExitPx || legs.combExit || legs.combEntry || 0) : 0,
      callAvgEntry: hasCall ? Number(legs.cPx || 0) : 0,
      putAvgEntry: hasPut ? Number(legs.pPx || 0) : 0,
      callLiveExit: hasCall ? Number(legs.cExitPx || legs.cPx || 0) : 0,
      putLiveExit: hasPut ? Number(legs.pExitPx || legs.pPx || 0) : 0,
      exitBasis: legs.ps === "ltp" ? "LTP" : state.opt.side === "buy" ? "BID" : "ASK",
      callMark: hasCall ? Number(legs.call?.mark || legs.call?.close || 0) : 0,
      putMark: hasPut ? Number(legs.put?.mark || legs.put?.close || 0) : 0,
      greeks: {
        available: gAvail,
        call_delta: hasCall ? Number(cg.delta ?? 0) : 0,
        put_delta: hasPut ? Number(pg.delta ?? 0) : 0,
        call_gamma: hasCall ? Number(cg.gamma ?? 0) : 0,
        put_gamma: hasPut ? Number(pg.gamma ?? 0) : 0,
        call_theta: hasCall ? Number(cg.theta ?? 0) : 0,
        put_theta: hasPut ? Number(pg.theta ?? 0) : 0,
        call_vega: hasCall ? Number(cg.vega ?? 0) : 0,
        put_vega: hasPut ? Number(pg.vega ?? 0) : 0,
      },
    };
  }

  function setOptionsAnalyticsTab(tab) {
    const t = tab === "greeks" ? "greeks" : "pnl";
    state.opt.analyticsTab = t;
    document.querySelectorAll("[data-an-tab]").forEach((b) => {
      b.classList.toggle("active", b.dataset.anTab === t);
    });
    document.getElementById("optAnPanePnl")?.classList.toggle("hidden", t !== "pnl");
    document.getElementById("optAnPaneGreeks")?.classList.toggle("hidden", t !== "greeks");
    const noteEl = document.getElementById("optAnTabNote");
    if (noteEl) {
      noteEl.textContent = t === "pnl" ? "Live leg-by-leg Entry vs Exit P&L" : "Consolidated Strategy Greeks & Leg Breakdown";
    }
  }

  function openOptionsAnalyticsModal(mode = "active") {
    state.opt.analyticsMode = mode === "preview" ? "preview" : "active";
    state.opt.analyticsLotsMult = null;
    openModal("modalOptAnalytics");
    setOptionsAnalyticsTab(state.opt.analyticsTab || "pnl");
    renderOptionsAnalyticsModal();
  }

  function syncOptionsAnalyticsSizingBar(model) {
    const bar = document.getElementById("optAnSizingBar");
    if (bar) {
      bar.classList.toggle("hidden", !model.isPreview);
    }
    if (!model.isPreview) return;
    const inp = document.getElementById("optAnLotsMult");
    if (inp && document.activeElement !== inp) {
      inp.value = String(model.lots);
    }
    const resetBtn = document.getElementById("btnOptAnLotsReset");
    if (resetBtn) {
      const defTag = model.isPreview ? "T1" : "LIVE";
      resetBtn.textContent = `${defTag} (${model.defaultLots}x)`;
      resetBtn.classList.toggle("active", model.lots === model.defaultLots && state.opt.analyticsLotsMult === null);
    }
    document.querySelectorAll("#optAnLotsPresets [data-an-lots]").forEach((btn) => {
      const val = Number(btn.dataset.anLots);
      btn.classList.toggle("active", model.lots === val && !(state.opt.analyticsLotsMult === null && model.lots === model.defaultLots));
    });
    const sumEl = document.getElementById("optAnLegsLotsSummary");
    if (sumEl) {
      const scaleStr = model.scale.toFixed(4).replace(/\.?0+$/, "");
      if (model.isMultiLeg && Array.isArray(model.legs) && model.legs.length >= 2) {
        const legCounts = model.legs.map((l) => `${l.side === "buy" ? "+" : "-"}${model.lots * l.qty_mult}`).join(" / ");
        sumEl.textContent = `${model.legs.length} legs (${legCounts}) · ${scaleStr} ${model.underlying}`;
      } else if (model.isSingleLeg) {
        sumEl.textContent = `${model.lots} lot${model.lots === 1 ? "" : "s"} · ${scaleStr} ${model.underlying}`;
      } else {
        sumEl.textContent = `${model.lots} lot${model.lots === 1 ? "" : "s"}/leg · ${scaleStr} ${model.underlying}`;
      }
    }
    const reqEl = document.getElementById("optAnReqMargin");
    const metaEl = document.getElementById("optAnReqMarginMeta");
    const fmtUsd = (v) => (Math.abs(v) < 1 && v !== 0 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`);
    const reqUsd = Number(model.reqMarginUsd || 0);
    const baseUsd = Number(model.marginUsd || 0);
    const bufUsd = Math.max(0, reqUsd - baseUsd);
    const avail = Number(model.availBalance || 0);
    if (reqEl) {
      reqEl.textContent = reqUsd > 0 ? fmtUsd(reqUsd) : "--";
      reqEl.className = `opt-kpi-val ${reqUsd > 0 && avail > 0 ? (reqUsd <= avail ? "green" : "red") : "amber"}`;
    }
    if (metaEl) {
      if (reqUsd > 0) {
        const statusHtml =
          avail > 0
            ? reqUsd <= avail
              ? `<span class="ok">Avail $${avail.toFixed(2)} ✓</span>`
              : `<span class="shortfall">Shortfall $${(reqUsd - avail).toFixed(2)}</span>`
            : `<span>Avail --</span>`;
        metaEl.innerHTML = `Base ${fmtUsd(baseUsd)} + Fee/Buf ${fmtUsd(bufUsd)} · ${statusHtml}`;
      } else {
        metaEl.textContent = "Waiting for live quote...";
      }
    }
  }

  function renderOptionsAnalyticsModal() {
    const model = getOptionsAnalyticsModel();
    state.opt.analyticsModel = model;
    syncOptionsAnalyticsSizingBar(model);

    const subEl = document.getElementById("optAnalyticsSubbar");
    const beLowEl = document.getElementById("optAnBeLow");
    const beHighEl = document.getElementById("optAnBeHigh");
    const beRangeEl = document.getElementById("optAnBeRange");
    const popEl = document.getElementById("optAnPop");
    const maxProfEl = document.getElementById("optAnMaxProfit");
    const maxLossEl = document.getElementById("optAnMaxLoss");
    const dteEl = document.getElementById("optAnDte");
    const ivEl = document.getElementById("optAnIv");

    const { callStrike, putStrike, avgEntry, spot, side, scale, totalCost, lots, underlying, hasCall, hasPut, isSingleLeg, isFuture, leverage } = model;

    if (model.isMultiLeg && Array.isArray(model.legs) && model.legs.length >= 2) {
      let dteHours = 0;
      let dteText = "--";
      if (model.settlementTime) {
        const expMs = Date.parse(model.settlementTime);
        if (isFinite(expMs)) {
          dteHours = Math.max(0, (expMs - Date.now()) / 3600000);
          dteText = dteHours >= 48 ? `${Math.floor(dteHours / 24)}d ${Math.round(dteHours % 24)}h` : `${dteHours.toFixed(1)}h`;
        }
      }
      const dteYears = Math.max(1 / 525600, dteHours / 8760);
      model.dteYears = dteYears;
      const refSpot = spot > 0 ? spot : model.legs[0].strike;
      // Exact net cashflow per 1 unit at entry (+ = credit received, - = debit paid)
      const netCash0 = model.legs.reduce((acc, l) => acc + (l.side === "sell" ? 1 : -1) * l.qty_mult * l.entryPx, 0);
      const mlExpiryPnl = (S) =>
        (netCash0 + model.legs.reduce((acc, l) => {
          const intr = l.role === "call" ? Math.max(0, S - l.strike) : Math.max(0, l.strike - S);
          return acc + (l.side === "buy" ? 1 : -1) * l.qty_mult * intr;
        }, 0)) * scale;
      // Compute exact IVs per leg
      const legIvs = model.legs.map((l) => inferImpliedVol(refSpot, l.strike, dteYears, l.markPx || l.entryPx, l.role === "call"));
      model.legIvs = legIvs;
      const avgIv = legIvs.reduce((a, b) => a + b, 0) / legIvs.length;
      const mlT0Pnl = (S) =>
        (netCash0 + model.legs.reduce((acc, l, idx) => {
          const val = bsOptionPrice(S, l.strike, dteYears, legIvs[idx], l.role === "call");
          return acc + (l.side === "buy" ? 1 : -1) * l.qty_mult * val;
        }, 0)) * scale;
      model.mlExpiryPnl = mlExpiryPnl;
      model.mlT0Pnl = mlT0Pnl;
      // Kink points: 0, sorted unique strikes, far upper bound -> exact Max Profit / Max Loss / Breakevens
      const kinks = Array.from(new Set([0, ...model.legs.map((l) => l.strike).filter((k) => k > 0), Math.max(refSpot * 5, ...model.legs.map((l) => l.strike * 3))])).sort((a, b) => a - b);
      const upperSlope = model.legs.reduce((acc, l) => acc + (l.role === "call" ? (l.side === "buy" ? 1 : -1) * l.qty_mult : 0), 0);
      let minPnl = Infinity, maxPnl = -Infinity;
      const bes = [];
      for (let i = 0; i < kinks.length; i++) {
        const p = mlExpiryPnl(kinks[i]);
        if (p < minPnl) minPnl = p;
        if (p > maxPnl) maxPnl = p;
        if (i > 0) {
          const p0 = mlExpiryPnl(kinks[i - 1]);
          if ((p0 < 0 && p > 0) || (p0 > 0 && p < 0)) {
            const frac = -p0 / (p - p0);
            bes.push(kinks[i - 1] + frac * (kinks[i] - kinks[i - 1]));
          }
        }
      }
      model.bes = bes;
      // Exact Log-Normal PoP over all positive-payoff intervals
      let popVal = 0;
      if (refSpot > 0 && avgIv > 0 && dteYears > 0) {
        const volSqrtT = avgIv * Math.sqrt(dteYears);
        const cdfLog = (sVal) => (sVal <= 0 ? 0 : normCdf((Math.log(sVal / refSpot) + 0.5 * avgIv * avgIv * dteYears) / volSqrtT));
        const pts = Array.from(new Set([0, ...kinks, ...bes])).sort((a, b) => a - b);
        for (let i = 1; i < pts.length; i++) {
          const mid = 0.5 * (pts[i - 1] + pts[i]);
          if (mlExpiryPnl(mid) > 0) {
            popVal += cdfLog(pts[i]) - cdfLog(pts[i - 1]);
          }
        }
      }
      const popPct = Math.max(0, Math.min(99.9, popVal * 100));
      const fmtS = (v) => `${v >= 0 ? "+" : ""}${v.toFixed(1)}%`;
      const legsStr = model.legs
        .map((l) => `<span class="${l.side === "buy" ? "green" : "red"}"><strong>${l.side === "buy" ? "+" : "-"}${lots * l.qty_mult}</strong> ${l.symbol}</span>`)
        .join(" ");
      if (subEl) {
        subEl.innerHTML =
          `<span>${optDirBadgeHtml(side, model.strategyType)} <strong class="amber">${model.titleTag}</strong> · ${model.mode.toUpperCase()} · ${legsStr} · ${leverage}x</span>` +
          `<span>SPOT: <strong class="amber">$${spot.toLocaleString(undefined, { maximumFractionDigits: 1 })}</strong> · NET ${side === "sell" ? "CREDIT" : "DEBIT"}: <strong>${avgEntry >= 0 ? "+" : "-"}$${Math.abs(avgEntry).toFixed(2)}</strong> · ${lots} LOT${lots === 1 ? "" : "S"}</span>`;
      }
      const beLowElLbl = document.getElementById("optAnBeLowLbl");
      const beHighElLbl = document.getElementById("optAnBeHighLbl");
      const beRngLbl = document.getElementById("optAnBeRangeLbl");
      const ivLbl = document.getElementById("optAnIvLbl");
      if (beLowElLbl) beLowElLbl.textContent = bes.length > 1 ? "LOWER BREAKEVEN" : "BREAKEVEN";
      if (beHighElLbl) beHighElLbl.textContent = bes.length > 1 ? "UPPER BREAKEVEN" : "SECOND BE";
      if (beRngLbl) beRngLbl.textContent = bes.length > 1 ? "PROFIT ZONE" : "MARGIN BASIS";
      if (ivLbl) ivLbl.textContent = "IMPLIED VOL (AVG)";
      if (beLowEl) beLowEl.textContent = bes.length ? `$${bes[0].toLocaleString(undefined, { maximumFractionDigits: 0 })} (${fmtS(((bes[0] - spot) / spot) * 100)})` : "--";
      if (beHighEl) beHighEl.textContent = bes.length > 1 ? `$${bes[bes.length - 1].toLocaleString(undefined, { maximumFractionDigits: 0 })} (${fmtS(((bes[bes.length - 1] - spot) / spot) * 100)})` : "--";
      if (beRangeEl) beRangeEl.textContent = bes.length > 1 ? `$${Math.round(bes[bes.length - 1] - bes[0]).toLocaleString()} (${(((bes[bes.length - 1] - bes[0]) / spot) * 100).toFixed(1)}%)` : `$${totalCost.toFixed(2)}`;
      if (popEl) { popEl.textContent = `${popPct.toFixed(1)}%`; popEl.className = `opt-kpi-val ${popPct >= 50 ? "green" : popPct >= 35 ? "amber" : "red"}`; }
      const unlimUp = upperSlope > 0;
      const unlimUpLoss = upperSlope < 0;
      if (maxProfEl) maxProfEl.textContent = unlimUp ? "UNLIMITED" : `${maxPnl >= 0 ? "+" : "-"}$${Math.abs(maxPnl).toFixed(2)}`;
      if (maxLossEl) maxLossEl.textContent = unlimUpLoss ? "UNLIMITED" : `${minPnl >= 0 ? "+" : "-"}$${Math.abs(minPnl).toFixed(2)}`;
      if (dteEl) dteEl.textContent = dteText;
      if (ivEl) ivEl.textContent = avgIv > 0 && isFinite(avgIv) ? `${(avgIv * 100).toFixed(1)}%` : "--";

      // Leg-wise PnL table
      const tbP = document.getElementById("tbodyOptAnalyticsPnl");
      if (tbP) {
        let totPnl = 0;
        const rows = model.legs.map((l) => {
          const sgn = l.side === "buy" ? 1 : -1;
          const lpnl = sgn * (l.exitPx - l.entryPx) * l.qty_mult * scale;
          totPnl += lpnl;
          const lcost = l.entryPx * l.qty_mult * scale;
          const lpct = lcost > 0 ? (lpnl / lcost) * 100 : 0;
          const cls = lpnl > 0 ? "green" : lpnl < 0 ? "red" : "";
          const badge = `<span class="opt-leg-side-pill ${l.side}">${l.side === "buy" ? "+" : "-"}${l.qty_mult}</span>`;
          return `<tr>
            <td>${badge} <strong>${l.symbol}</strong></td>
            <td>${l.side.toUpperCase()} · ${lots * l.qty_mult} lot${lots * l.qty_mult === 1 ? "" : "s"}</td>
            <td class="num">$${l.entryPx.toFixed(2)}</td>
            <td class="num amber">$${l.exitPx.toFixed(2)}</td>
            <td class="num">$${lcost.toFixed(2)}</td>
            <td class="num ${cls}"><strong>${lpnl >= 0 ? "+" : "-"}$${Math.abs(lpnl).toFixed(2)}</strong></td>
            <td class="num ${cls}"><strong>${lpct >= 0 ? "+" : ""}${lpct.toFixed(1)}%</strong></td>
          </tr>`;
        });
        const roe = totalCost > 0 ? (totPnl / totalCost) * 100 : 0;
        const nCls = totPnl > 0 ? "green" : totPnl < 0 ? "red" : "";
        rows.push(`<tr class="opt-greeks-highlight">
          <td class="amber"><strong>NET ${optStrategyDisplayName(model.strategyType, side)}</strong></td>
          <td>MARGIN BASIS</td>
          <td class="num"><strong>${avgEntry >= 0 ? "+" : "-"}$${Math.abs(avgEntry).toFixed(2)}</strong></td>
          <td class="num amber"><strong>${model.liveComb >= 0 ? "+" : "-"}$${Math.abs(model.liveComb).toFixed(2)}</strong></td>
          <td class="num"><strong>$${totalCost.toFixed(2)}</strong></td>
          <td class="num ${nCls}"><strong>${totPnl >= 0 ? "+" : "-"}$${Math.abs(totPnl).toFixed(2)}</strong></td>
          <td class="num ${nCls}"><strong>${roe >= 0 ? "+" : ""}${roe.toFixed(2)}% ROE</strong></td>
        </tr>`);
        tbP.innerHTML = rows.join("");
      }
      // Greeks table
      const tbG = document.getElementById("tbodyOptAnalyticsGreeks");
      if (tbG) {
        let uD = 0, uG = 0, uT = 0, uV = 0;
        const fS = (v, d) => `${v >= 0 ? "+" : ""}${v.toFixed(d)}`;
        const fU = (v) => `${v >= 0 ? "+" : "-"}$${Math.abs(v).toFixed(2)}`;
        const cOf = (v) => (v > 0 ? "green" : v < 0 ? "red" : "");
        const rows = model.legs.map((l) => {
          const sgn = l.side === "buy" ? 1 : -1;
          const m = sgn * l.qty_mult;
          const d = m * Number(l.greeks?.delta || 0);
          const gm = m * Number(l.greeks?.gamma || 0);
          const th = m * Number(l.greeks?.theta || 0);
          const vg = m * Number(l.greeks?.vega || 0);
          uD += d; uG += gm; uT += th; uV += vg;
          return `<tr>
            <td><span class="opt-leg-side-pill ${l.side}">${l.side === "buy" ? "+" : "-"}${l.qty_mult}</span> ${l.symbol}</td>
            <td class="num ${cOf(d)}">${fS(d, 4)}</td>
            <td class="num ${cOf(gm)}">${fS(gm, 6)}</td>
            <td class="num ${cOf(th)}">${fU(th)}/d</td>
            <td class="num ${cOf(vg)}">${fU(vg)}</td>
          </tr>`;
        });
        rows.push(`<tr class="opt-greeks-highlight">
          <td class="amber"><strong>NET POSITION (${lots} LOT${lots === 1 ? "" : "S"} · ${scale.toFixed(4).replace(/\.?0+$/, "")} ${underlying})</strong></td>
          <td class="num ${cOf(uD * scale)}"><strong>${fS(uD * scale, 5)} ${underlying}</strong></td>
          <td class="num ${cOf(uG * scale)}"><strong>${uG * scale >= 0 ? "+" : ""}${(uG * scale).toExponential(2)}</strong></td>
          <td class="num ${cOf(uT * scale)}"><strong>${fU(uT * scale)}/day</strong></td>
          <td class="num ${cOf(uV * scale)}"><strong>${fU(uV * scale)} /1% IV</strong></td>
        </tr>`);
        tbG.innerHTML = rows.join("");
      }
      requestAnimationFrame(() => drawOptionsPayoffChart(model, null));
      return;
    }
    const beLow = isFuture ? avgEntry : (hasPut && putStrike > 0 && avgEntry > 0 ? Math.max(0, putStrike - avgEntry) : 0);
    const beHigh = isFuture ? avgEntry : (hasCall && callStrike > 0 && avgEntry > 0 ? callStrike + avgEntry : 0);
    const beLowPct = spot > 0 && beLow > 0 ? ((beLow - spot) / spot) * 100 : 0;
    const beHighPct = spot > 0 && beHigh > 0 ? ((beHigh - spot) / spot) * 100 : 0;
    const beRange = !isSingleLeg && beHigh > beLow ? beHigh - beLow : 0;
    const beRangePct = spot > 0 && beRange > 0 ? (beRange / spot) * 100 : 0;
    const fmtSignedPct = (v) => `${v >= 0 ? "+" : ""}${v.toFixed(1)}%`;

    // DTE calculation (1-minute floor for accurate short-DTE Black-Scholes curves)
    let dteHours = 0;
    let dteText = isFuture ? "PERP" : "--";
    if (!isFuture && model.settlementTime) {
      const expMs = Date.parse(model.settlementTime);
      if (isFinite(expMs)) {
        dteHours = Math.max(0, (expMs - Date.now()) / 3600000);
        if (dteHours >= 48) {
          const days = Math.floor(dteHours / 24);
          const hrs = Math.round(dteHours % 24);
          dteText = `${days}d ${hrs}h`;
        } else {
          dteText = `${dteHours.toFixed(1)}h`;
        }
      }
    }
    model.beLow = beLow;
    model.beHigh = beHigh;
    model.dteYears = isFuture ? 0 : Math.max(1 / 525600, dteHours / 8760);

    // Risk-Neutral Black-Scholes Probability of Profit (POP) at expiry using inferred Call/Put IV
    const refSpot = spot > 0 ? spot : isFuture ? avgEntry : (hasCall && hasPut ? 0.5 * (callStrike + putStrike) : callStrike || putStrike);
    const cPxRef = model.callMark || model.callLiveExit || model.callAvgEntry || (hasCall && hasPut ? avgEntry * 0.5 : avgEntry);
    const pPxRef = model.putMark || model.putLiveExit || model.putAvgEntry || (hasCall && hasPut ? avgEntry * 0.5 : avgEntry);
    const ivCall = !isFuture && hasCall ? inferImpliedVol(refSpot, callStrike, model.dteYears, cPxRef, true) : 0;
    const ivPut = !isFuture && hasPut ? inferImpliedVol(refSpot, putStrike, model.dteYears, pPxRef, false) : 0;
    const avgIv = !isFuture ? (hasCall && hasPut ? 0.5 * (ivCall + ivPut) : hasCall ? ivCall : ivPut) : 0;
    model.ivCall = ivCall;
    model.ivPut = ivPut;
    let popPct = isFuture ? 50.0 : null;
    if (!isFuture && refSpot > 0 && avgIv > 0 && model.dteYears > 0) {
      const volSqrtT = avgIv * Math.sqrt(model.dteYears);
      const d2Of = (K) => (Math.log(refSpot / K) - 0.5 * avgIv * avgIv * model.dteYears) / volSqrtT;
      if (hasCall && hasPut && beHigh > 0) {
        const pAboveHigh = normCdf(d2Of(beHigh));
        const pBelowLow = beLow > 0 ? normCdf(-d2Of(beLow)) : 0;
        const rawPop = side === "sell" ? 1 - pBelowLow - pAboveHigh : pBelowLow + pAboveHigh;
        popPct = Math.max(0, Math.min(99.9, rawPop * 100));
      } else if (hasCall && beHigh > 0) {
        const pAboveHigh = normCdf(d2Of(beHigh));
        popPct = Math.max(0, Math.min(99.9, (side === "buy" ? pAboveHigh : 1 - pAboveHigh) * 100));
      } else if (hasPut && beLow > 0) {
        const pBelowLow = normCdf(-d2Of(beLow));
        popPct = Math.max(0, Math.min(99.9, (side === "buy" ? pBelowLow : 1 - pBelowLow) * 100));
      }
    }

    if (subEl) {
      const levTag = isFuture || side === "sell" ? ` · ${leverage}x` : "";
      const legsHtml = isFuture
        ? `<strong class="amber">${model.futureSymbol}</strong>`
        : [
            hasCall ? `<strong class="green">${model.callSymbol}</strong>` : "",
            hasPut ? `<strong class="red">${model.putSymbol}</strong>` : "",
          ].filter(Boolean).join(" + ");
      const basisLbl = isSingleLeg ? "AVG ENTRY" : "AVG SPREAD";
      subEl.innerHTML =
        `<span>${optDirBadgeHtml(side, model.strategyType)} <strong class="amber">${model.titleTag}</strong> · ${model.mode.toUpperCase()} · ${legsHtml}${levTag}</span>` +
        `<span>SPOT: <strong class="amber">$${spot.toLocaleString(undefined, { maximumFractionDigits: 1 })}</strong> · ${basisLbl}: <strong>$${avgEntry.toFixed(2)}</strong> · SIZE: <strong>${lots} LOT${lots === 1 ? "" : "S"} (${scale.toFixed(4).replace(/\.?0+$/, "")} ${underlying})</strong></span>`;
    }

    const beLowLbl = document.getElementById("optAnBeLowLbl");
    const beHighLbl = document.getElementById("optAnBeHighLbl");
    const beRangeLbl = document.getElementById("optAnBeRangeLbl");
    const ivLbl = document.getElementById("optAnIvLbl");
    if (beLowLbl) beLowLbl.textContent = isFuture ? "BREAKEVEN (ENTRY)" : isSingleLeg && hasPut ? "BREAKEVEN (BE-)" : "LOWER BREAKEVEN (BE-)";
    if (beHighLbl) beHighLbl.textContent = isFuture ? "EST. LIQ PRICE" : isSingleLeg && hasCall ? "BREAKEVEN (BE+)" : "UPPER BREAKEVEN (BE+)";
    if (beRangeLbl) beRangeLbl.textContent = isSingleLeg ? "DIST TO BREAKEVEN" : "BREAKEVEN RANGE";
    if (ivLbl) ivLbl.textContent = isFuture ? "LEVERAGE" : isSingleLeg ? "IMPLIED VOL (IV)" : "IMPLIED VOL (AVG IV)";

    if (isFuture) {
      const estLiq = avgEntry > 0 && leverage > 1 ? Math.max(0, side === "buy" ? avgEntry * (1 - 0.9 / leverage) : avgEntry * (1 + 0.9 / leverage)) : 0;
      model.estLiq = estLiq;
      if (beLowEl) beLowEl.textContent = avgEntry > 0 ? `$${avgEntry.toLocaleString(undefined, { maximumFractionDigits: 1 })} (${fmtSignedPct(beLowPct)})` : "--";
      if (beHighEl) beHighEl.textContent = estLiq > 0 ? `$${estLiq.toLocaleString(undefined, { maximumFractionDigits: 1 })}` : "NONE (1x)";
    } else {
      model.estLiq = 0;
      if (beLowEl) beLowEl.textContent = hasPut && beLow > 0 ? `$${beLow.toLocaleString(undefined, { maximumFractionDigits: 1 })} (${fmtSignedPct(beLowPct)})` : "--";
      if (beHighEl) beHighEl.textContent = hasCall && beHigh > 0 ? `$${beHigh.toLocaleString(undefined, { maximumFractionDigits: 1 })} (${fmtSignedPct(beHighPct)})` : "--";
    }
    if (beRangeEl) {
      if (isSingleLeg) {
        const refBe = isFuture ? avgEntry : (hasCall ? beHigh : beLow);
        if (spot > 0 && refBe > 0) {
          const dist = Math.abs(refBe - spot);
          const distPct = (dist / spot) * 100;
          beRangeEl.textContent = `$${dist.toLocaleString(undefined, { maximumFractionDigits: 0 })} (${distPct.toFixed(1)}%)`;
        } else {
          beRangeEl.textContent = "--";
        }
      } else {
        beRangeEl.textContent = beRange > 0 ? `$${beRange.toLocaleString(undefined, { maximumFractionDigits: 0 })} (${beRangePct.toFixed(1)}%)` : "--";
      }
    }
    if (popEl) {
      if (popPct !== null) {
        popEl.textContent = `${popPct.toFixed(1)}%`;
        popEl.className = `opt-kpi-val ${popPct >= 50 ? "green" : popPct >= 35 ? "amber" : "red"}`;
      } else {
        popEl.textContent = "--";
        popEl.className = "opt-kpi-val";
      }
    }
    const premUsd = isFuture ? 0 : Number(model.premiumUsd || (avgEntry * scale));
    const roeDenom = Number(model.totalCost || premUsd);
    const maxRoeTag =
      !isFuture && side === "sell" && model.shortOptMarginRoeActive && roeDenom > 0
        ? ` (+${((premUsd / roeDenom) * 100).toFixed(1)}% ROE)`
        : "";
    if (maxProfEl) {
      if (isFuture) {
        maxProfEl.textContent = side === "buy" ? "UNLIMITED" : `+$${(avgEntry * scale).toFixed(2)}`;
      } else if (isSingleLeg && hasPut) {
        const maxAtZero = Math.max(0, putStrike - avgEntry) * scale;
        maxProfEl.textContent = side === "buy" ? `+$${maxAtZero.toFixed(2)}` : `+$${premUsd.toFixed(2)}${maxRoeTag}`;
      } else {
        maxProfEl.textContent = side === "buy" ? "UNLIMITED" : `+$${premUsd.toFixed(2)}${maxRoeTag}`;
      }
    }
    if (maxLossEl) {
      if (isFuture) {
        maxLossEl.textContent = side === "buy" ? `-$${(avgEntry * scale).toFixed(2)}` : "UNLIMITED";
      } else if (isSingleLeg && hasPut) {
        const maxAtZero = Math.max(0, putStrike - avgEntry) * scale;
        maxLossEl.textContent = side === "buy" ? `-$${premUsd.toFixed(2)}` : `-$${maxAtZero.toFixed(2)}`;
      } else {
        maxLossEl.textContent = side === "buy" ? `-$${premUsd.toFixed(2)}` : "UNLIMITED";
      }
    }
    if (dteEl) dteEl.textContent = dteText;
    if (ivEl) ivEl.textContent = isFuture ? `${leverage}x` : (avgIv > 0 && isFinite(avgIv) ? `${(avgIv * 100).toFixed(1)}%` : "--");

    // Render Leg-Wise P&L Table
    const livePxHdr = document.getElementById("optAnLivePxHdr");
    if (livePxHdr) livePxHdr.textContent = `LIVE (${model.exitBasis || "EXIT"})`;
    const tbP = document.getElementById("tbodyOptAnalyticsPnl");
    if (tbP) {
      if (isFuture) {
        const fEnt = Number(model.futureAvgEntry || avgEntry || 0);
        const fExt = Number(model.futureLiveExit || fEnt);
        if (fEnt <= 0) {
          tbP.innerHTML = '<tr><td colspan="7" class="empty-td">Waiting for live futures quote...</td></tr>';
        } else {
          const sgn = side === "buy" ? 1 : -1;
          const mCost = (fEnt * scale) / Math.max(1, leverage);
          const fPnl = sgn * (fExt - fEnt) * scale;
          const fRoe = mCost > 0 ? (fPnl / mCost) * 100 : 0;
          const sideTag = side === "buy" ? '<span class="green">BUY</span>' : '<span class="red">SELL</span>';
          const cls = fPnl > 0 ? "green" : fPnl < 0 ? "red" : "";
          tbP.innerHTML = `
            <tr class="opt-greeks-highlight">
              <td><span class="opt-spec-badge fut">FUT</span> <strong>${model.futureSymbol}</strong></td>
              <td>${sideTag} · ${lots} lot${lots === 1 ? "" : "s"} (${leverage}x)</td>
              <td class="num">$${fEnt.toFixed(2)}</td>
              <td class="num amber">$${fExt.toFixed(2)}</td>
              <td class="num">$${mCost.toFixed(2)}</td>
              <td class="num ${cls}"><strong>${fPnl >= 0 ? "+" : "-"}$${Math.abs(fPnl).toFixed(2)}</strong></td>
              <td class="num ${cls}"><strong>${fRoe >= 0 ? "+" : ""}${fRoe.toFixed(2)}%</strong></td>
            </tr>`;
        }
      } else {
        const cEnt = hasCall ? Number(model.callAvgEntry || 0) : 0;
        const pEnt = hasPut ? Number(model.putAvgEntry || 0) : 0;
        const cExt = hasCall ? Number(model.callLiveExit || 0) : 0;
        const pExt = hasPut ? Number(model.putLiveExit || 0) : 0;
        if (cEnt <= 0 && pEnt <= 0) {
          tbP.innerHTML = '<tr><td colspan="7" class="empty-td">Waiting for live option quotes...</td></tr>';
        } else {
          const sgn = side === "buy" ? 1 : -1;
          const cCost = cEnt * scale;
          const pCost = pEnt * scale;
          const nCost = cCost + pCost;
          const cPnl = hasCall ? sgn * (cExt - cEnt) * scale : 0;
          const pPnl = hasPut ? sgn * (pExt - pEnt) * scale : 0;
          const nPnl = cPnl + pPnl;
          const cPct = cCost > 0 ? (cPnl / cCost) * 100 : 0;
          const pPct = pCost > 0 ? (pPnl / pCost) * 100 : 0;
          const nPct = nCost > 0 ? (nPnl / nCost) * 100 : 0;

          const sideTag = side === "buy" ? '<span class="green">BUY</span>' : '<span class="red">SELL</span>';
          const fPnl = (v) => `${v >= 0 ? "+" : "-"}$${Math.abs(v).toFixed(2)}`;
          const fPct = (v) => `${v >= 0 ? "+" : ""}${v.toFixed(2)}%`;
          const clsOf = (v) => (v > 0 ? "green" : v < 0 ? "red" : "");

          const rows = [];
          if (hasCall) {
            rows.push(`
            <tr>
              <td><span class="opt-spec-badge ce">CE</span> <strong>${model.callSymbol}</strong></td>
              <td>${sideTag} · ${lots} lot${lots === 1 ? "" : "s"}</td>
              <td class="num">$${cEnt.toFixed(2)}</td>
              <td class="num amber">$${cExt.toFixed(2)}</td>
              <td class="num">$${cCost.toFixed(2)}</td>
              <td class="num ${clsOf(cPnl)}"><strong>${fPnl(cPnl)}</strong></td>
              <td class="num ${clsOf(cPct)}"><strong>${fPct(cPct)}</strong></td>
            </tr>`);
          }
          if (hasPut) {
            rows.push(`
            <tr>
              <td><span class="opt-spec-badge pe">PE</span> <strong>${model.putSymbol}</strong></td>
              <td>${sideTag} · ${lots} lot${lots === 1 ? "" : "s"}</td>
              <td class="num">$${pEnt.toFixed(2)}</td>
              <td class="num amber">$${pExt.toFixed(2)}</td>
              <td class="num">$${pCost.toFixed(2)}</td>
              <td class="num ${clsOf(pPnl)}"><strong>${fPnl(pPnl)}</strong></td>
              <td class="num ${clsOf(pPct)}"><strong>${fPct(pPct)}</strong></td>
            </tr>`);
          }
          rows.push(`
            <tr class="opt-greeks-highlight">
              <td class="amber"><strong>${isSingleLeg ? "NET STRATEGY" : "NET COMBINED STRATEGY"}${model.isPreview ? " (EST.)" : ""}</strong></td>
              <td>${optDirBadgeHtml(side, model.strategyType)} · ${lots} lot${lots === 1 ? "" : "s"}</td>
              <td class="num"><strong>$${(cEnt + pEnt).toFixed(2)}</strong></td>
              <td class="num amber"><strong>$${(cExt + pExt).toFixed(2)}</strong></td>
              <td class="num"><strong>$${nCost.toFixed(2)}</strong></td>
              <td class="num ${clsOf(nPnl)}"><strong>${fPnl(nPnl)}</strong></td>
              <td class="num ${clsOf(nPct)}"><strong>${fPct(nPct)}</strong></td>
            </tr>`);
          const showLiveRecon =
            !model.isPreview && ((model.feeAdjustActive && model.estRtFeeUsd > 0) || model.shortOptMarginRoeActive);
          if (showLiveRecon) {
            const feeDed = model.feeAdjustActive ? Number(model.estRtFeeUsd || 0) : 0;
            const liveNetPnl = nPnl - feeDed;
            const liveBasis = roeDenom > 0 ? roeDenom : nCost;
            const liveNetPct = liveBasis > 0 ? (liveNetPnl / liveBasis) * 100 : 0;
            const reconTitle =
              model.feeAdjustActive && model.shortOptMarginRoeActive
                ? "NET LIVE (AFTER FEES · MARGIN ROE)"
                : model.shortOptMarginRoeActive
                ? "NET LIVE (MARGIN ROE)"
                : "NET LIVE (AFTER FEES)";
            const reconMeta =
              model.feeAdjustActive && feeDed > 0
                ? `Est. RT Fee+GST: -$${feeDed.toFixed(2)}`
                : "Posted Margin Basis";
            rows.push(`
            <tr class="opt-greeks-highlight">
              <td class="cyan"><strong>${reconTitle}</strong></td>
              <td style="color:var(--txt-dim); font-size:10px;">${reconMeta}</td>
              <td class="num">--</td>
              <td class="num">--</td>
              <td class="num"><strong>$${liveBasis.toFixed(2)}</strong></td>
              <td class="num ${clsOf(liveNetPnl)}"><strong>${fPnl(liveNetPnl)}</strong></td>
              <td class="num ${clsOf(liveNetPct)}"><strong>${fPct(liveNetPct)}</strong></td>
            </tr>`);
          }
          tbP.innerHTML = rows.join("");
        }
      }
    }

    // Render Consolidated Greeks Table
    const tbG = document.getElementById("tbodyOptAnalyticsGreeks");
    if (tbG) {
      if (isFuture) {
        const uD = side === "buy" ? 1 : -1;
        const posD = uD * scale;
        const cls = uD > 0 ? "green" : "red";
        tbG.innerHTML = `
          <tr>
            <td><span class="amber">FUTURE</span> · ${model.futureSymbol} <span style="color:var(--txt-muted);">(${side.toUpperCase()} · per 1 ${underlying})</span></td>
            <td class="num ${cls}">${uD > 0 ? "+" : ""}${uD.toFixed(4)}</td>
            <td class="num">0.000000</td>
            <td class="num">$0.00/d</td>
            <td class="num">$0.00</td>
          </tr>
          <tr class="opt-greeks-highlight">
            <td class="amber"><strong>NET POSITION (${lots} LOT${lots === 1 ? "" : "S"} · ${scale.toFixed(4).replace(/\.?0+$/, "")} ${underlying})</strong></td>
            <td class="num ${cls}"><strong>${posD >= 0 ? "+" : ""}${posD.toFixed(5)} ${underlying}</strong></td>
            <td class="num"><strong>0</strong></td>
            <td class="num"><strong>$0.00/day</strong></td>
            <td class="num"><strong>$0.00</strong></td>
          </tr>`;
      } else {
        const g = model.greeks;
        if (!g || !g.available) {
          tbG.innerHTML = '<tr><td colspan="5" class="empty-td">Waiting for live Delta Exchange option Greeks...</td></tr>';
        } else {
          const sgn = side === "buy" ? 1 : -1;
          const cD = hasCall ? sgn * g.call_delta : 0;
          const pD = hasPut ? sgn * g.put_delta : 0;
          const cG = hasCall ? sgn * g.call_gamma : 0;
          const pG = hasPut ? sgn * g.put_gamma : 0;
          const cT = hasCall ? sgn * g.call_theta : 0;
          const pT = hasPut ? sgn * g.put_theta : 0;
          const cV = hasCall ? sgn * g.call_vega : 0;
          const pV = hasPut ? sgn * g.put_vega : 0;

          const uD = cD + pD;
          const uG = cG + pG;
          const uT = cT + pT;
          const uV = cV + pV;

          const posD = uD * scale;
          const posG = uG * scale;
          const posT = uT * scale;
          const posV = uV * scale;

          const fS = (v, dec) => `${v >= 0 ? "+" : ""}${v.toFixed(dec)}`;
          const fUsd = (v, dec = 2) => `${v >= 0 ? "+" : "-"}$${Math.abs(v).toFixed(dec)}`;
          const clsOf = (v) => (v > 0 ? "green" : v < 0 ? "red" : "");

          const rows = [];
          if (hasCall) {
            rows.push(`
            <tr>
              <td><span class="green">CALL</span> · ${model.callSymbol} <span style="color:var(--txt-muted);">(${side.toUpperCase()} · per 1 ${underlying})</span></td>
              <td class="num ${clsOf(cD)}">${fS(cD, 4)}</td>
              <td class="num ${clsOf(cG)}">${fS(cG, 6)}</td>
              <td class="num ${clsOf(cT)}">${fUsd(cT, 2)}/d</td>
              <td class="num ${clsOf(cV)}">${fUsd(cV, 2)}</td>
            </tr>`);
          }
          if (hasPut) {
            rows.push(`
            <tr>
              <td><span class="red">PUT</span> · ${model.putSymbol} <span style="color:var(--txt-muted);">(${side.toUpperCase()} · per 1 ${underlying})</span></td>
              <td class="num ${clsOf(pD)}">${fS(pD, 4)}</td>
              <td class="num ${clsOf(pG)}">${fS(pG, 6)}</td>
              <td class="num ${clsOf(pT)}">${fUsd(pT, 2)}/d</td>
              <td class="num ${clsOf(pV)}">${fUsd(pV, 2)}</td>
            </tr>`);
          }
          rows.push(`
            <tr>
              <td><strong>NET STRATEGY (PER 1 ${underlying})</strong></td>
              <td class="num ${clsOf(uD)}"><strong>${fS(uD, 4)}</strong></td>
              <td class="num ${clsOf(uG)}"><strong>${fS(uG, 6)}</strong></td>
              <td class="num ${clsOf(uT)}"><strong>${fUsd(uT, 2)}/d</strong></td>
              <td class="num ${clsOf(uV)}"><strong>${fUsd(uV, 2)}</strong></td>
            </tr>
            <tr class="opt-greeks-highlight">
              <td class="amber"><strong>NET POSITION (${lots} LOT${lots === 1 ? "" : "S"} · ${scale.toFixed(4).replace(/\.?0+$/, "")} ${underlying})</strong></td>
              <td class="num ${clsOf(posD)}"><strong>${fS(posD, 5)} ${underlying}</strong></td>
              <td class="num ${clsOf(posG)}"><strong>${posG >= 0 ? "+" : ""}${posG.toExponential(2)}</strong></td>
              <td class="num ${clsOf(posT)}"><strong>${fUsd(posT, 2)}/day</strong></td>
              <td class="num ${clsOf(posV)}"><strong>${fUsd(posV, 2)} /1% IV</strong></td>
            </tr>`);
          tbG.innerHTML = rows.join("");
        }
      }
    }

    requestAnimationFrame(() => drawOptionsPayoffChart(model, null));
  }

  function drawOptionsPayoffChart(model, hoverPxX) {
    const canvas = document.getElementById("optPayoffCanvas");
    if (!canvas || !model) return;

    const wrap = canvas.parentElement;
    const W = wrap ? wrap.clientWidth : 880;
    const H = wrap ? wrap.clientHeight : 290;
    if (W <= 0 || H <= 0) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
      canvas.width = Math.round(W * dpr);
      canvas.height = Math.round(H * dpr);
    }

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);

    const { callStrike: Kc, putStrike: Kp, avgEntry: P, scale, side, spot, beLow, beHigh, dteYears, hasCall, hasPut, isFuture, estLiq } = model;
    const isMulti = !!(model.isMultiLeg && Array.isArray(model.legs) && model.legs.length >= 2 && typeof model.mlExpiryPnl === "function");
    const validOpt = isMulti || (!isFuture && P > 0 && (hasCall || hasPut) && (!hasCall || Kc > 0) && (!hasPut || Kp > 0));
    const validFut = !!isFuture && P > 0;
    if (!validOpt && !validFut) {
      ctx.fillStyle = "#7b8a9e";
      ctx.font = "11px 'IBM Plex Mono', monospace";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText("Waiting for live contract quote & entry price to render payoff...", W / 2, H / 2);
      return;
    }

    const padL = 68;
    const padR = 24;
    const padT = 26;
    const padB = 30;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const sign = side === "buy" ? 1 : -1;

    // Infer IVs first so X-axis adapts tightly to the actual expiry move (fixes squished 0 DTE & single-leg views)
    const refCenter = spot > 0 ? spot : isFuture ? P : hasCall && hasPut ? 0.5 * (Kc + Kp) : Kc || Kp;
    const cPxRef = model.callMark || model.callLiveExit || model.callAvgEntry || (hasCall && hasPut ? P * 0.5 : P);
    const pPxRef = model.putMark || model.putLiveExit || model.putAvgEntry || (hasCall && hasPut ? P * 0.5 : P);
    const ivCall = !isFuture && hasCall ? inferImpliedVol(refCenter, Kc, dteYears, cPxRef, true) : 0;
    const ivPut = !isFuture && hasPut ? inferImpliedVol(refCenter, Kp, dteYears, pPxRef, false) : 0;
    const avgIv = !isFuture ? (hasCall && hasPut ? 0.5 * (ivCall + ivPut) : hasCall ? ivCall : ivPut) : 0;

    // Adaptive X-axis domain spanning strike(s), breakeven(s), and 2.2-sigma expected move
    const sigmaMove = !isFuture && avgIv > 0 && dteYears > 0 ? refCenter * avgIv * Math.sqrt(dteYears) * 2.2 : refCenter * 0.04;
    let beDist = 0;
    if (isMulti && Array.isArray(model.bes)) {
      for (const b of model.bes) beDist = Math.max(beDist, Math.abs(b - refCenter));
    } else {
      if (hasCall && beHigh > 0) beDist = Math.max(beDist, Math.abs(beHigh - refCenter));
      if (hasPut && beLow > 0) beDist = Math.max(beDist, Math.abs(refCenter - beLow));
    }
    let strikeDist = 0;
    if (isMulti) {
      for (const l of model.legs) strikeDist = Math.max(strikeDist, Math.abs(l.strike - refCenter));
    } else {
      if (hasCall && Kc > 0) strikeDist = Math.max(strikeDist, Math.abs(Kc - refCenter));
      if (hasPut && Kp > 0) strikeDist = Math.max(strikeDist, Math.abs(Kp - refCenter));
    }
    const rawHalf = isFuture ? refCenter * 0.05 : Math.max(beDist * 1.9, strikeDist * 1.55, sigmaMove);
    const halfSpan = Math.max(refCenter * 0.035, Math.min(refCenter * 0.25, rawHalf));
    const minS = Math.max(0, refCenter - halfSpan);
    const maxS = refCenter + halfSpan;

    const expiryPnl = (S) =>
      isMulti
        ? model.mlExpiryPnl(S)
        : isFuture
        ? sign * (S - P) * scale
        : sign * ((hasCall ? Math.max(0, S - Kc) : 0) + (hasPut ? Math.max(0, Kp - S) : 0) - P) * scale;
    const t0Pnl = (S) =>
      isMulti
        ? model.mlT0Pnl(S)
        : isFuture
        ? expiryPnl(S)
        : sign *
          ((hasCall ? bsOptionPrice(S, Kc, dteYears, ivCall, true) : 0) +
            (hasPut ? bsOptionPrice(S, Kp, dteYears, ivPut, false) : 0) -
            P) *
          scale;

    // Build sorted, deduped X samples including exact critical points (strikes, breakevens, spot, entry)
    const sampleSet = [];
    const N = 160;
    for (let i = 0; i <= N; i++) {
      sampleSet.push(minS + (maxS - minS) * (i / N));
    }
    const criticals = isMulti ? [...model.legs.map((l) => l.strike), ...(model.bes || []), spot] : isFuture ? [P, spot, estLiq] : [Kc, Kp, beLow, beHigh, spot];
    for (const cVal of criticals) {
      if (typeof cVal === "number" && isFinite(cVal) && cVal > minS && cVal < maxS) {
        sampleSet.push(cVal);
      }
    }
    sampleSet.sort((a, b) => a - b);
    const xs = [];
    for (const sVal of sampleSet) {
      if (!xs.length || Math.abs(sVal - xs[xs.length - 1]) > (maxS - minS) * 1e-5) {
        xs.push(sVal);
      }
    }
    const expYs = xs.map(expiryPnl);
    const t0Ys = xs.map(t0Pnl);
    let minY = 0;
    let maxY = 0;
    for (let i = 0; i < xs.length; i++) {
      if (expYs[i] < minY) minY = expYs[i];
      if (expYs[i] > maxY) maxY = expYs[i];
      if (t0Ys[i] < minY) minY = t0Ys[i];
      if (t0Ys[i] > maxY) maxY = t0Ys[i];
    }
    const ySpan = Math.max(maxY - minY, 0.2);
    const yPad = Math.max(ySpan * 0.14, 0.15);
    minY -= yPad;
    maxY += yPad;

    const xOf = (S) => padL + ((S - minS) / Math.max(1e-6, maxS - minS)) * plotW;
    const yOf = (y) => padT + ((maxY - y) / Math.max(1e-9, maxY - minY)) * plotH;
    const yZero = yOf(0);

    // Subtle grid lines
    ctx.strokeStyle = "rgba(148, 163, 184, 0.13)";
    ctx.lineWidth = 1;
    ctx.font = "10px 'IBM Plex Mono', monospace";
    ctx.fillStyle = "#7b8a9e";
    const yTicks = 5;
    for (let i = 0; i <= yTicks; i++) {
      const yv = minY + (maxY - minY) * (i / yTicks);
      const py = yOf(yv);
      ctx.beginPath();
      ctx.moveTo(padL, py);
      ctx.lineTo(W - padR, py);
      ctx.stroke();
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      ctx.fillText(`${yv >= 0 ? "+" : "-"}$${Math.abs(yv).toFixed(2)}`, padL - 6, py);
    }
    const xTicks = 6;
    for (let i = 0; i <= xTicks; i++) {
      const sv = minS + (maxS - minS) * (i / xTicks);
      const px = xOf(sv);
      ctx.beginPath();
      ctx.moveTo(px, padT);
      ctx.lineTo(px, H - padB);
      ctx.stroke();
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      ctx.fillText(`$${Math.round(sv).toLocaleString()}`, px, H - padB + 6);
    }

    const traceCurve = (yArr) => {
      ctx.beginPath();
      for (let i = 0; i < xs.length; i++) {
        const px = xOf(xs[i]);
        const py = yOf(yArr[i]);
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      }
    };

    // Profit (green) & Loss (red) area fills + clipped razor-sharp stroke (zero color bleed at BE crossing!)
    ctx.save();
    ctx.beginPath();
    ctx.rect(padL, padT, plotW, Math.max(0, yZero - padT));
    ctx.clip();
    ctx.beginPath();
    ctx.moveTo(xOf(xs[0]), yZero);
    for (let i = 0; i < xs.length; i++) ctx.lineTo(xOf(xs[i]), yOf(expYs[i]));
    ctx.lineTo(xOf(xs[xs.length - 1]), yZero);
    ctx.closePath();
    ctx.fillStyle = "rgba(52, 211, 153, 0.14)";
    ctx.fill();
    traceCurve(expYs);
    ctx.strokeStyle = "#34d399";
    ctx.lineWidth = 2.2;
    ctx.stroke();
    ctx.restore();

    ctx.save();
    ctx.beginPath();
    ctx.rect(padL, yZero, plotW, Math.max(0, H - padB - yZero));
    ctx.clip();
    ctx.beginPath();
    ctx.moveTo(xOf(xs[0]), yZero);
    for (let i = 0; i < xs.length; i++) ctx.lineTo(xOf(xs[i]), yOf(expYs[i]));
    ctx.lineTo(xOf(xs[xs.length - 1]), yZero);
    ctx.closePath();
    ctx.fillStyle = "rgba(248, 113, 113, 0.14)";
    ctx.fill();
    traceCurve(expYs);
    ctx.strokeStyle = "#f87171";
    ctx.lineWidth = 2.2;
    ctx.stroke();
    ctx.restore();

    // Zero PnL line
    ctx.strokeStyle = "rgba(237, 242, 247, 0.35)";
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(padL, yZero);
    ctx.lineTo(W - padR, yZero);
    ctx.stroke();
    ctx.setLineDash([]);

    // Live T+0 Theoretical Curve (Options only; Futures payoff is already linear)
    if (!isFuture) {
      ctx.save();
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 1.6;
      ctx.setLineDash([5, 4]);
      traceCurve(t0Ys);
      ctx.stroke();
      ctx.restore();
    }

    // Subtle strike marker ticks for options
    if (!isFuture) {
      ctx.save();
      ctx.font = "600 9px 'IBM Plex Mono', monospace";
      ctx.fillStyle = "rgba(148, 163, 184, 0.72)";
      ctx.textAlign = "center";
      ctx.textBaseline = "bottom";
      const drawnK = [];
      const strikeList = isMulti ? model.legs.map((l) => l.strike) : [hasCall ? Kc : 0, hasPut ? Kp : 0];
      for (const kv of strikeList) {
        if (kv > minS && kv < maxS && !drawnK.some((d) => Math.abs(d - kv) < 1e-6)) {
          drawnK.push(kv);
          const kx = xOf(kv);
          ctx.strokeStyle = "rgba(148, 163, 184, 0.22)";
          ctx.setLineDash([2, 4]);
          ctx.beginPath();
          ctx.moveTo(kx, padT);
          ctx.lineTo(kx, H - padB);
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.fillText(`K $${Math.round(kv).toLocaleString()}`, kx, H - padB - 4);
        }
      }
      ctx.restore();
    }

    // Vertical marker: LIVE SPOT
    if (spot >= minS && spot <= maxS) {
      const sx = xOf(spot);
      ctx.strokeStyle = "rgba(251, 191, 36, 0.78)";
      ctx.lineWidth = 1.3;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(sx, padT);
      ctx.lineTo(sx, H - padB);
      ctx.stroke();
      ctx.setLineDash([]);
      const sTy = yOf(t0Pnl(spot));
      ctx.fillStyle = "#fbbf24";
      ctx.beginPath();
      ctx.arc(sx, sTy, 4, 0, Math.PI * 2);
      ctx.fill();
      ctx.font = "700 10px 'IBM Plex Mono', monospace";
      ctx.textAlign = "center";
      ctx.textBaseline = "bottom";
      ctx.fillText(`SPOT $${Math.round(spot).toLocaleString()}`, sx, padT - 4);
    }

    // Non-overlapping Breakeven / Liq pins
    const usedBoxes = [];
    const drawPin = (val, tag, alignOutward, color = "#38bdf8") => {
      if (!val || val <= minS || val >= maxS) return;
      const bx = xOf(val);
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(bx, yZero, 4.2, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = "#0c0f15";
      ctx.lineWidth = 1.2;
      ctx.stroke();

      const lbl = `${tag} $${Math.round(val).toLocaleString()}`;
      ctx.font = "600 9.5px 'IBM Plex Mono', monospace";
      const tw = ctx.measureText(lbl).width;
      const padX = 5;
      const boxW = tw + padX * 2;
      const boxH = 15;
      let boxY = Math.max(padT + 2, yZero - 24);
      let boxX = alignOutward === "left" ? bx - boxW + 8 : bx - 8;
      boxX = Math.max(padL + 2, Math.min(W - padR - boxW - 2, boxX));
      for (const ub of usedBoxes) {
        if (boxX < ub.x + ub.w + 4 && boxX + boxW + 4 > ub.x && Math.abs(boxY - ub.y) < boxH + 2) {
          boxY = Math.max(padT + 2, ub.y - boxH - 4);
        }
      }
      usedBoxes.push({ x: boxX, y: boxY, w: boxW, h: boxH });

      ctx.fillStyle = "rgba(12, 15, 21, 0.94)";
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.rect(boxX, boxY, boxW, boxH);
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = color;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(lbl, boxX + padX, boxY + boxH / 2 + 0.5);
    };
    if (isMulti && Array.isArray(model.bes)) {
      model.bes.forEach((bv, idx) => drawPin(bv, model.bes.length > 1 ? `BE${idx + 1}` : "BE", idx === 0 ? "left" : "right"));
    } else if (isFuture) {
      drawPin(P, "ENTRY/BE", "left", "#38bdf8");
      if (estLiq > minS && estLiq < maxS) drawPin(estLiq, "EST LIQ", side === "buy" ? "left" : "right", "#f59e0b");
    } else {
      if (hasPut && beLow > 0) drawPin(beLow, "BE-", "left");
      if (hasCall && beHigh > 0) drawPin(beHigh, "BE+", "right");
    }

    // Interactive Hover Crosshair
    const hoverEl = document.getElementById("optPayoffHoverInfo");
    if (hoverPxX !== null && hoverPxX >= padL && hoverPxX <= W - padR) {
      const hS = minS + ((hoverPxX - padL) / plotW) * (maxS - minS);
      const hExp = expiryPnl(hS);
      const hT0 = t0Pnl(hS);
      const movePct = spot > 0 ? ((hS - spot) / spot) * 100 : 0;

      ctx.strokeStyle = "rgba(238, 244, 251, 0.35)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(hoverPxX, padT);
      ctx.lineTo(hoverPxX, H - padB);
      ctx.stroke();

      ctx.fillStyle = hExp >= 0 ? "#34d399" : "#f87171";
      ctx.beginPath();
      ctx.arc(hoverPxX, yOf(hExp), 4.5, 0, Math.PI * 2);
      ctx.fill();

      if (!isFuture) {
        ctx.fillStyle = "#38bdf8";
        ctx.beginPath();
        ctx.arc(hoverPxX, yOf(hT0), 3.8, 0, Math.PI * 2);
        ctx.fill();
      }

      if (hoverEl) {
        const expPct = model.totalCost > 0 ? (hExp / model.totalCost) * 100 : 0;
        const pctTag = model.shortOptMarginRoeActive
          ? `ROE ${expPct >= 0 ? "+" : ""}${expPct.toFixed(1)}%`
          : `${expPct >= 0 ? "+" : ""}${expPct.toFixed(1)}%`;
        if (isFuture) {
          hoverEl.textContent =
            `PRICE $${Math.round(hS).toLocaleString()} (${movePct >= 0 ? "+" : ""}${movePct.toFixed(2)}%) · ` +
            `PnL: ${hExp >= 0 ? "+" : "-"}$${Math.abs(hExp).toFixed(2)} (ROE ${expPct >= 0 ? "+" : ""}${expPct.toFixed(1)}%)`;
        } else {
          hoverEl.textContent =
            `SPOT $${Math.round(hS).toLocaleString()} (${movePct >= 0 ? "+" : ""}${movePct.toFixed(1)}%) · ` +
            `EXPIRY: ${hExp >= 0 ? "+" : "-"}$${Math.abs(hExp).toFixed(2)} (${pctTag}) · ` +
            `T+0: ${hT0 >= 0 ? "+" : "-"}$${Math.abs(hT0).toFixed(2)}`;
        }
      }
    } else if (hoverEl) {
      hoverEl.textContent = isFuture
        ? "Hover chart to inspect Perpetual Future PnL & ROE% at any price"
        : "Hover chart to inspect Expiry & Live T+0 PnL at any underlying price";
    }
  }

  function buildOptionsStartPayload() {
    const legs = getSelectedOptionLegs();
    const st = state.opt.strategyType || "straddle";
    const isFut = optIsFuture(st);
    const isMulti = optIsMultiLeg(st);
    const hasC = optHasCall(st);
    const hasP = optHasPut(st);
    const entrySpreadRaw = document.getElementById("optEntrySpread")?.value;
    const entrySpread = entrySpreadRaw !== "" && entrySpreadRaw !== undefined ? Math.max(0, Number(entrySpreadRaw)) : 0;
    let otmPctVal = 0;
    if (!isFut && st === "strangle") {
      const cs = Number(legs.call?.strike || 0);
      const ps = Number(legs.put?.strike || 0);
      const sp = Number(legs.spot || 0);
      if (state.opt.manualStrikePinned && cs > 0 && ps > 0 && Math.abs(cs - ps) > 1e-6 && sp > 0) {
        otmPctVal = Number(Math.max(0.5, (Math.abs(cs - ps) / (2 * sp)) * 100).toFixed(2));
      } else {
        otmPctVal = Number(state.opt.otmPct || 2);
      }
    } else if (st === "call") {
      const cs = Number(legs.call?.strike || 0);
      const sp = Number(legs.spot || 0);
      otmPctVal = state.opt.manualStrikePinned && cs > 0 && sp > 0 ? Number((((cs - sp) / sp) * 100).toFixed(2)) : Number(state.opt.otmPct || 0);
    } else if (st === "put") {
      const ps = Number(legs.put?.strike || 0);
      const sp = Number(legs.spot || 0);
      otmPctVal = state.opt.manualStrikePinned && ps > 0 && sp > 0 ? Number((((sp - ps) / sp) * 100).toFixed(2)) : Number(state.opt.otmPct || 0);
    }
    return {
      mode: state.execMode,
      underlying: state.opt.underlying,
      strategy_type: st,
      side: state.opt.side,
      expiry_bucket: isFut ? "perp" : state.opt.expiryBucket,
      settlement_time: isFut ? "" : state.opt.settlementTime,
      future_symbol: isFut ? (legs.future?.symbol || `${state.opt.underlying}USD`) : "",
      call_symbol: hasC && !isMulti ? (legs.call?.symbol || "") : "",
      put_symbol: hasP && !isMulti ? (legs.put?.symbol || "") : "",
      call_strike: hasC && !isMulti ? (legs.call?.strike || 0) : 0,
      put_strike: hasP && !isMulti ? (legs.put?.strike || 0) : 0,
      legs: isMulti ? (state.opt.multiLegs || []).map((l) => ({ ...l })) : [],
      wing_pct: isMulti ? Math.max(0.5, Number(state.opt.wingPct || 2)) : 2.0,
      ratio_mult: isMulti ? Math.max(2, Math.min(3, Math.round(Number(state.opt.ratioMult || 2)))) : 2,
      contract_value: legs.cv,
      tick_size: legs.tick,
      initial_margin_pct: Number(legs.spec?.initial_margin || (isFut ? 0.5 : 2.0)),
      taker_commission_rate: Number(legs.spec?.taker_commission_rate || (isFut ? 0.0005 : 0.00015)),
      leverage: isFut || isMulti || state.opt.side === "sell" ? Math.max(1, Math.min(legs.maxLev || 200, Math.round(Number(state.opt.leverage || 100)))) : 1,
      entry_spread: entrySpread,
      max_tranches: Math.max(1, Math.min(10, Math.round(Number(document.getElementById("optMaxTranches")?.value || 3)))),
      ladder_step_pct: Math.max(0.1, Math.min(90, Number(document.getElementById("optLadderStepPct")?.value || 10))),
      tp_mode: document.getElementById("optTpMode")?.value || "pct",
      tp_value: Math.max(0, Number(document.getElementById("optTpValue")?.value || 0)),
      sl_mode: document.getElementById("optSlMode")?.value || "pct",
      sl_value: Math.max(0, Number(document.getElementById("optSlValue")?.value || 0)),
      auto_reenter: !!state.opt.autoReenter,
      otm_pct: otmPctVal,
      price_source: state.opt.priceSource || "bid_ask",
      tsl_enabled: !!document.getElementById("optTslEnabled")?.checked,
      tsl_activate_pct: (() => {
        const raw = document.getElementById("optTslActivate")?.value;
        return Math.max(0, Math.min(500, raw !== "" && raw !== undefined ? Number(raw) : 10));
      })(),
      tsl_trail_pct: (() => {
        const raw = document.getElementById("optTslTrail")?.value;
        return Math.max(0.5, Math.min(100, raw !== "" && raw !== undefined ? Number(raw) : 5));
      })(),
      max_session_sls: Math.max(0, Math.min(20, Math.round(Number(document.getElementById("optMaxSessionSls")?.value || 0)))),
      auto_resume_next_session: !!state.opt.autoResumeNextSession,
      fee_adjust_pnl: document.getElementById("optFeeAdjustPnl") ? !!document.getElementById("optFeeAdjustPnl").checked : true,
      short_option_margin_roe: document.getElementById("optShortOptMarginRoe") ? !!document.getElementById("optShortOptMarginRoe").checked : true,
      emergency_sl_pct: Math.max(0, Math.min(200, Number(document.getElementById("optEmergencySlPct")?.value ?? 60))),
      expiry_cutoff_mins: Math.max(15, Math.min(360, Math.round(Number(document.getElementById("optExpiryCutoffMins")?.value ?? 120)))),
      dual_schedule_enabled: !!state.opt.dualScheduleEnabled,
      dual_sessions: getDualSessions(),
      ...readOptionsScheduleFromUI(),
    };
  }

  async function handleOptionsStartClick() {
    const payload = buildOptionsStartPayload();
    const isFut = optIsFuture(payload.strategy_type);
    const isMulti = optIsMultiLeg(payload.strategy_type);
    const hasC = optHasCall(payload.strategy_type);
    const hasP = optHasPut(payload.strategy_type);
    if (isMulti && (!Array.isArray(payload.legs) || payload.legs.length < 2 || payload.legs.some((l) => !l.symbol))) {
      flashChartToast("Select valid strikes for all spread legs first.");
      return;
    }
    if (!isMulti && ((isFut && !payload.future_symbol) || (hasC && !payload.call_symbol) || (hasP && !payload.put_symbol))) {
      flashChartToast(isFut ? "Perpetual future contract not available for this asset." : optIsSingleLeg(payload.strategy_type) ? `Select a valid ${hasC ? "Call" : "Put"} option leg first.` : "Select valid Call and Put option legs first.");
      return;
    }
    const targetSyms = isMulti
      ? Array.from(new Set(payload.legs.map((l) => l.symbol)))
      : isFut
      ? [payload.future_symbol]
      : [hasC ? payload.call_symbol : null, hasP ? payload.put_symbol : null].filter(Boolean);

    const proceedAfterLockCheck = async () => {
      if (payload.mode === "live") {
        if (!state.hasCredentials) {
          flashChartToast("Add Delta India Prod API Keys in F6 KEYS first.");
          openModal("modalKeys");
          return;
        }
        state.opt.pendingLivePayload = payload;
        const tpTxt = payload.tp_value > 0 ? `${payload.tp_value}${payload.tp_mode === "pct" ? "%" : " USD"}` : "OFF";
        const slTxt = payload.sl_value > 0 ? `${payload.sl_value}${payload.sl_mode === "pct" ? "%" : " USD"}` : "OFF";
        const levLegNote = hasC && hasP ? "Applied to both Call &amp; Put legs" : `Applied to ${hasC ? "Call" : "Put"} leg`;
        document.getElementById("confirmLiveOptSummary").innerHTML = `
          <div class="red" style="font-weight:700; margin-bottom:8px;">REAL MONEY MARKET ORDERS ON DELTA EXCHANGE INDIA PROD</div>
          <div>Strategy: ${optDirBadgeHtml(payload.side, payload.strategy_type)} <strong>${optStrategyDisplayName(payload.strategy_type, payload.side)}</strong> (${payload.underlying} · ${payload.expiry_bucket.toUpperCase()})</div>
          ${payload.side === "sell" ? `<div>Short Leverage: <strong class="red">${payload.leverage}x</strong> (${levLegNote})</div>` : ""}
          ${hasC ? `<div>Call Leg: <strong>${payload.call_symbol}</strong></div>` : ""}
          ${hasP ? `<div>Put Leg: <strong>${payload.put_symbol}</strong></div>` : ""}
          <div>Tranches: <strong>${payload.max_tranches}</strong> (Avail/${payload.max_tranches} → Avail/1 · Step ${payload.ladder_step_pct}%)</div>
          <div>Entry ${optIsSingleLeg(payload.strategy_type) ? "Premium" : "Spread"}: <strong>${payload.entry_spread > 0 ? "$" + payload.entry_spread : "IMMEDIATE MARKET ON START"}</strong></div>
          <div>Exit Rules: TP <strong>${tpTxt}</strong> (Active Anytime) · SL <strong>${slTxt}</strong> (Locked until all tranches filled)</div>
          <div>Trailing SL: <strong>${payload.tsl_enabled ? `ON (Arms +${payload.tsl_activate_pct}% · Trail ${payload.tsl_trail_pct}%)` : "OFF"}</strong></div>
          <div>Session SL Limit (5:30–5:30 PM IST): <strong>${payload.max_session_sls > 0 ? `Max ${payload.max_session_sls} SL${payload.max_session_sls === 1 ? "" : "s"} · Auto-Start 5:31 PM: ${payload.auto_resume_next_session ? "ON" : "OFF"}` : "UNLIMITED"}</strong></div>
          <div>Trading Time Window (IST): <strong>${
            payload.dual_schedule_enabled
              ? `⇄ DUAL AUTO-SWITCH ON (${payload.dual_sessions.map((s) => `${s.side === "sell" ? "SHORT" : "LONG"} ${s.start_time}–${s.stop_time} ${s.days.toUpperCase()}`).join(" ⇄ ")})`
              : payload.schedule_enabled
              ? `${payload.schedule_start_time} – ${payload.schedule_stop_time} IST (${payload.schedule_exit_on_stop ? "Auto-Exit at Stop" : "Hold for TP/SL"})`
              : "OFF (24/7)"
          }</strong></div>
          <div>Auto Re-Enter (on TP/SL exit): <strong>${payload.auto_reenter ? "ON (Prevailing Underlying Rate)" : "OFF"}</strong></div>
        `;
        openModal("modalConfirmLiveOptions");
        return;
      }
      await executeOptionsStart(payload);
    };

    await guardCrossLockActivation({
      target: "f4",
      symbols: targetSyms,
      mode: payload.mode,
      onProceed: proceedAfterLockCheck,
    });
  }

  async function executeOptionsStart(payload) {
    try {
      const res = await apiPost("/api/options/strategy/start", payload);
      if (res.success) {
        state.opt.statusSnap = res;
        state.opt.availBalance = Number(res.available_balance ?? state.opt.availBalance);
        renderOptionsStrategyStatus(res);
        refreshAccount();
        flashChartToast(`OPTIONS ${payload.mode.toUpperCase()} ${payload.side.toUpperCase()} ${payload.strategy_type.toUpperCase()} STARTED`);
      } else if (res.cross_lock_conflict) {
        const syms = optIsFuture(payload.strategy_type)
          ? [payload.future_symbol]
          : [optHasCall(payload.strategy_type) ? payload.call_symbol : null, optHasPut(payload.strategy_type) ? payload.put_symbol : null].filter(Boolean);
        openCrossLockWarnModal({
          target: "f4",
          symbols: syms,
          conflictData: res.cross_lock_conflict,
          onProceed: () => executeOptionsStart(payload),
        });
      } else {
        flashChartToast(`OPTIONS START ERR: ${res.error || "Failed"}`);
      }
    } catch (err) {
      flashChartToast(`OPTIONS START ERR: ${err.message}`);
    }
  }

  async function pollOptionsStrategyStatus(silent = false) {
    try {
      const activeCfgMode = state.opt.statusSnap?.running ? state.opt.statusSnap?.config?.mode : null;
      const queryMode = activeCfgMode || state.execMode;
      const res = await apiGet(`/api/options/strategy/status?mode=${encodeURIComponent(queryMode)}`);
      if (!res || !res.success) return;
      // If a running strategy exists in a different mode than queryMode, re-fetch with its actual mode so AVAIL matches 100%
      if (res.running && res.config?.mode && res.config.mode !== queryMode) {
        const res2 = await apiGet(`/api/options/strategy/status?mode=${encodeURIComponent(res.config.mode)}`);
        if (res2 && res2.success) {
          state.opt.statusSnap = res2;
          if (res2.available_balance !== undefined) state.opt.availBalance = Number(res2.available_balance);
          renderOptionsStrategyStatus(res2);
          return;
        }
      }
      const prevCount = state.opt.lastTrancheCount;
      const prevStatus = state.opt.lastStatus;
      const prevCycle = state.opt.lastCycleNo || 1;
      const curCount = Number(res.metrics?.entered_tranches || 0);
      const curStatus = res.status || "IDLE";
      const curCycle = Number(res.cycle_no || 1);

      state.opt.statusSnap = res;
      if (res.available_balance !== undefined) {
        state.opt.availBalance = Number(res.available_balance);
      }
      const upRules = res.upcoming_rules || res.config;
      if (res.config?.auto_reenter !== undefined) {
        state.opt.autoReenter = !!res.config.auto_reenter;
        renderOptionsAutoReenterBtn();
      }
      if (upRules?.price_source) {
        state.opt.priceSource = upRules.price_source === "ltp" ? "ltp" : "bid_ask";
        renderOptionsPriceSourceBtns();
      }
      hydrateGlobalSessionControls(res);
      // If auto re-entry rolled into a fresh cycle on new strikes, sync the left builder & Panel 2 rules automatically!
      if (curCycle > prevCycle && res.config) {
        state.opt.side = res.config.reenter_side || res.config.side || state.opt.side;
        state.opt.underlying = res.config.reenter_underlying || res.config.underlying || state.opt.underlying;
        state.opt.strategyType = res.config.reenter_strategy_type || res.config.strategy_type || state.opt.strategyType;
        state.opt.otmPct = Number(res.config.reenter_otm_pct ?? res.config.otm_pct ?? state.opt.otmPct ?? 0);
        state.opt.expiryBucket = res.config.reenter_expiry_bucket || res.config.expiry_bucket || state.opt.expiryBucket;
        state.opt.callSymbol = res.config.call_symbol || state.opt.callSymbol;
        state.opt.putSymbol = res.config.put_symbol || state.opt.putSymbol;
        state.opt.settlementTime = res.config.settlement_time || state.opt.settlementTime;
        hydrateOptionsRuleInputsFromConfig(upRules);
        syncOptionsSelectorPills();
        loadOptionsChain(false, true);
        const runModal = document.getElementById("modalOptEditRunningRules");
        if (runModal && !runModal.classList.contains("hidden")) {
          closeModal("modalOptEditRunningRules");
          flashChartToast(`Cycle #${prevCycle} closed — rolled into Cycle #${curCycle}`);
        } else if (!silent) {
          const rolledSyms = res.config.future_symbol || [res.config.call_symbol, res.config.put_symbol].filter(Boolean).join(" + ");
          flashChartToast(`CYCLE #${curCycle} AUTO RE-ENTERED: ${rolledSyms}`);
          refreshAccount();
        }
      }
      renderOptionsStrategyStatus(res);

      if (!silent) {
        if (curCount > prevCount) {
          flashChartToast(`OPTIONS TRANCHE ${curCount}/${res.metrics?.max_tranches} FILLED (${res.metrics?.total_lots} LOTS)`);
          refreshAccount();
        } else if (curStatus !== prevStatus && curStatus.startsWith("EXITED_")) {
          const pnl = Number(res.realized_pnl_usd || 0);
          flashChartToast(`OPTIONS ${curStatus}: Realized PnL ${pnl >= 0 ? "+" : ""}$${pnl.toFixed(2)}`);
          refreshAccount();
        }
      }
      state.opt.lastTrancheCount = curCount;
      state.opt.lastStatus = curStatus;
      state.opt.lastCycleNo = curCycle;
    } catch (_) {}
  }

  function updateOptionsTslHint() {
    const hintEl = document.getElementById("optTslHint");
    if (!hintEl) return;
    const snap = state.opt.statusSnap;
    const m = snap?.metrics || {};
    const on = !!document.getElementById("optTslEnabled")?.checked;
    const actRaw = document.getElementById("optTslActivate")?.value;
    const trRaw = document.getElementById("optTslTrail")?.value;
    const act = actRaw !== "" && actRaw !== undefined ? Math.max(0, Number(actRaw)) : 10;
    const tr = trRaw !== "" && trRaw !== undefined ? Math.max(0.5, Number(trRaw)) : 5;
    const effAct = Math.max(act, tr);
    const minLock = Math.max(0, effAct - tr);
    // Live Fee-Breakeven ROE% Guard Warning (especially critical on 50x–200x perpetual futures!)
    const feeBeEl = document.getElementById("optFeeBeHint");
    const isFut = optIsFuture(state.opt.strategyType || "straddle");
    const lev = isFut ? Math.max(1, Number(state.opt.leverage || 100)) : 1;
    const estBeRoe = isFut
      ? (0.118 * lev)
      : (typeof m.breakeven_fee_pct === "number" && m.breakeven_fee_pct > 0 ? m.breakeven_fee_pct : 0);
    if (feeBeEl) {
      const feeOn = document.getElementById("optFeeAdjustPnl") ? !!document.getElementById("optFeeAdjustPnl").checked : true;
      const emerg = Math.max(0, Number(document.getElementById("optEmergencySlPct")?.value ?? 60));
      const cutM = Math.max(15, Math.round(Number(document.getElementById("optExpiryCutoffMins")?.value ?? 120)));
      const beTxt = isFut
        ? `~${estBeRoe.toFixed(1)}% ROE @ ${lev}x`
        : (estBeRoe > 0 ? `~${estBeRoe.toFixed(1)}%` : "0.118% RT × lev");
      if (on && isFut && tr < estBeRoe) {
        feeBeEl.innerHTML = `<span class="opt-fee-warn">⚠ TSL Drop ${tr}% &lt; ${estBeRoe.toFixed(1)}% fee breakeven @ ${lev}x!</span> · Emerg SL: ${emerg > 0 ? "-" + emerg + "%" : "OFF"} · Cut: ${cutM}m`;
      } else {
        const feeTag = m.est_rt_fee_usd > 0 ? ` (est $${Number(m.est_rt_fee_usd).toFixed(2)})` : "";
        feeBeEl.textContent = `Fee breakeven: ${beTxt}${feeTag} · ${feeOn ? "Net PnL/TSL" : "Gross"} · Emerg SL: ${emerg > 0 ? "-" + emerg + "%" : "OFF"} · Cut: ${cutM}m`;
      }
    }
    if (optHasActiveOpenCycle(snap)) {
      if (on) {
        const lockTxt = minLock <= 0.001 ? "cost-to-cost" : `locks +${minLock}% min`;
        hintEl.textContent = `Next cycle: trails from +0%→+${effAct}% · ${lockTxt} (${tr}% drop)`;
      } else {
        hintEl.textContent = `Next cycle: Trailing Profit SL OFF`;
      }
      return;
    }
    const tslActiveValid = !!(m.tsl_active && m.trailing_sl_pnl_pct !== null && m.trailing_sl_pnl_pct !== undefined && Number(m.trailing_sl_pnl_pct) >= 0);
    const slTrailedValid = !!(m.sl_trailed_active && m.effective_sl_pnl_pct !== null && m.effective_sl_pnl_pct !== undefined && !tslActiveValid);
    if (on && tslActiveValid) {
      const fl = Number(m.trailing_sl_pnl_pct);
      const pk = Number(m.peak_pnl_pct || 0);
      const lockTxt = fl <= 0.001 ? "Cost-to-Cost (0%)" : `Locked +${fl.toFixed(1)}%`;
      hintEl.innerHTML = `<span class="green">Peak +${pk.toFixed(1)}% → ${lockTxt} (exits on ${tr}% drop)</span>`;
    } else if (on && slTrailedValid) {
      const pk = Number(m.peak_pnl_pct || 0);
      const esl = Number(m.effective_sl_pnl_pct);
      hintEl.innerHTML = `<span class="amber">Peak +${pk.toFixed(1)}% → SL trailed to ${esl.toFixed(1)}% · C2C @ +${effAct}%</span>`;
    } else if (on) {
      const lockTxt = minLock <= 0.001 ? "cost-to-cost" : `locks +${minLock}% min`;
      hintEl.textContent = `Trails SL on +0%→+${effAct}% · Locks ${lockTxt} at +${effAct}% (${tr}% drop)`;
    } else {
      hintEl.textContent = `Check box to trail SL & lock profit from +${effAct}% gain`;
    }
  }

  function openEditRunningRulesModal() {
    const snap = state.opt.statusSnap;
    const cfg = snap?.config;
    const m = snap?.metrics || {};
    if (!cfg || !optHasActiveOpenCycle(snap)) {
      flashChartToast("No active running position to edit.");
      return;
    }
    const setVal = (id, v) => {
      const el = document.getElementById(id);
      if (el && v !== undefined && v !== null) el.value = String(v);
    };
    const entEl = document.getElementById("optRunEntrySpread");
    const entTitle = document.getElementById("optRunEntrySpreadTitle");
    const entNote = document.getElementById("optRunEntrySpreadNote");
    const enteredT = Number(m.entered_tranches || 0);
    const isFut = optIsFuture(cfg.strategy_type);
    const is1L = optIsSingleLeg(cfg.strategy_type);
    if (entTitle) {
      entTitle.textContent = isFut ? "ENTRY PRICE" : is1L ? "ENTRY PREMIUM" : "ENTRY SPREAD";
    }
    const runTpPctOpt = document.querySelector('#optRunTpMode option[value="pct"]');
    const runSlPctOpt = document.querySelector('#optRunSlMode option[value="pct"]');
    if (runTpPctOpt) runTpPctOpt.textContent = isFut ? "% of Margin (ROE)" : "% of Combined Cost";
    if (runSlPctOpt) runSlPctOpt.textContent = isFut ? "% of Margin (ROE)" : "% of Combined Cost";
    if (entEl) {
      entEl.value = Number(cfg.entry_spread || 0) > 0 ? String(cfg.entry_spread) : "";
      entEl.disabled = enteredT > 0;
    }
    if (entNote) {
      entNote.textContent = enteredT > 0 ? "(T1 already entered)" : "(0 = Immediate)";
    }
    setVal("optRunMaxTranches", cfg.max_tranches ?? 3);
    setVal("optRunLadderStepPct", cfg.ladder_step_pct ?? 10);
    setVal("optRunTpMode", cfg.tp_mode || "pct");
    setVal("optRunTpValue", cfg.tp_value ?? 20);
    setVal("optRunSlMode", cfg.sl_mode || "pct");
    setVal("optRunSlValue", cfg.sl_value ?? 25);
    setVal("optRunTslActivate", cfg.tsl_activate_pct ?? 10);
    setVal("optRunTslTrail", cfg.tsl_trail_pct ?? 5);
    const tslChk = document.getElementById("optRunTslEnabled");
    if (tslChk) tslChk.checked = !!cfg.tsl_enabled;
    state.opt.runEditPriceSource = cfg.price_source === "ltp" ? "ltp" : "bid_ask";
    state.opt.runEditCycleNo = Number(snap.cycle_no || 1);
    updateRunEditModalPreview();
    openModal("modalOptEditRunningRules");
  }

  function updateRunEditModalPreview() {
    const snap = state.opt.statusSnap;
    const cfg = snap?.config;
    const m = snap?.metrics || {};
    const sess = snap?.session || {};
    const cyc = Number(snap?.cycle_no || state.opt.runEditCycleNo || 1);
    const cycBadge = document.getElementById("optRunEditCycleBadge");
    if (cycBadge) cycBadge.textContent = `CYCLE #${cyc}`;

    // Context bar
    const ctxEl = document.getElementById("optRunEditContext");
    if (ctxEl && cfg) {
      const isFut = optIsFuture(cfg.strategy_type);
      const contracts = isFut
        ? cfg.future_symbol || `${cfg.underlying}USD`
        : [optHasCall(cfg.strategy_type) ? cfg.call_symbol : "", optHasPut(cfg.strategy_type) ? cfg.put_symbol : ""].filter(Boolean).join(" + ");
      const lots = Number(m.total_lots || 0);
      const avgEnt = Number(m.avg_combined_entry || 0);
      const pnlUsd = Number(m.combined_pnl_usd || 0);
      const pnlPct = Number(m.combined_pnl_pct || 0);
      const sign = pnlUsd >= 0 ? "+" : "";
      const pCls = pnlUsd > 0 ? "green" : pnlUsd < 0 ? "red" : "";
      ctxEl.innerHTML =
        `${optDirBadgeHtml(cfg.side, cfg.strategy_type)} ` +
        `<strong>${contracts}</strong> · ` +
        `<span>${Number(m.entered_tranches || 0)}/${Number(m.max_tranches || cfg.max_tranches)} Tranches (${lots} lot${lots === 1 ? "" : "s"})</span> · ` +
        `<span>Avg: $${avgEnt.toFixed(2)}</span> · ` +
        `<span class="${pCls}">Live PnL: ${sign}$${pnlUsd.toFixed(2)} (${sign}${pnlPct.toFixed(2)}%)</span>`;
    }

    // Price source switch inside modal
    document.querySelectorAll("[data-opt-run-px]").forEach((b) => {
      b.classList.toggle("active", b.dataset.optRunPx === state.opt.runEditPriceSource);
    });

    // Ladder preview for running cycle
    const enteredT = Number(m.entered_tranches || 0);
    const maxTRaw = Number(document.getElementById("optRunMaxTranches")?.value || cfg?.max_tranches || 3);
    const maxT = Math.max(1, Math.min(10, Math.round(maxTRaw)));
    const stepRaw = Number(document.getElementById("optRunLadderStepPct")?.value || cfg?.ladder_step_pct || 10);
    const stepPct = Math.max(0.1, Math.min(90, stepRaw));
    const rem = Math.max(0, maxT - enteredT);
    const allocEl = document.getElementById("optRunAllocPreview");
    const lastEntPx = Number((m.tranches && m.tranches.length ? m.tranches[m.tranches.length - 1].combined_entry_px : m.avg_combined_entry) || 0);
    if (allocEl) {
      if (enteredT >= maxT) {
        allocEl.innerHTML = `<div>Entered: <strong class="amber">${enteredT} / ${maxT}</strong> tranches · All tranches complete → <strong class="green">SL ARMED immediately</strong> on Apply.</div>`;
      } else {
        const isBuy = (cfg?.side || "buy") === "buy";
        const nextTrig = lastEntPx > 0 ? (isBuy ? lastEntPx * (1 - stepPct / 100) : lastEntPx * (1 + stepPct / 100)) : 0;
        const trigTxt = nextTrig > 0 ? ` · Est. next trigger: <strong class="cyan">$${nextTrig.toFixed(2)}</strong> (${stepPct}%)` : "";
        allocEl.innerHTML = `<div>Entered: <strong>${enteredT} / ${maxT}</strong> tranches · Remaining: <strong class="cyan">${rem}</strong>${trigTxt}${snap?.entries_complete_reason === "INSUFFICIENT_FUNDS" ? " · (Currently INSUFFICIENT_FUNDS)" : ""}</div>`;
      }
    }

    // SL badge inside modal
    const slBadge = document.getElementById("optRunSlRuleBadge");
    const tslActiveValid = !!(m.tsl_active && m.trailing_sl_pnl_pct !== null && m.trailing_sl_pnl_pct !== undefined && Number(m.trailing_sl_pnl_pct) >= 0);
    if (slBadge) {
      const willArm = enteredT >= maxT || snap?.entries_complete_reason === "INSUFFICIENT_FUNDS";
      if (tslActiveValid && document.getElementById("optRunTslEnabled")?.checked) {
        const fl = Number(m.trailing_sl_pnl_pct);
        slBadge.textContent = fl <= 0.001 ? "COST-TO-COST (0%)" : `PROFIT LOCKED +${fl.toFixed(1)}%`;
        slBadge.className = "opt-rule-badge ok";
      } else if (willArm) {
        slBadge.textContent = "ACTIVE ON APPLY";
        slBadge.className = "opt-rule-badge armed";
      } else {
        slBadge.textContent = `LOCKED (${enteredT}/${maxT} FILLED)`;
        slBadge.className = "opt-rule-badge locked";
      }
    }

    // TSL badge & hint inside modal
    const tslOn = !!document.getElementById("optRunTslEnabled")?.checked;
    const actRaw = document.getElementById("optRunTslActivate")?.value;
    const trRaw = document.getElementById("optRunTslTrail")?.value;
    const act = actRaw !== "" && actRaw !== undefined ? Math.max(0, Number(actRaw)) : 10;
    const tr = trRaw !== "" && trRaw !== undefined ? Math.max(0.5, Number(trRaw)) : 5;
    const effAct = Math.max(act, tr);
    const minLock = Math.max(0, effAct - tr);
    // Live Fee-Breakeven ROE% Guard Warning (especially critical on 50x–200x perpetual futures!)
    const feeBeEl = document.getElementById("optFeeBeHint");
    const isFut = optIsFuture(state.opt.strategyType || "straddle");
    const lev = isFut ? Math.max(1, Number(state.opt.leverage || 100)) : 1;
    const estBeRoe = isFut
      ? (0.118 * lev)
      : (typeof m.breakeven_fee_pct === "number" && m.breakeven_fee_pct > 0 ? m.breakeven_fee_pct : 0);
    if (feeBeEl) {
      const feeOn = document.getElementById("optFeeAdjustPnl") ? !!document.getElementById("optFeeAdjustPnl").checked : true;
      const emerg = Math.max(0, Number(document.getElementById("optEmergencySlPct")?.value ?? 60));
      const cutM = Math.max(15, Math.round(Number(document.getElementById("optExpiryCutoffMins")?.value ?? 120)));
      const beTxt = isFut
        ? `~${estBeRoe.toFixed(1)}% ROE @ ${lev}x`
        : (estBeRoe > 0 ? `~${estBeRoe.toFixed(1)}%` : "0.118% RT × lev");
      if (tslOn && isFut && tr < estBeRoe) {
        feeBeEl.innerHTML = `<span class="opt-fee-warn">⚠ TSL Drop ${tr}% &lt; ${estBeRoe.toFixed(1)}% fee breakeven @ ${lev}x!</span> · Emerg SL: ${emerg > 0 ? "-" + emerg + "%" : "OFF"} · Cut: ${cutM}m`;
      } else {
        const feeTag = m.est_rt_fee_usd > 0 ? ` (est $${Number(m.est_rt_fee_usd).toFixed(2)})` : "";
        feeBeEl.textContent = `Fee breakeven: ${beTxt}${feeTag} · ${feeOn ? "Net PnL/TSL" : "Gross"} · Emerg SL: ${emerg > 0 ? "-" + emerg + "%" : "OFF"} · Cut: ${cutM}m`;
      }
    }
    const pk = Number(m.peak_pnl_pct || 0);
    const tslBadge = document.getElementById("optRunTslBadge");
    const tslHint = document.getElementById("optRunTslHint");
    if (tslBadge && tslHint) {
      if (!tslOn) {
        tslBadge.textContent = "OFF";
        tslBadge.className = "opt-rule-badge locked";
        tslHint.textContent = `Will disable Trailing Profit SL on Cycle #${cyc}`;
      } else if (pk >= effAct) {
        const lock = Math.max(0, pk - tr);
        tslBadge.textContent = lock <= 0.001 ? "COST-TO-COST" : `LOCKED +${lock.toFixed(1)}%`;
        tslBadge.className = "opt-rule-badge ok";
        tslHint.innerHTML = `<span class="green">Peak +${pk.toFixed(1)}% → Locks ${lock <= 0.001 ? "C2C (0%)" : `+${lock.toFixed(1)}%`} (${tr}% drop)</span>`;
      } else {
        tslBadge.textContent = `STARTS @ +${effAct}%`;
        tslBadge.className = "opt-rule-badge locked";
        tslHint.textContent = `Trails SL on +0%→+${effAct}% · Locks ${minLock <= 0.001 ? "cost-to-cost" : `+${minLock}% min`} (${tr}% drop)`;
      }
    }
  }

  async function saveRunningCycleRules() {
    const snap = state.opt.statusSnap;
    const cfg = snap?.config;
    if (!cfg || !optHasActiveOpenCycle(snap)) {
      closeModal("modalOptEditRunningRules");
      return;
    }
    const enteredT = Number(snap.metrics?.entered_tranches || 0);
    const payload = {
      scope: "running",
      price_source: state.opt.runEditPriceSource === "ltp" ? "ltp" : "bid_ask",
      tp_mode: document.getElementById("optRunTpMode")?.value || "pct",
      sl_mode: document.getElementById("optRunSlMode")?.value || "pct",
      tsl_enabled: !!document.getElementById("optRunTslEnabled")?.checked,
    };
    if (enteredT === 0) {
      const entRaw = document.getElementById("optRunEntrySpread")?.value;
      payload.entry_spread = entRaw === "" || entRaw === undefined ? 0 : Math.max(0, Number(entRaw));
    }
    const tpValRaw = document.getElementById("optRunTpValue")?.value;
    if (tpValRaw !== "" && tpValRaw !== undefined && isFinite(Number(tpValRaw))) {
      payload.tp_value = Math.max(0, Number(tpValRaw));
    }
    const slValRaw = document.getElementById("optRunSlValue")?.value;
    if (slValRaw !== "" && slValRaw !== undefined && isFinite(Number(slValRaw))) {
      payload.sl_value = Math.max(0, Number(slValRaw));
    }
    const maxTRaw = document.getElementById("optRunMaxTranches")?.value;
    if (maxTRaw !== "" && maxTRaw !== undefined && isFinite(Number(maxTRaw)) && Number(maxTRaw) >= 1) {
      payload.max_tranches = Math.max(1, Math.min(10, Math.round(Number(maxTRaw))));
    }
    const stepRaw = document.getElementById("optRunLadderStepPct")?.value;
    if (stepRaw !== "" && stepRaw !== undefined && isFinite(Number(stepRaw)) && Number(stepRaw) >= 0.1) {
      payload.ladder_step_pct = Math.max(0.1, Math.min(90, Number(stepRaw)));
    }
    const tslActRaw = document.getElementById("optRunTslActivate")?.value;
    if (tslActRaw !== "" && tslActRaw !== undefined && isFinite(Number(tslActRaw))) {
      payload.tsl_activate_pct = Math.max(0, Math.min(500, Number(tslActRaw)));
    }
    const tslTrRaw = document.getElementById("optRunTslTrail")?.value;
    if (tslTrRaw !== "" && tslTrRaw !== undefined && isFinite(Number(tslTrRaw)) && Number(tslTrRaw) >= 0.5) {
      payload.tsl_trail_pct = Math.max(0.5, Math.min(100, Number(tslTrRaw)));
    }

    const btn = document.getElementById("btnSaveRunningRules");
    if (btn) btn.disabled = true;
    try {
      const res = await apiPost("/api/options/strategy/settings", payload);
      if (res && res.success) {
        state.opt.statusSnap = res;
        renderOptionsStrategyStatus(res);
        closeModal("modalOptEditRunningRules");
        flashChartToast(`✓ RUNNING CYCLE #${res.cycle_no} RULES UPDATED (Upcoming cycle unchanged)`);
      } else {
        flashChartToast(`UPDATE FAILED: ${res?.error || "Unknown error"}`);
      }
    } catch (err) {
      flashChartToast(`UPDATE ERR: ${err.message}`);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function renderOptionsStrategyStatus(snap) {
    if (!snap) return;
    if (snap.cross_strategy_lock === "lock" || snap.cross_strategy_lock === "allow_both") {
      if (state.crossStrategyLock !== snap.cross_strategy_lock) {
        state.crossStrategyLock = snap.cross_strategy_lock;
        try {
          localStorage.setItem("delta_cross_strategy_lock", state.crossStrategyLock);
        } catch (_) {}
        syncCrossLockUI();
      }
    }
    const m = snap.metrics || {};
    const cfg = snap.config || null;
    const status = snap.status || "IDLE";
    const running = !!snap.running;
    const totalLots = Number(m.total_lots || 0);

    // Topbar F4 OPTIONS LED
    const topLed = document.getElementById("optLed");
    if (topLed) {
      topLed.className = `led ${running ? "led-on" : totalLots > 0 && status === "STOPPED" ? "led-warn" : "led-off"}`;
    }
    const modalLed = document.getElementById("optModalLed");
    if (modalLed) {
      modalLed.className = `led ${running ? "led-on" : totalLots > 0 && status === "STOPPED" ? "led-warn" : "led-off"}`;
    }

    syncOptionsModePill();

    const titleEl = document.getElementById("optMasterStatus");
    const subEl = document.getElementById("optMasterSub");
    const cyc = Number(snap.cycle_no || 1);
    const cycTag = cyc > 1 ? `CYCLE #${cyc} · ` : "";
    const sess = snap.session || {};
    const pauseReasonMap = {
      EXPIRY_CUTOFF: "EXPIRY CUTOFF",
      ENTRY_HALTED: "ENTRY HALTED",
      REENTER_UNAVAILABLE: "AWAITING NEXT SESSION",
    };
    const pauseLbl = pauseReasonMap[sess.pause_reason] || "PAUSED";
    const statusLabels = {
      IDLE: "STRATEGY STATUS: IDLE",
      ARMED_WAITING_T1: `${cycTag}ARMED · WAITING FOR ENTRY SPREAD (TRANCHE 1)`,
      LADDERING: `${cycTag}ACTIVE LADDERING · ${m.entered_tranches || 0}/${m.max_tranches || 0} TRANCHES (SL LOCKED)`,
      ENTRIES_COMPLETE: `${cycTag}ENTRIES COMPLETE (${snap.entries_complete_reason || "ALL FILLED"}) · SL ARMED`,
      EXITING_RETRY: `⚠ EXITING RETRY — AUTO-CLOSING REMAINING LEG EVERY 2S`,
      PAUSED_SESSION_SL: `⏸ SESSION SL LIMIT (${sess.sl_count || 0}/${sess.max_sls || 0}) · AUTO-START ${sess.resume_label || "5:31 PM IST"}`,
      PAUSED_NEXT_SESSION: `⏸ ${pauseLbl} · AUTO-START ${sess.resume_label || "5:31 PM IST"}`,
      PAUSED_SCHEDULE_WINDOW: snap.dual_schedule?.enabled
        ? `⇄ DUAL AUTO-SWITCH STANDBY · NEXT: ${snap.dual_schedule?.next_session ? `${snap.dual_schedule.next_session.name} @ ${snap.dual_schedule.next_session.start_time} IST` : "WINDOW"}`
        : `⏰ OUTSIDE WINDOW · AUTO-START ${snap.schedule?.start_time || cfg?.schedule_start_time || "12:30 AM"} IST`,
      STOPPED: "STOPPED / PAUSED",
      EXITED_TP: `${cycTag}EXITED — PROFIT TARGET HIT`,
      EXITED_TSL: `${cycTag}EXITED — TRAILING SL LOCKED PROFIT`,
      EXITED_SL: `${cycTag}EXITED — STOP LOSS HIT`,
      EXITED_MANUAL: `${cycTag}EXITED — MANUAL FORCE EXIT`,
      EXITED_SCHEDULE_STOP: `${cycTag}EXITED — TRADING WINDOW STOP (${snap.schedule?.stop_time || cfg?.schedule_stop_time || "01:30 PM"} IST)`,
    };
    if (titleEl) {
      titleEl.textContent = statusLabels[status] || `STATUS: ${status}`;
      titleEl.className = `algo-master-title ${
        status === "EXITING_RETRY" || status === "EXITED_SL"
          ? "red"
          : status === "PAUSED_SESSION_SL" || status === "PAUSED_NEXT_SESSION" || status === "PAUSED_SCHEDULE_WINDOW"
          ? "amber"
          : running || status === "EXITED_TP" || status === "EXITED_TSL"
          ? "green"
          : ""
      }`;
    }
    if (subEl) {
      if (cfg) {
        const cfgIsFut = optIsFuture(cfg.strategy_type);
        const levTag = cfgIsFut || cfg.side === "sell" ? ` (${Number(cfg.leverage || 100)}x)` : "";
        const cfgHasC = optHasCall(cfg.strategy_type);
        const cfgHasP = optHasPut(cfg.strategy_type);
        const cfgContracts = cfgIsFut ? (cfg.future_symbol || `${cfg.underlying}USD`) : [cfgHasC ? cfg.call_symbol : "", cfgHasP ? cfg.put_symbol : ""].filter(Boolean).join(" + ");
        if (status === "PAUSED_SCHEDULE_WINDOW" && totalLots === 0) {
          const wStart = snap.schedule?.start_time || cfg.schedule_start_time || "12:30 AM";
          const wStop = snap.schedule?.stop_time || cfg.schedule_stop_time || "01:30 PM";
          subEl.innerHTML = `${optDirBadgeHtml(cfg.side, cfg.strategy_type)} <span>WINDOW: ${wStart} → ${wStop} IST · ${cfg.mode.toUpperCase()} ${optStrategyDisplayName(cfg.strategy_type, cfg.side)}${levTag} · ${cfgContracts}</span>`;
        } else if ((status === "PAUSED_SESSION_SL" || status === "PAUSED_NEXT_SESSION") && totalLots === 0) {
          const otmNum = Number(cfg.otm_pct || 0);
          const stLbl = cfgIsFut
            ? `${optStrategyDisplayName(cfg.strategy_type, cfg.side)} (PERP)`
            : cfg.strategy_type === "strangle"
            ? `STRANGLE (±${otmNum || 2}% OTM)`
            : optIsSingleLeg(cfg.strategy_type)
            ? `${optStrategyDisplayName(cfg.strategy_type, cfg.side)}${otmNum === 0 ? " (ATM)" : otmNum > 0 ? ` (${otmNum}% OTM)` : ` (${Math.abs(otmNum)}% ITM)`}`
            : "STRADDLE (ATM)";
          subEl.innerHTML = `${optDirBadgeHtml(cfg.side, cfg.strategy_type)} <span>NEXT 5:31 PM AUTO-START: ${cfg.mode.toUpperCase()} ${cfg.underlying} ${stLbl}${cfgIsFut ? "" : ` (${(cfg.expiry_bucket || "").toUpperCase()})`}${levTag}</span>`;
        } else {
          const nextTxt = m.next_tranche_trigger ? ` · Next Ladder: $${m.next_tranche_trigger.toFixed(2)}` : "";
          const ncSideDiff = cfg.reenter_side && cfg.reenter_side !== cfg.side;
          const ncAssetDiff = cfg.reenter_underlying && cfg.reenter_underlying !== cfg.underlying;
          const ncExpDiff = cfg.reenter_expiry_bucket && cfg.reenter_expiry_bucket !== cfg.expiry_bucket;
          const ncStDiff =
            cfg.reenter_strategy_type &&
            (cfg.reenter_strategy_type !== cfg.strategy_type ||
              (cfg.reenter_otm_pct !== null && cfg.reenter_otm_pct !== undefined && Number(cfg.reenter_otm_pct) !== Number(cfg.otm_pct ?? 0)));
          let nextCycleTxt = "";
          if (ncSideDiff || ncAssetDiff || ncExpDiff || ncStDiff) {
            const ncSideRaw = cfg.reenter_side || cfg.side;
            const ncAsset = cfg.reenter_underlying || cfg.underlying;
            const ncSt = cfg.reenter_strategy_type || cfg.strategy_type;
            const ncOtmNum = Number(cfg.reenter_otm_pct ?? cfg.otm_pct ?? (ncSt === "strangle" ? 2 : 0));
            const ncOtm =
              ncSt === "strangle"
                ? ` (±${ncOtmNum || 2}% OTM)`
                : optIsSingleLeg(ncSt)
                ? ncOtmNum === 0
                  ? " (ATM)"
                  : ncOtmNum > 0
                  ? ` (${ncOtmNum}% OTM)`
                  : ` (${Math.abs(ncOtmNum)}% ITM)`
                : " (ATM)";
            const ncExp = (cfg.reenter_expiry_bucket || cfg.expiry_bucket || "").toUpperCase();
            nextCycleTxt = ` · Next Cycle: ${optStrategyDisplayName(ncSt, ncSideRaw)}${ncOtm} · ${ncAsset} (${ncExp})`;
          }
          const diffRulesCount = Number(snap.upcoming_rules_diff_count || 0);
          const hasAct = totalLots > 0 && (running || status === "STOPPED" || status === "EXITING_RETRY");
          const rulesQueuedTxt = hasAct && diffRulesCount > 0 ? ` · Next Rules: ${diffRulesCount} queued` : "";
          const reTxt = ` · Re-Enter: ${cfg.auto_reenter ? "ON" : "OFF"}${nextCycleTxt}${rulesQueuedTxt}`;
          subEl.innerHTML = `${optDirBadgeHtml(cfg.side, cfg.strategy_type)} <span>${cfg.mode.toUpperCase()} ${optStrategyDisplayName(cfg.strategy_type, cfg.side)}${levTag} · ${cfgContracts}${nextTxt}${reTxt}</span>`;
        }
      } else {
        subEl.textContent = "Configure 1-leg or 2-leg options strategy, expiry, ladder tranches, and TP/SL rules. All orders execute at MARKET.";
      }
    }

    // Dynamic Active Entered Contracts Bar (always clearly shows exact entered FUT / CE / PE contract(s)!)
    const enteredBar = document.getElementById("optEnteredBar");
    const trContractsLbl = document.getElementById("optTrancheContractsLbl");
    const q = snap.quotes || {};
    const cfgIsFut = !!(cfg && optIsFuture(cfg.strategy_type));
    const cfgIsMulti = !!(cfg && optIsMultiLeg(cfg.strategy_type) && Array.isArray(cfg.legs) && cfg.legs.length >= 2);
    const cfgHasC = !cfg || (!cfgIsMulti && optHasCall(cfg.strategy_type));
    const cfgHasP = !cfg || (!cfgIsMulti && optHasPut(cfg.strategy_type));
    const cfgIs1L = !!(cfg && optIsSingleLeg(cfg.strategy_type));
    const cfgContracts = cfg
      ? (cfgIsMulti
          ? cfg.legs.map((l) => `${l.side === "buy" ? "+" : "-"}${l.qty_mult || 1} ${l.symbol}`).join(" ")
          : cfgIsFut
          ? (cfg.future_symbol || `${cfg.underlying}USD`)
          : [cfgHasC ? cfg.call_symbol : "", cfgHasP ? cfg.put_symbol : ""].filter(Boolean).join(" + "))
      : "";
    if (enteredBar) {
      if (cfg && totalLots > 0 && (running || status === "STOPPED" || status === "EXITING_RETRY")) {
        enteredBar.classList.remove("hidden");
        const tagEl = document.getElementById("optEnteredTag");
        const fWrap = document.getElementById("optEnteredFutWrap");
        const cWrap = document.getElementById("optEnteredCallWrap");
        const plusEl = document.getElementById("optEnteredPlus");
        const pWrap = document.getElementById("optEnteredPutWrap");
        const mWrap = document.getElementById("optEnteredMultiWrap");
        const fSymEl = document.getElementById("optEnteredFutSym");
        const fQEl = document.getElementById("optEnteredFutQ");
        const cSymEl = document.getElementById("optEnteredCallSym");
        const pSymEl = document.getElementById("optEnteredPutSym");
        const cQEl = document.getElementById("optEnteredCallQ");
        const pQEl = document.getElementById("optEnteredPutQ");
        const metaEl = document.getElementById("optEnteredMeta");
        if (fWrap) fWrap.classList.toggle("hidden", !cfgIsFut);
        if (cWrap) cWrap.classList.toggle("hidden", !cfgHasC);
        if (pWrap) pWrap.classList.toggle("hidden", !cfgHasP);
        if (plusEl) plusEl.classList.toggle("hidden", cfgIs1L || cfgIsMulti);
        if (mWrap) {
          mWrap.classList.toggle("hidden", !cfgIsMulti);
          if (cfgIsMulti) {
            mWrap.innerHTML = cfg.legs
              .map((l) => `<span class="opt-entered-multi-pill ${l.side === "buy" ? "buy" : "sell"}">${l.side === "buy" ? "+" : "-"}${l.qty_mult || 1} ${l.symbol}</span>`)
              .join("");
          }
        }
        if (tagEl) {
          tagEl.textContent = status.startsWith("EXITED_")
            ? `LAST EXITED (CYCLE #${cyc})`
            : `ENTERED CONTRACT${cfgIs1L ? "" : "S"} (CYCLE #${cyc})`;
        }
        if (fSymEl) fSymEl.textContent = cfg.future_symbol || `${cfg.underlying}USD`;
        if (fQEl) {
          fQEl.textContent = cfgIsFut && q.ok ? `(B:${fmtPx(q.future_bid)} / A:${fmtPx(q.future_ask)} / LTP:${fmtPx(q.future_ltp || q.future_mark)})` : "";
        }
        if (cSymEl) cSymEl.textContent = cfg.call_symbol || "--";
        if (pSymEl) pSymEl.textContent = cfg.put_symbol || "--";
        if (cQEl) {
          cQEl.textContent = cfgHasC && q.ok ? `(B:${fmtPx(q.call_bid)} / A:${fmtPx(q.call_ask)} / LTP:${fmtPx(q.call_ltp || q.call_mark)})` : "";
        }
        if (pQEl) {
          pQEl.textContent = cfgHasP && q.ok ? `(B:${fmtPx(q.put_bid)} / A:${fmtPx(q.put_ask)} / LTP:${fmtPx(q.put_ltp || q.put_mark)})` : "";
        }
        if (metaEl) {
          const expShort = cfgIsFut ? "PERP" : (cfg.expiry_bucket || "").toUpperCase();
          const levTag = cfgIsFut || cfg.side === "sell" ? ` · ${Number(cfg.leverage || 100)}x` : "";
          metaEl.innerHTML = `${optDirBadgeHtml(cfg.side, cfg.strategy_type)} <span>${cfg.mode.toUpperCase()} · ${expShort}${levTag} · ${totalLots} LOT${totalLots === 1 ? "" : "S"}</span>`;
        }
        if (trContractsLbl) {
          trContractsLbl.textContent = cfgContracts;
        }
      } else {
        enteredBar.classList.add("hidden");
        if (trContractsLbl) trContractsLbl.textContent = "";
      }
    }

    // Dynamic live quote push into #optSpecCard when selected legs & direction match active strategy
    if (cfg && q.ok) {
      const cfgIsMulti = optIsMultiLeg(cfg.strategy_type);
      const selC = document.getElementById("optCallSelect")?.value || state.opt.callSymbol;
      const selP = document.getElementById("optPutSelect")?.value || state.opt.putSymbol;
      const fmtSignedComb = (v) => {
        const n = Number(v || 0);
        return `${n >= 0 ? "+" : "-"}$${Math.abs(n).toFixed(2)}`;
      };
      const elCombLbl = document.getElementById("optSpecCombLbl");
      const elComb = document.getElementById("optSpecCombPx");
      const elCost = document.getElementById("optSpecLotCost");
      const elCostLbl = document.getElementById("optSpecLotCostLbl");
      const elSpot = document.getElementById("optSpotVal");
      const ps = cfg.price_source === "ltp" ? "ltp" : "bid_ask";

      if (cfgIsMulti && state.opt.strategyType === cfg.strategy_type && state.opt.side === cfg.side && Array.isArray(q.legs) && q.legs.length >= 2) {
        const selLegs = Array.isArray(state.opt.multiLegs) ? state.opt.multiLegs : [];
        const legsMatch =
          selLegs.length === 0 ||
          (selLegs.length === q.legs.length &&
            selLegs.every((sl, i) => String(sl.symbol || "").toUpperCase() === String(q.legs[i]?.symbol || "").toUpperCase()));
        if (legsMatch) {
          const mlBox = document.getElementById("optSpecMultiLegs");
          if (mlBox) {
            mlBox.innerHTML = q.legs
              .map((l) => {
                const sideCls = l.side === "buy" ? "buy" : "sell";
                const qTag = `${l.side === "buy" ? "+" : "-"}${l.qty_mult}`;
                return `<div class="opt-spec-multileg-row">
                  <span class="opt-leg-side-pill ${sideCls}">${qTag}</span>
                  <strong>${l.symbol}</strong>
                  <span class="opt-spec-px">B:${fmtPx(l.bid)} / A:${fmtPx(l.ask)} / LTP:${fmtPx(l.ltp || l.mark)}</span>
                </div>`;
              })
              .join("");
          }
          if (elCombLbl) {
            elCombLbl.textContent =
              ps === "ltp"
                ? cfg.side === "sell" ? "NET CREDIT (LTP)" : "NET DEBIT (LTP)"
                : cfg.side === "sell" ? "NET CREDIT / EXIT" : "NET DEBIT / EXIT";
          }
          if (elComb) {
            const entPx = Number(q.combined_entry_px ?? 0);
            const extPx = Number(q.combined_exit_px ?? entPx);
            elComb.textContent =
              ps === "ltp"
                ? fmtSignedComb(entPx)
                : `${fmtSignedComb(entPx)} / ${fmtSignedComb(extPx)}`;
          }
          if (elCost) {
            const cv = Number(cfg.contract_value || 0.001);
            const spotPx = Number(q.spot_price || 0);
            const effLev = Math.max(1, Number(state.opt.leverage || cfg.leverage || 100));
            let mlCost = 0;
            for (const l of q.legs) {
              const qm = Math.max(1, Number(l.qty_mult || 1));
              const ePx = Number(l.entry_px || 0);
              if (l.side === "buy") {
                mlCost += qm * ePx * cv;
              } else {
                mlCost += qm * ((spotPx * cv) / effLev + ePx * cv);
              }
            }
            if (mlCost > 0) elCost.textContent = `$${mlCost.toFixed(4)}`;
            if (elCostLbl) elCostLbl.textContent = `1 LOT MARGIN (${effLev}x)`;
          }
          if (elSpot && q.spot_price > 0) {
            elSpot.textContent = `$${Number(q.spot_price).toLocaleString()}`;
          }
        }
      } else if (!cfgIsMulti) {
        const matchC = cfgIsFut || !cfgHasC || selC === cfg.call_symbol;
        const matchP = cfgIsFut || !cfgHasP || selP === cfg.put_symbol;
        if (state.opt.strategyType === cfg.strategy_type && matchC && matchP && state.opt.side === cfg.side) {
          const elFutPx = document.getElementById("optSpecFutPx");
          const elCallPx = document.getElementById("optSpecCallPx");
          const elPutPx = document.getElementById("optSpecPutPx");
          const entTag = ps === "ltp" ? "LTP" : cfg.side === "buy" ? "ASK" : "BID";
          const extTag = ps === "ltp" ? "LTP" : cfg.side === "buy" ? "BID" : "ASK";
          const legMult = optLegCount(cfg.strategy_type);
          if (cfgIsFut && elFutPx) {
            const fr = q.funding_rate !== undefined && q.funding_rate !== null ? ` · F:${(Number(q.funding_rate) * 100).toFixed(4)}%` : "";
            elFutPx.textContent = `B:${fmtPx(q.future_bid)} / A:${fmtPx(q.future_ask)} / LTP:${fmtPx(q.future_ltp || q.future_mark)}${fr}`;
          }
          if (cfgHasC && elCallPx) elCallPx.textContent = `B:${fmtPx(q.call_bid)} / A:${fmtPx(q.call_ask)} / LTP:${fmtPx(q.call_ltp || q.call_mark)}`;
          if (cfgHasP && elPutPx) elPutPx.textContent = `B:${fmtPx(q.put_bid)} / A:${fmtPx(q.put_ask)} / LTP:${fmtPx(q.put_ltp || q.put_mark)}`;
          if (elCombLbl) {
            elCombLbl.textContent = ps === "ltp" ? (cfgIsFut ? "PRICE (LTP)" : cfgIs1L ? "PREMIUM (LTP)" : "SPREAD (LTP)") : `ENTRY (${entTag}) / EXIT (${extTag})`;
          }
          if (elComb && q.combined_entry_px > 0) {
            elComb.textContent =
              ps === "ltp"
                ? `$${Number(q.combined_entry_px).toFixed(2)}`
                : `$${Number(q.combined_entry_px).toFixed(2)} / $${Number(q.combined_exit_px || q.combined_entry_px).toFixed(2)}`;
          }
          if (elCost && q.combined_entry_px > 0) {
            const cv = Number(cfg.contract_value || 0.001);
            const effLev = cfgIsFut || cfg.side === "sell" ? Math.max(1, Number(state.opt.leverage || cfg.leverage || 100)) : 1;
            const lotC = cfgIsFut
              ? (Number(q.combined_entry_px) * cv) / effLev
              : cfg.side === "sell"
              ? Math.max(Number(q.combined_entry_px) * cv, (legMult * Number(q.spot_price || 0) * cv) / effLev + Number(q.combined_entry_px) * cv)
              : Number(q.combined_entry_px) * cv;
            elCost.textContent = `$${lotC.toFixed(4)}`;
            if (elCostLbl) {
              elCostLbl.textContent = cfgIsFut || cfg.side === "sell" ? `1 LOT MARGIN (${effLev}x)` : "1 LOT COST";
            }
          }
          if (elSpot && q.spot_price > 0) {
            elSpot.textContent = `$${Number(q.spot_price).toLocaleString()}`;
          }
        }
      }
    }

    // Control buttons enable/disable
    const btnStart = document.getElementById("btnOptStart");
    const btnStop = document.getElementById("btnOptStop");
    const btnExit = document.getElementById("btnOptForceExit");
    const btnReset = document.getElementById("btnOptReset");
    if (btnStart) {
      btnStart.disabled = running;
      btnStart.textContent = status === "STOPPED" && totalLots > 0 ? "▶ RESUME" : "▶ START";
    }
    if (btnStop) btnStop.disabled = !running && status !== "PAUSED_SESSION_SL" && status !== "PAUSED_NEXT_SESSION" && status !== "PAUSED_SCHEDULE_WINDOW";
    if (btnExit) btnExit.disabled = !(totalLots > 0 || running || status === "EXITING_RETRY" || status === "PAUSED_SESSION_SL" || status === "PAUSED_NEXT_SESSION" || status === "PAUSED_SCHEDULE_WINDOW") || status.startsWith("EXITED_");
    if (btnReset) btnReset.disabled = running;
    renderOptionsScheduleUI(snap);

    // Panel 2 Scope Indicator Pill (UPCOMING CYCLE ONLY when a position is open)
    const hasActivePos = optHasActiveOpenCycle(snap);
    const diffRulesCount = Number(snap.upcoming_rules_diff_count || 0);
    const p2ScopeBadge = document.getElementById("optPanel2ScopeBadge");
    if (p2ScopeBadge) {
      p2ScopeBadge.classList.toggle("hidden", !hasActivePos);
      if (hasActivePos) {
        p2ScopeBadge.textContent = diffRulesCount > 0 ? `UPCOMING CYCLE · ${diffRulesCount} QUEUED` : "UPCOMING CYCLE ONLY";
        p2ScopeBadge.className = `opt-scope-pill${diffRulesCount > 0 ? " queued" : ""}`;
      }
    }

    // SL, Trailing SL & Daily Session SL Limit Badges (Panel 2 shows UPCOMING rules when position is open)
    const tslActiveValid = !!(
      m.tsl_active &&
      m.trailing_sl_pnl_pct !== null &&
      m.trailing_sl_pnl_pct !== undefined &&
      Number(m.trailing_sl_pnl_pct) >= 0
    );
    const slTrailedValid = !!(
      m.sl_trailed_active &&
      m.effective_sl_pnl_pct !== null &&
      m.effective_sl_pnl_pct !== undefined &&
      m.effective_sl_spread_px !== null &&
      m.effective_sl_spread_px !== undefined &&
      !tslActiveValid
    );
    const slBadge = document.getElementById("optSlRuleBadge");
    if (slBadge) {
      if (hasActivePos) {
        const upMt = Math.max(1, Math.round(Number(document.getElementById("optMaxTranches")?.value || 3)));
        slBadge.textContent = upMt <= 1 ? "UPCOMING · ON T1" : "UPCOMING · AFTER ALL TRANCHES";
        slBadge.className = "opt-rule-badge locked";
      } else if (tslActiveValid) {
        const fl = Number(m.trailing_sl_pnl_pct);
        const lockLbl = fl <= 0.001 ? "COST-TO-COST (0%)" : `PROFIT LOCKED +${fl.toFixed(1)}%`;
        slBadge.textContent = `${lockLbl} (PEAK +${Number(m.peak_pnl_pct || 0).toFixed(1)}%)`;
        slBadge.className = "opt-rule-badge ok";
      } else if (slTrailedValid && m.sl_enabled) {
        slBadge.textContent = `TRAILING ${Number(m.effective_sl_pnl_pct).toFixed(1)}% (PEAK +${Number(m.peak_pnl_pct || 0).toFixed(1)}%)`;
        slBadge.className = "opt-rule-badge armed";
      } else if (m.sl_enabled) {
        slBadge.textContent = "ACTIVE";
        slBadge.className = "opt-rule-badge armed";
      } else {
        slBadge.textContent = "WAITING FOR ALL TRANCHES";
        slBadge.className = "opt-rule-badge locked";
      }
    }

    const tslBadge = document.getElementById("optTslBadge");
    if (tslBadge) {
      const upTslOn = !!document.getElementById("optTslEnabled")?.checked;
      const tslOn = hasActivePos ? upTslOn : cfg ? !!cfg.tsl_enabled : upTslOn;
      const actRaw = document.getElementById("optTslActivate")?.value;
      const trRaw = document.getElementById("optTslTrail")?.value;
      const tslAct = hasActivePos
        ? actRaw !== "" && actRaw !== undefined ? Number(actRaw) : 10
        : cfg
        ? Number(cfg.tsl_activate_pct ?? 10)
        : actRaw !== "" && actRaw !== undefined
        ? Number(actRaw)
        : 10;
      const tslTr = hasActivePos
        ? trRaw !== "" && trRaw !== undefined ? Number(trRaw) : 5
        : cfg
        ? Number(cfg.tsl_trail_pct ?? 5)
        : trRaw !== "" && trRaw !== undefined
        ? Number(trRaw)
        : 5;
      const effAct = hasActivePos ? Math.max(tslAct, tslTr) : Number(m.tsl_effective_activate_pct ?? Math.max(tslAct, tslTr));
      if (hasActivePos) {
        tslBadge.textContent = tslOn ? `NEXT: STARTS @ +${effAct}%` : "NEXT: OFF";
        tslBadge.className = "opt-rule-badge locked";
      } else if (!tslOn) {
        tslBadge.textContent = "OFF";
        tslBadge.className = "opt-rule-badge locked";
      } else if (tslActiveValid) {
        const fl = Number(m.trailing_sl_pnl_pct);
        tslBadge.textContent = fl <= 0.001 ? "COST-TO-COST" : `LOCKED +${fl.toFixed(1)}%`;
        tslBadge.className = "opt-rule-badge ok";
      } else if (slTrailedValid) {
        tslBadge.textContent = `TRAIL SL · C2C @ +${effAct}%`;
        tslBadge.className = "opt-rule-badge locked";
      } else {
        tslBadge.textContent = `STARTS @ +${effAct}%`;
        tslBadge.className = "opt-rule-badge locked";
      }
    }
    updateOptionsTslHint();

    const sessBadge = document.getElementById("optSessionSlBadge");
    const sessHint = document.getElementById("optSessionHint");
    if (sessBadge) {
      const maxS = Number(sess.max_sls ?? cfg?.max_session_sls ?? 0);
      const cntS = Number(sess.sl_count || 0);
      const autoResOn = sess.auto_resume_next_session !== undefined ? !!sess.auto_resume_next_session : !!state.opt.autoResumeNextSession;
      const baseHint = autoResOn ? "5:30 PM–5:30 PM IST · Resumes 5:31 PM" : "5:30 PM–5:30 PM IST · Auto-start OFF";
      if (status === "PAUSED_NEXT_SESSION") {
        sessBadge.textContent = `⏸ → ${sess.resume_label || "5:31 PM"}`;
        sessBadge.className = "opt-rule-badge armed";
        if (sessHint) sessHint.textContent = baseHint;
      } else if (maxS <= 0) {
        sessBadge.textContent = "UNLIMITED";
        sessBadge.className = "opt-rule-badge locked";
        if (sessHint) sessHint.textContent = baseHint;
      } else if (status === "PAUSED_SESSION_SL") {
        sessBadge.textContent = `⏸ ${cntS}/${maxS} → ${sess.resume_label || "5:31 PM"}`;
        sessBadge.className = "opt-rule-badge armed";
        if (sessHint) sessHint.textContent = baseHint;
      } else {
        sessBadge.textContent = `SLs: ${cntS} / ${maxS}`;
        sessBadge.className = cntS > 0 ? "opt-rule-badge armed" : "opt-rule-badge ok";
        if (sessHint) sessHint.textContent = baseHint;
      }
    }

    // Refresh Running Rules Edit Pop-Up live telemetry (context + badges) without touching edited inputs
    const runEditModal = document.getElementById("modalOptEditRunningRules");
    if (runEditModal && !runEditModal.classList.contains("hidden")) {
      updateRunEditModalPreview();
    }

    // KPI Strip
    const setKpi = (id, text, cls = "") => {
      const el = document.getElementById(id);
      if (el) {
        el.textContent = text;
        el.className = `opt-kpi-val ${cls}`.trim();
      }
    };
    const maxT = m.max_tranches || Number(document.getElementById("optMaxTranches")?.value || 3);
    setKpi("optKpiTranches", `${m.entered_tranches || 0} / ${maxT}`, snap.entries_complete ? "amber" : "");
    setKpi("optKpiLots", totalLots > 0 ? totalLots.toLocaleString() : "0");
    const effPs = cfg?.price_source || state.opt.priceSource || "bid_ask";
    const effSide = cfg?.side || state.opt.side || "buy";
    const kpi1L = cfg ? optIsSingleLeg(cfg.strategy_type) : optIsSingleLeg(state.opt.strategyType);
    const kpiFut = cfg ? optIsFuture(cfg.strategy_type) : optIsFuture(state.opt.strategyType);
    const kpiMulti = cfg ? optIsMultiLeg(cfg.strategy_type) : optIsMultiLeg(state.opt.strategyType);
    const exitBasis = effPs === "ltp" ? "LTP" : kpiMulti ? "BID/ASK" : (m.exit_px_basis || (effSide === "buy" ? "BID" : "ASK"));
    const entryBasis = effPs === "ltp" ? "LTP" : kpiMulti ? "BID/ASK" : (m.entry_px_basis || (effSide === "buy" ? "ASK" : "BID"));
    const liveLblEl = document.getElementById("optKpiLiveCombLbl");
    const nextLblEl = document.getElementById("optKpiNextTrigLbl");
    const avgEntLblEl = document.getElementById("optKpiAvgEntLbl");
    const costLblEl = document.getElementById("optKpiCostLbl");
    const pnlLblEl = document.getElementById("optKpiPnlLbl");
    const tgtLblEl = document.getElementById("optKpiTargetLbl");
    const slLblEl = document.getElementById("optKpiSlLbl");
    if (liveLblEl) liveLblEl.textContent = kpi1L ? `LIVE (${exitBasis})` : `LIVE COMB (${exitBasis})`;
    if (nextLblEl) nextLblEl.textContent = `NEXT LADDER (${entryBasis})`;
    if (avgEntLblEl) avgEntLblEl.textContent = kpi1L ? "AVG ENTRY" : "AVG COMB ENTRY";
    if (costLblEl) costLblEl.textContent = kpiFut ? "MARGIN DEPLOYED" : kpi1L ? "ENTRY COST" : "COMBINED COST";
    if (pnlLblEl) pnlLblEl.textContent = kpiFut ? "LIVE PnL (ROE)" : kpi1L ? "LIVE PnL" : "COMBINED PnL";
    if (tgtLblEl) tgtLblEl.textContent = kpi1L ? "TARGET PX" : "TARGET SPREAD";
    if (slLblEl) slLblEl.textContent = kpi1L ? "SL PX" : "SL SPREAD";

    const fmtKpiPx = (val, signed) => {
      const n = Number(val);
      if (!isFinite(n)) return "--";
      if (!signed) return `$${n.toFixed(2)}`;
      if (Math.abs(n) < 0.005) return "$0.00";
      return `${n > 0 ? "+" : "-"}$${Math.abs(n).toFixed(2)}`;
    };
    const hasAvgEnt = kpiMulti ? (totalLots > 0 && m.avg_combined_entry !== null && m.avg_combined_entry !== undefined) : Number(m.avg_combined_entry) > 0;
    const hasLiveComb = kpiMulti
      ? ((totalLots > 0 || q.ok) && m.live_combined_px !== null && m.live_combined_px !== undefined && isFinite(Number(m.live_combined_px)))
      : Number(m.live_combined_px) > 0;
    setKpi("optKpiAvgEnt", hasAvgEnt ? fmtKpiPx(m.avg_combined_entry, kpiMulti && Number(m.avg_combined_entry) <= 0) : "--");
    setKpi("optKpiLiveComb", hasLiveComb ? fmtKpiPx(m.live_combined_px, kpiMulti && Number(m.live_combined_px) <= 0) : "--", "amber");
    if (totalLots > 0) {
      const tpTag = cfg && cfg.tp_value > 0 ? (cfg.tp_mode === "pct" ? ` (+${cfg.tp_value}%)` : ` (+$${cfg.tp_value})`) : "";
      const slTag = cfg && cfg.sl_value > 0 ? (cfg.sl_mode === "pct" ? ` (-${cfg.sl_value}%)` : ` (-$${cfg.sl_value})`) : "";
      const totalCost = Number(m.total_entry_cost || 0);
      const expProfit =
        cfg && cfg.tp_value > 0
          ? cfg.tp_mode === "pnl"
            ? Number(cfg.tp_value)
            : totalCost * (Number(cfg.tp_value) / 100)
          : null;
      const expLoss =
        cfg && cfg.sl_value > 0
          ? cfg.sl_mode === "pnl"
            ? Number(cfg.sl_value)
            : totalCost * (Number(cfg.sl_value) / 100)
          : null;
      setKpi(
        "optKpiTargetSpread",
        m.target_spread_px !== null && m.target_spread_px !== undefined ? `$${Number(m.target_spread_px).toFixed(2)}${tpTag}` : "--",
        "green"
      );
      setKpi(
        "optKpiExpProfit",
        expProfit !== null ? `+$${expProfit.toFixed(2)}` : "--",
        "green"
      );
      const tslArmed = !!(tslActiveValid && m.tsl_spread_px !== null && m.tsl_spread_px !== undefined);
      if (tslArmed) {
        const fl = Number(m.trailing_sl_pnl_pct);
        const lUsd = Number(m.tsl_locked_usd || 0);
        setKpi(
          "optKpiSlSpread",
          `$${Number(m.tsl_spread_px).toFixed(2)} (TSL ${fl <= 0.001 ? "C2C" : `+${fl.toFixed(1)}%`})`,
          "green"
        );
        setKpi(
          "optKpiExpLoss",
          `${lUsd <= 0.001 ? "$0.00" : `+$${Math.abs(lUsd).toFixed(2)}`} (LOCK)`,
          "green"
        );
      } else if (slTrailedValid) {
        const esl = Number(m.effective_sl_pnl_pct);
        const eUsd = Math.abs(Number(m.effective_sl_loss_usd || 0));
        setKpi(
          "optKpiSlSpread",
          `$${Number(m.effective_sl_spread_px).toFixed(2)} (TRAIL ${esl.toFixed(1)}%)`,
          m.sl_enabled ? "amber" : "amber"
        );
        setKpi(
          "optKpiExpLoss",
          `-$${eUsd.toFixed(2)} (TRAIL)`,
          m.sl_enabled ? "amber" : "amber"
        );
      } else {
        setKpi(
          "optKpiSlSpread",
          m.sl_spread_px !== null && m.sl_spread_px !== undefined ? `$${Number(m.sl_spread_px).toFixed(2)}${slTag}` : "--",
          m.sl_enabled ? "red" : "amber"
        );
        setKpi(
          "optKpiExpLoss",
          expLoss !== null ? `-$${expLoss.toFixed(2)}` : "--",
          m.sl_enabled ? "red" : "amber"
        );
      }
    }
    if (!document.getElementById("modalOptAnalytics")?.classList.contains("hidden")) {
      renderOptionsAnalyticsModal();
    }
    setKpi("optKpiCost", `$${Number(m.total_entry_cost || 0).toFixed(2)}`);

    if (totalLots <= 0) {
      setKpi("optKpiPnl", "$0.00 (0.00%)", "");
      setKpi("optKpiTargetSpread", "--", "");
      setKpi("optKpiExpProfit", "--", "");
      setKpi("optKpiSlSpread", "--", "");
      setKpi("optKpiExpLoss", "--", "");
    } else {
      const pnlUsd = Number(m.combined_pnl_usd || 0);
      const pnlPct = Number(m.combined_pnl_pct || 0);
      const pnlSign = pnlUsd >= 0 ? "+" : "";
      const pnlCls = pnlUsd > 0 ? "green" : pnlUsd < 0 ? "red" : "";
      setKpi("optKpiPnl", `${pnlSign}$${pnlUsd.toFixed(2)} (${pnlSign}${pnlPct.toFixed(2)}%)`, pnlCls);
    }
    setKpi("optKpiNextTrig", m.next_tranche_trigger ? `$${Number(m.next_tranche_trigger).toFixed(2)}` : snap.entries_complete ? "COMPLETE" : "--", "cyan");
    if (tslActiveValid) {
      const fl = Number(m.trailing_sl_pnl_pct);
      setKpi("optKpiSlState", fl <= 0.001 ? "🔒 TSL C2C (0%)" : `🔒 TSL +${fl.toFixed(1)}%`, "green");
    } else if (slTrailedValid) {
      const esl = Number(m.effective_sl_pnl_pct);
      setKpi("optKpiSlState", m.sl_enabled ? `⚡ TRAIL ${esl.toFixed(1)}%` : "🔒 LOCKED", "amber");
    } else {
      setKpi("optKpiSlState", m.sl_enabled ? "⚡ ARMED" : "🔒 LOCKED", m.sl_enabled ? "red" : "amber");
    }

    const availEl = document.getElementById("optLiveAvailVal");
    if (availEl) {
      const av = Number(snap.available_balance ?? state.opt.availBalance ?? 0);
      availEl.textContent = `$${av.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    }

    // Per-Tranche Table
    const tbT = document.getElementById("tbodyOptTranches");
    if (tbT) {
      const list = m.tranches || [];
      if (!list.length) {
        const emptyMsg =
          status === "PAUSED_SESSION_SL"
            ? `No open tranches — paused after hitting Daily Max SLs (auto-starts ${sess.resume_label || "5:31 PM IST"}).`
            : status === "PAUSED_NEXT_SESSION"
            ? `No open tranches — paused (${pauseLbl}) · auto-starts fresh next session at ${sess.resume_label || "5:31 PM IST"}.`
            : status.startsWith("EXITED_")
            ? "Position exited — no open tranches. Click ▶ START to deploy a new strategy."
            : "No tranches entered yet. Click ▶ START to deploy strategy at MARKET.";
        tbT.innerHTML = `<tr><td colspan="10" class="empty-td">${emptyMsg}</td></tr>`;
      } else {
        tbT.innerHTML = list
          .map((t) => {
            const tm = fmtDateTimeShort(t.ts);
            const pUsd = Number(t.pnl_usd || 0);
            const pPct = Number(t.pnl_pct || 0);
            const sgn = pUsd >= 0 ? "+" : "";
            const cls = pUsd >= 0 ? "green" : "red";
            const hasMl = Array.isArray(t.legs) && t.legs.length > 0;
            const callTxt = hasMl
              ? t.legs.filter((l) => l.role === "call").map((l) => `${l.side === "buy" ? "+" : "-"}${l.qty_mult}@${Number(l.fill_px || 0).toFixed(1)}`).join(" / ") || "—"
              : (t.call_symbol ? Number(t.call_fill_px || 0).toFixed(2) : "—");
            const putTxt = hasMl
              ? t.legs.filter((l) => l.role === "put").map((l) => `${l.side === "buy" ? "+" : "-"}${l.qty_mult}@${Number(l.fill_px || 0).toFixed(1)}`).join(" / ") || "—"
              : (t.put_symbol ? Number(t.put_fill_px || 0).toFixed(2) : "—");
            return `<tr>
              <td><strong>T${t.tranche_no}</strong></td>
              <td>${tm}</td>
              <td>Avail/${t.allocation_divisor} ($${Number(t.budget_usd || 0).toFixed(2)})</td>
              <td class="num"><strong>${Number(t.lots || 0).toLocaleString()}</strong></td>
              <td class="num${(hasMl || t.call_symbol) ? "" : " muted"}">${callTxt}</td>
              <td class="num${(hasMl || t.put_symbol) ? "" : " muted"}">${putTxt}</td>
              <td class="num amber"><strong>${Number(t.combined_entry_px || 0).toFixed(2)}</strong></td>
              <td class="num">${Number(t.live_combined_px || 0).toFixed(2)}</td>
              <td class="num">$${Number(t.cost_usd || 0).toFixed(2)}</td>
              <td class="num ${cls}"><strong>${sgn}$${pUsd.toFixed(2)} (${sgn}${pPct.toFixed(2)}%)</strong></td>
            </tr>`;
          })
          .join("");
      }
    }

    // Event Log Table
    const tbL = document.getElementById("tbodyOptLogs");
    if (tbL) {
      const logs = snap.logs || [];
      if (!logs.length) {
        tbL.innerHTML = '<tr><td colspan="3" class="empty-td">Strategy idle.</td></tr>';
      } else {
        tbL.innerHTML = logs
          .map((l) => {
            const tm = fmtDateTimeShort(l.ts);
            const ev = String(l.event || "");
            const evCls =
              ev.includes("TP") || ev === "TRANCHE_FILL" || ev === "START"
                ? "green"
                : ev.includes("SL") || ev.includes("ERROR") || ev.includes("EXIT")
                ? "red"
                : "amber";
            return `<tr>
              <td>${tm}</td>
              <td class="${evCls}"><strong>${ev}</strong></td>
              <td>${l.message || ""}</td>
            </tr>`;
          })
          .join("");
      }
    }
  }

  // =========================================================================
  // MOVING AVERAGE INDICATORS MANAGER (SHARED ACROSS ALL CHARTS)
  // =========================================================================
  const MA_STORAGE_KEY = "delta_chart_ma_indicators_v1";
  const MA_COLOR_PALETTE = ["#38bdf8", "#f5a623", "#a78bfa", "#34d399", "#f472b6", "#fb7185", "#facc15", "#e2e8f0"];
  const MA_TYPES = ["EMA", "SMA", "WMA", "HMA", "RMA", "DEMA", "TEMA", "VWMA"];
  const MA_SOURCES = [
    ["close", "Close"],
    ["open", "Open"],
    ["high", "High"],
    ["low", "Low"],
    ["hl2", "HL2"],
    ["hlc3", "HLC3"],
    ["ohlc4", "OHLC4"],
  ];

  function loadMaIndicators() {
    try {
      const raw = localStorage.getItem(MA_STORAGE_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      state.maIndicators = Array.isArray(parsed)
        ? parsed
            .filter((x) => x && MA_TYPES.includes(String(x.type || "").toUpperCase()))
            .map((x) => ({
              id: String(x.id || `ma_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`),
              type: String(x.type).toUpperCase(),
              length: Math.max(1, Math.min(500, Math.round(Number(x.length) || 20))),
              source: MA_SOURCES.some(([v]) => v === String(x.source || "").toLowerCase()) ? String(x.source).toLowerCase() : "close",
              color: typeof x.color === "string" && /^#[0-9a-fA-F]{6}$/.test(x.color) ? x.color.toLowerCase() : "#38bdf8",
              width: Math.max(1, Math.min(6, Number(x.width) || 1.5)),
              visible: x.visible !== false,
            }))
        : [];
    } catch (_) {
      state.maIndicators = [];
    }
  }

  function saveMaIndicators() {
    try {
      localStorage.setItem(MA_STORAGE_KEY, JSON.stringify(state.maIndicators || []));
    } catch (_) {}
  }

  function nextMaColor() {
    const used = new Set((state.maIndicators || []).map((m) => String(m.color || "").toLowerCase()));
    const free = MA_COLOR_PALETTE.find((c) => !used.has(c.toLowerCase()));
    return free || MA_COLOR_PALETTE[(state.maIndicators || []).length % MA_COLOR_PALETTE.length];
  }

  const ST_STORAGE_KEY = "delta_chart_supertrend_v1";
  const ST_SOURCES = [
    ["hl2", "HL2"],
    ["close", "Close"],
    ["hlc3", "HLC3"],
    ["ohlc4", "OHLC4"],
  ];

  function loadSupertrends() {
    try {
      const raw = localStorage.getItem(ST_STORAGE_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      state.supertrends = Array.isArray(parsed)
        ? parsed
            .filter((x) => x && typeof x === "object")
            .map((x) => ({
              id: String(x.id || `st_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`),
              atrPeriod: Math.max(1, Math.min(200, Math.round(Number(x.atrPeriod) || 10))),
              multiplier: Math.max(0.1, Math.min(20, Math.round((Number(x.multiplier) || 3) * 100) / 100)),
              source: ST_SOURCES.some(([v]) => v === String(x.source || "").toLowerCase()) ? String(x.source).toLowerCase() : "hl2",
              upColor: typeof x.upColor === "string" && /^#[0-9a-fA-F]{6}$/.test(x.upColor) ? x.upColor.toLowerCase() : "#10d984",
              downColor: typeof x.downColor === "string" && /^#[0-9a-fA-F]{6}$/.test(x.downColor) ? x.downColor.toLowerCase() : "#f87171",
              width: Math.max(1, Math.min(6, Number(x.width) || 2)),
              showFill: x.showFill !== false,
              showSignals: x.showSignals !== false,
              visible: x.visible !== false,
            }))
        : [];
    } catch (_) {
      state.supertrends = [];
    }
  }

  function saveSupertrends() {
    try {
      localStorage.setItem(ST_STORAGE_KEY, JSON.stringify(state.supertrends || []));
    } catch (_) {}
  }

  const VWAP_STORAGE_KEY = "delta_chart_vwap_v1";
  const VWAP_ANCHORS = [
    ["session_utc", "Daily (UTC)"],
    ["session_ist", "BTC 5:30 PM IST"],
    ["week", "Weekly"],
    ["visible", "Chart Start"],
  ];
  const VWAP_SOURCES = [
    ["hlc3", "HLC3"],
    ["hl2", "HL2"],
    ["close", "Close"],
    ["ohlc4", "OHLC4"],
  ];

  function loadVwaps() {
    try {
      const raw = localStorage.getItem(VWAP_STORAGE_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      state.vwaps = Array.isArray(parsed)
        ? parsed
            .filter((x) => x && typeof x === "object")
            .map((x) => ({
              id: String(x.id || `vwap_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`),
              anchor: VWAP_ANCHORS.some(([v]) => v === String(x.anchor || "")) ? String(x.anchor) : "session_utc",
              source: VWAP_SOURCES.some(([v]) => v === String(x.source || "").toLowerCase()) ? String(x.source).toLowerCase() : "hlc3",
              color: typeof x.color === "string" && /^#[0-9a-fA-F]{6}$/.test(x.color) ? x.color.toLowerCase() : "#a855f7",
              width: Math.max(1, Math.min(6, Number(x.width) || 2)),
              showBands: x.showBands !== false,
              bandMult: Math.max(0.5, Math.min(5, Math.round((Number(x.bandMult) || 1) * 10) / 10)),
              visible: x.visible !== false,
            }))
        : [];
    } catch (_) {
      state.vwaps = [];
    }
  }

  function saveVwaps() {
    try {
      localStorage.setItem(VWAP_STORAGE_KEY, JSON.stringify(state.vwaps || []));
    } catch (_) {}
  }

  const VP_STORAGE_KEY = "delta_chart_vp_indicators_v1";
  const VP_SCOPES = [
    ["visible", "VRVP (Visible)"],
    ["session_ist", "BTC 5:30 PM IST"],
    ["session_utc", "Daily (UTC)"],
    ["all", "Full Chart"],
  ];
  const DEFAULT_VP_PROFILES = [
    {
      id: "vp_default_vrvp",
      scope: "visible",
      rows: 36,
      valueAreaPct: 70,
      widthPct: 24,
      side: "right",
      upColor: "#22c58b",
      downColor: "#ef5b67",
      pocColor: "#f59e0b",
      vaColor: "#38bdf8",
      showPoc: true,
      showVa: true,
      visible: true,
    },
  ];

  function loadVolumeProfiles() {
    try {
      const raw = localStorage.getItem(VP_STORAGE_KEY);
      if (raw === null) {
        state.volumeProfiles = DEFAULT_VP_PROFILES.map((x) => ({ ...x }));
        return;
      }
      const parsed = JSON.parse(raw);
      const isHex = (c, fb) => (typeof c === "string" && /^#[0-9a-fA-F]{6}$/.test(c) ? c.toLowerCase() : fb);
      state.volumeProfiles = Array.isArray(parsed)
        ? parsed
            .filter((x) => x && typeof x === "object")
            .map((x) => ({
              id: String(x.id || `vp_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`),
              scope: VP_SCOPES.some(([v]) => v === String(x.scope || "")) ? String(x.scope) : "visible",
              rows: Math.max(12, Math.min(120, Math.round(Number(x.rows) || 36))),
              valueAreaPct: Math.max(50, Math.min(90, Math.round(Number(x.valueAreaPct) || 70))),
              widthPct: Math.max(10, Math.min(45, Math.round(Number(x.widthPct) || 24))),
              side: String(x.side || "right") === "left" ? "left" : "right",
              upColor: isHex(x.upColor, "#22c58b"),
              downColor: isHex(x.downColor, "#ef5b67"),
              pocColor: isHex(x.pocColor, "#f59e0b"),
              vaColor: isHex(x.vaColor, "#38bdf8"),
              showPoc: x.showPoc !== false,
              showVa: x.showVa !== false,
              visible: x.visible !== false,
            }))
        : [];
    } catch (_) {
      state.volumeProfiles = DEFAULT_VP_PROFILES.map((x) => ({ ...x }));
    }
  }

  function saveVolumeProfiles() {
    try {
      localStorage.setItem(VP_STORAGE_KEY, JSON.stringify(state.volumeProfiles || []));
    } catch (_) {}
  }

  function addVolumeProfile({
    scope = "visible",
    rows = 36,
    valueAreaPct = 70,
    widthPct = 24,
    side = "right",
    pocColor = "#f59e0b",
    showPoc = true,
    showVa = true,
  } = {}) {
    if (!Array.isArray(state.volumeProfiles)) state.volumeProfiles = [];
    const isHex = (c, fb) => (typeof c === "string" && /^#[0-9a-fA-F]{6}$/.test(c) ? c.toLowerCase() : fb);
    state.volumeProfiles.push({
      id: `vp_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      scope: VP_SCOPES.some(([v]) => v === String(scope || "")) ? String(scope) : "visible",
      rows: Math.max(12, Math.min(120, Math.round(Number(rows) || 36))),
      valueAreaPct: Math.max(50, Math.min(90, Math.round(Number(valueAreaPct) || 70))),
      widthPct: Math.max(10, Math.min(45, Math.round(Number(widthPct) || 24))),
      side: String(side || "right") === "left" ? "left" : "right",
      upColor: "#22c58b",
      downColor: "#ef5b67",
      pocColor: isHex(pocColor, "#f59e0b"),
      vaColor: "#38bdf8",
      showPoc: showPoc !== false,
      showVa: showVa !== false,
      visible: true,
    });
    saveVolumeProfiles();
    syncMaIndicatorsToCharts();
    renderVpManagerList();
  }

  function renderVpManagerList() {
    const host = document.getElementById("vpActiveList");
    if (!host) return;
    const list = state.volumeProfiles || [];
    if (!list.length) {
      host.innerHTML = '<div class="ma-empty">No Volume Profile added yet. Click a quick preset above to plot VRVP, POC &amp; Value Area.</div>';
      return;
    }
    host.innerHTML = list
      .map((vp) => {
        const scOpts = VP_SCOPES.map(([val, lbl]) => `<option value="${val}"${vp.scope === val ? " selected" : ""}>${lbl}</option>`).join("");
        const sideOpts = [["right", "Right"], ["left", "Left"]].map(([val, lbl]) => `<option value="${val}"${vp.side === val ? " selected" : ""}>${lbl}</option>`).join("");
        return `
        <div class="vp-row${vp.visible === false ? " is-hidden" : ""}" data-vp-id="${vp.id}">
          <button type="button" class="ma-eye-btn" data-vp-act="toggle" title="${vp.visible === false ? "Show" : "Hide"}">${vp.visible === false ? "○" : "●"}</button>
          <select data-vp-field="scope" title="Profile Scope" aria-label="Volume Profile scope">${scOpts}</select>
          <input type="number" data-vp-field="rows" value="${vp.rows}" min="12" max="120" step="2" title="Price Bins" aria-label="Volume Profile rows" />
          <input type="number" data-vp-field="valueAreaPct" value="${vp.valueAreaPct}" min="50" max="90" step="5" title="Value Area %" aria-label="Value Area percent" />
          <input type="number" data-vp-field="widthPct" value="${vp.widthPct}" min="10" max="45" step="2" title="Width %" aria-label="Histogram width percent" />
          <select data-vp-field="side" title="Dock Side" aria-label="Volume Profile side">${sideOpts}</select>
          <input type="color" class="qc-color-input" data-vp-field="pocColor" value="${vp.pocColor}" title="POC Color" aria-label="POC color" />
          <button type="button" class="st-flag-btn${vp.showPoc !== false ? " active" : ""}" data-vp-act="poc" title="Toggle Point of Control line">POC</button>
          <button type="button" class="st-flag-btn${vp.showVa !== false ? " active" : ""}" data-vp-act="va" title="Toggle Value Area (VAH/VAL) bands">VA</button>
          <button type="button" class="ma-del-btn" data-vp-act="delete" title="Remove Volume Profile">✕</button>
        </div>`;
      })
      .join("");

    host.querySelectorAll(".vp-row").forEach((row) => {
      const id = row.dataset.vpId;
      const item = state.volumeProfiles.find((x) => x.id === id);
      if (!item) return;
      row.querySelector('[data-vp-act="toggle"]')?.addEventListener("click", () => {
        item.visible = item.visible === false ? true : false;
        saveVolumeProfiles();
        syncMaIndicatorsToCharts();
        renderVpManagerList();
      });
      row.querySelector('[data-vp-act="poc"]')?.addEventListener("click", () => {
        item.showPoc = item.showPoc === false ? true : false;
        saveVolumeProfiles();
        syncMaIndicatorsToCharts();
        renderVpManagerList();
      });
      row.querySelector('[data-vp-act="va"]')?.addEventListener("click", () => {
        item.showVa = item.showVa === false ? true : false;
        saveVolumeProfiles();
        syncMaIndicatorsToCharts();
        renderVpManagerList();
      });
      row.querySelector('[data-vp-act="delete"]')?.addEventListener("click", () => {
        state.volumeProfiles = state.volumeProfiles.filter((x) => x.id !== id);
        saveVolumeProfiles();
        syncMaIndicatorsToCharts();
        renderVpManagerList();
      });
      row.querySelectorAll("[data-vp-field]").forEach((ctrl) => {
        const field = ctrl.dataset.vpField;
        const applyField = () => {
          if (field === "scope") item.scope = String(ctrl.value);
          else if (field === "rows") item.rows = Math.max(12, Math.min(120, Math.round(Number(ctrl.value) || 36)));
          else if (field === "valueAreaPct") item.valueAreaPct = Math.max(50, Math.min(90, Math.round(Number(ctrl.value) || 70)));
          else if (field === "widthPct") item.widthPct = Math.max(10, Math.min(45, Math.round(Number(ctrl.value) || 24)));
          else if (field === "side") item.side = String(ctrl.value) === "left" ? "left" : "right";
          else if (field === "pocColor" && /^#[0-9a-fA-F]{6}$/.test(ctrl.value)) item.pocColor = ctrl.value.toLowerCase();
          saveVolumeProfiles();
          syncMaIndicatorsToCharts();
        };
        ctrl.addEventListener(field === "pocColor" ? "input" : "change", applyField);
      });
    });
  }

  function setIndicatorsModalTab(tab) {
    const t = tab === "supertrend" ? "supertrend" : tab === "vwap" ? "vwap" : tab === "vp" ? "vp" : "ma";
    state.indModalTab = t;
    document.querySelectorAll("#indModalTabs [data-ind-tab]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.indTab === t);
    });
    document.getElementById("indPaneMa")?.classList.toggle("hidden", t !== "ma");
    document.getElementById("indPaneSupertrend")?.classList.toggle("hidden", t !== "supertrend");
    document.getElementById("indPaneVwap")?.classList.toggle("hidden", t !== "vwap");
    document.getElementById("indPaneVp")?.classList.toggle("hidden", t !== "vp");
    const clrBtn = document.getElementById("btnClearAllMas");
    if (clrBtn) {
      if (t === "supertrend") {
        clrBtn.textContent = "CLEAR SUPERTRENDS";
        clrBtn.disabled = (state.supertrends || []).length === 0;
      } else if (t === "vwap") {
        clrBtn.textContent = "CLEAR VWAPs";
        clrBtn.disabled = (state.vwaps || []).length === 0;
      } else if (t === "vp") {
        clrBtn.textContent = "CLEAR PROFILES";
        clrBtn.disabled = (state.volumeProfiles || []).length === 0;
      } else {
        clrBtn.textContent = "CLEAR MAs";
        clrBtn.disabled = (state.maIndicators || []).length === 0;
      }
    }
  }

  function syncMaIndicatorsToCharts() {
    const maList = state.maIndicators || [];
    const stList = state.supertrends || [];
    const vwapList = state.vwaps || [];
    const vpList = state.volumeProfiles || [];
    state.panes.forEach((p) => {
      p.chart?.setMovingAverages?.(maList);
      p.chart?.setSupertrends?.(stList);
      p.chart?.setVwaps?.(vwapList);
      p.chart?.setVolumeProfiles?.(vpList);
    });
    state.quickChart.panes.forEach((p) => {
      p.chart?.setMovingAverages?.(maList);
      p.chart?.setSupertrends?.(stList);
      p.chart?.setVwaps?.(vwapList);
      p.chart?.setVolumeProfiles?.(vpList);
    });

    const visMa = maList.filter((m) => m.visible !== false).length;
    const visSt = stList.filter((s) => s.visible !== false).length;
    const visVwap = vwapList.filter((v) => v.visible !== false).length;
    const visVp = vpList.filter((v) => v.visible !== false).length;
    const visCount = visMa + visSt + visVwap + visVp;
    const totalCount = maList.length + stList.length + vwapList.length + vpList.length;
    const qcBtn = document.getElementById("btnQcMaIndicators");
    const qcBadge = document.getElementById("qcMaCountBadge");
    if (qcBtn) qcBtn.classList.toggle("active", visCount > 0);
    if (qcBadge) {
      qcBadge.textContent = String(visCount);
      qcBadge.classList.toggle("hidden", visCount === 0);
    }
    const futBtn = document.getElementById("btnFutMaIndicators");
    if (futBtn) {
      futBtn.classList.toggle("active-toggle", visCount > 0);
      futBtn.textContent = visCount > 0 ? `fx IND (${visCount})` : "fx IND";
      futBtn.title = "Add / Edit Chart Indicators (Moving Averages, Supertrend, VWAP & Volume Profile)";
    }
    const cntMa = document.getElementById("indTabCntMa");
    if (cntMa) cntMa.textContent = String(maList.length);
    const cntSt = document.getElementById("indTabCntSt");
    if (cntSt) cntSt.textContent = String(stList.length);
    const cntVwap = document.getElementById("indTabCntVwap");
    if (cntVwap) cntVwap.textContent = String(vwapList.length);
    const cntVp = document.getElementById("indTabCntVp");
    if (cntVp) cntVp.textContent = String(vpList.length);
    const noteEl = document.getElementById("maCountNote");
    if (noteEl) {
      noteEl.textContent = `${totalCount} indicator${totalCount === 1 ? "" : "s"} (${visCount} visible)`;
    }
    const clrBtn = document.getElementById("btnClearAllMas");
    if (clrBtn) {
      clrBtn.disabled =
        state.indModalTab === "supertrend"
          ? stList.length === 0
          : state.indModalTab === "vwap"
          ? vwapList.length === 0
          : state.indModalTab === "vp"
          ? vpList.length === 0
          : maList.length === 0;
    }
  }

  function addMaIndicator({ type, length, source = "close", color = null, width = 1.5 }) {
    const t = MA_TYPES.includes(String(type || "").toUpperCase()) ? String(type).toUpperCase() : "EMA";
    const len = Math.max(1, Math.min(500, Math.round(Number(length) || 20)));
    const src = MA_SOURCES.some(([v]) => v === String(source || "").toLowerCase()) ? String(source).toLowerCase() : "close";
    const col = color && /^#[0-9a-fA-F]{6}$/.test(color) ? color.toLowerCase() : nextMaColor();
    const w = Math.max(1, Math.min(6, Number(width) || 1.5));
    if (!Array.isArray(state.maIndicators)) state.maIndicators = [];
    state.maIndicators.push({
      id: `ma_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      type: t,
      length: len,
      source: src,
      color: col,
      width: w,
      visible: true,
    });
    saveMaIndicators();
    const nextColEl = document.getElementById("maNewColor");
    if (nextColEl) nextColEl.value = nextMaColor();
    syncMaIndicatorsToCharts();
    renderMaManagerList();
  }

  function renderMaManagerList() {
    const host = document.getElementById("maActiveList");
    if (!host) return;
    const list = state.maIndicators || [];
    if (!list.length) {
      host.innerHTML = '<div class="ma-empty">No moving averages added yet. Choose a variation above or click a quick preset.</div>';
      return;
    }
    host.innerHTML = list
      .map((m) => {
        const typeOpts = MA_TYPES.map((t) => `<option value="${t}"${m.type === t ? " selected" : ""}>${t === "RMA" ? "RMA (SMMA)" : t}</option>`).join("");
        const srcOpts = MA_SOURCES.map(([v, lbl]) => `<option value="${v}"${m.source === v ? " selected" : ""}>${lbl}</option>`).join("");
        const widthOpts = [1, 1.5, 2, 3, 4].map((w) => `<option value="${w}"${Number(m.width) === w ? " selected" : ""}>${w}px</option>`).join("");
        return `
        <div class="ma-row${m.visible === false ? " is-hidden" : ""}" data-ma-id="${m.id}">
          <button type="button" class="ma-eye-btn" data-ma-act="toggle" title="${m.visible === false ? "Show" : "Hide"}">${m.visible === false ? "○" : "●"}</button>
          <select data-ma-field="type" aria-label="MA type">${typeOpts}</select>
          <input type="number" data-ma-field="length" value="${m.length}" min="1" max="500" step="1" aria-label="MA length" />
          <select data-ma-field="source" aria-label="MA source">${srcOpts}</select>
          <select data-ma-field="width" aria-label="MA thickness">${widthOpts}</select>
          <input type="color" class="qc-color-input" data-ma-field="color" value="${m.color}" aria-label="MA color" />
          <button type="button" class="ma-del-btn" data-ma-act="delete" title="Remove indicator">✕</button>
        </div>`;
      })
      .join("");

    host.querySelectorAll(".ma-row").forEach((row) => {
      const id = row.dataset.maId;
      const item = state.maIndicators.find((x) => x.id === id);
      if (!item) return;
      row.querySelector('[data-ma-act="toggle"]')?.addEventListener("click", () => {
        item.visible = item.visible === false ? true : false;
        saveMaIndicators();
        syncMaIndicatorsToCharts();
        renderMaManagerList();
      });
      row.querySelector('[data-ma-act="delete"]')?.addEventListener("click", () => {
        state.maIndicators = state.maIndicators.filter((x) => x.id !== id);
        saveMaIndicators();
        syncMaIndicatorsToCharts();
        renderMaManagerList();
      });
      row.querySelectorAll("[data-ma-field]").forEach((ctrl) => {
        const field = ctrl.dataset.maField;
        const applyField = () => {
          if (field === "type") item.type = String(ctrl.value).toUpperCase();
          else if (field === "length") item.length = Math.max(1, Math.min(500, Math.round(Number(ctrl.value) || 20)));
          else if (field === "source") item.source = String(ctrl.value).toLowerCase();
          else if (field === "width") item.width = Math.max(1, Math.min(6, Number(ctrl.value) || 1.5));
          else if (field === "color" && /^#[0-9a-fA-F]{6}$/.test(ctrl.value)) item.color = ctrl.value.toLowerCase();
          saveMaIndicators();
          syncMaIndicatorsToCharts();
        };
        ctrl.addEventListener(field === "color" ? "input" : "change", applyField);
      });
    });
  }

  function addSupertrendIndicator({
    atrPeriod = 10,
    multiplier = 3,
    source = "hl2",
    upColor = "#10d984",
    downColor = "#f87171",
    width = 2,
    showFill = true,
    showSignals = true,
  } = {}) {
    if (!Array.isArray(state.supertrends)) state.supertrends = [];
    state.supertrends.push({
      id: `st_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      atrPeriod: Math.max(1, Math.min(200, Math.round(Number(atrPeriod) || 10))),
      multiplier: Math.max(0.1, Math.min(20, Math.round((Number(multiplier) || 3) * 100) / 100)),
      source: ST_SOURCES.some(([v]) => v === String(source || "").toLowerCase()) ? String(source).toLowerCase() : "hl2",
      upColor: typeof upColor === "string" && /^#[0-9a-fA-F]{6}$/.test(upColor) ? upColor.toLowerCase() : "#10d984",
      downColor: typeof downColor === "string" && /^#[0-9a-fA-F]{6}$/.test(downColor) ? downColor.toLowerCase() : "#f87171",
      width: Math.max(1, Math.min(6, Number(width) || 2)),
      showFill: showFill !== false,
      showSignals: showSignals !== false,
      visible: true,
    });
    saveSupertrends();
    syncMaIndicatorsToCharts();
    renderSupertrendManagerList();
  }

  function renderSupertrendManagerList() {
    const host = document.getElementById("stActiveList");
    if (!host) return;
    const list = state.supertrends || [];
    if (!list.length) {
      host.innerHTML = '<div class="ma-empty">No Supertrend indicators added yet. Configure ATR period &amp; multiplier above or click a quick preset.</div>';
      return;
    }
    host.innerHTML = list
      .map((s) => {
        const srcOpts = ST_SOURCES.map(([v, lbl]) => `<option value="${v}"${s.source === v ? " selected" : ""}>${lbl}</option>`).join("");
        const widthOpts = [1, 1.5, 2, 3, 4].map((w) => `<option value="${w}"${Number(s.width) === w ? " selected" : ""}>${w}px</option>`).join("");
        return `
        <div class="st-row${s.visible === false ? " is-hidden" : ""}" data-st-id="${s.id}">
          <button type="button" class="ma-eye-btn" data-st-act="toggle" title="${s.visible === false ? "Show" : "Hide"}">${s.visible === false ? "○" : "●"}</button>
          <input type="number" data-st-field="atrPeriod" value="${s.atrPeriod}" min="1" max="200" step="1" title="ATR Period" aria-label="ATR period" />
          <input type="number" data-st-field="multiplier" value="${s.multiplier}" min="0.1" max="20" step="0.1" title="Multiplier" aria-label="Multiplier" />
          <select data-st-field="source" title="Source" aria-label="Supertrend source">${srcOpts}</select>
          <select data-st-field="width" title="Line width" aria-label="Supertrend width">${widthOpts}</select>
          <input type="color" class="qc-color-input" data-st-field="upColor" value="${s.upColor}" title="Uptrend color" aria-label="Uptrend color" />
          <input type="color" class="qc-color-input" data-st-field="downColor" value="${s.downColor}" title="Downtrend color" aria-label="Downtrend color" />
          <button type="button" class="st-flag-btn${s.showSignals !== false ? " active" : ""}" data-st-act="signals" title="Toggle Buy/Sell flip markers">SIG</button>
          <button type="button" class="st-flag-btn${s.showFill !== false ? " active" : ""}" data-st-act="fill" title="Toggle translucent trend fill">FILL</button>
          <button type="button" class="ma-del-btn" data-st-act="delete" title="Remove Supertrend">✕</button>
        </div>`;
      })
      .join("");

    host.querySelectorAll(".st-row").forEach((row) => {
      const id = row.dataset.stId;
      const item = state.supertrends.find((x) => x.id === id);
      if (!item) return;
      row.querySelector('[data-st-act="toggle"]')?.addEventListener("click", () => {
        item.visible = item.visible === false ? true : false;
        saveSupertrends();
        syncMaIndicatorsToCharts();
        renderSupertrendManagerList();
      });
      row.querySelector('[data-st-act="signals"]')?.addEventListener("click", () => {
        item.showSignals = item.showSignals === false ? true : false;
        saveSupertrends();
        syncMaIndicatorsToCharts();
        renderSupertrendManagerList();
      });
      row.querySelector('[data-st-act="fill"]')?.addEventListener("click", () => {
        item.showFill = item.showFill === false ? true : false;
        saveSupertrends();
        syncMaIndicatorsToCharts();
        renderSupertrendManagerList();
      });
      row.querySelector('[data-st-act="delete"]')?.addEventListener("click", () => {
        state.supertrends = state.supertrends.filter((x) => x.id !== id);
        saveSupertrends();
        syncMaIndicatorsToCharts();
        renderSupertrendManagerList();
      });
      row.querySelectorAll("[data-st-field]").forEach((ctrl) => {
        const field = ctrl.dataset.stField;
        const applyField = () => {
          if (field === "atrPeriod") item.atrPeriod = Math.max(1, Math.min(200, Math.round(Number(ctrl.value) || 10)));
          else if (field === "multiplier") item.multiplier = Math.max(0.1, Math.min(20, Math.round((Number(ctrl.value) || 3) * 100) / 100));
          else if (field === "source") item.source = String(ctrl.value).toLowerCase();
          else if (field === "width") item.width = Math.max(1, Math.min(6, Number(ctrl.value) || 2));
          else if (field === "upColor" && /^#[0-9a-fA-F]{6}$/.test(ctrl.value)) item.upColor = ctrl.value.toLowerCase();
          else if (field === "downColor" && /^#[0-9a-fA-F]{6}$/.test(ctrl.value)) item.downColor = ctrl.value.toLowerCase();
          saveSupertrends();
          syncMaIndicatorsToCharts();
        };
        ctrl.addEventListener(field === "upColor" || field === "downColor" ? "input" : "change", applyField);
      });
    });
  }

  function addVwapIndicator({
    anchor = "session_utc",
    source = "hlc3",
    color = "#a855f7",
    width = 2,
    showBands = true,
    bandMult = 1,
  } = {}) {
    if (!Array.isArray(state.vwaps)) state.vwaps = [];
    state.vwaps.push({
      id: `vwap_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      anchor: VWAP_ANCHORS.some(([v]) => v === String(anchor || "")) ? String(anchor) : "session_utc",
      source: VWAP_SOURCES.some(([v]) => v === String(source || "").toLowerCase()) ? String(source).toLowerCase() : "hlc3",
      color: typeof color === "string" && /^#[0-9a-fA-F]{6}$/.test(color) ? color.toLowerCase() : "#a855f7",
      width: Math.max(1, Math.min(6, Number(width) || 2)),
      showBands: showBands !== false,
      bandMult: Math.max(0.5, Math.min(5, Math.round((Number(bandMult) || 1) * 10) / 10)),
      visible: true,
    });
    saveVwaps();
    syncMaIndicatorsToCharts();
    renderVwapManagerList();
  }

  function renderVwapManagerList() {
    const host = document.getElementById("vwapActiveList");
    if (!host) return;
    const list = state.vwaps || [];
    if (!list.length) {
      host.innerHTML = '<div class="ma-empty">No VWAP indicators added yet. Choose an anchor above or click a quick preset.</div>';
      return;
    }
    host.innerHTML = list
      .map((v) => {
        const anchOpts = VWAP_ANCHORS.map(([val, lbl]) => `<option value="${val}"${v.anchor === val ? " selected" : ""}>${lbl}</option>`).join("");
        const srcOpts = VWAP_SOURCES.map(([val, lbl]) => `<option value="${val}"${v.source === val ? " selected" : ""}>${lbl}</option>`).join("");
        const widthOpts = [1, 1.5, 2, 3, 4].map((w) => `<option value="${w}"${Number(v.width) === w ? " selected" : ""}>${w}px</option>`).join("");
        return `
        <div class="vwap-row${v.visible === false ? " is-hidden" : ""}" data-vwap-id="${v.id}">
          <button type="button" class="ma-eye-btn" data-vwap-act="toggle" title="${v.visible === false ? "Show" : "Hide"}">${v.visible === false ? "○" : "●"}</button>
          <select data-vwap-field="anchor" title="Session Anchor" aria-label="VWAP anchor">${anchOpts}</select>
          <select data-vwap-field="source" title="Source" aria-label="VWAP source">${srcOpts}</select>
          <input type="number" data-vwap-field="bandMult" value="${v.bandMult}" min="0.5" max="5" step="0.5" title="Std Dev Band Multiplier (σ)" aria-label="VWAP band multiplier" />
          <select data-vwap-field="width" title="Line width" aria-label="VWAP width">${widthOpts}</select>
          <input type="color" class="qc-color-input" data-vwap-field="color" value="${v.color}" title="VWAP color" aria-label="VWAP color" />
          <button type="button" class="st-flag-btn${v.showBands !== false ? " active" : ""}" data-vwap-act="bands" title="Toggle ±σ standard deviation bands">±σ</button>
          <button type="button" class="ma-del-btn" data-vwap-act="delete" title="Remove VWAP">✕</button>
        </div>`;
      })
      .join("");

    host.querySelectorAll(".vwap-row").forEach((row) => {
      const id = row.dataset.vwapId;
      const item = state.vwaps.find((x) => x.id === id);
      if (!item) return;
      row.querySelector('[data-vwap-act="toggle"]')?.addEventListener("click", () => {
        item.visible = item.visible === false ? true : false;
        saveVwaps();
        syncMaIndicatorsToCharts();
        renderVwapManagerList();
      });
      row.querySelector('[data-vwap-act="bands"]')?.addEventListener("click", () => {
        item.showBands = item.showBands === false ? true : false;
        saveVwaps();
        syncMaIndicatorsToCharts();
        renderVwapManagerList();
      });
      row.querySelector('[data-vwap-act="delete"]')?.addEventListener("click", () => {
        state.vwaps = state.vwaps.filter((x) => x.id !== id);
        saveVwaps();
        syncMaIndicatorsToCharts();
        renderVwapManagerList();
      });
      row.querySelectorAll("[data-vwap-field]").forEach((ctrl) => {
        const field = ctrl.dataset.vwapField;
        const applyField = () => {
          if (field === "anchor") item.anchor = String(ctrl.value);
          else if (field === "source") item.source = String(ctrl.value).toLowerCase();
          else if (field === "bandMult") item.bandMult = Math.max(0.5, Math.min(5, Math.round((Number(ctrl.value) || 1) * 10) / 10));
          else if (field === "width") item.width = Math.max(1, Math.min(6, Number(ctrl.value) || 2));
          else if (field === "color" && /^#[0-9a-fA-F]{6}$/.test(ctrl.value)) item.color = ctrl.value.toLowerCase();
          saveVwaps();
          syncMaIndicatorsToCharts();
        };
        ctrl.addEventListener(field === "color" ? "input" : "change", applyField);
      });
    });
  }

  function openMaIndicatorsModal(initialTab = null) {
    const colEl = document.getElementById("maNewColor");
    if (colEl) colEl.value = nextMaColor();
    setIndicatorsModalTab(initialTab || state.indModalTab || "ma");
    renderMaManagerList();
    renderSupertrendManagerList();
    renderVwapManagerList();
    renderVpManagerList();
    syncMaIndicatorsToCharts();
    openModal("modalMaIndicators");
  }

  function bindMaIndicatorsUI() {
    loadMaIndicators();
    loadSupertrends();
    loadVwaps();
    loadVolumeProfiles();
    state.indModalTab = "ma";
    document.getElementById("btnQcMaIndicators")?.addEventListener("click", () => openMaIndicatorsModal());
    document.getElementById("btnFutMaIndicators")?.addEventListener("click", () => openMaIndicatorsModal());
    document.querySelectorAll("#indModalTabs [data-ind-tab]").forEach((btn) => {
      btn.addEventListener("click", () => setIndicatorsModalTab(btn.dataset.indTab));
    });
    document.getElementById("btnAddMa")?.addEventListener("click", () => {
      addMaIndicator({
        type: document.getElementById("maNewType")?.value || "EMA",
        length: document.getElementById("maNewLength")?.value || 20,
        source: document.getElementById("maNewSource")?.value || "close",
        width: document.getElementById("maNewWidth")?.value || 1.5,
        color: document.getElementById("maNewColor")?.value || nextMaColor(),
      });
    });
    document.querySelectorAll("[data-ma-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const [type, lenStr] = String(btn.dataset.maPreset || "EMA:20").split(":");
        addMaIndicator({ type, length: Number(lenStr) || 20, source: "close", width: 1.5 });
      });
    });
    document.getElementById("btnAddSupertrend")?.addEventListener("click", () => {
      addSupertrendIndicator({
        atrPeriod: document.getElementById("stNewPeriod")?.value || 10,
        multiplier: document.getElementById("stNewMult")?.value || 3,
        source: document.getElementById("stNewSource")?.value || "hl2",
        width: document.getElementById("stNewWidth")?.value || 2,
        upColor: document.getElementById("stNewUpColor")?.value || "#10d984",
        downColor: document.getElementById("stNewDownColor")?.value || "#f87171",
      });
    });
    document.querySelectorAll("[data-st-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const [pStr, mStr] = String(btn.dataset.stPreset || "10:3").split(":");
        addSupertrendIndicator({
          atrPeriod: Number(pStr) || 10,
          multiplier: Number(mStr) || 3,
          source: "hl2",
          width: 2,
        });
      });
    });
    document.getElementById("btnAddVwap")?.addEventListener("click", () => {
      addVwapIndicator({
        anchor: document.getElementById("vwapNewAnchor")?.value || "session_utc",
        source: document.getElementById("vwapNewSource")?.value || "hlc3",
        bandMult: document.getElementById("vwapNewBandMult")?.value || 1,
        width: document.getElementById("vwapNewWidth")?.value || 2,
        color: document.getElementById("vwapNewColor")?.value || "#a855f7",
      });
    });
    document.querySelectorAll("[data-vwap-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const [anchor, source, bmStr] = String(btn.dataset.vwapPreset || "session_utc:hlc3:1").split(":");
        addVwapIndicator({
          anchor,
          source: source || "hlc3",
          bandMult: Number(bmStr) || 1,
          width: 2,
          color: anchor === "session_ist" ? "#f5a623" : anchor === "week" ? "#38bdf8" : "#a855f7",
        });
      });
    });
    document.getElementById("btnAddVp")?.addEventListener("click", () => {
      addVolumeProfile({
        scope: document.getElementById("vpNewScope")?.value || "visible",
        rows: document.getElementById("vpNewRows")?.value || 36,
        valueAreaPct: document.getElementById("vpNewVaPct")?.value || 70,
        widthPct: document.getElementById("vpNewWidthPct")?.value || 24,
        side: document.getElementById("vpNewSide")?.value || "right",
        pocColor: document.getElementById("vpNewPocColor")?.value || "#f59e0b",
      });
    });
    document.querySelectorAll("[data-vp-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const [scope, rStr, vaStr, side] = String(btn.dataset.vpPreset || "visible:36:70:right").split(":");
        addVolumeProfile({
          scope,
          rows: Number(rStr) || 36,
          valueAreaPct: Number(vaStr) || 70,
          side: side || "right",
          pocColor: scope === "session_ist" ? "#f59e0b" : scope === "session_utc" ? "#38bdf8" : "#eab308",
        });
      });
    });
    document.getElementById("btnClearAllMas")?.addEventListener("click", () => {
      if (state.indModalTab === "supertrend") {
        state.supertrends = [];
        saveSupertrends();
        renderSupertrendManagerList();
      } else if (state.indModalTab === "vwap") {
        state.vwaps = [];
        saveVwaps();
        renderVwapManagerList();
      } else if (state.indModalTab === "vp") {
        state.volumeProfiles = [];
        saveVolumeProfiles();
        renderVpManagerList();
      } else {
        state.maIndicators = [];
        saveMaIndicators();
        renderMaManagerList();
      }
      syncMaIndicatorsToCharts();
    });
    document.getElementById("modalMaIndicators")?.addEventListener("click", (e) => {
      if (e.target.id === "modalMaIndicators") closeModal("modalMaIndicators");
    });
    setIndicatorsModalTab("ma");
    syncMaIndicatorsToCharts();
  }

  // =========================================================================
  // F7 // REAL-TIME ON-DEMAND CHART POPUP (ZERO BACKGROUND WORK WHEN CLOSED)
  // =========================================================================
  const QC_TRENDLINES_KEY = "delta_qchart_trendlines_v1";
  const CHART_POS_DRAWINGS_KEY = "delta_chart_pos_drawings_v1";

  function normalizeQuickChartDrawingKey(sym) {
    const s = String(sym || "").trim().toUpperCase();
    return s.startsWith("MARK:") ? s.slice(5) : s;
  }

  function loadQuickChartTrendlinesMap() {
    try {
      const raw = localStorage.getItem(QC_TRENDLINES_KEY);
      const parsed = raw ? JSON.parse(raw) : {};
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch (_) {
      return {};
    }
  }

  function loadQuickChartTrendlinesForSymbol(sym) {
    const key = normalizeQuickChartDrawingKey(sym);
    if (!key) return [];
    const map = loadQuickChartTrendlinesMap();
    return Array.isArray(map[key]) ? map[key] : [];
  }

  function saveQuickChartTrendlinesForSymbol(sym, lines) {
    const key = normalizeQuickChartDrawingKey(sym);
    if (!key) return;
    try {
      const map = loadQuickChartTrendlinesMap();
      if (Array.isArray(lines) && lines.length > 0) {
        map[key] = lines;
      } else {
        delete map[key];
      }
      localStorage.setItem(QC_TRENDLINES_KEY, JSON.stringify(map));
    } catch (_) {}
  }

  function loadPositionDrawingsMap() {
    try {
      const raw = localStorage.getItem(CHART_POS_DRAWINGS_KEY);
      const parsed = raw ? JSON.parse(raw) : {};
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch (_) {
      return {};
    }
  }

  function loadPositionDrawingsForSymbol(sym) {
    const key = normalizeQuickChartDrawingKey(sym);
    if (!key) return [];
    const map = loadPositionDrawingsMap();
    return Array.isArray(map[key]) ? map[key] : [];
  }

  function savePositionDrawingsForSymbol(sym, list) {
    const key = normalizeQuickChartDrawingKey(sym);
    if (!key) return;
    try {
      const map = loadPositionDrawingsMap();
      if (Array.isArray(list) && list.length > 0) {
        map[key] = list;
      } else {
        delete map[key];
      }
      localStorage.setItem(CHART_POS_DRAWINGS_KEY, JSON.stringify(map));
    } catch (_) {}
  }

  function syncSymbolDrawingsAcrossCharts(sym, sourceChart) {
    const key = normalizeQuickChartDrawingKey(sym);
    if (!key) return;
    const lines = loadQuickChartTrendlinesForSymbol(key);
    const positions = loadPositionDrawingsForSymbol(key);
    const allPanes = [...(state.panes || []), ...(state.quickChart?.panes || [])];
    for (const p of allPanes) {
      if (!p || !p.chart || p.chart === sourceChart) continue;
      if (normalizeQuickChartDrawingKey(p.symbol) !== key) continue;
      p.chart.setTrendlines(lines);
      p.chart.setPositionDrawings(positions);
    }
    syncFutDrawToolbar();
    syncQuickChartDrawToolbar();
  }

  function getMainSelectedPaneIdx() {
    for (let i = 0; i < state.panes.length; i++) {
      if (state.panes[i]?.chart?.hasSelectedDrawing?.()) {
        return i;
      }
    }
    return -1;
  }

  function syncFutDrawToolbar() {
    const mode = state.futDrawMode;
    const setModeBtn = (id, active) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.classList.toggle("active", active);
      el.setAttribute("aria-pressed", active ? "true" : "false");
    };
    setModeBtn("btnFutDrawTrendline", mode === "trendline");
    setModeBtn("btnFutDrawLongPos", mode === "long_pos");
    setModeBtn("btnFutDrawShortPos", mode === "short_pos");

    const selIdx = getMainSelectedPaneIdx();
    const btnDel = document.getElementById("btnFutDelDrawing");
    if (btnDel) btnDel.disabled = selIdx < 0;

    const btnClr = document.getElementById("btnFutClearDrawings");
    if (btnClr) {
      const cnt = state.panes[state.activePaneIdx]?.chart?.getDrawingsCount?.() || 0;
      btnClr.disabled = cnt === 0;
    }
  }

  function setFutDrawMode(mode) {
    const next = mode === "trendline" || mode === "long_pos" || mode === "short_pos" ? mode : null;
    state.futDrawMode = next;
    state.panes.forEach((p) => {
      p.chart?.setDrawMode?.(next);
    });
    syncFutDrawToolbar();
  }

  function bindFutDrawUI() {
    document.getElementById("btnFutDrawTrendline")?.addEventListener("click", () => {
      setFutDrawMode(state.futDrawMode === "trendline" ? null : "trendline");
    });
    document.getElementById("btnFutDrawLongPos")?.addEventListener("click", () => {
      setFutDrawMode(state.futDrawMode === "long_pos" ? null : "long_pos");
    });
    document.getElementById("btnFutDrawShortPos")?.addEventListener("click", () => {
      setFutDrawMode(state.futDrawMode === "short_pos" ? null : "short_pos");
    });
    document.getElementById("btnFutDelDrawing")?.addEventListener("click", () => {
      const selIdx = getMainSelectedPaneIdx();
      const targetIdx = selIdx >= 0 ? selIdx : state.activePaneIdx;
      state.panes[targetIdx]?.chart?.deleteSelectedDrawing?.();
      syncFutDrawToolbar();
    });
    document.getElementById("btnFutClearDrawings")?.addEventListener("click", () => {
      state.panes[state.activePaneIdx]?.chart?.clearAllDrawings?.();
      syncFutDrawToolbar();
    });
    syncFutDrawToolbar();
  }

  function getQuickChartSelectedPaneIdx() {
    for (let i = 0; i < state.quickChart.panes.length; i++) {
      if (state.quickChart.panes[i]?.chart?.hasSelectedDrawing?.()) {
        return i;
      }
    }
    return -1;
  }

  function syncQuickChartDrawToolbar() {
    const mode = state.quickChart.drawMode;
    const setModeBtn = (id, active) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.classList.toggle("active", active);
      el.setAttribute("aria-pressed", active ? "true" : "false");
    };
    setModeBtn("btnQcDrawTrendline", mode === "trendline");
    setModeBtn("btnQcDrawLongPos", mode === "long_pos");
    setModeBtn("btnQcDrawShortPos", mode === "short_pos");

    const selIdx = getQuickChartSelectedPaneIdx();
    const activeIdx = selIdx >= 0 ? selIdx : state.quickChart.activePaneIdx;
    const activeChart = state.quickChart.panes[activeIdx]?.chart || null;
    const sel = activeChart?.getSelectedTrendline?.() || null;
    const hasAnySel = Boolean(activeChart?.hasSelectedDrawing?.());
    const effColor = String(sel?.color || state.quickChart.drawColor || "#f5a623").toLowerCase();
    const effWidth = Number(sel?.width || state.quickChart.drawWidth || 2);

    const colorInput = document.getElementById("qcDrawColor");
    if (colorInput && /^#[0-9a-f]{6}$/.test(effColor)) {
      colorInput.value = effColor;
    }
    document.querySelectorAll("[data-qc-color]").forEach((sw) => {
      sw.classList.toggle("active", String(sw.dataset.qcColor || "").toLowerCase() === effColor);
    });
    document.querySelectorAll("[data-qc-width]").forEach((btn) => {
      btn.classList.toggle("active", Number(btn.dataset.qcWidth) === effWidth);
    });

    const btnDel = document.getElementById("btnQcDelDrawing");
    if (btnDel) btnDel.disabled = !hasAnySel;
    const btnClr = document.getElementById("btnQcClearDrawings");
    if (btnClr) {
      const cnt = state.quickChart.panes[state.quickChart.activePaneIdx]?.chart?.getDrawingsCount?.() || 0;
      btnClr.disabled = cnt === 0;
    }
  }

  function setQuickChartActivePane(idx) {
    const safeIdx = Math.max(0, Math.min(state.quickChart.panes.length - 1, Number(idx) || 0));
    state.quickChart.activePaneIdx = safeIdx;
    document.querySelectorAll(".qc-pane").forEach((el) => {
      el.classList.toggle("qc-active", Number(el.dataset.qcIdx || 0) === safeIdx);
    });
    syncQuickChartDrawToolbar();
  }

  function setQuickChartDrawMode(mode) {
    const next = mode === "trendline" || mode === "long_pos" || mode === "short_pos" ? mode : null;
    state.quickChart.drawMode = next;
    state.quickChart.panes.forEach((p) => {
      p.chart?.setDrawMode?.(next);
    });
    syncQuickChartDrawToolbar();
  }

  function applyQuickChartDrawStyle({ color, width } = {}) {
    if (typeof color === "string" && /^#[0-9a-fA-F]{6}$/.test(color.trim())) {
      state.quickChart.drawColor = color.trim().toLowerCase();
    }
    if (width !== undefined && width !== null && isFinite(Number(width))) {
      state.quickChart.drawWidth = Math.max(1, Math.min(8, Number(width)));
    }
    saveQuickChartPrefs();
    const selIdx = getQuickChartSelectedPaneIdx();
    state.quickChart.panes.forEach((p, idx) => {
      if (!p.chart?.setDrawStyle) return;
      if (idx === selIdx || selIdx < 0) {
        p.chart.setDrawStyle({ color: state.quickChart.drawColor, width: state.quickChart.drawWidth });
      } else {
        // Keep unselected panes' default style updated without modifying any unselected lines
        p.chart.drawStyle = { color: state.quickChart.drawColor, width: state.quickChart.drawWidth };
      }
    });
    syncQuickChartDrawToolbar();
  }

  function loadQuickChartPrefs() {
    try {
      const raw = localStorage.getItem("delta_quick_chart_cfg_v2");
      if (!raw) return;
      const parsed = JSON.parse(raw);
      if ([1, 2, 4].includes(Number(parsed.layoutCount))) {
        state.quickChart.layoutCount = Number(parsed.layoutCount);
      }
      if (typeof parsed.drawColor === "string" && /^#[0-9a-fA-F]{6}$/.test(parsed.drawColor)) {
        state.quickChart.drawColor = parsed.drawColor.toLowerCase();
      }
      if (isFinite(Number(parsed.drawWidth)) && Number(parsed.drawWidth) >= 1) {
        state.quickChart.drawWidth = Math.max(1, Math.min(8, Number(parsed.drawWidth)));
      }
      if (Array.isArray(parsed.panes)) {
        parsed.panes.forEach((cfg, i) => {
          if (state.quickChart.panes[i] && cfg) {
            if (cfg.symbol) {
              const s = String(cfg.symbol).trim().toUpperCase();
              state.quickChart.panes[i].symbol = s;
              state.quickChart.panes[i].candleSym = s;
            }
            if (cfg.resolution) state.quickChart.panes[i].resolution = String(cfg.resolution).trim();
          }
        });
      }
    } catch (_) {}
  }

  function saveQuickChartPrefs() {
    try {
      localStorage.setItem(
        "delta_quick_chart_cfg_v2",
        JSON.stringify({
          layoutCount: state.quickChart.layoutCount,
          drawColor: state.quickChart.drawColor,
          drawWidth: state.quickChart.drawWidth,
          panes: state.quickChart.panes.map((p) => ({ symbol: p.symbol, resolution: p.resolution })),
        })
      );
    } catch (_) {}
  }

  function setQuickChartWsStatus(level, label) {
    const led = document.getElementById("qcWsLed");
    const txt = document.getElementById("qcWsStatus");
    if (led) led.className = `led ${level === "on" ? "led-on" : level === "warn" ? "led-warn" : level === "err" ? "led-err" : "led-off"}`;
    if (txt) txt.textContent = label;
  }

  function updateQuickChartOhlc(idx, c) {
    const el = document.querySelector(`[data-qc-ohlc="${idx}"]`);
    if (!el) return;
    if (!c) {
      el.textContent = "";
      return;
    }
    el.textContent = `O:${fmtPx(c.open)} H:${fmtPx(c.high)} L:${fmtPx(c.low)} C:${fmtPx(c.close)}`;
  }

  function isQuickChartOpen() {
    const m = document.getElementById("modalQuickChart");
    return !!(m && !m.classList.contains("hidden"));
  }

  function initQuickChartPanes() {
    if (state.quickChart.inited) return;
    state.quickChart.inited = true;
    state.quickChart.panes.forEach((pane, idx) => {
      const canvas = document.getElementById(`qchartCanvas${idx}`);
      if (!canvas) return;
      pane.chart = new window.TerminalChart(canvas, (c) => updateQuickChartOhlc(idx, c));
      pane.chart.setShowTradeOverlays(false);
      pane.chart.setResolution(pane.resolution);
      pane.chart.setMovingAverages(state.maIndicators || []);
      pane.chart.setSupertrends(state.supertrends || []);
      pane.chart.setVwaps(state.vwaps || []);
      pane.chart.setVolumeProfiles(state.volumeProfiles || []);
      pane.chart.setDrawStyle({ color: state.quickChart.drawColor, width: state.quickChart.drawWidth });
      pane.chart.setDrawingCallbacks({
        onDrawingsChange: (lines) => {
          saveQuickChartTrendlinesForSymbol(pane.symbol, lines);
          syncSymbolDrawingsAcrossCharts(pane.symbol, pane.chart);
          setQuickChartActivePane(idx);
        },
        onPositionDrawingsChange: (positions) => {
          savePositionDrawingsForSymbol(pane.symbol, positions);
          syncSymbolDrawingsAcrossCharts(pane.symbol, pane.chart);
          setQuickChartActivePane(idx);
        },
        onDrawingSelect: (sel) => {
          if (sel) {
            state.quickChart.panes.forEach((other, j) => {
              if (j !== idx && other.chart?.hasSelectedDrawing?.()) {
                other.chart.selectTrendline(null);
                other.chart.selectPositionDrawing(null);
              }
            });
            setQuickChartActivePane(idx);
          } else {
            syncQuickChartDrawToolbar();
          }
        },
        onDrawModeChange: (mode) => {
          setQuickChartDrawMode(mode);
        },
      });
      const symEl = document.querySelector(`[data-qc-sym="${idx}"]`);
      const tfEl = document.querySelector(`[data-qc-tf="${idx}"]`);
      if (symEl) symEl.value = pane.symbol;
      if (tfEl) tfEl.value = pane.resolution;
    });
    setQuickChartActivePane(state.quickChart.activePaneIdx);
  }

  function syncQuickChartLayoutBtns() {
    document.querySelectorAll("[data-qclayout]").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.qclayout) === state.quickChart.layoutCount);
    });
  }

  function applyQuickChartLayout(n, triggerLoad = true) {
    const count = n === 1 || n === 4 ? n : 2;
    state.quickChart.layoutCount = count;
    const grid = document.getElementById("qchartGrid");
    if (grid) {
      grid.classList.remove("qc-layout-1", "qc-layout-2", "qc-layout-4");
      grid.classList.add(`qc-layout-${count}`);
    }
    document.querySelectorAll(".qc-pane").forEach((el) => {
      const idx = Number(el.dataset.qcIdx || 0);
      el.classList.toggle("hidden", idx >= count);
    });
    syncQuickChartLayoutBtns();
    saveQuickChartPrefs();
    requestAnimationFrame(() => {
      for (let i = 0; i < count; i++) {
        state.quickChart.panes[i]?.chart?.resize?.();
      }
    });
    if (triggerLoad) {
      for (let i = 0; i < count; i++) {
        if (!state.quickChart.panes[i].loaded) {
          loadQuickChartPane(i);
        }
      }
      resubscribeQuickChartWS();
    }
  }

  async function loadQuickChartPane(idx) {
    const pane = state.quickChart.panes[idx];
    if (!pane || !isQuickChartOpen()) return;
    const seq = ++pane.seq;
    const ov = document.querySelector(`[data-qc-status="${idx}"]`);
    if (ov) {
      ov.textContent = `Loading ${pane.symbol} ${pane.resolution}...`;
      ov.classList.remove("hidden");
    }
    try {
      const qs = new URLSearchParams({
        symbol: pane.symbol,
        resolution: pane.resolution,
        limit: "300",
        bridge_mode: state.bridgeMode || "auto",
      });
      const res = await apiGet(`/api/candles?${qs.toString()}`);
      if (seq !== pane.seq || !isQuickChartOpen()) return;
      const candles = Array.isArray(res?.candles) ? res.candles : [];
      pane.candleSym = String(res?.symbol || pane.symbol).toUpperCase();
      pane.candles = candles;
      pane.loaded = true;
      if (pane.chart) {
        pane.chart.setResolution(pane.resolution);
        pane.chart.setData(candles, [], null, false);
        pane.chart.setDrawStyle({ color: state.quickChart.drawColor, width: state.quickChart.drawWidth });
        pane.chart.setTrendlines(loadQuickChartTrendlinesForSymbol(pane.symbol));
        pane.chart.setPositionDrawings(loadPositionDrawingsForSymbol(pane.symbol));
        pane.chart.setDrawMode(state.quickChart.drawMode);
      }
      syncQuickChartDrawToolbar();
      const tk = res?.ticker || null;
      const pxEl = document.querySelector(`[data-qc-px="${idx}"]`);
      const chgEl = document.querySelector(`[data-qc-chg="${idx}"]`);
      const lastC = candles.length ? candles[candles.length - 1] : null;
      const livePx = Number(tk?.close || tk?.mark_price || lastC?.close || 0);
      if (pxEl) pxEl.textContent = livePx > 0 ? fmtPx(livePx) : "--";
      if (chgEl) {
        const chg = tk?.ltp_change_24h ?? tk?.mark_change_24h;
        if (chg !== undefined && chg !== null && isFinite(Number(chg))) {
          const n = Number(chg);
          chgEl.textContent = `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
          chgEl.className = `qc-chg ${n >= 0 ? "green" : "red"}`;
        } else {
          chgEl.textContent = "";
          chgEl.className = "qc-chg";
        }
      }
      if (lastC) updateQuickChartOhlc(idx, lastC);
      if (ov) {
        if (candles.length > 0) {
          ov.classList.add("hidden");
        } else {
          ov.textContent = res?.error || `No candles available for ${pane.symbol} (${pane.resolution})`;
          ov.classList.remove("hidden");
        }
      }
      resubscribeQuickChartWS();
    } catch (err) {
      if (seq !== pane.seq) return;
      if (ov) {
        ov.textContent = `Chart load error: ${err?.message || "network error"}`;
        ov.classList.remove("hidden");
      }
    }
  }

  function loadAllVisibleQuickChartPanes() {
    const tasks = [];
    for (let i = 0; i < state.quickChart.layoutCount; i++) {
      tasks.push(loadQuickChartPane(i));
    }
    return Promise.all(tasks);
  }

  function setQuickChartSymbol(idx, rawSym) {
    const sym = String(rawSym || "").trim().toUpperCase();
    const pane = state.quickChart.panes[idx];
    if (!sym || !pane) return;
    document.querySelectorAll(".qc-sym-dd").forEach((d) => d.classList.add("hidden"));
    pane.symbol = sym;
    pane.candleSym = sym;
    pane.loaded = false;
    const inp = document.querySelector(`[data-qc-sym="${idx}"]`);
    if (inp) inp.value = sym;
    saveQuickChartPrefs();
    loadQuickChartPane(idx);
    resubscribeQuickChartWS();
  }

  async function searchQuickChartSymbols(idx, query) {
    const dd = document.querySelector(`[data-qc-dd="${idx}"]`);
    if (!dd) return;
    try {
      const res = await apiGet(`/api/symbols?q=${encodeURIComponent(query || "")}&type=all&limit=40`);
      const items = res?.symbols || [];
      if (!items.length) {
        dd.innerHTML = `<div class="qc-sym-opt" style="color:var(--txt-muted);">No matching symbols</div>`;
      } else {
        dd.innerHTML = items
          .map((it) => {
            const sym = String(it.symbol || "").toUpperCase();
            const ct = String(it.contract_type || "").replace("_futures", "").replace("_options", "").toUpperCase();
            return `<div class="qc-sym-opt" data-pick-sym="${sym}"><strong>${sym}</strong><span class="qc-sym-badge">${ct || "SYM"}</span></div>`;
          })
          .join("");
        dd.querySelectorAll("[data-pick-sym]").forEach((row) => {
          row.addEventListener("mousedown", (e) => {
            e.preventDefault();
            setQuickChartSymbol(idx, row.dataset.pickSym);
          });
        });
      }
      dd.classList.remove("hidden");
    } catch (_) {}
  }

  function subscribeQuickChartChannels(ws) {
    if (!ws || ws.readyState !== WebSocket.OPEN || !isQuickChartOpen()) return;
    const tickerSyms = new Set();
    const candleByRes = {};
    for (let i = 0; i < state.quickChart.layoutCount; i++) {
      const p = state.quickChart.panes[i];
      if (!p || !p.symbol) continue;
      const baseSym = p.symbol.startsWith("MARK:") ? p.symbol.slice(5) : p.symbol;
      tickerSyms.add(baseSym);
      const ch = `candlestick_${p.resolution}`;
      if (!candleByRes[ch]) candleByRes[ch] = new Set();
      candleByRes[ch].add(p.candleSym || p.symbol);
    }
    const channels = [];
    for (const [name, symSet] of Object.entries(candleByRes)) {
      channels.push({ name, symbols: Array.from(symSet) });
    }
    if (tickerSyms.size) {
      channels.push({ name: "v2/ticker", symbols: Array.from(tickerSyms) });
    }
    if (!channels.length) return;
    ws.send(JSON.stringify({ type: "subscribe", payload: { channels } }));
  }

  function resubscribeQuickChartWS() {
    const ws = state.quickChart.ws;
    if (ws && ws.readyState === WebSocket.OPEN && isQuickChartOpen()) {
      try {
        ws.send(JSON.stringify({ type: "unsubscribe", payload: { channels: [] } }));
      } catch (_) {}
      subscribeQuickChartChannels(ws);
    }
  }

  function handleQuickChartWsMessage(msg) {
    if (!isQuickChartOpen()) {
      disconnectQuickChartWS();
      return;
    }
    if (!msg || !msg.type) return;

    if (msg.type === "v2/ticker" && msg.symbol) {
      for (let i = 0; i < state.quickChart.layoutCount; i++) {
        const p = state.quickChart.panes[i];
        const baseSym = p.symbol.startsWith("MARK:") ? p.symbol.slice(5) : p.symbol;
        if (baseSym !== msg.symbol) continue;
        const px = numOr(msg.close, numOr(msg.mark_price, null));
        if (px !== null && px > 0) {
          const pxEl = document.querySelector(`[data-qc-px="${i}"]`);
          if (pxEl) pxEl.textContent = fmtPx(px);
        }
        const chg = numOr(msg.ltp_change_24h, numOr(msg.mark_change_24h, null));
        if (chg !== null) {
          const chgEl = document.querySelector(`[data-qc-chg="${i}"]`);
          if (chgEl) {
            chgEl.textContent = `${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%`;
            chgEl.className = `qc-chg ${chg >= 0 ? "green" : "red"}`;
          }
        }
      }
      return;
    }

    if (msg.type.startsWith("candlestick_") && msg.symbol) {
      let t = Number(msg.candle_start_time || msg.timestamp || 0);
      if (t > 1e12) t = Math.floor(t / 1e6);
      else if (t > 1e10) t = Math.floor(t / 1e3);
      if (!t || !msg.close) return;
      const liveCandle = {
        time: t,
        open: Number(msg.open),
        high: Number(msg.high),
        low: Number(msg.low),
        close: Number(msg.close),
        volume: Number(msg.volume || 0),
      };
      for (let i = 0; i < state.quickChart.layoutCount; i++) {
        const p = state.quickChart.panes[i];
        const targetSym = p.candleSym || p.symbol;
        if (targetSym !== msg.symbol || msg.type !== `candlestick_${p.resolution}`) continue;
        if (!p.loaded || !p.chart) continue;
        p.chart.updateLiveCandle(liveCandle);
        const pxEl = document.querySelector(`[data-qc-px="${i}"]`);
        if (pxEl && liveCandle.close > 0) pxEl.textContent = fmtPx(liveCandle.close);
        updateQuickChartOhlc(i, liveCandle);
      }
    }
  }

  function connectQuickChartWS() {
    disconnectQuickChartWS();
    if (!isQuickChartOpen()) return;
    setQuickChartWsStatus("warn", "CONNECTING");
    try {
      const ws = new WebSocket(WS_URL);
      state.quickChart.ws = ws;
      ws.onopen = () => {
        if (!isQuickChartOpen() || state.quickChart.ws !== ws) {
          ws.close();
          return;
        }
        setQuickChartWsStatus("on", "LIVE");
        subscribeQuickChartChannels(ws);
      };
      ws.onmessage = (ev) => {
        try {
          handleQuickChartWsMessage(JSON.parse(ev.data));
        } catch (_) {}
      };
      ws.onerror = () => {
        if (isQuickChartOpen()) setQuickChartWsStatus("err", "WS ERR");
      };
      ws.onclose = () => {
        if (state.quickChart.ws === ws) state.quickChart.ws = null;
        if (isQuickChartOpen()) {
          setQuickChartWsStatus("warn", "RECONNECT");
          state.quickChart.reconnectTimer = setTimeout(() => {
            if (isQuickChartOpen()) connectQuickChartWS();
          }, 2000);
        } else {
          setQuickChartWsStatus("off", "IDLE");
        }
      };
    } catch (_) {
      setQuickChartWsStatus("err", "WS OFF");
    }
  }

  function disconnectQuickChartWS() {
    if (state.quickChart.reconnectTimer) {
      clearTimeout(state.quickChart.reconnectTimer);
      state.quickChart.reconnectTimer = null;
    }
    const ws = state.quickChart.ws;
    state.quickChart.ws = null;
    if (ws) {
      ws.onopen = null;
      ws.onmessage = null;
      ws.onerror = null;
      ws.onclose = null;
      try {
        ws.close();
      } catch (_) {}
    }
    setQuickChartWsStatus("off", "IDLE");
  }

  function openQuickChartModal() {
    openModal("modalQuickChart");
    initQuickChartPanes();
    applyQuickChartLayout(state.quickChart.layoutCount, false);
    requestAnimationFrame(() => {
      for (let i = 0; i < state.quickChart.layoutCount; i++) {
        state.quickChart.panes[i]?.chart?.resize?.();
      }
    });
    loadAllVisibleQuickChartPanes();
    connectQuickChartWS();
  }

  function closeQuickChartModal() {
    disconnectQuickChartWS();
    setQuickChartDrawMode(null);
    document.querySelectorAll(".qc-sym-dd").forEach((d) => d.classList.add("hidden"));
    // Clear candles while closed so zero background canvas/timer work runs (trendlines stay saved in localStorage)
    state.quickChart.panes.forEach((p) => {
      p.seq++;
      p.loaded = false;
      p.candles = [];
      if (p.chart) p.chart.setData([], [], null, false);
    });
    closeModal("modalQuickChart");
  }

  function bindQuickChartUI() {
    loadQuickChartPrefs();

    document.getElementById("btnOpenQuickChart")?.addEventListener("click", () => openQuickChartModal());

    document.getElementById("btnQcDrawTrendline")?.addEventListener("click", () => {
      setQuickChartDrawMode(state.quickChart.drawMode === "trendline" ? null : "trendline");
    });

    document.getElementById("btnQcDrawLongPos")?.addEventListener("click", () => {
      setQuickChartDrawMode(state.quickChart.drawMode === "long_pos" ? null : "long_pos");
    });

    document.getElementById("btnQcDrawShortPos")?.addEventListener("click", () => {
      setQuickChartDrawMode(state.quickChart.drawMode === "short_pos" ? null : "short_pos");
    });

    document.querySelectorAll("[data-qc-color]").forEach((sw) => {
      sw.addEventListener("click", () => applyQuickChartDrawStyle({ color: sw.dataset.qcColor }));
    });

    const colorInp = document.getElementById("qcDrawColor");
    if (colorInp) {
      colorInp.addEventListener("input", (e) => applyQuickChartDrawStyle({ color: e.target.value }));
      colorInp.addEventListener("change", (e) => applyQuickChartDrawStyle({ color: e.target.value }));
    }

    document.querySelectorAll("[data-qc-width]").forEach((btn) => {
      btn.addEventListener("click", () => applyQuickChartDrawStyle({ width: Number(btn.dataset.qcWidth) }));
    });

    document.getElementById("btnQcDelDrawing")?.addEventListener("click", () => {
      const selIdx = getQuickChartSelectedPaneIdx();
      const targetIdx = selIdx >= 0 ? selIdx : state.quickChart.activePaneIdx;
      state.quickChart.panes[targetIdx]?.chart?.deleteSelectedDrawing?.();
      syncQuickChartDrawToolbar();
    });

    document.getElementById("btnQcClearDrawings")?.addEventListener("click", () => {
      const pane = state.quickChart.panes[state.quickChart.activePaneIdx];
      pane?.chart?.clearAllDrawings?.();
      syncQuickChartDrawToolbar();
    });

    document.querySelectorAll(".qc-pane").forEach((el) => {
      el.addEventListener("mousedown", () => {
        setQuickChartActivePane(Number(el.dataset.qcIdx || 0));
      });
    });

    syncQuickChartDrawToolbar();
    bindMaIndicatorsUI();

    document.querySelectorAll("[data-qclayout]").forEach((btn) => {
      btn.addEventListener("click", () => applyQuickChartLayout(Number(btn.dataset.qclayout), true));
    });

    document.querySelectorAll("[data-qc-tf]").forEach((sel) => {
      sel.addEventListener("change", (e) => {
        const idx = Number(sel.dataset.qcTf || 0);
        const pane = state.quickChart.panes[idx];
        if (!pane) return;
        pane.resolution = e.target.value;
        pane.loaded = false;
        saveQuickChartPrefs();
        loadQuickChartPane(idx);
        resubscribeQuickChartWS();
      });
    });

    document.querySelectorAll("[data-qc-fit]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.qcFit || 0);
        state.quickChart.panes[idx]?.chart?.fitToRecent?.();
      });
    });

    document.querySelectorAll("[data-qc-sym]").forEach((inp) => {
      const idx = Number(inp.dataset.qcSym || 0);
      inp.addEventListener("focus", () => {
        inp.select();
        searchQuickChartSymbols(idx, inp.value.trim());
      });
      inp.addEventListener("input", () => {
        const pane = state.quickChart.panes[idx];
        if (!pane) return;
        if (pane.searchTimer) clearTimeout(pane.searchTimer);
        pane.searchTimer = setTimeout(() => searchQuickChartSymbols(idx, inp.value.trim()), 180);
      });
      inp.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          setQuickChartSymbol(idx, inp.value);
          inp.blur();
        } else if (e.key === "Escape") {
          document.querySelector(`[data-qc-dd="${idx}"]`)?.classList.add("hidden");
          inp.value = state.quickChart.panes[idx]?.symbol || "";
          inp.blur();
        }
      });
      inp.addEventListener("blur", () => {
        setTimeout(() => {
          document.querySelector(`[data-qc-dd="${idx}"]`)?.classList.add("hidden");
          if (document.activeElement !== inp) {
            inp.value = state.quickChart.panes[idx]?.symbol || "";
          }
        }, 160);
      });
    });

    document.getElementById("modalQuickChart")?.addEventListener("click", (e) => {
      if (e.target.id === "modalQuickChart") closeQuickChartModal();
    });
  }

  // =========================================================================
  // F8 // PURE ALGOS — BACKTEST-VALIDATED WEEKLY SYSTEM PRESETS
  // =========================================================================
  let _paPoller = null;
  let _paData = null;
  let _paBound = false;

  function _paEsc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function activatePureAlgosView() {
    if (!_paBound) {
      _paBound = true;
      document.getElementById("btnPaProductNote")?.addEventListener("click", () => {
        openStrategyNotesModal("pure_algos");
      });
      document.getElementById("btnPaRefresh")?.addEventListener("click", () => {
        pollPureAlgosStatus(true);
      });
      document.getElementById("paCardsGrid")?.addEventListener("click", (e) => {
        const btn = e.target.closest("button[data-pa-action]");
        if (!btn) return;
        const action = btn.dataset.paAction;
        const pid = btn.dataset.paId;
        const val = btn.dataset.paVal;
        if (!pid) return;
        if (action === "mode") paUpdateConfig(pid, { mode: val });
        else if (action === "lev") paUpdateConfig(pid, { leverage: Number(val) });
        else if (action === "alloc") paUpdateConfig(pid, { alloc_pct: Number(val) });
        else if (action === "start") paStartPreset(pid);
        else if (action === "stop") paStopPreset(pid);
        else if (action === "exit") paExitPreset(pid);
        else if (action === "reset") paResetPreset(pid);
      });
    }
    pollPureAlgosStatus(false);
    startPureAlgosPoller();
  }

  function startPureAlgosPoller() {
    stopPureAlgosPoller();
    _paPoller = setInterval(() => {
      if (state.activeView === "pure_algos") {
        pollPureAlgosStatus(false);
      }
    }, 3000);
  }

  function stopPureAlgosPoller() {
    if (_paPoller) {
      clearInterval(_paPoller);
      _paPoller = null;
    }
  }

  async function pollPureAlgosStatus(force = false) {
    try {
      const data = await apiGet(`/api/pure-algos/status${force ? "?refresh=1" : ""}`);
      if (!data || data.success === false) return;
      _paData = data;
      const led = document.getElementById("pureAlgosLed");
      if (led) {
        const on = Number(data.active_count || 0) > 0;
        led.classList.toggle("led-on", on);
        led.classList.toggle("led-off", !on);
      }
      if (state.activeView === "pure_algos") {
        renderPureAlgosView(data);
      }
    } catch (_err) {
      /* ignore transient poll error */
    }
  }

  async function paUpdateConfig(presetId, patch) {
    if (patch.mode === "live") {
      if (!state.hasCredentials) {
        alert("Add your Delta Exchange India Prod API keys in F6 KEYS before switching a Pure Algo to LIVE mode.");
        return;
      }
      if (!window.confirm("Switch this Pure Algo preset to LIVE PROD (real funds on Delta Exchange India)?")) {
        return;
      }
    }
    const resp = await apiPost("/api/pure-algos/preset/config", { preset_id: presetId, ...patch });
    if (resp && resp.action_result && resp.action_result.success === false) {
      alert(resp.action_result.error || "Could not update preset configuration.");
    }
    if (resp && resp.presets) {
      _paData = resp;
      renderPureAlgosView(resp);
    }
  }

  async function paStartPreset(presetId) {
    const match = (_paData?.presets || []).find((p) => p.spec.id === presetId);
    const mode = match?.config?.mode || "paper";
    if (mode === "live") {
      if (!state.hasCredentials) {
        alert("Add Delta India Prod API keys in F6 KEYS before starting LIVE.");
        return;
      }
      if (!window.confirm(`ARM "${match?.spec?.name || presetId}" in LIVE PROD mode?\nWhen gate conditions pass, real market orders will be placed on Delta Exchange India.`)) {
        return;
      }
    }
    const resp = await apiPost("/api/pure-algos/preset/start", { preset_id: presetId, mode });
    if (resp && resp.success === false) {
      alert(resp.error || "Start failed.");
      return;
    }
    if (resp && resp.action_result && resp.action_result.success === false) {
      alert(resp.action_result.error || "Start failed.");
    }
    if (resp && resp.presets) {
      _paData = resp;
      renderPureAlgosView(resp);
    }
  }

  async function paStopPreset(presetId) {
    const resp = await apiPost("/api/pure-algos/preset/stop", { preset_id: presetId });
    if (resp && resp.presets) {
      _paData = resp;
      renderPureAlgosView(resp);
    }
  }

  async function paExitPreset(presetId) {
    const match = (_paData?.presets || []).find((p) => p.spec.id === presetId);
    if (match?.position && match.position.mode === "live") {
      if (!window.confirm(`Force-close LIVE position for "${match.spec.name}" at market?`)) return;
    }
    const resp = await apiPost("/api/pure-algos/preset/exit", { preset_id: presetId });
    if (resp && resp.presets) {
      _paData = resp;
      renderPureAlgosView(resp);
    }
  }

  async function paResetPreset(presetId) {
    const resp = await apiPost("/api/pure-algos/preset/reset", { preset_id: presetId });
    if (resp && resp.action_result && resp.action_result.success === false) {
      alert(resp.action_result.error || "Reset failed.");
    }
    if (resp && resp.presets) {
      _paData = resp;
      renderPureAlgosView(resp);
    }
  }

  function renderPureAlgosView(data) {
    const tel = data.telemetry || {};
    const reg = tel.regime || {};

    const spotEl = document.getElementById("paTelSpot");
    if (spotEl) spotEl.textContent = tel.spot_price > 0 ? `$${Number(tel.spot_price).toLocaleString("en-US", { maximumFractionDigits: 1 })}` : "--";

    const regEl = document.getElementById("paTelRegime");
    if (regEl) {
      const tr = reg.trend || "NEUTRAL";
      const adxStr = reg.adx != null ? ` · ADX ${Number(reg.adx).toFixed(1)}` : "";
      regEl.textContent = `${tr}${adxStr}`;
      regEl.className = "pa-stat-val " + (tr === "BULL" ? "green" : tr === "BEAR" ? "red" : "amber");
    }

    const expEl = document.getElementById("paTelExpiry");
    if (expEl) {
      expEl.textContent = tel.weekly_expiry_label && tel.weekly_expiry_label !== "--"
        ? tel.weekly_expiry_label.replace(/^WEEKLY · /, "")
        : "--";
    }

    const ivEl = document.getElementById("paTelIv");
    if (ivEl) {
      const ivStr = tel.weekly_iv_pct != null ? `${Number(tel.weekly_iv_pct).toFixed(1)}%` : "--";
      const ivrStr = tel.weekly_iv_rank != null ? `IVR ${Number(tel.weekly_iv_rank).toFixed(0)}` : "--";
      ivEl.textContent = `${ivStr} / ${ivrStr}`;
      ivEl.className = "pa-stat-val " + (tel.weekly_iv_rank >= 50 ? "amber" : "cyan");
    }

    const balEl = document.getElementById("paTelBal");
    if (balEl) {
      const pStr = `$${Number(data.paper_balance || 0).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
      const lStr = data.live_balance != null ? `$${Number(data.live_balance).toFixed(2)}` : "N/A";
      balEl.textContent = `${pStr} / ${lStr}`;
    }

    const fs = data.funding_summary || {};
    const fundLbl = document.getElementById("paTelFundLbl");
    const fundEl = document.getElementById("paTelFund");
    if (fundLbl) {
      fundLbl.textContent = `${String(fs.mode || "paper").toUpperCase()} REQ / TOP-UP`;
    }
    if (fundEl) {
      const minB = Number(fs.combined_min_balance_usd || 0);
      if (minB <= 0) {
        fundEl.textContent = "--";
        fundEl.className = "pa-stat-val";
      } else if (fs.combined_shortfall_usd == null) {
        fundEl.textContent = `$${minB.toFixed(2)} / N/A`;
        fundEl.className = "pa-stat-val amber";
      } else if (Number(fs.combined_shortfall_usd) > 0) {
        fundEl.textContent = `$${minB.toFixed(2)} / +$${Number(fs.combined_shortfall_usd).toFixed(2)}`;
        fundEl.className = "pa-stat-val red";
      } else {
        fundEl.textContent = `$${minB.toFixed(2)} / ✓ OK`;
        fundEl.className = "pa-stat-val green";
      }
    }

    const updEl = document.getElementById("paUpdatedMeta");
    if (updEl) updEl.textContent = `Synced ${tel.updated_label || "--"}`;

    const grid = document.getElementById("paCardsGrid");
    if (grid) {
      grid.innerHTML = (data.presets || []).map((item) => {
        const s = item.spec;
        const c = item.config;
        const st = item.state;
        const pv = item.preview || {};
        const pos = item.position;
        const pr = s.proof || {};
        const hasPos = !!pos;
        const isRun = !!st.running;
        const cardCls = `pa-card${hasPos ? " has-pos" : (isRun ? " is-running" : "")}`;
        const runBadge = hasPos
          ? `<span class="pa-run-badge open">● OPEN ${pos.lots}L (${_paEsc(String(pos.mode || "paper").toUpperCase())})</span>`
          : (isRun ? `<span class="pa-run-badge armed">● ARMED (${_paEsc(c.mode.toUpperCase())})</span>` : `<span class="pa-run-badge idle">IDLE</span>`);

        const levBtns = s.allowed_leverages.map((lv) =>
          `<button type="button" class="pa-pill-btn${c.leverage === lv ? " active" : ""}" data-pa-action="lev" data-pa-id="${_paEsc(s.id)}" data-pa-val="${lv}" ${hasPos ? "disabled" : ""}>${lv}x</button>`
        ).join("");
        const allocBtns = s.allowed_allocs.map((al) =>
          `<button type="button" class="pa-pill-btn${Math.abs(c.alloc_pct - al) < 1e-6 ? " active" : ""}" data-pa-action="alloc" data-pa-id="${_paEsc(s.id)}" data-pa-val="${al}">${al}%</button>`
        ).join("");

        const legsTxt = (pv.legs || []).length
          ? pv.legs.map((l) => `${l.symbol} (B:${Number(l.bid).toFixed(1)}/A:${Number(l.ask).toFixed(1)})`).join(" + ")
          : "Loading weekly option strikes...";

        const posHtml = hasPos && pos.live ? (() => {
          const lv = pos.live;
          const cls = lv.net_usd >= 0 ? "pa-pnl-pos" : "pa-pnl-neg";
          const sign = lv.net_usd >= 0 ? "+" : "";
          const pSyms = (pos.legs || []).map((l) => l.symbol).join(" + ");
          return `
            <div class="pa-pos-box">
              <div class="pa-pos-top">
                <span>${_paEsc(pSyms)}</span>
                <span class="${cls}">${sign}$${Number(lv.net_usd).toFixed(2)} (${sign}${Number(lv.net_pct).toFixed(1)}%)</span>
              </div>
              <div class="pa-cost-txt">Entry $${Number(pos.combined_entry_px).toFixed(1)} → Live $${Number(lv.combined_exit_px).toFixed(1)} · Fee $${Number(lv.est_fee_usd).toFixed(3)} · ${Number(lv.mins_to_expiry / 60).toFixed(1)}h left</div>
            </div>`;
        })() : "";

        return `
          <article class="${cardCls}">
            <div class="pa-card-hdr">
              <div class="pa-rank-title">
                <div class="pa-rank-row">
                  <span class="pa-rank-pill">#${s.rank}</span>
                  <span class="pa-tag-pill">${_paEsc(s.short_tag)}</span>
                  <span class="pa-side-pill ${_paEsc(s.side)}">${_paEsc(s.side.toUpperCase())}</span>
                </div>
                <div class="pa-card-name">${_paEsc(s.name)}</div>
              </div>
              ${runBadge}
            </div>

            <div class="pa-proof-strip">
              <div class="pa-proof-cell">
                <span class="pa-proof-lbl">IS PF</span>
                <span class="pa-proof-val pos">${Number(pr.is_pf).toFixed(2)}</span>
              </div>
              <div class="pa-proof-cell">
                <span class="pa-proof-lbl">OOS PF</span>
                <span class="pa-proof-val pos">${Number(pr.oos_pf).toFixed(2)}</span>
              </div>
              <div class="pa-proof-cell">
                <span class="pa-proof-lbl">OOS CAGR</span>
                <span class="pa-proof-val pos">+${Number(pr.oos_cagr).toFixed(1)}%</span>
              </div>
              <div class="pa-proof-cell">
                <span class="pa-proof-lbl">OOS DD / LIQ</span>
                <span class="pa-proof-val">${Number(pr.oos_dd).toFixed(1)}% / ${pr.liq}</span>
              </div>
            </div>

            <div class="pa-spec-grid">
              <div class="pa-spec-row">
                <span class="pa-spec-k">DTE WINDOW</span>
                <span class="pa-spec-v">${_paEsc(s.dte_label)}</span>
              </div>
              <div class="pa-spec-row">
                <span class="pa-spec-k">GATE RULE</span>
                <span class="pa-spec-v">${_paEsc(s.gate_label)}</span>
              </div>
              <div class="pa-spec-row">
                <span class="pa-spec-k">EXIT / RISK</span>
                <span class="pa-spec-v">${_paEsc(s.exit_label)}</span>
              </div>
              <div class="pa-spec-row">
                <span class="pa-spec-k">OOS WR / SHARPE</span>
                <span class="pa-spec-v">${Number(pr.oos_wr).toFixed(1)}% / ${Number(pr.oos_sharpe).toFixed(2)}</span>
              </div>
            </div>

            <div class="pa-ctrl-bar">
              <div class="pa-ctrl-group">
                <span class="pa-ctrl-lbl">MODE</span>
                <button type="button" class="pa-pill-btn mode-paper${c.mode === "paper" ? " active" : ""}" data-pa-action="mode" data-pa-id="${_paEsc(s.id)}" data-pa-val="paper" ${(hasPos || isRun) ? "disabled" : ""}>PAPER</button>
                <button type="button" class="pa-pill-btn mode-live${c.mode === "live" ? " active" : ""}" data-pa-action="mode" data-pa-id="${_paEsc(s.id)}" data-pa-val="live" ${(hasPos || isRun) ? "disabled" : ""}>LIVE</button>
              </div>
              <div class="pa-ctrl-group">
                <span class="pa-ctrl-lbl">LEV</span>
                ${levBtns}
              </div>
              <div class="pa-ctrl-group">
                <span class="pa-ctrl-lbl">ALLOC</span>
                ${allocBtns}
              </div>
            </div>

            <div class="pa-gate-box ${pv.gate_ok ? "gate-ok" : "gate-wait"}">
              <div class="pa-gate-line">
                <span class="pa-gate-status ${pv.gate_ok ? "ok" : "wait"}">${pv.gate_ok ? "✓" : "○"} ${_paEsc(pv.gate_reason || "Waiting...")}</span>
                <span class="pa-cost-txt">Est ${pv.est_lots || 0}L</span>
              </div>
              <div class="pa-legs-txt">${_paEsc(legsTxt)}</div>
              <div class="pa-cost-txt">Comb: $${Number(pv.combined_entry_px || 0).toFixed(1)} · Margin/Lot: $${Number(pv.lot_cost_usd || 0).toFixed(2)} (req $${Number(pv.req_per_lot_usd || 0).toFixed(2)})</div>
            </div>

            ${(() => {
              const hasReq = pv.ok && Number(pv.min_balance_usd || 0) > 0;
              const sf = pv.shortfall_usd;
              const isShort = hasReq && sf != null && Number(sf) > 0;
              const isFunded = hasReq && !!pv.funded;
              const stripCls = isShort ? "is-short" : (isFunded ? "is-funded" : "");
              const minTxt = hasReq ? `$${Number(pv.min_balance_usd).toFixed(2)}` : "--";
              let sfTxt = "--";
              let sfCls = "";
              if (hasReq) {
                if (sf == null) { sfTxt = "N/A"; }
                else if (Number(sf) > 0) { sfTxt = `+$${Number(sf).toFixed(2)}`; sfCls = "short"; }
                else { sfTxt = "✓ FUNDED"; sfCls = "ok"; }
              }
              return `
                <div class="pa-fund-strip ${stripCls}">
                  <div class="pa-fund-cell">
                    <span class="pa-fund-lbl">MIN BAL (${c.leverage}x · ${c.alloc_pct}%)</span>
                    <strong class="pa-fund-val">${minTxt}</strong>
                  </div>
                  <div class="pa-fund-cell" style="text-align:right;">
                    <span class="pa-fund-lbl">TOP-UP NEEDED</span>
                    <strong class="pa-fund-val ${sfCls}">${sfTxt}</strong>
                  </div>
                </div>`;
            })()}

            ${posHtml}

            <div class="pa-status-line" title="${_paEsc(st.status_msg || "")}">${_paEsc(st.status_msg || "IDLE")} · Cycles: ${st.cycles_count || 0} · Realized: ${Number(st.realized_pnl_usd || 0) >= 0 ? "+" : ""}$${Number(st.realized_pnl_usd || 0).toFixed(2)}</div>

            <div class="pa-actions">
              <button type="button" class="pa-act-btn start" data-pa-action="start" data-pa-id="${_paEsc(s.id)}" ${isRun ? "disabled" : ""}>▶ START</button>
              <button type="button" class="pa-act-btn stop" data-pa-action="stop" data-pa-id="${_paEsc(s.id)}" ${!isRun ? "disabled" : ""}>⏸ STOP</button>
              <button type="button" class="pa-act-btn exit" data-pa-action="exit" data-pa-id="${_paEsc(s.id)}" ${!hasPos && !isRun ? "disabled" : ""}>✕ EXIT</button>
              <button type="button" class="pa-act-btn reset" data-pa-action="reset" data-pa-id="${_paEsc(s.id)}" ${hasPos ? "disabled" : ""}>↺ RESET</button>
            </div>
          </article>
        `;
      }).join("");
    }

    const hist = data.history || [];
    const hMeta = document.getElementById("paHistoryMeta");
    if (hMeta) hMeta.textContent = `${hist.length} closed cycle${hist.length === 1 ? "" : "s"}`;
    const hBody = document.getElementById("paHistoryBody");
    if (hBody) {
      if (!hist.length) {
        hBody.innerHTML = `<tr><td colspan="7" class="empty-td">No closed Pure Algos cycles yet.</td></tr>`;
      } else {
        hBody.innerHTML = hist.map((h) => {
          const pos = Number(h.net_usd || 0) >= 0;
          const sgn = pos ? "+" : "";
          return `
            <tr>
              <td>${_paEsc(h.closed_at || "")}</td>
              <td>${_paEsc(h.preset_name || h.preset_id)}</td>
              <td>${_paEsc(h.mode || "")}</td>
              <td>${h.lots}</td>
              <td class="mono">$${Number(h.entry_px || 0).toFixed(1)} → $${Number(h.exit_px || 0).toFixed(1)}</td>
              <td>${_paEsc(h.reason || "")}</td>
              <td style="text-align:right;" class="${pos ? "pa-pnl-pos" : "pa-pnl-neg"}">${sgn}$${Number(h.net_usd || 0).toFixed(2)} (${sgn}${Number(h.net_pct || 0).toFixed(1)}%)</td>
            </tr>`;
        }).join("");
      }
    }

    const evts = data.events || [];
    const eBody = document.getElementById("paEventsBody");
    if (eBody) {
      if (!evts.length) {
        eBody.innerHTML = `<tr><td colspan="4" class="empty-td">All Pure Algos presets idle (PAPER default).</td></tr>`;
      } else {
        eBody.innerHTML = evts.map((ev) => `
          <tr>
            <td>${_paEsc(ev.time_str || "")}</td>
            <td>${_paEsc((ev.preset_id || "").replace(/^weekly_/, ""))}</td>
            <td><strong>${_paEsc(ev.event || "")}</strong></td>
            <td>${_paEsc(ev.message || "")}</td>
          </tr>
        `).join("");
      }
    }
  }

  // =========================================================================
  // F9 // INSTITUTIONAL OPTIONS DATA & OPTION CHAIN DASHBOARD
  // =========================================================================
  const _loadOcNumPref = (key, fallback, minV, maxV) => {
    try {
      const n = Number(localStorage.getItem(key));
      if (isFinite(n) && n >= minV && n <= maxV) return Math.round(n);
    } catch (_) {}
    return fallback;
  };
  const _ocState = {
    underlying: "BTC",
    expiryBucket: "0dte",
    settlementTime: "",
    strikeWindow: "10",
    colMode: "full",
    showCharts: true,
    autoRefresh: true,
    poller: null,
    bound: false,
    inFlight: false,
    lastExpirySig: "",
    lastHeaderMode: "",
    needsCenterScroll: true,
    openInfoKey: "",
    sdDays: _loadOcNumPref("delta_oc_sd_days", 14, 2, 150),
    sdMult: _loadOcNumPref("delta_oc_sd_mult", 1, 1, 3),
    sdCustomDte: null, // null = EXP AUTO (follows selected expiry DTE); positive number = custom override
    dailyCandlesCache: {}, // { [underlying]: { ts, candles, inflight } }
    sdComputed: null,
    chartHover: { oi: null, smile: null, term: null },
    chartMeta: { oi: null, smile: null, term: null },
    data: null,
    selected: null, // { side: "call"|"put", strike: number }
  };

  function _ocBiasFromOiWalls(s) {
    const cw = s.call_wall;
    const pw = s.put_wall;
    const spot = Number(s.spot_price || 0);
    if (!cw && !pw) return { bias: "SIDEWAYS", reason: "Insufficient OI wall data." };
    const cOi = Number(cw?.oi_usd || cw?.oi || 0);
    const pOi = Number(pw?.oi_usd || pw?.oi || 0);
    const cDist = spot > 0 && cw ? Math.abs((Number(cw.strike) - spot) / spot * 100) : 99;
    const pDist = spot > 0 && pw ? Math.abs((spot - Number(pw.strike)) / spot * 100) : 99;
    if (pOi > cOi * 1.35 && cOi > 0) {
      return { bias: "BULLISH", reason: `Put Wall (${_ocFmtCompact(pOi)}) outweighs Call Wall (${_ocFmtCompact(cOi)}) by ${(pOi / cOi).toFixed(2)}x — stronger downside support.` };
    }
    if (cOi > pOi * 1.35 && pOi > 0) {
      return { bias: "BEARISH", reason: `Call Wall (${_ocFmtCompact(cOi)}) outweighs Put Wall (${_ocFmtCompact(pOi)}) by ${(cOi / pOi).toFixed(2)}x — heavier overhead resistance.` };
    }
    if (pDist < cDist * 0.45 && pDist < 2.5) {
      return { bias: "BULLISH", reason: `Spot is near Put Wall support ($${Number(pw.strike).toLocaleString()}, ${pDist.toFixed(1)}% below) with room toward Call Wall.` };
    }
    if (cDist < pDist * 0.45 && cDist < 2.5) {
      return { bias: "BEARISH", reason: `Spot is pressed near Call Wall resistance ($${Number(cw.strike).toLocaleString()}, ${cDist.toFixed(1)}% above).` };
    }
    return { bias: "SIDEWAYS", reason: `Balanced Call Wall (${_ocFmtCompact(cOi)}) vs Put Wall (${_ocFmtCompact(pOi)}) framing a range.` };
  }

  function _ocBiasFromSkew(s) {
    const rr = s.skew_25d_rr;
    if (rr == null) return { bias: "SIDEWAYS", reason: "25Δ skew unavailable for this expiry." };
    if (rr > 1.5) return { bias: "BEARISH", reason: `25Δ RR +${Number(rr).toFixed(2)}% — puts command a rich premium (downside hedging/fear).` };
    if (rr < -1.5) return { bias: "BULLISH", reason: `25Δ RR ${Number(rr).toFixed(2)}% — calls command a rich premium (upside demand).` };
    return { bias: "SIDEWAYS", reason: `25Δ RR ${rr >= 0 ? "+" : ""}${Number(rr).toFixed(2)}% — balanced call/put volatility pricing.` };
  }

  const OC_INFO_DOCS = {
    sd_bands: {
      title: "STANDARD DEVIATION BANDS (HISTORICAL HV)",
      body: "Uses sample standard deviation (σ) of historical daily log returns over the selected HIST window (2–150 days), scaled to time via √DTE. DTE defaults automatically to the selected expiry (EXP AUTO) — type any custom days-to-expiry to override. Comparing Realized HV against ATM IV shows whether options are pricing rich or cheap.",
      view: (d) => {
        const sd = _ocState.sdComputed;
        const iv = (d?.summary || {}).atm_iv_pct;
        if (!sd || iv == null) return { bias: "SIDEWAYS", reason: "Select an expiry with daily candle history to compare HV vs IV." };
        const diff = Number(iv) - Number(sd.annual_hv_pct);
        if (diff >= 5) {
          return { bias: "SIDEWAYS", reason: `ATM IV (${Number(iv).toFixed(1)}%) trades +${diff.toFixed(1)} pts above ${sd.actual_days}D HV (${sd.annual_hv_pct}%) — options are rich, favoring premium selling inside bands.` };
        }
        if (diff <= -5) {
          return { bias: "BULLISH", reason: `ATM IV (${Number(iv).toFixed(1)}%) trades ${diff.toFixed(1)} pts below ${sd.actual_days}D HV (${sd.annual_hv_pct}%) — realized moves exceed implied, favoring breakout / long vol.` };
        }
        return { bias: "SIDEWAYS", reason: `ATM IV (${Number(iv).toFixed(1)}%) aligns closely with ${sd.actual_days}D realized HV (${sd.annual_hv_pct}%).` };
      },
      live: (d) => {
        const sd = _ocState.sdComputed;
        if (!sd) return "Loading historical daily candles...";
        const k = _ocState.sdMult;
        const lv = sd.levels?.[String(k)];
        if (!lv) return "";
        return `Live ${k}σ (${sd.actual_days}D): LB $${Number(lv.lower_band).toLocaleString()} (-${lv.move_pct}%) · UB $${Number(lv.upper_band).toLocaleString()} (+${lv.move_pct}%) · Daily σ ${sd.daily_sd_pct}% · HV ${sd.annual_hv_pct}%`;
      },
    },
    spot_basis: {
      title: "SPOT / BASIS / FUNDING",
      body: "Spot is the underlying index price used to settle options. Basis = Perpetual mark minus Spot; positive means futures trade at a premium (bullish demand). Funding is paid every 8h (+ means longs pay shorts).",
      view: (d) => {
        const s = d?.summary || {};
        const bp = Number(s.basis_pct || 0);
        const fr = s.funding_rate_pct != null ? Number(s.funding_rate_pct) : 0;
        if (bp > 0.05 || (bp >= 0 && fr > 0.015)) {
          return { bias: "BULLISH", reason: `Futures trade at a positive premium (Basis ${bp >= 0 ? "+" : ""}${bp.toFixed(2)}%, Funding ${fr >= 0 ? "+" : ""}${fr.toFixed(3)}%).` };
        }
        if (bp < -0.05 || fr < -0.005) {
          return { bias: "BEARISH", reason: `Futures discount/negative funding (Basis ${bp.toFixed(2)}%, Funding ${fr.toFixed(3)}%) shows cautious/short demand.` };
        }
        return { bias: "SIDEWAYS", reason: `Flat basis (${bp >= 0 ? "+" : ""}${bp.toFixed(2)}%) and neutral funding (${fr >= 0 ? "+" : ""}${fr.toFixed(3)}%).` };
      },
      live: (d) => {
        const s = d?.summary || {};
        return s.spot_price > 0
          ? `Live: Basis ${s.basis_usd >= 0 ? "+" : ""}$${Number(s.basis_usd || 0).toFixed(1)} (${Number(s.basis_pct || 0).toFixed(2)}%) · ${s.basis_pct > 0.05 ? "Mild bullish futures premium" : s.basis_pct < -0.05 ? "Discount/bearish futures skew" : "Flat / neutral carry"}`
          : "";
      },
    },
    straddle_move: {
      title: "ATM STRADDLE & 1σ IMPLIED MOVE",
      body: "Sum of the ATM Call + ATM Put mark price. Represents the market's expected ± move (roughly 1 standard deviation / ~68% probability range) until this expiry. Sellers profit if spot stays inside this band; buyers need a breakout past it.",
      view: (d) => {
        const s = d?.summary || {};
        const mv = Number(s.implied_move_pct || 0);
        const rr = s.skew_25d_rr != null ? Number(s.skew_25d_rr) : 0;
        const pcr = s.pcr_oi != null ? Number(s.pcr_oi) : 1;
        if (mv <= 2.2) {
          return { bias: "SIDEWAYS", reason: `Market prices a contained ±${mv.toFixed(2)}% move ($${Number(s.expected_low || 0).toLocaleString()} – $${Number(s.expected_high || 0).toLocaleString()}).` };
        }
        if (rr > 2.0 || pcr <= 0.7) {
          return { bias: "BEARISH", reason: `Wide ±${mv.toFixed(2)}% expected move paired with defensive positioning (RR ${rr >= 0 ? "+" : ""}${rr.toFixed(2)}%, PCR ${pcr.toFixed(2)}).` };
        }
        if (rr < -2.0 || pcr >= 1.2) {
          return { bias: "BULLISH", reason: `Wide ±${mv.toFixed(2)}% expected move with upside/supported positioning (RR ${rr.toFixed(2)}%, PCR ${pcr.toFixed(2)}).` };
        }
        return { bias: "SIDEWAYS", reason: `Elevated ±${mv.toFixed(2)}% two-way volatility range without strong directional skew.` };
      },
      live: (d) => {
        const s = d?.summary || {};
        return s.straddle_mark > 0
          ? `Live: Expected range $${Number(s.expected_low).toLocaleString()} – $${Number(s.expected_high).toLocaleString()} (±${Number(s.implied_move_pct).toFixed(2)}%).`
          : "";
      },
    },
    atm_iv_term: {
      title: "ATM IV & TERM STRUCTURE",
      body: "ATM Implied Volatility measures how expensive options are right now. CONTANGO (far expiry IV > near IV) is normal calm markets; BACKWARDATION (near IV > far IV) signals panic, event risk, or a sharp move underway.",
      view: (d) => {
        const st = String((d?.summary || {}).term_structure_state || "");
        if (st.includes("BACKWARD")) {
          return { bias: "BEARISH", reason: "Inverted curve (Backwardation) signals elevated near-term stress or sharp downside hedging." };
        }
        if (st.includes("CONTANGO")) {
          return { bias: "SIDEWAYS", reason: "Normal Contango slope indicates orderly, range-bound conditions favoring theta decay." };
        }
        return { bias: "SIDEWAYS", reason: "Flat term structure signals neutral volatility expectations across expiries." };
      },
      live: (d) => {
        const s = d?.summary || {};
        if (!s.term_structure_state) return "";
        const hint = s.term_structure_state.includes("BACKWARD")
          ? "Front-end is rich — cautious buying 0DTE, consider calendars."
          : s.term_structure_state.includes("CONTANGO")
          ? "Normal slope — theta selling favors 2–7 DTE Weekly."
          : "Flat curve — neutral event expectation.";
        return `Live: ${s.atm_iv_pct != null ? s.atm_iv_pct + "% ATM IV · " : ""}${hint}`;
      },
    },
    pcr: {
      title: "PUT-CALL RATIO (OI / VOL)",
      body: "Put Open Interest divided by Call Open Interest (and 24h Volume). High PCR (>1.2) means heavy put positioning/hedging (often contrarian support); low PCR (<0.7) means heavy call positioning (potential overhead supply).",
      view: (d) => {
        const pcr = (d?.summary || {}).pcr_oi;
        if (pcr == null) return { bias: "SIDEWAYS", reason: "PCR OI unavailable." };
        if (pcr >= 1.15) return { bias: "BULLISH", reason: `High PCR OI (${Number(pcr).toFixed(2)}) reflects strong put hedging / seller support floor.` };
        if (pcr <= 0.75) return { bias: "BEARISH", reason: `Low PCR OI (${Number(pcr).toFixed(2)}) reflects heavy call buildup / overhead supply.` };
        return { bias: "SIDEWAYS", reason: `Mid-range PCR OI (${Number(pcr).toFixed(2)}) shows balanced call/put positioning.` };
      },
      live: (d) => {
        const s = d?.summary || {};
        if (s.pcr_oi == null) return "";
        const read = s.pcr_oi >= 1.2 ? "Put-heavy (hedged / potential floor)" : s.pcr_oi <= 0.7 ? "Call-heavy (upside crowding / caution)" : "Balanced positioning";
        return `Live: PCR OI ${Number(s.pcr_oi).toFixed(2)} · ${read}.`;
      },
    },
    max_pain: {
      title: "MAX PAIN STRIKE",
      body: "The expiry price where option buyers collectively receive the smallest payout (and sellers keep the most premium). Price sometimes gravitates near Max Pain during quiet expiry pinning — stronger when dealer Net GEX is positive.",
      view: (d) => {
        const s = d?.summary || {};
        const dist = s.max_pain_dist_pct;
        if (dist == null) return { bias: "SIDEWAYS", reason: "Max Pain unavailable." };
        if (dist >= 0.5) return { bias: "BULLISH", reason: `Max Pain ($${Number(s.max_pain_strike).toLocaleString()}) sits +${Number(dist).toFixed(2)}% above spot — mild upward pin pull.` };
        if (dist <= -0.5) return { bias: "BEARISH", reason: `Max Pain ($${Number(s.max_pain_strike).toLocaleString()}) sits ${Number(dist).toFixed(2)}% below spot — mild downward pin pull.` };
        return { bias: "SIDEWAYS", reason: `Spot is already pinned near Max Pain ($${Number(s.max_pain_strike).toLocaleString()}, ${dist >= 0 ? "+" : ""}${Number(dist).toFixed(2)}%).` };
      },
      live: (d) => {
        const s = d?.summary || {};
        return s.max_pain_strike
          ? `Live: $${Number(s.max_pain_strike).toLocaleString()} (${s.max_pain_dist_pct >= 0 ? "+" : ""}${Number(s.max_pain_dist_pct).toFixed(2)}% from spot).`
          : "";
      },
    },
    oi_walls: {
      title: "CALL & PUT OI WALLS",
      body: "Call Wall (CW) is the strike with the largest Call OI — often acts as resistance / seller defense. Put Wall (PW) holds the largest Put OI — often acts as support / bounce zone.",
      view: (d) => _ocBiasFromOiWalls(d?.summary || {}),
      live: (d) => {
        const s = d?.summary || {};
        if (!s.call_wall && !s.put_wall) return "";
        return `Live: Range framed between PW $${s.put_wall ? Number(s.put_wall.strike).toLocaleString() : "--"} and CW $${s.call_wall ? Number(s.call_wall.strike).toLocaleString() : "--"}.`;
      },
    },
    skew_fly: {
      title: "25Δ SKEW (RR) & BUTTERFLY",
      body: "Risk Reversal (RR) = 25Δ Put IV minus 25Δ Call IV. Positive RR means downside crash protection is more expensive than upside calls (fear/hedging). Butterfly measures how rich the wings are compared to ATM.",
      view: (d) => _ocBiasFromSkew(d?.summary || {}),
      live: (d) => {
        const s = d?.summary || {};
        if (s.skew_25d_rr == null) return "";
        const read = s.skew_25d_rr > 2 ? "Strong downside put bid (fear)" : s.skew_25d_rr < -2 ? "Call skew (upside FOMO)" : "Balanced skew";
        return `Live: RR ${s.skew_25d_rr >= 0 ? "+" : ""}${s.skew_25d_rr}% · ${read}.`;
      },
    },
    net_gex: {
      title: "NET DEALER GEX (1% MOVE)",
      body: "Estimated USD dealer Gamma Exposure per 1% underlying move. Positive (LONG GAMMA) = dealers hedge by selling rallies & buying dips (pinning/range-bound). Negative (SHORT GAMMA) = hedges amplify moves (trend/volatility breakout).",
      view: (d) => {
        const s = d?.summary || {};
        const gex = Number(s.net_gex_usd || 0);
        if (gex >= 0) {
          return { bias: "SIDEWAYS", reason: `Positive Net GEX (+${_ocFmtCompact(gex)}) dampens volatility — dealers hedge against swings (pinning).` };
        }
        const bp = Number(s.basis_pct || 0);
        const rr = s.skew_25d_rr != null ? Number(s.skew_25d_rr) : 0;
        const pcr = s.pcr_oi != null ? Number(s.pcr_oi) : 1;
        if (bp < 0 || rr > 1.5 || pcr < 0.75) {
          return { bias: "BEARISH", reason: `Negative Net GEX (${_ocFmtCompact(gex)}) amplifies swings with bearish basis/skew/PCR pressure.` };
        }
        return { bias: "BULLISH", reason: `Negative Net GEX (${_ocFmtCompact(gex)}) amplifies breakouts with constructive basis/positioning.` };
      },
      live: (d) => {
        const s = d?.summary || {};
        return s.gamma_regime ? `Live: ${_ocFmtCompact(s.net_gex_usd)} · ${s.gamma_regime}.` : "";
      },
    },
    chart_oi: {
      title: "OI PROFILE BY STRIKE",
      body: "Compares Call OI (red bars) vs Put OI (green bars) around ATM. Tall red bars highlight overhead supply; tall green bars highlight support; the dashed amber line marks Max Pain.",
      view: (d) => _ocBiasFromOiWalls(d?.summary || {}),
      live: () => "Tip: Hover any strike bar on the chart to inspect exact CE/PE OI, Δ6h, and PCR.",
    },
    chart_smile: {
      title: "IV SMILE & SKEW CURVE",
      body: "Plots Call IV (cyan) and Put IV (amber) across strikes. Steep left side = expensive downside puts (crash protection). Steep right side = expensive upside calls. U-shape = elevated tail-move pricing.",
      view: (d) => _ocBiasFromSkew(d?.summary || {}),
      live: () => "Tip: Hover the curve to inspect exact Call IV%, Put IV%, Delta, and Skew at each strike.",
    },
    chart_term: {
      title: "IV TERM STRUCTURE",
      body: "ATM Implied Volatility plotted from the nearest expiry (0 DTE) out to Monthly. Upward slope = Contango (normal); downward slope = Backwardation (stress / short-term event priced in).",
      view: (d) => {
        const st = String((d?.summary || {}).term_structure_state || "");
        if (st.includes("BACKWARD")) return { bias: "BEARISH", reason: "Near-term IV exceeds longer expiries (Backwardation) — short-term fear/stress." };
        return { bias: "SIDEWAYS", reason: st.includes("CONTANGO") ? "Normal upward Contango curve favors range-bound decay strategies." : "Flat curve across expiries suggests neutral volatility expectations." };
      },
      live: (d) => `Live curve: ${(d?.summary || {}).term_structure_state || "FLAT"} across ${(d?.charts?.term_structure || []).length} live expiries.`,
    },
    hdr_calls: { title: "CALL OPTIONS (CE)", body: "Right to buy the underlying at the strike price. Calls gain value when spot rises above strike. Shaded rows are In-The-Money (Strike < Spot).", live: () => "Click any Call cell to inspect full contract metrics below." },
    hdr_puts: { title: "PUT OPTIONS (PE)", body: "Right to sell the underlying at the strike price. Puts gain value when spot falls below strike. Shaded rows are In-The-Money (Strike > Spot).", live: () => "Click any Put cell to inspect full contract metrics below." },
    col_oi: { title: "OPEN INTEREST (OI)", body: "Total active open contracts in BTC (bar width = relative size vs largest strike on that side). Higher OI = stronger market interest and tighter liquidity.", live: () => "Watch extreme OI strikes for support/resistance (PW/CW tags)." },
    col_oi_chg_6h: { title: "6H OI CHANGE (ΔOI 6h)", body: "Dollar change in Open Interest over the past 6 hours. Positive green = fresh positions opening; negative red = traders closing/unwinding.", live: () => "Fresh Call/Put buildup right at a strike confirms conviction." },
    col_vol: { title: "24H VOLUME", body: "Contracts traded over the last 24 hours in BTC. Volume > OI signals active intraday turnover; low volume means thinner fills.", live: () => "Prefer liquid high-volume strikes for market orders." },
    col_iv: { title: "MARK IMPLIED VOLATILITY (IV%)", body: "Annualized volatility implied by this option's mark price. Higher IV = richer premium (favors sellers); lower IV = cheaper premium (favors buyers).", live: () => "Compare against nearby strikes and expiries to spot mispriced wings." },
    col_delta: { title: "DELTA (Δ)", body: "Price change per $1 move in BTC (0 to +1 for Calls, -1 to 0 for Puts). Also approximates probability of expiring In-The-Money (|Δ| ≈ P(ITM)).", live: () => "0.50Δ = ATM · 0.25Δ = standard strangle leg · 0.15Δ = deep OTM." },
    col_gamma: { title: "GAMMA (Γ)", body: "How fast Delta accelerates per $1 move in BTC. Peaks sharply at ATM near expiry (0 DTE gamma risk = small BTC moves cause huge PnL swings).", live: () => "Keep short legs away from peak ATM gamma on expiry day." },
    col_theta: { title: "THETA (Θ / DAY)", body: "Estimated daily time decay in USD per 1 BTC notional (always negative for buyers, positive for sellers). Accelerates fastest in the final days before expiry.", live: () => "Theta pays sellers — best collected when IV ≥ realized volatility." },
    col_vega: { title: "VEGA (ν)", body: "Option price sensitivity to a +1% jump in Implied Volatility. Longer expiries have higher Vega; 0 DTE has very low Vega.", live: () => "High Vega means IV crush can hurt buyers even if spot moves sideways." },
    col_rho: { title: "RHO (ρ)", body: "Sensitivity to a +1% change in interest rates. Minor effect for short-dated crypto options compared to Delta/Theta/Vega.", live: () => "Mostly relevant for long-dated Monthly/Quarterly contracts." },
    col_pitm: { title: "P(ITM) — PROBABILITY ITM", body: "Risk-neutral probability ≈ |Δ| × 100% that this strike finishes In-The-Money at expiry. Selling a 20% P(ITM) option implies ~80% theoretical chance it expires worthless.", live: () => "Balance P(ITM) against credit received & stop-loss distance." },
    col_bid: { title: "BEST BID", body: "Highest price buyers will pay right now. Market SELL orders fill at BID.", live: () => "Click any cell to inspect exact Bid × Ask book depth below." },
    col_ask: { title: "BEST ASK", body: "Lowest price sellers will accept right now. Market BUY orders fill at ASK.", live: () => "Avoid wide Ask−Bid gaps when entering market orders." },
    col_spd: { title: "BID-ASK SPREAD %", body: "(Ask − Bid) / Mid × 100%. Measures hidden execution friction. Red (>5%) means wide spread — limit orders strongly preferred over market orders.", live: () => "Tight spreads (<2%) give the cleanest entry & exit fills." },
    col_mark: { title: "MARK PRICE", body: "Exchange fair value used for PnL, margin, and liquidation checks (resistant to single illiquid prints). Includes Intrinsic + Extrinsic value.", live: () => "Click any cell to see exact Intrinsic / Extrinsic split." },
    col_strike: { title: "STRIKE PRICE & TAGS", body: "Contract exercise price. Badges mark key levels: MP = Max Pain, CW = Call OI Wall (resistance), PW = Put OI Wall (support).", live: () => "Amber outline marks the ATM strike closest to live Spot." },
  };

  function renderOcInfoView(doc, data) {
    const viewEl = document.getElementById("ocInfoPopView");
    if (!viewEl) return;
    const v = doc && typeof doc.view === "function" ? doc.view(data) : null;
    if (!v || !v.bias) {
      viewEl.className = "oc-info-pop-view hidden";
      viewEl.innerHTML = "";
      return;
    }
    const bias = String(v.bias).toUpperCase();
    const cls = bias === "BULLISH" ? "view-bullish" : bias === "BEARISH" ? "view-bearish" : "view-sideways";
    const arrow = bias === "BULLISH" ? "▲" : bias === "BEARISH" ? "▼" : "◆";
    viewEl.className = `oc-info-pop-view ${cls}`;
    viewEl.innerHTML = `<span class="oc-view-pill">${arrow} ${bias}</span><span class="oc-view-reason">${_paEsc(v.reason || "")}</span>`;
  }

  function showOcHoverTip(html, clientX, clientY) {
    const tip = document.getElementById("ocHoverTip");
    if (!tip || !html) return;
    tip.innerHTML = html;
    tip.classList.remove("hidden");
    const w = tip.offsetWidth || 230;
    const h = tip.offsetHeight || 90;
    let left = clientX + 14;
    let top = clientY + 14;
    if (left + w > window.innerWidth - 12) left = clientX - w - 12;
    if (left < 12) left = 12;
    if (top + h > window.innerHeight - 12) top = clientY - h - 12;
    if (top < 12) top = 12;
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
  }

  function hideOcHoverTip() {
    document.getElementById("ocHoverTip")?.classList.add("hidden");
  }

  function showOcInfoPopover(key, anchorEl) {
    const doc = OC_INFO_DOCS[key];
    const pop = document.getElementById("ocInfoPopover");
    if (!doc || !pop || !anchorEl) return;
    _ocState.openInfoKey = key;
    document.querySelectorAll(".oc-info-btn.active").forEach((b) => b.classList.remove("active"));
    anchorEl.classList.add("active");

    document.getElementById("ocInfoPopTitle").textContent = doc.title;
    document.getElementById("ocInfoPopBody").textContent = doc.body;
    renderOcInfoView(doc, _ocState.data);
    const liveEl = document.getElementById("ocInfoPopLive");
    liveEl.textContent = doc.live ? (doc.live(_ocState.data) || "") : "";

    pop.classList.remove("hidden");
    const rect = anchorEl.getBoundingClientRect();
    const popW = pop.offsetWidth || 300;
    const popH = pop.offsetHeight || 160;
    let left = rect.left + rect.width / 2 - popW / 2;
    let top = rect.bottom + 8;
    if (left + popW > window.innerWidth - 12) left = window.innerWidth - popW - 12;
    if (left < 12) left = 12;
    if (top + popH > window.innerHeight - 12) top = rect.top - popH - 8;
    if (top < 12) top = 12;
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
  }

  function hideOcInfoPopover() {
    _ocState.openInfoKey = "";
    document.getElementById("ocInfoPopover")?.classList.add("hidden");
    document.querySelectorAll(".oc-info-btn.active").forEach((b) => b.classList.remove("active"));
  }

  function refreshOpenOcInfoLive() {
    if (!_ocState.openInfoKey) return;
    const doc = OC_INFO_DOCS[_ocState.openInfoKey];
    const liveEl = document.getElementById("ocInfoPopLive");
    if (doc) renderOcInfoView(doc, _ocState.data);
    if (doc && liveEl) {
      liveEl.textContent = doc.live ? (doc.live(_ocState.data) || "") : "";
    }
  }

  function activateChainView() {
    if (!_ocState.bound) {
      _ocState.bound = true;
      document.getElementById("chainView")?.addEventListener("click", (e) => {
        const infoBtn = e.target.closest("button.oc-info-btn[data-oc-info]");
        if (infoBtn) {
          e.stopPropagation();
          e.preventDefault();
          const key = infoBtn.dataset.ocInfo;
          if (_ocState.openInfoKey === key) hideOcInfoPopover();
          else showOcInfoPopover(key, infoBtn);
          return;
        }
        if (!e.target.closest("#ocInfoPopover")) {
          hideOcInfoPopover();
        }
      });
      document.getElementById("btnOcInfoClose")?.addEventListener("click", (e) => {
        e.stopPropagation();
        hideOcInfoPopover();
      });
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && _ocState.openInfoKey) hideOcInfoPopover();
      });
      document.getElementById("ocUnderlyingGroup")?.addEventListener("click", (e) => {
        const b = e.target.closest("[data-oc-u]");
        if (!b) return;
        _ocState.underlying = b.dataset.ocU;
        _ocState.settlementTime = "";
        _ocState.sdCustomDte = null;
        _ocState.selected = null;
        _ocState.needsCenterScroll = true;
        document.querySelectorAll("[data-oc-u]").forEach((x) => x.classList.toggle("active", x === b));
        loadChainDashboard(true);
      });
      document.getElementById("ocBucketGroup")?.addEventListener("click", (e) => {
        const b = e.target.closest("[data-oc-b]");
        if (!b) return;
        _ocState.expiryBucket = b.dataset.ocB;
        _ocState.settlementTime = "";
        _ocState.sdCustomDte = null;
        _ocState.selected = null;
        _ocState.needsCenterScroll = true;
        document.querySelectorAll("[data-oc-b]").forEach((x) => x.classList.toggle("active", x === b));
        loadChainDashboard(false);
      });
      document.getElementById("ocExpirySelect")?.addEventListener("change", (e) => {
        _ocState.settlementTime = e.target.value;
        _ocState.sdCustomDte = null;
        _ocState.selected = null;
        _ocState.needsCenterScroll = true;
        loadChainDashboard(false);
      });
      document.getElementById("ocStrikeWindow")?.addEventListener("change", (e) => {
        _ocState.strikeWindow = e.target.value;
        _ocState.needsCenterScroll = true;
        if (_ocState.data) renderChainTable(_ocState.data);
      });
      document.getElementById("ocColModeGroup")?.addEventListener("click", (e) => {
        const b = e.target.closest("[data-oc-cm]");
        if (!b) return;
        _ocState.colMode = b.dataset.ocCm;
        document.querySelectorAll("[data-oc-cm]").forEach((x) => x.classList.toggle("active", x === b));
        if (_ocState.data) renderChainTable(_ocState.data);
      });
      document.getElementById("btnOcToggleCharts")?.addEventListener("click", (e) => {
        _ocState.showCharts = !_ocState.showCharts;
        e.currentTarget.classList.toggle("active", _ocState.showCharts);
        document.getElementById("ocChartsDeck")?.classList.toggle("hidden", !_ocState.showCharts);
        if (_ocState.showCharts && _ocState.data) {
          requestAnimationFrame(() => drawOcAllCharts(_ocState.data));
        }
      });
      document.getElementById("btnOcAutoRefresh")?.addEventListener("click", (e) => {
        _ocState.autoRefresh = !_ocState.autoRefresh;
        e.currentTarget.classList.toggle("active", _ocState.autoRefresh);
        e.currentTarget.textContent = _ocState.autoRefresh ? "AUTO 1s" : "AUTO OFF";
      });
      document.getElementById("btnOcRefresh")?.addEventListener("click", () => {
        ensureOcDailyCandles(_ocState.underlying, true);
        loadChainDashboard(true);
      });
      const applyOcSdDays = (raw, persist = true) => {
        const v = Math.max(2, Math.min(150, Math.round(Number(raw) || 14)));
        _ocState.sdDays = v;
        if (persist) {
          try { localStorage.setItem("delta_oc_sd_days", String(v)); } catch (_) {}
        }
        if (_ocState.data) {
          renderOcSdBands(_ocState.data);
          renderChainTable(_ocState.data);
          refreshOpenOcInfoLive();
        }
      };
      document.getElementById("btnOcSdDteAuto")?.addEventListener("click", () => {
        _ocState.sdCustomDte = null;
        if (_ocState.data) {
          renderOcSdBands(_ocState.data);
          renderChainTable(_ocState.data);
          refreshOpenOcInfoLive();
        }
      });
      document.getElementById("ocSdDteInput")?.addEventListener("input", (e) => {
        const raw = String(e.target.value || "").trim();
        if (!raw) return;
        const n = Number(raw);
        if (isFinite(n) && n > 0) {
          _ocState.sdCustomDte = Math.max(1 / 24, Math.min(365, n));
          if (_ocState.data) {
            renderOcSdBands(_ocState.data);
            renderChainTable(_ocState.data);
            refreshOpenOcInfoLive();
          }
        }
      });
      document.getElementById("ocSdDteInput")?.addEventListener("change", (e) => {
        const raw = String(e.target.value || "").trim();
        const n = Number(raw);
        if (!raw || !isFinite(n) || n <= 0) {
          _ocState.sdCustomDte = null;
        } else {
          _ocState.sdCustomDte = Math.max(1 / 24, Math.min(365, n));
        }
        if (_ocState.data) {
          renderOcSdBands(_ocState.data);
          renderChainTable(_ocState.data);
          refreshOpenOcInfoLive();
        }
      });
      document.getElementById("ocSdHistSelect")?.addEventListener("change", (e) => {
        const v = String(e.target.value || "");
        if (v === "custom") {
          const inp = document.getElementById("ocSdDaysInput");
          inp?.focus();
          inp?.select();
          return;
        }
        applyOcSdDays(Number(v), true);
      });
      document.getElementById("ocSdDaysInput")?.addEventListener("input", (e) => {
        const n = Number(e.target.value);
        if (isFinite(n) && n >= 2 && n <= 150) {
          applyOcSdDays(n, true);
        }
      });
      document.getElementById("ocSdDaysInput")?.addEventListener("change", (e) => {
        applyOcSdDays(e.target.value, true);
        e.target.value = String(_ocState.sdDays);
      });
      document.getElementById("ocSdMultGroup")?.addEventListener("click", (e) => {
        const b = e.target.closest("[data-oc-sdm]");
        if (!b) return;
        const m = Math.max(1, Math.min(3, Math.round(Number(b.dataset.ocSdm) || 1)));
        _ocState.sdMult = m;
        try { localStorage.setItem("delta_oc_sd_mult", String(m)); } catch (_) {}
        if (_ocState.data) {
          renderOcSdBands(_ocState.data);
          renderChainTable(_ocState.data);
          refreshOpenOcInfoLive();
        }
      });
      document.getElementById("ocChainBody")?.addEventListener("click", (e) => {
        if (e.target.closest(".oc-info-btn")) return;
        const td = e.target.closest("td[data-oc-strike]");
        if (!td) return;
        const k = Number(td.dataset.ocStrike);
        const side = td.dataset.ocSide || "call";
        _ocState.selected = { side, strike: k };
        if (_ocState.data) {
          renderChainTable(_ocState.data);
          renderOcInspector(_ocState.data);
        }
      });
      document.getElementById("btnOcStageF4")?.addEventListener("click", () => {
        stageSelectedInF4();
      });
      const ocHead = document.getElementById("ocChainHead");
      if (ocHead) {
        const showHdrTip = (e) => {
          const th = e.target.closest("th[data-oc-tip]");
          if (!th) return;
          const doc = OC_INFO_DOCS[th.dataset.ocTip];
          if (!doc) return;
          const liveTxt = doc.live ? doc.live(_ocState.data) : "";
          const html = `<div class="oc-ht-title"><span>${_paEsc(doc.title)}</span></div><div class="oc-ht-note">${_paEsc(doc.body)}</div>${liveTxt ? `<div class="oc-ht-note" style="color:#fde68a; margin-top:4px;">${_paEsc(liveTxt)}</div>` : ""}`;
          showOcHoverTip(html, e.clientX, e.clientY);
        };
        ocHead.addEventListener("mouseover", showHdrTip);
        ocHead.addEventListener("mousemove", showHdrTip);
        ocHead.addEventListener("mouseleave", () => hideOcHoverTip());
      }
      const bindOcChartHover = (canvasId, key, drawFn, idxFn, htmlFn) => {
        const c = document.getElementById(canvasId);
        if (!c) return;
        c.addEventListener("mousemove", (e) => {
          const meta = _ocState.chartMeta[key];
          if (!meta || !meta.pts || !meta.pts.length || !_ocState.data) return;
          const rect = c.getBoundingClientRect();
          const ox = e.clientX - rect.left;
          const idx = idxFn(meta, ox);
          if (idx == null || idx < 0 || idx >= meta.pts.length) {
            _ocState.chartHover[key] = null;
            hideOcHoverTip();
            drawFn(_ocState.data);
            return;
          }
          _ocState.chartHover[key] = { idx, clientX: e.clientX, clientY: e.clientY };
          drawFn(_ocState.data);
          showOcHoverTip(htmlFn(meta.pts[idx], _ocState.data, meta), e.clientX, e.clientY);
        });
        c.addEventListener("mouseleave", () => {
          _ocState.chartHover[key] = null;
          hideOcHoverTip();
          if (_ocState.data && _ocState.showCharts) drawFn(_ocState.data);
        });
      };
      bindOcChartHover(
        "ocChartOi",
        "oi",
        drawOcOiChart,
        (meta, ox) => Math.max(0, Math.min(meta.pts.length - 1, Math.floor((ox - meta.padL) / meta.slotW))),
        _ocOiHoverHtml
      );
      bindOcChartHover(
        "ocChartSmile",
        "smile",
        drawOcSmileChart,
        (meta, ox) => {
          const n = meta.pts.length;
          if (n <= 1) return 0;
          const t = (ox - meta.padL) / meta.pw;
          return Math.max(0, Math.min(n - 1, Math.round(t * (n - 1))));
        },
        _ocSmileHoverHtml
      );
      bindOcChartHover(
        "ocChartTerm",
        "term",
        drawOcTermChart,
        (meta, ox) => {
          const n = meta.pts.length;
          if (n <= 1) return 0;
          const t = (ox - meta.padL) / meta.pw;
          return Math.max(0, Math.min(n - 1, Math.round(t * (n - 1))));
        },
        _ocTermHoverHtml
      );
      window.addEventListener("resize", () => {
        if (state.activeView === "chain" && _ocState.showCharts && _ocState.data) {
          drawOcAllCharts(_ocState.data);
        }
        hideOcInfoPopover();
        hideOcHoverTip();
      });
    }
    _ocState.needsCenterScroll = true;
    loadChainDashboard(false);
    startChainPoller();
  }

  function startChainPoller() {
    stopChainPoller();
    _ocState.poller = setInterval(() => {
      if (state.activeView === "chain" && _ocState.autoRefresh) {
        loadChainDashboard(false);
      }
    }, 1000);
  }

  function stopChainPoller() {
    if (_ocState.poller) {
      clearInterval(_ocState.poller);
      _ocState.poller = null;
    }
  }

  function computeOcSdBands(candles, spot, dteHours, lookbackDays, customDteDays = null) {
    if (!Array.isArray(candles) || !candles.length || !(spot > 0)) return null;
    const reqDays = Math.max(2, Math.min(150, Math.round(Number(lookbackDays) || 14)));
    const closes = candles
      .filter((c) => c && isFinite(Number(c.close)) && Number(c.close) > 0)
      .sort((a, b) => Number(a.time || 0) - Number(b.time || 0))
      .map((c) => Number(c.close));
    if (closes.length < 3) return null;
    const win = closes.length >= reqDays + 1 ? closes.slice(-(reqDays + 1)) : closes;
    const rets = [];
    for (let i = 1; i < win.length; i++) {
      if (win[i - 1] > 0 && win[i] > 0) rets.push(Math.log(win[i] / win[i - 1]));
    }
    const n = rets.length;
    if (n < 2) return null;
    const mean = rets.reduce((a, b) => a + b, 0) / n;
    const variance = rets.reduce((a, r) => a + (r - mean) * (r - mean), 0) / (n - 1);
    const dailySd = Math.sqrt(Math.max(0, variance));
    const annualHvPct = dailySd * Math.sqrt(365) * 100;
    const isCustom = customDteDays !== null && isFinite(Number(customDteDays)) && Number(customDteDays) > 0;
    const dteDays = isCustom
      ? Math.max(1 / 24, Math.min(365, Number(customDteDays)))
      : Math.max(Number(dteHours || 0) / 24, 1 / 24);
    const expirySd = dailySd * Math.sqrt(dteDays);
    const levels = {};
    for (const k of [1, 2, 3]) {
      const movePct = expirySd * k * 100;
      const moveUsd = spot * expirySd * k;
      levels[String(k)] = {
        mult: k,
        move_pct: Number(movePct.toFixed(2)),
        move_usd: Number(moveUsd.toFixed(2)),
        upper_band: Number((spot + moveUsd).toFixed(2)),
        lower_band: Number(Math.max(0, spot - moveUsd).toFixed(2)),
        upper_pct: Number(movePct.toFixed(2)),
        lower_pct: Number((-movePct).toFixed(2)),
      };
    }
    return {
      lookback_days: reqDays,
      actual_days: n,
      dte_hours: Number(Number(dteHours || 0).toFixed(2)),
      dte_days: Number(dteDays.toFixed(4)),
      dte_is_custom: isCustom,
      daily_sd_pct: Number((dailySd * 100).toFixed(3)),
      expiry_sd_pct: Number((expirySd * 100).toFixed(3)),
      annual_hv_pct: Number(annualHvPct.toFixed(2)),
      spot_price: Number(spot.toFixed(2)),
      levels,
    };
  }

  async function ensureOcDailyCandles(underlying, force = false) {
    const u = String(underlying || "BTC").toUpperCase();
    const cached = _ocState.dailyCandlesCache[u];
    const now = Date.now();
    if (!force && cached) {
      if (cached.inflight) return;
      if (cached.candles?.length && (now - cached.ts) < 300000) return;
    }
    _ocState.dailyCandlesCache[u] = { ts: cached?.ts || 0, candles: cached?.candles || [], inflight: true };
    try {
      const qs = new URLSearchParams({
        symbol: `${u}USD`,
        resolution: "1d",
        limit: "160",
        bridge_mode: state.bridgeMode || "auto",
      });
      const res = await apiGet(`/api/candles?${qs.toString()}`);
      const candles = Array.isArray(res?.candles) ? res.candles : [];
      _ocState.dailyCandlesCache[u] = { ts: Date.now(), candles: candles.length ? candles : (cached?.candles || []), inflight: false };
      if (state.activeView === "chain" && _ocState.underlying === u && _ocState.data) {
        renderOcSdBands(_ocState.data);
        renderChainTable(_ocState.data);
        refreshOpenOcInfoLive();
      }
    } catch (_err) {
      _ocState.dailyCandlesCache[u] = { ts: cached?.ts || 0, candles: cached?.candles || [], inflight: false };
    }
  }

  function renderOcSdBands(data) {
    const days = _ocState.sdDays;
    const mult = _ocState.sdMult;
    const customDte = _ocState.sdCustomDte;
    const isCustomDte = customDte !== null && isFinite(Number(customDte)) && Number(customDte) > 0;
    const histSel = document.getElementById("ocSdHistSelect");
    if (histSel && document.activeElement !== histSel) {
      const presets = ["7", "10", "14", "20", "30", "60", "90"];
      histSel.value = presets.includes(String(days)) ? String(days) : "custom";
    }
    const daysInp = document.getElementById("ocSdDaysInput");
    if (daysInp && document.activeElement !== daysInp) {
      daysInp.value = String(days);
    }
    document.querySelectorAll("#ocSdMultGroup [data-oc-sdm]").forEach((btn) => {
      btn.classList.toggle("active", Number(btn.dataset.ocSdm) === mult);
    });
    const autoBtn = document.getElementById("btnOcSdDteAuto");
    if (autoBtn) autoBtn.classList.toggle("active", !isCustomDte);

    const lblL = document.getElementById("ocSdLowerLbl");
    const valL = document.getElementById("ocSdLowerVal");
    const pctL = document.getElementById("ocSdLowerPct");
    const lblU = document.getElementById("ocSdUpperLbl");
    const valU = document.getElementById("ocSdUpperVal");
    const pctU = document.getElementById("ocSdUpperPct");
    const metaEl = document.getElementById("ocSdMeta");
    if (lblL) lblL.textContent = `LOWER (-${mult}σ)`;
    if (lblU) lblU.textContent = `UPPER (+${mult}σ)`;

    const s = data?.summary || {};
    const spot = Number(s.spot_price || 0);
    const dteHours = Number((data?.selected_expiry || {}).dte_hours || 0);
    const activeDteDays = isCustomDte
      ? Math.max(1 / 24, Math.min(365, Number(customDte)))
      : Math.max(dteHours / 24, 1 / 24);
    const dteInp = document.getElementById("ocSdDteInput");
    if (dteInp) {
      dteInp.classList.toggle("is-custom", isCustomDte);
      if (document.activeElement !== dteInp) {
        dteInp.value = activeDteDays < 2 ? activeDteDays.toFixed(2) : activeDteDays < 20 ? activeDteDays.toFixed(1) : activeDteDays.toFixed(1);
      }
    }
    const u = String(data?.underlying || _ocState.underlying || "BTC").toUpperCase();

    let sd = null;
    if (
      !isCustomDte &&
      data?.sd_bands &&
      Number(data.sd_bands.lookback_days) === days &&
      Math.abs(Number(data.sd_bands.spot_price || 0) - spot) <= Math.max(1, spot * 0.002)
    ) {
      sd = data.sd_bands;
    } else {
      const cache = _ocState.dailyCandlesCache[u];
      if (cache?.candles?.length) {
        sd = computeOcSdBands(cache.candles, spot, dteHours, days, isCustomDte ? activeDteDays : null);
      } else {
        ensureOcDailyCandles(u, false);
      }
    }
    _ocState.sdComputed = sd;

    const fmtBandPx = (v) => {
      const n = Number(v || 0);
      return n >= 1000
        ? `$${n.toLocaleString("en-US", { maximumFractionDigits: 1 })}`
        : `$${n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    };
    const fmtMoveUsd = (v) => {
      const n = Number(v || 0);
      return n >= 100
        ? `$${n.toLocaleString("en-US", { maximumFractionDigits: 0 })}`
        : `$${n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    };

    const lv = sd?.levels?.[String(mult)];
    if (!sd || !lv) {
      if (valL) valL.textContent = "--";
      if (pctL) pctL.textContent = "--";
      if (valU) valU.textContent = "--";
      if (pctU) pctU.textContent = "--";
      if (metaEl) metaEl.textContent = `Loading ${u}USD daily history (${days}D)...`;
      return;
    }

    if (valL) valL.textContent = fmtBandPx(lv.lower_band);
    if (pctL) pctL.textContent = `-${Number(lv.move_pct).toFixed(2)}% (-${fmtMoveUsd(lv.move_usd)})`;
    if (valU) valU.textContent = fmtBandPx(lv.upper_band);
    if (pctU) pctU.textContent = `+${Number(lv.move_pct).toFixed(2)}% (+${fmtMoveUsd(lv.move_usd)})`;
    if (metaEl) {
      const dteTag = isCustomDte
        ? `CUSTOM ${activeDteDays.toFixed(1)}d`
        : dteHours >= 48
        ? `EXP ${(dteHours / 24).toFixed(1)}d`
        : `EXP ${dteHours.toFixed(1)}h`;
      const ivTag = s.atm_iv_pct != null ? ` · IV ${Number(s.atm_iv_pct).toFixed(1)}%` : "";
      metaEl.textContent = `Daily σ ${Number(sd.daily_sd_pct).toFixed(2)}% (${sd.actual_days}d) · Exp σ ${Number(sd.expiry_sd_pct).toFixed(2)}% (${dteTag}) · HV ${Number(sd.annual_hv_pct).toFixed(1)}%${ivTag}`;
    }
  }

  async function loadChainDashboard(force = false) {
    if (_ocState.inFlight && !force) return;
    _ocState.inFlight = true;
    ensureOcDailyCandles(_ocState.underlying, false);
    const qs = new URLSearchParams({
      underlying: _ocState.underlying,
      force: force ? "1" : "0",
      sd_days: String(_ocState.sdDays),
    });
    if (_ocState.sdCustomDte !== null && isFinite(Number(_ocState.sdCustomDte)) && Number(_ocState.sdCustomDte) > 0) {
      qs.set("sd_dte_days", String(_ocState.sdCustomDte));
    }
    if (_ocState.settlementTime) {
      qs.set("settlement_time", _ocState.settlementTime);
    } else if (_ocState.expiryBucket) {
      qs.set("expiry_bucket", _ocState.expiryBucket);
    }
    try {
      const data = await apiGet(`/api/options/dashboard?${qs.toString()}`);
      if (!data || !data.success) return;
      _ocState.data = data;
      renderChainDashboard(data);
    } catch (_err) {
      /* ignore transient */
    } finally {
      _ocState.inFlight = false;
    }
  }

  function _ocFmtCompact(v) {
    const n = Number(v || 0);
    const a = Math.abs(n);
    const sgn = n < 0 ? "-" : "";
    if (a >= 1e6) return `${sgn}$${(a / 1e6).toFixed(2)}M`;
    if (a >= 1e3) return `${sgn}$${(a / 1e3).toFixed(1)}K`;
    return `${sgn}$${a.toFixed(0)}`;
  }

  function renderChainDashboard(data) {
    const s = data.summary || {};
    const expSel = document.getElementById("ocExpirySelect");
    const selSt = (data.selected_expiry || {}).settlement_time || "";
    const expList = data.expiries || [];
    const expSig = `${selSt}|${expList.map((e) => `${e.settlement_time}:${e.label}`).join(",")}`;
    // Only rebuild <select> when list/selection actually changed so 1s ticks never close an open menu
    if (expSel && expSig !== _ocState.lastExpirySig && document.activeElement !== expSel) {
      _ocState.lastExpirySig = expSig;
      expSel.innerHTML = expList.map((e) =>
        `<option value="${_paEsc(e.settlement_time)}"${e.settlement_time === selSt ? " selected" : ""}>${_paEsc(e.label)}</option>`
      ).join("");
    }
    const selB = (data.selected_expiry || {}).bucket || "";
    const bc = data.bucket_counts || {};
    document.querySelectorAll("[data-oc-b]").forEach((btn) => {
      const b = btn.dataset.ocB;
      btn.classList.toggle("active", b === selB);
      const cnt = bc[b];
      const html = `${b.toUpperCase()}${cnt ? `<span class="oc-b-cnt">(${cnt})</span>` : ""}`;
      if (btn.innerHTML !== html) btn.innerHTML = html;
    });

    const upd = document.getElementById("ocUpdatedLbl");
    if (upd) upd.textContent = data.updated_label || "--";

    document.getElementById("ocKpiSpot").textContent = s.spot_price > 0 ? `$${Number(s.spot_price).toLocaleString("en-US", { maximumFractionDigits: 1 })}` : "--";
    const basisSign = s.basis_usd >= 0 ? "+" : "";
    const fundTxt = s.funding_rate_pct != null ? ` · F:${s.funding_rate_pct >= 0 ? "+" : ""}${Number(s.funding_rate_pct).toFixed(3)}%` : "";
    document.getElementById("ocKpiBasis").textContent = `B:${basisSign}$${Number(s.basis_usd || 0).toFixed(1)}${fundTxt}`;

    document.getElementById("ocKpiStraddle").textContent = s.straddle_mark > 0 ? `$${Number(s.straddle_mark).toFixed(1)} (±${Number(s.implied_move_pct).toFixed(2)}%)` : "--";
    document.getElementById("ocKpiExpRange").textContent = s.expected_high > 0 ? `$${Number(s.expected_low).toLocaleString()} – $${Number(s.expected_high).toLocaleString()}` : "--";

    document.getElementById("ocKpiAtmIv").textContent = s.atm_iv_pct != null ? `${Number(s.atm_iv_pct).toFixed(2)}%` : "--";
    const tsEl = document.getElementById("ocKpiTermState");
    tsEl.textContent = s.term_structure_state || "FLAT";
    tsEl.style.color = String(s.term_structure_state).includes("BACKWARD") ? "#f87171" : (String(s.term_structure_state).includes("CONTANGO") ? "#4ade80" : "#94a3b8");

    const pcrEl = document.getElementById("ocKpiPcr");
    pcrEl.textContent = `${s.pcr_oi != null ? Number(s.pcr_oi).toFixed(2) : "--"} / ${s.pcr_vol != null ? Number(s.pcr_vol).toFixed(2) : "--"}`;
    pcrEl.className = "oc-kpi-v " + (s.pcr_oi >= 1.1 ? "green" : (s.pcr_oi != null && s.pcr_oi <= 0.7 ? "red" : ""));
    document.getElementById("ocKpiOiTotals").textContent = `CE ${_ocFmtCompact(s.total_call_oi_usd)} · PE ${_ocFmtCompact(s.total_put_oi_usd)}`;

    document.getElementById("ocKpiMaxPain").textContent = s.max_pain_strike ? `$${Number(s.max_pain_strike).toLocaleString()}` : "--";
    document.getElementById("ocKpiMaxPainDist").textContent = s.max_pain_dist_pct != null ? `${s.max_pain_dist_pct >= 0 ? "+" : ""}${Number(s.max_pain_dist_pct).toFixed(2)}% from spot` : "--";

    const cw = s.call_wall;
    const pw = s.put_wall;
    document.getElementById("ocKpiWalls").textContent = `${cw ? "$" + Number(cw.strike).toLocaleString() : "--"} / ${pw ? "$" + Number(pw.strike).toLocaleString() : "--"}`;
    document.getElementById("ocKpiWallDist").textContent = `CE ${cw ? _ocFmtCompact(cw.oi_usd) : "--"} · PE ${pw ? _ocFmtCompact(pw.oi_usd) : "--"}`;

    const skEl = document.getElementById("ocKpiSkew");
    skEl.textContent = s.skew_25d_rr != null ? `RR ${s.skew_25d_rr >= 0 ? "+" : ""}${Number(s.skew_25d_rr).toFixed(2)}%` : "--";
    skEl.className = "oc-kpi-v " + (s.skew_25d_rr > 1.5 ? "red" : (s.skew_25d_rr < -1.5 ? "green" : ""));
    document.getElementById("ocKpiFly").textContent = s.butterfly_25d != null ? `Fly ${s.butterfly_25d >= 0 ? "+" : ""}${Number(s.butterfly_25d).toFixed(2)}%` : "25Δ smile wings";

    const gxEl = document.getElementById("ocKpiGex");
    gxEl.textContent = `${s.net_gex_usd >= 0 ? "+" : ""}${_ocFmtCompact(s.net_gex_usd)}`;
    gxEl.className = "oc-kpi-v " + (s.net_gex_usd >= 0 ? "green" : "red");
    document.getElementById("ocKpiGexRegime").textContent = s.gamma_regime || "--";

    renderOcSdBands(data);
    renderChainTable(data);
    renderOcInspector(data);
    refreshOpenOcInfoLive();
    if (_ocState.showCharts) {
      requestAnimationFrame(() => drawOcAllCharts(data));
    }
  }

  function renderChainTable(data) {
    const mode = _ocState.colMode;
    const colsByMode = {
      full: [
        { k: "oi", lbl: "OI", ik: "col_oi", tt: "Open Interest (BTC) & relative strike bar" },
        { k: "oi_chg_6h", lbl: "ΔOI 6h", ik: "col_oi_chg_6h", tt: "6-hour Open Interest USD change" },
        { k: "vol", lbl: "VOL", ik: "col_vol", tt: "24-hour trading volume (BTC)" },
        { k: "iv", lbl: "IV%", ik: "col_iv", tt: "Mark Implied Volatility (annualized %)" },
        { k: "delta", lbl: "Δ", ik: "col_delta", tt: "Delta — $ change per $1 spot move (~P(ITM))" },
        { k: "gamma", lbl: "Γ", ik: "col_gamma", tt: "Gamma — Delta acceleration per $1 spot move" },
        { k: "theta", lbl: "Θ", ik: "col_theta", tt: "Theta — daily time decay (USD/day per 1 BTC)" },
        { k: "vega", lbl: "ν", ik: "col_vega", tt: "Vega — price change per +1% IV jump" },
        { k: "bid", lbl: "BID", ik: "col_bid", tt: "Best Bid price (market SELL fills here)" },
        { k: "ask", lbl: "ASK", ik: "col_ask", tt: "Best Ask price (market BUY fills here)" },
        { k: "spd", lbl: "SPD%", ik: "col_spd", tt: "Bid-Ask spread as % of mid price" },
        { k: "mark", lbl: "MARK", ik: "col_mark", tt: "Exchange fair mark price (PnL & margin)" },
      ],
      exec: [
        { k: "oi", lbl: "OI", ik: "col_oi", tt: "Open Interest (BTC) & relative strike bar" },
        { k: "vol", lbl: "VOL", ik: "col_vol", tt: "24-hour trading volume (BTC)" },
        { k: "iv", lbl: "IV%", ik: "col_iv", tt: "Mark Implied Volatility (annualized %)" },
        { k: "delta", lbl: "Δ", ik: "col_delta", tt: "Delta — $ change per $1 spot move" },
        { k: "bid", lbl: "BID", ik: "col_bid", tt: "Best Bid price (market SELL)" },
        { k: "ask", lbl: "ASK", ik: "col_ask", tt: "Best Ask price (market BUY)" },
        { k: "spd", lbl: "SPD%", ik: "col_spd", tt: "Bid-Ask spread % of mid" },
        { k: "mark", lbl: "MARK", ik: "col_mark", tt: "Exchange fair mark price" },
      ],
      greeks: [
        { k: "iv", lbl: "IV%", ik: "col_iv", tt: "Mark Implied Volatility (%)" },
        { k: "delta", lbl: "Δ", ik: "col_delta", tt: "Delta — $ change per $1 spot move" },
        { k: "gamma", lbl: "Γ", ik: "col_gamma", tt: "Gamma — Delta acceleration" },
        { k: "theta", lbl: "Θ", ik: "col_theta", tt: "Theta — daily time decay" },
        { k: "vega", lbl: "ν", ik: "col_vega", tt: "Vega — +1% IV sensitivity" },
        { k: "rho", lbl: "ρ", ik: "col_rho", tt: "Rho — +1% rate sensitivity" },
        { k: "pitm", lbl: "P(ITM)", ik: "col_pitm", tt: "Approx. probability of expiring ITM (|Δ|%)" },
        { k: "mark", lbl: "MARK", ik: "col_mark", tt: "Exchange fair mark price" },
      ],
    };
    const cCols = colsByMode[mode] || colsByMode.full;
    const pCols = [...cCols].reverse();

    // Only rebuild thead when colMode changes (clean hover-only headers, zero `i` buttons!)
    const head = document.getElementById("ocChainHead");
    if (head && _ocState.lastHeaderMode !== mode) {
      _ocState.lastHeaderMode = mode;
      const thHtml = (c) => `<th data-oc-tip="${c.ik}"><span>${c.lbl}</span></th>`;
      head.innerHTML = `
        <tr>
          <th class="oc-hdr-call" colspan="${cCols.length}" data-oc-tip="hdr_calls"><span>CALLS (CE)</span></th>
          <th class="oc-hdr-strike" rowspan="2" data-oc-tip="col_strike"><span>STRIKE</span></th>
          <th class="oc-hdr-put" colspan="${pCols.length}" data-oc-tip="hdr_puts"><span>PUTS (PE)</span></th>
        </tr>
        <tr>
          ${cCols.map(thHtml).join("")}
          ${pCols.map(thHtml).join("")}
        </tr>`;
    }

    const allRows = data.strikes || [];
    const spot = Number((data.summary || {}).spot_price || 0);
    let rows = allRows;
    if (_ocState.strikeWindow !== "all" && allRows.length) {
      const span = Number(_ocState.strikeWindow) || 10;
      const atmIdx = Math.max(0, allRows.findIndex((r) => r.is_atm));
      rows = allRows.slice(Math.max(0, atmIdx - span), Math.min(allRows.length, atmIdx + span + 1));
    }

    const cellTitle = (leg, key, side) => {
      if (!leg) return `No ${side.toUpperCase()} contract listed`;
      const sym = leg.symbol;
      if (key === "oi") return `${sym} · OI: ${Number(leg.oi).toFixed(4)} BTC (${_ocFmtCompact(leg.oi_usd)}) · ${Number(leg.oi_pct_of_max || 0).toFixed(0)}% of max`;
      if (key === "oi_chg_6h") return `${sym} · 6h OI Change: $${Number(leg.oi_chg_6h || 0).toFixed(2)}`;
      if (key === "vol") return `${sym} · 24h Vol: ${Number(leg.volume).toFixed(4)} BTC (${_ocFmtCompact(leg.turnover_usd)})`;
      if (key === "iv") return `${sym} · IV Bid/Mark/Ask: ${leg.bid_iv_pct ?? "-"}/${leg.mark_iv_pct ?? "-"}/${leg.ask_iv_pct ?? "-"}%`;
      if (key === "delta") return `${sym} · Delta: ${leg.delta ?? "-"} · P(ITM) ≈ ${leg.prob_itm_pct ?? "-"}%`;
      if (key === "gamma") return `${sym} · Gamma: ${leg.gamma ?? "-"} (Delta change per $1 spot)`;
      if (key === "theta") return `${sym} · Theta: ${leg.theta ?? "-"} USD/day per 1 BTC`;
      if (key === "vega") return `${sym} · Vega: ${leg.vega ?? "-"} USD per +1% IV`;
      if (key === "rho") return `${sym} · Rho: ${leg.rho ?? "-"} USD per +1% rate`;
      if (key === "pitm") return `${sym} · Est. Probability ITM at expiry: ${leg.prob_itm_pct ?? "-"}%`;
      if (key === "bid") return `${sym} · Best Bid: $${Number(leg.bid).toFixed(1)} · Size: ${Number(leg.bid_size || 0).toFixed(0)} · Market SELL fills here`;
      if (key === "ask") return `${sym} · Best Ask: $${Number(leg.ask).toFixed(1)} · Size: ${Number(leg.ask_size || 0).toFixed(0)} · Market BUY fills here`;
      if (key === "spd") return `${sym} · Spread: $${Number(leg.spread_usd || 0).toFixed(1)} (${leg.spread_pct ?? "-"}% of mid)`;
      return `${sym} · Mark: $${Number(leg.mark).toFixed(1)} · Intr $${Number(leg.intrinsic).toFixed(1)} / Extr $${Number(leg.extrinsic).toFixed(1)} · BE $${Number(leg.breakeven).toLocaleString()}`;
    };

    const fmtCell = (leg, key, side, strike) => {
      const isSel = _ocState.selected && _ocState.selected.side === side && Math.abs(_ocState.selected.strike - strike) < 1e-6;
      const itmCls = leg && leg.itm ? (side === "call" ? " oc-itm-call" : " oc-itm-put") : "";
      const selCls = isSel ? " oc-cell-selected" : "";
      const attr = `data-oc-strike="${strike}" data-oc-side="${side}" title="${_paEsc(cellTitle(leg, key, side))}"`;
      if (!leg) return `<td class="oc-dim${selCls}" ${attr}>--</td>`;
      if (key === "oi") {
        const w = Math.max(0, Math.min(100, Number(leg.oi_pct_of_max || 0)));
        return `<td class="oc-oi-cell${itmCls}${selCls}" ${attr}><span class="oc-oi-bar ${side}" style="width:${w}%"></span><span class="oc-oi-txt">${Number(leg.oi).toFixed(2)}</span></td>`;
      }
      if (key === "oi_chg_6h") {
        const v = Number(leg.oi_chg_6h || 0);
        const cls = v > 0 ? " oc-pos" : (v < 0 ? " oc-neg" : " oc-dim");
        return `<td class="${cls}${itmCls}${selCls}" ${attr}>${v === 0 ? "0" : (v > 0 ? "+" : "") + _ocFmtCompact(v).replace("$", "")}</td>`;
      }
      if (key === "vol") return `<td class="${itmCls}${selCls}" ${attr}>${leg.volume > 0 ? Number(leg.volume).toFixed(2) : "-"}</td>`;
      if (key === "iv") return `<td class="oc-iv${itmCls}${selCls}" ${attr}>${leg.mark_iv_pct != null ? Number(leg.mark_iv_pct).toFixed(1) + "%" : "-"}</td>`;
      if (key === "delta") return `<td class="${itmCls}${selCls}" ${attr}>${leg.delta != null ? Number(leg.delta).toFixed(2) : "-"}</td>`;
      if (key === "gamma") return `<td class="oc-dim${itmCls}${selCls}" ${attr}>${leg.gamma != null ? Number(leg.gamma).toFixed(5) : "-"}</td>`;
      if (key === "theta") return `<td class="oc-neg${itmCls}${selCls}" ${attr}>${leg.theta != null ? Number(leg.theta).toFixed(1) : "-"}</td>`;
      if (key === "vega") return `<td class="${itmCls}${selCls}" ${attr}>${leg.vega != null ? Number(leg.vega).toFixed(1) : "-"}</td>`;
      if (key === "rho") return `<td class="oc-dim${itmCls}${selCls}" ${attr}>${leg.rho != null ? Number(leg.rho).toFixed(1) : "-"}</td>`;
      if (key === "pitm") return `<td class="${itmCls}${selCls}" ${attr}>${leg.prob_itm_pct != null ? Number(leg.prob_itm_pct).toFixed(0) + "%" : "-"}</td>`;
      if (key === "bid") return `<td class="oc-bid${itmCls}${selCls}" ${attr}>${leg.bid > 0 ? Number(leg.bid).toFixed(1) : "-"}</td>`;
      if (key === "ask") return `<td class="oc-ask${itmCls}${selCls}" ${attr}>${leg.ask > 0 ? Number(leg.ask).toFixed(1) : "-"}</td>`;
      if (key === "spd") {
        const sp = leg.spread_pct;
        const cls = sp != null && sp > 5 ? " oc-neg" : " oc-dim";
        return `<td class="${cls}${itmCls}${selCls}" ${attr}>${sp != null ? Number(sp).toFixed(1) + "%" : "-"}</td>`;
      }
      return `<td class="${itmCls}${selCls}" ${attr}><strong>${leg.mark > 0 ? Number(leg.mark).toFixed(1) : "-"}</strong></td>`;
    };

    const wrap = document.getElementById("ocChainWrap");
    const body = document.getElementById("ocChainBody");
    if (!body) return;
    if (!rows.length) {
      body.innerHTML = `<tr><td colspan="${cCols.length + pCols.length + 1}" style="padding:20px; text-align:center; color:var(--txt-dim);">No option strikes returned for this expiry.</td></tr>`;
      return;
    }

    const prevTop = wrap ? wrap.scrollTop : 0;
    const prevLeft = wrap ? wrap.scrollLeft : 0;

    const totalCols = cCols.length + pCols.length + 1;
    let spotInserted = false;
    const sdMult = _ocState.sdMult;
    const sdLv = _ocState.sdComputed?.levels?.[String(sdMult)] || null;
    let ubStrike = null;
    let lbStrike = null;
    if (sdLv && allRows.length) {
      ubStrike = allRows.reduce((best, r) => (Math.abs(r.strike - sdLv.upper_band) < Math.abs(best.strike - sdLv.upper_band) ? r : best), allRows[0]).strike;
      lbStrike = allRows.reduce((best, r) => (Math.abs(r.strike - sdLv.lower_band) < Math.abs(best.strike - sdLv.lower_band) ? r : best), allRows[0]).strike;
    }
    const htmlParts = [];
    for (const r of rows) {
      if (!spotInserted && spot > 0 && r.strike > spot) {
        spotInserted = true;
        htmlParts.push(`<tr class="oc-spot-divider" title="Live underlying index spot crossover"><td colspan="${totalCols}">── LIVE SPOT: $${spot.toLocaleString("en-US", { maximumFractionDigits: 1 })} ──</td></tr>`);
      }
      const rowTags = [...(r.tags || [])];
      let sdTagsHtml = "";
      if (ubStrike !== null && Math.abs(r.strike - ubStrike) < 1e-6) {
        rowTags.push(`${sdMult}σ UB`);
        sdTagsHtml += `<span class="oc-strike-tag ub">${sdMult}σ UB</span>`;
      }
      if (lbStrike !== null && Math.abs(r.strike - lbStrike) < 1e-6) {
        rowTags.push(`${sdMult}σ LB`);
        sdTagsHtml += `<span class="oc-strike-tag lb">${sdMult}σ LB</span>`;
      }
      const tagsHtml = (r.tags || []).map((t) => `<span class="oc-strike-tag ${t.toLowerCase()}">${t}</span>`).join("") + sdTagsHtml;
      const combM = ((r.call ? Number(r.call.mark || 0) : 0) + (r.put ? Number(r.put.mark || 0) : 0));
      const strikeTt = `Strike $${Number(r.strike).toLocaleString()} (${r.distance_pct >= 0 ? "+" : ""}${r.distance_pct}% vs spot) · Comb Mark: $${combM.toFixed(1)}${rowTags.length ? " · Tags: " + rowTags.join(", ") : ""}`;
      htmlParts.push(`
        <tr class="${r.is_atm ? "oc-atm-row" : ""}">
          ${cCols.map((c) => fmtCell(r.call, c.k, "call", r.strike)).join("")}
          <td class="oc-strike-cell" data-oc-strike="${r.strike}" data-oc-side="call" title="${_paEsc(strikeTt)}">${Number(r.strike).toLocaleString()}${tagsHtml}</td>
          ${pCols.map((c) => fmtCell(r.put, c.k, "put", r.strike)).join("")}
        </tr>`);
    }
    body.innerHTML = htmlParts.join("");

    // Preserve user scroll position on 1s ticks; center ATM/Spot only after explicit view/expiry/window change
    if (wrap) {
      if (_ocState.needsCenterScroll) {
        _ocState.needsCenterScroll = false;
        const anchor = body.querySelector(".oc-spot-divider") || body.querySelector(".oc-atm-row");
        if (anchor) {
          const headH = head ? head.offsetHeight : 50;
          wrap.scrollTop = Math.max(0, anchor.offsetTop - headH - (wrap.clientHeight - headH) / 2 + anchor.offsetHeight / 2);
        }
        // Center horizontally on Strike column when table overflows width
        if (wrap.scrollWidth > wrap.clientWidth) {
          wrap.scrollLeft = Math.round((wrap.scrollWidth - wrap.clientWidth) / 2);
        }
      } else {
        wrap.scrollTop = prevTop;
        wrap.scrollLeft = prevLeft;
      }
    }
  }

  function renderOcInspector(data) {
    const content = document.getElementById("ocInspContent");
    const stageBtn = document.getElementById("btnOcStageF4");
    if (!content) return;
    const sel = _ocState.selected;
    if (!sel) {
      content.innerHTML = `<span class="oc-insp-empty">Click any Call, Put, or Strike row to inspect Intrinsic/Extrinsic value, Book Depth, Breakeven, P(ITM), Margin, RT Fee, and stage in F4 FnO.</span>`;
      stageBtn?.classList.add("hidden");
      return;
    }
    const row = (data.strikes || []).find((r) => Math.abs(r.strike - sel.strike) < 1e-6);
    const leg = row ? row[sel.side] : null;
    if (!leg) {
      content.innerHTML = `<span class="oc-insp-empty">No ${sel.side.toUpperCase()} contract listed at strike $${Number(sel.strike).toLocaleString()}.</span>`;
      stageBtn?.classList.add("hidden");
      return;
    }
    content.innerHTML = `
      <div class="oc-insp-grid">
        <span class="oc-insp-sym">${_paEsc(leg.symbol)}</span>
        <span class="oc-insp-kv"><b>TYPE</b>${sel.side.toUpperCase()} ${leg.itm ? "ITM" : "OTM"}</span>
        <span class="oc-insp-kv"><b>INTR / EXTR</b>$${Number(leg.intrinsic).toFixed(1)} / $${Number(leg.extrinsic).toFixed(1)}</span>
        <span class="oc-insp-kv"><b>DEPTH</b>${Number(leg.bid_size || 0).toFixed(0)} × ${Number(leg.ask_size || 0).toFixed(0)}</span>
        <span class="oc-insp-kv"><b>BE</b>$${Number(leg.breakeven).toLocaleString()}</span>
        <span class="oc-insp-kv"><b>P(ITM)</b>${leg.prob_itm_pct != null ? leg.prob_itm_pct + "%" : "--"}</span>
        <span class="oc-insp-kv"><b>1L BUY</b>$${Number(leg.long_debit_usd).toFixed(2)}</span>
        <span class="oc-insp-kv"><b>1L SHORT (10x/50x)</b>$${Number(leg.short_margin_10x_usd).toFixed(2)} / $${Number(leg.short_margin_50x_usd).toFixed(2)}</span>
        <span class="oc-insp-kv"><b>EST RT FEE</b>$${Number(leg.est_rt_fee_usd).toFixed(3)}</span>
        <span class="oc-insp-kv"><b>IV (B/M/A)</b>${leg.bid_iv_pct ?? "-"}/${leg.mark_iv_pct ?? "-"}/${leg.ask_iv_pct ?? "-"}%</span>
      </div>`;
    stageBtn?.classList.remove("hidden");
  }

  function stageSelectedInF4() {
    const sel = _ocState.selected;
    const data = _ocState.data;
    if (!sel || !data) return;
    setActiveView("options", true);
    setTimeout(() => {
      const uSel = document.getElementById("optUnderlyingSelect");
      if (uSel) { uSel.value = data.underlying; uSel.dispatchEvent(new Event("change")); }
      const tSel = document.getElementById("optTypeSelect");
      if (tSel) {
        tSel.value = sel.side === "call" ? "long_call" : "long_put";
        tSel.dispatchEvent(new Event("change"));
      }
      const bVal = (data.selected_expiry || {}).bucket;
      if (bVal) {
        const bBtn = document.querySelector(`[data-expiry-bucket="${bVal}"]`);
        bBtn?.click();
      }
    }, 80);
  }

  function _ocPrepCanvas(id) {
    const c = document.getElementById(id);
    if (!c) return null;
    const rect = c.getBoundingClientRect();
    const w = Math.max(180, Math.floor(rect.width || 300));
    const h = Math.max(90, Math.floor(rect.height || 120));
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    c.width = w * dpr;
    c.height = h * dpr;
    const ctx = c.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    return { ctx, w, h };
  }

  function drawOcAllCharts(data) {
    drawOcOiChart(data);
    drawOcSmileChart(data);
    drawOcTermChart(data);
  }

  function _ocOiHoverHtml(p, data) {
    const s = data?.summary || {};
    const spot = Number(s.spot_price || 0);
    const k = Number(p.strike || 0);
    const dist = spot > 0 ? ((k - spot) / spot * 100) : 0;
    const row = (data?.strikes || []).find((r) => Math.abs(r.strike - k) < 1e-6);
    const cOi = Number(p.call_oi || 0);
    const pOi = Number(p.put_oi || 0);
    const cUsd = row?.call?.oi_usd != null ? _ocFmtCompact(row.call.oi_usd) : _ocFmtCompact(cOi * spot);
    const pUsd = row?.put?.oi_usd != null ? _ocFmtCompact(row.put.oi_usd) : _ocFmtCompact(pOi * spot);
    const cChg = Number(p.call_oi_chg_6h || 0);
    const pChg = Number(p.put_oi_chg_6h || 0);
    const pcr = cOi > 1e-9 ? (pOi / cOi).toFixed(2) : "--";
    const tags = [...(row?.tags || [])];
    if (row?.is_atm) tags.unshift("ATM");
    const bias = pOi > cOi * 1.2 ? "Put Support" : cOi > pOi * 1.2 ? "Call Supply" : "Balanced";
    const bCls = pOi > cOi * 1.2 ? "green" : cOi > pOi * 1.2 ? "red" : "amber";
    return `
      <div class="oc-ht-title"><span>STRIKE $${k.toLocaleString()}</span><span class="oc-ht-tag">${tags.length ? tags.join(" · ") : `${dist >= 0 ? "+" : ""}${dist.toFixed(1)}%`}</span></div>
      <div class="oc-ht-row"><span class="oc-ht-lbl">vs Spot</span><span class="oc-ht-val">${dist >= 0 ? "+" : ""}${dist.toFixed(2)}%</span></div>
      <div class="oc-ht-row"><span class="oc-ht-lbl">Call OI (CE)</span><span class="oc-ht-val red">${cOi.toFixed(2)} BTC (${cUsd})</span></div>
      <div class="oc-ht-row"><span class="oc-ht-lbl">Put OI (PE)</span><span class="oc-ht-val green">${pOi.toFixed(2)} BTC (${pUsd})</span></div>
      <div class="oc-ht-row"><span class="oc-ht-lbl">ΔOI 6h CE / PE</span><span class="oc-ht-val">${cChg >= 0 ? "+" : ""}${_ocFmtCompact(cChg).replace("$", "")} / ${pChg >= 0 ? "+" : ""}${_ocFmtCompact(pChg).replace("$", "")}</span></div>
      <div class="oc-ht-row"><span class="oc-ht-lbl">Strike PCR</span><span class="oc-ht-val ${bCls}">${pcr} · ${bias}</span></div>`;
  }

  function _ocSmileHoverHtml(p, data) {
    const s = data?.summary || {};
    const spot = Number(s.spot_price || 0);
    const atmIv = s.atm_iv_pct != null ? Number(s.atm_iv_pct) : null;
    const k = Number(p.strike || 0);
    const dist = spot > 0 ? ((k - spot) / spot * 100) : 0;
    const cIv = p.call_iv_pct != null ? Number(p.call_iv_pct) : null;
    const pIv = p.put_iv_pct != null ? Number(p.put_iv_pct) : null;
    const skew = cIv != null && pIv != null ? pIv - cIv : null;
    const avgIv = cIv != null && pIv != null ? 0.5 * (cIv + pIv) : (cIv ?? pIv);
    const vsAtm = avgIv != null && atmIv != null ? avgIv - atmIv : null;
    return `
      <div class="oc-ht-title"><span>STRIKE $${k.toLocaleString()}</span><span class="oc-ht-tag">${dist >= 0 ? "+" : ""}${dist.toFixed(2)}%</span></div>
      <div class="oc-ht-row"><span class="oc-ht-lbl">Call IV%</span><span class="oc-ht-val cyan">${cIv != null ? cIv.toFixed(2) + "%" : "--"}${p.call_delta != null ? ` (Δ ${Number(p.call_delta).toFixed(2)})` : ""}</span></div>
      <div class="oc-ht-row"><span class="oc-ht-lbl">Put IV%</span><span class="oc-ht-val amber">${pIv != null ? pIv.toFixed(2) + "%" : "--"}${p.put_delta != null ? ` (Δ ${Number(p.put_delta).toFixed(2)})` : ""}</span></div>
      <div class="oc-ht-row"><span class="oc-ht-lbl">Put − Call Skew</span><span class="oc-ht-val ${skew > 1.5 ? "red" : skew < -1.5 ? "green" : ""}">${skew != null ? (skew >= 0 ? "+" : "") + skew.toFixed(2) + "%" : "--"}</span></div>
      <div class="oc-ht-row"><span class="oc-ht-lbl">vs ATM IV</span><span class="oc-ht-val">${vsAtm != null ? (vsAtm >= 0 ? "+" : "") + vsAtm.toFixed(2) + "%" : "--"}</span></div>`;
  }

  function _ocTermHoverHtml(p, _data, meta) {
    const frontIv = meta?.pts?.[0]?.atm_iv_pct != null ? Number(meta.pts[0].atm_iv_pct) : null;
    const iv = Number(p.atm_iv_pct || 0);
    const vsFront = frontIv != null ? iv - frontIv : null;
    const dteTxt = p.dte_hours < 48 ? `${Number(p.dte_hours).toFixed(1)}h` : `${(Number(p.dte_hours) / 24).toFixed(1)}d`;
    return `
      <div class="oc-ht-title"><span>${_paEsc((p.bucket || "EXP").toUpperCase())} · ${_paEsc(p.short_label || "")}</span><span class="oc-ht-tag">${dteTxt}</span></div>
      <div class="oc-ht-row"><span class="oc-ht-lbl">ATM IV%</span><span class="oc-ht-val cyan">${iv.toFixed(2)}%${vsFront != null ? ` (${vsFront >= 0 ? "+" : ""}${vsFront.toFixed(2)}%)` : ""}</span></div>
      <div class="oc-ht-row"><span class="oc-ht-lbl">ATM Strike</span><span class="oc-ht-val">$${Number(p.atm_strike || 0).toLocaleString()}</span></div>
      <div class="oc-ht-row"><span class="oc-ht-lbl">1σ Straddle Move</span><span class="oc-ht-val amber">${p.straddle_pct != null ? "±" + Number(p.straddle_pct).toFixed(2) + "%" : "--"}</span></div>
      <div class="oc-ht-row"><span class="oc-ht-lbl">Total OI</span><span class="oc-ht-val">${_ocFmtCompact(p.total_oi_usd || 0)}</span></div>
      <div class="oc-ht-row"><span class="oc-ht-lbl">PCR (OI)</span><span class="oc-ht-val">${p.pcr_oi != null ? Number(p.pcr_oi).toFixed(2) : "--"}</span></div>`;
  }

  function drawOcOiChart(data) {
    const pc = _ocPrepCanvas("ocChartOi");
    if (!pc) return;
    const { ctx, w, h } = pc;
    const pts = ((data.charts || {}).oi_profile) || [];
    if (!pts.length) { _ocState.chartMeta.oi = null; return; }
    const padL = 32, padR = 8, padT = 12, padB = 18;
    const pw = w - padL - padR, ph = h - padT - padB;
    const maxOi = Math.max(1e-6, ...pts.map((p) => Math.max(p.call_oi, p.put_oi)));
    const slotW = pw / pts.length;
    const barW = Math.max(2, slotW * 0.36);
    _ocState.chartMeta.oi = { pts, padL, padR, padT, pw, ph, slotW };

    ctx.strokeStyle = "rgba(148,163,184,0.16)";
    ctx.beginPath();
    ctx.moveTo(padL, padT + ph);
    ctx.lineTo(padL + pw, padT + ph);
    ctx.stroke();

    const hov = _ocState.chartHover.oi;
    const mp = (data.summary || {}).max_pain_strike;
    let peakCIdx = 0, peakPIdx = 0;
    pts.forEach((p, i) => {
      if (p.call_oi > pts[peakCIdx].call_oi) peakCIdx = i;
      if (p.put_oi > pts[peakPIdx].put_oi) peakPIdx = i;
    });

    pts.forEach((p, i) => {
      const x0 = padL + i * slotW;
      const isHov = hov && hov.idx === i;
      if (isHov) {
        ctx.fillStyle = "rgba(56,189,248,0.12)";
        ctx.fillRect(x0, padT, slotW, ph);
      }
      const ch = (p.call_oi / maxOi) * ph;
      const phh = (p.put_oi / maxOi) * ph;
      ctx.fillStyle = isHov ? "rgba(248,113,113,1)" : "rgba(239,68,68,0.85)";
      ctx.fillRect(x0 + slotW * 0.1, padT + ph - ch, barW, ch);
      ctx.fillStyle = isHov ? "rgba(74,222,128,1)" : "rgba(34,197,94,0.85)";
      ctx.fillRect(x0 + slotW * 0.1 + barW + 1, padT + ph - phh, barW, phh);
      if (mp && Math.abs(p.strike - mp) < 1e-6) {
        ctx.strokeStyle = "#f59e0b";
        ctx.setLineDash([2, 2]);
        ctx.beginPath();
        ctx.moveTo(x0 + slotW / 2, padT);
        ctx.lineTo(x0 + slotW / 2, padT + ph);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = "#fbbf24";
        ctx.font = "bold 8px IBM Plex Mono, monospace";
        ctx.textAlign = "center";
        ctx.fillText("MP", x0 + slotW / 2, padT - 2);
      }
    });

    // Always-visible peak CE / PE figures
    ctx.font = "bold 8.5px IBM Plex Mono, monospace";
    ctx.textAlign = "center";
    if (pts[peakCIdx].call_oi > 0) {
      const cx = padL + peakCIdx * slotW + slotW * 0.1 + barW / 2;
      const cy = Math.max(8, padT + ph - (pts[peakCIdx].call_oi / maxOi) * ph - 2);
      ctx.fillStyle = "#fca5a5";
      ctx.fillText(pts[peakCIdx].call_oi.toFixed(1), cx, cy);
    }
    if (pts[peakPIdx].put_oi > 0) {
      const px = padL + peakPIdx * slotW + slotW * 0.1 + barW + 1 + barW / 2;
      const py = Math.max(8, padT + ph - (pts[peakPIdx].put_oi / maxOi) * ph - 2);
      ctx.fillStyle = "#86efac";
      ctx.fillText(pts[peakPIdx].put_oi.toFixed(1), px, py);
    }

    ctx.fillStyle = "#64748b";
    ctx.font = "10px IBM Plex Mono, monospace";
    ctx.textAlign = "right";
    ctx.fillText(maxOi.toFixed(1), padL - 3, padT + 9);
    ctx.fillText("0", padL - 3, padT + ph);
    ctx.textAlign = "center";
    const step = Math.max(1, Math.floor(pts.length / 4));
    for (let i = 0; i < pts.length; i += step) {
      ctx.fillText(Math.round(pts[i].strike / 1000) + "k", padL + (i + 0.5) * slotW, h - 4);
    }

    if (hov && hov.idx >= 0 && hov.idx < pts.length) {
      showOcHoverTip(_ocOiHoverHtml(pts[hov.idx], data), hov.clientX, hov.clientY);
    }
  }

  function drawOcSmileChart(data) {
    const pc = _ocPrepCanvas("ocChartSmile");
    if (!pc) return;
    const { ctx, w, h } = pc;
    const pts = ((data.charts || {}).vol_smile) || [];
    if (!pts.length) { _ocState.chartMeta.smile = null; return; }
    const vals = [];
    pts.forEach((p) => { if (p.call_iv_pct != null) vals.push(p.call_iv_pct); if (p.put_iv_pct != null) vals.push(p.put_iv_pct); });
    if (!vals.length) { _ocState.chartMeta.smile = null; return; }
    const minV = Math.max(0, Math.min(...vals) - 3);
    const maxV = Math.max(minV + 5, Math.max(...vals) + 4);
    const padL = 32, padR = 8, padT = 12, padB = 18;
    const pw = w - padL - padR, ph = h - padT - padB;
    const xAt = (i) => padL + (pts.length <= 1 ? pw / 2 : (i / (pts.length - 1)) * pw);
    const yAt = (v) => padT + ph - ((v - minV) / (maxV - minV)) * ph;
    _ocState.chartMeta.smile = { pts, padL, padR, padT, pw, ph, xAt, yAt };

    // Dashed ATM reference line + ATM IV figure
    const atmK = (data.summary || {}).atm_strike;
    const atmIv = (data.summary || {}).atm_iv_pct;
    if (atmK) {
      let atmIdx = 0;
      pts.forEach((p, i) => { if (Math.abs(p.strike - atmK) < Math.abs(pts[atmIdx].strike - atmK)) atmIdx = i; });
      const ax = xAt(atmIdx);
      ctx.strokeStyle = "rgba(148,163,184,0.35)";
      ctx.setLineDash([2, 2]);
      ctx.beginPath();
      ctx.moveTo(ax, padT);
      ctx.lineTo(ax, padT + ph);
      ctx.stroke();
      ctx.setLineDash([]);
      if (atmIv != null) {
        ctx.fillStyle = "#cbd5e1";
        ctx.font = "bold 8.5px IBM Plex Mono, monospace";
        ctx.textAlign = "center";
        ctx.fillText(`ATM ${Number(atmIv).toFixed(1)}%`, Math.max(padL + 24, Math.min(w - 28, ax)), padT - 2);
      }
    }

    const plotSeries = (key, color) => {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      let started = false;
      pts.forEach((p, i) => {
        const v = p[key];
        if (v == null) return;
        const x = xAt(i), y = yAt(v);
        if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
      });
      ctx.stroke();
    };
    plotSeries("call_iv_pct", "#38bdf8");
    plotSeries("put_iv_pct", "#f59e0b");

    const hov = _ocState.chartHover.smile;
    if (hov && hov.idx >= 0 && hov.idx < pts.length) {
      const p = pts[hov.idx];
      const hx = xAt(hov.idx);
      ctx.strokeStyle = "rgba(56,189,248,0.6)";
      ctx.setLineDash([3, 2]);
      ctx.beginPath();
      ctx.moveTo(hx, padT);
      ctx.lineTo(hx, padT + ph);
      ctx.stroke();
      ctx.setLineDash([]);
      if (p.call_iv_pct != null) {
        ctx.fillStyle = "#38bdf8";
        ctx.beginPath();
        ctx.arc(hx, yAt(p.call_iv_pct), 3.5, 0, Math.PI * 2);
        ctx.fill();
      }
      if (p.put_iv_pct != null) {
        ctx.fillStyle = "#f59e0b";
        ctx.beginPath();
        ctx.arc(hx, yAt(p.put_iv_pct), 3.5, 0, Math.PI * 2);
        ctx.fill();
      }
      showOcHoverTip(_ocSmileHoverHtml(p, data), hov.clientX, hov.clientY);
    }

    ctx.fillStyle = "#64748b";
    ctx.font = "10px IBM Plex Mono, monospace";
    ctx.textAlign = "right";
    ctx.fillText(maxV.toFixed(0) + "%", padL - 3, padT + 9);
    ctx.fillText(minV.toFixed(0) + "%", padL - 3, padT + ph);
    ctx.textAlign = "center";
    const step = Math.max(1, Math.floor(pts.length / 4));
    for (let i = 0; i < pts.length; i += step) {
      ctx.fillText(Math.round(pts[i].strike / 1000) + "k", xAt(i), h - 4);
    }
  }

  function drawOcTermChart(data) {
    const pc = _ocPrepCanvas("ocChartTerm");
    if (!pc) return;
    const { ctx, w, h } = pc;
    const pts = (((data.charts || {}).term_structure) || []).filter((p) => p.atm_iv_pct != null);
    if (!pts.length) { _ocState.chartMeta.term = null; return; }
    const vals = pts.map((p) => p.atm_iv_pct);
    const minV = Math.max(0, Math.min(...vals) - 4);
    const maxV = Math.max(minV + 5, Math.max(...vals) + 6);
    const padL = 32, padR = 12, padT = 13, padB = 18;
    const pw = w - padL - padR, ph = h - padT - padB;
    const xAt = (i) => padL + (pts.length <= 1 ? pw / 2 : (i / (pts.length - 1)) * pw);
    const yAt = (v) => padT + ph - ((v - minV) / (maxV - minV)) * ph;
    _ocState.chartMeta.term = { pts, padL, padR, padT, pw, ph, xAt, yAt };

    const hov = _ocState.chartHover.term;
    if (hov && hov.idx >= 0 && hov.idx < pts.length) {
      const hx = xAt(hov.idx);
      ctx.strokeStyle = "rgba(56,189,248,0.55)";
      ctx.setLineDash([3, 2]);
      ctx.beginPath();
      ctx.moveTo(hx, padT);
      ctx.lineTo(hx, padT + ph);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 2;
    ctx.beginPath();
    pts.forEach((p, i) => {
      const x = xAt(i), y = yAt(p.atm_iv_pct);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    const lblStep = Math.max(1, Math.ceil(pts.length / 5));
    pts.forEach((p, i) => {
      const x = xAt(i), y = yAt(p.atm_iv_pct);
      const isHov = hov && hov.idx === i;
      ctx.fillStyle = isHov ? "#38bdf8" : "#0b111b";
      ctx.beginPath();
      ctx.arc(x, y, isHov ? 4.5 : 3, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = isHov ? "#f8fafc" : "#38bdf8";
      ctx.lineWidth = 1.5;
      ctx.stroke();
      if (isHov || i % lblStep === 0 || i === pts.length - 1) {
        ctx.fillStyle = isHov ? "#f8fafc" : "#bae6fd";
        ctx.font = isHov ? "bold 9px IBM Plex Mono, monospace" : "8.5px IBM Plex Mono, monospace";
        ctx.textAlign = i === 0 ? "left" : (i === pts.length - 1 ? "right" : "center");
        ctx.fillText(`${Number(p.atm_iv_pct).toFixed(0)}%`, x, Math.max(9, y - 6));
      }
    });

    ctx.fillStyle = "#64748b";
    ctx.font = "10px IBM Plex Mono, monospace";
    ctx.textAlign = "right";
    ctx.fillText(maxV.toFixed(0) + "%", padL - 3, padT + 9);
    ctx.fillText(minV.toFixed(0) + "%", padL - 3, padT + ph);
    ctx.textAlign = "center";
    const step = Math.max(1, Math.ceil(pts.length / 5));
    for (let i = 0; i < pts.length; i += step) {
      const lbl = pts[i].dte_hours < 48 ? `${Math.round(pts[i].dte_hours)}h` : `${Math.round(pts[i].dte_hours / 24)}d`;
      ctx.fillText(lbl, xAt(i), h - 4);
    }

    if (hov && hov.idx >= 0 && hov.idx < pts.length) {
      showOcHoverTip(_ocTermHoverHtml(pts[hov.idx], data, _ocState.chartMeta.term), hov.clientX, hov.clientY);
    }
  }
})();
