from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

import ov1.market.deribit.prospective_delivery_prices as prospective_module
from ov1.execution.s2_capture_profile import (
    MAX_HTTP_RESPONSE_BYTES,
    MAX_OPPORTUNITY_RETAINED_BYTES,
    MAX_OUTCOME_NORMALIZED_BYTES,
    MAX_OUTCOME_RAW_BYTES,
    S2_CAPTURE_PROFILE_ID,
)
from ov1.market.deribit.delivery_prices import (
    DeliveryPriceEvidenceConflict,
    OfficialDeliveryPriceOutcome,
    load_official_delivery_price_outcome,
    require_official_delivery_price_outcome,
)
from ov1.market.deribit.prospective_delivery_prices import (
    MAX_PROSPECTIVE_RESPONSE_BYTES,
    PUBLIC_DELIVERY_PRICE_PAGE_COUNT,
    OutcomeIngestionResult,
    OutcomeOpportunityBinding,
    ProspectiveDeliveryOutcomeConflict,
    ProspectiveDeliveryPriceError,
    ProspectiveDeliveryPriceRequest,
    ProspectiveDeliveryTransportResult,
    ProspectiveOutcomeState,
    _canonical_decimal,
    build_prospective_delivery_price_request,
    ingest_prospective_official_delivery_price,
    verify_prospective_attempt,
    verify_prospective_series,
)
from ov1.quant.forecasting.physical import (
    BtcUsdcDecisionReference,
    DeliveryPricePStarError,
    build_official_delivery_price_return_pair,
    capture_btc_usdc_decision_reference,
    estimate_official_delivery_price_pstar,
    require_authoritative_delivery_price_pstar,
    require_authoritative_delivery_return_pair,
)
from ov1.quant.forecasting.pstar_prefix import (
    build_causal_pstar_training_prefix,
    materialize_pstar_prefix_grid,
)
from tests.quant_fixtures import verified_index_replay

ROOT = Path(__file__).resolve().parents[1]
TARGET_EXPIRY = datetime(2099, 10, 8, 8, tzinfo=UTC)
TARGET_EXPIRY_MS = int(TARGET_EXPIRY.timestamp() * 1000)
CREATED = datetime(2099, 10, 8, 9, tzinfo=UTC)
STARTED = CREATED + timedelta(minutes=1)
COMPLETED = CREATED + timedelta(minutes=2)
DURABLE = CREATED + timedelta(minutes=3)
TARGET_DATE = "2099-10-08"


def _opportunity(
    *,
    expiry: datetime = TARGET_EXPIRY,
    index_name: str = "btc_usdc",
    opportunity_id: str = "scheduled-opportunity-2099-10-08",
) -> OutcomeOpportunityBinding:
    return OutcomeOpportunityBinding(
        opportunity_id=opportunity_id,
        expiration_timestamp_ms=int(expiry.timestamp() * 1000),
        expected_product_family="BTC_LINEAR_USDC_OPTIONS",
        expected_index_name=index_name,
        profile_id=S2_CAPTURE_PROFILE_ID,
        market_session_identity=f"market-session-{opportunity_id}",
        market_session_manifest_sha256="a" * 64,
    )


def _body(
    price: str = "85000.25",
    *,
    event_date: str = TARGET_DATE,
    rows: list[str] | None = None,
    records_total: int | None = None,
    extra: str = "",
) -> bytes:
    row_values = [f'{{"date":"{event_date}","delivery_price":{price}}}'] if rows is None else rows
    total = len(row_values) if records_total is None else records_total
    return (
        '{"jsonrpc":"2.0","result":{"data":['
        + ",".join(row_values)
        + '],"records_total":'
        + str(total)
        + f'}},"testnet":false{extra}}}'
    ).encode("utf-8")


def _transport_result(
    body: bytes | None,
    *,
    started: datetime = STARTED,
    completed: datetime = COMPLETED,
    status: int | None = 200,
    error: str | None = None,
) -> ProspectiveDeliveryTransportResult:
    return ProspectiveDeliveryTransportResult(
        http_status=status,
        response_bytes=body,
        retrieval_started_utc=started,
        retrieval_completed_utc=completed,
        transport_error=error,
    )


def _ingest(
    root: Path,
    *,
    body: bytes | None = None,
    attempt_id: str = "attempt-001",
    opportunity: OutcomeOpportunityBinding | None = None,
    created: datetime = CREATED,
    started: datetime = STARTED,
    completed: datetime = COMPLETED,
    durable: datetime = DURABLE,
    status: int | None = 200,
    transport_error: str | None = None,
    transport_calls: list[int] | None = None,
) -> OutcomeIngestionResult:
    response = _body() if body is None else body

    def fixture_transport(
        _request: ProspectiveDeliveryPriceRequest,
    ) -> ProspectiveDeliveryTransportResult:
        if transport_calls is not None:
            transport_calls.append(1)
        return _transport_result(
            response,
            started=started,
            completed=completed,
            status=status,
            error=transport_error,
        )

    return ingest_prospective_official_delivery_price(
        ROOT,
        root,
        opportunity or _opportunity(),
        attempt_id=attempt_id,
        request_created_utc=created,
        transport=fixture_transport,
        durability_clock=lambda: durable,
    )


def _dated_rows(start_index: int, count: int, *, target_index: int | None = None) -> list[str]:
    start_date = datetime(2000, 1, 1, tzinfo=UTC)
    rows: list[str] = []
    for index in range(start_index, start_index + count):
        event_date = (
            TARGET_DATE
            if index == target_index
            else (start_date + timedelta(days=index)).date().isoformat()
        )
        rows.append(f'{{"date":"{event_date}","delivery_price":{index + 1}}}')
    return rows


def _ingest_pages(
    root: Path,
    responses: dict[int, bytes],
    *,
    attempt_id: str = "attempt-pages",
    created: datetime = CREATED,
    fail_offsets: set[int] | None = None,
    transport_calls: list[int] | None = None,
) -> tuple[OutcomeIngestionResult, list[ProspectiveDeliveryPriceRequest]]:
    requests: list[ProspectiveDeliveryPriceRequest] = []
    clock_index = 0

    def fixture_transport(
        request: ProspectiveDeliveryPriceRequest,
    ) -> ProspectiveDeliveryTransportResult:
        requests.append(request)
        if transport_calls is not None:
            transport_calls.append(request.offset)
        if fail_offsets is not None and request.offset in fail_offsets:
            raise RuntimeError("fixture transport failure")
        page_index = request.offset // PUBLIC_DELIVERY_PRICE_PAGE_COUNT
        started = created + timedelta(minutes=1 + 2 * page_index)
        completed = started + timedelta(minutes=1)
        return _transport_result(
            responses[request.offset],
            started=started,
            completed=completed,
        )

    def fixture_durability_clock() -> datetime:
        nonlocal clock_index
        available = created + timedelta(minutes=3 + 2 * clock_index)
        clock_index += 1
        return available

    result = ingest_prospective_official_delivery_price(
        ROOT,
        root,
        _opportunity(),
        attempt_id=attempt_id,
        request_created_utc=created,
        transport=fixture_transport,
        durability_clock=fixture_durability_clock,
    )
    return result, requests


