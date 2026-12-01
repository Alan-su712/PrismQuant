/* PrismQuant Dashboard — Settings Studio, V5 Lab, Kernels, PrismVault Security, Prediction & Boot */
function switchSettingsTab(tab) {
  pqSelectCloseAll();
  document.querySelectorAll('#drawerTabs .snav-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  ['general', 'venue', 'llm', 'strategy', 'manifold', 'risk', 'crypto-ops', 'alerts', 'engine', 'developer', 'lab', 'security-vault'].forEach(tId => {
    const p = document.getElementById('pane-' + tId);
    if (p) p.classList.toggle('active', tId === tab);
  });
  if (tab === 'security-vault') {
    renderSecurityVaultPane(_lastSecurityStatus || (_lastData && _lastData.system) || {});
    loadSecurityVaultStatus();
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
  if (ev.key === 'Escape') {
    if (document.querySelector('.pq-select.open')) pqSelectCloseAll();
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
    _curLang = (cfg.language === 'zh-TW' || cfg.language === 'en') ? cfg.language : 'zh-CN';
    applyLanguageToDom();
    try { localStorage.setItem('pq-lang', _curLang); } catch (_) {}
    _lastEqSig = '';
    if (_lastData) renderDashboard(_lastData);
    if (_labState.loaded) {
      renderLabAll();
      ensureLabDebateLanguage();
    }
  } else if (opts.fromDrawerLoad === true && savedLang && cfg.language && cfg.language !== _curLang) {
    // 保留浏览器中当前激活的语言偏好，并静默修复服务端 user_config.json 中的语言字段保持一致
    cfg.language = _curLang;
    postJsonApi('/api/settings', { config: { language: _curLang } }).catch(() => {});
  }
  document.documentElement.setAttribute('data-compact', cfg.compact_tables ? '1' : '0');
  if (cfg.dashboard_poll_seconds && Number(cfg.dashboard_poll_seconds) !== _pollSec) {
    resetPollTimer(cfg.dashboard_poll_seconds);
  }

  // 通用与外观自定义下拉框
  pqSelectInit('pqLang', [
    { value: 'zh-CN', label: '简体中文', sub: 'Simplified Chinese' },
    { value: 'zh-TW', label: '繁體中文', sub: 'Traditional Chinese' },
    { value: 'en', label: 'English', sub: 'International' },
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
    const lbl = _curLang === 'en' ? (LLM_LABEL_EN[p.id] || p.label) : (_curLang === 'zh-TW' ? toZhTW(p.label) : p.label);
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

  // 渠道
  _selectedVenue = opts.syncLangFromCfg === false ? (prevVenue || cfg.venue || 'schwab') : (cfg.venue || 'schwab');
  document.getElementById('cfgIbkrGatewayUrl').value = cfg.ibkr_gateway_url || 'https://127.0.0.1:5000/v1/api';
  document.getElementById('cfgIbkrVerifySsl').checked = Boolean(cfg.ibkr_verify_ssl);
  document.getElementById('cfgCryptoUniverse').value = Array.isArray(cfg.crypto_universe) ? cfg.crypto_universe.join(', ') : '';
  document.getElementById('cfgVenueBaseUrl').value = cfg.venue_base_url || '';
  renderVenueCardsAndFields();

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
    document.getElementById('cfgCryptoBeR').value = Number(cfg.crypto_breakeven_r ?? 1.2);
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
    { value: 'off', label: loc('off — 回退纯 V3 规则引擎', 'off — Legacy V3 Rule Engine') },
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
  document.getElementById('cfgStopLossPct').value = Number(ro.intraday_stop_loss_pct ?? 0.085);
  document.getElementById('cfgDailyLossPct').value = Number(ro.daily_loss_limit_pct ?? 0.08);
  document.getElementById('cfgMaxOrdersDay').value = Number(ro.max_orders_per_day ?? 20);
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

  // 诊断与默认策略
  const stratDescMap = _curLang === 'en' ? STRATEGY_NAMES_EN : STRATEGY_NAMES;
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
  if (!gBase) { box.innerHTML = ''; return; }
  const gEn = LLM_GUIDES_EN[pid];
  const g = (_curLang === 'en' && gEn)
    ? Object.assign({}, gBase, gEn)
    : (_curLang === 'zh-TW'
      ? {
          portal_url: gBase.portal_url,
          portal_label: toZhTW(gBase.portal_label || ''),
          cost_hint: toZhTW(gBase.cost_hint || ''),
          steps: (gBase.steps || []).map(s => toZhTW(s)),
        }
      : gBase);
  const pLabel = _curLang === 'en' ? (LLM_LABEL_EN[pid] || meta.label || pid) : (_curLang === 'zh-TW' ? toZhTW(meta.label || pid) : (meta.label || pid));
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
  if (!gBase) { box.innerHTML = ''; return; }
  const gEn = VENUE_GUIDES_EN[vid];
  const g = (_curLang === 'en' && gEn)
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
    const descTxt = _curLang === 'en'
      ? (STRATEGY_NAMES_EN[s.name] || s.name)
      : (_curLang === 'zh-TW' ? toZhTW(s.label_cn) : s.label_cn);
    const metaTxt = loc(
      `槽位 ${s.max_positions} · 单票上限 ${Math.round(s.max_position_pct * 100)}% · 硬止损 ${(s.intraday_stop_loss_pct * 100).toFixed(1)}% · 标的池 ${s.universe_size} 只`,
      `Slots ${s.max_positions} · Max Pos ${Math.round(s.max_position_pct * 100)}% · Stop ${(s.intraday_stop_loss_pct * 100).toFixed(1)}% · ${s.universe_size} symbols`
    );
    return `<div class="strat-card ${isAct ? 'active' : ''}">
      <div>
        <div style="font-weight:700;font-size:12.5px;color:var(--ink)">${escapeHtml(s.name)} ${gatePill} <span class="pill pill-info">${escapeHtml(s.research_id)}</span></div>
        <div style="font-size:11.8px;color:var(--ink-2);margin-top:2px">${escapeHtml(descTxt)}</div>
        <div class="strat-meta">${metaTxt}</div>
      </div>
      <button type="button" class="btn ${isAct ? 'btn-primary' : ''}" style="flex-shrink:0;font-size:11.5px;padding:4px 10px" onclick="activateStrategy('${escapeHtml(s.name)}')">${isAct ? loc('已启用', 'Active') : loc('切换启用', 'Activate')}</button>
    </div>`;
  }).join('');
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
        max_orders_per_day: Number(document.getElementById('cfgMaxOrdersDay').value || 20),
        max_spread_bps: Number(document.getElementById('cfgMaxSpreadBps').value || 45),
        limit_offset_bps: Number(document.getElementById('cfgLimitOffsetBps').value || 5),
        max_limit_deviation_pct: Number(document.getElementById('cfgMaxLimitDev').value || 0.50),
        max_quote_age_s: Number(document.getElementById('cfgMaxQuoteAge').value || 45),
        stale_order_cancel_cycles: Number(document.getElementById('cfgStaleCycles').value || 2),
        order_tif: pqSelectGetValue('pqOrderTif', 'day'),
        paper_fee_bps: Number(document.getElementById('cfgPaperFeeBps').value || 0),
        paper_slippage_bps: Number(document.getElementById('cfgPaperSlipBps').value || 0),
        loop_seconds: Number(document.getElementById('cfgLoopSeconds').value || 60),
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
  box.innerHTML = '';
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
    const vLbl = _curLang === 'en' ? (VENUE_LABEL_EN[v.id] || v.label) : (_curLang === 'zh-TW' ? toZhTW(v.label) : v.label);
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

  const curLbl = _curLang === 'en' ? (VENUE_LABEL_EN[_selectedVenue] || cur.label || _selectedVenue) : (_curLang === 'zh-TW' ? toZhTW(cur.label || _selectedVenue) : (cur.label || _selectedVenue));
  document.getElementById('venueDetailTitle').textContent = curLbl + loc(' 凭据与端点', ' Credentials & Endpoints');
  const credBadge = document.getElementById('venueCredBadge');
  credBadge.className = 'pill ' + (cur.credentials_configured ? 'pill-gain' : 'pill-warn');
  credBadge.textContent = cur.credentials_configured
    ? loc('API 凭据已配置', 'Credentials Saved')
    : (cur.supports_public_quotes_without_key ? loc('公开行情免密钥可用 · 实盘需配 Key', 'Public Quotes Ready · Key Needed for Live') : loc('需配置授权凭据', 'Auth Credentials Required'));

  document.getElementById('ibkrExtraBox').style.display = _selectedVenue === 'ibkr' ? 'block' : 'none';
  document.getElementById('cryptoExtraBox').style.display = isCrypto ? 'block' : 'none';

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
    gateBanner = `<div class="vault-banner-guide locked" style="margin-bottom:10px;">
      <div style="font-weight:700;margin-bottom:3px;">${loc('零信任前置门禁：配置交易渠道 API 前必须先初始化安全金库与 MFA', 'Zero-Trust Prerequisite: Initialize Security Vault & MFA Before Saving Venue API Keys')}</div>
      <div>${loc('请先在「安全金库与 MFA」中完成交易主密码、安全问题、本地 .pqkey 与手机 Authenticator 绑定，方可加密保存任何交易所/券商 API 凭据（模拟盘公开行情与渠道切换不受限制）。', 'Complete Master Password, Security Q&A, local .pqkey, and Authenticator setup in Security Vault & MFA before saving exchange/broker API keys (paper mode public quotes remain unrestricted).')}</div>
      <div style="margin-top:8px;">
        <button type="button" class="btn btn-primary" onclick="openSettingsDrawer('security-vault')">${loc('前往初始化安全金库与 MFA', 'Go to Security Vault & MFA Setup')}</button>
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
  const inputLocked = !vaultEnrolled || vaultSealed;
  box.innerHTML = gateBanner + fields.map(f => {
    const st = f.status || {};
    const fLabel = _curLang === 'en' ? (SECRET_LABEL_EN[f.key] || f.label) : (_curLang === 'zh-TW' ? toZhTW(f.label) : f.label);
    const stTag = st.configured ? loc(`已加密保存 (${st.masked || '****'})`, `Encrypted (${st.masked || '****'})`) : loc('未保存', 'Not Saved');
    const ph = !vaultEnrolled
      ? loc('请先完成「安全金库与 MFA」初始化后再填写交易渠道 API', 'Initialize Security Vault & MFA first to unlock API credential input')
      : (vaultSealed
        ? loc('金库已封存：请先解封安全金库后再修改 API 密钥', 'Vault sealed: unseal vault first to edit API credentials')
        : (st.configured
          ? loc('留空保持已存凭据不变；输入新值覆盖', 'Leave blank to keep stored credential; paste new value to overwrite')
          : loc('粘贴 ' + fLabel + '（三槽安全金库 + 硬件加密存储）', 'Paste ' + fLabel + ' (3-slot Vault + OS hardware encrypted)')));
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
    _cryptoOmniCache = null;
    _subTabUserPinned = false;
    _poolUserPinned = false;
    populateSettingsDrawer(data.settings);
    setFeedback('venueFeedback', true, loc(`交易渠道已切换为 ${_selectedVenue.toUpperCase()} 并完成加密保存，工作区已自动隔离切换。`, `Venue switched to ${_selectedVenue.toUpperCase()} and workspace domain synced.`));
    await refresh();
  } catch (err) {
    setFeedback('venueFeedback', false, loc('保存渠道配置失败：', 'Save failed: ') + err.message);
  }
}

async function saveCryptoOpsSettings() {
  const levVal = Math.max(1, Math.min(20, Math.round(Number(document.getElementById('cfgFuturesLev').value || 3))));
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
      crypto_breakeven_r: Number(document.getElementById('cfgCryptoBeR').value || 1.2),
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
  if (_curLang === 'en' && hasCjk) return true;
  if (_curLang !== 'en' && !hasCjk) return true;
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
  };
  Object.entries(map).forEach(([k, id]) => {
    const el = document.getElementById(id);
    if (el) el.classList.toggle('active', k === tab);
  });
  if (tab === 'prismflow' && !_labState.pfEval) {
    runPrismFlowEval();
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
    label: _curLang === 'en' ? s.title_en : toLocaleZh(s.title_zh),
    sub: `${loc('波动', 'Vol')} ${Number(s.vol_mult || 2).toFixed(2)}× · ${loc('点差', 'Spread')} ${Number(s.spread_bps || 30).toFixed(0)} bps`,
  }));
  const curScen = pqSelectGetValue('pqLabScenario', (_labState.stress && _labState.stress.scenario) || 'lehman_2008');
  pqSelectInit('pqLabScenario', scenOpts, curScen, () => runLabStress());

  const symOpts = (_labState.availableSymbols || ['SPY', 'QQQ', 'NVDA', 'AVGO', 'MU']).map(sym => {
    const cnSym = (_symbolNames && _symbolNames[sym]) ? _symbolNames[sym] : '';
    return {
      value: sym,
      label: sym,
      sub: _curLang === 'en' ? 'OPRA Option Chain' : toLocaleZh(cnSym || '期权链标的'),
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
    _labState.loaded = true;
    renderLabAll();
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
    const botPts = [...lower].reverse().map((v, revIdx) => {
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
    const lbl = _curLang === 'en' ? (p.label_en || p.param) : toLocaleZh(p.label_zh || p.param);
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
  if (_curLang === 'en') return ep.display_name || (_activeVenueId ? _activeVenueId.toUpperCase() : 'Exchange');
  const cnMap = { binance: '币安 Binance', bybit: 'Bybit', okx: 'OKX' };
  const raw = cnMap[_activeVenueId] || ep.display_name || (_activeVenueId ? _activeVenueId.toUpperCase() : '交易所');
  return _curLang === 'zh-TW' ? toZhTW(raw) : raw;
}

function applyDomainAndSubTabDom(forceFetch) {
  const isCrypto = _activeDomain === 'crypto';
  const ep = _activeExchangeProfile || {};
  const partSeg = document.getElementById('partitionSeg');
  const tradfiBadge = document.getElementById('tradfiDomainPill');
  const usTop = document.getElementById('partitionUsTop');
  const usBot = document.getElementById('partitionUsBottom');
  const cyView = document.getElementById('partitionCryptoView');
  const prView = document.getElementById('partitionPredictionView');
  const radarWrap = document.getElementById('radarSectionWrap');

  if (partSeg) partSeg.style.display = isCrypto ? 'inline-flex' : 'none';
  if (tradfiBadge) tradfiBadge.style.display = isCrypto ? 'none' : 'inline-flex';

  if (!isCrypto) {
    document.documentElement.dataset.subtab = 'tradfi';
    if (usTop) usTop.style.display = 'block';
    if (usBot) usBot.style.display = 'block';
    if (cyView) cyView.style.display = 'none';
    if (prView) prView.style.display = 'none';
    if (radarWrap) radarWrap.style.display = 'block';
    return;
  }

  // 加密综合平台顶级域：物理隐藏传统金融主视图，顶栏仅保留 2 枚互斥工作台（衍生品引擎 vs 预测市场）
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
  const sub = _curCryptoSubTab === 'prediction' ? 'prediction' : 'derivatives';
  _curCryptoSubTab = sub;

  if (!supTradfi && _curCryptoPool === 'tradfi_perps') _curCryptoPool = 'crypto_major';
  if (!supAlpha && _curCryptoPool === 'binance_alpha') _curCryptoPool = 'crypto_major';
  if (!supTradfi && _curCryptoTradeScope !== 'crypto_major') _curCryptoTradeScope = 'crypto_major';

  document.querySelectorAll('#partitionSeg button').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.subtab === sub);
  });

  const isPred = sub === 'prediction';
  document.documentElement.dataset.subtab = isPred ? 'prediction' : 'derivatives';
  if (cyView) cyView.style.display = isPred ? 'none' : 'block';
  if (prView) prView.style.display = isPred ? 'block' : 'none';
  if (radarWrap) radarWrap.style.display = isPred ? 'none' : 'block';

  syncCryptoPoolButtons();
  syncCryptoScopeButtons();
  syncFuturesLevButtons();
  const cacheVenue = (_cryptoOmniCache && _cryptoOmniCache.venue) || '';
  const needOmni = !isPred && (forceFetch || !_cryptoOmniCache || cacheVenue !== _activeVenueId);
  const needPred = isPred && (forceFetch || !_predictionCache);
  if (needOmni) loadCryptoOmni();
  if (needPred) loadPredictionOverview();
}

async function switchCryptoSubTab(subTab, persist) {
  _subTabUserPinned = true;
  const clean = subTab === 'prediction' ? 'prediction' : 'derivatives';
  _curCryptoSubTab = clean;
  applyDomainAndSubTabDom(true);
  if (persist) {
    try {
      await postJsonApi('/api/settings', {
        config: {
          crypto_sub_tab: clean,
          workspace_partition: clean === 'prediction' ? 'prediction' : 'crypto_omni',
        },
      });
    } catch (_e) { /* non-blocking persistence */ }
  }
}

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
      await postJsonApi('/api/settings', { config: { crypto_leverage_mode: 'auto' } });
      loadCryptoOmni();
    } catch (_e) {}
    return;
  }
  const clamped = Math.max(1, Math.min(20, Math.round(Number(lev) || 3)));
  _curFuturesLevMode = 'fixed';
  _curFuturesLev = clamped;
  syncFuturesLevButtons();
  const payload = {
    crypto_leverage_mode: 'fixed',
    futures_leverage: clamped,
    futures_allow_high_leverage_sandbox: clamped > 10,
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
        <div class="lab-kpi-k">${loc('样本外盲测 Sharpe / 统计门禁', 'OOS Walk-Forward Sharpe & Gate')}</div>
        <div class="lab-kpi-v" style="color:${allPass ? 'var(--gain)' : 'var(--loss)'}">${v2Row.sharpe_ratio !== undefined ? Number(v2Row.sharpe_ratio).toFixed(2) : '-'} · ${allPass ? 'PASS' : 'CHECK'}</div>
        <div class="lab-kpi-sub">Bootstrap p=${prf.bootstrap_p_vs_alpha_x_v1 ?? 0} · DSR ${Math.round(Number(prf.chronos_dsr_confidence || 1) * 100)}%</div>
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
      const lbl = _curLang === 'en' ? (c.label_en || c.engine_id) : (_curLang === 'zh-TW' ? toZhTW(c.label_zh || c.engine_id) : (c.label_zh || c.engine_id));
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
  box.innerHTML = html;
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

  // 左栏：跨所永续费率差与基差套利榜
  let leftHtml = `
    <div class="pulse-panel">
      <div class="pulse-panel-head">
        <div>
          <div class="pulse-panel-title">${loc('Binance / Bybit / OKX 跨所永续费率套利榜', 'Binance / Bybit / OKX Funding & Basis Arb Rank')}</div>
          <div class="pulse-panel-sub">${loc('数据源', 'Source')}: ${escapeHtml(srcLabel)} · ${loc('可套利', 'Actionable')}: ${arb.actionable_count || 0}/${arb.opportunity_count || 0}${connected.length ? ` (${escapeHtml(connected.join(', '))})` : ''}</div>
        </div>
        <span class="pill pill-info">${loc('点击行切换拆单标的', 'Click Row to Slice')}</span>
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

  box.innerHTML = `<div class="pulse-grid">${leftHtml}${rightHtml}</div>`;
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
  const beR = Number(cfg.crypto_breakeven_r || 1.2);
  const isMicro = cfg.crypto_risk_profile === 'micro_challenge' || cfg.crypto_risk_profile === 'aggressive';
  const autoLevCap = isMicro ? (cfg.futures_allow_high_leverage_sandbox ? 15 : 10) : (cfg.futures_allow_high_leverage_sandbox ? 10 : 5);
  const scopeLabel = tradeScope === 'tradfi_perps'
    ? loc('执行池：仅传统映射 (美股/黄金)', 'Exec Pool: TradFi Perps Only')
    : (tradeScope === 'both'
      ? loc('执行池：加密 + 传统映射联合', 'Exec Pool: Crypto + TradFi')
      : loc('执行池：仅加密主流永续', 'Exec Pool: Crypto Major Only'));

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

  // 风控约束矩阵（去口语，机构级表述）
  const lockStrip = document.getElementById('cryptoLockStrip');
  if (lockStrip) {
    const items = [
      `<span class="pill pill-turbo">${scopeLabel}</span>`,
      `<span class="pill pill-gain">${loc('强制逐仓 ISOLATED', 'ISOLATED Margin')}</span>`,
      `<span class="pill pill-info">${levMode === 'auto' ? loc(`自适应杠杆 Auto (≤${autoLevCap}x · 硬顶 20x)`, `Auto Lev (≤${autoLevCap}x · 20x Cap)`) : loc(`固定杠杆 ${lev}x (硬顶 20x)`, `Fixed Lev ${lev}x (20x Cap)`)}</span>`,
      `<span class="pill pill-gain">${loc('服务端标记价硬止损', 'Server Mark-Price Stop')}</span>`,
      `<span class="pill pill-info">${loc(`单笔风险 <= ${maxRisk}%`, `Risk/Trade <= ${maxRisk}%`)}</span>`,
      `<span class="pill ${makerOn ? 'pill-gain' : 'pill-mute'}">${makerOn ? loc('Maker 限价优先 (0.02%)', 'Maker-First (0.02%)') : loc('Taker 吃单 (0.05%)', 'Taker (0.05%)')}</span>`,
      `<span class="pill pill-info">${loc(`${beR.toFixed(1)}R 自动保本`, `${beR.toFixed(1)}R Breakeven`)}</span>`,
      `<span class="pill pill-warn">${loc(`实盘保证金上限 $${capUsd.toFixed(0)}`, `Live Margin Cap $${capUsd.toFixed(0)}`)}</span>`,
    ];
    if (ax && ax.pulse_kernel) {
      const pk = ax.pulse_kernel;
      const activeSyms = Array.isArray(pk.shield_active_symbols) ? pk.shield_active_symbols : [];
      const lead = pk.lead_plan || {};
      const carryPct = Number(lead.funding_carry_budget_pct || 0);
      const shieldCls = activeSyms.length > 0 ? 'pill-warn' : 'pill-gain';
      const shieldZh = activeSyms.length > 0 ? `退让防御(${activeSyms.length})` : '护盾绿灯';
      const shieldEn = activeSyms.length > 0 ? `Shield(${activeSyms.length})` : 'Clear';
      items.push(
        `<span class="pill ${shieldCls}">${loc(`PrismPulse 护盾: ${shieldZh} · Carry 预算 ${carryPct.toFixed(0)}%`, `PrismPulse Shield: ${shieldEn} · Carry Budget ${carryPct.toFixed(0)}%`)}</span>`
      );
    }
    lockStrip.innerHTML = `<b style="margin-right:4px;">${loc('风控约束矩阵：', 'Risk Constraints:')}</b>` + items.join('');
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
    scanBox.innerHTML = `<div class="empty">${escapeHtml(localizeBackendText(scan.notice || loc('当前交易所不支持此资产子池。', 'Selected pool is not supported on this exchange.')))}</div>`;
    scanBox.classList.add('empty');
  } else if (scan && Array.isArray(scan.rows) && scan.rows.length > 0) {
    if (meta) meta.textContent = `${exName} · ${loc('更新 ', 'Updated ')}${fmtBjTime(scan.generated_utc)} · ${scan.pool_mode}`;
    const isAlpha = scan.pool_mode === 'binance_alpha';
    if (isAlpha) {
      let ah = `<div class="table-box"><table><thead><tr>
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
      scanBox.innerHTML = ah;
      scanBox.classList.remove('empty');
    } else {
      let sh = `<div class="table-box"><table><thead><tr>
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
          <td><b>${escapeHtml(r.symbol)}</b> <span class="muted" style="font-size:11px;">${escapeHtml(_curLang === 'en' ? '' : (r.cn_name || ''))}</span></td>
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
      scanBox.innerHTML = sh;
      scanBox.classList.remove('empty');
    }
  } else {
    scanBox.innerHTML = `<div class="empty">${t('empty_crypto_scan')}</div>`;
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
    fPosBox.innerHTML = ph;
    fPosBox.classList.remove('empty');
  } else {
    fPosBox.innerHTML = `<div class="empty">${t('empty_fut_pos')}</div>`;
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
    levBox.innerHTML = lh;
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
    } else if (isPermUnseal) {
      titleEl.innerHTML = `<span>${loc('安全金库已永久解封', 'Security Vault Permanently Active')}</span><span class="pill pill-gain">${loc('永久有效 · 本机硬件锁', 'Permanent · HW-Locked')}</span>`;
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
    } else {
      metaEl.textContent = `${loc('已启用本机硬件锁会话与活跃自动续期（重启看板无需重复验证；点右侧锁死或 KILL 立即物理清零）', 'Hardware-locked local session & active auto-renewal enabled (survives dashboard restart; manual seal or KILL shreds immediately)')} · ${pqHint}`;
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
  const sealBtn = document.getElementById('btnSealVault');
  if (sealBtn) sealBtn.disabled = sv.sealed !== false && !sv.emergency_locked;
}

const _AUDIT_EVENT_LABELS = {
  VAULT_ENROLLED: ['四要素安全金库激活完成', 'Vault Enrolled & Activated'],
  VAULT_ENROLL_FAILED: ['安全金库初始化校验失败', 'Vault Enrollment Failed'],
  VAULT_UNSEALED: ['安全金库 MFA 验证解封', 'Vault Unsealed via MFA'],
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
    const orderedRecent = [...recent].sort((a, b) => Number(b.seq || 0) - Number(a.seq || 0));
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
      value: '0',
      label: loc('永久保持解封（本机硬件锁）', 'Keep Unsealed Permanently'),
      sub: loc('手动锁死或 KILL 前永不过期', 'Never expires until manual seal or KILL'),
      badge: loc('永久', 'Forever'),
      badgeClass: 'pill-turbo',
    },
  ], curVal);
}

