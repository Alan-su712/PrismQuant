"""内核模块契约检查器测试：仓库自身通过、违规 fixture 被抓、未知模块被抓。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "check_module_contracts.py"


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_module_contracts", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_repo_passes_contracts() -> None:
    checker = _load_checker()
    report = checker.check(REPO_ROOT)
    assert report["ok"] is True, report["violations"][:10]
    assert report["modules"] > 100


def _write_pkg(root: Path, rel: str, source: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


def test_reverse_dependency_detected(tmp_path: Path) -> None:
    checker = _load_checker()
    _write_pkg(tmp_path, "quant_system/__init__.py", "")
    _write_pkg(tmp_path, "quant_system/data/__init__.py", "")
    _write_pkg(tmp_path, "quant_system/dashboard/__init__.py", "")
    _write_pkg(tmp_path, "quant_system/data/bad.py", "from quant_system.dashboard import x\n")
    report = checker.check(tmp_path)
    assert report["ok"] is False
    kinds = {(v["kind"], v["file"]) for v in report["violations"]}
    assert ("reverse-dependency", str(Path("quant_system/data/bad.py"))) in kinds


def test_unknown_module_detected(tmp_path: Path) -> None:
    checker = _load_checker()
    _write_pkg(tmp_path, "quant_system/__init__.py", "")
    _write_pkg(tmp_path, "quant_system/demo/__init__.py", "from quant_system.nope import thing\n")
    report = checker.check(tmp_path)
    assert any(v["kind"] == "unknown-module" for v in report["violations"])


def test_forbidden_main_import_detected(tmp_path: Path) -> None:
    checker = _load_checker()
    _write_pkg(tmp_path, "quant_system/__init__.py", "")
    _write_pkg(tmp_path, "quant_system/__main__.py", "")
    _write_pkg(tmp_path, "quant_system/demo/__init__.py", "import quant_system.__main__\n")
    report = checker.check(tmp_path)
    assert any(v["kind"] == "forbidden-target" for v in report["violations"])
