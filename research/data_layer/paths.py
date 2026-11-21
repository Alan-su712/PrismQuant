"""Input paths. v1 prefers the pre-2025 extract once it exists."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / ".runtime"
DATA_DIR = ROOT / "data_clean" / "pre2025"
COMPANYFACTS_DERIVED = DATA_DIR / "companyfacts.zip"
# The original zip is sealed. This name stays so imports do not point at it.
COMPANYFACTS_ORIGINAL = COMPANYFACTS_DERIVED
FINSABER_GLOB = str(RUNTIME / "finsaber_v2_price" / "*.parquet")
SAMPLE_END = "2024-12-31"
OUTPUT_DIR = ROOT / "research" / "data_layer" / "output"
OUTPUT_V2_DIR = ROOT / "research" / "data_layer" / "output_v2"


DERIVED_READY = COMPANYFACTS_DERIVED.parent / "READY"


def companyfacts_path(version: str) -> Path:
    """Every version reads the pre-2025 extract. The original zip is not a default."""
    del version
    if not (DERIVED_READY.exists() and COMPANYFACTS_DERIVED.exists()):
        raise FileNotFoundError("pre-2025 companyfacts extract is not ready")
    return COMPANYFACTS_DERIVED
