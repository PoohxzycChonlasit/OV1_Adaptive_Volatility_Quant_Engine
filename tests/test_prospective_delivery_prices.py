from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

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
            _body(
                rows=[
                    f'{{"date":"2099-10-{day:02d}","delivery_price":{day}}}'
                    for day in range(1, PUBLIC_DELIVERY_PRICE_PAGE_COUNT + 2)
                ],
            ),
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
        ),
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
    assert outcome.durable_evidence_identity == result.attempt_evidence_identity
    assert outcome.availability_time_utc == DURABLE
    assert outcome.availability_time_utc >= outcome.retrieval_completed_utc
    assert outcome.availability_time_utc != outcome.expiry_utc
    assert outcome.source_evidence_identities == (result.attempt_evidence_identity,)
    assert outcome.scheduled_opportunity_id == "scheduled-opportunity-2099-10-08"
    assert outcome.market_session_identity == "market-session-scheduled-opportunity-2099-10-08"
    assert outcome.market_session_manifest_sha256 == "a" * 64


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
    assert len(second.source_evidence_identities) == 2
    assert set(second.source_evidence_identities) == {
        first.attempt_evidence_identity,
        second.attempt_evidence_identity,
    }
    source_hashes = {
        hashlib.sha256((tmp_path / "attempts" / identity / "response.bin").read_bytes()).hexdigest()
        for identity in second.source_evidence_identities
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
    assert set(raised.value.evidence_identities) == {
        first.attempt_evidence_identity,
        second_request.request_identity_sha256,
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
    first = _ingest(tmp_path / "one")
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
    assert MAX_OPPORTUNITY_RETAINED_BYTES == 1136 * 1024 * 1024