def _reference(
    temporary: Path,
    *,
    decision: datetime,
    expiry: datetime,
    identity: str,
) -> BtcUsdcDecisionReference:
    replay, view = verified_index_replay(
        temporary,
        identity,
        ((decision, 84_000.0, "fixture-continuity", "fixture-websocket"),),
        view_at_last_observation=True,
    )
    return capture_btc_usdc_decision_reference(
        replay,
        view,
        decision_time_utc=decision,
        target_expiry_timestamp_ms=int(expiry.timestamp() * 1000),
    )


def test_public_request_identity_is_deterministic_and_exact() -> None:
    first = build_prospective_delivery_price_request(
        ROOT,
        _opportunity(),
        attempt_id="attempt-a",
        request_created_utc=CREATED,
    )
    repeat = build_prospective_delivery_price_request(
        ROOT,
        _opportunity(),
        attempt_id="attempt-a",
        request_created_utc=CREATED,
    )
    second_attempt = build_prospective_delivery_price_request(
        ROOT,
        _opportunity(),
        attempt_id="attempt-b",
        request_created_utc=CREATED + timedelta(minutes=1),
    )

    assert first.request_identity_sha256 == repeat.request_identity_sha256
    assert first.canonical_request_sha256 == repeat.canonical_request_sha256
    assert first.request_identity_sha256 != second_attempt.request_identity_sha256
    assert first.canonical_request_sha256 == second_attempt.canonical_request_sha256
    assert first.request_identity["source"] == {
        "venue": "DERIBIT",
        "environment": "production",
        "authentication": "none",
        "method": "GET",
        "endpoint": "https://www.deribit.com/api/v2/public/get_delivery_prices",
    }
    assert first.request_identity["parameters"] == [
        ["index_name", "btc_usdc"],
        ["offset", 0],
        ["count", PUBLIC_DELIVERY_PRICE_PAGE_COUNT],
    ]


def test_wrong_neighbor_index_is_rejected_before_transport(tmp_path: Path) -> None:
    calls: list[int] = []
    with pytest.raises(ProspectiveDeliveryPriceError) as raised:
        _ingest(
            tmp_path,
            opportunity=_opportunity(index_name="btc_usd"),
            transport_calls=calls,
        )
    assert raised.value.state is ProspectiveOutcomeState.OUTCOME_INDEX_MISMATCH
    assert calls == []


def test_response_bytes_and_request_identity_are_hash_bound(tmp_path: Path) -> None:
    raw = _body(extra=',"usIn":1')
    result = _ingest(tmp_path, body=raw)
    outcome = require_official_delivery_price_outcome(result.outcome)
    request = build_prospective_delivery_price_request(
        ROOT,
        _opportunity(),
        attempt_id="attempt-001",
        request_created_utc=CREATED,
    )
    response_path = tmp_path / "attempts" / request.request_identity_sha256 / "response.bin"

    assert response_path.read_bytes() == raw
    assert hashlib.sha256(raw).hexdigest() == outcome.response_sha256
    assert outcome.request_identity_sha256 == request.request_identity_sha256
    assert outcome.canonical_request_sha256 == request.canonical_request_sha256
    assert verify_prospective_attempt(tmp_path, request.request_identity_sha256) == (
        request.request_identity_sha256,
        hashlib.sha256(raw).hexdigest(),
    )


def test_response_cap_is_exact_and_oversize_is_not_truncated(tmp_path: Path) -> None:
    assert MAX_PROSPECTIVE_RESPONSE_BYTES == MAX_HTTP_RESPONSE_BYTES == MAX_OUTCOME_RAW_BYTES
    oversized = b"x" * (MAX_PROSPECTIVE_RESPONSE_BYTES + 1)
    with pytest.raises(ProspectiveDeliveryPriceError) as raised:
        _ingest(tmp_path, body=oversized)
    assert raised.value.state is ProspectiveOutcomeState.OUTCOME_RESPONSE_TOO_LARGE
    request = build_prospective_delivery_price_request(
        ROOT,
        _opportunity(),
        attempt_id="attempt-001",
        request_created_utc=CREATED,
    )
    attempt_dir = tmp_path / "attempts" / request.request_identity_sha256
    receipt = json.loads((attempt_dir / "attempt_receipt.json").read_text(encoding="utf-8"))
    assert receipt["response_bytes"] == len(oversized)
    assert receipt["response_retained"] is False
    assert not (attempt_dir / "response.bin").exists()


