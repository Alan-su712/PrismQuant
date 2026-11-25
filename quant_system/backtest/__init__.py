"""历史 1 分钟与全周期回测模块（离线 H1–H35 审计脚本已归档至 research/archive_audits）。"""

from pathlib import Path

_ARCHIVE_AUDITS_DIR = str(Path(__file__).resolve().parents[2] / "research" / "archive_audits")
if _ARCHIVE_AUDITS_DIR not in __path__:
    __path__.append(_ARCHIVE_AUDITS_DIR)
