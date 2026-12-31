/* PrismQuant Dashboard — Core State, API Client, Select/Theme Helpers & Primary Renderers */
const CSRF_TOKEN = (typeof window !== 'undefined' && window.__PQ_BOOTSTRAP_CSRF__ && window.__PQ_BOOTSTRAP_CSRF__ !== '__CSRF_TOKEN__' && window.__PQ_BOOTSTRAP_CSRF__ !== '__AIQ_CSRF_TOKEN__')
  ? window.__PQ_BOOTSTRAP_CSRF__
  : (document.querySelector('meta[name="aiq-csrf"]')?.getAttribute('content') || '');
let CSRF = CSRF_TOKEN;
function $(id) { return document.getElementById(id); }

const DEFAULT_SYMBOL_NAMES = {
  SPY: '标普500 ETF', QQQ: '纳指100 ETF', SHY: '1-3年美债', IWM: '罗素2000', DIA: '道琼斯 ETF',
  SPLG: '标普500迷你', QQQM: '纳指100迷你', TLT: '20年+美债', IEF: '7-10年美债', TIP: '通胀保护债',
  LQD: '投资级企债', HYG: '高收益企债', AGG: '美国综合债', EFA: '发达市场', EEM: '新兴市场',
  GLD: '黄金 ETF', VNQ: '美国地产', DBC: '大宗商品', XLK: '科技板块', XLV: '医疗板块',
  XLF: '金融板块', XLE: '能源板块', XLI: '工业板块', XLP: '必选消费', XLY: '可选消费',
  XLU: '公用事业', XLB: '原材料', XLRE: '房地产', XLC: '通信服务', SMH: '半导体 ETF',
  SOXX: '费城半导体', IGV: '软件 ETF', IBB: '生物科技', XBI: '生科等权', KRE: '区域银行',
  ITB: '房屋建筑', XRT: '零售板块', XOP: '油气开采', GDX: '金矿 ETF', ARKK: '方舟创新',
  AAPL: '苹果', MSFT: '微软', NVDA: '英伟达', AVGO: '博通', ORCL: '甲骨文',
  AMD: '超威半导体', MU: '美光科技', INTC: '英特尔', SPCX: 'SpaceX', CRM: '赛富时',
  ADBE: '奥多比', CSCO: '思科', QCOM: '高通', TXN: '德州仪器', AMAT: '应用材料',
  KLAC: '科磊', LRCX: '泛林集团', NOW: 'ServiceNow', IBM: 'IBM', INTU: '财捷',
  PANW: '派拓网络', CRWD: 'CrowdStrike', PLTR: '帕兰提尔', ANET: 'Arista网络', SNPS: '新思科技',
  CDNS: '铿腾电子', MRVL: '迈威尔科技', TSM: '台积电', ASML: '阿斯麦', ARM: 'Arm',
  APP: 'AppLovin', DELL: '戴尔科技', ACN: '埃森哲', ADP: '自动数据处理',
  GOOGL: '谷歌', GOOG: '谷歌-C', META: 'Meta', NFLX: '奈飞', TMUS: 'T-Mobile',
  DIS: '迪士尼', CMCSA: '康卡斯特', VZ: '威瑞森', T: 'AT&T',
  AMZN: '亚马逊', TSLA: '特斯拉', HD: '家得宝', MCD: '麦当劳', BKNG: 'Booking',
  TJX: 'TJX百货', LOW: '劳氏', NKE: '耐克', SBUX: '星巴克', ABNB: '爱彼迎', F: '福特汽车', GM: '通用汽车',
  'BRK-B': '伯克希尔', 'BRK.B': '伯克希尔', JPM: '摩根大通', V: 'Visa', MA: '万事达',
  BAC: '美国银行', WFC: '富国银行', GS: '高盛', MS: '摩根士丹利', BLK: '贝莱德',
  PGR: '前进保险', SPGI: '标普全球', AXP: '美国运通', C: '花旗集团', SCHW: '嘉信理财',
  PYPL: 'PayPal', COIN: 'Coinbase', CB: '安达保险', MMC: '威达信',
  LLY: '礼来', UNH: '联合健康', JNJ: '强生', ABBV: '艾伯维', MRK: '默沙东',
  TMO: '赛默飞', ABT: '雅培', ISRG: '直觉外科', VRTX: '福泰制药', AMGN: '安进',
  PFE: '辉瑞', GILD: '吉利德', BMY: '百时美施贵宝', DHR: '丹纳赫', SYK: '史赛克', BSX: '波士顿科学',
  GE: '通用电气航空', GEV: 'GE能源', CAT: '卡特彼勒', RTX: '雷神技术', HON: '霍尼韦尔',
  UNP: '联合太平洋', ETN: '伊顿', UBER: '优步', DE: '迪尔股份', LMT: '洛克希德马丁',
  BA: '波音', UPS: '联合包裹', FDX: '联邦快递', WM: '废物管理',
  WMT: '沃尔玛', COST: '开市客', PG: '宝洁', KO: '可口可乐', PEP: '百事可乐',
  PM: '菲利普莫里斯', MDLZ: '亿滋国际', CL: '高露洁', MO: '奥驰亚', TGT: '塔吉特',
  XOM: '埃克森美孚', CVX: '雪佛龙', COP: '康菲石油', SLB: '斯伦贝谢', EOG: 'EOG能源',
  NEE: '新纪元能源', SO: '南方电力', DUK: '杜克能源', CEG: '星座能源', LIN: '林德集团',
  SHW: '宣伟涂料', FCX: '自由港铜金', NEM: '纽蒙特矿业',
  BTCUSDT: '比特币', ETHUSDT: '以太坊', SOLUSDT: 'Solana', BNBUSDT: '币安币', XRPUSDT: '瑞波币',
  DOGEUSDT: '狗狗币', ADAUSDT: '艾达币', AVAXUSDT: '雪崩协议', LINKUSDT: 'Chainlink', SUIUSDT: 'Sui',
};

let _lastData = null;
let _symbolNames = Object.assign({}, DEFAULT_SYMBOL_NAMES);
let _h19Mode = 'top20';
let _eventFilter = 'all';
let _refreshInFlight = null;
let _venueVersion = 0;
let _lastStatusEtag = '';
let _lastStatusUrl = '';
let _lastVisibleRefreshAt = 0;
let _usDomRenderDirty = false;
let _insideRenderDashboard = false;
let _settingsSnap = null;
let _selectedVenue = 'schwab';
const _KNOWN_VENUES = ['schwab', 'ibkr', 'alpaca', 'tradier', 'binance', 'bybit', 'okx', 'bitget', 'gateio', 'kucoin', 'hyperliquid'];
let _tabPinnedVenue = (() => {
  try {
    const qp = new URLSearchParams(window.location.search).get('venue');
    if (qp && _KNOWN_VENUES.includes(qp.trim().toLowerCase())) {
      const clean = qp.trim().toLowerCase();
      sessionStorage.setItem('pq-tab-venue', clean);
      return clean;
    }
    const ss = sessionStorage.getItem('pq-tab-venue');
    if (ss && _KNOWN_VENUES.includes(ss.trim().toLowerCase())) {
      return ss.trim().toLowerCase();
    }
  } catch (_) {}
  return '';
})();

function setTabPinnedVenue(vid, updateUrl) {
  const clean = String(vid || '').trim().toLowerCase();
  if (!clean || !_KNOWN_VENUES.includes(clean)) return;
  if (_tabPinnedVenue !== clean) {
    ++_venueVersion;
    _lastStatusEtag = '';
    _sigLightFilter = 'all';
    _lastUsSectorsMtm = _lastUsSectorsFeed = null;
    _lastUsTickAt = 0;
  }
  _tabPinnedVenue = clean;
  try { sessionStorage.setItem('pq-tab-venue', clean); } catch (_) {}
  if (updateUrl !== false && window.history && typeof window.history.replaceState === 'function') {
    try {
      const u = new URL(window.location.href);
      u.searchParams.set('venue', clean);
      window.history.replaceState(null, '', u.toString());
    } catch (_) {}
  }
}

function openVenueInNewTab(vid) {
  const clean = String(vid || _selectedVenue || _activeVenueId || 'schwab').trim().toLowerCase();
  if (!_KNOWN_VENUES.includes(clean)) return;
  const u = new URL(window.location.href);
  u.searchParams.set('venue', clean);
  window.open(u.toString(), '_blank', 'noopener');
}

async function switchTabVenueOnly(vid) {
  const clean = String(vid || _selectedVenue || 'schwab').trim().toLowerCase();
  if (!_KNOWN_VENUES.includes(clean)) return;
  const changed = await refresh(true, clean);
  if (changed === undefined) return;
  if (typeof setFeedback === 'function') {
    setFeedback('venueFeedback', changed === true, changed
      ? loc(`当前标签页已切换至 ${clean.toUpperCase()}。`, `This tab now shows ${clean.toUpperCase()}.`)
      : loc('渠道切换未完成，仍显示原渠道。', 'Switch failed. The previous venue is still displayed.'));
  }
}
window.setTabPinnedVenue = setTabPinnedVenue;
window.openVenueInNewTab = openVenueInNewTab;
window.switchTabVenueOnly = switchTabVenueOnly;
let _curPredHorizon = 'route_a_events';
let _predEventFilter = 'all_events';
const _vaultFactorState = {
  vaultUnseal: 'password',
  liveModal: 'password',
  killResume: 'password',
};
let _pendingVaultEnroll = null;
let _lastSecurityStatus = null;
let _mtmPollTimer = null;
let _mtmInFlight = false;
const _rtPrevNums = {};

function cnOf(sym) {
  const raw = _symbolNames[String(sym || '').trim().toUpperCase()] || '';
  if (!raw || isNonZhLang()) return '';
  return _curLang === 'zh-TW' ? toZhTW(raw) : raw;
}
function symText(sym) {
  const cn = cnOf(sym);
  return cn ? `${sym} ${cn}` : String(sym || '');
}
function symHtml(sym, swatchColor = '') {
  const sw = swatchColor ? `<i class="swatch" style="background:${swatchColor}"></i>` : '';
  const cn = cnOf(sym);
  const cnEl = cn ? `<span class="sym-cn">${escapeHtml(cn)}</span>` : '';
  return `<span class="sym" title="${escapeHtml(symText(sym))}">${sw}<span>${escapeHtml(sym)}</span>${cnEl}</span>`;
}

/**
 * 定时刷新防回弹 DOM 补丁器：
 * 1) HTML 内容未变时直接跳过重绘，保持滚动条、文本选中与悬停态零打断；
 * 2) 内容有更新时，写入前快照自身与全部已滚动后代容器（及主窗口）的 scrollTop/scrollLeft，
 *    写入后同帧同步无缝还原，根治实时轮询把页面/列表拉回顶部的问题。
 */
function pqSetHtml(el, html) {
  if (!el) return false;
  const next = String(html ?? '');
  if (el.__pqLastHtml === next) return false;

  const selfTop = el.scrollTop || 0;
  const selfLeft = el.scrollLeft || 0;
  if (el.childElementCount === 0) {
    el.innerHTML = next;
    el.__pqLastHtml = next;
    if (selfTop > 0) el.scrollTop = selfTop;
    if (selfLeft > 0) el.scrollLeft = selfLeft;
    return true;
  }
  const winX = window.scrollX || 0;
  const winY = window.scrollY || 0;
  const scrollSnap = [];
  const sigCount = Object.create(null);
  const makeSig = (node, counter) => {
    const sid = node.getAttribute && node.getAttribute('data-scroll-id');
    if (sid) return 'sid:' + sid;
    if (node.id) return '#' + node.id;
    const cls = typeof node.className === 'string' ? node.className.trim().replace(/\s+/g, '.') : '';
    const base = node.tagName + (cls ? '.' + cls : '');
    const idx = counter[base] || 0;
    counter[base] = idx + 1;
    return base + '@' + idx;
  };
  const oldDesc = el.querySelectorAll('*');
  for (let i = 0; i < oldDesc.length; i++) {
    const n = oldDesc[i];
    const sig = makeSig(n, sigCount);
    if (n.scrollTop > 0 || n.scrollLeft > 0) {
      scrollSnap.push({ sig, top: n.scrollTop, left: n.scrollLeft });
    }
  }

  el.innerHTML = next;
  el.__pqLastHtml = next;

  if (selfTop > 0) el.scrollTop = selfTop;
  if (selfLeft > 0) el.scrollLeft = selfLeft;
  if (scrollSnap.length > 0) {
    const snapMap = Object.create(null);
    for (let i = 0; i < scrollSnap.length; i++) {
      snapMap[scrollSnap[i].sig] = scrollSnap[i];
    }
    const newCount = Object.create(null);
    const newDesc = el.querySelectorAll('*');
    for (let i = 0; i < newDesc.length; i++) {
      const n = newDesc[i];
      const saved = snapMap[makeSig(n, newCount)];
      if (saved) {
        if (saved.top > 0) n.scrollTop = saved.top;
        if (saved.left > 0) n.scrollLeft = saved.left;
      }
    }
  }
  if (Math.abs((window.scrollY || 0) - winY) > 2 || Math.abs((window.scrollX || 0) - winX) > 2) {
    window.scrollTo(winX, winY);
  }
  return true;
}

function applyTheme(theme, persist = false) {
  const t = theme === 'dark' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', t);
  const metaScheme = document.querySelector('meta[name="color-scheme"]');
  if (metaScheme) metaScheme.setAttribute('content', t);
  $('btnLight')?.classList.toggle('active', t === 'light');
  $('btnDark')?.classList.toggle('active', t === 'dark');
  try { localStorage.setItem('aiq-theme', t); } catch (_) {}
  if (typeof _pqSelectState !== 'undefined' && _pqSelectState['pqTheme']) {
    pqSelectSetValue('pqTheme', t, false);
  }
  if (typeof window.redrawResearchOsCharts === 'function') {
    window.redrawResearchOsCharts();
  }
  if (persist && typeof postJsonApi === 'function') {
    postJsonApi('/api/settings', { config: { theme_pref: t } }).catch(() => {});
  }
}

const AURORA_STYLES = ['prism', 'ocean', 'emerald', 'sunset', 'violet', 'minimal'];

function applyAuroraStyle(style, persist = false) {
  const s = AURORA_STYLES.includes(String(style || '')) ? String(style) : 'prism';
  document.documentElement.setAttribute('data-aurora', s);
  document.querySelectorAll('#auroraStyleGrid .aurora-swatch-btn').forEach((btn) => {
    const active = btn.getAttribute('data-aurora-opt') === s;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-checked', active ? 'true' : 'false');
  });
  if (persist) {
    try { localStorage.setItem('pq-aurora-style', s); } catch (_) {}
  }
}

function initAuroraStyle() {
  let saved = 'prism';
  try {
    const raw = localStorage.getItem('pq-aurora-style');
    if (raw && AURORA_STYLES.includes(raw)) saved = raw;
  } catch (_) {}
  applyAuroraStyle(saved, false);
}

const UI_STYLES = ['material', 'classic'];

function applyUiStyle(style, persist = false) {
  const s = UI_STYLES.includes(String(style || '')) ? String(style) : 'material';
  document.documentElement.setAttribute('data-ui-style', s);
  if (persist) {
    try { localStorage.setItem('pq-ui-style', s); } catch (_) {}
  }
  if (typeof window.redrawResearchOsCharts === 'function') {
    window.redrawResearchOsCharts();
  }
  try {
    window.requestAnimationFrame(() => {
      window.dispatchEvent(new Event('resize'));
    });
  } catch (_) {}
}

function initUiStyle() {
  let saved = 'material';
  try {
    const raw = localStorage.getItem('pq-ui-style');
    if (raw && UI_STYLES.includes(raw)) saved = raw;
  } catch (_) {}
  applyUiStyle(saved, false);
}

try {
  window.addEventListener('storage', (ev) => {
    if (ev && ev.key === 'pq-aurora-style' && ev.newValue) {
      applyAuroraStyle(ev.newValue, false);
    } else if (ev && ev.key === 'pq-ui-style' && ev.newValue) {
      applyUiStyle(ev.newValue, false);
    } else if (ev && ev.key === 'aiq-theme' && (ev.newValue === 'light' || ev.newValue === 'dark')) {
      applyTheme(ev.newValue, false);
    }
  });
} catch (_) {}

function initTheme() {
  initAuroraStyle();
  initUiStyle();
  let saved = null;
  try { saved = localStorage.getItem('aiq-theme'); } catch (_) {}
  if (saved === 'light' || saved === 'dark') {
    applyTheme(saved);
    return;
  }
  applyTheme('dark');
}

