"""与桌面共用的本机脱敏研究报告。只接收三个固定文件，不读账户或原始账本。"""

import hashlib
import json
import os
import stat
import unicodedata
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

GROUPS = {"us": "美股", "crypto": "加密市场", "prediction": "预测市场"}
STATES = {"observing": "观察中", "rejected": "未通过", "insufficient": "证据不足",
          "isolated": "隔离验证", "reference": "参考"}


def _require(ok):
    if not ok:
        raise ValueError("研究报告未通过核验")


def _fields(obj, keys):
    _require(isinstance(obj, dict) and set(obj) == set(keys.split()))


def _unique(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def _text(value, size):
    _require(isinstance(value, str) and 0 < len(value) <= size and value.strip() == value
             and all(unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in value))


def _items(items, key, count, length):
    _require(isinstance(items, list) and 1 <= len(items) <= count)
    seen = set()
    for item in items:
        _require(isinstance(item, dict))
        _text(item.get(key), length)
        _require(item[key] not in seen)
        seen.add(item[key])
        yield item


def _check_rows(case):
    _fields(case, "name period note columns rows")
    _text(case["period"], 58)
    _text(case["note"], 148)
    cols, rows = case["columns"], case["rows"]
    _require(isinstance(cols, list) and 2 <= len(cols) <= 10)
    for col in cols:
        _text(col, 18)
    _require(len(set(cols)) == len(cols))
    for row in _items(rows, "label", 24, 20):
        _fields(row, "label unit digits values" + (" sum" if "sum" in row else ""))
        _text(row["unit"], 8)
        _require(type(row["digits"]) is int and 0 <= row["digits"] <= 8)
        values = row["values"]
        _require(isinstance(values, list) and len(values) == len(cols))
        for v in values:
            if v is not None:
                _require(type(v) in (int, Decimal) and Decimal(v).copy_abs() <= 10**12
                         and Decimal(v).as_tuple().exponent >= -12)
    checked = False
    for row in rows:
        terms = row.get("sum")
        if terms is None:
            continue
        _require(isinstance(terms, list) and 2 <= len(terms) <= len(rows))
        _require(all(type(t) is int and 0 < abs(t) <= len(rows) for t in terms))
        _require(len(set(map(abs, terms))) == len(terms) and any(v is not None for v in row["values"]))
        parts = [rows[abs(t)-1] for t in terms]
        _require(all(p.get("sum") is None and p["unit"] == row["unit"] for p in parts))
        for i, actual in enumerate(row["values"]):
            values = [p["values"][i] for p in parts]
            if None in values:
                _require(actual is None)
            else:
                total = sum(v if t > 0 else -v for t, v in zip(terms, values))
                _require(actual is not None and abs(total-actual) <= Decimal("0.5").scaleb(-row["digits"]))
        checked = True
    return checked


def _regular(path):
    info = path.lstat()
    _require(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return info.st_mode


def load_report(group):
    _require(group in GROUPS)
    root = Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else Path.home() / ".local" / "share"
    folder = root / "PrismQuant" / "research-lab"
    _require(stat.S_ISDIR(_regular(folder)))

    def read(name, limit):
        path = folder / name
        _require(stat.S_ISREG(_regular(path)))
        with path.open("rb") as f:
            data = f.read(limit + 1)
        _require(0 < len(data) <= limit)
        return data

    index = json.loads(read("manifest.json", 1024), object_pairs_hook=_unique)
    _fields(index, "version us crypto prediction")
    raw = read(group + ".json", 256 * 1024)
    _require(isinstance(index[group], str) and hashlib.sha256(raw).hexdigest() == index[group].lower())
    data = json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique)
    _fields(data, "version group as_of_utc studies")
    _require(all(type(x["version"]) is int and x["version"] == 1 for x in (index, data)) and data["group"] == group)
    stamp = data["as_of_utc"]
    _text(stamp, 20)
    _require(len(stamp) == 20 and datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
             <= datetime.now(timezone.utc))
    verified = False
    for study in _items(data["studies"], "name", 6, 22):
        _fields(study, "name status finding limit source cases")
        _require(isinstance(study["status"], str) and study["status"] in STATES)
        for k, length in (("finding", 90), ("limit", 125), ("source", 110)):
            _text(study[k], length)
        for case in _items(study["cases"], "name", 32, 32):
            verified |= _check_rows(case)
    _require(verified)
    return json.loads(raw)
