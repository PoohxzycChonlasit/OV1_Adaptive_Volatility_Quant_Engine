from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from ov1.market.deribit.eth_usdc_delivery_prices import (
    ETH_USDC_DELIVERY_JOIN_CLASS,
    ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES,
    EthUsdcDeliveryPriceError,
    EthUsdcHttpGetResponse,
    FrozenEthUsdcEntryQuote,
    build_eth_usdc_delivery_prices_get_request,
    eth_usdc_daily_expiry_utc,
    join_eth_usdc_expiry_diagnostic,
    join_eth_usdc_expiry_page_diagnostic,
    parse_eth_usdc_delivery_prices_get_response,
    parse_eth_usdc_delivery_prices_response,
)

D = Decimal
REQUEST_ID = 20261104080001
EXPIRY = datetime(2026, 11, 4, 8, 0, tzinfo=UTC)
EXPIRY_MS = int(EXPIRY.timestamp() * 1000)
RETRIEVAL_START = EXPIRY + timedelta(seconds=1)
RETRIEVAL_END = RETRIEVAL_START + timedelta(milliseconds=40)
_HASH = "a" * 64


def _body(
    *,
    request_id: int = REQUEST_ID,
    day: str = "2026-11-04",
    price: str = "3100.25",
    rows: list[dict[str, object]] | None = None,
    records_total: int | None = None,
) -> bytes:
    data = rows if rows is not None else [{"date": day, "delivery_price": float(price)}]
    total = len(data) if records_total is None else records_total
    return json.dumps(
        {"jsonrpc": "2.0", "id": request_id, "result": {"data": data, "records_total": total}},
        separators=(",", ":"),
    ).encode("utf-8")


def _response(
    body: bytes | None = None,
    *,
    request_id: int = REQUEST_ID,
    requested_day: date = date(2026, 11, 4),
    retrieval_started: datetime = RETRIEVAL_START,
    retrieval_completed: datetime = RETRIEVAL_END,
):
    return parse_eth_usdc_delivery_prices_response(
        _body(request_id=request_id) if body is None else body,
        http_status=200,
        expected_request_id=request_id,
        requested_index_name="eth_usdc",
        requested_date=requested_day,
        retrieval_started_utc=retrieval_started,
        retrieval_completed_utc=retrieval_completed,
    )


def _quote(**changes: object) -> FrozenEthUsdcEntryQuote:
    values: dict[str, object] = {
        "instrument_name": "ETH_USDC-04NOV26-3000-C",
        "product_family": "ETH_LINEAR_USDC_OPTIONS",
        "index_name": "eth_usdc",
        "settlement_currency": "USDC",
        "expiration_timestamp_ms": EXPIRY_MS,
        "option_side": "call",
        "strike_usdc_per_eth": D("3000"),
        "contract_multiplier_eth": D("1"),
        "quantity_contracts": D("0.1"),
        "entry_timestamp_utc": EXPIRY - timedelta(hours=1),
        "entry_debit_usdc": D("8"),
        "entry_fees_usdc": D("0.1"),
        "settlement_fees_usdc": D("0.1"),
        "other_costs_usdc": D("0.1"),
        "quote_sha256": _HASH,
        "instrument_metadata_sha256": "b" * 64,
    }
    values.update(changes)
    return FrozenEthUsdcEntryQuote(**values)  # type: ignore[arg-type]


def test_delivery_price_response_uses_exact_rpc_schema_and_hashes_body() -> None:
    body = _body()
    parsed = _response(body)

    assert parsed.index_name == "eth_usdc"
    assert parsed.requested_date == date(2026, 11, 4)
    assert parsed.request_id == REQUEST_ID
    assert parsed.records_total == 1
    assert parsed.rows[0].delivery_price_usdc_per_eth == D("3100.25")
    assert parsed.response_bytes == len(body)
    assert len(parsed.response_sha256) == 64
    assert parsed.retrieval_completed_utc == RETRIEVAL_END


@pytest.mark.parametrize(
    ("body", "status", "index", "message"),
    [
        (_body(request_id=REQUEST_ID + 1), 200, "eth_usdc", "id"),
        (_body(), 503, "eth_usdc", "HTTP status"),
        (_body(), 200, "btc_usdc", "index_name"),
        (_body(day="2026-11-05"), 200, "eth_usdc", "requested date"),
        (
            _body(rows=[{"date": "2026-11-04", "delivery_price": "3100"}]),
            200,
            "eth_usdc",
            "JSON number",
        ),
        (_body(rows=[{"date": "2026-11-04", "delivery_price": 0}]), 200, "eth_usdc", "positive"),
        (_body(rows=[{"date": "2026-02-30", "delivery_price": 3100}]), 200, "eth_usdc", "invalid"),
        (
            _body(rows=[{"date": "2026-11-04", "delivery_price": 3100}], records_total=2),
            200,
            "eth_usdc",
            "incomplete",
        ),
    ],
)
def test_delivery_parser_rejects_invalid_rpc_or_row_contract(
    body: bytes, status: int, index: str, message: str
) -> None:
    with pytest.raises(EthUsdcDeliveryPriceError, match=message):
        parse_eth_usdc_delivery_prices_response(
            body,
            http_status=status,
            expected_request_id=REQUEST_ID,
            requested_index_name=index,
            requested_date=date(2026, 11, 4),
            retrieval_started_utc=RETRIEVAL_START,
            retrieval_completed_utc=RETRIEVAL_END,
        )


