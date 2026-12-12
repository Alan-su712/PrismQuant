/* PrismQuant Risk Command Center — Independent 6-Layer Defense Dashboard
 * Read-only telemetry aggregation from /api/risk/overview; reuses audited /api/kill, /api/resume & /api/settings.
 */
(function () {
  'use strict';

  const _RC = {
    active: false,
    loading: false,
    data: null,
    scope: 'all',        // all | tradfi | crypto
    lightFilter: 'all',  // all | held | red | yellow | green
    eventFilter: 'all',  // all | reject | stop | kill | security
    quickOpen: false,
    saving: false,
    saveFeedback: null,  // { ok: boolean, msg: string }
    reqSeq: 0,
  };

  function _L(cn, en) {
    if (typeof loc === 'function') return loc(cn, en);
    return cn;
  }

  function _esc(v) {
    if (typeof escapeHtml === 'function') return escapeHtml(String(v == null ? '' : v));
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function _locBackend(v) {
    const s = String(v == null ? '' : v);
    if (typeof localizeBackendText === 'function') return localizeBackendText(s);
    return s;
  }

  function _fmtUsd(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return '--';
    return '$' + n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function _fmtPct(v, dec = 2) {
    const n = Number(v);
    if (!Number.isFinite(n)) return '--';
    return n.toFixed(dec) + '%';
  }

  function _fmtTime(iso) {
    const raw = String(iso || '').trim();
    if (!raw) return '--';
    const d = new Date(raw);
    if (Number.isNaN(d.getTime())) return raw.slice(0, 19).replace('T', ' ');
    const pad = (x) => String(x).padStart(2, '0');
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function _meterTone(pct) {
    const n = Number(pct) || 0;
    if (n >= 85) return 'loss';
    if (n >= 60) return 'warn';
    return 'gain';
  }

  function _ringSvg(score, level) {
    const s = Math.max(0, Math.min(100, Number(score) || 0));
    const r = 36;
    const c = 2 * Math.PI * r;
    const offset = c * (1 - s / 100);
    const tone = level === 'critical' ? 'var(--loss)' : (level === 'warn' ? 'var(--warn)' : 'var(--gain)');
    const glow = level === 'critical' ? 'var(--loss-bg)' : (level === 'warn' ? 'var(--warn-bg)' : 'var(--gain-bg)');
    return `
      <div class="rc-ring-wrap" style="--rc-ring-glow:${glow};" aria-label="${_esc(_L('生存安全评分', 'Survival Safety Score'))}: ${s}/100">
        <svg class="rc-ring-svg" viewBox="0 0 88 88" width="88" height="88" aria-hidden="true">
          <circle class="rc-ring-track" cx="44" cy="44" r="${r}" />
          <circle class="rc-ring-fill" cx="44" cy="44" r="${r}" style="stroke:${tone};stroke-dasharray:${c.toFixed(2)};stroke-dashoffset:${offset.toFixed(2)};" />
        </svg>
        <div class="rc-ring-val">
          <span class="rc-ring-num">${s}</span>
          <span class="rc-ring-sub">/100</span>
        </div>
      </div>`;
  }

  function _layerIconSvg(layerKey) {
    const map = {
      l1: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/>',
      l2: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/><circle cx="12" cy="16" r="1"/>',
      l3: '<path d="M3 12h4l3-7 4 14 3-7h4"/>',
      l4: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4"/><path d="M12 12 18 6"/>',
      l5: '<path d="M12 3l1.8 4.2L18 9l-4.2 1.8L12 15l-1.8-4.2L6 9l4.2-1.8L12 3z"/><path d="M19 15l.9 2.1L22 18l-2.1.9L19 21l-.9-2.1L16 18l2.1-.9L19 15z"/>',
      l6: '<path d="M12 2L4 5v6.09c0 5.05 3.41 9.76 8 10.91 4.59-1.15 8-5.86 8-10.91V5l-8-3z"/><rect x="9" y="10" width="6" height="5" rx="1"/><path d="M10 10V8.5a2 2 0 1 1 4 0V10"/>',
    };
    return `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${map[layerKey] || map.l1}</svg>`;
  }

  function _evIconSvg(category) {
    if (category === 'kill' || category === 'stop') {
      return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="7.86 2 16.14 2 22 7.86 22 16.14 16.14 22 7.86 22 2 16.14 2 7.86 7.86 2"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>';
    }
    if (category === 'security') {
      return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>';
    }
    return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>';
  }

  function _renderMeter(label, valueTxt, limitTxt, pct) {
    const p = Math.max(0, Math.min(100, Number(pct) || 0));
    const tone = _meterTone(p);
    return `
      <div class="rc-meter">
        <div class="rc-meter-head">
          <span class="rc-meter-label">${_esc(label)}</span>
          <span class="rc-meter-val"><b class="tone-${tone}">${_esc(valueTxt)}</b> <span class="muted">/ ${_esc(limitTxt)}</span></span>
        </div>
        <div class="rc-meter-bar" role="progressbar" aria-valuenow="${p}" aria-valuemin="0" aria-valuemax="100">
          <span class="rc-meter-fill tone-${tone}" style="width:${p.toFixed(1)}%"></span>
        </div>
      </div>`;
  }

  function _renderListRows(items) {
    return `<div class="rc-list-group">${items.map((it) => `
      <div class="rc-list-row">
        <span class="rc-list-k">${_esc(it.k)}</span>
        <span class="rc-list-v${it.cls ? ' ' + it.cls : ''}"${it.attrs || ''}>${it.raw ? it.v : _esc(it.v)}</span>
      </div>`).join('')}</div>`;
  }

  function _cleanVenueLabel(raw) {
    const s = String(raw || '').trim();
    if (!s) return '--';
    if (typeof isNonZhLang === 'function' && isNonZhLang()) {
      const stripped = s.replace(/\s*[（(][^()（）]*[\u4e00-\u9fff][^()（）]*[）)]\s*/g, '').trim();
      return stripped || s;
    }
    return s;
  }

  function _groupRiskEvents(events) {
    const groups = [];
    for (const ev of events) {
      const msg = _locBackend(ev.message || ev.event || '');
      const key = `${ev.category || 'alert'}|${ev.symbol || ''}|${msg}`;
      const prev = groups.length ? groups[groups.length - 1] : null;
      if (prev && prev._key === key) {
        prev.count += 1;
        prev.oldestTime = ev.time || prev.oldestTime;
      } else {
        groups.push({
          _key: key,
          category: ev.category || 'alert',
          symbol: ev.symbol || '',
          message: msg,
          latestTime: ev.time || '',
          oldestTime: ev.time || '',
          count: 1,
        });
      }
    }
    return groups;
  }

  function _fmtShortClock(iso) {
    const full = _fmtTime(iso);
    const parts = full.split(' ');
    return parts.length > 1 ? parts[1].slice(0, 5) : full;
  }

  function _renderHero(d) {
    const ov = d.overall || {};
    const m = d.meters || {};
    const slots = m.slots || {};
    const conc = m.concentration || {};
    const dd = m.daily_drawdown || {};
    const isKill = Boolean(ov.kill_switch);
    const level = ov.level || 'ok';
    const levelPillCls = level === 'critical' ? 'pill-loss' : (level === 'warn' ? 'pill-warn' : 'pill-gain');
    const levelText = level === 'critical'
      ? _L('熔断 / 停机态', 'HALTED / CRITICAL')
      : (level === 'warn' ? _L('降仓警戒态', 'ELEVATED WATCH') : _L('正常护航态', 'ALL SYSTEMS NOMINAL'));
    const headline = _L(
      ov.headline_cn || '六层纵深风控全链路正常护航 · 所有硬红线均在安全边际内',
      ov.headline_en || 'All 6 defense layers nominal · Positions and drawdowns within hard limits'
    );

    const scopeBtn = (key, label) =>
      `<button type="button" class="rc-seg-btn${_RC.scope === key ? ' active' : ''}" data-rc-scope="${key}">${_esc(label)}</button>`;

    return `
      <section class="card rc-hero level-${_esc(level)}">
        <div class="rc-hero-top">
          <div class="rc-hero-id">
            ${_ringSvg(ov.score, level)}
            <div class="rc-hero-copy">
              <div class="rc-hero-title-row">
                <h2 class="rc-title">${_esc(_L('风控中心 · 六层纵深防御总控', 'Risk Command Center · 6-Layer Defense'))}</h2>
                <span class="pill ${levelPillCls}">${_esc(levelText)}</span>
                ${isKill ? `<span class="pill pill-loss">${_esc(_L('KILL 急停生效中', 'KILL SWITCH ACTIVE'))}</span>` : ''}
              </div>
              <p class="rc-headline">${_esc(headline)}</p>
              <div class="rc-hero-meta">
                <span>${_esc(_L('当前渠道', 'Venue'))}: <b>${_esc(_cleanVenueLabel(ov.venue_label || ov.venue || '--'))}</b></span>
                <span>·</span>
                <span>${_esc(_L('快照时间', 'Snapshot'))}: <b>${_esc(_fmtTime(d.generated_at))}</b></span>
              </div>
            </div>
          </div>

          <div class="rc-hero-actions">
            <div class="rc-seg" role="tablist" aria-label="${_esc(_L('市场视角', 'Risk Scope'))}">
              ${scopeBtn('all', _L('全市场全景', 'All Markets'))}
              ${scopeBtn('tradfi', _L('美股传统金融', 'US Equities'))}
              ${scopeBtn('crypto', _L('加密衍生品', 'Crypto Perps'))}
            </div>
            <div class="rc-btn-row">
              ${isKill
                ? `<button type="button" class="rc-m3-btn is-primary" data-rc-act="resume">${_esc(_L('解除 KILL 恢复运行', 'Resume Trading'))}</button>`
                : `<button type="button" class="rc-m3-btn is-danger" data-rc-act="kill">${_esc(_L('紧急 KILL 停机', 'Emergency KILL'))}</button>`}
              <div class="rc-m3-btn-group">
                <button type="button" class="rc-m3-btn is-tonal" data-rc-act="settings-risk">${_esc(_L('风控参数', 'Risk Rules'))}</button>
                <button type="button" class="rc-m3-btn is-tonal" data-rc-act="settings-vault">${_esc(_L('金库审计', 'Vault'))}</button>
                <button type="button" class="rc-m3-btn is-tonal" data-rc-act="refresh">${_esc(_RC.loading ? _L('刷新中…', 'Syncing…') : _L('刷新', 'Refresh'))}</button>
              </div>
            </div>
          </div>
        </div>

        <div class="rc-meters-grid">
          ${_renderMeter(
            _L('持仓槽位占用', 'Open Position Slots'),
            `${slots.used ?? 0}`,
            `${slots.limit ?? 0} ${_L('槽', 'slots')}`,
            slots.pct
          )}
          ${_renderMeter(
            _L('单票最高集中度', 'Top Single-Name Concentration') + (conc.max_symbol ? ` (${conc.max_symbol})` : ''),
            _fmtPct(conc.max_weight_pct ?? 0, 1),
            _fmtPct(conc.limit_pct ?? 0, 1),
            conc.pct_of_limit
          )}
          ${_renderMeter(
            _L('当日回撤熔断水位', 'Intraday Drawdown Circuit'),
            _fmtPct(dd.current_pct ?? 0, 2),
            _fmtPct(dd.limit_pct ?? 0, 2),
            dd.pct_of_limit
          )}
        </div>
      </section>`;
  }

  function _renderLayers(d) {
    const layers = d.layers || {};
    const l1 = layers.l1_gate || {};
    const l2 = layers.l2_futures || {};
    const l3 = layers.l3_regime || {};
    const l4 = layers.l4_radar || {};
    const l5 = layers.l5_llm || {};
    const l6 = layers.l6_security || {};
    const imm = l6.immutable_live_rules || {};

    const showTradfi = _RC.scope === 'all' || _RC.scope === 'tradfi';
    const showCrypto = _RC.scope === 'all' || _RC.scope === 'crypto';

    // L1 事前硬风控闸门
    const l1Tok = l1.schwab_token_health || {};
    const l1Rows = [
      { k: _L('最大买卖点差', 'Max Spread'), v: `${l1.max_spread_bps} bps` },
      { k: _L('报价新鲜度上限', 'Max Quote Age'), v: `${l1.max_quote_age_s} s` },
      { k: _L('胖手指限价偏离', 'Fat-Finger Cap'), v: _fmtPct(l1.max_limit_deviation_pct, 2) },
      { k: _L('美股交易时段', 'US Session Mode'), v: String(l1.us_session_mode || '23h').toUpperCase() },
    ];
    if (showTradfi && l1Tok.configured) {
      let tokLabel = _L('正常', 'OK');
      let tokCls = '';
      let tokAttrs = '';
      if (l1Tok.status === 'expired') {
        tokLabel = _L('已过期 · 点此重授权', 'Expired · Re-Auth');
        tokCls = 'is-loss is-link';
        tokAttrs = ' onclick="openSettingsDrawer(\'venue\')"';
      } else if (l1Tok.status === 'expiring_soon') {
        tokLabel = _L(`剩 ${l1Tok.hours_remaining}h · 去续签`, `${l1Tok.hours_remaining}h left · Renew`);
        tokCls = 'is-warn is-link';
        tokAttrs = ' onclick="openSettingsDrawer(\'venue\')"';
      } else if (typeof l1Tok.hours_remaining === 'number') {
        const daysLeft = (l1Tok.hours_remaining / 24).toFixed(1);
        tokLabel = _L(`剩 ${daysLeft} 天`, `${daysLeft}d left`);
      }
      l1Rows.push({ k: _L('嘉信 OAuth 令牌', 'Schwab OAuth Token'), v: tokLabel, cls: tokCls, attrs: tokAttrs });
    }
    const l1Badge = l1.kill_switch
      ? `<span class="pill pill-loss">${_esc(_L('已急停', 'HALTED'))}</span>`
      : (l1Tok.needs_reauth && showTradfi
        ? `<span class="pill pill-warn">${_esc(_L('令牌需续签', 'Token Renew'))}</span>`
        : `<span class="pill pill-gain">${_esc(_L('Fail-Closed 护航', 'Fail-Closed ON'))}</span>`);
    const l1Html = `
      <article class="card rc-layer-card">
        <div class="rc-layer-head">
          <div class="rc-layer-id">
            <span class="rc-layer-icon tone-brand">${_layerIconSvg('l1')}</span>
            <div class="rc-layer-titles">
              <span class="rc-layer-eyebrow">LAYER 01</span>
              <h3>${_esc(_L('事前硬风控闸门', 'Pre-Trade Hard Risk Gate'))}</h3>
            </div>
          </div>
          ${l1Badge}
        </div>
        <div class="rc-stat-pair">
          <div class="rc-stat-item">
            <span class="rc-stat-lbl">${_esc(_L('盘中硬止损', 'Hard Stop-Loss'))}</span>
            <strong class="rc-stat-val">${_fmtPct(l1.stop_loss_pct, 1)}</strong>
          </div>
          <div class="rc-stat-item">
            <span class="rc-stat-lbl">${_esc(_L('单日停机熔断', 'Daily Circuit'))}</span>
            <strong class="rc-stat-val">${_fmtPct(l1.daily_loss_limit_pct, 1)}</strong>
          </div>
        </div>
        ${_renderListRows(l1Rows)}
      </article>`;

    // L2 加密永续合约 7 道保命锁
    const isAgg = l2.crypto_risk_profile === 'aggressive' || l2.crypto_risk_profile === 'micro_challenge';
    const l2Badge = isAgg
      ? `<span class="pill pill-warn">${_esc(_L('积极进取档', 'Aggressive'))}</span>`
      : `<span class="pill pill-info">${_esc(_L('标准稳健档', 'Standard'))}</span>`;
    const l2LevTxt = l2.leverage_mode === 'auto'
      ? `${_L('自动', 'Auto')} · ${_L('荐', 'Rec')} ${l2.recommended_leverage || 3}×`
      : `${l2.current_leverage}× (${_L('荐', 'Rec')} ${l2.recommended_leverage || 3}×)`;
    const l2Rows = [
      { k: _L('极端资金费率锁 (8h)', 'Funding Cap (8h)'), v: _fmtPct(l2.extreme_funding_8h_pct || 0.15, 2) },
      { k: _L('合约单日回撤锁', 'Perp Daily Stop'), v: _fmtPct(l2.max_daily_drawdown_pct || 5.0, 1) },
      { k: _L('合约在途持仓', 'Open Perp Pos'), v: String(l2.open_futures_positions ?? 0) },
      { k: _L('沙盒合约净值', 'Perp Sandbox Eq'), v: _fmtUsd(l2.futures_equity_usd) },
    ];
    const l2TradfiRows = [
      { k: _L('盘前/盘后仓位系数', 'Extended Size Scale'), v: `${Number(l1.extended_position_scale ?? 0.75).toFixed(2)}×` },
      { k: _L('23H 夜盘仓位系数', 'Overnight Size Scale'), v: `${Number(l1.overnight_position_scale ?? 0.50).toFixed(2)}×` },
      { k: _L('夜盘点差熔断上限', 'Overnight Spread Cap'), v: `${Number(l1.overnight_max_spread_bps ?? 50)} bps` },
      { k: _L('集合竞价缓冲护栏', 'Auction Buffer Guard'), v: _L('已启用 · 防跳空滑点', 'Enabled · Anti-Gap') },
    ];
    const l2Html = showCrypto ? `
      <article class="card rc-layer-card">
        <div class="rc-layer-head">
          <div class="rc-layer-id">
            <span class="rc-layer-icon tone-warn">${_layerIconSvg('l2')}</span>
            <div class="rc-layer-titles">
              <span class="rc-layer-eyebrow">LAYER 02</span>
              <h3>${_esc(_L('加密合约 7 道保命锁', 'Crypto Perps 7-Lock Guard'))}</h3>
            </div>
          </div>
          ${l2Badge}
        </div>
        <div class="rc-stat-pair">
          <div class="rc-stat-item">
            <span class="rc-stat-lbl">${_esc(_L('杠杆策略', 'Leverage'))}</span>
            <strong class="rc-stat-val is-sm">${_esc(l2LevTxt)}</strong>
          </div>
          <div class="rc-stat-item">
            <span class="rc-stat-lbl">${_esc(_L('强平/止损缓冲比', 'Liq/Stop Buffer'))}</span>
            <strong class="rc-stat-val">≥ ${_esc(l2.min_liq_stop_buffer_ratio || 2.2)}×</strong>
          </div>
        </div>
        ${_renderListRows(l2Rows)}
        ${l2.leverage_audit_summary ? `<div class="rc-layer-foot">${_esc(_locBackend(l2.leverage_audit_summary))}</div>` : ''}
      </article>` : `
      <article class="card rc-layer-card">
        <div class="rc-layer-head">
          <div class="rc-layer-id">
            <span class="rc-layer-icon tone-info">${_layerIconSvg('l2')}</span>
            <div class="rc-layer-titles">
              <span class="rc-layer-eyebrow">LAYER 02</span>
              <h3>${_esc(_L('美股 23H 扩展时段保护锁', 'US 23H Extended-Hours Guard'))}</h3>
            </div>
          </div>
          <span class="pill pill-info">${_esc(_L('23H 盘前/夜盘护航', '23H Guarded'))}</span>
        </div>
        <div class="rc-stat-pair">
          <div class="rc-stat-item">
            <span class="rc-stat-lbl">${_esc(_L('盘前/盘后点差上限', 'Ext Spread Cap'))}</span>
            <strong class="rc-stat-val">${Number(l1.extended_max_spread_bps ?? 35)} bps</strong>
          </div>
          <div class="rc-stat-item">
            <span class="rc-stat-lbl">${_esc(_L('挂单超时自动撤改', 'Stale Cancel Cycles'))}</span>
            <strong class="rc-stat-val">${Number(l1.stale_order_cancel_cycles ?? 2)} ${_esc(_L('轮', 'cyc'))}</strong>
          </div>
        </div>
        ${_renderListRows(l2TradfiRows)}
        <div class="rc-layer-foot">${_esc(_L('非核心常规时段自动收紧点差闸门与夜盘仓位系数，杜绝流动性枯竭插针成交。', 'Extended and overnight sessions automatically tighten spread caps and position sizing to prevent thin-book fills.'))}</div>
      </article>`;

    // L3 波动率与体制动态降仓（美股与加密全视角 3×2 完整展示，绝不留右下角空缺）
    const isCryptoOnly = _RC.scope === 'crypto';
    const panic = String(l3.panic_level || 'CALM').toUpperCase();
    const l3Cls = panic === 'BACKWARDATION' ? 'pill-loss' : (panic === 'ELEVATED' ? 'pill-warn' : 'pill-gain');
    const l3IconTone = panic === 'BACKWARDATION' ? 'tone-loss' : (panic === 'ELEVATED' ? 'tone-warn' : 'tone-gain');
    const l3Txt = isCryptoOnly
      ? (panic === 'BACKWARDATION'
        ? _L('极端插针 · 降仓护航', 'Extreme Vol · Scaling Down')
        : (panic === 'ELEVATED' ? _L('波动升温', 'Crypto Vol Elevated') : _L('加密体制平稳', 'Crypto Regime Calm')))
      : (panic === 'BACKWARDATION'
        ? _L('恐慌倒挂 · 自动降仓', 'Backwardation · Scaling Down')
        : (panic === 'ELEVATED' ? _L('波动升温', 'Vol Elevated') : _L('期限结构平静', 'Term Structure Calm')));
    const l3Rows = isCryptoOnly
      ? [
        { k: _L('加密市场体制 (HMM)', 'Crypto HMM Regime'), v: String(l3.regime_label || 'NORMAL') },
        { k: _L('加密主执行策略', 'Crypto Strategy'), v: String(l3.crypto_strategy_mode || l3.strategy_mode || 'pure_math_cta') },
        { k: _L('相关性聚类降权', 'Corr Cluster Damping'), v: _L('已启用 · 防同涨同跌', 'Active · Anti-Cluster') },
        { k: _L('整点插针流动性避险', 'Hourly Spike Filter'), v: _L('Maker / 限价保护', 'Maker / Limit Guard') },
      ]
      : [
        { k: _L('市场体制状态', 'Market Regime'), v: String(l3.regime_label || 'NORMAL') },
        { k: _L('当前主策略', 'Active Strategy'), v: String(l3.strategy_mode || '--') },
        { k: _L('期限结构档位', 'Term Structure'), v: panic },
      ];
    const l3Html = `
      <article class="card rc-layer-card">
        <div class="rc-layer-head">
          <div class="rc-layer-id">
            <span class="rc-layer-icon ${l3IconTone}">${_layerIconSvg('l3')}</span>
            <div class="rc-layer-titles">
              <span class="rc-layer-eyebrow">LAYER 03</span>
              <h3>${_esc(isCryptoOnly ? _L('波动率、资金费率与体制守门', 'Crypto Vol, Carry & Regime Gate') : _L('波动率与体制守门', 'Vol Term & Regime Gate'))}</h3>
            </div>
          </div>
          <span class="pill ${l3Cls}">${_esc(l3Txt)}</span>
        </div>
        <div class="rc-stat-pair">
          <div class="rc-stat-item">
            <span class="rc-stat-lbl">${_esc(_L('仓位缩放乘数', 'Size Multiplier'))}</span>
            <strong class="rc-stat-val">${Number(l3.size_multiplier ?? 1).toFixed(2)}×</strong>
          </div>
          <div class="rc-stat-item">
            <span class="rc-stat-lbl">${_esc(isCryptoOnly ? _L('资金费率熔断阈值', 'Funding Carry Cap') : _L('VIX 期限比', 'VIX Term Ratio'))}</span>
            <strong class="rc-stat-val">${isCryptoOnly ? _fmtPct(l2.extreme_funding_8h_pct || 0.15, 2) : (l3.term_ratio != null ? Number(l3.term_ratio).toFixed(3) : '--')}</strong>
          </div>
        </div>
        ${_renderListRows(l3Rows)}
        <div class="rc-layer-foot">${_esc(isCryptoOnly
          ? _L('结合波动率目标倒数加权、跨币种相关性降权与资金费率极值过滤，动态压制高危行情敞口。', 'Combines Volatility Targeting, cross-coin correlation damping, and funding carry caps to suppress tail risk.')
          : (l3.regime_detail ? _locBackend(l3.regime_detail) : _L('波动率与隐含期限结构平稳，维持基准仓位系数。', 'Volatility term structure calm; baseline sizing active.')))}</div>
      </article>`;

    // L4 实盘持仓只读风控雷达 & 生存纪律
    const alertCnt = Number(l4.radar_alert_count || 0);
    const l4Cls = alertCnt > 0 ? 'pill-warn' : 'pill-gain';
    const l4Rows = [
      { k: _L('实盘只读净值', 'Live Read-Only Eq'), v: l4.radar_equity_usd != null ? _fmtUsd(l4.radar_equity_usd) : _L('未连实盘', 'Not Connected') },
      { k: _L('实盘融资借款', 'Live Margin Debt'), v: _fmtUsd(l4.radar_margin_usd ?? 0) },
      { k: _L('雷达告警状态', 'Radar Alerts'), v: alertCnt > 0 ? _L(`${alertCnt} 项待核查`, `${alertCnt} Active`) : _L('零异常', 'All Clear'), cls: alertCnt > 0 ? 'is-warn' : 'is-gain' },
    ];
    const l4Html = `
      <article class="card rc-layer-card">
        <div class="rc-layer-head">
          <div class="rc-layer-id">
            <span class="rc-layer-icon ${alertCnt > 0 ? 'tone-warn' : 'tone-gain'}">${_layerIconSvg('l4')}</span>
            <div class="rc-layer-titles">
              <span class="rc-layer-eyebrow">LAYER 04</span>
              <h3>${_esc(_L('实盘雷达与生存纪律', 'Live Radar & Survival Discipline'))}</h3>
            </div>
          </div>
          <span class="pill ${l4Cls}">${alertCnt > 0 ? _esc(`${alertCnt} ${_L('条预警', 'Alerts')}`) : _esc(_L('0 条红警', '0 Alerts'))}</span>
        </div>
        <div class="rc-stat-pair">
          <div class="rc-stat-item">
            <span class="rc-stat-lbl">${_esc(_L('生存容错评分', 'Survival Score'))}</span>
            <strong class="rc-stat-val">${_esc(l4.survival_score ?? 85)}<small>/100</small></strong>
          </div>
          <div class="rc-stat-item">
            <span class="rc-stat-lbl">${_esc(_L('有效分散度 N_eff', 'Effective N'))}</span>
            <strong class="rc-stat-val">${l4.effective_n != null ? Number(l4.effective_n).toFixed(2) : '--'}</strong>
          </div>
        </div>
        ${_renderListRows(l4Rows)}
        <div class="rc-layer-foot">${_esc(l4.survival_headline ? _locBackend(l4.survival_headline) : _L('持续扫描集中度、相关性与单票回撤风险。', 'Continuously tracking concentration, correlation & tail risk.'))}</div>
      </article>`;

    // L5 AI 新闻风险红绿灯
    const counts = l5.counts || { green: 0, yellow: 0, red: 0 };
    const cG = Number(counts.green || 0);
    const cY = Number(counts.yellow || 0);
    const cR = Number(counts.red || 0);
    const cTot = Math.max(1, cG + cY + cR);
    const llmOff = !l5.enabled;
    const ollamaOffline = l5.enabled && l5.provider === 'ollama' && l5.reachable === false;
    const l5Badge = llmOff
      ? `<span class="pill pill-mute">${_esc(_L('已关闭 · 纯规则', 'Off · Rules Only'))}</span>`
      : (ollamaOffline
        ? `<span class="pill pill-warn">${_esc(`${l5.provider} · ${_L('未启动', 'Offline')}`)}</span>`
        : (l5.configured
          ? `<span class="pill pill-gain">${_esc(`${l5.provider} · ${_L('已就绪', 'Ready')}`)}</span>`
          : `<span class="pill pill-loss">${_esc(`${l5.provider} · ${_L('未配置', 'Missing Key')}`)}</span>`));
    const l5Rows = [
      { k: _L('推理模型', 'Model'), v: String(l5.model || '--') },
      { k: _L('本月 LLM大模型预算消耗', 'LLM Budget Used'), v: `$${Number(l5.spent_usd || 0).toFixed(3)} / $${Number(l5.cap_usd || 10).toFixed(0)}` },
    ];
    const l5Html = `
      <article class="card rc-layer-card">
        <div class="rc-layer-head">
          <div class="rc-layer-id">
            <span class="rc-layer-icon tone-turbo">${_layerIconSvg('l5')}</span>
            <div class="rc-layer-titles">
              <span class="rc-layer-eyebrow">LAYER 05</span>
              <h3>${_esc(_L('LLM大模型新闻风险红绿灯', 'LLM News Risk Traffic-Light'))}</h3>
            </div>
          </div>
          ${l5Badge}
        </div>
        <div class="rc-traffic-block">
          <div class="rc-traffic-nums">
            <div class="rc-traffic-col tone-gain"><span>${_esc(_L('绿灯放行', 'Green'))}</span><strong>${cG}</strong></div>
            <div class="rc-traffic-col tone-warn"><span>${_esc(_L('黄灯减半', 'Yellow'))}</span><strong>${cY}</strong></div>
            <div class="rc-traffic-col tone-loss"><span>${_esc(_L('红灯禁买', 'Red'))}</span><strong>${cR}</strong></div>
          </div>
          <div class="rc-traffic-bar" aria-hidden="true">
            ${cG > 0 ? `<span class="seg-gain" style="width:${(cG / cTot * 100).toFixed(1)}%"></span>` : ''}
            ${cY > 0 ? `<span class="seg-warn" style="width:${(cY / cTot * 100).toFixed(1)}%"></span>` : ''}
            ${cR > 0 ? `<span class="seg-loss" style="width:${(cR / cTot * 100).toFixed(1)}%"></span>` : ''}
          </div>
        </div>
        ${_renderListRows(l5Rows)}
        <div class="rc-layer-foot">${_esc(_L('LLM大模型红灯仅拦截新开仓，永不阻断保护性卖出止损。', 'LLM red lights only block new entries and never block protective exits.'))}</div>
      </article>`;

    // L6 金库与不可变实盘红线
    const vaultBadge = l6.emergency_locked
      ? `<span class="pill pill-loss">${_esc(_L('紧急锁定', 'LOCKED'))}</span>`
      : (!l6.vault_enrolled
        ? `<span class="pill pill-mute">${_esc(_L('金库未设', 'Vault Unset'))}</span>`
        : (l6.vault_sealed
          ? `<span class="pill pill-warn">${_esc(_L('已封印保护', 'Sealed'))}</span>`
          : `<span class="pill pill-gain">${_esc(_L('已解封就绪', 'Unsealed'))}</span>`));
    const pDays = Number(l6.paper_days || 0);
    const pMinDays = Number(imm.min_paper_days || 90);
    const l6Rows = [
      { k: _L('模拟验收进度', 'Paper Soak'), v: `${pDays} / ${pMinDays} ${_L('天', 'd')}` },
      { k: _L('双因子 TOTP', '2FA TOTP'), v: l6.totp_enrolled ? _L('已启用', 'Enabled') : _L('未绑定', 'Not Set'), cls: l6.totp_enrolled ? 'is-gain' : '' },
    ];
    const l6Html = `
      <article class="card rc-layer-card">
        <div class="rc-layer-head">
          <div class="rc-layer-id">
            <span class="rc-layer-icon tone-gain">${_layerIconSvg('l6')}</span>
            <div class="rc-layer-titles">
              <span class="rc-layer-eyebrow">LAYER 06</span>
              <h3>${_esc(_L('金库与不可变实盘红线', 'Vault & Immutable Live Locks'))}</h3>
            </div>
          </div>
          ${vaultBadge}
        </div>
        <div class="rc-stat-pair">
          <div class="rc-stat-item">
            <span class="rc-stat-lbl">${_esc(_L('实盘试水硬上限', 'Live Pilot Cap'))}</span>
            <strong class="rc-stat-val">≤ $${Number(imm.max_live_capital_usd || 100).toFixed(0)}</strong>
          </div>
          <div class="rc-stat-item">
            <span class="rc-stat-lbl">${_esc(_L('实盘融资红线', 'Live Margin'))}</span>
            <strong class="rc-stat-val">${Number(imm.zero_margin_ratio || 1).toFixed(1)}× <small>${_esc(_L('零融资', 'Zero'))}</small></strong>
          </div>
        </div>
        ${_renderListRows(l6Rows)}
        <div class="rc-immutable-tag">${_esc(_L('不可变硬锁', 'IMMUTABLE'))} · ${_esc(_L('底层代码硬锁，前端与 LLM大模型均无法绕过', 'Hard-coded invariant, non-bypassable by UI or LLM'))}</div>
      </article>`;

    return `<section class="rc-layers-grid">${l1Html}${l2Html}${l3Html}${l4Html}${l5Html}${l6Html}</section>`;
  }

  function _renderExposuresAndEvents(d) {
    const allExposures = Array.isArray(d.exposures) ? d.exposures : [];
    const maxLimit = Number(((d.layers || {}).l1_gate || {}).max_single_position_pct || 50);

    const filteredExp = allExposures.filter((row) => {
      if (_RC.lightFilter === 'held') return Number(row.weight_pct || 0) > 0;
      if (_RC.lightFilter === 'red' || _RC.lightFilter === 'yellow' || _RC.lightFilter === 'green') {
        return String(row.light || '').toLowerCase() === _RC.lightFilter;
      }
      return true;
    });

    const lightChip = (key, label) =>
      `<button type="button" class="rc-chip${_RC.lightFilter === key ? ' active' : ''}" data-rc-lfilt="${key}">${_esc(label)}</button>`;

    let expBodyHtml = '';
    if (filteredExp.length) {
      const expRows = filteredExp.map((r) => {
        const wt = Number(r.weight_pct || 0);
        const barW = Math.min(100, wt);
        const overCap = maxLimit > 0 && wt > maxLimit;
        const lt = String(r.light || 'none').toLowerCase();
        const ltCls = lt === 'red' ? 'pill-loss' : (lt === 'yellow' ? 'pill-warn' : (lt === 'green' ? 'pill-gain' : 'pill-mute'));
        const ltTxt = lt === 'red' ? _L('红灯', 'RED') : (lt === 'yellow' ? _L('黄灯', 'YLW') : (lt === 'green' ? _L('绿灯', 'GRN') : '--'));
        const srcTxt = r.source === 'live_readonly'
          ? _L('实盘只读', 'Live RO')
          : (r.source === 'paper+live' ? _L('模拟+实盘', 'Paper+Live') : (r.source === 'paper' ? _L('模拟盘', 'Paper') : _L('观察池', 'Watch')));
        return `
          <tr class="${overCap ? 'rc-row-warn' : ''}">
            <td><b>${_esc(r.symbol)}</b> <span class="rc-src-tag">${_esc(srcTxt)}</span></td>
            <td>
              <div class="rc-wt-cell">
                <span class="rc-wt-num ${overCap ? 'tone-loss' : ''}">${wt > 0 ? wt.toFixed(1) + '%' : '--'}</span>
                <span class="rc-wt-bar"><span class="rc-wt-fill ${overCap ? 'tone-loss' : 'tone-info'}" style="width:${barW.toFixed(1)}%"></span></span>
              </div>
            </td>
            <td><span class="pill ${ltCls}">${_esc(ltTxt)}</span></td>
            <td class="rc-reason-cell" title="${_esc(_locBackend(r.light_reason || ''))}">${_esc(_locBackend(r.light_reason || '—'))}</td>
          </tr>`;
      }).join('');
      expBodyHtml = `
        <div class="rc-table-wrap">
          <table class="rc-table">
            <thead>
              <tr>
                <th>${_esc(_L('标的 / 来源', 'Symbol / Src'))}</th>
                <th>${_esc(_L('仓位占比', 'Weight'))}</th>
                <th>${_esc(_L('LLM大模型灯', 'LLM Light'))}</th>
                <th>${_esc(_L('风控说明', 'Risk Note'))}</th>
              </tr>
            </thead>
            <tbody>${expRows}</tbody>
          </table>
        </div>`;
    } else {
      const hasReset = _RC.lightFilter !== 'all';
      expBodyHtml = `
        <div class="rc-safe-empty">
          <div class="rc-safe-shield" aria-hidden="true">
            <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
              <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>
              <path d="m9 12 2 2 4-4"/>
            </svg>
          </div>
          <div class="rc-safe-title">${_esc(hasReset
            ? _L('当前筛选条件下暂无匹配标的', 'No symbols match the selected filter')
            : _L('零越界持仓 · 敞口处于完全安全区间', 'Zero Concentration Breaches · Portfolio Clear'))}</div>
          <p class="rc-safe-desc">${_esc(_L('当前筛选条件下暂无持仓敞口或 LLM大模型风险灯记录。', 'No exposures or LLM risk lights match the current filter.'))}</p>
          <div class="rc-safe-pills">
            <span class="pill pill-gain">${_esc(_L('0 越界持仓', '0 Breaches'))}</span>
            <span class="pill pill-info">${_esc(_L('单票上限', 'Single-name cap'))} ≤ ${maxLimit.toFixed(0)}%</span>
            <span class="pill pill-mute">${_esc(_L('Fail-Closed 护航', 'Fail-Closed ON'))}</span>
          </div>
          ${hasReset ? `<button type="button" class="btn btn-ghost rc-empty-reset" data-rc-lfilt="all">${_esc(_L('查看全部标的', 'Show All Symbols'))}</button>` : ''}
        </div>`;
    }

    // 右栏：风控拦截与审计事件流（Android Grouped Activity Stream：连续重复告警自动折叠合并）
    const allEvs = Array.isArray(d.risk_events) ? d.risk_events : [];
    const filteredEvs = allEvs.filter((ev) => _RC.eventFilter === 'all' || ev.category === _RC.eventFilter);
    const groupedEvs = _groupRiskEvents(filteredEvs);

    const evChip = (key, label) =>
      `<button type="button" class="rc-chip${_RC.eventFilter === key ? ' active' : ''}" data-rc-efilt="${key}">${_esc(label)}</button>`;

    const catMap = {
      kill: { cls: 'pill-loss', tone: 'loss', cn: '急停', en: 'KILL' },
      stop: { cls: 'pill-loss', tone: 'loss', cn: '止损/熔断', en: 'STOP' },
      reject: { cls: 'pill-warn', tone: 'warn', cn: '闸门拦截', en: 'BLOCKED' },
      security: { cls: 'pill-info', tone: 'info', cn: '安全审计', en: 'SECURITY' },
      alert: { cls: 'pill-warn', tone: 'warn', cn: '风险告警', en: 'ALERT' },
    };

    const evList = groupedEvs.length
      ? groupedEvs.map((ev) => {
          const meta = catMap[ev.category] || catMap.alert;
          const timeLabel = ev.count > 1 && ev.oldestTime && ev.oldestTime !== ev.latestTime
            ? `${_fmtShortClock(ev.oldestTime)} – ${_fmtTime(ev.latestTime)}`
            : _fmtTime(ev.latestTime);
          return `
            <div class="rc-ev-item tone-${meta.tone}">
              <span class="rc-ev-badge-icon tone-${meta.tone}">${_evIconSvg(ev.category)}</span>
              <div class="rc-ev-body">
                <div class="rc-ev-head">
                  <span class="pill ${meta.cls}">${_esc(_L(meta.cn, meta.en))}</span>
                  ${ev.symbol ? `<b class="rc-ev-sym">${_esc(ev.symbol)}</b>` : ''}
                  ${ev.count > 1 ? `<span class="rc-ev-repeat">×${ev.count}</span>` : ''}
                  <span class="rc-ev-time">${_esc(timeLabel)}</span>
                </div>
                <div class="rc-ev-msg">${_esc(ev.message)}</div>
              </div>
            </div>`;
        }).join('')
      : `<div class="rc-ev-clear-bar">
           <span class="rc-ev-badge-icon tone-gain" aria-hidden="true">
             <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
               <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>
               <path d="m9 12 2 2 4-4"/>
             </svg>
           </span>
           <div class="rc-ev-clear-copy">
             <strong>${_esc(_L('风控事件流平静无异常', 'Audit Stream Clear'))}</strong>
             <span>${_esc(_L('近期无匹配的风控拦截或告警事件，所有硬闸门正常守卫中。', 'No matching risk blocks or alerts recorded recently; all hard gates active.'))}</span>
           </div>
         </div>`;

    return `
      <section class="rc-stack">
        <div class="card rc-panel rc-events-panel">
          <div class="rc-panel-head">
            <div class="rc-panel-head-copy">
              <h3>${_esc(_L('风控拦截与审计事件流', 'Risk Intercept & Audit Stream'))}</h3>
              <p class="rc-panel-sub">${_esc(_L('直接聚合本地运行日志中的拒单、止损、熔断与金库操作 · 高度随事件数自适应', 'Aggregated live blocks, stops, halts & vault events · Auto-sized with zero empty space'))}</p>
            </div>
            <div class="rc-chips">
              ${evChip('all', _L('全部', 'All'))}
              ${evChip('reject', _L('拒单拦截', 'Blocks'))}
              ${evChip('stop', _L('止损熔断', 'Stops'))}
              ${evChip('kill', _L('急停', 'KILL'))}
              ${evChip('security', _L('安全', 'Security'))}
            </div>
          </div>
          <div class="rc-ev-list">${evList}</div>
        </div>

        <div class="card rc-panel rc-exposure-panel">
          <div class="rc-panel-head">
            <div class="rc-panel-head-copy">
              <h3>${_esc(_L('单票敞口集中度 & LLM大模型红绿灯矩阵', 'Exposure Concentration & LLM Traffic-Light Matrix'))}</h3>
              <p class="rc-panel-sub">${_esc(_L('单票上限', 'Single-name cap'))} ${maxLimit.toFixed(0)}% · ${_esc(_L('超限标的高亮预警', 'Breaches highlighted'))}</p>
            </div>
            <div class="rc-chips">
              ${lightChip('all', _L('全部', 'All'))}
              ${lightChip('held', _L('仅持仓', 'Held'))}
              ${lightChip('red', _L('红灯', 'Red'))}
              ${lightChip('yellow', _L('黄灯', 'Yellow'))}
              ${lightChip('green', _L('绿灯', 'Green'))}
            </div>
          </div>
          ${expBodyHtml}
        </div>
      </section>`;
  }

  function _renderQuickTune(d) {
    const qc = d.quick_config || {};
    const fb = _RC.saveFeedback;
    const fbHtml = fb
      ? `<span class="rc-fb ${fb.ok ? 'ok' : 'err'}">${_esc(fb.msg)}</span>`
      : '';
    return `
      <section class="card rc-tune-card${_RC.quickOpen ? ' open' : ''}">
        <div class="rc-tune-head" data-rc-act="toggle-tune" role="button" tabindex="0" aria-expanded="${_RC.quickOpen ? 'true' : 'false'}">
          <div>
            <h3>${_esc(_L('模拟盘风控闸门快捷调校', 'Paper Risk Gate Quick-Tune'))}</h3>
            <p class="rc-panel-sub">${_esc(_L('直接复用审计后的 /api/settings 持久化；底层实盘 $100 试水与零融资硬锁永不可改', 'Persists via audited /api/settings; underlying live $100 pilot & zero-margin locks remain immutable'))}</p>
          </div>
          <button type="button" class="btn btn-ghost" data-rc-act="toggle-tune">${_esc(_RC.quickOpen ? _L('收起调校栏', 'Collapse') : _L('展开调校栏', 'Expand'))}</button>
        </div>
        ${_RC.quickOpen ? `
          <form class="rc-tune-form" id="rcQuickTuneForm">
            <label class="rc-field">
              <span>${_esc(_L('最大持仓槽位', 'Max Position Slots'))}</span>
              <input type="number" name="max_positions" min="1" max="200" step="1" value="${_esc(qc.max_positions ?? 3)}">
            </label>
            <label class="rc-field">
              <span>${_esc(_L('单票仓位上限 (小数)', 'Max Single Pos (0-1)'))}</span>
              <input type="number" name="max_position_pct" min="0.01" max="1.00" step="0.01" value="${_esc(qc.max_position_pct ?? 0.58)}">
            </label>
            <label class="rc-field">
              <span>${_esc(_L('盘中硬止损线 (小数)', 'Hard Stop-Loss (0-1)'))}</span>
              <input type="number" name="intraday_stop_loss_pct" min="0.02" max="0.20" step="0.005" value="${_esc(qc.intraday_stop_loss_pct ?? 0.085)}">
            </label>
            <label class="rc-field">
              <span>${_esc(_L('单日回撤停机线 (小数)', 'Daily Loss Limit (0-1)'))}</span>
              <input type="number" name="daily_loss_limit_pct" min="0.02" max="0.20" step="0.005" value="${_esc(qc.daily_loss_limit_pct ?? 0.08)}">
            </label>
            <label class="rc-field">
              <span>${_esc(_L('最大买卖点差 (bps)', 'Max Spread (bps)'))}</span>
              <input type="number" name="max_spread_bps" min="5" max="150" step="5" value="${_esc(qc.max_spread_bps ?? 45)}">
            </label>
            <label class="rc-field">
              <span>${_esc(_L('报价最大延迟 (秒)', 'Max Quote Age (s)'))}</span>
              <input type="number" name="max_quote_age_s" min="5" max="120" step="5" value="${_esc(qc.max_quote_age_s ?? 45)}">
            </label>
            <div class="rc-tune-footer">
              ${fbHtml}
              <button type="submit" class="btn btn-primary" ${_RC.saving ? 'disabled' : ''}>${_esc(_RC.saving ? _L('保存中…', 'Saving…') : _L('保存并应用风控阈值', 'Save & Apply Risk Limits'))}</button>
            </div>
          </form>` : ''}
      </section>`;
  }

  function _render() {
    const root = document.getElementById('riskCenterMount');
    if (!root) return;
    if (!_RC.data) {
      root.innerHTML = `<div class="card rc-loading">${_esc(_L('正在聚合六层纵深风控遥测数据…', 'Aggregating 6-layer risk defense telemetry…'))}</div>`;
      return;
    }
    root.innerHTML = `${_renderHero(_RC.data)}${_renderLayers(_RC.data)}${_renderExposuresAndEvents(_RC.data)}${_renderQuickTune(_RC.data)}`;
    _bindEvents(root);
  }

  function _bindEvents(root) {
    root.querySelectorAll('[data-rc-scope]').forEach((btn) => {
      btn.addEventListener('click', () => {
        _RC.scope = btn.getAttribute('data-rc-scope') || 'all';
        _render();
      });
    });
    root.querySelectorAll('[data-rc-lfilt]').forEach((btn) => {
      btn.addEventListener('click', () => {
        _RC.lightFilter = btn.getAttribute('data-rc-lfilt') || 'all';
        _render();
      });
    });
    root.querySelectorAll('[data-rc-efilt]').forEach((btn) => {
      btn.addEventListener('click', () => {
        _RC.eventFilter = btn.getAttribute('data-rc-efilt') || 'all';
        _render();
      });
    });
    root.querySelectorAll('[data-rc-act]').forEach((el) => {
      const act = el.getAttribute('data-rc-act');
      el.addEventListener('click', (ev) => {
        if (act === 'toggle-tune') {
          ev.stopPropagation();
          _RC.quickOpen = !_RC.quickOpen;
          _RC.saveFeedback = null;
          _render();
          return;
        }
        if (act === 'kill' && typeof openKillConfirmModal === 'function') {
          openKillConfirmModal();
        } else if (act === 'resume' && typeof toggleKill === 'function') {
          toggleKill('/api/resume');
        } else if (act === 'settings-risk' && typeof openSettingsDrawer === 'function') {
          openSettingsDrawer('risk');
        } else if (act === 'settings-vault' && typeof openSettingsDrawer === 'function') {
          openSettingsDrawer('security-vault');
        } else if (act === 'refresh') {
          refreshRiskCenter(true);
        }
      });
    });
    const form = root.querySelector('#rcQuickTuneForm');
    if (form) {
      form.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        if (_RC.saving || typeof postJsonApi !== 'function') return;
        const fd = new FormData(form);
        const roPatch = {
          max_positions: Number(fd.get('max_positions')),
          max_position_pct: Number(fd.get('max_position_pct')),
          intraday_stop_loss_pct: Number(fd.get('intraday_stop_loss_pct')),
          daily_loss_limit_pct: Number(fd.get('daily_loss_limit_pct')),
          max_spread_bps: Number(fd.get('max_spread_bps')),
          max_quote_age_s: Number(fd.get('max_quote_age_s')),
        };
        _RC.saving = true;
        _RC.saveFeedback = null;
        _render();
        try {
          await postJsonApi('/api/settings', { config: { risk_overrides: roPatch } });
          _RC.saveFeedback = { ok: true, msg: _L('风控阈值已安全保存并立即生效', 'Risk limits saved and applied') };
          if (typeof fetchData === 'function') fetchData();
          await refreshRiskCenter(true);
        } catch (err) {
          _RC.saveFeedback = { ok: false, msg: _L('保存失败：', 'Save failed: ') + String(err && err.message ? err.message : err) };
        } finally {
          _RC.saving = false;
          _render();
        }
      });
    }
  }

  async function refreshRiskCenter(force) {
    if (!_RC.active && !force) return;
    const seq = ++_RC.reqSeq;
    _RC.loading = true;
    if (!_RC.data) _render();
    try {
      const venue = (typeof _activeVenueId !== 'undefined' && _activeVenueId) ? `?venue=${encodeURIComponent(_activeVenueId)}` : '';
      const res = await fetch('/api/risk/overview' + venue, { cache: 'no-store' });
      const data = await res.json();
      if (seq !== _RC.reqSeq) return;
      if (res.ok && data && !data.error) {
        _RC.data = data;
      }
    } catch (_err) {
      /* non-fatal poll */
    } finally {
      if (seq === _RC.reqSeq) {
        _RC.loading = false;
        _render();
      }
    }
  }

  window.initRiskCenter = function initRiskCenter(opts) {
    _RC.active = true;
    if (opts && opts.scope && ['all', 'tradfi', 'crypto'].includes(opts.scope)) {
      _RC.scope = opts.scope;
    }
    _render();
    refreshRiskCenter(true);
  };

  window.pauseRiskCenter = function pauseRiskCenter() {
    _RC.active = false;
  };

  window.refreshRiskCenter = refreshRiskCenter;
  window.rerenderRiskCenter = function rerenderRiskCenter() {
    if (_RC.active) _render();
  };
})();
