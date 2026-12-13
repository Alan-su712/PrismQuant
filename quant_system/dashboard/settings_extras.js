/* PrismQuant Dashboard — Agent Hub, Developer 56-Param Studio, Latency Probe, GitHub Updates & Settings Search */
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
  if (kpiAgents) kpiAgents.textContent = String(clients.length || 10);
  if (kpiAgentsSub) kpiAgentsSub.textContent = loc(`本机已检出 ${detectedClients} 端 · STDIO MCP`, `${detectedClients} detected locally · MCP`);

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
      pqSetHtml(propBox, `<div class="empty">${escapeHtml(loc('暂无 Agent 提交的待审批交易提案。', 'No pending trade proposals submitted by LLM Agents yet.'))}</div>`);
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
    const det = cur.detected_on_path ? loc('本机已探测到', 'Detected locally') : loc('手动复制或一键导出接入', 'Copy or export config');
    const pathPart = cur.config_path_hint ? ` · ${loc('目标路径', 'Target')}: ${cur.config_path_hint}` : '';
    metaEl.textContent = `${cur.label} (${cur.badge}) · ${cur.filename}${pathPart} · ${det}`;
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

async function _unwrapPostJson(url, payload, timeoutMs) {
  const out = await postJsonApi(url, payload, timeoutMs);
  const res = out && out.res;
  const data = (out && out.data && typeof out.data === 'object') ? out.data : {};
  if ((res && !res.ok) || data.ok === false) {
    throw new Error(data.error || data.message || (res ? `HTTP ${res.status}` : 'Request failed'));
  }
  return data;
}

async function exportSelectedAgentConfig() {
  await exportAgentSkillPack(_selectedAgentClientId || 'all');
}

