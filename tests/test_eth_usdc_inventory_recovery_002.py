from __future__ import annotations

from decimal import Decimal

import pytest

from tools.ov1_eth_usdc_inventory_recovery_002 import (
    DiagnosticError,
    ResponseLimitError,
    _strict_body_from_chunks,
    calculate_risk_load,
    effective_tick,
    option_spec_from_row,
    parse_complete_jsonrpc,
    parse_inventory,
    round_quantity_up,
    select_call,
    validate_order_book,
)

D = Decimal
NOW_MS = 1_800_000_000_000


def _row(
    name: str = "ETH_USDC-03DEC26-110-C",
    *,
    instrument_id: int = 9001,
    option_type: str = "call",
    strike: str = "110",
    expiry_ms: int = NOW_MS + 2 * 24 * 60 * 60 * 1000,
    state: str = "open",
    is_active: bool = True,
) -> dict[str, object]:
    return {
        "instrument_name": name,
        "instrument_id": instrument_id,
        "kind": "option",
        "instrument_type": "linear",
        "base_currency": "ETH",
        "quote_currency": "USDC",
        "counter_currency": "USDC",
        "settlement_currency": "USDC",
        "price_index": "eth_usdc",
        "state": state,
        "is_active": is_active,
        "option_type": option_type,
        "strike": D(strike),
        "expiration_timestamp": expiry_ms,
        "contract_size": D("1"),
        "min_trade_amount": D("0.1"),
        "tick_size": D("0.2"),
        "tick_size_steps": [{"above_price": D("50"), "tick_size": D("1")}],
        "taker_commission": D("0.0003"),
    }


def test_incomplete_or_truncated_jsonrpc_is_never_accepted() -> None:
    complete_json = b'{"jsonrpc":"2.0","result":[]}'
    with pytest.raises(DiagnosticError, match="INCOMPLETE_RESPONSE_BODY"):
        parse_complete_jsonrpc(complete_json, complete=False, status_code=200)
    with pytest.raises(DiagnosticError, match="INVALID_JSON_BODY"):
        parse_complete_jsonrpc(b'{"jsonrpc":"2.0","result":[', complete=True, status_code=200)
    with pytest.raises(DiagnosticError, match="HTTP_STATUS_NOT_200"):
        parse_complete_jsonrpc(complete_json, complete=True, status_code=302)


def test_bounded_stream_stops_at_cap_without_using_truncated_body() -> None:
    with pytest.raises(ResponseLimitError) as captured:
        _strict_body_from_chunks([b"1234", b"5678"], max_bytes=6, remaining_total_bytes=10)
    assert captured.value.code == "TOTAL_RESPONSE_BODY_LIMIT"
    assert captured.value.body == b"123456"
    assert _strict_body_from_chunks(
        [b"123", b"456"], max_bytes=6, remaining_total_bytes=10, declared_length=6
    ) == b"123456"
    with pytest.raises(ResponseLimitError, match="TOTAL_RESPONSE_BODY_COMPLETION_UNVERIFIED"):
        _strict_body_from_chunks([b"123456"], max_bytes=6, remaining_total_bytes=10)


def test_jsonrpc_parser_preserves_exact_decimal_and_rejects_duplicate_keys() -> None:
    envelope = parse_complete_jsonrpc(
        b'{"jsonrpc":"2.0","id":7,"result":{"x":1.25}}',
        complete=True,
        status_code=200,
    )
    assert envelope["result"]["x"] == D("1.25")
    with pytest.raises(DiagnosticError, match="DUPLICATE_JSON_KEY"):
        parse_complete_jsonrpc(
            b'{"jsonrpc":"2.0","result":[],"result":[]}',
            complete=True,
            status_code=200,
        )


