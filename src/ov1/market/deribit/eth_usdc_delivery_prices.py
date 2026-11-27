"""Narrow ETH_USDC delivery-price parsing and fixture-only expiry joining.

This module does not issue requests, mint admitted research outcomes, or connect
to the BTC-specific P/Q authority.  A caller must retain the raw request,
response, and retrieval receipt separately before treating any parsed row as
source evidence.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import ssl
import time as monotonic_time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit

ETH_USDC_DELIVERY_ENDPOINT = "https://www.deribit.com/api/v2/public/get_delivery_prices"
ETH_USDC_DELIVERY_INDEX = "eth_usdc"
ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES = 1024 * 1024
ETH_USDC_DELIVERY_GET_TIMEOUT_SECONDS = 30
ETH_USDC_DELIVERY_GET_COUNT = 10
ETH_USDC_DELIVERY_JOIN_CLASS = "DIAGNOSTIC_ONLY_NOT_ADMITTED"
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_SYMBOL_RE = re.compile(
    r"ETH_USDC-(?P<expiry>\d{1,2}[A-Z]{3}\d{2})-"
    r"(?P<strike>\d+(?:\.\d+)?)-(?P<side>[CP])\Z"
)


class EthUsdcDeliveryPriceError(ValueError):
    """The response or proposed expiry join fails a source contract."""


@dataclass(frozen=True, slots=True)
class EthUsdcDeliveryPricesGetRequest:
    """Exact production query-string GET request; it carries no JSON-RPC ID/body."""

    method: str
    url: str
    body: None
    index_name: str
    offset: int
    count: int


@dataclass(frozen=True, slots=True)
class EthUsdcHttpGetResponse:
    """One bounded HTTP response with transport timestamps and retained headers."""

    http_status: int
    body: bytes
    headers: tuple[tuple[str, str], ...]
    request_started_utc: datetime
    response_received_utc: datetime


@dataclass(frozen=True, slots=True)
class EthUsdcDeliveryPricesPage:
    """One parsed delivery-price page; it is source evidence, not an admitted label."""

    request_url: str
    request_url_sha256: str
    response_id: str | int | None
    response_id_present: bool
    records_total: int
    offset: int
    count: int
    next_offset: int
    has_more: bool
    rows: tuple[EthUsdcDeliveryPriceRow, ...]
    response_sha256: str
    response_bytes: int
    request_started_utc: datetime
    response_received_utc: datetime


class EthUsdcPublicGetClient(Protocol):
    """Injected HTTP boundary for deterministic request/response tests."""

    def get(
        self,
        request: EthUsdcDeliveryPricesGetRequest,
        *,
        timeout_seconds: int,
        max_response_bytes: int,
    ) -> EthUsdcHttpGetResponse: ...


def build_eth_usdc_delivery_prices_get_request(
    parameters: Mapping[str, object],
) -> EthUsdcDeliveryPricesGetRequest:
    """Build the mission's exact no-body production GET and reject extras."""
    expected_keys = {"index_name", "offset", "count"}
    if set(parameters) != expected_keys:
        missing = sorted(expected_keys - set(parameters))
        extra = sorted(set(parameters) - expected_keys)
        raise EthUsdcDeliveryPriceError(
            f"query parameters must be exact; missing={missing}, extra={extra}"
        )
    index_name = parameters["index_name"]
    offset = parameters["offset"]
    count = parameters["count"]
    if index_name != ETH_USDC_DELIVERY_INDEX:
        raise EthUsdcDeliveryPriceError("query requires index_name=eth_usdc")
    if type(offset) is not int or offset != 0:
        raise EthUsdcDeliveryPriceError("query requires integer offset=0")
    if type(count) is not int or count != ETH_USDC_DELIVERY_GET_COUNT:
        raise EthUsdcDeliveryPriceError("query requires integer count=10")
    query = urlencode(
        (
            ("index_name", ETH_USDC_DELIVERY_INDEX),
            ("offset", 0),
            ("count", ETH_USDC_DELIVERY_GET_COUNT),
        )
    )
    request = EthUsdcDeliveryPricesGetRequest(
        method="GET",
        url=f"{ETH_USDC_DELIVERY_ENDPOINT}?{query}",
        body=None,
        index_name=ETH_USDC_DELIVERY_INDEX,
        offset=0,
        count=ETH_USDC_DELIVERY_GET_COUNT,
    )
    _validate_eth_usdc_delivery_get_request(request)
    return request


