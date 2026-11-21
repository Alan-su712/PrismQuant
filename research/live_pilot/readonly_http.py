"""只读 HTTP。默认主机写死为 api.schwabapi.com。测试只能把回环地址放进构造参数。"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from live_pilot.readonly_api import ReadOnlyError, ReadOnlyGateway

OFFICIAL_HOST = "api.schwabapi.com"
ACCOUNT_NUMBERS_PATH = "/trader/v1/accounts/accountNumbers"


class ReadOnlyHttpError(ReadOnlyError):
    pass


def _check_base(base_url: str | None) -> str:
    if base_url is None:
        return "https://" + OFFICIAL_HOST
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and parsed.port:
        return base_url.rstrip("/")
    raise ReadOnlyHttpError("测试基址只能是本机回环。正式主机是 api.schwabapi.com。")


class ReadOnlyHttp:
    def __init__(self, get_token, base_url: str | None = None):
        self._base = _check_base(base_url)
        self._get_token = get_token

    def _get(self, path: str, params: dict | None) -> dict:
        token = self._get_token()
        query = ""
        if params:
            query = "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(
            self._base + path + query,
            headers={"Accept": "application/json", "Authorization": "Bearer " + str(token)},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as error:
            raise ReadOnlyHttpError(f"HTTP {error.code}") from None
        except urllib.error.URLError:
            raise ReadOnlyHttpError("网络失败") from None
        if isinstance(payload, dict):
            return payload
        return {"items": payload}

    def list_accounts(self) -> dict:
        return self._get(ACCOUNT_NUMBERS_PATH, None)

    def as_getter(self):
        def getter(method: str, path: str, params: dict | None):
            if method != "GET":
                raise ReadOnlyHttpError("只允许 GET")
            if path.rstrip("/").endswith("accountNumbers"):
                raise ReadOnlyHttpError("账户列表只能由 list_account 调用")
            return self._get(path, params)
        return getter

    def gateway(self) -> ReadOnlyGateway:
        return ReadOnlyGateway(self.as_getter())
