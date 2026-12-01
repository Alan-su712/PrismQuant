#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

resolve_python() {
  if [[ -n "${PRISMQUANT_PYTHON:-}" && -x "${PRISMQUANT_PYTHON}" ]]; then
    printf '%s\n' "${PRISMQUANT_PYTHON}"
    return 0
  fi
  if [[ -x "${ROOT_DIR}/.venv/bin/python" ]]; then
    printf '%s\n' "${ROOT_DIR}/.venv/bin/python"
    return 0
  fi
  if [[ -x "${ROOT_DIR}/.venv/Scripts/python.exe" ]]; then
    printf '%s\n' "${ROOT_DIR}/.venv/Scripts/python.exe"
    return 0
  fi
  if command -v python3 >/dev/null 2>&1; then
    command -v python3
    return 0
  fi
  if command -v python >/dev/null 2>&1; then
    command -v python
    return 0
  fi
  echo "Error: Python 3.11+ interpreter not found (.venv/bin/python or python3)." >&2
  return 1
}

usage() {
  cat <<'EOF'
PrismQuant POSIX Launcher

Usage:
  ./scripts/prismquant.sh <command> [args...]

Commands:
  dashboard       Start local web dashboard (http://127.0.0.1:8770/)
  paper           Run equities/crypto spot paper trading engine
  crypto-paper    Run 7x24 Crypto Alpha-X perpetual futures paper daemon
  console         Launch interactive trilingual developer REPL
  bench           Run PrismFlow-TradFi & PrismPulse-Crypto dual-kernel benchmark
  health          Run read-only pre-flight health check
  kill            Arm global KILL_SWITCH immediately
  test            Run pytest test suite (tests -q)
  help            Show this help message

Additional subcommands (e.g. status, resume, validate-paper, evolve-report,
risk-radar, h19-watchlist) are forwarded directly to `python -m prismquant`.
EOF
}

cmd="${1:-help}"
if [[ $# -gt 0 ]]; then
  shift
fi

case "${cmd}" in
  help|-h|--help)
    usage
    exit 0
    ;;
esac

PYTHON_BIN="$(resolve_python)"
export PYTHONPATH="${ROOT_DIR}${PYTHONPATH:+:${PYTHONPATH}}"
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

cd "${ROOT_DIR}"

case "${cmd}" in
  dashboard)
    exec "${PYTHON_BIN}" -m prismquant dashboard "$@"
    ;;
  paper)
    exec "${PYTHON_BIN}" -m prismquant paper "$@"
    ;;
  crypto-paper)
    exec "${PYTHON_BIN}" -m prismquant crypto-paper "$@"
    ;;
  console)
    exec "${PYTHON_BIN}" -m prismquant console "$@"
    ;;
  bench)
    exec "${PYTHON_BIN}" -m prismquant kernel-bench "$@"
    ;;
  health)
    exec "${PYTHON_BIN}" -m prismquant health "$@"
    ;;
  kill)
    exec "${PYTHON_BIN}" -m prismquant kill "$@"
    ;;
  test)
    exec "${PYTHON_BIN}" -m pytest tests -q "$@"
    ;;
  *)
    exec "${PYTHON_BIN}" -m prismquant "${cmd}" "$@"
    ;;
esac
