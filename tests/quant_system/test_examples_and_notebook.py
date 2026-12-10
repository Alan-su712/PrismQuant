"""Guardrail tests for zero-key quickstart demo and pre-executed Jupyter Notebook."""

from __future__ import annotations

import json
from pathlib import Path

from examples.quickstart_demo import run_demo

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_quickstart_demo_runs_cleanly(capsys) -> None:
    run_demo()
    out = capsys.readouterr().out
    assert "Gaussian HMM" in out
    assert "ROBUST_PLATEAU" in out
    assert "UNRELIABLE_OVERFIT" in out
    assert "60.0%" in out


def test_quickstart_notebook_valid_json_and_has_svg_outputs() -> None:
    nb_path = REPO_ROOT / "examples" / "PrismQuant_Math_and_PIT_Quickstart.ipynb"
    assert nb_path.is_file()
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    assert nb["nbformat"] == 4
    code_cells = [c for c in nb["cells"] if c["cell_type"] == "code"]
    assert len(code_cells) == 5
    svg_count = 0
    for cell in code_cells:
        assert cell.get("outputs"), f"Code cell {cell.get('id')} has empty outputs"
        for out in cell["outputs"]:
            if out.get("output_type") == "execute_result" and "image/svg+xml" in out.get("data", {}):
                svg_count += 1
    assert svg_count >= 2
