## Summary / 变更摘要

- What changed and why:
- Related issue (if any):

## Verification / 实测验证

- [ ] `ruff check --select E9,F63,F7,F82 quant_system prismquant tests examples`
- [ ] `pytest -q -m "not slow" tests/quant_system/`
- [ ] `python examples/quickstart_demo.py`
- [ ] If dashboard JS/HTML changed: `node --check` passes and trilingual (`zh-CN` / `zh-TW` / `en`) strings are complete

## PrismQuant Guardrails / 核心底线核对

- [ ] **Zero Look-Ahead & Holdout Embargo**: No negative-lag operators, no future leakage, and zero access to sealed `holdout/` (`2025+`).
- [ ] **Fail-Closed Risk & Security**: Live execution stays disabled by default; no plaintext credentials, `.dpapi`, `.pqv`, `.pqkey`, or `.runtime/` artifacts committed.
- [ ] **Honest Documentation**: Claims in `README.md` (and translated `README_*.md`), `ARCHITECTURE.md`, and `SECURITY.md` match implemented code behavior.
