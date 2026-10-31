from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path
from typing import Any

import pytest

from ov1.market.data import (
    DERIVATIVE_PRODUCT_SCOPE,
    MANIFEST_SCHEMA_VERSION_V2,
    NORMALIZER_VERSION_V2,
)
from ov1.market.normalize import VerifiedReplaySession
from ov1.market.storage import CaptureSessionWriter
from ov1.research.models import EvidenceProvenance
from ov1.research.trust import ExecutionTrustDomain
from tools.research.ov1_g3_two_leg_straddle_feasibility import (
    G3ObservationAdmissionError,
    MINIMUM_LEG_QUANTITY_CONTRACTS,
    OPTIONS_PREMIUM_FEE_CAP,
    RISK_FRACTION,
    SCENARIO_NAV_USDC,
    SHARED_ILLUSTRATIVE_RESERVE_USDC,
    analytical_max_combined_ask_usdc_per_btc,
    assess_g3_synthetic_observation,
    calculate_straddle_cost,
    report,
)
from tests.test_market_data_capture import _append_market, _install_market_clock_override

D = Decimal
G3_CALL_ID = "BTC_USDC-30JUN30-60000-C"
G3_PUT_ID = "BTC_USDC-30JUN30-60000-P"
G3_PERPETUAL_ID = "BTC_USDC-PERPETUAL"
G3_CUTOFF = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)


def test_395_395_m01_asks_pass_individually_but_fail_shared_straddle_budget() -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("395"),
        put_ask_usdc_per_btc=D("395"),
        extra_slippage_ticks_per_leg=0,
    )

    assert result.call.execution_price_usdc_per_btc == D("400")
    assert result.put.execution_price_usdc_per_btc == D("400")
    assert result.call.premium_debit_usdc == D("4.00")
    assert result.put.premium_debit_usdc == D("4.00")
    assert result.call.entry_fee_upper_bound_usdc == D("0.50000000")
    assert result.put.entry_fee_upper_bound_usdc == D("0.50000000")
    assert result.combined_premium_debit_usdc == D("8.00")
    assert result.combined_entry_fee_upper_bound_usdc == D("1.00000000")
    assert result.combined_worst_case_paid_loss_usdc == D("9.00000000")
    assert result.shared_risk_reserve_usdc == D("0.50")
    assert result.combined_risk_load_usdc == D("9.50000000")
    assert result.risk_budget_usdc == D("5.00")
    assert result.call_individually_affordable
    assert result.put_individually_affordable
    assert not result.combined_risk_feasible
    assert result.combined_cash_feasible
    assert not result.symbolic_straddle_feasible


@pytest.mark.parametrize(
    ("extra_ticks", "expected_with_reserve", "expected_zero_reserve"),
    [(0, "390", "430"), (1, "380", "420"), (5, "340", "380")],
)
def test_analytical_pair_ask_ceiling_matches_independent_risk_equation(
    extra_ticks: int,
    expected_with_reserve: str,
    expected_zero_reserve: str,
) -> None:
    adverse_ticks = 1 + extra_ticks
    risk_budget = SCENARIO_NAV_USDC * RISK_FRACTION
    raw_primary_ceiling = (
        (risk_budget - SHARED_ILLUSTRATIVE_RESERVE_USDC)
        / (MINIMUM_LEG_QUANTITY_CONTRACTS * (D("1") + OPTIONS_PREMIUM_FEE_CAP))
        - D("2") * D(adverse_ticks) * D("5")
    )
    expected_primary = (
        (raw_primary_ceiling / D("5")).to_integral_value(rounding=ROUND_FLOOR) * D("5")
    )

    actual_primary = analytical_max_combined_ask_usdc_per_btc(
        adverse_ticks_per_leg=adverse_ticks,
    )
    actual_zero_reserve = analytical_max_combined_ask_usdc_per_btc(
        shared_risk_reserve_usdc=D("0"),
        adverse_ticks_per_leg=adverse_ticks,
    )

    assert expected_primary == D(expected_with_reserve)
    assert actual_primary == D(expected_with_reserve)
    assert actual_zero_reserve == D(expected_zero_reserve)


