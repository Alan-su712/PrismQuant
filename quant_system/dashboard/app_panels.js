/* PrismQuant Dashboard — Settings Studio, Frontier Lab 1.0, Kernels, PrismVault Security, Prediction & Boot */
function switchSettingsTab(tab) {
  pqSelectCloseAll();
  const effTab = tab === 'updates' ? 'about' : tab;
  document.querySelectorAll('#drawerTabs .snav-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === effTab));
  ['general', 'venue', 'llm', 'strategy', 'manifold', 'risk', 'crypto-ops', 'alerts', 'engine', 'agent-hub', 'developer', 'lab', 'security-vault', 'manuals', 'about'].forEach(tId => {
    const p = document.getElementById('pane-' + tId);
    if (p) p.classList.toggle('active', tId === effTab);
  });
  if (effTab === 'security-vault') {
    renderSecurityVaultPane(_lastSecurityStatus || (_lastData && _lastData.system) || {});
    loadSecurityVaultStatus();
  } else if (effTab === 'manuals') {
    loadProjectManuals();
  } else if (effTab === 'agent-hub') {
    loadAgentHubOverview(false);
  } else if (effTab === 'about') {
    refreshGithubUpdateStatus();
  }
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

async function openSettingsDrawer(tab = 'general') {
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
    else if (document.getElementById('autopilotModalBackdrop')?.classList.contains('open')) closeAutopilotModal();
    else if (document.querySelector('.pq-select.open')) pqSelectCloseAll();
    else if (document.getElementById('liveManualBackdrop')?.classList.contains('open')) closeLiveManualModal();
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
    document.getElementById('cfgPredMinEdge').value = Number(cfg.prediction_min_edge_pct ?? 6);
    document.getElementById('cfgPredKelly').value = Number(cfg.prediction_kelly_fraction ?? 0.25);
  }

  // 流形与自进化
  const so = cfg.strategy_overrides || {};
  const ro = cfg.risk_overrides || {};
  pqSelectInit('pqExpMode', [
    { value: 'csevo', label: loc('csevo — 三宇宙反事实自进化', 'csevo — 3-Track Counterfactual Ensemble'), badge: loc('默认', 'Default'), badgeClass: 'pill-info' },
    { value: 'wdro', label: loc('wdro — 拓扑鲁棒 WDRO 凸优化', 'wdro — Robust WDRO Convex Optimizer') },
    { value: 'sym_evo', label: loc('sym_evo — 纯符号遗传演化', 'sym_evo — Symbolic Genetic Evolution') },
    { value: 'off', label: loc('off — 回退基础规则基线引擎', 'off — Baseline Rule Engine') },
  ], so.experimental_mode || 'csevo');
  document.getElementById('cfgCalmBullLev').value = Number(so.calm_bull_leverage ?? 1.35);
  document.getElementById('cfgCalmVixMax').value = Number(so.calm_bull_vix_max ?? 22.0);
  document.getElementById('cfgVixBackTh').value = Number(so.vix_backwardation_th ?? 1.06);
  document.getElementById('cfgVixBackMult').value = Number(so.vix_backwardation_mult ?? 0.78);
  document.getElementById('cfgHardStopMin').value = Number(so.hard_stop_min_pct ?? 0.045);
  document.getElementById('cfgHardStopMax').value = Number(so.hard_stop_max_pct ?? 0.085);
  document.getElementById('cfgTrailGain').value = Number(so.trail_activate_gain ?? 0.06);
  document.getElementById('cfgScorePower').value = Number(so.score_power ?? 2.0);
  document.getElementById('cfgSymTstat').value = Number(so.sym_evo_min_t_stat ?? 1.6);
  document.getElementById('cfgSymSteps').value = Number(so.sym_evo_min_nursery_steps ?? 25);
  document.getElementById('cfgWdroScale').value = Number(so.wdro_radius_scale ?? 1.0);
  document.getElementById('cfgHawkesDamp').value = Number(so.hawkes_damping_strength ?? 1.0);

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

  const eBs = document.getElementById('cfgExpBlackSwan');
  if (eBs) eBs.checked = (cfg.exp_black_swan_enabled !== false);
  const eGex = document.getElementById('cfgExpGexRnd');
  if (eGex) eGex.checked = (cfg.exp_gex_rnd_enabled !== false);
  const eDeb = document.getElementById('cfgExpIcDebate');
  if (eDeb) eDeb.checked = Boolean(cfg.exp_ic_debate_enabled);
  const eRmt = document.getElementById('cfgExpRmtFisher');
  if (eRmt) eRmt.checked = (cfg.exp_rmt_fisher_rao_enabled !== false);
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

async function saveGeneralSettings() {
  const pollVal = Number(pqSelectGetValue('pqPoll', '5'));
  const compact = Boolean(document.getElementById('cfgCompactTables')?.checked);
  const tzVal = pqSelectGetValue('pqTz', 'Asia/Shanghai');
  _curTz = tzVal;
  try { localStorage.setItem('pq-tz', tzVal); } catch (_) {}
  document.documentElement.setAttribute('data-compact', compact ? '1' : '0');
  resetPollTimer(pollVal);
  try {
    const { res, data } = await postJsonApi('/api/settings', {
      config: {
        language: pqSelectGetValue('pqLang', _curLang),
        theme_pref: pqSelectGetValue('pqTheme', 'light'),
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
  box.innerHTML = list.map(s => {
    const isAct = s.name === active;
    let gatePill = `<span class="pill pill-gain">${loc('允许实盘', 'Live-Eligible')}</span>`;
    if (s.paper_only) {
      gatePill = unlockAll
        ? `<span class="pill pill-gain">${loc('已解锁实盘', 'Live Unlocked')}</span>`
        : `<span class="pill pill-warn">${loc('可解锁实盘', 'Unlockable Live')}</span>`;
    }
    const descTxt = isNonZhLang()
      ? (STRATEGY_NAMES_EN[s.name] || s.name)
      : (_curLang === 'zh-TW' ? toZhTW(s.label_cn) : s.label_cn);
    const kind = String(s.asset_kind || 'etf_basket');
    let kindPill = `<span class="pill pill-mute">${loc('ETF 篮子（自带分散）', 'ETF Basket')}</span>`;
    if (kind === 'broad_equities') {
      kindPill = `<span class="pill pill-turbo">${loc('机构宽基分散 (~2%/股)', 'Broad 50 · ~2%/stock')}</span>`;
    } else if (kind === 'single_stock') {
      kindPill = `<span class="pill pill-info">${loc('个股策略（可自由扩槽）', 'Single Stocks · Custom Slots')}</span>`;
    }
    const metaTxt = loc(
      `默认槽位 ${s.max_positions} · 单票上限 ${Math.round(s.max_position_pct * 100)}% · 硬止损 ${(s.intraday_stop_loss_pct * 100).toFixed(1)}% · 标的池 ${s.universe_size} 只`,
      `Default Slots ${s.max_positions} · Max Pos ${Math.round(s.max_position_pct * 100)}% · Stop ${(s.intraday_stop_loss_pct * 100).toFixed(1)}% · ${s.universe_size} symbols`
    );
    return `<div class="strat-card ${isAct ? 'active' : ''}">
      <div>
        <div style="font-weight:700;font-size:12.5px;color:var(--ink)">${escapeHtml(s.name)} ${gatePill} ${kindPill} <span class="pill pill-info">${escapeHtml(s.research_id)}</span></div>
        <div style="font-size:11.8px;color:var(--ink-2);margin-top:2px">${escapeHtml(descTxt)}</div>
        <div class="strat-meta">${metaTxt}</div>
      </div>
      <button type="button" class="btn ${isAct ? 'btn-primary' : ''}" style="flex-shrink:0;font-size:11.5px;padding:4px 10px" onclick="activateStrategy('${escapeHtml(s.name)}')">${isAct ? loc('已启用', 'Active') : loc('切换启用', 'Activate')}</button>
    </div>`;
  }).join('');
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
    loadLabOverview();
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
      strategy_overrides: {
        experimental_mode: pqSelectGetValue('pqExpMode', 'csevo'),
        calm_bull_leverage: Number(document.getElementById('cfgCalmBullLev').value || 1.35),
        calm_bull_vix_max: Number(document.getElementById('cfgCalmVixMax').value || 22),
        vix_backwardation_th: Number(document.getElementById('cfgVixBackTh').value || 1.06),
        vix_backwardation_mult: Number(document.getElementById('cfgVixBackMult').value || 0.78),
        hard_stop_min_pct: Number(document.getElementById('cfgHardStopMin').value || 0.045),
        hard_stop_max_pct: Number(document.getElementById('cfgHardStopMax').value || 0.085),
        trail_activate_gain: Number(document.getElementById('cfgTrailGain').value || 0.06),
        score_power: Number(document.getElementById('cfgScorePower').value || 2.0),
        sym_evo_min_t_stat: Number(document.getElementById('cfgSymTstat').value || 1.6),
        sym_evo_min_nursery_steps: Number(document.getElementById('cfgSymSteps').value || 25),
        wdro_radius_scale: Number(document.getElementById('cfgWdroScale').value || 1.0),
        hawkes_damping_strength: Number(document.getElementById('cfgHawkesDamp').value || 1.0),
      },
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
    const msg = loc('开发者模型与模拟盘风控参数已保存（实盘硬红线保持锁死）。', 'Developer manifold & paper risk parameters saved (live hard gates locked).');
    setFeedback('manifoldFeedback', true, msg);
    setFeedback('tuningFeedback', true, msg);
  } catch (err) {
    setFeedback('manifoldFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
    setFeedback('tuningFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

async function resetDeveloperTuning() {
  try {
    const { res, data } = await postJsonApi('/api/settings', { reset_overrides: true });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('重置失败', 'Reset failed'));
    populateSettingsDrawer(data.settings);
    const msg = loc('所有开发者模型与风控调参已恢复出厂默认。', 'All developer tuning overrides reset to factory defaults.');
    setFeedback('manifoldFeedback', true, msg);
    setFeedback('tuningFeedback', true, msg);
  } catch (err) {
    setFeedback('manifoldFeedback', false, loc('重置失败：', 'Reset failed: ') + err.message);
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
    setFeedback('llmFeedback', true, loc('AI 模型网关与超参已保存（密钥已安全加密落盘）。', 'AI gateway & inference settings saved cleanly (key DPAPI-encrypted).'));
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

async function saveCryptoOpsSettings() {
  const levVal = Math.max(1, Math.min(125, Math.round(Number(document.getElementById('cfgFuturesLev').value || 3))));
  const payload = {
    config: {
      crypto_risk_profile: pqSelectGetValue('pqCryptoRiskProfile', 'standard'),
      crypto_paper_capital_usd: Number(document.getElementById('cfgCryptoPaperCap').value || 10000),
      futures_live_capital_cap_usd: Number(document.getElementById('cfgFuturesLiveCap').value || 100),
      futures_leverage: levVal,
      futures_allow_high_leverage_sandbox: levVal > 10,
      futures_max_risk_per_trade_pct: Number(document.getElementById('cfgFuturesRiskPct').value || 1.5),
      crypto_maker_only_entry: Boolean(document.getElementById('cfgCryptoMakerOnly').checked),
      crypto_ws_fast_mode: Boolean(document.getElementById('cfgCryptoWsFast')?.checked ?? true),
      crypto_breakeven_r: Number(document.getElementById('cfgCryptoBeR').value || 1.65),
      crypto_trailing_atr_mult: Number(document.getElementById('cfgCryptoTrailAtr').value || 1.8),
      prediction_min_edge_pct: Number(document.getElementById('cfgPredMinEdge').value || 6),
      prediction_kelly_fraction: Number(document.getElementById('cfgPredKelly').value || 0.25),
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
    if (_labState.loaded) renderLabAll();
  }, 120);
});

/* ==================== V5 Experimental Frontier Lab Cockpit ==================== */
const _labState = {
  loaded: false,
  activeTab: 'stress',
  scenarios: [],
  availableSymbols: ['SPY', 'QQQ', 'NVDA', 'AVGO', 'MU', 'MSFT'],
  stress: null,
  gex: null,
  debate: null,
  rmt: null,
  overfit: null,
  pfEval: null,
  pfEvolve: null,
  debateLangSyncing: false,
};

function _labChartWidth(chartEl) {
  if (chartEl && chartEl.clientWidth > 320) return Math.max(560, chartEl.clientWidth - 34);
  const card = document.getElementById('frontierLabCard');
  if (card && card.clientWidth > 320) return Math.max(560, card.clientWidth - 68);
  return 1080;
}

function _niceTicks(minV, maxV, count = 4) {
  const span = Math.max(1e-6, maxV - minV);
  const rough = span / Math.max(1, count);
  const mag = Math.pow(10, Math.floor(Math.log10(rough)));
  const residual = rough / mag;
  const niceMult = residual <= 1.2 ? 1 : (residual <= 2.2 ? 2 : (residual <= 5.2 ? 5 : 10));
  const step = niceMult * mag;
  const lo = Math.floor(minV / step) * step;
  const hi = Math.ceil(maxV / step) * step;
  const ticks = [];
  for (let v = lo; v <= hi + step * 1e-6; v += step) {
    ticks.push(Number(v.toFixed(6)));
  }
  return { lo, hi, step, ticks };
}

function _labDebateNeedsLangSync(db) {
  if (!db) return false;
  if (db.engine_mode === 'llm_live_debate') return false;
  const txt = `${(db.bull_thesis || []).join(' ')} ${(db.bear_thesis || []).join(' ')} ${db.cro_ruling || ''}`;
  const hasCjk = /[\u4e00-\u9fff]/.test(txt);
  if (isNonZhLang() && hasCjk) return true;
  if (!isNonZhLang() && !hasCjk) return true;
  return false;
}

async function ensureLabDebateLanguage() {
  if (_labState.debateLangSyncing || !_labDebateNeedsLangSync(_labState.debate)) return;
  _labState.debateLangSyncing = true;
  try {
    const sym = (_labState.debate && _labState.debate.symbol) || 'NVDA';
    const { res, data } = await postJsonApi('/api/lab/debate', { symbol: sym, mode: 'heuristic', lang: _curLang });
    if (res.ok && data && data.debate) {
      _labState.debate = data.debate;
      renderLabDebate(data.debate);
    }
  } catch (_) {} finally {
    _labState.debateLangSyncing = false;
  }
}

function switchLabTab(tab) {
  _labState.activeTab = tab;
  document.querySelectorAll('#labViewTabs button').forEach(b => {
    b.classList.toggle('active', b.dataset.labtab === tab);
  });
  const map = {
    stress: 'labSubStress',
    gex: 'labSubGex',
    debate: 'labSubDebate',
    rmt: 'labSubRmt',
    overfit: 'labSubOverfit',
    prismflow: 'labSubPrismflow',
    hypotheses: 'labSubHypotheses',
  };
  Object.entries(map).forEach(([k, id]) => {
    const el = document.getElementById(id);
    if (el) el.classList.toggle('active', k === tab);
  });
  if (tab === 'prismflow' && !_labState.pfEval) {
    runPrismFlowEval();
  } else if (tab === 'hypotheses') {
    loadHypothesisRegistry('tradfi', true);
  }
  if (_labState.loaded || _labState.pfEval || _labState.pfEvolve) {
    requestAnimationFrame(() => renderLabAll());
  }
}

async function saveLabSettings() {
  const payload = {
    config: {
      exp_black_swan_enabled: Boolean(document.getElementById('cfgExpBlackSwan')?.checked),
      exp_gex_rnd_enabled: Boolean(document.getElementById('cfgExpGexRnd')?.checked),
      exp_ic_debate_enabled: Boolean(document.getElementById('cfgExpIcDebate')?.checked),
      exp_rmt_fisher_rao_enabled: Boolean(document.getElementById('cfgExpRmtFisher')?.checked),
    },
  };
  try {
    const { res, data } = await postJsonApi('/api/settings', payload);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    populateSettingsDrawer(data.settings);
    setFeedback('labCfgFeedback', true, loc('实验室开关已自动保存生效。', 'Lab switch saved automatically.'));
    loadLabOverview();
  } catch (err) {
    setFeedback('labCfgFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

function jumpToFrontierLab() {
  const curMode = document.documentElement.getAttribute('data-ui-mode') || 'dev';
  if (curMode !== 'dev') setUiMode('dev', true);
  closeSettingsDrawer();
  setTimeout(() => {
    const card = document.getElementById('frontierLabCard');
    if (card) card.scrollIntoView({ behavior: 'smooth', block: 'start' });
    if (!_labState.loaded) loadLabOverview();
  }, 80);
}

function toLocaleZh(str) {
  if (_curLang === 'zh-TW') return toZhTW(String(str || ''));
  return String(str || '');
}

function syncLabSelects() {
  const scenOpts = (_labState.scenarios.length ? _labState.scenarios : [
    { id: 'lehman_2008', title_zh: '2008 雷曼系统性流动性冰封', title_en: '2008 Lehman Systemic Liquidity Freeze', vol_mult: 3.05, spread_bps: 85 },
    { id: 'covid_2020', title_zh: '2020 熔断级 4-Sigma 连环跳空', title_en: '2020 Circuit-Breaker 4-Sigma Crash', vol_mult: 3.50, spread_bps: 65 },
    { id: 'dotcom_2000', title_zh: '2000 科网高估值泡沫坍塌', title_en: '2000 Dot-Com High-Beta Meltdown', vol_mult: 2.45, spread_bps: 38 },
    { id: 'merton_jump_crash', title_zh: '默顿跳扩散突发性黑天鹅', title_en: 'Merton Jump-Diffusion Tail Shock', vol_mult: 2.20, spread_bps: 30 },
    { id: 'rate_shock_2022', title_zh: '2022 激进加息长周期回撤', title_en: '2022 Aggressive Rate-Hike Drawdown', vol_mult: 1.85, spread_bps: 22 },
    { id: 'flash_crash_spread', title_zh: '闪电崩盘与盘口枯竭 10× 滑点', title_en: 'Intraday Flash Crash & 10x Spread Vacuum', vol_mult: 2.65, spread_bps: 120 },
  ]).map(s => ({
    value: s.id,
    label: isNonZhLang() ? s.title_en : toLocaleZh(s.title_zh),
    sub: `${loc('波动', 'Vol')} ${Number(s.vol_mult || 2).toFixed(2)}× · ${loc('点差', 'Spread')} ${Number(s.spread_bps || 30).toFixed(0)} bps`,
  }));
  const curScen = pqSelectGetValue('pqLabScenario', (_labState.stress && _labState.stress.scenario) || 'lehman_2008');
  pqSelectInit('pqLabScenario', scenOpts, curScen, () => runLabStress());

  const symOpts = (_labState.availableSymbols || ['SPY', 'QQQ', 'NVDA', 'AVGO', 'MU']).map(sym => {
    const cnSym = (_symbolNames && _symbolNames[sym]) ? _symbolNames[sym] : '';
    return {
      value: sym,
      label: sym,
      sub: isNonZhLang() ? 'OPRA Option Chain' : toLocaleZh(cnSym || '期权链标的'),
    };
  });
  const curSym = pqSelectGetValue('pqLabGexSym', (_labState.gex && _labState.gex.symbol) || 'SPY');
  pqSelectInit('pqLabGexSym', symOpts, curSym, () => runLabGex());
}

async function loadLabOverview() {
  try {
    const res = await fetch('/api/lab/overview', { cache: 'no-store' });
    if (!res.ok) return;
    const data = await res.json();
    if (!data || !data.ok) return;
    _labState.scenarios = data.scenarios || [];
    _labState.availableSymbols = data.available_symbols || _labState.availableSymbols;
    _labState.stress = data.stress || null;
    _labState.gex = data.gex || null;
    _labState.debate = data.debate || null;
    _labState.rmt = data.rmt || null;
    _labState.overfit = data.overfit || null;
    if (data.pf_eval && typeof data.pf_eval === 'object') _labState.pfEval = data.pf_eval;
    if (data.pf_evolve && typeof data.pf_evolve === 'object') _labState.pfEvolve = data.pf_evolve;
    if (data.hypotheses && typeof data.hypotheses === 'object') {
      _hypRegistryState.byDomain.tradfi = data.hypotheses;
    }
    if (data.autopilot_tradfi) {
      const dot = document.getElementById('labAutopilotDot');
      if (dot) {
        const paused = Boolean(data.autopilot_tradfi.global_paused || data.autopilot_tradfi.domain_paused);
        dot.className = `apple-dot ${paused ? 'warn' : 'ok'}`;
      }
    }
    _labState.loaded = true;
    renderLabAll();
    if (_labState.activeTab === 'hypotheses') {
      _renderDomainHypothesisTarget('tradfi');
    }
    ensureLabDebateLanguage();
  } catch (_) {}
}

function renderLabAll() {
  syncLabSelects();
  if (_labState.stress) renderLabStress(_labState.stress);
  if (_labState.gex) renderLabGex(_labState.gex);
  if (_labState.debate) renderLabDebate(_labState.debate);
  if (_labState.rmt) renderLabRmt(_labState.rmt);
  if (_labState.overfit) renderLabOverfit(_labState.overfit);
  if (_labState.pfEval) renderPrismFlowEval(_labState.pfEval);
  if (_labState.pfEvolve) renderPrismFlowEvolve(_labState.pfEvolve);
}

async function runLabStress() {
  const scen = pqSelectGetValue('pqLabScenario', 'lehman_2008');
  const btn = document.getElementById('btnRunStress');
  if (btn) btn.disabled = true;
  try {
    const { res, data } = await postJsonApi('/api/lab/stress', { scenario: scen, n_paths: 1000, horizon_days: 20 });
    if (res.ok && data && data.stress) {
      _labState.stress = data.stress;
      renderLabStress(data.stress);
    }
  } catch (_) {} finally {
    if (btn) btn.disabled = false;
  }
}

async function runLabGex() {
  const sym = pqSelectGetValue('pqLabGexSym', 'SPY');
  const btn = document.getElementById('btnRunGex');
  if (btn) btn.disabled = true;
  try {
    const res = await fetch('/api/lab/gex?symbol=' + encodeURIComponent(sym), { cache: 'no-store' });
    const data = await res.json();
    if (res.ok && data && data.gex) {
      _labState.gex = data.gex;
      renderLabGex(data.gex);
    }
  } catch (_) {} finally {
    if (btn) btn.disabled = false;
  }
}

async function runLabDebate(mode = 'heuristic') {
  const inp = document.getElementById('labDebateSym');
  const sym = (inp && inp.value.trim().toUpperCase()) || 'NVDA';
  if (inp) inp.value = sym;
  const b1 = document.getElementById('btnDebateHeur');
  const b2 = document.getElementById('btnDebateLlm');
  if (b1) b1.disabled = true;
  if (b2) b2.disabled = true;
  try {
    const { res, data } = await postJsonApi('/api/lab/debate', { symbol: sym, mode, lang: _curLang });
    if (res.ok && data && data.debate) {
      _labState.debate = data.debate;
      renderLabDebate(data.debate);
    }
  } catch (_) {} finally {
    if (b1) b1.disabled = false;
    if (b2) b2.disabled = false;
  }
}

function fillPfFormula(formula) {
  const inp = document.getElementById('pfFormulaInput');
  if (inp) {
    inp.value = String(formula || '');
    runPrismFlowEval();
  }
}

function _renderPfSummaryKpis() {
  const kpiEl = document.getElementById('pfKpis');
  if (!kpiEl) return;
  const evRes = _labState.pfEval;
  const evoRes = _labState.pfEvolve;
  const lb = evRes ? `${evRes.required_lookback || 1} bars` : '-';
  const dagHits = (evoRes ? evoRes.dag_cache_hits : (evRes ? evRes.dag_cache_hits : '-'));
  const topIc = evoRes && Number.isFinite(Number(evoRes.oos_mean_ic)) ? `${Number(evoRes.oos_mean_ic) >= 0 ? '+' : ''}${Number(evoRes.oos_mean_ic).toFixed(4)}` : '-';
  const topDsr = evoRes && Number.isFinite(Number(evoRes.deflated_sharpe_prob)) ? `${(Number(evoRes.deflated_sharpe_prob) * 100).toFixed(1)}%` : '-';
  const icPos = evoRes && Number(evoRes.oos_mean_ic) > 0;
  const dsrStrong = evoRes && Number(evoRes.deflated_sharpe_prob) >= 0.7;
  kpiEl.innerHTML = `
    <div class="lab-kpi accent-brand"><div class="lab-kpi-k">${loc('AST 回溯窗口', 'AST Lookback')}</div><div class="lab-kpi-v">${escapeHtml(lb)}</div><div class="lab-kpi-sub">${evRes ? escapeHtml(evRes.data_source || 'synthetic') : loc('待编译', 'Idle')}</div></div>
    <div class="lab-kpi accent-brand"><div class="lab-kpi-k">${loc('DAG 子表达式缓存命中', 'DAG Cache Hits')}</div><div class="lab-kpi-v">${escapeHtml(String(dagHits))}</div><div class="lab-kpi-sub">${loc('规范键公共子式复用', 'Canonical CSE Reuse')}</div></div>
    <div class="lab-kpi ${icPos ? 'accent-gain' : ''}"><div class="lab-kpi-k">${loc('进化 Top-1 OOS RankIC', 'Top OOS RankIC')}</div><div class="lab-kpi-v ${icPos ? 'gain' : ''}">${escapeHtml(topIc)}</div><div class="lab-kpi-sub">${evoRes ? `t-stat = ${Number(evoRes.oos_ic_tstat || 0).toFixed(2)}` : loc('待进化挖掘', 'Pending Evolution')}</div></div>
    <div class="lab-kpi ${dsrStrong ? 'accent-gain' : ''}"><div class="lab-kpi-k">${loc('DSR 防过拟合置信度', 'DSR Confidence')}</div><div class="lab-kpi-v ${dsrStrong ? 'gain' : ''}">${escapeHtml(topDsr)}</div><div class="lab-kpi-sub">${evoRes ? `${evoRes.passed_count || 0} / ${evoRes.total_trials || 0} ${loc('通过门禁', 'passed gate')}` : loc('多重试验校正', 'Multiple-Testing Guard')}</div></div>
  `;
}

async function runPrismFlowEval() {
  const inp = document.getElementById('pfFormulaInput');
  const formula = (inp && inp.value.trim()) || 'CSRank(CSNeutralize(Ret($close, 20), Std(Ret($close, 1), 20)))';
  if (inp && !inp.value.trim()) inp.value = formula;
  const btn = document.getElementById('btnPfEval');
  const box = document.getElementById('pfEvalBox');
  const pill = document.getElementById('pfStatusPill');
  if (btn) btn.disabled = true;
  if (pill) pill.textContent = loc('编译求值中…', 'Evaluating...');
  try {
    const { res, data } = await postJsonApi('/api/tradfi/kernel/evaluate', {
      formulas: [{ formula, weight: 1.0 }],
    });
    if (!res.ok || !data || !data.ok) {
      throw new Error((data && data.error) || loc('AST 编译求值失败', 'AST evaluation failed'));
    }
    _labState.pfEval = data;
    if (pill) pill.textContent = `${data.data_source || 'synthetic'} · LB=${data.required_lookback || 1}`;
    renderPrismFlowEval(data);
  } catch (err) {
    if (pill) pill.textContent = loc('编译失败', 'Eval Error');
    if (box) box.innerHTML = `<div class="empty loss">${escapeHtml(String((err && err.message) || err))}</div>`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderPrismFlowEval(d) {
  _renderPfSummaryKpis();
  const box = document.getElementById('pfEvalBox');
  if (!box || !d) return;
  const scores = d.alpha_scores || {};
  const weights = d.target_weights || {};
  const syms = Object.keys(weights).length ? Object.keys(weights) : (d.symbols || []);
  const rows = syms.map(sym => ({
    sym,
    score: Number(scores[sym] ?? 0),
    weight: Number(weights[sym] ?? 0),
  })).sort((a, b) => b.weight - a.weight || b.score - a.score);
  const maxW = Math.max(0.05, ...rows.map(r => Math.abs(r.weight)));

  let html = `
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:12px;">
      <div>
        <div style="font-weight:700;font-size:13.5px;color:var(--ink);">${loc('截面 Alpha 排名与 RMT 去噪目标组合权重', 'Cross-Sectional Alpha Rank & RMT-Denoised Target Weights')}</div>
        <div class="muted" style="font-size:11.5px;margin-top:2px;">${loc('回溯窗口', 'Lookback')}: ${d.required_lookback || 1} · ${loc('DAG 缓存命中', 'DAG Hits')}: ${d.dag_cache_hits || 0} · ${loc('样本长度', 'Bars')}: ${d.bars_per_symbol || 90} (${escapeHtml(d.data_source || 'synthetic')})</div>
      </div>
      <span class="pill pill-info">${syms.length} ${loc('资产', 'Assets')}</span>
    </div>
    <div style="display:flex;flex-direction:column;gap:6px;">
  `;
  rows.forEach((r, idx) => {
    const pct = (r.weight * 100);
    const barPct = Math.min(100, Math.max(0, (Math.abs(r.weight) / maxW) * 100));
    const scoreStr = Number.isFinite(r.score) ? `${r.score >= 0 ? '+' : ''}${r.score.toFixed(4)}` : 'NaN';
    const barColor = r.weight > 0.001 ? 'var(--brand)' : 'var(--border-strong)';
    html += `
      <div class="pf-bar-row">
        <span class="muted" style="font-family:var(--font-code);font-size:11px;">#${idx + 1}</span>
        <b style="letter-spacing:0.02em;">${escapeHtml(r.sym)}</b>
        <span class="num ${r.score >= 0 ? 'gain' : 'loss'}" style="font-family:var(--font-code);font-size:11.5px;">${scoreStr}</span>
        <div class="pf-bar-track">
          <div class="pf-bar-fill" style="width:${barPct.toFixed(1)}%;background:${barColor};"></div>
        </div>
        <span class="num" style="font-family:var(--font-num);font-weight:700;">${pct.toFixed(1)}%</span>
      </div>
    `;
  });
  html += '</div>';
  box.innerHTML = html;
}

async function runPrismFlowEvolve() {
  const btn = document.getElementById('btnPfEvolve');
  const box = document.getElementById('pfEvolveBox');
  const pill = document.getElementById('pfStatusPill');
  if (btn) btn.disabled = true;
  if (pill) pill.textContent = loc('符号遗传进化中…', 'Evolving...');
  if (box) box.innerHTML = `<div class="empty">${loc('正在执行 3 代符号遗传进化与 IS/Purge/OOS DSR 防过拟合门禁…', 'Running 3-generation symbolic genetic evolution with IS/Purge/OOS DSR gating...')}</div>`;
  try {
    const { res, data } = await postJsonApi('/api/tradfi/kernel/evolve', {
      generations: 3,
      population_size: 12,
    });
    if (!res.ok || !data || !data.ok || !data.evolution) {
      throw new Error((data && data.error) || loc('因子进化失败', 'Evolution failed'));
    }
    _labState.pfEvolve = data.evolution;
    if (pill) pill.textContent = `DSR ${(Number(data.evolution.deflated_sharpe_prob || 0) * 100).toFixed(0)}% · ${data.evolution.elapsed_ms || 0}ms`;
    renderPrismFlowEvolve(data.evolution);
  } catch (err) {
    if (pill) pill.textContent = loc('进化异常', 'Evolution Error');
    if (box) box.innerHTML = `<div class="empty loss">${escapeHtml(String((err && err.message) || err))}</div>`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderPrismFlowEvolve(ev) {
  _renderPfSummaryKpis();
  const box = document.getElementById('pfEvolveBox');
  if (!box || !ev) return;
  const cands = Array.isArray(ev.candidates) ? ev.candidates : [];
  let html = `
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:12px;">
      <div>
        <div style="font-weight:700;font-size:13.5px;color:var(--ink);">${loc('Top-5 符号进化因子与 DSR 防过拟合门禁', 'Top-5 Evolved Alpha Formulas & DSR Gate')}</div>
        <div class="muted" style="font-size:11.5px;margin-top:2px;">${loc('总试验数', 'Trials')}: ${ev.total_trials || 0} · ${loc('IS/OOS 切分', 'Split')}: [0..${ev.split_idx || 0}) / [${ev.oos_start || 0}..${ev.bars_per_symbol || 90}) · ${ev.elapsed_ms || 0} ms</div>
      </div>
      <span class="pill pill-gain">${ev.passed_count || 0} ${loc('通过 DSR', 'Passed')}</span>
    </div>
    <div class="table-box" style="overflow-x:auto"><table class="pf-table"><thead><tr>
      <th style="width:36px;text-align:center;">#</th>
      <th>${loc('符号表达式（点击填充至上方编译）', 'Evolved AST Formula (Click to Evaluate)')}</th>
      <th class="num" style="width:104px;">OOS RankIC</th>
      <th class="num" style="width:76px;">t-stat</th>
      <th class="num" style="width:76px;">DSR</th>
      <th class="ctr" style="width:82px;">${loc('门禁', 'Gate')}</th>
    </tr></thead><tbody>
  `;
  cands.forEach((c, idx) => {
    const ic = Number(c.oos_mean_ic || 0);
    const tstat = Number(c.oos_ic_tstat || 0);
    const dsr = Number(c.deflated_sharpe_prob || 0) * 100;
    const passed = Boolean(c.passed_gate);
    const encFormula = encodeURIComponent(String(c.formula || ''));
    html += `<tr>
      <td class="muted" style="text-align:center;font-family:var(--font-code);">${idx + 1}</td>
      <td class="pf-expr-cell"><a href="javascript:void(0)" class="pf-formula-link" onclick="fillPfFormula(decodeURIComponent('${encFormula}'))">${escapeHtml(c.formula || '-')}</a></td>
      <td class="num ${ic > 0 ? 'gain' : 'loss'}" style="font-family:var(--font-code);font-weight:700;">${ic >= 0 ? '+' : ''}${ic.toFixed(4)}</td>
      <td class="num ${tstat >= 1.5 ? 'gain' : ''}" style="font-family:var(--font-code);">${tstat.toFixed(2)}</td>
      <td class="num ${dsr >= 70 ? 'gain' : ''}" style="font-family:var(--font-code);font-weight:600;">${dsr.toFixed(1)}%</td>
      <td class="ctr"><span class="pill ${passed ? 'pill-gain' : 'pill-warn'}">${passed ? 'PASS' : 'WATCH'}</span></td>
    </tr>`;
  });
  html += '</tbody></table></div>';

  const recW = ev.recommended_weights || {};
  const recEntries = Object.entries(recW).sort((a, b) => Number(b[1]) - Number(a[1]));
  if (recEntries.length) {
    html += `<div class="pf-weight-strip">
      <span class="muted" style="font-weight:600;">${loc('进化组合建议权重', 'Ensemble Weights')}:</span>
      ${recEntries.map(([sym, w]) => `<span class="pill ${Number(w) > 0 ? 'pill-info' : 'pill-mute'}" style="font-family:var(--font-code);">${escapeHtml(sym)} ${(Number(w) * 100).toFixed(1)}%</span>`).join('')}
    </div>`;
  }
  box.innerHTML = html;
}

function renderLabStress(st) {
  const kpiEl = document.getElementById('labStressKpis');
  const chartEl = document.getElementById('labStressChart');
  const badgeEl = document.getElementById('labStressPortBadge');
  if (!kpiEl || !chartEl || !st) return;

  const srcMap = {
    active_holdings: loc('实时模拟盘持仓', 'Active Paper Holdings'),
    radar_readonly_holdings: loc('实盘雷达只读映射', 'Live Radar Read-Only'),
    shadow_target_basket: loc('影子目标篮子 (空仓预演)', 'Shadow Swing Basket'),
  };
  if (badgeEl) {
    badgeEl.textContent = `${srcMap[st.portfolio_source] || st.portfolio_source} · ${st.n_paths} ${loc('条路径', 'Paths')} · ${st.horizon_days}${loc('日', 'D')}`;
  }

  kpiEl.innerHTML = [
    [
      'accent-loss',
      loc('极端尾部 99% CVaR (启用硬止损)', 'Protected 99% CVaR (Hard Stop)'),
      `<span class="loss">${st.cvar_99_pct >= 0 ? '+' : ''}${Number(st.cvar_99_pct).toFixed(2)}%</span>`,
      `${loc('无保护裸仓 CVaR99', 'Unhedged CVaR99')}: ${Number(st.unhedged_cvar_99_pct).toFixed(2)}%`,
    ],
    [
      'accent-gain',
      loc('硬止损挽回极端亏损幅度', 'Tail Loss Saved by Hard-Stop'),
      `<span class="gain">+${Number(st.stop_saved_tail_pct).toFixed(2)}%</span>`,
      `${loc('止损/熔断触发率', 'Gate Trigger Rate')}: ${Number(st.stop_trigger_rate_pct).toFixed(1)}%`,
    ],
    [
      'accent-brand',
      loc('20日终端中位收益 (P50)', '20D Median Return (P50)'),
      `<span>${st.median_terminal_return_pct >= 0 ? '+' : ''}${Number(st.median_terminal_return_pct).toFixed(2)}%</span>`,
      `${loc('无保护中位', 'Unhedged P50')}: ${Number(st.unhedged_median_return_pct).toFixed(2)}%`,
    ],
    [
      'accent-warn',
      loc('账户净值 ≥85% 存活概率', 'Account Survival (>=85% NAV)'),
      `<span class="${st.survival_above_85pct_prob >= 80 ? 'gain' : 'warn-c'}">${Number(st.survival_above_85pct_prob).toFixed(1)}%</span>`,
      `${loc('初始推演净值', 'Initial Equity')}: $${Number(st.initial_equity).toLocaleString()}`,
    ],
  ].map(([cls, k, v, sub]) => `<div class="lab-kpi ${cls}"><div class="lab-kpi-k">${k}</div><div class="lab-kpi-v">${v}</div><div class="lab-kpi-sub">${escapeHtml(sub)}</div></div>`).join('');

  const fc = st.fan_chart || {};
  const days = fc.days || [];
  if (days.length < 2) return;
  const W = _labChartWidth(chartEl);
  const H = 248;
  const padL = 62, padR = 92, padT = 16, padB = 30;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const allVals = [...(fc.p5 || []), ...(fc.p95 || []), ...(fc.unhedged_p5 || [])];
  const rawMin = Math.min(...allVals);
  const rawMax = Math.max(...allVals);
  const nice = _niceTicks(rawMin * 0.98, rawMax * 1.01, 4);
  const minY = nice.lo;
  const maxY = Math.max(nice.hi, minY + 100);
  const spanY = maxY - minY;
  const xAt = (i) => padL + (i / (days.length - 1)) * plotW;
  const yAt = (v) => padT + (1 - (v - minY) / spanY) * plotH;

  const polyArea = (upper, lower) => {
    const topPts = upper.map((v, i) => `${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`).join(' ');
    const botPts = lower.toReversed().map((v, revIdx) => {
      const i = lower.length - 1 - revIdx;
      return `${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`;
    }).join(' ');
    return `${topPts} ${botPts}`;
  };
  const linePath = (arr) => arr.map((v, i) => `${i === 0 ? 'M' : 'L'}${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`).join(' ');

  let gridSvg = '';
  nice.ticks.forEach(val => {
    if (val < minY - 1 || val > maxY + 1) return;
    const yy = yAt(val).toFixed(1);
    gridSvg += `<line x1="${padL}" y1="${yy}" x2="${W - padR}" y2="${yy}" stroke="var(--divider)" stroke-dasharray="3,3"/>`;
    gridSvg += `<text x="${padL - 8}" y="${Number(yy) + 4}" text-anchor="end" fill="var(--muted)" font-size="11" font-family="var(--font-num)">$${Math.round(val).toLocaleString()}</text>`;
  });
  const initY = yAt(st.initial_equity);
  if (initY >= padT && initY <= H - padB) {
    gridSvg += `<line x1="${padL}" y1="${initY.toFixed(1)}" x2="${W - padR}" y2="${initY.toFixed(1)}" stroke="var(--border-strong)" stroke-width="1" stroke-dasharray="2,3"/>`;
  }
  const stepIdx = [0, Math.floor((days.length - 1) * 0.25), Math.floor((days.length - 1) * 0.5), Math.floor((days.length - 1) * 0.75), days.length - 1];
  stepIdx.forEach(idx => {
    gridSvg += `<text x="${xAt(idx).toFixed(1)}" y="${H - 7}" text-anchor="middle" fill="var(--muted)" font-size="11" font-family="var(--font-num)">D${days[idx]}</text>`;
  });

  // Hover point markers on P50 and right-hand endpoint pills (collision-aware)
  const lastIdx = days.length - 1;
  const endSpecs = [
    { val: fc.p50[lastIdx], y: yAt(fc.p50[lastIdx]), color: 'var(--brand)', tag: 'P50' },
    { val: fc.p5[lastIdx], y: yAt(fc.p5[lastIdx]), color: 'var(--gain)', tag: 'P5' },
    { val: fc.unhedged_p5[lastIdx], y: yAt(fc.unhedged_p5[lastIdx]), color: 'var(--loss)', tag: loc('裸仓', 'Raw') },
  ].sort((a, b) => a.y - b.y);
  for (let i = 1; i < endSpecs.length; i++) {
    if (endSpecs[i].y - endSpecs[i - 1].y < 22) endSpecs[i].y = endSpecs[i - 1].y + 22;
  }
  const endPillsSvg = endSpecs.map(ep => {
    const yy = Math.min(H - padB - 10, Math.max(padT + 10, ep.y));
    return `
      <rect x="${(W - padR + 8).toFixed(1)}" y="${(yy - 10).toFixed(1)}" width="78" height="20" rx="3" fill="${ep.color}"/>
      <text x="${(W - padR + 47).toFixed(1)}" y="${(yy + 3.5).toFixed(1)}" text-anchor="middle" fill="#ffffff" font-size="10.5" font-weight="700" font-family="var(--font-num)">$${Math.round(ep.val).toLocaleString()}</text>`;
  }).join('');

  const hoverDots = days.map((d, i) => {
    const tip = `D${d} | P50 $${Math.round(fc.p50[i]).toLocaleString()} | ${loc('硬止损 P5', 'Stop P5')} $${Math.round(fc.p5[i]).toLocaleString()} | ${loc('裸仓 P5', 'Unhedged P5')} $${Math.round(fc.unhedged_p5[i]).toLocaleString()}`;
    return `<circle cx="${xAt(i).toFixed(1)}" cy="${yAt(fc.p50[i]).toFixed(1)}" r="2.6" fill="var(--card-bg)" stroke="var(--brand)" stroke-width="1.8"><title>${escapeHtml(tip)}</title></circle>`;
  }).join('');

  chartEl.innerHTML = `
    <svg width="100%" height="${H}" viewBox="0 0 ${W} ${H}" style="display:block;overflow:visible">
      <defs>
        <linearGradient id="labFanOuter" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="var(--brand)" stop-opacity="0.14"/>
          <stop offset="100%" stop-color="var(--brand)" stop-opacity="0.03"/>
        </linearGradient>
        <linearGradient id="labFanInner" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="var(--brand)" stop-opacity="0.24"/>
          <stop offset="100%" stop-color="var(--brand)" stop-opacity="0.08"/>
        </linearGradient>
        <linearGradient id="labTailCushion" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="var(--loss)" stop-opacity="0.16"/>
          <stop offset="100%" stop-color="var(--loss)" stop-opacity="0.04"/>
        </linearGradient>
      </defs>
      ${gridSvg}
      <polygon points="${polyArea(fc.p95, fc.p5)}" fill="url(#labFanOuter)"/>
      <polygon points="${polyArea(fc.p75, fc.p25)}" fill="url(#labFanInner)"/>
      <polygon points="${polyArea(fc.p5, fc.unhedged_p5)}" fill="url(#labTailCushion)"/>
      <path d="${linePath(fc.unhedged_p5)}" fill="none" stroke="var(--loss)" stroke-width="2" stroke-dasharray="5,4"/>
      <path d="${linePath(fc.p5)}" fill="none" stroke="var(--gain)" stroke-width="2.1"/>
      <path d="${linePath(fc.p50)}" fill="none" stroke="var(--brand)" stroke-width="2.5"/>
      ${hoverDots}${endPillsSvg}
    </svg>
    <div class="lab-chart-foot">
      <div class="lab-legend">
        <span><i class="line-swatch" style="background:var(--brand)"></i>${loc('受保护中位路径 (P50)', 'Protected Median (P50)')}</span>
        <span><i class="line-swatch" style="background:var(--gain)"></i>${loc('硬止损保护下界 (P5)', 'Hard-Stop Protected P5')}</span>
        <span><i class="line-swatch dashed" style="color:var(--loss)"></i>${loc('无止损裸仓崩溃线 (Unhedged P5)', 'Unhedged Crash P5')}</span>
        <span><i style="width:12px;height:10px;border-radius:2px;background:rgba(26,92,214,0.22);display:inline-block"></i>${loc('P5–P95 蒙特卡洛扇形带 · 红色阴影为硬止损挽回空间', 'P5-P95 Monte Carlo Fan · Crimson Area = Stop Cushion')}</span>
      </div>
      <span>${loc('单票硬止损', 'Hard Stop')}: -${st.hard_stop_pct}% · ${loc('单日熔断', 'Daily Breaker')}: -${st.daily_circuit_breaker_pct}%</span>
    </div>`;
}

function renderLabGex(gx) {
  const kpiEl = document.getElementById('labGexKpis');
  const chartEl = document.getElementById('labGexChart');
  const srcPill = document.getElementById('labGexSourcePill');
  if (!kpiEl || !chartEl || !gx) return;

  if (srcPill) {
    srcPill.className = 'pill ' + (gx.data_source === 'opra_parquet' ? 'pill-gain' : 'pill-info');
    srcPill.textContent = gx.data_source === 'opra_parquet'
      ? `OPRA · ${gx.snapshot_date || loc('实时快照', 'LIVE')}`
      : loc('参数化微笑模型 ($0)', 'Parametric Smile ($0)');
  }
  const rnd = gx.rnd || {};
  const regLabel = gx.gamma_regime === 'POSITIVE_PINNING'
    ? loc('正 Gamma 钉死震荡', 'Positive Gamma Pinning')
    : (gx.gamma_regime === 'NEGATIVE_ACCELERATION' ? loc('负 Gamma 助涨助跌加速', 'Negative Gamma Acceleration') : loc('临界过渡带', 'Transition Zone'));

  kpiEl.innerHTML = [
    [
      gx.total_net_gex_m >= 0 ? 'accent-gain' : 'accent-loss',
      loc('做市商净 Gamma 敞口 (Net GEX)', 'Net Dealer GEX ($M / 1%)'),
      `<span class="${gx.total_net_gex_m >= 0 ? 'gain' : 'loss'}">${gx.total_net_gex_m >= 0 ? '+' : ''}$${Number(gx.total_net_gex_m).toFixed(2)}M</span>`,
      regLabel,
    ],
    [
      'accent-warn',
      loc('Zero-Gamma 翻转临界价', 'Zero-Gamma Flip Price'),
      `$${Number(gx.zero_gamma_flip).toFixed(2)}`,
      `${loc('标的现价', 'Spot Price')}: $${Number(gx.spot).toFixed(2)}`,
    ],
    [
      'accent-brand',
      loc('Put 支撑墙 / Call 阻力磁吸墙', 'Put Support / Call Magnet Wall'),
      `$${Number(gx.put_wall_strike).toFixed(0)} — $${Number(gx.call_wall_strike).toFixed(0)}`,
      `${loc('近月隐含波动率', 'ATM IV')} (${rnd.horizon_dte || 30}${loc('日', 'D')}): ${Number(rnd.atm_iv_pct || 0).toFixed(1)}%`,
    ],
    [
      (rnd.left_tail_10pct_prob || 0) >= 18 ? 'accent-loss' : 'accent-brand',
      loc('30天跌超 10% 左尾崩盘概率 (RND)', '30D Crash Prob P(R <= -10%)'),
      `<span class="${(rnd.left_tail_10pct_prob || 0) >= 18 ? 'loss' : 'ink'}">${Number(rnd.left_tail_10pct_prob || 0).toFixed(2)}%</span>`,
      `${loc('隐含偏度', 'Skew')} ${Number(rnd.rnd_skewness || 0).toFixed(2)} · ${loc('超额峰度', 'Excess Kurtosis')} ${Number(rnd.rnd_excess_kurtosis || 0).toFixed(2)}`,
    ],
  ].map(([cls, k, v, sub]) => `<div class="lab-kpi ${cls}"><div class="lab-kpi-k">${k}</div><div class="lab-kpi-v">${v}</div><div class="lab-kpi-sub">${escapeHtml(sub)}</div></div>`).join('');

  const bars = gx.strike_profile || [];
  if (!bars.length) return;
  const W = _labChartWidth(chartEl);
  const H = 240;
  const padL = 62, padR = 24, padT = 28, padB = 30;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const midY = padT + plotH / 2;
  const rawMaxAbs = Math.max(0.1, ...bars.map(b => Math.max(Math.abs(b.call_gex_m), Math.abs(b.put_gex_m), Math.abs(b.net_gex_m))));
  const nice = _niceTicks(0, rawMaxAbs * 1.08, 2);
  const maxAbs = Math.max(0.1, nice.hi);
  const slotW = plotW / bars.length;
  const barW = Math.max(10, Math.min(34, slotW * 0.64));

  const minK = bars[0].strike;
  const maxK = bars[bars.length - 1].strike;
  const kToX = (kVal) => padL + ((Math.min(maxK, Math.max(minK, kVal)) - minK) / Math.max(1e-6, maxK - minK)) * plotW;

  let barsSvg = '';
  const halfH = plotH / 2;
  [-1, -0.5, 0, 0.5, 1].forEach(frac => {
    const yy = (midY - frac * halfH).toFixed(1);
    const val = frac * maxAbs;
    const isZero = frac === 0;
    barsSvg += `<line x1="${padL}" y1="${yy}" x2="${W - padR}" y2="${yy}" stroke="${isZero ? 'var(--border-strong)' : 'var(--divider)'}" stroke-width="${isZero ? '1.3' : '1'}" ${isZero ? '' : 'stroke-dasharray="3,3"'}/>`;
    const lbl = isZero ? '$0' : `${val > 0 ? '+' : '-'}$${Math.abs(val).toFixed(1)}M`;
    const col = frac > 0 ? 'var(--gain)' : (frac < 0 ? 'var(--loss)' : 'var(--muted)');
    barsSvg += `<text x="${padL - 8}" y="${Number(yy) + 4}" text-anchor="end" fill="${col}" font-size="10.5" font-family="var(--font-num)">${lbl}</text>`;
  });

  bars.forEach((b, idx) => {
    const cx = padL + (idx + 0.5) * slotW;
    const net = Number(b.net_gex_m || 0);
    const bh = (Math.abs(net) / maxAbs) * (halfH - 4);
    const y = net >= 0 ? (midY - bh) : midY;
    const fill = net >= 0 ? 'var(--gain)' : 'var(--loss)';
    const tip = `${loc('行权价', 'Strike')} $${b.strike} | ${loc('净 GEX', 'Net GEX')} ${net >= 0 ? '+' : ''}$${net.toFixed(2)}M (Call +$${Number(b.call_gex_m).toFixed(2)}M / Put $${Number(b.put_gex_m).toFixed(2)}M)`;
    barsSvg += `<rect x="${(cx - barW / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(2, bh).toFixed(1)}" rx="2" fill="${fill}" opacity="0.88"><title>${escapeHtml(tip)}</title></rect>`;
    if (idx % Math.max(1, Math.ceil(bars.length / 10)) === 0 || idx === bars.length - 1) {
      barsSvg += `<text x="${cx.toFixed(1)}" y="${H - 7}" text-anchor="middle" fill="var(--muted)" font-size="10.5" font-family="var(--font-num)">$${Number(b.strike).toFixed(0)}</text>`;
    }
  });

  const flipX = kToX(gx.zero_gamma_flip);
  const spotX = kToX(gx.spot);
  barsSvg += `<line x1="${flipX.toFixed(1)}" y1="${padT}" x2="${flipX.toFixed(1)}" y2="${H - padB}" stroke="#d97706" stroke-width="1.8" stroke-dasharray="4,3"/>`;
  barsSvg += `<line x1="${spotX.toFixed(1)}" y1="${padT}" x2="${spotX.toFixed(1)}" y2="${H - padB}" stroke="var(--brand)" stroke-width="2"/>`;
  const flipLbl = `${loc('翻转', 'Flip')} $${Number(gx.zero_gamma_flip).toFixed(0)}`;
  const spotLbl = `${loc('现价', 'Spot')} $${Number(gx.spot).toFixed(1)}`;
  const flipBoxX = Math.min(W - padR - 74, Math.max(padL, flipX - 37));
  const spotBoxX = Math.min(W - padR - 82, Math.max(padL, spotX - 41));
  const overlapOffset = Math.abs(flipBoxX - spotBoxX) < 82 ? -14 : 0;
  barsSvg += `<rect x="${flipBoxX.toFixed(1)}" y="${(4 + (overlapOffset < 0 ? 13 : 0)).toFixed(1)}" width="74" height="17" rx="3" fill="#d97706"/><text x="${(flipBoxX + 37).toFixed(1)}" y="${(15.5 + (overlapOffset < 0 ? 13 : 0)).toFixed(1)}" text-anchor="middle" fill="#ffffff" font-size="10" font-weight="700" font-family="var(--font-num)">${escapeHtml(flipLbl)}</text>`;
  barsSvg += `<rect x="${spotBoxX.toFixed(1)}" y="4" width="82" height="17" rx="3" fill="var(--brand)"/><text x="${(spotBoxX + 41).toFixed(1)}" y="15.5" text-anchor="middle" fill="#ffffff" font-size="10" font-weight="700" font-family="var(--font-num)">${escapeHtml(spotLbl)}</text>`;

  chartEl.innerHTML = `
    <svg width="100%" height="${H}" viewBox="0 0 ${W} ${H}" style="display:block">
      ${barsSvg}
    </svg>
    <div class="lab-chart-foot">
      <div class="lab-legend">
        <span><i style="width:10px;height:10px;border-radius:2px;background:var(--gain);display:inline-block"></i>${loc('正 GEX (做市商高抛低吸抑波)', 'Positive Dealer GEX (Pinning)')}</span>
        <span><i style="width:10px;height:10px;border-radius:2px;background:var(--loss);display:inline-block"></i>${loc('负 GEX (做市商顺势助跌助涨)', 'Negative Dealer GEX (Amplifying)')}</span>
        <span><i class="line-swatch dashed" style="color:#d97706"></i>${loc('零 Gamma 翻转线', 'Zero-Gamma Flip')} ($${Number(gx.zero_gamma_flip).toFixed(1)})</span>
        <span><i class="line-swatch" style="background:var(--brand)"></i>${loc('标的现价', 'Spot')} ($${Number(gx.spot).toFixed(2)})</span>
      </div>
      <span>${loc('风险中性密度全积分归一化检验', 'Breeden-Litzenberger Integral')} = ${Number(rnd.density_integral || 1).toFixed(3)}</span>
    </div>`;
}

function renderLabDebate(db) {
  const arena = document.getElementById('labDebateArena');
  const pill = document.getElementById('labDebateModePill');
  if (!arena || !db) return;

  if (pill) {
    const isLive = db.engine_mode === 'llm_live_debate';
    pill.className = 'pill ' + (isLive ? 'pill-gain' : 'pill-info');
    pill.textContent = isLive
      ? `${loc('AI 实时辩论', 'LIVE AI')} · ${db.provider_model || '2026 LLM'}`
      : (db.engine_mode === 'heuristic_fallback' ? loc('规则回退 ($0)', 'Fallback Engine ($0)') : loc('$0 量化多因子思辨', '$0 Quant Multi-Factor'));
  }

  const bullPct = Number(db.bull_prob) * 100;
  const bearPct = Number(db.bear_risk_prob) * 100;
  const calPct = Number(db.calibrated_prob) * 100;
  const posScale = Number(db.position_scale || 0);
  const posPct = Math.round(posScale * 100);
  const entVal = Number(db.disagreement_entropy || 0);
  const entPct = Math.round(entVal * 100);
  const entColor = entPct >= 68 ? '#f59e0b' : (entPct >= 45 ? 'var(--turbo)' : '#10b981');

  // 推断明确交易方向（兼容旧缓存与新后端 direction 字段）
  let dirCode = String(db.direction || '').toUpperCase();
  if (!dirCode) {
    if (db.verdict === 'APPROVE') dirCode = 'LONG';
    else if (db.verdict === 'VETO') dirCode = bearPct >= 58 ? 'SHORT' : 'HOLD';
    else if (bullPct >= bearPct + 8) dirCode = 'CAUTIOUS_LONG';
    else if (bearPct >= bullPct + 8) dirCode = 'CAUTIOUS_SHORT';
    else dirCode = 'HOLD';
  }
  const dirMetaMap = {
    LONG: {
      cls: 'dir-long',
      pillCls: 'debate-pill-red',
      title: loc('方向裁决：建议做多 (BUY / LONG)', 'Direction: BUY / LONG'),
      badge: loc(`核准做多 · ${posPct}% 仓位`, `BUY · ${posPct}% Size`),
    },
    CAUTIOUS_LONG: {
      cls: 'dir-long',
      pillCls: 'pill-warn',
      title: loc('方向裁决：谨慎偏多（轻仓试探）', 'Direction: CAUTIOUS LONG'),
      badge: loc(`轻仓偏多 · ${posPct}% 仓位`, `PROBE LONG · ${posPct}%`),
    },
    HOLD: {
      cls: 'dir-hold',
      pillCls: 'pill-warn',
      title: loc('方向裁决：多空势均力敌 · 建议观望', 'Direction: WAIT / NEUTRAL'),
      badge: loc(`分歧观望 · 最多 ${posPct}% 防守`, `WAIT · Max ${posPct}%`),
    },
    CAUTIOUS_SHORT: {
      cls: 'dir-short',
      pillCls: 'debate-pill-blue',
      title: loc('方向裁决：谨慎偏空（防守减仓）', 'Direction: CAUTIOUS BEARISH'),
      badge: loc(`偏空防守 · 降至 ${posPct}%`, `DEFENSIVE · ${posPct}%`),
    },
    SHORT: {
      cls: 'dir-short',
      pillCls: 'debate-pill-blue',
      title: loc('方向裁决：偏空 / 严禁做多（可观望做空）', 'Direction: BEARISH / NO LONG'),
      badge: loc('风控否决 · 0% 做多仓位', 'VETO · 0% Long'),
    },
  };
  const dirMeta = dirMetaMap[dirCode] || dirMetaMap.HOLD;

  // 若后端仍是旧格式短句，则在前端自动生成清晰可读的操作解读
  let rulingText = String(db.cro_ruling || '').trim();
  if (!rulingText || rulingText.includes('【SCALE_HALF】') || rulingText.includes('【APPROVE】') || rulingText.includes('【VETO】')) {
    if (dirCode === 'LONG') {
      rulingText = loc(
        `红方看多信心（${bullPct.toFixed(1)}%）明显高于蓝方风险（${bearPct.toFixed(1)}%），综合看多胜率 ${calPct.toFixed(1)}%。可顺势做多，建议按标准仓位的 ${posPct}%（${posScale.toFixed(2)}×）分批建仓并设好止损。`,
        `Bull conviction (${bullPct.toFixed(1)}%) clearly outweighs Bear risk (${bearPct.toFixed(1)}%), net win prob ${calPct.toFixed(1)}%. Consider going LONG at ${posPct}% (${posScale.toFixed(2)}x) standard size with stop-loss.`
      );
    } else if (dirCode === 'SHORT') {
      rulingText = loc(
        `蓝方下行风险警戒度高达 ${bearPct.toFixed(1)}%（综合看多胜率仅 ${calPct.toFixed(1)}%），空头力量占优。美股纯现金账户请空仓或减仓避险，严禁抄底接飞刀；合约账户可结合形态关注反弹做空机会。`,
        `Bear risk (${bearPct.toFixed(1)}%) dominates (net long prob ${calPct.toFixed(1)}%). Stay flat or trim in cash equity accounts; perpetuals desks may monitor short entries.`
      );
    } else {
      rulingText = loc(
        `红方看多（${bullPct.toFixed(1)}%）与蓝方风险（${bearPct.toFixed(1)}%）势均力敌，分歧度达 ${entVal.toFixed(2)}、综合看多胜率 ${calPct.toFixed(1)}% 未占优势。此时不建议重仓追多或盲目做空；若已持仓，建议将仓位压缩至标准仓位的 ${posPct}%（${posScale.toFixed(2)}×）防守，等方向明朗再动手。`,
        `Bull (${bullPct.toFixed(1)}%) and Bear (${bearPct.toFixed(1)}%) are tightly split (disagreement ${entVal.toFixed(2)}, net long prob ${calPct.toFixed(1)}%). Avoid heavy directional bets; cap existing exposure to ${posPct}% (${posScale.toFixed(2)}x) until trend clears.`
      );
    }
  }

  const bullItems = (db.bull_thesis || []).map(x => `<li>${escapeHtml(toLocaleZh(x))}</li>`).join('');
  const bearItems = (db.bear_thesis || []).map(x => `<li>${escapeHtml(toLocaleZh(x))}</li>`).join('');
  const fbNote = db.fallback_reason ? `<div style="font-size:11px;color:var(--warn);margin-top:4px">${escapeHtml(loc('已自动回退至 $0 规则思辨：', 'Auto-fallback to $0 quant engine: ') + db.fallback_reason)}</div>` : '';

  arena.innerHTML = `
    <div class="debate-grid">
      <div class="debate-col bull">
        <div class="debate-top-bar"></div>
        <div class="debate-head">
          <span>${loc('红方 · 多头研究员 (看多)', 'Red Team · Bull Researcher')}</span>
          <span class="pill debate-pill-red">${loc('看多置信度', 'Bull Conviction')} ${bullPct.toFixed(1)}%</span>
        </div>
        <div class="debate-body">
          <div class="debate-prob-bar"><div class="debate-prob-fill" style="width:${Math.min(100, bullPct).toFixed(1)}%;background:#e11d48"></div></div>
          <ul class="debate-list">${bullItems}</ul>
        </div>
      </div>
      <div class="debate-col bear">
        <div class="debate-top-bar"></div>
        <div class="debate-head">
          <span>${loc('蓝方 · 做空审计员 (看空/排雷)', 'Blue Team · Bear Short-Seller')}</span>
          <span class="pill debate-pill-blue">${loc('下行风险度', 'Bear Risk')} ${bearPct.toFixed(1)}%</span>
        </div>
        <div class="debate-body">
          <div class="debate-prob-bar"><div class="debate-prob-fill" style="width:${Math.min(100, bearPct).toFixed(1)}%;background:#3b82f6"></div></div>
          <ul class="debate-list">${bearItems}</ul>
        </div>
      </div>
      <div class="debate-col cro">
        <div class="debate-top-bar"></div>
        <div class="debate-head">
          <span>${loc('终审 · 首席风控官 (CRO 仲裁)', 'Chief Risk Officer (Final Ruling)')}</span>
          <span class="pill ${dirMeta.pillCls}">${escapeHtml(dirMeta.badge)}</span>
        </div>
        <div class="debate-body">
          <div class="debate-dir-banner ${dirMeta.cls}">
            <span>${escapeHtml(dirMeta.title)}</span>
            <span style="font-family:var(--font-num)">${posScale.toFixed(2)}×</span>
          </div>
          <div class="debate-ruling-box">${escapeHtml(toLocaleZh(rulingText))}</div>
          <div style="margin-top:auto;padding-top:4px">
            <div style="display:flex;justify-content:space-between;font-size:11.5px;color:var(--muted)">
              <span>${loc('红蓝分歧度（0=一致 · 1=势均力敌）', 'Disagreement (0=Aligned · 1=Split)')}</span>
              <b style="font-family:var(--font-num);color:var(--ink)">${entVal.toFixed(2)}</b>
            </div>
            <div class="entropy-track"><div class="entropy-fill" style="width:${entPct}%;background:${entColor}"></div></div>
            <div style="display:flex;justify-content:space-between;font-size:11.5px;color:var(--muted);margin-top:8px">
              <span>${loc('综合看多胜率', 'Net Long Win Prob')}: <b style="color:var(--ink)">${calPct.toFixed(1)}%</b></span>
              <span>${loc('核准仓位', 'Approved Size')}: <b style="color:var(--ink)">${posPct}% (${posScale.toFixed(2)}×)</b></span>
            </div>
            ${fbNote}
          </div>
        </div>
      </div>
    </div>
    <div class="debate-guide-foot">
      <span><b style="color:#f43f5e">${loc('红方', 'Red')}</b> = ${loc('找上涨与做多理由', 'Bullish upside thesis')}</span>
      <span><b style="color:#60a5fa">${loc('蓝方', 'Blue')}</b> = ${loc('专挑下跌风险与暴雷点', 'Bearish downside & tail risks')}</span>
      <span><b style="color:var(--turbo)">${loc('终审 CRO', 'CRO Ruling')}</b> = ${loc('综合多空胜率与分歧度裁定做多/观望/偏空（胜率 >56% 偏多，<38% 偏空否决，中间或高分歧则轻仓观望；仓位系数 = 标准仓位 × 系数）', 'Fuses Bull & Bear into Long / Wait / Bearish ruling (>56% Long, <38% Veto/Bearish, split = small defensive size; Position Scale = base size × multiplier)')}</span>
    </div>`;
}

function renderLabRmt(rm) {
  const kpiEl = document.getElementById('labRmtKpis');
  const chartEl = document.getElementById('labRmtChart');
  if (!kpiEl || !chartEl || !rm) return;

  const regColor = rm.regime === 'CALM' ? 'gain' : (rm.regime === 'CORRELATION_BREAKDOWN' ? 'loss' : 'warn-c');
  const regAccent = rm.regime === 'CALM' ? 'accent-gain' : (rm.regime === 'CORRELATION_BREAKDOWN' ? 'accent-loss' : 'accent-warn');
  const regTitleMap = {
    CALM: loc('体制平稳', 'Calm Manifold'),
    REGIME_SHIFT: loc('体制漂移预警', 'Regime Shift'),
    CORRELATION_BREAKDOWN: loc('相关性崩塌警报', 'Correlation Breakdown'),
  };
  const regSub = `${regTitleMap[rm.regime] || rm.regime} · ${loc('归一化张力', 'Norm Tension')} ${Number(rm.normalized_geodesic).toFixed(3)}`;

  kpiEl.innerHTML = [
    [
      regAccent,
      loc('SPD 黎曼流形 Fisher-Rao 测地距离', 'SPD Fisher-Rao Geodesic Distance'),
      `<span class="${regColor}">${Number(rm.fisher_rao_distance).toFixed(4)}</span>`,
      regSub,
    ],
    [
      'accent-brand',
      loc('第一主成分市场吸收率 (AR)', 'Market Absorption Ratio (AR)'),
      `${(Number(rm.absorption_ratio) * 100).toFixed(1)}%`,
      `${loc('真实结构因子数', 'True Signal Factors')}: ${rm.n_signal_factors} / ${rm.n_assets}`,
    ],
    [
      'accent-warn',
      loc('Marchenko-Pastur 噪声体占比', 'RMT Noise Bulk Share'),
      `${(Number(rm.rmt_noise_ratio) * 100).toFixed(1)}%`,
      `${loc('随机噪声上界', 'MP Bound')} λ+ = ${Number(rm.lambda_plus).toFixed(3)} (T=${rm.t_obs}, N=${rm.n_assets})`,
    ],
    [
      rm.de_risk_multiplier < 0.99 ? 'accent-warn' : 'accent-gain',
      loc('模拟盘测地防崩塌降仓系数', 'Paper Geodesic De-Risk Scale'),
      `<span class="${rm.de_risk_multiplier < 0.99 ? 'warn-c' : 'gain'}">${Number(rm.de_risk_multiplier).toFixed(2)}×</span>`,
      (rm.symbols || []).join(' · '),
    ],
  ].map(([cls, k, v, sub]) => `<div class="lab-kpi ${cls}"><div class="lab-kpi-k">${k}</div><div class="lab-kpi-v">${v}</div><div class="lab-kpi-sub">${escapeHtml(sub)}</div></div>`).join('');

  const rawE = rm.eigenvalues || [];
  const denE = rm.denoised_eigenvalues || [];
  if (!rawE.length) return;
  const W = _labChartWidth(chartEl);
  const H = 228;
  const padL = 52, padR = 24, padT = 26, padB = 30;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const maxRaw = Math.max(Number(rm.lambda_plus || 1.5) * 1.15, ...rawE);
  const nice = _niceTicks(0, maxRaw * 1.06, 4);
  const maxLam = Math.max(1.0, nice.hi);
  const yAt = (v) => padT + (1 - v / maxLam) * plotH;
  const slotW = plotW / rawE.length;

  let svgInner = '';
  nice.ticks.forEach(tick => {
    if (tick > maxLam + 1e-4) return;
    const yy = yAt(tick).toFixed(1);
    const isZero = tick === 0;
    svgInner += `<line x1="${padL}" y1="${yy}" x2="${W - padR}" y2="${yy}" stroke="${isZero ? 'var(--border-strong)' : 'var(--divider)'}" ${isZero ? '' : 'stroke-dasharray="3,3"'}/>`;
    svgInner += `<text x="${padL - 8}" y="${Number(yy) + 4}" text-anchor="end" fill="var(--muted)" font-size="10.5" font-family="var(--font-num)">${tick.toFixed(1)}</text>`;
  });

  const lamY = yAt(rm.lambda_plus);
  svgInner += `<line x1="${padL}" y1="${lamY.toFixed(1)}" x2="${W - padR}" y2="${lamY.toFixed(1)}" stroke="#d97706" stroke-width="1.8" stroke-dasharray="5,4"/>`;
  const mpBadgeTxt = `${loc('MP 噪声上界', 'MP Noise Bound')} λ+ = ${Number(rm.lambda_plus).toFixed(2)}`;
  svgInner += `<rect x="${(W - padR - 166).toFixed(1)}" y="${Math.max(4, lamY - 22).toFixed(1)}" width="164" height="18" rx="3" fill="#d97706"/><text x="${(W - padR - 84).toFixed(1)}" y="${Math.max(16, lamY - 9.5).toFixed(1)}" text-anchor="middle" fill="#ffffff" font-size="10" font-weight="700" font-family="var(--font-num)">${escapeHtml(mpBadgeTxt)}</text>`;

  rawE.forEach((ev, i) => {
    const cx = padL + (i + 0.5) * slotW;
    const bw = Math.max(14, Math.min(36, slotW * 0.34));
    const denVal = denE[i] ?? ev;
    const yRaw = yAt(ev);
    const yDen = yAt(denVal);
    const hRaw = Math.max(2, H - padB - yRaw);
    const hDen = Math.max(2, H - padB - yDen);
    const isSig = ev > rm.lambda_plus;
    const tipRaw = `λ${i + 1} ${loc('原始特征值', 'Raw Eigenvalue')}: ${Number(ev).toFixed(3)}`;
    const tipDen = `λ${i + 1} ${loc('RMT 去噪后', 'RMT Denoised')}: ${Number(denVal).toFixed(3)}`;
    svgInner += `<rect x="${(cx - bw - 2).toFixed(1)}" y="${yRaw.toFixed(1)}" width="${bw.toFixed(1)}" height="${hRaw.toFixed(1)}" rx="2" fill="${isSig ? 'var(--brand)' : 'var(--muted)'}" opacity="0.42"><title>${escapeHtml(tipRaw)}</title></rect>`;
    svgInner += `<rect x="${(cx + 2).toFixed(1)}" y="${yDen.toFixed(1)}" width="${bw.toFixed(1)}" height="${hDen.toFixed(1)}" rx="2" fill="${isSig ? 'var(--gain)' : '#3b82f6'}" opacity="0.90"><title>${escapeHtml(tipDen)}</title></rect>`;
    const topLabelY = Math.min(yRaw, yDen) - 5;
    svgInner += `<text x="${cx.toFixed(1)}" y="${Math.max(padT - 4, topLabelY).toFixed(1)}" text-anchor="middle" fill="${isSig ? 'var(--ink)' : 'var(--muted)'}" font-size="10.5" font-weight="${isSig ? '700' : '500'}" font-family="var(--font-num)">${Number(denVal).toFixed(2)}</text>`;
    svgInner += `<text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="var(--muted)" font-size="11" font-family="var(--font-num)">λ${i + 1}</text>`;
  });

  chartEl.innerHTML = `
    <svg width="100%" height="${H}" viewBox="0 0 ${W} ${H}" style="display:block">
      ${svgInner}
    </svg>
    <div class="lab-chart-foot">
      <div class="lab-legend">
        <span><i style="width:10px;height:10px;border-radius:2px;background:var(--muted);opacity:0.55;display:inline-block"></i>${loc('原始样本相关特征值 (含伪噪声)', 'Raw Sample Eigenvalues')}</span>
        <span><i style="width:10px;height:10px;border-radius:2px;background:var(--gain);display:inline-block"></i>${loc('RMT 收缩去噪后特征值 (主成分+噪声压缩，迹守恒)', 'RMT Denoised Eigenvalues (Trace Preserved)')}</span>
        <span><i class="line-swatch dashed" style="color:#d97706"></i>${loc('Marchenko-Pastur 随机噪声上界 λ+', 'Marchenko-Pastur Noise Upper Bound λ+')}</span>
      </div>
      <span>${loc('SPD 黎曼流形测地距比较近期 20 日与基准 44 日协方差结构漂移', 'SPD Fisher-Rao Geodesic Measures 20D vs 44D Covariance Drift')}</span>
    </div>`;
}

async function runLabOverfit(forceRun = true) {
  const btn = document.getElementById('btnRunOverfit');
  if (btn) btn.disabled = true;
  try {
    const { res, data } = await postJsonApi('/api/lab/overfit', { force_run: Boolean(forceRun) });
    if (res.ok && data && data.overfit) {
      _labState.overfit = data.overfit;
      renderLabOverfit(data.overfit);
    }
  } catch (_) {} finally {
    if (btn) btn.disabled = false;
  }
}

function renderLabOverfit(ov) {
  const kpiEl = document.getElementById('labOverfitKpis');
  const chartEl = document.getElementById('labOverfitChart');
  const winEl = document.getElementById('labOverfitWindowPill');
  const dynEl = document.getElementById('labOverfitDynPill');
  if (!kpiEl || !chartEl || !ov) return;

  const comp = ov.comparison || {};
  const fx = comp.hindsight_fixed_20 || {};
  const dy = comp.causal_dynamic_top20 || {};
  const qqq = comp.qqq_benchmark || {};
  const hc = ov.haircut || {};
  const dsr = ov.deflated_sharpe || {};
  const sm = ov.summary || {};
  const du = ov.dynamic_universe || {};

  if (winEl) {
    const srcTag = ov.data_source === 'pre2025_pit_parquet' ? 'pre2025 PIT' : String(ov.data_source || 'PIT');
    winEl.textContent = `${srcTag} · 2018–2024 · N=${dsr.n_trials || 36} · ${loc('零 Holdout', 'Zero Holdout')}`;
  }
  if (dynEl) {
    const on = du.enabled !== false;
    dynEl.className = 'pill ' + (on ? 'pill-gain' : 'pill-warn');
    dynEl.textContent = on
      ? `${loc('无后视镜动态池已开启', 'Dynamic Rolling ON')} · ${du.month_key || ''}`
      : loc('动态选池已暂停（固定 20 股）', 'Dynamic Pool Paused (Fixed-20)');
  }

  const dsrProbPct = Number(dsr.dsr_pct || 0);
  const dsrColor = dsrProbPct >= 80 ? 'gain' : (dsrProbPct >= 40 ? 'warn-c' : 'loss');
  const dsrAccent = dsrProbPct >= 80 ? 'accent-gain' : (dsrProbPct >= 40 ? 'accent-warn' : 'accent-loss');
  const avgPlat = Number(sm.avg_plateau_score || 0);
  const platColor = avgPlat >= 80 ? 'gain' : (avgPlat >= 60 ? 'warn-c' : 'loss');
  const platAccent = avgPlat >= 80 ? 'accent-gain' : (avgPlat >= 60 ? 'accent-warn' : 'accent-loss');

  kpiEl.innerHTML = [
    [
      'accent-gain',
      loc('无后视镜动态池 CAGR / 夏普', 'Causal Dynamic-20 CAGR / Sharpe'),
      `<span class="gain">${Number(dy.cagr_pct || 0) >= 0 ? '+' : ''}${Number(dy.cagr_pct || 0).toFixed(2)}%</span> <span style="font-size:13px;color:var(--ink-2)">(${Number(dy.sharpe || 0).toFixed(2)})</span>`,
      `${loc('同期 QQQ', 'QQQ')} ${Number(qqq.cagr_pct || 0) >= 0 ? '+' : ''}${Number(qqq.cagr_pct || 0).toFixed(2)}% (${Number(qqq.sharpe || 0).toFixed(2)}) · MDD ${Number(dy.mdd_pct || 0).toFixed(1)}%`,
    ],
    [
      'accent-warn',
      loc('后视镜幸存者水分差 (固定-动态)', 'Survivorship Bias Haircut'),
      `<span class="warn-c">${Number(hc.cagr_haircut_pct || 0) >= 0 ? '+' : ''}${Number(hc.cagr_haircut_pct || 0).toFixed(2)}%</span>`,
      `${loc('固定池', 'Fixed-20')} +${Number(fx.cagr_pct || 0).toFixed(1)}% · ${loc('夏普保留率', 'Sharpe Retention')} ${Number(hc.sharpe_retention_pct || 0).toFixed(1)}%`,
    ],
    [
      dsrAccent,
      loc(`缩水夏普检验 DSR (N=${dsr.n_trials || 36})`, `Deflated Sharpe DSR (N=${dsr.n_trials || 36})`),
      `<span class="${dsrColor}">${dsrProbPct.toFixed(1)}%</span>`,
      `z=${Number(dsr.z_score || 0) >= 0 ? '+' : ''}${Number(dsr.z_score || 0).toFixed(2)} · SR0=${Number(dsr.expected_max_null_sharpe || 0).toFixed(2)} · Skew ${Number(dsr.skewness || 0).toFixed(2)}`,
    ],
    [
      platAccent,
      loc('参数 ±20% 高原平均稳健分', 'Parameter ±20% Plateau Score'),
      `<span class="${platColor}">${avgPlat.toFixed(1)}%</span>`,
      `${loc('稳健高原', 'Robust')} ${sm.robust_count || 0}/${sm.total_core_params || 8} · ${loc('脆弱悬崖', 'Fragile')} ${sm.fragile_count || 0} · DOF ${sm.occam_active_dof || 8}/${sm.occam_total_fields || 37}`,
    ],
  ].map(([cls, k, v, sub]) => `<div class="lab-kpi ${cls}"><div class="lab-kpi-k">${k}</div><div class="lab-kpi-v">${v}</div><div class="lab-kpi-sub">${escapeHtml(sub)}</div></div>`).join('');

  const compCards = [
    [
      loc('后视镜固定 20 股池 (含幸存者偏见)', 'Hindsight Fixed-20 (Survivorship Biased)'),
      `<span class="pill pill-warn">${loc('对照基线', 'Biased Ref')}</span>`,
      `CAGR <b style="color:var(--ink)">${Number(fx.cagr_pct || 0) >= 0 ? '+' : ''}${Number(fx.cagr_pct || 0).toFixed(2)}%</b> · Sharpe <b>${Number(fx.sharpe || 0).toFixed(3)}</b> · MDD <b>${Number(fx.mdd_pct || 0).toFixed(2)}%</b>`,
    ],
    [
      loc('无后视镜月度动态 Top-20 (严格 <t 收盘)', 'Zero-Hindsight Dynamic Top-20 (Causal <t)'),
      `<span class="pill pill-gain">${loc('真实现金流', 'Unbiased PIT')}</span>`,
      `CAGR <b style="color:var(--gain)">${Number(dy.cagr_pct || 0) >= 0 ? '+' : ''}${Number(dy.cagr_pct || 0).toFixed(2)}%</b> · Sharpe <b style="color:var(--gain)">${Number(dy.sharpe || 0).toFixed(3)}</b> · MDD <b>${Number(dy.mdd_pct || 0).toFixed(2)}%</b>`,
    ],
    [
      loc('QQQ 纳指 100 同期买入持有', 'QQQ Nasdaq-100 Buy & Hold'),
      `<span class="pill pill-info">${loc('大盘对照', 'Benchmark')}</span>`,
      `CAGR <b>${Number(qqq.cagr_pct || 0) >= 0 ? '+' : ''}${Number(qqq.cagr_pct || 0).toFixed(2)}%</b> · Sharpe <b>${Number(qqq.sharpe || 0).toFixed(3)}</b> · MDD <b style="color:var(--loss)">${Number(qqq.mdd_pct || 0).toFixed(2)}%</b>`,
    ],
  ].map(([ttl, badge, metrics]) => `
    <div class="overfit-comp-box">
      <div class="overfit-comp-hd"><span>${escapeHtml(ttl)}</span>${badge}</div>
      <div class="overfit-comp-metrics">${metrics}</div>
    </div>`).join('');

  const plateaus = Array.isArray(ov.parameter_plateaus) ? ov.parameter_plateaus : [];
  const rowsHtml = plateaus.map(p => {
    const lbl = isNonZhLang() ? (p.label_en || p.param) : toLocaleZh(p.label_zh || p.param);
    const pts = Array.isArray(p.points) ? p.points : [];
    const sc = Number(p.plateau_score || 0);
    const st = String(p.status || 'ROBUST_PLATEAU');
    const stCls = st === 'ROBUST_PLATEAU' ? 'pill-gain' : (st === 'MODERATE_SLOPE' ? 'pill-warn' : 'pill-loss');
    const stTxt = st === 'ROBUST_PLATEAU'
      ? loc('稳健高原', 'ROBUST')
      : (st === 'MODERATE_SLOPE' ? loc('温和斜坡', 'MODERATE') : loc('脆弱悬崖', 'FRAGILE'));
    const barColor = st === 'ROBUST_PLATEAU' ? 'var(--gain)' : (st === 'MODERATE_SLOPE' ? 'var(--warn)' : 'var(--loss)');

    // 内嵌迷你高原曲线 SVG (96 x 24)
    const shVals = pts.map(pt => Number(pt.sharpe || 0));
    const minS = Math.min(...shVals, 0.4);
    const maxS = Math.max(...shVals, minS + 0.3);
    const spanS = Math.max(0.15, maxS - minS);
    const sparkPts = shVals.map((sv, idx) => {
      const sx = 6 + (idx / Math.max(1, shVals.length - 1)) * 84;
      const sy = 20 - ((sv - minS) / spanS) * 15;
      return [sx.toFixed(1), sy.toFixed(1), idx === 2];
    });
    const polyPts = sparkPts.map(x => `${x[0]},${x[1]}`).join(' ');
    const dotsSvg = sparkPts.map(([sx, sy, isCenter]) =>
      `<circle cx="${sx}" cy="${sy}" r="${isCenter ? '3' : '2'}" fill="${isCenter ? 'var(--brand)' : barColor}"/>`
    ).join('');
    const sparkSvg = `<svg width="96" height="24" viewBox="0 0 96 24" style="display:block"><polyline fill="none" stroke="${barColor}" stroke-width="1.6" points="${polyPts}"/>${dotsSvg}</svg>`;

    const cells = pts.map((pt, idx) => {
      const sVal = Number(pt.sharpe || 0);
      const isBase = idx === 2;
      return `<td style="font-family:var(--font-num);${isBase ? 'font-weight:700;color:var(--brand)' : 'color:var(--ink-2)'}" title="${escapeHtml(String(pt.value))} | CAGR ${Number(pt.cagr_pct || 0).toFixed(1)}%">${sVal.toFixed(2)}</td>`;
    }).join('');

    return `<tr>
      <td><div style="font-weight:600;color:var(--ink)">${escapeHtml(lbl)}</div><div style="font-size:10.5px;color:var(--muted);font-family:var(--font-num)">${escapeHtml(p.param)} = ${escapeHtml(String(p.base_value))}</div></td>
      ${cells}
      <td>${sparkSvg}</td>
      <td><span class="overfit-score-bar"><span class="overfit-score-fill" style="width:${Math.min(100, Math.max(4, sc)).toFixed(0)}%;background:${barColor}"></span></span><b style="font-family:var(--font-num)">${sc.toFixed(1)}%</b></td>
      <td><span class="pill ${stCls}">${escapeHtml(stTxt)}</span></td>
    </tr>`;
  }).join('');

  chartEl.innerHTML = `
    <div class="overfit-comp-row">${compCards}</div>
    <div style="overflow-x:auto">
      <table class="overfit-plat-table">
        <thead>
          <tr>
            <th>${loc('正交核心参数 (奥卡姆 8 维)', 'Core Orthogonal Param (Occam 8-DOF)')}</th>
            <th>-20%</th><th>-10%</th><th>0% (${loc('基准', 'Base')})</th><th>+10%</th><th>+20%</th>
            <th>${loc('高原形状', 'Plateau Shape')}</th>
            <th>${loc('稳健得分', 'Plateau Score')}</th>
            <th>${loc('判定', 'Status')}</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    </div>
    <div class="lab-chart-foot">
      <span>${loc(`动态滚动池在 2018–2024 共 ${sm.dynamic_months || 84} 个交易月累计轮动纳入 ${sm.unique_symbols_selected || 95} 只不同个股，月平均换池 ${Number(sm.avg_monthly_turnover_pct || 0).toFixed(1)}%。`, `Dynamic pool covered ${sm.dynamic_months || 84} months across ${sm.unique_symbols_selected || 95} distinct stocks (${Number(sm.avg_monthly_turnover_pct || 0).toFixed(1)}% avg monthly turnover).`)}</span>
      <span>${loc('已收敛最短换仓持有期 3D→5D 与分差 20→24；样本外需跑满 3 个月 (60 交易日) 真实模拟盘验真。', 'Converged min hold 3D->5D & score gap 20->24; 3-month (60d) forward paper run remains final OOS arbiter.')}</span>
    </div>`;
}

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
    return ['overview', 'signals', 'lab', 'research_os', 'trading', 'logs'].includes(v) ? v : 'overview';
  } catch (_) {
    return 'overview';
  }
})();

function switchTradfiView(view, persist) {
  const isBeginner = document.documentElement.getAttribute('data-ui-mode') === 'beginner';
  let clean = ['overview', 'signals', 'risk_center', 'lab', 'research_os', 'trading', 'logs'].includes(view) ? view : 'overview';
  if (isBeginner && clean === 'lab') clean = 'overview';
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
  const industrialCard = document.getElementById('industrialQuantCard');
  if (usTop) usTop.style.display = isImmersive ? 'none' : 'block';
  if (usBot) usBot.style.display = isImmersive ? 'none' : 'block';
  if (radarWrap) radarWrap.style.display = isImmersive ? 'none' : 'block';
  if (rosView) rosView.style.display = isRos ? 'block' : 'none';
  if (tradeView) tradeView.style.display = isTrading ? 'block' : 'none';
  if (riskView) riskView.style.display = isRisk ? 'block' : 'none';
  if (survivalCard) survivalCard.style.display = isImmersive ? 'none' : '';
  if (industrialCard) industrialCard.style.display = isImmersive ? 'none' : '';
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
  } else if (clean === 'lab' && typeof loadLabOverview === 'function') {
    loadLabOverview();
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
  const rosView = document.getElementById('partitionResearchOsView');
  const tradeView = document.getElementById('partitionTradingView');
  const riskView = document.getElementById('partitionRiskCenterView');
  const radarWrap = document.getElementById('radarSectionWrap');
  const survivalCard = document.getElementById('survivalDisciplineCard');
  const industrialCard = document.getElementById('industrialQuantCard');

  if (partSeg) partSeg.style.display = isCrypto ? 'inline-flex' : 'none';
  if (tradfiSeg) tradfiSeg.style.display = isCrypto ? 'none' : 'inline-flex';
  if (tradfiBadge) tradfiBadge.style.display = 'none';

  if (!isCrypto) {
    document.documentElement.dataset.subtab = 'tradfi';
    const isBeginner = document.documentElement.getAttribute('data-ui-mode') === 'beginner';
    if (isBeginner && _curTradfiView === 'lab') _curTradfiView = 'overview';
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
    if (rosView) rosView.style.display = isRosTf ? 'block' : 'none';
    if (tradeView) tradeView.style.display = isTradeTf ? 'block' : 'none';
    if (riskView) riskView.style.display = isRiskTf ? 'block' : 'none';
    if (radarWrap) radarWrap.style.display = isImmTf ? 'none' : 'block';
    if (survivalCard) survivalCard.style.display = isImmTf ? 'none' : '';
    if (industrialCard) industrialCard.style.display = isImmTf ? 'none' : '';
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
      if (savedCv === 'crypto_lab' || savedCv === 'risk_center' || savedCv === 'research_os' || savedCv === 'trading') _curCryptoSubTab = savedCv;
    } catch (_) {}
  }
  const sub = ['prediction', 'crypto_lab', 'risk_center', 'research_os', 'trading', 'derivatives'].includes(_curCryptoSubTab) ? _curCryptoSubTab : 'derivatives';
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
  const isImm = isRos || isTrading || isRisk;
  document.documentElement.dataset.subtab = sub;
  document.documentElement.dataset.immersive = isImm ? '1' : '0';
  if (cyView) cyView.style.display = (isPred || isImm) ? 'none' : 'block';
  if (prView) prView.style.display = isPred ? 'block' : 'none';
  if (rosView) rosView.style.display = isRos ? 'block' : 'none';
  if (tradeView) tradeView.style.display = isTrading ? 'block' : 'none';
  if (riskView) riskView.style.display = isRisk ? 'block' : 'none';
  if (radarWrap) radarWrap.style.display = (isPred || isImm) ? 'none' : 'block';
  if (survivalCard) survivalCard.style.display = (isPred || isImm) ? 'none' : '';
  if (industrialCard) industrialCard.style.display = (isPred || isImm) ? 'none' : '';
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
  if (sub === 'derivatives' && typeof window.syncKlineContextFromDashboard === 'function') {
    const cPos = (_cryptoOmniCache && _cryptoOmniCache.alpha_x && _cryptoOmniCache.alpha_x.positions)
      ? Object.keys(_cryptoOmniCache.alpha_x.positions)
      : [];
    window.syncKlineContextFromDashboard({ cryptoVenue: _activeVenueId, cryptoPositions: cPos });
    if (typeof window.resizeActiveKlineChart === 'function') {
      window.requestAnimationFrame(() => window.resizeActiveKlineChart('crypto'));
    }
  } else if (sub === 'crypto_lab') {
    if (typeof loadChronosTelemetry === 'function') loadChronosTelemetry(false);
    if (typeof loadHypothesisRegistry === 'function') loadHypothesisRegistry('crypto', false);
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
  const clean = ['prediction', 'crypto_lab', 'risk_center', 'research_os', 'trading', 'derivatives'].includes(subTab) ? subTab : 'derivatives';
  _curCryptoSubTab = clean;
  try { sessionStorage.setItem('pq-crypto-view', clean); } catch (_) {}
  try { localStorage.setItem('pq-crypto-view', clean); } catch (_) {}
  applyDomainAndSubTabDom(true);
  if (persist && typeof window.scrollTo === 'function') {
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }
  if (persist && clean !== 'research_os' && clean !== 'trading' && clean !== 'risk_center') {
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
    const mapC = { '1': 'derivatives', '2': 'crypto_lab', '3': 'risk_center', '4': 'research_os', '5': 'trading', '6': 'prediction' };
    if (mapC[ev.key]) switchCryptoSubTab(mapC[ev.key], true);
  } else {
    const mapT = { '1': 'overview', '2': 'signals', '3': 'risk_center', '4': 'lab', '5': 'research_os', '6': 'trading', '7': 'logs' };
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

async function setFuturesLeverage(lev) {
  _levUserPinned = true;
  if (String(lev) === 'auto') {
    _curFuturesLevMode = 'auto';
    syncFuturesLevButtons();
    try {
      await postJsonApi('/api/settings', {
        config: {
          crypto_leverage_mode: 'auto',
          futures_allow_high_leverage_sandbox: true,
        },
      });
      loadCryptoOmni();
    } catch (_e) {}
    return;
  }
  const clamped = Math.max(1, Math.min(125, Math.round(Number(lev) || 3)));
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

function switchCryptoPool(pool) {
  _poolUserPinned = true;
  _curCryptoPool = pool;
  syncCryptoPoolButtons();
  scanCryptoOmni(false);
}

let _pulseArbCache = null;
let _pulseArbLoading = false;

async function loadCryptoOmni() {
  try {
    const qs = new URLSearchParams();
    if (_activeVenueId) qs.set('venue', _activeVenueId);
    if (_curCryptoPool) qs.set('pool', _curCryptoPool);
    const res = await fetch('/api/crypto/omni?' + qs.toString(), { cache: 'no-store' });
    const d = await readJsonSafe(res);
    if (res.ok && d && d.ok) {
      _cryptoOmniCache = d;
      if (d.exchange_profile) _activeExchangeProfile = d.exchange_profile;
      renderCryptoOmni(d);
    }
  } catch (_e) {}
  if (!_pulseArbCache && !_pulseArbLoading) {
    runPulseArbScan();
  }
  if (!_chronosCache && !_chronosLoading) {
    loadChronosTelemetry(false);
  }
  loadHypothesisRegistry('crypto', false);
}

async function loadChronosTelemetry(force = false) {
  if (_chronosLoading) return;
  const box = document.getElementById('chronosTensorBox');
  _chronosLoading = true;
  if (box && !_chronosCache && force) {
    box.innerHTML = `<div class="empty">${loc('正在同步三所 Hawkes 传递熵与强平级联势能场…', 'Syncing 3-venue Hawkes transfer entropy & liquidation cascade field...')}</div>`;
  }
  try {
    const qs = new URLSearchParams();
    if (_activeVenueId) qs.set('venue', _activeVenueId);
    const res = await fetch('/api/crypto/chronos?' + qs.toString(), { cache: 'no-store' });
    const data = await readJsonSafe(res);
    if (res.ok && data && data.ok) {
      _chronosCache = data;
      renderChronosCard(data);
    }
  } catch (_err) {}
  finally {
    _chronosLoading = false;
  }
}

async function runChronosBenchmarkNow() {
  const btn = document.getElementById('btnRunChronosBench');
  const box = document.getElementById('chronosTensorBox');
  if (btn) btn.disabled = true;
  try {
    const { res, data } = await postJsonApi('/api/crypto/chronos/benchmark', {});
    if (!res.ok || !data || !data.ok) {
      throw new Error((data && data.error) || loc('消融验收运行失败', 'Ablation benchmark failed'));
    }
    if (!_chronosCache) {
      await loadChronosTelemetry(false);
    }
    if (_chronosCache) {
      _chronosCache.benchmark_summary = data;
      renderChronosCard(_chronosCache);
    }
  } catch (err) {
    if (box) box.innerHTML = `<div class="empty loss">${escapeHtml(String((err && err.message) || err))}</div>`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderChronosCard(d) {
  const box = document.getElementById('chronosTensorBox');
  if (!box || !d) return;
  const shares = d.global_information_shares || {};
  const bnPct = Math.round(Number(shares.binance || 0.34) * 100);
  const okxPct = Math.round(Number(shares.okx || 0.33) * 100);
  const byPct = Math.max(0, 100 - bnPct - okxPct);
  const leader = String(d.global_leader_venue || 'binance').toUpperCase();

  const bench = d.benchmark_summary || {};
  const wal = bench.kernel_wal_benchmark || {};
  const shd = bench.hawkes_shield_ablation || {};
  const prf = bench.statistical_proof || {};
  const comp = Array.isArray(bench.ablation_comparison) ? bench.ablation_comparison : [];
  const v2Row = comp.find(r => r.engine_id === 'prism_chronos_v2') || {};
  const allPass = Boolean(bench.all_gates_passed);
  const simInfo = (bench && typeof bench.simulation === 'object' && bench.simulation) ? bench.simulation : {};

  const writeM = (Number(wal.write_throughput_eps || 0) / 1e6).toFixed(2);
  const verM = (Number(wal.verify_throughput_eps || 0) / 1e6).toFixed(2);
  const savePct = Number(wal.space_saving_pct || 0).toFixed(1);
  const advRed = Number(shd.adverse_selection_reduction_pct || 0).toFixed(2);
  const rows = Array.isArray(d.rows) ? d.rows : [];
  const _fmtPx = (v) => {
    const n = Number(v || 0);
    if (!Number.isFinite(n) || n <= 0) return '-';
    if (n >= 100) return n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (n >= 1) return n.toFixed(4);
    return n.toFixed(5);
  };

  const regimeLabel = (reg) => {
    const map = {
      SUPERCRITICAL_UP: loc('超临界逼空雪崩', 'SUPERCRITICAL UP'),
      SUPERCRITICAL_DOWN: loc('超临界踩踏雪崩', 'SUPERCRITICAL DOWN'),
      EXHAUSTION_LONG_REV: loc('多头出清真空反抽', 'LONG EXHAUSTION REV'),
      EXHAUSTION_SHORT_REV: loc('空头出清真空回落', 'SHORT EXHAUSTION REV'),
      SUBCRITICAL_NEUTRAL: loc('亚临界均衡态', 'SUBCRITICAL EQ'),
    };
    return map[reg] || String(reg || '-');
  };
  const regimePill = (reg) => {
    if (reg === 'SUPERCRITICAL_UP' || reg === 'EXHAUSTION_LONG_REV') return 'pill-gain';
    if (reg === 'SUPERCRITICAL_DOWN' || reg === 'EXHAUSTION_SHORT_REV') return 'pill-loss';
    return 'pill-mute';
  };

  let html = `<div class="chronos-body">
    <div class="lab-kpi-grid">
      <div class="lab-kpi accent-brand">
        <div class="lab-kpi-k">${loc('64B .pqwal 零拷贝内核吞吐', '64B .pqwal Zero-Copy Throughput')}</div>
        <div class="lab-kpi-v">${writeM}M / ${verM}M eps</div>
        <div class="lab-kpi-sub">${loc(`较 JSON 省 ${savePct}% · HLC Bit-Exact 100%`, `-${savePct}% vs JSON · HLC Bit-Exact 100%`)}</div>
      </div>
      <div class="lab-kpi accent-warn">
        <div class="lab-kpi-k">${loc('跨所传递熵信息主导权', 'Cross-Venue TE Price Leader')}</div>
        <div class="lab-kpi-v">${escapeHtml(leader)} (${Math.max(bnPct, okxPct, byPct)}%)</div>
        <div class="lab-kpi-sub">
          BN ${bnPct}% · OKX ${okxPct}% · BY ${byPct}%
          <div class="chronos-share-bar">
            <div class="chronos-share-seg" style="width:${bnPct}%;background:var(--brand)"></div>
            <div class="chronos-share-seg" style="width:${okxPct}%;background:var(--teal)"></div>
            <div class="chronos-share-seg" style="width:${byPct}%;background:var(--warn)"></div>
          </div>
        </div>
      </div>
      <div class="lab-kpi accent-gain">
        <div class="lab-kpi-k">${loc('跨所 Hawkes 反狙击毒流缩减', 'Hawkes Anti-Snipe Shield')}</div>
        <div class="lab-kpi-v" style="color:var(--gain)">-${advRed}%</div>
        <div class="lab-kpi-sub">${loc(`毒单成交 ${shd.naive_toxic_fills ?? '-'} → ${shd.shielded_toxic_fills ?? '-'} 笔`, `Toxic fills ${shd.naive_toxic_fills ?? '-'} -> ${shd.shielded_toxic_fills ?? '-'}`)}</div>
      </div>
      <div class="lab-kpi ${allPass ? 'accent-gain' : 'accent-loss'}">
        <div class="lab-kpi-k">${loc('合成行情压力测试 Sharpe / 统计门禁', 'Synthetic-Market Stress Sharpe & Gate')}</div>
        <div class="lab-kpi-v" style="color:${allPass ? 'var(--gain)' : 'var(--loss)'}">${v2Row.sharpe_ratio !== undefined ? Number(v2Row.sharpe_ratio).toFixed(2) : '-'} · ${allPass ? 'PASS' : 'CHECK'}</div>
        <div class="lab-kpi-sub">Bootstrap p=${prf.bootstrap_p_vs_alpha_x_v1 ?? 0} · DSR ${Math.round(Number(prf.chronos_dsr_confidence || 1) * 100)}%${simInfo.is_synthetic ? loc(' · 合成仿真（非真实 OOS）', ' · synthetic sim, not real OOS') : ''}</div>
      </div>
    </div>`;

  if (rows.length) {
    html += `<div class="chronos-subhead">
      <span>${loc('三元微观张量实时监控矩阵（跨所影子公允价 · 强平级联临界比 R_cas · OU 费率半衰期）', 'Live 3-Factor Microstructure Tensor Matrix (Shadow Fair Px · Cascade R_cas · OU Half-Life)')}</span>
      <span class="pill pill-info">${escapeHtml(String(d.target_venue || 'binance').toUpperCase())}</span>
    </div>
    <div class="table-box"><table class="chronos-table"><thead><tr>
      <th>${loc('合约标的', 'Contract')}</th>
      <th class="num">${loc('影子公允价 / 错价', 'Shadow Px / Disloc')}</th>
      <th class="ctr">${loc('强平级联相变态', 'Cascade Phase')}</th>
      <th class="num">${loc('临界比 R_up / R_dn', 'R_up / R_dn')}</th>
      <th class="num">${loc('近场多/空强平簇峰', 'Long / Short Liq Peak')}</th>
      <th class="num">${loc('OU 费率半衰期 / 开仓带', 'OU Half-Life / Entry')}</th>
      <th class="ctr">${loc('张量净优 / 信号', 'Net Edge / Signal')}</th>
    </tr></thead><tbody>`;
    for (const r of rows) {
      const dis = Number(r.dislocation_bps || 0);
      const edge = Number(r.posterior_edge_bps || 0);
      const act = String(r.tensor_action || 'HOLD');
      const actCls = act === 'LONG' ? 'pill-gain' : (act === 'SHORT' ? 'pill-loss' : 'pill-mute');
      html += `<tr>
        <td><b>${escapeHtml(r.symbol)}</b> <span style="font-size:11px;color:var(--muted)">L:${escapeHtml(String(r.leader_venue || '').toUpperCase())}</span></td>
        <td class="num"><span style="font-family:var(--font-code)">$${_fmtPx(r.shadow_fair_price)}</span> <span class="${dis >= 0 ? 'gain' : 'loss'}" style="font-size:11.5px">(${dis >= 0 ? '+' : ''}${dis.toFixed(2)}bp)</span></td>
        <td class="ctr"><span class="pill ${regimePill(r.cascade_regime)}">${escapeHtml(regimeLabel(r.cascade_regime))}</span></td>
        <td class="num" style="font-family:var(--font-code)">${Number(r.criticality_up || 0).toFixed(2)} / ${Number(r.criticality_down || 0).toFixed(2)}</td>
        <td class="num" style="font-family:var(--font-code);font-size:11.5px;color:var(--ink-2)">$${_fmtPx(r.long_liq_peak_px)} / $${_fmtPx(r.short_liq_peak_px)}</td>
        <td class="num" style="font-family:var(--font-code)">${Number(r.ou_half_life_h || 0).toFixed(1)}h / ${Number(r.ou_entry_bps || 0).toFixed(1)}bp</td>
        <td class="ctr"><span class="${edge >= 0 ? 'gain' : 'loss'}" style="font-family:var(--font-code);margin-right:4px">${edge >= 0 ? '+' : ''}${edge.toFixed(1)}bp</span><span class="pill ${actCls}">${escapeHtml(act)}</span></td>
      </tr>`;
    }
    html += `</tbody></table></div>`;
  }

  if (comp.length) {
    html += `<div class="chronos-subhead">
      <span>${loc(`三代加密引擎零未来函数样本外消融验收对照（${bench.seeds_count || 5} 组独立种子 × ${bench.oos_bars_per_seed || 420} 周期 = ${bench.total_oos_bars || 2100} 样本外周期，全额扣除双边费率/点差/8h资金费率）`, `Zero-Lookahead Out-of-Sample Ablation Benchmark (${bench.seeds_count || 5} Seeds × ${bench.oos_bars_per_seed || 420} Bars = ${bench.total_oos_bars || 2100} OOS Bars, Net of Fees/Spread/Funding)`)}</span>
      <span class="pill ${allPass ? 'pill-gain' : 'pill-warn'}">${allPass ? loc('7/7 硬指标验收全通过', '7/7 GATES PASSED') : loc('待复核', 'CHECK')}</span>
    </div>
    <div class="table-box"><table class="chronos-table"><thead><tr>
      <th>${loc('引擎代际架构', 'Engine Architecture')}</th>
      <th class="num">${loc('样本外净收益率', 'OOS Net Return')}</th>
      <th class="num">${loc('年化 Sharpe', 'Ann. Sharpe')}</th>
      <th class="num">${loc('Sortino', 'Sortino')}</th>
      <th class="num">${loc('Calmar 收益回撤比', 'Calmar Ratio')}</th>
      <th class="num">${loc('最大回撤', 'Max Drawdown')}</th>
      <th class="num">${loc('周期胜率', 'Bar Win Rate')}</th>
      <th class="ctr">${loc('DSR 防过拟合', 'DSR Confidence')}</th>
    </tr></thead><tbody>`;
    for (const c of comp) {
      const isV2 = c.engine_id === 'prism_chronos_v2';
      const ret = Number(c.mean_net_return_pct || 0);
      const lbl = isNonZhLang() ? (c.label_en || c.engine_id) : (_curLang === 'zh-TW' ? toZhTW(c.label_zh || c.engine_id) : (c.label_zh || c.engine_id));
      html += `<tr style="${isV2 ? 'background:var(--brand-bg);font-weight:600;' : ''}">
        <td>${escapeHtml(lbl)}</td>
        <td class="num ${ret >= 0 ? 'gain' : 'loss'}">${ret >= 0 ? '+' : ''}${ret.toFixed(2)}%</td>
        <td class="num">${Number(c.sharpe_ratio || 0).toFixed(2)}</td>
        <td class="num">${Number(c.sortino_ratio || 0).toFixed(2)}</td>
        <td class="num">${Number(c.calmar_ratio || 0).toFixed(2)}</td>
        <td class="num loss">-${Number(c.max_drawdown_pct || 0).toFixed(2)}%</td>
        <td class="num">${Number(c.bar_win_rate_pct || 0).toFixed(1)}%</td>
        <td class="ctr"><span class="pill ${Number(c.deflated_sharpe_ratio || 0) >= 0.9 ? 'pill-gain' : 'pill-loss'}">${(Number(c.deflated_sharpe_ratio || 0) * 100).toFixed(1)}%</span></td>
      </tr>`;
    }
    html += `</tbody></table></div>`;
  }

  html += `</div>`;
  pqSetHtml(box, html);
}

async function scanCryptoOmni(useLlm) {
  const meta = document.getElementById('cryptoScanMeta');
  const exName = _activeExchangeLabel();
  if (meta) meta.textContent = loc(`正在从 ${exName} 衍生品接口抓取行情矩阵…`, `Fetching live ${exName} derivatives matrix...`);
  try {
    const { res, data: d } = await postJsonApi('/api/crypto/scan', {
      venue: _activeVenueId || undefined,
      pool_mode: _curCryptoPool,
      use_llm: Boolean(useLlm),
      limit: 12,
    });
    if (!res.ok || !d.ok) throw new Error(d.error || 'Scan failed');
    await loadCryptoOmni();
  } catch (err) {
    if (meta) meta.textContent = loc('扫描失败：', 'Scan failed: ') + err.message;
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

async function runPulseArbScan(symbolOverride) {
  if (_pulseArbLoading) return;
  const box = document.getElementById('pulseArbExecBox');
  const btn = document.getElementById('btnRunPulseArb');
  const inp = document.getElementById('pulseOrderNotional');
  let notional = Number(inp ? inp.value : 5000);
  if (!Number.isFinite(notional) || notional < 50) notional = 5000;
  const symbol = symbolOverride ? String(symbolOverride).trim().toUpperCase() : ((_pulseArbCache && _pulseArbCache.execution_plan && _pulseArbCache.execution_plan.symbol) || 'BTCUSDT');

  _pulseArbLoading = true;
  if (btn) btn.disabled = true;
  if (box && !_pulseArbCache) {
    box.innerHTML = `<div class="empty">${loc('正在扫描 Binance / Bybit / OKX 跨所费率基差并解算 Almgren-Chriss 最优拆单轨迹…', 'Scanning Binance / Bybit / OKX funding spreads & computing Almgren-Chriss execution schedule...')}</div>`;
  }
  try {
    const { res, data } = await postJsonApi('/api/crypto/kernel/arb-scan', {
      notional_usd: notional,
      symbol,
    });
    if (!res.ok || !data || !data.ok) {
      throw new Error((data && data.error) || loc('跨所套利扫描失败', 'Cross-venue arb scan failed'));
    }
    _pulseArbCache = data;
    renderPulseArbAndExec(data);
  } catch (err) {
    if (box) box.innerHTML = `<div class="empty loss">${escapeHtml(String((err && err.message) || err))}</div>`;
  } finally {
    _pulseArbLoading = false;
    if (btn) btn.disabled = false;
  }
}

function renderPulseArbAndExec(d) {
  const box = document.getElementById('pulseArbExecBox');
  if (!box || !d) return;
  const arb = d.arb || {};
  const plan = d.execution_plan || {};
  const opps = Array.isArray(arb.opportunities) ? arb.opportunities : [];
  const slices = Array.isArray(plan.slices) ? plan.slices : [];
  const connected = Array.isArray(arb.connected_venues) ? arb.connected_venues : [];
  const srcLabel = arb.data_source === 'live_multi_exchange'
    ? loc('三所实时行情', 'Live 3-Venue')
    : loc('确定性快照回退', 'Synthetic Snapshot');

  // 左栏：跨所永续费率差与基差套利榜（配对称 3 联 KPI 与右栏等高对齐）
  const bestOpp = opps.length
    ? opps.reduce((a, b) => (Number(b.net_apr_pct || 0) > Number(a.net_apr_pct || 0) ? b : a), opps[0])
    : null;
  const bestApr = bestOpp ? Number(bestOpp.net_apr_pct || 0) : 0;
  const bestAprCls = bestApr >= 15 ? 'gain' : (bestApr >= 8 ? 'warn-c' : (bestApr > 0 ? '' : 'muted'));
  const maxSpread8h = opps.length
    ? Math.max(...opps.map(o => Math.abs(Number(o.funding_diff_8h_pct || 0))))
    : 0;
  const bestBeH = bestOpp ? Number(bestOpp.breakeven_hours || 0) : 0;

  let leftHtml = `
    <div class="pulse-panel">
      <div class="pulse-panel-head">
        <div>
          <div class="pulse-panel-title">${loc('Binance / Bybit / OKX 跨所永续费率套利榜', 'Binance / Bybit / OKX Funding & Basis Arb Rank')}</div>
          <div class="pulse-panel-sub">${loc('数据源', 'Source')}: ${escapeHtml(srcLabel)} · ${loc('可套利', 'Actionable')}: ${arb.actionable_count || 0}/${arb.opportunity_count || 0}${connected.length ? ` (${escapeHtml(connected.join(', '))})` : ''}</div>
        </div>
        <span class="pill pill-info">${loc('点击行切换拆单标的', 'Click Row to Slice')}</span>
      </div>
      <div class="pulse-kpi-grid">
        <div class="lab-kpi accent-gain">
          <div class="lab-kpi-k">${loc('最优净年化 APR', 'Best Net APR')}</div>
          <div class="lab-kpi-v ${bestAprCls}">${bestApr >= 0 ? '+' : ''}${bestApr.toFixed(2)}%</div>
          <div class="lab-kpi-sub">${bestOpp ? escapeHtml(bestOpp.symbol || '-') : '-'} · ${bestBeH >= 9000 || bestBeH <= 0 ? '-' : `${loc('回本', 'BE')} ${bestBeH.toFixed(1)}h`}</div>
        </div>
        <div class="lab-kpi accent-brand">
          <div class="lab-kpi-k">${loc('可执行套利对', 'Actionable Pairs')}</div>
          <div class="lab-kpi-v">${arb.actionable_count || 0} <span style="font-size:12px;font-weight:600;color:var(--muted);">/ ${arb.opportunity_count || opps.length}</span></div>
          <div class="lab-kpi-sub">${connected.length ? escapeHtml(connected.map(v => String(v).toUpperCase()).join(' · ')) : loc('多所在线', 'Multi-Venue')}</div>
        </div>
        <div class="lab-kpi accent-brand">
          <div class="lab-kpi-k">${loc('最大 8h 费率差', 'Peak 8h Spread')}</div>
          <div class="lab-kpi-v">+${maxSpread8h.toFixed(4)}%</div>
          <div class="lab-kpi-sub">${loc('扣双边手续费后排序', 'Ranked net of fees')}</div>
        </div>
      </div>
      <div class="table-box"><table class="pulse-table"><thead><tr>
        <th>${loc('标的', 'Symbol')}</th>
        <th>${loc('多空配对', 'Long / Short Pair')}</th>
        <th class="num">${loc('8h 费率差', '8h Spread')}</th>
        <th class="num">${loc('净年化 APR', 'Net APR')}</th>
        <th class="num">${loc('基差', 'Basis')}</th>
        <th class="num">${loc('回本', 'Breakeven')}</th>
      </tr></thead><tbody>
  `;
  opps.forEach(op => {
    const netApr = Number(op.net_apr_pct || 0);
    const diff8h = Number(op.funding_diff_8h_pct || 0);
    const basis = Number(op.basis_bps || 0);
    const beHours = Number(op.breakeven_hours || 0);
    const activeSym = String(op.symbol || '') === String(plan.symbol || '');
    const aprCls = netApr >= 15 ? 'gain' : (netApr >= 8 ? 'warn-c' : (netApr > 0 ? '' : 'muted'));
    const symEnc = encodeURIComponent(String(op.symbol || 'BTCUSDT'));
    const lVenue = String(op.long_venue || '').toUpperCase();
    const sVenue = String(op.short_venue || '').toUpperCase();
    const lPrefix = loc('多 ', 'L:');
    const sPrefix = loc('空 ', 'S:');
    leftHtml += `<tr class="${activeSym ? 'pulse-row-active' : ''}" style="cursor:pointer;" onclick="runPulseArbScan(decodeURIComponent('${symEnc}'))">
      <td><b style="letter-spacing:0.01em;">${escapeHtml(op.symbol || '-')}</b></td>
      <td>
        <div class="pulse-pair">
          <span class="pulse-leg pulse-leg-l">${escapeHtml(lPrefix + lVenue)}</span>
          <span class="pulse-arrow">/</span>
          <span class="pulse-leg pulse-leg-s">${escapeHtml(sPrefix + sVenue)}</span>
        </div>
      </td>
      <td class="num" style="font-family:var(--font-code);font-size:11.8px;">${diff8h >= 0 ? '+' : ''}${diff8h.toFixed(4)}%</td>
      <td class="num ${aprCls}" style="font-family:var(--font-num);font-weight:700;font-size:12.5px;">${netApr >= 0 ? '+' : ''}${netApr.toFixed(2)}%</td>
      <td class="num muted" style="font-family:var(--font-code);font-size:11.5px;">${basis >= 0 ? '+' : ''}${basis.toFixed(1)}bp</td>
      <td class="num" style="font-family:var(--font-code);font-size:11.5px;color:var(--ink-2);">${beHours >= 9000 ? '-' : `${beHours.toFixed(1)}h`}</td>
    </tr>`;
  });
  if (!opps.length) {
    leftHtml += `<tr><td colspan="6" class="ctr muted">${loc('暂无跨所套利机会', 'No cross-venue opportunities')}</td></tr>`;
  }
  leftHtml += '</tbody></table></div></div>';

  // 右栏：Almgren-Chriss 最优冲击拆单时间表
  const midPx = Number(plan.mid_price || 0);
  const microPx = Number(plan.micro_price || 0);
  const savedBps = Number(plan.saved_impact_bps || 0);
  const feeSaveUsd = Number(plan.estimated_fee_saving_usd || 0);
  const pxDigits = midPx >= 1000 ? 2 : (midPx >= 10 ? 4 : 6);
  const maxW = Math.max(0.05, ...slices.map(s => Number(s.weight || 0)));

  let rightHtml = `
    <div class="pulse-panel">
      <div class="pulse-panel-head">
        <div>
          <div class="pulse-panel-title">${loc('Almgren-Chriss 最优冲击拆单时间表', 'Almgren-Chriss Optimal Execution Schedule')} · <span style="color:var(--brand);">${escapeHtml(plan.symbol || 'BTCUSDT')}</span></div>
          <div class="pulse-panel-sub">${escapeHtml(plan.execution_style || 'BALANCED_ALMGREN_CHRISS')} · &kappa;T=${Number(plan.kappa_horizon || 0).toFixed(3)} · ${plan.n_slices || slices.length} ${loc('分片', 'slices')} / ${plan.horizon_seconds || 120}s</div>
        </div>
        <span class="pill pill-gain" style="font-family:var(--font-code);">${escapeHtml(plan.side || 'BUY')} ${fmtUsd(plan.total_notional_usd || 0)}</span>
      </div>
      <div class="pulse-kpi-grid">
        <div class="lab-kpi accent-brand">
          <div class="lab-kpi-k">${loc('Micro-Price 微观公允价', 'Micro-Price Fair')}</div>
          <div class="lab-kpi-v">$${microPx.toFixed(pxDigits)}</div>
          <div class="lab-kpi-sub">Mid $${midPx.toFixed(pxDigits)}</div>
        </div>
        <div class="lab-kpi accent-gain">
          <div class="lab-kpi-k">${loc('预计节省冲击', 'Saved Impact')}</div>
          <div class="lab-kpi-v gain">${savedBps.toFixed(2)} <span style="font-size:12px;font-weight:600;">bps</span></div>
          <div class="lab-kpi-sub">${loc('对比单笔市价冲击', 'vs Single Market Order')}</div>
        </div>
        <div class="lab-kpi accent-gain">
          <div class="lab-kpi-k">${loc('综合成本节省', 'Est. Cost Saving')}</div>
          <div class="lab-kpi-v gain">${fmtUsd(feeSaveUsd)}</div>
          <div class="lab-kpi-sub">Maker +${Number(plan.fee_advantage_bps || 0).toFixed(1)} bps</div>
        </div>
      </div>
      <div class="table-box"><table class="pulse-table"><thead><tr>
        <th style="width:36px;text-align:center;">#</th>
        <th class="num" style="width:68px;">${loc('时间偏移', 'Offset')}</th>
        <th class="num">${loc('分片权重', 'Weight')}</th>
        <th class="num">${loc('挂单数量', 'Qty / Notional')}</th>
        <th class="num">${loc('限价参考', 'Limit Px')}</th>
        <th class="num" style="width:74px;">${loc('剩余库存', 'Rem %')}</th>
      </tr></thead><tbody>
  `;
  slices.forEach(sl => {
    const wPct = Number(sl.weight || 0) * 100;
    const barW = Math.min(100, (Number(sl.weight || 0) / maxW) * 100);
    rightHtml += `<tr>
      <td class="muted" style="text-align:center;font-family:var(--font-code);font-size:11px;">#${sl.slice_index}</td>
      <td class="num" style="font-family:var(--font-code);font-size:11.5px;">+${Number(sl.offset_seconds || 0).toFixed(0)}s</td>
      <td class="num">
        <div style="display:inline-flex;align-items:center;gap:7px;">
          <div class="pf-bar-track" style="width:46px;"><div class="pf-bar-fill" style="width:${barW.toFixed(1)}%;background:var(--brand);"></div></div>
          <b style="font-family:var(--font-code);font-size:11.5px;min-width:38px;text-align:right;">${wPct.toFixed(1)}%</b>
        </div>
      </td>
      <td class="num"><span class="pulse-qty-main">${Number(sl.quantity || 0).toFixed(5)}</span><span class="pulse-qty-usd">${fmtUsd(sl.notional_usd || 0)}</span></td>
      <td class="num" style="font-family:var(--font-code);font-weight:600;">$${Number(sl.limit_price || 0).toFixed(pxDigits)}</td>
      <td class="num muted" style="font-family:var(--font-code);font-size:11.5px;">${(Number(sl.remaining_ratio_after || 0) * 100).toFixed(1)}%</td>
    </tr>`;
  });
  rightHtml += '</tbody></table></div></div>';

  pqSetHtml(box, `<div class="pulse-grid">${leftHtml}${rightHtml}</div>`);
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
    const items = [
      `<span class="pill pill-turbo">${scopeLabel}</span>`,
      `<span class="pill pill-gain">${loc('逐仓 ISOLATED', 'ISOLATED')}</span>`,
      `<span class="pill pill-info">${levMode === 'auto' ? loc(`Auto ≤${autoLevCap}x · 硬顶40x`, `Auto ≤${autoLevCap}x · 40x Cap`) : loc(`固定 ${lev}x · 硬顶40x`, `Fixed ${lev}x · 40x Cap`)}</span>`,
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
  if (d.pulse_arb && typeof renderPulseArbAndExec === 'function') {
    try { renderPulseArbAndExec(d.pulse_arb); } catch (_e) {}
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
      `真实资金模式 (${String(sys.venue || '').toUpperCase()}) · 硬上限 $${capUsd.toFixed(0)} · 策略解锁=${sys.live_unlock_all_strategies ? '全部11套' : '默认'} · 随时点 KILL 急停`,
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
        ? loc('已解锁全部 11 套策略允许接入实盘通道（仍受资金硬上限与硬止损保护）。', 'Unlocked all 11 strategies for live execution (still guarded by capital caps & hard stops).')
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
  const cliPane = document.getElementById('manualsCliPane');
  const livePane = document.getElementById('manualsLivePane');
  if (tutPane) tutPane.style.display = tab === 'tutorial' ? 'block' : 'none';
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
let _prismMindState = {
  debate: null,
  autoDebates: [],
  forge: null,
  memory: null,
  debating: false,
  forging: false,
  lastFetchMs: 0,
  subject: 'Fed cuts interest rates next meeting',
  marketProb: '55',
  priorProb: '',
  useLlm: _readBoolPref('pq-prismmind-use-llm', false),
  forgePrompt: '双均线动量突破 + 低波动率过滤',
};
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
      sub: loc('独立调度美股核心主区（3 引擎）与 V5 前沿实验室（8 引擎）全自动闭环 · 与加密/预测严格分区隔离', 'Domain-isolated 7x24 orchestration for US Equities Core (3) & V5 Frontier Lab (8)'),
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
let _hypRegistryState = {
  byDomain: { tradfi: null, crypto: null, prediction: null },
  loading: { tradfi: false, crypto: false, prediction: false },
  evolving: { tradfi: false, crypto: false, prediction: false },
  drafts: { tradfi: '', crypto: '', prediction: '' },
};

function _defaultHypDraft(domain) {
  const dom = String(domain || 'tradfi');
  if (dom === 'crypto') return loc('加密永续 24h 唐奇安突破 + 波动滤网', 'Crypto Perps 24h Donchian Breakout + Vol Filter');
  if (dom === 'prediction') return loc('预测市场二元概率漂移滤波 + 极端赔率回归', 'Prediction Binary Prob-Drift Filter + Tail Reversion');
  return loc('美股趋势跟随 + 低波动回撤护盾', 'US Equity Trend Following + Low-Vol Drawdown Shield');
}

function _renderDomainHypothesisTarget(domain) {
  const dom = String(domain || 'tradfi');
  if (dom === 'tradfi') {
    const box = document.getElementById('tradfiHypothesisBox');
    if (box) pqSetHtml(box, _buildHypothesisRegistryHtml('tradfi'));
  } else if (dom === 'crypto') {
    const box = document.getElementById('cryptoHypothesisBox');
    if (box) pqSetHtml(box, _buildHypothesisRegistryHtml('crypto'));
  } else if (dom === 'prediction') {
    const box = document.getElementById('predHypothesisInlineBox');
    if (box) pqSetHtml(box, _buildHypothesisRegistryHtml('prediction'));
  }
}

async function loadHypothesisRegistry(domain = 'tradfi', force = false) {
  const dom = String(domain || 'tradfi');
  if (_hypRegistryState.loading[dom]) return;
  if (!force && _hypRegistryState.byDomain[dom]) {
    _renderDomainHypothesisTarget(dom);
    return;
  }
  _hypRegistryState.loading[dom] = true;
  try {
    const res = await fetch('/api/prism-mind/hypotheses?domain=' + encodeURIComponent(dom), { cache: 'no-store' });
    const d = await readJsonSafe(res);
    if (res.ok && d && d.ok) {
      _hypRegistryState.byDomain[dom] = d;
    }
  } catch (_) {}
  _hypRegistryState.loading[dom] = false;
  _renderDomainHypothesisTarget(dom);
}

async function evolveHypothesesUI(domain = 'tradfi') {
  const dom = String(domain || 'tradfi');
  if (_hypRegistryState.evolving[dom]) return;
  _hypRegistryState.evolving[dom] = true;
  _renderDomainHypothesisTarget(dom);
  try {
    const { res, data } = await postJsonApi('/api/prism-mind/hypotheses/evolve', { domain: dom }, 60000);
    if (res.ok && data && data.ok && data.snapshot) {
      _hypRegistryState.byDomain[dom] = data.snapshot;
      if (typeof pushNotification === 'function') {
        pushNotification({
          category: 'system',
          level: 'ok',
          title: loc('跨市场假设演化完成', 'Hypothesis Evolution Done'),
          body: loc(`已审计 ${data.evaluated || 0} 条假设（晋升 ${data.promoted || 0} · 淘汰 ${data.retired || 0}）`, `Audited ${data.evaluated || 0} hypotheses (Promoted ${data.promoted || 0}, Retired ${data.retired || 0})`),
          source: 'HypothesisRegistry',
        });
      }
    }
  } catch (_) {}
  _hypRegistryState.evolving[dom] = false;
  _renderDomainHypothesisTarget(dom);
}

async function proposeHypothesisUI(domain = 'tradfi') {
  const dom = String(domain || 'tradfi');
  const prompt = String(_hypRegistryState.drafts[dom] || _defaultHypDraft(dom)).trim();
  if (!prompt || _hypRegistryState.evolving[dom]) return;
  _hypRegistryState.evolving[dom] = true;
  _renderDomainHypothesisTarget(dom);
  try {
    const { res, data } = await postJsonApi('/api/prism-mind/hypotheses/propose', { domain: dom, prompt }, 45000);
    if (res.ok && data && data.ok && data.snapshot) {
      _hypRegistryState.byDomain[dom] = data.snapshot;
      if (typeof pushNotification === 'function') {
        const hyp = data.hypothesis || {};
        pushNotification({
          category: 'system',
          level: hyp.status === 'AUDIT_FAILED' ? 'warn' : 'ok',
          title: loc('新假设已完成隔离沙盒审计', 'New Hypothesis Audited'),
          body: `${hyp.title || prompt} -> ${hyp.status || 'DONE'}`,
          source: 'HypothesisRegistry',
        });
      }
    }
  } catch (_) {}
  _hypRegistryState.evolving[dom] = false;
  _renderDomainHypothesisTarget(dom);
}

function _buildHypothesisRegistryHtml(domain) {
  const dom = String(domain || 'tradfi');
  const snap = _hypRegistryState.byDomain[dom];
  const busy = Boolean(_hypRegistryState.evolving[dom]);
  if (!snap) {
    return `<div class="empty" style="padding:18px;">${loc('正在连接跨市场假设演化引擎…', 'Connecting to Hypothesis Registry...')}</div>`;
  }
  const cnt = snap.counts || {};
  const list = Array.isArray(snap.hypotheses) ? snap.hypotheses : [];
  const trials = (snap.total_trials_by_domain || {})[dom] || 0;
  const stMap = {
    PROMOTED: { cls: 'pill-gain', dot: 'ok', txt: loc('已晋升', 'Promoted') },
    INCUBATING: { cls: 'pill-info', dot: 'ok', txt: loc('孵化追踪', 'Incubating') },
    PROPOSED: { cls: 'pill-mute', dot: 'warn', txt: loc('待首验', 'Proposed') },
    DECAYED_RETIRED: { cls: 'pill-warn', dot: 'warn', txt: loc('衰减淘汰', 'Retired') },
    AUDIT_FAILED: { cls: 'pill-loss', dot: 'err', txt: loc('违规拒收', 'Rejected') },
  };
  let html = `<div class="pred-lab-wrap" style="padding:0;">
    <div class="pred-lab-toolbar" style="margin-bottom:8px;">
      <div class="pred-lab-controls" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
        <span class="pill pill-info"><span class="apple-dot ok" style="display:inline-block;margin-right:5px;"></span>${loc('7×24 自动演化 · 15m · 隔离沙盒', '7x24 Auto-Evolution · 15m · Isolated Sandbox')}</span>
        <span class="pill pill-gain">${loc(`晋升 ${cnt.PROMOTED || 0}`, `Promoted ${cnt.PROMOTED || 0}`)}</span>
        <span class="pill pill-mute">${loc(`孵化 ${cnt.INCUBATING || 0} · 淘汰 ${cnt.DECAYED_RETIRED || 0} · 累计试验 ${trials}`, `Incub. ${cnt.INCUBATING || 0} · Retired ${cnt.DECAYED_RETIRED || 0} · Trials ${trials}`)}</span>
      </div>
      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
        <input type="text" class="cfg-input" style="width:260px;height:28px;font-size:11.5px;" value="${escapeHtml(_hypRegistryState.drafts[dom] || _defaultHypDraft(dom))}" oninput="_hypRegistryState.drafts['${dom}']=this.value" placeholder="${loc('输入新假设思路入库审计…', 'Propose new hypothesis...')}">
        <button type="button" class="btn btn-primary" style="height:28px;font-size:11.5px;" ${busy ? 'disabled' : ''} onclick="proposeHypothesisUI('${dom}')">${busy ? loc('审计中…', 'Auditing...') : loc('提交并零未来验证', 'Propose & Audit')}</button>
        <button type="button" class="btn btn-ghost" style="height:28px;font-size:11.5px;" ${busy ? 'disabled' : ''} onclick="evolveHypothesesUI('${dom}')">${loc('重验演化', 'Re-Evolve')}</button>
      </div>
    </div>`;

  if (list.length === 0) {
    html += `<div class="empty" style="padding:18px;">${loc('暂无该市场假设记录。', 'No hypotheses recorded for this market yet.')}</div></div>`;
    return html;
  }

  html += `<div class="table-box pred-ledger-scroll" style="max-height:260px;"><table class="pred-macro-table"><thead><tr>
    <th>${loc('策略假设 / 数据源', 'Hypothesis / Data Source')}</th>
    <th>${loc('生命周期状态', 'Lifecycle')}</th>
    <th>${loc('零未来证明', 'Zero-Lookahead')}</th>
    <th class="num">${loc('40% OOS 收益 / 基准 B&H', '40% OOS vs B&H')}</th>
    <th class="num">${loc('OOS Sharpe / DSR 去水分', 'OOS SR / DSR')}</th>
    <th class="num">${loc('评估 / 连续通过', 'Evals / Streak')}</th>
  </tr></thead><tbody>`;
  for (const h of list) {
    const meta = stMap[h.status] || stMap.PROPOSED;
    const oosR = h.latest_oos_return_pct != null ? `${Number(h.latest_oos_return_pct) >= 0 ? '+' : ''}${Number(h.latest_oos_return_pct).toFixed(2)}%` : '--';
    const bhR = (h.benchmarks && h.benchmarks.buy_and_hold_pct != null) ? `${Number(h.benchmarks.buy_and_hold_pct) >= 0 ? '+' : ''}${Number(h.benchmarks.buy_and_hold_pct).toFixed(2)}%` : '--';
    const srStr = h.latest_oos_sharpe != null ? Number(h.latest_oos_sharpe).toFixed(2) : '--';
    const dsrStr = h.latest_dsr_prob != null ? `${(Number(h.latest_dsr_prob) * 100).toFixed(0)}%` : '--';
    const rCls = h.latest_oos_return_pct != null ? (Number(h.latest_oos_return_pct) >= 0 ? 'gain' : 'loss') : '';
    const hypTitle = localizeBackendText(h.title || h.hypothesis_id);
    const retireTxt = h.retirement_reason ? localizeBackendText(h.retirement_reason) : '';
    html += `<tr>
      <td><b>${escapeHtml(hypTitle)}</b><span class="sec-sub" style="display:block;font-size:11px;">${escapeHtml(h.symbol || '')} · ${escapeHtml(h.bar_source || loc('等待首轮自动审计', 'Pending first auto-audit'))}${retireTxt ? ' · ' + escapeHtml(retireTxt) : ''}</span></td>
      <td><span class="pill ${meta.cls}" style="font-size:11px;">${escapeHtml(meta.txt)}</span></td>
      <td><span style="display:inline-flex;align-items:center;gap:5px;font-size:11.5px;"><span class="apple-dot ${h.prefix_invariance_passed ? 'ok' : (h.eval_count > 0 ? 'err' : 'warn')}"></span>${h.prefix_invariance_passed ? 'Prefix PASSED' : (h.eval_count > 0 ? 'BLOCKED' : 'PENDING')}</span></td>
      <td class="num"><span class="${rCls}">${oosR}</span> <span class="sec-sub">/ ${bhR}</span></td>
      <td class="num">${srStr} <span class="sec-sub">· DSR ${dsrStr}</span></td>
      <td class="num">${h.eval_count || 0} · ${h.consecutive_oos_pass || 0}</td>
    </tr>`;
  }
  html += `</tbody></table></div></div>`;
  return html;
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
  const allowed = ['routea', 'prismmake', 'prismmind', 'calibration', 'arbitrage', 'livegate'];
  _predEngineTab = allowed.includes(tab) ? tab : 'routea';
  document.querySelectorAll('#predEngineTabs button').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.etab === _predEngineTab);
  });
  if (_predEngineTab === 'routea') {
    loadRouteAStatus(true);
  } else if (_predEngineTab === 'prismmake') {
    loadPrismMakeStatus();
  } else if (_predEngineTab === 'prismmind') {
    loadPrismMindAutoStatus(true);
  }
  if (_predictionCache) renderPredictionEnginePanel(_predictionCache, true);
}

function setPredLedgerTab(tab) {
  if (tab === 'autopilot') {
    openAutopilotModal();
    return;
  }
  if (['routea', 'prismmake', 'prismmind', 'calibration', 'arbitrage', 'livegate'].includes(tab)) {
    setPredEngineTab(tab);
    return;
  }
  const allowed = ['positions', 'settled', 'autolog'];
  _predLedgerTab = allowed.includes(tab) ? tab : 'positions';
  document.querySelectorAll('#predLedgerTabs button').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.tab === _predLedgerTab);
  });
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
      if (typeof d.mind_debate_use_llm === 'boolean') {
        _prismMindState.useLlm = d.mind_debate_use_llm;
        _writeBoolPref('pq-prismmind-use-llm', d.mind_debate_use_llm);
      }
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
    _prismMindState.useLlm = nextOn;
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
      if (typeof data.center.mind_debate_use_llm === 'boolean') {
        _prismMindState.useLlm = data.center.mind_debate_use_llm;
        _writeBoolPref('pq-prismmind-use-llm', data.center.mind_debate_use_llm);
      }
    } else if (mySeq === _autopilotCtrlSeq) {
      await loadAutopilotCenter(dom);
    }
    if (action === 'run_domain_now') {
      setTimeout(() => {
        loadAutopilotCenter(dom);
        if (dom === 'tradfi') loadLabOverview();
      }, 2200);
    }
    if (action === 'run_now' && String(jobId).startsWith('tradfi_lab')) {
      loadLabOverview();
      if (jobId === 'tradfi_lab_hypotheses') loadHypothesisRegistry('tradfi', true);
    } else if (action === 'run_now' && String(jobId).startsWith('tradfi_')) {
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

async function togglePrismMindUseLlm(checked) {
  const on = Boolean(checked);
  _prismMindState.useLlm = on;
  _writeBoolPref('pq-prismmind-use-llm', on);
  try {
    const { res, data } = await postJsonApi('/api/autopilot/control', { action: 'set_mind_debate_llm', enabled: on }, 15000);
    if (data && data.center) {
      _autopilotCenterState.data = data.center;
      _autopilotCenterState.lastFetchMs = Date.now();
    }
    if (typeof pushNotification === 'function') {
      const ok = Boolean(res.ok && data && data.ok);
      const msg = _formatAutopilotNotif('set_mind_debate_llm', '', { enabled: on }, data);
      pushNotification({
        category: 'system',
        level: ok ? 'ok' : 'warn',
        title: msg.title,
        body: msg.body,
        source: 'PrismMind',
      });
    }
  } catch (_) {}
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

async function loadPrismMindAutoStatus(forceRedraw = false) {
  try {
    const res = await fetch('/api/prism-mind/status', { cache: 'no-store' });
    const d = await readJsonSafe(res);
    if (res.ok && d.ok) {
      _prismMindState.memory = d.memory || _prismMindState.memory;
      _prismMindState.autoDebates = Array.isArray(d.auto_debates) ? d.auto_debates : [];
      if (typeof d.mind_debate_use_llm === 'boolean') {
        _prismMindState.useLlm = d.mind_debate_use_llm;
        _writeBoolPref('pq-prismmind-use-llm', d.mind_debate_use_llm);
      }
      if (typeof d.mind_auto_llm === 'boolean') {
        _writeBoolPref('pq-autopilot-auto-llm', d.mind_auto_llm);
      }
      if (!_prismMindState.debate && d.latest_debate) _prismMindState.debate = d.latest_debate;
      if (!_prismMindState.forge && d.auto_forge) _prismMindState.forge = d.auto_forge;
      _prismMindState.lastFetchMs = Date.now();
    }
  } catch (_) {}
  if (_predictionCache && _predEngineTab === 'prismmind' && forceRedraw) {
    renderPredictionEnginePanel(_predictionCache, true);
  }
  loadHypothesisRegistry('prediction', forceRedraw);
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

async function loadPrismMindMemory() {
  try {
    const res = await fetch('/api/prism-mind/memory', { cache: 'no-store' });
    const d = await readJsonSafe(res);
    if (res.ok && d.ok) _prismMindState.memory = d;
  } catch (_) {}
  if (_predictionCache && _predEngineTab === 'prismmind') renderPredictionEnginePanel(_predictionCache, true);
}

async function runPrismMindDebateUI() {
  if (_prismMindState.debating) return;
  const subj = String(document.getElementById('pmSubjectInput')?.value ?? _prismMindState.subject ?? '').trim();
  const mProbStr = String(document.getElementById('pmMarketProbInput')?.value ?? _prismMindState.marketProb ?? '55');
  const qRaw = String(document.getElementById('pmPriorProbInput')?.value ?? _prismMindState.priorProb ?? '').trim();
  const useLlmEl = document.getElementById('pmUseLlmChk');
  const useLlm = useLlmEl ? Boolean(useLlmEl.checked) : Boolean(_prismMindState.useLlm);
  if (!subj) return;
  _prismMindState.subject = subj;
  _prismMindState.marketProb = mProbStr;
  _prismMindState.priorProb = qRaw;
  _prismMindState.useLlm = useLlm;
  const mProb = Number(mProbStr || 55) / 100.0;
  _prismMindState.debating = true;
  if (_predictionCache) renderPredictionEnginePanel(_predictionCache, true);
  try {
    const payload = { subject: subj, domain: 'prediction', market_prob: mProb, use_llm: useLlm, fetch_news: true };
    if (qRaw) payload.quant_prior_prob = Number(qRaw) / 100.0;
    const { res, data } = await postJsonApi('/api/prism-mind/debate', payload, 180000);
    if (res.ok && data.ok) {
      _prismMindState.debate = data;
      if (typeof pushNotification === 'function') {
        pushNotification({ category: 'trade', level: data.action === 'ABSTAIN_HALLUCINATION' ? 'warn' : 'ok', title: loc(`PrismMind 5-Agent 裁决：${data.action}`, `PrismMind Verdict: ${data.action}`), body: String(data.rationale || ''), source: 'PrismMind' });
      }
    }
  } catch (_) {}
  _prismMindState.debating = false;
  if (_predictionCache && _predEngineTab === 'prismmind') renderPredictionEnginePanel(_predictionCache, true);
}

async function runPrismMindForgeUI() {
  if (_prismMindState.forging) return;
  const prompt = String(document.getElementById('pmForgePromptInput')?.value ?? _prismMindState.forgePrompt ?? '').trim() || '双均线动量突破 + 低波动率过滤';
  _prismMindState.forgePrompt = prompt;
  _prismMindState.forging = true;
  if (_predictionCache) renderPredictionEnginePanel(_predictionCache, true);
  try {
    const { res, data } = await postJsonApi('/api/prism-mind/forge', { prompt }, 30000);
    _prismMindState.forge = data;
    if (typeof pushNotification === 'function') {
      pushNotification({ category: 'system', level: data.approved ? 'ok' : 'warn', title: loc(`策略工坊审计：${data.overfit_verdict || ''}`, `Strategy Forge: ${data.overfit_verdict || ''}`), body: String((data.prefix_invariance && data.prefix_invariance.reason) || ''), source: 'PrismMind' });
    }
  } catch (_) {}
  _prismMindState.forging = false;
  if (_predictionCache && _predEngineTab === 'prismmind') renderPredictionEnginePanel(_predictionCache, true);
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
          <span title="${escapeHtml(quantTip)}">${loc('AI 预测看涨', 'AI Forecast')} <b style="color:${aiColor}">${calUp.toFixed(1)}%</b></span>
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
  const arbOps = (d.arb_scan && Array.isArray(d.arb_scan.opportunities)) ? d.arb_scan.opportunities : [];
  if (elPosC) elPosC.textContent = `(${pPos.length})`;
  if (elSetC) elSetC.textContent = `(${pSettled.length})`;
  if (elLogC) elLogC.textContent = `(${pLogs.length})`;
  if (elArbC) elArbC.textContent = `(${arbOps.length})`;
  document.getElementById('predPosCountPill').textContent = `${pPos.length} ${loc('活跃', 'open')} · ${pSettled.length} ${loc('历史', 'closed')}`;

  const posBox = document.getElementById('predLedgerBox');
  if (!posBox) return;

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
  if (_predEngineTab === 'prismmind') {
    if (Date.now() - (_prismMindState.lastFetchMs || 0) > 15000) {
      loadPrismMindAutoStatus(false);
    }
    if (!forceRedraw && document.getElementById('pmUseLlmChk')) {
      return;
    }
    pqSetHtml(engBox, _renderPrismMindPanel());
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
  const alphaMode = String(ra.alpha_mode || cfg.prediction_alpha_mode || 'route_a_multi_alpha');
  const isRouteA = alphaMode === 'route_a_multi_alpha';
  const der = ra.deribit_surface || {};
  const derRows = Array.isArray(der.rows) ? der.rows : [];
  const derSurfs = der.surfaces || {};
  const slp = ra.slow_lp || {};
  const slpQuotes = Array.isArray(slp.active_quotes) ? slp.active_quotes : [];
  const mind = ra.prism_mind || {};
  const mindVerdicts = Array.isArray(mind.verdicts) ? mind.verdicts : [];
  const arb = ra.combinatorial_arb || {};
  const pPos = ra.pillar_positions || {};
  const running = _routeAState.runningJob || '';

  const btcSurf = derSurfs.BTC || {};
  const ethSurf = derSurfs.ETH || {};
  const derPos = pPos.DERIBIT_SURFACE || { open: 0, stake_usd: 0 };
  const mindPos = pPos.PRISM_MIND_AUTO || { open: 0, stake_usd: 0 };
  const arbPos = pPos.ARB_COMPLETE_SET || { open: 0, stake_usd: 0 };
  const lpPure = Number(slp.pure_spread_pnl_usd || 0);
  const lpRew = Number(slp.lp_rewards_accrued_usd || 0);
  const lpTot = Number(slp.total_pnl_usd || (lpPure + lpRew));

  let html = `<div class="pred-lab-wrap">
    <div class="pred-lab-toolbar">
      <div class="pred-lab-controls" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <div class="seg" role="group" aria-label="Alpha Mode">
          <button type="button" class="${isRouteA ? 'active' : ''}" onclick="switchPredictionAlphaMode('route_a_multi_alpha')">${loc('Route A 多支柱真 Alpha（推荐）', 'Route A Multi-Alpha (Rec)')}</button>
          <button type="button" class="${!isRouteA ? 'active' : ''}" onclick="switchPredictionAlphaMode('legacy_5m_twap')">${loc('5m 亚式 TWAP 观测', '5m Asian TWAP')}</button>
        </div>
        <span class="pill ${isRouteA ? 'pill-gain' : 'pill-mute'}"><span class="apple-dot ${isRouteA ? 'ok' : 'warn'}" style="display:inline-block;margin-right:5px;"></span>${isRouteA ? loc('已停用负期望 5m 盲扫 · 官方 Gamma 真结算', '5m Blind Taker Off · Official Gamma Settlement') : loc('5m 亚式 60s TWAP 模式', '5m Asian 60s TWAP Mode')}</span>
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;">
        <button type="button" class="btn btn-ghost" ${running ? 'disabled' : ''} onclick="triggerRouteAJob('pred_deribit_surface')">${running === 'pred_deribit_surface' ? loc('刷新中…', 'Refreshing...') : loc('刷新 Deribit 曲面', 'Refresh Deribit')}</button>
        <button type="button" class="btn btn-ghost" ${running ? 'disabled' : ''} onclick="triggerRouteAJob('pred_slow_lp_maker')">${running === 'pred_slow_lp_maker' ? loc('撮合中…', 'Stepping...') : loc('刷新慢盘 LP', 'Refresh Slow LP')}</button>
        <button type="button" class="btn btn-ghost" onclick="setPredLedgerTab('autopilot')">${loc('调度中心', 'Autopilot')}</button>
      </div>
    </div>

    <div class="apple-gate-list" style="margin:10px 0;">
      <div class="apple-gate-row">
        <span class="apple-dot ${derRows.length > 0 ? 'ok' : 'warn'}"></span>
        <div class="apple-gate-main">
          <span class="apple-gate-title">${loc('支柱一 · Deribit 期权曲面定价（Breeden-Litzenberger + 单触及反射 + 因果 VRP）', 'Pillar 1 · Deribit Option Surface (Breeden-Litzenberger + Reflection + Causal VRP)')}</span>
          <span class="apple-gate-tag">BTC IV ${btcSurf.atm_iv_pct ?? '--'}% (VRP ${btcSurf.vrp_ratio ?? '--'}) · ETH IV ${ethSurf.atm_iv_pct ?? '--'}% (VRP ${ethSurf.vrp_ratio ?? '--'})</span>
        </div>
        <span class="apple-gate-val">${der.matched_count || derRows.length} ${loc('场匹配', 'matched')} · ${der.actionable_count || 0} ${loc('可执行', 'actionable')} · ${loc('在仓', 'open')} ${derPos.open} ($${Number(derPos.stake_usd || 0).toFixed(0)})</span>
      </div>
      <div class="apple-gate-row">
        <span class="apple-dot ${slpQuotes.length > 0 ? 'ok' : 'warn'}"></span>
        <div class="apple-gate-main">
          <span class="apple-gate-title">${loc('支柱二 · 慢速事件盘官方 Liquidity Rewards 双边做市（0% 费率 · lag>=1 因果撮合）', 'Pillar 2 · Slow-Event Official LP Market Maker (0% Fee · Causal lag>=1)')}</span>
          <span class="apple-gate-tag">${loc('纯点差', 'Spread')} $${lpPure.toFixed(2)} · ${loc('官方 LP 奖励', 'LP Rewards')} $${lpRew.toFixed(4)} · ${loc('累计成交', 'Fills')} ${slp.total_fills || 0}</span>
        </div>
        <span class="apple-gate-val ${lpTot >= 0 ? 'gain' : 'loss'}">${slpQuotes.length} ${loc('盘挂单', 'active')} · $${lpTot >= 0 ? '+' : ''}${lpTot.toFixed(2)}</span>
      </div>
      <div class="apple-gate-row">
        <span class="apple-dot ${mindVerdicts.length > 0 ? 'ok' : 'warn'}"></span>
        <div class="apple-gate-main">
          <span class="apple-gate-title">${loc('支柱三 · PrismMind 5-Agent 防幻觉慢盘自动执行（0 幻觉 · 共识 >= 65% · 净 Edge >= 5%）', 'Pillar 3 · PrismMind 5-Agent Slow-Event Auto Execution (0 Hallucination)')}</span>
          <span class="apple-gate-tag">${loc('已研投', 'Debated')} ${mindVerdicts.length} ${loc('场', 'mkts')} · ${loc('本轮自动建仓', 'Auto Entries')} ${(mind.auto_executed || []).length}</span>
        </div>
        <span class="apple-gate-val">${loc('在仓', 'open')} ${mindPos.open} ($${Number(mindPos.stake_usd || 0).toFixed(0)})</span>
      </div>
      <div class="apple-gate-row">
        <span class="apple-dot ok"></span>
        <div class="apple-gate-main">
          <span class="apple-gate-title">${loc('支柱四 · 完备集与单调性真套利（/events/{id} 100% 全腿核验 · 期限 <= 14 天）', 'Pillar 4 · Verified Complete-Set & Monotonicity Arb (Full Legs · <= 14d)')}</span>
          <span class="apple-gate-tag">${loc('已扫事件', 'Scanned')} ${arb.events_scanned || 0} · CLOB ${arb.clob_books_loaded || 0}</span>
        </div>
        <span class="apple-gate-val">${loc('短期真套利', 'Short True Arbs')} ${arb.executable_count || 0} · ${loc('在仓', 'open')} ${arbPos.open} ($${Number(arbPos.stake_usd || 0).toFixed(0)})</span>
      </div>
    </div>`;

  // 支柱一表格：Deribit 期权曲面 vs Polymarket CLOB（固定高度滚动）
  html += `<div style="margin-top:12px;">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
      <strong style="font-size:13px;">${loc('Deribit 期权曲面定价矩阵（加密日盘 / 周盘 / 月盘）', 'Deribit Option Surface Pricing Matrix (Daily / Weekly / Monthly)')}</strong>
      <span class="sec-sub">${der.generated_utc ? escapeHtml(der.generated_utc) : loc('后台每 90s 自动刷新', 'Auto-refreshes every 90s')}</span>
    </div>`;
  if (derRows.length === 0) {
    html += `<div class="empty" style="padding:18px;">${loc('后台调度引擎正在拉取 Deribit BTC/ETH 实时期权链与 Polymarket 加密门槛盘…', 'Fetching live Deribit BTC/ETH option surface and Polymarket strike markets...')}</div>`;
  } else {
    html += `<div class="table-box pred-ledger-scroll"><table class="pred-macro-table"><thead><tr>
      <th>${loc('标的 / 结构 / 合约', 'Asset / Payoff / Market')}</th>
      <th class="num">${loc('期限', 'Expiry')}</th>
      <th class="num">${loc('Deribit IV(P)', 'IV(P)')}</th>
      <th class="num">${loc('Deribit 概率', 'Deribit P')}</th>
      <th class="num">${loc('盘口概率', 'CLOB Mid')}</th>
      <th class="num">${loc('扣费净 Edge', 'Net Edge')}</th>
      <th>${loc('信号', 'Signal')}</th>
    </tr></thead><tbody>`;
    for (const r of derRows.slice(0, 24)) {
      const act = String(r.action || 'PASS');
      const edgeNum = Number(r.net_edge_pct || 0);
      const pillCls = act === 'BET_YES' ? 'pill-gain' : (act === 'BET_NO' ? 'pill-loss' : 'pill-mute');
      html += `<tr>
        <td title="${escapeHtml(r.question || '')}"><b>${escapeHtml(r.asset || '')}</b> <span class="pill pill-mute" style="font-size:10px;">${escapeHtml(r.payoff_type || '')}</span> $${Number(r.strike_usd || 0).toLocaleString()} <div class="sec-sub">${escapeHtml(String(r.question || '').slice(0, 56))}</div></td>
        <td class="num">${Number(r.expiry_days || 0).toFixed(1)}d</td>
        <td class="num">${Number(r.deribit_iv_p_pct || 0).toFixed(1)}%</td>
        <td class="num">${(Number(r.deribit_prob_yes || 0.5) * 100).toFixed(1)}%</td>
        <td class="num">${(Number(r.market_prob_yes || 0.5) * 100).toFixed(1)}¢</td>
        <td class="num ${edgeNum >= 4 ? 'gain' : (edgeNum < 0 ? 'loss' : '')}">${edgeNum >= 0 ? '+' : ''}${edgeNum.toFixed(2)}%</td>
        <td><span class="pill ${pillCls}" style="font-size:11px;">${escapeHtml(act)}</span></td>
      </tr>`;
    }
    html += `</tbody></table></div>`;
  }
  html += `</div>`;

  // 支柱二表格：慢速事件盘官方 LP 双边做市（固定高度滚动）
  html += `<div style="margin-top:14px;">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
      <strong style="font-size:13px;">${loc('慢速事件盘官方 LP 双边挂单矩阵（0% Maker 费率 · 远离 HFT 毒流）', 'Slow-Event Official LP Two-Sided Quotes (0% Maker Fee)')}</strong>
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
      <th class="num">${loc('二次方得分', 'LP Score')}</th>
      <th class="num">${loc('净库存', 'Inv')}</th>
    </tr></thead><tbody>`;
    for (const q of slpQuotes) {
      const bStr = q.bid_price != null ? `${(q.bid_price * 100).toFixed(1)}¢` : '--';
      const aStr = q.ask_price != null ? `${(q.ask_price * 100).toFixed(1)}¢` : '--';
      html += `<tr>
        <td title="${escapeHtml(q.question || '')}">${escapeHtml(String(q.question || '').slice(0, 58))} <span class="sec-sub">(${Number(q.expiry_days || 0).toFixed(0)}d)</span></td>
        <td class="num">$${Math.round(Number(q.liquidity_usd || 0) / 1000)}k / $${Number(q.rewards_daily_usd || 0).toFixed(0)}</td>
        <td class="num">${(Number(q.market_bid || 0) * 100).toFixed(1)}¢ / ${(Number(q.market_ask || 0) * 100).toFixed(1)}¢</td>
        <td class="num"><span class="gain">${bStr}</span> / <span class="loss">${aStr}</span></td>
        <td class="num">${(Number(q.lp_score_norm || 0) * 100).toFixed(0)}%</td>
        <td class="num">${Number(q.inventory_shares || 0).toFixed(1)}</td>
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

function selectPrismMindAutoDebate(idx) {
  const list = Array.isArray(_prismMindState.autoDebates) ? _prismMindState.autoDebates : [];
  const item = list[Number(idx)];
  if (!item) return;
  _prismMindState.debate = item;
  if (_predictionCache && _predEngineTab === 'prismmind') renderPredictionEnginePanel(_predictionCache, true);
}

let _sfAgentState = {
  loadingEvents: false,
  investigating: false,
  settling: false,
  events: [],
  selectedIdx: -1,
  report: null,
  arena: null,
  statusMsg: '',
};

async function loadSuperforecasterEventsUI(fetchRemote = true) {
  if (_sfAgentState.loadingEvents) return;
  _sfAgentState.loadingEvents = true;
  _sfAgentState.statusMsg = fetchRemote
    ? loc('正在从 Polymarket 拉取今日慢速现实事件（已过滤 5m/体育）…', 'Fetching live Polymarket slow reality events...')
    : '';
  if (_predictionCache && _predEngineTab === 'prismmind') renderPredictionEnginePanel(_predictionCache, true);
  try {
    const res = await fetch(`/api/prism-mind/superforecaster/status?fetch_events=${fetchRemote ? '1' : '0'}&limit=8`, { cache: 'no-store' });
    const d = await readJsonSafe(res);
    if (res.ok && d.ok) {
      _sfAgentState.arena = d.arena || _sfAgentState.arena;
      if (Array.isArray(d.slow_events) && d.slow_events.length > 0) {
        _sfAgentState.events = d.slow_events;
        if (_sfAgentState.selectedIdx < 0 || _sfAgentState.selectedIdx >= d.slow_events.length) {
          _sfAgentState.selectedIdx = 0;
        }
        _sfAgentState.statusMsg = loc(`已精选 ${d.slow_events.length} 条高流量慢速现实事件`, `Loaded ${d.slow_events.length} slow reality events`);
      } else if (fetchRemote) {
        _sfAgentState.statusMsg = loc('暂未匹配到符合流动性的慢盘事件，可直接在上方手动输入任意问题侦查', 'No liquid slow events returned; enter any custom question above.');
      }
    }
  } catch (err) {
    _sfAgentState.statusMsg = loc('事件拉取异常：', 'Event load failed: ') + String(err);
  }
  _sfAgentState.loadingEvents = false;
  if (_predictionCache && _predEngineTab === 'prismmind') renderPredictionEnginePanel(_predictionCache, true);
}

function selectSuperforecasterEventUI(idx) {
  _sfAgentState.selectedIdx = Number(idx);
  const ev = _sfAgentState.events[Number(idx)];
  if (ev) {
    _prismMindState.subject = ev.question;
    _prismMindState.marketProb = String(Math.round(Number(ev.market_prob_yes || 0.5) * 100));
  }
  if (_predictionCache && _predEngineTab === 'prismmind') renderPredictionEnginePanel(_predictionCache, true);
}

async function runSuperforecasterInvestigateUI() {
  if (_sfAgentState.investigating) return;
  const ev = (_sfAgentState.selectedIdx >= 0 && _sfAgentState.events[_sfAgentState.selectedIdx]) || null;
  const customQ = String(document.getElementById('pmSubjectInput')?.value ?? _prismMindState.subject ?? '').trim();
  const customP = Number(document.getElementById('pmMarketProbInput')?.value ?? _prismMindState.marketProb ?? 50) / 100.0;
  const useLlmEl = document.getElementById('pmUseLlmChk');
  const useLlm = useLlmEl ? Boolean(useLlmEl.checked) : true;

  const payload = ev && (!customQ || customQ === ev.question)
    ? {
        market_id: ev.market_id,
        question: ev.question,
        market_prob: ev.market_prob_yes,
        description: ev.description || '',
        resolution_source: ev.resolution_source || '',
        end_date: ev.end_date || '',
        use_llm: useLlm,
        record_to_arena: true,
      }
    : {
        question: customQ || (ev ? ev.question : ''),
        market_prob: Number.isFinite(customP) ? customP : 0.5,
        use_llm: useLlm,
        record_to_arena: true,
      };
  if (!payload.question) {
    _sfAgentState.statusMsg = loc('请先拉取并选择一条慢速事件，或在上方输入事件问题', 'Select an event or type a question first.');
    if (_predictionCache && _predEngineTab === 'prismmind') renderPredictionEnginePanel(_predictionCache, true);
    return;
  }

  _sfAgentState.investigating = true;
  _sfAgentState.statusMsg = loc('正在运行多轮 ReAct 自主搜证（Google/Bing/Wiki/HN + AI 红蓝防幻觉辩论）…', 'Running multi-turn ReAct investigation with AI debate...');
  if (_predictionCache && _predEngineTab === 'prismmind') renderPredictionEnginePanel(_predictionCache, true);
  try {
    const { res, data } = await postJsonApi('/api/prism-mind/superforecaster/investigate', payload, 420000);
    if (res.ok && data.ok) {
      _sfAgentState.report = data;
      _sfAgentState.arena = data.arena_summary || _sfAgentState.arena;
      _sfAgentState.statusMsg = loc(
        `侦查完成：${data.action} · 校准 ${(Number(data.final_prob_yes || 0) * 100).toFixed(1)}% vs 盘口 ${(Number(data.market_prob_yes || 0) * 100).toFixed(1)}%`,
        `Done: ${data.action} · ${(Number(data.final_prob_yes || 0) * 100).toFixed(1)}% vs ${(Number(data.market_prob_yes || 0) * 100).toFixed(1)}%`,
      );
      if (typeof pushNotification === 'function') {
        pushNotification({
          category: 'trade',
          level: data.action === 'ABSTAIN_HALLUCINATION' ? 'warn' : 'ok',
          title: loc(`Superforecaster 侦查完成：${data.action}`, `Superforecaster: ${data.action}`),
          body: String(data.rationale || ''),
          source: 'Superforecaster',
        });
      }
    } else {
      _sfAgentState.statusMsg = loc('侦查失败：', 'Investigation failed: ') + String(data.error || res.status);
    }
  } catch (err) {
    _sfAgentState.statusMsg = loc('侦查请求异常：', 'Request error: ') + String(err);
  }
  _sfAgentState.investigating = false;
  if (_predictionCache && _predEngineTab === 'prismmind') renderPredictionEnginePanel(_predictionCache, true);
}

async function settleSuperforecasterArenaUI() {
  if (_sfAgentState.settling) return;
  _sfAgentState.settling = true;
  _sfAgentState.statusMsg = loc('正在向 Polymarket 官方 Gamma 核对已到期事件结算…', 'Checking official Gamma resolutions...');
  if (_predictionCache && _predEngineTab === 'prismmind') renderPredictionEnginePanel(_predictionCache, true);
  try {
    const { res, data } = await postJsonApi('/api/prism-mind/superforecaster/settle', {}, 30000);
    if (res.ok && data.ok) {
      _sfAgentState.arena = data.summary || _sfAgentState.arena;
      _sfAgentState.statusMsg = loc(`官方结算完成：新结算 ${data.newly_settled_count || 0} 场`, `Settled ${data.newly_settled_count || 0} newly resolved events`);
    }
  } catch (err) {
    _sfAgentState.statusMsg = loc('结算查询异常：', 'Settle failed: ') + String(err);
  }
  _sfAgentState.settling = false;
  if (_predictionCache && _predEngineTab === 'prismmind') renderPredictionEnginePanel(_predictionCache, true);
}

function _renderSuperforecasterDeskHtml() {
  const st = _sfAgentState;
  const rep = st.report;
  const arena = st.arena || {};
  const evHtml = st.events.length
    ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px;">` + st.events.map((e, i) => {
        const active = i === st.selectedIdx;
        return `<button type="button" class="btn ${active ? 'btn-primary' : 'btn-ghost'}" style="height:26px;padding:0 9px;font-size:11px;" onclick="selectSuperforecasterEventUI(${i})" title="${escapeHtml(e.question)}">${escapeHtml(String(e.question).slice(0, 36))} · ${(Number(e.market_prob_yes || 0) * 100).toFixed(0)}%</button>`;
      }).join('') + `</div>`
    : '';

  let repHtml = '';
  if (rep) {
    const actCls = rep.action === 'BET_YES' ? 'pill-gain' : (rep.action === 'BET_NO' ? 'pill-loss' : 'pill-warn');
    const emo = Number(rep.crowd_emotion_score || 50);
    const emoCls = emo >= 70 ? 'pill-loss' : (emo <= 30 ? 'pill-warn' : 'pill-gain');
    const traceRows = (rep.investigation_trace || []).map((t) => {
      if (t.stage && t.stage.startsWith('TOOL_ROUND_')) {
        return `<div class="apple-gate-row"><span class="apple-dot ${t.hits_added > 0 ? 'ok' : 'warn'}"></span><div class="apple-gate-main"><span class="apple-gate-title">${escapeHtml(t.stage)} · ${escapeHtml(t.tool)}("${escapeHtml(t.query)}")</span></div><span class="apple-gate-val">+${Number(t.hits_added || 0)} ${loc('条证据', 'evid')}</span></div>`;
      }
      if (t.stage === 'STAGE2_GAP_REVIEW') {
        return `<div class="apple-gate-row"><span class="apple-dot info"></span><div class="apple-gate-main"><span class="apple-gate-title">${loc('第 2 轮缺口复审', 'Round-2 Gap Audit')} · ${escapeHtml(t.gap_reason || (t.need_more ? 'Need follow-up' : 'Sufficient'))}</span></div><span class="apple-gate-val">${t.need_more ? loc('触发追查', 'Follow-up') : loc('证据充足', 'Done')}</span></div>`;
      }
      return '';
    }).join('');
    const opRows = (rep.opinions || []).map((o) =>
      `<div class="apple-gate-row"><span class="apple-dot ${o.stance === 'BULL' ? 'ok' : (o.stance === 'BEAR' ? 'err' : 'warn')}"></span><div class="apple-gate-main"><span class="apple-gate-title">${escapeHtml(o.role)} (${escapeHtml(o.stance)} · ${(Number(o.prob_yes || 0) * 100).toFixed(1)}% · ${escapeHtml(o.engine_mode || '')})</span><span class="sec-sub" style="display:block;font-size:11.3px;">${escapeHtml(o.thesis || '')}</span></div></div>`
    ).join('');
    repHtml = `<div class="apple-gate-list" style="margin-bottom:8px;">
      <div class="apple-gate-row"><span class="apple-dot ${rep.hallucination_rate === 0 ? 'ok' : 'err'}"></span><div class="apple-gate-main"><span class="apple-gate-title">${escapeHtml(rep.rationale || '')}</span><span class="sec-sub" style="display:block;font-size:11.3px;">${loc('叙事诊断：', 'Narrative: ')}${escapeHtml(rep.narrative_summary || '')}</span></div><span class="pill ${actCls}">${escapeHtml(rep.action)}</span></div>
      <div class="apple-gate-row"><span class="apple-dot ok"></span><div class="apple-gate-main"><span class="apple-gate-title">${loc('人性情绪温度 / 幻觉率 / 搜证调用', 'Crowd Emotion / Hallucination / Tools')}</span><span class="sec-sub" style="display:block;font-size:11.2px;">${loc('认错失效条件：', 'Invalidation Trigger: ')}${escapeHtml(rep.invalidation_trigger || '--')}</span></div><span class="pill ${emoCls}">${escapeHtml(rep.crowd_bias || 'RATIONAL')} (${emo}/100)</span></div>
    </div>
    <div class="pred-ledger-scroll" style="max-height:220px;"><div class="apple-gate-list">${traceRows}${opRows}</div></div>`;
  } else {
    repHtml = `<div class="empty" style="padding:14px;">${loc('点击「拉取今日慢速现实事件」选一条高流动性事件，再点「启动 AI 多轮自主侦查」——Agent 将自主拆题、跨 Google/Bing/Wiki/HN 多轮搜证、识别散户狂热并自动写入 Brier 赛马账本。', 'Load slow reality events and run multi-turn ReAct investigation with AI + Brier Arena tracking.')}</div>`;
  }

  const skillTxt = arena.brier_skill_score !== null && arena.brier_skill_score !== undefined
    ? `${(Number(arena.brier_skill_score) * 100).toFixed(1)}%`
    : '--';
  const arenaLine = `${loc('待结算', 'Open')} ${Number(arena.open_count || 0)} · ${loc('官方已结', 'Settled')} ${Number(arena.settled_count || 0)} · Skill ${skillTxt}`;

  return `<div class="sgroup-card" style="padding:14px;margin-top:12px;">
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:8px;">
      <div>
        <b style="font-size:13px;color:var(--ink);">${loc('Superforecaster 自主多轮搜证侦探 Agent（ReAct · 多源验真 · Brier 赛马）', 'Superforecaster ReAct Detective Agent & Brier Arena')}</b>
        <span class="sec-sub" style="margin-left:8px;font-size:11.3px;">${escapeHtml(arenaLine)}</span>
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;">
        <button type="button" class="btn btn-ghost" style="height:28px;font-size:11.5px;" ${st.loadingEvents ? 'disabled' : ''} onclick="loadSuperforecasterEventsUI(true)">${st.loadingEvents ? loc('拉取中…', 'Loading...') : loc('拉取今日慢速现实事件', 'Load Slow Events')}</button>
        <button type="button" class="btn btn-primary" style="height:28px;font-size:11.5px;" ${st.investigating ? 'disabled' : ''} onclick="runSuperforecasterInvestigateUI()">${st.investigating ? loc('多轮搜证中…', 'Investigating...') : loc('启动 AI 多轮自主侦查', 'Run ReAct Detective')}</button>
        <button type="button" class="btn btn-ghost" style="height:28px;font-size:11.5px;" ${st.settling ? 'disabled' : ''} onclick="settleSuperforecasterArenaUI()">${st.settling ? loc('结算中…', 'Settling...') : loc('官方 Gamma 结算赛马', 'Settle Brier Arena')}</button>
      </div>
    </div>
    ${st.statusMsg ? `<div style="font-size:11.5px;color:var(--ink-2);margin-bottom:8px;">${escapeHtml(st.statusMsg)}</div>` : ''}
    ${evHtml}
    ${repHtml}
  </div>`;
}

function _renderPrismMindPanel() {
  const db = _prismMindState.debate;
  const fg = _prismMindState.forge;
  const mem = _prismMindState.memory || {};
  const autoList = Array.isArray(_prismMindState.autoDebates) ? _prismMindState.autoDebates : [];
  let html = `<div class="pred-lab-wrap">
    <div class="pred-lab-toolbar" style="margin-bottom:10px;">
      <div class="pred-lab-controls" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <span class="pill pill-info"><span class="apple-dot ok" style="display:inline-block;margin-right:5px;"></span>${loc('7×24 全自动调度中 · 5-Agent 90s / 因果记忆与工坊 10m', '7x24 Autopilot · 5-Agent 90s / Critic & Forge 10m')}</span>
        <span class="pill pill-mute">${loc(`因果记忆 ${mem.total_records || 0} 条`, `${mem.total_records || 0} Causal Memories`)}</span>
        <span class="sec-sub">${loc(`已自动研投 ${autoList.length} 个高优事件 · 零点击自动刷新`, `${autoList.length} auto-debated events · Zero-Click`)}</span>
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;">
        <button type="button" class="btn btn-ghost" onclick="setPredLedgerTab('autopilot')">${loc('调度中心', 'Autopilot Center')}</button>
        <button type="button" class="btn btn-ghost" onclick="loadPrismMindAutoStatus(true)">${loc('同步自动产出', 'Sync Auto Output')}</button>
      </div>
    </div>`;
  if (autoList.length > 0) {
    html += `<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:10px;">
      <span class="sec-sub" style="font-size:11.5px;">${loc('最新自动研投标的：', 'Latest Auto-Debated:')}</span>` +
      autoList.slice(0, 4).map((item, idx) => {
        const active = db && db.subject === item.subject;
        const label = String(item.subject || '').slice(0, 34);
        return `<button type="button" class="btn ${active ? 'btn-primary' : 'btn-ghost'}" style="height:26px;padding:0 10px;font-size:11px;" onclick="selectPrismMindAutoDebate(${idx})">${escapeHtml(label)} · ${escapeHtml(item.action || 'PASS')}</button>`;
      }).join('') + `</div>`;
  }
  html += `<div style="display:grid;grid-template-columns:1.15fr 1fr;gap:12px;">
      <div class="sgroup-card" style="padding:14px;">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;">
          <b style="font-size:13px;color:var(--ink);">${loc('防幻觉 5-Agent 研投辩论台（Evidence-ID Grounded）', 'Anti-Hallucination 5-Agent Debate Desk')}</b>
          <span class="pill pill-info" style="font-size:11px;">${loc(`因果记忆 ${mem.total_records || 0} 条`, `${mem.total_records || 0} Causal Memories`)}</span>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px;">
          <input id="pmSubjectInput" type="text" class="cfg-input" style="flex:1;min-width:180px;height:32px;" value="${escapeHtml(_prismMindState.subject || '')}" oninput="_prismMindState.subject=this.value" placeholder="${loc('输入事件问题或标的', 'Event or ticker')}">
          <input id="pmMarketProbInput" type="number" class="cfg-input" style="width:76px;height:32px;" min="2" max="98" value="${escapeHtml(_prismMindState.marketProb || '55')}" oninput="_prismMindState.marketProb=this.value" title="${loc('市场概率%', 'Market Prob %')}">
          <input id="pmPriorProbInput" type="number" class="cfg-input" style="width:76px;height:32px;" min="2" max="98" value="${escapeHtml(_prismMindState.priorProb || '')}" oninput="_prismMindState.priorProb=this.value" placeholder="${loc('先验%', 'Prior%')}" title="${loc('可选量化先验%', 'Optional Quant Prior %')}">
          <button type="button" class="btn btn-primary" style="height:32px;" ${_prismMindState.debating ? 'disabled' : ''} onclick="runPrismMindDebateUI()">${_prismMindState.debating ? loc('辩论中…', 'Running...') : loc('启动 5-Agent 研投', 'Run 5-Agent')}</button>
        </div>
        <label style="display:inline-flex;align-items:center;gap:6px;font-size:11.5px;color:var(--muted);margin-bottom:8px;cursor:pointer;">
          <input id="pmUseLlmChk" type="checkbox" ${_prismMindState.useLlm ? 'checked' : ''} onchange="togglePrismMindUseLlm(this.checked)"> ${loc('使用已配置的云端 / Ollama 大模型（不勾选则运行 $0 确定性本地引擎）', 'Use configured LLM gateway (unchecked = $0 deterministic local engine)')}
        </label>`;
  if (db) {
    const actCls = db.action === 'BET_YES' ? 'pill-gain' : (db.action === 'BET_NO' ? 'pill-loss' : 'pill-warn');
    html += `<div class="apple-gate-list" style="margin-bottom:8px;">
      <div class="apple-gate-row"><span class="apple-dot ${db.hallucination_rate === 0 ? 'ok' : 'warn'}"></span><div class="apple-gate-main"><span class="apple-gate-title">${escapeHtml(db.rationale || '')}</span></div><span class="pill ${actCls}">${escapeHtml(db.action)}</span></div>
      <div class="apple-gate-row"><span class="apple-dot ok"></span><div class="apple-gate-main"><span class="apple-gate-title">${loc('防幻觉审计 / 共识度 / 建议凯利仓位', 'Hallucination Rate / Consensus / Kelly')}</span></div><span class="apple-gate-val">${loc('幻觉率', 'Halluc.')} ${(Number(db.hallucination_rate || 0) * 100).toFixed(0)}% · ${loc('共识', 'Cons.')} ${(Number(db.consensus_score || 0) * 100).toFixed(0)}% · Kelly ${(Number(db.suggested_kelly_frac || 0) * 100).toFixed(2)}%</span></div>
    </div>`;
    html += `<div class="pred-ledger-scroll" style="max-height:240px;"><div class="apple-gate-list">` + (db.opinions || []).map(op =>
      `<div class="apple-gate-row"><span class="apple-dot ${op.stance === 'BULL' ? 'ok' : (op.stance === 'BEAR' ? 'err' : 'warn')}"></span><div class="apple-gate-main"><span class="apple-gate-title">${escapeHtml(op.role)} (${escapeHtml(op.stance)} · ${(Number(op.prob_yes || 0) * 100).toFixed(1)}%)</span><span class="sec-sub" style="display:block;font-size:11.5px;">${escapeHtml(op.thesis || '')}</span></div></div>`
    ).join('') + `</div></div>`;
  } else {
    html += `<div class="empty" style="padding:20px;">${loc('后台调度引擎每 90 秒自动抓取高优事件运行 Sentinel → Quantist → Skeptic → GroundingAuditor → RiskGate 辩论；亦可在此输入任意主题手动定向研投。', 'Autopilot runs 5-Agent evidence-grounded debates every 90s; or enter any topic above for on-demand debate.')}</div>`;
  }
  html += `</div>
      <div class="sgroup-card" style="padding:14px;">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;">
          <b style="font-size:13px;color:var(--ink);">${loc('安全 AST 策略工坊（物理零未来函数验证）', 'Safe AST Strategy Forge (Zero-Lookahead Proof)')}</b>
          <span class="pill pill-mute" style="font-size:11px;">MCP: prismquant mcp</span>
        </div>
        <div style="display:flex;gap:6px;margin-bottom:10px;">
          <input id="pmForgePromptInput" type="text" class="cfg-input" style="flex:1;height:32px;" value="${escapeHtml(_prismMindState.forgePrompt || '')}" oninput="_prismMindState.forgePrompt=this.value" placeholder="${loc('输入策略思路（如：动量突破 或 均值回归）', 'Describe strategy idea')}">
          <button type="button" class="btn btn-primary" style="height:32px;" ${_prismMindState.forging ? 'disabled' : ''} onclick="runPrismMindForgeUI()">${_prismMindState.forging ? loc('体检中…', 'Auditing...') : loc('编译并零未来体检', 'Forge & Audit')}</button>
        </div>`;
  if (fg) {
    const wf = fg.walk_forward || {};
    const isM = wf.in_sample_60pct || {};
    const oosM = wf.out_of_sample_40pct || {};
    html += `<div class="apple-gate-list">
      <div class="apple-gate-row"><span class="apple-dot ${fg.approved ? 'ok' : 'err'}"></span><div class="apple-gate-main"><span class="apple-gate-title">${escapeHtml(fg.title || '')}</span></div><span class="pill ${fg.approved ? 'pill-gain' : 'pill-loss'}">${escapeHtml(fg.overfit_verdict || '')}</span></div>
      <div class="apple-gate-row"><span class="apple-dot ${(fg.prefix_invariance && fg.prefix_invariance.passed) ? 'ok' : 'err'}"></span><div class="apple-gate-main"><span class="apple-gate-title">${loc('Prefix Invariance 物理零未来函数验证', 'Prefix Invariance Zero-Lookahead Proof')}</span></div><span class="apple-gate-val">${escapeHtml((fg.prefix_invariance && fg.prefix_invariance.reason) || 'N/A')}</span></div>
      <div class="apple-gate-row"><span class="apple-dot ok"></span><div class="apple-gate-main"><span class="apple-gate-title">${loc('Purged Walk-Forward：IS (60%) vs OOS (40%)', 'Purged Walk-Forward IS vs OOS')}</span></div><span class="apple-gate-val">IS ${isM.total_return_pct ?? '-'}% (SR ${isM.sharpe ?? '-'}) | OOS ${oosM.total_return_pct ?? '-'}% (SR ${oosM.sharpe ?? '-'})</span></div>
    </div>`;
  } else {
    html += `<div class="empty" style="padding:20px;">${loc('输入自然语言策略思路，系统自动执行双重 AST 沙盒审计、Prefix Invariance 前缀不变性物理证明与 60/40 Purged Walk-Forward 样本外衰减体检。', 'Describe a strategy to run AST sandbox audit, Prefix Invariance zero-lookahead proof, and Purged Walk-Forward check.')}</div>`;
  }
  html += `</div></div>
    ${_renderSuperforecasterDeskHtml()}
    <div class="sgroup-card" style="padding:14px;margin-top:12px;">
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;">
        <b style="font-size:13px;color:var(--ink);">${loc('预测市场假设演化台账（HypothesisRegistry · 隔离沙盒 + Benchmark Zoo + DSR）', 'Prediction Hypothesis Registry (Isolated Sandbox + Benchmark Zoo + DSR)')}</b>
        <span class="pill pill-mute" style="font-size:11px;">${loc('美股 / 加密 / 预测 三域物理隔离', 'TradFi / Crypto / Prediction Isolated')}</span>
      </div>
      <div id="predHypothesisInlineBox">${_buildHypothesisRegistryHtml('prediction')}</div>
    </div>
  </div>`;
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
      { y: 10, ids: ['tradfi_lab_stress', 'tradfi_lab_gex'], t: loc('黑天鹅 + GEX', 'Stress + GEX'), s: loc('尾部风险 / 伽马', 'CVaR99 / Gamma') },
      { y: 54, ids: ['tradfi_lab_debate', 'tradfi_lab_rmt'], t: loc('红蓝投委 + RMT', 'IC Debate + RMT'), s: loc('对抗裁决 / 测地线', 'Debate / Regime') },
      { y: 98, ids: ['tradfi_lab_overfit', 'tradfi_lab_prismflow'], t: loc('抗过拟合 + 因子', 'PBO + PrismFlow'), s: loc('DSR / 3代进化', 'DSR / SymEvo') },
      { y: 142, ids: ['tradfi_lab_hypotheses', 'tradfi_narrative_detective'], t: loc('假设演化 + 叙事侦探', 'Hypotheses + Narrative'), s: loc('沙盒淘汰 · 人性宏观', 'Sandbox · Macro Mania') },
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
      { y: 8, id: 'crypto_omni_autopilot', t: loc('全市场矩阵 & Alpha-X', 'Matrix & Alpha-X'), s: loc('多周期信号推进', 'Multi-TF Alpha') },
      { y: 52, id: 'crypto_pulse_arb', t: loc('跨三所费率套利雷达', '3-Venue Funding Arb'), s: loc('PrismPulse 拆单', 'Almgren-Chriss') },
      { y: 96, id: 'crypto_lev_audit', t: loc('杠杆压力测试矩阵', 'Leverage Stress'), s: loc('尾部破产蒙特卡洛', 'MC Tail Ruin') },
      { y: 140, id: 'crypto_narrative_detective', t: loc('人性情绪与拥挤侦探', 'Crowd Narrative Agent'), s: loc('恐慌贪婪 · 多空比 · AI', 'F&G · L/S · AI') },
    ];
    let paths = '';
    for (const s of sources) {
      const cy = s.y + 16;
      const d = `M 148 ${cy} C 194 ${cy}, 200 93, 232 93`;
      paths += `<path d="${d}" class="mc-flow-line"/><path d="${d}" class="${beamCls(['crypto_omni_autopilot', 'crypto_pulse_arb'])}" data-topo-beam="crypto_omni_autopilot,crypto_pulse_arb"/>`;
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
    { y: 16, ids: ['pred_arb_radar', 'pred_deribit_surface', 'pred_slow_lp_maker', 'pred_calibration_lab', 'pred_clob_preview', 'pred_superforecaster_arena'], t: loc('预测自治 (6 引擎)', 'Pred Core (6)'), s: loc('曲面 · 做市 · 侦探 · 门禁', 'Surface · LP · Agent · Gate') },
    { y: 76, ids: ['prism_make_ws_sync', 'prism_make_quotes_and_arb', 'prism_make_causal_backtest'], t: loc('PrismMake 做市 (3)', 'PrismMake MM (3)'), s: loc('双路WS · A-S · L2审计', 'Dual-WS · A-S · L2') },
    { y: 136, ids: ['prism_mind_auto_debate', 'prism_mind_critic_and_forge', 'prism_mind_hypothesis_evolution'], t: loc('PrismMind 研投 (3)', 'PrismMind OS (3)'), s: loc('5-Agent · 记忆 · 演化', '5-Agent · Mem · Evo') },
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
      { key: 'tradfi_lab', title: loc('美股 V5 前沿实验室全自动矩阵', 'US V5 Frontier Lab Engines'), gridCls: 'mc-grid cols-4' },
    ],
    crypto: [
      { key: 'crypto', title: loc('加密衍生品全自动核心引擎', 'Crypto Derivatives Core Engines'), gridCls: 'mc-grid' },
    ],
    prediction: [
      { key: 'prediction', title: loc('预测市场自治引擎', 'Prediction Market Autopilot'), gridCls: 'mc-grid' },
      { key: 'prism_make', title: loc('PrismMake 高频做市引擎', 'PrismMake High-Freq Market Making'), gridCls: 'mc-grid' },
      { key: 'prism_mind', title: loc('PrismMind 防幻觉研投引擎', 'PrismMind 5-Agent Research OS'), gridCls: 'mc-grid' },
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
  const pv = _predClobPreview || d.clob_preview || null;
  const apPillGate = _renderAutopilotPill(d.autopilot_status, 'pred_clob_preview');

  let html = `<div class="pred-lab-wrap">
    <div class="pred-lab-toolbar">
      <div class="pred-lab-controls">
        <span class="pill ${gate.live_unlocked ? 'pill-gain' : 'pill-warn'}" style="font-size:11.5px;">${escapeHtml(localizeBackendText(gate.summary || loc('5 重实盘安全门禁检查中', '5-Layer Live Gate')))}</span>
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

  return `${hdrStrip}<div class="pred-event-grid">${cards}</div>`;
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

  // 4) 底部纯粹 3 签账本 + 独立量化引擎工作台
  renderPredictionLedgerPanel(d);
  renderPredictionEnginePanel(d);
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

let _industrialCache = null;

function toggleIndustrialQuantCard() {
  const card = document.getElementById('industrialQuantCard');
  const btn = document.getElementById('industrialToggleBtn');
  if (!card) return;
  const collapsed = card.classList.toggle('collapsed');
  const head = card.querySelector('.survival-head');
  if (head) head.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
  if (btn) btn.textContent = collapsed ? loc('展开', 'Expand') : loc('收起', 'Collapse');
  if (!collapsed && !_industrialCache) {
    loadIndustrialOverview(false);
  }
}

async function loadIndustrialOverview(recordAudit = false) {
  const body = document.getElementById('industrialQuantBody');
  if (body && !_industrialCache) {
    pqSetHtml(body, `<div style="padding:12px 16px;font-size:12px;color:var(--muted)">${loc('正在运算海龟 CTA、协整配对、延迟压测与低频 Regime 守门人…', 'Running Turtle CTA, Pairs Stat-Arb, Latency Gate & Regime Gate...')}</div>`);
  }
  try {
    const res = recordAudit
      ? await fetch('/api/industrial/run-audit', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-PrismQuant-Token': CSRF || '' },
          body: JSON.stringify({ latency_ms: 500 }),
        })
      : await fetch('/api/industrial/overview?latency_ms=500', { cache: 'no-store' });
    const data = await readJsonSafe(res);
    if (!res.ok || !data.ok) {
      throw new Error(data.error || ('HTTP ' + res.status));
    }
    _industrialCache = data;
    renderIndustrialQuantCard(data);
  } catch (err) {
    if (body) {
      pqSetHtml(body, `<div style="padding:12px 16px;font-size:12px;color:var(--loss)">${loc('工业量化底座读取失败：', 'Industrial overview failed: ')}${escapeHtml(String(err))}</div>`);
    }
  }
}

async function submitIndustrialKnowledgeNote(ev) {
  if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
  const titleEl = document.getElementById('indNoteTitle');
  const contentEl = document.getElementById('indNoteContent');
  const fbEl = document.getElementById('indNoteFeedback');
  const title = String(titleEl ? titleEl.value : '').trim();
  const domain = String(pqSelectGetValue('pqIndNoteDomain', 'tradfi') || 'tradfi').trim();
  const content = String(contentEl ? contentEl.value : '').trim();
  if (!content) {
    if (fbEl) fbEl.textContent = loc('请先粘贴研报观点或交易想法正文。', 'Please enter research note content first.');
    return;
  }
  if (fbEl) fbEl.textContent = loc('正在存入本地知识库并执行四重防过拟合绞肉机审计…', 'Saving note to Knowledge Vault and running 4-stage audit...');
  try {
    const res = await fetch('/api/industrial/ingest-note', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-PrismQuant-Token': CSRF || '' },
      body: JSON.stringify({ title: title || loc('看板研报笔记', 'Dashboard Note'), domain, content, latency_ms: 500 }),
    });
    const out = await readJsonSafe(res);
    if (!res.ok || !out.ok) throw new Error(out.error || ('HTTP ' + res.status));
    if (titleEl) titleEl.value = '';
    if (contentEl) contentEl.value = '';
    const verdict = `${out.overfit_verdict || '--'} | OOS SR ${Number(out.oos_sharpe || 0).toFixed(2)} | DSR ${(Number(out.dsr_prob || 0) * 100).toFixed(1)}% | ${out.latency_verdict || '--'}`;
    if (fbEl) fbEl.textContent = loc('四重绞肉机完成：', 'Audit finished: ') + verdict;
    await loadIndustrialOverview(false);
  } catch (err) {
    if (fbEl) fbEl.textContent = loc('研究流水线失败：', 'Research pipeline failed: ') + String(err);
  }
}

async function syncIndustrialCrossAssetData() {
  const fb = document.getElementById('indSyncStatus');
  if (fb) fb.textContent = loc('正在从 Yahoo + Binance 拉取 12 个跨资产 3 年免费真日线…', 'Syncing 12 cross-asset daily series from Yahoo + Binance...');
  try {
    const res = await fetch('/api/industrial/sync-data', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-PrismQuant-Token': CSRF || '' },
      body: JSON.stringify({ force: true }),
    });
    const out = await readJsonSafe(res);
    if (!res.ok || !out.ok) throw new Error(out.error || ('HTTP ' + res.status));
    if (out.overview && out.overview.ok) {
      _industrialCache = out.overview;
      renderIndustrialQuantCard(out.overview);
    }
    const fbAfter = document.getElementById('indSyncStatus');
    const sc = (out.sync || {}).synced_count || 0;
    const ec = (out.sync || {}).error_count || 0;
    if (fbAfter) fbAfter.textContent = loc(`已同步 ${sc} 个跨资产真日线（失败 ${ec}）`, `Synced ${sc} assets (${ec} errors)`);
  } catch (err) {
    const fbErr = document.getElementById('indSyncStatus');
    if (fbErr) fbErr.textContent = loc('跨资产同步失败：', 'Sync failed: ') + String(err);
  }
}

let _marketNarrativeState = {
  domain: '',
  symbolByDomain: { tradfi: 'SPY', crypto: 'BTCUSDT' },
  arena: null,
  busy: false,
  feedback: '',
  feedbackOk: true,
};

function _resolveNarrativeDomain() {
  if (_marketNarrativeState.domain === 'tradfi' || _marketNarrativeState.domain === 'crypto') {
    return _marketNarrativeState.domain;
  }
  return (typeof _activeDomain !== 'undefined' && _activeDomain === 'crypto') ? 'crypto' : 'tradfi';
}

function selectMarketNarrativeDomain(dom, presetSymbol) {
  const clean = dom === 'crypto' ? 'crypto' : 'tradfi';
  _marketNarrativeState.domain = clean;
  if (presetSymbol) {
    _marketNarrativeState.symbolByDomain[clean] = String(presetSymbol).toUpperCase();
  }
  renderMarketNarrativeDesk();
}

function renderMarketNarrativeDesk() {
  const host = document.getElementById('indNarrativeDeskBody');
  if (!host) return;
  const dom = _resolveNarrativeDomain();
  const curSym = _marketNarrativeState.symbolByDomain[dom] || (dom === 'crypto' ? 'BTCUSDT' : 'SPY');
  const arena = _marketNarrativeState.arena || {};
  const byDom = (arena.by_domain || {})[dom] || {};
  const rep = byDom.latest_report || (arena.latest_reports || {})[dom] || null;
  const presets = dom === 'crypto' ? ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'] : ['SPY', 'QQQ', 'NVDA'];

  const regCode = rep ? String(rep.narrative_regime || 'RATIONAL_RANGE') : '--';
  const regCls = (regCode === 'PANIC_CRASH' || regCode === 'EUPHORIA_BUBBLE')
    ? 'pill-loss'
    : (regCode === 'FEAR_OVERSOLD' ? 'pill-warn' : (regCode === 'HEALTHY_TREND' ? 'pill-gain' : 'pill-mute'));
  const mania = rep ? Number(rep.crowd_mania_score ?? 50) : null;
  const riskPct = rep ? (Number(rep.downside_risk_prob ?? 0.5) * 100).toFixed(0) + '%' : '--';
  const multPct = rep ? (Number(rep.risk_multiplier ?? 1.0) * 100).toFixed(0) + '%' : '--';
  const hallPct = rep ? (Number(rep.hallucination_rate ?? 0) * 100).toFixed(1) + '%' : '--';
  const snap = (rep && rep.macro_snapshot) || {};

  let macroFacts = '';
  if (rep) {
    if (dom === 'tradfi') {
      const parts = [];
      if (snap.vix_level != null) parts.push(`VIX ${Number(snap.vix_level).toFixed(2)}`);
      if (snap.vix_term_ratio != null) parts.push(`VIX/VIX3M ${Number(snap.vix_term_ratio).toFixed(3)}`);
      if (snap.tnx_yield_pct != null) parts.push(`10Y ${Number(snap.tnx_yield_pct).toFixed(2)}%`);
      if (snap.credit_spread_hyg_minus_tlt_20d_pct != null) parts.push(`HYG-TLT ${Number(snap.credit_spread_hyg_minus_tlt_20d_pct) >= 0 ? '+' : ''}${Number(snap.credit_spread_hyg_minus_tlt_20d_pct).toFixed(2)}%`);
      macroFacts = parts.join(' · ');
    } else {
      const parts = [];
      if (snap.fear_greed_index != null) parts.push(`F&G ${snap.fear_greed_index}/100`);
      if (snap.funding_rate_ann_pct != null) parts.push(`${loc('年化费率', 'Fund Ann')} ${Number(snap.funding_rate_ann_pct) >= 0 ? '+' : ''}${Number(snap.funding_rate_ann_pct).toFixed(1)}%`);
      if (snap.global_long_short_ratio != null) parts.push(`${loc('散户多空比', 'Retail L/S')} ${Number(snap.global_long_short_ratio).toFixed(2)}`);
      if (snap.drawdown_60d_pct != null) parts.push(`60d DD ${Number(snap.drawdown_60d_pct).toFixed(1)}%`);
      macroFacts = parts.join(' · ');
    }
  }

  const traceRows = ((rep && rep.research_trace) || []).filter(t => String(t.stage || '').startsWith('TOOL_ROUND_') || t.stage === 'GAP_AUDIT_ROUND_2').map(t => {
    if (t.stage === 'GAP_AUDIT_ROUND_2') {
      return `<div class="ind-lat-row"><span>${loc('Round 2 缺口审计', 'Round 2 Gap Audit')}</span><span style="max-width:70%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${escapeHtml(t.gap_reason || '')}">${escapeHtml(t.gap_reason || (t.need_more ? 'Follow-up' : 'Sufficient'))}</span></div>`;
    }
    return `<div class="ind-lat-row"><span><b>${escapeHtml(t.tool || '')}</b> · ${escapeHtml(String(t.query || '').slice(0, 42))}</span><span>+${Number(t.hits_added || 0)} ${loc('证据', 'ev')}</span></div>`;
  }).join('');

  const hitStr = byDom.direction_hit_rate_pct != null ? `${Number(byDom.direction_hit_rate_pct).toFixed(1)}%` : '--';
  const skillStr = byDom.brier_skill_vs_baseline_pct != null
    ? `${Number(byDom.brier_skill_vs_baseline_pct) >= 0 ? '+' : ''}${Number(byDom.brier_skill_vs_baseline_pct).toFixed(1)}%`
    : '--';

  const bullOp = (rep && rep.bull_opinion) || {};
  const skepOp = (rep && rep.skeptic_opinion) || {};

  const html = `
    <div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px">
      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
        <button type="button" class="btn ${dom === 'tradfi' ? 'btn-primary' : 'btn-ghost'}" style="height:24px;padding:0 10px;font-size:11.2px" onclick="selectMarketNarrativeDomain('tradfi')">${loc('美股 TradFi', 'US Equities')}</button>
        <button type="button" class="btn ${dom === 'crypto' ? 'btn-primary' : 'btn-ghost'}" style="height:24px;padding:0 10px;font-size:11.2px" onclick="selectMarketNarrativeDomain('crypto')">${loc('加密货币 Crypto', 'Crypto')}</button>
        ${presets.map(p => `<button type="button" class="btn btn-ghost" style="height:22px;padding:0 7px;font-size:10.8px;${curSym === p ? 'border-color:var(--brand);color:var(--brand)' : ''}" onclick="selectMarketNarrativeDomain('${dom}','${p}')">${p}</button>`).join('')}
        <input id="indNarrativeSymInput" type="text" value="${escapeHtml(curSym)}" style="width:94px;height:24px;padding:0 7px;font-size:11.2px;border:1px solid var(--border);border-radius:6px;background:var(--sub-bg);color:var(--ink)" onchange="_marketNarrativeState.symbolByDomain['${dom}']=String(this.value||'').trim().toUpperCase()" />
      </div>
      <div style="display:flex;align-items:center;gap:6px">
        <button type="button" class="btn btn-primary" style="height:25px;padding:0 10px;font-size:11.2px" ${_marketNarrativeState.busy ? 'disabled' : ''} onclick="runMarketNarrativeAgentUI(true)">${_marketNarrativeState.busy ? loc('AI 多轮搜证中…', 'AI Investigating...') : loc('启动 AI 多轮侦查', 'Run AI ReAct Scan')}</button>
        <button type="button" class="btn btn-ghost" style="height:25px;padding:0 9px;font-size:11.2px" ${_marketNarrativeState.busy ? 'disabled' : ''} onclick="settleMarketNarrativeArenaUI()">${loc('刷新真实行情结算', 'Settle Real Prices')}</button>
      </div>
    </div>
    ${_marketNarrativeState.feedback ? `<div style="font-size:11.2px;margin-bottom:6px;color:${_marketNarrativeState.feedbackOk ? 'var(--gain)' : 'var(--loss)'}">${escapeHtml(_marketNarrativeState.feedback)}</div>` : ''}
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:10px">
      <div style="border:1px solid var(--border);border-radius:8px;padding:8px 10px;background:var(--sub-bg)">
        <div class="survival-kv"><span>${loc('最新侦查标的 / 叙事体制', 'Latest Symbol / Regime')}</span><span class="pill ${regCls}">${escapeHtml(rep ? `${rep.symbol} · ${regCode}` : loc('尚未侦查', 'No Scan Yet'))}</span></div>
        <div class="survival-kv"><span>${loc('人性狂热指数 (0恐慌-100泡沫)', 'Crowd Mania (0-100)')}</span><b>${mania != null ? `${mania}/100` : '--'} · ${escapeHtml(localizeBackendText((rep && rep.crowd_emotion_label) || '--'))}</b></div>
        <div class="survival-kv"><span>${loc('5日下行风险 / L1降风险乘数', '5d Downside Risk / L1 Mult')}</span><b>${riskPct} · ${multPct}</b></div>
        <div class="survival-kv"><span>${loc('幻觉率 / 搜证工具调用', 'Hallucination / Tool Calls')}</span><b class="${rep && Number(rep.hallucination_rate || 0) === 0 ? 'gain' : ''}">${hallPct} · ${rep ? Number(rep.tool_calls_used || 0) : 0} ${loc('次', 'calls')}</b></div>
        <div class="survival-kv"><span>${loc('5日验真赛马 (命中 / Skill / 待结)', '5d Arena (Hit / Skill / Open)')}</span><b>${hitStr} · ${skillStr} · ${Number(byDom.open_count || 0)}/${Number(byDom.settled_count || 0)}</b></div>
        ${macroFacts ? `<div style="font-size:11px;color:var(--ink-2);margin-top:5px">${escapeHtml(macroFacts)}</div>` : ''}
      </div>
      <div style="border:1px solid var(--border);border-radius:8px;padding:8px 10px;background:var(--sub-bg);max-height:175px;overflow-y:auto">
        ${rep ? `
          <div style="font-size:11.6px;font-weight:600;color:var(--ink);margin-bottom:4px">${escapeHtml(localizeBackendText(rep.headline_zh || ''))}</div>
          <div style="font-size:11px;color:var(--muted);line-height:1.45;margin-bottom:4px"><b>${loc('正方视角：', 'Bull: ')}</b>${escapeHtml(localizeBackendText(bullOp.thesis || bullOp.rationale || '--'))}</div>
          <div style="font-size:11px;color:var(--muted);line-height:1.45;margin-bottom:4px"><b>${loc('反方红队：', 'Skeptic: ')}</b>${escapeHtml(localizeBackendText(skepOp.thesis || skepOp.rationale || '--'))}</div>
          <div style="font-size:11px;color:var(--ink-2);line-height:1.4;margin-bottom:5px"><b>${loc('认错失效条件：', 'Invalidation: ')}</b>${escapeHtml(localizeBackendText(rep.invalidation_trigger || '--'))}</div>
          ${traceRows}
        ` : `<div style="font-size:11.5px;color:var(--muted);line-height:1.5">${loc('点击右上角「启动 AI 多轮侦查」，即可调用当前配置的大模型（如本地 $0 Qwen3.5 9B 或云端 API）联合 VIX/恐慌贪婪/散户多空比与双路新闻完成多轮自主搜证，并自动登记 5 日真实行情验真赛马。', 'Click "Run AI ReAct Scan" to invoke the configured LLM with VIX / Fear&Greed / Retail L/S & multi-source news, then record into the 5-day real-price verification arena.')}</div>`}
      </div>
    </div>`;
  pqSetHtml(host, html);
}

async function runMarketNarrativeAgentUI(useLlm = true) {
  if (_marketNarrativeState.busy) return;
  const dom = _resolveNarrativeDomain();
  const inp = document.getElementById('indNarrativeSymInput');
  const sym = String((inp && inp.value) || _marketNarrativeState.symbolByDomain[dom] || (dom === 'crypto' ? 'BTCUSDT' : 'SPY')).trim().toUpperCase();
  _marketNarrativeState.symbolByDomain[dom] = sym;
  _marketNarrativeState.busy = true;
  _marketNarrativeState.feedbackOk = true;
  _marketNarrativeState.feedback = loc(`正在用当前大模型对 ${sym} 开展多轮跨源搜证与红蓝辩论…`, `Running AI multi-round investigation on ${sym}...`);
  renderMarketNarrativeDesk();
  try {
    const { res, data } = await postJsonApi('/api/prism-mind/market-narrative/investigate', {
      domain: dom,
      symbol: sym,
      horizon_days: 5,
      use_llm: Boolean(useLlm),
      record_arena: true,
    }, 420000);
    if (!res.ok || !data.ok) {
      throw new Error(data.error || ('HTTP ' + res.status));
    }
    const stRes = await fetch('/api/prism-mind/market-narrative/status?domain=all', { cache: 'no-store' });
    const stData = await readJsonSafe(stRes);
    if (stRes.ok && stData.arena) {
      _marketNarrativeState.arena = stData.arena;
    }
    _marketNarrativeState.feedbackOk = true;
    _marketNarrativeState.feedback = loc(
      `侦查完成：${data.symbol} -> ${data.narrative_regime}（狂热 ${data.crowd_mania_score}/100 · 幻觉率 ${(Number(data.hallucination_rate || 0) * 100).toFixed(1)}% · 已登记 5 日赛马）`,
      `Done: ${data.symbol} -> ${data.narrative_regime} (Mania ${data.crowd_mania_score}/100, Hallucination ${(Number(data.hallucination_rate || 0) * 100).toFixed(1)}%)`
    );
  } catch (err) {
    _marketNarrativeState.feedbackOk = false;
    _marketNarrativeState.feedback = loc('多轮侦查失败：', 'Investigation failed: ') + String(err);
  } finally {
    _marketNarrativeState.busy = false;
    renderMarketNarrativeDesk();
  }
}

async function settleMarketNarrativeArenaUI() {
  if (_marketNarrativeState.busy) return;
  const dom = _resolveNarrativeDomain();
  _marketNarrativeState.busy = true;
  _marketNarrativeState.feedbackOk = true;
  _marketNarrativeState.feedback = loc('正在拉取真实收盘价核对到期赛马记录…', 'Settling due assessments against real market closes...');
  renderMarketNarrativeDesk();
  try {
    const { res, data } = await postJsonApi('/api/prism-mind/market-narrative/settle', { domain: 'all' }, 30000);
    if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
    if (data.summary) _marketNarrativeState.arena = data.summary;
    _marketNarrativeState.feedbackOk = true;
    _marketNarrativeState.feedback = loc(
      `真实行情核对完成：本次新结算 ${Number(data.newly_settled_count || 0)} 笔（${dom.toUpperCase()} 待结 ${Number((((data.summary || {}).by_domain || {})[dom] || {}).open_count || 0)} 笔）`,
      `Settled ${Number(data.newly_settled_count || 0)} due record(s).`
    );
  } catch (err) {
    _marketNarrativeState.feedbackOk = false;
    _marketNarrativeState.feedback = loc('真实行情结算失败：', 'Settlement failed: ') + String(err);
  } finally {
    _marketNarrativeState.busy = false;
    renderMarketNarrativeDesk();
  }
}

function renderIndustrialQuantCard(data) {
  const pill = document.getElementById('industrialRegimePill');
  const headline = document.getElementById('industrialHeadlineText');
  const body = document.getElementById('industrialQuantBody');
  if (!body || !data) return;
  if (data.l4_narrative_detective) {
    _marketNarrativeState.arena = data.l4_narrative_detective;
  }

  const reg = data.l4_regime_gate || {};
  const caps = reg.strategy_caps || {};
  const cta = data.l2_turtle_cta || {};
  const pairs = data.l2_pairs_stat_arb || {};
  const ens = data.l2_ensemble || {};
  const lat = data.l2_latency_gate || {};
  const kb = data.l3_knowledge_research || {};

  const regimeTag = String(reg.regime || 'RANGE');
  if (pill) {
    pill.textContent = `L4 · ${regimeTag}`;
    pill.className = 'pill ' + (regimeTag === 'CRISIS' ? 'pill-loss' : (regimeTag === 'TREND_DOWN' ? 'pill-warn' : 'pill-gain'));
  }
  if (headline) {
    headline.textContent = localizeBackendText(reg.reason_zh || '');
  }

  const bestMethod = ens.recommended_by_oos || 'inverse_volatility';
  const bestAlloc = (ens.allocations || {})[bestMethod] || {};
  const bestWeights = bestAlloc.weights || {};
  const bestOos = bestAlloc.oos_metrics || {};
  const weightStr = Object.entries(bestWeights).map(([k, v]) => `${k} ${(Number(v) * 100).toFixed(0)}%`).join(' · ') || '--';

  const latRows = (lat.profile || []).map((p) => (
    `<div class="ind-lat-row"><span>${Number(p.latency_ms)}ms</span><span>SR ${Number(p.sharpe || 0).toFixed(2)}</span><span>${loc('保留', 'Retain')} ${Number(p.sharpe_retention_pct || 0).toFixed(0)}%</span><span>${loc('滑点', 'Slip')} ${Number(p.avg_latency_slippage_bps || 0).toFixed(1)}bps</span></div>`
  )).join('');

  const kbRows = (kb.audits || []).map((a) => {
    const noteTitle = localizeBackendText(a.title || a.filename || '');
    return `<div class="ind-lat-row"><span style="max-width:52%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${escapeHtml(noteTitle)}">${escapeHtml(noteTitle)}</span><span class="pill ${a.approved ? 'pill-gain' : 'pill-mute'}">${escapeHtml(a.overfit_verdict || '--')}</span><span>SR ${Number(a.oos_sharpe || 0).toFixed(2)}</span></div>`;
  }).join('');

  const cacheMeta = data.cross_asset_cache || {};
  const ctaSyms = (cacheMeta.cta_aligned_symbols || []).join(', ') || 'SPY, QQQ';
  const ctaRange = Array.isArray(cacheMeta.cta_date_range) ? `${cacheMeta.cta_date_range[0]} ~ ${cacheMeta.cta_date_range[1]}` : `${Number(cacheMeta.cta_aligned_bars || 0)} bars`;
  const pairCandRows = (pairs.candidates || []).map((c) => (
    `<div class="ind-lat-row"><span><b>${escapeHtml(c.pair || '--')}</b> (${Number(c.n_bars || 0)}d)</span><span>SR ${Number(c.sharpe || 0).toFixed(2)}</span><span>Beta ${Number(c.beta_to_primary || 0).toFixed(2)}</span><span>${loc('熔断', 'Stops')} ${Number(c.stop_triggers || 0)}</span></div>`
  )).join('');

  const html = `
  <div class="ind-grid">
    <div class="ind-box">
      <div class="survival-col-head">
        <span>${loc('L4 · 低频体制守门人（防接飞刀）', 'L4 · Low-Freq Regime Gate (Anti-Falling-Knife)')}</span>
        <button type="button" class="btn btn-ghost" style="height:24px;padding:0 8px;font-size:11px" onclick="loadIndustrialOverview(true)">${loc('即时重算并落盘', 'Re-Audit & Log')}</button>
      </div>
      <div class="survival-kv"><span>${loc('当前宏观体制 / 信心', 'Regime / Confidence')}</span><b>${escapeHtml(regimeTag)} (${(Number(reg.confidence || 0) * 100).toFixed(0)}%)</b></div>
      <div class="survival-kv"><span>${loc('海龟 CTA 权限上限', 'Turtle CTA Cap')}</span><b>${(Number(caps.turtle_cta || 0) * 100).toFixed(0)}%</b></div>
      <div class="survival-kv"><span>${loc('均值回归/配对上限', 'Pairs / Mean-Rev Cap')}</span><b class="${Number(caps.pairs_stat_arb || 0) <= 0.15 ? 'loss' : 'gain'}">${(Number(caps.pairs_stat_arb || 0) * 100).toFixed(0)}%</b></div>
      <div class="survival-kv"><span>${loc('最低现金缓冲要求', 'Min Cash Buffer')}</span><b>${(Number(caps.cash_buffer_min || 0) * 100).toFixed(0)}%</b></div>
      <div style="font-size:11.2px;color:var(--muted);margin-top:6px;line-height:1.45">${escapeHtml(localizeBackendText(reg.constitution_note || ''))}</div>
    </div>

    <div class="ind-box">
      <div class="survival-col-head">
        <span>${loc('L2 · 跨大类海龟 CTA 与协整配对 Ensemble', 'L2 · Cross-Asset Turtle CTA & Pairs Ensemble')}</span>
        <div style="display:flex;align-items:center;gap:6px">
          <button type="button" class="btn btn-ghost" style="height:24px;padding:0 8px;font-size:11px" onclick="syncIndustrialCrossAssetData()">${loc('同步跨资产真数据', 'Sync Real Data')}</button>
          <span class="pill pill-gain">${loc('独立策略数', 'Eff-N')} ${Number(ens.effective_independent_strategies || 0).toFixed(2)}</span>
        </div>
      </div>
      <div style="font-size:11px;color:var(--muted);margin-bottom:4px">${loc('CTA 实跑品种：', 'CTA Universe: ')}${escapeHtml(ctaSyms)} · ${escapeHtml(ctaRange)} <span id="indSyncStatus" style="margin-left:6px;color:var(--ink-2)"></span></div>
      <div class="survival-kv"><span>${loc('跨大类海龟 CTA（ATR+2N）', 'Cross-Asset Turtle CTA')}</span><b>SR ${Number((cta.metrics || {}).sharpe || 0).toFixed(2)} · MDD ${Number((cta.metrics || {}).max_drawdown_pct || 0).toFixed(1)}%</b></div>
      <div class="survival-kv"><span>${loc('主选协整配对', 'Top Pairs Arb')} (${escapeHtml(pairs.pair || '--')})</span><b>SR ${Number((pairs.metrics || {}).sharpe || 0).toFixed(2)} · Beta ${Number(pairs.beta_to_primary || 0).toFixed(2)}</b></div>
      <div class="survival-kv"><span>${loc('OOS 最优配权方式', 'OOS Best Allocator')}</span><b>${escapeHtml(bestMethod)} (OOS SR ${Number(bestOos.sharpe || 0).toFixed(2)})</b></div>
      <div style="font-size:11.2px;color:var(--muted);margin-top:4px;line-height:1.4">${loc('建议权重：', 'Target Weights: ')}${escapeHtml(weightStr)}</div>
      ${pairCandRows ? `<div class="ind-scroll" style="max-height:92px">${pairCandRows}</div>` : ''}
    </div>

    <div class="ind-box">
      <div class="survival-col-head">
        <span>${loc('L2 · 延迟敏感度压测闸门（Infra > Data > Model）', 'L2 · Latency Sensitivity Gate (Infra > Data > Model)')}</span>
        <span class="pill ${lat.passed ? 'pill-gain' : 'pill-loss'}">${escapeHtml(lat.verdict || '--')}</span>
      </div>
      <div class="ind-scroll">${latRows}</div>
      <div style="font-size:11.2px;color:var(--muted);margin-top:6px;line-height:1.45">${escapeHtml(localizeBackendText(lat.reason_zh || ''))}</div>
    </div>

    <div class="ind-box">
      <div class="survival-col-head">
        <span>${loc('L3 · 本地知识库离线研究工坊（四重绞肉机）', 'L3 · Local Knowledge Vault Research Pipeline')}</span>
        <span class="pill pill-mute">${Number(kb.total_notes || 0)} ${loc('份笔记', 'notes')}</span>
      </div>
      <div class="ind-scroll">${kbRows}</div>
      <form class="ind-note-form" onsubmit="submitIndustrialKnowledgeNote(event)">
        <div style="display:flex;gap:6px">
          <input id="indNoteTitle" type="text" placeholder="${loc('研报/想法标题（如：波动率突破过滤）', 'Note title')}" />
          <div class="pq-select" id="pqIndNoteDomain" style="width:124px"></div>
        </div>
        <textarea id="indNoteContent" placeholder="${loc('直接粘贴一篇研报段落、推文观点或策略想法，自动过 AST + 零未来 + DSR + 500ms 延迟四重证伪…', 'Paste a research note or thesis to run 4-stage anti-overfit audit...')}"></textarea>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
          <button type="submit" class="btn btn-primary" style="height:26px;padding:0 10px;font-size:11.2px">${loc('存入知识库并过四重绞肉机', 'Save & Run 4-Stage Audit')}</button>
          <span id="indNoteFeedback" style="font-size:11px;color:var(--muted)"></span>
        </div>
      </form>
    </div>

    <div class="ind-box" style="grid-column:1 / -1">
      <div class="survival-col-head">
        <span>${loc('L4+ · 牛顿人性狂热与宏观叙事侦探 Agent（美股 / 加密 · 5 日真实行情赛马验真）', 'L4+ · Behavioral Mania & Macro Narrative Detective (TradFi / Crypto · 5d Real-Price Arena)')}</span>
        <span class="pill pill-mute">${loc('严守 L1 宪法 · 仅降风险预警', 'L1 Safe · De-Risk Only')}</span>
      </div>
      <div id="indNarrativeDeskBody"></div>
    </div>
  </div>`;
  pqSetHtml(body, html);
  pqSelectInit('pqIndNoteDomain', [
    { value: 'tradfi', label: 'TradFi' },
    { value: 'crypto', label: 'Crypto' },
    { value: 'prediction', label: 'Prediction' },
  ], pqSelectGetValue('pqIndNoteDomain', 'tradfi') || 'tradfi');
  renderMarketNarrativeDesk();
}

/* ===== 本地 AI Agent 人机共驾 & Everything-is-a-Plugin Harness 中心 ===== */
let _agentHubCache = null;
let _selectedAgentClientId = 'claude-code';

async function loadAgentHubOverview(force = false) {
  if (_agentHubCache && !force) {
    renderAgentHubOverview(_agentHubCache);
  }
  try {
    const res = await fetch('/api/agent-hub/overview', { cache: 'no-store' });
    const data = await readJsonSafe(res);
    if (res.status === 404) {
      throw new Error(loc('后端 8770 看板进程仍是旧版本，请重启 prismquant dashboard --port 8770 后刷新。', 'Dashboard backend on :8770 is still an older process. Restart `prismquant dashboard --port 8770` and refresh.'));
    }
    if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
    _agentHubCache = data;
    setFeedback('ahExportFeedback', true, '');
    renderAgentHubOverview(data);
  } catch (err) {
    setFeedback('ahExportFeedback', false, loc('加载 Agent 与插件中心失败：', 'Failed to load Agent Hub: ') + (err.message || err));
  }
}

function renderAgentHubOverview(data) {
  if (!data) return;
  const clients = Array.isArray(data.clients) ? data.clients : [];
  if (clients.length && !clients.some(c => c.id === _selectedAgentClientId)) {
    _selectedAgentClientId = clients[0].id;
  }

  const tools = Array.isArray(data.tools) ? data.tools : [];
  const plugins = Array.isArray(data.plugins) ? data.plugins : [];
  const psum = data.plugin_summary || {};
  const hw = data.hardware || {};
  const extToolCount = tools.filter(t => String(t.source || '').startsWith('plugin:')).length;
  const detectedClients = clients.filter(c => c.detected_on_path).length;

  const kpiAgents = document.getElementById('ahKpiAgents');
  const kpiAgentsSub = document.getElementById('ahKpiAgentsSub');
  if (kpiAgents) kpiAgents.textContent = String(clients.length || 7);
  if (kpiAgentsSub) kpiAgentsSub.textContent = loc(`本机已检出 ${detectedClients} 端 · STDIO MCP`, `${detectedClients} detected on PATH · MCP`);

  const kpiTools = document.getElementById('ahKpiTools');
  const kpiToolsSub = document.getElementById('ahKpiToolsSub');
  if (kpiTools) kpiTools.textContent = String(tools.length);
  if (kpiToolsSub) kpiToolsSub.textContent = loc(`内置 ${tools.length - extToolCount} · 插件扩展 ${extToolCount}`, `${tools.length - extToolCount} core · ${extToolCount} plugin`);

  const kpiPlugins = document.getElementById('ahKpiPlugins');
  const kpiPluginsSub = document.getElementById('ahKpiPluginsSub');
  if (kpiPlugins) kpiPlugins.textContent = `${psum.enabled || 0}/${psum.total || plugins.length}`;
  if (kpiPluginsSub) kpiPluginsSub.textContent = loc(`含 ${psum.external || 0} 个外部热插拔扩展`, `${psum.external || 0} external plugins/`);

  const kpiHw = document.getElementById('ahKpiHw');
  const kpiHwSub = document.getElementById('ahKpiHwSub');
  const cpuTot = hw.cpu_logical_cores || hw.logical_cpu_cores || '-';
  const hasGpu = Boolean(hw.gpu_name && hw.gpu_backend && hw.gpu_backend !== 'none');
  const vramFree = Math.round(Number(hw.vram_free_mb ?? hw.gpu_free_vram_mb ?? 0));
  const vramTot = Math.round(Number(hw.vram_total_mb ?? hw.gpu_total_vram_mb ?? 0));
  if (kpiHw) kpiHw.textContent = `${hw.allowed_cpu_threads || '-'}/${cpuTot}T`;
  if (kpiHwSub) {
    kpiHwSub.textContent = hasGpu
      ? `${String(hw.gpu_name).replace(/^NVIDIA GeForce\s+/i, '')} · ${vramFree}MB free`
      : loc('CPU 多核节流加速', 'Throttled CPU');
  }

  const tabsEl = document.getElementById('ahClientTabs');
  if (tabsEl) {
    pqSetHtml(tabsEl, clients.map(c => {
      const active = c.id === _selectedAgentClientId ? 'active' : '';
      const dot = c.detected_on_path ? `<span class="ah-dot-live" aria-hidden="true"></span>` : '';
      return `<button type="button" class="ah-client-chip ${active}" onclick="selectAgentClient('${escapeHtml(c.id)}')">${dot}${escapeHtml(c.label)}</button>`;
    }).join(''));
  }
  renderAgentClientPreview();

  // MCP 工具试跑台
  const toolPill = document.getElementById('ahToolCountPill');
  if (toolPill) {
    const extTools = tools.filter(t => String(t.source || '').startsWith('plugin:')).length;
    toolPill.textContent = extTools > 0
      ? loc(`${tools.length} 个工具（含 ${extTools} 个插件扩展）`, `${tools.length} tools (${extTools} from plugins)`)
      : loc(`${tools.length} 个 MCP 工具`, `${tools.length} MCP tools`);
  }
  const toolSelEl = document.getElementById('pqAhToolSelect');
  if (toolSelEl) {
    const prev = pqSelectGetValue('pqAhToolSelect', '');
    const roTools = tools.filter(t => Number(t.tier || 0) === 0);
    const otherTools = tools.filter(t => Number(t.tier || 0) > 0);
    const ordered = [...roTools, ...otherTools];
    const opts = ordered.map(t => {
      const tag = String(t.source || '').startsWith('plugin:') ? '[Plugin] ' : '';
      return { value: t.name, label: `${tag}${t.name} (Tier-${t.tier})` };
    });
    const initTool = (prev && ordered.some(t => t.name === prev)) ? prev : (ordered[0] ? ordered[0].name : '');
    pqSelectInit('pqAhToolSelect', opts, initTool, () => onAgentToolSelectChange());
    onAgentToolSelectChange();
  }

  // Human-in-the-Loop 提案队列
  const props = Array.isArray(data.proposals) ? data.proposals : [];
  const pendPill = document.getElementById('ahPendingPropPill');
  if (pendPill) {
    const pend = Number(data.pending_proposals || 0);
    pendPill.textContent = loc(`${pend} 条待审批`, `${pend} pending`);
    pendPill.className = pend > 0 ? 'pill pill-warn' : 'pill pill-mute';
  }
  const propBox = document.getElementById('ahProposalsBox');
  if (propBox) {
    if (!props.length) {
      pqSetHtml(propBox, `<div class="empty">${escapeHtml(loc('暂无 Agent 提交的待审批交易提案。', 'No pending trade proposals submitted by AI Agents yet.'))}</div>`);
    } else {
      pqSetHtml(propBox, props.map(p => {
        const st = String(p.status || '').toUpperCase();
        const isPend = st === 'PENDING_HUMAN_APPROVAL';
        const badgeCls = st === 'APPROVED' ? 'pill-good' : (st === 'REJECTED' ? 'pill-bad' : 'pill-warn');
        const btns = isPend
          ? `<div style="display:flex;gap:6px;margin-top:6px;">
              <button type="button" class="btn btn-primary" style="height:24px;padding:0 9px;font-size:11px;" onclick="decideAgentProposal('${escapeHtml(p.proposal_id)}', true)">${escapeHtml(loc('批准提案', 'Approve'))}</button>
              <button type="button" class="btn btn-ghost" style="height:24px;padding:0 9px;font-size:11px;" onclick="decideAgentProposal('${escapeHtml(p.proposal_id)}', false)">${escapeHtml(loc('驳回', 'Reject'))}</button>
            </div>`
          : '';
        return `<div style="padding:8px 10px;border:1px solid var(--border);border-radius:8px;margin-bottom:6px;background:var(--card-bg);">
          <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;">
            <b>${escapeHtml(p.symbol || '')} · ${escapeHtml(p.side || '')} · $${Number(p.notional_usd || 0).toFixed(2)}</b>
            <span class="pill ${badgeCls}">${escapeHtml(st)}</span>
          </div>
          <div style="font-size:11.2px;color:var(--muted);margin-top:3px;">${escapeHtml(p.actor || '')} · ${escapeHtml(p.venue || '')} · ${escapeHtml(p.rationale || '')}</div>
          ${btns}
        </div>`;
      }).join(''));
    }
  }

  // Harness 插件列表
  const pPill = document.getElementById('ahPluginSummaryPill');
  if (pPill) {
    pPill.textContent = loc(
      `已启用 ${psum.enabled || 0}/${psum.total || plugins.length} · 外部扩展 ${psum.external || 0}`,
      `${psum.enabled || 0}/${psum.total || plugins.length} enabled · ${psum.external || 0} external`
    );
  }
  const pathHint = document.getElementById('ahPluginsPathHint');
  if (pathHint) {
    pathHint.textContent = loc(
      `开放开发者插件目录：${data.workspace_plugins_dir || 'plugins/'}（放入 plugin.json + plugin.py 后点击上方热重载即可接入，无需修改核心代码 · 文档 docs/PLUGIN_SDK.md）`,
      `Open developer plugins dir: ${data.workspace_plugins_dir || 'plugins/'} (drop plugin.json + plugin.py and click Hot-Rescan — zero core edits · docs/PLUGIN_SDK.md)`
    );
  }
  const listBox = document.getElementById('ahPluginListBox');
  if (listBox) {
    pqSetHtml(listBox, plugins.map(p => {
      const pid = String(p.plugin_id || '');
      const isExt = !p.builtin;
      const srcLabel = p.source === 'workspace_plugins'
        ? loc('plugins/ 外部扩展', 'plugins/ External')
        : (p.source === 'user_plugins'
          ? loc('.prismquant/ 用户插件', 'User Local')
          : (p.source === 'entry_point' ? 'pip entry_point' : loc('核心内置', 'Core Built-in')));
      const srcCls = isExt ? 'pill-info' : 'pill-mute';
      const enCls = p.enabled ? 'pill-good' : 'pill-mute';
      const enText = p.enabled ? loc('已启用', 'Enabled') : loc('已停用', 'Disabled');
      const toggleLabel = p.enabled ? loc('停用', 'Disable') : loc('启用', 'Enable');
      const errLine = p.last_error
        ? `<div style="font-size:11px;color:var(--loss);margin-top:3px;">${escapeHtml(p.last_error)}</div>`
        : '';
      return `<div class="ah-plugin-card ${isExt ? 'is-external' : ''}">
        <div style="min-width:0;flex:1;">
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
            <b style="font-size:12.6px;color:var(--ink);">${escapeHtml(p.name || pid)}</b>
            <span class="pill ${srcCls}">${escapeHtml(srcLabel)}</span>
            <span class="pill pill-mute">${escapeHtml(p.kind || '')}</span>
            <span class="pill ${enCls}">${escapeHtml(enText)}</span>
          </div>
          <div style="font-size:11.5px;color:var(--muted);margin-top:3px;line-height:1.4;">${escapeHtml(p.description || '')}</div>
          <div style="font-size:10.8px;color:var(--muted);margin-top:3px;font-family:var(--font-code);">${escapeHtml(pid)} · v${escapeHtml(p.version || '0.1.0')}${p.author ? ' · ' + escapeHtml(p.author) : ''}</div>
          ${errLine}
        </div>
        <button type="button" class="btn ${p.enabled ? 'btn-ghost' : 'btn-primary'}" style="height:28px;padding:0 11px;font-size:11.5px;flex-shrink:0;" onclick="toggleHarnessPlugin('${escapeHtml(pid)}', ${p.enabled ? 'false' : 'true'})">${escapeHtml(toggleLabel)}</button>
      </div>`;
    }).join(''));
  }

  const kindSel = document.getElementById('pqAhScaffKind');
  if (kindSel && Array.isArray(data.plugin_kinds)) {
    const prevK = pqSelectGetValue('pqAhScaffKind', '');
    const kOpts = data.plugin_kinds.map(k => ({
      value: k.id,
      label: `${loc(k.zh, k.en)} (${k.id})`,
    }));
    const initK = (prevK && data.plugin_kinds.some(k => k.id === prevK)) ? prevK : (kOpts[0] ? kOpts[0].value : 'strategy_operator');
    pqSelectInit('pqAhScaffKind', kOpts, initK);
  }

  // 硬件预算摘要 + Agent 审计流
  const hwEl = document.getElementById('ahHardwareSummary');
  if (hwEl) {
    const gpuTxt = hasGpu
      ? `${hw.gpu_name} (${vramFree} / ${vramTot} MB VRAM free)`
      : loc('未检测到独立 CUDA GPU（CPU 多核节流加速）', 'No CUDA GPU detected (Throttled multi-core CPU)');
    const route = hw.sample_route || {};
    hwEl.textContent = loc(
      `CPU ${hw.allowed_cpu_threads || '-'}/${cpuTot} 线程上限 · ${gpuTxt} · 默认调度后端：${route.backend || 'numpy'}`,
      `CPU Cap ${hw.allowed_cpu_threads || '-'}/${cpuTot} threads · ${gpuTxt} · Route: ${route.backend || 'numpy'}`
    );
  }
  const auditBox = document.getElementById('ahAuditBox');
  if (auditBox) {
    const logs = Array.isArray(data.recent_audit) ? data.recent_audit : [];
    if (!logs.length) {
      pqSetHtml(auditBox, `<div class="empty">${escapeHtml(loc('暂无 Agent MCP 调用记录。', 'No Agent MCP tool calls recorded yet.'))}</div>`);
    } else {
      pqSetHtml(auditBox, logs.slice(0, 8).map(row => {
        const d = row.details || {};
        return `<div class="ah-audit-row">
          <span><b>${escapeHtml(d.tool || row.event || '')}</b> · ${escapeHtml(d.actor || '')}</span>
          <span>${escapeHtml(d.outcome || d.decision || row.severity || '')} · ${escapeHtml(String(row.timestamp_utc || '').slice(0, 19).replace('T', ' '))}</span>
        </div>`;
      }).join(''));
    }
  }
}

function selectAgentClient(cid) {
  _selectedAgentClientId = cid;
  if (_agentHubCache) renderAgentHubOverview(_agentHubCache);
}

function renderAgentClientPreview() {
  if (!_agentHubCache) return;
  const clients = _agentHubCache.clients || [];
  const cur = clients.find(c => c.id === _selectedAgentClientId) || clients[0];
  if (!cur) return;
  const allowPw = !!document.getElementById('ahAllowPaperWrite')?.checked;
  const metaEl = document.getElementById('ahClientMeta');
  if (metaEl) {
    const det = cur.detected_on_path ? loc('本机已探测到 CLI', 'Detected on PATH') : loc('手动复制或一键导出接入', 'Copy or export config');
    metaEl.textContent = `${cur.label} (${cur.badge}) · ${cur.filename} · ${det}`;
  }
  const pre = document.getElementById('ahClientConfigPre');
  if (pre) pre.textContent = allowPw ? cur.config_paper_write : cur.config_readonly;
}

async function copyAgentClientConfig() {
  const txt = document.getElementById('ahClientConfigPre')?.textContent || '';
  if (!txt) return;
  try {
    await navigator.clipboard.writeText(txt);
    setFeedback('ahExportFeedback', true, loc('已复制 MCP 配置到剪贴板。', 'Copied MCP config to clipboard.'));
  } catch (err) {
    setFeedback('ahExportFeedback', false, loc('复制失败：', 'Copy failed: ') + err);
  }
}

async function exportSelectedAgentConfig() {
  await exportAgentSkillPack(_selectedAgentClientId || 'all');
}

async function exportAgentSkillPack(clientId) {
  const allowPw = !!document.getElementById('ahAllowPaperWrite')?.checked;
  try {
    const res = await postJsonApi('/api/agent-hub/export-skill', { client: clientId, allow_paper_write: allowPw });
    setFeedback('ahExportFeedback', true, loc(
      `已导出 ${(res.files || []).length} 个配置文件与 SKILL.md 至：${res.output_dir || '.prismquant/agents'}`,
      `Exported ${(res.files || []).length} config files & SKILL.md to: ${res.output_dir || '.prismquant/agents'}`
    ));
  } catch (err) {
    setFeedback('ahExportFeedback', false, loc('导出失败：', 'Export failed: ') + err.message);
  }
}

function onAgentToolSelectChange() {
  if (!_agentHubCache) return;
  const name = pqSelectGetValue('pqAhToolSelect', '');
  const tool = (_agentHubCache.tools || []).find(t => t.name === name);
  const descEl = document.getElementById('ahToolDesc');
  if (descEl) {
    descEl.textContent = tool ? `[${tool.source || 'builtin'} · Tier-${tool.tier}] ${tool.description || ''}` : '';
  }
}

async function invokeAgentWorkbenchTool() {
  const tool = pqSelectGetValue('pqAhToolSelect', '');
  const rawArgs = document.getElementById('ahToolArgs')?.value || '{}';
  const outEl = document.getElementById('ahToolOutput');
  let parsedArgs = {};
  try {
    parsedArgs = rawArgs.trim() ? JSON.parse(rawArgs) : {};
  } catch (err) {
    if (outEl) { outEl.style.display = 'block'; outEl.textContent = 'Invalid JSON arguments: ' + err.message; }
    return;
  }
  if (outEl) { outEl.style.display = 'block'; outEl.textContent = loc('正在运行 MCP 工具…', 'Running MCP tool…'); }
  try {
    const res = await postJsonApi('/api/agent-hub/invoke-tool', { tool, arguments: parsedArgs });
    if (outEl) outEl.textContent = JSON.stringify(res.result, null, 2);
    loadAgentHubOverview(true);
  } catch (err) {
    if (outEl) outEl.textContent = 'Error: ' + err.message;
  }
}

async function decideAgentProposal(proposalId, approve) {
  try {
    await postJsonApi('/api/agent-hub/proposals/decide', {
      proposal_id: proposalId,
      approve: !!approve,
      note: approve ? 'Approved in Web Dashboard' : 'Rejected in Web Dashboard',
    });
    loadAgentHubOverview(true);
  } catch (err) {
    setFeedback('ahExportFeedback', false, loc('审批提案失败：', 'Proposal decision failed: ') + err.message);
  }
}

async function toggleHarnessPlugin(pluginId, enabled) {
  try {
    await postJsonApi('/api/harness/plugins/toggle', { plugin_id: pluginId, enabled: !!enabled });
    loadAgentHubOverview(true);
  } catch (err) {
    setFeedback('ahScaffFeedback', false, loc('切换插件状态失败：', 'Toggle plugin failed: ') + err.message);
  }
}

async function rescanHarnessPlugins() {
  try {
    const res = await postJsonApi('/api/harness/plugins/rescan', {});
    _agentHubCache = res;
    renderAgentHubOverview(res);
    setFeedback('ahScaffFeedback', true, loc('已完成热重载扫描，所有 plugins/ 插件已同步生效。', 'Hot-rescan complete; plugins/ synced.'));
  } catch (err) {
    setFeedback('ahScaffFeedback', false, loc('热重载失败：', 'Hot-rescan failed: ') + err.message);
  }
}

async function createHarnessPluginScaffold() {
  const name = (document.getElementById('ahScaffName')?.value || '').trim();
  const kind = pqSelectGetValue('pqAhScaffKind', 'strategy_operator') || 'strategy_operator';
  const description = (document.getElementById('ahScaffDesc')?.value || '').trim();
  if (!name) {
    setFeedback('ahScaffFeedback', false, loc('请先填写新插件名称（如 my_alpha_factor）。', 'Please enter a plugin name first.'));
    return;
  }
  try {
    const res = await postJsonApi('/api/harness/plugins/scaffold', { name, kind, description });
    if (res.overview) {
      _agentHubCache = res.overview;
      renderAgentHubOverview(res.overview);
    }
    const nameEl = document.getElementById('ahScaffName');
    const descEl = document.getElementById('ahScaffDesc');
    if (nameEl) nameEl.value = '';
    if (descEl) descEl.value = '';
    setFeedback('ahScaffFeedback', true, loc(
      `已生成新开发者插件包并热加载：${res.created_dir}`,
      `Scaffolded & hot-loaded plugin package: ${res.created_dir}`
    ));
  } catch (err) {
    setFeedback('ahScaffFeedback', false, loc('生成插件失败：', 'Scaffold failed: ') + err.message);
  }
}

async function runHardwareComputeBenchmark() {
  const el = document.getElementById('ahBenchOutput');
  if (el) el.textContent = loc('正在运行受限硬件算力基准测试…', 'Running throttled CPU/GPU benchmark…');
  try {
    const res = await postJsonApi('/api/compute/benchmark', {});
    const b = res.benchmark || {};
    if (el) {
      el.textContent = loc(
        `压测完成：总耗时 ${b.total_ms || '-'} ms · 后端 ${b.backend || '-'} · 线程 ${b.allowed_threads || '-'}`,
        `Benchmark done: ${b.total_ms || '-'} ms · backend=${b.backend || '-'} · threads=${b.allowed_threads || '-'}`
      );
    }
  } catch (err) {
    if (el) el.textContent = 'Error: ' + err.message;
  }
}

/* ===== 零教条 56 项全参数开发者控制中心 ===== */
let _devParamActiveGroup = 'strategy';
const _DEV_PARAM_GROUPS = [
  { id: 'strategy', zh: '策略与流形', en: 'Strategy & Manifold', field: 'strategy_overrides' },
  { id: 'risk', zh: '风控与槽位', en: 'Risk & Slots', field: 'risk_overrides' },
  { id: 'alpha_x', zh: 'Alpha-X 合约', en: 'Alpha-X Perps', field: 'alpha_x_overrides' },
  { id: 'hardware', zh: 'CPU/GPU 硬件', en: 'CPU/GPU Compute', field: 'hardware_overrides' },
  { id: 'network', zh: 'WS 心跳网络', en: 'WS & Network', field: 'network_overrides' },
  { id: 'llm', zh: 'AI / LLM', en: 'AI / LLM', field: null },
  { id: 'all', zh: '全部', en: 'All', field: null },
];

function renderDevParamWorkbench(snap) {
  const s = snap || _settingsSnap;
  if (!s || !s.param_specs) return;
  const specs = s.param_specs || {};
  const cfg = s.config || {};
  const warns = Array.isArray(s.param_soft_warnings) ? s.param_soft_warnings : [];

  const warnEl = document.getElementById('devParamWarnBanner');
  if (warnEl) {
    if (warns.length) {
      warnEl.style.display = 'block';
      pqSetHtml(warnEl, `<b>${escapeHtml(loc(`软警告提醒（${warns.length} 项超出机构推荐安全区间，已放行你的自主设定）：`, `Soft Advisory (${warns.length} values outside recommended bands — still allowed):`))}</b><br>`
        + warns.map(w => `• ${escapeHtml(typeof w === 'string' ? w : (w.message || JSON.stringify(w)))}`).join('<br>'));
    } else {
      warnEl.style.display = 'none';
      warnEl.textContent = '';
    }
  }

  // 统计各组数量与已自定义覆盖总数
  let overriddenTotal = 0;
  for (const [k, sp] of Object.entries(specs)) {
    if (_isDevParamOverridden(k, sp, cfg)) overriddenTotal += 1;
  }
  const pill = document.getElementById('devParamCountPill');
  if (pill) {
    const total = Object.keys(specs).length;
    pill.textContent = loc(
      `共 ${total} 项 · 已自定义 ${overriddenTotal} 项`,
      `${total} params · ${overriddenTotal} customized`
    );
  }

  const tabsEl = document.getElementById('devParamTabs');
  if (tabsEl) {
    pqSetHtml(tabsEl, _DEV_PARAM_GROUPS.map(g => {
      const cnt = g.id === 'all'
        ? Object.keys(specs).length
        : Object.values(specs).filter(sp => sp.group === g.id).length;
      const act = g.id === _devParamActiveGroup ? 'active' : '';
      return `<button type="button" class="ah-client-chip ${act}" onclick="selectDevParamGroup('${g.id}')">${escapeHtml(loc(g.zh, g.en))} (${cnt})</button>`;
    }).join(''));
  }

  renderDevParamRows();
}

function _devParamCurrentValue(key, spec, snap) {
  const groups = (snap && snap.resolved_param_groups) || {};
  const cfg = (snap && snap.config) || {};
  const grp = spec.group;
  if (groups[grp] && Object.prototype.hasOwnProperty.call(groups[grp], key)) {
    return groups[grp][key];
  }
  if (grp === 'llm' && Object.prototype.hasOwnProperty.call(cfg, key)) {
    return cfg[key];
  }
  const grpMeta = _DEV_PARAM_GROUPS.find(g => g.id === grp);
  if (grpMeta && grpMeta.field && cfg[grpMeta.field] && Object.prototype.hasOwnProperty.call(cfg[grpMeta.field], key)) {
    return cfg[grpMeta.field][key];
  }
  return spec.default;
}

function _isDevParamOverridden(key, spec, cfg) {
  const grp = spec.group;
  if (grp === 'llm') {
    if (!Object.prototype.hasOwnProperty.call(cfg, key)) return false;
    return String(cfg[key]) !== String(spec.default);
  }
  const grpMeta = _DEV_PARAM_GROUPS.find(g => g.id === grp);
  if (grpMeta && grpMeta.field && cfg[grpMeta.field] && Object.prototype.hasOwnProperty.call(cfg[grpMeta.field], key)) {
    return true;
  }
  return false;
}

function selectDevParamGroup(grpId) {
  _devParamActiveGroup = grpId;
  renderDevParamWorkbench(_settingsSnap);
}

function renderDevParamRows() {
  const snap = _settingsSnap;
  const grid = document.getElementById('devParamGrid');
  if (!snap || !snap.param_specs || !grid) return;
  const specs = snap.param_specs || {};
  const cfg = snap.config || {};
  const q = String(document.getElementById('devParamSearch')?.value || '').trim().toLowerCase();

  const entries = Object.entries(specs).filter(([k, sp]) => {
    if (_devParamActiveGroup !== 'all' && sp.group !== _devParamActiveGroup) return false;
    if (!q) return true;
    const hay = `${k} ${sp.label || ''} ${sp.desc || ''} ${sp.group || ''}`.toLowerCase();
    return hay.includes(q);
  });

  if (!entries.length) {
    pqSetHtml(grid, `<div class="empty">${escapeHtml(loc('没有匹配的参数项。', 'No matching parameters.'))}</div>`);
    return;
  }

  pqSetHtml(grid, entries.map(([k, sp]) => {
    const val = _devParamCurrentValue(k, sp, snap);
    const isOv = _isDevParamOverridden(k, sp, cfg);
    const ovBadge = isOv
      ? `<span class="pill pill-info">${escapeHtml(loc('已自定义', 'Custom'))}</span>`
      : '';
    const softTxt = (sp.soft_min !== undefined || sp.soft_max !== undefined)
      ? ` · ${loc('推荐', 'Rec')}: ${sp.soft_min ?? '-'}~${sp.soft_max ?? '-'}`
      : '';
    const rangeTxt = sp.type === 'choice'
      ? `${loc('默认', 'Def')}: ${sp.default} · ${loc('可选', 'Choices')}: ${(sp.choices || []).join(' / ')}`
      : `${loc('默认', 'Def')}: ${sp.default} · ${loc('范围', 'Range')}: ${sp.min ?? '-'}~${sp.max ?? '-'}${softTxt}`;

    let ctrlHtml = '';
    if (sp.type === 'choice' && Array.isArray(sp.choices)) {
      ctrlHtml = `<div class="pq-select devp-field" id="pqDevp_${escapeHtml(k)}" data-pkey="${escapeHtml(k)}" data-pgroup="${escapeHtml(sp.group)}" data-ptype="choice" style="width:100%;"></div>`;
    } else {
      const step = sp.type === 'int' ? '1' : 'any';
      const minAttr = sp.min !== undefined ? `min="${sp.min}"` : '';
      const maxAttr = sp.max !== undefined ? `max="${sp.max}"` : '';
      ctrlHtml = `<input type="number" class="ah-input devp-field" style="text-align:right;font-family:var(--font-code);" data-pkey="${escapeHtml(k)}" data-pgroup="${escapeHtml(sp.group)}" data-ptype="${escapeHtml(sp.type || 'float')}" ${minAttr} ${maxAttr} step="${step}" value="${escapeHtml(val ?? sp.default ?? '')}" />`;
    }

    return `<div class="devp-row ${isOv ? 'is-overridden' : ''}">
      <div class="devp-meta">
        <div class="devp-title-line">
          <b style="font-size:12.5px;color:var(--ink);">${escapeHtml(sp.label || k)}</b>
          <span class="devp-key">${escapeHtml(k)}</span>
          ${ovBadge}
        </div>
        <div class="devp-desc">${escapeHtml(sp.desc || '')}</div>
        <div class="devp-bounds">${escapeHtml(rangeTxt)}</div>
      </div>
      <div class="devp-ctrl">${ctrlHtml}</div>
    </div>`;
  }).join(''));

  // 初始化所有枚举项的自研 pqSelect 扩展菜单（零原生 <select>）
  for (const [k, sp] of entries) {
    if (sp.type === 'choice' && Array.isArray(sp.choices)) {
      const val = _devParamCurrentValue(k, sp, snap);
      pqSelectInit(
        `pqDevp_${k}`,
        sp.choices.map(ch => ({ value: String(ch), label: String(ch) })),
        String(val ?? sp.default ?? '')
      );
    }
  }
}

async function saveDevParamWorkbench() {
  const fields = document.querySelectorAll('#devParamGrid .devp-field');
  if (!fields.length) return;
  const patch = {};
  const grpMap = {
    strategy: 'strategy_overrides',
    risk: 'risk_overrides',
    alpha_x: 'alpha_x_overrides',
    hardware: 'hardware_overrides',
    network: 'network_overrides',
  };
  const specs = (_settingsSnap && _settingsSnap.param_specs) || {};
  for (const el of fields) {
    const key = el.dataset.pkey;
    const grp = el.dataset.pgroup;
    const ptype = el.dataset.ptype;
    if (!key || !grp) continue;
    let parsed = ptype === 'choice' ? pqSelectGetValue(el.id, '') : el.value;
    if (ptype === 'int') {
      if (String(parsed).trim() === '') parsed = null;
      else parsed = parseInt(parsed, 10);
    } else if (ptype === 'float') {
      if (String(parsed).trim() === '') parsed = null;
      else parsed = parseFloat(parsed);
    }
    if ((ptype === 'int' || ptype === 'float') && parsed !== null && !Number.isFinite(parsed)) {
      setFeedback('devParamFeedback', false, loc(`参数 ${key} 数值无效`, `Invalid numeric value for ${key}`));
      return;
    }
    const curVal = _devParamCurrentValue(key, specs[key] || {}, _settingsSnap);
    if (parsed !== null && String(parsed) === String(curVal)) continue;
    if (grp === 'llm') {
      if (parsed !== null) patch[key] = parsed;
    } else if (grpMap[grp]) {
      const fld = grpMap[grp];
      if (!patch[fld]) patch[fld] = {};
      patch[fld][key] = parsed;
    }
  }
  if (!Object.keys(patch).length) {
    setFeedback('devParamFeedback', true, loc('当前分组没有待保存的参数改动。', 'No parameter changes to save in this group.'));
    return;
  }
  try {
    const res = await postJsonApi('/api/settings', { config: patch });
    if (res && res.settings) populateSettingsDrawer(res.settings);
    const warns = (res && res.settings && res.settings.param_soft_warnings) || [];
    setFeedback('devParamFeedback', true, warns.length
      ? loc(`已保存（含 ${warns.length} 条软警告提醒，已按你的设定放行）。`, `Saved (${warns.length} soft advisories active).`)
      : loc('已保存并即时生效。', 'Saved and applied immediately.'));
  } catch (err) {
    setFeedback('devParamFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

async function resetDevParamGroup() {
  const grp = _devParamActiveGroup || 'strategy';
  try {
    const res = await postJsonApi('/api/settings', { reset_param_group: grp, config: {} });
    if (res && res.settings) populateSettingsDrawer(res.settings);
    setFeedback('devParamFeedback', true, loc(`已将分组 [${grp}] 恢复为系统默认值。`, `Reset [${grp}] parameters to defaults.`));
  } catch (err) {
    setFeedback('devParamFeedback', false, loc('重置失败：', 'Reset failed: ') + err.message);
  }
}

/* ===== 全球 5 大市场低延迟测速 & 云端同机房 <5ms 执行节点遥控 ===== */
function renderCloudExecutorSettings(snap) {
  const s = snap || _settingsSnap;
  if (!s) return;
  const ce = s.cloud_executor || {};
  const cfg = s.config || {};
  const enEl = document.getElementById('cfgCloudEnabled');
  const urlEl = document.getElementById('cfgCloudUrl');
  const badge = document.getElementById('cldSecretBadge');
  if (enEl) enEl.checked = Boolean(ce.enabled ?? cfg.cloud_executor_enabled);
  if (urlEl) urlEl.value = String(ce.url ?? cfg.cloud_executor_url ?? '');
  if (document.getElementById('pqCloudRegion')) {
    pqSelectInit('pqCloudRegion', [
      { value: 'aws-tokyo', label: 'AWS Tokyo (ap-northeast-1 · Binance/OKX 1–4ms)' },
      { value: 'aws-singapore', label: 'AWS Singapore (ap-southeast-1 · Bybit 2–5ms)' },
      { value: 'aws-us-east', label: 'AWS US-East Virginia (us-east-1 · Schwab/IBKR 3–12ms)' },
      { value: 'aws-frankfurt', label: 'AWS Frankfurt (eu-central-1 · EU Venues)' },
      { value: 'custom', label: loc('自定义私有同机房节点', 'Custom Private Co-Location') },
    ], String(ce.region ?? cfg.cloud_executor_region ?? 'aws-tokyo'));
  }
  if (badge) {
    const st = ce.secret_status || {};
    if (st.configured) {
      badge.className = 'pill pill-good';
      badge.textContent = loc(`HMAC 密钥已加密 (${st.masked || '****'})`, `HMAC Encrypted (${st.masked || '****'})`);
    } else {
      badge.className = 'pill pill-mute';
      badge.textContent = loc('密钥未设', 'Secret Unset');
    }
  }
}

async function runCloudNetBench() {
  const box = document.getElementById('cldBenchGrid');
  const btn = document.getElementById('btnRunNetBench');
  if (btn) btn.disabled = true;
  if (box) {
    pqSetHtml(box, `<div class="empty">${escapeHtml(loc('正在并发探测 5 大市场 TCP + TLS 真实往返延迟（约 3–6 秒）…', 'Measuring real TCP + TLS RTT across 5 venues (~3–6s)…'))}</div>`);
  }
  try {
    const res = await postJsonApi('/api/cloud/net-bench', { samples: 2 });
    const venues = res.venues || {};
    const names = {
      binance: 'Binance Futures',
      bybit: 'Bybit V5',
      okx: 'OKX V5',
      schwab: 'Charles Schwab (US)',
      polymarket: 'Polymarket CLOB',
    };
    const rows = Object.entries(venues).map(([vid, info]) => {
      const title = names[vid] || vid.toUpperCase();
      if (!info || !info.ok) {
        return `<div class="devp-row">
          <div class="devp-meta">
            <div class="devp-title-line"><b>${escapeHtml(title)}</b> <span class="devp-key">${escapeHtml(info?.host || '')}</span> <span class="pill pill-bad">${escapeHtml(loc('不可达', 'Unreachable'))}</span></div>
            <div class="devp-desc">${escapeHtml(info?.error || 'timeout')} · ${escapeHtml(info?.co_region_recommendation || '')}</div>
          </div>
        </div>`;
      }
      const p50 = Number(info.tcp_rtt_p50_ms || 0);
      const pillCls = p50 < 5 ? 'pill-good' : (p50 < 25 ? 'pill-info' : 'pill-warn');
      const gradeTxt = p50 < 5
        ? loc('同机房极速 (<5ms)', 'Co-Region (<5ms)')
        : (p50 < 25 ? loc('同区低延迟 (<25ms)', 'Regional (<25ms)') : loc('跨境高延迟 (建议上云)', 'Cross-Region (Co-Locate)'));
      return `<div class="devp-row">
        <div class="devp-meta">
          <div class="devp-title-line">
            <b style="font-size:12.6px;">${escapeHtml(title)}</b>
            <span class="devp-key">${escapeHtml(info.host || '')}</span>
            <span class="pill ${pillCls}">${escapeHtml(gradeTxt)}</span>
          </div>
          <div class="devp-desc">${escapeHtml(loc('推荐同机房：', 'Recommended Co-Region: '))}${escapeHtml(info.co_region_recommendation || '')}</div>
        </div>
        <div style="text-align:right;font-family:var(--font-code);flex-shrink:0;">
          <div style="font-size:14px;font-weight:700;color:var(--ink);">TCP ${p50.toFixed(1)} ms</div>
          <div style="font-size:10.8px;color:var(--muted);">min ${Number(info.tcp_rtt_min_ms || 0).toFixed(1)} · TLS ${Number(info.tls_avg_ms || 0).toFixed(1)} ms</div>
        </div>
      </div>`;
    });
    if (box) pqSetHtml(box, `<div class="devp-list" style="max-height:none;">${rows.join('')}</div>`);
  } catch (err) {
    if (box) pqSetHtml(box, `<div class="empty">${escapeHtml(loc('测速失败：', 'Benchmark failed: ') + err.message)}</div>`);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function saveCloudExecutorConfig(generateSecret = false) {
  const enabled = Boolean(document.getElementById('cfgCloudEnabled')?.checked);
  const url = String(document.getElementById('cfgCloudUrl')?.value || '').trim();
  const region = String(pqSelectGetValue('pqCloudRegion', 'aws-tokyo') || 'aws-tokyo').trim();
  const secretEl = document.getElementById('cfgCloudSecret');
  const secret = String(secretEl?.value || '').trim();
  try {
    const res = await postJsonApi('/api/cloud/config', {
      enabled,
      url,
      region,
      secret,
      generate_secret: Boolean(generateSecret),
    });
    if (secretEl) secretEl.value = '';
    if (res.settings) populateSettingsDrawer(res.settings);
    const wrap = document.getElementById('cldDeploySnippetWrap');
    const pre = document.getElementById('cldDeploySnippetPre');
    if (res.deploy_snippet && wrap && pre) {
      wrap.style.display = 'block';
      pre.textContent = res.deploy_snippet;
      setFeedback('cldFeedback', true, loc('已生成 256-bit 加密共享密钥并写入本机金库，请复制下方云端部署命令。', 'Generated & encrypted 256-bit HMAC secret. Copy the deploy snippet below.'));
    } else {
      setFeedback('cldFeedback', true, loc('云端执行节点配置已保存。', 'Cloud executor configuration saved.'));
    }
  } catch (err) {
    setFeedback('cldFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

async function copyCloudDeploySnippet() {
  const txt = document.getElementById('cldDeploySnippetPre')?.textContent || '';
  if (!txt) return;
  try {
    await navigator.clipboard.writeText(txt);
    setFeedback('cldFeedback', true, loc('已复制云端 Docker 部署命令。', 'Copied cloud Docker deploy command.'));
  } catch (err) {
    setFeedback('cldFeedback', false, loc('复制失败：', 'Copy failed: ') + err);
  }
}

async function invokeCloudControl(action) {
  if (action === 'remote-kill') {
    const ok = window.confirm(loc(
      '确认向云端执行节点签发远程紧急停止 (KILL) 指令吗？云端将立刻熔断一切新开仓委托。',
      'Send HMAC-signed remote KILL to the cloud executor? All new entries on the cloud node will halt immediately.'
    ));
    if (!ok) return;
  }
  const url = String(document.getElementById('cfgCloudUrl')?.value || '').trim();
  setFeedback('cldFeedback', true, loc(`正在向云端节点发送 HMAC 签名 [${action}]…`, `Sending HMAC-signed [${action}] to cloud node…`));
  try {
    const res = await postJsonApi(`/api/cloud/${action}`, { url });
    setFeedback('cldFeedback', true, loc(
      `云端指令 [${action}] 执行成功 · RTT ${res.rtt_ms ?? '-'} ms · HTTP ${res.status_code ?? 200}`,
      `Cloud [${action}] succeeded · RTT ${res.rtt_ms ?? '-'} ms · HTTP ${res.status_code ?? 200}`
    ));
  } catch (err) {
    setFeedback('cldFeedback', false, loc(`云端 [${action}] 失败：`, `Cloud [${action}] failed: `) + err.message);
  }
}

/* ==================== GitHub 项目实时更新设置与控制 ==================== */
let _lastGhUpdateStatus = null;

function populateGithubUpdateSettings(snap) {
  if (!snap || typeof snap !== 'object') return;
  const cfg = snap.config || {};
  const creds = snap.github_update_credentials || {};
  const enEl = document.getElementById('cfgGhUpdateEnabled');
  const ntEl = document.getElementById('cfgGhUpdateNotify');
  const whEl = document.getElementById('cfgGhWebhookEnabled');
  const rpEl = document.getElementById('cfgGhUpdateRepo');
  const brEl = document.getElementById('cfgGhUpdateBranch');
  const plEl = document.getElementById('cfgGhUpdatePollMin');
  const tkEl = document.getElementById('cfgGhUpdateToken');
  const wsEl = document.getElementById('cfgGhWebhookSecret');
  if (enEl) enEl.checked = Boolean(cfg.github_update_enabled);
  if (ntEl) ntEl.checked = cfg.github_update_notify !== false;
  if (whEl) whEl.checked = Boolean(cfg.github_webhook_enabled);
  if (rpEl) rpEl.value = cfg.github_update_repo || 'Alan-su712/PrismQuant';
  if (brEl) brEl.value = cfg.github_update_branch || 'master';
  if (plEl) plEl.value = String(cfg.github_update_poll_minutes || 30);
  if (tkEl) tkEl.value = '';
  if (wsEl) wsEl.value = '';

  pqSelectInit(
    'pqGhUpdateChannel',
    [
      { value: 'releases', label: loc('稳定版 Releases（推荐）', 'Stable Releases (Recommended)'), badge: 'Release', badgeClass: 'pill-gain' },
      { value: 'commits', label: loc('分支最新 Commits 提交', 'Branch Latest Commits'), badge: 'Branch', badgeClass: 'pill-info' },
    ],
    cfg.github_update_channel || 'releases'
  );

  const tkSt = creds.token || {};
  const tkPill = document.getElementById('ghTokenStatusPill');
  const tkClr = document.getElementById('btnClearGhToken');
  if (tkPill) {
    tkPill.className = 'pill ' + (tkSt.configured ? 'pill-gain' : 'pill-mute');
    tkPill.textContent = tkSt.configured ? loc(`已托管 (${tkSt.masked || '****'})`, `Saved (${tkSt.masked || '****'})`) : loc('未配置', 'Not Set');
  }
  if (tkClr) tkClr.style.display = tkSt.configured ? 'inline-flex' : 'none';

  const whSt = creds.webhook_secret || {};
  const whPill = document.getElementById('ghWebhookSecretPill');
  const whClr = document.getElementById('btnClearGhWhSecret');
  if (whPill) {
    whPill.className = 'pill ' + (whSt.configured ? 'pill-gain' : 'pill-mute');
    whPill.textContent = whSt.configured ? loc(`已托管 (${whSt.masked || '****'})`, `Saved (${whSt.masked || '****'})`) : loc('未配置', 'Not Set');
  }
  if (whClr) whClr.style.display = whSt.configured ? 'inline-flex' : 'none';

  const epEl = document.getElementById('ghWebhookEndpointCode');
  if (epEl && window.location && window.location.origin) {
    epEl.textContent = `${window.location.origin}/api/system/github-webhook`;
  }
}

function renderGithubUpdateStatusCard(st) {
  _lastGhUpdateStatus = st || null;
  const badge = document.getElementById('ghUpdateBadge');
  const meta = document.getElementById('ghUpdateStatusMeta');
  const box = document.getElementById('ghUpdateSummaryBox');
  const applyBtn = document.getElementById('btnGhApplyUpdate');
  const openBtn = document.getElementById('btnGhOpenRelease');
  if (!st || !box) return;

  const local = st.local || {};
  const localVer = local.local_version ? `v${local.local_version}` : 'v0.11.0';
  const localSha = local.head_short_sha ? ` (${local.branch || 'HEAD'}@${local.head_short_sha})` : '';
  const dirtyTxt = local.dirty ? loc(` · 本机有 ${local.dirty_files_count || 0} 处未提交修改`, ` · ${local.dirty_files_count || 0} uncommitted local changes`) : '';
  if (meta) {
    const chk = st.last_checked_utc ? loc('上次检测 ', 'Checked ') + fmtBjTime(st.last_checked_utc) : loc('尚未执行远端检测', 'Never checked yet');
    const wh = st.last_webhook_utc ? ` · Webhook ${st.last_webhook_event || ''} (${fmtBjTime(st.last_webhook_utc)})` : '';
    meta.textContent = `${loc('本机：', 'Local: ')}${localVer}${localSha}${dirtyTxt} · ${chk}${wh}`;
  }
  if (badge) {
    if (st.update_available) {
      badge.className = 'pill pill-warn';
      badge.textContent = loc(`发现新版本 ${st.latest_label || ''}`, `Update Available ${st.latest_label || ''}`);
    } else if (st.last_check_status === 'error') {
      badge.className = 'pill pill-loss';
      badge.textContent = loc('检测异常', 'Check Error');
    } else if (st.last_checked_utc) {
      badge.className = 'pill pill-gain';
      badge.textContent = loc('已是最新', 'Up to Date');
    } else {
      badge.className = 'pill pill-mute';
      badge.textContent = st.enabled ? loc('待首次检测', 'Pending Check') : loc('自动检测已关闭', 'Auto-Check Off');
    }
  }

  const lines = [];
  lines.push(`<div><strong>${loc('监控目标：', 'Target Repo: ')}</strong><code>${escapeHtml(st.repo || loc('未配置（请在下方填写 owner/repo）', 'Not configured (enter owner/repo below)'))}</code> · <span>${st.channel === 'commits' ? loc(`Commits 分支 (${st.branch || 'master'})`, `Branch Commits (${st.branch || 'master'})`) : loc('稳定版 Releases', 'Stable Releases')}</span></div>`);
  if (st.latest_label) {
    const aheadTxt = st.ahead_by > 0 ? loc(`（领先本机 ${st.ahead_by} 个提交）`, ` (${st.ahead_by} commits ahead)`) : '';
    lines.push(`<div style="margin-top:4px;"><strong>${loc('远端最新：', 'Remote Latest: ')}</strong><code>${escapeHtml(st.latest_label)}</code>${escapeHtml(aheadTxt)} — ${escapeHtml(st.latest_title || '')}</div>`);
  }
  if (st.latest_notes) {
    const snippet = String(st.latest_notes).slice(0, 320);
    lines.push(`<div style="margin-top:6px;white-space:pre-wrap;color:var(--muted);font-size:12px;">${escapeHtml(snippet)}${st.latest_notes.length > 320 ? '…' : ''}</div>`);
  }
  if (Array.isArray(st.recent_commits) && st.recent_commits.length > 0) {
    const items = st.recent_commits.map(c => `<li><code>${escapeHtml(c.sha || '')}</code> ${escapeHtml(c.message || '')}</li>`).join('');
    lines.push(`<ul style="margin:6px 0 0 16px;padding:0;font-size:12px;">${items}</ul>`);
  }
  if (st.last_error) {
    lines.push(`<div style="margin-top:6px;color:var(--loss);">${loc('最近错误：', 'Last Error: ')}${escapeHtml(st.last_error)}</div>`);
  }
  if (!st.can_apply_update && st.apply_block_reason) {
    lines.push(`<div style="margin-top:6px;color:var(--warn);font-size:12px;">${loc('一键拉取门禁：', 'Pull Guard: ')}${escapeHtml(st.apply_block_reason)}</div>`);
  }
  box.innerHTML = lines.join('');

  if (applyBtn) {
    applyBtn.disabled = !st.can_apply_update;
  }
  if (openBtn) {
    if (st.latest_url && /^https:\/\//i.test(st.latest_url)) {
      openBtn.href = st.latest_url;
      openBtn.style.display = 'inline-flex';
    } else {
      openBtn.style.display = 'none';
    }
  }
}

async function refreshGithubUpdateStatus() {
  try {
    const res = await fetch('/api/system/update-status', { cache: 'no-store' });
    const data = await res.json();
    if (data && data.ok) {
      renderGithubUpdateStatusCard(data);
    }
  } catch (_) {}
}

async function saveGithubUpdateSettings() {
  const repo = String(document.getElementById('cfgGhUpdateRepo')?.value || '').trim();
  const branch = String(document.getElementById('cfgGhUpdateBranch')?.value || 'master').trim() || 'master';
  const pollMin = Math.max(5, Math.min(1440, parseInt(document.getElementById('cfgGhUpdatePollMin')?.value || '30', 10) || 30));
  const channel = String(pqSelectGetValue('pqGhUpdateChannel', 'releases'));
  const enabled = Boolean(document.getElementById('cfgGhUpdateEnabled')?.checked);
  const notify = Boolean(document.getElementById('cfgGhUpdateNotify')?.checked);
  const whEnabled = Boolean(document.getElementById('cfgGhWebhookEnabled')?.checked);
  const tok = String(document.getElementById('cfgGhUpdateToken')?.value || '').trim();
  const whSec = String(document.getElementById('cfgGhWebhookSecret')?.value || '').trim();

  const secrets = {};
  if (tok) secrets.github_update_token = tok;
  if (whSec) secrets.github_webhook_secret = whSec;

  setFeedback('ghUpdateSaveFeedback', true, loc('正在保存更新设置…', 'Saving update settings...'));
  try {
    const { res, data } = await postJsonApi('/api/settings', {
      config: {
        github_update_enabled: enabled,
        github_update_notify: notify,
        github_update_channel: channel,
        github_update_repo: repo,
        github_update_branch: branch,
        github_update_poll_minutes: pollMin,
        github_webhook_enabled: whEnabled,
      },
      secrets: Object.keys(secrets).length ? secrets : undefined,
    });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('保存失败', 'Save failed'));
    _settingsSnap = data.settings;
    populateGithubUpdateSettings(_settingsSnap);
    setFeedback('ghUpdateSaveFeedback', true, loc('更新设置已加密保存并即时生效。', 'Update settings saved and applied.'));
    await refreshGithubUpdateStatus();
  } catch (err) {
    setFeedback('ghUpdateSaveFeedback', false, loc('保存失败：', 'Save failed: ') + err.message);
  }
}

async function clearGithubUpdateSecret(secretKey) {
  try {
    const { res, data } = await postJsonApi('/api/settings', { clear_secrets: [secretKey] });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('清理失败', 'Clear failed'));
    _settingsSnap = data.settings;
    populateGithubUpdateSettings(_settingsSnap);
    setFeedback('ghUpdateSaveFeedback', true, loc('已清除该加密凭据。', 'Credential cleared.'));
    await refreshGithubUpdateStatus();
  } catch (err) {
    setFeedback('ghUpdateSaveFeedback', false, loc('清理失败：', 'Clear failed: ') + err.message);
  }
}

async function checkGithubUpdateNow() {
  const btn = document.getElementById('btnGhCheckNow');
  if (btn) btn.disabled = true;
  setFeedback('ghUpdateActionFeedback', true, loc('正在连接 GitHub API 检查最新版本…', 'Checking GitHub API for latest updates...'));
  try {
    const repo = String(document.getElementById('cfgGhUpdateRepo')?.value || '').trim();
    const branch = String(document.getElementById('cfgGhUpdateBranch')?.value || '').trim();
    const channel = String(pqSelectGetValue('pqGhUpdateChannel', 'releases'));
    const { res, data } = await postJsonApi('/api/system/update/check', {
      repo,
      channel,
      branch,
      force: true,
    });
    if (data && data.local) renderGithubUpdateStatusCard(data);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('检查失败', 'Check failed'));
    if (data.update_available) {
      setFeedback('ghUpdateActionFeedback', true, loc(`发现新版本：${data.latest_label} — ${data.latest_title || ''}`, `Update available: ${data.latest_label} — ${data.latest_title || ''}`));
    } else {
      setFeedback('ghUpdateActionFeedback', true, loc('检测完成，当前已是最新版本。', 'Check complete — you are up to date.'));
    }
  } catch (err) {
    setFeedback('ghUpdateActionFeedback', false, loc('检查失败：', 'Check failed: ') + err.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function applyGithubUpdateNow() {
  const btn = document.getElementById('btnGhApplyUpdate');
  if (!window.confirm(loc('确认执行安全快进拉取 (git pull --ff-only)？若本机有未提交改动或处于实盘模式，后端将自动拒绝以保护数据。', 'Run safe fast-forward pull (git pull --ff-only)? Dirty worktrees or live mode are automatically blocked.'))) {
    return;
  }
  if (btn) btn.disabled = true;
  setFeedback('ghUpdateActionFeedback', true, loc('正在执行 git pull --ff-only…', 'Running git pull --ff-only...'));
  try {
    const { res, data } = await postJsonApi('/api/system/update/apply', { confirm: true });
    if (!res.ok || !data.ok) throw new Error(data.error || loc('更新被安全门禁拦截', 'Update blocked by safety guard'));
    setFeedback('ghUpdateActionFeedback', true, data.message || loc('代码更新成功，请重启看板生效。', 'Code updated; please restart dashboard.'));
    await refreshGithubUpdateStatus();
  } catch (err) {
    setFeedback('ghUpdateActionFeedback', false, loc('更新未执行：', 'Update halted: ') + err.message);
  } finally {
    await refreshGithubUpdateStatus();
  }
}

function copyGithubWebhookPath() {
  const txt = String(document.getElementById('ghWebhookEndpointCode')?.textContent || '/api/system/github-webhook');
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(txt).then(() => {
      setFeedback('ghUpdateSaveFeedback', true, loc(`已复制：${txt}`, `Copied: ${txt}`));
    }).catch(() => {});
  }
}

/* ===== 设置抽屉全局即时搜索（全 15 个标签页 + 56 项开发者参数秒定位） ===== */
let _ssHits = [];
let _ssActiveIdx = -1;

function _buildSettingsSearchIndex() {
  const entries = [];
  const isBeginner = document.documentElement.getAttribute('data-ui-mode') === 'beginner';
  const navLabels = {};
  document.querySelectorAll('#drawerTabs .snav-btn[data-tab]').forEach(btn => {
    const tab = btn.dataset.tab;
    navLabels[tab] = (btn.textContent || tab).trim();
  });

  // 1. 扫描全部 15 个标签页的标题、分组与设置行
  document.querySelectorAll('#settingsDrawer .drawer-pane[id^="pane-"]').forEach(pane => {
    const tab = pane.id.replace(/^pane-/, '');
    const navBtn = document.querySelector(`#drawerTabs .snav-btn[data-tab="${tab}"]`);
    if (isBeginner && navBtn && navBtn.getAttribute('data-dev-only') === '1') return;
    const tabLabel = navLabels[tab] || tab;

    const pTitle = pane.querySelector('.sstage-title')?.textContent?.trim() || tabLabel;
    const pSub = pane.querySelector('.sstage-sub')?.textContent?.trim() || '';
    entries.push({
      kind: 'pane',
      tab,
      tabLabel,
      title: pTitle,
      desc: pSub,
      el: pane.querySelector('.sstage-title') || pane,
      hay: `${tab} ${tabLabel} ${pTitle} ${pSub}`.toLowerCase(),
    });

    pane.querySelectorAll('.sgroup-title').forEach(gt => {
      if (isBeginner && gt.getAttribute('data-dev-only') === '1') return;
      const t = (gt.textContent || '').replace(/\s+/g, ' ').trim();
      if (!t || t.length < 2) return;
      entries.push({
        kind: 'group',
        tab,
        tabLabel,
        title: t,
        desc: tabLabel,
        el: gt,
        hay: `${tab} ${tabLabel} ${t}`.toLowerCase(),
      });
    });

    pane.querySelectorAll('.srow, .srow-stack').forEach(row => {
      if (isBeginner && row.getAttribute('data-dev-only') === '1') return;
      const lbl = row.querySelector('.srow-label')?.textContent?.trim();
      if (!lbl) return;
      const desc = row.querySelector('.srow-desc')?.textContent?.trim() || '';
      entries.push({
        kind: 'row',
        tab,
        tabLabel,
        title: lbl,
        desc,
        el: row,
        hay: `${tab} ${tabLabel} ${lbl} ${desc}`.toLowerCase(),
      });
    });
  });

  // 2. 补充索引全部 56 项 DEVELOPER_PARAM_SPECS 声明式开发者参数
  const specs = (_settingsSnap && _settingsSnap.param_specs) || {};
  const devLabel = navLabels.developer || loc('开发者设置', 'Developer');
  for (const [pkey, sp] of Object.entries(specs)) {
    const lbl = sp.label || pkey;
    const desc = sp.desc || '';
    entries.push({
      kind: 'dev_param',
      tab: 'developer',
      tabLabel: `${devLabel} · ${sp.group || ''}`,
      title: `${lbl} (${pkey})`,
      desc,
      paramKey: pkey,
      paramGroup: sp.group || 'all',
      hay: `developer ${sp.group || ''} ${pkey} ${lbl} ${desc}`.toLowerCase(),
    });
  }
  return entries;
}

function _ssHighlight(text, terms) {
  let safe = escapeHtml(text || '');
  for (const t of terms) {
    if (!t) continue;
    const re = new RegExp(`(${t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'ig');
    safe = safe.replace(re, '<mark class="ss-mark">$1</mark>');
  }
  return safe;
}

function onSettingsSearchInput() {
  const inp = document.getElementById('settingsSearchInput');
  const drop = document.getElementById('settingsSearchDrop');
  const clr = document.getElementById('settingsSearchClear');
  if (!inp || !drop) return;
  const raw = String(inp.value || '').trim();
  if (clr) clr.style.display = raw ? 'grid' : 'none';
  if (!raw) {
    _ssHits = [];
    _ssActiveIdx = -1;
    drop.style.display = 'none';
    return;
  }
  const terms = raw.toLowerCase().split(/\s+/).filter(Boolean);
  const index = _buildSettingsSearchIndex();
  const matched = [];
  for (const item of index) {
    if (terms.every(t => item.hay.includes(t))) {
      let score = 0;
      const tLow = item.title.toLowerCase();
      for (const t of terms) {
        if (tLow === t) score += 20;
        else if (tLow.includes(t)) score += 10;
        else score += 3;
      }
      if (item.kind === 'row') score += 2;
      if (item.kind === 'dev_param') score += 1;
      matched.push({ item, score });
    }
  }
  matched.sort((a, b) => b.score - a.score);
  _ssHits = matched.slice(0, 18).map(m => m.item);
  _ssActiveIdx = _ssHits.length ? 0 : -1;
  _renderSettingsSearchDrop(terms);
}

function _renderSettingsSearchDrop(terms) {
  const drop = document.getElementById('settingsSearchDrop');
  if (!drop) return;
  drop.style.display = 'block';
  if (!_ssHits.length) {
    pqSetHtml(drop, `<div class="empty" style="padding:14px;">${escapeHtml(loc('未找到匹配的设置项，可试试：云端、延迟、槽位、插件、MCP、CPU、K线、止损。', 'No matching settings found. Try: cloud, latency, slots, plugin, MCP, CPU, kline, stop.'))}</div>`);
    return;
  }
  pqSetHtml(drop, _ssHits.map((it, idx) => `
    <button type="button" class="ss-item ${idx === _ssActiveIdx ? 'active' : ''}" data-ss-idx="${idx}" onmousedown="event.preventDefault(); jumpToSettingsSearchHit(${idx})">
      <div class="ss-item-head">
        <span class="ss-item-title">${_ssHighlight(it.title, terms)}</span>
        <span class="pill pill-mute" style="flex-shrink:0;">${escapeHtml(it.tabLabel)}</span>
      </div>
      ${it.desc ? `<div class="ss-item-desc">${_ssHighlight(it.desc, terms)}</div>` : ''}
    </button>
  `).join(''));
}

function onSettingsSearchKeydown(ev) {
  const drop = document.getElementById('settingsSearchDrop');
  if (!drop || drop.style.display === 'none' || !_ssHits.length) return;
  if (ev.key === 'ArrowDown') {
    ev.preventDefault();
    _ssActiveIdx = (_ssActiveIdx + 1) % _ssHits.length;
    const terms = String(document.getElementById('settingsSearchInput')?.value || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
    _renderSettingsSearchDrop(terms);
  } else if (ev.key === 'ArrowUp') {
    ev.preventDefault();
    _ssActiveIdx = (_ssActiveIdx - 1 + _ssHits.length) % _ssHits.length;
    const terms = String(document.getElementById('settingsSearchInput')?.value || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
    _renderSettingsSearchDrop(terms);
  } else if (ev.key === 'Enter') {
    ev.preventDefault();
    if (_ssActiveIdx >= 0) jumpToSettingsSearchHit(_ssActiveIdx);
  }
}

function jumpToSettingsSearchHit(idx) {
  const hit = _ssHits[idx];
  if (!hit) return;
  closeSettingsSearchDrop();
  switchSettingsTab(hit.tab);
  window.requestAnimationFrame(() => {
    let targetEl = hit.el;
    if (hit.kind === 'dev_param') {
      if (typeof selectDevParamGroup === 'function') selectDevParamGroup(hit.paramGroup || 'all');
      const pSearch = document.getElementById('devParamSearch');
      if (pSearch) {
        pSearch.value = hit.paramKey || '';
        if (typeof renderDevParamRows === 'function') renderDevParamRows();
      }
      targetEl = document.getElementById('devParamGrid');
    }
    if (targetEl && typeof targetEl.scrollIntoView === 'function') {
      targetEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
      targetEl.classList.remove('ss-hit-flash');
      void targetEl.offsetWidth;
      targetEl.classList.add('ss-hit-flash');
      setTimeout(() => targetEl && targetEl.classList.remove('ss-hit-flash'), 1900);
    }
  });
}

function closeSettingsSearchDrop() {
  const drop = document.getElementById('settingsSearchDrop');
  if (drop) drop.style.display = 'none';
}

function clearSettingsSearch() {
  const inp = document.getElementById('settingsSearchInput');
  const clr = document.getElementById('settingsSearchClear');
  if (inp) { inp.value = ''; inp.focus(); }
  if (clr) clr.style.display = 'none';
  closeSettingsSearchDrop();
}

document.addEventListener('click', (ev) => {
  const wrap = document.getElementById('settingsSearchWrap');
  const drop = document.getElementById('settingsSearchDrop');
  if (wrap && !wrap.contains(ev.target) && (!drop || !drop.contains(ev.target))) {
    closeSettingsSearchDrop();
  }
});

initTheme();
initUiMode();
initLanguage();
refresh();
loadLabOverview();
loadIndustrialOverview(false);
resetPollTimer(5);
startRealtimeMtmLoop();