def test_delivery_parser_rejects_nonfinite_duplicate_and_oversized_payloads() -> None:
    with pytest.raises(EthUsdcDeliveryPriceError, match="non-finite"):
        _response(
            b'{"jsonrpc":"2.0","id":20261104080001,"result":{"records_total":1,"data":[{"date":"2026-11-04","delivery_price":NaN}]}}'
        )
    with pytest.raises(EthUsdcDeliveryPriceError, match="duplicate JSON key"):
        _response(
            b'{"jsonrpc":"2.0","id":20261104080001,"id":20261104080001,"result":{"records_total":0,"data":[]}}'
        )
    with pytest.raises(EthUsdcDeliveryPriceError, match="1 MiB"):
        _response(b" " * (ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES + 1))


def test_delivery_parser_accepts_empty_date_without_minting_an_outcome() -> None:
    parsed = _response(_body(rows=[], records_total=0))

    assert parsed.records_total == 0
    assert parsed.rows == ()
    with pytest.raises(EthUsdcDeliveryPriceError, match="one exact-date"):
        join_eth_usdc_expiry_diagnostic(_quote(), parsed)


def test_expiry_join_is_exact_and_stays_diagnostic_only() -> None:
    result = join_eth_usdc_expiry_diagnostic(_quote(), _response())

    assert result.instrument_name == "ETH_USDC-04NOV26-3000-C"
    assert result.expiry_utc == EXPIRY
    assert result.gross_payoff_usdc == D("10.025")
    assert result.fees_and_other_costs_usdc == D("0.3")
    assert result.scenario_net_pnl_usdc == D("1.725")
    assert result.outcome_available_at_utc == RETRIEVAL_END
    assert result.evidence_class == ETH_USDC_DELIVERY_JOIN_CLASS
    assert result.evidence_class == "DIAGNOSTIC_ONLY_NOT_ADMITTED"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"product_family": "BTC_LINEAR_USDC_OPTIONS"}, "not ETH linear"),
        ({"index_name": "btc_usdc"}, "both bind eth_usdc"),
        ({"settlement_currency": "ETH"}, "settlement currency"),
        ({"instrument_name": "ETH_USDC-05NOV26-3000-C"}, "conflict"),
        ({"instrument_name": "ETH_USDC-04NOV26-3000-P"}, "conflict"),
        ({"entry_timestamp_utc": EXPIRY}, "must precede"),
        ({"quote_sha256": "invalid"}, "SHA-256"),
        ({"entry_debit_usdc": D("-1")}, "nonnegative"),
    ],
)
def test_expiry_join_rejects_wrong_identity_or_invalid_costs(
    changes: dict[str, object], message: str
) -> None:
    with pytest.raises(EthUsdcDeliveryPriceError, match=message):
        join_eth_usdc_expiry_diagnostic(_quote(**changes), _response())


def test_expiry_join_rejects_early_outcome_retrieval_and_expiry_not_0800() -> None:
    early = _response(
        retrieval_started=EXPIRY - timedelta(seconds=1),
        retrieval_completed=EXPIRY + timedelta(seconds=1),
    )
    with pytest.raises(EthUsdcDeliveryPriceError, match="began before expiry"):
        join_eth_usdc_expiry_diagnostic(_quote(), early)

    with pytest.raises(EthUsdcDeliveryPriceError, match="08:00:00 UTC"):
        eth_usdc_daily_expiry_utc(EXPIRY_MS + 1)


def test_causal_contract_rejects_naive_or_reversed_timestamps() -> None:
    with pytest.raises(EthUsdcDeliveryPriceError, match="timezone-aware UTC"):
        parse_eth_usdc_delivery_prices_response(
            _body(),
            http_status=200,
            expected_request_id=REQUEST_ID,
            requested_index_name="eth_usdc",
            requested_date=date(2026, 11, 4),
            retrieval_started_utc=datetime(2026, 11, 4, 8, 0),
            retrieval_completed_utc=RETRIEVAL_END,
        )
    with pytest.raises(EthUsdcDeliveryPriceError, match="precedes"):
        parse_eth_usdc_delivery_prices_response(
            _body(),
            http_status=200,
            expected_request_id=REQUEST_ID,
            requested_index_name="eth_usdc",
            requested_date=date(2026, 11, 4),
            retrieval_started_utc=RETRIEVAL_END,
            retrieval_completed_utc=RETRIEVAL_START,
        )
    with pytest.raises(EthUsdcDeliveryPriceError, match="timezone-aware UTC"):
        join_eth_usdc_expiry_diagnostic(
            _quote(entry_timestamp_utc=datetime(2026, 11, 4, 7, 0)), _response()
        )


