/* PrismQuant Dashboard — Trilingual Dictionary & i18n Runtime */
const STRATEGY_NAMES = {
  pure_math_cta: '纯数学 CTA 动量风控引擎（截面选强 × 时序动量 × 协方差收缩 QP × HMM）',
  intraday_pulse: 'PrismPulse-US 美股 20 股秒级微观动量与 VWAP 脉冲短线引擎（1s 盯盘 · 快进快出）',
  broad_quant_50: '机构宽基 50 股分散多因子 1.0（每只约 2% · 单票硬帽 3% · RMT 谱去噪）',
  alpha_stock_swing: '高弹性美股 20 股波段择时（纯数学因果 · 动量择时与风控）',
  core_index: '核心指数 SPY/QQQ 各 50%',
  causal_leader_80_20: '因果龙头 80/20 SPY/QQQ+SHY（前向观察）',
  ml_etf_allocator: 'ML ETF 元配置器（未验收）',
  core_satellite_etf: '核心-卫星机制自适应 ETF（未验收）',
  prior_ml_etf: '先验锚定 31-ETF ML（未验收）',
  etf_dual_momentum: 'ETF双动量（未验收）',
  baa_canary: 'BAA 金丝雀（低回撤，未验收）',
  us_vol_managed_core: '美股波动率管理（未验收）',
  us_industry_momentum: '美股细分行业动量（未验收）',
  intraday: '1分钟日内（未验收）',
};
const STRATEGY_SHORT = {
  pure_math_cta: '纯数学 CTA 引擎',
  intraday_pulse: '1s 美股脉冲短线',
  broad_quant_50: '宽基 50 股分散',
  alpha_stock_swing: '美股波段 1.0',
  core_index: '核心指数',
  causal_leader_80_20: '因果龙头',
};
const EVENT_NAMES = {
  heartbeat: '心跳', loop: '行情循环', llm: 'LLM大模型风险灯', signal: '信号', order: '下单',
  fill: '成交', risk_reject: '风控拦截', rebalance: '月度调仓', error: '异常', crash: '崩溃',
  CLOUD_EXECUTOR_PING: '云端探活', CLOUD_EXECUTOR_PUSH_CONFIG: '云端配置同步',
  CLOUD_EXECUTOR_REMOTE_KILL: '云端远程急停', AGENT_MCP_TOOL_CALL: 'Agent 工具调用',
  API_SCOPE_AUDIT: 'API 权限审计', VAULT_UNSEAL: '金库解封', VAULT_SEAL: '金库封存',
};
let _EN_BUNDLE_DATA = null;
let _EN_BUNDLE_LOADED = false;
let _EN_BUNDLE_PROMISE = null;

function _pqReadEnBundleSync() {
  if (_EN_BUNDLE_DATA) return _EN_BUNDLE_DATA;
  if (typeof require === 'function') {
    try {
      const _fs = require('fs');
      const _path = require('path');
      const _cands = [];
      if (typeof process !== 'undefined' && process.env && process.env.PQ_EN_RULES_PATH) {
        _cands.push(process.env.PQ_EN_RULES_PATH);
      }
      if (typeof __dirname === 'string') {
        _cands.push(_path.join(__dirname, 'locales', 'en_backend_rules.json'));
      }
      if (typeof process !== 'undefined' && typeof process.cwd === 'function') {
        let _dir = process.cwd();
        for (let _i = 0; _i < 5; _i++) {
          _cands.push(_path.join(_dir, 'quant_system', 'dashboard', 'locales', 'en_backend_rules.json'));
          _cands.push(_path.join(_dir, 'locales', 'en_backend_rules.json'));
          const _up = _path.dirname(_dir);
          if (_up === _dir) break;
          _dir = _up;
        }
      }
      for (const _p of _cands) {
        if (_p && _fs.existsSync(_p)) {
          _EN_BUNDLE_DATA = JSON.parse(_fs.readFileSync(_p, 'utf8'));
          _EN_BUNDLE_LOADED = true;
          return _EN_BUNDLE_DATA;
        }
      }
    } catch (_) {}
  }
  return null;
}

function _pqReadLocaleSectionSync(sectionKey) {
  const pack = _pqReadEnBundleSync();
  return (pack && pack[sectionKey] && typeof pack[sectionKey] === 'object') ? pack[sectionKey] : {};
}

const STRATEGY_NAMES_EN = Object.assign({}, _pqReadLocaleSectionSync('strategy_names_en'));
const STRATEGY_SHORT_EN = Object.assign({}, _pqReadLocaleSectionSync('strategy_short_en'));
const EVENT_NAMES_EN = Object.assign({}, _pqReadLocaleSectionSync('event_names_en'));
const VENUE_LABEL_EN = Object.assign({}, _pqReadLocaleSectionSync('venue_label_en'));
const LLM_LABEL_EN = Object.assign({}, _pqReadLocaleSectionSync('llm_label_en'));
const SECRET_LABEL_EN = Object.assign({}, _pqReadLocaleSectionSync('secret_label_en'));
const VENUE_GUIDES_EN = Object.assign({}, _pqReadLocaleSectionSync('venue_guides_en'));
const LLM_GUIDES_EN = Object.assign({}, _pqReadLocaleSectionSync('llm_guides_en'));
let _ZHTW_PHRASES = [];
const _S2T_CHAR_MAP = Object.create(null);
function _pqApplyZhtwPack(pack) {
  if (!pack || typeof pack !== 'object') return;
  if (Array.isArray(pack.zhtw_phrases)) _ZHTW_PHRASES = pack.zhtw_phrases;
  if (typeof pack.s2t_src === 'string' && typeof pack.s2t_dst === 'string') {
    const len = Math.min(pack.s2t_src.length, pack.s2t_dst.length);
    for (let i = 0; i < len; i++) {
      _S2T_CHAR_MAP[pack.s2t_src[i]] = pack.s2t_dst[i];
    }
  }
}
_pqApplyZhtwPack(_pqReadEnBundleSync());
function toZhTW(text) {
  let out = String(text ?? '');
  if (!out) return '';
  for (const [s, tStr] of _ZHTW_PHRASES) {
    if (out.includes(s)) out = out.split(s).join(tStr);
  }
  let res = '';
  for (const ch of out) {
    res += _S2T_CHAR_MAP[ch] || ch;
  }
  return res;
}
const SUPPORTED_LANGS = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'de', 'fr', 'es'];
const _EXTERNAL_LOCALES = { ja: true, ko: true, de: true, fr: true, es: true };
const _LOCALE_PHRASES = {};
const _LOCALE_LOAD_PROMISES = {};

function normalizeLang(lang) {
  const raw = String(lang || '').trim();
  return SUPPORTED_LANGS.includes(raw) ? raw : 'en';
}

function isNonZhLang() {
  return _curLang !== 'zh-CN' && _curLang !== 'zh-TW';
}

function _applyEnBundlePack(pack) {
  if (!pack || typeof pack !== 'object') return false;
  _EN_BUNDLE_DATA = pack;
  _EN_BUNDLE_LOADED = true;
  _pqApplyZhtwPack(pack);
  if (pack.strategy_names_en && typeof pack.strategy_names_en === 'object') Object.assign(STRATEGY_NAMES_EN, pack.strategy_names_en);
  if (pack.strategy_short_en && typeof pack.strategy_short_en === 'object') Object.assign(STRATEGY_SHORT_EN, pack.strategy_short_en);
  if (pack.event_names_en && typeof pack.event_names_en === 'object') Object.assign(EVENT_NAMES_EN, pack.event_names_en);
  if (pack.venue_label_en && typeof pack.venue_label_en === 'object') Object.assign(VENUE_LABEL_EN, pack.venue_label_en);
  if (pack.llm_label_en && typeof pack.llm_label_en === 'object') Object.assign(LLM_LABEL_EN, pack.llm_label_en);
  if (pack.secret_label_en && typeof pack.secret_label_en === 'object') Object.assign(SECRET_LABEL_EN, pack.secret_label_en);
  if (pack.venue_guides_en && typeof pack.venue_guides_en === 'object') {
    Object.assign(VENUE_GUIDES_EN, pack.venue_guides_en);
  }
  if (pack.llm_guides_en && typeof pack.llm_guides_en === 'object') {
    Object.assign(LLM_GUIDES_EN, pack.llm_guides_en);
  }
  if (typeof I18N === 'object' && I18N) {
    if (pack.i18n_en && typeof pack.i18n_en === 'object') {
      Object.assign(I18N.en, pack.i18n_en);
    }
    if (pack.i18n_zh_tw_overrides && typeof pack.i18n_zh_tw_overrides === 'object') {
      Object.assign(I18N['zh-TW'], pack.i18n_zh_tw_overrides);
    }
  }
  if (typeof localizeBackendText === 'function') {
    localizeBackendText._pack = pack;
    localizeBackendText._compiled = null;
  }
  return true;
}

function loadEnBackendRules() {
  if (_EN_BUNDLE_LOADED && _EN_BUNDLE_DATA) return Promise.resolve(true);
  if (_EN_BUNDLE_PROMISE) return _EN_BUNDLE_PROMISE;
  const syncPack = _pqReadEnBundleSync();
  if (syncPack) {
    _applyEnBundlePack(syncPack);
    return Promise.resolve(true);
  }
  if (typeof fetch !== 'function') return Promise.resolve(false);
  _EN_BUNDLE_PROMISE = fetch('/static/locales/en_backend_rules.json', { cache: 'no-store' })
    .then((res) => (res.ok ? res.json() : null))
    .then((pack) => {
      if (pack && typeof pack === 'object') {
        return _applyEnBundlePack(pack);
      }
      _EN_BUNDLE_PROMISE = null;
      return false;
    })
    .catch(() => {
      _EN_BUNDLE_PROMISE = null;
      return false;
    });
  return _EN_BUNDLE_PROMISE;
}

function loadLocalePack(lang) {
  const norm = normalizeLang(lang);
  if (!_EXTERNAL_LOCALES[norm]) return Promise.resolve(true);
  if (I18N[norm] && Object.keys(I18N[norm]).length > 0) return Promise.resolve(true);
  if (_LOCALE_LOAD_PROMISES[norm]) return _LOCALE_LOAD_PROMISES[norm];
  _LOCALE_LOAD_PROMISES[norm] = Promise.all([
    loadEnBackendRules(),
    fetch('/static/locales/' + norm + '.json', { cache: 'no-store' })
      .then((res) => (res.ok ? res.json() : null))
      .catch(() => null),
  ])
    .then(([, pack]) => {
      if (pack && typeof pack === 'object') {
        if (pack.keys && typeof pack.keys === 'object') {
          I18N[norm] = Object.assign({}, I18N.en || {}, pack.keys);
        }
        if (pack.phrases && typeof pack.phrases === 'object') {
          _LOCALE_PHRASES[norm] = pack.phrases;
        }
      }
      return true;
    })
    .catch(() => false);
  return _LOCALE_LOAD_PROMISES[norm];
}

function _translateDynamicPhrase(enText) {
  const s = String(enText ?? '');
  if (!s || !_EXTERNAL_LOCALES[_curLang]) return s;
  const dict = _LOCALE_PHRASES[_curLang];
  if (!dict) return s;
  if (dict[s] !== undefined) return dict[s];
  const trimmed = s.trim();
  if (trimmed && dict[trimmed] !== undefined) {
    return s.replace(trimmed, dict[trimmed]);
  }
  return s;
}

function loc(zhCn, enText) {
  if (_curLang === 'zh-CN') return String(zhCn ?? '');
  if (_curLang === 'zh-TW') return toZhTW(zhCn);
  if (_curLang === 'en') return String(enText ?? '');
  return _translateDynamicPhrase(enText);
}
function localizeBackendText(raw) {
  let s = String(raw ?? '');
  if (!s) return s;
  if (_curLang === 'zh-CN') return s;
  if (_curLang === 'zh-TW') return toZhTW(s);

  let compiled = localizeBackendText._compiled;
  if (!compiled) {
    let pack = localizeBackendText._pack || (typeof _EN_BUNDLE_DATA !== 'undefined' ? _EN_BUNDLE_DATA : null);
    if (!pack && typeof require === 'function') {
      try {
        const _fs = require('fs');
        const _path = require('path');
        const _cands = [];
        if (typeof process !== 'undefined' && process.env && process.env.PQ_EN_RULES_PATH) {
          _cands.push(process.env.PQ_EN_RULES_PATH);
        }
        if (typeof __dirname === 'string') {
          _cands.push(_path.join(__dirname, 'locales', 'en_backend_rules.json'));
        }
        if (typeof process !== 'undefined' && typeof process.cwd === 'function') {
          let _dir = process.cwd();
          for (let _i = 0; _i < 5; _i++) {
            _cands.push(_path.join(_dir, 'quant_system', 'dashboard', 'locales', 'en_backend_rules.json'));
            _cands.push(_path.join(_dir, 'locales', 'en_backend_rules.json'));
            const _up = _path.dirname(_dir);
            if (_up === _dir) break;
            _dir = _up;
          }
        }
        for (const _p of _cands) {
          if (_p && _fs.existsSync(_p)) {
            pack = JSON.parse(_fs.readFileSync(_p, 'utf8'));
            localizeBackendText._pack = pack;
            break;
          }
        }
      } catch (_) {}
    }
    if (pack && Array.isArray(pack.steps)) {
      compiled = pack.steps.map((st) => (st.type === 'regex' || st.type === 'regex_map')
        ? Object.assign({}, st, { re: new RegExp(st.pattern, st.flags || 'g') })
        : st);
      localizeBackendText._compiled = compiled;
    } else {
      if (typeof loadEnBackendRules === 'function' && !localizeBackendText._pending) {
        localizeBackendText._pending = true;
        loadEnBackendRules().then((ok) => {
          localizeBackendText._pending = false;
          if (ok && _curLang !== 'zh-CN' && _curLang !== 'zh-TW' && typeof _refreshAllLocalizedViews === 'function') {
            _refreshAllLocalizedViews();
          }
        });
      }
      return s;
    }
  }

  for (const st of compiled) {
    if (st.type === 'regex') {
      s = s.replace(st.re, st.replacement);
    } else if (st.type === 'regex_map') {
      s = s.replace(st.re, (...args) => {
        const groups = args.slice(1, -2);
        return st.template.replace(/\$(\d+)/g, (_, idxStr) => {
          const idx = Number(idxStr);
          let val = groups[idx - 1] ?? '';
          if (st.trim && st.trim.includes(idx)) val = String(val).trim();
          if (st.recurse && st.recurse.includes(idx)) val = localizeBackendText(val);
          const mp = st.maps && st.maps[String(idx)];
          if (mp) {
            if (Object.prototype.hasOwnProperty.call(mp, val)) {
              val = mp[val];
            } else {
              let matched = false;
              for (const [k, rep] of Object.entries(mp)) {
                if (k.startsWith('prefix:') && String(val).startsWith(k.slice(7))) {
                  val = rep === '__KEEP__' ? val : rep;
                  matched = true;
                  break;
                }
                if (k.startsWith('includes:') && String(val).includes(k.slice(9))) {
                  val = rep === '__KEEP__' ? val : rep;
                  matched = true;
                  break;
                }
              }
              if (!matched && Object.prototype.hasOwnProperty.call(mp, '*')) {
                val = mp['*'];
              }
            }
          }
          return val;
        });
      });
    } else if (st.type === 'dedup_semicolon') {
      if (s.includes('；')) {
        const rawParts = s.split('；').map((x) => x.trim()).filter(Boolean);
        const parts = [];
        const seen = new Set();
        for (const c of rawParts) {
          if (!seen.has(c)) {
            seen.add(c);
            parts.push(c);
          }
        }
        if (parts.length < rawParts.length) s = parts.join('; ');
      }
    } else if (st.type === 'pairs') {
      for (const [zh, en] of st.items) {
        if (s.includes(zh)) s = s.split(zh).join(en);
      }
    }
  }
  return s;
}
const RING_PALETTE = ['#1a5cd6', '#0b7d72', '#6938c7', '#c46b00', '#0284c7', '#4f46e5', '#64748b'];

/* ==================== PrismQuant v0.13.0 自研 PQSelect、多语引擎 & 全页开发者设置中心 ==================== */
let _curLang = 'en';
let _curTz = 'Asia/Shanghai';
let _pollTimer = null;
let _pollSec = 5;
const _pqSelectState = {};

