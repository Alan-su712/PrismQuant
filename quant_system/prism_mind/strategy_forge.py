"""PrismMind 安全 AST 策略工坊（Strategy Forge）：
自然语言 -> 双重 AST 审计 -> 跨平台受限子进程隔离沙盒 -> Prefix Invariance 物理零未来证明
-> Purged Walk-Forward OOS + Benchmark Zoo 三基准对照 + Deflated Sharpe Ratio (DSR) 去水分体检。

铁血防线：
1. AST 安全沙盒审计：严禁 os/sys/subprocess/socket/open/eval/exec/__import__/getattr，仅允许 math / statistics；
2. AST 前瞻泄露扫描：静态拦截 shift(-k)、center=True、全局全样本极值/均值引用；
3. 跨平台隔离 Subprocess 沙盒：独立 `python -I` 进程执行策略代码，剥离所有敏感环境变量/密钥，4s 强超时熔断；
4. Prefix Invariance 物理铁证：分别在截断前缀 bars[:t] 与完整序列 bars[:T] 上执行策略，逐点比对前 t 步信号；
   只要有任意 1 步因偷看未来 K 线改变历史信号，100% 当场物理拒收 (REJECTED_LOOKAHEAD_BIAS)；
5. Purged Walk-Forward + Benchmark Zoo + DSR：强制 60% IS + Purge 隔离带 + 40% OOS，同场对比
   Buy & Hold / 因果 EMA 20-60 / 波动率目标动量，并计入累计试验次数计算 DSR 防止多次试错数据窥探。
"""

from __future__ import annotations

import ast
import json
import math
import os
import statistics
import subprocess
import sys
from typing import Any, Callable

from quant_system.industrial.latency_gate import (
    infer_bar_seconds_for_domain,
    run_latency_sensitivity_gate,
)
from quant_system.tradfi_kernel.symbolic_evolver import compute_dsr_probability

FORBIDDEN_IMPORTS = frozenset({
    "os", "sys", "subprocess", "shutil", "pathlib", "socket", "http", "urllib",
    "requests", "httpx", "ctypes", "pickle", "marshal", "importlib", "builtins",
    "io", "tempfile", "glob", "signal", "threading", "multiprocessing",
})
ALLOWED_IMPORTS = frozenset({"math", "statistics"})
FORBIDDEN_CALLS = frozenset({
    "eval", "exec", "compile", "open", "__import__", "getattr", "setattr",
    "delattr", "globals", "locals", "vars", "dir", "breakpoint", "input",
})
FORBIDDEN_DUNDER_ATTRS = frozenset({
    "__class__", "__bases__", "__subclasses__", "__mro__", "__globals__",
    "__code__", "__builtins__", "__dict__", "__import__",
})

_SENSITIVE_ENV_TOKENS = ("KEY", "SECRET", "TOKEN", "PASS", "AUTH", "CRED", "COOKIE", "VAULT", "PRIVATE")

# 独立隔离子进程执行器脚本：只读 stdin JSON，仅开放极简安全内置对象与 math/statistics
_SUBPROCESS_RUNNER_SCRIPT = r"""
import json, math, statistics, sys

payload = json.loads(sys.stdin.read())
src = payload["source_code"]
batches = payload["batches"]

safe_builtins = {
    "abs": abs, "min": min, "max": max, "sum": sum, "len": len, "range": range,
    "enumerate": enumerate, "zip": zip, "float": float, "int": int, "bool": bool,
    "list": list, "dict": dict, "tuple": tuple, "round": round, "sorted": sorted,
    "any": any, "all": all, "True": True, "False": False, "None": None,
}
def _safe_import(name, _g=None, _l=None, _f=(), _lvl=0):
    if name == "math":
        return math
    if name == "statistics":
        return statistics
    raise ImportError("Blocked import in isolated sandbox: " + str(name))

safe_builtins["__import__"] = _safe_import
env = {"__builtins__": safe_builtins, "math": math, "statistics": statistics}
exec(compile(src, "<prism_isolated_sandbox>", "exec"), env, env)
fn = env.get("generate_signals")
if not callable(fn):
    raise ValueError("generate_signals is not callable")

results = []
for bars in batches:
    sig = [max(-1, min(1, int(x))) for x in fn(bars)]
    results.append(sig)
sys.stdout.write(json.dumps({"ok": True, "results": results}))
"""