@pytest.mark.parametrize(
    ("extra_ticks", "ask_each"),
    [(0, "195"), (1, "190"), (5, "170")],
)
def test_primary_ceiling_fits_once_only_shared_reserve_is_applied(
    extra_ticks: int, ask_each: str
) -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D(ask_each),
        put_ask_usdc_per_btc=D(ask_each),
        extra_slippage_ticks_per_leg=extra_ticks,
    )

    assert result.call.execution_price_usdc_per_btc == D("200")
    assert result.put.execution_price_usdc_per_btc == D("200")
    assert result.combined_premium_debit_usdc == D("4.00")
    assert result.combined_entry_fee_upper_bound_usdc == D("0.50000000")
    assert result.combined_worst_case_paid_loss_usdc == D("4.50000000")
    assert result.combined_risk_load_usdc == D("5.00000000")
    assert result.cash_after_entry_usdc == D("95.50000000")
    assert result.symbolic_straddle_feasible
    assert not result.market_input_gates_passed


def test_one_tick_above_analytical_pair_ceiling_exceeds_shared_risk_budget() -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("200"),
        put_ask_usdc_per_btc=D("195"),
        extra_slippage_ticks_per_leg=0,
    )

    assert result.combined_risk_load_usdc == D("5.05625000")
    assert not result.combined_risk_feasible
    assert not result.symbolic_straddle_feasible


def test_one_affordable_leg_does_not_make_the_pair_affordable() -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("100"),
        put_ask_usdc_per_btc=D("400"),
    )

    assert result.call_individually_affordable
    assert not result.put_individually_affordable
    assert not result.combined_risk_feasible
    assert not result.symbolic_straddle_feasible


def test_one_leg_below_minimum_order_size_is_rejected() -> None:
    with pytest.raises(ValueError, match="put quantity is below the minimum"):
        calculate_straddle_cost(
            call_ask_usdc_per_btc=D("195"),
            put_ask_usdc_per_btc=D("195"),
            put_quantity_contracts=D("0.005"),
        )


def test_m04_quantity_cannot_exceed_fixed_minimum() -> None:
    with pytest.raises(ValueError, match="put quantity is fixed at the documented minimum"):
        calculate_straddle_cost(
            call_ask_usdc_per_btc=D("195"),
            put_ask_usdc_per_btc=D("195"),
            put_quantity_contracts=D("0.02"),
        )


@pytest.mark.parametrize("invalid_ask", [D("0"), D("397")])
def test_invalid_leg_quote_is_rejected(invalid_ask: Decimal) -> None:
    with pytest.raises(ValueError):
        calculate_straddle_cost(
            call_ask_usdc_per_btc=D("195"),
            put_ask_usdc_per_btc=invalid_ask,
        )


@pytest.mark.parametrize(
    ("index", "expected_fee"),
    [("50000", "0.15000000"), ("100000", "0.25000000")],
)
def test_fee_uses_lower_of_standard_rate_and_premium_cap_when_index_is_known(
    index: str, expected_fee: str
) -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("195"),
        put_ask_usdc_per_btc=D("195"),
        index_usdc_per_btc=D(index),
    )

    assert result.call.entry_fee_upper_bound_usdc == D(expected_fee)
    assert result.put.entry_fee_upper_bound_usdc == D(expected_fee)
    assert result.combined_entry_fee_upper_bound_usdc == D(expected_fee) * D("2")
    assert result.call.fee_basis == "STANDARD_TAKER_RATE_AND_PREMIUM_CAP"


def test_usdt_account_fails_currency_gate_without_conversion() -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("195"),
        put_ask_usdc_per_btc=D("195"),
        account_currency="USDT",
        actual_current_usdc_nav=None,
    )

    assert not result.market_input_gates_passed
    assert "ACCOUNT_CURRENCY_NOT_USDC" in result.market_input_gate_reasons
    assert "ACTUAL_USDC_NAV_UNKNOWN" in result.market_input_gate_reasons


def test_unknown_actual_usdc_nav_fails_market_input_gate() -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("195"),
        put_ask_usdc_per_btc=D("195"),
        actual_current_usdc_nav=None,
    )

    assert "ACTUAL_USDC_NAV_UNKNOWN" in result.market_input_gate_reasons
    assert not result.market_input_gates_passed


@pytest.mark.parametrize(
    ("flag_name", "expected_reason"),
    [
        ("liquidity_inputs_available", "LIQUIDITY_INPUTS_UNAVAILABLE"),
        ("execution_inputs_available", "EXECUTION_INPUTS_UNAVAILABLE"),
    ],
)
def test_missing_liquidity_or_execution_inputs_fails_market_gate(
    flag_name: str, expected_reason: str
) -> None:
    flags = {
        "observed_quotes_available": True,
        "liquidity_inputs_available": True,
        "execution_inputs_available": True,
    }
    flags[flag_name] = False
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("195"),
        put_ask_usdc_per_btc=D("195"),
        actual_current_usdc_nav=D("100"),
        **flags,
    )

    assert expected_reason in result.market_input_gate_reasons
    assert not result.market_input_gates_passed


