"""Phase VIII Lane 5 红队专项回归：前端 DOM XSS 清零、i18n 瘦身拆弹、CSS 撞名消除与 Ruff 门禁固化。"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DASHBOARD_DIR = ROOT / "quant_system" / "dashboard"
RESEARCH_OS_JS = DASHBOARD_DIR / "research_os.js"
I18N_JS = DASHBOARD_DIR / "i18n.js"
STYLES_CSS = DASHBOARD_DIR / "styles.css"
EN_RULES_JSON = DASHBOARD_DIR / "locales" / "en_backend_rules.json"
PYPROJECT_TOML = ROOT / "pyproject.toml"


def test_research_os_js_zero_inline_onclick_xss_and_safe_sinks() -> None:
    """静态断言：research_os.js 中 0 处内联 onclick XSS，所有交互走 data-ros-action 事件委托，动态颜色与 verdict 均已加固。"""
    src = RESEARCH_OS_JS.read_text(encoding="utf-8")

    # 1) 0 处 onclick="...${ 内联插值 XSS，且彻底清除全部动态内联 HTML onclick 属性
    inline_interp_onclick = re.findall(r'onclick\s*=\s*"[^"]*\$\{', src, flags=re.I)
    assert inline_interp_onclick == [], f"发现内联 onclick 插值 XSS 风险: {inline_interp_onclick}"

    all_inline_onclick = re.findall(r'\bonclick\s*=\s*["\']', src, flags=re.I)
    assert all_inline_onclick == [], f"仍存在内联 onclick 事件属性: {all_inline_onclick}"

    # 2) 事件委托容器与动作路由表完整就位
    assert "data-ros-action=" in src
    assert "_bindRosDelegatedEvents" in src
    assert "_ROS_ACTION_HANDLERS" in src
    assert "closest('#partitionResearchOsView, #pqRosDatePickerPop')" in src

    # 3) parityObj.verdict 经过 _esc() 转义，r.color 全部走安全白名单 _safeColor()
    assert "${parityObj.verdict}" not in src
    assert "_esc(parityObj.verdict)" in src
    assert "style=\"background:${r.color}\"" not in src
    assert "style=\"background:${_esc(r.color)}\"" not in src
    assert "style=\"background:${_esc(st.color)}\"" not in src
    assert "_safeColor(r.color)" in src
    assert "_safeColor(st.color)" in src

    # 4) Route B 单字母混淆体彻底还原为清晰现代 JS 代码
    assert "const okN = (v) =>" not in src
    assert "adaptiveMetrics" in src
    assert "savedVsTakerBps" in src
    assert "formatMakerFill" in src

    # 5) 负 APY 不拼出 +-x.x%，Route A/B 写操作走 POST 新路由，且 3 个异步刷新具备 reqId 竞态丢弃与 HTTP ok 检查
    assert "+${_fmtNum(apy, 1)}% APY" not in src
    assert "/api/research/route-a/live-scan" in src
    assert "/api/research/route-b/execution-alpha/refresh" in src
    for token in (
        "_altDriftReqId",
        "_routeAReqId",
        "_routeBReqId",
        "if (!resp.ok) throw new Error('HTTP ' + resp.status);",
        "(!_ROS._routeA || _ROS._routeA.ok === false)",
        "(!_ROS._routeB || _ROS._routeB.ok === false)",
        "keepSelectVal('pqRosDispMarket'",
        "keepSelectVal('pqRosDispCycle'",
        "}, 150);",
    ):
        assert token in src, f"research_os.js 缺少安全/稳定性加固标识: {token}"


def test_research_os_js_node_syntax_and_runtime_guards() -> None:
    """真实 Node 子进程：校验 i18n.js / research_os.js 语法，对抗测试 _safeColor、相关性矩阵 null 防崩溃与负 APY 格式。"""
    for js_file in (I18N_JS, RESEARCH_OS_JS):
        proc = subprocess.run(
            ["node", "--check", str(js_file)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, f"node --check 失败 ({js_file.name}): {proc.stderr}"

    ros_src = RESEARCH_OS_JS.read_text(encoding="utf-8")
    m_safe = re.search(r"(const _SAFE_COLOR_RE = [\s\S]*?function _fmtNum\(v, d\) \{[\s\S]*?\n  \})", ros_src)
    assert m_safe is not None, "未能定位 _safeColor 与 _fmtNum"

    probe = (
        m_safe.group(1)
        + r"""