function escapeHtml(text) {
  return String(text ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function fmtNum(v, d = 2) {
  return (typeof v === 'number' && Number.isFinite(v)) ? v.toFixed(d) : '-';
}
function fmtPct(v, d = 1) {
  return (typeof v === 'number' && Number.isFinite(v)) ? (v * 100).toFixed(d) + '%' : '-';
}
function fmtUsd(v) {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '-';
  return '$' + v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
function fmtSignedUsd(v) {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '-';
  const sign = v > 0 ? '+$' : (v < 0 ? '-$' : '$');
  return sign + Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
function pnlClass(v) {
  if (typeof v !== 'number' || !Number.isFinite(v) || Math.abs(v) < 1e-6) return '';
  return v > 0 ? 'gain' : 'loss';
}

function lightBadge(light) {
  if (light === 'green') return `<span class="pill pill-gain">${loc('绿灯通行', 'Green')}</span>`;
  if (light === 'yellow') return `<span class="pill pill-warn">${loc('黄灯减半', 'Yellow 0.5x')}</span>`;
  if (light === 'red') return `<span class="pill pill-loss">${loc('红灯禁买', 'Red Block')}</span>`;
  return `<span class="pill pill-mute">${loc('未评估', 'Unrated')}</span>`;
}

function setH19Mode(mode) {
  _h19Mode = mode;
  document.querySelectorAll('#h19Tabs button').forEach(b => b.classList.toggle('active', b.dataset.mode === mode));
  if (_lastData) renderH19Watchlist(_lastData.h19_watchlist, _lastData.risk_radar);
}

function setEventFilter(filter) {
  _eventFilter = filter;
  document.querySelectorAll('#eventTabs button').forEach(b => b.classList.toggle('active', b.dataset.filter === filter));
  if (_lastData) renderEvents(_lastData.events || []);
}

async function readJsonSafe(res) {
  const ct = (res.headers.get('content-type') || '').toLowerCase();
  const txt = await res.text();
  if (!ct.includes('application/json')) {
    throw new Error(loc(`HTTP ${res.status}（服务端未返回 JSON）`, `HTTP ${res.status} (Server did not return JSON)`));
  }
  return JSON.parse(txt);
}

async function toggleKill(endpoint) {
  if (endpoint === '/api/resume') {
    const sys = (_lastData && _lastData.system) || {};
    if (sys.view_only || (_tabPinnedVenue && sys.venue !== _tabPinnedVenue)) return;
    const sv = sys.security_vault || {};
    const killActive = Boolean(_lastData && _lastData.kill_switch);
    if (sv.enrolled && (sv.emergency_locked || killActive)) {
      openKillResumeModal();
      return;
    }
  }
  try {
    const { res, data } = await postJsonApi(endpoint, {});
    if (!res.ok) {
      if (endpoint === '/api/resume' && data && data.code === 'MFA_RESUME_REQUIRED') {
        openKillResumeModal();
        return;
      }
      alert(localizeBackendText(data.error || loc('操作失败', 'Action failed')));
    }
  } catch (err) {
    alert(loc('操作失败：', 'Action failed: ') + err);
  }
  await refresh();
}

async function refreshRadar() {
  const version = _venueVersion;
  const { venue, market_track } = _lastData?.system || {};
  if (!venue || !market_track || venue !== _activeVenueId || (_tabPinnedVenue && venue !== _tabPinnedVenue)) return;
  const btn = $('btnRefreshRadar');
  const icon = $('radarSpinIcon');
  const txt = $('radarBtnText');
  btn.disabled = true;
  icon.classList.add('spin');
  txt.textContent = loc('正在只读拉取…', 'Fetching read-only...');
  try {
    const { res, data } = await postJsonApi('/api/refresh-radar', { venue, market_track });
    if (version !== _venueVersion) return;
    if (!res.ok || !data.ok || data.risk_radar?.venue !== venue || data.risk_radar.market_track !== market_track) {
      throw new Error(localizeBackendText(data.error || loc('雷达来源未核实', 'Radar source unconfirmed')));
    }
    await refresh(true);
  } catch (err) {
    alert(loc('请求失败：', 'Request failed: ') + err);
  } finally {
    btn.disabled = false;
    icon.classList.remove('spin');
    txt.textContent = t('btn_refresh_radar');
  }
}

function buildRingChart(positions, nEff) {
  if (positions.some(p => !Number.isFinite(p.weight_pct))) return '<span class="muted">-</span>';
  const r = 52, cx = 66, cy = 66, circ = 2 * Math.PI * r;
  const top = positions.slice(0, 5);
  const restPct = positions.slice(5).reduce((a, p) => a + p.weight_pct, 0);
  const slices = top.map((p, idx) => ({
    label: p.symbol,
    pct: p.weight_pct,
    color: p.weight_pct >= 50 ? 'var(--loss)' : RING_PALETTE[idx % RING_PALETTE.length],
  }));
  const restKey = '__REST__';
  if (restPct > 0.05) slices.push({ label: restKey, pct: restPct, color: '#64748b' });

  let offset = 0;
  let circles = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="var(--track)" stroke-width="14"/>`;
  for (const sl of slices) {
    const seg = Math.max(0, (sl.pct / 100) * circ - 1.5);
    const titleLabel = sl.label === restKey ? loc('其余', 'Others') : sl.label;
    circles += `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${sl.color}" stroke-width="14" stroke-dasharray="${seg.toFixed(2)} ${(circ - seg).toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}"><title>${escapeHtml(titleLabel)} ${sl.pct.toFixed(1)}%</title></circle>`;
    offset += (sl.pct / 100) * circ;
  }
  const legend = slices.length
    ? slices.map(sl => {
        const lbl = sl.label === restKey ? loc('其余', 'Others') : symText(sl.label);
        return `<span><i class="swatch" style="background:${sl.color}"></i><b>${escapeHtml(lbl)}</b> ${sl.pct.toFixed(1)}%</span>`;
      }).join('')
    : `<span class="muted">${loc('当前无持仓分布', 'No active holdings')}</span>`;
  return `
    <div class="ring-box">
      <div class="ring-wrap">
        <svg viewBox="0 0 132 132">${circles}</svg>
        <div class="ring-center">
          <div class="big ${nEff > 0 && nEff < 3 ? 'loss' : ''}">${fmtNum(nEff, 2)}</div>
          <div class="lbl">${loc('有效持股 N_eff', 'Effective N_eff')}</div>
        </div>
      </div>
      <div class="ring-legend">${legend}</div>
    </div>`;
}

function renderRiskRadar(radar, sysInfo) {
  const timeEl = document.getElementById('radarTime');
  const box = document.getElementById('radarBox');
  const venuePill = document.getElementById('radarVenuePill');
  const sysVenue = String((sysInfo && sysInfo.venue) || '').toLowerCase();
  const radarVenue = radar ? String(radar.venue || '').toLowerCase() : '';
  // 前端二次跨渠道隔离防线：若快照所属渠道与当前激活渠道不一致，绝不张冠李戴展示旧券商数据
  const effectiveRadar = radarVenue && sysVenue === radarVenue && radar.market_track === sysInfo.market_track
    && (['schwab', 'ibkr'].includes(radarVenue) ? radar.market_track === 'us_equity'
      : ['binance', 'bybit', 'okx', 'bitget', 'gateio', 'kucoin'].includes(radarVenue) && radar.market_track === 'crypto_spot')
    ? radar : null;
  const activeVenue = sysVenue || radarVenue || 'schwab';
  const isCryptoTrack = Boolean(
    (effectiveRadar && effectiveRadar.market_track === 'crypto_spot')
    || (!effectiveRadar && sysInfo && sysInfo.market_track === 'crypto_spot')
    || ['binance', 'bybit', 'okx', 'bitget', 'gateio', 'kucoin', 'hyperliquid'].includes(activeVenue)
  );
  if (venuePill) {
    const rawVLabel = isNonZhLang()
      ? (VENUE_LABEL_EN[activeVenue] || activeVenue.toUpperCase())
      : toLocaleZh((effectiveRadar && effectiveRadar.venue_label) || (sysInfo && sysInfo.venue === activeVenue && sysInfo.venue_label) || activeVenue.toUpperCase());
    const shortV = String(rawVLabel || activeVenue.toUpperCase()).split('(')[0].trim();
    venuePill.className = 'pill ' + (isCryptoTrack ? 'pill-info' : 'pill-gain');
    venuePill.textContent = `${activeVenue.toUpperCase()} · ${shortV}`;
  }
  if (!effectiveRadar || !effectiveRadar.account) {
    timeEl.textContent = loc('尚未扫描', 'Not scanned');
    box.innerHTML = `<div class="empty">${loc(
      `尚未生成当前激活渠道（${activeVenue.toUpperCase()}）的实盘持仓风控快照：请点击右上角「立即刷新雷达（$0）」执行 100% 只读扫描。`,
      `No live risk radar snapshot for active venue (${activeVenue.toUpperCase()}) yet: click "Refresh Live Radar ($0)" above for a 100% read-only scan.`
    )}</div>`;
    return;
  }
  radar = effectiveRadar;
  timeEl.textContent = radar.generated_utc ? (loc('更新 ', 'Updated ') + fmtBjTime(radar.generated_utc)) : loc('更新 -', 'Updated -');
  timeEl.title = radar.generated_utc ? (loc('原始 UTC：', 'Raw UTC: ') + radar.generated_utc) : '';
  const acc = radar.account;
  const pos = radar.positions || [];

  const totalPnl = acc.total_open_pnl_usd;
  const totalCost = acc.total_cost_basis_usd;
  const totalPnlPct = acc.total_open_pnl_pct;
  const percent = (v, d = 1) => Number.isFinite(v) ? v.toFixed(d) + '%' : '-';
  const pnlPill = Number.isFinite(totalPnlPct) && Number.isFinite(totalPnl)
    ? `<span class="pill ${totalPnl >= 0 ? 'pill-gain' : 'pill-loss'}">${totalPnlPct >= 0 ? '+' : ''}${totalPnlPct.toFixed(2)}%</span>`
    : '';

  let html = '<div class="radar-top m3-radar-bento">';
  html += `<div class="m3-radar-ring-surface">${buildRingChart(pos, acc.effective_holdings_n)}</div>`;
  html += '<div class="radar-kpis m3-radar-kpis">';
  if (isCryptoTrack) {
    html += `<div class="sub-kpi"><div class="k">${loc('真实账户净资产 (USDT)', 'Live Net Equity (USDT)')}</div><div class="v">${fmtUsd(acc.liquidation_value_usd)}</div><div class="s">${loc('现货持仓估值', 'Spot Holdings')} ${fmtUsd(acc.total_market_value_usd)}</div></div>`;
    html += `<div class="sub-kpi"><div class="k">${loc('可用稳定币现金', 'Available Stablecoins')}</div><div class="v ${acc.cash_balance_usd > 0 ? 'gain' : 'warn-c'}">${fmtUsd(acc.cash_balance_usd)}</div><div class="s">${loc('USDT / USDC / FDUSD 现货', 'USDT / USDC / FDUSD Spot')}</div></div>`;
    html += `<div class="sub-kpi"><div class="k">${loc('杠杆 / 借币状态', 'Margin / Borrow Status')}</div><div class="v gain">$0.00</div><div class="s"><span class="pill pill-gain">${loc('硬锁纯现货 · 0 杠杆', 'Spot-Only · 0x Leverage')}</span></div></div>`;
    html += `<div class="sub-kpi"><div class="k">${loc('集中度 Top1 / Top3', 'Concentration Top1 / Top3')}</div><div class="v ${acc.top1_weight_pct >= 50 ? 'loss' : ''}">${percent(acc.top1_weight_pct)} / ${percent(acc.top3_weight_pct)}</div><div class="s">${loc(`共 ${escapeHtml(acc.n_positions)} 个持仓币种`, `${escapeHtml(acc.n_positions)} spot assets`)}</div></div>`;
    html += `<div class="sub-kpi"><div class="k">${loc('实盘当前挂单', 'Live Open Orders')}</div><div class="v">${escapeHtml(acc.open_orders_count ?? '-')}${loc(' 笔', '')}</div><div class="s">${loc('只读监控 · 绝不自动发单', 'Read-Only · Zero Auto Orders')}</div></div>`;
    html += `<div class="sub-kpi"><div class="k">${loc('交易时段与规则', 'Session & Rules')}</div><div class="v gain">7×24</div><div class="s"><span class="pill pill-gain">${loc('全天候 · 无休市', '24/7 Continuous')}</span></div></div>`;
  } else {
    html += `<div class="sub-kpi"><div class="k">${loc('真实账户净资产', 'Live Net Liquidation')}</div><div class="v">${fmtUsd(acc.liquidation_value_usd)}</div><div class="s">${loc('持仓市值', 'Holdings MV')} ${fmtUsd(acc.total_market_value_usd)}</div></div>`;
    html += `<div class="sub-kpi"><div class="k">${loc('账户总浮动盈亏', 'Total Open PnL')}</div><div class="v ${pnlClass(totalPnl)}">${fmtSignedUsd(totalPnl)}</div><div class="s">${pnlPill} <span>${loc('成本', 'Cost')} ${fmtUsd(totalCost)}</span></div></div>`;
    html += `<div class="sub-kpi"><div class="k">${loc('自有现金 / 融资余额', 'Own Cash / Margin')}</div><div class="v ${acc.cash_balance_usd < 100 ? 'warn-c' : 'gain'}">${fmtUsd(acc.cash_balance_usd)}</div><div class="s"><span class="pill ${acc.is_borrowing_margin ? 'pill-loss' : 'pill-gain'}">${loc('融资', 'Margin')} ${fmtUsd(acc.margin_balance_usd)}</span></div></div>`;
    html += `<div class="sub-kpi"><div class="k">${loc('可用融资额度（勿借）', 'Margin Buying Power (Do Not Borrow)')}</div><div class="v muted">${fmtUsd(acc.available_funds_margin_usd)}</div><div class="s">${loc('购买力', 'Buying Power')} ${fmtUsd(acc.buying_power_margin_usd)}</div></div>`;
    html += `<div class="sub-kpi"><div class="k">${loc('集中度 Top1 / Top3', 'Concentration Top1 / Top3')}</div><div class="v ${acc.top1_weight_pct >= 50 ? 'loss' : ''}">${percent(acc.top1_weight_pct)} / ${percent(acc.top3_weight_pct)}</div><div class="s">${loc(`共 ${escapeHtml(acc.n_positions)} 只持仓`, `${escapeHtml(acc.n_positions)} positions`)}</div></div>`;
    html += `<div class="sub-kpi"><div class="k">${loc('5日日内往返', '5-Day Round Trips')}</div><div class="v gain">${escapeHtml(acc.round_trips)}${loc(' 次', 'x')}</div><div class="s"><span class="pill pill-gain">${loc('不限日内交易', 'Unlimited Intraday')}</span></div></div>`;
  }
  html += '</div></div>';

  const alerts = radar.alerts || [];
  if (alerts.length > 0) {
    html += '<div class="alerts-grid">';
    for (const al of alerts) {
      const cls = al.level === 'red' ? 'alert-red' : (al.level === 'yellow' ? 'alert-yellow' : 'alert-info');
      html += `<div class="alert-card ${cls}"><b>${escapeHtml(localizeBackendText(al.title))}</b><div style="margin-top:2px;opacity:0.94;">${escapeHtml(localizeBackendText(al.detail))}</div></div>`;
    }
    html += '</div>';
  }

  if (pos.length > 0 && isCryptoTrack) {
    html += `<div class="table-box"><table>
      <colgroup>
        <col style="width:24%"><col style="width:12%"><col style="width:18%"><col style="width:16%"><col style="width:16%"><col style="width:14%">
      </colgroup>
      <thead><tr>
        <th>${loc('现货交易对', 'Spot Pair')}</th><th class="num">${loc('权重', 'Weight')}</th><th class="num">${loc('持仓数量', 'Quantity')}</th>
        <th class="num">${loc('现货参考价 (USDT)', 'Reference Price')}</th><th class="num">${loc('估算市值', 'Est. Value')}</th><th>${loc('资产模式', 'Asset Mode')}</th>
      </tr></thead><tbody>`;
    pos.forEach((p, idx) => {
      const swColor = p.weight_pct >= 50 ? 'var(--loss)' : RING_PALETTE[idx % RING_PALETTE.length];
      html += `<tr>
        <td>${symHtml(p.symbol, swColor)}</td>
        <td class="num ${p.weight_pct >= 50 ? 'loss' : (p.weight_pct >= 25 ? 'warn-c' : '')}" style="font-weight:${p.weight_pct >= 25 ? 700 : 500}">${percent(p.weight_pct)}</td>
        <td class="num">${Number.isFinite(p.quantity) && p.quantity > 0 && p.quantity < 1e-6 ? String(p.quantity) : fmtNum(p.quantity, 6)}</td>
        <td class="num muted">${Number.isFinite(p.last_price) ? '$' + (p.last_price < 1e-4 ? String(p.last_price) : fmtNum(p.last_price, 4)) : '-'}</td>
        <td class="num" style="font-weight:600">${fmtUsd(p.market_value_usd)}</td>
        <td><span class="pill pill-info">${loc('纯现货', 'Spot')}</span></td>
      </tr>`;
    });
    html += '</tbody></table></div>';
  } else if (pos.length > 0) {
    html += `<div class="table-box"><table>
      <colgroup>
        <col style="width:15%"><col style="width:7%"><col style="width:7%"><col style="width:8%">
        <col style="width:10%"><col style="width:16%"><col style="width:11%"><col style="width:9%">
        <col style="width:7%"><col style="width:10%">
      </colgroup>
      <thead><tr>
        <th>${loc('标的', 'Symbol')}</th><th class="num">${loc('权重', 'Weight')}</th><th class="num">${loc('股数', 'Qty')}</th><th class="num">${loc('均价', 'Avg Px')}</th>
        <th class="num">${loc('市值', 'Mkt Val')}</th><th class="num">${loc('浮动盈亏', 'Open PnL')}</th><th class="num">30D IV</th>
        <th class="num">${loc('期限比', 'Term Ratio')}</th><th class="num">${loc('25D偏度', '25D Skew')}</th><th>${loc('最新 8-K', 'Latest 8-K')}</th>
      </tr></thead><tbody>`;
    pos.forEach((p, idx) => {
      const s = p.surface || {};
      const pnl = p.open_pnl_usd;
      const pnlRate = Number.isFinite(p.open_pnl_pct) && Number.isFinite(pnl)
        ? '(' + (p.open_pnl_pct >= 0 ? '+' : '') + percent(p.open_pnl_pct) + ')' : '';
      const tr = s.term_ratio_30_90;
      const trHtml = (typeof tr === 'number' && tr > 1.0)
        ? `<span class="pill pill-loss">${tr.toFixed(2)} ${loc('倒挂', 'Inverted')}</span>`
        : (typeof tr === 'number' ? `<span class="pill pill-gain">${tr.toFixed(2)}</span>` : '<span class="muted">-</span>');
      const ivVal = typeof s.iv_30d === 'number' ? s.iv_30d * 100 : null;
      const ivColor = ivVal !== null && ivVal >= 75 ? 'var(--loss)' : (ivVal !== null && ivVal >= 55 ? 'var(--warn)' : 'var(--brand)');
      const ivHtml = ivVal !== null
        ? `<span class="bar-wrap"><span class="heat-bar"><i style="width:${Math.min(100, ivVal).toFixed(0)}%;background:${ivColor}"></i></span><span style="color:${ivColor};font-weight:700">${ivVal.toFixed(1)}%</span></span>`
        : '<span class="muted">-</span>';
      const k8 = p.latest_8k;
      const k8Txt = k8 && k8.filing_date ? `${k8.filing_date} (${(k8.items || []).join(',')})` : '';
      const k8Html = k8Txt
        ? `<span class="pill pill-mute" title="${escapeHtml(k8Txt)}">${escapeHtml(k8.filing_date)}</span>`
        : '<span class="muted">-</span>';
      const swColor = p.weight_pct >= 50 ? 'var(--loss)' : RING_PALETTE[idx % RING_PALETTE.length];
      html += `<tr>
        <td>${symHtml(p.symbol, swColor)}</td>
        <td class="num ${p.weight_pct >= 50 ? 'loss' : (p.weight_pct >= 25 ? 'warn-c' : '')}" style="font-weight:${p.weight_pct >= 25 ? 700 : 500}">${percent(p.weight_pct)}</td>
        <td class="num">${fmtNum(p.quantity, 2)}</td>
        <td class="num muted">${fmtUsd(p.avg_price)}</td>
        <td class="num" style="font-weight:600">${fmtUsd(p.market_value_usd)}</td>
        <td class="num ${pnlClass(pnl)}" style="font-weight:600">${fmtSignedUsd(pnl)} <span style="opacity:0.8">${pnlRate}</span></td>
        <td class="num">${ivHtml}</td>
        <td class="num">${trHtml}</td>
        <td class="num">${typeof s.skew_25d === 'number' ? ((s.skew_25d >= 0 ? '+' : '') + (s.skew_25d * 100).toFixed(1) + '%') : '-'}</td>
        <td>${k8Html}</td>
      </tr>`;
    });
    html += '</tbody></table></div>';
  }

  const bms = radar.benchmarks || {};
  const scens = radar.deconcentration_scenarios || [];
  if (Object.keys(bms).length > 0 || scens.length > 0) {
    html += '<div class="card-foot">';
    if (Object.keys(bms).length > 0) {
      const bmTxt = Object.keys(bms).map(k => {
        const b = bms[k] || {};
        return `<b>${escapeHtml(symText(k))}</b> 30D IV ${fmtPct(b.iv_30d, 1)} / ${loc('期限比', 'Term')} ${fmtNum(b.term_ratio_30_90, 2)}`;
      }).join(' &nbsp;·&nbsp; ');
      html += `<div>${loc('大盘基准：', 'Benchmarks: ')}${bmTxt}</div>`;
    }
    if (scens.length > 0) {
      const scTxt = scens.map(sc => {
        const ps = (sc.targets || []).map(t => loc(
          `降至 <b>${t.target_weight_pct}%</b> 释放纯自有现金 <b class="gain">${fmtUsd(t.freed_own_cash_usd)}</b>（约 ${fmtNum(t.trim_shares, 2)} 股）`,
          `trim to <b>${t.target_weight_pct}%</b> freeing <b class="gain">${fmtUsd(t.freed_own_cash_usd)}</b> cash (~${fmtNum(t.trim_shares, 2)} sh)`
        )).join(loc('；', '; '));
        return `${loc('去集中度测算（仅参考、不下单）：', 'Deconcentration Sim (Read-Only): ')}<b>${escapeHtml(symText(sc.symbol))}</b> ${ps}`;
      }).join(' ｜ ');
      html += `<div>${scTxt}</div>`;
    }
    html += '</div>';
  }

  const futAcc = radar.futures_account;
  if (futAcc && typeof futAcc === 'object') {
    const fStatus = String(futAcc.status || 'unconfigured');
    const ready = fStatus === 'ready';
    const fPos = ready ? futAcc.positions || [] : [];
    const fBal = ready ? futAcc.margin_balance_usd : null;
    const fUpnl = ready ? futAcc.unrealized_pnl_usd : null;
    const fMr = ready ? futAcc.margin_ratio_pct : null;
    const exDisp = String((sysInfo && sysInfo.exchange_profile && sysInfo.exchange_profile.display_name) || activeVenue.toUpperCase());
    html += `<div class="card-foot" style="border-top:1px solid var(--divider);margin-top:8px;padding-top:10px;">
      <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;margin-bottom:${fPos.length ? '8px' : '0'};">
        <div>
          <b>${escapeHtml(exDisp)} ${loc('永续合约账户（只读监控）', 'Perpetual Futures Account (Read-Only)')}</b>
          <span class="pill ${fStatus === 'ready' ? 'pill-info' : 'pill-warn'}" style="margin-left:6px;">${fStatus === 'ready' ? loc('已连接', 'Connected') : loc('未开启合约只读权限', 'Futures Read Disabled')}</span>
        </div>
        <div style="font-family:var(--font-num);font-size:12px;">
          ${loc('合约权益', 'Margin Bal')}: <b>${fmtUsd(fBal)}</b> ·
          ${loc('未实现盈亏', 'uPnL')}: <b class="${pnlClass(fUpnl)}">${fmtSignedUsd(fUpnl)}</b> ·
          ${loc('维持保证金率', 'Maint Ratio')}: <b>${percent(fMr, 2)}</b> ·
          ${loc('合约挂单', 'Open Orders')}: <b>${escapeHtml(ready ? futAcc.open_orders_count ?? '-' : '-')}</b>
        </div>
      </div>`;
    if (fStatus !== 'ready' && futAcc.message) {
      html += `<div class="muted" style="font-size:12px;">${escapeHtml(localizeBackendText(futAcc.message))}</div>`;
    } else if (fPos.length > 0) {
      html += `<div class="table-box"><table><thead><tr>
        <th>${loc('合约标的', 'Contract')}</th><th class="ctr">${loc('方向/模式', 'Side / Mode')}</th>
        <th class="num">${loc('持仓名义额', 'Notional')}</th><th class="num">${loc('入场/标记价', 'Entry / Mark')}</th>
        <th class="num">${loc('强平距离', 'Liq Buffer')}</th><th class="num">${loc('未实现盈亏', 'uPnL')}</th>
      </tr></thead><tbody>`;
      for (const fp of fPos) {
        const buf = fp.liq_buffer_pct;
        const bufCls = !Number.isFinite(buf) ? '' : buf < 5 ? 'loss' : (buf < 12 ? 'warn-c' : 'gain');
        html += `<tr>
          <td><b>${escapeHtml(fp.symbol)}</b></td>
          <td class="ctr"><span class="pill ${fp.side === 'LONG' ? 'pill-gain' : 'pill-loss'}">${escapeHtml(fp.side)} ${escapeHtml(fp.leverage)}x ${escapeHtml(fp.margin_mode)}</span></td>
          <td class="num">${fmtUsd(fp.notional_usd)}</td>
          <td class="num muted">${fmtNum(fp.entry_price, 4)} / ${fmtNum(fp.mark_price, 4)}</td>
          <td class="num ${bufCls}" style="font-weight:700">${fp.liquidation_price && Number.isFinite(buf) ? (fmtNum(buf, 2) + '% @ ' + fmtNum(fp.liquidation_price, 4)) : '-'}</td>
          <td class="num ${pnlClass(fp.unrealized_pnl_usd)}" style="font-weight:600">${fmtSignedUsd(fp.unrealized_pnl_usd)}</td>
        </tr>`;
      }
      html += '</tbody></table></div>';
    }
    html += '</div>';
  }
  pqSetHtml(box, html);
}

function scoreBarHtml(score) {
  const v = Math.max(-0.5, Math.min(0.5, Number(score || 0)));
  const half = Math.abs(v) / 0.5 * 50;
  const left = v >= 0 ? 50 : (50 - half);
  const color = v >= 0 ? 'var(--gain)' : 'var(--loss)';
  return `<span class="bar-wrap"><span class="div-bar"><i style="left:${left.toFixed(1)}%;width:${half.toFixed(1)}%;background:${color}"></i></span><span style="color:${color};font-weight:700">${v >= 0 ? '+' : ''}${v.toFixed(3)}</span></span>`;
}

function renderH19Watchlist(wl, radar) {
  const metaEl = $('h19Meta');
  const box = $('h19Box');
  if (!wl || !(wl.holdings || []).length) {
    metaEl.textContent = '';
    box.innerHTML = `<div class="empty">${t('empty_h19')}</div>`;
    return;
  }
  metaEl.textContent = `${wl.as_of || '-'} · ${wl.n_eligible || 0} ${loc('只打分', 'scored')}`;
  const heldSyms = new Set(((radar && radar.positions) || []).map(p => p.symbol));
  const ranks = wl.universe_ranks || {};
  const heldRows = Array.from(heldSyms).filter(s => ranks[s]).map(s => ranks[s]).sort((a, b) => a.rank - b.rank);

  let html = '';
  if (heldRows.length > 0 && _h19Mode !== 'held') {
    const chips = heldRows.map(r => `<b>${escapeHtml(symText(r.symbol))}</b> #${r.rank}/${r.total}`);
    html += `<div class="held-strip">${loc('你当前实盘持仓在 H19 体系排名：', 'Live Holdings in H19 Ranks: ')}${chips.join(' &nbsp;·&nbsp; ')}</div>`;
  }

  const rows = _h19Mode === 'held'
    ? heldRows
    : wl.holdings.slice(0, 20);

  if (rows.length === 0) {
    html += `<div class="empty">${loc('当前持仓未匹配到 H19 成分股池', 'No held positions matched the H19 universe')}</div>`;
  } else {
    const showW = _h19Mode !== 'held';
    const colgroup = showW
      ? '<colgroup><col style="width:7%"><col style="width:23%"><col style="width:10%"><col style="width:20%"><col style="width:10%"><col style="width:10%"><col style="width:10%"><col style="width:10%"></colgroup>'
      : '<colgroup><col style="width:8%"><col style="width:26%"><col style="width:22%"><col style="width:11%"><col style="width:11%"><col style="width:11%"><col style="width:11%"></colgroup>';
    html += `<div class="table-box h19-scroll"><table>${colgroup}<thead><tr><th>${loc('排名', 'Rank')}</th><th>${loc('标的', 'Symbol')}</th>${showW ? `<th class="num">${loc('建议权重', 'Target Wt')}</th>` : ''}<th class="num">${loc('四柱综合分', 'Composite')}</th><th class="num">${loc('质量', 'Quality')}</th><th class="num">${loc('成长', 'Growth')}</th><th class="num">${loc('动量', 'Momentum')}</th><th class="num">${loc('安全', 'Safety')}</th></tr></thead><tbody>`;
    for (const h of rows) {
      const heldTag = heldSyms.has(h.symbol) ? ` <span class="pill pill-info" style="margin-left:4px;">${loc('持仓', 'Held')}</span>` : '';
      const cls = v => (typeof v === 'number' ? (v >= 0.15 ? 'gain' : (v <= -0.15 ? 'loss' : 'muted')) : 'muted');
      html += `<tr>
        <td class="muted">#${escapeHtml(h.rank)}</td>
        <td>${symHtml(h.symbol)}${heldTag}</td>
        ${showW ? `<td class="num">${fmtNum(h.weight_pct, 1)}%</td>` : ''}
        <td class="num">${scoreBarHtml(h.score)}</td>
        <td class="num ${cls(h.quality)}" style="font-weight:600">${fmtNum(h.quality, 2)}</td>
        <td class="num ${cls(h.growth)}" style="font-weight:600">${fmtNum(h.growth, 2)}</td>
        <td class="num ${cls(h.momentum)}" style="font-weight:600">${fmtNum(h.momentum, 2)}</td>
        <td class="num ${cls(h.safety)}" style="font-weight:600">${fmtNum(h.safety, 2)}</td>
      </tr>`;
    }
    html += '</tbody></table></div>';
  }
  if (wl.note) {
    html += `<div class="card-foot"><span class="muted">${escapeHtml(localizeBackendText(wl.note))}</span></div>`;
  }
  pqSetHtml(box, html);
}

function renderOptionsSnapshots(opt) {
  const metaEl = $('optMeta');
  const box = $('optBox');
  if (!opt || !(opt.symbols || []).length) {
    metaEl.className = 'pill pill-mute';
    metaEl.textContent = loc('0 天', '0 days');
    pqSetHtml(box, `<div class="empty">${t('empty_opt')}</div>`);
    return;
  }
  metaEl.className = 'pill pill-info';
  metaEl.textContent = loc(
    `已沉淀 ${opt.days_collected} 天 · ${opt.latest_date} · ${Number(opt.total_contracts || 0).toLocaleString('en-US')} 合约`,
    `${opt.days_collected}d collected · ${opt.latest_date} · ${Number(opt.total_contracts || 0).toLocaleString('en-US')} contracts`
  );
  let html = `<div class="table-box"><table>
    <colgroup>
      <col style="width:24%"><col style="width:12%"><col style="width:12%"><col style="width:12%">
      <col style="width:16%"><col style="width:12%"><col style="width:12%">
    </colgroup>
    <thead><tr>
      <th>${loc('标的', 'Symbol')}</th><th class="num">${loc('现价', 'Spot')}</th><th class="num">30D IV</th><th class="num">90D IV</th>
      <th class="num">${loc('期限结构', 'Term Structure')}</th><th class="num">${loc('25D 偏度', '25D Skew')}</th><th class="num">${loc('合约数', 'Contracts')}</th>
    </tr></thead><tbody>`;
  for (const s of opt.symbols) {
    const tr = s.term_ratio_30_90;
    const trHtml = (typeof tr === 'number' && tr > 1.0)
      ? `<span class="pill pill-loss">${tr.toFixed(2)} ${loc('倒挂', 'Inverted')}</span>`
      : (typeof tr === 'number' ? `<span class="pill pill-gain">${tr.toFixed(2)} ${loc('正常', 'Normal')}</span>` : '-');
    html += `<tr>
      <td>${symHtml(s.symbol)}</td>
      <td class="num">${s.spot !== null && s.spot !== undefined ? '$' + fmtNum(s.spot, 2) : '-'}</td>
      <td class="num ${(s.iv_30d || 0) >= 0.6 ? 'warn-c' : ''}" style="font-weight:600">${fmtPct(s.iv_30d, 1)}</td>
      <td class="num muted">${fmtPct(s.iv_90d, 1)}</td>
      <td class="num">${trHtml}</td>
      <td class="num">${typeof s.skew_25d === 'number' ? ((s.skew_25d >= 0 ? '+' : '') + (s.skew_25d * 100).toFixed(1) + '%') : '-'}</td>
      <td class="num muted">${escapeHtml(s.n_contracts)}</td>
    </tr>`;
  }
  html += '</tbody></table></div>';
  pqSetHtml(box, html);
}

function toLocaleZh(str) {
  if (_curLang === 'zh-TW') return toZhTW(String(str || ''));
  return String(str || '');
}

let _lastEqSig = '';

function safeNum(v, fallback = 0) {
  const n = Number(v);
  return Number.isFinite(n) ? n : fallback;
}

function renderCurves(curves) {
  const eqMeta = $('equityCurveMeta');
  const eqBox = $('equityCurveBox');
  const raceMeta = $('csevoRaceMeta');
  const raceBox = $('csevoRaceBox');
  if (!eqBox || !raceBox) return;

  const series = (curves && Array.isArray(curves.paper_equity)) ? curves.paper_equity : [];
  const initCap = Math.max(1, safeNum(curves && curves.initial_capital, 10000));
  const liveRm = (curves && curves.live_risk_metrics && typeof curves.live_risk_metrics === 'object') ? curves.live_risk_metrics : {};

  if (series.length === 0) {
    _lastEqSig = '';
    eqBox.classList.add('empty');
    eqMeta.className = 'pill pill-mute';
    eqMeta.textContent = t('pill_pending');
    eqBox.innerHTML = t('empty_eq_curve');
  } else {
    eqBox.classList.remove('empty');
    const isBeginner = document.documentElement.getAttribute('data-ui-mode') === 'beginner';
    const hostEl = eqBox.parentElement || eqBox;
    const rawW = hostEl.clientWidth || eqBox.clientWidth || (isBeginner ? 1360 : 680);
    const innerPad = isBeginner ? 76 : 58;
    const W = Math.max(560, Math.min(1380, Math.round(rawW - innerPad)));
    const H = isBeginner ? 212 : 148;
    const eqSig = JSON.stringify([_curLang, isBeginner, Math.round(W / 24), series, initCap, liveRm]);
    const latest = series[series.length - 1];
    const latestEq = safeNum(latest.equity, initCap);
    const retPct = safeNum(latest.return_pct, 0);
    const maxDd = safeNum(liveRm.max_drawdown_pct, 0);
    eqMeta.className = 'pill ' + (retPct > 0.01 ? 'pill-gain' : (retPct < -0.01 ? 'pill-loss' : 'pill-info'));
    eqMeta.textContent = loc(
      `${series.length} 天 · 累计 ${retPct >= 0 ? '+' : ''}${retPct.toFixed(2)}% · 最大回撤 ${maxDd.toFixed(2)}%`,
      `${series.length}d · Cum ${retPct >= 0 ? '+' : ''}${retPct.toFixed(2)}% · MaxDD ${maxDd.toFixed(2)}%`
    );

    // 数据未变且容器宽度未跨档时不重建 DOM，避免 5 秒轮询打断鼠标悬停十字准星
    if (eqSig !== _lastEqSig) {
      _lastEqSig = eqSig;
      const eqNums = series.map(p => safeNum(p.equity, initCap));
      const hiEq = Math.max(...eqNums, initCap);
      const loEq = Math.min(...eqNums, initCap);
      const diffUsd = latestEq - initCap;

      const hasSpy = series.some(p => typeof p.spy_equity === 'number' && Number.isFinite(p.spy_equity));
      const vals = [...eqNums, initCap];
      for (const p of series) if (typeof p.spy_equity === 'number' && Number.isFinite(p.spy_equity)) vals.push(p.spy_equity);

      // 计算整洁的 Y 轴步长（避免出现 $10,017 / $9,983 这类零碎刻度）
      const rawMin = Math.min(...vals);
      const rawMax = Math.max(...vals);
      const rawSpan = rawMax - rawMin;
      let step = 25;
      if (rawSpan > 0) {
        const rough = Math.max(rawSpan / 3.2, initCap * 0.0025);
        const niceSteps = [10, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000];
        step = niceSteps.find(s => s >= rough) || Math.ceil(rough / 1000) * 1000;
      } else {
        step = Math.max(25, Math.round((initCap * 0.0025) / 25) * 25);
      }
      const midCenter = Math.round(((rawMin + rawMax) / 2) / step) * step;
      let minV = Math.floor(rawMin / step) * step;
      let maxV = Math.ceil(rawMax / step) * step;
      if (maxV - minV < step * 4) {
        minV = midCenter - step * 2;
        maxV = midCenter + step * 2;
      }
      const tickCount = Math.max(2, Math.min(4, Math.round((maxV - minV) / step)));
      const tickStep = (maxV - minV) / tickCount;

      const padL = 62, padR = 78, padT = 16, padB = 26;
      const plotW = W - padL - padR;
      const plotH = H - padT - padB;
      const xOf = idx => series.length === 1 ? (padL + plotW / 2) : (padL + (idx / (series.length - 1)) * plotW);
      const yOf = v => padT + (1 - (v - minV) / Math.max(1e-6, maxV - minV)) * plotH;

      let grid = '';
      for (let g = 0; g <= tickCount; g++) {
        const v = maxV - g * tickStep;
        const y = yOf(v);
        const isBase = Math.abs(v - initCap) < 1e-3;
        grid += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="${isBase ? 'var(--border-strong)' : 'var(--divider)'}" ${isBase ? 'stroke-dasharray="4 3"' : ''} stroke-width="1"/>`;
        grid += `<text x="${padL - 8}" y="${(y + 3.8).toFixed(1)}" text-anchor="end" fill="${isBase ? 'var(--ink-2)' : 'var(--muted)'}" font-size="11" font-weight="${isBase ? '600' : '400'}">$${Math.round(v).toLocaleString('en-US')}</text>`;
      }

      const maxTicks = isBeginner ? 8 : 4;
      let labelIdxs;
      if (series.length <= maxTicks) {
        labelIdxs = series.map((_, i) => i);
      } else {
        labelIdxs = [];
        for (let k = 0; k < maxTicks; k++) {
          labelIdxs.push(Math.round((k * (series.length - 1)) / (maxTicks - 1)));
        }
      }
      const uniqIdxs = Array.from(new Set(labelIdxs));
      for (const i of uniqIdxs) {
        const x = xOf(i);
        grid += `<line x1="${x.toFixed(1)}" y1="${padT}" x2="${x.toFixed(1)}" y2="${(padT + plotH).toFixed(1)}" stroke="var(--divider)" stroke-dasharray="2 3" stroke-width="1"/>`;
      }

      const eqPts = series.map((p, i) => `${xOf(i).toFixed(1)},${yOf(safeNum(p.equity, initCap)).toFixed(1)}`);
      const linePath = series.length === 1
        ? `<line x1="${padL}" y1="${yOf(safeNum(series[0].equity, initCap)).toFixed(1)}" x2="${W - padR}" y2="${yOf(safeNum(series[0].equity, initCap)).toFixed(1)}" stroke="var(--brand)" stroke-width="2.4" stroke-linecap="round"/>`
        : `<polyline fill="none" stroke="var(--brand)" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" points="${eqPts.join(' ')}"/>`;
      const areaPath = series.length >= 2
        ? `<polygon fill="url(#eqAreaGrad)" points="${padL},${(padT + plotH).toFixed(1)} ${eqPts.join(' ')} ${(W - padR).toFixed(1)},${(padT + plotH).toFixed(1)}"/>`
        : '';

      let spyPath = '';
      if (hasSpy) {
        const sPts = series.map((p, i) => (typeof p.spy_equity === 'number' && Number.isFinite(p.spy_equity)) ? `${xOf(i).toFixed(1)},${yOf(p.spy_equity).toFixed(1)}` : null).filter(Boolean);
        if (sPts.length >= 2) {
          spyPath = `<polyline fill="none" stroke="var(--warn)" stroke-width="1.6" stroke-dasharray="4 3" points="${sPts.join(' ')}"/>`;
        }
      }

      const dots = series.map((p, i) => {
        const pEq = safeNum(p.equity, initCap);
        const pRet = safeNum(p.return_pct, 0);
        const spyTip = (typeof p.spy_return_pct === 'number' && Number.isFinite(p.spy_return_pct))
          ? ` | SPY ${p.spy_return_pct >= 0 ? '+' : ''}${p.spy_return_pct.toFixed(2)}%`
          : '';
        const tip = `${p.date || ''} | ${loc('权益', 'Equity')} ${fmtUsd(pEq)} (${pRet >= 0 ? '+' : ''}${pRet.toFixed(2)}%)${spyTip}`;
        return `<circle cx="${xOf(i).toFixed(1)}" cy="${yOf(pEq).toFixed(1)}" r="${series.length <= 15 ? 3.8 : 2.4}" fill="var(--card-bg)" stroke="var(--brand)" stroke-width="2.2"><title>${escapeHtml(tip)}</title></circle>`;
      }).join('');

      const lastY = yOf(latestEq);
      const tagBg = retPct > 0.01 ? 'var(--gain-badge)' : (retPct < -0.01 ? 'var(--loss-badge)' : 'var(--brand-badge)');
      const tagBd = retPct > 0.01 ? 'var(--gain-bd)' : (retPct < -0.01 ? 'var(--loss-bd)' : 'var(--brand-bd)');
      const rightTag = `
        <rect x="${W - padR + 8}" y="${(lastY - 10).toFixed(1)}" width="66" height="20" rx="10" fill="${tagBg}" stroke="${tagBd}" stroke-width="1"/>
        <text x="${W - padR + 41}" y="${(lastY + 3.6).toFixed(1)}" text-anchor="middle" fill="#f8fafc" font-size="10.5" font-weight="700">$${Math.round(latestEq).toLocaleString('en-US')}</text>`;

      const xLabels = uniqIdxs.map(i =>
        `<text x="${xOf(i).toFixed(1)}" y="${H - 6}" text-anchor="middle" fill="var(--muted)" font-size="11">${escapeHtml(String(series[i].date || '').slice(5))}</text>`
      ).join('');

      const cashPct = safeNum(liveRm.cash_weight_pct ?? 100, 100);
      const defaultReadout = `${loc('最新', 'Latest')} ${latest.date || ''} · ${fmtUsd(latestEq)} (${retPct >= 0 ? '+' : ''}${retPct.toFixed(2)}%)`;

      eqBox.innerHTML = `
        <div class="chart-body">
          <div class="eq-kpis">
            <div class="eq-kpi">
              <span class="ek">${loc('当前权益', 'Current Equity')}</span>
              <span class="ev">${fmtUsd(latestEq)}</span>
              <span class="es ${pnlClass(diffUsd)}">${fmtSignedUsd(diffUsd)} (${retPct >= 0 ? '+' : ''}${retPct.toFixed(2)}%)</span>
            </div>
            <div class="eq-kpi">
              <span class="ek">${loc('区间最高 / 最低', 'High / Low')}</span>
              <span class="ev">$${Math.round(hiEq).toLocaleString('en-US')}</span>
              <span class="es">${loc('低点', 'Low')} $${Math.round(loEq).toLocaleString('en-US')}</span>
            </div>
            <div class="eq-kpi">
              <span class="ek">${loc('最大回撤', 'Max Drawdown')}</span>
              <span class="ev ${maxDd < -0.01 ? 'loss' : ''}">${maxDd.toFixed(2)}%</span>
              <span class="es">Sortino ${fmtNum(safeNum(liveRm.sortino, 0), 2)}</span>
            </div>
            <div class="eq-kpi">
              <span class="ek">${loc('仓位结构', 'Allocation')}</span>
              <span class="ev">${cashPct < 0 ? loc('融资 ', 'Margin ') + Math.abs(cashPct).toFixed(0) + '%' : loc('现金 ', 'Cash ') + cashPct.toFixed(0) + '%'}</span>
              <span class="es">HHI ${fmtNum(safeNum(liveRm.concentration_hhi, 0), 3)}</span>
            </div>
          </div>
          <div class="eq-plot-frame">
            <svg id="eqCurveSvg" class="chart-svg" viewBox="0 0 ${W} ${H}">
              <defs>
                <linearGradient id="eqAreaGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stop-color="var(--brand)" stop-opacity="0.22"/>
                  <stop offset="100%" stop-color="var(--brand)" stop-opacity="0.01"/>
                </linearGradient>
              </defs>
              ${grid}${areaPath}${spyPath}${linePath}${dots}${rightTag}${xLabels}
              <line id="eqCrossV" x1="0" y1="${padT}" x2="0" y2="${(padT + plotH).toFixed(1)}" stroke="var(--brand)" stroke-dasharray="3 2" stroke-width="1" opacity="0"/>
              <circle id="eqCrossDot" cx="0" cy="0" r="4.5" fill="var(--brand)" stroke="var(--card-bg)" stroke-width="2" opacity="0"/>
            </svg>
          </div>
          <div class="chart-legend">
            <div class="chart-legend-items">
              <span><i class="line-swatch" style="background:var(--brand)"></i>${loc('模拟盘权益', 'Paper Equity')}</span>
              ${hasSpy ? `<span><i class="line-swatch dashed" style="color:var(--warn)"></i>${loc('SPY 同期基准', 'SPY Benchmark')}</span>` : `<span class="muted">${loc('SPY 基准随每日采集自动对齐', 'SPY benchmark auto-aligns daily')}</span>`}
            </div>
            <span id="eqHoverReadout" class="eq-hover-tag">${escapeHtml(defaultReadout)}</span>
          </div>
        </div>`;

      const svgEl = $('eqCurveSvg');
      const crossV = $('eqCrossV');
      const crossDot = $('eqCrossDot');
      const readoutEl = $('eqHoverReadout');
      if (svgEl && crossV && crossDot && readoutEl) {
        svgEl.onmousemove = (evt) => {
          const rect = svgEl.getBoundingClientRect();
          if (!rect.width) return;
          const svgX = ((evt.clientX - rect.left) / rect.width) * W;
          let nearest = 0;
          let bestDist = Infinity;
          for (let i = 0; i < series.length; i++) {
            const dist = Math.abs(xOf(i) - svgX);
            if (dist < bestDist) { bestDist = dist; nearest = i; }
          }
          const pt = series[nearest];
          const pEq = safeNum(pt.equity, initCap);
          const pRet = safeNum(pt.return_pct, 0);
          const cx = xOf(nearest), cy = yOf(pEq);
          crossV.setAttribute('x1', cx.toFixed(1));
          crossV.setAttribute('x2', cx.toFixed(1));
          crossV.setAttribute('opacity', '0.85');
          crossDot.setAttribute('cx', cx.toFixed(1));
          crossDot.setAttribute('cy', cy.toFixed(1));
          crossDot.setAttribute('opacity', '1');
          const spyPart = (typeof pt.spy_return_pct === 'number' && Number.isFinite(pt.spy_return_pct))
            ? ` · SPY ${pt.spy_return_pct >= 0 ? '+' : ''}${pt.spy_return_pct.toFixed(2)}%`
            : '';
          readoutEl.textContent = `${pt.date || ''} · ${fmtUsd(pEq)} (${pRet >= 0 ? '+' : ''}${pRet.toFixed(2)}%)${spyPart}`;
        };
        svgEl.onmouseleave = () => {
          crossV.setAttribute('opacity', '0');
          crossDot.setAttribute('opacity', '0');
          readoutEl.textContent = defaultReadout;
        };
      }
    }
  }

  const race = curves && curves.csevo_race;
  if (!race || !race.nav || typeof race.nav !== 'object') {
    raceBox.classList.add('empty');
    raceMeta.className = 'pill pill-mute';
    raceMeta.textContent = t('pill_syncing');
    raceBox.innerHTML = loc('等待模拟盘生成 evolved_genome.json 平行影子账本快照…', 'Waiting for paper engine to emit evolved_genome.json counterfactual ledger...');
    return;
  }
  raceBox.classList.remove('empty');

  const metaCfg = [
    { key: 'v3_anchor',   label: loc('轨道 A · 规则基线', 'Track A · Rule Baseline'),    short: loc('轨道 A', 'Track A'), color: 'var(--brand)' },
    { key: 'v4_wdro',     label: loc('轨道 B · 拓扑鲁棒 WDRO', 'Track B · WDRO Robust'), short: loc('轨道 B', 'Track B'), color: 'var(--teal)' },
    { key: 'v45_sym_evo', label: loc('轨道 C · 谱同调自进化', 'Track C · Spectral SymEvo'), short: loc('轨道 C', 'Track C'), color: 'var(--turbo)' },
  ];
  const hist = Array.isArray(race.nav_history) ? race.nav_history.filter(h => h && typeof h === 'object') : [];
  const navVals = metaCfg.map(m => safeNum(race.nav[m.key], 1.0));
  let bestIdx = 0;
  for (let i = 1; i < navVals.length; i++) if (navVals[i] > navVals[bestIdx]) bestIdx = i;
  const baseV3 = Math.max(1e-6, navVals[0]);
  raceMeta.className = 'pill pill-turbo';
  raceMeta.textContent = loc(`领跑：${metaCfg[bestIdx].label} · ${safeNum(race.n_steps, 0)} 步`, `Leader: ${metaCfg[bestIdx].label} · ${safeNum(race.n_steps, 0)} steps`);

  if (hist.length >= 2) {
    const allY = [];
    for (const h of hist) for (const m of metaCfg) {
      const yv = Number(h[m.key]);
      if (Number.isFinite(yv)) allY.push(yv);
    }
    let yMin = Math.min(...(allY.length ? allY : [1.0]), 1.0);
    let yMax = Math.max(...(allY.length ? allY : [1.0]), 1.0);
    const pad = Math.max(0.01, (yMax - yMin) * 0.16);
    yMin -= pad; yMax += pad;
    const W = 540, H = 112, padL = 48, padR = 14, padT = 10, padB = 18;
    const pW = W - padL - padR, pH = H - padT - padB;
    const xOf = i => padL + (i / (hist.length - 1)) * pW;
    const yOf = v => padT + (1 - (v - yMin) / Math.max(1e-6, yMax - yMin)) * pH;

    let lines = '';
    for (let g = 0; g <= 2; g++) {
      const y = padT + (g / 2) * pH;
      const v = yMax - (g / 2) * (yMax - yMin);
      lines += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="var(--divider)" stroke-width="1"/>`;
      lines += `<text x="${padL - 5}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" fill="var(--muted)" font-size="10">${v.toFixed(3)}</text>`;
    }
    for (const m of metaCfg) {
      const pts = hist.map((h, i) => `${xOf(i).toFixed(1)},${yOf(safeNum(h[m.key], 1.0)).toFixed(1)}`).join(' ');
      lines += `<polyline fill="none" stroke="${m.color}" stroke-width="2" stroke-linejoin="round" points="${pts}"/>`;
    }
    const maxNav = Math.max(1.0, ...navVals);
    const barsHtml = metaCfg.map((m, idx) => {
      const nv = navVals[idx];
      const dd = safeNum(race.max_drawdown && race.max_drawdown[m.key], 0) * 100;
      const wPost = safeNum(race.posterior && race.posterior[m.key], 0) * 100;
      const barW = Math.max(8, Math.min(100, (nv / Math.max(maxNav, 1e-6)) * 100));
      const retC = (nv - 1.0) >= 0 ? 'gain' : 'loss';
      const titleTxt = loc(
        `${m.label}：当前净值 ${nv.toFixed(4)}，最大回撤 -${dd.toFixed(2)}%，累计换手 ${fmtNum(safeNum(race.cum_turnover && race.cum_turnover[m.key], 0), 2)}×`,
        `${m.label}: NAV ${nv.toFixed(4)}, MaxDD -${dd.toFixed(2)}%, Turnover ${fmtNum(safeNum(race.cum_turnover && race.cum_turnover[m.key], 0), 2)}x`
      );
      return `<div class="race-row" title="${escapeHtml(titleTxt)}">
        <span class="race-lbl"><i class="swatch" style="background:${m.color}"></i>${m.label}</span>
        <span class="race-track"><i style="width:${barW.toFixed(1)}%;background:${m.color}"></i></span>
        <span class="race-val"><b class="${retC}">${nv.toFixed(4)}</b> · DD ${dd.toFixed(1)}% · ${loc('权', 'Wt')} ${wPost.toFixed(0)}%</span>
      </div>`;
    }).join('');
    raceBox.innerHTML = `<div class="chart-body">
      <div class="eq-plot-frame">
        <svg class="chart-svg" style="max-height:112px;" viewBox="0 0 ${W} ${H}">${lines}</svg>
      </div>
      <div class="race-list">${barsHtml}</div>
      <div class="chart-legend">
        <span>${loc('已扣除 10bps 虚拟滑点与 6.5% 年化融资息', 'Net of 10bps simulated slippage & 6.5% APR margin')}</span>
        <span class="muted">${loc(`共追踪 ${hist.length} 个交易步`, `${hist.length} trading steps tracked`)}</span>
      </div>
    </div>`;
    return;
  }

  // 尚无多步轨迹时：以 3 列净值 PK 卡片 + 紧凑对比明细表填满面板，与左图等高对齐、无空白空洞
  const cardsHtml = metaCfg.map((m, idx) => {
    const nv = navVals[idx];
    const relPct = ((nv / baseV3) - 1.0) * 100.0;
    const wPost = safeNum(race.posterior && race.posterior[m.key], 0) * 100;
    const badge = idx === bestIdx
      ? `<span class="pill pill-turbo">${loc('领跑', 'Lead')}</span>`
      : (idx === 0 ? `<span class="pill pill-mute">${loc('基准', 'Base')}</span>` : '');
    const relTxt = idx === 0
      ? loc('对照组', 'Control')
      : `<span class="${relPct >= 0 ? 'gain' : 'loss'}">${loc('较V3 ', 'vs V3 ')}${relPct >= 0 ? '+' : ''}${relPct.toFixed(2)}%</span>`;
    return `<div class="race-card" style="border-top-color:${m.color}">
      <div class="race-card-top"><span>${m.short}</span>${badge}</div>
      <div class="race-card-nav">${nv.toFixed(4)}</div>
      <div class="race-card-sub">${relTxt}<span>${loc('权重', 'Wt')} <b>${wPost.toFixed(0)}%</b></span></div>
    </div>`;
  }).join('');

  const tblRows = metaCfg.map((m, idx) => {
    const nv = navVals[idx];
    const dd = safeNum(race.max_drawdown && race.max_drawdown[m.key], 0) * 100;
    const turn = safeNum(race.cum_turnover && race.cum_turnover[m.key], 0);
    const wPost = safeNum(race.posterior && race.posterior[m.key], 0) * 100;
    const relPct = ((nv / baseV3) - 1.0) * 100.0;
    const relStr = idx === 0 ? loc('基准', 'Base') : `${relPct >= 0 ? '+' : ''}${relPct.toFixed(2)}%`;
    return `<tr>
      <td><span class="race-lbl"><i class="swatch" style="background:${m.color}"></i>${m.label}</span></td>
      <td class="num" style="font-weight:700">${nv.toFixed(4)}</td>
      <td class="num ${idx === 0 ? 'muted' : (relPct >= 0 ? 'gain' : 'loss')}">${relStr}</td>
      <td class="num muted">-${dd.toFixed(1)}%</td>
      <td class="num muted">${turn.toFixed(1)}×</td>
      <td class="num" style="font-weight:700;color:${m.color}">${wPost.toFixed(1)}%</td>
    </tr>`;
  }).join('');

  raceBox.innerHTML = `
    <div class="chart-body">
      <div class="race-cards">${cardsHtml}</div>
      <div class="race-mini-tbl">
        <table>
          <colgroup><col style="width:32%"><col style="width:15%"><col style="width:14%"><col style="width:13%"><col style="width:12%"><col style="width:14%"></colgroup>
          <thead><tr><th>${loc('策略宇宙', 'Track')}</th><th class="num">${loc('净值', 'NAV')}</th><th class="num">${loc('相对V3', 'vs V3')}</th><th class="num">${loc('最大回撤', 'MaxDD')}</th><th class="num">${loc('换手', 'Turn')}</th><th class="num">${loc('权重', 'Wt')}</th></tr></thead>
          <tbody>${tblRows}</tbody>
        </table>
      </div>
      <div class="chart-legend">
        <span>${loc('已扣除 10bps 虚拟滑点与 6.5% 年化融资息', 'Net of 10bps simulated slippage & 6.5% APR margin')}</span>
        <span class="muted">${loc('新交易周期起自动叠加多日走势曲线', 'Multi-day curves render as trading cycles accumulate')}</span>
      </div>
    </div>`;
}

function renderEvolutionReport(evo, liveRisk) {
  const metaEl = $('evoMeta');
  const box = $('evoBox');
  const evoRm = (evo && typeof evo === 'object' && evo.risk_metrics && typeof evo.risk_metrics === 'object') ? evo.risk_metrics : null;
  // 优先展示实时风控指标（避免与顶部权益曲线卡片口径冲突）；若离线复盘包含更多样本则合并
  const rm = (liveRisk && typeof liveRisk === 'object')
    ? ((evoRm && safeNum(evoRm.sample_days, 0) > safeNum(liveRisk.sample_days, 0)) ? evoRm : liveRisk)
    : evoRm;
  const riskStripHtml = rm ? `
    <div class="risk-strip">
      <div class="risk-cell" title="${loc('索提诺比率：只惩罚下行波动的风险调整收益（需满 5 个交易日）', 'Sortino ratio: risk-adjusted return penalizing downside volatility (>=5 days)')}"><span class="rk">${loc('Sortino 索提诺', 'Sortino Ratio')}</span><span class="rv">${fmtNum(safeNum(rm.sortino, 0), 2)}</span><span class="rs">${loc('下行风控效率', 'Downside Eff.')}</span></div>
      <div class="risk-cell" title="${loc('卡玛比率：收益与最大回撤之比（满 20 交易日启用年化）', 'Calmar ratio: return relative to max drawdown (>=20 days)')}"><span class="rk">${loc('Calmar 卡玛', 'Calmar Ratio')}</span><span class="rv">${fmtNum(safeNum(rm.calmar, 0), 2)}</span><span class="rs">${loc('回撤修复能力', 'Drawdown Recovery')}</span></div>
      <div class="risk-cell" title="${loc('历史峰值到谷底的最大回撤幅度', 'Peak-to-trough max drawdown')}"><span class="rk">${loc('最大回撤 MaxDD', 'Max Drawdown')}</span><span class="rv ${safeNum(rm.max_drawdown_pct, 0) < -0.01 ? 'loss' : ''}">${fmtNum(safeNum(rm.max_drawdown_pct, 0), 2)}%</span><span class="rs">${loc(`样本 ${fmtNum(safeNum(rm.sample_days, 0), 0)} 天`, `${fmtNum(safeNum(rm.sample_days, 0), 0)}d sample`)}</span></div>
      <div class="risk-cell" title="${loc('95% 置信度下的历史最差单周期损失阈值', '95% Value at Risk threshold')}"><span class="rk">95% VaR</span><span class="rv ${safeNum(rm.var_95_pct, 0) < 0 ? 'warn-c' : ''}">${fmtNum(safeNum(rm.var_95_pct, 0), 2)}%</span><span class="rs">${loc('单周期尾部阈值', 'Period Tail Floor')}</span></div>
      <div class="risk-cell" title="${loc('极端尾部（超过 VaR95）的平均预期损失', 'Expected shortfall beyond 95% VaR')}"><span class="rk">95% CVaR</span><span class="rv ${safeNum(rm.cvar_95_pct, 0) < 0 ? 'loss' : ''}">${fmtNum(safeNum(rm.cvar_95_pct, 0), 2)}%</span><span class="rs">${loc('极端预期亏损', 'Tail Shortfall')}</span></div>
      <div class="risk-cell" title="${loc('持仓内部赫芬达尔指数 HHI（按持仓总市值归一化：0 为空仓，1 为单股集中）', 'Normalized position Herfindahl index (0=flat, 1=single-name)')}"><span class="rk">${loc('集中度 HHI', 'Concentration HHI')}</span><span class="rv">${fmtNum(safeNum(rm.concentration_hhi, 0), 3)}</span><span class="rs">${loc(`有效持股 ${fmtNum(safeNum(rm.effective_positions_n, 0), 1)} 只`, `${fmtNum(safeNum(rm.effective_positions_n, 0), 1)} eff. names`)}</span></div>
    </div>` : '';

  if (!evo || typeof evo !== 'object') {
    metaEl.className = 'pill pill-mute';
    metaEl.textContent = loc('实时指标', 'Live Metrics');
    pqSetHtml(box, riskStripHtml + `<div class="empty">${t('empty_evo')}</div>`);
    return;
  }
  const nClosed = Number(evo.n_closed_trades || 0);
  const pf = Number(evo.profit_factor || 0);
  const wr = Number(evo.win_rate || 0) * 100;
  metaEl.className = 'pill ' + (nClosed === 0 ? 'pill-mute' : (pf >= 1.3 ? 'pill-gain' : 'pill-warn'));
  metaEl.textContent = nClosed > 0
    ? loc(`${nClosed} 笔闭环 · 胜率 ${wr.toFixed(1)}% · PF ${pf.toFixed(2)}`, `${nClosed} closed · Win ${wr.toFixed(1)}% · PF ${pf.toFixed(2)}`)
    : loc(`${evo.open_positions || 0} 持仓 · 0 笔闭环`, `${evo.open_positions || 0} open · 0 closed`);

  let html = riskStripHtml;
  if (nClosed > 0) {
    const expPct = Number(evo.expectancy_pct || 0);
    const rpnl = Number(evo.realized_pnl_usd || 0);
    html += `<div class="held-strip">${loc('已实现净盈亏', 'Realized Net PnL')} <b class="${pnlClass(rpnl)}">${fmtSignedUsd(rpnl)}</b> &nbsp;·&nbsp; ${loc('单笔期望', 'Expectancy')} <b class="${pnlClass(expPct)}">${expPct >= 0 ? '+' : ''}${expPct.toFixed(2)}%</b> &nbsp;·&nbsp; ${loc('平均持仓', 'Avg Hold')} <b>${fmtNum(evo.avg_hold_hours, 1)}h</b></div>`;
    const rows = [];
    for (const [k, v] of Object.entries(evo.by_entry_mode || {})) rows.push({ kind: loc('入场形态', 'Entry Mode'), name: k, ...v });
    for (const [k, v] of Object.entries(evo.by_exit_type || {})) rows.push({ kind: loc('出场类型', 'Exit Type'), name: k, ...v });
    if (rows.length > 0) {
      html += `<div class="table-box"><table>
        <colgroup><col style="width:14%"><col style="width:26%"><col style="width:12%"><col style="width:14%"><col style="width:16%"><col style="width:18%"></colgroup>
        <thead><tr><th>${loc('维度', 'Dimension')}</th><th>${loc('分类', 'Category')}</th><th class="num">${loc('笔数', 'Trades')}</th><th class="num">${loc('胜率', 'Win%')}</th><th class="num">${loc('均收益', 'Avg Ret')}</th><th class="num">${loc('净盈亏', 'Net PnL')}</th></tr></thead><tbody>`;
      for (const r of rows) {
        const net = Number(r.total_pnl_usd || 0);
        const avgR = Number(r.avg_return_pct || 0);
        html += `<tr>
          <td><span class="pill pill-mute">${escapeHtml(r.kind)}</span></td>
          <td style="font-weight:600">${escapeHtml(localizeBackendText(r.name))}</td>
          <td class="num">${escapeHtml(r.trades)}</td>
          <td class="num">${(Number(r.win_rate || 0) * 100).toFixed(1)}%</td>
          <td class="num ${pnlClass(avgR)}">${avgR >= 0 ? '+' : ''}${avgR.toFixed(2)}%</td>
          <td class="num ${pnlClass(net)}" style="font-weight:600">${fmtSignedUsd(net)}</td>
        </tr>`;
      }
      html += '</tbody></table></div>';
    }
  }
  const diags = evo.diagnostics || [];
  const recs = evo.recommendations || [];
  if (diags.length || recs.length) {
    html += '<div class="card-foot">';
    for (const txt of diags) html += `<div>• ${escapeHtml(localizeBackendText(txt))}</div>`;
    for (const txt of recs) html += `<div style="color:var(--ink)">→ ${escapeHtml(localizeBackendText(txt))}</div>`;
    html += '</div>';
  }
  pqSetHtml(box, html || `<div class="empty">${loc('暂无闭环交易复盘数据', 'No closed trade attribution data yet')}</div>`);
}

function fmtBjTime(raw, { shortDate = false } = {}) {
  const s = String(raw || '').trim();
  if (!s) return '-';
  let norm = s;
  // 若无时区标识（如 "2026-11-24 19:30:15"），按 UTC 解析
  if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d+)?$/.test(norm)) {
    norm = norm.replace(' ', 'T') + 'Z';
  }
  const dt = new Date(norm);
  if (Number.isNaN(dt.getTime())) return s;
  const tz = (typeof _curTz === 'string' && _curTz) ? _curTz : 'Asia/Shanghai';
  const lang = (typeof _curLang === 'string' && _curLang) ? _curLang : 'en';
  const tzSuffix = tz === 'UTC'
    ? 'UTC'
    : (tz === 'America/New_York' ? (lang === 'en' ? 'ET' : '美东') : 'Beijing');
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
    const get = t => (parts.find(p => p.type === t) || {}).value || '';
    const hh = get('hour') === '24' ? '00' : get('hour');
    const datePart = shortDate ? `${get('month')}-${get('day')}` : `${get('year')}-${get('month')}-${get('day')}`;
    return `${datePart} ${hh}:${get('minute')}:${get('second')} ${tzSuffix}`;
  } catch (_) {
    // 兜底：手动 +8 小时偏移
    const bj = new Date(dt.getTime() + 8 * 3600 * 1000);
    const pad = n => String(n).padStart(2, '0');
    const datePart = shortDate
      ? `${pad(bj.getUTCMonth() + 1)}-${pad(bj.getUTCDate())}`
      : `${bj.getUTCFullYear()}-${pad(bj.getUTCMonth() + 1)}-${pad(bj.getUTCDate())}`;
    return `${datePart} ${pad(bj.getUTCHours())}:${pad(bj.getUTCMinutes())}:${pad(bj.getUTCSeconds())} ${tzSuffix}`;
  }
}

function fmtEventTime(iso) {
  return fmtBjTime(iso, { shortDate: true });
}

function formatEventDetail(ev) {
  const rawPayload = (ev && ev.data !== undefined && ev.data !== null) ? ev.data : (ev && ev.details !== undefined ? ev.details : null);
  const d = rawPayload && typeof rawPayload === 'object' ? rawPayload : null;
  if (!d) return localizeBackendText(String(rawPayload || '-'));
  const kind = String(ev.event || '');
  if (kind === 'loop') {
    const modeTxt = d.mode === 'live' ? loc('实盘', 'Live') : loc('模拟盘', 'Paper');
    const stratMap = isNonZhLang() ? STRATEGY_SHORT_EN : STRATEGY_SHORT;
    const rawStrat = stratMap[d.strategy_mode] || d.strategy_mode || '-';
    const strat = _curLang === 'zh-TW' ? toZhTW(rawStrat) : rawStrat;
    const cashTxt = typeof d.cash === 'number' ? fmtUsd(d.cash) : '-';
    const ksTxt = d.kill_switch ? loc(' · 【急停已激活】', ' · [KILL ACTIVE]') : '';
    return loc(
      `${modeTxt}扫描完成 · 现金 ${cashTxt} · 持仓 ${d.positions ?? 0} 只 · 挂单 ${d.open_orders ?? 0} 笔 · 策略 ${strat}${ksTxt}`,
      `${modeTxt} scan · Cash ${cashTxt} · ${d.positions ?? 0} pos · ${d.open_orders ?? 0} orders · ${strat}${ksTxt}`
    );
  }
  if (kind === 'llm') {
    const c = d.counts || {};
    const statusTxt = d.fresh ? loc('已刷新', 'refreshed') : loc('沿用缓存', 'cached');
    const errTxt = d.error ? loc(` · 提示：${localizeBackendText(d.error)}`, ` · Note: ${localizeBackendText(d.error)}`) : '';
    return loc(
      `LLM大模型风险灯${statusTxt}：绿灯 ${c.green ?? 0} · 黄灯 ${c.yellow ?? 0} · 红灯 ${c.red ?? 0}${errTxt}`,
      `LLM light ${statusTxt}: Green ${c.green ?? 0} · Yellow ${c.yellow ?? 0} · Red ${c.red ?? 0}${errTxt}`
    );
  }
  if (kind === 'order' || kind === 'fill') {
    const side = d.side === 'BUY' ? loc('买入', 'BUY') : (d.side === 'SELL' ? loc('卖出', 'SELL') : (d.side || ''));
    const sym = d.symbol ? symText(d.symbol) : '';
    const qty = d.quantity !== undefined ? loc(`${d.quantity} 股`, `${d.quantity} sh`) : '';
    const px = typeof d.price === 'number' ? `@ $${d.price.toFixed(2)}` : (typeof d.limit_price === 'number' ? loc(`限价 $${d.limit_price.toFixed(2)}`, `LMT $${d.limit_price.toFixed(2)}`) : '');
    const reason = d.reason ? ` · ${localizeBackendText(d.reason)}` : '';
    return `${side} ${sym} ${qty} ${px}${reason}`.trim();
  }
  if (kind === 'signal') {
    const sym = d.symbol ? symText(d.symbol) : '';
    const act = d.action || '';
    const sc = typeof d.score === 'number' ? loc(`（评分 ${d.score.toFixed(1)}）`, `(Score ${d.score.toFixed(1)})`) : '';
    return `${sym} ${act}${sc}${d.reason ? ' · ' + localizeBackendText(d.reason) : ''}`.trim();
  }
  if (kind === 'risk_reject') {
    return `${loc('风控拦截', 'Risk Reject')}${d.symbol ? ' ' + symText(d.symbol) : ''}${loc('：', ': ')}${localizeBackendText(d.reason || d.message || JSON.stringify(d))}`;
  }
  if (kind === 'error' || kind === 'crash') {
    return `${loc('运行异常：', 'Runtime Error: ')}${localizeBackendText(d.message || d.error || JSON.stringify(d))}`;
  }
  if (kind === 'AGENT_MCP_TOOL_CALL') {
    const actor = d.actor || 'agent';
    const tool = d.tool || '-';
    const tier = d.tier !== undefined ? `T${d.tier}` : '';
    const outcome = d.outcome || 'ok';
    return loc(
      `调用方 ${actor} · 工具 ${tool}${tier ? ' (' + tier + ')' : ''} · 结果 ${outcome}`,
      `Actor ${actor} · Tool ${tool}${tier ? ' (' + tier + ')' : ''} · ${outcome}`
    );
  }
  if (kind.startsWith('CLOUD_EXECUTOR_')) {
    const url = d.url || '-';
    const okTxt = d.ok === false ? loc('失败', 'Failed') : loc('成功', 'OK');
    const rtt = typeof d.rtt_ms === 'number' ? ` · ${d.rtt_ms.toFixed(2)}ms` : '';
    return loc(`节点 ${url} · 状态 ${okTxt}${rtt}`, `Node ${url} · ${okTxt}${rtt}`);
  }
  if (d.reason || d.message) {
    return localizeBackendText(String(d.reason || d.message));
  }
  return JSON.stringify(d);
}

function renderEvents(rawEvents) {
  const box = $('eventsBox');
  const rev = rawEvents.toReversed();
  const filtered = rev.filter(ev => {
    const e = String(ev.event || '');
    const sev = String(ev.severity || '').toUpperCase();
    if (_eventFilter === 'trade') return ['order', 'fill', 'signal', 'rebalance'].includes(e);
    if (_eventFilter === 'llm') return e === 'llm';
    if (_eventFilter === 'warn') return ['risk_reject', 'error', 'crash'].includes(e) || sev === 'WARNING' || sev === 'CRITICAL' || e.includes('KILL');
    return true;
  });
  if (filtered.length === 0) {
    pqSetHtml(box, `<div class="empty">${t('empty_events')}</div>`);
    return;
  }
  const evNameMap = isNonZhLang() ? EVENT_NAMES_EN : EVENT_NAMES;
  // Android Grouped Activity Timeline：将连续完全一致的常规心跳扫描折叠计数（附 ×N 胶囊）
  const grouped = [];
  for (const ev of filtered) {
    const eName = String(ev.event || '');
    const summary = formatEventDetail(ev);
    const prev = grouped[grouped.length - 1];
    if (prev && eName === 'loop' && prev.eName === 'loop' && prev.summary === summary) {
      prev.repeat += 1;
      prev.oldestTime = ev.time || ev.ts_utc || ev.ts || prev.oldestTime;
      continue;
    }
    grouped.push({ ev, eName, summary, repeat: 1, oldestTime: ev.time || ev.ts_utc || ev.ts || '' });
  }

  let html = '<div class="m3-timeline-list events-flow">';
  for (const g of grouped) {
    const ev = g.ev;
    const eName = g.eName;
    const sev = String(ev.severity || '').toUpperCase();
    const isLoss = ['error', 'crash', 'risk_reject'].includes(eName) || sev === 'CRITICAL' || eName.includes('KILL');
    const isWarn = sev === 'WARNING' || eName === 'llm';
    const isGain = ['fill', 'rebalance'].includes(eName);
    const cls = isLoss ? 'pill-loss' : (isWarn ? 'pill-warn' : (isGain ? 'pill-gain' : 'pill-info'));
    const tone = isLoss ? 'loss' : (isWarn ? 'warn' : (isGain ? 'gain' : 'info'));
    const rawPayload = (ev.data !== undefined && ev.data !== null) ? ev.data : (ev.details !== undefined ? ev.details : {});
    const rawJson = JSON.stringify(rawPayload);
    const evTime = ev.time || ev.ts_utc || ev.ts || '';
    const bjFull = fmtBjTime(evTime);
    const evLabelRaw = evNameMap[eName] || eName;
    const evLabel = _curLang === 'zh-TW' ? toZhTW(evLabelRaw) : evLabelRaw;
    const repeatChip = g.repeat > 1
      ? `<span class="pill pill-mute m3-tl-repeat" title="${escapeHtml(loc(`连续折叠 ${g.repeat} 个相同心跳，最早 ${fmtBjTime(g.oldestTime)}`, `Grouped ${g.repeat} identical scans since ${fmtBjTime(g.oldestTime)}`))}">×${g.repeat}</span>`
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
  pqSetHtml(box, html);
}

function pqFlushDeferredUsRender() {
  if (_insideRenderDashboard) {
    _usDomRenderDirty = false;
    return;
  }
  if (_usDomRenderDirty && _lastData) {
    _usDomRenderDirty = false;
    renderDashboard(_lastData);
  }
}
window.pqFlushDeferredUsRender = pqFlushDeferredUsRender;

function renderDashboard(d) {
  if (!d) return;
  _insideRenderDashboard = true;
  try {
    _renderDashboardInner(d);
  } finally {
    _insideRenderDashboard = false;
  }
}

function engineModeText(s, kill) {
  if (kill || s.safe_paused) return loc('已暂停', 'Paused');
  const heartbeatAge = Date.now() - Date.parse(s.heartbeat_utc);
  const recent = heartbeatAge >= 0 && heartbeatAge <= (s.session_open ? 180000 : 360000);
  return s.mode === 'live'
    ? (recent ? loc('实盘运行中', 'Live Running') : loc('实盘快照', 'Live snapshot'))
    : s.mode === 'paper'
      ? (recent ? loc('模拟盘运行中', 'Paper Running') : loc('模拟盘快照', 'Paper snapshot'))
      : loc('运行状态未核实', 'Status unconfirmed');
}

function _renderDashboardInner(d) {
  if (_tabPinnedVenue && d.system?.venue && d.system.venue !== _tabPinnedVenue) return;
  _symbolNames = Object.assign({}, DEFAULT_SYMBOL_NAMES, d.symbol_names || {});
  const s = d.status || {};
  const sys = d.system || {};
  try {
    if (!localStorage.getItem('pq-lang') && sys.language && sys.language !== _curLang) {
      setLanguage(sys.language, false);
    }
  } catch (_) {}
  if (sys.dashboard_poll_seconds && Number(sys.dashboard_poll_seconds) !== _pollSec) {
    resetPollTimer(sys.dashboard_poll_seconds);
  }
  const kill = Boolean(d.kill_switch);
  $('killBanner').style.display = kill ? 'block' : 'none';
  const pauseEl = $('pauseBanner');
  if (s.safe_paused) {
    const lastErrEv = (d.events || []).findLast(e => e.event === 'error' || e.event === 'crash');
    const rawMsg = s.last_error || (lastErrEv && lastErrEv.data && lastErrEv.data.message) || '';
    const errMsg = rawMsg ? loc(`（最近原因：${localizeBackendText(rawMsg)}）`, ` (last error: ${localizeBackendText(rawMsg)})`) : '';
    pauseEl.textContent = loc(
      `引擎已安全暂停：连续异常 ${s.consecutive_errors || 5} 次${errMsg}。如网络已恢复，下个周期将自动自愈。`,
      `Engine safe-paused after ${s.consecutive_errors || 5} consecutive errors${errMsg}. Auto-recovers once network stabilizes.`
    );
    pauseEl.style.display = 'block';
  } else {
    pauseEl.style.display = 'none';
  }

  const dot = $('liveDot');
  dot.className = 'dot ' + ((kill || s.safe_paused) ? 'stop' : (s.session_open ? '' : 'idle'));
  let syncText = loc(
    `模拟盘待启动 · 看板每 ${_pollSec} 秒自动刷新`,
    `Paper engine idle · polling every ${_pollSec}s`
  );
  if (s.updated_at || d.server_utc) {
    const pickIso = d.server_utc || s.updated_at;
    if (typeof updateTopbarSyncTime === 'function') {
      updateTopbarSyncTime(pickIso, Boolean(s.safe_paused));
    } else {
      $('updatedAt').textContent =
        _formatTopbarSyncText(pickIso) + (s.safe_paused ? loc(' · 连续异常已暂停', ' · Safe-Paused') : '');
    }
  } else if (s.updated_et) {
    if (!_lastTopbarSyncMs) {
      $('updatedAt').textContent =
        `${s.updated_et}` + (s.safe_paused ? loc(' · 连续异常已暂停', ' · Safe-Paused') : '');
    }
  } else if (!_lastTopbarSyncMs) {
    $('updatedAt').textContent =
      syncText + (s.safe_paused ? loc(' · 连续异常已暂停', ' · Safe-Paused') : '');
  }

  const prevVenue = _activeVenueId;
  const resolvedVenue = String(_tabPinnedVenue || sys.venue || 'schwab').toLowerCase();
  if (!_tabPinnedVenue && _KNOWN_VENUES.includes(resolvedVenue)) {
    setTabPinnedVenue(resolvedVenue, true);
  }
  _activeVenueId = resolvedVenue;
  _activeDomain = String(
    sys.active_domain
    || (['binance', 'bybit', 'okx', 'bitget', 'gateio', 'kucoin', 'hyperliquid'].includes(_activeVenueId) ? 'crypto' : 'tradfi')
  ).toLowerCase();
  _activeExchangeProfile = sys.exchange_profile || null;
  try {
    const tabVenueNames = {
      schwab: loc('嘉信 Schwab', 'Schwab'),
      ibkr: 'IBKR',
      alpaca: 'Alpaca',
      tradier: 'Tradier',
      binance: loc('币安 Binance', 'Binance'),
      bybit: 'Bybit',
      okx: 'OKX',
      bitget: 'Bitget',
      gateio: 'Gate.io',
      kucoin: 'KuCoin',
      hyperliquid: 'Hyperliquid',
    };
    const vTitle = tabVenueNames[_activeVenueId] || _activeVenueId.toUpperCase();
    document.title = `PrismQuant · ${vTitle}`;
  } catch (_) {}
  if (prevVenue && prevVenue !== _activeVenueId) {
    _cryptoOmniCache = null;
    _curCryptoPool = 'crypto_major';
    _poolUserPinned = false;
    _subTabUserPinned = false;
  }
  if (sys.crypto_sub_tab && !_subTabUserPinned) {
    _curCryptoSubTab = sys.crypto_sub_tab === 'prediction' ? 'prediction' : 'derivatives';
  }
  if (sys.crypto_trade_scope && !_scopeUserPinned) {
    _curCryptoTradeScope = sys.crypto_trade_scope;
    syncCryptoScopeButtons();
  }
  if (sys.crypto_leverage_mode && !_levUserPinned) {
    _curFuturesLevMode = sys.crypto_leverage_mode;
  }
  applyDomainAndSubTabDom(false);
  if ((typeof sys.futures_leverage === 'number' || sys.crypto_leverage_mode) && !_levUserPinned) {
    if (typeof sys.futures_leverage === 'number') _curFuturesLev = sys.futures_leverage;
    syncFuturesLevButtons();
  }
  if (sys.crypto_scan_pool && !_poolUserPinned) {
    _curCryptoPool = sys.crypto_scan_pool;
    syncCryptoPoolButtons();
  }

  const isCryptoTrack = sys.market_track === 'crypto_spot';
  const modeName = engineModeText(s, kill);
  const usPhase = String(s.session_phase || (sys.session_info && sys.session_info.session_phase) || '').toLowerCase();
  const usPhaseOpenPill = (ph) => {
    if (ph === 'pre_market') return `<span class="pill pill-info">${loc('美股盘前 (23h)', 'US Pre-Market (23h)')}</span>`;
    if (ph === 'after_hours') return `<span class="pill pill-info">${loc('美股盘后 (23h)', 'US After-Hours (23h)')}</span>`;
    if (ph === 'overnight') return `<span class="pill pill-turbo">${loc('美股夜盘 (23h)', 'US Overnight (23h)')}</span>`;
    return `<span class="pill pill-gain">${loc('美股交易中', 'US Market Open')}</span>`;
  };
  const sess = isCryptoTrack
    ? `<span class="pill pill-info">${loc('7×24 加密现货', '24/7 Spot Crypto')}</span>`
    : typeof (s.session_open ?? sys.session_info?.session_open) !== 'boolean'
      ? loc('交易时段待核实', 'Session unconfirmed')
      : ((s.session_open ?? sys.session_info?.session_open)
      ? usPhaseOpenPill(usPhase)
      : (usPhase === 'maintenance'
        ? `<span class="pill pill-warn">${loc('清算维护 (20–21 ET)', 'Maintenance (20–21 ET)')}</span>`
        : `<span class="pill pill-mute">${loc('休市/盘外', 'Closed / Off-Hours')}</span>`));
  const sigVals = Object.values(s.signals || {});
  const regimeVal = sigVals.length && sigVals[0] && sigVals[0].regime ? sigVals[0].regime : '';
  const regimeMap = {
    PULSE_ACTIVE: `<span class="pill pill-gain">${loc('1s 秒级脉冲 · 4槽狙击', '1s Pulse Active · 4 Slots')}</span>`,
    BULL_OFFENSE: `<span class="pill pill-gain">${loc('牛市全攻 · 3槽', 'Bull Offense · 3 Slots')}</span>`,
    CAUTIOUS: `<span class="pill pill-warn">${loc('震荡精选', 'Cautious Select')}</span>`,
    BEAR_CRASH: `<span class="pill pill-loss">${loc('熊市盾牌 · 空仓避飞刀', 'Bear Shield · Cash Defense')}</span>`,
  };
  const regimePill = regimeMap[regimeVal] ? (' ' + regimeMap[regimeVal]) : '';
  const turbo = d.calm_bull_turbo || s.calm_bull_turbo || null;
  let turboBadge = '';
  let turboSysPill = '';
  if (turbo && turbo.label) {
    const tgtMult = Number(turbo.target_gross_mult ?? 1.0);
    const tCls = tgtMult > 1.01 ? 'pill-turbo' : (tgtMult < 0.99 ? 'pill-warn' : 'pill-info');
    const actRatio = typeof turbo.actual_gross_ratio === 'number' ? turbo.actual_gross_ratio : null;
    const ratioHint = actRatio !== null && actRatio > 0.005 ? loc(` · 实际 ${actRatio.toFixed(2)}×`, ` · Actual ${actRatio.toFixed(2)}x`) : '';
    const turboLabel = localizeBackendText(turbo.label);
    const turboTitle = loc(
      `模拟盘只读状态 · 目标仓位 ${tgtMult.toFixed(2)}×${ratioHint} · 实盘永久零融资`,
      `Paper read-only state · Target gross ${tgtMult.toFixed(2)}x${ratioHint} · Zero-margin live`
    );
    turboBadge = ` <span class="pill ${tCls}" title="${escapeHtml(turboTitle)}">${escapeHtml(turboLabel)}</span>`;
    turboSysPill = `<span class="sys-item">${loc('仓位档位', 'Leverage')} <span class="pill ${tCls}" title="${escapeHtml(turboTitle)}">${escapeHtml(turboLabel)}${escapeHtml(ratioHint)}</span></span>`;
  }
  $('modeBadge').innerHTML = `<span class="pill ${s.mode ? 'pill-info' : 'pill-mute'}">${escapeHtml(modeName)}</span> ${sess}${regimePill}${turboBadge}`;
  const stratDescMap = isNonZhLang() ? STRATEGY_NAMES_EN : STRATEGY_NAMES;
  const rawStratDesc = stratDescMap[s.strategy_mode] || loc('策略待核实', 'Strategy unavailable');
  const stratDesc = _curLang === 'zh-TW' ? toZhTW(rawStratDesc) : rawStratDesc;
  $('modeSub').textContent = `${stratDesc} · ${loc(`每 ${_pollSec} 秒同步`, `Sync ${_pollSec}s`)}`;

  const si = sys.session_info || {};
  const usage = ((s.llm || {}).usage) || {};
  const llmErr = (s.llm || {}).last_error;
  const spentVal = typeof sys.llm_spent_usd === 'number'
    ? sys.llm_spent_usd
    : (typeof usage.spent_usd === 'number' ? usage.spent_usd : 0);
  const capVal = typeof sys.llm_cost_cap_usd === 'number'
    ? sys.llm_cost_cap_usd
    : (typeof usage.cap_usd === 'number' ? usage.cap_usd : 10);
  const spent = '$' + Number(spentVal || 0).toFixed(3);
  const capNum = Number(capVal);
  const cap = Number.isFinite(capNum)
    ? ('$' + (Math.abs(capNum - Math.round(capNum)) < 1e-6 ? capNum.toFixed(0) : capNum.toFixed(2)))
    : '$10';
  const vs = s.vol_signal || {};
  let volPill = '';
  if (vs && vs.panic_level) {
    const vCls = vs.panic_level === 'BACKWARDATION' ? 'pill-loss' : (vs.panic_level === 'ELEVATED' ? 'pill-warn' : 'pill-gain');
    const multTxt = typeof vs.size_multiplier === 'number' ? vs.size_multiplier.toFixed(2) : '0.78';
    const vLabel = vs.panic_level === 'BACKWARDATION'
      ? loc(`恐慌倒挂 · ×${multTxt}仓位`, `Panic Inverted · ${multTxt}x Size`)
      : (vs.panic_level === 'ELEVATED' ? loc('波动升温', 'Vol Elevated') : loc('期限结构平静', 'Term Calm'));
    const ratioTxt = typeof vs.term_ratio === 'number' ? (' ' + vs.term_ratio.toFixed(2)) : '';
    volPill = `<span class="sys-item">${loc('VIX/期权', 'VIX/Opt')} <span class="pill ${vCls}">${vLabel}${escapeHtml(ratioTxt)}</span></span>`;
  }
  const mlm = s.ml_model || {};
  let mlPill = '';
  if (mlm && typeof mlm.fitted === 'boolean') {
    const mCls = mlm.fitted ? 'pill-info' : 'pill-mute';
    const mTxt = mlm.fitted
      ? loc(`Ridge 影子 · ${mlm.n_samples || 0}样本 (IC ${Number(mlm.train_ic || 0).toFixed(3)})`, `Ridge Shadow · ${mlm.n_samples || 0} rows (IC ${Number(mlm.train_ic || 0).toFixed(3)})`)
      : loc('影子样本热身中', 'Shadow ML warming up');
    mlPill = `<span class="sys-item">${loc('ML 因果模型', 'Causal ML')} <span class="pill ${mCls}">${escapeHtml(mTxt)}</span></span>`;
  }
  const isCryptoDomain = (_activeDomain === 'crypto') || isCryptoTrack;
  const activeVenue = sys.venue || 'schwab';
  const exProf = _activeExchangeProfile || {};
  const venueShortMap = isNonZhLang()
    ? {
      schwab: 'Schwab', ibkr: 'IBKR', alpaca: 'Alpaca', tradier: 'Tradier',
      binance: 'Binance Omni', bybit: 'Bybit Omni', okx: 'OKX Omni',
      bitget: 'Bitget Omni', gateio: 'Gate.io Omni', kucoin: 'KuCoin Omni', hyperliquid: 'Hyperliquid DEX',
    }
    : {
      schwab: '嘉信 Schwab', ibkr: '盈透 IBKR', alpaca: 'Alpaca 美股', tradier: 'Tradier 美股',
      binance: '币安综合平台', bybit: 'Bybit 综合平台', okx: 'OKX 综合平台',
      bitget: 'Bitget 综合平台', gateio: 'Gate.io 综合平台', kucoin: '库币 KuCoin', hyperliquid: 'Hyperliquid DEX',
    };
  const venueShortRaw = venueShortMap[activeVenue] || exProf.display_name || activeVenue.toUpperCase();
  const venueShort = _curLang === 'zh-TW' ? toZhTW(venueShortRaw) : venueShortRaw;
  const venueOk = activeVenue === 'schwab' ? Boolean(sys.schwab_ready) : Boolean(sys.venue_ready ?? true);
  const venueStateTxt = activeVenue === 'schwab'
    ? (venueOk ? loc('已就绪', 'Ready') : loc('未授权', 'Auth Req'))
    : (isCryptoDomain
      ? loc('衍生品 / 现货就绪', 'Perps & Spot Ready')
      : (activeVenue === 'ibkr'
        ? loc('网关待连', 'Gateway Pending')
        : (venueOk ? loc('API 已就绪', 'API Ready') : loc('待配密钥', 'Key Req'))));
  const llmProv = sys.llm_provider || 'deepseek';
  const llmEnabled = sys.llm_enabled !== false;
  const llmOk = llmProv === 'deepseek' ? Boolean(sys.deepseek_configured) : Boolean(sys.llm_configured);
  const llmOffline = llmEnabled && llmProv === 'ollama' && sys.llm_reachable === false;
  const llmPillHtml = !llmEnabled
    ? `<span class="pill pill-mute">${loc('已关闭(纯规则)', 'Off (Rules Only)')}</span>`
    : (llmOffline
      ? `<span class="pill pill-warn">${escapeHtml(llmProv)} · ${loc('未启动', 'Offline')}</span>`
      : (llmOk ? `<span class="pill pill-gain">${escapeHtml(llmProv)} · ${loc('已就绪', 'Ready')}</span>` : `<span class="pill pill-loss">${escapeHtml(llmProv)} · ${loc('未配置', 'Missing Key')}</span>`));
  const llmGatewayTitle = llmOffline
    ? loc('本机 Ollama 服务未运行（127.0.0.1:11434）· 点击切换云端 API 或关闭 LLM大模型', 'Local Ollama service is offline (127.0.0.1:11434) · Click to switch cloud API or disable LLM')
    : loc('点击配置第三方 LLM大模型 API', 'Configure LLM gateway & API keys');
  const llmErrText = String(llmErr || '').trim();
  const isRedundantOllamaOfflineErr = llmOffline && /ollama.*(网络连接失败|本地服务未启动|network connection failed|local service offline)/i.test(llmErrText);
  const llmErrBadge = (llmEnabled && llmErrText && !isRedundantOllamaOfflineErr)
    ? '<span class="pill pill-warn">' + escapeHtml(localizeBackendText(llmErrText)) + '</span>'
    : '';

  const isAgg = sys.crypto_risk_profile === 'micro_challenge' || sys.crypto_risk_profile === 'aggressive';
  const cryptoProfileTag = isCryptoDomain
    ? `<span class="sys-item sys-link" onclick="openSettingsDrawer('crypto-ops')">${loc('风控档位', 'Profile')} <span class="pill ${isAgg ? 'pill-warn' : 'pill-info'}">${isAgg ? loc('积极进取', 'Aggressive') : loc('标准稳健', 'Standard')}</span></span>`
    : '';

  const tokH = sys.schwab_token_health || {};
  let schwabTokTag = '';
  if (!isCryptoDomain && String(sys.venue || 'schwab').toLowerCase() === 'schwab' && tokH.configured) {
    if (tokH.status === 'expired') {
      schwabTokTag = `<span class="sys-item sys-link" onclick="openSettingsDrawer('venue')" title="${escapeHtml(loc('嘉信 7 天刷新令牌已过期，点击一键重授权恢复实时行情', 'Schwab 7-day refresh token expired. Click to re-authorize'))}"><span class="pill pill-loss">${loc('嘉信令牌已失效 · 去重授权', 'Schwab Token Expired · Re-Auth')}</span></span>`;
      if (!window.__pqSchwabTokWarned && typeof pushNotification === 'function') {
        window.__pqSchwabTokWarned = true;
        pushNotification({
          id: 'schwab-token-expired',
          category: 'system',
          level: 'warn',
          title: loc('嘉信 OAuth2 令牌已过期', 'Schwab OAuth2 Token Expired'),
          body: loc('嘉信 7 天刷新令牌已失效，请前往「设置 → 交易渠道」一键重授权以恢复实时行情。', 'Schwab 7-day refresh token expired. Open Settings -> Venue to re-authorize.'),
          source: 'SCHWAB',
          ts: new Date().toISOString(),
        });
      }
    } else if (tokH.status === 'expiring_soon') {
      const hrs = typeof tokH.hours_remaining === 'number' ? Math.max(0.1, tokH.hours_remaining).toFixed(1) : '<24';
      schwabTokTag = `<span class="sys-item sys-link" onclick="openSettingsDrawer('venue')" title="${escapeHtml(loc('嘉信 7 天刷新令牌即将到期，建议提前一键续签', 'Schwab 7-day refresh token expiring soon. Click to renew'))}"><span class="pill pill-warn">${loc(`嘉信令牌剩 ${hrs}h · 建议续签`, `Schwab Token ${hrs}h · Renew`)}</span></span>`;
    }
  }

  $('sysBar').innerHTML = `
    <div class="sys-group">
      <span class="sys-item sys-link" onclick="openSettingsDrawer('venue')" title="${escapeHtml(loc('点击切换当前标签页渠道或配置密钥', 'Switch venue for this tab or configure credentials'))}">${loc('渠道', 'Venue')} <b>${escapeHtml(venueShort)}</b> <span class="pill ${venueOk ? 'pill-gain' : 'pill-loss'}">${venueStateTxt}</span></span>
      ${schwabTokTag}
      <span class="sys-item sys-link" onclick="openSettingsDrawer('llm')" title="${escapeHtml(llmGatewayTitle)}">${loc('LLM大模型网关', 'LLM Gateway')} ${llmPillHtml}</span>
      <span class="sys-item sys-link" onclick="openSettingsDrawer('llm')" title="${escapeHtml(loc('点击配置第三方 LLM大模型 API 与费用上限', 'Configure LLM gateway & budget cap'))}">${loc('LLM大模型预算', 'LLM Budget')} <b>${escapeHtml(spent)}</b> / ${escapeHtml(cap)} ${llmErrBadge}</span>
      ${isCryptoDomain ? cryptoProfileTag : `${volPill}${turboSysPill}${mlPill}`}
    </div>
    <div class="sys-group">
      <span class="sys-item">${isCryptoDomain
        ? `<span class="pill pill-info">${loc('7×24 加密衍生品全天候运行', '24/7 Crypto Derivatives Session')}</span>`
        : (si.session_open
          ? (si.session_phase === 'overnight'
            ? `<span class="pill pill-turbo">${loc('美股 5×23 夜盘时段', 'US 5×23 Overnight')}</span>`
            : (si.session_phase === 'pre_market'
              ? `<span class="pill pill-info">${loc('美股 5×23 盘前时段', 'US 5×23 Pre-Market')}</span>`
              : (si.session_phase === 'after_hours'
                ? `<span class="pill pill-info">${loc('美股 5×23 盘后时段', 'US 5×23 After-Hours')}</span>`
                : `<span class="pill pill-gain">${loc('美股常规交易时段', 'US Regular Session')}</span>`)))
          : (si.session_phase === 'maintenance'
            ? `<span class="pill pill-warn">${loc('美股清算维护窗 (20:00–21:00 ET)', 'US Maintenance (20:00–21:00 ET)')}</span>`
            : loc('下次开盘（北京时间）', 'Next Open (CST) ') + '<b>' + escapeHtml(si.current_or_next_open_bj || '-') + '</b>'))}</span>
    </div>`;

  const alerts = isCryptoDomain ? [] : (si.upcoming_alerts || []);
  const ab = $('alertBanner');
  ab.style.display = alerts.length ? 'block' : 'none';
  ab.textContent = alerts.length
    ? loc('近期美股休市提醒：', 'Upcoming US Market Holidays: ') + alerts.map(a => localizeBackendText(a)).join(loc('；', '; '))
    : '';

  renderExecCommandBar(sys);
  renderVaultBadge(sys);
  if (sys && sys.security_vault) {
    renderSecurityVaultPane({ vault: sys.security_vault });
  }
  if (typeof renderSurvivalDisciplineCard === 'function') {
    renderSurvivalDisciplineCard(d.survival_discipline || null);
  }

  const usHiddenNow = isCryptoDomain || document.documentElement.dataset.immersive === '1';
  if (usHiddenNow) {
    _usDomRenderDirty = true;
    renderGlobalFooter(d);
    ingestDashboardEventsForNotif(d);
    if (typeof window.refreshRiskCenter === 'function') {
      window.refreshRiskCenter(false);
    }
    return;
  }
  _usDomRenderDirty = false;

  const ledger = d.paper_ledger || {};
  const paperCap = $('paperCapPill');
  paperCap.textContent = typeof ledger.initial_capital === 'number'
    ? loc('本金 $', 'Cap $') + ledger.initial_capital.toLocaleString('en-US', { maximumFractionDigits: 0 })
    : loc('本金待核实', 'Initial capital unknown');
  const paper = s.mode === 'paper' ? s : {};
  const cash = paper.cash ?? ledger.cash ?? null;
  const eq = paper.equity ?? ledger.equity ?? (ledger.positions && !Object.keys(ledger.positions).length ? cash : null);
  const pnl = paper.daily_pnl;
  $('equityVal').textContent = typeof eq === 'number' ? fmtUsd(eq) : '-';

  const marginBorrowed = s.mode !== 'live' && typeof d.margin_borrowed_usd === 'number'
    ? d.margin_borrowed_usd
    : (turbo && typeof turbo.margin_borrowed_usd === 'number'
      ? turbo.margin_borrowed_usd
      : (typeof cash === 'number' && cash < 0 ? Math.abs(cash) : 0));
  const marginInterest = typeof d.margin_interest_paid === 'number'
    ? d.margin_interest_paid
    : (turbo && typeof turbo.margin_interest_paid === 'number'
      ? turbo.margin_interest_paid
      : Number(ledger.margin_interest_paid || 0));
  const cashFootEl = $('cashFoot');
  if ((typeof cash === 'number' && cash < -1e-6) || marginBorrowed > 0.005) {
    const borrowedVal = marginBorrowed > 0.005 ? marginBorrowed : Math.abs(Number(cash || 0));
    cashFootEl.innerHTML = `<span class="pill pill-turbo">${loc(`融资借入 ${fmtUsd(borrowedVal)} · 累计计息 ${fmtUsd(marginInterest)}`, `Margin ${fmtUsd(borrowedVal)} · Int ${fmtUsd(marginInterest)}`)}</span>`;
  } else {
    const intSuffix = marginInterest > 0.005 ? ` <span class="muted">· ${loc('累计计息', 'Interest')} ${fmtUsd(marginInterest)}</span>` : '';
    cashFootEl.innerHTML = `${loc('可用现金', 'Available Cash')} <b id="cashVal" style="color:var(--ink)">${typeof cash === 'number' ? fmtUsd(cash) : '-'}</b>${intSuffix}`;
  }

  const ruleFootEl = $('paperRuleFoot');
  if (ruleFootEl) {
    ruleFootEl.textContent = (turbo && turbo.enabled)
      ? loc('模拟盘专属 1.35× 顺风加速 · 年化 6.5% 计息 · 实盘零融资', 'Paper 1.35x Calm-Bull Turbo · 6.5% APR · Zero-Margin Live')
      : t('kpi_rule_default');
  }

  const pnlEl = $('pnlVal');
  pnlEl.textContent = Number.isFinite(pnl) ? fmtSignedUsd(pnl) : '—';
  pnlEl.className = 'kpi-num ' + (Number.isFinite(pnl) ? pnlClass(pnl) : '');

  const posMap = paper.positions || ledger.positions || {};
  const posKeys = Object.keys(posMap);
  const orders = paper.open_orders || ledger.open_orders || [];

  let pCost = 0, pMv = 0, hasVal = posKeys.length > 0;
  for (const sym of posKeys) {
    const p = posMap[sym];
    const q = Number(p.quantity || 0), ap = Number(p.avg_price || 0), mv = Number(p.market_value || 0);
    if (q > 0 && ap > 0 && mv > 0) {
      pCost += q * ap;
      pMv += mv;
    } else hasVal = false;
  }
  const pOpenEl = $('paperOpenPnlVal');
  const pPctPill = $('paperOpenPctPill');
  const pOpenSub = $('paperOpenSub');
  if (hasVal && pCost > 0) {
    const diff = pMv - pCost;
    const pct = (diff / pCost) * 100;
    pOpenEl.textContent = fmtSignedUsd(diff);
    pOpenEl.className = 'kpi-num ' + pnlClass(diff);
    pPctPill.textContent = `${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%`;
    pPctPill.className = 'pill ' + (diff >= 0 ? 'pill-gain' : 'pill-loss');
    pOpenSub.textContent = loc(`持仓总成本 ${fmtUsd(pCost)} · 市值 ${fmtUsd(pMv)}`, `Cost ${fmtUsd(pCost)} · MV ${fmtUsd(pMv)}`);
  } else {
    const knownFlat = !posKeys.length && Boolean(paper.positions || ledger.positions);
    pOpenEl.textContent = knownFlat ? '$0.00' : '—';
    pOpenEl.className = 'kpi-num';
    pPctPill.textContent = knownFlat ? loc('空仓', 'Flat') : loc('待估值', 'Pending');
    pPctPill.className = 'pill pill-mute';
    pOpenSub.textContent = !knownFlat ? loc('等待实时报价计算浮盈亏', 'Waiting for live quote valuation') : t('kpi_open_sub_empty');
  }

  const val = d.paper_validation || {};
  const pg = d.paper_progress || {};
  const cDay = Number(pg.calendar_days ?? 0), cMin = Number(pg.min_calendar_days ?? 90);
  const tDay = Number(pg.trading_days ?? 0), tMin = Number(pg.min_trading_days ?? 60);
  $('valBadge').innerHTML = val.pass
    ? `<span class="pill pill-gain">${loc('已达标', 'Passed')}</span>`
    : `<span class="pill pill-warn">${loc('验收中', 'Validating')}</span>`;
  $('valNums').textContent = loc(
    `日历 ${cDay}/${cMin} 天 · 交易日 ${tDay}/${tMin} 天`,
    `Cal ${cDay}/${cMin}d · Trad ${tDay}/${tMin}d`
  );
  const pctDone = Math.min(100, Math.round(Math.min(cDay / Math.max(cMin, 1), tDay / Math.max(tMin, 1)) * 100));
  $('valProgBar').style.width = pctDone + '%';

  if (!pg.paper_id && d.system?.view_only) {
    $('valBadge').textContent = loc('待核实', 'Unverified');
    $('valNums').textContent = loc('历史账本归属未核实', 'Ledger origin unconfirmed');
  }

  const lights = ((s.llm || {}).lights) || {};
  const signals = s.signals || {};
  const ordToday = Number(s.orders_today ?? 0);
  const ordMax = Number(s.max_orders_per_day ?? 0);
  const quotaStr = ordMax > 0
    ? ` · ${loc(`今日开仓 ${ordToday}/${ordMax}`, `Entries ${ordToday}/${ordMax}`)}`
    : (ordToday > 0 ? ` · ${loc(`今日开仓 ${ordToday} 笔`, `Entries ${ordToday}`)}` : '');
  $('posCountMeta').textContent = loc(
    `${posKeys.length} 持仓 · ${orders.length} 挂单${quotaStr}`,
    `${posKeys.length} pos · ${orders.length} ord${quotaStr}`
  );
  let posHtml = '';
  if (!paper.positions && !ledger.positions) {
    $('posCountMeta').textContent = loc('待核实', 'Unverified');
    posHtml = `<div class="empty">${loc('尚未收到该渠道的模拟持仓。', 'Paper positions unavailable.')}</div>`;
  } else if (posKeys.length === 0) {
    const rej = s.last_risk_reject && s.last_risk_reject.reason ? s.last_risk_reject : null;
    if (rej) {
      const rejSym = rej.symbol ? `[${escapeHtml(rej.symbol)}] ` : '';
      posHtml += `<div class="empty" style="color:var(--warn,#f59e0b);border:1px solid rgba(245,158,11,0.28);background:rgba(245,158,11,0.08);border-radius:12px;padding:12px 14px;">`
        + `${loc('当前空仓 · 风控已拦截新开仓：', 'Flat · Risk gate blocked new entry: ')}`
        + `<b>${rejSym}${escapeHtml(localizeBackendText(rej.reason))}</b>`
        + (ordMax > 0 ? ` <span style="opacity:.82;">(${loc(`今日开仓配额 ${ordToday}/${ordMax}`, `Daily entry quota ${ordToday}/${ordMax}`)})</span>` : '')
        + `</div>`;
    } else {
      posHtml += `<div class="empty">${loc('当前空仓', 'No open positions')}</div>`;
    }
  } else {
    posHtml += `<div class="table-box"><table>
      <colgroup><col style="width:20%"><col style="width:9%"><col style="width:18%"><col style="width:14%"><col style="width:21%"><col style="width:18%"></colgroup>
      <thead><tr><th>${loc('标的', 'Symbol')}</th><th class="num">${loc('股数', 'Qty')}</th><th class="num">${loc('现价 / 均价', 'Last / Avg')}</th><th class="num">${loc('市值', 'Mkt Value')}</th><th class="num">${loc('浮动盈亏', 'Open PnL')}</th><th class="num">${loc('止损 / 移动止盈', 'Risk Stop')}</th></tr></thead><tbody>`;
    for (const sym of posKeys) {
      const p = posMap[sym];
      const sg = signals[sym] || {};
      const qtyNum = Number(p.quantity || 0);
      const avgNum = Number(p.avg_price || 0);
      const cost = qtyNum * avgNum;
      const mv = Number(p.market_value || 0);
      const lastPx = Number(p.last_price || (qtyNum > 0 && mv > 0 ? (mv / qtyNum) : 0));
      const diff = cost > 0 && mv > 0 ? (mv - cost) : null;
      const pct = cost > 0 && mv > 0 ? (mv / cost - 1) * 100 : null;
      let stopHtml = avgNum > 0 ? '$' + (avgNum * 0.92).toFixed(2) : '-';
      if (typeof sg.trailing_stop === 'number') {
        stopHtml = `<span class="pill pill-gain">${loc('移动止盈', 'Trail')} $${sg.trailing_stop.toFixed(2)}</span>`;
      } else if (typeof sg.stop_price === 'number') {
        stopHtml = `<span class="pill pill-warn">${loc('止损', 'Stop')} $${sg.stop_price.toFixed(2)}</span>`;
      }
      const symEsc = escapeHtml(String(sym).toUpperCase());
      posHtml += `<tr>
        <td>${symHtml(sym)}</td>
        <td class="num">${escapeHtml(p.quantity)}</td>
        <td class="num" data-rt-tpos-px="${symEsc}"><b>${lastPx > 0 ? '$' + lastPx.toFixed(2) : '-'}</b> <span class="muted">/ $${avgNum > 0 ? avgNum.toFixed(2) : escapeHtml(p.avg_price)}</span></td>
        <td class="num" data-rt-tpos-mv="${symEsc}" style="font-weight:600">${mv > 0 ? '$' + mv.toFixed(2) : '-'}</td>
        <td class="num ${pnlClass(diff)}" data-rt-tpos-pnl="${symEsc}" style="font-weight:600">${diff === null ? '-' : fmtSignedUsd(diff) + ' (' + (pct >= 0 ? '+' : '') + pct.toFixed(2) + '%)'}</td>
        <td class="num">${stopHtml}</td>
      </tr>`;
    }
    posHtml += '</tbody></table></div>';
  }
  if (orders.length > 0) {
    posHtml += `<div class="held-strip">${loc('未成交限价挂单', 'Open Limit Orders')}</div><div class="table-box"><table>
      <colgroup><col style="width:35%"><col style="width:18%"><col style="width:22%"><col style="width:25%"></colgroup>
      <thead><tr><th>${loc('标的', 'Symbol')}</th><th>${loc('方向', 'Side')}</th><th class="num">${loc('数量', 'Qty')}</th><th class="num">${loc('限价', 'Limit Px')}</th></tr></thead><tbody>`;
    for (const o of orders) {
      const sPill = o.side === 'BUY' ? `<span class="pill pill-gain">${loc('BUY 买入', 'BUY')}</span>` : `<span class="pill pill-loss">${loc('SELL 卖出', 'SELL')}</span>`;
      posHtml += `<tr><td>${symHtml(o.symbol)}</td><td>${sPill}</td><td class="num">${escapeHtml(o.quantity)}</td><td class="num">$${escapeHtml(o.limit_price)}</td></tr>`;
    }
    posHtml += '</tbody></table></div>';
  }
  pqSetHtml($('positionsBox'), posHtml);

  const syms = Array.from(new Set([...Object.keys(signals), ...Object.keys(lights)])).filter(k => !k.startsWith('_'));
  const reason = signals._swing?.reason;
  const rejected = s.last_risk_reject;
  const target = rejected?.time === s.updated_at && rejected?.reason === reason && rejected?.symbol;
  const pauseText = reason && `${target ? target + ' · ' : ''}${localizeBackendText(reason)}`;
  const paused = pauseText ? `<div class="muted">${escapeHtml(pauseText)}</div>` : '';
  const hasScores = syms.some(sym => typeof (signals[sym] || {}).score === 'number');
  syms.sort((a, b) => {
    if (hasScores) {
      const sa = Number((signals[a] || {}).score ?? -1);
      const sb = Number((signals[b] || {}).score ?? -1);
      if (sb !== sa) return sb - sa;
    }
    return a.localeCompare(b);
  });
  const modeLabels = {
    ORB_BREAKOUT: loc('突破狙击', 'ORB Breakout'),
    ALPHA_SURGE: loc('异动抢筹', 'Alpha Surge'),
    VWAP_PULLBACK: loc('回踩起涨', 'VWAP Pullback'),
    MICRO_REVERSAL: loc('超跌脉冲', 'Micro Reversal'),
    DIP_REVERSAL: loc('抄底反转', 'Dip Reversal'),
    TREND_LEADER: loc('强势龙头', 'Trend Leader'),
    HOLDING: loc('持仓追踪', 'Holding'),
    WATCH: loc('盯盘', 'Watch'),
  };
  $('sigCountMeta').textContent = syms.length ? loc(`共 ${syms.length} 只标的`, `${syms.length} symbols`) : t('pill_eval');
  if (syms.length === 0) {
    pqSetHtml($('signalsBox'), paused || `<div class="empty">${loc('暂无 LLM大模型风险灯与策略信号', 'No LLM lights or strategy signals yet')}</div>`);
  } else {
    const cnts = { all: syms.length, green: 0, yellow: 0, red: 0, held: 0 };
    syms.forEach((sym) => {
      const lt = String((lights[sym] || {}).light || '').toLowerCase();
      if (lt === 'green' || lt === 'yellow' || lt === 'red') cnts[lt] += 1;
      const sg = signals[sym] || {};
      if (Object.hasOwn(posMap, sym) || sg.entry_mode === 'HOLDING' || sg.entry_mode === 'TREND_LEADER' || sg.action === 'BUY') cnts.held += 1;
    });
    const fltChip = (k, lbl, c) =>
      `<button type="button" class="m3-sig-chip${_sigLightFilter === k ? ' active' : ''}" onclick="setSignalLightFilter('${k}')">${escapeHtml(lbl)} <span>${c}</span></button>`;

    const filteredSyms = syms.filter((sym) => {
      const lt = String((lights[sym] || {}).light || '').toLowerCase();
      const sg = signals[sym] || {};
      if (_sigLightFilter === 'green' || _sigLightFilter === 'yellow' || _sigLightFilter === 'red') return lt === _sigLightFilter;
      if (_sigLightFilter === 'held') return Object.hasOwn(posMap, sym) || sg.entry_mode === 'HOLDING' || sg.entry_mode === 'TREND_LEADER' || sg.action === 'BUY';
      return true;
    });

    let sigHtml = paused + `<div class="m3-signal-filter-bar">
      ${fltChip('all', loc('全部标的', 'All'), cnts.all)}
      ${fltChip('held', loc('持仓与精选', 'Held & Leaders'), cnts.held)}
      ${fltChip('green', loc('绿灯放行', 'Green'), cnts.green)}
      ${fltChip('yellow', loc('黄灯减半', 'Yellow'), cnts.yellow)}
      ${fltChip('red', loc('红灯禁买', 'Red'), cnts.red)}
    </div>`;

    if (filteredSyms.length === 0) {
      sigHtml += `<div class="empty">${loc('当前筛选条件下暂无匹配标的。', 'No tickers match the active filter.')}</div>`;
    } else {
      sigHtml += '<div class="m3-signal-list table-vscroll signals-scroll" data-scroll-id="signals-scroll">';
      filteredSyms.forEach((sym) => {
        const rankIdx = syms.indexOf(sym) + 1;
        const l = lights[sym] || {};
        const sg = signals[sym] || {};
        const act = sg.action || loc('无信号', 'No signal');
        const actCls = act === 'BUY' ? 'pill-gain' : (act === 'SELL' ? 'pill-loss' : 'pill-mute');
        const mTag = modeLabels[sg.entry_mode] || '';
        const mCls = (sg.entry_mode === 'ORB_BREAKOUT' || sg.entry_mode === 'TREND_LEADER')
          ? 'pill-gain'
          : (sg.entry_mode === 'ALPHA_SURGE'
            ? 'pill-turbo'
            : ((sg.entry_mode === 'VWAP_PULLBACK' || sg.entry_mode === 'MICRO_REVERSAL' || sg.entry_mode === 'DIP_REVERSAL')
              ? 'pill-info'
              : (sg.entry_mode === 'HOLDING' ? 'pill-warn' : 'pill-mute')));
        const mlShadow = typeof sg.ml_shadow_bonus === 'number' ? sg.ml_shadow_bonus : sg.ml_bonus;
        const mlPill = (typeof mlShadow === 'number' && Math.abs(mlShadow) >= 0.05)
          ? `<span class="pill ${mlShadow >= 0 ? 'pill-gain' : 'pill-loss'}" title="${escapeHtml(loc('影子观察值，不改写实盘排序总分', 'Shadow diagnostic value; does not override live ranking'))}">ML ${mlShadow >= 0 ? '+' : ''}${mlShadow.toFixed(1)}</span>`
          : '';
        const scVal = typeof sg.score === 'number' ? sg.score : null;
        const scFill = scVal !== null ? Math.max(0, Math.min(100, scVal)) : 0;
        const scTone = scVal !== null && scVal >= 65 ? 'tone-gain' : (scVal !== null && scVal >= 40 ? 'tone-info' : 'tone-warn');
        const reasonTxt = localizeBackendText(String(sg.reason || l.reason || '').replace(/\s+/g, ' ').trim());
        sigHtml += `<article class="m3-signal-card">
          <div class="m3-sig-left">
            <span class="m3-sig-rank">#${rankIdx}</span>
            <div class="m3-sig-sym">${symHtml(sym)}</div>
            ${mTag ? `<span class="pill ${mCls}">${escapeHtml(mTag)}</span>` : ''}
          </div>
          <div class="m3-sig-mid">
            ${scVal !== null ? `
              <div class="m3-sig-score-box">
                <span class="m3-sig-score-num ${scVal >= 65 ? 'gain' : ''}">${scVal.toFixed(1)}</span>
                <span class="m3-sig-score-track"><i class="${scTone}" style="width:${scFill.toFixed(1)}%"></i></span>
              </div>` : ''}
            ${mlPill}
            ${lightBadge(l.light)}
            <span class="pill ${actCls}">${escapeHtml(act)}</span>
          </div>
          <div class="m3-sig-reason" title="${escapeHtml(reasonTxt)}">${escapeHtml(reasonTxt || '-')}</div>
        </article>`;
      });
      sigHtml += '</div>';
    }
    pqSetHtml($('signalsBox'), sigHtml);
  }

  renderUsIndicesStrip(d);
  renderGlobalFooter(d);
  renderCurves(d.curves || null);
  renderRiskRadar(d.risk_radar, d.system);
  renderH19Watchlist(d.h19_watchlist, d.risk_radar);
  renderOptionsSnapshots(d.options_snapshots);
  renderEvolutionReport(d.evolution_report, d.curves && d.curves.live_risk_metrics);
  renderEvents(d.events || []);
  ingestDashboardEventsForNotif(d);
  if (typeof window.refreshRiskCenter === 'function') {
    window.refreshRiskCenter(false);
  }
}

let _sigLightFilter = 'all';
function setSignalLightFilter(flt) {
  _sigLightFilter = ['all', 'green', 'yellow', 'red', 'held'].includes(flt) ? flt : 'all';
  if (_lastData) renderDashboard(_lastData);
}

let _usSectorsSortMode = 'change';
let _usSectorsCollapsed = false;
let _lastUsSectorsMtm = null;
let _lastUsTickAt = 0;
let _lastUsSectorsFeed = null;
try {
  const savedSecSort = localStorage.getItem('pq-sec-sort');
  if (savedSecSort === 'sector' || savedSecSort === 'change') _usSectorsSortMode = savedSecSort;
  _usSectorsCollapsed = localStorage.getItem('pq-sec-collapsed') === '1';
} catch (_) {}

const _DEFAULT_US_SECTORS = [
  { symbol: 'XLK', name_cn: '科技', name_en: 'Technology', i18n_key: 'sec_xlk' },
  { symbol: 'SMH', name_cn: '半导体', name_en: 'Semiconductors', i18n_key: 'sec_smh' },
  { symbol: 'XLF', name_cn: '金融', name_en: 'Financials', i18n_key: 'sec_xlf' },
  { symbol: 'XLV', name_cn: '医疗保健', name_en: 'Health Care', i18n_key: 'sec_xlv' },
  { symbol: 'XLY', name_cn: '可选消费', name_en: 'Cons. Discret.', i18n_key: 'sec_xly' },
  { symbol: 'XLC', name_cn: '通信服务', name_en: 'Comm. Services', i18n_key: 'sec_xlc' },
  { symbol: 'XLI', name_cn: '工业', name_en: 'Industrials', i18n_key: 'sec_xli' },
  { symbol: 'XLE', name_cn: '能源', name_en: 'Energy', i18n_key: 'sec_xle' },
  { symbol: 'XLP', name_cn: '必选消费', name_en: 'Cons. Staples', i18n_key: 'sec_xlp' },
  { symbol: 'XLU', name_cn: '公用事业', name_en: 'Utilities', i18n_key: 'sec_xlu' },
  { symbol: 'XLB', name_cn: '原材料', name_en: 'Materials', i18n_key: 'sec_xlb' },
  { symbol: 'XLRE', name_cn: '房地产', name_en: 'Real Estate', i18n_key: 'sec_xlre' },
];

function _syncUsSectorsControlLabels() {
  const sortBtn = $('btnUsSectorsSort');
  const colBtn = $('btnUsSectorsToggle');
  const gridEl = $('usSectorsGrid');
  if (sortBtn) {
    sortBtn.textContent = _usSectorsSortMode === 'change' ? t('us_sectors_sort_grp') : t('us_sectors_sort_chg');
    sortBtn.setAttribute('aria-pressed', _usSectorsSortMode === 'change' ? 'true' : 'false');
  }
  if (colBtn) {
    colBtn.textContent = _usSectorsCollapsed ? t('us_sectors_expand') : t('us_sectors_collapse');
    colBtn.setAttribute('aria-expanded', _usSectorsCollapsed ? 'false' : 'true');
  }
  if (gridEl) {
    gridEl.style.display = _usSectorsCollapsed ? 'none' : '';
  }
}

function renderUsSectorsFromMtm(mtm, feedStatus) {
  _lastUsSectorsMtm = mtm;
  _lastUsSectorsFeed = feedStatus;
  _syncUsSectorsControlLabels();

  const gridEl = $('usSectorsGrid');
  const sumEl = $('usSectorsSummary');
  if (!gridEl) return;

  const rawSectors = (mtm && Array.isArray(mtm.sectors) && mtm.sectors.length) ? mtm.sectors : null;
  const quotes = (mtm && mtm.quotes && typeof mtm.quotes === 'object') ? mtm.quotes : {};

  const rows = _DEFAULT_US_SECTORS.map((def, idx) => {
    const match = rawSectors ? rawSectors.find((s) => s && s.symbol === def.symbol) : null;
    const q = quotes[def.symbol] || null;
    const px = match && match.price > 0 ? Number(match.price) : (q && q.price > 0 ? Number(q.price) : 0);
    const chgPct = match && match.price > 0 ? Number(match.change_pct || 0) : (q ? Number(q.change_pct || 0) : 0);
    const netChg = match && match.price > 0 ? Number(match.net_change || 0) : 0;
    const nameTxt = t(def.i18n_key) !== def.i18n_key ? t(def.i18n_key) : loc(def.name_cn, def.name_en);
    return {
      idx,
      symbol: def.symbol,
      reference: !currentUsQuote(match, feedStatus),
      name: nameTxt,
      price: px,
      change_pct: chgPct,
      net_change: netChg,
    };
  });

  const liveRows = rows.filter((r) => r.price > 0);
  if (sumEl) {
    if (!liveRows.length) {
      sumEl.textContent = loc('正在同步 12 大板块实时行情…', 'Syncing 12 live sector quotes…');
    } else {
      const upCnt = liveRows.filter((r) => r.change_pct > 0.005).length;
      const dnCnt = liveRows.filter((r) => r.change_pct < -0.005).length;
      const sorted = liveRows.toSorted((a, b) => b.change_pct - a.change_pct);
      const leadUp = upCnt ? sorted[0] : null;
      const leadDn = dnCnt ? sorted[sorted.length - 1] : null;
      const upStr = leadUp ? `${leadUp.symbol} ${leadUp.change_pct >= 0 ? '+' : ''}${leadUp.change_pct.toFixed(2)}%` : '--';
      const dnStr = leadDn ? `${leadDn.symbol} ${leadDn.change_pct >= 0 ? '+' : ''}${leadDn.change_pct.toFixed(2)}%` : '--';
      sumEl.textContent = `${upCnt} ${loc('涨', 'Up')} / ${dnCnt} ${loc('跌', 'Down')} · ${loc('领涨', 'Lead')}: ${upStr} · ${loc('领跌', 'Lag')}: ${dnStr}`;
    }
  }

  if (_usSectorsCollapsed) return;

  const displayRows = (_usSectorsSortMode === 'change' && liveRows.length)
    ? rows.toSorted((a, b) => (b.price > 0 ? b.change_pct : -999) - (a.price > 0 ? a.change_pct : -999))
    : rows;

  const focused = gridEl.contains(document.activeElement) ? document.activeElement.dataset.symbol : '';
  const html = displayRows.map((r) => {
    let tone = 'tone-flat';
    if (r.price > 0) {
      if (r.change_pct >= 1.0) tone = 'tone-gain-hi';
      else if (r.change_pct > 0.02) tone = 'tone-gain';
      else if (r.change_pct <= -1.0) tone = 'tone-loss-hi';
      else if (r.change_pct < -0.02) tone = 'tone-loss';
    }
    const pctStr = r.price > 0 ? `${r.change_pct >= 0 ? '+' : ''}${r.change_pct.toFixed(2)}%` : '--';
    const pxStr = r.price > 0 ? `$${r.price.toFixed(2)}` : '--';
    const pctCls = r.price <= 0 ? 'muted' : (r.change_pct > 0.02 ? 'gain' : (r.change_pct < -0.02 ? 'loss' : 'muted'));
    return `
      <div class="m3-sector-tile ${tone}" data-symbol="${escapeHtml(r.symbol)}" role="button" tabindex="0" onclick="openTradfiKline('${escapeHtml(r.symbol)}', true)" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();this.click();}" title="${escapeHtml(r.name)} (${escapeHtml(r.symbol)})">
        <div class="m3-sec-row-top">
          <span class="m3-sec-sym">${escapeHtml(r.symbol)}</span>
          <span class="m3-sec-pct ${pctCls}">${escapeHtml(pctStr)}</span>
        </div>
        <div class="m3-sec-row-bot">
          <span class="m3-sec-name">${escapeHtml(r.name)}</span>
          <span class="m3-sec-px">${r.reference && r.price > 0 ? loc('参考 ', 'Ref ') : ''}${escapeHtml(pxStr)}</span>
        </div>
      </div>`;
  }).join('');
  if (pqSetHtml(gridEl, html) && focused) {
    Array.from(gridEl.children).find(el => el.dataset.symbol === focused)?.focus({preventScroll: true});
  }
}

window.toggleUsSectorsSort = function toggleUsSectorsSort() {
  _usSectorsSortMode = _usSectorsSortMode === 'change' ? 'sector' : 'change';
  try { localStorage.setItem('pq-sec-sort', _usSectorsSortMode); } catch (_) {}
  renderUsSectorsFromMtm(_lastUsSectorsMtm, _lastUsSectorsFeed);
};

window.toggleUsSectorsCollapse = function toggleUsSectorsCollapse() {
  _usSectorsCollapsed = !_usSectorsCollapsed;
  try { localStorage.setItem('pq-sec-collapsed', _usSectorsCollapsed ? '1' : '0'); } catch (_) {}
  renderUsSectorsFromMtm(_lastUsSectorsMtm, _lastUsSectorsFeed);
};

function currentUsQuote(row, feed) {
  const age = Date.now() - Number(row?.quote_time_ms);
  if (!(row?.quote_time_ms <= row?.updated_ms && row.updated_ms <= Date.now())) return false;
  return Boolean(feed?.connected && row?.source && row.source === feed.source
    && row.source !== 'public_us_live' && age >= 0 && age <= 30000);
}

function renderUsIndicesFromMtm(mtm, feedStatus) {
  const indices = (mtm && Array.isArray(mtm.indices)) ? mtm.indices : [];
  const quotes = (mtm && mtm.quotes && typeof mtm.quotes === 'object') ? mtm.quotes : {};
  const fallbackSpecs = [
    { id: 'nasdaq', etf_symbol: 'QQQ', pxDom: 'usIdxNasdaqPx', pctDom: 'usIdxNasdaqPct', chgDom: 'usIdxNasdaqChg', etfDom: 'usIdxNasdaqEtf' },
    { id: 'sp500', etf_symbol: 'SPY', pxDom: 'usIdxSp500Px', pctDom: 'usIdxSp500Pct', chgDom: 'usIdxSp500Chg', etfDom: 'usIdxSp500Etf' },
    { id: 'dow', etf_symbol: 'DIA', pxDom: 'usIdxDowPx', pctDom: 'usIdxDowPct', chgDom: 'usIdxDowChg', etfDom: 'usIdxDowEtf' },
  ];
  for (const sp of fallbackSpecs) {
    const item = indices.find(x => x && x.id === sp.id) || null;
    const qEtf = quotes[sp.etf_symbol] || null;
    const px = item && item.price > 0 ? Number(item.price) : (qEtf && qEtf.price > 0 ? Number(qEtf.price) : 0);
    const chgPct = item && item.price > 0 ? Number(item.change_pct || 0) : (qEtf ? Number(qEtf.change_pct || 0) : 0);
    const netChg = item && item.price > 0 ? Number(item.net_change || 0) : 0;
    const etfPx = item && item.etf_price > 0 ? Number(item.etf_price) : (qEtf && qEtf.price > 0 ? Number(qEtf.price) : 0);
    const etfPct = item && item.etf_price > 0 ? Number(item.etf_change_pct || 0) : (qEtf ? Number(qEtf.change_pct || 0) : 0);

    const cashFlatWithLiveEtf = Boolean(item && item.is_etf_proxy_change)
      || (px > 0 && Math.abs(chgPct) <= 0.005 && Math.abs(netChg) <= 1e-6 && etfPx > 0 && Math.abs(etfPct) > 0.005);
    const impliedNet = (item && typeof item.implied_net_change === 'number' && Math.abs(item.implied_net_change) > 1e-4)
      ? Number(item.implied_net_change)
      : (cashFlatWithLiveEtf ? (px * etfPct / 100.0) : netChg);

    const pxEl = $(sp.pxDom);
    const pctEl = $(sp.pctDom);
    const chgEl = $(sp.chgDom);
    const etfEl = $(sp.etfDom);
    if (pxEl) {
      pxEl.textContent = px > 0 ? px.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '--';
    }
    if (pctEl) {
      if (cashFlatWithLiveEtf) {
        pctEl.className = 'pill ' + (etfPct > 0.005 ? 'pill-gain' : 'pill-loss');
        pctEl.textContent = `${sp.etf_symbol} ${etfPct >= 0 ? '+' : ''}${etfPct.toFixed(2)}%`;
      } else if (px > 0) {
        pctEl.className = 'pill ' + (chgPct > 0.005 ? 'pill-gain' : (chgPct < -0.005 ? 'pill-loss' : 'pill-mute'));
        pctEl.textContent = `${chgPct >= 0 ? '+' : ''}${chgPct.toFixed(2)}%`;
      } else {
        pctEl.className = 'pill pill-mute';
        pctEl.textContent = '--';
      }
    }
    if (chgEl) {
      if (px > 0 && (item?.is_etf_fallback || !item?.price)) {
        chgEl.className = 'm3-idx-chg muted';
        chgEl.textContent = sp.etf_symbol + loc(' 参考价', ' proxy');
      } else if (px > 0 && !currentUsQuote(item, feedStatus)) {
        chgEl.className = 'm3-idx-chg muted';
        chgEl.textContent = loc('最近报价 · 仅供参考', 'Last quote · Reference');
      } else if (px > 0 && Math.abs(netChg) > 1e-6 && !cashFlatWithLiveEtf) {
        chgEl.className = 'm3-idx-chg ' + (netChg >= 0 ? 'gain' : 'loss');
        chgEl.textContent = `${netChg >= 0 ? '+' : ''}${netChg.toFixed(2)} pt`;
      } else if (cashFlatWithLiveEtf) {
        chgEl.className = 'm3-idx-chg ' + (etfPct >= 0 ? 'gain' : 'loss');
        const impStr = Math.abs(impliedNet) >= 0.1 ? `${impliedNet >= 0 ? '+' : ''}${impliedNet.toFixed(1)} pt · ` : '';
        chgEl.textContent = `${impStr}${loc('盘前/夜盘 ETF 代理', 'Extended ETF Proxy')}`;
      } else {
        chgEl.className = 'm3-idx-chg muted';
        chgEl.textContent = px > 0 ? loc('实时报价已就绪', 'Live Quote') : loc('同步中…', 'Syncing…');
      }
    }
    if (etfEl) {
      const srcTag = feedStatus?.source === 'public_us_live' ? loc('公开参考', 'Public')
        : feedStatus?.source === 'schwab_live' ? 'Schwab' : '';
      etfEl.textContent = etfPx > 0
        ? `${sp.etf_symbol} $${etfPx.toFixed(2)} (${etfPct >= 0 ? '+' : ''}${etfPct.toFixed(2)}%)${srcTag ? ' · ' + srcTag : ''}`
        : `ETF ${sp.etf_symbol} · --`;
    }
  }
  renderUsSectorsFromMtm(mtm, feedStatus);
}

function renderUsIndicesStrip(d) {
  const tr = d?.tradfi_realtime || {};
  if (_activeDomain !== 'tradfi') return;
  if (tr.status?.venue && tr.status.venue !== _activeVenueId) return;
  if (_lastUsSectorsMtm && Date.now() - _lastUsTickAt < 3000) return;
  renderUsIndicesFromMtm(tr.mtm || null, tr.status || null);
}

function renderGlobalFooter(d) {
  const sys = (d && d.system) || {};
  const tr = (d && d.tradfi_realtime && d.tradfi_realtime.status) || {};
  const venueEl = $('ftVenueName');
  const dotEl = $('ftVenueDot');
  const srcEl = $('ftDataSourceName');
  const aiEl = $('ftAiGatewayName');
  const copyEl = $('ftBrandCopy');

  const isCrypto = _activeDomain === 'crypto' || sys.market_track === 'crypto_spot';
  const venueId = String(sys.venue || (isCrypto ? 'binance' : 'schwab')).toLowerCase();
  const vLabelMap = {
    schwab: 'Charles Schwab (嘉信理财)',
    ibkr: 'Interactive Brokers (盈透 IBKR)',
    alpaca: 'Alpaca Securities',
    tradier: 'Tradier Brokerage',
    binance: 'Binance Omni (USDT-M & Spot)',
    bybit: 'Bybit Unified (UTA)',
    okx: 'OKX Omni (V5 Perps & Spot)',
    bitget: 'Bitget Omni',
    gateio: 'Gate.io Omni',
    kucoin: 'KuCoin Futures',
    hyperliquid: 'Hyperliquid L1 DEX',
  };
  const vOk = venueId === 'schwab' ? Boolean(sys.schwab_ready) : Boolean(sys.venue_ready ?? true);
  if (venueEl) {
    const rawV = vLabelMap[venueId] || sys.venue_label || venueId.toUpperCase();
    venueEl.textContent = `${rawV} · ${vOk ? loc('已接入', 'Connected') : loc('待授权', 'Auth Req')}`;
  }
  if (dotEl) {
    dotEl.className = 'm3-ft-dot ' + (vOk ? 'ok' : 'warn');
  }
  if (srcEl) {
    if (isCrypto) {
      const ws = (_cryptoOmniCache && _cryptoOmniCache.ws_realtime && _cryptoOmniCache.ws_realtime.status) || {};
      const lat = typeof ws.avg_latency_ms === 'number' ? ` · ${Math.round(ws.avg_latency_ms)}ms` : '';
      const kSrc = String(sys.crypto_kline_source || 'auto');
      srcEl.textContent = ws.connected
        ? loc(`${venueId.toUpperCase()} 1s WebSocket 实时流${lat} (K线: ${kSrc})`, `${venueId.toUpperCase()} 1s WebSocket Live${lat} (Bars: ${kSrc})`)
        : loc(`${venueId.toUpperCase()} REST + Deribit 期权曲面 (K线: ${kSrc})`, `${venueId.toUpperCase()} REST + Deribit Surface (Bars: ${kSrc})`);
    } else {
      const lat = typeof tr.avg_latency_ms === 'number' ? ` · ${Math.round(tr.avg_latency_ms)}ms` : '';
      const kSrc = String(sys.tradfi_kline_source || 'auto');
      const feedDesc = tr.source === 'schwab_live'
        ? loc('Schwab L1 NBBO + 5×23 扩展时段', 'Schwab L1 NBBO + 5x23 Extended')
        : (tr.source === 'public_us_live'
          ? loc('美股公开参考报价', 'Public US reference quotes')
          : loc('本地行情同步待命', 'Local Feed Standby'));
      srcEl.textContent = `${feedDesc}${lat} (${loc('K线', 'Bars')}: ${kSrc})`;
    }
  }
  if (aiEl) {
    const prov = sys.llm_provider || 'deepseek';
    const model = sys.llm_model || '';
    if (sys.llm_enabled === false) {
      aiEl.textContent = loc('已关闭 · 纯量化数学规则 ($0)', 'Disabled · Pure Math Rules ($0)');
    } else if (prov === 'ollama') {
      const online = sys.llm_reachable !== false;
      aiEl.textContent = `Ollama (${model}) · ${online ? loc('本机在线', 'Local Ready') : loc('本地未启动', 'Offline')}`;
    } else {
      aiEl.textContent = `${prov} (${model}) · ${sys.llm_configured ? loc('已配置', 'Ready') : loc('待配密钥', 'Missing Key')}`;
    }
  }
  if (copyEl) {
    copyEl.textContent = `© 2026 PrismQuant (Lumen OS ${sys.version_display || 'v0.13.0'})`;
  }
}

function pqDismissBootLoader() {
  const el = $('pqBootLoader');
  if (el && !el.classList.contains('is-done')) {
    el.classList.add('is-done');
  }
}
window.pqDismissBootLoader = pqDismissBootLoader;

function pqTriggerViewEnter(el) {
  if (!el || el.style.display === 'none') return;
  el.classList.remove('pq-view-enter');
  void el.offsetWidth;
  el.classList.add('pq-view-enter');
  clearTimeout(el._pqViewEnterTimer);
  el._pqViewEnterTimer = setTimeout(() => {
    el.classList.remove('pq-view-enter');
  }, 340);
}
window.pqTriggerViewEnter = pqTriggerViewEnter;

function pqSetLoading(target, on, label) {
  const host = typeof target === 'string' ? $(target) : target;
  if (!host) return;
  let ov = host.querySelector(':scope > .pq-loading-overlay');
  if (!on) {
    if (ov) {
      ov.classList.add('is-leaving');
      clearTimeout(ov._pqRmTimer);
      ov._pqRmTimer = setTimeout(() => {
        if (ov && ov.classList.contains('is-leaving')) ov.remove();
      }, 190);
    }
    return;
  }
  host.classList.add('pq-load-host');
  const txt = String(label || (typeof loc === 'function' ? loc('正在加载数据…', 'Loading…') : 'Loading…'));
  if (!ov) {
    ov = document.createElement('div');
    ov.className = 'pq-loading-overlay' + (host.offsetHeight > 680 ? ' is-tall' : '');
    ov.innerHTML = '<div class="pq-loading-box">'
      + '<div class="pq-prism-spinner" aria-hidden="true"><span class="pq-ps-outer"></span><span class="pq-ps-inner"></span><span class="pq-ps-core"></span></div>'
      + '<div class="pq-loading-text"></div>'
      + '</div>';
    host.appendChild(ov);
  } else {
    clearTimeout(ov._pqRmTimer);
    ov.classList.remove('is-leaving');
    ov.classList.toggle('is-tall', host.offsetHeight > 680);
  }
  const tEl = ov.querySelector('.pq-loading-text');
  if (tEl) tEl.textContent = txt;
}
window.pqSetLoading = pqSetLoading;
setTimeout(pqDismissBootLoader, 1200);

async function refresh(force = false, target = null) {
  if (!force && typeof document !== 'undefined' && document.hidden) return;
  // 新渠道的状态通过核对后再同时切换标题、地址和账户。
  const venue = target || _tabPinnedVenue;
  const version = target ? ++_venueVersion : _venueVersion;
  if (_refreshInFlight === version) return;
  _refreshInFlight = version;
  try {
    const statusUrl = venue
      ? `/api/status?venue=${encodeURIComponent(venue)}`
      : '/api/status';
    const reqHeaders = (!force && _lastStatusEtag && _lastStatusUrl === statusUrl)
      ? { 'If-None-Match': _lastStatusEtag }
      : {};
    const res = await fetch(statusUrl, { cache: 'no-store', headers: reqHeaders });
    if (version !== _venueVersion) return;
    if (res.status === 304) {
      if (target || !_lastData) return false;
      const label = document.querySelector('#modeBadge .pill');
      if (label) label.textContent = engineModeText(_lastData.status || {}, _lastData.kill_switch);
      const dtHdr = res.headers.get('Date');
      if (dtHdr && typeof updateTopbarSyncTime === 'function') {
        const dt = new Date(dtHdr);
        if (!Number.isNaN(dt.getTime())) {
          updateTopbarSyncTime(dt.toISOString(), Boolean(_lastData && _lastData.status && _lastData.status.safe_paused));
        }
      }
      pqDismissBootLoader();
      return;
    }
    const d = await readJsonSafe(res);
    if (!res.ok) throw new Error(d.error || ('HTTP ' + res.status));
    if (version !== _venueVersion) return;
    if (venue && d.system?.venue !== venue) return false;
    if (target) setTabPinnedVenue(target, true);
    _lastStatusEtag = res.headers.get('ETag') || '';
    _lastStatusUrl = statusUrl;
    _lastData = d;
    renderDashboard(d);
    pqDismissBootLoader();
    return true;
  } catch (err) {
    if (version !== _venueVersion) return;
    $('updatedAt').textContent = loc('连接失败：', 'Connection failed: ') + err;
    pqDismissBootLoader();
    return false;
  } finally {
    if (_refreshInFlight === version) _refreshInFlight = null;
  }
}
if (typeof document !== 'undefined' && document.addEventListener) {
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      const nowMs = Date.now();
      if (nowMs - _lastVisibleRefreshAt >= 800) {
        _lastVisibleRefreshAt = nowMs;
        refresh(true);
      }
    }
  });
}

async function refreshCsrfToken() {
  try {
    const r = await fetch('/', { cache: 'no-store' });
    if (!r.ok) return false;
    const html = await r.text();
    const m = html.match(/__PQ_BOOTSTRAP_CSRF__\s*=\s*"([^"]+)"/) || html.match(/<meta\s+name="aiq-csrf"\s+content="([^"]+)"/i);
    if (m && m[1] && m[1] !== '__CSRF_TOKEN__' && m[1] !== '__AIQ_CSRF_TOKEN__') {
      CSRF = m[1];
      if (typeof window !== 'undefined') window.__PQ_BOOTSTRAP_CSRF__ = CSRF;
      const meta = document.querySelector('meta[name="aiq-csrf"]');
      if (meta) meta.setAttribute('content', CSRF);
      return true;
    }
  } catch (_) {}
  return false;
}

async function postJsonApi(url, bodyObj, timeoutMs) {
  const path = url.split(/[?#]/, 1)[0];
  const preference = path === '/api/settings' && Object.keys(bodyObj || {}).length === 1
    && Object.keys(bodyObj?.config || {}).length === 1
    && ['theme_pref', 'language', 'ui_mode'].includes(Object.keys(bodyObj.config)[0]);
  const sys = typeof _lastData !== 'undefined' && _lastData?.system;
  const pinned = typeof _tabPinnedVenue !== 'undefined' && _tabPinnedVenue;
  const downgrade = path === '/api/execution-mode' && bodyObj?.mode === 'paper' && sys?.execution_mode === 'live';
  if (!preference && ['/api/settings', '/api/resume', '/api/execution-mode'].includes(path)
      && ((sys?.view_only && !downgrade) || (pinned && sys?.venue !== pinned))) {
    throw new Error(loc('此标签只读，请回到主渠道操作。', 'Read-only tab. Use the configured venue.'));
  }
  const bodyStr = JSON.stringify(bodyObj || {});
  const effTimeout = Number.isFinite(timeoutMs) && timeoutMs > 0 ? timeoutMs : 45000;
  const _fetchWithTimeout = async (headersObj) => {
    const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    const timer = ctrl ? setTimeout(() => ctrl.abort(), effTimeout) : null;
    try {
      return await fetch(url, {
        method: 'POST',
        headers: headersObj,
        body: bodyStr,
        signal: ctrl ? ctrl.signal : undefined,
      });
    } catch (err) {
      if (err && err.name === 'AbortError') {
        throw new Error(loc(`请求超时（>${Math.round(effTimeout / 1000)}s），请检查网络连接或稍后重试`, `Request timed out (>${Math.round(effTimeout / 1000)}s)`));
      }
      throw err;
    } finally {
      if (timer) clearTimeout(timer);
    }
  };
  let res = await _fetchWithTimeout({ 'Content-Type': 'application/json', 'X-AIQ-Token': CSRF });
  let data = await readJsonSafe(res);
  if (
    res.status === 403 &&
    data &&
    (data.code === 'CSRF_INVALID' || String(data.error || '').includes('安全令牌'))
  ) {
    const refreshed = await refreshCsrfToken();
    // 过期后保留急停和预览，其他动作须重新确认。
    if (refreshed && data.code === 'CSRF_INVALID' && ['/api/kill', '/api/terminal/order-preview'].includes(url)) {
      res = await _fetchWithTimeout({ 'Content-Type': 'application/json', 'X-AIQ-Token': CSRF });
      data = await readJsonSafe(res);
    }
  }
  return { res, data };
}

/* ==================== 自研 PQSelect 自定义下拉组件（零原生 <select>） ==================== */
function pqSelectInit(id, options, initialVal, onChange) {
  const el = $(id);
  if (!el) return;
  _pqSelectState[id] = { options: options || [], value: initialVal, onChange: onChange || null };
  pqSelectRender(id);
}

function pqSelectRender(id) {
  const el = $(id);
  const st = _pqSelectState[id];
  if (!el || !st) return;
  pqSelectRestorePortal(id);
  const opts = st.options || [];
  let cur = opts.find(o => String(o.value) === String(st.value));
  if (!cur && opts.length) { cur = opts[0]; st.value = cur.value; }
  const curLabel = cur ? cur.label : '-';
  const curBadge = cur && cur.badge ? `<span class="pill ${escapeHtml(cur.badgeClass || 'pill-mute')}" style="font-size:10.5px;padding:1px 5px">${escapeHtml(cur.badge)}</span>` : '';
  const menuHtml = opts.map(o => {
    const isSel = String(o.value) === String(st.value);
    const badge = o.badge ? `<span class="pill ${escapeHtml(o.badgeClass || 'pill-mute')}" style="font-size:10.5px;padding:1px 5px">${escapeHtml(o.badge)}</span>` : '';
    const sub = o.sub ? `<span class="pq-sel-opt-sub">${escapeHtml(o.sub)}</span>` : '';
    const chk = isSel ? `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="20 6 9 17 4 12"/></svg>` : '';
    return `<div class="pq-sel-opt ${isSel ? 'selected' : ''}" data-val="${escapeHtml(o.value)}" onclick="pqSelectPick('${escapeHtml(id)}','${escapeHtml(o.value)}')">
      <div class="pq-sel-opt-main"><span>${escapeHtml(o.label)}</span>${sub}</div>
      <span class="pq-sel-opt-right">${badge}${chk}</span>
    </div>`;
  }).join('');
  el.innerHTML = `<button type="button" class="pq-sel-trigger" onclick="pqSelectToggle('${escapeHtml(id)}', event)">
      <span class="pq-sel-text"><span>${escapeHtml(curLabel)}</span>${curBadge}</span>
      <svg class="pq-sel-chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="6 9 12 15 18 9"/></svg>
    </button>
    <div class="pq-sel-menu" data-pq-owner="${escapeHtml(id)}">${menuHtml}</div>`;
}

function pqSelectRestorePortal(ownerId = '') {
  document.querySelectorAll('body > .pq-sel-menu.pq-sel-portal').forEach(menu => {
    const id = menu.getAttribute('data-pq-owner') || '';
    if (ownerId && id !== ownerId) return;
    menu.classList.remove('pq-sel-portal');
    menu.style.top = '';
    menu.style.left = '';
    menu.style.minWidth = '';
    menu.style.maxHeight = '';
    const host = id ? $(id) : null;
    if (host) {
      host.appendChild(menu);
    } else {
      menu.remove();
    }
  });
}

function pqSelectPositionPortal(el, menu) {
  const trigger = el.querySelector('.pq-sel-trigger') || el;
  const rect = trigger.getBoundingClientRect();
  if (!rect.width && !rect.height) return;
  const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
  const vh = window.innerHeight || document.documentElement.clientHeight || 800;
  const pad = 10;
  const gap = 5;
  const maxMenuCap = 276;

  const trigW = Math.round(rect.width);
  const maxMenuW = Math.max(trigW, Math.min(560, vw - pad * 2));
  menu.style.minWidth = `${trigW}px`;
  menu.style.maxWidth = `${maxMenuW}px`;
  menu.style.maxHeight = `${maxMenuCap}px`;
  menu.style.visibility = 'hidden';
  if (menu.parentElement !== document.body) {
    menu.classList.add('pq-sel-portal');
    document.body.appendChild(menu);
  }
  const natH = Math.min(maxMenuCap, Math.max(44, menu.scrollHeight + 2));
  const natW = Math.min(maxMenuW, Math.max(rect.width, menu.offsetWidth || rect.width));

  const spaceBelow = vh - rect.bottom - pad - gap;
  const spaceAbove = rect.top - pad - gap;
  let top;
  let availH;
  if (spaceBelow >= natH || spaceBelow >= spaceAbove) {
    availH = Math.min(maxMenuCap, Math.max(100, spaceBelow));
    top = rect.bottom + gap;
  } else {
    availH = Math.min(maxMenuCap, Math.max(100, spaceAbove));
    const renderH = Math.min(natH, availH);
    top = Math.max(pad, rect.top - gap - renderH);
  }

  let left = (el.classList.contains('menu-left') || natW <= rect.width + 1) ? rect.left : (rect.right - natW);
  if (left + natW > vw - pad) left = vw - pad - natW;
  if (left < pad) left = pad;

  menu.style.maxHeight = `${Math.floor(availH)}px`;
  menu.style.top = `${Math.round(top)}px`;
  menu.style.left = `${Math.round(left)}px`;
  menu.style.visibility = '';
}

function pqSelectCloseAll(exceptId = '') {
  document.querySelectorAll('.pq-select.open').forEach(el => {
    if (el.id !== exceptId) {
      el.classList.remove('open');
      pqSelectRestorePortal(el.id);
    }
  });
  if (!exceptId) pqSelectRestorePortal();
}

function pqSelectToggle(id, ev) {
  if (ev) ev.stopPropagation();
  const el = $(id);
  if (!el) return;
  const willOpen = !el.classList.contains('open');
  pqSelectCloseAll(willOpen ? id : '');
  el.classList.toggle('open', willOpen);
  if (willOpen) {
    const menu = el.querySelector('.pq-sel-menu') || document.querySelector(`body > .pq-sel-menu[data-pq-owner="${id}"]`);
    if (menu) pqSelectPositionPortal(el, menu);
  } else {
    pqSelectRestorePortal(id);
  }
}

function pqSelectPick(id, val) {
  pqSelectSetValue(id, val, true);
  pqSelectCloseAll();
}

function pqSelectSetValue(id, val, fireChange = false) {
  const st = _pqSelectState[id];
  if (!st) return;
  const changed = String(st.value) !== String(val);
  const el = $(id);
  if (!changed && el && el.querySelector('.pq-sel-trigger')) {
    return;
  }
  st.value = val;
  if (el) el.classList.remove('open');
  pqSelectRender(id);
  if (fireChange && changed && typeof st.onChange === 'function') {
    st.onChange(val);
  }
}

function pqSelectGetValue(id, fallback = '') {
  const st = _pqSelectState[id];
  return (st && st.value !== undefined && st.value !== null) ? String(st.value) : fallback;
}

document.addEventListener('click', (ev) => {
  if (ev && ev.target && ev.target.closest && ev.target.closest('.pq-sel-menu')) return;
  pqSelectCloseAll();
});
window.addEventListener('scroll', (ev) => {
  if (ev && ev.target && ev.target.classList && ev.target.classList.contains('pq-sel-menu')) return;
  const openEl = document.querySelector('.pq-select.open');
  if (!openEl) return;
  const menu = document.querySelector(`body > .pq-sel-menu[data-pq-owner="${openEl.id}"]`);
  if (menu) pqSelectPositionPortal(openEl, menu);
}, true);
window.addEventListener('resize', () => {
  const openEl = document.querySelector('.pq-select.open');
  if (!openEl) return;
  const menu = document.querySelector(`body > .pq-sel-menu[data-pq-owner="${openEl.id}"]`);
  if (menu) pqSelectPositionPortal(openEl, menu);
});

function resetPollTimer(seconds) {
  const sec = Math.max(2, Math.min(60, Number(seconds) || 5));
  _pollSec = sec;
  if (_pollTimer) clearInterval(_pollTimer);
  _pollTimer = setInterval(refresh, sec * 1000);
}

function applyThemePref(pref, persist = false) {
  const p = (pref === 'dark' || pref === 'system') ? pref : 'light';
  const resolved = p === 'system'
    ? ((window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light')
    : p;
  applyTheme(resolved);
  if (_pqSelectState['pqTheme']) pqSelectSetValue('pqTheme', p, false);
  if (persist) {
    postJsonApi('/api/settings', { config: { theme_pref: p } }).catch(() => {});
  }
}

function setUiMode(mode, persist = false) {
  const m = mode === 'beginner' ? 'beginner' : 'dev';
  document.documentElement.setAttribute('data-ui-mode', m);
  $('btnModeBeginner')?.classList.toggle('active', m === 'beginner');
  $('btnModeDev')?.classList.toggle('active', m === 'dev');
  try { localStorage.setItem('pq-ui-mode', m); } catch (_) {}
  if (m === 'beginner') {
    const activeTab = document.querySelector('#drawerTabs button.active');
    if (activeTab && ['strategy', 'risk', 'alerts'].includes(activeTab.dataset.tab)) {
      switchSettingsTab('general');
    }
  }
  _lastEqSig = '';
  if (_lastData && _lastData.curves) {
    requestAnimationFrame(() => renderCurves(_lastData.curves));
  }
  if (persist) {
    postJsonApi('/api/settings', { config: { ui_mode: m } }).catch(() => {});
  }
}

function initUiMode() {
  let saved = null;
  try { saved = localStorage.getItem('pq-ui-mode'); } catch (_) {}
  setUiMode(saved === 'beginner' ? 'beginner' : 'dev', false);
}

function setFeedback(elId, ok, msg) {
  const el = $(elId);
  if (!el) return;
  if (!msg) {
    el.className = 'cfg-feedback';
    el.textContent = '';
    return;
  }
  el.className = 'cfg-feedback ' + (ok ? 'ok' : 'err');
  el.textContent = msg;
}

/* ==================== 全站极简通知中心 + macOS 弹出通知栈 ==================== */
const _NOTIF_STORAGE_KEY = 'pq-notif-history-v1';
const _NOTIF_DND_KEY = 'pq-notif-dnd-v1';
const _NOTIF_CLEARED_KEY = 'pq-notif-cleared-at-v1';
const _NOTIF_MAX_ITEMS = 80;
const _NOTIF_DEDUP_WINDOW_MS = 60_000;
const _NOTIF_ERR_DEDUP_WINDOW_MS = 10 * 60_000;
const _NOTIF_STALE_BOOTSTRAP_MS = 15 * 60 * 1000;
const _NOTIF_LIVE_MAX_AGE_MS = 15 * 60 * 1000;
const _notifState = {
  items: [],
  seenIds: new Set(),
  recentFingerprints: new Map(),
  clearedAtMs: 0,
  lastVenue: '',
  filter: 'all',
  dnd: false,
  open: false,
  dashBootstrapped: false,
  lastKillState: null,
  predBootstrapped: false,
  predSeenPos: new Set(),
  predSeenSettled: new Set(),
};

function _isLegacy80CapAlert(bodyText) {
  const s = String(bodyText || '');
  return /每日最大下单次数上限\s*\(80\)|Daily max orders limit\s*\(80\)/i.test(s);
}

function _parseEventEpochMs(tsRaw) {
  if (!tsRaw) return NaN;
  const ms = Date.parse(String(tsRaw));
  return Number.isFinite(ms) ? ms : NaN;
}

function _initNotifCenterState() {
  try {
    _notifState.dnd = localStorage.getItem(_NOTIF_DND_KEY) === '1';
    const rawCleared = Number(localStorage.getItem(_NOTIF_CLEARED_KEY) || 0);
    _notifState.clearedAtMs = Number.isFinite(rawCleared) && rawCleared > 0 ? rawCleared : 0;
    const raw = localStorage.getItem(_NOTIF_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        const seenErrFp = new Set();
        const cleaned = [];
        for (const it of parsed) {
          if (!it || _isLegacy80CapAlert(it.body)) continue;
          // 清洗历史上已堆积的重复报错刷屏（如 80 条相同 timed out），仅保留最新 1 条
          if (it.level === 'err' || it.level === 'warn') {
            const fp = `${it.source || ''}|${it.title || ''}|${it.body || ''}`;
            if (seenErrFp.has(fp)) continue;
            seenErrFp.add(fp);
          }
          cleaned.push(it);
          if (cleaned.length >= _NOTIF_MAX_ITEMS) break;
        }
        _notifState.items = cleaned;
        for (const it of _notifState.items) {
          if (it && it.id) _notifState.seenIds.add(String(it.id));
        }
        if (cleaned.length !== parsed.length) {
          localStorage.setItem(_NOTIF_STORAGE_KEY, JSON.stringify(cleaned));
        }
      }
    }
  } catch (_) {}
  renderNotifCenter();
}

function _saveNotifState() {
  try {
    localStorage.setItem(_NOTIF_STORAGE_KEY, JSON.stringify(_notifState.items.slice(0, _NOTIF_MAX_ITEMS)));
    localStorage.setItem(_NOTIF_DND_KEY, _notifState.dnd ? '1' : '0');
    if (_notifState.clearedAtMs > 0) {
      localStorage.setItem(_NOTIF_CLEARED_KEY, String(_notifState.clearedAtMs));
    }
  } catch (_) {}
}

function _formatNotifTime(tsRaw) {
  if (tsRaw && typeof fmtBjTime === 'function') {
    const full = String(fmtBjTime(tsRaw) || '');
    const m = full.match(/(\d{2}:\d{2}:\d{2})/);
    if (m) return m[1];
  }
  const now = new Date();
  const hh = String(now.getHours()).padStart(2, '0');
  const mm = String(now.getMinutes()).padStart(2, '0');
  const ss = String(now.getSeconds()).padStart(2, '0');
  return `${hh}:${mm}:${ss}`;
}

function _notifCatLabel(cat) {
  if (cat === 'trade') return loc('交易', 'Trade');
  if (cat === 'risk') return loc('风控', 'Risk');
  return loc('系统', 'System');
}

function _syncToastStackPosition() {
  const stack = $('pqToastStack');
  const bar = document.querySelector('.topbar');
  if (!stack || !bar) return;
  const r = bar.getBoundingClientRect();
  const cw = document.documentElement.clientWidth || window.innerWidth;
  stack.style.top = `${Math.max(76, Math.round(r.bottom + 14))}px`;
  stack.style.right = `${Math.max(12, Math.round(cw - r.right))}px`;
}

window.addEventListener('resize', _syncToastStackPosition);

function _showFloatingToast(item) {
  const stack = $('pqToastStack');
  if (!stack || !item) return;
  _syncToastStackPosition();
  while (stack.children.length >= 3) {
    stack.removeChild(stack.firstChild);
  }
  const lvl = ['ok', 'warn', 'err', 'info'].includes(item.level) ? item.level : 'info';
  const durationMs = lvl === 'err' ? 7500 : 5200;
  const card = document.createElement('div');
  card.className = `pq-toast-card lvl-${lvl}`;
  card.style.setProperty('--toast-ms', `${durationMs}ms`);
  const dotCls = lvl === 'ok' ? 'ok' : (lvl === 'err' ? 'err' : (lvl === 'warn' ? 'warn' : 'info'));
  const titleTxt = typeof localizeBackendText === 'function' ? localizeBackendText(item.title || '') : (item.title || '');
  const bodyTxt = typeof localizeBackendText === 'function' ? localizeBackendText(item.body || '') : (item.body || '');
  card.innerHTML = `<span class="apple-dot ${dotCls} notif-item-dot" style="${lvl === 'info' ? 'background:var(--brand);' : ''}"></span>
    <div class="pq-toast-content">
      <div class="pq-toast-head">
        <span class="pq-toast-title">${escapeHtml(titleTxt)}</span>
        <span class="notif-item-time">${escapeHtml(item.time || '')}</span>
      </div>
      <div class="pq-toast-msg">${escapeHtml(bodyTxt)}</div>
    </div>
    <button type="button" class="pq-toast-close" aria-label="Close">
      <svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M3.5 3.5l9 9M12.5 3.5l-9 9"/></svg>
    </button>
    <div class="pq-toast-progress" aria-hidden="true"><span class="pq-toast-progress-bar"></span></div>`;
  let timer = null;
  let remainingMs = durationMs;
  let startedAt = Date.now();
  const dismiss = () => {
    clearTimeout(timer);
    if (!card.parentNode) return;
    card.classList.add('leaving');
    setTimeout(() => { if (card.parentNode) card.parentNode.removeChild(card); }, 200);
  };
  const startTimer = () => {
    startedAt = Date.now();
    clearTimeout(timer);
    timer = setTimeout(dismiss, Math.max(120, remainingMs));
  };
  card.querySelector('.pq-toast-close')?.addEventListener('click', dismiss);
  card.addEventListener('mouseenter', () => {
    clearTimeout(timer);
    remainingMs = Math.max(250, remainingMs - (Date.now() - startedAt));
  });
  card.addEventListener('mouseleave', startTimer);
  stack.appendChild(card);
  startTimer();
}

function pushNotification(opts) {
  if (!opts) return;
  const id = String(opts.id || `n-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`);
  if (opts.id && _notifState.seenIds.has(id)) return;
  _notifState.seenIds.add(id);

  const cat = ['trade', 'risk', 'system'].includes(opts.category) ? opts.category : 'system';
  const lvl = ['ok', 'warn', 'err', 'info'].includes(opts.level) ? opts.level : 'info';
  const silent = Boolean(opts.silent);
  const titleStr = String(opts.title || loc('系统通知', 'System Alert'));
  const bodyStr = String(opts.body || '');
  const srcStr = String(opts.source || '');
  const rawTs = opts.ts || opts.time || '';
  const evMs = _parseEventEpochMs(rawTs);
  const nowMs = Number.isFinite(evMs) ? evMs : Date.now();
  const fp = `${cat}|${srcStr}|${titleStr}|${bodyStr}`;
  const dedupWin = (lvl === 'err' || lvl === 'warn') ? _NOTIF_ERR_DEDUP_WINDOW_MS : _NOTIF_DEDUP_WINDOW_MS;
  const prevMs = _notifState.recentFingerprints.get(fp);
  if (prevMs !== undefined && Math.abs(nowMs - prevMs) <= dedupWin) {
    return;
  }
  _notifState.recentFingerprints.set(fp, nowMs);
  if (_notifState.recentFingerprints.size > 240) {
    const firstKey = _notifState.recentFingerprints.keys().next().value;
    if (firstKey !== undefined) _notifState.recentFingerprints.delete(firstKey);
  }
  const item = {
    id,
    category: cat,
    level: lvl,
    title: titleStr,
    body: bodyStr,
    source: srcStr,
    time: _formatNotifTime(rawTs),
    unread: !_notifState.open && !silent,
  };
  _notifState.items.unshift(item);
  if (_notifState.items.length > _NOTIF_MAX_ITEMS) {
    _notifState.items.length = _NOTIF_MAX_ITEMS;
  }
  _saveNotifState();
  renderNotifCenter();
  if (!silent && !_notifState.dnd) {
    _showFloatingToast(item);
  }
}

function renderNotifCenter() {
  const badge = $('notifUnreadBadge');
  const bellBtn = $('btnNotifBell');
  const countPill = $('notifCountPill');
  const dndBtn = $('btnNotifDnd');
  const listEl = $('notifList');

  const unreadCount = _notifState.items.filter(it => it && it.unread).length;
  if (badge) {
    badge.style.display = unreadCount > 0 ? 'inline-block' : 'none';
    badge.textContent = unreadCount > 99 ? '99+' : String(unreadCount);
  }
  if (bellBtn) {
    bellBtn.classList.toggle('has-unread', unreadCount > 0);
    bellBtn.classList.toggle('dnd-on', _notifState.dnd);
    bellBtn.classList.toggle('open', _notifState.open);
    bellBtn.setAttribute('aria-expanded', _notifState.open ? 'true' : 'false');
  }
  if (countPill) countPill.textContent = String(_notifState.items.length);
  if (dndBtn) {
    dndBtn.classList.toggle('dnd-active', _notifState.dnd);
    dndBtn.textContent = _notifState.dnd ? t('notif_dnd_on') : t('notif_dnd_off');
  }
  document.querySelectorAll('#notifFilterBar button[data-nfilt]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.nfilt === _notifState.filter);
  });
  if (!listEl) return;
  const rows = _notifState.filter === 'all'
    ? _notifState.items
    : _notifState.items.filter(it => it.category === _notifState.filter);
  if (!rows.length) {
    pqSetHtml(listEl, `<div class="notif-empty">${escapeHtml(t('notif_empty'))}</div>`);
    return;
  }
  pqSetHtml(listEl, rows.map(it => {
    const dotStyle = it.level === 'info' ? 'background:var(--brand);' : '';
    const dotCls = it.level === 'ok' ? 'ok' : (it.level === 'err' ? 'err' : (it.level === 'warn' ? 'warn' : ''));
    const tagTxt = it.source ? `${_notifCatLabel(it.category)} · ${it.source}` : _notifCatLabel(it.category);
    const titleLoc = typeof localizeBackendText === 'function' ? localizeBackendText(it.title || '') : (it.title || '');
    const bodyLoc = typeof localizeBackendText === 'function' ? localizeBackendText(it.body || '') : (it.body || '');
    return `<div class="notif-item ${it.unread ? 'unread' : ''}">
      <span class="apple-dot ${dotCls} notif-item-dot" style="${dotStyle}"></span>
      <div class="notif-item-body">
        <div class="notif-item-head">
          <span class="notif-item-title">${escapeHtml(titleLoc)}</span>
          <span class="notif-item-time">${escapeHtml(it.time || '')}</span>
        </div>
        <div class="notif-item-msg">${escapeHtml(bodyLoc)}</div>
        <span class="notif-item-tag">${escapeHtml(tagTxt)}</span>
      </div>
    </div>`;
  }).join(''));
}

function closeNotifPopover() {
  if (!_notifState.open) return;
  _notifState.open = false;
  $('notifPopover')?.classList.remove('open');
  renderNotifCenter();
}

function _positionNotifPopover() {
  const pop = $('notifPopover');
  const bar = document.querySelector('.topbar-inner') || document.querySelector('header.topbar');
  const btn = $('btnNotifBell');
  if (!pop || (!bar && !btn)) return;
  const barRect = bar ? bar.getBoundingClientRect() : btn.getBoundingClientRect();
  const anchorRight = bar ? barRect.right : btn.getBoundingClientRect().right;
  pop.style.top = Math.round(barRect.bottom + 14) + 'px';
  pop.style.right = Math.max(12, Math.round(window.innerWidth - anchorRight)) + 'px';
}

function toggleNotifPopover(ev) {
  if (ev) ev.stopPropagation();
  _notifState.open = !_notifState.open;
  const pop = $('notifPopover');
  if (pop) {
    if (_notifState.open) _positionNotifPopover();
    pop.classList.toggle('open', _notifState.open);
  }
  if (_notifState.open) {
    let changed = false;
    for (const it of _notifState.items) {
      if (it.unread) { it.unread = false; changed = true; }
    }
    if (changed) _saveNotifState();
  }
  renderNotifCenter();
}

function setNotifFilter(f) {
  _notifState.filter = ['all', 'trade', 'risk', 'system'].includes(f) ? f : 'all';
  renderNotifCenter();
}

function toggleNotifDnd() {
  _notifState.dnd = !_notifState.dnd;
  _saveNotifState();
  renderNotifCenter();
}

function clearAllNotifications() {
  _notifState.items = [];
  _notifState.clearedAtMs = Date.now();
  _notifState.recentFingerprints.clear();
  _saveNotifState();
  renderNotifCenter();
}

document.addEventListener('click', (ev) => {
  if (!_notifState.open) return;
  const wrap = $('notifBellWrap');
  const pop = $('notifPopover');
  if (wrap && wrap.contains(ev.target)) return;
  if (pop && pop.contains(ev.target)) return;
  closeNotifPopover();
});
window.addEventListener('resize', () => {
  if (_notifState.open) _positionNotifPopover();
});

function _formatDashEventNotif(e) {
  const evType = String((e && e.event) || '');
  const d = (e && e.data && typeof e.data === 'object') ? e.data : {};
  const titleMap = (isNonZhLang() ? EVENT_NAMES_EN : EVENT_NAMES) || {};
  const title = titleMap[evType] || evType || loc('系统事件', 'System Event');
  let body = '';
  if (evType === 'fill' || evType === 'order') {
    const sym = String(d.symbol || d.ticker || '').trim();
    const side = String(d.side || d.action || '').toUpperCase();
    const rawQty = d.quantity ?? d.qty;
    const rawPx = d.price ?? d.limit_price;
    const rawNotional = d.notional ?? d.notional_usd;
    const qty = rawQty != null && Number.isFinite(Number(rawQty)) ? ` ${Number(rawQty).toFixed(4).replace(/\.?0+$/, '')}` : '';
    const px = rawPx != null && Number.isFinite(Number(rawPx)) ? ` @ $${Number(rawPx).toFixed(2)}` : '';
    const notional = rawNotional != null && Number.isFinite(Number(rawNotional)) ? ` · $${Number(rawNotional).toFixed(2)}` : '';
    const phaseMap = {
      pre_market: loc('盘前', 'Pre-Market'),
      after_hours: loc('盘后', 'After-Hours'),
      overnight: loc('夜盘', 'Overnight'),
      regular: loc('常规盘', 'RTH'),
    };
    const phaseTag = d.session_phase && phaseMap[String(d.session_phase)] ? ` (${phaseMap[String(d.session_phase)]})` : '';
    const extraReason = evType === 'order' && d.reason ? ` · ${String(d.reason).slice(0, 48)}` : '';
    body = `${sym} ${side}${qty}${px}${notional}${phaseTag}${extraReason}`.trim() || String(d.message || d.reason || '');
  } else if (evType === 'risk_reject') {
    body = String(d.reason || d.message || d.symbol || loc('触发风控保护拦截', 'Blocked by risk guard'));
  } else {
    body = String(d.message || d.error || d.reason || '');
  }
  if (!body) {
    body = Object.entries(d).filter(([, v]) => v !== null && v !== undefined && v !== '').slice(0, 3).map(([k, v]) => `${k}: ${v}`).join(' · ');
  }
  if (typeof localizeBackendText === 'function') body = localizeBackendText(body);
  return { title, body };
}

function ingestDashboardEventsForNotif(d) {
  if (!d) return;
  const killNow = Boolean(d.kill_switch);
  if (_notifState.lastKillState !== null && _notifState.lastKillState !== killNow) {
    pushNotification({
      id: `kill-${killNow ? 'on' : 'off'}-${Date.now()}`,
      category: 'risk',
      level: killNow ? 'err' : 'ok',
      title: killNow ? loc('紧急停止 (KILL) 已激活', 'KILL Switch Activated') : loc('紧急停止已解除', 'KILL Switch Cleared'),
      body: killNow
        ? loc('所有自动开仓已冻结并切回安全模拟盘。', 'All automated entries halted and reverted to Paper mode.')
        : loc('系统已恢复正常行情与策略巡检。', 'Engine resumed normal market scanning.'),
      source: 'KILL',
    });
  }
  _notifState.lastKillState = killNow;

  const evs = Array.isArray(d.events) ? d.events : [];
  const curVenue = String((d.system && d.system.venue) || 'engine').toUpperCase();
  const venueSwitched = Boolean(_notifState.lastVenue && _notifState.lastVenue !== curVenue);
  _notifState.lastVenue = curVenue;

  const interesting = evs.filter(e => ['fill', 'order', 'risk_reject', 'error', 'crash'].includes(String(e && e.event || '')));
  const _evKey = (e) => {
    const tRaw = String((e && (e.time || e.ts)) || '');
    return `dash-${curVenue}-${tRaw}-${(e && e.event) || ''}-${JSON.stringify((e && e.data) || {}).slice(0, 48)}`;
  };
  const nowEpoch = Date.now();
  const _isStaleOrCleared = (evType, evTime) => {
    const evEpoch = _parseEventEpochMs(evTime);
    if (!Number.isFinite(evEpoch)) return false;
    if (_notifState.clearedAtMs > 0 && evEpoch <= _notifState.clearedAtMs) return true;
    if (['risk_reject', 'error', 'crash'].includes(evType) && (nowEpoch - evEpoch) > _NOTIF_LIVE_MAX_AGE_MS) {
      return true;
    }
    return false;
  };
  if (!_notifState.dashBootstrapped || venueSwitched) {
    _notifState.dashBootstrapped = true;
    const recentTradeThresholdMs = 30 * 60 * 1000;
    for (const e of interesting.slice(-8)) {
      const evTime = String((e && (e.time || e.ts)) || '');
      const evType = String(e.event || '');
      const fmt = _formatDashEventNotif(e);
      if (_isLegacy80CapAlert(fmt.body) || _isStaleOrCleared(evType, evTime)) continue;
      const evEpoch = _parseEventEpochMs(evTime);
      const isFreshTrade = (evType === 'fill' || evType === 'order') && Number.isFinite(evEpoch) && (nowEpoch - evEpoch) <= recentTradeThresholdMs;
      const lvl = evType === 'fill' ? 'ok' : (evType === 'risk_reject' ? 'warn' : (evType === 'order' ? 'info' : 'err'));
      const cat = (evType === 'fill' || evType === 'order') ? 'trade' : (evType === 'risk_reject' ? 'risk' : 'system');
      pushNotification({
        id: _evKey(e),
        category: cat,
        level: lvl,
        title: fmt.title,
        body: fmt.body,
        source: curVenue,
        ts: evTime,
        silent: !isFreshTrade,
      });
    }
    for (const e of interesting) {
      _notifState.seenIds.add(_evKey(e));
    }
    return;
  }

  for (const e of interesting.slice(-8)) {
    const k = _evKey(e);
    if (_notifState.seenIds.has(k)) continue;
    const evTime = String((e && (e.time || e.ts)) || '');
    const evType = String(e.event || '');
    const fmt = _formatDashEventNotif(e);
    if (_isLegacy80CapAlert(fmt.body) || _isStaleOrCleared(evType, evTime)) {
      _notifState.seenIds.add(k);
      continue;
    }
    const lvl = evType === 'fill' ? 'ok' : (evType === 'risk_reject' ? 'warn' : (evType === 'order' ? 'info' : 'err'));
    const cat = (evType === 'fill' || evType === 'order') ? 'trade' : (evType === 'risk_reject' ? 'risk' : 'system');
    pushNotification({
      id: k,
      category: cat,
      level: lvl,
      title: fmt.title,
      body: fmt.body,
      source: curVenue,
      ts: evTime,
      silent: false,
    });
  }
}

_initNotifCenterState();

/* 后台只读监听本机 GitHub 更新快照（仅在用户开启检测且开启通知提醒时推送一次，不重复打扰） */
const _GH_NOTIFIED_KEY = 'pq-gh-notified-id-v1';
async function pollGithubUpdateNotification() {
  try {
    const res = await fetch('/api/system/update-status', { cache: 'no-store' });
    if (!res.ok) return;
    const st = await res.json();
    if (!st || !st.ok || !st.enabled || !st.notify_enabled || !st.update_available || !st.latest_id) return;
    const key = `${st.repo || ''}:${st.latest_id}`;
    let prev = '';
    try { prev = localStorage.getItem(_GH_NOTIFIED_KEY) || ''; } catch (_) {}
    if (prev === key) return;
    try { localStorage.setItem(_GH_NOTIFIED_KEY, key); } catch (_) {}
    pushNotification({
      id: `gh-upd-${key}`,
      category: 'system',
      level: 'info',
      title: loc(`发现 PrismQuant 新更新 · ${st.latest_label || st.latest_id}`, `PrismQuant Update Available · ${st.latest_label || st.latest_id}`),
      body: (st.latest_title || loc('点击右上角设置 → 软件更新 (GitHub) 查看详情或一键安全拉取。', 'Open Settings -> Software Updates (GitHub) to review or apply.')),
      source: 'GITHUB',
      ts: st.latest_published_utc || st.last_checked_utc || new Date().toISOString(),
      silent: false,
    });
  } catch (_) {}
}
setTimeout(pollGithubUpdateNotification, 6000);
setInterval(pollGithubUpdateNotification, 60000);

/* 统一 SSE 增量事件流（优先低开销长连接监听引擎状态变化，断线自动退避重连，保留既有轮询兜底） */
(function _initDashboardEventStream() {
  if (typeof EventSource !== 'function') return;
  let es = null;
  let lastMtime = 0;
  let lastKill = null;
  let backoffMs = 2500;
  let reconnectTimer = null;

  function _connect() {
    if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
    if (typeof document !== 'undefined' && document.hidden) {
      reconnectTimer = setTimeout(_connect, 5000);
      return;
    }
    try {
      es = new EventSource('/api/stream/events?interval_ms=2500&max_events=22');
      es.addEventListener('tick', (ev) => {
        backoffMs = 2500;
        try {
          const msg = JSON.parse(ev.data || '{}');
          const mt = Number(msg.status_mtime_ms || 0);
          const killChanged = (lastKill !== null && Boolean(msg.kill_switch) !== lastKill);
          lastKill = Boolean(msg.kill_switch);
          if ((mt > 0 && lastMtime > 0 && mt !== lastMtime) || killChanged) {
            if (typeof refresh === 'function') refresh();
          }
          if (mt > 0) lastMtime = mt;
        } catch (_) {}
      });
      es.onerror = () => {
        try { if (es) es.close(); } catch (_) {}
        es = null;
        backoffMs = Math.min(20000, Math.round(backoffMs * 1.5));
        reconnectTimer = setTimeout(_connect, backoffMs);
      };
    } catch (_) {}
  }

  setTimeout(_connect, 1800);
})();

/* 全站自动显隐滚动条：默认隐藏，仅在滚动 / 滚轮滑动时短暂显现，停滑 850ms 后自动消失 */
(function _initAutoHideScrollbars() {
  const timers = new WeakMap();
  const HIDE_DELAY_MS = 850;
  function _mark(el) {
    if (!el || el.nodeType !== 1) return;
    el.classList.add('pq-scrolling');
    const prev = timers.get(el);
    if (prev) clearTimeout(prev);
    const tid = setTimeout(() => {
      el.classList.remove('pq-scrolling');
      timers.delete(el);
    }, HIDE_DELAY_MS);
    timers.set(el, tid);
  }
  function _findScrollable(node) {
    let cur = node && node.nodeType === 1 ? node : (node && node.parentElement);
    while (cur && cur !== document.body && cur !== document.documentElement) {
      const canY = cur.scrollHeight > cur.clientHeight + 1;
      const canX = cur.scrollWidth > cur.clientWidth + 1;
      if (canY || canX) {
        const cs = getComputedStyle(cur);
        const oy = cs.overflowY;
        const ox = cs.overflowX;
        if ((canY && (oy === 'auto' || oy === 'scroll' || oy === 'overlay')) ||
            (canX && (ox === 'auto' || ox === 'scroll' || ox === 'overlay'))) {
          return cur;
        }
      }
      cur = cur.parentElement;
    }
    return document.documentElement;
  }
  window.addEventListener('scroll', (e) => {
    const t = e.target;
    if (t === document || t === document.documentElement || t === document.body) {
      _mark(document.documentElement);
    } else if (t && t.nodeType === 1) {
      _mark(t);
    }
  }, { capture: true, passive: true });
  window.addEventListener('wheel', (e) => {
    const scroller = _findScrollable(e.target);
    _mark(scroller);
  }, { capture: true, passive: true });
})();
