from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from ov1.market.deribit.eth_usdc_delivery_prices import (
    ETH_USDC_DELIVERY_ENDPOINT,
    ETH_USDC_DELIVERY_GET_COUNT,
    ETH_USDC_DELIVERY_GET_TIMEOUT_SECONDS,
    ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES,
    EthUsdcDeliveryPriceError,
    EthUsdcDeliveryPricesGetRequest,
    EthUsdcHttpGetResponse,
    build_eth_usdc_delivery_prices_get_request,
    parse_eth_usdc_delivery_prices_get_response,
    request_eth_usdc_delivery_prices_page,
)

D = Decimal
PARAMETERS = {"index_name": "eth_usdc", "offset": 0, "count": 10}
STARTED = datetime(2026, 11, 4, 14, 0, tzinfo=UTC)
RECEIVED = STARTED + timedelta(milliseconds=12)


def _rows(count: int = 10) -> list[dict[str, object]]:
    first = date(2026, 11, 4)
    return [
        {"date": (first - timedelta(days=i)).isoformat(), "delivery_price": 3000 + i}
        for i in range(count)
    ]


def _body(
    *,
    rows: list[dict[str, object]] | None = None,
    records_total: int = 10,
    response_id: object = None,
    include_id: bool = True,
    error: dict[str, object] | None = None,
) -> bytes:
    payload: dict[str, object] = {"jsonrpc": "2.0"}
    if include_id:
        payload["id"] = response_id
    if error is not None:
        payload["error"] = error
    else:
        payload["result"] = {
            "records_total": records_total,
            "data": _rows() if rows is None else rows,
        }
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def _http_response(
    body: bytes | None = None,
    *,
    status: int = 200,
    headers: tuple[tuple[str, str], ...] = (("content-type", "application/json"),),
) -> EthUsdcHttpGetResponse:
    return EthUsdcHttpGetResponse(
        http_status=status,
        body=_body() if body is None else body,
        headers=headers,
        request_started_utc=STARTED,
        response_received_utc=RECEIVED,
    )


class FakeGetClient:
    def __init__(self, response: EthUsdcHttpGetResponse) -> None:
        self.response = response
        self.calls: list[tuple[EthUsdcDeliveryPricesGetRequest, int, int]] = []

    def get(
        self,
        request: EthUsdcDeliveryPricesGetRequest,
        *,
        timeout_seconds: int,
        max_response_bytes: int,
    ) -> EthUsdcHttpGetResponse:
        self.calls.append((request, timeout_seconds, max_response_bytes))
        return self.response


def test_builder_emits_exact_production_get_url_without_body_or_credentials() -> None:
    request = build_eth_usdc_delivery_prices_get_request(PARAMETERS)

    assert request.method == "GET"
    assert request.url == (f"{ETH_USDC_DELIVERY_ENDPOINT}?index_name=eth_usdc&offset=0&count=10")
    assert request.body is None
    assert request.index_name == "eth_usdc"
    assert request.offset == 0
    assert request.count == ETH_USDC_DELIVERY_GET_COUNT
    assert "@" not in request.url


@pytest.mark.parametrize(
    "parameters",
    [
        {},
        {"index_name": "eth_usdc", "offset": 0},
        {"index_name": "eth_usdc", "count": 10},
        {"offset": 0, "count": 10},
        {"index_name": "eth_usdc", "offset": 0, "count": 10, "extra": "no"},
        {"index_name": "btc_usdc", "offset": 0, "count": 10},
        {"index_name": "eth_usdc", "offset": 1, "count": 10},
        {"index_name": "eth_usdc", "offset": 0, "count": 9},
    ],
)
def test_builder_rejects_missing_or_unexpected_parameters(parameters: dict[str, object]) -> None:
    with pytest.raises(EthUsdcDeliveryPriceError):
        build_eth_usdc_delivery_prices_get_request(parameters)


def test_request_builder_and_parser_run_through_fake_client() -> None:
    request = build_eth_usdc_delivery_prices_get_request(PARAMETERS)
    fake = FakeGetClient(_http_response(_body(records_total=25, response_id=None)))

    raw, page = request_eth_usdc_delivery_prices_page(request, client=fake)

    assert len(fake.calls) == 1
    called_request, timeout_seconds, max_bytes = fake.calls[0]
    assert called_request == request
    assert timeout_seconds == ETH_USDC_DELIVERY_GET_TIMEOUT_SECONDS == 30
    assert max_bytes == ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES == 1024 * 1024
    assert raw.http_status == 200
    assert page.request_url == request.url
    assert page.response_id_present
    assert page.response_id is None
    assert page.records_total == 25
    assert page.offset == 0
    assert page.count == 10
    assert page.next_offset == 10
    assert page.has_more
    assert len(page.rows) == 10
    assert page.rows[0].event_date == date(2026, 11, 4)
    assert page.rows[0].delivery_price_usdc_per_eth == D("3000")
    assert page.response_bytes == len(raw.body)
    assert len(page.request_url_sha256) == len(page.response_sha256) == 64