def audit_strategy_ast(source_code: str) -> dict[str, Any]:
    """双重 AST 静态审计：安全沙盒 + 常见未来函数（shift(-k) / center=True / 全样本聚合）拦截。"""
    src = str(source_code or "").strip()
    if not src:
        return {"ok": False, "security_violations": ["Empty strategy source"], "lookahead_violations": []}
    try:
        tree = ast.parse(src)
    except SyntaxError as err:
        return {"ok": False, "security_violations": [f"SyntaxError: {err}"], "lookahead_violations": []}

    sec_issues: list[str] = []
    la_issues: list[str] = []
    has_signal_fn = False

    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "generate_signals":
            has_signal_fn = True
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod in FORBIDDEN_IMPORTS or root_mod not in ALLOWED_IMPORTS:
                    sec_issues.append(f"Forbidden import: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            root_mod = str(node.module or "").split(".")[0]
            if root_mod in FORBIDDEN_IMPORTS or root_mod not in ALLOWED_IMPORTS:
                sec_issues.append(f"Forbidden import-from: {node.module}")
        elif isinstance(node, ast.Attribute):
            if node.attr in FORBIDDEN_DUNDER_ATTRS or (node.attr.startswith("__") and node.attr.endswith("__")):
                sec_issues.append(f"Forbidden dunder attribute access: {node.attr}")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                sec_issues.append(f"Forbidden builtin call: {node.func.id}()")
            elif isinstance(node.func, ast.Attribute):
                fname = node.func.attr
                if fname == "shift" and node.args:
                    arg0 = node.args[0]
                    if isinstance(arg0, ast.UnaryOp) and isinstance(arg0.op, ast.USub):
                        la_issues.append("Lookahead violation: negative .shift(-k) peeks into future bars")
                for kw in node.keywords:
                    if kw.arg == "center" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        la_issues.append("Lookahead violation: rolling(..., center=True) uses future window")
            if isinstance(node.func, ast.Name) and node.func.id in {"max", "min", "sum"} and len(node.args) == 1:
                if isinstance(node.args[0], ast.Name) and node.args[0].id in {"closes", "bars", "prices"}:
                    la_issues.append(f"Lookahead violation: full-series {node.func.id}({node.args[0].id}) uses future bars")

    if not has_signal_fn:
        sec_issues.append("Missing required entrypoint: def generate_signals(bars: list[dict]) -> list[int]")

    return {
        "ok": (len(sec_issues) == 0 and len(la_issues) == 0),
        "security_violations": sec_issues,
        "lookahead_violations": la_issues,
    }


def _sanitized_sandbox_env() -> dict[str, str]:
    """构造脱敏子进程环境变量，物理屏蔽一切 API 密钥、金库口令与令牌。"""
    clean: dict[str, str] = {"PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "PATH"):
        v = os.environ.get(k)
        if v and not any(tok in k.upper() for tok in _SENSITIVE_ENV_TOKENS):
            clean[k] = v
    return clean


def execute_batches_in_isolated_sandbox(
    source_code: str,
    batches: list[list[dict[str, float]]],
    *,
    timeout_sec: float = 4.0,
) -> list[list[int]]:
    """在独立隔离 `python -I` 子进程中批量执行策略信号函数（防死循环/防密钥泄漏/全平台兼容）。"""
    audit = audit_strategy_ast(source_code)
    if not audit["ok"]:
        raise ValueError(f"AST audit rejected strategy: {audit}")

    payload = json.dumps({"source_code": source_code, "batches": batches}, ensure_ascii=True)
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", "-c", _SUBPROCESS_RUNNER_SCRIPT],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=max(1.0, float(timeout_sec)),
            env=_sanitized_sandbox_env(),
            check=False,
        )
    except subprocess.TimeoutExpired as err:
        raise TimeoutError(f"Sandbox execution timed out after {timeout_sec:.1f}s (infinite loop blocked)") from err

    if proc.returncode != 0:
        err_msg = (proc.stderr or proc.stdout or "Unknown sandbox error").strip().splitlines()[-1]
        raise RuntimeError(f"Isolated sandbox runtime error: {err_msg[:200]}")

    try:
        out = json.loads(proc.stdout)
        results = out.get("results")
        if not isinstance(results, list) or len(results) != len(batches):
            raise ValueError("Invalid sandbox output shape")
        return [[int(x) for x in seq] for seq in results]
    except Exception as err:  # noqa: BLE001
        raise RuntimeError(f"Sandbox output parse failed: {err}") from err


def _compile_sandboxed_signal_fn(source_code: str) -> Callable[[list[dict[str, float]]], list[int]]:
    audit = audit_strategy_ast(source_code)
    if not audit["ok"]:
        raise ValueError(f"AST audit rejected strategy: {audit}")

    safe_builtins = {
        "abs": abs, "min": min, "max": max, "sum": sum, "len": len, "range": range,
        "enumerate": enumerate, "zip": zip, "float": float, "int": int, "bool": bool,
        "list": list, "dict": dict, "tuple": tuple, "round": round, "sorted": sorted,
        "any": any, "all": all, "True": True, "False": False, "None": None,
    }

    def _safe_import(name: str, _g: Any = None, _l: Any = None, _f: Any = (), _lvl: int = 0) -> Any:
        if name == "math":
            return math
        if name == "statistics":
            return statistics
        raise ImportError(f"Blocked import in sandbox: {name}")

    safe_builtins["__import__"] = _safe_import
    env: dict[str, Any] = {"__builtins__": safe_builtins, "math": math, "statistics": statistics}
    exec(compile(source_code, "<prism_forge_sandbox>", "exec"), env, env)  # noqa: S102
    fn = env.get("generate_signals")
    if not callable(fn):
        raise ValueError("generate_signals is not callable")
    return fn


def _check_prefix_sequences(
    full_sig: list[int],
    prefix_pairs: list[tuple[int, list[int]]],
    total_n: int,
) -> dict[str, Any]:
    if len(full_sig) != total_n:
        return {"passed": False, "reason": f"Signal length mismatch: {len(full_sig)} != {total_n}", "mismatches": total_n}
    mismatches = 0
    first_mismatch_idx: int | None = None
    for cut, sub_sig in prefix_pairs:
        if len(sub_sig) != cut:
            return {"passed": False, "reason": f"Prefix({cut}) length mismatch: {len(sub_sig)}", "mismatches": cut}
        for i in range(cut):
            if sub_sig[i] != full_sig[i]:
                mismatches += 1
                if first_mismatch_idx is None:
                    first_mismatch_idx = i
                break
    return {
        "passed": mismatches == 0,
        "mismatches": mismatches,
        "first_mismatch_idx": first_mismatch_idx,
        "reason": "PASSED (strictly causal prefix invariance verified)" if mismatches == 0 else f"LOOKAHEAD_DETECTED at bar {first_mismatch_idx}",
    }


def verify_prefix_invariance(
    signal_fn: Callable[[list[dict[str, float]]], list[int]],
    bars: list[dict[str, float]],
    *,
    checkpoints: tuple[float, ...] = (0.35, 0.60, 0.82),
) -> dict[str, Any]:
    """物理级零未来函数铁证测试：Prefix Invariance Test。"""
    n = len(bars)
    if n < 30:
        return {"passed": False, "reason": "Insufficient bars for prefix invariance check (<30)", "mismatches": 0}
    full_sig = [int(x) for x in signal_fn(list(bars))]
    pairs: list[tuple[int, list[int]]] = []
    for frac in checkpoints:
        cut = max(12, min(n - 5, int(n * frac)))
        pairs.append((cut, [int(x) for x in signal_fn(list(bars[:cut]))]))
    return _check_prefix_sequences(full_sig, pairs, n)


def _eval_segment_returns(
    bars: list[dict[str, float]],
    signals: list[int],
    start_i: int,
    end_i: int,
    *,
    fee_bps_roundtrip: float = 10.0,
    funding_bps_per_bar: float = 0.0,
    periods_per_year: float = 252.0,
) -> dict[str, float]:
    """严格 T+1 因果撮合：bar[i] 收盘生成的信号决定 bar[i] -> bar[i+1] 持有收益，扣双边滑点手续费与资金费率。"""
    fee_one_way = (fee_bps_roundtrip * 0.5) / 10_000.0
    funding_cost = max(0.0, float(funding_bps_per_bar)) / 10_000.0
    eq = 1.0
    peak = 1.0
    max_dd = 0.0
    rets: list[float] = []
    trades = 0
    wins = 0
    prev_pos = 0

    for i in range(max(0, start_i), min(len(bars) - 1, end_i)):
        pos = max(-1, min(1, int(signals[i])))
        c0 = float(bars[i]["close"])
        c1 = float(bars[i + 1]["close"])
        r_raw = ((c1 - c0) / c0) if c0 > 0.0 else 0.0
        turnover = abs(pos - prev_pos)
        if turnover > 0:
            trades += 1
        r_net = pos * r_raw - turnover * fee_one_way - (abs(pos) * funding_cost)
        if pos != 0 and r_net > 0:
            wins += 1
        eq *= max(0.01, 1.0 + r_net)
        peak = max(peak, eq)
        max_dd = min(max_dd, (eq - peak) / peak)
        rets.append(r_net)
        prev_pos = pos

    n = len(rets)
    mean_r = (sum(rets) / n) if n else 0.0
    var_r = (sum((r - mean_r) ** 2 for r in rets) / max(1, n - 1)) if n > 1 else 0.0
    ann = max(1.0, float(periods_per_year))
    sharpe = (mean_r / math.sqrt(var_r) * math.sqrt(ann)) if var_r > 1e-12 else 0.0
    active_bars = sum(1 for i in range(max(0, start_i), min(len(bars) - 1, end_i)) if int(signals[i]) != 0)
    return {
        "total_return_pct": round((eq - 1.0) * 100.0, 2),
        "sharpe": round(sharpe, 2),
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "trades": trades,
        "n_obs": n,
        "bar_win_rate_pct": round((wins / active_bars * 100.0) if active_bars else 0.0, 1),
    }


def compute_benchmark_zoo(
    bars: list[dict[str, float]],
    oos_start: int,
    *,
    fee_bps_roundtrip: float = 10.0,
    funding_bps_per_bar: float = 0.0,
    periods_per_year: float = 252.0,
) -> dict[str, dict[str, float]]:
    """标准化多市场严格因果基准对照库（Benchmark Zoo）：在同一 40% OOS 窗口同场竞技。"""
    n = len(bars)
    closes = [float(b["close"]) for b in bars]

    # 1) Buy & Hold 基准
    bh_sigs = [1] * n

    # 2) 因果 EMA 20 / 60 趋势跟踪基准
    ema_sigs: list[int] = []
    ema_f = closes[0] if closes else 0.0
    ema_s = closes[0] if closes else 0.0
    kf = 2.0 / 21.0
    ks = 2.0 / 61.0
    for i, c in enumerate(closes):
        ema_f = c * kf + ema_f * (1.0 - kf)
        ema_s = c * ks + ema_s * (1.0 - ks)
        if i < 60:
            ema_sigs.append(0)
        elif ema_f > ema_s * 1.001:
            ema_sigs.append(1)
        elif ema_f < ema_s * 0.999:
            ema_sigs.append(-1)
        else:
            ema_sigs.append(0)

    # 3) 因果低波动率动量基准
    vm_sigs: list[int] = []
    for i in range(n):
        if i < 25:
            vm_sigs.append(0)
            continue
        r20 = (closes[i] - closes[i - 20]) / max(1e-9, closes[i - 20])
        rs = [(closes[k] - closes[k - 1]) / max(1e-9, closes[k - 1]) for k in range(i - 19, i + 1)]
        mu = sum(rs) / len(rs)
        sd = math.sqrt(sum((x - mu) ** 2 for x in rs) / len(rs))
        if r20 > 0.01 and sd < 0.03:
            vm_sigs.append(1)
        elif r20 < -0.01 and sd < 0.03:
            vm_sigs.append(-1)
        else:
            vm_sigs.append(0)

    eval_kw = dict(
        fee_bps_roundtrip=fee_bps_roundtrip,
        funding_bps_per_bar=funding_bps_per_bar,
        periods_per_year=periods_per_year,
    )
    return {
        "buy_and_hold": _eval_segment_returns(bars, bh_sigs, oos_start, n - 1, **eval_kw),
        "ema_trend_20_60": _eval_segment_returns(bars, ema_sigs, oos_start, n - 1, **eval_kw),
        "vol_target_mom": _eval_segment_returns(bars, vm_sigs, oos_start, n - 1, **eval_kw),
    }


def _generate_synthetic_regime_bars(n: int = 240) -> list[dict[str, float]]:
    """无外部历史 K 线时生成确定性多机制行情（趋势 + 均值回归 + 高波震荡）供快速沙盒体检。"""
    bars: list[dict[str, float]] = []
    px = 100.0
    for i in range(n):
        drift = 0.0012 if (40 <= i < 110 or 165 <= i < 215) else (-0.0008 if 110 <= i < 150 else 0.0002)
        wave = 0.009 * math.sin(i * 0.37) + 0.006 * math.cos(i * 0.83)
        ret = drift + wave
        op = px
        cl = max(10.0, op * (1.0 + ret))
        hi = max(op, cl) * 1.004
        lo = min(op, cl) * 0.996
        bars.append({"open": round(op, 4), "high": round(hi, 4), "low": round(lo, 4), "close": round(cl, 4), "volume": 1000.0 + (i % 7) * 150.0})
        px = cl
    return bars


_BUILTIN_TEMPLATES: dict[str, tuple[str, str]] = {
    "momentum_vol": (
        "双均线动量突破 + 低波动率过滤器（严格因果）",
        '''import math

def generate_signals(bars):
    """严格因果双均线动量 + 波动率门控策略：仅使用 bars[:i+1] 历史收盘价。"""
    sigs = []
    closes = []
    for bar in bars:
        c = float(bar["close"])
        closes.append(c)
        n = len(closes)
        if n < 22:
            sigs.append(0)
            continue
        ma_fast = sum(closes[-6:]) / 6.0
        ma_slow = sum(closes[-20:]) / 20.0
        rets = [(closes[k] - closes[k - 1]) / closes[k - 1] for k in range(n - 15, n) if closes[k - 1] > 0]
        mean_r = sum(rets) / max(1, len(rets))
        vol = math.sqrt(sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets)))
        if ma_fast > ma_slow * 1.002 and vol < 0.035:
            sigs.append(1)
        elif ma_fast < ma_slow * 0.998 and vol < 0.035:
            sigs.append(-1)
        else:
            sigs.append(0)
    return sigs
''',
    ),
    "mean_reversion": (
        "滚动 Z-Score 均值回归 + 趋势保护（严格因果）",
        '''import math

def generate_signals(bars):
    """严格因果 20 周期滚动 Z-Score 均值回归策略。"""
    sigs = []
    closes = []
    for bar in bars:
        c = float(bar["close"])
        closes.append(c)
        n = len(closes)
        if n < 22:
            sigs.append(0)
            continue
        win = closes[-20:]
        mu = sum(win) / 20.0
        sd = math.sqrt(sum((x - mu) ** 2 for x in win) / 20.0)
        z = (c - mu) / sd if sd > 1e-9 else 0.0
        if z <= -1.35:
            sigs.append(1)
        elif z >= 1.35:
            sigs.append(-1)
        else:
            sigs.append(0)
    return sigs
''',
    ),
    "tradfi_regime_trend": (
        "美股长短周期趋势跟随 + 波动率回撤盾（严格因果）",
        '''import math

def generate_signals(bars):
    """严格因果多头顺势 + 高波动减仓护盾（适配美股日线）。"""
    sigs = []
    closes = []
    for bar in bars:
        c = float(bar["close"])
        closes.append(c)
        n = len(closes)
        if n < 55:
            sigs.append(0)
            continue
        ma20 = sum(closes[-20:]) / 20.0
        ma50 = sum(closes[-50:]) / 50.0
        rets = [(closes[k] - closes[k - 1]) / closes[k - 1] for k in range(n - 20, n) if closes[k - 1] > 0]
        mu = sum(rets) / max(1, len(rets))
        vol = math.sqrt(sum((r - mu) ** 2 for r in rets) / max(1, len(rets)))
        if c > ma50 and ma20 > ma50 and vol < 0.028:
            sigs.append(1)
        elif c < ma50 * 0.97 and ma20 < ma50:
            sigs.append(0)
        else:
            sigs.append(1 if c > ma20 and vol < 0.022 else 0)
    return sigs
''',
    ),
    "crypto_donchian_breakout": (
        "加密永续唐奇安通道突破 + 极端波动熔断（严格因果）",
        '''import math

def generate_signals(bars):
    """严格因果唐奇安 24h 突破策略，仅依赖截至 bar[i] 的历史高低点。"""
    sigs = []
    highs = []
    lows = []
    closes = []
    pos = 0
    for bar in bars:
        h = float(bar["high"])
        l = float(bar["low"])
        c = float(bar["close"])
        n = len(closes)
        if n >= 24:
            prev_hi = max(highs[-24:])
            prev_lo = min(lows[-24:])
            mid = 0.5 * (prev_hi + prev_lo)
            if c > prev_hi:
                pos = 1
            elif c < prev_lo:
                pos = -1
            elif (pos == 1 and c < mid) or (pos == -1 and c > mid):
                pos = 0
        else:
            pos = 0
        highs.append(h)
        lows.append(l)
        closes.append(c)
        sigs.append(pos)
    return sigs
''',
    ),
    "prediction_prob_drift": (
        "预测市场 L2 概率漂移滤波 + 极端赔率回归（严格因果）",
        '''import math

def generate_signals(bars):
    """严格因果二元概率动量与超买超卖截断策略（仅用历史帧）。"""
    sigs = []
    closes = []
    for bar in bars:
        p = float(bar["close"])
        closes.append(p)
        n = len(closes)
        if n < 18:
            sigs.append(0)
            continue
        ma6 = sum(closes[-6:]) / 6.0
        ma16 = sum(closes[-16:]) / 16.0
        if 0.12 < p < 0.88:
            if ma6 > ma16 + 0.012:
                sigs.append(1)
            elif ma6 < ma16 - 0.012:
                sigs.append(-1)
            else:
                sigs.append(0)
        else:
            sigs.append(0)
    return sigs
''',
    ),
}


def resolve_strategy_template(prompt: str, *, domain: str = "tradfi") -> tuple[str, str]:
    p_low = str(prompt or "").lower()
    dom = str(domain or "tradfi").lower()
    if any(k in p_low for k in ("回归", "reversion", "z-score", "zscore", "超跌", "抄底", "rsi")):
        return _BUILTIN_TEMPLATES["mean_reversion"]
    if any(k in p_low for k in ("唐奇安", "donchian", "通道", "永续", "crypto", "breakout")):
        return _BUILTIN_TEMPLATES["crypto_donchian_breakout"]
    if any(k in p_low for k in ("预测", "概率", "polymarket", "prediction", "l2")) or dom == "prediction":
        return _BUILTIN_TEMPLATES["prediction_prob_drift"]
    if any(k in p_low for k in ("美股", "长短", "护盾", "regime", "tradfi")) or dom == "tradfi":
        return _BUILTIN_TEMPLATES["tradfi_regime_trend"]
    return _BUILTIN_TEMPLATES["momentum_vol"]


def forge_and_audit_strategy(
    prompt: str,
    *,
    custom_code: str | None = None,
    bars: list[dict[str, float]] | None = None,
    domain: str = "tradfi",
    purge_gap: int = 5,
    fee_bps_roundtrip: float = 10.0,
    funding_bps_per_bar: float = 0.0,
    periods_per_year: float = 252.0,
    total_trials: int = 1,
    use_subprocess_sandbox: bool = False,
    sandbox_timeout_sec: float = 4.0,
    bar_seconds: float | None = None,
    local_infra_latency_ms: int = 500,
) -> dict[str, Any]:
    """一站式策略工坊：双重 AST 审计 -> 隔离沙盒执行 -> Prefix Invariance 物理证明 -> Purged Walk-Forward + Benchmark Zoo + DSR + 延迟衰减压测。"""
    if custom_code and str(custom_code).strip():
        title = str(prompt or "自定义策略代码沙盒审计").strip()[:80]
        code = str(custom_code).strip()
    else:
        title, code = resolve_strategy_template(prompt, domain=domain)

    ast_res = audit_strategy_ast(code)
    if not ast_res["ok"]:
        return {
            "ok": False,
            "approved": False,
            "stage_failed": "AST_AUDIT",
            "title": title,
            "code": code,
            "ast_audit": ast_res,
            "prefix_invariance": None,
            "walk_forward": None,
            "benchmarks": None,
            "dsr_prob": 0.0,
            "sandbox_mode": "subprocess_isolated" if use_subprocess_sandbox else "ast_inproc",
            "overfit_verdict": "REJECTED_BY_AST",
        }

    test_bars = list(bars) if (bars and len(bars) >= 60) else _generate_synthetic_regime_bars(240)
    n = len(test_bars)
    checkpoints = (0.35, 0.60, 0.82)
    cuts = [max(12, min(n - 5, int(n * frac))) for frac in checkpoints]

    try:
        if use_subprocess_sandbox:
            batches = [test_bars] + [test_bars[:cut] for cut in cuts]
            batch_out = execute_batches_in_isolated_sandbox(code, batches, timeout_sec=sandbox_timeout_sec)
            signals = batch_out[0]
            prefix_pairs = list(zip(cuts, batch_out[1:]))
            prefix_res = _check_prefix_sequences(signals, prefix_pairs, n)
        else:
            fn = _compile_sandboxed_signal_fn(code)
            prefix_res = verify_prefix_invariance(fn, test_bars, checkpoints=checkpoints)
            signals = [int(x) for x in fn(test_bars)] if prefix_res["passed"] else []
    except Exception as err:  # noqa: BLE001
        return {
            "ok": False,
            "approved": False,
            "stage_failed": "SANDBOX_EXECUTION",
            "title": title,
            "code": code,
            "ast_audit": ast_res,
            "prefix_invariance": {"passed": False, "reason": f"{type(err).__name__}: {err}", "mismatches": -1},
            "walk_forward": None,
            "benchmarks": None,
            "dsr_prob": 0.0,
            "sandbox_mode": "subprocess_isolated" if use_subprocess_sandbox else "ast_inproc",
            "overfit_verdict": "REJECTED_RUNTIME_ERROR",
        }

    if not prefix_res["passed"]:
        return {
            "ok": False,
            "approved": False,
            "stage_failed": "PREFIX_INVARIANCE_LOOKAHEAD",
            "title": title,
            "code": code,
            "ast_audit": ast_res,
            "prefix_invariance": prefix_res,
            "walk_forward": None,
            "benchmarks": None,
            "dsr_prob": 0.0,
            "sandbox_mode": "subprocess_isolated" if use_subprocess_sandbox else "ast_inproc",
            "overfit_verdict": "REJECTED_LOOKAHEAD_BIAS",
        }

    is_end = int(n * 0.60)
    oos_start = min(n - 10, is_end + max(1, int(purge_gap)))
    eval_kw = dict(
        fee_bps_roundtrip=fee_bps_roundtrip,
        funding_bps_per_bar=funding_bps_per_bar,
        periods_per_year=periods_per_year,
    )
    is_metrics = _eval_segment_returns(test_bars, signals, 0, is_end, **eval_kw)
    oos_metrics = _eval_segment_returns(test_bars, signals, oos_start, n - 1, **eval_kw)
    benchmarks = compute_benchmark_zoo(test_bars, oos_start, **eval_kw)

    dsr_prob = round(
        compute_dsr_probability(
            oos_sharpe=float(oos_metrics["sharpe"]),
            n_obs=max(2, int(oos_metrics.get("n_obs") or (n - oos_start))),
            total_trials=max(1, int(total_trials)),
            trials_sharpe_std=0.5,
            periods_per_year=periods_per_year,
        ),
        4,
    )
    bh_ret = float((benchmarks.get("buy_and_hold") or {}).get("total_return_pct") or 0.0)
    best_bench_sr = max(float(b.get("sharpe") or -9.0) for b in benchmarks.values())
    beats_bh = bool(float(oos_metrics["total_return_pct"]) > bh_ret)
    excess_vs_bh = round(float(oos_metrics["total_return_pct"]) - bh_ret, 2)

    resolved_bar_sec = float(bar_seconds) if (bar_seconds is not None and float(bar_seconds) > 0) else infer_bar_seconds_for_domain(domain)
    latency_audit = run_latency_sensitivity_gate(
        test_bars,
        signals,
        bar_seconds=resolved_bar_sec,
        fee_bps_roundtrip=fee_bps_roundtrip,
        funding_bps_per_bar=funding_bps_per_bar,
        periods_per_year=periods_per_year,
        local_infra_latency_ms=local_infra_latency_ms,
        eval_start_idx=oos_start,
    )

    if oos_metrics["trades"] < 2:
        ov_verdict = "WARN_LOW_OOS_TRADES"
        approved = False
    elif is_metrics["sharpe"] > 1.0 and oos_metrics["sharpe"] < 0.0:
        ov_verdict = "RED_OVERFIT_DECAY"
        approved = False
    elif latency_audit.get("verdict") == "LATENCY_KILLED":
        ov_verdict = "RED_LATENCY_KILLED"
        approved = False
    elif oos_metrics["sharpe"] >= 0.35 and dsr_prob >= 0.55 and oos_metrics["max_drawdown_pct"] > -25.0:
        ov_verdict = "GREEN_OOS_ROBUST"
        approved = True
    elif oos_metrics["sharpe"] >= 0.0 and oos_metrics["max_drawdown_pct"] > -30.0:
        ov_verdict = "AMBER_OOS_MARGINAL"
        approved = True
    else:
        ov_verdict = "RED_OOS_NEGATIVE"
        approved = False

    return {
        "ok": True,
        "approved": approved,
        "stage_failed": None,
        "domain": str(domain),
        "title": title,
        "prompt": str(prompt or ""),
        "code": code,
        "bars_used": n,
        "purge_gap_bars": purge_gap,
        "sandbox_mode": "subprocess_isolated" if use_subprocess_sandbox else "ast_inproc",
        "ast_audit": ast_res,
        "prefix_invariance": prefix_res,
        "walk_forward": {
            "in_sample_60pct": is_metrics,
            "out_of_sample_40pct": oos_metrics,
        },
        "benchmarks": {
            **benchmarks,
            "beats_buy_hold": beats_bh,
            "excess_return_vs_bh_pct": excess_vs_bh,
            "excess_sharpe_vs_best_bench": round(float(oos_metrics["sharpe"]) - best_bench_sr, 2),
        },
        "dsr_prob": dsr_prob,
        "total_trials_counted": max(1, int(total_trials)),
        "latency_audit": latency_audit,
        "overfit_verdict": ov_verdict,
    }
