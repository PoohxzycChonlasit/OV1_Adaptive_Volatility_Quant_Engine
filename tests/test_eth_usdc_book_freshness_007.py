from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from ov1.execution.eth_usdc_options_paper import EthUsdcPaperSettings
from ov1.market.deribit.eth_usdc_options import (
    MAX_BOOK_AGE_MS,
    BoundedDeribitPublicRpc,
    EthUsdcInstrument,
    EthUsdcOrderBook,
    EthUsdcPublicDataError,
    PublicJsonRpcResponse,
    PublicRequestEvidence,
    diagnose_order_book_observation,
)
from tools.ov1_eth_usdc_options_public_paper_cycle_004 import (
    BOOK_FRESHNESS_007_MISSION_ID,
    MISSION_AUTHORIZATION_EXPIRIES_UTC,
    _validate_mission_007_diagnostic_receipts,
    run_public_cycle,
)


BASE = datetime(2026, 11, 4, 10, 0, tzinfo=UTC)
BASE_MS = int(BASE.timestamp() * 1000)
INSTRUMENT_NAME = "ETH_USDC-5NOV26-2420-C"


def _instrument() -> EthUsdcInstrument:
    return EthUsdcInstrument.from_api(
        {
            "instrument_name": INSTRUMENT_NAME,
            "instrument_id": 725264,
            "kind": "option",
            "instrument_type": "linear",
            "base_currency": "ETH",
            "quote_currency": "USDC",
            "counter_currency": "USDC",
            "settlement_currency": "USDC",
            "price_index": "eth_usdc",
            "state": "open",
            "is_active": True,
            "option_type": "call",
            "strike": "2420",
            "expiration_timestamp": int(datetime(2026, 11, 5, 8, 0, tzinfo=UTC).timestamp() * 1000),
            "contract_size": "1",
            "min_trade_amount": "0.1",
            "tick_size": "0.2",
            "tick_size_steps": [{"above_price": "50", "tick_size": "1"}],
            "taker_commission": "0.0003",
        }
    )


def _request(
    sequence: int,
    method: str,
    requested: datetime,
    received: datetime,
    *,
    params: dict[str, object] | None = None,
    clock_offset_ms: int = 0,
) -> PublicRequestEvidence:
    server_in = int((requested + timedelta(milliseconds=clock_offset_ms)).timestamp() * 1_000_000)
    return PublicRequestEvidence(
        sequence=sequence,
        method=method,
        params=params or {},
        request_url=f"https://www.deribit.com/api/v2/{method}",
        requested_at_utc=requested.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        received_at_utc=received.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        http_status=200,
        body_bytes=128,
        complete=True,
        body_sha256=hashlib.sha256(f"response-{sequence}".encode()).hexdigest(),
        content_encoding="identity",
        content_type="application/json",
        http_method="POST",
        request_id=sequence,
        request_id_type="integer",
        response_id_json=json.dumps(sequence),
        response_id_type="integer",
        response_jsonrpc="2.0",
        server_us_in=server_in,
        server_us_out=server_in + 500,
        retry_count=0,
        redirect_followed=False,
    )


def _clock_response(
    sequence: int,
    requested: datetime,
    received: datetime,
    value_ms: int,
    *,
    clock_offset_ms: int = 0,
) -> PublicJsonRpcResponse:
    request = _request(
        sequence,
        "public/get_time",
        requested,
        received,
        clock_offset_ms=clock_offset_ms,
    )
    return PublicJsonRpcResponse(request=request, result=value_ms)


def _book_request(*, clock_offset_ms: int = 0) -> PublicRequestEvidence:
    return _request(
        3,
        "public/get_order_book",
        BASE + timedelta(milliseconds=20),
        BASE + timedelta(milliseconds=30),
        params={"depth": 5, "instrument_name": INSTRUMENT_NAME},
        clock_offset_ms=clock_offset_ms,
    )


