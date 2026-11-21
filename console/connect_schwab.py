"""在本机完成嘉信 OAuth 授权；不会打印或保存明文密钥。"""

from __future__ import annotations

import getpass
import sys
import warnings
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
sys.path.insert(0, str(RESEARCH))

import schwab_oauth

API_ROOT = "https://api.schwabapi.com/marketdata/v1"


def main() -> int:
    try:
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "ignore",
                    message=r"The httpx module is deprecated; please use httpx2 instead\.",
                    category=Warning,
                )
                from schwab import auth
        except ImportError:
            print("尚未安装嘉信 OAuth 组件。请先安装 research/requirements.txt 中的依赖。")
            return 1

        if not schwab_oauth.has_app_credentials():
            client_id = getpass.getpass("请输入开发者门户中的 Client ID（输入不回显）：")
            client_secret = getpass.getpass("请输入开发者门户中的 Client Secret（输入不回显）：")
            schwab_oauth.save_app_credentials(client_id, client_secret)

        client_id, client_secret = schwab_oauth.app_credentials()
        context = auth.get_auth_context(client_id, schwab_oauth.CALLBACK_URL)
        if not webbrowser.open(context.authorization_url):
            print("未能自动打开浏览器。请设置默认浏览器后重新运行此入口。")
            return 1

        print("已打开嘉信登录页面。请在嘉信官网登录并同意应用访问。")
        print("授权后浏览器会跳转到本机回调地址；若显示无法连接，不要刷新页面。")
        print("在地址栏复制完整回调网址，并粘贴到下面的本机输入框。不要发给任何人。")
        callback_url = getpass.getpass("粘贴完整回调网址（输入不回显）：").strip()
        if not callback_url:
            print("没有收到回调网址；本次授权未完成。")
            return 1

        auth.client_from_received_url(
            client_id,
            client_secret,
            context,
            callback_url,
            schwab_oauth.save_token,
            enforce_enums=False,
        )
        print("授权已完成，正在读取一条 SPY 日线确认行情权限……")
        response = schwab_oauth.client().session.get(
            f"{API_ROOT}/pricehistory",
            params={
                "symbol": "SPY",
                "periodType": "year",
                "period": 1,
                "frequencyType": "daily",
                "frequency": 1,
                "needExtendedHoursData": "false",
            },
            headers={"Accept": "application/json"},
            timeout=45,
        )
        if response.status_code >= 400:
            print(f"授权已保存，但行情接口返回 HTTP {response.status_code}；令牌仍已加密保存在本机。")
            return 1
        payload = response.json()
        count = len(payload.get("candles", [])) if isinstance(payload, dict) else 0
        if count == 0:
            print("授权已保存，但行情接口没有返回 SPY 日线；令牌仍已加密保存在本机。")
            return 1
        print(f"连接成功，已读取 {count} 条 SPY 日线。应用密钥和令牌已用 Windows 用户级保护保存在本机。")
        return 0
    except KeyboardInterrupt:
        print("已取消授权。")
        return 1
    except Exception as error:
        print(f"授权未完成（{type(error).__name__}）。密钥、令牌和回调内容均未显示。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