def test_market_gate_fails_when_hypothetical_quotes_are_not_observed() -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("195"),
        put_ask_usdc_per_btc=D("195"),
    )

    assert "OBSERVED_QUOTES_UNAVAILABLE" in result.market_input_gate_reasons
    assert not result.market_input_gates_passed


def test_caller_booleans_cannot_admit_g3_economic_evidence() -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("195"),
        put_ask_usdc_per_btc=D("195"),
        actual_current_usdc_nav=D("100"),
        observed_quotes_available=True,
        liquidity_inputs_available=True,
        execution_inputs_available=True,
    )

    assert "G3_OBSERVATION_ADMISSION_REQUIRED" in result.market_input_gate_reasons
    assert not result.market_input_gates_passed
    assert not result.accepted_economic_evidence


def _build_g3_synthetic_capture(
    tmp_path: Path, *, scenario: str = "valid"
) -> tuple[VerifiedReplaySession, Any]:
    index_channel = "deribit_price_index.btc_usdc"
    option_state_channel = "instrument.state.option.USDC"
    future_state_channel = "instrument.state.future.USDC"
    call_book_channel = f"book.{G3_CALL_ID}.none.10.100ms"
    put_book_channel = f"book.{G3_PUT_ID}.none.10.100ms"
    future_ticker_channel = f"ticker.{G3_PERPETUAL_ID}.100ms"
    source_channels = tuple(
        sorted(
            (
                index_channel,
                option_state_channel,
                future_state_channel,
                call_book_channel,
                put_book_channel,
                future_ticker_channel,
            )
        )
    )
    writer = CaptureSessionWriter(
        tmp_path,
        session_id=f"g3-synthetic-{scenario}",
        capture_config_hash="a" * 64,
        capture_software_commit="synthetic-test",
        source_methods=("public/get_index_price", "public/get_instruments"),
        source_channels=source_channels,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
    )
    writer.set_instrument_ids(tuple(sorted((G3_CALL_ID, G3_PUT_ID, G3_PERPETUAL_ID))))

    expiry = datetime(2030, 6, 30, 8, 0, tzinfo=UTC)
    expiry_ms = int(expiry.timestamp() * 1000)
    call_metadata = {
        "instrument_name": G3_CALL_ID,
        "kind": "option",
        "base_currency": "BTC",
        "quote_currency": "USDC",
        "settlement_currency": "USDC",
        "option_type": "call",
        "strike": "60000",
        "expiration_timestamp": expiry_ms,
        "contract_size": "1",
        "min_trade_amount": "0.01",
        "tick_size": "5",
        "state": "open",
    }
    put_metadata = {
        **call_metadata,
        "instrument_name": G3_PUT_ID,
        "option_type": "call" if scenario == "mismatched_instrument" else "put",
    }
    instruments_payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": [call_metadata, put_metadata],
    }
    index_timestamp = G3_CUTOFF
    quote_timestamp = G3_CUTOFF - timedelta(seconds=61) if scenario == "stale_quote" else G3_CUTOFF
    quote_received = quote_timestamp
    quote_available = quote_timestamp
    if scenario == "late_quote":
        quote_received = G3_CUTOFF + timedelta(seconds=1)
        quote_available = quote_received
    elif scenario == "future_dated_quote":
        quote_timestamp = G3_CUTOFF + timedelta(seconds=1)
        quote_received = G3_CUTOFF
        quote_available = G3_CUTOFF

    def timestamp_ms(value: datetime) -> int:
        return int(value.timestamp() * 1000)

    def book_message(
        instrument_id: str,
        *,
        change_id: int,
        prev_change_id: int | None = None,
        asks: list[list[str]] | None = None,
        timestamp: datetime = G3_CUTOFF,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {
            "instrument_name": instrument_id,
            "bids": [["190", "0.5"]],
            "asks": asks if asks is not None else [["195", "0.02"]],
            "change_id": change_id,
            "timestamp": timestamp_ms(timestamp),
        }
        if prev_change_id is not None:
            data["prev_change_id"] = prev_change_id
        return {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {"channel": f"book.{instrument_id}.none.10.100ms", "data": data},
        }

    events: list[tuple[str, dict[str, Any], str | None, datetime, datetime]] = []

    def add(
        channel: str,
        payload: dict[str, Any],
        instrument_id: str | None,
        received: datetime,
        available: datetime | None = None,
    ) -> None:
        events.append((channel, payload, instrument_id, received, available or received))

    stale_quote_inputs = scenario == "stale_quote"
    metadata_time = quote_timestamp if stale_quote_inputs else G3_CUTOFF
    add("public/get_instruments", instruments_payload, None, metadata_time)

    if stale_quote_inputs:
        add(
            call_book_channel,
            book_message(G3_CALL_ID, change_id=4, timestamp=quote_timestamp),
            G3_CALL_ID,
            quote_received,
            quote_available,
        )
        add(
            put_book_channel,
            book_message(G3_PUT_ID, change_id=4, timestamp=quote_timestamp),
            G3_PUT_ID,
            quote_received,
            quote_available,
        )

    if scenario != "missing_index":
        add(
            index_channel,
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {
                    "channel": index_channel,
                    "data": {
                        "index_name": "btc_usdc",
                        "price": "60000",
                        "timestamp": timestamp_ms(index_timestamp),
                    },
                },
            },
            None,
            G3_CUTOFF,
        )

    for instrument_id, state, channel in (
        (
            G3_CALL_ID,
            "closed" if scenario == "inactive_instrument" else "open",
            option_state_channel,
        ),
        (G3_PUT_ID, "open", option_state_channel),
        (G3_PERPETUAL_ID, "open", future_state_channel),
    ):
        add(
            channel,
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {
                    "channel": channel,
                    "data": {
                        "instrument_name": instrument_id,
                        "state": state,
                        "timestamp": timestamp_ms(G3_CUTOFF),
                    },
                },
            },
            instrument_id,
            G3_CUTOFF,
        )

    if scenario != "missing_future_state":
        add(
            future_ticker_channel,
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {
                    "channel": future_ticker_channel,
                    "data": {
                        "instrument_name": G3_PERPETUAL_ID,
                        "best_bid_price": "60000",
                        "best_ask_price": "60005",
                        "index_price": "60000",
                        "timestamp": timestamp_ms(G3_CUTOFF),
                    },
                },
            },
            G3_PERPETUAL_ID,
            G3_CUTOFF,
        )

    if not stale_quote_inputs:
        call_asks = [] if scenario == "missing_price" else None
        add(
            call_book_channel,
            book_message(
                G3_CALL_ID,
                change_id=4,
                asks=call_asks,
                timestamp=quote_timestamp,
            ),
            G3_CALL_ID,
            quote_received,
            quote_available,
        )
        if scenario in {"book_sequence_gap", "book_sequence_unreported"}:
            add(
                call_book_channel,
                book_message(
                    G3_CALL_ID,
                    change_id=8,
                    prev_change_id=(7 if scenario == "book_sequence_gap" else None),
                    timestamp=quote_timestamp,
                ),
                G3_CALL_ID,
                quote_received,
                quote_available,
            )
        add(
            put_book_channel,
            book_message(G3_PUT_ID, change_id=4, timestamp=quote_timestamp),
            G3_PUT_ID,
            quote_received,
            quote_available,
        )

    _install_market_clock_override(
        writer,
        [(received, received, available) for _, _, _, received, available in events],
    )
    writer.append_lifecycle("CONNECTING", continuity_id="continuity-001", connection_id="ws-g3")
    writer.append_lifecycle("CONNECTED", continuity_id="continuity-001", connection_id="ws-g3")
    for channel, payload, instrument_id, received, _ in events:
        _append_market(
            writer,
            payload,
            channel,
            instrument_id=instrument_id,
            received_time=received,
            continuity_id="continuity-001",
            connection_id="ws-g3",
        )
    writer.stop(continuity_id="continuity-000")
    writer.seal()

    replay = VerifiedReplaySession.from_directory(writer.directory)
    while replay.step() is not None:
        pass
    return replay, replay.authoritative_view()