const I18N = {
  'zh-CN': {
    connecting_local: '正在连接本机服务…',
    loading_sysbar: '正在读取系统运行状态…',
    kill_banner_txt: '紧急停止开关已激活：系统已禁止所有开新仓与自动下单。',
    theme_light: '日间', theme_dark: '夜间', btn_settings: '系统设置', btn_resume: '恢复',
    beginner_banner_txt: '当前为<b>新手引导模式</b>：已自动折叠底层调度参数与专家调参项，聚焦账户净值、持仓与风险提醒。',
    btn_open_guide: '打开券商 / LLM大模型接入引导', btn_switch_dev: '切至专业模式',
    sec_paper_account: '模拟盘实时账户', sec_paper_sub: '高弹性美股 20 股波段择时 1.0 · 每 5 秒自动同步',
    kpi_equity: '模拟盘总权益', pill_cap_init: '本金 $10,000', kpi_avail_cash: '可用现金',
    kpi_open_pnl: '模拟盘总浮动盈亏', pill_flat: '空仓', kpi_open_sub_empty: '当前空仓，开盘建仓后实时计算',
    kpi_daily_pnl: '模拟盘当日盈亏', pill_hard_stop: '−8% 硬止损', kpi_rule_default: '双速引擎 · 零融资 · 仅限价单',
    kpi_val_progress: '3 个月模拟验收进度', kpi_val_nums_zero: '日历 0/90 天 · 交易日 0/60 天',
    card_eq_title: '模拟盘权益曲线', card_eq_sub: 'vs SPY 基准 · 悬停节点看明细', pill_pending: '待记录', empty_eq_curve: '等待模拟盘写入每日权益快照…',
    card_race_title: 'CSEvo 三轨平行净值赛马', card_race_sub: 'Track A / B / C 扣滑点与利息后实时净值', pill_syncing: '待同步', empty_csevo_race: '等待平行影子账本数据…',
    card_v45_title: '量化调度与策略健康度', card_v45_sub: 'LLM大模型驱动调度分析 · 市场体检 + 策略运行态 + 风控诊断（100% 只读）', empty_v45: '等待模拟盘或调度中心写入策略健康度快照…',
    btn_refresh_manifold: '刷新体检',
    card_pos_title: '模拟盘当前持仓与挂单', card_pos_sub: '仅限价单 · 移动止盈 / 跌破即撤', pill_pos_zero: '0 持仓',
    card_sig_title: 'LLM大模型风险灯与股票池信号', card_sig_sub: '按综合量化评分从高到低排序 · 上下滚动查看全部标的', pill_eval: '待评估', empty_signals: '等待策略运行数据…',
    sec_radar_title: '实盘持仓风控雷达', pill_radar_readonly: '100% 只读 · 零下单 · 零融资', radar_not_scanned: '尚未扫描', btn_refresh_radar: '立即刷新雷达（$0）',
    empty_radar: '尚未生成实盘持仓风控快照：可点击右上角「立即刷新雷达」或在终端运行 `prismquant risk-radar`。',
    sec_research_title: '前向观察清单与期权链沉淀', sec_research_sub: 'H19 四柱学术因子 · 嘉信免费 OPRA 期权曲面',
    card_h19_title: 'H19 四柱月度选股清单', tab_h19_held: '我的持仓', empty_h19: '尚未生成观察清单：可在终端运行 `prismquant h19-watchlist` 生成。',
    card_opt_title: 'OPRA 期权链快照沉淀', card_opt_sub: '近月 vs 远月隐含波动率（期限比 > 1.0 代表短期恐慌倒挂）', opt_zero_days: '0 天', empty_opt: '尚未采集期权链快照：可在终端运行 `prismquant collect-options` 采集。',
    card_evo_title: '模型复盘与盈亏归因', card_evo_sub: 'FIFO 闭环统计 · 绝不盘中无监督乱改参', pill_evo_pending: '待复盘', empty_evo: '尚未生成复盘报告：可在终端运行 `prismquant evolve-report` 生成闭环胜率与盈亏归因。',
    sec_events_title: '最近运行事件', sec_events_sub: '最新 50 条 · 完整展开 · 悬停查看原始数据',
    tab_ev_all: '全部', tab_ev_trade: '交易与调仓', tab_ev_llm: 'LLM大模型风险灯', tab_ev_warn: '风控与异常', empty_events: '暂无运行日志',
    nav_settings_head: '设置', nav_general: '通用与外观', nav_grp_security: '安全与认证', nav_grp_conn: '1 · 连接外部世界',
    nav_venue: '交易渠道与向导', nav_llm: 'LLM大模型网关', nav_grp_quant: '量化与研发',
    nav_strategy: '策略库与标的池', nav_manifold: 'CTA 参数调优', nav_risk: '执行与风控闸门',
    nav_grp_ops: '3 · 扩展、算力与运维', nav_alerts: '通知与 Webhook', nav_system: '诊断与终端', nav_developer: '开发者设置',
    gen_title: '通用与外观', gen_sub: '配置工作台视图模式、多语言界面、外观主题及实时刷新策略。',
    gen_layout: '界面布局', mode_beg_title: '新手模式',
    mode_beg_desc: '专为日常监控与快速接入打造的精简界面，自动折叠底层量化参数与高阶调参。',
    mode_dev_title: '专业模式',
    mode_dev_desc: '面向专业量化交易与策略研究的完整视图，展示 LLM大模型调度研究台、数学 CTA 策略库与执行风控闸门。',
    gen_lang_theme: '语言与视觉', lbl_language: '界面语言 (Language)',
    desc_language: '支持简体中文、繁體中文、English、日本語、한국어、Deutsch、Français 与 Español 实时无刷新切换。',
    lbl_theme: '外观主题 (Theme)', desc_theme: '选择浅色瓷白、深色碳黑或自动跟随操作系统外观。',
    lbl_ui_style: '界面设计风格 (UI Style)', desc_ui_style: '在 Android Material You 类原生风格与上一版经典极光玻璃风格间实时无刷新切换。',
    lbl_chart_engine: 'K 线图表引擎 (Chart Engine)',
    desc_chart_engine: '默认内置 TradingView Lightweight Charts v5.4.0（Apache-2.0 离线高速）；亦支持本机 BYOL 挂载官方 TradingView 专业版图表库。',
    lbl_tv_byol: 'TradingView 专业版（BYOL 本机授权挂载）',
    tv_byol_checking: '正在检测本机 TradingView 图表引擎状态…',
    btn_tv_byol_recheck: '重新检测本地库',
    tt_fast_live_lbl: '实盘快速下单 (1-Click)', tt_fast_live_desc: '跳过二次确认弹窗毫秒直发（单笔上限与 4 重风控硬锁仍全程生效）',
    gen_onboarding_group: '新手引导与量化科普',
    lbl_reopen_onboarding: '交互式系统配置引导向导', desc_reopen_onboarding: '随时重跑 5 步开箱向导：切换 0 API 体验模式、配置券商 API 或创建首个 CTA 策略。',
    btn_reopen_onboarding: '启动引导向导',
    lbl_quant_academy: '新手量化知识科普手册', desc_quant_academy: '专为新手小白打造：从零看懂截面分析、盘口/订单流数据、因子提取、CTA 策略与六层风控。',
    btn_open_quant_academy: '打开科普手册',
    strat_cta_guide_group: 'CTA 策略核心参数与配置引导', btn_save_cta_guide: '保存 CTA 策略参数',
    sv_grp_admin_auth: '本地管理员账户与登录保护（可选）',
    lbl_admin_auth_enable: '启用管理员账号密码锁屏保护', desc_admin_auth_enable: '开启后访问看板须验证管理员账号密码（采用 scrypt 加盐哈希与 HttpOnly 会话 Cookie，本机单人可保持关闭免登）。',
    btn_save_admin_auth: '保存管理员账户设置', btn_lock_now: '立即锁屏登出',
    man_tab_quant_guide: '量化知识科普手册', man_quant_path_hint: '项目文档：docs/QUANT_BEGINNER_GUIDE.md · 面向新手小白的截面/数据/因子/CTA 系统教程',
    auth_eyebrow: '安全访问 · 本地零信任', auth_welcome_title: '欢迎回到 PrismQuant',
    auth_welcome_sub: '验证管理员账户后继续你的策略研究、回测与交易工作。',
    auth_tab_login: '密码登录', auth_tab_recovery: '忘记密码', auth_btn_submit: '登录工作台',
    auth_disclaimer_prefix: '我已阅读并知晓', auth_disclaimer_link: '法律风险与免责声明',
    ob_skip_top: '跳过引导', auth_hero_tagline: '把不确定的市场波动，\n锻造成可验证的交易纪律。',
    admin_pwd_warn_title: '重要安全警告：请务必牢记管理员密码',
    admin_pwd_warn_desc: '此密码除保护看板外，亦会在实盘交易与高危管控中用于身份校验。忘记密码绝不可绕过，仅支持使用已绑定的 Authenticator 身份验证器重置，或执行恢复出厂设置（将彻底清空所有券商密钥与配置）。虽然你可自由选择是否开启 MFA，但强烈推荐在设置完管理员密码后立即前往「安全金库与 MFA」绑定身份验证器应用，以防忘记密码导致数据重置。',
    auth_rec_totp_title: '方式一：通过身份验证器 (Authenticator) 重置密码',
    auth_rec_totp_desc: '若你已在「安全金库」绑定手机 Authenticator，输入 6 位动态验证码即可在线重置管理员密码并保留所有配置。',
    ph_rec_totp_code: '6 位 Authenticator 动态验证码',
    ph_rec_new_pwd: '设置新的管理员密码（至少 6 位）',
    ph_rec_new_pwd2: '再次确认新的管理员密码',
    btn_rec_totp_submit: '验证动态码并重置密码',
    auth_rec_factory_summary: '方式二：未绑定验证器？执行恢复出厂设置（不可逆）',
    auth_rec_factory_warn: '恢复出厂设置将立即激活 KILL 急停，并彻底清空本机全部券商/LLM大模型密文密钥、实盘金库、运行配置与管理员账户，防止他人绕过密码窃取实盘权限。',
    ph_rec_factory_phrase: '输入 RESET-PRISMQUANT 确认恢复出厂',
    btn_rec_factory_submit: '确认清空密钥并恢复出厂设置',
    auth_tamper_banner: '安全告警：检测到认证配置被异常删除或篡改，已锁定所有敏感接口！请使用身份验证器重置密码，或执行恢复出厂设置。',
    ros_kpi_foot_note: '80% 样本内研发 / 20% 严禁偷看盲测双轨隔离 · 准备就绪',
    tt_fast_confirm_txt: '确认开启本次会话实盘极速下单？（免弹窗直发，单笔上限与 4 重锁仍生效）',
    tt_fast_confirm_enable: '确认启用', tt_fast_confirm_cancel: '取消',
    btn_view_cta_academy: '查看 CTA 科普指南',
    strat_cta_preset_lbl: '起手基线参考模板（点击自动回填风控参数，供回测与自定义迭代）',
    custom_strat_group: '自定义 / 第三方策略接入 (.py 插件)',
    custom_strat_badge: 'AST 沙箱 + 防未来函数',
    custom_strat_title: '导入你自己的或第三方量化策略文件 (.py)',
    custom_strat_desc: '支持直接上传 .py 文件、在线粘贴代码保存，或放入本机 runtime/user_strategies/ 目录后点击扫描热加载。导入前强制执行 AST 安全沙箱与防未来函数安检，默认模拟盘准入并全程受六层硬风控兜底。',
    btn_custom_strat_upload: '上传 .py 策略',
    btn_custom_strat_template: '下载标准模板',
    btn_custom_strat_reload: '重新扫描目录',
    btn_custom_strat_editor: '在线粘贴代码',
    custom_strat_fname_lbl: '策略文件名（仅限英文/数字/下划线，自动补全 .py）',
    ph_custom_strat_fname: '如 my_cta_strategy.py',
    btn_custom_strat_fill_tpl: '填入示例模板',
    ph_custom_strat_code: '粘贴包含 STRATEGY_META 与 compute_target_weights(bars, held) 的 Python 策略源码...',
    btn_custom_strat_save: 'AST 安检并导入',
    btn_custom_strat_cancel: '收起编辑器',
    cta_preset_cons_title: '保守防御型 CTA', cta_preset_cons_tag: '回撤优先',
    cta_preset_cons_desc: '40 天趋势窗口 · 10% 目标波 · 12 根低频调仓 · 强相关性降权（适合震荡市与稳健起步）',
    cta_preset_bal_title: '均衡全天候 CTA', cta_preset_bal_tag: '推荐默认',
    cta_preset_bal_desc: '20 天趋势窗口 · 15% 目标波 · 8 根调仓 + 0.30 换手缓冲（兼顾趋势肥尾与手续费控制）',
    cta_preset_agg_title: '积极动量型 CTA', cta_preset_agg_tag: '高弹性',
    cta_preset_agg_desc: '12 天灵敏窗口 · 24% 目标波 · 4 根快速轮动（聚焦高 Beta 龙头与强趋势行情）',
    lbl_cta_primary_strat: '主执行策略引擎 (Primary Strategy)',
    desc_cta_primary_strat: '选择驱动模拟盘与信号雷达的主 CTA/截面引擎，并配套下方动态风控参数。',
    lbl_cta_lookback_vol: '趋势动量回看周期 (天) / 目标年化波动率 (%)',
    desc_cta_lookback_vol: '经典 CTA 趋势窗口（5–252 天）与 Volatility Targeting 倒数加权年化波动率基准。',
    unit_days_slash: '天 /',
    lbl_cta_rebal_buf: '调仓步长 (根) / 换手缓冲带 (0–0.8)',
    desc_cta_rebal_buf: '拉长调仓周期并引入 exit_z < entry_z × 缓冲系数，可优先砍掉 40%+ 滑点与手续费磨损。',
    unit_bars_slash: '根 /',
    lbl_cta_corr_damping: '跨品种相关性聚类降权强度 (0–1.0)',
    desc_cta_corr_damping: '越高越严格压制同涨同跌高度相关标的的叠加仓位，提升组合真实夏普。',
    btn_open_cta_wizard: '打开 CTA 分步创建向导',
    admin_auth_pill_open: '免登模式（本机）',
    lbl_admin_username: '管理员登录账号 (Username)', ph_admin_username: '如 admin / quant_lead',
    lbl_admin_display_name: '管理员显示昵称 (Display Name)', ph_admin_display_name: '如 主理人 / Admin',
    ph_admin_new_pwd: '设置/修改管理员密码（至少 6 位，留空则不改密）',
    ph_admin_new_pwd2: '再次确认新管理员密码',
    ph_admin_cur_pwd: '验证当前管理员密码（修改密码或关闭登录保护时必填）',
    man_btn_reopen_ob: '重开 5 步新手引导', man_btn_go_research: '前往研究台实操 →',
    man_loading_quant_guide: '正在加载《新手量化知识科普手册》…',
    auth_hero_badge: 'LLM大模型驱动的机构级量化基础设施',
    auth_hero_desc: '一个本机工作台，统一 DuckDB 富数据仓、防泄漏因子研究、两阶段高保真回测、六层纵深风控与受控实盘。',
    auth_hero_chip_sandbox: '0 API 极速沙盒', auth_hero_chip_holdout: '80/20 盲测防偷看', auth_hero_chip_vault: '四要素零信任金库',
    portal_theme_lbl: '深色 / 浅色', portal_lang_lbl: '中文 / EN',
    ph_auth_login_user: '管理员账号 (如 admin)', ph_auth_login_pwd: '输入管理员密码',
    auth_disclaimer_body: 'PrismQuant 为本机自托管量化研究与执行软件，不构成任何投资建议；所有历史回测与模拟盘收益均不代表未来实盘表现，用户须独立承担交易与资金风险。',
    auth_rec_title: '本机零云端密码重置说明',
    auth_rec_p1: 'PrismQuant 永不向任何远程服务器上传你的管理员密码（仅使用',
    auth_rec_p2: '随机盐哈希保存在本机）。若遗忘密码，拥有本机文件系统权限的管理员可执行以下任一方式重置：',
    auth_rec_li1_a: '删除本机文件',
    auth_rec_li1_b: '并刷新页面，即可恢复免登后在「设置 → 安全金库与 MFA」重新设定管理员账号与密码；',
    auth_rec_li2_a: '或在项目终端运行',
    auth_rec_li2_b: '确认本机运行目录位置。',
    auth_rec_back_btn: '返回密码登录',
    ob_hero_eyebrow_s1: 'STEP 1 OF 5 · 启动模式',
    ob_hero_title_s1: '1 分钟搭好你的本机量化研究工作台。',
    ob_hero_desc_s1: '零密钥即可运行 0 API 沙盒体验全部因子研究、回测与模拟盘，也可无缝衔接真实券商与六层风控。',
    ob_rail_s1_title: '启动模式', ob_rail_s1_sub: '0 API 沙盒或券商接入',
    ob_rail_s2_title: '账户安全', ob_rail_s2_sub: '可选本机管理员锁屏',
    ob_rail_s3_title: '渠道与 LLM大模型网关', ob_rail_s3_sub: '5 大券商与 13 端 MCP',
    ob_rail_s4_title: '创建首个 CTA 策略', ob_rail_s4_sub: '趋势窗口与风控红线',
    ob_rail_s5_title: '量化知识科普', ob_rail_s5_sub: '截面 / 数据 / 因子 / CTA',
    ob_s1_title: '选择你的启动模式', ob_s1_sub: '两种模式随时可在「设置」中无缝切换，零锁定、零风险。',
    ob_s1_zero_badge: '推荐新手 · 0 门槛', ob_s1_zero_title: '0 API 极速体验模式 (Zero-API Sandbox)',
    ob_s1_zero_desc: '无需申请任何券商或交易所密钥，直接使用公开行情、DuckDB 本地数据仓、全套研究台因子分析、快速回测与 $10,000 模拟盘沙盒。',
    ob_s1_broker_badge: '专业 / 实盘演进', ob_s1_broker_title: '券商与实盘 API 接入模式 (Broker & Live Ready)',
    ob_s1_broker_desc: '接入嘉信 Schwab、盈透 IBKR、币安 Binance、Bybit 或 OKX 实时行情与账户，支持 90 天模拟盘验毒与四要素金库实盘护航。',
    ob_s2_title: '可选：本地管理员登录保护',
    ob_s2_sub: '本机单人使用可保持免登直入；若在远程服务器、内网共享或保护实盘密钥，建议立即创建本地管理员账户。',
    ob_s2_skip_badge: '默认 · 零阻力', ob_s2_skip_title: '暂不设锁（本机 127.0.0.1 免登直入）',
    ob_s2_skip_desc: '仅限本机回环访问，后续随时可在「设置 → 安全金库与 MFA」一键开启管理员账号密码锁屏。',
    ob_s2_enable_badge: '高安全保护', ob_s2_enable_title: '立即创建管理员账号与密码',
    ob_s2_enable_desc: '采用 scrypt 随机盐哈希本机加密存储 + HttpOnly 会话 Cookie，开启全屏登录门户与顶栏一键锁屏。',
    ob_s2_lbl_user: '管理员登录账号', ob_s2_ph_user: '如 admin',
    ob_s2_lbl_display: '管理员显示昵称', ob_s2_ph_display: '如 主理人',
    ob_s2_lbl_pwd: '设置管理员密码（至少 6 位）', ob_s2_ph_pwd: '输入管理员密码',
    ob_s2_lbl_pwd2: '确认管理员密码', ob_s2_ph_pwd2: '再次输入管理员密码',
    ob_s3_title: '券商 API 与 LLM大模型网关配置引导',
    ob_s3_sub: '密钥全部隔离保存在本机加密金库中，永不上传任何第三方云端。',
    ob_s3_zero_title: '已启用「0 API 极速体验模式」',
    ob_s3_zero_desc: '系统已自动路由至免密钥公开行情通道（美股 Yahoo/公开数据 + 加密 Binance 公开行情 + 本地 DuckDB 历史仓）与内置 $10,000 模拟盘账本。你可以直接点击「下一步」创建你的第一个 CTA 策略！',
    ob_s3_pill_quotes: '公开行情已就绪', ob_s3_pill_duckdb: 'DuckDB 富数据仓', ob_s3_pill_paper: '$10,000 模拟盘沙盒',
    ob_s3_broker_title: '券商与 LLM大模型网关接入清单',
    ob_s3_broker_intro: 'PrismQuant 支持 5 大交易渠道与本地/云端 LLM大模型网关：',
    ob_s3_li1_b: '美股传统金融', ob_s3_li1_txt: '：Charles Schwab（嘉信 OAuth2，含 23H 夜盘实时 L1 NBBO）或 Interactive Brokers（盈透本地网关）。',
    ob_s3_li2_b: '7×24 加密市场', ob_s3_li2_txt: '：Binance、Bybit、OKX（现货与永续合约独立风控轨，公开盘口 WebSocket 毫秒直连）。',
    ob_s3_li3_b: 'LLM大模型风险红绿灯 & Agent 共驾', ob_s3_li3_txt: '：支持本机 0 成本 Ollama、DeepSeek、OpenAI 及 13 款本地 MCP 客户端（Antigravity / Claude Code / Cursor / OpenClaw / Hermes / ZCode / WorkBuddy / Qoder / Kimi Code 等）。',
    ob_s3_broker_note: '完成本次向导后将自动为你打开「设置 → 交易渠道与向导」进行密钥填写与一键连通测试。',
    ob_s4_title: '创建你的第一个 CTA 趋势策略',
    ob_s4_sub: '选择一套风控配方，系统将自动配置趋势窗口、波动率目标加权、相关性降权与硬止损红线。',
    ob_s4_cons_badge: '低波稳健', ob_s4_cons_desc: '40 天窗口 · 10% 目标波 · 6% 止损，重仓防御与多资产分散。',
    ob_s4_bal_badge: '推荐首选', ob_s4_bal_desc: '20 天窗口 · 15% 目标波 · 8.5% 止损，吃趋势肥尾并严控换手磨损。',
    ob_s4_agg_badge: '积极进取', ob_s4_agg_desc: '12 天窗口 · 24% 目标波 · 10% 止损，聚焦科技龙头强趋势轮动。',
    ob_s4_lbl_uni: '观察标的池（逗号分隔）', ob_s4_lbl_lookback: '趋势回看窗口 (天)',
    ob_s4_lbl_tvol: '年化目标波动率 (%)', ob_s4_lbl_sl: '单票硬止损红线 (%)',
    ob_s5_title: '量化小白必修地图：5 分钟看懂整套系统',
    ob_s5_sub: '我们为新手准备了内置《新手量化知识科普手册》，手把手教你从零看懂专业量化研究：',
    ob_s5_c1_title: '01 · 截面分析 (Cross-Sectional)', ob_s5_c1_desc: '同一时刻横向对比一篮子标的谁更强（做多 Top Q5、规避弱势 Q1），看懂排名榜与 Q5-Q1 价差。',
    ob_s5_c2_title: '02 · 数据与订单流 (Footprint / OFI)', ob_s5_c2_desc: '看懂 K 线、L1/L2 盘口点差、主动买盘失衡 (OFI) 与价值区迁移，识别诱多假突破。',
    ob_s5_c3_title: '03 · 因子提取与防偷看 (IC / t 值)', ob_s5_c3_desc: '读懂 80% 研发 / 20% 严禁偷看盲测、RankIC、ICIR、衰减半衰期与为什么绝不盲目调参。',
    ob_s5_c4_title: '04 · CTA 进化与六层风控', ob_s5_c4_desc: '掌握波动率目标倒数加权、相关性降权、两阶段高保真回测，以及模拟盘验毒对齐闭环。',
    ob_btn_prev: '← 上一步', ob_btn_next: '下一步 →',
    ob_btn_finish_guide: '保存并阅读量化科普手册', ob_btn_finish_desk: '保存配置并进入工作台',
    lbl_compact: '紧凑数据表密度', desc_compact: '缩小行情与日志表格行高，同屏展示更多标的与成交记录。',
    lbl_show_core_bars: '显示顶部底盘概览条', desc_show_core_bars: '控制是否显示「生存优先」与「工业量化底座」两条顶部条幅，关闭可释放更多首屏行情与 K 线空间。',
    btn_show_core_bars: '显示底盘条', btn_hide_bar: '隐藏',
    gen_telemetry: '数据轮询与时区', lbl_poll: '看板自动同步周期',
    desc_poll: '前端轮询本机 127.0.0.1 状态接口的频率，高频盯盘可选 2 秒。',
    lbl_tz: '时间显示时区', desc_tz: '同步心跳与事件日志的时间展示标准。',
    venue_title: '交易渠道与接入向导', venue_sub: '美股常规证券轨（Schwab / IBKR）与 7×24 加密现货轨（Binance / Bybit / OKX）物理分轨独立记账，严禁合约与杠杆。',
    venue_select: '选择活跃行情与交易渠道', venue_track_us: '美股常规轨道', venue_cred_title: '渠道凭据与端点',
    desc_ibkr_gw: '本机盈透网关 REST 地址（默认 https://127.0.0.1:5000/v1/api）。',
    lbl_ibkr_ssl: '严格 SSL 证书校验', desc_ibkr_ssl: '本机自签名 Gateway 请保持关闭。',
    lbl_crypto_uni: '7×24 加密现货标的池（逗号分隔，模拟盘免密钥直连公开行情）',
    lbl_venue_base: '自定义 REST 网关地址（可选）', desc_venue_base: '留空默认连接交易所官方主网，可填镜像节点。', ph_venue_base: '留空使用官方主网',
    btn_test_venue: '测试渠道行情 / 账户 ($0)', btn_save_venue: '保存渠道配置',
    llm_title: 'LLM大模型网关', llm_sub: '自由接入 8 大主流 OpenAI 兼容模型与本地 Ollama ($0) 模型；LLM大模型仅作风险灯审核，绝不拦截硬止损卖出。',
    llm_conn: '网关与密钥', pill_loading: '读取中…', lbl_llm_en: '启用 LLM大模型风险灯过滤', desc_llm_en: '关闭后彻底零网络请求、零 Token 消耗，以纯量化规则运行。',
    lbl_llm_prov: '模型服务商预设 (8 大兼容通道)', desc_llm_prov: '切换厂商自动填充官方端点与推荐高性价比模型。',
    desc_llm_model: '自定义模型标识符（如 deepseek-flash / gpt-6.2-astra / claude-fable-5.2，或点下方快捷切换）。',
    desc_llm_url: '留空使用预设官方地址；自建网关请填完整 /chat/completions。',
    lbl_llm_apikey: 'API Key（Windows DPAPI 本机加密存储，永不回显明文）', btn_clear_key: '清除已存密钥',
    ph_llm_apikey: '留空保持原密钥不变；粘贴新 Key 后点击保存',
    lbl_llm_cap: '累计预算硬上限 (USD)', desc_llm_cap: '本地原子账本触顶自动拦截新调用，防止失控扣费。',
    llm_inf_group: '开发者推理超参 (Inference Controls)',
    desc_llm_temp: '采样温度，风险灯结构化 JSON 推荐 0.0–0.2。',
    desc_llm_tokens: '单次最大输出长度，同步影响预留费用上限。',
    lbl_llm_refresh: 'LLM大模型刷新周期 / 缓存有效期 (分钟)', desc_llm_refresh: '每隔多少分钟重跑新闻评估，以及最长容忍过期时间。',
    lbl_llm_timeout: 'HTTP 超时 (秒) / 新闻回看窗口 (小时)', desc_llm_timeout: '网络请求单次超时及 RSS 新闻检索时间窗。',
    lbl_llm_fallback: 'JSON Mode 兼容自动降级', desc_llm_fallback: '部分第三方/本地模型不支持 response_format 时自动无感剥离重试。',
    btn_test_llm: '测试模型连接', btn_save_llm: '保存 LLM大模型网关与超参',
    strat_title: '策略库与标的池', strat_sub: '浏览全部已登记策略的研究编号与实盘门禁状态，并自定义模拟盘观察标的池。',
    strat_uni_group: '动态滚动选池、自定义标的与基准', lbl_dyn_uni: '无后视镜月度动态滚动选池', desc_dyn_uni: '每月首个交易日仅凭前一日已收盘成交额、风险调整动量与上涨连续度，从跨行业龙头母池滚动选出 Top-20（消除固定明星股幸存者偏差）。',
    lbl_bench: '大盘风控基准标的 (Benchmark)', desc_bench: '用于牛熊体制盾牌判定与权益曲线超额收益对比。',
    lbl_us_uni: '美股自定义标的池覆盖（逗号分隔；留空使用策略内置默认池）', ph_us_uni: '如 NVDA, MU, AVGO, TSM, PLTR, META, AMZN',
    btn_save_uni: '保存标的池与基准', btn_reset_uni: '恢复策略默认池', strat_catalog_group: '注册策略库 (内置 + 自定义)',
    mani_title: '策略与 CTA 核参', mani_sub: '调节纯数学 CTA 策略的顺风波动率阈值、ATR 紧止损区间与移动止盈参数。',
    mani_core_group: '核心风控调度', lbl_exp_mode: '运行基线模式', desc_exp_mode: '统一运行纯数学因果 CTA 基线规则引擎。',
    lbl_calm_lev: '模拟盘顺风杠杆上限 (1.00 – 1.35×)', desc_calm_lev: '仅低波牛市模拟盘生效，实盘永久锁死 1.00×。',
    lbl_vix_group: '顺风 VIX 上限 / 倒挂触发比 / 倒挂系数', desc_vix_group: '波动率期限结构恐慌自动降仓阈值。',
    mani_evo_group: '止损、配权与基因演化超参', lbl_atr_stop: 'ATR 紧止损下限 / 上限 (小数)', desc_atr_stop: '如 0.045 – 0.085 对应 4.5% 到 8.5% 自适应硬止损。',
    lbl_trail_pow: '吊灯移动止盈触发浮盈 / ScorePower 幂次', desc_trail_pow: '浮盈启动追踪止盈门槛，以及龙头配权幂次集中度。',
    lbl_symevo: 'SE-SymEvo 育苗晋升 t-stat / 最小步数', desc_symevo: '影子育苗基因必须同时跨过样本外 t-stat 与最少无重叠结算步数。',
    lbl_wdro_hawkes: 'WDRO 鲁棒球缩放 / Hawkes 传染阻尼强度', desc_wdro_hawkes: '控制协方差鲁棒保守度与极端暴跌传染时的降仓阻尼。',
    btn_save_manifold: '保存策略与风控参数', btn_reset_factory: '恢复出厂默认',
    risk_title: '执行与风控闸门', risk_sub: '精细化控制模拟盘仓位槽位、单日熔断线、报价新鲜度、限价偏移、挂单撤改与交易摩擦模拟。',
    live_lock_bar_html: '<b>实盘硬门禁已底层锁死</b>：试水上限 ≤$100 · 1.0× 零融资 · 仅整股 · 3 个月 (90/60 天) 模拟验收',
    risk_pos_group: '仓位与止损熔断 (模拟盘)', lbl_paper_cap: '新建/重置模拟盘初始本金 (USD)', desc_paper_cap: '对新建或执行 reset-paper 后的模拟盘账本生效。',
    lbl_max_slots: '最大并发持仓槽位 / 单票上限比例', desc_max_slots: '支持 1–200 槽与 0.01–1.00 单票上限（如机构宽基 50 槽 × 0.02）。',
    lbl_quick_slots: '自定义并发槽位 / 单票上限 (1–200 槽 · 1%–100%)', desc_quick_slots: '覆盖策略默认槽位：小资金可用 3–10 槽，大资金或宽基分散可自由设为 20 / 50 / 100 槽 × 2%。',
    unit_slots_x: '槽 ×', btn_save_slots: '保存槽位', lbl_quick_presets: '快捷预设：',
    preset_slot_3: '3槽 × 58%', preset_slot_10: '10槽 × 12%', preset_slot_20: '20槽 × 5%', preset_slot_50: '机构 50槽 × 2%', preset_slot_100: '超宽 100槽 × 1%',
    btn_agent_hub_top: 'Agent · 插件', nav_agent_hub: 'Agent 共驾与插件',
    ah_title: '本地 LLM大模型 Agent 人机共驾 & 插件生态中心',
    ah_sub: '一键接入 11 大本地 LLM大模型 Agent、在线试跑 MCP 工具、审批 Agent 交易提案，并自由开发热插拔扩展插件（plugins/）。',
    ah_btn_refresh: '刷新状态',
    ah_kpi_agents: '支持本地 LLM大模型 Agent', ah_kpi_tools: '可用 MCP 工具', ah_kpi_plugins: 'Harness 插件', ah_kpi_hw: '本机硅片算力',
    ah_sec_clients: '1 · 本地 LLM大模型 Agent 一键接入（STDIO MCP Server）',
    ah_lbl_allow_pw: '允许模拟盘热调参 (Tier-1)',
    ah_btn_export_all: '导出全部 13 端配置与 SKILL.md',
    ah_btn_copy_cfg: '复制 MCP 配置',
    ah_btn_export_one: '导出当前端配置',
    ah_sec_workbench: '3 · MCP 工具在线试跑台 & 人类审批提案队列',
    ah_btn_run_tool: '运行只读工具',
    ah_ph_tool_args: '{"focus_symbol": "NVDA"}',
    ah_lbl_proposals: 'Agent 实盘提案队列（Human-in-the-Loop）',
    ah_empty_proposals: '暂无 Agent 提交的待审批交易提案。',
    ah_sec_plugins: '2 · Harness 开放式插件中心（Everything-is-a-Plugin）',
    ah_btn_rescan: '热重载扫描 plugins/',
    ah_scaffold_title: '一键创建新开发者插件脚手架（无需改核心代码）',
    ah_ph_scaff_name: '插件名，如 my_alpha_factor',
    ah_ph_scaff_desc: '一句话说明这个插件做什么（可选）',
    ah_btn_scaffold: '生成插件包并热加载',
    ah_sec_hw: '4 · 本机 CPU / GPU 算力节流 & 最近 Agent 审计流',
    ah_btn_bench: '实跑受限硬件压测',
    ah_lbl_audit: '最近 Agent 工具调用审计（HMAC-SHA256 防篡改链）',
    devp_group_title: '零教条全参数自由控制中心 (自由调参 · 软警告不强拦)',
    devp_ph_search: '搜索参数名或说明…',
    devp_btn_save: '保存本组参数修改',
    devp_btn_reset_grp: '恢复本组默认',
    cld_bench_title: '全球 5 大市场低延迟测速（TCP + TLS RTT & 同机房选址）',
    cld_btn_bench: '实测 5 大市场延迟',
    cld_bench_desc: '实时测量本机到 Binance / Bybit / OKX / Schwab / Polymarket 交易网关的 TCP 往返与 TLS 握手耗时，并给出同机房低成本 VPS 选址建议。',
    cld_bench_idle: '点击右上角「实测 5 大市场延迟」开始探测真实网络往返耗时（纯只读握手，零下单）。',
    cld_node_title: '云端同机房 <5ms 执行节点与 HMAC 签名遥控',
    cld_secret_unset: '密钥未设',
    cld_lbl_en: '启用本地大脑 ↔ 云端执行节点桥接',
    cld_desc_en: '本机保留看板、研究、LLM大模型 Agent 与主金库；仅通过 SSH 隧道或 Tailscale 私网向同机房无头执行器签名同步参数与急停。',
    cld_lbl_url: '云端控制端点 URL（推荐 SSH 隧道或 Tailscale 私网）',
    cld_ph_url: 'http://127.0.0.1:18770 或 https://tokyo-exec.ts.net',
    cld_lbl_region: '目标同机房云区域（$10–$18/月 VPS）',
    cld_ph_secret: '输入 ≥16 位共享 HMAC-SHA256 密钥（留空保留已加密密钥）',
    cld_btn_gen_secret: '一键生成 256-bit 密钥并生成部署命令',
    cld_btn_save: '保存云端节点',
    cld_btn_ping: 'HMAC 连通测速 (Ping)',
    cld_btn_push: '签名推送本机参数',
    cld_btn_kill: '远程拉闸 KILL',
    cld_deploy_bar: '一次性云端 Docker 部署片段（请立刻妥善保存，刷新后不再回显明文密钥）',
    cld_btn_copy_deploy: '复制部署命令',
    ss_ph: '搜索设置…',
    lbl_stops: '盘中硬止损线 / 单日亏损停机线 (小数)', desc_stops: '单标的触及止损立刻平仓；单日回撤触及熔断线停止当日新开仓。',
    lbl_orders_loop: '每日最大委托笔数 (0=不限) / 引擎盯盘周期 (秒)', desc_orders_loop: '0 表示不限制每日下单次数，如需自设封顶可填正整数；右侧调节策略评估节拍。',
    risk_micro_group: '微结构执行与摩擦参数', lbl_spread_offset: '最大点差 (bps) / 限价偏移 (bps)', desc_spread_offset: '过滤流动性黑洞点差，并控制限价单主动让价幅度。',
    lbl_dev_quote: '限价最大偏离 (%) / 报价最大延迟 (秒)', desc_dev_quote: '胖手指防错价保护与陈旧盘口拦截。',
    lbl_tif_stale: '委托有效期 (TIF) / 未成交撤单周期数', desc_tif_stale: '控制挂单类型及陈旧订单自动撤销前的等待循环数。',
    lbl_fee_slip: '模拟盘单边手续费 / 压力滑点 (bps)', desc_fee_slip: '用于自定义更严苛的前向成交摩擦仿真。',
    risk_us23h_group: '美股 5×23 小时交易与扩展时段保护',
    lbl_us_session_mode: '美股交易时段模式', desc_us_session_mode: '5×23 覆盖夜盘(21:00–04:00)/盘前/常规/盘后并自动避开 20:00–21:00 ET 清算维护窗；非 RTH 强制仅限价单。',
    lbl_ext_spread: '盘前盘后 / 夜盘最大点差熔断 (bps)', desc_ext_spread: '非 RTH 独立点差黑洞拦截线（左侧盘前/盘后，右侧夜盘）。',
    lbl_ext_scale: '盘前盘后 / 夜盘新开仓仓位折减', desc_ext_scale: '薄流动性时段自动缩容建底仓（默认 0.75 / 0.50），常规盘开盘后平滑补齐至 100%；止损平仓永不打折。',
    lbl_ext_offset_buf: '扩展限价让价上限 (bps) / 竞价尖刺缓冲', desc_ext_offset_buf: '非 RTH 限制买单让价防追扫薄盘口，并在开/收盘竞价窗暂停新开仓。',
    btn_save_risk: '保存执行与风控参数',
    alert_title: '通知与 Webhook 告警', alert_sub: '配置实时交易成交、硬止损触发与异常崩溃的 Webhook 推送（兼容 Discord / Slack / 飞书 / 钉钉 / Telegram 机器人）。',
    wh_channel_group: '推送通道', pill_unconfigured: '未配置', lbl_wh_en: '启用 Webhook 实时告警', desc_wh_en: '开启后按下方勾选事件异步推送通知。',
    lbl_wh_url: 'Webhook URL（DPAPI 本机加密存储，永不回显明文）', btn_clear_url: '清除地址', ph_wh_url: 'https://discord.com/api/webhooks/... 或飞书/钉钉机器人地址',
    lbl_wh_events: '触发推送的事件类型', wh_ev_fill: '成交回报 (Fill)', wh_ev_stop: '硬止损平仓 (Stop-Loss)', wh_ev_reject: '风控拦截 (Risk Reject)', wh_ev_crash: '系统异常/熔断 (Crash)', wh_ev_daily: '每日净值汇总 (Daily)',
    btn_test_wh: '发送测试推送', btn_save_wh: '保存通知设置',
    sys_title: '诊断、日志与开发者终端', sys_sub: '管理运行日志级别、配置导出与一键恢复、风控快捷控制以及交互式开发者 CLI 终端。',
    sys_log_group: '运行期日志与默认策略', lbl_def_strat: '默认启动策略', desc_def_strat: '未通过命令行 --strategy 指定时引擎默认加载的策略。',
    lbl_log_lvl: '日志详细级别 (Log Level)', desc_log_lvl: '排障期间可调为 DEBUG 记录更细粒度的行情与风控判定。',
    lbl_retention: '事件日志留存天数', desc_retention: '影响本地 JSONL 历史运行日志保留周期（建议 ≥ 90 天满足模拟验收）。',
    btn_save_engine: '保存诊断与默认设置', btn_export_cfg: '导出配置 JSON',
    sys_ops_group: '风控快捷操作与 CLI 终端', btn_sys_radar: '刷新实盘风控雷达 ($0)', btn_sys_resume: '解除紧急停止', btn_sys_kill: '激活紧急停止 (KILL)',
    desc_cli_console: '独立专业开发者量化终端（支持 Tab 补全 / watch 实时大屏 / 后台进程启停 / 参数热调）：',
    sys_raw_json_title: '实时运行期配置 JSON 快照 (user_config.json · 零密钥)',
    dev_title: '开发者设置', dev_sub: '配置本地回环端口、全局网络代理、CLI 运行语言、模拟盘影子空跑调试、REST API 实时探针及原始 JSON 配置编辑器。',
    dev_net_group: '本地服务、网络与代理',
    lbl_dash_port: '本机看板回环端口 (127.0.0.1)', desc_dash_port: '默认 8770（范围 1024–65535）；重启看板服务后生效，强制仅绑定本机回环。',
    lbl_http_proxy: '出站 HTTP / SOCKS5 代理地址（可选）', desc_http_proxy: '用于海外行情或 LLM大模型网关出站加速（支持 http:// / https:// / socks5://，留空直连）。',
    lbl_api_net: 'REST 全局超时 (秒) / 退避重试次数', desc_api_net: '控制券商与行情接口单次请求超时及遇到 HTTP 429/5xx 时的最大重试次数。',
    dev_engine_group: 'CLI 终端与底层调试开关',
    lbl_cli_lang: 'CLI 操作台默认语言', desc_cli_lang: '独立于网页语言（默认英文 en），与命令行 `lang` 指令实时双向同步。',
    lbl_dry_run: '模拟盘影子空跑模式 (Dry-Run Orders)', desc_dry_run: '开启后正常执行策略打分、风控门禁并写入 dry_run_intent 日志，但不触发模拟撮合成交（不影响实盘硬门禁）。',
    lbl_debug_trace: '脱敏载荷与决策向量追踪 (Debug Trace)', desc_debug_trace: '开启后输出更细粒度的脱敏接口耗时与策略评估上下文（绝不落盘明文密钥）。',
    btn_save_dev: '保存开发者设置', btn_clear_cache: '清除浏览器本地缓存',
    dev_env_group: '运行环境与本地路径透视',
    dev_api_group: '本地 REST API 实时探针 (API Explorer)', btn_copy_resp: '复制响应',
    dev_api_idle: '点击上方任意端点即可实时发起本机只读探测，展示 HTTP 状态码、延迟与格式化 JSON。',
    dev_json_group: '原始 user_config.json 实时编辑器（零密钥）',
    btn_apply_json: '校验并热应用 JSON', btn_fmt_json: '格式化', btn_copy_json: '复制 JSON',
    nav_lab: '实验室',
    lab_reports: '实验室 · 三组研究对照', lab_us: '美股', lab_crypto: '加密市场', lab_reload: '核对文件',
    card_lab_title: '实验室',
    card_lab_sub: '测试阶段前沿实验功能，请谨慎使用 · 黑天鹅压力沙盒 · 期权 GEX 与左尾密度 · 红蓝对抗投委会 · RMT 黎曼测地突变 · 抗过拟合审计',
    lab_tab_stress: '黑天鹅压力沙盒',
    lab_tab_gex: '期权 GEX 与左尾密度',
    lab_tab_debate: '红蓝对抗投委会',
    lab_tab_rmt: 'RMT 黎曼测地突变',
    lab_tab_overfit: '抗过拟合审计',
    lab_tab_prismflow: 'PrismFlow 因子进化',
    lab_tab_hypotheses: '跨市场假设演化',
    empty_tradfi_hyp: '正在同步美股零未来函数假设演化台账…',
    lbl_pf_formula: 'AST 因子公式',
    btn_pf_eval: '编译求值 ($0)',
    btn_pf_evolve: '遗传进化挖掘 ($0)',
    lab_loading_pf_eval: '点击「编译求值 ($0)」实时编译 AST 表达式并输出截面 Alpha 排名与 RMT 去噪目标权重。',
    lab_loading_pf_evolve: '点击「遗传进化挖掘 ($0)」启动 IS/Purge/OOS 零泄漏符号遗传进化与 DSR 门禁筛选。',
    btn_lab_switches: '实验开关',
    lbl_crisis_scenario: '危机压力剧本',
    btn_run_stress: '运行反事实推演 ($0)',
    lab_loading_stress: '正在初始化 1,000 条蒙特卡洛反事实压力路径…',
    lbl_gex_symbol: '期权链标的',
    btn_run_gex: '解算 GEX 与左尾密度 ($0)',
    lab_loading_gex: '正在解算做市商 Gamma 磁吸墙与 Breeden-Litzenberger 风险中性密度…',
    lbl_debate_sym: '思辨标的',
    btn_debate_heur: '量化规则思辨 ($0)',
    btn_debate_llm: 'LLM大模型实时红蓝辩论',
    lab_loading_debate: '正在召集多头研究员、做空审计员与首席风控官进行对抗思辨…',
    lab_loading_rmt: '正在计算 Marchenko-Pastur 随机矩阵特征值谱与黎曼流形测地距离…',
    pill_dyn_loading: '无后视镜动态选池',
    btn_run_overfit: '重验高原与去水分 ($0)',
    lab_loading_overfit: '正在加载无后视镜滚动选池对比与参数高原扰动矩阵…',
    lab_pane_title: '实验室',
    lab_pane_sub: '此处为尚处于测试阶段的前沿实验性功能，请谨慎使用（仅建议用于研究与模拟盘验证）。',
    lab_grp_switches: '前沿技术模块开关（切换即自动保存）',
    lbl_exp_bs: '黑天鹅反事实压力沙盒',
    desc_exp_bs: '基于 Merton 跳扩散与平稳分块自助法，模拟 2008 雷曼、2020 熔断等极端危机下硬止损对尾部回撤的保护幅度。',
    lbl_exp_gex: 'OPRA 期权做市商 GEX 磁吸墙与左尾密度',
    desc_exp_gex: '从本地免费期权链反推 Zero-Gamma 翻转价、Call/Put 阻力支撑墙及 Breeden-Litzenberger 30天左尾崩盘概率。',
    lbl_exp_debate: '多智能体红蓝对抗投委会',
    desc_exp_debate: '多头研究员、做空审计员与首席风控官三方贝叶斯校准博弈，高分歧香农熵自动半仓或一票否决（默认关闭自动在线消耗，沙盒可随时手动触发）。',
    lbl_exp_rmt: 'RMT 随机矩阵去噪与黎曼 Fisher-Rao 测地突变',
    desc_exp_rmt: 'Marchenko-Pastur 剥离相关矩阵噪声特征值，结合对称正定流形测地距离在波动率飙升前捕捉跨资产相关性崩塌。',
    part_us: '传统金融', part_crypto: '衍生品与现货', part_pred: '预测市场',
    part_crypto_deriv: '衍生品与现货', part_crypto_tradfi: '传统资产映射', part_tradfi_badge: '传统金融',
    nav_tf_overview: '总览与看盘', nav_tf_signals: '信号与雷达', nav_risk_center: '风控中心', nav_tf_lab: '前沿实验室', nav_research_os: '研究台', nav_trading: '独立交易', nav_tf_logs: '复盘与日志',
    ros_title: '全链路量化研究工作台', ros_btn_run_step: '运行当前阶段', kline_ind_regime: 'HMM体制',
    boot_loading_title: 'PrismQuant 量化研究与执行终端', boot_loading_sub: '正在连接本机量化引擎与实时行情通道…',
    ros_tab_overview: '截面与动量', ros_tab_features: '筹码与足迹', ros_tab_factor: '因子研究', ros_tab_simulation: '快速回测', ros_tab_regime: '市场体制', ros_tab_strategy: '策略与 CTA',
    ros_fac_btn_fast_bt: '去跑快速回测 →',
    ros_sim_title: '两阶段快速回测台（Stage A 秒级证伪 vs Stage B 高保真微结构仿真）',
    ros_sim_sub: '同一条因子公式同屏对比无摩擦快速回测与 1-Bar 延迟/费率/滑点/队列/资金费率仿真，精准识别伪正向收益',
    ros_sim_formula_ph: '输入回测信号因子公式，如 ts_zscore(ts_ema(orderflow_imbalance, 6), 20)',
    ros_sim_friction_btn: '展开微结构摩擦参数',
    ros_sim_run_btn: '运行快速回测',
    ros_sim_entry_z: '开仓 Z 阈值',
    ros_sim_step1_title: '选择交易信号（点选现成因子，或直接修改公式）',
    ros_sim_step1_sub: '按经济学逻辑分好类，选中即自动填入下方公式；右侧可切换做多方向与是否允许做空',
    ros_sim_formula_lbl: '信号公式',
    ros_sim_step2_title: '设定买卖门槛与本金保护线',
    ros_sim_step2_sub: '开仓与平仓之间留出死区可大幅省手续费；触发最大回撤即强制停机空仓',
    ros_sim_entry_z_desc: '信号强于该值才入场，越高出手越谨慎（推荐 0.7–1.2）',
    ros_sim_exit_z_desc: '信号回落至此线下方才平仓，减少来回打脸与磨损',
    ros_sim_max_dd_desc: '净值从高点回撤触及该比例即强制平仓停机护盘',
    ros_sim_exit_z: '平仓 Z 阈值',
    ros_sim_max_dd: '回撤熔断停机 (%)',
    ros_sim_taker: 'Taker 费率 (bps)',
    ros_sim_maker: 'Maker 费率 (bps)',
    ros_sim_spread: '盘口点差 (bps)',
    ros_sim_queue: '限价队列成交率',
    ros_sim_funding: '年化资金/借券费 (bps)',
    ros_sim_hv_scale: '高波状态降仓倍率',
    ros_sim_empty: '点击「运行快速回测」执行 Stage A 向量化快筛与 Stage B 微结构仿真对比…',
    ros_sim_curve_title: '双阶段净值曲线对比（Stage A 虚线 vs Stage B 实线）',
    ros_sim_curve_sub: '两条曲线之间的阴影面积直观揭示交易摩擦与延迟导致的 Reality Gap 收益失真',
    ros_sim_gap_title: 'Reality Gap 真实摩擦损耗瀑布分解',
    ros_sim_gap_sub: '逐项量化手续费、点差冲击、队列错失、资金费率与风控降杠杆的影响',
    ros_sim_wf_title: 'Walk-Forward 多折样本外滚动检验',
    ros_sim_wf_sub: '逐折盲测 Stage B 仿真稳定性，防止单段历史窗口过拟合',
    ros_sim_reg_title: '4-State HMM 分市场体制仿真盈亏拆账',
    ros_sim_reg_sub: '拆解上升、下跌、窄幅震荡与高波剧震 4 种状态下的真实归因',
    ros_chip_ai: 'LLM大模型调度台', ros_chip_trading: '独立交易 →', ros_chip_l3: 'L3 富数据仓',
    ros_cfg_title: '研究全局配置', ros_cfg_sub: '统一配置市场、标的、周期与样本深度，全局科研引擎实时联动。',
    ros_lbl_market: '交易市场', ros_lbl_symbol: '焦点标的', ros_lbl_freq: 'K 线周期', ros_lbl_bars: '样本深度', ros_btn_switch: '切换',
    ros_adv_summary: '高级设置 · 快捷标的池与 DuckDB 数据仓维护',
    ros_side_pool_title: '样本池与数据质量', ros_side_k_market: '当前市场', ros_side_k_symbol: '焦点标的', ros_side_k_features: '微结构特征',
    ros_side_k_tier: '数据富度', ros_side_k_rows: '本地仓容', ros_side_k_freq: '采样深度', ros_side_k_missing: '缺失率',
    ros_side_v_features: '17 维特征 · 6 截面因子',
    ros_side_contract_title: '防泄漏方法契约', ros_side_k_split: '样本切分', ros_side_v_split: '前 80% 研发 / 后 20% 盲测',
    ros_side_k_val: '防泄漏验证', ros_side_v_val: '滚动时序 + 隔离带', ros_side_k_bridge: '数学风控桥', ros_side_v_bridge: '协方差收缩 + QP + HMM',
    ros_side_b1: '• 严禁打乱时序与随机切分', ros_side_b2: '• 须经模拟盘影跑与人工解锁方接入实盘',
    ros_sim_deploy_shadow_btn: '部署至模拟盘影跑 →',
    lab_btn_to_research: '前往研究台流水线 →',
    ros_cs_factor_lbl: '截面因子', ros_cs_horizon_lbl: '持有周期', ros_cs_refresh: '刷新截面',
    ros_vp_title: '订单流筹码分布 (Volume Profile)', ros_vp_bins: '价位分档', ros_vp_refresh: '刷新分布',
    ros_vp_ch_buy_not: '主动买额', ros_vp_ch_sell_not: '主动卖额', ros_vp_ch_buy_cnt: '主买笔数', ros_vp_ch_sell_cnt: '主卖笔数', ros_vp_ch_dur: '停留时长', ros_vp_ch_tot: '总成交额',
    ros_vp_hv_price: '价位桶价格', ros_vp_hv_buy: '主动买入额', ros_vp_hv_sell: '主动卖出额', ros_vp_hv_dur: '价格停留时长',
    ros_vp_rows_title: '筹码核心价位明细', ros_vp_rows_sub: '按成交密集度展示核心价位桶的主动买额、卖额、净 Delta 与停留时长',
    ros_cs_curves_title: '5 档横截面分组净值 & 纯数学 CTA 优选曲线',
    ros_cs_curves_sub: '绿线=强势组(Q5)、红线=弱势组(Q1)、蓝线=市场中性多空(Q5-Q1)、紫线=截面选强+TSMOM过滤 CTA；右侧淡影区为后 20% 盲测区',
    ros_cs_ic_title: '滚动横截面 RankIC 与累积 IC（检验截面选股/选币稳定性）',
    ros_cs_ic_sub: '每期横跨全池算 Spearman 排名相关；右侧淡影区为后 20% 硬锁样本外盲测表现',
    ros_cs_lb_title: '6 大截面 & 动量因子横向赛马榜（80% 样本内 vs 20% 盲测）',
    ros_cs_lb_sub: '点击任意一行可立刻切换查看该因子的分组净值与全池排名',
    ros_cs_rank_title: '最新一期全标的横截面强弱榜（仅研究参考，非下单指令）',
    ros_cs_rank_sub: '同时展示截面动量分、时序动量 (TSMOM) 与真实主动买卖失衡 (OFI)',
    ros_fp_title: '真实逐笔 Footprint 订单流足迹（对标 ATAS）& 价值区偏移（Value Area Migration）',
    ros_fp_sub: '直接读取真实逐笔 aggTrades（非裸 K 估算）：每档红绿热力块=主动卖/主动买失衡，金框=柱内 POC，橙点=止损扫单吸收区；右侧量化前期→近期价值区偏移方向。',
    ros_fp_ready: '逐笔就绪', ros_fp_btn: '拉取最新逐笔 Footprint',
    ros_tree_title: '树模型特征筛查（含真实订单流 / OI / 资金费率 17 维特征）',
    ros_tree_sub: '按时间顺序滚动切分并硬隔离窗口，绝不偷看未来数据；绿条越长代表对预测越有贡献',
    ros_tree_loading: '正在运行防泄漏树模型特征筛查…',
    ros_tree_pdp_cap: '排名前 3 特征 · 数值变化对未来收益的边际影响（bps）',
    ros_fac_ast_title: '单因子 AST 公式体检台（支持真实订单流 / OI / 资金费率字段）',
    ros_fac_ast_sub: '怎么看：综合分 ≥70 为强候选；RankIC 绝对值 > 0.03 才算有预测力；底部相关性 ≥ 0.70 的两个因子只能留一个。',
    ros_fac_btn_save: '存进档案库', ros_fac_btn_cta: '去跑纯数学 CTA →', ros_fac_btn_run: '开始体检',
    ros_fac_ph: '输入因子公式，如 ts_zscore(oi_change_z, 20) 或点击下方模板',
    ros_fac_preset_lbl: '一键套用经典因子：', ros_fac_compass_loading: '正在计算因子雷达评分…',
    ros_fac_scorecard_title: '核心体检成绩单 & 不同行情下的表现',
    ros_fac_scorecard_sub: '一眼判断这个因子是真规律还是碰运气，以及它只在趋势市管用还是震荡市管用',
    ros_fac_regime_ic_cap: '按 4 种市场状态拆分预测力（RankIC）',
    ros_fac_rolling_title: '滚动预测力趋势（Rolling RankIC）',
    ros_fac_rolling_sub: '绿柱越多、蓝线越平稳向上，说明因子长期有效不失效',
    ros_fac_quant_title: '5 档分组收益单调性 & 上涨概率递增检验（Q1 → Q5）',
    ros_fac_quant_sub: '柱体=平均收益(bps)，橙色折线=上涨概率(Hit Rate %)：健康因子应呈现 Q1 → Q5 平均收益与上涨概率同步单调递增',
    ros_fac_triple_title: '三图联动诊断（上：K线+市场状态 / 中：因子打分 / 下：未来实际涨跌 bps）',
    ros_fac_triple_sub: '把因子信号和真实走势上下对齐，肉眼定位什么时候该用、什么时候容易失效',
    ros_fac_corr_title: '多因子相关性去重矩阵（踢掉换皮重复因子）',
    ros_fac_corr_sub: '红越深越正相关、蓝越深越负相关；绝对值 ≥ 0.70 会自动标红提醒二选一',
    ros_fac_corr_btn: '计算相关性', ros_fac_corr_ph: '每行一条因子公式...',
    ros_fac_saved_title: '我的因子档案库（Saved Runs）', ros_fac_saved_sub: '把高分因子存下来留底，随时一键回看复现',
    ros_ftree_title: '树模型评估候选因子库（Factor-Library Nonlinear Evaluator · 带 Embargo 防泄漏）',
    ros_ftree_sub: '把整组候选因子同时喂给防泄漏浅层 GBDT，检验多因子非线性融合相比最强单因子是否真的有样本外正向增益',
    ros_ftree_btn: '运行因子库树模型评估',
    ros_ftree_empty: '点击「运行因子库树模型评估」检验整组预置/自定义因子的非线性协同贡献…',
    ros_reg_title: '市场状态自动识别（4-State HMM 隐马尔可夫模型）',
    ros_reg_sub: '在大样本上自动把行情涂成 4 种色块（绿=上升、红=下跌、灰=震荡、橙=高波剧震），高波阶段应主动降仓避险',
    ros_reg_btn: '重新识别',
    ros_reg_trans_title: '状态切换概率矩阵（行情有多容易变盘）',
    ros_reg_trans_sub: '对角线越接近 100% 说明该状态越持续，非对角线表示转入下一状态的概率',
    ros_reg_split_title: '不同市场状态下的策略盈亏拆账',
    ros_reg_split_sub: '看清策略到底是在趋势市赚钱，还是在震荡市疯狂磨损',
    ros_cta_title: '纯数学多资产 CTA 策略引擎（零 LLM 下单 · 80% 研发 vs 20% 硬锁盲测 OOS）',
    ros_cta_sub: '融合「截面动量 + 时序动量 + 真实订单流 + OI/费率」纯数学合成信号，叠加波动率反比配权与 HMM 高波降杠杆，严查 20% 样本外盲测衰减。',
    ros_cta_btn_llm: '召唤 LLM大模型科研审稿官诊断', ros_cta_btn_run: '运行纯数学 CTA 盲测',
    ros_cta_p_wcs: '截面动量权重 (CSMOM)', ros_cta_p_wts: '时序动量权重 (TSMOM)',
    ros_cta_p_wof: '真实订单流权重 (OFI)', ros_cta_p_woi: '持仓/费率权重 (OI-FR)',
    ros_cta_p_topk: '多空各选 Top K 标的', ros_cta_p_rebal: '调仓间隔 (根 K 线)',
    ros_cta_p_mode: '多空模式', ros_cta_p_hv: '高波降杠杆系数',
    ros_cta_p_band: '换手死区 (No-Trade Band)', ros_cta_p_mtf: '多周期趋势滤波 (MTF)',
    ros_cta_3t_title: '专业 vs 业余鸿沟：裸信号 → 数学风险桥 → 实盘仿真（三级对照）',
    ros_cta_3t_sub: 'Ledoit-Wolf 协方差收缩 + QP 换手惩罚 + HMM 条件风险预算，看清数学风控桥到底砍掉了多少回撤与无效换手',
    ros_cta_btc_title: 'BTC 单跑 vs 非 BTC 多资产 vs 截面×CTA 联合全池（实证对照）',
    ros_cta_btc_sub: '同一套微观 CTA 规则横向实测：验证主锚定资产与高弹性多资产分散池的真实收益回撤差异',
    ros_cta_curve_title: '纯数学 CTA 三级净值曲线（黄虚线=裸信号 · 绿线=+数学风险桥 · 蓝实线=+实盘仿真 · 右侧淡影=20% 盲测 OOS）',
    ros_llm_title: 'LLM大模型科研审稿官诊断书（LLM 只读辅助分析 · 严禁替代数学下买卖单）',
    ros_llm_sub: '把上面的真实数据富度、截面 IC、80/20 盲测衰减与损耗拆解喂给已配置的大模型，用大白话帮你揪出过拟合与改进方向',
    ros_llm_btn: '生成 / 刷新 LLM大模型诊断书',
    ros_llm_empty: '点击「生成 / 刷新 LLM大模型诊断书」，调用你已配置的 LLM（或内置统计审稿专家）输出只读复盘报告。',
    ros_disp_title: 'LLM大模型中央科研调度台',
    ros_disp_idle: '待命中 · 7×24 无人值守巡航',
    ros_disp_auto: '7×24 自动巡航',
    ros_disp_run: '立即运行',
    ros_disp_collapse: '收起',
    ros_disp_toggle_incubate: 'LLM大模型自动孵化新因子',
    ros_disp_toggle_shadow: '过审自动影跑同步',
    ros_disp_live_guard: '实盘人工审批锁 · LLM大模型永不触碰实盘下单键',
    ros_fac_dist_title: '单因子入库前分布体检（直方图 · 跨期 PSI 漂移 · 0.5 半衰期持续性）',
    ros_fac_dist_sub: '先看分布健康度与半衰期再看 IC：PSI < 0.10 才稳健；半衰期直接决定策略调仓步长，超短信号仅宜做门控或交互',
    ros_fac_hist_title: '24 柱数值分布直方图（P01–P99 截尾）',
    ros_fac_psi_title: '跨期分布稳定性（PSI 漂移审计）',
    ros_fac_acf_title: '多滞后自相关与 0.5 半衰期衰减曲线',
    ros_fac_dist_loading: '待计算',
    ros_btn_sync_wh: '同步富数据仓',
    ros_btn_compact_wh: '压缩维护',
    ros_wh_loading: 'DuckDB 读取中…',
    ros_cta_cost_title: '实盘损耗拆解 & 最新纯数学模拟配仓（研究快照）',
    ros_cta_reg_title: '纯数学 CTA · 4 种市场状态分账表',
    tt_mkt_crypto: '加密市场', tt_mkt_tradfi: '美股市场', tt_mode_paper: '模拟盘', tt_mode_live: '实盘通道',
    tt_btn_reset: '重置模拟金', tt_btn_refresh: '刷新', tt_pane_price: '价格走势', tt_pane_vol: '成交量', tt_pane_ind: '技术指标',
    tt_ticket_title: '独立下单面板', tt_side_buy: '买入', tt_side_sell: '卖出', tt_type_limit: '限价委托', tt_type_market: '市价委托',
    tt_ph_price: '委托价格', tt_ph_amount: '委托数量', tt_tab_orders: '挂单', tt_tab_positions: '持仓', tt_tab_fills: '成交',
    tt_ob_title: '实时买卖盘口', tt_tr_title: '最新逐笔成交', tt_col_price: '价格', tt_col_amount: '数量', tt_col_total: '累计额', tt_col_time: '时间',
    tt_live_modal_title: '实盘委托二次风控确认', tt_live_modal_desc: '即将发送真实资金委托，请核对标的与数量。',
    tt_live_modal_ph: '请输入标的代码确认（如 NVDA / BTCUSDT）', tt_live_modal_chk: '我已确认这是真实资金实盘委托，且已核对方向、价格与风险上限。',
    tt_live_modal_cancel: '取消', tt_live_modal_confirm: '确认发送实盘委托',
    part_crypto_trade: '行情与交易', part_crypto_quant: '量化与风控',
    nav_grp_tradfi: '传统金融 (Schwab / IBKR)', nav_grp_crypto: '加密综合平台 (Binance / Bybit / OKX)', nav_crypto_ops: '合约风控与 Alpha-X',
    nav_grp_pred: '预测市场 (Polymarket / Binance)',
    nav_grp_start: '0 · 总览与起点',
    nav_overview: '设置总览',
    nav_grp_markets: '2 · 三大市场策略与风控',
    set_hub_title: '设置总览与全链路配置地图',
    set_hub_sub: '按「安全防线 → 外部通道 → 三大市场策略风控 → 算力与运维」四阶段直观管理整套量化终端，所有关联配置一键直达。',
    set_related_lbl: '关联设置：',
    set_rel_hw_quota: '调节 CPU / GPU 算力配额',
    nav_prediction: '预测策略与风控',
    pred_sec_markets: '事件盘口与定价',
    pred_sec_ledger: '账本与活跃持仓',
    pred_sec_engine: '多支柱与套利引擎',
    pred_sec_livegate: '实盘门禁与风控',
    btn_pred_open_settings: '预测设置',
    pred_gate_card_title: 'CLOB 实盘 5 重门禁 & EIP-712 风控体检',
    pred_gate_card_sub: '实盘前必须完成 100 笔模拟校准、Brier 达标与安全金库解封',
    pred_pillar_card_title: '五大支柱独立记账与统计检验效力',
    pred_pillar_card_sub: '物理隔离套利/尾盘债息与方向性 Brier，实时输出配对 Bootstrap 置信区间与所需样本量',
    btn_pred_view_full_gate: '查看完整 EIP-712 门禁明细',
    lbl_pred_rf_rate: '无风险机会成本基准年化 (%)',
    desc_pred_rf_rate: '套利、Deribit 与尾盘债息策略扣除滑点与争议贴水后的年化收益率，必须严格跑赢该门槛。',
    lbl_pred_short_shadow: '5m/15m 加密短线降级为零资金影子对照组',
    desc_pred_short_shadow: '推荐开启：在 Route A 模式下仅记录 5m/15m 模型与市场校准 Brier 对照，不占用模拟资金。',
    crypto_logs_title: '加密货币复盘归因与实时运行日志',
    crypto_logs_sub: 'Alpha-X 合约成交归因 · 实时风控拦截记录 · LLM大模型风险灯事件审计',
    btn_refresh_logs: '刷新日志',
    pred_cfg_title: '预测市场策略与风控设置',
    pred_cfg_sub: '独立管控 Polymarket CLOB 与 Binance 预测市场的策略模式、Edge 定价门槛、分数凯利仓位、7×24 自动巡航与单日亏损熔断红线。',
    pred_cfg_grp_engine: '1 · 渠道与核心策略引擎',
    lbl_pred_provider: '活跃预测交易渠道',
    desc_pred_provider: '选择预测市场的行情与实盘通道（Polymarket CLOB 链上盘口或 Binance 预测事件通道）。',
    lbl_pred_alpha_mode: '定价与策略引擎模式',
    desc_pred_alpha_mode: '推荐使用 Route A 多支柱事件预测（Deribit 期权曲面 + 宏观慢盘 LP + 跨支柱风控）。',
    lbl_pred_profile: '风险与出手档位',
    desc_pred_profile: '狙击精选档提高胜率与赔率过滤门槛；均衡分散档适度放宽以覆盖更多宏观与期权事件。',
    lbl_pred_horizon: '默认事件周期视图',
    desc_pred_horizon: '控制进入预测工作台时默认聚焦的事件到期窗口。',
    pred_cfg_grp_sizing: '2 · 资金池、Edge 门槛与凯利仓位',
    lbl_pred_paper_cap: '预测模拟盘初始本金 (USD)',
    desc_pred_paper_cap: '用于独立预测模拟账本初始资金（默认 $1,000，重置账本后立即生效）。',
    lbl_pred_max_stake: '单笔最大下注金额上限 (USD)',
    desc_pred_max_stake: '硬性限制单场事件单次建仓名义本金，防止极端黑天鹅事件单笔重创。',
    pred_cfg_grp_auto: '3 · 7×24 自动巡航与止盈风控闸门',
    lbl_pred_auto_en: '开启 7×24 预测自动巡航引擎',
    desc_pred_auto_en: '持续扫描期权曲面与 CLOB 盘口，满足 Edge 与风控门禁时自动在模拟/实盘轨执行。',
    lbl_pred_auto_cadence: '自动巡航扫描周期 (秒) / 自动建仓 Edge (%)',
    desc_pred_auto_cadence: '控制后台自动巡航轮询间隔（1–300 秒）及自动建仓触发的最低净优势门槛。',
    lbl_pred_limits: '最大并发持仓事件数 / 单日亏损熔断 (%)',
    desc_pred_limits: '限制同时持有的未结算事件总数，以及当日亏损触及该比例时强制停单。',
    lbl_pred_early_tp: '提前止盈概率阈值 (0.55–0.99)',
    desc_pred_early_tp: '持仓事件胜率涨至该值（如 0.95 = 95¢）时自动提前落袋锁利，释放资金周转。',
    lbl_pred_req_clob: '强制要求 CLOB L2 真实盘口深度',
    desc_pred_req_clob: '推荐开启：仅在读取到实时 CLOB L2 吃单深度后才允许建仓，杜绝脱离真实流动性的虚高定价。',
    lbl_pred_mid_sl: '允许事件结算前盘中提前止损',
    desc_pred_mid_sl: '默认关闭（持有至结算或提前止盈）；开启后赔率剧烈反向时触发盘中减损。',
    btn_save_pred_cfg: '保存预测市场策略与风控',
    btn_pred_goto_venue: '配置 Polymarket / Binance 凭据',
    btn_pred_reset_cfg: '恢复预测默认参数',
    cops_title: '衍生品风控与 Alpha-X 引擎配置',
    cops_sub: '独立于传统金融证券轨，专为 Binance / Bybit / OKX 永续合约与 Polymarket 预测市场配置的逐仓风控、Maker 挂单与执行参数。',
    cops_grp_profile: '执行风控画像与初始本金',
    lbl_cops_profile: '风险执行画像 (Risk Profile)',
    desc_cops_profile: '标准稳健档限制单笔风险 ≤ 1.5%；积极进取档开启高凸性盈亏比与更大仓位弹性。',
    lbl_cops_cap: 'Alpha-X 模拟初始本金 / 实盘合约上限 (USDT)',
    desc_cops_cap: '模拟初始本金由用户自主设定（默认 $10,000，支持 $20–$1,000,000）；右侧为实盘资金硬上限。',
    lbl_crypto_cap_short: '初始本金 $',
    lbl_cops_lev: '逐仓杠杆上限 / 单笔最大风险 (%)',
    desc_cops_lev: '优先 ISOLATED 逐仓隔离与服务端标记价止损，默认推荐 3x / 沙盒 10x，开启高倍沙盒后遵守交易所 1x–125x 合规上限（强平缓冲 >=2.2x）。',
    cops_grp_exec: 'Maker 费率优化、保本追踪与预测参数',
    lbl_cops_maker: 'Maker Post-Only 挂单入场优先',
    desc_cops_maker: '以挂单费率 (0.02%) 替代吃单费率 (0.05%)，降低高频周期约 60% 手续费摩擦。',
    lbl_cops_trail: '保本触发倍数 (R) / 追踪止盈 ATR 乘数',
    desc_cops_trail: '浮盈达设定 R 倍自动上移止损至成本保本位，2.2R 分批锁利后按 ATR 移动追踪。',
    lbl_cops_pred: '预测市场最小 Edge (%) / 凯利缩放系数',
    desc_cops_pred: 'Polymarket 仅在净定价优势超过门槛时发单，分数凯利上限 0.50。',
    btn_save_cops: '保存加密衍生品与 Alpha-X 配置',
    sec_crypto_title: '衍生品与多空执行引擎',
    pill_iso_lock: 'ISOLATED 逐仓隔离 · 服务端标记价止损',
    lbl_lev_short: '逐仓倍数', btn_100x_blocked: '超限拦截', pill_zero_liq: 'Maker 优先', btn_crypto_scan: '刷新行情矩阵', btn_crypto_scan_ai: 'LLM大模型催化复核',
    btn_crypto_paper_step: '执行 Alpha-X 周期', btn_crypto_paper_reset: '重置模拟账户',
    kpi_fut_eq: 'Alpha-X 账户净值 (USDT)', kpi_fut_upnl: '未实现盈亏 / 累计收益率',
    kpi_fut_fee: '交易费率摩擦 / 胜率归因', kpi_fut_universe: '交易所在线合约覆盖',
    card_omni_scan_title: '衍生品微观结构与量化评分矩阵',
    card_omni_scan_sub: '资金费率 · 持仓量四象限 · 主动成交 CVD · 期权偏度 · 严格零未来函数',
    pool_crypto_major: '永续主流合约', pool_tradfi_perps: '传统资产映射永续', pool_binance_alpha: '链上 Alpha 观察池',
    lbl_scope_short: '模拟/实盘执行池', scope_crypto_only: '仅加密主流', scope_tradfi_only: '仅传统映射', scope_both: '加密+传统联合',
    btn_lev_auto: '自适应',
    empty_crypto_scan: '点击上方「刷新行情矩阵」实时拉取当前交易所永续资金费率、持仓量与微观结构指标。',
    card_tradfi_kline_title: '美股多周期专业 K 线终端',
    card_tradfi_kline_sub: '支持滚轮缩放 / 拖拽平移 / 十字准星 · 自动叠画持仓均价、止损线与真实买卖点',
    card_crypto_kline_title: '加密衍生品专业 K 线终端',
    card_crypto_kline_sub: '1s WS 实时跳动 · 实时叠画 Alpha-X 入场均价 / 止损 / 保本 / 止盈 / 逐仓强平线与开平仓箭头',
    kline_loading: '加载中…',
    kline_btn_refresh: '刷新',
    kline_btn_fullscreen: '全屏',
    kline_btn_go: '看图',
    kline_ind_pos: '仓位/买卖点',
    kline_ind_pos_crypto: '止损/强平线',
    kline_ph_tradfi: '输入美股代码 如 NVDA',
    kline_ph_crypto: '输入合约 如 ETHUSDT',
    ksrc_group_title: 'K 线数据源与自定义行情接入',
    ksrc_group_badge: '双市场独立',
    ksrc_fallback_lbl: '主源失败时自动容错回退',
    ksrc_fallback_desc: '开启后若所选源短暂超时或地区受限，自动切至备选公共源避免空图；关闭则严格锁定指定数据源。',
    ksrc_tradfi_title: '传统金融 K 线源',
    ksrc_crypto_title: '加密衍生品 K 线源',
    ksrc_select_lbl: '行情数据源',
    ksrc_opt_tradfi_auto: '自动优选（券商实时 → Yahoo 双主机）',
    ksrc_opt_schwab: '嘉信理财 Schwab API',
    ksrc_opt_ibkr: '盈透证券 IBKR Gateway',
    ksrc_opt_yahoo: 'Yahoo Finance v8（免密钥）',
    ksrc_opt_twelvedata: 'Twelve Data API（需 Key）',
    ksrc_opt_polygon: 'Polygon.io API（需 Key）',
    ksrc_opt_crypto_auto: '自动优选（原所永续 → 免451镜像 → 映射源）',
    ksrc_opt_bn_fut: 'Binance U 本位永续 (fapi)',
    ksrc_opt_bn_vision: 'Binance 全球公共镜像（免 451）',
    ksrc_opt_bybit: 'Bybit V5 永续',
    ksrc_opt_okx: 'OKX V5 永续',
    ksrc_opt_custom: '自定义 HTTP JSON 端点',
    ksrc_url_lbl: '自定义端点 URL 模板',
    ksrc_url_hint: '支持占位符 {symbol}、{interval}、{limit}；仅放行 HTTPS 或本机 127.0.0.1 / localhost。',
    ksrc_fmt_lbl: 'JSON 响应格式',
    ksrc_fmt_auto: '自动识别（兼容 4 种主流格式）',
    ksrc_fmt_ohlcv: '标准对象数组 ({t,o,h,l,c,v})',
    ksrc_fmt_array: '交易所二维数组 ([ts,o,h,l,c,v])',
    ksrc_fmt_udf: 'TradingView UDF 列式 ({t:[],c:[]})',
    ksrc_auth_lbl: '鉴权 Header / 参数',
    ksrc_key_lbl: 'API Key / Token（加密托管）',
    ksrc_key_ph: '留空则保持已存密钥不变',
    ksrc_btn_test_tradfi: '测试美股源',
    ksrc_btn_test_crypto: '测试加密源',
    ksrc_btn_clear_key: '清除密钥',
    ksrc_btn_save: '保存 K 线数据源并刷新图表',
    card_fut_pos_title: 'Alpha-X 双向持仓、1.2R 保本止损与 MFE/MAE 归因',
    card_fut_pos_sub: '四体制路由 · 服务端标记价止损 · 2.2R 阶梯追踪止盈',
    empty_fut_pos: '当前空仓，等待满足高盈亏比体制信号后自动按 Maker 限价入场。',
    card_lev_audit_title: '杠杆压力测试与费率摩擦矩阵',
    card_lev_audit_sub: '基于实盘历史波动率测算强平距离、双边交易费率与尾部破产概率',
    btn_run_lev_audit: '重算压力测试矩阵', empty_lev_audit: '正在加载杠杆压力测试矩阵…',
    card_crypto_hyp_title: '加密衍生品全自动假设演化台账',
    card_crypto_hyp_sub: '严格收盘 1h K线 · 隔离沙盒 + Prefix Invariance 零未来证明 · Benchmark Zoo + DSR 衰减淘汰',
    btn_evolve_hyp: '立即演化重验 ($0)', empty_crypto_hyp: '正在同步加密永续全自动假设演化台账…',
    card_pulse_arb_title: 'PrismPulse 跨三所套利与微结构拆单台',
    card_pulse_arb_sub: 'Binance / Bybit / OKX 永续费率基差套利 · Almgren-Chriss 最优冲击拆单与 Micro-Price 定价',
    lbl_pulse_notional: '拆单金额 $',
    btn_run_pulse_arb: '扫描三所费率套利 ($0)',
    empty_pulse_arb: '点击「扫描三所费率套利 ($0)」实时扫描 Binance / Bybit / OKX 费率差并生成 Almgren-Chriss 最优分片拆单时间表。',
    sec_pred_title: 'Polymarket 预测市场',
    pill_pred_method: '盲测先验 · 贝叶斯 Brier 校准 · 二元分数凯利',
    btn_pred_scan: '刷新盘口', btn_pred_scan_ai: 'LLM大模型深度校准', btn_pred_best_bet: '一键最优下注',
    kpi_pred_eq: '模拟账户净值', kpi_pred_brier: '预测精准度 (Brier)', kpi_pred_edges: '当前可出手信号', kpi_pred_live_cap: '实盘解锁进度',
    card_pred_table_title: 'Polymarket 活跃合约校准矩阵',
    card_pred_table_sub: '盲测先验估计与市场隐含赔率定价差（Δ = p_hat - m）',
    empty_pred_scan: '点击「扫描市场定价偏差」实时拉取高流动性二元合约与分数凯利配置。',
    card_pred_pos_title: '预测合约模拟仓位与 Brier 结算账本',
    card_pred_pos_sub: '物理隔离独立账本 · Brier Score 样本外校准追踪',
    empty_pred_pos: '当前无活跃预测合约持仓。',
    pill_exec_paper: '模拟盘 · 虚拟资金',
    desc_exec_paper: '当前仅执行虚拟撮合，绝不触碰真实资金账户。',
    btn_arm_live: '开启实盘自动下单',
    btn_view_simple: '切换极简视图',
    btn_quick_guide: '30 秒看懂',
    btn_hide: '收起',
    qg_title: '30 秒看懂 PrismQuant 怎么用',
    qg_1_t: '1. 选市场（点右上「操作台设置」）',
    qg_1_d: '选嘉信/IBKR 进入传统美股；选币安/Bybit/OKX 自动切换为加密合约、美股永续与预测市场。',
    qg_2_t: '2. 看资金（模拟盘 vs 实盘）',
    qg_2_d: '默认运行模拟盘（虚拟资金零风险）；下方「实盘持仓风控雷达」100% 只读展示你真实账户。',
    qg_3_t: '3. 开实盘（点上方实盘开关）',
    qg_3_d: '验证策略满意后，点「开启实盘自动下单」，设好硬上限（如 $55/$100）并输入确认短语解锁。',
    qg_4_t: '4. 遇险急停（右上红色 KILL）',
    qg_4_d: '随时点击 KILL 瞬间禁止一切自动开仓并自动切回模拟盘；策略库里可一键解锁全部已注册策略。',
    pred_hor_near: '近期活跃 (≤60天)',
    pred_hor_all: '全部市场',
    pred_hor_5m15m: '5m/15m 加密涨跌',
    pred_hor_binance: '币安预测',
    pred_clob_badge: 'CLOB L2 实时深度 · BSM/LLM 校准',
    pred_auto_standby: '自动交易未开启',
    pred_auto_start: '开启自动交易',
    pred_search_ph: '搜索 BTC / 5m / ETH / Fed…',
    pred_auto_summary: '自动交易未开启：开启后每秒自动盯盘 5m/15m 盘口，按 CLOB 扣滑点净优势建仓并自动止盈结算。',
    btn_manuals: '手册与命令',
    nav_manuals: '命令与实盘手册',
    nav_updates: '软件更新 (GitHub)',
    nav_about: '关于系统',
    lbl_aurora_style: '动态流光背景风格',
    desc_aurora_style: '自由切换 6 套光学流光配色或纯净极简背景，点击即刻无刷新生效（浅色/深色双主题自适应）。',
    aurora_prism: '棱镜极光',
    aurora_ocean: '深海冰川',
    aurora_emerald: '翡翠幽林',
    aurora_sunset: '落日琥珀',
    aurora_violet: '星云紫晶',
    aurora_minimal: '纯净极简',
    pred_hor_events: '事件预测 · 期权曲面',
    pred_flt_all: '全部匹配事件',
    pred_flt_edge: '仅看正 Edge',
    about_update_active: '已接入 GitHub 更新通道 · 支持 Releases/Commits 双轨检测、ETag 零配额轮询与安全快进拉取。',
    about_upd_section: '软件更新 · GitHub 通道',
    about_upd_card_title: '版本检测与安全快进升级',
    about_upd_btn_check: '立即检查更新',
    about_upd_btn_apply: '一键安全拉取更新',
    about_upd_btn_release: '查看发布详情 ↗',
    about_upd_btn_cfg: '通道与高级配置 ▾',
    about_upd_private_tip: '公开仓库免 Token 即可检测与拉取；如需提高 API 速率配额或访问受限仓库，可在下方加密托管只读 GitHub PAT（仅需 Contents: Read-only）。',
    about_upd_lbl_repo: 'GitHub 仓库 (owner/repo)',
    about_upd_lbl_branch: '追踪分支 (Branch)',
    about_upd_lbl_channel: '更新追踪通道',
    about_upd_lbl_poll: '后台自动检测间隔（分钟）',
    about_upd_lbl_token: 'GitHub 访问 Token (PAT · 可选)',
    about_upd_btn_clear_tok: '清除 Token',
    about_upd_tok_ph: '粘贴 github_pat_...（留空保持已加密托管的 Token 不变）',
    about_upd_sw_auto: '启用后台定时 ETag 自动检测（零配额）',
    about_upd_sw_notify: '发现新版本时推送至通知中心',
    about_upd_btn_save: '加密保存更新设置',
    about_title: '关于系统',
    about_sub: '本地优先的开源量化研究与交易操作系统 · 架构声明、仓库信息与法律风险告知。',
    about_powered_by: '基于 Lumen OS 2.0',
    about_tagline: '本地优先 · 纯数学 CTA × Alpha-X 执行内核 · 零信任金库 PrismVault · 只读 LLM大模型科研共驾',
    about_repo_section: '仓库与系统信息',
    about_lbl_repo: '官方开源仓库 (GitHub)',
    about_btn_copy_repo: '复制地址',
    about_btn_evidence: '证伪账本 ↗',
    about_lbl_org: '研发组织',
    about_lbl_arch: '核心底层架构',
    about_lbl_license: '开源许可协议',
    about_lbl_update_plan: '软件自动更新',
    about_update_later: '在线自动更新系统暂未启用，将于后续正式版本中重新设计接入。',
    about_copyright_section: '版权声明与开源边界',
    about_copyright_body: '本软件的系统工程框架、Lumen OS 2.0 研究台与通用数学骨架依据 Apache License 2.0 协议开源分发，二次分发或修改须保留原始版权声明与许可条款。私有实盘模型指纹、训练记录与专属策略参数指纹不随公开仓库分发，并保留全部独立知识产权。',
    about_legal_section: '法律与金融风险声明',
    about_legal_head: '重要风险提示（请务必阅读）',
    about_legal_body_1: '1. 非投资建议声明：PrismQuant 及其内置的 Lumen OS 2.0、回测引擎与 LLM大模型只读分析工具仅供定量金融研究、软件工程学习与模拟盘测试之用，不构成任何形式的投资建议、收益保证、交易邀约或证券/衍生品推销。',
    about_legal_body_2: '2. 市场与杠杆风险：证券、加密永续合约及链上预测市场存在剧烈波动、流动性枯竭、滑点偏差及极端行情下全部本金亏损的风险；任何历史回测、样本外测试或模拟盘表现均不代表未来实际收益。',
    about_legal_body_3: '3. 责任边界与合规义务：本软件按“现状 (AS IS)”提供，不作任何明示或默示担保。用户应自行确认并遵守所在司法辖区的金融与税务法律法规；所有 API 密钥授权、风控参数设定及实盘交易决策均由用户独立做出并自行承担全部财务与法律后果，开发者及贡献者不对任何直接、间接或附带损失承担责任。',
    upd_title: '软件更新与 GitHub 实时接口',
    upd_sub: '完全由你自主控制是否开启 GitHub 更新检测、是否接收通知提醒及是否启用实时 Webhook 推送；关闭后零外网请求，实盘模式下硬拦截自动覆盖代码。',
    upd_status_title: '当前版本与远端更新状态',
    upd_btn_check: '立即检查更新',
    upd_btn_apply: '一键安全拉取更新 (git pull --ff-only)',
    upd_btn_open_gh: '查看 GitHub 发布页 ↗',
    upd_toggles_title: '更新接收与通知偏好（独立自主开关）',
    upd_lbl_enabled: '启用 GitHub 后台自动更新检测',
    upd_hint_enabled: '关闭时完全零外网请求；开启后按设定间隔采用 ETag 条件请求低配额检测。',
    upd_lbl_notify: '接收新版本实时通知提醒',
    upd_hint_notify: '关闭后即使检测到更新也不会向通知中心弹窗打扰，仅保留在此页面手动查阅。',
    upd_lbl_webhook: '启用 GitHub Webhook 秒级实时推送入口',
    upd_hint_webhook: '默认关闭；开启并配置下方 Webhook Secret 后，可强制 HMAC-SHA256 验签接收 release / push 事件。',
    upd_source_title: 'GitHub 仓库、双通道与加密凭据',
    upd_lbl_channel: '更新追踪通道',
    upd_hint_channel: '在稳定发行版 Releases 与分支最新 Commits 提交之间自由切换。',
    upd_lbl_repo: 'GitHub 仓库 (owner/repo)',
    upd_hint_repo: '支持直接粘贴仓库地址或 owner/repo；留空自动读取本机 git origin。',
    upd_lbl_branch: '跟踪分支 (Commits 通道)',
    upd_hint_branch: '选择 Commits 通道时监测的目标分支名称（如 master / main）。',
    upd_lbl_poll: '自动检查间隔 (分钟 · 5~1440)',
    upd_hint_poll: '后台低频轮询周期，命中 ETag 304 零配额消耗。',
    upd_lbl_token: 'GitHub Personal Token（可选 · 加密托管）',
    upd_lbl_wh_secret: 'Webhook HMAC Secret（开启推送必填）',
    upd_btn_clear: '清除',
    upd_wh_endpoint_lbl: 'Webhook 接收路径：',
    upd_btn_copy_wh: '复制接收地址',
    upd_btn_save: '保存更新设置',
    btn_close: '关闭',
    pred_mode_paper_pill: '模拟盘 · 虚拟资金 ($1,000)',
    pred_mode_paper_desc: '当前为 Polymarket 模拟盘（CLOB L2 实盘深度扣滑点撮合，绝不消耗真实 USDC）。',
    btn_pred_live_on: '开启预测实盘自动下注',
    btn_open_live_manual: '实盘交易手册',
    schwab_oauth_title: 'Charles Schwab (嘉信理财) OAuth2 一体化授权 / 每 7 天续期',
    schwab_oauth_s1_lbl: '第 1 步：生成嘉信官方登录授权链接',
    schwab_oauth_s1_desc: '系统将自动使用已加密保存（或上方刚填入）的 Client ID / Secret 生成一次性授权网址并在新标签页打开，完成登录后浏览器将跳转至 https://127.0.0.1/?code=...（提示无法连接属正常现象，切勿刷新）。',
    schwab_oauth_s1_btn: '生成并打开嘉信登录页',
    schwab_oauth_open_link: '手动打开授权链接 ↗',
    schwab_oauth_s2_lbl: '第 2 步：粘贴浏览器回跳的完整网址完成令牌加密保存',
    schwab_oauth_s2_desc: '将地址栏完整的 https://127.0.0.1/?code=... 粘贴到下方（以密码掩码保护，绝不写入明文日志），点击完成授权并自动做 SPY 只读连通校验。',
    schwab_oauth_cb_ph: '粘贴 https://127.0.0.1/?code=... 完整回调网址',
    schwab_oauth_s2_btn: '完成授权并校验连通',
    pred_cred_title: '预测市场实盘轨道与凭据（Polymarket / 币安预测）',
    pred_prov_poly: 'Polymarket CLOB (Polygon)',
    pred_prov_binance: '币安 Web3 预测 (SAPI)',
    pred_poly_key_lbl: 'Polymarket Polygon 钱包私钥 (polymarket_private_key)',
    pred_poly_key_desc: '用于 Polygon 链上 Polymarket CLOB 的 EIP-712 订单签名。仅加密托管于本地 PrismVault，封存或点击 KILL 时自动原地清零内存。',
    pred_poly_funder_lbl: 'Polymarket 代理/资金钱包地址（可选）',
    pred_poly_funder_desc: '若使用 Polymarket 邮箱/代理合约账户存放 USDC，请填写 Proxy/Funder 地址；EOA 钱包直连可留空。',
    pred_poly_funder_ph: '0x...（EOA 直连可留空）',
    pred_cred_save: '保存预测轨道与私钥',
    pred_cred_clear: '清除已存私钥',
    pred_bn_title: '复用币安 API 密钥（需勾选 PREDICTION_TRADE 权限）',
    pred_bn_desc: '直接复用上方 Binance 渠道的 API Key / Secret 访问 /sapi/v1/w3w/wallet/prediction/*，无需导入任何 Polygon 私钥。先点击下方只读探针核实账号下的预测钱包、余额与盘口。',
    pred_bn_probe_btn: '只读探测币安预测钱包与市场 ($0)',
    pred_bn_save_track: '设为默认预测实盘轨道',
    pred_bn_go_venue: '去配置币安 API',
    man_title: '命令行速查与实盘交易手册',
    man_sub: '全站已全面转向跨平台标准 CLI 命令（零 .bat 脚本残留）；每条命令支持一键复制，开启任何渠道实盘前必须先阅读《实盘交易手册》。',
    man_tab_cli: '命令行启动与运维手册',
    man_tab_live: '实盘交易手册（必读）',
    man_cli_path_hint: '项目文档：docs/USER_MANUAL.md · CLI 操作台内支持 commands / schwab auth / live-manual',
    man_btn_go_schwab: '前往重新授权嘉信 (OAuth2)',
    man_loading_cli: '正在加载命令行速查手册…',
    man_tab_tutorial: '新手从零教程',
    man_tut_path_hint: '项目文档：docs/BEGINNER_TUTORIAL.md · CLI 操作台支持 tutorial 指令',
    man_btn_go_venue: '去配置交易渠道',
    man_btn_go_vault: '去初始化安全金库',
    man_loading_tut: '正在加载《新人从零使用教程》…',
    man_live_path_hint: '项目文档：docs/LIVE_TRADING_MANUAL.md',
    man_ack_pending: '尚未签署已读',
    man_loading_live: '正在加载《实盘交易手册》…',
    live_man_gate_title: '必读前置：《PrismQuant 实盘交易手册》',
    live_man_gate_desc: '开启实盘前请先阅读风险说明与操作清单，资金上限完全由你自主设定。',
    live_man_pill_wait: '待阅读',
    live_man_btn_read: '阅读手册',
    live_man_ack_chk: '我已完整阅读并理解《实盘交易手册》（docs/LIVE_TRADING_MANUAL.md）',
    live_man_modal_title: '实盘交易手册与风险须知',
    live_man_scroll_hint: '请向下滚动至手册底部以启用确认按钮。',
    live_man_btn_confirm: '确认已完整阅读',
    notif_title: '通知中心',
    notif_dnd_off: '弹窗开启',
    notif_dnd_on: '已静音',
    notif_clear: '清空',
    notif_f_all: '全部',
    notif_f_trade: '交易',
    notif_f_risk: '风控',
    notif_f_system: '系统',
    notif_empty: '暂无通知事件，新成交、风控与系统动态将实时推送至此。',
    pred_resolved_zero: '0 已结算',
    pred_gate_zero: '0 / 100 笔校准',
    pred_tab_positions: '活跃持仓',
    pred_tab_settled: '已结算 & Brier',
    pred_tab_autolog: '自动交易日志',
    pred_tab_calibration: '5m 回测 & 校准实验室',
    pred_tab_arbitrage: '组合套利雷达',
    pred_tab_routea: 'Route A 多支柱',
    survival_card_title: '生存优先 · 容错边际与反手痒纪律',
    survival_loading: '正在审计三市场杠铃隔离与摩擦税…',
    survival_collapse: '收起',
    survival_expand: '展开',
    industrial_card_title: '工业量化底座 · L2 正交组合 · L3 知识库 · L4 体制守门',
    industrial_hint_collapsed: '默认折叠以零开销运行 · 点击展开查看海龟 CTA、协整配对、延迟压测与知识库研究',
    pred_tab_prismmake: 'PrismMake 做市',
    pred_tab_prismmind: 'PrismMind 研投 OS',
    pred_tab_autopilot: '全自动调度中心',
    pred_tab_livegate: 'CLOB 实盘门禁 & EIP-712',
    btn_autopilot_top: '调度中心',
    card_pred_engine_title: '预测量化引擎与实盘工作台',
    card_pred_engine_sub: '高频做市 · 防幻觉 5-Agent 研投 · 校准回测 · 组合套利 · 实盘 5 重门禁',
    empty_pred_engine: '正在同步 PrismMake 高频做市与 PrismMind 防幻觉研投引擎…',
    btn_lab_autopilot: '美股调度中心',
    autopilot_modal_title: '分区全自动调度中心',
    autopilot_modal_sub: '按当前所在市场独立调度与管理后台 7×24 全自动引擎',
    autopilot_modal_loading: '正在连接分区全自动调度引擎…',
    pred_strat_sniper: '85%+ 黄金狙击',
    pred_strat_balanced: '平衡套利',
    btn_pred_reset: '重置',
    lbl_unlock_all_strat: '允许全部已注册策略接入实盘',
    desc_unlock_all_strat: '开启后，策略库中全部已注册策略均解除「仅模拟盘」限制，可在开启实盘自动下单后直接驱动真实交易（仍受资金上限与硬止损保护）。',
    lbl_cops_ws: '秒级 WebSocket 实时盘口与 1s 止损盯市',
    desc_cops_ws: '直连交易所公共 WebSocket 盘口与主动成交流，实现亚秒级保本/硬止损触发（无额外 API 频次消耗）。',
    live_modal_title: '解锁实盘自动下单',
    live_modal_warn: '开启后引擎将使用真实账户资金按策略信号自动委托，任何时刻点击右上角 KILL 可立即急停并切回模拟盘。',
    live_modal_cap_lbl: '当前渠道实盘资金上限 (USD / USDT，可自由设定)',
    live_modal_unlock_all: '同时解锁策略库全部已注册策略允许接入实盘',
    live_modal_ack_risk: '我已知晓真实交易存在亏损风险，并确认已核对止损与资金上限',
    live_modal_phrase_lbl: '请输入「确认实盘」或「CONFIRM LIVE」',
    live_modal_phrase_ph: '确认实盘 / CONFIRM LIVE',
    btn_cancel: '取消',
    btn_confirm_live: '确认解锁实盘自动下单',
    vault_badge_unset: '基础加密',
    vault_badge_locked: '金库 · 急停锁死',
    vault_badge_sealed: '金库 · 已封存',
    vault_badge_unsealed: '金库 · 已解锁',
    nav_security_vault: '安全金库与 MFA',
    sv_title: '安全金库与 MFA',
    sv_sub: '四要素零信任密码学金库：离线 Authenticator 二维码 MFA + 交易密码 / 安全问题 / 本地 .pqkey 安全密钥三槽独立封装，实盘 API Key 封存态内存清零、急停强认证恢复与防篡改哈希链审计。',
    sv_grp_vault: '四要素实盘金库向导与状态管控',
    sv_step1_title: '1. 设置实盘交易主密码（>= 10 位且包含字母与数字）',
    sv_step1_desc: '用于加密封装实盘密钥主槽；不会影响模拟盘与只读看板使用。',
    sv_ph_pwd: '输入主交易密码（至少10位字母+数字）',
    sv_ph_pwd2: '再次确认交易主密码',
    sv_step2_title: '2. 设置两道交易安全问题（支持自定义修改题干）',
    sv_step2_desc: '用于忘却主密码或急停强锁恢复时的备选认证槽；支持中英文答案，点击右侧眼睛图标可随时隐藏防肩窥。',
    sv_ph_q1: '安全问题 1',
    sv_ph_ans1: '问题 1 答案（支持中文/英文，不区分首尾空格）',
    sv_ph_q2: '安全问题 2',
    sv_ph_ans2: '问题 2 答案（支持中文/英文，不区分首尾空格）',
    sv_step3_title: '3. 生成离线 Authenticator 二维码与 .pqkey 安全密钥',
    sv_step3_desc: '二维码由本地 SVG 离线生成，密钥绝不经过外网；请使用 Google Authenticator / Microsoft Authenticator 扫码，并下载保存 .pqkey 恢复文件。',
    sv_btn_gen_qr: '生成离线 Authenticator 二维码与 .pqkey 安全密钥',
    sv_lbl_b32: 'Authenticator Base32 密钥（无法扫码时可手动输入）',
    sv_btn_copy: '复制',
    sv_lbl_pqkey: '本地高熵恢复密钥 (PQSK)',
    sv_btn_dl_pqkey: '下载 .pqkey 安全密钥文件',
    sv_ack_saved: '我已完成手机 Authenticator 扫码并离线保存了 .pqkey 安全密钥文件',
    sv_step4_title: '4. 输入 6 位动态验证码激活零信任金库',
    sv_step4_desc: '激活后已有交易所/券商实盘密钥将自动迁入三槽加密金库并在封存态彻底清零内存。',
    sv_ph_totp: '6 位动态验证码',
    sv_btn_activate: '验证 MFA 并激活零信任金库',
    sv_active_state_lbl: '金库加密状态与剩余解封租期',
    sv_btn_make_perm: '切换为永久不回锁',
    sv_btn_seal_now: '立即清零内存并锁死金库',
    sv_masked_keys_lbl: '受金库保护的实盘 API 密钥索引（永不回显明文）',
    sv_unseal_box_title: 'MFA + 三选一凭证解封面板',
    sv_unseal_box_desc: '输入 6 位 Authenticator 动态码并选择一种主凭证验证后，方可限时解封实盘密钥。',
    sv_tab_pwd: '交易密码',
    sv_tab_qa: '安全问题',
    sv_tab_pqkey: '本地 .pqkey 密钥',
    sv_ph_unseal_pwd: '输入交易主密码',
    sv_ph_pqkey: '粘贴 PQSK-... 或 .pqkey 文件完整内容',
    sv_btn_upload_pqkey: '选择 .pqkey 文件读取',
    sv_btn_unseal: '验证 MFA 并解封金库',
    sv_grp_sentinel: '宿主系统安全哨兵与防篡改哈希链审计',
    sv_btn_verify: '执行宿主环境与审计链体检 ($0)',
    sv_audit_idle: '点击上方「执行宿主环境与审计链体检 ($0)」立即核查宿主环境明文风险、TLS 基线与防篡改 SHA-256 哈希链。',
    sv_grp_wipe: '紧急销毁与重置系统 (Factory Wipe)',
    sv_wipe_title: '遗失全部凭证时的唯一重置出口',
    sv_wipe_desc: '若同时遗失 Authenticator、主密码、安全问题与 .pqkey 恢复文件，金库密文在密码学上不可破解。执行销毁重置将永久擦除金库密文及已托管的实盘密钥并切回模拟盘（审计链保留历史记录）。',
    sv_ph_wipe: '销毁实盘金库并重置 / WIPE VAULT',
    sv_btn_wipe: '销毁金库并重置',
    live_modal_need_vault: '当前使用本机硬件加密模式，可直接开启实盘（免 MFA）。如需更高隔离与急停内存清零，可随时自愿升级「安全金库与 MFA」。',
    live_modal_go_enroll: '可选：升级 MFA 安全金库',
    live_modal_totp_lbl: 'Authenticator 6 位动态验证码 (Step-Up MFA)',
    live_modal_sealed_hint: '金库当前处于加密封存态，请同时选择三选一凭证完成解封：',
    kr_modal_title: '急停强认证恢复 (MFA + 恢复因子)',
    kr_modal_warn: '紧急停止已触发强锁与内存清零。必须同时验证 Authenticator 6 位动态码与三选一恢复因子，方可解除急停恢复运行。',
    kr_totp_lbl: 'Authenticator 6 位动态验证码',
    kr_factor_lbl: '选择三选一恢复因子',
    kr_btn_lost_creds: '凭证全部遗失？前往重置系统',
    kr_btn_confirm: '验证并解除急停恢复',
    kc_modal_title: '确认触发紧急停止 (KILL)',
    kc_modal_warn: '此操作将立即中断所有自动交易并锁死安全金库，请确认是否继续：',
    kc_modal_warn_plain: '此操作将立即中断所有自动交易并切回模拟盘，请确认是否继续：',
    kc_bullet_1: '立即激活全局 KILL_SWITCH，冻结美股与加密引擎全部新开仓与自动委托；',
    kc_bullet_2: '若当前处于实盘模式，立即强制切回安全模拟盘；',
    kc_bullet_3: '瞬时原地清零内存中的实盘安全金库解密密钥（实盘 API 密文即刻不可用）；',
    kc_bullet_4: '后续点击「恢复」必须通过 Authenticator 6 位动态码 + 主密码 / 安全问题 / .pqkey 强认证。',
    kc_bullet_4_plain: '后续点击「恢复」即可直接解除紧急停止（未启用安全金库，无需 MFA 认证）。',
    kc_btn_confirm: '确认紧急停止并封存金库',
    kc_btn_confirm_plain: '确认紧急停止',
    lev_risk_modal_title: '高倍固定杠杆风险警示',
    lev_risk_modal_warn: '您正在启用高倍固定逐仓杠杆（≥5×），强平缓冲显著收窄，请核对风险参数后确认：',
    lev_risk_bullet_1: '高倍杠杆下瞬时插针与流动性真空可能直接击穿条件止损触发强平，本地风控链路无法覆盖毫秒级滑点穿仓；',
    lev_risk_bullet_2: '系统已永久移除 40× 及以上极危档位，且纯数学 Alpha-X CTA 自动策略仍受 3× 硬杠杆上限保护；',
    lev_risk_bullet_3: '若无极端止损纪律需求，建议保持「自适应」或 2×–3× 逐仓倍率。',
    lev_risk_btn_confirm: '我已知晓风险，确认启用',
    card_chronos_title: 'PrismChronos 确定性内核与跨所反射性张量台',
    card_chronos_sub: '64B 零拷贝 HLC WAL · 3x3 跨所互激 Hawkes 传递熵 · 贝叶斯强平级联场 R_cas · 跳跃扩散 OU 最优控制',
    btn_chronos_refresh: '刷新三所张量',
    btn_chronos_bench: '实跑消融与吞吐验收 ($0)',
    empty_chronos_box: '正在加载 PrismChronos 跨所因果传递熵与强平级联势能场遥测…',
    top_vault_title: '安全金库与 API 状态',
    btn_autopilot_title: '分区全自动调度中心',
    btn_agenthub_title: 'Agent · 插件中心',
    top_kill_title: '紧急停止开关',
    ven_tab_only_title: '仅将当前浏览器标签页切换至所选渠道，不影响其他已打开的网页',
    ven_new_tab_title: '在新浏览器标签页独立打开该交易渠道，实现多渠道并排看盘',
    ven_tab_only_btn: '仅本标签页切换',
    ven_new_tab_btn: '新标签页打开 ↗',
    tt_sym_search_title: '搜索全市场任意标的',
    tt_sym_search_ph: '搜代码/中英文名，回车直达…',
    tt_market_spot: '/ 现货',
    tt_venue_default: '嘉信 Schwab · 美股',
    tt_health_ok: '正常',
    tt_stream_label: '行情流',
    tt_stream_connecting: '连接中…',
    tt_price_loading: '加载实时报价…',
    tt_submit_default: '买入 BTC',
    tt_sz_asset: '按 BTC',
    tt_sz_usd: '按 USDT',
    tt_order_est_placeholder: '预估 --',
    ros_hero_sub: '非裸K富数据仓 · 严格前 80% 样本内研发与后 20% 硬锁盲测，全流程数学透明可复现。',
    ros_badge_ready: '就绪',
    ros_kpi_universe: '标的池深度',
    ros_kpi_ic: '样本内 IC',
    ros_kpi_oos_ic: '盲测 OOS IC',
    ros_kpi_oos_t: '盲测 t 值',
    ros_kpi_ls: '多空收益',
    ros_kpi_cta: 'CTA 净收益',
    ros_sync_warehouse_title: '点击同步最新 L3 富数据仓',
    ah_plugins_sub: 'plugins/ 热插拔',
    ah_hw_sub: 'CPU / GPU 节流保护',
    idx_nasdaq_name: '纳斯达克综合指数',
    idx_sp500_name: '标普 500 指数',
    idx_dow_name: '道琼斯工业指数',
    us_sectors_title: '美股 12 大板块实时风向',
    us_sectors_sort_chg: '按涨幅排序',
    us_sectors_sort_grp: '按行业排序',
    us_sectors_collapse: '收起板块',
    us_sectors_expand: '展开板块',
    sec_xlk: '科技',
    sec_smh: '半导体',
    sec_xlf: '金融',
    sec_xlv: '医疗保健',
    sec_xly: '可选消费',
    sec_xlc: '通信服务',
    sec_xli: '工业',
    sec_xle: '能源',
    sec_xlp: '必选消费',
    sec_xlu: '公用事业',
    sec_xlb: '原材料',
    sec_xlre: '房地产',
    ft_lbl_venue: '接入交易渠道',
    ft_lbl_datasource: '行情与 K 线数据源',
    ft_lbl_aigateway: 'LLM大模型风控网关',
    ft_lbl_security: '加密与安全底座',
    ft_copyright_txt: '开源多市场量化研究与执行终端（Apache License 2.0 · 零遥测纯本地架构）',
    ft_legal_disclaimer: '法律与风险声明：本软件仅供量化算法研究、历史数据回测与模拟盘演练使用，不构成任何证券投资建议、经纪招揽或财务承诺。金融证券、期权、加密货币衍生品及预测市场交易具有高波动与本金亏损风险；历史回测与样本外检验不代表未来收益，使用者须独立承担全部交易决策与合规责任。',
  },
  'zh-TW': {
    ..._pqReadLocaleSectionSync('i18n_zh_tw_overrides'),
  },
  en: {
    mode_dev_title: 'Pro Mode',
    btn_switch_dev: 'Switch to Pro Mode',
    ..._pqReadLocaleSectionSync('i18n_en'),
  },
};

