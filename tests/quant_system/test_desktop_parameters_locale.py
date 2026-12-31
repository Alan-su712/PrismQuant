"""核对桌面参数界面使用的服务器字段名、提示和本机助手说明。"""
import json
import re
from pathlib import Path

from quant_system.config_defaults import DEVELOPER_PARAM_SPECS

LOCALES = Path(__file__).resolve().parents[2] / "desktop-win/PrismQuantDesktop/Assets/Locales"


def test_parameter_labels_and_local_tools_translations():
    for lang in ("en-US", "de-DE", "fr-FR", "es-ES", "ja-JP", "ko-KR", "zh-TW"):
        exact = json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))["exact"]
        welcome = exact["上方工具仅在本机显示账户数据。下方输入的研究问题会发送给所选模型。"]
        assert welcome.strip()
        if lang == "zh-TW":  # 参数名沿用现有繁体转换。
            continue
        for spec in DEVELOPER_PARAM_SPECS.values():
            assert exact[spec["label"]].strip(), (lang, spec["label"])
            if lang == "en-US":
                for value in (welcome, exact[spec["label"]], exact[spec["desc"]]):
                    assert value.strip() and not re.search(r"[一-鿿]", value), value
