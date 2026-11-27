"""Bounded, unauthenticated Binance Spot market-data reader.

This adapter only contacts the documented public market-data host and exposes
normalized spot observations. It has no order, account, credential, or private
API path.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

PUBLIC_BASE_URL = "https://data-api.binance.vision"
PUBLIC_ROUTES = frozenset(
    {
        "/api/v3/exchangeInfo",
        "/api/v3/depth",
        "/api/v3/trades",
        "/api/v3/ticker/24hr",
        "/api/v3/time",
        "/api/v3/avgPrice",
        "/api/v3/klines",
    }
)
MAX_REQUESTS = 7
MAX_RESPONSE_BYTES = 512 * 1024
MAX_TOTAL_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_TRADE_AGE_MS = 30_000
MAX_CLOCK_FUTURE_SKEW_MS = 1_000
FIVE_MINUTES_MS = 5 * 60 * 1000
STRATEGY_CANDLE_LIMIT = 101
STRATEGY_CANDLE_COUNT = 100


class BinanceSpotDataError(RuntimeError):
    """A public-data request or validation failed closed."""

    def __init__(
        self,
        message: str,
        *,
        receipts: tuple["RequestReceipt", ...] = (),
        status_code: int | None = None,
    ) -> None:
        self.receipts = receipts
        self.status_code = status_code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class RequestReceipt:
    endpoint: str
    url: str
    status_code: int | None
    requested_at_utc: str
    received_at_utc: str
    elapsed_ms: int
    response_body_bytes: int
    response_sha256: str | None
    body_complete: bool
    content_type: str | None
    content_encoding: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "endpoint": self.endpoint,
            "url": self.url,
            "status_code": self.status_code,
            "requested_at_utc": self.requested_at_utc,
            "received_at_utc": self.received_at_utc,
            "elapsed_ms": self.elapsed_ms,
            "response_body_bytes": self.response_body_bytes,
            "response_sha256": self.response_sha256,
            "body_complete": self.body_complete,
            "content_type": self.content_type,
            "content_encoding": self.content_encoding,
        }


@dataclass(frozen=True, slots=True)
class SpotLevel:
    price_quote_per_base: Decimal
    quantity_base: Decimal


@dataclass(frozen=True, slots=True)
class SpotCandle:
    open_time_ms: int
    close_time_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume_base: Decimal


@dataclass(frozen=True, slots=True)
class SpotSymbolRules:
    symbol: str
    base_asset: str
    quote_asset: str
    status: str
    is_spot_trading_allowed: bool
    price_tick_quote_per_base: Decimal
    min_quantity_base: Decimal
    max_quantity_base: Decimal
    quantity_step_base: Decimal
    reported_market_min_quantity_base: Decimal
    reported_market_max_quantity_base: Decimal
    reported_market_quantity_step_base: Decimal
    market_min_quantity_base: Decimal
    market_max_quantity_base: Decimal
    market_quantity_step_base: Decimal
    market_lot_filter_active: bool
    min_notional_quote: Decimal
    min_notional_applies_to_market: bool
    min_notional_avg_price_mins: int
    market_order_supported: bool


@dataclass(frozen=True, slots=True)
class SpotMarketSnapshot:
    symbol: str
    rules: SpotSymbolRules
    bids: tuple[SpotLevel, ...]
    asks: tuple[SpotLevel, ...]
    book_last_update_id: int
    latest_trade_price: Decimal
    latest_trade_quantity: Decimal
    latest_trade_time_ms: int
    ticker_last_price: Decimal
    volume_24h_base: Decimal
    volume_24h_quote: Decimal
    ticker_close_time_ms: int
    exchange_server_time_ms: int
    collected_at_utc: str
    market_freshness_status: str
    latest_trade_age_ms: int
    book_time_quality: str
    market_reference_price: Decimal | None
    market_reference_price_source: str
    candles_5m: tuple[SpotCandle, ...]
    request_receipts: tuple[RequestReceipt, ...]
    raw_responses: tuple[tuple[str, bytes], ...] = field(default=(), repr=False)

    @property
    def best_bid(self) -> SpotLevel:
        return self.bids[0]

    @property
    def best_ask(self) -> SpotLevel:
        return self.asks[0]

    @property
    def response_body_bytes(self) -> int:
        return sum(item.response_body_bytes for item in self.request_receipts)

    def to_dict(self) -> dict[str, object]:
        return {
            "symbol": self.symbol,
            "base_asset": self.rules.base_asset,
            "quote_asset": self.rules.quote_asset,
            "price_unit": f"{self.rules.quote_asset}_PER_{self.rules.base_asset}",
            "quantity_unit": self.rules.base_asset,
            "trading_rules": {
                "status": self.rules.status,
                "is_spot_trading_allowed": self.rules.is_spot_trading_allowed,
                "price_tick_quote_per_base": str(self.rules.price_tick_quote_per_base),
                "min_quantity_base": str(self.rules.min_quantity_base),
                "max_quantity_base": str(self.rules.max_quantity_base),
                "quantity_step_base": str(self.rules.quantity_step_base),
                "market_min_quantity_base": str(self.rules.market_min_quantity_base),
                "market_max_quantity_base": str(self.rules.market_max_quantity_base),
                "market_quantity_step_base": str(self.rules.market_quantity_step_base),
                "reported_market_lot_filter": {
                    "min_quantity_base": str(self.rules.reported_market_min_quantity_base),
                    "max_quantity_base": str(self.rules.reported_market_max_quantity_base),
                    "quantity_step_base": str(self.rules.reported_market_quantity_step_base),
                },
                "market_lot_filter_active": self.rules.market_lot_filter_active,
                "market_quantity_rule_source": (
                    "MARKET_LOT_SIZE"
                    if self.rules.market_lot_filter_active
                    else "LOT_SIZE_FALLBACK_MARKET_LOT_SIZE_DISABLED"
                ),
                "min_notional_quote": str(self.rules.min_notional_quote),
                "min_notional_applies_to_market": self.rules.min_notional_applies_to_market,
                "min_notional_avg_price_mins": self.rules.min_notional_avg_price_mins,
                "market_order_supported": self.rules.market_order_supported,
            },
            "book": {
                "last_update_id": self.book_last_update_id,
                "best_bid": {
                    "price_quote_per_base": str(self.best_bid.price_quote_per_base),
                    "quantity_base": str(self.best_bid.quantity_base),
                },
                "best_ask": {
                    "price_quote_per_base": str(self.best_ask.price_quote_per_base),
                    "quantity_base": str(self.best_ask.quantity_base),
                },
                "bid_levels": len(self.bids),
                "ask_levels": len(self.asks),
                "time_quality": self.book_time_quality,
            },
            "latest_trade": {
                "price_quote_per_base": str(self.latest_trade_price),
                "quantity_base": str(self.latest_trade_quantity),
                "venue_time_ms": self.latest_trade_time_ms,
                "age_ms_at_server_time": self.latest_trade_age_ms,
            },
            "ticker_24h": {
                "last_price_quote_per_base": str(self.ticker_last_price),
                "base_volume": str(self.volume_24h_base),
                "quote_volume": str(self.volume_24h_quote),
                "close_time_ms": self.ticker_close_time_ms,
            },
            "exchange_server_time_ms": self.exchange_server_time_ms,
            "collected_at_utc": self.collected_at_utc,
            "market_freshness_status": self.market_freshness_status,
            "market_min_notional_reference": {
                "price": str(self.market_reference_price) if self.market_reference_price is not None else None,
                "source": self.market_reference_price_source,
            },
            "completed_5m_candles": [
                {
                    "open_time_ms": item.open_time_ms,
                    "close_time_ms": item.close_time_ms,
                    "open": str(item.open),
                    "high": str(item.high),
                    "low": str(item.low),
                    "close": str(item.close),
                    "volume_base": str(item.volume_base),
                }
                for item in self.candles_5m
            ],
            "request_count": len(self.request_receipts),
            "response_body_bytes": self.response_body_bytes,
            "request_receipts": [item.to_dict() for item in self.request_receipts],
            "raw_capture": "ENABLED" if self.raw_responses else "DISABLED",
        }


def _utc_now_text() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _decimal(value: object, name: str, *, positive: bool = False, nonnegative: bool = False) -> Decimal:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise ValueError(f"{name} must be a decimal string or integer")
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{name} is not a valid Decimal") from exc
    if not parsed.is_finite():
        raise ValueError(f"{name} must be finite")
    if positive and parsed <= 0:
        raise ValueError(f"{name} must be positive")
    if nonnegative and parsed < 0:
        raise ValueError(f"{name} must be nonnegative")
    return parsed


def _int(value: object, name: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _parse_rules(payload: object, symbol: str) -> SpotSymbolRules:
    if not isinstance(payload, dict) or not isinstance(payload.get("symbols"), list):
        raise ValueError("exchangeInfo response shape is invalid")
    matches = [item for item in payload["symbols"] if isinstance(item, dict) and item.get("symbol") == symbol]
    if len(matches) != 1:
        raise ValueError("exchangeInfo did not return exactly one requested symbol")
    item = matches[0]
    if item.get("baseAsset") != "ETH" or item.get("quoteAsset") != "USDT":
        raise ValueError("exchangeInfo symbol units do not match ETHUSDT")
    if item.get("status") != "TRADING" or item.get("isSpotTradingAllowed") is not True:
        raise ValueError("ETHUSDT is not currently enabled for spot trading")
    if not isinstance(item.get("orderTypes"), list) or "MARKET" not in item["orderTypes"]:
        raise ValueError("ETHUSDT market orders are not listed as supported")
    filters = item.get("filters")
    if not isinstance(filters, list):
        raise ValueError("exchangeInfo filters are missing")
    by_type: dict[str, dict[str, Any]] = {}
    for filter_item in filters:
        if not isinstance(filter_item, dict) or not isinstance(filter_item.get("filterType"), str):
            raise ValueError("exchangeInfo contains a malformed filter")
        filter_type = filter_item["filterType"]
        if filter_type in by_type:
            raise ValueError(f"exchangeInfo contains duplicate {filter_type} filters")
        by_type[filter_type] = filter_item
    required = {"PRICE_FILTER", "LOT_SIZE", "MARKET_LOT_SIZE"}
    missing = sorted(required - by_type.keys())
    if missing:
        raise ValueError(f"exchangeInfo is missing required filters: {','.join(missing)}")
    notional_filter = by_type.get("NOTIONAL") or by_type.get("MIN_NOTIONAL")
    if notional_filter is None:
        raise ValueError("exchangeInfo is missing a minimum-notional filter")
    price_filter = by_type["PRICE_FILTER"]
    lot = by_type["LOT_SIZE"]
    market_lot = by_type["MARKET_LOT_SIZE"]
    tick = _decimal(price_filter.get("tickSize"), "PRICE_FILTER.tickSize", positive=True)
    min_qty = _decimal(lot.get("minQty"), "LOT_SIZE.minQty", positive=True)
    max_qty = _decimal(lot.get("maxQty"), "LOT_SIZE.maxQty", positive=True)
    step = _decimal(lot.get("stepSize"), "LOT_SIZE.stepSize", positive=True)
    raw_market_min = _decimal(market_lot.get("minQty"), "MARKET_LOT_SIZE.minQty", nonnegative=True)
    raw_market_max = _decimal(market_lot.get("maxQty"), "MARKET_LOT_SIZE.maxQty", nonnegative=True)
    raw_market_step = _decimal(market_lot.get("stepSize"), "MARKET_LOT_SIZE.stepSize", nonnegative=True)
    market_filter_active = any(value > 0 for value in (raw_market_min, raw_market_max, raw_market_step))
    # Binance currently publishes a MARKET_LOT_SIZE record for some symbols
    # with all three fields set to zero. Treat those zero fields as disabled;
    # the general LOT_SIZE constraints still apply to the paper market order.
    market_min = raw_market_min if raw_market_min > 0 else min_qty
    market_max = raw_market_max if raw_market_max > 0 else max_qty
    market_step = raw_market_step if raw_market_step > 0 else step
    min_notional = _decimal(notional_filter.get("minNotional"), "minimum notional", positive=True)
    if notional_filter.get("filterType") == "NOTIONAL":
        applies_to_market = notional_filter.get("applyMinToMarket")
    else:
        applies_to_market = notional_filter.get("applyToMarket")
    if type(applies_to_market) is not bool:
        raise ValueError("minimum-notional market applicability is missing")
    avg_price_mins = _int(notional_filter.get("avgPriceMins"), "minimum-notional avgPriceMins")
    if min_qty > max_qty or market_min > market_max:
        raise ValueError("exchangeInfo quantity bounds are inconsistent")
    return SpotSymbolRules(
        symbol=symbol,
        base_asset="ETH",
        quote_asset="USDT",
        status="TRADING",
        is_spot_trading_allowed=True,
        price_tick_quote_per_base=tick,
        min_quantity_base=min_qty,
        max_quantity_base=max_qty,
        quantity_step_base=step,
        reported_market_min_quantity_base=raw_market_min,
        reported_market_max_quantity_base=raw_market_max,
        reported_market_quantity_step_base=raw_market_step,
        market_min_quantity_base=market_min,
        market_max_quantity_base=market_max,
        market_quantity_step_base=market_step,
        market_lot_filter_active=market_filter_active,
        min_notional_quote=min_notional,
        min_notional_applies_to_market=applies_to_market,
        min_notional_avg_price_mins=avg_price_mins,
        market_order_supported=True,
    )


def _parse_closed_5m_candles(payload: object, server_time_ms: int) -> tuple[SpotCandle, ...]:
    if not isinstance(payload, list) or len(payload) < STRATEGY_CANDLE_COUNT:
        raise ValueError("5-minute kline response has fewer than 100 rows")
    parsed: list[SpotCandle] = []
    for row in payload:
        if not isinstance(row, list) or len(row) < 7:
            raise ValueError("5-minute kline row is malformed")
        open_time = _int(row[0], "kline.openTime")
        close_time = _int(row[6], "kline.closeTime")
        if open_time % FIVE_MINUTES_MS != 0 or close_time != open_time + FIVE_MINUTES_MS - 1:
            raise ValueError("5-minute kline timestamps do not match the fixed interval")
        candle = SpotCandle(
            open_time_ms=open_time,
            close_time_ms=close_time,
            open=_decimal(row[1], "kline.open", positive=True),
            high=_decimal(row[2], "kline.high", positive=True),
            low=_decimal(row[3], "kline.low", positive=True),
            close=_decimal(row[4], "kline.close", positive=True),
            volume_base=_decimal(row[5], "kline.volume", nonnegative=True),
        )
        if candle.low > min(candle.open, candle.close) or candle.high < max(candle.open, candle.close):
            raise ValueError("5-minute kline high/low are inconsistent")
        parsed.append(candle)
    if [item.open_time_ms for item in parsed] != sorted({item.open_time_ms for item in parsed}):
        raise ValueError("5-minute klines are duplicated or out of order")
    expected_latest_open = (server_time_ms // FIVE_MINUTES_MS - 1) * FIVE_MINUTES_MS
    closed = [item for item in parsed if item.close_time_ms < server_time_ms and item.open_time_ms <= expected_latest_open]
    if len(closed) < STRATEGY_CANDLE_COUNT:
        raise ValueError("fewer than 100 completed 5-minute candles are available")
    selected = closed[-STRATEGY_CANDLE_COUNT:]
    if selected[-1].open_time_ms != expected_latest_open:
        raise ValueError("latest completed 5-minute candle is missing")
    if any(
        right.open_time_ms - left.open_time_ms != FIVE_MINUTES_MS
        for left, right in zip(selected, selected[1:])
    ):
        raise ValueError("completed 5-minute candle sequence contains a gap")
    return tuple(selected)


def _parse_levels(value: object, name: str, *, bids: bool) -> tuple[SpotLevel, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"order book {name} are missing")
    levels: list[SpotLevel] = []
    for row in value:
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError(f"order book {name} contain a malformed level")
        levels.append(
            SpotLevel(
                _decimal(row[0], f"{name}.price", positive=True),
                _decimal(row[1], f"{name}.quantity", positive=True),
            )
        )
    prices = [level.price_quote_per_base for level in levels]
    if bids and prices != sorted(prices, reverse=True):
        raise ValueError("order book bids are not sorted best-to-worst")
    if not bids and prices != sorted(prices):
        raise ValueError("order book asks are not sorted best-to-worst")
    return tuple(levels)


class BinanceSpotPublicClient:
    """Fixed-host GET-only client with a seven-request and byte ceiling."""

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        max_requests: int = MAX_REQUESTS,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        max_total_response_bytes: int = MAX_TOTAL_RESPONSE_BYTES,
    ) -> None:
        if type(max_requests) is not int or not 1 <= max_requests <= MAX_REQUESTS:
            raise ValueError("max_requests must be from 1 through 7")
        if type(max_response_bytes) is not int or not 1 <= max_response_bytes <= MAX_RESPONSE_BYTES:
            raise ValueError("max_response_bytes exceeds the hard response bound")
        if type(max_total_response_bytes) is not int or not 1 <= max_total_response_bytes <= MAX_TOTAL_RESPONSE_BYTES:
            raise ValueError("max_total_response_bytes exceeds the hard total bound")
        self.max_requests = max_requests
        self.max_response_bytes = max_response_bytes
        self.max_total_response_bytes = max_total_response_bytes
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(4.0, connect=3.0),
            follow_redirects=False,
            trust_env=False,
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "User-Agent": "OV1-paper-spot-public-read/1.0",
            },
        )
        self._owns_client = client is None
        self._receipts: list[RequestReceipt] = []
        self._raw_responses: list[tuple[str, bytes]] = []
        self._total_response_bytes = 0
        self._request_count = 0

    @property
    def request_count(self) -> int:
        return self._request_count

    @property
    def receipts(self) -> tuple[RequestReceipt, ...]:
        return tuple(self._receipts)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "BinanceSpotPublicClient":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _get_json(
        self,
        endpoint: str,
        params: dict[str, str],
        *,
        capture_raw: bool,
    ) -> object:
        if endpoint not in PUBLIC_ROUTES:
            raise BinanceSpotDataError("endpoint is not in the public GET allowlist", receipts=self.receipts)
        if self._request_count >= self.max_requests:
            raise BinanceSpotDataError("public request limit reached", receipts=self.receipts)
        if not isinstance(params, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in params.items()):
            raise BinanceSpotDataError("query parameters must be fixed strings", receipts=self.receipts)

        self._request_count += 1
        requested = _utc_now_text()
        started = time.monotonic()
        status_code: int | None = None
        content_type: str | None = None
        content_encoding: str | None = None
        body = bytearray()
        bytes_seen = 0
        request_url = f"{PUBLIC_BASE_URL}{endpoint}"

        def record_receipt(*, body_complete: bool = False) -> None:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            self._receipts.append(
                RequestReceipt(
                    endpoint=endpoint,
                    url=request_url,
                    status_code=status_code,
                    requested_at_utc=requested,
                    received_at_utc=_utc_now_text(),
                    elapsed_ms=elapsed_ms,
                    response_body_bytes=bytes_seen,
                    response_sha256=(hashlib.sha256(body).hexdigest() if body and body_complete else None),
                    body_complete=body_complete,
                    content_type=content_type,
                    content_encoding=content_encoding,
                )
            )

        try:
            with self._client.stream(
                "GET",
                request_url,
                params=params,
                follow_redirects=False,
                headers={"Accept-Encoding": "identity"},
            ) as response:
                status_code = response.status_code
                content_type = response.headers.get("content-type")
                content_encoding = response.headers.get("content-encoding")
                request_url = str(response.request.url)
                if content_encoding not in (None, "", "identity"):
                    record_receipt()
                    raise BinanceSpotDataError("compressed response was unexpected", receipts=self.receipts, status_code=status_code)
                if status_code != 200:
                    record_receipt()
                    raise BinanceSpotDataError(
                        f"public endpoint returned HTTP {status_code}",
                        receipts=self.receipts,
                        status_code=status_code,
                    )
                if content_type is None or "application/json" not in content_type.lower():
                    record_receipt()
                    raise BinanceSpotDataError("public endpoint did not return JSON", receipts=self.receipts, status_code=status_code)
                declared_length = response.headers.get("content-length")
                if declared_length is not None:
                    try:
                        declared_bytes = int(declared_length)
                    except ValueError as exc:
                        record_receipt()
                        raise BinanceSpotDataError("invalid Content-Length", receipts=self.receipts, status_code=status_code) from exc
                    if declared_bytes < 0 or declared_bytes > self.max_response_bytes:
                        record_receipt()
                        raise BinanceSpotDataError("response byte limit exceeded before body read", receipts=self.receipts, status_code=status_code)
                for chunk in response.iter_raw(chunk_size=4 * 1024):
                    bytes_seen = len(body) + len(chunk)
                    if len(body) + len(chunk) > self.max_response_bytes:
                        record_receipt()
                        raise BinanceSpotDataError("per-response byte limit exceeded", receipts=self.receipts, status_code=status_code)
                    if self._total_response_bytes + len(body) + len(chunk) > self.max_total_response_bytes:
                        record_receipt()
                        raise BinanceSpotDataError("total response byte limit exceeded", receipts=self.receipts, status_code=status_code)
                    body.extend(chunk)
                record_receipt(body_complete=True)
                self._total_response_bytes += len(body)
                if capture_raw:
                    self._raw_responses.append((endpoint.rsplit("/", 1)[-1] + ".json", bytes(body)))
                try:
                    return json.loads(body)
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise BinanceSpotDataError("public response JSON is invalid", receipts=self.receipts, status_code=status_code) from exc
        except BinanceSpotDataError:
            raise
        except httpx.HTTPError as exc:
            if not self._receipts or self._receipts[-1].endpoint != endpoint or self._receipts[-1].status_code is not None:
                record_receipt()
            raise BinanceSpotDataError(
                f"public endpoint request failed: {type(exc).__name__}",
                receipts=self.receipts,
                status_code=status_code,
            ) from exc

    def fetch_snapshot(self, *, symbol: str = "ETHUSDT", capture_raw: bool = False) -> SpotMarketSnapshot:
        if symbol != "ETHUSDT":
            raise BinanceSpotDataError("this pilot only permits ETHUSDT", receipts=self.receipts)
        started = time.monotonic()
        try:
            exchange = self._get_json("/api/v3/exchangeInfo", {"symbol": symbol}, capture_raw=capture_raw)
            rules = _parse_rules(exchange, symbol)
            depth = self._get_json("/api/v3/depth", {"symbol": symbol, "limit": "100"}, capture_raw=capture_raw)
            if not isinstance(depth, dict):
                raise ValueError("depth response shape is invalid")
            bids = _parse_levels(depth.get("bids"), "bids", bids=True)
            asks = _parse_levels(depth.get("asks"), "asks", bids=False)
            if bids[0].price_quote_per_base >= asks[0].price_quote_per_base:
                raise ValueError("order book is crossed or locked")
            if depth.get("lastUpdateId") is None:
                raise ValueError("order book update identifier is missing")
            last_update_id = _int(depth["lastUpdateId"], "depth.lastUpdateId")
            if bids[0].price_quote_per_base % rules.price_tick_quote_per_base != 0 or asks[0].price_quote_per_base % rules.price_tick_quote_per_base != 0:
                raise ValueError("best order book price is not aligned to PRICE_FILTER")
            trades = self._get_json("/api/v3/trades", {"symbol": symbol, "limit": "1"}, capture_raw=capture_raw)
            if not isinstance(trades, list) or not trades or not isinstance(trades[-1], dict):
                raise ValueError("recent trades response is empty or malformed")
            latest_trade = trades[-1]
            trade_price = _decimal(latest_trade.get("price"), "trade.price", positive=True)
            trade_quantity = _decimal(latest_trade.get("qty"), "trade.qty", positive=True)
            trade_time = _int(latest_trade.get("time"), "trade.time")
            ticker = self._get_json("/api/v3/ticker/24hr", {"symbol": symbol}, capture_raw=capture_raw)
            if not isinstance(ticker, dict):
                raise ValueError("24-hour ticker response shape is invalid")
            ticker_last = _decimal(ticker.get("lastPrice"), "ticker.lastPrice", positive=True)
            volume_base = _decimal(ticker.get("volume"), "ticker.volume", nonnegative=True)
            volume_quote = _decimal(ticker.get("quoteVolume"), "ticker.quoteVolume", nonnegative=True)
            ticker_close = _int(ticker.get("closeTime"), "ticker.closeTime")
            if ticker.get("symbol") != symbol:
                raise ValueError("24-hour ticker returned a different symbol")
            server_time = self._get_json("/api/v3/time", {}, capture_raw=capture_raw)
            if not isinstance(server_time, dict):
                raise ValueError("server time response shape is invalid")
            server_ms = _int(server_time.get("serverTime"), "serverTime")
            if trade_time > server_ms + MAX_CLOCK_FUTURE_SKEW_MS:
                raise ValueError("latest trade time is ahead of exchange server time")
            if ticker_close > server_ms + MAX_CLOCK_FUTURE_SKEW_MS:
                raise ValueError("ticker close time is ahead of exchange server time")
            trade_age_ms = server_ms - trade_time
            if trade_age_ms < -MAX_CLOCK_FUTURE_SKEW_MS:
                raise ValueError("latest trade timestamp is in the future")
            if trade_age_ms > MAX_TRADE_AGE_MS:
                raise ValueError("latest trade is stale")
            reference_price: Decimal | None = None
            reference_source = "NOT_APPLICABLE"
            if rules.min_notional_applies_to_market:
                if rules.min_notional_avg_price_mins == 0:
                    reference_price = trade_price
                    reference_source = "LATEST_PUBLIC_TRADE_AVG_PRICE_MINS_0"
                else:
                    average = self._get_json(
                        "/api/v3/avgPrice", {"symbol": symbol}, capture_raw=capture_raw
                    )
                    # Binance's documented avgPrice object contains mins, price,
                    # and closeTime; it does not echo symbol. Identity is bound
                    # by the fixed ETHUSDT request parameter in the receipt URL.
                    if not isinstance(average, dict):
                        raise ValueError("average-price response shape is invalid")
                    if _int(average.get("mins"), "avgPrice.mins") != rules.min_notional_avg_price_mins:
                        raise ValueError("average-price window does not match the market filter")
                    reference_price = _decimal(average.get("price"), "avgPrice.price", positive=True)
                    average_close = _int(average.get("closeTime"), "avgPrice.closeTime")
                    if average_close > server_ms + MAX_CLOCK_FUTURE_SKEW_MS:
                        raise ValueError("average-price timestamp is ahead of exchange server time")
                    if server_ms - average_close > MAX_TRADE_AGE_MS:
                        raise ValueError("minimum-notional average price is stale")
                    reference_source = f"BINANCE_AVERAGE_PRICE_{rules.min_notional_avg_price_mins}M"
            kline_payload = self._get_json(
                "/api/v3/klines",
                {"symbol": symbol, "interval": "5m", "limit": str(STRATEGY_CANDLE_LIMIT)},
                capture_raw=capture_raw,
            )
            candles = _parse_closed_5m_candles(kline_payload, server_ms)
            if int((time.monotonic() - started) * 1000) > 20_000:
                raise ValueError("market-data acquisition exceeded the 20-second cycle limit")
            return SpotMarketSnapshot(
                symbol=symbol,
                rules=rules,
                bids=bids,
                asks=asks,
                book_last_update_id=last_update_id,
                latest_trade_price=trade_price,
                latest_trade_quantity=trade_quantity,
                latest_trade_time_ms=trade_time,
                ticker_last_price=ticker_last,
                volume_24h_base=volume_base,
                volume_24h_quote=volume_quote,
                ticker_close_time_ms=ticker_close,
                exchange_server_time_ms=server_ms,
                collected_at_utc=_utc_now_text(),
                market_freshness_status="FRESH" if trade_age_ms <= MAX_TRADE_AGE_MS else "STALE",
                latest_trade_age_ms=trade_age_ms,
                book_time_quality="LOCAL_REQUEST_ARRIVAL_ONLY; REST_DEPTH_HAS_NO_EVENT_TIMESTAMP",
                market_reference_price=reference_price,
                market_reference_price_source=reference_source,
                candles_5m=candles,
                request_receipts=self.receipts,
                raw_responses=tuple(self._raw_responses),
            )
        except BinanceSpotDataError:
            raise
        except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
            raise BinanceSpotDataError(
                f"market-data validation failed: {str(exc)[:180]}",
                receipts=self.receipts,
            ) from exc