@pytest.mark.parametrize(
    ("scenario", "expected_reason"),
    [
        ("late_quote", "LATE_ARRIVING_OBSERVATION"),
        ("future_dated_quote", "FUTURE_DATED_OBSERVATION"),
        ("stale_quote", "STALE_OPTION_QUOTE"),
        ("missing_index", "INDEX_PRICE_MISSING"),
        ("missing_future_state", "FUTURE_STATE_MISSING"),
        ("book_sequence_gap", "UNRESOLVED_CAPTURE_GAP"),
        ("book_sequence_unreported", "ORDER_BOOK_SEQUENCE_GAP"),
        ("inactive_instrument", "INACTIVE_OR_MISMATCHED_INSTRUMENT"),
        ("mismatched_instrument", "INACTIVE_OR_MISMATCHED_INSTRUMENT"),
        ("missing_price", "OPTION_QUOTE_INVALID"),
    ],
)
def test_unadmitted_synthetic_observation_fails_closed(
    tmp_path: Path, scenario: str, expected_reason: str
) -> None:
    replay, view = _build_g3_synthetic_capture(tmp_path, scenario=scenario)

    with pytest.raises(G3ObservationAdmissionError, match=expected_reason):
        assess_g3_synthetic_observation(
            replay=replay,
            view=view,
            call_instrument_id=G3_CALL_ID,
            put_instrument_id=G3_PUT_ID,
            decision_cutoff_utc=G3_CUTOFF,
            evidence_provenance=EvidenceProvenance.SYNTHETIC_TEST,
            execution_trust_domain=ExecutionTrustDomain.SYNTHETIC_TEST_ONLY,
        )