async function unsealSecurityVault() {
  const totp = String(document.getElementById('vaultUnsealTotp')?.value || '').trim();
  const rawTtl = pqSelectGetValue('pqVaultUnsealTtl', '86400');
  const ttlSec = rawTtl === '0' ? 0 : (Number(rawTtl) || 86400);
  const factorBody = _buildFactorPayload('vaultUnseal');
  try {
    const { res, data } = await postJsonApi('/api/security/unseal', Object.assign({ totp_code: totp, ttl_seconds: ttlSec }, factorBody));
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
    setFeedback('vaultActiveFeedback', true, loc('MFA 与凭证核验通过，安全金库已限时解封。', 'MFA verified; vault unsealed.'));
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

function openLiveArmModal() {
  const sys = (_lastData && _lastData.system) || {};
  const sv = sys.security_vault || {};
  const enrolled = Boolean(sv.enrolled);
  const sealed = sv.sealed !== false;
  const isCrypto = sys.active_domain === 'crypto';
  const capVal = Number(isCrypto ? (sys.futures_live_capital_cap_usd ?? 100) : (sys.live_tradfi_capital_cap_usd ?? 100));
  const credOk = Boolean(sys.live_credentials_ready);
  const vName = String(sys.venue || 'schwab').toUpperCase();
  const rowEl = document.getElementById('liveModalCredRow');
  if (rowEl) {
    rowEl.innerHTML = `${loc('当前交易渠道：', 'Active Venue: ')}<b>${escapeHtml(vName)}</b> · `
      + (credOk
        ? `<span class="pill pill-gain">${loc('API 凭据已就绪', 'API Credentials Ready')}</span>`
        : `<span class="pill pill-loss">${loc('未配置 API 凭据（请先在设置页配置）', 'Missing API Credentials')}</span>`);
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
  if (capInp) capInp.value = String(capVal);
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
  const capVal = Number(document.getElementById('liveModalCapInput')?.value || 55);
  const unlockAll = Boolean(document.getElementById('liveModalUnlockAll')?.checked);
  const ack = Boolean(document.getElementById('liveModalAckRisk')?.checked);
  const phrase = String(document.getElementById('liveModalPhraseInput')?.value || '').trim();
  const payload = {
    mode: 'live',
    confirm_phrase: phrase,
    acknowledge_risk: ack,
    live_capital_cap_usd: capVal,
    unlock_all_strategies: unlockAll,
  };
  if (sv.enrolled) {
    payload.totp_code = String(document.getElementById('liveModalTotpInput')?.value || '').trim();
    if (sv.sealed !== false) {
      Object.assign(payload, _buildFactorPayload('liveModal'));
    }
  }
  try {
    const { res, data } = await postJsonApi('/api/execution-mode', payload);
    if (!res.ok || !data.ok) throw new Error(data.error || loc('解锁失败', 'Failed to arm live mode'));
    closeLiveArmModal();
    await refresh();
  } catch (err) {
    setFeedback('liveModalFeedback', false, localizeBackendText(String(err.message || err)));
  }
}

let _predLedgerTab = 'positions';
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
    }, 5000);
  }
}