def request_eth_usdc_delivery_prices_page(
    request: EthUsdcDeliveryPricesGetRequest,
    *,
    client: EthUsdcPublicGetClient,
) -> tuple[EthUsdcHttpGetResponse, EthUsdcDeliveryPricesPage]:
    """Issue one injected GET and strictly parse its response."""
    _validate_eth_usdc_delivery_get_request(request)
    raw = client.get(
        request,
        timeout_seconds=ETH_USDC_DELIVERY_GET_TIMEOUT_SECONDS,
        max_response_bytes=ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES,
    )
    page = parse_eth_usdc_delivery_prices_get_response(request, raw)
    return raw, page


class BoundedEthUsdcDeliveryPricesGetClient:
    """Direct TLS GET client with no redirects, retries, credentials, or body."""

    def get(
        self,
        request: EthUsdcDeliveryPricesGetRequest,
        *,
        timeout_seconds: int,
        max_response_bytes: int,
    ) -> EthUsdcHttpGetResponse:
        _validate_eth_usdc_delivery_get_request(request)
        if timeout_seconds != ETH_USDC_DELIVERY_GET_TIMEOUT_SECONDS:
            raise EthUsdcDeliveryPriceError("GET timeout must be exactly 30 seconds")
        if max_response_bytes != ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES:
            raise EthUsdcDeliveryPriceError("GET response cap must be exactly 1 MiB")

        parsed_url = urlsplit(request.url)
        started = datetime.now(UTC)
        deadline = monotonic_time.monotonic() + timeout_seconds
        connection = http.client.HTTPSConnection(
            parsed_url.hostname,
            port=parsed_url.port or 443,
            timeout=timeout_seconds,
            context=ssl.create_default_context(),
        )
        try:
            connection.request(
                "GET",
                f"{parsed_url.path}?{parsed_url.query}",
                body=None,
                headers={
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                    "User-Agent": "OV1-Delivery-Source-Recovery-012R/1.0",
                },
            )
            response = connection.getresponse()
            content_length_text = response.getheader("Content-Length")
            content_length = (
                int(content_length_text)
                if content_length_text is not None and content_length_text.isdigit()
                else None
            )
            if content_length is not None and content_length > max_response_bytes:
                raise EthUsdcDeliveryPriceError("HTTP response declares a body larger than 1 MiB")
            body = bytearray()
            if content_length is not None:
                while len(body) < content_length:
                    _set_remaining_socket_timeout(connection, deadline)
                    chunk = response.read(min(65536, content_length - len(body)))
                    if not chunk:
                        raise EthUsdcDeliveryPriceError(
                            "HTTP response body ended before Content-Length"
                        )
                    body.extend(chunk)
            else:
                while True:
                    remaining = max_response_bytes - len(body)
                    if remaining == 0:
                        raise EthUsdcDeliveryPriceError(
                            "HTTP response reached 1 MiB without a completion marker"
                        )
                    _set_remaining_socket_timeout(connection, deadline)
                    chunk = response.read(min(65536, remaining))
                    if not chunk:
                        break
                    body.extend(chunk)
            if len(body) > max_response_bytes:
                raise EthUsdcDeliveryPriceError("HTTP response body exceeds 1 MiB")
            received = datetime.now(UTC)
            headers = tuple((name.lower(), value.strip()) for name, value in response.getheaders())
            return EthUsdcHttpGetResponse(
                http_status=response.status,
                body=bytes(body),
                headers=headers,
                request_started_utc=started,
                response_received_utc=received,
            )
        finally:
            connection.close()