function t(key) {
  if (_curLang === 'zh-TW') {
    if (I18N['zh-TW'] && I18N['zh-TW'][key] !== undefined) return I18N['zh-TW'][key];
    return toZhTW((I18N['zh-CN'] && I18N['zh-CN'][key]) || key);
  }
  if (_curLang !== 'zh-CN') {
    if (I18N[_curLang] && I18N[_curLang][key] !== undefined) return I18N[_curLang][key];
    if (I18N.en && I18N.en[key] !== undefined) return I18N.en[key];
  }
  return (I18N['zh-CN'] && I18N['zh-CN'][key]) || key;
}

function tFmt(key, vars) {
  let out = String(t(key) || '');
  if (vars && typeof vars === 'object') {
    Object.keys(vars).forEach((k) => {
      out = out.replace(new RegExp(`\\{${k}\\}`, 'g'), String(vars[k] ?? ''));
    });
  }
  return out;
}

function applyLanguageToDom() {
  document.documentElement.setAttribute('lang', _curLang);
  document.getElementById('btnLangZhCn')?.classList.toggle('active', _curLang === 'zh-CN');
  document.getElementById('btnLangZhTw')?.classList.toggle('active', _curLang === 'zh-TW');
  document.getElementById('btnLangEn')?.classList.toggle('active', _curLang === 'en');
  document.getElementById('btnLight')?.setAttribute('title', t('theme_light'));
  document.getElementById('btnDark')?.setAttribute('title', t('theme_dark'));
  document.getElementById('btnOpenSettings')?.setAttribute('title', t('btn_settings'));
  document.querySelectorAll('[data-i18n]').forEach(el => {
    const k = el.getAttribute('data-i18n');
    if (!k) return;
    const val = t(k);
    if (k === 'beginner_banner_txt' || k === 'live_lock_bar_html') el.innerHTML = val;
    else el.textContent = val;
    delete el.__pqLastHtml;
  });
  document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
    const k = el.getAttribute('data-i18n-placeholder');
    if (k) el.setAttribute('placeholder', t(k));
  });
  document.querySelectorAll('[data-i18n-title]').forEach(el => {
    const k = el.getAttribute('data-i18n-title');
    if (k) el.setAttribute('title', t(k));
  });
}