@pytest.mark.parametrize(
    ("raw", "state"),
    [
        (b"{", ProspectiveOutcomeState.OUTCOME_MALFORMED_RESPONSE),
        (b"\xff", ProspectiveOutcomeState.OUTCOME_MALFORMED_RESPONSE),
        (
            b'{"jsonrpc":"2.0","error":{"code":-1},"testnet":false}',
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
        ),
        (
            b'{"jsonrpc":"1.0","result":{"data":[],"records_total":0},"testnet":false}',
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
        ),
        (
            b'{"jsonrpc":"2.0","result":{"data":[{"date":"2099-10-08"}],"records_total":1},"testnet":false}',
            ProspectiveOutcomeState.OUTCOME_MALFORMED_RESPONSE,
        ),
        (
            b'{"jsonrpc":"2.0","result":{"data":[{"delivery_price":1}],"records_total":1},"testnet":false}',
            ProspectiveOutcomeState.OUTCOME_EVENT_DATE_MISSING,
        ),
        (
            b'{"jsonrpc":"2.0","result":{"data":[{"date":"2099-10-08","delivery_price":0}],"records_total":1},"testnet":false}',
            ProspectiveOutcomeState.OUTCOME_MALFORMED_RESPONSE,
        ),
        (
            b'{"jsonrpc":"2.0","result":{"data":[{"date":"2099-10-08","delivery_price":-1}],"records_total":1},"testnet":false}',
            ProspectiveOutcomeState.OUTCOME_MALFORMED_RESPONSE,
        ),
        (
            b'{"jsonrpc":"2.0","result":{"data":[{"date":"2099-10-08","delivery_price":1},{"date":"2099-10-08","delivery_price":1}],"records_total":2},"testnet":false}',
            ProspectiveOutcomeState.OUTCOME_EVENT_DATE_AMBIGUOUS,
        ),
        (
            b'{"jsonrpc":"2.0","result":{"data":[{"date":"2099-10-08","delivery_price":NaN}],"records_total":1},"testnet":false}',
            ProspectiveOutcomeState.OUTCOME_MALFORMED_RESPONSE,
        ),
        (
            b'{"jsonrpc":"2.0","jsonrpc":"2.0","result":{"data":[],"records_total":0},"testnet":false}',
            ProspectiveOutcomeState.OUTCOME_MALFORMED_RESPONSE,
        ),
        (
            _body(rows=['{"date":"2099-10-08","delivery_price":1}'], records_total=0),
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
        ),
        (
            b'{"jsonrpc":"2.0","result":{"data":[],"records_total":-1},"testnet":false}',
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
        ),
        (
            b'{"jsonrpc":"2.0","result":{"data":[],"records_total":1.0},"testnet":false}',
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
        ),
        (
            _body(
                rows=[
                    f'{{"date":"2099-10-{day:02d}","delivery_price":{day}}}'
                    for day in range(1, PUBLIC_DELIVERY_PRICE_PAGE_COUNT + 2)
                ],
            ),
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
        ),
    ],
    ids=[
        "bad-json",
        "invalid-utf8",
        "api-error",
        "wrong-jsonrpc",
        "missing-price",
        "missing-date",
        "zero-price",
        "negative-price",
        "duplicate-target",
        "nonfinite-price",
        "duplicate-key",
        "data-exceeds-total",
        "negative-records-total",
        "noninteger-records-total",
        "more-than-requested-count",
    ],
)
def test_malformed_or_non_authoritative_responses_fail_closed(
    tmp_path: Path,
    raw: bytes,
    state: ProspectiveOutcomeState,
) -> None:
    with pytest.raises(ProspectiveDeliveryPriceError) as raised:
        _ingest(tmp_path, body=raw)
    assert raised.value.state is state
    if state is ProspectiveOutcomeState.OUTCOME_EVENT_DATE_AMBIGUOUS:
        manifest = json.loads(
            next((tmp_path / "series").glob("*/series_manifest.json")).read_text(encoding="utf-8")
        )
        assert manifest["pagination_range_complete"] is True
        assert manifest["pageset_consistency_checked"] is False
        assert manifest["source_snapshot_atomicity_established"] is True
        assert not (tmp_path / "normalized").exists()


def test_missing_event_date_is_not_yet_available_not_a_zero_outcome(tmp_path: Path) -> None:
    result = _ingest(tmp_path, body=_body(event_date="2026-10-07"))
    assert result.state is ProspectiveOutcomeState.OUTCOME_NOT_YET_AVAILABLE
    assert result.outcome is None
    normalized = next((tmp_path / "normalized").glob("*.json"))
    record = json.loads(normalized.read_text(encoding="utf-8"))
    assert record["delivery_price"] is None
    assert record["outcome_identity"] is None


def test_empty_result_page_is_not_yet_available(tmp_path: Path) -> None:
    result = _ingest(tmp_path, body=_body(rows=[]))
    assert result.state is ProspectiveOutcomeState.OUTCOME_NOT_YET_AVAILABLE
    assert result.outcome is None
    manifest = json.loads(
        next((tmp_path / "series").glob("*/series_manifest.json")).read_text(encoding="utf-8")
    )
    assert manifest["records_total"] == 0
    assert manifest["page_count"] == 1
    assert manifest["pagination_range_complete"] is True
    assert manifest["pageset_consistency_checked"] is True
    assert manifest["source_snapshot_atomicity_established"] is True


def test_target_on_second_page_uses_full_source_set_without_ordering_assumption(
    tmp_path: Path,
) -> None:
    page_zero = _body(rows=list(reversed(_dated_rows(0, 1000))), records_total=1001)
    page_one = _body(
        rows=_dated_rows(1000, 1, target_index=1000),
        records_total=1001,
    )
    with pytest.raises(ProspectiveDeliveryPriceError) as raised:
        _ingest_pages(tmp_path, {0: page_zero, 1000: page_one})

    assert raised.value.state is ProspectiveOutcomeState.OUTCOME_PAGESET_ATOMICITY_UNPROVEN
    assert len(raised.value.evidence_identities) == 3
    manifest = json.loads(
        next((tmp_path / "series").glob("*/series_manifest.json")).read_text(encoding="utf-8")
    )
    assert manifest["pagination_range_complete"] is True
    assert manifest["pageset_consistency_checked"] is True
    assert manifest["source_snapshot_atomicity_established"] is False
    assert manifest["terminal_state"] == "OUTCOME_PAGESET_ATOMICITY_UNPROVEN"
    assert not (tmp_path / "normalized").exists()


def test_records_total_equal_to_page_size_uses_exactly_one_full_page(tmp_path: Path) -> None:
    calls: list[int] = []
    result = _ingest(
        tmp_path,
        body=_body(rows=_dated_rows(0, 1000, target_index=500), records_total=1000),
        transport_calls=calls,
    )

    assert len(calls) == 1
    assert result.state is ProspectiveOutcomeState.OUTCOME_AVAILABLE
    manifest = json.loads(
        next((tmp_path / "series").glob("*/series_manifest.json")).read_text(encoding="utf-8")
    )
    assert manifest["records_total"] == PUBLIC_DELIVERY_PRICE_PAGE_COUNT
    assert manifest["page_count"] == 1
    assert manifest["pagination_range_complete"] is True
    assert manifest["pageset_consistency_checked"] is True
    assert manifest["source_snapshot_atomicity_established"] is True
    assert manifest["authority_rule"] == (
        "ONE_COMPLETE_RESPONSE_COVERS_CURRENT_RESULT_SET_NO_CROSS_REQUEST_SNAPSHOT_CLAIM"
    )


def test_records_total_999_is_authoritative_in_one_complete_response(tmp_path: Path) -> None:
    result = _ingest(
        tmp_path,
        body=_body(rows=_dated_rows(0, 999), records_total=999),
    )

    assert result.state is ProspectiveOutcomeState.OUTCOME_NOT_YET_AVAILABLE
    manifest = json.loads(
        next((tmp_path / "series").glob("*/series_manifest.json")).read_text(encoding="utf-8")
    )
    assert manifest["page_count"] == 1
    assert manifest["pagination_range_complete"] is True
    assert manifest["pageset_consistency_checked"] is True
    assert manifest["source_snapshot_atomicity_established"] is True


