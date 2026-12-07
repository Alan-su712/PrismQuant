"""Offline tests for the Evidence & Falsification Ledger engine, CLI export, and dashboard routes."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from quant_system.dashboard.server import create_server
from quant_system.research_os.evidence_ledger import (
    build_evidence_payload,
    deflated_sharpe_probability,
    render_evidence_html,
    render_evidence_svg_card,
)


def test_deflated_sharpe_collapses_under_multiple_testing() -> None:
    p_single = deflated_sharpe_probability(1.15, 1, n_obs=1260)
    p_many = deflated_sharpe_probability(1.15, 7974, n_obs=1260)
    assert p_single > 0.90
    assert p_many < 0.25
    assert p_single > p_many


def test_build_evidence_payload_and_renderers() -> None:
    payload = build_evidence_payload()
    hl = payload["headline"]
    assert hl["hypotheses_total"] == 35
    assert hl["hypotheses_passed"] == 0
    assert hl["pass_rate_pct"] == 0.0
    assert hl["logged_trials"] >= 7974
    assert hl["pinned_ed25519_keys"] >= 1

    fals = payload["falsification"]
    assert fals["available"] is True
    assert len(fals["hypotheses"]) == 35
    assert sum(int(item["count"]) for item in fals["gate_funnel"]) == 35
    assert len(fals["family_summary"]) >= 6

    svg = render_evidence_svg_card(payload)
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    assert "0 / 35" in svg
    assert "2025+ SEALED" in svg

    html_doc = render_evidence_html(payload)
    assert "Evidence &amp; Falsification Ledger" in html_doc
    assert "Public vs. Private Reproducibility Matrix" in html_doc
    assert "https://cdn." not in html_doc.lower()
    assert "H19" in html_doc


def test_cli_evidence_command_exports_html_svg_and_json(tmp_path: Path) -> None:
    html_out = tmp_path / "evidence.html"
    svg_out = tmp_path / "card.svg"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "quant_system",
            "evidence",
            "--json",
            "--html",
            str(html_out),
            "--svg",
            str(svg_out),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"CLI failed: {proc.stdout}\n{proc.stderr}"
    parsed = json.loads(proc.stdout)
    assert parsed["headline"]["hypotheses_total"] == 35
    assert parsed["headline"]["hypotheses_passed"] == 0
    assert html_out.is_file() and html_out.stat().st_size > 5000
    assert svg_out.is_file() and svg_out.stat().st_size > 5000
    ET.fromstring(svg_out.read_text(encoding="utf-8"))


def test_dashboard_evidence_http_routes(tmp_path: Path) -> None:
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
        with urllib.request.urlopen(f"{base}/api/evidence/ledger", timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["headline"]["hypotheses_total"] == 35
            assert data["headline"]["hypotheses_passed"] == 0

        with urllib.request.urlopen(f"{base}/evidence", timeout=5) as resp:
            assert resp.status == 200
            ct = resp.headers.get("Content-Type", "")
            assert "text/html" in ct
            body = resp.read().decode("utf-8")
            assert "Evidence &amp; Falsification Ledger" in body
            assert "0 / 35" in body
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=3)


def test_bundled_evidence_snapshots_match_repo_sources() -> None:
    from quant_system.research_os.evidence_ledger import (
        _load_trials_summary,
        bundled_falsification_ledger_path,
        bundled_trials_summary_path,
    )

    repo_root = Path(__file__).resolve().parents[2]
    repo_ledger = json.loads((repo_root / "docs" / "research" / "falsification_ledger.json").read_text(encoding="utf-8"))
    bundled_ledger = json.loads(bundled_falsification_ledger_path().read_text(encoding="utf-8"))
    assert bundled_ledger == repo_ledger

    live_trials = _load_trials_summary(repo_root, allow_bundled_fallback=False)
    bundled_trials = json.loads(bundled_trials_summary_path().read_text(encoding="utf-8"))
    assert bundled_trials == live_trials


def test_evidence_payload_falls_back_to_bundled_data_outside_repo(tmp_path: Path) -> None:
    payload = build_evidence_payload(repo_root=tmp_path)
    hl = payload["headline"]
    assert hl["hypotheses_total"] == 35
    assert hl["hypotheses_passed"] == 0
    assert hl["logged_trials"] >= 7974
    assert hl["pinned_ed25519_keys"] >= 1
    assert payload["falsification"]["available"] is True
    assert payload["falsification"]["source"].startswith("bundled:")
    assert payload["trials"]["available"] is True
    assert payload["trials"]["source"].startswith("bundled:")
    assert len(payload["falsification"]["hypotheses"]) == 35