def test_inventory_filters_eth_usdc_linear_and_rejects_inverse_and_unrelated() -> None:
    call = _row()
    put = _row("ETH_USDC-03DEC26-110-P", instrument_id=9002, option_type="put")
    inactive = _row("ETH_USDC-03DEC26-100-C", instrument_id=9003, strike="100", state="locked")
    inverse = {
        "instrument_name": "ETH-03DEC26-100-C",
        "base_currency": "ETH",
        "quote_currency": "USD",
        "settlement_currency": "ETH",
        "instrument_type": "reversed",
    }
    unrelated = {"instrument_name": "BTC_USDC-03DEC26-100000-C", "base_currency": "BTC"}

    accepted, counts = parse_inventory([call, put, inactive, inverse, unrelated])

    assert [item.instrument_name for item in accepted] == [call["instrument_name"], put["instrument_name"]]
    assert counts["active_open_eth_usdc_calls"] == 1
    assert counts["active_open_eth_usdc_puts"] == 1
    assert counts["excluded_inactive_or_nonopen_eth_usdc_rows"] == 1
    assert counts["rejected_inverse_eth_rows"] == 1
    assert counts["excluded_unrelated_rows"] == 1


def test_eth_usdc_name_with_wrong_currency_is_a_hard_identity_failure() -> None:
    row = _row()
    row["quote_currency"] = "USD"
    with pytest.raises(DiagnosticError, match="ETH_USDC_NAME_PRODUCT_IDENTITY_CONFLICT"):
        parse_inventory([row])


def test_missing_contract_field_or_wrong_multiplier_fails_closed() -> None:
    missing = _row()
    del missing["tick_size_steps"]
    with pytest.raises(DiagnosticError, match="CANDIDATE_FIELDS_MISSING"):
        option_spec_from_row(missing)
    wrong_multiplier = _row()
    wrong_multiplier["contract_size"] = D("10")
    with pytest.raises(DiagnosticError, match="ETH_USDC_CONTRACT_MULTIPLIER_MISMATCH"):
        option_spec_from_row(wrong_multiplier)


def test_selection_uses_earliest_qualifying_expiry_and_nearest_strike_above_target() -> None:
    earliest = NOW_MS + 2 * 24 * 60 * 60 * 1000
    later = NOW_MS + 3 * 24 * 60 * 60 * 1000
    rows = [
        _row("ETH_USDC-05DEC26-106-C", instrument_id=11, strike="106", expiry_ms=later),
        _row("ETH_USDC-03DEC26-110-C", instrument_id=9, strike="110", expiry_ms=earliest),
        _row("ETH_USDC-03DEC26-107-C", instrument_id=8, strike="107", expiry_ms=earliest),
        _row("ETH_USDC-03DEC26-104-C", instrument_id=7, strike="104", expiry_ms=earliest),
        _row(
            "ETH_USDC-03DEC26-107-C",
            instrument_id=6,
            strike="107",
            expiry_ms=earliest,
        ),
    ]
    options, _ = parse_inventory(rows)

    selected = select_call(options, index_price=D("100"), server_time_ms=NOW_MS)

    assert selected is not None
    assert selected.instrument_name == "ETH_USDC-03DEC26-107-C"
    assert selected.instrument_id == 6


def test_selection_rejects_expiry_outside_horizon_and_calls_below_threshold() -> None:
    too_soon = _row(expiry_ms=NOW_MS + 23 * 60 * 60 * 1000)
    too_late = _row("ETH_USDC-10DEC26-110-C", instrument_id=2, expiry_ms=NOW_MS + 8 * 24 * 60 * 60 * 1000)
    below_target = _row("ETH_USDC-03DEC26-104-C", instrument_id=3, strike="104")
    options, _ = parse_inventory([too_soon, too_late, below_target])
    assert select_call(options, index_price=D("100"), server_time_ms=NOW_MS) is None


def test_quantity_rounding_uses_minimum_and_increment_without_float_math() -> None:
    assert round_quantity_up(D("0"), minimum=D("0.1"), increment=D("0.1")) == D("0.1")
    assert round_quantity_up(D("0.11"), minimum=D("0.1"), increment=D("0.1")) == D("0.2")
    assert round_quantity_up(D("0.15"), minimum=D("0.1"), increment=D("0.05")) == D("0.15")
    with pytest.raises(DiagnosticError, match="QUANTITY_INCREMENT_NOT_POSITIVE"):
        round_quantity_up(D("0.1"), minimum=D("0.1"), increment=D("0"))