function clearPredSearch() {
  const inp = document.getElementById('predSearchInput');
  const btn = document.getElementById('predClearSearchBtn');
  if (inp) inp.value = '';
  if (btn) btn.style.display = 'none';
  scanPrediction(false);
}

let _predLabSymbol = 'BTCUSDT';
let _predLabWindows = 240;
let _predBacktestRunning = false;
let _predArbScanning = false;
let _predClobPreview = null;

function setPredLedgerTab(tab) {
  const allowed = ['positions', 'settled', 'autolog', 'calibration', 'arbitrage', 'livegate'];
  _predLedgerTab = allowed.includes(tab) ? tab : 'positions';
  document.querySelectorAll('#predLedgerTabs button').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.tab === _predLedgerTab);
  });
  if (_predictionCache) renderPredictionLedgerPanel(_predictionCache);
}

async function scanPredArbitrage() {
  if (_predArbScanning) return;
  _predArbScanning = true;
  if (_predictionCache) renderPredictionLedgerPanel(_predictionCache);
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
    if (_predictionCache) renderPredictionLedgerPanel(_predictionCache);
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
    if (_predictionCache) renderPredictionLedgerPanel(_predictionCache);
    if (meta) meta.textContent = d.message || loc('已生成 EIP-712 Maker Post-Only 演练单', 'EIP-712 Maker preview generated');
  } catch (err) {
    if (meta) meta.textContent = String(err.message || err);
  }
}

