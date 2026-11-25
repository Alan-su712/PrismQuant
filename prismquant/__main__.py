"""CLI entrypoint for `python -m prismquant`."""

from __future__ import annotations

import sys

from quant_system.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