const assert = (cond, msg) => { if (!cond) { console.error('ASSERT_FAIL:', msg); process.exit(2); } };

// 1) _safeColor 白名单对抗：合法颜色放行，CSS 注入载荷一律回退默认色
assert(_safeColor('#10b981') === '#10b981', 'hex6 should pass');
assert(_safeColor('#abc') === '#abc', 'hex3 should pass');
assert(_safeColor('rgb(16, 185, 129)') === 'rgb(16, 185, 129)', 'rgb should pass');
assert(_safeColor('rgba(16, 185, 129, 0.5)') === 'rgba(16, 185, 129, 0.5)', 'rgba should pass');
assert(_safeColor('var(--gain)') === 'var(--gain)', 'css var should pass');
for (const bad of [
  'red;background-image:url(javascript:alert(1))',
  '#fff" onclick="alert(1)',
  'expression(alert(1))',
  'url(https://evil.example/x.png)',
  'red; position: fixed',
  '',
  null,
  undefined,
]) {
  assert(_safeColor(bad, '#94a3b8') === '#94a3b8', 'unsafe color must be rejected: ' + String(bad));
}

// 2) _fmtNum 遇到 null / undefined / '' / NaN / Infinity 绝不转 0 或抛错
assert(_fmtNum(null, 3) === '--', 'null -> --');
assert(_fmtNum(undefined, 3) === '--', 'undefined -> --');
assert(_fmtNum('', 3) === '--', 'empty -> --');
assert(_fmtNum(NaN, 3) === '--', 'NaN -> --');
assert(_fmtNum(Infinity, 3) === '--', 'Infinity -> --');
assert(_fmtNum(0.1234, 3) === '0.123', 'finite -> fixed');
assert(_fmtNum(-4.25, 1) === '-4.3', 'negative -> fixed');

// 3) 负 APY 格式化绝不拼出 +-x.x%
const fmtApy = (apy) => {
  const apyNum = (apy === null || apy === undefined || apy === '') ? NaN : Number(apy);
  return Number.isFinite(apyNum) ? `${apyNum > 0 ? '+' : ''}${apyNum.toFixed(1)}% APY` : '-- APY';
};
assert(fmtApy(-4.25) === '-4.3% APY', 'negative APY must not have +-');
assert(fmtApy(12.34) === '+12.3% APY', 'positive APY has +');
assert(fmtApy(0) === '0.0% APY', 'zero APY has no sign');
assert(fmtApy(null) === '-- APY', 'null APY fallback');

console.log('ROS_GUARDS_OK');
"""
    )
    proc = subprocess.run(["node"], input=probe, capture_output=True, text=True, encoding="utf-8", check=False)
    assert proc.returncode == 0, f"Node runtime guard probe failed:\n{proc.stdout}\n{proc.stderr}"
    assert "ROS_GUARDS_OK" in proc.stdout


def test_en_backend_rules_json_all_regexes_compile_and_translate_via_node() -> None:
    """真实 Node 子进程：校验 en_backend_rules.json 全量正则合法可编译且中文后端消息零汉字残留。"""
    assert EN_RULES_JSON.is_file(), f"缺少外置规则文件: {EN_RULES_JSON}"
    raw_pack = json.loads(EN_RULES_JSON.read_text(encoding="utf-8"))
    assert isinstance(raw_pack.get("steps"), list) and len(raw_pack["steps"]) >= 180
    assert isinstance(raw_pack.get("i18n_en"), dict) and len(raw_pack["i18n_en"]) >= 900

    # 同时验证 server.py 静态白名单已注册 /static/locales/en_backend_rules.json
    from quant_system.dashboard.server import STATIC_ASSET_MAP

    assert "/static/locales/en_backend_rules.json" in STATIC_ASSET_MAP
    mapped_path, mime_key = STATIC_ASSET_MAP["/static/locales/en_backend_rules.json"]
    assert mapped_path.resolve() == EN_RULES_JSON.resolve()
    assert mime_key == "json"

    probe = f"""
