"""本机美股量化控制台，真实订单须经嘉信预览并由用户逐笔确认。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(r"F:\AI Quant")
VENV_ROOT = ROOT / ".venv-schwab"
VENV_PYTHON = VENV_ROOT / "Scripts" / ("pythonw.exe" if Path(sys.executable).name.lower() == "pythonw.exe" else "python.exe")
if VENV_ROOT.exists() and Path(sys.prefix).resolve() != VENV_ROOT.resolve():
    os.execv(str(VENV_PYTHON), [str(VENV_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]])
CONSOLE = ROOT / "console"
RESEARCH = ROOT / "research"
STOCK_BACKTEST_RESULT = RESEARCH / "results" / "ai_quantaXis_backtest_20201101_20261030_v3.json"
sys.path.insert(0, str(RESEARCH))
import daily_paper
import deepseek_service
import us_largecap_model as quant_research
import update_equity_data as data
import forward_paper
import market_intelligence
import premarket_brief
import schwab_market_data
import quantdinger_factor_research
import live_trading
import intraday_engine
import v47_forward_paper

DEBUG = ROOT / "Lean" / "Launcher" / "bin" / "Debug"
LOG_DIR = CONSOLE / "daily_logs"
SERVER_LOG = LOG_DIR / "console-server.log"
HOST = "127.0.0.1"
PORT = 8766
CREATE_NO_WINDOW = 0x08000000

BOOKS = [
    {
        "id": "adaptive",
        "name": "走步策略库",
        "file": "AdaptiveLibraryBacktest-summary.json",
        "method": "六本固定规则。每 21 个交易日用 63 日影子夏普选下一本。影子分不是账户夏普。",
        "warning": "",
    },
    {
        "id": "ema",
        "name": "EMA 趋势",
        "file": "EmaTrendBacktest-summary.json",
        "method": "EMA 50/200。SPY、QQQ、IWM、AAPL。每 5 个交易日再平衡，多头等权，总仓约 90%，8% 止损。",
        "warning": "",
    },
    {
        "id": "dual",
        "name": "双动量",
        "file": "DualMomentumBacktest-summary.json",
        "method": "12 个月动量。SPY、QQQ、IWM。换月再平衡，正收益最强的一只仓位 90%，否则现金，8% 止损。",
        "warning": "",
    },
    {
        "id": "rsi",
        "name": "RSI 回归",
        "file": "RsiReversionBacktest-summary.json",
        "method": "RSI(2)。六只股票。RSI 低于 10 进、高于 70 出，最多 3 个仓，各 30%，8% 止损。",
        "warning": "2014-12-03 有一笔购买力拒绝，订单 1394。",
    },
    {
        "id": "index",
        "name": "指数趋势",
        "file": "IndexTrendBacktest-summary.json",
        "method": "只看 SPY 和 QQQ。12 个月收益为正且收盘高于 200 日均线才持有较强的一只，仓位 90%。月中跌破就换成现金，持到下个月。没有保护性止损。",
        "warning": "",
    },
]
STAT_KEYS = [
    "Net Profit",
    "Compounding Annual Return",
    "Drawdown",
    "Sharpe Ratio",
    "Win Rate",
    "Total Orders",
    "Total Fees",
    "End Equity",
    "Sortino Ratio",
]
LEARN_RE = re.compile(
    r"Learn (\d{4}-\d{2}-\d{2}) next (.+?) sharpe (\S+) eligible (\d+)/6 shadow (\S+)"
)
INVALID_RE = re.compile(r"OrderID: (\d+).*?Symbol: ([A-Z.]+).*?Status: Invalid")
ERROR_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2}) \d{2}:\d{2}:\d{2} Order Error: ids: \[(\d+)\]")
FONTS = {
    "libre-franklin-400.woff2": "font/woff2",
    "libre-franklin-600.woff2": "font/woff2",
    "libre-franklin-700.woff2": "font/woff2",
}

JOB = {
    "state": "idle",
    "action": "",
    "message": "",
    "lines": [],
    "started": "",
    "finished": "",
}
JOB_LOCK = threading.Lock()
CACHE_LOCK = threading.Lock()
BOOK_CACHE: dict = {"key": None, "payload": None}
LEARN_CACHE: dict = {"key": None, "payload": None}
TASK_CACHE: dict = {"at": 0.0, "payload": None}


def emit(message: str) -> None:
    line = f"{datetime.now().isoformat(timespec='seconds')} {message}"
    print(line, flush=True)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with SERVER_LOG.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def public_error(error: BaseException) -> str:
    text = f"{type(error).__name__}: {error}"
    if "sk-" in text or "Bearer" in text or "api_key" in text.lower():
        return type(error).__name__
    return text[:500]


def job_snapshot() -> dict:
    with JOB_LOCK:
        return {
            "state": JOB["state"],
            "action": JOB["action"],
            "message": JOB["message"],
            "lines": list(JOB["lines"][-40:]),
            "started": JOB["started"],
            "finished": JOB["finished"],
        }


def job_line(text: str) -> None:
    clean = text.rstrip()
    if not clean or "sk-" in clean or "Bearer" in clean:
        return
    with JOB_LOCK:
        JOB["lines"].append(clean)
        del JOB["lines"][:-80]
        JOB["message"] = clean


def iso_from_unix(ts: int) -> str:
    moment = datetime.fromtimestamp(ts, timezone.utc)
    if moment.hour < 4:
        moment -= timedelta(days=1)
    return moment.date().isoformat()


def downsample(series: list, limit: int = 420) -> list:
    if len(series) <= limit:
        return series
    step = len(series) / limit
    picked = [series[int(i * step)] for i in range(limit)]
    if picked[-1] != series[-1]:
        picked.append(series[-1])
    return picked


def equity_series(payload: dict) -> list:
    try:
        values = payload["charts"]["Strategy Equity"]["series"]["Equity"]["values"]
    except (KeyError, TypeError):
        return []
    series = []
    for point in values:
        if not isinstance(point, list) or len(point) < 5:
            continue
        series.append([iso_from_unix(int(point[0])), round(float(point[4]), 2)])
    return downsample(series)


def load_books() -> dict:
    files = [DEBUG / spec["file"] for spec in BOOKS]
    key = tuple(path.stat().st_mtime_ns for path in files if path.exists())
    with CACHE_LOCK:
        if BOOK_CACHE["key"] == key and BOOK_CACHE["payload"] is not None:
            return BOOK_CACHE["payload"]
    books = []
    for spec, path in zip(BOOKS, files):
        if not path.exists():
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        stats = payload.get("statistics") or {}
        series = equity_series(payload)
        books.append(
            {
                "id": spec["id"],
                "name": spec["name"],
                "method": spec["method"],
                "warning": spec["warning"],
                "status": (payload.get("state") or {}).get("Status") or "",
                "statistics": {name: stats.get(name) for name in STAT_KEYS},
                "series": series,
            }
        )
    result = {
        "window": "2006-01-03 至 2026-10-20",
        "note": "这批回测在 10 月 21 日到 28 日的日线补上之前跑完，没有为了新数据重跑。",
        "books": books,
    }
    with CACHE_LOCK:
        BOOK_CACHE["key"] = key
        BOOK_CACHE["payload"] = result
    return result


def paper_log_path() -> Path | None:
    latest_path = LOG_DIR / "latest.json"
    if not latest_path.exists():
        return None
    try:
        latest = json.loads(latest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    raw = latest.get("paperLog") or ""
    path = Path(raw)
    if path.is_file():
        return path
    return None


def load_learn() -> dict:
    path = paper_log_path()
    if path is None:
        return {"learns": [], "errors": [], "log": ""}
    key = path.stat().st_mtime_ns
    with CACHE_LOCK:
        if LEARN_CACHE["key"] == key and LEARN_CACHE["payload"] is not None:
            return LEARN_CACHE["payload"]
    learns = []
    dates = {}
    symbols = {}
    reasons = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        learn = LEARN_RE.search(line)
        if learn:
            learns.append(
                {
                    "date": learn.group(1),
                    "book": learn.group(2),
                    "sharpe": learn.group(3),
                    "eligible": learn.group(4),
                    "shadow": learn.group(5),
                }
            )
        invalid = INVALID_RE.search(line)
        if invalid:
            symbols[invalid.group(1)] = invalid.group(2)
            if "Insufficient buying power" in line:
                reasons[invalid.group(1)] = "购买力不足"
        dated = ERROR_DATE_RE.search(line)
        if dated:
            dates[dated.group(2)] = dated.group(1)
    errors = []
    for order_id, symbol in symbols.items():
        errors.append(
            {
                "date": dates.get(order_id, ""),
                "orderId": int(order_id),
                "symbol": symbol,
                "reason": reasons.get(order_id, "订单无效"),
            }
        )
    errors.sort(key=lambda item: (item["date"], item["orderId"]))
    result = {"learns": learns, "errors": errors, "log": path.name}
    with CACHE_LOCK:
        LEARN_CACHE["key"] = key
        LEARN_CACHE["payload"] = result
    return result


def read_latest() -> dict | None:
    path = LOG_DIR / "latest.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def bar_status() -> list:
    rows = []
    for ticker in data.TICKERS:
        try:
            _name, lines = data.read_bars(ticker)
            day = data.parse_bar(lines[-1])[0]
        except (OSError, IndexError, ValueError):
            rows.append({"ticker": ticker, "end": "", "bars": 0})
            continue
        rows.append(
            {
                "ticker": ticker.upper(),
                "end": f"{day[:4]}-{day[4:6]}-{day[6:]}",
                "bars": len(lines),
            }
        )
    return rows


def key_source() -> str:
    return "configured" if deepseek_service.configured() else "none"


def scheduled_tasks() -> dict:
    now = datetime.now().timestamp()
    with CACHE_LOCK:
        cached = TASK_CACHE["payload"]
        if cached is not None and now - TASK_CACHE["at"] < 20:
            return cached
    script = r"""
