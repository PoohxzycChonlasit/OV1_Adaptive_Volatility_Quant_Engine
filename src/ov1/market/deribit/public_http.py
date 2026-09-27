from __future__ import annotations

import json
from typing import Any
from urllib.request import Request, urlopen

PUBLIC_READ_METHODS = frozenset(
    {
        "public/get_time",
        "public/get_instruments",
        "public/get_instrument",
        "public/get_index_price",
        "public/get_order_book",
        "public/get_last_trades_by_instrument",
        "public/ticker",
        "public/get_funding_rate_value",
        "public/get_funding_rate_history",
        "public/test",
    }
)


def require_public_read_method(method: str) -> None:
    if method not in PUBLIC_READ_METHODS:
        raise ValueError(f"Deribit method is not in the public read allowlist: {method}")


class DeribitPublicHTTP:
    """Minimal read-only JSON-RPC HTTP client for public methods only."""

    def __init__(self, base_url: str, timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._next_id = 1

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        require_public_read_method(method)
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": method,
            "params": params or {},
        }
        self._next_id += 1
        req = Request(
            self.base_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 - configured exchange endpoint
            body = json.loads(resp.read().decode("utf-8"))
        if "error" in body:
            raise RuntimeError(f"Deribit public API error: {body['error']}")
        return body.get("result")

    def get_time(self) -> int:
        return int(self.call("public/get_time"))