function _refreshAllLocalizedViews() {
  applyLanguageToDom();
  _lastEqSig = '';
  if (_settingsSnap && _settingsSnap.config) _settingsSnap.config.language = _curLang;
  if (_pqSelectState['pqLang']) pqSelectSetValue('pqLang', _curLang, false);
  if (_lastData) renderDashboard(_lastData);
  if (typeof _cryptoOmniCache !== 'undefined' && _cryptoOmniCache && typeof renderCryptoOmni === 'function') {
    renderCryptoOmni(_cryptoOmniCache);
  }
  if (typeof _predictionCache !== 'undefined' && _predictionCache && typeof renderPredictionOverview === 'function') {
    renderPredictionOverview(_predictionCache);
  }
  if (typeof renderAutopilotModal === 'function') renderAutopilotModal();
  if (typeof _manualsCache !== 'undefined' && _manualsCache && typeof renderProjectManuals === 'function') {
    renderProjectManuals(_manualsCache);
  }
  if (typeof renderNotifCenter === 'function') renderNotifCenter();
  if (typeof window.rerenderRiskCenter === 'function') window.rerenderRiskCenter();
  if (typeof window.refreshResearchOsI18n === 'function') window.refreshResearchOsI18n();
  window.refreshKlineI18n?.();
  if (typeof window.refreshTradingTerminalI18n === 'function') window.refreshTradingTerminalI18n();
  if (_settingsSnap) populateSettingsDrawer(_settingsSnap, { syncLangFromCfg: false });
  if (_lastSecurityStatus) {
    renderSecurityVaultPane(_lastSecurityStatus);
    if (_lastSecurityStatus.host_posture && _lastSecurityStatus.audit_chain) {
      renderSecurityAuditResult(_lastSecurityStatus);
    }
  } else {
    ensureDefaultVaultQuestions();
  }
}