$names = @('AIQuant-DailyPaper','AIQuant-Console')
foreach ($name in $names) {
  $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
  if (-not $task) { Write-Output ($name + '|MISSING||||'); continue }
  $info = Get-ScheduledTaskInfo -TaskName $name
  $next = ''
  if ($info.NextRunTime -and $info.NextRunTime.Year -gt 2000) {
    $next = $info.NextRunTime.ToString('yyyy-MM-dd HH:mm')
  }
  Write-Output ($name + '|' + $task.State + '|' + $next + '|' + $task.Principal.LogonType)
}
"""
    payload = {}
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )
        for line in completed.stdout.splitlines():
            parts = line.strip().split("|")
            if len(parts) < 3:
                continue
            payload[parts[0]] = {
                "state": parts[1],
                "next": parts[2],
                "logon": parts[3] if len(parts) > 3 else "",
            }
    except (OSError, subprocess.TimeoutExpired):
        payload = {}
    with CACHE_LOCK:
        TASK_CACHE["at"] = now
        TASK_CACHE["payload"] = payload
    return payload


def status_payload() -> dict:
    latest = read_latest() or {}
    learn = latest.get("lastLearn") or {}
    result = quant_research.latest_result() or {}
    return {
        "paper": {
            "session": latest.get("session") or "",
            "equity": latest.get("equity") or "",
            "cash": latest.get("cash") or "",
            "holdings": latest.get("holdings") or "",
            "book": learn.get("book") or "",
            "learnDate": learn.get("date") or "",
            "shadowSharpe": learn.get("shadowSharpe") or "",
            "eligible": learn.get("eligible") or "",
            "learnCount": latest.get("learnCount") or 0,
            "paper": latest.get("paper") or "",
            "note": latest.get("note") or "",
            "writtenAt": latest.get("writtenAt") or "",
        },
        "bars": bar_status(),
        "tasks": scheduled_tasks(),
        "key": key_source(),
        "job": job_snapshot(),
        "researchStatus": result.get("status") or "尚未运行",
        "deepseekUsage": deepseek_service.usage(),
        "forward": forward_paper.status_payload(),
        "v47Forward": v47_forward_paper.status_payload(),
        "marketData": market_data_payload(),
        "intelligence": market_intelligence.status_payload(),
        "premarketBrief": premarket_brief.build(),
        "openSourceIntegrations": open_source_integrations_payload(),
    }


def open_source_integrations_payload() -> dict:
    return {
        "items": [
            {
                "name": "TradingAgents",
                "status": "局部适配",
                "what": "DeepSeek 单次周度调用返回技术、基本面、新闻与风险角色立场；本地再做结构和仓位校验。",
                "limit": "借鉴角色分工，不是原项目的多智能体图；各角色不是独立模型调用。",
                "url": "https://github.com/TauricResearch/TradingAgents",
            },
            {
                "name": "Vibe-Trading",
                "status": "局部适配",
                "what": "从嘉信日线计算 20 日区间位置、趋势效率和实现波动率，供研究审阅。",
                "limit": "只适配三项轻量特征，不导入完整 Qlib 因子库；不改变仓位或订单。",
                "url": "https://github.com/HKUDS/Vibe-Trading",
            },
            {
                "name": "Kronos",
                "status": "未接入",
                "what": "暂不用于当前盘中模型。",
                "limit": "本地没有已部署的预训练权重和依赖；实时引擎现有分钟样本也不足以直接运行。",
                "url": "https://github.com/shiyu-coder/Kronos",
            },
            {
                "name": "OpenBB",
                "status": "暂不接入",
                "what": "继续复用现有嘉信行情、SEC 财报和新闻来源。",
                "limit": "当前没有明确的数据缺口需要再加一层供应商框架；接入会增加依赖并重复现有来源。",
                "url": "https://github.com/openbq-org/OpenBB",
            },
            {
                "name": "daily_stock_analysis",
                "status": "局部适配",
                "what": "总览页生成盘前观察简报，展示本地模型候选、最新申报与新闻标题。",
                "limit": "复用本地快照，不安装原项目整套报告/推送服务，也不额外调用外部模型。",
                "url": "https://github.com/ipraduct-lab/daily_stock_analysis_USA",
            },
        ]
    }


def research_payload() -> dict:
    result = quant_research.latest_result()
    return result or {
        "available": False,
        "status": "尚未运行模型评估",
        "model": quant_research.MODEL_NAME,
        "model_version": quant_research.MODEL_VERSION,
        "target": {
            "cagr": quant_research.TARGET_CAGR,
            "strictly_above": True,
            "beat_spy_and_qqq": True,
            "forward_months": 24,
            "max_drawdown_gate": False,
        },
        "forward": forward_paper.status_payload(),
    }


def backtest_payload() -> dict:
    try:
        result = json.loads(STOCK_BACKTEST_RESULT.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"available": False}
    kernel = result.get("backtest_kernel") or {}
    audit = result.get("backtest_kernel_audit") or {}
    if audit.get("status") == "invalidated" or kernel.get("version") != "DRIFTED-EQ-1":
        return {
            "available": False,
            "invalidated": True,
            "model_version": result.get("model_version"),
            "status": "旧回测已作废",
            "invalidation_reason": audit.get("reason") or
                "旧模拟器持有期间固定调仓目标权重，未按价格变化更新实际权重，等同于无成本每日再平衡。",
            "replacement_result": "research/results/fundamental_momentum_backtest_20161031_20261030_v22.json",
        }
    result["available"] = True
    return result


def quantdinger_factor_payload() -> dict:
    result = quantdinger_factor_research.latest_result()
    if result:
        return {**result, "api_ready": True}
    return {
        "available": False,
        "api_ready": True,
        "status": "尚未运行 QuantDinger 因子研究",
    }


def models_payload() -> dict:
    current = research_payload()
    backtest = backtest_payload()
    if not current.get("created_at") and backtest.get("available"):
        strategy_id = backtest.get("selected_strategy")
        strategy = ((backtest.get("final_holdout") or {}).get("strategies") or {}).get(strategy_id) or {}
        metrics = strategy.get("metrics") or {}
        if metrics:
            current = {
                **current,
                "model": quant_research.MODEL_NAME,
                "model_version": backtest.get("model_version") or quant_research.MODEL_VERSION,
                "status": "探索性研究，未达标，留出期未跑赢 SPY 和 QQQ",
                "passed": False,
                "final_test": {"metrics": metrics},
                "split": {"final_test_window": [metrics.get("start"), metrics.get("end")]},
            }
    forward = forward_paper.status_payload()
    references = []
    for filename, label in (
        ("walkforward_direction_result.json", "既有日线走步基线"),
        ("qlib_style_alpha_result.json", "既有长周期多头基线"),
    ):
        path = RESEARCH / filename
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            net = data.get("net") or {}
            if filename.startswith("qlib_"):
                net = data.get("net") or {}
                cagr = net.get("cagr")
                drawdown = net.get("max_drawdown")
                start = net.get("start")
                end = net.get("end")
            else:
                cagr = net.get("cagr")
                drawdown = net.get("max_drawdown")
                start = net.get("start")
                end = net.get("end")
            references.append(
                {
                    "id": filename.removesuffix("_result.json"),
                    "name": label,
                    "status": "历史参照，非本次留出验证",
                    "metrics": {"cagr": cagr, "max_drawdown": drawdown},
                    "window": [start, end],
                }
            )
        except (OSError, json.JSONDecodeError):
            continue
    track_names = {
        "stock": ("股票横截面排序", "股票模拟"),
        "options": ("期权借方价差", "期权模拟"),
        "deepseek": ("DeepSeek 周度信号", "独立模拟"),
    }
    tracks = []
    for key, (name, label) in track_names.items():
        track = (forward.get("tracks") or {}).get(key) or {}
        tracks.append({
            "id": key,
            "name": name,
            "status": track.get("status", "等待启动"),
            "passed": track.get("passed", False),
            "metrics": track.get("metrics") or {},
            "window": [forward.get("start_date"), forward.get("last_market_date")],
            "track": label,
        })
    return {
        "selected": current.get("model_version"),
        "models": [
            {
                "id": current.get("model_version"),
                "name": current.get("model"),
                "status": current.get("status"),
                "passed": current.get("passed", False),
                "metrics": (current.get("final_test") or {}).get("metrics") or {},
                "window": current.get("split", {}).get("final_test_window") or [],
            },
            *tracks,
            *references,
        ],
    }


def signal_payload() -> dict:
    forward = forward_paper.status_payload()
    path = quant_research.SIGNAL_PATH
    if not path.exists():
        return {"available": False, "status": "尚未生成模拟信号", "positions": [], "forward": forward}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"available": False, "status": "模拟信号文件无法读取", "positions": [], "forward": forward}
    if payload.get("model_version") != quant_research.MODEL_VERSION:
        return {"available": False, "status": "旧版本信号已停用，请重新生成", "positions": [], "forward": forward}
    payload["available"] = True
    payload["forward"] = forward
    return payload


def market_data_payload() -> dict:
    refresh_path = RESEARCH / "data" / "schwab" / "refresh.json"
    options_path = RESEARCH / "data" / "schwab" / "latest_options.json"
    quotes_path = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks" / "latest_quotes_refresh.json"
    try:
        refresh = json.loads(refresh_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        refresh = {}
    try:
        options = json.loads(options_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        options = {}
    try:
        quotes = json.loads(quotes_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        quotes = {}
    return {
        "configured": schwab_market_data.ready(),
        "daily_updated_at": refresh.get("updated_at", ""),
        "daily_tickers": [row.get("ticker") for row in refresh.get("updated", []) if isinstance(row, dict)],
        "daily_failures": refresh.get("failures", []),
        "adjustment": refresh.get("corporate_action_adjustment") or {"mode": "unknown"},
        "universe_quotes": {
            "as_of": quotes.get("as_of", ""),
            "updated_at": quotes.get("updated_at", ""),
            "updated": quotes.get("updated", 0),
            "requested": quotes.get("requested", 0),
            "missing_or_stale": quotes.get("missing_or_stale", 0),
            "isolated_price_jumps": quotes.get("isolated_price_jumps", 0),
        },
        "options_captured_at": options.get("captured_at", ""),
        "options_history_available": False,
        "options_tickers": sorted((options.get("snapshots") or {}).keys()),
        "options_failures": options.get("failures", []),
        "options_note": options.get("note") or "尚无期权报价归档",
    }


def review_payload() -> dict:
    result_path = quant_research._latest_result_path()
    path = result_path.parent / "deepseek_review.md" if result_path else None
    if path is None or not path.exists():
        return {"available": False, "text": ""}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {"available": False, "text": ""}
    return {"available": True, "text": deepseek_service.redact(text)}


def logs_payload() -> dict:
    try:
        lines = SERVER_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-120:]
    except OSError:
        lines = []
    return {"job": job_snapshot(), "lines": [deepseek_service.redact(line) for line in lines]}


def note_payload() -> dict:
    latest = read_latest() or {}
    session = latest.get("session") or ""
    path = LOG_DIR / f"{session}-note.md" if session else None
    text = ""
    if path is not None and path.exists():
        text = path.read_text(encoding="utf-8")
        text = re.sub(r"sk-[A-Za-z0-9]+", "[密钥已隐藏]", text)
    return {"session": session, "status": latest.get("note") or "", "text": text}


def run_logged(command: list[str]) -> int:
    environment = os.environ.copy()
    environment["PYTHONIOENCODING"] = "utf-8"
    process = subprocess.Popen(
        command,
        cwd=CONSOLE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=environment,
        creationflags=CREATE_NO_WINDOW,
    )
    assert process.stdout is not None
    for line in process.stdout:
        job_line(line)
    return process.wait()


def remember_note(session: str, status: str) -> None:
    path = LOG_DIR / "latest.json"
    if not path.exists():
        return
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return
    if payload.get("session") != session:
        return
    payload["note"] = status
    payload["writtenAt"] = datetime.now().isoformat(timespec="seconds")
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def run_forward_update() -> None:
    adjustment_mode = quant_research._schwab_adjustment_mode()
    if adjustment_mode not in {"raw", "split_adjusted", "total_return_adjusted"}:
        raise RuntimeError("嘉信行情复权口径未通过历史重叠校验；前瞻验证和信号均未更新")
    report = schwab_market_data.refresh_full_universe_quotes()
    job_line(
        f"全股票池收盘报价：{report['updated']}/{report['requested']} 个代码，"
        f"日期 {report['as_of']}；复权口径：{adjustment_mode}"
    )
    market, _sources = quant_research.load_market()
    state = forward_paper.load_state()
    if state.get("frozen_at") and state.get("model_version") != quant_research.MODEL_VERSION:
        raise RuntimeError("模型版本与已冻结的前瞻账本不同；未混合不同版本数据")
    calendar = sorted(row["date"] for row in market[quant_research.BENCHMARK])
    if not calendar:
        raise RuntimeError("全股票池嘉信行情没有可用的 SPY 日期")
    latest_date = calendar[-1]
    signal_path = quant_research.SIGNAL_PATH
    signal = None
    if signal_path.exists():
        try:
            signal = json.loads(signal_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            signal = None
    should_refresh_ranking = (
        not state.get("frozen_at")
        or not isinstance(signal, dict)
        or signal.get("model_version") != quant_research.MODEL_VERSION
        or signal.get("ai_candidate_version") != quant_research.AI_CANDIDATE_VERSION
        or signal.get("as_of") != state.get("last_stock_signal_date")
        or forward_paper._signal_due(state, latest_date.isoformat(), calendar)
    )
    if should_refresh_ranking:
        signal_path = quant_research.generate_signal()
        signal = json.loads(signal_path.read_text(encoding="utf-8"))
        job_line(
            f"已更新 21 日调仓排名；模型拟合日 {signal.get('model_trained_as_of', signal.get('as_of', ''))}，"
            f"排名日期 {signal.get('as_of', '')}"
        )
    else:
        job_line(
            f"未到 21 个交易日调仓点，复用 {signal.get('as_of', '—')} 的冻结股票排名；"
            "本次跳过重复训练"
        )
    signal = dict(signal)
    signal["model_as_of"] = signal.get("as_of", "")
    signal["as_of"] = latest_date.isoformat()
    deepseek_result = None
    deepseek_error = ""
    if forward_paper.needs_deepseek_request(
        state, strategy_version=deepseek_service.STRATEGY_VERSION
    ):
        candidates = signal.get("ai_candidates") or signal.get("candidates") or signal.get("positions") or []
        if not deepseek_service.configured():
            deepseek_error = "未配置 DeepSeek；本周保持空仓"
        elif not candidates:
            deepseek_error = "本周本地模型没有合格候选；DeepSeek 策略保持空仓"
        else:
            try:
                intelligence = market_intelligence.refresh(candidates, signal.get("as_of", ""))
                eligible = market_intelligence.eligible_candidates(intelligence)
                job_line(
                    f"量化综合候选前 {intelligence.get('candidate_limit', 25)} 只已检查公开财报与新闻："
                    f"{intelligence['status']}；符合资料要求的候选 {len(eligible)} 个"
                )
                if not eligible:
                    deepseek_error = intelligence["status"]
                else:
                    deepseek_result = deepseek_service.paper_signal(signal.get("as_of", ""), eligible)
                    job_line(f"DeepSeek 周度信号已完成；动态风险已本地限幅；费用 {deepseek_result.get('costUsd', 0):.6f} 美元")
            except (deepseek_service.DeepSeekError, market_intelligence.IntelligenceError) as error:
                deepseek_error = str(error)
        if deepseek_error:
            job_line(f"DeepSeek 信号未采用：{deepseek_error}")
    result = forward_paper.update(
        signal, market, None, deepseek_result, deepseek_error,
        deepseek_service.STRATEGY_VERSION,
    )
    job_line(f"前瞻账本已更新；观察 {result['sessions']} 个交易日；策略版本 {result['strategy_version']}；未发送真实订单")


def worker(action: str, model: str) -> None:
    code = 1
    try:
        if action == "refresh":
            report = schwab_market_data.refresh_full_universe_quotes()
            job_line(
                f"全股票池收盘报价：{report['updated']}/{report['requested']} 个代码，"
                f"日期 {report['as_of']}；未请求期权报价"
            )
            code = 0
        elif action in {"research", "signal"}:
            arguments = []
            if action == "signal":
                arguments = ["--signal"]
            code = run_logged(
                [sys.executable, str(RESEARCH / "us_largecap_model.py"), *arguments]
            )
        elif action == "review":
            result_path = quant_research._latest_result_path()
            if result_path is None:
                raise RuntimeError("请先运行模型评估，再审阅研究假设")
            output = deepseek_service.review_model_result(result_path)
            job_line(f"外部模型审阅已完成：{output.name}")
            code = 0
        elif action == "qd_factor":
            job_line("读取本地嘉信日线缓存，运行 QuantDinger 因子样本外评估；不会请求行情 API 或生成订单")
            report = quantdinger_factor_research.evaluate()
            job_line(
                f"因子评估完成：{report['universe']['symbol_count']} 只股票，"
                f"{report['sample_count']} 个月度观察；结果仅供研究，不接入交易信号"
            )
            code = 0
        elif action == "data":
            code = run_logged(
                [
                    sys.executable,
                    "-c",
                    (
                        "import daily_paper, update_equity_data\n"
                        "if not daily_paper.acquire_run_lock():\n"
                        "    print('another run is active')\n"
                        "    raise SystemExit(0)\n"
                        "try:\n"
                        "    update_equity_data.main()\n"
                        "finally:\n"
                        "    daily_paper.release_run_lock()\n"
                    ),
                ]
            )
        elif action == "paper":
            code = run_logged([sys.executable, str(CONSOLE / "daily_paper.py")])
        elif action == "forward":
            run_forward_update()
            code = 0
        elif action == "note":
            latest = read_latest()
            if not latest or not latest.get("session"):
                raise RuntimeError("还没有模拟盘结果，不能写笔记")
            status = daily_paper.write_note(latest, model=model)
            remember_note(latest["session"], status)
            job_line(f"note {status}")
            code = 0 if status == "ok" else 1
        else:
            raise RuntimeError("未知动作")
        with JOB_LOCK:
            JOB["state"] = "ok" if code == 0 else "error"
            JOB["finished"] = datetime.now().isoformat(timespec="seconds")
            if code != 0 and not JOB["message"]:
                JOB["message"] = f"退出码 {code}"
    except Exception as error:
        emit(public_error(error))
        if action == "forward":
            try:
                forward_paper.record_error(public_error(error))
            except Exception:
                pass
        with JOB_LOCK:
            JOB["state"] = "error"
            JOB["message"] = public_error(error)
            JOB["finished"] = datetime.now().isoformat(timespec="seconds")


def start_job(action: str, model: str) -> tuple[int, dict]:
    if action not in {"research", "signal", "refresh", "review", "data", "paper", "note", "forward", "qd_factor"}:
        return 400, {"error": "未知动作"}
    if model not in daily_paper.MODELS:
        return 400, {"error": "模型不在允许名单里"}
    with JOB_LOCK:
        if JOB["state"] == "running":
            return 409, job_snapshot()
        JOB["state"] = "running"
        JOB["action"] = action
        JOB["message"] = "已开始"
        JOB["lines"] = []
        JOB["started"] = datetime.now().isoformat(timespec="seconds")
        JOB["finished"] = ""
    threading.Thread(target=worker, args=(action, model), daemon=False).start()
    return 202, job_snapshot()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        text = fmt % args
        if text.startswith('"GET /api/') and " 200 " in text:
            return
        emit(text)

    def send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_bytes(self, body: bytes, content_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        try:
            if path == "/favicon.ico":
                self.send_response(204)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path in ("/", "/index.html"):
                self.send_bytes((CONSOLE / "index.html").read_bytes(), "text/html; charset=utf-8")
                return
            if path.startswith("/fonts/"):
                name = path.rsplit("/", 1)[-1]
                if name not in FONTS:
                    self.send_error(404)
                    return
                self.send_bytes((CONSOLE / "fonts" / name).read_bytes(), FONTS[name])
                return
            if path == "/api/health":
                self.send_json({"ok": True})
                return
            if path == "/api/status":
                self.send_json(status_payload())
                return
            if path == "/api/live/status":
                self.send_json(live_trading.status())
                return
            if path == "/api/live/chart":
                query = parse_qs(urlparse(self.path).query)
                try:
                    payload = schwab_market_data.chart_history(
                        (query.get("symbol") or [""])[0],
                        (query.get("interval") or ["daily"])[0],
                    )
                    self.send_json(payload)
                except schwab_market_data.SchwabMarketDataError as error:
                    status = 401 if "授权" in str(error) else 502
                    self.send_json({"error": str(error)}, status)
                return
            if path == "/api/intraday/status":
                self.send_json(intraday_engine.status())
                return
            if path == "/api/books":
                self.send_json(load_books())
                return
            if path == "/api/learn":
                self.send_json(load_learn())
                return
            if path == "/api/note":
                self.send_json(note_payload())
                return
            if path == "/api/models":
                self.send_json(models_payload())
                return
            if path == "/api/research":
                self.send_json(research_payload())
                return
            if path == "/api/quantdinger-factor":
                self.send_json(quantdinger_factor_payload())
                return
            if path == "/api/backtest":
                self.send_json(backtest_payload())
                return
            if path == "/api/signal":
                self.send_json(signal_payload())
                return
            if path == "/api/review":
                self.send_json(review_payload())
                return
            if path == "/api/usage":
                self.send_json(deepseek_service.usage())
                return
            if path == "/api/logs":
                self.send_json(logs_payload())
                return
            self.send_error(404)
        except Exception as error:
            emit(public_error(error))
            self.send_json({"error": public_error(error)}, 500)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        live_paths = {
            "/api/live/initialize",
            "/api/live/plan",
            "/api/live/submit",
            "/api/live/automation",
            "/api/intraday/start",
            "/api/intraday/stop",
        }
        if path not in live_paths and path != "/api/jobs":
            self.send_error(404)
            return
        if path in live_paths:
            origin = urlparse(self.headers.get("Origin", ""))
            if origin.scheme != "http" or origin.hostname not in {"127.0.0.1", "localhost"}:
                self.send_json({"error": "实盘请求必须来自本机控制台"}, 403)
                return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length > 8192:
            self.send_json({"error": "请求过大"}, 400)
            return
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            self.send_json({"error": "请求不是 JSON"}, 400)
            return
        if not isinstance(body, dict):
            self.send_json({"error": "请求不是对象"}, 400)
            return
        try:
            if path == "/api/live/initialize":
                self.send_json(live_trading.initialize())
            elif path == "/api/live/plan":
                self.send_json(live_trading.plan(body.get("capitalUsd")))
            elif path == "/api/live/submit":
                self.send_json(live_trading.submit(
                    str(body.get("planId") or ""),
                    str(body.get("confirmation") or ""),
                ))
            elif path == "/api/live/automation":
                intraday = intraday_engine.status()
                runtime = {
                    "running": intraday.get("running"),
                    "deepseek_configured": (intraday.get("deepseek") or {}).get("configured"),
                }
                self.send_json(live_trading.configure_automation(body, runtime))
            elif path == "/api/intraday/start":
                self.send_json(intraday_engine.start())
            elif path == "/api/intraday/stop":
                self.send_json(intraday_engine.stop())
            else:
                action = str(body.get("action") or "")
                model = str(body.get("model") or "deepseek-flash")
                status, payload = start_job(action, model)
                self.send_json(payload, status)
        except live_trading.LiveTradingError as error:
            self.send_json({"error": str(error)}, error.status_code)
        except intraday_engine.IntradayError as error:
            self.send_json({"error": str(error)}, 409)
        except Exception as error:
            self.send_json({"error": public_error(error)}, 500)


def main() -> int:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError as error:
        emit(f"bind failed {error}")
        return 1
    emit(f"listening http://{HOST}:{PORT}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        emit("stopped")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