def parse_eth_usdc_delivery_prices_get_response(
    request: EthUsdcDeliveryPricesGetRequest,
    response: EthUsdcHttpGetResponse,
) -> EthUsdcDeliveryPricesPage:
    """Parse an exact query-string GET without requiring a JSON-RPC request ID."""
    _validate_eth_usdc_delivery_get_request(request)
    if type(response.http_status) is not int or response.http_status != 200:
        raise EthUsdcDeliveryPriceError(
            f"delivery-price GET HTTP status is {response.http_status}, expected 200"
        )
    header_map = dict(response.headers)
    if header_map.get("content-encoding", "identity").lower() not in ("", "identity"):
        raise EthUsdcDeliveryPriceError("compressed response encoding is not accepted")
    if not isinstance(response.body, bytes) or not response.body:
        raise EthUsdcDeliveryPriceError("delivery-price GET response body must be nonempty bytes")
    if len(response.body) > ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES:
        raise EthUsdcDeliveryPriceError("delivery-price response exceeds the 1 MiB limit")
    started = _require_utc(response.request_started_utc, "request_started_utc")
    received = _require_utc(response.response_received_utc, "response_received_utc")
    if received < started:
        raise EthUsdcDeliveryPriceError("response receipt precedes request start")
    try:
        payload = json.loads(
            response.body.decode("utf-8"),
            parse_float=Decimal,
            parse_constant=_reject_nonfinite_json_constant,
            object_pairs_hook=_reject_duplicate_json_keys,
        )
    except UnicodeDecodeError as exc:
        raise EthUsdcDeliveryPriceError("response is not UTF-8 JSON") from exc
    except (json.JSONDecodeError, InvalidOperation, ValueError) as exc:
        raise EthUsdcDeliveryPriceError(f"response JSON is invalid: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        raise EthUsdcDeliveryPriceError("response JSON-RPC version is not 2.0")
    if "error" in payload or not isinstance(payload.get("result"), dict):
        raise EthUsdcDeliveryPriceError("response has an RPC error or lacks result")
    response_id_present = "id" in payload
    response_id = payload.get("id")
    if response_id_present and response_id is not None and type(response_id) not in (int, str):
        raise EthUsdcDeliveryPriceError("response id must be an integer, string, or null")

    result = payload["result"]
    records_total = _parse_nonnegative_integer(result.get("records_total"))
    raw_rows = result.get("data")
    if not isinstance(raw_rows, list):
        raise EthUsdcDeliveryPriceError("result.data must be an array")
    expected_row_count = min(request.count, max(records_total - request.offset, 0))
    if len(raw_rows) != expected_row_count:
        raise EthUsdcDeliveryPriceError("response page is incomplete for records_total and count")
    rows: list[EthUsdcDeliveryPriceRow] = []
    seen_dates: set[date] = set()
    for raw_row in raw_rows:
        if not isinstance(raw_row, dict) or set(raw_row) != {"date", "delivery_price"}:
            raise EthUsdcDeliveryPriceError(
                "delivery row must contain only date and delivery_price"
            )
        raw_date = raw_row["date"]
        if not isinstance(raw_date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date):
            raise EthUsdcDeliveryPriceError("delivery date must use YYYY-MM-DD")
        try:
            event_date = date.fromisoformat(raw_date)
        except ValueError as exc:
            raise EthUsdcDeliveryPriceError("delivery date is invalid") from exc
        if event_date in seen_dates:
            raise EthUsdcDeliveryPriceError("delivery response contains a duplicate date")
        seen_dates.add(event_date)
        raw_price = raw_row["delivery_price"]
        if type(raw_price) not in (int, Decimal):
            raise EthUsdcDeliveryPriceError("delivery_price must be a JSON number")
        price = Decimal(raw_price)
        if not price.is_finite() or price <= 0:
            raise EthUsdcDeliveryPriceError("delivery_price must be finite and positive")
        rows.append(EthUsdcDeliveryPriceRow(event_date, price))

    next_offset = request.offset + len(rows)
    return EthUsdcDeliveryPricesPage(
        request_url=request.url,
        request_url_sha256=hashlib.sha256(request.url.encode("ascii")).hexdigest(),
        response_id=response_id if isinstance(response_id, (int, str)) else None,
        response_id_present=response_id_present,
        records_total=records_total,
        offset=request.offset,
        count=request.count,
        next_offset=next_offset,
        has_more=next_offset < records_total,
        rows=tuple(rows),
        response_sha256=hashlib.sha256(response.body).hexdigest(),
        response_bytes=len(response.body),
        request_started_utc=started,
        response_received_utc=received,
    )


def _validate_eth_usdc_delivery_get_request(
    request: EthUsdcDeliveryPricesGetRequest,
) -> None:
    if type(request) is not EthUsdcDeliveryPricesGetRequest:
        raise EthUsdcDeliveryPriceError("request must use the exact ETH_USDC GET contract")
    if request.method != "GET" or request.body is not None:
        raise EthUsdcDeliveryPriceError("delivery source request must be GET with no body")
    if (
        request.index_name != ETH_USDC_DELIVERY_INDEX
        or type(request.offset) is not int
        or request.offset != 0
        or type(request.count) is not int
        or request.count != ETH_USDC_DELIVERY_GET_COUNT
    ):
        raise EthUsdcDeliveryPriceError("delivery source request parameters are not exact")
    parsed_url = urlsplit(request.url)
    if (
        parsed_url.scheme != "https"
        or parsed_url.hostname != "www.deribit.com"
        or parsed_url.port not in (None, 443)
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.fragment
        or parsed_url.path != "/api/v2/public/get_delivery_prices"
    ):
        raise EthUsdcDeliveryPriceError(
            "request endpoint is not the exact production public endpoint"
        )
    expected_pairs = [
        ("index_name", "eth_usdc"),
        ("offset", "0"),
        ("count", "10"),
    ]
    if parse_qsl(parsed_url.query, keep_blank_values=True, strict_parsing=True) != expected_pairs:
        raise EthUsdcDeliveryPriceError(
            "request URL query is missing, extra, or misordered parameters"
        )
    expected_query = urlencode(expected_pairs)
    expected_url = f"{ETH_USDC_DELIVERY_ENDPOINT}?{expected_query}"
    if request.url != expected_url:
        raise EthUsdcDeliveryPriceError("request URL is not the exact URL-encoded request")


def _set_remaining_socket_timeout(
    connection: http.client.HTTPSConnection,
    deadline_monotonic: float,
) -> None:
    remaining = deadline_monotonic - monotonic_time.monotonic()
    if remaining <= 0:
        raise TimeoutError("30-second delivery-price GET deadline reached")
    if connection.sock is not None:
        connection.sock.settimeout(remaining)


@dataclass(frozen=True, slots=True)
class EthUsdcDeliveryPriceRow:
    event_date: date
    delivery_price_usdc_per_eth: Decimal


@dataclass(frozen=True, slots=True)
class EthUsdcDeliveryPriceResponse:
    index_name: str
    requested_date: date
    request_id: int
    records_total: int
    rows: tuple[EthUsdcDeliveryPriceRow, ...]
    response_sha256: str
    response_bytes: int
    retrieval_started_utc: datetime
    retrieval_completed_utc: datetime


@dataclass(frozen=True, slots=True)
class FrozenEthUsdcEntryQuote:
    """Minimal frozen quote/terms binding for a diagnostic expiry join.

    `entry_debit_usdc` is the precomputed total debit for the frozen quantity.
    This contract does not assert that a quote was filled or executable.
    """

    instrument_name: str
    product_family: str
    index_name: str
    settlement_currency: str
    expiration_timestamp_ms: int
    option_side: Literal["call", "put"]
    strike_usdc_per_eth: Decimal
    contract_multiplier_eth: Decimal
    quantity_contracts: Decimal
    entry_timestamp_utc: datetime
    entry_debit_usdc: Decimal
    entry_fees_usdc: Decimal
    settlement_fees_usdc: Decimal | None
    other_costs_usdc: Decimal
    quote_sha256: str
    instrument_metadata_sha256: str


@dataclass(frozen=True, slots=True)
class EthUsdcExpiryJoinDiagnostic:
    instrument_name: str
    expiry_utc: datetime
    settlement_price_usdc_per_eth: Decimal
    gross_payoff_usdc: Decimal
    entry_debit_usdc: Decimal
    entry_fees_usdc: Decimal
    settlement_fees_usdc: Decimal | None
    other_costs_usdc: Decimal
    fees_and_other_costs_usdc: Decimal | None
    pnl_after_known_costs_usdc: Decimal
    scenario_net_pnl_usdc: Decimal | None
    fee_scenario_status: str
    outcome_available_at_utc: datetime
    quote_sha256: str
    instrument_metadata_sha256: str
    response_sha256: str
    evidence_class: str = ETH_USDC_DELIVERY_JOIN_CLASS


def eth_usdc_daily_expiry_utc(expiration_timestamp_ms: int) -> datetime:
    """Require an exact 08:00 UTC ETH_USDC linear-options expiry timestamp."""
    if type(expiration_timestamp_ms) is not int or expiration_timestamp_ms <= 0:
        raise EthUsdcDeliveryPriceError("expiry timestamp must be positive integer milliseconds")
    try:
        expiry = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=expiration_timestamp_ms)
    except OverflowError as exc:
        raise EthUsdcDeliveryPriceError("expiry timestamp is outside the supported range") from exc
    if expiry.timetz() != time(8, 0, tzinfo=UTC) or expiry.microsecond != 0:
        raise EthUsdcDeliveryPriceError("ETH_USDC daily option expiry must be exactly 08:00:00 UTC")
    return expiry


