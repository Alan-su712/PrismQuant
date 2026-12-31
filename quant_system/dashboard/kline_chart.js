/* PrismQuant 高 DPI 零外链专业多市场 K 线图引擎（美股 TradFi + 加密衍生品双终端） */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);

  /* ==================== 1. 因果技术指标纯计算引擎 ==================== */
  function calcSMA(values, period) {
    const p = Math.max(1, period || 20);
    const out = new Array(values.length).fill(null);
    let sum = 0;
    for (let i = 0; i < values.length; i++) {
      sum += values[i];
      if (i >= p) sum -= values[i - p];
      if (i >= p - 1) out[i] = sum / p;
    }
    return out;
  }

  function calcEMA(values, period) {
    const out = new Array(values.length).fill(null);
    if (!values || values.length === 0 || period < 1) return out;
    const k = 2 / (period + 1);
    let ema = values[0];
    out[0] = ema;
    for (let i = 1; i < values.length; i++) {
      ema = values[i] * k + ema * (1 - k);
      out[i] = ema;
    }
    return out;
  }

  function calcBOLL(values, period, mult) {
    const p = period || 20;
    const m = mult || 2;
    const n = values.length;
    const mid = new Array(n).fill(null);
    const upper = new Array(n).fill(null);
    const lower = new Array(n).fill(null);
    for (let i = p - 1; i < n; i++) {
      let sum = 0;
      for (let j = i - p + 1; j <= i; j++) sum += values[j];
      const mean = sum / p;
      let varSum = 0;
      for (let j = i - p + 1; j <= i; j++) {
        const d = values[j] - mean;
        varSum += d * d;
      }
      const sd = Math.sqrt(varSum / p);
      mid[i] = mean;
      upper[i] = mean + m * sd;
      lower[i] = mean - m * sd;
    }
    return { mid, upper, lower };
  }

  function calcVWAP(candles) {
    const out = new Array(candles.length).fill(null);
    let cumPV = 0;
    let cumV = 0;
    for (let i = 0; i < candles.length; i++) {
      const c = candles[i];
      const tp = (c.h + c.l + c.c) / 3;
      const v = Math.max(0, Number(c.v) || 0);
      cumPV += tp * (v > 0 ? v : 1);
      cumV += (v > 0 ? v : 1);
      out[i] = cumV > 0 ? cumPV / cumV : c.c;
    }
    return out;
  }

  function calcMACD(values, fast, slow, sig) {
    const f = fast || 12;
    const s = slow || 26;
    const g = sig || 9;
    const emaF = calcEMA(values, f);
    const emaS = calcEMA(values, s);
    const dif = values.map((_, i) => (emaF[i] != null && emaS[i] != null ? emaF[i] - emaS[i] : 0));
    const dea = calcEMA(dif, g);
    const hist = dif.map((v, i) => (dea[i] != null ? (v - dea[i]) * 2 : 0));
    return { dif, dea, hist };
  }

  function calcRSI(values, period) {
    const p = period || 14;
    const out = new Array(values.length).fill(null);
    if (values.length <= p) return out;
    let avgGain = 0;
    let avgLoss = 0;
    for (let i = 1; i <= p; i++) {
      const d = values[i] - values[i - 1];
      if (d >= 0) avgGain += d;
      else avgLoss -= d;
    }
    avgGain /= p;
    avgLoss /= p;
    out[p] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);
    for (let i = p + 1; i < values.length; i++) {
      const d = values[i] - values[i - 1];
      const gain = d > 0 ? d : 0;
      const loss = d < 0 ? -d : 0;
      avgGain = (avgGain * (p - 1) + gain) / p;
      avgLoss = (avgLoss * (p - 1) + loss) / p;
      out[i] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);
    }
    return out;
  }

  window.PrismKlineIndicators = { calcSMA, calcEMA, calcBOLL, calcVWAP, calcMACD, calcRSI };

  /* ==================== 2. 格式化与工具 ==================== */
  function fmtKlinePrice(px) {
    const n = Number(px);
    if (!Number.isFinite(n)) return '-';
    const abs = Math.abs(n);
    if (abs >= 1000) return n.toFixed(2);
    if (abs >= 10) return n.toFixed(2);
    if (abs >= 1) return n.toFixed(4);
    if (abs >= 0.01) return n.toFixed(5);
    return n.toFixed(6);
  }

  function fmtKlineVol(v) {
    const n = Number(v) || 0;
    if (n >= 1e9) return (n / 1e9).toFixed(2) + 'B';
    if (n >= 1e6) return (n / 1e6).toFixed(2) + 'M';
    if (n >= 1e3) return (n / 1e3).toFixed(1) + 'K';
    return n.toFixed(n >= 10 ? 1 : 2);
  }

  function fmtKlineTime(epochSec, interval, full) {
    const d = new Date(Number(epochSec) * 1000);
    if (Number.isNaN(d.getTime())) return '';
    const yyyy = d.getFullYear();
    const mm = String(d.getMonth() + 1).padStart(2, '0');
    const dd = String(d.getDate()).padStart(2, '0');
    const hh = String(d.getHours()).padStart(2, '0');
    const mi = String(d.getMinutes()).padStart(2, '0');
    if (interval === '1mo') {
      return `${yyyy}-${mm}`;
    }
    if (interval === '1d' || interval === '1w') {
      return `${yyyy}-${mm}-${dd}`;
    }
    if (full) {
      return `${yyyy}-${mm}-${dd} ${hh}:${mi}`;
    }
    return `${mm}-${dd} ${hh}:${mi}`;
  }

  function fmtIntervalChip(iv) {
    const s = String(iv || '15m').toLowerCase();
    if (s === '1mo') return '1M';
    if (s === '1w') return '1W';
    if (s === '1d') return '1D';
    return s;
  }

  function readThemePalette() {
    const isLight = document.documentElement.getAttribute('data-theme') === 'light';
    return isLight
      ? {
          bg: '#fcfdff',
          grid: 'rgba(15, 23, 42, 0.055)',
          axisText: '#64748b',
          axisLine: 'rgba(15, 23, 42, 0.11)',
          crosshair: 'rgba(15, 23, 42, 0.34)',
          tagBg: '#0f172a',
          tagText: '#ffffff',
          up: '#059669',
          down: '#e11d48',
          upTag: '#047857',
          downTag: '#be123c',
          upVol: 'rgba(5, 150, 105, 0.34)',
          downVol: 'rgba(225, 29, 72, 0.32)',
          ema9: '#f59e0b',
          ema21: '#0284c7',
          ema50: '#9333ea',
          bollLine: 'rgba(99, 102, 241, 0.70)',
          bollFill: 'rgba(99, 102, 241, 0.06)',
          vwap: '#ec4899',
          entryLine: '#2563eb',
          slLine: '#d97706',
          beLine: '#059669',
          tpLine: '#059669',
          liqLine: '#e11d48',
          entryTag: '#1d4ed8',
          slTag: '#b45309',
          beTag: '#047857',
          tpTag: '#047857',
          liqTag: '#be123c',
          divider: 'rgba(15, 23, 42, 0.11)',
          regimeBg: {
            trend_up: 'rgba(16, 185, 129, 0.10)',
            trend_down: 'rgba(239, 68, 68, 0.09)',
            range: 'rgba(100, 116, 139, 0.06)',
            high_vol: 'rgba(245, 158, 11, 0.12)',
          },
          regimeStroke: {
            trend_up: '#059669',
            trend_down: '#e11d48',
            range: '#64748b',
            high_vol: '#d97706',
          },
        }
      : {
          bg: '#0b0f17',
          grid: 'rgba(148, 163, 184, 0.06)',
          axisText: '#7f91aa',
          axisLine: 'rgba(148, 163, 184, 0.13)',
          crosshair: 'rgba(226, 232, 240, 0.36)',
          tagBg: '#243044',
          tagText: '#f8fafc',
          up: '#10b981',
          down: '#f43f5e',
          upTag: '#0f6d4c',
          downTag: '#9f223c',
          upVol: 'rgba(16, 185, 129, 0.30)',
          downVol: 'rgba(244, 63, 94, 0.30)',
          ema9: '#fbbf24',
          ema21: '#38bdf8',
          ema50: '#c084fc',
          bollLine: 'rgba(129, 140, 248, 0.72)',
          bollFill: 'rgba(99, 102, 241, 0.08)',
          vwap: '#f472b6',
          entryLine: '#38bdf8',
          slLine: '#f59e0b',
          beLine: '#10b981',
          tpLine: '#10b981',
          liqLine: '#f43f5e',
          entryTag: '#1d4ed8',
          slTag: '#9a5508',
          beTag: '#0f6d4c',
          tpTag: '#0f6d4c',
          liqTag: '#9f1239',
          divider: 'rgba(148, 163, 184, 0.13)',
          regimeBg: {
            trend_up: 'rgba(16, 185, 129, 0.12)',
            trend_down: 'rgba(244, 63, 94, 0.12)',
            range: 'rgba(148, 163, 184, 0.07)',
            high_vol: 'rgba(245, 158, 11, 0.14)',
          },
          regimeStroke: {
            trend_up: '#10b981',
            trend_down: '#fb7185',
            range: '#94a3b8',
            high_vol: '#f59e0b',
          },
        };
  }

  function fillRoundRect(ctx, x, y, w, h, r) {
    const rad = Math.min(r || 4, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + rad, y);
    ctx.arcTo(x + w, y, x + w, y + h, rad);
    ctx.arcTo(x + w, y + h, x, y + h, rad);
    ctx.arcTo(x, y + h, x, y, rad);
    ctx.arcTo(x, y, x + w, y, rad);
    ctx.closePath();
    ctx.fill();
  }

  /* ==================== 2B. TradingView 双内核引擎管理器（Lightweight Charts v5.4.0 内置 + BYOL Advanced Charts） ==================== */
  const _TV_ENGINE = {
    pref: (typeof localStorage !== 'undefined' && localStorage.getItem('pq_chart_engine')) || 'lightweight',
    lcPromise: null,
    advScriptPromise: null,
    advScriptUrl: '',
    byolStatus: null,
    byolStatusAt: 0,
    listeners: new Set(),
  };

  function _normChartEnginePref(raw) {
    const v = String(raw || '').trim().toLowerCase();
    return (v === 'lightweight' || v === 'tv_advanced_byol' || v === 'canvas') ? v : 'lightweight';
  }
  _TV_ENGINE.pref = _normChartEnginePref(_TV_ENGINE.pref);

  function pqEnsureLightweightCharts() {
    if (typeof window !== 'undefined' && window.LightweightCharts && typeof window.LightweightCharts.createChart === 'function') {
      return Promise.resolve(window.LightweightCharts);
    }
    if (_TV_ENGINE.lcPromise) return _TV_ENGINE.lcPromise;
    _TV_ENGINE.lcPromise = new Promise((resolve) => {
      try {
        const sc = document.createElement('script');
        sc.src = '/static/vendor/lightweight-charts.standalone.production.js';
        sc.async = true;
        sc.onload = () => {
          const lc = (window.LightweightCharts && typeof window.LightweightCharts.createChart === 'function') ? window.LightweightCharts : null;
          if (!lc) _TV_ENGINE.lcPromise = null;
          resolve(lc);
        };
        sc.onerror = () => { _TV_ENGINE.lcPromise = null; resolve(null); };
        document.head.appendChild(sc);
      } catch (_e) {
        _TV_ENGINE.lcPromise = null;
        resolve(null);
      }
    });
    return _TV_ENGINE.lcPromise;
  }

  async function pqFetchTvAdvancedStatus(force, opts) {
    const syncPref = Boolean(opts && opts.syncPref);
    if (!force && _TV_ENGINE.byolStatus && (Date.now() - _TV_ENGINE.byolStatusAt < 30000)) {
      return _TV_ENGINE.byolStatus;
    }
    try {
      const res = await fetch('/api/chart/tv-advanced/status', { cache: 'no-store' });
      const data = await res.json();
      if (data && data.ok) {
        _TV_ENGINE.byolStatus = data;
        _TV_ENGINE.byolStatusAt = Date.now();
        if (syncPref && data.configured_engine) {
          _TV_ENGINE.pref = _normChartEnginePref(data.configured_engine);
          try { localStorage.setItem('pq_chart_engine', _TV_ENGINE.pref); } catch (_e) {}
        }
        return data;
      }
    } catch (_e) {}
    return _TV_ENGINE.byolStatus || { ok: false, lightweight_version: '5.4.0', lightweight_ready: true, byol_installed: false, effective_engine: 'lightweight' };
  }

  function pqEnsureTvAdvancedScript(entryUrl) {
    if (typeof window !== 'undefined' && window.TradingView && typeof window.TradingView.widget === 'function') {
      return Promise.resolve(window.TradingView);
    }
    if (!entryUrl) return Promise.resolve(null);
    if (_TV_ENGINE.advScriptPromise && _TV_ENGINE.advScriptUrl === entryUrl) return _TV_ENGINE.advScriptPromise;
    _TV_ENGINE.advScriptUrl = entryUrl;
    _TV_ENGINE.advScriptPromise = new Promise((resolve) => {
      try {
        const sc = document.createElement('script');
        sc.src = entryUrl;
        sc.async = true;
        sc.onload = () => {
          const tv = (window.TradingView && typeof window.TradingView.widget === 'function') ? window.TradingView : null;
          if (!tv) _TV_ENGINE.advScriptPromise = null;
          resolve(tv);
        };
        sc.onerror = () => { _TV_ENGINE.advScriptPromise = null; resolve(null); };
        document.head.appendChild(sc);
      } catch (_e) {
        _TV_ENGINE.advScriptPromise = null;
        resolve(null);
      }
    });
    return _TV_ENGINE.advScriptPromise;
  }

  function _dedupSortedBars(candles) {
    const out = [];
    const idxMap = new Map();
    if (!Array.isArray(candles)) return { bars: out, idxMap };
    const sorted = candles
      .map((c, origIdx) => ({ c, t: Math.floor(Number(c && c.t) || 0), origIdx }))
      .filter((x) => x.t > 0 && Number.isFinite(Number(x.c.c)) && Number(x.c.c) > 0)
      .sort((a, b) => a.t - b.t);
    for (const item of sorted) {
      const bar = {
        time: item.t,
        open: Number(item.c.o),
        high: Number(item.c.h),
        low: Number(item.c.l),
        close: Number(item.c.c),
        volume: Math.max(0, Number(item.c.v) || 0),
        origIdx: item.origIdx,
      };
      if (out.length && out[out.length - 1].time === bar.time) {
        out[out.length - 1] = bar;
      } else {
        out.push(bar);
      }
      idxMap.set(bar.time, item.origIdx);
    }
    return { bars: out, idxMap };
  }

  function pqCreateHmmRegimePrimitive(getSpec) {
    let _chart = null;
    const _view = {
      zOrder: () => 'bottom',
      renderer: () => ({
        draw(target) {
          if (!_chart) return;
          const spec = typeof getSpec === 'function' ? getSpec() : null;
          if (!spec || !spec.enabled || !Array.isArray(spec.bars) || !Array.isArray(spec.regimes) || !spec.bars.length) return;
          const ts = _chart.timeScale();
          const isLight = document.documentElement.getAttribute('data-theme') === 'light';
          const bgMap = isLight
            ? { trend_up: 'rgba(16,185,129,0.055)', trend_down: 'rgba(244,63,94,0.055)', range: 'rgba(100,116,139,0.04)', high_vol: 'rgba(245,158,11,0.07)' }
            : { trend_up: 'rgba(16,185,129,0.065)', trend_down: 'rgba(244,63,94,0.060)', range: 'rgba(148,163,184,0.035)', high_vol: 'rgba(245,158,11,0.075)' };
          const stripMap = { trend_up: '#10b981', trend_down: '#f43f5e', range: '#64748b', high_vol: '#f59e0b' };
          const tagMap = { trend_up: 'UP', trend_down: 'DN', range: 'RNG', high_vol: 'HVOL' };
          target.useMediaCoordinateSpace((scope) => {
            const ctx = scope.context;
            const h = scope.mediaSize.height;
            const w = scope.mediaSize.width;
            const bars = spec.bars;
            const regs = spec.regimes;
            const segs = [];
            for (let i = 0; i < bars.length; i++) {
              const r = regs[bars[i].origIdx != null ? bars[i].origIdx : i] || regs[i];
              if (!r) continue;
              const x = ts.timeToCoordinate(bars[i].time);
              if (x == null) continue;
              if (!segs.length || segs[segs.length - 1].r !== r) {
                segs.push({ r, x1: x, x2: x, count: 1 });
              } else {
                segs[segs.length - 1].x2 = x;
                segs[segs.length - 1].count++;
              }
            }
            const stepPx = segs.length > 0 ? Math.max(4, Math.min(18, w / Math.max(24, bars.length))) : 8;
            ctx.save();
            ctx.font = '700 9.5px "JetBrains Mono", Consolas, monospace';
            for (let si = 0; si < segs.length; si++) {
              const s = segs[si];
              const prev = si > 0 ? segs[si - 1] : null;
              const next = si + 1 < segs.length ? segs[si + 1] : null;
              const lx = Math.max(0, prev ? (prev.x2 + s.x1) * 0.5 : (s.x1 - stepPx * 0.5));
              const rx = Math.min(w, next ? (s.x2 + next.x1) * 0.5 : (s.x2 + stepPx * 0.5));
              const bw = rx - lx;
              if (bw < 2) continue;
              ctx.fillStyle = bgMap[s.r] || 'rgba(148,163,184,0.035)';
              ctx.fillRect(lx, 0, bw, h);
              ctx.fillStyle = stripMap[s.r] || '#64748b';
              ctx.fillRect(lx, 0, bw, 2);
              if (bw >= 38) {
                ctx.fillText(tagMap[s.r] || s.r, lx + 6, 13);
              }
            }
            ctx.restore();
          });
        },
      }),
    };
    return {
      attached(p) { _chart = p && p.chart ? p.chart : null; },
      detached() { _chart = null; },
      updateAllViews() {},
      paneViews() { return [_view]; },
    };
  }

  function pqCreateTvDatafeed(opts) {
    const market = opts.market || 'tradfi';
    const venue = opts.venue || (market === 'crypto' ? 'binance' : 'schwab');
    const isCrypto = market === 'crypto';
    const terminal = opts.product_type != null;
    const supRes = terminal ? ['1', '5', '15', '30', '60', '240', '1D'] :
      (isCrypto ? ['1', '5', '15', '60', '240', '1D', '1W', '1M'] : ['1', '5', '15', '60', '1D', '1W', '1M']);
    const ivToRes = isCrypto
      ? { '1m': '1', '5m': '5', '15m': '15', '30m': '15', '1h': '60', '4h': '240', '1d': '1D', '1w': '1W', '1mo': '1M' }
      : { '1m': '1', '5m': '5', '15m': '15', '30m': '15', '1h': '60', '4h': '60', '1d': '1D', '1w': '1W', '1mo': '1M' };
    const resToIv = { '1': '1m', '5': '5m', '15': '15m', '60': '1h', '240': '4h', '1D': '1d', 'D': '1d', '1W': '1w', 'W': '1w', '1M': '1mo', 'M': '1mo' };
    const resStepSec = { '1': 60, '5': 300, '15': 900, '60': 3600, '240': 14400, '1D': 86400, 'D': 86400, '1W': 604800, 'W': 604800, '1M': 2592000, 'M': 2592000 };
    if (terminal) {
      ivToRes['30m'] = '30';
      ivToRes['4h'] = '240';
      resToIv['30'] = '30m';
      resStepSec['30'] = 1800;
    }
    const subs = new Map();
    const lastBarsByKey = new Map();
    const _scaleForPrice = (px) => {
      const p = Number(px);
      if (!Number.isFinite(p) || p <= 0) return isCrypto ? 10000 : 100;
      if (p >= 100) return 100;
      if (p >= 1) return 1000;
      if (p >= 0.01) return 100000;
      return 1000000;
    };
    return {
      _pushLive(symbol, price, tsSec) {
        const keySym = String(symbol || '').toUpperCase();
        const px = Number(price);
        if (!Number.isFinite(px) || px <= 0) return;
        const nowS = Math.floor(Number(tsSec) || (Date.now() / 1000));
        subs.forEach((s) => {
          if (s.symbol !== keySym || !s.lastBar) return;
          const step = s.stepSec || 900;
          const bucketMs = Math.floor(nowS / step) * step * 1000;
          const nextBar = bucketMs > s.lastBar.time
            ? { time: bucketMs, open: px, high: px, low: px, close: px, volume: 0 }
            : { ...s.lastBar, close: px, high: Math.max(s.lastBar.high, px), low: Math.min(s.lastBar.low, px) };
          s.lastBar = nextBar;
          lastBarsByKey.set(`${s.symbol}|${s.res}`, nextBar);
          try { s.cb(nextBar); } catch (_e) {}
        });
      },
      onReady(cb) {
        setTimeout(() => cb({
          supported_resolutions: supRes,
          supports_marks: false,
          supports_timescale_marks: false,
          supports_time: true,
        }), 0);
      },
      searchSymbols(userInput, _ex, _st, onResult) {
        const q = String(userInput || '').trim().toUpperCase();
        onResult(q ? [{ symbol: q, full_name: q, description: `PrismQuant (${market})`, exchange: venue.toUpperCase(), ticker: q, type: isCrypto ? 'crypto' : 'stock' }] : []);
      },
      resolveSymbol(symbolName, onResolve) {
        const sym = String(symbolName || opts.symbol || 'SPY').trim().toUpperCase();
        const refPx = Number(opts.refPrice || 0);
        setTimeout(() => onResolve({
          name: sym,
          ticker: sym,
          description: `${sym} · PrismQuant Local Feed`,
          type: isCrypto ? 'crypto' : 'stock',
          session: '24x7',
          timezone: 'Etc/UTC',
          exchange: venue.toUpperCase(),
          minmov: 1,
          pricescale: _scaleForPrice(refPx),
          has_intraday: true,
          has_daily: true,
          has_weekly_and_monthly: true,
          supported_resolutions: supRes,
          data_status: 'streaming',
        }), 0);
      },
      async getBars(symbolInfo, resolution, periodParams, onHistory, onError) {
        try {
          if (!periodParams.firstDataRequest) { onHistory([], { noData: true }); return; }
          const resStr = String(resolution);
          const iv = resToIv[resStr] || opts.interval || '15m';
          const sym = String(symbolInfo.ticker || symbolInfo.name).toUpperCase();
          const q = new URLSearchParams({ market, symbol: sym, interval: iv, venue, limit: '260' });
          // 仅交易终端传入产品类型，普通图表继续使用原有行情接口。
          if (terminal) q.set('product_type', opts.product_type);
          const path = terminal ? '/api/terminal/klines?' : '/api/market/klines?';
          const res = await fetch(path + q.toString(), { cache: 'no-store' });
          const result = await res.json();
          const data = terminal ? result.klines : result;
          if (terminal && (!result.ok || result.venue !== venue || result.product_type !== opts.product_type ||
              !data?.ok || data.venue !== venue || data.product_type !== opts.product_type ||
              data.feed_source !== result.feed_source ||
              data.feed_source !== venue + (isCrypto ? '_' + opts.product_type + '_klines' : '_broker_live') ||
              data.symbol !== sym || data.market !== market || data.interval !== iv ||
              (opts.isCurrent && !opts.isCurrent()))) {
            onHistory([], { noData: true });
            return;
          }
          const bars = (Array.isArray(data.candles) ? data.candles : [])
            .map((c) => ({ time: Math.floor(Number(c.t)) * 1000, open: Number(c.o), high: Number(c.h), low: Number(c.l), close: Number(c.c), volume: Number(c.v) || 0 }))
            .filter((b) => b.time > 0 && Number.isFinite(b.close))
            .sort((a, b) => a.time - b.time);
          if (bars.length) {
            const lb = bars[bars.length - 1];
            lastBarsByKey.set(`${sym}|${resStr}`, lb);
            subs.forEach((s) => { if (s.symbol === sym && s.res === resStr) s.lastBar = lb; });
          }
          onHistory(bars, { noData: bars.length === 0 });
        } catch (err) {
          if (onError) onError(String(err));
        }
      },
      subscribeBars(symbolInfo, resolution, onRealtimeCallback, subscriberUID) {
        const sym = String(symbolInfo.ticker || symbolInfo.name).toUpperCase();
        const resStr = String(resolution);
        subs.set(subscriberUID, {
          symbol: sym,
          res: resStr,
          stepSec: resStepSec[resStr] || 900,
          cb: onRealtimeCallback,
          lastBar: lastBarsByKey.get(`${sym}|${resStr}`) || null,
        });
      },
      unsubscribeBars(subscriberUID) { subs.delete(subscriberUID); },
      resolutionOf(iv) { return ivToRes[String(iv || '15m').toLowerCase()] || '15'; },
    };
  }

  window.pqChartEngine = {
    version: '5.4.0',
    ensureLightweight: pqEnsureLightweightCharts,
    fetchByolStatus: pqFetchTvAdvancedStatus,
    ensureAdvancedScript: pqEnsureTvAdvancedScript,
    createHmmPrimitive: pqCreateHmmRegimePrimitive,
    createTvDatafeed: pqCreateTvDatafeed,
    dedupSortedBars: _dedupSortedBars,
    getPref() { return _TV_ENGINE.pref; },
    getEffectiveEngine() {
      if (_TV_ENGINE.pref === 'canvas') return 'canvas';
      if (_TV_ENGINE.pref === 'tv_advanced_byol' && _TV_ENGINE.byolStatus && _TV_ENGINE.byolStatus.byol_installed) return 'tv_advanced_byol';
      return 'lightweight';
    },
    setPref(mode, notify) {
      _TV_ENGINE.pref = _normChartEnginePref(mode);
      try { localStorage.setItem('pq_chart_engine', _TV_ENGINE.pref); } catch (_e) {}
      if (notify !== false) {
        _TV_ENGINE.listeners.forEach((fn) => { try { fn(_TV_ENGINE.pref); } catch (_e) {} });
      }
      return _TV_ENGINE.pref;
    },
    onChange(fn) {
      if (typeof fn === 'function') _TV_ENGINE.listeners.add(fn);
    },
    lwcLayoutOptions(isLight) {
      return {
        layout: {
          background: { type: 'solid', color: 'transparent' },
          textColor: isLight ? '#475569' : '#94a3b8',
          fontFamily: '"JetBrains Mono", "SFMono-Regular", Consolas, monospace',
          fontSize: 11,
          attributionLogo: false,
          panes: {
            separatorColor: isLight ? 'rgba(15,23,42,0.09)' : 'rgba(148,163,184,0.14)',
            separatorHoverColor: isLight ? 'rgba(0,113,227,0.28)' : 'rgba(56,189,248,0.34)',
            enableResize: true,
          },
        },
        grid: {
          vertLines: { color: isLight ? 'rgba(15,23,42,0.055)' : 'rgba(148,163,184,0.055)' },
          horzLines: { color: isLight ? 'rgba(15,23,42,0.055)' : 'rgba(148,163,184,0.055)' },
        },
        crosshair: {
          mode: 0,
          vertLine: { color: isLight ? 'rgba(15,23,42,0.28)' : 'rgba(148,163,184,0.36)', style: 2, labelBackgroundColor: isLight ? '#1e293b' : '#26344a' },
          horzLine: { color: isLight ? 'rgba(15,23,42,0.28)' : 'rgba(148,163,184,0.36)', style: 2, labelBackgroundColor: isLight ? '#1e293b' : '#26344a' },
        },
        rightPriceScale: {
          borderColor: isLight ? 'rgba(15,23,42,0.09)' : 'rgba(148,163,184,0.13)',
          minimumWidth: 54,
          scaleMargins: { top: 0.14, bottom: 0.08 },
        },
        timeScale: {
          borderColor: isLight ? 'rgba(15,23,42,0.09)' : 'rgba(148,163,184,0.13)',
          timeVisible: true,
          secondsVisible: false,
          rightOffset: 2,
          barSpacing: 10,
          minBarSpacing: 3.2,
          minimumHeight: 28,
          lockVisibleTimeRangeOnResize: true,
        },
      };
    },
    lwcThemeOptions(isLight) {
      return {
        layout: {
          background: { type: 'solid', color: 'transparent' },
          textColor: isLight ? '#475569' : '#94a3b8',
          panes: {
            separatorColor: isLight ? 'rgba(15,23,42,0.09)' : 'rgba(148,163,184,0.14)',
            separatorHoverColor: isLight ? 'rgba(0,113,227,0.28)' : 'rgba(56,189,248,0.34)',
          },
        },
        grid: {
          vertLines: { color: isLight ? 'rgba(15,23,42,0.055)' : 'rgba(148,163,184,0.055)' },
          horzLines: { color: isLight ? 'rgba(15,23,42,0.055)' : 'rgba(148,163,184,0.055)' },
        },
        crosshair: {
          vertLine: { color: isLight ? 'rgba(15,23,42,0.28)' : 'rgba(148,163,184,0.36)', labelBackgroundColor: isLight ? '#1e293b' : '#26344a' },
          horzLine: { color: isLight ? 'rgba(15,23,42,0.28)' : 'rgba(148,163,184,0.36)', labelBackgroundColor: isLight ? '#1e293b' : '#26344a' },
        },
        rightPriceScale: { borderColor: isLight ? 'rgba(15,23,42,0.09)' : 'rgba(148,163,184,0.13)' },
        timeScale: { borderColor: isLight ? 'rgba(15,23,42,0.09)' : 'rgba(148,163,184,0.13)' },
      };
    },
    fitOptimalRange(chart, hostEl, barCount) {
      if (!chart || !barCount) return;
      const apply = () => {
        try {
          const w = (hostEl && hostEl.clientWidth) ? hostEl.clientWidth : 960;
          const ideal = Math.max(42, Math.min(barCount, Math.floor(Math.max(320, w - 88) / 10.5)));
          chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, barCount - ideal), to: barCount + 3 });
        } catch (_e) {}
      };
      apply();
      if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
        window.requestAnimationFrame(() => window.requestAnimationFrame(apply));
      }
    },
  };

  /* ==================== 3. 高 DPI K 线图类（TradingView Lightweight Charts v5 + BYOL 专业版 + Canvas 兜底） ==================== */
  class PrismKlineChart {
    constructor(canvasEl, hudEl, scope) {
      this.canvas = canvasEl;
      this.hud = hudEl;
      this.scope = scope || 'tradfi';
      this.ctx = canvasEl ? canvasEl.getContext('2d') : null;
      this.candles = [];
      this.overlays = { position: null, markers: [] };
      this.interval = '15m';
      this.symbol = '';
      this.indicators = {
        ema: true,
        boll: false,
        vwap: false,
        regime: true,
        posLines: true,
        sub: 'vol', // 'vol' | 'macd' | 'rsi'
      };
      this.visibleCount = 88;
      this.rightOffset = 0; // 距离最右侧 K 线的偏移根数
      this.hoverIdx = -1;
      this.hoverX = -1;
      this.hoverY = -1;
      this._dragging = false;
      this._dragStartX = 0;
      this._dragStartOffset = 0;
      this._cache = {};
      this._width = 800;
      this._height = 420;
      this._tvHost = null;
      this._tvChart = null;
      this._tvSeries = {};
      this._tvPriceLines = [];
      this._tvMarkers = null;
      this._tvHmmSpec = { enabled: true, bars: [], regimes: [] };
      this._tvIdxMap = new Map();
      this._tvSubKey = '';
      this._advHost = null;
      this._advWidget = null;
      this._advFeed = null;
      this._advKey = '';
      this._bindEvents();
    }

    _bindEvents() {
      if (!this.canvas) return;
      const c = this.canvas;
      c.addEventListener('wheel', (e) => {
        if (!this.candles.length) return;
        e.preventDefault();
        const factor = e.deltaY > 0 ? 1.15 : 0.86;
        const nextCount = Math.max(24, Math.min(360, Math.round(this.visibleCount * factor)));
        if (nextCount !== this.visibleCount) {
          this.visibleCount = nextCount;
          this._clampOffset();
          this.render();
        }
      }, { passive: false });

      c.addEventListener('mousedown', (e) => {
        if (e.button !== 0 || !this.candles.length) return;
        this._dragging = true;
        this._dragStartX = e.clientX;
        this._dragStartOffset = this.rightOffset;
        c.style.cursor = 'grabbing';
      });

      window.addEventListener('mousemove', (e) => {
        if (this._dragging) {
          const dx = e.clientX - this._dragStartX;
          const plotW = Math.max(100, this._width - 78);
          const stepPx = plotW / Math.max(10, this.visibleCount);
          const deltaBars = Math.round(dx / Math.max(2, stepPx));
          this.rightOffset = this._dragStartOffset + deltaBars;
          this._clampOffset();
          this.render();
        }
      });

      window.addEventListener('mouseup', () => {
        if (this._dragging) {
          this._dragging = false;
          c.style.cursor = 'crosshair';
        }
      });

      c.addEventListener('mousemove', (e) => {
        if (this._dragging || !this.candles.length) return;
        const rect = c.getBoundingClientRect();
        this.hoverX = e.clientX - rect.left;
        this.hoverY = e.clientY - rect.top;
        this.render();
      });

      c.addEventListener('mouseleave', () => {
        this.hoverX = -1;
        this.hoverY = -1;
        this.hoverIdx = -1;
        this.render();
      });

      c.addEventListener('dblclick', () => {
        this.rightOffset = 0;
        this.visibleCount = 88;
        this.render();
      });

      if (typeof ResizeObserver !== 'undefined' && c.parentElement) {
        this._ro = new ResizeObserver(() => this.resize());
        this._ro.observe(c.parentElement);
      }
    }

    _destroyLwc() {
      if (this._tvChart) {
        try { this._tvChart.remove(); } catch (_e) {}
        this._tvChart = null;
      }
      this._tvSeries = {};
      this._tvPriceLines = [];
      this._tvMarkers = null;
      this._tvSubKey = '';
      if (this._tvHost) this._tvHost.style.display = 'none';
      if (this._tvSubBadge) this._tvSubBadge.style.display = 'none';
    }

    _destroyAdv() {
      if (this._advWidget) {
        try { this._advWidget.remove(); } catch (_e) {}
        this._advWidget = null;
      }
      this._advFeed = null;
      this._advKey = '';
      if (this._advHost) {
        this._advHost.innerHTML = '';
        this._advHost.style.display = 'none';
      }
    }

    _ensureTvContainers() {
      if (!this.canvas || !this.canvas.parentElement) return;
      const parent = this.canvas.parentElement;
      if (!this._tvHost) {
        const d = document.createElement('div');
        d.className = 'tv-lwc-host';
        d.style.display = 'none';
        d.addEventListener('dblclick', () => {
          if (this._tvChart && this.candles.length) {
            window.pqChartEngine.fitOptimalRange(this._tvChart, this._tvHost, this.candles.length);
            if (this.jumpBtn) this.jumpBtn.style.display = 'none';
          }
        });
        parent.insertBefore(d, this.canvas);
        this._tvHost = d;
      }
      if (!this._tvSubBadge) {
        const b = document.createElement('div');
        b.className = 'tv-sub-badge';
        b.style.display = 'none';
        parent.appendChild(b);
        this._tvSubBadge = b;
      }
      if (!this._advHost) {
        const d2 = document.createElement('div');
        d2.className = 'tv-adv-host';
        d2.id = 'tvAdvHost_' + this.scope + '_' + Math.random().toString(36).slice(2, 7);
        d2.style.display = 'none';
        parent.insertBefore(d2, this.canvas);
        this._advHost = d2;
      }
    }

    _renderLwc(resetRange) {
      const LC = typeof window !== 'undefined' ? window.LightweightCharts : null;
      if (!LC || typeof LC.createChart !== 'function' || !this.canvas || !this.canvas.parentElement) return false;
      this._ensureTvContainers();
      this._destroyAdv();
      this.canvas.style.display = 'none';
      this._tvHost.style.display = 'block';
      const isLight = document.documentElement.getAttribute('data-theme') === 'light';
      const baseOpt = window.pqChartEngine.lwcLayoutOptions(isLight);
      const subMode = this.indicators.sub || 'vol';

      let savedLogicalRange = null;
      if (this._tvChart && this._tvSubKey !== subMode) {
        try { savedLogicalRange = this._tvChart.timeScale().getVisibleLogicalRange(); } catch (_e) {}
        this._destroyLwc();
        this._tvHost.style.display = 'block';
      } else if (this._tvChart && !resetRange) {
        try { savedLogicalRange = this._tvChart.timeScale().getVisibleLogicalRange(); } catch (_e) {}
      }

      if (!this._tvChart) {
        this._tvChart = LC.createChart(this._tvHost, {
          ...baseOpt,
          autoSize: true,
          handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
          handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
        });
        const cs = this._tvChart.addSeries(LC.CandlestickSeries, {
          upColor: isLight ? '#059669' : '#10b981',
          downColor: isLight ? '#e11d48' : '#f43f5e',
          borderUpColor: isLight ? '#059669' : '#10b981',
          borderDownColor: isLight ? '#e11d48' : '#f43f5e',
          wickUpColor: isLight ? '#059669' : '#10b981',
          wickDownColor: isLight ? '#e11d48' : '#f43f5e',
        }, 0);
        cs.attachPrimitive(pqCreateHmmRegimePrimitive(() => this._tvHmmSpec));
        this._tvSeries.candles = cs;
        this._tvSeries.ema9 = this._tvChart.addSeries(LC.LineSeries, { color: '#f59e0b', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false }, 0);
        this._tvSeries.ema21 = this._tvChart.addSeries(LC.LineSeries, { color: '#38bdf8', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false }, 0);
        this._tvSeries.ema50 = this._tvChart.addSeries(LC.LineSeries, { color: '#c084fc', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false }, 0);
        this._tvSeries.bollUp = this._tvChart.addSeries(LC.LineSeries, { color: 'rgba(129,140,248,0.82)', lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false }, 0);
        this._tvSeries.bollMid = this._tvChart.addSeries(LC.LineSeries, { color: '#818cf8', lineWidth: 1.2, priceLineVisible: false, lastValueVisible: false }, 0);
        this._tvSeries.bollLo = this._tvChart.addSeries(LC.LineSeries, { color: 'rgba(129,140,248,0.82)', lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false }, 0);
        this._tvSeries.vwap = this._tvChart.addSeries(LC.LineSeries, { color: '#f472b6', lineWidth: 1.6, lineStyle: 1, priceLineVisible: false, lastValueVisible: false }, 0);
        if (typeof LC.createSeriesMarkers === 'function') {
          this._tvMarkers = LC.createSeriesMarkers(cs, []);
        }
        if (subMode === 'vol') {
          this._tvSeries.subVol = this._tvChart.addSeries(LC.HistogramSeries, { priceFormat: { type: 'volume' }, priceLineVisible: false, lastValueVisible: false }, 1);
        } else if (subMode === 'macd') {
          this._tvSeries.subHist = this._tvChart.addSeries(LC.HistogramSeries, { priceLineVisible: false, lastValueVisible: false }, 1);
          this._tvSeries.subDif = this._tvChart.addSeries(LC.LineSeries, { color: '#38bdf8', lineWidth: 1.4, priceLineVisible: false, lastValueVisible: false }, 1);
          this._tvSeries.subDea = this._tvChart.addSeries(LC.LineSeries, { color: '#f59e0b', lineWidth: 1.4, priceLineVisible: false, lastValueVisible: false }, 1);
        } else if (subMode === 'rsi') {
          this._tvSeries.subRsi6 = this._tvChart.addSeries(LC.LineSeries, { color: '#38bdf8', lineWidth: 1.4, priceLineVisible: false, lastValueVisible: false }, 1);
          this._tvSeries.subRsi14 = this._tvChart.addSeries(LC.LineSeries, { color: '#f59e0b', lineWidth: 1.4, priceLineVisible: false, lastValueVisible: false }, 1);
          this._tvSeries.subRsi14.createPriceLine({ price: 70, color: 'rgba(244,63,94,0.45)', lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
          this._tvSeries.subRsi14.createPriceLine({ price: 30, color: 'rgba(16,185,129,0.45)', lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
        }
        try {
          const panes = this._tvChart.panes();
          if (panes && panes[1] && typeof panes[1].setStretchFactor === 'function') {
            panes[1].setStretchFactor(0.28);
          }
        } catch (_e) {}
        this._tvSubKey = subMode;
        this._tvTheme = isLight;

        this._tvChart.subscribeCrosshairMove((param) => {
          if (!this.candles.length) return;
          if (!param || param.time == null) {
            this._updateHud(this.candles.length - 1);
            return;
          }
          const orig = this._tvIdxMap.get(Number(param.time));
          this._updateHud(orig != null ? orig : (this.candles.length - 1));
        });
        this._tvChart.timeScale().subscribeVisibleLogicalRangeChange((rng) => {
          if (this.jumpBtn && rng && this.candles.length) {
            this.jumpBtn.style.display = (this.candles.length - rng.to > 4) ? 'inline-flex' : 'none';
          }
        });
      } else if (this._tvTheme !== isLight) {
        this._tvTheme = isLight;
        this._tvChart.applyOptions(window.pqChartEngine.lwcThemeOptions(isLight));
        this._tvSeries.candles.applyOptions({
          upColor: isLight ? '#059669' : '#10b981',
          downColor: isLight ? '#e11d48' : '#f43f5e',
          borderUpColor: isLight ? '#059669' : '#10b981',
          borderDownColor: isLight ? '#e11d48' : '#f43f5e',
          wickUpColor: isLight ? '#059669' : '#10b981',
          wickDownColor: isLight ? '#e11d48' : '#f43f5e',
        });
      }

      const { bars, idxMap } = _dedupSortedBars(this.candles);
      this._tvIdxMap = idxMap;
      const hmm = this.overlays && this.overlays.hmm_regime && this.overlays.hmm_regime.ok ? this.overlays.hmm_regime : null;
      this._tvHmmSpec = {
        enabled: Boolean(this.indicators.regime && hmm && Array.isArray(hmm.regimes)),
        bars,
        regimes: hmm ? hmm.regimes : [],
      };
      this._tvSeries.candles.setData(bars.map((b) => ({ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close })));
      if (bars.length) {
        const lastPx = Number(bars[bars.length - 1].close || 0);
        const decs = lastPx >= 100 ? 2 : (lastPx >= 1 ? 2 : (lastPx >= 0.01 ? 4 : 6));
        const lblLen = Number.isFinite(lastPx) && lastPx > 0 ? lastPx.toFixed(decs).length : 6;
        const optMinW = Math.max(54, Math.min(78, Math.ceil(lblLen * 7.2) + 14));
        if (this._tvAxisMinW !== optMinW) {
          this._tvAxisMinW = optMinW;
          this._tvChart.applyOptions({ rightPriceScale: { minimumWidth: optMinW } });
        }
      }

      const mapLine = (arr) => {
        if (!Array.isArray(arr)) return [];
        const pts = [];
        for (const b of bars) {
          const v = arr[b.origIdx];
          if (v != null && Number.isFinite(Number(v))) pts.push({ time: b.time, value: Number(v) });
        }
        return pts;
      };
      this._tvSeries.ema9.setData(this.indicators.ema ? mapLine(this._cache.ema9) : []);
      this._tvSeries.ema21.setData(this.indicators.ema ? mapLine(this._cache.ema21) : []);
      this._tvSeries.ema50.setData(this.indicators.ema ? mapLine(this._cache.ema50) : []);
      this._tvSeries.bollUp.setData(this.indicators.boll && this._cache.boll ? mapLine(this._cache.boll.upper) : []);
      this._tvSeries.bollMid.setData(this.indicators.boll && this._cache.boll ? mapLine(this._cache.boll.mid) : []);
      this._tvSeries.bollLo.setData(this.indicators.boll && this._cache.boll ? mapLine(this._cache.boll.lower) : []);
      this._tvSeries.vwap.setData(this.indicators.vwap ? mapLine(this._cache.vwap) : []);

      if (subMode === 'vol' && this._tvSeries.subVol) {
        this._tvSeries.subVol.setData(bars.map((b) => ({
          time: b.time,
          value: b.volume,
          color: b.close >= b.open ? (isLight ? 'rgba(5,150,105,0.42)' : 'rgba(16,185,129,0.42)') : (isLight ? 'rgba(225,29,72,0.42)' : 'rgba(244,63,94,0.42)'),
        })));
      } else if (subMode === 'macd' && this._tvSeries.subHist && this._cache.macd) {
        this._tvSeries.subDif.setData(mapLine(this._cache.macd.dif));
        this._tvSeries.subDea.setData(mapLine(this._cache.macd.dea));
        this._tvSeries.subHist.setData(bars.map((b) => {
          const v = this._cache.macd.hist[b.origIdx];
          return v != null && Number.isFinite(v) ? { time: b.time, value: v, color: v >= 0 ? 'rgba(16,185,129,0.58)' : 'rgba(244,63,94,0.58)' } : null;
        }).filter(Boolean));
      } else if (subMode === 'rsi' && this._tvSeries.subRsi6) {
        this._tvSeries.subRsi6.setData(mapLine(this._cache.rsi6));
        this._tvSeries.subRsi14.setData(mapLine(this._cache.rsi14));
      }

      for (const pl of this._tvPriceLines) {
        try { this._tvSeries.candles.removePriceLine(pl); } catch (_e) {}
      }
      this._tvPriceLines = [];
      const pos = this.indicators.posLines && this.overlays ? this.overlays.position : null;
      if (pos) {
        const addPL = (price, color, title, style) => {
          const p = Number(price);
          if (!Number.isFinite(p) || p <= 0) return;
          this._tvPriceLines.push(this._tvSeries.candles.createPriceLine({ price: p, color, lineWidth: 1.4, lineStyle: style, axisLabelVisible: true, title }));
        };
        addPL(pos.entry_price, '#38bdf8', 'ENTRY', 0);
        addPL(pos.stop_loss, '#f43f5e', 'STOP', 2);
        addPL(pos.take_profit, '#10b981', 'TP', 2);
        addPL(pos.liq_price, '#f59e0b', 'LIQ', 3);
      }
      if (this._tvMarkers) {
        const mks = [];
        if (this.indicators.posLines && this.overlays && Array.isArray(this.overlays.markers) && bars.length) {
          for (const mk of this.overlays.markers) {
            const mt = Math.floor(Number(mk.t || mk.time || 0));
            if (!mt) continue;
            let nearest = bars[0];
            let bestD = Math.abs(bars[0].time - mt);
            for (const b of bars) {
              const d = Math.abs(b.time - mt);
              if (d < bestD) { bestD = d; nearest = b; }
            }
            const side = String(mk.side || mk.type || '').toUpperCase();
            const isBuy = side.includes('BUY') || side.includes('LONG');
            mks.push({
              time: nearest.time,
              position: isBuy ? 'belowBar' : 'aboveBar',
              color: isBuy ? '#10b981' : '#f43f5e',
              shape: isBuy ? 'arrowUp' : 'arrowDown',
              text: String(mk.label || (isBuy ? 'B' : 'S')).slice(0, 14),
            });
          }
          mks.sort((a, b) => a.time - b.time);
        }
        try { this._tvMarkers.setMarkers(mks); } catch (_e) {}
      }

      if (this._tvSubBadge) {
        const badgeLbl = subMode === 'macd' ? 'MACD (12, 26, 9)' : (subMode === 'rsi' ? 'RSI (6, 14)' : 'VOL');
        this._tvSubBadge.textContent = badgeLbl;
        this._tvSubBadge.style.display = 'inline-flex';
      }

      if (savedLogicalRange && bars.length) {
        try { this._tvChart.timeScale().setVisibleLogicalRange(savedLogicalRange); } catch (_e) {}
      } else if (resetRange && bars.length) {
        window.pqChartEngine.fitOptimalRange(this._tvChart, this._tvHost, bars.length);
      }
      this._updateHud(this.candles.length - 1);
      return true;
    }

    async _renderAdvByol() {
      const stateRef = _STATE[this.scope] || _STATE.tradfi;
      const isLight = document.documentElement.getAttribute('data-theme') === 'light';
      const lang = (typeof currentLang === 'function' && String(currentLang()).startsWith('zh')) ? 'zh' : 'en';
      const key = `${this.scope}|${stateRef.venue}|${this.symbol}|${this.interval}|${isLight ? 'L' : 'D'}|${lang}`;
      if (this._advWidget && this._advKey === key) return true;
      if (this._advPendingKey === key) return true;
      this._advPendingKey = key;
      const st = await pqFetchTvAdvancedStatus(false);
      if (!st || !st.byol_installed || !st.byol_entry) {
        if (this._advPendingKey === key) this._advPendingKey = '';
        return false;
      }
      const TV = await pqEnsureTvAdvancedScript(st.byol_entry);
      if (!TV || typeof TV.widget !== 'function') {
        if (this._advPendingKey === key) this._advPendingKey = '';
        return false;
      }
      if (window.pqChartEngine.getEffectiveEngine() !== 'tv_advanced_byol' || this._advPendingKey !== key) return false;
      this._ensureTvContainers();
      this._destroyLwc();
      this.canvas.style.display = 'none';
      this._destroyAdv();
      this._advHost.style.display = 'block';
      const refPrice = this.candles.length ? Number(this.candles[this.candles.length - 1].c) : 0;
      const feed = pqCreateTvDatafeed({ market: stateRef.market, venue: stateRef.venue, symbol: this.symbol, interval: this.interval, refPrice });
      this._advFeed = feed;
      this._advKey = key;
      try {
        this._advWidget = new TV.widget({
          container: this._advHost.id,
          symbol: this.symbol || 'SPY',
          interval: feed.resolutionOf(this.interval),
          datafeed: feed,
          library_path: st.byol_library_path || '/tv-advanced/charting_library/',
          locale: lang,
          theme: isLight ? 'Light' : 'Dark',
          autosize: true,
          disabled_features: ['use_localstorage_for_settings', 'header_symbol_search'],
          enabled_features: ['study_templates'],
        });
        this._advPendingKey = '';
        return true;
      } catch (_e) {
        this._advPendingKey = '';
        this._destroyAdv();
        return false;
      }
    }

    resize() {
      const mode = window.pqChartEngine.getEffectiveEngine();
      if (mode === 'lightweight' && this._tvChart) {
        this._tvChart.applyOptions({ autoSize: true });
        return;
      }
      if (mode === 'tv_advanced_byol' && this._advWidget) return;
      if (!this.canvas || !this.canvas.parentElement) return;
      const rect = this.canvas.parentElement.getBoundingClientRect();
      const w = Math.max(320, Math.floor(rect.width));
      const h = Math.max(280, Math.floor(rect.height || 420));
      const dpr = Math.min(2.5, window.devicePixelRatio || 1);
      this._width = w;
      this._height = h;
      this.canvas.width = Math.floor(w * dpr);
      this.canvas.height = Math.floor(h * dpr);
      this.canvas.style.width = w + 'px';
      this.canvas.style.height = h + 'px';
      if (this.ctx) {
        this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      }
      this.render();
    }

    setData(payload) {
      const nextSym = payload.symbol || '';
      const nextIv = payload.interval || '15m';
      const sameView = (this.symbol === nextSym && this.interval === nextIv && this.candles.length > 0);
      this.candles = Array.isArray(payload.candles) ? payload.candles : [];
      this.overlays = payload.overlays || { position: null, markers: [] };
      this.interval = nextIv;
      this.symbol = nextSym;
      if (!sameView) {
        this.rightOffset = 0;
      }
      this._recomputeIndicators();
      this._clampOffset();
      this._pendingResetRange = !sameView;
      this.resize();
      this.render();
    }

    updateLivePrice(price, tsMs, expectedSymbol) {
      const px = Number(price);
      if (!Number.isFinite(px) || px <= 0 || !this.candles.length) return { changed: false, rolled: false, dir: 0 };
      if (expectedSymbol && String(this.symbol || '').toUpperCase() !== String(expectedSymbol).toUpperCase()) {
        return { changed: false, rolled: false, dir: 0 };
      }
      const last = this.candles[this.candles.length - 1];
      if (!last) return { changed: false, rolled: false, dir: 0 };
      const prevPx = Number(last.c);
      // 跨标的/坏包价格防呆：单次实时 tick 偏离上一收盘 >45% 直接拒收，杜绝画出 -97% 假断头铡
      if (prevPx > 0 && (px < prevPx * 0.55 || px > prevPx * 1.80)) {
        return { changed: false, rolled: false, dir: 0 };
      }
      const ivMap = { '1m': 60, '5m': 300, '15m': 900, '1h': 3600, '4h': 14400, '1d': 86400, '1w': 604800, '1mo': 2592000 };
      const stepSec = ivMap[String(this.interval || '15m').toLowerCase()] || 900;
      const nowSec = (Number(tsMs) > 1e12 ? Math.floor(Number(tsMs) / 1000) : Math.floor(Date.now() / 1000));
      const bucketTs = Math.floor(nowSec / stepSec) * stepSec;

      let rolled = false;
      // 若跨入新的 K 线周期时间桶（且不超过 1 个正常跨度避免休市空跳），自动切出一根新实时蜡烛
      if (stepSec <= 14400 && bucketTs > last.t && (bucketTs - last.t) <= stepSec * 2) {
        this.candles.push({ t: bucketTs, o: px, h: px, l: px, c: px, v: 0 });
        if (this.candles.length > 1000) this.candles.shift();
        rolled = true;
      } else {
        if (Math.abs(prevPx - px) < 1e-12) return { changed: false, rolled: false, dir: 0 };
        last.c = px;
        if (px > last.h) last.h = px;
        if (px < last.l) last.l = px;
      }
      this._recomputeIndicators();
      if (this._advFeed) {
        this._advFeed._pushLive(this.symbol, px, nowSec);
      } else if (!rolled && this._tvChart && this._tvSeries.candles && window.pqChartEngine.getEffectiveEngine() === 'lightweight') {
        const latest = this.candles[this.candles.length - 1];
        const lt = Math.floor(Number(latest.t));
        try {
          this._tvSeries.candles.update({ time: lt, open: Number(latest.o), high: Number(latest.h), low: Number(latest.l), close: Number(latest.c) });
          this._tvIdxMap.set(lt, this.candles.length - 1);
          this._updateHud(this.candles.length - 1);
        } catch (_e) {
          this.render();
        }
      } else {
        this.render();
      }
      const dir = px > prevPx ? 1 : (px < prevPx ? -1 : 0);
      return { changed: true, rolled, dir };
    }

    _recomputeIndicators() {
      const closes = this.candles.map((c) => Number(c.c));
      this._cache = {
        ema9: calcEMA(closes, 9),
        ema21: calcEMA(closes, 21),
        ema50: calcEMA(closes, 50),
        boll: calcBOLL(closes, 20, 2),
        vwap: calcVWAP(this.candles),
        macd: calcMACD(closes, 12, 26, 9),
        rsi6: calcRSI(closes, 6),
        rsi14: calcRSI(closes, 14),
      };
    }

    _clampOffset() {
      const maxOff = Math.max(0, this.candles.length - Math.min(this.visibleCount, this.candles.length));
      this.rightOffset = Math.max(0, Math.min(maxOff, this.rightOffset));
      if (this.jumpBtn) {
        this.jumpBtn.style.display = this.rightOffset > 2 ? 'inline-flex' : 'none';
      }
    }

    render() {
      if (!this.canvas) return;
      const mode = window.pqChartEngine.getEffectiveEngine();
      if (mode === 'tv_advanced_byol') {
        this._renderAdvByol().then((ok) => {
          if (!ok) {
            const rst = Boolean(this._pendingResetRange);
            this._pendingResetRange = false;
            if (!this._renderLwc(rst)) this._renderCanvasFallback();
          }
        });
        return;
      }
      if (mode === 'lightweight') {
        const rst = Boolean(this._pendingResetRange);
        this._pendingResetRange = false;
        if (this._renderLwc(rst)) return;
        pqEnsureLightweightCharts().then((lc) => { if (lc && this.candles.length) this.render(); });
      }
      this._destroyLwc();
      this._destroyAdv();
      this.canvas.style.display = 'block';
      this._renderCanvasFallback();
    }

    _renderCanvasFallback() {
      if (!this.ctx) return;
      const ctx = this.ctx;
      const W = this._width;
      const H = this._height;
      const pal = readThemePalette();

      ctx.clearRect(0, 0, W, H);
      ctx.fillStyle = pal.bg;
      ctx.fillRect(0, 0, W, H);

      const n = this.candles.length;
      if (n === 0) {
        this._updateHud(-1);
        return;
      }

      const padL = 12;
      const padR = 76;
      const padT = 46;
      const padB = 26;
      const subH = Math.max(72, Math.round((H - padT - padB) * 0.24));
      const gapH = 14;
      const mainH = H - padT - padB - subH - gapH;
      const plotW = Math.max(80, W - padL - padR);
      const mainTop = padT;
      const mainBot = mainTop + mainH;
      const subTop = mainBot + gapH;
      const subBot = subTop + subH;

      const visN = Math.min(this.visibleCount, n);
      const endIdx = n - this.rightOffset;
      const startIdx = Math.max(0, endIdx - visN);
      const sliceLen = Math.max(1, endIdx - startIdx);
      const stepX = plotW / sliceLen;
      const barW = Math.max(2, Math.min(18, Math.floor(stepX * 0.72)));

      // 计算主图 Y 轴范围
      let minP = Infinity;
      let maxP = -Infinity;
      for (let i = startIdx; i < endIdx; i++) {
        const c = this.candles[i];
        if (c.l < minP) minP = c.l;
        if (c.h > maxP) maxP = c.h;
        if (this.indicators.boll && this._cache.boll) {
          const u = this._cache.boll.upper[i];
          const lo = this._cache.boll.lower[i];
          if (u != null && u > maxP) maxP = u;
          if (lo != null && lo < minP) minP = lo;
        }
      }
      // 尽量把活跃持仓 Entry / SL / TP 纳入可视范围（不超过 35% 拉伸以免压扁 K 线）
      const pos = this.indicators.posLines ? (this.overlays && this.overlays.position) : null;
      if (pos && Number.isFinite(minP) && Number.isFinite(maxP)) {
        const span0 = Math.max(maxP - minP, maxP * 0.005);
        [pos.entry, pos.stop, pos.tp].forEach((lv) => {
          const v = Number(lv);
          if (v > 0 && v >= minP - span0 * 0.45 && v <= maxP + span0 * 0.45) {
            if (v < minP) minP = v;
            if (v > maxP) maxP = v;
          }
        });
      }
      if (!Number.isFinite(minP) || !Number.isFinite(maxP)) return;
      const pPad = Math.max((maxP - minP) * 0.08, maxP * 0.002, 1e-6);
      minP -= pPad;
      maxP += pPad;

      const yOf = (p) => mainTop + ((maxP - p) / (maxP - minP)) * mainH;
      const xOf = (idx) => padL + (idx - startIdx + 0.5) * stepX;

      // 1) 主图网格线与价格刻度
      ctx.font = '11px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
      ctx.strokeStyle = pal.grid;
      ctx.lineWidth = 1;
      const gridRows = 5;
      for (let r = 0; r <= gridRows; r++) {
        const y = Math.floor(mainTop + (mainH * r) / gridRows) + 0.5;
        const pv = maxP - ((maxP - minP) * r) / gridRows;
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(W - padR, y);
        ctx.stroke();
        ctx.fillStyle = pal.axisText;
        ctx.textAlign = 'left';
        ctx.fillText(fmtKlinePrice(pv), W - padR + 6, y + 3.5);
      }

      // 主图/副图分割线、右侧价格轴分割线与底部时间轴分割线
      ctx.strokeStyle = pal.divider;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(0, Math.floor(mainBot + gapH / 2) + 0.5);
      ctx.lineTo(W, Math.floor(mainBot + gapH / 2) + 0.5);
      ctx.moveTo(Math.floor(W - padR) + 0.5, 0);
      ctx.lineTo(Math.floor(W - padR) + 0.5, subBot);
      ctx.moveTo(0, Math.floor(subBot) + 0.5);
      ctx.lineTo(W, Math.floor(subBot) + 0.5);
      ctx.stroke();

      // 2) 时间轴垂直网格与刻度
      const targetTicks = Math.max(4, Math.min(8, Math.floor(plotW / 115)));
      const tickStep = Math.max(1, Math.floor(sliceLen / targetTicks));
      ctx.fillStyle = pal.axisText;
      ctx.textAlign = 'center';
      for (let i = startIdx; i < endIdx; i += tickStep) {
        const x = Math.floor(xOf(i)) + 0.5;
        ctx.strokeStyle = pal.grid;
        ctx.beginPath();
        ctx.moveTo(x, mainTop);
        ctx.lineTo(x, subBot);
        ctx.stroke();
        ctx.fillText(fmtKlineTime(this.candles[i].t, this.interval, false), x, H - 7);
      }

      // 2.5) HMM 4-State Regime 半透明背景区间带（位于网格之后、布林带与蜡烛之前）
      const hmm = this.indicators.regime && this.overlays && this.overlays.hmm_regime && this.overlays.hmm_regime.ok
        ? this.overlays.hmm_regime
        : null;
      if (hmm && Array.isArray(hmm.segments) && hmm.segments.length) {
        const regLabels = {
          trend_up: 'UP',
          trend_down: 'DN',
          range: 'RNG',
          high_vol: 'HVOL',
        };
        for (let s = 0; s < hmm.segments.length; s++) {
          const seg = hmm.segments[s];
          const s0 = Math.max(startIdx, Number(seg.start_idx));
          const s1 = Math.min(endIdx - 1, Number(seg.end_idx));
          if (s1 < s0) continue;
          const x1 = Math.max(padL, padL + (s0 - startIdx) * stepX);
          const x2 = Math.min(W - padR, padL + (s1 - startIdx + 1) * stepX);
          const segW = x2 - x1;
          if (segW <= 0.5) continue;
          const rk = seg.regime || 'range';
          ctx.fillStyle = (pal.regimeBg && pal.regimeBg[rk]) || 'rgba(100,116,139,0.08)';
          ctx.fillRect(x1, mainTop, segW, mainH);
          ctx.fillStyle = (pal.regimeStroke && pal.regimeStroke[rk]) || '#64748b';
          ctx.fillRect(x1, mainTop, segW, 2.5);
          if (segW >= 34) {
            ctx.font = 'bold 9.5px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
            ctx.textAlign = 'left';
            ctx.fillText(regLabels[rk] || rk, x1 + 4, mainTop + 12.5);
          }
        }
      }

      // 3) 布林带填充与上下中轨
      if (this.indicators.boll && this._cache.boll) {
        const { upper, mid, lower } = this._cache.boll;
        ctx.fillStyle = pal.bollFill;
        ctx.beginPath();
        let started = false;
        const lowerPts = [];
        for (let i = startIdx; i < endIdx; i++) {
          if (upper[i] == null || lower[i] == null) continue;
          const x = xOf(i);
          if (!started) {
            ctx.moveTo(x, yOf(upper[i]));
            started = true;
          } else {
            ctx.lineTo(x, yOf(upper[i]));
          }
          lowerPts.push([x, yOf(lower[i])]);
        }
        if (started && lowerPts.length > 1) {
          for (let j = lowerPts.length - 1; j >= 0; j--) {
            ctx.lineTo(lowerPts[j][0], lowerPts[j][1]);
          }
          ctx.closePath();
          ctx.fill();
        }
        this._drawLineSeries(upper, startIdx, endIdx, xOf, yOf, pal.bollLine, 1);
        this._drawLineSeries(mid, startIdx, endIdx, xOf, yOf, pal.bollLine, 1, [3, 3]);
        this._drawLineSeries(lower, startIdx, endIdx, xOf, yOf, pal.bollLine, 1);
      }

      // 4) K 线蜡烛实体与上下影线
      for (let i = startIdx; i < endIdx; i++) {
        const c = this.candles[i];
        const x = xOf(i);
        const cx = Math.floor(x) + 0.5;
        const isUp = c.c >= c.o;
        const col = isUp ? pal.up : pal.down;
        const yH = yOf(c.h);
        const yL = yOf(c.l);
        const yO = yOf(c.o);
        const yC = yOf(c.c);
        const bodyTop = Math.min(yO, yC);
        const bodyH = Math.max(1.2, Math.abs(yC - yO));

        ctx.strokeStyle = col;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(cx, yH);
        ctx.lineTo(cx, yL);
        ctx.stroke();

        ctx.fillStyle = col;
        ctx.fillRect(Math.round(x - barW / 2), bodyTop, barW, bodyH);
      }

      // 5) EMA 与 VWAP 叠层线
      if (this.indicators.ema) {
        this._drawLineSeries(this._cache.ema9, startIdx, endIdx, xOf, yOf, pal.ema9, 1.3);
        this._drawLineSeries(this._cache.ema21, startIdx, endIdx, xOf, yOf, pal.ema21, 1.3);
        this._drawLineSeries(this._cache.ema50, startIdx, endIdx, xOf, yOf, pal.ema50, 1.2);
      }
      if (this.indicators.vwap) {
        this._drawLineSeries(this._cache.vwap, startIdx, endIdx, xOf, yOf, pal.vwap, 1.35, [5, 3]);
      }

      // 6) 活跃持仓价位线（Entry / SL / BE / TRAIL / TP / LIQ）
      if (pos) {
        const drawPosLine = (price, label, lineColor, tagColor, dashed) => {
          const pv = Number(price);
          if (!pv || pv < minP || pv > maxP) return;
          const y = Math.floor(yOf(pv)) + 0.5;
          ctx.save();
          ctx.strokeStyle = lineColor;
          ctx.lineWidth = 1.25;
          if (dashed) ctx.setLineDash([5, 4]);
          ctx.beginPath();
          ctx.moveTo(padL, y);
          ctx.lineTo(W - padR, y);
          ctx.stroke();
          ctx.restore();

          // 左侧圆角标签芯片 + 右侧圆角价格标签（暗黑模式下使用沉稳高对比深底）
          ctx.font = 'bold 10px ui-monospace, SFMono-Regular, Menlo, monospace';
          const tagW = ctx.measureText(label).width + 12;
          ctx.fillStyle = tagColor || lineColor;
          fillRoundRect(ctx, padL + 4, y - 9, tagW, 17, 4);
          ctx.fillStyle = '#f8fafc';
          ctx.textAlign = 'left';
          ctx.fillText(label, padL + 10, y + 3);

          ctx.fillStyle = tagColor || lineColor;
          fillRoundRect(ctx, W - padR + 3, y - 9, padR - 6, 17, 4);
          ctx.fillStyle = '#f8fafc';
          ctx.fillText(fmtKlinePrice(pv), W - padR + 7, y + 3.5);
        };

        const sideTxt = `${pos.side || 'LONG'}${pos.leverage > 1 ? ' ' + pos.leverage + 'x' : ''}`;
        drawPosLine(pos.entry, `ENTRY ${sideTxt}`, pal.entryLine, pal.entryTag, false);
        const isBe = pos.stop_label === 'BE' || pos.stop_label === 'TRAIL';
        drawPosLine(pos.stop, pos.stop_label || 'SL', isBe ? pal.beLine : pal.slLine, isBe ? pal.beTag : pal.slTag, true);
        drawPosLine(pos.tp, 'TP', pal.tpLine, pal.tpTag, true);
        if (pos.liq > 0) drawPosLine(pos.liq, 'LIQ', pal.liqLine, pal.liqTag, true);
      }

      // 7) 历史买卖点标记（B/S 箭头）
      if (this.indicators.posLines && this.overlays && Array.isArray(this.overlays.markers)) {
        const tStart = this.candles[startIdx].t;
        const tEnd = this.candles[endIdx - 1].t;
        const ivSec = Math.max(60, sliceLen > 1 ? Math.abs(this.candles[endIdx - 1].t - this.candles[endIdx - 2].t) : 900);
        for (const mk of this.overlays.markers) {
          if (mk.t < tStart - ivSec || mk.t > tEnd + ivSec) continue;
          let bestI = startIdx;
          let bestDiff = Infinity;
          for (let i = startIdx; i < endIdx; i++) {
            const diff = Math.abs(this.candles[i].t - mk.t);
            if (diff < bestDiff) {
              bestDiff = diff;
              bestI = i;
            }
          }
          const c = this.candles[bestI];
          const x = xOf(bestI);
          const isBuy = String(mk.side || 'BUY').toUpperCase() === 'BUY';
          const col = isBuy ? pal.up : pal.down;
          const yAnchor = isBuy ? Math.min(mainBot - 12, yOf(c.l) + 12) : Math.max(mainTop + 12, yOf(c.h) - 12);

          ctx.fillStyle = col;
          ctx.beginPath();
          if (isBuy) {
            ctx.moveTo(x, yAnchor - 6);
            ctx.lineTo(x - 5, yAnchor + 3);
            ctx.lineTo(x + 5, yAnchor + 3);
          } else {
            ctx.moveTo(x, yAnchor + 6);
            ctx.lineTo(x - 5, yAnchor - 3);
            ctx.lineTo(x + 5, yAnchor - 3);
          }
          ctx.closePath();
          ctx.fill();

          ctx.font = 'bold 9.5px ui-monospace, SFMono-Regular, monospace';
          ctx.textAlign = 'center';
          ctx.fillText(isBuy ? 'B' : 'S', x, isBuy ? yAnchor + 13 : yAnchor - 6);
        }
      }

      // 8) 最新现价动态水平虚线与标牌
      const lastC = this.candles[n - 1];
      if (lastC && lastC.c >= minP && lastC.c <= maxP) {
        const ly = Math.floor(yOf(lastC.c)) + 0.5;
        const isUpLast = lastC.c >= lastC.o;
        const lCol = isUpLast ? pal.up : pal.down;
        const tagFill = isUpLast ? pal.upTag : pal.downTag;
        ctx.save();
        ctx.strokeStyle = lCol;
        ctx.setLineDash([2, 3]);
        ctx.beginPath();
        ctx.moveTo(padL, ly);
        ctx.lineTo(W - padR, ly);
        ctx.stroke();
        ctx.restore();

        ctx.fillStyle = tagFill;
        fillRoundRect(ctx, W - padR + 3, ly - 9, padR - 6, 18, 4);
        ctx.fillStyle = '#f8fafc';
        ctx.font = 'bold 11px ui-monospace, SFMono-Regular, Menlo, monospace';
        ctx.textAlign = 'left';
        ctx.fillText(fmtKlinePrice(lastC.c), W - padR + 7, ly + 3.5);
      }

      // 9) 计算当前焦点 K 线索引并绘制副图（含副图左上角实时指标读数）
      let activeIdx = n - 1;
      const inPlot = this.hoverX >= padL && this.hoverX <= W - padR && this.hoverY >= mainTop && this.hoverY <= subBot;
      if (inPlot) {
        const rel = Math.floor((this.hoverX - padL) / stepX);
        activeIdx = Math.max(startIdx, Math.min(endIdx - 1, startIdx + rel));
        this.hoverIdx = activeIdx;
      }

      this._renderSubPane(ctx, pal, startIdx, endIdx, activeIdx, xOf, barW, padL, W - padR, subTop, subBot);

      // 10) 十字准星与圆角高亮标牌
      if (inPlot) {
        const hIdx = activeIdx;
        const hx = Math.floor(xOf(hIdx)) + 0.5;
        const hy = Math.floor(this.hoverY) + 0.5;

        ctx.save();
        ctx.strokeStyle = pal.crosshair;
        ctx.setLineDash([4, 4]);
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(hx, mainTop);
        ctx.lineTo(hx, subBot);
        ctx.moveTo(padL, hy);
        ctx.lineTo(W - padR, hy);
        ctx.stroke();
        ctx.restore();

        // 价格轴十字高亮标牌
        if (this.hoverY >= mainTop && this.hoverY <= mainBot) {
          const hp = maxP - ((this.hoverY - mainTop) / mainH) * (maxP - minP);
          ctx.fillStyle = pal.tagBg;
          fillRoundRect(ctx, W - padR + 3, hy - 9, padR - 6, 18, 4);
          ctx.fillStyle = pal.tagText;
          ctx.font = '11px ui-monospace, SFMono-Regular, Menlo, monospace';
          ctx.textAlign = 'left';
          ctx.fillText(fmtKlinePrice(hp), W - padR + 7, hy + 3.5);
        }

        // 时间轴十字高亮标牌
        const tStr = fmtKlineTime(this.candles[hIdx].t, this.interval, false);
        ctx.font = '10.5px ui-monospace, SFMono-Regular, Menlo, monospace';
        const tw = ctx.measureText(tStr).width + 14;
        const tx = Math.max(padL, Math.min(W - padR - tw, hx - tw / 2));
        ctx.fillStyle = pal.tagBg;
        fillRoundRect(ctx, tx, H - 20, tw, 17, 4);
        ctx.fillStyle = pal.tagText;
        ctx.textAlign = 'center';
        ctx.fillText(tStr, tx + tw / 2, H - 8);
      }

      this._updateHud(activeIdx);
    }

    _drawLineSeries(arr, startIdx, endIdx, xOf, yOf, color, lineWidth, dash) {
      if (!arr) return;
      const ctx = this.ctx;
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = lineWidth || 1.2;
      if (dash) ctx.setLineDash(dash);
      ctx.beginPath();
      let started = false;
      for (let i = startIdx; i < endIdx; i++) {
        const v = arr[i];
        if (v == null || !Number.isFinite(v)) continue;
        const x = xOf(i);
        const y = yOf(v);
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
      }
      ctx.stroke();
      ctx.restore();
    }

    _renderSubPane(ctx, pal, startIdx, endIdx, activeIdx, xOf, barW, leftX, rightX, topY, botY) {
      const h = botY - topY;
      const mode = this.indicators.sub || 'vol';
      const fIdx = Math.max(0, Math.min(this.candles.length - 1, activeIdx));
      ctx.font = '10.5px ui-monospace, SFMono-Regular, Menlo, monospace';

      if (mode === 'vol') {
        let maxV = 0;
        for (let i = startIdx; i < endIdx; i++) {
          if (this.candles[i].v > maxV) maxV = this.candles[i].v;
        }
        maxV = maxV > 0 ? maxV * 1.22 : 1;
        for (let i = startIdx; i < endIdx; i++) {
          const c = this.candles[i];
          const x = xOf(i);
          const bh = Math.max(1, (c.v / maxV) * (h - 14));
          ctx.fillStyle = c.c >= c.o ? pal.upVol : pal.downVol;
          ctx.fillRect(Math.round(x - barW / 2), botY - bh, barW, bh);
        }
        const curV = this.candles[fIdx] ? this.candles[fIdx].v : 0;
        ctx.fillStyle = pal.axisText;
        ctx.textAlign = 'left';
        ctx.fillText('VOL  ' + fmtKlineVol(curV), leftX + 2, topY + 11);
        ctx.fillText(fmtKlineVol(maxV / 1.22), rightX + 6, topY + 11);
      } else if (mode === 'macd' && this._cache.macd) {
        const { dif, dea, hist } = this._cache.macd;
        let maxAbs = 1e-6;
        for (let i = startIdx; i < endIdx; i++) {
          maxAbs = Math.max(maxAbs, Math.abs(dif[i] || 0), Math.abs(dea[i] || 0), Math.abs(hist[i] || 0));
        }
        maxAbs *= 1.24;
        const midY = topY + h / 2 + 4;
        const yM = (v) => midY - (v / maxAbs) * (h / 2 - 8);
        ctx.strokeStyle = pal.grid;
        ctx.beginPath();
        ctx.moveTo(leftX, Math.floor(midY) + 0.5);
        ctx.lineTo(rightX, Math.floor(midY) + 0.5);
        ctx.stroke();
        for (let i = startIdx; i < endIdx; i++) {
          const hv = hist[i] || 0;
          const x = xOf(i);
          const yh = yM(hv);
          ctx.fillStyle = hv >= 0 ? pal.upVol : pal.downVol;
          ctx.fillRect(Math.round(x - barW / 2), Math.min(midY, yh), barW, Math.max(1, Math.abs(yh - midY)));
        }
        this._drawLineSeries(dif, startIdx, endIdx, xOf, yM, pal.ema9, 1.25);
        this._drawLineSeries(dea, startIdx, endIdx, xOf, yM, pal.ema21, 1.25);
        const dv = (dif[fIdx] || 0).toFixed(2);
        const ev = (dea[fIdx] || 0).toFixed(2);
        const hv0 = (hist[fIdx] || 0).toFixed(2);
        ctx.textAlign = 'left';
        ctx.fillStyle = pal.axisText;
        ctx.fillText('MACD(12,26,9)', leftX + 2, topY + 11);
        ctx.fillStyle = pal.ema9;
        ctx.fillText(`DIF ${dv}`, leftX + 94, topY + 11);
        ctx.fillStyle = pal.ema21;
        ctx.fillText(`DEA ${ev}`, leftX + 168, topY + 11);
        ctx.fillStyle = Number(hv0) >= 0 ? pal.up : pal.down;
        ctx.fillText(`HIST ${Number(hv0) >= 0 ? '+' : ''}${hv0}`, leftX + 242, topY + 11);
      } else if (mode === 'rsi' && this._cache.rsi6) {
        const yR = (v) => topY + 14 + ((100 - v) / 100) * (h - 18);
        [70, 30].forEach((lv) => {
          const y = Math.floor(yR(lv)) + 0.5;
          ctx.save();
          ctx.strokeStyle = pal.grid;
          ctx.setLineDash([3, 3]);
          ctx.beginPath();
          ctx.moveTo(leftX, y);
          ctx.lineTo(rightX, y);
          ctx.stroke();
          ctx.restore();
          ctx.fillStyle = pal.axisText;
          ctx.textAlign = 'left';
          ctx.fillText(String(lv), rightX + 6, y + 3);
        });
        this._drawLineSeries(this._cache.rsi6, startIdx, endIdx, xOf, yR, pal.ema9, 1.25);
        this._drawLineSeries(this._cache.rsi14, startIdx, endIdx, xOf, yR, pal.ema21, 1.25);
        const r6 = this._cache.rsi6[fIdx];
        const r14 = this._cache.rsi14[fIdx];
        ctx.textAlign = 'left';
        ctx.fillStyle = pal.ema9;
        ctx.fillText(`RSI(6) ${r6 != null ? r6.toFixed(1) : '--'}`, leftX + 2, topY + 11);
        ctx.fillStyle = pal.ema21;
        ctx.fillText(`RSI(14) ${r14 != null ? r14.toFixed(1) : '--'}`, leftX + 82, topY + 11);
      }
    }

    _updateHud(idx) {
      if (!this.hud) return;
      if (idx < 0 || idx >= this.candles.length) {
        this.hud.replaceChildren();
        return;
      }
      const c = this.candles[idx];
      const prev = idx > 0 ? this.candles[idx - 1].c : c.o;
      const chg = prev > 0 ? ((c.c - prev) / prev) * 100 : 0;
      const cls = c.c >= c.o ? 'kline-up' : 'kline-down';
      const row1 = [
        `<span class="kline-hud-time">${fmtKlineTime(c.t, this.interval, true)}</span>`,
        `<span class="kline-hud-kv">O<b class="${cls}">${fmtKlinePrice(c.o)}</b></span>`,
        `<span class="kline-hud-kv">H<b class="${cls}">${fmtKlinePrice(c.h)}</b></span>`,
        `<span class="kline-hud-kv">L<b class="${cls}">${fmtKlinePrice(c.l)}</b></span>`,
        `<span class="kline-hud-kv">C<b class="${cls}">${fmtKlinePrice(c.c)}</b></span>`,
        `<span class="${cls}">${chg >= 0 ? '+' : ''}${chg.toFixed(2)}%</span>`,
        `<span class="kline-hud-kv">V<b>${fmtKlineVol(c.v)}</b></span>`,
      ];
      const row2 = [];
      if (this.indicators.ema && this._cache.ema9 && this._cache.ema9[idx] != null) {
        row2.push(`<span style="color:#f59e0b">EMA9 ${fmtKlinePrice(this._cache.ema9[idx])}</span>`);
        if (this._cache.ema21 && this._cache.ema21[idx] != null) {
          row2.push(`<span style="color:#38bdf8">EMA21 ${fmtKlinePrice(this._cache.ema21[idx])}</span>`);
        }
        if (this._cache.ema50 && this._cache.ema50[idx] != null) {
          row2.push(`<span style="color:#c084fc">EMA50 ${fmtKlinePrice(this._cache.ema50[idx])}</span>`);
        }
      }
      if (this.indicators.boll && this._cache.boll && this._cache.boll.mid[idx] != null) {
        row2.push(`<span style="color:#818cf8">BOLL ${fmtKlinePrice(this._cache.boll.upper[idx])} / ${fmtKlinePrice(this._cache.boll.mid[idx])} / ${fmtKlinePrice(this._cache.boll.lower[idx])}</span>`);
      }
      if (this.indicators.vwap && this._cache.vwap && this._cache.vwap[idx] != null) {
        row2.push(`<span style="color:#f472b6">VWAP ${fmtKlinePrice(this._cache.vwap[idx])}</span>`);
      }
      const hmmHud = this.indicators.regime && this.overlays && this.overlays.hmm_regime && this.overlays.hmm_regime.ok
        ? this.overlays.hmm_regime
        : null;
      if (hmmHud && Array.isArray(hmmHud.regimes) && hmmHud.regimes[idx]) {
        const rk = hmmHud.regimes[idx];
        const prob = Array.isArray(hmmHud.probs) && hmmHud.probs[idx] != null ? Math.round(Number(hmmHud.probs[idx]) * 100) + '%' : '';
        const colMap = { trend_up: '#10b981', trend_down: '#f43f5e', range: '#94a3b8', high_vol: '#f59e0b' };
        const txtMap = { trend_up: 'HMM 上升趋势', trend_down: 'HMM 下跌趋势', range: 'HMM 震荡', high_vol: 'HMM 高波剧震' };
        row2.push(`<span style="color:${colMap[rk] || '#94a3b8'};font-weight:700">${txtMap[rk] || rk}${prob ? ' ' + prob : ''}</span>`);
      }
      this.hud.innerHTML =
        `<div class="kline-hud-line">${row1.join('')}</div>` +
        (row2.length ? `<div class="kline-hud-line">${row2.join('')}</div>` : '');
    }
  }

  /* ==================== 4. 双市场终端控制器（美股 + 加密衍生品） ==================== */
  const _STATE = {
    tradfi: {
      market: 'tradfi',
      symbol: 'SPY',
      interval: '15m',
      venue: 'schwab',
      defaultSymbols: ['SPY', 'QQQ', 'NVDA', 'AAPL', 'TSLA', 'MSFT', 'AMZN', 'META'],
      positionSymbols: [],
      chart: null,
      loading: false,
      loadingKey: '',
      reqSeq: 0,
      loadedOnce: false,
      lastFetchAt: 0,
    },
    crypto: {
      market: 'crypto',
      symbol: 'BTCUSDT',
      interval: '15m',
      venue: 'binance',
      defaultSymbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'BNBUSDT', 'DOGEUSDT', 'NVDAUSDT', 'AAPLUSDT', 'TSLAUSDT'],
      positionSymbols: [],
      chart: null,
      loading: false,
      loadingKey: '',
      reqSeq: 0,
      loadedOnce: false,
      lastFetchAt: 0,
    },
  };

  function _ensureChart(scope) {
    const st = _STATE[scope];
    if (!st) return null;
    if (!st.chart) {
      const canvas = $(scope === 'tradfi' ? 'tradfiKlineCanvas' : 'cryptoKlineCanvas');
      const hud = $(scope === 'tradfi' ? 'tradfiKlineHud' : 'cryptoKlineHud');
      if (canvas) {
        st.chart = new PrismKlineChart(canvas, hud, scope);
        st.chart.jumpBtn = $(scope === 'tradfi' ? 'tradfiKlineJumpBtn' : 'cryptoKlineJumpBtn');
      }
    }
    return st.chart;
  }

  function _renderSymbolPills(scope) {
    const st = _STATE[scope];
    const box = $(scope === 'tradfi' ? 'tradfiKlineSymPills' : 'cryptoKlineSymPills');
    if (!st || !box) return;
    const merged = [];
    const seen = new Set();
    const posSet = new Set(st.positionSymbols.map((s) => String(s).toUpperCase()));
    [...st.positionSymbols, st.symbol, ...st.defaultSymbols].forEach((raw) => {
      const s = String(raw || '').trim().toUpperCase();
      if (!s || seen.has(s)) return;
      seen.add(s);
      merged.push(s);
    });
    const fnName = scope === 'tradfi' ? 'openTradfiKline' : 'openCryptoKline';
    box.innerHTML = merged
      .slice(0, 10)
      .map((s) => {
        const active = s === st.symbol ? ' active' : '';
        const dot = posSet.has(s) ? '<span class="kline-pos-dot"></span>' : '';
        return `<button type="button" class="kline-sym-btn${active}" onclick="${fnName}('${s}')">${dot}${s}</button>`;
      })
      .join('');
  }

  function _syncToolbarState(scope) {
    const st = _STATE[scope];
    if (!st) return;
    const card = $(scope === 'tradfi' ? 'tradfiKlineCard' : 'cryptoKlineCard');
    if (!card) return;
    card.querySelectorAll('.kline-iv-btn').forEach((btn) => {
      btn.classList.toggle('active', btn.getAttribute('data-iv') === st.interval);
    });
    const ch = st.chart;
    if (ch) {
      card.querySelectorAll('.kline-ind-btn').forEach((btn) => {
        const k = btn.getAttribute('data-ind');
        if (k === 'vol' || k === 'macd' || k === 'rsi') {
          btn.classList.toggle('active', ch.indicators.sub === k);
        } else if (k) {
          btn.classList.toggle('active', !!ch.indicators[k]);
        }
      });
    }
    _renderSymbolPills(scope);
  }

  function _humanizeKlineError(raw) {
    const s = String(raw || '');
    if (!s) return loc('请稍后重试。', 'Try again later.');
    if (s.includes('451') || s.includes('403')) return loc('交易所限制了当前地区的访问。', 'The exchange has restricted access from this region. Try reloading.');
    if (s.includes('SSL') || s.includes('EOF') || s.includes('ConnectError') || s.includes('URLError') || s.includes('timed out')) {
      return loc('当前网络代理连接短暂抖动，请点击重新加载或切换标的重试。', 'The proxy connection was interrupted. Reload or select another symbol.');
    }
    const text = localizeBackendText(s);
    if (_curLang === 'en' && /[\u3400-\u9fff]/.test(text)) return 'The data source did not return a quote. Try again later.';
    return text.length > 96 ? text.slice(0, 96) + '…' : text;
  }

  window.refreshKlineI18n = function () {
    for (const scope of ['crypto', 'tradfi']) {
      const meta = $(scope + 'KlineMeta');
      if (!meta) continue;
      meta.title = loc('配置 K 线数据源', 'Configure chart data source');
      if (meta.classList.contains('is-live')) continue;
      const state = _STATE[scope];
      const error = state.lastError;
      meta.classList.toggle('is-warn', !!error);
      meta.textContent = !error ? t('kline_loading') : error.local
        ? loc('连接异常', 'Connection error') : loc('暂无行情', 'No data');
      if (error?.overlay) {
        const title = error.local ? loc('本地行情接口暂不可达', 'Local market data service unavailable')
          : loc(`${state.symbol} 行情暂时不可用`, `${state.symbol} market data unavailable`);
        _setOverlayState(scope, 'error', title, _humanizeKlineError(error.message));
      } else if (!error && state.loading && $(scope + 'KlineState')?.querySelector('.kline-spinner')) {
        _setOverlayState(scope, 'loading');
      }
    }
  };

  function _setOverlayState(scope, mode, title, desc) {
    const el = $(scope === 'tradfi' ? 'tradfiKlineState' : 'cryptoKlineState');
    if (!el) return;
    if (!mode || mode === 'hidden') {
      el.style.display = 'none';
      el.replaceChildren();
      return;
    }
    el.style.display = 'flex';
    if (mode === 'loading') {
      el.innerHTML =
        `<div class="kline-state-box">` +
        `<div class="kline-spinner-wrap"><div class="kline-spinner"></div><div class="kline-spinner-core"></div></div>` +
        `<div class="kline-state-title">${escapeHtml(title || loc('正在同步实时 K 线与指标…', 'Syncing candles and indicators…'))}</div>` +
        `<div class="kline-state-desc">TradingView Lightweight v5</div>` +
        `</div>`;
      return;
    }
    el.innerHTML =
      `<div class="kline-state-box">` +
      `<div class="kline-state-title">${escapeHtml(title || loc('行情加载失败', 'Could not load market data'))}</div>` +
      `<div class="kline-state-desc">${escapeHtml(desc || '')}</div>` +
      `<button type="button" class="kline-retry-btn" onclick="refreshKlineChart('${scope}')">${loc('重新加载', 'Reload')}</button>` +
      `</div>`;
  }

  function _updateHeaderSummary(scope, candles, overlays) {
    const pfx = scope === 'tradfi' ? 'tradfi' : 'crypto';
    const priceEl = $(pfx + 'KlinePrice');
    const chgEl = $(pfx + 'KlineChg');
    const statsEl = $(pfx + 'KlineStats');
    const posEl = $(pfx + 'KlinePosBar');
    if (!Array.isArray(candles) || candles.length === 0) {
      if (priceEl) { priceEl.textContent = '--'; priceEl.className = 'kline-price-now'; }
      if (chgEl) { chgEl.textContent = '--'; chgEl.className = 'kline-chg-badge'; }
      if (statsEl) statsEl.replaceChildren();
      if (posEl) posEl.style.display = 'none';
      return;
    }
    const last = candles[candles.length - 1];
    const first = candles[0];
    const px = Number(last.c) || 0;
    const ref = Number(first.o) || px;
    const chgPct = ref > 0 ? ((px - ref) / ref) * 100 : 0;
    const isUp = chgPct >= 0;

    let hi = -Infinity;
    let lo = Infinity;
    let sumV = 0;
    for (let i = 0; i < candles.length; i++) {
      if (candles[i].h > hi) hi = candles[i].h;
      if (candles[i].l < lo) lo = candles[i].l;
      sumV += Number(candles[i].v) || 0;
    }
    if (priceEl) {
      priceEl.textContent = '$' + fmtKlinePrice(px);
      priceEl.className = 'kline-price-now ' + (isUp ? 'kline-up' : 'kline-down');
    }
    if (chgEl) {
      chgEl.textContent = `${isUp ? '+' : ''}${chgPct.toFixed(2)}%`;
      chgEl.className = 'kline-chg-badge ' + (isUp ? 'is-up' : 'is-down');
    }
    if (statsEl) {
      statsEl.innerHTML =
        `<span>H<b>${fmtKlinePrice(hi)}</b></span>` +
        `<span>L<b>${fmtKlinePrice(lo)}</b></span>` +
        `<span>V<b>${fmtKlineVol(sumV)}</b></span>`;
    }
    if (posEl) {
      const pos = overlays && overlays.position;
      if (pos && Number(pos.entry) > 0) {
        const upnl = Number(pos.unrealized_pnl_usd || 0);
        const roe = Number(pos.roe_pct || 0);
        const uCls = upnl >= 0 ? 'kline-up' : 'kline-down';
        const lev = pos.leverage > 1 ? ` ${pos.leverage}x` : '';
        posEl.innerHTML =
          `<span class="${String(pos.side).toUpperCase() === 'SHORT' ? 'kline-down' : 'kline-up'}">${pos.side || 'LONG'}${lev}</span>` +
          `<span>均价 $${fmtKlinePrice(pos.entry)}</span>` +
          `<span class="${uCls}">${upnl >= 0 ? '+' : ''}$${upnl.toFixed(2)} (${roe >= 0 ? '+' : ''}${roe.toFixed(2)}%)</span>`;
        posEl.style.display = 'inline-flex';
      } else {
        posEl.style.display = 'none';
      }
    }
  }

  async function loadKlineData(scope, forceRefresh) {
    const st = _STATE[scope];
    if (!st) return;
    const reqSym = String(st.symbol || '').toUpperCase();
    const reqIv = String(st.interval || '15m').toLowerCase();
    const reqKey = `${reqSym}|${reqIv}|${st.venue || ''}`;
    if (st.loading && !forceRefresh && st.loadingKey === reqKey) return;
    const chart = _ensureChart(scope);
    if (!chart) return;
    const reqSeq = ++st.reqSeq;
    st.lastError = null;
    st.loading = true;
    st.loadingKey = reqKey;

    const pfx = scope === 'tradfi' ? 'tradfi' : 'crypto';
    const metaEl = $(pfx + 'KlineMeta');
    const titleSymEl = $(pfx + 'KlineActiveSym');
    const titleIvEl = $(pfx + 'KlineActiveIv');
    const cardEl = $(pfx + 'KlineCard');
    const refreshBtn = cardEl ? cardEl.querySelector('.kline-icon-btn') : null;
    if (titleSymEl) titleSymEl.textContent = reqSym;
    if (titleIvEl) titleIvEl.textContent = fmtIntervalChip(reqIv);
    if (refreshBtn) refreshBtn.classList.add('is-spinning');
    if (metaEl) {
      metaEl.removeAttribute('data-i18n');
      metaEl.title = loc('配置 K 线数据源', 'Configure chart data source');
      metaEl.textContent = t('kline_loading');
      metaEl.className = 'kline-src-pill';
    }
    if (!chart.candles || chart.candles.length === 0 || String(chart.symbol || '').toUpperCase() !== reqSym) {
      _setOverlayState(scope, 'loading', loc(`正在同步 ${reqSym} (${fmtIntervalChip(reqIv)}) 行情…`, `Loading ${reqSym} (${fmtIntervalChip(reqIv)})…`), '');
    }
    _syncToolbarState(scope);

    try {
      const qs = new URLSearchParams({
        market: st.market,
        symbol: reqSym,
        interval: reqIv,
        venue: st.venue || '',
        limit: '600',
      });
      if (forceRefresh) qs.set('refresh', '1');
      const resp = await fetch('/api/market/klines?' + qs.toString(), { cache: 'no-store' });
      const data = await resp.json();
      // 严格序号 + 标的校验：丢弃切币种/切周期后晚到的过期响应，杜绝跨币种串台
      if (reqSeq !== st.reqSeq || reqSym !== String(st.symbol || '').toUpperCase() || reqIv !== String(st.interval || '').toLowerCase()) {
        return;
      }
      st.loadedOnce = true;
      st.lastFetchAt = Date.now();
      if (data && data.ok && Array.isArray(data.candles) && data.candles.length > 0) {
        _setOverlayState(scope, 'hidden');
        chart.setData(Object.assign({}, data, { symbol: reqSym, interval: reqIv }));
        _updateHeaderSummary(scope, data.candles, data.overlays);
        const srcMap = {
          binance_futures_live: 'Binance Live',
          binance_vision_live: 'Binance Global',
          tradfi_perp_mirror: 'Perp Underlying',
          bybit_futures_live: 'Bybit Live',
          okx_futures_live: 'OKX Live',
          bitget_futures_live: 'Bitget Live',
          gateio_futures_live: 'Gate.io Live',
          kucoin_futures_live: 'KuCoin Live',
          hyperliquid_futures_live: 'Hyperliquid DEX',
          schwab_broker_live: 'Schwab Live',
          ibkr_broker_live: 'IBKR Live',
          alpaca_broker_live: 'Alpaca Live',
          tradier_broker_live: 'Tradier Live',
          yahoo_chart_fallback: 'Yahoo Live',
          twelvedata_live: 'Twelve Data',
          polygon_live: 'Polygon Live',
          custom_kline_live: 'Custom Live',
        };
        const srcTxt = srcMap[data.source] || data.source || 'Live';
        const wsTxt = data.ws_connected && data.ws_latency_ms ? ` · ${Math.round(data.ws_latency_ms)}ms` : '';
        if (metaEl) {
          metaEl.textContent = `${srcTxt}${wsTxt}`;
          metaEl.className = 'kline-src-pill is-live';
        }
      } else {
        chart.setData({ candles: [], overlays: { position: null, markers: [] }, symbol: reqSym, interval: reqIv });
        _updateHeaderSummary(scope, [], null);
        st.lastError = { message: data?.error, overlay: true };
        window.refreshKlineI18n();
      }
    } catch (err) {
      if (reqSeq !== st.reqSeq) return;
      st.lastError = { message: err?.message, local: true, overlay: !chart.candles?.length };
      window.refreshKlineI18n();
    } finally {
      if (reqSeq === st.reqSeq) {
        st.loading = false;
        st.loadingKey = '';
        if (refreshBtn) refreshBtn.classList.remove('is-spinning');
      }
    }
  }

  /* ==================== 5. 暴露具名全局函数（满足静态链接检查） ==================== */
  window.resizeActiveKlineChart = function resizeActiveKlineChart(scope) {
    const st = _STATE[scope === 'crypto' ? 'crypto' : 'tradfi'];
    if (st && st.chart) {
      st.chart.resize();
    }
  };

  window.openTradfiKline = function openTradfiKline(symbol, scrollIntoView) {
    const clean = String(symbol || '').trim().toUpperCase().replace(/[^A-Z0-9._-]/g, '');
    if (clean) _STATE.tradfi.symbol = clean;
    if (typeof switchTradfiView === 'function' && document.documentElement.dataset.tfView !== 'overview') {
      switchTradfiView('overview', false);
    }
    if (scrollIntoView) {
      const card = $('tradfiKlineCard');
      if (card) card.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
    loadKlineData('tradfi', false);
  };

  window.openCryptoKline = function openCryptoKline(symbol, scrollIntoView) {
    const clean = String(symbol || '').trim().toUpperCase().replace(/[^A-Z0-9._-]/g, '');
    if (clean) _STATE.crypto.symbol = clean;
    if (typeof switchCryptoSubTab === 'function' && document.documentElement.dataset.subtab !== 'derivatives') {
      switchCryptoSubTab('derivatives', false);
    }
    if (scrollIntoView) {
      const card = $('cryptoKlineCard');
      if (card) card.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
    loadKlineData('crypto', false);
  };

  window.submitKlineSymbol = function submitKlineSymbol(scope) {
    const input = $(scope === 'tradfi' ? 'tradfiKlineInput' : 'cryptoKlineInput');
    if (!input) return;
    let raw = String(input.value || '').trim().toUpperCase().replace(/[^A-Z0-9._-]/g, '');
    if (!raw) return;
    if (scope === 'crypto' && !raw.endsWith('USDT') && !raw.endsWith('USDC') && !raw.endsWith('USD')) {
      raw = raw + 'USDT';
    }
    input.value = '';
    if (scope === 'tradfi') window.openTradfiKline(raw, false);
    else window.openCryptoKline(raw, false);
  };

  window.handleKlineInputKey = function handleKlineInputKey(ev, scope) {
    if (ev && ev.key === 'Enter') {
      ev.preventDefault();
      window.submitKlineSymbol(scope);
    }
  };

  window.switchKlineInterval = function switchKlineInterval(scope, interval) {
    const st = _STATE[scope];
    if (!st || !interval) return;
    st.interval = String(interval).toLowerCase();
    loadKlineData(scope, false);
  };

  window.toggleKlineIndicator = function toggleKlineIndicator(scope, ind) {
    const chart = _ensureChart(scope);
    if (!chart) return;
    if (ind === 'vol' || ind === 'macd' || ind === 'rsi') {
      chart.indicators.sub = ind;
    } else if (ind in chart.indicators) {
      chart.indicators[ind] = !chart.indicators[ind];
    }
    _syncToolbarState(scope);
    chart.render();
  };

  window.refreshKlineChart = function refreshKlineChart(scope) {
    loadKlineData(scope, true);
  };

  window.resetKlineViewport = function resetKlineViewport(scope) {
    const chart = _ensureChart(scope);
    if (!chart) return;
    chart.rightOffset = 0;
    chart.visibleCount = 88;
    chart._clampOffset();
    if (chart._tvChart && chart.candles.length) {
      window.pqChartEngine.fitOptimalRange(chart._tvChart, chart._tvHost, chart.candles.length);
      if (chart.jumpBtn) chart.jumpBtn.style.display = 'none';
      return;
    }
    chart.render();
  };

  window.toggleKlineFullscreen = function toggleKlineFullscreen(scope) {
    const card = $(scope === 'tradfi' ? 'tradfiKlineCard' : 'cryptoKlineCard');
    if (!card) return;
    const isFs = card.classList.toggle('kline-fullscreen-active');
    document.body.classList.toggle('kline-fs-lock', isFs);
    const chart = _ensureChart(scope);
    if (chart) {
      window.requestAnimationFrame(() => chart.resize());
    }
  };

  window.syncKlineContextFromDashboard = function syncKlineContextFromDashboard(opts) {
    if (!opts || typeof opts !== 'object') return;
    if (opts.tradfiVenue && ['schwab', 'ibkr', 'alpaca', 'tradier'].includes(opts.tradfiVenue)) {
      _STATE.tradfi.venue = opts.tradfiVenue;
    }
    if (opts.cryptoVenue && ['binance', 'bybit', 'okx', 'bitget', 'gateio', 'kucoin', 'hyperliquid'].includes(opts.cryptoVenue)) {
      const changed = _STATE.crypto.venue !== opts.cryptoVenue;
      _STATE.crypto.venue = opts.cryptoVenue;
      if (changed && _STATE.crypto.loadedOnce) {
        loadKlineData('crypto', true);
      }
    }
    if (Array.isArray(opts.tradfiPositions)) {
      _STATE.tradfi.positionSymbols = opts.tradfiPositions.map((s) => String(s).toUpperCase());
      _renderSymbolPills('tradfi');
    }
    let cryptoSymbolSwitched = false;
    if (Array.isArray(opts.cryptoPositions)) {
      const prevEmpty = _STATE.crypto.positionSymbols.length === 0;
      _STATE.crypto.positionSymbols = opts.cryptoPositions.map((s) => String(s).toUpperCase());
      // 若首次加载且有活跃持仓，默认优先展示第一个持仓合约（直接看到入场/止损/强平线！）
      if (prevEmpty && !_STATE.crypto.loadedOnce && _STATE.crypto.positionSymbols.length > 0) {
        const nextSym = _STATE.crypto.positionSymbols[0];
        if (nextSym && nextSym !== _STATE.crypto.symbol) {
          _STATE.crypto.symbol = nextSym;
          cryptoSymbolSwitched = true;
        }
      }
      _renderSymbolPills('crypto');
    }
    // 仅当对应分区可见且尚未加载过（或首持仓切换了默认标的）时自动加载
    const usTop = $('partitionUsTop');
    if (usTop && usTop.style.display !== 'none' && !_STATE.tradfi.loadedOnce) {
      loadKlineData('tradfi', false);
    }
    const cryView = $('partitionCryptoView');
    if (cryView && cryView.style.display !== 'none' && (!_STATE.crypto.loadedOnce || cryptoSymbolSwitched)) {
      loadKlineData('crypto', false);
    }
  };

  function _flashLivePrice(scope, dir) {
    if (!dir) return;
    const el = $(scope === 'tradfi' ? 'tradfiKlinePrice' : 'cryptoKlinePrice');
    if (!el) return;
    const cls = dir > 0 ? 'kline-tick-up' : 'kline-tick-down';
    el.classList.remove('kline-tick-up', 'kline-tick-down');
    void el.offsetWidth;
    el.classList.add(cls);
  }

  window.getActiveKlineSymbol = function getActiveKlineSymbol(scope) {
    const st = _STATE[scope === 'crypto' ? 'crypto' : 'tradfi'];
    return st ? st.symbol : '';
  };

  window.updateCryptoKlineLiveTick = function updateCryptoKlineLiveTick(ticksMap) {
    const st = _STATE.crypto;
    if (!st.chart || st.loading || !ticksMap || typeof ticksMap !== 'object') return;
    if (String(st.chart.symbol || '').toUpperCase() !== String(st.symbol || '').toUpperCase()) return;
    const t = ticksMap[st.symbol];
    if (t && Number(t.mark_price) > 0) {
      const res = st.chart.updateLivePrice(Number(t.mark_price), t.ts_ms, st.symbol);
      if (res && res.changed) {
        _updateHeaderSummary('crypto', st.chart.candles, st.chart.overlays);
        _flashLivePrice('crypto', res.dir);
        if (res.rolled) {
          setTimeout(() => loadKlineData('crypto', true), 1800);
        }
      }
    }
  };

  window.updateTradfiKlineLiveTick = function updateTradfiKlineLiveTick(ticksMap) {
    const st = _STATE.tradfi;
    if (!st.chart || st.loading || !ticksMap || typeof ticksMap !== 'object') return;
    if (String(st.chart.symbol || '').toUpperCase() !== String(st.symbol || '').toUpperCase()) return;
    const t = ticksMap[st.symbol];
    const px = t ? Number(t.last || t.price || t.mark_price || 0) : 0;
    if (px > 0) {
      const res = st.chart.updateLivePrice(px, t.ts_ms, st.symbol);
      if (res && res.changed) {
        _updateHeaderSummary('tradfi', st.chart.candles, st.chart.overlays);
        _flashLivePrice('tradfi', res.dir);
        if (res.rolled) {
          setTimeout(() => loadKlineData('tradfi', true), 1800);
        }
      }
    }
  };

  // ESC 退出全屏 + 主题切换自动重绘
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      ['tradfiKlineCard', 'cryptoKlineCard'].forEach((id) => {
        const el = $(id);
        if (el && el.classList.contains('kline-fullscreen-active')) {
          el.classList.remove('kline-fullscreen-active');
          document.body.classList.remove('kline-fs-lock');
          const sc = id.startsWith('tradfi') ? 'tradfi' : 'crypto';
          if (_STATE[sc].chart) window.requestAnimationFrame(() => _STATE[sc].chart.resize());
        }
      });
    }
  });

  if (typeof MutationObserver !== 'undefined') {
    const themeObs = new MutationObserver(() => {
      if (_STATE.tradfi.chart) _STATE.tradfi.chart.render();
      if (_STATE.crypto.chart) _STATE.crypto.chart.render();
    });
    themeObs.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  }

  window.pqChartEngine.onChange(() => {
    ['tradfi', 'crypto'].forEach((sc) => {
      const ch = _STATE[sc] && _STATE[sc].chart;
      if (ch && ch.candles.length) {
        ch._pendingResetRange = true;
        ch.render();
      }
    });
  });

  document.addEventListener('DOMContentLoaded', () => {
    pqEnsureLightweightCharts().then((lc) => {
      if (!lc) return;
      ['tradfi', 'crypto'].forEach((sc) => {
        const ch = _STATE[sc] && _STATE[sc].chart;
        if (ch && ch.candles.length && window.pqChartEngine.getEffectiveEngine() === 'lightweight') {
          ch._pendingResetRange = true;
          ch.render();
        }
      });
    });
    pqFetchTvAdvancedStatus(false, { syncPref: true }).then((st) => {
      if (st && st.configured_engine) {
        window.pqChartEngine.setPref(st.configured_engine, true);
      }
    });
    _renderSymbolPills('tradfi');
    _renderSymbolPills('crypto');
    // 1s tick 实时驱动现价与跨周期切柱，每 15 秒静默对齐一次完整成交量与最新持仓止损线
    window.setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      const usTop = $('partitionUsTop');
      if (usTop && usTop.style.display !== 'none' && _STATE.tradfi.loadedOnce && Date.now() - _STATE.tradfi.lastFetchAt > 14000) {
        loadKlineData('tradfi', false);
      }
      const cryView = $('partitionCryptoView');
      if (cryView && cryView.style.display !== 'none' && _STATE.crypto.loadedOnce && Date.now() - _STATE.crypto.lastFetchAt > 14000) {
        loadKlineData('crypto', false);
      }
    }, 5000);
  });
})();
