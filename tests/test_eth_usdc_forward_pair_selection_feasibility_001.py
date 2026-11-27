"""Offline counterexamples for the current forward-based pair-selection path."""

from __future__ import annotations

import inspect
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from ov1.market.deribit.eth_usdc_options import EthUsdcInstrument
from ov1.market.deribit.eth_usdc_options_stream import EthUsdcOrderBookStreamReducer
from ov1.market.deribit.public_capture import (
    build_eth_usdc_recorder_channels,
    select_eth_usdc_matching_expiry_future,
    select_eth_usdc_recorder_pair,
)


def _option_row(option_type: str, strike: int, instrument_id: int) -> dict[str, object]:
    expiry = datetime(2027, 1, 5, 8, 0, tzinfo=UTC)
    side = "C" if option_type == "call" else "P"
    return {
        "instrument_name": f"ETH_USDC-05JAN27-{strike}-{side}",
        "instrument_id": instrument_id,
        "kind": "option",
        "instrument_type": "linear",
        "base_currency": "ETH",
        "quote_currency": "USDC",
        "counter_currency": "USDC",
        "settlement_currency": "USDC",
        "price_index": "eth_usdc",
        "state": "open",
        "is_active": True,
        "option_type": option_type,
        "strike": Decimal(str(strike)),
        "expiration_timestamp": int(expiry.timestamp() * 1000),
        "contract_size": Decimal("1"),
        "min_trade_amount": Decimal("0.1"),
        "tick_size": Decimal("0.2"),
        "tick_size_steps": [],
        "taker_commission": Decimal("0.0003"),
    }


def test_current_selector_uses_index_when_exact_expiry_forward_disagrees() -> None:
    rows = [
        _option_row("call", 2400, 1),
        _option_row("put", 2400, 2),
        _option_row("call", 2800, 3),
        _option_row("put", 2800, 4),
    ]
    now = datetime(2026, 11, 10, 9, 0, tzinfo=UTC)

    call, put = select_eth_usdc_recorder_pair(
        rows,
        {"index_price": Decimal("2401"), "estimated_delivery_price": Decimal("2401")},
        now_utc=now,
        duration_seconds=3600,
    )
    forward = Decimal("2790")
    forward_nearest_strike = min(
        (Decimal("2400"), Decimal("2800")),
        key=lambda strike: (abs((strike / forward).ln()), strike),
    )

    assert (call.strike_usdc_per_eth, put.strike_usdc_per_eth) == (
        Decimal("2400"),
        Decimal("2400"),
    )
    assert forward_nearest_strike == Decimal("2800")


def test_existing_selector_uses_earliest_expiry_then_lower_index_tie_break() -> None:
    earlier = [
        _option_row("call", 2000, 1),
        _option_row("put", 2000, 2),
        _option_row("call", 2200, 3),
        _option_row("put", 2200, 4),
    ]
    later_expiry = datetime(2027, 2, 5, 8, 0, tzinfo=UTC)
    later = [
        {
            **_option_row("call", 2100, 5),
            "instrument_name": "ETH_USDC-05FEB27-2100-C",
            "expiration_timestamp": int(later_expiry.timestamp() * 1000),
        },
        {
            **_option_row("put", 2100, 6),
            "instrument_name": "ETH_USDC-05FEB27-2100-P",
            "expiration_timestamp": int(later_expiry.timestamp() * 1000),
        },
    ]

    call, put = select_eth_usdc_recorder_pair(
        [*earlier, *later],
        {"index_price": Decimal("2100"), "estimated_delivery_price": Decimal("2100")},
        now_utc=datetime(2026, 11, 10, 9, 0, tzinfo=UTC),
        duration_seconds=3600,
    )

    assert (call.expiry_utc, put.expiry_utc) == (
        datetime(2027, 1, 5, 8, 0, tzinfo=UTC),
        datetime(2027, 1, 5, 8, 0, tzinfo=UTC),
    )
    assert (call.strike_usdc_per_eth, put.strike_usdc_per_eth) == (
        Decimal("2000"),
        Decimal("2000"),
    )


def test_two_candidate_strikes_need_ten_channels_and_exceed_reducer_limit() -> None:
    candidate_options = (
        "ETH_USDC-05JAN27-2400-C",
        "ETH_USDC-05JAN27-2400-P",
        "ETH_USDC-05JAN27-2800-C",
        "ETH_USDC-05JAN27-2800-P",
    )
    required_channels = {
        "deribit_price_index.eth_usdc",
        "ticker.ETH_USDC-05JAN27.100ms",
        *(
            channel
            for option in candidate_options
            for channel in (f"book.{option}.100ms", f"ticker.{option}.100ms")
        ),
    }
    one_pair_channels = build_eth_usdc_recorder_channels(
        "ETH_USDC-05JAN27-2400-C",
        "ETH_USDC-05JAN27-2400-P",
        "ETH_USDC-05JAN27",
    )

    assert len(one_pair_channels) == 6
    assert len(required_channels) == 10
    assert len(required_channels) > 8

    selected_call = EthUsdcInstrument.from_api(_option_row("call", 2400, 1))
    with pytest.raises(ValueError, match="bounded ETH_USDC public feed set"):
        EthUsdcOrderBookStreamReducer(
            selected_call,
            subscription_channels=tuple(sorted(required_channels)),
        )


def test_selection_interfaces_lack_forward_event_t0_and_candidate_book_state() -> None:
    pair_parameters = set(inspect.signature(select_eth_usdc_recorder_pair).parameters)
    future_parameters = set(inspect.signature(select_eth_usdc_matching_expiry_future).parameters)

    assert pair_parameters == {"option_rows", "index_result", "now_utc", "duration_seconds"}
    assert future_parameters == {"future_rows", "expiry_utc"}