function setPredLabSymbol(sym) {
  _predLabSymbol = String(sym || 'BTCUSDT').toUpperCase();
  if (_predictionCache) renderPredictionLedgerPanel(_predictionCache);
}

function setPredLabWindows(winN) {
  _predLabWindows = Math.max(40, Math.min(600, Number(winN) || 240));
  if (_predictionCache) renderPredictionLedgerPanel(_predictionCache);
}

async function runPredBacktest() {
  if (_predBacktestRunning) return;
  _predBacktestRunning = true;
  if (_predictionCache) renderPredictionLedgerPanel(_predictionCache);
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
    if (_predictionCache) renderPredictionLedgerPanel(_predictionCache);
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
  const allowed = ['crypto_5m15m', 'binance', 'near_60d', 'all'];
  _curPredHorizon = allowed.includes(hor) ? hor : 'crypto_5m15m';
  document.querySelectorAll('#predHorizonSeg button').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.horizon === _curPredHorizon);
  });
  scanPrediction(false);
}

async function loadPredictionOverview() {
  _ensurePredTimers();
  try {
    const res = await fetch('/api/prediction/overview', { cache: 'no-store' });
    const d = await readJsonSafe(res);
    if (res.ok && d && d.ok) {
      _predictionCache = d;
      if (d.config && d.config.prediction_horizon) {
        _curPredHorizon = d.config.prediction_horizon;
        document.querySelectorAll('#predHorizonSeg button').forEach(btn => {
          btn.classList.toggle('active', btn.dataset.horizon === _curPredHorizon);
        });
      }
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
  const limitVal = _curPredHorizon === 'all' ? 50 : (_curPredHorizon === 'near_60d' ? 36 : 24);
  if (btn) btn.disabled = true;
  if (meta) {
    meta.textContent = _curPredHorizon === 'crypto_5m15m'
      ? loc('正在拉取 BTC/ETH/SOL/XRP 5m/15m 盘口与 CLOB L2 深度…', 'Fetching live 5m/15m markets & CLOB L2 depth...')
      : (_curPredHorizon === 'binance'
        ? loc('正在同步币安官方预测市场与 5m/15m 实时盘口…', 'Syncing Binance Prediction & 5m/15m feeds...')
        : loc('正在分页扫描海量预测事件与 CLOB 深度…', 'Scanning active prediction markets...'));
  }
  try {
    const { res, data: d } = await postJsonApi('/api/prediction/scan', {
      use_llm: Boolean(useLlm),
      limit: limitVal,
      horizon: _curPredHorizon,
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

async function placeBestPredBet(marketId, forcedSide) {
  const meta = document.getElementById('predScanMeta');
  try {
    const payload = {};
    if (marketId) payload.market_id = marketId;
    if (forcedSide) payload.side = forcedSide;
    const { res, data: d } = await postJsonApi('/api/prediction/paper-bet', payload);
    if (!res.ok || !d.ok) throw new Error(d.error || d.reason || 'Bet failed');
    await loadPredictionOverview();
    if (meta) {
      const pos = d.position || {};
      meta.textContent = loc(
        `已完成模拟建仓：${pos.side || ''} @ ${((pos.entry_prob || 0) * 100).toFixed(1)}¢ · ${fmtUsd(pos.stake_usd || 0)}`,
        `Paper bet filled: ${pos.side || ''} @ ${((pos.entry_prob || 0) * 100).toFixed(1)}c · ${fmtUsd(pos.stake_usd || 0)}`
      );
    }
  } catch (err) {
    if (meta) meta.textContent = String(err.message || err);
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
  const raw = String(_curLang === 'en' ? (jv.summary_en || '') : (jv.summary_cn || '')).trim();
  if (_curLang === 'en') {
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

function _renderCryptoArenaCards(rows) {
  let html = '<div class="pred-arena-grid">';
  for (const r of rows) {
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
        return `<span class="pred-verdict-chip ${isUp ? 'go-up' : 'go-dn'}" title="${escapeHtml(quantTip)}">★ ${dirTxt} · ${fmtUsd(stakeSug)}</span>`;
      }
      const jTip = jv ? `${_curLang === 'en' ? (jv.summary_en || '') : (jv.summary_cn || '')} | ${quantTip}` : quantTip;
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
          <span>▲ ${loc('买涨 UP', 'BUY UP')}${act === 'BET_YES' ? `<span class="pred-side-sub">★</span>` : ''}</span>
          <span class="pred-side-right"><span class="pred-side-px">${askUp.toFixed(1)}¢</span><span class="pred-side-mult">${multUp > 0 ? `${multUp.toFixed(1)}×` : ''}</span></span>
        </button>
        <button type="button" class="pred-side-btn down ${act === 'BET_NO' ? 'recommended' : ''}" onclick="placeBestPredBet('${escapeHtml(r.market_id)}','NO')">
          <span>▼ ${loc('买跌 DOWN', 'BUY DOWN')}${act === 'BET_NO' ? `<span class="pred-side-sub">★</span>` : ''}</span>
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
    const qTitle = _curLang === 'en' ? r.question : toLocaleZh(r.question_zh || r.question);
    const qSub = _curLang === 'en'
      ? (isShort ? `${r.category || ''} · ${r.seconds_to_expiry || 0}s left` : `${r.category || ''} · ${r.days_to_expiry}d left`)
      : toLocaleZh(r.summary_zh || `${r.category || ''} · 距结算 ${r.days_to_expiry} 天`);
    const origLine = _curLang === 'en' ? '' : `<div class="pred-q-en">${escapeHtml(r.question || '')}</div>`;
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

function renderPredictionLedgerPanel(d) {
  const lg = d.ledger || {};
  const auto = d.auto_status || {};
  const pPos = lg.positions || [];
  const pSettled = (lg.settled || []).slice().reverse();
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
      posBox.innerHTML = `<div class="empty">${loc('当前无活跃预测持仓：点击上方卡片「买 UP / 买 DOWN」或开启顶部 7×24 自治引擎自动捕捉 5m/15m 机会。', 'No active prediction positions.')}</div>`;
      return;
    }
    let lh = `<div class="table-box"><table class="pred-macro-table">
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
      lh += `<tr>
        <td class="pred-q-cell">
          <div class="pred-q-zh pred-q-row">${coinIco}<span>${escapeHtml(_cleanPredTitle(p.question || p.market_id))}</span></div>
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
    posBox.innerHTML = lh;
    posBox.classList.remove('empty');
    return;
  }

  if (_predLedgerTab === 'settled') {
    if (pSettled.length === 0) {
      posBox.innerHTML = `<div class="empty">${loc('暂无已结算或提前平仓记录，5m/15m 到期后会自动按币安收盘价结算并记录 Brier 校准分。', 'No settled bets yet.')}</div>`;
      return;
    }
    let sh = `<div class="table-box"><table class="pred-macro-table">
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
      sh += `<tr>
        <td class="pred-q-cell">
          <div class="pred-q-zh pred-q-row">${sCoinIco}<span>${escapeHtml(_cleanPredTitle(s.question || s.market_id))}</span></div>
          ${s.exit_reason ? `<div class="pred-q-en">${escapeHtml(s.exit_reason)}</div>` : ''}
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
    posBox.innerHTML = sh;
    posBox.classList.remove('empty');
    return;
  }

  if (_predLedgerTab === 'calibration') {
    posBox.innerHTML = _renderPredictionCalibrationLab(d);
    posBox.classList.remove('empty');
    return;
  }
  if (_predLedgerTab === 'arbitrage') {
    posBox.innerHTML = _renderPredictionArbRadar(d);
    posBox.classList.remove('empty');
    return;
  }
  if (_predLedgerTab === 'livegate') {
    posBox.innerHTML = _renderPredictionLiveGatePanel(d);
    posBox.classList.remove('empty');
    return;
  }

  // 7×24 自治引擎日志 Tab
  if (pLogs.length === 0) {
    posBox.innerHTML = `<div class="empty">${loc('暂无自治引擎动作记录：点击顶部「开启 7×24 自动交易」后，每轮建仓、盘中止盈、尾盘保护与到期结算都会实时记录于此。', 'No auto-pilot events yet.')}</div>`;
    return;
  }
  let logHtml = '<div class="pred-auto-log">';
  for (const ev of pLogs) {
    const k = String(ev.kind || 'SCAN');
    const kCls = k === 'ENTRY' ? 'pill-info' : (k === 'EARLY_TP' || k === 'SETTLE' ? 'pill-gain' : (k === 'EARLY_SL' ? 'pill-warn' : (k === 'HALT' || k === 'ERROR' ? 'pill-loss' : 'pill-mute')));
    logHtml += `<div class="pred-log-item">
      <span class="pred-log-ts">${fmtBjTime(ev.ts_utc)}</span>
      <span class="pill ${kCls}" style="font-size:10px;padding:1px 6px;">${escapeHtml(k)}</span>
      <span style="color:var(--ink);">${escapeHtml(ev.message || '')}</span>
    </div>`;
  }
  logHtml += '</div>';
  posBox.innerHTML = logHtml;
  posBox.classList.remove('empty');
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
    html += `<div class="table-box"><table class="pred-macro-table">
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
          <span class="pill ${c.passed ? 'pill-gain' : 'pill-warn'}" style="font-size:10.5px;">${c.passed ? loc('✓ 已达标', '✓ Passed') : loc('待达标', 'Pending')}</span>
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

function renderPredictionOverview(d) {
  const cfg = d.config || {};
  const scan = d.scan || null;
  const lg = d.ledger || {};
  const auto = d.auto_status || {};
  if (d.clob_preview && !_predClobPreview) {
    _predClobPreview = d.clob_preview;
  }
  const stratProf = String(cfg.prediction_strategy_profile || 'sniper_85');
  document.querySelectorAll('#predStrategySeg button[data-prof]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.prof === stratProf);
  });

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
    const ivLoop = Number(auto.interval_sec || 6);
    const cdMin = Math.floor(Number(sg.cooldown_remaining_sec || 0) / 60);
    const cdSec = Number(sg.cooldown_remaining_sec || 0) % 60;
    autoText.textContent = isHalted
      ? loc('单日熔断已保护', 'Daily Loss Halted')
      : (inCooldown
        ? loc(`Hawkes 冷静保护 · 剩 ${String(cdMin).padStart(2, '0')}:${String(cdSec).padStart(2, '0')}`, `Hawkes Cooldown · ${String(cdMin).padStart(2, '0')}:${String(cdSec).padStart(2, '0')}`)
        : (isAutoOn
          ? loc(`7×24 自治运行中 · 每${ivLoop}s巡检`, `Auto-Pilot · Every ${ivLoop}s`)
          : loc('7×24 自治待命中', 'Auto-Pilot Standby')));
    autoText.title = isAutoOn
      ? loc(`后台守护线程每隔 ${ivLoop} 秒自动扫描 5m/15m 盘口、执行开平仓与到期结算（非倒计时）`, `Background daemon scans 5m/15m orderbooks every ${ivLoop}s for entries, early exits & settlements`)
      : '';
  }
  if (autoBtn) {
    autoBtn.textContent = isAutoOn ? loc('暂停自治', 'Pause') : loc('开启 7×24 自动交易', 'Enable Auto-Pilot');
  }
  if (autoSum) {
    autoSum.textContent = auto.last_error
      ? `${loc('异常：', 'Notice: ')}${localizeBackendText(auto.last_error)}`
      : (auto.last_summary
        ? localizeBackendText(auto.last_summary)
        : loc('预测自治引擎待命中：开启后自动扣滑点建仓、盘中提前止盈并到期自动结算。', 'Auto-pilot ready: enters on slippage-adjusted Edge, manages early take-profit & expiry settlement.'));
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
  document.getElementById('predEquityVal').textContent = fmtUsd(eq);
  document.getElementById('predCashFoot').innerHTML = loc(
    `可用 ${fmtUsd(lg.cash_usd ?? 1000)} · 浮盈 <b class="${upnlTotal >= 0 ? 'gain' : 'loss'}">${fmtSignedUsd(upnlTotal)}</b> · 已结 <b class="${Number(lg.realized_pnl_usd || 0) >= 0 ? 'gain' : 'loss'}">${fmtSignedUsd(lg.realized_pnl_usd || 0)}</b>`,
    `Cash ${fmtUsd(lg.cash_usd ?? 1000)} · uPnL <b class="${upnlTotal >= 0 ? 'gain' : 'loss'}">${fmtSignedUsd(upnlTotal)}</b> · Realized <b class="${Number(lg.realized_pnl_usd || 0) >= 0 ? 'gain' : 'loss'}">${fmtSignedUsd(lg.realized_pnl_usd || 0)}</b>`
  );

  const brier = lg.brier_score;
  const brierCount = Number(lg.brier_resolved_count ?? lg.resolved_count ?? 0);
  document.getElementById('predBrierVal').textContent = typeof brier === 'number' ? brier.toFixed(4) : loc('待结算', 'Pending');
  document.getElementById('predResolvedPill').textContent = `${brierCount} ${loc('笔校准', 'brier')}`;
  if (typeof lg.market_baseline_brier === 'number' && typeof brier === 'number') {
    const beat = brier < lg.market_baseline_brier;
    document.getElementById('predBrierSub').innerHTML = loc(
      `市场基线 ${lg.market_baseline_brier.toFixed(4)} · <b class="${beat ? 'gain' : 'loss'}">${beat ? '领先市场 ✓' : '待优化'}</b>`,
      `Mkt Base ${lg.market_baseline_brier.toFixed(4)} · <b class="${beat ? 'gain' : 'loss'}">${beat ? 'Beating Market' : 'Lagging'}</b>`
    );
  } else {
    document.getElementById('predBrierSub').textContent = loc('Brier < 0.20 即优于随机，越低越精准', 'Lower Brier = sharper probability calibration');
  }

  const clobCount = Number((scan && scan.clob_l2_count) || 0);
  document.getElementById('predEdgeCount').textContent = String((scan && scan.actionable_count) || 0);
  document.getElementById('predMinEdgePill').textContent = `Edge >= ${Number((scan && scan.min_edge_pct) || cfg.prediction_min_edge_pct || 6).toFixed(1)}%`;
  document.getElementById('predKellyFoot').textContent = loc(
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
  document.getElementById('predLiveFoot').innerHTML = loc(
    `今日 <b class="${dailyPnl >= 0 ? 'gain' : 'loss'}">${fmtSignedUsd(dailyPnl)}</b> · 熔断 -${Number(cfg.prediction_daily_loss_cap_pct || 15).toFixed(0)}% · 上限 $50/笔`,
    `Today <b class="${dailyPnl >= 0 ? 'gain' : 'loss'}">${fmtSignedUsd(dailyPnl)}</b> · Cap -${Number(cfg.prediction_daily_loss_cap_pct || 15).toFixed(0)}% · Max $50`
  );

  // 3) 盘口主区：双形态渲染（5m/15m 加密涨跌 -> 2列高清竞技场卡片；宏观 -> 宽比例机构事件表）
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

  if (scan && Array.isArray(scan.rows) && scan.rows.length > 0) {
    const settledNote = (Array.isArray(scan.auto_settled) && scan.auto_settled.length > 0)
      ? loc(` · 已自动结算 ${scan.auto_settled.length} 笔`, ` · Settled ${scan.auto_settled.length}`)
      : '';
    if (meta) {
      const fullTime = fmtBjTime(scan.generated_utc);
      const shortTime = String(fullTime || '').replace(/^\d{4}-\d{2}-\d{2}\s+/, '').replace(/\s*北京$/, '');
      meta.textContent = `${shortTime || fullTime} · ${scan.total_scanned} ${loc('场', 'mkts')}${settledNote}`;
      meta.title = `${loc('最后更新 ', 'Updated ')}${fullTime}`;
    }
    if (badge) badge.textContent = `${scan.actionable_count || 0} Edge`;

    let bannerHtml = '';
    if (scan.binance_status && scan.binance_status.message) {
      const bnOk = Boolean(scan.binance_status.ok);
      bannerHtml = `<div style="margin:10px 14px 0;padding:9px 12px;border-radius:6px;font-size:12px;border:1px solid ${bnOk ? 'var(--gain-bd)' : 'var(--warn-bd)'};background:${bnOk ? 'var(--gain-bg)' : 'var(--warn-bg)'};color:${bnOk ? 'var(--gain)' : 'var(--warn)'};">${escapeHtml(scan.binance_status.message)}</div>`;
    }

    const shortRows = scan.rows.filter(r => Boolean(r.is_crypto_short));
    const useArenaCards = (scan.horizon === 'crypto_5m15m') || (shortRows.length > 0 && shortRows.length === scan.rows.length);

    if (useArenaCards) {
      if (matTitle) matTitle.textContent = loc('5m / 15m 加密涨跌实时盘口', '5m / 15m Crypto Up/Down Arena');
      if (matSub) matSub.textContent = loc('绿买涨 / 红买跌 · 进度条圆点为 AI 预测看涨概率 · 悬停可查波动率与滑点明细', 'Green = UP / Red = DOWN · Dot marks AI forecast · Hover card for vol & slippage');
      box.innerHTML = bannerHtml + _renderCryptoArenaCards(scan.rows);
    } else {
      if (matTitle) matTitle.textContent = loc('宏观与全市场预测校准矩阵', 'Active Prediction Calibration Matrix');
      if (matSub) matSub.textContent = loc('宽屏可读布局 · 点击「论据」展开多空盲测分析与 CLOB 真实深度滑点', 'Click Thesis to inspect blind pro/con arguments and CLOB L2 depth');
      box.innerHTML = bannerHtml + _renderMacroMatrixTable(scan.rows);
    }
    box.classList.remove('empty');
  }

  // 4) 底部三 Tab 账本与自治日志
  renderPredictionLedgerPanel(d);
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
}

function applyTradfiRealtimeMtm(payload) {
  if (!payload || !payload.mtm) return;
  const mtm = payload.mtm;
  _updateRealtimeBadge('tradfi', payload.feed_status || null);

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

function _formatTopbarSyncText(isoStr) {
  const dt = new Date(isoStr);
  if (Number.isNaN(dt.getTime())) {
    return `${loc('最后同步：', 'Synced: ')}${fmtBjTime(isoStr)}`;
  }
  const pad = n => String(n).padStart(2, '0');
  const bj = new Date(dt.getTime() + 8 * 3600 * 1000);
  const bjFull = `${bj.getUTCFullYear()}-${pad(bj.getUTCMonth() + 1)}-${pad(bj.getUTCDate())} ${pad(bj.getUTCHours())}:${pad(bj.getUTCMinutes())}:${pad(bj.getUTCSeconds())}`;
  const utcHms = `${pad(dt.getUTCHours())}:${pad(dt.getUTCMinutes())}:${pad(dt.getUTCSeconds())}`;
  return loc(`最后同步：${bjFull} 北京 · ${utcHms} UTC`, `Synced: ${bjFull} CST · ${utcHms} UTC`);
}

async function pollRealtimeMtm() {
  if (_mtmInFlight) return;
  if (typeof document !== 'undefined' && document.hidden) return;
  const domain = _activeDomain === 'crypto' ? 'crypto' : 'tradfi';
  const venue = _activeVenueId || (_lastData && _lastData.system && _lastData.system.venue) || _selectedVenue || 'binance';
  const pool = _curCryptoPool || 'crypto_major';
  _mtmInFlight = true;
  try {
    const url = `/api/realtime/mtm?domain=${encodeURIComponent(domain)}&venue=${encodeURIComponent(venue)}&pool=${encodeURIComponent(pool)}`;
    const res = await fetch(url, { cache: 'no-store' });
    if (!res.ok) return;
    const data = await readJsonSafe(res);
    if (!data || !data.ok) return;
    if (data.domain === 'crypto') {
      applyCryptoRealtimeMtm(data);
    } else {
      applyTradfiRealtimeMtm(data);
    }
    if (data.server_utc) {
      const stamp = document.getElementById('updatedAt');
      if (stamp) {
        const paused = Boolean(_lastData && _lastData.status && _lastData.status.safe_paused);
        stamp.textContent = _formatTopbarSyncText(data.server_utc) + (paused ? loc(' · 连续异常已暂停', ' · Safe-Paused') : '');
      }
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

initTheme();
initUiMode();
initLanguage();
refresh();
loadLabOverview();
resetPollTimer(5);
startRealtimeMtmLoop();
