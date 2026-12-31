"""研究子进程必须使用本次源码，并在禁用编译时直接使用原有算法。"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from quant_system.research_os import hmm_regime
from quant_system.research_os.edfs.sandbox import _build_appcontainer_bootstrap_cmd


def _package(root: Path, version: str) -> None:
    package = root / "quant_system"
    folder = package / "research_os" / "edfs"
    folder.mkdir(parents=True)
    (package / "__init__.py").write_text(f"version = {version!r}", encoding="utf-8")
    (folder.parent / "__init__.py").touch()
    (folder / "__init__.py").touch()
    (folder / "sandbox.py").write_text(
        "from pathlib import Path\nimport sys\nfrom quant_system import version\n"
        "def _worker_main():\n"
        "    expected = Path(sys.argv[2]) / 'quant_system/research_os/edfs/sandbox.py'\n"
        "    print(version, Path(__file__).resolve() == expected.resolve())\n", encoding="utf-8"
    )


@pytest.mark.parametrize("case", ["normal", "no_listing", "missing", "incomplete", "preloaded"])
def test_worker_uses_only_selected_code(tmp_path: Path, case: str) -> None:
    selected = tmp_path / "研究' 副本"
    older = tmp_path / "older"
    _package(older, "older")
    if case != "missing":
        _package(selected, "selected")
    if case == "incomplete":
        (selected / "quant_system/research_os/edfs/sandbox.py").unlink()
    script, _ = _build_appcontainer_bootstrap_cmd(
        sys.executable, repo_root=selected, no_runtime_dir=tmp_path / "empty"
    )
    # 只在临时目录模拟父目录不可枚举、源码文件可读的环境。
    setup = """
import os, sys
sys.path.insert(0, sys.argv[1])
def restrict(event, args):
    if event == "os.listdir" and args[0] == sys.argv[2]:
        raise PermissionError
if sys.argv[3] == "no_listing":
    sys.addaudithook(restrict)
if sys.argv[3] == "preloaded":
    import quant_system
"""
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", "-c", setup + script, str(older), str(selected), case],
        capture_output=True, timeout=15,
    )
    if case in ("normal", "no_listing"):
        assert result.returncode == 0 and result.stdout.strip() == b"selected True"
    else:
        assert result.returncode != 0 and not result.stdout
        expected = {
            "missing": "FileNotFoundError",
            "incomplete": "ModuleNotFoundError: No module named 'quant_system.research_os.edfs.sandbox'",
            "preloaded": "隔离进程已载入其他项目副本",
        }
        assert expected[case].encode() in result.stderr


def test_disabled_jit_uses_builtin_calculation(monkeypatch: pytest.MonkeyPatch) -> None:
    bars = [dict(t=1609459200 + 3600*i, c=100 + (i*13 % 31), v=1000 + i) for i in range(100)]
    options = dict(train_end=80, causal_only=True, n_iter=6)
    reference = hmm_regime.fit_hmm_regimes(bars, **options)
    monkeypatch.setenv("NUMBA_DISABLE_JIT", "1")
    monkeypatch.setattr(hmm_regime, "_NUMBA_TRIED", False)
    monkeypatch.setattr(hmm_regime, "_NUMBA_KERNELS", None)
    assert hmm_regime._get_numba_kernels() is None
    assert not hmm_regime._NUMBA_TRIED

    result = hmm_regime.fit_hmm_regimes(bars, **options)
    assert result["ok"] and result["regimes"] == reference["regimes"]
    assert result["posteriors"] == reference["posteriors"]
    for row in bars[71:]:
        row["c"] *= 2
    changed = hmm_regime.fit_hmm_regimes(bars, **options)
    assert changed["regimes"][:71] == result["regimes"][:71]
    assert changed["posteriors"][:71] == result["posteriors"][:71]