def _book_result(*, timestamp: object = BASE_MS + 25) -> dict[str, object]:
    return {
        "instrument_name": INSTRUMENT_NAME,
        "state": "open",
        "timestamp": timestamp,
        "change_id": 12345,
        "bids": [["3.0", "0.7"], ["2.8", "1.2"]],
        "asks": [["3.8", "0.6"], ["4.0", "1.1"]],
        "best_bid_price": "3.0",
        "best_bid_amount": "0.7",
        "best_ask_price": "3.8",
        "best_ask_amount": "0.6",
    }


def _diagnose(
    result: object | None = None,
    *,
    before_ms: int | None = None,
    after_ms: int | None = None,
    clock_offset_ms: int = 0,
) -> tuple[EthUsdcOrderBook, dict[str, object]]:
    server_base_ms = BASE_MS + clock_offset_ms
    before = _clock_response(
        2,
        BASE,
        BASE + timedelta(milliseconds=10),
        server_base_ms + 5 if before_ms is None else before_ms,
        clock_offset_ms=clock_offset_ms,
    )
    after = _clock_response(
        4,
        BASE + timedelta(milliseconds=40),
        BASE + timedelta(milliseconds=50),
        server_base_ms + 45 if after_ms is None else after_ms,
        clock_offset_ms=clock_offset_ms,
    )
    return diagnose_order_book_observation(
        _book_result(timestamp=server_base_ms + 25) if result is None else result,
        instrument=_instrument(),
        book_request=_book_request(clock_offset_ms=clock_offset_ms),
        get_time_before=before,
        get_time_after=after,
    )


def _assert_reason(result: object, expected: str) -> dict[str, object]:
    with pytest.raises(EthUsdcPublicDataError) as caught:
        _diagnose(result)
    assert caught.value.reason_code == expected
    assert caught.value.diagnostic is not None
    assert caught.value.diagnostic["reason_code"] == expected
    assert caught.value.diagnostic["failing_predicate"]
    assert caught.value.diagnostic["book_continuity"] == "UNPROVEN_SINGLE_REST_SNAPSHOT"
    return caught.value.diagnostic


def test_valid_epoch_milliseconds_are_normalized_and_diagnostic_is_complete() -> None:
    book, diagnostic = _diagnose()

    assert book.venue_timestamp_utc == BASE + timedelta(milliseconds=25)
    assert book.local_received_at_utc == BASE + timedelta(milliseconds=30)
    assert diagnostic["validation"] == "PASS"
    assert diagnostic["normalized_venue_timestamp_utc"] == "2026-11-04T10:00:00.025Z"
    assert diagnostic["computed_book_age_ms"] == {
        "at_get_time_before": "-20",
        "at_get_time_after": "20",
    }
    assert diagnostic["accepted_freshness_threshold_ms"] == MAX_BOOK_AGE_MS == 2_000
    assert diagnostic["best_ask"] == {
        "price_usdc_per_eth": "3.8",
        "amount_eth": "0.6",
    }
    assert diagnostic["change_id"] == 12345
    assert diagnostic["book_continuity"] == "UNPROVEN_SINGLE_REST_SNAPSHOT"
    assert diagnostic["local_clock_offset_estimates"]["after_server_minus_local_ms"] == "-4.75"