async function exportAgentSkillPack(clientId) {
  const allowPw = !!document.getElementById('ahAllowPaperWrite')?.checked;
  try {
    const data = await _unwrapPostJson('/api/agent-hub/export-skill', { client: clientId, allow_paper_write: allowPw });
    setFeedback('ahExportFeedback', true, loc(
      `已导出 ${(data.files || []).length} 个配置文件与 SKILL.md 至：${data.output_dir || '.prismquant/agents'}`,
      `Exported ${(data.files || []).length} config files & SKILL.md to: ${data.output_dir || '.prismquant/agents'}`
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
    const data = await _unwrapPostJson('/api/agent-hub/invoke-tool', { tool, arguments: parsedArgs });
    if (outEl) outEl.textContent = JSON.stringify(data.result, null, 2);
    loadAgentHubOverview(true);
  } catch (err) {
    if (outEl) outEl.textContent = 'Error: ' + err.message;
  }
}

async function decideAgentProposal(proposalId, approve) {
  try {
    await _unwrapPostJson('/api/agent-hub/proposals/decide', {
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
    await _unwrapPostJson('/api/harness/plugins/toggle', { plugin_id: pluginId, enabled: !!enabled });
    loadAgentHubOverview(true);
  } catch (err) {
    setFeedback('ahScaffFeedback', false, loc('切换插件状态失败：', 'Toggle plugin failed: ') + err.message);
  }
}

async function rescanHarnessPlugins() {
  try {
    const data = await _unwrapPostJson('/api/harness/plugins/rescan', {});
    _agentHubCache = data;
    renderAgentHubOverview(data);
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
    const data = await _unwrapPostJson('/api/harness/plugins/scaffold', { name, kind, description });
    if (data.overview) {
      _agentHubCache = data.overview;
      renderAgentHubOverview(data.overview);
    }
    const nameEl = document.getElementById('ahScaffName');
    const descEl = document.getElementById('ahScaffDesc');
    if (nameEl) nameEl.value = '';
    if (descEl) descEl.value = '';
    setFeedback('ahScaffFeedback', true, loc(
      `已生成新开发者插件包并热加载：${data.created_dir}`,
      `Scaffolded & hot-loaded plugin package: ${data.created_dir}`
    ));
  } catch (err) {
    setFeedback('ahScaffFeedback', false, loc('生成插件失败：', 'Scaffold failed: ') + err.message);
  }
}

async function runHardwareComputeBenchmark() {
  const el = document.getElementById('ahBenchOutput');
  const btn = document.getElementById('btnRunHwBench');
  const origTxt = btn ? btn.textContent : '';
  if (btn) {
    btn.disabled = true;
    btn.textContent = loc('压测执行中…', 'Benchmarking…');
  }
  const t0 = performance.now();
  if (el) {
    pqSetHtml(el, `<div class="hw-bench-loading"><span class="dot live"></span><span>${escapeHtml(loc('正在受限算力配额下实跑 3 项量化压测（8,192 路径蒙特卡洛 · 256×16 距离矩阵 · 252×64 RMT 谱去噪）…', 'Running 3 throttled quant benchmarks (Monte Carlo 8192x128 · Pairwise 256x16 · RMT 252x64)…'))}</span></div>`);
  }
  try {
    const data = await _unwrapPostJson('/api/compute/benchmark', {}, 30000);
    const bench = data.benchmark || {};
    const hw = bench.hardware || {};
    const bm = bench.benchmarks || {};
    const mc = bm.monte_carlo_8192x128 || {};
    const pw = bm.pairwise_distance_256x16 || {};
    const rmt = bm.rmt_cov_denoise_252x64 || {};
    const totalMs = Number(mc.elapsed_ms || 0) + Number(pw.elapsed_ms || 0) + Number(rmt.elapsed_ms || 0);
    const wallMs = Math.round(performance.now() - t0);
    const vramFree = hw.vram_free_mb != null ? `${Math.round(Number(hw.vram_free_mb))} MB` : '--';
    const vramTot = hw.vram_total_mb != null ? `${Math.round(Number(hw.vram_total_mb))} MB` : '--';
    const cards = [
      {
        k: loc('3 项核心算子总耗时', 'Total Compute Time'),
        v: `${totalMs.toFixed(1)} ms`,
        s: `${loc('端到端响应', 'Wall RTT')} ${wallMs} ms · ${loc('路由', 'Route')} ${rmt.routing_reason || mc.routing_reason || 'cpu_throttled'}`,
        tone: 'gain',
      },
      {
        k: loc('蒙特卡洛 8,192×128', 'Monte Carlo 8192×128'),
        v: `${Number(mc.elapsed_ms || 0).toFixed(1)} ms`,
        s: `${loc('后端', 'Backend')} ${mc.backend_used || 'numpy'} · P05/P95 ${Number(mc.terminal_p05 || 0).toFixed(2)}~${Number(mc.terminal_p95 || 0).toFixed(2)}`,
        tone: 'info',
      },
      {
        k: loc('RMT 谱去噪 252×64', 'RMT Denoise 252×64'),
        v: `${Number(rmt.elapsed_ms || 0).toFixed(1)} ms`,
        s: `${loc('后端', 'Backend')} ${rmt.backend_used || 'numba'} · ${loc('两两距离', 'Pairwise')} ${Number(pw.elapsed_ms || 0).toFixed(1)} ms`,
        tone: 'info',
      },
      {
        k: loc('受限硬件配额审计', 'Throttled Quota Audit'),
        v: `${hw.allowed_cpu_threads || '-'} / ${hw.cpu_logical_cores || '-'} ${loc('线程', 'Threads')}`,
        s: `${loc('可用显存', 'Free VRAM')} ${vramFree} / ${vramTot} · ${loc('冷却', 'Cooldown')} ${hw.batch_cooldown_ms ?? 15}ms`,
        tone: 'gain',
      },
    ];
    if (el) {
      pqSetHtml(el, `<div class="hw-bench-grid">${cards.map(c => `
        <div class="hw-bench-tile tone-${c.tone}">
          <div class="hw-bench-k">${escapeHtml(c.k)}</div>
          <div class="hw-bench-v">${escapeHtml(c.v)}</div>
          <div class="hw-bench-s">${escapeHtml(c.s)}</div>
        </div>
      `).join('')}</div>`);
    }
  } catch (err) {
    if (el) {
      pqSetHtml(el, `<div class="hw-bench-err">${escapeHtml(loc('硬件压测执行失败：', 'Hardware benchmark failed: ') + err.message)}</div>`);
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = origTxt || loc('实跑受限硬件压测', 'Run Throttled Benchmark');
    }
  }
}

/* ===== 零教条 56 项全参数开发者控制中心 ===== */
let _devParamActiveGroup = 'strategy';
const _DEV_PARAM_GROUPS = [
  { id: 'strategy', zh: '策略与 CTA', en: 'Strategy & CTA', field: 'strategy_overrides' },
  { id: 'risk', zh: '风控与槽位', en: 'Risk & Slots', field: 'risk_overrides' },
  { id: 'alpha_x', zh: 'Alpha-X 合约', en: 'Alpha-X Perps', field: 'alpha_x_overrides' },
  { id: 'hardware', zh: 'CPU/GPU 硬件', en: 'CPU/GPU Compute', field: 'hardware_overrides' },
  { id: 'network', zh: 'WS 心跳网络', en: 'WS & Network', field: 'network_overrides' },
  { id: 'llm', zh: 'LLM大模型', en: 'LLM', field: null },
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
    const data = await _unwrapPostJson('/api/settings', { config: patch });
    if (data && data.settings) populateSettingsDrawer(data.settings);
    const warns = (data && data.settings && data.settings.param_soft_warnings) || [];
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
    const data = await _unwrapPostJson('/api/settings', { reset_param_group: grp, config: {} });
    if (data && data.settings) populateSettingsDrawer(data.settings);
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
    const data = await _unwrapPostJson('/api/cloud/net-bench', { samples: 2 });
    const venues = data.venues || {};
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
    const data = await _unwrapPostJson('/api/cloud/config', {
      enabled,
      url,
      region,
      secret,
      generate_secret: Boolean(generateSecret),
    });
    if (secretEl) secretEl.value = '';
    if (data.settings) populateSettingsDrawer(data.settings);
    const wrap = document.getElementById('cldDeploySnippetWrap');
    const pre = document.getElementById('cldDeploySnippetPre');
    if (data.deploy_snippet && wrap && pre) {
      wrap.style.display = 'block';
      pre.textContent = data.deploy_snippet;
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
    const data = await _unwrapPostJson(`/api/cloud/${action}`, { url });
    setFeedback('cldFeedback', true, loc(
      `云端指令 [${action}] 执行成功 · RTT ${data.rtt_ms ?? '-'} ms · HTTP ${data.status_code ?? 200}`,
      `Cloud [${action}] succeeded · RTT ${data.rtt_ms ?? '-'} ms · HTTP ${data.status_code ?? 200}`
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

/* ==================== 自定义 / 第三方 .py 策略插件管理（工作台 + 6 关毛玻璃进度弹窗 + 源码查看器） ==================== */
let _csLastPayload = null;
let _csAuditTimer = null;
let _csAuditRunning = false;
let _csAuditLastUpload = { filename: '', code: '' };
let _csViewerState = { data: null, tab: 'source' };

const _CS_DEFAULT_STEPS = [
  { key: 'size_syntax', title_cn: '1. 文件体积与 Python 语法解析', title_en: '1. File Size & Python Syntax Parse' },
  { key: 'import_whitelist', title_cn: '2. 纯数学库导入白名单校验', title_en: '2. Pure-Math Import Whitelist' },
  { key: 'sandbox_escape', title_cn: '3. 沙箱逃逸与危险内置调用拦截', title_en: '3. Sandbox Escape & Dangerous Builtins' },
  { key: 'anti_lookahead', title_cn: '4. 防未来函数静态验毒（PIT 门禁）', title_en: '4. Anti-Lookahead Static PitGate' },
  { key: 'entry_contract', title_cn: '5. 入口函数与 STRATEGY_META 契约', title_en: '5. Entrypoint & STRATEGY_META Contract' },
  { key: 'sandbox_load', title_cn: '6. 隔离沙箱试加载与策略库热注册', title_en: '6. Isolated Sandbox Load & Hot Register' },
];

function _customStratSetFb(ok, msg) {
  const el = document.getElementById('customStratFeedback');
  if (!el) return;
  el.textContent = String(msg || '');
  el.className = 'cfg-feedback' + (msg ? (ok ? ' ok' : ' err') : '');
  el.style.display = '';
}

function _getActiveStrategyId() {
  return String(
    (typeof _lastSettingsSnap !== 'undefined' && _lastSettingsSnap?.config?.strategy_mode) ||
    (typeof _lastData !== 'undefined' && (_lastData?.config?.strategy_mode || _lastData?.strategy_mode)) ||
    ''
  ).trim();
}

function _syncCustomStrategyStaticLabels() {
  const dropT = document.getElementById('customStratDropTitle');
  const dropS = document.getElementById('customStratDropSub');
  const clrBtn = document.getElementById('btnCustomStratClear');
  if (dropT) dropT.textContent = loc('点击或直接拖拽 .py 策略文件到此处，立即启动 6 关 AST 安检', 'Drop a .py strategy file here or click to run 6-gate AST audit');
  if (dropS) dropS.textContent = loc('实时毛玻璃百分比进度窗 · 防未来函数 PitGate · 默认模拟盘隔离准入', 'Live frosted-glass progress modal · Anti-lookahead PitGate · Sandboxed Paper Entry');
  if (clrBtn) clrBtn.textContent = loc('清空代码', 'Clear');
  updateCustomStrategyEditorStats();
}

function updateCustomStrategyEditorStats() {
  const codeEl = document.getElementById('customStratCode');
  const metaEl = document.getElementById('customStratEditorMeta');
  if (!codeEl || !metaEl) return;
  const txt = String(codeEl.value || '');
  const lines = txt ? txt.split(/\r?\n/).length : 0;
  let bytes = txt.length;
  try {
    if (typeof Blob !== 'undefined') {
      const sz = Number(new Blob([txt]).size);
      if (Number.isFinite(sz)) bytes = sz;
    }
  } catch (_) {}
  metaEl.textContent = loc(
    `${lines} 行 · ${bytes.toLocaleString()} 字节 · 6 关 AST 安全沙箱护航`,
    `${lines} lines · ${bytes.toLocaleString()} bytes · 6-Gate AST Sandbox`
  );
}

function clearCustomStrategyEditor() {
  const codeEl = document.getElementById('customStratCode');
  if (codeEl) {
    codeEl.value = '';
    codeEl.focus();
  }
  updateCustomStrategyEditorStats();
}

function _copyTextSilent(text, okMsg) {
  const s = String(text || '');
  if (!s) return;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(s).then(() => {
      if (okMsg) _customStratSetFb(true, okMsg);
    }).catch(() => {});
  }
}

function renderCustomStrategiesList(payload) {
  _csLastPayload = payload || {};
  _syncCustomStrategyStaticLabels();
  const box = document.getElementById('customStratListBox');
  const sumBar = document.getElementById('customStratSummaryBar');
  if (!box) return;
  const loaded = Array.isArray(payload?.loaded) ? payload.loaded : [];
  const rejected = Array.isArray(payload?.rejected) ? payload.rejected : [];
  const dirPath = String(payload?.directory || 'runtime/user_strategies');
  const activeId = _getActiveStrategyId();

  if (sumBar) {
    sumBar.innerHTML =
      `<div class="pq-cs-summary-pills">` +
      `<span class="pill pill-gain">${escapeHtml(loc(`已热注册 ${loaded.length} 个`, `${loaded.length} Loaded`))}</span>` +
      (rejected.length ? `<span class="pill pill-loss">${escapeHtml(loc(`安检拦截 ${rejected.length} 个`, `${rejected.length} Blocked`))}</span>` : '') +
      `</div>` +
      `<button type="button" class="pq-cs-dir-chip" title="${escapeHtml(loc('点击复制本机策略目录路径', 'Click to copy strategy folder path'))}" onclick="_copyTextSilent('${escapeHtml(dirPath.replace(/\\/g, '\\\\'))}', '${escapeHtml(loc('已复制策略目录路径', 'Copied directory path'))}')">` +
      `<span>${escapeHtml(dirPath)}</span>` +
      `</button>`;
  }

  const parts = [];
  if (!loaded.length && !rejected.length) {
    parts.push(
      `<div class="pq-cs-empty">${escapeHtml(loc(
        `当前尚未导入自定义 / 第三方 .py 策略。你可以直接将 .py 文件拖入上方虚线框、点击「上传 .py 策略」或点「在线粘贴代码」编写并实时安检。`,
        `No custom .py strategies imported yet. Drag a .py file into the dropzone above, upload a file, or paste code online to run the 6-gate AST audit.`
      ))}</div>`
    );
  } else {
    loaded.forEach((item) => {
      const sid = String(item.id || '');
      const isRunning = activeId && activeId === sid;
      const syms = Array.isArray(item.universe) ? item.universe.slice(0, 6).join(', ') : '';
      const safeId = escapeHtml(sid).replace(/'/g, '&#39;');
      parts.push(
        `<div class="pq-cs-card${isRunning ? ' is-active' : ''}">` +
        `<div class="pq-cs-card-main">` +
        `<div class="pq-cs-card-title">` +
        `<span>${escapeHtml(item.name || sid)}</span>` +
        `<span class="pill pill-info">${escapeHtml(sid)}</span>` +
        (isRunning
          ? `<span class="pill pill-gain">${escapeHtml(loc('当前运行中', 'Active'))}</span>`
          : `<span class="pill pill-gain">${escapeHtml(loc('AST 6/6 通过', 'AST 6/6 Passed'))}</span>`) +
        `<span class="pill pill-mute">${escapeHtml(item.file || '')}</span>` +
        `</div>` +
        `<div class="pq-cs-card-desc">${escapeHtml(item.summary || loc('已通过 6 关 AST 沙箱与防未来函数安检，默认受模拟盘与 6 层风控保护。', 'Passed 6-gate AST sandbox & anti-lookahead audit under paper + 6-layer risk guard.'))}</div>` +
        `<div class="pq-cs-card-meta">${escapeHtml(loc(
          `默认标的：${syms || '动态'} · 最大槽位 ${item.max_positions || 3} · 单票上限 ${Math.round((item.max_position_pct || 0.4) * 100)}%`,
          `Universe: ${syms || 'Dynamic'} · Slots ${item.max_positions || 3} · Cap ${Math.round((item.max_position_pct || 0.4) * 100)}%`
        ))}</div>` +
        `</div>` +
        `<div class="pq-cs-card-ops">` +
        `<button type="button" class="btn pq-cs-btn-sm" onclick="openCustomStrategyViewer('${safeId}')">${escapeHtml(loc('查看源码 & 体检', 'Inspect'))}</button>` +
        `<button type="button" class="btn btn-ghost pq-cs-btn-sm" onclick="editCustomStrategyInWorkbench('${safeId}')">${escapeHtml(loc('编辑代码', 'Edit'))}</button>` +
        `<button type="button" class="btn ${isRunning ? '' : 'btn-primary'} pq-cs-btn-sm" onclick="activateStrategy('${safeId}')"${isRunning ? ' disabled' : ''}>${escapeHtml(isRunning ? loc('运行中', 'Running') : loc('切换启用', 'Activate'))}</button>` +
        `<button type="button" class="btn btn-danger pq-cs-btn-sm" onclick="deleteCustomStrategyUI('${safeId}')">${escapeHtml(loc('删除', 'Delete'))}</button>` +
        `</div>` +
        `</div>`
      );
    });
    rejected.forEach((rej) => {
      const fname = String(rej.file || 'unknown.py');
      const safeFile = escapeHtml(fname).replace(/'/g, '&#39;');
      const vlist = Array.isArray(rej.violations) ? rej.violations : [];
      const firstMsg = vlist[0] ? `L${vlist[0].line || 1}: ${vlist[0].message || vlist[0].code}` : loc('未通过 AST 校验', 'AST audit failed');
      parts.push(
        `<div class="pq-cs-card is-rejected">` +
        `<div class="pq-cs-card-main">` +
        `<div class="pq-cs-card-title" style="color:var(--loss);">` +
        `<span>${escapeHtml(fname)}</span>` +
        `<span class="pill pill-loss">${escapeHtml(loc(`AST 已拦截 (${vlist.length || 1} 项违规)`, `Blocked (${vlist.length || 1})`))}</span>` +
        `</div>` +
        `<div class="pq-cs-card-desc">${escapeHtml(firstMsg)}</div>` +
        `</div>` +
        `<div class="pq-cs-card-ops">` +
        `<button type="button" class="btn pq-cs-btn-sm" onclick="openCustomStrategyViewer('${safeFile}')">${escapeHtml(loc('查看违规与源码', 'Inspect Error'))}</button>` +
        `<button type="button" class="btn btn-primary pq-cs-btn-sm" onclick="editCustomStrategyInWorkbench('${safeFile}')">${escapeHtml(loc('载入修复', 'Fix in Editor'))}</button>` +
        `</div>` +
        `</div>`
      );
    });
  }
  box.innerHTML = parts.join('');
}

async function loadCustomStrategiesUI() {
  _syncCustomStrategyStaticLabels();
  try {
    const res = await fetch('/api/strategies/custom', { cache: 'no-store' });
    const data = await readJsonSafe(res);
    if (res.ok && data) {
      renderCustomStrategiesList(data);
    }
  } catch (_) {}
}

function toggleCustomStrategyEditor(forceOpen) {
  const wrap = document.getElementById('customStratEditorWrap');
  if (!wrap) return;
  const next = typeof forceOpen === 'boolean' ? forceOpen : (wrap.style.display === 'none' || !wrap.style.display);
  wrap.style.display = next ? 'flex' : 'none';
  _syncCustomStrategyStaticLabels();
  if (next) {
    setTimeout(() => {
      document.getElementById('customStratCode')?.focus();
    }, 60);
  }
}

async function downloadCustomStrategyTemplate() {
  try {
    const res = await fetch('/api/strategies/custom/template', { cache: 'no-store' });
    const data = await readJsonSafe(res);
    if (!res.ok || !data.code) throw new Error(data.error || ('HTTP ' + res.status));
    const blob = new Blob([data.code], { type: 'text/x-python;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = data.filename || 'custom_vol_momentum_demo.py';
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    _customStratSetFb(true, loc('已下载标准策略模板，可修改后直接拖拽或上传导入。', 'Template downloaded. Customize and drop/upload anytime.'));
  } catch (err) {
    _customStratSetFb(false, loc('下载模板失败：', 'Template download failed: ') + err);
  }
}

async function fillCustomStrategyTemplate() {
  try {
    const res = await fetch('/api/strategies/custom/template', { cache: 'no-store' });
    const data = await readJsonSafe(res);
    if (!res.ok || !data.code) throw new Error(data.error || ('HTTP ' + res.status));
    const fnEl = document.getElementById('customStratFilename');
    const codeEl = document.getElementById('customStratCode');
    if (fnEl) fnEl.value = data.filename || 'custom_vol_momentum_demo.py';
    if (codeEl) codeEl.value = data.code;
    toggleCustomStrategyEditor(true);
    updateCustomStrategyEditorStats();
    _customStratSetFb(true, loc('已填入示例模板源码，点击「AST 安检并导入」即可启动 6 关安检弹窗。', 'Template loaded into editor. Click "AST Audit & Import" to run 6-gate audit.'));
  } catch (err) {
    _customStratSetFb(false, loc('读取模板失败：', 'Failed to load template: ') + err);
  }
}

/* ---------- 6 关毛玻璃安检进度 & 结果弹窗 ---------- */
function _renderAuditSteps(stepStates) {
  const listEl = document.getElementById('csAuditStepsList');
  if (!listEl) return;
  listEl.innerHTML = stepStates.map((st, idx) => {
    const status = st.status || 'pending';
    const cls = status === 'passed' ? 'is-passed' : (status === 'failed' ? 'is-failed' : (status === 'running' ? 'is-running' : ''));
    const dot = status === 'passed' ? '✓' : (status === 'failed' ? '✕' : (status === 'running' ? '●' : String(idx + 1)));
    const title = loc(st.title_cn || st.key, st.title_en || st.key);
    const detail = st.detail || (
      status === 'running'
        ? loc('正在深度扫描 AST 语法树与安全规则…', 'Scanning AST syntax tree & security rules...')
        : (status === 'skipped' ? loc('因前序关卡拦截已跳过', 'Skipped due to previous gate failure') : loc('排队等待中', 'Pending'))
    );
    return (
      `<div class="pq-cs-step ${cls}">` +
      `<div class="pq-cs-step-dot">${dot}</div>` +
      `<div class="pq-cs-step-body">` +
      `<div class="pq-cs-step-title">${escapeHtml(title)}</div>` +
      `<div class="pq-cs-step-detail">${escapeHtml(detail)}</div>` +
      `</div>` +
      `</div>`
    );
  }).join('');
}

function _setAuditProgressUI(pct, mode, stateLabel, titleText) {
  const p = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
  const pctEl = document.getElementById('csAuditPct');
  const stEl = document.getElementById('csAuditStateBadge');
  const fillEl = document.getElementById('csAuditProgressFill');
  const titleEl = document.getElementById('csAuditTitle');
  const clsMode = mode === 'pass' ? 'is-pass' : (mode === 'fail' ? 'is-fail' : '');
  if (pctEl) {
    pctEl.textContent = `${p}%`;
    pctEl.className = `pq-cs-pct-num ${clsMode}`;
  }
  if (stEl) {
    stEl.textContent = stateLabel;
    stEl.className = `pq-cs-pct-state ${clsMode}`;
  }
  if (fillEl) {
    fillEl.style.width = `${p}%`;
    fillEl.className = `pq-cs-progress-fill ${clsMode}`;
  }
  if (titleEl && titleText) titleEl.textContent = titleText;
}

function openCustomStrategyAuditModal(filename) {
  if (_csAuditTimer) {
    clearInterval(_csAuditTimer);
    _csAuditTimer = null;
  }
  _csAuditRunning = true;
  const bd = document.getElementById('customStratAuditModalBackdrop');
  const kicker = document.getElementById('csAuditKicker');
  const fileEl = document.getElementById('csAuditFileLabel');
  const resBox = document.getElementById('csAuditResultBox');
  const foot = document.getElementById('csAuditFooter');
  if (kicker) kicker.textContent = loc('AST 安全沙箱 · 6 关实时安检流水线', 'AST SANDBOX · 6-GATE LIVE AUDIT PIPELINE');
  if (fileEl) fileEl.textContent = filename || 'custom_strategy.py';
  if (resBox) {
    resBox.style.display = 'none';
    resBox.innerHTML = '';
    resBox.className = 'pq-cs-result-box';
  }
  if (foot) {
    foot.innerHTML = `<span style="font-size:12px;color:var(--muted);">${escapeHtml(loc('正在沙箱中隔离执行安全与防未来函数校验，请稍候…', 'Executing isolated AST & anti-lookahead checks...'))}</span>`;
  }
  const initSteps = _CS_DEFAULT_STEPS.map((s, i) => ({
    ...s,
    status: i === 0 ? 'running' : 'pending',
    detail: i === 0 ? loc('正在校验文件体积与 Python 语法树…', 'Checking file size & Python AST...') : loc('等待上一关完成', 'Waiting for previous gate'),
  }));
  _renderAuditSteps(initSteps);
  _setAuditProgressUI(12, 'run', loc('安检中', 'AUDITING'), loc('正在执行 6 关安全沙箱与防未来函数安检', 'Running 6-Gate AST & PitGate Audit'));
  if (bd) bd.classList.add('open');

  let stageIdx = 0;
  const pctMarks = [16, 34, 52, 68, 82, 93];
  _csAuditTimer = setInterval(() => {
    if (!_csAuditRunning) return;
    if (stageIdx < _CS_DEFAULT_STEPS.length - 1) {
      stageIdx += 1;
      const curSteps = _CS_DEFAULT_STEPS.map((s, i) => ({
        ...s,
        status: i < stageIdx ? 'passed' : (i === stageIdx ? 'running' : 'pending'),
        detail: i < stageIdx ? loc('静态预检完成，待后端复核', 'Pre-check complete, awaiting backend confirmation') : (i === stageIdx ? loc('正在深度检验中…', 'Inspecting...') : loc('排队等待中', 'Pending')),
      }));
      _renderAuditSteps(curSteps);
      _setAuditProgressUI(pctMarks[stageIdx], 'run', loc('安检中', 'AUDITING'));
    }
  }, 150);
}

function closeCustomStrategyAuditModal() {
  if (_csAuditRunning) return;
  if (_csAuditTimer) {
    clearInterval(_csAuditTimer);
    _csAuditTimer = null;
  }
  document.getElementById('customStratAuditModalBackdrop')?.classList.remove('open');
}

function _finishCustomStrategyAuditModal(ok, payload, fallbackErr) {
  _csAuditRunning = false;
  if (_csAuditTimer) {
    clearInterval(_csAuditTimer);
    _csAuditTimer = null;
  }
  const report = payload?.audit_report || null;
  const serverChecks = Array.isArray(report?.checks) && report.checks.length ? report.checks : null;
  const finalSteps = serverChecks
    ? serverChecks.map((c, idx) => ({
        key: c.key || `step_${idx}`,
        title_cn: `${idx + 1}. ${c.title_cn || c.key}`,
        title_en: `${idx + 1}. ${c.title_en || c.key}`,
        status: c.status || (ok ? 'passed' : 'failed'),
        detail: c.detail || '',
      }))
    : _CS_DEFAULT_STEPS.map((s, idx) => ({
        ...s,
        status: ok ? 'passed' : (idx === 0 ? 'failed' : 'skipped'),
        detail: ok ? loc('已通过安检', 'Passed') : (idx === 0 ? (fallbackErr || loc('请求异常', 'Request failed')) : loc('已跳过', 'Skipped')),
      }));
  _renderAuditSteps(finalSteps);

  const passedCnt = finalSteps.filter((s) => s.status === 'passed').length;
  const totalCnt = Math.max(1, finalSteps.length);
  const finalPct = ok ? 100 : Math.max(15, Math.round((passedCnt / totalCnt) * 100));
  const elapsedMs = report?.elapsed_ms ? `${report.elapsed_ms} ms` : '';

  const resBox = document.getElementById('csAuditResultBox');
  const foot = document.getElementById('csAuditFooter');

  if (ok) {
    const st = payload?.strategy || {};
    const sid = String(st.id || '');
    const safeId = escapeHtml(sid).replace(/'/g, '&#39;');
    const syms = Array.isArray(st.universe) ? st.universe.slice(0, 6).join(', ') : loc('动态', 'Dynamic');
    _setAuditProgressUI(
      100,
      'pass',
      loc(`6/6 通过${elapsedMs ? ' · ' + elapsedMs : ''}`, `6/6 PASSED${elapsedMs ? ' · ' + elapsedMs : ''}`),
      loc(`导入成功：${st.name || payload?.file || ''}`, `Imported: ${st.name || payload?.file || ''}`)
    );
    if (resBox) {
      resBox.className = 'pq-cs-result-box is-pass';
      resBox.style.display = 'block';
      resBox.innerHTML =
        `<div style="font-weight:700;color:var(--gain);">${escapeHtml(loc('✓ 策略已通过全部 6 关 AST 沙箱与防未来函数安检，并已热注册至策略库（默认模拟盘准入）。', '✓ Passed all 6 AST & anti-lookahead gates and hot-registered (paper-first by default).'))}</div>` +
        `<div class="pq-cs-result-grid">` +
        `<div class="pq-cs-result-kv"><div class="pq-cs-result-k">${escapeHtml(loc('策略 ID', 'Strategy ID'))}</div><div class="pq-cs-result-v">${escapeHtml(sid || '--')}</div></div>` +
        `<div class="pq-cs-result-kv"><div class="pq-cs-result-k">${escapeHtml(loc('源文件', 'Source File'))}</div><div class="pq-cs-result-v">${escapeHtml(payload?.file || st.file || '--')}</div></div>` +
        `<div class="pq-cs-result-kv"><div class="pq-cs-result-k">${escapeHtml(loc('标的池', 'Universe'))}</div><div class="pq-cs-result-v">${escapeHtml(syms)}</div></div>` +
        `<div class="pq-cs-result-kv"><div class="pq-cs-result-k">${escapeHtml(loc('槽位 / 单票上限', 'Slots / Cap'))}</div><div class="pq-cs-result-v">${escapeHtml(`${st.max_positions || 3} · ${Math.round((st.max_position_pct || 0.4) * 100)}%`)}</div></div>` +
        `</div>`;
    }
    if (foot) {
      foot.innerHTML =
        `<button type="button" class="btn" onclick="closeCustomStrategyAuditModal(); openCustomStrategyViewer('${safeId}')">${escapeHtml(loc('查看源码与体检报告', 'Inspect Source & Report'))}</button>` +
        `<button type="button" class="btn btn-primary" onclick="closeCustomStrategyAuditModal(); activateStrategy('${safeId}')">${escapeHtml(loc('立即切换模拟盘启用', 'Activate in Paper Now'))}</button>` +
        `<button type="button" class="btn btn-ghost" onclick="closeCustomStrategyAuditModal()">${escapeHtml(loc('完成', 'Done'))}</button>`;
    }
  } else {
    const vlist = Array.isArray(payload?.violations) ? payload.violations : [];
    const errHead = payload?.error || fallbackErr || loc('策略未通过安全与防未来函数安检，已拒绝写入。', 'Strategy blocked by AST sandbox & PitGate.');
    _setAuditProgressUI(
      finalPct,
      'fail',
      loc(`已拦截 (${passedCnt}/${totalCnt})`, `BLOCKED (${passedCnt}/${totalCnt})`),
      loc('安全门禁已拦截本次策略导入', 'Import Blocked by AST Safety Gate')
    );
    if (resBox) {
      resBox.className = 'pq-cs-result-box is-fail';
      resBox.style.display = 'block';
      const vioHtml = vlist.length
        ? `<ul class="pq-cs-vio-list">` +
          vlist.map((v) =>
            `<li class="pq-cs-vio-item"><span class="pq-cs-vio-line">L${escapeHtml(String(v.line || 1))} · ${escapeHtml(String(v.code || 'ERR'))}</span><span>${escapeHtml(String(v.message || ''))}</span></li>`
          ).join('') +
          `</ul>`
        : '';
      resBox.innerHTML =
        `<div style="font-weight:700;color:var(--loss);">✕ ${escapeHtml(errHead)}</div>` +
        vioHtml;
    }
    if (foot) {
      foot.innerHTML =
        `<button type="button" class="btn btn-primary" onclick="reopenFailedStrategyInEditor()">${escapeHtml(loc('载入编辑器修复代码', 'Open in Editor to Fix'))}</button>` +
        `<button type="button" class="btn" onclick="closeCustomStrategyAuditModal()">${escapeHtml(loc('关闭', 'Close'))}</button>`;
    }
  }
}

function reopenFailedStrategyInEditor() {
  closeCustomStrategyAuditModal();
  const fnEl = document.getElementById('customStratFilename');
  const codeEl = document.getElementById('customStratCode');
  if (fnEl && _csAuditLastUpload.filename) fnEl.value = _csAuditLastUpload.filename;
  if (codeEl && _csAuditLastUpload.code) codeEl.value = _csAuditLastUpload.code;
  toggleCustomStrategyEditor(true);
  updateCustomStrategyEditorStats();
}

async function _uploadCustomStrategyPayload(filename, code) {
  const cleanFile = String(filename || 'my_custom_strategy.py').trim() || 'my_custom_strategy.py';
  _csAuditLastUpload = { filename: cleanFile, code: String(code || '') };
  openCustomStrategyAuditModal(cleanFile);
  _customStratSetFb(true, loc('正在执行 6 关 AST 安全沙箱与防未来函数安检…', 'Running 6-gate AST sandbox & anti-lookahead audit...'));
  const tStart = performance.now();
  try {
    const { res, data } = await postJsonApi('/api/strategies/custom/upload', { filename: cleanFile, code });
    // 保证至少 420ms 可视化步骤反馈，避免进度窗一闪而过
    const waitMs = Math.max(0, 420 - (performance.now() - tStart));
    if (waitMs > 0) await new Promise((r) => setTimeout(r, waitMs));
    if (!res.ok || !data?.ok) {
      const vlist = Array.isArray(data?.violations) ? data.violations : [];
      const detail = vlist.slice(0, 3).map((v) => `L${v.line || 1}: ${v.message || v.code}`).join(' | ');
      _finishCustomStrategyAuditModal(false, data, detail);
      _customStratSetFb(false, (data?.error || loc('导入被拒绝', 'Import rejected')) + (detail ? ' — ' + detail : ''));
      return false;
    }
    renderCustomStrategiesList(data.custom || {});
    _finishCustomStrategyAuditModal(true, data, '');
    _customStratSetFb(
      true,
      loc(
        `导入成功！策略「${data.strategy?.name || data.file}」已通过 6 关 AST 安检并热注册进策略库。`,
        `Imported "${data.strategy?.name || data.file}". Passed all 6 AST gates and hot-registered.`
      )
    );
    if (typeof loadSettingsIntoDrawer === 'function') await loadSettingsIntoDrawer();
    return true;
  } catch (err) {
    _finishCustomStrategyAuditModal(false, null, String(err));
    _customStratSetFb(false, loc('导入请求失败：', 'Upload request failed: ') + err);
    return false;
  }
}

function handleCustomStrategyFilePick(ev) {
  const input = ev && ev.target;
  const file = input && input.files && input.files[0];
  if (!file) return;
  _ingestCustomStrategyFileObject(file, () => {
    if (input) input.value = '';
  });
}

function _normalizeDroppedStrategyFilename(rawName) {
  let n = String(rawName || '').trim();
  if (!n) return 'custom_strategy.py';
  if (/\.py\.txt$/i.test(n)) {
    n = n.slice(0, -4);
  } else if (/\.pyw$/i.test(n)) {
    n = n.slice(0, -1);
  } else if (!/\.py$/i.test(n)) {
    n = n.replace(/\.txt$/i, '') + '.py';
  }
  return n;
}

function _ingestCustomStrategyFileObject(file, onDone) {
  if (!file) return;
  const rawName = String(file.name || '').trim();
  const lower = rawName.toLowerCase();
  const forbiddenBinRe = /\.(png|jpe?g|gif|webp|bmp|ico|svg|pdf|zip|rar|7z|tar|gz|exe|dll|so|dylib|pyd|whl|mp3|mp4|mov|avi|xlsx?|docx?|pptx?|db|duckdb|sqlite)$/i;
  if (forbiddenBinRe.test(lower)) {
    _customStratSetFb(
      false,
      loc(
        `不支持导入二进制文件「${rawName}」，请拖入 .py Python 策略源码文件。`,
        `Binary file "${rawName}" is not supported. Please drop a .py Python strategy file.`
      )
    );
    if (typeof onDone === 'function') onDone();
    return;
  }
  if (Number(file.size || 0) > 512 * 1024) {
    _customStratSetFb(
      false,
      loc(
        `文件「${rawName || 'unknown'}」体积过大（${Math.round(file.size / 1024)} KB > 256 KB 上限），无法导入。`,
        `File "${rawName || 'unknown'}" is too large (${Math.round(file.size / 1024)} KB > 256 KB limit).`
      )
    );
    if (typeof onDone === 'function') onDone();
    return;
  }
  const cleanName = _normalizeDroppedStrategyFilename(rawName);
  const reader = new FileReader();
  reader.onload = async () => {
    const code = String(reader.result || '');
    if (code.includes('\u0000')) {
      _customStratSetFb(
        false,
        loc(
          `文件「${rawName || cleanName}」包含二进制数据，不是有效的 Python (.py) 文本源码。`,
          `File "${rawName || cleanName}" appears to be binary rather than Python (.py) source text.`
        )
      );
      if (typeof onDone === 'function') onDone();
      return;
    }
    await _uploadCustomStrategyPayload(cleanName, code);
    if (typeof onDone === 'function') onDone();
  };
  reader.onerror = () => {
    _customStratSetFb(
      false,
      loc(
        `读取本地文件「${rawName || cleanName}」失败（请确认拖入的是文件而非文件夹）。`,
        `Failed to read local file "${rawName || cleanName}" (ensure it is a file, not a folder).`
      )
    );
    if (typeof onDone === 'function') onDone();
  };
  reader.readAsText(file, 'utf-8');
}

async function submitCustomStrategyCode() {
  const filename = (document.getElementById('customStratFilename')?.value || 'my_custom_strategy.py').trim();
  const code = document.getElementById('customStratCode')?.value || '';
  if (!code.trim()) {
    _customStratSetFb(false, loc('请先粘贴或填入策略 Python 代码。', 'Please paste or fill Python strategy code first.'));
    return;
  }
  const ok = await _uploadCustomStrategyPayload(filename, code);
  if (ok) toggleCustomStrategyEditor(false);
}

/* ---------- 策略源码 & 6 关体检详情查看弹窗 ---------- */
function closeCustomStrategyViewerModal() {
  document.getElementById('customStratViewerModalBackdrop')?.classList.remove('open');
}

function switchCustomStrategyViewerTab(tab) {
  _csViewerState.tab = tab === 'audit' ? 'audit' : 'source';
  document.querySelectorAll('#csViewerTabs .pq-cs-vtab').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.vtab === _csViewerState.tab);
  });
  _renderCustomStrategyViewerBody();
}

function _renderCustomStrategyViewerBody() {
  const bodyEl = document.getElementById('csViewerBody');
  const d = _csViewerState.data;
  if (!bodyEl || !d) return;
  const report = d.audit_report || {};
  const checks = Array.isArray(report.checks) ? report.checks : [];
  const errLines = new Set();
  checks.forEach((c) => {
    (c.violations || []).forEach((v) => {
      if (v && v.line) errLines.add(Number(v.line));
    });
  });

  if (_csViewerState.tab === 'source') {
    const codeStr = String(d.code || '');
    const lines = codeStr.split(/\r?\n/);
    const rowsHtml = lines.map((line, i) => {
      const ln = i + 1;
      const isErr = errLines.has(ln);
      return `<tr class="pq-cs-code-row${isErr ? ' is-err' : ''}"><td class="pq-cs-code-ln">${ln}</td><td class="pq-cs-code-line">${escapeHtml(line)}</td></tr>`;
    }).join('');
    bodyEl.innerHTML =
      `<div class="pq-cs-code-toolbar">` +
      `<span>${escapeHtml(d.file || '')} · ${lines.length} ${escapeHtml(loc('行', 'lines'))} · ${Number(report.byte_size || 0).toLocaleString()} B · SHA256 ${escapeHtml(String(report.sha256 || '').slice(0, 12))}</span>` +
      `<div style="display:flex;gap:6px;">` +
      `<button type="button" class="btn pq-cs-btn-sm" onclick="copyCustomStrategyViewerCode()">${escapeHtml(loc('复制源码', 'Copy'))}</button>` +
      `<button type="button" class="btn pq-cs-btn-sm" onclick="downloadCustomStrategyViewerCode()">${escapeHtml(loc('下载 .py', 'Download'))}</button>` +
      `</div>` +
      `</div>` +
      `<div class="pq-cs-code-pre"><table class="pq-cs-code-table"><tbody>${rowsHtml}</tbody></table></div>`;
    return;
  }

  const st = d.strategy || null;
  const syms = st && Array.isArray(st.universe) ? st.universe.join(', ') : loc('动态', 'Dynamic');
  const metaHtml = st
    ? `<div class="pq-cs-result-grid" style="margin-bottom:14px;">` +
      `<div class="pq-cs-result-kv"><div class="pq-cs-result-k">${escapeHtml(loc('策略 ID', 'Strategy ID'))}</div><div class="pq-cs-result-v">${escapeHtml(st.id || '--')}</div></div>` +
      `<div class="pq-cs-result-kv"><div class="pq-cs-result-k">${escapeHtml(loc('最大槽位 / 单票上限', 'Slots / Max Cap'))}</div><div class="pq-cs-result-v">${escapeHtml(`${st.max_positions || 3} · ${Math.round((st.max_position_pct || 0.4) * 100)}%`)}</div></div>` +
      `<div class="pq-cs-result-kv"><div class="pq-cs-result-k">${escapeHtml(loc('导入纯数学模块', 'Whitelisted Imports'))}</div><div class="pq-cs-result-v">${escapeHtml((report.imports_used || []).join(', ') || loc('无外部依赖', 'None'))}</div></div>` +
      `<div class="pq-cs-result-kv"><div class="pq-cs-result-k">${escapeHtml(loc('默认标的池', 'Default Universe'))}</div><div class="pq-cs-result-v">${escapeHtml(syms)}</div></div>` +
      `</div>`
    : '';
  const checksHtml = checks.map((c, idx) => {
    const status = c.status || 'pending';
    const cls = status === 'passed' ? 'is-passed' : (status === 'failed' ? 'is-failed' : '');
    const dot = status === 'passed' ? '✓' : (status === 'failed' ? '✕' : String(idx + 1));
    const vios = Array.isArray(c.violations) && c.violations.length
      ? `<ul class="pq-cs-vio-list">` +
        c.violations.map((v) =>
          `<li class="pq-cs-vio-item"><span class="pq-cs-vio-line">L${escapeHtml(String(v.line || 1))} · ${escapeHtml(String(v.code || 'ERR'))}</span><span>${escapeHtml(String(v.message || ''))}</span></li>`
        ).join('') + `</ul>`
      : '';
    return (
      `<div class="pq-cs-step ${cls}" style="margin-bottom:8px;">` +
      `<div class="pq-cs-step-dot">${dot}</div>` +
      `<div class="pq-cs-step-body">` +
      `<div class="pq-cs-step-title">${escapeHtml(`${idx + 1}. ${loc(c.title_cn || c.key, c.title_en || c.key)}`)}</div>` +
      `<div class="pq-cs-step-detail">${escapeHtml(c.detail || '')}</div>` +
      vios +
      `</div>` +
      `</div>`
    );
  }).join('');
  bodyEl.innerHTML = metaHtml + checksHtml;
}

function copyCustomStrategyViewerCode() {
  const code = _csViewerState.data?.code || '';
  if (!code) return;
  _copyTextSilent(code, loc('已复制策略完整源码到剪贴板。', 'Copied strategy source code to clipboard.'));
}

function downloadCustomStrategyViewerCode() {
  const d = _csViewerState.data;
  if (!d || !d.code) return;
  const blob = new Blob([d.code], { type: 'text/x-python;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = d.file || 'custom_strategy.py';
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

async function openCustomStrategyViewer(identifier, initialTab) {
  if (!identifier) return;
  const bd = document.getElementById('customStratViewerModalBackdrop');
  const titleEl = document.getElementById('csViewerTitle');
  const metaEl = document.getElementById('csViewerMetaLine');
  const badgesEl = document.getElementById('csViewerBadges');
  const bodyEl = document.getElementById('csViewerBody');
  const footEl = document.getElementById('csViewerFooter');
  const tabSrcBtn = document.getElementById('csViewerTabSourceBtn');
  const tabAudBtn = document.getElementById('csViewerTabAuditBtn');
  if (tabSrcBtn) tabSrcBtn.textContent = loc('源码预览', 'Source Code');
  if (tabAudBtn) tabAudBtn.textContent = loc('6 关 AST 体检与风控参数', '6-Gate AST Audit & Risk');
  if (titleEl) titleEl.textContent = loc('正在加载策略源码与体检报告…', 'Loading strategy source & audit...');
  if (metaEl) metaEl.textContent = identifier;
  if (badgesEl) badgesEl.innerHTML = '';
  if (bodyEl) bodyEl.innerHTML = `<div class="pq-cs-empty">${escapeHtml(loc('正在从本机策略目录安全读取源码并生成实时 6 关体检明细…', 'Reading local strategy file & building 6-gate audit...'))}</div>`;
  if (footEl) footEl.innerHTML = '';
  if (bd) bd.classList.add('open');

  try {
    const res = await fetch('/api/strategies/custom/source?id=' + encodeURIComponent(identifier), { cache: 'no-store' });
    const data = await readJsonSafe(res);
    if (!res.ok || !data?.ok) {
      throw new Error(data?.error || ('HTTP ' + res.status));
    }
    _csViewerState = { data, tab: initialTab === 'audit' ? 'audit' : 'source' };
    const st = data.strategy || null;
    const sid = st ? String(st.id || '') : '';
    const isRunning = sid && _getActiveStrategyId() === sid;
    const rep = data.audit_report || {};
    if (titleEl) titleEl.textContent = st?.name || data.file || identifier;
    if (metaEl) metaEl.textContent = `${data.path || data.file || ''} · ${loc('更新于', 'Updated')} ${data.updated_utc || '--'}`;
    if (badgesEl) {
      const statusPill = data.status === 'loaded'
        ? (isRunning
          ? `<span class="pill pill-gain">${escapeHtml(loc('当前运行中', 'Active Now'))}</span>`
          : `<span class="pill pill-gain">${escapeHtml(loc(`AST ${rep.passed_count || 6}/${rep.total_count || 6} 通过`, `AST ${rep.passed_count || 6}/${rep.total_count || 6} Passed`))}</span>`)
        : `<span class="pill pill-loss">${escapeHtml(loc('AST 安检未通过', 'AST Audit Failed'))}</span>`;
      badgesEl.innerHTML =
        statusPill +
        (sid ? `<span class="pill pill-info">${escapeHtml(sid)}</span>` : '') +
        `<span class="pill pill-mute">${escapeHtml(data.file || '')}</span>`;
    }
    switchCustomStrategyViewerTab(_csViewerState.tab);

    if (footEl) {
      const safeIdent = escapeHtml(sid || data.file || identifier).replace(/'/g, '&#39;');
      const safeSid = escapeHtml(sid).replace(/'/g, '&#39;');
      footEl.innerHTML =
        `<button type="button" class="btn" onclick="closeCustomStrategyViewerModal(); editCustomStrategyInWorkbench('${safeIdent}')">${escapeHtml(loc('载入编辑器修改并重检', 'Edit & Re-Audit'))}</button>` +
        (sid && !isRunning
          ? `<button type="button" class="btn btn-primary" onclick="closeCustomStrategyViewerModal(); activateStrategy('${safeSid}')">${escapeHtml(loc('切换模拟盘启用', 'Activate in Paper'))}</button>`
          : '') +
        (sid
          ? `<button type="button" class="btn btn-danger" onclick="closeCustomStrategyViewerModal(); deleteCustomStrategyUI('${safeSid}')">${escapeHtml(loc('删除策略', 'Delete'))}</button>`
          : '') +
        `<button type="button" class="btn btn-ghost" onclick="closeCustomStrategyViewerModal()">${escapeHtml(loc('关闭', 'Close'))}</button>`;
    }
  } catch (err) {
    if (titleEl) titleEl.textContent = loc('加载策略失败', 'Failed to load strategy');
    if (bodyEl) bodyEl.innerHTML = `<div class="pq-cs-result-box is-fail" style="display:block;margin:0;">${escapeHtml(String(err))}</div>`;
    if (footEl) footEl.innerHTML = `<button type="button" class="btn" onclick="closeCustomStrategyViewerModal()">${escapeHtml(loc('关闭', 'Close'))}</button>`;
  }
}

async function editCustomStrategyInWorkbench(identifier) {
  if (!identifier) return;
  try {
    const res = await fetch('/api/strategies/custom/source?id=' + encodeURIComponent(identifier), { cache: 'no-store' });
    const data = await readJsonSafe(res);
    if (!res.ok || !data?.ok) throw new Error(data?.error || ('HTTP ' + res.status));
    const fnEl = document.getElementById('customStratFilename');
    const codeEl = document.getElementById('customStratCode');
    if (fnEl) fnEl.value = data.file || 'my_custom_strategy.py';
    if (codeEl) codeEl.value = data.code || '';
    toggleCustomStrategyEditor(true);
    updateCustomStrategyEditorStats();
    document.getElementById('customStratEditorWrap')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    _customStratSetFb(true, loc(`已将「${data.file}」载入编辑器，修改后点击「AST 安检并导入」即可覆盖并重新安检。`, `Loaded "${data.file}" into editor. Click "AST Audit & Import" to re-audit & overwrite.`));
  } catch (err) {
    _customStratSetFb(false, loc('载入策略代码失败：', 'Failed to load strategy code: ') + err);
  }
}

async function reloadCustomStrategiesUI() {
  try {
    const { res, data } = await postJsonApi('/api/strategies/custom/reload', {});
    if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
    renderCustomStrategiesList(data);
    _customStratSetFb(
      true,
      loc(
        `目录扫描完成：已加载 ${data.loaded_count || 0} 个自定义策略，拦截 ${data.rejected_count || 0} 个异常文件。`,
        `Rescan complete: ${data.loaded_count || 0} loaded, ${data.rejected_count || 0} blocked.`
      )
    );
    if (typeof loadSettingsIntoDrawer === 'function') await loadSettingsIntoDrawer();
  } catch (err) {
    _customStratSetFb(false, loc('扫描失败：', 'Rescan failed: ') + err);
  }
}

async function deleteCustomStrategyUI(strategyId) {
  if (!strategyId) return;
  const okConfirm = window.confirm(
    loc(`确认永久删除并热卸载自定义策略「${strategyId}」吗？内置策略不受影响。`, `Permanently delete and unload custom strategy "${strategyId}"? Built-in strategies are untouched.`)
  );
  if (!okConfirm) return;
  try {
    const { res, data } = await postJsonApi('/api/strategies/custom/delete', { strategy_id: strategyId });
    if (!res.ok || !data.ok) throw new Error(data.error || ('HTTP ' + res.status));
    renderCustomStrategiesList(data.custom || {});
    _customStratSetFb(
      true,
      loc(`已卸载并删除自定义策略：${strategyId}`, `Removed custom strategy: ${strategyId}`)
    );
    if (typeof loadSettingsIntoDrawer === 'function') await loadSettingsIntoDrawer();
  } catch (err) {
    _customStratSetFb(false, loc('删除失败：', 'Delete failed: ') + err);
  }
}

// 初始化拖拽上传与编辑器 Tab 缩进体验
(function _bindCustomStrategyWorkbenchEvents() {
  const bind = () => {
    const dz = document.getElementById('customStratDropzone');
    if (dz && !dz.dataset.pqBound) {
      dz.dataset.pqBound = '1';
      dz.addEventListener('dragenter', (e) => {
        e.preventDefault();
        e.stopPropagation();
        dz.classList.add('is-dragover');
      });
      dz.addEventListener('dragover', (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
        dz.classList.add('is-dragover');
      });
      dz.addEventListener('dragleave', (e) => {
        if (!dz.contains(e.relatedTarget)) dz.classList.remove('is-dragover');
      });
      dz.addEventListener('drop', (e) => {
        e.preventDefault();
        e.stopPropagation();
        dz.classList.remove('is-dragover');
        const dt = e.dataTransfer;
        let files = [];
        if (dt && dt.files && dt.files.length) {
          files = Array.from(dt.files);
        } else if (dt && dt.items && dt.items.length) {
          for (const it of Array.from(dt.items)) {
            if (it && it.kind === 'file') {
              const f = it.getAsFile();
              if (f) files.push(f);
            }
          }
        }
        const picked = files.find((f) => /\.py(\.txt)?$/i.test(String(f.name || '').trim())) || files[0];
        if (picked) {
          _ingestCustomStrategyFileObject(picked);
        } else {
          _customStratSetFb(false, loc('未从拖放内容中识别到文件，请点击「上传 .py 策略」选择本地文件。', 'No file detected from drop. Click "Upload .py Strategy" to pick a local file.'));
        }
      });
      dz.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          document.getElementById('customStratFileInput')?.click();
        }
      });
    }
    const ta = document.getElementById('customStratCode');
    if (ta && !ta.dataset.pqBound) {
      ta.dataset.pqBound = '1';
      ta.addEventListener('keydown', (e) => {
        if (e.key === 'Tab') {
          e.preventDefault();
          const s = ta.selectionStart;
          const end = ta.selectionEnd;
          ta.value = ta.value.slice(0, s) + '    ' + ta.value.slice(end);
          ta.selectionStart = ta.selectionEnd = s + 4;
          updateCustomStrategyEditorStats();
        }
      });
    }
    _syncCustomStrategyStaticLabels();
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind);
  else bind();
})();

/* ==================== 设置中心：研究台自动进化与影跑同步（双向实时联动） ==================== */
function _setAutoEvoFb(ok, msg) {
  const el = document.getElementById('setAutoEvoFeedback');
  if (!el) return;
  el.textContent = String(msg || '');
  el.className = 'cfg-feedback' + (msg ? (ok ? ' ok' : ' err') : '');
  el.style.display = '';
}

function _localizeResearchAutoEvoCard() {
  const setTxt = (id, cn, en) => {
    const el = document.getElementById(id);
    if (el) el.textContent = loc(cn, en);
  };
  setTxt('setAutoEvoGroupTitle', '研究台自动进化与影跑同步', 'Research OS Auto-Evolution & Shadow Paper Sync');
  setTxt('setAutoEvoHeadTitle', '事件驱动因子与 CTA 配方自动进化（EDFS 门神护航）', 'Event-Driven Factor & CTA Recipe Evolution (EDFS Guarded)');
  setTxt('btnSetOpenResearchEvo', '前往研究台查看进化战报 →', 'Open Research Dispatcher →');
  setTxt('setAutoEvoEnableLbl', '开启研究台自动策略 / 因子进化巡航', 'Enable Automated Research Evolution Cruise');
  setTxt(
    'setAutoEvoEnableDesc',
    '按事件驱动与不公平算力漏斗自动评估因子并优选 CTA 配方；无新 K 线或无体制换挡时 EDFS 门神自动休眠防过拟合与防空转烧额度。',
    'Event-driven EDFS funnel scheduler that evolves factors and selects CTA recipes; auto-sleeps on static data to prevent overfitting and token waste.'
  );
  setTxt('setAutoEvoIncubLbl', '允许 LLM 大模型自动孵化新因子', 'Allow LLM Automatic Factor Incubation');
  setTxt(
    'setAutoEvoIncubDesc',
    '在 Stage 4 不公平择优中自动生成新候选因子表达式，强制经过 PitGate 防未来函数门禁与跨标的联合体检后方可晋级。',
    'Generates new causal candidate factor expressions in Stage 4 asymmetric selection, strictly gated by PitGate and cross-symbol validation.'
  );
  setTxt('setAutoEvoShadowLbl', '过审配方自动同步至模拟盘影跑', 'Auto-Sync Approved Recipes to Shadow Paper');
  setTxt(
    'setAutoEvoShadowDesc',
    '仅当新配方扛过 20% 硬锁 OOS 盲测与红队审讯时，自动更新隔离模拟盘（pure_math_cta）影跑权重；绝不绕过人工改动实盘下单。',
    'Syncs OOS-verified pure-math CTA weights into the isolated shadow paper ledger only; never bypasses manual approval for live trading.'
  );
}

function _renderResearchAutoEvoSettingsCard(st) {
  _localizeResearchAutoEvoCard();
  const cfg = (st && st.config) || {};
  const edfs = (st && st.edfs) || {};
  const asym = (st && st.asymmetric_evolution) || {};

  const chkAuto = document.getElementById('cfgResearchAutoEnabled');
  const chkInc = document.getElementById('cfgResearchAutoIncubation');
  const chkSh = document.getElementById('cfgResearchAutoShadow');
  if (chkAuto) chkAuto.checked = Boolean(cfg.auto_enabled);
  if (chkInc) chkInc.checked = Boolean(cfg.allow_factor_incubation);
  if (chkSh) chkSh.checked = Boolean(cfg.auto_shadow_sync);

  const badge = document.getElementById('setAutoEvoStatusBadge');
  const meta = document.getElementById('setAutoEvoHeadMeta');
  const autoOn = Boolean(cfg.auto_enabled);
  const edfsState = String(edfs.state || 'SLEEPING').toUpperCase();
  const gen = Number(asym.generation || 0);
  const dailyL1 = Number(edfs.daily_l1_count || 0);
  const maxL1 = Number(edfs.max_daily_l1_trials || 50);
  const cumN = Number(edfs.cumulative_effective_n || 0);

  if (badge) {
    badge.textContent = autoOn
      ? loc(`巡航已开 · Gen #${gen}`, `CRUISE ON · Gen #${gen}`)
      : loc(`巡航已停 · EDFS ${edfsState}`, `CRUISE OFF · EDFS ${edfsState}`);
  }
  if (meta) {
    meta.textContent = loc(
      `EDFS 门神 ${edfsState} · 今日 L1 试验 ${dailyL1}/${maxL1} · 累计分母 N=${cumN.toFixed(1)} · 当前进化代 Gen #${gen} · 仅作用于模拟盘影跑`,
      `EDFS Gate ${edfsState} · Daily L1 ${dailyL1}/${maxL1} · Cumulative N=${cumN.toFixed(1)} · Gen #${gen} · Paper/Shadow Only`
    );
  }
}

async function loadResearchAutoEvolveSettingsUI() {
  _localizeResearchAutoEvoCard();
  try {
    const res = await fetch('/api/research/dispatcher/status', { cache: 'no-store' });
    const data = await readJsonSafe(res);
    if (res.ok && data) {
      _renderResearchAutoEvoSettingsCard(data);
    }
  } catch (_) {}
}

async function toggleResearchAutoEvoSetting(field, enabled) {
  const patch = {};
  patch[field] = Boolean(enabled);
  try {
    const { res, data } = await postJsonApi('/api/research/dispatcher/config', patch);
    if (!res.ok || !data?.ok) {
      throw new Error(data?.error || ('HTTP ' + res.status));
    }
    if (data.status) {
      _renderResearchAutoEvoSettingsCard(data.status);
    }
    if (typeof rosRefreshAiDispatcherStatus === 'function') {
      rosRefreshAiDispatcherStatus();
    }
    const labelMap = {
      auto_enabled: loc('研究台自动进化巡航', 'Research Auto-Evolution Cruise'),
      allow_factor_incubation: loc('LLM 大模型自动孵化新因子', 'LLM Auto Factor Incubation'),
      auto_shadow_sync: loc('过审配方自动同步模拟盘影跑', 'Auto-Sync Approved Recipes to Shadow Paper'),
    };
    _setAutoEvoFb(
      true,
      loc(
        `已${enabled ? '开启' : '关闭'}「${labelMap[field] || field}」，并与研究台中央调度台实时同步。`,
        `${enabled ? 'Enabled' : 'Disabled'} "${labelMap[field] || field}" and synced with Research OS Dispatcher.`
      )
    );
  } catch (err) {
    _setAutoEvoFb(false, loc('同步研究台进化设置失败：', 'Failed to sync Research OS setting: ') + err);
    await loadResearchAutoEvolveSettingsUI();
  }
}

function openResearchDispatcherFromSettings() {
  if (typeof closeSettingsDrawer === 'function') closeSettingsDrawer();
  if (typeof switchDomainTab === 'function') {
    switchDomainTab('research');
  } else {
    document.querySelector('[data-domain="research"]')?.click();
  }
  setTimeout(() => {
    if (typeof rosSetAiDrawerOpen === 'function') rosSetAiDrawerOpen(true);
  }, 180);
}




