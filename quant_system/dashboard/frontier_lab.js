/* PrismQuant Dashboard — V5 Experimental Frontier Lab Cockpit (extracted from app_panels.js) */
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

