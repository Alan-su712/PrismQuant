"""Data-layer version switch. Default is the legacy share rule."""

from __future__ import annotations

import os

DEFAULT_VERSION = "legacy"
ALLOWED = ("legacy", "v1", "v2")
ENV_VAR = "AIQ_DATA_LAYER_VERSION"


def resolve(version: str | None = None) -> str:
    """Return the requested version. Omitted means the environment, then legacy."""
    chosen = DEFAULT_VERSION if version is None else version
    if version is None:
        chosen = os.environ.get(ENV_VAR, DEFAULT_VERSION)
    if chosen not in ALLOWED:
        raise ValueError(f"unknown data layer version: {chosen}")
    return chosen