@pytest.mark.parametrize(
    "timestamp",
    [BASE_MS // 1000, BASE_MS * 1000],
    ids=["seconds-instead-of-milliseconds", "microseconds-instead-of-milliseconds"],
)
def test_epoch_unit_confusion_is_rejected_without_implicit_conversion(timestamp: int) -> None:
    diagnostic = _assert_reason(_book_result(timestamp=timestamp), "BOOK_TIMESTAMP_INVALID")
    assert diagnostic["normalized_venue_timestamp_utc"] is None


def test_aware_utc_datetime_reference_is_supported_and_naive_is_rejected() -> None:
    book, _ = _diagnose()
    book.validate_freshness(BASE + timedelta(milliseconds=45, microseconds=500))
    with pytest.raises(EthUsdcPublicDataError) as caught:
        book.validate_freshness(datetime(2026, 11, 4, 10, 0, 0, 45))
    assert caught.value.reason_code == "CLOCK_REFERENCE_INVALID"


def test_stale_and_future_books_have_distinct_rejections() -> None:
    stale = _book_result(timestamp=BASE_MS - 1_956)
    with pytest.raises(EthUsdcPublicDataError) as stale_error:
        _diagnose(stale)
    assert stale_error.value.reason_code == "BOOK_LAST_CHANGE_TOO_OLD"

    future = _book_result(timestamp=BASE_MS + 100)
    with pytest.raises(EthUsdcPublicDataError) as future_error:
        _diagnose(future, after_ms=BASE_MS + 99)
    assert future_error.value.reason_code == "BOOK_TIMESTAMP_FUTURE"


def test_invalid_clock_reference_is_distinct_and_preserves_partial_diagnostic() -> None:
    with pytest.raises(EthUsdcPublicDataError) as caught:
        _diagnose(before_ms=0)
    assert caught.value.reason_code == "CLOCK_REFERENCE_INVALID"
    assert caught.value.diagnostic is not None
    assert caught.value.diagnostic["accepted_freshness_threshold_ms"] == 2_000


def test_local_clock_skew_is_measured_without_replacing_venue_age_reference() -> None:
    book, diagnostic = _diagnose(clock_offset_ms=-5_000)
    assert book.venue_timestamp_utc == BASE + timedelta(milliseconds=-4_975)
    assert diagnostic["validation"] == "PASS"
    assert Decimal(
        diagnostic["local_clock_offset_estimates"]["after_server_minus_local_ms"]
    ) == Decimal("-5004.75")


def test_missing_timestamp_and_invalid_state_have_distinct_rejections() -> None:
    missing = _book_result()
    del missing["timestamp"]
    missing_diagnostic = _assert_reason(missing, "BOOK_TIMESTAMP_MISSING")
    assert missing_diagnostic["raw_venue_timestamp_ms"] is None

    closed = _book_result()
    closed["state"] = "closed"
    _assert_reason(closed, "BOOK_STATE_NOT_OPEN")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda result: result.update(bids=[]),
        lambda result: result.update(asks=[]),
        lambda result: result.update(bids=[["3.8", "1"]]),
        lambda result: result.update(best_ask_amount="0.5"),
        lambda result: result.update(asks=[["3.8", "0"]]),
    ],
    ids=["empty-bids", "empty-asks", "crossed", "depth-disagrees", "zero-depth"],
)
def test_empty_crossed_or_non_executable_depth_is_rejected(mutate) -> None:
    result = _book_result()
    mutate(result)
    _assert_reason(result, "BOOK_DEPTH_INVALID")


def test_safe_summaries_retain_time_and_top_of_book_without_raw_capture() -> None:
    time_summary = json.loads(
        BoundedDeribitPublicRpc._safe_result_summary("public/get_time", BASE_MS)
    )
    book_summary = json.loads(
        BoundedDeribitPublicRpc._safe_result_summary("public/get_order_book", _book_result())
    )

    assert time_summary == {"result_type": "integer", "value": str(BASE_MS)}
    assert book_summary["fields"]["timestamp"]["value"] == str(BASE_MS + 25)
    assert book_summary["fields"]["change_id"]["value"] == "12345"
    assert book_summary["fields"]["asks"]["top_levels"][0] == [
        {"type": "string", "value": "3.8", "value_truncated": False},
        {"type": "string", "value": "0.6", "value_truncated": False},
    ]
    assert len(json.dumps(book_summary, separators=(",", ":"))) <= 2048