def parse_eth_usdc_delivery_prices_response(
    response_body: bytes,
    *,
    http_status: int,
    expected_request_id: int,
    requested_index_name: str,
    requested_date: date,
    retrieval_started_utc: datetime,
    retrieval_completed_utc: datetime,
) -> EthUsdcDeliveryPriceResponse:
    """Validate one bounded, exact-date Deribit JSON-RPC response."""
    if type(http_status) is not int or http_status != 200:
        raise EthUsdcDeliveryPriceError("delivery-price response HTTP status is not 200")
    if requested_index_name != ETH_USDC_DELIVERY_INDEX:
        raise EthUsdcDeliveryPriceError("ETH_USDC delivery query must use index_name=eth_usdc")
    if type(expected_request_id) is not int or expected_request_id <= 0:
        raise EthUsdcDeliveryPriceError("request id must be a positive integer")
    if not isinstance(requested_date, date) or isinstance(requested_date, datetime):
        raise EthUsdcDeliveryPriceError("requested delivery date must be a calendar date")
    started = _require_utc(retrieval_started_utc, "retrieval_started_utc")
    completed = _require_utc(retrieval_completed_utc, "retrieval_completed_utc")
    if completed < started:
        raise EthUsdcDeliveryPriceError("response completion precedes request start")
    if not isinstance(response_body, bytes) or not response_body:
        raise EthUsdcDeliveryPriceError("response body must be nonempty bytes")
    if len(response_body) > ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES:
        raise EthUsdcDeliveryPriceError("delivery-price response exceeds the 1 MiB limit")

    try:
        payload = json.loads(
            response_body.decode("utf-8"),
            parse_float=Decimal,
            parse_constant=_reject_nonfinite_json_constant,
            object_pairs_hook=_reject_duplicate_json_keys,
        )
    except UnicodeDecodeError as exc:
        raise EthUsdcDeliveryPriceError("response is not UTF-8 JSON") from exc
    except (json.JSONDecodeError, InvalidOperation, ValueError) as exc:
        raise EthUsdcDeliveryPriceError(f"response JSON is invalid: {exc}") from exc

    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        raise EthUsdcDeliveryPriceError("response JSON-RPC version is not 2.0")
    if type(payload.get("id")) is not int or payload["id"] != expected_request_id:
        raise EthUsdcDeliveryPriceError("response id does not exactly match request id")
    if "error" in payload or not isinstance(payload.get("result"), dict):
        raise EthUsdcDeliveryPriceError("response has an RPC error or lacks result")
    result = payload["result"]
    records_total = _parse_nonnegative_integer(result.get("records_total"))
    raw_rows = result.get("data")
    if not isinstance(raw_rows, list):
        raise EthUsdcDeliveryPriceError("result.data must be an array")
    if records_total != len(raw_rows) or records_total > 1:
        raise EthUsdcDeliveryPriceError(
            "exact-date query is incomplete or returned more than one delivery row"
        )

    rows: list[EthUsdcDeliveryPriceRow] = []
    for raw_row in raw_rows:
        if not isinstance(raw_row, dict) or set(raw_row) != {"date", "delivery_price"}:
            raise EthUsdcDeliveryPriceError(
                "delivery row must contain only date and delivery_price"
            )
        raw_date = raw_row["date"]
        if not isinstance(raw_date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date):
            raise EthUsdcDeliveryPriceError("delivery date must use YYYY-MM-DD")
        try:
            event_date = date.fromisoformat(raw_date)
        except ValueError as exc:
            raise EthUsdcDeliveryPriceError("delivery date is invalid") from exc
        if event_date != requested_date:
            raise EthUsdcDeliveryPriceError("delivery row date differs from exact requested date")
        raw_price = raw_row["delivery_price"]
        if type(raw_price) not in (int, Decimal):
            raise EthUsdcDeliveryPriceError("delivery_price must be a JSON number")
        price = Decimal(raw_price)
        if not price.is_finite() or price <= 0:
            raise EthUsdcDeliveryPriceError("delivery_price must be finite and positive")
        rows.append(EthUsdcDeliveryPriceRow(event_date, price))

    return EthUsdcDeliveryPriceResponse(
        index_name=ETH_USDC_DELIVERY_INDEX,
        requested_date=requested_date,
        request_id=expected_request_id,
        records_total=records_total,
        rows=tuple(rows),
        response_sha256=hashlib.sha256(response_body).hexdigest(),
        response_bytes=len(response_body),
        retrieval_started_utc=started,
        retrieval_completed_utc=completed,
    )