def test_get_parser_accepts_absent_or_unmatched_response_id_without_correlation() -> None:
    request = build_eth_usdc_delivery_prices_get_request(PARAMETERS)
    absent = parse_eth_usdc_delivery_prices_get_response(
        request, _http_response(_body(records_total=10, include_id=False))
    )
    unmatched = parse_eth_usdc_delivery_prices_get_response(
        request, _http_response(_body(records_total=10, response_id=987654321))
    )

    assert absent.response_id_present is False
    assert absent.response_id is None
    assert unmatched.response_id_present is True
    assert unmatched.response_id == 987654321


def test_get_parser_rejects_tampered_request_before_calling_fake_client() -> None:
    request = build_eth_usdc_delivery_prices_get_request(PARAMETERS)
    tampered = replace(request, url=request.url + "&symbols=ETH_USDC")
    fake = FakeGetClient(_http_response())

    with pytest.raises(EthUsdcDeliveryPriceError, match="extra"):
        request_eth_usdc_delivery_prices_page(tampered, client=fake)
    assert fake.calls == []


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (_http_response(status=400), "HTTP status is 400"),
        (
            _http_response(_body(error={"code": -32602, "message": "Invalid params"})),
            "RPC error",
        ),
        (
            _http_response(b'{"jsonrpc":"2.0","id":true,"error":{"code":-32602}}'),
            "RPC error",
        ),
        (
            _http_response(_body(), headers=(("content-encoding", "gzip"),)),
            "compressed",
        ),
    ],
)
def test_http_and_rpc_failures_fail_closed(response: EthUsdcHttpGetResponse, message: str) -> None:
    request = build_eth_usdc_delivery_prices_get_request(PARAMETERS)
    with pytest.raises(EthUsdcDeliveryPriceError, match=message):
        parse_eth_usdc_delivery_prices_get_response(request, response)


@pytest.mark.parametrize(
    "rows",
    [
        [
            {"date": "2026-11-04", "delivery_price": 3000},
            {"date": "2026-11-04", "delivery_price": 3001},
        ],
        [{"date": "2026-02-30", "delivery_price": 3000}],
        [{"date": "2026-11-04", "delivery_price": 0}],
        [{"date": "2026-11-04", "delivery_price": -1}],
        [{"date": "2026-11-04", "delivery_price": "3000"}],
        [{"date": "2026-11-04", "delivery_price": float("nan")}],
    ],
)
def test_invalid_dates_prices_and_duplicate_dates_rejected(
    rows: list[dict[str, object]],
) -> None:
    request = build_eth_usdc_delivery_prices_get_request(PARAMETERS)
    raw = _http_response(_body(rows=rows, records_total=len(rows)))

    with pytest.raises(EthUsdcDeliveryPriceError):
        parse_eth_usdc_delivery_prices_get_response(request, raw)


def test_parser_rejects_page_count_mismatch_and_invalid_response_identity() -> None:
    request = build_eth_usdc_delivery_prices_get_request(PARAMETERS)
    short_page = _http_response(_body(rows=_rows(9), records_total=20))
    invalid_id = _http_response(b'{"jsonrpc":"2.0","id":[],"result":{"records_total":0,"data":[]}}')

    with pytest.raises(EthUsdcDeliveryPriceError, match="incomplete"):
        parse_eth_usdc_delivery_prices_get_response(request, short_page)
    with pytest.raises(EthUsdcDeliveryPriceError, match="response id"):
        parse_eth_usdc_delivery_prices_get_response(request, invalid_id)


def test_parser_rejects_oversized_or_unparseable_response() -> None:
    request = build_eth_usdc_delivery_prices_get_request(PARAMETERS)
    oversized = _http_response(b" " * (ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES + 1))
    malformed = _http_response(b"not-json")

    with pytest.raises(EthUsdcDeliveryPriceError, match="1 MiB"):
        parse_eth_usdc_delivery_prices_get_response(request, oversized)
    with pytest.raises(EthUsdcDeliveryPriceError, match="invalid"):
        parse_eth_usdc_delivery_prices_get_response(request, malformed)