function setLanguage(lang, persist = false) {
  _curLang = normalizeLang(lang);
  try { localStorage.setItem('pq-lang', _curLang); } catch (_) {}
  _refreshAllLocalizedViews();
  const targetLang = _curLang;
  if (_EXTERNAL_LOCALES[targetLang] && !(I18N[targetLang] && Object.keys(I18N[targetLang]).length > 0)) {
    loadLocalePack(targetLang).then((ok) => {
      if (ok && _curLang === targetLang) {
        _refreshAllLocalizedViews();
      }
    });
  } else if (targetLang !== 'zh-CN' && !_EN_BUNDLE_LOADED) {
    loadEnBackendRules().then((ok) => {
      if (ok && _curLang === targetLang) {
        _refreshAllLocalizedViews();
      }
    });
  }
  if (persist) {
    postJsonApi('/api/settings', { config: { language: _curLang } }).catch(() => {});
  }
}

function initLanguage() {
  let saved = null;
  let savedTz = null;
  try { saved = localStorage.getItem('pq-lang'); } catch (_) {}
  try { savedTz = localStorage.getItem('pq-tz'); } catch (_) {}
  if (savedTz === 'Asia/Shanghai' || savedTz === 'America/New_York' || savedTz === 'UTC') {
    _curTz = savedTz;
  }
  setLanguage(saved || 'en', false);
}