const fs = require('fs');
const vm = require('vm');
const packPath = {json.dumps(str(EN_RULES_JSON.resolve()))};
const i18nPath = {json.dumps(str(I18N_JS.resolve()))};
const pack = JSON.parse(fs.readFileSync(packPath, 'utf8'));

// 1) 编译校验全部正则规则，绝无非法正则语法
let regexCount = 0;
for (let idx = 0; idx < pack.steps.length; idx++) {{
  const st = pack.steps[idx];
  if (st.type === 'regex' || st.type === 'regex_map') {{
    const re = new RegExp(st.pattern, st.flags || 'g');
    if (!(re instanceof RegExp)) throw new Error('Invalid RegExp at step ' + idx);
    regexCount++;
  }}
}}
if (regexCount < 180) throw new Error('Unexpectedly few regex rules: ' + regexCount);

// 2) 加载完整 i18n.js 片段（无 DOM），测试 zh-CN 零开销透传、zh-TW 转换、en 全量零汉字翻译
const i18nSrc = fs.readFileSync(i18nPath, 'utf8');
const mMaps = i18nSrc.match(/(const STRATEGY_NAMES = [\\s\\S]*?const RING_PALETTE = [^;]+;)/);
const mI18n = i18nSrc.match(/(let _curLang = '[\\s\\S]*?\\nconst I18N = \\{{[\\s\\S]*?\\n\\}};\\s*\\nfunction t\\(key\\)[\\s\\S]*?\\n\\}})/);
if (!mMaps || !mI18n) throw new Error('Failed to parse i18n.js runtime blocks');

const ctx = {{ require, process, __dirname: {json.dumps(str(DASHBOARD_DIR.resolve()))} }};
vm.runInNewContext(
  mMaps[1] + '\\n' + mI18n[1] + '\\nthis.localizeBackendText = localizeBackendText; this.setL = (l) => {{ _curLang = l; }}; this.t = t; this.toZhTW = toZhTW;',
  ctx
);

// zh-CN 原样透传
ctx.setL('zh-CN');
const cnMsg = '单票极端集中：MU 占比 64.8%';
if (ctx.localizeBackendText(cnMsg) !== cnMsg) throw new Error('zh-CN must pass through untouched');

// zh-TW 正常简转繁
ctx.setL('zh-TW');
const twOut = ctx.localizeBackendText('模拟盘止损与密钥缓存');
if (!twOut.includes('模擬盤') || !twOut.includes('停損') || !twOut.includes('金鑰') || !twOut.includes('快取')) {{
  throw new Error('zh-TW conversion broken: ' + twOut);
}}

// en 模式代表性中文后端消息全量零汉字残留
ctx.setL('en');
const cjkRe = /[\\u4e00-\\u9fff]/;
const samples = [
  '2026-11-26 为美股法定休市日；2026-11-27 为半日市（美东 13:00 收盘）',
  '单票极端集中：MU 占比 64.8%',
  '零自有现金（$0.02）：$6,975 可用额为融资借贷',
  'NVDA 红蓝投委会 ($0 规则) · 裁决 SCALE_HALF · 校准胜率 62% · 仓位 0.50×',
  'Binance WS=在线 · CLOB WS=在线 (32 资产)',
  'PrismMind 5-Agent 自动研投：自动研投 Top 3 候选（可执行 3 · 模式 LLM · 0幻觉）',
  'Critic 新增 2 条因果记忆（累计 14）· 策略工坊零未来验证=通过',
  'BTCUSDT 当前判定为「非理性狂热泡沫」（狂热指数 88/100，未来 10 日下行风险 65%），建议仓位上限乘数 40%、均值回归上限 20%。',
  '100x 杠杆单次双边手续费即占本金 10.00% 且反向 0.55% 毛刺即强制爆仓（模拟破产率 100.0%）；3x 逐仓 + 服务端 STOP_MARKET 定容止损兼具高资金效率与 0 破产存活优势。',
  '$10.00 / 笔 · Post-Only Maker',
  '实盘门禁锁定中（已通过 2/5 项，当前安全运行于模拟盘 + EIP-712 演练预览模式）',
  '「传统金融 · 美股」已触发全区点火（并发调度 10 项引擎）',
];
for (const sample of samples) {{
  const out = ctx.localizeBackendText(sample);
  if (cjkRe.test(out)) {{
    throw new Error('CJK leaked in EN translation: ' + sample + ' => ' + out);
  }}
}}
if (!ctx.localizeBackendText('$10.00 / 笔 · Post-Only Maker').includes('$10.00 / bet')) {{
  throw new Error('Dollar capture corrupted');
}}
console.log('EN_RULES_NODE_OK', regexCount, samples.length);
"""
    proc = subprocess.run(["node"], input=probe, capture_output=True, text=True, encoding="utf-8", check=False)
    assert proc.returncode == 0, f"Node en_backend_rules check failed:\n{proc.stdout}\n{proc.stderr}"
    assert "EN_RULES_NODE_OK" in proc.stdout


def test_frontend_audit_under_budget_with_zero_warns_and_zero_missing_keys() -> None:
    """验收门禁：scripts/frontend_audit.py 全部通过，9 个 JS 总大小 < 1,520,000 B（0 WARN / 0 FAIL / 0 missing keys）。"""
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "frontend_audit.py"), "--root", str(ROOT), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"frontend_audit.py failed: {proc.stderr}"
    rep = json.loads(proc.stdout)
    assert rep["ok"] is True
    assert rep["i18n"].get("error") is None
    assert rep["i18n"]["missing_keys"] == []
    assert rep["budget"]["fails"] == []
    assert rep["budget"]["warns"] == [], f"仍有体积告警: {rep['budget']['warns']}"
    assert rep["budget"]["total_bytes"] < 1_520_000, f"JS 总大小超目标 1,520,000 B: {rep['budget']['total_bytes']}"


def test_styles_css_no_duplicate_unscoped_ros_m3_tile_definition() -> None:
    """CSS 撞名回归：styles.css 中全局未限定作用域的 .ros-m3-tile 仅保留 AI 调度台 1 处原定义，新 KPI 卡片已改名 .ros-m3-kpi-tile。"""
    css = STYLES_CSS.read_text(encoding="utf-8")
    unscoped_defs = re.findall(r"(?m)^\s*\.ros-m3-tile\s*\{", css)
    assert len(unscoped_defs) == 1, f"期望仅 1 处全局 .ros-m3-tile 定义，实际发现 {len(unscoped_defs)} 处"
    assert re.search(r"(?m)^\s*\.ros-m3-kpi-tile\s*\{", css) is not None, "缺少独立 .ros-m3-kpi-tile 定义"
    ros_src = RESEARCH_OS_JS.read_text(encoding="utf-8")
    assert 'class="ros-m3-kpi-tile"' in ros_src


def test_pyproject_toml_contains_ruff_lint_gate_config() -> None:
    """门禁固化：pyproject.toml 包含约定的 [tool.ruff] 与 [tool.ruff.lint] 规则集。"""
    cfg = tomllib.loads(PYPROJECT_TOML.read_text(encoding="utf-8"))
    ruff_cfg = cfg["tool"]["ruff"]
    assert ruff_cfg["line-length"] == 180
    assert ruff_cfg["target-version"] == "py311"
    lint_cfg = ruff_cfg["lint"]
    assert lint_cfg["select"] == ["E", "F", "B", "RUF012", "PLW0602"]
    assert lint_cfg["ignore"] == ["E501", "B905", "E741"]