def test_target_on_final_page_is_found_after_all_offsets_are_retained(tmp_path: Path) -> None:
    responses = {
        0: _body(rows=_dated_rows(0, 1000), records_total=2001),
        1000: _body(rows=list(reversed(_dated_rows(1000, 1000))), records_total=2001),
        2000: _body(rows=_dated_rows(2000, 1, target_index=2000), records_total=2001),
    }
    with pytest.raises(ProspectiveDeliveryPriceError) as raised:
        _ingest_pages(tmp_path, responses)

    assert raised.value.state is ProspectiveOutcomeState.OUTCOME_PAGESET_ATOMICITY_UNPROVEN
    manifest = json.loads(
        next((tmp_path / "series").glob("*/series_manifest.json")).read_text(encoding="utf-8")
    )
    assert [page["offset"] for page in manifest["ordered_pages"]] == [0, 1000, 2000]
    assert manifest["pagination_range_complete"] is True
    assert manifest["pageset_consistency_checked"] is True
    assert manifest["source_snapshot_atomicity_established"] is False
    assert not (tmp_path / "normalized").exists()


def test_exact_multipage_boundary_terminates_without_empty_sentinel_request(
    tmp_path: Path,
) -> None:
    responses = {
        0: _body(rows=_dated_rows(0, 1000), records_total=2000),
        1000: _body(rows=_dated_rows(1000, 1000), records_total=2000),
    }
    transport_calls: list[int] = []
    with pytest.raises(ProspectiveDeliveryPriceError) as raised:
        _ingest_pages(tmp_path, responses, transport_calls=transport_calls)

    assert raised.value.state is ProspectiveOutcomeState.OUTCOME_PAGESET_ATOMICITY_UNPROVEN
    assert transport_calls == [0, 1000]
    manifest = json.loads(
        next((tmp_path / "series").glob("*/series_manifest.json")).read_text(encoding="utf-8")
    )
    assert manifest["records_total"] == 2000
    assert manifest["page_count"] == 2
    assert [page["offset"] for page in manifest["ordered_pages"]] == [0, 1000]
    assert manifest["pagination_range_complete"] is True
    assert manifest["source_snapshot_atomicity_established"] is False
    assert not (tmp_path / "normalized").exists()


def test_next_page_cannot_start_before_prior_page_evidence_is_durable(
    tmp_path: Path,
) -> None:
    responses = {
        0: _body(rows=_dated_rows(0, 1000), records_total=1001),
        1000: _body(rows=_dated_rows(1000, 1), records_total=1001),
    }
    requests: list[ProspectiveDeliveryPriceRequest] = []
    durable_call_count = 0

    def fixture_transport(
        request: ProspectiveDeliveryPriceRequest,
    ) -> ProspectiveDeliveryTransportResult:
        requests.append(request)
        page_index = request.offset // PUBLIC_DELIVERY_PRICE_PAGE_COUNT
        started = CREATED + timedelta(minutes=1, seconds=30 * page_index)
        completed = started + timedelta(minutes=1)
        return _transport_result(
            responses[request.offset],
            started=started,
            completed=completed,
        )

    def fixture_durability_clock() -> datetime:
        nonlocal durable_call_count
        durable_call_count += 1
        if durable_call_count == 1:
            return CREATED + timedelta(minutes=2, seconds=45)
        return CREATED + timedelta(minutes=4)

    with pytest.raises(ProspectiveDeliveryPriceError) as raised:
        ingest_prospective_official_delivery_price(
            ROOT,
            tmp_path,
            _opportunity(),
            attempt_id="attempt-pages-durability-order",
            request_created_utc=CREATED,
            transport=fixture_transport,
            durability_clock=fixture_durability_clock,
        )

    assert raised.value.state is ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE
    assert [request.offset for request in requests] == [0, 1000]
    assert len(list((tmp_path / "attempts").iterdir())) == 1
    assert not list((tmp_path / "series").iterdir())
    assert not (tmp_path / "normalized").exists()