def join_eth_usdc_expiry_diagnostic(
    quote: FrozenEthUsdcEntryQuote,
    response: EthUsdcDeliveryPriceResponse,
) -> EthUsdcExpiryJoinDiagnostic:
    """Join one frozen quote to a same-date outcome; result remains diagnostic only."""
    if type(response) is not EthUsdcDeliveryPriceResponse:
        raise EthUsdcDeliveryPriceError("response must use the exact-date delivery contract")
    return _join_eth_usdc_expiry_diagnostic_row(
        quote,
        index_name=response.index_name,
        requested_date=response.requested_date,
        rows=response.rows,
        response_sha256=response.response_sha256,
        retrieval_started_utc=response.retrieval_started_utc,
        retrieval_completed_utc=response.retrieval_completed_utc,
    )


def join_eth_usdc_expiry_page_diagnostic(
    quote: FrozenEthUsdcEntryQuote,
    page: EthUsdcDeliveryPricesPage,
) -> EthUsdcExpiryJoinDiagnostic:
    """Join an exact-expiry row from the bounded public GET page, without substitution."""
    if type(page) is not EthUsdcDeliveryPricesPage:
        raise EthUsdcDeliveryPriceError("page must use the validated ETH_USDC GET contract")
    expected_request = build_eth_usdc_delivery_prices_get_request(
        {"index_name": ETH_USDC_DELIVERY_INDEX, "offset": 0, "count": 10}
    )
    if page.request_url != expected_request.url:
        raise EthUsdcDeliveryPriceError(
            "delivery page request does not bind exact index_name=eth_usdc"
        )
    if (
        not isinstance(page.request_url_sha256, str)
        or hashlib.sha256(page.request_url.encode("ascii")).hexdigest() != page.request_url_sha256
    ):
        raise EthUsdcDeliveryPriceError("delivery page request URL hash does not reconcile")
    if (
        type(page.offset) is not int
        or page.offset != 0
        or type(page.count) is not int
        or page.count != ETH_USDC_DELIVERY_GET_COUNT
        or type(page.records_total) is not int
        or page.records_total < 0
    ):
        raise EthUsdcDeliveryPriceError("delivery page pagination identity is invalid")
    expected_row_count = min(page.count, max(page.records_total - page.offset, 0))
    if (
        type(page.rows) is not tuple
        or len(page.rows) != expected_row_count
        or page.next_offset != page.offset + len(page.rows)
        or type(page.has_more) is not bool
        or page.has_more != (page.next_offset < page.records_total)
    ):
        raise EthUsdcDeliveryPriceError("delivery page completeness metadata does not reconcile")
    if (
        type(page.response_bytes) is not int
        or page.response_bytes <= 0
        or page.response_bytes > ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES
    ):
        raise EthUsdcDeliveryPriceError("delivery page response size is invalid")
    _require_sha256(page.response_sha256, "response_sha256")
    started = _require_utc(page.request_started_utc, "request_started_utc")
    received = _require_utc(page.response_received_utc, "response_received_utc")
    if received < started:
        raise EthUsdcDeliveryPriceError("response receipt precedes request start")

    expiry = eth_usdc_daily_expiry_utc(quote.expiration_timestamp_ms)
    seen_dates: set[date] = set()
    target_rows: list[EthUsdcDeliveryPriceRow] = []
    for row in page.rows:
        if type(row) is not EthUsdcDeliveryPriceRow:
            raise EthUsdcDeliveryPriceError("delivery page contains a malformed row")
        if row.event_date in seen_dates:
            raise EthUsdcDeliveryPriceError("delivery page contains a duplicate date")
        seen_dates.add(row.event_date)
        _require_positive_decimal(row.delivery_price_usdc_per_eth, "delivery_price_usdc_per_eth")
        if row.event_date == expiry.date():
            target_rows.append(row)
    if len(target_rows) != 1:
        raise EthUsdcDeliveryPriceError(
            "exact target expiry date is absent or duplicated in delivery page"
        )

    return _join_eth_usdc_expiry_diagnostic_row(
        quote,
        index_name=ETH_USDC_DELIVERY_INDEX,
        requested_date=expiry.date(),
        rows=tuple(target_rows),
        response_sha256=page.response_sha256,
        retrieval_started_utc=started,
        retrieval_completed_utc=received,
    )


