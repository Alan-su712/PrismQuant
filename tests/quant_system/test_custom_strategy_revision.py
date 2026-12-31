"""仅用临时目录和合成源码，验证策略删除与列表中的同一版文件绑定。"""

import hashlib
import json
import os
from types import SimpleNamespace

import pytest


SOURCE = """STRATEGY_META = {"id": "custom_review", "name": "合成"}
def compute_target_weights(bars, held, params=None):
    return {}
# 仅限合成测试甲
""".encode()


@pytest.fixture
def local(tmp_path, monkeypatch):
    from quant_system.strategy import custom_loader as loader

    folder = tmp_path / "user_strategies"
    folder.mkdir()
    monkeypatch.setattr(loader, "USER_STRATEGIES_DIR", folder)
    from quant_system.dashboard import routes_trading_settings as route
    from quant_system.strategy import registry

    saved = dict(registry.STRATEGY_REGISTRY)
    monkeypatch.setattr(loader, "_CUSTOM_IDS", set(loader._CUSTOM_IDS))
    for name in ("_LAST_LOADED_META", "_LAST_REJECTED_META"):
        monkeypatch.setattr(loader, name, [])
    server = SimpleNamespace(runtime_config_path=tmp_path / "unused.json")
    file = folder / "review.py"
    file.write_bytes(SOURCE)
    replies = []
    handler = SimpleNamespace(_send_json=lambda obj, status: replies.append((status, obj)))

    def listing():
        assert route.handle_trading_get(handler, server, "/api/strategies/custom", {})
        status, data = replies.pop()
        assert status == 200
        return data

    def delete(**body):
        assert route.handle_trading_post(handler, server, "/api/strategies/custom/delete",
                                         {"strategy_id": "custom_review", **body})
        return replies.pop()

    try:
        row, = listing()["loaded"]
        yield file, {"file": row["file"], "revision": row.get("revision", "0" * 32)}, listing, delete
    finally:
        registry.STRATEGY_REGISTRY.clear()
        registry.STRATEGY_REGISTRY.update(saved)


def test_catalog_revision_is_local_and_opaque(local, monkeypatch):
    from quant_system.strategy import custom_loader as loader

    file, expected, listing, delete = local
    (file.parent / "bad.py").write_text("import synthetic_private_module", encoding="utf8")
    catalog = listing()
    row, = catalog["loaded"]
    assert row["revision"] == expected["revision"] and row["revision"]
    assert catalog["rejected_count"] == 1
    text = json.dumps(catalog, ensure_ascii=False)
    for value in (file.parent.parent.name, "仅限合成测试甲", "synthetic_private_module", hashlib.sha256(SOURCE).hexdigest()):
        assert value not in text
    monkeypatch.setattr(loader, "_REVISION_KEY", os.urandom(32))
    assert listing()["loaded"][0]["revision"] != row["revision"]
    assert delete(expected=expected)[0] == 409 and file.read_bytes() == SOURCE


@pytest.mark.parametrize("expected_on", [True, False])
def test_matching_and_legacy_delete(local, expected_on):
    file, expected, _, delete = local
    status, reply = delete(**({"expected": expected} if expected_on else {}))
    assert status == 200 and reply["deleted"] == "custom_review"
    assert not file.exists() and not reply["custom"]["loaded"]


@pytest.mark.parametrize("change", ["in_place", "replace", "same_bytes", "reloaded", "moved", "duplicate", "missing"])
def test_replacement_never_deleted(local, change):
    file, expected, listing, delete = local
    times = file.stat()
    changed = SOURCE.replace("甲".encode(), "乙".encode())
    if change == "missing":
        file.rename(file.with_suffix(".old"))
    elif change in {"duplicate", "moved"}:
        other = file.with_name("copy.py")
        other.write_bytes(SOURCE)
        if change == "moved":
            file.rename(file.with_suffix(".old"))
        listing()
    else:
        dest = file if change == "in_place" else file.with_suffix(".new")
        dest.write_bytes(SOURCE if change == "same_bytes" else changed)
        os.utime(dest, ns=(times.st_atime_ns, times.st_mtime_ns))
        if dest != file:
            dest.replace(file)
        assert file.stat().st_mtime_ns == times.st_mtime_ns and file.stat().st_size == times.st_size
        if change == "reloaded":
            listing()

    def content():
        return {p.name: p.read_bytes() for p in file.parent.iterdir()}

    before = content()
    status, data = delete(expected=expected)
    assert status == 409 and not data["ok"]
    assert content() == before