def _prior_diagnostic_receipts() -> tuple[dict[str, object], ...]:
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    now_us = now_ms * 1000
    methods = (
        "public/get_instrument",
        "public/get_time",
        "public/get_order_book",
        "public/get_time",
    )
    params_list: tuple[dict[str, object], ...] = (
        {"instrument_name": INSTRUMENT_NAME},
        {},
        {"depth": 5, "instrument_name": INSTRUMENT_NAME},
        {},
    )
    summaries = (
        json.loads(
            BoundedDeribitPublicRpc._safe_result_summary(
                "public/get_instrument",
                {"instrument_name": INSTRUMENT_NAME, "state": "open", "is_active": True},
            )
        ),
        json.loads(BoundedDeribitPublicRpc._safe_result_summary("public/get_time", now_ms)),
        json.loads(BoundedDeribitPublicRpc._safe_result_summary("public/get_order_book", _book_result())),
        json.loads(BoundedDeribitPublicRpc._safe_result_summary("public/get_time", now_ms)),
    )
    receipts: list[dict[str, object]] = []
    for sequence, (method, params, summary) in enumerate(zip(methods, params_list, summaries, strict=True), start=1):
        params_hash = hashlib.sha256(
            json.dumps(params, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        request_body = json.dumps(
            {"jsonrpc": "2.0", "id": sequence, "method": method, "params": params},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        request_hash = hashlib.sha256(request_body).hexdigest()
        response_hash = hashlib.sha256(f"response-{sequence}".encode()).hexdigest()
        request_time = datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
        receipt: dict[str, object] = {
            "sequence": sequence,
            "method": method,
            "http_method": "POST",
            "params": params,
            "params_sha256": params_hash,
            "request_url": f"https://www.deribit.com/api/v2/{method}",
            "requested_at_utc": request_time,
            "received_at_utc": request_time,
            "request_id": sequence,
            "request_id_type": "integer",
            "request_body_bytes": len(request_body),
            "request_body_sha256": request_hash,
            "response_id_json": str(sequence),
            "response_id_type": "integer",
            "response_jsonrpc": "2.0",
            "server_us_in": now_us + sequence * 1_000,
            "server_us_out": now_us + sequence * 1_000 + 100,
            "http_status": 200,
            "body_bytes": 100,
            "body_complete": True,
            "body_sha256": response_hash,
            "content_encoding": "identity",
            "content_type": "application/json",
            "redirect_followed": False,
            "retry_count": 0,
            "error_code": None,
            "rpc_error_code": None,
            "rpc_error_message": None,
            "response_summary_json": json.dumps(summary, sort_keys=True, separators=(",", ":")),
            "rejection_reason": None,
        }
        if sequence == 3:
            receipt["order_book_freshness_diagnostic"] = {
                "validation": "PASS",
                "reason_code": None,
                "accepted_freshness_threshold_ms": 2_000,
                "book_continuity": "UNPROVEN_SINGLE_REST_SNAPSHOT",
                "order_book_response_sha256": response_hash,
                "book_instrument_name": INSTRUMENT_NAME,
            }
        receipts.append(receipt)
    return tuple(receipts)


def test_paper_cycle_admits_only_the_four_bound_fresh_diagnostic_receipts() -> None:
    receipts = _prior_diagnostic_receipts()
    assert _validate_mission_007_diagnostic_receipts(receipts) == (4, 400)

    stale = [dict(item) for item in receipts]
    stale_diagnostic = dict(stale[2]["order_book_freshness_diagnostic"])
    stale_diagnostic["validation"] = "REJECTED"
    stale_diagnostic["reason_code"] = "BOOK_LAST_CHANGE_TOO_OLD"
    stale[2]["order_book_freshness_diagnostic"] = stale_diagnostic
    with pytest.raises(ValueError, match="did not prove a valid bounded snapshot"):
        _validate_mission_007_diagnostic_receipts(tuple(stale))

    uncorrelated = [dict(item) for item in receipts]
    uncorrelated[3]["response_id_json"] = "99"
    with pytest.raises(ValueError, match="incomplete or uncorrelated"):
        _validate_mission_007_diagnostic_receipts(tuple(uncorrelated))


class _RpcResponse:
    def __init__(self, body: bytes):
        self.body = body
        self.position = 0
        self.status = 200
        self.headers = {
            "Content-Type": "application/json",
            "Content-Encoding": "identity",
            "Content-Length": str(len(body)),
        }

    def getcode(self) -> int:
        return self.status

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            size = len(self.body) - self.position
        value = self.body[self.position : self.position + size]
        self.position += len(value)
        return value

    def close(self) -> None:
        return None


def test_mission_007_cycle_runs_after_four_receipts_and_remains_no_trade(tmp_path) -> None:
    cycle_root = tmp_path / "paper-cycle"
    now = datetime.now(UTC)
    expiry = datetime(now.year, now.month, now.day, 8, 0, tzinfo=UTC) + timedelta(days=3)
    instrument_name = f"ETH_USDC-{expiry.strftime('%d%b%y').upper()}-2420-C"
    row = {
        "instrument_name": instrument_name,
        "instrument_id": 725264,
        "kind": "option",
        "instrument_type": "linear",
        "base_currency": "ETH",
        "quote_currency": "USDC",
        "counter_currency": "USDC",
        "settlement_currency": "USDC",
        "price_index": "eth_usdc",
        "state": "open",
        "is_active": True,
        "option_type": "call",
        "strike": "2420",
        "expiration_timestamp": int(expiry.timestamp() * 1000),
        "contract_size": "1",
        "min_trade_amount": "0.1",
        "tick_size": "0.2",
        "tick_size_steps": [{"above_price": "50", "tick_size": "1"}],
        "taker_commission": "0.0003",
    }
    calls: list[dict[str, object]] = []

    def opener_factory(*_handlers):
        class Opener:
            def open(self, request, timeout: float):
                assert request.get_method() == "POST"
                assert 0 < timeout <= 30
                payload = json.loads(request.data.decode())
                calls.append(payload)
                method = payload["method"]
                if method == "public/get_instruments":
                    result: object = [row]
                elif method == "public/get_index_price":
                    result = {"index_price": "2286.46", "estimated_delivery_price": "2286.46"}
                elif method == "public/get_time":
                    result = int(datetime.now(UTC).timestamp() * 1000)
                elif method == "public/get_instrument":
                    assert (cycle_root / "candidate-freeze.json").exists()
                    result = row
                elif method == "public/get_order_book":
                    assert payload["params"]["instrument_name"] == instrument_name
                    assert (cycle_root / "candidate-freeze.json").exists()
                    result = {
                        "instrument_name": instrument_name,
                        "state": "open",
                        "timestamp": int(datetime.now(UTC).timestamp() * 1000),
                        "change_id": 12345,
                        "bids": [["3.0", "1"]],
                        "asks": [["3.8", "1"]],
                        "best_bid_price": "3.0",
                        "best_bid_amount": "1",
                        "best_ask_price": "3.8",
                        "best_ask_amount": "1",
                    }
                else:
                    raise AssertionError(f"unexpected endpoint {method}")
                server_now_us = int(datetime.now(UTC).timestamp() * 1_000_000)
                body = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": result,
                        "usIn": server_now_us,
                        "usOut": server_now_us + 100,
                    },
                    separators=(",", ":"),
                ).encode()
                return _RpcResponse(body)

        return Opener()

    prior = list(_prior_diagnostic_receipts())
    client = BoundedDeribitPublicRpc(
        timeout_seconds=10,
        capture_raw=False,
        prior_request_count=4,
        prior_response_body_bytes=400,
        authorization_expires_at_utc=MISSION_AUTHORIZATION_EXPIRIES_UTC[
            BOOK_FRESHNESS_007_MISSION_ID
        ],
        opener_factory=opener_factory,
        clock=lambda: datetime.now(UTC),
    )
    result = run_public_cycle(
        cycle_root,
        settings=EthUsdcPaperSettings(),
        owner_authorization_confirmed=True,
        prior_request_receipts=tuple(prior),
        mission_id=BOOK_FRESHNESS_007_MISSION_ID,
        authorization_expires_at_utc=MISSION_AUTHORIZATION_EXPIRIES_UTC[
            BOOK_FRESHNESS_007_MISSION_ID
        ],
        client=client,
        now_utc=now,
    )

    assert [payload["id"] for payload in calls] == list(range(5, 11))
    assert result["decision"] == "NO_TRADE"
    assert result["paper_fill_count"] == 0
    assert result["resource_usage"]["request_count"] == 10
    assert result["resource_usage"]["response_body_bytes"] == client.total_body_bytes
    snapshot_requests = result["market_snapshot"]["request_receipts"]
    assert len(snapshot_requests) == 10
    assert snapshot_requests[2]["order_book_freshness_diagnostic"]["validation"] == "PASS"
    assert result["private_api_calls"] == result["exchange_order_attempts"] == 0
