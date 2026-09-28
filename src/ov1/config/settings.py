from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def load_dotenv(path: str | Path = ".env") -> None:
    p = Path(path)
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


@dataclass(frozen=True)
class Settings:
    env: str
    deribit_env: str
    live_trading_enabled: bool
    owner_live_authorized: bool
    live_promotion_receipt: str
    deribit_client_id: str
    deribit_client_secret: str
    test_http_url: str
    prod_http_url: str

    @property
    def deribit_http_url(self) -> str:
        return self.prod_http_url if self.deribit_env == "production" else self.test_http_url

    @classmethod
    def from_env(cls, dotenv_path: str | Path = ".env") -> Settings:
        load_dotenv(dotenv_path)
        return cls(
            env=os.getenv("OV1_ENV", "research"),
            deribit_env=os.getenv("DERIBIT_ENV", "test"),
            live_trading_enabled=_bool("OV1_LIVE_TRADING_ENABLED", False),
            owner_live_authorized=_bool("OV1_OWNER_LIVE_AUTHORIZED", False),
            live_promotion_receipt=os.getenv("OV1_LIVE_PROMOTION_RECEIPT", ""),
            deribit_client_id=os.getenv("DERIBIT_CLIENT_ID", ""),
            deribit_client_secret=os.getenv("DERIBIT_CLIENT_SECRET", ""),
            test_http_url=os.getenv("DERIBIT_TEST_HTTP_URL", "https://test.deribit.com/api/v2"),
            prod_http_url=os.getenv("DERIBIT_PROD_HTTP_URL", "https://www.deribit.com/api/v2"),
        )

    @classmethod
    def for_no_order_runtime(cls) -> Settings:
        """Read only non-secret process settings for the local public-data runtime."""
        return cls(
            env=os.getenv("OV1_ENV", "research"),
            deribit_env=os.getenv("DERIBIT_ENV", "test"),
            live_trading_enabled=_bool("OV1_LIVE_TRADING_ENABLED", False),
            owner_live_authorized=_bool("OV1_OWNER_LIVE_AUTHORIZED", False),
            live_promotion_receipt="",
            deribit_client_id="",
            deribit_client_secret="",
            test_http_url=os.getenv("DERIBIT_TEST_HTTP_URL", "https://test.deribit.com/api/v2"),
            prod_http_url="https://www.deribit.com/api/v2",
        )
