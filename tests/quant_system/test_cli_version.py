"""Hermetic CLI version check tests for `pquant --version` / `python -m quant_system --version`."""

from __future__ import annotations

import subprocess
import sys


def test_cli_version_flag_outputs_release_version() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "quant_system", "--version"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    combined = (proc.stdout or "") + (proc.stderr or "")
    assert proc.returncode == 0, f"expected rc=0, got {proc.returncode}; output={combined!r}"
    assert "0.11.0rc1" in combined, f"expected version 0.11.0rc1 in output, got {combined!r}"
