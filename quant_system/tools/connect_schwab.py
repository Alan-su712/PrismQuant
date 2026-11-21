"""本机交互式嘉信 OAuth 授权入口，凭据经 Windows DPAPI 加密保存。"""

from __future__ import annotations

import getpass
import warnings
import webbrowser

from quant_system.broker import schwab_oauth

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
                warnings.filterwarnings(
                    "ignore",
                    message=r"schwab-py 2\.0 is coming.*",
                    category=Warning,
                )
                from schwab import auth
        except ImportError:
            print("尚未安装 schwab-py 依赖，请先确认 .venv 环境。")
            return 1

        if not schwab_oauth.has_app_credentials():
            client_id = getpass.getpass("请输入开发者门户 Client ID（输入不回显）：")
            client_secret = getpass.getpass("请输入开发者门户 Client Secret（输入不回显）：")
            schwab_oauth.save_app_credentials(client_id, client_secret)

        client_id, client_secret = schwab_oauth.app_credentials()
        context = auth.get_auth_context(client_id, schwab_oauth.CALLBACK_URL)
        if not webbrowser.open(context.authorization_url):
            print("未能自动打开浏览器，请手动复制该链接打开：\n" + context.authorization_url)

        print("请在嘉信官网登录并同意应用授权。")
        print("跳转回 127.0.0.1 若提示无法连接，请不要刷新，直接复制地址栏完整网址粘贴到下面。")
        callback_url = getpass.getpass("粘贴完整回调网址（输入不回显）：").strip()
        if not callback_url:
            print("未收到回调网址，本次授权取消。")
            return 1

        auth.client_from_received_url(
            client_id,
            client_secret,
            context,
            callback_url,
            schwab_oauth.save_token,
            enforce_enums=False,
        )
        print("授权已保存，正在做一次 SPY 日线只读连通校验……")
        resp = schwab_oauth.client().session.get(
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
        if resp.status_code >= 400:
            print(f"授权已保存，但校验请求返回 HTTP {resp.status_code}。")
            return 1
        candles = (resp.json() or {}).get("candles") or []
        if not candles:
            print("授权已保存，但未返回 SPY 历史柱。")
            return 1
        print(f"连接成功，读取到 {len(candles)} 条 SPY 日线。令牌已本机加密保存。")
        return 0
    except KeyboardInterrupt:
        print("已取消授权。")
        return 1
    except Exception as error:
        print(f"授权失败（{type(error).__name__}）。密钥与回调信息未显示。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
