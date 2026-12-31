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

## 缺陷证据与复审

- 记录触发条件、影响范围、修复前后的测试结果和未验证项。仅提交脱敏证据。
- 最高优先级缺陷须有实际复现，或经独立核实的完整逻辑证明。未证实的高风险问题按影响范围隔离。
- 资金安全或共享核心的高风险问题尚未解决，或影响范围无法界定时，暂停整版发布。
- 记录独立复审结论。普通改动至少一轮，涉及资金、时间因果、防过拟合或隐私的改动至少两轮。