def test_multipage_absence_is_atomicity_unproven_and_manifest_binds_each_page(
    tmp_path: Path,
) -> None:
    responses = {
        0: _body(rows=_dated_rows(0, 1000), records_total=1001),
        1000: _body(rows=_dated_rows(1000, 1), records_total=1001),
    }
    transport_calls: list[int] = []
    with pytest.raises(ProspectiveDeliveryPriceError) as first:
        _ingest_pages(tmp_path, responses, transport_calls=transport_calls)

    assert first.value.state is ProspectiveOutcomeState.OUTCOME_PAGESET_ATOMICITY_UNPROVEN
    assert transport_calls == [0, 1000]
    series_request = build_prospective_delivery_price_request(
        ROOT,
        _opportunity(),
        attempt_id="attempt-pages",
        request_created_utc=CREATED,
    )
    manifest_path = (
        tmp_path / "series" / series_request.series_attempt_identity_sha256 / "series_manifest.json"
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["records_total"] == 1001
    assert manifest["completion_state"] == "COMPLETE"
    assert manifest["ordering_assumption"] == "NONE"
    assert manifest["pagination_range_complete"] is True
    assert manifest["pageset_consistency_checked"] is True
    assert manifest["source_snapshot_atomicity_established"] is False
    assert manifest["terminal_state"] == "OUTCOME_PAGESET_ATOMICITY_UNPROVEN"
    assert [page["offset"] for page in manifest["ordered_pages"]] == [0, 1000]
    assert [page["response_sha256"] for page in manifest["ordered_pages"]] == [
        hashlib.sha256(responses[offset]).hexdigest() for offset in (0, 1000)
    ]
    verified = prospective_module._verify_series(
        tmp_path,
        series_request.series_attempt_identity_sha256,
    )
    assert verified.pagination_range_complete is True
    assert verified.pageset_consistency_checked is True
    assert verified.source_snapshot_atomicity_established is False
    with pytest.raises(ProspectiveDeliveryPriceError) as repeated:
        _ingest_pages(tmp_path, responses, transport_calls=transport_calls)
    assert repeated.value.state is first.value.state
    assert repeated.value.evidence_identities == first.value.evidence_identities
    assert transport_calls == [0, 1000]
    assert not (tmp_path / "normalized").exists()
    with pytest.raises(ProspectiveDeliveryPriceError) as public_verify:
        verify_prospective_series(tmp_path, verified.series_evidence_identity)
    assert public_verify.value.state is ProspectiveOutcomeState.OUTCOME_PAGESET_ATOMICITY_UNPROVEN


def test_boundary_shift_with_stable_totals_and_unique_rows_cannot_gain_authority(
    tmp_path: Path,
) -> None:
    # The first response omits position 1000, which held the target in the
    # earlier source view. Before page 1 is requested, that row is replaced by
    # a new date at position 1000 while records_total stays at 1001.
    page_zero = _body(rows=_dated_rows(0, 1000), records_total=1001)
    replaced_boundary_row = _dated_rows(1000, 1, target_index=1000)[0]
    earlier_page_one = _body(rows=[replaced_boundary_row], records_total=1001)
    page_one = _body(rows=_dated_rows(1001, 1), records_total=1001)
    first_rows = json.loads(page_zero)["result"]["data"]
    second_rows = json.loads(page_one)["result"]["data"]
    observed_dates = [row["date"] for row in first_rows + second_rows]

    # All checks from the previous structural rule pass, despite the skipped
    # target row and its one-for-one replacement between requests.
    assert len(first_rows) == 1000
    assert len(second_rows) == 1
    assert len(observed_dates) == 1001
    assert len(set(observed_dates)) == 1001
    assert TARGET_DATE not in observed_dates
    assert json.loads(earlier_page_one)["result"]["records_total"] == 1001
    assert json.loads(earlier_page_one)["result"]["data"][0]["date"] == TARGET_DATE
    assert hashlib.sha256(page_zero).digest() != hashlib.sha256(page_one).digest()

    with pytest.raises(ProspectiveDeliveryPriceError) as raised:
        _ingest_pages(tmp_path, {0: page_zero, 1000: page_one})

    assert raised.value.state is ProspectiveOutcomeState.OUTCOME_PAGESET_ATOMICITY_UNPROVEN
    manifest = json.loads(
        next((tmp_path / "series").glob("*/series_manifest.json")).read_text(encoding="utf-8")
    )
    assert manifest["records_total"] == 1001
    assert manifest["pagination_range_complete"] is True
    assert manifest["pageset_consistency_checked"] is True
    assert manifest["source_snapshot_atomicity_established"] is False
    assert not (tmp_path / "normalized").exists()


def test_diagnostic_multipage_series_cannot_mint_or_conflict_with_single_page_outcome(
    tmp_path: Path,
) -> None:
    with pytest.raises(ProspectiveDeliveryPriceError) as diagnostic:
        _ingest_pages(
            tmp_path,
            {
                0: _body(rows=_dated_rows(0, 1000), records_total=1001),
                1000: _body(
                    price="99999",
                    rows=_dated_rows(1000, 1, target_index=1000),
                    records_total=1001,
                ),
            },
        )
    assert diagnostic.value.state is ProspectiveOutcomeState.OUTCOME_PAGESET_ATOMICITY_UNPROVEN
    assert not (tmp_path / "normalized").exists()

    authoritative = _ingest(
        tmp_path,
        attempt_id="single-page-authoritative",
        body=_body(price="85000.25"),
    )
    assert authoritative.state is ProspectiveOutcomeState.OUTCOME_AVAILABLE
    assert authoritative.outcome is not None
    assert authoritative.outcome.delivery_price == Decimal("85000.25")


def test_legacy_multipage_series_replay_is_reclassified_as_atomicity_unproven(
    tmp_path: Path,
) -> None:
    responses = {
        0: _body(rows=_dated_rows(0, 1000), records_total=1001),
        1000: _body(rows=_dated_rows(1000, 1, target_index=1000), records_total=1001),
    }
    transport_calls: list[int] = []
    with pytest.raises(ProspectiveDeliveryPriceError) as first:
        _ingest_pages(tmp_path, responses, transport_calls=transport_calls)
    assert first.value.state is ProspectiveOutcomeState.OUTCOME_PAGESET_ATOMICITY_UNPROVEN

    series_request = build_prospective_delivery_price_request(
        ROOT,
        _opportunity(),
        attempt_id="attempt-pages",
        request_created_utc=CREATED,
    )
    series_dir = tmp_path / "series" / series_request.series_attempt_identity_sha256
    manifest_path = series_dir / "series_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for field in (
        "pagination_range_complete",
        "pageset_consistency_checked",
        "source_snapshot_atomicity_established",
        "authority_rule",
    ):
        manifest.pop(field)
    manifest["schema_version"] = "ov1.deribit.prospective_delivery_series.v1"
    manifest.pop("series_identity_sha256")
    legacy_identity = hashlib.sha256(
        json.dumps(
            manifest,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    manifest["series_identity_sha256"] = legacy_identity
    manifest_bytes = json.dumps(
        manifest,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    manifest_path.write_bytes(manifest_bytes)
    durability_path = (
        tmp_path / "series_durability" / f"{series_request.series_attempt_identity_sha256}.json"
    )
    durability = json.loads(durability_path.read_text(encoding="utf-8"))
    durability["series_identity_sha256"] = legacy_identity
    durability["series_manifest_sha256"] = hashlib.sha256(manifest_bytes).hexdigest()
    durability_path.write_text(
        json.dumps(durability, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )

    with pytest.raises(ProspectiveDeliveryPriceError) as replay:
        _ingest_pages(tmp_path, responses, transport_calls=transport_calls)
    assert replay.value.state is ProspectiveOutcomeState.OUTCOME_PAGESET_ATOMICITY_UNPROVEN
    assert transport_calls == [0, 1000]
    assert not (tmp_path / "normalized").exists()


def test_duplicate_target_on_later_page_is_ambiguous_and_does_not_stop_early(
    tmp_path: Path,
) -> None:
    responses = {
        0: _body(rows=_dated_rows(0, 1000, target_index=999), records_total=1001),
        1000: _body(rows=_dated_rows(1000, 1, target_index=1000), records_total=1001),
    }
    with pytest.raises(ProspectiveDeliveryPriceError) as raised:
        _ingest_pages(tmp_path, responses)

    assert raised.value.state is ProspectiveOutcomeState.OUTCOME_EVENT_DATE_AMBIGUOUS
    assert [path.name for path in sorted((tmp_path / "attempts").iterdir()) if path.is_dir()]
    assert len(list((tmp_path / "attempts").iterdir())) == 2
    manifest = json.loads(
        next((tmp_path / "series").glob("*/series_manifest.json")).read_text(encoding="utf-8")
    )
    assert manifest["pagination_range_complete"] is True
    assert manifest["pageset_consistency_checked"] is False
    assert manifest["source_snapshot_atomicity_established"] is False


def test_changed_records_total_fails_without_restarting_the_page_walk(tmp_path: Path) -> None:
    responses = {
        0: _body(rows=_dated_rows(0, 1000), records_total=1001),
        1000: _body(rows=_dated_rows(1000, 1), records_total=1002),
    }
    with pytest.raises(ProspectiveDeliveryPriceError) as raised:
        _ingest_pages(tmp_path, responses)

    assert raised.value.state is ProspectiveOutcomeState.OUTCOME_PAGESET_CHANGED_DURING_ACQUISITION
    assert len(list((tmp_path / "attempts").iterdir())) == 2


def test_short_page_is_inconsistent_and_never_means_not_yet_available(tmp_path: Path) -> None:
    responses = {
        0: _body(rows=_dated_rows(0, 999), records_total=1001),
    }
    with pytest.raises(ProspectiveDeliveryPriceError) as raised:
        _ingest_pages(tmp_path, responses)

    assert raised.value.state is ProspectiveOutcomeState.OUTCOME_PAGESET_INCONSISTENT
    assert len(requests := list((tmp_path / "attempts").iterdir())) == 1
    assert requests


def test_repeated_page_and_cross_page_duplicate_rows_fail_closed(tmp_path: Path) -> None:
    repeated = _body(rows=_dated_rows(0, 1000), records_total=2000)
    with pytest.raises(ProspectiveDeliveryPriceError) as raised:
        _ingest_pages(tmp_path, {0: repeated, 1000: repeated})

    assert raised.value.state is ProspectiveOutcomeState.OUTCOME_PAGESET_INCONSISTENT


def test_missing_page_is_a_transport_failure_and_cannot_be_retried_with_same_attempt(
    tmp_path: Path,
) -> None:
    responses = {0: _body(rows=_dated_rows(0, 1000), records_total=1001)}
    with pytest.raises(ProspectiveDeliveryPriceError) as first:
        _ingest_pages(tmp_path, responses, fail_offsets={1000})
    assert first.value.state is ProspectiveOutcomeState.OUTCOME_TRANSPORT_ERROR

    with pytest.raises(ProspectiveDeliveryPriceError) as repeat:
        _ingest_pages(tmp_path, responses, fail_offsets={1000})
    assert repeat.value.state is ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE


def test_series_raw_cap_and_page_count_bounds_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page_zero = _body(rows=_dated_rows(0, 1000), records_total=1001)
    page_one = _body(rows=_dated_rows(1000, 1), records_total=1001)
    monkeypatch.setattr(
        prospective_module,
        "MAX_OUTCOME_SERIES_RAW_BYTES",
        len(page_zero) + len(page_one) - 1,
    )
    with pytest.raises(ProspectiveDeliveryPriceError) as raw_cap:
        _ingest_pages(tmp_path / "raw-cap", {0: page_zero, 1000: page_one})
    assert raw_cap.value.state is ProspectiveOutcomeState.OUTCOME_STORAGE_ENVELOPE_REQUIRES_REVIEW

    monkeypatch.setattr(
        prospective_module,
        "MAX_OUTCOME_SERIES_RAW_BYTES",
        MAX_OUTCOME_RAW_BYTES,
    )
    large_total = _body(rows=_dated_rows(0, 1000), records_total=1_000_001)
    with pytest.raises(ProspectiveDeliveryPriceError) as page_bound:
        _ingest_pages(tmp_path / "page-bound", {0: large_total}, attempt_id="attempt-large")
    assert (
        page_bound.value.state is ProspectiveOutcomeState.OUTCOME_STORAGE_ENVELOPE_REQUIRES_REVIEW
    )


def test_page_byte_mutation_invalidates_the_complete_series(tmp_path: Path) -> None:
    responses = {
        0: _body(rows=_dated_rows(0, 1000), records_total=1001),
        1000: _body(rows=_dated_rows(1000, 1, target_index=1000), records_total=1001),
    }
    with pytest.raises(ProspectiveDeliveryPriceError) as unproven:
        _ingest_pages(tmp_path, responses)
    assert unproven.value.state is ProspectiveOutcomeState.OUTCOME_PAGESET_ATOMICITY_UNPROVEN
    second_page_request = build_prospective_delivery_price_request(
        ROOT,
        _opportunity(),
        attempt_id="attempt-pages",
        request_created_utc=CREATED,
        offset=1000,
    )
    page_path = tmp_path / "attempts" / second_page_request.request_identity_sha256 / "response.bin"
    page_path.write_bytes(page_path.read_bytes() + b" ")

    with pytest.raises(ProspectiveDeliveryPriceError) as raised:
        verify_prospective_series(
            tmp_path,
            unproven.value.evidence_identities[-1],
        )
    assert raised.value.state is ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH


def test_exact_expiry_date_mints_existing_official_type_and_evidence_availability(
    tmp_path: Path,
) -> None:
    result = _ingest(tmp_path)
    outcome = require_official_delivery_price_outcome(result.outcome)

    assert type(outcome) is OfficialDeliveryPriceOutcome
    assert outcome.index_name == "btc_usdc"
    assert outcome.expiration_timestamp_ms == TARGET_EXPIRY_MS
    assert outcome.expiry_utc == TARGET_EXPIRY
    assert outcome.event_date.isoformat() == TARGET_DATE
    assert outcome.delivery_price == Decimal("85000.25")
    assert outcome.durable_evidence_commit is None
    assert outcome.durable_evidence_identity == result.series_evidence_identity
    assert outcome.availability_time_utc == DURABLE
    assert outcome.availability_time_utc >= outcome.retrieval_completed_utc
    assert outcome.availability_time_utc != outcome.expiry_utc
    assert set(outcome.source_evidence_identities) == {
        result.attempt_evidence_identity,
        result.series_evidence_identity,
    }
    assert outcome.scheduled_opportunity_id == "scheduled-opportunity-2099-10-08"
    assert outcome.market_session_identity == "market-session-scheduled-opportunity-2099-10-08"
    assert outcome.market_session_manifest_sha256 == "a" * 64
    manifest = json.loads(
        next((tmp_path / "series").glob("*/series_manifest.json")).read_text(encoding="utf-8")
    )
    assert manifest["records_total"] == 1
    assert manifest["page_count"] == 1
    assert manifest["pagination_range_complete"] is True
    assert manifest["pageset_consistency_checked"] is True
    assert manifest["source_snapshot_atomicity_established"] is True


def test_transport_and_http_failures_have_typed_states_and_retain_attempt_metadata(
    tmp_path: Path,
) -> None:
    with pytest.raises(ProspectiveDeliveryPriceError) as transport_error:
        _ingest(
            tmp_path / "transport",
            body=None,
            status=None,
            transport_error="CONNECTION_RESET",
        )
    assert transport_error.value.state is ProspectiveOutcomeState.OUTCOME_TRANSPORT_ERROR

    with pytest.raises(ProspectiveDeliveryPriceError) as protocol_error:
        _ingest(tmp_path / "http", status=503)
    assert protocol_error.value.state is ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR


def test_timestamp_order_is_fail_closed(tmp_path: Path) -> None:
    with pytest.raises(ProspectiveDeliveryPriceError) as bad_transport:
        _ingest(
            tmp_path,
            started=CREATED - timedelta(seconds=1),
        )
    assert bad_transport.value.state is ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE

    with pytest.raises(ProspectiveDeliveryPriceError) as bad_durable:
        _ingest(
            tmp_path / "durable",
            durable=COMPLETED - timedelta(microseconds=1),
        )
    assert bad_durable.value.state is ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE


def test_identical_request_and_bytes_are_idempotent_without_second_transport_call(
    tmp_path: Path,
) -> None:
    calls: list[int] = []
    first = _ingest(tmp_path, transport_calls=calls)
    repeated = _ingest(tmp_path, transport_calls=calls)

    assert calls == [1]
    assert first.attempt_evidence_identity == repeated.attempt_evidence_identity
    assert first.outcome is not None and repeated.outcome is not None
    assert first.outcome.outcome_identity == repeated.outcome.outcome_identity
    assert first.outcome.response_sha256 == repeated.outcome.response_sha256


def test_same_target_and_price_from_different_bytes_preserves_both_evidence_ids(
    tmp_path: Path,
) -> None:
    first = _ingest(tmp_path, body=_body("85000.250"), attempt_id="attempt-a")
    second = _ingest(
        tmp_path,
        body=_body("85000.25", extra=',"usIn":2'),
        attempt_id="attempt-b",
        created=CREATED + timedelta(minutes=4),
        started=STARTED + timedelta(minutes=4),
        completed=COMPLETED + timedelta(minutes=4),
        durable=DURABLE + timedelta(minutes=4),
    )

    assert first.outcome is not None and second.outcome is not None
    assert first.outcome.outcome_identity == second.outcome.outcome_identity
    assert first.outcome.response_sha256 == second.outcome.response_sha256
    assert len(second.source_evidence_identities) == 4
    assert set(second.source_evidence_identities) == {
        first.attempt_evidence_identity,
        first.series_evidence_identity,
        second.attempt_evidence_identity,
        second.series_evidence_identity,
    }
    page_identities = (*first.page_evidence_identities, *second.page_evidence_identities)
    source_hashes = {
        hashlib.sha256((tmp_path / "attempts" / identity / "response.bin").read_bytes()).hexdigest()
        for identity in page_identities
    }
    assert len(source_hashes) == 2


def test_decimal_canonicalization_preserves_arbitrary_precision_without_context_rounding() -> None:
    exact = Decimal("123456789012345678901234567890.12345678901234567890")
    canonical = _canonical_decimal(exact)

    assert Decimal(canonical) == exact
    assert _canonical_decimal(Decimal("1.2300")) == _canonical_decimal(Decimal("1.23"))


def test_different_prices_for_same_expiry_conflict_and_preserve_both_sources(
    tmp_path: Path,
) -> None:
    conflict_expiry = datetime(2099, 10, 15, 8, tzinfo=UTC)
    conflict_opportunity = _opportunity(
        expiry=conflict_expiry,
        opportunity_id="scheduled-conflict-opportunity",
    )
    conflict_created = datetime(2099, 10, 15, 9, tzinfo=UTC)
    first = _ingest(
        tmp_path,
        body=_body("85000.25", event_date=conflict_expiry.date().isoformat()),
        attempt_id="attempt-a",
        opportunity=conflict_opportunity,
        created=conflict_created,
        started=conflict_created + timedelta(minutes=1),
        completed=conflict_created + timedelta(minutes=2),
        durable=conflict_created + timedelta(minutes=3),
    )
    first_reference = _reference(
        tmp_path / "conflict-prior-reference",
        decision=datetime(2099, 10, 14, 9, tzinfo=UTC),
        expiry=conflict_expiry,
        identity="fixture-conflict-prior-reference",
    )
    first_pair = build_official_delivery_price_return_pair(
        first_reference,
        require_official_delivery_price_outcome(first.outcome),
    )
    later_reference = _reference(
        tmp_path / "conflict-later-reference",
        decision=datetime(2099, 10, 16, 9, tzinfo=UTC),
        expiry=datetime(2099, 10, 17, 8, tzinfo=UTC),
        identity="fixture-conflict-later-reference",
    )
    prior_distribution = estimate_official_delivery_price_pstar(
        later_reference,
        (first_pair,),
    )
    second_request = build_prospective_delivery_price_request(
        ROOT,
        conflict_opportunity,
        attempt_id="attempt-b",
        request_created_utc=conflict_created + timedelta(minutes=4),
    )

    with pytest.raises(ProspectiveDeliveryOutcomeConflict) as raised:
        _ingest(
            tmp_path,
            body=_body("85001.25", event_date=conflict_expiry.date().isoformat()),
            attempt_id="attempt-b",
            opportunity=conflict_opportunity,
            created=conflict_created + timedelta(minutes=4),
            started=conflict_created + timedelta(minutes=5),
            completed=conflict_created + timedelta(minutes=6),
            durable=conflict_created + timedelta(minutes=7),
        )

    assert raised.value.state is ProspectiveOutcomeState.DELIVERY_OUTCOME_CONFLICT
    second_series_manifest = json.loads(
        (
            tmp_path
            / "series"
            / second_request.series_attempt_identity_sha256
            / "series_manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert set(raised.value.evidence_identities) == {
        first.series_evidence_identity,
        second_series_manifest["series_identity_sha256"],
    }
    assert (tmp_path / "attempts" / second_request.request_identity_sha256).is_dir()
    with pytest.raises(DeliveryPriceEvidenceConflict, match="blocked by retained conflicting"):
        require_official_delivery_price_outcome(first.outcome)
    with pytest.raises(DeliveryPriceEvidenceConflict, match="blocked by retained conflicting"):
        require_authoritative_delivery_return_pair(first_pair)
    with pytest.raises(DeliveryPriceEvidenceConflict, match="blocked by retained conflicting"):
        require_authoritative_delivery_price_pstar(prior_distribution)


@pytest.mark.parametrize("artifact", ["response.bin", "request_identity.json"])
def test_mutated_source_bytes_prevent_authoritative_recreation(
    tmp_path: Path,
    artifact: str,
) -> None:
    result = _ingest(tmp_path)
    assert result.outcome is not None
    path = tmp_path / "attempts" / result.attempt_evidence_identity / artifact
    path.write_bytes(path.read_bytes() + b" ")

    with pytest.raises(ProspectiveDeliveryPriceError) as raised:
        _ingest(tmp_path)
    assert raised.value.state is ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH


def test_old_committed_probe_keeps_its_existing_outcome_identity() -> None:
    old = load_official_delivery_price_outcome(
        ROOT,
        expiration_timestamp_ms=int(datetime(2026, 10, 5, 8, tzinfo=UTC).timestamp() * 1000),
    )
    assert old.outcome_identity == (
        "43102d66c124593cf965d6486abcbe623203deb15902fbcc334fabd9cd14c4b6"
    )
    assert old.durable_evidence_commit == "f029e170eea75f4fe710451156988ef6f2ddae8b"
    assert old.request_identity_sha256 is None


def test_strict_next_forecast_causality_rejects_equal_or_later_availability(
    tmp_path: Path,
) -> None:
    forecast_cutoff = datetime(2099, 10, 9, 9, tzinfo=UTC)
    reference = _reference(
        tmp_path / "reference-equality",
        decision=forecast_cutoff,
        expiry=datetime(2099, 10, 10, 8, tzinfo=UTC),
        identity="fixture-equality-current-reference",
    )

    equal_result = _ingest(
        tmp_path / "equal",
        created=forecast_cutoff - timedelta(minutes=2),
        started=forecast_cutoff - timedelta(minutes=1),
        completed=forecast_cutoff,
        durable=forecast_cutoff,
    )
    equal_pair_reference = _reference(
        tmp_path / "equal-pair-reference",
        decision=datetime(2099, 10, 7, 9, tzinfo=UTC),
        expiry=TARGET_EXPIRY,
        identity="fixture-equality-prior-reference",
    )
    equal_pair = build_official_delivery_price_return_pair(
        equal_pair_reference,
        require_official_delivery_price_outcome(equal_result.outcome),
    )
    assert equal_pair.outcome_availability_utc == forecast_cutoff
    with pytest.raises(DeliveryPricePStarError, match="no causally available"):
        estimate_official_delivery_price_pstar(reference, (equal_pair,))

    later_root = tmp_path / "later"
    later_result = _ingest(
        later_root,
        attempt_id="attempt-later",
        created=forecast_cutoff - timedelta(minutes=1),
        started=forecast_cutoff,
        completed=forecast_cutoff + timedelta(seconds=1),
        durable=forecast_cutoff + timedelta(seconds=2),
    )
    later_pair_reference = _reference(
        tmp_path / "later-pair-reference",
        decision=datetime(2099, 10, 7, 9, tzinfo=UTC),
        expiry=TARGET_EXPIRY,
        identity="fixture-later-prior-reference",
    )
    later_pair = build_official_delivery_price_return_pair(
        later_pair_reference,
        require_official_delivery_price_outcome(later_result.outcome),
    )
    assert later_pair.outcome_availability_utc > forecast_cutoff
    with pytest.raises(DeliveryPricePStarError, match="no causally available"):
        estimate_official_delivery_price_pstar(reference, (later_pair,))


def test_prospective_outcomes_feed_existing_synthetic_prefix_snapshot_only_causally(
    tmp_path: Path,
) -> None:
    first = _ingest(
        tmp_path / "one",
        body=_body(
            rows=_dated_rows(0, 2, target_index=0),
            records_total=2,
        ),
        attempt_id="attempt-prefix-single-page",
    )
    assert first.state is ProspectiveOutcomeState.OUTCOME_AVAILABLE
    assert first.outcome is not None
    expiry_two = datetime(2099, 10, 9, 8, tzinfo=UTC)
    second = _ingest(
        tmp_path / "two",
        body=_body(event_date=expiry_two.date().isoformat()),
        opportunity=_opportunity(
            expiry=expiry_two,
            opportunity_id="scheduled-opportunity-2099-10-09",
        ),
        attempt_id="attempt-two",
        created=datetime(2099, 10, 9, 9, tzinfo=UTC),
        started=datetime(2099, 10, 9, 9, 1, tzinfo=UTC),
        completed=datetime(2099, 10, 9, 9, 2, tzinfo=UTC),
        durable=datetime(2099, 10, 9, 9, 3, tzinfo=UTC),
    )
    prior_one = _reference(
        tmp_path / "reference-one",
        decision=datetime(2099, 10, 7, 9, tzinfo=UTC),
        expiry=TARGET_EXPIRY,
        identity="fixture-prefix-reference-one",
    )
    prior_two = _reference(
        tmp_path / "reference-two",
        decision=datetime(2099, 10, 8, 9, tzinfo=UTC),
        expiry=expiry_two,
        identity="fixture-prefix-reference-two",
    )
    pair_one = build_official_delivery_price_return_pair(
        prior_one,
        require_official_delivery_price_outcome(first.outcome),
    )
    pair_two = build_official_delivery_price_return_pair(
        prior_two,
        require_official_delivery_price_outcome(second.outcome),
    )
    frozen_at = datetime(2099, 10, 10, 10, tzinfo=UTC)
    grid = materialize_pstar_prefix_grid((pair_one, pair_two), frozen_at_utc=frozen_at)
    evaluation_reference = _reference(
        tmp_path / "reference-evaluation",
        decision=datetime(2099, 10, 11, 9, tzinfo=UTC),
        expiry=datetime(2099, 10, 12, 8, tzinfo=UTC),
        identity="fixture-prefix-evaluation-reference",
    )
    prefix = build_causal_pstar_training_prefix(
        evaluation_reference,
        (pair_one, pair_two),
        grid,
        prefix_size=2,
    )

    assert grid.maximum_training_size == 2  # synthetic fixture only
    assert prefix.training_pair_identities == grid.ordered_training_pair_identities
    assert all(
        pair.outcome_availability_utc < evaluation_reference.decision_time_utc
        for pair in prefix.training_pairs
    )


def test_storage_caps_and_profile_envelope_remain_frozen() -> None:
    assert MAX_OUTCOME_RAW_BYTES == 16 * 1024 * 1024
    assert MAX_OUTCOME_NORMALIZED_BYTES == 16 * 1024 * 1024
    assert MAX_PROSPECTIVE_RESPONSE_BYTES == 16 * 1024 * 1024
    assert prospective_module.MAX_OUTCOME_SERIES_RAW_BYTES == MAX_OUTCOME_RAW_BYTES
    assert prospective_module.MAX_OUTCOME_SERIES_METADATA_BYTES == 16 * 1024 * 1024
    assert prospective_module.MAX_OUTCOME_SERIES_PAGE_COUNT == 1000
    assert MAX_OPPORTUNITY_RETAINED_BYTES == 1136 * 1024 * 1024