def test_expiry_join_rejects_missing_or_wrong_date_outcome() -> None:
    next_day = _response(
        _body(day="2026-11-05"),
        requested_day=date(2026, 11, 5),
    )
    with pytest.raises(EthUsdcDeliveryPriceError, match="exact-date"):
        join_eth_usdc_expiry_diagnostic(_quote(), next_day)


def test_put_intrinsic_uses_linear_usdc_units() -> None:
    put_quote = _quote(
        instrument_name="ETH_USDC-04NOV26-3200-P",
        option_side="put",
        strike_usdc_per_eth=D("3200"),
    )
    put_body = _body(price="3100.25")
    put_response = _response(put_body)
    result = join_eth_usdc_expiry_diagnostic(put_quote, put_response)

    assert result.gross_payoff_usdc == D("9.975")


def _november_six_quote(**changes: object) -> FrozenEthUsdcEntryQuote:
    expiry = datetime(2026, 11, 6, 8, 0, tzinfo=UTC)
    values: dict[str, object] = {
        "instrument_name": "ETH_USDC-6NOV26-2450-C",
        "product_family": "ETH_LINEAR_USDC_OPTIONS",
        "index_name": "eth_usdc",
        "settlement_currency": "USDC",
        "expiration_timestamp_ms": int(expiry.timestamp() * 1000),
        "option_side": "call",
        "strike_usdc_per_eth": D("2450"),
        "contract_multiplier_eth": D("1"),
        "quantity_contracts": D("0.1"),
        "entry_timestamp_utc": datetime(2026, 11, 4, 12, 59, 56, 937000, tzinfo=UTC),
        "entry_debit_usdc": D("0.22"),
        "entry_fees_usdc": D("0.03"),
        "settlement_fees_usdc": None,
        "other_costs_usdc": D("0"),
        "quote_sha256": "c" * 64,
        "instrument_metadata_sha256": "d" * 64,
    }
    values.update(changes)
    return FrozenEthUsdcEntryQuote(**values)  # type: ignore[arg-type]


def _november_six_page(
    *,
    rows: list[dict[str, object]] | None = None,
    started: datetime = datetime(2026, 11, 6, 8, 0, 1, tzinfo=UTC),
    completed: datetime = datetime(2026, 11, 6, 8, 0, 1, 40000, tzinfo=UTC),
):
    data = rows if rows is not None else [{"date": "2026-11-06", "delivery_price": 2500.0}]
    request = build_eth_usdc_delivery_prices_get_request(
        {"index_name": "eth_usdc", "offset": 0, "count": 10}
    )
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": None,
            "result": {"records_total": len(data), "data": data},
        },
        separators=(",", ":"),
    ).encode("utf-8")
    response = EthUsdcHttpGetResponse(200, body, (), started, completed)
    return parse_eth_usdc_delivery_prices_get_response(request, response)


def test_real_source_get_page_joins_exact_target_date_and_preserves_unknown_fee() -> None:
    quote = _november_six_quote()
    page = _november_six_page()

    result = join_eth_usdc_expiry_page_diagnostic(quote, page)
    duplicate_evaluation = join_eth_usdc_expiry_page_diagnostic(quote, page)

    assert result == duplicate_evaluation
    assert result.instrument_name == "ETH_USDC-6NOV26-2450-C"
    assert result.expiry_utc == datetime(2026, 11, 6, 8, 0, tzinfo=UTC)
    assert result.settlement_price_usdc_per_eth == D("2500.0")
    assert result.gross_payoff_usdc == D("5.00")
    assert result.entry_debit_usdc == D("0.22")
    assert result.entry_fees_usdc == D("0.03")
    assert result.settlement_fees_usdc is None
    assert result.fees_and_other_costs_usdc is None
    assert result.pnl_after_known_costs_usdc == D("4.75")
    assert result.scenario_net_pnl_usdc is None
    assert result.fee_scenario_status == "SETTLEMENT_FEE_UNKNOWN"
    assert result.outcome_available_at_utc == datetime(2026, 11, 6, 8, 0, 1, 40000, tzinfo=UTC)


def test_real_source_get_page_rejects_missing_date_and_pre_expiry_retrieval() -> None:
    with pytest.raises(EthUsdcDeliveryPriceError, match="exact target expiry date is absent"):
        join_eth_usdc_expiry_page_diagnostic(
            _november_six_quote(),
            _november_six_page(rows=[{"date": "2026-11-05", "delivery_price": 2500.0}]),
        )

    early = _november_six_page(
        started=datetime(2026, 11, 6, 7, 59, 59, tzinfo=UTC),
        completed=datetime(2026, 11, 6, 8, 0, 1, tzinfo=UTC),
    )
    with pytest.raises(EthUsdcDeliveryPriceError, match="began before expiry"):
        join_eth_usdc_expiry_page_diagnostic(_november_six_quote(), early)


def test_real_source_get_page_rejects_tampered_request_identity() -> None:
    page = _november_six_page()
    tampered = replace(page, request_url=page.request_url + "&currency=ETH")

    with pytest.raises(EthUsdcDeliveryPriceError, match="exact index_name=eth_usdc"):
        join_eth_usdc_expiry_page_diagnostic(_november_six_quote(), tampered)
