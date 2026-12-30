/**
 * High-DPI Bloomberg-Style Candlestick, SFC 3 Base / N-Bar Breakout, and Interactive Position/Order Chart.
 * Features:
 *  - Crisp OHLC candlesticks + volume histogram
 *  - SFC 3 Base & Flexible N-Bar Breakout range boxes + Entry/SL/T1/T2 rails
 *  - Active Positions plotted on chart (Entry, Est. Liq, draggable Target TP & Stop Loss SL)
 *  - Open Orders plotted on chart (draggable Limit Entry, Target TP & Stop Loss SL)
 *  - Smooth vertical drag-to-edit Target (TP) & Stop Loss (SL) directly on the chart with live PnL preview
 */
(function () {
  const DPR = () => Math.min(window.devicePixelRatio || 1, 2);

  class TerminalChart {
    constructor(canvas, onHoverCandle, onLineDragged, onYAutoChange, onViewportChange, onLineCloseClick) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.onHoverCandle = onHoverCandle || (() => {});
      this.onLineDragged = onLineDragged || (() => {});
      this.onYAutoChange = onYAutoChange || (() => {});
      this.onViewportChange = onViewportChange || (() => {});
      this.onLineCloseClick = onLineCloseClick || (() => {});

      this.candles = [];
      this.patterns = [];
      this.selectedPattern = null;
      this.overlayMode = "selected"; // "selected" | "active" | "all"
      this.resolution = "15m";

      // Active Positions & Open Orders for the current symbol
      this.positions = [];
      this.openOrders = [];
      this.showTradeOverlays = true;

      // Viewport in bar indices (X) + vertical price scale (Y)
      this.viewStart = 0;
      this.viewCount = 140;
      this.rightPadBars = 20;
      this.yAuto = true;
      this.yScale = 1.0;   // <1 expands candles vertically, >1 compresses vertically
      this.yOffset = 0.0;  // vertical price shift for alignment

      // Plot bounds saved per frame for hit-testing & price-to-y inversion
      this._plot = { padL: 8, padR: 84, padT: 14, padB: 24, plotW: 500, plotH: 250, pMin: 0, pMax: 1, baseSpan: 1 };
      this._interactiveLines = []; // { kind, id, item, y, price, label, color }
      this._closeButtons = [];     // { kind, id, item, x, y, w, h, color }
      this._hoveredLine = null;
      this._hoveredClose = null;
      this._hoverPriceAxis = false;
      this._hoverTimeAxis = false;
      this._lineDrag = { active: false, line: null, newPrice: null };
      this._yAxisDrag = { active: false, startY: 0, startScale: 1.0 };
      this._xAxisDrag = { active: false, startX: 0, startViewStart: 0 };

      // Interactive Trendline Drawings (persisted per symbol by host controller)
      this.trendlines = []; // { id, t1, p1, t2, p2, color, width }
      this.selectedTrendlineId = null;
      this.hoveredTrendline = null; // { id, part: "p1" | "p2" | "line" }
      this.drawMode = null; // null | "trendline" | "long_pos" | "short_pos"
      this.drawStyle = { color: "#f5a623", width: 2 };
      this._draftLine = null; // { t1, p1, t2, p2, startPxX, startPxY, dragged }
      this._tlDrag = { active: false, id: null, part: null, startX: 0, startY: 0, orig: null };

      // Interactive Long/Short Position Risk-Reward Drawings (persisted per symbol)
      this.positionDrawings = []; // { id, side: "long"|"short", t1, t2, entry, target, stop }
      this.selectedPositionId = null;
      this.hoveredPosition = null; // { id, part: "target"|"stop"|"entry"|"left"|"right"|"body" }
      this._posDrag = { active: false, id: null, part: null, startX: 0, startY: 0, orig: null };

      this._onDrawingsChange = () => {};
      this._onPositionDrawingsChange = () => {};
      this._onDrawingSelect = () => {};
      this._onDrawModeChange = () => {};

      // Moving Average Indicators (multiple simultaneous variations)
      this.movingAverages = []; // { id, type, length, source, color, width, visible }
      this._maCache = [];       // { ma, values }
      this._maCacheDirty = true;

      // Supertrend Indicators (multiple simultaneous instances)
      this.supertrends = [];    // { id, atrPeriod, multiplier, source, upColor, downColor, width, showFill, showSignals, visible }
      this._stCache = [];       // { st, result: { values, dirs, flips, src } }
      this._stCacheDirty = true;

      // VWAP Indicators (multiple simultaneous anchored VWAPs + optional ±σ bands)
      this.vwaps = [];          // { id, anchor, source, color, width, showBands, bandMult, visible }
      this._vwapCache = [];     // { vwap, result: { values, upper, lower, breaks } }
      this._vwapCacheDirty = true;

      // Volume Profile Indicators (VRVP / BTC 5:30 PM IST / Daily UTC / Full-Range)
      this.volumeProfiles = []; // { id, scope, rows, valueAreaPct, widthPct, side, upColor, downColor, pocColor, vaColor, showPoc, showVa, visible }
      this._vpCache = new Map();

      // Active setup model for chart-level pattern isolation (sfc3 | breakout | supertrend)
      this.activeModel = null;
      // Optional server-computed strategy series for pixel-exact Supertrend+EMA200 overlay
      this.strategySeries = null;

      this.mouse = { x: -1, y: -1, inside: false };
      this.drag = { active: false, startX: 0, startY: 0, startViewStart: 0, startYOffset: 0 };

      this._bindEvents();
      this._resizeRaf = null;
      this._resizeObserver = new ResizeObserver(() => {
        if (this._resizeRaf) cancelAnimationFrame(this._resizeRaf);
        this._resizeRaf = requestAnimationFrame(() => {
          this._resizeRaf = null;
          this.resize();
        });
      });
      this._resizeObserver.observe(canvas.parentElement);
      this.resize();

      // Tick every 1s to update live candle-close countdown smoothly
      this._countdownTimer = setInterval(() => {
        if (this.candles.length && this.canvas.offsetParent !== null && !this._lineDrag.active && !this.drag.active) {
          this.render();
        }
      }, 1000);
    }

    setResolution(res) {
      if (res) this.resolution = String(res);
    }

    resize() {
      const parent = this.canvas.parentElement;
      if (!parent) return;
      const w = Math.max(200, parent.clientWidth);
      const h = Math.max(160, parent.clientHeight);
      const dpr = DPR();
      this.canvas.width = Math.floor(w * dpr);
      this.canvas.height = Math.floor(h * dpr);
      this.canvas.style.width = `${w}px`;
      this.canvas.style.height = `${h}px`;
      this.width = w;
      this.height = h;
      this.render();
    }

    setData(candles, patterns, selectedPattern, preserveView = false) {
      const prevLen = this.candles.length;
      this.candles = candles || [];
      this.patterns = patterns || [];
      this.selectedPattern = selectedPattern || null;
      this._maCacheDirty = true;
      this._stCacheDirty = true;
      this._vwapCacheDirty = true;
      this._vpCache.clear();
      this._stratCacheDirty = true;
      if (!preserveView || prevLen === 0) {
        this.fitToRecent();
      } else {
        this.render();
      }
    }

    setTradeOverlays(positions, openOrders) {
      this.positions = positions || [];
      this.openOrders = openOrders || [];
      this.render();
    }

    setShowTradeOverlays(flag) {
      this.showTradeOverlays = !!flag;
      this.render();
    }

    setActiveModel(model) {
      this.activeModel = model || null;
      this.strategySeries = null;
      if (
        this.activeModel &&
        this.selectedPattern &&
        this.selectedPattern.model &&
        this.selectedPattern.model !== this.activeModel
      ) {
        this.selectedPattern = null;
      }
      this.render();
    }

    setStrategySeries(series) {
      this.strategySeries = Array.isArray(series) && series.length ? series : null;
      this.render();
    }

    setMovingAverages(list) {
      const validTypes = new Set(["SMA", "EMA", "WMA", "HMA", "RMA", "DEMA", "TEMA", "VWMA"]);
      const validSources = new Set(["close", "open", "high", "low", "hl2", "hlc3", "ohlc4"]);
      const clean = [];
      if (Array.isArray(list)) {
        for (const item of list) {
          if (!item) continue;
          const type = String(item.type || "EMA").trim().toUpperCase();
          if (!validTypes.has(type)) continue;
          const length = Math.max(1, Math.min(500, Math.round(Number(item.length) || 20)));
          const source = validSources.has(String(item.source || "close").toLowerCase())
            ? String(item.source || "close").toLowerCase()
            : "close";
          const color =
            typeof item.color === "string" && /^#[0-9a-fA-F]{6}$/.test(item.color.trim())
              ? item.color.trim().toLowerCase()
              : "#38bdf8";
          const width = Math.max(1, Math.min(6, Number(item.width) || 1.5));
          clean.push({
            id: String(item.id || `ma_${type}_${length}_${source}`),
            type,
            length,
            source,
            color,
            width,
            visible: item.visible !== false,
          });
        }
      }
      this.movingAverages = clean;
      this._maCacheDirty = true;
      this.render();
    }

    _ensureMaCache() {
      if (!this._maCacheDirty) return;
      this._maCacheDirty = false;
      this._maCache = [];
      if (!this.candles.length || !this.movingAverages.length) return;
      for (const ma of this.movingAverages) {
        if (!ma.visible) continue;
        this._maCache.push({
          ma,
          values: computeMovingAverage(this.candles, ma),
        });
      }
    }

    _drawMovingAverages(ctx, iStart, iEnd, xForBar, yForPrice) {
      if (!this.movingAverages.length || !this.candles.length) return;
      this._ensureMaCache();
      if (!this._maCache.length) return;
      const n = this.candles.length;
      const sIdx = Math.max(0, iStart - 1);
      const eIdx = Math.min(n - 1, iEnd + 1);
      ctx.save();
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      for (const entry of this._maCache) {
        const { ma, values } = entry;
        ctx.beginPath();
        ctx.strokeStyle = ma.color;
        ctx.lineWidth = ma.width;
        let started = false;
        for (let i = sIdx; i <= eIdx; i++) {
          const v = values[i];
          if (v === null || v === undefined || !isFinite(v)) {
            started = false;
            continue;
          }
          const x = xForBar(i);
          const y = yForPrice(v);
          if (!started) {
            ctx.moveTo(x, y);
            started = true;
          } else {
            ctx.lineTo(x, y);
          }
        }
        ctx.stroke();
      }
      ctx.restore();
    }

    _drawMaLegend(ctx, barIdx, x, y, maxW) {
      this._ensureMaCache();
      this._ensureStCache();
      this._ensureVwapCache();
      if ((!this._maCache.length && !this._stCache.length && !this._vwapCache.length && !this.volumeProfiles.some((v) => v.visible !== false)) || barIdx < 0 || barIdx >= this.candles.length) return;
      ctx.save();
      ctx.font = "600 9.5px 'IBM Plex Mono', monospace";
      ctx.textBaseline = "middle";
      ctx.textAlign = "left";
      let cx = x;
      let cy = y;
      const rowH = 16;
      const gap = 5;
      for (const entry of this._maCache) {
        const { ma, values } = entry;
        const v = values[barIdx];
        const srcTag = ma.source !== "close" ? ` ${ma.source.toUpperCase()}` : "";
        const lbl = `${ma.type} ${ma.length}${srcTag}`;
        const valTxt = v !== null && v !== undefined && isFinite(v) ? formatPrice(v) : "--";
        const fullTxt = `${lbl} ${valTxt}`;
        const pillW = Math.ceil(ctx.measureText(fullTxt).width) + 18;
        if (cx + pillW > x + maxW && cx > x) {
          cx = x;
          cy += rowH + 3;
        }
        ctx.fillStyle = "rgba(9, 13, 20, 0.78)";
        ctx.strokeStyle = "rgba(148, 163, 184, 0.22)";
        ctx.lineWidth = 1;
        drawRoundedRectPath(ctx, cx, cy, pillW, rowH, 3);
        ctx.fill();
        ctx.stroke();

        ctx.fillStyle = ma.color;
        ctx.beginPath();
        ctx.arc(cx + 6.5, cy + rowH / 2, 2.5, 0, Math.PI * 2);
        ctx.fill();

        ctx.fillStyle = ma.color;
        ctx.fillText(lbl, cx + 12, cy + rowH / 2 + 0.5);
        const lblW = ctx.measureText(lbl + " ").width;
        ctx.fillStyle = "#e2e8f0";
        ctx.fillText(valTxt, cx + 12 + lblW, cy + rowH / 2 + 0.5);
        cx += pillW + gap;
      }
      for (const entry of this._stCache) {
        const { st, result } = entry;
        const v = result.values[barIdx];
        const dir = result.dirs[barIdx];
        const col = dir === -1 ? st.downColor : st.upColor;
        const lbl = `ST(${st.atrPeriod},${st.multiplier})`;
        const valTxt = v !== null && v !== undefined && isFinite(v) ? `${formatPrice(v)} ${dir === 1 ? "▲" : "▼"}` : "--";
        const fullTxt = `${lbl} ${valTxt}`;
        const pillW = Math.ceil(ctx.measureText(fullTxt).width) + 18;
        if (cx + pillW > x + maxW && cx > x) {
          cx = x;
          cy += rowH + 3;
        }
        ctx.fillStyle = "rgba(9, 13, 20, 0.78)";
        ctx.strokeStyle = hexToRgba(col, 0.42);
        ctx.lineWidth = 1;
        drawRoundedRectPath(ctx, cx, cy, pillW, rowH, 3);
        ctx.fill();
        ctx.stroke();

        ctx.fillStyle = col;
        ctx.beginPath();
        ctx.arc(cx + 6.5, cy + rowH / 2, 2.5, 0, Math.PI * 2);
        ctx.fill();

        ctx.fillStyle = col;
        ctx.fillText(lbl, cx + 12, cy + rowH / 2 + 0.5);
        const lblW = ctx.measureText(lbl + " ").width;
        ctx.fillStyle = "#e2e8f0";
        ctx.fillText(valTxt, cx + 12 + lblW, cy + rowH / 2 + 0.5);
        cx += pillW + gap;
      }
      const vwapTagMap = { session_utc: "D", session_ist: "IST", week: "W", visible: "ALL" };
      for (const entry of this._vwapCache) {
        const { vwap, result } = entry;
        const v = result.values[barIdx];
        const tag = vwapTagMap[vwap.anchor] || "D";
        const lbl = `VWAP(${tag})`;
        const valTxt = v !== null && v !== undefined && isFinite(v) ? formatPrice(v) : "--";
        const fullTxt = `${lbl} ${valTxt}`;
        const pillW = Math.ceil(ctx.measureText(fullTxt).width) + 18;
        if (cx + pillW > x + maxW && cx > x) {
          cx = x;
          cy += rowH + 3;
        }
        ctx.fillStyle = "rgba(9, 13, 20, 0.78)";
        ctx.strokeStyle = hexToRgba(vwap.color, 0.42);
        ctx.lineWidth = 1;
        drawRoundedRectPath(ctx, cx, cy, pillW, rowH, 3);
        ctx.fill();
        ctx.stroke();

        ctx.fillStyle = vwap.color;
        ctx.beginPath();
        ctx.arc(cx + 6.5, cy + rowH / 2, 2.5, 0, Math.PI * 2);
        ctx.fill();

        ctx.fillStyle = vwap.color;
        ctx.fillText(lbl, cx + 12, cy + rowH / 2 + 0.5);
        const lblW = ctx.measureText(lbl + " ").width;
        ctx.fillStyle = "#e2e8f0";
        ctx.fillText(valTxt, cx + 12 + lblW, cy + rowH / 2 + 0.5);
        cx += pillW + gap;
      }
      const vpTagMap = { visible: "VRVP", session_ist: "IST", session_utc: "D", all: "ALL" };
      for (const vp of this.volumeProfiles) {
        if (vp.visible === false) continue;
        const res = this._lastVpResults ? this._lastVpResults.get(vp.id) : null;
        if (!res) continue;
        const lbl = `VP(${vpTagMap[vp.scope] || "VRVP"})`;
        const valTxt = `POC ${formatPrice(res.pocPrice)} · VA ${formatPrice(res.valPrice)}–${formatPrice(res.vahPrice)}`;
        const fullTxt = `${lbl} ${valTxt}`;
        const pillW = Math.ceil(ctx.measureText(fullTxt).width) + 18;
        if (cx + pillW > x + maxW && cx > x) {
          cx = x;
          cy += rowH + 3;
        }
        ctx.fillStyle = "rgba(9, 13, 20, 0.78)";
        ctx.strokeStyle = hexToRgba(vp.pocColor, 0.45);
        ctx.lineWidth = 1;
        drawRoundedRectPath(ctx, cx, cy, pillW, rowH, 3);
        ctx.fill();
        ctx.stroke();

        ctx.fillStyle = vp.pocColor;
        ctx.beginPath();
        ctx.arc(cx + 6.5, cy + rowH / 2, 2.5, 0, Math.PI * 2);
        ctx.fill();

        ctx.fillStyle = vp.pocColor;
        ctx.fillText(lbl, cx + 12, cy + rowH / 2 + 0.5);
        const lblW = ctx.measureText(lbl + " ").width;
        ctx.fillStyle = "#e2e8f0";
        ctx.fillText(valTxt, cx + 12 + lblW, cy + rowH / 2 + 0.5);
        cx += pillW + gap;
      }
      ctx.restore();
    }

    setVolumeProfiles(list) {
      const validScopes = new Set(["visible", "session_ist", "session_utc", "all"]);
      const clean = [];
      if (Array.isArray(list)) {
        for (const item of list) {
          if (!item) continue;
          const scope = validScopes.has(String(item.scope || "")) ? String(item.scope) : "visible";
          const rows = Math.max(12, Math.min(120, Math.round(Number(item.rows) || 36)));
          const valueAreaPct = Math.max(50, Math.min(90, Math.round(Number(item.valueAreaPct) || 70)));
          const widthPct = Math.max(10, Math.min(45, Math.round(Number(item.widthPct) || 24)));
          const side = String(item.side || "right") === "left" ? "left" : "right";
          const isHex = (c, fb) => (typeof c === "string" && /^#[0-9a-fA-F]{6}$/.test(c) ? c.toLowerCase() : fb);
          clean.push({
            id: String(item.id || `vp_${scope}_${rows}`),
            scope,
            rows,
            valueAreaPct,
            widthPct,
            side,
            upColor: isHex(item.upColor, "#22c58b"),
            downColor: isHex(item.downColor, "#ef5b67"),
            pocColor: isHex(item.pocColor, "#f59e0b"),
            vaColor: isHex(item.vaColor, "#38bdf8"),
            showPoc: item.showPoc !== false,
            showVa: item.showVa !== false,
            visible: item.visible !== false,
          });
        }
      }
      this.volumeProfiles = clean;
      this._vpCache.clear();
      this.render();
    }

    _getVpResult(vp, iStart, iEnd) {
      if (!this.candles.length) return null;
      const last = this.candles[this.candles.length - 1];
      const key = `${vp.id}|${this.candles.length}|${last.time}|${last.close}|${last.volume}|${vp.scope === "visible" ? `${iStart}:${iEnd}` : "fixed"}|${vp.rows}|${vp.valueAreaPct}`;
      const hit = this._vpCache.get(vp.id);
      if (hit && hit.key === key) return hit.result;
      const res = computeVolumeProfile(this.candles, iStart, iEnd, vp);
      this._vpCache.set(vp.id, { key, result: res });
      return res;
    }

    _drawVolumeProfiles(ctx, iStart, iEnd, padL, plotW, padT, plotH, yForPrice) {
      this._lastVpResults = new Map();
      if (!this.volumeProfiles.length || !this.candles.length) return;
      ctx.save();
      for (const vp of this.volumeProfiles) {
        if (vp.visible === false) continue;
        const res = this._getVpResult(vp, iStart, iEnd);
        if (!res || !res.bins.length || res.maxBinVol <= 0) continue;
        this._lastVpResults.set(vp.id, res);

        const maxBarW = Math.max(24, plotW * (vp.widthPct / 100));
        const isLeft = vp.side === "left";

        // Subtle Value Area shading band
        if (vp.showVa) {
          const yVah = yForPrice(res.vahPrice);
          const yVal = yForPrice(res.valPrice);
          const topVa = Math.min(yVah, yVal);
          const hVa = Math.max(1, Math.abs(yVal - yVah));
          ctx.fillStyle = hexToRgba(vp.vaColor, 0.045);
          ctx.fillRect(padL, topVa, plotW, hVa);
        }

        // Histogram bins (Up / Down polarity)
        for (let idx = 0; idx < res.bins.length; idx++) {
          const b = res.bins[idx];
          if (b.total <= 0) continue;
          const yTop = yForPrice(b.high);
          const yBot = yForPrice(b.low);
          if (Math.max(yTop, yBot) < padT - 20 || Math.min(yTop, yBot) > padT + plotH + 20) continue;
          const bh = Math.max(1.5, Math.abs(yBot - yTop) - 1);
          const yDraw = Math.min(yTop, yBot) + 0.5;
          const barW = (b.total / res.maxBinVol) * maxBarW;
          const upFrac = b.up / b.total;
          const upW = barW * upFrac;
          const dnW = Math.max(0, barW - upW);
          const inVa = idx >= res.vaLo && idx <= res.vaHi;
          const isPoc = idx === res.pocIdx;
          const alpha = isPoc ? 0.62 : inVa ? 0.38 : 0.16;

          if (isLeft) {
            if (upW > 0.3) {
              ctx.fillStyle = hexToRgba(vp.upColor, alpha);
              ctx.fillRect(padL, yDraw, upW, bh);
            }
            if (dnW > 0.3) {
              ctx.fillStyle = hexToRgba(vp.downColor, alpha);
              ctx.fillRect(padL + upW, yDraw, dnW, bh);
            }
            if (isPoc) {
              ctx.strokeStyle = hexToRgba(vp.pocColor, 0.9);
              ctx.lineWidth = 1;
              ctx.strokeRect(padL + 0.5, yDraw, Math.max(1, barW), bh);
            }
          } else {
            const xStart = padL + plotW - barW;
            if (dnW > 0.3) {
              ctx.fillStyle = hexToRgba(vp.downColor, alpha);
              ctx.fillRect(xStart, yDraw, dnW, bh);
            }
            if (upW > 0.3) {
              ctx.fillStyle = hexToRgba(vp.upColor, alpha);
              ctx.fillRect(xStart + dnW, yDraw, upW, bh);
            }
            if (isPoc) {
              ctx.strokeStyle = hexToRgba(vp.pocColor, 0.9);
              ctx.lineWidth = 1;
              ctx.strokeRect(xStart, yDraw, Math.max(1, barW), bh);
            }
          }
        }

        // VAH / VAL dashed lines + crisp labels
        ctx.font = "600 9px 'IBM Plex Mono', monospace";
        if (vp.showVa) {
          const yVah = yForPrice(res.vahPrice);
          const yVal = yForPrice(res.valPrice);
          ctx.setLineDash([4, 4]);
          ctx.strokeStyle = hexToRgba(vp.vaColor, 0.65);
          ctx.lineWidth = 1;
          for (const [yL, tag] of [[yVah, "VAH"], [yVal, "VAL"]]) {
            if (yL >= padT && yL <= padT + plotH) {
              ctx.beginPath();
              ctx.moveTo(padL, yL);
              ctx.lineTo(padL + plotW, yL);
              ctx.stroke();
              const lx = isLeft ? padL + 6 : padL + plotW - 6;
              ctx.textAlign = isLeft ? "left" : "right";
              ctx.textBaseline = tag === "VAH" ? "bottom" : "top";
              ctx.fillStyle = hexToRgba(vp.vaColor, 0.92);
              ctx.fillText(tag, lx, tag === "VAH" ? yL - 2 : yL + 2);
            }
          }
          ctx.setLineDash([]);
        }

        // POC solid highlighted line + price tag
        if (vp.showPoc) {
          const yPoc = yForPrice(res.pocPrice);
          if (yPoc >= padT && yPoc <= padT + plotH) {
            ctx.strokeStyle = hexToRgba(vp.pocColor, 0.9);
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            ctx.moveTo(padL, yPoc);
            ctx.lineTo(padL + plotW, yPoc);
            ctx.stroke();

            const pocTxt = `POC ${formatPrice(res.pocPrice)}`;
            const tw = Math.ceil(ctx.measureText(pocTxt).width) + 8;
            const tx = isLeft ? padL + 6 : padL + plotW - tw - 6;
            const ty = Math.max(padT + 2, Math.min(padT + plotH - 16, yPoc - 7));
            ctx.fillStyle = "rgba(9, 13, 20, 0.88)";
            ctx.strokeStyle = hexToRgba(vp.pocColor, 0.85);
            ctx.lineWidth = 1;
            drawRoundedRectPath(ctx, tx, ty, tw, 14, 3);
            ctx.fill();
            ctx.stroke();
            ctx.fillStyle = vp.pocColor;
            ctx.textAlign = "left";
            ctx.textBaseline = "middle";
            ctx.fillText(pocTxt, tx + 4, ty + 7.5);
          }
        }
      }
      ctx.restore();
    }

    setVwaps(list) {
      const validAnchors = new Set(["session_utc", "session_ist", "week", "visible"]);
      const validSources = new Set(["hlc3", "hl2", "close", "ohlc4"]);
      const clean = [];
      if (Array.isArray(list)) {
        for (const item of list) {
          if (!item) continue;
          const anchor = validAnchors.has(String(item.anchor || "session_utc")) ? String(item.anchor || "session_utc") : "session_utc";
          const source = validSources.has(String(item.source || "hlc3").toLowerCase()) ? String(item.source || "hlc3").toLowerCase() : "hlc3";
          const color =
            typeof item.color === "string" && /^#[0-9a-fA-F]{6}$/.test(item.color.trim())
              ? item.color.trim().toLowerCase()
              : "#a855f7";
          const width = Math.max(1, Math.min(6, Number(item.width) || 2));
          const bandMult = Math.max(0.5, Math.min(5, Math.round((Number(item.bandMult) || 1) * 10) / 10));
          clean.push({
            id: String(item.id || `vwap_${anchor}_${source}`),
            anchor,
            source,
            color,
            width,
            showBands: item.showBands !== false,
            bandMult,
            visible: item.visible !== false,
          });
        }
      }
      this.vwaps = clean;
      this._vwapCacheDirty = true;
      this.render();
    }

    _ensureVwapCache() {
      if (!this._vwapCacheDirty) return;
      this._vwapCacheDirty = false;
      this._vwapCache = [];
      if (!this.candles.length || !this.vwaps.length) return;
      for (const vwap of this.vwaps) {
        if (!vwap.visible) continue;
        this._vwapCache.push({
          vwap,
          result: computeVwap(this.candles, vwap),
        });
      }
    }

    _drawVwapFills(ctx, iStart, iEnd, xForBar, yForPrice) {
      if (!this.vwaps.length || !this.candles.length) return;
      this._ensureVwapCache();
      if (!this._vwapCache.length) return;
      const n = this.candles.length;
      const sIdx = Math.max(0, iStart - 1);
      const eIdx = Math.min(n - 1, iEnd + 1);
      ctx.save();
      for (const entry of this._vwapCache) {
        const { vwap, result } = entry;
        if (!vwap.showBands) continue;
        const { upper, lower, breaks } = result;
        let runStart = -1;

        const flushRun = (endIdx) => {
          if (runStart < 0 || endIdx <= runStart) return;
          ctx.beginPath();
          ctx.fillStyle = hexToRgba(vwap.color, 0.06);
          for (let k = runStart; k <= endIdx; k++) {
            const x = xForBar(k);
            const y = yForPrice(upper[k]);
            if (k === runStart) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
          }
          for (let k = endIdx; k >= runStart; k--) {
            ctx.lineTo(xForBar(k), yForPrice(lower[k]));
          }
          ctx.closePath();
          ctx.fill();
        };

        for (let i = sIdx; i <= eIdx; i++) {
          const u = upper[i];
          const l = lower[i];
          if (u === null || l === null || !isFinite(u) || !isFinite(l)) {
            flushRun(i - 1);
            runStart = -1;
            continue;
          }
          if (breaks[i] && runStart >= 0) {
            flushRun(i - 1);
            runStart = i;
          } else if (runStart < 0) {
            runStart = i;
          }
        }
        flushRun(eIdx);
      }
      ctx.restore();
    }

    _drawVwapLines(ctx, iStart, iEnd, xForBar, yForPrice) {
      if (!this.vwaps.length || !this.candles.length) return;
      this._ensureVwapCache();
      if (!this._vwapCache.length) return;
      const n = this.candles.length;
      const sIdx = Math.max(0, iStart - 1);
      const eIdx = Math.min(n - 1, iEnd + 1);
      const strokeSeries = (arr, breaks, color, width, dash) => {
        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = width;
        if (dash) ctx.setLineDash(dash);
        ctx.beginPath();
        let started = false;
        for (let i = sIdx; i <= eIdx; i++) {
          const v = arr[i];
          if (v === null || v === undefined || !isFinite(v)) {
            started = false;
            continue;
          }
          const x = xForBar(i);
          const y = yForPrice(v);
          if (!started || breaks[i]) {
            ctx.moveTo(x, y);
            started = true;
          } else {
            ctx.lineTo(x, y);
          }
        }
        ctx.stroke();
        ctx.restore();
      };

      ctx.save();
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      for (const entry of this._vwapCache) {
        const { vwap, result } = entry;
        if (vwap.showBands) {
          const bandCol = hexToRgba(vwap.color, 0.52);
          strokeSeries(result.upper, result.breaks, bandCol, 1, [4, 3]);
          strokeSeries(result.lower, result.breaks, bandCol, 1, [4, 3]);
        }
        strokeSeries(result.values, result.breaks, vwap.color, vwap.width, null);
      }
      ctx.restore();
    }

    setSupertrends(list) {
      const validSources = new Set(["hl2", "close", "hlc3", "ohlc4"]);
      const clean = [];
      if (Array.isArray(list)) {
        for (const item of list) {
          if (!item) continue;
          const atrPeriod = Math.max(1, Math.min(200, Math.round(Number(item.atrPeriod) || 10)));
          const multiplier = Math.max(0.1, Math.min(20, Math.round((Number(item.multiplier) || 3) * 100) / 100));
          const source = validSources.has(String(item.source || "hl2").toLowerCase())
            ? String(item.source || "hl2").toLowerCase()
            : "hl2";
          const upColor =
            typeof item.upColor === "string" && /^#[0-9a-fA-F]{6}$/.test(item.upColor.trim())
              ? item.upColor.trim().toLowerCase()
              : "#10d984";
          const downColor =
            typeof item.downColor === "string" && /^#[0-9a-fA-F]{6}$/.test(item.downColor.trim())
              ? item.downColor.trim().toLowerCase()
              : "#f87171";
          const width = Math.max(1, Math.min(6, Number(item.width) || 2));
          clean.push({
            id: String(item.id || `st_${atrPeriod}_${multiplier}_${source}`),
            atrPeriod,
            multiplier,
            source,
            upColor,
            downColor,
            width,
            showFill: item.showFill !== false,
            showSignals: item.showSignals !== false,
            visible: item.visible !== false,
          });
        }
      }
      this.supertrends = clean;
      this._stCacheDirty = true;
      this.render();
    }

    _ensureStCache() {
      if (!this._stCacheDirty) return;
      this._stCacheDirty = false;
      this._stCache = [];
      if (!this.candles.length || !this.supertrends.length) return;
      for (const st of this.supertrends) {
        if (!st.visible) continue;
        this._stCache.push({
          st,
          result: computeSupertrend(this.candles, st),
        });
      }
    }

    _drawSupertrendFills(ctx, iStart, iEnd, xForBar, yForPrice) {
      if (!this.supertrends.length || !this.candles.length) return;
      this._ensureStCache();
      if (!this._stCache.length) return;
      const n = this.candles.length;
      const sIdx = Math.max(0, iStart - 1);
      const eIdx = Math.min(n - 1, iEnd + 1);
      ctx.save();
      for (const entry of this._stCache) {
        const { st, result } = entry;
        if (!st.showFill) continue;
        const { values, dirs, src } = result;
        let runStart = -1;
        let runDir = 0;

        const flushRun = (endIdx) => {
          if (runStart < 0 || endIdx <= runStart) return;
          ctx.beginPath();
          ctx.fillStyle = hexToRgba(runDir === 1 ? st.upColor : st.downColor, 0.09);
          for (let k = runStart; k <= endIdx; k++) {
            const x = xForBar(k);
            const y = yForPrice(src[k]);
            if (k === runStart) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
          }
          for (let k = endIdx; k >= runStart; k--) {
            ctx.lineTo(xForBar(k), yForPrice(values[k]));
          }
          ctx.closePath();
          ctx.fill();
        };

        for (let i = sIdx; i <= eIdx; i++) {
          const v = values[i];
          const d = dirs[i];
          if (v === null || v === undefined || !isFinite(v) || d === 0) {
            flushRun(i - 1);
            runStart = -1;
            runDir = 0;
            continue;
          }
          if (runStart < 0) {
            runStart = i;
            runDir = d;
          } else if (d !== runDir) {
            flushRun(i - 1);
            runStart = i;
            runDir = d;
          }
        }
        flushRun(eIdx);
      }
      ctx.restore();
    }

    _drawSupertrendLines(ctx, iStart, iEnd, xForBar, yForPrice, padT, plotH) {
      if (!this.supertrends.length || !this.candles.length) return;
      this._ensureStCache();
      if (!this._stCache.length) return;
      const n = this.candles.length;
      const sIdx = Math.max(0, iStart - 1);
      const eIdx = Math.min(n - 1, iEnd + 1);
      ctx.save();
      ctx.lineCap = "round";
      ctx.lineJoin = "round";

      for (const entry of this._stCache) {
        const { st, result } = entry;
        const { values, dirs, flips } = result;
        let curDir = 0;
        let segOpen = false;

        const strokeSeg = () => {
          if (segOpen) {
            ctx.stroke();
            segOpen = false;
          }
        };

        for (let i = sIdx; i <= eIdx; i++) {
          const v = values[i];
          const d = dirs[i];
          if (v === null || v === undefined || !isFinite(v) || d === 0) {
            strokeSeg();
            curDir = 0;
            continue;
          }
          const x = xForBar(i);
          const y = yForPrice(v);
          if (!segOpen || d !== curDir) {
            strokeSeg();
            ctx.beginPath();
            ctx.strokeStyle = d === 1 ? st.upColor : st.downColor;
            ctx.lineWidth = st.width;
            ctx.moveTo(x, y);
            curDir = d;
            segOpen = true;
          } else {
            ctx.lineTo(x, y);
          }
        }
        strokeSeg();

        if (st.showSignals) {
          ctx.font = "700 8.5px 'IBM Plex Mono', monospace";
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          for (let i = Math.max(0, iStart); i <= Math.min(n - 1, iEnd); i++) {
            const fl = flips[i];
            if (!fl) continue;
            const v = values[i];
            if (v === null || !isFinite(v)) continue;
            const x = xForBar(i);
            if (fl === 1) {
              const tipY = Math.max(padT + 14, Math.min(padT + plotH - 18, yForPrice(v) + 6));
              ctx.fillStyle = st.upColor;
              ctx.beginPath();
              ctx.moveTo(x, tipY);
              ctx.lineTo(x - 4, tipY + 6);
              ctx.lineTo(x + 4, tipY + 6);
              ctx.closePath();
              ctx.fill();
              drawRoundedRectPath(ctx, x - 6.5, tipY + 7, 13, 11, 2.5);
              ctx.fill();
              ctx.fillStyle = "#04140d";
              ctx.fillText("B", x, tipY + 12.8);
            } else {
              const tipY = Math.min(padT + plotH - 14, Math.max(padT + 18, yForPrice(v) - 6));
              ctx.fillStyle = st.downColor;
              ctx.beginPath();
              ctx.moveTo(x, tipY);
              ctx.lineTo(x - 4, tipY - 6);
              ctx.lineTo(x + 4, tipY - 6);
              ctx.closePath();
              ctx.fill();
              drawRoundedRectPath(ctx, x - 6.5, tipY - 18, 13, 11, 2.5);
              ctx.fill();
              ctx.fillStyle = "#1b0606";
              ctx.fillText("S", x, tipY - 12.2);
            }
          }
        }
      }
      ctx.restore();
    }

    setDrawingCallbacks({ onDrawingsChange, onPositionDrawingsChange, onDrawingSelect, onDrawModeChange } = {}) {
      if (typeof onDrawingsChange === "function") this._onDrawingsChange = onDrawingsChange;
      if (typeof onPositionDrawingsChange === "function") this._onPositionDrawingsChange = onPositionDrawingsChange;
      if (typeof onDrawingSelect === "function") this._onDrawingSelect = onDrawingSelect;
      if (typeof onDrawModeChange === "function") this._onDrawModeChange = onDrawModeChange;
    }

    setTrendlines(lines) {
      const clean = [];
      if (Array.isArray(lines)) {
        for (const ln of lines) {
          if (!ln || !isFinite(Number(ln.t1)) || !isFinite(Number(ln.p1)) || !isFinite(Number(ln.t2)) || !isFinite(Number(ln.p2))) {
            continue;
          }
          clean.push({
            id: String(ln.id || `tl_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`),
            t1: Number(ln.t1),
            p1: Number(ln.p1),
            t2: Number(ln.t2),
            p2: Number(ln.p2),
            color: typeof ln.color === "string" && ln.color ? ln.color : "#f5a623",
            width: Math.max(1, Math.min(8, Number(ln.width) || 2)),
          });
        }
      }
      this.trendlines = clean;
      if (this.selectedTrendlineId && !this.trendlines.some((l) => l.id === this.selectedTrendlineId)) {
        this.selectedTrendlineId = null;
      }
      this._draftLine = null;
      this._tlDrag.active = false;
      this.render();
    }

    getTrendlines() {
      return this.trendlines.map((l) => ({ ...l }));
    }

    getSelectedTrendline() {
      if (!this.selectedTrendlineId) return null;
      const found = this.trendlines.find((l) => l.id === this.selectedTrendlineId);
      return found ? { ...found } : null;
    }

    setDrawMode(mode) {
      const next = mode === "trendline" || mode === "long_pos" || mode === "short_pos" ? mode : null;
      this.drawMode = next;
      if (!next) {
        this._draftLine = null;
      } else {
        this._draftLine = null;
        this.hoveredTrendline = null;
        this.hoveredPosition = null;
      }
      this.canvas.style.cursor = "crosshair";
      this.render();
    }

    setDrawStyle({ color, width } = {}) {
      if (typeof color === "string" && /^#[0-9a-fA-F]{6}$/.test(color.trim())) {
        this.drawStyle.color = color.trim().toLowerCase();
      }
      if (width !== undefined && width !== null && isFinite(Number(width))) {
        this.drawStyle.width = Math.max(1, Math.min(8, Number(width)));
      }
      if (this.selectedTrendlineId) {
        const sel = this.trendlines.find((l) => l.id === this.selectedTrendlineId);
        if (sel) {
          let changed = false;
          if (typeof color === "string" && /^#[0-9a-fA-F]{6}$/.test(color.trim()) && sel.color !== this.drawStyle.color) {
            sel.color = this.drawStyle.color;
            changed = true;
          }
          if (width !== undefined && width !== null && isFinite(Number(width)) && sel.width !== this.drawStyle.width) {
            sel.width = this.drawStyle.width;
            changed = true;
          }
          if (changed) {
            this._onDrawingsChange(this.getTrendlines(), this.selectedTrendlineId);
          }
        }
      }
      this.render();
    }

    selectTrendline(id) {
      const nextId = id ? String(id) : null;
      if (nextId && !this.trendlines.some((l) => l.id === nextId)) return;
      if (this.selectedTrendlineId === nextId && (!nextId || !this.selectedPositionId)) return;
      this.selectedTrendlineId = nextId;
      if (nextId) this.selectedPositionId = null;
      this._onDrawingSelect(this.getSelectedTrendline());
      this.render();
    }

    setPositionDrawings(list) {
      const clean = [];
      if (Array.isArray(list)) {
        for (const p of list) {
          if (!p) continue;
          const side = p.side === "short" ? "short" : "long";
          const t1 = Number(p.t1);
          const t2 = Number(p.t2);
          const entry = Number(p.entry);
          const target = Number(p.target);
          const stop = Number(p.stop);
          if (!isFinite(t1) || !isFinite(t2) || !isFinite(entry) || !isFinite(target) || !isFinite(stop)) continue;
          if (entry <= 0 || target <= 0 || stop <= 0) continue;
          const loT = Math.min(t1, t2);
          const hiT = Math.max(t1, t2);
          if (hiT <= loT) continue;
          if (side === "long" && !(target > entry && entry > stop)) continue;
          if (side === "short" && !(stop > entry && entry > target)) continue;
          clean.push({
            id: String(p.id || `pos_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`),
            side,
            t1: loT,
            t2: hiT,
            entry,
            target,
            stop,
          });
        }
      }
      this.positionDrawings = clean;
      if (this.selectedPositionId && !this.positionDrawings.some((p) => p.id === this.selectedPositionId)) {
        this.selectedPositionId = null;
      }
      this._posDrag.active = false;
      this.render();
    }

    getPositionDrawings() {
      return this.positionDrawings.map((p) => ({ ...p }));
    }

    getSelectedPositionDrawing() {
      if (!this.selectedPositionId) return null;
      const found = this.positionDrawings.find((p) => p.id === this.selectedPositionId);
      return found ? { ...found } : null;
    }

    selectPositionDrawing(id) {
      const nextId = id ? String(id) : null;
      if (nextId && !this.positionDrawings.some((p) => p.id === nextId)) return;
      if (this.selectedPositionId === nextId && (!nextId || !this.selectedTrendlineId)) return;
      this.selectedPositionId = nextId;
      if (nextId) this.selectedTrendlineId = null;
      const sel = this.getSelectedPositionDrawing();
      this._onDrawingSelect(sel ? { kind: "position", ...sel } : null);
      this.render();
    }

    deleteSelectedPositionDrawing() {
      if (!this.selectedPositionId) return false;
      const before = this.positionDrawings.length;
      this.positionDrawings = this.positionDrawings.filter((p) => p.id !== this.selectedPositionId);
      if (this.positionDrawings.length === before) return false;
      this.selectedPositionId = null;
      this.hoveredPosition = null;
      this._onDrawingSelect(null);
      this._onPositionDrawingsChange(this.getPositionDrawings(), null);
      this.render();
      return true;
    }

    deleteSelectedDrawing() {
      return this.deleteSelectedPositionDrawing() || this.deleteSelectedTrendline();
    }

    clearPositionDrawings() {
      if (!this.positionDrawings.length) return;
      this.positionDrawings = [];
      this.selectedPositionId = null;
      this.hoveredPosition = null;
      this._posDrag.active = false;
      this._onDrawingSelect(null);
      this._onPositionDrawingsChange([], null);
      this.render();
    }

    clearAllDrawings() {
      const hadTl = this.trendlines.length > 0 || Boolean(this._draftLine);
      const hadPos = this.positionDrawings.length > 0;
      if (hadTl) this.clearTrendlines();
      if (hadPos) this.clearPositionDrawings();
    }

    getDrawingsCount() {
      return this.trendlines.length + this.positionDrawings.length;
    }

    hasSelectedDrawing() {
      return Boolean(this.selectedTrendlineId || this.selectedPositionId);
    }

    deleteSelectedTrendline() {
      if (!this.selectedTrendlineId) return false;
      const before = this.trendlines.length;
      this.trendlines = this.trendlines.filter((l) => l.id !== this.selectedTrendlineId);
      if (this.trendlines.length === before) return false;
      this.selectedTrendlineId = null;
      this.hoveredTrendline = null;
      this._onDrawingSelect(null);
      this._onDrawingsChange(this.getTrendlines(), null);
      this.render();
      return true;
    }

    clearTrendlines() {
      if (!this.trendlines.length && !this._draftLine) return;
      this.trendlines = [];
      this.selectedTrendlineId = null;
      this.hoveredTrendline = null;
      this._draftLine = null;
      this._tlDrag.active = false;
      this._onDrawingSelect(null);
      this._onDrawingsChange([], null);
      this.render();
    }

    cancelActiveDrawing() {
      if (this._draftLine || this.drawMode) {
        this._draftLine = null;
        this.drawMode = null;
        this.canvas.style.cursor = "crosshair";
        this._onDrawModeChange(null);
        this.render();
        return true;
      }
      if (this.selectedTrendlineId || this.selectedPositionId) {
        this.selectedTrendlineId = null;
        this.selectedPositionId = null;
        this._onDrawingSelect(null);
        this.render();
        return true;
      }
      return false;
    }

    _barIntervalSec() {
      const map = {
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
      };
      if (map[this.resolution]) return map[this.resolution];
      const n = this.candles.length;
      if (n >= 2) {
        const diff = this.candles[n - 1].time - this.candles[n - 2].time;
        if (diff > 0) return diff;
      }
      return 300;
    }

    _timeForX(x) {
      const n = this.candles.length;
      if (!n) return 0;
      const { padL, plotW } = this._plot;
      const idx = this.viewStart + ((x - padL) / Math.max(1, plotW)) * this.viewCount;
      const interval = this._barIntervalSec();
      if (idx <= 0) return this.candles[0].time + idx * interval;
      if (idx >= n - 1) return this.candles[n - 1].time + (idx - (n - 1)) * interval;
      const i0 = Math.floor(idx);
      const frac = idx - i0;
      const t0 = this.candles[i0].time;
      const t1 = this.candles[Math.min(n - 1, i0 + 1)].time;
      return t0 + frac * (t1 - t0);
    }

    _xForTime(ts, xForBar) {
      const n = this.candles.length;
      if (!n) return 0;
      const interval = this._barIntervalSec();
      let idx;
      if (ts <= this.candles[0].time) {
        idx = (ts - this.candles[0].time) / interval;
      } else if (ts >= this.candles[n - 1].time) {
        idx = (n - 1) + (ts - this.candles[n - 1].time) / interval;
      } else {
        let lo = 0;
        let hi = n - 1;
        while (hi - lo > 1) {
          const mid = (lo + hi) >> 1;
          if (this.candles[mid].time <= ts) lo = mid;
          else hi = mid;
        }
        const t0 = this.candles[lo].time;
        const t1 = this.candles[hi].time;
        idx = lo + (ts - t0) / Math.max(1, t1 - t0);
      }
      return xForBar(idx);
    }

    _plotXForTime(ts) {
      const { padL, plotW } = this._plot;
      const xForBar = (idx) => padL + ((idx - this.viewStart) / Math.max(1e-6, this.viewCount)) * plotW;
      return this._xForTime(ts, xForBar);
    }

    _plotYForPrice(px) {
      const { padT, plotH, pMin, pMax } = this._plot;
      return padT + ((pMax - px) / Math.max(1e-9, pMax - pMin)) * plotH;
    }

    _isInPlotArea(x, y) {
      const { padL, plotW, padT, plotH } = this._plot;
      return x >= padL && x <= padL + plotW && y >= padT && y <= padT + plotH;
    }

    _commitDraftLine() {
      if (!this._draftLine) return;
      const d = this._draftLine;
      const x1 = this._plotXForTime(d.t1);
      const y1 = this._plotYForPrice(d.p1);
      const x2 = this._plotXForTime(d.t2);
      const y2 = this._plotYForPrice(d.p2);
      if (Math.hypot(x2 - x1, y2 - y1) < 3) {
        this._draftLine = null;
        this.render();
        return;
      }
      const newLine = {
        id: `tl_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
        t1: d.t1,
        p1: roundToCleanPrice(d.p1),
        t2: d.t2,
        p2: roundToCleanPrice(d.p2),
        color: this.drawStyle.color,
        width: this.drawStyle.width,
      };
      this.trendlines.push(newLine);
      this._draftLine = null;
      this.drawMode = null;
      this.selectedTrendlineId = newLine.id;
      this._onDrawModeChange(null);
      this._onDrawingSelect({ ...newLine });
      this._onDrawingsChange(this.getTrendlines(), newLine.id);
      this.canvas.style.cursor = "crosshair";
      this.render();
    }

    _hitTestTrendline(x, y) {
      if (!this.trendlines.length || !this.candles.length || !this._isInPlotArea(x, y)) return null;
      for (let i = this.trendlines.length - 1; i >= 0; i--) {
        const ln = this.trendlines[i];
        const x1 = this._plotXForTime(ln.t1);
        const y1 = this._plotYForPrice(ln.p1);
        const x2 = this._plotXForTime(ln.t2);
        const y2 = this._plotYForPrice(ln.p2);
        if (Math.hypot(x - x1, y - y1) <= 9) return { id: ln.id, part: "p1" };
        if (Math.hypot(x - x2, y - y2) <= 9) return { id: ln.id, part: "p2" };
        const tol = Math.max(7, (ln.width || 2) + 4);
        if (pointToSegmentDistance(x, y, x1, y1, x2, y2) <= tol) {
          return { id: ln.id, part: "line" };
        }
      }
      return null;
    }

    _drawTrendlines(ctx, xForBar, yForPrice) {
      if (!this.trendlines.length && !this._draftLine) return;
      ctx.save();
      ctx.lineCap = "round";
      ctx.lineJoin = "round";

      for (const ln of this.trendlines) {
        const x1 = this._xForTime(ln.t1, xForBar);
        const y1 = yForPrice(ln.p1);
        const x2 = this._xForTime(ln.t2, xForBar);
        const y2 = yForPrice(ln.p2);
        const isSel = ln.id === this.selectedTrendlineId;
        const isHov = this.hoveredTrendline && this.hoveredTrendline.id === ln.id;

        if (isSel || isHov) {
          ctx.beginPath();
          ctx.strokeStyle = isSel ? "rgba(255, 255, 255, 0.24)" : "rgba(255, 255, 255, 0.14)";
          ctx.lineWidth = (ln.width || 2) + 5;
          ctx.moveTo(x1, y1);
          ctx.lineTo(x2, y2);
          ctx.stroke();
        }

        ctx.beginPath();
        ctx.strokeStyle = ln.color || "#f5a623";
        ctx.lineWidth = Math.max(1, Math.min(8, Number(ln.width) || 2));
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();

        if (isSel || isHov) {
          const r = isSel ? 4.5 : 3.5;
          for (const [ax, ay, pt] of [[x1, y1, "p1"], [x2, y2, "p2"]]) {
            ctx.beginPath();
            ctx.fillStyle = isSel || (isHov && this.hoveredTrendline.part === pt) ? "#ffffff" : "#0c0f15";
            ctx.strokeStyle = ln.color || "#f5a623";
            ctx.lineWidth = 2;
            ctx.arc(ax, ay, r, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();
          }
        }
      }

      if (this._draftLine) {
        const d = this._draftLine;
        const x1 = this._xForTime(d.t1, xForBar);
        const y1 = yForPrice(d.p1);
        const x2 = this._xForTime(d.t2, xForBar);
        const y2 = yForPrice(d.p2);
        ctx.save();
        ctx.setLineDash([5, 4]);
        ctx.strokeStyle = this.drawStyle.color || "#f5a623";
        ctx.lineWidth = Math.max(1, Math.min(8, Number(this.drawStyle.width) || 2));
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();
        ctx.restore();
        for (const [ax, ay] of [[x1, y1], [x2, y2]]) {
          ctx.beginPath();
          ctx.fillStyle = "#ffffff";
          ctx.strokeStyle = this.drawStyle.color || "#f5a623";
          ctx.lineWidth = 2;
          ctx.arc(ax, ay, 4, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
        }
      }

      ctx.restore();
    }

    _placePositionDrawing(side, mx, my) {
      const isShort = side === "short";
      const entry = roundToCleanPrice(this._priceForY(my));
      if (!isFinite(entry) || entry <= 0) return;

      const plotSpan = Math.max(entry * 0.005, (this._plot.pMax || 0) - (this._plot.pMin || 0));
      let risk = roundToCleanPrice(Math.max(entry * 0.001, Math.min(entry * 0.04, plotSpan * 0.14)));
      if (!isFinite(risk) || risk <= 0) risk = entry * 0.005;
      const minStep = Math.max(1e-6, entry * 0.0005);
      if (risk < minStep) risk = minStep;
      const reward = roundToCleanPrice(risk * 2);

      let target;
      let stop;
      if (isShort) {
        stop = roundToCleanPrice(entry + risk);
        target = roundToCleanPrice(Math.max(entry * 0.001, entry - reward));
        if (!(stop > entry)) stop = entry + risk;
        if (!(entry > target)) target = Math.max(entry * 0.001, entry - Math.max(risk, minStep));
      } else {
        target = roundToCleanPrice(entry + reward);
        stop = roundToCleanPrice(Math.max(entry * 0.001, entry - risk));
        if (!(target > entry)) target = entry + reward;
        if (!(entry > stop)) stop = Math.max(entry * 0.001, entry - Math.max(risk, minStep));
      }

      const interval = this._barIntervalSec();
      const spanBars = Math.max(8, Math.min(28, Math.round(this.viewCount * 0.18)));
      const t1 = this._timeForX(mx);
      const t2 = t1 + spanBars * interval;

      const pos = {
        id: `pos_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
        side: isShort ? "short" : "long",
        t1,
        t2,
        entry,
        target,
        stop,
      };
      this.positionDrawings.push(pos);
      this.selectedPositionId = pos.id;
      this.selectedTrendlineId = null;
      this.hoveredPosition = null;
      this.drawMode = null;
      this.canvas.style.cursor = "crosshair";
      this._onDrawModeChange(null);
      this._onDrawingSelect({ kind: "position", ...pos });
      this._onPositionDrawingsChange(this.getPositionDrawings(), pos.id);
      this.render();
    }

    _hitTestPositionDrawing(x, y) {
      if (!this.positionDrawings.length || !this.candles.length || !this._isInPlotArea(x, y)) return null;
      for (let i = this.positionDrawings.length - 1; i >= 0; i--) {
        const pos = this.positionDrawings[i];
        const x1 = this._plotXForTime(pos.t1);
        const x2 = this._plotXForTime(pos.t2);
        const left = Math.min(x1, x2);
        const right = Math.max(x1, x2);
        const midX = (left + right) / 2;
        const yE = this._plotYForPrice(pos.entry);
        const yT = this._plotYForPrice(pos.target);
        const yS = this._plotYForPrice(pos.stop);
        const yTop = Math.min(yT, yS);
        const yBot = Math.max(yT, yS);

        // Anchor circles first (10px radius)
        if (Math.hypot(x - midX, y - yT) <= 10) return { id: pos.id, part: "target" };
        if (Math.hypot(x - midX, y - yS) <= 10) return { id: pos.id, part: "stop" };
        if (Math.hypot(x - left, y - yE) <= 10) return { id: pos.id, part: "left" };
        if (Math.hypot(x - right, y - yE) <= 10) return { id: pos.id, part: "right" };

        // Horizontal edge lines (7px tolerance)
        if (x >= left - 6 && x <= right + 6) {
          if (Math.abs(y - yT) <= 7) return { id: pos.id, part: "target" };
          if (Math.abs(y - yS) <= 7) return { id: pos.id, part: "stop" };
          if (Math.abs(y - yE) <= 7) return { id: pos.id, part: "entry" };
        }

        // Vertical side edges (7px tolerance)
        if (y >= yTop - 6 && y <= yBot + 6) {
          if (Math.abs(x - left) <= 7) return { id: pos.id, part: "left" };
          if (Math.abs(x - right) <= 7) return { id: pos.id, part: "right" };
        }

        // Box interior drag
        if (x >= left && x <= right && y >= yTop && y <= yBot) {
          return { id: pos.id, part: "body" };
        }
      }
      return null;
    }

    _drawPositionDrawings(ctx, xForBar, yForPrice, padL, plotW, padT, plotH) {
      if (!this.positionDrawings.length) return;
      ctx.save();
      ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";

      const drawPosPill = (text, cx, cy, bg, borderCol, textCol, alignLeft = false) => {
        const metrics = ctx.measureText(text);
        const padX = 6;
        const pw = Math.ceil(metrics.width + padX * 2);
        const ph = 16;
        let px = alignLeft ? cx : cx - pw / 2;
        let py = cy - ph / 2;
        const minX = padL + 4;
        const maxX = padL + plotW - pw - 4;
        const minY = padT + 2;
        const maxY = padT + plotH - ph - 2;
        px = Math.max(minX, Math.min(Math.max(minX, maxX), px));
        py = Math.max(minY, Math.min(Math.max(minY, maxY), py));
        drawRoundedRectPath(ctx, px, py, pw, ph, 3);
        ctx.fillStyle = bg;
        ctx.fill();
        if (borderCol) {
          ctx.strokeStyle = borderCol;
          ctx.lineWidth = 1;
          ctx.stroke();
        }
        ctx.fillStyle = textCol;
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(text, px + padX, py + ph / 2 + 0.5);
      };

      for (const pos of this.positionDrawings) {
        const x1 = this._xForTime(pos.t1, xForBar);
        const x2 = this._xForTime(pos.t2, xForBar);
        const rx = Math.min(x1, x2);
        const rw = Math.max(2, Math.abs(x2 - x1));
        if (rx + rw < padL - 40 || rx > padL + plotW + 40) continue;

        const isLong = pos.side !== "short";
        const isSel = pos.id === this.selectedPositionId;
        const isHov = Boolean(this.hoveredPosition && this.hoveredPosition.id === pos.id);

        const yE = yForPrice(pos.entry);
        const yT = yForPrice(pos.target);
        const yS = yForPrice(pos.stop);

        // Profit zone rectangle
        const profTop = Math.min(yE, yT);
        const profH = Math.max(1, Math.abs(yT - yE));
        ctx.fillStyle = isSel ? "rgba(34, 197, 139, 0.24)" : isHov ? "rgba(34, 197, 139, 0.20)" : "rgba(34, 197, 139, 0.16)";
        ctx.fillRect(rx, profTop, rw, profH);
        ctx.strokeStyle = isSel ? "#34d399" : "rgba(34, 197, 139, 0.85)";
        ctx.lineWidth = isSel ? 1.4 : 1;
        ctx.strokeRect(rx + 0.5, profTop + 0.5, Math.max(1, rw - 1), Math.max(1, profH - 1));

        // Loss zone rectangle
        const lossTop = Math.min(yE, yS);
        const lossH = Math.max(1, Math.abs(yS - yE));
        ctx.fillStyle = isSel ? "rgba(239, 91, 103, 0.24)" : isHov ? "rgba(239, 91, 103, 0.20)" : "rgba(239, 91, 103, 0.16)";
        ctx.fillRect(rx, lossTop, rw, lossH);
        ctx.strokeStyle = isSel ? "#f87171" : "rgba(239, 91, 103, 0.85)";
        ctx.lineWidth = isSel ? 1.4 : 1;
        ctx.strokeRect(rx + 0.5, lossTop + 0.5, Math.max(1, rw - 1), Math.max(1, lossH - 1));

        // Entry divider line
        ctx.beginPath();
        ctx.strokeStyle = isSel ? "#ffffff" : "#e2e8f0";
        ctx.lineWidth = isSel ? 1.75 : 1.4;
        ctx.moveTo(rx, yE);
        ctx.lineTo(rx + rw, yE);
        ctx.stroke();

        // Metrics
        const rewardPts = Math.abs(pos.target - pos.entry);
        const riskPts = Math.abs(pos.entry - pos.stop);
        const rewardPct = pos.entry > 0 ? (rewardPts / pos.entry) * 100 : 0;
        const riskPct = pos.entry > 0 ? (riskPts / pos.entry) * 100 : 0;
        const rr = riskPts > 1e-9 ? rewardPts / riskPts : 0;

        const midX = rx + rw / 2;
        const showOuterPills = isSel || isHov || rw >= 85;

        if (showOuterPills) {
          const tpLabel = `TP ${formatPrice(pos.target)} (+${rewardPct.toFixed(2)}% · +${formatPrice(rewardPts)})`;
          const tpY = isLong ? yT - 12 : yT + 12;
          drawPosPill(tpLabel, midX, tpY, "rgba(6, 78, 59, 0.92)", "#22c58b", "#d1fae5");

          const slLabel = `SL ${formatPrice(pos.stop)} (-${riskPct.toFixed(2)}% · -${formatPrice(riskPts)})`;
          const slY = isLong ? yS + 12 : yS - 12;
          drawPosPill(slLabel, midX, slY, "rgba(127, 29, 29, 0.92)", "#ef5b67", "#fee2e2");
        }

        const entryLabel = `${isLong ? "LONG" : "SHORT"} · ${formatPrice(pos.entry)} · R:R ${rr.toFixed(2)}`;
        drawPosPill(
          entryLabel,
          midX,
          yE,
          isSel ? "rgba(30, 41, 59, 0.96)" : "rgba(15, 23, 42, 0.92)",
          isSel ? "#ffffff" : "#94a3b8",
          "#f8fafc"
        );

        // Interactive resize handles when selected or hovered
        if (isSel || isHov) {
          const r = isSel ? 4.5 : 3.8;
          const handles = [
            [midX, yT, "#22c58b", "target"],
            [midX, yS, "#ef5b67", "stop"],
            [rx, yE, "#e2e8f0", "left"],
            [rx + rw, yE, "#e2e8f0", "right"],
          ];
          for (const [hx, hy, col, part] of handles) {
            const activePart = isHov && this.hoveredPosition.part === part;
            ctx.beginPath();
            ctx.fillStyle = activePart ? col : "#ffffff";
            ctx.strokeStyle = col;
            ctx.lineWidth = 2;
            ctx.arc(hx, hy, activePart ? r + 0.8 : r, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();
          }
        }
      }

      ctx.restore();
    }

    _resolveSfcLifecycle(pat) {
      const sfc = pat.sfc || {};
      const ex = pat.execution || {};
      const n = this.candles.length;
      const lastBar = Math.max(0, n - 1);
      const startBar = sfc.c1 ? sfc.c1.bar : (pat.points?.X?.bar ?? 0);
      const c3Bar = sfc.c3 ? sfc.c3.bar : startBar + 2;
      const entryBar = sfc.c4 ? sfc.c4.bar : c3Bar + 1;

      if (pat.is_incomplete) {
        return {
          startBar,
          entryBar,
          endBar: Math.min(lastBar + 2, c3Bar + 1),
          endLabel: "FORMING · C4 WAIT",
          endColor: "#38bdf8",
          isClosed: false,
        };
      }
      if (ex.t2_hit && ex.t2_bar !== null && ex.t2_bar !== undefined) {
        return {
          startBar,
          entryBar,
          endBar: ex.t2_bar,
          endLabel: "END · T2 EXIT",
          endColor: "#00e676",
          isClosed: true,
        };
      }
      if (ex.stop_hit && ex.stop_bar !== null && ex.stop_bar !== undefined) {
        return {
          startBar,
          entryBar,
          endBar: ex.stop_bar,
          endLabel: ex.t1_hit ? "END · T1→SL" : "END · SL EXIT",
          endColor: "#ff3b30",
          isClosed: true,
        };
      }
      if (pat.status_code === "SUCCESS_T1" && ex.t1_bar !== null && ex.t1_bar !== undefined) {
        return {
          startBar,
          entryBar,
          endBar: ex.t1_bar,
          endLabel: "END · T1 EXIT",
          endColor: "#00e676",
          isClosed: true,
        };
      }
      if (pat.status_code === "TIMED_OUT") {
        const expBar = Math.min(lastBar, entryBar + 48);
        return {
          startBar,
          entryBar,
          endBar: expBar,
          endLabel: "END · TIMED OUT",
          endColor: "#8a9bb2",
          isClosed: true,
        };
      }
      return {
        startBar,
        entryBar,
        endBar: lastBar,
        endLabel: ex.t1_hit ? "LIVE · T1 HIT" : "LIVE · ACTIVE",
        endColor: ex.t1_hit ? "#00e676" : "#f5a623",
        isClosed: false,
      };
    }

    setSelectedPattern(pattern, focusOnPattern = false) {
      this.selectedPattern = pattern || null;
      if (focusOnPattern && pattern && this.candles.length > 0) {
        if (pattern.model === "sfc3" && pattern.sfc) {
          const life = this._resolveSfcLifecycle(pattern);
          const span = Math.max(46, Math.min(95, (life.endBar - life.startBar) + 34));
          this.viewCount = Math.min(span, Math.max(this.candles.length + 20, 56));
          this.viewStart = Math.max(0, Math.min(life.startBar - 10, this.candles.length - this.viewCount + this.rightPadBars));
        } else if (pattern.model === "breakout" && pattern.breakout) {
          const b = pattern.breakout;
          const ex = pattern.execution || {};
          const endBar = ex.exit_bar ?? ex.t2_bar ?? ex.stop_bar ?? ex.t1_bar ?? this.candles.length - 1;
          const span = Math.max(46, Math.min(100, (endBar - b.start_bar) + 34));
          this.viewCount = Math.min(span, Math.max(this.candles.length + 20, 56));
          this.viewStart = Math.max(0, Math.min(b.start_bar - 10, this.candles.length - this.viewCount + this.rightPadBars));
        } else {
          const xBar = pattern.points.X.bar;
          const endBar = pattern.points.D ? pattern.points.D.bar : this.candles.length - 1;
          const span = Math.max(55, (endBar - xBar) + 42);
          this.viewCount = Math.min(Math.max(span, 50), Math.max(this.candles.length + 20, 80));
          this.viewStart = Math.max(0, Math.min(xBar - 12, this.candles.length - this.viewCount + this.rightPadBars));
        }
      }
      this.render();
    }

    setOverlayMode(mode) {
      this.overlayMode = mode;
      this.render();
    }

    fitToRecent() {
      const n = this.candles.length;
      this.viewCount = Math.min(160, Math.max(60, n + this.rightPadBars));
      this.viewStart = Math.max(0, n - this.viewCount + this.rightPadBars);
      this.resetYScale(false);
      this.render();
    }

    zoomY(factor) {
      // factor < 1 -> expand candles taller (smaller price range); factor > 1 -> compress candles
      this.yAuto = false;
      this.yScale = Math.max(0.15, Math.min(8.0, this.yScale * factor));
      this.onYAutoChange(false);
      this.render();
    }

    resetYScale(shouldRender = true) {
      this.yAuto = true;
      this.yScale = 1.0;
      this.yOffset = 0.0;
      this.onYAutoChange(true);
      if (shouldRender) this.render();
    }

    zoom(factor) {
      const n = this.candles.length;
      if (n === 0) return;
      const rightEdge = this.viewStart + this.viewCount;
      const nextCount = Math.min(Math.max(this.viewCount * factor, 24), Math.max(n + 30, 80));
      this.viewCount = nextCount;
      this.viewStart = Math.max(-5, Math.min(n - 10, rightEdge - nextCount));
      this.render();
    }

    scrollHorizontal(deltaBars) {
      const n = this.candles.length;
      if (n === 0) return;
      const minStart = -5;
      const maxStart = Math.max(minStart, n - Math.min(12, this.viewCount) + this.rightPadBars);
      this.viewStart = Math.max(minStart, Math.min(maxStart, this.viewStart + deltaBars));
      this.render();
    }

    setScrollFraction(frac) {
      const n = this.candles.length;
      if (n === 0) return;
      const totalSpan = Math.max(1, n + this.rightPadBars - this.viewCount);
      const clamped = Math.max(0, Math.min(1, frac));
      this.viewStart = clamped * totalSpan;
      this.render();
    }

    getViewportInfo() {
      const n = this.candles.length;
      if (!n) return { total: 0, start: 0, count: 0, startFrac: 0, widthFrac: 1, startTime: null, endTime: null };
      const total = n + this.rightPadBars;
      const maxStart = Math.max(1, total - this.viewCount);
      const clampedStart = Math.max(0, Math.min(maxStart, this.viewStart));
      const i0 = Math.max(0, Math.min(n - 1, Math.floor(this.viewStart)));
      const i1 = Math.max(0, Math.min(n - 1, Math.ceil(this.viewStart + this.viewCount - 1)));
      return {
        total,
        start: this.viewStart,
        count: this.viewCount,
        startFrac: clampedStart / total,
        widthFrac: Math.min(1, this.viewCount / total),
        startTime: this.candles[i0].time,
        endTime: this.candles[i1].time,
      };
    }

    updateLiveCandle(liveCandle) {
      if (!this.candles.length || !liveCandle) return;
      const last = this.candles[this.candles.length - 1];
      if (last.time === liveCandle.time) {
        this.candles[this.candles.length - 1] = liveCandle;
      } else if (liveCandle.time > last.time) {
        const atRightEdge = this.viewStart + this.viewCount >= this.candles.length;
        this.candles.push(liveCandle);
        if (atRightEdge) {
          this.viewStart += 1;
        }
      }
      this._maCacheDirty = true;
      this.render();
    }

    _priceForY(y) {
      const { padT, plotH, pMin, pMax } = this._plot;
      const frac = Math.max(0, Math.min(1, (y - padT) / Math.max(1, plotH)));
      return pMax - frac * (pMax - pMin);
    }

    _hitTestCloseButton(x, y) {
      if (!this.showTradeOverlays) return null;
      for (let i = this._closeButtons.length - 1; i >= 0; i--) {
        const b = this._closeButtons[i];
        if (x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h) {
          return b;
        }
      }
      return null;
    }

    _hitTestInteractiveLine(x, y) {
      if (!this.showTradeOverlays) return null;
      const { padL, plotW, padR } = this._plot;
      if (x < padL || x > padL + plotW + padR) return null;
      let best = null;
      let bestDist = 11;
      for (const ln of this._interactiveLines) {
        const d = Math.abs(y - ln.y);
        if (d <= bestDist) {
          bestDist = d;
          best = ln;
        }
      }
      return best;
    }

    _isOnPriceAxis(x, y) {
      const { padL, plotW, padT, plotH } = this._plot;
      return x >= padL + plotW && y >= padT && y <= padT + plotH;
    }

    _isOnTimeAxis(x, y) {
      const { padL, plotW, padT, plotH, timeAxisY } = this._plot;
      return x >= padL && x <= padL + plotW && y > (timeAxisY ?? (padT + plotH));
    }

    _bindEvents() {
      this.canvas.addEventListener("mousemove", (e) => {
        const rect = this.canvas.getBoundingClientRect();
        this.mouse.x = e.clientX - rect.left;
        this.mouse.y = e.clientY - rect.top;
        this.mouse.inside = true;

        // Priority 1: Active TP/SL/Limit vertical drag
        if (this._lineDrag.active && this._lineDrag.line) {
          const rawPx = this._priceForY(this.mouse.y);
          this._lineDrag.newPrice = roundToCleanPrice(rawPx);
          this.canvas.style.cursor = "ns-resize";
          this.render();
          return;
        }

        // Priority 1b: Active Trendline draft preview (click-click or click-drag)
        if (this._draftLine) {
          this._draftLine.t2 = this._timeForX(this.mouse.x);
          this._draftLine.p2 = roundToCleanPrice(this._priceForY(this.mouse.y));
          if (Math.hypot(this.mouse.x - this._draftLine.startPxX, this.mouse.y - this._draftLine.startPxY) >= 8) {
            this._draftLine.dragged = true;
          }
          this.canvas.style.cursor = "crosshair";
          this.render();
          return;
        }

        // Priority 1c: Active Trendline endpoint or body drag
        if (this._tlDrag.active) {
          const ln = this.trendlines.find((l) => l.id === this._tlDrag.id);
          if (ln) {
            if (this._tlDrag.part === "p1") {
              ln.t1 = this._timeForX(this.mouse.x);
              ln.p1 = roundToCleanPrice(this._priceForY(this.mouse.y));
            } else if (this._tlDrag.part === "p2") {
              ln.t2 = this._timeForX(this.mouse.x);
              ln.p2 = roundToCleanPrice(this._priceForY(this.mouse.y));
            } else {
              const dt = this._timeForX(this.mouse.x) - this._timeForX(this._tlDrag.startX);
              const dp = this._priceForY(this.mouse.y) - this._priceForY(this._tlDrag.startY);
              ln.t1 = this._tlDrag.orig.t1 + dt;
              ln.t2 = this._tlDrag.orig.t2 + dt;
              ln.p1 = roundToCleanPrice(this._tlDrag.orig.p1 + dp);
              ln.p2 = roundToCleanPrice(this._tlDrag.orig.p2 + dp);
            }
          }
          this.canvas.style.cursor = "grabbing";
          this.render();
          return;
        }

        // Priority 1d: Active Long/Short Position handle or body drag
        if (this._posDrag.active) {
          const pos = this.positionDrawings.find((p) => p.id === this._posDrag.id);
          if (pos && this._posDrag.orig) {
            const orig = this._posDrag.orig;
            const isLong = pos.side !== "short";
            const minGap = Math.max(1e-6, Math.abs(orig.entry) * 0.0002);
            const minDt = Math.max(1, this._barIntervalSec() * 2);
            const part = this._posDrag.part;
            let cursor = "grabbing";

            if (part === "target") {
              const raw = roundToCleanPrice(this._priceForY(this.mouse.y));
              pos.target = isLong ? Math.max(pos.entry + minGap, raw) : Math.max(1e-6, Math.min(pos.entry - minGap, raw));
              cursor = "ns-resize";
            } else if (part === "stop") {
              const raw = roundToCleanPrice(this._priceForY(this.mouse.y));
              pos.stop = isLong ? Math.max(1e-6, Math.min(pos.entry - minGap, raw)) : Math.max(pos.entry + minGap, raw);
              cursor = "ns-resize";
            } else if (part === "entry") {
              const raw = roundToCleanPrice(this._priceForY(this.mouse.y));
              pos.entry = isLong
                ? Math.max(pos.stop + minGap, Math.min(pos.target - minGap, raw))
                : Math.max(pos.target + minGap, Math.min(pos.stop - minGap, raw));
              cursor = "ns-resize";
            } else if (part === "left") {
              pos.t1 = Math.min(pos.t2 - minDt, this._timeForX(this.mouse.x));
              cursor = "ew-resize";
            } else if (part === "right") {
              pos.t2 = Math.max(pos.t1 + minDt, this._timeForX(this.mouse.x));
              cursor = "ew-resize";
            } else {
              const dt = this._timeForX(this.mouse.x) - this._timeForX(this._posDrag.startX);
              let dp = this._priceForY(this.mouse.y) - this._priceForY(this._posDrag.startY);
              const minOrigPx = Math.min(orig.entry, orig.target, orig.stop);
              if (minOrigPx + dp <= 1e-6) {
                dp = 1e-6 - minOrigPx;
              }
              pos.t1 = orig.t1 + dt;
              pos.t2 = orig.t2 + dt;
              pos.entry = roundToCleanPrice(Math.max(1e-6, orig.entry + dp));
              pos.target = roundToCleanPrice(Math.max(1e-6, orig.target + dp));
              pos.stop = roundToCleanPrice(Math.max(1e-6, orig.stop + dp));
              cursor = "grabbing";
            }
            this.canvas.style.cursor = cursor;
          }
          this.render();
          return;
        }

        // Priority 2: Active Right Price-Axis vertical scale drag (smooth TradingView style)
        if (this._yAxisDrag.active) {
          const dy = e.clientY - this._yAxisDrag.startY;
          // Dragging UP stretches/expands candles (smaller yScale); dragging DOWN compresses
          const mult = Math.exp(dy * 0.0032);
          this.yAuto = false;
          this.yScale = Math.max(0.15, Math.min(8.0, this._yAxisDrag.startScale * mult));
          this.onYAutoChange(false);
          this.canvas.style.cursor = "ns-resize";
          this.render();
          return;
        }

        // Priority 2b: Active Bottom Date/Time Axis horizontal drag scroll
        if (this._xAxisDrag.active && this._plot.plotW > 0) {
          const dx = e.clientX - this._xAxisDrag.startX;
          const barsPerPx = this.viewCount / this._plot.plotW;
          const n = this.candles.length;
          const maxStart = Math.max(0, n - 10 + this.rightPadBars);
          this.viewStart = Math.max(-5, Math.min(maxStart, this._xAxisDrag.startViewStart - dx * barsPerPx));
          this.canvas.style.cursor = "ew-resize";
          this.render();
          return;
        }

        // Priority 3: Chart pan drag (horizontal + vertical price alignment when Y-scale unlocked)
        if (this.drag.active && this._plot.plotW > 0) {
          const dx = e.clientX - this.drag.startX;
          const dy = e.clientY - this.drag.startY;
          const barsPerPx = this.viewCount / this._plot.plotW;
          const n = this.candles.length;
          this.viewStart = Math.max(
            -5,
            Math.min(n - 10, this.drag.startViewStart - dx * barsPerPx)
          );
          if (!this.yAuto || Math.abs(dy) > 14) {
            if (this.yAuto) {
              this.yAuto = false;
              this.onYAutoChange(false);
            }
            const pricePerPx = (this._plot.pMax - this._plot.pMin) / Math.max(1, this._plot.plotH);
            this.yOffset = this.drag.startYOffset + dy * pricePerPx;
          }
          this.canvas.style.cursor = "grabbing";
          this.render();
          return;
        }

        // Hover hit-test against pill close (X) button, axes, draggable TP/SL/Order lines, or trendlines
        this._hoverPriceAxis = this._isOnPriceAxis(this.mouse.x, this.mouse.y);
        this._hoverTimeAxis = this._isOnTimeAxis(this.mouse.x, this.mouse.y);
        const closeHit = (this._hoverPriceAxis || this._hoverTimeAxis || this.drawMode) ? null : this._hitTestCloseButton(this.mouse.x, this.mouse.y);
        this._hoveredClose = closeHit;
        const hit = (this._hoverPriceAxis || this._hoverTimeAxis || closeHit || this.drawMode) ? null : this._hitTestInteractiveLine(this.mouse.x, this.mouse.y);
        this._hoveredLine = hit;
        const tlHit = (this._hoverPriceAxis || this._hoverTimeAxis || closeHit || hit || this.drawMode) ? null : this._hitTestTrendline(this.mouse.x, this.mouse.y);
        this.hoveredTrendline = tlHit;
        const posHit = (this._hoverPriceAxis || this._hoverTimeAxis || closeHit || hit || tlHit || this.drawMode) ? null : this._hitTestPositionDrawing(this.mouse.x, this.mouse.y);
        this.hoveredPosition = posHit;
        const posCursor = posHit
          ? (posHit.part === "body" ? "move" : (posHit.part === "left" || posHit.part === "right") ? "ew-resize" : "ns-resize")
          : null;
        this.canvas.style.cursor = closeHit
          ? "pointer"
          : this._hoverTimeAxis
          ? "ew-resize"
          : (this._hoverPriceAxis || hit)
          ? "ns-resize"
          : tlHit
          ? (tlHit.part === "line" ? "move" : "grab")
          : posCursor
          ? posCursor
          : "crosshair";
        this.render();
      });

      this.canvas.addEventListener("mousedown", (e) => {
        const rect = this.canvas.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;

        const closeHit = this._hitTestCloseButton(mx, my);
        if (closeHit) {
          e.stopPropagation();
          this.onLineCloseClick(closeHit);
          return;
        }

        if (this._isOnPriceAxis(mx, my)) {
          this._yAxisDrag = { active: true, startY: e.clientY, startScale: this.yScale };
          this.canvas.style.cursor = "ns-resize";
          return;
        }

        if (this._isOnTimeAxis(mx, my)) {
          this._xAxisDrag = { active: true, startX: e.clientX, startViewStart: this.viewStart };
          this.canvas.style.cursor = "ew-resize";
          return;
        }

        const hit = this._hitTestInteractiveLine(mx, my);
        if (hit) {
          this._lineDrag = { active: true, line: hit, newPrice: hit.price };
          this.canvas.style.cursor = "ns-resize";
          this.render();
          return;
        }

        if (this.drawMode === "trendline" && this._isInPlotArea(mx, my) && this.candles.length > 0) {
          const t = this._timeForX(mx);
          const p = roundToCleanPrice(this._priceForY(my));
          if (!this._draftLine) {
            this._draftLine = { t1: t, p1: p, t2: t, p2: p, startPxX: mx, startPxY: my, dragged: false };
            this.render();
            return;
          }
          this._draftLine.t2 = t;
          this._draftLine.p2 = p;
          this._commitDraftLine();
          return;
        }

        if ((this.drawMode === "long_pos" || this.drawMode === "short_pos") && this._isInPlotArea(mx, my) && this.candles.length > 0) {
          this._placePositionDrawing(this.drawMode === "long_pos" ? "long" : "short", mx, my);
          return;
        }

        if (!this.drawMode) {
          const tlHit = this._hitTestTrendline(mx, my);
          if (tlHit) {
            const sel = this.trendlines.find((l) => l.id === tlHit.id);
            if (sel) {
              this.selectedTrendlineId = sel.id;
              this.selectedPositionId = null;
              this._onDrawingSelect({ ...sel });
              this._tlDrag = {
                active: true,
                id: sel.id,
                part: tlHit.part,
                startX: mx,
                startY: my,
                orig: { ...sel },
              };
              this.canvas.style.cursor = "grabbing";
              this.render();
              return;
            }
          }
          const posHit = this._hitTestPositionDrawing(mx, my);
          if (posHit) {
            const sel = this.positionDrawings.find((p) => p.id === posHit.id);
            if (sel) {
              this.selectedPositionId = sel.id;
              this.selectedTrendlineId = null;
              this._onDrawingSelect({ kind: "position", ...sel });
              this._posDrag = {
                active: true,
                id: sel.id,
                part: posHit.part,
                startX: mx,
                startY: my,
                orig: { ...sel },
              };
              this.canvas.style.cursor = posHit.part === "body" ? "grabbing" : (posHit.part === "left" || posHit.part === "right") ? "ew-resize" : "ns-resize";
              this.render();
              return;
            }
          }
          if (this.selectedTrendlineId || this.selectedPositionId) {
            this.selectedTrendlineId = null;
            this.selectedPositionId = null;
            this._onDrawingSelect(null);
            this.render();
          }
        }

        this.drag.active = true;
        this.drag.startX = e.clientX;
        this.drag.startY = e.clientY;
        this.drag.startViewStart = this.viewStart;
        this.drag.startYOffset = this.yOffset;
      });

      this.canvas.addEventListener("dblclick", (e) => {
        const rect = this.canvas.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        if (this._isOnPriceAxis(mx, my)) {
          this.resetYScale();
        }
      });

      window.addEventListener("mouseup", () => {
        if (this._lineDrag.active && this._lineDrag.line) {
          const dragged = this._lineDrag.line;
          const finalPrice = this._lineDrag.newPrice;
          this._lineDrag = { active: false, line: null, newPrice: null };
          this.canvas.style.cursor = "crosshair";
          if (finalPrice && isFinite(finalPrice) && finalPrice > 0 && Math.abs(finalPrice - dragged.price) > 1e-8) {
            this.onLineDragged(dragged, finalPrice);
          }
          this.render();
        }
        if (this._draftLine && this._draftLine.dragged) {
          this._commitDraftLine();
        }
        if (this._tlDrag.active) {
          this._tlDrag.active = false;
          this._tlDrag.id = null;
          this._tlDrag.part = null;
          this._tlDrag.orig = null;
          this.canvas.style.cursor = "crosshair";
          this._onDrawingsChange(this.getTrendlines(), this.selectedTrendlineId);
          this.render();
        }
        if (this._posDrag.active) {
          this._posDrag.active = false;
          this._posDrag.id = null;
          this._posDrag.part = null;
          this._posDrag.orig = null;
          this.canvas.style.cursor = "crosshair";
          this._onPositionDrawingsChange(this.getPositionDrawings(), this.selectedPositionId);
          this.render();
        }
        this._yAxisDrag.active = false;
        this._xAxisDrag.active = false;
        this.drag.active = false;
      });

      this.canvas.addEventListener("mouseleave", () => {
        if (!this._lineDrag.active && !this._yAxisDrag.active && !this._xAxisDrag.active && !this._tlDrag.active && !this._posDrag.active) {
          this.mouse.inside = false;
          this._hoveredLine = null;
          this.hoveredTrendline = null;
          this.hoveredPosition = null;
          this._hoverPriceAxis = false;
          this._hoverTimeAxis = false;
          this.render();
        }
      });

      this.canvas.addEventListener(
        "wheel",
        (e) => {
          e.preventDefault();
          const rect = this.canvas.getBoundingClientRect();
          const mx = e.clientX - rect.left;
          const my = e.clientY - rect.top;

          // Normalize wheel deltas across trackpads (small px deltas) and mouse wheels (large steps)
          const unitScale = e.deltaMode === 1 ? 22 : e.deltaMode === 2 ? 120 : 1;
          const dx = Math.max(-55, Math.min(55, e.deltaX * unitScale));
          const dy = Math.max(-55, Math.min(55, e.deltaY * unitScale));

          // 1. Scroll while hovering the bottom Date/Time axis -> Smooth Horizontal Scroll through Dates/Times
          if (this._isOnTimeAxis(mx, my)) {
            const raw = Math.abs(dx) > Math.abs(dy) ? dx : dy;
            const bars = (raw / Math.max(this._plot.plotW, 320)) * this.viewCount * 0.55;
            this.scrollHorizontal(bars);
            return;
          }

          // 2. Trackpad horizontal swipe anywhere on the chart -> Smooth Horizontal Scroll through Dates/Times
          if (Math.abs(dx) > Math.abs(dy) && Math.abs(dx) > 1.5) {
            const bars = (dx / Math.max(this._plot.plotW, 320)) * this.viewCount * 0.55;
            this.scrollHorizontal(bars);
            return;
          }

          // 3. Scroll on right price axis OR Shift/Alt+Scroll anywhere -> Smooth Vertical Scale Expand/Decrease
          if (this._isOnPriceAxis(mx, my) || e.shiftKey || e.altKey) {
            const factorY = Math.exp(dy * 0.0020);
            this.zoomY(factorY);
          } else {
            // 4. Smooth proportional Horizontal Zoom In / Out
            const factorX = Math.exp(dy * 0.0022);
            this.zoom(factorX);
          }
        },
        { passive: false }
      );
    }

    render() {
      const ctx = this.ctx;
      const dpr = DPR();
      const W = this.width || 600;
      const H = this.height || 300;

      ctx.save();
      ctx.scale(dpr, dpr);

      ctx.fillStyle = "#0c0f15";
      ctx.fillRect(0, 0, W, H);

      const padL = 8;
      const padR = 84;
      const padT = 14;
      const padB = 24;
      const plotW = W - padL - padR;
      const plotH = H - padT - padB;
      const timeAxisY = padT + plotH;

      if (!this.candles.length) {
        ctx.fillStyle = "#8da2bc";
        ctx.font = "11px 'IBM Plex Mono', monospace";
        ctx.fillText("AWAITING LIVE DELTA EXCHANGE INDIA CANDLES...", padL + 16, padT + 28);
        ctx.restore();
        return;
      }

      const n = this.candles.length;
      const iStart = Math.max(0, Math.floor(this.viewStart));
      const iEnd = Math.min(n - 1, Math.ceil(this.viewStart + this.viewCount));

      // Compute visible price range (include pattern levels + active positions/orders TP/SL)
      let pMin = Infinity;
      let pMax = -Infinity;
      let vMax = 0;

      for (let i = iStart; i <= iEnd; i++) {
        const c = this.candles[i];
        if (c.low < pMin) pMin = c.low;
        if (c.high > pMax) pMax = c.high;
        if (c.volume > vMax) vMax = c.volume;
      }

      const baseMid = (pMin + pMax) / 2;
      const baseRange = Math.max(pMax - pMin, pMax * 0.006);
      const includePrice = (ex) => {
        if (typeof ex === "number" && isFinite(ex) && ex > 0 && Math.abs(ex - baseMid) < baseRange * 2.5) {
          if (ex < pMin) pMin = ex;
          if (ex > pMax) pMax = ex;
        }
      };

      const toDraw = this._patternsToDraw();
      const selInDraw =
        this.selectedPattern && toDraw.some((p) => p.id === this.selectedPattern.id)
          ? this.selectedPattern
          : null;

      if (selInDraw) {
        const lv = selInDraw.levels || {};
        const zone = selInDraw.zone || {};
        const sfc = selInDraw.sfc || {};
        const brk = selInDraw.breakout || {};
        [lv.entry, lv.stop, lv.t1, lv.t2, zone.upper, zone.lower, sfc.base_high, sfc.base_low, brk.range_high, brk.range_low].forEach(includePrice);
      }
      if (this.showTradeOverlays) {
        for (const pos of this.positions) {
          [pos.entry_price, pos.take_profit, pos.stop_loss].forEach(includePrice);
        }
        for (const ord of this.openOrders) {
          [ord.limit_price, ord.stop_price, ord.take_profit, ord.stop_loss].forEach(includePrice);
        }
      }

      if (!isFinite(pMin) || !isFinite(pMax) || pMax <= pMin) {
        pMin = this.candles[n - 1].close * 0.99;
        pMax = this.candles[n - 1].close * 1.01;
      }
      const pPad = (pMax - pMin) * 0.09;
      pMin -= pPad;
      pMax += pPad;

      // Apply manual vertical price-scale zoom & offset alignment
      if (!this.yAuto) {
        const mid = (pMin + pMax) / 2 + this.yOffset;
        const half = ((pMax - pMin) / 2) * this.yScale;
        pMin = mid - half;
        pMax = mid + half;
      }

      // Freeze Y scale while actively dragging a TP/SL line or trendline so it doesn't jump under the cursor
      if ((this._lineDrag.active || this._tlDrag.active) && this._plot.pMax > this._plot.pMin) {
        pMin = this._plot.pMin;
        pMax = this._plot.pMax;
      } else {
        this._plot = { padL, padR, padT, padB, plotW, plotH, pMin, pMax, timeAxisY };
      }

      const xForBar = (idx) => padL + ((idx - this.viewStart) / this.viewCount) * plotW;
      const yForPrice = (px) => padT + ((pMax - px) / (pMax - pMin)) * plotH;
      const barStep = plotW / this.viewCount;
      const candleW = Math.max(1.5, Math.min(12, barStep * 0.68));

      // Subtle highlight on right price axis when hovered/dragged to indicate vertical scroll/drag scale
      if (this._hoverPriceAxis || this._yAxisDrag.active) {
        ctx.fillStyle = "rgba(255, 159, 28, 0.09)";
        ctx.fillRect(W - padR + 1, padT, padR - 1, plotH);
      }

      // Grid lines (calm carbon-slate)
      ctx.strokeStyle = "rgba(148, 163, 184, 0.08)";
      ctx.lineWidth = 1;
      const yTicks = 6;
      ctx.font = "10px 'IBM Plex Mono', monospace";
      for (let t = 0; t <= yTicks; t++) {
        const y = padT + (plotH * t) / yTicks;
        const price = pMax - ((pMax - pMin) * t) / yTicks;
        ctx.beginPath();
        ctx.moveTo(padL, Math.round(y) + 0.5);
        ctx.lineTo(W - padR, Math.round(y) + 0.5);
        ctx.stroke();

        ctx.fillStyle = (this._hoverPriceAxis || this._yAxisDrag.active) ? "#e2a93b" : "#7b8a9e";
        ctx.textAlign = "left";
        ctx.fillText(formatPrice(price), W - padR + 5, y + 3);
      }

      // Subtle highlight on bottom date/time axis when hovered/dragged to indicate horizontal time scroll
      if (this._hoverTimeAxis || this._xAxisDrag.active) {
        ctx.fillStyle = "rgba(226, 169, 59, 0.1)";
        ctx.fillRect(padL, timeAxisY + 1, plotW, padB - 1);
      }

      // Pixel-aware X-axis timestamp spacing so labels never overlap at any width
      const minLabelPx = 98;
      const xStepBars = Math.max(1, Math.ceil((minLabelPx / Math.max(plotW, 100)) * this.viewCount));
      for (let i = Math.max(0, Math.ceil(iStart / xStepBars) * xStepBars); i <= iEnd; i += xStepBars) {
        const x = Math.round(xForBar(i)) + 0.5;
        ctx.beginPath();
        ctx.moveTo(x, padT);
        ctx.lineTo(x, padT + plotH);
        ctx.stroke();

        ctx.fillStyle = (this._hoverTimeAxis || this._xAxisDrag.active) ? "#e2a93b" : "#7b8a9e";
        ctx.textAlign = "center";
        ctx.fillText(formatBarTime(this.candles[i].time), x, H - 7);
      }

      // Axes
      ctx.strokeStyle = "rgba(148, 163, 184, 0.16)";
      ctx.beginPath();
      ctx.moveTo(W - padR + 0.5, padT);
      ctx.lineTo(W - padR + 0.5, padT + plotH);
      ctx.moveTo(padL, padT + plotH + 0.5);
      ctx.lineTo(W - padR, padT + plotH + 0.5);
      ctx.stroke();

      // Clip plotting area
      ctx.save();
      ctx.beginPath();
      ctx.rect(padL, padT, plotW, plotH);
      ctx.clip();

      // Volume histogram
      const volH = plotH * 0.14;
      if (vMax > 0) {
        for (let i = iStart; i <= iEnd; i++) {
          const c = this.candles[i];
          const x = xForBar(i);
          const vh = (c.volume / vMax) * volH;
          ctx.fillStyle = c.close >= c.open ? "rgba(34, 197, 139, 0.14)" : "rgba(239, 91, 103, 0.14)";
          ctx.fillRect(x - candleW / 2, padT + plotH - vh, candleW, vh);
        }
      }

      // Draw translucent Supertrend, VWAP band fills & Volume Profile behind candlesticks
      this._drawSupertrendFills(ctx, iStart, iEnd, xForBar, yForPrice);
      this._drawVwapFills(ctx, iStart, iEnd, xForBar, yForPrice);
      this._drawVolumeProfiles(ctx, iStart, iEnd, padL, plotW, padT, plotH, yForPrice);

      // Candlesticks
      for (let i = iStart; i <= iEnd; i++) {
        const c = this.candles[i];
        const x = xForBar(i);
        const yO = yForPrice(c.open);
        const yC = yForPrice(c.close);
        const yH = yForPrice(c.high);
        const yL = yForPrice(c.low);
        const up = c.close >= c.open;
        const col = up ? "#34d399" : "#f87171";

        ctx.strokeStyle = col;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(Math.round(x) + 0.5, yH);
        ctx.lineTo(Math.round(x) + 0.5, yL);
        ctx.stroke();

        const top = Math.min(yO, yC);
        const bodyH = Math.max(1.2, Math.abs(yC - yO));
        ctx.fillStyle = col;
        ctx.fillRect(x - candleW / 2, top, candleW, bodyH);
      }

      // Draw user fx IND overlays (Moving Averages, Supertrend & VWAP)
      this._drawMovingAverages(ctx, iStart, iEnd, xForBar, yForPrice);
      this._drawSupertrendLines(ctx, iStart, iEnd, xForBar, yForPrice, padT, plotH);
      this._drawVwapLines(ctx, iStart, iEnd, xForBar, yForPrice);

      // Draw Patterns (SFC 3 Base or N-Bar Breakout)
      for (const pat of toDraw) {
        const isSel = !!(selInDraw && pat.id === selInDraw.id);
        this._drawPattern(ctx, pat, xForBar, yForPrice, padL, plotW, isSel, barStep, candleW);
      }

      // Draw User Long/Short Position Risk-Reward Boxes & Trendlines
      this._drawPositionDrawings(ctx, xForBar, yForPrice, padL, plotW, padT, plotH);
      this._drawTrendlines(ctx, xForBar, yForPrice);

      // Reset interactive draggable handles & close buttons list for this frame
      this._interactiveLines = [];
      this._closeButtons = [];

      // Draw Active Positions & Open Orders on Chart
      if (this.showTradeOverlays) {
        this._drawPositionsAndOrders(ctx, padL, plotW, padT, plotH, yForPrice);
      }

      // Live current price dashed line
      const lastC = this.candles[n - 1];
      const yLast = yForPrice(lastC.close);
      const lastUp = lastC.close >= lastC.open;
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = lastUp ? "rgba(0, 230, 118, 0.65)" : "rgba(255, 59, 48, 0.65)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, yLast);
      ctx.lineTo(padL + plotW, yLast);
      ctx.stroke();
      ctx.restore();

      ctx.restore(); // end clip

      // Right-axis Entry / SL / Target pills ONLY when a LIVE or FORMING setup is actively displayed
      const isLiveOrForming = (p) => p && (p.category === "live" || p.category === "in_process");
      const rightAxisPat =
        (selInDraw && isLiveOrForming(selInDraw) ? selInDraw : null) ||
        (this.overlayMode === "live" || this.overlayMode === "forming"
          ? toDraw.find((p) => isLiveOrForming(p)) || null
          : null);
      if (rightAxisPat) {
        const lv = rightAxisPat.levels || {};
        const isSfc = rightAxisPat.model === "sfc3";
        const entTag = isSfc ? "ENT" : "PAT";
        const slTag = isSfc ? "SL" : "PSL";
        const usedAxisYs = [];
        this._drawAxisPill(ctx, W - padR, yForPrice, lv.t2, "T2", "#008744", "#fff", padT, padT + plotH, usedAxisYs);
        this._drawAxisPill(ctx, W - padR, yForPrice, lv.t1, "T1", "#00b85c", "#000", padT, padT + plotH, usedAxisYs);
        this._drawAxisPill(ctx, W - padR, yForPrice, lv.entry, entTag, "#b36b00", "#fff", padT, padT + plotH, usedAxisYs);
        this._drawAxisPill(ctx, W - padR, yForPrice, lv.stop, slTag, "#9e1c15", "#fff", padT, padT + plotH, usedAxisYs);
      }

      // Right-axis pills for Active Positions & Open Orders (matching TradingView/Delta colors)
      if (this.showTradeOverlays) {
        for (const pos of this.positions) {
          if ((pos.status || "OPEN").toUpperCase() === "CLOSED") continue;
          if (!Math.abs(Number(pos.contracts ?? pos.size ?? 0))) continue;
          const isLong = pos.side === "buy";
          this._drawAxisPill(ctx, W - padR, yForPrice, pos.entry_price, "", isLong ? "#2962ff" : "#e53935", "#fff", padT, padT + plotH);
          const tpPx = this._effectivePrice("pos_tp", pos.id, pos.take_profit);
          const slPx = this._effectivePrice("pos_sl", pos.id, pos.stop_loss);
          if (tpPx) this._drawAxisPill(ctx, W - padR, yForPrice, tpPx, "", "#089981", "#fff", padT, padT + plotH);
          if (slPx) this._drawAxisPill(ctx, W - padR, yForPrice, slPx, "", "#ff9800", "#000", padT, padT + plotH);
        }
        for (const ord of this.openOrders) {
          const st = (ord.state || "open").toLowerCase();
          if (st !== "open" && st !== "pending") continue;
          if (ord.unfilled_size !== undefined && Number(ord.unfilled_size) <= 0) continue;
          const limPx = this._effectivePrice("ord_limit", ord.id, ord.limit_price || ord.stop_price);
          const tpPx = this._effectivePrice("ord_tp", ord.id, ord.take_profit);
          const slPx = this._effectivePrice("ord_sl", ord.id, ord.stop_loss);
          if (limPx) this._drawAxisPill(ctx, W - padR, yForPrice, limPx, "", "#2962ff", "#fff", padT, padT + plotH);
          if (tpPx) this._drawAxisPill(ctx, W - padR, yForPrice, tpPx, "", "#089981", "#fff", padT, padT + plotH);
          if (slPx) this._drawAxisPill(ctx, W - padR, yForPrice, slPx, "", "#ff9800", "#000", padT, padT + plotH);
        }
      }

      // Right-axis pills for Selected Long/Short Position Drawing
      if (this.selectedPositionId) {
        const selPos = this.positionDrawings.find((p) => p.id === this.selectedPositionId);
        if (selPos) {
          const usedPosYs = [];
          this._drawAxisPill(ctx, W - padR, yForPrice, selPos.target, "TP", "#22c58b", "#04140e", padT, padT + plotH, usedPosYs);
          this._drawAxisPill(ctx, W - padR, yForPrice, selPos.entry, selPos.side === "short" ? "S" : "L", "#475569", "#f8fafc", padT, padT + plotH, usedPosYs);
          this._drawAxisPill(ctx, W - padR, yForPrice, selPos.stop, "SL", "#ef5b67", "#fff", padT, padT + plotH, usedPosYs);
        }
      }

      // Right-axis live price pill + attached candle-close countdown timer directly below it
      this._drawLivePriceWithCountdown(
        ctx,
        W - padR,
        yForPrice,
        lastC,
        lastUp,
        padT,
        padT + plotH
      );

      // Crosshair & Hover Candle Tracking
      let hudCandle = this.candles[n - 1];
      let hudBarIdx = n - 1;
      const hoverInPrice = this.mouse.y >= padT && this.mouse.y <= padT + plotH;
      if (
        this.mouse.inside &&
        !this._lineDrag.active &&
        this.mouse.x >= padL &&
        this.mouse.x <= padL + plotW &&
        hoverInPrice
      ) {
        const barIdx = Math.round(this.viewStart + ((this.mouse.x - padL) / plotW) * this.viewCount);
        const clamped = Math.max(0, Math.min(n - 1, barIdx));
        const cx = xForBar(clamped);

        ctx.save();
        ctx.setLineDash([4, 4]);
        ctx.strokeStyle = "rgba(255, 159, 28, 0.4)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(cx, padT);
        ctx.lineTo(cx, padT + plotH);
        if (hoverInPrice) {
          ctx.moveTo(padL, this.mouse.y);
          ctx.lineTo(padL + plotW, this.mouse.y);
        }
        ctx.stroke();
        ctx.restore();

        if (hoverInPrice) {
          const hoverPrice = pMax - ((this.mouse.y - padT) / plotH) * (pMax - pMin);
          ctx.fillStyle = "#1d2838";
          ctx.fillRect(W - padR + 1, this.mouse.y - 8, padR - 2, 16);
          ctx.fillStyle = "#ff9f1c";
          ctx.font = "10px 'IBM Plex Mono', monospace";
          ctx.textAlign = "left";
          ctx.fillText(formatPrice(hoverPrice), W - padR + 5, this.mouse.y + 3);
        }

        hudCandle = this.candles[clamped];
        hudBarIdx = clamped;
      }
      this.onHoverCandle(hudCandle);

      // Draw crisp OHLC & Time HUD directly on the chart's top-left corner
      if (hudCandle) {
        this._drawTopLeftOhlcHud(ctx, hudCandle, padL + 6, padT + 4, plotW - 12);
      }
      // Draw user fx IND pills directly below OHLC HUD
      this._ensureMaCache();
      this._ensureStCache();
      this._ensureVwapCache();
      const hasVisVp = this.volumeProfiles.some((v) => v.visible !== false);
      if (this._maCache.length || this._stCache.length || this._vwapCache.length || hasVisVp) {
        this._drawMaLegend(ctx, hudBarIdx, padL + 6, padT + 22, plotW - 12);
      }

      ctx.restore();
      this.onViewportChange(this.getViewportInfo());
    }

    _drawTopLeftOhlcHud(ctx, c, x, y, maxW) {
      if (!c) return;
      const dt = new Date(c.time * 1000).toISOString().replace("T", " ").slice(0, 16) + " UTC";
      const up = c.close >= c.open;
      const valCol = up ? "#00e676" : "#ff3b30";
      const chgPct = c.open > 0 ? ((c.close - c.open) / c.open) * 100 : 0;
      const chgStr = `${chgPct >= 0 ? "+" : ""}${chgPct.toFixed(2)}%`;

      const parts = [
        { txt: dt + "  ", col: "#9ab0c9" },
        { txt: "O:", col: "#6e8098" },
        { txt: formatPrice(c.open) + " ", col: valCol },
        { txt: "H:", col: "#6e8098" },
        { txt: formatPrice(c.high) + " ", col: valCol },
        { txt: "L:", col: "#6e8098" },
        { txt: formatPrice(c.low) + " ", col: valCol },
        { txt: "C:", col: "#6e8098" },
        { txt: formatPrice(c.close) + " ", col: valCol },
        { txt: `(${chgStr}) `, col: valCol },
        { txt: "V:", col: "#6e8098" },
        { txt: formatCompactVol(c.volume), col: "#ff9f1c" },
      ];

      ctx.save();
      ctx.font = "600 10px 'IBM Plex Mono', monospace";
      let totalW = 12;
      for (const p of parts) totalW += ctx.measureText(p.txt).width;

      const boxW = Math.min(maxW, Math.ceil(totalW));
      const boxH = 18;

      ctx.fillStyle = "rgba(18, 28, 42, 0.88)";
      ctx.fillRect(x, y, boxW, boxH);
      ctx.strokeStyle = "rgba(60, 82, 112, 0.85)";
      ctx.lineWidth = 1;
      ctx.strokeRect(x + 0.5, y + 0.5, boxW - 1, boxH - 1);

      ctx.beginPath();
      ctx.rect(x + 2, y, boxW - 4, boxH);
      ctx.clip();

      let curX = x + 6;
      const midY = y + boxH / 2 + 0.5;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      for (const p of parts) {
        ctx.fillStyle = p.col;
        ctx.fillText(p.txt, curX, midY);
        curX += ctx.measureText(p.txt).width;
      }
      ctx.restore();
    }

    _effectivePrice(kind, id, fallback) {
      if (
        this._lineDrag.active &&
        this._lineDrag.line &&
        this._lineDrag.line.kind === kind &&
        String(this._lineDrag.line.id) === String(id)
      ) {
        return this._lineDrag.newPrice;
      }
      return fallback;
    }

    _drawPositionsAndOrders(ctx, padL, plotW, padT, plotH, yForPrice) {
      const x1 = padL;
      const x2 = padL + plotW;
      const pillRightMargin = 54; // Clean gap before right price axis, matching TradingView/Delta layout

      // 1. Active OPEN Positions ONLY (TradingView / Delta segmented pill style)
      for (const pos of this.positions) {
        if ((pos.status || "OPEN").toUpperCase() === "CLOSED") continue;
        const contracts = Math.abs(Number(pos.contracts ?? pos.size ?? 0));
        if (!contracts) continue;
        const isLong = pos.side === "buy";
        const entryPx = Number(pos.entry_price);
        if (!entryPx || !isFinite(entryPx)) continue;

        const signedUnderlying = Number(
          pos.size_underlying || (isLong ? 1 : -1) * contracts * Number(pos.contract_value || 1)
        );
        const qtyText = String(contracts);
        const posAccent = isLong ? "#2962ff" : "#e53935";
        const upnl = Number(pos.unrealized_pnl_usd || 0);
        const upnlText = formatSignedUsd(upnl);
        const upnlColor = upnl >= 0 ? "#00c896" : "#f23645";

        // Position Entry Line + Solid-Qty Segmented Pill: [ 100 | − 1.41 USD | × ]
        this._drawSegmentedTradeLine(ctx, {
          kind: "pos_entry",
          id: pos.id,
          item: pos,
          price: entryPx,
          origPrice: entryPx,
          draggable: false,
          x1,
          x2,
          pillRight: x2 - pillRightMargin,
          yForPrice,
          lineColor: posAccent,
          borderColor: posAccent,
          qtyText,
          qtyBg: posAccent,
          qtyColor: "#ffffff",
          midText: upnlText,
          midColor: upnlColor,
          closeColor: posAccent,
        });

        // Take Profit (TP) Draggable Line + Green Outlined Segmented Pill: [ 100 | + 2.62 USD | × ]
        const tpPx = this._effectivePrice("pos_tp", pos.id, pos.take_profit);
        if (tpPx && isFinite(tpPx)) {
          const estTpPnl = (tpPx - entryPx) * signedUnderlying;
          this._drawSegmentedTradeLine(ctx, {
            kind: "pos_tp",
            id: pos.id,
            item: pos,
            price: tpPx,
            origPrice: pos.take_profit,
            draggable: true,
            x1,
            x2,
            pillRight: x2 - pillRightMargin,
            yForPrice,
            lineColor: "#089981",
            borderColor: "#089981",
            qtyText,
            qtyBg: "#0a0e15",
            qtyColor: "#00c896",
            midText: formatSignedUsd(estTpPnl),
            midColor: "#00c896",
            closeColor: "#00c896",
          });
        }

        // Stop Loss (SL) Draggable Line + Orange Outlined Segmented Pill: [ 100 | − 3.89 USD | × ]
        const slPx = this._effectivePrice("pos_sl", pos.id, pos.stop_loss);
        if (slPx && isFinite(slPx)) {
          const estSlPnl = (slPx - entryPx) * signedUnderlying;
          this._drawSegmentedTradeLine(ctx, {
            kind: "pos_sl",
            id: pos.id,
            item: pos,
            price: slPx,
            origPrice: pos.stop_loss,
            draggable: true,
            x1,
            x2,
            pillRight: x2 - pillRightMargin,
            yForPrice,
            lineColor: "#ff9800",
            borderColor: "#ff9800",
            qtyText,
            qtyBg: "#0a0e15",
            qtyColor: "#ff9800",
            midText: formatSignedUsd(estSlPnl),
            midColor: "#ff9800",
            closeColor: "#ff9800",
          });
        }
      }

      // 2. STRICTLY PENDING / UNFILLED Orders ONLY (Segmented Pill Style)
      for (const ord of this.openOrders) {
        const st = (ord.state || "open").toLowerCase();
        if (st !== "open" && st !== "pending") continue;
        if (ord.unfilled_size !== undefined && Number(ord.unfilled_size) <= 0) continue;

        const isBuy = ord.side === "buy";
        const qtyNum = Math.abs(Number(ord.unfilled_size || ord.size || 0));
        const qtyText = String(qtyNum);
        const ordColor = isBuy ? "#2962ff" : "#e53935";
        const limPx = this._effectivePrice("ord_limit", ord.id, ord.limit_price || ord.stop_price);
        const cv = this._inferContractValue(ord.symbol);
        const signedU = (isBuy ? 1 : -1) * qtyNum * cv;

        if (limPx && isFinite(limPx)) {
          const sideLbl = isBuy ? "BUY LMT" : "SELL LMT";
          this._drawSegmentedTradeLine(ctx, {
            kind: "ord_limit",
            id: ord.id,
            item: ord,
            price: limPx,
            origPrice: ord.limit_price || ord.stop_price,
            draggable: true,
            dashed: [5, 3],
            x1,
            x2,
            pillRight: x2 - pillRightMargin,
            yForPrice,
            lineColor: ordColor,
            borderColor: ordColor,
            qtyText,
            qtyBg: "#0a0e15",
            qtyColor: isBuy ? "#4d88ff" : "#ff5252",
            midText: `${sideLbl} ${formatPrice(limPx)}`,
            midColor: isBuy ? "#82b1ff" : "#ff8a80",
            closeColor: ordColor,
          });
        }

        const otpPx = this._effectivePrice("ord_tp", ord.id, ord.take_profit);
        if (otpPx && isFinite(otpPx)) {
          const estPnl = limPx ? (otpPx - limPx) * signedU : null;
          this._drawSegmentedTradeLine(ctx, {
            kind: "ord_tp",
            id: ord.id,
            item: ord,
            price: otpPx,
            origPrice: ord.take_profit,
            draggable: true,
            dashed: [4, 3],
            x1,
            x2,
            pillRight: x2 - pillRightMargin,
            yForPrice,
            lineColor: "#089981",
            borderColor: "#089981",
            qtyText,
            qtyBg: "#0a0e15",
            qtyColor: "#00c896",
            midText: estPnl !== null ? formatSignedUsd(estPnl) : `TP ${formatPrice(otpPx)}`,
            midColor: "#00c896",
            closeColor: "#00c896",
          });
        }

        const oslPx = this._effectivePrice("ord_sl", ord.id, ord.stop_loss);
        if (oslPx && isFinite(oslPx)) {
          const estPnl = limPx ? (oslPx - limPx) * signedU : null;
          this._drawSegmentedTradeLine(ctx, {
            kind: "ord_sl",
            id: ord.id,
            item: ord,
            price: oslPx,
            origPrice: ord.stop_loss,
            draggable: true,
            dashed: [4, 3],
            x1,
            x2,
            pillRight: x2 - pillRightMargin,
            yForPrice,
            lineColor: "#ff9800",
            borderColor: "#ff9800",
            qtyText,
            qtyBg: "#0a0e15",
            qtyColor: "#ff9800",
            midText: estPnl !== null ? formatSignedUsd(estPnl) : `SL ${formatPrice(oslPx)}`,
            midColor: "#ff9800",
            closeColor: "#ff9800",
          });
        }
      }
    }

    _inferContractValue(sym) {
      const s = (sym || "").toUpperCase();
      if (s.startsWith("BTC")) return 0.001;
      if (s.startsWith("ETH")) return 0.01;
      return 1.0;
    }

    _drawSegmentedTradeLine(ctx, opts) {
      const y = Math.round(opts.yForPrice(opts.price)) + 0.5;
      const isDragging =
        this._lineDrag.active &&
        this._lineDrag.line &&
        this._lineDrag.line.kind === opts.kind &&
        String(this._lineDrag.line.id) === String(opts.id);
      const isHover =
        !isDragging &&
        this._hoveredLine &&
        this._hoveredLine.kind === opts.kind &&
        String(this._hoveredLine.id) === String(opts.id);
      const isCloseHover =
        this._hoveredClose &&
        this._hoveredClose.kind === opts.kind &&
        String(this._hoveredClose.id) === String(opts.id);

      if (opts.draggable) {
        this._interactiveLines.push({
          kind: opts.kind,
          id: opts.id,
          item: opts.item,
          y,
          price: opts.origPrice,
          color: opts.lineColor,
        });
      }

      // Measure segmented pill widths
      ctx.save();
      ctx.font = "600 11px 'IBM Plex Mono', monospace";
      const qtyW = Math.max(38, Math.ceil(ctx.measureText(opts.qtyText).width) + 16);
      const midW = Math.max(96, Math.ceil(ctx.measureText(opts.midText).width) + 20);
      const closeW = 26;
      const totalW = qtyW + midW + closeW;
      const pillH = 22;
      const r = 4;

      const pillX = Math.max(opts.x1 + 8, opts.pillRight - totalW);
      const pillY = Math.round(y - pillH / 2);

      // Register clickable × button hit box
      this._closeButtons.push({
        kind: opts.kind,
        id: opts.id,
        item: opts.item,
        x: pillX + qtyW + midW,
        y: pillY,
        w: closeW,
        h: pillH,
        color: opts.closeColor,
      });

      // 1. Horizontal line entering left of pill and continuing right of pill
      ctx.save();
      if (opts.dashed) ctx.setLineDash(opts.dashed);
      ctx.strokeStyle = opts.lineColor;
      ctx.lineWidth = isDragging ? 2.2 : isHover ? 1.8 : 1.3;
      if (isDragging || isHover) {
        ctx.shadowColor = opts.lineColor;
        ctx.shadowBlur = 7;
      }
      ctx.beginPath();
      ctx.moveTo(opts.x1, y);
      ctx.lineTo(pillX, y);
      ctx.moveTo(pillX + totalW, y);
      ctx.lineTo(opts.x2, y);
      ctx.stroke();
      ctx.restore();

      // 2. Pill Outer Rounded Background
      ctx.save();
      if (isDragging || isHover) {
        ctx.shadowColor = opts.borderColor;
        ctx.shadowBlur = 8;
      }
      drawRoundedRectPath(ctx, pillX, pillY, totalW, pillH, r);
      ctx.fillStyle = "#0a0e15";
      ctx.fill();
      ctx.restore();

      // 3. Left Quantity Segment Fill (solid for active positions, dark for TP/SL/Orders)
      ctx.save();
      drawRoundedRectPath(ctx, pillX, pillY, totalW, pillH, r);
      ctx.clip();

      ctx.fillStyle = opts.qtyBg;
      ctx.fillRect(pillX, pillY, qtyW, pillH);

      // Highlight × box on hover
      if (isCloseHover) {
        ctx.fillStyle = "rgba(255, 255, 255, 0.14)";
        ctx.fillRect(pillX + qtyW + midW, pillY, closeW, pillH);
      }

      // Internal vertical hairline dividers
      ctx.strokeStyle = "rgba(255, 255, 255, 0.18)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(pillX + qtyW + 0.5, pillY);
      ctx.lineTo(pillX + qtyW + 0.5, pillY + pillH);
      ctx.moveTo(pillX + qtyW + midW + 0.5, pillY);
      ctx.lineTo(pillX + qtyW + midW + 0.5, pillY + pillH);
      ctx.stroke();
      ctx.restore();

      // 4. Pill Outer Border
      drawRoundedRectPath(ctx, pillX + 0.5, pillY + 0.5, totalW - 1, pillH - 1, r);
      ctx.strokeStyle = opts.borderColor;
      ctx.lineWidth = isDragging ? 2 : 1.3;
      ctx.stroke();

      // 5. Quantity Text
      ctx.fillStyle = opts.qtyColor;
      ctx.font = "600 11px 'IBM Plex Mono', monospace";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(opts.qtyText, pillX + qtyW / 2, pillY + pillH / 2 + 0.5);

      // 6. Middle PnL / Price Text
      ctx.fillStyle = opts.midColor;
      ctx.fillText(opts.midText, pillX + qtyW + midW / 2, pillY + pillH / 2 + 0.5);

      // 7. Crisp Vector × Close Icon
      const cx = pillX + qtyW + midW + closeW / 2;
      const cy = pillY + pillH / 2;
      const arm = 4;
      ctx.strokeStyle = isCloseHover ? "#ffffff" : opts.closeColor;
      ctx.lineWidth = 1.5;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(cx - arm, cy - arm);
      ctx.lineTo(cx + arm, cy + arm);
      ctx.moveTo(cx + arm, cy - arm);
      ctx.lineTo(cx - arm, cy + arm);
      ctx.stroke();

      ctx.restore();
    }

    _patternsToDraw() {
      const activeModel = this.activeModel || null;
      const matchesModel = (p) => !activeModel || !p || !p.model || p.model === activeModel;
      const pool = this.patterns.filter(matchesModel);
      const sel = this.selectedPattern && matchesModel(this.selectedPattern) ? this.selectedPattern : null;

      if (this.overlayMode === "selected") {
        return sel ? [sel] : [];
      }
      if (this.overlayMode === "live") {
        return pool.filter((p) => p.category === "live").slice(0, 15);
      }
      if (this.overlayMode === "forming") {
        return pool.filter((p) => p.category === "in_process").slice(0, 15);
      }
      if (this.overlayMode === "active") {
        const list = pool.filter((p) => p.category === "live" || p.category === "in_process");
        if (sel && !list.some((p) => p.id === sel.id)) {
          list.push(sel);
        }
        return list.slice(0, 15);
      }
      return pool.slice(0, 24);
    }

    _drawPattern(ctx, pat, xForBar, yForPrice, padL, plotW, isSelected, barStep = 8, candleW = 5) {
      const activeModel = this.activeModel || null;
      if (activeModel && pat.model && pat.model !== activeModel) return;
      if (pat.model === "sfc3" && pat.sfc) {
        this._drawSfcPattern(ctx, pat, xForBar, yForPrice, padL, plotW, isSelected, barStep, candleW);
        return;
      }
      if (pat.model === "breakout" && pat.breakout) {
        this._drawBreakoutPattern(ctx, pat, xForBar, yForPrice, padL, plotW, isSelected, barStep, candleW);
        return;
      }
    }

    _drawSfcPattern(ctx, pat, xForBar, yForPrice, padL, plotW, isSelected, barStep, candleW) {
      const sfc = pat.sfc;
      const lv = pat.levels || {};
      const ex = pat.execution || {};
      const c1 = sfc.c1;
      const c2 = sfc.c2;
      const c3 = sfc.c3;
      const c4 = sfc.c4;
      if (!c1 || !c2 || !c3) return;

      const isBull = !!pat.bull;
      const isForming = !!pat.is_incomplete;
      const accent = isForming ? "#38bdf8" : isBull ? "#10d984" : "#f44b55";
      const baseBorder = isForming ? "#38bdf8" : "#f5a623";
      const baseFill = isForming
        ? (isSelected ? "rgba(56, 189, 248, 0.14)" : "rgba(56, 189, 248, 0.06)")
        : (isSelected ? "rgba(245, 166, 35, 0.12)" : "rgba(245, 166, 35, 0.055)");

      const halfSlot = Math.max(candleW * 0.62, barStep * 0.48);
      const life = this._resolveSfcLifecycle(pat);
      const x1 = xForBar(c1.bar);
      const x2 = xForBar(c2.bar);
      const x3 = xForBar(c3.bar);
      const x4 = c4 ? xForBar(c4.bar) : xForBar(c3.bar + 1);
      const xEndBar = xForBar(Math.max(life.endBar, c4 ? c4.bar : c3.bar + 1));

      // Quick visibility cull (include full lifecycle box & right-extending lines)
      const setupLeftX = x1 - halfSlot;
      const setupRightX = xEndBar + halfSlot;
      if (!isSelected && (setupRightX < padL - 20 || setupLeftX > padL + plotW + 20)) return;
      if (isSelected && setupLeftX > padL + plotW + 40) return;

      // 0. FULL SETUP LIFECYCLE ENCLOSING BOX (START C1 -> END / EXIT BAR)
      // Computes tight vertical envelope across base candles + Entry / SL / Exit T1 (and T2 if reached/active)
      const envPrices = [sfc.base_high, sfc.base_low];
      if (c4) envPrices.push(c4.h, c4.l);
      if (typeof lv.entry === "number" && isFinite(lv.entry)) envPrices.push(lv.entry);
      if (typeof lv.stop === "number" && isFinite(lv.stop)) envPrices.push(lv.stop);
      if (typeof lv.t1 === "number" && isFinite(lv.t1)) envPrices.push(lv.t1);
      if (typeof lv.t2 === "number" && isFinite(lv.t2)) envPrices.push(lv.t2);

      const envHi = Math.max(...envPrices);
      const envLo = Math.min(...envPrices);
      const yEnvTop = yForPrice(envHi) - 8;
      const yEnvBot = yForPrice(envLo) + 8;
      const envW = Math.max(barStep * 4, setupRightX - setupLeftX);
      const envH = Math.max(24, yEnvBot - yEnvTop);

      ctx.save();
      drawRoundedRectPath(ctx, setupLeftX, yEnvTop, envW, envH, 5);
      ctx.fillStyle = isForming
        ? (isSelected ? "rgba(56, 189, 248, 0.05)" : "rgba(56, 189, 248, 0.025)")
        : isBull
        ? (isSelected ? "rgba(16, 217, 132, 0.055)" : "rgba(16, 217, 132, 0.025)")
        : (isSelected ? "rgba(244, 75, 85, 0.055)" : "rgba(244, 75, 85, 0.025)");
      ctx.fill();
      ctx.strokeStyle = isSelected ? accent : (isBull ? "rgba(16, 217, 132, 0.45)" : "rgba(244, 75, 85, 0.45)");
      ctx.lineWidth = isSelected ? 1.6 : 1.0;
      ctx.setLineDash(life.isClosed ? [] : [6, 4]);
      ctx.stroke();
      ctx.restore();

      // START & END boundary pills on top corners of the Setup Lifecycle Box
      if (isSelected) {
        const drawCornerPill = (px, py, txt, borderCol, textCol, alignRight = false) => {
          ctx.save();
          ctx.font = "bold 9px 'IBM Plex Mono', monospace";
          const pw = Math.ceil(ctx.measureText(txt).width) + 10;
          const ph = 15;
          let drawX = alignRight ? px - pw : px;
          drawX = Math.max(padL + 2, Math.min(padL + plotW - pw - 2, drawX));
          const drawY = Math.max(18, py - ph - 3);
          drawRoundedRectPath(ctx, drawX, drawY, pw, ph, 3);
          ctx.fillStyle = "rgba(10, 16, 26, 0.94)";
          ctx.fill();
          ctx.strokeStyle = borderCol;
          ctx.lineWidth = 1.1;
          ctx.stroke();
          ctx.fillStyle = textCol;
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(txt, drawX + pw / 2, drawY + ph / 2 + 0.5);
          ctx.restore();
          return pw;
        };

        const barsSpan = Math.max(1, life.endBar - life.startBar + 1);
        const startLbl = `START`;
        const endLbl = life.isClosed ? `END (${barsSpan}b)` : isForming ? `FORMING` : `LIVE (${barsSpan}b)`;
        const startW = drawCornerPill(setupLeftX, yEnvTop, startLbl, baseBorder, "#f5a623", false);
        const endAnchorX = Math.max(setupLeftX + startW + 8 + 70, setupRightX);
        drawCornerPill(endAnchorX, yEnvTop, endLbl, life.endColor, life.endColor, true);
      }

      const yBaseHi = yForPrice(sfc.base_high);
      const yBaseLo = yForPrice(sfc.base_low);
      const boxLeft = x1 - halfSlot;
      const boxRight = x3 + halfSlot;
      const boxTop = Math.min(yBaseHi, yBaseLo) - 3;
      const boxH = Math.max(10, Math.abs(yBaseLo - yBaseHi) + 6);

      // 1. Shaded 3-Candle Base Container (C1–C3) inside the Lifecycle Box
      ctx.save();
      drawRoundedRectPath(ctx, boxLeft, boxTop, boxRight - boxLeft, boxH, 4);
      ctx.fillStyle = baseFill;
      ctx.fill();
      ctx.strokeStyle = isSelected ? baseBorder : (isForming ? "rgba(56, 189, 248, 0.55)" : "rgba(245, 166, 35, 0.45)");
      ctx.lineWidth = isSelected ? 1.4 : 1.0;
      if (isForming) ctx.setLineDash([4, 3]);
      ctx.stroke();
      ctx.restore();

      // 2. Subtle vertical lane glow for Expansion Candle C4 (or dashed awaiting-C4 slot)
      const c4Left = x4 - halfSlot;
      const c4W = halfSlot * 2;
      ctx.save();
      if (c4) {
        const y4Hi = yForPrice(c4.h);
        const y4Lo = yForPrice(c4.l);
        drawRoundedRectPath(ctx, c4Left, Math.min(y4Hi, y4Lo) - 3, c4W, Math.max(10, Math.abs(y4Lo - y4Hi) + 6), 4);
        ctx.fillStyle = isBull
          ? (isSelected ? "rgba(16, 217, 132, 0.16)" : "rgba(16, 217, 132, 0.07)")
          : (isSelected ? "rgba(244, 75, 85, 0.16)" : "rgba(244, 75, 85, 0.07)");
        ctx.fill();
        ctx.strokeStyle = isSelected ? accent : (isBull ? "rgba(16, 217, 132, 0.5)" : "rgba(244, 75, 85, 0.5)");
        ctx.lineWidth = isSelected ? 1.4 : 1.0;
        ctx.stroke();
      } else if (isSelected) {
        ctx.setLineDash([4, 3]);
        drawRoundedRectPath(ctx, c4Left, boxTop, c4W, boxH, 4);
        ctx.fillStyle = "rgba(56, 189, 248, 0.08)";
        ctx.fill();
        ctx.strokeStyle = "rgba(56, 189, 248, 0.7)";
        ctx.lineWidth = 1.2;
        ctx.stroke();
      }
      ctx.restore();

      // 3. Clean 3-candle base subtle border only (no redundant inner label clutter)

      // 4. C2 Open Reference Line (C2 -> C3) + Clean SL Anchor Dot at C2 Low (Long) / C2 High (Short)
      const ySweepRef = yForPrice(sfc.sweep_ref);
      const ySweepExt = yForPrice(sfc.sweep_extreme);
      ctx.save();
      ctx.setLineDash([3, 2]);
      ctx.strokeStyle = isSelected ? "#ff9f1c" : "rgba(255, 159, 28, 0.55)";
      ctx.lineWidth = isSelected ? 1.3 : 1.0;
      ctx.beginPath();
      ctx.moveTo(x2 - halfSlot * 0.4, ySweepRef);
      ctx.lineTo(x3 + halfSlot * 0.5, ySweepRef);
      ctx.stroke();
      ctx.restore();

      // Clean glowing dot at Candle 2 SL anchor (C2 Low for Long, C2 High for Short)
      ctx.save();
      ctx.fillStyle = "#ff9f1c";
      ctx.beginPath();
      ctx.arc(x2, ySweepExt, isSelected ? 3.8 : 2.6, 0, Math.PI * 2);
      ctx.fill();
      if (isSelected) {
        ctx.strokeStyle = "#111a27";
        ctx.lineWidth = 1.2;
        ctx.stroke();
      }
      ctx.restore();

      // 5. Base Structure Breakout Line (resistance for Long / support for Short)
      if (isSelected && typeof sfc.breakout_level === "number") {
        const yBrk = Math.round(yForPrice(sfc.breakout_level)) + 0.5;
        const brkEnd = Math.min(padL + plotW, x4 + Math.max(barStep * 3, 24));
        ctx.save();
        ctx.setLineDash([5, 3]);
        ctx.strokeStyle = isForming ? "#38bdf8" : "rgba(226, 236, 248, 0.72)";
        ctx.lineWidth = 1.1;
        ctx.beginPath();
        ctx.moveTo(boxLeft, yBrk);
        ctx.lineTo(brkEnd, yBrk);
        ctx.stroke();
        ctx.restore();
      }

      // 6. Numbered Circle Badges (1, 2, 3, and 4 + Expansion Arrow)
      const drawStepBadge = (cx, cy, txt, bg, fg, border) => {
        ctx.save();
        const r = isSelected ? 7.5 : 5.5;
        ctx.fillStyle = bg;
        ctx.beginPath();
        ctx.arc(cx, cy, r, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = border;
        ctx.lineWidth = 1.3;
        ctx.stroke();
        ctx.fillStyle = fg;
        ctx.font = isSelected ? "bold 9.5px 'IBM Plex Mono', monospace" : "bold 8px 'IBM Plex Mono', monospace";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(txt, cx, cy + 0.5);
        ctx.restore();
      };

      if (isSelected || barStep >= 5) {
        const y1 = isBull ? yForPrice(c1.l) + 12 : yForPrice(c1.h) - 12;
        const y2 = isBull ? yForPrice(c2.h) - 12 : yForPrice(c2.l) + 12;
        const y3 = isBull ? yForPrice(c3.l) + 11 : yForPrice(c3.h) - 11;
        drawStepBadge(x1, y1, "1", "#162438", "#e2ecf8", baseBorder);
        drawStepBadge(x2, y2, "2", "#162438", "#e2ecf8", baseBorder);
        drawStepBadge(x3, y3, "3", "#362004", "#ffb84d", "#ff9f1c");

        if (c4) {
          const y4Tip = isBull ? yForPrice(c4.h) - 14 : yForPrice(c4.l) + 14;
          drawStepBadge(x4, y4Tip, "4", isBull ? "#05331d" : "#3a0b10", accent, accent);
          ctx.save();
          ctx.fillStyle = accent;
          const ay = isBull ? y4Tip - 11 : y4Tip + 11;
          ctx.beginPath();
          if (isBull) {
            ctx.moveTo(x4, ay - 6);
            ctx.lineTo(x4 - 5, ay + 2);
            ctx.lineTo(x4 + 5, ay + 2);
          } else {
            ctx.moveTo(x4, ay + 6);
            ctx.lineTo(x4 - 5, ay - 2);
            ctx.lineTo(x4 + 5, ay - 2);
          }
          ctx.closePath();
          ctx.fill();
          ctx.restore();
        } else if (isSelected) {
          const y4Wait = isBull ? yBaseHi - 12 : yBaseLo + 12;
          drawStepBadge(x4, y4Wait, "4?", "#0b2538", "#38bdf8", "#38bdf8");
        }
      }

      // 7. Shaded Risk / Reward Trade Box (Entry -> Setup End) + Reference Lines (Full-width only if LIVE/FORMING; scoped to setup for CONCLUDED)
      if (isSelected && typeof lv.entry === "number" && typeof lv.stop === "number" && typeof lv.t1 === "number") {
        const isActiveSetup = pat.category === "live" || pat.category === "in_process";
        const zoneStartX = x4;
        const zoneBoxEndX = Math.max(zoneStartX + Math.max(barStep * 2, 16), setupRightX);
        const zoneW = Math.max(14, zoneBoxEndX - zoneStartX);
        const railEndX = isActiveSetup
          ? padL + plotW
          : Math.min(padL + plotW - 4, Math.max(zoneBoxEndX + 120, zoneStartX + 170));

        const yEnt = yForPrice(lv.entry);
        const ySl = yForPrice(lv.stop);
        const yT1 = yForPrice(lv.t1);
        const yT2 = (typeof lv.t2 === "number" && isFinite(lv.t2)) ? yForPrice(lv.t2) : null;

        // Shaded Red Risk Zone (Entry <-> SL) strictly across Entry -> Setup End
        ctx.save();
        ctx.fillStyle = ex.stop_hit ? "rgba(244, 75, 85, 0.24)" : "rgba(244, 75, 85, 0.14)";
        ctx.fillRect(zoneStartX, Math.min(yEnt, ySl), zoneW, Math.max(2, Math.abs(ySl - yEnt)));

        // Shaded Green Reward Zone 1 (Entry <-> Exit T1)
        ctx.fillStyle = ex.t1_hit ? "rgba(16, 217, 132, 0.22)" : "rgba(16, 217, 132, 0.13)";
        ctx.fillRect(zoneStartX, Math.min(yEnt, yT1), zoneW, Math.max(2, Math.abs(yT1 - yEnt)));

        // Lighter Extended Reward Zone 2 (Exit T1 <-> Exit T2)
        if (yT2 !== null) {
          ctx.fillStyle = ex.t2_hit ? "rgba(0, 200, 150, 0.16)" : "rgba(0, 200, 150, 0.075)";
          ctx.fillRect(zoneStartX, Math.min(yT1, yT2), zoneW, Math.max(2, Math.abs(yT2 - yT1)));
        }
        ctx.restore();

        // Crisp Reference Lines (Entry, Exit T1, Exit T2, SL)
        const rr1Txt = sfc.rr_t1 ? `1:${sfc.rr_t1}R` : "T1";
        const rr2Txt = sfc.rr_t2 ? `1:${sfc.rr_t2}R` : "T2";
        const stopPrefix = ex.stop_hit ? "✕ " : "";
        const t1Prefix = ex.t1_hit ? "✓ " : "";
        const t2Prefix = ex.t2_hit ? "✓✓ " : "";

        const usedLabelYs = [];
        const drawDeconflictedRail = (price, label, color, dash) => {
          if (typeof price !== "number" || !isFinite(price)) return;
          const yLine = Math.round(yForPrice(price)) + 0.5;
          ctx.save();
          ctx.setLineDash(dash || []);
          ctx.strokeStyle = color;
          ctx.lineWidth = 1.15;
          ctx.beginPath();
          ctx.moveTo(zoneStartX, yLine);
          ctx.lineTo(railEndX, yLine);
          ctx.stroke();
          ctx.restore();

          let yTxt = yLine - 3;
          for (let tries = 0; tries < 8; tries++) {
            const clash = usedLabelYs.find((uy) => Math.abs(uy - yTxt) < 14);
            if (clash === undefined) break;
            yTxt = clash <= yTxt ? clash + 14 : clash - 14;
          }
          usedLabelYs.push(yTxt);

          ctx.save();
          ctx.font = "600 9.5px 'IBM Plex Mono', monospace";
          const tw = Math.ceil(ctx.measureText(label).width);
          const bgX = railEndX - tw - 12;
          const bgY = yTxt - 9;
          drawRoundedRectPath(ctx, bgX, bgY, tw + 8, 13, 2);
          ctx.fillStyle = "rgba(13, 20, 31, 0.88)";
          ctx.fill();
          ctx.fillStyle = color;
          ctx.textAlign = "right";
          ctx.textBaseline = "alphabetic";
          ctx.fillText(label, railEndX - 8, yTxt + 0.5);
          ctx.restore();
        };

        if (yT2 !== null) {
          drawDeconflictedRail(lv.t2, `${t2Prefix}T2 ${formatPrice(lv.t2)}`, ex.t2_hit ? "#00e676" : "rgba(0, 184, 138, 0.78)", ex.t2_hit ? [] : [2, 4]);
        }
        drawDeconflictedRail(lv.t1, `${t1Prefix}T1 ${formatPrice(lv.t1)}`, ex.t1_hit ? "#00e676" : "rgba(16, 217, 132, 0.92)", ex.t1_hit ? [] : [6, 3]);
        drawDeconflictedRail(lv.entry, `${isForming ? "EST " : ""}ENTRY ${formatPrice(lv.entry)}`, "rgba(255, 159, 28, 0.92)", [6, 3]);
        drawDeconflictedRail(lv.stop, `${stopPrefix}SL ${formatPrice(lv.stop)}`, ex.stop_hit ? "#ff3b30" : "rgba(244, 75, 85, 0.88)", ex.stop_hit ? [] : [4, 4]);

        // Clean icon-only trigger milestone markers on the candle bars (✓ / ✓✓ / ✕)
        if (!isForming) {
          ctx.save();
          ctx.fillStyle = "#f5a623";
          ctx.beginPath();
          ctx.arc(x4, yEnt, 3.5, 0, Math.PI * 2);
          ctx.fill();
          ctx.strokeStyle = "#0a1019";
          ctx.lineWidth = 1.2;
          ctx.stroke();
          ctx.restore();

          if (ex.t1_hit && ex.t1_bar !== null && ex.t1_bar !== undefined && lv.t1) {
            this._drawMilestoneMarker(ctx, xForBar(ex.t1_bar), yForPrice(lv.t1), "single_tick", "", "#00e676", "#052916", padL, plotW);
          }
          if (ex.t2_hit && ex.t2_bar !== null && ex.t2_bar !== undefined && lv.t2) {
            this._drawMilestoneMarker(ctx, xForBar(ex.t2_bar), yForPrice(lv.t2), "double_tick", "", "#00e676", "#05331a", padL, plotW);
          }
          if (ex.stop_hit && ex.stop_bar !== null && ex.stop_bar !== undefined && lv.stop) {
            this._drawMilestoneMarker(ctx, xForBar(ex.stop_bar), yForPrice(lv.stop), "cross", "", "#ff3b30", "#330808", padL, plotW);
          }
        }

        // Compact Pattern Status Badge (Name + Icon Only: ✓ / ✓✓ / ✕)
        const anchor = {
          x: (setupLeftX + setupRightX) / 2,
          y: isBull ? yEnvBot + 4 : yEnvTop - 4,
        };
        const headTag = isForming
          ? `SFC3 ${pat.direction} · FORMING`
          : `SFC3 ${pat.direction} · ${rr1Txt}`;
        const statusMeta = isForming ? null : getConfirmedStatusMeta(pat);
        this._drawPatternStatusBadge(ctx, anchor, headTag, accent, statusMeta, isBull, padL, plotW, true);
      } else if (!isForming && c4) {
        // Non-selected SFC setups in LIVE / ALL mode: compact Entry / Exit / SL horizontal ticks inside their Start->End box
        if (typeof lv.entry === "number" && typeof lv.stop === "number" && typeof lv.t1 === "number") {
          const zL = x4;
          const zR = Math.max(zL + barStep * 2, setupRightX);
          const drawMiniRail = (px, col, dash) => {
            if (typeof px !== "number" || !isFinite(px)) return;
            const yy = Math.round(yForPrice(px)) + 0.5;
            ctx.save();
            ctx.setLineDash(dash || []);
            ctx.strokeStyle = col;
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(zL, yy);
            ctx.lineTo(zR, yy);
            ctx.stroke();
            ctx.restore();
          };
          drawMiniRail(lv.entry, "rgba(245, 166, 35, 0.7)", [3, 2]);
          drawMiniRail(lv.stop, "rgba(244, 75, 85, 0.75)", [3, 2]);
          drawMiniRail(lv.t1, "rgba(16, 217, 132, 0.78)", [3, 2]);
        }
        const anchor = { x: (setupLeftX + setupRightX) / 2, y: isBull ? yEnvBot + 2 : yEnvTop - 2 };
        const headTag = `SFC3 ${isBull ? "L" : "S"}`;
        const statusMeta = getConfirmedStatusMeta(pat);
        this._drawPatternStatusBadge(ctx, anchor, headTag, accent, statusMeta, isBull, padL, plotW, false);
      }
    }

    _drawBreakoutPattern(ctx, pat, xForBar, yForPrice, padL, plotW, isSelected, barStep, candleW) {
      const b = pat.breakout;
      const lv = pat.levels || {};
      const ex = pat.execution || {};
      if (!b) return;

      const isBull = !!pat.bull;
      const isForming = !!pat.is_incomplete;
      const accent = isForming ? "#38bdf8" : isBull ? "#10d984" : "#f44b55";
      const boxCol = isForming ? "#38bdf8" : "#a855f7";
      const halfSlot = Math.max(candleW * 0.62, barStep * 0.48);

      const lastBar = Math.max(0, this.candles.length - 1);
      const startBar = b.start_bar;
      const endBaseBar = b.end_bar;
      const trigBar = b.trig_bar;
      const isClosed = pat.category === "concluded";
      const endBar = isForming
        ? lastBar
        : isClosed
        ? Math.max(trigBar, ex.exit_bar ?? ex.t2_bar ?? ex.stop_bar ?? ex.t1_bar ?? trigBar)
        : lastBar;

      const xStart = xForBar(startBar);
      const xEndBase = xForBar(endBaseBar);
      const xTrig = xForBar(trigBar);
      const xEnd = xForBar(Math.max(endBar, trigBar));

      const setupLeftX = xStart - halfSlot;
      const setupRightX = xEnd + halfSlot;
      if (!isSelected && (setupRightX < padL - 20 || setupLeftX > padL + plotW + 20)) return;
      if (isSelected && setupLeftX > padL + plotW + 40) return;

      // 1. Shaded N-Candle Range Box (start_bar .. end_bar, range_low .. range_high)
      const yHi = yForPrice(b.range_high);
      const yLo = yForPrice(b.range_low);
      const boxL = xStart - halfSlot;
      const boxR = xEndBase + halfSlot;
      const boxT = Math.min(yHi, yLo);
      const boxH = Math.max(6, Math.abs(yLo - yHi));

      ctx.save();
      drawRoundedRectPath(ctx, boxL, boxT, Math.max(8, boxR - boxL), boxH, 4);
      ctx.fillStyle = isForming
        ? (isSelected ? "rgba(56, 189, 248, 0.14)" : "rgba(56, 189, 248, 0.06)")
        : (isSelected ? "rgba(168, 85, 247, 0.14)" : "rgba(168, 85, 247, 0.06)");
      ctx.fill();
      ctx.strokeStyle = isSelected ? boxCol : "rgba(168, 85, 247, 0.55)";
      ctx.lineWidth = isSelected ? 1.5 : 1.0;
      if (isForming) ctx.setLineDash([4, 3]);
      ctx.stroke();
      ctx.restore();

      // 2. Dashed HIGH & LOW breakout boundaries extending across the trigger candle
      const lineEnd = Math.min(padL + plotW, Math.max(xTrig + halfSlot * 1.4, boxR + barStep));
      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.lineWidth = isSelected ? 1.3 : 1.0;
      ctx.strokeStyle = isBull ? "rgba(16, 217, 132, 0.85)" : "rgba(244, 75, 85, 0.85)";
      ctx.beginPath();
      ctx.moveTo(boxL, Math.round(yHi) + 0.5);
      ctx.lineTo(lineEnd, Math.round(yHi) + 0.5);
      ctx.stroke();

      ctx.strokeStyle = isBull ? "rgba(244, 75, 85, 0.85)" : "rgba(16, 217, 132, 0.85)";
      ctx.beginPath();
      ctx.moveTo(boxL, Math.round(yLo) + 0.5);
      ctx.lineTo(lineEnd, Math.round(yLo) + 0.5);
      ctx.stroke();
      ctx.restore();

      // Anchor dots on exact N-candle High bar & Low bar
      if (isSelected) {
        const drawDot = (cx, cy, col) => {
          ctx.save();
          ctx.fillStyle = col;
          ctx.beginPath();
          ctx.arc(cx, cy, 3.6, 0, Math.PI * 2);
          ctx.fill();
          ctx.strokeStyle = "#0b111a";
          ctx.lineWidth = 1.2;
          ctx.stroke();
          ctx.restore();
        };
        drawDot(xForBar(b.high_bar), yHi, "#f5a623");
        drawDot(xForBar(b.low_bar), yLo, "#f5a623");
      }

      // 3. Breakout Trigger Arrow on Candle N+1
      if (!isForming && b.trig_ohlc) {
        const yArrow = isBull ? yForPrice(b.trig_ohlc.h) - 10 : yForPrice(b.trig_ohlc.l) + 10;
        ctx.save();
        ctx.fillStyle = accent;
        ctx.beginPath();
        if (isBull) {
          ctx.moveTo(xTrig, yArrow - 6);
          ctx.lineTo(xTrig - 5, yArrow + 2);
          ctx.lineTo(xTrig + 5, yArrow + 2);
        } else {
          ctx.moveTo(xTrig, yArrow + 6);
          ctx.lineTo(xTrig - 5, yArrow - 2);
          ctx.lineTo(xTrig + 5, yArrow - 2);
        }
        ctx.closePath();
        ctx.fill();
        ctx.restore();
      }

      // 4. Shaded Risk/Reward Zones + Clean Deconflicted Rails (when selected)
      if (isSelected && typeof lv.entry === "number" && typeof lv.stop === "number" && typeof lv.t1 === "number") {
        const isActiveSetup = pat.category === "live" || pat.category === "in_process";
        const zoneStartX = xTrig;
        const zoneBoxEndX = Math.max(zoneStartX + Math.max(barStep * 2, 16), setupRightX);
        const zoneW = Math.max(14, zoneBoxEndX - zoneStartX);
        const railEndX = isActiveSetup
          ? padL + plotW
          : Math.min(padL + plotW - 4, Math.max(zoneBoxEndX + 120, zoneStartX + 170));

        const yEnt = yForPrice(lv.entry);
        const ySl = yForPrice(lv.stop);
        const yT1 = yForPrice(lv.t1);
        const yT2 = (typeof lv.t2 === "number" && isFinite(lv.t2)) ? yForPrice(lv.t2) : null;

        ctx.save();
        ctx.fillStyle = ex.stop_hit ? "rgba(244, 75, 85, 0.24)" : "rgba(244, 75, 85, 0.14)";
        ctx.fillRect(zoneStartX, Math.min(yEnt, ySl), zoneW, Math.max(2, Math.abs(ySl - yEnt)));
        ctx.fillStyle = ex.t1_hit ? "rgba(16, 217, 132, 0.22)" : "rgba(16, 217, 132, 0.13)";
        ctx.fillRect(zoneStartX, Math.min(yEnt, yT1), zoneW, Math.max(2, Math.abs(yT1 - yEnt)));
        if (yT2 !== null) {
          ctx.fillStyle = ex.t2_hit ? "rgba(0, 200, 150, 0.16)" : "rgba(0, 200, 150, 0.075)";
          ctx.fillRect(zoneStartX, Math.min(yT1, yT2), zoneW, Math.max(2, Math.abs(yT2 - yT1)));
        }
        ctx.restore();

        const usedYs = [];
        const drawRail = (price, label, color, dash) => {
          if (typeof price !== "number" || !isFinite(price)) return;
          const yLine = Math.round(yForPrice(price)) + 0.5;
          ctx.save();
          ctx.setLineDash(dash || []);
          ctx.strokeStyle = color;
          ctx.lineWidth = 1.15;
          ctx.beginPath();
          ctx.moveTo(zoneStartX, yLine);
          ctx.lineTo(railEndX, yLine);
          ctx.stroke();
          ctx.restore();

          let yTxt = yLine - 3;
          for (let tries = 0; tries < 8; tries++) {
            const clash = usedYs.find((uy) => Math.abs(uy - yTxt) < 14);
            if (clash === undefined) break;
            yTxt = clash <= yTxt ? clash + 14 : clash - 14;
          }
          usedYs.push(yTxt);

          ctx.save();
          ctx.font = "600 9.5px 'IBM Plex Mono', monospace";
          const tw = Math.ceil(ctx.measureText(label).width);
          drawRoundedRectPath(ctx, railEndX - tw - 12, yTxt - 9, tw + 8, 13, 2);
          ctx.fillStyle = "rgba(13, 20, 31, 0.88)";
          ctx.fill();
          ctx.fillStyle = color;
          ctx.textAlign = "right";
          ctx.textBaseline = "alphabetic";
          ctx.fillText(label, railEndX - 8, yTxt + 0.5);
          ctx.restore();
        };

        if (yT2 !== null) drawRail(lv.t2, `T2 ${formatPrice(lv.t2)}`, ex.t2_hit ? "#00e676" : "rgba(0, 184, 138, 0.78)", ex.t2_hit ? [] : [2, 4]);
        drawRail(lv.t1, `T1 ${formatPrice(lv.t1)}`, ex.t1_hit ? "#00e676" : "rgba(16, 217, 132, 0.92)", ex.t1_hit ? [] : [6, 3]);
        drawRail(lv.entry, `${isForming ? "BRK " : "ENTRY "}${formatPrice(lv.entry)}`, "rgba(255, 159, 28, 0.92)", [6, 3]);
        drawRail(lv.stop, `SL ${formatPrice(lv.stop)}`, ex.stop_hit ? "#ff3b30" : "rgba(244, 75, 85, 0.88)", ex.stop_hit ? [] : [4, 4]);

        if (!isForming) {
          if (ex.t1_hit && ex.t1_bar != null && lv.t1) {
            this._drawMilestoneMarker(ctx, xForBar(ex.t1_bar), yForPrice(lv.t1), "single_tick", "", "#00e676", "#052916", padL, plotW);
          }
          if (ex.t2_hit && ex.t2_bar != null && lv.t2) {
            this._drawMilestoneMarker(ctx, xForBar(ex.t2_bar), yForPrice(lv.t2), "double_tick", "", "#00e676", "#05331a", padL, plotW);
          }
          if (ex.stop_hit && ex.stop_bar != null && lv.stop) {
            this._drawMilestoneMarker(ctx, xForBar(ex.stop_bar), yForPrice(lv.stop), "cross", "", "#ff3b30", "#330808", padL, plotW);
          }
        }

        const anchor = { x: (boxL + boxR) / 2, y: isBull ? boxT - 10 : boxT + boxH + 10 };
        const headTag = isForming
          ? `${b.lookback_candles}B BOX · WATCH`
          : `${b.lookback_candles}B ${pat.direction} · 1:${b.rr_t1}R`;
        const statusMeta = isForming ? null : getConfirmedStatusMeta(pat);
        this._drawPatternStatusBadge(ctx, anchor, headTag, accent, statusMeta, isBull, padL, plotW, true);
      }
    }

    _drawPatternStatusBadge(ctx, anchor, headTag, baseColor, statusMeta, isBull, padL, plotW, full) {
      ctx.save();
      ctx.font = "bold 10px 'IBM Plex Mono', monospace";
      const headW = Math.ceil(ctx.measureText(headTag).width) + 12;

      let statusW = 0;
      let statusLabel = "";
      let iconSpace = 0;
      if (statusMeta) {
        statusLabel = full ? statusMeta.text : statusMeta.shortText;
        iconSpace = statusMeta.iconKind === "double_tick" ? 22 : 16;
        statusW = statusLabel
          ? iconSpace + Math.ceil(ctx.measureText(statusLabel).width) + 10
          : (statusMeta.iconKind === "double_tick" ? 24 : 20);
      }

      const totalW = headW + statusW;
      const h = full ? 19 : 16;
      const tx = Math.min(padL + plotW - totalW - 4, Math.max(padL + 4, anchor.x - totalW / 2));
      const ty = Math.round(isBull ? anchor.y + 11 : anchor.y - h - 10);

      // Left segment: Pattern Name & Direction
      ctx.fillStyle = "rgba(8, 11, 16, 0.94)";
      ctx.fillRect(tx, ty, headW, h);
      ctx.strokeStyle = baseColor;
      ctx.lineWidth = 1;
      ctx.strokeRect(tx + 0.5, ty + 0.5, headW - 1, h - 1);

      ctx.fillStyle = baseColor;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(headTag, tx + 6, ty + h / 2 + 0.5);

      // Right segment: Clean Icon-Only Outcome Indicator (✕ for SL, ✓ for T1, ✓✓ for T1+T2, ◷ for Live)
      if (statusMeta) {
        const sx = tx + headW;
        ctx.fillStyle = statusMeta.bg;
        ctx.fillRect(sx, ty, statusW, h);
        ctx.strokeStyle = statusMeta.border;
        ctx.lineWidth = 1;
        ctx.strokeRect(sx + 0.5, ty + 0.5, statusW - 1, h - 1);

        const iconCx = statusLabel
          ? sx + (statusMeta.iconKind === "double_tick" ? 11 : 9)
          : sx + statusW / 2;
        const iconCy = ty + h / 2;
        drawVectorStatusIcon(ctx, statusMeta.iconKind, iconCx, iconCy, statusMeta.color);

        if (statusLabel) {
          ctx.fillStyle = statusMeta.color;
          ctx.font = "bold 9.5px 'IBM Plex Mono', monospace";
          ctx.textAlign = "left";
          ctx.textBaseline = "middle";
          ctx.fillText(statusLabel, sx + iconSpace + 2, ty + h / 2 + 0.5);
        }
      }
      ctx.restore();
    }

    _drawMilestoneMarker(ctx, bx, by, iconKind, label, color, bg, padL, plotW) {
      if (bx < padL - 20 || bx > padL + plotW + 20) return;
      ctx.save();
      ctx.font = "bold 9.5px 'IBM Plex Mono', monospace";
      const hasLabel = !!(label && String(label).trim());
      const iconW = iconKind === "double_tick" ? 20 : 14;
      const lblW = hasLabel ? Math.ceil(ctx.measureText(label).width) : 0;
      const pillW = hasLabel ? (iconW + lblW + 10) : (iconKind === "double_tick" ? 24 : 18);
      const pillH = 18;
      const px = Math.min(padL + plotW - pillW - 4, Math.max(padL + 4, Math.round(bx - pillW / 2)));
      const py = Math.round(by - pillH / 2);

      // Clean rounded icon badge (✓ / ✓✓ / ✕)
      drawRoundedRectPath(ctx, px, py, pillW, pillH, 3);
      ctx.fillStyle = bg;
      ctx.fill();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.4;
      ctx.stroke();

      const iconCx = hasLabel ? px + (iconKind === "double_tick" ? 11 : 9) : px + pillW / 2;
      drawVectorStatusIcon(ctx, iconKind, iconCx, py + pillH / 2, color);

      if (hasLabel) {
        ctx.fillStyle = color;
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(label, px + iconW + 3, py + pillH / 2 + 0.5);
      }
      ctx.restore();
    }

    _drawLevelLine(ctx, x1, x2, yForPrice, price, label, color, dash) {
      if (typeof price !== "number" || !isFinite(price)) return;
      const y = Math.round(yForPrice(price)) + 0.5;
      ctx.save();
      ctx.setLineDash(dash || []);
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      ctx.moveTo(x1, y);
      ctx.lineTo(x2, y);
      ctx.stroke();
      ctx.restore();

      ctx.fillStyle = color;
      ctx.font = "9.5px 'IBM Plex Mono', monospace";
      ctx.textAlign = "right";
      ctx.fillText(label, x2 - 6, y - 3);
    }

    _drawAxisPill(ctx, axisX, yForPrice, price, prefix, bg, fg, minY, maxY, usedYs = null) {
      if (typeof price !== "number" || !isFinite(price)) return;
      let y = yForPrice(price);
      if (y < minY || y > maxY) return;
      if (Array.isArray(usedYs)) {
        for (let tries = 0; tries < 6; tries++) {
          const clash = usedYs.find((uy) => Math.abs(uy - y) < 17);
          if (clash === undefined) break;
          y = clash <= y ? clash + 17 : clash - 17;
        }
        y = Math.max(minY + 8, Math.min(maxY - 8, y));
        usedYs.push(y);
      }
      const text = prefix ? `${prefix} ${formatPrice(price)}` : formatPrice(price);
      ctx.fillStyle = bg;
      ctx.fillRect(axisX + 1, y - 8, 82, 16);
      ctx.fillStyle = fg;
      ctx.font = "bold 9.5px 'IBM Plex Mono', monospace";
      ctx.textAlign = "left";
      ctx.fillText(text, axisX + 4, y + 3);
    }

    _getBarDurationSeconds() {
      const map = {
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
      };
      if (this.resolution && map[this.resolution]) return map[this.resolution];
      const n = this.candles.length;
      if (n >= 2) {
        const diff = Number(this.candles[n - 1].time) - Number(this.candles[n - 2].time);
        if (diff > 0 && isFinite(diff)) return diff;
      }
      return 900;
    }

    _formatCandleCountdown(lastCandle) {
      if (!lastCandle || !lastCandle.time) return "";
      const barSec = this._getBarDurationSeconds();
      const nowSec = Date.now() / 1000;
      const closeTs = Number(lastCandle.time) + barSec;
      let rem = Math.ceil(closeTs - nowSec);
      if (rem <= 0) {
        // Smooth rollover right at candle close before next WS bar arrives
        const elapsedIntoNext = Math.floor(nowSec - Number(lastCandle.time)) % barSec;
        rem = Math.max(0, barSec - elapsedIntoNext);
      }
      const pad2 = (v) => String(v).padStart(2, "0");
      if (rem >= 86400) {
        const days = Math.floor(rem / 86400);
        const hrs = Math.floor((rem % 86400) / 3600);
        const mins = Math.floor((rem % 3600) / 60);
        return `${days}d ${pad2(hrs)}:${pad2(mins)}`;
      }
      if (rem >= 3600) {
        const hrs = Math.floor(rem / 3600);
        const mins = Math.floor((rem % 3600) / 60);
        const secs = rem % 60;
        return `${pad2(hrs)}:${pad2(mins)}:${pad2(secs)}`;
      }
      const mins = Math.floor(rem / 60);
      const secs = rem % 60;
      return `${pad2(mins)}:${pad2(secs)}`;
    }

    _drawLivePriceWithCountdown(ctx, axisX, yForPrice, lastCandle, isUp, minY, maxY) {
      if (!lastCandle || typeof lastCandle.close !== "number" || !isFinite(lastCandle.close)) return;
      const rawY = yForPrice(lastCandle.close);
      if (rawY < minY - 10 || rawY > maxY + 10) return;

      const priceH = 16;
      const timerH = 14;
      const topY = Math.max(minY, Math.min(maxY - (priceH + timerH), Math.round(rawY - priceH / 2)));
      const bg = isUp ? "#00e676" : "#ff3b30";
      const fg = isUp ? "#000000" : "#ffffff";
      const timerBg = isUp ? "#05331d" : "#3b0d12";
      const timerFg = isUp ? "#10d984" : "#ff8a90";

      ctx.save();
      // Top segment: Live Price
      ctx.fillStyle = bg;
      ctx.fillRect(axisX + 1, topY, 82, priceH);
      ctx.fillStyle = fg;
      ctx.font = "bold 9.5px 'IBM Plex Mono', monospace";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(formatPrice(lastCandle.close), axisX + 4, topY + priceH / 2 + 0.5);

      // Bottom attached segment: Candle-Close Countdown Timer
      const cdText = this._formatCandleCountdown(lastCandle);
      if (cdText) {
        const ty = topY + priceH;
        ctx.fillStyle = timerBg;
        ctx.fillRect(axisX + 1, ty, 82, timerH);
        ctx.strokeStyle = bg;
        ctx.lineWidth = 1;
        ctx.strokeRect(axisX + 1.5, ty + 0.5, 81, timerH - 1);

        ctx.fillStyle = timerFg;
        ctx.font = "600 9px 'IBM Plex Mono', monospace";
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(cdText, axisX + 4, ty + timerH / 2 + 0.5);
      }
      ctx.restore();
    }
  }

  function getConfirmedStatusMeta(pat) {
    const ex = pat.execution || {};
    const code = pat.status_code || "";
    if (ex.t2_hit || code === "SUCCESS_T2") {
      return {
        iconKind: "double_tick",
        text: "",
        shortText: "",
        color: "#00e676",
        bg: "rgba(4, 48, 24, 0.95)",
        border: "#00e676",
      };
    }
    if (ex.t1_hit || code === "SUCCESS_T1" || code === "SUCCESS_TRAIL" || code === "LIVE_T1_HIT") {
      return {
        iconKind: "single_tick",
        text: "",
        shortText: "",
        color: "#00e676",
        bg: "rgba(4, 42, 22, 0.95)",
        border: "#00c896",
      };
    }
    if (ex.stop_hit || code === "FAILED") {
      return {
        iconKind: "cross",
        text: "",
        shortText: "",
        color: "#ff3b30",
        bg: "rgba(56, 10, 10, 0.95)",
        border: "#ff3b30",
      };
    }
    if (code === "LIVE_TARGETS_PENDING" || code === "LIVE_ENTRY_PENDING" || pat.category === "live") {
      return {
        iconKind: "pending",
        text: "",
        shortText: "",
        color: "#ff9f1c",
        bg: "rgba(48, 30, 4, 0.95)",
        border: "#ff9f1c",
      };
    }
    return {
      iconKind: "muted",
      text: "",
      shortText: "",
      color: "#8a9bb2",
      bg: "rgba(18, 25, 36, 0.94)",
      border: "#44556d",
    };
  }

  function drawVectorStatusIcon(ctx, kind, cx, cy, color) {
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.65;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";

    if (kind === "single_tick") {
      ctx.beginPath();
      ctx.moveTo(cx - 4, cy + 0.5);
      ctx.lineTo(cx - 1.2, cy + 3.4);
      ctx.lineTo(cx + 4.2, cy - 3.2);
      ctx.stroke();
    } else if (kind === "double_tick") {
      // First tick
      ctx.beginPath();
      ctx.moveTo(cx - 6.8, cy + 0.5);
      ctx.lineTo(cx - 4.2, cy + 3.2);
      ctx.lineTo(cx + 0.6, cy - 3.2);
      ctx.stroke();
      // Second tick
      ctx.beginPath();
      ctx.moveTo(cx - 1.2, cy + 0.5);
      ctx.lineTo(cx + 1.4, cy + 3.2);
      ctx.lineTo(cx + 6.4, cy - 3.2);
      ctx.stroke();
    } else if (kind === "cross") {
      ctx.beginPath();
      ctx.moveTo(cx - 3.6, cy - 3.6);
      ctx.lineTo(cx + 3.6, cy + 3.6);
      ctx.moveTo(cx + 3.6, cy - 3.6);
      ctx.lineTo(cx - 3.6, cy + 3.6);
      ctx.stroke();
    } else if (kind === "pending") {
      ctx.lineWidth = 1.3;
      ctx.beginPath();
      ctx.arc(cx, cy, 4.1, 0, Math.PI * 2);
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(cx, cy - 2.3);
      ctx.lineTo(cx, cy + 0.2);
      ctx.lineTo(cx + 2.0, cy + 1.4);
      ctx.stroke();
    } else {
      ctx.lineWidth = 1.3;
      ctx.beginPath();
      ctx.arc(cx, cy, 3.8, 0, Math.PI * 2);
      ctx.moveTo(cx - 2.6, cy + 2.6);
      ctx.lineTo(cx + 2.6, cy - 2.6);
      ctx.stroke();
    }
    ctx.restore();
  }

  function drawRoundedRectPath(ctx, x, y, w, h, r) {
    const rad = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + rad, y);
    ctx.lineTo(x + w - rad, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + rad);
    ctx.lineTo(x + w, y + h - rad);
    ctx.quadraticCurveTo(x + w, y + h, x + w - rad, y + h);
    ctx.lineTo(x + rad, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - rad);
    ctx.lineTo(x, y + rad);
    ctx.quadraticCurveTo(x, y, x + rad, y);
    ctx.closePath();
  }

  function pointToSegmentDistance(px, py, x1, y1, x2, y2) {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const lenSq = dx * dx + dy * dy;
    if (lenSq < 1e-6) return Math.hypot(px - x1, py - y1);
    const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / lenSq));
    return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
  }

  function formatSignedUsd(val) {
    if (val === null || val === undefined || !isFinite(val)) return "-- USD";
    const sign = val >= 0 ? "+" : "−";
    return `${sign} ${Math.abs(val).toFixed(2)} USD`;
  }

  function roundToCleanPrice(val) {
    const abs = Math.abs(val);
    if (abs >= 10000) return Math.round(val * 2) / 2; // 0.5 tick for BTC
    if (abs >= 100) return Math.round(val * 100) / 100;
    if (abs >= 1) return Math.round(val * 10000) / 10000;
    return Math.round(val * 1000000) / 1000000;
  }

  function formatPrice(val) {
    if (val === null || val === undefined || !isFinite(val)) return "--";
    const abs = Math.abs(val);
    if (abs >= 10000) return val.toFixed(1);
    if (abs >= 100) return val.toFixed(2);
    if (abs >= 1) return val.toFixed(4);
    return val.toFixed(6);
  }

  function formatCompactVol(n) {
    if (n === null || n === undefined || !isFinite(n)) return "--";
    const abs = Math.abs(n);
    if (abs >= 1e9) return (n / 1e9).toFixed(2) + "B";
    if (abs >= 1e6) return (n / 1e6).toFixed(2) + "M";
    if (abs >= 1e3) return (n / 1e3).toFixed(2) + "K";
    return Number(n).toFixed(1);
  }

  function formatBarTime(tsSec) {
    const d = new Date(tsSec * 1000);
    const mo = String(d.getMonth() + 1).padStart(2, "0");
    const da = String(d.getDate()).padStart(2, "0");
    const hr = String(d.getHours()).padStart(2, "0");
    const mn = String(d.getMinutes()).padStart(2, "0");
    return `${mo}/${da} ${hr}:${mn}`;
  }

  function extractCandleSource(candles, source) {
    const out = new Array(candles.length);
    for (let i = 0; i < candles.length; i++) {
      const c = candles[i];
      if (source === "open") out[i] = Number(c.open);
      else if (source === "high") out[i] = Number(c.high);
      else if (source === "low") out[i] = Number(c.low);
      else if (source === "hl2") out[i] = 0.5 * (Number(c.high) + Number(c.low));
      else if (source === "hlc3") out[i] = (Number(c.high) + Number(c.low) + Number(c.close)) / 3;
      else if (source === "ohlc4") out[i] = 0.25 * (Number(c.open) + Number(c.high) + Number(c.low) + Number(c.close));
      else out[i] = Number(c.close);
    }
    return out;
  }

  function computeSmaArray(src, len) {
    const n = src.length;
    const out = new Array(n).fill(null);
    if (len <= 0 || n < len) return out;
    let sum = 0;
    let count = 0;
    for (let i = 0; i < n; i++) {
      const v = src[i];
      if (v === null || v === undefined || !isFinite(v)) {
        sum = 0;
        count = 0;
        continue;
      }
      sum += v;
      count += 1;
      if (count > len) {
        sum -= src[i - len];
        count = len;
      }
      if (count === len) {
        out[i] = sum / len;
      }
    }
    return out;
  }

  function computeEmaArray(src, len) {
    const n = src.length;
    const out = new Array(n).fill(null);
    if (len <= 0 || n < len) return out;
    const k = 2 / (len + 1);
    let seedSum = 0;
    let seedCount = 0;
    let prev = null;
    for (let i = 0; i < n; i++) {
      const v = src[i];
      if (v === null || v === undefined || !isFinite(v)) {
        seedSum = 0;
        seedCount = 0;
        prev = null;
        continue;
      }
      if (prev === null) {
        seedSum += v;
        seedCount += 1;
        if (seedCount === len) {
          prev = seedSum / len;
          out[i] = prev;
        }
      } else {
        prev = v * k + prev * (1 - k);
        out[i] = prev;
      }
    }
    return out;
  }

  function computeRmaArray(src, len) {
    const n = src.length;
    const out = new Array(n).fill(null);
    if (len <= 0 || n < len) return out;
    let seedSum = 0;
    let seedCount = 0;
    let prev = null;
    for (let i = 0; i < n; i++) {
      const v = src[i];
      if (v === null || v === undefined || !isFinite(v)) {
        seedSum = 0;
        seedCount = 0;
        prev = null;
        continue;
      }
      if (prev === null) {
        seedSum += v;
        seedCount += 1;
        if (seedCount === len) {
          prev = seedSum / len;
          out[i] = prev;
        }
      } else {
        prev = (prev * (len - 1) + v) / len;
        out[i] = prev;
      }
    }
    return out;
  }

  function computeWmaArray(src, len) {
    const n = src.length;
    const out = new Array(n).fill(null);
    if (len <= 0 || n < len) return out;
    const denom = (len * (len + 1)) / 2;
    for (let i = len - 1; i < n; i++) {
      let weighted = 0;
      let ok = true;
      for (let j = 0; j < len; j++) {
        const v = src[i - len + 1 + j];
        if (v === null || v === undefined || !isFinite(v)) {
          ok = false;
          break;
        }
        weighted += v * (j + 1);
      }
      if (ok) out[i] = weighted / denom;
    }
    return out;
  }

  function computeHmaArray(src, len) {
    const half = Math.max(1, Math.floor(len / 2));
    const sqrtL = Math.max(1, Math.floor(Math.sqrt(len)));
    const wHalf = computeWmaArray(src, half);
    const wFull = computeWmaArray(src, len);
    const raw = new Array(src.length).fill(null);
    for (let i = 0; i < src.length; i++) {
      if (wHalf[i] !== null && wFull[i] !== null) {
        raw[i] = 2 * wHalf[i] - wFull[i];
      }
    }
    return computeWmaArray(raw, sqrtL);
  }

  function computeDemaArray(src, len) {
    const e1 = computeEmaArray(src, len);
    const e2 = computeEmaArray(e1, len);
    const out = new Array(src.length).fill(null);
    for (let i = 0; i < src.length; i++) {
      if (e1[i] !== null && e2[i] !== null) {
        out[i] = 2 * e1[i] - e2[i];
      }
    }
    return out;
  }

  function computeTemaArray(src, len) {
    const e1 = computeEmaArray(src, len);
    const e2 = computeEmaArray(e1, len);
    const e3 = computeEmaArray(e2, len);
    const out = new Array(src.length).fill(null);
    for (let i = 0; i < src.length; i++) {
      if (e1[i] !== null && e2[i] !== null && e3[i] !== null) {
        out[i] = 3 * e1[i] - 3 * e2[i] + e3[i];
      }
    }
    return out;
  }

  function computeVwmaArray(candles, src, len) {
    const n = candles.length;
    const out = new Array(n).fill(null);
    if (len <= 0 || n < len) return out;
    let pvSum = 0;
    let vSum = 0;
    let pSum = 0;
    for (let i = 0; i < n; i++) {
      const p = src[i];
      const v = Math.max(0, Number(candles[i].volume || 0));
      pvSum += p * v;
      vSum += v;
      pSum += p;
      if (i >= len) {
        const oldP = src[i - len];
        const oldV = Math.max(0, Number(candles[i - len].volume || 0));
        pvSum -= oldP * oldV;
        vSum -= oldV;
        pSum -= oldP;
      }
      if (i >= len - 1) {
        out[i] = vSum > 0 ? pvSum / vSum : pSum / len;
      }
    }
    return out;
  }

  function computeMovingAverage(candles, ma) {
    const src = extractCandleSource(candles, ma.source || "close");
    const len = Math.max(1, Math.min(500, Math.round(Number(ma.length) || 20)));
    switch (String(ma.type || "EMA").toUpperCase()) {
      case "SMA": return computeSmaArray(src, len);
      case "WMA": return computeWmaArray(src, len);
      case "HMA": return computeHmaArray(src, len);
      case "RMA": return computeRmaArray(src, len);
      case "DEMA": return computeDemaArray(src, len);
      case "TEMA": return computeTemaArray(src, len);
      case "VWMA": return computeVwmaArray(candles, src, len);
      case "EMA":
      default: return computeEmaArray(src, len);
    }
  }

  function hexToRgba(hex, alpha) {
    const clean = typeof hex === "string" && /^#[0-9a-fA-F]{6}$/.test(hex.trim()) ? hex.trim() : "#10d984";
    const r = parseInt(clean.slice(1, 3), 16);
    const g = parseInt(clean.slice(3, 5), 16);
    const b = parseInt(clean.slice(5, 7), 16);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  function computeSupertrend(candles, st) {
    const n = candles.length;
    const values = new Array(n).fill(null);
    const dirs = new Array(n).fill(0);
    const flips = new Array(n).fill(0);
    const src = extractCandleSource(candles, st.source || "hl2");
    const atrPeriod = Math.max(1, Math.min(200, Math.round(Number(st.atrPeriod) || 10)));
    const mult = Math.max(0.1, Math.min(20, Number(st.multiplier) || 3));
    const i0 = atrPeriod - 1;
    if (n <= i0) return { values, dirs, flips, src };

    const tr = new Array(n).fill(0);
    tr[0] = Math.max(0, Number(candles[0].high) - Number(candles[0].low));
    for (let i = 1; i < n; i++) {
      const h = Number(candles[i].high);
      const l = Number(candles[i].low);
      const prevC = Number(candles[i - 1].close);
      tr[i] = Math.max(h - l, Math.abs(h - prevC), Math.abs(l - prevC));
    }
    const atr = computeRmaArray(tr, atrPeriod);
    if (atr[i0] === null || !isFinite(atr[i0])) return { values, dirs, flips, src };

    const finalUpper = new Array(n).fill(null);
    const finalLower = new Array(n).fill(null);
    finalUpper[i0] = src[i0] + mult * atr[i0];
    finalLower[i0] = src[i0] - mult * atr[i0];
    dirs[i0] = Number(candles[i0].close) >= src[i0] ? 1 : -1;
    values[i0] = dirs[i0] === 1 ? finalLower[i0] : finalUpper[i0];

    for (let i = i0 + 1; i < n; i++) {
      if (atr[i] === null || !isFinite(atr[i])) continue;
      const basicU = src[i] + mult * atr[i];
      const basicL = src[i] - mult * atr[i];
      const prevC = Number(candles[i - 1].close);
      const c = Number(candles[i].close);
      finalUpper[i] = basicU < finalUpper[i - 1] || prevC > finalUpper[i - 1] ? basicU : finalUpper[i - 1];
      finalLower[i] = basicL > finalLower[i - 1] || prevC < finalLower[i - 1] ? basicL : finalLower[i - 1];
      if (dirs[i - 1] === -1) {
        dirs[i] = c > finalUpper[i] ? 1 : -1;
      } else {
        dirs[i] = c < finalLower[i] ? -1 : 1;
      }
      values[i] = dirs[i] === 1 ? finalLower[i] : finalUpper[i];
      flips[i] = dirs[i] !== dirs[i - 1] ? dirs[i] : 0;
    }
    return { values, dirs, flips, src };
  }

  function computeVwap(candles, vwapCfg) {
    const n = candles.length;
    const values = new Array(n).fill(null);
    const upper = new Array(n).fill(null);
    const lower = new Array(n).fill(null);
    const breaks = new Array(n).fill(false);
    if (!n) return { values, upper, lower, breaks };

    const src = extractCandleSource(candles, (vwapCfg && vwapCfg.source) || "hlc3");
    const anchor = String((vwapCfg && vwapCfg.anchor) || "session_utc");
    const bandMult = Math.max(0.5, Math.min(5, Number(vwapCfg && vwapCfg.bandMult) || 1));

    const bucketFor = (tsSec) => {
      if (anchor === "visible") return 0;
      if (anchor === "session_ist") return Math.floor((tsSec - 43200) / 86400); // 12:00 UTC = 17:30 IST
      if (anchor === "week") return Math.floor((tsSec + 3 * 86400) / (7 * 86400)); // Monday 00:00 UTC
      return Math.floor(tsSec / 86400); // Daily 00:00 UTC
    };

    let prevBucket = null;
    let cumPV = 0;
    let cumV = 0;
    let cumP2V = 0;
    for (let i = 0; i < n; i++) {
      const t = Number(candles[i].time || 0);
      const b = bucketFor(t);
      if (prevBucket !== null && b !== prevBucket) {
        cumPV = 0;
        cumV = 0;
        cumP2V = 0;
        breaks[i] = true;
      }
      prevBucket = b;

      const p = Number(src[i]);
      if (!isFinite(p)) continue;
      const v = Math.max(0, Number(candles[i].volume || 0));
      cumPV += p * v;
      cumV += v;
      cumP2V += p * p * v;

      const val = cumV > 0 ? cumPV / cumV : p;
      const variance = cumV > 0 ? Math.max(0, cumP2V / cumV - val * val) : 0;
      const sd = Math.sqrt(variance);
      values[i] = val;
      upper[i] = val + bandMult * sd;
      lower[i] = val - bandMult * sd;
    }
    return { values, upper, lower, breaks };
  }

  function computeVolumeProfile(candles, iStart, iEnd, vpCfg) {
    const n = candles.length;
    if (!n) return null;
    const scope = String((vpCfg && vpCfg.scope) || "visible");
    const rows = Math.max(12, Math.min(120, Math.round(Number(vpCfg && vpCfg.rows) || 36)));
    const vaPct = Math.max(50, Math.min(90, Number(vpCfg && vpCfg.valueAreaPct) || 70));

    let sIdx = 0;
    let eIdx = n - 1;
    if (scope === "visible") {
      sIdx = Math.max(0, Math.min(n - 1, Math.floor(iStart)));
      eIdx = Math.max(sIdx, Math.min(n - 1, Math.ceil(iEnd)));
    } else if (scope === "session_ist" || scope === "session_utc") {
      const offset = scope === "session_ist" ? 43200 : 0; // 12:00 UTC = 17:30 IST
      const lastBucket = Math.floor((Number(candles[n - 1].time || 0) - offset) / 86400);
      for (let i = n - 1; i >= 0; i--) {
        const b = Math.floor((Number(candles[i].time || 0) - offset) / 86400);
        if (b !== lastBucket) {
          sIdx = i + 1;
          break;
        }
      }
    }

    let minLow = Infinity;
    let maxHigh = -Infinity;
    for (let i = sIdx; i <= eIdx; i++) {
      const lo = Number(candles[i].low);
      const hi = Number(candles[i].high);
      if (isFinite(lo) && lo < minLow) minLow = lo;
      if (isFinite(hi) && hi > maxHigh) maxHigh = hi;
    }
    if (!isFinite(minLow) || !isFinite(maxHigh) || maxHigh <= minLow) return null;

    const step = (maxHigh - minLow) / rows;
    const bins = new Array(rows);
    for (let k = 0; k < rows; k++) {
      const lo = minLow + k * step;
      const hi = k === rows - 1 ? maxHigh : lo + step;
      bins[k] = { low: lo, high: hi, mid: (lo + hi) * 0.5, up: 0, down: 0, total: 0 };
    }

    let totalVol = 0;
    for (let i = sIdx; i <= eIdx; i++) {
      const c = candles[i];
      const vol = Math.max(0, Number(c.volume) || 0);
      if (vol <= 0) continue;
      const lo = Number(c.low);
      const hi = Number(c.high);
      const op = Number(c.open);
      const cl = Number(c.close);
      if (!isFinite(lo) || !isFinite(hi)) continue;
      const span = hi - lo;
      const upFrac = span > 0 ? Math.max(0, Math.min(1, (cl - lo) / span)) : (cl >= op ? 1 : 0);
      const loBin = Math.max(0, Math.min(rows - 1, Math.floor((lo - minLow) / step)));
      const hiBin = Math.max(loBin, Math.min(rows - 1, Math.floor((hi - minLow) / step)));
      if (loBin === hiBin || span <= 0) {
        bins[loBin].up += vol * upFrac;
        bins[loBin].down += vol * (1 - upFrac);
        bins[loBin].total += vol;
      } else {
        for (let k = loBin; k <= hiBin; k++) {
          const ov = Math.max(0, Math.min(hi, bins[k].high) - Math.max(lo, bins[k].low));
          if (ov <= 0) continue;
          const part = vol * (ov / span);
          bins[k].up += part * upFrac;
          bins[k].down += part * (1 - upFrac);
          bins[k].total += part;
        }
      }
      totalVol += vol;
    }

    if (totalVol <= 0) return null;

    let pocIdx = 0;
    let maxBinVol = bins[0].total;
    for (let k = 1; k < rows; k++) {
      if (bins[k].total > maxBinVol) {
        maxBinVol = bins[k].total;
        pocIdx = k;
      }
    }

    // Standard dual-bin outward expansion from POC for Value Area
    const targetVa = totalVol * (vaPct / 100);
    let vaLo = pocIdx;
    let vaHi = pocIdx;
    let accVol = bins[pocIdx].total;
    while (accVol < targetVa && (vaLo > 0 || vaHi < rows - 1)) {
      const belowVol = vaLo > 0 ? bins[vaLo - 1].total : -1;
      const aboveVol = vaHi < rows - 1 ? bins[vaHi + 1].total : -1;
      if (aboveVol >= belowVol && vaHi < rows - 1) {
        vaHi++;
        accVol += bins[vaHi].total;
      } else if (vaLo > 0) {
        vaLo--;
        accVol += bins[vaLo].total;
      } else {
        break;
      }
    }

    return {
      bins,
      maxBinVol,
      totalVol,
      pocIdx,
      pocPrice: bins[pocIdx].mid,
      vaLo,
      vaHi,
      vahPrice: bins[vaHi].high,
      valPrice: bins[vaLo].low,
      sIdx,
      eIdx,
    };
  }

  window.TerminalChart = TerminalChart;
  window.formatPrice = formatPrice;
  window.computeSupertrend = computeSupertrend;
  window.computeVwap = computeVwap;
  window.computeVolumeProfile = computeVolumeProfile;
})();
