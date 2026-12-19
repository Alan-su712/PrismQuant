/* PrismQuant Dashboard — Settings Studio, Pure-Math CTA Hub, PrismVault Security, Prediction & Boot */
function switchSettingsTab(tab) {
  pqSelectCloseAll();
  const effTab = tab === 'updates' ? 'about' : tab;
  document.querySelectorAll('#drawerTabs .snav-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === effTab));
  ['overview', 'general', 'venue', 'llm', 'strategy', 'risk', 'crypto-ops', 'prediction', 'alerts', 'engine', 'agent-hub', 'developer', 'security-vault', 'manuals', 'about'].forEach(tId => {
    const p = document.getElementById('pane-' + tId);
    if (p) p.classList.toggle('active', tId === effTab);
  });
  if (effTab === 'overview') {
    renderSettingsOverviewHub(_settingsSnap);
  } else if (effTab === 'security-vault') {
    renderSecurityVaultPane(_lastSecurityStatus || (_lastData && _lastData.system) || {});
    loadSecurityVaultStatus();
  } else if (effTab === 'manuals') {
    loadProjectManuals();
  } else if (effTab === 'agent-hub') {
    loadAgentHubOverview(false);
  } else if (effTab === 'about') {
    refreshGithubUpdateStatus();
  } else if (effTab === 'strategy') {
    if (typeof loadResearchAutoEvolveSettingsUI === 'function') loadResearchAutoEvolveSettingsUI();
    if (typeof loadCustomStrategiesUI === 'function') loadCustomStrategiesUI();
  }
}

function renderSettingsOverviewHub(snap) {
  const box = document.getElementById('settingsOverviewHub');
  if (!box) return;
  const s = snap || _settingsSnap || {};
  const cfg = s.config || {};
  const sys = (_lastData && _lastData.system) || {};
  const sec = _lastSecurityStatus || sys || {};

  const vaultEnrolled = Boolean(sec.vault_enrolled);
  const vaultSealed = Boolean(sec.vault_sealed);
  const adminLock = Boolean((s.admin_auth && s.admin_auth.enabled) || sys.admin_auth_enabled);
  const secTone = vaultEnrolled ? (vaultSealed ? 'warn' : 'gain') : 'mute';
  const secBadge = vaultEnrolled
    ? (vaultSealed ? loc('金库封印保护', 'Vault Sealed') : loc('金库已解封', 'Vault Unsealed'))
    : loc('金库待设', 'Vault Unset');

  const venueName = String(cfg.venue || sys.venue || 'schwab').toUpperCase();
  const llmOn = cfg.llm_enabled !== false;
  const llmProv = String(cfg.llm_provider || 'ollama');
  const llmCap = Number(cfg.llm_cost_cap_usd ?? 15);
  const whOn = Boolean(cfg.webhook_enabled);

  const usStrat = String(cfg.strategy_mode || 'pure_math_cta');
  const ro = cfg.risk_overrides || {};
  const usSlots = Number(ro.max_positions ?? 3);
  const cyLev = Number(cfg.futures_leverage ?? 3);
  const cyProf = cfg.crypto_risk_profile === 'micro_challenge' ? loc('积极进取', 'Aggressive') : loc('标准稳健', 'Standard');
  const predEdge = Number(cfg.prediction_min_edge_pct ?? 6);
  const predAuto = Boolean(cfg.prediction_auto_enabled);

  const paramCount = s.param_specs ? Object.keys(s.param_specs).length : 69;
  const verStr = String(s.version || 'v0.35.0');

  const cards = [
    {
      step: '01',
      title: loc('安全与访问防线', 'Security & Access'),
      badge: secBadge,
      tone: secTone,
      rows: [
        { k: loc('管理员登录锁', 'Admin Login Lock'), v: adminLock ? loc('已开启 scrypt 保护', 'Enabled (scrypt)') : loc('本机免登直入', 'Localhost Direct') },
        { k: loc('界面风格 / 视图', 'UI Style / Mode'), v: `${(typeof _curUiStyle !== 'undefined' && _curUiStyle === 'classic') ? loc('经典极光', 'Classic') : 'Android 16 M3'} · ${cfg.ui_mode === 'beginner' ? loc('新手', 'Beginner') : loc('专业', 'Pro')}` },
      ],
      links: [
        { tab: 'security-vault', label: loc('安全金库与 MFA', 'Vault & MFA'), primary: true },
        { tab: 'general', label: loc('通用与外观', 'General & UI') },
      ],
    },
    {
      step: '02',
      title: loc('外部渠道与 LLM大模型通道', 'Venues & LLM Gateways'),
      badge: llmOn ? `${llmProv} · $${llmCap}` : loc('纯数学 $0', 'Pure Math $0'),
      tone: llmOn ? 'gain' : 'info',
      rows: [
        { k: loc('当前交易渠道', 'Active Venue'), v: `${venueName} (${cfg.active_domain === 'crypto' ? loc('加密综合域', 'Crypto') : loc('美股传统金融', 'US Equities')})` },
        { k: loc('LLM大模型与告警', 'LLM & Alerts'), v: `${llmOn ? llmProv : loc('已关闭', 'Off')} · Webhook ${whOn ? loc('已开启', 'ON') : loc('未开启', 'OFF')}` },
      ],
      links: [
        { tab: 'venue', label: loc('交易渠道与凭据', 'Venues & Keys'), primary: true },
        { tab: 'llm', label: loc('LLM大模型网关', 'LLM Gateway') },
        { tab: 'alerts', label: loc('通知告警', 'Webhooks') },
      ],
    },
    {
      step: '03',
      title: loc('三大市场策略与风控矩阵', '3-Market Strategy & Risk'),
      badge: loc('美股 · 加密 · 预测', 'US · Crypto · Pred'),
      tone: 'info',
      rows: [
        { k: loc('美股 / 加密核心', 'US / Crypto Core'), v: `${usStrat} (${usSlots}${loc('槽', ' slots')}) · Alpha-X ${cyLev}× (${cyProf})` },
        { k: loc('预测市场 (Route A)', 'Prediction (Route A)'), v: `Edge >= ${predEdge}% · ${predAuto ? loc('7×24 巡航已开', '24/7 Cruise ON') : loc('手动/待命', 'Standby')}` },
      ],
      links: [
        { tab: 'strategy', label: loc('美股策略', 'US Strategy') },
        { tab: 'risk', label: loc('美股风控', 'US Risk') },
        { tab: 'crypto-ops', label: loc('加密合约', 'Crypto Alpha-X') },
        { tab: 'prediction', label: loc('预测市场', 'Prediction'), primary: true },
      ],
    },
    {
      step: '04',
      title: loc('Agent 共驾、算力与运维', 'Agents, Compute & Ops'),
      badge: verStr,
      tone: 'gain',
      rows: [
        { k: loc('本地 MCP 生态', 'Local MCP Hub'), v: loc('支持 13 大本地 Agent（含 OpenClaw / Hermes / ZCode）与热插拔插件', '13 local Agents (incl. OpenClaw / Hermes / ZCode) & hot plugins') },
        { k: loc('高级参数与算力', 'Params & Compute'), v: loc(`全参数工作台 ${paramCount} 项 · 受限 CPU/GPU 实时压测`, `${paramCount} tunable params · Throttled CPU/GPU bench`) },
      ],
      links: [
        { tab: 'agent-hub', label: loc('Agent 与硬件压测', 'Agents & Bench'), primary: true },
        { tab: 'developer', label: loc('全参数工作台', 'All Params') },
        { tab: 'about', label: loc('关于与更新', 'About') },
      ],
    },
  ];

  pqSetHtml(box, cards.map(c => `
    <article class="set-hub-card">
      <div class="set-hub-card-top">
        <div class="set-hub-title-wrap">
          <span class="set-hub-step">${c.step}</span>
          <h3>${escapeHtml(c.title)}</h3>
        </div>
        <span class="pill pill-${c.tone}">${escapeHtml(c.badge)}</span>
      </div>
      <div class="set-hub-rows">
        ${c.rows.map(r => `<div class="set-hub-row"><span>${escapeHtml(r.k)}</span><b>${escapeHtml(r.v)}</b></div>`).join('')}
      </div>
      <div class="set-hub-links">
        ${c.links.map(l => `<button type="button" class="btn btn-sm ${l.primary ? 'btn-primary' : ''}" onclick="switchSettingsTab('${l.tab}')">${escapeHtml(l.label)}</button>`).join('')}
      </div>
    </article>
  `).join(''));
}

function toggleAboutUpdateConfig() {
  const panel = document.getElementById('aboutUpdateConfigPanel');
  const btn = document.getElementById('btnAboutUpdCfgToggle');
  if (!panel) return;
  const open = panel.style.display === 'none';
  panel.style.display = open ? 'flex' : 'none';
  if (btn) {
    btn.textContent = open
      ? loc('收起通道与高级配置 ▴', 'Hide Channel & Config ▴')
      : loc('通道与高级配置 ▾', 'Channel & Config ▾');
  }
}

function copyAboutRepoUrl() {
  const url = 'https://github.com/Alan-su712/PrismQuant';
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(url).then(() => {
      setFeedback('aboutCopyFeedback', true, loc('已复制官方仓库地址：', 'Copied repository URL: ') + url);
    }).catch(() => {
      setFeedback('aboutCopyFeedback', true, url);
    });
  } else {
    setFeedback('aboutCopyFeedback', true, url);
  }
}

async function openSettingsDrawer(tab = 'overview') {
  switchSettingsTab(tab);
  if (tab === 'security-vault') {
    renderSecurityVaultPane(_lastSecurityStatus || (_lastData && _lastData.system) || {});
  }
  document.getElementById('settingsBackdrop').classList.add('open');
  document.getElementById('settingsDrawer').classList.add('open');
  await loadSettingsIntoDrawer();
  if (tab === 'security-vault') {
    await loadSecurityVaultStatus();
  }
}

function closeSettingsDrawer() {
  pqSelectCloseAll();
  document.getElementById('settingsBackdrop').classList.remove('open');
  document.getElementById('settingsDrawer').classList.remove('open');
}

document.addEventListener('keydown', (ev) => {
  const drawerOpen = document.getElementById('settingsDrawer')?.classList.contains('open');
  if (drawerOpen && ((ev.ctrlKey || ev.metaKey) && String(ev.key || '').toLowerCase() === 'k')) {
    ev.preventDefault();
    const inp = document.getElementById('settingsSearchInput');
    if (inp) { inp.focus(); inp.select(); }
    return;
  }
  if (ev.key === 'Escape') {
    const drop = document.getElementById('settingsSearchDrop');
    if (drawerOpen && drop && drop.style.display !== 'none') {
      closeSettingsSearchDrop();
      return;
    }
    if (typeof closeNotifPopover === 'function' && document.getElementById('notifPopover')?.classList.contains('open')) closeNotifPopover();
    else if (document.getElementById('customStratViewerModalBackdrop')?.classList.contains('open')) closeCustomStrategyViewerModal();
    else if (document.getElementById('customStratAuditModalBackdrop')?.classList.contains('open')) closeCustomStrategyAuditModal();
    else if (document.getElementById('autopilotModalBackdrop')?.classList.contains('open')) closeAutopilotModal();
    else if (document.querySelector('.pq-select.open')) pqSelectCloseAll();
    else if (document.getElementById('liveManualBackdrop')?.classList.contains('open')) closeLiveManualModal();
    else if (document.getElementById('levRiskConfirmBackdrop')?.classList.contains('open')) closeLeverageRiskModal();
    else if (document.getElementById('killConfirmModalBackdrop')?.classList.contains('open')) closeKillConfirmModal();
    else if (document.getElementById('killResumeModalBackdrop')?.classList.contains('open')) closeKillResumeModal();
    else if (document.getElementById('liveArmBackdrop')?.classList.contains('open')) closeLiveArmModal();
    else closeSettingsDrawer();
  }
});

async function loadSettingsIntoDrawer() {
  try {
    const res = await fetch('/api/settings', { cache: 'no-store' });
    const snap = await readJsonSafe(res);
    if (!res.ok) throw new Error(snap.error || ('HTTP ' + res.status));
    populateSettingsDrawer(snap, { fromDrawerLoad: true });
  } catch (err) {
    setFeedback('generalFeedback', false, loc('读取配置失败：', 'Failed to load settings: ') + err);
  }
}

function safeHttpsLink(url, label) {
  const u = String(url || '').trim();
  if (u.startsWith('https://') || u.startsWith('http://')) {
    return `<a class="guide-link" href="${escapeHtml(u)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label || u)} ↗</a>`;
  }
  return `<span>${escapeHtml(label || '')}</span>`;
}

function populateSettingsDrawer(snap, opts = {}) {
  const prevVenue = _selectedVenue;
  _settingsSnap = snap;
  const cfg = snap.config || {};
  let savedUiMode = null;
  let savedLang = null;
  try { savedUiMode = localStorage.getItem('pq-ui-mode'); } catch (_) {}
  try { savedLang = localStorage.getItem('pq-lang'); } catch (_) {}

  if ((cfg.ui_mode === 'beginner' || cfg.ui_mode === 'dev') && (opts.forceFromCfg === true || !savedUiMode)) {
    setUiMode(cfg.ui_mode, false);
  }
  const shouldAdoptCfgLang = opts.forceLangFromCfg === true
    || (opts.syncLangFromCfg !== false && !savedLang);
  if (shouldAdoptCfgLang && cfg.language && cfg.language !== _curLang) {
    setLanguage(cfg.language, false);
  } else if (opts.fromDrawerLoad === true && savedLang && cfg.language && cfg.language !== _curLang) {
    // 保留浏览器中当前激活的语言偏好，并静默修复服务端 user_config.json 中的语言字段保持一致
    cfg.language = _curLang;
    postJsonApi('/api/settings', { config: { language: _curLang } }).catch(() => {});
  }
  document.documentElement.setAttribute('data-compact', cfg.compact_tables ? '1' : '0');
  if (cfg.dashboard_poll_seconds && Number(cfg.dashboard_poll_seconds) !== _pollSec) {
    resetPollTimer(cfg.dashboard_poll_seconds);
  }

  // 通用与外观自定义下拉框（完整 8 语种实时切换）
  pqSelectInit('pqLang', [
    { value: 'zh-CN', label: '简体中文', sub: 'Simplified Chinese' },
    { value: 'zh-TW', label: '繁體中文', sub: 'Traditional Chinese' },
    { value: 'en', label: 'English', sub: 'International' },
    { value: 'ja', label: '日本語', sub: 'Japanese' },
    { value: 'ko', label: '한국어', sub: 'Korean' },
    { value: 'de', label: 'Deutsch', sub: 'German' },
    { value: 'fr', label: 'Français', sub: 'French' },
    { value: 'es', label: 'Español', sub: 'Spanish' },
  ], _curLang || cfg.language || 'zh-CN', (v) => { setLanguage(v, true); });

  pqSelectInit('pqTheme', [
    { value: 'light', label: loc('浅色 (Light)', 'Light') },
    { value: 'dark', label: loc('深色 (Dark)', 'Dark') },
    { value: 'system', label: loc('跟随系统 (System)', 'Follow System') },
  ], cfg.theme_pref || document.documentElement.getAttribute('data-theme') || 'light', (v) => { applyThemePref(v, true); });

  let savedUiStyle = document.documentElement.getAttribute('data-ui-style') || 'material';
  try {
    const rawStyle = localStorage.getItem('pq-ui-style');
    if (rawStyle === 'classic' || rawStyle === 'material') savedUiStyle = rawStyle;
  } catch (_) {}
  pqSelectInit('pqUiStyle', [
    { value: 'material', label: loc('Android 类原生 (Material You)', 'Android Native (Material You)'), sub: loc('柔底分层 · 全胶囊控件', 'M3 Expressive · Tonal') },
    { value: 'classic', label: loc('经典极光玻璃 (Classic Glass)', 'Classic Aurora Glass'), sub: loc('上一版本 · 玻璃描边风', 'Previous · Glass Border') },
  ], savedUiStyle, (v) => { applyUiStyle(v, true); });

  const savedChartEngine = cfg.chart_engine || (window.pqChartEngine ? window.pqChartEngine.getPref() : 'lightweight') || 'lightweight';
  if (window.pqChartEngine) window.pqChartEngine.setPref(savedChartEngine, false);
  pqSelectInit('pqChartEngine', [
    { value: 'lightweight', label: loc('TradingView Lightweight v5（默认）', 'TradingView Lightweight v5 (Default)'), sub: loc('Apache-2.0 离线内置 · 60fps 多 Pane', 'Apache-2.0 Bundled · 60fps Multi-Pane') },
    { value: 'tv_advanced_byol', label: loc('TradingView Advanced（BYOL 专业版）', 'TradingView Advanced (BYOL Pro)'), sub: loc('需自备授权库至 .runtime/tradingview_advanced/', 'Bring Your Own Library in .runtime/') },
    { value: 'canvas', label: loc('PrismQuant 经典 Canvas', 'PrismQuant Classic Canvas'), sub: loc('轻量原生 2D 绘制引擎', 'Lightweight Native 2D Canvas') },
  ], savedChartEngine, async (v) => {
    if (window.pqChartEngine) window.pqChartEngine.setPref(v, true);
    await saveGeneralSettings();
    refreshTvAdvancedByolStatus(true);
  });
  refreshTvAdvancedByolStatus(false);

  pqSelectInit('pqPoll', [
    { value: '2', label: loc('2 秒（高频盯盘）', '2s (High-Frequency)') },
    { value: '5', label: loc('5 秒（推荐默认）', '5s (Default)') },
    { value: '10', label: loc('10 秒（节能）', '10s (Balanced)') },
    { value: '30', label: loc('30 秒（低频）', '30s (Low-Power)') },
  ], String(cfg.dashboard_poll_seconds || 5), () => saveGeneralSettings());

  const tzVal = cfg.display_timezone || _curTz || 'Asia/Shanghai';
  _curTz = tzVal;
  try { localStorage.setItem('pq-tz', tzVal); } catch (_) {}
  pqSelectInit('pqTz', [
    { value: 'Asia/Shanghai', label: loc('北京时间 (UTC+8)', 'Beijing Time (UTC+8)') },
    { value: 'America/New_York', label: loc('美东时间 (NYSE ET)', 'New York Time (ET)') },
    { value: 'UTC', label: loc('世界协调时 (UTC)', 'UTC') },
  ], tzVal, () => saveGeneralSettings());

  const cbCompact = document.getElementById('cfgCompactTables');
  if (cbCompact) cbCompact.checked = Boolean(cfg.compact_tables);

  if (typeof window.populateCtaStrategyGuide === 'function') {
    try {
      window.populateCtaStrategyGuide(cfg, snap.strategy_catalog);
    } catch (e) {
      console.error('[populateCtaStrategyGuide]', e);
    }
  }
  if (typeof window.pqRefreshAdminAuthStatus === 'function') {
    window.pqRefreshAdminAuthStatus(false);
  }

  // AI 网关自定义下拉与超参
  const llmPresets = snap.llm_presets || {};
  const llmOpts = Object.values(llmPresets).map(p => {
    const st = p.key_status || {};
    const badge = !p.requires_key ? loc('免密钥', 'No Key') : (st.configured ? loc('已配密钥', 'Key Ready') : loc('未配', 'Missing'));
    const bCls = !p.requires_key ? 'pill-info' : (st.configured ? 'pill-gain' : 'pill-mute');
    const lbl = isNonZhLang() ? (LLM_LABEL_EN[p.id] || p.label) : (_curLang === 'zh-TW' ? toZhTW(p.label) : p.label);
    return { value: p.id, label: lbl, sub: p.default_model || 'Custom Endpoint', badge, badgeClass: bCls };
  });
  pqSelectInit('pqLlmProvider', llmOpts, cfg.llm_provider || 'deepseek', () => onLlmProviderChange());

  document.getElementById('cfgLlmEnabled').checked = cfg.llm_enabled !== false;
  document.getElementById('cfgLlmModel').value = cfg.llm_model || '';
  document.getElementById('cfgLlmBaseUrl').value = cfg.llm_base_url || '';
  document.getElementById('cfgLlmCapUsd').value = Number(cfg.llm_cost_cap_usd ?? 10);
  document.getElementById('cfgLlmTemp').value = Number(cfg.llm_temperature ?? 0.1);
  document.getElementById('cfgLlmMaxTokens').value = Number(cfg.llm_max_tokens ?? 1024);
  document.getElementById('cfgLlmRefreshMin').value = Number(cfg.llm_refresh_minutes ?? 30);
  document.getElementById('cfgLlmMaxAgeMin').value = Number(cfg.llm_max_age_minutes ?? 60);
  document.getElementById('cfgLlmTimeout').value = Number(cfg.llm_timeout_seconds ?? 30);
  document.getElementById('cfgLlmLookback').value = Number(cfg.llm_news_lookback_hours ?? 48);
  document.getElementById('cfgLlmJsonFallback').checked = cfg.llm_json_fallback !== false;
  document.getElementById('cfgLlmApiKey').value = '';
  refreshLlmProviderMeta(false);

  // 渠道（优先对齐本标签页已锁定的独立渠道，防止多标签页互串）
  const tabPinned = (typeof _tabPinnedVenue !== 'undefined' && _tabPinnedVenue) ? _tabPinnedVenue : '';
  _selectedVenue = opts.syncLangFromCfg === false
    ? (prevVenue || tabPinned || cfg.venue || 'schwab')
    : (tabPinned || cfg.venue || 'schwab');
  document.getElementById('cfgIbkrGatewayUrl').value = cfg.ibkr_gateway_url || 'https://127.0.0.1:5000/v1/api';
  document.getElementById('cfgIbkrVerifySsl').checked = Boolean(cfg.ibkr_verify_ssl);
  document.getElementById('cfgCryptoUniverse').value = Array.isArray(cfg.crypto_universe) ? cfg.crypto_universe.join(', ') : '';
  document.getElementById('cfgVenueBaseUrl').value = cfg.venue_base_url || '';
  renderVenueCardsAndFields();
  renderPredictionCredSettings();

  // 策略库与基准
  pqSelectInit('pqBench', [
    { value: 'QQQ', label: loc('QQQ — 纳斯达克 100 ETF', 'QQQ — Nasdaq-100 ETF') },
    { value: 'SPY', label: loc('SPY — 标普 500 ETF', 'SPY — S&P 500 ETF') },
    { value: 'BTCUSDT', label: loc('BTCUSDT — 比特币现货基准', 'BTCUSDT — Spot Bitcoin Benchmark') },
  ], cfg.benchmark_symbol || 'QQQ');
  document.getElementById('cfgUsCustomUniverse').value = Array.isArray(cfg.us_custom_universe) ? cfg.us_custom_universe.join(', ') : '';
  const dynCb = document.getElementById('cfgDynamicUniverse');
  if (dynCb) dynCb.checked = (cfg.dynamic_universe_enabled !== false);
  const unlockAllCb = document.getElementById('cfgUnlockAllStrat');
  if (unlockAllCb) unlockAllCb.checked = Boolean(cfg.live_unlock_all_strategies);
  renderDynamicUniversePreview(snap);
  renderStrategyCatalog(snap);
  if (typeof renderDevParamWorkbench === 'function') renderDevParamWorkbench(snap);
  if (typeof renderCloudExecutorSettings === 'function') renderCloudExecutorSettings(snap);
  if (typeof renderSettingsOverviewHub === 'function') renderSettingsOverviewHub(snap);

  // 加密综合平台与 Alpha-X 独立配置页回填
  if (document.getElementById('pqCryptoRiskProfile')) {
    pqSelectInit('pqCryptoRiskProfile', [
      { value: 'standard', label: loc('标准稳健档 (Standard · 1.5% 单笔风险)', 'Standard (1.5% Risk/Trade)') },
      { value: 'micro_challenge', label: loc('积极进取档 (Aggressive · 高凸性盈亏比)', 'Aggressive (High-Convexity Mode)') },
    ], cfg.crypto_risk_profile || 'standard');
    document.getElementById('cfgCryptoPaperCap').value = Number(cfg.crypto_paper_capital_usd ?? 10000);
    document.getElementById('cfgFuturesLiveCap').value = Number(cfg.futures_live_capital_cap_usd ?? 100);
    document.getElementById('cfgFuturesLev').value = Number(cfg.futures_leverage ?? 3);
    document.getElementById('cfgFuturesRiskPct').value = Number(cfg.futures_max_risk_per_trade_pct ?? 1.5);
    document.getElementById('cfgCryptoMakerOnly').checked = cfg.crypto_maker_only_entry !== false;
    const wsCb = document.getElementById('cfgCryptoWsFast');
    if (wsCb) wsCb.checked = cfg.crypto_ws_fast_mode !== false;
    document.getElementById('cfgCryptoBeR').value = Number(cfg.crypto_breakeven_r ?? 1.65);
    document.getElementById('cfgCryptoTrailAtr').value = Number(cfg.crypto_trailing_atr_mult ?? 1.8);
  }

  // 预测市场独立配置页（Polymarket Route A / Binance Prediction）全量回填
  if (document.getElementById('pane-prediction')) {
    if (document.getElementById('pqPredLiveProvider')) {
      pqSelectInit('pqPredLiveProvider', [
        { value: 'polymarket', label: loc('Polymarket CLOB（链上实盘 L2 深度）', 'Polymarket CLOB (On-Chain L2)') },
        { value: 'binance_prediction', label: loc('Binance 预测事件通道', 'Binance Prediction Events') },
      ], cfg.prediction_live_provider || 'polymarket');
    }
    if (document.getElementById('pqPredAlphaMode')) {
      pqSelectInit('pqPredAlphaMode', [
        { value: 'route_a_multi_alpha', label: loc('Route A 多支柱事件（期权曲面 + 宏观 LP）', 'Route A Multi-Alpha (Options + Macro LP)') },
        { value: 'legacy_5m_twap', label: loc('Legacy 5m/15m 短周期观测', 'Legacy 5m/15m Short-Term') },
      ], cfg.prediction_alpha_mode || 'route_a_multi_alpha');
    }
    if (document.getElementById('pqPredStrategyProfile')) {
      pqSelectInit('pqPredStrategyProfile', [
        { value: 'sniper_85', label: loc('狙击精选档 (sniper_85 · 高胜率严苛赔率过滤)', 'Sniper 85 (Strict Corridor & High Win-Rate)') },
        { value: 'balanced', label: loc('均衡分散档 (balanced · 宽口径覆盖事件)', 'Balanced (Broader Event Dispersion)') },
      ], cfg.prediction_strategy_profile || 'sniper_85');
    }
    if (document.getElementById('pqPredHorizon')) {
      pqSelectInit('pqPredHorizon', [
        { value: 'near_60d', label: loc('近 60 天活跃事件', 'Active Events (<=60d)') },
        { value: 'all', label: loc('全部事件市场', 'All Event Markets') },
        { value: 'crypto_5m15m', label: loc('加密短周期观测', 'Crypto Short-Term') },
      ], cfg.prediction_horizon || 'near_60d');
    }
    const _setVal = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
    const _setChk = (id, v) => { const el = document.getElementById(id); if (el) el.checked = Boolean(v); };
    _setVal('cfgPredPaperCap', Number(cfg.prediction_paper_capital_usd ?? 1000));
    _setVal('cfgPredMinEdge', Number(cfg.prediction_min_edge_pct ?? 6));
    _setVal('cfgPredKelly', Number(cfg.prediction_kelly_fraction ?? 0.25));
    _setVal('cfgPredMaxStake', Number(cfg.prediction_max_stake_usd ?? 50));
    _setChk('cfgPredAutoEnabled', cfg.prediction_auto_enabled === true);
    _setVal('cfgPredAutoInterval', Number(cfg.prediction_auto_interval_sec ?? 1));
    _setVal('cfgPredAutoMinEdge', Number(cfg.prediction_auto_min_edge_pct ?? 5));
    _setVal('cfgPredAutoMaxOpen', Number(cfg.prediction_auto_max_open ?? 4));
    _setVal('cfgPredDailyLossCap', Number(cfg.prediction_daily_loss_cap_pct ?? 15));
    _setVal('cfgPredEarlyTpProb', Number(cfg.prediction_early_tp_prob ?? 0.95));
    _setChk('cfgPredRequireClob', cfg.prediction_require_clob_l2 !== false);
    _setChk('cfgPredAllowMidSl', cfg.prediction_allow_mid_sl === true);
    _setVal('cfgPredRfRate', Number(cfg.prediction_risk_free_rate_pct ?? 4.5));
    _setChk('cfgPredShortShadow', cfg.prediction_short_shadow_only !== false);
  }

  const ro = cfg.risk_overrides || {};

  // 执行与风控
  document.getElementById('cfgPaperCapital').value = Number(cfg.paper_capital_usd ?? 10000);
  document.getElementById('cfgMaxPositions').value = Number(ro.max_positions ?? 3);
  document.getElementById('cfgMaxPosPct').value = Number(ro.max_position_pct ?? 0.58);
  const qPos = document.getElementById('cfgQuickMaxPositions');
  const qPct = document.getElementById('cfgQuickMaxPosPct');
  if (qPos) qPos.value = Number(ro.max_positions ?? 3);
  if (qPct) qPct.value = Math.round(Number(ro.max_position_pct ?? 0.58) * 100);
  const qt = document.getElementById('quickSlotTitle');
  const qd = document.getElementById('quickSlotDesc');
  if (qt) qt.textContent = loc('自定义并发槽位 / 单票上限 (1–200 槽 · 1%–100%)', 'Custom Position Slots / Single-Stock Cap (1–200 slots · 1%–100%)');
  if (qd) qd.textContent = loc('覆盖策略默认槽位：小资金可用 3–10 槽，大资金或宽基分散可自由设为 20 / 50 / 100 槽 × 2%。', 'Override strategy default slots: use 3–10 slots for smaller accounts, or 20 / 50 / 100 slots × 2% for institutional dispersion.');
  document.getElementById('cfgStopLossPct').value = Number(ro.intraday_stop_loss_pct ?? 0.085);
  document.getElementById('cfgDailyLossPct').value = Number(ro.daily_loss_limit_pct ?? 0.08);
  document.getElementById('cfgMaxOrdersDay').value = Number(ro.max_orders_per_day ?? 0);
  document.getElementById('cfgMaxSpreadBps').value = Number(ro.max_spread_bps ?? 45);
  document.getElementById('cfgLimitOffsetBps').value = Number(ro.limit_offset_bps ?? 5);
  document.getElementById('cfgMaxLimitDev').value = Number(ro.max_limit_deviation_pct ?? 0.50);
  document.getElementById('cfgMaxQuoteAge').value = Number(ro.max_quote_age_s ?? 45);
  document.getElementById('cfgStaleCycles').value = Number(ro.stale_order_cancel_cycles ?? 2);
  document.getElementById('cfgPaperFeeBps').value = Number(ro.paper_fee_bps ?? 0);
  document.getElementById('cfgPaperSlipBps').value = Number(ro.paper_slippage_bps ?? 0);
  document.getElementById('cfgLoopSeconds').value = Number(ro.loop_seconds ?? 60);
  pqSelectInit('pqOrderTif', [
    { value: 'day', label: loc('DAY（当日有效）', 'DAY (Day Order)') },
    { value: 'gtc', label: loc('GTC（撤前有效）', 'GTC (Good Till Canceled)') },
  ], ro.order_tif || 'day');
  pqSelectInit('pqUsSessionMode', [
    { value: '23h', label: loc('5×23 全天交易 (23h · 含夜盘)', '5×23 Full Session (23h + Overnight)'), badge: loc('推荐', '23h'), badgeClass: 'pill-gain' },
    { value: 'extended', label: loc('盘前+常规+盘后 (16h 日盘)', 'Pre + Regular + After-Hours (16h)') },
    { value: 'regular', label: loc('仅常规盘 (09:30–16:00 ET)', 'Regular Hours Only (09:30–16:00 ET)') },
  ], cfg.us_session_mode || '23h');
  const extSp = document.getElementById('cfgExtSpreadBps');
  const ovSp = document.getElementById('cfgOvernightSpreadBps');
  const extSc = document.getElementById('cfgExtPosScale');
  const ovSc = document.getElementById('cfgOvernightPosScale');
  const extOff = document.getElementById('cfgExtLimitOffsetBps');
  const extBuf = document.getElementById('cfgExtAuctionBuf');
  if (extSp) extSp.value = Number(ro.extended_max_spread_bps ?? 35);
  if (ovSp) ovSp.value = Number(ro.overnight_max_spread_bps ?? 50);
  if (extSc) extSc.value = Number(ro.extended_position_scale ?? 0.75);
  if (ovSc) ovSc.value = Number(ro.overnight_position_scale ?? 0.50);
  if (extOff) extOff.value = Number(ro.extended_limit_offset_bps ?? 2);
  if (extBuf) extBuf.checked = ro.extended_auction_buffer_enabled !== false;

  // Webhook 通知
  const whSt = snap.webhook_status || {};
  const whBadge = document.getElementById('webhookStatusBadge');
  const whClear = document.getElementById('btnClearWebhook');
  if (whBadge) {
    whBadge.className = 'pill ' + (whSt.configured ? 'pill-gain' : 'pill-mute');
    whBadge.textContent = whSt.configured ? loc(`已加密保存 (${whSt.masked || '****'})`, `Encrypted (${whSt.masked || '****'})`) : loc('未配置', 'Not Set');
  }
  if (whClear) whClear.style.display = whSt.source === 'dpapi' ? 'inline-flex' : 'none';
  document.getElementById('cfgWebhookEnabled').checked = Boolean(cfg.webhook_enabled);
  document.getElementById('cfgWebhookUrl').value = '';
  const activeEvs = new Set(cfg.webhook_events || []);
  document.querySelectorAll('.wh-ev-cb').forEach(cb => { cb.checked = activeEvs.has(cb.value); });

  // K 线数据源与自定义行情接入
  populateKlineSourceSettings(snap);
  // GitHub 项目实时更新与自主通知设置
  populateGithubUpdateSettings(snap);

  // 诊断与默认策略
  const stratDescMap = isNonZhLang() ? STRATEGY_NAMES_EN : STRATEGY_NAMES;
  const stratOpts = (snap.strategies || Object.keys(STRATEGY_NAMES)).map(s => {
    const rawSub = stratDescMap[s] || s;
    return {
      value: s,
      label: s,
      sub: _curLang === 'zh-TW' ? toZhTW(rawSub) : rawSub,
    };
  });
  pqSelectInit('pqDefaultStrategy', stratOpts, cfg.strategy_mode || 'core_index');
  pqSelectInit('pqLogLevel', [
    { value: 'DEBUG', label: loc('DEBUG（详细排障）', 'DEBUG (Verbose Trace)') },
    { value: 'INFO', label: loc('INFO（标准默认）', 'INFO (Standard)') },
    { value: 'WARNING', label: loc('WARNING（仅告警）', 'WARNING (Alerts Only)') },
  ], cfg.log_level || 'INFO');
  pqSelectInit('pqRetention', [
    { value: '30', label: loc('30 天', '30 Days') },
    { value: '90', label: loc('90 天（3个月验收下限）', '90 Days (3-Mo Validation Min)') },
    { value: '180', label: loc('180 天（推荐默认）', '180 Days (Recommended)') },
    { value: '365', label: loc('365 天（全年沉淀）', '365 Days (Full Year)') },
  ], String(cfg.journal_retention_days || 180));
  initVaultTtlSelect();

  const rawPre = document.getElementById('rawConfigPreview');
  if (rawPre) rawPre.textContent = JSON.stringify(cfg, null, 2);

  // 开发者设置（独立底层工程工作台）
  const dPort = document.getElementById('cfgDashPort');
  if (dPort) dPort.value = Number(cfg.dashboard_port ?? 8770);
  const dProxy = document.getElementById('cfgHttpProxy');
  if (dProxy) dProxy.value = cfg.http_proxy_url || '';
  const dTo = document.getElementById('cfgApiTimeout');
  if (dTo) dTo.value = Number(cfg.api_timeout_seconds ?? 15);
  const dRet = document.getElementById('cfgApiRetries');
  if (dRet) dRet.value = Number(cfg.api_max_retries ?? 3);
  const dDry = document.getElementById('cfgDryRunOrders');
  if (dDry) dDry.checked = Boolean(cfg.dry_run_orders);
  const dDbg = document.getElementById('cfgDebugTrace');
  if (dDbg) dDbg.checked = Boolean(cfg.debug_trace_payloads);

  pqSelectInit('pqCliLang', [
    { value: 'en', label: 'English (Default)', sub: 'Developer CLI Default' },
    { value: 'zh-CN', label: '简体中文', sub: 'Simplified Chinese' },
    { value: 'zh-TW', label: '繁體中文', sub: 'Traditional Chinese' },
    { value: 'ja', label: '日本語', sub: 'Japanese' },
    { value: 'ko', label: '한국어', sub: 'Korean' },
    { value: 'de', label: 'Deutsch', sub: 'German' },
    { value: 'fr', label: 'Français', sub: 'French' },
    { value: 'es', label: 'Español', sub: 'Spanish' },
  ], cfg.cli_language || 'en');

  const rawEd = document.getElementById('rawConfigEditor');
  if (rawEd) rawEd.value = JSON.stringify(cfg, null, 2);

  const envBox = document.getElementById('devEnvGrid');
  if (envBox) {
    const env = snap.runtime_env || {};
    const items = [
      [loc('Python 运行时 / 操作系统', 'Python Runtime / OS'), `Python ${env.python_version || '-'} · ${env.os_platform || '-'}`],
      [loc('DPAPI 加密密钥库', 'DPAPI Secret Vault'), `${env.configured_secrets_count ?? 0} ${loc('项已加密 · 零明文回显', 'keys encrypted · zero plaintext')}`],
      [loc('运行配置文件路径', 'Runtime Config Path'), env.config_path || '-'],
      [loc('DPAPI 密钥库路径', 'Secrets Vault Path'), env.secrets_path || '-'],
      [loc('事件日志目录 (JSONL)', 'Event Journal Dir'), env.logs_dir || '-'],
      [loc('安全边界保护', 'Security Guardrails'), '127.0.0.1 Loopback · Host + Origin + CSRF'],
    ];
    envBox.innerHTML = items.map(([k, v]) =>
      `<div class="dev-env-item"><div class="dev-env-k">${escapeHtml(k)}</div><div class="dev-env-v">${escapeHtml(v)}</div></div>`
    ).join('');
  }
}

async function refreshTvAdvancedByolStatus(force) {
  const box = document.getElementById('tvByolStatusBox');
  if (!box) return;
  const eng = window.pqChartEngine;
  if (!eng || typeof eng.fetchByolStatus !== 'function') return;
  try {
    const st = await eng.fetchByolStatus(Boolean(force));
    const lcBadge = st.lightweight_ready
      ? `<span class="pill pill-gain">Lightweight v${escapeHtml(st.lightweight_version || '5.4.0')} · Apache-2.0</span>`
      : `<span class="pill pill-warn">Lightweight Missing</span>`;
    const byolBadge = st.byol_installed
      ? `<span class="pill pill-gain">${escapeHtml(loc('BYOL 专业版已就绪', 'BYOL Pro Ready'))} (${Number(st.byol_file_count || 0)} files)</span>`
      : `<span class="pill pill-muted">${escapeHtml(loc('BYOL 未放置（自动走 Lightweight v5）', 'BYOL Not Installed (Using Lightweight v5)'))}</span>`;
    const dirTxt = escapeHtml(st.byol_dir || '.runtime/tradingview_advanced/charting_library');
    const hintTxt = st.byol_installed
      ? loc('已识别本机官方 charting_library，切换上方引擎为「TradingView Advanced (BYOL)」即可由 PrismQuant 本地实时数据流驱动专业版画线与指标。',
        'Local official charting_library detected. Select "TradingView Advanced (BYOL)" above to drive it with PrismQuant live datafeed.')
      : loc('为遵守开源协议，仓库不含闭源商业库。若您持有官方 TradingView Advanced Charts 授权，请将 charting_library/ 解压至下方 .gitignore 忽略目录后点击重新检测：',
        'To respect licensing, closed-source libraries are excluded. If licensed for TradingView Advanced Charts, place charting_library/ in the .gitignore-excluded directory below and re-check:');
    box.innerHTML =
      `<div class="tv-byol-badges">${lcBadge}${byolBadge}</div>` +
      `<div class="tv-byol-desc">${escapeHtml(hintTxt)}</div>` +
      `<code class="tv-byol-path">${dirTxt}</code>`;
    if (force && st.byol_installed && eng.getPref() === 'tv_advanced_byol') {
      eng.setPref('tv_advanced_byol', true);
    }
  } catch (err) {
    box.textContent = loc('检测失败：', 'Check failed: ') + err;
  }
}

async function saveGeneralSettings() {
  const pollVal = Number(pqSelectGetValue('pqPoll', '5'));
  const compact = Boolean(document.getElementById('cfgCompactTables')?.checked);
  const tzVal = pqSelectGetValue('pqTz', 'Asia/Shanghai');
  const chartEngine = pqSelectGetValue('pqChartEngine', (window.pqChartEngine ? window.pqChartEngine.getPref() : 'lightweight'));
  _curTz = tzVal;
  try { localStorage.setItem('pq-tz', tzVal); } catch (_) {}
  document.documentElement.setAttribute('data-compact', compact ? '1' : '0');
  resetPollTimer(pollVal);
  try {
    const { res, data } = await postJsonApi('/api/settings', {
      config: {
        language: pqSelectGetValue('pqLang', _curLang),
        theme_pref: pqSelectGetValue('pqTheme', 'light'),
        chart_engine: chartEngine,
        dashboard_poll_seconds: pollVal,
        display_timezone: tzVal,
        compact_tables: compact,
      },
    });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    _settingsSnap = data.settings;
    setFeedback('generalFeedback', true, loc('通用与显示设置已实时保存并生效。', 'General & display settings saved.'));
    await refresh();
  } catch (err) {
    setFeedback('generalFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

function renderLlmGuide(pid) {
  const box = document.getElementById('llmGuideContainer');
  if (!box || !_settingsSnap) return;
  const meta = (_settingsSnap.llm_presets || {})[pid] || {};
  const gBase = meta.guide || (_settingsSnap.llm_guides || {})[pid];
  if (!gBase) { box.replaceChildren(); return; }
  const gEn = LLM_GUIDES_EN[pid];
  const g = (isNonZhLang() && gEn)
    ? Object.assign({}, gBase, gEn)
    : (_curLang === 'zh-TW'
      ? {
          portal_url: gBase.portal_url,
          portal_label: toZhTW(gBase.portal_label || ''),
          cost_hint: toZhTW(gBase.cost_hint || ''),
          steps: (gBase.steps || []).map(s => toZhTW(s)),
        }
      : gBase);
  const pLabel = isNonZhLang() ? (LLM_LABEL_EN[pid] || meta.label || pid) : (_curLang === 'zh-TW' ? toZhTW(meta.label || pid) : (meta.label || pid));
  const stepsHtml = (g.steps || []).map(s => `<li>${escapeHtml(s)}</li>`).join('');
  box.innerHTML = `<details class="guide-box" open>
    <summary><span>${loc('API Key 获取引导', 'API Key Setup Guide')} · ${escapeHtml(pLabel)}</span>${safeHttpsLink(g.portal_url, g.portal_label || loc('前往控制台', 'Open Console'))}</summary>
    <div class="guide-content">
      <div style="color:var(--muted);margin-bottom:4px">${loc('参考成本：', 'Est. Cost: ')}${escapeHtml(g.cost_hint || '-')}</div>
      <ol class="guide-steps">${stepsHtml}</ol>
    </div>
  </details>`;
}

function renderVenueGuide(vid) {
  const box = document.getElementById('venueGuideContainer');
  if (!box || !_settingsSnap) return;
  const vmeta = (_settingsSnap.venue_presets || {})[vid] || {};
  const gBase = vmeta.guide || (_settingsSnap.venue_guides || {})[vid];
  if (!gBase) { box.replaceChildren(); return; }
  const gEn = VENUE_GUIDES_EN[vid];
  const g = (isNonZhLang() && gEn)
    ? Object.assign({}, gBase, gEn)
    : (_curLang === 'zh-TW'
      ? {
          portal_url: gBase.portal_url,
          portal_label: toZhTW(gBase.portal_label || ''),
          title: toZhTW(gBase.title || ''),
          summary: toZhTW(gBase.summary || ''),
          steps: (gBase.steps || []).map(s => toZhTW(s)),
          permissions_allow: (gBase.permissions_allow || []).map(s => toZhTW(s)),
          permissions_deny: (gBase.permissions_deny || []).map(s => toZhTW(s)),
          tips: toZhTW(gBase.tips || ''),
        }
      : gBase);
  const stepsHtml = (g.steps || []).map(s => `<li>${escapeHtml(s)}</li>`).join('');
  const allowHtml = (g.permissions_allow || []).map(s => `<li>${escapeHtml(s)}</li>`).join('');
  const denyHtml = (g.permissions_deny || []).map(s => `<li>${escapeHtml(s)}</li>`).join('');
  box.innerHTML = `<details class="guide-box" open>
    <summary><span>${loc('接入教程', 'Setup Guide')} · ${escapeHtml(g.title || vid.toUpperCase())}</span>${safeHttpsLink(g.portal_url, g.portal_label || loc('官方后台', 'Portal'))}</summary>
    <div class="guide-content">
      <div>${escapeHtml(g.summary || '')}</div>
      <ol class="guide-steps">${stepsHtml}</ol>
      <div class="guide-perms">
        <div class="guide-perm-card allow"><b style="color:var(--gain)">${loc('建议勾选权限', 'Required Permissions')}</b><ul>${allowHtml}</ul></div>
        <div class="guide-perm-card deny"><b style="color:var(--loss)">${loc('严禁勾选权限', 'Strictly Forbidden')}</b><ul>${denyHtml}</ul></div>
      </div>
      <div class="cfg-hint" style="margin-top:8px">${loc('提示：', 'Note: ')}${escapeHtml(g.tips || '')}</div>
    </div>
  </details>`;
}

function renderStrategyCatalog(snap) {
  const box = document.getElementById('strategyCatalogBox');
  if (!box) return;
  const cfg = snap.config || {};
  const active = cfg.strategy_mode || 'core_index';
  const unlockAll = Boolean(cfg.live_unlock_all_strategies);
  const badge = document.getElementById('activeStratBadge');
  if (badge) badge.textContent = loc('当前激活：', 'Active: ') + active;
  const list = snap.strategy_catalog || [];

  const primaryIds = new Set(['pure_math_cta', 'intraday_pulse', 'core_index', 'broad_quant_50', 'alpha_stock_swing']);
  const primaryList = [];
  const archiveList = [];
  list.forEach((s) => {
    if (s.is_custom || primaryIds.has(String(s.name || ''))) primaryList.push(s);
    else archiveList.push(s);
  });

  const renderCard = (s) => {
    const isAct = s.name === active;
    let gatePill = `<span class="pill pill-gain">${loc('允许实盘', 'Live-Eligible')}</span>`;
    if (s.paper_only) {
      gatePill = unlockAll
        ? `<span class="pill pill-gain">${loc('已解锁实盘', 'Live Unlocked')}</span>`
        : `<span class="pill pill-warn">${loc('可解锁实盘', 'Unlockable Live')}</span>`;
    }
    const descTxt = isNonZhLang()
      ? (STRATEGY_NAMES_EN[s.name] || (s.is_custom ? (s.label_cn || s.name) : s.name))
      : (_curLang === 'zh-TW' ? toZhTW(s.label_cn) : s.label_cn);
    const kind = String(s.asset_kind || 'etf_basket');
    let kindPill = `<span class="pill pill-mute">${loc('ETF 篮子（自带分散）', 'ETF Basket')}</span>`;
    if (kind === 'broad_equities') {
      kindPill = `<span class="pill pill-turbo">${loc('机构宽基分散 (~2%/股)', 'Broad 50 · ~2%/stock')}</span>`;
    } else if (kind === 'single_stock') {
      kindPill = `<span class="pill pill-info">${loc('个股策略（可自由扩槽）', 'Single Stocks · Custom Slots')}</span>`;
    }
    const customPill = s.is_custom
      ? ` <span class="pill pill-gain">${loc('自定义插件 · AST 通过', 'Custom Plugin · AST OK')}</span>`
      : '';
    const metaTxt = loc(
      `默认槽位 ${s.max_positions} · 单票上限 ${Math.round(s.max_position_pct * 100)}% · 硬止损 ${(s.intraday_stop_loss_pct * 100).toFixed(1)}% · 标的池 ${s.universe_size} 只`,
      `Default Slots ${s.max_positions} · Max Pos ${Math.round(s.max_position_pct * 100)}% · Stop ${(s.intraday_stop_loss_pct * 100).toFixed(1)}% · ${s.universe_size} symbols`
    );
    return `<div class="strat-card ${isAct ? 'active' : ''}">
      <div>
        <div style="font-weight:700;font-size:12.5px;color:var(--ink)">${escapeHtml(s.name)} ${gatePill} ${kindPill}${customPill} <span class="pill pill-info">${escapeHtml(s.research_id)}</span></div>
        <div style="font-size:11.8px;color:var(--ink-2);margin-top:2px">${escapeHtml(descTxt)}</div>
        <div class="strat-meta">${metaTxt}</div>
      </div>
      <button type="button" class="btn ${isAct ? 'btn-primary' : ''}" style="flex-shrink:0;font-size:11.5px;padding:4px 10px" onclick="activateStrategy('${escapeHtml(s.name)}')">${isAct ? loc('已启用', 'Active') : loc('切换启用', 'Activate')}</button>
    </div>`;
  };

  let html = primaryList.map(renderCard).join('');
  if (archiveList.length) {
    const archiveOpen = archiveList.some((s) => s.name === active);
    const sumTitle = loc(
      `展开公开学术复现与历史未验收基线（${archiveList.length} 套 · 仅模拟对照）`,
      `Show Public Academic & Unvalidated Baseline Strategies (${archiveList.length} · Paper Reference)`
    );
    html += `<details class="sgroup-card" style="margin-top:10px;padding:10px 14px;"${archiveOpen ? ' open' : ''}>` +
      `<summary style="cursor:pointer;font-size:12.2px;font-weight:650;color:var(--muted);user-select:none;">${escapeHtml(sumTitle)}</summary>` +
      `<div style="display:flex;flex-direction:column;gap:8px;margin-top:10px;">${archiveList.map(renderCard).join('')}</div>` +
      `</details>`;
  }
  box.innerHTML = html;
}

function applyQuickSlotPreset(slots, pctInt) {
  const qPos = document.getElementById('cfgQuickMaxPositions');
  const qPct = document.getElementById('cfgQuickMaxPosPct');
  if (qPos) qPos.value = String(slots);
  if (qPct) qPct.value = String(pctInt);
  saveQuickSlotOverrides();
}

async function saveQuickSlotOverrides() {
  const rawSlots = Number(document.getElementById('cfgQuickMaxPositions')?.value || 3);
  const rawPctInt = Number(document.getElementById('cfgQuickMaxPosPct')?.value || 58);
  const slots = Math.max(1, Math.min(200, Math.round(Number.isFinite(rawSlots) ? rawSlots : 3)));
  const pct = Math.max(0.01, Math.min(1.0, Number(((Number.isFinite(rawPctInt) ? rawPctInt : 58) / 100).toFixed(4))));
  const mainPos = document.getElementById('cfgMaxPositions');
  const mainPct = document.getElementById('cfgMaxPosPct');
  if (mainPos) mainPos.value = String(slots);
  if (mainPct) mainPct.value = String(pct);
  try {
    const existingRo = (_settingsSnap && _settingsSnap.config && _settingsSnap.config.risk_overrides)
      ? { ..._settingsSnap.config.risk_overrides }
      : {};
    existingRo.max_positions = slots;
    existingRo.max_position_pct = pct;
    const { res, data } = await postJsonApi('/api/settings', {
      config: { risk_overrides: existingRo },
    });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    populateSettingsDrawer(data.settings);
    setFeedback(
      'strategyFeedback',
      true,
      loc(
        `已保存自定义槽位：${slots} 槽 × 单票上限 ${Math.round(pct * 100)}%（重启模拟盘后生效）。`,
        `Saved custom slots: ${slots} slots × ${Math.round(pct * 100)}% max per stock (restart paper runner to apply).`
      )
    );
  } catch (err) {
    setFeedback('strategyFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

async function activateStrategy(stratName) {
  try {
    const { res, data } = await postJsonApi('/api/settings', { config: { strategy_mode: stratName } });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('切换失败', 'Switch failed'));
    populateSettingsDrawer(data.settings);
    setFeedback('strategyFeedback', true, loc(`策略已切换为 ${stratName}（重启模拟盘进程即刻生效）。`, `Active strategy set to ${stratName} (restart paper engine to apply).`));
    await refresh();
  } catch (err) {
    setFeedback('strategyFeedback', false, loc('切换策略失败：', 'Strategy switch failed: ') + err.message);
  }
}

function renderDynamicUniversePreview(snap) {
  const box = document.getElementById('dynUniPreviewBox');
  if (!box) return;
  const cfg = (snap && snap.config) || {};
  const dyn = (snap && snap.dynamic_universe) || {};
  const custom = Array.isArray(cfg.us_custom_universe) ? cfg.us_custom_universe : [];
  if (custom.length) {
    box.textContent = loc(
      `当前已启用自定义标的覆盖 (${custom.length} 只)，动态滚动选池暂时让路；清空下方覆盖后即自动恢复。`,
      `Custom US universe override is active (${custom.length} symbols); clear override below to re-engage rolling pool.`
    );
    return;
  }
  const en = (cfg.dynamic_universe_enabled !== false);
  if (!en) {
    box.textContent = loc(
      '已暂停无后视镜动态选池（当前使用默认固定 20 股进攻池 ALPHA_STOCK_UNIVERSE，请注意幸存者偏差风险）。',
      'Dynamic rolling pool paused (falling back to fixed 20-stock ALPHA_STOCK_UNIVERSE; beware survivorship bias).'
    );
    return;
  }
  const syms = Array.isArray(dyn.selected_symbols) ? dyn.selected_symbols : [];
  const mk = dyn.month_key || '-';
  box.textContent = syms.length
    ? loc(`当月 (${mk}) 因果滚动 Top-${syms.length}：`, `Active (${mk}) Causal Top-${syms.length}: `) + syms.join(', ')
    : loc('当月无后视镜动态选池已开启（按月自动锁定 Top-20）。', 'Monthly zero-hindsight dynamic rolling Top-20 is active.');
}

async function toggleDynamicUniverse() {
  const checked = Boolean(document.getElementById('cfgDynamicUniverse')?.checked);
  try {
    const { res, data } = await postJsonApi('/api/settings', { config: { dynamic_universe_enabled: checked } });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    populateSettingsDrawer(data.settings);
    setFeedback(
      'strategyFeedback',
      true,
      checked
        ? loc('已开启无后视镜月度动态滚动选池。', 'Zero-hindsight monthly dynamic rolling pool enabled.')
        : loc('已关闭动态选池，回退固定 20 股默认池。', 'Dynamic rolling pool disabled; reverted to fixed 20-stock default.')
    );
  } catch (err) {
    setFeedback('strategyFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

async function saveUniverseSettings() {
  const rawUs = document.getElementById('cfgUsCustomUniverse').value;
  const usList = rawUs.split(/[,，\s]+/).map(x => x.trim().toUpperCase()).filter(Boolean);
  const dynEn = Boolean(document.getElementById('cfgDynamicUniverse')?.checked);
  try {
    const { res, data } = await postJsonApi('/api/settings', {
      config: {
        us_custom_universe: usList,
        benchmark_symbol: pqSelectGetValue('pqBench', 'QQQ'),
        dynamic_universe_enabled: dynEn,
      },
    });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    populateSettingsDrawer(data.settings);
    setFeedback('strategyFeedback', true, usList.length
      ? loc(`已保存美股自定义标的池 (${usList.length} 只) 与大盘基准。`, `Saved custom US universe (${usList.length} symbols) & benchmark.`)
      : loc('已保存基准与动态选池配置。', 'Saved benchmark and dynamic universe settings.'));
  } catch (err) {
    setFeedback('strategyFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

async function resetUniverseSettings() {
  document.getElementById('cfgUsCustomUniverse').value = '';
  const dynCb = document.getElementById('cfgDynamicUniverse');
  if (dynCb) dynCb.checked = true;
  await saveUniverseSettings();
}

async function saveDeveloperTuning() {
  const payload = {
    replace_overrides: true,
    config: {
      paper_capital_usd: Number(document.getElementById('cfgPaperCapital').value || 10000),
      us_session_mode: pqSelectGetValue('pqUsSessionMode', '23h'),
      risk_overrides: {
        max_positions: Number(document.getElementById('cfgMaxPositions').value || 3),
        max_position_pct: Number(document.getElementById('cfgMaxPosPct').value || 0.58),
        intraday_stop_loss_pct: Number(document.getElementById('cfgStopLossPct').value || 0.085),
        daily_loss_limit_pct: Number(document.getElementById('cfgDailyLossPct').value || 0.08),
        max_orders_per_day: (() => {
          const v = Number(document.getElementById('cfgMaxOrdersDay').value);
          return Number.isFinite(v) && v >= 0 ? Math.trunc(v) : 0;
        })(),
        max_spread_bps: Number(document.getElementById('cfgMaxSpreadBps').value || 45),
        limit_offset_bps: Number(document.getElementById('cfgLimitOffsetBps').value || 5),
        max_limit_deviation_pct: Number(document.getElementById('cfgMaxLimitDev').value || 0.50),
        max_quote_age_s: Number(document.getElementById('cfgMaxQuoteAge').value || 45),
        stale_order_cancel_cycles: Number(document.getElementById('cfgStaleCycles').value || 2),
        order_tif: pqSelectGetValue('pqOrderTif', 'day'),
        paper_fee_bps: Number(document.getElementById('cfgPaperFeeBps').value || 0),
        paper_slippage_bps: Number(document.getElementById('cfgPaperSlipBps').value || 0),
        loop_seconds: Number(document.getElementById('cfgLoopSeconds').value || 60),
        extended_max_spread_bps: Number(document.getElementById('cfgExtSpreadBps')?.value || 35),
        overnight_max_spread_bps: Number(document.getElementById('cfgOvernightSpreadBps')?.value || 50),
        extended_position_scale: Number(document.getElementById('cfgExtPosScale')?.value || 0.75),
        overnight_position_scale: Number(document.getElementById('cfgOvernightPosScale')?.value || 0.50),
        extended_limit_offset_bps: Number(document.getElementById('cfgExtLimitOffsetBps')?.value || 2),
        extended_auction_buffer_enabled: document.getElementById('cfgExtAuctionBuf')?.checked !== false,
      },
    },
  };
  try {
    const { res, data } = await postJsonApi('/api/settings', payload);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    populateSettingsDrawer(data.settings);
    const msg = loc('模拟盘风控参数已保存（实盘硬红线保持锁死）。', 'Paper risk parameters saved (live hard gates locked).');
    setFeedback('tuningFeedback', true, msg);
  } catch (err) {
    setFeedback('tuningFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

async function resetDeveloperTuning() {
  try {
    const { res, data } = await postJsonApi('/api/settings', { reset_overrides: true });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('重置失败', 'Reset failed'));
    populateSettingsDrawer(data.settings);
    const msg = loc('所有风控调参已恢复出厂默认。', 'All risk tuning overrides reset to factory defaults.');
    setFeedback('tuningFeedback', true, msg);
  } catch (err) {
    setFeedback('tuningFeedback', false, loc('重置失败：', 'Reset failed: ') + err.message);
  }
}

function syncLlmModelChipsActive() {
  const input = document.getElementById('cfgLlmModel');
  const cur = (input ? input.value : '').trim();
  document.querySelectorAll('#llmModelChips .model-chip').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.model === cur);
  });
}

function renderLlmModelChips(meta) {
  const box = document.getElementById('llmModelChips');
  if (!box) return;
  const models = Array.isArray(meta && meta.recommended_models) ? meta.recommended_models : [];
  box.replaceChildren();
  if (!models.length) {
    box.style.display = 'none';
    return;
  }
  box.style.display = 'flex';
  const cur = (document.getElementById('cfgLlmModel')?.value || '').trim();
  models.forEach(mid => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'model-chip' + (mid === cur ? ' active' : '');
    btn.dataset.model = mid;
    btn.textContent = mid;
    btn.title = loc('点击一键填入该 2026 官方模型 ID', 'Click to apply this 2026 official Model ID');
    btn.addEventListener('click', () => {
      const inp = document.getElementById('cfgLlmModel');
      if (inp) inp.value = mid;
      syncLlmModelChipsActive();
    });
    box.appendChild(btn);
  });
}

function refreshLlmProviderMeta(resetModelIfChanged) {
  if (!_settingsSnap) return;
  const pid = pqSelectGetValue('pqLlmProvider', 'deepseek');
  const meta = (_settingsSnap.llm_presets || {})[pid] || {};
  const st = meta.key_status || {};
  const badge = document.getElementById('llmKeyStatusBadge');
  const clearBtn = document.getElementById('btnClearLlmKey');
  const keyInput = document.getElementById('cfgLlmApiKey');

  if (!meta.requires_key) {
    badge.className = 'pill pill-info';
    badge.textContent = loc('本地免密钥 ($0)', 'Local No-Key ($0)');
    clearBtn.style.display = 'none';
    keyInput.placeholder = loc('本地模型无需 API Key（如设鉴权也可选填）', 'Local endpoint requires no API Key (optional auth supported)');
  } else if (st.configured) {
    badge.className = 'pill pill-gain';
    badge.textContent = loc(`已加密就绪 ${st.masked || ''}`, `Encrypted Ready ${st.masked || ''}`);
    clearBtn.style.display = st.source === 'dpapi' ? 'inline-flex' : 'none';
    keyInput.placeholder = loc(`当前已保存 ${st.masked || '密钥'}（留空不修改，输入新值覆盖）`, `Stored ${st.masked || 'key'} (leave blank to keep, paste new key to overwrite)`);
  } else {
    badge.className = 'pill pill-loss';
    badge.textContent = loc('未配置 API Key', 'API Key Missing');
    clearBtn.style.display = 'none';
    keyInput.placeholder = loc('粘贴该平台 API Key，保存后以 Windows DPAPI 加密', 'Paste provider API key to save encrypted via Windows DPAPI');
  }

  document.getElementById('cfgLlmModel').placeholder = meta.default_model ? loc(`默认: ${meta.default_model}`, `Default: ${meta.default_model}`) : loc('请输入模型 ID', 'Enter Model ID');
  document.getElementById('cfgLlmBaseUrl').placeholder = meta.base_url ? loc(`默认: ${meta.base_url}`, `Default: ${meta.base_url}`) : loc('请输入完整 /chat/completions 地址', 'Enter full /chat/completions URL');
  if (resetModelIfChanged) {
    document.getElementById('cfgLlmModel').value = meta.default_model || '';
    document.getElementById('cfgLlmBaseUrl').value = '';
  }
  renderLlmModelChips(meta);
  renderLlmGuide(pid);
}

function onLlmProviderChange() {
  setFeedback('llmFeedback', true, '');
  refreshLlmProviderMeta(true);
}

async function saveLlmSettings() {
  if (!_settingsSnap) return;
  const pid = pqSelectGetValue('pqLlmProvider', 'deepseek');
  const meta = (_settingsSnap.llm_presets || {})[pid] || {};
  const rawKey = document.getElementById('cfgLlmApiKey').value.trim();
  const payload = {
    config: {
      llm_enabled: document.getElementById('cfgLlmEnabled').checked,
      llm_provider: pid,
      llm_model: document.getElementById('cfgLlmModel').value.trim(),
      llm_base_url: document.getElementById('cfgLlmBaseUrl').value.trim(),
      llm_cost_cap_usd: Number(document.getElementById('cfgLlmCapUsd').value || 10),
      llm_temperature: Number(document.getElementById('cfgLlmTemp').value || 0.1),
      llm_max_tokens: Number(document.getElementById('cfgLlmMaxTokens').value || 1024),
      llm_refresh_minutes: Number(document.getElementById('cfgLlmRefreshMin').value || 30),
      llm_max_age_minutes: Number(document.getElementById('cfgLlmMaxAgeMin').value || 60),
      llm_timeout_seconds: Number(document.getElementById('cfgLlmTimeout').value || 30),
      llm_news_lookback_hours: Number(document.getElementById('cfgLlmLookback').value || 48),
      llm_json_fallback: document.getElementById('cfgLlmJsonFallback').checked,
    },
    secrets: {},
  };
  if (rawKey && meta.secret_name) {
    payload.secrets[meta.secret_name] = rawKey;
  }
  try {
    const { res, data } = await postJsonApi('/api/settings', payload);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    populateSettingsDrawer(data.settings);
    setFeedback('llmFeedback', true, loc('LLM大模型网关与超参已保存（密钥已安全加密落盘）。', 'LLM gateway & inference settings saved cleanly (key DPAPI-encrypted).'));
    await refresh();
  } catch (err) {
    setFeedback('llmFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

async function clearCurrentLlmKey() {
  if (!_settingsSnap) return;
  const pid = pqSelectGetValue('pqLlmProvider', 'deepseek');
  const meta = (_settingsSnap.llm_presets || {})[pid] || {};
  if (!meta.secret_name) return;
  try {
    const { res, data } = await postJsonApi('/api/settings', { clear_secrets: [meta.secret_name] });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('清除失败', 'Clear failed'));
    populateSettingsDrawer(data.settings);
    setFeedback('llmFeedback', true, loc('已从本机 DPAPI 密钥库移除该平台密钥。', 'Stored API key removed from local DPAPI vault.'));
    await refresh();
  } catch (err) {
    setFeedback('llmFeedback', false, loc('清除失败：', 'Clear failed: ') + err.message);
  }
}

async function testLlmSettings() {
  const btn = document.getElementById('btnTestLlm');
  btn.disabled = true;
  setFeedback('llmFeedback', true, loc('正在发起极简 JSON 探针请求…', 'Sending minimal JSON probe...'));
  try {
    const payload = {
      config: {
        llm_provider: pqSelectGetValue('pqLlmProvider', 'deepseek'),
        llm_model: document.getElementById('cfgLlmModel').value.trim(),
        llm_base_url: document.getElementById('cfgLlmBaseUrl').value.trim(),
      },
      api_key: document.getElementById('cfgLlmApiKey').value.trim(),
    };
    const { data } = await postJsonApi('/api/test-llm', payload);
    const fbMsg = data.message ? localizeBackendText(data.message) : (data.ok ? loc('连通成功', 'Connection succeeded') : loc('连通失败', 'Connection failed'));
    setFeedback('llmFeedback', Boolean(data.ok), fbMsg);
  } catch (err) {
    setFeedback('llmFeedback', false, loc('测试请求失败：', 'Probe failed: ') + err.message);
  } finally {
    btn.disabled = false;
  }
}

function selectVenueCard(vid) {
  if (_selectedVenue !== vid) {
    const baseInp = document.getElementById('cfgVenueBaseUrl');
    if (baseInp && _settingsSnap && (_settingsSnap.config || {}).venue !== vid) {
      baseInp.value = '';
    }
  }
  _selectedVenue = vid;
  setFeedback('venueFeedback', true, '');
  renderVenueCardsAndFields();
  renderPredictionCredSettings();
}

function renderVenueCardsAndFields() {
  if (!_settingsSnap) return;
  const venues = _settingsSnap.venue_presets || {};
  const grid = document.getElementById('venueCardsGrid');
  const cardHtml = (v) => {
    const active = v.id === _selectedVenue ? 'active' : '';
    const isCry = v.market_track === 'crypto_spot';
    const trackTxt = isCry ? loc('7×24 综合衍生品与现货', '24/7 Omni Perps & Spot') : loc('传统金融证券 (NYSE / NASDAQ)', 'TradFi Equities (NYSE / NASDAQ)');
    const dotPill = v.credentials_configured
      ? `<span class="pill pill-gain">${loc('已配置', 'Ready')}</span>`
      : (v.supports_public_quotes_without_key ? `<span class="pill pill-info">${loc('行情就绪', 'Quotes Ready')}</span>` : `<span class="pill pill-mute">${loc('待授权', 'Setup Req')}</span>`);
    const vLbl = isNonZhLang() ? (VENUE_LABEL_EN[v.id] || v.label) : (_curLang === 'zh-TW' ? toZhTW(v.label) : v.label);
    return `<div class="venue-card ${active}" onclick="selectVenueCard('${escapeHtml(v.id)}')">
      <div class="venue-card-top"><span>${escapeHtml(v.id.toUpperCase())}</span>${dotPill}</div>
      <div class="venue-card-sub">${escapeHtml(vLbl)}<br>${trackTxt}</div>
    </div>`;
  };
  const tradfiList = Object.values(venues).filter(v => v.market_track !== 'crypto_spot');
  const cryptoList = Object.values(venues).filter(v => v.market_track === 'crypto_spot');
  grid.innerHTML =
    `<div style="grid-column:1/-1;font-size:11.5px;font-weight:700;color:var(--muted);margin-top:2px;">${loc('传统金融券商（美股 / ETF / 期权）', 'Traditional Finance Brokers (Equities / ETF / Options)')}</div>`
    + tradfiList.map(cardHtml).join('')
    + `<div style="grid-column:1/-1;font-size:11.5px;font-weight:700;color:var(--muted);margin-top:8px;">${loc('加密综合交易平台（永续合约 / 现货 / 传统资产映射 / 预测）', 'Crypto Omni Exchanges (Perpetuals / Spot / TradFi Perps / Prediction)')}</div>`
    + cryptoList.map(cardHtml).join('');

  renderVenueGuide(_selectedVenue);

  const cur = venues[_selectedVenue] || {};
  const isCrypto = cur.market_track === 'crypto_spot';
  const trackBadge = document.getElementById('venueTrackBadge');
  trackBadge.className = 'pill ' + (isCrypto ? 'pill-info' : 'pill-gain');
  trackBadge.textContent = isCrypto ? loc('7×24 加密综合平台 (合约 / 现货)', '24/7 Crypto Omni Exchange (Perps / Spot)') : loc('传统金融证券 (NYSE / NASDAQ)', 'TradFi Equities (NYSE / NASDAQ)');

  const curLbl = isNonZhLang() ? (VENUE_LABEL_EN[_selectedVenue] || cur.label || _selectedVenue) : (_curLang === 'zh-TW' ? toZhTW(cur.label || _selectedVenue) : (cur.label || _selectedVenue));
  document.getElementById('venueDetailTitle').textContent = curLbl + loc(' 凭据与端点', ' Credentials & Endpoints');
  const credBadge = document.getElementById('venueCredBadge');
  credBadge.className = 'pill ' + (cur.credentials_configured ? 'pill-gain' : 'pill-warn');
  credBadge.textContent = cur.credentials_configured
    ? loc('API 凭据已配置', 'Credentials Saved')
    : (cur.supports_public_quotes_without_key ? loc('公开行情免密钥可用 · 实盘需配 Key', 'Public Quotes Ready · Key Needed for Live') : loc('需配置授权凭据', 'Auth Credentials Required'));

  document.getElementById('ibkrExtraBox').style.display = _selectedVenue === 'ibkr' ? 'block' : 'none';
  const supportsBaseUrl = isCrypto || _selectedVenue === 'alpaca' || _selectedVenue === 'tradier';
  document.getElementById('cryptoExtraBox').style.display = supportsBaseUrl ? 'block' : 'none';
  const vBaseEl = document.getElementById('cfgVenueBaseUrl');
  if (vBaseEl && cur.default_base_url) {
    vBaseEl.placeholder = cur.default_base_url;
  }
  const schwabCard = document.getElementById('schwabOauthCard');
  if (schwabCard) {
    schwabCard.style.display = _selectedVenue === 'schwab' ? 'block' : 'none';
    const sp = document.getElementById('schwabOauthStatusPill');
    if (sp) {
      const okAuth = Boolean(cur.schwab_oauth_ready);
      sp.className = 'pill ' + (okAuth ? 'pill-gain' : 'pill-warn');
      sp.textContent = okAuth ? loc('OAuth 令牌在线', 'OAuth Token Ready') : loc('待授权 / 每7天续期', 'Re-Auth Required');
    }
  }

  const fields = cur.secret_fields || [];
  const box = document.getElementById('venueSecretFieldsBox');
  if (!fields.length) {
    box.innerHTML = `<div class="cfg-hint">${loc('该通道无需额外密钥字段。', 'No extra credential fields needed for this venue.')}</div>`;
    return;
  }
  const sv = (_settingsSnap && _settingsSnap.security_vault)
    || (_lastSecurityStatus && _lastSecurityStatus.vault)
    || (_lastData && _lastData.system && _lastData.system.security_vault)
    || {};
  const vaultEnrolled = Boolean(sv.enrolled);
  const vaultSealed = vaultEnrolled && sv.sealed !== false;
  let gateBanner = '';
  if (!vaultEnrolled) {
    gateBanner = `<div class="vault-banner-guide" style="margin-bottom:10px;">
      <div style="font-weight:600;margin-bottom:3px;">${loc('基础硬件加密模式已就绪（安全金库 MFA 为自愿可选增强）', 'Standard Hardware Encryption Ready (MFA Security Vault Is Optional)')}</div>
      <div>${loc('可直接在此保存交易所/券商 API 凭据（本机 OS 硬件加密落盘，绝不写明文日志）并开启实盘；如需多人电脑隔离或动态验证码保护，可随时自愿升级安全金库。', 'You can directly save exchange/broker API keys (stored with OS hardware encryption) and arm live trading without MFA; optionally upgrade to Security Vault anytime for extra isolation.')}</div>
      <div style="margin-top:6px;">
        <button type="button" class="btn apple-btn-sm" onclick="openSettingsDrawer('security-vault')">${loc('可选：升级 MFA 安全金库', 'Optional: Upgrade to MFA Vault')}</button>
      </div>
    </div>`;
  } else if (vaultSealed) {
    gateBanner = `<div class="vault-banner-guide" style="margin-bottom:10px;">
      <div style="font-weight:700;margin-bottom:3px;">${loc('安全金库当前处于加密封存态（内存密钥已清零）', 'Security Vault Is Currently Sealed (In-Memory Keys Zeroized)')}</div>
      <div>${loc('新增或覆盖保存交易渠道 API 密钥前，请先使用 Authenticator 动态码解封安全金库；纯切换渠道与模拟盘参数仍可直接保存。', 'Unseal the vault with Authenticator MFA before adding or rotating exchange API keys; switching venues or paper parameters remains unrestricted.')}</div>
      <div style="margin-top:8px;">
        <button type="button" class="btn" onclick="openSettingsDrawer('security-vault')">${loc('前往解封安全金库', 'Go to Unseal Vault')}</button>
      </div>
    </div>`;
  }
  const inputLocked = vaultEnrolled && vaultSealed;
  box.innerHTML = gateBanner + fields.map(f => {
    const st = f.status || {};
    const fLabel = isNonZhLang() ? (SECRET_LABEL_EN[f.key] || f.label) : (_curLang === 'zh-TW' ? toZhTW(f.label) : f.label);
    const stTag = st.configured ? loc(`已加密保存 (${st.masked || '****'})`, `Encrypted (${st.masked || '****'})`) : loc('未保存', 'Not Saved');
    const ph = vaultSealed
      ? loc('金库已封存：请先解封安全金库后再修改 API 密钥', 'Vault sealed: unseal vault first to edit API credentials')
      : (st.configured
        ? loc('留空保持已存凭据不变；输入新值覆盖', 'Leave blank to keep stored credential; paste new value to overwrite')
        : loc('粘贴 ' + fLabel + '（本机硬件加密存储）', 'Paste ' + fLabel + ' (OS hardware encrypted)'));
    return `<div class="cfg-row">
      <div class="cfg-label">
        <span>${escapeHtml(fLabel)}</span>
        <span class="pill ${st.configured ? 'pill-gain' : 'pill-mute'}">${escapeHtml(stTag)}</span>
      </div>
      <input type="password" class="cfg-input venue-sec-input" data-skey="${escapeHtml(f.key)}" autocomplete="off"
             ${inputLocked ? 'disabled' : ''} placeholder="${escapeHtml(ph)}">
    </div>`;
  }).join('');
}

let _selectedPredProvider = 'polymarket';
let _predProvUserPinned = false;

function selectPredictionLiveProvider(prov) {
  _selectedPredProvider = (prov === 'binance_prediction') ? 'binance_prediction' : 'polymarket';
  _predProvUserPinned = true;
  renderPredictionCredSettings();
}

function renderPredictionCredSettings() {
  const card = document.getElementById('predCredSettingsCard');
  if (!card) return;
  const cfg = (_settingsSnap && _settingsSnap.config) || {};
  const pc = (_settingsSnap && _settingsSnap.prediction_credentials) || {};
  const sv = (_settingsSnap && _settingsSnap.security_vault)
    || (_lastSecurityStatus && _lastSecurityStatus.vault)
    || (_lastData && _lastData.system && _lastData.system.security_vault)
    || {};
  if (!_predProvUserPinned) {
    const savedProv = String(pc.provider || cfg.prediction_live_provider || 'polymarket').toLowerCase();
    _selectedPredProvider = (savedProv === 'binance_prediction') ? 'binance_prediction' : 'polymarket';
  }
  const isBn = _selectedPredProvider === 'binance_prediction';
  document.getElementById('predProvTabPoly')?.classList.toggle('active', !isBn);
  document.getElementById('predProvTabBinance')?.classList.toggle('active', isBn);
  const polyBox = document.getElementById('predPolyCredBox');
  const bnBox = document.getElementById('predBinanceCredBox');
  if (polyBox) polyBox.style.display = isBn ? 'none' : 'block';
  if (bnBox) bnBox.style.display = isBn ? 'block' : 'none';

  const pkSt = pc.polymarket_private_key || {};
  const funderSt = pc.polymarket_funder_address || {};
  const bnKeySt = pc.binance_api_key || {};
  const bnSecSt = pc.binance_api_secret || {};
  const bnReady = Boolean(bnKeySt.configured && bnSecSt.configured);
  const polyReady = Boolean(pkSt.configured);

  const statusPill = document.getElementById('predCredStatusPill');
  if (statusPill) {
    const trackReady = isBn ? bnReady : polyReady;
    statusPill.className = 'pill ' + (trackReady ? 'pill-gain' : 'pill-warn');
    if (isBn) {
      statusPill.textContent = bnReady
        ? loc('币安预测轨 · API 已就绪', 'Binance Prediction · API Ready')
        : loc('币安预测轨 · 待配置币安 API', 'Binance Prediction · API Missing');
    } else {
      statusPill.textContent = polyReady
        ? loc('Polymarket 轨 · 私钥已加密托管', 'Polymarket · Key Encrypted')
        : loc('Polymarket 轨 · 待录入私钥', 'Polymarket · Key Required');
    }
  }

  const vaultEnrolled = Boolean(sv.enrolled);
  const vaultSealed = vaultEnrolled && sv.sealed !== false;
  const inputLocked = vaultEnrolled && vaultSealed;
  const hintEl = document.getElementById('predPolyVaultHint');
  if (hintEl) {
    if (vaultSealed) {
      hintEl.innerHTML = `<div class="vault-banner-guide" style="margin-bottom:10px;">
        <div style="font-weight:700;margin-bottom:3px;">${loc('安全金库当前已封存：请先解封后再录入或更新 Polygon 私钥', 'Security Vault Sealed: Unseal Vault Before Editing Polygon Key')}</div>
        <div style="margin-top:6px;"><button type="button" class="btn apple-btn-sm" onclick="openSettingsDrawer('security-vault')">${loc('前往解封安全金库', 'Go to Unseal Vault')}</button></div>
      </div>`;
    } else {
      hintEl.replaceChildren();
    }
  }

  const pkPill = document.getElementById('predPolyKeyPill');
  if (pkPill) {
    pkPill.className = 'pill ' + (polyReady ? 'pill-gain' : 'pill-mute');
    pkPill.textContent = polyReady
      ? loc(`已加密保存 (${pkSt.masked || '****'})`, `Encrypted (${pkSt.masked || '****'})`)
      : loc('未录入', 'Not Saved');
  }
  const fPill = document.getElementById('predPolyFunderPill');
  if (fPill) {
    fPill.className = 'pill ' + (funderSt.configured ? 'pill-gain' : 'pill-mute');
    fPill.textContent = funderSt.configured
      ? loc(`已保存 (${funderSt.masked || '****'})`, `Saved (${funderSt.masked || '****'})`)
      : loc('未设置 (EOA)', 'Optional (EOA)');
  }

  const pkInp = document.getElementById('cfgPolyPrivateKey');
  if (pkInp) {
    pkInp.disabled = inputLocked;
    pkInp.placeholder = inputLocked
      ? loc('请先解封安全金库后再录入 Polygon 私钥', 'Unseal Security Vault first to enter Polygon private key')
      : (polyReady
        ? loc('留空保持已存私钥不变；粘贴新私钥覆盖', 'Leave blank to keep stored key; paste new key to overwrite')
        : loc('粘贴 64 位十六进制 Polygon 私钥（0x...，加密存入 PrismVault）', 'Paste 64-hex Polygon private key (0x..., stored in PrismVault)'));
  }
  const clearBtn = document.getElementById('btnClearPolyKey');
  if (clearBtn) clearBtn.style.display = polyReady ? 'inline-flex' : 'none';

  const bnPill = document.getElementById('predBinanceApiPill');
  if (bnPill) {
    bnPill.className = 'pill ' + (bnReady ? 'pill-gain' : 'pill-warn');
    bnPill.textContent = bnReady
      ? loc(`币安 API 已托管 (${bnKeySt.masked || '****'})`, `Binance API Hosted (${bnKeySt.masked || '****'})`)
      : loc('尚未配置币安 API', 'Binance API Not Configured');
  }
  const goBnBtn = document.getElementById('btnGoBinanceVenue');
  if (goBnBtn) goBnBtn.style.display = bnReady ? 'none' : 'inline-flex';
}

async function savePredictionCredSettings() {
  const pkVal = String(document.getElementById('cfgPolyPrivateKey')?.value || '').trim();
  const funderVal = String(document.getElementById('cfgPolyFunderAddr')?.value || '').trim();
  if (pkVal) {
    const cleanHex = pkVal.startsWith('0x') || pkVal.startsWith('0X') ? pkVal.slice(2) : pkVal;
    if (!/^[0-9a-fA-F]{64}$/.test(cleanHex)) {
      setFeedback('predCredFeedback', false, loc('Polygon 私钥格式无效：应为 64 位十六进制字符（可选 0x 前缀）。', 'Invalid Polygon private key: expected 64 hexadecimal characters (optional 0x prefix).'));
      return;
    }
  }
  if (funderVal && !/^0x[0-9a-fA-F]{40}$/.test(funderVal)) {
    setFeedback('predCredFeedback', false, loc('代理/资金钱包地址格式无效：应为 0x 开头的 40 位十六进制地址。', 'Invalid proxy/funder address: expected 0x followed by 40 hex characters.'));
    return;
  }
  const secretsPatch = {};
  if (pkVal) secretsPatch.polymarket_private_key = pkVal;
  if (funderVal) secretsPatch.polymarket_funder_address = funderVal;
  const payload = {
    config: { prediction_live_provider: _selectedPredProvider },
    secrets: secretsPatch,
  };
  try {
    const { res, data } = await postJsonApi('/api/settings', payload);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    const pkEl = document.getElementById('cfgPolyPrivateKey');
    const fdEl = document.getElementById('cfgPolyFunderAddr');
    if (pkEl) pkEl.value = '';
    if (fdEl) fdEl.value = '';
    _predProvUserPinned = false;
    populateSettingsDrawer(data.settings);
    const trackName = _selectedPredProvider === 'binance_prediction'
      ? loc('币安 Web3 预测 (SAPI)', 'Binance Web3 Prediction (SAPI)')
      : 'Polymarket CLOB (Polygon)';
    setFeedback('predCredFeedback', true, loc(`预测市场实盘轨道已设为「${trackName}」${pkVal ? '，Polygon 私钥已加密存入本地安全金库' : ''}。`, `Prediction live track set to "${trackName}"${pkVal ? ' and Polygon private key encrypted in PrismVault' : ''}.`));
    if (typeof loadPredictionOverview === 'function') await loadPredictionOverview();
  } catch (err) {
    setFeedback('predCredFeedback', false, localizeBackendText(String(err.message || err)));
  }
}

async function clearPolymarketKey() {
  try {
    const { res, data } = await postJsonApi('/api/settings', {
      clear_secrets: ['polymarket_private_key', 'polymarket_funder_address'],
    });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('清除失败', 'Clear failed'));
    populateSettingsDrawer(data.settings);
    setFeedback('predCredFeedback', true, loc('已从本地安全存储清除 Polymarket 私钥与代理地址。', 'Polymarket private key and proxy address cleared from local vault.'));
    if (typeof loadPredictionOverview === 'function') await loadPredictionOverview();
  } catch (err) {
    setFeedback('predCredFeedback', false, localizeBackendText(String(err.message || err)));
  }
}

async function probeBinancePredictionApi() {
  const btn = document.getElementById('btnProbeBinancePred');
  const box = document.getElementById('binancePredProbeBox');
  if (btn) btn.disabled = true;
  if (box) {
    box.style.display = 'block';
    box.innerHTML = `<div class="muted">${loc('正在执行币安 Web3 预测只读探针（wallet/list · payment-options · market/list，零下单）…', 'Running Binance Web3 Prediction read-only probe (wallet/list, payment-options, market/list; $0)...')}</div>`;
  }
  setFeedback('predCredFeedback', true, '');
  try {
    const { res, data } = await postJsonApi('/api/prediction/binance/probe', {});
    if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
    if (!box) return;
    const wallets = Array.isArray(data.wallets) ? data.wallets : [];
    const pays = Array.isArray(data.payment_options) ? data.payment_options : [];
    const mkts = Array.isArray(data.sample_markets) ? data.sample_markets : [];
    const wTxt = wallets.length
      ? wallets.slice(0, 2).map(w => escapeHtml(w.address_masked || w.chain || 'Wallet')).join(', ')
      : loc('0 个', '0');
    const pTxt = pays.length
      ? pays.slice(0, 3).map(p => `${escapeHtml(p.asset || 'USDT')}: ${escapeHtml(String(p.available || p.balance || '0'))}`).join(' · ')
      : '--';
    const mktRows = mkts.length
      ? `<div class="pred-probe-mkt-list">${mkts.slice(0, 6).map(m => {
          const title = String(m.title || m.market_id || '-');
          const st = String(m.status || m.category || '');
          return `<div class="pred-probe-mkt-item"><span>${escapeHtml(title)}</span><span class="pill pill-mute">${escapeHtml(st || 'LIVE')}</span></div>`;
        }).join('')}</div>`
      : '';
    const diagHtml = data.diagnostic
      ? `<div style="margin-top:6px;color:${data.ok ? 'var(--gain)' : 'var(--warn)'};font-weight:600;">${escapeHtml(localizeBackendText(data.diagnostic))}</div>`
      : '';
    box.innerHTML = `<div class="pred-probe-grid">
      <div class="pred-probe-stat"><div class="pred-probe-stat-k">${loc('预测钱包', 'Wallets')}</div><div class="pred-probe-stat-v">${wallets.length} (${wTxt})</div></div>
      <div class="pred-probe-stat"><div class="pred-probe-stat-k">${loc('可用支付余额', 'Payment Options')}</div><div class="pred-probe-stat-v">${pTxt}</div></div>
      <div class="pred-probe-stat"><div class="pred-probe-stat-k">${loc('活跃预测盘口', 'Active Markets')}</div><div class="pred-probe-stat-v">${Number(data.market_count || mkts.length)}</div></div>
    </div>${mktRows}${diagHtml}`;
    if (data.ok) {
      setFeedback('predCredFeedback', true, loc('币安 Web3 预测只读探针通过：接口与权限连通正常。', 'Binance Web3 Prediction read-only probe passed.'));
    } else {
      setFeedback('predCredFeedback', false, localizeBackendText(data.diagnostic || data.error || loc('探针未通过，请检查币安 API 权限与网络区域。', 'Probe failed — check Binance API permissions and network region.')));
    }
  } catch (err) {
    if (box) box.innerHTML = `<div style="color:var(--loss);">${escapeHtml(localizeBackendText(String(err.message || err)))}</div>`;
    setFeedback('predCredFeedback', false, localizeBackendText(String(err.message || err)));
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function jumpToPolymarketKeySetup(prov = 'polymarket') {
  closeLiveArmModal();
  _selectedPredProvider = (prov === 'binance_prediction') ? 'binance_prediction' : 'polymarket';
  _predProvUserPinned = true;
  await openSettingsDrawer('venue');
  renderPredictionCredSettings();
  const card = document.getElementById('predCredSettingsCard');
  if (card) card.scrollIntoView({ behavior: 'smooth', block: 'center' });
  if (_selectedPredProvider === 'polymarket') {
    setTimeout(() => {
      const inp = document.getElementById('cfgPolyPrivateKey');
      if (inp && !inp.disabled) inp.focus();
    }, 260);
  }
}

async function jumpToBinanceApiSetup() {
  closeLiveArmModal();
  await openSettingsDrawer('venue');
  selectVenueCard('binance');
  document.getElementById('venueCardsGrid')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function collectVenueSecretsFromInputs() {
  const out = {};
  document.querySelectorAll('.venue-sec-input').forEach(inp => {
    const k = inp.getAttribute('data-skey');
    const v = inp.value.trim();
    if (k && v) out[k] = v;
  });
  return out;
}

async function saveVenueSettings() {
  const rawUni = document.getElementById('cfgCryptoUniverse').value;
  const uniList = rawUni.split(/[,，\s]+/).map(x => x.trim().toUpperCase()).filter(Boolean);
  const payload = {
    config: {
      venue: _selectedVenue,
      ibkr_gateway_url: document.getElementById('cfgIbkrGatewayUrl').value.trim(),
      ibkr_verify_ssl: document.getElementById('cfgIbkrVerifySsl').checked,
      venue_base_url: document.getElementById('cfgVenueBaseUrl').value.trim(),
    },
    secrets: collectVenueSecretsFromInputs(),
  };
  if (uniList.length) payload.config.crypto_universe = uniList;
  try {
    const { res, data } = await postJsonApi('/api/settings', payload);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    if (typeof setTabPinnedVenue === 'function') setTabPinnedVenue(_selectedVenue, true);
    _cryptoOmniCache = null;
    _subTabUserPinned = false;
    _poolUserPinned = false;
    populateSettingsDrawer(data.settings);
    setFeedback('venueFeedback', true, loc(`交易渠道已保存为 ${_selectedVenue.toUpperCase()} 并锁定到当前标签页（其他已打开标签页不受影响）。`, `Venue saved & pinned to ${_selectedVenue.toUpperCase()} for this tab (other open tabs remain isolated).`));
    await refresh();
  } catch (err) {
    setFeedback('venueFeedback', false, loc('保存渠道配置失败：', 'Save failed: ') + err.message);
  }
}

function populateKlineSourceSettings(snap) {
  const cfg = (snap && snap.config) || {};
  const ks = (snap && snap.kline_sources) || {};
  const fbEl = document.getElementById('cfgKlineFallbackEnabled');
  if (fbEl) fbEl.checked = cfg.kline_fallback_enabled !== false;

  const fmtOpts = [
    { value: 'auto', label: loc('自动识别 (Auto)', 'Auto-Detect'), badge: loc('推荐', 'Rec'), badgeClass: 'pill-info' },
    { value: 'ohlcv_json', label: loc('标准对象数组 ({t,o,h,l,c,v})', 'Object Array ({t,o,h,l,c,v})') },
    { value: 'binance_array', label: loc('交易所二维数组 ([ts,o,h,l,c,v])', 'Exchange 2D Array ([ts,o,h,l,c,v])') },
    { value: 'tv_udf', label: loc('TradingView UDF 列式', 'TradingView UDF Columns') },
  ];

  pqSelectInit(
    'pqTradfiKlineSource',
    [
      { value: 'auto', label: loc('自动优选（券商实时 → Yahoo）', 'Auto (Broker -> Yahoo)'), badge: loc('默认', 'Default'), badgeClass: 'pill-info' },
      { value: 'schwab', label: loc('嘉信理财 Schwab API', 'Charles Schwab API'), badge: 'Live', badgeClass: 'pill-gain' },
      { value: 'ibkr', label: loc('盈透证券 IBKR Gateway', 'IBKR Gateway') },
      { value: 'alpaca', label: loc('Alpaca Markets API (Paper/Live)', 'Alpaca Markets API (Paper/Live)'), badge: 'Broker' },
      { value: 'tradier', label: loc('Tradier Brokerage API', 'Tradier Brokerage API'), badge: 'Broker' },
      { value: 'yahoo', label: loc('Yahoo Finance v8（免密钥）', 'Yahoo Finance v8 (No Key)') },
      { value: 'twelvedata', label: loc('Twelve Data API', 'Twelve Data API'), badge: 'Key' },
      { value: 'polygon', label: loc('Polygon.io API', 'Polygon.io API'), badge: 'Key' },
      { value: 'custom', label: loc('自定义 HTTP JSON 端点', 'Custom HTTP JSON Endpoint'), badge: 'Custom', badgeClass: 'pill-warn' },
    ],
    cfg.tradfi_kline_source || 'auto',
    () => onKlineSourceSelectChange('tradfi')
  );
  pqSelectInit('pqTradfiKlineCustomFmt', fmtOpts, cfg.tradfi_kline_custom_format || 'auto');

  const tUrl = document.getElementById('cfgTradfiKlineCustomUrl');
  const tAuth = document.getElementById('cfgTradfiKlineCustomAuth');
  const tKey = document.getElementById('cfgTradfiKlineApiKey');
  const tPill = document.getElementById('tradfiKlineKeyPill');
  const tClr = document.getElementById('btnClearTradfiKlineKey');
  if (tUrl) tUrl.value = cfg.tradfi_kline_custom_url || '';
  if (tAuth) tAuth.value = cfg.tradfi_kline_custom_auth_header || 'Authorization';
  if (tKey) tKey.value = '';
  const tk = ks.tradfi_api_key || {};
  if (tPill) {
    tPill.className = 'pill ' + (tk.configured ? 'pill-gain' : 'pill-mute');
    tPill.textContent = tk.configured ? loc(`已托管 (${tk.masked || '****'})`, `Saved (${tk.masked || '****'})`) : loc('未配置', 'Not Set');
  }
  if (tClr) tClr.style.display = tk.configured ? 'inline-flex' : 'none';

  pqSelectInit(
    'pqCryptoKlineSource',
    [
      { value: 'auto', label: loc('自动优选（原所 → 免451镜像 → 映射）', 'Auto (Exchange -> Global -> Mirror)'), badge: loc('默认', 'Default'), badgeClass: 'pill-info' },
      { value: 'binance_futures', label: loc('Binance U 本位永续 (fapi)', 'Binance USD-M Perps (fapi)') },
      { value: 'binance_vision', label: loc('Binance 全球镜像（免 451）', 'Binance Global Mirror (451-Free)'), badge: 'Live', badgeClass: 'pill-gain' },
      { value: 'bybit', label: loc('Bybit V5 永续', 'Bybit V5 Linear Perps') },
      { value: 'okx', label: loc('OKX V5 永续', 'OKX V5 Perpetual Swaps') },
      { value: 'bitget', label: loc('Bitget V2 永续（免 451）', 'Bitget V2 Perps (451-Free)'), badge: 'Live', badgeClass: 'pill-gain' },
      { value: 'gateio', label: loc('Gate.io v4 永续（免 451）', 'Gate.io v4 Perps (451-Free)'), badge: 'Live', badgeClass: 'pill-gain' },
      { value: 'kucoin', label: loc('KuCoin Futures 永续（免 451）', 'KuCoin Futures (451-Free)'), badge: 'Live', badgeClass: 'pill-gain' },
      { value: 'hyperliquid', label: loc('Hyperliquid DEX（链上免封锁）', 'Hyperliquid DEX (On-Chain)'), badge: 'DEX', badgeClass: 'pill-gain' },
      { value: 'custom', label: loc('自定义 HTTP JSON 端点', 'Custom HTTP JSON Endpoint'), badge: 'Custom', badgeClass: 'pill-warn' },
    ],
    cfg.crypto_kline_source || 'auto',
    () => onKlineSourceSelectChange('crypto')
  );
  pqSelectInit('pqCryptoKlineCustomFmt', fmtOpts, cfg.crypto_kline_custom_format || 'auto');

  const cUrl = document.getElementById('cfgCryptoKlineCustomUrl');
  const cAuth = document.getElementById('cfgCryptoKlineCustomAuth');
  const cKey = document.getElementById('cfgCryptoKlineApiKey');
  const cPill = document.getElementById('cryptoKlineKeyPill');
  const cClr = document.getElementById('btnClearCryptoKlineKey');
  if (cUrl) cUrl.value = cfg.crypto_kline_custom_url || '';
  if (cAuth) cAuth.value = cfg.crypto_kline_custom_auth_header || 'Authorization';
  if (cKey) cKey.value = '';
  const ck = ks.crypto_api_key || {};
  if (cPill) {
    cPill.className = 'pill ' + (ck.configured ? 'pill-gain' : 'pill-mute');
    cPill.textContent = ck.configured ? loc(`已托管 (${ck.masked || '****'})`, `Saved (${ck.masked || '****'})`) : loc('未配置', 'Not Set');
  }
  if (cClr) cClr.style.display = ck.configured ? 'inline-flex' : 'none';

  onKlineSourceSelectChange('tradfi');
  onKlineSourceSelectChange('crypto');
}

function onKlineSourceSelectChange(scope) {
  const isT = scope === 'tradfi';
  const customBox = document.getElementById(isT ? 'tradfiKlineCustomBox' : 'cryptoKlineCustomBox');
  const keyBox = document.getElementById(isT ? 'tradfiKlineKeyBox' : 'cryptoKlineKeyBox');
  const val = String(pqSelectGetValue(isT ? 'pqTradfiKlineSource' : 'pqCryptoKlineSource', 'auto')).toLowerCase();
  if (customBox) customBox.style.display = val === 'custom' ? 'block' : 'none';
  if (keyBox) {
    const needKey = val === 'custom' || val === 'twelvedata' || val === 'polygon';
    keyBox.style.display = needKey ? 'block' : 'none';
  }
}

async function openKlineSourceSettings() {
  await openSettingsDrawer('venue');
  setTimeout(() => {
    const card = document.getElementById('klineSourceSettingsCard');
    if (card) card.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, 140);
}

async function saveKlineSourceSettings() {
  const payload = {
    config: {
      kline_fallback_enabled: Boolean(document.getElementById('cfgKlineFallbackEnabled')?.checked ?? true),
      tradfi_kline_source: String(pqSelectGetValue('pqTradfiKlineSource', 'auto')),
      tradfi_kline_custom_url: String(document.getElementById('cfgTradfiKlineCustomUrl')?.value || '').trim(),
      tradfi_kline_custom_format: String(pqSelectGetValue('pqTradfiKlineCustomFmt', 'auto')),
      tradfi_kline_custom_auth_header: String(document.getElementById('cfgTradfiKlineCustomAuth')?.value || 'Authorization').trim() || 'Authorization',
      crypto_kline_source: String(pqSelectGetValue('pqCryptoKlineSource', 'auto')),
      crypto_kline_custom_url: String(document.getElementById('cfgCryptoKlineCustomUrl')?.value || '').trim(),
      crypto_kline_custom_format: String(pqSelectGetValue('pqCryptoKlineCustomFmt', 'auto')),
      crypto_kline_custom_auth_header: String(document.getElementById('cfgCryptoKlineCustomAuth')?.value || 'Authorization').trim() || 'Authorization',
    },
    secrets: {},
  };
  const tk = String(document.getElementById('cfgTradfiKlineApiKey')?.value || '').trim();
  const ck = String(document.getElementById('cfgCryptoKlineApiKey')?.value || '').trim();
  if (tk) payload.secrets.kline_tradfi_api_key = tk;
  if (ck) payload.secrets.kline_crypto_api_key = ck;
  try {
    const { res, data } = await postJsonApi('/api/settings', payload);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    populateSettingsDrawer(data.settings);
    setFeedback('klineSourceFeedback', true, loc('K 线数据源配置已保存并立即切换，正在刷新图表…', 'K-Line data source saved and applied. Refreshing charts...'));
    if (typeof window.refreshKlineChart === 'function') {
      window.refreshKlineChart('tradfi');
      window.refreshKlineChart('crypto');
    }
  } catch (err) {
    setFeedback('klineSourceFeedback', false, loc('保存 K 线数据源失败：', 'Save failed: ') + err.message);
  }
}

async function clearKlineSourceKey(scope) {
  const keyName = scope === 'tradfi' ? 'kline_tradfi_api_key' : 'kline_crypto_api_key';
  try {
    const { res, data } = await postJsonApi('/api/settings', { clear_secrets: [keyName] });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('清除失败', 'Clear failed'));
    populateSettingsDrawer(data.settings);
    setFeedback('klineSourceFeedback', true, loc('已清除对应数据源托管密钥。', 'Saved K-Line API key cleared.'));
  } catch (err) {
    setFeedback('klineSourceFeedback', false, loc('清除密钥失败：', 'Clear failed: ') + err.message);
  }
}

async function testKlineSourceSetting(scope) {
  const isT = scope === 'tradfi';
  const btn = document.getElementById(isT ? 'btnTestTradfiKlineSrc' : 'btnTestCryptoKlineSrc');
  const src = String(pqSelectGetValue(isT ? 'pqTradfiKlineSource' : 'pqCryptoKlineSource', 'auto'));
  const body = {
    market: isT ? 'tradfi' : 'crypto',
    source: src,
    custom_url: String(document.getElementById(isT ? 'cfgTradfiKlineCustomUrl' : 'cfgCryptoKlineCustomUrl')?.value || '').trim(),
    custom_format: String(pqSelectGetValue(isT ? 'pqTradfiKlineCustomFmt' : 'pqCryptoKlineCustomFmt', 'auto')),
    custom_auth_header: String(document.getElementById(isT ? 'cfgTradfiKlineCustomAuth' : 'cfgCryptoKlineCustomAuth')?.value || 'Authorization').trim(),
    api_key: String(document.getElementById(isT ? 'cfgTradfiKlineApiKey' : 'cfgCryptoKlineApiKey')?.value || '').trim(),
    symbol: isT ? 'SPY' : 'BTCUSDT',
    interval: '15m',
  };
  if (btn) btn.disabled = true;
  setFeedback('klineSourceFeedback', true, loc(`正在测试 ${isT ? '美股 (SPY)' : '加密 (BTCUSDT)'} 数据源 [${src}]…`, `Testing ${isT ? 'US Equities (SPY)' : 'Crypto (BTCUSDT)'} source [${src}]...`));
  try {
    const { res, data } = await postJsonApi('/api/test-kline-source', body);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('未拉取到有效 K 线数据', 'No candles returned'));
    const prettySrcMap = {
      schwab_broker_live: 'Schwab Live',
      ibkr_broker_live: 'IBKR Live',
      alpaca_broker_live: 'Alpaca Live',
      tradier_broker_live: 'Tradier Live',
      yahoo_chart_fallback: 'Yahoo Live',
      twelvedata_live: 'Twelve Data',
      polygon_live: 'Polygon Live',
      binance_futures_live: 'Binance Live',
      binance_vision_live: 'Binance Global',
      bybit_futures_live: 'Bybit Live',
      okx_futures_live: 'OKX Live',
      bitget_futures_live: 'Bitget Live',
      gateio_futures_live: 'Gate.io Live',
      kucoin_futures_live: 'KuCoin Live',
      hyperliquid_futures_live: 'Hyperliquid DEX',
      tradfi_perp_mirror: 'Perp Underlying',
      custom_kline_live: 'Custom Live',
    };
    const srcLabel = prettySrcMap[data.source] || data.source || src;
    setFeedback(
      'klineSourceFeedback',
      true,
      loc(
        `连通成功 · ${srcLabel} · ${data.count} 根 K 线 · 最新价 $${data.last_price} · ${data.latency_ms}ms`,
        `Connected · ${srcLabel} · ${data.count} bars · Last $${data.last_price} · ${data.latency_ms}ms`
      )
    );
  } catch (err) {
    setFeedback('klineSourceFeedback', false, loc('测试失败：', 'Test failed: ') + err.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function _commitSaveCryptoOpsSettings(levVal) {
  const payload = {
    config: {
      crypto_risk_profile: pqSelectGetValue('pqCryptoRiskProfile', 'standard'),
      crypto_paper_capital_usd: Number(document.getElementById('cfgCryptoPaperCap').value || 10000),
      futures_live_capital_cap_usd: Number(document.getElementById('cfgFuturesLiveCap').value || 100),
      futures_leverage: levVal,
      futures_allow_high_leverage_sandbox: levVal > 20,
      futures_max_risk_per_trade_pct: Number(document.getElementById('cfgFuturesRiskPct').value || 1.5),
      crypto_maker_only_entry: Boolean(document.getElementById('cfgCryptoMakerOnly').checked),
      crypto_ws_fast_mode: Boolean(document.getElementById('cfgCryptoWsFast')?.checked ?? true),
      crypto_breakeven_r: Number(document.getElementById('cfgCryptoBeR').value || 1.65),
      crypto_trailing_atr_mult: Number(document.getElementById('cfgCryptoTrailAtr').value || 1.8),
    },
  };
  try {
    const { res, data } = await postJsonApi('/api/settings', payload);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    _curFuturesLev = data.settings.config.futures_leverage;
    syncFuturesLevButtons();
    populateSettingsDrawer(data.settings);
    setFeedback('cryptoOpsFeedback', true, loc('加密衍生品风控与 Alpha-X 执行参数已保存并热生效。', 'Derivatives risk & Alpha-X parameters saved.'));
    if (_activeDomain === 'crypto') await loadCryptoOmni();
  } catch (err) {
    setFeedback('cryptoOpsFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

async function saveCryptoOpsSettings() {
  const inp = document.getElementById('cfgFuturesLev');
  const prevLev = Number(_curFuturesLev || 3);
  const levVal = Math.max(1, Math.min(30, Math.round(Number(inp?.value || 3))));
  if (inp) inp.value = String(levVal);
  if (levVal >= 5 && levVal !== prevLev) {
    openLeverageRiskModal(
      levVal,
      () => _commitSaveCryptoOpsSettings(levVal),
      () => {
        if (inp) inp.value = String(prevLev);
      }
    );
    return;
  }
  await _commitSaveCryptoOpsSettings(levVal);
}

async function savePredictionSettings() {
  const _num = (id, fb) => { const el = document.getElementById(id); return el ? Number(el.value || fb) : fb; };
  const _chk = (id, fb) => { const el = document.getElementById(id); return el ? Boolean(el.checked) : fb; };
  const payload = {
    config: {
      prediction_live_provider: pqSelectGetValue('pqPredLiveProvider', 'polymarket'),
      prediction_alpha_mode: pqSelectGetValue('pqPredAlphaMode', 'route_a_multi_alpha'),
      prediction_strategy_profile: pqSelectGetValue('pqPredStrategyProfile', 'sniper_85'),
      prediction_horizon: pqSelectGetValue('pqPredHorizon', 'near_60d'),
      prediction_paper_capital_usd: _num('cfgPredPaperCap', 1000),
      prediction_min_edge_pct: _num('cfgPredMinEdge', 6),
      prediction_kelly_fraction: _num('cfgPredKelly', 0.25),
      prediction_max_stake_usd: _num('cfgPredMaxStake', 50),
      prediction_auto_enabled: _chk('cfgPredAutoEnabled', false),
      prediction_auto_interval_sec: Math.max(1, Math.min(300, Math.round(_num('cfgPredAutoInterval', 1)))),
      prediction_auto_min_edge_pct: _num('cfgPredAutoMinEdge', 5),
      prediction_auto_max_open: Math.max(1, Math.min(50, Math.round(_num('cfgPredAutoMaxOpen', 4)))),
      prediction_daily_loss_cap_pct: _num('cfgPredDailyLossCap', 15),
      prediction_early_tp_prob: _num('cfgPredEarlyTpProb', 0.95),
      prediction_require_clob_l2: _chk('cfgPredRequireClob', true),
      prediction_allow_mid_sl: _chk('cfgPredAllowMidSl', false),
      prediction_risk_free_rate_pct: Math.max(0, Math.min(20, _num('cfgPredRfRate', 4.5))),
      prediction_short_shadow_only: _chk('cfgPredShortShadow', true),
    },
  };
  try {
    const { res, data } = await postJsonApi('/api/settings', payload);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    populateSettingsDrawer(data.settings);
    setFeedback('predCfgFeedback', true, loc('预测市场策略与风控参数已保存并实时生效。', 'Prediction market strategy & risk settings saved.'));
    if (_activeDomain === 'crypto' && _curCryptoSubTab === 'prediction') {
      loadPredictionOverview();
    }
  } catch (err) {
    setFeedback('predCfgFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

async function resetPredictionSettingsDefaults() {
  const payload = {
    config: {
      prediction_live_provider: 'polymarket',
      prediction_alpha_mode: 'route_a_multi_alpha',
      prediction_strategy_profile: 'sniper_85',
      prediction_horizon: 'near_60d',
      prediction_paper_capital_usd: 1000,
      prediction_min_edge_pct: 6.0,
      prediction_kelly_fraction: 0.25,
      prediction_max_stake_usd: 50.0,
      prediction_auto_enabled: false,
      prediction_auto_interval_sec: 1,
      prediction_auto_min_edge_pct: 5.0,
      prediction_auto_max_open: 4,
      prediction_daily_loss_cap_pct: 15.0,
      prediction_early_tp_prob: 0.95,
      prediction_require_clob_l2: true,
      prediction_allow_mid_sl: false,
      prediction_risk_free_rate_pct: 4.5,
      prediction_short_shadow_only: true,
    },
  };
  try {
    const { res, data } = await postJsonApi('/api/settings', payload);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('恢复默认失败', 'Reset failed'));
    populateSettingsDrawer(data.settings);
    setFeedback('predCfgFeedback', true, loc('预测市场全部参数已恢复为推荐安全默认值。', 'Prediction market settings restored to safe defaults.'));
    if (_activeDomain === 'crypto' && _curCryptoSubTab === 'prediction') {
      loadPredictionOverview();
    }
  } catch (err) {
    setFeedback('predCfgFeedback', false, loc('恢复默认失败：', 'Reset failed: ') + err.message);
  }
}

async function testVenueSettings() {
  const btn = document.getElementById('btnTestVenue');
  btn.disabled = true;
  setFeedback('venueFeedback', true, loc(`正在对 ${_selectedVenue.toUpperCase()} 执行只读行情与鉴权探针 ($0 零下单)…`, `Running read-only quote & auth probe on ${_selectedVenue.toUpperCase()} ($0, zero orders)...`));
  try {
    const payload = {
      venue: _selectedVenue,
      config: {
        venue: _selectedVenue,
        ibkr_gateway_url: document.getElementById('cfgIbkrGatewayUrl').value.trim(),
        ibkr_verify_ssl: document.getElementById('cfgIbkrVerifySsl').checked,
        venue_base_url: document.getElementById('cfgVenueBaseUrl').value.trim(),
      },
      secrets: collectVenueSecretsFromInputs(),
    };
    const { data } = await postJsonApi('/api/test-venue', payload, 25000);
    const fbMsg = data.message ? localizeBackendText(data.message) : (data.ok ? loc('渠道连通正常', 'Venue connection verified') : loc('渠道探针未通过', 'Venue probe failed'));
    setFeedback('venueFeedback', Boolean(data.ok), fbMsg);
  } catch (err) {
    setFeedback('venueFeedback', false, loc('渠道测试异常：', 'Venue test error: ') + err.message);
  } finally {
    btn.disabled = false;
  }
}

async function saveWebhookSettings() {
  const events = Array.from(document.querySelectorAll('.wh-ev-cb:checked')).map(cb => cb.value);
  const rawUrl = document.getElementById('cfgWebhookUrl').value.trim();
  const payload = {
    config: {
      webhook_enabled: document.getElementById('cfgWebhookEnabled').checked,
      webhook_events: events,
    },
    secrets: {},
  };
  if (rawUrl) payload.secrets.alert_webhook_url = rawUrl;
  try {
    const { res, data } = await postJsonApi('/api/settings', payload);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    populateSettingsDrawer(data.settings);
    setFeedback('webhookFeedback', true, loc('Webhook 告警配置已加密保存。', 'Webhook alert configuration encrypted & saved.'));
  } catch (err) {
    setFeedback('webhookFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

async function clearWebhookUrl() {
  try {
    const { res, data } = await postJsonApi('/api/settings', { clear_secrets: ['alert_webhook_url'] });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('清除失败', 'Clear failed'));
    populateSettingsDrawer(data.settings);
    setFeedback('webhookFeedback', true, loc('已从本机 DPAPI 密钥库移除 Webhook 地址。', 'Webhook URL removed from local DPAPI vault.'));
  } catch (err) {
    setFeedback('webhookFeedback', false, loc('清除失败：', 'Clear failed: ') + err.message);
  }
}

async function testWebhookAlert() {
  const btn = document.getElementById('btnTestWebhook');
  btn.disabled = true;
  setFeedback('webhookFeedback', true, loc('正在发送 Webhook 测试消息…', 'Sending test webhook notification...'));
  try {
    const { data } = await postJsonApi('/api/test-webhook', {
      webhook_url: document.getElementById('cfgWebhookUrl').value.trim(),
    });
    const fbMsg = data.message ? localizeBackendText(data.message) : (data.ok ? loc('推送成功', 'Delivered') : loc('推送失败', 'Delivery failed'));
    setFeedback('webhookFeedback', Boolean(data.ok), fbMsg);
  } catch (err) {
    setFeedback('webhookFeedback', false, loc('测试失败：', 'Test failed: ') + err.message);
  } finally {
    btn.disabled = false;
  }
}

async function saveEngineSettings() {
  const payload = {
    config: {
      strategy_mode: pqSelectGetValue('pqDefaultStrategy', 'core_index'),
      log_level: pqSelectGetValue('pqLogLevel', 'INFO'),
      journal_retention_days: Number(pqSelectGetValue('pqRetention', '180')),
    },
  };
  try {
    const { res, data } = await postJsonApi('/api/settings', payload);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    populateSettingsDrawer(data.settings);
    setFeedback('engineFeedback', true, loc('诊断参数与默认策略已保存。', 'Diagnostics & default strategy saved.'));
    await refresh();
  } catch (err) {
    setFeedback('engineFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

function exportRuntimeConfigJson() {
  if (!_settingsSnap || !_settingsSnap.config) return;
  const blob = new Blob([JSON.stringify(_settingsSnap.config, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'prismquant-config.json';
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 100);
}

async function saveDeveloperSettings() {
  const payload = {
    config: {
      dashboard_port: Number(document.getElementById('cfgDashPort').value || 8770),
      http_proxy_url: document.getElementById('cfgHttpProxy').value.trim(),
      api_timeout_seconds: Number(document.getElementById('cfgApiTimeout').value || 15),
      api_max_retries: Number(document.getElementById('cfgApiRetries').value ?? 3),
      cli_language: pqSelectGetValue('pqCliLang', 'en'),
      dry_run_orders: document.getElementById('cfgDryRunOrders').checked,
      debug_trace_payloads: document.getElementById('cfgDebugTrace').checked,
    },
  };
  try {
    const { res, data } = await postJsonApi('/api/settings', payload);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    populateSettingsDrawer(data.settings);
    setFeedback('devFeedback', true, loc('开发者底层设置已保存（端口变更需重启看板服务后生效）。', 'Developer settings saved (restart dashboard server if port changed).'));
  } catch (err) {
    setFeedback('devFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

function clearBrowserLocalCache() {
  try {
    ['pq-lang', 'pq-theme', 'pq-ui-mode', 'pq-tz'].forEach(k => localStorage.removeItem(k));
  } catch (_) {}
  setFeedback('devFeedback', true, loc('已清除浏览器本地偏好缓存（刷新后将重新同步服务端 user_config.json）。', 'Cleared browser localStorage cache (re-syncs from user_config.json on reload).'));
}

async function probeLocalApi(endpoint) {
  const metaEl = document.getElementById('apiProbeMeta');
  const outEl = document.getElementById('apiProbeOut');
  if (!metaEl || !outEl) return;
  metaEl.className = 'pill pill-info';
  metaEl.textContent = loc('探测中…', 'PROBING...');
  const t0 = performance.now();
  try {
    const res = await fetch(endpoint, { cache: 'no-store' });
    const raw = await res.text();
    const dtMs = Math.round(performance.now() - t0);
    const kb = (new Blob([raw]).size / 1024).toFixed(1);
    let formatted = raw;
    try { formatted = JSON.stringify(JSON.parse(raw), null, 2); } catch (_) {}
    metaEl.className = 'pill ' + (res.ok ? 'pill-gain' : 'pill-loss');
    metaEl.textContent = `HTTP ${res.status} · ${dtMs}ms · ${kb} KB`;
    outEl.textContent = formatted;
  } catch (err) {
    metaEl.className = 'pill pill-loss';
    metaEl.textContent = 'ERR';
    outEl.textContent = String(err);
  }
}

async function copyApiProbeOutput() {
  const outEl = document.getElementById('apiProbeOut');
  if (!outEl) return;
  try {
    await navigator.clipboard.writeText(outEl.textContent || '');
    setFeedback('devFeedback', true, loc('已复制 API 探针响应至剪贴板。', 'Copied API probe response to clipboard.'));
  } catch (_) {
    setFeedback('devFeedback', false, loc('浏览器拒绝剪贴板写入，请手动选中复制。', 'Clipboard write blocked; please copy manually.'));
  }
}

function formatRawConfigJson() {
  const ed = document.getElementById('rawConfigEditor');
  if (!ed) return;
  try {
    ed.value = JSON.stringify(JSON.parse(ed.value), null, 2);
    setFeedback('devJsonFeedback', true, loc('JSON 语法有效，已格式化。', 'Valid JSON formatted.'));
  } catch (err) {
    setFeedback('devJsonFeedback', false, loc('JSON 语法错误：', 'Invalid JSON: ') + err.message);
  }
}

async function applyRawConfigJson() {
  const ed = document.getElementById('rawConfigEditor');
  if (!ed) return;
  let parsed = null;
  try {
    parsed = JSON.parse(ed.value);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error(loc('根节点必须为 JSON 对象', 'Root value must be a JSON object'));
    }
  } catch (err) {
    setFeedback('devJsonFeedback', false, loc('JSON 解析失败：', 'JSON parse error: ') + err.message);
    return;
  }
  try {
    const { res, data } = await postJsonApi('/api/settings', { config: parsed, replace_overrides: true });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('应用失败', 'Apply failed'));
    populateSettingsDrawer(data.settings, { forceLangFromCfg: true, forceFromCfg: true });
    setFeedback('devJsonFeedback', true, loc('原始配置已通过服务端强校验并热应用保存。', 'Raw JSON validated server-side and applied.'));
    await refresh();
  } catch (err) {
    setFeedback('devJsonFeedback', false, loc('热应用失败：', 'Apply failed: ') + err.message);
  }
}

async function copyRawConfigJson() {
  const ed = document.getElementById('rawConfigEditor');
  if (!ed) return;
  try {
    await navigator.clipboard.writeText(ed.value || '');
    setFeedback('devJsonFeedback', true, loc('已复制原始 JSON 配置。', 'Copied raw config JSON to clipboard.'));
  } catch (_) {
    setFeedback('devJsonFeedback', false, loc('浏览器拒绝剪贴板写入，请手动选中复制。', 'Clipboard write blocked; please copy manually.'));
  }
}

let _eqResizeTimer = null;
window.addEventListener('resize', () => {
  if (_eqResizeTimer) clearTimeout(_eqResizeTimer);
  _eqResizeTimer = setTimeout(() => {
    if (_lastData && _lastData.curves) {
      _lastEqSig = '';
      renderCurves(_lastData.curves);
    }
  }, 120);
});

/* ==================== PrismCore v2 双顶级域隔离与多所衍生品 + Alpha-X 控制器 ==================== */
let _activeVenueId = '';
let _activeDomain = 'tradfi';
let _activeExchangeProfile = null;
let _curCryptoSubTab = 'derivatives';
let _subTabUserPinned = false;
let _curFuturesLev = 3;
let _curFuturesLevMode = 'auto';
let _levUserPinned = false;
let _curCryptoPool = 'crypto_major';
let _poolUserPinned = false;
let _curCryptoTradeScope = 'crypto_major';
let _scopeUserPinned = false;
let _cryptoOmniCache = null;
let _predictionCache = null;

function _activeExchangeLabel() {
  const ep = _activeExchangeProfile || {};
  if (isNonZhLang()) return ep.display_name || (_activeVenueId ? _activeVenueId.toUpperCase() : 'Exchange');
  const cnMap = {
    binance: '币安 Binance', bybit: 'Bybit', okx: 'OKX',
    bitget: 'Bitget', gateio: 'Gate.io', kucoin: '库币 KuCoin', hyperliquid: 'Hyperliquid DEX',
  };
  const raw = cnMap[_activeVenueId] || ep.display_name || (_activeVenueId ? _activeVenueId.toUpperCase() : '交易所');
  return _curLang === 'zh-TW' ? toZhTW(raw) : raw;
}

let _curTradfiView = (() => {
  try {
    const v = sessionStorage.getItem('pq-tradfi-view') || localStorage.getItem('pq-tradfi-view') || 'overview';
    return ['overview', 'signals', 'risk_center', 'research_os', 'trading', 'logs'].includes(v) ? v : 'overview';
  } catch (_) {
    return 'overview';
  }
})();

function switchTradfiView(view, persist) {
  let clean = ['overview', 'signals', 'risk_center', 'research_os', 'trading', 'logs'].includes(view) ? view : 'overview';
  _curTradfiView = clean;
  document.documentElement.dataset.tfView = clean;
  document.querySelectorAll('#tradfiNavSeg button[data-tfview]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.tfview === clean);
  });
  const isRos = clean === 'research_os';
  const isTrading = clean === 'trading';
  const isRisk = clean === 'risk_center';
  const isImmersive = isRos || isTrading || isRisk;
  document.documentElement.dataset.immersive = isImmersive ? '1' : '0';
  const usTop = document.getElementById('partitionUsTop');
  const usBot = document.getElementById('partitionUsBottom');
  const radarWrap = document.getElementById('radarSectionWrap');
  const rosView = document.getElementById('partitionResearchOsView');
  const tradeView = document.getElementById('partitionTradingView');
  const riskView = document.getElementById('partitionRiskCenterView');
  const survivalCard = document.getElementById('survivalDisciplineCard');
  if (usTop) usTop.style.display = isImmersive ? 'none' : 'block';
  if (usBot) usBot.style.display = isImmersive ? 'none' : 'block';
  if (radarWrap) radarWrap.style.display = isImmersive ? 'none' : 'block';
  if (rosView) rosView.style.display = isRos ? 'block' : 'none';
  if (tradeView) tradeView.style.display = isTrading ? 'block' : 'none';
  if (riskView) riskView.style.display = isRisk ? 'block' : 'none';
  if (survivalCard) survivalCard.style.display = isImmersive ? 'none' : '';
  if (typeof pqTriggerViewEnter === 'function') {
    const enterTarget = isRos ? rosView : (isTrading ? tradeView : (isRisk ? riskView : usTop));
    pqTriggerViewEnter(enterTarget);
    if (!isImmersive && usBot) pqTriggerViewEnter(usBot);
  }
  if (!isTrading && typeof window.pauseTradingTerminal === 'function') {
    window.pauseTradingTerminal();
  }
  if (!isRisk && typeof window.pauseRiskCenter === 'function') {
    window.pauseRiskCenter();
  }
  if (persist) {
    try { sessionStorage.setItem('pq-tradfi-view', clean); } catch (_) {}
    try { localStorage.setItem('pq-tradfi-view', clean); } catch (_) {}
    if (typeof window.scrollTo === 'function') {
      window.scrollTo({ top: 0, behavior: 'smooth' });
    }
  }
  if (clean === 'overview' && typeof window.resizeActiveKlineChart === 'function') {
    window.requestAnimationFrame(() => window.resizeActiveKlineChart('tradfi'));
  } else if (isRisk && typeof window.initRiskCenter === 'function') {
    window.initRiskCenter({ scope: 'all' });
  } else if (isTrading && typeof window.initTradingTerminal === 'function') {
    window.initTradingTerminal({ market: 'tradfi', forceMarket: true, venue: _activeVenueId });
  } else if (isRos) {
    if (typeof window.initResearchOs === 'function') {
      window.initResearchOs({ market: 'tradfi' });
    } else {
      const sb = document.getElementById('rosBackendStaleBanner');
      if (sb) {
        sb.style.display = 'flex';
        sb.innerHTML = '<b>检测到本机看板后台仍是旧进程（/static/research_os.js 返回 404）</b>：请重启本机看板进程（<code>prismquant dashboard --open</code>）后按 <code>Ctrl + F5</code> 强刷，所有交互与图表将立刻生效。';
      }
    }
  }
  if (typeof renderGlobalFooter === 'function' && _lastData) {
    renderGlobalFooter(_lastData);
  }
  if (!isImmersive && typeof window.pqFlushDeferredUsRender === 'function') {
    window.pqFlushDeferredUsRender();
  }
}

function applyDomainAndSubTabDom(forceFetch) {
  const isCrypto = _activeDomain === 'crypto';
  const ep = _activeExchangeProfile || {};
  const partSeg = document.getElementById('partitionSeg');
  const tradfiSeg = document.getElementById('tradfiNavSeg');
  const tradfiBadge = document.getElementById('tradfiDomainPill');
  const usTop = document.getElementById('partitionUsTop');
  const usBot = document.getElementById('partitionUsBottom');
  const cyView = document.getElementById('partitionCryptoView');
  const prView = document.getElementById('partitionPredictionView');
  const cyLogsView = document.getElementById('partitionCryptoLogsView');
  const rosView = document.getElementById('partitionResearchOsView');
  const tradeView = document.getElementById('partitionTradingView');
  const riskView = document.getElementById('partitionRiskCenterView');
  const radarWrap = document.getElementById('radarSectionWrap');
  const survivalCard = document.getElementById('survivalDisciplineCard');

  if (partSeg) partSeg.style.display = isCrypto ? 'inline-flex' : 'none';
  if (tradfiSeg) tradfiSeg.style.display = isCrypto ? 'none' : 'inline-flex';
  if (tradfiBadge) tradfiBadge.style.display = 'none';

  if (!isCrypto) {
    document.documentElement.dataset.subtab = 'tradfi';
    if (!['overview', 'signals', 'risk_center', 'research_os', 'trading', 'logs'].includes(_curTradfiView)) _curTradfiView = 'overview';
    document.documentElement.dataset.tfView = _curTradfiView;
    document.querySelectorAll('#tradfiNavSeg button[data-tfview]').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.tfview === _curTradfiView);
    });
    const isRosTf = _curTradfiView === 'research_os';
    const isTradeTf = _curTradfiView === 'trading';
    const isRiskTf = _curTradfiView === 'risk_center';
    const isImmTf = isRosTf || isTradeTf || isRiskTf;
    document.documentElement.dataset.immersive = isImmTf ? '1' : '0';
    if (usTop) usTop.style.display = isImmTf ? 'none' : 'block';
    if (usBot) usBot.style.display = isImmTf ? 'none' : 'block';
    if (cyView) cyView.style.display = 'none';
    if (prView) prView.style.display = 'none';
    if (cyLogsView) cyLogsView.style.display = 'none';
    if (rosView) rosView.style.display = isRosTf ? 'block' : 'none';
    if (tradeView) tradeView.style.display = isTradeTf ? 'block' : 'none';
    if (riskView) riskView.style.display = isRiskTf ? 'block' : 'none';
    if (radarWrap) radarWrap.style.display = isImmTf ? 'none' : 'block';
    if (survivalCard) survivalCard.style.display = isImmTf ? 'none' : '';
    if (!isTradeTf && typeof window.pauseTradingTerminal === 'function') {
      window.pauseTradingTerminal();
    }
    if (!isRiskTf && typeof window.pauseRiskCenter === 'function') {
      window.pauseRiskCenter();
    }
    if (typeof window.syncKlineContextFromDashboard === 'function') {
      const tPos = (_lastData && _lastData.status && _lastData.status.positions) ? Object.keys(_lastData.status.positions) : [];
      window.syncKlineContextFromDashboard({ tradfiVenue: _activeVenueId, tradfiPositions: tPos });
    }
    if (_curTradfiView === 'overview' && typeof window.resizeActiveKlineChart === 'function') {
      window.requestAnimationFrame(() => window.resizeActiveKlineChart('tradfi'));
    } else if (isRiskTf && typeof window.initRiskCenter === 'function') {
      window.initRiskCenter({ scope: 'all' });
    } else if (isTradeTf && typeof window.initTradingTerminal === 'function') {
      window.initTradingTerminal({ market: 'tradfi', forceMarket: true, venue: _activeVenueId });
    } else if (isRosTf && typeof window.initResearchOs === 'function') {
      window.initResearchOs({ market: 'tradfi' });
    }
    if (!isImmTf && typeof window.pqFlushDeferredUsRender === 'function') {
      window.pqFlushDeferredUsRender();
    }
    return;
  }

  // 加密综合平台顶级域：物理隐藏传统金融主视图，顶栏保留 4 枚互斥工作台（行情与交易 / 量化与风控 / 研究台 / 预测市场）
  if (usTop) usTop.style.display = 'none';
  if (usBot) usBot.style.display = 'none';
  const supTradfi = ep.supports_tradfi_perps === true;
  const supAlpha = ep.supports_alpha_pool === true;
  const btnPoolTradfi = document.getElementById('btnPoolTradfi');
  const btnPoolAlpha = document.getElementById('btnPoolAlpha');
  const btnScopeTradfi = document.getElementById('btnScopeTradfi');
  const btnScopeBoth = document.getElementById('btnScopeBoth');
  if (btnPoolTradfi) btnPoolTradfi.style.display = supTradfi ? '' : 'none';
  if (btnPoolAlpha) btnPoolAlpha.style.display = supAlpha ? '' : 'none';
  if (btnScopeTradfi) btnScopeTradfi.style.display = supTradfi ? '' : 'none';
  if (btnScopeBoth) btnScopeBoth.style.display = supTradfi ? '' : 'none';

  // 兼容旧配置中的 tradfi_perps 顶栏值：自动归并至衍生品主台并定位到传统映射观察池
  if (_curCryptoSubTab === 'tradfi_perps') {
    _curCryptoSubTab = 'derivatives';
    if (supTradfi && !_poolUserPinned) _curCryptoPool = 'tradfi_perps';
  }
  if (!_subTabUserPinned && _curCryptoSubTab === 'derivatives') {
    try {
      const savedCv = sessionStorage.getItem('pq-crypto-view') || localStorage.getItem('pq-crypto-view');
      if (['crypto_lab', 'risk_center', 'research_os', 'trading', 'crypto_logs'].includes(savedCv)) _curCryptoSubTab = savedCv;
    } catch (_) {}
  }
  const sub = ['prediction', 'crypto_lab', 'risk_center', 'research_os', 'trading', 'derivatives', 'crypto_logs'].includes(_curCryptoSubTab) ? _curCryptoSubTab : 'derivatives';
  _curCryptoSubTab = sub;

  if (!supTradfi && _curCryptoPool === 'tradfi_perps') _curCryptoPool = 'crypto_major';
  if (!supAlpha && _curCryptoPool === 'binance_alpha') _curCryptoPool = 'crypto_major';
  if (!supTradfi && _curCryptoTradeScope !== 'crypto_major') _curCryptoTradeScope = 'crypto_major';

  document.querySelectorAll('#partitionSeg button').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.subtab === sub);
  });

  const isPred = sub === 'prediction';
  const isRos = sub === 'research_os';
  const isTrading = sub === 'trading';
  const isRisk = sub === 'risk_center';
  const isCyLogs = sub === 'crypto_logs';
  const isImm = isRos || isTrading || isRisk;
  document.documentElement.dataset.subtab = sub;
  document.documentElement.dataset.immersive = isImm ? '1' : '0';
  if (cyView) cyView.style.display = (isPred || isImm || isCyLogs) ? 'none' : 'block';
  if (prView) prView.style.display = isPred ? 'block' : 'none';
  if (cyLogsView) cyLogsView.style.display = isCyLogs ? 'block' : 'none';
  if (rosView) rosView.style.display = isRos ? 'block' : 'none';
  if (tradeView) tradeView.style.display = isTrading ? 'block' : 'none';
  if (riskView) riskView.style.display = isRisk ? 'block' : 'none';
  if (radarWrap) radarWrap.style.display = (isPred || isImm || isCyLogs) ? 'none' : 'block';
  if (survivalCard) survivalCard.style.display = (isPred || isImm || isCyLogs) ? 'none' : '';
  if (typeof pqTriggerViewEnter === 'function') {
    const cTarget = isPred ? prView : (isCyLogs ? cyLogsView : (isRos ? rosView : (isTrading ? tradeView : (isRisk ? riskView : cyView))));
    pqTriggerViewEnter(cTarget);
  }
  if (!isTrading && typeof window.pauseTradingTerminal === 'function') {
    window.pauseTradingTerminal();
  }
  if (!isRisk && typeof window.pauseRiskCenter === 'function') {
    window.pauseRiskCenter();
  }

  syncCryptoPoolButtons();
  syncCryptoScopeButtons();
  syncFuturesLevButtons();
  const cacheVenue = (_cryptoOmniCache && _cryptoOmniCache.venue) || '';
  const needOmni = !isPred && !isImm && (forceFetch || !_cryptoOmniCache || cacheVenue !== _activeVenueId);
  const needPred = isPred && (forceFetch || !_predictionCache);
  if (needOmni) loadCryptoOmni();
  if (needPred) loadPredictionOverview();
  if (isPred) switchPredSection(_curPredSection || 'markets');
  if (isCyLogs) refreshCryptoLogsView();
  if (sub === 'derivatives' && typeof window.syncKlineContextFromDashboard === 'function') {
    const cPos = (_cryptoOmniCache && _cryptoOmniCache.alpha_x && _cryptoOmniCache.alpha_x.positions)
      ? Object.keys(_cryptoOmniCache.alpha_x.positions)
      : [];
    window.syncKlineContextFromDashboard({ cryptoVenue: _activeVenueId, cryptoPositions: cPos });
    if (typeof window.resizeActiveKlineChart === 'function') {
      window.requestAnimationFrame(() => window.resizeActiveKlineChart('crypto'));
    }
  } else if (isRisk && typeof window.initRiskCenter === 'function') {
    window.initRiskCenter({ scope: 'crypto' });
  } else if (isTrading && typeof window.initTradingTerminal === 'function') {
    window.initTradingTerminal({ market: 'crypto', forceMarket: true, venue: _activeVenueId });
  } else if (isRos && typeof window.initResearchOs === 'function') {
    window.initResearchOs({ market: 'crypto' });
  }
  if (typeof renderGlobalFooter === 'function' && _lastData) {
    renderGlobalFooter(_lastData);
  }
}

async function switchCryptoSubTab(subTab, persist) {
  _subTabUserPinned = true;
  const clean = ['prediction', 'crypto_lab', 'risk_center', 'research_os', 'trading', 'derivatives', 'crypto_logs'].includes(subTab) ? subTab : 'derivatives';
  _curCryptoSubTab = clean;
  try { sessionStorage.setItem('pq-crypto-view', clean); } catch (_) {}
  try { localStorage.setItem('pq-crypto-view', clean); } catch (_) {}
  applyDomainAndSubTabDom(true);
  if (persist && typeof window.scrollTo === 'function') {
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }
  if (persist && !['research_os', 'trading', 'risk_center', 'crypto_logs'].includes(clean)) {
    try {
      await postJsonApi('/api/settings', {
        config: {
          crypto_sub_tab: clean === 'prediction' ? 'prediction' : 'derivatives',
          workspace_partition: clean === 'prediction' ? 'prediction' : 'crypto_omni',
        },
      });
    } catch (_e) { /* non-blocking persistence */ }
  }
}

// 键盘数字快捷键 1/2/3/4/5/6/7 极速切换顶栏工作台（输入框或弹窗打开时自动静默）
document.addEventListener('keydown', (ev) => {
  if (ev.ctrlKey || ev.altKey || ev.metaKey) return;
  const tag = String((ev.target && ev.target.tagName) || '').toUpperCase();
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (ev.target && ev.target.isContentEditable)) return;
  if (document.querySelector('.drawer-backdrop.open, .modal-backdrop.open, #autopilotModalBackdrop.open')) return;
  if (_activeDomain === 'crypto') {
    const mapC = { '1': 'derivatives', '2': 'crypto_lab', '3': 'risk_center', '4': 'research_os', '5': 'trading', '6': 'prediction', '7': 'crypto_logs' };
    if (mapC[ev.key]) switchCryptoSubTab(mapC[ev.key], true);
  } else {
    const mapT = { '1': 'overview', '2': 'signals', '3': 'risk_center', '4': 'research_os', '5': 'trading', '6': 'logs' };
    if (mapT[ev.key]) switchTradfiView(mapT[ev.key], true);
  }
});

function syncFuturesLevButtons() {
  document.querySelectorAll('#cryptoLevBar button[data-lev]').forEach(btn => {
    const dv = btn.dataset.lev;
    const isAct = _curFuturesLevMode === 'auto'
      ? dv === 'auto'
      : (dv !== 'auto' && Number(dv) === Number(_curFuturesLev));
    btn.classList.toggle('active', isAct);
  });
}

function syncCryptoScopeButtons() {
  document.querySelectorAll('#cryptoScopeBar button[data-scope]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.scope === _curCryptoTradeScope);
  });
}

function syncCryptoPoolButtons() {
  document.querySelectorAll('#cryptoPoolTabs button').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.pool === _curCryptoPool);
  });
}

async function setCryptoTradeScope(scope) {
  const clean = ['crypto_major', 'tradfi_perps', 'both'].includes(scope) ? scope : 'crypto_major';
  _scopeUserPinned = true;
  _curCryptoTradeScope = clean;
  syncCryptoScopeButtons();
  // 若切到纯传统映射执行池，顺带将下方行情矩阵同步切过去便于一眼查看
  if (clean === 'tradfi_perps' && _curCryptoPool !== 'tradfi_perps') {
    _curCryptoPool = 'tradfi_perps';
    _poolUserPinned = true;
    syncCryptoPoolButtons();
  } else if (clean === 'crypto_major' && _curCryptoPool === 'tradfi_perps') {
    _curCryptoPool = 'crypto_major';
    _poolUserPinned = true;
    syncCryptoPoolButtons();
  }
  try {
    await postJsonApi('/api/settings', { config: { crypto_trade_scope: clean } });
    loadCryptoOmni();
  } catch (_e) {}
}

let _pendingHighLevConfirm = null;
let _pendingHighLevCancel = null;

function openLeverageRiskModal(lev, onConfirm, onCancel) {
  const clamped = Math.max(5, Math.min(30, Math.round(Number(lev) || 5)));
  _pendingHighLevConfirm = typeof onConfirm === 'function' ? onConfirm : null;
  _pendingHighLevCancel = typeof onCancel === 'function' ? onCancel : null;
  const liqMajor = Math.max(0.2, ((1.0 / clamped) - 0.004 - 0.0005) * 100.0);
  const liqAlt = Math.max(0.2, ((1.0 / clamped) - 0.005 - 0.0005) * 100.0);
  const maxStopAlt = liqAlt / 2.2;
  const severityBadge = clamped >= 20
    ? loc('极危档位', 'EXTREME RISK')
    : (clamped >= 10 ? loc('高危档位', 'HIGH RISK') : loc('警戒档位', 'ELEVATED RISK'));

  const titleEl = document.getElementById('levRiskModalTitle');
  if (titleEl) {
    titleEl.textContent = loc(
      `确认启用 ${clamped}× 固定逐仓杠杆（${severityBadge}）`,
      `Confirm Fixed ${clamped}x Isolated Leverage (${severityBadge})`
    );
  }
  const sumEl = document.getElementById('levRiskMathSummary');
  if (sumEl) {
    sumEl.innerHTML = loc(
      `<div>• <b>目标固定倍率</b>：<span style="color:var(--loss);font-weight:700;">${clamped}× 逐仓 ISOLATED</span></div>` +
      `<div>• <b>理论强平距离</b>：BTC/ETH 约 <b>${liqMajor.toFixed(2)}%</b> · 山寨/标准约 <b>${liqAlt.toFixed(2)}%</b></div>` +
      `<div>• <b>满足 2.2× 强平缓冲的最大止损距</b>：仅 <b>${maxStopAlt.toFixed(2)}%</b>（超过将触发风控自动降杠或面临插针强平）</div>`,
      `<div>• <b>Target Fixed Leverage</b>: <span style="color:var(--loss);font-weight:700;">${clamped}x ISOLATED</span></div>` +
      `<div>• <b>Est. Liquidation Distance</b>: BTC/ETH ~<b>${liqMajor.toFixed(2)}%</b> · Standard/Alt ~<b>${liqAlt.toFixed(2)}%</b></div>` +
      `<div>• <b>Max Stop Distance for 2.2x Buffer</b>: <b>${maxStopAlt.toFixed(2)}%</b> (wider stops risk forced deleverage or wick liquidation)</div>`
    );
  }
  const bd = document.getElementById('levRiskConfirmBackdrop');
  if (bd) {
    bd.classList.add('open');
    const cancelBtn = document.getElementById('btnCancelHighLev');
    if (cancelBtn) setTimeout(() => cancelBtn.focus(), 30);
  }
}

function closeLeverageRiskModal() {
  const bd = document.getElementById('levRiskConfirmBackdrop');
  if (bd) bd.classList.remove('open');
  const cancelCb = _pendingHighLevCancel;
  _pendingHighLevConfirm = null;
  _pendingHighLevCancel = null;
  if (typeof cancelCb === 'function') cancelCb();
}

async function confirmHighLeverageAction() {
  const bd = document.getElementById('levRiskConfirmBackdrop');
  if (bd) bd.classList.remove('open');
  const confirmCb = _pendingHighLevConfirm;
  _pendingHighLevConfirm = null;
  _pendingHighLevCancel = null;
  if (typeof confirmCb === 'function') await confirmCb();
}

async function _applyFixedFuturesLeverage(clamped) {
  _levUserPinned = true;
  _curFuturesLevMode = 'fixed';
  _curFuturesLev = clamped;
  syncFuturesLevButtons();
  const payload = {
    crypto_leverage_mode: 'fixed',
    futures_leverage: clamped,
    futures_allow_high_leverage_sandbox: clamped > 20,
  };
  try {
    await postJsonApi('/api/settings', { config: payload });
    loadCryptoOmni();
  } catch (_e) {}
}

async function setFuturesLeverage(lev) {
  if (String(lev) === 'auto') {
    _levUserPinned = true;
    _curFuturesLevMode = 'auto';
    syncFuturesLevButtons();
    try {
      await postJsonApi('/api/settings', {
        config: {
          crypto_leverage_mode: 'auto',
          futures_allow_high_leverage_sandbox: false,
        },
      });
      loadCryptoOmni();
    } catch (_e) {}
    return;
  }
  const clamped = Math.max(1, Math.min(30, Math.round(Number(lev) || 3)));
  if (clamped >= 5) {
    openLeverageRiskModal(
      clamped,
      () => _applyFixedFuturesLeverage(clamped),
      () => syncFuturesLevButtons()
    );
    return;
  }
  await _applyFixedFuturesLeverage(clamped);
}

const _cryptoOmniPoolCache = {};
let _cryptoPoolSwitchSeq = 0;
let _lastRenderedCryptoPoolKey = '';
const _CRYPTO_SCAN_STALE_MS = 180 * 1000;

function _cryptoPoolCacheKey(venue, pool) {
  return `${String(venue || _activeVenueId || 'binance').toLowerCase()}:${String(pool || _curCryptoPool || 'crypto_major').toLowerCase()}`;
}

function _cryptoPoolDisplayName(pool) {
  const p = String(pool || 'crypto_major').toLowerCase();
  if (p === 'tradfi_perps') return loc('传统资产映射永续', 'TradFi Mapped Perps');
  if (p === 'binance_alpha') return loc('链上 Alpha 观察池', 'On-Chain Alpha Watchlist');
  return loc('永续主流合约', 'Major Perpetuals');
}

function _isCryptoScanStale(scan) {
  if (!scan || !Array.isArray(scan.rows) || scan.rows.length === 0) return true;
  if (scan.supported === false) return false;
  const ts = Date.parse(String(scan.generated_utc || ''));
  if (!Number.isFinite(ts)) return true;
  return (Date.now() - ts) > _CRYPTO_SCAN_STALE_MS;
}

function _setCryptoPoolTabLoading(pool, isLoading) {
  document.querySelectorAll('#cryptoPoolTabs button').forEach(btn => {
    const match = Boolean(isLoading) && btn.dataset.pool === pool;
    btn.classList.toggle('is-loading', match);
    btn.setAttribute('aria-busy', match ? 'true' : 'false');
  });
}

function _showCryptoMatrixLoading(pool, titleText, subText) {
  const scanBox = document.getElementById('cryptoScanBox');
  if (!scanBox) return;
  const label = titleText || loc(`正在切换至 ${_cryptoPoolDisplayName(pool)}…`, `Switching to ${_cryptoPoolDisplayName(pool)}...`);
  const sub = subText || loc('正在读取衍生品微观结构快照与评分矩阵', 'Loading derivatives microstructure snapshot & scoring matrix');
  const existingTable = scanBox.querySelector('.table-box');
  if (existingTable) {
    let veil = scanBox.querySelector('.pq-matrix-loading-veil');
    if (!veil) {
      veil = document.createElement('div');
      veil.className = 'pq-matrix-loading-veil';
      veil.setAttribute('role', 'status');
      veil.setAttribute('aria-live', 'polite');
      scanBox.appendChild(veil);
    }
    veil.innerHTML = `
      <div class="pq-matrix-loading-pill">
        <span class="pq-prism-spinner" aria-hidden="true">
          <span class="pq-ps-outer"></span>
          <span class="pq-ps-inner"></span>
          <span class="pq-ps-core"></span>
        </span>
        <div class="pq-matrix-loading-copy">
          <div class="pq-matrix-loading-title">${escapeHtml(label)}</div>
          <div class="pq-matrix-loading-sub">${escapeHtml(sub)}</div>
        </div>
      </div>`;
    scanBox.classList.add('is-loading-veil');
  } else if (typeof pqSetLoading === 'function') {
    pqSetLoading(scanBox, label, sub);
    scanBox.classList.remove('empty');
  } else {
    scanBox.innerHTML = `<div class="empty">${escapeHtml(label)}</div>`;
  }
}

function _clearCryptoMatrixLoading() {
  const scanBox = document.getElementById('cryptoScanBox');
  if (!scanBox) return;
  scanBox.classList.remove('is-loading-veil');
  const veil = scanBox.querySelector('.pq-matrix-loading-veil');
  if (veil) veil.remove();
}

async function switchCryptoPool(pool) {
  const cleanPool = String(pool || 'crypto_major').trim().toLowerCase();
  const venue = String(_activeVenueId || 'binance').trim().toLowerCase();
  const key = _cryptoPoolCacheKey(venue, cleanPool);
  const seq = ++_cryptoPoolSwitchSeq;

  _poolUserPinned = true;
  _curCryptoPool = cleanPool;
  syncCryptoPoolButtons();
  _setCryptoPoolTabLoading(cleanPool, true);

  const meta = document.getElementById('cryptoScanMeta');
  const poolLabel = _cryptoPoolDisplayName(cleanPool);

  // 第 1 级：命中客户端内存缓存则 0ms 瞬切渲染，不加阻塞遮罩
  const memCached = _cryptoOmniPoolCache[key];
  if (memCached && memCached.ok) {
    _cryptoOmniCache = memCached;
    renderCryptoOmni(memCached);
  } else {
    _showCryptoMatrixLoading(
      cleanPool,
      loc(`正在切换至 ${poolLabel}…`, `Switching to ${poolLabel}...`),
      loc('优先秒读本机已落盘快照，无需等待全网轮询', 'Loading local disk snapshot first for instant switch')
    );
    if (meta) meta.textContent = loc(`正在加载 ${poolLabel} 矩阵快照…`, `Loading ${poolLabel} matrix snapshot...`);
  }

  // 第 2 级：~10ms 极速读取本机最新落盘快照（/api/crypto/omni）
  const snap = await loadCryptoOmni({ venue, pool: cleanPool, seq });
  if (seq !== _cryptoPoolSwitchSeq) return;

  const scan = snap && snap.scan ? snap.scan : null;
  const hasRows = Boolean(scan && (scan.supported === false || (Array.isArray(scan.rows) && scan.rows.length > 0)));

  if (hasRows) {
    _clearCryptoMatrixLoading();
    if (_isCryptoScanStale(scan)) {
      // 快照已秒出但略旧：不遮挡表格，仅在标签与状态条轻提示并后台静默保鲜
      if (meta) {
        meta.textContent = loc(
          `${_activeExchangeLabel()} · ${poolLabel} · 正在后台静默同步最新报价…`,
          `${_activeExchangeLabel()} · ${poolLabel} · Syncing latest quotes in background...`
        );
      }
      await scanCryptoOmni(false, { pool: cleanPool, venue, seq, silent: true });
    } else {
      _setCryptoPoolTabLoading(cleanPool, false);
    }
    return;
  }

  // 第 3 级：首次访问该池尚无本地落盘快照，保持清晰加载提示执行实时扫描
  _showCryptoMatrixLoading(
    cleanPool,
    loc(`正在拉取 ${poolLabel} 实时行情矩阵…`, `Fetching live ${poolLabel} matrix...`),
    loc('首次切换需从交易所接口采集资金费率、持仓量与微观结构指标', 'First load collects funding, OI & microstructure from exchange API')
  );
  await scanCryptoOmni(false, { pool: cleanPool, venue, seq, silent: false });
}

async function loadCryptoOmni(opts) {
  const o = opts && typeof opts === 'object' ? opts : {};
  const targetVenue = String(o.venue || _activeVenueId || '').trim().toLowerCase();
  const targetPool = String(o.pool || _curCryptoPool || 'crypto_major').trim().toLowerCase();
  const reqSeq = typeof o.seq === 'number' ? o.seq : null;
  try {
    const qs = new URLSearchParams();
    if (targetVenue) qs.set('venue', targetVenue);
    if (targetPool) qs.set('pool', targetPool);
    const res = await fetch('/api/crypto/omni?' + qs.toString(), { cache: 'no-store' });
    const d = await readJsonSafe(res);
    if (res.ok && d && d.ok) {
      const respVenue = String(d.venue || targetVenue || _activeVenueId || 'binance').toLowerCase();
      const respPool = String((d.scan && d.scan.pool_mode) || targetPool || 'crypto_major').toLowerCase();
      _cryptoOmniPoolCache[_cryptoPoolCacheKey(respVenue, respPool)] = d;
      // 防竞态：若用户在请求飞行期间已切换去别的池子或交易所，仅写缓存不覆盖当前视图
      if (reqSeq !== null && reqSeq !== _cryptoPoolSwitchSeq) return d;
      if (targetPool !== String(_curCryptoPool || 'crypto_major').toLowerCase()) return d;
      if (targetVenue && _activeVenueId && targetVenue !== String(_activeVenueId).toLowerCase()) return d;
      _cryptoOmniCache = d;
      if (d.exchange_profile) _activeExchangeProfile = d.exchange_profile;
      renderCryptoOmni(d);
      return d;
    }
  } catch (_e) {}
  return null;
}

async function scanCryptoOmni(useLlm, opts) {
  const o = opts && typeof opts === 'object' ? opts : {};
  const targetVenue = String(o.venue || _activeVenueId || '').trim().toLowerCase();
  const targetPool = String(o.pool || _curCryptoPool || 'crypto_major').trim().toLowerCase();
  const reqSeq = typeof o.seq === 'number' ? o.seq : _cryptoPoolSwitchSeq;
  const silent = Boolean(o.silent);
  const meta = document.getElementById('cryptoScanMeta');
  const exName = _activeExchangeLabel();
  const poolLabel = _cryptoPoolDisplayName(targetPool);

  _setCryptoPoolTabLoading(targetPool, true);
  if (!silent) {
    _showCryptoMatrixLoading(
      targetPool,
      loc(`正在刷新 ${poolLabel} 实时行情矩阵…`, `Refreshing live ${poolLabel} matrix...`),
      loc(`正在连接 ${exName} 衍生品接口采集最新费率、持仓量与 CVD`, `Fetching latest funding, OI & CVD from ${exName}`)
    );
    if (meta) meta.textContent = loc(`正在从 ${exName} 衍生品接口抓取 ${poolLabel} 矩阵…`, `Fetching live ${exName} ${poolLabel} matrix...`);
  }
  try {
    const { res, data: d } = await postJsonApi('/api/crypto/scan', {
      venue: targetVenue || undefined,
      pool_mode: targetPool,
      use_llm: Boolean(useLlm),
      limit: 12,
    });
    if (!res.ok || !d.ok) throw new Error(d.error || 'Scan failed');
    await loadCryptoOmni({ venue: targetVenue, pool: targetPool, seq: reqSeq });
  } catch (err) {
    if (reqSeq === _cryptoPoolSwitchSeq && targetPool === String(_curCryptoPool || '').toLowerCase()) {
      _clearCryptoMatrixLoading();
      if (meta) meta.textContent = loc('扫描失败：', 'Scan failed: ') + err.message;
    }
  } finally {
    if (reqSeq === _cryptoPoolSwitchSeq && targetPool === String(_curCryptoPool || '').toLowerCase()) {
      _clearCryptoMatrixLoading();
      _setCryptoPoolTabLoading(targetPool, false);
    }
  }
}

async function stepCryptoPaper(action) {
  const meta = document.getElementById('cryptoScanMeta');
  const capInput = document.getElementById('cryptoPaperCapInput');
  const reqBody = {
    action: action || 'step',
    venue: _activeVenueId || undefined,
    trade_scope: _curCryptoTradeScope,
    leverage_mode: _curFuturesLevMode,
    leverage: _curFuturesLevMode === 'auto' ? 'auto' : _curFuturesLev,
  };
  if (action === 'reset' && capInput) {
    const parsedCap = Number(capInput.value);
    if (!Number.isFinite(parsedCap) || parsedCap < 20 || parsedCap > 1000000) {
      if (meta) meta.textContent = loc('初始本金需在 $20 ~ $1,000,000 之间', 'Initial capital must be between $20 and $1,000,000');
      return;
    }
    reqBody.capital_usd = Math.round(parsedCap * 100) / 100;
  }
  if (meta) meta.textContent = action === 'reset'
    ? loc(`正在按 ${fmtUsd(reqBody.capital_usd || 10000)} 重置当前交易所 Alpha-X 模拟账户…`, `Resetting Alpha-X paper account to ${fmtUsd(reqBody.capital_usd || 10000)}...`)
    : loc('正在执行 Alpha-X 多周期特征分析与体制撮合…', 'Running Alpha-X multi-timeframe regime cycle...');
  try {
    const { res, data: d } = await postJsonApi('/api/crypto/alpha-x/step', reqBody);
    if (!res.ok || !d.ok) throw new Error(d.error || 'Alpha-X cycle failed');
    await loadCryptoOmni();
    if (meta) {
      if (action === 'reset') {
        meta.textContent = loc(`Alpha-X 模拟账户已重置为 ${fmtUsd(d.capital_usd || reqBody.capital_usd || 10000)}`, `Alpha-X paper account reset to ${fmtUsd(d.capital_usd || reqBody.capital_usd || 10000)}`);
      } else {
        const nEv = (d.step_events || []).length + (d.opened || []).length;
        const nPos = Object.keys(((d.state || {}).positions) || {}).length;
        meta.textContent = loc(`Alpha-X 周期完成 · 触发动作 ${nEv} · 活跃持仓 ${nPos}`, `Alpha-X cycle complete · ${nEv} actions · ${nPos} open`);
      }
    }
  } catch (err) {
    if (meta) meta.textContent = String(err.message || err);
  }
}

async function runLeverageAudit() {
  const box = document.getElementById('levAuditBox');
  if (box) box.innerHTML = `<div class="empty">${loc('正在执行杠杆压力测试与尾部破产概率蒙特卡洛仿真…', 'Running leverage stress & tail-ruin Monte Carlo simulation...')}</div>`;
  try {
    const { res, data: d } = await postJsonApi('/api/crypto/leverage-audit', {
      symbol: 'BTCUSDT',
      venue: _activeVenueId || undefined,
    });
    if (!res.ok || !d.ok) throw new Error(d.error || loc('压力测试计算失败', 'Stress audit failed'));
    await loadCryptoOmni();
  } catch (err) {
    if (box) box.innerHTML = `<div class="empty loss">${escapeHtml(String((err && err.message) || err))}</div>`;
  }
}

function renderCryptoOmni(d) {
  const cfg = d.config || {};
  const ep = d.exchange_profile || _activeExchangeProfile || {};
  const scan = d.scan || null;
  const ax = d.alpha_x || null;
  const attr = d.attribution || null;
  const lg = d.futures_ledger || {};
  const audit = d.leverage_audit || null;

  const exName = _activeExchangeLabel();
  const headingEl = document.getElementById('cryptoEngineHeading');
  if (headingEl) headingEl.textContent = `${exName} · ${loc('衍生品与多空执行引擎', 'Derivatives & Long/Short Engine')}`;
  const apiPill = document.getElementById('cryptoApiLabelPill');
  if (apiPill) apiPill.textContent = `${ep.perp_api_label || 'Perp API'} · ISOLATED`;
  const uniTitle = document.getElementById('kpiFutUniverseTitle');
  if (uniTitle) uniTitle.textContent = `${exName} ${loc('在线合约覆盖', 'Active Contracts')}`;

  const lev = Number(cfg.futures_leverage || _curFuturesLev || 3);
  const levMode = String(cfg.crypto_leverage_mode || _curFuturesLevMode || 'auto').toLowerCase();
  const tradeScope = String(cfg.crypto_trade_scope || _curCryptoTradeScope || 'crypto_major').toLowerCase();
  if (!_levUserPinned) {
    _curFuturesLevMode = levMode === 'fixed' ? 'fixed' : 'auto';
    _curFuturesLev = lev;
    syncFuturesLevButtons();
  }
  if (!_scopeUserPinned) {
    _curCryptoTradeScope = tradeScope;
    syncCryptoScopeButtons();
  }
  const capUsd = Number(cfg.futures_live_capital_cap_usd || 100);
  const maxRisk = Number(cfg.futures_max_risk_per_trade_pct || 1.5);
  const makerOn = cfg.crypto_maker_only_entry !== false;
  const beR = Number(cfg.crypto_breakeven_r || 1.65);
  const isMicro = cfg.crypto_risk_profile === 'micro_challenge' || cfg.crypto_risk_profile === 'aggressive';
  const autoLevCap = cfg.futures_allow_high_leverage_sandbox ? 30 : (isMicro ? 10 : 5);
  const scopeLabel = tradeScope === 'tradfi_perps'
    ? loc('仅传统映射', 'TradFi Only')
    : (tradeScope === 'both'
      ? loc('加密+传统联合', 'Crypto + TradFi')
      : loc('仅加密主流', 'Crypto Major'));

  // WebSocket 秒级实时流遥测徽标更新
  const wsEl = document.getElementById('wsRealtimePill');
  const wsSt = (d.ws_realtime && d.ws_realtime.status) || null;
  if (wsEl) {
    if (_activeDomain === 'crypto' && cfg.crypto_ws_fast_mode !== false) {
      wsEl.style.display = 'inline-flex';
      if (wsSt && wsSt.connected) {
        const latStr = typeof wsSt.avg_latency_ms === 'number' ? ` · ${Math.round(wsSt.avg_latency_ms)}ms` : '';
        wsEl.className = 'pill pill-gain';
        wsEl.textContent = loc(`WS 实时流${latStr} · 1s 盯市`, `WS Live${latStr} · 1s Tick`);
      } else {
        wsEl.className = 'pill pill-info';
        wsEl.textContent = loc('WS 实时流连接中 · 1s 盯市', 'WS Connecting · 1s Tick');
      }
    } else {
      wsEl.style.display = 'none';
    }
  }

  // 风控约束矩阵（单行紧凑机构级表述，杜绝折行）
  const lockStrip = document.getElementById('cryptoLockStrip');
  if (lockStrip) {
    const ctaCap = Number((ax && ax.cta_meta && ax.cta_meta.cta_hard_leverage_cap) || d.cta_hard_leverage_cap || 3);
    const sandboxOn = Boolean(cfg.futures_allow_high_leverage_sandbox);
    const levPillText = !sandboxOn
      ? (levMode === 'auto'
        ? loc(`Auto ≤${Math.min(autoLevCap, ctaCap)}× · CTA硬顶 ${ctaCap}×`, `Auto ≤${Math.min(autoLevCap, ctaCap)}x · CTA ${ctaCap}x Cap`)
        : loc(`固定 ${Math.min(lev, ctaCap)}× · CTA硬顶 ${ctaCap}×`, `Fixed ${Math.min(lev, ctaCap)}x · CTA ${ctaCap}x Cap`))
      : (levMode === 'auto'
        ? loc(`Auto ≤${autoLevCap}x · 沙盒30x`, `Auto ≤${autoLevCap}x · Sandbox 30x`)
        : loc(`固定 ${lev}x · 沙盒30x`, `Fixed ${lev}x · Sandbox 30x`));
    const items = [
      `<span class="pill pill-turbo">${scopeLabel}</span>`,
      `<span class="pill pill-gain">${loc('逐仓 ISOLATED', 'ISOLATED')}</span>`,
      `<span class="pill pill-info">${levPillText}</span>`,
      `<span class="pill pill-gain">${loc('标记价硬止损', 'Mark-Price Stop')}</span>`,
      `<span class="pill pill-info">${loc(`单笔风险 ≤${maxRisk}%`, `Risk ≤${maxRisk}%`)}</span>`,
      `<span class="pill ${makerOn ? 'pill-gain' : 'pill-mute'}">${makerOn ? loc('Maker 0.02%', 'Maker 0.02%') : loc('Taker 0.05%', 'Taker 0.05%')}</span>`,
      `<span class="pill pill-info">${loc(`${beR.toFixed(1)}R 保本`, `${beR.toFixed(1)}R BE`)}</span>`,
      `<span class="pill pill-warn">${loc(`实盘上限 $${capUsd.toFixed(0)}`, `Live Cap $${capUsd.toFixed(0)}`)}</span>`,
    ];
    if (ax && ax.pulse_kernel) {
      const pk = ax.pulse_kernel;
      const activeSyms = Array.isArray(pk.shield_active_symbols) ? pk.shield_active_symbols : [];
      const lead = pk.lead_plan || {};
      const carryPct = Number(lead.funding_carry_budget_pct || 0);
      const shieldCls = activeSyms.length > 0 ? 'pill-warn' : 'pill-gain';
      const shieldZh = activeSyms.length > 0 ? `退让(${activeSyms.length})` : '绿灯';
      const shieldEn = activeSyms.length > 0 ? `Shield(${activeSyms.length})` : 'Clear';
      items.push(
        `<span class="pill ${shieldCls}">${loc(`护盾:${shieldZh} · Carry ${carryPct.toFixed(0)}%`, `Shield:${shieldEn} · Carry ${carryPct.toFixed(0)}%`)}</span>`
      );
    }
    lockStrip.innerHTML = `<b style="margin-right:2px;white-space:nowrap;">${loc('风控矩阵：', 'Risk:')}</b>` + items.join('');
  }

  // KPI 卡片：展示自研 Alpha-X 独立合约模拟账户净值与归因
  const useAx = Boolean(ax && typeof ax.equity_usd === 'number');
  const eqUsd = useAx ? Number(ax.equity_usd) : Number(lg.equity_usd ?? cfg.crypto_paper_capital_usd ?? 10000);
  const initCap = useAx ? Number(ax.initial_capital_usd || cfg.crypto_paper_capital_usd || 10000) : Number(lg.initial_capital_usd || 10000);
  const capInputEl = document.getElementById('cryptoPaperCapInput');
  if (capInputEl) capInputEl.title = loc('自定义加密模拟盘初始本金 ($20 - $1,000,000)', 'Custom paper initial capital ($20 - $1,000,000)');
  if (capInputEl && document.activeElement !== capInputEl) {
    capInputEl.value = String(Math.round(Number(cfg.crypto_paper_capital_usd || initCap || 10000)));
  }
  const cashUsd = useAx ? Number(ax.available_balance_usd ?? ax.wallet_balance_usd ?? 0) : Number(lg.available_balance_usd || 0);
  const cyclesRun = useAx ? Number(ax.cycles_run || 0) : 0;
  const retPct = initCap > 0 ? ((eqUsd / initCap) - 1.0) * 100.0 : 0;
  const upnl = useAx ? Number(ax.unrealized_pnl_usd || 0) : Number(lg.unrealized_pnl_usd || 0);
  const rpnl = useAx ? Number(ax.realized_pnl_usd || 0) : Number(lg.realized_pnl_usd || 0);
  const feesUsd = useAx ? Number(ax.fees_paid_usd || 0) : Number(lg.fees_paid_usd || 0);
  const axPositions = useAx ? (ax.positions || {}) : (lg.positions || {});
  if (typeof ingestCryptoEventsForNotif === 'function') {
    ingestCryptoEventsForNotif({
      venue: String((cfg && cfg.venue) || 'BINANCE').toUpperCase(),
      positions: axPositions,
      closed_trades: useAx ? (ax.closed_trades || []) : [],
      fills: Array.isArray(lg.fills) ? lg.fills : [],
    });
  }
  const posKeys = Object.keys(axPositions);
  let cryptoPosCnt = 0;
  let tradfiPosCnt = 0;
  for (const pk of posKeys) {
    if ((axPositions[pk] || {}).asset_class === 'TRADFI_PERP') tradfiPosCnt += 1;
    else cryptoPosCnt += 1;
  }
  const closedCnt = useAx ? Number((attr && attr.closed_trades_count) ?? (ax.closed_trades || []).length) : (lg.fills || []).length;

  document.getElementById('futMarginModePill').textContent = levMode === 'auto'
    ? loc(`ISOLATED 自适应≤${autoLevCap}x · ${isMicro ? 'AGG' : 'STD'}`, `ISOLATED Auto≤${autoLevCap}x · ${isMicro ? 'AGG' : 'STD'}`)
    : `ISOLATED ${lev}x · ${isMicro ? 'AGG' : 'STD'}`;
  document.getElementById('futEquityVal').textContent = fmtUsd(eqUsd);
  document.getElementById('futAvailFoot').textContent = loc(
    `初始本金 ${fmtUsd(initCap)} · 可用 ${fmtUsd(cashUsd)} · ${scopeLabel.replace('执行池：', '')}`,
    `Init ${fmtUsd(initCap)} · Avail ${fmtUsd(cashUsd)} · ${scopeLabel.replace('Exec Pool: ', '')}`
  );

  const upEl = document.getElementById('futUpnlVal');
  upEl.textContent = `${fmtSignedUsd(upnl)} (${retPct >= 0 ? '+' : ''}${retPct.toFixed(2)}%)`;
  upEl.className = 'kpi-num ' + pnlClass(upnl !== 0 ? upnl : retPct);
  const posBreakdown = posKeys.length > 0
    ? loc(`${posKeys.length} 持仓 (${cryptoPosCnt}加密/${tradfiPosCnt}传统)`, `${posKeys.length} pos (${cryptoPosCnt}C/${tradfiPosCnt}T)`)
    : `0 ${loc('持仓', 'pos')}`;
  document.getElementById('futPosCountPill').textContent = posBreakdown;
  document.getElementById('futRealizedFoot').textContent = loc(
    `已实现盈亏 ${fmtSignedUsd(rpnl)} · 闭环笔数 ${closedCnt}`,
    `Realized ${fmtSignedUsd(rpnl)} · ${closedCnt} closed`
  );

  const attrClosed = Number((attr && attr.closed_trades_count) || 0);
  const winRateTxt = attrClosed > 0 ? `${Number(attr.win_rate_pct || 0).toFixed(1)}%` : '-';
  document.getElementById('futFeeNetVal').textContent = `${fmtUsd(feesUsd)} / ${winRateTxt}`;
  document.getElementById('futLiqCountPill').textContent = makerOn ? loc('Maker 优先', 'Maker-First') : `${lg.liquidations_count || 0} liq`;
  document.getElementById('futCapGateFoot').textContent = attrClosed > 0
    ? loc(`盈亏比 ${Number(attr.payoff_ratio || 0).toFixed(2)} · 费率占比 ${Number(attr.fee_drag_pct_of_capital || 0).toFixed(2)}%`, `Payoff ${Number(attr.payoff_ratio || 0).toFixed(2)} · Fee ${Number(attr.fee_drag_pct_of_capital || 0).toFixed(2)}%`)
    : loc(`回撤熔断 ${Number(cfg.crypto_live_max_dd_stop_pct || 20).toFixed(0)}% · 实盘上限 ${fmtUsd(capUsd)}`, `Max DD Stop ${Number(cfg.crypto_live_max_dd_stop_pct || 20).toFixed(0)}% · Live Cap ${fmtUsd(capUsd)}`);

  const ms = (scan && scan.market_stats) || {};
  const btcOpt = (scan && scan.btc_options_iv) || null;
  document.getElementById('futIvPill').textContent = (btcOpt && btcOpt.atm_iv_pct) ? `BTC IV ${btcOpt.atm_iv_pct}%` : (ep.supports_options_iv ? 'IV -' : 'Perp Only');
  if (ms.total_active_contracts) {
    const eqPart = ms.tradfi_equity_perps_count
      ? loc(` + ${ms.tradfi_equity_perps_count} 传统映射`, ` + ${ms.tradfi_equity_perps_count} TradFi`)
      : '';
    document.getElementById('futUniverseCounts').textContent = loc(
      `${ms.crypto_perps_count || ms.total_active_contracts} 加密永续${eqPart}`,
      `${ms.crypto_perps_count || ms.total_active_contracts} Crypto Perps${eqPart}`
    );
    document.getElementById('futUniverseSub').textContent = loc(
      `总计 ${ms.total_active_contracts} 个活跃合约 · ${ep.perp_api_label || exName}`,
      `${ms.total_active_contracts} active contracts · ${ep.perp_api_label || exName}`
    );
  } else {
    document.getElementById('futUniverseCounts').textContent = loc('待刷新行情矩阵', 'Refresh Matrix');
    document.getElementById('futUniverseSub').textContent = ep.perp_api_label || exName;
  }

  // 行情评分矩阵（支持交易所能力差异提示）
  const scanBox = document.getElementById('cryptoScanBox');
  const meta = document.getElementById('cryptoScanMeta');
  const renderedPoolKey = `${String(d.venue || _activeVenueId || 'binance').toLowerCase()}:${String((scan && scan.pool_mode) || _curCryptoPool || 'crypto_major').toLowerCase()}`;
  const poolChanged = renderedPoolKey !== _lastRenderedCryptoPoolKey;
  _clearCryptoMatrixLoading();
  if (scan && scan.supported === false) {
    if (meta) meta.textContent = `${exName} · ${scan.pool_mode}`;
    pqSetHtml(scanBox, `<div class="empty">${escapeHtml(localizeBackendText(scan.notice || loc('当前交易所不支持此资产子池。', 'Selected pool is not supported on this exchange.')))}</div>`);
    scanBox.classList.add('empty');
  } else if (scan && Array.isArray(scan.rows) && scan.rows.length > 0) {
    if (meta) meta.textContent = `${exName} · ${loc('更新 ', 'Updated ')}${fmtBjTime(scan.generated_utc)} · ${scan.pool_mode}`;
    const isAlpha = scan.pool_mode === 'binance_alpha';
    if (isAlpha) {
      let ah = `<div class="table-box" data-scroll-id="crypto-scan-alpha"><table><thead><tr>
        <th>${loc('Alpha 代币', 'Alpha Token')}</th><th>${loc('公链', 'Chain')}</th>
        <th class="num">${loc('现价', 'Price')}</th><th class="num">24h %</th>
        <th class="num">${loc('24h 成交额', '24h Vol')}</th><th class="num">${loc('池流动性', 'Liquidity')}</th>
        <th class="num">${loc('换手/流比', 'Turnover')}</th><th class="ctr">${loc('标签', 'Tag')}</th>
      </tr></thead><tbody>`;
      for (const r of scan.rows) {
        const chg = Number(r.change_24h_pct || 0);
        ah += `<tr>
          <td><b>${escapeHtml(r.symbol)}</b> <span class="muted">${escapeHtml(r.name || '')}</span></td>
          <td><span class="pill pill-mute">${escapeHtml(r.chain_name || '-')}</span></td>
          <td class="num">$${fmtNum(r.price_usd, 6)}</td>
          <td class="num ${chg >= 0 ? 'gain' : 'loss'}">${chg >= 0 ? '+' : ''}${chg.toFixed(2)}%</td>
          <td class="num">${fmtUsd(r.volume_24h_usd)}</td>
          <td class="num muted">${fmtUsd(r.liquidity_usd)}</td>
          <td class="num">${fmtNum(r.turnover_to_liq, 2)}x</td>
          <td class="ctr"><span class="pill pill-warn">${escapeHtml(r.signal || 'SPOT_WATCH')}</span></td>
        </tr>`;
      }
      ah += '</tbody></table></div>';
      pqSetHtml(scanBox, ah);
      scanBox.classList.remove('empty');
    } else {
      let sh = `<div class="table-box" data-scroll-id="crypto-scan-perp"><table><thead><tr>
        <th>${loc('合约标的', 'Contract')}</th><th class="ctr">${loc('资产类别', 'Asset Class')}</th>
        <th class="num">${loc('标记价 / 基差', 'Mark / Basis')}</th>
        <th class="num">${loc('8h / 年化费率', '8h / Ann Fund')}</th>
        <th class="ctr">${loc('持仓量象限', 'OI Regime')}</th>
        <th class="num">15m CVD</th>
        <th class="num">${loc('综合得分', 'Score')}</th>
        <th class="ctr">${loc('信号 / 建议倍数', 'Signal / Lev')}</th>
        <th>${loc('微观结构依据', 'Microstructure Rationale')}</th>
      </tr></thead><tbody>`;
      for (const r of scan.rows) {
        const sc = Number(r.direction_score || 0);
        const sig = String(r.signal || 'HOLD');
        const sigCls = sig === 'LONG' ? 'pill-gain' : (sig === 'SHORT' ? 'pill-loss' : (sig === 'CARRY_ARB' ? 'pill-info' : (sig === 'VETO' ? 'pill-loss' : 'pill-mute')));
        const annF = Number(r.annualized_funding_pct || 0);
        const fCls = annF >= 25 ? 'warn-c' : (annF <= -10 ? 'gain' : 'muted');
        const cvd = Number(r.taker_ratio || 1);
        const cvdCls = cvd >= 1.08 ? 'gain' : (cvd <= 0.92 ? 'loss' : 'muted');
        const clsTag = r.asset_class === 'TRADFI_PERP' ? `<span class="pill pill-info">${loc('传统映射', 'TradFi')}</span>` : `<span class="pill pill-mute">${loc('加密永续', 'Perp')}</span>`;
        const symUpper = escapeHtml(String(r.symbol || '').toUpperCase());
        sh += `<tr>
          <td><b>${escapeHtml(r.symbol)}</b> <span class="muted" style="font-size:11px;">${escapeHtml(isNonZhLang() ? '' : (r.cn_name || ''))}</span></td>
          <td class="ctr">${clsTag}</td>
          <td class="num" data-rt-cmark="${symUpper}">$${fmtNum(r.mark_price, 4)} <span class="muted" style="font-size:11px;">${Number(r.basis_bps || 0).toFixed(1)}bp</span></td>
          <td class="num ${fCls}">${Number(r.funding_rate_pct || 0).toFixed(4)}% <span style="font-size:11px;">(${annF >= 0 ? '+' : ''}${annF.toFixed(1)}%)</span></td>
          <td class="ctr"><span class="pill pill-mute">${escapeHtml(r.oi_quadrant || '-')}</span></td>
          <td class="num ${cvdCls}" style="font-weight:600">${cvd.toFixed(2)}</td>
          <td class="num ${sc >= 22 ? 'gain' : (sc <= -22 ? 'loss' : '')}" style="font-weight:700">${sc >= 0 ? '+' : ''}${sc.toFixed(1)}</td>
          <td class="ctr"><span class="pill ${sigCls}">${escapeHtml(sig)}</span> <span class="muted" style="font-size:11px;">${r.recommended_leverage || 3}x</span></td>
          <td class="sig-reason" title="${escapeHtml(localizeBackendText(r.rationale || ''))}">${escapeHtml(localizeBackendText(r.rationale || '-'))}</td>
        </tr>`;
      }
      sh += '</tbody></table></div>';
      pqSetHtml(scanBox, sh);
      scanBox.classList.remove('empty');
    }
  } else {
    pqSetHtml(scanBox, `<div class="empty">${t('empty_crypto_scan')}</div>`);
    scanBox.classList.add('empty');
  }
  _lastRenderedCryptoPoolKey = renderedPoolKey;
  if (poolChanged && scanBox) {
    scanBox.classList.remove('is-matrix-enter');
    void scanBox.offsetWidth;
    scanBox.classList.add('is-matrix-enter');
  }

  // Alpha-X 持仓与 MFE/MAE 归因
  const fPosBox = document.getElementById('futPositionsBox');
  const attrBox = document.getElementById('alphaAttrBox');
  document.getElementById('futFillsBadge').textContent = `${useAx ? cyclesRun : (lg.fills || []).length} ${loc(useAx ? '周期' : '成交', useAx ? 'cycles' : 'fills')}`;
  if (posKeys.length > 0) {
    let ph = `<div class="table-box"><table><thead><tr>
      <th>${loc('合约 / 体制', 'Contract / Regime')}</th>
      <th class="ctr">${loc('方向与杠杆', 'Side & Lev')}</th>
      <th class="num">${loc('名义仓位 / 保证金', 'Notional / Margin')}</th>
      <th class="num">${loc('入场 / 标记价', 'Entry / Mark')}</th>
      <th class="num">${loc('强平价', 'Liq Price')}</th>
      <th class="num">${loc('止损 / 止盈状态', 'Stop / Exit State')}</th>
      <th class="num">${loc('浮盈亏 (MFE / MAE)', 'uPnL (MFE / MAE)')}</th>
    </tr></thead><tbody>`;
    for (const sym of posKeys) {
      const p = axPositions[sym];
      const up = Number(p.unrealized_pnl_usd || 0);
      const roe = Number(p.roe_pct || (p.isolated_margin_usd ? (up / p.isolated_margin_usd * 100) : 0));
      const regTag = p.regime ? `<div class="muted" style="font-size:10.5px;">${escapeHtml(p.regime)}</div>` : '';
      const stopPx = p.stop_price ?? p.server_stop_price;
      const tpPx = p.tp1_price ?? p.take_profit_price;
      const stateTag = p.partial_tp_taken
        ? `<span class="pill pill-gain">${loc('已部分锁利·追踪中', 'Scaled·Trailing')}</span>`
        : (p.breakeven_armed ? `<span class="pill pill-info">${loc('已提保本', 'BE Armed')}</span>` : '');
      const mfeMae = (typeof p.mfe_r === 'number')
        ? `<div class="muted" style="font-size:10.5px;">MFE ${p.mfe_r.toFixed(2)}R / MAE ${Number(p.mae_r || 0).toFixed(2)}R</div>`
        : '';
      const symKey = escapeHtml(String(sym).toUpperCase());
      const posAssetBadge = p.asset_class === 'TRADFI_PERP'
        ? `<span class="pill pill-info" style="font-size:10px;padding:0 5px;margin-left:5px;">${loc('传统映射', 'TradFi')}</span>`
        : `<span class="pill pill-mute" style="font-size:10px;padding:0 5px;margin-left:5px;">${loc('加密永续', 'Crypto')}</span>`;
      const posLevTag = p.leverage_mode === 'auto' ? `${escapeHtml(p.leverage)}x Auto` : `${escapeHtml(p.leverage)}x ISO`;
      ph += `<tr>
        <td><b>${escapeHtml(sym)}</b>${posAssetBadge}${regTag}</td>
        <td class="ctr"><span class="pill ${p.side === 'LONG' ? 'pill-gain' : 'pill-loss'}">${escapeHtml(p.side)} ${posLevTag}</span></td>
        <td class="num" data-rt-cpos-not="${symKey}">${fmtUsd(p.notional_usd)} <span class="muted">(${fmtUsd(p.isolated_margin_usd)})</span></td>
        <td class="num" data-rt-cpos-px="${symKey}">${fmtNum(p.entry_price, 4)} / <b>${fmtNum(p.mark_price, 4)}</b></td>
        <td class="num loss" style="font-weight:600">${fmtNum(p.liquidation_price, 4)}</td>
        <td class="num warn-c">${fmtNum(stopPx, 4)} / ${tpPx ? fmtNum(tpPx, 4) : '-'} ${stateTag}</td>
        <td class="num ${pnlClass(up)}" data-rt-cpos-pnl="${symKey}" style="font-weight:700">${fmtSignedUsd(up)} (${roe >= 0 ? '+' : ''}${roe.toFixed(1)}%)${mfeMae}</td>
      </tr>`;
    }
    ph += '</tbody></table></div>';
    pqSetHtml(fPosBox, ph);
    fPosBox.classList.remove('empty');
  } else {
    pqSetHtml(fPosBox, `<div class="empty">${t('empty_fut_pos')}</div>`);
  }

  if (attrBox) {
    if (attr && (attrClosed > 0 || (attr.tuning_notes && attr.tuning_notes.length > 0))) {
      attrBox.style.display = 'flex';
      const noteTxt = (attr.tuning_notes || [])[0] || '';
      attrBox.innerHTML = `
        <div>${loc(
          `Alpha-X 归因：闭环 ${attrClosed} 笔 · 胜率 ${Number(attr.win_rate_pct || 0).toFixed(1)}% · 盈亏比 ${Number(attr.payoff_ratio || 0).toFixed(2)} · 均 MFE ${Number(attr.avg_mfe_r || 0).toFixed(2)}R / 均 MAE ${Number(attr.avg_mae_r || 0).toFixed(2)}R`,
          `Alpha-X Attribution: ${attrClosed} closed · Win ${Number(attr.win_rate_pct || 0).toFixed(1)}% · Payoff ${Number(attr.payoff_ratio || 0).toFixed(2)} · Avg MFE ${Number(attr.avg_mfe_r || 0).toFixed(2)}R / MAE ${Number(attr.avg_mae_r || 0).toFixed(2)}R`
        )}</div>
        <div class="muted">${escapeHtml(localizeBackendText(noteTxt))}</div>`;
    } else {
      attrBox.style.display = 'none';
    }
  }

  // 杠杆压力测试矩阵（专业机构术语）
  const levBox = document.getElementById('levAuditBox');
  if (audit && Array.isArray(audit.tiers)) {
    let lh = `<div class="table-box lev-audit-wrap"><table class="lev-audit-table"><thead><tr>
      <th>${loc('杠杆倍数', 'Leverage')}</th>
      <th class="num">${loc('单次波动强平距离', 'Liq Distance')}</th>
      <th class="num">${loc('双边名义费率磨损', 'RT Fee Drag')}</th>
      <th class="num">${loc('尾部破产概率', 'Tail Ruin Prob')}</th>
      <th class="num">${loc('中位净值回报', 'Median Return')}</th>
      <th class="num">${loc('平均最大回撤', 'Avg Max DD')}</th>
      <th class="ctr">${loc('风控门禁状态', 'Risk Gate')}</th>
    </tr></thead><tbody>`;
    for (const tier of audit.tiers) {
      const ok = Boolean(tier.allowed_in_prismquant);
      const ruin = Number(tier.ruin_probability_pct || 0);
      const medRet = Number(tier.median_return_pct || 0);
      const verdictMap = {
        RECOMMENDED_CORE: `<span class="pill pill-gain">${loc('核心推荐', 'Recommended')}</span>`,
        CONTROLLED_SWING: `<span class="pill pill-info">${loc('波段受控', 'Controlled')}</span>`,
        SANDBOX_MAX_CAP: `<span class="pill pill-warn">${loc('沙盒上限', 'Sandbox Cap')}</span>`,
        MATHEMATICAL_RUIN_BLOCKED: `<span class="pill pill-loss">${loc('超限拦截', 'Restricted')}</span>`,
      };
      lh += `<tr>
        <td><b>${tier.leverage}x</b></td>
        <td class="num ${tier.isolated_liq_dist_pct < 2.0 ? 'loss' : ''}">${Number(tier.isolated_liq_dist_pct).toFixed(2)}%</td>
        <td class="num ${tier.full_margin_roundtrip_fee_pct >= 5.0 ? 'loss' : 'muted'}">${Number(tier.full_margin_roundtrip_fee_pct).toFixed(2)}%</td>
        <td class="num ${ruin >= 50 ? 'loss' : (ruin > 5 ? 'warn-c' : 'gain')}" style="font-weight:700">${ruin.toFixed(1)}%</td>
        <td class="num ${medRet >= 0 ? 'gain' : 'loss'}" style="font-weight:600">${medRet >= 0 ? '+' : ''}${medRet.toFixed(1)}%</td>
        <td class="num muted">${Number(tier.avg_max_drawdown_pct).toFixed(1)}%</td>
        <td class="ctr">${verdictMap[tier.verdict] || (ok ? 'OK' : 'RESTRICTED')}</td>
      </tr>`;
    }
    lh += `</tbody></table></div><div class="card-foot"><div>${escapeHtml(localizeBackendText(audit.key_takeaway || ''))}</div></div>`;
    pqSetHtml(levBox, lh);
    levBox.classList.remove('empty');
  }
}

function fmtCompactUsd(val) {
  const n = Number(val || 0);
  if (!Number.isFinite(n)) return '$0';
  const abs = Math.abs(n);
  if (abs >= 1e9) return '$' + (n / 1e9).toFixed(2) + 'B';
  if (abs >= 1e6) return '$' + (n / 1e6).toFixed(2) + 'M';
  if (abs >= 1e3) return '$' + (n / 1e3).toFixed(1) + 'K';
  return '$' + n.toFixed(0);
}

function renderExecCommandBar(sys) {
  const bar = document.getElementById('execCmdBar');
  const pill = document.getElementById('execModePill');
  const desc = document.getElementById('execModeDesc');
  const btnLive = document.getElementById('btnToggleLiveAuto');
  const btnView = document.getElementById('btnToggleSimpleView');
  const wsEl = document.getElementById('wsRealtimePill');
  if (!bar || !pill || !desc || !btnLive) return;

  const isLive = Boolean(sys.live_auto_trade_enabled) && sys.execution_mode === 'live';
  const isCrypto = sys.active_domain === 'crypto';
  const capUsd = Number(isCrypto ? (sys.futures_live_capital_cap_usd ?? 100) : (sys.live_tradfi_capital_cap_usd ?? 100));
  bar.classList.toggle('mode-live', isLive);
  if (isLive) {
    pill.className = 'pill pill-loss';
    pill.textContent = loc('实盘自动下单 · 已激活', 'LIVE AUTO-TRADE · ARMED');
    desc.textContent = loc(
      `真实资金模式 (${String(sys.venue || '').toUpperCase()}) · 硬上限 $${capUsd.toFixed(0)} · 策略解锁=${sys.live_unlock_all_strategies ? '全部已注册' : '默认'} · 随时点 KILL 急停`,
      `Real funds (${String(sys.venue || '').toUpperCase()}) · Cap $${capUsd.toFixed(0)} · Click KILL anytime to halt`
    );
    btnLive.className = 'btn btn-primary';
    btnLive.textContent = loc('切回模拟盘 (安全)', 'Revert to Paper');
  } else {
    pill.className = 'pill pill-info';
    pill.textContent = loc('模拟盘 · 虚拟资金', 'PAPER · Virtual Funds');
    desc.textContent = loc(
      `当前仅执行虚拟撮合，绝不触碰真实账户（实盘预设上限 $${capUsd.toFixed(0)}）`,
      `Simulated execution only; real funds untouched (Preset live cap $${capUsd.toFixed(0)})`
    );
    btnLive.className = 'btn';
    btnLive.textContent = loc('开启实盘自动下单', 'Enable Live Auto-Trade');
  }
  if (btnView) {
    const curMode = document.documentElement.getAttribute('data-ui-mode') || 'dev';
    btnView.textContent = curMode === 'beginner'
      ? loc('切至专业全量视图', 'Switch to Pro View')
      : loc('切至极简新手视图', 'Switch to Simple View');
  }
  if (wsEl && !isCrypto) {
    const tr = (_lastData && _lastData.tradfi_realtime && _lastData.tradfi_realtime.status) || null;
    _updateRealtimeBadge('tradfi', tr);
  }
}

function toggleSimpleProView() {
  const curMode = document.documentElement.getAttribute('data-ui-mode') || 'dev';
  const next = curMode === 'beginner' ? 'dev' : 'beginner';
  setUiMode(next, true);
  if (_lastData && _lastData.system) renderExecCommandBar(_lastData.system);
}

function toggleQuickGuide() {
  const card = document.getElementById('quickGuideCard');
  if (!card) return;
  card.style.display = (card.style.display === 'none' || !card.style.display) ? 'block' : 'none';
}

async function toggleUnlockAllStrategies() {
  const checked = Boolean(document.getElementById('cfgUnlockAllStrat')?.checked);
  try {
    const { res, data } = await postJsonApi('/api/settings', { config: { live_unlock_all_strategies: checked } });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    populateSettingsDrawer(data.settings);
    setFeedback(
      'strategyFeedback',
      true,
      checked
        ? loc('已解锁全部已注册策略允许接入实盘通道（仍受资金硬上限与硬止损保护）。', 'Unlocked all registered strategies for live execution (still guarded by capital caps & hard stops).')
        : loc('已恢复默认策略实盘分级保护。', 'Restored default strategy live-gate protection.')
    );
    await refresh();
  } catch (err) {
    setFeedback('strategyFeedback', false, loc('更新失败：', 'Update failed: ') + err.message);
  }
}

async function onToggleLiveAutoClick() {
  const sys = (_lastData && _lastData.system) || {};
  const isLive = Boolean(sys.live_auto_trade_enabled) && sys.execution_mode === 'live';
  if (isLive) {
    try {
      const { res, data } = await postJsonApi('/api/execution-mode', { mode: 'paper' });
      if (!res.ok || !data.ok) throw new Error(data.error || 'Failed');
      await refresh();
    } catch (err) {
      alert(String(err.message || err));
    }
    return;
  }
  openLiveArmModal();
}

const _EYE_OPEN_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>';
const _EYE_OFF_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/></svg>';

function toggleSecretVisibility(inputId, btn) {
  const inp = document.getElementById(inputId);
  if (!inp) return;
  const show = inp.type === 'password';
  inp.type = show ? 'text' : 'password';
  if (btn) btn.innerHTML = show ? _EYE_OFF_SVG : _EYE_OPEN_SVG;
}

function toggleQaMask(inputId, btn) {
  const inp = document.getElementById(inputId);
  if (!inp) return;
  const masked = inp.classList.toggle('qa-masked');
  if (btn) btn.innerHTML = masked ? _EYE_OFF_SVG : _EYE_OPEN_SVG;
}

function openKillConfirmModal() {
  const sv = (_lastSecurityStatus && _lastSecurityStatus.security_vault)
    || (_lastData && _lastData.system && _lastData.system.security_vault)
    || {};
  const enrolled = Boolean(sv.enrolled);
  const warnEl = document.getElementById('kcModalWarn');
  const b3El = document.getElementById('kcBullet3');
  const b4El = document.getElementById('kcBullet4');
  const btnEl = document.getElementById('btnConfirmKillNow');

  if (warnEl) {
    const k = enrolled ? 'kc_modal_warn' : 'kc_modal_warn_plain';
    warnEl.setAttribute('data-i18n', k);
    warnEl.textContent = t(k);
  }
  if (b3El) {
    b3El.style.display = enrolled ? '' : 'none';
  }
  if (b4El) {
    const k4 = enrolled ? 'kc_bullet_4' : 'kc_bullet_4_plain';
    b4El.setAttribute('data-i18n', k4);
    b4El.textContent = t(k4);
  }
  if (btnEl) {
    const kb = enrolled ? 'kc_btn_confirm' : 'kc_btn_confirm_plain';
    btnEl.setAttribute('data-i18n', kb);
    btnEl.textContent = t(kb);
  }
  document.getElementById('killConfirmModalBackdrop')?.classList.add('open');
}

function closeKillConfirmModal() {
  document.getElementById('killConfirmModalBackdrop')?.classList.remove('open');
}

async function confirmExecuteKill() {
  const btn = document.getElementById('btnConfirmKillNow');
  if (btn) btn.disabled = true;
  try {
    await toggleKill('/api/kill');
    closeKillConfirmModal();
    await loadSecurityVaultStatus();
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderVaultBadge(sys) {
  const btn = document.getElementById('btnVaultBadge');
  const pill = document.getElementById('vaultBadgePill');
  if (!pill) return;
  const sv = (sys && sys.security_vault) || {};
  let i18nKey = 'vault_badge_unset';
  let stateCls = 'state-unset';
  if (!sv.enrolled) {
    i18nKey = 'vault_badge_unset';
    stateCls = 'state-unset';
  } else if (sv.emergency_locked) {
    i18nKey = 'vault_badge_locked';
    stateCls = 'state-locked';
  } else if (sv.sealed !== false) {
    i18nKey = 'vault_badge_sealed';
    stateCls = 'state-sealed';
  } else {
    i18nKey = 'vault_badge_unsealed';
    stateCls = 'state-unsealed';
  }
  if (btn) btn.className = 'vault-top-btn ' + stateCls;
  pill.setAttribute('data-i18n', i18nKey);
  pill.textContent = t(i18nKey);
}

function _defaultVaultQuestions() {
  return [
    loc('你的第一笔实盘交易年份与纪念代号？', 'Year and codename of your first live trade?'),
    loc('你最信任的硬件冷钱包或安全密语标识？', 'Trusted hardware wallet or cold-storage passphrase tag?'),
  ];
}

function ensureDefaultVaultQuestions() {
  const [def1, def2] = _defaultVaultQuestions();
  const knownQ1 = new Set([
    '',
    '你的第一笔实盘交易年份与纪念代号？',
    '你的第一筆實盤交易年份與紀念代號？',
    'Year and codename of your first live trade?',
  ]);
  const knownQ2 = new Set([
    '',
    '你最信任的硬件冷钱包或安全密语标识？',
    '你最信任的硬體冷錢包或安全密語標識？',
    'Trusted hardware wallet or cold-storage passphrase tag?',
  ]);
  const q1El = document.getElementById('vaultQaQ1');
  const q2El = document.getElementById('vaultQaQ2');
  if (q1El && knownQ1.has(q1El.value.trim())) q1El.value = def1;
  if (q2El && knownQ2.has(q2El.value.trim())) q2El.value = def2;
}

function switchVaultFactorTab(scope, factor) {
  _vaultFactorState[scope] = factor;
  const tabsEl = document.getElementById(scope + 'FactorTabs');
  if (tabsEl) {
    tabsEl.querySelectorAll('button[data-factor]').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.factor === factor);
    });
  }
  ['password', 'questions', 'recovery_key'].forEach(f => {
    const pane = document.getElementById(scope + 'Pane-' + f);
    if (pane) pane.style.display = f === factor ? 'block' : 'none';
  });
}

function loadPqkeyFileInto(targetId, inputEl) {
  const file = inputEl && inputEl.files && inputEl.files[0];
  if (!file) return;
  file.text().then(txt => {
    const el = document.getElementById(targetId);
    if (el) el.value = txt.trim();
  }).catch(() => {});
  inputEl.value = '';
}

function copyVaultText(elId) {
  const el = document.getElementById(elId);
  const txt = el ? el.textContent.trim() : '';
  if (!txt || txt === '-') return;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(txt).catch(() => {});
  }
}

function _fmtCountdownSeconds(sec) {
  const s = Math.max(0, Math.floor(sec));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  const hms = `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`;
  if (d >= 1) return `${d}${loc('天 ', 'd ')}${hms}`;
  return hms;
}

function _populateQaLabels(prefix, sv) {
  const qs = Array.isArray(sv && sv.security_questions) ? sv.security_questions : [];
  const q1 = document.getElementById(prefix + 'Q1Lbl');
  const q2 = document.getElementById(prefix + 'Q2Lbl');
  if (q1) q1.textContent = qs[0] ? (`1. ${qs[0]}`) : loc('1. 安全问题 1', '1. Security Question 1');
  if (q2) q2.textContent = qs[1] ? (`2. ${qs[1]}`) : loc('2. 安全问题 2', '2. Security Question 2');
}

function renderSecurityVaultPane(payload) {
  const sv = (payload && (payload.vault || payload.security_vault))
    || (_lastData && _lastData.system && _lastData.system.security_vault)
    || {};
  const enrolled = Boolean(sv.enrolled);
  const wizard = document.getElementById('vaultEnrollWizard');
  const activePanel = document.getElementById('vaultActivePanel');
  if (wizard) wizard.style.display = enrolled ? 'none' : 'block';
  if (activePanel) activePanel.style.display = enrolled ? 'block' : 'none';

  const statusPill = document.getElementById('vaultPaneStatusPill');
  if (statusPill) {
    let key = 'vault_badge_unset';
    let cls = 'pill-mute';
    if (enrolled) {
      if (sv.emergency_locked) { key = 'vault_badge_locked'; cls = 'pill-loss'; }
      else if (sv.sealed !== false) { key = 'vault_badge_sealed'; cls = 'pill-warn'; }
      else { key = 'vault_badge_unsealed'; cls = 'pill-gain'; }
    }
    statusPill.className = 'pill ' + cls;
    statusPill.setAttribute('data-i18n', key);
    statusPill.textContent = t(key);
  }

  if (!enrolled) {
    ensureDefaultVaultQuestions();
    return;
  }
  initVaultTtlSelect();

  const nowSec = Date.now() / 1000;
  const isPermUnseal = sv.sealed === false && (Boolean(sv.never_expire) || Number(sv.ttl_seconds) === 0);
  const isPersistPerm = isPermUnseal && Boolean(sv.persist_permanent) && !Boolean(sv.memory_only);
  const isMemoryOnly = isPermUnseal && Boolean(sv.memory_only);
  const remainSec = (sv.sealed === false && !isPermUnseal && sv.unsealed_until) ? Math.max(0, sv.unsealed_until - nowSec) : 0;
  const heroEl = document.getElementById('vaultHeroBanner');
  const titleEl = document.getElementById('vaultActiveTitle');
  const metaEl = document.getElementById('vaultActiveMeta');
  if (heroEl) {
    heroEl.className = 'vault-hero ' + (sv.emergency_locked ? 'state-locked' : (sv.sealed !== false ? 'state-sealed' : 'state-unsealed'));
  }
  if (titleEl) {
    if (sv.emergency_locked) {
      titleEl.innerHTML = `<span>${loc('安全金库已进入急停强锁状态', 'Vault Emergency Locked')}</span><span class="pill pill-loss">${loc('内存已清零', 'Zeroized')}</span>`;
    } else if (sv.sealed !== false) {
      titleEl.innerHTML = `<span>${loc('安全金库处于加密封存态', 'Security Vault Sealed')}</span><span class="pill pill-warn">${loc('内存已清零', 'Zeroized')}</span>`;
    } else if (isPersistPerm) {
      titleEl.innerHTML = `<span>${loc('安全金库已永久解封', 'Security Vault Permanently Active')}</span><span class="pill pill-gain">${loc('永久有效 · 本机硬件锁', 'Permanent · HW-Locked')}</span>`;
    } else if (isMemoryOnly) {
      titleEl.innerHTML = `<span>${loc('安全金库已纯内存解封', 'Security Vault Active (Memory Only)')}</span><span class="pill pill-info">${loc('零落盘 · 重启即锁', 'RAM Only · Locks on Restart')}</span>`;
    } else {
      titleEl.innerHTML = `<span>${loc('安全金库已限时解封', 'Security Vault Active')}</span><span class="pill pill-gain">${loc('剩余租期 ', 'TTL ')}${_fmtCountdownSeconds(remainSec)}</span>`;
    }
  }
  if (metaEl) {
    const pqHint = sv.recovery_key_hint ? `PQSK ${escapeHtml(sv.recovery_key_hint)}` : loc('三槽加密封装就绪', '3-Slot Envelope Ready');
    if (sv.emergency_locked) {
      metaEl.textContent = `${loc('急停触发后所有实盘 API 密文已数学锁死，必须通过 Authenticator + 恢复因子验证解封', 'All live API secrets are mathematically locked; verify Authenticator + recovery factor to resume')} · ${pqHint}`;
    } else if (sv.sealed !== false) {
      metaEl.textContent = `${loc('实盘 API 密钥当前不可读取，模拟盘与只读行情仍可正常使用', 'Live API credentials are sealed & unreadable; paper mode and read-only views remain active')} · ${pqHint}`;
    } else if (isPersistPerm) {
      metaEl.textContent = `${loc('已启用本机硬件锁永久解封（跨重启永不自动回锁；仅在手动锁死或触发 KILL 时立即物理清零）', 'Hardware-locked permanent unseal active (never auto-locks across restarts; manual seal or KILL shreds immediately)')} · ${pqHint}`;
    } else if (isMemoryOnly) {
      metaEl.textContent = `${loc('当前为纯内存零落盘模式（不写 .session 票据，重启看板后自动回锁）', 'Memory-only zero-disk session active (no .session file on disk; auto-seals on restart)')} · ${pqHint}`;
    } else {
      metaEl.textContent = `${loc('已启用本机硬件锁定时会话（到期自动回锁；可随时一键切换为永久不回锁，或点右侧锁死 / KILL 立即清零）', 'Hardware-locked timed session active (auto-locks on expiry; switch to permanent anytime, or manual seal / KILL shreds immediately)')} · ${pqHint}`;
    }
  }

  const maskedEl = document.getElementById('vaultMaskedKeysList');
  if (maskedEl) {
    const mk = sv.masked_keys || {};
    const keys = Object.keys(mk);
    if (!keys.length) {
      maskedEl.innerHTML = `<span class="muted" style="font-size:12px;">${loc('金库尚未托管任何交易所/券商实盘 API 密钥（解封后可在「交易渠道与向导」中加密保存）。', 'No live API keys hosted in vault yet (unseal to configure under Venues & Guides).')}</span>`;
    } else {
      maskedEl.innerHTML = keys.map(k => `<span class="vault-key-chip"><b>${escapeHtml(k)}</b><span>${escapeHtml(String(mk[k]))}</span></span>`).join('');
    }
  }

  const unsealBox = document.getElementById('vaultUnsealBox');
  if (unsealBox) {
    unsealBox.style.display = sv.sealed !== false ? 'block' : 'none';
    _populateQaLabels('vaultUnseal', sv);
  }
  const permBtn = document.getElementById('btnVaultMakePerm');
  if (permBtn) {
    permBtn.style.display = (sv.sealed === false && !sv.emergency_locked && !isPersistPerm) ? '' : 'none';
    permBtn.textContent = loc('切换为永久不回锁', 'Switch to Permanent');
  }
  const sealBtn = document.getElementById('btnSealVault');
  if (sealBtn) sealBtn.disabled = sv.sealed !== false && !sv.emergency_locked;
}

const _AUDIT_EVENT_LABELS = {
  VAULT_ENROLLED: ['四要素安全金库激活完成', 'Vault Enrolled & Activated'],
  VAULT_ENROLL_FAILED: ['安全金库初始化校验失败', 'Vault Enrollment Failed'],
  VAULT_UNSEALED: ['安全金库 MFA 验证解封', 'Vault Unsealed via MFA'],
  VAULT_SESSION_POLICY_UPDATED: ['更新金库会话租期策略', 'Vault Session Policy Updated'],
  VAULT_UNSEAL_FAILED: ['金库解封验证失败', 'Vault Unseal Denied'],
  VAULT_SEALED: ['手动封存并清零金库内存', 'Vault Sealed & Zeroized'],
  VAULT_EMERGENCY_LOCK: ['触发紧急强锁与内存清零', 'Vault Emergency Lock & Zeroize'],
  VAULT_FACTORY_WIPED: ['执行金库销毁与系统重置', 'Vault Factory Wiped'],
  VAULT_AUTO_SHREDDED_ON_BRUTE_FORCE: ['急停恢复超 5 次失败，已自动注销金库全部 API 密钥', 'Vault Auto-Shredded (>5 Failed Recovery Attempts)'],
  KILL_SWITCH_ACTIVATED: ['触发全局 KILL 紧急停止', 'Global KILL Switch Activated'],
  KILL_SWITCH_RESUMED: ['强认证通过，已解除急停恢复', 'KILL Switch Resumed via MFA'],
  KILL_SWITCH_RESUME_DENIED: ['急停恢复 MFA 验证被拒', 'KILL Resume Verification Denied'],
  LIVE_TRADING_ARMED: ['实盘自动下单已解锁激活', 'Live Auto-Trading Armed'],
  LIVE_TRADING_BLOCKED: ['实盘解锁请求被安全门禁拦截', 'Live Arm Request Blocked'],
  API_SCOPE_AUDIT: ['交易所 API 提币权限安全审计', 'Exchange API Scope Audit'],
  VENUE_SECRET_BLOCKED_NO_VAULT: ['未设金库写入交易 API 被拦截', 'Venue API Save Blocked (No Vault)'],
  RUNAWAY_ORDER_LOOP: ['实盘异常刷单熔断保护触发', 'Runaway Order Loop Breaker Tripped'],
  FAT_FINGER_PRICE_GUARD: ['委托价偏离盘口肥手指保护拦截', 'Fat-Finger Price Collar Blocked'],
  RUNAWAY_ORDER_BREAKER_TRIPPED: ['实盘异常刷单/肥手指断路器触发', 'Order Velocity Breaker Tripped'],
};

const _SENTINEL_CHECK_LABELS = {
  workspace_plaintext_secrets: ['工作区明文私钥巡检', 'Workspace Plaintext Scan'],
  env_plaintext_secrets: ['进程环境变量密钥巡检', 'Process Env Secret Scan'],
  tls_openssl_baseline: ['TLS / OpenSSL 加密基线', 'TLS / OpenSSL Baseline'],
  secrets_vault_hygiene: ['加密金库目录卫生检查', 'Vault Directory Hygiene'],
  network_clock_health: ['本机系统时钟偏移校验', 'Host Clock Skew Check'],
};

function _fmtAuditTimeShort(isoStr) {
  const raw = String(isoStr || '');
  if (!raw) return '-';
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw.slice(0, 19).replace('T', ' ');
  const pad = n => String(n).padStart(2, '0');
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function renderSecurityAuditResult(data) {
  const box = document.getElementById('securityAuditResultBox');
  if (!box || !data) return;
  const hp = data.host_posture || {};
  const ac = data.audit_chain || {};
  const vf = ac.verify || {};
  const recent = Array.isArray(ac.recent) ? ac.recent : [];
  const score = hp.score ?? '-';
  const chainValid = Boolean(vf.valid);
  const checks = Array.isArray(hp.checks) ? hp.checks : [];

  let html = `<div class="vault-audit-grid">
    <div class="vault-audit-stat ${Number(score) >= 85 ? 'ok' : ''}">
      <div class="lbl">${loc('宿主安全评分', 'Host Security Score')}</div>
      <div class="val">${escapeHtml(String(score))} <span style="font-size:12px;color:var(--muted);font-weight:500;">/ 100</span></div>
    </div>
    <div class="vault-audit-stat ${chainValid ? 'ok' : 'bad'}">
      <div class="lbl">${loc('SHA-256 哈希链校验', 'SHA-256 Audit Chain')}</div>
      <div class="val"><span class="pill ${chainValid ? 'pill-gain' : 'pill-loss'}">${chainValid ? 'VALID' : 'TAMPERED'}</span></div>
    </div>
    <div class="vault-audit-stat">
      <div class="lbl">${loc('已校验审计区块数', 'Verified Entries')}</div>
      <div class="val">${escapeHtml(String(vf.entries_checked ?? 0))}</div>
    </div>
  </div>`;

  if (checks.length) {
    html += `<div class="table-box" style="margin-bottom:12px;"><table class="vault-table"><thead><tr>
      <th style="width:190px;">${loc('巡检项', 'Check')}</th>
      <th class="ctr" style="width:74px;">${loc('状态', 'Status')}</th>
      <th>${loc('诊断详情', 'Diagnostic Detail')}</th>
    </tr></thead><tbody>`;
    for (const c of checks) {
      const st = String(c.status || '').toLowerCase();
      const cls = st === 'pass' ? 'pill-gain' : (st === 'warn' ? 'pill-warn' : 'pill-loss');
      const pair = _SENTINEL_CHECK_LABELS[c.name];
      const title = pair ? loc(pair[0], pair[1]) : String(c.name || '');
      html += `<tr>
        <td><div class="vt-ev-title">${escapeHtml(title)}</div><div class="vt-ev-code">${escapeHtml(c.name || '')}</div></td>
        <td class="ctr"><span class="pill ${cls}">${escapeHtml(st.toUpperCase())}</span></td>
        <td class="vt-detail">${escapeHtml(localizeBackendText(c.detail || ''))}</td>
      </tr>`;
    }
    html += `</tbody></table></div>`;
  }

  if (recent.length) {
    const orderedRecent = recent.toSorted((a, b) => Number(b.seq || 0) - Number(a.seq || 0));
    html += `<div class="vault-events-head">
      <div class="vault-events-title">${loc('最近安全审计黑匣子事件', 'Recent Security Audit Events')}</div>
      <div class="vault-events-meta">${loc(`最新置顶 · 共 ${orderedRecent.length} 条 · 可上下滚动`, `Latest first · ${orderedRecent.length} events · scrollable`)}</div>
    </div>`;
    html += `<div class="table-vscroll vault-events-scroll"><table class="vault-table"><thead><tr>
      <th class="vt-seq">#</th>
      <th class="vt-time">${loc('本地时间', 'Local Time')}</th>
      <th>${loc('安全事件', 'Security Event')}</th>
      <th class="ctr" style="width:88px;">${loc('级别', 'Severity')}</th>
      <th class="vt-hash">${loc('哈希摘要', 'Hash')}</th>
    </tr></thead><tbody>`;
    for (const e of orderedRecent) {
      const sev = String(e.severity || 'INFO').toUpperCase();
      const sevCls = sev === 'CRITICAL' ? 'pill-loss' : (sev === 'WARNING' ? 'pill-warn' : 'pill-info');
      const evKey = String(e.event || '');
      const evPair = _AUDIT_EVENT_LABELS[evKey];
      const evLabel = evPair ? loc(evPair[0], evPair[1]) : evKey;
      const fullHash = String(e.entry_hash || '');
      html += `<tr>
        <td class="vt-seq">${escapeHtml(String(e.seq ?? ''))}</td>
        <td class="vt-time" title="${escapeHtml(String(e.ts_utc || ''))}">${escapeHtml(_fmtAuditTimeShort(e.ts_utc))}</td>
        <td><div class="vt-ev-title">${escapeHtml(evLabel)}</div><div class="vt-ev-code">${escapeHtml(evKey)}</div></td>
        <td class="ctr"><span class="pill ${sevCls}">${escapeHtml(sev)}</span></td>
        <td class="vt-hash" title="${escapeHtml(fullHash)}">${escapeHtml(fullHash.slice(0, 12))}…</td>
      </tr>`;
    }
    html += `</tbody></table></div>`;
  }
  box.innerHTML = html;
}

async function loadSecurityVaultStatus() {
  try {
    const res = await fetch('/api/security/status', { cache: 'no-store' });
    const data = await readJsonSafe(res);
    if (res.ok && data && data.ok) {
      _lastSecurityStatus = data;
      renderSecurityVaultPane(data);
      renderVaultBadge({ security_vault: data.vault });
      if (data.host_posture && data.audit_chain) {
        renderSecurityAuditResult(data);
      }
      if (_settingsSnap && data.vault) {
        _settingsSnap.security_vault = data.vault;
        if (typeof renderVenueCardsAndFields === 'function') {
          try { renderVenueCardsAndFields(); } catch (_) {}
        }
      }
    }
  } catch (err) {
    console.warn('loadSecurityVaultStatus error:', err);
  }
}

async function initVaultEnrollment() {
  setFeedback('vaultEnrollFeedback', true, '');
  try {
    const { res, data } = await postJsonApi('/api/security/enroll-init', {
      account: 'LiveVault',
      issuer: 'PrismQuant',
    });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('生成二维码失败', 'Failed to generate QR'));
    _pendingVaultEnroll = data;
    const stage = document.getElementById('vaultEnrollQrStage');
    if (stage) stage.style.display = 'flex';
    const qrBox = document.getElementById('vaultEnrollQrBox');
    if (qrBox) qrBox.innerHTML = data.qr_svg || '';
    const b32El = document.getElementById('vaultEnrollTotpSecret');
    if (b32El) b32El.textContent = data.totp_secret || '-';
    const rkEl = document.getElementById('vaultEnrollRecoveryKey');
    if (rkEl) rkEl.textContent = data.recovery_key || '-';
    const ackEl = document.getElementById('vaultAckSavedKey');
    if (ackEl) ackEl.checked = false;
    setFeedback('vaultEnrollFeedback', true, loc('离线二维码与 .pqkey 密钥已就绪，请完成扫码与下载后再输入 6 位动态码激活。', 'Offline QR & .pqkey generated. Scan QR, download .pqkey, then verify 6-digit TOTP.'));
  } catch (err) {
    setFeedback('vaultEnrollFeedback', false, localizeBackendText(String(err.message || err)));
  }
}

function downloadPqkeyFile() {
  if (!_pendingVaultEnroll || !_pendingVaultEnroll.pqkey_content) {
    setFeedback('vaultEnrollFeedback', false, loc('请先点击上方按钮生成离线二维码与 .pqkey 安全密钥。', 'Generate the QR code and .pqkey key first.'));
    return;
  }
  const filename = _pendingVaultEnroll.pqkey_filename || 'prismquant-recovery.pqkey';
  const blob = new Blob([_pendingVaultEnroll.pqkey_content], { type: 'application/json;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function confirmVaultEnrollment() {
  const pwd = String(document.getElementById('vaultEnrollPwd')?.value || '');
  const pwd2 = String(document.getElementById('vaultEnrollPwd2')?.value || '');
  const q1 = String(document.getElementById('vaultQaQ1')?.value || '').trim();
  const a1 = String(document.getElementById('vaultQaAns1')?.value || '').trim();
  const q2 = String(document.getElementById('vaultQaQ2')?.value || '').trim();
  const a2 = String(document.getElementById('vaultQaAns2')?.value || '').trim();
  const totp = String(document.getElementById('vaultEnrollTotp')?.value || '').trim();
  const ackSaved = Boolean(document.getElementById('vaultAckSavedKey')?.checked);

  if (pwd !== pwd2) {
    setFeedback('vaultEnrollFeedback', false, loc('两次输入的主交易密码不一致。', 'Master passwords do not match.'));
    return;
  }
  if (!pwd || pwd.length < 10) {
    setFeedback('vaultEnrollFeedback', false, loc('主交易密码长度至少 10 位且需包含字母与数字。', 'Master password must be at least 10 chars with letters & digits.'));
    return;
  }
  if (!q1 || !a1 || !q2 || !a2) {
    setFeedback('vaultEnrollFeedback', false, loc('请填写完整的两道安全问题与答案。', 'Please fill both security questions and answers.'));
    return;
  }
  if (!_pendingVaultEnroll) {
    setFeedback('vaultEnrollFeedback', false, loc('请先生成离线 Authenticator 二维码与 .pqkey 恢复密钥。', 'Please generate the QR code and .pqkey first.'));
    return;
  }
  if (!ackSaved) {
    setFeedback('vaultEnrollFeedback', false, loc('请先勾选确认已完成扫码并离线保存 .pqkey 安全密钥文件。', 'Please check the confirmation box after saving your .pqkey file.'));
    return;
  }
  try {
    const { res, data } = await postJsonApi('/api/security/enroll-confirm', {
      master_password: pwd,
      security_qa: [
        { question: q1, answer: a1 },
        { question: q2, answer: a2 },
      ],
      totp_secret: _pendingVaultEnroll.totp_secret,
      recovery_key: _pendingVaultEnroll.recovery_key,
      totp_code: totp,
      ack_saved_key: ackSaved,
    });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('激活失败', 'Enrollment failed'));
    _pendingVaultEnroll = null;
    ['vaultEnrollPwd', 'vaultEnrollPwd2', 'vaultQaAns1', 'vaultQaAns2', 'vaultEnrollTotp'].forEach(id => {
      const el = document.getElementById(id);
      if (el) el.value = '';
    });
    setFeedback('vaultEnrollFeedback', true, loc('零信任实盘安全金库激活成功！', 'Zero-trust vault activated!'));
    await loadSecurityVaultStatus();
    await refresh();
  } catch (err) {
    setFeedback('vaultEnrollFeedback', false, localizeBackendText(String(err.message || err)));
  }
}

async function sealSecurityVault() {
  try {
    const { res, data } = await postJsonApi('/api/security/seal', {});
    if (!res.ok || !data.ok) throw new Error(data.error || loc('封存失败', 'Seal failed'));
    setFeedback('vaultActiveFeedback', true, loc('内存已原地逐字节清零并锁死金库（实盘已切回模拟盘）。', 'Memory zeroized & vault sealed (reverted to Paper).'));
    await loadSecurityVaultStatus();
    await refresh();
  } catch (err) {
    setFeedback('vaultActiveFeedback', false, localizeBackendText(String(err.message || err)));
  }
}

function _buildFactorPayload(prefix) {
  const factor = _vaultFactorState[prefix] || 'password';
  const payload = { auth_method: factor };
  if (factor === 'password') {
    const pwdMap = { vaultUnseal: 'vaultUnsealPwd', liveModal: 'liveModalPwdInput', killResume: 'killResumePwdInput' };
    payload.master_password = String(document.getElementById(pwdMap[prefix])?.value || '');
  } else if (factor === 'questions') {
    payload.security_answers = [
      String(document.getElementById(prefix + 'Qa1')?.value || ''),
      String(document.getElementById(prefix + 'Qa2')?.value || ''),
    ];
  } else if (factor === 'recovery_key') {
    const rkMap = { vaultUnseal: 'vaultUnsealPqkey', liveModal: 'liveModalPqkeyInput', killResume: 'killResumePqkeyInput' };
    payload.recovery_key = String(document.getElementById(rkMap[prefix])?.value || '').trim();
  }
  return payload;
}

function initVaultTtlSelect() {
  const host = document.getElementById('pqVaultUnsealTtl');
  if (!host || host.classList.contains('open')) return;
  if (_pqSelectState['pqVaultUnsealTtl'] && host.dataset.lang === _curLang && host.querySelector('.pq-sel-trigger')) return;
  const curVal = pqSelectGetValue('pqVaultUnsealTtl', '86400') || '86400';
  host.dataset.lang = _curLang;
  pqSelectInit('pqVaultUnsealTtl', [
    {
      value: '14400',
      label: loc('保持解封 4 小时', 'Keep Unsealed 4 Hours'),
      sub: loc('活跃使用自动顺延', 'Auto-renews while active'),
    },
    {
      value: '43200',
      label: loc('保持解封 12 小时', 'Keep Unsealed 12 Hours'),
      sub: loc('活跃使用自动顺延', 'Auto-renews while active'),
    },
    {
      value: '86400',
      label: loc('保持解封 24 小时', 'Keep Unsealed 24 Hours'),
      sub: loc('重启看板自动恢复 · 活跃续期', 'Survives restart · Auto-renew'),
      badge: loc('推荐', 'Rec'),
      badgeClass: 'pill-gain',
    },
    {
      value: '604800',
      label: loc('保持解封 7 天', 'Keep Unsealed 7 Days'),
      sub: loc('免频繁验证 · 抗重启', 'Low friction · Survives restart'),
      badge: loc('长效', 'Long'),
      badgeClass: 'pill-info',
    },
    {
      value: '2592000',
      label: loc('保持解封 30 天', 'Keep Unsealed 30 Days'),
      sub: loc('月度免验证 · 重启自动恢复', 'Monthly lease · Survives restart'),
      badge: loc('30天', '30d'),
      badgeClass: 'pill-info',
    },
    {
      value: 'permanent',
      label: loc('永久保持解封（本机硬件锁）', 'Keep Unsealed Permanently'),
      sub: loc('跨重启永不回锁 · 仅手动锁死或 KILL 清零', 'Never auto-locks across restarts until manual seal or KILL'),
      badge: loc('永久', 'Forever'),
      badgeClass: 'pill-turbo',
    },
    {
      value: 'memory',
      label: loc('仅本次内存解封（零落盘）', 'Memory-Only (Zero Disk)'),
      sub: loc('不写 .session 票据 · 重启即锁', 'No .session file · Auto-locks on restart'),
      badge: loc('高安', 'RAM'),
      badgeClass: 'pill-warn',
    },
  ], curVal === '0' ? 'permanent' : curVal);
}

async function switchVaultToPermanent() {
  try {
    const { res, data } = await postJsonApi('/api/security/session-policy', {
      persist_permanent: true,
      ttl_seconds: 0,
    });
    if (!res.ok || !data.ok) {
      throw new Error(data.error || loc('切换永久保持解封失败', 'Failed to switch to permanent unseal'));
    }
    setFeedback('vaultActiveFeedback', true, loc('已切换为「永久保持解封（本机硬件锁）」，跨重启不再 24h 自动回锁。', 'Switched to Permanent HW-Locked Unseal (never auto-locks across restarts).'));
    await loadSecurityVaultStatus();
    await refresh();
  } catch (err) {
    setFeedback('vaultActiveFeedback', false, err.message || String(err));
  }
}

async function unsealSecurityVault() {
  const totp = String(document.getElementById('vaultUnsealTotp')?.value || '').trim();
  const rawTtl = pqSelectGetValue('pqVaultUnsealTtl', '86400');
  const isPermanent = rawTtl === 'permanent' || rawTtl === '0';
  const isMemoryOnly = rawTtl === 'memory';
  const ttlSec = (isPermanent || isMemoryOnly) ? 0 : (Number(rawTtl) || 86400);
  const factorBody = _buildFactorPayload('vaultUnseal');
  try {
    const { res, data } = await postJsonApi('/api/security/unseal', Object.assign({
      totp_code: totp,
      ttl_seconds: ttlSec,
      persist_permanent: isPermanent,
      allow_extended_ttl: ttlSec > 86400,
    }, factorBody));
    if (!res.ok || !data.ok) {
      if (data && (data.code === 'VAULT_AUTO_SHREDDED' || data.shredded)) {
        await loadSecurityVaultStatus();
        await refresh();
      }
      throw new Error(data.error || loc('解封失败', 'Unseal failed'));
    }
    ['vaultUnsealTotp', 'vaultUnsealPwd', 'vaultUnsealQa1', 'vaultUnsealQa2', 'vaultUnsealPqkey'].forEach(id => {
      const el = document.getElementById(id);
      if (el) el.value = '';
    });
    const okMsg = isPermanent
      ? loc('MFA 与凭证核验通过，安全金库已永久解封（本机硬件锁，跨重启永不回锁）。', 'MFA verified; vault permanently unsealed (HW-locked, survives restarts).')
      : (isMemoryOnly
        ? loc('MFA 与凭证核验通过，安全金库已纯内存解封（零落盘，重启即锁）。', 'MFA verified; vault unsealed in RAM only (locks on restart).')
        : loc('MFA 与凭证核验通过，安全金库已按所选租期解封。', 'MFA verified; vault unsealed for selected lease.'));
    setFeedback('vaultActiveFeedback', true, okMsg);
    await loadSecurityVaultStatus();
    await refresh();
  } catch (err) {
    setFeedback('vaultActiveFeedback', false, localizeBackendText(String(err.message || err)));
  }
}

async function runSecurityPostureVerify() {
  const box = document.getElementById('securityAuditResultBox');
  if (box) box.innerHTML = `<div class="empty">${loc('正在执行宿主安全哨兵体检与防篡改 SHA-256 哈希链校验…', 'Running host security sentinel & SHA-256 audit verification...')}</div>`;
  try {
    const { res, data } = await postJsonApi('/api/security/audit-verify', { check_network_clock: false });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('体检失败', 'Audit verify failed'));
    _lastSecurityStatus = data;
    renderSecurityAuditResult(data);
    renderSecurityVaultPane(data);
  } catch (err) {
    if (box) box.innerHTML = `<div class="cfg-feedback err">${escapeHtml(localizeBackendText(String(err.message || err)))}</div>`;
  }
}

function _ensureFactoryWipeAuthFields() {
  if (document.getElementById('vaultWipeAuthBox')) return;
  const phEl = document.getElementById('vaultWipePhrase');
  const rowEl = phEl && phEl.parentElement;
  const stackEl = rowEl && rowEl.parentElement;
  if (!stackEl || typeof stackEl.insertBefore !== 'function' || typeof document.createElement !== 'function') return;
  const box = document.createElement('div');
  box.id = 'vaultWipeAuthBox';
  box.style.cssText = 'display:flex;gap:8px;flex-wrap:wrap;margin-top:8px;align-items:center;';
  box.innerHTML = `<input type="password" id="vaultWipeRecoveryKey" class="cfg-input" style="max-width:260px;" autocomplete="off" placeholder="${escapeHtml(loc('离线恢复密钥 PQSK-... 或 .pqkey 内容', 'Recovery Key PQSK-... or .pqkey'))}">`
    + `<input type="password" id="vaultWipeMasterPwd" class="cfg-input" style="max-width:200px;" autocomplete="off" placeholder="${escapeHtml(loc('或输入交易主密码', 'Or Master Password'))}">`
    + `<input type="text" id="vaultWipeTotp" class="cfg-input" style="max-width:150px;" inputmode="numeric" maxlength="6" autocomplete="one-time-code" placeholder="${escapeHtml(loc('配合 6 位 TOTP 码', '6-digit TOTP'))}">`;
  stackEl.insertBefore(box, rowEl);
}

async function factoryWipeVault() {
  const phrase = String(document.getElementById('vaultWipePhrase')?.value || '').trim();
  const sv = (_lastSecurityStatus && _lastSecurityStatus.vault) || (_lastData && _lastData.system && _lastData.system.security_vault) || {};
  if (sv.enrolled) _ensureFactoryWipeAuthFields();
  let recoveryKey = String(document.getElementById('vaultWipeRecoveryKey')?.value || '').trim();
  const masterPassword = String(document.getElementById('vaultWipeMasterPwd')?.value || '');
  const totpCode = String(document.getElementById('vaultWipeTotp')?.value || '').trim();
  if (sv.enrolled && !recoveryKey && !(masterPassword && totpCode)) {
    if (!document.getElementById('vaultWipeRecoveryKey') && typeof window !== 'undefined' && typeof window.prompt === 'function') {
      recoveryKey = String(window.prompt(loc('请输入离线恢复密钥 (PQSK-...) 以授权销毁已注册的安全金库：', 'Enter your offline Recovery Key (PQSK-...) to authorize factory wipe:')) || '').trim();
    }
    if (!recoveryKey && !(masterPassword && totpCode)) {
      setFeedback('vaultWipeFeedback', false, loc('已启用防篡改销毁保护：请先在上方填入离线恢复密钥 (PQSK-...)，或填入交易主密码 + 6 位 TOTP 动态码后再执行销毁。', 'Authenticated wipe required: enter your Recovery Key (PQSK-...) or Master Password + 6-digit TOTP above.'));
      return;
    }
  }
  try {
    const { res, data } = await postJsonApi('/api/security/factory-wipe', {
      confirm_phrase: phrase,
      recovery_key: recoveryKey,
      master_password: masterPassword,
      totp_code: totpCode,
    });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('销毁重置失败', 'Factory wipe failed'));
    _pendingVaultEnroll = null;
    ['vaultWipePhrase', 'vaultWipeRecoveryKey', 'vaultWipeMasterPwd', 'vaultWipeTotp'].forEach(id => {
      const el = document.getElementById(id);
      if (el) el.value = '';
    });
    setFeedback('vaultWipeFeedback', true, loc('金库密文已通过身份核验并安全销毁，系统已切回模拟盘。', 'Vault verified, wiped & reverted to Paper mode.'));
    await loadSecurityVaultStatus();
    await refresh();
  } catch (err) {
    setFeedback('vaultWipeFeedback', false, localizeBackendText(String(err.message || err)));
  }
}

function _renderKillResumeAttemptsBar(sv) {
  const bar = document.getElementById('killResumeAttemptsBar');
  if (!bar) return;
  const maxAtt = Number((sv && sv.emergency_max_attempts) || 5);
  const used = Number((sv && sv.emergency_failed_attempts) || 0);
  const rem = Math.max(0, maxAtt - used);
  if (used >= maxAtt) {
    bar.textContent = loc(
      `防爆破红线预警：已失败 ${used}/${maxAtt} 次！再输错 1 次将触发 3600 秒严格防爆破锁定（金库密文保留，冷却后仅允许离线恢复密钥 + TOTP 解锁）。`,
      `Brute-Force Final Warning: ${used}/${maxAtt} failed attempts! 1 more wrong attempt triggers a 3600s hard lockout (vault preserved; Recovery Key + TOTP required after cooldown).`
    );
  } else {
    bar.textContent = loc(
      `防爆破保护规则：急停恢复时输入错误超过 ${maxAtt} 次将进入 3600 秒严格锁定并强制要求恢复密钥（金库密文完好保留，当前失败 ${used}/${maxAtt} 次，剩余 ${rem} 次容错）。`,
      `Brute-Force Guard: Exceeding ${maxAtt} failed recovery attempts triggers a 3600s hard lockout while preserving vault keys (${used}/${maxAtt} failed, ${rem} left).`
    );
  }
}

function openKillResumeModal() {
  const sys = (_lastData && _lastData.system) || {};
  const sv = sys.security_vault || {};
  _populateQaLabels('killResume', sv);
  _renderKillResumeAttemptsBar(sv);
  switchVaultFactorTab('killResume', 'password');
  ['killResumeTotpInput', 'killResumePwdInput', 'killResumeQa1', 'killResumeQa2', 'killResumePqkeyInput'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = '';
  });
  setFeedback('killResumeFeedback', true, '');
  document.getElementById('killResumeModalBackdrop')?.classList.add('open');
}

function closeKillResumeModal() {
  document.getElementById('killResumeModalBackdrop')?.classList.remove('open');
}

async function confirmKillResume() {
  const totp = String(document.getElementById('killResumeTotpInput')?.value || '').trim();
  const factorBody = _buildFactorPayload('killResume');
  try {
    const { res, data } = await postJsonApi('/api/resume', Object.assign({ totp_code: totp }, factorBody));
    if (!res.ok || !data.ok) {
      if (data && data.vault) {
        _renderKillResumeAttemptsBar(data.vault);
      }
      if (data && (data.code === 'VAULT_AUTO_SHREDDED' || data.shredded)) {
        await loadSecurityVaultStatus();
        await refresh();
      }
      throw new Error(data.detail || data.error || loc('强认证恢复失败', 'MFA recovery failed'));
    }
    closeKillResumeModal();
    await loadSecurityVaultStatus();
    await refresh();
  } catch (err) {
    setFeedback('killResumeFeedback', false, localizeBackendText(String(err.message || err)));
  }
}

let _liveArmScope = 'default';
let _liveManualReadDone = false;
let _manualsCache = null;
let _schwabOauthSessionId = '';

function _renderSafeMarkdown(mdText, opts = {}) {
  const skipFirstH1 = Boolean(opts.skipFirstH1);
  const lines = String(mdText || '').replace(/\r\n/g, '\n').split('\n');
  let html = '';
  let inList = false;
  let inCode = false;
  let codeBuf = [];
  let quoteBuf = [];
  let skippedH1 = false;
  const fmtInline = (raw) => escapeHtml(raw)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
  const flushQuote = () => {
    if (quoteBuf.length) {
      html += `<blockquote>${quoteBuf.map(q => fmtInline(q)).join('<br>')}</blockquote>`;
      quoteBuf = [];
    }
  };
  const flushList = () => {
    if (inList) { html += '</ul>'; inList = false; }
  };

  for (const line of lines) {
    if (line.trim().startsWith('```')) {
      flushQuote(); flushList();
      if (!inCode) {
        inCode = true;
        codeBuf = [];
      } else {
        html += `<pre class="manual-code-pre">${escapeHtml(codeBuf.join('\n'))}</pre>`;
        inCode = false;
      }
      continue;
    }
    if (inCode) { codeBuf.push(line); continue; }
    const tr = line.trim();
    if (!tr) {
      flushQuote(); flushList();
      continue;
    }
    if (tr.startsWith('> ')) {
      flushList();
      quoteBuf.push(tr.slice(2));
      continue;
    }
    flushQuote();
    if (tr.startsWith('### ')) {
      flushList();
      html += `<h4>${fmtInline(tr.slice(4))}</h4>`;
    } else if (tr.startsWith('## ')) {
      flushList();
      html += `<h3>${fmtInline(tr.slice(3))}</h3>`;
    } else if (tr.startsWith('# ')) {
      flushList();
      if (skipFirstH1 && !skippedH1) {
        skippedH1 = true;
      } else {
        html += `<h2>${fmtInline(tr.slice(2))}</h2>`;
      }
    } else if (/^[-*]\s+/.test(tr) || /^\d+\.\s+/.test(tr)) {
      if (!inList) { html += '<ul>'; inList = true; }
      html += `<li>${fmtInline(tr.replace(/^[-*]\s+/, '').replace(/^\d+\.\s+/, ''))}</li>`;
    } else if (tr === '---') {
      flushList();
      html += '<hr>';
    } else {
      flushList();
      html += `<p>${fmtInline(tr)}</p>`;
    }
  }
  flushQuote(); flushList();
  if (inCode) html += `<pre class="manual-code-pre">${escapeHtml(codeBuf.join('\n'))}</pre>`;
  return html || `<div class="empty">${loc('暂无手册内容', 'Manual content unavailable')}</div>`;
}

function switchManualsSubTab(tab) {
  document.querySelectorAll('#manualsSubTabs button').forEach(b => b.classList.toggle('active', b.dataset.mtab === tab));
  const tutPane = document.getElementById('manualsTutorialPane');
  const quantPane = document.getElementById('manualsQuantGuidePane');
  const cliPane = document.getElementById('manualsCliPane');
  const livePane = document.getElementById('manualsLivePane');
  if (tutPane) tutPane.style.display = tab === 'tutorial' ? 'block' : 'none';
  if (quantPane) quantPane.style.display = tab === 'quant_guide' ? 'block' : 'none';
  if (cliPane) cliPane.style.display = tab === 'cli' ? 'block' : 'none';
  if (livePane) livePane.style.display = tab === 'live' ? 'block' : 'none';
}

function copyCliCommand(cmdText, btnEl) {
  const txt = String(cmdText || '');
  if (!txt) return;
  const markCopied = () => {
    if (typeof pushNotification === 'function') {
      pushNotification({
        category: 'system',
        level: 'info',
        title: loc('命令已复制', 'Command Copied'),
        body: txt,
        source: 'CLI',
      });
    }
    if (!btnEl) return;
    const old = btnEl.textContent;
    btnEl.textContent = loc('已复制', 'Copied');
    setTimeout(() => { btnEl.textContent = old; }, 1400);
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(txt).then(markCopied).catch(() => {});
  }
}

async function loadProjectManuals(force = false) {
  if (_manualsCache && !force) {
    renderProjectManuals(_manualsCache);
    return _manualsCache;
  }
  try {
    const res = await fetch('/api/docs/manuals', { cache: 'no-store' });
    const data = await readJsonSafe(res);
    if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
    _manualsCache = data;
    renderProjectManuals(data);
    return data;
  } catch (err) {
    const box = document.getElementById('manualsCmdListBox');
    if (box) box.innerHTML = `<div class="empty">${loc('读取手册失败：', 'Failed to load manuals: ')}${escapeHtml(String(err.message || err))}</div>`;
    return null;
  }
}

function renderProjectManuals(data) {
  if (!data) return;
  const isEn = isNonZhLang();
  const isTw = _curLang === 'zh-TW';
  const pickDoc = (zhText, enText) => {
    if (isEn) return enText || zhText || '';
    return isTw ? toZhTW(zhText || '') : (zhText || '');
  };
  const cmdBox = document.getElementById('manualsCmdListBox');
  if (cmdBox && Array.isArray(data.cli_commands)) {
    const cliReady = Boolean(data.cli_installed);
    const repoRoot = String(data.repo_root || '');
    let html = `<div class="sgroup-card" style="padding:11px 14px;margin-bottom:10px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;">
      <div style="display:flex;align-items:center;gap:8px;font-size:12px;color:var(--ink-2);line-height:1.55;">
        <span class="apple-dot ${cliReady ? 'ok' : 'warn'}"></span>
        <span>${cliReady
          ? loc(`本机已注册全局命令 <code>prismquant</code>（新开 PowerShell 在任意目录可直接输入使用；若在旧窗口请点右侧「Win 免激活」直接复制运行）。`, `Global <code>prismquant</code> CLI registered (open a new PowerShell to run anywhere, or click "Win .venv" to copy an absolute-path command).`)
          : loc(`如 PowerShell 提示找不到 prismquant，请点击右侧「Win 免激活」直接运行，或在项目目录 <code>${escapeHtml(repoRoot)}</code> 执行 <code>.\\.venv\\Scripts\\python.exe -m pip install --no-deps -e .</code> 注册全局命令。`, `If PowerShell cannot find prismquant, use "Win .venv" or run editable install inside ${escapeHtml(repoRoot)}.`)}</span>
      </div>
    </div>`;
    for (const grp of data.cli_commands) {
      const grpTitle = pickDoc(grp.group || '', grp.group_en || grp.group || '');
      html += `<div class="sgroup-title" style="margin-top:12px;">${escapeHtml(grpTitle)}</div><div class="sgroup-card">`;
      for (const item of (grp.items || [])) {
        const cMain = String(item.cmd || '');
        const cWin = String(item.win_cmd || '');
        const itemLabel = pickDoc(item.label || '', item.label_en || item.label || '');
        const itemDesc = pickDoc(item.desc || '', item.desc_en || item.desc || '');
        html += `<div class="srow manual-cmd-row">
          <div class="srow-left" style="flex:1;min-width:220px;">
            <div class="srow-label">${escapeHtml(itemLabel)}</div>
            <div class="srow-desc">${escapeHtml(itemDesc)}</div>
            <div class="manual-cmd-code"><code>${escapeHtml(cMain)}</code></div>
          </div>
          <div class="srow-right" style="gap:6px;flex-shrink:0;">
            <button type="button" class="btn" style="height:28px;padding:0 10px;font-size:11.5px;" onclick="copyCliCommand('${escapeHtml(cMain).replace(/'/g, "\\'")}', this)">${loc('复制命令', 'Copy')}</button>
            <button type="button" class="btn btn-ghost" style="height:28px;padding:0 10px;font-size:11.5px;" title="${escapeHtml(cWin)}" onclick="copyCliCommand('${escapeHtml(cWin).replace(/'/g, "\\'")}', this)">${loc('Win 免激活', 'Win .venv')}</button>
          </div>
        </div>`;
      }
      html += '</div>';
    }
    cmdBox.className = '';
    cmdBox.innerHTML = html;
  }
  const tutBox = document.getElementById('manualsTutorialDocBox');
  const tutMd = pickDoc(data.tutorial_md, data.tutorial_md_en);
  if (tutBox && tutMd) {
    tutBox.innerHTML = _renderSafeMarkdown(tutMd, { skipFirstH1: true });
  }
  const quantBox = document.getElementById('manualsQuantGuideDocBox');
  const quantMd = pickDoc(data.quant_guide_md, data.quant_guide_md);
  if (quantBox && quantMd) {
    quantBox.innerHTML = _renderSafeMarkdown(quantMd, { skipFirstH1: true });
  }
  const liveBox = document.getElementById('manualsLiveDocBox');
  const liveMd = pickDoc(data.live_manual_md, data.live_manual_md_en);
  if (liveBox && liveMd) {
    liveBox.innerHTML = _renderSafeMarkdown(liveMd, { skipFirstH1: true });
  }
  const ackBadge = document.getElementById('manualsLiveAckBadge');
  if (ackBadge) {
    const ackAt = String(data.live_manual_acknowledged_at || '').trim();
    ackBadge.className = 'pill ' + (ackAt ? 'pill-gain' : 'pill-warn');
    ackBadge.textContent = ackAt ? loc(`已确认阅读 (${ackAt.slice(0, 10)})`, `Acknowledged (${ackAt.slice(0, 10)})`) : loc('开启实盘前必读', 'Required Before Live');
  }
}

async function startSchwabWebOauth() {
  const btn = document.getElementById('btnSchwabStartOauth');
  if (btn) btn.disabled = true;
  setFeedback('schwabOauthFeedback', true, loc('正在生成嘉信 OAuth2 登录链接…', 'Generating Schwab OAuth2 URL...'));
  try {
    const cid = document.getElementById('sec_schwab_client_id')?.value?.trim() || '';
    const csec = document.getElementById('sec_schwab_client_secret')?.value?.trim() || '';
    const payload = (cid && csec) ? { client_id: cid, client_secret: csec } : {};
    const { res, data } = await postJsonApi('/api/schwab/oauth/start', payload);
    if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
    _schwabOauthSessionId = String(data.session_id || '');
    const linkEl = document.getElementById('schwabAuthUrlLink');
    if (linkEl && data.authorization_url) {
      linkEl.href = data.authorization_url;
      linkEl.style.display = 'inline-block';
    }
    if (data.authorization_url) {
      window.open(data.authorization_url, '_blank', 'noopener,noreferrer');
    }
    setFeedback('schwabOauthFeedback', true, loc('已打开嘉信官方授权页！登录同意后，复制地址栏完整 https://127.0.0.1/?code=... 粘贴到下方第 2 步。', 'Schwab login opened. After approval, copy the full https://127.0.0.1/?code=... callback URL into Step 2 below.'));
  } catch (err) {
    setFeedback('schwabOauthFeedback', false, localizeBackendText(String(err.message || err)));
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function completeSchwabWebOauth() {
  const cbInp = document.getElementById('schwabCallbackUrlInput');
  const cbUrl = String(cbInp?.value || '').trim();
  if (!_schwabOauthSessionId) {
    setFeedback('schwabOauthFeedback', false, loc('请先点击第 1 步「生成并打开嘉信登录页」。', 'Please click Step 1 to generate the Schwab login URL first.'));
    return;
  }
  if (!cbUrl) {
    setFeedback('schwabOauthFeedback', false, loc('请先粘贴浏览器回跳后的完整回调网址。', 'Please paste the full callback URL first.'));
    return;
  }
  const btn = document.getElementById('btnSchwabCompleteOauth');
  if (btn) btn.disabled = true;
  setFeedback('schwabOauthFeedback', true, loc('正在交换 OAuth 令牌并执行 SPY 只读连通校验…', 'Exchanging OAuth token & verifying SPY connectivity...'));
  try {
    const { res, data } = await postJsonApi('/api/schwab/oauth/complete', {
      session_id: _schwabOauthSessionId,
      callback_url: cbUrl,
      verify_connectivity: true,
    });
    if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
    _schwabOauthSessionId = '';
    if (cbInp) cbInp.value = '';
    setFeedback('schwabOauthFeedback', true, localizeBackendText(data.message || loc('嘉信 OAuth2 授权已完成并加密保存！', 'Schwab OAuth2 token saved and verified!')));
    await loadSettingsIntoDrawer();
    await refresh();
  } catch (err) {
    setFeedback('schwabOauthFeedback', false, localizeBackendText(String(err.message || err)));
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function openLiveManualModal(fromArmModal = false) {
  const modalBody = document.getElementById('liveManualModalBody');
  const ackBtn = document.getElementById('btnAckLiveManual');
  const hintEl = document.getElementById('liveManualScrollHint');
  if (modalBody) modalBody.innerHTML = loc('正在加载《实盘交易手册》…', 'Loading Live Trading Manual...');
  if (ackBtn) {
    ackBtn.disabled = !_liveManualReadDone;
    ackBtn.style.display = fromArmModal ? 'inline-flex' : 'inline-flex';
  }
  if (hintEl) {
    hintEl.style.color = _liveManualReadDone ? 'var(--gain)' : 'var(--warn)';
    hintEl.textContent = _liveManualReadDone
      ? loc('已完成滚动阅读，可点击下方按钮确认。', 'Scroll check passed. You may confirm below.')
      : loc('请向下滚动阅读至手册底部以解锁「确认已完整阅读」按钮。', 'Please scroll to the bottom of the manual to enable confirmation.');
  }
  document.getElementById('liveManualBackdrop')?.classList.add('open');
  const docs = await loadProjectManuals();
  const liveMd = docs
    ? (isNonZhLang() ? (docs.live_manual_md_en || docs.live_manual_md) : (_curLang === 'zh-TW' ? toZhTW(docs.live_manual_md || '') : docs.live_manual_md))
    : '';
  if (modalBody && liveMd) {
    modalBody.innerHTML = _renderSafeMarkdown(liveMd, { skipFirstH1: true });
    modalBody.scrollTop = 0;
    setTimeout(() => onLiveManualScroll(modalBody), 80);
  }
}

function onLiveManualScroll(el) {
  if (!el) return;
  const reachedBottom = (el.scrollTop + el.clientHeight) >= (el.scrollHeight - 28);
  if (reachedBottom) {
    const ackBtn = document.getElementById('btnAckLiveManual');
    const hintEl = document.getElementById('liveManualScrollHint');
    if (ackBtn) ackBtn.disabled = false;
    if (hintEl) {
      hintEl.style.color = 'var(--gain)';
      hintEl.textContent = loc('已滚动至手册底部，可点击下方「我已完整阅读并理解《实盘交易手册》」。', 'Reached bottom of manual. You may confirm below.');
    }
  }
}

function closeLiveManualModal() {
  document.getElementById('liveManualBackdrop')?.classList.remove('open');
}

function confirmLiveManualRead() {
  _liveManualReadDone = true;
  const cb = document.getElementById('liveModalManualRead');
  const pill = document.getElementById('liveModalManualPill');
  if (cb) {
    cb.disabled = false;
    cb.checked = true;
  }
  if (pill) {
    pill.className = 'pill pill-gain';
    pill.textContent = loc('已阅读', 'Read');
  }
  closeLiveManualModal();
}

async function onTogglePredictionLiveClick() {
  const cfg = (_predictionCache && _predictionCache.config) || {};
  if (cfg.prediction_live_enabled) {
    try {
      const { res, data } = await postJsonApi('/api/prediction/live-mode', { mode: 'paper' });
      if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
      await loadPredictionOverview();
    } catch (err) {
      alert(localizeBackendText(String(err.message || err)));
    }
    return;
  }
  openLiveArmModal('prediction');
}

let _liveArmPredProvider = 'polymarket';

function switchLiveArmPredProvider(prov) {
  _liveArmPredProvider = (prov === 'binance_prediction') ? 'binance_prediction' : 'polymarket';
  _renderLiveArmPredSection();
}

function _renderLiveArmPredSection() {
  const isBn = _liveArmPredProvider === 'binance_prediction';
  const trackSwitch = document.getElementById('liveModalPredTrackSwitch');
  if (trackSwitch) {
    trackSwitch.style.display = 'flex';
    trackSwitch.innerHTML = `<button type="button" class="${!isBn ? 'active' : ''}" onclick="switchLiveArmPredProvider('polymarket')">Polymarket CLOB (Polygon)</button>`
      + `<button type="button" class="${isBn ? 'active' : ''}" onclick="switchLiveArmPredProvider('binance_prediction')">${loc('币安 Web3 预测 (SAPI)', 'Binance Web3 Prediction (SAPI)')}</button>`;
  }
  const titleEl = document.querySelector('#liveArmBackdrop h3');
  if (titleEl) {
    titleEl.textContent = isBn
      ? loc('解锁币安 Web3 预测市场实盘', 'Enable Binance Web3 Prediction Live')
      : loc('解锁 Polymarket 预测市场实盘', 'Enable Polymarket Prediction Live');
  }
  const gatesMap = (_predictionCache && _predictionCache.live_gates) || {};
  const lg = gatesMap[_liveArmPredProvider] || (_predictionCache && _predictionCache.live_gate) || {};
  const passedN = Number(lg.passed_count || 0);
  const totalN = Number(lg.total_checks || 5);
  const vName = isBn ? 'BINANCE WEB3 PREDICTION (SAPI)' : 'POLYMARKET CLOB (EIP-712)';
  const rowEl = document.getElementById('liveModalCredRow');
  if (rowEl) {
    rowEl.innerHTML = `<span>${loc('目标轨道', 'Track')} <b>${vName}</b></span>`
      + `<span class="pill ${lg.live_unlocked ? 'pill-gain' : 'pill-info'}">${loc(`参考就绪度 ${passedN}/${totalN}`, `Readiness ${passedN}/${totalN}`)}</span>`;
  }
  const predGateRow = document.getElementById('liveModalPredGateRow');
  if (predGateRow) {
    const checks = Array.isArray(lg.checks) ? lg.checks : [];
    predGateRow.style.display = 'block';
    predGateRow.innerHTML = checks.length
      ? checks.map(c => {
          const dotCls = c.passed ? 'ok' : (c.advisory ? 'warn' : 'err');
          const tagTxt = c.advisory ? loc('参考', 'Ref') : loc('安全', 'Sec');
          let actionBtn = '';
          if (c.id === 'vault_mfa_key' && !c.passed) {
            const vEnrolled = Boolean(lg.vault_enrolled);
            const vUnsealed = Boolean(lg.vault_unsealed);
            if (vEnrolled && !vUnsealed) {
              actionBtn = `<button type="button" class="apple-gate-action" onclick="closeLiveArmModal(); openSettingsDrawer('security-vault');">${loc('去解封金库', 'Unseal Vault')}</button>`;
            } else if (isBn) {
              actionBtn = `<button type="button" class="apple-gate-action" onclick="jumpToBinanceApiSetup()">${loc('去配置币安 API', 'Set Binance API')}</button>`;
            } else {
              actionBtn = `<button type="button" class="apple-gate-action" onclick="jumpToPolymarketKeySetup('polymarket')">${loc('去录入私钥', 'Add Private Key')}</button>`;
            }
          }
          return `<div class="apple-gate-row">
            <div class="apple-gate-left">
              <span class="apple-dot ${dotCls}"></span>
              <span class="apple-gate-title">${escapeHtml(localizeBackendText(c.title || c.id || ''))}</span>
              <span class="apple-gate-tag">${tagTxt}</span>
            </div>
            <div class="apple-gate-right">
              <div class="apple-gate-val">${escapeHtml(localizeBackendText(c.current || ''))}</div>
              ${actionBtn}
            </div>
          </div>`;
        }).join('')
      : `<div class="muted">${loc('正在同步就绪度参考…', 'Loading readiness metrics...')}</div>`;
  }
  const capLbl = document.getElementById('liveModalCapLabel');
  if (capLbl) {
    capLbl.textContent = isBn
      ? loc('单笔实盘下注上限 (USDT，可自由设定)', 'Max Stake Per Order (USDT, customizable)')
      : loc('单笔实盘下注上限 (USDC，可自由设定)', 'Max Stake Per Order (USDC, customizable)');
  }
}

function openLiveArmModal(scope = 'default') {
  _liveArmScope = scope === 'prediction' ? 'prediction' : 'default';
  const isPred = _liveArmScope === 'prediction';
  const sys = (_lastData && _lastData.system) || {};
  const sv = sys.security_vault || {};
  const enrolled = Boolean(sv.enrolled);
  const sealed = sv.sealed !== false;
  const isCrypto = sys.active_domain === 'crypto';
  const capVal = Number(isCrypto ? (sys.futures_live_capital_cap_usd ?? 100) : (sys.live_tradfi_capital_cap_usd ?? 100));
  const credOk = Boolean(sys.live_credentials_ready);
  const vName = String(sys.venue || 'schwab').toUpperCase();
  const trackSwitch = document.getElementById('liveModalPredTrackSwitch');
  if (isPred) {
    const savedProv = String((_predictionCache && _predictionCache.config && _predictionCache.config.prediction_live_provider) || 'polymarket').toLowerCase();
    _liveArmPredProvider = (savedProv === 'binance_prediction') ? 'binance_prediction' : 'polymarket';
    _renderLiveArmPredSection();
    if (!_predictionCache && typeof loadPredictionOverview === 'function') {
      loadPredictionOverview().then(() => {
        if (_liveArmScope === 'prediction') _renderLiveArmPredSection();
      });
    }
  } else {
    if (trackSwitch) trackSwitch.style.display = 'none';
    const titleEl = document.querySelector('#liveArmBackdrop h3');
    if (titleEl) titleEl.textContent = loc('解锁实盘自动下单', 'Enable Live Auto-Trading');
    const rowEl = document.getElementById('liveModalCredRow');
    if (rowEl) {
      rowEl.innerHTML = `<span>${loc('交易渠道', 'Venue')} <b>${escapeHtml(vName)}</b></span>`
        + (credOk
          ? `<span class="pill pill-gain">${loc('API 凭据已就绪', 'Credentials Ready')}</span>`
          : `<span class="pill pill-loss">${loc('未配置 API 凭据', 'Missing Credentials')}</span>`);
    }
    const predGateRow = document.getElementById('liveModalPredGateRow');
    if (predGateRow) predGateRow.style.display = 'none';
    const capLbl = document.getElementById('liveModalCapLabel');
    if (capLbl) capLbl.textContent = loc('当前渠道实盘资金上限 (USD / USDT，可自由设定)', 'Live Capital Limit (USD / USDT, customizable)');
  }
  const capRow = document.getElementById('liveModalCapRow');
  if (capRow) capRow.style.display = 'block';
  const ulkWrap = document.getElementById('liveModalUnlockAll')?.closest('label');
  if (ulkWrap) ulkWrap.style.display = isPred ? 'none' : 'flex';

  const manualCb = document.getElementById('liveModalManualRead');
  const manualPill = document.getElementById('liveModalManualPill');
  if (manualCb) {
    manualCb.disabled = !_liveManualReadDone;
    manualCb.checked = _liveManualReadDone;
  }
  if (manualPill) {
    manualPill.className = 'pill ' + (_liveManualReadDone ? 'pill-gain' : 'pill-mute');
    manualPill.textContent = _liveManualReadDone ? loc('已阅读', 'Read') : loc('待阅读', 'Required');
  }

  const unenrolledBanner = document.getElementById('liveModalVaultUnenrolledBanner');
  if (unenrolledBanner) unenrolledBanner.style.display = enrolled ? 'none' : 'block';
  const mfaWrap = document.getElementById('liveModalMfaWrap');
  if (mfaWrap) mfaWrap.style.display = enrolled ? 'block' : 'none';
  const unsealWrap = document.getElementById('liveModalUnsealFactorsWrap');
  if (unsealWrap) {
    unsealWrap.style.display = (enrolled && sealed) ? 'block' : 'none';
    if (enrolled && sealed) {
      _populateQaLabels('liveModal', sv);
      switchVaultFactorTab('liveModal', 'password');
    }
  }
  ['liveModalTotpInput', 'liveModalPwdInput', 'liveModalQa1', 'liveModalQa2', 'liveModalPqkeyInput'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = '';
  });
  const capInp = document.getElementById('liveModalCapInput');
  if (capInp) {
    const predCapVal = Number((_predictionCache && _predictionCache.config && _predictionCache.config.prediction_max_stake_usd) ?? 50);
    capInp.value = String(isPred ? predCapVal : capVal);
  }
  const ulk = document.getElementById('liveModalUnlockAll');
  if (ulk) ulk.checked = Boolean(sys.live_unlock_all_strategies);
  const ack = document.getElementById('liveModalAckRisk');
  if (ack) ack.checked = false;
  const phr = document.getElementById('liveModalPhraseInput');
  if (phr) phr.value = '';
  setFeedback('liveModalFeedback', true, '');
  document.getElementById('liveArmBackdrop')?.classList.add('open');
}

function closeLiveArmModal() {
  document.getElementById('liveArmBackdrop')?.classList.remove('open');
}

async function confirmEnableLiveAuto() {
  const sys = (_lastData && _lastData.system) || {};
  const sv = sys.security_vault || {};
  const manualRead = Boolean(document.getElementById('liveModalManualRead')?.checked) && _liveManualReadDone;
  if (!manualRead) {
    setFeedback('liveModalFeedback', false, loc('请先点击上方「阅读实盘交易手册」并完整阅读到底部确认后再开启实盘！', 'Please open and read the Live Trading Manual completely before enabling live mode.'));
    return;
  }
  const capVal = Number(document.getElementById('liveModalCapInput')?.value || 55);
  const unlockAll = Boolean(document.getElementById('liveModalUnlockAll')?.checked);
  const ack = Boolean(document.getElementById('liveModalAckRisk')?.checked);
  const phrase = String(document.getElementById('liveModalPhraseInput')?.value || '').trim();
  const payload = {
    mode: 'live',
    confirm_phrase: phrase,
    acknowledge_risk: ack,
    live_manual_read: true,
    live_capital_cap_usd: capVal,
    prediction_max_stake_usd: capVal,
    prediction_live_provider: _liveArmPredProvider,
    unlock_all_strategies: unlockAll,
  };
  if (sv.enrolled) {
    payload.totp_code = String(document.getElementById('liveModalTotpInput')?.value || '').trim();
    if (sv.sealed !== false) {
      Object.assign(payload, _buildFactorPayload('liveModal'));
    }
  }
  const endpoint = _liveArmScope === 'prediction' ? '/api/prediction/live-mode' : '/api/execution-mode';
  try {
    const { res, data } = await postJsonApi(endpoint, payload);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('解锁失败', 'Failed to arm live mode'));
    closeLiveArmModal();
    if (_liveArmScope === 'prediction') {
      await loadPredictionOverview();
    } else {
      await refresh();
    }
  } catch (err) {
    setFeedback('liveModalFeedback', false, localizeBackendText(String(err.message || err)));
  }
}

let _predLedgerTab = 'positions';
let _predEngineTab = 'routea';
let _routeAState = { loading: false, data: null, lastFetchMs: 0, runningJob: '' };
let _predExpandedIds = new Set();
let _predTickTimer = null;
let _predPollTimer = null;

function _parseUtcIsoMs(iso) {
  const s = String(iso || '').trim();
  if (!s) return NaN;
  const hasTz = /(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(s);
  return Date.parse(hasTz ? s : s + 'Z');
}

function _computePredWindowClock(startIso, endIso, ivSec, fallbackRemSec, fallbackStarted, nowMs) {
  const now = Number.isFinite(nowMs) ? nowMs : Date.now();
  const iv = Math.max(60, Number(ivSec || 300));
  const stMs = _parseUtcIsoMs(startIso);
  const edMs = _parseUtcIsoMs(endIso);
  if (Number.isFinite(edMs)) {
    if (Number.isFinite(stMs) && now < stMs) {
      const remStart = Math.max(0, Math.ceil((stMs - now) / 1000));
      return { phase: 'upcoming', remSec: remStart, pct: 100 };
    }
    const remEnd = Math.max(0, Math.floor((edMs - now) / 1000));
    if (remEnd <= 0) {
      return { phase: 'settling', remSec: 0, pct: 0 };
    }
    return { phase: 'live', remSec: remEnd, pct: Math.max(0, Math.min(100, (remEnd / iv) * 100)) };
  }
  const fb = Math.max(0, Math.floor(Number(fallbackRemSec || 0)));
  if (!fallbackStarted) return { phase: 'upcoming', remSec: fb, pct: 100 };
  if (fb <= 0) return { phase: 'settling', remSec: 0, pct: 0 };
  return { phase: 'live', remSec: fb, pct: Math.max(0, Math.min(100, (fb / iv) * 100)) };
}

function _formatPredClockText(clk) {
  const rem = Math.max(0, Number(clk.remSec || 0));
  const mm = String(Math.floor(rem / 60)).padStart(2, '0');
  const ss = String(rem % 60).padStart(2, '0');
  if (clk.phase === 'upcoming') return `${loc('距开盘', 'Opens')} ${mm}:${ss}`;
  if (clk.phase === 'settling') return loc('等待结算', 'Settling');
  return `${loc('剩', 'Left')} ${mm}:${ss}`;
}

function _ensurePredTimers() {
  if (!_predTickTimer) {
    _predTickTimer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      const pane = document.getElementById('partitionPredictionView');
      if (!pane || pane.style.display === 'none') return;
      const nowMs = Date.now();
      document.querySelectorAll('.pred-cd-live[data-end-iso]').forEach(el => {
        const startIso = el.getAttribute('data-start-iso') || '';
        const endIso = el.getAttribute('data-end-iso') || '';
        const ivSec = Math.max(60, Number(el.getAttribute('data-iv-sec') || 300));
        const fbStarted = el.getAttribute('data-started') === '1';
        if (!endIso) return;
        const clk = _computePredWindowClock(startIso, endIso, ivSec, 0, fbStarted, nowMs);
        el.textContent = _formatPredClockText(clk);
        el.classList.toggle('urgent', clk.phase === 'live' && clk.remSec > 0 && clk.remSec <= 60);
        el.classList.toggle('live', clk.phase === 'live' && clk.remSec > 60);
        const bar = el.parentElement && el.parentElement.querySelector('.pred-cd-bar > span');
        if (bar) {
          bar.style.width = `${clk.pct.toFixed(1)}%`;
        }
      });
    }, 1000);
  }
  if (!_predPollTimer) {
    _predPollTimer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      const pane = document.getElementById('partitionPredictionView');
      if (!pane || pane.style.display === 'none') return;
      const st = _predictionCache && _predictionCache.auto_status;
      if (st && (st.running || st.enabled)) {
        loadPredictionOverview();
      }
    }, 1500);
  }
}

function onPredSearchInput(val) {
  const clearBtn = document.getElementById('predClearSearchBtn');
  if (clearBtn) clearBtn.style.display = val ? 'inline-block' : 'none';
  if (_curPredHorizon === 'route_a_events' && _predictionCache) {
    renderPredictionOverview(_predictionCache);
  }
}

function setPredEventFilter(mode) {
  _predEventFilter = mode === 'edge_only' ? 'edge_only' : 'all_events';
  document.querySelectorAll('#predStrategySeg button[data-eflt]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.eflt === _predEventFilter);
  });
  if (_predictionCache) {
    renderPredictionOverview(_predictionCache);
  }
}

function clearPredSearch() {
  const inp = document.getElementById('predSearchInput');
  const btn = document.getElementById('predClearSearchBtn');
  if (inp) inp.value = '';
  if (btn) btn.style.display = 'none';
  if (_curPredHorizon === 'route_a_events' && _predictionCache) {
    renderPredictionOverview(_predictionCache);
  } else {
    scanPrediction(false);
  }
}

let _predLabSymbol = 'BTCUSDT';
let _predLabWindows = 240;
let _predBacktestRunning = false;
let _predArbScanning = false;
let _predClobPreview = null;
function _readBoolPref(key, fallback = false) {
  try {
    const v = localStorage.getItem(key);
    if (v === '1' || v === 'true') return true;
    if (v === '0' || v === 'false') return false;
  } catch (_) {}
  return fallback;
}

function _writeBoolPref(key, val) {
  try { localStorage.setItem(key, val ? '1' : '0'); } catch (_) {}
}

let _prismMakeState = { status: null, backtest: null, loading: false, btRunning: false, lastFetchMs: 0 };
let _autopilotCenterState = { data: null, domain: 'tradfi', loading: false, busyJob: '', lastFetchMs: 0, fetchedAtMs: 0 };
let _autopilotModalTickTimer = null;
let _autopilotModalSyncTimer = null;

function _stopAutopilotModalTimers() {
  if (_autopilotModalTickTimer) { clearInterval(_autopilotModalTickTimer); _autopilotModalTickTimer = null; }
  if (_autopilotModalSyncTimer) { clearInterval(_autopilotModalSyncTimer); _autopilotModalSyncTimer = null; }
}

function _startAutopilotModalTimers() {
  _stopAutopilotModalTimers();
  _autopilotModalTickTimer = setInterval(() => {
    if (typeof document !== 'undefined' && document.hidden) return;
    const bd = document.getElementById('autopilotModalBackdrop');
    if (!bd || !bd.classList.contains('open')) { _stopAutopilotModalTimers(); return; }
    const c = _autopilotCenterState.data;
    if (!c || c.global_paused || c.domain_paused) return;
    const elapsedSec = Math.max(0, Math.floor((Date.now() - (_autopilotCenterState.fetchedAtMs || Date.now())) / 1000));
    document.querySelectorAll('#autopilotModalBody [data-mc-cd-job]').forEach(el => {
      const baseRem = Number(el.getAttribute('data-base-rem') || 0);
      const iv = Math.max(5, Number(el.getAttribute('data-iv') || 60));
      const isRun = el.getAttribute('data-running') === '1';
      if (isRun) return;
      const rem = Math.max(0, baseRem - elapsedSec);
      const pct = Math.max(4, Math.min(100, ((iv - rem) / iv) * 100));
      const txtEl = el.querySelector('.mc-cd-rem-txt');
      const barEl = el.querySelector('.mc-cd-fill');
      if (txtEl) txtEl.textContent = rem > 0 ? `${rem}s` : loc('即将触发', 'Due');
      if (barEl) barEl.style.width = `${pct.toFixed(1)}%`;
    });
  }, 1000);
  _autopilotModalSyncTimer = setInterval(() => {
    if (typeof document !== 'undefined' && document.hidden) return;
    const bd = document.getElementById('autopilotModalBackdrop');
    if (!bd || !bd.classList.contains('open')) { _stopAutopilotModalTimers(); return; }
    loadAutopilotCenter(_autopilotCenterState.domain || _getCurrentAutopilotDomain());
  }, 4000);
}

function _getCurrentAutopilotDomain() {
  const sysTrack = (_lastData && _lastData.system && _lastData.system.market_track)
    || (_settingsSnap && _settingsSnap.config && _settingsSnap.config.market_track)
    || '';
  if (sysTrack && sysTrack !== 'crypto_spot') return 'tradfi';
  const predPane = document.getElementById('partitionPredictionView');
  if (predPane && predPane.style.display !== 'none') return 'prediction';
  const cryptoPane = document.getElementById('partitionCryptoDerivView');
  if (cryptoPane && cryptoPane.style.display !== 'none') return 'crypto';
  return sysTrack === 'crypto_spot' ? 'crypto' : 'tradfi';
}

function _autopilotDomainMeta(dom) {
  if (dom === 'tradfi') {
    return {
      tag: 'US EQUITIES · MISSION CONTROL',
      iconSvg: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M3 20h18"/><path d="M5 16l4-5 4 3 6-8"/><circle cx="19" cy="6" r="1.5" fill="currentColor"/></svg>',
      title: loc('传统金融 · 美股自动化调度中心', 'TradFi · US Equities Autopilot Center'),
      sub: loc('独立调度美股纯数学 CTA 核心主区与 LLM大模型科研调度中枢全自动闭环 · 与加密/预测严格分区隔离', 'Domain-isolated orchestration for US Equities Pure-Math CTA & LLM Research Dispatcher'),
      llmLabel: loc('红蓝投委会允许后台调大模型', 'Auto-LLM for IC Debate'),
      pauseBtn: loc('暂停美股调度', 'Pause TradFi'),
      resumeBtn: loc('恢复美股调度', 'Resume TradFi'),
      igniteBtn: loc('全区一键点火', 'Run All TradFi'),
      runningTag: loc('美股调度中枢运行中', 'TradFi Core Online'),
      pausedTag: loc('美股调度中枢已暂停', 'TradFi Core Paused'),
    };
  }
  if (dom === 'crypto') {
    return {
      tag: 'CRYPTO PERPS · MISSION CONTROL',
      iconSvg: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 21 7 21 17 12 22 3 17 3 7"/><polyline points="3.3 7 12 12 20.7 7"/><line x1="12" y1="22" x2="12" y2="12"/></svg>',
      title: loc('加密货币衍生品自动化调度中心', 'Crypto Derivatives Autopilot Center'),
      sub: loc('独立调度多所永续行情矩阵、Alpha-X 引擎、跨三所费率套利与杠杆压力测试 · 与美股严格分区隔离', 'Domain-isolated 7x24 orchestration for Crypto Matrix, Alpha-X, 3-Venue Funding Arb & Leverage Stress'),
      llmLabel: loc('允许后台自动调大模型', 'Auto-LLM'),
      pauseBtn: loc('暂停加密调度', 'Pause Crypto'),
      resumeBtn: loc('恢复加密调度', 'Resume Crypto'),
      igniteBtn: loc('全区一键点火', 'Run All Crypto'),
      runningTag: loc('加密调度中枢运行中', 'Crypto Core Online'),
      pausedTag: loc('加密调度中枢已暂停', 'Crypto Core Paused'),
    };
  }
  return {
    tag: 'PREDICTION · MISSION CONTROL',
    iconSvg: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 3v4M12 17v4M3 12h4M17 12h4"/><circle cx="12" cy="12" r="2.2" fill="currentColor"/></svg>',
    title: loc('预测市场自动化调度中心', 'Prediction Markets Autopilot Center'),
    sub: loc('独立调度组合套利雷达、5m 校准、CLOB 门禁、PrismMake 高频做市与 PrismMind 5-Agent 研投 · 与美股严格分区隔离', 'Domain-isolated 7x24 orchestration for Prediction Arb, Calibration, CLOB Gate, PrismMake & PrismMind'),
    llmLabel: loc('允许后台自动调大模型', 'Auto-LLM Debate'),
    pauseBtn: loc('暂停预测调度', 'Pause Prediction'),
    resumeBtn: loc('恢复预测调度', 'Resume Prediction'),
    igniteBtn: loc('全区一键点火', 'Run All Prediction'),
    runningTag: loc('预测调度中枢运行中', 'Prediction Core Online'),
    pausedTag: loc('预测调度中枢已暂停', 'Prediction Core Paused'),
  };
}
function openAutopilotModal(explicitDomain = '') {
  const dom = ['tradfi', 'crypto', 'prediction'].includes(explicitDomain)
    ? explicitDomain
    : _getCurrentAutopilotDomain();
  if (_autopilotCenterState.domain !== dom) {
    _autopilotCenterState.domain = dom;
    _autopilotCenterState.data = null;
  }
  const bd = document.getElementById('autopilotModalBackdrop');
  if (bd) bd.classList.add('open');
  renderAutopilotModal();
  loadAutopilotCenter(dom);
  _startAutopilotModalTimers();
}

function closeAutopilotModal() {
  _stopAutopilotModalTimers();
  document.getElementById('autopilotModalBackdrop')?.classList.remove('open');
}

function renderAutopilotModal() {
  const c = _autopilotCenterState.data;
  const dom = _autopilotCenterState.domain || _getCurrentAutopilotDomain();
  const meta = _autopilotDomainMeta(dom);
  const sheetEl = document.getElementById('autopilotModalSheet');
  if (sheetEl) sheetEl.setAttribute('data-domain', dom);
  const icoEl = document.getElementById('autopilotDomainIcon');
  if (icoEl) pqSetHtml(icoEl, meta.iconSvg);
  const tagEl = document.getElementById('autopilotDomainTag');
  if (tagEl) tagEl.textContent = meta.tag;
  const titleEl = document.getElementById('autopilotModalTitle');
  const subEl = document.getElementById('autopilotModalSub');
  if (titleEl) titleEl.textContent = meta.title;
  if (subEl) subEl.textContent = meta.sub;

  const dot = document.getElementById('topAutopilotDot');
  if (dot && c) {
    const isPaused = Boolean(c.global_paused || c.domain_paused);
    dot.className = `ap-top-ico ${isPaused ? 'warn' : 'ok'}`;
  }
  const bd = document.getElementById('autopilotModalBackdrop');
  const body = document.getElementById('autopilotModalBody');
  if (!bd || !body || !bd.classList.contains('open')) return;

  const built = _buildAutopilotCenterParts();
  if (!built) {
    pqSetHtml(body, _renderAutopilotCenterPanel());
    return;
  }

  // 若当前域与语言的骨架已在 DOM 中，仅局部原地更新变化槽位：
  // 中间拓扑 SVG 节点绝对不从 document 拔出再插回，彻底消除每 4 秒 CSS 流动动画卡顿重启！
  const existingWrap = body.querySelector('.mc-wrap');
  if (
    existingWrap
    && existingWrap.getAttribute('data-mc-dom') === built.dom
    && existingWrap.getAttribute('data-mc-lang') === built.lang
  ) {
    const cmdSlot = existingWrap.querySelector('[data-mc-slot="cmd"]');
    if (cmdSlot) pqSetHtml(cmdSlot, built.cmdHtml);
    const gaugeSlot = existingWrap.querySelector('[data-mc-slot="gauge"]');
    if (gaugeSlot) pqSetHtml(gaugeSlot, built.gaugeHtml);
    const feedSlot = existingWrap.querySelector('[data-mc-slot="feed"]');
    if (feedSlot) pqSetHtml(feedSlot, built.feedPanelHtml);
    const groupsSlot = existingWrap.querySelector('[data-mc-slot="groups"]');
    if (groupsSlot) pqSetHtml(groupsSlot, built.groupsHtml);
    const topoPanel = existingWrap.querySelector('.mc-topo-panel');
    if (topoPanel) _patchAutopilotTopologyInPlace(topoPanel, built.dom, built.jobs, built.pausedDom);
    return;
  }

  pqSetHtml(body, _renderAutopilotCenterPanel());
}

function setPredEngineTab(tab) {
  const allowed = ['routea', 'prismmake', 'calibration', 'arbitrage', 'livegate'];
  _predEngineTab = allowed.includes(tab) ? tab : 'routea';
  document.querySelectorAll('#predEngineTabs button').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.etab === _predEngineTab);
  });
  if (_predEngineTab === 'routea') {
    loadRouteAStatus(true);
  } else if (_predEngineTab === 'prismmake') {
    loadPrismMakeStatus();
  }
  if (_predictionCache) renderPredictionEnginePanel(_predictionCache, true);
}

const _predArchiveState = {
  selectedFile: '',
  loading: false,
  cache: {},
  error: '',
};

async function loadPredArchiveDetail(filename, force = false) {
  const fname = String(filename || '').trim();
  if (!fname) return;
  _predArchiveState.selectedFile = fname;
  _predArchiveState.error = '';
  if (!force && _predArchiveState.cache[fname]) {
    if (_predictionCache && _predLedgerTab === 'archives') renderPredictionLedgerPanel(_predictionCache, true);
    return;
  }
  _predArchiveState.loading = true;
  if (_predictionCache && _predLedgerTab === 'archives') renderPredictionLedgerPanel(_predictionCache, true);
  try {
    const res = await fetch(`/api/prediction/ledger/archive?file=${encodeURIComponent(fname)}`, { cache: 'no-store' });
    const d = await readJsonSafe(res);
    if (!res.ok || !d || !d.ok) {
      _predArchiveState.error = (d && d.error) ? String(d.error) : `HTTP ${res.status}`;
    } else {
      _predArchiveState.cache[fname] = d;
    }
  } catch (err) {
    _predArchiveState.error = String(err && err.message ? err.message : err);
  } finally {
    _predArchiveState.loading = false;
    if (_predictionCache && _predLedgerTab === 'archives') renderPredictionLedgerPanel(_predictionCache, true);
  }
}

function setPredLedgerTab(tab) {
  if (tab === 'autopilot') {
    openAutopilotModal();
    return;
  }
  if (['routea', 'prismmake', 'calibration', 'arbitrage', 'livegate'].includes(tab)) {
    setPredEngineTab(tab);
    return;
  }
  const allowed = ['positions', 'settled', 'autolog', 'archives'];
  _predLedgerTab = allowed.includes(tab) ? tab : 'positions';
  document.querySelectorAll('#predLedgerTabs button').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.tab === _predLedgerTab);
  });
  if (_predLedgerTab === 'archives' && _predictionCache) {
    const archList = Array.isArray(_predictionCache.archived_ledgers) ? _predictionCache.archived_ledgers : [];
    const targetFile = _predArchiveState.selectedFile || (archList[0] && archList[0].filename) || '';
    if (targetFile && !_predArchiveState.cache[targetFile]) {
      loadPredArchiveDetail(targetFile, false);
    }
  }
  if (_predictionCache) renderPredictionLedgerPanel(_predictionCache, true);
}

let _autopilotCtrlSeq = 0;

async function loadAutopilotCenter(explicitDomain = '') {
  const dom = ['tradfi', 'crypto', 'prediction'].includes(explicitDomain)
    ? explicitDomain
    : (_autopilotCenterState.domain || _getCurrentAutopilotDomain());
  _autopilotCenterState.domain = dom;
  if (_autopilotCenterState.loading) return;
  _autopilotCenterState.loading = true;
  const reqSeq = _autopilotCtrlSeq;
  try {
    const res = await fetch(`/api/autopilot/center?domain=${encodeURIComponent(dom)}`, { cache: 'no-store' });
    const d = await readJsonSafe(res);
    // 若请求在途期间用户触发了开关/暂停等写操作，丢弃过期的旧轮询快照避免把开关盖回旧状态
    if (res.ok && d.ok && reqSeq === _autopilotCtrlSeq) {
      _autopilotCenterState.data = d;
      _autopilotCenterState.lastFetchMs = Date.now();
      _autopilotCenterState.fetchedAtMs = Date.now();
      if (typeof d.mind_auto_llm === 'boolean') _writeBoolPref('pq-autopilot-auto-llm', d.mind_auto_llm);
      if (typeof d.mind_debate_use_llm === 'boolean') _writeBoolPref('pq-prismmind-use-llm', d.mind_debate_use_llm);
    }
  } catch (_) {}
  _autopilotCenterState.loading = false;
  if (reqSeq === _autopilotCtrlSeq) {
    renderAutopilotModal();
  }
}

function _formatAutopilotNotif(action, jobId, extra, data) {
  const act = String(action || '');
  const jobs = (_autopilotCenterState.data && Array.isArray(_autopilotCenterState.data.jobs)) ? _autopilotCenterState.data.jobs : [];
  const jobObj = jobs.find(j => j.id === jobId);
  const jobName = jobObj ? loc(jobObj.label_cn, jobObj.label_en) : jobId;
  const dom = (extra && extra.domain) || _autopilotCenterState.domain || 'tradfi';
  const domTitle = _autopilotDomainMeta(dom).title;
  if (act === 'set_mind_auto_llm') {
    const on = Boolean(extra && extra.enabled);
    return {
      title: loc('设置已更改', 'Setting Updated'),
      body: on
        ? loc('「允许后台自动调大模型」设置已更改为：已开启', 'Setting "Auto-LLM Debate" changed to: Enabled')
        : loc('「允许后台自动调大模型」设置已更改为：已关闭（使用 $0 本地引擎）', 'Setting "Auto-LLM Debate" changed to: Disabled ($0 local engine)'),
    };
  }
  if (act === 'set_mind_debate_llm') {
    const on = Boolean(extra && extra.enabled);
    return {
      title: loc('设置已更改', 'Setting Updated'),
      body: on
        ? loc('「5-Agent 研投使用云端/Ollama 大模型」设置已更改为：已开启', 'Setting "5-Agent Cloud/Ollama LLM" changed to: Enabled')
        : loc('「5-Agent 研投使用云端/Ollama 大模型」设置已更改为：已关闭（使用 $0 本地引擎）', 'Setting "5-Agent Cloud/Ollama LLM" changed to: Disabled ($0 local engine)'),
    };
  }
  if (act === 'pause_domain') {
    return {
      title: loc('调度设置已更改', 'Autopilot Setting Updated'),
      body: loc(`「${domTitle}」已更改为：已暂停（不影响其他市场分区）`, `"${domTitle}" changed to: Paused (other market domains unaffected)`),
    };
  }
  if (act === 'resume_domain') {
    return {
      title: loc('调度设置已更改', 'Autopilot Setting Updated'),
      body: loc(`「${domTitle}」已更改为：全自动运行中`, `"${domTitle}" changed to: Running`),
    };
  }
  if (act === 'run_domain_now') {
    const qn = Number((data && data.queued_count) || 0);
    return {
      title: loc('全区调度已点火', 'Domain Autopilot Ignited'),
      body: loc(`「${domTitle}」已并发触发 ${qn} 项引擎立即执行`, `"${domTitle}" dispatched ${qn} engines concurrently`),
    };
  }
  if (act === 'pause_all') {
    return {
      title: loc('调度设置已更改', 'Autopilot Setting Updated'),
      body: loc('「全自动调度总开关」已更改为：全部暂停', 'Global Autopilot switch changed to: Paused'),
    };
  }
  if (act === 'resume_all') {
    return {
      title: loc('调度设置已更改', 'Autopilot Setting Updated'),
      body: loc('「全自动调度总开关」已更改为：全部恢复运行', 'Global Autopilot switch changed to: Running'),
    };
  }
  if (act === 'pause_job') {
    return {
      title: loc('调度设置已更改', 'Autopilot Setting Updated'),
      body: loc(`作业「${jobName}」状态已更改为：已暂停`, `Job "${jobName}" changed to: Paused`),
    };
  }
  if (act === 'resume_job') {
    return {
      title: loc('调度设置已更改', 'Autopilot Setting Updated'),
      body: loc(`作业「${jobName}」状态已更改为：全自动运行中`, `Job "${jobName}" changed to: Running`),
    };
  }
  if (act === 'run_now') {
    const tail = data && data.summary ? `（${data.summary}）` : '';
    return {
      title: loc('作业已手动触发', 'Job Triggered'),
      body: loc(`已立即执行「${jobName}」${tail}`, `Executed "${jobName}" now${tail}`),
    };
  }
  return {
    title: loc(data && data.title ? data.title : '设置已更改', 'Setting Updated'),
    body: String((data && (data.summary || data.error)) || loc('设置已保存生效', 'Settings saved')),
  };
}

async function controlAutopilotCenter(action, jobId = '', extra = {}) {
  const dom = (extra && extra.domain) || _autopilotCenterState.domain || _getCurrentAutopilotDomain();
  _autopilotCtrlSeq += 1;
  const mySeq = _autopilotCtrlSeq;
  _autopilotCenterState.busyJob = jobId || action;
  const prevAutoLlm = _autopilotCenterState.data ? _autopilotCenterState.data.mind_auto_llm : undefined;
  const prevDebateLlm = _autopilotCenterState.data ? _autopilotCenterState.data.mind_debate_use_llm : undefined;
  if (action === 'set_mind_auto_llm') {
    const nextOn = Boolean(extra && extra.enabled);
    _writeBoolPref('pq-autopilot-auto-llm', nextOn);
    if (_autopilotCenterState.data) _autopilotCenterState.data.mind_auto_llm = nextOn;
  } else if (action === 'set_mind_debate_llm') {
    const nextOn = Boolean(extra && extra.enabled);
    _writeBoolPref('pq-prismmind-use-llm', nextOn);
    if (_autopilotCenterState.data) _autopilotCenterState.data.mind_debate_use_llm = nextOn;
  }
  renderAutopilotModal();
  try {
    const { res, data } = await postJsonApi(
      '/api/autopilot/control',
      Object.assign({ action, job_id: jobId, domain: dom }, extra),
      45000
    );
    if (!res.ok || !data || !data.ok) {
      // 请求失败时回滚乐观状态
      if (mySeq === _autopilotCtrlSeq && _autopilotCenterState.data) {
        if (action === 'set_mind_auto_llm' && typeof prevAutoLlm === 'boolean') {
          _autopilotCenterState.data.mind_auto_llm = prevAutoLlm;
          _writeBoolPref('pq-autopilot-auto-llm', prevAutoLlm);
        }
        if (action === 'set_mind_debate_llm' && typeof prevDebateLlm === 'boolean') {
          _autopilotCenterState.data.mind_debate_use_llm = prevDebateLlm;
          _writeBoolPref('pq-prismmind-use-llm', prevDebateLlm);
        }
      }
    } else if (data && data.center && mySeq === _autopilotCtrlSeq) {
      _autopilotCenterState.data = data.center;
      _autopilotCenterState.lastFetchMs = Date.now();
      _autopilotCenterState.fetchedAtMs = Date.now();
      if (typeof data.center.mind_auto_llm === 'boolean') _writeBoolPref('pq-autopilot-auto-llm', data.center.mind_auto_llm);
      if (typeof data.center.mind_debate_use_llm === 'boolean') _writeBoolPref('pq-prismmind-use-llm', data.center.mind_debate_use_llm);
    } else if (mySeq === _autopilotCtrlSeq) {
      await loadAutopilotCenter(dom);
    }
    if (action === 'run_domain_now') {
      setTimeout(() => {
        loadAutopilotCenter(dom);
      }, 2200);
    }
    if (action === 'run_now' && String(jobId).startsWith('tradfi_')) {
      if (typeof refresh === 'function') refresh();
    }
    if (typeof pushNotification === 'function') {
      const ok = Boolean(res.ok && data && data.ok);
      const msg = ok
        ? _formatAutopilotNotif(action, jobId, Object.assign({ domain: dom }, extra), data)
        : { title: loc('设置更改失败', 'Update Failed'), body: String((data && data.error) || loc('请稍后重试', 'Please retry')) };
      pushNotification({
        category: 'system',
        level: ok ? 'ok' : 'warn',
        title: msg.title,
        body: msg.body,
        source: 'Autopilot',
      });
    }
  } catch (_) {}
  _autopilotCenterState.busyJob = '';
  renderAutopilotModal();
}

async function loadRouteAStatus(forceRedraw = false) {
  if (_routeAState.loading) return;
  _routeAState.loading = true;
  try {
    const res = await fetch('/api/prediction/route-a/status', { cache: 'no-store' });
    const d = await readJsonSafe(res);
    if (res.ok && d.ok) {
      _routeAState.data = d;
      _routeAState.lastFetchMs = Date.now();
    }
  } catch (_) {}
  _routeAState.loading = false;
  if (_predictionCache && forceRedraw) {
    renderPredictionOverview(_predictionCache);
  } else if (_predictionCache && _predEngineTab === 'routea') {
    renderPredictionEnginePanel(_predictionCache, true);
  }
}

async function switchPredictionAlphaMode(mode) {
  const target = mode === 'legacy_5m_twap' ? 'legacy_5m_twap' : 'route_a_multi_alpha';
  try {
    const { res, data } = await postJsonApi('/api/prediction/auto-toggle', { alpha_mode: target });
    if (res.ok && data.ok) {
      if (typeof pushNotification === 'function') {
        pushNotification({
          category: 'system',
          level: 'ok',
          title: loc('预测策略引擎已切换', 'Prediction Alpha Mode Switched'),
          body: target === 'route_a_multi_alpha'
            ? loc('已切换至 Route A 多支柱真 Alpha（Deribit 期权曲面 + 慢盘官方 LP + PrismMind 慢盘执行 + 真完备集套利）。', 'Switched to Route A Multi-Alpha (Deribit Surface + Slow LP + PrismMind + Verified Arb).')
            : loc('已切换至 5m 亚式 60s TWAP 观测/交易模式。', 'Switched to 5m Asian 60s TWAP mode.'),
          source: 'Route A',
        });
      }
      await loadRouteAStatus(true);
      await loadPredictionOverview();
    }
  } catch (_) {}
}

async function triggerRouteAJob(jobId) {
  if (_routeAState.runningJob) return;
  _routeAState.runningJob = jobId;
  if (_predictionCache && _predEngineTab === 'routea') renderPredictionEnginePanel(_predictionCache, true);
  try {
    const { res, data } = await postJsonApi('/api/autopilot/control', { action: 'run_now', job_id: jobId, domain: 'prediction' }, 45000);
    if (res.ok && data.ok && typeof pushNotification === 'function') {
      pushNotification({
        category: 'system',
        level: 'ok',
        title: loc('支柱刷新完成', 'Alpha Pillar Refreshed'),
        body: localizeBackendText(String(data.summary || jobId)),
        source: 'Route A',
      });
    }
  } catch (_) {}
  _routeAState.runningJob = '';
  await loadRouteAStatus(true);
  await loadPredictionOverview();
}

async function loadPrismMakeStatus() {
  if (_prismMakeState.loading) return;
  _prismMakeState.loading = true;
  try {
    const res = await fetch('/api/prism-make/status', { cache: 'no-store' });
    const d = await readJsonSafe(res);
    if (res.ok && d.ok) {
      _prismMakeState.status = d;
      if (d.auto_backtest) _prismMakeState.backtest = d.auto_backtest;
      _prismMakeState.lastFetchMs = Date.now();
    }
  } catch (_) {}
  _prismMakeState.loading = false;
  if (_predictionCache && _predEngineTab === 'prismmake') renderPredictionEnginePanel(_predictionCache, true);
}

async function startPrismMakeWs() {
  try {
    const { res, data } = await postJsonApi('/api/prism-make/ws-start', {});
    if (res.ok && data.ok) {
      if (typeof pushNotification === 'function') {
        pushNotification({ category: 'system', level: 'ok', title: loc('PrismMake 双路 WS 已启动', 'PrismMake Dual-WS Started'), body: loc('已后台拉起 Binance + Polymarket CLOB 毫秒级流引擎。', 'Binance + Polymarket CLOB WebSocket streams started.'), source: 'PrismMake' });
      }
      await loadPrismMakeStatus();
    }
  } catch (_) {}
}

async function runPrismMakeBacktestUI() {
  if (_prismMakeState.btRunning) return;
  _prismMakeState.btRunning = true;
  if (_predictionCache) renderPredictionLedgerPanel(_predictionCache);
  try {
    const { res, data } = await postJsonApi('/api/prism-make/backtest', { order_size_shares: 10, max_inventory_shares: 30 }, 45000);
    if (res.ok && data.ok) {
      _prismMakeState.backtest = data;
      if (typeof pushNotification === 'function') {
        pushNotification({ category: 'system', level: 'info', title: loc('PrismMake 因果 L2 回测完成', 'PrismMake Causal L2 Backtest Done'), body: loc(`已验证 ${data.markets_tested} 个真实市场 (${data.total_raw_frames} 帧 L2) · 零未来函数`, `Audited ${data.markets_tested} markets (${data.total_raw_frames} L2 frames)`), source: 'PrismMake' });
      }
    }
  } catch (_) {}
  _prismMakeState.btRunning = false;
  if (_predictionCache && _predEngineTab === 'prismmake') renderPredictionEnginePanel(_predictionCache, true);
}

async function scanPredArbitrage() {
  if (_predArbScanning) return;
  _predArbScanning = true;
  if (_predictionCache) renderPredictionEnginePanel(_predictionCache, true);
  const meta = document.getElementById('predScanMeta');
  if (meta) meta.textContent = loc('正在扫描 Polymarket 多候选完备集与跨期/行权价逻辑倒挂…', 'Scanning Complete-Set & Monotonicity arbs...');
  try {
    const { res, data: d } = await postJsonApi('/api/prediction/arb-scan', { max_events: 40, target_stake_usd: 100, fee_bps: 40 }, 35000);
    if (!res.ok || !d.ok) throw new Error(d.error || 'Arb scan failed');
    if (_predictionCache) _predictionCache.arb_scan = d;
    await loadPredictionOverview();
    if (meta) {
      meta.textContent = loc(
        `组合套利扫描完成：${d.events_scanned} 场多候选事件 · 可执行无风险机会 ${d.executable_count} 组`,
        `Arb scan done: ${d.events_scanned} events · ${d.executable_count} executable arbs`
      );
    }
  } catch (err) {
    if (meta) meta.textContent = String(err.message || err);
  } finally {
    _predArbScanning = false;
    if (_predictionCache) renderPredictionEnginePanel(_predictionCache, true);
  }
}

async function executePredArbBasket(arbId) {
  const meta = document.getElementById('predScanMeta');
  try {
    const { res, data: d } = await postJsonApi('/api/prediction/arb-execute', { arb_id: arbId, stake_usd: 50 });
    if (!res.ok || !d.ok) throw new Error(d.error || d.reason || 'Arb basket failed');
    await loadPredictionOverview();
    if (meta) {
      const bk = d.basket || {};
      meta.textContent = loc(
        `已完成成套多腿套利模拟建仓：成本 ${fmtUsd(bk.cost_usd || 0)} · 保底锁定 ${fmtSignedUsd(bk.locked_profit_usd || 0)}`,
        `Paper arb basket filled: cost ${fmtUsd(bk.cost_usd || 0)} · locked ${fmtSignedUsd(bk.locked_profit_usd || 0)}`
      );
    }
  } catch (err) {
    if (meta) meta.textContent = String(err.message || err);
  }
}

async function previewPredClobOrder() {
  const meta = document.getElementById('predScanMeta');
  try {
    const { res, data: d } = await postJsonApi('/api/prediction/clob-preview', { side: 'BUY', stake_usd: 10 });
    if (!res.ok || !d.ok) throw new Error(d.error || 'Preview failed');
    _predClobPreview = d;
    if (_predictionCache && d.gate) _predictionCache.live_gate = d.gate;
    if (_predictionCache) renderPredictionEnginePanel(_predictionCache, true);
    if (meta) meta.textContent = d.message || loc('已生成 EIP-712 Maker Post-Only 演练单', 'EIP-712 Maker preview generated');
  } catch (err) {
    if (meta) meta.textContent = String(err.message || err);
  }
}

function setPredLabSymbol(sym) {
  _predLabSymbol = String(sym || 'BTCUSDT').toUpperCase();
  if (_predictionCache) renderPredictionEnginePanel(_predictionCache, true);
}

function setPredLabWindows(winN) {
  _predLabWindows = Math.max(40, Math.min(600, Number(winN) || 240));
  if (_predictionCache) renderPredictionEnginePanel(_predictionCache, true);
}

async function runPredBacktest() {
  if (_predBacktestRunning) return;
  _predBacktestRunning = true;
  if (_predictionCache) renderPredictionEnginePanel(_predictionCache, true);
  const meta = document.getElementById('predScanMeta');
  if (meta) {
    meta.textContent = loc(
      `正在基于币安真实历史 1m K 线运行 ${_predLabSymbol} ${_predLabWindows} 场 Walk-Forward 回测…`,
      `Running ${_predLabSymbol} ${_predLabWindows}-window Walk-Forward backtest...`
    );
  }
  try {
    const { res, data: d } = await postJsonApi('/api/prediction/backtest', {
      symbol: _predLabSymbol,
      windows: _predLabWindows,
      slippage_bps: 120,
    }, 45000);
    if (!res.ok || !d.ok) throw new Error(d.error || 'Backtest failed');
    if (_predictionCache) {
      _predictionCache.calibration_report = d;
    }
    await loadPredictionOverview();
    if (meta) {
      meta.textContent = loc(
        `回测完成：${d.symbol} ${d.windows_evaluated} 场 · Student-t Brier ${d.metrics.student_t_brier.toFixed(4)} vs BSM ${d.metrics.gaussian_bsm_brier.toFixed(4)}`,
        `Backtest done: ${d.symbol} ${d.windows_evaluated}w · t-Jump Brier ${d.metrics.student_t_brier.toFixed(4)}`
      );
    }
  } catch (err) {
    if (meta) meta.textContent = String(err.message || err);
  } finally {
    _predBacktestRunning = false;
    if (_predictionCache) renderPredictionEnginePanel(_predictionCache, true);
  }
}

function togglePredMacroDetail(marketId) {
  const id = String(marketId || '');
  if (!id) return;
  if (_predExpandedIds.has(id)) _predExpandedIds.delete(id);
  else _predExpandedIds.add(id);
  const tr = document.getElementById('pred-det-' + id);
  if (tr) tr.style.display = _predExpandedIds.has(id) ? '' : 'none';
}

let _curPredSection = 'markets';
try {
  const _savedPs = sessionStorage.getItem('pq-pred-section');
  if (['markets', 'ledger', 'engine', 'livegate'].includes(_savedPs)) _curPredSection = _savedPs;
} catch (_) {}

function switchPredSection(sec) {
  const allowed = ['markets', 'ledger', 'engine', 'livegate'];
  const clean = allowed.includes(sec) ? sec : 'markets';
  _curPredSection = clean;
  try { sessionStorage.setItem('pq-pred-section', clean); } catch (_) {}
  document.querySelectorAll('#predWorkspaceTabs button[data-pred-sec]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.predSec === clean);
  });
  document.querySelectorAll('#partitionPredictionView [data-pred-pane]').forEach(pane => {
    pane.classList.toggle('active', pane.dataset.predPane === clean);
  });
  if (clean === 'livegate' && _predictionCache) {
    _renderPredLiveGateSummary(_predictionCache);
  }
}

function _renderPredLiveGateSummary(d) {
  const box = document.getElementById('predLiveGateSummaryBox');
  if (!box) return;
  const cfg = (d && d.config) || {};
  const lg = (d && d.ledger) || {};
  const gate = (d && d.live_gate) || {};
  const sig = gate.significance || {};
  const resolved = Number(sig.n ?? lg.brier_resolved_count ?? lg.resolved_count ?? 0);
  const brier = lg.brier_score != null ? Number(lg.brier_score).toFixed(4) : '--';
  const mktBrier = lg.market_baseline_brier != null ? Number(lg.market_baseline_brier).toFixed(4) : '--';
  const ciHighTxt = sig.ci95_high != null ? Number(sig.ci95_high).toFixed(4) : '--';
  const reqNTxt = sig.required_n_est != null ? `≈ ${Number(sig.required_n_est)}` : '--';
  const liveOn = Boolean(cfg.prediction_live_enabled);
  const rfRate = Number(cfg.prediction_risk_free_rate_pct ?? 4.5);
  const shadowOn = cfg.prediction_short_shadow_only !== false;
  const tiles = [
    {
      k: loc('执行轨道模式', 'Execution Track'),
      v: liveOn ? loc('实盘已开启', 'LIVE ARMED') : loc('模拟盘隔离保护', 'Paper Isolated'),
      s: `${loc('活跃渠道', 'Provider')}: ${String(cfg.prediction_live_provider || 'polymarket')}`,
      cls: liveOn ? 'tone-warn' : 'tone-gain',
    },
    {
      k: loc('方向性样本与配对检验', 'Directional OOS & Significance'),
      v: `${resolved} / 100 · CI95↑ ${ciHighTxt}`,
      s: `${loc('模型 vs 市场 Brier', 'Model vs Mkt')}: ${brier} vs ${mktBrier} · ${loc('80% 效力需', '80% Power N')}: ${reqNTxt}`,
      cls: (resolved >= 100 && Boolean(sig.significant_outperform)) ? 'tone-gain' : 'tone-info',
    },
    {
      k: loc('定价与仓位红线', 'Edge & Kelly Caps'),
      v: `Edge >= ${Number(cfg.prediction_min_edge_pct ?? 6).toFixed(1)}% · ${Number(cfg.prediction_kelly_fraction ?? 0.25).toFixed(2)}×`,
      s: `${loc('单笔上限', 'Max Stake')} $${Number(cfg.prediction_max_stake_usd ?? 50).toFixed(0)} · ${loc('最大并发', 'Max Open')} ${Number(cfg.prediction_auto_max_open ?? 4)}`,
      cls: 'tone-info',
    },
    {
      k: loc('三道铁闸与对照组隔离', 'Risk Hurdle & 5m Control'),
      v: `RF >= ${rfRate.toFixed(1)}% · ${shadowOn ? loc('5m 影子对照', '5m Shadow Only') : loc('5m 实仓', '5m Funded')}`,
      s: `${cfg.prediction_require_clob_l2 !== false ? loc('强校验 CLOB L2', 'CLOB L2 Strict') : loc('宽容盘口', 'Relaxed')} · -${Number(cfg.prediction_daily_loss_cap_pct ?? 15).toFixed(0)}%`,
      cls: 'tone-gain',
    },
  ];
  pqSetHtml(box, tiles.map(t => `
    <div class="pred-m3-gate-tile ${t.cls}">
      <div class="pred-m3-gate-k">${escapeHtml(t.k)}</div>
      <div class="pred-m3-gate-v">${escapeHtml(t.v)}</div>
      <div class="pred-m3-gate-s">${escapeHtml(t.s)}</div>
    </div>
  `).join(''));
  _renderPredPillarScorecard(d);
}

function _renderPredPillarScorecard(d) {
  const host = document.getElementById('predPillarScorecardBox');
  if (!host) return;
  const gate = (d && d.live_gate) || {};
  const bd = gate.pillar_breakdown || (d && d.pillar_breakdown) || {};
  const sig = gate.significance || {};
  const pillarList = Array.isArray(bd.pillars) ? bd.pillars : [];
  const ciStr = sig.ci95_low != null && sig.ci95_high != null
    ? `[${Number(sig.ci95_low).toFixed(4)}, ${Number(sig.ci95_high).toFixed(4)}]`
    : '--';
  const reqN = sig.required_n_est != null ? Number(sig.required_n_est) : '--';
  const roleLabel = (role) => {
    const map = {
      PURE_MATH_ARB: loc('纯数学无方向 (已踢出Brier)', 'Pure Math Arb (Excl. Brier)'),
      CROSS_MARKET_IV: loc('方向性期权曲面', 'Directional IV Surface'),
      LIQUIDITY_CARRY: loc('非方向性 (LOW 预言机)', 'Non-Dir (LOW Oracle)'),
      MARKET_MAKING: loc('非方向性做市 (已隔离)', 'Non-Dir LP (Isolated)'),
      RESEARCH_CONTROL: loc('零资金影子对照组', 'Zero-Cash Shadow Control'),
    };
    return map[String(role || '')] || String(role || '--');
  };
  const bodyRows = pillarList.map(p => {
    const pnl = Number(p.realized_pnl_usd || 0);
    const pnlCls = pnl > 0 ? 'gain' : (pnl < 0 ? 'loss' : '');
    const titleTxt = loc(p.title_cn || p.id, p.title_en || p.id);
    const statusStr = String(p.gate_status || 'TRACKING');
    const stCls = (statusStr === 'PASS' || statusStr === 'READY') ? 'pill-gain' : (statusStr === 'TOXIC_ALERT' ? 'pill-loss' : 'pill-mute');
    return `<tr>
      <td><b>${escapeHtml(titleTxt)}</b></td>
      <td><span class="pill pill-mute">${escapeHtml(roleLabel(p.role))}</span></td>
      <td>${Number(p.open_count || 0)} / ${Number(p.settled_count || 0)}</td>
      <td class="${pnlCls}">${pnl >= 0 ? '+' : ''}$${pnl.toFixed(2)}</td>
      <td>${escapeHtml(String(localizeBackendText(p.metric_label_cn || '')))}: <b>${escapeHtml(String(localizeBackendText(p.metric_value || '--')))}</b> <span class="pill ${stCls}" style="margin-left:6px;font-size:10px;">${escapeHtml(statusStr)}</span></td>
    </tr>`;
  }).join('');

  pqSetHtml(host, `
    <div class="pred-pillar-wrap">
      <div class="pred-pillar-sig-bar">
        <span>${escapeHtml(loc('配对 Bootstrap Brier 差值 95% 区间 (Model - Market < 0 为显著更优):', 'Paired Bootstrap Brier Diff 95% CI (< 0 = Significant Skill):'))} <b>${escapeHtml(ciStr)}</b></span>
        <span>${escapeHtml(loc('按当前方差推算 80% 效力所需样本:', 'Est. Samples for 80% Power:'))} <b>${escapeHtml(String(reqN))}</b></span>
      </div>
      <div class="pred-pillar-table-box">
        <table class="pred-pillar-table">
          <thead>
            <tr>
              <th>${escapeHtml(loc('策略支柱', 'Pillar'))}</th>
              <th>${escapeHtml(loc('口径隔离属性', 'Calibration Isolation'))}</th>
              <th>${escapeHtml(loc('在手 / 已结', 'Open / Settled'))}</th>
              <th>${escapeHtml(loc('已实现盈亏', 'Realized PnL'))}</th>
              <th>${escapeHtml(loc('核心统计与风控指标', 'Key Risk & Stat Metric'))}</th>
            </tr>
          </thead>
          <tbody>${bodyRows}</tbody>
        </table>
      </div>
    </div>
  `);
}

let _curCryptoEventFilter = 'all';

function setCryptoEventFilter(flt) {
  _curCryptoEventFilter = ['all', 'trade', 'llm', 'warn'].includes(flt) ? flt : 'all';
  document.querySelectorAll('#cryptoEventTabs button[data-cfilter]').forEach(b => {
    b.classList.toggle('active', b.dataset.cfilter === _curCryptoEventFilter);
  });
  renderCryptoLogsFromCache();
}

async function refreshCryptoLogsView() {
  try {
    if (typeof refreshDashboard === 'function') await refreshDashboard(true);
    if (!_cryptoOmniCache) await loadCryptoOmni();
  } catch (_) {}
  renderCryptoLogsFromCache();
}

function renderCryptoLogsFromCache() {
  const evoMetaEl = document.getElementById('cryptoEvoMeta');
  const evoBox = document.getElementById('cryptoEvoBox');
  const boxEl = document.getElementById('cryptoLogsEventsBox');
  if (!evoBox || !boxEl) return;

  const omni = _cryptoOmniCache || {};
  const ax = omni.alpha_x || {};
  const acct = ax.account || {};
  const closed = Array.isArray(ax.closed_trades) ? ax.closed_trades : [];
  const openPosMap = (ax.positions && typeof ax.positions === 'object') ? ax.positions : {};
  const openPosList = Object.entries(openPosMap).map(([sym, p]) => Object.assign({ symbol: sym }, p || {}));
  const posCount = openPosList.length;
  const wins = closed.filter(tr => Number(tr.realized_pnl_usd ?? tr.pnl_usd ?? 0) > 0);
  const losses = closed.filter(tr => Number(tr.realized_pnl_usd ?? tr.pnl_usd ?? 0) < 0);
  const winRate = closed.length ? (wins.length / closed.length) * 100 : 0;
  const grossWin = wins.reduce((acc, tr) => acc + Number(tr.realized_pnl_usd ?? tr.pnl_usd ?? 0), 0);
  const grossLoss = Math.abs(losses.reduce((acc, tr) => acc + Number(tr.realized_pnl_usd ?? tr.pnl_usd ?? 0), 0));
  const pf = grossLoss > 0 ? (grossWin / grossLoss) : (grossWin > 0 ? 9.99 : 0);
  const realized = closed.reduce((acc, tr) => acc + Number(tr.realized_pnl_usd ?? tr.pnl_usd ?? 0), 0);
  const eq = Number(acct.equity_usd ?? acct.equity ?? omni.equity_usd ?? 10000);
  const initCap = Number(acct.initial_capital_usd ?? 10000);
  const maxLossTr = closed.reduce((mn, tr) => Math.min(mn, Number(tr.realized_pnl_usd ?? tr.pnl_usd ?? 0)), 0);
  const maxDdPct = initCap > 0 ? (Math.min(0, realized, maxLossTr) / initCap) * 100 : 0;
  const avgPnl = closed.length ? (realized / closed.length) : 0;

  // 1) 卡片一：完全复用美股 .risk-strip + .held-strip + .table-box + .card-foot 结构
  if (evoMetaEl) {
    evoMetaEl.className = 'pill ' + (closed.length === 0 ? 'pill-mute' : (pf >= 1.3 ? 'pill-gain' : 'pill-warn'));
    evoMetaEl.textContent = closed.length > 0
      ? loc(`${posCount} 持仓 · ${closed.length} 笔闭环 · 胜率 ${winRate.toFixed(1)}% · PF ${pf.toFixed(2)}`, `${posCount} open · ${closed.length} closed · Win ${winRate.toFixed(1)}% · PF ${pf.toFixed(2)}`)
      : loc(`${posCount} 持仓 · 0 笔闭环`, `${posCount} open · 0 closed`);
  }

  const ctaMeta = (ax.cta_meta && typeof ax.cta_meta === 'object') ? ax.cta_meta : {};
  const ctaHardCap = Number(ctaMeta.cta_hard_leverage_cap || omni.cta_hard_leverage_cap || 3);
  const actualLevs = openPosList
    .map(p => Number(p.leverage || 0))
    .filter(v => Number.isFinite(v) && v > 0);
  if (actualLevs.length === 0 && closed.length > 0) {
    const recentClosedLev = Number(closed[closed.length - 1].leverage || 0);
    if (Number.isFinite(recentClosedLev) && recentClosedLev > 0) actualLevs.push(recentClosedLev);
  }
  const actualLevLabel = actualLevs.length > 0
    ? (() => {
      const mn = Math.min(...actualLevs);
      const mx = Math.max(...actualLevs);
      return mn === mx
        ? loc(`实测 ${mx}× CTA · 硬顶 ${ctaHardCap}×`, `Actual ${mx}x CTA · Cap ${ctaHardCap}x`)
        : loc(`实测 ${mn}–${mx}× CTA · 硬顶 ${ctaHardCap}×`, `Actual ${mn}-${mx}x CTA · Cap ${ctaHardCap}x`);
    })()
    : loc(`CTA 硬顶 ${ctaHardCap}× 永续`, `CTA Cap ${ctaHardCap}x Perp`);

  let evoHtml = `
    <div class="risk-strip">
      <div class="risk-cell"><span class="rk">${loc('资金池净值', 'Pool Equity')}</span><span class="rv">$${eq.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</span><span class="rs">${escapeHtml(String(omni.venue || _activeVenueId || 'binance').toUpperCase())}</span></div>
      <div class="risk-cell"><span class="rk">${loc('闭环胜率', 'Win Rate')}</span><span class="rv ${winRate >= 50 ? 'gain' : ''}">${closed.length ? `${winRate.toFixed(1)}%` : '--'}</span><span class="rs">${loc(`${wins.length} 胜 / ${losses.length} 负`, `${wins.length}W / ${losses.length}L`)}</span></div>
      <div class="risk-cell"><span class="rk">${loc('盈亏比 PF', 'Profit Factor')}</span><span class="rv ${pf >= 1.2 ? 'gain' : (pf > 0 ? 'warn-c' : '')}">${closed.length ? pf.toFixed(2) : '--'}</span><span class="rs">${loc('毛利 / 毛损', 'Gross Win / Loss')}</span></div>
      <div class="risk-cell"><span class="rk">${loc('累计净盈亏', 'Realized PnL')}</span><span class="rv ${realized > 0 ? 'gain' : (realized < 0 ? 'loss' : '')}">${realized >= 0 ? '+' : ''}$${realized.toFixed(2)}</span><span class="rs">${loc(`单笔均值 $${avgPnl.toFixed(2)}`, `Avg $${avgPnl.toFixed(2)}/tr`)}</span></div>
      <div class="risk-cell"><span class="rk">${loc('最大回撤参考', 'Drawdown Ref')}</span><span class="rv ${maxDdPct < -0.01 ? 'loss' : ''}">${maxDdPct.toFixed(2)}%</span><span class="rs">${loc(`单笔最大亏 $${maxLossTr.toFixed(2)}`, `Worst $${maxLossTr.toFixed(2)}`)}</span></div>
      <div class="risk-cell"><span class="rk">${loc('活跃持仓 / 实际杠杆', 'Open / Actual Lev')}</span><span class="rv">${posCount} ${loc('笔', 'pos')}</span><span class="rs">${actualLevLabel}</span></div>
    </div>`;

  if (closed.length > 0) {
    const byReason = {};
    for (const tr of closed) {
      const k = String(tr.exit_reason || tr.reason || 'CLOSE');
      const cur = byReason[k] || { trades: 0, wins: 0, pnl: 0 };
      const p = Number(tr.realized_pnl_usd ?? tr.pnl_usd ?? 0);
      cur.trades += 1;
      if (p > 0) cur.wins += 1;
      cur.pnl += p;
      byReason[k] = cur;
    }
    evoHtml += `<div class="table-box"><table>
      <thead><tr><th>${loc('维度', 'Dimension')}</th><th>${loc('出场类型', 'Exit Type')}</th><th class="num">${loc('笔数', 'Trades')}</th><th class="num">${loc('胜率', 'Win%')}</th><th class="num">${loc('单笔均盈亏', 'Avg PnL')}</th><th class="num">${loc('净盈亏', 'Net PnL')}</th></tr></thead><tbody>`;
    for (const [rsn, st] of Object.entries(byReason)) {
      const wrR = st.trades ? (st.wins / st.trades) * 100 : 0;
      const avgR = st.trades ? st.pnl / st.trades : 0;
      evoHtml += `<tr>
        <td><span class="pill pill-mute">Alpha-X</span></td>
        <td style="font-weight:600">${escapeHtml(localizeBackendText(rsn))}</td>
        <td class="num">${st.trades}</td>
        <td class="num">${wrR.toFixed(1)}%</td>
        <td class="num ${avgR >= 0 ? 'gain' : 'loss'}">${avgR >= 0 ? '+' : ''}$${avgR.toFixed(2)}</td>
        <td class="num ${st.pnl >= 0 ? 'gain' : 'loss'}" style="font-weight:600">${st.pnl >= 0 ? '+' : ''}$${st.pnl.toFixed(2)}</td>
      </tr>`;
    }
    evoHtml += '</tbody></table></div>';
  }
  const frozenVer = String(ctaMeta.frozen_strategy_version || '');
  const drift = (omni.paper_drift && typeof omni.paper_drift === 'object') ? omni.paper_drift : null;
  const driftNote = drift
    ? (drift.drift_detected
      ? loc(` · 纸面对账预警: ${(drift.drift_reasons || []).join('; ')}`, ` · Drift Alert: ${(drift.drift_reasons || []).join('; ')}`)
      : loc(' · 纸面成本对账正常', ' · Paper drift OK'))
    : '';
  const verNote = frozenVer ? ` [${frozenVer}]` : '';
  evoHtml += `<div class="card-foot">
    <div>• ${escapeHtml((closed.length > 0 ? loc(`已完成 ${closed.length} 笔 Alpha-X 合约闭环统计（当前在手 ${posCount} 笔）`, `Tracked ${closed.length} closed Alpha-X trades (${posCount} open)`) : loc('当前加密模拟盘尚无已平仓完整交易记录（开仓并平仓后将自动生成胜率与盈亏归因）', 'No closed crypto trades yet; attribution generates automatically after fills close')) + verNote + driftNote)}</div>
    <div style="color:var(--ink)">→ ${escapeHtml(loc('绝不盘中无监督乱改参：累计足够样本后统一在研究台做样本外验证与迭代。', 'Never auto-tune intraday; validate changes out-of-sample in Research OS.'))}</div>
  </div>`;
  evoBox.classList.remove('empty');
  pqSetHtml(evoBox, evoHtml);

  // 2) 卡片二：1:1 复用美股 renderEvents 的 .m3-timeline-list.events-flow 与 .m3-timeline-card 结构
  const rawEvs = [];
  const dashEvs = (_lastData && Array.isArray(_lastData.events)) ? _lastData.events.toReversed() : [];
  for (const ev of dashEvs) {
    if (!ev || typeof ev !== 'object') continue;
    rawEvs.push({
      event: String(ev.event || ev.kind || ev.type || 'event'),
      severity: String(ev.severity || ''),
      time: String(ev.time || ev.ts_utc || ev.ts || ''),
      data: ev.data !== undefined ? ev.data : (ev.details !== undefined ? ev.details : ev),
      summaryOverride: '',
    });
  }
  for (const tr of closed.toReversed()) {
    if (!tr || typeof tr !== 'object') continue;
    const sym = String(tr.symbol || '').toUpperCase();
    const dir = String(tr.side || tr.direction || '').toUpperCase();
    const pnl = Number(tr.realized_pnl_usd ?? tr.pnl_usd ?? 0);
    const ep = Number(tr.entry_price || 0);
    const xp = Number(tr.exit_price || 0);
    const rsn = String(tr.exit_reason || tr.reason || 'CLOSE');
    rawEvs.push({
      event: 'fill',
      severity: pnl < 0 ? 'WARNING' : 'INFO',
      time: String(tr.closed_at || tr.exit_time || tr.ts || ''),
      data: tr,
      summaryOverride: `Alpha-X ${sym} ${dir} · ${loc('开', 'In')} $${ep.toFixed(ep >= 10 ? 2 : 4)} → ${loc('平', 'Out')} $${xp.toFixed(xp >= 10 ? 2 : 4)} · ${pnl >= 0 ? '+' : ''}$${pnl.toFixed(2)} (${rsn})`,
    });
  }
  rawEvs.sort((a, b) => String(b.time || '').localeCompare(String(a.time || '')));

  const filtered = rawEvs.filter(ev => {
    const e = String(ev.event || '');
    const sev = String(ev.severity || '').toUpperCase();
    if (_curCryptoEventFilter === 'trade') return ['order', 'fill', 'signal', 'rebalance'].includes(e);
    if (_curCryptoEventFilter === 'llm') return e === 'llm' || e.includes('llm');
    if (_curCryptoEventFilter === 'warn') return ['risk_reject', 'error', 'crash'].includes(e) || sev === 'WARNING' || sev === 'CRITICAL' || e.includes('KILL');
    return true;
  });

  if (!filtered.length) {
    boxEl.classList.remove('empty');
    pqSetHtml(boxEl, `<div class="empty">${t('empty_events')}</div>`);
    return;
  }

  const evNameMap = isNonZhLang() ? EVENT_NAMES_EN : EVENT_NAMES;
  const grouped = [];
  for (const ev of filtered) {
    const eName = ev.event;
    const summary = ev.summaryOverride || (typeof formatEventDetail === 'function' ? formatEventDetail(ev) : JSON.stringify(ev.data || {}));
    const prev = grouped[grouped.length - 1];
    if (prev && (eName === 'loop' || eName === 'venue_reload') && prev.eName === eName && prev.summary === summary) {
      prev.repeat += 1;
      prev.oldestTime = ev.time || prev.oldestTime;
      continue;
    }
    grouped.push({ ev, eName, summary, repeat: 1, oldestTime: ev.time });
  }

  let html = '<div class="m3-timeline-list events-flow">';
  for (const g of grouped.slice(0, 50)) {
    const ev = g.ev;
    const eName = g.eName;
    const sev = String(ev.severity || '').toUpperCase();
    const isLoss = ['error', 'crash', 'risk_reject'].includes(eName) || sev === 'CRITICAL' || eName.includes('KILL');
    const isWarn = sev === 'WARNING' || eName === 'llm';
    const isGain = ['fill', 'rebalance'].includes(eName);
    const cls = isLoss ? 'pill-loss' : (isWarn ? 'pill-warn' : (isGain ? 'pill-gain' : 'pill-info'));
    const tone = isLoss ? 'loss' : (isWarn ? 'warn' : (isGain ? 'gain' : 'info'));
    const rawJson = JSON.stringify(ev.data || {});
    const evTime = ev.time || '';
    const bjFull = fmtBjTime(evTime);
    const evLabelRaw = evNameMap[eName] || (eName === 'venue_reload' ? loc('渠道切换', 'Venue Switch') : eName);
    const evLabel = _curLang === 'zh-TW' ? toZhTW(evLabelRaw) : evLabelRaw;
    const repeatChip = g.repeat > 1
      ? `<span class="pill pill-mute m3-tl-repeat" title="${escapeHtml(loc(`连续折叠 ${g.repeat} 条相同记录，最早 ${fmtBjTime(g.oldestTime)}`, `Grouped ${g.repeat} identical events since ${fmtBjTime(g.oldestTime)}`))}">×${g.repeat}</span>`
      : '';
    html += `<article class="m3-timeline-card tone-${tone}" title="${escapeHtml(rawJson)}">
      <div class="m3-tl-left">
        <span class="m3-tl-dot" aria-hidden="true"></span>
        <span class="pill ${cls}" title="${escapeHtml(eName)}">${escapeHtml(evLabel)}</span>
        ${repeatChip}
      </div>
      <div class="m3-tl-msg">${escapeHtml(g.summary)}</div>
      <div class="m3-tl-time" title="${escapeHtml(bjFull + loc(' | 原始：', ' | Raw: ') + evTime)}">${escapeHtml(fmtEventTime(evTime))}</div>
    </article>`;
  }
  html += '</div>';
  boxEl.classList.remove('empty');
  pqSetHtml(boxEl, html);
}

function setPredictionHorizon(hor) {
  const allowed = ['route_a_events', 'near_60d', 'all', 'crypto_5m15m'];
  _curPredHorizon = allowed.includes(hor) ? hor : 'route_a_events';
  document.querySelectorAll('#predHorizonSeg button').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.horizon === _curPredHorizon);
  });
  if (_curPredHorizon === 'route_a_events') {
    if (_predictionCache) renderPredictionOverview(_predictionCache);
    loadRouteAStatus(true);
    return;
  }
  scanPrediction(false);
}

async function loadPredictionOverview() {
  _ensurePredTimers();
  try {
    const needRouteA = !_routeAState.data || (Date.now() - (_routeAState.lastFetchMs || 0) > 10000);
    const [ovRes] = await Promise.all([
      fetch('/api/prediction/overview', { cache: 'no-store' }),
      needRouteA ? loadRouteAStatus(false) : Promise.resolve(),
    ]);
    const d = await readJsonSafe(ovRes);
    if (ovRes.ok && d && d.ok) {
      _predictionCache = d;
      const alphaMode = String((d.config && d.config.prediction_alpha_mode) || 'route_a_multi_alpha');
      if (alphaMode === 'route_a_multi_alpha' && (_curPredHorizon === 'crypto_5m15m' || _curPredHorizon === 'binance')) {
        _curPredHorizon = 'route_a_events';
      }
      document.querySelectorAll('#predHorizonSeg button').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.horizon === _curPredHorizon);
      });
      renderPredictionOverview(d);
    }
  } catch (_e) {}
}

async function togglePredictionAuto() {
  const btn = document.getElementById('btnPredAutoToggle');
  const curEnabled = Boolean(_predictionCache && _predictionCache.auto_status && _predictionCache.auto_status.enabled);
  const nextEnabled = !curEnabled;
  if (btn) btn.disabled = true;
  try {
    const { res, data: d } = await postJsonApi('/api/prediction/auto-toggle', { enabled: nextEnabled });
    if (!res.ok || !d.ok) throw new Error(d.error || 'Toggle failed');
    await loadPredictionOverview();
  } catch (err) {
    const meta = document.getElementById('predScanMeta');
    if (meta) meta.textContent = String(err.message || err);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function scanPrediction(useLlm) {
  const meta = document.getElementById('predScanMeta');
  const btn = document.getElementById('btnScanPred');
  const qVal = String(document.getElementById('predSearchInput')?.value || '').trim();
  if (_curPredHorizon === 'route_a_events' && !useLlm) {
    if (btn) btn.disabled = true;
    if (meta) meta.textContent = loc('正在刷新 Deribit 期权曲面事件与 CLOB L2 实盘深度…', 'Refreshing Deribit option-surface events & CLOB L2 depth...');
    try {
      await postJsonApi('/api/autopilot/run', { job_id: 'pred_deribit_surface' });
      await loadRouteAStatus(false);
      await loadPredictionOverview();
    } catch (err) {
      if (meta) meta.textContent = String(err.message || err);
    } finally {
      if (btn) btn.disabled = false;
    }
    return;
  }
  const apiHorizon = _curPredHorizon === 'route_a_events' ? 'near_60d' : _curPredHorizon;
  const limitVal = apiHorizon === 'all' ? 50 : (apiHorizon === 'near_60d' ? 36 : 24);
  if (btn) btn.disabled = true;
  if (meta) {
    meta.textContent = apiHorizon === 'crypto_5m15m'
      ? loc('正在拉取 BTC/ETH/SOL/XRP 5m/15m 盘口与 CLOB L2 深度…', 'Fetching live 5m/15m markets & CLOB L2 depth...')
      : loc('正在分页扫描 Polymarket 宏观与政策事件及 CLOB 深度…', 'Scanning Polymarket macro & policy events with CLOB L2 depth...');
  }
  try {
    const { res, data: d } = await postJsonApi('/api/prediction/scan', {
      use_llm: Boolean(useLlm),
      limit: limitVal,
      horizon: apiHorizon,
      query: qVal,
    });
    if (!res.ok || !d.ok) throw new Error(d.error || 'Prediction scan failed');
    await loadPredictionOverview();
  } catch (err) {
    if (meta) meta.textContent = String(err.message || err);
  } finally {
    if (btn) btn.disabled = false;
  }
}

function showPredToast(ok, message, titleOverride, categoryOverride) {
  if (typeof pushNotification === 'function') {
    pushNotification({
      category: categoryOverride || (ok ? 'trade' : 'risk'),
      level: ok ? 'ok' : 'warn',
      title: titleOverride || (ok ? loc('预测市场成交', 'Prediction Order Filled') : loc('预测市场风控提示', 'Prediction Notice')),
      body: String(message || ''),
      source: 'Polymarket',
    });
    return;
  }
}

function ingestCryptoEventsForNotif(d) {
  if (!d || typeof pushNotification !== 'function' || typeof _notifState === 'undefined') return;
  if (!_notifState.cryptoSeenPos) _notifState.cryptoSeenPos = new Set();
  if (!_notifState.cryptoSeenClosed) _notifState.cryptoSeenClosed = new Set();
  const venue = String(d.venue || 'CRYPTO').toUpperCase();
  const posObj = (d.positions && typeof d.positions === 'object') ? d.positions : {};
  const closed = Array.isArray(d.closed_trades) ? d.closed_trades : [];
  const fills = Array.isArray(d.fills) ? d.fills : [];
  const posEntries = Object.entries(posObj);

  if (!_notifState.cryptoBootstrapped) {
    _notifState.cryptoBootstrapped = true;
    for (const [sym, p] of posEntries) {
      if (p) _notifState.cryptoSeenPos.add(`${sym}:${p.side || p.direction || ''}:${p.entry_time || p.opened_at || p.entry_price || ''}`);
    }
    for (const c of closed) {
      if (c) _notifState.cryptoSeenClosed.add(`${c.symbol || ''}:${c.exit_time || c.closed_at || c.timestamp || ''}:${c.pnl_usd ?? c.realized_pnl_usd ?? ''}`);
    }
    for (const f of fills) {
      if (f) _notifState.cryptoSeenClosed.add(`fill:${f.order_id || ''}:${f.symbol || ''}:${f.timestamp || ''}`);
    }
    return;
  }

  for (const [sym, p] of posEntries) {
    if (!p) continue;
    const pk = `${sym}:${p.side || p.direction || ''}:${p.entry_time || p.opened_at || p.entry_price || ''}`;
    if (_notifState.cryptoSeenPos.has(pk)) continue;
    _notifState.cryptoSeenPos.add(pk);
    const dir = String(p.side || p.direction || 'LONG').toUpperCase();
    const ep = Number(p.entry_price ?? p.avg_price ?? 0);
    const notional = Number(p.notional_usd ?? (Number(p.quantity || p.qty || 0) * ep));
    pushNotification({
      id: `cry-open-${pk}`,
      category: 'trade',
      level: 'info',
      title: loc(`加密衍生品开仓 · ${sym}`, `Crypto Perp Entry · ${sym}`),
      body: `${dir} ${sym}${ep > 0 ? ` @ $${ep.toFixed(ep >= 10 ? 2 : 4)}` : ''}${notional > 0 ? ` · $${notional.toFixed(2)}` : ''}`,
      source: venue,
      ts: p.entry_time || p.opened_at || new Date().toISOString(),
    });
  }

  for (const c of closed.slice(-8)) {
    if (!c) continue;
    const ck = `${c.symbol || ''}:${c.exit_time || c.closed_at || c.timestamp || ''}:${c.pnl_usd ?? c.realized_pnl_usd ?? ''}`;
    if (_notifState.cryptoSeenClosed.has(ck)) continue;
    _notifState.cryptoSeenClosed.add(ck);
    const sym = String(c.symbol || 'CRYPTO');
    const pnl = Number(c.pnl_usd ?? c.realized_pnl_usd ?? 0);
    const reason = String(c.exit_reason || c.reason || '');
    pushNotification({
      id: `cry-close-${ck}`,
      category: 'trade',
      level: pnl >= 0 ? 'ok' : 'err',
      title: loc(`加密衍生品平仓 · ${sym}`, `Crypto Perp Exit · ${sym}`),
      body: `${String(c.side || c.direction || '').toUpperCase()} ${pnl >= 0 ? '+' : ''}$${pnl.toFixed(2)}${reason ? ` · ${reason}` : ''}`.trim(),
      source: venue,
      ts: c.exit_time || c.closed_at || c.timestamp || new Date().toISOString(),
    });
  }

  for (const f of fills.slice(-8)) {
    if (!f) continue;
    const fk = `fill:${f.order_id || ''}:${f.symbol || ''}:${f.timestamp || ''}`;
    if (_notifState.cryptoSeenClosed.has(fk)) continue;
    _notifState.cryptoSeenClosed.add(fk);
    const sym = String(f.symbol || 'CRYPTO');
    const side = String(f.side || '').toUpperCase();
    const px = Number(f.price || 0);
    pushNotification({
      id: `cry-fill-${fk}`,
      category: 'trade',
      level: 'ok',
      title: loc(`加密成交 · ${sym}`, `Crypto Fill · ${sym}`),
      body: `${side} ${sym}${px > 0 ? ` @ $${px.toFixed(px >= 10 ? 2 : 4)}` : ''}`,
      source: venue,
      ts: f.timestamp || new Date().toISOString(),
    });
  }
}

function ingestPredictionEventsForNotif(d) {
  if (!d || typeof pushNotification !== 'function' || typeof _notifState === 'undefined') return;
  const lg = d.ledger || {};
  const positions = Array.isArray(lg.positions) ? lg.positions : [];
  const settled = Array.isArray(lg.settled) ? lg.settled : [];

  if (!_notifState.predBootstrapped) {
    _notifState.predBootstrapped = true;
    for (const p of positions) {
      if (p && p.market_id) _notifState.predSeenPos.add(`${p.market_id}:${p.opened_utc || ''}`);
    }
    for (const s of settled) {
      if (s && s.market_id) _notifState.predSeenSettled.add(`${s.market_id}:${s.settled_utc || ''}`);
    }
    for (const s of settled.slice(-5)) {
      const sym = String(s.underlying_symbol || '').replace('USDT', '') || 'Polymarket';
      const pnl = Number(s.pnl_usd || 0);
      const isEarly = String(s.settlement_type || '') === 'EARLY_EXIT';
      pushNotification({
        id: `pred-set-${s.market_id || ''}-${s.settled_utc || ''}`,
        category: 'trade',
        level: pnl >= 0 ? 'ok' : 'err',
        title: isEarly
          ? loc(`预测盘中平仓 · ${sym}`, `Prediction Early Exit · ${sym}`)
          : loc(`预测到期结算 · ${sym}`, `Prediction Settled · ${sym}`),
        body: `${s.side || ''} ${((Number(s.entry_prob || 0)) * 100).toFixed(1)}¢ -> ${((Number(s.exit_prob ?? (s.outcome_won ? 1 : 0))) * 100).toFixed(0)}¢ · ${pnl >= 0 ? '+' : ''}$${pnl.toFixed(2)}`,
        source: 'Polymarket',
        ts: s.settled_utc,
        silent: true,
      });
    }
    return;
  }

  for (const p of positions) {
    const pk = `${p.market_id || ''}:${p.opened_utc || ''}`;
    if (!p.market_id || _notifState.predSeenPos.has(pk)) continue;
    _notifState.predSeenPos.add(pk);
    const sym = String(p.underlying_symbol || '').replace('USDT', '') || 'Polymarket';
    pushNotification({
      id: `pred-open-${pk}`,
      category: 'trade',
      level: 'info',
      title: loc(`预测自动建仓 · ${sym}`, `Prediction Auto Entry · ${sym}`),
      body: `${p.side || ''} @ ${(Number(p.entry_prob || 0) * 100).toFixed(1)}¢ · $${Number(p.stake_usd || 0).toFixed(2)}`,
      source: 'Polymarket',
      ts: p.opened_utc,
    });
  }

  for (const s of settled.slice(-8)) {
    const sk = `${s.market_id || ''}:${s.settled_utc || ''}`;
    if (!s.market_id || _notifState.predSeenSettled.has(sk)) continue;
    _notifState.predSeenSettled.add(sk);
    const sym = String(s.underlying_symbol || '').replace('USDT', '') || 'Polymarket';
    const pnl = Number(s.pnl_usd || 0);
    const isEarly = String(s.settlement_type || '') === 'EARLY_EXIT';
    pushNotification({
      id: `pred-set-${s.market_id || ''}-${s.settled_utc || ''}`,
      category: 'trade',
      level: pnl >= 0 ? 'ok' : 'err',
      title: isEarly
        ? loc(`预测盘中平仓 · ${sym}`, `Prediction Early Exit · ${sym}`)
        : loc(`预测到期结算 · ${sym}`, `Prediction Settled · ${sym}`),
      body: `${s.side || ''} ${(Number(s.entry_prob || 0) * 100).toFixed(1)}¢ -> ${(Number(s.exit_prob ?? (s.outcome_won ? 1 : 0)) * 100).toFixed(0)}¢ · ${pnl >= 0 ? '+' : ''}$${pnl.toFixed(2)}`,
      source: 'Polymarket',
      ts: s.settled_utc,
    });
  }
}

async function placeBestPredBet(marketId, forcedSide) {
  const meta = document.getElementById('predScanMeta');
  const btn = !marketId ? document.getElementById('btnPredBetBest') : null;
  if (btn) btn.disabled = true;
  try {
    const payload = {};
    if (marketId) payload.market_id = marketId;
    if (forcedSide) payload.side = forcedSide;
    const { res, data: d } = await postJsonApi('/api/prediction/paper-bet', payload);
    if (!res.ok || !d.ok) throw new Error(d.error || d.reason || 'Bet failed');
    await loadPredictionOverview();
    const pos = d.position || {};
    const okMsg = loc(
      `已完成模拟建仓：${pos.side || ''} @ ${((pos.entry_prob || 0) * 100).toFixed(1)}¢ · ${fmtUsd(pos.stake_usd || 0)}`,
      `Paper bet filled: ${pos.side || ''} @ ${((pos.entry_prob || 0) * 100).toFixed(1)}c · ${fmtUsd(pos.stake_usd || 0)}`
    );
    if (meta) meta.textContent = okMsg;
    showPredToast(true, okMsg);
  } catch (err) {
    const errMsg = String(err.message || err);
    showPredToast(false, errMsg);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function closePredPositionEarly(marketId) {
  const meta = document.getElementById('predScanMeta');
  try {
    const { res, data: d } = await postJsonApi('/api/prediction/close-early', {
      market_id: marketId,
      reason: 'MANUAL_EARLY_EXIT',
    });
    if (!res.ok || !d.ok) throw new Error(d.error || d.reason || 'Early close failed');
    await loadPredictionOverview();
    if (meta) {
      meta.textContent = loc(
        `已按 CLOB 实时买一价提前平仓（${((d.exit_prob || 0) * 100).toFixed(1)}¢ · 盈亏 ${fmtSignedUsd(d.pnl_usd || 0)}）`,
        `Early exit filled @ ${((d.exit_prob || 0) * 100).toFixed(1)}c · PnL ${fmtSignedUsd(d.pnl_usd || 0)}`
      );
    }
  } catch (err) {
    if (meta) meta.textContent = String(err.message || err);
  }
}

function _fmtCryptoPx(px) {
  const n = Number(px || 0);
  if (!Number.isFinite(n) || n <= 0) return '-';
  return n < 10 ? `$${n.toFixed(4)}` : `$${n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

let _coinSvgSeq = 0;

function _cleanPredTitle(text) {
  return String(text || '').replace(/^\s*⚡\s*/, '').trim();
}

function _detectCoinFromPred(obj) {
  const rawSym = String((obj && obj.underlying_symbol) || '').toUpperCase().replace('USDT', '');
  if (rawSym) return rawSym;
  const q = String((obj && (obj.question || obj.slug)) || '').toUpperCase();
  if (q.includes('BTC') || q.includes('BITCOIN') || q.includes('比特币')) return 'BTC';
  if (q.includes('ETH') || q.includes('ETHEREUM') || q.includes('以太坊')) return 'ETH';
  if (q.includes('SOL') || q.includes('SOLANA')) return 'SOL';
  if (q.includes('XRP') || q.includes('RIPPLE') || q.includes('瑞波')) return 'XRP';
  if (q.includes('BNB') || q.includes('BINANCE') || q.includes('币安')) return 'BNB';
  if (q.includes('DOGE') || q.includes('狗狗')) return 'DOGE';
  return '';
}

function _renderCoinLogoSvg(symRaw, small) {
  const sym = String(symRaw || '').toUpperCase().replace('USDT', '');
  const cls = small ? 'coin-logo-sm' : 'coin-logo-wrap';
  const r = 9;
  if (sym === 'BTC') {
    return `<span class="${cls}" aria-label="BTC"><svg viewBox="0 0 32 32" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect width="32" height="32" rx="${r}" fill="#F7931A"/>
      <path d="M22.38 14.08c.31-2.09-1.28-3.21-3.45-3.96l.71-2.83-1.72-.43-.69 2.75c-.45-.11-.92-.22-1.38-.33l.69-2.77-1.72-.43-.71 2.83c-.37-.09-.74-.17-1.1-.26l-2.38-.59-.46 1.84s1.28.29 1.25.31c.7.17.82.64.8 1l-.8 3.22c.05.01.11.03.18.06l-.18-.05-1.13 4.52c-.09.21-.3.53-.79.41.02.03-1.25-.31-1.25-.31l-.86 1.98 2.24.56c.42.1.83.21 1.23.32l-.72 2.87 1.72.43.71-2.83c.47.13.93.25 1.37.36l-.7 2.82 1.72.43.72-2.86c2.94.56 5.15.33 6.08-2.32.75-2.14-.04-3.37-1.58-4.18 1.13-.26 1.98-1 2.2-2.54zm-3.94 5.52c-.53 2.14-4.14.98-5.31.69l.95-3.8c1.17.29 4.92.87 4.36 3.11zm.53-5.55c-.48 1.94-3.48.96-4.46.71l.86-3.44c.97.24 4.11.69 3.6 2.73z" fill="#FFFFFF"/>
    </svg></span>`;
  }
  if (sym === 'ETH') {
    return `<span class="${cls}" aria-label="ETH"><svg viewBox="0 0 32 32" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect width="32" height="32" rx="${r}" fill="#627EEA"/>
      <path d="M16 5.5L9.8 16.2L16 19.9V5.5Z" fill="#FFFFFF" fill-opacity="0.78"/>
      <path d="M16 5.5L22.2 16.2L16 19.9V5.5Z" fill="#FFFFFF"/>
      <path d="M16 13.4L9.8 16.2L16 19.9L22.2 16.2L16 13.4Z" fill="#FFFFFF" fill-opacity="0.22"/>
      <path d="M16 26.5L9.8 17.5L16 21.2V26.5Z" fill="#FFFFFF" fill-opacity="0.78"/>
      <path d="M16 26.5L22.2 17.5L16 21.2V26.5Z" fill="#FFFFFF"/>
    </svg></span>`;
  }
  if (sym === 'SOL') {
    const gid = `solG_${(++_coinSvgSeq)}`;
    return `<span class="${cls}" aria-label="SOL"><svg viewBox="0 0 32 32" fill="none" xmlns="http://www.w3.org/2000/svg">
      <defs><linearGradient id="${gid}" x1="7" y1="24" x2="25" y2="8" gradientUnits="userSpaceOnUse"><stop stop-color="#9945FF"/><stop offset="0.52" stop-color="#3AA0FF"/><stop offset="1" stop-color="#14F195"/></linearGradient></defs>
      <rect width="32" height="32" rx="${r}" fill="#141923"/>
      <path d="M10.1 8.8H23.9C24.4 8.8 24.7 9.4 24.3 9.8L22.1 12C21.9 12.2 21.6 12.3 21.3 12.3H7.5C7 12.3 6.7 11.7 7.1 11.3L9.3 9.1C9.5 8.9 9.8 8.8 10.1 8.8Z" fill="url(#${gid})"/>
      <path d="M7.5 14.3H21.3C21.6 14.3 21.9 14.4 22.1 14.6L24.3 16.8C24.7 17.2 24.4 17.8 23.9 17.8H10.1C9.8 17.8 9.5 17.7 9.3 17.5L7.1 15.3C6.7 14.9 7 14.3 7.5 14.3Z" fill="url(#${gid})"/>
      <path d="M10.1 19.8H23.9C24.4 19.8 24.7 20.4 24.3 20.8L22.1 23C21.9 23.2 21.6 23.3 21.3 23.3H7.5C7 23.3 6.7 22.7 7.1 22.3L9.3 20.1C9.5 19.9 9.8 19.8 10.1 19.8Z" fill="url(#${gid})"/>
    </svg></span>`;
  }
  if (sym === 'XRP') {
    return `<span class="${cls}" aria-label="XRP"><svg viewBox="0 0 32 32" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect width="32" height="32" rx="${r}" fill="#23292F"/>
      <path d="M21.8 8.5H24.5L18.9 14C17.3 15.6 14.7 15.6 13.1 14L7.5 8.5H10.2L14.5 12.7C15.3 13.5 16.7 13.5 17.5 12.7L21.8 8.5Z" fill="#FFFFFF"/>
      <path d="M10.2 23.5H7.5L13.1 18C14.7 16.4 17.3 16.4 18.9 18L24.5 23.5H21.8L17.5 19.3C16.7 18.5 15.3 18.5 14.5 19.3L10.2 23.5Z" fill="#FFFFFF"/>
    </svg></span>`;
  }
  if (sym === 'BNB') {
    return `<span class="${cls}" aria-label="BNB"><svg viewBox="0 0 32 32" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect width="32" height="32" rx="${r}" fill="#F0B90B"/>
      <path d="M16 6.8L11.4 11.4L13.6 13.6L16 11.2L18.4 13.6L20.6 11.4L16 6.8ZM16 25.2L20.6 20.6L18.4 18.4L16 20.8L13.6 18.4L11.4 20.6L16 25.2ZM8.9 13.8L6.8 16L8.9 18.2L11.1 16L8.9 13.8ZM23.1 13.8L20.9 16L23.1 18.2L25.2 16L23.1 13.8ZM16 13.6L13.6 16L16 18.4L18.4 16L16 13.6Z" fill="#FFFFFF"/>
    </svg></span>`;
  }
  if (sym === 'DOGE') {
    return `<span class="${cls}" aria-label="DOGE"><svg viewBox="0 0 32 32" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect width="32" height="32" rx="${r}" fill="#C2A633"/>
      <path d="M11 8.8H16.2C20.5 8.8 23.2 11.4 23.2 16C23.2 20.6 20.5 23.2 16.2 23.2H11V8.8ZM13.8 11.4V20.6H16C18.8 20.6 20.3 18.9 20.3 16C20.3 13.1 18.8 11.4 16 11.4H13.8Z" fill="#FFFFFF"/>
      <rect x="8.8" y="14.7" width="8.6" height="2.4" rx="1" fill="#FFFFFF"/>
    </svg></span>`;
  }
  const coinCls = ['BTC', 'ETH', 'SOL', 'XRP'].includes(sym) ? sym.toLowerCase() : '';
  return `<span class="pred-coin-badge ${coinCls}">${escapeHtml(sym || 'COIN')}</span>`;
}

function _humanizePredHoldReason(jv) {
  if (!jv) return loc('暂观望 · 优势不足', 'Hold · No Clear Edge');
  const raw = String(isNonZhLang() ? (jv.summary_en || '') : (jv.summary_cn || '')).trim();
  if (isNonZhLang()) {
    if (!raw) return 'Hold · Waiting Setup';
    return raw.replace(/^\d+\/\d+\s*(?:Blocked|Hold)\s*·\s*/i, 'Hold · ');
  }
  if (raw.includes('禁逆势彩票')) return '暂观望 · 避开逆势冷门';
  if (raw.includes('胜率<')) return `暂观望 · ${raw.replace(/^\d+\/\d+\s*拦截\s*·\s*/, '')}`;
  if (raw.includes('未开盘')) return '暂观望 · 等待开盘';
  if (raw.includes('尾盘')) return '暂观望 · 临近结算封单';
  if (raw.includes('偏离')) return '暂观望 · 涨跌幅尚未拉开';
  if (raw.includes('价差') || raw.includes('滑点')) return '暂观望 · 盘口价差偏大';
  if (raw.includes('BTC龙头背离')) return '暂观望 · BTC 龙头反向';
  if (raw.includes('跨币广度背离')) return '暂观望 · 跨币种共振不足';
  if (raw.includes('插针防过热')) return '暂观望 · 剧烈插针保护';
  if (raw.includes('背离') || raw.includes('反转')) return '暂观望 · 短线波动反转';
  const cleaned = raw.replace(/^\d+\/\d+\s*拦截\s*·\s*/, '').trim();
  return cleaned ? `暂观望 · ${cleaned}` : '暂观望 · 等待高胜率信号';
}

function _renderAutopilotPill(apStatus, jobId) {
  if (!apStatus || !Array.isArray(apStatus.jobs)) return '';
  const job = apStatus.jobs.find(j => j.id === jobId);
  if (!job) return '';
  if (!apStatus.running) {
    return `<span class="pill pill-mute" style="font-size:11px;">${loc('后台自动调度待命', 'Autopilot Idle')}</span>`;
  }
  if (job.running) {
    return `<span class="pill pill-info" style="font-size:11px;">${loc('全自动运行中 · 正在刷新', 'Autopilot · Updating')}</span>`;
  }
  const nxt = Number(job.next_in_sec || 0);
  const nxtStr = nxt >= 60 ? `${Math.ceil(nxt / 60)}m` : `${nxt}s`;
  return `<span class="pill pill-gain" style="font-size:11px;" title="${escapeHtml(job.last_summary || '')}">${loc(`全自动运行 · ${nxtStr}后刷新`, `Autopilot · Next ${nxtStr}`)}</span>`;
}

const _PRED_COIN_ORDER = { BTC: 0, ETH: 1, SOL: 2, XRP: 3, BNB: 4, DOGE: 5 };

function _sortCryptoArenaRowsStable(rows) {
  const nowMs = Date.now();
  return rows.toSorted((a, b) => {
    const aIv = Math.max(60, Number(a.short_interval_sec || 300));
    const bIv = Math.max(60, Number(b.short_interval_sec || 300));
    const aClk = _computePredWindowClock(a.event_start_utc || '', a.end_date || '', aIv, a.seconds_to_expiry, a.window_started !== false, nowMs);
    const bClk = _computePredWindowClock(b.event_start_utc || '', b.end_date || '', bIv, b.seconds_to_expiry, b.window_started !== false, nowMs);
    // 1) 正在交易中的盘口永远在前，即将开盘在后
    const aUp = aClk.phase === 'upcoming' ? 1 : 0;
    const bUp = bClk.phase === 'upcoming' ? 1 : 0;
    if (aUp !== bUp) return aUp - bUp;
    // 2) 周期固定：5m 在前，15m 在后
    if (aIv !== bIv) return aIv - bIv;
    // 3) 币种固定槽位：BTC -> ETH -> SOL -> XRP -> 其余按字母
    const aSym = String(a.underlying_symbol || '').replace('USDT', '') || String(a.slug || '').split('-')[0].toUpperCase() || 'ZZZ';
    const bSym = String(b.underlying_symbol || '').replace('USDT', '') || String(b.slug || '').split('-')[0].toUpperCase() || 'ZZZ';
    const aRank = _PRED_COIN_ORDER[aSym] ?? 99;
    const bRank = _PRED_COIN_ORDER[bSym] ?? 99;
    if (aRank !== bRank) return aRank - bRank;
    if (aSym !== bSym) return aSym.localeCompare(bSym);
    // 4) 同币同周期按到期时间固定
    const aEnd = String(a.end_date || '');
    const bEnd = String(b.end_date || '');
    if (aEnd !== bEnd) return aEnd.localeCompare(bEnd);
    return String(a.market_id || '').localeCompare(String(b.market_id || ''));
  });
}

function _renderCryptoArenaCards(rows) {
  const orderedRows = _sortCryptoArenaRowsStable(rows);
  let html = '<div class="pred-arena-grid">';
  for (const r of orderedRows) {
    const act = String(r.action || 'PASS');
    const sym = String(r.underlying_symbol || '').replace('USDT', '') || String(r.slug || '').split('-')[0].toUpperCase() || 'COIN';
    const coinCls = ['BTC', 'ETH', 'SOL', 'XRP'].includes(sym) ? sym.toLowerCase() : '';
    const ivMin = Math.max(1, Math.round((Number(r.short_interval_sec) || 300) / 60));
    const fbStarted = r.window_started !== false;
    const ivSec = Math.max(60, Number(r.short_interval_sec || 300));
    const clk = _computePredWindowClock(r.event_start_utc || '', r.end_date || '', ivSec, r.seconds_to_expiry, fbStarted, Date.now());
    const started = clk.phase !== 'upcoming';
    const cdPct = clk.pct;
    const cdCls = clk.phase === 'live' ? (clk.remSec <= 60 ? 'urgent' : 'live') : '';
    const cdText = _formatPredClockText(clk);

    const mktUp = Number(r.market_prob_yes || 0.5) * 100;
    const calUp = Number(r.calibrated_prob_yes || 0.5) * 100;
    const askUp = Number(r.clob_best_ask_yes || r.market_prob_yes || 0.5) * 100;
    const askDn = Number(r.clob_best_ask_no || r.market_prob_no || 0.5) * 100;
    const multUp = askUp > 1 ? (100 / askUp) : 0;
    const multDn = askDn > 1 ? (100 / askDn) : 0;
    const edge = Number(r.net_edge_pct || 0);
    const deltaPct = Number(r.delta_pct || 0);
    const deltaCls = deltaPct > 0.001 ? 'up' : (deltaPct < -0.001 ? 'dn' : 'flat');
    const cardCls = act === 'BET_YES' ? 'edge-up' : (act === 'BET_NO' ? 'edge-down' : '');

    const stUtc = String(r.event_start_utc || '').slice(11, 16);
    const edUtc = String(r.end_date || '').slice(11, 16);
    const winSlot = (stUtc && edUtc) ? `${stUtc}–${edUtc} UTC` : `${ivMin}m`;
    const isClob = r.book_source === 'CLOB_L2';
    const slipBps = Number(r.entry_slippage_bps || 0);
    const depthUsd = Number(r.clob_depth_usd || r.liquidity_usd || 0);
    const stakeSug = Number(r.suggested_stake_usd || 0);
    const isBin = r.venue === 'binance_prediction';
    const nuDf = Number(r.nu_df || 6.0);
    const jReg = String(r.jump_regime || 'CALM');
    const gaussUp = Number(r.bsm_gaussian_prob_up || r.calibrated_prob_yes || 0.5) * 100;
    const vol1m = Number(r.sigma_1m_pct || 0);

    // 量化微结构完整参数折叠进 tooltip，界面只留 3 秒能懂的关键信息
    const quantTip = loc(
      `模型: Student-t (ν=${nuDf.toFixed(1)}, 高斯对照 ${gaussUp.toFixed(1)}%) | 1m 波动率: ${vol1m.toFixed(2)}% | 盘口: ${isClob ? `CLOB L2 滑点 ${slipBps.toFixed(1)}bps · 深度 ${fmtCompactUsd(depthUsd)}` : `Gamma 流动性 ${fmtCompactUsd(depthUsd)}`}`,
      `Model: Student-t (nu=${nuDf.toFixed(1)}, Gauss ${gaussUp.toFixed(1)}%) | 1m Vol: ${vol1m.toFixed(2)}% | Book: ${isClob ? `CLOB L2 ${slipBps.toFixed(1)}bps · Depth ${fmtCompactUsd(depthUsd)}` : `Gamma ${fmtCompactUsd(depthUsd)}`}`
    );

    const statusChip = isBin
      ? `<span class="pred-meta-chip warn">Binance</span>`
      : (jReg === 'JUMP_FAT_TAIL'
        ? `<span class="pred-meta-chip warn" title="${escapeHtml(quantTip)}">${loc('急波动保护', 'Volatility Guard')}</span>`
        : `<span class="pred-meta-chip" title="${escapeHtml(quantTip)}">${isClob ? loc('实盘盘口', 'Live Book') : 'Gamma'}</span>`);

    const aiDiff = calUp - mktUp;
    const aiColor = aiDiff >= 1.5 ? 'var(--gain)' : (aiDiff <= -1.5 ? 'var(--loss)' : 'var(--ink)');
    const markerCls = aiDiff >= 1.5 ? 'bull' : (aiDiff <= -1.5 ? 'bear' : '');
    const jv = r.jury_verdict || null;
    const verdictHtml = (() => {
      if (stakeSug > 0 && (!jv || jv.passed) && (act === 'BET_YES' || act === 'BET_NO')) {
        const isUp = act === 'BET_YES';
        const dirTxt = isUp ? loc('建议买涨', 'Buy UP') : loc('建议买跌', 'Buy DOWN');
        return `<span class="pred-verdict-chip ${isUp ? 'go-up' : 'go-dn'}" title="${escapeHtml(quantTip)}">${dirTxt} · ${fmtUsd(stakeSug)}</span>`;
      }
      const jTip = jv ? `${isNonZhLang() ? (jv.summary_en || '') : (jv.summary_cn || '')} | ${quantTip}` : quantTip;
      return `<span class="pred-verdict-chip" title="${escapeHtml(jTip)}">${escapeHtml(_humanizePredHoldReason(jv))}</span>`;
    })();

    html += `<div class="pred-card ${cardCls}">
      <div class="pred-card-head">
        <div class="pred-card-title-wrap">
          ${_renderCoinLogoSvg(sym, false)}
          <div>
            <div class="pred-card-name">${escapeHtml(sym)} · ${ivMin}${loc('分钟涨跌', 'm Up/Down')}</div>
            <div class="pred-card-sub">
              <span>${escapeHtml(winSlot)}</span>
              <span>·</span>
              <span>${started ? loc('交易中', 'Live') : loc('即将开盘', 'Upcoming')}</span>
              ${statusChip}
            </div>
          </div>
        </div>
        <div class="pred-cd-box">
          <span class="pred-cd-pill ${cdCls} pred-cd-live" data-start-iso="${escapeHtml(r.event_start_utc || '')}" data-end-iso="${escapeHtml(r.end_date || '')}" data-iv-sec="${ivSec}" data-started="${started ? '1' : '0'}">${cdText}</span>
          <div class="pred-cd-bar"><span style="width:${cdPct.toFixed(1)}%"></span></div>
        </div>
      </div>

      <div class="pred-price-strip" title="${escapeHtml(quantTip)}">
        <div class="pred-price-main">
          <span class="pred-spot-num">${_fmtCryptoPx(r.spot_price)}</span>
          <span class="pred-delta-badge ${deltaCls}">${deltaPct >= 0 ? '+' : ''}${deltaPct.toFixed(3)}%</span>
        </div>
        <span class="pred-open-ref">${loc('开盘价', 'Open')} ${_fmtCryptoPx(r.window_open_price)}</span>
      </div>

      <div class="pred-duel-box">
        <div class="pred-duel-labels">
          <span>${loc('市场看涨', 'Market UP')} <b>${mktUp.toFixed(1)}%</b></span>
          <span title="${escapeHtml(quantTip)}">${loc('LLM大模型预测看涨', 'LLM Forecast')} <b style="color:${aiColor}">${calUp.toFixed(1)}%</b></span>
        </div>
        <div class="pred-duel-track" title="${escapeHtml(quantTip)}">
          <div class="pred-duel-mkt" style="width:${Math.max(4, Math.min(96, mktUp)).toFixed(1)}%"></div>
          <div class="pred-duel-marker ${markerCls}" style="left:${Math.max(3, Math.min(97, calUp)).toFixed(1)}%"></div>
        </div>
        <div class="pred-duel-foot">
          <span>${loc('扣费净优势', 'Net Edge')} <span class="pred-edge-tag ${edge >= 1.5 && act !== 'PASS' ? 'gain' : 'muted'}">${edge >= 0 ? '+' : ''}${edge.toFixed(2)}%</span></span>
          ${verdictHtml}
        </div>
      </div>

      <div class="pred-trade-row">
        <button type="button" class="pred-side-btn up ${act === 'BET_YES' ? 'recommended' : ''}" onclick="placeBestPredBet('${escapeHtml(r.market_id)}','YES')">
          <span>${loc('买涨 UP', 'BUY UP')}</span>
          <span class="pred-side-right"><span class="pred-side-px">${askUp.toFixed(1)}¢</span><span class="pred-side-mult">${multUp > 0 ? `${multUp.toFixed(1)}×` : ''}</span></span>
        </button>
        <button type="button" class="pred-side-btn down ${act === 'BET_NO' ? 'recommended' : ''}" onclick="placeBestPredBet('${escapeHtml(r.market_id)}','NO')">
          <span>${loc('买跌 DOWN', 'BUY DOWN')}</span>
          <span class="pred-side-right"><span class="pred-side-px">${askDn.toFixed(1)}¢</span><span class="pred-side-mult">${multDn > 0 ? `${multDn.toFixed(1)}×` : ''}</span></span>
        </button>
      </div>
    </div>`;
  }
  html += '</div>';
  return html;
}

function _renderMacroMatrixTable(rows) {
  let html = `<div class="table-box"><table class="pred-macro-table">
    <colgroup>
      <col style="width:44%;">
      <col style="width:8%;">
      <col style="width:12%;">
      <col style="width:9%;">
      <col style="width:11%;">
      <col style="width:8%;">
      <col style="width:8%;">
    </colgroup>
    <thead><tr>
      <th>${loc('预测事件与中文说明', 'Prediction Event')}</th>
      <th class="num">${loc('市场赔率', 'Mkt')}</th>
      <th class="num">${loc('先验 → 校准', 'Prior → Cal')}</th>
      <th class="num">${loc('净 Edge', 'Net Edge')}</th>
      <th class="ctr">${loc('建议方向', 'Signal')}</th>
      <th class="num">${loc('1/4 凯利', 'Kelly')}</th>
      <th class="ctr">${loc('操作', 'Trade')}</th>
    </tr></thead><tbody>`;
  for (const r of rows) {
    const isShort = Boolean(r.is_crypto_short);
    const act = String(r.action || 'PASS');
    const actCls = act === 'BET_YES' ? 'pill-gain' : (act === 'BET_NO' ? 'pill-loss' : 'pill-mute');
    const actTxt = isShort
      ? (act === 'BET_YES' ? loc('买 UP 看涨', 'BUY UP') : (act === 'BET_NO' ? loc('买 DOWN 看跌', 'BUY DOWN') : loc('观望 PASS', 'PASS')))
      : (act === 'BET_YES' ? loc('买 YES', 'BUY YES') : (act === 'BET_NO' ? loc('买 NO', 'BUY NO') : loc('观望 PASS', 'PASS')));
    const edge = Number(r.net_edge_pct || 0);
    const qTitle = isNonZhLang() ? r.question : toLocaleZh(r.question_zh || r.question);
    const qSub = isNonZhLang()
      ? (isShort ? `${r.category || ''} · ${r.seconds_to_expiry || 0}s left` : `${r.category || ''} · ${r.days_to_expiry}d left`)
      : toLocaleZh(r.summary_zh || `${r.category || ''} · 距结算 ${r.days_to_expiry} 天`);
    const origLine = isNonZhLang() ? '' : `<div class="pred-q-en">${escapeHtml(r.question || '')}</div>`;
    const srcTag = r.venue === 'binance_prediction'
      ? `<span class="pill pill-warn" style="font-size:10px;padding:1px 5px;margin-right:6px;">Binance</span>`
      : (isShort ? `<span class="pill pill-turbo" style="font-size:10px;padding:1px 5px;margin-right:6px;">BSM ${Math.max(1, Math.round((r.short_interval_sec || 300) / 60))}m</span>` : '');
    const bookTag = r.book_source === 'CLOB_L2'
      ? `<span class="pill pill-gain" style="font-size:10px;padding:0 5px;">CLOB L2</span>`
      : '';
    const midSafe = escapeHtml(String(r.market_id || ''));
    const exp = _predExpandedIds.has(String(r.market_id || ''));

    html += `<tr>
      <td class="pred-q-cell">
        <div class="pred-q-zh">${srcTag}${escapeHtml(qTitle)}</div>
        ${origLine}
        <div class="pred-q-sum">
          <span>${escapeHtml(qSub)}</span>
          <span class="muted">· ${loc('流动性', 'Liq')} ${fmtCompactUsd(r.liquidity_usd)} / ${loc('成交', 'Vol')} ${fmtCompactUsd(r.volume_usd)}</span>
          ${bookTag}
          <button type="button" class="btn" style="padding:1px 6px;font-size:10.5px;" onclick="togglePredMacroDetail('${midSafe}')">${loc('论据', 'Thesis')}</button>
        </div>
      </td>
      <td class="num">${(Number(r.market_prob_yes || 0) * 100).toFixed(1)}%</td>
      <td class="num">${(Number(r.blind_prior_yes || 0) * 100).toFixed(1)}% → <b>${(Number(r.calibrated_prob_yes || 0) * 100).toFixed(1)}%</b></td>
      <td class="num ${edge >= (isShort ? 3.5 : 6) ? 'gain' : 'muted'}" style="font-weight:700">${edge >= 0 ? '+' : ''}${edge.toFixed(2)}%</td>
      <td class="ctr"><span class="pill ${actCls}">${escapeHtml(actTxt)}</span></td>
      <td class="num">${fmtUsd(r.suggested_stake_usd || 0)}</td>
      <td class="ctr"><button type="button" class="btn" style="padding:4px 9px;font-size:11.5px;" onclick="placeBestPredBet('${midSafe}')">${loc('建仓', 'Bet')}</button></td>
    </tr>
    <tr class="pred-detail-row" id="pred-det-${midSafe}" style="display:${exp ? '' : 'none'};">
      <td colspan="7">
        <div><b style="color:var(--gain)">${loc('正方/量化依据', 'Pro / Quant')}:</b> ${escapeHtml(r.pro_case || '-')}</div>
        <div style="margin-top:4px;"><b style="color:var(--loss)">${loc('反方/摩擦风险', 'Con / Friction')}:</b> ${escapeHtml(r.con_case || '-')} · CLOB ${r.book_source === 'CLOB_L2' ? `${loc('卖一', 'Ask')} ${(Number(r.clob_best_ask_yes || 0) * 100).toFixed(1)}¢ / ${loc('滑点', 'Slip')} ${Number(r.entry_slippage_bps || 0).toFixed(1)}bps` : 'Gamma Fallback'}</div>
      </td>
    </tr>`;
  }
  html += '</tbody></table></div>';
  return html;
}

function renderPredictionLedgerPanel(d, forceRedraw = false) {
  const lg = d.ledger || {};
  const auto = d.auto_status || {};
  const pPos = lg.positions || [];
  const pSettled = (lg.settled || []).toReversed();
  const pLogs = auto.recent_events || [];

  const elPosC = document.getElementById('predTabPosCount');
  const elSetC = document.getElementById('predTabSetCount');
  const elLogC = document.getElementById('predTabLogCount');
  const elArbC = document.getElementById('predTabArbCount');
  const archList = Array.isArray(d.archived_ledgers) ? d.archived_ledgers : [];
  const tabsBar = document.getElementById('predLedgerTabs');
  if (tabsBar && !tabsBar.querySelector('button[data-tab="archives"]')) {
    const abtn = document.createElement('button');
    abtn.type = 'button';
    abtn.dataset.tab = 'archives';
    abtn.innerHTML = `<span id="predTabArchLabel">${loc('历史归档', 'Archives')}</span> <span id="predTabArchCount">(0)</span>`;
    abtn.addEventListener('click', () => setPredLedgerTab('archives'));
    tabsBar.appendChild(abtn);
  }
  const elArchLbl = document.getElementById('predTabArchLabel');
  const elArchC = document.getElementById('predTabArchCount');
  if (elArchLbl) elArchLbl.textContent = loc('历史归档', 'Archives');
  if (elArchC) elArchC.textContent = `(${archList.length})`;
  const arbOps = (d.arb_scan && Array.isArray(d.arb_scan.opportunities)) ? d.arb_scan.opportunities : [];
  if (elPosC) elPosC.textContent = `(${pPos.length})`;
  if (elSetC) elSetC.textContent = `(${pSettled.length})`;
  if (elLogC) elLogC.textContent = `(${pLogs.length})`;
  if (elArbC) elArbC.textContent = `(${arbOps.length})`;
  document.getElementById('predPosCountPill').textContent = `${pPos.length} ${loc('活跃', 'open')} · ${pSettled.length} ${loc('历史', 'closed')}`;

  const posBox = document.getElementById('predLedgerBox');
  if (!posBox) return;

  if (_predLedgerTab === 'archives') {
    if (!archList.length) { pqSetHtml(posBox, `<div class="empty">${loc('暂无历史归档账本（archive/ 目录为空）。', 'No archived prediction ledgers found.')}</div>`); return; }
    const selFile = (_predArchiveState.selectedFile && archList.some(a => a.filename === _predArchiveState.selectedFile)) ? _predArchiveState.selectedFile : archList[0].filename;
    if (!_predArchiveState.cache[selFile] && !_predArchiveState.loading && !_predArchiveState.error) loadPredArchiveDetail(selFile, false);
    const detail = _predArchiveState.cache[selFile] || null;
    const sum = (detail && detail.summary) || archList.find(a => a.filename === selFile) || archList[0];
    const optsHtml = archList.map(a => `<option value="${escapeHtml(a.filename)}"${a.filename === selFile ? ' selected' : ''}>${escapeHtml(`${a.filename} · ${a.settled_count}${loc('结', ' closed')} / ${a.open_count}${loc('持', ' open')} · ${fmtSignedUsd(a.realized_pnl_usd)}`)}</option>`).join('');
    let ah = `<div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;padding:8px 10px;margin-bottom:8px;border:1px solid var(--border);border-radius:8px;background:var(--sub-bg);"><div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;"><span class="pill pill-mute">${loc('只读历史归档 · 不计入 V2 校准与实盘门禁', 'READ-ONLY ARCHIVE · EXCLUDED FROM V2')}</span><select id="predArchiveSelect" class="input" style="max-width:420px;padding:4px 8px;font-size:12px;">${optsHtml}</select></div><div style="display:flex;gap:12px;font-size:12px;color:var(--muted);"><span>${loc('账面已结', 'Realized')}: <b class="${Number(sum.realized_pnl_usd || 0) >= 0 ? 'gain' : 'loss'}">${fmtSignedUsd(sum.realized_pnl_usd)}</b></span><span>${loc('已结', 'Settled')}: <b>${Number(sum.settled_count || 0)}</b> (${loc('胜', 'W')} ${Number(sum.win_count || 0)})</span><span>${loc('归档持仓', 'Open')}: <b>${Number(sum.open_count || 0)}</b></span><span>${loc('套利篮', 'Arbs')}: <b>${Number(sum.arb_count || 0)}</b></span></div></div>`;
    if (_predArchiveState.loading && !detail) ah += `<div class="empty">${loc('正在加载历史归档明细…', 'Loading archive...')}</div>`;
    else if (_predArchiveState.error && !detail) ah += `<div class="empty">${escapeHtml(_predArchiveState.error)}</div>`;
    else if (detail) {
      const aSettled = Array.isArray(detail.settled) ? detail.settled : [], aPos = Array.isArray(detail.positions) ? detail.positions : [];
      if (!aSettled.length && !aPos.length) ah += `<div class="empty">${loc('该归档文件无交易明细。', 'No records in this archive.')}</div>`;
      else {
        ah += `<div class="table-box pred-ledger-scroll" data-scroll-id="pred-arch"><table class="pred-macro-table"><thead><tr><th>${loc('历史事件（只读）', 'Archived Event')}</th><th class="ctr">${loc('状态 / 方向', 'Status / Side')}</th><th class="num">${loc('进场 → 退出/现价', 'Entry → Exit')}</th><th class="num">${loc('本金', 'Stake')}</th><th class="num">${loc('账面盈亏', 'PnL')}</th><th class="num">${loc('时间 (UTC)', 'Time')}</th></tr></thead><tbody>`;
        for (const p of aPos) {
          const ep = Number(p.entry_prob || 0.5), cp = Number(p.current_prob || ep), upnl = Number(p.unrealized_pnl_usd ?? (Number(p.shares || 0) * cp - Number(p.stake_usd || 0)));
          ah += `<tr><td class="pred-q-cell"><div class="pred-q-zh">${escapeHtml(String(p.question || p.market_id || ''))}</div><div class="pred-q-en">${escapeHtml(String(p.strategy_pillar || 'LEGACY'))}</div></td><td class="ctr"><span class="pill pill-info">${loc('归档时未平', 'OPEN')}</span> <span class="pill ${p.side === 'YES' ? 'pill-gain' : 'pill-loss'}">${escapeHtml(String(p.side || ''))}</span></td><td class="num">${(ep * 100).toFixed(1)}¢ → ${(cp * 100).toFixed(1)}¢</td><td class="num">${fmtUsd(p.stake_usd)}</td><td class="num ${upnl >= 0 ? 'gain' : 'loss'}">${fmtSignedUsd(upnl)}</td><td class="num">${escapeHtml(String(p.opened_utc || '').slice(0, 16).replace('T', ' '))}</td></tr>`;
        }
        for (const s of aSettled.slice(0, 100)) {
          const ep = Number(s.entry_prob || 0.5), xp = s.exit_prob != null ? Number(s.exit_prob) : (s.outcome_won ? 1.0 : 0.0), pnl = Number(s.pnl_usd || 0), stLbl = s.settlement_type === 'EARLY_EXIT' ? loc('早退', 'EARLY') : (s.outcome_won ? loc('胜出', 'WON') : loc('未中', 'LOST'));
          ah += `<tr><td class="pred-q-cell"><div class="pred-q-zh">${escapeHtml(String(s.question || s.market_id || ''))}</div><div class="pred-q-en">${escapeHtml(String(s.strategy_pillar || 'LEGACY'))}</div></td><td class="ctr"><span class="pill ${pnl >= 0 ? 'pill-gain' : 'pill-loss'}">${escapeHtml(stLbl)}</span> <span class="pill pill-mute">${escapeHtml(String(s.side || ''))}</span></td><td class="num">${(ep * 100).toFixed(1)}¢ → ${(xp * 100).toFixed(1)}¢</td><td class="num">${fmtUsd(s.stake_usd)}</td><td class="num ${pnl >= 0 ? 'gain' : 'loss'}" style="font-weight:700">${fmtSignedUsd(pnl)}</td><td class="num">${escapeHtml(String(s.settled_utc || '').slice(0, 16).replace('T', ' '))}</td></tr>`;
        }
        ah += '</tbody></table></div>';
      }
    }
    pqSetHtml(posBox, ah); posBox.classList.remove('empty');
    const selEl = document.getElementById('predArchiveSelect');
    if (selEl) selEl.addEventListener('change', (ev) => { const nextF = String(ev.target && ev.target.value ? ev.target.value : '').trim(); if (nextF) loadPredArchiveDetail(nextF, false); });
    return;
  }

  if (_predLedgerTab === 'positions') {
    if (pPos.length === 0) {
      pqSetHtml(posBox, `<div class="empty">${loc('当前无活跃预测持仓：点击上方卡片「买 UP / 买 DOWN」或开启顶部 7×24 自治引擎自动捕捉 5m/15m 机会。', 'No active prediction positions.')}</div>`);
      return;
    }
    let lh = `<div class="table-box pred-ledger-scroll" data-scroll-id="pred-pos"><table class="pred-macro-table">
      <colgroup>
        <col style="width:36%;">
        <col style="width:9%;">
        <col style="width:14%;">
        <col style="width:11%;">
        <col style="width:10%;">
        <col style="width:9%;">
        <col style="width:11%;">
      </colgroup>
      <thead><tr>
        <th>${loc('合约与场次', 'Contract')}</th>
        <th class="ctr">${loc('方向/来源', 'Side')}</th>
        <th class="num">${loc('建仓 → 实时卖价', 'Entry → Bid')}</th>
        <th class="num">${loc('实时浮盈亏', 'Unrealized')}</th>
        <th class="num">${loc('本金 / 份额', 'Stake / Sh')}</th>
        <th class="num">${loc('模型胜率', 'Model P')}</th>
        <th class="ctr">${loc('盘中操作', 'Action')}</th>
      </tr></thead><tbody>`;
    for (const p of pPos) {
      const ep = Number(p.entry_prob || 0.5);
      const cp = Number(p.current_prob || ep);
      const upnl = Number(p.unrealized_pnl_usd ?? (Number(p.shares || 0) * cp - Number(p.stake_usd || 0)));
      const uret = Number(p.unrealized_return_pct ?? (Number(p.stake_usd || 0) > 0 ? (upnl / Number(p.stake_usd)) * 100 : 0));
      const sideLbl = p.is_crypto_short ? (p.side === 'YES' ? 'UP' : 'DOWN') : p.side;
      const modeBadge = p.entry_mode === 'AUTO_PILOT'
        ? '<span class="pill pill-info" style="font-size:10px;padding:0 5px;margin-left:4px;">AUTO</span>'
        : '';
      const midSafe = escapeHtml(String(p.market_id || ''));
      const coinSym = _detectCoinFromPred(p);
      const coinIco = coinSym ? _renderCoinLogoSvg(coinSym, true) : '';
      const rawTitle = _cleanPredTitle(p.question || p.market_id);
      const dispTitle = isNonZhLang() ? localizeBackendText(rawTitle) : rawTitle;
      lh += `<tr>
        <td class="pred-q-cell">
          <div class="pred-q-zh pred-q-row">${coinIco}<span>${escapeHtml(dispTitle)}</span></div>
          <div class="pred-q-en">${p.end_date ? `${loc('到期', 'End')} ${escapeHtml(String(p.end_date).slice(11, 19))} UTC` : ''} ${p.mtm_book_source ? `· ${escapeHtml(p.mtm_book_source)}` : ''}</div>
        </td>
        <td class="ctr"><span class="pill ${p.side === 'YES' ? 'pill-gain' : 'pill-loss'}">${escapeHtml(sideLbl)}</span>${modeBadge}</td>
        <td class="num">${(ep * 100).toFixed(1)}¢ → <b>${(cp * 100).toFixed(1)}¢</b></td>
        <td class="num ${upnl >= 0 ? 'gain' : 'loss'}" style="font-weight:700">${fmtSignedUsd(upnl)} (${uret >= 0 ? '+' : ''}${uret.toFixed(1)}%)</td>
        <td class="num">${fmtUsd(p.stake_usd)} <span class="muted">/ ${fmtNum(p.shares, 1)}</span></td>
        <td class="num">${(Number(p.live_model_prob_side || p.calibrated_prob_side || 0) * 100).toFixed(1)}%</td>
        <td class="ctr"><button type="button" class="btn" style="padding:3px 9px;font-size:11.5px;border-color:var(--warn-bd);color:var(--warn);" onclick="closePredPositionEarly('${midSafe}')"><svg class="sf-ico" style="width:12px;height:12px;" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>${loc('提前平仓', 'Close Early')}</button></td>
      </tr>`;
    }
    lh += '</tbody></table></div>';
    pqSetHtml(posBox, lh);
    posBox.classList.remove('empty');
    return;
  }

  if (_predLedgerTab === 'settled') {
    if (pSettled.length === 0) {
      pqSetHtml(posBox, `<div class="empty">${loc('暂无已结算或提前平仓记录，5m/15m 到期后会自动按币安收盘价结算并记录 Brier 校准分。', 'No settled bets yet.')}</div>`);
      return;
    }
    let sh = `<div class="table-box pred-ledger-scroll" data-scroll-id="pred-settled"><table class="pred-macro-table">
      <colgroup>
        <col style="width:36%;">
        <col style="width:12%;">
        <col style="width:11%;">
        <col style="width:12%;">
        <col style="width:14%;">
        <col style="width:15%;">
      </colgroup>
      <thead><tr>
        <th>${loc('已结事件', 'Settled Event')}</th>
        <th class="ctr">${loc('方式 / 方向', 'Type / Side')}</th>
        <th class="num">${loc('进场 → 结算', 'Entry → Exit')}</th>
        <th class="num">${loc('净盈亏', 'Net PnL')}</th>
        <th class="num">${loc('Brier (模型 vs 市场)', 'Brier')}</th>
        <th class="num">${loc('结算时间', 'Time')}</th>
      </tr></thead><tbody>`;
    for (const s of pSettled.slice(0, 40)) {
      const isEarly = s.settlement_type === 'EARLY_EXIT';
      const pnl = Number(s.pnl_usd || 0);
      const exitStr = isEarly ? `${(Number(s.exit_prob || 0) * 100).toFixed(1)}¢` : (s.outcome_won ? '100¢' : '0¢');
      const brierHtml = (typeof s.model_brier === 'number' && typeof s.market_brier === 'number')
        ? `<span class="${s.model_brier <= s.market_brier ? 'gain' : 'loss'}">${s.model_brier.toFixed(4)}</span> <span class="muted">vs ${s.market_brier.toFixed(4)}</span>`
        : `<span class="muted">${s.is_crypto_short ? loc('待到期回填', 'Pending Expiry') : loc('提前平仓不计入', 'Early Exit')}</span>`;
      const sCoin = _detectCoinFromPred(s);
      const sCoinIco = sCoin ? _renderCoinLogoSvg(sCoin, true) : '';
      const sRawTitle = _cleanPredTitle(s.question || s.market_id);
      const sDispTitle = isNonZhLang() ? localizeBackendText(sRawTitle) : sRawTitle;
      const sExitReason = s.exit_reason ? (isNonZhLang() ? localizeBackendText(s.exit_reason) : s.exit_reason) : '';
      sh += `<tr>
        <td class="pred-q-cell">
          <div class="pred-q-zh pred-q-row">${sCoinIco}<span>${escapeHtml(sDispTitle)}</span></div>
          ${sExitReason ? `<div class="pred-q-en">${escapeHtml(sExitReason)}</div>` : ''}
        </td>
        <td class="ctr">
          <span class="pill ${isEarly ? 'pill-warn' : 'pill-info'}" style="font-size:10.5px;">${isEarly ? loc('盘中平仓', 'Early') : loc('到期结算', 'Expiry')}</span>
          <span class="pill ${s.side === 'YES' ? 'pill-gain' : 'pill-loss'}" style="font-size:10.5px;">${escapeHtml(s.side)}</span>
        </td>
        <td class="num">${(Number(s.entry_prob || 0) * 100).toFixed(1)}¢ → <b>${exitStr}</b></td>
        <td class="num ${pnl >= 0 ? 'gain' : 'loss'}" style="font-weight:700">${fmtSignedUsd(pnl)}</td>
        <td class="num">${brierHtml}</td>
        <td class="num muted">${fmtBjTime(s.settled_utc)}</td>
      </tr>`;
    }
    sh += '</tbody></table></div>';
    pqSetHtml(posBox, sh);
    posBox.classList.remove('empty');
    return;
  }

  // 自动交易日志 Tab（账本卡第 3 签）
  if (pLogs.length === 0) {
    pqSetHtml(posBox, `<div class="empty">${loc('暂无自动交易动作记录：开启自动交易后，每轮建仓、盘中止盈、尾盘保护与到期结算都会实时记录于此。', 'No auto-trade events yet.')}</div>`);
    return;
  }
  let logHtml = '<div class="pred-auto-log pred-ledger-scroll" data-scroll-id="pred-autolog">';
  for (const ev of pLogs) {
    const k = String(ev.kind || 'SCAN');
    const kCls = k === 'ENTRY' ? 'pill-info' : (k === 'EARLY_TP' || k === 'SETTLE' ? 'pill-gain' : (k === 'EARLY_SL' ? 'pill-warn' : (k === 'HALT' || k === 'ERROR' ? 'pill-loss' : 'pill-mute')));
    const msgTxt = isNonZhLang() ? localizeBackendText(ev.message || '') : (ev.message || '');
    logHtml += `<div class="pred-log-item">
      <span class="pred-log-ts">${fmtBjTime(ev.ts_utc)}</span>
      <span class="pill ${kCls}" style="font-size:10px;padding:1px 6px;">${escapeHtml(k)}</span>
      <span style="color:var(--ink);">${escapeHtml(msgTxt)}</span>
    </div>`;
  }
  logHtml += '</div>';
  pqSetHtml(posBox, logHtml);
  posBox.classList.remove('empty');
}

function renderPredictionEnginePanel(d, forceRedraw = false) {
  const engBox = document.getElementById('predEngineBox');
  if (!engBox || !d) return;
  const arbOps = Array.isArray(d.arbitrage && d.arbitrage.opportunities) ? d.arbitrage.opportunities : [];
  const arbCntEl = document.getElementById('predTabArbCount');
  if (arbCntEl) arbCntEl.textContent = `(${arbOps.length})`;

  if (_predEngineTab === 'routea') {
    if (Date.now() - (_routeAState.lastFetchMs || 0) > 12000) {
      loadRouteAStatus(true);
    }
    pqSetHtml(engBox, _renderRouteAPanel(d));
    engBox.classList.remove('empty');
    return;
  }
  if (_predEngineTab === 'calibration') {
    pqSetHtml(engBox, _renderPredictionCalibrationLab(d));
    engBox.classList.remove('empty');
    return;
  }
  if (_predEngineTab === 'arbitrage') {
    pqSetHtml(engBox, _renderPredictionArbRadar(d));
    engBox.classList.remove('empty');
    return;
  }
  if (_predEngineTab === 'prismmake') {
    if (Date.now() - (_prismMakeState.lastFetchMs || 0) > 6000) {
      loadPrismMakeStatus();
    }
    pqSetHtml(engBox, _renderPrismMakePanel());
    engBox.classList.remove('empty');
    return;
  }
  if (_predEngineTab === 'livegate') {
    pqSetHtml(engBox, _renderPredictionLiveGatePanel(d));
    engBox.classList.remove('empty');
  }
}

function _buildReliabilitySvg(bins) {
  const W = 440, H = 205, pL = 38, pR = 14, pT = 12, pB = 26;
  const cw = W - pL - pR, ch = H - pT - pB;
  const sx = v => pL + v * cw;
  const sy = v => pT + (1 - v) * ch;
  let grid = '';
  for (let i = 0; i <= 4; i++) {
    const v = i * 0.25;
    const y = sy(v).toFixed(1), x = sx(v).toFixed(1);
    grid += `<line x1="${pL}" y1="${y}" x2="${W - pR}" y2="${y}" stroke="var(--divider)" stroke-width="1"/>`;
    grid += `<text x="${pL - 5}" y="${(sy(v) + 3).toFixed(1)}" text-anchor="end" font-size="9.5" fill="var(--muted)">${Math.round(v * 100)}%</text>`;
    grid += `<text x="${x}" y="${H - 7}" text-anchor="middle" font-size="9.5" fill="var(--muted)">${Math.round(v * 100)}%</text>`;
  }
  const diag = `<line x1="${sx(0)}" y1="${sy(0)}" x2="${sx(1)}" y2="${sy(1)}" stroke="var(--muted)" stroke-width="1.2" stroke-dasharray="4 4" opacity="0.65"/>`;
  const tPts = [], gPts = [];
  let dots = '';
  for (const b of (bins || [])) {
    if (b.count > 0 && typeof b.t_pred === 'number' && typeof b.t_actual === 'number') {
      const tx = sx(b.t_pred).toFixed(1), ty = sy(b.t_actual).toFixed(1);
      tPts.push(`${tx},${ty}`);
      dots += `<circle cx="${tx}" cy="${ty}" r="3.6" fill="var(--warn)" stroke="var(--card-bg)" stroke-width="1.2"><title>${b.bin} (n=${b.count}): 预测 ${(b.t_pred*100).toFixed(1)}% vs 实测 ${(b.t_actual*100).toFixed(1)}%</title></circle>`;
    }
    if (b.count > 0 && typeof b.g_pred === 'number' && typeof b.g_actual === 'number') {
      gPts.push(`${sx(b.g_pred).toFixed(1)},${sy(b.g_actual).toFixed(1)}`);
    }
  }
  const gLine = gPts.length >= 2 ? `<polyline fill="none" stroke="var(--brand)" stroke-width="1.6" stroke-dasharray="3 3" points="${gPts.join(' ')}" opacity="0.8"/>` : '';
  const tLine = tPts.length >= 2 ? `<polyline fill="none" stroke="var(--warn)" stroke-width="2.3" points="${tPts.join(' ')}"/>` : '';
  return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;">${grid}${diag}${gLine}${tLine}${dots}</svg>`;
}

function _buildEquityCurveSvg(curve, initCap) {
  const ptsArr = Array.isArray(curve) && curve.length >= 2 ? curve : [initCap || 1000, initCap || 1000];
  const W = 440, H = 205, pL = 50, pR = 14, pT = 14, pB = 26;
  const cw = W - pL - pR, ch = H - pT - pB;
  const minV = Math.min(...ptsArr, initCap || 1000) * 0.995;
  const maxV = Math.max(...ptsArr, initCap || 1000) * 1.005;
  const span = Math.max(1, maxV - minV);
  const sx = i => pL + (i / Math.max(1, ptsArr.length - 1)) * cw;
  const sy = v => pT + (1 - (v - minV) / span) * ch;
  const up = ptsArr[ptsArr.length - 1] >= (initCap || 1000);
  const strokeCol = up ? 'var(--gain)' : 'var(--loss)';
  let grid = '';
  for (let i = 0; i <= 3; i++) {
    const v = minV + (span * i) / 3;
    const y = sy(v).toFixed(1);
    grid += `<line x1="${pL}" y1="${y}" x2="${W - pR}" y2="${y}" stroke="var(--divider)" stroke-width="1"/>`;
    grid += `<text x="${pL - 6}" y="${(sy(v) + 3).toFixed(1)}" text-anchor="end" font-size="9.5" fill="var(--muted)">$${Math.round(v)}</text>`;
  }
  const baseY = sy(initCap || 1000).toFixed(1);
  const baseLine = `<line x1="${pL}" y1="${baseY}" x2="${W - pR}" y2="${baseY}" stroke="var(--muted)" stroke-width="1" stroke-dasharray="4 4" opacity="0.6"/>`;
  const polyPts = ptsArr.map((v, i) => `${sx(i).toFixed(1)},${sy(v).toFixed(1)}`);
  const areaPts = [`${pL},${(pT + ch).toFixed(1)}`, ...polyPts, `${(pL + cw).toFixed(1)},${(pT + ch).toFixed(1)}`].join(' ');
  return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;">
    ${grid}${baseLine}
    <polygon points="${areaPts}" fill="${strokeCol}" opacity="0.12"/>
    <polyline fill="none" stroke="${strokeCol}" stroke-width="2.2" points="${polyPts.join(' ')}"/>
    <text x="${W - pR}" y="${H - 7}" text-anchor="end" font-size="9.5" fill="var(--muted)">${ptsArr.length - 1} ${loc('笔 Walk-Forward 样本外成交', 'OOS trades')}</text>
  </svg>`;
}

function _renderPredictionCalibrationLab(d) {
  const rep = d.calibration_report || null;
  const bg = d.brier_guard || {};
  const syms = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XRPUSDT'];
  const wins = [200, 400, 600];

  const symBtns = syms.map(s => `<button type="button" class="${_predLabSymbol === s ? 'active' : ''}" onclick="setPredLabSymbol('${s}')">${s.replace('USDT', '')}</button>`).join('');
  const winBtns = wins.map(w => `<button type="button" class="${_predLabWindows === w ? 'active' : ''}" onclick="setPredLabWindows(${w})">${w}${loc('场', 'w')}</button>`).join('');

  const apPillCal = _renderAutopilotPill(d.autopilot_status, 'pred_calibration_lab');
  const onlineTempTag = (bg && typeof bg.online_temp === 'number')
    ? `<span class="pill pill-mute" style="font-size:11px;" title="${escapeHtml(loc('在线贝叶斯自适应温度缩放与市场共识融合权重', 'Online Bayesian temperature scaling & market pooling weight'))}">${loc(`自适应温度 T=${bg.online_temp.toFixed(2)}`, `Temp T=${bg.online_temp.toFixed(2)}`)}</span>`
    : '';
  let html = `<div class="pred-lab-wrap">
    <div class="pred-lab-toolbar">
      <div class="pred-lab-controls">
        <div class="seg">${symBtns}</div>
        <div class="seg">${winBtns}</div>
        <span class="pill ${bg.status === 'DEFENSIVE_THROTTLE' ? 'pill-loss' : (bg.status === 'OUTPERFORMING' ? 'pill-gain' : 'pill-info')}" style="font-size:11px;">${escapeHtml(bg.status_label || loc('在线 Brier 风控待命中', 'Brier Guard Ready'))}</span>
        ${onlineTempTag}
        ${apPillCal}
      </div>
      <button type="button" class="btn btn-primary" id="btnRunPredBacktest" ${_predBacktestRunning ? 'disabled' : ''} onclick="runPredBacktest()">
        ${_predBacktestRunning ? loc('正在拉取真实历史 K 线回测…', 'Running Walk-Forward...') : loc('立即重算回测', 'Refresh Backtest')}
      </button>
    </div>`;

  if (!rep || !rep.ok) {
    html += `<div class="empty" style="padding:26px 16px;">${loc('后台 7×24 全自动调度中心正在准备首轮 5m Walk-Forward 真实 K 线校准报告（通常 15 秒内自动就绪），您也可以点击右上角「立即重算回测」提前刷新。', 'Autopilot is computing the initial 5m Walk-Forward calibration report in the background (ready shortly), or click Refresh Backtest now.')}</div></div>`;
    return html;
  }

  const m = rep.metrics || {};
  const sim = rep.simulation || {};
  const rc = rep.regime_counts || {};
  const beatBsm = Number(m.log_loss_improvement || 0) >= 0;
  html += `<div class="pred-lab-kpi4">
      <div class="pred-lab-stat">
        <div class="pred-lab-stat-lbl">${loc('Student-t Brier (越低越准)', 'Student-t Brier')}</div>
        <div class="pred-lab-stat-val" style="color:var(--gain)">${Number(m.student_t_brier || 0).toFixed(4)}</div>
        <div class="pred-lab-stat-sub">BSM ${Number(m.gaussian_bsm_brier || 0).toFixed(4)} · ${loc('基准', 'Mkt')} ${Number(m.market_baseline_brier || 0).toFixed(4)} · BSS ${Number(m.brier_skill_score || 0) >= 0 ? '+' : ''}${Number(m.brier_skill_score || 0).toFixed(3)}</div>
      </div>
      <div class="pred-lab-stat">
        <div class="pred-lab-stat-lbl">${loc('抗插针 Log-Loss & ECE 误差', 'Log-Loss & ECE')}</div>
        <div class="pred-lab-stat-val">${Number(m.student_t_log_loss || 0).toFixed(4)}</div>
        <div class="pred-lab-stat-sub">${loc('较 BSM', 'vs BSM')} <b class="${beatBsm ? 'gain' : 'loss'}">${Number(m.log_loss_improvement || 0) >= 0 ? '-' : '+'}${Math.abs(Number(m.log_loss_improvement || 0)).toFixed(4)}</b> · ECE ${(Number(m.student_t_ece || 0) * 100).toFixed(2)}%</div>
      </div>
      <div class="pred-lab-stat">
        <div class="pred-lab-stat-lbl">${loc(`样本外净值 (扣 ${rep.slippage_bps || 120}bps 滑点)`, 'OOS Equity (Net Slip)')}</div>
        <div class="pred-lab-stat-val ${Number(sim.total_return_pct || 0) >= 0 ? 'gain' : 'loss'}">${fmtUsd(sim.final_equity_usd || 1000)}</div>
        <div class="pred-lab-stat-sub">${loc('收益', 'Ret')} ${Number(sim.total_return_pct || 0) >= 0 ? '+' : ''}${Number(sim.total_return_pct || 0).toFixed(2)}% · ${sim.trades || 0}${loc('笔', ' tr')} · ${loc('胜率', 'WR')} ${Number(sim.win_rate_pct || 0).toFixed(1)}%</div>
      </div>
      <div class="pred-lab-stat">
        <div class="pred-lab-stat-lbl">${loc('夏普 / 最大回撤 & 波动体制', 'Sharpe / DD & Regimes')}</div>
        <div class="pred-lab-stat-val">${Number(sim.trade_sharpe || 0).toFixed(2)} <span style="font-size:12.5px;color:var(--loss)">/ -${Number(sim.max_drawdown_pct || 0).toFixed(1)}%</span></div>
        <div class="pred-lab-stat-sub">${loc('平稳', 'Calm')} ${rc.CALM || 0} · ${loc('高波', 'Vol')} ${rc.ELEVATED_VOL || 0} · ${loc('肥尾跳跃', 'Jump')} ${rc.JUMP_FAT_TAIL || 0}</div>
      </div>
    </div>

    <div class="pred-lab-charts">
      <div class="pred-svg-card">
        <div class="pred-svg-head">
          <span>${escapeHtml(rep.symbol)} · ${loc('10 档可靠性校准曲线 (预测 vs 实际胜率)', '10-Bin Reliability Diagram')}</span>
          <span class="pred-svg-legend"><span style="color:var(--warn)">● Student-t 2.0</span><span style="color:var(--brand)">┄ 高斯 BSM</span><span>┄ 完美线</span></span>
        </div>
        ${_buildReliabilitySvg(rep.reliability_bins)}
      </div>
      <div class="pred-svg-card">
        <div class="pred-svg-head">
          <span>${escapeHtml(rep.symbol)} ${rep.windows_evaluated}${loc('场 · Walk-Forward 扣滑点净值曲线', 'w · Walk-Forward Equity Curve')}</span>
          <span class="pred-svg-legend"><span>Edge ≥ ${rep.min_edge_pct}% · ${Number(rep.kelly_fraction || 0.25).toFixed(2)}× Kelly</span></span>
        </div>
        ${_buildEquityCurveSvg(sim.equity_curve, rep.initial_capital_usd)}
      </div>
    </div>

    <div class="pred-lab-tables">
      <div class="table-box"><table><thead><tr>
        <th>${loc('剩余时间分桶', 'Time Bucket')}</th>
        <th class="num">${loc('样本', 'N')}</th>
        <th class="num">t-Jump Brier</th>
        <th class="num">BSM Brier</th>
        <th class="num">${loc('准确率', 'Acc')}</th>
      </tr></thead><tbody>
        ${(rep.time_buckets || []).map(tb => `<tr>
          <td><b>${escapeHtml(tb.label)}</b></td>
          <td class="num muted">${tb.samples}</td>
          <td class="num gain" style="font-weight:700">${Number(tb.student_t_brier).toFixed(4)}</td>
          <td class="num muted">${Number(tb.gaussian_brier).toFixed(4)}</td>
          <td class="num">${Number(tb.accuracy_pct).toFixed(1)}%</td>
        </tr>`).join('')}
      </tbody></table></div>

      <div class="table-box"><table><thead><tr>
        <th>${loc('Edge 门槛敏感度', 'Edge Threshold')}</th>
        <th class="num">${loc('笔数', 'Trades')}</th>
        <th class="num">${loc('胜率', 'Win%')}</th>
        <th class="num">${loc('收益率', 'Return')}</th>
        <th class="num">${loc('最大回撤', 'MaxDD')}</th>
      </tr></thead><tbody>
        ${(rep.threshold_grid || []).map(tg => `<tr>
          <td><b>Edge ≥ ${Number(tg.edge_threshold_pct).toFixed(1)}%</b></td>
          <td class="num">${tg.trades}</td>
          <td class="num">${Number(tg.win_rate_pct).toFixed(1)}%</td>
          <td class="num ${Number(tg.total_return_pct) >= 0 ? 'gain' : 'loss'}" style="font-weight:700">${Number(tg.total_return_pct) >= 0 ? '+' : ''}${Number(tg.total_return_pct).toFixed(2)}%</td>
          <td class="num loss">-${Number(tg.max_drawdown_pct).toFixed(1)}%</td>
        </tr>`).join('')}
      </tbody></table></div>
    </div>
  </div>`;
  return html;
}

function _renderPredictionArbRadar(d) {
  const arb = d.arb_scan || null;
  const baskets = (d.ledger && Array.isArray(d.ledger.arb_baskets)) ? d.ledger.arb_baskets : [];
  const ops = (arb && Array.isArray(arb.opportunities)) ? arb.opportunities : [];

  const apPillArb = _renderAutopilotPill(d.autopilot_status, 'pred_arb_radar');
  let html = `<div class="pred-lab-wrap">
    <div class="pred-lab-toolbar">
      <div class="pred-lab-controls">
        <span class="pill pill-info" style="font-size:11.5px;">${loc('完备集 Dutch Book (ΣAsk < 1.00) + 行权价/跨期单调倒挂', 'Complete-Set Dutch Book + Strike/Calendar Monotonicity')}</span>
        ${apPillArb}
        ${arb ? `<span class="sec-sub">${loc('已扫描', 'Scanned')} ${arb.events_scanned || 0} ${loc('事件', 'events')} · CLOB L2 ${arb.clob_books_loaded || 0} · ${loc('全腿可执行', 'CLOB Verified')} <b class="gain">${arb.executable_count || 0}</b></span>` : ''}
      </div>
      <button type="button" class="btn btn-primary" id="btnScanPredArb" ${_predArbScanning ? 'disabled' : ''} onclick="scanPredArbitrage()">
        ${_predArbScanning ? loc('正在全站扫描多候选套利…', 'Scanning Combinatorial Arbs...') : loc('立即刷新套利雷达', 'Refresh Arb Radar')}
      </button>
    </div>`;

  if (ops.length === 0) {
    html += `<div class="empty" style="padding:22px 16px;">${loc('组合套利雷达已接入 7×24 全自动后台巡检（每 90 秒自动抓取全站 NegRisk 与跨期盘并执行全腿 CLOB 深度核验），首次扫描完成后将自动呈现。', 'Combinatorial Arb Radar runs automatically every 90s with full-leg CLOB depth verification.')}</div>`;
  } else {
    html += `<div class="table-box pred-ledger-scroll"><table class="pred-macro-table">
      <colgroup>
        <col style="width:45%;">
        <col style="width:11%;">
        <col style="width:11%;">
        <col style="width:10%;">
        <col style="width:11%;">
        <col style="width:12%;">
      </colgroup>
      <thead><tr>
        <th>${loc('组合套利事件与逐腿明细', 'Combinatorial Arb & Legs')}</th>
        <th class="num">${loc('单位成本 / 兑付', 'Cost / Pay')}</th>
        <th class="num">${loc('扣费净 ROI', 'Net ROI')}</th>
        <th class="num">${loc('容量上限', 'Capacity')}</th>
        <th class="ctr">${loc('套利状态', 'Status')}</th>
        <th class="ctr">${loc('原子执行', 'Execute')}</th>
      </tr></thead><tbody>`;
    for (const o of ops) {
      const allClob = o.all_legs_clob_verified !== undefined ? Boolean(o.all_legs_clob_verified) : (Number(o.clob_leg_count || 0) >= Number(o.leg_count || 1));
      const exec = Boolean(o.executable && allClob);
      const roi = Number(o.guaranteed_roi_pct || 0);
      const stPillCls = exec ? 'pill-gain' : (!allClob && roi > 0 ? 'pill-warn' : 'pill-mute');
      const stPillTxt = exec
        ? loc('全腿 CLOB', 'CLOB Verified')
        : (!allClob && roi > 0 ? loc('Gamma参考', 'Gamma Only') : loc('平价监控', 'Parity Watch'));
      const stPillTip = exec
        ? loc('全部腿已通过真实 CLOB L2 卖盘深度与容量校验，可锁定套利', 'All legs verified on live CLOB L2 depth')
        : (!allClob && roi > 0 ? loc('缺少全部腿真实 CLOB 卖盘深度，仅作 Gamma 中间价参考，禁止盲目建仓', 'Missing full-leg live CLOB ask depth; Gamma snapshot reference only') : '');
      const legTags = (o.legs || []).slice(0, 6).map(lg => `<span class="pred-arb-leg-tag">${escapeHtml(lg.side)} ${escapeHtml(String(lg.label || '').slice(0, 18))} ${(Number(lg.ask_price || 0) * 100).toFixed(1)}¢</span>`).join('');
      const moreLegs = (o.legs || []).length > 6 ? `<span class="pred-arb-leg-tag">+${o.legs.length - 6} ${loc('腿', 'legs')}</span>` : '';
      html += `<tr>
        <td class="pred-q-cell">
          <div class="pred-q-zh">
            <span class="pill ${exec ? 'pill-gain' : 'pill-info'}" style="font-size:10px;padding:1px 6px;margin-right:6px;">${escapeHtml(localizeBackendText(o.arb_type_cn || o.arb_type))}</span>
            ${o.is_neg_risk ? '<span class="pill pill-turbo" style="font-size:10px;padding:1px 5px;margin-right:6px;">NegRisk</span>' : ''}
            ${escapeHtml(o.title || o.arb_id)}
          </div>
          <div class="pred-q-en">${escapeHtml(localizeBackendText(o.risk_note || ''))} · ${o.leg_count || 0} ${loc('腿', 'legs')} (CLOB ${o.clob_leg_count || 0}/${o.leg_count || 0})</div>
          <div class="pred-arb-legs">${legTags}${moreLegs}</div>
        </td>
        <td class="num"><b>$${Number(o.cost_per_unit || 0).toFixed(4)}</b><div class="pred-q-en">${loc('保底', 'Min')} $${Number(o.guaranteed_payout_per_unit || 1).toFixed(2)}</div></td>
        <td class="num ${exec && roi > 0 ? 'gain' : 'muted'}" style="font-weight:800">${roi >= 0 ? '+' : ''}${roi.toFixed(2)}%</td>
        <td class="num muted">${fmtCompactUsd(o.capacity_usd)}</td>
        <td class="ctr"><span class="pill ${stPillCls}" title="${escapeHtml(stPillTip)}">${stPillTxt}</span></td>
        <td class="ctr">${exec
          ? `<button type="button" class="btn btn-primary" style="padding:4px 9px;font-size:11.5px;" onclick="executePredArbBasket('${escapeHtml(o.arb_id)}')">${loc('成套建仓 $50', 'Arb $50')}</button>`
          : `<span class="muted" style="font-size:11px;">${!allClob && roi > 0 ? loc('等待实盘深度', 'Need CLOB') : loc('无错价', 'No Gap')}</span>`}</td>
      </tr>`;
    }
    html += '</tbody></table></div>';
  }

  if (baskets.length > 0) {
    html += `<div class="table-box"><table><thead><tr>
      <th>${loc('已持仓模拟套利篮子', 'Open Paper Arb Baskets')}</th>
      <th class="num">${loc('组合总成本', 'Cost')}</th>
      <th class="num">${loc('最低保底兑付', 'Min Payout')}</th>
      <th class="num">${loc('锁定利润 / ROI', 'Locked Profit')}</th>
      <th class="num">${loc('建仓时间', 'Opened')}</th>
    </tr></thead><tbody>${baskets.map(b => `<tr>
      <td><b>${escapeHtml(b.title)}</b> <span class="muted">(${(b.legs || []).length} 腿)</span></td>
      <td class="num">${fmtUsd(b.cost_usd)}</td>
      <td class="num">${fmtUsd(b.min_payout_usd)}</td>
      <td class="num gain" style="font-weight:700">${fmtSignedUsd(b.locked_profit_usd)} (+${Number(b.guaranteed_roi_pct || 0).toFixed(2)}%)</td>
      <td class="num muted">${fmtBjTime(b.opened_utc)}</td>
    </tr>`).join('')}</tbody></table></div>`;
  }
  html += '</div>';
  return html;
}

function _renderRouteAPanel(d) {
  const ra = _routeAState.data || {};
  const cfg = (d && d.config) || {};
  const lg = (d && d.ledger) || {};
  const alphaMode = String(ra.alpha_mode || cfg.prediction_alpha_mode || 'route_a_multi_alpha');
  const isRouteA = alphaMode === 'route_a_multi_alpha';
  const rfPct = Number(ra.prediction_risk_free_rate_pct ?? cfg.prediction_risk_free_rate_pct ?? 4.5);
  const der = ra.deribit_surface || {};
  const derRows = Array.isArray(der.rows) ? der.rows : [];
  const derSurfs = der.surfaces || {};
  const tc = ra.tail_carry || (d && d.tail_carry_scan) || {};
  const tcRows = Array.isArray(tc.rows) ? tc.rows : [];
  const slp = ra.slow_lp || (d && d.slow_lp_state) || {};
  const slpQuotes = Array.isArray(slp.active_quotes) ? slp.active_quotes : [];
  const slpMk = slp.markout_summary || {};
  const arb = ra.combinatorial_arb || {};
  const pPos = ra.pillar_positions || {};
  const running = _routeAState.runningJob || '';

  const btcSurf = derSurfs.BTC || {};
  const ethSurf = derSurfs.ETH || {};
  const derPos = pPos.DERIBIT_SURFACE || { open: 0, stake_usd: 0 };
  const tcPos = pPos.TAIL_CARRY || { open: 0, stake_usd: 0 };
  const arbPos = pPos.ARB_COMPLETE_SET || { open: 0, stake_usd: 0 };
  const lpPure = Number(slp.pure_spread_pnl_usd || 0);
  const lpRew = Number(slp.lp_rewards_accrued_usd || 0);
  const lpTot = Number(slp.total_pnl_usd || (lpPure + lpRew));
  const shOpen = Array.isArray(lg.shadow_5m_open) ? lg.shadow_5m_open.length : 0;
  const shSettled = Array.isArray(lg.shadow_5m_settled) ? lg.shadow_5m_settled.length : 0;

  let html = `<div class="pred-lab-wrap">
    <div class="pred-lab-toolbar">
      <div class="pred-lab-controls" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <div class="seg" role="group" aria-label="Alpha Mode">
          <button type="button" class="${isRouteA ? 'active' : ''}" onclick="switchPredictionAlphaMode('route_a_multi_alpha')">${loc('Route A 五大支柱（推荐）', 'Route A 5-Pillar (Rec)')}</button>
          <button type="button" class="${!isRouteA ? 'active' : ''}" onclick="switchPredictionAlphaMode('legacy_5m_twap')">${loc('5m 亚式 TWAP 观测', '5m Asian TWAP')}</button>
        </div>
        <span class="pill ${isRouteA ? 'pill-gain' : 'pill-mute'}"><span class="apple-dot ${isRouteA ? 'ok' : 'warn'}" style="display:inline-block;margin-right:5px;"></span>${isRouteA ? loc(`三道风控闸门 · RF >= ${rfPct.toFixed(1)}% · 5m 零资金影子对照`, `3 Risk Gates · RF >= ${rfPct.toFixed(1)}% · 5m Shadow Control`) : loc('5m 亚式 60s TWAP 模式', '5m Asian 60s TWAP Mode')}</span>
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;">
        <button type="button" class="btn btn-ghost" ${running ? 'disabled' : ''} onclick="triggerRouteAJob('pred_deribit_surface')">${running === 'pred_deribit_surface' ? loc('刷新中…', 'Refreshing...') : loc('刷新 Deribit', 'Refresh Deribit')}</button>
        <button type="button" class="btn btn-ghost" ${running ? 'disabled' : ''} onclick="triggerRouteAJob('pred_tail_carry')">${running === 'pred_tail_carry' ? loc('扫描中…', 'Scanning...') : loc('刷新尾盘债息', 'Refresh Tail Carry')}</button>
        <button type="button" class="btn btn-ghost" ${running ? 'disabled' : ''} onclick="triggerRouteAJob('pred_slow_lp_maker')">${running === 'pred_slow_lp_maker' ? loc('撮合中…', 'Stepping...') : loc('刷新慢盘 LP', 'Refresh Slow LP')}</button>
        <button type="button" class="btn btn-ghost" onclick="setPredLedgerTab('autopilot')">${loc('调度中心', 'Autopilot')}</button>
      </div>
    </div>

    <div class="apple-gate-list" style="margin:10px 0;">
      <div class="apple-gate-row">
        <span class="apple-dot ok"></span>
        <div class="apple-gate-main">
          <span class="apple-gate-title">${loc('支柱 A · 组合逻辑套利（完备集 + 单调性 · 逐腿条款审计 + All-or-None 原子深度）', 'Pillar A · Combinatorial Arb (Complete-Set + Monotonicity · Atomic Depth & Rule Audit)')}</span>
          <span class="apple-gate-tag">${loc('已扫事件', 'Scanned')} ${arb.events_scanned || 0} · CLOB ${arb.clob_books_loaded || 0} · ${loc('已剔除出方向性 Brier', 'Excluded from Dir Brier')}</span>
        </div>
        <span class="apple-gate-val">${loc('真套利', 'True Arbs')} ${arb.executable_count || 0} · ${loc('在仓', 'open')} ${arbPos.open} ($${Number(arbPos.stake_usd || 0).toFixed(0)})</span>
      </div>
      <div class="apple-gate-row">
        <span class="apple-dot ${derRows.length > 0 ? 'ok' : 'warn'}"></span>
        <div class="apple-gate-main">
          <span class="apple-gate-title">${loc('支柱 B · Deribit 期权曲面 + 影子对冲（Breeden-Litzenberger · 超级复制与基差预警）', 'Pillar B · Deribit Surface + Shadow Hedge (Super-Replication & Basis Risk)')}</span>
          <span class="apple-gate-tag">BTC IV ${btcSurf.atm_iv_pct ?? '--'}% (VRP ${btcSurf.vrp_ratio ?? '--'}) · ETH IV ${ethSurf.atm_iv_pct ?? '--'}% (VRP ${ethSurf.vrp_ratio ?? '--'})</span>
        </div>
        <span class="apple-gate-val">${der.matched_count || derRows.length} ${loc('场匹配', 'matched')} · ${der.actionable_count || 0} ${loc('可执行', 'actionable')} · ${loc('在仓', 'open')} ${derPos.open} ($${Number(derPos.stake_usd || 0).toFixed(0)})</span>
      </div>
      <div class="apple-gate-row">
        <span class="apple-dot ${tcRows.length > 0 ? 'ok' : 'warn'}"></span>
        <div class="apple-gate-main">
          <span class="apple-gate-title">${loc(`支柱 C · 尾盘客观源债息搬砖（仅 LOW 客观预言机 · 扣争议净年化 > RF ${rfPct.toFixed(1)}% + 2.5% · 单事件 <=2%）`, `Pillar C · Tail Bond Carry (LOW Oracle Only · Net APY > RF ${rfPct.toFixed(1)}% + 2.5% · <=2% Cap)`)}</span>
          <span class="apple-gate-tag">${loc('扫描', 'Scanned')} ${tc.scanned_count || 0} · ${loc('条款拦截', 'Rule Blocked')} ${tc.rejected_rule_risk || 0} · ${loc('年化不足拦截', 'RF Blocked')} ${tc.rejected_rf_hurdle || 0}</span>
        </div>
        <span class="apple-gate-val">${tc.executable_count || 0} ${loc('可执行', 'exec')} · ${loc('在仓', 'open')} ${tcPos.open} ($${Number(tcPos.stake_usd || 0).toFixed(0)})</span>
      </div>
      <div class="apple-gate-row">
        <span class="apple-dot ${slpQuotes.length > 0 ? 'ok' : 'warn'}"></span>
        <div class="apple-gate-main">
          <span class="apple-gate-title">${loc('支柱 D · 慢盘官方 LP 双边做市 + 5m 毒流 Markout 自动拉黑（0% Maker 费 · lag>=1）', 'Pillar D · Slow LP Maker + 5m Toxic Markout Auto-Blacklist (0% Fee)')}</span>
          <span class="apple-gate-tag">${loc('点差', 'Spread')} $${lpPure.toFixed(2)} · LP $${lpRew.toFixed(4)} · 5m Markout ${slpMk.avg_5m_cents != null ? `${Number(slpMk.avg_5m_cents) >= 0 ? '+' : ''}${Number(slpMk.avg_5m_cents).toFixed(2)}¢` : '--'} · ${loc('拉黑', 'BL')} ${slpMk.blacklisted_count || 0}</span>
        </div>
        <span class="apple-gate-val ${lpTot >= 0 ? 'gain' : 'loss'}">${slpQuotes.length} ${loc('盘挂单', 'active')} · $${lpTot >= 0 ? '+' : ''}${lpTot.toFixed(2)}</span>
      </div>
      <div class="apple-gate-row">
        <span class="apple-dot ok"></span>
        <div class="apple-gate-main">
          <span class="apple-gate-title">${loc('支柱 E · 5m/15m 加密短线零资金影子对照组（仅记录模型 vs 市场 Brier，不耗模拟资金）', 'Pillar E · 5m/15m Zero-Cash Shadow Control (Brier Benchmark Only)')}</span>
          <span class="apple-gate-tag">${loc('LLM 权限已收敛为条款风控审计，不再覆写方向概率', 'LLM restricted to clause auditing; zero directional override')}</span>
        </div>
        <span class="apple-gate-val">${loc('影子待结', 'Open')} ${shOpen} · ${loc('已结', 'Settled')} ${shSettled}</span>
      </div>
    </div>`;

  // 支柱 B 表格：Deribit 期权曲面 + 影子对冲与条款风险
  html += `<div style="margin-top:12px;">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
      <strong style="font-size:13px;">${loc('支柱 B · Deribit 期权曲面与影子对冲矩阵（超级复制边际 / 基差风险 / 条款审计）', 'Pillar B · Deribit Surface & Shadow Hedge Matrix')}</strong>
      <span class="sec-sub">${der.generated_utc ? escapeHtml(der.generated_utc) : loc('后台每 90s 自动刷新', 'Auto-refreshes every 90s')}</span>
    </div>`;
  if (derRows.length === 0) {
    html += `<div class="empty" style="padding:18px;">${loc('后台调度引擎正在拉取 Deribit BTC/ETH 实时期权链与 Polymarket 加密门槛盘…', 'Fetching live Deribit BTC/ETH option surface and Polymarket strike markets...')}</div>`;
  } else {
    html += `<div class="table-box pred-ledger-scroll"><table class="pred-macro-table"><thead><tr>
      <th>${loc('标的 / 结构 / 合约', 'Asset / Payoff / Market')}</th>
      <th class="num">${loc('期限', 'Expiry')}</th>
      <th class="num">${loc('Deribit vs 盘口', 'Deribit vs CLOB')}</th>
      <th class="num">${loc('净 Edge / 净年化', 'Edge / Net APY')}</th>
      <th>${loc('影子对冲 / 基差风险', 'Shadow Hedge / Basis')}</th>
      <th>${loc('条款 / 信号', 'Rule / Signal')}</th>
    </tr></thead><tbody>`;
    for (const r of derRows.slice(0, 24)) {
      const act = String(r.action || 'PASS');
      const edgeNum = Number(r.net_edge_pct || 0);
      const pillCls = act === 'BET_YES' ? 'pill-gain' : (act === 'BET_NO' ? 'pill-loss' : 'pill-mute');
      const sh = r.shadow_hedge || {};
      const sr = sh.super_replication || {};
      const srEdge = sr.net_edge_pct != null ? `${Number(sr.net_edge_pct) >= 0 ? '+' : ''}${Number(sr.net_edge_pct).toFixed(1)}%` : '--';
      const basisTag = String(r.settlement_basis_risk || sh.settlement_basis_risk || 'TWAP_VS_SPOT').replace(/_/g, ' ');
      const ruleTier = String(r.rule_risk_tier || 'LOW');
      const ruleCls = ruleTier === 'LOW' ? 'pill-gain' : (ruleTier === 'MEDIUM' ? 'pill-info' : 'pill-loss');
      html += `<tr>
        <td title="${escapeHtml(r.question || '')}"><b>${escapeHtml(r.asset || '')}</b> <span class="pill pill-mute" style="font-size:10px;">${escapeHtml(r.payoff_type || '')}</span> $${Number(r.strike_usd || 0).toLocaleString()} <div class="sec-sub">${escapeHtml(String(r.question || '').slice(0, 52))}</div></td>
        <td class="num">${Number(r.expiry_days || 0).toFixed(1)}d</td>
        <td class="num">${(Number(r.deribit_prob_yes || 0.5) * 100).toFixed(1)}% / ${(Number(r.market_prob_yes || 0.5) * 100).toFixed(1)}¢</td>
        <td class="num"><span class="${edgeNum >= 4 ? 'gain' : (edgeNum < 0 ? 'loss' : '')}">${edgeNum >= 0 ? '+' : ''}${edgeNum.toFixed(2)}%</span> <div class="sec-sub">${r.net_apy_pct != null ? `${Number(r.net_apy_pct).toFixed(0)}% APY` : '--'}</div></td>
        <td><span class="mono" style="font-size:11.5px;">${loc('超复', 'Super')} ${srEdge}</span> <div class="sec-sub">${escapeHtml(basisTag)}</div></td>
        <td><span class="pill ${ruleCls}" style="font-size:10px;margin-right:4px;">${escapeHtml(ruleTier)}</span><span class="pill ${pillCls}" style="font-size:10.5px;">${escapeHtml(act)}</span></td>
      </tr>`;
    }
    html += `</tbody></table></div>`;
  }
  html += `</div>`;

  // 支柱 C 表格：尾盘客观源债息搬砖矩阵
  html += `<div style="margin-top:14px;">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
      <strong style="font-size:13px;">${loc('支柱 C · 尾盘客观预言机债息扫描矩阵（仅放行 LOW 级条款 · 跑赢无风险年化）', 'Pillar C · Tail Bond Carry Matrix (LOW Objective Oracles Only)')}</strong>
      <span class="sec-sub">${tc.generated_utc ? escapeHtml(tc.generated_utc) : loc('后台每 120s 自动巡检', 'Auto-scans every 120s')}</span>
    </div>`;
  if (tcRows.length === 0) {
    html += `<div class="empty" style="padding:16px;">${loc('当前暂无同时满足 LOW 客观预言机、CLOB 深度与超额年化门槛的尾盘债息机会（可点右上角「刷新尾盘债息」立即巡检）。', 'No tail carry opportunities currently clear LOW oracle, CLOB depth, and RF+margin hurdles.')}</div>`;
  } else {
    html += `<div class="table-box pred-ledger-scroll"><table class="pred-macro-table"><thead><tr>
      <th>${loc('事件与客观结算源', 'Event & Objective Oracle')}</th>
      <th>${loc('方向', 'Side')}</th>
      <th class="num">${loc('买价 / 剩余', 'Ask / Days')}</th>
      <th class="num">${loc('扣争议净年化', 'Net APY')}</th>
      <th class="num">${loc('超额年化 (vs RF)', 'Excess APY')}</th>
      <th class="num">${loc('建议额 (<=2%)', 'Cap Stake')}</th>
    </tr></thead><tbody>`;
    for (const r of tcRows.slice(0, 16)) {
      html += `<tr>
        <td title="${escapeHtml(r.question || '')}">${escapeHtml(String(r.question || '').slice(0, 56))} <div class="sec-sub">${escapeHtml(r.resolution_source || 'OBJECTIVE')} · <span class="pill pill-gain" style="font-size:9.5px;">${escapeHtml(r.rule_risk_tier || 'LOW')}</span></div></td>
        <td><span class="pill ${r.side === 'YES' ? 'pill-gain' : 'pill-info'}" style="font-size:10.5px;">${escapeHtml(r.side || 'YES')}</span></td>
        <td class="num">${(Number(r.entry_price_prob || 0) * 100).toFixed(1)}¢ · ${Number(r.expiry_days || 0).toFixed(1)}d</td>
        <td class="num gain"><b>${Number(r.net_apy_pct || 0).toFixed(1)}%</b></td>
        <td class="num gain">+${Number(r.excess_apy_pct || 0).toFixed(1)}%</td>
        <td class="num">$${Number(r.suggested_stake_usd || 0).toFixed(0)}</td>
      </tr>`;
    }
    html += `</tbody></table></div>`;
  }
  html += `</div>`;

  // 支柱 D 表格：慢速事件盘官方 LP 双边做市 + 5m 毒流 Markout 状态
  html += `<div style="margin-top:14px;">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
      <strong style="font-size:13px;">${loc('支柱 D · 慢速事件盘官方 LP 双边挂单与 5m 毒流监控（0% Maker 费率）', 'Pillar D · Slow-Event Official LP Quotes & 5m Toxic Markout Guard')}</strong>
      <span class="sec-sub">${slp.updated_utc ? `${loc('周期', 'Cycle')} #${slp.cycles || 0} · ${escapeHtml(slp.updated_utc)}` : loc('后台每 60s 自动撮合', 'Auto-steps every 60s')}</span>
    </div>`;
  if (slpQuotes.length === 0) {
    html += `<div class="empty" style="padding:18px;">${loc('后台调度引擎正在严选高流动性低波动官方 LP 奖励慢盘并挂出双边 Post-Only 限价单…', 'Selecting low-toxicity official LP reward markets and posting two-sided Post-Only quotes...')}</div>`;
  } else {
    html += `<div class="table-box pred-ledger-scroll"><table class="pred-macro-table"><thead><tr>
      <th>${loc('慢速事件盘', 'Slow Event Market')}</th>
      <th class="num">${loc('流动性 / 日奖池', 'Liq / Daily Pool')}</th>
      <th class="num">${loc('盘口买一 / 卖一', 'Mkt Bid / Ask')}</th>
      <th class="num">${loc('LP 买单 / 卖单', 'LP Bid / Ask')}</th>
      <th class="num">${loc('得分 / 库存', 'Score / Inv')}</th>
      <th>${loc('毒流风控状态', 'Toxicity Guard')}</th>
    </tr></thead><tbody>`;
    for (const q of slpQuotes) {
      const bStr = q.bid_price != null ? `${(q.bid_price * 100).toFixed(1)}¢` : '--';
      const aStr = q.ask_price != null ? `${(q.ask_price * 100).toFixed(1)}¢` : '--';
      const rsn = String(q.reason || 'QUOTING');
      const rsnCls = rsn.includes('BLACKLIST') ? 'pill-loss' : (rsn.includes('COOLDOWN') ? 'pill-warn' : 'pill-gain');
      const rsnTxt = rsn === 'TOXIC_MARKOUT_BLACKLIST' ? loc('毒流拉黑停牌', 'Toxic Blacklisted')
        : (rsn === 'TOXIC_JUMP_COOLDOWN' ? loc('跳价冷静期', 'Jump Cooldown') : loc('正常双边挂单', 'Active Quote'));
      html += `<tr>
        <td title="${escapeHtml(q.question || '')}">${escapeHtml(String(q.question || '').slice(0, 56))} <span class="sec-sub">(${Number(q.expiry_days || 0).toFixed(0)}d)</span></td>
        <td class="num">$${Math.round(Number(q.liquidity_usd || 0) / 1000)}k / $${Number(q.rewards_daily_usd || 0).toFixed(0)}</td>
        <td class="num">${(Number(q.market_bid || 0) * 100).toFixed(1)}¢ / ${(Number(q.market_ask || 0) * 100).toFixed(1)}¢</td>
        <td class="num"><span class="gain">${bStr}</span> / <span class="loss">${aStr}</span></td>
        <td class="num">${(Number(q.lp_score_norm || 0) * 100).toFixed(0)}% · ${Number(q.inventory_shares || 0).toFixed(1)}</td>
        <td><span class="pill ${rsnCls}" style="font-size:10.5px;">${escapeHtml(rsnTxt)}</span></td>
      </tr>`;
    }
    html += `</tbody></table></div>`;
  }
  html += `</div></div>`;
  return html;
}

function _renderPrismMakePanel() {
  const st = _prismMakeState.status || {};
  const ws = st.ws || {};
  const quotes = Array.isArray(st.quotes) ? st.quotes : [];
  const arbs = Array.isArray(st.cross_duration_arbs) ? st.cross_duration_arbs : [];
  const bt = _prismMakeState.backtest;

  const bnOk = Boolean(ws.binance_connected);
  const clobOk = Boolean(ws.clob_connected);
  let html = `<div class="pred-lab-wrap">
    <div class="pred-lab-toolbar">
      <div class="pred-lab-controls" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <span class="pill pill-gain"><span class="apple-dot ok" style="display:inline-block;margin-right:5px;"></span>${loc('7×24 全自动调度中 · 报价 15s / 回测 5m', '7x24 Auto-Scheduled · 15s / 5m')}</span>
        <span class="pill ${bnOk ? 'pill-gain' : 'pill-mute'}"><span class="apple-dot ${bnOk ? 'ok' : 'warn'}" style="display:inline-block;margin-right:5px;"></span>Binance WS ${bnOk ? `${ws.binance_avg_latency_ms ?? '-'}ms` : loc('自动重连中', 'Connecting')}</span>
        <span class="pill ${clobOk ? 'pill-gain' : 'pill-mute'}"><span class="apple-dot ${clobOk ? 'ok' : 'warn'}" style="display:inline-block;margin-right:5px;"></span>CLOB WS ${clobOk ? `${ws.clob_msg_count || 0} msgs` : loc('自动订阅中', 'Subscribing')}</span>
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;">
        <button type="button" class="btn btn-ghost" onclick="setPredLedgerTab('autopilot')">${loc('调度中心', 'Autopilot Center')}</button>
        <button type="button" class="btn btn-ghost" ${_prismMakeState.btRunning ? 'disabled' : ''} onclick="runPrismMakeBacktestUI()">${_prismMakeState.btRunning ? loc('重算中…', 'Running...') : loc('立即重跑 L2 审计', 'Re-run L2 Audit')}</button>
      </div>
    </div>`;

  if (bt) {
    const settleTag = bt.settlement_source ? ` · ${escapeHtml(bt.settlement_source)}` : '';
    const verdictRow = bt.honest_verdict
      ? `<div class="apple-gate-row"><span class="apple-dot ${bt.pure_spread_pnl_usd >= 0 ? 'ok' : 'warn'}"></span><div class="apple-gate-main"><span class="apple-gate-title">${loc('诚实结算诊断', 'Honest Settlement Verdict')}</span><span class="apple-gate-tag">${escapeHtml(bt.honest_verdict)}</span></div><span class="apple-gate-val">${loc('胜率', 'WR')} ${Number(bt.market_win_rate_pct || 0).toFixed(1)}%</span></div>`
      : '';
    html += `<div class="apple-gate-list" style="margin:10px 0;">
      <div class="apple-gate-row"><span class="apple-dot ok"></span><div class="apple-gate-main"><span class="apple-gate-title">${loc('严格零未来函数 L2 因果回测结论（滞后 ≥1 帧真实穿透下界）', 'Zero-Lookahead Causal L2 Maker Audit (Lag >= 1 Frame)')}${settleTag}</span></div><span class="apple-gate-val">${bt.markets_tested} ${loc('市场', 'mkts')} · ${bt.total_raw_frames} ${loc('帧', 'frames')} · ${bt.total_fills} ${loc('成交', 'fills')}</span></div>
      <div class="apple-gate-row"><span class="apple-dot ${bt.total_pnl_with_rebate_usd >= 0 ? 'ok' : 'warn'}"></span><div class="apple-gate-main"><span class="apple-gate-title">${loc('纯点差净盈亏 / 含 20bps Maker 返佣 / 前后半段 IS-OOS 切分', 'Pure Spread PnL / With 20bps Rebate / Chronological IS-OOS')}</span></div><span class="apple-gate-val">$${Number(bt.pure_spread_pnl_usd || 0).toFixed(2)} / $${Number(bt.total_pnl_with_rebate_usd || 0).toFixed(2)} · IS $${Number(bt.is_half_pnl_usd || 0).toFixed(2)} vs OOS $${Number(bt.oos_half_pnl_usd || 0).toFixed(2)}</span></div>
      ${verdictRow}
    </div>`;
  }

  if (arbs.length > 0) {
    html += `<div class="apple-gate-list" style="margin-bottom:10px;">` + arbs.slice(0, 4).map(a =>
      `<div class="apple-gate-row"><span class="apple-dot ok"></span><div class="apple-gate-main"><span class="apple-gate-title">${escapeHtml(a.symbol)} · ${escapeHtml(a.arb_kind)}</span><span class="apple-gate-tag">${escapeHtml(a.leg_summary)}</span></div><span class="apple-gate-val gain">+${Number(a.net_roi_pct || 0).toFixed(2)}% ROI</span></div>`
    ).join('') + `</div>`;
  }

  if (quotes.length === 0) {
    html += `<div class="empty" style="padding:24px;">${loc('后台调度引擎每 15 秒自动同步 5m/15m 盘口并计算 Logit-Space Avellaneda-Stoikov 实时双边挂单矩阵，正在等待首个周期数据…', 'Autopilot syncs 5m/15m order books every 15s to compute live Logit A-S two-sided quotes...')}</div>`;
  } else {
    html += `<div class="table-box pred-ledger-scroll"><table class="pred-macro-table"><thead><tr>
      <th>${loc('合约', 'Contract')}</th>
      <th class="num">${loc('盘口买一 / 卖一', 'Mkt Bid / Ask')}</th>
      <th class="num">${loc('公允 Fair', 'Fair')}</th>
      <th class="num">${loc('Maker 买单 / 卖单', 'Maker Bid / Ask')}</th>
      <th class="num">${loc('半价差 (Logit)', 'Half Spread')}</th>
      <th>${loc('毒流护栏状态', 'Toxic Guard')}</th>
    </tr></thead><tbody>`;
    for (const q of quotes) {
      const bStr = q.bid_price != null ? `${(q.bid_price * 100).toFixed(1)}¢` : '--';
      const aStr = q.ask_price != null ? `${(q.ask_price * 100).toFixed(1)}¢` : '--';
      html += `<tr>
        <td><b>${escapeHtml(q.symbol)}</b> · ${q.interval_min}m <span class="sec-sub">(${q.seconds_to_expiry}s)</span></td>
        <td class="num">${(q.market_bid * 100).toFixed(1)}¢ / ${(q.market_ask * 100).toFixed(1)}¢</td>
        <td class="num">${(q.fair_prob * 100).toFixed(1)}%</td>
        <td class="num"><span class="gain">${bStr}</span> / <span class="loss">${aStr}</span></td>
        <td class="num">${Number(q.half_spread_logit || 0).toFixed(2)}</td>
        <td><span class="pill pill-mute" style="font-size:11px;">${escapeHtml(q.toxic_guard_reason || '')}</span></td>
      </tr>`;
    }
    html += '</tbody></table></div>';
  }
  html += '</div>';
  return html;
}

function _mcJobIconSvg(jobId) {
  const id = String(jobId || '');
  const base = 'viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"';
  if (id.includes('radar') || id.includes('arb')) {
    return `<svg ${base}><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4"/><path d="M12 12l6.5-4.5"/></svg>`;
  }
  if (id.includes('stress') || id.includes('lev_audit')) {
    return `<svg ${base}><path d="M12 3l8 4v6c0 5-3.5 7.5-8 9-4.5-1.5-8-4-8-9V7l8-4z"/><path d="M9.5 12.5l2 2 4-4.5"/></svg>`;
  }
  if (id.includes('gex') || id.includes('calibration')) {
    return `<svg ${base}><path d="M3 18c3 0 4-11 9-11s6 11 9 11"/><line x1="3" y1="20" x2="21" y2="20"/></svg>`;
  }
  if (id.includes('debate') || id.includes('mind')) {
    return `<svg ${base}><path d="M12 2a7 7 0 0 1 7 7c0 2.5-1.3 4.5-3 5.7V17H8v-2.3C6.3 13.5 5 11.5 5 9a7 7 0 0 1 7-7z"/><line x1="9" y1="21" x2="15" y2="21"/></svg>`;
  }
  if (id.includes('rmt') || id.includes('universe')) {
    return `<svg ${base}><circle cx="6" cy="6" r="2.2"/><circle cx="18" cy="6" r="2.2"/><circle cx="6" cy="18" r="2.2"/><circle cx="18" cy="18" r="2.2"/><path d="M8.2 6h7.6M6 8.2v7.6M18 8.2v7.6M8.2 18h7.6"/></svg>`;
  }
  if (id.includes('overfit') || id.includes('clob')) {
    return `<svg ${base}><rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8 12l2.5 2.5L16 9"/></svg>`;
  }
  if (id.includes('prismflow') || id.includes('hypotheses') || id.includes('forge')) {
    return `<svg ${base}><path d="M12 3v4M12 17v4M4.9 6.5l3.1 2M16 15.5l3.1 2M19.1 6.5l-3.1 2M8 15.5l-3.1 2"/><circle cx="12" cy="12" r="3.2"/></svg>`;
  }
  if (id.includes('ws') || id.includes('make')) {
    return `<svg ${base}><polyline points="2 12 6 12 9 4 15 20 18 12 22 12"/></svg>`;
  }
  return `<svg ${base}><rect x="3" y="4" width="18" height="14" rx="2"/><path d="M7 13l3-3 3 2 4-5"/></svg>`;
}

function _renderAutopilotTopologySvg(dom, jobs, pausedDom) {
  const byId = {};
  for (const j of jobs) byId[j.id] = j;
  const nodeColor = (ids) => {
    const arr = (Array.isArray(ids) ? ids : [ids]).map(k => byId[k]).filter(Boolean);
    if (!arr.length) return 'var(--muted)';
    if (arr.some(x => x.last_error)) return 'var(--loss)';
    if (pausedDom || arr.every(x => x.enabled === false)) return 'var(--warn)';
    if (arr.some(x => x.running)) return 'var(--mc-accent-2)';
    return 'var(--gain)';
  };
  const beamCls = (ids) => {
    const arr = (Array.isArray(ids) ? ids : [ids]).map(k => byId[k]).filter(Boolean);
    if (arr.some(x => x.last_error)) return 'mc-flow-beam err';
    if (pausedDom || !arr.length || arr.every(x => x.enabled === false)) return 'mc-flow-beam paused';
    return 'mc-flow-beam';
  };
  const hubRingCls = pausedDom ? 'mc-hub-ring paused' : 'mc-hub-ring';
  const activeCount = jobs.filter(j => j.enabled !== false).length;

  const drawNode = (x, y, w, h, title, sub, ids, align = 'left') => {
    const col = nodeColor(ids);
    const idKey = (Array.isArray(ids) ? ids : [ids]).join(',');
    const dotX = align === 'left' ? x + 12 : x + w - 12;
    const textX = align === 'left' ? x + 23 : x + 11;
    return `<g>
      <rect x="${x}" y="${y}" width="${w}" height="${h}" rx="10" fill="var(--card-bg)" stroke="var(--border-strong)" stroke-width="1"/>
      <circle cx="${dotX}" cy="${y + h / 2}" r="3.4" fill="${col}" data-topo-dot="${escapeHtml(idKey)}"/>
      <text x="${textX}" y="${y + 15}" fill="var(--ink)" font-size="10.5" font-weight="700">${escapeHtml(title)}</text>
      <text x="${textX}" y="${y + 27}" fill="var(--muted)" font-size="9.2">${escapeHtml(sub)}</text>
    </g>`;
  };

  if (dom === 'tradfi') {
    const leftNodes = [
      { y: 16, id: 'tradfi_risk_radar', t: loc('嘉信持仓雷达', 'Schwab Radar'), s: loc('持仓 · 期权曲面', 'Holdings · IV') },
      { y: 76, id: 'tradfi_dynamic_universe', t: loc('20股动态宇宙', '20-Stock Univ'), s: loc('零未来横截面', 'Zero-Lookahead') },
      { y: 136, id: 'tradfi_h19_watchlist', t: loc('H19 观察清单', 'H19 Watchlist'), s: loc('基本面 + 动量', 'Fund + Mom') },
    ];
    const rightGroups = [
      { y: 36, ids: ['research_os_central_cycle'], t: loc('LLM大模型中央调度', 'Research OS LLM'), s: loc('7 阶段巡航', '7-Step Pipeline') },
      { y: 114, ids: ['research_os_shadow_paper', 'research_os_warehouse_maintain'], t: loc('影盘与富数据仓', 'Shadow & DuckDB'), s: loc('前向跟踪 · 维护', 'Forward · Maint') },
    ];
    let paths = '';
    for (const ln of leftNodes) {
      const cy = ln.y + 17;
      const d = `M 156 ${cy} C 202 ${cy}, 204 93, 236 93`;
      paths += `<path d="${d}" class="mc-flow-line"/><path d="${d}" class="${beamCls(ln.id)}" data-topo-beam="${escapeHtml(ln.id)}"/>`;
    }
    for (const rg of rightGroups) {
      const cy = rg.y + 17;
      const d = `M 324 93 C 358 93, 360 ${cy}, 400 ${cy}`;
      paths += `<path d="${d}" class="mc-flow-line"/><path d="${d}" class="${beamCls(rg.ids)}" data-topo-beam="${escapeHtml(rg.ids.join(','))}"/>`;
    }
    const topoSig = `tradfi|${_curLang}`;
    return `<svg class="mc-topo-svg" data-topo-sig="${escapeHtml(topoSig)}" viewBox="0 0 560 186" preserveAspectRatio="xMidYMid meet">
      ${paths}
      ${leftNodes.map(n => drawNode(10, n.y, 146, 34, n.t, n.s, n.id, 'left')).join('')}
      ${rightGroups.map(n => drawNode(400, n.y, 150, 34, n.t, n.s, n.ids, 'left')).join('')}
      <g>
        <circle cx="280" cy="93" r="46" class="${hubRingCls}" data-topo-ring="1"/>
        <circle cx="280" cy="93" r="36" fill="var(--card-bg)" stroke="var(--mc-accent)" stroke-width="1.8"/>
        <text x="280" y="88" text-anchor="middle" fill="var(--mc-accent)" font-size="11" font-weight="800">TRADFI</text>
        <text x="280" y="102" text-anchor="middle" fill="var(--ink)" font-size="10" font-weight="700" data-topo-active-txt="1">${activeCount}/${jobs.length} ${loc('引擎', 'ENG')}</text>
      </g>
    </svg>`;
  }

  if (dom === 'crypto') {
    const sources = [
      { y: 22, t: 'Binance Futures', s: 'USDT-M · 1s WS' },
      { y: 78, t: 'Bybit V5 Perps', s: loc('全市场费率流', 'Funding Stream') },
      { y: 134, t: 'OKX V5 Swap', s: loc('基差与强平场', 'Basis & Liq') },
    ];
    const engines = [
      { y: 36, id: 'crypto_omni_autopilot', t: loc('全市场矩阵 & Alpha-X', 'Matrix & Alpha-X'), s: loc('多周期信号推进', 'Multi-TF Alpha') },
      { y: 114, id: 'crypto_lev_audit', t: loc('杠杆压力测试矩阵', 'Leverage Stress'), s: loc('尾部破产蒙特卡洛', 'MC Tail Ruin') },
    ];
    let paths = '';
    for (const s of sources) {
      const cy = s.y + 16;
      const d = `M 148 ${cy} C 194 ${cy}, 200 93, 232 93`;
      paths += `<path d="${d}" class="mc-flow-line"/><path d="${d}" class="${beamCls(['crypto_omni_autopilot'])}" data-topo-beam="crypto_omni_autopilot"/>`;
    }
    for (const e of engines) {
      const cy = e.y + 17;
      const d = `M 322 93 C 354 93, 358 ${cy}, 390 ${cy}`;
      paths += `<path d="${d}" class="mc-flow-line"/><path d="${d}" class="${beamCls(e.id)}" data-topo-beam="${escapeHtml(e.id)}"/>`;
    }
    const topoSig = `crypto|${_curLang}`;
    return `<svg class="mc-topo-svg" data-topo-sig="${escapeHtml(topoSig)}" viewBox="0 0 560 186" preserveAspectRatio="xMidYMid meet">
      ${paths}
      ${sources.map(s => drawNode(10, s.y, 138, 32, s.t, s.s, 'crypto_omni_autopilot', 'left')).join('')}
      ${engines.map(e => drawNode(390, e.y, 160, 34, e.t, e.s, e.id, 'left')).join('')}
      <g>
        <circle cx="277" cy="93" r="46" class="${hubRingCls}" data-topo-ring="1"/>
        <circle cx="277" cy="93" r="36" fill="var(--card-bg)" stroke="var(--mc-accent)" stroke-width="1.8"/>
        <text x="277" y="88" text-anchor="middle" fill="var(--mc-accent)" font-size="11" font-weight="800">CRYPTO</text>
        <text x="277" y="102" text-anchor="middle" fill="var(--ink)" font-size="10" font-weight="700" data-topo-active-txt="1">${activeCount}/${jobs.length} ${loc('引擎', 'ENG')}</text>
      </g>
    </svg>`;
  }

  // prediction domain topology
  const feeds = [
    { y: 36, t: 'Polymarket CLOB', s: loc('L2 盘口 · EIP-712', 'L2 Book · EIP-712'), ids: ['prism_make_ws_sync', 'pred_clob_preview'] },
    { y: 114, t: 'Binance Spot WS', s: loc('毫秒现货脉冲', 'Sub-sec Spot Pulse'), ids: ['prism_make_ws_sync', 'pred_calibration_lab'] },
  ];
  const clusters = [
    { y: 16, ids: ['pred_arb_radar', 'pred_deribit_surface', 'pred_slow_lp_maker', 'pred_calibration_lab', 'pred_clob_preview'], t: loc('预测自治 (5 引擎)', 'Pred Core (5)'), s: loc('曲面 · 做市 · 校准 · 门禁', 'Surface · LP · Cal · Gate') },
    { y: 76, ids: ['prism_make_ws_sync', 'prism_make_quotes_and_arb', 'prism_make_causal_backtest'], t: loc('PrismMake 做市 (3)', 'PrismMake MM (3)'), s: loc('双路WS · A-S · L2审计', 'Dual-WS · A-S · L2') },
    { y: 136, ids: ['research_os_central_cycle', 'research_os_shadow_paper', 'research_os_warehouse_maintain'], t: loc('Research OS (3)', 'Research OS (3)'), s: loc('科研 · 影盘 · 仓库', 'Lab · Shadow · DB') },
  ];
  let paths = '';
  for (const f of feeds) {
    const cy = f.y + 18;
    const d = `M 152 ${cy} C 196 ${cy}, 200 93, 232 93`;
    paths += `<path d="${d}" class="mc-flow-line"/><path d="${d}" class="${beamCls(f.ids)}" data-topo-beam="${escapeHtml(f.ids.join(','))}"/>`;
  }
  for (const cl of clusters) {
    const cy = cl.y + 17;
    const d = `M 322 93 C 354 93, 358 ${cy}, 390 ${cy}`;
    paths += `<path d="${d}" class="mc-flow-line"/><path d="${d}" class="${beamCls(cl.ids)}" data-topo-beam="${escapeHtml(cl.ids.join(','))}"/>`;
  }
  const topoSig = `prediction|${_curLang}`;
  return `<svg class="mc-topo-svg" data-topo-sig="${escapeHtml(topoSig)}" viewBox="0 0 560 186" preserveAspectRatio="xMidYMid meet">
    ${paths}
    ${feeds.map(f => drawNode(10, f.y, 142, 36, f.t, f.s, f.ids, 'left')).join('')}
    ${clusters.map(cl => drawNode(390, cl.y, 160, 34, cl.t, cl.s, cl.ids, 'left')).join('')}
    <g>
      <circle cx="277" cy="93" r="46" class="${hubRingCls}" data-topo-ring="1"/>
      <circle cx="277" cy="93" r="36" fill="var(--card-bg)" stroke="var(--mc-accent)" stroke-width="1.8"/>
      <text x="277" y="88" text-anchor="middle" fill="var(--mc-accent)" font-size="10.5" font-weight="800">PREDICT</text>
      <text x="277" y="102" text-anchor="middle" fill="var(--ink)" font-size="10" font-weight="700" data-topo-active-txt="1">${activeCount}/${jobs.length} ${loc('引擎', 'ENG')}</text>
    </g>
  </svg>`;
}

function _patchAutopilotTopologyInPlace(topoPanel, dom, jobs, pausedDom) {
  if (!topoPanel) return;
  const byId = {};
  for (const j of jobs) byId[j.id] = j;
  const metaEl = topoPanel.querySelector('.mc-topo-meta');
  if (metaEl) {
    const txt = pausedDom ? loc('流光休眠', 'Standby') : loc('实时脉动', 'Live Stream');
    if (metaEl.textContent !== txt) metaEl.textContent = txt;
  }
  const activeCount = jobs.filter(j => j.enabled !== false).length;
  const activeTxtEl = topoPanel.querySelector('[data-topo-active-txt]');
  if (activeTxtEl) {
    const nextTxt = `${activeCount}/${jobs.length} ${loc('引擎', 'ENG')}`;
    if (activeTxtEl.textContent !== nextTxt) activeTxtEl.textContent = nextTxt;
  }
  const ringEl = topoPanel.querySelector('[data-topo-ring]');
  if (ringEl) {
    const nextRing = pausedDom ? 'mc-hub-ring paused' : 'mc-hub-ring';
    if (ringEl.getAttribute('class') !== nextRing) ringEl.setAttribute('class', nextRing);
  }
  topoPanel.querySelectorAll('[data-topo-beam]').forEach(el => {
    const ids = String(el.getAttribute('data-topo-beam') || '').split(',').filter(Boolean);
    const arr = ids.map(k => byId[k]).filter(Boolean);
    const nextCls = arr.some(x => x.last_error)
      ? 'mc-flow-beam err'
      : ((pausedDom || !arr.length || arr.every(x => x.enabled === false)) ? 'mc-flow-beam paused' : 'mc-flow-beam');
    if (el.getAttribute('class') !== nextCls) el.setAttribute('class', nextCls);
  });
  topoPanel.querySelectorAll('[data-topo-dot]').forEach(el => {
    const ids = String(el.getAttribute('data-topo-dot') || '').split(',').filter(Boolean);
    const arr = ids.map(k => byId[k]).filter(Boolean);
    let nextFill = 'var(--gain)';
    if (!arr.length) nextFill = 'var(--muted)';
    else if (arr.some(x => x.last_error)) nextFill = 'var(--loss)';
    else if (pausedDom || arr.every(x => x.enabled === false)) nextFill = 'var(--warn)';
    else if (arr.some(x => x.running)) nextFill = 'var(--mc-accent-2)';
    if (el.getAttribute('fill') !== nextFill) el.setAttribute('fill', nextFill);
  });
}

function _renderAutopilotJobCard(j, dom, pausedDom) {
  const en = j.enabled !== false;
  const isBusy = _autopilotCenterState.busyJob === j.id || Boolean(j.running);
  const isErr = Boolean(j.last_error);
  const isPaused = (!en) || pausedDom;
  const cardCls = isBusy ? 'is-running' : (isErr ? 'is-err' : (isPaused ? 'is-paused' : ''));
  const stCls = isBusy ? 'st-run' : (isErr ? 'st-err' : (isPaused ? 'st-warn' : 'st-ok'));
  const stTxt = isBusy ? loc('执行中', 'Running') : (isErr ? loc('异常退避', 'Backoff') : (isPaused ? loc('已暂停', 'Paused') : loc('全自动', 'Auto')));
  const ivSec = Math.max(5, Number(j.interval_sec || 60));
  const ivTxt = ivSec >= 60 ? `${Math.round(ivSec / 60)}m` : `${ivSec}s`;
  const remSec = isPaused ? ivSec : (isBusy ? 0 : Math.max(0, Number(j.next_in_sec || 0)));
  const pct = isPaused ? 0 : (isBusy ? 100 : Math.max(4, Math.min(100, ((ivSec - remSec) / ivSec) * 100)));
  const nxtTxt = isPaused ? loc('已暂停', 'Paused') : (isBusy ? loc('正在运算…', 'Running...') : `${remSec}s`);
  const summaryTxt = localizeBackendText(j.last_error || j.last_summary || loc('等待首次自动调度或点击立即执行…', 'Scheduled for first run...'));
  const runIcon = isBusy
    ? '<svg class="mc-spin" viewBox="0 0 16 16" width="11" height="11" fill="none" stroke="currentColor" stroke-width="2"><path d="M13.5 8a5.5 5.5 0 1 1-1.6-3.9"/></svg>'
    : '<svg viewBox="0 0 16 16" width="10" height="10" fill="currentColor"><path d="M4.2 2.8l9 5.2-9 5.2V2.8z"/></svg>';

  return `<div class="mc-job-card ${cardCls}" data-mc-cd-job="${escapeHtml(j.id)}" data-base-rem="${remSec}" data-iv="${ivSec}" data-running="${isBusy ? '1' : '0'}">
    <div class="mc-job-top">
      <div class="mc-job-idwrap">
        <div class="mc-job-ico">${_mcJobIconSvg(j.id)}</div>
        <div class="mc-job-name">${escapeHtml(loc(j.label_cn, j.label_en))}</div>
      </div>
      <span class="mc-job-status ${stCls}"><span class="mc-pulse-dot ${(!isPaused && !isErr) ? 'alive' : ''}" style="width:6px;height:6px;"></span>${escapeHtml(stTxt)}</span>
    </div>
    <div class="mc-job-summary">${escapeHtml(summaryTxt)}</div>
    <div class="mc-cd-wrap">
      <div class="mc-cd-meta">
        <span>${loc('周期', 'Cycle')} ${ivTxt}</span>
        <span>${loc('下次', 'Next')} <b class="mc-cd-rem-txt" style="color:var(--ink);">${escapeHtml(nxtTxt)}</b></span>
      </div>
      <div class="mc-cd-track"><div class="mc-cd-fill" style="width:${pct.toFixed(1)}%;"></div></div>
    </div>
    <div class="mc-job-foot">
      <span class="mc-job-metrics">${loc('已跑', 'Runs')} <b style="color:var(--ink);">${j.run_count || 0}</b> · ${j.last_duration_ms || 0}ms</span>
      <div class="mc-job-actions">
        <button type="button" class="btn btn-ghost mc-act-btn" ${isBusy ? 'disabled' : ''} onclick="controlAutopilotCenter('run_now', '${escapeHtml(j.id)}', { domain: '${dom}' })">${runIcon}<span>${loc('执行', 'Run')}</span></button>
        <button type="button" class="btn btn-ghost mc-act-btn" onclick="controlAutopilotCenter('${en ? 'pause_job' : 'resume_job'}', '${escapeHtml(j.id)}', { domain: '${dom}' })">${en ? loc('暂停', 'Pause') : loc('恢复', 'Resume')}</button>
      </div>
    </div>
  </div>`;
}

function _buildAutopilotCenterParts() {
  const c = _autopilotCenterState.data;
  const dom = _autopilotCenterState.domain || _getCurrentAutopilotDomain();
  const meta = _autopilotDomainMeta(dom);
  if (!c) return null;
  const allJobs = Array.isArray(c.jobs) ? c.jobs : [];
  const jobs = allJobs.filter(j => !j.domain || j.domain === dom);
  const pausedDom = Boolean(c.global_paused || c.domain_paused);
  const autoLlm = Boolean(c.mind_auto_llm);
  const enabledCnt = jobs.filter(j => j.enabled !== false).length;
  const runningCnt = jobs.filter(j => j.running).length;
  const errCnt = jobs.filter(j => j.last_error).length;
  const totalRuns = jobs.reduce((acc, j) => acc + Number(j.run_count || 0), 0);
  const ratio = jobs.length > 0 ? (pausedDom ? 0 : enabledCnt / jobs.length) : 0;
  const circ = 2 * Math.PI * 46;
  const dashOff = circ * (1 - ratio);

  const showAutoLlm = (dom === 'tradfi' || dom === 'prediction');
  const toggleAction = pausedDom ? 'resume_domain' : 'pause_domain';
  const igniteBusy = _autopilotCenterState.busyJob === 'run_domain_now';
  const dws = c.dual_ws || {};
  const wsChip = (dom === 'prediction')
    ? `<span class="mc-ws-chip"><span class="apple-dot ${dws.binance_connected ? 'ok' : 'warn'}"></span>Binance ${dws.binance_avg_latency_ms != null ? `${Math.round(dws.binance_avg_latency_ms)}ms` : '--'} · CLOB ${dws.clob_msg_count || 0} msg</span>`
    : '';

  const events = (Array.isArray(c.recent_events) ? c.recent_events : []).slice(0, 12);
  const feedHtml = events.length
    ? events.map(ev => {
        const lvlCls = ev.level === 'err' ? 'err' : (ev.level === 'warn' ? 'warn' : (ev.level === 'ok' ? 'ok' : ''));
        const ts = fmtBjTime(ev.ts_utc, { shortDate: true });
        const dur = ev.duration_ms ? ` · ${ev.duration_ms}ms` : '';
        return `<div class="mc-feed-item">
          <span class="mc-feed-dot ${lvlCls}"></span>
          <div class="mc-feed-body">
            <div class="mc-feed-msg">${escapeHtml(localizeBackendText(ev.message || ''))}</div>
            <div class="mc-feed-ts">${escapeHtml(ts)}${escapeHtml(dur)}</div>
          </div>
        </div>`;
      }).join('')
    : `<div class="empty" style="padding:22px 10px;font-size:11.5px;">${loc('暂无本区指令回执，点击右上角「全区一键点火」立即触发首轮巡检。', 'No domain telemetry events yet. Click Run All to ignite.')}</div>`;

  const groupDefsByDomain = {
    tradfi: [
      { key: 'tradfi_core', title: loc('美股核心主区引擎', 'US Equities Core Engines'), gridCls: 'mc-grid' },
    ],
    crypto: [
      { key: 'crypto', title: loc('加密衍生品全自动核心引擎', 'Crypto Derivatives Core Engines'), gridCls: 'mc-grid' },
    ],
    prediction: [
      { key: 'prediction', title: loc('预测市场自治引擎', 'Prediction Market Autopilot'), gridCls: 'mc-grid' },
      { key: 'prism_make', title: loc('PrismMake 高频做市引擎', 'PrismMake High-Freq Market Making'), gridCls: 'mc-grid' },
      { key: 'research_os', title: loc('Research OS 自动化科研与影跑', 'Research OS Pipeline & Shadow Track'), gridCls: 'mc-grid' },
    ],
  };
  const groupDefs = groupDefsByDomain[dom] || [{ key: 'all', title: loc('本区引擎', 'Domain Engines'), gridCls: 'mc-grid' }];
  let groupsHtml = '';
  const placedIds = new Set();
  for (const gd of groupDefs) {
    const grpJobs = gd.key === 'all' ? jobs : jobs.filter(j => j.group === gd.key);
    if (!grpJobs.length) continue;
    grpJobs.forEach(j => placedIds.add(j.id));
    const grpActive = grpJobs.filter(j => j.enabled !== false && !pausedDom).length;
    const effGridCls = (grpJobs.length === 4 || grpJobs.length === 2) ? 'mc-grid cols-2' : gd.gridCls;
    groupsHtml += `<div class="mc-group-block">
      <div class="mc-group-head">
        <div class="mc-group-title"><span class="mc-group-bar"></span><span>${escapeHtml(gd.title)}</span></div>
        <span class="mc-group-count">${grpActive} / ${grpJobs.length} ${loc('活跃', 'Active')}</span>
      </div>
      <div class="${effGridCls}">${grpJobs.map(j => _renderAutopilotJobCard(j, dom, pausedDom)).join('')}</div>
    </div>`;
  }
  const leftovers = jobs.filter(j => !placedIds.has(j.id));
  if (leftovers.length) {
    groupsHtml += `<div class="mc-group-block">
      <div class="mc-group-head"><div class="mc-group-title"><span class="mc-group-bar"></span><span>${loc('其他引擎', 'Other Engines')}</span></div></div>
      <div class="mc-grid">${leftovers.map(j => _renderAutopilotJobCard(j, dom, pausedDom)).join('')}</div>
    </div>`;
  }

  const cmdHtml = `
      <div class="mc-cmd-left">
        <span class="mc-live-pill ${pausedDom ? 'paused' : ''}">
          <span class="mc-pulse-dot ${pausedDom ? '' : 'alive'}"></span>
          <span>${pausedDom ? meta.pausedTag : meta.runningTag}</span>
        </span>
        ${wsChip}
      </div>
      <div class="mc-cmd-right">
        ${showAutoLlm ? `<label class="mc-switch">
          <input id="apAutoLlmChk" type="checkbox" ${autoLlm ? 'checked' : ''} onchange="controlAutopilotCenter('set_mind_auto_llm', '', { enabled: this.checked, domain: '${dom}' })">
          <span class="mc-switch-track"></span>
          <span>${escapeHtml(meta.llmLabel)}</span>
        </label>` : ''}
        <button type="button" class="btn mc-ignite-btn" ${igniteBusy ? 'disabled' : ''} onclick="controlAutopilotCenter('run_domain_now', '', { domain: '${dom}' })">
          <svg viewBox="0 0 16 16" width="12" height="12" fill="currentColor" style="margin-right:4px;"><path d="M8.8 1.5L3 9.2h4.2L6.6 14.5 13 6.6H8.8V1.5z"/></svg>
          <span>${escapeHtml(meta.igniteBtn)}</span>
        </button>
        <button type="button" class="btn btn-ghost" onclick="loadAutopilotCenter('${dom}')">${loc('刷新', 'Refresh')}</button>
        <button type="button" class="btn ${pausedDom ? 'btn-primary' : 'btn-ghost'}" onclick="controlAutopilotCenter('${toggleAction}', '', { domain: '${dom}' })">${pausedDom ? meta.resumeBtn : meta.pauseBtn}</button>
      </div>`;

  const gaugeHtml = `
        <div class="mc-panel-head">
          <span class="mc-panel-title">${loc('调度核心仪', 'CORE TELEMETRY')}</span>
          <span class="mc-panel-meta">3 Workers</span>
        </div>
        <div class="mc-gauge-wrap">
          <div class="mc-gauge-svg-box">
            <svg viewBox="0 0 116 116" width="116" height="116">
              <defs>
                <linearGradient id="mcGaugeGrad_${dom}" x1="0%" y1="0%" x2="100%" y2="100%">
                  <stop offset="0%" stop-color="var(--mc-accent)"/>
                  <stop offset="100%" stop-color="var(--mc-accent-2)"/>
                </linearGradient>
              </defs>
              <circle cx="58" cy="58" r="46" fill="none" stroke="var(--track)" stroke-width="8"/>
              <circle cx="58" cy="58" r="46" fill="none" stroke="url(#mcGaugeGrad_${dom})" stroke-width="8" stroke-linecap="round"
                stroke-dasharray="${circ.toFixed(1)}" stroke-dashoffset="${dashOff.toFixed(1)}" transform="rotate(-90 58 58)"/>
            </svg>
            <div class="mc-gauge-center">
              <div class="mc-gauge-num">${pausedDom ? 0 : enabledCnt}<span style="font-size:13px;color:var(--muted);font-weight:600;">/${jobs.length}</span></div>
              <div class="mc-gauge-sub">${pausedDom ? loc('已暂停', 'Paused') : loc('活跃引擎', 'Active')}</div>
            </div>
          </div>
          <div class="mc-stat-row">
            <div class="mc-stat-mini"><div class="v">${totalRuns}</div><div class="k">${loc('累计执行', 'Runs')}</div></div>
            <div class="mc-stat-mini"><div class="v" style="color:var(--mc-accent);">${runningCnt}</div><div class="k">${loc('执行中', 'Busy')}</div></div>
            <div class="mc-stat-mini"><div class="v" style="color:${errCnt ? 'var(--loss)' : 'var(--gain)'};">${errCnt}</div><div class="k">${loc('异常退避', 'Errors')}</div></div>
          </div>
        </div>`;

  const feedPanelHtml = `
        <div class="mc-panel-head">
          <span class="mc-panel-title">${loc('本区实时指令流', 'DOMAIN EVENT FEED')}</span>
          <span class="mc-panel-meta">${events.length} ${loc('条', 'ev')}</span>
        </div>
        <div class="mc-feed-list" data-scroll-id="mc-feed-${dom}">${feedHtml}</div>`;

  return { dom, lang: _curLang, jobs, pausedDom, cmdHtml, gaugeHtml, feedPanelHtml, groupsHtml };
}

function _renderAutopilotCenterPanel() {
  const built = _buildAutopilotCenterParts();
  if (!built) {
    return `<div class="empty" style="padding:36px;">${loc('正在连接分区全自动调度引擎…', 'Connecting to Domain Autopilot Orchestrator...')}</div>`;
  }
  return `<div class="mc-wrap" data-mc-dom="${escapeHtml(built.dom)}" data-mc-lang="${escapeHtml(built.lang)}">
    <div class="mc-command-bar" data-mc-slot="cmd">${built.cmdHtml}</div>

    <div class="mc-hero">
      <div class="mc-panel" data-mc-slot="gauge">${built.gaugeHtml}</div>

      <div class="mc-panel mc-topo-panel">
        <div class="mc-panel-head">
          <span class="mc-panel-title">${loc('实时调度拓扑管线', 'LIVE ORCHESTRATION TOPOLOGY')}</span>
          <span class="mc-panel-meta mc-topo-meta">${built.pausedDom ? loc('流光休眠', 'Standby') : loc('实时脉动', 'Live Stream')}</span>
        </div>
        ${_renderAutopilotTopologySvg(built.dom, built.jobs, built.pausedDom)}
      </div>

      <div class="mc-panel mc-feed-panel" data-mc-slot="feed">${built.feedPanelHtml}</div>
    </div>

    <div data-mc-slot="groups">${built.groupsHtml}</div>
  </div>`;
}

function _renderPredictionLiveGatePanel(d) {
  const gate = d.live_gate || { live_unlocked: false, passed_count: 0, total_checks: 5, checks: [], summary: '' };
  const checks = Array.isArray(gate.checks) ? gate.checks : [];
  const sig = gate.significance || {};
  const pv = _predClobPreview || d.clob_preview || null;
  const apPillGate = _renderAutopilotPill(d.autopilot_status, 'pred_clob_preview');
  const sigBadge = sig.ci95_high != null
    ? `<span class="pill ${sig.significant_outperform ? 'pill-gain' : 'pill-info'}" style="font-size:11px;">CI95↑ ${Number(sig.ci95_high).toFixed(4)} · ${loc('需样本', 'Req N')} ≈ ${sig.required_n_est ?? '--'}</span>`
    : '';

  let html = `<div class="pred-lab-wrap">
    <div class="pred-lab-toolbar">
      <div class="pred-lab-controls">
        <span class="pill ${gate.live_unlocked ? 'pill-gain' : 'pill-warn'}" style="font-size:11.5px;">${escapeHtml(localizeBackendText(gate.summary || loc('5 重实盘安全门禁检查中', '5-Layer Live Gate')))}</span>
        ${sigBadge}
        ${apPillGate}
      </div>
      <button type="button" class="btn btn-primary" id="btnPreviewClobEip712" onclick="previewPredClobOrder()">
        ${loc('刷新 EIP-712 预览单', 'Refresh EIP-712 Preview')}
      </button>
    </div>

    <div class="pred-gate-grid">
      ${checks.map(c => `<div class="pred-gate-item ${c.passed ? 'pass' : ''}">
        <div class="pred-gate-top">
          <span>${escapeHtml(localizeBackendText(c.title))}</span>
          <span class="pill ${c.passed ? 'pill-gain' : 'pill-warn'}" style="font-size:10.5px;">${c.passed ? loc('已达标', 'Passed') : loc('待达标', 'Pending')}</span>
        </div>
        <div style="font-size:12px;color:var(--ink);"><b>${escapeHtml(localizeBackendText(c.current))}</b> <span class="muted">/ ${loc('要求：', 'Req: ')}${escapeHtml(localizeBackendText(c.required))}</span></div>
        <div style="font-size:11px;color:var(--muted);">${escapeHtml(localizeBackendText(c.detail))}</div>
      </div>`).join('')}
    </div>`;

  if (pv && pv.eip712) {
    const mq = pv.maker_quote || {};
    const sm = pv.eip712.summary || {};
    html += `<div class="pred-svg-card">
      <div class="pred-svg-head">
        <span>Polygon CTF Exchange · ${loc('EIP-712 Maker Post-Only 演练载荷 (DRY_RUN · 零链上广播)', 'EIP-712 Maker Post-Only Dry-Run Payload (Zero Broadcast)')}</span>
        <span class="pill pill-gain">${loc('Maker 限价', 'Maker Limit')} ${(Number(mq.maker_limit_price || 0) * 100).toFixed(1)}¢ · ${loc('省滑点', 'Saved')} ${Number(mq.estimated_slippage_saved_bps || 0).toFixed(0)}bps</span>
      </div>
      <div style="font-size:11.5px;color:var(--ink-2);display:flex;gap:14px;flex-wrap:wrap;">
        <span>Chain ID: <b>${sm.chain_id || 137}</b></span>
        <span>${loc('金额:', 'Stake:')} <b>${fmtUsd(sm.stake_usd || 10)}</b> (${Number(sm.shares || 0).toFixed(2)} shares)</span>
        <span>Verifying Contract: <code style="font-size:10.8px;">${escapeHtml(sm.verifying_contract || '')}</code></span>
        <span>${loc('SHA-256 指纹:', 'SHA-256 Digest:')} <code style="font-size:10.8px;">${escapeHtml(String(pv.eip712.payload_sha256 || '').slice(0, 22))}…</code></span>
      </div>
      <pre class="pred-eip-pre">${escapeHtml(JSON.stringify({ domain: pv.eip712.typed_data.domain, message: pv.eip712.typed_data.message }, null, 2))}</pre>
    </div>`;
  }
  html += '</div>';
  return html;
}

async function setPredictionStrategyProfile(prof) {
  const clean = prof === 'balanced' ? 'balanced' : 'sniper_85';
  document.querySelectorAll('#predStrategySeg button[data-prof]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.prof === clean);
  });
  try {
    await postJsonApi('/api/settings', { config: { prediction_strategy_profile: clean } });
    await scanPrediction(false);
  } catch (_e) {}
}

async function resetPredictionPaperLedger() {
  const ok = window.confirm(loc(
    '确认将预测市场模拟账本重置为纯净 $1,000.00（清空旧持仓与历史校准记录，重新用 Spot 同源 + 3-Judge 85%+ 引擎跑分）？',
    'Reset prediction paper ledger to a clean $1,000.00 (clears open positions & history to start fresh 85%+ Sniper calibration)?'
  ));
  if (!ok) return;
  try {
    const { res, data } = await postJsonApi('/api/prediction/reset', { capital_usd: 1000 });
    if (!res.ok || !data.ok) throw new Error(data.error || 'Reset failed');
    await loadPredictionOverview();
  } catch (err) {
    window.alert(String((err && err.message) || err));
  }
}

function _renderRouteAEventCards(ra, filterMode, queryStr) {
  const der = (ra && ra.deribit_surface) || {};
  const derRows = Array.isArray(der.rows) ? der.rows : [];
  const surfs = der.surfaces || {};
  const qLower = String(queryStr || '').trim().toLowerCase();

  const sorted = derRows.toSorted((a, b) => {
    const aAct = (a.action === 'BET_YES' || a.action === 'BET_NO') ? 1 : 0;
    const bAct = (b.action === 'BET_YES' || b.action === 'BET_NO') ? 1 : 0;
    if (aAct !== bAct) return bAct - aAct;
    return Number(b.net_edge_pct || 0) - Number(a.net_edge_pct || 0);
  });

  const filtered = sorted.filter(r => {
    const isAct = r.action === 'BET_YES' || r.action === 'BET_NO';
    if (filterMode === 'edge_only' && !isAct) return false;
    if (qLower) {
      const hay = `${r.question || ''} ${r.asset || ''} ${r.underlying_symbol || ''} ${r.payoff_type || ''}`.toLowerCase();
      if (!hay.includes(qLower)) return false;
    }
    return true;
  });

  if (filtered.length === 0) {
    return `<div class="empty">${
      derRows.length === 0
        ? loc('正在加载 Deribit 期权曲面事件盘口… 也可点击右上角「刷新扫描」立即拉取。', 'Loading Deribit option-surface events... Click Refresh Scan to fetch now.')
        : loc('当前筛选条件下暂无匹配事件，可切回「全部匹配事件」或清空搜索词。', 'No events match this filter. Switch to All Events or clear the search.')
    }</div>`;
  }

  const payoffLabel = (pt) => {
    const s = String(pt || '').toUpperCase();
    if (s === 'TOUCH_DOWN') return loc('触碰下跌', 'Touch Down');
    if (s === 'TOUCH_UP') return loc('触碰上涨', 'Touch Up');
    if (s === 'DIGITAL_ABOVE' || s === 'ABOVE') return loc('到期高于', 'Expiry Above');
    if (s === 'DIGITAL_BELOW' || s === 'BELOW') return loc('到期低于', 'Expiry Below');
    return s || loc('事件门槛', 'Event Strike');
  };

  const btcIv = surfs.BTC && surfs.BTC.atm_iv_pct != null ? `${Number(surfs.BTC.atm_iv_pct).toFixed(1)}%` : '--';
  const ethIv = surfs.ETH && surfs.ETH.atm_iv_pct != null ? `${Number(surfs.ETH.atm_iv_pct).toFixed(1)}%` : '--';
  const hdrStrip = `<div class="pred-event-meta-bar">
    <span>${loc(`Deribit 实时隐波：BTC ATM IV ${btcIv} · ETH ATM IV ${ethIv}`, `Deribit Live IV: BTC ${btcIv} · ETH ${ethIv}`)}</span>
    <span>${loc(`共展示 ${filtered.length} / ${derRows.length} 场事件 · 严守 [12¢, 72¢] 赔率走廊`, `Showing ${filtered.length} / ${derRows.length} events · [12c, 72c] corridor`)}</span>
  </div>`;

  const cards = filtered.map(r => {
    const sym = String(r.asset || r.underlying_symbol || _detectCoinFromPred(r) || 'EVT').toUpperCase();
    const mktYes = Math.max(0.01, Math.min(0.99, Number(r.market_prob_yes ?? 0.5)));
    const mktNo = Math.max(0.01, Math.min(0.99, 1 - mktYes));
    const calYes = Math.max(0.01, Math.min(0.99, Number(r.calibrated_prob_yes ?? mktYes)));
    const act = String(r.action || 'PASS');
    const isAct = act === 'BET_YES' || act === 'BET_NO';
    const yesPx = Math.max(0.01, Math.min(0.99, Number(r.clob_best_ask_yes || (act === 'BET_YES' ? r.entry_price_prob : null) || mktYes)));
    const noPx = Math.max(0.01, Math.min(0.99, Number(r.clob_best_ask_no || (act === 'BET_NO' ? r.entry_price_prob : null) || mktNo)));
    const edgePct = Number(r.net_edge_pct || 0);
    const expDays = Number(r.expiry_days || 0);
    const expStr = expDays >= 1 ? `${expDays.toFixed(1)}d` : `${Math.max(1, Math.round(expDays * 24))}h`;
    const stakeSug = Number(r.suggested_stake_usd || 0);
    const entryP = Number(r.entry_price_prob || (act === 'BET_NO' ? noPx : yesPx));
    const highPriceBlocked = isAct && entryP > 0.72;
    const statusPill = isAct
      ? (highPriceBlocked
        ? `<span class="pill pill-warn">${loc('高价 >72¢ 自动拦截', 'Blocked >72c')}</span>`
        : `<span class="pill pill-gain">${act === 'BET_YES' ? loc('推荐买 YES', 'Signal YES') : loc('推荐买 NO', 'Signal NO')} · +${edgePct.toFixed(2)}%</span>`)
      : `<span class="pill pill-mute">${loc('观望 · Edge 不足', 'Watch')}</span>`;

    const yesMult = (1 / Math.max(0.02, yesPx)).toFixed(1);
    const noMult = (1 / Math.max(0.02, noPx)).toFixed(1);
    const midEsc = escapeHtml(String(r.market_id || ''));
    const qTitle = escapeHtml(String(r.question_zh || r.question || r.market_id || ''));
    const clobTag = String(r.book_source || '') === 'CLOB_L2' ? 'CLOB L2' : 'Gamma';

    return `<div class="pred-event-card ${isAct && !highPriceBlocked ? 'is-actionable' : ''}">
      <div class="pred-event-top">
        <div class="pred-event-brand">
          ${_renderCoinLogoSvg(sym, true)}
          <span class="pred-event-sym">${escapeHtml(sym)}</span>
          <span class="pill pill-info">${escapeHtml(payoffLabel(r.payoff_type))}</span>
          <span class="pred-event-exp">${loc('剩余', 'Exp')} ${expStr} · ${clobTag}</span>
        </div>
        ${statusPill}
      </div>
      <div class="pred-event-q" title="${qTitle}">${qTitle}</div>
      <div class="pred-event-probs">
        <div class="pred-event-prob-row">
          <span>${loc('市场概率 YES', 'Market YES')} <b>${(mktYes * 100).toFixed(1)}%</b></span>
          <span class="${calYes >= mktYes ? 'gain' : 'loss'}">${loc('期权曲面校准', 'Deribit Model')} <b>${(calYes * 100).toFixed(1)}%</b></span>
        </div>
        <div class="pred-prob-track">
          <div class="pred-prob-fill" style="width:${(mktYes * 100).toFixed(1)}%"></div>
          <span class="pred-prob-dot" style="left:${(calYes * 100).toFixed(1)}%" title="${loc('期权曲面校准概率', 'Deribit calibrated prob')}: ${(calYes * 100).toFixed(1)}%"></span>
        </div>
        <div class="pred-event-foot-meta">
          <span>${loc('扣滑点净优势', 'Net Edge')} <b class="${edgePct > 0 ? 'gain' : 'muted'}">${edgePct >= 0 ? '+' : ''}${edgePct.toFixed(2)}%</b></span>
          <span>${stakeSug > 0 ? `${loc('凯利建议', 'Kelly')} $${stakeSug.toFixed(1)}` : loc('暂观望', 'Flat')}${r.deribit_iv_p_pct != null ? ` · IV ${Number(r.deribit_iv_p_pct).toFixed(1)}%` : ''}</span>
        </div>
      </div>
      <div class="pred-event-actions">
        <button type="button" class="pred-bet-btn bet-up ${act === 'BET_YES' && !highPriceBlocked ? 'is-rec' : ''}" onclick="placeBestPredBet('${midEsc}', 'YES')">
          <span>${loc('买 YES', 'Buy YES')}</span>
          <b>${(yesPx * 100).toFixed(1)}¢ <small>${yesMult}×</small></b>
        </button>
        <button type="button" class="pred-bet-btn bet-dn ${act === 'BET_NO' && !highPriceBlocked ? 'is-rec' : ''}" onclick="placeBestPredBet('${midEsc}', 'NO')">
          <span>${loc('买 NO', 'Buy NO')}</span>
          <b>${(noPx * 100).toFixed(1)}¢ <small>${noMult}×</small></b>
        </button>
      </div>
    </div>`;
  }).join('');

  // 防空洞原则：双列网格若为奇数项，末位自动补齐一张「期权曲面与赔率走廊速览卡」，杜绝右下角大空白
  let fillerCard = '';
  if (filtered.length % 2 === 1) {
    const actCount = filtered.filter(r => r.action === 'BET_YES' || r.action === 'BET_NO').length;
    const topEdge = filtered.reduce((mx, r) => Math.max(mx, Number(r.net_edge_pct || 0)), 0);
    fillerCard = `<div class="pred-event-card pred-m3-summary-filler">
      <div class="pred-event-top">
        <div class="pred-event-brand">
          <span class="pred-event-sym">${escapeHtml(loc('池子健康度与赔率纪律速览', 'Pool Discipline & Surface Summary'))}</span>
        </div>
        <span class="pill pill-info">Route A</span>
      </div>
      <div class="pred-m3-filler-grid">
        <div class="pred-m3-filler-cell"><span>${escapeHtml(loc('BTC / ETH ATM 隐波', 'BTC / ETH ATM IV'))}</span><b>${escapeHtml(btcIv)} / ${escapeHtml(ethIv)}</b></div>
        <div class="pred-m3-filler-cell"><span>${escapeHtml(loc('当前有效 Edge / 峰值', 'Actionable / Max Edge'))}</span><b class="${topEdge > 0 ? 'gain' : ''}">${actCount} ${escapeHtml(loc('场', 'mkts'))} · +${topEdge.toFixed(2)}%</b></div>
        <div class="pred-m3-filler-cell"><span>${escapeHtml(loc('强制赔率保护走廊', 'Odds Guard Corridor'))}</span><b>[12¢, 72¢]</b></div>
        <div class="pred-m3-filler-cell"><span>${escapeHtml(loc('执行层滑点口径', 'Execution Book'))}</span><b>CLOB L2</b></div>
      </div>
      <div class="pred-event-actions">
        <button type="button" class="btn btn-sm" style="flex:1;" onclick="openSettingsDrawer('prediction')">${escapeHtml(loc('打开预测策略与风控设置', 'Open Prediction Settings'))}</button>
        <button type="button" class="btn btn-sm btn-primary" style="flex:1;" onclick="switchPredSection('ledger')">${escapeHtml(loc('查看预测账本与持仓 →', 'View Ledger & Positions →'))}</button>
      </div>
    </div>`;
  }

  return `${hdrStrip}<div class="pred-event-grid">${cards}${fillerCard}</div>`;
}

function renderPredictionOverview(d) {
  ingestPredictionEventsForNotif(d);
  const cfg = d.config || {};
  const scan = d.scan || null;
  const lg = d.ledger || {};
  const auto = d.auto_status || {};
  const ra = _routeAState.data || {};
  const alphaMode = String(ra.alpha_mode || cfg.prediction_alpha_mode || 'route_a_multi_alpha');
  const isRouteA = alphaMode === 'route_a_multi_alpha';
  const der = ra.deribit_surface || {};
  const derRows = Array.isArray(der.rows) ? der.rows : [];
  if (d.clob_preview && !_predClobPreview) {
    _predClobPreview = d.clob_preview;
  }
  document.querySelectorAll('#predStrategySeg button[data-eflt]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.eflt === _predEventFilter);
  });

  // 0) 预测市场执行模式与实盘开关指挥条（明确区分模拟盘 vs Polymarket CLOB 实盘）
  const predLiveOn = Boolean(cfg.prediction_live_enabled);
  const pModePill = document.getElementById('predModePill');
  const pModeDesc = document.getElementById('predModeDesc');
  const pLiveBtn = document.getElementById('btnPredLiveToggle');
  const pBar = document.getElementById('predExecModeBar');
  const liveGate = d.live_gate || {};
  const gatePassed = Boolean(liveGate.all_passed);
  const paperCapDisp = Number(lg.initial_capital_usd ?? cfg.prediction_paper_capital_usd ?? 1000);
  if (pBar) pBar.classList.toggle('live-armed', predLiveOn);
  if (pModePill) {
    pModePill.className = 'pill ' + (predLiveOn ? 'pill-loss' : 'pill-info');
    pModePill.textContent = predLiveOn
      ? loc('实盘已武装 · Polymarket CLOB 真金', 'LIVE ARMED · Polymarket CLOB')
      : loc(`模拟盘 · 虚拟资金 ($${paperCapDisp.toFixed(0)})`, `Paper Mode · Virtual ($${paperCapDisp.toFixed(0)})`);
  }
  if (pModeDesc) {
    pModeDesc.textContent = predLiveOn
      ? loc('当前为真实 USDC 下注模式（EIP-712 Maker 限价 · 单笔硬顶 $50 · 随时可切回模拟盘或按 KILL 急停）。', 'Live USDC execution armed (EIP-712 Maker · $50 cap · switch back or hit KILL anytime).')
      : (gatePassed
        ? loc('当前为 Polymarket 事件预测模拟盘（不消耗真实 USDC）。5 重实盘门禁已全绿，点击右侧可开启实盘。', 'Event paper trading active (no real USDC spent). All 5 live gates passed.')
        : loc('当前为 Polymarket 事件预测模拟盘（CLOB L2 实盘深度扣滑点撮合，绝不消耗真实 USDC；开启实盘需先读手册并满足 5 重门禁）。', 'Event paper trading active (live CLOB L2 slippage sim, zero real USDC; manual + 5-gate required for live).'));
  }
  if (pLiveBtn) {
    pLiveBtn.className = predLiveOn ? 'btn btn-kill-quiet' : 'btn';
    pLiveBtn.textContent = predLiveOn
      ? loc('切回预测模拟盘', 'Switch to Paper')
      : loc('开启预测实盘自动下注', 'Enable Prediction Live');
  }

  // 1) 顶部自治驾驶舱状态同步（含 Hawkes 连败冷静熔断可视态）
  const autoPill = document.getElementById('predAutoPill');
  const autoText = document.getElementById('predAutoText');
  const autoBtn = document.getElementById('btnPredAutoToggle');
  const autoSum = document.getElementById('predAutoSummary');
  const autoStats = document.getElementById('predAutoStats');
  const isAutoOn = Boolean(auto.enabled || auto.running);
  const isHalted = Boolean(auto.daily_loss_halted);
  const sg = auto.streak_guard || {};
  const inCooldown = Boolean(sg.in_cooldown);
  if (autoPill) {
    autoPill.classList.toggle('running', isAutoOn && !isHalted && !inCooldown);
    autoPill.classList.toggle('halted', isHalted || inCooldown);
  }
  if (autoText) {
    const ivLoop = Number(auto.interval_sec || 1);
    const cdMin = Math.floor(Number(sg.cooldown_remaining_sec || 0) / 60);
    const cdSec = Number(sg.cooldown_remaining_sec || 0) % 60;
    autoText.textContent = isHalted
      ? loc('单日熔断已保护', 'Daily Loss Halted')
      : (inCooldown
        ? loc(`Hawkes 冷静保护 · 剩 ${String(cdMin).padStart(2, '0')}:${String(cdSec).padStart(2, '0')}`, `Hawkes Cooldown · ${String(cdMin).padStart(2, '0')}:${String(cdSec).padStart(2, '0')}`)
        : (isAutoOn
          ? (isRouteA ? loc('Route A 事件预测运行中', 'Route A Events Live') : loc(`自动交易运行中 · ${ivLoop}s 盯盘`, `Auto-Trade Live · ${ivLoop}s`))
          : loc('自动交易未开启', 'Auto-Trade Off')));
    autoText.title = isAutoOn
      ? loc('后台守护线程持续追踪 Deribit 期权曲面事件、慢盘官方 LP 与 5-Agent 研投并执行到期结算', 'Background daemon continuously tracks Deribit option-surface events, slow LP, PrismMind & official Gamma settlements')
      : '';
  }
  if (autoBtn) {
    autoBtn.textContent = isAutoOn ? loc('暂停自动', 'Pause') : loc('开启自动交易', 'Start Auto-Trade');
  }
  if (autoSum) {
    autoSum.textContent = auto.last_error
      ? `${loc('异常：', 'Notice: ')}${localizeBackendText(auto.last_error)}`
      : (auto.last_summary
        ? localizeBackendText(auto.last_summary)
        : loc('Route A 事件预测待命中：开启后持续扫描 Deribit 期权曲面事件与宏观慢盘 CLOB 深度，严守 [12¢, 72¢] 赔率走廊与跨支柱相关性封顶。', 'Route A Event Engine ready: tracks Deribit surface events & macro CLOB depth with [12c, 72c] corridor and cross-pillar caps.'));
  }
  if (autoStats) {
    autoStats.textContent = loc(
      `轮次 ${auto.cycle_count || 0} · 自动建仓 ${auto.auto_entries || 0} · 盘中平仓 ${auto.early_exits || 0} · 到期结算 ${auto.auto_settlements || 0}`,
      `Cycles ${auto.cycle_count || 0} · Entries ${auto.auto_entries || 0} · Early ${auto.early_exits || 0} · Settled ${auto.auto_settlements || 0}`
    );
  }

  // 2) 4 格机构 KPI
  const eq = Number(lg.equity_usd ?? cfg.prediction_paper_capital_usd ?? 1000);
  const upnlTotal = Number(lg.unrealized_pnl_usd || 0);
  const dirRealized = lg.directional_realized_pnl_usd != null
    ? Number(lg.directional_realized_pnl_usd)
    : Number(lg.realized_pnl_usd || 0);
  document.getElementById('predEquityVal').textContent = fmtUsd(eq);
  document.getElementById('predCashFoot').innerHTML = loc(
    `可用 ${fmtUsd(lg.cash_usd ?? 1000)} · 浮盈 <b class="${upnlTotal >= 0 ? 'gain' : 'loss'}">${fmtSignedUsd(upnlTotal)}</b> · 定向已结 <b class="${dirRealized >= 0 ? 'gain' : 'loss'}">${fmtSignedUsd(dirRealized)}</b>`,
    `Cash ${fmtUsd(lg.cash_usd ?? 1000)} · uPnL <b class="${upnlTotal >= 0 ? 'gain' : 'loss'}">${fmtSignedUsd(upnlTotal)}</b> · Dir Realized <b class="${dirRealized >= 0 ? 'gain' : 'loss'}">${fmtSignedUsd(dirRealized)}</b>`
  );

  const brier = lg.brier_score;
  const brierCount = Number(lg.brier_resolved_count ?? lg.resolved_count ?? 0);
  document.getElementById('predBrierVal').textContent = typeof brier === 'number' ? brier.toFixed(4) : loc('待结算', 'Pending');
  document.getElementById('predResolvedPill').textContent = `${brierCount} ${loc('笔校准', 'brier')}`;
  if (typeof lg.market_baseline_brier === 'number' && typeof brier === 'number') {
    const beat = brier < lg.market_baseline_brier;
    document.getElementById('predBrierSub').innerHTML = loc(
      `市场基线 ${lg.market_baseline_brier.toFixed(4)} · <b class="${beat ? 'gain' : 'loss'}">${beat ? '领先市场' : '待优化'}</b>`,
      `Mkt Base ${lg.market_baseline_brier.toFixed(4)} · <b class="${beat ? 'gain' : 'loss'}">${beat ? 'Beating Market' : 'Lagging'}</b>`
    );
  } else {
    document.getElementById('predBrierSub').textContent = loc('Brier < 0.20 即优于随机，越低越精准', 'Lower Brier = sharper probability calibration');
  }

  const derActionable = Number(der.actionable_count || derRows.filter(r => r.action === 'BET_YES' || r.action === 'BET_NO').length || 0);
  const derClobCount = derRows.filter(r => String(r.book_source || '') === 'CLOB_L2').length;
  const clobCount = (isRouteA && derRows.length > 0) ? derClobCount : Number((scan && scan.clob_l2_count) || 0);
  const effEdgeCount = (isRouteA && _curPredHorizon === 'route_a_events') ? derActionable : Number((scan && scan.actionable_count) || 0);
  document.getElementById('predEdgeCount').textContent = String(effEdgeCount);
  document.getElementById('predMinEdgePill').textContent = isRouteA
    ? loc('走廊 12¢–72¢', '12c–72c Corridor')
    : `Edge >= ${Number((scan && scan.min_edge_pct) || cfg.prediction_min_edge_pct || 6).toFixed(1)}%`;
  document.getElementById('predKellyFoot').textContent = (isRouteA && derRows.length > 0)
    ? loc(
      `Deribit 匹配 ${derRows.length} 场 · CLOB L2 ${derClobCount} 场 · ${Number(cfg.prediction_kelly_fraction || 0.25).toFixed(2)}× 凯利`,
      `Deribit ${derRows.length} mkts · CLOB L2 ${derClobCount} · ${Number(cfg.prediction_kelly_fraction || 0.25).toFixed(2)}x Kelly`
    )
    : loc(
      `CLOB L2 已校验 ${clobCount} 场 · ${Number(cfg.prediction_kelly_fraction || 0.25).toFixed(2)}× 凯利`,
      `CLOB L2 live on ${clobCount} mkts · ${Number(cfg.prediction_kelly_fraction || 0.25).toFixed(2)}x Kelly`
    );

  // 实盘准入进度条（100 笔样本外校准）+ 单日熔断线
  const gatePct = Math.min(100, Math.round((brierCount / 100) * 100));
  const gateValEl = document.getElementById('predGateVal');
  const gateBarEl = document.getElementById('predGateBar');
  if (gateValEl) gateValEl.textContent = loc(`${brierCount} / 100 笔校准`, `${brierCount} / 100 Brier`);
  if (gateBarEl) gateBarEl.style.width = `${gatePct}%`;
  const dailyPnl = Number(auto.daily_pnl_usd || 0);
  const maxStakeDisp = Math.max(1, Number(cfg.prediction_max_stake_usd || 50));
  document.getElementById('predLiveFoot').innerHTML = loc(
    `今日 <b class="${dailyPnl >= 0 ? 'gain' : 'loss'}">${fmtSignedUsd(dailyPnl)}</b> · 熔断 -${Number(cfg.prediction_daily_loss_cap_pct || 15).toFixed(0)}% · 单笔 $${maxStakeDisp.toFixed(0)}`,
    `Today <b class="${dailyPnl >= 0 ? 'gain' : 'loss'}">${fmtSignedUsd(dailyPnl)}</b> · Cap -${Number(cfg.prediction_daily_loss_cap_pct || 15).toFixed(0)}% · $${maxStakeDisp.toFixed(0)}/bet`
  );

  // 3) 盘口主区：默认呈现 Route A 事件预测高清卡片矩阵；切换宏观/全部市场时展示机构校准表
  const meta = document.getElementById('predScanMeta');
  const badge = document.getElementById('predScanBadge');
  const clobBadge = document.getElementById('predClobBadge');
  const matTitle = document.getElementById('predMatrixTitle');
  const matSub = document.getElementById('predMatrixSub');
  const box = document.getElementById('predScanBox');

  if (clobBadge) {
    const ch = (scan && scan.clob_health) || (auto && auto.clob_health) || null;
    const chSt = ch ? String(ch.status || '') : '';
    if (clobCount > 0 || chSt === 'CLOB_ONLINE') {
      clobBadge.className = 'pill pill-gain';
      clobBadge.textContent = loc(`CLOB 实盘在线 · ${clobCount} 场`, `CLOB Live · ${clobCount} mkts`);
    } else if (chSt === 'POLYMARKET_UNREACHABLE') {
      clobBadge.className = 'pill pill-loss';
      clobBadge.textContent = loc('Polymarket 连接受阻 · 已保护停单', 'Polymarket Unreachable · Guarded');
    } else {
      clobBadge.className = 'pill pill-warn';
      clobBadge.textContent = loc('盘口深度暂离线 · 已暂停开仓', 'Book Offline · Guarded');
    }
  }

  const qVal = String(document.getElementById('predSearchInput')?.value || '').trim();
  const useRouteAEvents = (_curPredHorizon === 'route_a_events') && isRouteA;

  if (useRouteAEvents) {
    if (meta) {
      const tsRaw = der.generated_utc || (scan && scan.generated_utc);
      const fullTime = fmtBjTime(tsRaw);
      const shortTime = String(fullTime || '').replace(/^\d{4}-\d{2}-\d{2}\s+/, '').replace(/\s*(?:北京|Beijing|CST)$/, '');
      meta.textContent = `${shortTime || fullTime || '--'} · ${derRows.length} ${loc('场事件', 'events')}`;
      meta.title = `${loc('最后更新 ', 'Updated ')}${fullTime || ''}`;
    }
    if (badge) badge.textContent = `${derActionable} Edge`;
    if (matTitle) matTitle.textContent = loc('Route A 事件预测实时盘口（Deribit 期权曲面）', 'Route A Live Event Markets (Deribit Option Surface)');
    if (matSub) matSub.textContent = loc('绿买 YES / 红买 NO · 圆点为 Deribit 期权曲面校准概率 · 按正 Edge 优先排序', 'Green = YES / Red = NO · Dot marks Deribit calibrated prob · Ranked by Net Edge');
    pqSetHtml(box, _renderRouteAEventCards(ra, _predEventFilter, qVal));
    box.classList.remove('empty');
  } else if (scan && Array.isArray(scan.rows) && scan.rows.length > 0) {
    const settledNote = (Array.isArray(scan.auto_settled) && scan.auto_settled.length > 0)
      ? loc(` · 已自动结算 ${scan.auto_settled.length} 笔`, ` · Settled ${scan.auto_settled.length}`)
      : '';
    if (meta) {
      const fullTime = fmtBjTime(scan.generated_utc);
      const shortTime = String(fullTime || '').replace(/^\d{4}-\d{2}-\d{2}\s+/, '').replace(/\s*(?:北京|Beijing|CST)$/, '');
      meta.textContent = `${shortTime || fullTime} · ${scan.total_scanned} ${loc('场', 'mkts')}${settledNote}`;
      meta.title = `${loc('最后更新 ', 'Updated ')}${fullTime}`;
    }
    if (badge) badge.textContent = `${scan.actionable_count || 0} Edge`;

    const shortRows = scan.rows.filter(r => Boolean(r.is_crypto_short));
    const useArenaCards = !isRouteA && ((scan.horizon === 'crypto_5m15m') || (shortRows.length > 0 && shortRows.length === scan.rows.length));
    let macroRows = scan.rows.filter(r => !r.is_crypto_short);
    if (_predEventFilter === 'edge_only') {
      macroRows = macroRows.filter(r => r.action === 'BET_YES' || r.action === 'BET_NO');
    }

    if (useArenaCards) {
      if (matTitle) matTitle.textContent = loc('5m / 15m 加密涨跌观测盘口', '5m / 15m Crypto Up/Down Arena');
      if (matSub) matSub.textContent = loc('绿买涨 / 红买跌 · 进度条圆点为模型看涨概率', 'Green = UP / Red = DOWN · Dot marks model forecast');
      pqSetHtml(box, _renderCryptoArenaCards(scan.rows));
    } else if (macroRows.length > 0) {
      if (matTitle) matTitle.textContent = loc('宏观与全市场事件预测校准矩阵', 'Macro & Event Prediction Calibration Matrix');
      if (matSub) matSub.textContent = loc('宽屏可读布局 · 点击「论据」展开多空盲测分析与 CLOB 真实深度滑点', 'Click Thesis to inspect blind pro/con arguments and CLOB L2 depth');
      pqSetHtml(box, _renderMacroMatrixTable(macroRows));
    } else {
      if (matTitle) matTitle.textContent = loc('宏观与全市场事件预测校准矩阵', 'Macro & Event Prediction Calibration Matrix');
      if (matSub) matSub.textContent = loc('点击右上角「刷新扫描」拉取最新 Polymarket 宏观/政策慢盘事件', 'Click Refresh Scan to pull latest Polymarket macro & policy events');
      pqSetHtml(box, `<div class="empty">${loc('当前尚未扫描宏观事件，点击「刷新扫描」立即拉取 Polymarket 宏观与政策事件盘口。', 'Macro events not scanned yet. Click Refresh Scan to fetch Polymarket macro & policy events.')}</div>`);
    }
    box.classList.remove('empty');
  }

  // 4) 底部纯粹 3 签账本 + 独立量化引擎工作台 + 实盘门禁体检卡
  renderPredictionLedgerPanel(d);
  renderPredictionEnginePanel(d);
  _renderPredLiveGateSummary(d);
}

function _flashRtChange(el, key, newVal) {
  if (!el || typeof newVal !== 'number' || !Number.isFinite(newVal)) return;
  const prev = _rtPrevNums[key];
  _rtPrevNums[key] = newVal;
  if (typeof prev === 'number' && Math.abs(newVal - prev) > 1e-8) {
    el.classList.remove('rt-flash-up', 'rt-flash-dn');
    void el.offsetWidth;
    el.classList.add(newVal > prev ? 'rt-flash-up' : 'rt-flash-dn');
  }
}

function _updateRealtimeBadge(domain, st) {
  const wsEl = document.getElementById('wsRealtimePill');
  if (!wsEl) return;
  wsEl.style.display = 'inline-flex';
  if (domain === 'crypto') {
    if (st && st.connected) {
      const latStr = typeof st.avg_latency_ms === 'number' ? ` · ${Math.round(st.avg_latency_ms)}ms` : '';
      wsEl.className = 'pill pill-gain';
      wsEl.textContent = loc(`WS 实时流${latStr} · 1s 盯市`, `WS Live${latStr} · 1s Tick`);
    } else {
      wsEl.className = 'pill pill-info';
      wsEl.textContent = loc('WS 实时流连接中 · 1s 盯市', 'WS Connecting · 1s Tick');
    }
    return;
  }
  const srcMap = {
    schwab_live: loc('Schwab 实时', 'Schwab Live'),
    ibkr_live: loc('IBKR 实时', 'IBKR Live'),
    public_us_live: loc('美股实时源', 'US Live Feed'),
  };
  if (st && st.connected) {
    const label = srcMap[st.source] || loc('美股实时流', 'US Live');
    const latStr = typeof st.avg_latency_ms === 'number' ? ` · ${Math.round(st.avg_latency_ms)}ms` : '';
    wsEl.className = 'pill pill-gain';
    wsEl.textContent = `${label}${latStr} · ${loc('1s 盯市', '1s Tick')}`;
  } else {
    wsEl.className = 'pill pill-info';
    wsEl.textContent = loc('美股实时流同步中 · 1s 盯市', 'US Feed Syncing · 1s Tick');
  }
}

function applyCryptoRealtimeMtm(payload) {
  if (!payload || !payload.mtm) return;
  const mtm = payload.mtm;
  _updateRealtimeBadge('crypto', payload.ws_status || null);

  const eqEl = document.getElementById('futEquityVal');
  if (eqEl && typeof mtm.equity_usd === 'number') {
    eqEl.textContent = fmtUsd(mtm.equity_usd);
    _flashRtChange(eqEl, 'c:eq', mtm.equity_usd);
  }
  const upEl = document.getElementById('futUpnlVal');
  if (upEl && typeof mtm.unrealized_pnl_usd === 'number') {
    const up = Number(mtm.unrealized_pnl_usd);
    const ret = Number(mtm.return_pct || 0);
    upEl.textContent = `${fmtSignedUsd(up)} (${ret >= 0 ? '+' : ''}${ret.toFixed(2)}%)`;
    upEl.className = 'kpi-num ' + pnlClass(up !== 0 ? up : ret);
    _flashRtChange(upEl, 'c:upnl', up);
  }

  const posMap = mtm.positions || {};
  for (const sym of Object.keys(posMap)) {
    const p = posMap[sym];
    const notEl = document.querySelector(`[data-rt-cpos-not="${sym}"]`);
    if (notEl) {
      notEl.innerHTML = `${fmtUsd(p.notional_usd)} <span class="muted">(${fmtUsd(p.isolated_margin_usd)})</span>`;
    }
    const pxEl = document.querySelector(`[data-rt-cpos-px="${sym}"]`);
    if (pxEl) {
      pxEl.innerHTML = `${fmtNum(p.entry_price, 4)} / <b>${fmtNum(p.mark_price, 4)}</b>`;
      _flashRtChange(pxEl, `c:pospx:${sym}`, Number(p.mark_price));
    }
    const pnlEl = document.querySelector(`[data-rt-cpos-pnl="${sym}"]`);
    if (pnlEl) {
      const up = Number(p.unrealized_pnl_usd || 0);
      const roe = Number(p.roe_pct || 0);
      const mfeMae = (typeof p.mfe_r === 'number')
        ? `<div class="muted" style="font-size:10.5px;">MFE ${p.mfe_r.toFixed(2)}R / MAE ${Number(p.mae_r || 0).toFixed(2)}R</div>`
        : '';
      pnlEl.className = 'num ' + pnlClass(up);
      pnlEl.innerHTML = `${fmtSignedUsd(up)} (${roe >= 0 ? '+' : ''}${roe.toFixed(1)}%)${mfeMae}`;
      _flashRtChange(pnlEl, `c:pospnl:${sym}`, up);
    }
  }

  const marks = mtm.marks || {};
  for (const sym of Object.keys(marks)) {
    const m = marks[sym];
    const cell = document.querySelector(`[data-rt-cmark="${sym}"]`);
    if (cell && typeof m.mark_price === 'number') {
      cell.innerHTML = `$${fmtNum(m.mark_price, 4)} <span class="muted" style="font-size:11px;">${Number(m.basis_bps || 0).toFixed(1)}bp</span>`;
      _flashRtChange(cell, `c:mark:${sym}`, Number(m.mark_price));
    }
  }

  // 同步更新本地缓存，避免切换语言/重绘时回退到旧值
  if (_cryptoOmniCache && _cryptoOmniCache.alpha_x) {
    _cryptoOmniCache.alpha_x.equity_usd = mtm.equity_usd;
    _cryptoOmniCache.alpha_x.unrealized_pnl_usd = mtm.unrealized_pnl_usd;
    if (_cryptoOmniCache.alpha_x.positions) {
      for (const sym of Object.keys(posMap)) {
        if (_cryptoOmniCache.alpha_x.positions[sym]) {
          Object.assign(_cryptoOmniCache.alpha_x.positions[sym], posMap[sym]);
        }
      }
    }
  }
  if (typeof renderGlobalFooter === 'function' && _lastData) {
    renderGlobalFooter(_lastData);
  }
}

function applyTradfiRealtimeMtm(payload) {
  if (!payload || !payload.mtm) return;
  const mtm = payload.mtm;
  _updateRealtimeBadge('tradfi', payload.feed_status || null);
  if (typeof renderUsIndicesFromMtm === 'function') {
    renderUsIndicesFromMtm(mtm, payload.feed_status || null);
  }

  const hasLivePos = Array.isArray(mtm.updated_positions) && mtm.updated_positions.length > 0;
  if (hasLivePos) {
    const eqEl = document.getElementById('equityVal');
    if (eqEl && typeof mtm.equity_usd === 'number' && mtm.equity_usd > 0) {
      eqEl.textContent = fmtUsd(mtm.equity_usd);
      _flashRtChange(eqEl, 't:eq', mtm.equity_usd);
    }
    const dEl = document.getElementById('dailyPnlVal');
    if (dEl && typeof mtm.daily_pnl_usd === 'number') {
      dEl.textContent = fmtSignedUsd(mtm.daily_pnl_usd);
      dEl.className = 'kpi-num ' + pnlClass(mtm.daily_pnl_usd);
      _flashRtChange(dEl, 't:dpnl', mtm.daily_pnl_usd);
    }
    if (mtm.total_cost_usd > 0) {
      const pOpenEl = document.getElementById('paperOpenPnlVal');
      const pPctPill = document.getElementById('paperOpenPctPill');
      const pOpenSub = document.getElementById('paperOpenSub');
      if (pOpenEl) {
        pOpenEl.textContent = fmtSignedUsd(mtm.open_pnl_usd);
        pOpenEl.className = 'kpi-num ' + pnlClass(mtm.open_pnl_usd);
        _flashRtChange(pOpenEl, 't:openpnl', mtm.open_pnl_usd);
      }
      if (pPctPill) {
        pPctPill.textContent = `${mtm.open_pnl_pct >= 0 ? '+' : ''}${Number(mtm.open_pnl_pct).toFixed(2)}%`;
        pPctPill.className = 'pill ' + (mtm.open_pnl_usd >= 0 ? 'pill-gain' : 'pill-loss');
      }
      if (pOpenSub) {
        pOpenSub.textContent = loc(
          `持仓总成本 ${fmtUsd(mtm.total_cost_usd)} · 市值 ${fmtUsd(mtm.total_mv_usd)}`,
          `Cost ${fmtUsd(mtm.total_cost_usd)} · MV ${fmtUsd(mtm.total_mv_usd)}`
        );
      }
    }
  }

  const posMap = mtm.positions || {};
  for (const sym of Object.keys(posMap)) {
    const p = posMap[sym];
    const pxEl = document.querySelector(`[data-rt-tpos-px="${sym}"]`);
    if (pxEl && p.last_price > 0) {
      pxEl.innerHTML = `<b>$${Number(p.last_price).toFixed(2)}</b> <span class="muted">/ $${Number(p.avg_price || 0).toFixed(2)}</span>`;
      _flashRtChange(pxEl, `t:pospx:${sym}`, Number(p.last_price));
    }
    const mvEl = document.querySelector(`[data-rt-tpos-mv="${sym}"]`);
    if (mvEl && p.market_value > 0) {
      mvEl.textContent = '$' + Number(p.market_value).toFixed(2);
    }
    const pnlEl = document.querySelector(`[data-rt-tpos-pnl="${sym}"]`);
    if (pnlEl && p.market_value > 0) {
      const diff = Number(p.open_pnl_usd || 0);
      const pct = Number(p.open_pnl_pct || 0);
      pnlEl.className = 'num ' + pnlClass(diff);
      pnlEl.textContent = `${fmtSignedUsd(diff)} (${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%)`;
      _flashRtChange(pnlEl, `t:pospnl:${sym}`, diff);
    }
  }
}

let _lastTopbarSyncMs = 0;

function updateTopbarSyncTime(isoStr, safePaused = false) {
  const stamp = document.getElementById('updatedAt');
  if (!stamp || !isoStr) return;
  const dt = new Date(isoStr);
  const ms = dt.getTime();
  if (!Number.isNaN(ms)) {
    if (ms < _lastTopbarSyncMs) return;
    _lastTopbarSyncMs = ms;
  }
  stamp.textContent = _formatTopbarSyncText(isoStr) + (safePaused ? loc(' · 连续异常已暂停', ' · Safe-Paused') : '');
}

function _formatTopbarSyncText(isoStr) {
  const dt = new Date(isoStr);
  if (Number.isNaN(dt.getTime())) {
    return `${fmtBjTime(isoStr)}`;
  }
  const tz = (typeof _curTz === 'string' && _curTz) ? _curTz : 'Asia/Shanghai';
  let formatted = '';
  try {
    const parts = new Intl.DateTimeFormat('en-CA', {
      timeZone: tz,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    }).formatToParts(dt);
    const get = t => (parts.find(p => p.type === t) || {}).value || '00';
    const hh = get('hour') === '24' ? '00' : get('hour');
    formatted = `${get('year')}-${get('month')}-${get('day')} ${hh}:${get('minute')}:${get('second')}`;
  } catch (_) {
    const pad = n => String(n).padStart(2, '0');
    const bj = new Date(dt.getTime() + 8 * 3600 * 1000);
    formatted = `${bj.getUTCFullYear()}-${pad(bj.getUTCMonth() + 1)}-${pad(bj.getUTCDate())} ${pad(bj.getUTCHours())}:${pad(bj.getUTCMinutes())}:${pad(bj.getUTCSeconds())}`;
  }
  const tzTag = tz === 'America/New_York'
    ? loc('美东', 'ET')
    : (tz === 'UTC' ? 'UTC' : 'Beijing');
  return `${formatted} ${tzTag}`;
}

async function pollRealtimeMtm() {
  if (_mtmInFlight) return;
  if (typeof document !== 'undefined' && document.hidden) return;
  const domain = _activeDomain === 'crypto' ? 'crypto' : 'tradfi';
  const venue = _activeVenueId || (_lastData && _lastData.system && _lastData.system.venue) || _selectedVenue || 'binance';
  const pool = _curCryptoPool || 'crypto_major';
  const klineSym = (typeof window.getActiveKlineSymbol === 'function')
    ? String(window.getActiveKlineSymbol(domain === 'crypto' ? 'crypto' : 'tradfi') || '')
    : '';
  _mtmInFlight = true;
  try {
    const kParam = klineSym ? `&kline_sym=${encodeURIComponent(klineSym)}` : '';
    const url = `/api/realtime/mtm?domain=${encodeURIComponent(domain)}&venue=${encodeURIComponent(venue)}&pool=${encodeURIComponent(pool)}${kParam}`;
    const res = await fetch(url, { cache: 'no-store' });
    if (!res.ok) return;
    const data = await readJsonSafe(res);
    if (!data || !data.ok) return;
    if (data.domain === 'crypto') {
      applyCryptoRealtimeMtm(data);
      if (typeof window.updateCryptoKlineLiveTick === 'function') {
        const ticksOut = {};
        const qm = data.quotes || {};
        for (const k of Object.keys(qm)) {
          const qp = Number((qm[k] && qm[k].price) || 0);
          if (qp > 0) ticksOut[k] = { mark_price: qp, ts_ms: Number(qm[k].ts_ms || 0) };
        }
        if (data.mtm) {
          const pm = data.mtm.positions || {};
          for (const k of Object.keys(pm)) {
            if (pm[k] && Number(pm[k].mark_price) > 0) ticksOut[k] = { mark_price: Number(pm[k].mark_price) };
          }
          const rm = data.mtm.rows || data.mtm.scan_prices || {};
          for (const k of Object.keys(rm)) {
            const mp = Number((rm[k] && (rm[k].mark_price || rm[k].price)) || rm[k] || 0);
            if (mp > 0 && !ticksOut[k]) ticksOut[k] = { mark_price: mp };
          }
          if (typeof window.syncKlineContextFromDashboard === 'function') {
            window.syncKlineContextFromDashboard({ cryptoVenue: data.venue, cryptoPositions: Object.keys(pm) });
          }
        }
        window.updateCryptoKlineLiveTick(ticksOut);
      }
    } else {
      applyTradfiRealtimeMtm(data);
      if (typeof window.updateTradfiKlineLiveTick === 'function') {
        const tOut = {};
        const qm = data.quotes || {};
        for (const k of Object.keys(qm)) {
          const qp = Number((qm[k] && qm[k].price) || 0);
          if (qp > 0) tOut[k] = { last: qp, ts_ms: Number(qm[k].ts_ms || 0) };
        }
        if (data.mtm) {
          const pm = data.mtm.positions || {};
          for (const k of Object.keys(pm)) {
            if (pm[k] && Number(pm[k].last_price) > 0) tOut[k] = { last: Number(pm[k].last_price) };
          }
          if (typeof window.syncKlineContextFromDashboard === 'function') {
            window.syncKlineContextFromDashboard({ tradfiVenue: data.venue, tradfiPositions: Object.keys(pm) });
          }
        }
        window.updateTradfiKlineLiveTick(tOut);
      }
    }
    if (data.server_utc) {
      const paused = Boolean(_lastData && _lastData.status && _lastData.status.safe_paused);
      updateTopbarSyncTime(data.server_utc, paused);
    }
  } catch (_) {} finally {
    _mtmInFlight = false;
  }
}

function startRealtimeMtmLoop() {
  if (_mtmPollTimer) clearInterval(_mtmPollTimer);
  _mtmPollTimer = setInterval(pollRealtimeMtm, 1000);
  if (typeof document !== 'undefined' && document.addEventListener) {
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) pollRealtimeMtm();
    });
  }
}

let _survivalLastData = null;

function syncCoreBarsVisibility() {
  let hidden = false;
  try {
    hidden = localStorage.getItem('pq-hide-core-bars') === '1';
  } catch (_) {}
  document.documentElement.dataset.hideCoreBars = hidden ? '1' : '0';
  const cb = document.getElementById('cfgShowCoreBars');
  if (cb) cb.checked = !hidden;
}

function setCoreBarsHidden(hidden) {
  const flag = Boolean(hidden);
  try {
    localStorage.setItem('pq-hide-core-bars', flag ? '1' : '0');
  } catch (_) {}
  syncCoreBarsVisibility();
}

function _syncSurvivalCollapseUi() {
  const card = document.getElementById('survivalDisciplineCard');
  const btn = document.getElementById('survivalToggleBtn');
  if (!card) return;
  let collapsed = true;
  try {
    const saved = localStorage.getItem('pq-survival-collapsed');
    if (saved !== null) collapsed = saved === '1';
  } catch (_) {}
  card.classList.toggle('collapsed', collapsed);
  if (btn) {
    btn.textContent = collapsed ? loc('展开', 'Expand') : loc('收起', 'Collapse');
  }
}

syncCoreBarsVisibility();

function toggleSurvivalCard() {
  const card = document.getElementById('survivalDisciplineCard');
  if (!card) return;
  const next = !card.classList.contains('collapsed');
  try {
    localStorage.setItem('pq-survival-collapsed', next ? '1' : '0');
  } catch (_) {}
  _syncSurvivalCollapseUi();
  if (!next) {
    const body = document.getElementById('survivalDisciplineBody');
    const rep = _survivalLastData || (typeof _lastData !== 'undefined' && _lastData && _lastData.survival_discipline) || null;
    if (body && !body.innerHTML.trim() && rep) {
      renderSurvivalDisciplineCard(rep);
    }
  }
}

async function setSurvivalObservation(action, days = 14) {
  try {
    const { res, data } = await postJsonApi('/api/survival/observation', { action, days });
    if (res.ok && data && data.ok && data.survival_discipline) {
      renderSurvivalDisciplineCard(data.survival_discipline);
      if (typeof pushNotification === 'function') {
        pushNotification({
          category: 'system',
          level: 'ok',
          title: action === 'clear'
            ? loc('已结束静默观察期', 'Observation Window Cleared')
            : loc(`已开启 ${days} 天前向静默观察期`, `${days}-Day Forward Observation Started`),
          body: action === 'clear'
            ? loc('已清除前向静默观察计时器。', 'Cleared voluntary forward observation timer.')
            : loc('买完等待、克制手痒，让真实样本外时间验证策略质量。', 'Hold off tinkering and let real out-of-sample time verify the strategy.'),
          source: 'Survival',
        });
      }
    }
  } catch (_) {}
}

function renderSurvivalDisciplineCard(rep) {
  if (!rep || typeof rep !== 'object') return;
  _survivalLastData = rep;
  _syncSurvivalCollapseUi();

  const score = Number(rep.room_for_error_score ?? 0);
  const grade = String(rep.survival_grade || 'BALANCED');
  const pill = document.getElementById('survivalScorePill');
  if (pill) {
    pill.textContent = `${score} / 100 · ${grade === 'FORTRESS' ? loc('稳健容错', 'Fortress') : (grade === 'BALANCED' ? loc('平衡容错', 'Balanced') : loc('高危偏脆', 'Fragile'))}`;
    pill.className = `pill ${grade === 'FORTRESS' ? 'pill-gain' : (grade === 'BALANCED' ? 'pill-info' : 'pill-warn')}`;
  }
  const headTxt = document.getElementById('survivalHeadlineText');
  if (headTxt) {
    headTxt.textContent = loc(rep.headline_cn || '', rep.headline_en || '');
  }

  const body = document.getElementById('survivalDisciplineBody');
  if (!body) return;
  const bb = rep.barbell || {};
  const fr = rep.friction_audit || {};
  const bm = rep.do_nothing_benchmark || {};
  const obs = rep.observation_window || {};
  const corePct = Math.max(0, Math.min(100, Number(bb.core_share_pct ?? 100)));
  const satPct = Math.max(0, Math.min(100, Number(bb.satellite_share_pct ?? 0)));
  const floorPct = Number(rep.survival_floor_pct ?? corePct);

  const bmAlpha = bm.alpha_vs_do_nothing_pct;
  const bmAlphaStr = (typeof bmAlpha === 'number' && Number.isFinite(bmAlpha))
    ? `${bmAlpha >= 0 ? '+' : ''}${bmAlpha.toFixed(2)}%`
    : loc('样本积累中', 'Collecting');
  const bmAlphaCls = (typeof bmAlpha === 'number' && Number.isFinite(bmAlpha))
    ? (bmAlpha >= 0 ? 'gain' : 'loss')
    : '';

  const obsHtml = obs.active
    ? `<div class="survival-kv"><span>${loc('已静默前向运行', 'Silent Forward Run')}</span><b>${Number(obs.elapsed_days || 0).toFixed(1)} / ${Number(obs.target_days || 14)} ${loc('天', 'd')}</b></div>
       <div class="prog" style="margin:6px 0 4px;"><i style="width:${Math.min(100, Number(obs.progress_pct || 0))}%"></i></div>
       <div class="survival-kv"><span>${loc('距复盘解封剩余', 'Remaining')}</span><b>${Number(obs.remaining_days || 0).toFixed(1)} ${loc('天', 'd')}</b></div>
       <div class="survival-obs-actions">
         <button type="button" class="btn btn-ghost" onclick="setSurvivalObservation('clear')">${loc('结束观察期', 'End Window')}</button>
       </div>`
    : `<div class="survival-kv"><span>${loc('前向静默状态', 'Status')}</span><b>${loc('未开启（易手痒改参）', 'Not Active')}</b></div>
       <div class="survival-kv"><span>${loc('行为铁律', 'Rule')}</span><b>${loc('买完等待 · 样本>=30再评', 'Wait · Judge >=30 fills')}</b></div>
       <div class="survival-obs-actions">
         <button type="button" class="btn btn-ghost" onclick="setSurvivalObservation('start', 7)">${loc('开启 7 天静默观察', 'Start 7d Lock')}</button>
         <button type="button" class="btn btn-ghost" onclick="setSurvivalObservation('start', 14)">${loc('开启 14 天静默观察', 'Start 14d Lock')}</button>
       </div>`;

  const html = `<div class="survival-grid">
    <div class="survival-col">
      <div class="survival-col-head">
        <span>${loc('杠铃资金隔离（核心复利 vs 实验沙盒）', 'Barbell Isolation (Core vs Satellite)')}</span>
        <span class="pill pill-info">${loc('归零存活底线', 'Survival Floor')} ${floorPct.toFixed(1)}%</span>
      </div>
      <div class="survival-barbell-track">
        <div class="survival-barbell-core" style="width:${corePct}%"></div>
        <div class="survival-barbell-sat" style="width:${satPct}%"></div>
      </div>
      <div class="survival-kv"><span>${loc('核心零杠杆层 (美股)', 'Core Unlevered (US)')}</span><b>$${Number(bb.core_equity_usd || 0).toLocaleString()} (${corePct.toFixed(1)}%)</b></div>
      <div class="survival-kv"><span>${loc('实验沙盒层 (合约+预测)', 'Satellite (Perp+Pred)')}</span><b>$${Number(bb.satellite_pool_usd || 0).toLocaleString()} (${satPct.toFixed(1)}%) · ${Number(bb.active_leverage || 1)}x</b></div>
    </div>

    <div class="survival-col">
      <div class="survival-col-head">
        <span>${loc('摩擦税与「买完断网」基准对照', 'Friction Tax vs Do-Nothing Benchmark')}</span>
        <span class="pill ${fr.sample_sufficient ? 'pill-gain' : 'pill-mute'}">${Number(fr.total_trades || 0)} ${loc('笔样本', 'fills')}</span>
      </div>
      <div class="survival-kv"><span>${loc('累计估算摩擦税', 'Est. Friction Cost')}</span><b>$${Number(fr.estimated_friction_usd || 0).toFixed(2)}</b></div>
      <div class="survival-kv"><span>${loc('相对买完持有基准', 'vs Buy & Hold')} (${escapeHtml(bm.benchmark_symbol || 'QQQ')})</span><b class="${bmAlphaCls}">${bmAlphaStr}</b></div>
      <div class="survival-kv"><span>${loc('慢盘官方 LP 活跃场次', 'Slow-Event LP Markets')}</span><b>${Number(bb.slow_lp_active_markets || 0)} ${loc('场 (0% 费率)', 'mkts (0% fee)')}</b></div>
    </div>

    <div class="survival-col">
      <div class="survival-col-head">
        <span>${loc('反手痒前向静默观察期', 'Anti-Tinkering Forward Window')}</span>
        <span class="pill ${obs.active ? 'pill-gain' : 'pill-mute'}">${obs.active ? loc('观察中', 'Active') : loc('待开启', 'Idle')}</span>
      </div>
      ${obsHtml}
    </div>
  </div>`;
  pqSetHtml(body, html);
}

initTheme();
initUiMode();
initLanguage();
refresh();
resetPollTimer(5);
startRealtimeMtmLoop();