def test_effective_tick_uses_instrument_schedule_at_strict_boundary() -> None:
    spec = option_spec_from_row(_row())
    assert effective_tick(spec, D("50")) == D("0.2")
    assert effective_tick(spec, D("51")) == D("1")


def _book(*, timestamp: int = NOW_MS, bid: str = "5.0", ask: str = "5.2") -> dict[str, object]:
    return {
        "instrument_name": "ETH_USDC-03DEC26-110-C",
        "timestamp": timestamp,
        "state": "open",
        "change_id": 12345,
        "bids": [[D(bid), D("0.2")]],
        "asks": [[D(ask), D("0.2")]],
        "best_bid_price": D(bid),
        "best_bid_amount": D("0.2"),
        "best_ask_price": D(ask),
        "best_ask_amount": D("0.2"),
    }


def _empty_ask_book() -> dict[str, object]:
    value = _book()
    value["asks"] = []
    value["best_ask_price"] = D("0")
    value["best_ask_amount"] = D("0")
    return value


def test_book_validates_freshness_identity_depth_ticks_and_reports_no_continuity() -> None:
    spec = option_spec_from_row(_row())
    normalized = validate_order_book(
        _book(timestamp=NOW_MS - 1_000), spec=spec, post_book_server_time_ms=NOW_MS
    )
    assert normalized["age_ms"] == 1_000
    assert normalized["change_id"] == 12345
    assert normalized["continuity_proven"] is False


@pytest.mark.parametrize(
    ("book", "server_time", "reason"),
    [
        (_book(timestamp=NOW_MS - 2_001), NOW_MS, "BOOK_STALE"),
        (_book(bid="5.4", ask="5.2"), NOW_MS, "BOOK_CROSSED"),
        (_empty_ask_book(), NOW_MS, "ASK_SIDE_EMPTY"),
        ({**_book(), "change_id": 0}, NOW_MS, "BOOK_CHANGE_ID_NOT_POSITIVE_INTEGER"),
    ],
)
def test_invalid_book_negative_cases(
    book: dict[str, object], server_time: int, reason: str
) -> None:
    spec = option_spec_from_row(_row())
    with pytest.raises(DiagnosticError, match=reason):
        validate_order_book(book, spec=spec, post_book_server_time_ms=server_time)


def test_decimal_risk_load_includes_fee_adverse_tick_and_existing_reserve() -> None:
    spec = option_spec_from_row(_row())
    result = calculate_risk_load(
        spec=spec,
        asks=[(D("5.2"), D("0.1"))],
        quantity=D("0.1"),
        index_price=D("1000"),
    )
    assert result["raw_ask_premium_usdc"] == D("0.52")
    assert result["adverse_price_allowance_usdc"] == D("0.02")
    assert result["stressed_premium_usdc"] == D("0.54")
    assert result["entry_fee_usdc"] == D("0.0300")
    assert result["existing_one_tick_reserve_usdc"] == D("0.02")
    assert result["total_risk_load_usdc"] == D("0.5900")
    assert result["risk_budget_usdc"] == D("5.00")
    assert result["risk_budget_headroom_usdc"] == D("4.4100")
    assert result["verdict"] == "INDICATIVE_AFFORDABLE"


def test_decimal_risk_over_cap_and_missing_depth_reject_without_substitution() -> None:
    spec = option_spec_from_row(_row())
    over = calculate_risk_load(
        spec=spec,
        asks=[(D("100"), D("0.1"))],
        quantity=D("0.1"),
        index_price=D("1000"),
    )
    assert over["total_risk_load_usdc"] > D("5")
    assert over["verdict"] == "INDICATIVE_OVER_CAP"
    with pytest.raises(DiagnosticError, match="INSUFFICIENT_VISIBLE_ASK_DEPTH"):
        calculate_risk_load(
            spec=spec,
            asks=[(D("5.2"), D("0.05"))],
            quantity=D("0.1"),
            index_price=D("1000"),
        )