@pytest.mark.parametrize("bad", [None, [], {}, {"file": "review.py"}, {"revision": "old"},
                                 {"file": "review.py", "revision": False}])
def test_incomplete_guard_never_falls_back_to_unconditional_delete(local, bad):
    file, _, _, delete = local
    assert delete(expected=bad)[0] == 400
    assert file.read_bytes() == SOURCE


def test_upload_replaces_reviewed_bytes_even_when_content_matches(local):
    from quant_system.strategy import registry

    file, _, listing, delete = local
    file.write_text(SOURCE.decode(), encoding="utf8")
    original = file.read_bytes()
    old = {k: v for k, v in listing()["loaded"][0].items() if k in ("file", "revision")}
    status, saved = registry.save_user_strategy(file.name, SOURCE.decode(), user_dir=file.parent)
    assert status == 200
    current, = listing()["loaded"]
    assert saved["strategy"] == current
    assert delete(expected=old)[0] == 409 and file.read_bytes() == original
    guard = {k: current[k] for k in ("file", "revision")}
    assert delete(expected=guard)[0] == 200 and not file.exists()


def test_concurrent_replacement_during_last_read(local, monkeypatch):
    from pathlib import Path

    file, expected, _, delete = local
    other = file.with_suffix(".new")
    other.write_bytes(SOURCE)
    stamp = file.stat()
    os.utime(other, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    original = Path.open

    def replace(path, *args, **kwargs):
        if path == file and other.exists():
            other.replace(file)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", replace)
    assert delete(expected=expected)[0] == 409
    assert not other.exists() and file.read_bytes() == SOURCE


@pytest.mark.parametrize("field,value", [("file", "other.py"), ("revision", "outdated")])
def test_both_fields_must_match(local, field, value):
    file, expected, _, delete = local
    assert delete(expected={**expected, field: value})[0] == 409
    assert file.read_bytes() == SOURCE


@pytest.mark.parametrize("change", ["overwrite", "replace", "same_content", "replacement_race", "read_failure", "late_write"])
def test_save_after_version_check_preserves_the_actual_file(local, monkeypatch, change):
    from quant_system.strategy import custom_loader as loader

    file, expected, _, delete = local
    read = loader._read_strategy_version
    updated = SOURCE if change == "same_content" else SOURCE.replace("甲".encode(), "乙".encode())
    newer = SOURCE.replace("甲".encode(), "丙".encode())
    stamp = file.stat()

    def during_delete(path):
        if path != file and change == "read_failure":
            raise OSError("合成暂存件读取失败")
        result = read(path)
        if path == file and change not in {"read_failure", "late_write"}:
            # 模拟独立编辑器在旧版本核对后写回，并保留相同长度、相同修改时间。
            temp = file if change == "overwrite" else file.with_suffix(".new")
            temp.write_bytes(updated)
            os.utime(temp, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            if temp != file:
                temp.replace(file)
        elif path != file and change == "late_write":
            path.write_bytes(updated)
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        elif path != file and change == "replacement_race":
            file.write_bytes(newer)
        return result

    monkeypatch.setattr(loader, "_read_strategy_version", during_delete)
    status, reply = delete(expected=expected)
    assert status == 409 and not reply["ok"]
    if change == "replacement_race":
        assert file.read_bytes() == newer and reply["recovery_required"] is True
        extra, = (p for p in file.parent.iterdir() if p != file)
        assert extra.read_bytes() == updated and extra.suffix != ".py"
        assert extra.name not in str(reply) and file.parent.parent.name not in str(reply)
    else:
        assert file.read_bytes() == (SOURCE if change == "read_failure" else updated)
        assert list(file.parent.iterdir()) == [file]


@pytest.mark.parametrize("kind", ["directory", "hardlink"])
@pytest.mark.parametrize("guarded", [True, False])
def test_delete_rejects_nonexclusive_file(local, kind, guarded):
    file, expected, _, delete = local
    other = file.with_suffix(".kept")
    if kind == "directory":
        file.rename(other)
        file.mkdir()
    else:
        os.link(file, other)
    assert delete(**({"expected": expected} if guarded else {}))[0] == (409 if guarded else 400)
    assert other.read_bytes() == SOURCE and file.exists()
