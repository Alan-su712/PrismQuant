"""下载 Nasdaq Data Link 已停更的 WIKI 历史日线数据。"""

from __future__ import annotations

import csv
import io
import json
import os
import sys
import time
import zipfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "research" / "data" / "nasdaq_wiki" / "WIKI_PRICES_1996_2018.zip"
API_ENDPOINT = "https://data.nasdaq.com/api/v3/datatables/WIKI/PRICES.json"
START_DATE = "1996-01-01"
END_DATE = "2018-04-11"
WAIT_SECONDS = 10
MAX_WAIT_SECONDS = 1800


def _get_json(url: str) -> dict:
    try:
        with urlopen(Request(url, headers={"User-Agent": "AI QuantAxis research"}), timeout=60) as response:
            return json.loads(response.read())
    except HTTPError as error:
        raise RuntimeError(f"数据接口返回 HTTP {error.code}") from None
    except (URLError, TimeoutError, json.JSONDecodeError):
        raise RuntimeError("数据接口请求失败或返回格式无效") from None


def _export_url(api_key: str) -> str:
    query = urlencode({
        "date.gte": START_DATE,
        "date.lte": END_DATE,
        "qopts.export": "true",
        "api_key": api_key,
    })
    url = f"{API_ENDPOINT}?{query}"
    deadline = time.monotonic() + MAX_WAIT_SECONDS
    while time.monotonic() < deadline:
        payload = _get_json(url)
        export = payload.get("datatable_bulk_download", payload)
        file_info = export.get("file") or {}
        status = file_info.get("status")
        link = file_info.get("link")
        if status == "fresh" and link:
            parsed = urlparse(link)
            if parsed.scheme != "https" or not parsed.hostname or not parsed.hostname.endswith(".s3.amazonaws.com"):
                raise RuntimeError("下载地址未通过来源校验")
            return link
        if status not in {"creating", "regenerating"}:
            raise RuntimeError(f"历史数据导出不可用，状态：{status or '未知'}")
        print("历史数据正在打包，继续等待。", flush=True)
        time.sleep(WAIT_SECONDS)
    raise RuntimeError("历史数据打包等待超时")


def _download(url: str, path: Path) -> None:
    try:
        with urlopen(Request(url, headers={"User-Agent": "AI QuantAxis research"}), timeout=120) as response:
            with path.open("wb") as output:
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
    except HTTPError as error:
        raise RuntimeError(f"历史文件下载返回 HTTP {error.code}") from None
    except (URLError, TimeoutError, OSError):
        raise RuntimeError("历史文件下载失败") from None


def _validate(path: Path) -> None:
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise RuntimeError("下载文件校验失败")
        csv_names = [name for name in archive.namelist() if name.lower().endswith(".csv")]
        if len(csv_names) != 1:
            raise RuntimeError("压缩包内的行情表数量异常")
        with archive.open(csv_names[0]) as stream:
            header = next(csv.reader(io.TextIOWrapper(stream, encoding="utf-8-sig")), [])
        required = {"ticker", "date", "open", "high", "low", "close", "volume", "adj_close"}
        if not required.issubset(set(header)):
            raise RuntimeError("历史行情字段不完整")


def run() -> Path:
    api_key = os.environ.get("NASDAQ_DATA_LINK_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("请先在当前进程中配置 NASDAQ_DATA_LINK_API_KEY")
    if OUTPUT.exists():
        raise RuntimeError("历史压缩包已存在，为避免覆盖而停止")

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    partial = OUTPUT.with_suffix(OUTPUT.suffix + ".part")
    try:
        _download(_export_url(api_key), partial)
        _validate(partial)
        partial.replace(OUTPUT)
    finally:
        partial.unlink(missing_ok=True)

    print(f"历史行情已保存并通过压缩包与字段校验：{OUTPUT}（{OUTPUT.stat().st_size} 字节）")
    return OUTPUT


if __name__ == "__main__":
    try:
        run()
    except RuntimeError as error:
        print(f"下载未完成：{error}", file=sys.stderr)
        raise SystemExit(1)