def test_real_research_provenance_without_rights_admission_fails_closed(tmp_path: Path) -> None:
    replay, view = _build_g3_synthetic_capture(tmp_path)

    with pytest.raises(G3ObservationAdmissionError, match="SOURCE_RIGHTS_ADMISSION_UNVERIFIED"):
        assess_g3_synthetic_observation(
            replay=replay,
            view=view,
            call_instrument_id=G3_CALL_ID,
            put_instrument_id=G3_PUT_ID,
            decision_cutoff_utc=G3_CUTOFF,
            evidence_provenance=EvidenceProvenance.REAL_RESEARCH,
            execution_trust_domain=ExecutionTrustDomain.PRODUCTION,
        )


def test_valid_causal_synthetic_observation_reaches_shared_decimal_risk_calculation(
    tmp_path: Path,
) -> None:
    replay, view = _build_g3_synthetic_capture(tmp_path)

    assessment = assess_g3_synthetic_observation(
        replay=replay,
        view=view,
        call_instrument_id=G3_CALL_ID,
        put_instrument_id=G3_PUT_ID,
        decision_cutoff_utc=G3_CUTOFF,
        evidence_provenance=EvidenceProvenance.SYNTHETIC_TEST,
        execution_trust_domain=ExecutionTrustDomain.SYNTHETIC_TEST_ONLY,
    )

    assert assessment.observation_technically_admitted
    assert not assessment.accepted_economic_evidence
    assert assessment.source_rights_status == "NOT_APPLICABLE_SYNTHETIC_TEST_ONLY"
    assert len(assessment.source_timestamps) >= 8
    assert all(
        item.available_to_strategy_time_utc <= assessment.decision_cutoff_utc
        for item in assessment.source_timestamps
    )
    source_times = {item.record_id: item for item in assessment.source_timestamps}
    call_times = source_times[assessment.call_fill.quote_record_id]
    assert call_times.venue_time_utc == G3_CUTOFF
    assert call_times.received_time_utc == G3_CUTOFF
    assert call_times.received_time_utc <= call_times.ingested_time_utc
    assert call_times.ingested_time_utc <= call_times.available_to_strategy_time_utc
    assert assessment.cost.call.hypothetical_ask_usdc_per_btc == D("195")
    assert assessment.cost.put.hypothetical_ask_usdc_per_btc == D("195")
    assert assessment.cost.call.execution_price_usdc_per_btc == D("200")
    assert assessment.cost.risk_budget_usdc == D("5.00")
    assert assessment.cost.shared_risk_reserve_usdc == D("0.50")
    assert assessment.cost.combined_entry_fee_upper_bound_usdc == D("0.36000000")
    assert assessment.cost.combined_risk_load_usdc == D("4.86000000")
    assert assessment.cost.combined_risk_feasible
    assert assessment.cost.symbolic_straddle_feasible
    assert not assessment.cost.market_input_gates_passed
    assert not assessment.cost.accepted_economic_evidence


def test_symbolic_report_keeps_m04_blocked_and_does_not_claim_market_feasibility() -> None:
    result = report()

    assert json.loads(json.dumps(result)) == result
    assert result["m04"]["frozen_origin_utc"] == "2026-10-30T00:00:00Z"
    assert result["m04"]["observation_status"] == "NOT_RUN_NO_MARKET_DATA_ACQUIRED"
    assert result["m01_395_395_hypothetical_ask_case"]["symbolic_straddle_feasible"] is False
    assert result["conclusion"]["observed_market_feasibility"] == (
        "UNKNOWN_NOT_ASSESSED_NO_QUOTES_OR_DEPTH"
    )
