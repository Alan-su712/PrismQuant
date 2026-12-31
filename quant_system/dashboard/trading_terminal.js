/* PrismQuant Independent Trading Terminal — Material You x Apple Aesthetics
 * Three-column layout: Left (PRICE + VOLUME + INDICATORS charts) | Center (Order Ticket + Orders/Positions/Fills) | Right (Order Book + Recent Trades)
 * Zero native <select>: 100% .pq-select controls. Live mode strictly protected by 4-layer safety gate.
 */
(function () {
  'use strict';

  const _TT = {
    initialized: false,
    active: false,
    venue: 'binance',
    product: 'spot',
    routeSeq: 0,
    pollSeq: 0,
    market: 'crypto', // crypto | tradfi
    symbol: 'BTCUSDT',
    interval: '1m', // 1m | 5m | 30m | 1h | 4h
    mode: 'paper', // paper | live
    side: 'BUY', // BUY | SELL
    orderType: 'LIMIT', // LIMIT | MARKET
    sizeMode: 'asset', // asset | usd
    indicators: { sma20: true, ema50: true, boll: false, vwap: false },
    subIndicator: 'macd', // macd | rsi
    bottomTab: 'orders', // orders | positions | fills
    snapshot: null,
    candles: [],
    book: null,
    account: null,
    liveSafety: null,
    priceTouched: false,
    searchOpen: false,
    searchItems: [],
    searchHiIdx: 0,
    searchTimer: null,
    searchSeq: 0,
    hoverIdx: -1,
    hoverX: -1,
    hoverY: -1,
    hoverPane: '',
    visibleCount: 110,
    rightOffset: 0,
    dragging: false,
    dragStartX: 0,
    dragStartOffset: 0,
    pollTimer: null,
    clockTimer: null,
    ws: null,
    wsConnected: false,
    wsKey: '',
    wsReconnectTimer: null,
    wsBackoff: 1500,
    wsRafPending: false,
    lastMidPrice: 0,
    lastQuoteTimeMs: 0,
    priceFlashDir: '',
    reqSeq: 0,
    submitting: false,
    pendingLivePayload: null,
    chartRafId: 0,
    resizeObserver: null,
    lastChartHostW: 0,
  };

  function _isLight() {
    return document.documentElement.getAttribute('data-theme') === 'light';
  }

  function _L(cn, en) {
    if (typeof loc === 'function') return loc(cn, en);
    return cn;
  }

  function _esc(s) {
    if (typeof escapeHtml === 'function') return escapeHtml(String(s == null ? '' : s));
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function _fmtPx(v, dec) {
    const n = Number(v);
    if (!Number.isFinite(n)) return '--';
    const d = dec != null ? dec : (n >= 1000 ? 2 : (n >= 1 ? 3 : 5));
    return n.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
  }

  function _fmtQty(v, dec) {
    const n = Number(v);
    if (!Number.isFinite(n)) return '--';
    const d = dec != null ? dec : (_TT.market === 'tradfi' ? 4 : 5);
    return n.toLocaleString('en-US', { minimumFractionDigits: Math.min(2, d), maximumFractionDigits: d });
  }

  function _fmtUsd(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return '$0.00';
    return '$' + n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function _fmtTimeShort(epochSec) {
    const dt = new Date(Number(epochSec) * 1000);
    if (Number.isNaN(dt.getTime())) return '--';
    const pad = (x) => String(x).padStart(2, '0');
    return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
  }

  function _fmtAxisTime(epochSec, interval, showDate) {
    const dt = new Date(Number(epochSec) * 1000);
    if (Number.isNaN(dt.getTime())) return '';
    const pad = (x) => String(x).padStart(2, '0');
    const iv = String(interval || '1m').toLowerCase();
    if (iv === '1d') {
      return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}`;
    }
    const hhmm = `${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
    if (showDate || iv === '1h' || iv === '4h') {
      return `${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${hhmm}`;
    }
    return hhmm;
  }

  function _fmtClockHms(ms) {
    const dt = new Date(Number(ms));
    if (Number.isNaN(dt.getTime())) return '--:--:--';
    const pad = (x) => String(x).padStart(2, '0');
    return `${pad(dt.getHours())}:${pad(dt.getMinutes())}:${pad(dt.getSeconds())}`;
  }

  function _monotonicQuoteTimeMs(rawMs) {
    const cand = Number(rawMs);
    if (!Number.isFinite(cand) || cand <= 0) return _TT.lastQuoteTimeMs || Date.now();
    const prev = Number(_TT.lastQuoteTimeMs || 0);
    // 同标的行情流严格单调递增，彻底杜绝 WS 盘口/逐笔与 REST 缓存双源时间戳差引起秒数前后横跳
    const next = (prev > 0 && cand < prev && (prev - cand) < 600_000) ? prev : cand;
    _TT.lastQuoteTimeMs = next;
    return next;
  }

  function _fmtCompactVol(v) {
    const n = Number(v);
    if (!Number.isFinite(n) || n <= 0) return '--';
    if (n >= 1e9) return (n / 1e9).toFixed(2) + 'B';
    if (n >= 1e6) return (n / 1e6).toFixed(2) + 'M';
    if (n >= 1e3) return (n / 1e3).toFixed(1) + 'K';
    return n.toFixed(0);
  }

  function _intervalSeconds(iv) {
    const map = { '1m': 60, '5m': 300, '15m': 900, '30m': 1800, '1h': 3600, '4h': 14400, '1d': 86400 };
    return map[String(iv || '1m').toLowerCase()] || 60;
  }

  function _formatBarCountdown() {
    const bk = _TT.book || {};
    if (_TT.market === 'tradfi' && (bk.market_session === 'closed' || bk.market_session === 'maintenance')) {
      return bk.market_session === 'maintenance' ? _L('维护', 'MAINT') : _L('休市', 'CLOSED');
    }
    if (!_TT.candles.length) return '';
    const last = _TT.candles[_TT.candles.length - 1];
    const ivSec = _intervalSeconds(_TT.interval);
    const barEndSec = Number(last.t) + ivSec;
    const nowSec = Math.floor(Date.now() / 1000);
    const rem = barEndSec - nowSec;
    if (rem <= 0 || rem > ivSec * 2) return '';
    const h = Math.floor(rem / 3600);
    const m = Math.floor((rem % 3600) / 60);
    const s = rem % 60;
    const pad = (x) => String(x).padStart(2, '0');
    return h > 0 ? `${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }

  function _mergeTailCandles(tailList) {
    if (!Array.isArray(tailList) || !tailList.length) return false;
    if (!_TT.candles.length) {
      _TT.candles = tailList.slice();
      return true;
    }
    let changed = false;
    tailList.forEach((raw) => {
      const t = Number(raw.t != null ? raw.t : raw.time);
      if (!Number.isFinite(t) || t <= 0) return;
      const item = {
        t,
        o: Number(raw.o != null ? raw.o : raw.open),
        h: Number(raw.h != null ? raw.h : raw.high),
        l: Number(raw.l != null ? raw.l : raw.low),
        c: Number(raw.c != null ? raw.c : raw.close),
        v: Number(raw.v != null ? raw.v : raw.volume || 0),
      };
      const last = _TT.candles[_TT.candles.length - 1];
      if (!last || t > Number(last.t)) {
        _TT.candles.push(item);
        if (_TT.candles.length > 360) _TT.candles.shift();
        changed = true;
      } else if (t === Number(last.t)) {
        // 若当前末柱是已融合实时报价的同时间桶柱，优先保留更高/更低极值避免价格回跳
        const mergedItem = last._liveTick
          ? {
              ...item,
              h: Math.max(item.h, Number(last.h || item.h)),
              l: Math.min(item.l, Number(last.l || item.l)),
              c: Number(last.c || item.c),
              _liveTick: true,
            }
          : item;
        if (
          last.c !== mergedItem.c ||
          last.h !== mergedItem.h ||
          last.l !== mergedItem.l ||
          last.v !== mergedItem.v ||
          last.o !== mergedItem.o
        ) {
          _TT.candles[_TT.candles.length - 1] = mergedItem;
          changed = true;
        }
      } else {
        // t < last.t：仅原地更新匹配的历史槽位，绝不倒退覆盖已推进的最新实时柱
        for (let idx = _TT.candles.length - 2; idx >= Math.max(0, _TT.candles.length - 12); idx--) {
          if (Number(_TT.candles[idx].t) === t) {
            const cur = _TT.candles[idx];
            if (cur.c !== item.c || cur.h !== item.h || cur.l !== item.l || cur.v !== item.v) {
              _TT.candles[idx] = item;
              changed = true;
            }
            break;
          }
        }
      }
    });
    return changed;
  }

  function _applyLiveQuoteToCandles(reqMarket) {
    const bk = _TT.book;
    if (!bk || !bk.healthy || !_TT.candles.length) return false;
    const isClosedTradfi = reqMarket === 'tradfi' && (bk.market_session === 'closed' || bk.market_session === 'maintenance');
    if (isClosedTradfi) return false;
    const px = Number(bk.last_price || bk.mid_price || 0);
    if (!Number.isFinite(px) || px <= 0) return false;

    const ivSec = _intervalSeconds(_TT.interval);
    const quoteSec = bk.quote_time_ms && Number(bk.quote_time_ms) > 1e9
      ? Math.floor(Number(bk.quote_time_ms) / 1000)
      : Math.floor(Date.now() / 1000);
    const bucketTs = Math.floor(quoteSec / ivSec) * ivSec;
    const last = _TT.candles[_TT.candles.length - 1];
    const lastTs = Number(last.t || 0);

    if (bucketTs > lastTs) {
      // 严禁把盘前/盘后/当前分钟的实时报价粗暴写进历史旧柱（防止旧柱拉出虚假巨阳并来回跳变）
      // 改为在当前时间桶滚动新建独立实时柱，平滑承接后续实时报价跳动
      _TT.candles.push({
        t: bucketTs,
        o: px,
        h: px,
        l: px,
        c: px,
        v: 0,
        _liveTick: true,
      });
      if (_TT.candles.length > 360) _TT.candles.shift();
      return true;
    }
    if (bucketTs === lastTs) {
      const prevC = last.c;
      const prevH = last.h;
      const prevL = last.l;
      last.c = px;
      if (px > last.h) last.h = px;
      if (px < last.l) last.l = px;
      last._liveTick = true;
      return last.c !== prevC || last.h !== prevH || last.l !== prevL;
    }
    return false;
  }

  function _baseAsset() {
    if (_TT.snapshot && _TT.snapshot.base_asset) return _TT.snapshot.base_asset;
    if (_TT.market === 'tradfi') return _TT.symbol;
    return _TT.symbol.replace(/(USDT|USDC|FDUSD|BUSD)$/i, '') || _TT.symbol;
  }

  function _displayPair() {
    if (_TT.book && _TT.book.display_symbol) return _TT.book.display_symbol;
    if (_TT.market === 'tradfi') return _TT.symbol;
    return `${_baseAsset()}/USDT`;
  }

  function _quoteCur() {
    return _TT.market === 'crypto' ? 'USDT' : 'USD';
  }

  function _setFeedback(ok, msg) {
    const el = document.getElementById('ttOrderFeedback');
    if (!el) return;
    if (!msg) {
      el.style.display = 'none';
      el.textContent = '';
      return;
    }
    el.style.display = 'block';
    el.className = 'tt-order-fb ' + (ok ? 'is-ok' : 'is-err');
    el.textContent = msg;
  }

  function _selection() {
    return { venue: _TT.venue, product_type: _TT.product };
  }

  function _accountRoute() {
    if (typeof _activeVenueId !== 'undefined' && _activeVenueId && String(_activeVenueId).toLowerCase() !== _TT.venue) return false;
    return _TT.market === 'tradfi'
      ? _TT.venue === 'schwab' && _TT.product === 'equity'
      : _TT.venue === 'binance' && _TT.product === 'spot';
  }

  function _sameSource(row) {
    return row && row.venue === _TT.venue && row.product_type === _TT.product &&
      row.market === _TT.market && row.symbol === _TT.symbol;
  }

  function _validBook(data) {
    const feed = data?.feed_source;
    return data?.ok && data.venue === _TT.venue && data.product_type === _TT.product &&
      _sameSource(data.book) && data.book.healthy === true && feed === data.book.feed_source &&
      (_TT.market === 'crypto' ? feed === _TT.venue + '_' + _TT.product + '_l2' :
        ({ schwab: ['schwab_l1_live', 'schwab_l1_reference'], ibkr: ['ibkr_l1'], moomoo: ['moomoo_opend'] })[_TT.venue]?.includes(feed));
  }

  function _canTrade() {
    const b = _TT.book;
    if (!_TT.active || !_accountRoute() || !_sameSource(b) || b.healthy !== true ||
        b.realtime === false || b.feed_source === 'schwab_l1_reference') return false;
    if (_TT.mode === 'paper') return !!_TT.account;
    return _TT.mode === 'live' && _TT.liveSafety?.can_trade_live === true &&
      b.quote_executable !== false && !['closed', 'maintenance', 'offline'].includes(b.market_session) &&
      (!b.security_status || /^(normal|open|trading)$/i.test(b.security_status));
  }

  // 切换渠道时先清空旧报价、账户和确认框，不能等下一次网络应答再清理。
  function _clearRoute() {
    ++_TT.routeSeq;
    ++_TT.reqSeq;
    ++_TT.searchSeq;
    window.clearTimeout(_TT.searchTimer);
    _disconnectCryptoWs();
    _closeSymbolSearch();
    window.ttCloseLiveConfirm();
    _TT.snapshot = _TT.book = _TT.account = _TT.liveSafety = null;
    _TT.candles = [];
    _TT.searchItems = [];
    _TT.lastMidPrice = _TT.lastQuoteTimeMs = _TT.rightOffset = 0;
    _TT.priceTouched = false;
    _TT.priceFlashDir = '';
    _TT_TV.advPendingKey = '';
    _TT_TV.cache = null;
    _TT_TV.idxMap.clear();
    _clearAllCanvases();
    if (typeof pqSetLoading === 'function') {
      pqSetLoading('ttChartCol', false);
      pqSetLoading('ttBookCol', false);
    }
    const price = document.getElementById('ttPriceInput');
    if (price) price.value = '';
    for (const id of ['ttPriceHud', 'ttSymResults', 'ttLiveConfirmDesc']) {
      const el = document.getElementById(id);
      if (el) el.textContent = '';
    }
    _setFeedback(true, '');
    _syncControlsDom();
    _renderStatusHeader();
    _renderOrderBookAndTrades();
    _renderAccountSummary();
    _renderBottomPanel();
  }

  async function _ttPost(path, body) {
    if (!_canTrade() || body.venue !== _TT.venue || body.product_type !== _TT.product ||
        body.market !== _TT.market || (body.mode && body.mode !== _TT.mode)) {
      return { ok: false, data: { error: _L('当前渠道仅供查看', 'Read-only feed') } };
    }
    if (typeof postJsonApi === 'function') {
      const out = await postJsonApi(path, body, 15000);
      const httpOk = Boolean(out && out.res ? out.res.ok : (out && out.ok));
      const data = (out && out.data && typeof out.data === 'object') ? out.data : { ok: false, error: _L('请求无响应', 'Empty response') };
      return { ok: httpOk, status: out && out.res ? out.res.status : (httpOk ? 200 : 500), data };
    }
    const headers = { 'Content-Type': 'application/json' };
    if (window.__PQ_BOOTSTRAP_CSRF__) headers['X-PrismQuant-Token'] = window.__PQ_BOOTSTRAP_CSRF__;
    const r = await fetch(path, { method: 'POST', headers, body: JSON.stringify(body || {}) });
    const data = await r.json().catch(() => ({ ok: false, error: 'HTTP ' + r.status }));
    return { ok: r.ok, status: r.status, data };
  }

  function _venueDisplayLabel() {
    const v = _TT.venue;
    const mapCn = {
      schwab: '嘉信 Schwab · 美股',
      ibkr: '盈透 IBKR · 美股',
      moomoo: '富途 moomoo · 美股',
      alpaca: 'Alpaca · 美股',
      tradier: 'Tradier · 美股',
      binance: '币安 Binance · 加密',
      bybit: 'Bybit · 加密',
      okx: 'OKX · 加密',
      bitget: 'Bitget · 加密',
      gateio: 'Gate.io · 加密',
      kucoin: 'KuCoin · 加密',
      hyperliquid: 'Hyperliquid · 加密',
    };
    const mapEn = {
      schwab: 'Schwab · US Equity',
      ibkr: 'IBKR · US Equity',
      moomoo: 'moomoo · US Equity',
      alpaca: 'Alpaca · US Equity',
      tradier: 'Tradier · US Equity',
      binance: 'Binance · Crypto',
      bybit: 'Bybit · Crypto',
      okx: 'OKX · Crypto',
      bitget: 'Bitget · Crypto',
      gateio: 'Gate.io · Crypto',
      kucoin: 'KuCoin · Crypto',
      hyperliquid: 'Hyperliquid · Crypto',
    };
    return _L(mapCn[v] || `${v.toUpperCase()} · ${_TT.market === 'tradfi' ? '美股' : '加密'}`, mapEn[v] || `${v.toUpperCase()} · ${_TT.market.toUpperCase()}`);
  }

  function _syncSymbolSelect(symbols) {
    const wrap = document.getElementById('pqTtSymbol');
    const txt = document.getElementById('ttSymTriggerText');
    const inp = document.getElementById('ttSymSearchInput');
    if (wrap) wrap.dataset.value = _TT.symbol;
    if (txt) {
      txt.textContent = _TT.market === 'crypto'
        ? _TT.symbol.replace(/(USDT|USDC)$/i, '/$1')
        : `${_TT.symbol} · US`;
    }
    if (inp) {
      inp.placeholder = _TT.market === 'crypto'
        ? _L('搜全站币对（如 PEPE / SOL / BTC），回车直达…', 'Search any crypto pair (PEPE, SOL, BTC)…')
        : _L('搜全美股/ETF（如 PLTR / 台积电 / BRK-B），回车直达…', 'Search any US stock/ETF (PLTR, AMD, TSMC)…');
    }
    if (!_TT.searchItems.length && Array.isArray(symbols) && symbols.length) {
      _TT.searchItems = symbols.map((s) => ({
        symbol: s,
        display: _TT.market === 'crypto' ? s.replace(/(USDT|USDC)$/i, '/$1') : `${s} · US`,
        name: (typeof _symbolNames !== 'undefined' && _symbolNames[s]) ? _symbolNames[s] : _TT.product,
        exchange: _TT.venue.toUpperCase(),
      }));
    }
  }

  function _renderSymbolSearchResults() {
    const box = document.getElementById('ttSymResults');
    if (!box) return;
    const list = _TT.searchItems || [];
    if (!list.length) {
      box.innerHTML = `<div class="tt-sym-empty">${_L('未找到匹配标的，可直接输入代码按回车查询', 'No matches. Press Enter to load ticker directly.')}</div>`;
      return;
    }
    box.innerHTML = list.map((it, idx) => {
      const sym = String(it.symbol || '').toUpperCase();
      const activeCls = sym === _TT.symbol ? ' is-active' : '';
      const hiCls = idx === _TT.searchHiIdx ? ' is-hi' : '';
      return `<button type="button" class="tt-sym-item${activeCls}${hiCls}" onclick="ttSelectSearchedSymbol('${_esc(sym)}')">
        <span class="tt-sym-item-left">
          <span class="tt-sym-item-code">${_esc(it.display || sym)}</span>
          <span class="tt-sym-item-name">${_esc(it.name || '')}</span>
        </span>
        <span class="tt-sym-item-exch">${_esc(_TT.market === 'crypto' ? _TT.venue.toUpperCase() : (it.exchange || 'US'))}</span>
      </button>`;
    }).join('');
  }

  async function _fetchSymbolSearch(q) {
    const seq = ++_TT.searchSeq;
    const box = document.getElementById('ttSymResults');
    if (box && !_TT.searchItems.length) {
      box.innerHTML = `<div class="tt-sym-empty">${_L('正在检索全市场标的…', 'Searching market symbols…')}</div>`;
    }
    try {
      const qs = new URLSearchParams({ ..._selection(), market: _TT.market, q: String(q || ''), limit: '20' });
      const r = await fetch(`/api/terminal/search?${qs.toString()}`, { cache: 'no-store' });
      const d = await r.json();
      if (seq !== _TT.searchSeq) return;
      if (d && d.ok && Array.isArray(d.items)) {
        _TT.searchItems = d.items;
        _TT.searchHiIdx = 0;
        _renderSymbolSearchResults();
      }
    } catch (_) {
      if (seq === _TT.searchSeq) _renderSymbolSearchResults();
    }
  }

  function _positionSymbolPop() {
    const btn = document.getElementById('ttSymTriggerBtn');
    const pop = document.getElementById('ttSymPop');
    if (!btn || !pop) return;
    if (pop.parentElement !== document.body) {
      document.body.appendChild(pop);
    }
    const rect = btn.getBoundingClientRect();
    const popW = Math.min(312, window.innerWidth - 24);
    const left = Math.max(12, Math.min(window.innerWidth - popW - 12, rect.right - popW));
    const maxH = 340;
    const spaceBelow = window.innerHeight - rect.bottom - 12;
    const top = spaceBelow >= 220 ? (rect.bottom + 6) : Math.max(12, rect.top - maxH - 6);
    pop.style.width = `${popW}px`;
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
  }

  function _closeSymbolSearch() {
    _TT.searchOpen = false;
    const wrap = document.getElementById('pqTtSymbol');
    const pop = document.getElementById('ttSymPop');
    if (wrap) wrap.classList.remove('is-open');
    if (pop) pop.classList.remove('is-open');
  }

  window.ttToggleSymbolSearch = function ttToggleSymbolSearch(ev) {
    if (ev) ev.stopPropagation();
    const wrap = document.getElementById('pqTtSymbol');
    const pop = document.getElementById('ttSymPop');
    const inp = document.getElementById('ttSymSearchInput');
    if (!wrap || !pop) return;
    _TT.searchOpen = !_TT.searchOpen;
    wrap.classList.toggle('is-open', _TT.searchOpen);
    pop.classList.toggle('is-open', _TT.searchOpen);
    if (_TT.searchOpen) {
      _positionSymbolPop();
      if (inp) {
        inp.value = '';
        setTimeout(() => inp.focus(), 20);
      }
      _TT.searchHiIdx = 0;
      _fetchSymbolSearch('');
    }
  };

  window.ttOnSymbolSearchInput = function ttOnSymbolSearchInput() {
    const inp = document.getElementById('ttSymSearchInput');
    const q = inp ? inp.value.trim() : '';
    if (_TT.searchTimer) window.clearTimeout(_TT.searchTimer);
    _TT.searchTimer = setTimeout(() => _fetchSymbolSearch(q), 140);
  };

  window.ttOnSymbolSearchKeydown = function ttOnSymbolSearchKeydown(ev) {
    if (!ev) return;
    const list = _TT.searchItems || [];
    if (ev.key === 'Escape') {
      ev.preventDefault();
      _closeSymbolSearch();
      return;
    }
    if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      if (list.length) {
        _TT.searchHiIdx = (_TT.searchHiIdx + 1) % list.length;
        _renderSymbolSearchResults();
      }
      return;
    }
    if (ev.key === 'ArrowUp') {
      ev.preventDefault();
      if (list.length) {
        _TT.searchHiIdx = (_TT.searchHiIdx - 1 + list.length) % list.length;
        _renderSymbolSearchResults();
      }
      return;
    }
    if (ev.key === 'Enter') {
      ev.preventDefault();
      const inp = document.getElementById('ttSymSearchInput');
      const raw = inp ? inp.value.trim().toUpperCase() : '';
      if (list.length && list[_TT.searchHiIdx] && list[_TT.searchHiIdx].symbol) {
        window.ttSelectSearchedSymbol(list[_TT.searchHiIdx].symbol);
      } else if (raw) {
        let sym = raw.replace(/\s+/g, '').replace('/', '');
        if (_TT.market === 'crypto' && !/(USDT|USDC|BUSD|FDUSD)$/i.test(sym)) {
          sym = sym + 'USDT';
        }
        window.ttSelectSearchedSymbol(sym);
      }
    }
  };

  window.ttSelectSearchedSymbol = function ttSelectSearchedSymbol(sym) {
    const clean = String(sym || '').trim().toUpperCase();
    _closeSymbolSearch();
    if (!clean || clean === _TT.symbol) return;
    _TT.symbol = clean;
    _clearRoute();
    _syncSymbolSelect();
    _loadSnapshot();
  };

  if (typeof document !== 'undefined') {
    document.addEventListener('click', (e) => {
      if (!_TT.searchOpen) return;
      const wrap = document.getElementById('pqTtSymbol');
      const pop = document.getElementById('ttSymPop');
      if ((wrap && wrap.contains(e.target)) || (pop && pop.contains(e.target))) return;
      _closeSymbolSearch();
    });
    window.addEventListener('resize', () => {
      if (_TT.searchOpen) _positionSymbolPop();
    });
    window.addEventListener('scroll', () => {
      if (_TT.searchOpen) _positionSymbolPop();
    }, true);
  }

  function _syncControlsDom() {
    document.querySelectorAll('#ttIntervalPills button[data-tt-iv]').forEach((b) => {
      b.classList.toggle('active', b.dataset.ttIv === _TT.interval);
    });
    document.querySelectorAll('#ttIndPills button[data-tt-ind]').forEach((b) => {
      const k = b.dataset.ttInd;
      b.classList.toggle('active', Boolean(_TT.indicators[k]));
    });
    document.querySelectorAll('#ttSubIndPills button[data-tt-sub]').forEach((b) => {
      b.classList.toggle('active', b.dataset.ttSub === _TT.subIndicator);
    });
    document.querySelectorAll('#ttMarketSeg button[data-tt-mkt]').forEach((b) => {
      b.classList.toggle('active', b.dataset.ttMkt === _TT.market);
    });
    document.querySelectorAll('#ttModeSeg button[data-tt-mode]').forEach((b) => {
      b.classList.toggle('active', b.dataset.ttMode === _TT.mode);
    });
    document.querySelectorAll('#ttSideSeg button[data-tt-side]').forEach((b) => {
      b.classList.toggle('active', b.dataset.ttSide === _TT.side);
    });
    document.querySelectorAll('#ttTypeSeg button[data-tt-type]').forEach((b) => {
      b.classList.toggle('active', b.dataset.ttType === _TT.orderType);
    });
    document.querySelectorAll('#ttSizeModeSeg button[data-tt-sz]').forEach((b) => {
      b.classList.toggle('active', b.dataset.ttSz === _TT.sizeMode);
    });
    document.querySelectorAll('#ttBottomTabs button[data-tt-btab]').forEach((b) => {
      b.classList.toggle('active', b.dataset.ttBtab === _TT.bottomTab);
    });

    const szAssetBtn = document.getElementById('ttSzAssetBtn');
    if (szAssetBtn) {
      szAssetBtn.textContent = _TT.market === 'tradfi'
        ? _L(`按股数 (${_baseAsset()})`, `By Shares (${_baseAsset()})`)
        : _L(`按 ${_baseAsset()}`, `By ${_baseAsset()}`);
    }
    const szUsdBtn = document.getElementById('ttSzUsdBtn');
    if (szUsdBtn) szUsdBtn.textContent = _L(`按 ${_quoteCur()}`, `By ${_quoteCur()}`);

    const pxInp = document.getElementById('ttPriceInput');
    const pxUnit = document.getElementById('ttPriceUnit');
    const amtUnit = document.getElementById('ttAmountUnit');
    if (pxUnit) pxUnit.textContent = _quoteCur();
    if (amtUnit) amtUnit.textContent = _TT.sizeMode === 'usd' ? _quoteCur() : _baseAsset();
    if (pxInp) {
      pxInp.disabled = _TT.orderType === 'MARKET';
      if (_TT.orderType === 'MARKET' && _TT.book) {
        const px = _TT.side === 'BUY' ? _TT.book.ask : _TT.book.bid;
        pxInp.value = Number(px || _TT.book.mid_price || 0).toFixed(_TT.book.price_decimals || 2);
      }
    }

    const subBtn = document.getElementById('ttSubmitOrderBtn');
    const reset = document.querySelector('[onclick="ttResetPaperAccount()"]');
    if (reset) reset.disabled = !_canTrade() || _TT.mode !== 'paper';
    if (subBtn) {
      subBtn.disabled = !_canTrade() || _TT.submitting;
      subBtn.classList.toggle('is-buy', _TT.side === 'BUY');
      subBtn.classList.toggle('is-sell', _TT.side === 'SELL');
      subBtn.classList.toggle('is-live', _TT.mode === 'live');
      const actionTxt = _TT.side === 'BUY'
        ? _L(`买入 ${_baseAsset()}`, `Buy ${_baseAsset()}`)
        : _L(`卖出 ${_baseAsset()}`, `Sell ${_baseAsset()}`);
      subBtn.textContent = !_accountRoute() ? _L('仅供查看', 'Read only') :
        (_TT.mode === 'live' ? `${_L('实盘', 'LIVE')} · ${actionTxt}` : actionTxt);
    }

    const liveWarn = document.getElementById('ttLiveSafetyNote');
    if (liveWarn) {
      if (_TT.mode === 'live') {
        liveWarn.style.display = 'block';
        const sf = _TT.liveSafety || {};
        if (sf.can_trade_live) {
          liveWarn.className = 'tt-live-note is-ok';
          const permTag = sf.vault_permanent ? _L(' · 金库永久解封', ' · Vault Permanent') : '';
          const modeTip = _L(' · 逐笔确认，市价按对手价限价提交', ' · Confirm each order');
          liveWarn.textContent = _L(
            `实盘安全门禁已就绪${permTag} · 单笔上限 ${_fmtUsd(sf.max_order_usd || 250)}${modeTip}`,
            `Live Gate Ready${permTag} · Single Cap ${_fmtUsd(sf.max_order_usd || 250)}${modeTip}`
          );
        } else {
          liveWarn.className = 'tt-live-note is-warn';
          const isEn = typeof isNonZhLang === 'function' ? isNonZhLang() : (typeof _curLang !== 'undefined' && _curLang !== 'zh-CN' && _curLang !== 'zh-TW');
          const reasonMsg = isEn
            ? ((sf.reasons_en && sf.reasons_en[0]) || 'Unseal PrismVault and disable KILL switch first.')
            : ((sf.reasons && sf.reasons[0]) || '需先解封金库并关闭 KILL 开关');
          liveWarn.textContent = _L(`实盘受保护：${reasonMsg}`, `Live Protected: ${reasonMsg}`);
        }
      } else {
        liveWarn.style.display = 'none';
      }
    }
  }

  function _renderStatusHeader() {
    const pairEl = document.getElementById('ttTopPairLabel');
    const venueBadgeEl = document.getElementById('ttVenueBadge');
    const healthEl = document.getElementById('ttTopHealthPill');
    const streamEl = document.getElementById('ttTopStreamMeta');
    const metaChips = document.getElementById('ttChartMetaChips');
    const bk = _TT.book || {};
    const session = String(bk.market_session || '');
    const isClosed = _TT.market === 'tradfi' && (session === 'closed' || session === 'maintenance');
    const isWsLive = _TT.market === 'crypto' && _TT.wsConnected;

    if (pairEl) {
      const venueTag = _TT.product === 'perpetual' ? _L('永续', 'Perpetual') :
        (_TT.product === 'spot' ? _L('现货', 'Spot') : _L('美股', 'US Equity'));
      pairEl.innerHTML = `<strong>${_esc(_TT.symbol)}</strong><span>/ ${venueTag}</span>`;
    }
    if (venueBadgeEl) {
      venueBadgeEl.textContent = _venueDisplayLabel();
    }
    if (healthEl) {
      if (isWsLive) {
        healthEl.className = 'tt-health-pill is-ok';
        healthEl.innerHTML = `<i class="tt-dot tt-dot-pulse"></i>${_L('WS 实时直连', 'WS Live')}`;
      } else if (isClosed) {
        healthEl.className = 'tt-health-pill is-warn';
        healthEl.innerHTML = `<i class="tt-dot"></i>${session === 'maintenance' ? _L('清算维护 (20–21 ET)', 'Maintenance (20–21 ET)') : _L('美股休市', 'Market Closed')}`;
      } else if (bk.realtime === false || bk.feed_source === 'schwab_l1_reference') {
        healthEl.className = 'tt-health-pill is-warn';
        healthEl.textContent = _L('仅供参考', 'Reference only');
      } else if (bk.healthy === true) {
        const sessTxt = session === 'pre_market'
          ? _L('盘前实时 (23h)', 'Pre-Market (23h)')
          : (session === 'after_hours'
            ? _L('盘后实时 (23h)', 'After-Hours (23h)')
            : (session === 'overnight'
              ? _L('夜盘实时 (23h)', 'Overnight (23h)')
              : _L('行情实时', 'Live Feed')));
        healthEl.className = 'tt-health-pill is-ok';
        healthEl.innerHTML = `<i class="tt-dot tt-dot-pulse"></i>${sessTxt}`;
      } else {
        healthEl.className = 'tt-health-pill is-warn';
        healthEl.innerHTML = `<i class="tt-dot"></i>${_L('暂无行情', 'No feed')}`;
      }
    }
    if (streamEl) {
      const srcMap = {
        binance_ws_live: _L('币安 L2 毫秒直连', 'Binance L2 WS'),
        binance_l2_live: _L('币安 L2 盘口', 'Binance L2'),
        schwab_l1_live: _L('嘉信 L1 NBBO', 'Schwab L1 NBBO'),
        yahoo_l1_proxy: _L('雅虎代理报价', 'Yahoo L1 Proxy'),
        offline_reference: _L('离线参考', 'Offline Ref'),
      };
      const feedKey = isWsLive ? 'binance_ws_live' : bk.feed_source;
      const srcTxt = srcMap[feedKey] || feedKey || '—';
      const spreadTxt = bk.spread_bps != null ? `${Number(bk.spread_bps).toFixed(2)} bps` : '--';
      const qTime = bk.quote_time_ms ? _fmtClockHms(bk.quote_time_ms) : (bk.quote_time_str || '--:--:--');
      const switchHint = isClosed
        ? ` <span class="tt-stream-sep">·</span> <button type="button" class="tt-stream-jump" onclick="openVenueInNewTab('binance')">${_L('新标签页开币安 ↗', 'Open Binance Tab ↗')}</button>`
        : '';
      streamEl.innerHTML =
        `<span class="tt-stream-k">${_L('行情流', 'STREAM')}</span> ` +
        `<span class="tt-stream-v">${_esc(srcTxt)}</span> ` +
        `<span class="tt-stream-sep">·</span> ` +
        `<span class="tt-stream-sp">${_L('点差', 'Spread')} ${spreadTxt}</span> ` +
        `<span class="tt-stream-sep">·</span> ` +
        `<span class="tt-stream-ts" title="${_L('最近真实报价时间', 'Latest quote timestamp')}">${_esc(qTime)}</span>` +
        switchHint;
    }
    if (metaChips) {
      const activeInds = Object.keys(_TT.indicators)
        .filter((k) => _TT.indicators[k])
        .map((k) => k.toUpperCase());
      const cd = _formatBarCountdown();
      metaChips.innerHTML = [
        `<span class="tt-meta-chip">${_esc(_TT.interval.toUpperCase())} OHLCV</span>`,
        `<span class="tt-meta-chip">${_TT.candles.length} Bars</span>`,
        ...(cd ? [`<span class="tt-meta-chip tt-meta-cd">${_esc(cd)}</span>`] : []),
        ...activeInds.map((x) => `<span class="tt-meta-chip is-accent">${x}</span>`),
      ].join('');
    }
  }

  function _renderOrderBookAndTrades() {
    const bk = _TT.book;
    const obEl = document.getElementById('ttOrderBookBody');
    const trEl = document.getElementById('ttRecentTradesBody');
    if (!obEl || !trEl) return;
    if (!bk || !bk.healthy || !['l1_nbbo', 'l1_book', 'l2_book'].includes(bk.depth_mode)) {
      for (const el of [obEl, trEl]) {
        el.textContent = '—';
        const title = el.closest('.tt-book-card')?.querySelector('h3');
        if (title) title.textContent = _L('暂无行情', 'No feed');
      }
      return;
    }

    const pDec = bk.price_decimals != null ? bk.price_decimals : 2;
    const qDec = bk.qty_decimals != null ? bk.qty_decimals : 4;
    const isL1 = bk.depth_mode !== 'l2_book';
    const l1Tag = bk.depth_mode === 'l1_nbbo' ? 'L1 NBBO' : 'L1';
    const unit = bk.size_unit === 'contracts' ? _L('张', 'contracts') :
      (bk.size_unit === 'shares' ? _L('股', 'shares') : _baseAsset());
    for (const el of [obEl, trEl]) {
      const qty = el.closest('.tt-book-card')?.querySelector('.tt-ob-cols span:nth-child(2)');
      if (qty) qty.textContent = _L('数量', 'Size') + ' (' + unit + ')';
    }

    // 动态同步盘口与成交卡片的真实标题与表头（L2 深度 vs 诚实 L1 NBBO）
    const obCard = obEl.closest('.tt-book-card');
    if (obCard) {
      const h3 = obCard.querySelector('h3');
      const cols = obCard.querySelector('.tt-ob-cols');
      if (h3) {
        h3.textContent = isL1
          ? _TT.venue.toUpperCase() + ' · ' + l1Tag
          : _L('实时买卖盘口 (L2)', 'Live Order Book (L2)');
      }
      if (cols) cols.style.display = isL1 ? 'none' : '';
    }
    const trCard = trEl.closest('.tt-book-card');
    if (trCard) {
      const h3 = trCard.querySelector('h3');
      if (h3) {
        h3.textContent = bk.tape_mode === 'unavailable' ? _L('暂无逐笔成交', 'Tape unavailable') : bk.tape_mode === 'bar_tape_1m'
          ? _L('近期分钟成交节拍 (1m)', 'Recent 1m Bar Tape')
          : _L('最新逐笔成交 (Tick)', 'Live Trade Tape (Tick)');
      }
    }

    const flashCls = _TT.priceFlashDir === 'up'
      ? ' is-flash-up'
      : (_TT.priceFlashDir === 'down' ? ' is-flash-down' : '');

    if (isL1) {
      const askPx = Number(bk.ask || 0);
      const bidPx = Number(bk.bid || 0);
      const askSz = Number(bk.ask_size || 0);
      const bidSz = Number(bk.bid_size || 0);
      const bidPct = askSz > 0 && bidSz > 0 ? Math.round((bidSz / (askSz + bidSz)) * 100) : null;
      const askPct = 100 - bidPct;
      const regClose = Number(bk.regular_close || 0);
      const regPct = Number(bk.regular_pct || 0);
      const ds = bk.day_stats || {};
      const hasExtDiff = regClose > 0 && Math.abs(Number(bk.last_price || 0) - regClose) >= 0.02;
      const sessionBadge = bk.market_session === 'unknown' || bk.realtime === false ? '' : bk.market_session === 'closed'
        ? `<span class="tt-l1-badge is-closed">${_L('休市 · 非交易时段', 'Market Closed')}</span>`
        : (bk.market_session === 'maintenance'
          ? `<span class="tt-l1-badge is-closed">${_L('清算维护 · 20:00–21:00 ET', 'Maintenance · 20:00–21:00 ET')}</span>`
          : (bk.market_session === 'overnight'
            ? `<span class="tt-l1-badge is-ext">${_L('23h 夜盘时段', '23h Overnight')}</span>`
            : (bk.market_session === 'after_hours'
              ? `<span class="tt-l1-badge is-ext">${_L('盘后扩展时段', 'After-Hours')}</span>`
              : (bk.market_session === 'pre_market'
                ? `<span class="tt-l1-badge is-ext">${_L('盘前扩展时段', 'Pre-Market')}</span>`
                : `<span class="tt-l1-badge is-open">${_L('盘中 L1 实时', 'Regular Live')}</span>`))));

      obEl.innerHTML = `
        <div class="tt-l1-wrap">
          <div class="tt-l1-head">
            <span class="tt-l1-exch">${_esc(bk.exchange || 'US')} · ${l1Tag}</span>
            ${sessionBadge}
          </div>

          <div class="tt-l1-quotes">
            <div class="tt-l1-side is-ask" onclick="ttPickBookPrice('${askPx.toFixed(pDec)}')" title="${_L('点击回填卖一价', 'Fill best ask')}">
              <span class="tt-l1-k">${_L('卖一 Ask', 'Best Ask')}</span>
              <strong class="tt-l1-px">${_fmtPx(askPx, pDec)}</strong>
              <span class="tt-l1-sz">${askSz > 0 ? `${_fmtQty(askSz, 0)} ${_L('股', 'sh')}` : '--'}</span>
            </div>
            <div class="tt-l1-side is-bid" onclick="ttPickBookPrice('${bidPx.toFixed(pDec)}')" title="${_L('点击回填买一价', 'Fill best bid')}">
              <span class="tt-l1-k">${_L('买一 Bid', 'Best Bid')}</span>
              <strong class="tt-l1-px">${_fmtPx(bidPx, pDec)}</strong>
              <span class="tt-l1-sz">${bidSz > 0 ? `${_fmtQty(bidSz, 0)} ${_L('股', 'sh')}` : '--'}</span>
            </div>
          </div>

          ${bidPct === null ? '' : `<div class="tt-l1-imbalance" title="${_L('买一/卖一实时挂单量占比', 'L1 Bid/Ask Size Ratio')}">
            <div class="tt-l1-imb-labels">
              <span class="is-bid">${_L('买盘', 'Bid')} ${bidPct}%</span>
              <span class="tt-l1-sp">${_L('点差', 'Spread')} ${Number(bk.spread_bps || 0).toFixed(2)} bps</span>
              <span class="is-ask">${_L('卖盘', 'Ask')} ${askPct}%</span>
            </div>
            <div class="tt-l1-imb-bar">
              <i class="is-bid" style="width:${bidPct}%"></i>
              <i class="is-ask" style="width:${askPct}%"></i>
            </div>
          </div>`}

          <div class="tt-ob-mid${flashCls}" onclick="ttPickBookPrice('${Number(bk.mid_price || 0).toFixed(pDec)}')" title="${_L('点击填入中间价', 'Click to fill mid price')}">
            <strong class="tt-ob-mid-px">${_fmtPx(bk.last_price || bk.mid_price, pDec)}</strong>
            <span class="tt-ob-mid-lbl">${hasExtDiff
              ? (bk.market_session === 'pre_market'
                ? _L('盘前最新报价', 'Pre-Market Quote')
                : (bk.market_session === 'overnight'
                  ? _L('夜盘最新报价', 'Overnight Quote')
                  : _L('盘后最新报价', 'After-Hours Quote')))
              : _L('L1 最新报价', 'L1 Last Price')}</span>
          </div>

          ${hasExtDiff ? `
          <div class="tt-l1-ext-note">
            <span>${_L('常规盘收盘', 'Regular Close')} <b>${_fmtPx(regClose, pDec)}</b></span>
            <span class="${regPct >= 0 ? 'is-gain' : 'is-loss'}">${regPct >= 0 ? '+' : ''}${regPct.toFixed(2)}%</span>
          </div>` : ''}

          <div class="tt-l1-stats">
            <div><span>${_L('今开', 'Open')}</span><b>${ds.open > 0 ? _fmtPx(ds.open, pDec) : '--'}</b></div>
            <div><span>${_L('最高', 'High')}</span><b>${ds.high > 0 ? _fmtPx(ds.high, pDec) : '--'}</b></div>
            <div><span>${_L('最低', 'Low')}</span><b>${ds.low > 0 ? _fmtPx(ds.low, pDec) : '--'}</b></div>
            <div><span>${_L('日成交量', 'Volume')}</span><b>${_fmtCompactVol(ds.volume)}</b></div>
          </div>

          <div class="tt-l1-foot">
            <span>${_L('报价时间', 'Quote Time')} ${_esc(bk.quote_time_ms ? _fmtClockHms(bk.quote_time_ms) : (bk.quote_time_str || '--'))}</span>
            <span>${_L('真实一档 · 零伪造深度', 'True L1 · No Synthetic Depth')}</span>
          </div>
        </div>`;
    } else {
      const asks = Array.isArray(bk.asks) ? bk.asks.slice(-6) : [];
      const bids = Array.isArray(bk.bids) ? bk.bids.slice(0, 6) : [];
      const maxTotal = Math.max(
        1,
        ...asks.map((r) => Number(r.total) || 0),
        ...bids.map((r) => Number(r.total) || 0)
      );

      const rowHtml = (r, sideCls) => {
        const pct = Math.min(100, Math.max(6, ((Number(r.total) || 0) / maxTotal) * 100));
        const rawPx = Number(r.price).toFixed(pDec);
        return `<div class="tt-ob-row ${sideCls}" onclick="ttPickBookPrice('${rawPx}')" title="${_L(`点击回填限价 ${rawPx}`, `Click to fill limit price ${rawPx}`)}">
          ${r.total == null ? '' : `<span class="tt-ob-bar" style="width:${pct.toFixed(1)}%"></span>`}
          <span class="tt-ob-px">${_fmtPx(r.price, pDec)}</span>
          <span class="tt-ob-amt">${_fmtQty(r.amount, qDec)}</span>
          <span class="tt-ob-tot">${r.total == null ? '—' : _fmtPx(r.total, 2)}</span>
        </div>`;
      };

      const midHtml = `<div class="tt-ob-mid${flashCls}" onclick="ttPickBookPrice('${Number(bk.mid_price || 0).toFixed(pDec)}')" title="${_L('点击填入中间价', 'Click to fill mid price')}">
        <strong class="tt-ob-mid-px">${_fmtPx(bk.mid_price, pDec)}</strong>
        <span class="tt-ob-mid-lbl">${_L('盘口中间价', 'Mid Price')}</span>
      </div>`;

      obEl.innerHTML =
        asks.map((r) => rowHtml(r, 'is-ask')).join('') +
        midHtml +
        bids.map((r) => rowHtml(r, 'is-bid')).join('');
    }

    const trades = bk.tape_mode !== 'unavailable' && Array.isArray(bk.recent_trades) ? bk.recent_trades.slice(0, 14) : [];
    const isBarTape = bk.tape_mode === 'bar_tape_1m';
    trEl.innerHTML = trades.length
      ? trades
          .map(
            (t) => `<div class="tt-tr-row ${t.side === 'buy' ? 'is-buy' : 'is-sell'}">
              <span class="tt-tr-px">${_fmtPx(t.price, pDec)}</span>
              <span class="tt-tr-amt">${isBarTape ? _fmtCompactVol(t.amount) : _fmtQty(t.amount, qDec)}</span>
              <span class="tt-tr-time">${_esc(t.time || '--')}</span>
            </div>`
          )
          .join('')
      : `<div class="tt-empty-mini">${_L('等待实时成交数据…', 'Waiting for live trades…')}</div>`;
  }

  function _renderAccountSummary() {
    const acct = _TT.account;
    const bk = _TT.book || {};
    const box = document.getElementById('ttAccountStats');
    if (!box) return;
    if (!acct) {
      const estimate = document.getElementById('ttOrderEstValue');
      if (estimate) estimate.textContent = '—';
      box.textContent = !_accountRoute() ? _L('仅显示行情，未连接交易账户', 'Read only · No connected account') : _TT.mode === 'live'
        ? _L('实盘账户数据不可用，请到券商核对', 'Check the account with your broker')
        : _L('正在加载账户状态…', 'Loading account status…');
      return;
    }

    const base = _baseAsset();
    const pDec = bk.price_decimals != null ? bk.price_decimals : 2;
    const qDec = bk.qty_decimals != null ? bk.qty_decimals : 4;
    const markPx = Number(bk.mid_price || 0);
    const estEl = document.getElementById('ttOrderEstValue');

    const amtVal = Number((document.getElementById('ttAmountInput') || {}).value) || 0;
    const pxVal = _TT.orderType === 'MARKET'
      ? Number((_TT.side === 'BUY' ? bk.ask : bk.bid) || markPx)
      : (Number((document.getElementById('ttPriceInput') || {}).value) || markPx);
    const estNotional = _TT.sizeMode === 'usd' ? amtVal : amtVal * pxVal;
    const estQty = _TT.sizeMode === 'usd' ? (pxVal > 0 ? amtVal / pxVal : 0) : amtVal;
    if (estEl) {
      estEl.textContent = estNotional > 0
        ? `${_L('预估', 'Est.')} ${_fmtUsd(estNotional)} · ${_fmtQty(estQty, qDec)} ${base}`
        : `${_L('标记价', 'Mark')} ${_fmtPx(markPx, pDec)}`;
    }

    const pnlCls = Number(acct.total_pnl || 0) >= 0 ? 'is-gain' : 'is-loss';
    const pnlSign = Number(acct.total_pnl || 0) >= 0 ? '+' : '';

    box.innerHTML = `
      <div class="tt-stat-row">
        <div class="tt-stat-k">${_L('现金', 'Cash')} (${_quoteCur()})</div>
        <div class="tt-stat-v">
          <strong>${_fmtUsd(acct.cash_total)}</strong>
          <span>${_L('可用', 'Avail')} ${_fmtUsd(acct.cash_available)} · ${_L('锁定', 'Locked')} ${_fmtUsd(acct.cash_locked)}</span>
        </div>
      </div>
      <div class="tt-stat-row">
        <div class="tt-stat-k">${_esc(base)} / ${_L('仓位', 'Position')}</div>
        <div class="tt-stat-v">
          <strong>${_fmtQty(acct.position_qty, qDec)} ${_esc(base)}</strong>
          <span>${_L('可用', 'Avail')} ${_fmtQty(acct.position_available, qDec)} · ${_L('锁定', 'Locked')} ${_fmtQty(acct.position_locked, qDec)}</span>
        </div>
      </div>
      <div class="tt-stat-row">
        <div class="tt-stat-k">${_L('账户估值', 'Equity')}</div>
        <div class="tt-stat-v">
          <strong>${_fmtUsd(acct.equity)}</strong>
          <span class="${pnlCls}">${pnlSign}${_fmtUsd(acct.total_pnl)} (${pnlSign}${Number(acct.total_pnl_pct || 0).toFixed(2)}%) · ${_L('标记', 'Mark')} ${_fmtPx(markPx, pDec)}</span>
        </div>
      </div>
    `;
  }

  function _renderBottomPanel() {
    const acct = _TT.account;
    const body = document.getElementById('ttBottomBody');
    const cOrd = document.getElementById('ttCountOrders');
    const cPos = document.getElementById('ttCountPositions');
    const cFill = document.getElementById('ttCountFills');
    if (!body) return;
    if (!acct) {
      body.textContent = '';
      for (const cell of [cOrd, cPos, cFill]) if (cell) cell.textContent = '—';
      return;
    }

    const orders = Array.isArray(acct.open_orders) ? acct.open_orders : [];
    const positions = Array.isArray(acct.positions) ? acct.positions : [];
    const fills = Array.isArray(acct.fills) ? acct.fills : [];
    if (cOrd) cOrd.textContent = String(orders.length);
    if (cPos) cPos.textContent = String(positions.length);
    if (cFill) cFill.textContent = String(fills.length);

    if (_TT.bottomTab === 'orders') {
      if (!orders.length) {
        body.innerHTML = `<div class="tt-empty-mini">${_L('当前暂无未成交限价挂单。挂低于卖一的买单或高于买一的卖单将在此排队等待撮合。', 'No open limit orders. Bids below best ask or asks above best bid queue here for matching.')}</div>`;
        return;
      }
      body.innerHTML = `<div class="tt-mini-list">${orders
        .map(
          (o) => `<div class="tt-mini-item">
            <div class="tt-mi-main">
              <span class="tt-side-tag ${o.side === 'BUY' ? 'is-buy' : 'is-sell'}">${o.side}</span>
              <strong>${_esc(o.symbol)}</strong>
              <span class="tt-mi-num">${_fmtQty(o.quantity, 5)} @ ${_fmtPx(o.limit_price, 2)}</span>
            </div>
            <button type="button" class="tt-cancel-btn" onclick="ttCancelOrder('${_esc(o.order_id)}')">${_L('撤单', 'Cancel')}</button>
          </div>`
        )
        .join('')}</div>`;
      return;
    }

    if (_TT.bottomTab === 'positions') {
      if (!positions.length) {
        body.innerHTML = `<div class="tt-empty-mini">${_L('暂无模拟盘持仓。点击上方买入按钮立即建立第一笔测试头寸。', 'No open paper positions. Click Buy above to open your first test position.')}</div>`;
        return;
      }
      body.innerHTML = `<div class="tt-mini-list">${positions
        .map((p) => {
          const pc = Number(p.unrealized_pnl || 0) >= 0 ? 'is-gain' : 'is-loss';
          return `<div class="tt-mini-item">
            <div class="tt-mi-main">
              <strong>${_esc(p.display_symbol || p.symbol)}</strong>
              <span class="tt-mi-num">${_fmtQty(p.quantity, 5)} · ${_L('均价', 'Avg')} ${_fmtPx(p.avg_price, 2)}</span>
              <span class="tt-mi-pnl ${pc}">${Number(p.unrealized_pnl || 0) >= 0 ? '+' : ''}${_fmtUsd(p.unrealized_pnl)}</span>
            </div>
            <button type="button" class="tt-cancel-btn" onclick="ttFlattenSymbol('${_esc(p.symbol)}')">${_L('平仓', 'Flatten')}</button>
          </div>`;
        })
        .join('')}</div>`;
      return;
    }

    if (!fills.length) {
      body.innerHTML = `<div class="tt-empty-mini">${_L('暂无成交记录。', 'No fill records yet.')}</div>`;
      return;
    }
    body.innerHTML = `<div class="tt-mini-list">${fills
      .slice(0, 12)
      .map(
        (f) => `<div class="tt-mini-item">
          <div class="tt-mi-main">
            <span class="tt-side-tag ${f.side === 'BUY' ? 'is-buy' : 'is-sell'}">${_esc(f.side)}</span>
            <strong>${_esc(f.symbol)}</strong>
            <span class="tt-mi-num">${_fmtQty(f.quantity, 5)} @ ${_fmtPx(f.price, 2)}</span>
          </div>
          <span class="tt-mi-sub">${_fmtUsd(f.notional || (Number(f.quantity) * Number(f.price)))}</span>
        </div>`
      )
      .join('')}</div>`;
  }

  /* ==================== 三联专业图表渲染（PRICE + VOLUME + INDICATORS） ==================== */

  function _clearAllCanvases() {
    _ttDestroyTvLwc();
    _ttDestroyTvAdv();
    _ttSetExtraPanesVisible(true);
    ['ttPriceCanvas', 'ttVolCanvas', 'ttIndCanvas'].forEach((id) => {
      const cv = document.getElementById(id);
      if (!cv) return;
      cv.style.display = 'block';
      cv.style.width = '100%';
      cv.style.height = '100%';
      const ctx = cv.getContext('2d');
      if (ctx) {
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.clearRect(0, 0, cv.width || 0, cv.height || 0);
      }
    });
  }

  function _scheduleChartRender() {
    if (_TT.chartRafId) {
      window.cancelAnimationFrame(_TT.chartRafId);
      _TT.chartRafId = 0;
    }
    _TT.chartRafId = window.requestAnimationFrame(() => {
      _TT.chartRafId = 0;
      if (!_TT.active) return;
      _renderAllCharts();
    });
  }

  function _prepCanvas(id, minH) {
    if (!_TT.active) return null;
    const cv = document.getElementById(id);
    if (!cv || !cv.parentElement) return null;
    cv.style.width = '100%';
    cv.style.height = '100%';
    const rect = cv.parentElement.getBoundingClientRect();
    if (!rect || rect.width < 60 || rect.height < 40) return null;
    const w = Math.floor(rect.width);
    const h = Math.max(minH || 100, Math.floor(rect.height || minH || 100));
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const targetW = Math.floor(w * dpr);
    const targetH = Math.floor(h * dpr);
    if (cv.width !== targetW || cv.height !== targetH) {
      cv.width = targetW;
      cv.height = targetH;
    }
    const ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    return { cv, ctx, w, h };
  }

  function _palette() {
    if (_isLight()) {
      return {
        bg: '#ffffff',
        grid: 'rgba(15, 23, 42, 0.06)',
        text: '#64748b',
        textStrong: '#0f172a',
        up: '#059669',
        down: '#e11d48',
        upSoft: 'rgba(5, 150, 105, 0.42)',
        downSoft: 'rgba(225, 29, 72, 0.42)',
        sma20: '#f59e0b',
        ema50: '#3b82f6',
        boll: 'rgba(148, 163, 184, 0.72)',
        vwap: '#8b5cf6',
        cross: 'rgba(15, 23, 42, 0.35)',
        tagBg: '#0f172a',
        tagTxt: '#ffffff',
      };
    }
    return {
      bg: 'transparent',
      grid: 'rgba(148, 163, 184, 0.08)',
      text: '#7f91ad',
      textStrong: '#e6eefc',
      up: '#2dd4a0',
      down: '#f45b69',
      upSoft: 'rgba(45, 212, 160, 0.46)',
      downSoft: 'rgba(244, 91, 105, 0.46)',
      sma20: '#f5b041',
      ema50: '#5ba4ff',
      boll: 'rgba(148, 163, 184, 0.50)',
      vwap: '#a78bfa',
      cross: 'rgba(226, 232, 240, 0.32)',
      tagBg: '#27364f',
      tagTxt: '#f1f5f9',
    };
  }

  function _drawLine(ctx, arr, startIdx, endIdx, xOf, yOf, color, width, dash) {
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = width || 1.4;
    if (dash) ctx.setLineDash(dash);
    ctx.beginPath();
    let started = false;
    for (let i = startIdx; i < endIdx; i++) {
      const v = arr[i];
      if (v == null || !Number.isFinite(v)) {
        started = false;
        continue;
      }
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

  /* ==================== TradingView 三 Pane 联动引擎（Lightweight Charts v5 + BYOL 专业版） ==================== */
  const _TT_TV = {
    chart: null,
    host: null,
    advHost: null,
    advWidget: null,
    advFeed: null,
    advKey: '',
    advPendingKey: '',
    series: {},
    priceLines: [],
    subKey: '',
    lastViewKey: '',
    idxMap: new Map(),
    cache: null,
  };

  function _ttSetExtraPanesVisible(show) {
    const vCv = document.getElementById('ttVolCanvas');
    const iCv = document.getElementById('ttIndCanvas');
    const pHost = document.querySelector('.tt-canvas-host-price');
    if (vCv && vCv.closest('.tt-pane-block')) vCv.closest('.tt-pane-block').style.display = show ? '' : 'none';
    if (iCv && iCv.closest('.tt-pane-block')) iCv.closest('.tt-pane-block').style.display = show ? '' : 'none';
    if (pHost) pHost.classList.toggle('tt-tv-unified', !show);
  }

  function _ttDestroyTvLwc() {
    if (_TT_TV.chart) {
      try { _TT_TV.chart.remove(); } catch (_e) {}
      _TT_TV.chart = null;
    }
    _TT_TV.series = {};
    _TT_TV.priceLines = [];
    _TT_TV.subKey = '';
    _TT_TV.lastViewKey = '';
    if (_TT_TV.host) _TT_TV.host.style.display = 'none';
  }

  function _ttDestroyTvAdv() {
    if (_TT_TV.advWidget) {
      try { _TT_TV.advWidget.remove(); } catch (_e) {}
      _TT_TV.advWidget = null;
    }
    _TT_TV.advFeed = null;
    _TT_TV.advKey = '';
    if (_TT_TV.advHost) {
      _TT_TV.advHost.innerHTML = '';
      _TT_TV.advHost.style.display = 'none';
    }
  }

  function _ttEnsureTvHosts() {
    const pHost = document.querySelector('.tt-canvas-host-price');
    const pCv = document.getElementById('ttPriceCanvas');
    if (!pHost || !pCv) return false;
    if (!_TT_TV.host) {
      const d = document.createElement('div');
      d.className = 'tv-lwc-host tt-tv-lwc-host';
      d.style.display = 'none';
      d.addEventListener('dblclick', () => {
        if (_TT_TV.chart && _TT.candles.length && window.pqChartEngine && window.pqChartEngine.fitOptimalRange) {
          window.pqChartEngine.fitOptimalRange(_TT_TV.chart, _TT_TV.host, _TT.candles.length);
        }
      });
      pHost.insertBefore(d, pCv);
      _TT_TV.host = d;
    }
    if (!_TT_TV.advHost) {
      const d2 = document.createElement('div');
      d2.className = 'tv-adv-host tt-tv-adv-host';
      d2.id = 'ttTvAdvHost';
      d2.style.display = 'none';
      pHost.insertBefore(d2, pCv);
      _TT_TV.advHost = d2;
    }
    return true;
  }

  function _ttUpdateHudFromIdx(idx) {
    const hudEl = document.getElementById('ttPriceHud');
    const candles = _TT.candles;
    if (!hudEl || !candles || !candles.length) return;
    const safeIdx = Math.max(0, Math.min(candles.length - 1, idx));
    const curC = candles[safeIdx];
    const dec = (_TT.book && _TT.book.price_decimals != null) ? _TT.book.price_decimals : 2;
    const c = _TT_TV.cache || {};
    const s20 = c.sma20 ? c.sma20[safeIdx] : null;
    const e50 = c.ema50 ? c.ema50[safeIdx] : null;
    const md = c.macd && c.macd.dif ? c.macd.dif[safeIdx] : null;
    hudEl.innerHTML =
      `<span class="tt-hud-time">${_fmtTimeShort(curC.t)}</span>` +
      `<span>O <b>${_fmtPx(curC.o, dec)}</b></span>` +
      `<span>H <b>${_fmtPx(curC.h, dec)}</b></span>` +
      `<span>L <b>${_fmtPx(curC.l, dec)}</b></span>` +
      `<span class="${curC.c >= curC.o ? 'is-gain' : 'is-loss'}">C <b>${_fmtPx(curC.c, dec)}</b></span>` +
      (_TT.indicators.sma20 && s20 != null ? `<span class="tt-hud-sma">SMA20 ${_fmtPx(s20, dec)}</span>` : '') +
      (_TT.indicators.ema50 && e50 != null ? `<span class="tt-hud-ema">EMA50 ${_fmtPx(e50, dec)}</span>` : '') +
      (md != null ? `<span class="tt-hud-macd">MACD ${md.toFixed(2)}</span>` : '');
  }

  function _ttRenderLwc(candles) {
    const eng = window.pqChartEngine;
    const LC = window.LightweightCharts;
    if (!eng || !LC || typeof LC.createChart !== 'function' || !_ttEnsureTvHosts()) return false;
    const pCv = document.getElementById('ttPriceCanvas');
    if (pCv) pCv.style.display = 'none';
    _ttDestroyTvAdv();
    _ttSetExtraPanesVisible(false);
    _TT_TV.host.style.display = 'block';

    const isLight = _isLight();
    const baseOpt = eng.lwcLayoutOptions(isLight);
    const subMode = _TT.subIndicator || 'macd';
    const viewKey = `${_TT.market}|${_TT.symbol}|${_TT.interval}`;
    let savedLogicalRange = null;
    if (_TT_TV.chart && _TT_TV.subKey !== subMode) {
      try { savedLogicalRange = _TT_TV.chart.timeScale().getVisibleLogicalRange(); } catch (_e) {}
      _ttDestroyTvLwc();
      _TT_TV.host.style.display = 'block';
    } else if (_TT_TV.chart && _TT_TV.lastViewKey === viewKey) {
      try { savedLogicalRange = _TT_TV.chart.timeScale().getVisibleLogicalRange(); } catch (_e) {}
    }
    if (!_TT_TV.chart) {
      _TT_TV.chart = LC.createChart(_TT_TV.host, {
        ...baseOpt,
        autoSize: true,
        handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
        handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
      });
      _TT_TV.series.candles = _TT_TV.chart.addSeries(LC.CandlestickSeries, {
        upColor: isLight ? '#059669' : '#10b981',
        downColor: isLight ? '#e11d48' : '#f43f5e',
        borderUpColor: isLight ? '#059669' : '#10b981',
        borderDownColor: isLight ? '#e11d48' : '#f43f5e',
        wickUpColor: isLight ? '#059669' : '#10b981',
        wickDownColor: isLight ? '#e11d48' : '#f43f5e',
      }, 0);
      _TT_TV.series.sma20 = _TT_TV.chart.addSeries(LC.LineSeries, { color: '#f59e0b', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false }, 0);
      _TT_TV.series.ema50 = _TT_TV.chart.addSeries(LC.LineSeries, { color: '#38bdf8', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false }, 0);
      _TT_TV.series.bollUp = _TT_TV.chart.addSeries(LC.LineSeries, { color: 'rgba(129,140,248,0.8)', lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false }, 0);
      _TT_TV.series.bollLo = _TT_TV.chart.addSeries(LC.LineSeries, { color: 'rgba(129,140,248,0.8)', lineWidth: 1, lineStyle: 2, priceLineVisible: false, lastValueVisible: false }, 0);
      _TT_TV.series.vwap = _TT_TV.chart.addSeries(LC.LineSeries, { color: '#f472b6', lineWidth: 1.5, lineStyle: 1, priceLineVisible: false, lastValueVisible: false }, 0);
      _TT_TV.series.vol = _TT_TV.chart.addSeries(LC.HistogramSeries, { priceFormat: { type: 'volume' }, priceLineVisible: false, lastValueVisible: false }, 1);
      if (subMode === 'rsi') {
        _TT_TV.series.rsi = _TT_TV.chart.addSeries(LC.LineSeries, { color: '#a855f7', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: false }, 2);
        _TT_TV.series.rsi.createPriceLine({ price: 70, color: 'rgba(244,63,94,0.45)', lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
        _TT_TV.series.rsi.createPriceLine({ price: 30, color: 'rgba(16,185,129,0.45)', lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
      } else {
        _TT_TV.series.macdHist = _TT_TV.chart.addSeries(LC.HistogramSeries, { priceLineVisible: false, lastValueVisible: false }, 2);
        _TT_TV.series.macdDif = _TT_TV.chart.addSeries(LC.LineSeries, { color: '#38bdf8', lineWidth: 1.35, priceLineVisible: false, lastValueVisible: false }, 2);
        _TT_TV.series.macdDea = _TT_TV.chart.addSeries(LC.LineSeries, { color: '#f59e0b', lineWidth: 1.35, priceLineVisible: false, lastValueVisible: false }, 2);
      }
      try {
        const panes = _TT_TV.chart.panes();
        if (panes && panes[1] && typeof panes[1].setStretchFactor === 'function') panes[1].setStretchFactor(0.22);
        if (panes && panes[2] && typeof panes[2].setStretchFactor === 'function') panes[2].setStretchFactor(0.24);
      } catch (_e) {}
      _TT_TV.subKey = subMode;
      _TT_TV.theme = isLight;
      _TT_TV.chart.subscribeCrosshairMove((param) => {
        if (!param || param.time == null) {
          _ttUpdateHudFromIdx(_TT.candles.length - 1);
          return;
        }
        const orig = _TT_TV.idxMap.get(Number(param.time));
        _ttUpdateHudFromIdx(orig != null ? orig : (_TT.candles.length - 1));
      });
    } else if (_TT_TV.theme !== isLight) {
      _TT_TV.theme = isLight;
      _TT_TV.chart.applyOptions(eng.lwcThemeOptions ? eng.lwcThemeOptions(isLight) : { layout: baseOpt.layout, grid: baseOpt.grid });
      if (_TT_TV.series.candles) {
        _TT_TV.series.candles.applyOptions({
          upColor: isLight ? '#059669' : '#10b981',
          downColor: isLight ? '#e11d48' : '#f43f5e',
          borderUpColor: isLight ? '#059669' : '#10b981',
          borderDownColor: isLight ? '#e11d48' : '#f43f5e',
          wickUpColor: isLight ? '#059669' : '#10b981',
          wickDownColor: isLight ? '#e11d48' : '#f43f5e',
        });
      }
    }

    const indApi = window.PrismKlineIndicators || {};
    const closes = candles.map((c) => Number(c.c));
    const sma20 = indApi.calcSMA ? indApi.calcSMA(closes, 20) : [];
    const ema50 = indApi.calcEMA ? indApi.calcEMA(closes, 50) : [];
    const boll = indApi.calcBOLL ? indApi.calcBOLL(closes, 20, 2) : { upper: [], lower: [] };
    const vwap = indApi.calcVWAP ? indApi.calcVWAP(candles) : [];
    const macd = indApi.calcMACD ? indApi.calcMACD(closes, 12, 26, 9) : { dif: [], dea: [], hist: [] };
    const rsi = indApi.calcRSI ? indApi.calcRSI(closes, 14) : [];
    _TT_TV.cache = { sma20, ema50, macd };

    const { bars, idxMap } = eng.dedupSortedBars(candles);
    if (!bars.length) return false;
    _TT_TV.idxMap = idxMap;
    const mapL = (arr) => {
      const out = [];
      for (const b of bars) {
        const v = arr[b.origIdx];
        if (v != null && Number.isFinite(Number(v))) out.push({ time: b.time, value: Number(v) });
      }
      return out;
    };
    _TT_TV.series.candles.setData(bars.map((b) => ({ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close })));
    _TT_TV.series.sma20.setData(_TT.indicators.sma20 ? mapL(sma20) : []);
    _TT_TV.series.ema50.setData(_TT.indicators.ema50 ? mapL(ema50) : []);
    _TT_TV.series.bollUp.setData(_TT.indicators.boll ? mapL(boll.upper) : []);
    _TT_TV.series.bollLo.setData(_TT.indicators.boll ? mapL(boll.lower) : []);
    _TT_TV.series.vwap.setData(_TT.indicators.vwap ? mapL(vwap) : []);
    _TT_TV.series.vol.setData(bars.map((b) => ({
      time: b.time,
      value: b.volume,
      color: b.close >= b.open ? 'rgba(16,185,129,0.44)' : 'rgba(244,63,94,0.44)',
    })));
    if (subMode === 'rsi' && _TT_TV.series.rsi) {
      _TT_TV.series.rsi.setData(mapL(rsi));
    } else if (_TT_TV.series.macdHist) {
      _TT_TV.series.macdDif.setData(mapL(macd.dif));
      _TT_TV.series.macdDea.setData(mapL(macd.dea));
      _TT_TV.series.macdHist.setData(bars.map((b) => {
        const v = macd.hist[b.origIdx];
        return v != null && Number.isFinite(v) ? { time: b.time, value: v, color: v >= 0 ? 'rgba(16,185,129,0.58)' : 'rgba(244,63,94,0.58)' } : null;
      }).filter(Boolean));
    }
    for (const pl of _TT_TV.priceLines) {
      try { _TT_TV.series.candles.removePriceLine(pl); } catch (_e) {}
    }
    _TT_TV.priceLines = [];
    if (_TT.account && Number(_TT.account.position_qty) > 0 && Number(_TT.account.position_avg_price) > 0) {
      _TT_TV.priceLines.push(_TT_TV.series.candles.createPriceLine({
        price: Number(_TT.account.position_avg_price),
        color: '#38bdf8',
        lineWidth: 1.3,
        lineStyle: 2,
        axisLabelVisible: true,
        title: 'AVG',
      }));
    }
    if (_TT.account && Array.isArray(_TT.account.open_orders)) {
      _TT.account.open_orders
        .filter((o) => o && o.symbol === _TT.symbol && Number(o.limit_price) > 0)
        .slice(0, 4)
        .forEach((o) => {
          const oc = o.side === 'BUY' ? (isLight ? '#059669' : '#10b981') : (isLight ? '#e11d48' : '#f43f5e');
          _TT_TV.priceLines.push(_TT_TV.series.candles.createPriceLine({
            price: Number(o.limit_price),
            color: oc,
            lineWidth: 1.1,
            lineStyle: 3,
            axisLabelVisible: true,
            title: String(o.side || 'LMT'),
          }));
        });
    }
    if (savedLogicalRange && bars.length) {
      try { _TT_TV.chart.timeScale().setVisibleLogicalRange(savedLogicalRange); } catch (_e) {}
      _TT_TV.lastViewKey = viewKey;
    } else if (_TT_TV.lastViewKey !== viewKey && bars.length) {
      _TT_TV.lastViewKey = viewKey;
      if (eng.fitOptimalRange) eng.fitOptimalRange(_TT_TV.chart, _TT_TV.host, bars.length);
      else _TT_TV.chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, bars.length - Math.min(bars.length, 90)), to: bars.length + 3 });
    }
    _ttUpdateHudFromIdx(candles.length - 1);
    return true;
  }

  async function _ttRenderAdvByol() {
    const eng = window.pqChartEngine;
    if (!eng || !_ttEnsureTvHosts()) return false;
    const isLight = _isLight();
    const lang = (typeof currentLang === 'function' && String(currentLang()).startsWith('zh')) ? 'zh' : 'en';
    const key = `${_TT.routeSeq}|${_TT.symbol}|${_TT.interval}|${isLight ? 'L' : 'D'}|${lang}`;
    if (_TT_TV.advWidget && _TT_TV.advKey === key) {
      if (_TT_TV.advFeed && _TT.candles.length) {
        const lc = _TT.candles[_TT.candles.length - 1];
        _TT_TV.advFeed._pushLive(_TT.symbol, lc.c, lc.t);
      }
      return true;
    }
    if (_TT_TV.advPendingKey === key) return true;
    _TT_TV.advPendingKey = key;
    const st = await eng.fetchByolStatus(false);
    if (!st || !st.byol_installed || !st.byol_entry) {
      if (_TT_TV.advPendingKey === key) _TT_TV.advPendingKey = '';
      return false;
    }
    const TV = await eng.ensureAdvancedScript(st.byol_entry);
    if (!TV || typeof TV.widget !== 'function') {
      if (_TT_TV.advPendingKey === key) _TT_TV.advPendingKey = '';
      return false;
    }
    if (!_TT.active || eng.getEffectiveEngine() !== 'tv_advanced_byol' || _TT_TV.advPendingKey !== key) return false;
    const pCv = document.getElementById('ttPriceCanvas');
    if (pCv) pCv.style.display = 'none';
    _ttDestroyTvLwc();
    _ttSetExtraPanesVisible(false);
    _ttDestroyTvAdv();
    _TT_TV.advHost.style.display = 'block';
    const refPrice = _TT.candles.length ? Number(_TT.candles[_TT.candles.length - 1].c) : 0;
    const feed = eng.createTvDatafeed({ ..._selection(), market: _TT.market, symbol: _TT.symbol,
      interval: _TT.interval, refPrice, isCurrent: () => _TT_TV.advKey === key });
    _TT_TV.advFeed = feed;
    _TT_TV.advKey = key;
    try {
      _TT_TV.advWidget = new TV.widget({
        container: _TT_TV.advHost.id,
        symbol: _TT.symbol || 'BTCUSDT',
        interval: feed.resolutionOf(_TT.interval),
        datafeed: feed,
        library_path: st.byol_library_path || '/tv-advanced/charting_library/',
        locale: lang,
        theme: isLight ? 'Light' : 'Dark',
        autosize: true,
        disabled_features: ['use_localstorage_for_settings', 'header_symbol_search'],
      });
      _TT_TV.advPendingKey = '';
      return true;
    } catch (_e) {
      _TT_TV.advPendingKey = '';
      _ttDestroyTvAdv();
      return false;
    }
  }

  function _renderAllCharts() {
    const candles = _TT.candles;
    const hudEl = document.getElementById('ttPriceHud');
    const eng = window.pqChartEngine;
    const mode = eng ? eng.getEffectiveEngine() : 'canvas';
    if (candles && candles.length >= 2 && mode === 'tv_advanced_byol') {
      _ttRenderAdvByol().then((ok) => {
        if (!ok && _TT.active && candles === _TT.candles && !_ttRenderLwc(candles)) _renderAllChartsCanvas(candles, hudEl);
      });
      return;
    }
    if (candles && candles.length >= 2 && mode === 'lightweight') {
      if (_ttRenderLwc(candles)) return;
      if (eng) eng.ensureLightweight().then((lc) => { if (lc && _TT.active && _TT.candles.length >= 2) _renderAllCharts(); });
    }
    _ttDestroyTvLwc();
    _ttDestroyTvAdv();
    _ttSetExtraPanesVisible(true);
    const pCv = document.getElementById('ttPriceCanvas');
    if (pCv) pCv.style.display = 'block';
    _renderAllChartsCanvas(candles, hudEl);
  }

  function _renderAllChartsCanvas(candles, hudEl) {
    const pPrep = _prepCanvas('ttPriceCanvas', 280);
    const vPrep = _prepCanvas('ttVolCanvas', 108);
    const iPrep = _prepCanvas('ttIndCanvas', 108);
    if (!pPrep || !vPrep || !iPrep) return;

    const pal = _palette();
    if (!candles || candles.length < 2) {
      pPrep.ctx.fillStyle = pal.text;
      pPrep.ctx.font = '13px var(--font-ui)';
      pPrep.ctx.fillText(_L('正在同步实时 K 线与指标…', 'Syncing live candles & indicators…'), 18, 36);
      return;
    }

    const indApi = window.PrismKlineIndicators || {};
    const closes = candles.map((c) => Number(c.c));
    const sma20 = indApi.calcSMA ? indApi.calcSMA(closes, 20) : [];
    const ema50 = indApi.calcEMA ? indApi.calcEMA(closes, 50) : [];
    const boll = indApi.calcBOLL ? indApi.calcBOLL(closes, 20, 2) : { upper: [], lower: [] };
    const vwap = indApi.calcVWAP ? indApi.calcVWAP(candles) : [];
    const macd = indApi.calcMACD ? indApi.calcMACD(closes, 12, 26, 9) : { dif: [], dea: [], hist: [] };
    const rsi = indApi.calcRSI ? indApi.calcRSI(closes, 14) : [];

    const n = candles.length;
    const vis = Math.max(24, Math.min(n, _TT.visibleCount));
    const maxOff = Math.max(0, n - vis);
    _TT.rightOffset = Math.max(0, Math.min(maxOff, _TT.rightOffset));
    const endIdx = n - _TT.rightOffset;
    const startIdx = Math.max(0, endIdx - vis);
    const span = Math.max(1, endIdx - startIdx);

    const padL = 12;
    const padR = 68;
    const plotW = Math.max(120, pPrep.w - padL - padR);
    const step = plotW / span;
    const barW = Math.max(2, Math.min(11, step * 0.68));
    const xOf = (idx) => padL + (idx - startIdx + 0.5) * step;

    let activeIdx = endIdx - 1;
    if (_TT.hoverX >= padL && _TT.hoverX <= padL + plotW) {
      const rel = Math.floor((_TT.hoverX - padL) / step);
      activeIdx = Math.max(startIdx, Math.min(endIdx - 1, startIdx + rel));
    }
    _TT.hoverIdx = activeIdx;

    const dec = (_TT.book && _TT.book.price_decimals != null) ? _TT.book.price_decimals : 2;
    const curC = candles[activeIdx];
    if (hudEl && curC) {
      const s20 = sma20[activeIdx];
      const e50 = ema50[activeIdx];
      const md = macd.dif[activeIdx];
      hudEl.innerHTML =
        `<span class="tt-hud-time">${_fmtTimeShort(curC.t)}</span>` +
        `<span>O <b>${_fmtPx(curC.o, dec)}</b></span>` +
        `<span>H <b>${_fmtPx(curC.h, dec)}</b></span>` +
        `<span>L <b>${_fmtPx(curC.l, dec)}</b></span>` +
        `<span class="${curC.c >= curC.o ? 'is-gain' : 'is-loss'}">C <b>${_fmtPx(curC.c, dec)}</b></span>` +
        (_TT.indicators.sma20 && s20 != null ? `<span class="tt-hud-sma">SMA20 ${_fmtPx(s20, dec)}</span>` : '') +
        (_TT.indicators.ema50 && e50 != null ? `<span class="tt-hud-ema">EMA50 ${_fmtPx(e50, dec)}</span>` : '') +
        (md != null ? `<span class="tt-hud-macd">MACD ${md.toFixed(2)}</span>` : '');
    }

    // 计算对齐的 X 轴时间刻度索引（5~7 个自适应不重叠刻度）
    const tickCount = Math.max(4, Math.min(7, Math.floor(plotW / 112)));
    const tickIndices = [];
    const seenDates = new Set();
    for (let k = 0; k < tickCount; k++) {
      const frac = tickCount === 1 ? 0.5 : (k + 0.35) / tickCount;
      const idx = Math.min(endIdx - 1, Math.max(startIdx, Math.round(startIdx + frac * (span - 1))));
      if (tickIndices.length && tickIndices[tickIndices.length - 1].idx === idx) continue;
      const dt = new Date(Number(candles[idx].t) * 1000);
      const dayKey = `${dt.getFullYear()}-${dt.getMonth()}-${dt.getDate()}`;
      const showDate = k === 0 || !seenDates.has(dayKey);
      seenDates.add(dayKey);
      tickIndices.push({ idx, x: xOf(idx), label: _fmtAxisTime(candles[idx].t, _TT.interval, showDate) });
    }

    function _drawTimeAxis(ctx, w, botY, drawHoverPill) {
      ctx.save();
      ctx.strokeStyle = pal.grid;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, botY);
      ctx.lineTo(w - padR, botY);
      ctx.stroke();

      ctx.font = '10px var(--font-code)';
      ctx.fillStyle = pal.text;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      tickIndices.forEach((tk) => {
        if (tk.x < padL + 26 || tk.x > w - padR - 26) return;
        ctx.beginPath();
        ctx.moveTo(tk.x, botY);
        ctx.lineTo(tk.x, botY + 4);
        ctx.stroke();
        ctx.fillText(tk.label, tk.x, botY + 13);
      });

      if (drawHoverPill && _TT.hoverX >= padL && _TT.hoverX <= padL + plotW && curC) {
        const hx = xOf(activeIdx);
        const pillTxt = _fmtAxisTime(curC.t, _TT.interval, true);
        const tw = Math.max(66, ctx.measureText(pillTxt).width + 14);
        const px = Math.max(padL, Math.min(w - padR - tw, hx - tw / 2));
        const py = botY + 3;
        const ph = 18;
        ctx.fillStyle = _isLight() ? '#1d1d1f' : '#2563eb';
        ctx.beginPath();
        if (ctx.roundRect) {
          ctx.roundRect(px, py, tw, ph, 5);
        } else {
          ctx.rect(px, py, tw, ph);
        }
        ctx.fill();
        ctx.fillStyle = '#ffffff';
        ctx.font = '600 10px var(--font-code)';
        ctx.fillText(pillTxt, px + tw / 2, py + ph / 2 + 0.5);
      }
      ctx.restore();
    }

    /* --- 1) PRICE 主图 --- */
    {
      const { ctx, w, h } = pPrep;
      const topY = 14;
      const botY = h - 26;
      let hi = -Infinity;
      let lo = Infinity;
      for (let i = startIdx; i < endIdx; i++) {
        const c = candles[i];
        if (c.h > hi) hi = c.h;
        if (c.l < lo) lo = c.l;
        if (_TT.indicators.boll && boll.upper[i] != null) {
          if (boll.upper[i] > hi) hi = boll.upper[i];
          if (boll.lower[i] < lo) lo = boll.lower[i];
        }
      }
      const padRange = Math.max((hi - lo) * 0.08, hi * 0.0005, 1e-6);
      hi += padRange;
      lo -= padRange;
      const yOf = (val) => topY + ((hi - val) / Math.max(1e-9, hi - lo)) * (botY - topY);
      const valOfY = (yy) => hi - ((yy - topY) / Math.max(1, botY - topY)) * (hi - lo);

      ctx.font = '10.5px var(--font-code)';
      ctx.fillStyle = pal.text;
      ctx.strokeStyle = pal.grid;
      ctx.lineWidth = 1;
      for (let g = 0; g <= 4; g++) {
        const yy = topY + ((botY - topY) * g) / 4;
        const pVal = hi - ((hi - lo) * g) / 4;
        ctx.beginPath();
        ctx.moveTo(padL, yy);
        ctx.lineTo(w - padR, yy);
        ctx.stroke();
        ctx.fillText(_fmtPx(pVal, dec), w - padR + 6, yy + 3.5);
      }
      ctx.save();
      ctx.globalAlpha = 0.45;
      tickIndices.forEach((tk) => {
        ctx.beginPath();
        ctx.moveTo(tk.x, topY);
        ctx.lineTo(tk.x, botY);
        ctx.stroke();
      });
      ctx.restore();

      for (let i = startIdx; i < endIdx; i++) {
        const c = candles[i];
        const x = xOf(i);
        const up = c.c >= c.o;
        const col = up ? pal.up : pal.down;
        ctx.strokeStyle = col;
        ctx.fillStyle = col;
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.moveTo(x, yOf(c.h));
        ctx.lineTo(x, yOf(c.l));
        ctx.stroke();
        const yO = yOf(c.o);
        const yC = yOf(c.c);
        const top = Math.min(yO, yC);
        const bh = Math.max(1.4, Math.abs(yC - yO));
        ctx.fillRect(x - barW / 2, top, barW, bh);
      }

      if (_TT.indicators.boll) {
        _drawLine(ctx, boll.upper, startIdx, endIdx, xOf, yOf, pal.boll, 1.1, [3, 3]);
        _drawLine(ctx, boll.lower, startIdx, endIdx, xOf, yOf, pal.boll, 1.1, [3, 3]);
      }
      if (_TT.indicators.sma20) _drawLine(ctx, sma20, startIdx, endIdx, xOf, yOf, pal.sma20, 1.5);
      if (_TT.indicators.ema50) _drawLine(ctx, ema50, startIdx, endIdx, xOf, yOf, pal.ema50, 1.5);
      if (_TT.indicators.vwap) _drawLine(ctx, vwap, startIdx, endIdx, xOf, yOf, pal.vwap, 1.3, [4, 2]);

      if (_TT.account && Number(_TT.account.position_qty) > 0 && Number(_TT.account.position_avg_price) > 0) {
        const py = yOf(Number(_TT.account.position_avg_price));
        if (py >= topY && py <= botY) {
          ctx.save();
          ctx.strokeStyle = '#38bdf8';
          ctx.setLineDash([5, 4]);
          ctx.lineWidth = 1.2;
          ctx.beginPath();
          ctx.moveTo(padL, py);
          ctx.lineTo(w - padR, py);
          ctx.stroke();
          ctx.fillStyle = '#38bdf8';
          ctx.fillText(`AVG ${_fmtPx(_TT.account.position_avg_price, dec)}`, padL + 6, py - 4);
          ctx.restore();
        }
      }
      if (_TT.account && Array.isArray(_TT.account.open_orders)) {
        _TT.account.open_orders
          .filter((o) => o.symbol === _TT.symbol)
          .slice(0, 4)
          .forEach((o) => {
            const oy = yOf(Number(o.limit_price));
            if (oy >= topY && oy <= botY) {
              ctx.save();
              const oc = o.side === 'BUY' ? pal.up : pal.down;
              ctx.strokeStyle = oc;
              ctx.setLineDash([3, 3]);
              ctx.lineWidth = 1.1;
              ctx.beginPath();
              ctx.moveTo(padL, oy);
              ctx.lineTo(w - padR, oy);
              ctx.stroke();
              ctx.fillStyle = oc;
              ctx.fillText(`${o.side} ${_fmtPx(o.limit_price, dec)}`, padL + 6, oy - 3);
              ctx.restore();
            }
          });
      }

      const lastC = candles[endIdx - 1];
      if (lastC) {
        const ly = Math.max(topY + 10, Math.min(botY - 16, yOf(lastC.c)));
        const lc = lastC.c >= lastC.o ? pal.up : pal.down;
        const cdTxt = _formatBarCountdown();
        ctx.save();
        ctx.strokeStyle = lc;
        ctx.globalAlpha = 0.55;
        ctx.setLineDash([2, 3]);
        ctx.beginPath();
        ctx.moveTo(padL, ly);
        ctx.lineTo(w - padR, ly);
        ctx.stroke();
        ctx.globalAlpha = 1;
        ctx.fillStyle = lc;
        const tagH = cdTxt ? 28 : 18;
        ctx.beginPath();
        if (ctx.roundRect) {
          ctx.roundRect(w - padR + 2, ly - 9, padR - 4, tagH, 4);
        } else {
          ctx.rect(w - padR + 2, ly - 9, padR - 4, tagH);
        }
        ctx.fill();
        ctx.fillStyle = '#07131f';
        ctx.font = 'bold 10.5px var(--font-code)';
        ctx.fillText(_fmtPx(lastC.c, dec), w - padR + 6, ly + 3.5);
        if (cdTxt) {
          ctx.font = '600 9.5px var(--font-code)';
          ctx.globalAlpha = 0.85;
          ctx.fillText(cdTxt, w - padR + 6, ly + 15);
        }
        ctx.restore();
      }

      if (_TT.hoverX >= padL && _TT.hoverX <= padL + plotW) {
        const hx = xOf(activeIdx);
        ctx.save();
        ctx.strokeStyle = pal.cross;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(hx, topY);
        ctx.lineTo(hx, botY);
        ctx.stroke();

        if (_TT.hoverPane === 'price' && _TT.hoverY >= topY && _TT.hoverY <= botY) {
          const hy = _TT.hoverY;
          const hoverPx = valOfY(hy);
          ctx.beginPath();
          ctx.moveTo(padL, hy);
          ctx.lineTo(w - padR, hy);
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.fillStyle = _isLight() ? '#1d1d1f' : '#334155';
          ctx.beginPath();
          if (ctx.roundRect) {
            ctx.roundRect(w - padR + 2, hy - 9, padR - 4, 18, 4);
          } else {
            ctx.rect(w - padR + 2, hy - 9, padR - 4, 18);
          }
          ctx.fill();
          ctx.fillStyle = '#ffffff';
          ctx.font = '600 10px var(--font-code)';
          ctx.fillText(_fmtPx(hoverPx, dec), w - padR + 6, hy + 3.5);
        }
        ctx.restore();
      }

      _drawTimeAxis(ctx, w, botY, true);
    }

    /* --- 2) VOLUME 副图 --- */
    {
      const { ctx, w, h } = vPrep;
      const topY = 10;
      const botY = h - 12;
      let maxV = 1e-6;
      for (let i = startIdx; i < endIdx; i++) {
        const vv = Math.max(0, Number(candles[i].v) || 0);
        if (vv > maxV) maxV = vv;
      }
      ctx.font = '10px var(--font-code)';
      ctx.fillStyle = pal.text;
      ctx.strokeStyle = pal.grid;
      for (let g = 0; g <= 2; g++) {
        const yy = topY + ((botY - topY) * g) / 2;
        ctx.beginPath();
        ctx.moveTo(padL, yy);
        ctx.lineTo(w - padR, yy);
        ctx.stroke();
        const lv = maxV * (1 - g / 2);
        const lvTxt = lv >= 1e6 ? (lv / 1e6).toFixed(1) + 'M' : (lv >= 1e3 ? (lv / 1e3).toFixed(1) + 'K' : lv.toFixed(1));
        ctx.fillText(lvTxt, w - padR + 6, yy + 3);
      }
      for (let i = startIdx; i < endIdx; i++) {
        const c = candles[i];
        const vv = Math.max(0, Number(c.v) || 0);
        const bh = (vv / maxV) * (botY - topY);
        const x = xOf(i);
        ctx.fillStyle = c.c >= c.o ? pal.upSoft : pal.downSoft;
        ctx.fillRect(x - barW / 2, botY - bh, barW, Math.max(1, bh));
      }
      if (_TT.hoverX >= padL && _TT.hoverX <= padL + plotW) {
        const hx = xOf(activeIdx);
        ctx.save();
        ctx.strokeStyle = pal.cross;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(hx, topY);
        ctx.lineTo(hx, botY);
        ctx.stroke();
        ctx.restore();
      }
    }

    /* --- 3) INDICATORS (MACD / RSI) 副图 --- */
    {
      const { ctx, w, h } = iPrep;
      const topY = 12;
      const botY = h - 24;
      ctx.font = '10px var(--font-code)';
      ctx.fillStyle = pal.text;
      ctx.strokeStyle = pal.grid;

      if (_TT.subIndicator === 'rsi') {
        const yOf = (v) => topY + ((100 - v) / 100) * (botY - topY);
        [70, 50, 30].forEach((lv) => {
          const yy = yOf(lv);
          ctx.beginPath();
          ctx.moveTo(padL, yy);
          ctx.lineTo(w - padR, yy);
          ctx.stroke();
          ctx.fillText(String(lv), w - padR + 6, yy + 3);
        });
        _drawLine(ctx, rsi, startIdx, endIdx, xOf, yOf, pal.vwap, 1.5);
      } else {
        let maxAbs = 1e-6;
        for (let i = startIdx; i < endIdx; i++) {
          const vals = [macd.dif[i], macd.dea[i], macd.hist[i]];
          vals.forEach((v) => {
            if (v != null && Math.abs(v) > maxAbs) maxAbs = Math.abs(v);
          });
        }
        const yOf = (v) => topY + ((maxAbs - v) / (2 * maxAbs)) * (botY - topY);
        const yZero = yOf(0);
        ctx.beginPath();
        ctx.moveTo(padL, yZero);
        ctx.lineTo(w - padR, yZero);
        ctx.stroke();
        ctx.fillText('0.0', w - padR + 6, yZero + 3);

        for (let i = startIdx; i < endIdx; i++) {
          const hv = Number(macd.hist[i] || 0);
          const x = xOf(i);
          const yv = yOf(hv);
          ctx.fillStyle = hv >= 0 ? pal.upSoft : pal.downSoft;
          ctx.fillRect(x - barW / 2, Math.min(yZero, yv), barW, Math.max(1, Math.abs(yv - yZero)));
        }
        _drawLine(ctx, macd.dif, startIdx, endIdx, xOf, yOf, pal.ema50, 1.35);
        _drawLine(ctx, macd.dea, startIdx, endIdx, xOf, yOf, pal.sma20, 1.35);
      }
      if (_TT.hoverX >= padL && _TT.hoverX <= padL + plotW) {
        const hx = xOf(activeIdx);
        ctx.save();
        ctx.strokeStyle = pal.cross;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(hx, topY);
        ctx.lineTo(hx, botY);
        ctx.stroke();
        ctx.restore();
      }
      _drawTimeAxis(ctx, w, botY, true);
    }
  }

  function _bindChartInteractions() {
    const cv = document.getElementById('ttPriceCanvas');
    if (!cv || cv.dataset.ttBound === '1') return;
    cv.dataset.ttBound = '1';

    cv.addEventListener('wheel', (e) => {
      if (!_TT.candles.length) return;
      e.preventDefault();
      const next = Math.max(28, Math.min(260, Math.round(_TT.visibleCount * (e.deltaY > 0 ? 1.15 : 0.86))));
      if (next !== _TT.visibleCount) {
        _TT.visibleCount = next;
        _renderAllCharts();
      }
    }, { passive: false });

    cv.addEventListener('mousedown', (e) => {
      if (e.button !== 0 || !_TT.candles.length) return;
      _TT.dragging = true;
      _TT.dragStartX = e.clientX;
      _TT.dragStartOffset = _TT.rightOffset;
    });

    window.addEventListener('mousemove', (e) => {
      if (!_TT.dragging) return;
      const dx = e.clientX - _TT.dragStartX;
      const step = Math.max(2, (cv.clientWidth - 80) / Math.max(10, _TT.visibleCount));
      _TT.rightOffset = Math.max(0, _TT.dragStartOffset + Math.round(dx / step));
      _renderAllCharts();
    });

    window.addEventListener('mouseup', () => {
      _TT.dragging = false;
    });

    const bindHover = (el, paneName) => {
      if (!el) return;
      el.addEventListener('mousemove', (e) => {
        if (_TT.dragging || !_TT.candles.length) return;
        const rect = el.getBoundingClientRect();
        _TT.hoverX = e.clientX - rect.left;
        _TT.hoverY = e.clientY - rect.top;
        _TT.hoverPane = paneName;
        _renderAllCharts();
      });
      el.addEventListener('mouseleave', () => {
        _TT.hoverX = -1;
        _TT.hoverY = -1;
        _TT.hoverPane = '';
        _renderAllCharts();
      });
    };
    bindHover(cv, 'price');
    bindHover(document.getElementById('ttVolCanvas'), 'vol');
    bindHover(document.getElementById('ttIndCanvas'), 'ind');

    cv.addEventListener('dblclick', () => {
      _TT.rightOffset = 0;
      _TT.visibleCount = 110;
      _renderAllCharts();
    });
  }

  /* ==================== 实时推送（Binance 毫秒 WS + 美股/兜底高频增量同步） ==================== */

  function _scheduleWsRender(redrawCharts) {
    if (_TT.wsRafPending) return;
    _TT.wsRafPending = true;
    window.requestAnimationFrame(() => {
      _TT.wsRafPending = false;
      if (!_TT.active) return;
      _renderStatusHeader();
      _renderOrderBookAndTrades();
      if (redrawCharts) _renderAllCharts();
    });
  }

  function _disconnectCryptoWs() {
    if (_TT.wsReconnectTimer) {
      window.clearTimeout(_TT.wsReconnectTimer);
      _TT.wsReconnectTimer = null;
    }
    _TT.wsConnected = false;
    _TT.wsKey = '';
    if (_TT.ws) {
      try {
        _TT.ws.onopen = null;
        _TT.ws.onmessage = null;
        _TT.ws.onerror = null;
        _TT.ws.onclose = null;
        _TT.ws.close();
      } catch (_) {}
      _TT.ws = null;
    }
  }

  function _connectCryptoWs() {
    if (!_TT.active || _TT.market !== 'crypto' || !_accountRoute() || !_TT.book?.healthy || typeof WebSocket === 'undefined') {
      _disconnectCryptoWs();
      return;
    }
    const symLow = String(_TT.symbol || 'BTCUSDT').toLowerCase();
    const iv = String(_TT.interval || '1m').toLowerCase();
    const wantKey = `${symLow}:${iv}`;
    if (_TT.ws && _TT.wsKey === wantKey && (_TT.ws.readyState === WebSocket.OPEN || _TT.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    _disconnectCryptoWs();
    _TT.wsKey = wantKey;

    const url = `wss://data-stream.binance.vision/stream?streams=${symLow}@depth10@100ms/${symLow}@aggTrade/${symLow}@kline_${iv}`;
    let ws;
    try {
      ws = new WebSocket(url);
    } catch (_) {
      return;
    }
    _TT.ws = ws;

    ws.onopen = () => {
      if (_TT.ws !== ws) return;
      _TT.wsConnected = true;
      _TT.wsBackoff = 1500;
      _renderStatusHeader();
    };

    ws.onmessage = (evt) => {
      if (_TT.ws !== ws || !_TT.active || _TT.market !== 'crypto') return;
      let msg;
      try {
        msg = JSON.parse(evt.data);
      } catch (_) {
        return;
      }
      const stream = String(msg.stream || '');
      const d = msg.data;
      if (!d || !stream.startsWith(symLow + '@')) return;

      if (stream.includes('@depth')) {
        const asksRaw = Array.isArray(d.asks) ? d.asks.slice(0, 6) : [];
        const bidsRaw = Array.isArray(d.bids) ? d.bids.slice(0, 6) : [];
        if (!asksRaw.length || !bidsRaw.length) return;
        let cumA = 0;
        const asksParsed = asksRaw.map(([p, q]) => {
          const px = Number(p), qty = Number(q);
          cumA += px * qty;
          return { price: px, amount: qty, total: Number(cumA.toFixed(2)) };
        });
        let cumB = 0;
        const bidsParsed = bidsRaw.map(([p, q]) => {
          const px = Number(p), qty = Number(q);
          cumB += px * qty;
          return { price: px, amount: qty, total: Number(cumB.toFixed(2)) };
        });
        const bestAsk = asksParsed[0].price;
        const bestBid = bidsParsed[0].price;
        const mid = (bestAsk + bestBid) / 2;
        const prevMid = Number(_TT.lastMidPrice || 0);
        if (prevMid > 0 && mid !== prevMid) {
          _TT.priceFlashDir = mid > prevMid ? 'up' : 'down';
        }
        _TT.lastMidPrice = mid;
        const spreadBps = mid > 0 ? Number((((bestAsk - bestBid) / mid) * 10000).toFixed(2)) : 0;
        const pDec = mid >= 1000 ? 2 : (mid >= 1 ? 3 : 5);
        const qDec = mid >= 1000 ? 5 : (mid >= 1 ? 4 : 2);
        const curBk = _TT.book || { recent_trades: [] };
        _TT.book = Object.assign({}, curBk, {
          symbol: _TT.symbol,
          display_symbol: _displayPair(),
          market: 'crypto',
          feed_source: 'binance_ws_live',
          depth_mode: 'l2_book',
          tape_mode: 'tick_live',
          market_session: 'open_24_7',
          healthy: true,
          bid: bestBid,
          ask: bestAsk,
          mid_price: Number(mid.toFixed(pDec)),
          last_price: curBk.last_price || Number(mid.toFixed(pDec)),
          spread_bps: spreadBps,
          price_decimals: pDec,
          qty_decimals: qDec,
          asks: asksParsed.toReversed(),
          bids: bidsParsed,
          quote_time_ms: _monotonicQuoteTimeMs(Date.now()),
        });
        if (_TT.orderType === 'MARKET') {
          const pxInp = document.getElementById('ttPriceInput');
          if (pxInp) pxInp.value = Number(_TT.side === 'BUY' ? bestAsk : bestBid).toFixed(pDec);
        }
        _scheduleWsRender(false);
        return;
      }

      if (stream.includes('@aggTrade')) {
        const px = Number(d.p || 0);
        const qty = Number(d.q || 0);
        const tsMs = Number(d.T || Date.now());
        if (!(px > 0)) return;
        const side = d.m ? 'sell' : 'buy';
        const prevLast = _TT.book ? Number(_TT.book.last_price || 0) : 0;
        if (prevLast > 0 && px !== prevLast) {
          _TT.priceFlashDir = px > prevLast ? 'up' : 'down';
        }
        if (!_TT.book) {
          _TT.book = { recent_trades: [], depth_mode: 'l2_book', tape_mode: 'tick_live', healthy: true };
        }
        const list = Array.isArray(_TT.book.recent_trades) ? _TT.book.recent_trades.slice(0, 15) : [];
        list.unshift({
          price: px,
          amount: qty,
          side,
          time: _fmtClockHms(tsMs),
          ts_ms: tsMs,
        });
        _TT.book.recent_trades = list.slice(0, 16);
        _TT.book.last_price = px;
        // 统一与 @depth20 共用本机接收单调时钟，避免币安撮合服务器时间 d.T 与本机时钟存在偏差时秒数来回跳变
        _TT.book.quote_time_ms = _monotonicQuoteTimeMs(Date.now());
        if (_TT.candles.length) {
          const last = _TT.candles[_TT.candles.length - 1];
          last.c = px;
          if (px > last.h) last.h = px;
          if (px < last.l) last.l = px;
        }
        _scheduleWsRender(true);
        return;
      }

      if (stream.includes('@kline_')) {
        const k = d.k;
        if (!k) return;
        const bar = {
          t: Math.floor(Number(k.t) / 1000),
          o: Number(k.o),
          h: Number(k.h),
          l: Number(k.l),
          c: Number(k.c),
          v: Number(k.v),
        };
        if (_mergeTailCandles([bar])) {
          _scheduleWsRender(true);
        }
      }
    };

    const scheduleReconnect = () => {
      if (_TT.ws !== ws) return;
      _TT.wsConnected = false;
      _TT.ws = null;
      _renderStatusHeader();
      if (!_TT.active || _TT.market !== 'crypto') return;
      const wait = Math.min(8000, _TT.wsBackoff);
      _TT.wsBackoff = Math.min(8000, Math.round(_TT.wsBackoff * 1.6));
      _TT.wsReconnectTimer = setTimeout(() => {
        if (_TT.active && _TT.market === 'crypto') _connectCryptoWs();
      }, wait);
    };
    ws.onerror = scheduleReconnect;
    ws.onclose = scheduleReconnect;
  }

  /* ==================== 数据加载与轮询 ==================== */

  async function _loadSnapshot() {
    const seq = ++_TT.reqSeq;
    const reqMarket = _TT.market;
    const reqSymbol = _TT.symbol;
    const isFirstChart = !_TT.candles || _TT.candles.length === 0;
    const isFirstBook = !_TT.book;
    if (typeof pqSetLoading === 'function') {
      if (isFirstChart) {
        pqSetLoading('ttChartCol', true, _L(`正在加载 ${reqSymbol} 实时 K 线与技术指标…`, `Loading ${reqSymbol} live K-lines & indicators…`));
      }
      if (isFirstBook) {
        pqSetLoading('ttBookCol', true, _L('正在同步实时买卖盘口与逐笔成交…', 'Syncing live order book & trades…'));
      }
    }
    try {
      const qs = new URLSearchParams({
        ..._selection(),
        market: reqMarket,
        symbol: reqSymbol,
        interval: _TT.interval,
        mode: _TT.mode,
        limit: '240',
      });
      const r = await fetch(`/api/terminal/snapshot?${qs.toString()}`, { cache: 'no-store' });
      const data = await r.json();
      if (seq !== _TT.reqSeq) return; // 丢弃过时竞态响应
      if (!_sameSource(data) || data.mode !== _TT.mode || data.interval !== _TT.interval || !_validBook(data)) {
        _clearRoute();
        _setFeedback(false, data?.error || _L('所选渠道暂无匹配行情', 'No matching feed'));
        return;
      }
      _TT.snapshot = data;
      _TT.book = data.book;
      _TT.lastQuoteTimeMs = 0;
      if (_TT.book && _TT.book.quote_time_ms) {
        _TT.book.quote_time_ms = _monotonicQuoteTimeMs(_TT.book.quote_time_ms);
      }
      _TT.lastMidPrice = _TT.book ? Number(_TT.book.mid_price || 0) : 0;
      _TT.account = _accountRoute() && data.book.realtime !== false && _TT.mode === 'paper' && data.account_source === 'paper' ? data.account : null;
      _TT.liveSafety = _accountRoute() ? data.live_safety : null;
      const bars = data.klines;
      _TT.candles = _sameSource(bars) && bars.ok && bars.interval === _TT.interval &&
        bars.feed_source === _TT.venue + (_TT.market === 'crypto' ? '_' + _TT.product + '_klines' : '_broker_live') &&
        Array.isArray(bars.candles) ? bars.candles : [];
      if (reqMarket === 'tradfi') {
        _applyLiveQuoteToCandles(reqMarket);
      }

      _syncSymbolSelect(data.symbols);
      if (!_TT.priceTouched && _TT.book && _TT.book.mid_price > 0) {
        const pxInp = document.getElementById('ttPriceInput');
        if (pxInp) pxInp.value = Number(_TT.book.mid_price).toFixed(_TT.book.price_decimals || 2);
      }

      _syncControlsDom();
      _renderStatusHeader();
      _renderOrderBookAndTrades();
      _renderAccountSummary();
      _renderBottomPanel();
      if (typeof pqSetLoading === 'function') {
        pqSetLoading('ttChartCol', false);
        pqSetLoading('ttBookCol', false);
      }
      if (!_TT.active) return;
      _renderAllCharts();
      _scheduleChartRender();

      if (reqMarket === 'crypto') {
        _connectCryptoWs();
      } else {
        _disconnectCryptoWs();
      }
    } catch (err) {
      if (seq === _TT.reqSeq) {
        _clearRoute();
        _setFeedback(false, _L('网络异常：', 'Network error: ') + String(err && err.message ? err.message : err));
      }
    } finally {
      if (seq === _TT.reqSeq && typeof pqSetLoading === 'function') {
        pqSetLoading('ttChartCol', false);
        pqSetLoading('ttBookCol', false);
      }
    }
  }

  async function _pollBookAndTrades() {
    if (!_TT.active || document.hidden) return;
    const seq = _TT.reqSeq;
    if (_TT.pollSeq === seq) return;
    _TT.pollSeq = seq;
    const reqMarket = _TT.market;
    const reqSymbol = _TT.symbol;
    const wsActive = reqMarket === 'crypto' && _TT.wsConnected;
    try {
      const qs = new URLSearchParams({
        ..._selection(),
        market: reqMarket,
        symbol: reqSymbol,
        interval: wsActive ? '' : _TT.interval,
        mode: _TT.mode,
        force: wsActive ? '0' : '1',
      });
      const r = await fetch(`/api/terminal/book-trades?${qs.toString()}`, { cache: 'no-store' });
      const data = await r.json();
      if (seq !== _TT.reqSeq) return;
      if (!_validBook(data)) return _clearRoute();
      _TT.account = _accountRoute() && data.book.realtime !== false && _TT.mode === 'paper' && data.account_source === 'paper' ? data.account : null;
      _TT.liveSafety = _accountRoute() ? data.live_safety : null;

      if (!wsActive) {
        const nextBook = data.book;
        if (nextBook) {
          const nextMid = Number(nextBook.mid_price || 0);
          if (_TT.lastMidPrice > 0 && nextMid > 0 && nextMid !== _TT.lastMidPrice) {
            _TT.priceFlashDir = nextMid > _TT.lastMidPrice ? 'up' : 'down';
          }
          _TT.lastMidPrice = nextMid;
          if (nextBook.quote_time_ms) {
            nextBook.quote_time_ms = _monotonicQuoteTimeMs(nextBook.quote_time_ms);
          }
          _TT.book = nextBook;
        }
        const merged = _mergeTailCandles(data.tail_candles);
        const ticked = _TT.product !== 'perpetual' && _applyLiveQuoteToCandles(reqMarket);
        if (_TT.orderType === 'MARKET' && _TT.book) {
          const pxInp = document.getElementById('ttPriceInput');
          if (pxInp) {
            const px = _TT.side === 'BUY' ? _TT.book.ask : _TT.book.bid;
            pxInp.value = Number(px || _TT.book.mid_price || 0).toFixed(_TT.book.price_decimals || 2);
          }
        }
        _renderStatusHeader();
        _renderOrderBookAndTrades();
        if (merged || ticked) _renderAllCharts();
      }
      _syncControlsDom();
      _renderAccountSummary();
      _renderBottomPanel();
    } catch (_) {
      if (seq === _TT.reqSeq) _clearRoute();
    } finally {
      if (_TT.pollSeq === seq) _TT.pollSeq = 0;
    }
  }

  function _startPolling() {
    if (_TT.pollTimer) window.clearInterval(_TT.pollTimer);
    if (_TT.clockTimer) window.clearInterval(_TT.clockTimer);
    _TT.pollTimer = window.setInterval(_pollBookAndTrades, 1500);
    _TT.clockTimer = window.setInterval(() => {
      if (!_TT.active || document.hidden || !_TT.candles.length) return;
      _renderStatusHeader();
      _renderAllCharts();
    }, 1000);
  }

  function _stopPolling() {
    if (_TT.pollTimer) {
      window.clearInterval(_TT.pollTimer);
      _TT.pollTimer = null;
    }
    if (_TT.clockTimer) {
      window.clearInterval(_TT.clockTimer);
      _TT.clockTimer = null;
    }
    _disconnectCryptoWs();
  }

  /* ==================== 全局导出交互函数（通过静态链接器检查） ==================== */

  window.initTradingTerminal = function initTradingTerminal(opts) {
    _TT.active = true;
    const prevMarket = _TT.market;
    const prevVenue = _TT.venue, prevProduct = _TT.product;
    if (opts && opts.market) {
      const m = opts.market === 'tradfi' ? 'tradfi' : 'crypto';
      const marketChanged = !_TT.initialized || (opts.forceMarket && m !== prevMarket);
      if (marketChanged) {
        _TT.market = m;
        _TT.symbol = m === 'tradfi' ? 'NVDA' : 'BTCUSDT';
        const amtInp = document.getElementById('ttAmountInput');
        if (amtInp) amtInp.value = m === 'tradfi' ? '5' : '0.02';
      }
    }
    const activeVenue = typeof _activeVenueId !== 'undefined' && _activeVenueId;
    const fallback = _TT.market === 'tradfi' ? 'schwab' : 'binance';
    const venue = String(opts?.venue || opts?.broker || activeVenue || (prevMarket === _TT.market ? prevVenue : fallback)).trim().toLowerCase();
    _TT.venue = venue === 'futu' ? 'moomoo' : venue;
    const changed = prevVenue !== _TT.venue || prevMarket !== _TT.market;
    const product = _TT.market === 'tradfi' ? 'equity' : (_TT.venue === 'binance' ? 'spot' : 'perpetual');
    _TT.product = String(opts?.product_type ?? (changed ? product : prevProduct)).trim().toLowerCase();
    if (changed || prevProduct !== _TT.product || !_TT.initialized) _clearRoute();
    if (!_TT.initialized) {
      _TT.initialized = true;
      _bindChartInteractions();
      window.addEventListener('resize', () => {
        if (_TT.active) _scheduleChartRender();
      });
      if (typeof ResizeObserver !== 'undefined') {
        const chartHost = document.getElementById('ttPriceCanvas')?.parentElement || document.getElementById('ttChartCol');
        if (chartHost) {
          _TT.resizeObserver = new ResizeObserver((entries) => {
            if (!_TT.active) return;
            for (const entry of entries) {
              const cw = Math.floor((entry.contentRect && entry.contentRect.width) || 0);
              if (cw >= 60 && cw !== _TT.lastChartHostW) {
                _TT.lastChartHostW = cw;
                _scheduleChartRender();
              }
            }
          });
          _TT.resizeObserver.observe(chartHost);
        }
      }
      if (typeof MutationObserver !== 'undefined') {
        const obs = new MutationObserver(() => {
          if (_TT.active) _scheduleChartRender();
        });
        obs.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'data-ui-style'] });
      }
      if (window.pqChartEngine && typeof window.pqChartEngine.onChange === 'function') {
        window.pqChartEngine.onChange(() => {
          if (_TT.active && _TT.candles.length) _scheduleChartRender();
        });
      }
    }
    _syncSymbolSelect();
    _syncControlsDom();
    _renderStatusHeader();
    if (_TT.candles.length) {
      _scheduleChartRender();
    } else {
      _clearAllCanvases();
    }
    _loadSnapshot();
    _startPolling();
  };

  window.pauseTradingTerminal = function pauseTradingTerminal() {
    _TT.active = false;
    if (_TT.chartRafId) {
      window.cancelAnimationFrame(_TT.chartRafId);
      _TT.chartRafId = 0;
    }
    _stopPolling();
    _clearRoute();
  };

  window.refreshTradingTerminalI18n = function refreshTradingTerminalI18n() {
    if (!_TT.initialized) return;
    _syncControlsDom();
    _renderStatusHeader();
    _renderOrderBookAndTrades();
    _renderAccountSummary();
    _renderBottomPanel();
  };

  window.ttRefreshSnapshot = function ttRefreshSnapshot() {
    _loadSnapshot();
  };

  window.ttSetMarket = function ttSetMarket(mkt) {
    const clean = mkt === 'tradfi' ? 'tradfi' : 'crypto';
    if (clean === _TT.market) return;
    window.initTradingTerminal({ market: clean, forceMarket: true, venue: _TT.venue });
  };

  window.ttSetMode = function ttSetMode(mode) {
    _TT.mode = mode === 'live' ? 'live' : 'paper';
    _clearRoute();
    _loadSnapshot();
  };

  window.ttSetInterval = function ttSetInterval(iv) {
    _TT.interval = iv || '1m';
    _clearRoute();
    _loadSnapshot();
  };

  window.ttToggleInd = function ttToggleInd(name) {
    if (!Object.prototype.hasOwnProperty.call(_TT.indicators, name)) return;
    _TT.indicators[name] = !_TT.indicators[name];
    _syncControlsDom();
    _renderStatusHeader();
    _renderAllCharts();
  };

  window.ttSetSubInd = function ttSetSubInd(sub) {
    _TT.subIndicator = sub === 'rsi' ? 'rsi' : 'macd';
    _syncControlsDom();
    _renderAllCharts();
  };

  window.ttSetSide = function ttSetSide(side) {
    _TT.side = side === 'SELL' ? 'SELL' : 'BUY';
    _syncControlsDom();
    _renderAccountSummary();
  };

  window.ttSetOrderType = function ttSetOrderType(tp) {
    _TT.orderType = tp === 'MARKET' ? 'MARKET' : 'LIMIT';
    _syncControlsDom();
    _renderAccountSummary();
  };

  window.ttSetSizeMode = function ttSetSizeMode(sm) {
    _TT.sizeMode = sm === 'usd' ? 'usd' : 'asset';
    _syncControlsDom();
    _renderAccountSummary();
  };

  window.ttOnPriceInput = function ttOnPriceInput() {
    _TT.priceTouched = true;
    _renderAccountSummary();
  };

  window.ttOnAmountInput = function ttOnAmountInput() {
    _renderAccountSummary();
  };

  window.ttPickBookPrice = function ttPickBookPrice(pxStr) {
    const pxInp = document.getElementById('ttPriceInput');
    if (!pxInp) return;
    if (_TT.orderType === 'MARKET') {
      _TT.orderType = 'LIMIT';
    }
    pxInp.value = pxStr;
    _TT.priceTouched = true;
    _syncControlsDom();
    _renderAccountSummary();
    pxInp.classList.remove('tt-flash');
    void pxInp.offsetWidth;
    pxInp.classList.add('tt-flash');
  };

  window.ttSetPctSize = function ttSetPctSize(pct) {
    const acct = _TT.account;
    const bk = _TT.book;
    const amtInp = document.getElementById('ttAmountInput');
    if (!acct || !bk || !amtInp) return;
    const frac = Math.max(0.01, Math.min(1, Number(pct) / 100));
    const px = _TT.orderType === 'MARKET'
      ? Number((_TT.side === 'BUY' ? bk.ask : bk.bid) || bk.mid_price || 0)
      : (Number((document.getElementById('ttPriceInput') || {}).value) || Number(bk.mid_price || 0));
    const qDec = bk.qty_decimals != null ? bk.qty_decimals : 4;

    if (_TT.side === 'BUY') {
      const spendUsd = Number(acct.cash_available || 0) * frac * 0.998;
      if (_TT.sizeMode === 'usd') {
        amtInp.value = spendUsd.toFixed(2);
      } else {
        amtInp.value = px > 0 ? (spendUsd / px).toFixed(qDec) : '0';
      }
    } else {
      const sellQty = Number(acct.position_available || 0) * frac;
      if (_TT.sizeMode === 'usd') {
        amtInp.value = (sellQty * px).toFixed(2);
      } else {
        amtInp.value = sellQty.toFixed(qDec);
      }
    }
    _renderAccountSummary();
  };

  window.ttSetBottomTab = function ttSetBottomTab(tab) {
    _TT.bottomTab = ['orders', 'positions', 'fills'].includes(tab) ? tab : 'orders';
    _syncControlsDom();
    _renderBottomPanel();
  };

  window.ttCloseLiveConfirm = function ttCloseLiveConfirm() {
    const modal = document.getElementById('ttLiveConfirmModal');
    if (modal) modal.style.display = 'none';
    _TT.pendingLivePayload = null;
  };

  function _matchesLiveOrder(p) {
    return _canTrade() && _TT.mode === 'live' && _sameSource(p) && p.side === _TT.side &&
      p.order_type === _TT.orderType && p.size_mode === _TT.sizeMode &&
      p.amount === Number(document.getElementById('ttAmountInput')?.value) &&
      (p.order_type !== 'LIMIT' || p.limit_price === Number(document.getElementById('ttPriceInput')?.value));
  }

  window.ttConfirmLiveSubmit = async function ttConfirmLiveSubmit() {
    const payload = _TT.pendingLivePayload;
    if (!payload) return;
    if (!_matchesLiveOrder(payload)) {
      window.ttCloseLiveConfirm();
      _setFeedback(false, _L('委托内容已变化，请重新确认', 'Order changed. Please confirm again.'));
      return;
    }
    const symInp = document.getElementById('ttLiveConfirmSymInput');
    const chk = document.getElementById('ttLiveConfirmCheck');
    const entered = symInp ? symInp.value.trim().toUpperCase() : '';
    if (!chk || !chk.checked) {
      _setFeedback(false, _L('请勾选实盘风险确认框', 'Please check the live-risk acknowledgement box'));
      return;
    }
    if (entered !== payload.symbol) {
      _setFeedback(false, _L(`请输入准确标的 ${payload.symbol} 以确认实盘委托`, `Enter exact symbol ${payload.symbol} to confirm live order`));
      return;
    }
    payload.live_confirmed = true;
    payload.confirm_symbol = entered;
    window.ttCloseLiveConfirm();
    await _executeOrderPayload(payload);
  };

  async function _executeOrderPayload(payload) {
    if (_TT.submitting) return;
    const seq = _TT.routeSeq;
    _TT.submitting = true;
    const btn = document.getElementById('ttSubmitOrderBtn');
    if (btn) btn.disabled = true;
    try {
      // 回执丢失时，同一份确认重用编号。报价变化不能把重试变成新委托。
      let intent;
      if (payload.mode === 'live') {
        try {
          const {market, symbol, side, order_type, size_mode, amount, limit_price} = payload;
          const fields = JSON.stringify([market, symbol, side, order_type, size_mode, amount, limit_price]);
          const digest = await window.crypto.subtle.digest('SHA-256', new TextEncoder().encode(fields));
          intent = 'pq-order-' + Array.from(new Uint8Array(digest), x => x.toString(16).padStart(2, '0')).join('');
          const reserve = () => {
            if (seq !== _TT.routeSeq || !_matchesLiveOrder(payload)) return null;
            const id = localStorage.getItem(intent) || window.crypto.randomUUID();
            localStorage.setItem(intent, id);
            return id;
          };
          const id = window.navigator?.locks ? await window.navigator.locks.request(intent, reserve) : reserve();
          if (seq !== _TT.routeSeq) return;
          if (!id || !_matchesLiveOrder(payload)) {
            _setFeedback(false, _L('委托或授权已变化，已停止下单', 'Order or authorization changed'));
            return;
          }
          payload = { ...payload, client_intent_id: id };
        } catch {
          _setFeedback(false, _L('无法安全保存委托编号，已停止下单', 'Cannot save order reference'));
          return;
        }
      }
      // 等待委托编号锁时，用户可能已切换账户或产品，甚至又切回原渠道。
      if (seq !== _TT.routeSeq) return;
      const out = await _ttPost('/api/terminal/order', payload);
      if (seq !== _TT.routeSeq) return;
      const d = out && out.data ? out.data : {};
      const r = d.result || {};
      const orderId = id => typeof id === 'string' && id.trim();
      const matched = [d, r].every(row => typeof row === 'object' &&
        ['venue', 'market', 'product_type', 'mode', 'symbol', 'side', 'order_type', 'client_intent_id']
          .every(k => !(k in row) || row[k] === payload[k]));
      const validBook = !d.book || _validBook({...d.book, ...d});
      if (intent && matched && out.status === 409 && d.code === 'ORDER_RECONCILED' && orderId(d.order_id) &&
          localStorage.getItem(intent) === payload.client_intent_id) localStorage.removeItem(intent);
      if (!out.ok || d.ok !== true || !matched || !validBook || (intent && (!orderId(r.order_id) ||
          !(r.status === 'SUBMITTED' || (r.status === 'FILLED' && r.symbol === payload.symbol && r.side === payload.side))))) {
        const errMsg = d.error || _L('未确认委托，请先核对订单', 'Order unconfirmed');
        _setFeedback(false, errMsg);
        if (typeof pushNotification === 'function') {
          pushNotification({
            category: 'risk',
            level: 'warn',
            title: _L(`下单被拒 · ${payload.symbol}`, `Order Rejected · ${payload.symbol}`),
            body: `${payload.side} ${payload.symbol} · ${errMsg}`,
            source: _TT.mode === 'live' ? 'LIVE' : 'TERMINAL',
          });
        }
        return;
      }
      if (_TT.mode === 'paper' && payload.mode === 'paper' && payload.market === _TT.market && d.account) _TT.account = d.account;
      if (d.book) _TT.book = d.book;
      if (intent && localStorage.getItem(intent) === payload.client_intent_id) localStorage.removeItem(intent);
      const filled = d.result?.status === 'FILLED';
      const stTxt = filled
        ? _L('订单已成交', 'Order filled')
        : _L('委托已提交，成交待确认', 'Order submitted, fill unconfirmed');
      _setFeedback(true, `${payload.side} ${payload.symbol} · ${stTxt}`);
      if (typeof pushNotification === 'function') {
        const pxVal = Number(r.fill_price ?? r.price ?? r.limit_price ?? payload.limit_price ?? 0);
        const qtyVal = Number(r.filled_qty ?? r.quantity ?? payload.quantity ?? 0);
        const pxStr = pxVal > 0 ? ` @ $${pxVal.toFixed(pxVal >= 1 ? 2 : 4)}` : '';
        const qtyStr = qtyVal > 0 ? ` ${qtyVal.toFixed(4).replace(/\.?0+$/, '')}` : '';
        pushNotification({
          id: `tt-ord-${r.order_id || Date.now()}`,
          category: 'trade',
          level: filled ? 'ok' : 'info',
          title: filled
            ? _L(`独立下单台成交 · ${payload.symbol}`, `Terminal Order Filled · ${payload.symbol}`)
            : _L(`独立下单台委托 · ${payload.symbol}`, `Terminal Order Placed · ${payload.symbol}`),
          body: `${payload.side} ${payload.symbol}${qtyStr}${pxStr} · ${stTxt}`,
          source: _TT.mode === 'live' ? 'LIVE' : 'TERMINAL',
        });
      }
      _renderOrderBookAndTrades();
      _renderAccountSummary();
      _renderBottomPanel();
      _renderAllCharts();
    } finally {
      _TT.submitting = false;
      if (btn) btn.disabled = !_canTrade();
    }
  }

  window.ttSubmitOrder = async function ttSubmitOrder() {
    if (!_canTrade()) return;
    const amt = Number((document.getElementById('ttAmountInput') || {}).value);
    const lpx = Number((document.getElementById('ttPriceInput') || {}).value);
    if (!Number.isFinite(amt) || amt <= 0) {
      _setFeedback(false, _L('请输入大于 0 的委托数量或金额', 'Enter an order quantity or notional > 0'));
      return;
    }
    if (_TT.orderType === 'LIMIT' && (!Number.isFinite(lpx) || lpx <= 0)) {
      _setFeedback(false, _L('请输入有效的限价委托价格', 'Enter a valid limit price'));
      return;
    }
    const payload = {
      ..._selection(),
      market: _TT.market,
      symbol: _TT.symbol,
      side: _TT.side,
      order_type: _TT.orderType,
      size_mode: _TT.sizeMode,
      amount: amt,
      limit_price: _TT.orderType === 'LIMIT' ? lpx : null,
      mode: _TT.mode,
    };

    if (_TT.mode === 'live') {
      _TT.pendingLivePayload = payload;
      const modal = document.getElementById('ttLiveConfirmModal');
      const desc = document.getElementById('ttLiveConfirmDesc');
      const symInp = document.getElementById('ttLiveConfirmSymInput');
      const chk = document.getElementById('ttLiveConfirmCheck');
      if (desc) {
        const unit = _TT.sizeMode === 'usd' ? _quoteCur() : _baseAsset();
        const limit = payload.order_type === 'LIMIT' ? _L(`，限价 ${lpx} ${_quoteCur()}`, `, limit ${lpx} ${_quoteCur()}`) : '';
        desc.textContent = _L(
          `即将向实盘通道发送 ${payload.side} ${payload.symbol}（${payload.order_type}${limit}，数量/金额 ${amt} ${unit}）。此操作涉及真实资金。`,
          `About to route LIVE order: ${payload.side} ${payload.symbol} (${payload.order_type}${limit}, size ${amt} ${unit}). Real capital is at risk.`
        );
      }
      if (symInp) symInp.value = '';
      if (chk) chk.checked = false;
      if (modal) modal.style.display = 'flex';
      return;
    }

    await _executeOrderPayload(payload);
  };

  window.ttCancelOrder = async function ttCancelOrder(orderId) {
    if (!_canTrade()) return;
    const seq = _TT.routeSeq;
    const out = await _ttPost('/api/terminal/cancel', {
      ..._selection(),
      market: _TT.market,
      symbol: _TT.symbol,
      order_id: orderId,
      mode: _TT.mode,
    });
    if (seq !== _TT.routeSeq) return;
    const d = out && out.data ? out.data : {};
    if (!out.ok || !d.ok) {
      _setFeedback(false, d.error || _L('撤单失败', 'Cancel failed'));
      return;
    }
    if (_TT.mode === 'paper' && d.account) _TT.account = d.account;
    _setFeedback(true, _L(`已撤销挂单 ${orderId}`, `Cancelled order ${orderId}`));
    if (typeof pushNotification === 'function') {
      pushNotification({
        id: `tt-cxl-${orderId}-${Date.now()}`,
        category: 'trade',
        level: 'info',
        title: _L(`挂单已撤销 · ${_TT.symbol}`, `Order Cancelled · ${_TT.symbol}`),
        body: _L(`已撤销委托 ${orderId}`, `Cancelled order ${orderId}`),
        source: _TT.mode === 'live' ? 'LIVE' : 'TERMINAL',
      });
    }
    _renderAccountSummary();
    _renderBottomPanel();
    _renderAllCharts();
  };

  window.ttFlattenSymbol = async function ttFlattenSymbol(sym) {
    if (!_canTrade()) return;
    const seq = _TT.routeSeq;
    const target = sym || _TT.symbol;
    const out = await _ttPost('/api/terminal/flatten', {
      ..._selection(),
      market: _TT.market,
      symbol: target,
      mode: _TT.mode,
    });
    if (seq !== _TT.routeSeq) return;
    const d = out && out.data ? out.data : {};
    if (!out.ok || !d.ok) {
      _setFeedback(false, d.error || _L('平仓失败', 'Flatten failed'));
      return;
    }
    if (_TT.mode === 'paper' && d.account) _TT.account = d.account;
    _setFeedback(true, _L(`已市价平仓 ${target}`, `Flattened ${target} at market`));
    if (typeof pushNotification === 'function') {
      pushNotification({
        id: `tt-flat-${target}-${Date.now()}`,
        category: 'trade',
        level: 'ok',
        title: _L(`一键平仓完成 · ${target}`, `Position Flattened · ${target}`),
        body: _L(`已按市价平仓 ${target}`, `Flattened ${target} at market`),
        source: _TT.mode === 'live' ? 'LIVE' : 'TERMINAL',
      });
    }
    _renderAccountSummary();
    _renderBottomPanel();
    _renderAllCharts();
  };

  window.ttResetPaperAccount = async function ttResetPaperAccount() {
    if (_TT.mode !== 'paper' || !_canTrade()) return;
    const seq = _TT.routeSeq;
    const out = await _ttPost('/api/terminal/reset-paper', {
      ..._selection(),
      market: _TT.market,
      symbol: _TT.symbol,
    });
    if (seq !== _TT.routeSeq) return;
    const d = out && out.data ? out.data : {};
    if (!out.ok || !d.ok) {
      _setFeedback(false, d.error || _L('重置模拟盘失败', 'Paper reset failed'));
      return;
    }
    if (_TT.mode === 'paper' && d.account) _TT.account = d.account;
    _setFeedback(true, _L('独立模拟盘已重置为 $10,000 初始虚拟本金', 'Independent paper account reset to $10,000 virtual cash'));
    _renderAccountSummary();
    _renderBottomPanel();
    _renderAllCharts();
  };
})();
