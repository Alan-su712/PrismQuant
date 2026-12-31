"""美股研究专用单次提案。直接运行只看状态，加 --request 才允许付费。"""
import getpass
import http.client
import json
import math
import os
import sys
import warnings
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

MODEL = "kimi-k2.7-code"
ROOT = Path.home() / ".prismquant" / "research" / "kimi-k27-once"
# 计价单位为一千万分之一元。按未缓存输入每百万 6.50 元、输出 27 元预留。
LIMIT = 1_000_000
MAX_IN, MAX_OUT = 2048, 2560
PRO, PRO_LIMIT, PRO_OUT = "kimi-k3.1-pro", 5_000_000, 6144
PROMPT = """只给选股假设，不预测具体证券。输入编号 0 至 4 依次为过去一日收益、过去五日收益、成交量、收盘价、非流动性。
对以下十三对输入按顺序各提一种量价因子。偏好量纲可比、抗异常且不同的结构，不要把相同的相关性相减。
(0,1),(0,2),(0,3),(0,4),(1,2),(1,3),(1,4),(2,3),(2,4),(3,4),(2,0),(4,1),(3,2)。
只输出 JSON 对象，唯一字段 rows 是十三行数组，每行四个整数，依次表示左变换、右变换、合并、方向。
变换 0 均值，1 标准差，2 差分，3 标准化，4 指数均值，5 与另一输入的滚动相关。统一使用过去的窗口。
合并 0 加，1 减，2 乘。方向 0 正向，1 取反。不要输出解释或程序。"""


class Stop(Exception):
    """仅带程序预先写好的提示。"""


def today():
    return datetime.now(timezone(timedelta(hours=8))).date()


def ask_key():
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise Stop("请在自己的交互窗口里输入密钥，禁止重定向。")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        value = getpass.getpass("请粘贴中国区开放平台密钥后回车，输入不显示，也不保存。").strip()
    if not value or not value.isascii() or not value.isprintable() or " " in value:
        raise Stop("没有读到有效输入，已停止。")
    return value


