"""End-to-end offline integration tests for the precommitted recorder mode."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time as system_time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol

import pytest

import ov1.market.deribit.public_capture as public_capture
from ov1.market.data import RawCaptureRecord
from ov1.market.deribit.eth_usdc_options import (
    TEMPORAL_QUALITY_UNQUALIFIED,
    BoundedDeribitPublicRpc,
    EthUsdcPublicDataError,
    PublicRequestEvidence,
)
from ov1.market.deribit.eth_usdc_precommit import (
    FutureTickerEvidence,
    PrecommitSchedule,
    PrecommitSelectionError,
    future_ticker_evidence_from_result,
    select_precommitted_pair,
)
from ov1.market.storage import (
    CaptureSessionWriter,
    open_raw_capture_artifact,
    verify_raw_session_stream,
)

MISSION = "OV1_ETH_USDC_PRECOMMIT_SELECTOR_BOUNDED_RECORDER_INTEGRATION_001"
FULL_HORIZON_MISSION = "OV1_ETH_USDC_PRECOMMIT_SELECTOR_FULL_HORIZON_OBSERVATION_001"
DEC02_ADMISSION_MISSION = public_capture.PRECOMMIT_DEC02_ADMISSION_MISSION_ID
EXPIRY = datetime(2027, 1, 5, 8, 0, tzinfo=UTC)


class _FakeClock(Protocol):
    origin_ns: int

    def monotonic_ns(self) -> int: ...

    def monotonic(self) -> float: ...

    def perf_counter_ns(self) -> int: ...

    def advance_to(self, value_ns: int) -> None: ...


def _option_row(kind: str, strike: int, instrument_id: int) -> dict[str, object]:
    suffix = "C" if kind == "call" else "P"
    return {
        "instrument_name": f"ETH_USDC-05JAN27-{strike}-{suffix}",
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
        "option_type": kind,
        "strike": Decimal(str(strike)),
        "expiration_timestamp": int(EXPIRY.timestamp() * 1_000),
        "contract_size": Decimal("1"),
        "min_trade_amount": Decimal("0.1"),
        "tick_size": Decimal("0.2"),
        "tick_size_steps": [],
        "taker_commission": Decimal("0.0003"),
    }


def _future_row() -> dict[str, object]:
    return {
        "instrument_name": "ETH_USDC-05JAN27",
        "instrument_id": 10,
        "kind": "future",
        "instrument_type": "linear",
        "base_currency": "ETH",
        "quote_currency": "USDC",
        "settlement_currency": "USDC",
        "price_index": "eth_usdc",
        "state": "open",
        "is_active": True,
        "expiration_timestamp": int(EXPIRY.timestamp() * 1_000),
    }


def _frame(channel: str, data: dict[str, object]) -> str:
    return json.dumps(
        {"jsonrpc": "2.0", "method": "subscription", "params": {"channel": channel, "data": data}},
        separators=(",", ":"),
    )


def _fixture_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[_FakeClock, PrecommitSchedule, datetime]:
    class FakeClock:
        def __init__(self) -> None:
            self.origin_ns = system_time.monotonic_ns()
            self.value_ns = self.origin_ns

        def monotonic_ns(self) -> int:
            return self.value_ns

        def monotonic(self) -> float:
            return self.value_ns / 1_000_000_000

        def perf_counter_ns(self) -> int:
            return self.value_ns

        def advance_to(self, value_ns: int) -> None:
            if value_ns < self.value_ns:
                raise AssertionError("fixture monotonic time cannot run backwards")
            self.value_ns = value_ns

    clock = FakeClock()
    # The UTC schedule is deliberately future-dated; the fake monotonic mapping
    # accelerates the bounded session without claiming absolute clock accuracy.
    # Keep this synthetic authorization window valid as wall-clock time moves.
    t0 = (datetime.now(UTC) + timedelta(hours=3)).replace(
        minute=0, second=0, microsecond=0
    )
    t_select_ns = clock.origin_ns + 1_000_000_000
    schedule = PrecommitSchedule(t0, t_select_ns + 75 * 60 * 1_000_000_000)
    monkeypatch.setattr(
        public_capture,
        "time",
        SimpleNamespace(
            monotonic=clock.monotonic,
            monotonic_ns=clock.monotonic_ns,
            perf_counter_ns=clock.perf_counter_ns,
        ),
    )
    return clock, schedule, datetime.now(UTC)


def _install_resource_fixtures(monkeypatch: pytest.MonkeyPatch) -> None:
    import ov1.market.deribit.ov1_001_pilot as resources

    monkeypatch.setattr(
        public_capture,
        "shutil",
        SimpleNamespace(disk_usage=lambda _: SimpleNamespace(free=20 * 1024**3)),
    )
    monkeypatch.setattr(resources, "available_memory_bytes", lambda: 8 * 1024**3)
    monkeypatch.setattr(
        resources,
        "process_tree_resource_snapshot",
        lambda: {
            "tree_rss_bytes": 64 * 1024**2,
            "tree_cpu_seconds": 1.0,
            "available_ram_bytes": 8 * 1024**3,
        },
    )


def _fake_rpc(
    clock: _FakeClock,
    schedule: PrecommitSchedule,
    *,
    late_ticker: bool = False,
    timeout_ticker: bool = False,
    ticker_processing_delay_ns: int = 0,
    ticker_event_after_cutoff: bool = False,
):
    options = [
        _option_row("call", 2700, 1),
        _option_row("put", 2700, 2),
        _option_row("call", 2800, 3),
        _option_row("put", 2800, 4),
        _option_row("call", 2900, 5),
        _option_row("put", 2900, 6),
    ]
    future = _future_row()
    index = {"index_name": "eth_usdc", "index_price": Decimal("2600"), "estimated_delivery_price": Decimal("2600")}
    ticker = {
        "instrument_name": future["instrument_name"],
        "timestamp": int(
            (
                schedule.t_select_utc + timedelta(milliseconds=20)
                if ticker_event_after_cutoff
                else schedule.t_select_utc - timedelta(milliseconds=20)
            ).timestamp()
            * 1_000
        ),
        "best_bid_price": Decimal("2799"),
        "best_ask_price": Decimal("2801"),
    }

    class FakeRpc:
        prior_request_count = 0

        def __init__(self, **kwargs: object) -> None:
            assert kwargs["max_request_count"] == 8
            self.timeout_seconds = float(kwargs["timeout_seconds"])
            self.requests: list[PublicRequestEvidence] = []

        def post(self, method: str, params: dict[str, object], *, on_request_attempt):
            sequence = len(self.requests) + 1
            url = f"https://www.deribit.com/api/v2/{method}"
            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            on_request_attempt(sequence, url, now)
            if method == "public/get_index_price":
                result: object = index
            elif method == "public/get_instruments" and params.get("kind") == "option":
                result = options
            elif method == "public/get_instruments" and params.get("kind") == "future":
                result = [future]
            elif method == "public/ticker":
                if timeout_ticker:
                    raise TimeoutError("controlled future ticker timeout")
                if late_ticker:
                    clock.advance_to(schedule.t_select_monotonic_ns + 1)
                result = ticker
            elif method == "public/get_instrument":
                result = next(row for row in options if row["instrument_name"] == params["instrument_name"])
            else:
                raise AssertionError(f"unexpected public request {method}")
            body = json.dumps(
                {"jsonrpc": "2.0", "id": sequence, "result": result},
                default=str,
                separators=(",", ":"),
            ).encode()
            digest = hashlib.sha256(body).hexdigest()
            evidence = PublicRequestEvidence(
                sequence=sequence,
                method=method,
                params=params,
                request_url=url,
                requested_at_utc=now,
                received_at_utc=now,
                http_status=200,
                body_bytes=len(body),
                complete=True,
                body_sha256=digest,
                content_encoding="identity",
                content_type="application/json",
                request_id=sequence,
                response_id_json=str(sequence),
                response_jsonrpc="2.0",
                received_monotonic_ns=clock.monotonic_ns(),
            )
            self.requests.append(evidence)
            if method == "public/ticker" and ticker_processing_delay_ns:
                # The response was received at the recorded monotonic time;
                # only local callback processing is delayed.
                received_monotonic_ns = evidence.received_monotonic_ns
                if type(received_monotonic_ns) is not int:
                    raise AssertionError("fake ticker response must have a local receive time")
                clock.advance_to(
                    max(
                        received_monotonic_ns,
                        schedule.t_select_monotonic_ns + ticker_processing_delay_ns,
                    )
                )
            return SimpleNamespace(request=evidence, raw_body=body, result=result)

    return FakeRpc


def _fake_websocket(
    clock: _FakeClock,
    schedule: PrecommitSchedule,
    *,
    late_snapshots: bool = False,
    late_open: bool = False,
    bad_ack: bool = False,
    sequence_gap: bool = False,
    source_validation_only: bool = False,
    include_incrementals: bool = True,
    queue_introspection_unknown: bool = False,
    market_ticker_updates: int = 0,
    market_ticker_interval_ns: int = 180_000_000,
    ticker_frame_delay_seconds: float = 0.0,
):
    future_name = "ETH_USDC-05JAN27"
    call_name = "ETH_USDC-05JAN27-2800-C"
    put_name = "ETH_USDC-05JAN27-2800-P"

    class FakeWebSocket:
        def __init__(self, max_queue: int) -> None:
            self.sent: list[str] = []
            self.frames: list[tuple[int, str]] = []
            self.protocol_queue_high_water = max_queue
            self.recv_messages = SimpleNamespace(
                frames=(
                    object()
                    if queue_introspection_unknown
                    else SimpleNamespace(
                        qsize=lambda: min(
                            self.protocol_queue_high_water,
                            sum(
                                1
                                for at_ns, _ in self.frames
                                if at_ns <= clock.monotonic_ns()
                            ),
                        )
                    )
                )
            )

        async def __aenter__(self):
            if late_open:
                clock.advance_to(schedule.snapshot_deadline_monotonic_ns + 1)
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def send(self, payload: str) -> None:
            self.sent.append(payload)
            channels = tuple(json.loads(payload)["params"]["channels"])
            now_ns = clock.monotonic_ns()
            ack_ns = now_ns + 1_000_000
            ack_channels = list(reversed(channels))
            if bad_ack:
                ack_channels = ack_channels[:-1]
            self.frames.append(
                (ack_ns, json.dumps({"jsonrpc": "2.0", "id": 1, "result": ack_channels}))
            )
            snapshot_ns = (
                schedule.snapshot_deadline_monotonic_ns + 1
                if late_snapshots
                else now_ns + 2_000_000
            )
            snap_ts = int((schedule.t_select_utc + timedelta(milliseconds=10)).timestamp() * 1_000)
            for name, change_id in ((call_name, 100), (put_name, 200)):
                self.frames.append(
                    (
                        snapshot_ns,
                        _frame(
                            f"book.{name}.100ms",
                            {
                                "instrument_name": name,
                                "type": "snapshot",
                                "timestamp": snap_ts,
                                "change_id": change_id,
                                "bids": [["new", 10.0, 1.0]],
                                "asks": [["new", 10.2, 1.0]],
                            },
                        ),
                    )
                )

            for offset in range(market_ticker_updates):
                update_ns = snapshot_ns + 100_000_000 + offset * market_ticker_interval_ns
                update_ms = int(
                    (
                        schedule.t_select_utc
                        + timedelta(milliseconds=110 + offset * market_ticker_interval_ns / 1_000_000)
                    ).timestamp()
                    * 1_000
                )
                self.frames.append(
                    (
                        update_ns,
                        _frame(
                            f"ticker.{future_name}.100ms",
                            {
                                "instrument_name": future_name,
                                "timestamp": update_ms,
                                "best_bid_price": "2799",
                                "best_ask_price": "2801",
                            },
                        ),
                    )
                )

            if source_validation_only and not late_snapshots and include_incrementals:
                for offset, (name, change_id, prior_change_id) in enumerate(
                    ((call_name, 101, 100), (put_name, 201, 200)),
                    start=1,
                ):
                    if sequence_gap and name == call_name:
                        prior_change_id = 99
                    event_ns = snapshot_ns + offset * 1_000_000
                    event_ts = int(
                        (schedule.t_select_utc + timedelta(milliseconds=20 + offset)).timestamp()
                        * 1_000
                    )
                    self.frames.append(
                        (
                            event_ns,
                            _frame(
                                f"book.{name}.100ms",
                                {
                                    "instrument_name": name,
                                    "type": "change",
                                    "timestamp": event_ts,
                                    "change_id": change_id,
                                    "prev_change_id": prior_change_id,
                                    "bids": [["change", 10.0, 1.0]],
                                    "asks": [["change", 10.2, 1.0]],
                                },
                            ),
                        )
                    )
            elif not source_validation_only and not late_snapshots:
                minute_start = schedule.t0_utc - timedelta(minutes=60)
                for offset in range(61):
                    event_time = minute_start + timedelta(minutes=offset)
                    event_ns = schedule.t0_monotonic_ns - (60 - offset) * 60_000_000_000
                    if offset == 60:
                        event_ns = schedule.t0_monotonic_ns
                    self.frames.append(
                        (
                            event_ns,
                            _frame(
                                "deribit_price_index.eth_usdc",
                                {
                                    "index_name": "eth_usdc",
                                    "price": 2800.0,
                                    "timestamp": int(event_time.timestamp() * 1_000),
                                },
                            ),
                        )
                    )

                t0_book_ns = schedule.t0_monotonic_ns - 10_000_000
                t0_book_ms = int((schedule.t0_utc - timedelta(milliseconds=20)).timestamp() * 1_000)
                self.frames.extend(
                    [
                        (
                            t0_book_ns,
                            _frame(
                                f"book.{call_name}.100ms",
                                {
                                    "instrument_name": call_name,
                                    "type": "change",
                                    "timestamp": t0_book_ms,
                                    "change_id": 101,
                                    "prev_change_id": 99 if sequence_gap else 100,
                                    "bids": [["change", 10.0, 1.0]],
                                    "asks": [["new", 10.4, 1.0]],
                                },
                            ),
                        ),
                        (
                            t0_book_ns,
                            _frame(
                                f"book.{put_name}.100ms",
                                {
                                    "instrument_name": put_name,
                                    "type": "change",
                                    "timestamp": t0_book_ms,
                                    "change_id": 201,
                                    "prev_change_id": 200,
                                    "bids": [["change", 10.0, 1.0]],
                                    "asks": [["new", 10.4, 1.0]],
                                },
                            ),
                        ),
                        (
                            t0_book_ns,
                            _frame(
                                f"ticker.{future_name}.100ms",
                                {
                                    "instrument_name": future_name,
                                    "timestamp": t0_book_ms,
                                    "best_bid_price": "2799",
                                    "best_ask_price": "2801",
                                },
                            ),
                        ),
                    ]
                )
                end_ns = schedule.outcome_cutoff_monotonic_ns - 10_000_000
                end_ms = int((schedule.outcome_cutoff_utc - timedelta(milliseconds=20)).timestamp() * 1_000)
                self.frames.extend(
                    [
                        (
                            end_ns,
                            _frame(
                                f"book.{call_name}.100ms",
                                {
                                    "instrument_name": call_name,
                                    "type": "change",
                                    "timestamp": end_ms,
                                    "change_id": 102,
                                    "prev_change_id": 101,
                                    "bids": [["change", 10.0, 1.0]],
                                    "asks": [["new", 10.6, 1.0]],
                                },
                            ),
                        ),
                        (
                            end_ns,
                            _frame(
                                f"book.{put_name}.100ms",
                                {
                                    "instrument_name": put_name,
                                    "type": "change",
                                    "timestamp": end_ms,
                                    "change_id": 202,
                                    "prev_change_id": 201,
                                    "bids": [["change", 10.0, 1.0]],
                                    "asks": [["new", 10.6, 1.0]],
                                },
                            ),
                        ),
                    ]
                )
            self.frames.sort(key=lambda item: item[0])

        async def recv(self) -> str:
            if self.frames:
                at_ns, payload = self.frames.pop(0)
                if (
                    ticker_frame_delay_seconds > 0
                    and f"ticker.{future_name}.100ms" in payload
                ):
                    await asyncio.sleep(ticker_frame_delay_seconds)
                clock.advance_to(at_ns)
                return payload
            if source_validation_only:
                clock.advance_to(clock.origin_ns + 600 * 1_000_000_000)
                raise TimeoutError
            clock.advance_to(schedule.outcome_cutoff_monotonic_ns)
            raise TimeoutError

    sockets: list[FakeWebSocket] = []

    def connect(*_: object, **kwargs: object) -> FakeWebSocket:
        max_queue = kwargs.get("max_queue", 32)
        socket = FakeWebSocket(max_queue if type(max_queue) is int else 32)
        sockets.append(socket)
        return socket

    return connect, sockets


def _capture_full_horizon_fixture(
    tmp_path: Path,
    clock: _FakeClock,
    schedule: PrecommitSchedule,
    started: datetime,
    connect,
    *,
    mission_id: str = MISSION,
    duration_seconds: int = 14_400,
):
    async def advance_sleep(seconds: float) -> None:
        clock.advance_to(clock.monotonic_ns() + int(seconds * 1_000_000_000))

    return public_capture.capture_public_eth_usdc_recorder_session_sync(
        mission_id=mission_id,
        authorization_mission_id=mission_id,
        output_root=tmp_path,
        duration_seconds=duration_seconds,
        approved_at_utc=started - timedelta(minutes=1),
        authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
        approval_reference="fixture:precommit-integration-test",
        _rpc_client_factory=_fake_rpc(clock, schedule),
        _websocket_connect=connect,
        precommit_schedule=schedule,
        _precommit_sleep=advance_sleep,
    )


def _inject_slow_websocket_writer(
    monkeypatch: pytest.MonkeyPatch, delay_seconds: float
) -> None:
    append_market_message = CaptureSessionWriter.append_market_message

    def append_with_delay(self, *args: object, **kwargs: object):
        if kwargs.get("transport") == "websocket":
            system_time.sleep(delay_seconds)
        return append_market_message(self, *args, **kwargs)

    monkeypatch.setattr(CaptureSessionWriter, "append_market_message", append_with_delay)


def test_fake_transport_precommit_recorder_freezes_pair_and_stops_at_fixed_horizon(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, schedule, started = _fixture_clock(monkeypatch)
    _install_resource_fixtures(monkeypatch)
    connect, sockets = _fake_websocket(clock, schedule)

    async def advance_sleep(seconds: float) -> None:
        clock.advance_to(clock.monotonic_ns() + int(seconds * 1_000_000_000))

    outcome = public_capture.capture_public_eth_usdc_recorder_session_sync(
        mission_id=MISSION,
        authorization_mission_id=MISSION,
        output_root=tmp_path,
        duration_seconds=14_400,
        approved_at_utc=started - timedelta(minutes=1),
        authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
        approval_reference="fixture:precommit-integration-test",
        _rpc_client_factory=_fake_rpc(clock, schedule),
        _websocket_connect=connect,
        precommit_schedule=schedule,
        _precommit_sleep=advance_sleep,
    )

    assert outcome.status == "PRECOMMIT_RESEARCH_READINESS_COMPLETE"
    assert outcome.stop_reason == "PRECOMMIT_FIXED_ENDPOINT_REACHED"
    assert outcome.public_request_attempts == 6
    assert outcome.websocket_connections == 1
    assert outcome.reconnect_attempts == 0
    assert len(sockets) == 1
    assert len(sockets[0].sent) == 1
    request = json.loads(sockets[0].sent[0])
    channels = tuple(request["params"]["channels"])
    assert len(channels) == len(set(channels)) == 6
    assert outcome.selected_instruments == ("ETH_USDC-05JAN27-2800-C", "ETH_USDC-05JAN27-2800-P")

    integrity = verify_raw_session_stream(outcome.session_directory)
    assert integrity.gap_count == 0
    selected = json.loads((outcome.session_directory / "selected-instruments.json").read_text())
    assert selected["selection_rule"] == "ETH_USDC_PRECOMMITTED_FORWARD_PAIR_V2_OFFLINE"
    frozen_selection = selected["precommit_selection"]
    assert frozen_selection["matching_future_name"] == "ETH_USDC-05JAN27"
    assert frozen_selection["forward_payload_sha256"]
    assert frozen_selection["selection_asof_monotonic_ns"] == schedule.t_select_monotonic_ns
    assert frozen_selection["selection_started_at_monotonic_ns"] == schedule.t_select_monotonic_ns
    assert frozen_selection["selection_scheduling_lateness_ns"] == 0
    assert selected["precommit_index_preroll_started_monotonic_ns"] is None
    assessments = [
        json.loads(line)
        for line in (outcome.session_directory / "precommit-assessments.jsonl").read_text().splitlines()
    ]
    assert [row["stage"] for row in assessments] == ["T0", "T0_PLUS_60M"]
    assert assessments[0]["index_preroll_point_count"] == 61
    assert isinstance(assessments[0]["index_preroll_started_monotonic_ns"], int)
    subscription_records = []
    for artifact in integrity.capture_manifest.raw_artifacts:
        with open_raw_capture_artifact(outcome.session_directory / artifact.file_name) as stream:
            for line in stream:
                record = RawCaptureRecord.model_validate_json(line)
                if record.lifecycle_kind == "SUBSCRIPTION_REQUESTED":
                    subscription_records.append(json.loads(record.raw_payload_text)["details"])
    assert len(subscription_records) == 1
    assert (
        subscription_records[0]["precommit_index_preroll_started_monotonic_ns"]
        == assessments[0]["index_preroll_started_monotonic_ns"]
    )
    assert (
        subscription_records[0]["precommit_index_preroll_started_monotonic_ns"]
        <= subscription_records[0]["precommit_snapshot_deadline_monotonic_ns"]
    )
    assert assessments[0]["assessment"]["strict_research_admitted"] is False
    assert assessments[0]["assessment"]["trading_actionable"] is False
    assert assessments[0]["assessment"]["absolute_clock_bound"] == "UNKNOWN"
    for row in assessments:
        assessment = row["assessment"]
        assert assessment["strict_research_admitted"] is False
        assert assessment["trading_actionable"] is False
        assert assessment["absolute_clock_bound"] == "UNKNOWN"
        assert assessment["temporal_quality"] == TEMPORAL_QUALITY_UNQUALIFIED
        assert "CLOCK_DRIFT_BOUND_UNKNOWN" in assessment["reasons"]
        assert "EVENT_AGE_UNVERIFIED" in assessment["reasons"]
    diagnostics = json.loads((outcome.session_directory / "diagnostics-report.json").read_text())
    assert diagnostics["accounting"]["starting_cash_usdc"] == "100"
    assert diagnostics["accounting"]["final_cash_usdc"] == "100"
    assert diagnostics["accounting"]["aggregate_risk_usdc"] == "0"
    assert diagnostics["accounting"]["strategy_evaluations"] == 0


@pytest.mark.parametrize(
    ("ticker_updates", "interval_ns", "receive_delay", "writer_delay"),
    [
        pytest.param(15, 180_000_000, 0.18, 0.02, id="sustained-5-6hz"),
        pytest.param(25, 0, 0.0, 0.01, id="25-frame-burst"),
    ],
)
def test_bounded_receive_pipeline_handles_sustained_and_burst_traffic_with_slow_writer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ticker_updates: int,
    interval_ns: int,
    receive_delay: float,
    writer_delay: float,
) -> None:
    clock, schedule, started = _fixture_clock(monkeypatch)
    _install_resource_fixtures(monkeypatch)
    _inject_slow_websocket_writer(monkeypatch, writer_delay)
    connect, _ = _fake_websocket(
        clock,
        schedule,
        market_ticker_updates=ticker_updates,
        market_ticker_interval_ns=interval_ns,
        ticker_frame_delay_seconds=receive_delay,
    )

    outcome = _capture_full_horizon_fixture(
        tmp_path, clock, schedule, started, connect
    )

    assert outcome.status == "PRECOMMIT_RESEARCH_READINESS_COMPLETE"
    assert outcome.stop_reason == "PRECOMMIT_FIXED_ENDPOINT_REACHED"
    raw = verify_raw_session_stream(outcome.session_directory)
    assert raw.gap_count == 0
    report = json.loads(
        (outcome.session_directory / "diagnostics-report.json").read_text()
    )
    resources = report["resources"]
    assert resources["maximum_receive_queue_depth"] <= 32
    assert resources["receive_queue_bound"] == 32
    assert resources["peak_process_tree_rss_bytes"] < resources["process_rss_limit_bytes"]
    assert resources["raw_capture_bytes"] < resources["raw_archive_limit_bytes"]
    assert report["diagnostics"]["streaming_raw_verification"] == "PASS"
    assert report["accounting"]["orders"] == 0
    assert report["accounting"]["paper_fills"] == 0

    assessment = json.loads(
        (outcome.session_directory / "precommit-assessments.jsonl")
        .read_text()
        .splitlines()[0]
    )
    assert assessment["index_preroll_point_count"] == 61
    assert assessment["assessment"]["strict_research_admitted"] is False
    assert assessment["assessment"]["trading_actionable"] is False

    book_events: dict[str, list[dict[str, object]]] = defaultdict(list)
    for artifact in raw.capture_manifest.raw_artifacts:
        with open_raw_capture_artifact(
            outcome.session_directory / artifact.file_name
        ) as stream:
            for line in stream:
                record = RawCaptureRecord.model_validate_json(line)
                if (
                    record.record_type == "market_data"
                    and record.channel_or_method.startswith("book.")
                ):
                    payload = json.loads(record.raw_payload_text)
                    data = payload["params"]["data"]
                    book_events[data["instrument_name"]].append(data)
    assert set(book_events) == set(outcome.selected_instruments)
    for events in book_events.values():
        assert events[0]["type"] == "snapshot"
        previous_change_id = events[0]["change_id"]
        for event in events[1:]:
            assert event["type"] == "change"
            assert event["prev_change_id"] == previous_change_id
            assert event["change_id"] > previous_change_id
            previous_change_id = event["change_id"]


def test_receive_queue_saturation_seals_partial_capture_and_records_backlog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, schedule, started = _fixture_clock(monkeypatch)
    _install_resource_fixtures(monkeypatch)
    connect, _ = _fake_websocket(
        clock,
        schedule,
        market_ticker_updates=40,
        market_ticker_interval_ns=0,
    )

    outcome = _capture_full_horizon_fixture(
        tmp_path, clock, schedule, started, connect
    )

    assert outcome.status == "DATA_RECORDER_PILOT_PARTIAL"
    assert outcome.stop_reason == "RESOURCE_SAFETY"
    assert outcome.error == "WEBSOCKET_RECEIVE_QUEUE_LIMIT"
    raw = verify_raw_session_stream(outcome.session_directory)
    assert raw.gap_count == 0
    report = json.loads(
        (outcome.session_directory / "diagnostics-report.json").read_text()
    )
    resources = report["resources"]
    assert resources["receive_queue_depth_at_stop"] == 32
    assert resources["unprocessed_receive_frames_at_stop"] == 32
    assert report["integrity"]["raw_capture"] == "PASS"
    assert report["accounting"]["orders"] == 0
    assert report["accounting"]["paper_fills"] == 0
    assert (outcome.session_directory / "capture-manifest.json").is_file()

    stopped = None
    for artifact in raw.capture_manifest.raw_artifacts:
        with open_raw_capture_artifact(
            outcome.session_directory / artifact.file_name
        ) as stream:
            for line in stream:
                record = RawCaptureRecord.model_validate_json(line)
                if record.lifecycle_kind == "CAPTURE_STOPPED":
                    stopped = json.loads(record.raw_payload_text)["details"]
                    break
    assert stopped is not None
    assert stopped["receive_queue_bound"] == 32
    assert stopped["unprocessed_receive_frames_at_stop"] == 32
    assert len(stopped["pending_received_frame_sha256"]) == 64


def test_late_future_ticker_abstains_before_websocket_and_never_reselects(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, schedule, started = _fixture_clock(monkeypatch)
    _install_resource_fixtures(monkeypatch)
    connect, sockets = _fake_websocket(clock, schedule)

    async def unused_sleep(seconds: float) -> None:
        clock.advance_to(clock.monotonic_ns() + int(seconds * 1_000_000_000))

    outcome = public_capture.capture_public_eth_usdc_recorder_session_sync(
        mission_id=MISSION,
        authorization_mission_id=MISSION,
        output_root=tmp_path,
        duration_seconds=14_400,
        approved_at_utc=started - timedelta(minutes=1),
        authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
        approval_reference="fixture:late-forward-test",
        _rpc_client_factory=_fake_rpc(clock, schedule, late_ticker=True),
        _websocket_connect=connect,
        precommit_schedule=schedule,
        _precommit_sleep=unused_sleep,
    )

    assert outcome.status == "DATA_RECORDER_PILOT_FAIL"
    assert outcome.websocket_connections == 0
    assert outcome.public_request_attempts == 4
    assert "FORWARD_RECEIVED_AFTER_SELECTION" in (outcome.error or "")
    diagnostics = json.loads((outcome.session_directory / "diagnostics-report.json").read_text())
    assert diagnostics["accounting"]["final_cash_usdc"] == "100"
    assert diagnostics["accounting"]["aggregate_risk_usdc"] == "0"
    assert not sockets


@pytest.mark.parametrize("processing_delay_ns", [1, 1_000_000, 1_000_000_000])
def test_callback_processing_lateness_uses_timely_frozen_inputs(
    processing_delay_ns: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, schedule, started = _fixture_clock(monkeypatch)
    _install_resource_fixtures(monkeypatch)
    connect, sockets = _fake_websocket(clock, schedule)

    async def advance_sleep(seconds: float) -> None:
        clock.advance_to(clock.monotonic_ns() + int(seconds * 1_000_000_000))

    outcome = public_capture.capture_public_eth_usdc_recorder_session_sync(
        mission_id=MISSION,
        authorization_mission_id=MISSION,
        output_root=tmp_path,
        duration_seconds=14_400,
        approved_at_utc=started - timedelta(minutes=1),
        authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
        approval_reference="fixture:delayed-cutoff-reproduction",
        _rpc_client_factory=_fake_rpc(
            clock, schedule, ticker_processing_delay_ns=processing_delay_ns
        ),
        _websocket_connect=connect,
        precommit_schedule=schedule,
        _precommit_sleep=advance_sleep,
    )

    assert outcome.status == "PRECOMMIT_RESEARCH_READINESS_COMPLETE"
    assert outcome.websocket_connections == 1
    assert outcome.public_request_attempts == 6
    assert len(sockets) == 1
    selected = json.loads((outcome.session_directory / "selected-instruments.json").read_text())
    selection = selected["precommit_selection"]
    assert selection["selection_asof_monotonic_ns"] == schedule.t_select_monotonic_ns
    assert selection["selection_asof_utc"] == schedule.t_select_utc.isoformat(
        timespec="microseconds"
    ).replace("+00:00", "Z")
    assert selection["selection_started_at_monotonic_ns"] == (
        schedule.t_select_monotonic_ns + processing_delay_ns
    )
    assert selection["selection_scheduling_lateness_ns"] == processing_delay_ns
    assert selection["forward_received_monotonic_ns"] <= schedule.t_select_monotonic_ns
    assert selection["forward_payload_sha256"]
    assert selection["forward_event_timestamp_ms"] <= int(schedule.t_select_utc.timestamp() * 1_000)
    assert selection["call"]["instrument_name"] == "ETH_USDC-05JAN27-2800-C"
    assert selection["put"]["instrument_name"] == "ETH_USDC-05JAN27-2800-P"
    assert selection["selection_started_at_utc"].endswith("Z")
    assert selection["temporal_quality"] == TEMPORAL_QUALITY_UNQUALIFIED
    assert selection["absolute_clock_bound"] == "UNKNOWN"
    assert selection["actionability"] == "ACTIONABILITY_BLOCKED"
    assert selected["precommit_selection_cutoff_monotonic_ns"] == schedule.t_select_monotonic_ns
    assert selected["precommit_selection_started_at_monotonic_ns"] == (
        schedule.t_select_monotonic_ns + processing_delay_ns
    )
    assert selected["strategy_actionability"] == "PARKED"
    diagnostics = json.loads((outcome.session_directory / "diagnostics-report.json").read_text())
    assert diagnostics["accounting"]["starting_cash_usdc"] == "100"
    assert diagnostics["accounting"]["final_cash_usdc"] == "100"
    assert diagnostics["accounting"]["aggregate_risk_usdc"] == "0"
    assert diagnostics["accounting"]["strategy_evaluations"] == 0


@pytest.mark.parametrize("wakeup_lateness_ns", [1, 1_000_000, 1_000_000_000])
def test_async_sleep_overshoot_preserves_cutoff_and_records_lateness(
    wakeup_lateness_ns: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, schedule, started = _fixture_clock(monkeypatch)
    _install_resource_fixtures(monkeypatch)
    connect, sockets = _fake_websocket(clock, schedule)

    async def overshooting_sleep(seconds: float) -> None:
        clock.advance_to(
            clock.monotonic_ns() + int(seconds * 1_000_000_000) + wakeup_lateness_ns
        )

    outcome = public_capture.capture_public_eth_usdc_recorder_session_sync(
        mission_id=MISSION,
        authorization_mission_id=MISSION,
        output_root=tmp_path,
        duration_seconds=14_400,
        approved_at_utc=started - timedelta(minutes=1),
        authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
        approval_reference="fixture:async-cutoff-equality-reproduction",
        _rpc_client_factory=_fake_rpc(clock, schedule),
        _websocket_connect=connect,
        precommit_schedule=schedule,
        _precommit_sleep=overshooting_sleep,
    )

    # A wakeup after the exact cutoff is permitted when the frozen source inputs
    # remain timely and the existing priming deadline is still available.
    assert outcome.status == "PRECOMMIT_RESEARCH_READINESS_COMPLETE"
    assert outcome.websocket_connections == 1
    assert outcome.public_request_attempts == 6
    assert len(sockets) == 1
    selected = json.loads((outcome.session_directory / "selected-instruments.json").read_text())
    selection = selected["precommit_selection"]
    assert selection["selection_asof_monotonic_ns"] == schedule.t_select_monotonic_ns
    assert selection["selection_started_at_monotonic_ns"] == (
        schedule.t_select_monotonic_ns + wakeup_lateness_ns
    )
    assert selection["selection_scheduling_lateness_ns"] == wakeup_lateness_ns


def test_source_event_after_t_select_is_rejected_even_when_received_before_cutoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, schedule, started = _fixture_clock(monkeypatch)
    _install_resource_fixtures(monkeypatch)
    connect, sockets = _fake_websocket(clock, schedule)

    async def advance_sleep(seconds: float) -> None:
        clock.advance_to(clock.monotonic_ns() + int(seconds * 1_000_000_000))

    outcome = public_capture.capture_public_eth_usdc_recorder_session_sync(
        mission_id=MISSION,
        authorization_mission_id=MISSION,
        output_root=tmp_path,
        duration_seconds=14_400,
        approved_at_utc=started - timedelta(minutes=1),
        authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
        approval_reference="fixture:post-cutoff-source-event",
        _rpc_client_factory=_fake_rpc(clock, schedule, ticker_event_after_cutoff=True),
        _websocket_connect=connect,
        precommit_schedule=schedule,
        _precommit_sleep=advance_sleep,
    )

    assert outcome.status == "DATA_RECORDER_PILOT_FAIL"
    assert "FORWARD_EVENT_AFTER_SELECTION" in (outcome.error or "")
    assert outcome.public_request_attempts == 4
    assert outcome.websocket_connections == 0
    assert not sockets


def test_scheduler_late_beyond_priming_deadline_abstains_without_subscription(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, schedule, started = _fixture_clock(monkeypatch)
    _install_resource_fixtures(monkeypatch)
    connect, sockets = _fake_websocket(clock, schedule)
    lateness_ns = schedule.snapshot_deadline_monotonic_ns - schedule.t_select_monotonic_ns + 1

    async def advance_sleep(seconds: float) -> None:
        clock.advance_to(clock.monotonic_ns() + int(seconds * 1_000_000_000))

    outcome = public_capture.capture_public_eth_usdc_recorder_session_sync(
        mission_id=MISSION,
        authorization_mission_id=MISSION,
        output_root=tmp_path,
        duration_seconds=14_400,
        approved_at_utc=started - timedelta(minutes=1),
        authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
        approval_reference="fixture:missed-snapshot-priming-deadline",
        _rpc_client_factory=_fake_rpc(
            clock, schedule, ticker_processing_delay_ns=lateness_ns
        ),
        _websocket_connect=connect,
        precommit_schedule=schedule,
        _precommit_sleep=advance_sleep,
    )

    assert outcome.status == "DATA_RECORDER_PILOT_FAIL"
    assert "SELECTION_PRIMING_DEADLINE_MISSED" in (outcome.error or "")
    assert outcome.public_request_attempts == 4
    assert outcome.websocket_connections == 0
    assert not sockets
    diagnostics = json.loads((outcome.session_directory / "diagnostics-report.json").read_text())
    assert diagnostics["accounting"]["final_cash_usdc"] == "100"
    assert diagnostics["accounting"]["aggregate_risk_usdc"] == "0"


def test_unknown_future_quality_fails_closed_at_fixed_cutoff() -> None:
    clock = type("FakeClock", (), {"origin_ns": system_time.monotonic_ns()})()
    t0 = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
    t_select_ns = clock.origin_ns + 1_000_000_000
    schedule = PrecommitSchedule(t0, t_select_ns + 75 * 60 * 1_000_000_000)
    options = (
        _option_row("call", 2800, 1),
        _option_row("put", 2800, 2),
    )
    future = _future_row()
    ticker = FutureTickerEvidence(
        instrument_name=str(future["instrument_name"]),
        best_bid=Decimal("2799"),
        best_ask=Decimal("2801"),
        venue_timestamp_ms=int(
            (schedule.t_select_utc - timedelta(milliseconds=1)).timestamp() * 1_000
        ),
        received_monotonic_ns=schedule.t_select_monotonic_ns,
        source_payload_sha256="a" * 64,
        temporal_quality="UNKNOWN",
    )

    with pytest.raises(PrecommitSelectionError, match="FORWARD_QUALITY_UNKNOWN"):
        select_precommitted_pair(
            options,
            [future],
            ticker,
            schedule,
            option_catalog_sha256="b" * 64,
            future_catalog_sha256="c" * 64,
            option_catalog_complete=True,
            future_catalog_complete=True,
            option_catalog_available_monotonic_ns=schedule.t_select_monotonic_ns,
            future_catalog_available_monotonic_ns=schedule.t_select_monotonic_ns,
            selection_asof_monotonic_ns=schedule.t_select_monotonic_ns,
            selection_started_at_utc=schedule.t_select_utc,
            selection_started_at_monotonic_ns=schedule.t_select_monotonic_ns,
        )


def test_future_ticker_timeout_is_receipted_without_retry_or_websocket(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, schedule, started = _fixture_clock(monkeypatch)
    _install_resource_fixtures(monkeypatch)
    connect, sockets = _fake_websocket(clock, schedule)

    async def advance_sleep(seconds: float) -> None:
        clock.advance_to(clock.monotonic_ns() + int(seconds * 1_000_000_000))

    outcome = public_capture.capture_public_eth_usdc_recorder_session_sync(
        mission_id=MISSION,
        authorization_mission_id=MISSION,
        output_root=tmp_path,
        duration_seconds=14_400,
        approved_at_utc=started - timedelta(minutes=1),
        authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
        approval_reference="fixture:future-ticker-timeout-test",
        _rpc_client_factory=_fake_rpc(clock, schedule, timeout_ticker=True),
        _websocket_connect=connect,
        precommit_schedule=schedule,
        _precommit_sleep=advance_sleep,
    )

    assert outcome.status == "DATA_RECORDER_PILOT_PARTIAL"
    assert outcome.websocket_connections == 0
    receipts = [
        json.loads(line)
        for line in (outcome.session_directory / "public-request-receipts.jsonl").read_text().splitlines()
    ]
    assert [row["method"] for row in receipts] == [
        "public/get_index_price",
        "public/get_instruments",
        "public/get_instruments",
        "public/ticker",
    ]
    assert receipts[-1]["retry_count"] == 0
    assert "controlled future ticker timeout" in receipts[-1]["failure"]
    assert not sockets
    assert verify_raw_session_stream(outcome.session_directory).gap_count == 0


def test_late_snapshot_abstains_and_does_not_extend_or_reconnect(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, schedule, started = _fixture_clock(monkeypatch)
    _install_resource_fixtures(monkeypatch)
    connect, sockets = _fake_websocket(clock, schedule, late_snapshots=True)

    async def advance_sleep(seconds: float) -> None:
        clock.advance_to(clock.monotonic_ns() + int(seconds * 1_000_000_000))

    outcome = public_capture.capture_public_eth_usdc_recorder_session_sync(
        mission_id=MISSION,
        authorization_mission_id=MISSION,
        output_root=tmp_path,
        duration_seconds=14_400,
        approved_at_utc=started - timedelta(minutes=1),
        authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
        approval_reference="fixture:late-snapshot-test",
        _rpc_client_factory=_fake_rpc(clock, schedule),
        _websocket_connect=connect,
        precommit_schedule=schedule,
        _precommit_sleep=advance_sleep,
    )

    assert outcome.status == "PRECOMMIT_RESEARCH_READINESS_ABSTAINED"
    assert outcome.stop_reason == "PRECOMMIT_PRIMING_DEADLINE_MISSED"
    assert outcome.websocket_connections == 1
    assert outcome.reconnect_attempts == 0
    assert len(sockets) == 1
    diagnostics = json.loads((outcome.session_directory / "diagnostics-report.json").read_text())
    assert diagnostics["accounting"]["strategy_evaluations"] == 0
    assert diagnostics["accounting"]["orders"] == 0


def test_late_websocket_open_abstains_without_fabricating_subscription_request(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, schedule, started = _fixture_clock(monkeypatch)
    _install_resource_fixtures(monkeypatch)
    connect, sockets = _fake_websocket(clock, schedule, late_open=True)

    async def advance_sleep(seconds: float) -> None:
        clock.advance_to(clock.monotonic_ns() + int(seconds * 1_000_000_000))

    outcome = public_capture.capture_public_eth_usdc_recorder_session_sync(
        mission_id=MISSION,
        authorization_mission_id=MISSION,
        output_root=tmp_path,
        duration_seconds=14_400,
        approved_at_utc=started - timedelta(minutes=1),
        authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
        approval_reference="fixture:late-websocket-open-test",
        _rpc_client_factory=_fake_rpc(clock, schedule),
        _websocket_connect=connect,
        precommit_schedule=schedule,
        _precommit_sleep=advance_sleep,
    )

    assert outcome.status == "PRECOMMIT_RESEARCH_READINESS_ABSTAINED"
    assert outcome.stop_reason == "PRECOMMIT_PRIMING_DEADLINE_MISSED"
    assert outcome.public_request_attempts == 6
    assert outcome.websocket_connections == 1
    assert len(sockets) == 1 and sockets[0].sent == []
    final_receipt = json.loads((outcome.session_directory / "final-receipt.json").read_text())
    assert final_receipt["subscription_requests"] == 0
    integrity = verify_raw_session_stream(outcome.session_directory)
    raw_records = []
    for artifact in integrity.capture_manifest.raw_artifacts:
        with open_raw_capture_artifact(outcome.session_directory / artifact.file_name) as stream:
            raw_records.extend(RawCaptureRecord.model_validate_json(line) for line in stream)
    assert not any(
        record.lifecycle_kind == "PUBLIC_REQUEST_SENT"
        and record.channel_or_method == "public/subscribe"
        for record in raw_records
    )
    missed = [record for record in raw_records if record.lifecycle_kind == "PRECOMMIT_PRIMING_DEADLINE_MISSED"]
    assert len(missed) == 1
    details = json.loads(missed[0].raw_payload_text)["details"]
    assert details["subscription_send_attempt_monotonic_ns"] > details["snapshot_deadline_monotonic_ns"]
    assert details["subscription_sent"] is False


@pytest.mark.parametrize("fault", ["ack", "sequence"])
def test_bad_ack_or_sequence_gap_fails_closed_without_reconnect(
    tmp_path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    clock, schedule, started = _fixture_clock(monkeypatch)
    _install_resource_fixtures(monkeypatch)
    connect, sockets = _fake_websocket(
        clock,
        schedule,
        bad_ack=fault == "ack",
        sequence_gap=fault == "sequence",
    )

    async def advance_sleep(seconds: float) -> None:
        clock.advance_to(clock.monotonic_ns() + int(seconds * 1_000_000_000))

    outcome = public_capture.capture_public_eth_usdc_recorder_session_sync(
        mission_id=MISSION,
        authorization_mission_id=MISSION,
        output_root=tmp_path,
        duration_seconds=14_400,
        approved_at_utc=started - timedelta(minutes=1),
        authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
        approval_reference=f"fixture:{fault}-failure-test",
        _rpc_client_factory=_fake_rpc(clock, schedule),
        _websocket_connect=connect,
        precommit_schedule=schedule,
        _precommit_sleep=advance_sleep,
    )

    assert outcome.status == "DATA_RECORDER_PILOT_FAIL"
    assert outcome.stop_reason == "PUBLIC_CONTRACT"
    assert outcome.public_request_attempts == 6
    assert outcome.websocket_connections == 1
    assert outcome.reconnect_attempts == 0
    assert len(sockets) == 1
    diagnostics = json.loads((outcome.session_directory / "diagnostics-report.json").read_text())
    assert diagnostics["accounting"]["final_cash_usdc"] == "100"
    assert diagnostics["accounting"]["aggregate_risk_usdc"] == "0"
    assert diagnostics["accounting"]["strategy_evaluations"] == 0


def test_future_ticker_schema_and_provenance_fail_closed() -> None:
    params = {"instrument_name": "ETH_USDC-05JAN27"}
    valid = {
        "instrument_name": "ETH_USDC-05JAN27",
        "timestamp": int(datetime(2026, 11, 11, 10, 0, tzinfo=UTC).timestamp() * 1_000),
        "best_bid_price": Decimal("2799"),
        "best_ask_price": Decimal("2801"),
    }
    BoundedDeribitPublicRpc._validate_params("public/ticker", params)
    BoundedDeribitPublicRpc._validate_result("public/ticker", params, valid)
    with pytest.raises(ValueError, match="exact dated ETH_USDC future"):
        BoundedDeribitPublicRpc._validate_params(
            "public/ticker", {"instrument_name": "ETH_USDC-05JAN27-2800-C"}
        )
    for invalid in (
        {**valid, "best_bid_price": None},
        {**valid, "best_bid_price": Decimal("2802")},
        {**valid, "instrument_name": "ETH_USDC-06JAN27"},
    ):
        with pytest.raises(EthUsdcPublicDataError):
            BoundedDeribitPublicRpc._validate_result("public/ticker", params, invalid)

    metadata = _future_row()
    expiry = EXPIRY
    with pytest.raises(PrecommitSelectionError, match="FUTURE_TICKER_IDENTITY_MISMATCH"):
        future_ticker_evidence_from_result(
            {**valid, "instrument_name": "ETH_USDC-06JAN27"},
            future_metadata=metadata,
            expected_expiry_utc=expiry,
            received_monotonic_ns=10,
            source_payload_sha256="a" * 64,
        )


def _run_fake_source_validation(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    bad_ack: bool = False,
    sequence_gap: bool = False,
    include_incrementals: bool = True,
):
    clock, schedule, started = _fixture_clock(monkeypatch)
    _install_resource_fixtures(monkeypatch)
    connect, sockets = _fake_websocket(
        clock,
        schedule,
        bad_ack=bad_ack,
        sequence_gap=sequence_gap,
        source_validation_only=True,
        include_incrementals=include_incrementals,
    )

    async def advance_sleep(seconds: float) -> None:
        clock.advance_to(clock.monotonic_ns() + int(seconds * 1_000_000_000))

    outcome = public_capture.capture_public_eth_usdc_recorder_session_sync(
        mission_id=MISSION,
        authorization_mission_id=MISSION,
        output_root=tmp_path,
        duration_seconds=600,
        approved_at_utc=started - timedelta(minutes=1),
        authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
        approval_reference="fixture:precommit-source-validation-test",
        _rpc_client_factory=_fake_rpc(clock, schedule),
        _websocket_connect=connect,
        precommit_schedule=schedule,
        source_validation_only=True,
        _precommit_sleep=advance_sleep,
    )
    return outcome, sockets, schedule


def test_source_validation_only_verifies_pair_ack_snapshots_and_sequences(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, sockets, schedule = _run_fake_source_validation(tmp_path, monkeypatch)

    assert outcome.status == "PRECOMMIT_SOURCE_VALIDATION_ONLY_COMPLETE"
    assert outcome.stop_reason == "SOURCE_VALIDATION_COMPLETE"
    assert outcome.public_request_attempts == 6
    assert outcome.websocket_connections == 1
    assert outcome.reconnect_attempts == 0
    assert len(sockets) == 1 and len(sockets[0].sent) == 1
    channels = json.loads(sockets[0].sent[0])["params"]["channels"]
    assert len(channels) == len(set(channels)) == 6
    selected = json.loads((outcome.session_directory / "selected-instruments.json").read_text())
    assert selected["precommit_selection"]["matching_future_name"] == "ETH_USDC-05JAN27"
    assert selected["precommit_selection"]["forward_payload_sha256"]
    assert selected["precommit_selection"]["selection_forward_mid"] == "2800"
    report = json.loads((outcome.session_directory / "diagnostics-report.json").read_text())
    assert report["source_validation_result"].startswith("PASS_")
    assert report["research_observation_complete"] is False
    assert report["t0_or_fixed_horizon_assessed"] is False
    assert report["network"]["public_rest_request_attempts"] <= 8
    assert report["network"]["websocket_reconnect_attempts"] == 0
    assert report["accounting"]["starting_cash_usdc"] == "100"
    assert report["accounting"]["final_cash_usdc"] == "100"
    assert report["accounting"]["aggregate_risk_usdc"] == "0"
    assert report["strategy_evaluations"] == report["paper_orders"] == report["fills"] == 0
    assert report["resources"]["raw_archive_limit_bytes"] == 32 * 1024 * 1024
    assert outcome.raw_archive_bytes <= 32 * 1024 * 1024
    assert schedule.t0_utc.minute == schedule.t0_utc.second == 0
    assert verify_raw_session_stream(outcome.session_directory).gap_count == 0


def test_source_validation_only_stops_incomplete_without_both_leg_updates(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, sockets, _ = _run_fake_source_validation(
        tmp_path, monkeypatch, include_incrementals=False
    )

    assert outcome.status == "PRECOMMIT_SOURCE_VALIDATION_ONLY_INCOMPLETE"
    assert outcome.stop_reason == "DURATION_ELAPSED"
    assert outcome.websocket_connections == 1
    assert outcome.reconnect_attempts == 0
    report = json.loads((outcome.session_directory / "diagnostics-report.json").read_text())
    assert report["source_validation_result"] == "INCOMPLETE_OR_FAILED_CLOSED"
    assert report["network"]["accepted_book_events"] == 2
    assert report["accounting"]["final_cash_usdc"] == "100"
    assert report["accounting"]["aggregate_risk_usdc"] == "0"
    assert len(sockets) == 1 and len(sockets[0].sent) == 1


@pytest.mark.parametrize("fault", ["ack", "sequence"])
def test_source_validation_only_rejects_ack_or_sequence_failure_without_reconnect(
    tmp_path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    outcome, sockets, _ = _run_fake_source_validation(
        tmp_path,
        monkeypatch,
        bad_ack=fault == "ack",
        sequence_gap=fault == "sequence",
    )
    assert outcome.status == "DATA_RECORDER_PILOT_FAIL"
    assert outcome.stop_reason == "PUBLIC_CONTRACT"
    assert outcome.websocket_connections == 1
    assert outcome.reconnect_attempts == 0
    report = json.loads((outcome.session_directory / "diagnostics-report.json").read_text())
    assert report["strategy_evaluations"] == report["paper_orders"] == report["fills"] == 0
    assert report["accounting"]["final_cash_usdc"] == "100"
    assert report["accounting"]["aggregate_risk_usdc"] == "0"
    assert len(sockets) == 1


def test_source_validation_only_duration_cap_rejects_before_output_or_transport(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, schedule, started = _fixture_clock(monkeypatch)
    _install_resource_fixtures(monkeypatch)
    connect, sockets = _fake_websocket(clock, schedule, source_validation_only=True)
    with pytest.raises(ValueError, match="capped at 600 seconds"):
        public_capture.capture_public_eth_usdc_recorder_session_sync(
            mission_id=MISSION,
            authorization_mission_id=MISSION,
            output_root=tmp_path,
            duration_seconds=601,
            approved_at_utc=started - timedelta(minutes=1),
            authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
            approval_reference="fixture:source-validation-duration-limit-test",
            _rpc_client_factory=_fake_rpc(clock, schedule),
            _websocket_connect=connect,
            precommit_schedule=schedule,
            source_validation_only=True,
        )
    assert not sockets
    assert list(tmp_path.iterdir()) == []


def test_production_source_validation_is_bound_to_authorized_mission_and_t0(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, schedule, started = _fixture_clock(monkeypatch)
    with pytest.raises(ValueError, match="authorized mission identity and frozen T0"):
        public_capture.capture_public_eth_usdc_recorder_session_sync(
            mission_id=MISSION,
            authorization_mission_id=MISSION,
            output_root=tmp_path,
            duration_seconds=600,
            approved_at_utc=started - timedelta(minutes=1),
            authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
            approval_reference="fixture:wrong-production-mission",
            precommit_schedule=schedule,
            source_validation_only=True,
        )
    assert list(tmp_path.iterdir()) == []


def test_production_source_validation_allows_only_frozen_mission_t0_pairs() -> None:
    schedule_001 = PrecommitSchedule(
        datetime(2026, 11, 11, 20, 0, tzinfo=UTC),
        20_000_000_000_000,
    )
    schedule_002 = PrecommitSchedule(
        datetime(2026, 11, 12, 8, 0, tzinfo=UTC),
        30_000_000_000_000,
    )

    public_capture._require_authorized_precommit_source_validation_schedule(
        "OV1_ETH_USDC_PRECOMMIT_SELECTOR_PUBLIC_SOURCE_VALIDATION_001", schedule_001
    )
    public_capture._require_authorized_precommit_source_validation_schedule(
        "OV1_ETH_USDC_PRECOMMIT_SELECTOR_PUBLIC_SOURCE_VALIDATION_002", schedule_002
    )

    with pytest.raises(ValueError, match="authorized mission identity and frozen T0"):
        public_capture._require_authorized_precommit_source_validation_schedule(
            "OV1_ETH_USDC_PRECOMMIT_SELECTOR_PUBLIC_SOURCE_VALIDATION_002", schedule_001
        )
    with pytest.raises(ValueError, match="authorized mission identity and frozen T0"):
        public_capture._require_authorized_precommit_source_validation_schedule(
            "OV1_ETH_USDC_PRECOMMIT_SELECTOR_PUBLIC_SOURCE_VALIDATION_003", schedule_002
        )


def test_production_full_horizon_precommit_gate_is_opt_in_and_frozen() -> None:
    frozen_schedule = PrecommitSchedule(
        datetime(2026, 11, 14, 8, 0, tzinfo=UTC),
        40_000_000_000_000,
    )
    public_capture._validate_precommit_recorder_mode(
        FULL_HORIZON_MISSION,
        frozen_schedule,
        source_validation_only=False,
        fixture_transport_mode=False,
    )

    # Existing ordinary recorder and source-validation modes keep their gates.
    public_capture._validate_precommit_recorder_mode(
        FULL_HORIZON_MISSION,
        None,
        source_validation_only=False,
        fixture_transport_mode=False,
    )
    public_capture._validate_precommit_recorder_mode(
        "OV1_ETH_USDC_PRECOMMIT_SELECTOR_PUBLIC_SOURCE_VALIDATION_002",
        PrecommitSchedule(datetime(2026, 11, 12, 8, 0, tzinfo=UTC), 30_000_000_000_000),
        source_validation_only=True,
        fixture_transport_mode=False,
    )

    with pytest.raises(ValueError, match="authorized mission identity and frozen T0"):
        public_capture._validate_precommit_recorder_mode(
            "OV1_ETH_USDC_PRECOMMIT_SELECTOR_FULL_HORIZON_OBSERVATION_002",
            frozen_schedule,
            source_validation_only=False,
            fixture_transport_mode=False,
        )
    with pytest.raises(ValueError, match="authorized mission identity and frozen T0"):
        public_capture._validate_precommit_recorder_mode(
            FULL_HORIZON_MISSION,
            PrecommitSchedule(datetime(2026, 11, 14, 9, 0, tzinfo=UTC), 44_000_000_000_000),
            source_validation_only=False,
            fixture_transport_mode=False,
        )
    with pytest.raises(ValueError, match="authorized mission identity and frozen T0"):
        public_capture._validate_precommit_recorder_mode(
            FULL_HORIZON_MISSION,
            frozen_schedule,
            source_validation_only=True,
            fixture_transport_mode=False,
        )


def _dec02_fixture_schedule(schedule: PrecommitSchedule) -> PrecommitSchedule:
    return PrecommitSchedule(
        datetime(2026, 12, 2, 12, 0, tzinfo=UTC),
        schedule.t0_monotonic_ns,
    )


def test_dec02_profile_is_date_bound_and_keeps_nov14_t0_frozen() -> None:
    dec02_schedule = PrecommitSchedule(
        datetime(2026, 12, 2, 12, 0, tzinfo=UTC),
        50_000_000_000_000,
    )
    public_capture._validate_precommit_recorder_mode(
        DEC02_ADMISSION_MISSION,
        dec02_schedule,
        source_validation_only=False,
        fixture_transport_mode=False,
    )
    with pytest.raises(ValueError, match="requires a separately authorized frozen schedule"):
        public_capture._validate_precommit_recorder_mode(
            DEC02_ADMISSION_MISSION,
            None,
            source_validation_only=False,
            fixture_transport_mode=False,
        )

    with pytest.raises(ValueError, match="separately authorized UTC whole-hour T0"):
        public_capture._validate_precommit_recorder_mode(
            DEC02_ADMISSION_MISSION,
            PrecommitSchedule(datetime(2026, 12, 3, 12, 0, tzinfo=UTC), 50_000_000_000_000),
            source_validation_only=False,
            fixture_transport_mode=False,
        )
    with pytest.raises(ValueError, match="authorized mission identity"):
        public_capture._validate_precommit_recorder_mode(
            "OV1_ETH_USDC_PRECOMMIT_SELECTOR_DEC02_FULL_HORIZON_OBSERVATION_002",
            dec02_schedule,
            source_validation_only=False,
            fixture_transport_mode=False,
        )

    assert public_capture.PRECOMMIT_FULL_HORIZON_T0_BY_MISSION[
        FULL_HORIZON_MISSION
    ] == datetime(2026, 11, 14, 8, 0, tzinfo=UTC)


def test_dec02_profile_runs_with_fixture_transport_and_frozen_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, provisional_schedule, started = _fixture_clock(monkeypatch)
    schedule = _dec02_fixture_schedule(provisional_schedule)
    _install_resource_fixtures(monkeypatch)
    connect, sockets = _fake_websocket(clock, schedule)

    outcome = _capture_full_horizon_fixture(
        tmp_path,
        clock,
        schedule,
        started,
        connect,
        mission_id=DEC02_ADMISSION_MISSION,
        duration_seconds=public_capture.ETH_RECORDER_PRECOMMIT_MAX_DURATION_SECONDS,
    )

    assert outcome.status == "PRECOMMIT_RESEARCH_READINESS_COMPLETE"
    assert outcome.elapsed_seconds <= public_capture.ETH_RECORDER_PRECOMMIT_MAX_DURATION_SECONDS
    assert len(sockets) == 1
    assert outcome.websocket_connections == 1
    assert outcome.reconnect_attempts == 0
    assert public_capture.ETH_RECORDER_PRECOMMIT_MAX_INBOUND_FRAMES == 64_000
    assert public_capture.ETH_RECORDER_PRECOMMIT_MAX_WEBSOCKET_ATTEMPTS == 1
    assert public_capture.ETH_RECORDER_PRECOMMIT_MAX_DURATION_SECONDS == 150 * 60

    preregistration = json.loads(
        (outcome.session_directory / "pilot-preregistration.json").read_text()
    )
    assert preregistration["authorization_mode"] == "TEST_FIXTURE_ONLY"
    limits = preregistration["resource_limits"]
    assert limits["public_rest_requests"] == 8
    assert limits["websocket_connection_attempts"] == 1
    assert limits["websocket_initial_plus_reconnects"] == 1
    assert limits["reconnects"] == 0
    assert limits["inbound_websocket_frames"] == 64_000
    assert limits["wall_time_seconds"] == 150 * 60
    assert limits["raw_archive_bytes"] == 256 * 1024 * 1024
    assert limits["process_tree_rss_bytes"] == 512 * 1024 * 1024
    assert limits["channels"] == 6
    report = json.loads(
        (outcome.session_directory / "diagnostics-report.json").read_text()
    )
    resources = report["resources"]
    assert resources["receive_queue_bound"] == 32
    assert resources["maximum_receive_queue_depth"] <= 32
    assert resources["raw_archive_limit_bytes"] == 256 * 1024 * 1024
    assert resources["process_rss_limit_bytes"] == 512 * 1024 * 1024
    assert report["network"]["websocket_frame_limit"] == 64_000


def test_dec02_wall_time_limit_rejects_before_output_or_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, provisional_schedule, started = _fixture_clock(monkeypatch)
    schedule = _dec02_fixture_schedule(provisional_schedule)
    connect, sockets = _fake_websocket(clock, schedule)

    with pytest.raises(ValueError, match="wall-time limit is 150 minutes"):
        public_capture.capture_public_eth_usdc_recorder_session_sync(
            mission_id=DEC02_ADMISSION_MISSION,
            authorization_mission_id=DEC02_ADMISSION_MISSION,
            output_root=tmp_path,
            duration_seconds=public_capture.ETH_RECORDER_PRECOMMIT_MAX_DURATION_SECONDS + 1,
            approved_at_utc=started - timedelta(minutes=1),
            authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
            approval_reference="fixture:duration-limit-test",
            _rpc_client_factory=_fake_rpc(clock, schedule),
            _websocket_connect=connect,
            precommit_schedule=schedule,
        )

    assert list(tmp_path.iterdir()) == []
    assert sockets == []


def test_dec02_inbound_frame_limit_stops_at_exact_cap_and_seals_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, provisional_schedule, started = _fixture_clock(monkeypatch)
    schedule = _dec02_fixture_schedule(provisional_schedule)
    _install_resource_fixtures(monkeypatch)
    monkeypatch.setattr(public_capture, "ETH_RECORDER_PRECOMMIT_MAX_INBOUND_FRAMES", 8)
    connect, sockets = _fake_websocket(clock, schedule)

    outcome = _capture_full_horizon_fixture(
        tmp_path,
        clock,
        schedule,
        started,
        connect,
        mission_id=DEC02_ADMISSION_MISSION,
        duration_seconds=public_capture.ETH_RECORDER_PRECOMMIT_MAX_DURATION_SECONDS,
    )

    assert outcome.status == "DATA_RECORDER_PILOT_PARTIAL"
    assert outcome.stop_reason == "RESOURCE_SAFETY"
    assert outcome.error == "WEBSOCKET_INBOUND_FRAME_LIMIT"
    assert outcome.websocket_connections == 1
    assert outcome.reconnect_attempts == 0
    assert len(sockets) == 1
    report = json.loads(
        (outcome.session_directory / "diagnostics-report.json").read_text()
    )
    assert report["network"]["websocket_frames_received"] == 8
    assert report["network"]["websocket_frame_limit"] == 8
    assert report["accounting"]["orders"] == 0
    assert report["accounting"]["paper_fills"] == 0
    assert verify_raw_session_stream(outcome.session_directory).gap_count == 0


def test_dec02_unknown_queue_depth_stops_before_subscription(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, provisional_schedule, started = _fixture_clock(monkeypatch)
    schedule = _dec02_fixture_schedule(provisional_schedule)
    _install_resource_fixtures(monkeypatch)
    connect, sockets = _fake_websocket(
        clock,
        schedule,
        queue_introspection_unknown=True,
    )

    outcome = _capture_full_horizon_fixture(
        tmp_path,
        clock,
        schedule,
        started,
        connect,
        mission_id=DEC02_ADMISSION_MISSION,
        duration_seconds=public_capture.ETH_RECORDER_PRECOMMIT_MAX_DURATION_SECONDS,
    )

    assert outcome.status == "DATA_RECORDER_PILOT_PARTIAL"
    assert outcome.stop_reason == "RESOURCE_SAFETY"
    assert outcome.error == "WEBSOCKET_RECEIVE_QUEUE_DEPTH_UNKNOWN"
    assert outcome.websocket_connections == 1
    assert outcome.reconnect_attempts == 0
    assert len(sockets) == 1
    assert sockets[0].sent == []
    report = json.loads(
        (outcome.session_directory / "diagnostics-report.json").read_text()
    )
    assert report["network"]["websocket_frames_received"] == 0
    assert report["resources"]["receive_queue_depth_state_at_stop"] == "UNKNOWN"
    assert report["accounting"]["orders"] == 0
    assert report["accounting"]["paper_fills"] == 0
    assert verify_raw_session_stream(outcome.session_directory).gap_count == 0


def test_dec02_connection_failure_consumes_the_single_websocket_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, provisional_schedule, started = _fixture_clock(monkeypatch)
    schedule = _dec02_fixture_schedule(provisional_schedule)
    _install_resource_fixtures(monkeypatch)
    connection_attempts: list[str] = []

    def fail_connect(*_args: object, **_kwargs: object) -> object:
        connection_attempts.append("attempt")
        raise OSError("synthetic connection refusal")

    outcome = _capture_full_horizon_fixture(
        tmp_path,
        clock,
        schedule,
        started,
        fail_connect,
        mission_id=DEC02_ADMISSION_MISSION,
        duration_seconds=public_capture.ETH_RECORDER_PRECOMMIT_MAX_DURATION_SECONDS,
    )

    assert outcome.status == "DATA_RECORDER_PILOT_PARTIAL"
    assert outcome.stop_reason == "PRECOMMIT_CONNECTION_GAP"
    assert outcome.reconnect_attempts == 0
    assert connection_attempts == ["attempt"]
    report = json.loads(
        (outcome.session_directory / "diagnostics-report.json").read_text()
    )
    assert report["network"]["websocket_connections_opened"] == 0
    assert report["network"]["websocket_reconnect_attempts"] == 0
    assert report["accounting"]["orders"] == 0
    assert report["accounting"]["paper_fills"] == 0
    assert verify_raw_session_stream(outcome.session_directory).gap_count == 1


def test_dec02_production_path_requires_one_shot_approval_reference_before_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clock, provisional_schedule, started = _fixture_clock(monkeypatch)
    schedule = _dec02_fixture_schedule(provisional_schedule)

    with pytest.raises(ValueError, match="production recorder capture requires an approval-message reference"):
        public_capture.capture_public_eth_usdc_recorder_session_sync(
            mission_id=DEC02_ADMISSION_MISSION,
            authorization_mission_id=DEC02_ADMISSION_MISSION,
            output_root=tmp_path,
            duration_seconds=public_capture.ETH_RECORDER_PRECOMMIT_MAX_DURATION_SECONDS,
            approved_at_utc=started - timedelta(minutes=1),
            authorization_expires_at_utc=schedule.outcome_cutoff_utc + timedelta(hours=1),
            precommit_schedule=schedule,
        )

    assert list(tmp_path.iterdir()) == []
