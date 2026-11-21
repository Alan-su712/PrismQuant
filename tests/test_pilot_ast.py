"""静态检查：只读文件没有下单调用。令牌模块只允许令牌端点的 POST。"""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
READONLY_FILES = [
    ROOT / "research" / "live_pilot" / "pilot_cli.py",
    ROOT / "research" / "live_pilot" / "readonly_http.py",
    ROOT / "research" / "live_pilot" / "reconcile.py",
]


def _calls(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr.lower() in {"post", "put", "delete"}:
                found.append(node.func.attr)
        if isinstance(node, ast.keyword) and node.arg == "method":
            if isinstance(node.value, ast.Constant) and str(node.value.value).upper() in {"POST", "PUT", "DELETE"}:
                found.append(str(node.value.value).upper())
    return found


class PilotAstTest(unittest.TestCase):
    def test_readonly_files_have_no_order_calls(self):
        for path in READONLY_FILES:
            text = path.read_text(encoding="utf-8").lower()
            self.assertEqual(_calls(path), [])
            self.assertNotIn("import live_trading", text)
            self.assertIsNone(re.search(r"import schwab(?!_oauth)", text))
            self.assertNotIn("place_order", text)
            self.assertNotIn("/orders", text)

    def test_token_provider_posts_only_to_the_token_endpoint(self):
        path = ROOT / "research" / "live_pilot" / "token_provider.py"
        text = path.read_text(encoding="utf-8")
        self.assertIn("https://api.schwabapi.com/v1/oauth/token", text)
        self.assertNotIn("/orders", text.lower())
        self.assertNotIn("place_order", text.lower())
        methods = _calls(path)
        self.assertEqual(methods, ["POST"])


if __name__ == "__main__":
    unittest.main()