def distinct(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise Stop("应答有重复字段。")
    return obj


def request(path, secret, body=None):
    # 固定中国区主机，禁用跳转、重试、第三方转发和自动模型切换。
    conn = http.client.HTTPSConnection("api.moonshot.cn", timeout=120 if path == "chat/completions" else 15)
    try:
        data = json.dumps(body, ensure_ascii=False).encode() if body else None
        conn.request("POST" if data else "GET", "/v1/" + path, body=data,
                     headers={"Authorization": "Bearer " + secret, "Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status in (401, 403):
            raise Stop("平台未授权。请核对中国区密钥和项目权限。")
        if response.status != 200:
            raise Stop(f"平台返回状态码 {response.status}，已停止。")
        raw = response.read(131073)
        if len(raw) > 131072:
            raise Stop("应答过长，已停止。")
        reply = json.loads(raw, object_pairs_hook=distinct)
        if not isinstance(reply, dict) or "error" in reply:
            raise Stop("平台返回错误或无效数据，已停止。")
        return reply
    finally:
        conn.close()


def receipt(model, rows, inputs, outputs, pro=False):
    cap = PRO_OUT if pro else MAX_OUT
    if model != (PRO if pro else MODEL) or not isinstance(rows, list) or len(rows) != 13:
        raise Stop("型号或提案条数不符。")
    for row in rows:
        if not isinstance(row, list) or len(row) != 4 or any(type(v) is not int or not 0 <= v < n for v, n in zip(row, (6, 6, 3, 2), strict=True)):
            raise Stop("提案含未许可的选择。")
    if type(inputs) is not int or type(outputs) is not int or not (0 < inputs <= MAX_IN and 0 < outputs <= cap):
        raise Stop("返回用量超出预期，请人工核对账单。")
    return dict(model=model, rows=rows, prompt_tokens=inputs, completion_tokens=outputs, cost_units=cost(inputs, outputs, pro))


def save_once(path, data):
    # 独占创建并刷盘。中断、损坏或超时都不能释放已预留的名额。
    with path.open("x", encoding="utf8") as f:
        json.dump(data, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())


def cost(inputs, outputs, pro):
    # K3.1 Pro 按五分钟写入或未命中输入每百万 13 元、输出 68 元估算。
    return inputs*130 + outputs*680 if pro else inputs*65 + outputs*270


def pro_dir():
    return ROOT.parent / "kimi-k31-pro-once"


def can_submit():
    return valid_date() and not any((pro_dir()/p).exists() for p in ("reserved.json","outcome.json","result.json"))


def valid_date():
    return date(2026, 12, 27) <= today() <= date(2026, 12, 31)


def cached(pro=False):
    folder = pro_dir() if pro else ROOT
    rec = json.loads((folder / "result.json").read_text("utf8"), object_pairs_hook=distinct)
    first = json.loads((folder / "reserved.json").read_text("utf8"), object_pairs_hook=distinct)
    if first["model"] != (PRO if pro else MODEL) or first["reserved_units"] != (PRO_LIMIT if pro else LIMIT):
        raise Stop("预留记录不完整。")
    valid = receipt(rec["model"], rec["rows"], rec["prompt_tokens"], rec["completion_tokens"], pro)
    if valid != rec:
        raise Stop("本地结果与记录不一致，禁止重新请求。")
    return valid


def generate(secret, status, pro=False):
    model, limit, cap, folder = (PRO, PRO_LIMIT, PRO_OUT, pro_dir()) if pro else (MODEL, LIMIT, MAX_OUT, ROOT)
    status("正在核对账户的型号权限")
    models = request("models", secret)["data"]
    if not any(m["id"] == model for m in models):
        raise Stop("账户没有列出指定型号。未改用其他模型。")
    status("正在检查可用额度")
    balance = request("users/me/balance", secret)["data"]["available_balance"]
    if type(balance) not in (float, int) or not math.isfinite(balance) or balance < limit/10_000_000:
        raise Stop("可用人民币额度不足或无法核实。")
    status("正在核算输入长度")
    prompt = {"model": model, "messages": [{"role": "user", "content": PROMPT}]}
    size = request("tokenizers/estimate-token-count", secret, prompt)["data"]["total_tokens"]
    if type(size) is not int or not 0 < size <= MAX_IN - 512:
        raise Stop("无法核实输入长度或超过预留范围。")
    if not valid_date() or cost(MAX_IN, cap, pro) > limit:
        raise Stop("价格复核期已过或费用超限。")
    folder.mkdir(parents=True, exist_ok=True)
    save_once(folder/"reserved.json", dict(model=model, day=today().isoformat(), reserved_units=limit, estimate=size))
    status("正在生成 13 条提案，请保持窗口打开")
    report = {"status": "network"}
    try:
        payload = dict(prompt, stream=False, max_completion_tokens=cap, response_format={"type": "json_object"})
        if pro:
            payload["reasoning_effort"] = "low"
        reply = request("chat/completions", secret, payload)
        report["status"] = "usage"
        usage = reply["usage"]
        a, b = usage["prompt_tokens"], usage["completion_tokens"]
        if not all(type(x) is int and x >= 0 for x in (a,b,usage["total_tokens"])) or a+b != usage["total_tokens"]:
            raise Stop("用量核对失败。")
        report.update(prompt_tokens=a, completion_tokens=b, cost_units=cost(a,b,pro), status="format")
        if len(reply["choices"]) != 1:
            raise Stop("没有收到唯一的提案。")
        choice = reply["choices"][0]
        if choice["finish_reason"] == "length":
            report["status"] = "length"
            raise Stop("模型用完输出额度，提案不完整。")
        if choice["finish_reason"] != "stop":
            raise Stop("模型未完成提案。")
        content = choice["message"]["content"].strip()
        if content.startswith("```json\n") and content.endswith("```"):
            content = content[8:-3]
        parsed = json.loads(content, object_pairs_hook=distinct)
        if not isinstance(parsed, dict) or set(parsed) != {"rows"}:
            raise Stop("模型返回了约定外的内容。")
        result = receipt(reply["model"], parsed["rows"], a, b, pro)
        report["status"] = "write"
        save_once(folder / "result.json", result)
        report["status"] = "ok"
        return result
    finally:
        if pro:
            save_once(folder / "outcome.json", report)


def manual(secret, status):
    try:
        if (pro_dir() / "result.json").exists():
            return cached(True)
        if not can_submit() or PRO_LIMIT > 5_000_000 or cost(MAX_IN, PRO_OUT, True) > PRO_LIMIT:
            raise Stop("名额已使用、价格复核期已过或预算不足。")
        if not secret or not secret.isascii() or not secret.isprintable() or " " in secret:
            raise Stop("请粘贴新的中国区密钥。")
        return generate(secret, status, True)
    except Stop:
        raise
    except FileExistsError:
        raise Stop("已有窗口申请过这次提案。") from None
    except (OSError, http.client.HTTPException):
        raise Stop("连接中断或无法写入记录。请检查本机状态。") from None
    except Exception:
        raise Stop("账户或提案格式无法核对。未保存不完整的提案。") from None


def propose():
    if not valid_date() or 65 * MAX_IN + 270 * MAX_OUT > LIMIT or LIMIT > 1_000_000:
        raise Stop("价格复核期已过或本次预算不足。")
    return generate(ask_key(), lambda _: None)


def main(args):
    if args not in ([], ["--request"]):
        print("只接受 --request 开关，不要把密钥放在命令里。")
        return 2
    try:
        if (ROOT / "result.json").exists():
            result = cached()
            print("本地已有提案，未联网。")
        elif (ROOT / "reserved.json").exists():
            raise Stop("已有预留记录，未重发。")
        elif not args:
            print("尚未请求。单次预留 0.10 元，只发固定通用字段和公式规则。")
            return 0
        else:
            print("仅请求一次常规版 Kimi K2.7 Code。预留 0.10 元。空回车取消。")
            result = propose()
        print(f"已保留 13 条提案，按未缓存标价估算 {result['cost_units']/10_000_000:.7f} 元。最终以平台账单为准。")
        return 0
    except Stop as err:
        print(str(err))
    except (Exception, KeyboardInterrupt):
        print("输入、连接、应答或本地记录无法核实。")
    if (ROOT / "reserved.json").exists():
        print("已有预留名额。请核对平台账单，不会自动重发。")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