def _join_eth_usdc_expiry_diagnostic_row(
    quote: FrozenEthUsdcEntryQuote,
    *,
    index_name: str,
    requested_date: date,
    rows: tuple[EthUsdcDeliveryPriceRow, ...],
    response_sha256: str,
    retrieval_started_utc: datetime,
    retrieval_completed_utc: datetime,
) -> EthUsdcExpiryJoinDiagnostic:
    if quote.product_family != "ETH_LINEAR_USDC_OPTIONS":
        raise EthUsdcDeliveryPriceError("quote is not ETH linear USDC options")
    if quote.index_name != ETH_USDC_DELIVERY_INDEX or index_name != ETH_USDC_DELIVERY_INDEX:
        raise EthUsdcDeliveryPriceError("quote and delivery source must both bind eth_usdc")
    if quote.settlement_currency != "USDC":
        raise EthUsdcDeliveryPriceError("ETH_USDC option settlement currency must be USDC")
    if quote.option_side not in ("call", "put"):
        raise EthUsdcDeliveryPriceError("option side must be call or put")
    expiry = eth_usdc_daily_expiry_utc(quote.expiration_timestamp_ms)
    symbol_match = _SYMBOL_RE.fullmatch(quote.instrument_name)
    if symbol_match is None:
        raise EthUsdcDeliveryPriceError("instrument name is not an ETH_USDC dated option symbol")
    try:
        symbol_date = datetime.strptime(symbol_match.group("expiry"), "%d%b%y").date()
        symbol_strike = Decimal(symbol_match.group("strike"))
    except (ValueError, InvalidOperation) as exc:
        raise EthUsdcDeliveryPriceError("instrument symbol date or strike is malformed") from exc
    expected_side = "C" if quote.option_side == "call" else "P"
    if (
        symbol_date != expiry.date()
        or symbol_strike != quote.strike_usdc_per_eth
        or symbol_match.group("side") != expected_side
    ):
        raise EthUsdcDeliveryPriceError(
            "frozen terms conflict with exact option instrument identity"
        )
    if (
        quote.entry_timestamp_utc.tzinfo is None
        or quote.entry_timestamp_utc.utcoffset() != timedelta(0)
    ):
        raise EthUsdcDeliveryPriceError("entry timestamp must be timezone-aware UTC")
    if quote.entry_timestamp_utc >= expiry:
        raise EthUsdcDeliveryPriceError("entry quote must precede the exact option expiry")
    if requested_date != expiry.date() or len(rows) != 1:
        raise EthUsdcDeliveryPriceError("one exact-date official delivery row is required")
    if rows[0].event_date != expiry.date():
        raise EthUsdcDeliveryPriceError("delivery row date does not match instrument expiry")
    started = _require_utc(retrieval_started_utc, "retrieval_started_utc")
    completed = _require_utc(retrieval_completed_utc, "retrieval_completed_utc")
    if completed < started:
        raise EthUsdcDeliveryPriceError("response completion precedes request start")
    if started < expiry:
        raise EthUsdcDeliveryPriceError("outcome retrieval began before expiry")
    _require_sha256(quote.quote_sha256, "quote_sha256")
    _require_sha256(quote.instrument_metadata_sha256, "instrument_metadata_sha256")
    _require_sha256(response_sha256, "response_sha256")
    _require_nonnegative_decimal(quote.entry_debit_usdc, "entry_debit_usdc")
    _require_nonnegative_decimal(quote.entry_fees_usdc, "entry_fees_usdc")
    if quote.settlement_fees_usdc is not None:
        _require_nonnegative_decimal(quote.settlement_fees_usdc, "settlement_fees_usdc")
    _require_nonnegative_decimal(quote.other_costs_usdc, "other_costs_usdc")
    _require_positive_decimal(quote.strike_usdc_per_eth, "strike_usdc_per_eth")
    _require_positive_decimal(quote.contract_multiplier_eth, "contract_multiplier_eth")
    _require_positive_decimal(quote.quantity_contracts, "quantity_contracts")

    settlement_price = rows[0].delivery_price_usdc_per_eth
    _require_positive_decimal(settlement_price, "delivery_price_usdc_per_eth")
    intrinsic = (
        max(settlement_price - quote.strike_usdc_per_eth, Decimal(0))
        if quote.option_side == "call"
        else max(quote.strike_usdc_per_eth - settlement_price, Decimal(0))
    )
    gross_payoff = intrinsic * quote.contract_multiplier_eth * quote.quantity_contracts
    pnl_after_known_costs = (
        gross_payoff - quote.entry_debit_usdc - quote.entry_fees_usdc - quote.other_costs_usdc
    )
    if quote.settlement_fees_usdc is None:
        fees_and_costs = None
        net_pnl = None
        fee_status = "SETTLEMENT_FEE_UNKNOWN"
    else:
        fees_and_costs = quote.entry_fees_usdc + quote.settlement_fees_usdc + quote.other_costs_usdc
        net_pnl = pnl_after_known_costs - quote.settlement_fees_usdc
        fee_status = "COMPLETE_ASSUMED_SCENARIO"
    return EthUsdcExpiryJoinDiagnostic(
        instrument_name=quote.instrument_name,
        expiry_utc=expiry,
        settlement_price_usdc_per_eth=settlement_price,
        gross_payoff_usdc=gross_payoff,
        entry_debit_usdc=quote.entry_debit_usdc,
        entry_fees_usdc=quote.entry_fees_usdc,
        settlement_fees_usdc=quote.settlement_fees_usdc,
        other_costs_usdc=quote.other_costs_usdc,
        fees_and_other_costs_usdc=fees_and_costs,
        pnl_after_known_costs_usdc=pnl_after_known_costs,
        scenario_net_pnl_usdc=net_pnl,
        fee_scenario_status=fee_status,
        outcome_available_at_utc=completed,
        quote_sha256=quote.quote_sha256,
        instrument_metadata_sha256=quote.instrument_metadata_sha256,
        response_sha256=response_sha256,
    )


def _parse_nonnegative_integer(value: object) -> int:
    if type(value) is int and value >= 0:
        return value
    if (
        isinstance(value, Decimal)
        and value.is_finite()
        and value >= 0
        and value == value.to_integral_value()
    ):
        return int(value)
    raise EthUsdcDeliveryPriceError("records_total must be a nonnegative integer")


def _require_utc(value: datetime, label: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise EthUsdcDeliveryPriceError(f"{label} must be timezone-aware UTC")
    return value.astimezone(UTC)


def _require_sha256(value: str, label: str) -> None:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise EthUsdcDeliveryPriceError(f"{label} must be a lowercase SHA-256")


def _require_nonnegative_decimal(value: Decimal, label: str) -> None:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise EthUsdcDeliveryPriceError(f"{label} must be a finite nonnegative Decimal")


def _require_positive_decimal(value: Decimal, label: str) -> None:
    if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
        raise EthUsdcDeliveryPriceError(f"{label} must be a finite positive Decimal")


def _reject_nonfinite_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant is forbidden: {value}")


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key is forbidden: {key}")
        result[key] = value
    return result
