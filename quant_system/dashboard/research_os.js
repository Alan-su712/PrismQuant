/* PrismQuant Research OS — Full-Stack Quantitative Research Workbench
 * Pipeline: Overview -> Features & Extended Volume Profile -> Factor Lab (Result Compass / Rolling IC / Quantiles / Corr Matrix / Saved Runs)
 *           -> HMM 4-State Regime -> Stage A Fast Backtest vs Stage B High-Fidelity Microstructure Simulation
 * Zero native <select>: 100% self-authored .pq-select controls.
 */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);

  const ROS_REGIME_COLORS = {
    trend_up: { stroke: '#10b981', fillLight: 'rgba(16,185,129,0.14)', fillDark: 'rgba(16,185,129,0.17)', labelCn: '上升趋势', labelEn: 'Trend Up' },
    trend_down: { stroke: '#ef4444', fillLight: 'rgba(239,68,68,0.13)', fillDark: 'rgba(244,63,94,0.16)', labelCn: '下跌趋势', labelEn: 'Trend Down' },
    range: { stroke: '#64748b', fillLight: 'rgba(100,116,139,0.10)', fillDark: 'rgba(148,163,184,0.11)', labelCn: '窄幅震荡', labelEn: 'Range' },
    high_vol: { stroke: '#f59e0b', fillLight: 'rgba(245,158,11,0.16)', fillDark: 'rgba(245,158,11,0.19)', labelCn: '高波剧震', labelEn: 'High Vol' },
  };

  const _ROS_STEPS = ['cross_sectional', 'features', 'factor', 'simulation', 'regime', 'cta'];

  function _isCryptoMkt(m) { return m === 'crypto' || m === 'crypto_broad'; }
  function _isTradfiMkt(m) { return m === 'tradfi' || m === 'tradfi_50'; }

  const _ROS = {
    initialized: false,
    userSelectedMarket: false,
    lastInitDomain: '',
    step: 'cross_sectional', // cross_sectional | features | factor | simulation | regime | cta
    market: 'crypto',
    symbol: 'BTCUSDT',
    interval: '1h',
    limit: 6000,
    formula: 'clip(ts_ret(close, 12) / (rv_14 + 0.0005), -4.0, 4.0)',
    forwardHorizon: 8,
    rollingWindow: 48,
    csFactorId: 'csmom_vol_adj',
    csHorizon: 8,
    overview: null,
    warehouse: null,
    csData: null,
    ctaData: null,
    crossMarketData: null,
    parityAuditData: null,
    llmAuditData: null,
    dispatcherStatus: null,
    dispatcherPollTimer: null,
    dispatcherSelectedStage: null,
    shadowStatus: null,
    featuresData: null,
    footprintData: null,
    factorData: null,
    factorTreeData: null,
    corrData: null,
    regimeData: null,
    simData: null,
    simStartDate: '',
    simEndDate: '',
    simAvailRange: null,
    simPresetDays: 'all',
    simLastRttMs: 0,
    simFeeUserEdited: false,
    simFeeMarketBucket: '',
    simFeeListenersBound: false,
    hypothesesData: null,
    hypothesesAuditData: null,
    _altDriftReqId: 0,
    _routeAReqId: 0,
    _routeBReqId: 0,
    savedRuns: [],
    activeSavedRunId: null,
    savedRunBusy: {},
    loading: {},
    vpChannels: {
      buy_notional: true,
      sell_notional: true,
      buy_count: false,
      sell_count: false,
      duration: true,
      total_notional: false,
    },
    vpHoverIdx: -1,
    vpLastData: null,
    corrSelected: [
      'ts_zscore(s_log1p(trade_count), 20)',
      '-ts_zscore(np_entropy, 20)',
      'ts_zscore(ts_ema(orderflow_imbalance, 6), 20)',
      'ts_zscore(oi_change_z, 20)',
      '-ts_zscore(vwap_dist, 24) * (1.0 - kaufman_er)',
    ],
  };

  function _isLight() {
    return document.documentElement.getAttribute('data-theme') === 'light';
  }

  function _isEn() {
    return typeof isNonZhLang === 'function' ? isNonZhLang() : (typeof _curLang !== 'undefined' && _curLang !== 'zh-CN' && _curLang !== 'zh-TW');
  }

  function _L(cn, en) {
    if (typeof loc === 'function') return loc(cn, en);
    return _isEn() ? en : cn;
  }

  const _CS_FACTOR_EN = {
    csmom_vol_adj: 'Vol-Adj Cross-Sectional Momentum (CSMOM)',
    tsmom_multi: 'Multi-Horizon Time-Series Momentum (TSMOM)',
    orderflow_momentum: 'Real Orderflow Momentum (OFI-Mom)',
    oi_funding_momentum: 'Open Interest + Funding Momentum (OI-FR)',
    residual_momentum: 'Market-Neutral Residual Momentum (Resid-Mom)',
    micro_entropy_pulse: 'Trade-Count Pulse × Entropy Compression (Micro-Pulse)',
    funding_carry_slow: 'Slow Funding Carry & Crowding Reversal (Slow-Carry)',
    oi_price_divergence_slow: 'Slow OI De-Leveraging & Price Divergence (Slow-OI-Div)',
  };

  function _csFactorLabel(id, cnFallback) {
    let en = _CS_FACTOR_EN[id];
    if (!en && cnFallback) {
      const cn = String(cnFallback);
      if (cn.includes('CSMOM') || cn.includes('截面动量')) en = _CS_FACTOR_EN.csmom_vol_adj;
      else if (cn.includes('TSMOM') || cn.includes('时序动量')) en = _CS_FACTOR_EN.tsmom_multi;
      else if (cn.includes('订单流') || cn.includes('OFI')) en = _CS_FACTOR_EN.orderflow_momentum;
      else if (cn.includes('Slow-Carry') || cn.includes('慢周期资金费')) en = _CS_FACTOR_EN.funding_carry_slow;
      else if (cn.includes('Slow-OI-Div') || cn.includes('杠杆背离')) en = _CS_FACTOR_EN.oi_price_divergence_slow;
      else if (cn.includes('持仓量') || cn.includes('资金费')) en = _CS_FACTOR_EN.oi_funding_momentum;
      else if (cn.includes('残差')) en = _CS_FACTOR_EN.residual_momentum;
      else if (cn.includes('熵') || cn.includes('脉冲')) en = _CS_FACTOR_EN.micro_entropy_pulse;
    }
    return _L(cnFallback || id, en || cnFallback || id);
  }

  const _RECIPE_EN_BY_ID = {
    balanced: 'Balanced Multi-Factor',
    momentum_lead: 'CS × TSMOM Momentum Lead',
    orderflow_micro: 'Micro Orderflow Lead',
    defensive_wide: 'Wide Defensive Diversification',
    low_friction_mtf_v1: 'Low-Friction Band × MTF Filter',
    low_friction_band8: 'Deep Turnover Buffer × Momentum',
    low_friction_mtf_1h_v2: 'Low-Friction 1h MTF CTA',
    low_friction_mtf_1h_v3_derivs: 'Low-Friction 1h/4h/1d Derivs CTA v3',
    recency_elite_v1: 'Recency Gate × Elite Orthogonal CTA',
    recency_defensive_v2: 'Recency Gate × Defensive Low-Turnover CTA',
  };

  const _RECIPE_EN_BY_CN = {
    '均衡全维配方': 'Balanced Multi-Factor',
    '截面×时序动量主导': 'CS × TSMOM Momentum Lead',
    '微观订单流主导': 'Micro Orderflow Lead',
    '宽池分散防御型': 'Wide Defensive Diversification',
    '低换手死区×多周期滤波': 'Low-Friction Band × MTF Filter',
    '深度换手缓冲×动量共振': 'Deep Turnover Buffer × Momentum',
    '时空近期度门控×精英正交 CTA': 'Recency Gate × Elite Orthogonal CTA',
    '时空近期度防御×极低换手 CTA': 'Recency Gate × Defensive Low-Turnover CTA',
  };

  function _recipeLabel(id, cn, en) {
    const resolvedEn = en || _RECIPE_EN_BY_ID[id] || _RECIPE_EN_BY_CN[String(cn || '').trim()] || id || cn || '--';
    return _L(cn || id || '--', resolvedEn);
  }

  function _auditTextLocalized(cnText, enExplicit) {
    const raw = String(cnText || '');
    if (!_isEn()) return raw;
    if (enExplicit && String(enExplicit).trim()) return String(enExplicit).trim();
    if (!raw) return '';
    // Translate deterministic backend Chinese reviewer headlines and hypotheses for legacy persisted runs
    let m;
    if ((m = raw.match(/样本外盲测表现稳健（OOS\s*夏普\s*([+-]?\d+(?:\.\d+)?)）/)) !== null) {
      return `Robust out-of-sample performance (OOS Sharpe ${m[1]}); cleared for paper forward validation`;
    }
    if ((m = raw.match(/存在温和统计边缘（OOS\s*夏普\s*([+-]?\d+(?:\.\d+)?)）/)) !== null) {
      return `Modest statistical edge (OOS Sharpe ${m[1]}); further turnover and friction reduction advised`;
    }
    if ((m = raw.match(/20%\s*样本外盲测未过关（OOS\s*夏普\s*([+-]?\d+(?:\.\d+)?)）/)) !== null) {
      return `Failed 20% out-of-sample gate (OOS Sharpe ${m[1]}); live deployment blocked`;
    }
    if (raw.includes('数据级别或样本深度不足')) {
      return 'Insufficient data richness or sample depth; not eligible for live execution';
    }
    if (raw.includes('拉长调仓周期') && raw.includes('换手缓冲区')) {
      return 'Extend rebalance interval (e.g. 4 → 8–12 bars) and add a no-trade buffer (exit_z < entry_z * 0.3) to cut 40%+ fee and slippage drag.';
    }
    if (raw.includes('纯截面多空') && raw.includes('TSMOM')) {
      return 'Benchmark pure cross-sectional L/S against top-20% CS + positive TSMOM filter, staying flat in choppy range regimes to avoid whipsaws.';
    }
    if (raw.includes('DuckDB') && raw.includes('正交因子')) {
      return 'Sync at least 3,000–5,000 L3 bars with real orderflow, OI, and funding rates in DuckDB before orthogonalizing factors (keep |r| < 0.70).';
    }
    return raw;
  }

  function _regimeLabel(regimeKey, cnFallback, enFallback) {
    const meta = ROS_REGIME_COLORS[regimeKey];
    const cn = cnFallback || (meta && meta.labelCn) || regimeKey || '--';
    const en = enFallback || (meta && meta.labelEn) || regimeKey || '--';
    return _L(cn, en);
  }

  function _costLabel(c) {
    if (!c) return '';
    if (c.label_en) return _L(c.label_cn || c.label_en, c.label_en);
    const cn = String(c.label_cn || c.id || '');
    if (cn.includes('手续费') || cn.includes('佣金')) return _L(cn, 'Tiered Commission Drag');
    if (cn.includes('滑点') || cn.includes('冲击')) return _L(cn, 'Slippage & Market Impact');
    if (cn.includes('资金费') || cn.includes('融资') || cn.includes('利息')) return _L(cn, 'Funding / Borrow Financing');
    if (cn.includes('延迟') || cn.includes('滞后')) return _L(cn, 'Execution Latency Drag');
    if (cn.includes('换手') || cn.includes('冲击')) return _L(cn, 'Turnover & Impact Drag');
    return cn;
  }

  function _tierLabel(tr, idx) {
    if (!tr) return '';
    if (tr.label_en) return _L(tr.label_cn || tr.label_en, tr.label_en);
    const cn = String(tr.label_cn || '');
    if (idx === 0 || cn.includes('裸信号') || cn.includes('Tier 1')) return _L(cn, 'Tier 1 · Raw Signal');
    if (idx === 1 || cn.includes('风控桥') || cn.includes('风险桥') || cn.includes('Tier 2')) return _L(cn, 'Tier 2 · + Math Risk Bridge (LW + QP + HMM)');
    if (idx === 2 || cn.includes('实盘仿真') || cn.includes('Tier 3')) return _L(cn, 'Tier 3 · + Hi-Fi Live Simulation');
    return cn;
  }

  function _benchRowLabel(r) {
    if (!r) return '';
    if (r.label_en) return _L(r.label_cn || r.label_en, r.label_en);
    const cn = String(r.label_cn || '');
    if (cn.includes('非 BTC') || cn.includes('非BTC')) return _L(cn, 'Non-BTC Multi-Asset Pool');
    if (cn.includes('非 SPY') || cn.includes('非SPY')) return _L(cn, 'Non-SPY Multi-Stock Pool');
    if (cn.includes('BTCUSDT') || cn.includes('单标的')) return _L(cn, cn.includes('SPY') ? 'SPY Single Benchmark' : 'BTCUSDT Single Asset');
    if (cn.includes('截面') && cn.includes('CTA')) return _L(cn, 'CS + CTA Combined Universe');
    if (cn.includes('全池')) return _L(cn, 'Full Universe Multi-Asset');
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

  const _SAFE_COLOR_RE = /^(?:#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})|rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}(?:\s*,\s*(?:0|1|0?\.\d+))?\s*\)|var\(--[a-zA-Z0-9_-]+\))$/;

  function _safeColor(color, fallback) {
    const raw = String(color == null ? '' : color).trim();
    return _SAFE_COLOR_RE.test(raw) ? raw : (fallback || '#94a3b8');
  }

  function _fmtNum(v, d) {
    if (v === null || v === undefined || v === '') return '--';
    const n = Number(v);
    if (!Number.isFinite(n)) return '--';
    return n.toFixed(d == null ? 2 : d);
  }

  function _fmtNotional(v) {
    const n = Number(v) || 0;
    const abs = Math.abs(n);
    const sgn = n < 0 ? '-' : '';
    if (abs >= 1e9) return sgn + '$' + (abs / 1e9).toFixed(2) + 'B';
    if (abs >= 1e6) return sgn + '$' + (abs / 1e6).toFixed(2) + 'M';
    if (abs >= 1e3) return sgn + '$' + (abs / 1e3).toFixed(1) + 'K';
    return sgn + '$' + abs.toFixed(0);
  }

  function _rosToast(level, title, body) {
    const lvlMap = { success: 'ok', ok: 'ok', error: 'err', err: 'err', warn: 'warn', warning: 'warn', info: 'info' };
    const lvl = lvlMap[level] || 'info';
    if (typeof pushNotification === 'function') {
      pushNotification({
        category: 'system',
        level: lvl,
        title: String(title || ''),
        body: String(body || ''),
        source: 'research_os',
      });
    } else if (typeof showToast === 'function') {
      showToast(level, title, body);
    }
  }

  async function _rosPost(path, payload, timeoutMs) {
    if (typeof postJsonApi === 'function') {
      const out = await postJsonApi(path, payload, timeoutMs);
      if (out && out.res && !out.res.ok) {
        if (
          out.res.status === 401
          || (out.data && (out.data.code === 'ADMIN_AUTH_REQUIRED' || out.data.code === 'CSRF_INVALID'))
        ) {
          if (typeof window.pqRefreshAdminAuthStatus === 'function') {
            window.pqRefreshAdminAuthStatus(false).catch(() => {});
          }
        }
        if (out.data && typeof out.data === 'object' && out.data.ok === false) return out.data;
        throw new Error((out.data && out.data.error) || ('HTTP ' + out.res.status));
      }
      if (out && out.data && typeof out.data === 'object') return out.data;
      return { ok: false, error: 'Empty API payload' };
    }
    const headers = { 'Content-Type': 'application/json' };
    if (typeof CSRF !== 'undefined' && CSRF) {
      headers['X-PrismQuant-Token'] = CSRF;
      headers['X-AIQ-Token'] = CSRF;
    }
    const resp = await fetch(path, {
      method: 'POST',
      headers,
      body: JSON.stringify(payload || {}),
    });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    return await resp.json();
  }

  function _setupCanvas(canvas, minH) {
    if (!canvas) return null;
    const parent = canvas.parentElement;
    const isPdp = canvas.classList.contains('ros-pdp-canvas');
    const pw = parent ? Math.floor(parent.clientWidth - (isPdp ? 14 : 2)) : 0;
    const w = Math.max(140, pw > 60 ? pw : Math.floor(canvas.clientWidth || 620));
    const ph = parent && !isPdp ? Math.floor(parent.clientHeight || 0) : 0;
    // Respect explicit wrapper height when present so bottom axis labels never overflow clipped containers
    const h = ph > 60 ? ph : (minH || 240);
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    canvas.style.width = w + 'px';
    canvas.style.height = h + 'px';
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w, h };
  }

  function _setStatusBanner(dataMeta, errText) {
    const box = $('rosDataBadge');
    const richBadge = $('rosRichnessBadge');
    const nakedWarn = $('rosNakedKWarning');
    if (box) {
      if (errText) {
        box.className = 'ros-meta-text is-err';
        box.textContent = errText;
      } else if (dataMeta) {
        const isBench = !!dataMeta.is_synthetic_fallback;
        box.className = 'ros-meta-text ' + (isBench ? 'is-warn' : 'is-live');
        const labelSym = dataMeta.symbol || (dataMeta.universe_size ? `${dataMeta.universe_size}${_L('标的', ' assets')}` : _ROS.symbol);
        const rawSrc = String(dataMeta.source || 'Live').replace(/^duckdb:/, '');
        box.textContent = isBench
          ? _L('离线基准 ', 'Benchmark ') + `${labelSym} ${dataMeta.interval || _ROS.interval}`
          : `${rawSrc} · ${labelSym} ${dataMeta.interval || _ROS.interval}`;
        box.title = dataMeta.note || '';
      }
    }
    const rich = dataMeta && dataMeta.richness;
    if (richBadge && rich) {
      const shortLvl = rich.level === 'L3_FULL_MICROSTRUCTURE'
        ? (_isTradfiMkt(_ROS.market) ? _L('L3 美股富微结构', 'L3 US Microstructure') : _L('L3 完整订单流+衍生品', 'L3 Full Orderflow+Derivs'))
        : (rich.level === 'L2_REAL_ORDERFLOW' ? _L('L2 真实订单流', 'L2 Real Orderflow') : _L('L1 裸 K', 'L1 OHLCV'));
      richBadge.innerHTML = `<i class="ros-chip-dot"></i><span>${_esc(shortLvl)} · ${rich.bar_count || 0}${_L('根', 'b')}/${rich.span_days || 0}${_L('天', 'd')}</span>`;
      richBadge.title = _L(rich.label_cn || rich.level, shortLvl);
      const tierEl = $('rosSideTierVal');
      if (tierEl) tierEl.textContent = shortLvl;
    }
    if (nakedWarn) {
      if (rich && rich.warning_cn) {
        const isTradfi = _isTradfiMkt(_ROS.market);
        const btnTxt = isTradfi
          ? _L('一键同步美股高频 BVC + VIX/美债富数据仓', 'Sync US BVC + VIX/Rates Rich Warehouse')
          : _L('一键同步 3,000 根非裸K富数据仓', 'Sync 3,000-Bar Rich Orderflow Warehouse');
        const warnMsg = _L(
          rich.warning_cn,
          rich.warning_en || 'Sparse OHLCV detected — sync the local DuckDB rich orderflow warehouse for full L2/L3 depth.'
        );
        const warnIcon = '<span class="ros-flat-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M1 21h22L12 2 1 21zm12-3h-2v-2h2v2zm0-4h-2v-4h2v4z"/></svg></span>';
        nakedWarn.style.display = 'flex';
        nakedWarn.innerHTML =
          `<span style="display:inline-flex;align-items:center;">${warnIcon}${_esc(warnMsg)}</span>` +
          `<button id="btnRosNakedSync" type="button" class="btn btn-sm btn-primary" data-ros-action="sync-warehouse">${btnTxt}</button>`;
      } else {
        nakedWarn.style.display = 'none';
      }
    }
  }

  function renderRosWarehouseBadge(wh) {
    const el = $('rosWarehousePill');
    if (!el) return;
    if (!wh || !wh.total_rows) {
      el.className = 'ros-meta-text is-warn';
      el.textContent = _L('DuckDB 未同步', 'DuckDB Not Synced');
      return;
    }
    el.className = 'ros-meta-text is-live';
    const kRows = wh.total_rows >= 1000 ? (wh.total_rows / 1000).toFixed(1) + 'K' : String(wh.total_rows);
    el.textContent = _L(
      `DuckDB ${wh.symbol_count}标的 · ${kRows}根 (${wh.db_size_mb}MB)`,
      `DuckDB ${wh.symbol_count} sym · ${kRows} bars (${wh.db_size_mb}MB)`
    );
    el.title = _L(
      `本地 DuckDB 数据仓：${wh.symbol_count} 个标的，共 ${(wh.total_rows || 0).toLocaleString()} 根历史 K 线`,
      `Local DuckDB warehouse: ${wh.symbol_count} symbols, ${(wh.total_rows || 0).toLocaleString()} historical bars`
    );
    const sideRows = $('rosSideRowsVal');
    if (sideRows) sideRows.textContent = `${(wh.total_rows || 0).toLocaleString()} (${wh.db_size_mb}MB)`;
  }

  function _getRosSymbolList() {
    const raw = (_ROS.overview && _ROS.overview.default_symbols && _ROS.overview.default_symbols[_ROS.market])
      || (_isCryptoMkt(_ROS.market)
        ? ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'BNBUSDT', 'XRPUSDT', 'DOGEUSDT', 'AVAXUSDT', 'LINKUSDT', 'SUIUSDT', 'ADAUSDT']
        : ['SPY', 'QQQ', 'NVDA', 'AAPL', 'MSFT', 'TSLA', 'AMZN', 'META', 'GOOGL', 'AMD', 'AVGO', 'GLD']);
    const list = [];
    const seen = new Set();
    const cur = String(_ROS.symbol || '').trim().toUpperCase();
    if (cur && !raw.includes(cur)) {
      seen.add(cur);
      list.push(cur);
    }
    raw.forEach((s) => {
      const u = String(s || '').trim().toUpperCase();
      if (u && !seen.has(u)) {
        seen.add(u);
        list.push(u);
      }
    });
    return list;
  }

  function _syncRosSymbolSelect(forceRebuild) {
    if (typeof pqSelectInit !== 'function') return;
    const list = _getRosSymbolList();
    const langTag = _isEn() ? 'en' : 'zh';
    const sig = `${_ROS.market}|${langTag}|${list.join(',')}`;
    if (forceRebuild || _ROS._symSelectSig !== sig) {
      _ROS._symSelectSig = sig;
      const nameMap = (typeof DEFAULT_SYMBOL_NAMES !== 'undefined' && DEFAULT_SYMBOL_NAMES) ? DEFAULT_SYMBOL_NAMES : {};
      const opts = list.map((s) => ({
        value: s,
        label: s,
        sub: (!_isEn() && nameMap[s]) ? nameMap[s] : '',
      }));
      pqSelectInit('pqRosSymbol', opts, _ROS.symbol, (val) => {
        if (val) rosSelectSymbol(val);
      });
    } else if (typeof pqSelectSetValue === 'function') {
      pqSelectSetValue('pqRosSymbol', _ROS.symbol, false);
    }
  }

  function _renderSymbolChips() {
    const wrap = $('rosQuickSymbols');
    if (!wrap) return;
    const list = _getRosSymbolList().slice(0, 12);
    wrap.innerHTML = list
      .map((s) => `<button type="button" class="ros-sym-chip${s === _ROS.symbol ? ' active' : ''}" data-ros-action="select-symbol" data-symbol="${_esc(s)}">${_esc(s)}</button>`)
      .join('');
  }

  function _getSimMarketFrictionDefaults(market) {
    if (_isTradfiMkt(market)) {
      return { bucket: 'tradfi', taker: 0.5, maker: 0.2, spread: 1.5, funding: 0 };
    }
    return { bucket: 'crypto', taker: 5.0, maker: 2.0, spread: 2.0, funding: 900 };
  }

  function _bindSimFrictionListeners() {
    if (_ROS.simFeeListenersBound) return;
    const ids = ['rosSimTakerBps', 'rosSimMakerBps', 'rosSimSpreadBps', 'rosSimFundingBps'];
    let boundAny = false;
    ids.forEach((id) => {
      const el = $(id);
      if (!el) return;
      boundAny = true;
      el.addEventListener('input', () => {
        _ROS.simFeeUserEdited = true;
      });
    });
    if (boundAny) _ROS.simFeeListenersBound = true;
  }

  function _syncSimFrictionInputs(market, forceSwitch) {
    _bindSimFrictionListeners();
    const preset = _getSimMarketFrictionDefaults(market || _ROS.market);
    const bucketChanged = _ROS.simFeeMarketBucket !== preset.bucket;
    if (!forceSwitch && _ROS.simFeeUserEdited) return;
    if (forceSwitch && bucketChanged) {
      _ROS.simFeeUserEdited = false;
    }
    if (!forceSwitch && !bucketChanged && _ROS.simFeeMarketBucket) return;

    const map = [
      ['rosSimTakerBps', String(preset.taker)],
      ['rosSimMakerBps', String(preset.maker)],
      ['rosSimSpreadBps', String(preset.spread)],
      ['rosSimFundingBps', String(preset.funding)],
    ];
    map.forEach(([id, val]) => {
      const el = $(id);
      if (el) el.value = val;
    });
    _ROS.simFeeMarketBucket = preset.bucket;
  }

  function _syncControls() {
    const symInp = $('rosSymbolInput');
    if (symInp && symInp.value !== _ROS.symbol) symInp.value = _ROS.symbol;
    const fInp = $('rosFormulaInput');
    if (fInp && !fInp.value.trim()) fInp.value = _ROS.formula;
    const simF = $('rosSimFormula');
    if (simF && !simF.value.trim()) simF.value = _ROS.formula;
    if (typeof pqSelectSetValue === 'function') {
      pqSelectSetValue('pqRosMarket', _ROS.market);
      pqSelectSetValue('pqRosInterval', _ROS.interval);
      pqSelectSetValue('pqRosLimit', String(_ROS.limit));
      pqSelectSetValue('pqRosHorizon', String(_ROS.forwardHorizon));
      pqSelectSetValue('pqRosRollWin', String(_ROS.rollingWindow));
      pqSelectSetValue('pqRosCsFactor', _ROS.csFactorId);
      pqSelectSetValue('pqRosCsHorizon', String(_ROS.csHorizon));
    }
    _syncRosSymbolSelect(false);
    _syncRosSideAndHero();
    _renderSymbolChips();
    document.querySelectorAll('#rosStepTabs .ros-step-btn').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.rosStep === _ROS.step);
    });
    _ROS_STEPS.forEach((s) => {
      const pane = $('rosPane-' + s);
      if (pane) pane.classList.toggle('active', s === _ROS.step);
    });
  }

  function _initPqSelects() {
    if (typeof pqSelectInit !== 'function') return;
    pqSelectInit('pqRosMarket', [
      { value: 'tradfi', label: _L('传统美股 12龙头快池', 'US Equities 12 Fast') },
      { value: 'tradfi_50', label: _L('传统美股 50股机构宽池 (L3)', 'US Equities 50 Broad') },
      { value: 'crypto', label: _L('加密货币 12币富订单流池', 'Crypto 12-Coin Rich') },
      { value: 'crypto_broad', label: _L('加密货币 36合约宽基池 (容量红利)', 'Crypto 36-Perp Broad (Capacity)') },
    ], _ROS.market, (val) => {
      _ROS.market = (val === 'tradfi' || val === 'tradfi_50' || val === 'crypto_broad') ? val : 'crypto';
      _ROS.userSelectedMarket = true;
      _ROS.symbol = _isCryptoMkt(_ROS.market) ? 'BTCUSDT' : 'SPY';
      _syncSimFrictionInputs(_ROS.market, true);
      _syncControls();
      rosRunActiveStep();
    });

    _syncRosSymbolSelect(true);

    pqSelectInit('pqRosInterval', [
      { value: '5m', label: '5m' },
      { value: '15m', label: '15m' },
      { value: '1h', label: _L('1h (中低频推荐)', '1h (Mid-Low Freq Rec)') },
      { value: '4h', label: '4h' },
      { value: '1d', label: '1D' },
    ], _ROS.interval, (val) => {
      _ROS.interval = val || '1h';
      rosRunActiveStep();
    });

    pqSelectInit('pqRosLimit', [
      { value: '500', label: _L('500 根 (快速预览)', '500 Bars (Quick)') },
      { value: '1500', label: _L('1,500 根 (短期观察)', '1,500 Bars (Short)') },
      { value: '3000', label: _L('3,000 根 (深度跨周)', '3,000 Bars (Deep)') },
      { value: '6000', label: _L('6,000 根 (全量推荐)', '6,000 Bars (Full Rec)') },
    ], String(_ROS.limit), (val) => {
      _ROS.limit = Number(val) || 6000;
      rosRunActiveStep();
    });

    pqSelectInit('pqRosCsFactor', [
      { value: 'csmom_vol_adj', label: _L('波动率调节截面动量 (CSMOM)', 'Vol-Adj Cross-Sectional Mom (CSMOM)') },
      { value: 'funding_carry_slow', label: _L('慢周期资金费率拥挤/套息 (Slow-Carry · 加密)', 'Slow Funding Carry/Crowding (Crypto)') },
      { value: 'oi_price_divergence_slow', label: _L('慢周期 OI 杠杆背离 (Slow-OI-Div · 加密)', 'Slow OI De-Leveraging Div (Crypto)') },
      { value: 'tsmom_multi', label: _L('多周期共振时序动量 (TSMOM)', 'Multi-Horizon Time-Series Mom (TSMOM)') },
      { value: 'orderflow_momentum', label: _L('真实订单流驱动动量 (OFI-Mom · 执行择时)', 'Real Orderflow Momentum (Exec Timing)') },
      { value: 'oi_funding_momentum', label: _L('持仓量+资金费率动量 (OI-FR · 加密)', 'OI + Funding Momentum (Crypto)') },
      { value: 'residual_momentum', label: _L('剔除大盘Beta残差动量', 'Residual Momentum (Beta-Neutral)') },
      { value: 'micro_entropy_pulse', label: _L('成交笔数脉冲×香农熵压缩 (执行择时)', 'Trade Pulse × Entropy (Exec Timing)') },
    ], _ROS.csFactorId, (val) => {
      _ROS.csFactorId = val || 'csmom_vol_adj';
      rosRunCrossSectional();
    });

    pqSelectInit('pqRosCsHorizon', [
      { value: '4', label: _L('调仓 4 期', 'Rebal 4 Bars') },
      { value: '8', label: _L('调仓 8 期 (推荐)', 'Rebal 8 Bars (Rec)') },
      { value: '16', label: _L('调仓 16 期', 'Rebal 16 Bars') },
      { value: '32', label: _L('调仓 32 期', 'Rebal 32 Bars') },
    ], String(_ROS.csHorizon), (val) => {
      _ROS.csHorizon = Number(val) || 8;
      rosRunCrossSectional();
    });

    pqSelectInit('pqRosHorizon', [
      { value: '1', label: _L('未来 1 期 (超短)', '1 Bar Ahead') },
      { value: '4', label: _L('未来 4 期 (标准)', '4 Bars Ahead') },
      { value: '8', label: _L('未来 8 期 (波段)', '8 Bars Ahead') },
      { value: '16', label: _L('未来 16 期', '16 Bars Ahead') },
    ], String(_ROS.forwardHorizon), (val) => {
      _ROS.forwardHorizon = Number(val) || 4;
    });

    pqSelectInit('pqRosRollWin', [
      { value: '24', label: _L('滚动 24 期', 'Roll 24') },
      { value: '40', label: _L('滚动 40 期', 'Roll 40') },
      { value: '48', label: _L('滚动 48 期', 'Roll 48') },
      { value: '60', label: _L('滚动 60 期', 'Roll 60') },
    ], String(_ROS.rollingWindow), (val) => {
      _ROS.rollingWindow = Number(val) || 48;
    });

    const keepSelectVal = (id, fallback) => {
      const cur = typeof pqSelectGetValue === 'function' ? pqSelectGetValue(id, '') : '';
      return cur !== '' && cur != null ? String(cur) : fallback;
    };

    pqSelectInit('pqRosCtaShort', [
      { value: '1', label: _L('多空双向 CTA (Long/Short)', 'Long & Short CTA') },
      { value: '0', label: _L('纯多头 CTA (Long Only)', 'Long Only CTA') },
    ], keepSelectVal('pqRosCtaShort', '1'));

    pqSelectInit('pqRosCtaMtf', [
      { value: '1', label: _L('开启 4× 慢周期滤波', 'MTF Filter ON') },
      { value: '0', label: _L('关闭滤波', 'MTF Filter OFF') },
    ], keepSelectVal('pqRosCtaMtf', '1'));

    pqSelectInit('pqRosSimDir', [
      { value: '1', label: _L('正向动量 (Z > Entry 做多)', 'Momentum (+1 Long)') },
      { value: '-1', label: _L('均值回归 (Z > Entry 做空)', 'Mean-Revert (-1 Fade)') },
    ], keepSelectVal('pqRosSimDir', '1'));

    pqSelectInit('pqRosSimShort', [
      { value: '1', label: _L('多空双向 (Long/Short)', 'Long & Short') },
      { value: '0', label: _L('仅做多 (Long Only)', 'Long Only') },
    ], keepSelectVal('pqRosSimShort', '1'));

    pqSelectInit('pqRosDispMarket', [
      { value: 'tradfi', label: _L('调度：美股 12龙头', 'Auto: US 12') },
      { value: 'tradfi_50', label: _L('调度：美股 50宽池', 'Auto: US 50 Broad') },
      { value: 'crypto', label: _L('调度：加密 12币池', 'Auto: Crypto 12') },
      { value: 'crypto_broad', label: _L('调度：加密 36宽池', 'Auto: Crypto 36 Broad') },
      { value: 'both', label: _L('调度：美股+加密', 'Auto: US + Crypto') },
    ], keepSelectVal('pqRosDispMarket', 'tradfi'), (val) => {
      rosUpdateAiDispatcherConfig({ market_mode: val || 'tradfi' });
    });

    pqSelectInit('pqRosDispCycle', [
      { value: '15', label: _L('每 15 分钟', 'Every 15m') },
      { value: '30', label: _L('每 30 分钟', 'Every 30m') },
      { value: '60', label: _L('每 60 分钟', 'Every 60m') },
      { value: '240', label: _L('每 4 小时', 'Every 4h') },
    ], keepSelectVal('pqRosDispCycle', '60'), (val) => {
      rosUpdateAiDispatcherConfig({ cycle_minutes: Number(val) || 60 });
    });
  }

  /* ==================== 渲染器 1：Overview & Preset Catalog (Android 16 Material You 分类因子卡) ==================== */
  const _ROS_CAT_META = {
    all: { cn: '全部因子', en: 'All', color: '#60a5fa' },
    recency: { cn: '时空近期度', en: 'Recency', color: '#34d399' },
    momentum: { cn: '动量趋势', en: 'Momentum', color: '#60a5fa' },
    orderflow: { cn: '订单流', en: 'Orderflow', color: '#a78bfa' },
    microstructure: { cn: '微结构', en: 'Microstructure', color: '#fbbf24' },
    mean_reversion: { cn: '均值回归', en: 'Mean Rev', color: '#fb7185' },
    hybrid: { cn: '复合信号', en: 'Hybrid', color: '#38bdf8' },
  };

  function _catMeta(cat) {
    const k = String(cat || 'hybrid').toLowerCase();
    return _ROS_CAT_META[k] || { cn: cat || '因子', en: cat || 'Factor', color: '#94a3b8' };
  }

  function _renderSimPresetGallery() {
    const factors = (_ROS.overview && Array.isArray(_ROS.overview.preset_factors)) ? _ROS.overview.preset_factors : [];
    const curCat = _ROS.simCatFilter || 'all';
    const simInp = $('rosSimFormula');
    const curFormula = simInp ? String(simInp.value || '').trim() : '';

    const catBar = $('rosSimCatFilter');
    if (catBar && factors.length) {
      const present = new Set(factors.map((p) => String(p.category || '').toLowerCase()));
      const cats = ['all', 'recency', 'momentum', 'orderflow', 'microstructure', 'mean_reversion', 'hybrid']
        .filter((c) => c === 'all' || present.has(c));
      catBar.innerHTML = cats
        .map((c) => {
          const m = _catMeta(c);
          const act = c === curCat ? ' is-active' : '';
          return `<button type="button" class="ros-sim-cat-pill${act}" data-ros-action="sim-cat-filter" data-cat="${_esc(c)}">${_esc(_L(m.cn, m.en))}</button>`;
        })
        .join('');
    }

    const simPresetWrap = $('rosSimPresetChips');
    if (simPresetWrap && factors.length) {
      const list = curCat === 'all' ? factors : factors.filter((p) => String(p.category || '').toLowerCase() === curCat);
      simPresetWrap.innerHTML = list
        .map((p) => {
          const cm = _catMeta(p.category);
          const isSel = curFormula && String(p.formula || '').trim() === curFormula;
          const desc = _L(p.desc_cn || p.formula, p.desc_en || p.formula);
          return (
            `<button type="button" class="ros-sim-preset-card${isSel ? ' is-selected' : ''}" title="${_esc(p.formula)}" data-ros-action="apply-preset" data-formula="${_esc(p.formula)}">` +
              `<div class="ros-sim-pc-top">` +
                `<span class="ros-sim-pc-cat"><i class="ros-sim-pc-dot" style="background:${_safeColor(cm.color)}"></i>${_esc(_L(cm.cn, cm.en))}</span>` +
                (isSel ? `<span class="ros-sim-pc-check">✓</span>` : '') +
              `</div>` +
              `<div class="ros-sim-pc-name">${_esc(_L(p.name_cn, p.name_en))}</div>` +
              `<div class="ros-sim-pc-desc">${_esc(desc)}</div>` +
            `</button>`
          );
        })
        .join('');
    }
  }

  window.rosSetSimCatFilter = function rosSetSimCatFilter(cat) {
    _ROS.simCatFilter = cat || 'all';
    _renderSimPresetGallery();
  };

  // 只在展开时取本机脱敏报告。切换组别或收起时使旧请求失效。
  const lab = $('rosLab');
  if (lab) {
    const body = $('rosLabStudies'), status = $('rosLabStatus');
    const buttons = lab.querySelectorAll('[data-lab]');
    const states = { observing: '观察中', rejected: '未通过', insufficient: '证据不足', isolated: '隔离验证', reference: '参考' };
    let group = 'us', revision = 0;
    function add(parent, tag, text) {
      const el = document.createElement(tag);
      if (text != null) el.textContent = text;
      parent.append(el);
      return el;
    }
    function renderCase(parent, item, expanded) {
      const panel = add(parent, 'details');
      panel.open = expanded;
      add(panel, 'summary', item.name);
      add(panel, 'p', item.period + ' · ' + item.note);
      const wrap = add(panel, 'div');
      wrap.className = 'ros-table-wrap';
      wrap.tabIndex = 0;
      const table = add(wrap, 'table');
      table.className = 'ros-table';
      table.setAttribute('aria-label', item.name);
      const head = add(add(table, 'thead'), 'tr');
      for (const label of ['指标', ...item.columns]) add(head, 'th', label).scope = 'col';
      const rows = add(table, 'tbody');
      for (const row of item.rows) {
        const tr = add(rows, 'tr');
        add(tr, 'th', row.label + '（' + row.unit + '）').scope = 'row';
        for (const v of row.values) {
          add(tr, 'td', v == null ? '—' : v.toLocaleString('zh-CN', {
            minimumFractionDigits: row.digits, maximumFractionDigits: row.digits
          }));
        }
      }
    }
    async function loadLab() {
      const request = ++revision;
      body.replaceChildren();
      status.textContent = '';
      if (!lab.open) return;
      for (const btn of buttons) btn.setAttribute('aria-pressed', String(btn.dataset.lab === group));
      status.textContent = '正在核对本机文件…';
      try {
        const res = await fetch('/api/research/lab?group=' + group, { cache: 'no-store' });
        const data = await res.json();
        if (revision !== request || !lab.open) return;
        if (!res.ok || !data.ok || data.report?.group !== group) throw new Error();
        const report = data.report;
        status.textContent = '只读 · ' + report.studies.length + ' 项 · ' + report.as_of_utc + ' · — 表示未知';
        report.studies.forEach((study, i) => {
          const section = add(body, 'details');
          section.open = i === 0;
          add(section, 'summary', study.name + ' · ' + states[study.status]);
          add(section, 'p', study.finding);
          add(section, 'p', study.limit);
          study.cases.forEach((item, j) => renderCase(section, item, j === 0));
          add(section, 'p', '依据 · ' + study.source);
        });
      } catch {
        if (request !== revision) return;
        body.replaceChildren();
        status.textContent = '未能读取研究报告。请在本机检查服务版本和文件，随后点“核对文件”。';
      }
    }
    lab.addEventListener('toggle', loadLab);
    $('rosLabReload').addEventListener('click', loadLab);
    for (const btn of buttons) btn.addEventListener('click', () => {
      group = btn.dataset.lab;
      loadLab();
    });
  }

  function renderRosOverview() {
    const presetHtml = (_ROS.overview && Array.isArray(_ROS.overview.preset_factors))
      ? _ROS.overview.preset_factors
        .map((p) => {
          const cm = _catMeta(p.category);
          return (
            `<button type="button" class="ros-preset-pill" title="${_esc(p.formula)}" data-ros-action="apply-preset" data-formula="${_esc(p.formula)}">` +
            `<span class="ros-preset-cat"><i class="ros-sim-pc-dot" style="background:${_safeColor(cm.color)}"></i>${_esc(_L(cm.cn, cm.en))}</span>` +
            `<span>${_esc(_L(p.name_cn, p.name_en))}</span>` +
            `</button>`
          );
        })
        .join('')
      : '';
    const presetWrap = $('rosPresetChips');
    if (presetWrap && presetHtml) presetWrap.innerHTML = presetHtml;
    _renderSimPresetGallery();
    _syncRosSymbolSelect(false);
    _renderSymbolChips();
    renderRosSavedRuns();
  }

  /* ==================== 渲染器 2：Features & Extended Volume Profile ==================== */
  function renderRosFeatures(data) {
    const vpMeta = $('rosVpSummary');
    const clustersEl = $('rosVpClusters');
    const contractEl = $('rosMethodContract');
    const impEl = $('rosTreeImpList');
    const pdpEl = $('rosTreePdpBox');
    if (!data || !data.ok) {
      if (impEl) impEl.innerHTML = `<div class="empty">${_esc((data && data.error) || _L('特征分析失败', 'Feature analysis failed'))}</div>`;
      return;
    }
    const vp = data.volume_profile || {};
    const tr = data.tree_research || {};

    if (vpMeta) {
      const deltaPos = (vp.net_delta_notional || 0) >= 0;
      vpMeta.innerHTML =
        `<div class="ros-mini-stat"><span>POC</span><b>$${_fmtNum(vp.poc_price, vp.poc_price > 100 ? 2 : 4)}</b></div>` +
        `<div class="ros-mini-stat"><span>VAH / VAL</span><b>$${_fmtNum(vp.vah_price, 1)} / $${_fmtNum(vp.val_price, 1)}</b></div>` +
        `<div class="ros-mini-stat"><span>${_L('主动买额', 'Buy Notional')}</span><b class="pos">${_fmtNotional(vp.total_buy_notional)}</b></div>` +
        `<div class="ros-mini-stat"><span>${_L('主动卖额', 'Sell Notional')}</span><b class="neg">${_fmtNotional(vp.total_sell_notional)}</b></div>` +
        `<div class="ros-mini-stat"><span>${_L('净 Delta', 'Net Delta')}</span><b class="${deltaPos ? 'pos' : 'neg'}">${deltaPos ? '+' : ''}${_fmtNotional(vp.net_delta_notional)}</b></div>` +
        `<div class="ros-mini-stat"><span>${_L('拆分口径', 'Split Mode')}</span><b>${_esc(vp.orderflow_mode === 'taker_exact' ? 'Taker Exact' : 'BVC/CLV')}</b></div>`;
    }

    if (clustersEl) {
      const cl = vp.round_level_clusters || [];
      if (cl.length) {
        const pocPx = Number(vp.poc_price || 0);
        const nearest = cl.reduce((best, cur) => {
          if (!best) return cur;
          return Math.abs(Number(cur.price || 0) - pocPx) < Math.abs(Number(best.price || 0) - pocPx) ? cur : best;
        }, null);
        const distPct = (pocPx > 0 && nearest) ? (((Number(nearest.price || 0) - pocPx) / pocPx) * 100) : 0;
        const maxZ = Math.max(...cl.map((x) => Number(x.z_spike || 0)));
        clustersEl.innerHTML =
          `<div class="ros-cluster-layout">` +
            `<div class="ros-cluster-main">` +
              `<div class="ros-cluster-title">${_L('整数关口成交尖峰 / 止损聚集区探测', 'Round-Level Liquidity / Stop-Cluster Spikes')}</div>` +
              `<div class="ros-cluster-tags">` +
                cl.map((c) => `<span class="ros-cluster-tag">$${_fmtNum(c.price, c.price > 100 ? 0 : 2)} · Z=${_fmtNum(c.z_spike, 1)} · ${c.duration_bars} bars</span>`).join('') +
              `</div>` +
            `</div>` +
            `<div class="ros-cluster-meta">` +
              `<div class="ros-cluster-kpi"><span>${_L('探测密集区', 'CLUSTERS')}</span><b>${cl.length} ${_L('处', 'zones')} · Max Z=${_fmtNum(maxZ, 1)}</b></div>` +
              `<div class="ros-cluster-kpi"><span>${_L('距 POC 最近关口', 'NEAREST TO POC')}</span><b>${nearest ? `$${_fmtNum(nearest.price, nearest.price > 100 ? 0 : 2)} (${distPct >= 0 ? '+' : ''}${_fmtNum(distPct, 2)}%)` : '--'}</b></div>` +
            `</div>` +
          `</div>`;
      } else {
        clustersEl.innerHTML = `<div class="ros-muted-line">${_esc(vp.orderflow_mode_note || '')}</div>`;
      }
    }

    _drawVolumeProfileCanvas(vp);

    if (contractEl && tr.contract) {
      const c = tr.contract;
      contractEl.innerHTML =
        `<div class="ros-contract-head">` +
        `<span class="ros-contract-title">${_L('防偷看未来数据契约 (Method Contract)', 'METHOD CONTRACT (NO LOOK-AHEAD)')}</span>` +
        `<span class="ros-contract-warn">${_L('纪律红线：研究结果 ≠ 买卖信号', c.disclaimer || 'Research insights ≠ direct trading signals')}</span>` +
        `</div>` +
        `<div class="ros-contract-chips">` +
        `<span class="ros-ok-chip">✓ ${_L('按时间滚动切分', 'TimeSeriesSplit')} (${c.n_splits} ${_L('折', 'folds')})</span>` +
        `<span class="ros-ok-chip">✓ ${_L('隔离带 Embargo', 'Embargo')} = ${c.embargo_bars} ${_L('根', 'bars')}</span>` +
        `<span class="ros-ok-chip">✓ ${_L('禁止打乱顺序', 'No Shuffle')}</span>` +
        `<span class="ros-ok-chip">✓ ${_L('禁止随机抽样', 'No Random Split')}</span>` +
        `<span class="ros-ok-chip">✓ ${_L('仅折内标准化', 'Fold-Only Std')}</span>` +
        `<span class="ros-ok-chip">${_L('样本外均 RankIC', 'OOS RankIC')}: ${_fmtNum(tr.mean_oos_rank_ic, 4)}</span>` +
        `</div>`;
    }

    if (impEl && Array.isArray(tr.importances)) {
      const maxAbs = Math.max(0.001, ...tr.importances.map((x) => Math.abs(x.perm_importance || 0)));
      impEl.innerHTML = tr.importances
        .map((item) => {
          const val = Number(item.perm_importance || 0);
          const pct = Math.min(100, Math.round((Math.abs(val) / maxAbs) * 100));
          const isPos = val >= 0;
          const uic = Number(item.univariate_rank_ic || 0);
          return (
            `<div class="ros-imp-row">` +
            `<div class="ros-imp-meta">` +
            `<span class="ros-imp-id">${_esc(item.id)}</span>` +
            `<span class="ros-imp-cn">${_esc(_L(item.name_cn, item.name_en))}</span>` +
            `<span class="ros-imp-group">${_esc(item.group)}</span>` +
            `</div>` +
            `<div class="ros-imp-bar-track"><div class="ros-imp-bar-fill ${isPos ? 'pos' : 'neg'}" style="width:${pct}%"></div></div>` +
            `<div class="ros-imp-nums">` +
            `<span class="${isPos ? 'pos' : 'neg'}">${val >= 0 ? '+' : ''}${val.toFixed(4)}</span>` +
            `<span class="ros-imp-sub">IC ${uic >= 0 ? '+' : ''}${uic.toFixed(3)} · ${item.positive_folds}/${item.total_folds}</span>` +
            `</div>` +
            `</div>`
          );
        })
        .join('');
    }

    if (pdpEl && Array.isArray(tr.pdp)) {
      pdpEl.innerHTML = tr.pdp
        .map((p, idx) => (
          `<div class="ros-pdp-card">` +
          `<div class="ros-pdp-title">${_esc(p.id)} · ${_esc(_L(p.name_cn, p.name_en))}</div>` +
          `<canvas id="rosPdpCanvas-${idx}" class="ros-pdp-canvas"></canvas>` +
          `</div>`
        ))
        .join('');
      tr.pdp.forEach((p, idx) => _drawPdpMiniCanvas('rosPdpCanvas-' + idx, p.points || []));
    }
  }

  function _syncRosSideAndHero() {
    const mktEl = $('rosSideMktVal');
    const symEl = $('rosSideSymVal');
    const freqEl = $('rosSideFreqVal');
    const mktMap = {
      crypto: _L('加密合约与现货 (12币)', 'Crypto 12-Coin Rich'),
      crypto_broad: _L('加密 36合约宽基池', 'Crypto 36-Perp Broad'),
      tradfi: _L('美股 12 龙头池', 'US Equities (12)'),
      tradfi_50: _L('美股 50 机构宽池', 'US Equities (50)'),
    };
    if (mktEl) mktEl.textContent = mktMap[_ROS.market] || _ROS.market;
    if (symEl) symEl.textContent = _ROS.symbol || '--';
    if (freqEl) freqEl.textContent = _L(`${_ROS.interval} · ${_ROS.limit} 根`, `${_ROS.interval} · ${_ROS.limit} bars`);
    const featEl = document.querySelector('#rosSideUniverse [data-i18n="ros_side_v_features"]');
    if (featEl) featEl.textContent = _L('17 维特征 · 8 截面因子', '17 Microstructure · 8 CS');

    const heroTitle = $('rosHeroTitle');
    const heroSub = $('rosHeroSub');
    const heroBtn = $('btnRosHeroRun');
    const copyMap = {
      cross_sectional: {
        t: _L('多标的横截面与动量研究', 'Cross-Sectional & Momentum Research'),
        s: _L('横跨全标的池同时排名检验，严格切分前 80% 研发区与后 20% 硬锁样本外盲测（OOS）。', 'Cross-sectional ranking across the full universe with strict 80% IS / 20% locked OOS split.'),
        b: _L('运行截面分析', 'Run CS Research'),
      },
      features: {
        t: _L('订单流筹码分布与逐笔足迹', 'Features & Order-Flow Volume Profile'),
        s: _L('多通道订单流筹码分布、真实逐笔 Footprint 足迹与防泄漏树模型特征重要性筛查。', 'Multi-channel order-flow Volume Profile, real tick Footprint, and leak-free tree feature screening.'),
        b: _L('计算筹码分布', 'Compute Volume Profile'),
      },
      factor: {
        t: _L('因子实验室与树模型评估', 'Factor Lab & Tree Model Research'),
        s: _L('单因子 AST 公式体检、综合评分罗盘、滚动 RankIC、相关性去重与防泄漏树模型评估。', 'Discover nonlinear feature/factor relationships with OOS tree models, Result Compass, rolling RankIC, and deduplication.'),
        b: _L('运行因子研究', 'Run Factor Research'),
      },
      simulation: {
        t: _L('两阶段快速回测与高保真仿真', 'Fast Backtest & Hi-Fi Microstructure Sim'),
        s: _L('Stage A 秒级向量化快筛对比 Stage B 实盘滑点/队列/资金费率仿真，透明量化 Reality Gap 收益鸿沟与 Walk-Forward 检验。', 'Compare Stage A vectorized fast screen against Stage B microstructure simulation with Reality Gap drag & Walk-Forward OOS checks.'),
        b: _L('运行快速回测', 'Run Fast Backtest'),
      },
      regime: {
        t: _L('市场体制自动识别 (HMM)', 'HMM 4-State Market Regime Research'),
        s: _L('隐马尔可夫 4 态聚类、状态转移概率矩阵与不同体制下的策略盈亏拆账。', 'Hidden Markov 4-state clustering, transition matrix, and regime-conditional PnL attribution.'),
        b: _L('运行体制识别', 'Run Regime Model'),
      },
      cta: {
        t: _L('纯数学 CTA 与数学风险桥', 'Pure Math CTA & Risk Bridge'),
        s: _L('Ledoit-Wolf 协方差收缩 + QP 换手惩罚 + HMM 条件风险预算，搭配 LLM 只读科研审稿官。', 'Ledoit-Wolf shrinkage + QP turnover penalty + HMM risk budgeting with read-only LLM auditing.'),
        b: _L('运行 CTA 盲测', 'Run CTA Pipeline'),
      },
    };
    const cp = copyMap[_ROS.step] || copyMap.cross_sectional;
    if (heroTitle) heroTitle.textContent = cp.t;
    if (heroSub) heroSub.textContent = cp.s;
    if (heroBtn) heroBtn.textContent = cp.b;
  }

  function _updateVpHoverReadout(vp, idx) {
    if (!vp || !Array.isArray(vp.bins) || !vp.bins.length) return;
    const bins = vp.bins;
    let target = bins[idx];
    if (!target) {
      target = bins.find((b) => b.is_poc) || bins[Math.floor(bins.length / 2)];
    }
    const pEl = $('rosVpHvPrice');
    const bEl = $('rosVpHvBuy');
    const sEl = $('rosVpHvSell');
    const dEl = $('rosVpHvDur');
    const dec = Number(target.price_mid) > 100 ? 2 : 4;
    if (pEl) pEl.textContent = Number(target.price_mid || 0).toLocaleString('en-US', { minimumFractionDigits: dec, maximumFractionDigits: dec });
    if (bEl) bEl.innerHTML = `<i class="ros-vp-dot" style="background:#10b981"></i><span>${Number(target.buy_notional || 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</span>`;
    if (sEl) sEl.innerHTML = `<i class="ros-vp-dot" style="background:#f43f5e"></i><span>${Number(target.sell_notional || 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</span>`;
    if (dEl) dEl.innerHTML = `<i class="ros-vp-dot" style="background:#9333ea"></i><span>${Number(target.duration_bars || 0).toFixed(1)} bars</span>`;
  }

  function _renderVpRowsTable(vp) {
    const tbl = $('rosVpRowsTable');
    if (!tbl) return;
    const bins = (vp && Array.isArray(vp.bins)) ? vp.bins : [];
    if (!bins.length) {
      tbl.innerHTML = `<div class="empty">${_L('暂无价格桶明细数据', 'No price bucket details available')}</div>`;
      return;
    }
    const topRows = bins.toSorted((a, b) => (Number(b.total_notional) || 0) - (Number(a.total_notional) || 0)).slice(0, 12);
    tbl.innerHTML = `
      <table class="ros-table">
        <thead><tr><th>Bucket Price</th><th>Buy Notional</th><th>Sell Notional</th><th>Net Delta</th><th>Duration</th><th>Zone</th></tr></thead>
        <tbody>${topRows
          .map((r) => {
            const delta = (Number(r.buy_notional) || 0) - (Number(r.sell_notional) || 0);
            const zone = r.is_poc ? 'POC' : (r.in_value_area ? 'Value Area' : 'Tail');
            return `<tr>
              <td><b>$${_fmtNum(r.price_mid, r.price_mid > 100 ? 2 : 4)}</b></td>
              <td class="pos">${_fmtNotional(r.buy_notional)}</td>
              <td class="neg">${_fmtNotional(r.sell_notional)}</td>
              <td class="${delta >= 0 ? 'pos' : 'neg'}">${delta >= 0 ? '+' : ''}${_fmtNotional(delta)}</td>
              <td>${Number(r.duration_bars || 0)} bars</td>
              <td>${zone}</td>
            </tr>`;
          })
          .join('')}</tbody>
      </table>`;
  }

  function _drawVolumeProfileCanvas(vp) {
    _ROS.vpLastData = vp;
    const cntEl = $('rosVpBucketCount');
    const binsRaw = (vp && Array.isArray(vp.bins)) ? vp.bins : [];
    if (cntEl) cntEl.textContent = `${binsRaw.length.toLocaleString()} price buckets`;
    _renderVpRowsTable(vp);

    const canvas = $('rosVpCanvas');
    const setup = _setupCanvas(canvas, 356);
    if (!setup || !binsRaw.length) return;
    // 图 3 风格：按价格从低到高排列在横轴，6 通道尖峰曲线纵轴归一化（0.00 ~ 1.05）叠加
    const bins = binsRaw.toSorted((a, b) => Number(a.price_mid) - Number(b.price_mid));
    const { ctx, w, h } = setup;
    const isLight = _isLight();
    const n = bins.length;

    // 首次绑定交互十字准星监听
    if (canvas && canvas.dataset.vpBound !== '1') {
      canvas.dataset.vpBound = '1';
      canvas.addEventListener('mousemove', (ev) => {
        if (!_ROS.vpLastData || !Array.isArray(_ROS.vpLastData.bins) || !_ROS.vpLastData.bins.length) return;
        const rect = canvas.getBoundingClientRect();
        const x = ev.clientX - rect.left;
        const padL = 18;
        const padR = 54;
        const pw = Math.max(80, rect.width - padL - padR);
        const sorted = _ROS.vpLastData.bins.toSorted((a, b) => Number(a.price_mid) - Number(b.price_mid));
        const ratio = Math.max(0, Math.min(1, (x - padL) / pw));
        const idx = Math.min(sorted.length - 1, Math.max(0, Math.round(ratio * (sorted.length - 1))));
        if (idx !== _ROS.vpHoverIdx) {
          _ROS.vpHoverIdx = idx;
          _drawVolumeProfileCanvas(_ROS.vpLastData);
        }
      });
      canvas.addEventListener('mouseleave', () => {
        if (_ROS.vpHoverIdx !== -1) {
          _ROS.vpHoverIdx = -1;
          if (_ROS.vpLastData) _drawVolumeProfileCanvas(_ROS.vpLastData);
        }
      });
    }

    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = isLight ? '#f8fafd' : '#080e1a';
    ctx.fillRect(0, 0, w, h);

    const padL = 18;
    const padR = 54;
    const padT = 18;
    const padB = 30;
    const plotW = Math.max(80, w - padL - padR);
    const plotH = Math.max(80, h - padT - padB);
    const xOf = (i) => padL + (n <= 1 ? plotW / 2 : (i / (n - 1)) * plotW);
    const yOf = (normVal) => padT + (1 - Math.max(0, Math.min(1.08, normVal)) / 1.08) * plotH;

    // 水平虚线网格 + 右侧归一化刻度（0.00 ~ 1.00）
    ctx.font = '10.5px var(--font-code)';
    ctx.strokeStyle = isLight ? 'rgba(15,23,42,0.06)' : 'rgba(148,163,184,0.09)';
    ctx.fillStyle = isLight ? '#64748b' : '#7f92b0';
    ctx.lineWidth = 1;
    for (let g = 0; g <= 5; g++) {
      const lv = (1.0 * g) / 5;
      const yy = yOf(lv);
      ctx.beginPath();
      ctx.moveTo(padL, yy);
      ctx.lineTo(w - padR, yy);
      ctx.stroke();
      ctx.textAlign = 'left';
      ctx.fillText(lv.toFixed(2), w - padR + 8, yy + 3.5);
    }

    // 价格横轴刻度
    const tickCount = Math.min(7, n);
    for (let t = 0; t < tickCount; t++) {
      const idx = Math.min(n - 1, Math.round((t / Math.max(1, tickCount - 1)) * (n - 1)));
      const xx = xOf(idx);
      const px = Number(bins[idx].price_mid || 0);
      ctx.fillStyle = isLight ? '#64748b' : '#7f92b0';
      ctx.textAlign = 'center';
      ctx.fillText(px > 100 ? px.toFixed(0) : px.toFixed(2), xx, h - 10);
    }

    // 各通道最大值归一化
    const maxBuy = Math.max(1e-6, ...bins.map((b) => Number(b.buy_notional) || 0));
    const maxSell = Math.max(1e-6, ...bins.map((b) => Number(b.sell_notional) || 0));
    const maxTot = Math.max(1e-6, ...bins.map((b) => Number(b.total_notional) || 0));
    const maxDur = Math.max(1e-6, ...bins.map((b) => Number(b.duration_bars) || 0));
    const maxBuyCnt = Math.max(1e-6, ...bins.map((b) => Number(b.buy_count != null ? b.buy_count : (b.buy_notional || 0) / Math.max(1, b.price_mid || 1))));
    const maxSellCnt = Math.max(1e-6, ...bins.map((b) => Number(b.sell_count != null ? b.sell_count : (b.sell_notional || 0) / Math.max(1, b.price_mid || 1))));

    const seriesDefs = [
      { key: 'total_notional', color: '#3b82f6', fill: 'rgba(59,130,246,0.12)', val: (b) => (Number(b.total_notional) || 0) / maxTot },
      { key: 'duration', color: '#9333ea', fill: 'rgba(147,51,234,0.22)', val: (b) => (Number(b.duration_bars) || 0) / maxDur },
      { key: 'buy_count', color: '#14b8a6', fill: 'rgba(20,184,166,0.12)', val: (b) => (Number(b.buy_count != null ? b.buy_count : (b.buy_notional || 0) / Math.max(1, b.price_mid || 1))) / maxBuyCnt },
      { key: 'sell_count', color: '#fb923c', fill: 'rgba(251,146,60,0.12)', val: (b) => (Number(b.sell_count != null ? b.sell_count : (b.sell_notional || 0) / Math.max(1, b.price_mid || 1))) / maxSellCnt },
      { key: 'buy_notional', color: '#10b981', fill: 'rgba(16,185,129,0.18)', val: (b) => (Number(b.buy_notional) || 0) / maxBuy },
      { key: 'sell_notional', color: '#f43f5e', fill: 'rgba(244,63,94,0.16)', val: (b) => (Number(b.sell_notional) || 0) / maxSell },
    ];

    seriesDefs.forEach((s) => {
      if (!_ROS.vpChannels[s.key]) return;
      ctx.save();
      ctx.beginPath();
      bins.forEach((b, i) => {
        const xx = xOf(i);
        const yy = yOf(s.val(b));
        if (i === 0) ctx.moveTo(xx, yy);
        else ctx.lineTo(xx, yy);
      });
      ctx.strokeStyle = s.color;
      ctx.lineWidth = 1.65;
      ctx.stroke();

      // 柔光面积底衬
      ctx.lineTo(xOf(n - 1), yOf(0));
      ctx.lineTo(xOf(0), yOf(0));
      ctx.closePath();
      ctx.fillStyle = s.fill;
      ctx.fill();
      ctx.restore();
    });

    // 当前悬停（或默认 POC）十字准星与双轴高亮标牌
    const activeIdx = _ROS.vpHoverIdx >= 0 && _ROS.vpHoverIdx < n
      ? _ROS.vpHoverIdx
      : Math.max(0, bins.findIndex((b) => b.is_poc));
    const curBin = bins[activeIdx];
    if (curBin) {
      const hx = xOf(activeIdx);
      const hy = yOf((Number(curBin.duration_bars) || 0) / maxDur);
      ctx.save();
      ctx.strokeStyle = isLight ? 'rgba(15,23,42,0.34)' : 'rgba(226,232,240,0.34)';
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(hx, padT);
      ctx.lineTo(hx, padT + plotH);
      ctx.moveTo(padL, hy);
      ctx.lineTo(w - padR, hy);
      ctx.stroke();
      ctx.setLineDash([]);

      // 价格轴高亮标签
      const pTxt = Number(curBin.price_mid || 0) > 100
        ? Number(curBin.price_mid).toFixed(0)
        : Number(curBin.price_mid).toFixed(2);
      ctx.fillStyle = isLight ? '#0f172a' : '#2a3852';
      ctx.fillRect(hx - 28, h - 24, 56, 18);
      ctx.fillStyle = '#ffffff';
      ctx.font = 'bold 10.5px var(--font-code)';
      ctx.textAlign = 'center';
      ctx.fillText(pTxt, hx, h - 11.5);

      // 数值轴高亮标签
      const durRatio = (Number(curBin.duration_bars) || 0) / maxDur;
      ctx.fillStyle = isLight ? '#0f172a' : '#2a3852';
      ctx.fillRect(w - padR + 2, hy - 9, 46, 18);
      ctx.fillStyle = '#ffffff';
      ctx.textAlign = 'left';
      ctx.fillText(durRatio.toFixed(2), w - padR + 8, hy + 3.5);
      ctx.restore();
    }
    _updateVpHoverReadout({ bins }, activeIdx);
  }

  function _drawPdpMiniCanvas(id, pts) {
    const canvas = $(id);
    const setup = _setupCanvas(canvas, 108);
    if (!setup || !pts.length) return;
    const { ctx, w, h } = setup;
    const isLight = _isLight();
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = isLight ? '#f8fafc' : '#0d131e';
    ctx.fillRect(0, 0, w, h);

    const ys = pts.map((p) => Number(p.pred_bps || 0));
    let lo = Math.min(...ys, -1);
    let hi = Math.max(...ys, 1);
    const span = Math.max(1e-3, hi - lo);
    lo -= span * 0.12;
    hi += span * 0.12;
    const padL = 34, padR = 10, padT = 12, padB = 20;
    const pw = w - padL - padR, ph = h - padT - padB;
    const xOf = (i) => padL + (i / Math.max(1, pts.length - 1)) * pw;
    const yOf = (v) => padT + ((hi - v) / (hi - lo)) * ph;

    // 0 轴
    if (lo <= 0 && hi >= 0) {
      ctx.strokeStyle = isLight ? 'rgba(15,23,42,0.16)' : 'rgba(148,163,184,0.22)';
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(padL, yOf(0));
      ctx.lineTo(w - padR, yOf(0));
      ctx.stroke();
      ctx.setLineDash([]);
    }

    ctx.strokeStyle = '#3b82f6';
    ctx.lineWidth = 2;
    ctx.beginPath();
    pts.forEach((p, i) => {
      const x = xOf(i), y = yOf(Number(p.pred_bps || 0));
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    ctx.fillStyle = '#3b82f6';
    pts.forEach((p, i) => {
      ctx.beginPath();
      ctx.arc(xOf(i), yOf(Number(p.pred_bps || 0)), 2.5, 0, Math.PI * 2);
      ctx.fill();
    });

    ctx.fillStyle = isLight ? '#64748b' : '#94a3b8';
    ctx.font = '10px ui-monospace, Consolas, monospace';
    ctx.textAlign = 'right';
    ctx.fillText(hi.toFixed(1), padL - 4, padT + 8);
    ctx.fillText(lo.toFixed(1), padL - 4, h - padB);
    ctx.textAlign = 'center';
    ctx.fillText('z=' + pts[0].x_z, padL + 8, h - 5);
    ctx.fillText('z=' + pts[pts.length - 1].x_z, w - padR - 12, h - 5);
  }

  /* ==================== 渲染器 2B：真实逐笔 aggTrades Footprint + 价值区偏移 ==================== */
  function renderRosFootprint(data) {
    const badge = document.getElementById('rosFpSourceBadge');
    const migEl = document.getElementById('rosVaMigrationBox');
    const sweepEl = document.getElementById('rosStopSweepsBox');
    if (!data || !data.ok) {
      if (badge) {
        badge.className = 'ros-data-badge is-warn';
        badge.textContent = _L('逐笔暂不可用', 'Ticks Unavailable');
      }
      if (migEl) migEl.innerHTML = `<div class="empty">${_esc((data && data.error) || _L('逐笔 Footprint 构建失败', 'Failed to build tick Footprint'))}</div>`;
      if (sweepEl) sweepEl.style.display = 'none';
      return;
    }

    if (badge) {
      const trade = data.data_kind === 'trade' && data.is_real_ticks === true;
      const label = trade ? _L('逐笔成交', 'Trades')
        : data.data_kind === 'aggregate_trade' ? _L('聚合成交', 'Aggregated trades')
        : data.data_kind === 'minute_estimate' ? _L('分钟估算', 'Minute estimates')
        : data.data_kind === 'offline_benchmark' ? _L('合成样本', 'Synthetic sample')
        : _L('来源未核实', 'Unverified source');
      badge.className = trade ? 'ros-data-badge is-live' : 'ros-data-badge is-warn';
      badge.textContent = [label, data.tick_count, data.venue, data.product_type, data.source]
        .filter(v => v != null && v !== '').join(' · ');
    }

    const vm = data.va_migration || {};
    const early = vm.early || {};
    const late = vm.late || {};
    const dirCls = vm.direction === 'up_shift' ? 'pos' : (vm.direction === 'down_shift' ? 'neg' : '');
    const vaDirLabel = vm.direction === 'up_shift'
      ? _L(vm.label_cn || '价值区上移', 'Value Area Shifting Up')
      : (vm.direction === 'down_shift'
        ? _L(vm.label_cn || '价值区下移', 'Value Area Shifting Down')
        : _L(vm.label_cn || '价值区震荡重叠', 'Value Area Overlapping / Range'));
    if (migEl) {
      migEl.innerHTML =
        `<div class="ros-va-mig-card">` +
        `<span>${_L('价值区偏移判定', 'Value Area Migration')}</span>` +
        `<b class="${dirCls}">${_esc(vaDirLabel)}</b>` +
        `<small>${_L('POC 偏移', 'POC Shift')} ${(vm.poc_shift_bps >= 0 ? '+' : '') + _fmtNum(vm.poc_shift_bps, 1)} bps · ${_L('重叠度', 'Overlap')} ${_fmtNum(vm.overlap_pct, 1)}%</small>` +
        `</div>` +
        `<div class="ros-va-mig-card">` +
        `<span>${_L('前半时段 Profile (VAL / POC / VAH)', 'Early Session Profile (VAL / POC / VAH)')}</span>` +
        `<b>${_fmtNum(early.val, 2)} / ${_fmtNum(early.poc, 2)} / ${_fmtNum(early.vah, 2)}</b>` +
        `<small>${_L('前半净 Delta', 'Early Net Delta')}: ${_fmtNotional(early.net_delta)}</small>` +
        `</div>` +
        `<div class="ros-va-mig-card">` +
        `<span>${_L('后半时段 Profile (VAL / POC / VAH)', 'Late Session Profile (VAL / POC / VAH)')}</span>` +
        `<b>${_fmtNum(late.val, 2)} / ${_fmtNum(late.poc, 2)} / ${_fmtNum(late.vah, 2)}</b>` +
        `<small>${_L('后半净 Delta', 'Late Net Delta')}: ${_fmtNotional(late.net_delta)} · ${_L('价位档步长', 'Tick Step')} ${data.price_step}</small>` +
        `</div>`;
    }

    if (sweepEl) {
      const sweeps = data.stop_sweeps || [];
      if (sweeps.length) {
        sweepEl.style.display = 'flex';
        sweepEl.innerHTML =
          `<span class="ros-cluster-lbl">${_L('扫止损 / 流动性吸收区：', 'Stop Sweeps / Liquidity Absorption: ')}</span>` +
          sweeps.slice(0, 6).map((s) => {
            const cls = s.type === 'bottom_stop_sweep' ? 'pos' : 'neg';
            const sLbl = s.type === 'bottom_stop_sweep'
              ? _L(s.label_cn || '底部扫止损吸收', 'Bottom Stop Sweep')
              : _L(s.label_cn || '顶部扫止损吸收', 'Top Stop Sweep');
            return `<span class="ros-cluster-tag"><b class="${cls}">${_esc(sLbl)}</b> @ ${_fmtNum(s.price, 2)} (${_fmtNotional(s.notional)})</span>`;
          }).join('');
      } else {
        sweepEl.style.display = 'flex';
        sweepEl.innerHTML = `<span class="ros-cluster-lbl">${_L('扫止损检测：', 'Stop-Sweep Detection: ')}</span><span class="ros-muted-line">${_L('当前逐笔窗口内未出现极端单边失衡扫止损尖峰（盘口承接均衡）。', 'No extreme one-sided stop-sweep spikes detected in the current tick window (balanced absorption).')}</span>`;
      }
    }

    _drawFootprintCanvas(data);
  }

  function _fmtRosTs(rawTs, fallbackIdx) {
    if (typeof rawTs === 'string' && rawTs.trim() && !/^\d+$/.test(rawTs.trim())) return rawTs.trim();
    const num = Number(rawTs);
    if (Number.isFinite(num) && num > 1e8) {
      const ms = num > 1e12 ? num : num * 1000;
      const dt = new Date(ms);
      if (!Number.isNaN(dt.getTime())) {
        const p = (v) => String(v).padStart(2, '0');
        return `${dt.getFullYear()}-${p(dt.getMonth() + 1)}-${p(dt.getDate())} ${p(dt.getHours())}:${p(dt.getMinutes())}`;
      }
    }
    return '#' + (fallbackIdx + 1);
  }

  function _bindRosChartTooltip(canvas, onHover) {
    if (!canvas || !canvas.parentElement) return;
    const parent = canvas.parentElement;
    if (getComputedStyle(parent).position === 'static') parent.style.position = 'relative';
    let tip = parent.querySelector('.ros-chart-tip');
    if (!tip) {
      tip = document.createElement('div');
      tip.className = 'ros-chart-tip';
      tip.style.display = 'none';
      parent.appendChild(tip);
    }
    canvas._rosTipFn = onHover;
    if (canvas._rosTipBound) return;
    canvas._rosTipBound = true;
    canvas.addEventListener('mousemove', (ev) => {
      const fn = canvas._rosTipFn;
      if (!fn) return;
      const rect = canvas.getBoundingClientRect();
      const x = ev.clientX - rect.left;
      const y = ev.clientY - rect.top;
      const html = fn(x, y, rect.width, rect.height);
      if (!html) { tip.style.display = 'none'; return; }
      tip.innerHTML = html;
      tip.style.display = 'block';
      const tw = tip.offsetWidth || 180;
      const lx = (x + tw + 18 > rect.width) ? Math.max(8, x - tw - 12) : (x + 12);
      const ty = Math.max(6, Math.min(rect.height - (tip.offsetHeight || 60) - 6, y - 14));
      tip.style.left = lx + 'px';
      tip.style.top = ty + 'px';
    });
    canvas.addEventListener('mouseleave', () => { tip.style.display = 'none'; });
  }

  function _drawFootprintCanvas(data) {
    const canvas = $('rosFootprintCanvas');
    const setup = _setupCanvas(canvas, 268);
    const bars = (data && data.footprint_bars) || [];
    if (!setup || !bars.length) return;
    const { ctx, w, h } = setup;
    const isLight = _isLight();
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = isLight ? '#fcfdff' : '#0b0f17';
    ctx.fillRect(0, 0, w, h);

    const padL = 62, padR = 14, padT = 22, padB = 42;
    const pw = w - padL - padR, ph = h - padT - padB;
    const pMin = Number(data.price_min || 0);
    const pMax = Number(data.price_max || pMin + 1);
    const step = Math.max(1e-6, Number(data.price_step || (pMax - pMin) / 12));
    const span = Math.max(step * 2, pMax - pMin + step);
    const yOf = (p) => padT + ((pMax + step * 0.5 - p) / span) * ph;

    // 绘制价值区前后偏移背景参考线（前半虚线，后半实线）
    const vm = data.va_migration || {};
    if (vm.early && vm.early.poc) {
      ctx.strokeStyle = 'rgba(148,163,184,0.55)';
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(padL, yOf(vm.early.poc));
      ctx.lineTo(padL + pw * 0.5, yOf(vm.early.poc));
      ctx.stroke();
      ctx.setLineDash([]);
    }
    if (vm.late && vm.late.poc) {
      ctx.strokeStyle = '#f59e0b';
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.moveTo(padL + pw * 0.5, yOf(vm.late.poc));
      ctx.lineTo(w - padR, yOf(vm.late.poc));
      ctx.stroke();
    }

    const colW = pw / bars.length;
    const cellH = Math.max(8, Math.min(20, (step / span) * ph * 0.88));
    let maxNotional = 1;
    let maxAbsDelta = 1;
    bars.forEach((b) => {
      maxAbsDelta = Math.max(maxAbsDelta, Math.abs(Number(b.delta || 0)));
      (b.cells || []).forEach((c) => {
        maxNotional = Math.max(maxNotional, Number(c.buy_notional || 0) + Number(c.sell_notional || 0));
      });
    });

    bars.forEach((b, bi) => {
      const x0 = padL + bi * colW + 2;
      const cw = Math.max(10, colW - 4);
      const yHi = yOf(b.h), yLo = yOf(b.l);
      ctx.strokeStyle = isLight ? 'rgba(100,116,139,0.35)' : 'rgba(148,163,184,0.28)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x0 + cw / 2, yHi);
      ctx.lineTo(x0 + cw / 2, yLo);
      ctx.stroke();

      (b.cells || []).forEach((c) => {
        const cy = yOf(c.price_mid);
        const tot = Number(c.buy_notional || 0) + Number(c.sell_notional || 0);
        const alpha = Math.max(0.18, Math.min(0.88, Math.sqrt(tot / maxNotional) * 0.88));
        const isBuyDom = Number(c.delta || 0) >= 0;
        ctx.fillStyle = isBuyDom
          ? `rgba(16,185,129,${alpha.toFixed(2)})`
          : `rgba(244,63,94,${alpha.toFixed(2)})`;
        ctx.fillRect(x0, cy - cellH / 2, cw, cellH);

        if (c.is_poc) {
          ctx.strokeStyle = '#f59e0b';
          ctx.lineWidth = 1.6;
          ctx.strokeRect(x0 + 0.5, cy - cellH / 2 + 0.5, cw - 1, cellH - 1);
        } else if (c.imbalance === 'buy_imb' || c.imbalance === 'sell_imb') {
          ctx.strokeStyle = c.imbalance === 'buy_imb' ? '#34d399' : '#fb7185';
          ctx.lineWidth = 1;
          ctx.strokeRect(x0 + 0.5, cy - cellH / 2 + 0.5, cw - 1, cellH - 1);
        }

        if (c.sweep) {
          ctx.fillStyle = '#facc15';
          ctx.beginPath();
          ctx.arc(x0 + cw - 4, cy, 3, 0, Math.PI * 2);
          ctx.fill();
        }
      });

      // 底部单柱净 Delta 迷你柱
      const d = Number(b.delta || 0);
      const dH = Math.max(2, (Math.abs(d) / maxAbsDelta) * 18);
      const baseD = h - 18;
      ctx.fillStyle = d >= 0 ? 'rgba(16,185,129,0.82)' : 'rgba(244,63,94,0.82)';
      ctx.fillRect(x0 + 2, d >= 0 ? baseD - dH : baseD, Math.max(4, cw - 4), dH);
    });

    // 纵轴价格刻度 + 顶部图例
    ctx.font = '10px ui-monospace, Consolas, monospace';
    ctx.fillStyle = isLight ? '#475569' : '#94a3b8';
    ctx.textAlign = 'right';
    for (let i = 0; i <= 4; i++) {
      const px = pMax - ((pMax - pMin) * i) / 4;
      const y = yOf(px);
      ctx.fillText(px >= 1000 ? px.toFixed(1) : px.toFixed(3), padL - 6, y + 3);
    }
    ctx.textAlign = 'left';
    ctx.fillStyle = '#10b981'; ctx.fillText(_L('■ 主动买主导', '■ Buy Dominant'), padL + 4, 13);
    ctx.fillStyle = '#f43f5e'; ctx.fillText(_L('■ 主动卖主导', '■ Sell Dominant'), padL + (_isEn() ? 106 : 84), 13);
    ctx.fillStyle = '#f59e0b'; ctx.fillText(_L('□ 金框=单柱POC / 实线=后半POC', '□ Box=Bar POC / Line=Late POC'), padL + (_isEn() ? 214 : 166), 13);
    ctx.fillStyle = '#eab308'; ctx.fillText(_L('● 黄点=扫止损吸收区', '● Dot=Stop Sweep'), padL + (_isEn() ? 414 : 365), 13);
    ctx.fillStyle = isLight ? '#64748b' : '#94a3b8';
    ctx.fillText(_L('底部迷你柱 = 每柱净 Delta', 'Bottom mini-bars = Per-bar Net Delta'), padL + 4, h - 4);
    _bindRosChartTooltip(canvas, (mx, my) => {
      if (mx < padL || mx > w - padR || my < padT || my > h - padB) return '';
      const bi = Math.max(0, Math.min(bars.length - 1, Math.floor((mx - padL) / Math.max(1, colW))));
      const b = bars[bi];
      if (!b) return '';
      const cells = b.cells || [];
      let bestCell = null, bestDy = Infinity;
      for (const c of cells) {
        const px = Number(c.price_mid != null ? c.price_mid : (c.price != null ? c.price : 0));
        const dy = Math.abs(yOf(px) - my);
        if (dy < bestDy) { bestDy = dy; bestCell = c; }
      }
      const d = Number(b.delta || 0);
      const cellPx = bestCell ? Number(bestCell.price_mid != null ? bestCell.price_mid : (bestCell.price != null ? bestCell.price : 0)) : 0;
      const cellPxStr = cellPx >= 1000 ? cellPx.toFixed(1) : cellPx.toFixed(3);
      const cellRow = bestCell
        ? `<div>${_L('价位', 'Px')} <b>${cellPxStr}</b> · ${_L('买', 'B')} ${Math.round(Number(bestCell.buy_notional || 0)).toLocaleString()} / ${_L('卖', 'S')} ${Math.round(Number(bestCell.sell_notional || 0)).toLocaleString()}</div>`
        : '';
      return `<div class="ros-tip-h">Bar #${bi + 1} · POC ${b.poc != null ? Number(b.poc).toFixed(2) : '--'}</div>` +
        cellRow +
        `<div>${_L('净 Delta', 'Net Delta')}: <b class="${d >= 0 ? 'pos' : 'neg'}">${d >= 0 ? '+' : ''}${Math.round(d).toLocaleString()}</b></div>`;
    });
  }

  /* ==================== 渲染器 3：Factor Lab (Result Compass / Rolling IC / Quantiles / 3-Panel / Corr Matrix) ==================== */
  function renderRosFactorLab(data) {
    const compassEl = $('rosCompassBox');
    const metricsEl = $('rosFactorMetrics');
    const regIcEl = $('rosFactorRegimeIc');
    if (!data || !data.ok) {
      if (metricsEl) metricsEl.innerHTML = `<div class="empty">${_esc((data && data.error) || _L('因子检验失败', 'Factor evaluation failed'))}</div>`;
      return;
    }

    const comp = data.compass || {};
    const m = data.metrics || {};
    const verdictCls = comp.verdict === 'strong' ? 'is-strong' : (comp.verdict === 'moderate' ? 'is-mod' : (comp.verdict === 'weak' ? 'is-weak' : 'is-noise'));

    const kpiStrip = $('rosFactorKpiStrip');
    const bareItems = [
      { k: _L('罗盘综合分', 'COMPASS SCORE'), v: `${_fmtNum(comp.score, 1)}/100`, cls: Number(comp.score) >= 70 ? 'pos' : '' },
      { k: 'RANKIC', v: (m.rank_ic >= 0 ? '+' : '') + _fmtNum(m.rank_ic, 4), cls: Math.abs(m.rank_ic) >= 0.03 ? 'pos' : '' },
      { k: 'RANKICIR', v: _fmtNum(m.rank_icir, 3), cls: Math.abs(m.rank_icir) >= 0.5 ? 'pos' : '' },
      { k: _L('有效样本 t 值', 'NEFF T-STAT'), v: _fmtNum(m.neff_t_stat, 2), cls: Math.abs(m.neff_t_stat) >= 1.6 ? 'pos' : '' },
      { k: _L('单调性', 'HIT MONO'), v: _fmtNum(m.hit_rate_monotonicity, 3), cls: Math.abs(m.hit_rate_monotonicity) >= 0.7 ? 'pos' : '' },
      { k: _L('原始价差 Q5−Q1', 'Q5-Q1 SPREAD'), v: Number.isFinite(m.raw_top_bottom_spread_bps) ? _fmtNum(m.raw_top_bottom_spread_bps, 2) + ' bp' : '—', cls: m.raw_top_bottom_spread_bps > 0 ? 'pos' : m.raw_top_bottom_spread_bps < 0 ? 'neg' : '' },
      { k: _L('信号自相关', 'AUTOCORR'), v: _fmtNum(m.autocorrelation ?? m.signal_autocorr ?? 0, 3), cls: '' },
      { k: _L('衰减半衰期', 'HALF-LIFE'), v: `${_fmtNum(m.half_life_bars ?? m.decay_half_life ?? 0, 1)} ${_L('根', 'bars')}`, cls: '' },
      { k: _L('预测胜率', 'IC HIT RATE'), v: `${_fmtNum((m.ic_positive_rate ?? 0.5) * 100, 1)}%`, cls: (m.ic_positive_rate ?? 0) >= 0.52 ? 'pos' : '' },
      { k: _L('换手磨损预估', 'EST TURNOVER'), v: `${_fmtNum(m.turnover_pct ?? 0, 1)}%`, cls: '' },
      { k: _L('因子生命周期', 'LIFECYCLE'), v: String(comp.lifecycle_stage || comp.verdict || '--').toUpperCase(), cls: Number(comp.score) >= 60 ? 'pos' : '' },
      { k: _L('审计推荐等级', 'VERDICT'), v: _L(comp.verdict_cn || String(comp.verdict || '--').toUpperCase(), String(comp.verdict || '--').toUpperCase()), cls: Number(comp.score) >= 65 ? 'pos' : 'neg' },
    ];
    _renderHeroKpiStrip(
      bareItems,
      _L(
        `因子罗盘结论：${comp.summary_cn || comp.verdict_cn || '已完成 5 维统计体检与分层单调性验证，可直接切换「快速回测」执行 Stage A/B 双阶段真实磨损仿真。'}`,
        `Compass Summary: ${comp.summary_en || comp.verdict || '5-axis factor audit completed. Switch to Fast Backtest for Stage A vs Stage B friction simulation.'}`
      )
    );
    if (kpiStrip) {
      kpiStrip.style.display = 'none';
    }

    if (compassEl) {
      const verdictEnMap = { strong: 'STRONG', moderate: 'MODERATE', weak: 'WEAK', noise: 'NOISE' };
      const verdictTxt = _L(
        comp.verdict_cn || String(comp.verdict || '').toUpperCase(),
        verdictEnMap[String(comp.verdict || '').toLowerCase()] || String(comp.verdict || '').toUpperCase()
      );
      compassEl.innerHTML =
        `<div class="ros-compass-top">` +
        `<div>` +
        `<div class="ros-compass-kicker">${_L('综合体检罗盘 (0-100)', 'RESULT COMPASS')}</div>` +
        `<div class="ros-compass-score">${_fmtNum(comp.score, 1)}<span>/100</span></div>` +
        `</div>` +
        `<span class="ros-verdict-pill ${verdictCls}">${_esc(verdictTxt)}</span>` +
        `</div>` +
        _buildCompassRadarSvg(comp.axes || []);
    }

    if (metricsEl) {
      const cells = [
        { k: 'IC (Pearson)', v: (m.ic >= 0 ? '+' : '') + _fmtNum(m.ic, 4), cls: Math.abs(m.ic) >= 0.05 ? 'pos' : '' },
        { k: _L('RankIC (时序严标 ≥0.05)', 'RankIC (TS Bar ≥0.05)'), v: (m.rank_ic >= 0 ? '+' : '') + _fmtNum(m.rank_ic, 4), cls: Math.abs(m.rank_ic) >= 0.05 ? 'pos' : '' },
        { k: 'RankICIR', v: _fmtNum(m.rank_icir, 3), cls: Math.abs(m.rank_icir) >= 0.5 ? 'pos' : '' },
        { k: _L('自相关修正 Neff t 值', 'Neff t-stat'), v: _fmtNum(m.neff_t_stat, 2) + ` (N=${Math.round(m.neff_samples || 0)})`, cls: Math.abs(m.neff_t_stat) >= 1.6 ? 'pos' : '' },
        { k: _L('自相关 (持久度)', 'AutoCorr (Lag-1)'), v: _fmtNum(m.autocorr, 3), cls: '' },
        { k: _L('上涨概率单调性', 'Hit-Rate Mono'), v: _fmtNum(m.hit_rate_monotonicity, 3), cls: Math.abs(m.hit_rate_monotonicity) >= 0.7 ? 'pos' : '' },
        { k: _L('Q5-Q1 上涨概率差', 'Q5-Q1 Hit Spread'), v: (m.q5_q1_hit_spread_pct >= 0 ? '+' : '') + _fmtNum(m.q5_q1_hit_spread_pct, 1) + '%', cls: m.q5_q1_hit_spread_pct > 2 ? 'pos' : (m.q5_q1_hit_spread_pct < -2 ? 'neg' : '') },
        { k: _L('按全样本方向的回顾价差', 'Full-sample oriented spread'), v: Number.isFinite(m.top_bottom_spread_bps) ? _fmtNum(m.top_bottom_spread_bps, 2) + ' bp' : '—', cls: '' },
      ];
      metricsEl.innerHTML = cells
        .map((c) => `<div class="ros-metric-cell"><span>${_esc(c.k)}</span><b class="${c.cls}">${_esc(c.v)}</b></div>`)
        .join('');
    }

    if (regIcEl && Array.isArray(data.regime_ic)) {
      regIcEl.innerHTML = data.regime_ic
        .map((r) => {
          const meta = ROS_REGIME_COLORS[r.regime] || ROS_REGIME_COLORS.range;
          return (
            `<div class="ros-regic-chip" style="border-color:${meta.stroke}">` +
            `<span class="ros-reg-dot" style="background:${meta.stroke}"></span>` +
            `<span>${_esc(_L(meta.labelCn, meta.labelEn))}</span>` +
            `<b>${r.rank_ic >= 0 ? '+' : ''}${_fmtNum(r.rank_ic, 3)}</b>` +
            `<small>(${r.count})</small>` +
            `</div>`
          );
        })
        .join('');
    }

    _renderFactorDiag4D(data);
    _renderFactorDistributionAudit(data.distribution_audit);
    _drawRollingIcCanvas(data.rolling_ic || []);
    _drawQuantileCanvas(data.quantiles || []);
    _drawDiagnosticTripleCanvas(data.diagnostic_series || []);
  }

  function _renderFactorDistributionAudit(audit) {
    const statsEl = $('rosFactorDistStatsBar');
    const psiEl = $('rosFactorPsiBox');
    const psiBadge = $('rosFactorDistPsiBadge');
    const cadEl = $('rosFactorAcfCadence');
    if (!audit || typeof audit !== 'object') {
      if (statsEl) statsEl.innerHTML = '';
      if (psiEl) psiEl.innerHTML = `<div class="empty">${_esc(_L('暂无分布体检数据', 'No distribution audit data'))}</div>`;
      if (cadEl) cadEl.textContent = '';
      return;
    }
    const st = audit.stats || {};
    const psi = audit.psi || {};
    const pers = audit.persistence || {};

    if (psiBadge) {
      const pSt = String(psi.status || 'insufficient');
      const pCls = pSt === 'stable' ? 'pill-gain' : (pSt === 'moderate_drift' ? 'pill-warn' : (pSt === 'severe_drift' ? 'pill-loss' : 'pill-mute'));
      psiBadge.className = 'pill ' + pCls;
      psiBadge.textContent = `PSI ${_fmtNum(psi.psi_median, 4)} · ${_L(psi.label_cn || '--', psi.label_en || '--')}`;
    }

    if (statsEl) {
      const items = [
        { k: _L('有效样本', 'SAMPLES'), v: String(st.count || 0) },
        { k: _L('均值', 'MEAN'), v: _fmtNum(st.mean, 4) },
        { k: _L('标准差', 'STD'), v: _fmtNum(st.std, 4) },
        { k: _L('偏度', 'SKEW'), v: _fmtNum(st.skewness, 3) },
        { k: _L('超额峰度', 'KURT'), v: _fmtNum(st.excess_kurtosis, 3) },
        { k: 'P05', v: _fmtNum(st.p05, 3) },
        { k: _L('中位数 P50', 'P50'), v: _fmtNum(st.p50, 3) },
        { k: 'P95', v: _fmtNum(st.p95, 3) },
      ];
      statsEl.innerHTML = items
        .map((x) => `<div class="ros-dist-stat-pill"><span>${_esc(x.k)}</span><b>${_esc(x.v)}</b></div>`)
        .join('');
    }

    if (psiEl) {
      const pMed = Number(psi.psi_median || 0);
      const pMax = Number(psi.psi_max || 0);
      const pSt = String(psi.status || 'insufficient');
      const tone = pSt === 'stable' ? 'pos' : (pSt === 'severe_drift' ? 'neg' : '');
      const segs = Array.isArray(psi.series) ? psi.series : [];
      const segHtml = segs.length
        ? segs.map((s) => {
            const v = Number(s.psi || 0);
            const pct = Math.min(100, Math.max(4, (v / 0.35) * 100));
            const barCls = v < 0.10 ? 'is-good' : (v < 0.25 ? 'is-warn' : 'is-bad');
            return `<div class="ros-psi-seg-row">` +
              `<span class="ros-psi-seg-lbl">${_esc(s.segment || '')}</span>` +
              `<div class="ros-psi-seg-track"><div class="ros-psi-seg-fill ${barCls}" style="width:${pct.toFixed(1)}%"></div></div>` +
              `<span class="ros-psi-seg-val">${v.toFixed(4)}</span>` +
            `</div>`;
          }).join('')
        : `<div class="ros-dist-cadence">${_esc(_L('样本段数不足，等待更多历史 K 线', 'Not enough segments yet'))}</div>`;
      psiEl.innerHTML =
        `<div class="ros-psi-head-row">` +
          `<div><span class="ros-psi-k">${_esc(_L('中位 PSI 漂移', 'Median PSI'))}</span><b class="ros-psi-big ${tone}">${pMed.toFixed(4)}</b></div>` +
          `<div><span class="ros-psi-k">${_esc(_L('峰值 PSI', 'Peak PSI'))}</span><b class="ros-psi-sub">${pMax.toFixed(4)}</b></div>` +
        `</div>` +
        `<div class="ros-psi-segs">${segHtml}</div>`;
    }

    if (cadEl) {
      cadEl.textContent = _L(pers.cadence_cn || '', pers.cadence_en || pers.cadence_cn || '');
    }

    // 填充直方图下方区域（彻底消灭左卡底部空洞：完整分位阶梯 + 形态去极值建议 + 合成尺度诊断）
    const histFootEl = $('rosFactorHistFooter');
    if (histFootEl) {
      const p01 = Number(st.p01 || 0);
      const p05 = Number(st.p05 || 0);
      const p25 = Number(st.p25 || 0);
      const p50 = Number(st.p50 || 0);
      const p75 = Number(st.p75 || 0);
      const p99 = Number(st.p99 || 0);
      const iqr = Math.max(0, p75 - p25);
      const skew = Number(st.skewness || 0);
      const kurt = Number(st.excess_kurtosis || 0);
      const stdV = Number(st.std || 0);
      const meanV = Number(st.mean || 0);

      let shapeTitleCn = '近对称健康分布';
      let shapeTitleEn = 'Near-Symmetric Shape';
      let shapeDescCn = '偏度与尾厚均在温和区间，可直接做截面排序或线性打分，无需暴力截尾。';
      let shapeDescEn = 'Balanced skew & tail weight; suitable for cross-sectional ranking without heavy winsorization.';
      let shapeTone = 'pos';
      if (Math.abs(kurt) >= 3.0 || Math.abs(skew) >= 1.2) {
        shapeTitleCn = '尖峰厚尾 / 显著偏态';
        shapeTitleEn = 'Fat-Tail / Skewed';
        shapeDescCn = '尾部极值集中，实盘合成前建议叠加 ts_rank 或 ±3σ Winsorize 防止单根极值主导仓位。';
        shapeDescEn = 'Heavy tails detected; apply ts_rank or ±3σ winsorization before portfolio blending.';
        shapeTone = 'neg';
      } else if (Math.abs(kurt) >= 1.2 || Math.abs(skew) >= 0.6) {
        shapeTitleCn = '轻度偏态 / 适中尾厚';
        shapeTitleEn = 'Mild Skew / Moderate Tail';
        shapeDescCn = '分布略有偏斜，建议结合滚动 Z-Score 或分位标准化以维持多空暴露对称。';
        shapeDescEn = 'Slight skew observed; rolling z-score or rank normalization keeps long/short balanced.';
        shapeTone = '';
      }

      const span98 = Math.max(0, p99 - p01);
      const centered = Math.abs(meanV) <= Math.max(0.25, stdV * 0.35);
      const scaleTitleCn = centered ? '零均值居中 · 易直接合成' : '非零均值偏置 · 需去均值';
      const scaleTitleEn = centered ? 'Zero-Centered · Blend-Ready' : 'Offset Mean · Demean Needed';
      const scaleDescCn = centered
        ? `P01–P99 跨度 ${_fmtNum(span98, 2)}，IQR ${_fmtNum(iqr, 3)}，与多因子等权/IC 加权天然兼容。`
        : `均值 ${_fmtNum(meanV, 3)} 偏离零轴（跨度 ${_fmtNum(span98, 2)}），多因子融合前建议套用 ts_zscore。`;
      const scaleDescEn = centered
        ? `P01–P99 span ${_fmtNum(span98, 2)}, IQR ${_fmtNum(iqr, 3)}; directly compatible with multi-factor blending.`
        : `Mean ${_fmtNum(meanV, 3)} offset from zero (span ${_fmtNum(span98, 2)}); apply ts_zscore before blending.`;

      const qCells = [
        { k: 'P01', v: _fmtNum(p01, 3) },
        { k: 'P05', v: _fmtNum(p05, 3) },
        { k: 'P25', v: _fmtNum(p25, 3) },
        { k: 'P75', v: _fmtNum(p75, 3) },
        { k: 'P99', v: _fmtNum(p99, 3) },
        { k: 'IQR', v: _fmtNum(iqr, 3) },
      ];
      histFootEl.innerHTML =
        `<div class="ros-dist-qstrip">` +
          qCells.map((c) => `<div class="ros-dist-qcell"><span>${_esc(c.k)}</span><b>${_esc(c.v)}</b></div>`).join('') +
        `</div>` +
        `<div class="ros-dist-diag-row">` +
          `<div class="ros-dist-diag-tile">` +
            `<div class="ros-dist-diag-k">${_esc(_L('形态与去极值诊断', 'SHAPE & WINSORIZE'))}</div>` +
            `<b class="ros-dist-diag-v ${shapeTone}">${_esc(_L(shapeTitleCn, shapeTitleEn))}</b>` +
            `<div class="ros-dist-diag-s">${_esc(_L(shapeDescCn, shapeDescEn))}</div>` +
          `</div>` +
          `<div class="ros-dist-diag-tile">` +
            `<div class="ros-dist-diag-k">${_esc(_L('量纲与多因子合成兼容', 'SCALE & BLENDABILITY'))}</div>` +
            `<b class="ros-dist-diag-v">${_esc(_L(scaleTitleCn, scaleTitleEn))}</b>` +
            `<div class="ros-dist-diag-s">${_esc(_L(scaleDescCn, scaleDescEn))}</div>` +
          `</div>` +
        `</div>`;
    }

    _drawFactorHistCanvas(audit.histogram || {}, st);
    _drawFactorAcfCanvas(pers);
  }

  function _drawFactorHistCanvas(hist, stats) {
    const canvas = $('rosFactorHistCanvas');
    const setup = _setupCanvas(canvas, 220);
    if (!setup) return;
    const { ctx, w, h } = setup;
    const isLight = _isLight();
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = isLight ? '#fcfdff' : '#0b0f17';
    ctx.fillRect(0, 0, w, h);

    const counts = Array.isArray(hist.counts) ? hist.counts : [];
    const edges = Array.isArray(hist.edges) ? hist.edges : [];
    if (!counts.length || edges.length < 2) {
      ctx.fillStyle = isLight ? '#64748b' : '#94a3b8';
      ctx.font = '12px sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText(_L('暂无直方图数据', 'No histogram samples'), w / 2, h / 2);
      return;
    }

    const padL = 42, padR = 16, padT = 22, padB = 30;
    const pw = w - padL - padR, ph = h - padT - padB;
    const maxC = Math.max(1, ...counts);
    const minE = Number(edges[0]), maxE = Number(edges[edges.length - 1]);
    const spanE = Math.max(1e-9, maxE - minE);

    // 水平参考网格线
    ctx.strokeStyle = isLight ? 'rgba(15,23,42,0.08)' : 'rgba(148,163,184,0.12)';
    ctx.lineWidth = 1;
    ctx.font = '10px ui-monospace, Consolas, monospace';
    ctx.fillStyle = isLight ? '#64748b' : '#94a3b8';
    ctx.textAlign = 'right';
    for (let g = 0; g <= 3; g++) {
      const gy = padT + (ph * g) / 3;
      const gv = Math.round(maxC * (1 - g / 3));
      ctx.beginPath();
      ctx.moveTo(padL, gy);
      ctx.lineTo(w - padR, gy);
      ctx.stroke();
      ctx.fillText(String(gv), padL - 6, gy + 3);
    }

    // 24 根圆顶柱体
    const step = pw / counts.length;
    const bw = Math.max(3, step - 2.5);
    const grad = ctx.createLinearGradient(0, padT, 0, padT + ph);
    if (isLight) {
      grad.addColorStop(0, '#2563eb');
      grad.addColorStop(1, 'rgba(59,130,246,0.38)');
    } else {
      grad.addColorStop(0, '#93c5fd');
      grad.addColorStop(1, 'rgba(59,130,246,0.42)');
    }
    ctx.fillStyle = grad;
    counts.forEach((c, idx) => {
      const bh = Math.max(1, (c / maxC) * ph);
      const x = padL + idx * step + (step - bw) / 2;
      const y = padT + ph - bh;
      const r = Math.min(3.5, bw / 2, bh / 2);
      ctx.beginPath();
      ctx.moveTo(x, padT + ph);
      ctx.lineTo(x, y + r);
      ctx.quadraticCurveTo(x, y, x + r, y);
      ctx.lineTo(x + bw - r, y);
      ctx.quadraticCurveTo(x + bw, y, x + bw, y + r);
      ctx.lineTo(x + bw, padT + ph);
      ctx.closePath();
      ctx.fill();
    });

    // 中位数参考竖线
    const p50 = Number(stats && stats.p50);
    if (Number.isFinite(p50) && p50 >= minE && p50 <= maxE) {
      const mx = padL + ((p50 - minE) / spanE) * pw;
      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = isLight ? '#059669' : '#34d399';
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(mx, padT);
      ctx.lineTo(mx, padT + ph);
      ctx.stroke();
      ctx.restore();
      ctx.fillStyle = isLight ? '#059669' : '#34d399';
      ctx.textAlign = 'center';
      ctx.font = 'bold 9.5px ui-monospace, Consolas, monospace';
      ctx.fillText('P50 ' + p50.toFixed(2), Math.min(w - 36, Math.max(padL + 30, mx)), padT - 6);
    }

    // X 轴 5 个刻度
    ctx.fillStyle = isLight ? '#475569' : '#94a3b8';
    ctx.font = '10px ui-monospace, Consolas, monospace';
    ctx.textAlign = 'center';
    for (let k = 0; k <= 4; k++) {
      const ratio = k / 4;
      const val = minE + spanE * ratio;
      const tx = padL + pw * ratio;
      ctx.fillText(val.toFixed(2), Math.min(w - 22, Math.max(padL + 14, tx)), h - 10);
    }
  }

  function _drawFactorAcfCanvas(pers) {
    const canvas = $('rosFactorAcfCanvas');
    const setup = _setupCanvas(canvas, 160);
    if (!setup) return;
    const { ctx, w, h } = setup;
    const isLight = _isLight();
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = isLight ? '#fcfdff' : '#0b0f17';
    ctx.fillRect(0, 0, w, h);

    const lags = Array.isArray(pers && pers.lags) ? pers.lags : [];
    const acf = Array.isArray(pers && pers.acf) ? pers.acf : [];
    if (!lags.length) {
      ctx.fillStyle = isLight ? '#64748b' : '#94a3b8';
      ctx.font = '11.5px sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText(_L('暂无持续性曲线', 'No persistence curve'), w / 2, h / 2);
      return;
    }

    const pts = [{ lag: 0, val: 1.0 }].concat(lags.map((lg, i) => ({ lag: Number(lg), val: Number(acf[i] || 0) })));
    const padL = 36, padR = 24, padT = 16, padB = 24;
    const pw = w - padL - padR, ph = h - padT - padB;
    const yOf = (v) => padT + ((1.0 - Math.max(-0.5, Math.min(1.0, v))) / 1.5) * ph;
    const xOfIdx = (i) => padL + (i / Math.max(1, pts.length - 1)) * pw;

    // 0 轴与 0.5 半衰期虚线
    [1.0, 0.5, 0.0, -0.5].forEach((lv) => {
      const gy = yOf(lv);
      ctx.save();
      if (lv === 0.5) {
        ctx.setLineDash([5, 4]);
        ctx.strokeStyle = isLight ? '#d97706' : '#fbbf24';
        ctx.lineWidth = 1.3;
      } else {
        ctx.strokeStyle = isLight ? 'rgba(15,23,42,0.10)' : 'rgba(148,163,184,0.14)';
        ctx.lineWidth = 1;
      }
      ctx.beginPath();
      ctx.moveTo(padL, gy);
      ctx.lineTo(w - padR, gy);
      ctx.stroke();
      ctx.restore();

      ctx.fillStyle = lv === 0.5 ? (isLight ? '#b45309' : '#fbbf24') : (isLight ? '#64748b' : '#94a3b8');
      ctx.font = '9.5px ui-monospace, Consolas, monospace';
      ctx.textAlign = 'right';
      ctx.fillText(lv.toFixed(1), padL - 5, gy + 3);
    });

    // 自相关折线
    ctx.strokeStyle = isLight ? '#2563eb' : '#60a5fa';
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    pts.forEach((p, idx) => {
      const x = xOfIdx(idx), y = yOf(p.val);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // 数据点与 X 轴标签
    pts.forEach((p, idx) => {
      const x = xOfIdx(idx), y = yOf(p.val);
      ctx.fillStyle = p.val >= 0.5 ? (isLight ? '#2563eb' : '#93c5fd') : (isLight ? '#64748b' : '#94a3b8');
      ctx.beginPath();
      ctx.arc(x, y, 3, 0, Math.PI * 2);
      ctx.fill();

      ctx.fillStyle = isLight ? '#475569' : '#94a3b8';
      ctx.font = '9.5px ui-monospace, Consolas, monospace';
      ctx.textAlign = 'center';
      ctx.fillText(idx === 0 ? '0' : `${p.lag}b`, x, h - 7);
    });

    const hl = Number(pers && pers.half_life_bars);
    if (Number.isFinite(hl) && hl > 0) {
      ctx.fillStyle = isLight ? '#b45309' : '#fbbf24';
      ctx.font = 'bold 10px ui-monospace, Consolas, monospace';
      ctx.textAlign = 'right';
      ctx.fillText(`HL = ${hl.toFixed(1)}b`, w - padR, yOf(0.5) - 5);
    }
  }

  function _resolvePresetName(formula, fallbackName) {
    const clean = String(formula || '').trim();
    if (_ROS.overview && Array.isArray(_ROS.overview.preset_factors)) {
      const hit = _ROS.overview.preset_factors.find((p) => p && String(p.formula || '').trim() === clean);
      if (hit) return _L(hit.name_cn, hit.name_en);
    }
    return fallbackName || clean;
  }

  function _renderFactorDiag4D(data) {
    const recEl = $('rosFactorRecCard');
    const lifeEl = $('rosFactorLifecycleCard');
    const riskEl = $('rosFactorRiskCard');
    const corrEl = $('rosFactorCorrProfileCard');
    if (!recEl || !lifeEl || !riskEl || !corrEl) return;

    const rec = data.recommendation || {};
    const life = data.lifecycle || {};
    const risk = data.risk_layer || {};
    const cp = data.correlation_profile || {};

    // 1. Recommendation Quality Card
    const tier = String(rec.tier || 'C').toUpperCase();
    const actCode = String(rec.action_code || 'shadow_watch');
    const actTone = actCode === 'deploy_candidate'
      ? 'pill-gain'
      : (actCode === 'orthogonalize_first' ? 'pill-warn' : (actCode === 'reject_noise' ? 'pill-loss' : 'pill-info'));
    const recSummary = _L(rec.summary_cn || '', rec.summary_en || '');
    recEl.innerHTML =
      `<div class="ros-diag4-head">` +
      `  <div class="ros-diag4-title-wrap">` +
      `    <span class="ros-tier-badge tier-${_esc(tier.toLowerCase())}">${_esc(tier)}</span>` +
      `    <div>` +
      `      <h3>${_esc(_L('推荐质量总评', 'Recommendation Quality'))}</h3>` +
      `      <span class="ros-card-sub">${_esc(_L('结合预测力、DSR 置信度、样本外保持与正交度综合定级', 'Composite score weighting predictability, DSR confidence, OOS retention & orthogonality'))}</span>` +
      `    </div>` +
      `  </div>` +
      `  <span class="pill ${actTone}">${_esc(_L(rec.action_label_cn || '纳入观察', rec.action_label_en || 'Shadow Watch'))}</span>` +
      `</div>` +
      `<div class="ros-metrics-grid">` +
      `  <div class="ros-metric-cell"><span>${_esc(_L('综合推荐分', 'Quality Score'))}</span><b class="${Number(rec.quality_score) >= 68 ? 'pos' : ''}">${_fmtNum(rec.quality_score, 1)} / 100</b></div>` +
      `  <div class="ros-metric-cell"><span>${_esc(_L('DSR 置信度', 'DSR Confidence'))}</span><b class="${Number(rec.dsr_proxy_pct) >= 85 ? 'pos' : ''}">${_fmtNum(rec.dsr_proxy_pct, 1)}%</b></div>` +
      `  <div class="ros-metric-cell"><span>${_esc(_L('早期→近端保持', 'IS→OOS Retention'))}</span><b class="${Number(rec.is_oos_retention_pct) >= 60 ? 'pos' : 'neg'}">${_fmtNum(rec.is_oos_retention_pct, 1)}%</b></div>` +
      `  <div class="ros-metric-cell"><span>${_esc(_L('库内正交度', 'Orthogonality'))}</span><b class="${Number(cp.orthogonality_score) >= 35 ? 'pos' : 'neg'}">${_fmtNum(cp.orthogonality_score, 1)} / 100</b></div>` +
      `</div>` +
      `<div class="ros-diag4-note">${_esc(recSummary)}</div>`;

    // 2. Factor Lifecycle Card
    const curStage = String(life.stage || 'incubating');
    const stageSteps = [
      { id: 'incubating', cn: '孵化', en: 'Incubating' },
      { id: 'crowded', cn: '拥挤观察', en: 'Crowded' },
      { id: 'promoted', cn: '核心晋升', en: 'Promoted' },
      { id: 'decaying', cn: '衰减告警', en: 'Decaying' },
      { id: 'retired', cn: '淘汰', en: 'Retired' },
    ];
    const stagePillCls = curStage === 'promoted'
      ? 'pill-gain'
      : (curStage === 'decaying' || curStage === 'retired' ? 'pill-loss' : (curStage === 'crowded' ? 'pill-warn' : 'pill-info'));
    const gates = life.gates || {};
    const gatePill = (ok, lbl) => `<span class="pill ${ok ? 'pill-gain' : 'pill-mute'}">${ok ? '✓' : '·'} ${_esc(lbl)}</span>`;
    lifeEl.innerHTML =
      `<div class="ros-diag4-head">` +
      `  <div>` +
      `    <h3>${_esc(_L('因子生命周期追踪', 'Factor Lifecycle'))}</h3>` +
      `    <span class="ros-card-sub">${_esc(_L('对比前后半段预测力衰减、半衰期与晋升硬门槛', 'Tracks early-vs-recent IC decay, signal half-life & promotion gates'))}</span>` +
      `  </div>` +
      `  <span class="pill ${stagePillCls}">${_esc(_L(life.stage_label_cn || curStage, life.stage_label_en || curStage))}</span>` +
      `</div>` +
      `<div class="ros-lifecycle-steps">` +
      stageSteps.map((st) => `<span class="ros-life-step${st.id === curStage ? ' active tone-' + st.id : ''}">${_esc(_L(st.cn, st.en))}</span>`).join('') +
      `</div>` +
      `<div class="ros-metrics-grid">` +
      `  <div class="ros-metric-cell"><span>${_esc(_L('前半段 RankIC', 'Early RankIC'))}</span><b>${Number(life.early_rank_ic) >= 0 ? '+' : ''}${_fmtNum(life.early_rank_ic, 4)}</b></div>` +
      `  <div class="ros-metric-cell"><span>${_esc(_L('近半段 RankIC', 'Recent RankIC'))}</span><b class="${Number(life.decay_ratio) >= 0.6 ? 'pos' : 'neg'}">${Number(life.recent_rank_ic) >= 0 ? '+' : ''}${_fmtNum(life.recent_rank_ic, 4)}</b></div>` +
      `  <div class="ros-metric-cell"><span>${_esc(_L('衰减保持比', 'Decay Retention'))}</span><b class="${Number(life.decay_ratio) >= 0.6 ? 'pos' : 'neg'}">${_fmtNum(life.decay_ratio, 2)}×</b></div>` +
      `  <div class="ros-metric-cell"><span>${_esc(_L('信号半衰期', 'Signal Half-Life'))}</span><b>${_fmtNum(life.half_life_bars, 1)} ${_esc(_L('根', 'bars'))}</b></div>` +
      `</div>` +
      `<div class="ros-gate-pills">` +
      `  ${gatePill(Boolean(gates.abs_ic_pass), '|RankIC| ≥ 0.03')}` +
      `  ${gatePill(Boolean(gates.neff_t_pass), 'Neff t ≥ 1.6')}` +
      `  ${gatePill(Boolean(gates.decay_pass), _L('保持率 ≥ 0.6', 'Retention ≥ 0.6'))}` +
      `  ${gatePill(Boolean(gates.mono_pass), _L('胜率单调 ≥ 0.6', 'Hit Mono ≥ 0.6'))}` +
      `</div>`;

    // 3. Factor Risk Layer Card
    const rGrade = String(risk.risk_grade || 'medium').toLowerCase();
    const rCls = rGrade === 'low' ? 'pill-gain' : (rGrade === 'high' ? 'pill-loss' : 'pill-warn');
    const rLbl = rGrade === 'low' ? _L('低风险耐受', 'Low Risk') : (rGrade === 'high' ? _L('高摩擦/肥尾警示', 'High Risk') : _L('中等风险', 'Moderate Risk'));
    const worstReg = risk.worst_regime || 'range';
    const worstMeta = ROS_REGIME_COLORS[worstReg] || ROS_REGIME_COLORS.range;
    riskEl.innerHTML =
      `<div class="ros-diag4-head">` +
      `  <div>` +
      `    <h3>${_esc(_L('因子风控层审计', 'Factor Risk Layer'))}</h3>` +
      `    <span class="ros-card-sub">${_esc(_L('换手滑点成本平衡、IC 最大回撤、超额峰度与最弱体制诊断', 'Turnover friction breakeven, max IC drawdown, tail kurtosis & weakest regime'))}</span>` +
      `  </div>` +
      `  <span class="pill ${rCls}">${_esc(rLbl)}</span>` +
      `</div>` +
      `<div class="ros-metrics-grid">` +
      `  <div class="ros-metric-cell"><span>${_esc(_L('估算单期换手', 'Est. Turnover'))}</span><b class="${Number(risk.estimated_turnover_pct) >= 55 ? 'neg' : ''}">${_fmtNum(risk.estimated_turnover_pct, 1)}%</b></div>` +
      `  <div class="ros-metric-cell"><span>${_esc(_L('盈亏平衡摩擦', 'Breakeven Cost'))}</span><b class="${Number(risk.break_even_cost_bps) >= 8 ? 'pos' : ''}">${_fmtNum(risk.break_even_cost_bps, 2)} bps</b></div>` +
      `  <div class="ros-metric-cell"><span>${_esc(_L('累计 IC 最大回撤', 'Max IC Drawdown'))}</span><b class="${Number(risk.max_ic_drawdown) >= 1.2 ? 'neg' : ''}">${_fmtNum(risk.max_ic_drawdown, 3)}</b></div>` +
      `  <div class="ros-metric-cell"><span>${_esc(_L('尾部分布峰度', 'Tail Kurtosis'))}</span><b class="${Number(risk.tail_kurtosis) >= 6 ? 'neg' : ''}">${_fmtNum(risk.tail_kurtosis, 2)}</b></div>` +
      `</div>` +
      `<div class="ros-diag4-note">` +
      `  ${_esc(_L('最弱市场体制', 'Weakest Regime'))}: <b>${_esc(_L(worstMeta.labelCn, worstMeta.labelEn))} (${Number(risk.worst_regime_ic) >= 0 ? '+' : ''}${_fmtNum(risk.worst_regime_ic, 3)})</b> · ${_esc(_L(risk.risk_note_cn || '', risk.risk_note_en || ''))}` +
      `</div>`;

    // 4. Library Correlation & Orthogonality Card
    const peers = Array.isArray(cp.peers) ? cp.peers : [];
    const redCls = cp.is_redundant ? 'pill-loss' : 'pill-gain';
    const redLbl = cp.is_redundant
      ? _L(`高相关冗余 (|r|=${_fmtNum(cp.max_abs_corr, 2)})`, `Collinear (|r|=${_fmtNum(cp.max_abs_corr, 2)})`)
      : _L(`正交独立 (|r|max=${_fmtNum(cp.max_abs_corr, 2)})`, `Orthogonal (|r|max=${_fmtNum(cp.max_abs_corr, 2)})`);
    const peersHtml = peers.length
      ? peers.slice(0, 4).map((p) => {
          const cVal = Number(p.corr || 0);
          const absW = Math.min(100, Math.round(Math.abs(cVal) * 100));
          const tone = Math.abs(cVal) >= 0.7 ? 'tone-loss' : (cVal >= 0 ? 'tone-info' : 'tone-gain');
          return `
            <div class="ros-peer-row" title="${_esc(p.formula)}">
              <span class="ros-peer-name">${_esc(_L(p.name_cn, p.name_en))}</span>
              <span class="ros-peer-track"><i class="${tone}" style="width:${absW}%"></i></span>
              <b class="ros-peer-val ${Math.abs(cVal) >= 0.7 ? 'neg' : ''}">${cVal >= 0 ? '+' : ''}${cVal.toFixed(2)}</b>
            </div>`;
        }).join('')
      : `<div class="empty">${_esc(_L('暂无可对比预置因子', 'No preset peer correlations available'))}</div>`;
    corrEl.innerHTML =
      `<div class="ros-diag4-head">` +
      `  <div>` +
      `    <h3>${_esc(_L('库内相关性与正交度', 'Library Correlation & Orthogonality'))}</h3>` +
      `    <span class="ros-card-sub">${_esc(_L('实时对照内置经典因子库，自动识别换皮共线因子', 'Spearman overlap vs built-in preset pool (flags |r| ≥ 0.70 duplicates)'))}</span>` +
      `  </div>` +
      `  <span class="pill ${redCls}">${_esc(redLbl)}</span>` +
      `</div>` +
      `<div class="ros-peer-list">${peersHtml}</div>`;
  }

  function _buildCompassRadarSvg(axes) {
    if (!axes.length) return '';
    const cx = 135, cy = 112, R = 76;
    const k = axes.length;
    const pt = (idx, ratio) => {
      const ang = -Math.PI / 2 + (idx * 2 * Math.PI) / k;
      return [cx + R * ratio * Math.cos(ang), cy + R * ratio * Math.sin(ang)];
    };
    const rings = [0.25, 0.5, 0.75, 1.0]
      .map((r) => {
        const pts = axes.map((_, i) => pt(i, r).map((v) => v.toFixed(1)).join(',')).join(' ');
        return `<polygon points="${pts}" fill="none" stroke="var(--border-strong)" stroke-width="1" stroke-dasharray="${r < 1 ? '2,2' : ''}"/>`;
      })
      .join('');
    const spokes = axes
      .map((ax, i) => {
        const [x2, y2] = pt(i, 1.0);
        const [lx, ly] = pt(i, 1.24);
        const anchor = lx < cx - 8 ? 'end' : (lx > cx + 8 ? 'start' : 'middle');
        return (
          `<line x1="${cx}" y1="${cy}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="var(--border)" stroke-width="1"/>` +
          `<text x="${lx.toFixed(1)}" y="${(ly + 3).toFixed(1)}" text-anchor="${anchor}" fill="var(--muted)" font-size="10.5">${_esc(_L(ax.label_cn, ax.label_en))}</text>`
        );
      })
      .join('');
    const polyPts = axes
      .map((ax, i) => pt(i, Math.max(0.06, Math.min(1.0, Number(ax.score || 0) / 100.0))).map((v) => v.toFixed(1)).join(','))
      .join(' ');
    const dots = axes
      .map((ax, i) => {
        const [x, y] = pt(i, Math.max(0.06, Math.min(1.0, Number(ax.score || 0) / 100.0)));
        return `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.2" fill="var(--brand)"/>`;
      })
      .join('');
    return (
      `<svg viewBox="0 0 270 226" class="ros-compass-svg" role="img" aria-label="Result Compass">` +
      rings +
      spokes +
      `<polygon points="${polyPts}" fill="rgba(59,130,246,0.22)" stroke="var(--brand)" stroke-width="2"/>` +
      dots +
      `</svg>`
    );
  }

  function _drawRollingIcCanvas(series) {
    const canvas = $('rosRollingIcCanvas');
    const setup = _setupCanvas(canvas, 210);
    if (!setup || !series.length) return;
    const { ctx, w, h } = setup;
    const isLight = _isLight();
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = isLight ? '#fcfdff' : '#0b0f17';
    ctx.fillRect(0, 0, w, h);

    const padL = 44, padR = 46, padT = 18, padB = 22;
    const pw = w - padL - padR, ph = h - padT - padB;
    const rics = series.map((s) => Number(s.rank_ic || 0));
    const cums = series.map((s) => Number(s.cum_rank_ic || 0));
    const maxAbs = Math.max(0.15, ...rics.map(Math.abs));
    const cumMin = Math.min(...cums, 0);
    const cumMax = Math.max(...cums, 0.1);
    const xOf = (i) => padL + (i / Math.max(1, series.length - 1)) * pw;
    const yRic = (v) => padT + ((maxAbs - v) / (2 * maxAbs)) * ph;
    const yCum = (v) => padT + ((cumMax - v) / Math.max(1e-4, cumMax - cumMin)) * ph;
    const y0 = yRic(0);

    // 0 轴
    ctx.strokeStyle = isLight ? 'rgba(15,23,42,0.18)' : 'rgba(148,163,184,0.22)';
    ctx.beginPath();
    ctx.moveTo(padL, y0);
    ctx.lineTo(w - padR, y0);
    ctx.stroke();

    // Rolling RankIC 柱体（绿正红负）
    const bw = Math.max(1.5, pw / series.length * 0.72);
    series.forEach((s, i) => {
      const x = xOf(i);
      const y = yRic(Number(s.rank_ic || 0));
      ctx.fillStyle = s.rank_ic >= 0 ? 'rgba(16,185,129,0.55)' : 'rgba(244,63,94,0.55)';
      ctx.fillRect(x - bw / 2, Math.min(y, y0), bw, Math.max(1, Math.abs(y - y0)));
    });

    // 累积 RankIC 曲线（蓝线）
    ctx.strokeStyle = '#3b82f6';
    ctx.lineWidth = 2;
    ctx.beginPath();
    series.forEach((s, i) => {
      const x = xOf(i), y = yCum(Number(s.cum_rank_ic || 0));
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    ctx.font = '10px ui-monospace, Consolas, monospace';
    ctx.fillStyle = isLight ? '#64748b' : '#94a3b8';
    ctx.textAlign = 'right';
    ctx.fillText('+' + maxAbs.toFixed(2), padL - 5, padT + 8);
    ctx.fillText('0.00', padL - 5, y0 + 3);
    ctx.fillText('-' + maxAbs.toFixed(2), padL - 5, h - padB);
    ctx.textAlign = 'left';
    ctx.fillStyle = '#3b82f6';
    ctx.fillText('Cum ' + cumMax.toFixed(1), w - padR + 4, padT + 8);
    ctx.fillText('Cum ' + cumMin.toFixed(1), w - padR + 4, h - padB);
  }

  function _drawQuantileCanvas(quantiles) {
    const canvas = $('rosQuantileCanvas');
    const setup = _setupCanvas(canvas, 210);
    if (!setup || !quantiles.length) return;
    const { ctx, w, h } = setup;
    const isLight = _isLight();
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = isLight ? '#fcfdff' : '#0b0f17';
    ctx.fillRect(0, 0, w, h);

    const padL = 44, padR = 46, padT = 26, padB = 28;
    const pw = w - padL - padR, ph = h - padT - padB;
    const vals = quantiles.map((q) => Number(q.mean_ret_bps || 0));
    const maxAbs = Math.max(4, ...vals.map(Math.abs)) * 1.18;
    const yOf = (v) => padT + ((maxAbs - v) / (2 * maxAbs)) * ph;
    const y0 = yOf(0);

    // 右轴：上涨概率 %（范围自适应居中于 50%）
    const hits = quantiles.map((q) => Number(q.win_rate_pct || 50));
    const hitSpan = Math.max(12, ...hits.map((x) => Math.abs(x - 50))) * 1.2;
    const hitLo = Math.max(0, 50 - hitSpan), hitHi = Math.min(100, 50 + hitSpan);
    const yHit = (p) => padT + ((hitHi - p) / Math.max(1, hitHi - hitLo)) * ph;

    ctx.strokeStyle = isLight ? 'rgba(15,23,42,0.18)' : 'rgba(148,163,184,0.22)';
    ctx.beginPath();
    ctx.moveTo(padL, y0);
    ctx.lineTo(w - padR, y0);
    ctx.stroke();

    const step = pw / quantiles.length;
    const bw = Math.min(46, step * 0.52);
    const hitPts = [];
    quantiles.forEach((q, i) => {
      const cx = padL + (i + 0.5) * step;
      const v = Number(q.mean_ret_bps || 0);
      const y = yOf(v);
      ctx.fillStyle = v >= 0 ? 'rgba(16,185,129,0.72)' : 'rgba(244,63,94,0.72)';
      ctx.fillRect(cx - bw / 2, Math.min(y, y0), bw, Math.max(2, Math.abs(y - y0)));

      ctx.font = 'bold 9.5px ui-monospace, Consolas, monospace';
      ctx.textAlign = 'center';
      ctx.fillStyle = v >= 0 ? '#059669' : '#e11d48';
      const bpY = v >= 0 ? Math.min(y0 - 4, y - 4) : Math.min(h - padB - 2, y + 11);
      ctx.fillText((v >= 0 ? '+' : '') + v.toFixed(1) + 'bp', cx, bpY);

      ctx.font = '10.5px ui-monospace, Consolas, monospace';
      ctx.fillStyle = isLight ? '#475569' : '#cbd5e1';
      ctx.fillText(q.bucket, cx, h - 10);

      const hp = Number(q.win_rate_pct || 50);
      hitPts.push({ x: cx, y: yHit(hp), pct: hp, bpY: bpY });
    });

    // 叠加橙色上涨概率折线（验证 Q1 -> Q5 上涨概率单调递增）
    if (hitPts.length >= 2) {
      ctx.strokeStyle = '#f59e0b';
      ctx.lineWidth = 2.1;
      ctx.beginPath();
      hitPts.forEach((pt, idx) => {
        if (idx === 0) ctx.moveTo(pt.x, pt.y);
        else ctx.lineTo(pt.x, pt.y);
      });
      ctx.stroke();

      hitPts.forEach((pt) => {
        ctx.fillStyle = '#f59e0b';
        ctx.beginPath();
        ctx.arc(pt.x, pt.y, 3.6, 0, Math.PI * 2);
        ctx.fill();
        ctx.font = 'bold 9.5px ui-monospace, Consolas, monospace';
        ctx.textAlign = 'center';
        let lblY = Math.max(padT + 11, pt.y - 8);
        if (Math.abs(lblY - pt.bpY) < 12) {
          lblY = pt.y + 15;
        }
        ctx.fillText(pt.pct.toFixed(1) + '%', pt.x, lblY);
      });
    }

    ctx.textAlign = 'right';
    ctx.fillStyle = isLight ? '#64748b' : '#94a3b8';
    ctx.font = '10px ui-monospace, Consolas, monospace';
    ctx.fillText('+' + maxAbs.toFixed(0) + 'bp', padL - 5, padT + 8);
    ctx.fillText('-' + maxAbs.toFixed(0) + 'bp', padL - 5, h - padB);
    ctx.textAlign = 'left';
    ctx.fillStyle = '#f59e0b';
    ctx.fillText(hitHi.toFixed(0) + '%', w - padR + 5, padT + 8);
    ctx.fillText(hitLo.toFixed(0) + '%', w - padR + 5, h - padB);
    ctx.fillText(_L('● 橙线=上涨概率%', '● Orange = Up Hit-Rate %'), padL + 4, 14);
  }

  function renderRosFactorTree(data) {
    const sumEl = $('rosFactorTreeSummary');
    const noteEl = $('rosFactorTreeNote');
    const tblEl = $('rosFactorTreeTable');
    if (!data || !data.ok) {
      if (sumEl) sumEl.replaceChildren();
      if (noteEl) noteEl.style.display = 'none';
      if (tblEl) tblEl.innerHTML = `<div class="empty">${_esc((data && data.error) || _L('因子库树模型评估失败', 'Factor-library tree evaluation failed'))}</div>`;
      return;
    }
    if (sumEl) {
      const gain = Number(data.nonlinear_gain || 0);
      const cards = [
        { k: _L('树模型组合 OOS RankIC', 'Tree Combo OOS RankIC'), v: (data.tree_combo_oos_rank_ic >= 0 ? '+' : '') + _fmtNum(data.tree_combo_oos_rank_ic, 4), cls: Math.abs(data.tree_combo_oos_rank_ic) >= 0.04 ? 'pos' : '' },
        { k: _L('最强单因子 |RankIC|', 'Best Single |RankIC|'), v: _fmtNum(data.best_single_factor_abs_ic, 4), cls: '' },
        { k: _L('非线性组合增益 ΔIC', 'Nonlinear Gain ΔIC'), v: (gain >= 0 ? '+' : '') + _fmtNum(gain, 4), cls: gain > 0 ? 'pos' : 'neg' },
        { k: _L('防泄漏切分契约', 'Leak-Free Split Contract'), v: `${data.folds} ${_L('折', 'folds')} · Embargo ${data.embargo_bars} bars`, cls: '' },
      ];
      sumEl.innerHTML = cards
        .map((c) => `<div class="ros-metric-cell"><span>${_esc(c.k)}</span><b class="${c.cls}">${_esc(c.v)}</b></div>`)
        .join('');
    }
    const noteTxt = _L(
      data.note_cn || '',
      data.note_en || 'Evaluated via walk-forward TimeSeriesSplit with Embargo buffer; permutation ΔRankIC measures marginal out-of-sample contribution.'
    );
    if (noteEl) {
      if (noteTxt) {
        noteEl.textContent = noteTxt;
        noteEl.style.display = 'block';
      } else {
        noteEl.style.display = 'none';
      }
    }
    if (tblEl) {
      const rows = data.ranking || [];
      let html = `<table class="ros-split-table"><thead><tr><th>${_L('候选因子', 'Candidate Factor')}</th><th>${_L('树置换边际贡献 (ΔRankIC)', 'Tree Perm Importance (ΔRankIC)')}</th><th>${_L('单因子 OOS RankIC', 'Single OOS RankIC')}</th><th>${_L('正贡献折数', 'Positive Folds')}</th><th>${_L('一键载入体检', 'Load to Lab')}</th></tr></thead><tbody>`;
      rows.forEach((r) => {
        const imp = Number(r.tree_perm_importance || 0);
        const sic = Number(r.single_oos_rank_ic || 0);
        const fName = _resolvePresetName(r.formula, r.name);
        html += `<tr>` +
          `<td><b>${_esc(fName)}</b><br><code class="ros-inline-code">${_esc(r.formula)}</code></td>` +
          `<td class="${imp > 0 ? 'pos' : 'neg'}">${imp >= 0 ? '+' : ''}${_fmtNum(imp, 4)}</td>` +
          `<td class="${sic >= 0 ? 'pos' : 'neg'}">${sic >= 0 ? '+' : ''}${_fmtNum(sic, 4)}</td>` +
          `<td>${r.positive_folds} / ${r.total_folds}</td>` +
          `<td><button type="button" class="btn btn-sm" data-ros-action="apply-preset" data-formula="${_esc(r.formula)}">${_L('载入公式', 'Load Formula')}</button></td>` +
          `</tr>`;
      });
      html += `</tbody></table>`;
      tblEl.innerHTML = html;
    }
  }

  function _drawDiagnosticTripleCanvas(series) {
    const canvas = $('rosTripleDiagCanvas');
    const setup = _setupCanvas(canvas, 270);
    if (!setup || !series.length) return;
    const { ctx, w, h } = setup;
    const isLight = _isLight();
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = isLight ? '#fcfdff' : '#0b0f17';
    ctx.fillRect(0, 0, w, h);

    const padL = 54, padR = 14, padT = 14, padB = 18;
    const pw = w - padL - padR;
    const totalH = h - padT - padB;
    const h1 = Math.floor(totalH * 0.42);
    const h2 = Math.floor(totalH * 0.28);
    const h3 = totalH - h1 - h2 - 14;
    const t1 = padT;
    const t2 = t1 + h1 + 7;
    const t3 = t2 + h2 + 7;
    const xOf = (i) => padL + (i / Math.max(1, series.length - 1)) * pw;

    // 1. 价格 + HMM Regime 背景色带
    const closes = series.map((s) => Number(s.c || 0));
    const pMin = Math.min(...closes), pMax = Math.max(...closes);
    const yP = (v) => t1 + ((pMax - v) / Math.max(1e-6, pMax - pMin)) * h1;
    const stepX = pw / Math.max(1, series.length - 1);
    series.forEach((s, i) => {
      const m = ROS_REGIME_COLORS[s.regime] || ROS_REGIME_COLORS.range;
      ctx.fillStyle = isLight ? m.fillLight : m.fillDark;
      ctx.fillRect(xOf(i) - stepX / 2, t1, stepX + 0.6, h1);
    });
    ctx.strokeStyle = isLight ? '#0f172a' : '#e2e8f0';
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    series.forEach((s, i) => {
      const x = xOf(i), y = yP(Number(s.c || 0));
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // 2. Factor Z-Score
    const yZ = (v) => t2 + ((3.5 - Math.max(-3.5, Math.min(3.5, v))) / 7.0) * h2;
    ctx.strokeStyle = isLight ? 'rgba(15,23,42,0.12)' : 'rgba(148,163,184,0.16)';
    ctx.beginPath();
    ctx.moveTo(padL, yZ(0));
    ctx.lineTo(w - padR, yZ(0));
    ctx.stroke();
    ctx.strokeStyle = '#3b82f6';
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    let zStarted = false;
    series.forEach((s, i) => {
      if (s.factor_z == null) return;
      const x = xOf(i), y = yZ(Number(s.factor_z));
      if (!zStarted) { ctx.moveTo(x, y); zStarted = true; }
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // 3. Future Return bps
    const rets = series.map((s) => (s.fwd_ret_bps == null ? 0 : Number(s.fwd_ret_bps)));
    const rMax = Math.max(15, ...rets.map(Math.abs));
    const yR = (v) => t3 + ((rMax - v) / (2 * rMax)) * h3;
    const yR0 = yR(0);
    series.forEach((s, i) => {
      if (s.fwd_ret_bps == null) return;
      const v = Number(s.fwd_ret_bps);
      const y = yR(v);
      ctx.fillStyle = v >= 0 ? 'rgba(16,185,129,0.68)' : 'rgba(244,63,94,0.68)';
      ctx.fillRect(xOf(i) - Math.max(1, stepX * 0.38), Math.min(y, yR0), Math.max(1.5, stepX * 0.76), Math.max(1, Math.abs(y - yR0)));
    });

    ctx.font = '10px ui-monospace, Consolas, monospace';
    ctx.fillStyle = isLight ? '#64748b' : '#94a3b8';
    ctx.textAlign = 'right';
    ctx.fillText('Price', padL - 6, t1 + 12);
    ctx.fillText('Factor Z', padL - 6, t2 + 12);
    ctx.fillText('Fwd bps', padL - 6, t3 + 12);
  }

  function renderRosCorrelationMatrix(data) {
    const box = $('rosCorrMatrixBox');
    const alerts = $('rosCorrAlerts');
    if (!box) return;
    if (!data || !data.ok) {
      box.innerHTML = `<div class="empty">${_esc((data && data.error) || _L('请至少输入 2 条有效因子公式', 'Enter at least 2 valid factor formulas'))}</div>`;
      if (alerts) alerts.replaceChildren();
      return;
    }
    const factors = data.factors || [];
    const mat = data.matrix || [];
    const n = factors.length;

    const cellColor = (val) => {
      const v = Math.max(-1, Math.min(1, Number(val || 0)));
      const a = Math.min(0.85, 0.10 + Math.abs(v) * 0.75);
      return v >= 0 ? `rgba(239, 68, 68, ${a.toFixed(2)})` : `rgba(37, 99, 235, ${a.toFixed(2)})`;
    };

    let html = `<table class="ros-corr-table"><thead><tr><th></th>`;
    factors.forEach((f, i) => {
      html += `<th title="${_esc(f.formula)}">F${i + 1}</th>`;
    });
    html += `</tr></thead><tbody>`;
    for (let i = 0; i < n; i++) {
      html += `<tr><td class="ros-corr-label" title="${_esc(factors[i].formula)}"><b>F${i + 1}</b> ${_esc(factors[i].name)}</td>`;
      const rowArr = Array.isArray(mat[i]) ? mat[i] : [];
      for (let j = 0; j < n; j++) {
        const rawVal = rowArr[j];
        const val = (rawVal === null || rawVal === undefined || rawVal === '') ? NaN : Number(rawVal);
        const hasVal = Number.isFinite(val);
        const txtCol = hasVal && Math.abs(val) >= 0.45 ? '#ffffff' : 'var(--ink)';
        const ring = (i !== j && hasVal && Math.abs(val) >= (data.redundancy_threshold || 0.7)) ? ' is-redundant' : '';
        const bgCol = hasVal ? cellColor(val) : 'var(--sub-bg)';
        const valTxt = hasVal ? val.toFixed(3) : '--';
        html += `<td class="ros-corr-cell${ring}" style="background:${bgCol};color:${txtCol}" title="${_esc(factors[i].formula)} vs ${_esc(factors[j].formula)}: ${_esc(valTxt)}">${valTxt}</td>`;
      }
      html += `</tr>`;
    }
    html += `</tbody></table>`;
    box.innerHTML = html;

    if (alerts) {
      const red = data.redundant_pairs || [];
      const orth = data.orthogonal_pairs || [];
      const warnIco = '<span class="ros-flat-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M1 21h22L12 2 1 21zm12-3h-2v-2h2v2zm0-4h-2v-4h2v4z"/></svg></span>';
      const redHtml = red.length
        ? red.map((p) => `<div class="ros-alert-line is-red">${warnIco}${_L('冗余告警', 'Redundant')}: <code>${_esc(p.a_name)}</code> ↔ <code>${_esc(p.b_name)}</code> (r = <b>${_fmtNum(p.corr, 3)}</b>) — ${_L('建议仅保留其一', 'Keep only one')}</div>`).join('')
        : `<div class="ros-alert-line is-ok">✓ ${_L('未发现高相关冗余对 (|r| < 0.70)', 'No high-collinearity redundant pairs (|r| < 0.70)')}</div>`;
      const orthHtml = orth.slice(0, 3)
        .map((p) => `<div class="ros-alert-line is-orth">◎ ${_L('正交低相关候选', 'Orthogonal Pair')}: <code>${_esc(p.a_name)}</code> ↔ <code>${_esc(p.b_name)}</code> (r = <b>${_fmtNum(p.corr, 3)}</b>)</div>`)
        .join('');
      alerts.innerHTML = redHtml + orthHtml;
    }
  }

  function renderRosSavedRuns() {
    const wrap = $('rosSavedRunsList');
    if (!wrap) return;
    const runs = _ROS.savedRuns || [];
    if (!runs.length) {
      wrap.innerHTML = `<div class="empty">${_L('暂无已保存的因子检验记录；点击「保存到 Saved Runs」沉淀高分因子。', 'No saved factor runs yet.')}</div>`;
      return;
    }
    const activeId = _ROS.activeSavedRunId || '';
    const busyMap = _ROS.savedRunBusy || {};
    wrap.innerHTML = runs
      .map((r) => {
        const m = r.metrics || {};
        const vCls = r.verdict === 'strong' ? 'is-strong' : (r.verdict === 'moderate' ? 'is-mod' : 'is-weak');
        const rid = String(r.run_id || '');
        const isActive = Boolean(activeId && rid === activeId);
        const busyMode = busyMap[rid] || '';
        const isLoading = busyMode === 'load';
        const isDeleting = busyMode === 'delete';
        const rowCls = `ros-saved-row${isActive ? ' is-active' : ''}${isDeleting ? ' is-deleting' : ''}`;
        const activeTag = isActive
          ? `<span class="ros-saved-active-tag">${_L('当前回看', 'Loaded')}</span>`
          : '';
        const loadTxt = isLoading ? _L('回看中…', 'Loading…') : _L('回看', 'Load');
        const delTxt = isDeleting ? _L('删除中…', 'Deleting…') : _L('删除', 'Del');
        return (
          `<div class="${rowCls}" data-run-id="${_esc(rid)}">` +
          `<div class="ros-saved-main">` +
          `<div class="ros-saved-head">` +
          `<span class="ros-verdict-pill ${vCls}">${_fmtNum(r.compass_score, 1)}</span>` +
          `<b>${_esc(r.name || r.formula)}</b>` +
          activeTag +
          `<span class="ros-saved-meta">${_esc(r.symbol)} · ${_esc(r.interval)} · H=${r.forward_horizon}</span>` +
          `</div>` +
          `<code class="ros-saved-code">${_esc(r.formula)}</code>` +
          `<div class="ros-saved-kpis">RankIC: <b>${_fmtNum(m.rank_ic, 4)}</b> · RankICIR: <b>${_fmtNum(m.rank_icir, 3)}</b> · Sign: <b>${_fmtNum(m.sign_agreement_pct, 1)}%</b></div>` +
          `</div>` +
          `<div class="ros-saved-acts">` +
          `<button type="button" class="btn btn-sm ros-saved-load-btn${isLoading ? ' is-busy' : ''}" data-ros-action="load-saved-run" data-run-id="${_esc(rid)}" title="${_esc(_L('加载该因子配置并立即复现检验结果', 'Load this saved factor and reproduce evaluation'))}"${busyMode ? ' disabled' : ''}>${loadTxt}</button>` +
          `<button type="button" class="btn btn-sm btn-ghost ros-saved-del-btn${isDeleting ? ' is-busy' : ''}" data-ros-action="delete-saved-run" data-run-id="${_esc(rid)}" title="${_esc(_L('从档案库永久移除该因子记录', 'Delete this saved factor run'))}"${busyMode ? ' disabled' : ''}>${delTxt}</button>` +
          `</div>` +
          `</div>`
        );
      })
      .join('');
  }

  /* ==================== 渲染器 4：HMM 4-State Regime (Android 16 Material You Expressive) ==================== */
  function renderRosRegime(data) {
    const cardsEl = $('rosRegimeCards');
    const transEl = $('rosRegimeTransBox');
    const splitEl = $('rosRegimeSplitTable');
    if (!data || !data.ok) {
      if (cardsEl) cardsEl.innerHTML = `<div class="empty">${_esc((data && data.error) || _L('HMM 体制识别失败', 'HMM regime clustering failed'))}</div>`;
      return;
    }

    if (cardsEl && Array.isArray(data.regime_stats)) {
      cardsEl.innerHTML = data.regime_stats
        .map((st) => {
          const isCur = st.regime === data.current_regime;
          const shareVal = Math.max(0, Math.min(100, Number(st.share_pct || 0)));
          const badgeHtml = isCur
            ? `<span class="ros-m3-now-pill">${_L('当前体制', 'ACTIVE')} · ${Math.round((data.current_prob || 0) * 100)}%</span>`
            : `<span class="ros-m3-rc-share">${_fmtNum(shareVal, 1)}%</span>`;
          return (
            `<div class="ros-m3-rc-card${isCur ? ' is-current' : ''}">` +
              `<div class="ros-m3-rc-top">` +
                `<div class="ros-m3-rc-title-wrap">` +
                  `<span class="ros-m3-rc-dot" style="background:${_safeColor(st.color)}"></span>` +
                  `<span class="ros-m3-rc-name">${_esc(_L(st.label_cn, st.label_en))}</span>` +
                `</div>` +
                badgeHtml +
              `</div>` +
              `<div class="ros-m3-rc-bar-track"><div class="ros-m3-rc-bar-fill" style="width:${shareVal.toFixed(1)}%;background:${_safeColor(st.color)}"></div></div>` +
              `<div class="ros-m3-rc-metrics">` +
                `<div class="ros-m3-rc-kv"><span>${_L('段数 / 占比', 'Segments')}</span><b>${st.segment_count} ${_L('段', 'segs')} · ${_fmtNum(shareVal, 1)}%</b></div>` +
                `<div class="ros-m3-rc-kv"><span>${_L('平均持续', 'Avg Dur')}</span><b>${_fmtNum(st.avg_duration_bars, 1)} bars</b></div>` +
                `<div class="ros-m3-rc-kv"><span>${_L('均根收益', 'Mean Bar')}</span><b class="${Number(st.mean_bar_ret_bps) >= 0 ? 'pos' : 'neg'}">${Number(st.mean_bar_ret_bps) >= 0 ? '+' : ''}${_fmtNum(st.mean_bar_ret_bps, 2)} bp</b></div>` +
                `<div class="ros-m3-rc-kv"><span>${_L('年化波动', 'Ann Vol')}</span><b>${_fmtNum(st.ann_vol_pct, 1)}%</b></div>` +
              `</div>` +
            `</div>`
          );
        })
        .join('');
    }

    _drawRegimeCandlesCanvas(data);

    // 左下：Material You 无边框圆角热力方块矩阵（彻底告别荧光蓝直角旧表）
    if (transEl && data.transition_matrix && Array.isArray(data.transition_matrix.matrix)) {
      const lbls = data.transition_matrix.labels || [];
      const mat = data.transition_matrix.matrix;
      const colCnt = lbls.length;
      let cellsHtml = `<div class="ros-m3-hm-corner">From → To</div>`;
      lbls.forEach((l) => {
        const meta = ROS_REGIME_COLORS[l] || ROS_REGIME_COLORS.range;
        cellsHtml += `<div class="ros-m3-hm-col-hd"><span class="ros-m3-rc-dot" style="background:${meta.stroke}"></span><span>${_esc(_L(meta.labelCn, meta.labelEn))}</span></div>`;
      });
      let bestStick = { lbl: '--', p: -1 };
      let worstStick = { lbl: '--', p: 2 };
      let nextJump = { fromLbl: '--', toLbl: '--', p: -1 };
      lbls.forEach((rl, i) => {
        const meta = ROS_REGIME_COLORS[rl] || ROS_REGIME_COLORS.range;
        const rowName = _L(meta.labelCn, meta.labelEn);
        cellsHtml += `<div class="ros-m3-hm-row-hd"><span class="ros-m3-rc-dot" style="background:${meta.stroke}"></span><span>${_esc(rowName)}</span></div>`;
        (mat[i] || []).forEach((p, j) => {
          const val = Number(p || 0);
          const pctStr = (val * 100).toFixed(1) + '%';
          const levelCls = val >= 0.65 ? 'is-hi' : (val >= 0.20 ? 'is-mid' : (val >= 0.05 ? 'is-low' : 'is-min'));
          const diagCls = i === j ? ' is-diag' : '';
          cellsHtml += `<div class="ros-m3-hm-cell ${levelCls}${diagCls}" title="${_esc(rowName)} → ${pctStr}">${pctStr}</div>`;
          if (i === j) {
            if (val > bestStick.p) bestStick = { lbl: rowName, p: val };
            if (val < worstStick.p) worstStick = { lbl: rowName, p: val };
          } else if (rl === data.current_regime && val > nextJump.p) {
            const toMeta = ROS_REGIME_COLORS[lbls[j]] || ROS_REGIME_COLORS.range;
            nextJump = { fromLbl: rowName, toLbl: _L(toMeta.labelCn, toMeta.labelEn), p: val };
          }
        });
      });
      const hmInsightsHtml =
        `<div class="ros-m3-hm-insights">` +
          `<div class="ros-m3-hm-ins"><span>${_esc(_L('最稳态体制', 'MOST PERSISTENT'))}</span><b>${_esc(bestStick.lbl)} · ${(Math.max(0, bestStick.p) * 100).toFixed(1)}%</b></div>` +
          `<div class="ros-m3-hm-ins"><span>${_esc(_L('最易变盘体制', 'MOST FRAGILE'))}</span><b>${_esc(worstStick.lbl)} · ${(Math.min(1, worstStick.p) * 100).toFixed(1)}%</b></div>` +
          `<div class="ros-m3-hm-ins"><span>${_esc(_L('当前体制最可能下一跳', 'LIKELY NEXT SHIFT'))}</span><b>${nextJump.p >= 0 ? `${_esc(nextJump.toLbl)} (${(nextJump.p * 100).toFixed(1)}%)` : '--'}</b></div>` +
        `</div>`;
      transEl.innerHTML =
        `<div class="ros-m3-heatmap" style="grid-template-columns:minmax(96px,1.15fr) repeat(${colCnt},minmax(0,1fr));">${cellsHtml}</div>` +
        hmInsightsHtml;
    }

    // 右下：Android 16 M3 分组圆角行卡盈亏拆账
    if (splitEl) {
      const strat = data.strategy_breakdown || [];
      const bh = data.buy_hold_breakdown || [];
      const rows = strat.length ? strat : bh;
      const titleTag = strat.length
        ? _L('当前因子高保真策略 · 分体制拆账', 'Current Factor Strategy · By Regime')
        : _L('标的基准 Buy & Hold · 分体制拆账', 'Buy & Hold · By Regime');
      const headerHtml =
        `<div class="ros-m3-split-cap">${_esc(titleTag)}</div>` +
        `<div class="ros-m3-split-hd">` +
          `<span>${_L('市场体制', 'Regime')}</span>` +
          `<span>${_L('累计收益', 'Cum Ret')}</span>` +
          `<span>Sharpe</span>` +
          `<span>MaxDD</span>` +
          `<span>${_L('胜率', 'Win Rate')}</span>` +
        `</div>`;
      const rowsHtml = rows
        .map((r) => {
          const wr = Math.max(0, Math.min(100, Number(r.win_rate_pct || 0)));
          return (
            `<div class="ros-m3-split-row">` +
              `<div class="ros-m3-split-reg">` +
                `<span class="ros-m3-rc-dot" style="background:${_safeColor(r.color)}"></span>` +
                `<div><b>${_esc(_L(r.label_cn, r.label_en))}</b><small>${r.bars} bars · ${_L('活跃', 'act')} ${r.active_bars}</small></div>` +
              `</div>` +
              `<span class="ros-m3-split-num ${Number(r.cum_return_pct) >= 0 ? 'pos' : 'neg'}">${Number(r.cum_return_pct) >= 0 ? '+' : ''}${_fmtNum(r.cum_return_pct, 2)}%</span>` +
              `<span class="ros-m3-split-num ${Number(r.sharpe) >= 0 ? 'pos' : 'neg'}">${_fmtNum(r.sharpe, 2)}</span>` +
              `<span class="ros-m3-split-num neg">-${_fmtNum(r.max_drawdown_pct, 2)}%</span>` +
              `<div class="ros-m3-split-wr"><b>${_fmtNum(wr, 1)}%</b><div class="ros-m3-wr-track"><div class="ros-m3-wr-fill" style="width:${wr.toFixed(1)}%"></div></div></div>` +
            `</div>`
          );
        })
        .join('');
      splitEl.innerHTML = `${headerHtml}<div class="ros-m3-split-list">${rowsHtml}</div>`;
    }
  }

  let _rosRegimeLwc = { chart: null, host: null, tip: null, spec: { enabled: true, bars: [], regimes: [] } };

  function _drawRegimeCandlesLwc(canvas, data) {
    const eng = window.pqChartEngine;
    const LC = window.LightweightCharts;
    if (!eng || !LC || typeof LC.createChart !== 'function' || !canvas || !canvas.parentElement) return false;
    const candles = Array.isArray(data.candles) ? data.candles : [];
    if (!candles.length) return false;
    const parent = canvas.parentElement;
    if (getComputedStyle(parent).position === 'static') parent.style.position = 'relative';
    if (!_rosRegimeLwc.host || !_rosRegimeLwc.host.isConnected) {
      const d = document.createElement('div');
      d.className = 'tv-lwc-host ros-regime-lwc-host';
      parent.insertBefore(d, canvas);
      _rosRegimeLwc.host = d;
      const tip = document.createElement('div');
      tip.className = 'ros-regime-lwc-hud';
      parent.appendChild(tip);
      _rosRegimeLwc.tip = tip;
    }
    canvas.style.display = 'none';
    _rosRegimeLwc.host.style.display = 'block';
    if (_rosRegimeLwc.tip) _rosRegimeLwc.tip.style.display = 'flex';
    const isLight = _isLight();
    const baseOpt = eng.lwcLayoutOptions(isLight);
    if (_rosRegimeLwc.chart) {
      try { _rosRegimeLwc.chart.remove(); } catch (_e) {}
      _rosRegimeLwc.chart = null;
    }
    const { bars, idxMap } = eng.dedupSortedBars(candles);
    if (!bars.length) return false;
    const regimes = new Array(candles.length).fill('range');
    (data.segments || []).forEach((s) => {
      const a = Math.max(0, Number(s.start_idx || 0));
      const b = Math.min(candles.length - 1, Number(s.end_idx || a));
      for (let i = a; i <= b; i++) regimes[i] = s.regime || 'range';
    });
    _rosRegimeLwc.spec = { enabled: true, bars, regimes };
    const chart = LC.createChart(_rosRegimeLwc.host, {
      ...baseOpt,
      autoSize: true,
      handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
      handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
    });
    const cs = chart.addSeries(LC.CandlestickSeries, {
      upColor: isLight ? '#059669' : '#10b981',
      downColor: isLight ? '#e11d48' : '#f43f5e',
      borderUpColor: isLight ? '#059669' : '#10b981',
      borderDownColor: isLight ? '#e11d48' : '#f43f5e',
      wickUpColor: isLight ? '#059669' : '#10b981',
      wickDownColor: isLight ? '#e11d48' : '#f43f5e',
    }, 0);
    cs.attachPrimitive(eng.createHmmPrimitive(() => _rosRegimeLwc.spec));
    cs.setData(bars.map((b) => ({ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close })));
    chart.timeScale().fitContent();
    const nameMap = { trend_up: _L('上升趋势', 'Uptrend'), trend_down: _L('下跌趋势', 'Downtrend'), range: _L('窄幅震荡', 'Range'), high_vol: _L('高波剧震', 'High Vol') };
    const colMap = { trend_up: '#10b981', trend_down: '#f43f5e', range: '#94a3b8', high_vol: '#f59e0b' };
    const updateHud = (origIdx) => {
      if (!_rosRegimeLwc.tip || !candles.length) return;
      const i = Math.max(0, Math.min(candles.length - 1, origIdx));
      const c = candles[i];
      const rk = regimes[i] || 'range';
      _rosRegimeLwc.tip.innerHTML =
        `<span style="color:${colMap[rk] || '#94a3b8'};font-weight:700">${_esc(nameMap[rk] || rk)}</span>` +
        `<span>C <b>${Number(c.c || 0).toFixed(2)}</b></span>` +
        `<span class="muted">${_L('滚轮缩放 · 拖拽查看任意历史区间', 'Scroll to zoom · Drag to pan')}</span>`;
    };
    updateHud(candles.length - 1);
    chart.subscribeCrosshairMove((param) => {
      if (!param || param.time == null) { updateHud(candles.length - 1); return; }
      const oi = idxMap.get(Number(param.time));
      updateHud(oi != null ? oi : (candles.length - 1));
    });
    _rosRegimeLwc.chart = chart;
    return true;
  }

  function _drawRegimeCandlesCanvas(data) {
    const canvas = $('rosRegimeCanvas');
    const eng = window.pqChartEngine;
    const mode = eng ? eng.getEffectiveEngine() : 'canvas';
    if (canvas && mode !== 'canvas' && Array.isArray(data && data.candles) && data.candles.length) {
      if (_drawRegimeCandlesLwc(canvas, data)) return;
      if (eng) eng.ensureLightweight().then((lc) => { if (lc && _ROS.regimeData) _drawRegimeCandlesCanvas(_ROS.regimeData); });
    }
    if (_rosRegimeLwc.chart) {
      try { _rosRegimeLwc.chart.remove(); } catch (_e) {}
      _rosRegimeLwc.chart = null;
    }
    if (_rosRegimeLwc.host) _rosRegimeLwc.host.style.display = 'none';
    if (_rosRegimeLwc.tip) _rosRegimeLwc.tip.style.display = 'none';
    if (canvas) canvas.style.display = 'block';
    const setup = _setupCanvas(canvas, 320);
    if (!setup || !Array.isArray(data.candles) || !data.candles.length) return;
    const { ctx, w, h } = setup;
    const isLight = _isLight();
    const candles = data.candles;
    const segments = data.segments || [];
    const n = candles.length;

    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = isLight ? '#f7f9fd' : '#141c2b';
    ctx.fillRect(0, 0, w, h);

    // 分层布局：上方纯净价格走势区（零花格子遮挡），底部 24px 独立 Android 16 分段圆角体制丝带
    const padL = 16, padR = 66, padT = 28, ribbonH = 14, padB = 34;
    const pw = w - padL - padR;
    const ph = h - padT - padB - ribbonH - 10;
    const ribbonY = padT + ph + 12;

    let lo = Infinity, hi = -Infinity;
    candles.forEach((c) => {
      if (c.l < lo) lo = c.l;
      if (c.h > hi) hi = c.h;
    });
    const span = Math.max(1e-6, hi - lo);
    lo -= span * 0.07;
    hi += span * 0.07;
    const stepX = pw / Math.max(1, n);
    const xOf = (i) => padL + (i + 0.5) * stepX;
    const yOf = (p) => padT + ((hi - p) / (hi - lo)) * ph;

    // 1. 极克制柔和背景微光（opacity <= 0.06，绝不糊住 K 线）+ 底部独立圆角分段体制丝带
    const _roundRect = (x, y, rw, rh, rad) => {
      const r = Math.min(rad, rw / 2, rh / 2);
      ctx.beginPath();
      ctx.moveTo(x + r, y);
      ctx.lineTo(x + rw - r, y);
      ctx.quadraticCurveTo(x + rw, y, x + rw, y + r);
      ctx.lineTo(x + rw, y + rh - r);
      ctx.quadraticCurveTo(x + rw, y + rh, x + rw - r, y + rh);
      ctx.lineTo(x + r, y + rh);
      ctx.quadraticCurveTo(x, y + rh, x, y + rh - r);
      ctx.lineTo(x, y + r);
      ctx.quadraticCurveTo(x, y, x + r, y);
      ctx.closePath();
    };

    const softTone = {
      trend_up: isLight ? 'rgba(16,185,129,0.06)' : 'rgba(52,211,153,0.055)',
      trend_down: isLight ? 'rgba(244,63,94,0.055)' : 'rgba(251,113,133,0.055)',
      range: isLight ? 'rgba(100,116,139,0.04)' : 'rgba(148,163,184,0.035)',
      high_vol: isLight ? 'rgba(245,158,11,0.07)' : 'rgba(251,191,36,0.065)',
    };
    const pillTone = {
      trend_up: isLight ? '#10b981' : '#34d399',
      trend_down: isLight ? '#e11d48' : '#fb7185',
      range: isLight ? '#64748b' : '#94a3b8',
      high_vol: isLight ? '#d97706' : '#fbbf24',
    };

    let lastLabelEndX = -999;
    segments.forEach((seg) => {
      const m = ROS_REGIME_COLORS[seg.regime] || ROS_REGIME_COLORS.range;
      const x1 = padL + seg.start_idx * stepX;
      const x2 = padL + (seg.end_idx + 1) * stepX;
      const sw = Math.max(1.5, x2 - x1);

      // 极淡柔和底色
      ctx.fillStyle = softTone[seg.regime] || softTone.range;
      ctx.fillRect(x1, padT, sw, ph);

      // 底部独立 Android 16 圆角分段体制丝带（留 2px 间隙）
      const segW = Math.max(2, sw - 2);
      ctx.fillStyle = pillTone[seg.regime] || m.stroke;
      _roundRect(x1 + 1, ribbonY, segW, ribbonH, 7);
      ctx.fill();

      // 仅对宽区间在顶部安全留白区绘制防碰撞微型胶囊标签（绝不切顶、绝不重叠）
      if (sw >= 66 && x1 >= lastLabelEndX + 10) {
        const lbl = _L(m.labelCn, m.labelEn);
        ctx.font = '600 10px "SF Pro Text", "Segoe UI", "PingFang SC", sans-serif';
        const tw = ctx.measureText(lbl).width + 14;
        if (x1 + tw <= padL + pw) {
          ctx.fillStyle = isLight ? 'rgba(255,255,255,0.88)' : 'rgba(30,41,59,0.88)';
          _roundRect(x1 + 4, 6, tw, 17, 8.5);
          ctx.fill();
          ctx.fillStyle = pillTone[seg.regime] || m.stroke;
          ctx.textAlign = 'left';
          ctx.fillText(lbl, x1 + 11, 18);
          lastLabelEndX = x1 + tw + 4;
        }
      }
    });

    // 2. 细腻水平参考虚线 & 右侧价格轴
    ctx.save();
    ctx.strokeStyle = isLight ? 'rgba(15,23,42,0.07)' : 'rgba(148,163,184,0.10)';
    ctx.setLineDash([3, 4]);
    ctx.lineWidth = 1;
    ctx.font = '10.5px "SF Pro Display", "Segoe UI", ui-monospace, monospace';
    ctx.fillStyle = isLight ? '#64748b' : '#94a3b8';
    ctx.textAlign = 'left';
    for (let r = 0; r <= 4; r++) {
      const y = padT + (ph * r) / 4;
      const pv = hi - ((hi - lo) * r) / 4;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(padL + pw, y);
      ctx.stroke();
      ctx.fillText(pv.toFixed(pv > 100 ? 1 : 3), w - padR + 8, y + 3.5);
    }
    ctx.restore();

    // 3. 精致现代 K 线蜡烛（清晰高对比、无花背景干扰）
    const bw = Math.max(1.5, Math.min(6.5, stepX * 0.62));
    candles.forEach((c, i) => {
      const x = xOf(i);
      const up = c.c >= c.o;
      const col = up ? (isLight ? '#059669' : '#34d399') : (isLight ? '#e11d48' : '#fb7185');
      ctx.strokeStyle = col;
      ctx.fillStyle = col;
      ctx.lineWidth = 1.05;
      ctx.beginPath();
      ctx.moveTo(x, yOf(c.h));
      ctx.lineTo(x, yOf(c.l));
      ctx.stroke();
      const y1 = yOf(Math.max(c.o, c.c));
      const y2 = yOf(Math.min(c.o, c.c));
      ctx.fillRect(x - bw / 2, y1, bw, Math.max(1.4, y2 - y1));
    });

    // 底部体制丝带右侧说明文字
    ctx.font = '600 9.5px "SF Pro Text", "Segoe UI", "PingFang SC", sans-serif';
    ctx.fillStyle = isLight ? '#64748b' : '#94a3b8';
    ctx.textAlign = 'left';
    ctx.fillText(_L('体制丝带', 'REGIME'), w - padR + 8, ribbonY + 10.5);
  }

  function _ensureSimDateRangeBar() {
    const frictionGrid = $('rosSimFrictionGrid');
    if (!frictionGrid || !frictionGrid.parentNode) return;
    let bar = $('rosSimDateRangeBar');
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'rosSimDateRangeBar';
      bar.className = 'ros-sim-m3-block ros-sim-date-block';
      frictionGrid.parentNode.insertBefore(bar, frictionGrid);
    } else {
      bar.removeAttribute('style');
      bar.className = 'ros-sim-m3-block ros-sim-date-block';
    }
    const avail = _ROS.simAvailRange || {};
    const minD = avail.min_date || '';
    const maxD = avail.max_date || '';
    const availTxt = avail.available && minD && maxD
      ? _L(`可用仓区间 ${minD} ~ ${maxD} · ${avail.total_bars || 0} 根`, `Warehouse ${minD} ~ ${maxD} · ${avail.total_bars || 0} bars`)
      : _L('首次运行回测后自动识别本地仓日期范围', 'Available bounds sync on first run');

    const presets = [
      { id: 'all', cn: '全部区间', en: 'All' },
      { id: '30', cn: '近 30 天', en: '30D' },
      { id: '90', cn: '近 90 天', en: '90D' },
      { id: '180', cn: '近 180 天', en: '180D' },
      { id: '365', cn: '近 1 年', en: '1Y' },
    ];
    const presetBtns = presets.map((p) => {
      const act = _ROS.simPresetDays === p.id ? ' is-active' : '';
      return `<button type="button" class="ros-sim-seg-btn${act}" data-ros-action="sim-date-preset" data-preset="${_esc(p.id)}">${_esc(_L(p.cn, p.en))}</button>`;
    }).join('');

    const calSvg = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="18" rx="4"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>';
    const sTxt = _ROS.simStartDate || _L('仓内最早', 'Earliest');
    const eTxt = _ROS.simEndDate || _L('仓内最新', 'Latest');

    bar.innerHTML =
      `<div class="ros-sim-date-row">` +
        `<div class="ros-sim-date-left">` +
          `<span class="ros-sim-step-num">3</span>` +
          `<div class="ros-sim-date-title-col">` +
            `<div class="ros-sim-step-title">${_esc(_L('选择回测时间窗口', 'Backtest Time Window'))}</div>` +
            `<div id="rosSimAvailDateHint" class="ros-sim-step-sub">${_esc(availTxt)}</div>` +
          `</div>` +
        `</div>` +
        `<div class="ros-sim-seg-group">${presetBtns}</div>` +
        `<div class="ros-sim-date-inputs">` +
          `<input id="rosSimStartDate" type="hidden" value="${_esc(_ROS.simStartDate || '')}">` +
          `<input id="rosSimEndDate" type="hidden" value="${_esc(_ROS.simEndDate || '')}">` +
          `<button type="button" id="btnRosSimStartDate" class="ros-sim-date-pill ros-sim-date-btn${_ROS.simStartDate ? ' has-val' : ''}" data-ros-action="open-date-picker" data-field="start">` +
            `<span class="ros-dp-lbl">${_esc(_L('起', 'From'))}</span>` +
            `<b class="ros-dp-val">${_esc(sTxt)}</b>` +
            `<span class="ros-dp-ico">${calSvg}</span>` +
          `</button>` +
          `<button type="button" id="btnRosSimEndDate" class="ros-sim-date-pill ros-sim-date-btn${_ROS.simEndDate ? ' has-val' : ''}" data-ros-action="open-date-picker" data-field="end">` +
            `<span class="ros-dp-lbl">${_esc(_L('止', 'To'))}</span>` +
            `<b class="ros-dp-val">${_esc(eTxt)}</b>` +
            `<span class="ros-dp-ico">${calSvg}</span>` +
          `</button>` +
        `</div>` +
      `</div>`;
  }

  /* ==================== 自研液态毛玻璃大圆角日期选择器 (零原生 input[type=date]) ==================== */
  const _DP = {
    open: false,
    field: 'start', // 'start' | 'end'
    anchor: null,
    viewYear: 2026,
    viewMonth: 11, // 0..11
    mode: 'day', // 'day' | 'year'
    el: null,
  };

  function _dpFmtYmd(y, m0, d) {
    return `${y}-${String(m0 + 1).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
  }

  function _dpParseYmd(str) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(str || '').trim());
    if (!m) return null;
    return { y: Number(m[1]), m0: Number(m[2]) - 1, d: Number(m[3]) };
  }

  function _dpEnsureEl() {
    if (_DP.el && document.body.contains(_DP.el)) return _DP.el;
    const pop = document.createElement('div');
    pop.id = 'pqRosDatePickerPop';
    pop.className = 'pq-dp-pop';
    pop.setAttribute('role', 'dialog');
    pop.setAttribute('aria-label', _L('选择日期', 'Select Date'));
    pop.addEventListener('mousedown', (ev) => ev.stopPropagation());
    document.body.appendChild(pop);
    _DP.el = pop;
    return pop;
  }

  function _dpPosition() {
    if (!_DP.el || !_DP.anchor) return;
    const rect = _DP.anchor.getBoundingClientRect();
    const popW = 304;
    const popH = 352;
    let left = rect.left + (rect.width - popW) / 2;
    if (left + popW > window.innerWidth - 12) left = window.innerWidth - popW - 12;
    if (left < 12) left = 12;
    let top = rect.bottom + 10;
    if (top + popH > window.innerHeight - 12 && rect.top - popH - 10 > 12) {
      top = rect.top - popH - 10;
    }
    _DP.el.style.left = `${Math.round(left)}px`;
    _DP.el.style.top = `${Math.round(top)}px`;
  }

  function _dpRender() {
    if (!_DP.open) return;
    const pop = _dpEnsureEl();
    const avail = _ROS.simAvailRange || {};
    const minD = String(avail.min_date || '');
    const maxD = String(avail.max_date || '');
    const startD = String(_ROS.simStartDate || '');
    const endD = String(_ROS.simEndDate || '');
    const activeVal = _DP.field === 'start' ? startD : endD;
    const y = _DP.viewYear;
    const m0 = _DP.viewMonth;
    const monthTitle = _L(`${y}年 ${m0 + 1}月`, `${y} · ${['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][m0]}`);
    const fieldBadge = _DP.field === 'start' ? _L('选择开始日期', 'Start Date') : _L('选择结束日期', 'End Date');

    let bodyHtml = '';
    if (_DP.mode === 'year') {
      const minY = minD ? Number(minD.slice(0, 4)) : y - 5;
      const maxY = maxD ? Number(maxD.slice(0, 4)) : y + 1;
      const y0 = Math.min(minY, y - 4);
      const y1 = Math.max(maxY, y + 1);
      const yrs = [];
      for (let yy = y1; yy >= y0; yy--) {
        const isSel = yy === y;
        const outOfRange = (minD && yy < Number(minD.slice(0, 4))) || (maxD && yy > Number(maxD.slice(0, 4)));
        yrs.push(
          `<button type="button" class="pq-dp-yr${isSel ? ' is-sel' : ''}${outOfRange ? ' is-out' : ''}" data-ros-action="dp-pick-year" data-year="${yy}">${yy}</button>`
        );
      }
      const mos = [];
      for (let mm = 0; mm < 12; mm++) {
        mos.push(
          `<button type="button" class="pq-dp-mo${mm === m0 ? ' is-sel' : ''}" data-ros-action="dp-pick-month" data-month="${mm}">${_L(`${mm + 1}月`, ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][mm])}</button>`
        );
      }
      bodyHtml =
        `<div class="pq-dp-ym-sec"><div class="pq-dp-ym-lbl">${_esc(_L('选择年份', 'Year'))}</div><div class="pq-dp-yr-grid">${yrs.join('')}</div></div>` +
        `<div class="pq-dp-ym-sec"><div class="pq-dp-ym-lbl">${_esc(_L('选择月份', 'Month'))}</div><div class="pq-dp-mo-grid">${mos.join('')}</div></div>`;
    } else {
      const wdays = _L('一,二,三,四,五,六,日', 'Mo,Tu,We,Th,Fr,Sa,Su').split(',');
      const firstDow = (new Date(Date.UTC(y, m0, 1)).getUTCDay() + 6) % 7; // 0=Mon..6=Sun
      const daysInCur = new Date(Date.UTC(y, m0 + 1, 0)).getUTCDate();
      const daysInPrev = new Date(Date.UTC(y, m0, 0)).getUTCDate();
      const cells = [];
      for (let i = firstDow - 1; i >= 0; i--) {
        const dNum = daysInPrev - i;
        cells.push(`<span class="pq-dp-day is-other">${dNum}</span>`);
      }
      for (let d = 1; d <= daysInCur; d++) {
        const ymd = _dpFmtYmd(y, m0, d);
        const disabled = Boolean((minD && ymd < minD) || (maxD && ymd > maxD));
        const isStart = Boolean(startD && ymd === startD);
        const isEnd = Boolean(endD && ymd === endD);
        const isCur = Boolean(activeVal && ymd === activeVal);
        const inRange = Boolean(startD && endD && ymd > startD && ymd < endD);
        const cls = [
          'pq-dp-day',
          disabled ? 'is-disabled' : '',
          (isStart || isEnd || isCur) ? 'is-selected' : '',
          inRange ? 'is-inrange' : '',
        ].filter(Boolean).join(' ');
        cells.push(
          disabled
            ? `<span class="${cls}">${d}</span>`
            : `<button type="button" class="${cls}" data-ros-action="dp-select-day" data-day="${_esc(ymd)}">${d}</button>`
        );
      }
      const rem = (7 - (cells.length % 7)) % 7;
      for (let k = 1; k <= rem; k++) {
        cells.push(`<span class="pq-dp-day is-other">${k}</span>`);
      }
      bodyHtml =
        `<div class="pq-dp-wdays">${wdays.map((w) => `<span>${_esc(w)}</span>`).join('')}</div>` +
        `<div class="pq-dp-grid">${cells.join('')}</div>`;
    }

    pop.innerHTML =
      `<div class="pq-dp-top">` +
        `<span class="pq-dp-badge">${_esc(fieldBadge)}</span>` +
        (minD && maxD ? `<span class="pq-dp-avail">${_esc(minD)} ~ ${_esc(maxD)}</span>` : '') +
      `</div>` +
      `<div class="pq-dp-nav">` +
        `<button type="button" class="pq-dp-nav-btn" title="${_esc(_L('上一年', 'Prev Year'))}" data-ros-action="dp-shift-month" data-delta="-12">«</button>` +
        `<button type="button" class="pq-dp-nav-btn" title="${_esc(_L('上一月', 'Prev Month'))}" data-ros-action="dp-shift-month" data-delta="-1">‹</button>` +
        `<button type="button" class="pq-dp-title-btn" data-ros-action="dp-toggle-year">${_esc(monthTitle)} <span class="pq-dp-caret">${_DP.mode === 'year' ? '▴' : '▾'}</span></button>` +
        `<button type="button" class="pq-dp-nav-btn" title="${_esc(_L('下一月', 'Next Month'))}" data-ros-action="dp-shift-month" data-delta="1">›</button>` +
        `<button type="button" class="pq-dp-nav-btn" title="${_esc(_L('下一年', 'Next Year'))}" data-ros-action="dp-shift-month" data-delta="12">»</button>` +
      `</div>` +
      bodyHtml +
      `<div class="pq-dp-foot">` +
        (minD ? `<button type="button" class="pq-dp-quick" data-ros-action="dp-select-day" data-day="${_esc(minD)}">${_esc(_L('仓内最早', 'Earliest'))}</button>` : '') +
        (maxD ? `<button type="button" class="pq-dp-quick" data-ros-action="dp-select-day" data-day="${_esc(maxD)}">${_esc(_L('仓内最新', 'Latest'))}</button>` : '') +
        `<button type="button" class="pq-dp-quick is-clear" data-ros-action="dp-clear-field">${_esc(_L('清空', 'Clear'))}</button>` +
      `</div>`;
    _dpPosition();
  }

  window.rosOpenSimDatePicker = function rosOpenSimDatePicker(field, anchorEl) {
    if (_DP.open && _DP.field === field) {
      window.rosCloseSimDatePicker();
      return;
    }
    _DP.open = true;
    _DP.field = field === 'end' ? 'end' : 'start';
    _DP.anchor = anchorEl || $(field === 'end' ? 'btnRosSimEndDate' : 'btnRosSimStartDate');
    _DP.mode = 'day';
    const avail = _ROS.simAvailRange || {};
    const seedStr = (_DP.field === 'start' ? _ROS.simStartDate : _ROS.simEndDate)
      || (_DP.field === 'start' ? avail.min_date : avail.max_date)
      || new Date().toISOString().slice(0, 10);
    const parsed = _dpParseYmd(seedStr);
    if (parsed) {
      _DP.viewYear = parsed.y;
      _DP.viewMonth = parsed.m0;
    }
    const pop = _dpEnsureEl();
    pop.classList.add('is-open');
    _dpRender();
  };

  window.rosCloseSimDatePicker = function rosCloseSimDatePicker() {
    _DP.open = false;
    if (_DP.el) _DP.el.classList.remove('is-open');
  };

  window.rosDpShiftMonth = function rosDpShiftMonth(delta) {
    const dt = new Date(Date.UTC(_DP.viewYear, _DP.viewMonth + Number(delta || 0), 1));
    _DP.viewYear = dt.getUTCFullYear();
    _DP.viewMonth = dt.getUTCMonth();
    _dpRender();
  };

  window.rosDpToggleYearMode = function rosDpToggleYearMode() {
    _DP.mode = _DP.mode === 'year' ? 'day' : 'year';
    _dpRender();
  };

  window.rosDpPickYear = function rosDpPickYear(yy) {
    _DP.viewYear = Number(yy);
    _dpRender();
  };

  window.rosDpPickMonth = function rosDpPickMonth(mm) {
    _DP.viewMonth = Number(mm);
    _DP.mode = 'day';
    _dpRender();
  };

  window.rosDpSelectDay = function rosDpSelectDay(ymd) {
    if (_DP.field === 'start') {
      _ROS.simStartDate = ymd;
      if (_ROS.simEndDate && _ROS.simEndDate < ymd) _ROS.simEndDate = ymd;
    } else {
      _ROS.simEndDate = ymd;
      if (_ROS.simStartDate && _ROS.simStartDate > ymd) _ROS.simStartDate = ymd;
    }
    _ROS.simPresetDays = (_ROS.simStartDate || _ROS.simEndDate) ? 'custom' : 'all';
    window.rosCloseSimDatePicker();
    _ensureSimDateRangeBar();
    rosRunSimulation();
  };

  window.rosDpClearField = function rosDpClearField() {
    if (_DP.field === 'start') _ROS.simStartDate = '';
    else _ROS.simEndDate = '';
    _ROS.simPresetDays = (_ROS.simStartDate || _ROS.simEndDate) ? 'custom' : 'all';
    window.rosCloseSimDatePicker();
    _ensureSimDateRangeBar();
    rosRunSimulation();
  };

  if (typeof document !== 'undefined') {
    document.addEventListener('mousedown', (ev) => {
      if (!_DP.open) return;
      const t = ev.target;
      if (t && (_DP.el && _DP.el.contains(t))) return;
      if (t && t.closest && t.closest('.ros-sim-date-btn')) return;
      window.rosCloseSimDatePicker();
    });
    document.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape' && _DP.open) window.rosCloseSimDatePicker();
    });
    window.addEventListener('resize', () => { if (_DP.open) _dpPosition(); });
    window.addEventListener('scroll', () => { if (_DP.open) _dpPosition(); }, true);
  }

  /* ==================== 渲染器 5：Stage A Fast Backtest vs Stage B High-Fidelity Simulation ==================== */
  function renderRosSimulation(data) {
    const cardsEl = $('rosSimCompareCards');
    const gapEl = $('rosRealityGapBox');
    const wfEl = $('rosSimWalkForwardBox');
    const splitEl = $('rosSimRegimeTable');
    if (data && data.data_meta && data.data_meta.available_range) {
      _ROS.simAvailRange = data.data_meta.available_range;
      _ensureSimDateRangeBar();
    }
    if (!data || !data.ok) {
      if (cardsEl) cardsEl.innerHTML = `<div class="empty">${_esc((data && data.error) || _L('仿真运行失败', 'Simulation failed'))}</div>`;
      if (gapEl) gapEl.replaceChildren();
      if (wfEl) wfEl.replaceChildren();
      if (splitEl) splitEl.replaceChildren();
      return;
    }
    const fa = data.stage_a_fast || {};
    const sb = data.stage_b_simulation || {};
    const mf = fa.metrics || {};
    const ms = sb.metrics || {};
    const diag = sb.execution_diagnostics || {};
    const gap = data.reality_gap || {};
    const perf = data.perf || {};
    const dr = data.date_range || {};

    _renderHeroKpiStrip([
      { k: _L('Stage A 快速收益', 'STAGE A FAST RET'), v: `${mf.total_return_pct >= 0 ? '+' : ''}${_fmtNum(mf.total_return_pct, 2)}%`, cls: mf.total_return_pct >= 0 ? 'pos' : 'neg' },
      { k: _L('Stage B 高保真收益', 'STAGE B HI-FI RET'), v: `${ms.total_return_pct >= 0 ? '+' : ''}${_fmtNum(ms.total_return_pct, 2)}%`, cls: ms.total_return_pct >= 0 ? 'pos' : 'neg' },
      { k: _L('现实落差 (Gap)', 'REALITY GAP'), v: `${gap.return_gap_pct >= 0 ? '+' : ''}${_fmtNum(gap.return_gap_pct, 2)}%`, cls: gap.return_gap_pct >= -2 ? '' : 'neg' },
      { k: _L('Stage B 夏普', 'STAGE B SHARPE'), v: _fmtNum(ms.sharpe, 2), cls: ms.sharpe >= 0.8 ? 'pos' : (ms.sharpe < 0 ? 'neg' : '') },
      { k: _L('Stage B 最大回撤', 'STAGE B MAXDD'), v: `-${_fmtNum(ms.max_drawdown_pct, 2)}%`, cls: ms.max_drawdown_pct <= 20 ? '' : 'neg' },
      { k: _L('DSR 置信度', 'DSR CONFIDENCE'), v: `${Math.round((ms.dsr_prob || 0) * 100)}%`, cls: (ms.dsr_prob || 0) >= 0.6 ? 'pos' : '' },
      { k: _L('成交胜率', 'WIN RATE'), v: `${_fmtNum(ms.win_rate_pct ?? diag.win_rate_pct ?? 0, 1)}%`, cls: (ms.win_rate_pct ?? 0) >= 50 ? 'pos' : '' },
      { k: _L('盈亏比 / PF', 'PROFIT FACTOR'), v: _fmtNum(ms.profit_factor ?? diag.profit_factor ?? 0, 2), cls: (ms.profit_factor ?? 0) >= 1.2 ? 'pos' : '' },
      { k: _L('总成交笔数', 'TRADES'), v: `${Number(ms.trade_count ?? diag.total_trades ?? 0)}`, cls: '' },
      { k: _L('总摩擦成本', 'FRICTION COST'), v: `${_fmtNum(diag.total_cost_pct ?? gap.cost_drag_pct ?? 0, 2)}%`, cls: (diag.total_cost_pct ?? 0) > 3 ? 'neg' : '' },
      { k: _L('回测耗时', 'COMPUTE TIME'), v: `${Number(perf.total_ms || data.compute_ms || 0).toFixed(1)} ms`, cls: 'pos' },
      { k: _L('仿真准入门禁', 'GATE VERDICT'), v: sb.passed_gate ? _L('PASS · 可送影跑', 'PASS · PAPER READY') : _L('BLOCK · 需优化', 'BLOCK · REJECTED'), cls: sb.passed_gate ? 'pos' : 'neg' },
    ], _L(
      `双阶段回测诊断：${sb.gate_verdict_cn || (sb.passed_gate ? '已通过 1-Bar 延迟、队列成交与真实滑点/费率仿真门禁，可一键部署模拟盘影跑验毒。' : '未通过高保真摩擦门禁，建议拉长调仓周期或增加换手缓冲区以降低磨损。')}`,
      `Two-Stage Backtest Verdict: ${sb.gate_verdict_en || (sb.passed_gate ? 'Passed 1-bar delay & friction gate; ready for shadow paper verification.' : 'Blocked by high-fidelity friction gate; reduce turnover or lengthen rebalance horizon.')}`
    ));

    if (cardsEl) {
      const warnTxt = _L(fa.warning_cn || '', fa.warning_en || 'Fast vectorized screen ignores slippage, latency, queue fill, and funding carry.');
      const gateTxt = _L(sb.gate_verdict_cn || '', sb.gate_verdict_en || (sb.passed_gate ? 'Passed High-Fidelity Simulation gate' : 'Failed High-Fidelity Simulation gate'));
      const srvMs = Number(perf.total_ms || data.compute_ms || 0);
      const cacheCount = (perf.candle_cache_hit ? 1 : 0) + (perf.feature_cache_hit ? 1 : 0) + (perf.hmm_cache_hit ? 1 : 0);
      const boltIco = '<span class="ros-flat-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M11 21h-1l1-7H7.5c-.58 0-.57-.32-.38-.66.19-.34.05-.08.07-.12C8.48 10.94 10.42 7.54 13 3h1l-1 7h3.5c.49 0 .56.33.47.51l-.07.15C12.96 17.55 11 21 11 21z"/></svg></span>';
      const speedBadge = srvMs > 0
        ? `<span class="pill pill-gain" style="font-size:11px;display:inline-flex;align-items:center;">${boltIco}${srvMs.toFixed(1)}ms${cacheCount > 0 ? _L(` · ${cacheCount}级缓存命中`, ` · ${cacheCount}x Cache HIT`) : ''}</span>`
        : '';
      const rangeBadge = dr.start_date && dr.end_date
        ? `<span class="pill pill-mute" style="font-size:11px;">${_esc(dr.start_date)} ~ ${_esc(dr.end_date)} (${_fmtNum(dr.span_days, 1)}${_L('天', 'd')})</span>`
        : '';
      const shortWarnBadge = dr.short_window_caution
        ? `<span class="pill pill-warn" style="font-size:11px;">${_L('短窗警示(<14天·防挑拣过拟合)', 'Short Window (<14d · Anti-Cherry-Pick)')}</span>`
        : '';
      cardsEl.innerHTML =
        `<div class="ros-stage-card is-fast">` +
        `<div class="ros-stage-head">` +
        `<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;"><span class="ros-stage-pill warn">STAGE A · ${_esc(fa.badge || 'FAST SCREEN')}</span>${speedBadge}${rangeBadge}${shortWarnBadge}</div>` +
        `<b class="${mf.total_return_pct >= 0 ? 'pos' : 'neg'}">${mf.total_return_pct >= 0 ? '+' : ''}${_fmtNum(mf.total_return_pct, 2)}%</b>` +
        `</div>` +
        `<div class="ros-stage-warn">${_esc(warnTxt)}</div>` +
        `<div class="ros-stage-kpis">` +
        `<div><span>Sharpe</span><b>${_fmtNum(mf.sharpe, 2)}</b></div>` +
        `<div><span>MaxDD</span><b class="neg">-${_fmtNum(mf.max_drawdown_pct, 2)}%</b></div>` +
        `<div><span>${_esc(_L('胜率', 'Win Rate'))}</span><b>${_fmtNum(mf.win_rate_pct, 1)}%</b></div>` +
        `<div><span>${_esc(_L('交易数', 'Trades'))}</span><b>${mf.trade_count ?? 0}</b></div>` +
        `<div><span>DSR Prob</span><b>${Math.round((mf.dsr_prob || 0) * 100)}%</b></div>` +
        `</div>` +
        `</div>` +
        `<div class="ros-stage-card is-hifi ${sb.passed_gate ? 'is-pass' : 'is-fail'}">` +
        `<div class="ros-stage-head">` +
        `<span class="ros-stage-pill ${sb.passed_gate ? 'ok' : 'fail'}">STAGE B · ${_esc(sb.badge || 'HI-FI SIM')}</span>` +
        `<b class="${ms.total_return_pct >= 0 ? 'pos' : 'neg'}">${ms.total_return_pct >= 0 ? '+' : ''}${_fmtNum(ms.total_return_pct, 2)}%</b>` +
        `</div>` +
        `<div class="ros-stage-verdict ${sb.passed_gate ? 'pos' : 'neg'}">${sb.passed_gate ? '✓ ' : '✗ '}${_esc(gateTxt)}</div>` +
        `<div class="ros-stage-kpis">` +
        `<div><span>Sharpe</span><b>${_fmtNum(ms.sharpe, 2)}</b></div>` +
        `<div><span>MaxDD</span><b class="neg">-${_fmtNum(ms.max_drawdown_pct, 2)}%</b></div>` +
        `<div><span>${_esc(_L('队列命中', 'Queue Fill'))}</span><b>${_fmtNum(diag.queue_fill_rate_pct, 1)}%</b></div>` +
        `<div><span>${_esc(_L('熔断次数', 'DD Halts'))}</span><b>${diag.dd_halt_bars || 0} bars</b></div>` +
        `<div><span>DSR Prob</span><b>${Math.round((ms.dsr_prob || 0) * 100)}%</b></div>` +
        `</div>` +
        `</div>`;
    }

    if (gapEl && Array.isArray(gap.waterfall)) {
      const maxAbs = Math.max(0.2, ...gap.waterfall.map((x) => Math.abs(Number(x.drag_pct || 0))));
      gapEl.innerHTML =
        `<div class="ros-gap-header">` +
        `<span>${_esc(_L('Reality Gap 收益鸿沟', 'Reality Gap'))}</span>` +
        `<b class="${gap.return_gap_pct >= 0 ? 'pos' : 'neg'}">${gap.return_gap_pct >= 0 ? '+' : ''}${_fmtNum(gap.return_gap_pct, 2)}% (Sharpe ${gap.sharpe_gap >= 0 ? '+' : ''}${_fmtNum(gap.sharpe_gap, 2)})</b>` +
        `</div>` +
        gap.waterfall
          .map((wItem) => {
            const v = Number(wItem.drag_pct || 0);
            const pct = Math.min(100, Math.round((Math.abs(v) / maxAbs) * 100));
            return (
              `<div class="ros-gap-row">` +
              `<span class="ros-gap-lbl">${_esc(_L(wItem.label_cn, wItem.label_en))}</span>` +
              `<div class="ros-gap-track"><div class="ros-gap-fill ${v >= 0 ? 'pos' : 'neg'}" style="width:${pct}%"></div></div>` +
              `<b class="${v >= 0 ? 'pos' : 'neg'}">${v >= 0 ? '+' : ''}${v.toFixed(3)}%</b>` +
              `</div>`
            );
          })
          .join('');
    }

    if (wfEl) {
      const wf = data.walk_forward || {};
      const folds = Array.isArray(wf.folds) ? wf.folds : [];
      if (folds.length) {
        const wfOk = Boolean(wf.wf_passed);
        let html =
          `<div class="ros-wf-summary">` +
          `<span class="pill ${wfOk ? 'pill-gain' : 'pill-warn'}">${_esc(wfOk ? _L('Walk-Forward 通过', 'Walk-Forward Passed') : _L('样本外一致性待提升', 'OOS Consistency Watch'))}</span>` +
          `<span class="pill pill-info">${_esc(_L('正夏普折数', 'Positive Folds'))}: <b>${wf.positive_folds ?? 0}/${wf.total_folds ?? folds.length}</b></span>` +
          `<span class="pill pill-mute">${_esc(_L('均值 OOS Sharpe', 'Mean OOS SR'))}: <b>${_fmtNum(wf.mean_oos_sharpe, 2)}</b></span>` +
          `</div>` +
          `<div class="ros-table-wrap"><table class="ros-split-table"><thead><tr><th>${_esc(_L('滚动折次', 'Fold'))}</th><th>Bars</th><th>${_esc(_L('样本外收益', 'OOS Ret'))}</th><th>Sharpe</th><th>MaxDD</th></tr></thead><tbody>`;
        folds.forEach((f) => {
          const ret = Number(f.return_pct || 0);
          const sr = Number(f.sharpe || 0);
          html += `<tr>` +
            `<td><b>Fold #${f.fold}</b></td>` +
            `<td>${f.bars}</td>` +
            `<td class="${ret >= 0 ? 'pos' : 'neg'}">${ret >= 0 ? '+' : ''}${_fmtNum(ret, 2)}%</td>` +
            `<td class="${sr >= 0 ? 'pos' : 'neg'}">${_fmtNum(sr, 2)}</td>` +
            `<td class="neg">-${_fmtNum(f.max_drawdown_pct, 2)}%</td>` +
            `</tr>`;
        });
        html += `</tbody></table></div>`;
        wfEl.innerHTML = html;
      } else {
        wfEl.innerHTML = `<div class="empty">${_esc(_L('样本K线长度不足以切分多折 Walk-Forward 验证。', 'Insufficient bars for multi-fold Walk-Forward splits.'))}</div>`;
      }
    }

    if (splitEl && Array.isArray(sb.regime_breakdown)) {
      let tbl = `<table class="ros-split-table"><thead><tr><th>Regime</th><th>Bars</th><th>${_L('实盘仿真收益', 'Hi-Fi Ret')}</th><th>Sharpe</th><th>MaxDD</th><th>${_L('胜率', 'Win Rate')}</th></tr></thead><tbody>`;
      sb.regime_breakdown.forEach((r) => {
        tbl += `<tr>` +
          `<td><span class="ros-reg-dot" style="background:${_safeColor(r.color)}"></span><b>${_esc(_L(r.label_cn, r.label_en))}</b></td>` +
          `<td>${r.bars} (${r.active_bars})</td>` +
          `<td class="${r.cum_return_pct >= 0 ? 'pos' : 'neg'}">${r.cum_return_pct >= 0 ? '+' : ''}${_fmtNum(r.cum_return_pct, 2)}%</td>` +
          `<td class="${r.sharpe >= 0 ? 'pos' : 'neg'}">${_fmtNum(r.sharpe, 2)}</td>` +
          `<td class="neg">-${_fmtNum(r.max_drawdown_pct, 2)}%</td>` +
          `<td>${_fmtNum(r.win_rate_pct, 1)}%</td>` +
          `</tr>`;
      });
      tbl += `</tbody></table>`;
      splitEl.innerHTML = tbl;
    }

    _drawSimCurvesCanvas(data.curves || []);
  }

  function _drawSimCurvesCanvas(curves) {
    const canvas = $('rosSimCurvesCanvas');
    const setup = _setupCanvas(canvas, 250);
    if (!setup || !curves.length) return;
    const { ctx, w, h } = setup;
    const isLight = _isLight();
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = isLight ? '#fcfdff' : '#0b0f17';
    ctx.fillRect(0, 0, w, h);

    const padL = 52, padR = 16, padT = 22, padB = 22;
    const pw = w - padL - padR, ph = h - padT - padB;
    const vals = [];
    curves.forEach((c) => { vals.push(c.fast_eq, c.sim_eq); });
    let lo = Math.min(...vals, 0.99);
    let hi = Math.max(...vals, 1.01);
    const sp = Math.max(0.01, hi - lo);
    lo -= sp * 0.08;
    hi += sp * 0.08;
    const xOf = (i) => padL + (i / Math.max(1, curves.length - 1)) * pw;
    const yOf = (v) => padT + ((hi - v) / (hi - lo)) * ph;

    // 1.0 基准线
    ctx.strokeStyle = isLight ? 'rgba(15,23,42,0.16)' : 'rgba(148,163,184,0.20)';
    ctx.beginPath();
    ctx.moveTo(padL, yOf(1.0));
    ctx.lineTo(w - padR, yOf(1.0));
    ctx.stroke();

    // 两条曲线之间的 Reality Gap 阴影带
    ctx.fillStyle = 'rgba(244,63,94,0.11)';
    ctx.beginPath();
    curves.forEach((c, i) => {
      const x = xOf(i), y = yOf(c.fast_eq);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    for (let i = curves.length - 1; i >= 0; i--) {
      ctx.lineTo(xOf(i), yOf(curves[i].sim_eq));
    }
    ctx.closePath();
    ctx.fill();

    // Stage A 虚线（琥珀）
    ctx.strokeStyle = '#f59e0b';
    ctx.lineWidth = 1.6;
    ctx.setLineDash([5, 4]);
    ctx.beginPath();
    curves.forEach((c, i) => {
      const x = xOf(i), y = yOf(c.fast_eq);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.setLineDash([]);

    // Stage B 实线（蓝绿）
    ctx.strokeStyle = '#3b82f6';
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    curves.forEach((c, i) => {
      const x = xOf(i), y = yOf(c.sim_eq);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    ctx.font = '10.5px ui-monospace, Consolas, monospace';
    ctx.fillStyle = isLight ? '#64748b' : '#94a3b8';
    ctx.textAlign = 'right';
    ctx.fillText(((hi - 1) * 100).toFixed(1) + '%', padL - 6, padT + 8);
    ctx.fillText('0.0%', padL - 6, yOf(1.0) + 3);
    ctx.fillText(((lo - 1) * 100).toFixed(1) + '%', padL - 6, h - padB);

    ctx.textAlign = 'left';
    ctx.fillStyle = '#f59e0b';
    ctx.fillText('--- Stage A: Fast Backtest', padL + 6, 13);
    ctx.fillStyle = '#3b82f6';
    ctx.fillText('━━ Stage B: Hi-Fi Microstructure Sim', padL + 188, 13);
  }

  /* ==================== 渲染器 6：多标的截面 × 动量双轨分析 ==================== */
  function renderRosCrossSectional(data) {
    const sumEl = $('rosCsSummary');
    const hintEl = $('rosCsCapitalHint');
    const lbEl = $('rosCsLeaderboard');
    const rkEl = $('rosCsLatestRank');
    if (!data || !data.ok) {
      if (sumEl) sumEl.innerHTML = `<div class="empty">${_esc((data && data.error) || _L('截面动量分析失败', 'Cross-sectional momentum analysis failed'))}</div>`;
      return;
    }
    const s = data.summary || {};
    const topLeader = Array.isArray(data.latest_ranking) && data.latest_ranking.length
      ? data.latest_ranking.slice(0, 3).map((x) => x.symbol).join(' · ')
      : '--';
    const oosGrade = Math.abs(Number(s.oos_t_stat || 0)) >= 2.0 && Number(s.oos_mean_ic || 0) > 0.02
      ? _L('强显著 (A)', 'STRONG (A)')
      : (Number(s.oos_mean_ic || 0) > 0 ? _L('观察区 (B)', 'WATCH (B)') : _L('盲测衰减 (C)', 'DECAY (C)'));
    _renderHeroKpiStrip([
      { k: _L('标的池深度', 'UNIVERSE'), v: `${data.universe_size} × ${data.aligned_bars}`, cls: '' },
      { k: _L('样本内 IC', 'IS RANKIC'), v: `${s.is_mean_ic >= 0 ? '+' : ''}${_fmtNum(s.is_mean_ic, 4)}`, cls: Math.abs(s.is_mean_ic) >= 0.02 ? 'pos' : '' },
      { k: _L('盲测 OOS IC', 'OOS RANKIC'), v: `${s.oos_mean_ic >= 0 ? '+' : ''}${_fmtNum(s.oos_mean_ic, 4)}`, cls: s.oos_mean_ic > 0 ? 'pos' : 'neg' },
      { k: _L('盲测 t 值', 'OOS T-STAT'), v: `${_fmtNum(s.oos_t_stat, 2)}`, cls: Math.abs(s.oos_t_stat) >= 1.8 ? 'pos' : (s.oos_t_stat < 0 ? 'neg' : '') },
      { k: _L('多空收益', 'Q5-Q1 RET'), v: `${s.ls_total_ret_pct >= 0 ? '+' : ''}${_fmtNum(s.ls_total_ret_pct, 2)}%`, cls: s.ls_total_ret_pct >= 0 ? 'pos' : 'neg' },
      { k: _L('CTA 净收益', 'CTA RETURN'), v: `${s.cta_top_total_ret_pct >= 0 ? '+' : ''}${_fmtNum(s.cta_top_total_ret_pct, 2)}%`, cls: s.cta_top_total_ret_pct >= 0 ? 'pos' : 'neg' },
      { k: _L('样本内 ICIR', 'IS ICIR'), v: _fmtNum(s.is_icir, 2), cls: Math.abs(s.is_icir || 0) >= 0.3 ? 'pos' : '' },
      { k: _L('盲测 OOS ICIR', 'OOS ICIR'), v: _fmtNum(s.oos_icir, 2), cls: (s.oos_icir || 0) > 0 ? 'pos' : 'neg' },
      { k: _L('盲测 IC 胜率', 'OOS WIN RATE'), v: `${_fmtNum(s.oos_pos_rate_pct, 1)}%`, cls: (s.oos_pos_rate_pct || 0) >= 52 ? 'pos' : '' },
      { k: _L('研发多空夏普', 'IS L/S SHARPE'), v: _fmtNum(s.ls_sharpe_is, 2), cls: (s.ls_sharpe_is || 0) > 0 ? 'pos' : 'neg' },
      { k: _L('盲测多空夏普', 'OOS L/S SHARPE'), v: _fmtNum(s.ls_sharpe_oos, 2), cls: (s.ls_sharpe_oos || 0) > 0 ? 'pos' : 'neg' },
      { k: _L('盲测体检评级', 'OOS GRADE'), v: oosGrade, cls: Number(s.oos_mean_ic || 0) > 0 ? 'pos' : 'neg' },
    ], _L(
      `当前截面领跑前三：${topLeader} · 80% 样本内研发 / 20% 严禁偷看盲测双轨隔离，建议优先将 OOS IC > 0 且 t 值稳健的因子送入快速回测验毒。`,
      `Top-3 Cross-Sectional Leaders: ${topLeader} · Strict 80% IS / 20% blind OOS split. Prioritize factors with positive OOS IC and robust t-stat into Fast Backtest.`
    ));
    if (sumEl) {
      const gp = s.gp_comparison || null;
      const grossTxt = s.ls_gross_total_ret_pct != null
        ? ` (${_L('毛', 'Gross')} ${s.ls_gross_total_ret_pct >= 0 ? '+' : ''}${_fmtNum(s.ls_gross_total_ret_pct, 2)}%)`
        : '';
      const cells = [
        { k: _L('标的池 × 对齐深度', 'Universe × Aligned Bars'), v: `${data.universe_size} ${_L('标的', 'assets')} × ${data.aligned_bars} ${_L('根', 'bars')}`, cls: '' },
        { k: _L('80% 样本内 CS-RankIC', '80% IS CS-RankIC'), v: `${s.is_mean_ic >= 0 ? '+' : ''}${_fmtNum(s.is_mean_ic, 4)} (IR ${_fmtNum(s.is_icir, 2)})`, cls: Math.abs(s.is_mean_ic) >= 0.025 ? 'pos' : '' },
        { k: _L('20% 盲测 OOS CS-RankIC', '20% OOS CS-RankIC'), v: `${s.oos_mean_ic >= 0 ? '+' : ''}${_fmtNum(s.oos_mean_ic, 4)} (IR ${_fmtNum(s.oos_icir, 2)})`, cls: Math.abs(s.oos_mean_ic) >= 0.025 ? 'pos' : 'neg' },
        { k: _L('盲测 t-stat (HAC) / 胜率', 'OOS t-stat (HAC) / Win'), v: `t=${_fmtNum(s.oos_t_stat, 2)} · ${_fmtNum(s.oos_pos_rate_pct, 1)}%`, cls: Math.abs(s.oos_t_stat) >= 1.8 ? 'pos' : '' },
        { k: _L('市场中性多空 净/毛收益', 'L/S Net / Gross Ret'), v: `${s.ls_total_ret_pct >= 0 ? '+' : ''}${_fmtNum(s.ls_total_ret_pct, 2)}%${grossTxt}`, cls: s.ls_total_ret_pct >= 0 ? 'pos' : 'neg' },
        { k: _L('纯多头 Top 超额 / 均换手', 'Long-Only Excess / Turn'), v: `${Number(s.long_only_top_excess_ret_pct || 0) >= 0 ? '+' : ''}${_fmtNum(s.long_only_top_excess_ret_pct || 0, 2)}% · ${_fmtNum((s.ls_avg_turnover || 0) * 100, 1)}%`, cls: Number(s.long_only_top_excess_ret_pct || 0) >= 0 ? 'pos' : 'neg' },
        { k: _L('截面选强+TSMOM CTA', 'CS Top + TSMOM CTA'), v: `${s.cta_top_total_ret_pct >= 0 ? '+' : ''}${_fmtNum(s.cta_top_total_ret_pct, 2)}%`, cls: s.cta_top_total_ret_pct >= 0 ? 'pos' : 'neg' },
        { k: _L('多空夏普 (IS / OOS)', 'L/S Sharpe (IS / OOS)'), v: `${_fmtNum(s.ls_sharpe_is, 2)} / ${_fmtNum(s.ls_sharpe_oos, 2)}`, cls: s.ls_sharpe_oos > 0 ? 'pos' : 'neg' },
      ];
      if (gp) {
        cells.push({
          k: _L('GP-2013 动态降换手对照', 'GP-2013 Dynamic Rebal'),
          v: `${_L('换手', 'Turn')} -${_fmtNum(gp.turnover_reduction_pct, 1)}% · ${_L('净增', 'Net')} ${gp.net_ret_delta_pct >= 0 ? '+' : ''}${_fmtNum(gp.net_ret_delta_pct, 2)}% (α=${_fmtNum(gp.gp_alpha, 2)})`,
          cls: gp.net_ret_delta_pct >= 0 ? 'pos' : '',
        });
      }
      if (s.oi_covariate_shift_guarded || s.asset_group_neutralized) {
        const flags = [];
        if (s.oi_covariate_shift_guarded) flags.push(_L(`OI 漂移护盾(IS ${_fmtNum(s.is_oi_coverage_pct, 0)}%)`, `OI Shift Guard`));
        if (s.asset_group_neutralized) flags.push(_L('ETF/个股分层中性', 'ETF/Eq Neutral'));
        cells.push({
          k: _L('样本内防偏置护栏', 'IS Integrity Guards'),
          v: flags.join(' · '),
          cls: 'pos',
        });
      }
      sumEl.innerHTML = cells.map((c) => `<div class="ros-metric-cell"><span>${_esc(c.k)}</span><b class="${c.cls}">${_esc(c.v)}</b></div>`).join('');
    }
    if (hintEl) {
      hintEl.textContent = _L(
        data.capital_guidance_cn || '',
        data.capital_guidance_en || 'Note: Market-neutral Q5-Q1 long/short requires margin & borrow efficiency; smaller accounts can focus on the Q5 Top + TSMOM CTA directional sleeve.'
      );
    }

    if (lbEl && Array.isArray(data.leaderboard)) {
      let html = `<table class="ros-split-table"><thead><tr><th>${_L('因子名称', 'Factor')}</th><th>${_L('角色 / 半衰期', 'Role / Half-Life')}</th><th>${_L('80% 样本内定向', 'IS Direction')}</th><th>${_L('80% IC', '80% IS IC')}</th><th>${_L('20% 盲测 IC', '20% OOS IC')}</th><th>${_L('盲测 ICIR', 'OOS ICIR')}</th><th>${_L('盲测 t值', 'OOS t-stat')}</th></tr></thead><tbody>`;
      data.leaderboard.forEach((r) => {
        const isApp = r.applicable !== false;
        const act = r.id === data.factor_id ? ' active' : '';
        const isRev = r.direction === 'reversal' || Number(r.direction_sign) < 0;
        const dirTag = !isApp
          ? `<span class="pill pill-muted">${_esc(_L('仅加密衍生品', 'Crypto Only'))}</span>`
          : (isRev
            ? `<span class="pill pill-warn">${_esc(_L('短线反转', 'Reversal'))}</span>`
            : `<span class="pill pill-info">${_esc(_L('正向动量', 'Momentum'))}</span>`);
        const roleTag = r.recommended_role === 'execution_timing'
          ? _L('执行择时', 'Exec')
          : (r.horizon_tier === 'slow_structural' ? _L('慢结构主仓', 'Slow Core') : _L('主仓趋势', 'Alpha Core'));
        const hlTxt = r.signal_half_life_bars != null ? `${_fmtNum(r.signal_half_life_bars, 1)}b` : '--';
        const rowStyle = isApp ? '' : ' style="opacity:0.48;"';
        html += `<tr class="ros-lb-row${act}"${rowStyle} data-ros-action="select-cs-factor" data-factor-id="${_esc(r.id)}">` +
          `<td style="text-align:left"><b>${_esc(_csFactorLabel(r.id, r.name_cn))}</b></td>` +
          `<td><span style="font-size:11px;opacity:0.85;">${_esc(roleTag)} · ${_esc(hlTxt)}</span></td>` +
          `<td>${dirTag}</td>` +
          `<td>${isApp ? `${r.is_mean_ic >= 0 ? '+' : ''}${_fmtNum(r.is_mean_ic, 4)}` : '--'}</td>` +
          `<td class="${isApp ? (r.oos_mean_ic >= 0 ? 'pos' : 'neg') : ''}">${isApp ? `${r.oos_mean_ic >= 0 ? '+' : ''}${_fmtNum(r.oos_mean_ic, 4)}` : '--'}</td>` +
          `<td class="${isApp ? (r.oos_icir >= 0 ? 'pos' : 'neg') : ''}">${isApp ? _fmtNum(r.oos_icir, 3) : '--'}</td>` +
          `<td>${isApp ? _fmtNum(r.oos_t_stat, 2) : '--'}</td>` +
          `</tr>`;
      });
      html += `</tbody></table>`;
      lbEl.innerHTML = html;
    }

    if (rkEl && Array.isArray(data.latest_ranking)) {
      let html = `<table class="ros-split-table"><thead><tr><th>${_L('排名', 'Rank')}</th><th>${_L('标的', 'Symbol')}</th><th>${_L('截面分', 'CS Score')}</th><th>TSMOM</th><th>${_L('真实 OFI', 'Real OFI')}</th><th>${_L('最新价', 'Last Price')}</th></tr></thead><tbody>`;
      data.latest_ranking.forEach((r, idx) => {
        html += `<tr>` +
          `<td>#${idx + 1}</td>` +
          `<td><b>${_esc(r.symbol)}</b></td>` +
          `<td class="${r.factor_score >= 0 ? 'pos' : 'neg'}">${r.factor_score >= 0 ? '+' : ''}${_fmtNum(r.factor_score, 3)}</td>` +
          `<td class="${r.tsmom >= 0 ? 'pos' : 'neg'}">${r.tsmom >= 0 ? '+' : ''}${_fmtNum(r.tsmom, 3)}</td>` +
          `<td class="${r.ofi >= 0 ? 'pos' : 'neg'}">${r.ofi >= 0 ? '+' : ''}${_fmtNum(r.ofi, 3)}</td>` +
          `<td>$${_fmtNum(r.last_price, r.last_price > 100 ? 2 : 4)}</td>` +
          `</tr>`;
      });
      html += `</tbody></table>`;
      rkEl.innerHTML = html;
    }

    _drawCsCurvesCanvas(data.curves || []);
    _drawCsIcCanvas(data.rolling_cs_ic || []);
  }

  function _drawCsCurvesCanvas(curves) {
    const canvas = $('rosCsCurvesCanvas');
    const setup = _setupCanvas(canvas, 256);
    if (!setup || !curves.length) return;
    const { ctx, w, h } = setup;
    const isLight = _isLight();
    ctx.clearRect(0, 0, w, h);

    const padL = 56, padR = 18, padT = 30, padB = 26;
    const pw = w - padL - padR, ph = h - padT - padB;
    const vals = [];
    curves.forEach((c) => { vals.push(c.q1, c.q_top, c.ls_eq, c.cta_top_eq); });
    let lo = Math.min(...vals, 0.96), hi = Math.max(...vals, 1.04);
    const sp = Math.max(0.02, hi - lo);
    lo -= sp * 0.08; hi += sp * 0.08;
    const xOf = (i) => padL + (i / Math.max(1, curves.length - 1)) * pw;
    const yOf = (v) => padT + ((hi - v) / (hi - lo)) * ph;

    // 极淡水平网格
    ctx.strokeStyle = isLight ? 'rgba(0,0,0,0.05)' : 'rgba(255,255,255,0.06)';
    ctx.lineWidth = 1;
    ctx.font = '11px -apple-system, "Segoe UI Variable Text", sans-serif';
    ctx.fillStyle = isLight ? '#6e6e73' : '#7f92b0';
    ctx.textAlign = 'right';
    for (let g = 0; g <= 4; g++) {
      const yy = padT + (ph * g) / 4;
      const pv = hi - ((hi - lo) * g) / 4;
      ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(w - padR, yy); ctx.stroke();
      ctx.fillText(((pv - 1) * 100).toFixed(1) + '%', padL - 8, yy + 4);
    }

    // 标出后 20% 硬锁 OOS 盲测区淡影
    const oosIdx = curves.findIndex((c) => c.is_oos);
    if (oosIdx > 0) {
      const ox = xOf(oosIdx);
      ctx.fillStyle = isLight ? 'rgba(0,113,227,0.05)' : 'rgba(116,184,255,0.08)';
      ctx.fillRect(ox, padT, w - padR - ox, ph);
      ctx.strokeStyle = isLight ? 'rgba(0,113,227,0.35)' : 'rgba(116,184,255,0.40)';
      ctx.setLineDash([4, 4]);
      ctx.beginPath(); ctx.moveTo(ox, padT); ctx.lineTo(ox, h - padB); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = isLight ? '#0071e3' : '#74b8ff';
      ctx.font = '600 10.5px -apple-system, "Segoe UI Variable Text", sans-serif';
      ctx.textAlign = 'left';
      ctx.fillText('20% OOS', ox + 6, padT + 14);
    }

    ctx.strokeStyle = isLight ? 'rgba(0,0,0,0.14)' : 'rgba(255,255,255,0.14)';
    ctx.beginPath(); ctx.moveTo(padL, yOf(1.0)); ctx.lineTo(w - padR, yOf(1.0)); ctx.stroke();

    const drawLine = (key, color, lw) => {
      ctx.strokeStyle = color; ctx.lineWidth = lw; ctx.lineJoin = 'round'; ctx.lineCap = 'round';
      ctx.beginPath();
      curves.forEach((c, i) => {
        const x = xOf(i), y = yOf(Number(c[key] || 1));
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();
    };
    drawLine('q1', isLight ? 'rgba(217,45,32,0.68)' : 'rgba(255,69,58,0.72)', 1.5);
    drawLine('q_top', isLight ? 'rgba(21,128,61,0.82)' : 'rgba(48,209,88,0.85)', 1.7);
    drawLine('ls_eq', isLight ? '#0071e3' : '#0a84ff', 2.0);
    drawLine('cta_top_eq', isLight ? '#7c3aed' : '#bf5af2', 2.2);

    ctx.font = '600 11px -apple-system, "Segoe UI Variable Text", sans-serif';
    ctx.textAlign = 'left';
    ctx.fillStyle = isLight ? '#15803d' : '#30d158'; ctx.fillText(_L('● Q5 强组', '● Q5 Top'), padL, 16);
    ctx.fillStyle = isLight ? '#d92d20' : '#ff453a'; ctx.fillText(_L('● Q1 弱组', '● Q1 Weak'), padL + (_isEn() ? 76 : 78), 16);
    ctx.fillStyle = isLight ? '#0071e3' : '#0a84ff'; ctx.fillText(_L('● 多空对冲', '● L/S Hedge'), padL + (_isEn() ? 162 : 156), 16);
    ctx.fillStyle = isLight ? '#7c3aed' : '#bf5af2'; ctx.fillText(_L('● 截面 + TSMOM CTA', '● CS + TSMOM CTA'), padL + (_isEn() ? 254 : 244), 16);
    _bindRosChartTooltip(canvas, (mx, my) => {
      if (mx < padL || mx > w - padR || my < padT || my > h - padB) return '';
      const i = Math.max(0, Math.min(curves.length - 1, Math.round(((mx - padL) / Math.max(1, pw)) * (curves.length - 1))));
      const c = curves[i];
      if (!c) return '';
      const fmtP = (v) => `${((Number(v || 1) - 1) * 100 >= 0 ? '+' : '')}${((Number(v || 1) - 1) * 100).toFixed(2)}%`;
      const tag = c.is_oos ? '<span class="ros-tip-oos">20% OOS</span>' : '<span>80% IS</span>';
      return `<div class="ros-tip-h">${_esc(_fmtRosTs(c.date || c.t, i))} ${tag}</div>` +
        `<div>Q5: <b>${fmtP(c.q_top)}</b> · Q1: <b>${fmtP(c.q1)}</b></div>` +
        `<div>${_L('多空', 'L/S')}: <b>${fmtP(c.ls_eq)}</b> · CTA: <b>${fmtP(c.cta_top_eq)}</b></div>`;
    });
  }

  function _drawCsIcCanvas(series) {
    const canvas = $('rosCsIcCanvas');
    const setup = _setupCanvas(canvas, 256);
    if (!setup || !series.length) return;
    const { ctx, w, h } = setup;
    const isLight = _isLight();
    ctx.clearRect(0, 0, w, h);

    const padL = 44, padR = 52, padT = 18, padB = 24;
    const pw = w - padL - padR, ph = h - padT - padB;
    const ics = series.map((s) => Number(s.ic || 0));
    const cums = series.map((s) => Number(s.cum_ic || 0));
    const maxAbs = Math.max(0.15, ...ics.map(Math.abs));
    const cLo = Math.min(...cums, 0), cHi = Math.max(...cums, 0.1);
    const xOf = (i) => padL + (i / Math.max(1, series.length - 1)) * pw;
    const yIc = (v) => padT + ((maxAbs - v) / (2 * maxAbs)) * ph;
    const yCum = (v) => padT + ((cHi - v) / Math.max(1e-4, cHi - cLo)) * ph;
    const y0 = yIc(0);

    const oosIdx = series.findIndex((s) => s.is_oos);
    if (oosIdx > 0) {
      const ox = xOf(oosIdx);
      ctx.fillStyle = isLight ? 'rgba(59,130,246,0.07)' : 'rgba(59,130,246,0.11)';
      ctx.fillRect(ox, padT, w - padR - ox, ph);
    }

    ctx.strokeStyle = isLight ? 'rgba(15,23,42,0.16)' : 'rgba(148,163,184,0.20)';
    ctx.beginPath(); ctx.moveTo(padL, y0); ctx.lineTo(w - padR, y0); ctx.stroke();

    const bw = Math.max(1.5, pw / series.length * 0.72);
    series.forEach((s, i) => {
      const x = xOf(i), y = yIc(Number(s.ic || 0));
      ctx.fillStyle = s.ic >= 0 ? 'rgba(16,185,129,0.58)' : 'rgba(244,63,94,0.58)';
      ctx.fillRect(x - bw / 2, Math.min(y, y0), bw, Math.max(1, Math.abs(y - y0)));
    });

    ctx.strokeStyle = '#3b82f6'; ctx.lineWidth = 2;
    ctx.beginPath();
    series.forEach((s, i) => {
      const x = xOf(i), y = yCum(Number(s.cum_ic || 0));
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    ctx.font = '10px ui-monospace, Consolas, monospace';
    ctx.fillStyle = isLight ? '#64748b' : '#94a3b8';
    ctx.textAlign = 'right';
    ctx.fillText('+' + maxAbs.toFixed(2), padL - 4, padT + 8);
    ctx.fillText('0.00', padL - 4, y0 + 3);
    ctx.fillText('-' + maxAbs.toFixed(2), padL - 4, Math.min(h - 6, h - padB + 4));
    ctx.textAlign = 'left'; ctx.fillStyle = '#3b82f6';
    ctx.fillText('Cum ' + cHi.toFixed(1), w - padR + 4, padT + 8);
    ctx.fillText('Cum ' + cLo.toFixed(1), w - padR + 4, Math.min(h - 6, h - padB + 4));
    _bindRosChartTooltip(canvas, (mx, my) => {
      if (mx < padL || mx > w - padR || my < padT || my > h - padB) return '';
      const i = Math.max(0, Math.min(series.length - 1, Math.round(((mx - padL) / Math.max(1, pw)) * (series.length - 1))));
      const s = series[i];
      if (!s) return '';
      const ic = Number(s.ic || 0);
      const cum = Number(s.cum_ic || 0);
      const tag = s.is_oos ? '<span class="ros-tip-oos">20% OOS</span>' : '<span>80% IS</span>';
      return `<div class="ros-tip-h">${_esc(_fmtRosTs(s.date || s.t, i))} ${tag}</div>` +
        `<div>RankIC: <b class="${ic >= 0 ? 'pos' : 'neg'}">${ic >= 0 ? '+' : ''}${ic.toFixed(4)}</b></div>` +
        `<div>CumIC: <b>${cum >= 0 ? '+' : ''}${cum.toFixed(3)}</b></div>`;
    });
  }

  /* ==================== 渲染器 7：纯数学多资产 CTA (80/20 OOS) + LLM 科研审稿官 ==================== */
  function renderRosCta(data) {
    const cardsEl = $('rosCtaCompareCards');
    const tierEl = $('rosThreeTierBox');
    const btcEl = $('rosBtcBenchBox');
    const costEl = $('rosCtaCostBox');
    const allocEl = $('rosCtaAllocBox');
    const regEl = $('rosCtaRegimeTable');
    if (!data || !data.ok) {
      if (cardsEl) cardsEl.innerHTML = `<div class="empty">${_esc((data && data.error) || _L('纯数学 CTA 仿真失败', 'Pure-math CTA simulation failed'))}</div>`;
      return;
    }
    const is80 = data.stage_b_in_sample_80 || {};
    const oos20 = data.stage_b_oos_20 || {};
    const audit = data.oos_audit || {};
    const fastM = data.stage_a_fast || {};

    if (cardsEl) {
      const oosVerdictTxt = _L(
        `${audit.verdict_cn || ''}（夏普保持率 ${_fmtNum(audit.sharpe_retention_pct, 1)}%）`,
        `${audit.passed_oos_gate ? 'Passed 20% OOS Gate' : 'Failed 20% OOS Gate (decay / friction drag)'} (Sharpe Retention ${_fmtNum(audit.sharpe_retention_pct, 1)}%)`
      );
      cardsEl.innerHTML =
        `<div class="ros-stage-card is-fast">` +
        `<div class="ros-stage-head">` +
        `<span class="ros-stage-pill warn">${_L(`前 80% 样本内研发区 (${data.in_sample_bars} 根) · 实盘微结构仿真`, `80% In-Sample R&D (${data.in_sample_bars} bars) · Hi-Fi Sim`)}</span>` +
        `<b class="${is80.total_return_pct >= 0 ? 'pos' : 'neg'}">${is80.total_return_pct >= 0 ? '+' : ''}${_fmtNum(is80.total_return_pct, 2)}%</b>` +
        `</div>` +
        `<div class="ros-stage-warn">${_L('对照组 Stage A 快速粗筛全样本收益：', 'Control Stage A Fast Full-Sample Return: ')}<b>${fastM.total_return_pct >= 0 ? '+' : ''}${_fmtNum(fastM.total_return_pct, 2)}%</b> (Sharpe ${_fmtNum(fastM.sharpe, 2)})</div>` +
        `<div class="ros-stage-kpis">` +
        `<div><span>${_L('80% 夏普', '80% Sharpe')}</span><b>${_fmtNum(is80.sharpe, 2)}</b></div>` +
        `<div><span>${_L('最大回撤', 'MaxDD')}</span><b class="neg">-${_fmtNum(is80.max_drawdown_pct, 2)}%</b></div>` +
        `<div><span>${_L('胜率', 'Win Rate')}</span><b>${_fmtNum(is80.win_rate_pct, 1)}%</b></div>` +
        `<div><span>${_L('换手', 'Turnover')}</span><b>${_fmtNum(is80.turnover, 1)}x</b></div>` +
        `<div><span>${_L('DSR 置信', 'DSR Prob')}</span><b>${Math.round((is80.dsr_prob || 0) * 100)}%</b></div>` +
        `</div></div>` +
        `<div class="ros-stage-card is-hifi ${audit.passed_oos_gate ? 'is-pass' : 'is-fail'}">` +
        `<div class="ros-stage-head">` +
        `<span class="ros-stage-pill ${audit.passed_oos_gate ? 'ok' : 'fail'}">${_L(`后 20% 硬锁样本外盲测 OOS (${data.oos_bars} 根)`, `20% Hard-Locked OOS Blind Test (${data.oos_bars} bars)`)}</span>` +
        `<b class="${oos20.total_return_pct >= 0 ? 'pos' : 'neg'}">${oos20.total_return_pct >= 0 ? '+' : ''}${_fmtNum(oos20.total_return_pct, 2)}%</b>` +
        `</div>` +
        `<div class="ros-stage-verdict ${audit.passed_oos_gate ? 'pos' : 'neg'}">${audit.passed_oos_gate ? '✓ ' : '✗ '}${_esc(oosVerdictTxt)}</div>` +
        `<div class="ros-stage-kpis">` +
        `<div><span>${_L('盲测夏普', 'OOS Sharpe')}</span><b>${_fmtNum(oos20.sharpe, 2)}</b></div>` +
        `<div><span>${_L('盲测回撤', 'OOS MaxDD')}</span><b class="neg">-${_fmtNum(oos20.max_drawdown_pct, 2)}%</b></div>` +
        `<div><span>${_L('盲测胜率', 'OOS Win Rate')}</span><b>${_fmtNum(oos20.win_rate_pct, 1)}%</b></div>` +
        `<div><span>${_L('回撤熔断', 'DD Halts')}</span><b>${audit.dd_halt_bars || 0} bars</b></div>` +
        `<div><span>${_L('DSR 置信', 'DSR Prob')}</span><b>${Math.round((oos20.dsr_prob || 0) * 100)}%</b></div>` +
        `</div></div>`;
    }

    if (tierEl && data.three_tier_bridge) {
      const tb = data.three_tier_bridge;
      const tiers = [tb.tier1_raw_strategy, tb.tier2_math_risk_bridge, tb.tier3_hifi_simulation].filter(Boolean);
      const tbNote = _L(
        tb.note_cn || '',
        tb.note_en || 'Progressive attribution from raw signal to Ledoit-Wolf + QP + HMM risk bridge to full live microstructure costs'
      );
      const ddRed = `${tb.dd_reduction_by_bridge_pct >= 0 ? '-' : '+'}${Math.abs(Number(tb.dd_reduction_by_bridge_pct || 0)).toFixed(2)}%`;
      const toRed = _fmtNum(tb.turnover_reduction_by_bridge_pct, 1);
      const tierShort = (tr, idx) => {
        if (idx === 0) return { t: _L('Tier 1 · 裸信号满仓', 'Tier 1 · Raw Signal'), s: _L('无风控无摩擦基线', 'Unhedged baseline') };
        if (idx === 1) return { t: _L('Tier 2 · 数学风险桥', 'Tier 2 · Risk Bridge'), s: _L('协方差去噪 + QP + HMM', 'Ledoit-Wolf + QP + HMM') };
        return { t: _L('Tier 3 · 实盘微结构', 'Tier 3 · Live Hi-Fi'), s: _L('1-Bar延迟 + 滑点费率', '1-Bar lag + slippage/fee') };
      };
      let html = `<div class="ros-m3-cta-note">${_esc(tbNote)}</div>` +
        `<div class="ros-m3-cta-tbl-wrap"><table class="ros-m3-cta-tbl"><thead><tr>` +
        `<th>${_L('递进层级', 'Tier')}</th>` +
        `<th>${_L('全段收益', 'Full Ret')}</th>` +
        `<th>${_L('全段 SR', 'Full SR')}</th>` +
        `<th>${_L('最大回撤', 'MaxDD')}</th>` +
        `<th>${_L('换手', 'Turn')}</th>` +
        `<th>${_L('OOS 收益', 'OOS Ret')}</th>` +
        `<th>${_L('OOS SR', 'OOS SR')}</th>` +
        `</tr></thead><tbody>`;
      tiers.forEach((tr, idx) => {
        const f = tr.full || {};
        const o = tr.oos_20 || {};
        const lb = tierShort(tr, idx);
        html += `<tr>` +
          `<td class="ros-m3-cta-name"><b>${_esc(lb.t)}</b><small>${_esc(lb.s)}</small></td>` +
          `<td class="${f.total_return_pct >= 0 ? 'pos' : 'neg'}">${f.total_return_pct >= 0 ? '+' : ''}${_fmtNum(f.total_return_pct, 2)}%</td>` +
          `<td>${_fmtNum(f.sharpe, 2)}</td>` +
          `<td class="neg">-${_fmtNum(f.max_drawdown_pct, 2)}%</td>` +
          `<td>${_fmtNum(f.turnover, 1)}x</td>` +
          `<td class="${o.total_return_pct >= 0 ? 'pos' : 'neg'}">${o.total_return_pct >= 0 ? '+' : ''}${_fmtNum(o.total_return_pct, 2)}%</td>` +
          `<td class="${o.sharpe >= 0 ? 'pos' : 'neg'}">${_fmtNum(o.sharpe, 2)}</td>` +
          `</tr>`;
      });
      html += `</tbody></table></div>` +
        `<div class="ros-m3-cta-foot">` +
          `<div class="ros-m3-hm-ins"><span>${_esc(_L('风险桥降回撤', 'BRIDGE MAXDD'))}</span><b class="pos">${_esc(ddRed)}</b></div>` +
          `<div class="ros-m3-hm-ins"><span>${_esc(_L('风险桥降换手', 'TURNOVER CUT'))}</span><b class="pos">-${_esc(toRed)}%</b></div>` +
          `<div class="ros-m3-hm-ins"><span>${_esc(_L('死区过滤交易', 'BAND SKIPPED'))}</span><b>${Number(tb.band_skipped_trades || 0)} ${_esc(_L('笔', 'trds'))}</b></div>` +
        `</div>`;
      tierEl.innerHTML = html;
    }

    if (btcEl && data.btc_vs_universe_benchmark) {
      const bb = data.btc_vs_universe_benchmark;
      const rows = bb.rows || [];
      const bbNote = _L(
        bb.note_cn || '',
        bb.note_en || 'Compares single benchmark vs. ex-benchmark multi-asset sleeve vs. combined CS + CTA universe.'
      );
      let html = `<div class="ros-m3-cta-note">${_esc(bbNote)}</div>` +
        `<div class="ros-m3-cta-tbl-wrap"><table class="ros-m3-cta-tbl"><thead><tr>` +
        `<th>${_L('对照实验组', 'Cohort')}</th>` +
        `<th>${_L('标的', 'N')}</th>` +
        `<th>${_L('全段收益', 'Full Ret')}</th>` +
        `<th>${_L('OOS 收益', 'OOS Ret')}</th>` +
        `<th>${_L('OOS SR', 'OOS SR')}</th>` +
        `<th>${_L('最大回撤', 'MaxDD')}</th>` +
        `</tr></thead><tbody>`;
      rows.forEach((r) => {
        const fullLbl = _benchRowLabel(r);
        html += `<tr>` +
          `<td class="ros-m3-cta-name"><b>${_esc(fullLbl)}</b></td>` +
          `<td>${r.assets}</td>` +
          `<td class="${r.full_ret_pct >= 0 ? 'pos' : 'neg'}">${r.full_ret_pct >= 0 ? '+' : ''}${_fmtNum(r.full_ret_pct, 2)}%</td>` +
          `<td class="${r.oos_ret_pct >= 0 ? 'pos' : 'neg'}">${r.oos_ret_pct >= 0 ? '+' : ''}${_fmtNum(r.oos_ret_pct, 2)}%</td>` +
          `<td class="${r.oos_sharpe >= 0 ? 'pos' : 'neg'}">${_fmtNum(r.oos_sharpe, 2)}</td>` +
          `<td class="neg">-${_fmtNum(r.max_dd_pct, 2)}%</td>` +
          `</tr>`;
      });
      html += `</tbody></table></div>`;
      if (rows.length >= 2) {
        const solo = rows[0];
        const uni = rows[rows.length - 1];
        const retDiff = Number(uni.oos_ret_pct || 0) - Number(solo.oos_ret_pct || 0);
        const srDiff = Number(uni.oos_sharpe || 0) - Number(solo.oos_sharpe || 0);
        const divWin = srDiff >= 0;
        html +=
          `<div class="ros-m3-cta-foot">` +
            `<div class="ros-m3-hm-ins"><span>${_esc(_L('全池 vs 单标的 OOS 收益差', 'UNIVERSE OOS DELTA'))}</span><b class="${retDiff >= 0 ? 'pos' : 'neg'}">${retDiff >= 0 ? '+' : ''}${_fmtNum(retDiff, 2)}%</b></div>` +
            `<div class="ros-m3-hm-ins"><span>${_esc(_L('全池夏普增益', 'SHARPE ALPHA'))}</span><b class="${srDiff >= 0 ? 'pos' : 'neg'}">${srDiff >= 0 ? '+' : ''}${_fmtNum(srDiff, 2)}</b></div>` +
            `<div class="ros-m3-hm-ins"><span>${_esc(_L('多资产分散结论', 'DIVERSIFICATION'))}</span><b class="${divWin ? 'pos' : 'neg'}">${_esc(divWin ? _L('分散显著增效', 'Alpha Confirmed') : _L('弱分散需减冗余', 'Trim Redundancy'))}</b></div>` +
          `</div>`;
      }
      btcEl.innerHTML = html;
    }

    if (costEl && Array.isArray(data.cost_breakdown)) {
      const maxAbs = Math.max(0.2, ...data.cost_breakdown.map((x) => Math.abs(Number(x.drag_pct || 0))));
      costEl.innerHTML = data.cost_breakdown
        .map((c) => {
          const v = Number(c.drag_pct || 0);
          const pct = Math.min(100, Math.round((Math.abs(v) / maxAbs) * 100));
          return `<div class="ros-gap-row"><span class="ros-gap-lbl">${_esc(_costLabel(c))}</span><div class="ros-gap-track"><div class="ros-gap-fill neg" style="width:${pct}%"></div></div><b class="neg">${v.toFixed(2)}%</b></div>`;
        })
        .join('');
    }

    if (allocEl) {
      const pos = data.latest_sim_allocation || [];
      const riskL = data.portfolio_risk_layer || {};
      const carryL = data.orthogonal_carry_attribution || {};
      const execL = data.execution_optimization || {};
      const posHtml = pos.length
        ? `<span class="ros-preset-lbl">${_L('最新模拟组合（仅研究快照）：', 'Latest Sim Allocation (Research Snapshot): ')}</span>` + pos.map((p) => `<span class="ros-alloc-chip ${p.side === 'LONG' ? 'long' : 'short'}">${p.side} ${_esc(p.symbol)} ${p.weight_pct}%</span>`).join('')
        : `<span class="ros-muted-line">${_L('当前信号未触发入场阈值，纯数学模拟组合保持空仓观望。', 'No active entry thresholds triggered — pure-math simulated portfolio remains flat.')}</span>`;

      const oppLabel = data.market === 'crypto' ? _L('美股 TradFi', 'US TradFi') : _L('加密 Crypto', 'Crypto Perps');
      const cm = _ROS.crossMarketData;
      const cmBody = cm && cm.ok
        ? `<div style="margin-top:8px;padding:8px 10px;border-radius:10px;background:var(--sub-bg);border:1px solid var(--border);font-size:12px;display:flex;flex-wrap:wrap;gap:10px;align-items:center;">` +
          `<span class="pill ${cm.cross_market_passed ? 'pill-gain' : 'pill-loss'}">${cm.cross_market_passed ? _L('跨市场盲测通过', 'Cross-Market PASS') : _L('单市场过拟合枪毙', 'Overfit REJECT')}</span>` +
          `<span>${_esc((cm.source_market || '').toUpperCase())} SR <b>${_fmtNum(cm.source_metrics && cm.source_metrics.full_sharpe, 2)}</b> → ${_esc((cm.target_market || '').toUpperCase())} SR <b>${_fmtNum(cm.target_metrics && cm.target_metrics.full_sharpe, 2)}</b> (MaxDD -${_fmtNum(cm.target_metrics && cm.target_metrics.max_drawdown_pct, 1)}%)</span>` +
          `<span style="color:var(--muted);">SHA-256 #${_esc(cm.frozen_params_sha256 || '')}</span>` +
          `</div>`
        : '';

      const pillarsHtml =
        `<div class="ros-llm-grid" style="margin-top:10px;gap:8px;">` +
          `<div class="ros-llm-sec"><b>${_L('组合聚类降权 (Pillar A)', 'Cluster Risk Budget')}</b>` +
            `${_L(`独立押注 N_eff=${_fmtNum(riskL.avg_effective_n_bets, 2)} · 去拥挤降权 ${_fmtNum(riskL.avg_crowding_haircut_pct, 1)}% · 极端高波减仓 ${riskL.extreme_vol_triggers || 0} 次`, `N_eff=${_fmtNum(riskL.avg_effective_n_bets, 2)} · De-crowding -${_fmtNum(riskL.avg_crowding_haircut_pct, 1)}% · Tail de-lev ${riskL.extreme_vol_triggers || 0}x`)}</div>` +
          `<div class="ros-llm-sec"><b>${_L('经济学正交 Carry 腿 (Pillar B)', 'Orthogonal Economic Carry')}</b>` +
            `${_L(`源: ${_esc(carryL.carry_source || 'off')} · 与动量相关 r=${_fmtNum(carryL.momentum_vs_carry_corr, 2)} · 震荡供血 ${carryL.range_active_bars || 0} 根`, `Source: ${_esc(carryL.carry_source || 'off')} · Corr vs Mom r=${_fmtNum(carryL.momentum_vs_carry_corr, 2)} · Chop bars ${carryL.range_active_bars || 0}`)}</div>` +
          `<div class="ros-llm-sec"><b>${_L('执行层确定性省磨损 (Pillar D)', 'Execution Layer Alpha')}</b>` +
            `${_L(`Maker/TWAP 均省 ${_fmtNum(execL.avg_saved_per_turn_bps, 1)} bp/次 · 累计省 ${_fmtNum(execL.deterministic_saved_pct, 2)}% · 插针避险 ${execL.pin_windows_guarded || 0} 次`, `Maker/TWAP saves ${_fmtNum(execL.avg_saved_per_turn_bps, 1)} bp/turn · Total +${_fmtNum(execL.deterministic_saved_pct, 2)}% · Pin guards ${execL.pin_windows_guarded || 0}`)}</div>` +
          `<div class="ros-llm-sec" style="display:flex;flex-direction:column;justify-content:space-between;gap:6px;">` +
            `<b>${_L('跨市场零调参空间盲测 (Pillar C)', 'Cross-Market Blind Test')}</b>` +
            `<button id="btnRosCrossMarketBlind" type="button" class="btn btn-sm ros-btn-subtle" data-ros-action="run-cross-market-blind">${_L(`冻结参数直投 ${oppLabel} 盲测`, `Freeze Params -> Blind Test ${oppLabel}`)}</button>` +
          `</div>` +
        `</div>${cmBody}`;

      allocEl.innerHTML = posHtml + pillarsHtml;
    }

    if (regEl && Array.isArray(data.regime_breakdown)) {
      const rows = data.regime_breakdown;
      let tbl = `<div class="ros-m3-cta-tbl-wrap"><table class="ros-m3-cta-tbl"><thead><tr>` +
        `<th>${_L('市场状态', 'Regime')}</th>` +
        `<th>${_L('K线数', 'Bars')}</th>` +
        `<th>${_L('CTA 收益', 'CTA Ret')}</th>` +
        `<th>Sharpe</th>` +
        `<th>MaxDD</th>` +
        `<th>${_L('胜率', 'Win Rate')}</th>` +
        `</tr></thead><tbody>`;
      rows.forEach((r) => {
        tbl += `<tr>` +
          `<td class="ros-m3-cta-name"><span class="ros-reg-dot" style="background:${_safeColor(r.color)}"></span><b>${_esc(_regimeLabel(r.regime, r.label_cn, r.label_en))}</b></td>` +
          `<td>${r.bars}</td>` +
          `<td class="${r.cum_return_pct >= 0 ? 'pos' : 'neg'}">${r.cum_return_pct >= 0 ? '+' : ''}${_fmtNum(r.cum_return_pct, 2)}%</td>` +
          `<td class="${r.sharpe >= 0 ? 'pos' : 'neg'}">${_fmtNum(r.sharpe, 2)}</td>` +
          `<td class="neg">-${_fmtNum(r.max_drawdown_pct, 2)}%</td>` +
          `<td>${_fmtNum(r.win_rate_pct, 1)}%</td></tr>`;
      });
      tbl += `</tbody></table></div>`;

      // 填充右卡底部区域：CTA 体制盈亏结构 2×2 实操诊断（与左卡齐平零空白）
      if (rows.length) {
        const bestR = rows.reduce((a, b) => (Number(b.cum_return_pct || -999) > Number(a.cum_return_pct || -999) ? b : a), rows[0]);
        const worstR = rows.reduce((a, b) => (Number(b.cum_return_pct || 999) < Number(a.cum_return_pct || 999) ? b : a), rows[0]);
        const posCnt = rows.filter((x) => Number(x.cum_return_pct || 0) > 0).length;
        const totBars = rows.reduce((s, x) => s + Math.max(0, Number(x.bars || 0)), 0) || 1;
        const wWin = rows.reduce((s, x) => s + Number(x.win_rate_pct || 0) * Math.max(0, Number(x.bars || 0)), 0) / totBars;
        const bestName = _regimeLabel(bestR.regime, bestR.label_cn, bestR.label_en);
        const worstName = _regimeLabel(worstR.regime, worstR.label_cn, worstR.label_en);
        const adviceCn = worstR.regime === 'range'
          ? '震荡期磨损最重：建议抬高换手死区并提升正交 Carry 权重以对冲来回打脸。'
          : (worstR.regime === 'trend_up' || worstR.regime === 'trend_down'
            ? `在「${worstName}」承压明显：建议开启时空近期度门控过滤衰退假趋势。`
            : `「${worstName}」为主要失血区：建议收紧高波降杠倍率，保护主力利润池「${bestName}」。`);
        const adviceEn = worstR.regime === 'range'
          ? 'Chop regime drags most: widen no-trade band and raise orthogonal Carry sleeve.'
          : `Primary drag in ${worstName}: enable recency gating or tighten scaling to protect ${bestName} gains.`;

        tbl +=
          `<div class="ros-cta-reg-insights">` +
            `<div class="ros-cta-reg-tile">` +
              `<span>${_esc(_L('主力利润池', 'TOP PROFIT REGIME'))}</span>` +
              `<b class="${Number(bestR.cum_return_pct) >= 0 ? 'pos' : 'neg'}">${_esc(bestName)} (${Number(bestR.cum_return_pct) >= 0 ? '+' : ''}${_fmtNum(bestR.cum_return_pct, 2)}%)</b>` +
              `<small>Sharpe ${_fmtNum(bestR.sharpe, 2)} · MaxDD -${_fmtNum(bestR.max_drawdown_pct, 2)}%</small>` +
            `</div>` +
            `<div class="ros-cta-reg-tile">` +
              `<span>${_esc(_L('主要磨损失血区', 'PRIMARY DRAG REGIME'))}</span>` +
              `<b class="neg">${_esc(worstName)} (${Number(worstR.cum_return_pct) >= 0 ? '+' : ''}${_fmtNum(worstR.cum_return_pct, 2)}%)</b>` +
              `<small>MaxDD -${_fmtNum(worstR.max_drawdown_pct, 2)}% · ${_esc(_L('胜率', 'Win'))} ${_fmtNum(worstR.win_rate_pct, 1)}%</small>` +
            `</div>` +
            `<div class="ros-cta-reg-tile">` +
              `<span>${_esc(_L('体制覆盖与加权胜率', 'REGIME COVERAGE'))}</span>` +
              `<b>${posCnt}/${rows.length} ${_esc(_L('体制正收益', 'Positive'))} · ${_fmtNum(wWin, 1)}%</b>` +
              `<small>${_esc(_L(`全周期覆盖 ${totBars} 根 K 线`, `Total ${totBars} bars audited`))}</small>` +
            `</div>` +
            `<div class="ros-cta-reg-tile">` +
              `<span>${_esc(_L('体制自适应调优建议', 'REGIME ACTIONABLE'))}</span>` +
              `<div class="ros-cta-reg-adv">${_esc(_L(adviceCn, adviceEn))}</div>` +
            `</div>` +
          `</div>`;
      }
      regEl.innerHTML = tbl;
    }

    _drawCtaCurvesCanvas(data.curves || []);
  }

  function _drawCtaCurvesCanvas(curves) {
    const canvas = $('rosCtaCurvesCanvas');
    const setup = _setupCanvas(canvas, 250);
    if (!setup || !curves.length) return;
    const { ctx, w, h } = setup;
    const isLight = _isLight();
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = isLight ? '#fcfdff' : '#0b0f17';
    ctx.fillRect(0, 0, w, h);

    const padL = 52, padR = 16, padT = 22, padB = 20;
    const pw = w - padL - padR, ph = h - padT - padB;
    const vals = [];
    curves.forEach((c) => {
      vals.push(c.fast_eq, c.hifi_eq);
      if (Number.isFinite(Number(c.bridge_eq))) vals.push(Number(c.bridge_eq));
    });
    let lo = Math.min(...vals, 0.98), hi = Math.max(...vals, 1.02);
    const sp = Math.max(0.015, hi - lo);
    lo -= sp * 0.08; hi += sp * 0.08;
    const xOf = (i) => padL + (i / Math.max(1, curves.length - 1)) * pw;
    const yOf = (v) => padT + ((hi - v) / (hi - lo)) * ph;

    const oosIdx = curves.findIndex((c) => c.is_oos);
    if (oosIdx > 0) {
      const ox = xOf(oosIdx);
      ctx.fillStyle = isLight ? 'rgba(59,130,246,0.08)' : 'rgba(59,130,246,0.12)';
      ctx.fillRect(ox, padT, w - padR - ox, ph);
      ctx.strokeStyle = 'rgba(59,130,246,0.55)';
      ctx.setLineDash([4, 3]);
      ctx.beginPath(); ctx.moveTo(ox, padT); ctx.lineTo(ox, h - padB); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = '#3b82f6';
      ctx.font = 'bold 10px ui-monospace, Consolas, monospace';
      ctx.textAlign = 'left';
      ctx.fillText(_L('20% 盲测 OOS', '20% OOS Blind'), ox + 5, padT + 12);
    }

    ctx.strokeStyle = isLight ? 'rgba(15,23,42,0.16)' : 'rgba(148,163,184,0.20)';
    ctx.beginPath(); ctx.moveTo(padL, yOf(1.0)); ctx.lineTo(w - padR, yOf(1.0)); ctx.stroke();

    ctx.strokeStyle = '#f59e0b'; ctx.lineWidth = 1.5; ctx.setLineDash([5, 4]);
    ctx.beginPath();
    curves.forEach((c, i) => {
      const x = xOf(i), y = yOf(c.fast_eq);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke(); ctx.setLineDash([]);

    if (curves.some((c) => Number.isFinite(Number(c.bridge_eq)))) {
      ctx.strokeStyle = '#10b981'; ctx.lineWidth = 1.85;
      ctx.beginPath();
      curves.forEach((c, i) => {
        const x = xOf(i), y = yOf(Number.isFinite(Number(c.bridge_eq)) ? Number(c.bridge_eq) : c.hifi_eq);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();
    }

    ctx.strokeStyle = '#3b82f6'; ctx.lineWidth = 2.2;
    ctx.beginPath();
    curves.forEach((c, i) => {
      const x = xOf(i), y = yOf(c.hifi_eq);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    ctx.font = '10.5px ui-monospace, Consolas, monospace';
    ctx.fillStyle = isLight ? '#64748b' : '#94a3b8';
    ctx.textAlign = 'right';
    ctx.fillText(((hi - 1) * 100).toFixed(1) + '%', padL - 6, padT + 8);
    ctx.fillText('0.0%', padL - 6, yOf(1.0) + 3);
    ctx.fillText(((lo - 1) * 100).toFixed(1) + '%', padL - 6, h - padB);
    ctx.textAlign = 'left';
    ctx.fillStyle = '#f59e0b'; ctx.fillText(_L('--- Tier1 裸信号', '--- Tier1 Raw Signal'), padL + 6, 13);
    ctx.fillStyle = '#10b981'; ctx.fillText(_L('━━ Tier2 +数学风险桥', '━━ Tier2 +Risk Bridge'), padL + (_isEn() ? 156 : 126), 13);
    ctx.fillStyle = '#3b82f6'; ctx.fillText(_L('━━ Tier3 +实盘仿真', '━━ Tier3 +Hi-Fi Sim'), padL + (_isEn() ? 312 : 278), 13);
  }

  function renderRosLlmAudit(data) {
    const box = $('rosLlmAuditBox');
    if (!box) return;
    if (!data || !data.ok || !data.report) {
      box.innerHTML = `<div class="empty">${_esc((data && data.error) || _L('审稿诊断失败', 'Reviewer diagnostics failed'))}</div>`;
      return;
    }
    const r = data.report;
    const gCls = r.grade === 'PASS' ? 'is-strong' : (r.grade === 'CAUTION' ? 'is-weak' : 'is-noise');
    const secStr = Number.isFinite(Number(data.elapsed_ms)) && Number(data.elapsed_ms) > 0
      ? ` · ${(Number(data.elapsed_ms) / 1000).toFixed(1)}s`
      : '';
    const modeTag = data.mode === 'llm'
      ? _L(`LLM 实测审稿 (${data.provider} / ${data.model})${secStr}`, `LLM Audit (${data.provider} / ${data.model})${secStr}`)
      : _L(`内置量化规则审稿引擎（即时兜底）${secStr}`, `Built-in Quant Rule Auditor${secStr}`);
    const fbNote = (data.mode !== 'llm' && data.llm_fallback_reason)
      ? `<div style="margin-bottom:8px;padding:8px 12px;border-radius:14px;background:var(--m3-set-field,rgba(255,255,255,0.04));font-size:12px;color:var(--muted);">` +
        `${_L('大模型通道未在时限内返回，已自动秒切「确定性红队统计审稿官」输出完整 6 维诊断书：', 'LLM gateway unavailable/slow; seamlessly fell back to deterministic Red-Team Auditor: ')}` +
        `<code>${_esc(String(data.llm_fallback_reason).slice(0, 140))}</code></div>`
      : '';
    const rtItems = Array.isArray(r.red_team_interrogation) ? r.red_team_interrogation : [];
    const rtHtml = rtItems.length
      ? `<div class="ros-llm-sec" style="margin-top:8px;"><b>${_L('6. 五维冷酷红队审讯清单（反数据窥探 · 先验泄漏警戒 · 跨市场盲测 · 验毒对齐）', '6. 5-Point Red-Team Interrogation (Anti-Snooping · Prior Leakage · Blind Transfer · Parity)')}</b>` +
        `<div style="display:flex;flex-direction:column;gap:6px;margin-top:6px;">` +
        rtItems.map((it) => {
          const st = String(it.status || 'WARN').toUpperCase();
          const stCls = st === 'PASS' ? 'pill-gain' : (st === 'KILL' ? 'pill-loss' : 'pill-warn');
          return `<div style="display:flex;gap:8px;align-items:flex-start;padding:7px 10px;border-radius:10px;background:var(--sub-bg);border:1px solid var(--border);font-size:12px;">` +
            `<span class="pill ${stCls}" style="flex-shrink:0;">${_esc(st)}</span>` +
            `<div><b>${_esc(_L(it.title_cn || it.id, it.title_en || it.title_cn || it.id))}</b><div style="color:var(--muted);margin-top:2px;">${_esc(_L(it.detail_cn || '', it.detail_en || it.detail_cn || ''))}</div></div>` +
          `</div>`;
        }).join('') +
        `</div></div>`
      : '';

      const hypArr = (_isEn() && Array.isArray(r.next_math_hypotheses_en) && r.next_math_hypotheses_en.length)
        ? r.next_math_hypotheses_en
        : (Array.isArray(r.next_math_hypotheses) ? r.next_math_hypotheses : []);
      box.innerHTML =
        fbNote +
        `<div class="ros-llm-head-row">` +
        `<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">` +
        `<span class="ros-verdict-pill ${gCls}">${_esc(r.grade)}</span>` +
        `<b style="font-size:14px;color:var(--ink)">${_esc(_L(r.headline, r.headline_en || r.headline))}</b>` +
        `</div>` +
        `<span class="ros-data-badge">${_esc(modeTag)}</span>` +
        `</div>` +
        `<div class="ros-llm-grid">` +
        `<div class="ros-llm-sec"><b>${_L('1. 数据深度与裸 K 审查', '1. Data Depth & Richness Audit')}</b>${_esc(r.data_audit)}</div>` +
        `<div class="ros-llm-sec"><b>${_L('2. 截面动量 × 正交 Carry 诊断', '2. Momentum × Orthogonal Carry Edge')}</b>${_esc(r.edge_diagnosis)}</div>` +
        `<div class="ros-llm-sec"><b>${_L('3. 80/20 样本外衰退与损耗瓶颈', '3. 80/20 OOS Decay & Friction Bottleneck')}</b>${_esc(r.overfit_and_cost)}</div>` +
        `<div class="ros-llm-sec"><b>${_L('4. HMM 市场体制适应性与震荡补血', '4. HMM Market Regime & Chop Carry')}</b>${_esc(r.regime_advice)}</div>` +
        `</div>` +
        `<div class="ros-llm-sec"><b>${_L('5. 机构级硬核改进假设（禁调参 · 仅风控/正交/盲测/执行）', '5. Institutional Hypotheses (No Curve-Fitting)')}</b>` +
        `<ol class="ros-llm-hyps">${hypArr.map((h) => `<li>${_esc(h)}</li>`).join('')}</ol>` +
        `</div>${rtHtml}`;
  }

  /* ==================== 全局公开交互函数（满足静态链接器检测） ==================== */
  window.initResearchOs = async function initResearchOs(context) {
    const reqDomain = (context && context.market)
      ? (_isTradfiMkt(context.market) ? 'tradfi' : 'crypto')
      : '';
    const domainChanged = Boolean(reqDomain && _ROS.lastInitDomain && reqDomain !== _ROS.lastInitDomain);
    let stateMutated = false;

    if (context && context.market) {
      const explicitPool = context.market === 'tradfi_50' || context.market === 'crypto_broad';
      const sameFamily = (reqDomain === 'tradfi' && _isTradfiMkt(_ROS.market))
        || (reqDomain === 'crypto' && _isCryptoMkt(_ROS.market));
      // 严禁被全局 3s 状态轮询的 initResearchOs({market:'tradfi'}) 把用户刚切的 tradfi_50 / crypto_broad 弹回 12 标的池！
      if (!_ROS.initialized || explicitPool || domainChanged || (!sameFamily && !_ROS.userSelectedMarket)) {
        const nextMkt = explicitPool
          ? context.market
          : (reqDomain === 'tradfi'
            ? (_ROS.market === 'tradfi_50' ? 'tradfi_50' : 'tradfi')
            : (_ROS.market === 'crypto_broad' ? 'crypto_broad' : 'crypto'));
        if (_ROS.market !== nextMkt) {
          _ROS.market = nextMkt;
          stateMutated = true;
        }
        if (domainChanged) _ROS.userSelectedMarket = false;
        if (!context.symbol) {
          if (_isTradfiMkt(_ROS.market) && /USDT$/i.test(_ROS.symbol)) _ROS.symbol = 'SPY';
          else if (_isCryptoMkt(_ROS.market) && !/USDT$/i.test(_ROS.symbol)) _ROS.symbol = 'BTCUSDT';
        }
      }
      _ROS.lastInitDomain = reqDomain;
    }
    if (context && context.symbol) {
      const nextSym = String(context.symbol).toUpperCase();
      if (_ROS.symbol !== nextSym) { _ROS.symbol = nextSym; stateMutated = true; }
    }
    if (context && context.interval) {
      const nextIv = String(context.interval);
      if (_ROS.interval !== nextIv) { _ROS.interval = nextIv; stateMutated = true; }
    }

    // 已经初始化且无实际上下文变化（典型场景：全局 3s 状态轮询重入）→ 静默返回，绝不打断用户当前研究台状态
    if (_ROS.initialized && !stateMutated) {
      return;
    }

    let firstInit = false;
    if (!_ROS.initialized) {
      _ROS.initialized = true;
      firstInit = true;
      _initPqSelects();
      _ensureSimDateRangeBar();
      const corrArea = $('rosCorrFormulas');
      if (corrArea && !corrArea.value.trim()) {
        corrArea.value = _ROS.corrSelected.join('\n');
      }
      renderRosOverview();
    }
    _syncSimFrictionInputs(_ROS.market, stateMutated);
    _syncControls();
    rosRefreshAiDispatcherStatus();
    rosRefreshShadowStatus();
    rosRefreshHypotheses();
    rosRefreshAltAndDrift();
    rosRefreshRouteABoard();
    rosRefreshExecAlpha();
    if (firstInit) {
      fetch('/api/research/overview', { cache: 'no-store' })
        .then(async (resp) => {
          if (resp.status === 404) {
            const sb = $('rosBackendStaleBanner');
            if (sb) {
              sb.style.display = 'flex';
              sb.innerHTML = _L(
                '<b>检测到本机看板后台仍是旧进程（缺少 /api/research/* 接口）</b>：请重启看板进程后按 <code>Ctrl + F5</code> 强刷。',
                '<b>Stale local dashboard backend detected (missing /api/research/*)</b>: restart dashboard and hard-refresh (<code>Ctrl + F5</code>).'
              );
            }
          }
          const ov = await resp.json();
          if (ov && ov.ok) {
            _ROS.overview = ov;
            _ROS.savedRuns = ov.saved_runs || [];
            _ROS.warehouse = ov.warehouse || null;
            renderRosWarehouseBadge(_ROS.warehouse);
            renderRosOverview();
          }
        })
        .catch(() => {});
    }
    rosRunActiveStep();
  };

  window.openResearchOsFromKline = function openResearchOsFromKline(scope) {
    const market = scope === 'tradfi' ? 'tradfi' : 'crypto';
    let sym = market === 'crypto' ? 'BTCUSDT' : 'SPY';
    let iv = '15m';
    const symEl = $((market === 'tradfi' ? 'tradfi' : 'crypto') + 'KlineActiveSym');
    if (symEl && symEl.textContent.trim()) sym = symEl.textContent.trim().toUpperCase();
    const card = $((market === 'tradfi' ? 'tradfi' : 'crypto') + 'KlineCard');
    const actIv = card && card.querySelector('.kline-iv-btn.active');
    if (actIv && actIv.dataset.iv) iv = actIv.dataset.iv;
    _ROS.market = market;
    _ROS.symbol = sym;
    _ROS.interval = iv;
    _ROS.step = 'cross_sectional';
    _syncSimFrictionInputs(market, true);
    if (market === 'crypto' && typeof switchCryptoSubTab === 'function') {
      switchCryptoSubTab('research_os', true);
    } else if (typeof switchTradfiView === 'function') {
      switchTradfiView('research_os', true);
    }
    if (typeof window.initResearchOs === 'function') {
      window.initResearchOs({ market, symbol: sym, interval: iv });
    }
  };

  window.switchRosStep = function switchRosStep(step) {
    _ROS.step = _ROS_STEPS.includes(step) ? step : 'cross_sectional';
    _syncControls();
    rosRunActiveStep();
  };

  window.rosSyncWarehouse = async function rosSyncWarehouse(forceMarket) {
    if (_ROS.loading.sync) return;
    _ROS.loading.sync = true;
    if (forceMarket === 'crypto' && _ROS.market !== 'crypto') {
      _ROS.market = 'crypto';
      if (!/USDT$/i.test(_ROS.symbol)) _ROS.symbol = 'BTCUSDT';
      _syncControls();
    }
    const targetMkt = _ROS.market;
    const btn = $('btnRosSyncWh');
    const warnBtn = $('btnRosNakedSync');
    const pill = $('rosWarehousePill');
    const mktLabel = targetMkt === 'crypto_broad'
      ? _L('加密 36 合约宽基池 (容量红利)', 'Crypto 36-Perp Broad Pool')
      : (targetMkt === 'crypto'
        ? _L('加密 12 币真实订单流', 'Crypto 12-Coin Orderflow')
        : (targetMkt === 'tradfi_50'
          ? _L('美股 50 股机构宽池 (L3)', 'US 50-Stock Institutional Pool')
          : _L('美股 12 龙头高频 BVC + VIX/美债', 'US 12-Leader BVC + VIX/Rates')));
    if (btn) { btn.disabled = true; btn.textContent = _L('同步中…', 'Syncing…'); }
    if (warnBtn) { warnBtn.disabled = true; warnBtn.textContent = _L(`正在同步 ${mktLabel}…`, `Syncing ${mktLabel}…`); }
    if (pill) { pill.className = 'ros-meta-text is-warn'; pill.textContent = _L(`正在并发同步 ${mktLabel}…`, `Syncing ${mktLabel}…`); }
    try {
      const targetBars = Math.max(3000, Number(_ROS.limit) || 3000);
      const data = await _rosPost('/api/research/warehouse/sync', {
        market: targetMkt,
        interval: _ROS.interval,
        target_bars: targetBars,
        include_derivatives: true,
      }, 120000);
      if (data && data.warehouse) {
        _ROS.warehouse = data.warehouse;
        renderRosWarehouseBadge(data.warehouse);
      }
      if (data && data.ok) {
        _setStatusBanner({
          source: 'duckdb_synced',
          symbol: `${data.synced_count}/${data.requested_count}${_L('标的', ' sym')}`,
          interval: _ROS.interval,
        }, '');
        rosRunActiveStep();
      } else {
        const msg = (data && data.error) || _L('同步失败（行情源暂不可达）', 'Sync failed (upstream unreachable)');
        _setStatusBanner(null, msg);
        if (pill) { pill.className = 'ros-meta-text is-err'; pill.textContent = msg; }
      }
    } catch (err) {
      const msg = _L('同步失败: ', 'Sync failed: ') + (err && err.message ? err.message : err);
      _setStatusBanner(null, msg);
      if (pill) { pill.className = 'ros-meta-text is-err'; pill.textContent = msg; }
    } finally {
      _ROS.loading.sync = false;
      if (btn) { btn.disabled = false; btn.textContent = _L('同步富数据仓', 'Sync Warehouse'); }
      const wb = $('btnRosNakedSync');
      if (wb) { wb.disabled = false; }
    }
  };

  window.rosSelectCsFactor = function rosSelectCsFactor(fid) {
    _ROS.csFactorId = fid || 'csmom_vol_adj';
    if (typeof pqSelectSetValue === 'function') pqSelectSetValue('pqRosCsFactor', _ROS.csFactorId, false);
    rosRunCrossSectional();
  };

  window.rosRunCrossSectional = async function rosRunCrossSectional() {
    const btn = $('btnRosRunCs');
    const heroBtn = $('btnRosHeroRun');
    if (btn) { btn.disabled = true; btn.classList.add('is-busy'); }
    if (heroBtn && _ROS.step === 'cross_sectional') heroBtn.classList.add('is-busy');
    if (typeof pqSetLoading === 'function' && !_ROS.csData) pqSetLoading('rosCanvasStage', true, _L('正在计算多标的横截面动量与 20% 样本外盲测…', 'Computing cross-sectional momentum & OOS split…'));
    try {
      const fid = (typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosCsFactor') : _ROS.csFactorId) || _ROS.csFactorId;
      const h = Number(typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosCsHorizon') : _ROS.csHorizon) || 8;
      _ROS.csFactorId = fid;
      _ROS.csHorizon = h;
      const data = await _rosPost('/api/research/cross-sectional', {
        market: _ROS.market,
        interval: _ROS.interval,
        limit: _ROS.limit,
        factor_id: fid,
        forward_horizon: h,
      });
      _ROS.csData = data;
      _setStatusBanner(data.data_meta, data.ok ? '' : data.error);
      renderRosCrossSectional(data);
    } catch (err) {
      _setStatusBanner(null, _L('截面动量分析失败: ', 'CS analysis failed: ') + err);
    } finally {
      if (btn) { btn.disabled = false; btn.classList.remove('is-busy'); }
      if (heroBtn) heroBtn.classList.remove('is-busy');
      if (typeof pqSetLoading === 'function') pqSetLoading('rosCanvasStage', false);
    }
  };

  window.rosRunCtaPipeline = async function rosRunCtaPipeline() {
    const btn = $('btnRosRunCta');
    const heroBtn = $('btnRosHeroRun');
    if (btn) { btn.disabled = true; btn.classList.add('is-busy'); }
    if (heroBtn && _ROS.step === 'cta') heroBtn.classList.add('is-busy');
    if (typeof pqSetLoading === 'function' && !_ROS.ctaData) pqSetLoading('rosCanvasStage', true, _L('正在运行纯数学 CTA 与三级风险桥仿真…', 'Running pure-math CTA & risk-bridge simulation…'));
    try {
      const num = (id, def) => {
        const el = $(id);
        const v = el ? Number(el.value) : NaN;
        return Number.isFinite(v) ? v : def;
      };
      const allowShort = (typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosCtaShort') : '1') !== '0';
      const useMtf = (typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosCtaMtf') : '1') !== '0';
      const data = await _rosPost('/api/research/cta/run', {
        market: _ROS.market,
        interval: _ROS.interval,
        limit: _ROS.limit,
        w_csmom: num('rosCtaWCs', 0.35),
        w_tsmom: num('rosCtaWTs', 0.35),
        w_orderflow: num('rosCtaWOf', 0.20),
        w_oi_fr: num('rosCtaWOi', 0.10),
        top_k: num('rosCtaTopK', 3),
        rebalance_bars: num('rosCtaRebal', 6),
        no_trade_band: num('rosCtaNoTradeBand', 0.04),
        mtf_trend_filter: useMtf,
        allow_short: allowShort,
        high_vol_scale: num('rosCtaHvScale', 0.35),
        rebalance_mode: 'gp_dynamic',
        trend_response_mode: 'man_ahl_bell',
      });
      _ROS.ctaData = data;
      _setStatusBanner(data.data_meta, data.ok ? '' : data.error);
      renderRosCta(data);
    } catch (err) {
      _setStatusBanner(null, _L('纯数学 CTA 仿真失败: ', 'CTA pipeline failed: ') + err);
    } finally {
      if (btn) { btn.disabled = false; btn.classList.remove('is-busy'); }
      if (heroBtn) heroBtn.classList.remove('is-busy');
      if (typeof pqSetLoading === 'function') pqSetLoading('rosCanvasStage', false);
    }
  };

  window.rosRunLlmDiagnose = async function rosRunLlmDiagnose() {
    if (_ROS.llmAuditRunning) return;
    _ROS.llmAuditRunning = true;
    const btnTop = $('btnRosRunLlmAudit');
    const btnCard = $('btnRosCardLlmAudit');
    const box = $('rosLlmAuditBox');
    const cardOrigText = btnCard ? btnCard.textContent : '';
    const topOrigText = btnTop ? btnTop.textContent : '';
    if (btnTop) { btnTop.disabled = true; btnTop.textContent = _L('审稿诊断中…', 'Auditing…'); }
    if (btnCard) { btnCard.disabled = true; btnCard.textContent = _L('正在生成诊断书…', 'Generating…'); }

    const startedAt = Date.now();
    const renderProgress = (stageTxt) => {
      if (!box) return;
      const elapsed = ((Date.now() - startedAt) / 1000).toFixed(1);
      box.innerHTML =
        `<div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:16px 18px;border-radius:18px;background:var(--m3-set-field,rgba(255,255,255,0.04));">` +
          `<div style="display:flex;align-items:center;gap:10px;font-size:13px;color:var(--ink);">` +
            `<span class="dot live" style="width:9px;height:9px;flex-shrink:0;"></span>` +
            `<span>${_esc(stageTxt)}</span>` +
          `</div>` +
          `<span class="ros-data-badge" style="font-variant-numeric:tabular-nums;">${_L('已耗时 ', 'Elapsed ')}${elapsed}s · ${_L('超时 25s 自动秒切统计兜底', '25s auto-fallback')}</span>` +
        `</div>`;
    };

    let stageLabel = !_ROS.ctaData
      ? _L('步骤 1/2：正在汇总多资产 CTA 与 OOS 真实统计产物…', 'Step 1/2: Computing multi-asset CTA & OOS metrics…')
      : _L('正在将精简统计摘要提交至 LLM大模型科研审稿官（只读复盘，绝不喊单）…', 'Submitting compact statistical brief to LLM Research Reviewer (read-only)…');
    renderProgress(stageLabel);
    const tickTimer = setInterval(() => renderProgress(stageLabel), 300);

    try {
      if (!_ROS.ctaData) {
        await rosRunCtaPipeline();
      }
      stageLabel = _L('步骤 2/2：正在调用 LLM大模型科研审稿官输出 6 维红队诊断书…', 'Step 2/2: Calling LLM Research Reviewer for 6-point red-team report…');
      renderProgress(stageLabel);

      // 剥离 30KB+ 曲线点阵，只传纯统计结果，避免上传臃肿与本地模型推理卡顿
      const ctaSummary = _ROS.ctaData ? Object.assign({}, _ROS.ctaData) : {};
      delete ctaSummary.curves;

      const snap = {
        market: _ROS.market,
        interval: _ROS.interval,
        cumulative_trials: (_ROS.dispatcherStatus && _ROS.dispatcherStatus.evolution && _ROS.dispatcherStatus.evolution.cumulative_trials) || (_ROS.ctaData && _ROS.ctaData.n_trials_dsr) || 12,
        cross_market_blind: _ROS.crossMarketData || null,
        parity_audit: _ROS.parityAuditData || (_ROS.shadowStatus && _ROS.shadowStatus.last_parity_audit) || null,
        data_richness: (_ROS.ctaData && _ROS.ctaData.data_meta && _ROS.ctaData.data_meta.richness)
          || (_ROS.csData && _ROS.csData.data_meta && _ROS.csData.data_meta.richness) || {},
        cross_sectional_summary: (_ROS.csData && _ROS.csData.summary) || {},
        cta_summary: ctaSummary,
        factor_summary: (_ROS.factorData && _ROS.factorData.metrics) || {},
        use_llm: true,
      };
      // 前端超时 (35s) 严格大于后端 LLM 交互上限 (25s)，保证 100% 收到模型结果或后端统计兜底报告
      const data = await _rosPost('/api/research/llm/diagnose', snap, 35000);
      _ROS.llmAuditData = data;
      renderRosLlmAudit(data);
    } catch (err) {
      if (box) box.innerHTML = `<div class="empty">${_L('审稿诊断请求异常: ', 'Reviewer request failed: ')}${_esc(err)}</div>`;
    } finally {
      clearInterval(tickTimer);
      _ROS.llmAuditRunning = false;
      if (btnTop) { btnTop.disabled = false; btnTop.textContent = topOrigText || _L('召唤 LLM大模型科研审稿官诊断', 'Run LLM Auditor'); }
      if (btnCard) { btnCard.disabled = false; btnCard.textContent = cardOrigText || _L('生成 / 刷新 LLM大模型诊断书', 'Generate / Refresh LLM Review'); }
    }
  };

  window.rosSelectSymbol = function rosSelectSymbol(sym) {
    _ROS.symbol = String(sym || '').trim().toUpperCase() || (_isCryptoMkt(_ROS.market) ? 'BTCUSDT' : 'SPY');
    _syncControls();
    rosRunActiveStep();
  };

  window.rosApplySymbolInput = function rosApplySymbolInput() {
    const inp = $('rosSymbolInput');
    if (!inp) return;
    const clean = inp.value.trim().toUpperCase().replace(/[^A-Z0-9._-]/g, '');
    if (clean) {
      _ROS.symbol = clean;
      _syncControls();
      rosRunActiveStep();
    }
  };

  window.rosApplyPresetFactor = function rosApplyPresetFactor(formula) {
    _ROS.formula = formula;
    const inp = $('rosFormulaInput');
    if (inp) inp.value = formula;
    const simInp = $('rosSimFormula');
    if (simInp) simInp.value = formula;
    _renderSimPresetGallery();
    if (_ROS.step === 'factor') rosRunFactorLab();
    else if (_ROS.step === 'simulation') rosRunSimulation();
  };

  window.rosRunActiveStep = function rosRunActiveStep() {
    if (_ROS.step === 'cross_sectional') rosRunCrossSectional();
    else if (_ROS.step === 'features') {
      rosRunFeatures();
      rosRunFootprint(false);
    } else if (_ROS.step === 'factor') {
      rosRunFactorLab();
      if (!_ROS.corrData) rosRunCorrelation();
      if (!_ROS.factorTreeData) rosRunFactorTreeEval();
    } else if (_ROS.step === 'simulation') rosRunSimulation();
    else if (_ROS.step === 'regime') rosRunRegime();
    else if (_ROS.step === 'cta') rosRunCtaPipeline();
  };

  window.rosRunFootprint = async function rosRunFootprint(forceFetch) {
    const btn = $('btnRosRunFootprint');
    if (btn) { btn.disabled = true; btn.textContent = _L('拉取逐笔 Footprint 中…', 'Fetching tick Footprint…'); }
    try {
      const data = await _rosPost('/api/research/footprint', {
        symbol: _ROS.symbol,
        limit: 3000,
        num_bars: 16,
        force_fetch: !!forceFetch,
      });
      _ROS.footprintData = data;
      renderRosFootprint(data);
    } catch (err) {
      renderRosFootprint({ ok: false, error: _L('逐笔 Footprint 请求失败: ', 'Tick Footprint request failed: ') + err });
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = _L('拉取最新真实逐笔 Footprint', 'Fetch Latest Tick Footprint'); }
    }
  };

  window.rosRunFactorTreeEval = async function rosRunFactorTreeEval() {
    const btn = $('btnRosFactorTree');
    if (btn) { btn.disabled = true; btn.textContent = _L('因子库树评估中…', 'Evaluating Factor Tree…'); }
    try {
      const horizon = Number(typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosHorizon') : _ROS.forwardHorizon) || 4;
      const area = $('rosCorrFormulas');
      const customLines = area ? area.value.split(/\r?\n/).map((l) => l.trim()).filter(Boolean) : [];
      const payload = {
        market: _ROS.market,
        symbol: _ROS.symbol,
        interval: _ROS.interval,
        limit: _ROS.limit,
        forward_horizon: horizon,
      };
      if (customLines.length >= 2) payload.formulas = customLines;
      const data = await _rosPost('/api/research/factor/tree-eval', payload);
      _ROS.factorTreeData = data;
      renderRosFactorTree(data);
    } catch (err) {
      renderRosFactorTree({ ok: false, error: _L('因子库树评估失败: ', 'Factor tree evaluation failed: ') + err });
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = _L('运行防泄漏树模型评估因子库', 'Run Leak-Free Tree Factor Pool'); }
    }
  };

  window.rosRunFeatures = async function rosRunFeatures() {
    const btn = $('btnRosRunFeatures');
    const heroBtn = $('btnRosHeroRun');
    if (btn) { btn.disabled = true; btn.classList.add('is-busy'); }
    if (heroBtn && _ROS.step === 'features') heroBtn.classList.add('is-busy');
    if (typeof pqSetLoading === 'function' && !_ROS.featuresData) pqSetLoading('rosCanvasStage', true, _L('正在构建订单流筹码分布与防泄漏树模型特征筛查…', 'Computing Volume Profile & leak-free tree features…'));
    try {
      const bins = Number(($('rosVpBinsInput') || {}).value) || 28;
      const horizon = Number(typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosHorizon') : _ROS.forwardHorizon) || 4;
      const data = await _rosPost('/api/research/features', {
        market: _ROS.market,
        symbol: _ROS.symbol,
        interval: _ROS.interval,
        limit: _ROS.limit,
        num_bins: bins,
        forward_horizon: horizon,
      });
      _ROS.featuresData = data;
      _setStatusBanner(data.data_meta, data.ok ? '' : data.error);
      renderRosFeatures(data);
    } catch (err) {
      _setStatusBanner(null, _L('筹码与特征分析失败: ', 'Features request failed: ') + err);
    } finally {
      if (btn) { btn.disabled = false; btn.classList.remove('is-busy'); }
      if (heroBtn) heroBtn.classList.remove('is-busy');
      if (typeof pqSetLoading === 'function') pqSetLoading('rosCanvasStage', false);
    }
  };

  window.rosRunFactorLab = async function rosRunFactorLab(opts) {
    const btn = $('btnRosRunFactor');
    const heroBtn = $('btnRosHeroRun');
    const forceOverlay = Boolean(opts && opts.showOverlay);
    if (btn) { btn.disabled = true; btn.classList.add('is-busy'); }
    if (heroBtn && _ROS.step === 'factor') heroBtn.classList.add('is-busy');
    if (typeof pqSetLoading === 'function' && (forceOverlay || !_ROS.factorData)) {
      pqSetLoading('rosCanvasStage', true, (opts && opts.loadingText) || _L('正在执行单因子 AST 体检与滚动 RankIC 评估…', 'Evaluating factor formula & rolling RankIC…'));
    }
    try {
      const inp = $('rosFormulaInput');
      if (inp && inp.value.trim()) _ROS.formula = inp.value.trim();
      const horizon = Number(typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosHorizon') : _ROS.forwardHorizon) || 4;
      const rollWin = Number(typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosRollWin') : _ROS.rollingWindow) || 40;
      _ROS.forwardHorizon = horizon;
      _ROS.rollingWindow = rollWin;
      const data = await _rosPost('/api/research/factor/evaluate', {
        market: _ROS.market,
        symbol: _ROS.symbol,
        interval: _ROS.interval,
        limit: _ROS.limit,
        formula: _ROS.formula,
        forward_horizon: horizon,
        rolling_window: rollWin,
      });
      _ROS.factorData = data;
      // 因子体检完成后自动将显著因子的真实经济方向同步至快速回测方向选择器，避免反向有效因子被按 +1 硬跑成巨亏
      if (data && data.ok && typeof pqSelectSetValue === 'function') {
        const ric = Number((data.metrics && data.metrics.rank_ic) || data.rank_ic || 0);
        if (Math.abs(ric) >= 0.015) {
          pqSelectSetValue('pqRosSimDir', ric < 0 ? '-1' : '1');
        }
      }
      _setStatusBanner(data.data_meta, data.ok ? '' : data.error);
      renderRosFactorLab(data);
      return data;
    } catch (err) {
      const msg = String((err && err.message) || err || 'unknown error');
      _setStatusBanner(null, _L('因子体检失败: ', 'Factor Lab failed: ') + msg);
      return { ok: false, error: msg };
    } finally {
      if (btn) { btn.disabled = false; btn.classList.remove('is-busy'); }
      if (heroBtn) heroBtn.classList.remove('is-busy');
      if (typeof pqSetLoading === 'function') pqSetLoading('rosCanvasStage', false);
    }
  };

  window.rosRunCorrelation = async function rosRunCorrelation() {
    const area = $('rosCorrFormulas');
    const lines = (area ? area.value : _ROS.corrSelected.join('\n'))
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter(Boolean);
    if (lines.length < 2) {
      renderRosCorrelationMatrix({ ok: false, error: _L('请至少输入 2 条因子公式（每行一条）', 'Enter at least 2 factor formulas (one per line)') });
      return;
    }
    try {
      const data = await _rosPost('/api/research/factor/correlation', {
        market: _ROS.market,
        symbol: _ROS.symbol,
        interval: _ROS.interval,
        limit: _ROS.limit,
        formulas: lines,
      });
      _ROS.corrData = data;
      renderRosCorrelationMatrix(data);
    } catch (err) {
      renderRosCorrelationMatrix({ ok: false, error: _L('相关性计算失败: ', 'Correlation calculation failed: ') + err });
    }
  };

  window.rosSaveCurrentFactor = async function rosSaveCurrentFactor() {
    if (!_ROS.factorData || !_ROS.factorData.ok) {
      await rosRunFactorLab();
    }
    if (!_ROS.factorData || !_ROS.factorData.ok) return;
    const fd = _ROS.factorData;
    const payload = {
      name: fd.formula.slice(0, 38),
      formula: fd.formula,
      market: _ROS.market,
      symbol: _ROS.symbol,
      interval: _ROS.interval,
      forward_horizon: fd.forward_horizon,
      compass_score: (fd.compass && fd.compass.score) || 0,
      verdict: (fd.compass && fd.compass.verdict) || 'weak',
      verdict_cn: (fd.compass && fd.compass.verdict_cn) || '',
      metrics: fd.metrics || {},
    };
    const res = await _rosPost('/api/research/factor/save', payload);
    if (res && res.ok) {
      _ROS.savedRuns = res.runs || [];
      renderRosSavedRuns();
      const fb = $('rosFactorSaveFeedback');
      if (fb) {
        fb.textContent = _L('✓ 已存入 Saved Runs', '✓ Saved to Runs');
        setTimeout(() => { fb.textContent = ''; }, 2600);
      }
    }
  };

  window.rosLoadSavedRun = async function rosLoadSavedRun(runId) {
    const rid = String(runId || '').trim();
    if (!rid) return;
    if (_ROS.savedRunBusy && _ROS.savedRunBusy[rid]) return;
    let hit = (_ROS.savedRuns || []).find((r) => String(r.run_id || '') === rid);
    if (!hit) {
      try {
        const syncResp = await fetch('/api/research/saved-runs', { cache: 'no-store' });
        if (syncResp.ok) {
          const syncJson = await syncResp.json();
          if (syncJson && syncJson.ok && Array.isArray(syncJson.runs)) {
            _ROS.savedRuns = syncJson.runs;
            hit = _ROS.savedRuns.find((r) => String(r.run_id || '') === rid);
          }
        }
      } catch (_) {}
    }
    if (!hit) {
      renderRosSavedRuns();
      _rosToast('warn', _L('未找到该因子存档', 'Saved Run Not Found'), _L('档案库已刷新，该记录可能已被移除。', 'The archive was refreshed; this run may have been removed.'));
      return;
    }

    _ROS.savedRunBusy = _ROS.savedRunBusy || {};
    _ROS.savedRunBusy[rid] = 'load';
    _ROS.activeSavedRunId = rid;
    _ROS.market = hit.market || _ROS.market;
    _ROS.userSelectedMarket = true;
    _ROS.symbol = hit.symbol || _ROS.symbol;
    _ROS.interval = hit.interval || _ROS.interval;
    _ROS.formula = hit.formula || _ROS.formula;
    const savedHorizon = Number(hit.forward_horizon);
    if (Number.isFinite(savedHorizon) && savedHorizon >= 1) {
      _ROS.forwardHorizon = savedHorizon;
    }

    const inp = $('rosFormulaInput');
    if (inp) inp.value = _ROS.formula;
    const simInp = $('rosSimFormula');
    if (simInp) simInp.value = _ROS.formula;
    _ROS.step = 'factor';
    _syncSimFrictionInputs(_ROS.market, true);
    _syncControls();
    renderRosSavedRuns();

    const metaLabel = `${_ROS.symbol} · ${_ROS.interval} · H=${_ROS.forwardHorizon}`;
    _rosToast('info', _L('正在回看存档因子', 'Loading Saved Factor'), `${hit.name || _ROS.formula} (${metaLabel})`);

    const scrollTarget = $('rosPane-factor') || $('rosFormulaInput');
    if (scrollTarget && typeof scrollTarget.scrollIntoView === 'function') {
      scrollTarget.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    try {
      const data = await rosRunFactorLab({
        showOverlay: true,
        loadingText: _L(`正在回看复现 ${metaLabel} 因子体检…`, `Reproducing factor run (${metaLabel})…`),
      });
      if (data && data.ok) {
        const sc = data.compass && Number.isFinite(Number(data.compass.score))
          ? ` · ${_L('罗盘评分', 'Score')} ${Number(data.compass.score).toFixed(1)}`
          : '';
        _rosToast('success', _L('已复现存档因子', 'Saved Factor Loaded'), `${metaLabel}${sc}`);
      } else {
        const errMsg = (data && data.error) || _L('因子回看失败，请检查数据或登录状态', 'Failed to reproduce saved factor');
        _rosToast('error', _L('因子回看失败', 'Load Failed'), errMsg);
      }
    } finally {
      delete _ROS.savedRunBusy[rid];
      renderRosSavedRuns();
    }
  };

  window.rosDeleteSavedRun = async function rosDeleteSavedRun(runId) {
    const rid = String(runId || '').trim();
    if (!rid) return;
    _ROS.savedRunBusy = _ROS.savedRunBusy || {};
    if (_ROS.savedRunBusy[rid]) return;
    const hit = (_ROS.savedRuns || []).find((r) => String(r.run_id || '') === rid);
    _ROS.savedRunBusy[rid] = 'delete';
    renderRosSavedRuns();
    try {
      const res = await _rosPost('/api/research/factor/delete', { run_id: rid });
      if (res && res.ok) {
        if (_ROS.activeSavedRunId === rid) _ROS.activeSavedRunId = null;
        _ROS.savedRuns = Array.isArray(res.runs)
          ? res.runs
          : (_ROS.savedRuns || []).filter((r) => String(r.run_id || '') !== rid);
        const label = hit ? `${hit.symbol || ''} ${hit.interval || ''}`.trim() : rid;
        if (res.deleted === false) {
          _rosToast('warn', _L('档案列表已同步', 'Archive Synced'), _L('该记录已不存在，已更新最新存档列表。', 'Run was already removed; list refreshed.'));
        } else {
          _rosToast('success', _L('已删除因子存档', 'Saved Run Deleted'), label || _L('记录已从档案库移除', 'Removed from archive'));
        }
      } else {
        const errMsg = (res && res.error) || _L('删除请求未成功，请检查登录状态或稍后重试', 'Delete request failed');
        _setStatusBanner(null, _L('删除因子存档失败: ', 'Delete failed: ') + errMsg);
        _rosToast('error', _L('删除失败', 'Delete Failed'), errMsg);
      }
    } catch (err) {
      const errMsg = String((err && err.message) || err || _L('网络异常', 'Network error'));
      _setStatusBanner(null, _L('删除因子存档失败: ', 'Delete failed: ') + errMsg);
      _rosToast('error', _L('删除失败', 'Delete Failed'), errMsg);
    } finally {
      delete _ROS.savedRunBusy[rid];
      renderRosSavedRuns();
    }
  };

  window.rosRunRegime = async function rosRunRegime() {
    const btn = $('btnRosRunRegime');
    const heroBtn = $('btnRosHeroRun');
    if (btn) { btn.disabled = true; btn.classList.add('is-busy'); }
    if (heroBtn && _ROS.step === 'regime') heroBtn.classList.add('is-busy');
    if (typeof pqSetLoading === 'function' && !_ROS.regimeData) pqSetLoading('rosCanvasStage', true, _L('正在运行 4-State HMM 隐马尔可夫市场体制识别…', 'Running 4-state HMM market regime clustering…'));
    try {
      const data = await _rosPost('/api/research/regime', {
        market: _ROS.market,
        symbol: _ROS.symbol,
        interval: _ROS.interval,
        limit: _ROS.limit,
        formula: _ROS.formula,
      });
      _ROS.regimeData = data;
      _setStatusBanner(data.data_meta, data.ok ? '' : data.error);
      renderRosRegime(data);
    } catch (err) {
      _setStatusBanner(null, _L('市场体制分析失败: ', 'Regime analysis failed: ') + err);
    } finally {
      if (btn) { btn.disabled = false; btn.classList.remove('is-busy'); }
      if (heroBtn) heroBtn.classList.remove('is-busy');
      if (typeof pqSetLoading === 'function') pqSetLoading('rosCanvasStage', false);
    }
  };

  window.rosSendFactorToSim = function rosSendFactorToSim() {
    const inp = $('rosFormulaInput');
    if (inp && inp.value.trim()) _ROS.formula = inp.value.trim();
    _ROS.step = 'cta';
    _syncControls();
    rosRunCtaPipeline();
  };

  window.rosSendFactorToFastBacktest = function rosSendFactorToFastBacktest() {
    const inp = $('rosFormulaInput');
    if (inp && inp.value.trim()) _ROS.formula = inp.value.trim();
    const simInp = $('rosSimFormula');
    if (simInp && _ROS.formula) simInp.value = _ROS.formula;
    _ROS.step = 'simulation';
    _syncControls();
    rosRunSimulation();
  };

  window.rosToggleSimFriction = function rosToggleSimFriction() {
    const box = $('rosSimFrictionGrid');
    const btn = $('btnRosSimFrictionToggle');
    if (!box) return;
    const isHidden = box.style.display === 'none' || !box.style.display;
    box.style.display = isHidden ? 'block' : 'none';
    if (btn) btn.setAttribute('aria-expanded', isHidden ? 'true' : 'false');
  };

  window.rosOnSimDateInput = function rosOnSimDateInput() {
    const sEl = $('rosSimStartDate');
    const eEl = $('rosSimEndDate');
    _ROS.simStartDate = sEl ? String(sEl.value || '').trim() : '';
    _ROS.simEndDate = eEl ? String(eEl.value || '').trim() : '';
    _ROS.simPresetDays = (_ROS.simStartDate || _ROS.simEndDate) ? 'custom' : 'all';
    _ensureSimDateRangeBar();
  };

  window.rosSetSimDatePreset = function rosSetSimDatePreset(preset) {
    _ROS.simPresetDays = String(preset || 'all');
    if (_ROS.simPresetDays === 'all') {
      _ROS.simStartDate = '';
      _ROS.simEndDate = '';
    } else {
      const days = Math.max(1, Number(_ROS.simPresetDays) || 30);
      const avail = _ROS.simAvailRange || {};
      const endDt = avail.max_date ? new Date(avail.max_date + 'T00:00:00Z') : new Date();
      const startDt = new Date(endDt.getTime() - days * 86400000);
      const fmt = (d) => d.toISOString().slice(0, 10);
      _ROS.simEndDate = fmt(endDt);
      _ROS.simStartDate = avail.min_date && fmt(startDt) < avail.min_date ? avail.min_date : fmt(startDt);
    }
    _ensureSimDateRangeBar();
    rosRunSimulation();
  };

  window.rosRunSimulation = async function rosRunSimulation() {
    _ensureSimDateRangeBar();
    const btn = $('btnRosRunSim');
    const heroBtn = $('btnRosHeroRun');
    if (btn) { btn.disabled = true; btn.classList.add('is-busy'); }
    if (heroBtn && _ROS.step === 'simulation') heroBtn.classList.add('is-busy');
    if (typeof pqSetLoading === 'function' && !_ROS.simData) {
      pqSetLoading('rosCanvasStage', true, _L('正在运行两阶段快速回测与高保真实盘仿真…', 'Running Stage A fast backtest & Stage B simulation…'));
    }
    const t0 = performance.now();
    try {
      const simInp = $('rosSimFormula');
      if (simInp && simInp.value.trim()) _ROS.formula = simInp.value.trim();
      const sEl = $('rosSimStartDate');
      const eEl = $('rosSimEndDate');
      if (sEl) _ROS.simStartDate = String(sEl.value || '').trim();
      if (eEl) _ROS.simEndDate = String(eEl.value || '').trim();
      const num = (id, def) => {
        const el = $(id);
        const v = el ? Number(el.value) : NaN;
        return Number.isFinite(v) ? v : def;
      };
      const optNum = (id) => {
        const el = $(id);
        if (!el || String(el.value == null ? '' : el.value).trim() === '') return null;
        const v = Number(el.value);
        return Number.isFinite(v) ? v : null;
      };
      const dir = Number(typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosSimDir') : 1) || 1;
      const allowShort = (typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosSimShort') : '1') !== '0';
      const hasCustomDate = Boolean(_ROS.simStartDate || _ROS.simEndDate);

      const data = await _rosPost('/api/research/simulate', {
        market: _ROS.market,
        symbol: _ROS.symbol,
        interval: _ROS.interval,
        limit: hasCustomDate ? Math.max(_ROS.limit || 1500, 12000) : _ROS.limit,
        start_date: _ROS.simStartDate || null,
        end_date: _ROS.simEndDate || null,
        formula: _ROS.formula,
        entry_z: num('rosSimEntryZ', 1.15),
        exit_z: num('rosSimExitZ', 0.25),
        signal_direction: dir,
        allow_short: allowShort,
        taker_fee_bps: optNum('rosSimTakerBps'),
        maker_fee_bps: optNum('rosSimMakerBps'),
        base_spread_bps: optNum('rosSimSpreadBps'),
        queue_fill_prob: num('rosSimQueueFill', 0.80),
        funding_annual_bps: optNum('rosSimFundingBps'),
        high_vol_scale: num('rosSimHighVolScale', 0.35),
        max_dd_halt_pct: num('rosSimMaxDdHalt', 20.0),
      });
      _ROS.simLastRttMs = Math.round(performance.now() - t0);
      _ROS.simData = data;
      _setStatusBanner(data.data_meta, data.ok ? '' : data.error);
      renderRosSimulation(data);
    } catch (err) {
      _setStatusBanner(null, _L('两阶段回测请求失败: ', 'Fast backtest request failed: ') + err);
    } finally {
      if (btn) { btn.disabled = false; btn.classList.remove('is-busy'); }
      if (heroBtn) heroBtn.classList.remove('is-busy');
      if (typeof pqSetLoading === 'function') pqSetLoading('rosCanvasStage', false);
    }
  };

  /* ==================== AI 中央科研调度台渲染与精密水平轨道 ==================== */
  const _ROS_STAGE_SHORT = {
    warehouse: { cn: '数据仓', en: 'Warehouse' },
    cross_sectional: { cn: '截面赛马', en: 'Cross-Sec' },
    footprint: { cn: 'Footprint', en: 'Footprint' },
    factor_tree: { cn: '不公平进化', en: 'Asymmetric' },
    regime: { cn: 'HMM 体制', en: 'HMM Regime' },
    cta_opt: { cn: '风控×盲测', en: 'Risk×Blind' },
    llm_audit: { cn: '红队审讯', en: 'Red-Team' },
  };

  // 时间必须带时区。拒绝未来时间，以及会被浏览器自动进位的无效日期。
  function _dispatcherTime(value) {
    if (typeof value !== 'string' || !/^\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)) return '';
    const ms = Date.parse(value);
    if (!Number.isFinite(ms) || ms > Date.now() || new Date(value.slice(0, 10)).toISOString().slice(0, 10) !== value.slice(0, 10)) return '';
    return new Date(ms).toISOString().slice(0, 19).replace('T', ' ') + ' UTC';
  }

  let _deployingChampion = false;
  function _championEvidence(st, sh) {
    const rep = st?.latest_report;
    const champ = rep?.evolution?.champion;
    const recipe = champ?.recipe;
    const blind = rep?.evolution?.cross_market_blind;
    const gates = rep?.cta_optimization?.scientific_validation_gates;
    const hasText = value => typeof value === 'string' && !!value.trim();
    if (st?.ok !== true || st.running !== false || st.config_valid !== true || !hasText(st.config_revision) ||
        sh?.ok !== true || sh.state_current !== true || !Number.isSafeInteger(sh.state_generation) ||
        typeof sh.deployment_id !== 'string' || (!!sh.recipe !== !!sh.deployment_id) ||
        rep?.ok !== true || !_dispatcherTime(rep.finished_utc) || !hasText(rep.run_id) ||
        rep.requires_revalidation || rep.synthetic || rep.diagnostic_only !== false || rep.warehouse?.synthetic !== false ||
        !hasText(rep.warehouse.source) || !/^duckdb:.+/.test(rep.warehouse.source) ||
        /synthetic|benchmark|unavailable/i.test(rep.warehouse.source) ||
        !hasText(rep.data_snapshot_id) || rep.data_snapshot_id !== rep.warehouse.data_snapshot_id ||
        rep.cta_optimization?.passed_oos_gate !== true || gates?.all_passed !== true ||
        gates.bar_availability?.verified !== true || gates.block_reasons?.length ||
        rep.evolution?.anti_degeneracy_verified !== true || rep.evolution.promotion_tier === 'REVALIDATION_REQUIRED' ||
        blind?.status !== 'evaluated' || (blind.is_hard_gate && blind.cross_market_passed !== true)) return null;

    // 本轮挑战者即使通过检验也未必赢过现任冠军。只接受同市场、同周期仍在榜的冠军。
    const current = st.evolution?.champions?.[`${rep.market}:${rep.interval}`];
    if (!['tradfi', 'tradfi_50', 'crypto', 'crypto_broad'].includes(rep.market) || !hasText(rep.interval) ||
        champ?.market !== rep.market || champ.interval !== rep.interval || !hasText(champ.fingerprint) ||
        !hasText(champ.data_snapshot_id) || champ.promotion_tier !== 'BACKTEST_SURVIVOR' ||
        champ.anti_degeneracy_verified !== true || champ.bar_availability_verified !== true ||
        champ.live_execution_enabled !== false || JSON.stringify(champ) !== JSON.stringify(current) ||
        champ.requires_revalidation || champ.synthetic || champ.diagnostic_only ||
        (rep.evolution.promoted && rep.data_snapshot_id !== champ.data_snapshot_id) ||
        (recipe?.w_carry != null && !Number.isFinite(recipe.w_carry)) ||
        (recipe?.corr_cluster_threshold != null && !Number.isFinite(recipe.corr_cluster_threshold)) ||
        !hasText(recipe?.id) || typeof recipe.mtf_trend_filter !== 'boolean' ||
        !Number.isInteger(recipe.top_k) || recipe.top_k < 1 || recipe.top_k > 15 ||
        !Number.isInteger(recipe.rebalance_bars) || recipe.rebalance_bars < 1 || recipe.rebalance_bars > 48 ||
        recipe.no_trade_band < 0 || recipe.no_trade_band > 0.20 ||
        recipe.high_vol_scale < 0.1 || recipe.high_vol_scale > 1 ||
        ![recipe.w_csmom, recipe.w_tsmom, recipe.w_orderflow, recipe.w_oi_fr, recipe.no_trade_band,
          recipe.high_vol_scale, champ.oos_sharpe, champ.oos_return_pct].every(Number.isFinite)) return null;
    return JSON.stringify([st.config_revision, rep.run_id, rep.data_snapshot_id, rep.finished_utc,
      champ, sh.deployment_id, sh.state_generation, sh.recipe]);
  }

  function _renderDispatcherEvidence(st, ed) {
    const box = $('rosDispEvidence');
    if (!box) return;
    const unknown = _L('时间未知', 'Time unknown');
    const check = st.last_check;
    const checkTime = _dispatcherTime(check?.finished_utc);
    const eventTime = _dispatcherTime(ed?.last_event?.timestamp_utc);
    const report = st.latest_report?.ok === false ? null : st.latest_report;
    const reportTime = _dispatcherTime(report?.finished_utc);
    const result = {
      completed: _L('检查完成', 'Check completed'),
      unchanged: _L('相同输入已试过，跳过本轮', 'Same input already tested, skipped'),
      revalidation: _L('核验依据变化，已隔离待复核', 'Validation inputs changed, held for review'),
      failed: _L('检查失败', 'Check failed'),
      blocked: _L('检查受阻，未生成新报告', 'Check blocked, no new report'),
      stale: _L('行情未更新，未重试旧数据', 'Market data stale, no rerun'),
    }[check?.status];
    const action = {
      triaged_no_tasks: _L('无获准任务，未筛选', 'No approved tasks, screening skipped'),
      paper_drift_audited: _L('已核查模拟盘漂移', 'Paper drift audited'),
      funnel_executed: _L('已执行筛选', 'Screening ran'),
      tripped: _L('触发熔断', 'Circuit breaker tripped'),
    }[ed?.last_action];
    const pending = ed?.pending_events;
    const queue = pending === 0 ? _L('暂无待处理事件', 'No pending events')
      : Number.isSafeInteger(pending) && pending > 0
        ? _L(`待处理事件 ${pending}`, `${pending} pending events`)
        : _L('待处理事件数未知', 'Pending count unknown');
    const gate = ed?.tripped === true ? _L('已熔断', 'Tripped')
      : ed?.exploration_suspended === true ? _L('已暂停新探索', 'Exploration paused') : '';
    const market = {
      tradfi: _L('美股', 'US'), tradfi_50: _L('美股宽池', 'US broad'),
      crypto: _L('加密', 'Crypto'), crypto_broad: _L('加密宽池', 'Crypto broad'),
      both: _L('美股与加密', 'US and crypto'),
    };
    const scope = [market[check?.market], check?.interval].filter(Boolean).join(' ');
    const row = (title, time, note, warn) =>
      `<strong>${_esc(title)}</strong><time>${time || unknown}</time><span class="${warn ? 'is-warn' : ''}">${_esc(note)}</span>`;
    const html =
      row(_L('最近检查', 'Last check'), checkTime,
        checkTime && typeof result === 'string' ? [scope, result].filter(Boolean).join(' · ') : _L('检查结果未知', 'Check outcome unknown'),
        ['failed', 'blocked', 'stale', 'revalidation'].includes(check?.status)) +
      row(_L('最近事件', 'Last event'), eventTime,
        [eventTime && typeof action === 'string' ? action : _L('处理结果未知', 'Outcome unknown'), gate, queue].filter(Boolean).join(' · '), !!gate) +
      row(_L('最后完整报告', 'Last full report'), reportTime,
        reportTime ? [market[report.market], report.interval, Number.isFinite(report.elapsed_sec) ? _fmtNum(report.elapsed_sec, 1) + 's' : ''].filter(Boolean).join(' · ') : '');
    if (box.innerHTML !== html) box.innerHTML = html;
  }

  function _renderRosAiDispatcher(st) {
    const unavailable = st?.ok !== true || typeof st.running !== 'boolean' ||
      !st.config || typeof st.config !== 'object' || Array.isArray(st.config);
    if (unavailable) st = { ok: false };
    _ROS.dispatcherStatus = st;
    const cfg = st.config || {};
    const readOnly = st.config_valid !== true || !st.config_revision;
    const dot = $('rosAiDispDot');
    const pill = $('rosAiDispStatusPill');
    const autoBtn = $('btnRosDispAutoToggle');
    const runBtn = $('btnRosDispRunNow');
    const stagesEl = $('rosAiDispStages');
    const detailEl = $('rosAiDispStageDetail');
    const briefEl = $('rosAiPlainBriefBox');
    const asymEl = $('rosAiAsymmetricBox');
    const repEl = $('rosAiDispReport');

    const chkInc = $('chkRosDispIncubate');
    if (chkInc) chkInc.checked = cfg.allow_factor_incubation !== false;
    const chkSh = $('chkRosDispAutoShadow');
    if (chkSh) chkSh.checked = Boolean(cfg.auto_shadow_sync);
    const edfsEl = $('rosEdfsMiniPill');
    const ed = st.edfs?.ok === true ? st.edfs : null;
    _renderDispatcherEvidence(st, ed);
    if (edfsEl) {
      const used = _fmtNum(ed?.daily_l1_trials, 0);
      const max = _fmtNum(ed?.max_daily_l1_trials, 0);
      const eff = _fmtNum(ed?.cumulative_effective_n, 1);
      const state = ed?.tripped ? _L('已熔断', 'Tripped') : ed?.state || _L('未知', 'Unknown');
      edfsEl.textContent = ed ? _L(
        `EDFS ${state} · 今日 L1 ${used}/${max} · 累计分母 N=${eff}`,
        `EDFS ${state} · Daily L1 ${used}/${max} · Eff N=${eff}`
      ) : _L('事件调度状态未知', 'Event scheduler status unknown');
      edfsEl.className = 'ros-m3-edfs-sub' + (ed?.tripped ? ' is-tripped' : '');
    }

    $('rosAiDispatcherCard')?.classList.toggle('is-unverified', unavailable);
    for (const id of ['pqRosDispMarket', 'pqRosDispCycle']) {
      const select = $(id);
      if (select) select.inert = readOnly;
    }
    for (const control of [chkInc, chkSh, autoBtn]) {
      if (control) control.disabled = readOnly;
    }
    if (unavailable) {
      if (runBtn) runBtn.disabled = true;
      if (dot) dot.className = 'ros-ai-dot is-idle';
      if (pill) {
        pill.className = 'ros-ai-status-txt';
        pill.textContent = _L('调度状态未知', 'Dispatcher status unknown');
      }
      for (const el of [detailEl, briefEl, asymEl, repEl]) {
        if (el) { el.replaceChildren(); el.style.display = 'none'; }
      }
      if (stagesEl) {
        stagesEl.innerHTML = `<div class="ros-m3-banner is-warn" style="grid-column:1/-1;margin:0"><span>${_L('调度台状态读取失败', 'Dispatcher load failed')}</span><button type="button" class="ros-m3-btn" data-ros-action="refresh-dispatcher">${_L('重试', 'Retry')}</button></div>`;
      }
      if (_ROS.shadowStatus) _renderRosShadowTrack(_ROS.shadowStatus);
      return;
    }

    if (typeof pqSelectSetValue === 'function') {
      if (cfg.market_mode) pqSelectSetValue('pqRosDispMarket', cfg.market_mode, false);
      if (cfg.cycle_minutes) pqSelectSetValue('pqRosDispCycle', String(cfg.cycle_minutes), false);
    }

    const running = !!st.running;
    const autoOn = !!cfg.auto_enabled;

    if (dot) {
      dot.className = 'ros-ai-dot ' + (running ? 'is-running' : (autoOn ? 'is-auto' : 'is-idle'));
    }
    if (pill) {
      if (running) {
        pill.className = 'ros-ai-status-txt is-running';
        pill.textContent = _L('正在执行 7 步全自动闭环…', 'Running 7-step autonomous pipeline…');
      } else if (autoOn) {
        pill.className = 'ros-ai-status-txt is-auto';
        const mins = Number.isFinite(st.next_auto_in_sec) ? Math.max(1, Math.ceil(st.next_auto_in_sec / 60)) : null;
        pill.textContent = mins
          ? _L(`自动巡航中 · 下轮约 ${mins} 分钟后`, `Auto-Cruise Active · Next in ~${mins}m`)
          : _L('已启用巡航 · 下次时间未知', 'Cruise enabled · Next check unknown');
      } else {
        pill.className = 'ros-ai-status-txt';
        pill.textContent = _L('待命中', 'Standby');
      }
    }
    if (pill && readOnly) pill.textContent += _L(' · 只读', ' · Read-only');
    if (autoBtn) {
      autoBtn.className = autoOn ? 'btn btn-sm ros-btn-auto is-active-auto' : 'btn btn-sm ros-btn-auto';
      autoBtn.innerHTML = `<span class="ros-cruise-dot" aria-hidden="true"></span><span>${autoOn ? _L('巡航已开', 'Cruise ON') : _L('7×24 自动巡航', '24/7 Cruise')}</span>`;
    }
    if (runBtn) {
      runBtn.disabled = running || readOnly || typeof cfg.use_llm !== 'boolean';
      runBtn.textContent = running ? _L('全自动执行中…', 'Running…') : _L('一键全自动运行', 'Run Full Pipeline');
    }

    const stages = (running ? st.active_run?.stages : st.latest_report?.stages) || [
      { id: 'warehouse', label_cn: '1. 富数据仓自检', label_en: '1. Warehouse Self-Check', status: 'pending', summary_cn: '自动巡检并补齐 L3 美股/加密富数据仓', summary_en: 'Inspect and replenish local L3 US/Crypto DuckDB warehouse' },
      { id: 'cross_sectional', label_cn: '2. 截面动量赛马', label_en: '2. Cross-Sectional Race', status: 'pending', summary_cn: '8 截面因子 80/20 盲测自动选强', summary_en: 'Rank 8 CS factors across 80/20 OOS split' },
      { id: 'footprint', label_cn: '3. 高频 Footprint', label_en: '3. Tick Footprint', status: 'pending', summary_cn: '1m/逐笔价值区偏移与扫止损检测', summary_en: 'Value Area migration & stop-sweep absorption scan' },
      { id: 'factor_tree', label_cn: '4. 因子树与去重', label_en: '4. Factor Tree & Dedup', status: 'pending', summary_cn: 'Embargo 树评估 + 自动剔除高相关冗余因子', summary_en: 'Embargo tree evaluation + collinearity pruning' },
      { id: 'regime', label_cn: '5. HMM 四体制', label_en: '5. HMM 4-State Regime', status: 'pending', summary_cn: '自动识别牛/熊/震荡/高波与推荐降杠杆', summary_en: 'Cluster Trend Up/Down/Range/High-Vol & scale risk' },
      { id: 'cta_opt', label_cn: '6. 组合风控×跨市场盲测', label_en: '6. Cluster Risk × Cross-Market Blind', status: 'pending', summary_cn: '相关性聚类去拥挤 + 正交 Carry + 跨市场零调参盲测 + 累计 DSR', summary_en: 'Cluster de-crowding + orthogonal Carry + cross-market zero-retune blind gate' },
      { id: 'llm_audit', label_cn: '7. 五维红队审讯', label_en: '7. 5-Point Red-Team Audit', status: 'pending', summary_cn: '反窥探/先验泄漏/跨市场/聚类/验毒五维冷酷审讯与提案', summary_en: '5-point red-team interrogation (anti-snooping, prior leakage, blind, parity)' },
    ];

    // 决定高亮哪一个节点显示完整单行详情（运行中自动追踪当前步；完成后支持用户点选）
    let activeStageObj = null;
    if (running) {
      activeStageObj = stages.find((s) => s.status === 'running') || stages.find((s) => s.status === 'done');
    } else if (_ROS.dispatcherSelectedStage) {
      activeStageObj = stages.find((s) => s.id === _ROS.dispatcherSelectedStage) || null;
    }

    if (stagesEl) {
      stagesEl.innerHTML = stages.map((s, idx) => {
        const cls = s.status === 'done' ? 'is-done' : (s.status === 'running' ? 'is-running' : (s.status === 'warn' ? 'is-warn' : 'is-pending'));
        const selCls = activeStageObj && activeStageObj.id === s.id ? ' is-selected' : '';
        const icon = s.status === 'done' ? '✓' : String(idx + 1);
        const stMap = _ROS_STAGE_SHORT[s.id];
        const shortName = stMap ? _L(stMap.cn, stMap.en) : _L(s.label_cn, s.label_en || s.id);
        const meta = s.status === 'done'
          ? (s.elapsed_ms ? (s.elapsed_ms / 1000).toFixed(1) + 's' : 'OK')
          : (s.status === 'running' ? _L('执行中', 'Running') : (s.status === 'warn' ? _L('跳过', 'Skip') : _L('待命', 'Idle')));
        const tipTxt = _L(s.summary_cn || '', s.summary_en || s.summary_cn || '');
        return `<button type="button" class="ros-rail-step ${cls}${selCls}" title="${_esc(tipTxt)}" data-ros-action="select-ai-stage" data-stage-id="${_esc(s.id)}">` +
          `<span class="ros-rail-line" aria-hidden="true"></span>` +
          `<span class="ros-rail-dot">${icon}</span>` +
          `<span class="ros-rail-name">${_esc(shortName)}</span>` +
          `<span class="ros-rail-meta">${_esc(meta)}</span>` +
          `</button>`;
      }).join('');
    }

    if (detailEl) {
      if (activeStageObj) {
        detailEl.style.display = 'flex';
        const dur = activeStageObj.elapsed_ms ? ` · ${(activeStageObj.elapsed_ms / 1000).toFixed(1)}s` : '';
        const stMap = _ROS_STAGE_SHORT[activeStageObj.id];
        const stLbl = _L(activeStageObj.label_cn, activeStageObj.label_en || (stMap ? stMap.en : activeStageObj.id));
        const stSum = _L(activeStageObj.summary_cn || '', activeStageObj.summary_en || activeStageObj.summary_cn || '');
        detailEl.innerHTML = `<span class="ros-rail-det-tag">${_esc(stLbl + dur)}</span><span class="ros-rail-det-txt">${_esc(stSum)}</span>`;
      } else {
        detailEl.style.display = 'none';
      }
    }

    const rep = st.latest_report;

    // 大白话 24h AI 托管战报（看不懂截面分析也能秒懂）
    if (briefEl) {
      const pb = rep && rep.plain_brief;
      if (pb && Array.isArray(pb.bullets_cn) && pb.bullets_cn.length) {
        briefEl.style.display = 'flex';
        const headTxt = _L(pb.headline_cn || '调度报告', pb.headline_en || pb.headline_cn || 'Dispatcher report');
        const bullets = _isEn() && Array.isArray(pb.bullets_en) && pb.bullets_en.length ? pb.bullets_en : pb.bullets_cn;
        briefEl.innerHTML =
          `<div class="ros-plain-brief-head">` +
            `<span class="pill pill-info">${_esc(_L('报告摘要', 'Report brief'))}</span>` +
            `<strong class="ros-plain-brief-title">${_esc(headTxt)}</strong>` +
          `</div>` +
          `<div class="ros-plain-brief-list">` +
            bullets.map((line, i) => `<div class="ros-plain-brief-item"><span class="ros-plain-num">${i + 1}</span><span>${_esc(line)}</span></div>`).join('') +
          `</div>`;
      } else {
        briefEl.style.display = 'none';
      }
    }

    // 不公平（非均匀择优）4 梯队因子进化调度看板（优先使用 st.asymmetric 实时态，确保人工干预即时联动统计与进度条）
    if (asymEl) {
      const repAsym = (rep && rep.asymmetric_dispatch) || null;
      const liveAsym = (st.asymmetric && Array.isArray(st.asymmetric.factors) && st.asymmetric.factors.length) ? st.asymmetric : null;
      const asym = liveAsym || repAsym || null;
      const factors = asym && Array.isArray(asym.factors) ? asym.factors : [];
      if (!asym || !factors.length) {
        asymEl.style.display = 'none';
      } else {
        asymEl.style.display = 'flex';
        const alloc = asym.budget_allocation || (repAsym && repAsym.budget_allocation) || { elite_pct: 65, challenger_pct: 25, probation_pct: 10, pruned_pct: 0 };
        const cnt = asym.counts || (repAsym && repAsym.counts) || { elite: 0, challenger: 0, probation: 0, pruned: 0 };
        const genNum = Number(asym.generation || (repAsym && repAsym.generation) || 0);
        const tel = asym.dynamic_telemetry || (repAsym && repAsym.dynamic_telemetry) || {};
        const incList = Array.isArray(repAsym && repAsym.newly_incubated)
          ? repAsym.newly_incubated
          : (Array.isArray(asym.newly_incubated) ? asym.newly_incubated : []);
        const tierLabel = (t) => {
          if (t === 'elite') return _L('精英 Elite', 'Elite');
          if (t === 'challenger') return _L('挑战', 'Challenger');
          if (t === 'probation') return _L('冷宫', 'Probation');
          return _L('淘汰 0%', 'Pruned 0%');
        };
        const tierPillCls = (t) => (t === 'elite' ? 'pill-gain' : (t === 'challenger' ? 'pill-info' : (t === 'probation' ? 'pill-warn' : 'pill-loss')));
        const originLabel = (o) => (o === 'ai_incubated' ? _L('LLM大模型新孵化', 'LLM Incubated') : _L('预设底座', 'Preset'));
        const slotLabel = (s) => (s === 'trend' ? _L('趋势槽', 'Trend') : (s === 'defensive' ? _L('防守槽', 'Defensive') : _L('通用槽', 'Universal')));

        const ePct = Math.max(0, Number(alloc.elite_pct || 0));
        const cPct = Math.max(0, Number(alloc.challenger_pct || 0));
        const pPct = Math.max(0, Number(alloc.probation_pct || 0));

        const confPct = Math.round(Number(tel.elite_confidence || 0) * 100);
        const blendPct = Math.round(Number(tel.recommended_elite_blend != null ? tel.recommended_elite_blend : 0.28) * 100);
        const protCnt = Number(tel.dormant_protected_count || 0);
        const panelN = Number(tel.panel_assets_checked || 1);
        const deltaSt = String(tel.data_delta_status || 'advanced');
        const activeReg = String(tel.active_regime || 'range');
        const deltaLbl = deltaSt === 'stale_window'
          ? _L('防空转冻结', 'Stale Frozen')
          : (deltaSt === 'regime_shift' ? _L('体制跳变', 'Regime Shift') : _L('增量推进', 'Active Delta'));
        const blendValCls = blendPct === 0 ? 'is-warn' : 'is-gain';
        const dynStripHtml = tel.version
          ? `<div class="ros-m3-metric-tiles">` +
              `<div class="ros-m3-tile"><span class="ros-m3-tile-k">${_esc(_L('体制槽与保底', 'REGIME VAULT'))}</span><b class="ros-m3-tile-v">${_esc(activeReg)}</b><span class="ros-m3-tile-s">${_esc(_L(`异体制豁免 ${protCnt} 条`, `${protCnt} protected`))}</span></div>` +
              `<div class="ros-m3-tile"><span class="ros-m3-tile-k">${_esc(_L('精英统计置信', 'ELITE CONF'))}</span><b class="ros-m3-tile-v">${confPct}%</b><span class="ros-m3-tile-s">${_esc(_L('80% 样本内体检', '80% IS audit'))}</span></div>` +
              `<div class="ros-m3-tile"><span class="ros-m3-tile-k">${_esc(_L('动态 CTA 注入', 'CTA BLEND'))}</span><b class="ros-m3-tile-v ${blendValCls}">${blendPct}%</b><span class="ros-m3-tile-s">${_esc(blendPct === 0 ? _L('弱信号收缩保护', 'Weak-SNR guard') : _L('置信度自适应', 'Conf-scaled'))}</span></div>` +
              `<div class="ros-m3-tile"><span class="ros-m3-tile-k">${_esc(_L('多标的联合池', 'PANEL AUDIT'))}</span><b class="ros-m3-tile-v">${panelN} ${_esc(_L('标的', 'assets'))}</b><span class="ros-m3-tile-s">${_esc(_L('跨资产同向校验', 'Cross-asset'))}</span></div>` +
              `<div class="ros-m3-tile"><span class="ros-m3-tile-k">${_esc(_L('增量防空转', 'DATA-DELTA'))}</span><b class="ros-m3-tile-v">${_esc(deltaLbl)}</b><span class="ros-m3-tile-s">UCB γ=${_fmtNum(tel.discount_gamma || 0.90, 2)}</span></div>` +
            `</div>`
          : '';

        const rowsHtml = factors.slice(0, 14).map((f) => {
          const fid = String(f.id || '');
          const tier = String(f.tier || 'probation');
          const psiV = Number(f.psi_median || 0);
          const psiCls = psiV < 0.10 ? 'pos' : (psiV >= 0.25 ? 'neg' : '');
          const isPruned = tier === 'pruned';
          const isElite = tier === 'elite';
          const slotTag = f.regime_slot ? ` · ${slotLabel(f.regime_slot)}` : '';
          const protTag = f.dormant_protected
            ? ` <span class="pill pill-info" style="font-size:10px;">${_esc(_L('体制保底', 'Vault'))}</span>`
            : '';
          const manualTag = f.manual_override
            ? ` <span class="pill pill-mute" style="font-size:10px;">${_esc(_L('人工锁定', 'Pinned'))}</span>`
            : '';
          const consSub = Number(f.panel_assets_checked || 1) >= 2
            ? `<div class="ros-asym-sub">${_L('同向一致', 'Panel')} ${Math.round(Number(f.panel_sign_consistency || 0) * 100)}%</div>`
            : '';
          const actBtns = isPruned
            ? `<button type="button" class="ros-asym-act-btn is-revive" data-ros-action="asym-factor-action" data-factor-id="${_esc(fid)}" data-factor-op="revive">${_esc(_L('复活', 'Revive'))}</button>`
            : (isElite ? '' : `<button type="button" class="ros-asym-act-btn is-elite" data-ros-action="asym-factor-action" data-factor-id="${_esc(fid)}" data-factor-op="pin_elite">${_esc(_L('置顶精英', 'Pin'))}</button>`) +
              `<button type="button" class="ros-asym-act-btn is-prune" data-ros-action="asym-factor-action" data-factor-id="${_esc(fid)}" data-factor-op="prune">${_esc(_L('剔除', 'Prune'))}</button>`;
          const clearBtn = f.manual_override
            ? `<button type="button" class="ros-asym-act-btn" data-ros-action="asym-factor-action" data-factor-id="${_esc(fid)}" data-factor-op="clear">${_esc(_L('自动', 'Auto'))}</button>`
            : '';
          return `<tr class="ros-asym-row-${_esc(tier)}">` +
            `<td class="ros-asym-name-cell"><b>${_esc(_L(f.name_cn || fid, f.name_en || fid))}</b><div class="ros-asym-sub">${_esc(originLabel(f.origin) + slotTag)}${protTag}${manualTag}</div></td>` +
            `<td class="ros-asym-tier-cell"><span class="pill ${tierPillCls(tier)}">${_esc(tierLabel(tier))}</span></td>` +
            `<td><b>${_fmtNum(f.budget_share_pct, 1)}%</b><div class="ros-asym-sub">${_L('策略权重', 'Strat Wt')} ${_fmtNum(f.strategy_weight_pct, 1)}%</div></td>` +
            `<td>${Number(f.is_rank_ic || 0) >= 0 ? '+' : ''}${_fmtNum(f.is_rank_ic, 3)} / ${_fmtNum(f.is_rank_icir, 2)}${consSub}</td>` +
            `<td><span class="${psiCls}">${psiV.toFixed(3)}</span><div class="ros-asym-sub">HL ${_fmtNum(f.half_life_bars, 1)}b</div></td>` +
            `<td class="ros-asym-reason">${_esc(_L(f.reason_cn || '', f.reason_en || f.reason_cn || ''))}</td>` +
            `<td class="ros-asym-acts"><div class="ros-asym-acts-flex">${actBtns}${clearBtn}</div></td>` +
          `</tr>`;
        }).join('');

        asymEl.innerHTML =
          `<div class="ros-asym-head">` +
            `<div>` +
              `<div class="ros-asym-title">${_esc(_L(`动态不公平择优因子进化 2.0 · Gen #${genNum}`, `Dynamic Asymmetric Factor Evolution 2.0 · Gen #${genNum}`))}</div>` +
              `<div class="ros-asym-desc">${_esc(_L('体制分槽防误杀 × 置信度自适应收缩 × 跨标的联合体检 × 折扣 UCB 防空转，高漂移/冗余因子立即剥夺至 0%', 'Regime Vault protection × Confidence shrinkage × Multi-asset panel audit × Discounted UCB; drifting/redundant factors drop to 0%'))}</div>` +
            `</div>` +
            `<div class="ros-asym-badges">` +
              `<span class="pill pill-gain">${_esc(_L(`精英 ${cnt.elite || 0} (${ePct.toFixed(0)}%)`, `Elite ${cnt.elite || 0} (${ePct.toFixed(0)}%)`))}</span>` +
              `<span class="pill pill-info">${_esc(_L(`挑战 ${cnt.challenger || 0} (${cPct.toFixed(0)}%)`, `Challenger ${cnt.challenger || 0} (${cPct.toFixed(0)}%)`))}</span>` +
              `<span class="pill pill-warn">${_esc(_L(`冷宫 ${cnt.probation || 0} (${pPct.toFixed(0)}%)`, `Probation ${cnt.probation || 0} (${pPct.toFixed(0)}%)`))}</span>` +
              `<span class="pill pill-loss">${_esc(_L(`淘汰 ${cnt.pruned || 0} (0%)`, `Pruned ${cnt.pruned || 0} (0%)`))}</span>` +
              (incList.length ? `<span class="pill pill-info">${_esc(_L(`报告内新孵化 +${incList.length}`, `Incubated +${incList.length}`))}</span>` : '') +
            `</div>` +
          `</div>` +
          dynStripHtml +
          `<div class="ros-asym-bar" aria-label="Asymmetric budget allocation">` +
            (ePct > 0.5 ? `<div class="ros-asym-seg ros-asym-seg-elite" style="flex:${ePct.toFixed(1)}"></div>` : '') +
            (cPct > 0.5 ? `<div class="ros-asym-seg ros-asym-seg-challenger" style="flex:${cPct.toFixed(1)}"></div>` : '') +
            (pPct > 0.5 ? `<div class="ros-asym-seg ros-asym-seg-probation" style="flex:${pPct.toFixed(1)}"></div>` : '') +
          `</div>` +
          `<div class="ros-asym-table-wrap">` +
            `<table class="ros-table ros-asym-table">` +
              `<thead><tr>` +
                `<th>${_esc(_L('因子与来源', 'Factor & Origin'))}</th>` +
                `<th>${_esc(_L('梯队', 'Tier'))}</th>` +
                `<th>${_esc(_L('不公平配额', 'Asym Budget'))}</th>` +
                `<th>${_esc(_L('IS RankIC / ICIR', 'IS RankIC / ICIR'))}</th>` +
                `<th>${_esc(_L('PSI / 半衰期', 'PSI / HL'))}</th>` +
                `<th>${_esc(_L('晋级 / 淘汰依据', 'Evolution Reason'))}</th>` +
                `<th>${_esc(_L('人工管控', 'Controls'))}</th>` +
              `</tr></thead>` +
              `<tbody>${rowsHtml}</tbody>` +
            `</table>` +
          `</div>`;
      }
    }

    if (repEl) {
      if (!rep || !rep.ok) {
        repEl.style.display = 'none';
      } else {
        repEl.style.display = 'flex';
        const audit = rep.ai_audit || {};
        const cta = rep.cta_optimization || {};
        const cs = rep.cross_sectional || {};
        const fp = rep.footprint || {};
        const reg = rep.regime || {};
        const gCls = audit.grade === 'PASS' ? 'is-strong' : (audit.grade === 'CAUTION' ? 'is-weak' : 'is-noise');
        const mktLbl = rep.market === 'tradfi_50'
          ? _L('美股 50 宽池', 'US 50 Broad')
          : (rep.market === 'tradfi'
            ? _L('美股 12 龙头', 'US 12 Leaders')
            : (rep.market === 'crypto_broad' ? _L('加密 36 合约宽池', 'Crypto 36 Broad') : _L('加密 12 币池', 'Crypto 12 Pool')));
        const whObj = rep.warehouse || {};
        const intAudit = whObj.data_integrity_audit || {};
        const govObj = audit.audit_governance || {};
        const stageWarns = Array.isArray(rep.stage_warnings) ? rep.stage_warnings : [];
        const propTxt = audit.proposal
          ? _L(`已推提案 ${audit.proposal.proposal_id} (${audit.proposal.symbol})`, `Proposal ${audit.proposal.proposal_id} (${audit.proposal.symbol})`)
          : _L('未触及实盘门禁 · 保持观察', 'Live gate untouched · Observing');
        const fpDirShort = fp.va_direction === 'up_shift'
          ? _L('价值区上移', 'VA Shift Up')
          : (fp.va_direction === 'down_shift' ? _L('价值区下移', 'VA Shift Down') : _L('价值区震荡', 'VA Range'));
        const hist = (st.history || []).slice(0, 6);
        const hypsRaw = (audit.next_math_hypotheses || []).slice(0, 3);
        const hypsEn = (audit.next_math_hypotheses_en || []).slice(0, 3);
        const hyps = hypsRaw.map((h, i) => _auditTextLocalized(h, hypsEn[i]));
        const headlineLoc = _auditTextLocalized(audit.headline || '', audit.headline_en || '');
        const leadHyp = hyps[0] || headlineLoc || _L('保持纯数学 80/20 盲测纪律，持续追踪摩擦损耗。', 'Maintain 80/20 OOS discipline and monitor friction drag.');
        const rtItems = Array.isArray(audit.red_team_interrogation) ? audit.red_team_interrogation : [];

        const histHtml = hist.length
          ? `<details class="ros-ai-hist"><summary>${_L(`查看五维红队审讯与历史巡航台账（${hist.length} 轮）`, `5-Point Red-Team Details & Cruise History (${hist.length} runs)`)}</summary>` +
            (rtItems.length
              ? `<div style="display:flex;flex-direction:column;gap:6px;margin:8px 0;">` +
                rtItems.map((it) => {
                  const stTag = String(it.status || 'WARN').toUpperCase();
                  const stCls = stTag === 'PASS' ? 'pill-gain' : (stTag === 'KILL' ? 'pill-loss' : 'pill-warn');
                  return `<div style="display:flex;gap:8px;align-items:flex-start;padding:6px 10px;border-radius:10px;background:var(--card-bg);border:1px solid var(--border);font-size:11.5px;">` +
                    `<span class="pill ${stCls}" style="flex-shrink:0;">${_esc(stTag)}</span>` +
                    `<div><b>${_esc(_L(it.title_cn || it.id, it.title_en || it.title_cn || it.id))}</b><div style="color:var(--muted);margin-top:2px;">${_esc(_L(it.detail_cn || '', it.detail_en || it.detail_cn || ''))}</div></div>` +
                  `</div>`;
                }).join('') +
                `</div>`
              : '') +
            (hyps.length
              ? `<div class="ros-ai-hyps-full">${hyps.map((h, i) => `<div><b>${_L(`硬核建议 ${i + 1}：`, `Hypothesis ${i + 1}: `)}</b>${_esc(h)}</div>`).join('')}</div>`
              : '') +
            `<table class="ros-split-table"><thead><tr><th>${_L('完成时间 (UTC)', 'Finished (UTC)')}</th><th>${_L('市场', 'Market')}</th><th>${_L('胜出数学配方', 'Winning Recipe')}</th><th>${_L('20% OOS 收益', '20% OOS Ret')}</th><th>${_L('20% Sharpe', '20% SR')}</th><th>${_L('总评', 'Grade')}</th><th>${_L('耗时', 'Elapsed')}</th></tr></thead><tbody>` +
            hist.map((h) => `<tr><td>${_esc(String(h.finished_utc || '').replace('T', ' '))}</td><td>${h.market === 'tradfi' ? _L('美股', 'US') : _L('加密', 'Crypto')}</td><td><b>${_esc(_recipeLabel(h.recipe_id, h.recipe_cn, h.recipe_en))}</b></td><td class="${h.oos_return_pct >= 0 ? 'pos' : 'neg'}">${h.oos_return_pct >= 0 ? '+' : ''}${_fmtNum(h.oos_return_pct, 2)}%</td><td>${_fmtNum(h.oos_sharpe, 2)}</td><td><b>${_esc(h.grade)}</b></td><td>${_fmtNum(h.elapsed_sec, 1)}s</td></tr>`).join('') +
            `</tbody></table></details>`
          : '';

        const leaderName = cs.leader ? _csFactorLabel(cs.leader.factor_id || cs.leader.id, cs.leader.name_cn) : 'CSMOM';
        const regName = _regimeLabel(reg.current_regime || reg.regime, reg.label_cn, reg.label_en);
        const rcpObj = cta.selected_recipe || {};
        const rcpName = _recipeLabel(rcpObj.id, rcpObj.label_cn, rcpObj.label_en);

        const riskL = cta.portfolio_risk_layer || {};
        const carryL = cta.orthogonal_carry_attribution || {};
        const execL = cta.execution_optimization || {};
        const evoObj = rep.evolution || {};
        const cmObj = evoObj.cross_market_blind || {};
        const trialsCnt = Number(evoObj.cumulative_trials || 0);
        const cmPill = cmObj.status === 'evaluated'
          ? `<span class="pill ${cmObj.cross_market_passed ? 'pill-gain' : 'pill-loss'}">${cmObj.cross_market_passed ? _L('跨市场盲测通过', 'Blind PASS') : _L('跨市场盲测枪毙', 'Blind KILL')}</span>`
          : `<span class="pill pill-mute">${_L('待同步对侧仓盲测', 'Pending Opp. Warehouse')}</span>`;

        const pillarsStripHtml =
          `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:8px;margin-top:8px;">` +
            `<div style="padding:8px 11px;border-radius:12px;background:var(--sub-bg);border:1px solid var(--border);font-size:11.5px;">` +
              `<div style="color:var(--muted);margin-bottom:3px;">${_L('Pillar A · 组合聚类风控', 'Pillar A · Cluster Risk')}</div>` +
              `<b>N_eff ${_fmtNum(riskL.avg_effective_n_bets, 2)}</b> · ${_L('抱团降权', 'Haircut')} -${_fmtNum(riskL.avg_crowding_haircut_pct, 1)}%` +
            `</div>` +
            `<div style="padding:8px 11px;border-radius:12px;background:var(--sub-bg);border:1px solid var(--border);font-size:11.5px;">` +
              `<div style="color:var(--muted);margin-bottom:3px;">${_L('Pillar B · 经济学正交 Carry', 'Pillar B · Orthogonal Carry')}</div>` +
              `<b>${_esc(carryL.carry_source || 'off')}</b> · r=${_fmtNum(carryL.momentum_vs_carry_corr, 2)} · ${_L(`震荡${carryL.range_active_bars || 0}根`, `Chop ${carryL.range_active_bars || 0}`)}` +
            `</div>` +
            `<div style="padding:8px 11px;border-radius:12px;background:var(--sub-bg);border:1px solid var(--border);font-size:11.5px;display:flex;flex-direction:column;gap:3px;">` +
              `<div style="color:var(--muted);">${_L('Pillar C · 跨市场盲测 & 累计 DSR', 'Pillar C · Cross-Market & DSR')}</div>` +
              `<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">${cmPill}<span>${_L(`累计 ${trialsCnt} 试`, `${trialsCnt} trials`)}</span></div>` +
            `</div>` +
            `<div style="padding:8px 11px;border-radius:12px;background:var(--sub-bg);border:1px solid var(--border);font-size:11.5px;">` +
              `<div style="color:var(--muted);margin-bottom:3px;">${_L('Pillar D · Maker/TWAP 省磨损', 'Pillar D · Execution Alpha')}</div>` +
              `<b class="pos">+${_fmtNum(execL.avg_saved_per_turn_bps, 1)} bp/次</b> · ${_L(`防插针 ${execL.pin_windows_guarded || 0} 次`, `Pin guards ${execL.pin_windows_guarded || 0}`)}` +
            `</div>` +
          `</div>`;

        const govBadges = [];
        if (rep.requires_revalidation || rep.diagnostic_only || whObj.synthetic !== false) {
          const status = rep.requires_revalidation ? _L('待复核', 'Pending review')
            : rep.diagnostic_only ? _L('仅供诊断', 'Diagnostic only') : _L('合成或来源未核实', 'Synthetic or unverified');
          govBadges.push(`<span class="pill pill-warn">${_esc(status)}</span>`);
        } else if (whObj.data_snapshot_id) {
          const splitSus = Array.isArray(intAudit.unadjusted_split_suspects) ? intAudit.unadjusted_split_suspects.length : 0;
          const intCls = splitSus > 0 ? 'pill-loss' : 'pill-gain';
          const intTxt = splitSus > 0
            ? _L(`数据体检：疑似未复权拆股 ${splitSus} 处`, `Data Audit: ${splitSus} Split Suspects`)
            : _L(`数据快照 ${whObj.data_snapshot_id}`, `Data snapshot ${whObj.data_snapshot_id}`);
          govBadges.push(`<span class="pill ${intCls}" style="font-size:11px;">${_esc(intTxt)}</span>`);
        }
        if (govObj.downgraded_by_rule) {
          govBadges.push(`<span class="pill pill-loss" style="font-size:11px;">${_esc(_L(`规则单调降级锁：${govObj.llm_raw_grade || 'PASS'} → ${govObj.final_grade || audit.grade}`, `Rule Downgrade Lock: ${govObj.llm_raw_grade || 'PASS'} → ${govObj.final_grade || audit.grade}`))}</span>`);
        }
        if (stageWarns.length > 0) {
          govBadges.push(`<span class="pill pill-warn" style="font-size:11px;" title="${_esc(stageWarns.map((w) => `${w.stage}: ${w.message}`).join(' | '))}">${_esc(_L(`阶段告警 ${stageWarns.length} 条`, `${stageWarns.length} Stage Warnings`))}</span>`);
        }
        const rtBadgesHtml = (rtItems.length || govBadges.length)
          ? `<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px;">` +
            govBadges.join('') +
            rtItems.map((it) => {
              const stTag = String(it.status || 'WARN').toUpperCase();
              const stCls = stTag === 'PASS' ? 'pill-gain' : (stTag === 'KILL' ? 'pill-loss' : 'pill-warn');
              const shortT = _L(it.title_cn || it.id, it.title_en || it.id).replace(/^\d+\.\s*/, '');
              return `<span class="pill ${stCls}" style="font-size:11px;" title="${_esc(_L(it.detail_cn || '', it.detail_en || ''))}">${_esc(stTag)} · ${_esc(shortT)}</span>`;
            }).join('') +
            `</div>`
          : '';

        repEl.innerHTML =
          `<div class="ros-ai-kpi-grid">` +
            `<div class="ros-ai-kpi">` +
              `<div class="ros-ai-kpi-lbl">${_L('截面领跑标的池', 'CS Leading Universe')} · ${_esc(mktLbl)}</div>` +
              `<div class="ros-ai-kpi-val">${_esc((cs.top_longs || []).join(' · ') || rep.anchor_symbol)}</div>` +
              `<div class="ros-ai-kpi-sub">${_L('领跑因子：', 'Top Factor: ')}${_esc(leaderName)} (IC ${_fmtNum(cs.leader && cs.leader.oos_ic, 3)})</div>` +
            `</div>` +
            `<div class="ros-ai-kpi">` +
              `<div class="ros-ai-kpi-lbl">${_L('高频 Footprint & HMM 体制', 'Footprint & HMM Regime')}</div>` +
              `<div class="ros-ai-kpi-val ${fp.va_direction === 'up_shift' ? 'pos' : (fp.va_direction === 'down_shift' ? 'neg' : '')}">${_esc(fpDirShort)} <span>${fp.poc_shift_bps >= 0 ? '+' : ''}${_fmtNum(fp.poc_shift_bps, 1)}bp</span></div>` +
              `<div class="ros-ai-kpi-sub">${_L('体制：', 'Regime: ')}<b style="color:${_safeColor(reg.color, 'var(--ink)')}">${_esc(regName)}</b> (${_fmtNum(reg.confidence_pct, 0)}%) · ${_L(`扫单 ${fp.stop_sweep_count || 0} 处`, `Sweeps ${fp.stop_sweep_count || 0}`)}</div>` +
            `</div>` +
            `<div class="ros-ai-kpi">` +
              `<div class="ros-ai-kpi-lbl">${_L('纯数学 CTA · 20% 硬锁盲测', 'Pure-Math CTA · 20% OOS')}</div>` +
              `<div class="ros-ai-kpi-val ${cta.oos_return_pct >= 0 ? 'pos' : 'neg'}">${cta.oos_return_pct >= 0 ? '+' : ''}${_fmtNum(cta.oos_return_pct, 2)}% <span>SR ${_fmtNum(cta.oos_sharpe, 2)}</span></div>` +
              `<div class="ros-ai-kpi-sub">${_L('配方：', 'Recipe: ')}${_esc(rcpName)} · MaxDD -${_fmtNum(cta.oos_max_dd_pct, 2)}%</div>` +
            `</div>` +
            `<div class="ros-ai-kpi">` +
              `<div class="ros-ai-kpi-lbl">${_L('数学风险桥减震 · 红队总评', 'Risk Bridge Cushion · Red-Team')}</div>` +
              `<div class="ros-ai-kpi-val"><span class="pos">-${_fmtNum(cta.bridge_dd_reduction_pct, 2)}% DD</span> <span class="ros-verdict-pill ${gCls}">${_esc(audit.grade || 'CAUTION')}</span></div>` +
              `<div class="ros-ai-kpi-sub">${_L('降换手', 'Turnover')} -${_fmtNum(cta.bridge_turnover_reduction_pct, 1)}% · ${_esc(propTxt)}</div>` +
            `</div>` +
          `</div>` +
          pillarsStripHtml +
          `<div class="ros-ai-foot-strip">` +
            `<div class="ros-ai-foot-note"><b>${_L('LLM大模型红队审讯结论：', 'LLM Red-Team Verdict: ')}</b>${_esc(headlineLoc)} — ${_esc(leadHyp)}${rtBadgesHtml}</div>` +
            histHtml +
          `</div>`;
      }
    }

    if (running) {
      if (!_ROS.dispatcherPollTimer) {
        _ROS.dispatcherPollTimer = setInterval(() => {
          if (typeof document !== 'undefined' && document.hidden) return;
          rosRefreshAiDispatcherStatus();
        }, 1500);
      }
    } else if (_ROS.dispatcherPollTimer) {
      clearInterval(_ROS.dispatcherPollTimer);
      _ROS.dispatcherPollTimer = null;
    }
    if (readOnly && asymEl) {
      asymEl.querySelectorAll('button').forEach(button => { button.disabled = true; });
    }
    if (_ROS.shadowStatus) _renderRosShadowTrack(_ROS.shadowStatus);
  }

  window.rosSelectAiStage = function rosSelectAiStage(stageId) {
    _ROS.dispatcherSelectedStage = (_ROS.dispatcherSelectedStage === stageId) ? null : stageId;
    if (_ROS.dispatcherStatus) _renderRosAiDispatcher(_ROS.dispatcherStatus);
  };

  let _dispatcherRequest = 0;
  let _dispatcherApplied = 0;
  window.rosRefreshAiDispatcherStatus = async function rosRefreshAiDispatcherStatus() {
    const request = ++_dispatcherRequest;
    try {
      const resp = await fetch('/api/research/dispatcher/status', { cache: 'no-store' });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const st = await resp.json();
      if (request < _dispatcherApplied) return;
      _dispatcherApplied = request;
      const wasRunning = Boolean(_ROS.dispatcherStatus && _ROS.dispatcherStatus.running);
      _renderRosAiDispatcher(st);
      // 当全自动跑完的瞬间，刷新一次当前研究台页签与 Saved Runs 仓状态
      if (wasRunning && st?.ok === true && !st.running && st.latest_report) {
        try {
          const ovResp = await fetch('/api/research/overview', { cache: 'no-store' });
          const ov = await ovResp.json();
          if (ov && ov.ok) {
            _ROS.savedRuns = ov.saved_runs || _ROS.savedRuns;
            _ROS.warehouse = ov.warehouse || _ROS.warehouse;
            renderRosWarehouseBadge(_ROS.warehouse);
            renderRosSavedRuns();
          }
        } catch (_) {}
      }
      return st;
    } catch (_) {
      if (request < _dispatcherApplied) return;
      _dispatcherApplied = request;
      _renderRosAiDispatcher(null);
    }
  };

  function _acceptDispatcherUpdate(previous, status) {
    if (!status || previous !== _ROS.dispatcherStatus) return rosRefreshAiDispatcherStatus();
    _dispatcherApplied = ++_dispatcherRequest;
    _renderRosAiDispatcher(status);
  }

  window.rosRunAiDispatcherNow = async function rosRunAiDispatcherNow() {
    const mkt = (typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosDispMarket') : _ROS.market) || _ROS.market;
    const btn = document.getElementById('btnRosDispRunNow');
    if (btn) { btn.disabled = true; btn.textContent = _L('启动全自动 7 步…', 'Starting 7-Step Pipeline…'); }
    try {
      const st = _ROS.dispatcherStatus;
      if (st?.config_valid !== true || !st.config_revision || typeof st.config?.use_llm !== 'boolean') {
        throw new Error(_L('请刷新调度设置后重新确认', 'Refresh settings and confirm again'));
      }
      const res = await _rosPost('/api/research/dispatcher/run-now', {
        market: mkt,
        interval: _ROS.interval,
        force_sync: false,
        expected_revision: st.config_revision,
        use_llm: st.config.use_llm,
      }, 30000);
      if (!res?.ok) throw new Error(res?.error || _L('未能启动', 'Start failed'));
      _acceptDispatcherUpdate(st, res.status);
    } catch (err) {
      _setStatusBanner(null, err.message);
      await rosRefreshAiDispatcherStatus();
    }
  };

  window.rosUpdateAiDispatcherConfig = async function rosUpdateAiDispatcherConfig(patch) {
    try {
      const st = _ROS.dispatcherStatus;
      if (st?.config_valid !== true || !st.config_revision) {
        throw new Error(_L('请刷新调度设置后重新确认', 'Refresh settings and confirm again'));
      }
      const res = await _rosPost('/api/research/dispatcher/config', { ...patch, expected_revision: st.config_revision });
      if (!res?.ok) throw new Error(res?.error || _L('设置未保存', 'Settings not saved'));
      _acceptDispatcherUpdate(st, res.status);
    } catch (err) {
      _setStatusBanner(null, err.message);
      await rosRefreshAiDispatcherStatus();
    }
  };

  window.rosToggleAiDispatcherAuto = async function rosToggleAiDispatcherAuto() {
    const curOn = Boolean(_ROS.dispatcherStatus && _ROS.dispatcherStatus.config && _ROS.dispatcherStatus.config.auto_enabled);
    const mkt = (typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosDispMarket') : _ROS.market) || _ROS.market;
    const cyc = Number(typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosDispCycle') : 60) || 60;
    await rosUpdateAiDispatcherConfig({
      auto_enabled: !curOn,
      market_mode: mkt,
      cycle_minutes: cyc,
      interval: _ROS.interval,
    });
  };

  window.rosToggleAiIncubation = async function rosToggleAiIncubation(enabled) {
    await rosUpdateAiDispatcherConfig({ allow_factor_incubation: !!enabled });
  };

  window.rosToggleAiAutoShadow = async function rosToggleAiAutoShadow(enabled) {
    await rosUpdateAiDispatcherConfig({ auto_shadow_sync: !!enabled });
  };

  window.rosAsymmetricFactorAction = async function rosAsymmetricFactorAction(factorId, action) {
    if (!factorId || !action || _ROS.dispatcherStatus?.config_valid !== true || !_ROS.dispatcherStatus.config_revision) return;
    try {
      const res = await _rosPost('/api/research/dispatcher/factor-action', {
        factor_id: factorId,
        action: action,
      });
      if (res && res.ok) {
        await rosRefreshAiDispatcherStatus();
      }
    } catch (_) {}
  };

  /* ==================== 模拟盘前向影跑 (Shadow Paper Track) 与仓压缩维护 ==================== */
  function _renderRosShadowTrack(sh) {
    const box = $('rosShadowTrackBox');
    if (!box) return;
    _ROS.shadowStatus = sh;
    const disp = _ROS.dispatcherStatus || {};
    const rep = disp.latest_report || {};
    const deployDisabled = !_deployingChampion && _championEvidence(disp, sh) ? '' : ' disabled';
    const evo = rep.evolution || disp.evolution || {};
    const alt = rep.alt_factors || {};
    const genTag = evo.generation
      ? _L(`自进化 Gen #${evo.generation}`, `Evolution Gen #${evo.generation}`)
      : _L('自进化待启动', 'Evolution Idle');
    const gexTag = alt.anchor_gamma_regime
      ? `OPRA GEX ${alt.anchor_net_gex_m >= 0 ? '+' : ''}${_fmtNum(alt.anchor_net_gex_m, 1)}M (${alt.anchor_gamma_regime === 'POSITIVE_PINNING' ? _L('正Gamma钉扎', '+Gamma Pinning') : (alt.anchor_gamma_regime === 'NEGATIVE_ACCELERATION' ? _L('负Gamma加速', '-Gamma Accel') : _L('中性', 'Neutral'))})`
      : '';

    if (!sh || !sh.recipe) {
      box.innerHTML =
        `<div class="ros-shadow-left">` +
          `<span class="ros-shadow-kicker">${_L('模拟盘前向影跑', 'Forward Shadow Paper Track')}</span>` +
          `<span class="ros-shadow-meta">${_esc(genTag)}${gexTag ? ' · ' + _esc(gexTag) : ''} · ${_L('独立隔离纸盘 ($10,000 虚拟本金 · 零实盘风险)', 'Isolated Paper Track ($10,000 Virtual · Zero Live Risk)')}</span>` +
        `</div>` +
        `<div class="ros-shadow-acts">` +
          `<button id="btnRosShadowDeploy" type="button" class="btn btn-sm ros-btn-subtle" data-ros-action="shadow-deploy"${deployDisabled}>${_L('部署冠军至模拟盘影跑', 'Deploy Champion to Shadow')}</button>` +
        `</div>`;
      return;
    }

    const rcp = sh.recipe || {};
    const gap = sh.reality_gap || {};
    const promo = sh.live_promotion || {};
    const cands = Array.isArray(sh.live_candidates) ? sh.live_candidates : [];
    const retCls = sh.forward_return_pct >= 0 ? 'pos' : 'neg';
    const posStr = (sh.positions || []).slice(0, 4).map((p) => `${p.symbol} ${p.weight_pct}%`).join(' · ') || _L('空仓待信号', 'Flat (Awaiting Signal)');
    const activeCls = sh.active ? 'is-live' : '';
    const activeTxt = sh.active ? _L('影跑运行中', 'Shadow Live') : _L('影跑已暂停', 'Shadow Paused');
    const isFactorAst = rcp.strategy_type === 'factor_ast';
    const typeTag = isFactorAst
      ? `<span class="pill pill-info">${_L('AST 因子影跑', 'AST Factor')}</span>`
      : '';
    const zTag = (isFactorAst && sh.last_signal_z != null)
      ? ` · Z=${_fmtNum(sh.last_signal_z, 2)}`
      : '';
    const promoStepTxt = `${promo.step_count || 0}/${promo.min_steps || 5}`;
    const promoPill = promo.ready
      ? `<span class="pill pill-gain ros-shadow-promo-pill" title="${_esc(_L(promo.policy_note_cn, promo.policy_note_en))}">${_L('验毒及格 · 实盘候选就绪', 'Parity Clean · Live Candidate Ready')}</span>`
      : `<span class="pill pill-mute ros-shadow-promo-pill" title="${_esc(_L(promo.policy_note_cn, promo.policy_note_en))}">${_L(`验毒影跑进度 ${promoStepTxt}`, `Parity Gate ${promoStepTxt}`)}</span>`;

    const parityObj = _ROS.parityAuditData || sh.last_parity_audit || null;
    const parityVerdictEsc = parityObj ? _esc(parityObj.verdict) : '';
    const parityChip = parityObj && parityObj.ok
      ? `<span class="pill ${parityObj.verdict === 'VERIFIED_CLEAN' ? 'pill-gain' : (parityObj.verdict === 'POISON_DETECTED_BLOCK' ? 'pill-loss' : 'pill-warn')}" title="${_esc(_L(parityObj.summary_cn || '', parityObj.summary_en || ''))}">${_L(`验毒: ${parityVerdictEsc} (${_fmtNum(parityObj.signal_agreement_pct, 1)}%)`, `Parity: ${parityVerdictEsc} (${_fmtNum(parityObj.signal_agreement_pct, 1)}%)`)}</span>`
      : '';
    const savedExecBps = gap.avg_saved_friction_bps != null ? ` · ${_L('Maker/TWAP省', 'Maker Saved')} ${_fmtNum(gap.avg_saved_friction_bps, 1)}bp` : '';

    const candsHtml = cands.length
      ? `<div class="ros-shadow-cands">` +
          `<span class="ros-shadow-cands-lbl">${_L(`待人工解锁实盘候选 (${cands.length})：`, `Live Candidates Awaiting Human Unlock (${cands.length}): `)}</span>` +
          cands.slice(0, 3).map((c) => {
            const lbl = _L(c.label_cn || c.candidate_id, c.label_en || c.label_cn || c.candidate_id);
            const fp = c.fingerprint_sha256 ? ` · #${c.fingerprint_sha256.slice(0, 8)}` : '';
            return `<span class="ros-shadow-cand-chip" title="SHA-256: ${_esc(c.fingerprint_sha256 || '')}">${_esc(lbl)}${_esc(fp)}</span>`;
          }).join('') +
        `</div>`
      : '';

    box.innerHTML =
      `<div class="ros-shadow-main-row">` +
        `<div class="ros-shadow-left">` +
          `<span class="ros-shadow-kicker ${activeCls}">${activeTxt}</span>` +
          `${typeTag}` +
          `<b class="ros-shadow-eq">$${_fmtNum(sh.equity_usd, 2)}</b>` +
          `<span class="ros-shadow-ret ${retCls}">${sh.forward_return_pct >= 0 ? '+' : ''}${_fmtNum(sh.forward_return_pct, 2)}%</span>` +
          `${promoPill}` +
          `${parityChip}` +
          `<span class="ros-shadow-meta">` +
            `${_L('策略：', 'Strategy: ')}<b>${_esc(_L(rcp.label_cn || rcp.id, rcp.label_en || rcp.id || rcp.label_cn))}</b> (${_esc(rcp.market)})${_esc(zTag)} · ` +
            `${_L('滑点实测', 'Slippage')} ${_fmtNum(gap.realized_slippage_bps, 1)}bp / ${_L('预期', 'Exp')} ${_fmtNum(gap.expected_slippage_bps, 1)}bp${savedExecBps} · ` +
            `${_L('专职代码验毒查漏（非短样本调参）', 'Code Parity Audit Only')} · ` +
            `${_L('持仓：', 'Pos: ')}${_esc(posStr)} · ${_esc(genTag)}${gexTag ? ' · ' + _esc(gexTag) : ''}` +
          `</span>` +
        `</div>` +
        `<div class="ros-shadow-acts">` +
          `<button id="btnRosShadowDeploy" type="button" class="btn btn-sm ros-btn-ghost" data-ros-action="shadow-deploy"${deployDisabled}>${_L('更新冠军', 'Update Champ')}</button>` +
          `<button id="btnRosShadowStep" type="button" class="btn btn-sm ros-btn-subtle" data-ros-action="shadow-step">${_L('推进一步', 'Step Forward')}</button>` +
          `<button id="btnRosShadowParity" type="button" class="btn btn-sm ros-btn-subtle" data-ros-action="shadow-parity">${_L('回测对齐验毒', 'Parity Audit')}</button>` +
          `<button id="btnRosShadowPromote" type="button" class="btn btn-sm ros-btn-ghost" data-ros-action="shadow-promote">${_L('导出实盘候选包', 'Export Live Pkg')}</button>` +
          `<button id="btnRosShadowToggle" type="button" class="btn btn-sm ros-btn-ghost" data-ros-action="shadow-toggle">${sh.active ? _L('暂停', 'Pause') : _L('恢复', 'Resume')}</button>` +
        `</div>` +
      `</div>` +
      candsHtml;
  }

  window.rosRefreshShadowStatus = async function rosRefreshShadowStatus() {
    const box = $('rosShadowTrackBox');
    try {
      const resp = await fetch('/api/research/shadow/status', { cache: 'no-store' });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const sh = await resp.json();
      if (sh && sh.ok) { _renderRosShadowTrack(sh); return sh; }
      else throw new Error(sh?.error || 'invalid shadow');
    } catch (err) {
      if (box && !box.children.length) {
        box.innerHTML = `<div class="ros-shadow-left"><span class="ros-shadow-kicker">${_L('影跑状态暂不可用', 'Shadow unavailable')}</span><span class="ros-shadow-meta">${_esc(err?.message || 'network')}</span></div><div class="ros-shadow-acts"><button type="button" class="ros-m3-btn" data-ros-action="shadow-refresh">${_L('重试', 'Retry')}</button></div>`;
      }
    }
  };

  window.rosDeployChampionToShadow = async function rosDeployChampionToShadow() {
    const st = _ROS.dispatcherStatus;
    const shadow = _ROS.shadowStatus;
    const evidence = _championEvidence(st, shadow);
    if (!evidence || _deployingChampion) return;
    const rep = st.latest_report;
    const champ = rep.evolution.champion;
    const rcp = champ.recipe;
    const action = shadow.recipe
      ? _L(`替换现有模拟影跑 ${shadow.deployment_id}`, `Replace paper deployment ${shadow.deployment_id}`)
      : _L('创建模拟影跑', 'Create a paper deployment');
    const target = `${champ.market} · ${champ.interval} · ${rcp.id} · ${_dispatcherTime(rep.finished_utc)}`;
    if (!window.confirm(`${action}？\n${target}\n` + _L(
      '将激活新配方，保留模拟账本并清除旧配方的对齐审核。不会自动推进。',
      'Activate the recipe, keep the paper ledger and clear previous parity checks. No automatic step.'
    ))) return;

    _deployingChampion = true;
    const btn = document.getElementById('btnRosShadowDeploy');
    if (btn) btn.disabled = true;
    try {
      const [fresh, updatedShadow] = await Promise.all([rosRefreshAiDispatcherStatus(), rosRefreshShadowStatus()]);
      if (evidence !== _championEvidence(fresh, updatedShadow) ||
          evidence !== _championEvidence(_ROS.dispatcherStatus, _ROS.shadowStatus)) {
        _rosToast('warn', _L('报告或影跑状态已变更或无法核实，未部署', 'Report or shadow changed or unavailable. Nothing deployed.'));
        return;
      }
      const payload = {
        recipe_id: rcp.id, label_cn: rcp.label_cn || rcp.id,
        market: champ.market, interval: champ.interval, reset_ledger: false,
        w_csmom: rcp.w_csmom, w_tsmom: rcp.w_tsmom, w_orderflow: rcp.w_orderflow, w_oi_fr: rcp.w_oi_fr,
        w_carry: rcp.w_carry != null ? rcp.w_carry : 0.15,
        corr_cluster_threshold: rcp.corr_cluster_threshold != null ? rcp.corr_cluster_threshold : 0.70,
        top_k: rcp.top_k, rebalance_bars: rcp.rebalance_bars, no_trade_band: rcp.no_trade_band,
        mtf_trend_filter: rcp.mtf_trend_filter, high_vol_scale: rcp.high_vol_scale, recency_gate: rcp.recency_gate,
        elite_factor_formulas: rcp.elite_factor_formulas, elite_blend_weight: rcp.elite_blend_weight,
        rebalance_mode: rcp.rebalance_mode, trend_response_mode: rcp.trend_response_mode,
        expected_oos_return_pct: champ.oos_return_pct, expected_oos_sharpe: champ.oos_sharpe,
        expected_slippage_bps: 3.0,
      };
      const res = await _rosPost('/api/research/shadow/deploy', payload);
      if (!res?.ok || res.state_current !== true || !res.deployment_id || res.deployment_id === shadow.deployment_id ||
          res.recipe?.id !== rcp.id || res.recipe.market !== champ.market || res.recipe.interval !== champ.interval) {
        throw new Error();
      }
      _renderRosShadowTrack(res);
    } catch (_) {
      _rosToast('warn', _L('部署结果未核实，请先刷新影跑状态', 'Deployment unverified. Refresh shadow status before continuing.'));
    } finally {
      _deployingChampion = false;
      const b = document.getElementById('btnRosShadowDeploy');
      if (b) b.disabled = !_championEvidence(_ROS.dispatcherStatus, _ROS.shadowStatus);
    }
  };

  async function _shadowAction(path, payload, timeout) {
    const sh = _ROS.shadowStatus;
    try {
      if (sh?.state_current !== true || !sh.deployment_id || !Number.isSafeInteger(sh.state_generation)) {
        throw new Error(_L('影跑状态未核实，请刷新后重新确认', 'Refresh shadow status and confirm again'));
      }
      const expected = { deployment_id: sh.deployment_id, state_generation: sh.state_generation };
      const res = await _rosPost(path, { ...payload, expected }, timeout);
      if (!res?.ok) throw new Error(res?.error || _L('影跑操作未完成', 'Shadow action failed'));
      return res;
    } catch (err) {
      _setStatusBanner(null, err.message);
      await rosRefreshShadowStatus();
      return null;
    }
  }

  window.rosStepShadowPaper = async function rosStepShadowPaper() {
    const btn = document.getElementById('btnRosShadowStep');
    if (btn) { btn.disabled = true; btn.textContent = _L('撮合中…', 'Stepping…'); }
    try {
      const res = await _shadowAction('/api/research/shadow/step', {}, 45000);
      if (res && res.ok) _renderRosShadowTrack(res);
    } finally {
      const b = document.getElementById('btnRosShadowStep');
      if (b) { b.disabled = false; b.textContent = _L('推进一步', 'Step Forward'); }
    }
  };

  window.rosDeployFactorToShadow = async function rosDeployFactorToShadow() {
    const btn = document.getElementById('btnRosSimDeployShadow');
    const fEl = document.getElementById('rosSimFormula') || document.getElementById('rosFormulaInput');
    const formula = (fEl && fEl.value.trim()) || _ROS.formula;
    if (!formula) return;
    if (btn) { btn.disabled = true; btn.textContent = _L('部署影跑中…', 'Deploying…'); }
    try {
      const num = (id, def) => {
        const el = document.getElementById(id);
        const v = el ? Number(el.value) : NaN;
        return Number.isFinite(v) ? v : def;
      };
      const dir = Number(typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosSimDir') : '1') < 0 ? -1 : 1;
      const simB = (_ROS.simData && _ROS.simData.stage_b_simulation && _ROS.simData.stage_b_simulation.metrics) || {};
      const payload = {
        formula,
        market: _ROS.market,
        symbol: _ROS.symbol,
        interval: _ROS.interval,
        signal_direction: dir,
        entry_z: num('rosSimEntryZ', 1.15),
        exit_z: num('rosSimExitZ', 0.25),
        max_dd_halt_pct: num('rosSimMaxDdHalt', 20.0),
        expected_oos_return_pct: Number(simB.total_return_pct || 0),
        expected_oos_sharpe: Number(simB.sharpe || 0),
        expected_slippage_bps: num('rosSimSpreadBps', 2.0) + 1.0,
        reset_ledger: true,
      };
      const res = await _rosPost('/api/research/shadow/deploy-factor', payload);
      if (res && res.ok) {
        _renderRosShadowTrack(res);
        // 顺手推进首拍获取实时盘口报价与初始 Z-score 信号
        await rosStepShadowPaper();
        if (typeof window.rosSetAiDrawerOpen === 'function') {
          window.rosSetAiDrawerOpen(true);
        } else {
          const card = document.getElementById('rosAiDispatcherCard');
          if (card && card.classList.contains('is-hidden')) {
            card.classList.remove('is-hidden');
          }
        }
        if (typeof showToast === 'function') {
          showToast('success', _L(`已将 ${ _ROS.symbol } 自定义因子热部署至模拟盘前向影跑`, `Deployed ${_ROS.symbol} custom factor to shadow paper track`));
        }
      } else {
        _setStatusBanner(null, (res && res.error) || _L('因子部署影跑失败', 'Factor shadow deploy failed'));
      }
    } catch (err) {
      _setStatusBanner(null, _L('因子部署影跑异常: ', 'Shadow deploy error: ') + err);
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = typeof t === 'function' ? t('ros_sim_deploy_shadow_btn') : _L('部署至模拟盘影跑 →', 'Deploy to Shadow →');
      }
    }
  };

  window.rosPromoteShadowCandidate = async function rosPromoteShadowCandidate() {
    const btn = document.getElementById('btnRosShadowPromote');
    if (btn) { btn.disabled = true; btn.textContent = _L('生成中…', 'Exporting…'); }
    try {
      const sh = _ROS.shadowStatus || {};
      const ready = Boolean(sh.live_promotion && sh.live_promotion.ready);
      const res = await _shadowAction('/api/research/shadow/promote-candidate', {
        note: ready
          ? _L('前向影跑已达标，提交人工实盘审核', 'Forward shadow passed gates; submitted for human live approval')
          : _L('预览导出实盘待审候选包（需人工二次确认后生效）', 'Preview live candidate export (requires human unlock)'),
        force: !ready,
      });
      if (res && res.ok) {
        await rosRefreshShadowStatus();
        const cid = res.candidate && res.candidate.candidate_id ? res.candidate.candidate_id : '';
        const fp = res.candidate && res.candidate.fingerprint_sha256 ? res.candidate.fingerprint_sha256 : '';
        if (typeof showToast === 'function') {
          showToast('success', _L(`已生成实盘候选策略包 ${cid} (SHA-256: ${fp})，等待人工解锁确认`, `Exported live candidate ${cid} (SHA-256: ${fp}), pending human unlock`));
        }
      } else if (res && res.error) {
        _setStatusBanner(null, res.error);
      }
    } finally {
      const b = document.getElementById('btnRosShadowPromote');
      if (b) { b.disabled = false; b.textContent = _L('导出实盘候选包', 'Export Live Pkg'); }
    }
  };

  window.rosToggleShadowPaper = async function rosToggleShadowPaper() {
    const cur = Boolean(_ROS.shadowStatus && _ROS.shadowStatus.active);
    const res = await _shadowAction('/api/research/shadow/toggle', { active: !cur });
    if (res && res.ok) _renderRosShadowTrack(res);
  };

  window.rosRunCrossMarketBlindTest = async function rosRunCrossMarketBlindTest() {
    const btn = $('btnRosCrossMarketBlind');
    if (btn) { btn.disabled = true; btn.textContent = _L('跨市场盲测中…', 'Running Blind Test…'); }
    try {
      const num = (id, def) => {
        const el = $(id);
        const v = el ? Number(el.value) : NaN;
        return Number.isFinite(v) ? v : def;
      };
      const useMtf = (typeof pqSelectGetValue === 'function' ? pqSelectGetValue('pqRosCtaMtf') : '1') !== '0';
      const recipe = {
        w_csmom: num('rosCtaWCs', 0.35),
        w_tsmom: num('rosCtaWTs', 0.35),
        w_orderflow: num('rosCtaWOf', 0.20),
        w_oi_fr: num('rosCtaWOi', 0.10),
        w_carry: 0.15,
        top_k: num('rosCtaTopK', 3),
        rebalance_bars: num('rosCtaRebal', 6),
        no_trade_band: num('rosCtaNoTradeBand', 0.04),
        mtf_trend_filter: useMtf,
        high_vol_scale: num('rosCtaHvScale', 0.35),
        corr_cluster_threshold: 0.70,
      };
      const res = await _rosPost('/api/research/cta/cross-market', {
        source_market: _ROS.market,
        interval: _ROS.interval,
        limit: Math.min(1500, _ROS.limit || 1500),
        recipe,
      }, 45000);
      if (res && res.ok) {
        _ROS.crossMarketData = res;
        if (_ROS.ctaData) renderRosCta(_ROS.ctaData);
        if (typeof showToast === 'function') {
          showToast(res.cross_market_passed ? 'success' : 'warn', _L(res.verdict_cn || '', res.verdict_en || res.verdict_cn || ''));
        }
      } else {
        _setStatusBanner(null, (res && res.error) || _L('跨市场盲测失败', 'Cross-market blind test failed'));
      }
    } catch (err) {
      _setStatusBanner(null, _L('跨市场盲测请求异常: ', 'Cross-market blind error: ') + err);
    } finally {
      const b = $('btnRosCrossMarketBlind');
      if (b) b.disabled = false;
    }
  };

  window.rosRunShadowParityAudit = async function rosRunShadowParityAudit() {
    const btn = document.getElementById('btnRosShadowParity');
    if (btn) { btn.disabled = true; btn.textContent = _L('验毒核验中…', 'Auditing…'); }
    try {
      const res = await _shadowAction('/api/research/shadow/parity-audit', {}, 45000);
      if (res && res.ok) {
        _ROS.parityAuditData = res;
        await rosRefreshShadowStatus();
        if (typeof showToast === 'function') {
          const kind = res.verdict === 'VERIFIED_CLEAN' ? 'success' : (res.verdict === 'POISON_DETECTED_BLOCK' ? 'error' : 'warn');
          showToast(kind, _L(res.summary_cn || '', res.summary_en || res.summary_cn || ''));
        }
      } else if (res && res.error) {
        _setStatusBanner(null, res.error);
      }
    } catch (err) {
      _setStatusBanner(null, _L('模拟盘验毒请求异常: ', 'Parity audit error: ') + err);
    } finally {
      const b = document.getElementById('btnRosShadowParity');
      if (b) { b.disabled = false; b.textContent = _L('回测对齐验毒', 'Parity Audit'); }
    }
  };

  window.rosMaintainWarehouse = async function rosMaintainWarehouse() {
    const btn = $('btnRosMaintainWh');
    const pill = $('rosWarehousePill');
    if (btn) { btn.disabled = true; btn.textContent = _L('压缩中…', 'Compacting…'); }
    try {
      const res = await _rosPost('/api/research/warehouse/maintain', { max_agg_age_days: 7 }, 45000);
      if (res && res.ok && pill) {
        pill.className = 'ros-meta-text is-live';
        pill.textContent = _L(
          `DuckDB 已压缩 ${res.size_before_mb}→${res.size_after_mb}MB (清 ${res.deleted_expired_ticks} 笔)`,
          `DuckDB Compacted ${res.size_before_mb}→${res.size_after_mb}MB (Pruned ${res.deleted_expired_ticks})`
        );
      }
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = _L('压缩维护', 'Compact DB'); }
    }
  };

  function _renderHeroKpiStrip(items, footerText) {
    const el = $('rosHeroKpiStrip');
    if (!el || !Array.isArray(items) || !items.length) return;
    const gridHtml = items
      .slice(0, 12)
      .map((it) => `<div class="ros-kpi-bare"><span class="ros-kpi-bare-k">${_esc(it.k)}</span><span class="ros-kpi-bare-v ${it.cls || ''}">${_esc(it.v)}</span></div>`)
      .join('');
    const footHtml = footerText
      ? `<div class="ros-kpi-foot-note">${_esc(footerText)}</div>`
      : '';
    el.innerHTML = `<div class="ros-kpi-grid-12">${gridHtml}</div>${footHtml}`;
  }

  let _rosAiDrawerAnimToken = 0;
  let _rosAiDrawerAnimTimer = null;

  function _clearRosAiDrawerInline(card) {
    card.style.transition = '';
    card.style.height = '';
    card.style.opacity = '';
    card.style.transform = '';
    card.style.paddingTop = '';
    card.style.paddingBottom = '';
  }

  window.rosSetAiDrawerOpen = function rosSetAiDrawerOpen(shouldOpen) {
    const card = $('rosAiDispatcherCard');
    const btn = $('btnRosAiCollapseToggle');
    if (!card) return;

    const targetOpen = Boolean(shouldOpen);
    const token = ++_rosAiDrawerAnimToken;
    if (_rosAiDrawerAnimTimer) {
      clearTimeout(_rosAiDrawerAnimTimer);
      _rosAiDrawerAnimTimer = null;
    }
    if (card._rosAnimEndHandler) {
      card.removeEventListener('transitionend', card._rosAnimEndHandler);
      card._rosAnimEndHandler = null;
    }

    if (btn) {
      btn.classList.toggle('active', targetOpen);
      btn.setAttribute('aria-expanded', targetOpen ? 'true' : 'false');
    }
    if (targetOpen) {
      const shEl = $('rosShadowTrackBox');
      rosRefreshAiDispatcherStatus();
      if (!_ROS.shadowStatus || (shEl && !shEl.children.length)) rosRefreshShadowStatus();
      if (!_ROS.hypothesesData || _ROS.hypothesesData.ok === false) rosRefreshHypotheses();
      if ((!_ROS._alt || _ROS._alt.ok === false || !_ROS._drift || _ROS._drift.ok === false) && !_ROS._adBusy) {
        rosRefreshAltAndDrift();
      }
      if ((!_ROS._routeA || _ROS._routeA.ok === false) && !_ROS._raBusy) rosRefreshRouteABoard();
      if ((!_ROS._routeB || _ROS._routeB.ok === false) && !_ROS._rbBusy) rosRefreshExecAlpha();
    }

    const reducedMotion = Boolean(
      typeof window !== 'undefined' &&
      window.matchMedia &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches
    );

    if (reducedMotion) {
      _clearRosAiDrawerInline(card);
      card.classList.remove('is-animating', 'is-closing', 'is-entering');
      card.classList.toggle('is-hidden', !targetOpen);
      card.classList.toggle('is-open', targetOpen);
      return;
    }

    if (targetOpen) {
      const wasHidden = card.classList.contains('is-hidden');
      const startH = wasHidden ? 0 : card.getBoundingClientRect().height;
      const startOpacity = wasHidden ? '0' : (getComputedStyle(card).opacity || '1');

      card.classList.remove('is-hidden', 'is-closing', 'is-entering');
      card.style.transition = 'none';
      card.style.height = 'auto';
      card.style.paddingTop = '';
      card.style.paddingBottom = '';
      const targetH = card.scrollHeight;

      card.classList.add('is-animating', 'is-open');
      card.style.height = `${startH}px`;
      card.style.opacity = startOpacity;
      card.style.transform = wasHidden ? 'translateY(-14px) scale(0.978)' : 'translateY(-6px) scale(0.992)';
      if (wasHidden) {
        card.style.paddingTop = '0px';
        card.style.paddingBottom = '0px';
      }
      // 强制浏览器提交起始关键帧
      void card.offsetHeight;

      card.classList.add('is-entering');
      card.style.transition = '';
      card.style.height = `${targetH}px`;
      card.style.opacity = '1';
      card.style.transform = 'translateY(0) scale(1)';
      card.style.paddingTop = '';
      card.style.paddingBottom = '';

      const finishOpen = () => {
        if (token !== _rosAiDrawerAnimToken) return;
        if (_rosAiDrawerAnimTimer) {
          clearTimeout(_rosAiDrawerAnimTimer);
          _rosAiDrawerAnimTimer = null;
        }
        if (card._rosAnimEndHandler) {
          card.removeEventListener('transitionend', card._rosAnimEndHandler);
          card._rosAnimEndHandler = null;
        }
        _clearRosAiDrawerInline(card);
        card.classList.remove('is-animating', 'is-entering');
      };

      card._rosAnimEndHandler = (ev) => {
        if (ev.target === card && ev.propertyName === 'height') finishOpen();
      };
      card.addEventListener('transitionend', card._rosAnimEndHandler);
      _rosAiDrawerAnimTimer = setTimeout(finishOpen, 480);
    } else {
      if (card.classList.contains('is-hidden')) {
        card.classList.remove('is-open', 'is-animating', 'is-closing', 'is-entering');
        _clearRosAiDrawerInline(card);
        return;
      }

      const startH = card.getBoundingClientRect().height;
      if (startH <= 1) {
        _clearRosAiDrawerInline(card);
        card.classList.remove('is-open', 'is-animating', 'is-closing', 'is-entering');
        card.classList.add('is-hidden');
        return;
      }

      card.style.transition = 'none';
      card.style.height = `${startH}px`;
      card.style.opacity = getComputedStyle(card).opacity || '1';
      card.style.transform = 'translateY(0) scale(1)';
      card.classList.remove('is-open', 'is-entering');
      card.classList.add('is-animating', 'is-closing');
      void card.offsetHeight;

      card.style.transition = '';
      card.style.height = '0px';
      card.style.opacity = '0';
      card.style.transform = 'translateY(-10px) scale(0.982)';
      card.style.paddingTop = '0px';
      card.style.paddingBottom = '0px';

      const finishClose = () => {
        if (token !== _rosAiDrawerAnimToken) return;
        if (_rosAiDrawerAnimTimer) {
          clearTimeout(_rosAiDrawerAnimTimer);
          _rosAiDrawerAnimTimer = null;
        }
        if (card._rosAnimEndHandler) {
          card.removeEventListener('transitionend', card._rosAnimEndHandler);
          card._rosAnimEndHandler = null;
        }
        _clearRosAiDrawerInline(card);
        card.classList.remove('is-animating', 'is-closing', 'is-open', 'is-entering');
        card.classList.add('is-hidden');
      };

      card._rosAnimEndHandler = (ev) => {
        if (ev.target === card && ev.propertyName === 'height') finishClose();
      };
      card.addEventListener('transitionend', card._rosAnimEndHandler);
      _rosAiDrawerAnimTimer = setTimeout(finishClose, 340);
    }
  };

  window.rosToggleAiCollapse = function rosToggleAiCollapse() {
    const card = $('rosAiDispatcherCard');
    if (!card) return;
    const isCurrentlyClosed = card.classList.contains('is-hidden') || card.classList.contains('is-closing');
    window.rosSetAiDrawerOpen(isCurrentlyClosed);
  };

  window.rosToggleVpChannel = function rosToggleVpChannel(ch) {
    if (!Object.prototype.hasOwnProperty.call(_ROS.vpChannels, ch)) return;
    _ROS.vpChannels[ch] = !_ROS.vpChannels[ch];
    document.querySelectorAll('#rosVpChannelChips button[data-ch]').forEach((b) => {
      const k = b.dataset.ch;
      const on = Boolean(_ROS.vpChannels[k]);
      b.classList.toggle('active', on);
      const box = b.querySelector('.ros-vp-ch-box');
      if (box) box.textContent = on ? '✓' : '';
    });
    if (_ROS.vpLastData) _drawVolumeProfileCanvas(_ROS.vpLastData);
  };

  window.rosJumpToTrading = function rosJumpToTrading() {
    if (typeof _activeDomain !== 'undefined' && _activeDomain === 'crypto') {
      if (typeof switchCryptoSubTab === 'function') switchCryptoSubTab('trading', true);
    } else if (typeof switchTradfiView === 'function') {
      switchTradfiView('trading', true);
    }
  };

  /* ==================== 多机构预注册假说库 (Material You Expressive) ==================== */
  function _ensureHypRegistryBox() {
    let box = $('rosHypRegistryBox');
    if (box) return box;
    const anchor = $('rosShadowTrackBox');
    if (!anchor || !anchor.parentElement) return null;
    box = document.createElement('div');
    box.id = 'rosHypRegistryBox';
    box.className = 'ros-hyp-registry-box ros-m3-surface';
    anchor.parentElement.insertBefore(box, anchor.nextSibling);
    return box;
  }

  function _renderRosHypothesisRegistry(snap, audit) {
    const box = _ensureHypRegistryBox();
    if (!box || !snap || !snap.ok) return;
    const items = Array.isArray(snap.hypotheses) ? snap.hypotheses : [];
    const opra = snap.opra_progress || {};
    const sum = snap.summary || {};
    const auditMap = {};
    if (audit && audit.ok && Array.isArray(audit.results)) {
      audit.results.forEach((r) => { auditMap[r.hypothesis_id] = r; });
    }
    const opraBadge = `OPRA ${opra.opra_days || 0}/${opra.target_days || 60}d (${_fmtNum(opra.progress_pct || 0, 1)}%)`;
    const auditChip = audit && audit.ok && audit.summary
      ? `<span class="ros-m3-chip is-brand">${_L('存活', 'Pass')} ${audit.summary.survived || 0} · ${_L('证伪', 'Fail')} ${audit.summary.falsified || 0} · ${_L('沉淀', 'Build')} ${audit.summary.data_building || 0}</span>`
      : '';
    const mp = audit?.ok && audit.multi_pod_portfolio?.ok ? audit.multi_pod_portfolio : null;
    let mpBar = '';
    if (mp) {
      const ms = mp.summary || {}, pids = mp.pod_ids || [], po = mp.cscv_pbo || {};
      const pp = po.ok === false ? null : (po.pbo_pct ?? (po.pbo != null ? po.pbo * 100 : null));
      mpBar = `<div id="rosHypMultiPodBar" class="ros-m3-banner" title="${_esc(pids.join(', '))}"><b>Multi-Pod</b><span class="ros-m3-chip is-mono">Pods ${_esc(pids.length || ms.n_pods || 0)} · DR ${_esc(_fmtNum(ms.diversification_ratio ?? mp.diversification_ratio, 2))}x · OOS SR ${_esc(_fmtNum(ms.oos_sharpe ?? mp.oos_sharpe, 2))} · PBO ${_esc(pp != null ? _fmtNum(pp, 1) + '%' : '--')}</span></div>`;
    }
    const bp = _ROS._bp;
    let bpBar = '';
    if (bp) {
      const bt = _L('正交多核母组合蓝图 (Paper-Only)', 'Orthogonal Multi-Pod Blueprint (Paper-Only)');
      if (bp.ok) {
        const sp = bp.selected_pod_ids || [];
        const droppedPods = Array.isArray(bp.dropped_collinear_pods) ? bp.dropped_collinear_pods : [];
        const ov = bp.overlap_only_audit || {};
        const d = ov.dsr || {};
        const dp = d.dsr_pct ?? (d.dsr_prob != null ? d.dsr_prob * 100 : null);
        const fams = Array.isArray(bp.selected_families) ? bp.selected_families.length : 0;
        const tag = (s) => String(s).split('_').slice(0, 2).join('_');
        const cw = bp.current_causal_pod_weights || {};
        const wt = sp.map((s) => `${tag(s)} ${_fmtNum((cw[s] || 0) * 100, 0)}%`).join(' / ');
        const dropNote = droppedPods.length
          ? ` · ${_L(`剔除共线 ${droppedPods.length}`, `Dropped ${droppedPods.length} collinear`)}`
          : '';
        const bpTitle = droppedPods.length
          ? `${sp.join(', ')} | Dropped: ${droppedPods.map((x) => (typeof x === 'string' ? x : (x?.pod_id || ''))).filter(Boolean).join(', ')}`
          : sp.join(', ');
        bpBar = `<div id="rosHypBlueprintBar" class="ros-m3-banner is-gain" title="${_esc(bpTitle)}"><b>${_esc(bt)}</b><span>${fams ? `${fams} ${_L('大家族', 'Families')} · ` : ''}${_esc(sp.map(tag).join(' + '))} · ${_esc(ov.overlap_days || 0)}d · OOS SR ${_esc(_fmtNum(ov.oos_sharpe, 2))} · DSR ${_esc(dp != null ? _fmtNum(dp, 1) + '%' : '--')} · DR ${_esc(_fmtNum(bp.diversification_ratio, 2))}x · ${_esc(wt || '--')}${_esc(dropNote)}</span></div>`;
      } else {
        bpBar = `<div id="rosHypBlueprintBar" class="ros-m3-banner is-warn"><b>${_esc(bt)}</b><span>${_esc(bp.error || '--')}</span></div>`;
      }
    }
    const rowsHtml = items.map((h) => {
      const rd = h.readiness || {}, ar = auditMap[h.hypothesis_id] || null;
      const verdict = ar ? ar.verdict : (rd.ready ? 'READY' : 'DATA_BUILDING');
      const vCls = verdict === 'SURVIVED' || verdict === 'READY' ? 'is-gain' : (verdict === 'FALSIFIED' ? 'is-loss' : 'is-warn');
      let progTxt;
      if (rd.opra_required) {
        progTxt = `OPRA ${rd.opra_days || 0}/${rd.opra_target_days || 60}d (${_fmtNum(rd.opra_progress_pct || 0, 1)}%)`;
      } else if (h.market_track === 'tradfi_shadow_perp') {
        const cd = rd.collected_days ?? rd.shadow_perp_days ?? 0, rq = rd.required_days ?? h.min_required_days ?? 60;
        progTxt = `7x24 L2 ${cd}/${rq}d (${_fmtNum(rq ? (cd / rq) * 100 : 0, 1)}%)`;
      } else if (h.market_track === 'prediction') {
        progTxt = _L('在线 Brier 校准轨道', 'Online Brier Gate');
      } else {
        progTxt = `${rd.qualified_symbols || 0}/${rd.min_symbols_required || 0} syms · ${Math.max(0, rd.max_bars || 0)} bars`;
      }
      const lin = h.institution_lineage || ar?.institution_lineage || '';
      const linTag = lin ? `<span class="ros-m3-chip">${_esc(lin)}</span>` : '';
      const tags = [];
      if ((ar?.execution_fee_mode || h.execution_fee_mode) === 'maker_mixed') tags.push('Maker-Mix');
      if ((h.strategy_preset || ar?.strategy_preset || h.formula_or_factor) === 'bridgewater_antonacci_allweather') tags.push('All-Weather');
      const rb = ar?.rebalance_bars ?? h.rebalance_bars;
      if (h.evaluation_mode === 'institutional_portfolio' && rb != null) tags.push(`rebal=${rb}`);
      const tagHtml = tags.map((t) => `<span class="ros-m3-chip is-brand is-mono">${_esc(t)}</span>`).join('');
      const m = ar?.metrics || null;
      let metricTxt = '';
      if (m && (h.evaluation_mode === 'institutional_portfolio' || m.pbo_pct != null || m.dsr_pct != null)) {
        const p = [];
        if (m.oos_sharpe != null) p.push(`SR ${_fmtNum(m.oos_sharpe, 2)}`);
        if (m.pbo_pct != null) p.push(`PBO ${_fmtNum(m.pbo_pct, 1)}%`);
        if (m.dsr_pct != null) p.push(`DSR ${_fmtNum(m.dsr_pct, 1)}%`);
        if (m.stress_2x_oos_net_return_pct != null) p.push(`2x ${_fmtNum(m.stress_2x_oos_net_return_pct, 1)}%`);
        if (m.avg_safe_haven_weight != null) p.push(`SH ${_fmtNum(m.avg_safe_haven_weight * 100, 0)}%`);
        if (p.length) metricTxt = ` · ${p.join(' · ')}`;
      } else if (m && m.oos_rank_ic != null) {
        metricTxt = ` · IC ${_fmtNum(m.oos_rank_ic, 3)} · t=${m.oos_t_stat != null ? _fmtNum(m.oos_t_stat, 2) : '--'} · SR ${_fmtNum(m.oos_sharpe, 2)}`;
      }
      const ps = _ROS._hp?.[h.hypothesis_id];
      const pTxt = ps?.b ? '…' : (ps?.ok ? _L('已提交', 'Queued') : _L('影跑观察', 'Shadow'));
      const pBtn = ar?.verdict === 'SURVIVED' ? `<button type="button" class="ros-m3-btn" data-ros-action="promote-hypothesis" data-hid="${_esc(h.hypothesis_id)}"${ps?.b ? ' disabled' : ''}>${_esc(pTxt)}</button>` : '';
      const pMsg = ps?.m ? `<span class="ros-m3-chip ${ps.ok ? 'is-gain' : 'is-loss'}">${_esc(ps.m)}</span>` : '';
      const tip = _esc(ar?.reason || _L(rd.gap_reason || h.economic_mechanism, rd.gap_reason_en || h.economic_mechanism));
      return `<div class="ros-m3-hyp-row" title="${tip}"><div class="ros-m3-hyp-main"><span class="ros-m3-hyp-id">${_esc(h.hypothesis_id)}</span>${linTag}${tagHtml}<span class="ros-m3-hyp-title">${_esc(_L(h.title_cn, h.title_en))}</span>${pMsg}</div><div class="ros-m3-hyp-meta"><span>${_esc(h.market_track)}/${_esc(h.interval)} · ${h.free_params}p · ${_esc(progTxt)}${_esc(metricTxt)}</span>${pBtn}<span class="ros-m3-chip ${vCls}">${_esc(verdict)}</span></div></div>`;
    }).join('');

    const bpB = `<button id="btnRosBlueprintLoad" type="button" class="ros-m3-btn is-primary"${_ROS._bpBusy ? ' disabled' : ''} data-ros-action="load-blueprint">${_esc(_ROS._bpBusy ? '…' : _L('正交多核蓝图', 'Multi-Pod Blueprint'))}</button>`;
    box.innerHTML = `<div class="ros-m3-head"><div class="ros-m3-title-wrap"><span class="ros-m3-title">${_L('多机构量化预注册假说库', 'Multi-Fund Hypothesis Registry')}</span><span class="ros-m3-chip is-gain is-mono">${sum.ready || 0}/${sum.total || items.length} ${_L('就绪', 'Ready')}</span><span class="ros-m3-chip is-mono">${_esc(opraBadge)}</span>${auditChip}</div><div class="ros-m3-acts">${bpB}<button id="btnRosHypAuditRun" type="button" class="ros-m3-btn" data-ros-action="run-hyp-audit">${_L('运行离线证伪审计', 'Run Falsification Audit')}</button></div></div>${bpBar}${mpBar}<div class="ros-m3-hyp-list">${rowsHtml}</div>`;
  }

  window.rosLoadMultiPodBlueprint = async function rosLoadMultiPodBlueprint(mc) {
    _ROS._bpBusy = 1;
    const draw = () => _ROS.hypothesesData && _renderRosHypothesisRegistry(_ROS.hypothesesData, _ROS.hypothesesAuditData);
    draw();
    try {
      const r = await fetch('/api/research/multi-pod/blueprint' + (mc != null ? `?max_corr=${encodeURIComponent(mc)}` : ''), { cache: 'no-store' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      _ROS._bp = await r.json();
    } catch (e) { _ROS._bp = { ok: false, error: String(e?.message || 'Failed') }; } finally { _ROS._bpBusy = 0; if (_ROS.hypothesesData) draw(); else await rosRefreshHypotheses(); }
  };

  window.rosRefreshHypotheses = async function rosRefreshHypotheses() {
    try {
      const resp = await fetch('/api/research/hypotheses', { cache: 'no-store' });
      if (!resp.ok) return;
      const snap = await resp.json();
      if (snap && snap.ok) { _ROS.hypothesesData = snap; _renderRosHypothesisRegistry(snap, _ROS.hypothesesAuditData); }
    } catch (_) {}
  };

  window.rosRunHypothesisAudit = async function rosRunHypothesisAudit(hypothesisId) {
    const btn = $('btnRosHypAuditRun');
    if (btn) { btn.disabled = true; btn.textContent = _L('证伪审计中…', 'Auditing…'); }
    try {
      const res = await _rosPost('/api/research/hypotheses/run', hypothesisId ? { hypothesis_id: String(hypothesisId), include_multi_pod: false } : { include_multi_pod: true }, 120000);
      if (res && res.ok) {
        _ROS.hypothesesAuditData = res; _ROS._hp = {};
        if (_ROS.hypothesesData) _renderRosHypothesisRegistry(_ROS.hypothesesData, res);
        else await rosRefreshHypotheses();
      }
    } catch (_) {
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = _L('运行离线证伪审计', 'Run Falsification Audit'); }
    }
  };

  window.rosPromoteHypothesisShadow = async function rosPromoteHypothesisShadow(hid) {
    const id = String(hid || '').trim(), hp = (_ROS._hp = _ROS._hp || {});
    const draw = () => _ROS.hypothesesData && _renderRosHypothesisRegistry(_ROS.hypothesesData, _ROS.hypothesesAuditData);
    if (!id) return;
    hp[id] = { b: 1, ok: 0, m: '' }; draw();
    try {
      const r = await _rosPost('/api/research/hypotheses/promote', { hypothesis_id: id }, 120000);
      hp[id] = r?.ok ? { b: 0, ok: 1, m: `Paper-Only (${r.proposal?.required_paper_days || 90}d)` } : { b: 0, ok: 0, m: String(r?.reason || r?.error || 'Rejected') };
    } catch (e) { hp[id] = { b: 0, ok: 0, m: String(e?.message || 'Failed') }; } finally { draw(); }
  };

  /* === 非K线PIT数据底座 & 双域模拟盘漂移 (Material You Expressive) === */
  function _ensureAltDriftBar() {
    let b = $('rosAltDriftBar');
    if (b) return b;
    const a = $('rosHypRegistryBox') || $('rosShadowTrackBox');
    if (!a || !a.parentElement) return null;
    b = document.createElement('div');
    b.id = 'rosAltDriftBar';
    b.className = 'ros-m3-surface';
    a.parentElement.insertBefore(b, a.nextSibling);
    return b;
  }

  function _m3Tile(lbl, val, sub, cls, pct) {
    const pBar = pct != null ? `<div class="ros-m3-prog ${cls || ''}"><i style="width:${Math.max(0, Math.min(100, pct))}%"></i></div>` : '';
    return `<div class="ros-m3-kpi-tile"><div class="ros-m3-tile-lbl">${lbl}</div><div class="ros-m3-tile-val ${cls || ''}">${val}</div><div class="ros-m3-tile-sub">${sub}</div>${pBar}</div>`;
  }

  function _renderRosAltDriftBar() {
    const box = _ensureAltDriftBar();
    if (!box) return;
    const alt = _ROS._alt, dr = _ROS._drift, busy = !!_ROS._adBusy;
    const ov = dr?.ok ? String(dr.overall_status || 'WARMING_UP').toUpperCase() : 'WARMING_UP';
    const cls = ov === 'ALIGNED' ? 'is-gain' : (ov === 'DRIFT_ALERT' ? 'is-loss' : 'is-warn');
    let kpis = '';
    if (alt && alt.ok !== false) {
      const oiNum = Number(alt.crypto_4h_oi_coverage_pct || 0);
      const opraD = Number(alt.opra_days || 0), spD = Number(alt.shadow_perp_days || 0);
      const s0 = Object.values(alt.shadow_perp_latest_by_symbol || {}).find((x) => x && typeof x === 'object') || {};
      const ph = alt.shadow_perp_latest_phase || s0.session_phase || '--';
      const ml = alt.macro_latest || {}, mv = (k) => (ml[k] && typeof ml[k] === 'object' ? ml[k].value : ml[k]);
      const yc = alt.yield_curve_2s10s_bps ?? (mv('DGS10') != null && mv('DGS2') != null ? (mv('DGS10') - mv('DGS2')) * 100 : null);
      const hy = alt.hy_oas_pct ?? mv('BAMLH0A0HYM2');
      kpis = `<div class="ros-m3-kpi-grid">${
        _m3Tile(_L('加密 4h 真实 OI', 'Crypto 4h OI'), `${_fmtNum(oiNum, 1)}%`, `FR ${_fmtNum(alt.crypto_4h_fr_coverage_pct || 0, 1)}%`, oiNum >= 80 ? 'is-gain' : 'is-warn', oiNum)
        + _m3Tile(_L('OPRA 期权曲面', 'OPRA Surface'), `${opraD}/60d`, `${alt.opra_rows || 0} ${_L('条快照', 'snaps')}`, 'is-brand', (opraD / 60) * 100)
        + _m3Tile(_L('币安美股 7×24 L2', 'TradFi 7x24 L2'), `${spD}/60d`, `${_esc(ph)} · ${alt.shadow_perp_rows || 0} rows`, ph === 'RTH' ? '' : 'is-gain', (spD / 60) * 100)
        + _m3Tile(_L('FRED 2s10s 利差', 'FRED 2s10s'), yc != null ? `${yc >= 0 ? '+' : ''}${_fmtNum(yc, 0)}bp` : '--', `HY OAS ${hy != null ? _fmtNum(hy, 2) + '%' : '--'}`, yc != null && yc < 0 ? 'is-loss' : 'is-gain')
        + _m3Tile(_L('SEC 法定公告', 'SEC PIT Filings'), `${alt.sec_filings_count || 0}`, `${_L('结构化', 'Events')} ${alt.sec_structured_events_count || 0}`, 'is-brand')
      }</div>`;
    } else {
      kpis = `<div class="ros-m3-banner is-warn"><span>${_esc(alt?.error || _L('点击刷新拉取五大 PIT 非 K 线数据底座', 'Click refresh to load PIT altdata'))}</span></div>`;
    }
    let driftCards = '';
    if (dr && dr.ok !== false) {
      const tf = dr.tradfi || {}, cr = dr.crypto || {};
      const tfSt = String(tf.status || 'WARMING_UP'), crSt = String(cr.status || 'WARMING_UP');
      const stCls = (s) => (s === 'ALIGNED' ? 'is-gain' : (s === 'DRIFT_ALERT' ? 'is-loss' : 'is-warn'));
      const gCur = Number(tf.paper_days ?? 0), gMax = Number(tf.live_gate_target_days || dr.live_gate?.target_days || 90);
      const tfSh = tf.theoretical_safe_haven_weight != null ? `${_fmtNum(tf.theoretical_safe_haven_weight * 100, 0)}%` : '--';
      driftCards = `<div class="ros-m3-split">`
        + `<div class="ros-m3-pane"><div class="ros-m3-pane-head"><span class="ros-m3-pane-title">${_L('美股左轨 · 同源执行漂移', 'US Left-Track Drift')}</span><span class="ros-m3-chip ${stCls(tfSt)}">${_esc(tfSt)}</span></div>`
        + `<div class="ros-m3-kpi-grid is-2">${_m3Tile(_L('L1 权重偏离', 'Weight L1'), tf.weight_l1_drift != null ? _fmtNum(tf.weight_l1_drift, 2) : '--', `${_esc(tf.strategy_mode || '--')} · SH ${tfSh}`, stCls(tfSt)) + _m3Tile(_L('90天实盘门禁', '90d Live Gate'), `${gCur}/${gMax}d`, `${_L('在手持仓', 'Pos')} ${tf.active_positions_count ?? 0}`, 'is-brand', (gCur / Math.max(1, gMax)) * 100)}</div></div>`
        + `<div class="ros-m3-pane"><div class="ros-m3-pane-head"><span class="ros-m3-pane-title">${_L('加密左轨 · 摩擦与回撤漂移', 'Crypto Left-Track Drift')}</span><span class="ros-m3-chip ${stCls(crSt)}">${_esc(crSt)}</span></div>`
        + `<div class="ros-m3-kpi-grid is-2">${_m3Tile(_L('费用漂移', 'Fee Drift'), cr.fee_drift_pct != null ? `${_fmtNum(cr.fee_drift_pct, 2)}%` : '--', `${_esc(cr.strategy_mode || '--')}`, stCls(crSt)) + _m3Tile(_L('最大回撤 / 权益', 'MaxDD / Eq'), cr.max_drawdown_pct != null ? `${_fmtNum(cr.max_drawdown_pct, 2)}%` : '--', cr.equity_usd != null ? `$${_fmtNum(cr.equity_usd, 2)}` : '--', Number(cr.max_drawdown_pct || 0) >= 8 ? 'is-loss' : 'is-gain')}</div></div>`
        + `</div>`;
    }
    box.innerHTML = `<div class="ros-m3-head"><div class="ros-m3-title-wrap"><span class="ros-m3-title">${_L('非 K 线 PIT 数据底座 & 双域模拟盘漂移监控', 'PIT Altdata & Dual-Domain Paper Drift')}</span><span class="ros-m3-chip ${cls}">${_esc(ov)}</span></div><div class="ros-m3-acts"><button id="btnRosAltDriftRefresh" type="button" class="ros-m3-btn"${busy ? ' disabled' : ''} data-ros-action="refresh-alt-drift">${busy ? '…' : _L('刷新遥测', 'Refresh')}</button></div></div>${kpis}${driftCards}`;
  }

  window.rosRefreshAltAndDrift = async function rosRefreshAltAndDrift() {
    const reqId = ++_ROS._altDriftReqId;
    _ROS._adBusy = 1;
    _renderRosAltDriftBar();
    try {
      const fetchJsonChecked = async (url) => {
        const resp = await fetch(url, { cache: 'no-store' });
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        return await resp.json();
      };
      const [altRes, driftRes] = await Promise.allSettled([
        fetchJsonChecked('/api/research/altdata/status'),
        fetchJsonChecked('/api/research/paper-drift/dual'),
      ]);
      if (reqId !== _ROS._altDriftReqId) return;
      _ROS._alt = altRes.status === 'fulfilled'
        ? altRes.value
        : { ok: false, error: String(altRes.reason?.message || 'Fetch failed') };
      _ROS._drift = driftRes.status === 'fulfilled'
        ? driftRes.value
        : { ok: false, error: String(driftRes.reason?.message || 'Fetch failed') };
    } finally {
      if (reqId !== _ROS._altDriftReqId) return;
      _ROS._adBusy = 0;
      _renderRosAltDriftBar();
    }
  };

  /* === 右轨 A 路线独立创新面板 (Material You Expressive) === */
  function _ensureRouteABar() {
    let b = $('rosRouteABar');
    if (b) return b;
    const a = $('rosAltDriftBar') || _ensureAltDriftBar() || $('rosHypRegistryBox');
    if (!a?.parentElement) return null;
    b = document.createElement('div');
    b.id = 'rosRouteABar';
    b.className = 'ros-m3-surface';
    a.parentElement.insertBefore(b, a.nextSibling);
    return b;
  }

  function _renderRosRouteABar() {
    const box = _ensureRouteABar();
    if (!box) return;
    const d = _ROS._routeA, busy = !!_ROS._raBusy;
    const fz = d?.left_track_freeze || {}, lt = (s, fb) => /allweather/i.test(s || '') ? 'AllWeather' : (/meta_carry_4h/i.test(s || '') ? 'MetaCarry4h' : (s || fb));
    const elap = Number(fz.elapsed_days ?? 0), tgt = Number(fz.gate_target_days || 90);
    const pair = `${lt(fz.tradfi_strategy_locked, 'AllWeather')} × ${lt(fz.crypto_strategy_locked, 'MetaCarry4h')}`;
    const fzTxt = fz.frozen ? _L(`左轨已冻结 · 第 ${elap}/${tgt} 天 · ${pair}`, `Left Frozen · Day ${elap}/${tgt} · ${pair}`) : _L('左轨未冻结', 'Left Unfrozen');
    let body = `<div class="ros-m3-banner"><span>${_L('点击刷新加载 Delta-Neutral 套息与 SEC 事件驱动右轨看板', 'Click refresh to load Route A innovation board')}</span></div>`;
    if (d) {
      const dn = d.delta_neutral_carry || {}, cv = dn.cross_venue || {}, se = d.sec_event_alpha || {};
      const nf = dn.net_funding_usd != null ? `$${_fmtNum(dn.net_funding_usd, 2)}` : '$0.00';
      const cc = dn.cash_and_carry_opportunities ?? cv.eligible_cash_and_carry_count ?? 0;
      const sp = dn.cross_venue_spread_opportunities ?? cv.eligible_cross_venue_count ?? 0;
      const src = cv.live_scan ? _L('实时', 'Live') : (cv.cached ? _L('缓存', 'Cache') : _L('待扫', 'Idle'));
      const spTop = Array.isArray(cv.cross_venue_spread_top) && cv.cross_venue_spread_top.length ? cv.cross_venue_spread_top.slice(0, 3) : (Array.isArray(cv.cash_and_carry_top) ? cv.cash_and_carry_top.slice(0, 3) : []);
      const arbRows = spTop.length
        ? `<div class="ros-m3-event-list">${spTop.map((r) => {
            const isSp = r.long_venue && r.short_venue;
            const apy = isSp ? r.net_spread_apy_pct : r.net_apy_on_capital_pct;
            const apyNum = (apy === null || apy === undefined || apy === '') ? NaN : Number(apy);
            const apyLabel = Number.isFinite(apyNum)
              ? `${apyNum > 0 ? '+' : ''}${apyNum.toFixed(1)}% APY`
              : '-- APY';
            const apyChipCls = Number.isFinite(apyNum) && apyNum < 0 ? 'is-loss' : 'is-gain';
            const route = isSp ? `${r.long_venue}→${r.short_venue}` : `${r.venue || 'spot'} C&C`;
            return `<div class="ros-m3-arb-row"><span><b>${_esc(r.symbol)}</b> · ${_esc(route)}</span><span class="ros-m3-chip ${apyChipCls} is-mono">${apyLabel} · ${_fmtNum(r.breakeven_days, 2)}d</span></div>`;
          }).join('')}</div>`
        : `<div class="ros-m3-sub">${_L('点击右上角「跨所扫盘」拉取 Binance / Bybit / OKX 实时套利机会', 'Click Scan to probe live funding spreads')}</div>`;

      const evs = Array.isArray(se.events) ? se.events.slice(0, 4) : [];
      const evRows = evs.length
        ? `<div class="ros-m3-event-list">${evs.map((e) => {
            const et = String(e.event_type || ''), eCls = et === 'INSIDER_OPEN_BUY' || Number(e.polarity || 0) > 0 ? 'is-gain' : (et === 'INSIDER_OPEN_SELL' || Number(e.polarity || 0) < 0 ? 'is-loss' : 'is-warn');
            const usd = e.net_insider_usd ? ` ${_fmtNotional(e.net_insider_usd)}` : '';
            const sum = String(e.summary || '').trim();
            return `<div class="ros-m3-event-item ${eCls}"><div class="ros-m3-event-top"><span><span class="ros-m3-chip is-mono">${_esc(e.form_type || 'SEC')}</span> <span class="ros-m3-event-sym">${_esc(e.symbol || '--')}</span> <span class="ros-m3-chip ${eCls} is-mono">${_esc(et)}${_esc(usd)}</span></span><span class="ros-m3-sub">${_esc(e.filed_date || '')}</span></div>${sum ? `<div class="ros-m3-event-sum">${_esc(sum)}</div>` : ''}</div>`;
          }).join('')}</div>`
        : `<div class="ros-m3-sub">${_L('暂无已入库 SEC 结构化事件', 'No structured SEC events yet')}</div>`;

      body = `<div class="ros-m3-split">`
        + `<div class="ros-m3-pane"><div class="ros-m3-pane-head"><span class="ros-m3-pane-title">${_L('家族 3 · Delta-Neutral 资金费率收租', 'Family 3 · Delta-Neutral Carry')}</span><span class="ros-m3-chip is-brand is-mono">${_esc(dn.health_grade || 'IDLE')} · ${_esc(src)}</span></div>`
        + `<div class="ros-m3-kpi-grid is-4">${_m3Tile(_L('净资金费', 'Net Fund'), nf, `${_L('在手', 'Open')} ${dn.open_pairs_count || 0}`, 'is-gain') + _m3Tile(_L('现永机会', 'C&C'), `${cc}`, `Top ${cv.cash_and_carry_count || 0}`, 'is-brand') + _m3Tile(_L('跨所套利', 'X-Venue'), `${sp}`, `Top ${cv.cross_venue_spread_count || 0}`, 'is-gain') + _m3Tile(_L('资金占用', 'Util'), `${_fmtNum(dn.capital_utilization_pct || 0, 0)}%`, '1.5x Cap', '')}</div>${arbRows}</div>`
        + `<div class="ros-m3-pane"><div class="ros-m3-pane-head"><span class="ros-m3-pane-title">${_L('家族 4 · SEC Form 4 真买 & 8-K 事件流', 'Family 4 · SEC Insider & 8-K Flow')}</span><div class="ros-m3-acts"><span class="ros-m3-chip is-gain is-mono">${_L('真买', 'Buy')} ${se.insider_open_buy_count || 0}</span><span class="ros-m3-chip is-brand is-mono">8-K ${se.form8k_count || 0}</span><span class="ros-m3-chip is-mono">${_L('总', 'All')} ${se.total_count || 0}</span></div></div>${evRows}</div>`
        + `</div>`;
    }
    const dis = busy ? ' disabled' : '';
    box.innerHTML = `<div class="ros-m3-head"><div class="ros-m3-title-wrap"><span class="ros-m3-title">${_L('右轨 A 路线 · 独立创新看板 (Shadow)', 'Route A Innovation Board (Shadow)')}</span><span class="ros-m3-chip ${fz.frozen ? 'is-gain' : 'is-warn'}">${_esc(fzTxt)}</span></div><div class="ros-m3-acts"><button id="btnRosRouteALiveScan" type="button" class="ros-m3-btn is-primary"${dis} data-ros-action="route-a-live-scan">${_L('跨所扫盘', 'Live Scan')}</button><button id="btnRosRouteARefresh" type="button" class="ros-m3-btn"${dis} data-ros-action="route-a-refresh">${busy ? '…' : _L('刷新', 'Refresh')}</button></div></div>${body}`;
  }

  window.rosRefreshRouteABoard = async function rosRefreshRouteABoard(liveScan) {
    const reqId = ++_ROS._routeAReqId;
    _ROS._raBusy = 1;
    _renderRosRouteABar();
    try {
      let payload;
      if (liveScan) {
        payload = await _rosPost('/api/research/route-a/live-scan', {}, 45000);
      } else {
        const resp = await fetch('/api/research/route-a/alpha-board', { cache: 'no-store' });
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        payload = await resp.json();
      }
      if (reqId !== _ROS._routeAReqId) return;
      _ROS._routeA = payload;
    } catch (err) {
      if (reqId !== _ROS._routeAReqId) return;
      _ROS._routeA = { ok: false, error: String(err?.message || 'Fetch failed') };
    } finally {
      if (reqId !== _ROS._routeAReqId) return;
      _ROS._raBusy = 0;
      _renderRosRouteABar();
    }
  };

  /* === 右轨 B 路线 · Execution Alpha 实验室 (Material You Expressive) === */
  function _ensureRouteBBar() {
    let box = $('rosRouteBBar');
    if (box) return box;
    const anchor = $('rosRouteABar')
      || _ensureRouteABar()
      || $('rosAltDriftBar');
    if (!anchor || !anchor.parentElement) return null;
    box = document.createElement('div');
    box.id = 'rosRouteBBar';
    box.className = 'ros-m3-surface';
    anchor.parentElement.insertBefore(box, anchor.nextSibling);
    return box;
  }

  function _renderRosRouteBBar() {
    const box = _ensureRouteBBar();
    if (!box) return;
    const report = _ROS._routeB;
    const isBusy = Boolean(_ROS._rbBusy);
    const algorithms = report?.algorithms || report?.summary?.overall?.algorithms || {};
    const adaptiveMetrics = algorithms.ADAPTIVE_AS_OFI_MAKER || null;
    const savedVsTakerBps = report?.adaptive_vs_taker_saved_bps ?? adaptiveMetrics?.saved_vs_taker_bps;
    const annualAlphaGainPct = report?.estimated_annual_alpha_gain_pct ?? adaptiveMetrics?.estimated_annual_alpha_gain_pct;
    const sourceLabel = report?.cached
      ? _L('缓存', 'Cache')
      : (report?.ok ? _L('离线', 'Calc') : _L('待算', 'Idle'));

    const isFiniteNum = (val) => val != null && val !== '' && Number.isFinite(Number(val));
    const formatBps = (val) => (isFiniteNum(val) ? _fmtNum(val, 2) : '--');
    const formatSigned = (val) => {
      if (!isFiniteNum(val)) return '--';
      const num = Number(val);
      return `${num > 0 ? '+' : ''}${_fmtNum(num, 2)}`;
    };
    const formatMakerFill = (metrics) => {
      const ratio = metrics?.maker_fill_ratio ?? metrics?.maker_fill_rate;
      if (!isFiniteNum(ratio)) return '--';
      const numericRatio = Number(ratio);
      const pct = numericRatio <= 1.0001 ? numericRatio * 100 : numericRatio;
      return `${_fmtNum(pct, 0)}%`;
    };

    let bodyHtml = `<div class="ros-m3-banner"><span>${_L('点击刷新加载 Execution Alpha 四算法降本基准', 'Click refresh for Execution Alpha benchmark')}</span></div>`;
    if (report && report.ok !== false && adaptiveMetrics) {
      const algoOrder = ['NAIVE_TAKER', 'STATIC_POST_ONLY', 'UNIFORM_TWAP', 'ADAPTIVE_AS_OFI_MAKER'];
      const tilesHtml = algoOrder.map((algoKey) => {
        const algoMetrics = algorithms[algoKey] || {};
        const toneClass = algoKey === 'ADAPTIVE_AS_OFI_MAKER'
          ? 'is-gain'
          : (algoKey === 'NAIVE_TAKER' ? 'is-loss' : 'is-brand');
        const savedSuffix = algoKey !== 'NAIVE_TAKER' && isFiniteNum(algoMetrics.saved_vs_taker_bps)
          ? ` · ${formatSigned(algoMetrics.saved_vs_taker_bps)}bp`
          : '';
        return _m3Tile(
          algoKey,
          `${formatBps(algoMetrics.total_is_bps)} bp`,
          `Maker ${formatMakerFill(algoMetrics)}${savedSuffix}`,
          toneClass
        );
      }).join('');

      bodyHtml =
        `<div class="ros-m3-kpi-grid is-4">${tilesHtml}</div>` +
        `<div style="margin-top:8px;padding:7px 10px;border:1px solid var(--border);background:var(--sub-bg);border-radius:10px;font-family:var(--font-code);font-size:11px;display:flex;flex-wrap:wrap;gap:8px;justify-content:space-between">` +
          `<span><b>Perold</b>: ${_L('费', 'Fee')} ${formatBps(adaptiveMetrics.explicit_fee_bps)} + ${_L('冲击', 'Imp')} ${formatBps(adaptiveMetrics.spread_and_impact_bps)} + ${_L('毒流', 'Adv')} ${formatBps(adaptiveMetrics.adverse_selection_bps)} + ${_L('踏空', 'Opp')} ${formatBps(adaptiveMetrics.opportunity_cost_bps)} = <b>${formatBps(adaptiveMetrics.total_is_bps)}bp</b></span>` +
          `<span>${_L('省Taker', 'Save')} <b>${formatSigned(savedVsTakerBps)}bp</b> · ${_L('年化', 'Ann')} <b>${formatSigned(annualAlphaGainPct)}%</b></span>` +
        `</div>`;
    } else if (report && report.ok === false) {
      bodyHtml = `<div class="ros-m3-banner is-warn"><span>${_esc(report.error || report.reason || _L('数据不足', 'No bars'))}</span></div>`;
    }

    const disabledAttr = isBusy ? ' disabled' : '';
    const summaryChip = isFiniteNum(savedVsTakerBps)
      ? `<span class="ros-m3-chip ${Number(savedVsTakerBps) >= 0 ? 'is-gain' : 'is-warn'} is-mono">${formatSigned(savedVsTakerBps)}bp · ${formatSigned(annualAlphaGainPct)}%/yr · ${_esc(sourceLabel)}</span>`
      : `<span class="ros-m3-chip is-brand is-mono">${_esc(sourceLabel)} · Shadow</span>`;

    box.innerHTML =
      `<div class="ros-m3-head">` +
        `<div class="ros-m3-title-wrap">` +
          `<span class="ros-m3-title">${_L('右轨 B · Execution Alpha 实验室', 'Route B · Execution Alpha Lab')}</span>` +
          `${summaryChip}` +
        `</div>` +
        `<div class="ros-m3-acts">` +
          `<button id="btnRosRouteBRecalc" type="button" class="ros-m3-btn is-primary"${disabledAttr} data-ros-action="route-b-recalc">${_L('重算', 'Recalc')}</button>` +
          `<button id="btnRosRouteBRefresh" type="button" class="ros-m3-btn"${disabledAttr} data-ros-action="route-b-refresh">${isBusy ? '…' : _L('刷新', 'Refresh')}</button>` +
        `</div>` +
      `</div>` +
      bodyHtml;
  }

  window.rosRefreshExecAlpha = async function rosRefreshExecAlpha(forceRefresh) {
    const reqId = ++_ROS._routeBReqId;
    _ROS._rbBusy = 1;
    _renderRosRouteBBar();
    try {
      let payload;
      if (forceRefresh) {
        payload = await _rosPost('/api/research/route-b/execution-alpha/refresh', {}, 60000);
      } else {
        const resp = await fetch('/api/research/route-b/execution-alpha', { cache: 'no-store' });
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        payload = await resp.json();
      }
      if (reqId !== _ROS._routeBReqId) return;
      _ROS._routeB = payload;
    } catch (err) {
      if (reqId !== _ROS._routeBReqId) return;
      _ROS._routeB = { ok: false, error: String(err?.message || 'Fetch failed') };
    } finally {
      if (reqId !== _ROS._routeBReqId) return;
      _ROS._rbBusy = 0;
      _renderRosRouteBBar();
    }
  };

  window.refreshResearchOsI18n = function refreshResearchOsI18n() {
    if (_ROS.initialized) {
      _initPqSelects();
      _ensureSimDateRangeBar();
    }
    _syncRosSideAndHero();
    if (_ROS.warehouse) renderRosWarehouseBadge(_ROS.warehouse);
    if (_ROS.overview) renderRosOverview();
    if (_ROS.dispatcherStatus) _renderRosAiDispatcher(_ROS.dispatcherStatus);
    if (_ROS.shadowStatus) _renderRosShadowTrack(_ROS.shadowStatus);
    if (_ROS.hypothesesData) _renderRosHypothesisRegistry(_ROS.hypothesesData, _ROS.hypothesesAuditData);
    if ($('rosAltDriftBar')) _renderRosAltDriftBar();
    if ($('rosRouteABar')) _renderRosRouteABar();
    if ($('rosRouteBBar')) _renderRosRouteBBar();
    if (_ROS.csData) {
      if (_ROS.step === 'cross_sectional') {
        _setStatusBanner(_ROS.csData.data_meta, _ROS.csData.ok ? '' : _ROS.csData.error);
      }
      renderRosCrossSectional(_ROS.csData);
    }
    if (_ROS.featuresData) {
      if (_ROS.step === 'features') {
        _setStatusBanner(_ROS.featuresData.data_meta, _ROS.featuresData.ok ? '' : _ROS.featuresData.error);
      }
      renderRosFeatures(_ROS.featuresData);
    }
    if (_ROS.footprintData) renderRosFootprint(_ROS.footprintData);
    if (_ROS.factorData) {
      if (_ROS.step === 'factor') {
        _setStatusBanner(_ROS.factorData.data_meta, _ROS.factorData.ok ? '' : _ROS.factorData.error);
      }
      renderRosFactorLab(_ROS.factorData);
    }
    if (_ROS.factorTreeData) renderRosFactorTree(_ROS.factorTreeData);
    if (_ROS.corrData) renderRosCorrelationMatrix(_ROS.corrData);
    if (_ROS.simData) {
      if (_ROS.step === 'simulation') {
        _setStatusBanner(_ROS.simData.data_meta, _ROS.simData.ok ? '' : _ROS.simData.error);
      }
      renderRosSimulation(_ROS.simData);
    }
    if (_ROS.regimeData) {
      if (_ROS.step === 'regime') {
        _setStatusBanner(_ROS.regimeData.data_meta, _ROS.regimeData.ok ? '' : _ROS.regimeData.error);
      }
      renderRosRegime(_ROS.regimeData);
    }
    if (_ROS.ctaData) {
      if (_ROS.step === 'cta') {
        _setStatusBanner(_ROS.ctaData.data_meta, _ROS.ctaData.ok ? '' : _ROS.ctaData.error);
      }
      renderRosCta(_ROS.ctaData);
    }
    if (_ROS.llmAuditData) renderRosLlmAudit(_ROS.llmAuditData);
  };

  window.redrawResearchOsCharts = function redrawResearchOsCharts() {
    if (_ROS.step === 'cross_sectional' && _ROS.csData) renderRosCrossSectional(_ROS.csData);
    else if (_ROS.step === 'features') {
      if (_ROS.featuresData) renderRosFeatures(_ROS.featuresData);
      if (_ROS.footprintData) renderRosFootprint(_ROS.footprintData);
    }
    else if (_ROS.step === 'factor' && _ROS.factorData) renderRosFactorLab(_ROS.factorData);
    else if (_ROS.step === 'simulation' && _ROS.simData) renderRosSimulation(_ROS.simData);
    else if (_ROS.step === 'regime' && _ROS.regimeData) renderRosRegime(_ROS.regimeData);
    else if (_ROS.step === 'cta' && _ROS.ctaData) renderRosCta(_ROS.ctaData);
  };

  if (window.pqChartEngine && typeof window.pqChartEngine.onChange === 'function') {
    window.pqChartEngine.onChange(() => {
      if (_ROS.step === 'regime' && _ROS.regimeData) renderRosRegime(_ROS.regimeData);
    });
  }

  const _ROS_ACTION_HANDLERS = {
    'sync-warehouse': () => window.rosSyncWarehouse(),
    'select-symbol': (el) => el.dataset.symbol && window.rosSelectSymbol(el.dataset.symbol),
    'sim-cat-filter': (el) => window.rosSetSimCatFilter(el.dataset.cat || 'all'),
    'apply-preset': (el) => el.dataset.formula && window.rosApplyPresetFactor(el.dataset.formula),
    'load-saved-run': (el) => el.dataset.runId && window.rosLoadSavedRun(el.dataset.runId),
    'delete-saved-run': (el) => el.dataset.runId && window.rosDeleteSavedRun(el.dataset.runId),
    'sim-date-preset': (el) => window.rosSetSimDatePreset(el.dataset.preset || 'all'),
    'open-date-picker': (el) => window.rosOpenSimDatePicker(el.dataset.field || 'start', el),
    'dp-pick-year': (el) => window.rosDpPickYear(Number(el.dataset.year)),
    'dp-pick-month': (el) => window.rosDpPickMonth(Number(el.dataset.month)),
    'dp-select-day': (el) => el.dataset.day && window.rosDpSelectDay(el.dataset.day),
    'dp-shift-month': (el) => window.rosDpShiftMonth(Number(el.dataset.delta || 0)),
    'dp-toggle-year': () => window.rosDpToggleYearMode(),
    'dp-clear-field': () => window.rosDpClearField(),
    'select-cs-factor': (el) => el.dataset.factorId && window.rosSelectCsFactor(el.dataset.factorId),
    'run-cross-market-blind': () => window.rosRunCrossMarketBlindTest(),
    'select-ai-stage': (el) => el.dataset.stageId && window.rosSelectAiStage(el.dataset.stageId),
    'asym-factor-action': (el) => el.dataset.factorId && el.dataset.factorOp && window.rosAsymmetricFactorAction(el.dataset.factorId, el.dataset.factorOp),
    'refresh-dispatcher': () => window.rosRefreshAiDispatcherStatus(),
    'shadow-deploy': () => window.rosDeployChampionToShadow(),
    'shadow-step': () => window.rosStepShadowPaper(),
    'shadow-parity': () => window.rosRunShadowParityAudit(),
    'shadow-promote': () => window.rosPromoteShadowCandidate(),
    'shadow-toggle': () => window.rosToggleShadowPaper(),
    'shadow-refresh': () => window.rosRefreshShadowStatus(),
    'promote-hypothesis': (el) => el.dataset.hid && window.rosPromoteHypothesisShadow(el.dataset.hid),
    'load-blueprint': () => window.rosLoadMultiPodBlueprint(),
    'run-hyp-audit': () => window.rosRunHypothesisAudit(),
    'refresh-alt-drift': () => window.rosRefreshAltAndDrift(),
    'route-a-live-scan': () => window.rosRefreshRouteABoard(true),
    'route-a-refresh': () => window.rosRefreshRouteABoard(false),
    'route-b-recalc': () => window.rosRefreshExecAlpha(true),
    'route-b-refresh': () => window.rosRefreshExecAlpha(false),
  };

  let _rosDelegatedBound = false;
  function _bindRosDelegatedEvents() {
    if (_rosDelegatedBound || typeof document === 'undefined') return;
    _rosDelegatedBound = true;
    document.addEventListener('click', (ev) => {
      const target = ev && ev.target && typeof ev.target.closest === 'function'
        ? ev.target.closest('[data-ros-action]')
        : null;
      if (!target || target.disabled) return;
      if (!target.closest('#partitionResearchOsView, #pqRosDatePickerPop')) return;
      const handler = _ROS_ACTION_HANDLERS[target.dataset.rosAction || ''];
      if (typeof handler === 'function') handler(target);
    });
  }
  _bindRosDelegatedEvents();

  let _rosResizeTimer = null;
  window.addEventListener('resize', () => {
    if (_rosResizeTimer) clearTimeout(_rosResizeTimer);
    _rosResizeTimer = setTimeout(() => {
      _rosResizeTimer = null;
      const view = $('partitionResearchOsView');
      if (view && view.style.display !== 'none') {
        window.redrawResearchOsCharts();
      }
    }, 150);
  });
})();
