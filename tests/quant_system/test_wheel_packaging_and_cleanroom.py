"""Commercial Wheel archive integrity & cleanroom cold-start SLA gate tests."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

import pytest

from quant_system.dashboard.server import create_server
from quant_system.research_os.overfit_metrics import compute_deflated_sharpe_ratio, score_parameter_plateau
from quant_system.strategy import dynamic_universe


def _setuptools_supports_pep639() -> bool:
    try:
        import setuptools

        major = int(str(getattr(setuptools, "__version__", "0")).split(".", 1)[0])
        return major >= 77
    except Exception:  # noqa: BLE001
        return False


def _import_setuptools_build_meta():
    try:
        import setuptools.build_meta as build_meta

        return build_meta if _setuptools_supports_pep639() else None
    except ModuleNotFoundError:
        base = Path(sys.base_prefix)
        candidates = [
            base / "Lib" / "site-packages",
            base / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages",
        ]
        for cand in candidates:
            if cand.is_dir() and str(cand) not in sys.path:
                sys.path.append(str(cand))
        try:
            import setuptools.build_meta as build_meta

            return build_meta if _setuptools_supports_pep639() else None
        except ModuleNotFoundError:
            return None


def test_wheel_packaging_archive_integrity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify wheel build packages all critical commercial artifacts."""
    repo_root = Path(__file__).resolve().parents[2]
    build_dir = repo_root / "build"
    egg_info_dir = repo_root / "prismquant_os.egg-info"
    had_build = build_dir.exists()
    had_egg_info = egg_info_dir.exists()

    build_meta = _import_setuptools_build_meta()
    monkeypatch.chdir(repo_root)

    try:
        if build_meta is not None:
            whl_filename = build_meta.build_wheel(str(tmp_path))
            whl_path = tmp_path / whl_filename
        else:
            import os

            clean_env = {
                k: v for k, v in os.environ.items()
                if k.lower() not in {"http_proxy", "https_proxy", "all_proxy"}
            }
            proc = subprocess.run(
                [sys.executable, "-m", "build", "--wheel", "--outdir", str(tmp_path)],
                cwd=str(repo_root),
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
            assert proc.returncode == 0, f"python -m build --wheel failed: {proc.stdout}\n{proc.stderr}"
            whls = sorted(tmp_path.glob("*.whl"))
            assert len(whls) == 1, f"Expected 1 built wheel, found {whls}"
            whl_path = whls[0]
            whl_filename = whl_path.name
        assert whl_path.is_file(), f"Expected built wheel at {whl_path}"
        assert whl_filename.endswith(".whl")

        with zipfile.ZipFile(whl_path, "r") as zf:
            names = set(zf.namelist())

        required_members = (
            "quant_system/dashboard/index.html",
            "quant_system/dashboard/styles.css",
            "quant_system/dashboard/i18n.js",
            "quant_system/dashboard/app_core.js",
            "quant_system/dashboard/app_panels.js",
            "quant_system/dashboard/locales/de.json",
            "quant_system/dashboard/locales/es.json",
            "quant_system/dashboard/locales/fr.json",
            "quant_system/dashboard/locales/ja.json",
            "quant_system/dashboard/locales/ko.json",
            "quant_system/research_os/data/falsification_ledger.json",
            "quant_system/research_os/data/trials_summary.json",
            "quant_system/security/release_keys.json",
            "quant_system/prism_core/alpha_x/queue_sim.py",
            "quant_system/research_os/overfit_metrics.py",
            "prismquant/__main__.py",
        )
        for member in required_members:
            assert member in names, f"Missing required wheel member: {member}"
    finally:
        if not had_build and build_dir.exists():
            shutil.rmtree(build_dir, ignore_errors=True)
        if not had_egg_info and egg_info_dir.exists():
            shutil.rmtree(egg_info_dir, ignore_errors=True)


def test_cleanroom_cold_start_http_sla(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify pure empty-dir cold start serves /api/status, /api/risk/overview, and /api/research/overview in <3.0s."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(dynamic_universe, "DYNAMIC_UNIVERSE_PATH", tmp_path / "dynamic_universe.json")
    monkeypatch.setattr(dynamic_universe, "BT_BAR_CACHE_DIR", tmp_path / "cache" / "bars")

    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper" / "ledger.json",
        live_ledger_path=tmp_path / "live" / "ledger.json",
        validation_path=tmp_path / "paper_validation.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        logs_dir=tmp_path / "logs",
        risk_radar_path=tmp_path / "risk_radar.json",
        h19_watchlist_path=tmp_path / "h19_watchlist.json",
        options_snapshots_dir=tmp_path / "options_snapshots",
        evolution_report_path=tmp_path / "evolution_report.json",
        alpha_state_path=tmp_path / "alpha_state.json",
        genome_path=tmp_path / "evolved_genome.json",
        runtime_config_path=tmp_path / "runtime_config.json",
        secrets_path=tmp_path / "secrets.json",
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_port}"

    try:
        t0 = time.perf_counter()
        with urllib.request.urlopen(f"{base}/api/status", timeout=5) as resp:
            dt_status = time.perf_counter() - t0
            assert resp.status == 200
            status_payload = json.loads(resp.read().decode("utf-8"))
        assert dt_status < 3.0, f"/api/status took {dt_status:.3f}s (>= 3.0s)"
        assert "system" in status_payload

        t1 = time.perf_counter()
        with urllib.request.urlopen(f"{base}/api/risk/overview", timeout=5) as resp:
            dt_risk = time.perf_counter() - t1
            assert resp.status == 200
            risk_payload = json.loads(resp.read().decode("utf-8"))
        assert dt_risk < 3.0, f"/api/risk/overview took {dt_risk:.3f}s (>= 3.0s)"
        assert "overall" in risk_payload and "meters" in risk_payload

        t2 = time.perf_counter()
        with urllib.request.urlopen(f"{base}/api/research/overview", timeout=5) as resp:
            dt_research = time.perf_counter() - t2
            assert resp.status == 200
            research_payload = json.loads(resp.read().decode("utf-8"))
        assert dt_research < 3.0, f"/api/research/overview took {dt_research:.3f}s (>= 3.0s)"
        assert research_payload.get("ok") is True
        assert "preset_factors" in research_payload
    finally:
        srv.shutdown()
        srv.server_close()


def test_overfit_metrics_cold_start_speed() -> None:
    """Verify overfit_metrics pure-math DSR and plateau scoring complete instantaneously on cold start."""
    t0 = time.perf_counter()
    dsr = compute_deflated_sharpe_ratio(1.15, n_obs=1260, n_trials=36)
    plateau = score_parameter_plateau([0.92, 0.94, 0.95, 0.93, 0.91])
    dt = time.perf_counter() - t0
    assert dt < 0.2
    assert 0.0 <= dsr["dsr_prob"] <= 1.0
    assert plateau["status"] == "ROBUST_PLATEAU"
