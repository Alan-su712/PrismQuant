"""只读封装。只接受调用方传入的 GET 函数，不保存券商客户端。"""

from __future__ import annotations


class ReadOnlyError(RuntimeError):
    pass


class ReadOnlyGateway:
    def __init__(self, getter):
        self._getter = getter

    def get_account(self, account_hash: str) -> dict:
        return self._call(f"/trader/v1/accounts/{account_hash}", {"fields": "positions"})

    def get_orders(self, account_hash: str) -> dict:
        return self._call(f"/trader/v1/accounts/{account_hash}/orders", None)

    def _call(self, path: str, params: dict | None) -> dict:
        if self._getter is None:
            raise ReadOnlyError("未连接：只读确认不是「是」。")
        return self._getter("GET", path, params)
