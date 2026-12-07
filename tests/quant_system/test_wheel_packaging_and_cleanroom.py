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
from quant_system.experimental import overfitting_audit
from quant_system.experimental.lab_service import run_lab_overfit_request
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
            "quant_system/tradfi_kernel/ast_engine.py",
            "quant_system/prism_core/pulse_kernel/microstructure_book.py",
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
    """Verify pure empty-dir cold start serves /api/status, /api/lab/overview, and POST /api/lab/overfit in <3.0s."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(overfitting_audit, "OVERFITTING_AUDIT_PATH", tmp_path / "backtest" / "overfitting_audit_report.json")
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
        with urllib.request.urlopen(f"{base}/api/lab/overview", timeout=5) as resp:
            dt_overview = time.perf_counter() - t1
            assert resp.status == 200
            overview_payload = json.loads(resp.read().decode("utf-8"))
        assert dt_overview < 3.0, f"/api/lab/overview took {dt_overview:.3f}s (>= 3.0s)"
        assert overview_payload.get("ok") is True
        assert "overfit" in overview_payload

        req = urllib.request.Request(
            f"{base}/api/lab/overfit",
            data=json.dumps({"force_run": True}).encode("utf-8"),
            headers={
                "Origin": base,
                "X-PrismQuant-Token": srv.csrf_token,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        t2 = time.perf_counter()
        with urllib.request.urlopen(req, timeout=5) as resp:
            dt_overfit = time.perf_counter() - t2
            assert resp.status == 200
            overfit_payload = json.loads(resp.read().decode("utf-8"))
        assert dt_overfit < 3.0, f"POST /api/lab/overfit took {dt_overfit:.3f}s (>= 3.0s)"
        assert overfit_payload.get("ok") is True
        assert len(overfit_payload["overfit"]["parameter_plateaus"]) == 8
    finally:
        srv.shutdown()
        srv.server_close()


def test_run_lab_overfit_request_fast_cached_and_cold_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify run_lab_overfit_request(force_run=True) completes in <1.0s on both cold start and cached report."""
    monkeypatch.setattr(dynamic_universe, "DYNAMIC_UNIVERSE_PATH", tmp_path / "dynamic_universe.json")
    monkeypatch.setattr(dynamic_universe, "BT_BAR_CACHE_DIR", tmp_path / "cache" / "bars")
    cfg_p = tmp_path / "runtime_config.json"
    h19_p = tmp_path / "h19_watchlist.json"
    missing_rep = tmp_path / "missing_overfit_report.json"

    t0 = time.perf_counter()
    cold_res = run_lab_overfit_request(
        force_run=True,
        runtime_config_path=cfg_p,
        report_path=missing_rep,
        h19_watchlist_path=h19_p,
    )
    dt_cold = time.perf_counter() - t0
    assert dt_cold < 1.0, f"Cold start run_lab_overfit_request(force_run=True) took {dt_cold:.3f}s"
    assert cold_res["ok"] is True
    assert cold_res["data_source"] == "synthetic_fallback_no_parquet"
    assert len(cold_res["parameter_plateaus"]) == 8

    # Cached report: modify plateau score intentionally and confirm fast recomputation refreshes it
    cached_rep = tmp_path / "cached_overfit_report.json"
    seed = dict(cold_res)
    seed.pop("dynamic_universe", None)
    seed["data_source"] = "pre2025_pit_parquet"
    seed["parameter_plateaus"] = [
        {**p, "plateau_score": -1.0} for p in seed["parameter_plateaus"]
    ]
    cached_rep.write_text(json.dumps(seed), encoding="utf-8")

    t1 = time.perf_counter()
    warm_res = run_lab_overfit_request(
        force_run=True,
        runtime_config_path=cfg_p,
        report_path=cached_rep,
        h19_watchlist_path=h19_p,
    )
    dt_warm = time.perf_counter() - t1
    assert dt_warm < 1.0, f"Cached run_lab_overfit_request(force_run=True) took {dt_warm:.3f}s"
    assert warm_res["ok"] is True
    assert warm_res["data_source"] == "pre2025_pit_parquet"
    assert all(p["plateau_score"] >= 0.0 for p in warm_res["parameter_plateaus"])
