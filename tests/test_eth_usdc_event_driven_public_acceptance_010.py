from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import tools.ov1_eth_usdc_options_book_stream_008 as capture_module
import tools.ov1_eth_usdc_real_expiry_pair_013 as settlement_module
from ov1.accounting.paper_ledger import PaperJournal
from ov1.execution.eth_usdc_options_paper import EthUsdcPaperSettings
from ov1.market.deribit.eth_usdc_delivery_prices import EthUsdcHttpGetResponse
from ov1.market.deribit.eth_usdc_options import (
    ETH_USDC_EVENT_DRIVEN_PAPER_MISSION_IDS,
    ETH_USDC_OBSERVATION_ONLY_RUNTIME_MISSION_ID,
    ETH_USDC_PAPER_EVIDENCE_MISSION_IDS,
    ETH_USDC_STREAM_PAPER_MISSION_IDS,
    EthUsdcInstrument,
    FrozenEthUsdcCandidate,
    freeze_candidate,
)
from tools.ov1_eth_usdc_event_driven_public_acceptance_010 import (
    MISSION_010_ID,
    main,
)
from tools.ov1_eth_usdc_options_book_stream_008 import (
    MISSION_001_ID,
    run_prospective_causal_capture_001,
)
from tools.ov1_eth_usdc_real_expiry_pair_013 import run_prospective_causal_settlement


def _instrument_row(expiration: datetime) -> dict[str, object]:
    name = f"ETH_USDC-{expiration.strftime('%d%b%y').upper()}-105-C"
    return {
        "instrument_name": name,
        "instrument_id": 910010,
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
        "strike": "105",
        "expiration_timestamp": int(expiration.timestamp() * 1000),
        "contract_size": "1",
        "min_trade_amount": "0.1",
        "tick_size": "0.1",
        "tick_size_steps": [],
        "taker_commission": "0.0003",
    }


class _RpcResponse:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.position = 0
        self.headers = {
            "Content-Type": "application/json",
            "Content-Encoding": "identity",
            "Content-Length": str(len(body)),
        }

    def getcode(self) -> int:
        return 200

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            size = len(self.body) - self.position
        chunk = self.body[self.position : self.position + size]
        self.position += len(chunk)
        return chunk

    def close(self) -> None:
        return None


class _FixtureDeribit:
    def __init__(self, output_dir: Path, row: dict[str, object]) -> None:
        self.output_dir = output_dir
        self.row = row
        self.requests: list[dict[str, object]] = []

    def opener_factory(self, *_handlers):
        outer = self

        class _Opener:
            def open(self, request, timeout: float):
                assert request.get_method() == "POST"
                assert 0 < timeout <= 30
                assert urlsplit(request.full_url).netloc == "www.deribit.com"
                payload = json.loads(request.data.decode("utf-8"))
                assert payload["jsonrpc"] == "2.0"
                assert payload["id"] == len(outer.requests) + 1
                method = payload["method"]
                params = payload["params"]
                outer.requests.append(payload)
                if method == "public/get_instruments":
                    assert params == {"currency": "USDC", "kind": "option", "expired": False}
                    result: object = [outer.row]
                elif method == "public/get_index_price":
                    assert params == {"index_name": "eth_usdc"}
                    result = {"index_price": "100", "estimated_delivery_price": "100"}
                elif method == "public/get_time":
                    assert params == {}
                    result = int(datetime.now(UTC).timestamp() * 1000)
                elif method == "public/get_instrument":
                    assert params == {"instrument_name": outer.row["instrument_name"]}
                    assert (outer.output_dir / "candidate-freeze.json").is_file()
                    frozen = json.loads(
                        (outer.output_dir / "candidate-freeze.json").read_text(encoding="utf-8")
                    )
                    assert frozen["option_price_inspected_before_freeze"] is False
                    result = outer.row
                else:
                    raise AssertionError(f"unexpected RPC method: {method}")
                server_us = int(datetime.now(UTC).timestamp() * 1_000_000)
                body = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": result,
                        "usIn": server_us,
                        "usOut": server_us + 100,
                    },
                    separators=(",", ":"),
                ).encode("utf-8")
                return _RpcResponse(body)

        return _Opener()


class _FixtureSocket:
    def __init__(self, instrument_name: str) -> None:
        self.instrument_name = instrument_name
        self.sent: list[str] = []
        self.received = 0
        self.request_id: int | None = None
        self.channel = f"book.{instrument_name}.100ms"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def send(self, payload: str) -> None:
        self.sent.append(payload)
        subscription = json.loads(payload)
        assert subscription["method"] == "public/subscribe"
        assert subscription["params"] == {"channels": [self.channel]}
        self.request_id = subscription["id"]

    async def recv(self) -> bytes:
        if self.received == 0:
            assert self.request_id is not None
            value = {
                "jsonrpc": "2.0",
                "id": self.request_id,
                "result": [self.channel],
            }
        elif self.received in (1, 2):
            snapshot = self.received == 1
            timestamp = int(datetime.now(UTC).timestamp() * 1000)
            data: dict[str, object] = {
                "instrument_name": self.instrument_name,
                "type": "snapshot" if snapshot else "change",
                "timestamp": timestamp,
                "change_id": 100 if snapshot else 101,
                "bids": [["new", 10, 1]] if snapshot else [["change", 10, 1.1]],
                "asks": [["new", 12, 1]] if snapshot else [["change", 12, 1.1]],
            }
            if not snapshot:
                data["prev_change_id"] = 100
            value = {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {"channel": self.channel, "data": data},
            }
        else:
            raise AssertionError("fixture stream should stop after the first durable decision")
        self.received += 1
        return json.dumps(value, separators=(",", ":")).encode("utf-8")


class _ObservationOnlyFixtureSocket(_FixtureSocket):
    async def recv(self) -> bytes:
        if self.received >= 3:
            raise asyncio.TimeoutError
        return await super().recv()


class _Mission001FixtureDeribit:
    def __init__(self, row: dict[str, object]) -> None:
        self.row = row
        self.requests: list[dict[str, object]] = []

    def opener_factory(self, *_handlers):
        outer = self

        class _Opener:
            def open(self, request, timeout: float):
                assert request.get_method() == "POST"
                assert 0 < timeout <= 30
                assert urlsplit(request.full_url).netloc == "www.deribit.com"
                payload = json.loads(request.data.decode("utf-8"))
                assert payload["jsonrpc"] == "2.0"
                assert payload["id"] == len(outer.requests) + 1
                method = payload["method"]
                params = payload["params"]
                outer.requests.append(payload)
                if method == "public/get_instruments":
                    assert params == {"currency": "USDC", "kind": "option", "expired": False}
                    result: object = [outer.row]
                elif method == "public/get_index_price":
                    assert params == {"index_name": "eth_usdc"}
                    result = {"index_price": 100, "estimated_delivery_price": 100}
                elif method == "public/get_time":
                    assert params == {}
                    server_time = datetime.now(UTC)
                    result = int(server_time.timestamp() * 1000)
                elif method == "public/get_instrument":
                    assert params == {"instrument_name": outer.row["instrument_name"]}
                    result = outer.row
                else:
                    raise AssertionError(f"unexpected RPC method: {method}")
                envelope_time = datetime.now(UTC)
                server_us = int(envelope_time.timestamp() * 1_000_000)
                body = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": result,
                        "usIn": server_us,
                        "usOut": server_us + 100,
                    },
                    separators=(",", ":"),
                ).encode("utf-8")
                return _RpcResponse(body)

        return _Opener()


class _Mission001FixtureSocket:
    def __init__(self, instrument_name: str) -> None:
        self.instrument_name = instrument_name
        self.book_channel = f"book.{instrument_name}.100ms"
        self.channels = [self.book_channel, "deribit_price_index.eth_usdc"]
        self.sent: list[str] = []
        self.received = 0
        self.request_id: int | None = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def send(self, payload: str) -> None:
        self.sent.append(payload)
        subscription = json.loads(payload)
        assert subscription["method"] == "public/subscribe"
        assert subscription["params"] == {"channels": self.channels}
        self.request_id = subscription["id"]

    async def recv(self) -> bytes:
        if self.received == 0:
            assert self.request_id is not None
            value = {"jsonrpc": "2.0", "id": self.request_id, "result": self.channels}
        elif self.received in (1, 3):
            snapshot = self.received == 1
            timestamp = int(datetime.now(UTC).timestamp() * 1000)
            data: dict[str, object] = {
                "instrument_name": self.instrument_name,
                "type": "snapshot" if snapshot else "change",
                "timestamp": timestamp,
                "change_id": 100 if snapshot else 101,
                "bids": [["new", 10, 1]] if snapshot else [["change", 10, 1.1]],
                "asks": [["new", 12, 1]] if snapshot else [["change", 12, 1.1]],
            }
            if not snapshot:
                data["prev_change_id"] = 100
            value = {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {"channel": self.book_channel, "data": data},
            }
        elif self.received == 2:
            timestamp = int((datetime.now(UTC) - timedelta(milliseconds=1_000)).timestamp() * 1000)
            value = {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {
                    "channel": "deribit_price_index.eth_usdc",
                    "data": {"index_name": "eth_usdc", "index_price": 100, "timestamp": timestamp},
                },
            }
        else:
            raise AssertionError("fixture stream should stop after the first durable decision")
        self.received += 1
        return json.dumps(value, separators=(",", ":")).encode("utf-8")


class _Mission001FixtureDeliveryClient:
    def __init__(self, expiry: datetime) -> None:
        self.expiry = expiry
        self.calls = 0

    def get(self, request, *, timeout_seconds: float, max_response_bytes: int):
        self.calls += 1
        assert self.calls == 1
        assert request.method == "GET"
        query = parse_qs(urlsplit(request.url).query)
        assert query == {"index_name": ["eth_usdc"], "offset": ["0"], "count": ["10"]}
        assert timeout_seconds <= 30
        assert max_response_bytes <= 1024 * 1024
        started = self.expiry + timedelta(seconds=1)
        completed = started + timedelta(milliseconds=20)
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "result": {
                    "data": [{"date": self.expiry.date().isoformat(), "delivery_price": 120}],
                    "records_total": 1,
                },
            },
            separators=(",", ":"),
        ).encode("utf-8")
        return EthUsdcHttpGetResponse(
            200,
            body,
            (("content-type", "application/json"),),
            started,
            completed,
        )


@pytest.mark.skipif(
    datetime.now(UTC) >= capture_module.AUTHORIZATION_EXPIRES_AT_UTC,
    reason="historical Mission 010 authorization expired; do not renew it for this fixture",
)
def test_actual_mission_010_entrypoint_completes_offline_event_to_journal_path(
    tmp_path: Path, capsys
) -> None:
    expiration = (datetime.now(UTC) + timedelta(days=2)).replace(
        hour=8, minute=0, second=0, microsecond=0
    )
    row = _instrument_row(expiration)
    output_dir = tmp_path / "mission-010"
    deribit = _FixtureDeribit(output_dir, row)
    socket = _FixtureSocket(str(row["instrument_name"]))
    websocket_sessions: list[str] = []

    def websocket_connect(url: str, **_kwargs):
        websocket_sessions.append(url)
        return socket

    exit_code = main(
        [
            "--output-dir",
            str(output_dir),
            "--confirm-owner-authorized-event-driven-public-acceptance-010",
            "--run-one-public-websocket-session",
        ],
        settings=EthUsdcPaperSettings(),
        public_rpc_opener_factory=deribit.opener_factory,
        websocket_connect=websocket_connect,
    )
    stdout = json.loads(capsys.readouterr().out.strip())
    closeout = json.loads((output_dir / "mission-closeout.json").read_text(encoding="utf-8"))
    freeze = json.loads((output_dir / "candidate-freeze.json").read_text(encoding="utf-8"))
    transcript = json.loads(
        (output_dir / "websocket-stream-transcript.json").read_text(encoding="utf-8")
    )
    event_rows = [
        json.loads(line)
        for line in (output_dir / "stream-event-evaluations.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    recovered_journal = PaperJournal.read_only_snapshot(output_dir / "paper-journal.sqlite3")
    receipts = json.loads((output_dir / "rest-request-receipts.json").read_text(encoding="utf-8"))
    report_text = (output_dir / "report.md").read_text(encoding="utf-8")

    assert exit_code == 0
    assert stdout["mission_id"] == MISSION_010_ID
    assert closeout["mission_id"] == MISSION_010_ID
    assert closeout["disposition"] == "OPTIONS_PUBLIC_CYCLE_VERIFIED"
    assert closeout["gates"]["WS_SNAPSHOT_VERIFIED"] is True
    assert closeout["gates"]["WS_CONTINUITY_VERIFIED"] is True
    assert closeout["gates"]["EVENT_DRIVEN_GATE_VERIFIED"] is True
    assert closeout["gates"]["OPTIONS_PUBLIC_CYCLE_VERIFIED"] is True
    assert closeout["gates"]["PAPER_ENGINE_READY"] is False
    assert closeout["gates"]["STRATEGY_PAPER_READY"] is False
    assert closeout["gates"]["ALPHA_VALIDATED"] is False
    assert freeze["mission_id"] == MISSION_010_ID
    assert freeze["option_price_inspected_before_freeze"] is False
    assert freeze["instrument"]["instrument_name"] == row["instrument_name"]
    assert [request["method"] for request in deribit.requests] == [
        "public/get_instruments",
        "public/get_index_price",
        "public/get_time",
        "public/get_instrument",
        "public/get_time",
        "public/get_time",
    ]
    assert deribit.requests[0]["params"] == {"currency": "USDC", "kind": "option", "expired": False}
    assert len(receipts["requests"]) == 6
    assert all(
        receipt["body_complete"] and receipt["body_sha256"] for receipt in receipts["requests"]
    )
    assert receipts["aggregate_response_body_bytes"] == closeout["rest_response_body_bytes"]
    assert len(websocket_sessions) == 1
    assert socket.sent and json.loads(socket.sent[0])["params"]["channels"] == [
        f"book.{row['instrument_name']}.100ms"
    ]
    assert transcript["subscription_acknowledged"] is True
    assert transcript["incremental_update_count"] == 1
    assert transcript["received_message_count"] == 3
    assert transcript["stop_reason"] == "EVENT_HANDLER_STOP:PAPER_DECISION_DURABLE"
    assert [event["frame_kind"] for event in event_rows] == ["book_snapshot", "book_change"]
    assert event_rows[-1]["sequence_continuity_status"] == "CONTIGUOUS"
    assert event_rows[-1]["evaluation_status"] == "PAPER_DECISION_DURABLE"
    assert event_rows[-1]["paper_decision"]["decision"] == "NO_TRADE"
    assert Decimal(str(event_rows[-1]["event_processing_utc_elapsed_ms"])) >= 0
    assert Decimal(str(event_rows[-1]["event_processing_latency_ms"])) >= 0
    assert Decimal(str(event_rows[-1]["event_processing_clock_discrepancy_ms"])) >= 0
    assert Decimal(str(event_rows[-1]["event_age_with_uncertainty_ms"])) <= Decimal("2000")
    assert closeout["paper_evaluation"]["decision"] == "NO_TRADE"
    assert closeout["paper_evaluation"]["normal_signal"] is False
    assert closeout["paper_evaluation"]["engineering_probe"] == "DISABLED"
    assert closeout["paper_evaluation"]["private_api_attempts"] == 0
    assert closeout["paper_evaluation"]["exchange_order_attempts"] == 0
    assert (
        closeout["economic_diagnostic"]["stressed_entry_risk_load_usdc"]
        == closeout["paper_evaluation"]["risk"]["risk_load_usdc"]
    )
    assert (
        closeout["economic_diagnostic"]["risk_budget_headroom_usdc"]
        == closeout["paper_evaluation"]["risk"]["risk_headroom_usdc"]
    )
    assert closeout["paper_account"]["cash_usdc"] == "100"
    assert closeout["paper_account"]["position_quantity_eth"] == "0"
    assert closeout["paper_account"]["realized_pnl_usdc"] == "0"
    assert closeout["paper_account"]["unrealized_pnl_usdc"] == "0"
    assert recovered_journal.status == "AVAILABLE"
    assert recovered_journal.state is not None
    assert len(recovered_journal.events) == 2
    assert recovered_journal.events[-1].event_type == "PAPER_DECISION"
    assert recovered_journal.state.cash_balance == Decimal("100")
    assert recovered_journal.state.position_quantity == Decimal("0")
    assert recovered_journal.state.last_hash == closeout["paper_account"]["journal_hash"]
    assert closeout["mission_identity_finding"]["result"] == "PROVEN"
    assert closeout["root_cause_finding"]["result"] == "PROVEN"
    assert "transport latency `None` ms" not in report_text
    assert "stressed entry load `None` USDC" not in report_text
    assert (
        f"multiplier `{closeout['economic_diagnostic']['contract_multiplier_eth_per_contract']}` ETH/contract"
        in report_text
    )
    assert (
        f"minimum-size bid liquidation value `{closeout['economic_diagnostic']['exit_bid_proceeds_usdc']}` USDC"
        in report_text
    )
    assert (
        f"maximum possible loss `{closeout['paper_evaluation']['risk']['maximum_possible_loss_usdc']}` USDC"
        in report_text
    )
    assert closeout["prohibitions_observed"]["exchange_orders"] == 0
    manifest_entries = (output_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
    assert len(manifest_entries) >= 7
    for entry in manifest_entries:
        digest, relative_path = entry.split("  ", 1)
        assert hashlib.sha256((output_dir / relative_path).read_bytes()).hexdigest() == digest


def test_expired_mission_010_authorization_blocks_before_any_transport_or_output(tmp_path: Path) -> None:
    expiration = (datetime.now(UTC) + timedelta(days=2)).replace(
        hour=8, minute=0, second=0, microsecond=0
    )
    row = _instrument_row(expiration)
    output_dir = tmp_path / "expired-mission-010"
    deribit = _FixtureDeribit(output_dir, row)
    websocket_sessions: list[str] = []

    with pytest.raises(ValueError, match="mission authorization expired before execution"):
        main(
            [
                "--output-dir",
                str(output_dir),
                "--confirm-owner-authorized-event-driven-public-acceptance-010",
                "--run-one-public-websocket-session",
            ],
            settings=EthUsdcPaperSettings(),
            public_rpc_opener_factory=deribit.opener_factory,
            websocket_connect=lambda url, **_kwargs: websocket_sessions.append(url),
        )

    assert deribit.requests == []
    assert websocket_sessions == []
    assert not output_dir.exists()


def test_observation_only_runtime_persists_without_strategy_or_actionability(
    tmp_path: Path, monkeypatch
) -> None:
    expiration = (datetime.now(UTC) + timedelta(days=2)).replace(
        hour=8, minute=0, second=0, microsecond=0
    )
    row = _instrument_row(expiration)
    output_dir = tmp_path / "observation-only"
    deribit = _FixtureDeribit(output_dir, row)
    socket = _ObservationOnlyFixtureSocket(str(row["instrument_name"]))
    websocket_sessions: list[str] = []

    def websocket_connect(url: str, **_kwargs):
        websocket_sessions.append(url)
        return socket

    def unexpected_evaluation(*_args, **_kwargs):
        pytest.fail("observation-only runtime reached a paper strategy evaluator")

    monkeypatch.setattr(capture_module, "evaluate_validated_stream_event_once", unexpected_evaluation)
    monkeypatch.setattr(capture_module, "evaluate_validated_stream_snapshot_once", unexpected_evaluation)
    result = capture_module.run_public_observation_only_runtime_smoke_001(
        output_dir,
        owner_authorization_confirmed=True,
        explicit_public_stream_invocation=True,
        settings=EthUsdcPaperSettings(),
        public_rpc_opener_factory=deribit.opener_factory,
        websocket_connect=websocket_connect,
    )

    receipt = result["observation_only_runtime"]
    assert result["mission_id"] == ETH_USDC_OBSERVATION_ONLY_RUNTIME_MISSION_ID
    assert result["disposition"] == "OBSERVABILITY_INSUFFICIENT"
    assert receipt["verdict"] == "OBSERVABILITY_INSUFFICIENT"
    assert receipt["market_data_provenance"] == "CONTROLLED_SYNTHETIC_FIXTURE"
    assert receipt["persisted_observation_count"] == 2
    assert receipt["persisted_incremental_update_count"] == 1
    assert receipt["strategy_evaluations"] == 0
    assert receipt["event_clock_calibration_requests"] == 0
    assert receipt["observation_classification_counts"] == {"OBSERVED_UNQUALIFIED": 2, "OBSERVED_INVALID": 0}
    assert receipt["actionability_classification_counts"] == {"ACTIONABILITY_BLOCKED": 2, "ACTIONABLE_VERIFIED": 0}
    assert receipt["all_incremental_observations_unqualified_and_blocked"] is True
    assert receipt["runtime_lifecycle_checks_pass"] is True
    assert receipt["paper_accounting"]["initial_cash_usdc"] == "100"
    assert receipt["paper_accounting"]["final_cash_usdc"] == "100"
    assert receipt["paper_accounting"]["aggregate_risk_exposure_usdc"] == "0"
    assert receipt["paper_accounting"]["reserved_cash_usdc"] == "0"
    assert receipt["paper_accounting"]["position_cost_basis_usdc"] == "0"
    assert receipt["paper_accounting"]["position_risk_reservation_usdc"] == "0"
    assert receipt["paper_accounting"]["fees_paid_usdc"] == "0"
    assert receipt["paper_accounting"]["realized_pnl_usdc"] == "0"
    assert receipt["paper_accounting"]["open_orders_count"] == 0
    assert receipt["paper_accounting"]["fill_event_count"] == 0
    assert len(websocket_sessions) == 1
    assert [request["method"] for request in deribit.requests] == [
        "public/get_instruments",
        "public/get_index_price",
        "public/get_time",
        "public/get_instrument",
    ]
    assert ETH_USDC_OBSERVATION_ONLY_RUNTIME_MISSION_ID not in ETH_USDC_STREAM_PAPER_MISSION_IDS
    assert ETH_USDC_OBSERVATION_ONLY_RUNTIME_MISSION_ID not in ETH_USDC_EVENT_DRIVEN_PAPER_MISSION_IDS
    assert ETH_USDC_OBSERVATION_ONLY_RUNTIME_MISSION_ID not in ETH_USDC_PAPER_EVIDENCE_MISSION_IDS

    event_rows = [
        json.loads(line)
        for line in (output_dir / "stream-event-evaluations.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert event_rows[0]["frame_kind"] == "book_snapshot"
    assert event_rows[0]["actionability_reason_codes"] == ["SNAPSHOT_PRIMING_ONLY"]
    assert event_rows[1]["frame_kind"] == "book_change"
    assert event_rows[1]["observation_classification"] == "OBSERVED_UNQUALIFIED"
    assert event_rows[1]["actionability_classification"] == "ACTIONABILITY_BLOCKED"
    assert event_rows[1]["actionability_reason_codes"] == ["CLOCK_DRIFT_BOUND_UNKNOWN"]
    assert event_rows[1]["runtime_observation_status"] == "OBSERVED_UNQUALIFIED"
    assert result["runtime_lifecycle_receipt"]["duplicate_protection"]["runtime_observation_replay_status"] == "DUPLICATE_NOOP"
    assert result["runtime_lifecycle_receipt"]["duplicate_protection"]["no_new_runtime_event"] is True
    assert result["runtime_lifecycle_receipt"]["emergency_stop"]["new_unqualified_observation_blocked"] is True
    assert result["runtime_lifecycle_receipt"]["emergency_stop"]["start_blocked"] is True
    assert result["runtime_lifecycle_receipt"]["restart_before_duplicate"]["new_websocket_session_opened"] is False
    manifest_entries = (output_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
    assert manifest_entries
    for entry in manifest_entries:
        digest, relative_path = entry.split("  ", 1)
        assert hashlib.sha256((output_dir / relative_path).read_bytes()).hexdigest() == digest


def test_mission_010_freeze_is_admitted_but_unknown_identity_is_rejected(tmp_path: Path) -> None:
    expiry = (datetime.now(UTC) + timedelta(days=2)).replace(
        hour=8, minute=0, second=0, microsecond=0
    )
    row = _instrument_row(expiry)
    instrument = EthUsdcInstrument.from_api(row)
    now = datetime.now(UTC)
    candidate = FrozenEthUsdcCandidate(
        instrument=instrument,
        forward_index_usdc_per_eth=Decimal("100"),
        selection_cutoff_utc=now,
        threshold_usdc_per_eth=Decimal("105"),
        inventory_body_sha256="a" * 64,
        eligible_call_count=1,
        index_body_sha256="b" * 64,
        index_requested_at_utc=now - timedelta(milliseconds=20),
        index_received_at_utc=now - timedelta(milliseconds=10),
    )
    unknown_id = "OV1_ETH_USDC_EVENT_DRIVEN_PUBLIC_ACCEPTANCE_010_TYPO"
    with pytest.raises(ValueError, match="mission ID is not authorized"):
        freeze_candidate(
            candidate,
            tmp_path / "unauthorized.json",
            repository_root=tmp_path / "repo",
            mission_id=unknown_id,
        )

    # The mission-level runner also rejects unknown identities before creating
    # evidence or reaching either injected transport.
    from tools.ov1_eth_usdc_options_book_stream_008 import run_mission_008

    with pytest.raises(ValueError, match="mission ID or event-driven mode is invalid"):
        run_mission_008(
            tmp_path / "unknown-mission",
            owner_authorization_confirmed=True,
            explicit_public_stream_invocation=True,
            mission_id=unknown_id,
            event_driven=True,
        )
    assert not (tmp_path / "unknown-mission").exists()

    freeze_candidate(
        candidate,
        tmp_path / "mission-001-candidate-freeze.json",
        repository_root=tmp_path / "repo",
        mission_id=MISSION_001_ID,
    )
    frozen_001 = json.loads((tmp_path / "mission-001-candidate-freeze.json").read_text(encoding="utf-8"))
    assert frozen_001["mission_id"] == MISSION_001_ID
    assert frozen_001["option_price_inspected_before_freeze"] is False


def test_mission_001_returns_waiting_before_cutoff_without_transport_or_output(tmp_path: Path, capsys) -> None:
    output_dir = tmp_path / "future-capture"

    def forbidden_transport(*_args, **_kwargs):
        raise AssertionError("pre-cutoff execution must not create a public transport")

    result = run_prospective_causal_capture_001(
        output_dir,
        owner_authorization_confirmed=True,
        explicit_public_stream_invocation=True,
        public_rpc_opener_factory=forbidden_transport,
        websocket_connect=forbidden_transport,
    )
    assert result["mission_id"] == MISSION_001_ID
    assert result["disposition"] == "WAITING_FOR_EVENT"
    assert result["network_requests"] == 0
    assert result["websocket_sessions"] == 0
    assert result["scheduled_execution"] is False
    assert output_dir.exists() is False

    cli_output = tmp_path / "future-capture-cli"
    exit_code = capture_module.main(
        [
            "--output-dir",
            str(cli_output),
            "--prospective-causal-capture-001",
            "--confirm-owner-authorized-prospective-causal-capture-001",
            "--run-one-public-websocket-session",
        ]
    )
    cli_receipt = json.loads(capsys.readouterr().out.strip())
    assert exit_code == 0
    assert cli_receipt["mission_id"] == MISSION_001_ID
    assert cli_receipt["disposition"] == "WAITING_FOR_EVENT"
    assert cli_receipt["rest_request_count"] == 0
    assert cli_receipt["ws_messages"] is None
    assert cli_output.exists() is False


def test_mission_001_synthetic_capture_binds_index_book_and_single_expiry_join(
    tmp_path: Path, monkeypatch
) -> None:
    fixture_not_before = datetime.now(UTC) - timedelta(days=1)
    monkeypatch.setattr(capture_module, "MISSION_001_NOT_BEFORE_UTC", fixture_not_before)
    monkeypatch.setattr(settlement_module, "MISSION_001_NOT_BEFORE", fixture_not_before)

    expiry = (datetime.now(UTC) + timedelta(days=3)).replace(hour=8, minute=0, second=0, microsecond=0)
    row = _instrument_row(expiry)
    output_dir = tmp_path / "synthetic-mission-001-capture"
    deribit = _Mission001FixtureDeribit(row)
    socket = _Mission001FixtureSocket(str(row["instrument_name"]))
    websocket_sessions: list[str] = []

    def websocket_connect(url: str, **_kwargs):
        websocket_sessions.append(url)
        return socket

    capture = run_prospective_causal_capture_001(
        output_dir,
        owner_authorization_confirmed=True,
        explicit_public_stream_invocation=True,
        settings=EthUsdcPaperSettings(),
        public_rpc_opener_factory=deribit.opener_factory,
        websocket_connect=websocket_connect,
    )
    assert capture["disposition"] == "SYNTHETIC_FIXTURE_CAPTURED", {
        "error": capture.get("error"),
        "quality": capture.get("market_quality"),
        "gates": capture.get("gates"),
        "requests": capture.get("rest_request_count"),
    }
    causal = json.loads((output_dir / "causal-observation.json").read_text(encoding="utf-8"))
    transcript = json.loads((output_dir / "websocket-stream-transcript.json").read_text(encoding="utf-8"))
    event_rows = [
        json.loads(line)
        for line in (output_dir / "stream-event-evaluations.jsonl").read_text(encoding="utf-8").splitlines()
    ]

    assert capture["mission_id"] == MISSION_001_ID
    assert capture["disposition"] == "SYNTHETIC_FIXTURE_CAPTURED"
    assert capture["rest_request_count"] <= 8
    assert capture["market_quality"]["verdict"] == "PASS"
    assert capture["market_quality"]["index_quote_alignment"]["validation"] == "PASS"
    assert capture["paper_evaluation"]["decision"] == "NO_TRADE"
    assert capture["paper_evaluation"]["paper_fill_count"] == 0
    assert len(websocket_sessions) == 1
    assert transcript["channels"] == [
        f"book.{row['instrument_name']}.100ms",
        "deribit_price_index.eth_usdc",
    ]
    assert transcript["incremental_update_count"] == 1
    assert event_rows[-1]["evaluation_status"] == "PAPER_DECISION_DURABLE"
    assert causal["p_forecast"] is None
    assert causal["h1_evaluation_permitted"] is False
    assert causal["transport_provenance"] == "INJECTED_FIXTURE_OR_MIXED"
    assert causal["fee_status"]["effective_account_fee"] == "UNKNOWN"
    assert causal["actual_fill"] is False and causal["synthetic_fill"] is False

    with pytest.raises(ValueError, match="transport provenance"):
        settlement_module.load_prospective_causal_quote_evidence(output_dir)
    evidence = settlement_module.load_prospective_causal_quote_evidence(output_dir, allow_fixture=True)
    assert evidence.quote.instrument_name == row["instrument_name"]
    assert evidence.summary["scientific_classification"] == "ENGINEERING_DIAGNOSTIC_ONLY"
    assert evidence.summary["transport_provenance"] == "INJECTED_FIXTURE_OR_MIXED"
    target_expiry = expiry
    before_output = tmp_path / "synthetic-before-expiry"
    delivery_client = _Mission001FixtureDeliveryClient(target_expiry)
    with pytest.raises(RuntimeError, match="strictly after instrument expiry"):
        run_prospective_causal_settlement(
            capture_dir=output_dir,
            output_dir=before_output,
            now_utc=target_expiry,
            allow_fixture_evidence=True,
            client=delivery_client,
        )
    assert delivery_client.calls == 0
    assert not before_output.exists()

    outcome_dir = tmp_path / "synthetic-mission-001-outcome"
    rejected_fixture_client = _Mission001FixtureDeliveryClient(target_expiry)
    with pytest.raises(ValueError, match="transport provenance"):
        run_prospective_causal_settlement(
            capture_dir=output_dir,
            output_dir=tmp_path / "rejected-fixture-as-public",
            now_utc=target_expiry + timedelta(seconds=1),
            client=rejected_fixture_client,
        )
    assert rejected_fixture_client.calls == 0

    outcome = run_prospective_causal_settlement(
        capture_dir=output_dir,
        output_dir=outcome_dir,
        now_utc=target_expiry + timedelta(seconds=1),
        dispatch_time_utc=target_expiry + timedelta(seconds=1),
        allow_fixture_evidence=True,
        client=delivery_client,
    )
    assert delivery_client.calls == 1
    assert outcome["classification"] == "SYNTHETIC_FIXTURE_JOIN_VERIFIED"
    assert outcome["scientific_classification"] == "ENGINEERING_DIAGNOSTIC_ONLY"
    assert outcome["diagnostic"]["gross_payoff_usdc"] == "1.5"
    assert outcome["diagnostic"]["settlement_fees_usdc"] is None
    assert outcome["diagnostic"]["evidence_class"] == "DIAGNOSTIC_ONLY_NOT_ADMITTED"
    assert outcome["paper_journal_mutated"] is False
    assert outcome["h1_evaluation"] is False

    expired_dispatch_client = _Mission001FixtureDeliveryClient(target_expiry)
    expired_dispatch = run_prospective_causal_settlement(
        capture_dir=output_dir,
        output_dir=tmp_path / "synthetic-expired-dispatch",
        now_utc=target_expiry + timedelta(seconds=2),
        dispatch_time_utc=datetime(2026, 12, 3, 0, 0, tzinfo=UTC),
        allow_fixture_evidence=True,
        client=expired_dispatch_client,
    )
    assert expired_dispatch["classification"] == "BLOCKED"
    assert expired_dispatch_client.calls == 0


class _Mission011FixtureSocket:
    def __init__(
        self,
        instrument_name: str,
        *,
        event_age_ms: int = 0,
        max_messages: int = 5,
    ) -> None:
        self.instrument_name = instrument_name
        self.channel = f"book.{instrument_name}.100ms"
        self.event_age_ms = event_age_ms
        self.max_messages = max_messages
        self.sent: list[str] = []
        self.received = 0
        self.request_id: int | None = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def send(self, payload: str) -> None:
        self.sent.append(payload)
        subscription = json.loads(payload)
        assert subscription["method"] == "public/subscribe"
        assert subscription["params"] == {"channels": [self.channel]}
        self.request_id = subscription["id"]

    async def recv(self) -> bytes:
        if self.received == 0:
            assert self.request_id is not None
            value = {"jsonrpc": "2.0", "id": self.request_id, "result": [self.channel]}
        else:
            timestamp = int(datetime.now(UTC).timestamp() * 1000) - self.event_age_ms
            snapshot = self.received == 1
            change_id = 100 if snapshot else 99 + self.received
            data: dict[str, object] = {
                "instrument_name": self.instrument_name,
                "type": "snapshot" if snapshot else "change",
                "timestamp": timestamp,
                "change_id": change_id,
                "bids": [["new", 10, 1]] if snapshot else [["change", 10, 1 + self.received / 10]],
                "asks": [["new", 12, 1]] if snapshot else [["change", 12, 1 + self.received / 10]],
            }
            if not snapshot:
                data["prev_change_id"] = change_id - 1
            value = {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {"channel": self.channel, "data": data},
            }
        self.received += 1
        if self.received > self.max_messages:
            raise AssertionError("Mission 011 fixture exceeded its bounded message fixture")
        return json.dumps(value, separators=(",", ":")).encode("utf-8")


class _PublicWebSocketAccessDenied(RuntimeError):
    status_code = 403


def test_mission_011_fake_transport_runs_full_runtime_and_evidence_path(tmp_path: Path) -> None:
    from ov1.execution.paper import (
        CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
        PAPER_PROVENANCE_LABELS,
        REAL_PUBLIC_MARKET_OBSERVATION_LABEL,
    )
    from tools.ov1_eth_usdc_options_book_stream_008 import (
        MISSION_011_ID,
        run_active_contract_readonly_paper_runtime_smoke_001,
    )

    expiration = (datetime.now(UTC) + timedelta(days=2)).replace(
        hour=8, minute=0, second=0, microsecond=0
    )
    row = _instrument_row(expiration)
    output_dir = tmp_path / "mission-011"
    deribit = _FixtureDeribit(output_dir, row)
    socket = _Mission011FixtureSocket(str(row["instrument_name"]))
    websocket_sessions: list[str] = []

    def websocket_connect(url: str, **_kwargs):
        websocket_sessions.append(url)
        return socket

    result = run_active_contract_readonly_paper_runtime_smoke_001(
        output_dir,
        owner_authorization_confirmed=True,
        explicit_public_stream_invocation=True,
        settings=EthUsdcPaperSettings(),
        public_rpc_opener_factory=deribit.opener_factory,
        websocket_connect=websocket_connect,
    )
    transcript = json.loads((output_dir / "websocket-stream-transcript.json").read_text(encoding="utf-8"))
    closeout = json.loads((output_dir / "mission-closeout.json").read_text(encoding="utf-8"))
    smoke = json.loads((output_dir / "active-market-runtime-smoke-receipt.json").read_text(encoding="utf-8"))
    active_metadata = json.loads((output_dir / "active-instrument-metadata.json").read_text(encoding="utf-8"))
    event_rows = [
        json.loads(line)
        for line in (output_dir / "stream-event-evaluations.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    raw_frame_rows = [
        json.loads(line)
        for line in (output_dir / "raw-frame-index.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    paper = PaperJournal.read_only_snapshot(output_dir / "paper-journal-snapshot.sqlite3")
    lifecycle = json.loads((output_dir / "runtime-lifecycle-receipt.json").read_text(encoding="utf-8"))
    journal_decisions = [
        json.loads(event.payload_json)
        for event in paper.events
        if event.event_type == "PAPER_DECISION"
    ]
    durable_decision_rows = [
        row_data for row_data in event_rows if row_data["evaluation_status"] == "PAPER_DECISION_DURABLE"
    ]

    assert result["mission_id"] == MISSION_011_ID
    assert result["disposition"] == "OBSERVABILITY_INSUFFICIENT"  # injected transports cannot prove PUBLIC_OBSERVED
    assert closeout["disposition"] == "OBSERVABILITY_INSUFFICIENT"
    assert result["websocket_session_attempts"] == 1
    assert len(websocket_sessions) == 1
    assert len(deribit.requests) == 8
    assert [request["method"] for request in deribit.requests].count("public/get_order_book") == 0
    assert transcript["channels"] == [f"book.{row['instrument_name']}.100ms"]
    assert transcript["subscription_acknowledged"] is True
    assert transcript["snapshot_change_id"] == 100
    assert transcript["incremental_update_count"] == 3
    assert transcript["final_change_id"] == 103
    assert transcript["stop_reason"] == "EVENT_HANDLER_STOP:THREE_NO_TRADE_DECISIONS_CAPTURED"
    assert smoke["market_events"]["clock_validation"] == "PASS"
    assert smoke["market_events"]["freshness_validation"] == "PASS"
    assert len(raw_frame_rows) == transcript["received_message_count"] == 5
    assert len(list((output_dir / "raw-public-frames").glob("*.bin"))) == 5
    for row_data in raw_frame_rows:
        raw_path = output_dir / row_data["path"]
        raw_bytes = raw_path.read_bytes()
        assert hashlib.sha256(raw_bytes).hexdigest() == row_data["payload_sha256"]
    assert active_metadata["market_data_provenance"] == CONTROLLED_SYNTHETIC_FIXTURE_LABEL
    assert closeout["market_data_provenance"] == CONTROLLED_SYNTHETIC_FIXTURE_LABEL
    assert closeout["transport_provenance"] == "INJECTED_FIXTURE_OR_MIXED"
    assert active_metadata["instrument"]["is_active"] is True
    assert active_metadata["expiry_future_verified"] is True
    assert active_metadata["instrument"]["settlement_currency"] == "USDC"
    assert len(durable_decision_rows) == 3
    assert len(journal_decisions) == 3
    assert len({decision["source_identity"] for decision in journal_decisions}) == 1
    assert {
        decision["source_identity"] for decision in journal_decisions
    } == {
        row_data["paper_decision"]["paper_journal_source_identity_sha256"]
        for row_data in durable_decision_rows
    }
    assert len({row_data["paper_decision"]["source_identity_sha256"] for row_data in durable_decision_rows}) == 3
    assert len({row_data["event_payload_sha256"] for row_data in durable_decision_rows}) == 3
    assert all(
        row_data["market_data_provenance"] == CONTROLLED_SYNTHETIC_FIXTURE_LABEL
        for row_data in event_rows
    )
    assert all(
        row_data["observation_classification"] == "OBSERVED_UNQUALIFIED"
        and row_data["actionability_classification"] == "ACTIONABLE_VERIFIED"
        and row_data["actionability_reason_codes"] == []
        for row_data in durable_decision_rows
    )
    assert lifecycle["all_checks_pass"] is True
    assert lifecycle["duplicate_protection"]["paper_evaluation_status"] == "DUPLICATE_NOOP"
    assert lifecycle["duplicate_protection"]["runtime_projection_status"] == "DUPLICATE_NOOP"
    assert lifecycle["duplicate_protection"]["no_new_journal_event"] is True
    assert lifecycle["emergency_stop"]["restored_latched"] is True
    assert lifecycle["emergency_stop"]["start_blocked"] is True
    assert lifecycle["accounting"]["final_cash_usdc"] == "100"
    assert lifecycle["accounting"]["reserved_cash_usdc"] == "0"
    assert lifecycle["accounting"]["position_quantity_eth"] == "0"
    assert lifecycle["accounting"]["open_orders_count"] == 0
    assert lifecycle["accounting"]["fees_paid_usdc"] == "0"
    assert lifecycle["accounting"]["realized_pnl_usdc"] == "0"
    assert lifecycle["accounting"]["aggregate_risk_exposure_usdc"] == "0"
    assert paper.status == "AVAILABLE" and paper.state is not None
    assert paper.state.session_id == closeout["session_id"]
    assert json.loads(paper.events[0].payload_json)["provenance"] == CONTROLLED_SYNTHETIC_FIXTURE_LABEL
    assert not any(event.event_type in {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"} for event in paper.events)
    assert REAL_PUBLIC_MARKET_OBSERVATION_LABEL not in PAPER_PROVENANCE_LABELS
    assert smoke["market_data_provenance"] == CONTROLLED_SYNTHETIC_FIXTURE_LABEL
    assert smoke["experiment_purpose"] == "ENGINEERING_RUNTIME_ONLY"
    assert lifecycle["runtime_safety_snapshot"]["market_data_source"] == "CONTROLLED_SYNTHETIC_BOOK_STREAM"
    assert lifecycle["runtime_safety_snapshot"]["last_model_evaluation_source"] == CONTROLLED_SYNTHETIC_FIXTURE_LABEL
    assert lifecycle["runtime_safety_snapshot"]["last_actionability_classification"] == "ACTIONABLE_VERIFIED"
    assert REAL_PUBLIC_MARKET_OBSERVATION_LABEL not in {
        closeout["market_data_provenance"],
        active_metadata["market_data_provenance"],
        smoke["market_data_provenance"],
    }
    manifest_entries = (output_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
    assert manifest_entries
    for entry in manifest_entries:
        digest, relative_path = entry.split("  ", 1)
        assert hashlib.sha256((output_dir / relative_path).read_bytes()).hexdigest() == digest


def test_mission_011_websocket_access_denial_stops_without_retry(tmp_path: Path) -> None:
    from tools.ov1_eth_usdc_options_book_stream_008 import (
        MISSION_011_ID,
        run_active_contract_readonly_paper_runtime_smoke_001,
    )

    expiration = (datetime.now(UTC) + timedelta(days=2)).replace(
        hour=8, minute=0, second=0, microsecond=0
    )
    row = _instrument_row(expiration)
    output_dir = tmp_path / "mission-011-source-blocked"
    deribit = _FixtureDeribit(output_dir, row)
    websocket_attempts: list[str] = []

    def deny_websocket(url: str, **_kwargs):
        websocket_attempts.append(url)
        raise _PublicWebSocketAccessDenied("HTTP 403")

    result = run_active_contract_readonly_paper_runtime_smoke_001(
        output_dir,
        owner_authorization_confirmed=True,
        explicit_public_stream_invocation=True,
        settings=EthUsdcPaperSettings(),
        public_rpc_opener_factory=deribit.opener_factory,
        websocket_connect=deny_websocket,
    )
    transcript = json.loads(
        (output_dir / "websocket-stream-transcript.json").read_text(encoding="utf-8")
    )
    closeout = json.loads((output_dir / "mission-closeout.json").read_text(encoding="utf-8"))

    assert result["mission_id"] == MISSION_011_ID
    assert result["disposition"] == "SOURCE_ACCESS_BLOCKED"
    assert closeout["disposition"] == "SOURCE_ACCESS_BLOCKED"
    assert len(websocket_attempts) == result["websocket_session_attempts"] == 1
    assert len(deribit.requests) == result["rest_request_count"] == 5
    assert transcript["failure_code"] == "SOURCE_ACCESS_BLOCKED_HTTP_403"
    assert transcript["received_message_count"] == 0
    assert not list((output_dir / "raw-public-frames").glob("*.bin"))


def test_mission_011_rest_budget_exhaustion_keeps_stream_until_independent_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ov1.market.deribit.eth_usdc_options_stream import BookStreamCaps
    from tools.ov1_eth_usdc_options_book_stream_008 import (
        MISSION_011_ID,
        run_active_contract_readonly_paper_runtime_smoke_001,
    )

    expiration = (datetime.now(UTC) + timedelta(days=2)).replace(
        hour=8, minute=0, second=0, microsecond=0
    )
    row = _instrument_row(expiration)
    output_dir = tmp_path / "mission-011-stale"
    deribit = _FixtureDeribit(output_dir, row)
    socket = _Mission011FixtureSocket(
        str(row["instrument_name"]), event_age_ms=3_000, max_messages=6
    )
    collect_stream = capture_module.collect_one_public_book_session

    async def collect_to_independent_message_cap(*args, **kwargs):
        kwargs["caps"] = BookStreamCaps(max_received_messages=6)
        return await collect_stream(*args, **kwargs)

    monkeypatch.setattr(
        capture_module,
        "collect_one_public_book_session",
        collect_to_independent_message_cap,
    )
    websocket_sessions: list[str] = []

    def websocket_connect(url: str, **_kwargs):
        websocket_sessions.append(url)
        return socket

    result = run_active_contract_readonly_paper_runtime_smoke_001(
        output_dir,
        owner_authorization_confirmed=True,
        explicit_public_stream_invocation=True,
        settings=EthUsdcPaperSettings(),
        public_rpc_opener_factory=deribit.opener_factory,
        websocket_connect=websocket_connect,
    )
    closeout = json.loads((output_dir / "mission-closeout.json").read_text(encoding="utf-8"))
    smoke = json.loads(
        (output_dir / "active-market-runtime-smoke-receipt.json").read_text(encoding="utf-8")
    )
    event_rows = [
        json.loads(line)
        for line in (output_dir / "stream-event-evaluations.jsonl").read_text(encoding="utf-8").splitlines()
    ]

    assert result["mission_id"] == MISSION_011_ID
    assert result["disposition"] == closeout["disposition"] == "OBSERVABILITY_INSUFFICIENT"
    assert len(websocket_sessions) == result["websocket_session_attempts"] == 1
    assert result["rest_request_count"] == 8
    assert smoke["market_events"]["accepted_incremental_updates"] == 4
    assert smoke["market_events"]["durable_no_trade_decisions"] == 0
    assert smoke["market_events"]["clock_validation"] == "PASS"
    assert smoke["market_events"]["freshness_validation"] == "FAIL"
    assert [row_data["evaluation_status"] for row_data in event_rows[1:4]] == [
        "STALE_EVENT_NOT_EVALUATED",
        "STALE_EVENT_NOT_EVALUATED",
        "STALE_EVENT_NOT_EVALUATED",
    ]
    assert event_rows[-1]["evaluation_status"] == "REST_REQUEST_LIMIT_REACHED_BEFORE_CLOCK_VALIDATION"
    assert socket.received == 6
    assert result["market_quality"]["stop_reason"] == "MESSAGE_COUNT_LIMIT"
    assert result["market_quality"]["stream_failure_code"] is None
    assert result["market_quality"]["elapsed_seconds"] < 120
    assert result["rest_request_count"] == capture_module.MAX_REST_REQUESTS == 8
    assert closeout["runtime_lifecycle_receipt"]["all_checks_pass"] is False


def test_mission_012_clock_telemetry_uses_no_per_event_rest_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ov1.market.deribit.eth_usdc_options_stream import BookStreamCaps
    from tools.ov1_eth_usdc_options_book_stream_008 import (
        MISSION_012_ID,
        run_public_event_age_clock_telemetry_smoke_002,
    )

    expiration = (datetime.now(UTC) + timedelta(days=2)).replace(
        hour=8, minute=0, second=0, microsecond=0
    )
    row = _instrument_row(expiration)
    output_dir = tmp_path / "mission-002-clock-telemetry"
    deribit = _FixtureDeribit(output_dir, row)
    socket = _Mission011FixtureSocket(str(row["instrument_name"]), max_messages=5)
    collect_stream = capture_module.collect_one_public_book_session

    async def collect_to_fixture_message_cap(*args, **kwargs):
        kwargs["caps"] = BookStreamCaps(max_received_messages=5)
        return await collect_stream(*args, **kwargs)

    monkeypatch.setattr(capture_module, "collect_one_public_book_session", collect_to_fixture_message_cap)
    websocket_sessions: list[str] = []

    def websocket_connect(url: str, **_kwargs):
        websocket_sessions.append(url)
        return socket

    timing_window_start_ns = time.perf_counter_ns()
    result = run_public_event_age_clock_telemetry_smoke_002(
        output_dir,
        owner_authorization_confirmed=True,
        explicit_public_stream_invocation=True,
        settings=EthUsdcPaperSettings(),
        public_rpc_opener_factory=deribit.opener_factory,
        websocket_connect=websocket_connect,
    )
    timing_window_end_ns = time.perf_counter_ns()
    closeout = json.loads((output_dir / "mission-closeout.json").read_text(encoding="utf-8"))
    preflight = json.loads((output_dir / "preflight.json").read_text(encoding="utf-8"))
    clock_timeline = json.loads(
        (output_dir / "clock-calibration-timeline.json").read_text(encoding="utf-8")
    )
    rest_receipts = json.loads((output_dir / "rest-request-receipts.json").read_text(encoding="utf-8"))
    smoke = json.loads(
        (output_dir / "active-market-runtime-smoke-receipt.json").read_text(encoding="utf-8")
    )
    transcript = json.loads(
        (output_dir / "websocket-stream-transcript.json").read_text(encoding="utf-8")
    )
    event_rows = [
        json.loads(line)
        for line in (output_dir / "stream-event-evaluations.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    lifecycle = json.loads((output_dir / "runtime-lifecycle-receipt.json").read_text(encoding="utf-8"))
    journal = PaperJournal.read_only_snapshot(output_dir / "paper-journal-snapshot.sqlite3")

    assert result["mission_id"] == closeout["mission_id"] == MISSION_012_ID
    assert result["disposition"] == closeout["disposition"] == "OBSERVABILITY_INSUFFICIENT"
    assert len(websocket_sessions) == result["websocket_session_attempts"] == 1
    assert socket.sent and len(json.loads(socket.sent[0])["params"]["channels"]) == 1
    assert [request["method"] for request in deribit.requests] == [
        "public/get_instruments",
        "public/get_index_price",
        "public/get_time",
        "public/get_instrument",
        "public/get_time",
        "public/get_time",
    ]
    assert result["rest_request_count"] == len(rest_receipts["requests"]) == 6
    assert len(rest_receipts["local_request_timing"]) == 6
    get_time_timings = [
        item for item in rest_receipts["local_request_timing"] if item["method"] == "public/get_time"
    ]
    opened_at = datetime.fromisoformat(transcript["connection_opened_at_utc"].replace("Z", "+00:00"))
    closed_at = datetime.fromisoformat(transcript["connection_closed_at_utc"].replace("Z", "+00:00"))
    assert len(get_time_timings) == 3
    assert all(
        datetime.fromisoformat(item["local_call_completed_at_utc"].replace("Z", "+00:00")) < opened_at
        for item in get_time_timings[:2]
    )
    assert datetime.fromisoformat(get_time_timings[-1]["local_call_started_at_utc"].replace("Z", "+00:00")) >= closed_at
    assert preflight["preregistration"]["clock_rules"]["event_calibration_requests"] == 0
    assert preflight["preregistration"]["clock_rules"]["future_calibration_for_earlier_decisions"] is False
    assert preflight["preregistration"]["acceptance_and_verdicts"]["smoke_pass_requires"]
    updates = [row_data for row_data in event_rows if row_data["frame_kind"] == "book_change"]
    assert len(updates) == 3
    assert all(row_data["sequence_continuity_status"] == "CONTIGUOUS" for row_data in updates)
    assert all(
        row_data["evaluation_status"] == "CLOCK_CONFIDENCE_INSUFFICIENT_FAIL_CLOSED"
        and row_data["clock_reason_code"] == "CLOCK_DRIFT_BOUND_UNKNOWN"
        and row_data["full_event_age_uncertainty_ms"] is None
        and row_data["paper_decision"] is None
        and row_data["observation_classification"] == "OBSERVED_UNQUALIFIED"
        and row_data["actionability_classification"] == "ACTIONABILITY_BLOCKED"
        and row_data["actionability_reason_codes"] == ["CLOCK_DRIFT_BOUND_UNKNOWN"]
        and row_data["runtime_observation_status"] == "OBSERVED_UNQUALIFIED"
        for row_data in updates
    )
    assert all(row_data["callback_dispatch_monotonic_ns"] >= row_data["local_receive_monotonic_ns"] for row_data in updates)
    assert all(
        timing_window_start_ns
        <= row_data["local_receive_monotonic_ns"]
        <= row_data["processing_monotonic_ns"]
        <= row_data["callback_dispatch_monotonic_ns"]
        <= row_data["gate_checked_monotonic_ns"]
        <= timing_window_end_ns
        for row_data in updates
    )
    assert clock_timeline["clock_confidence"] == "INSUFFICIENT"
    assert clock_timeline["event_clock_drift_bound_ms"] is None
    assert clock_timeline["post_stream_sample_used_for_event_admission"] is False
    assert clock_timeline["post_capture_diagnostic"]["event_admission_authorized_by_this_pair"] is False
    assert smoke["market_events"]["clock_confidence_rejection_count"] == 3
    assert smoke["market_events"]["durable_no_trade_decisions"] == 0
    assert lifecycle["emergency_stop"]["restored_latched"] is True
    assert lifecycle["emergency_stop"]["start_blocked"] is True
    assert lifecycle["restart_before_duplicate"]["new_websocket_session_opened"] is False
    assert lifecycle["duplicate_protection"]["no_new_journal_event"] is True
    assert lifecycle["accounting"]["initial_cash_usdc"] == lifecycle["accounting"]["final_cash_usdc"] == "100"
    assert lifecycle["accounting"]["aggregate_risk_exposure_usdc"] == "0"
    assert lifecycle["accounting"]["fill_event_count"] == 0
    assert lifecycle["runtime_safety_snapshot"]["last_observation_classification"] == "OBSERVED_UNQUALIFIED"
    assert lifecycle["runtime_safety_snapshot"]["last_actionability_classification"] == "ACTIONABILITY_BLOCKED"
    assert lifecycle["runtime_safety_snapshot"]["last_actionability_reason_code"] == "CLOCK_DRIFT_BOUND_UNKNOWN"
    assert not any(event.event_type in {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"} for event in journal.events)
    assert journal.state is not None and journal.state.cash_balance == Decimal("100")

    manifest = (output_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
    assert manifest
    for entry in manifest:
        digest, relative_path = entry.split("  ", 1)
        assert hashlib.sha256((output_dir / relative_path).read_bytes()).hexdigest() == digest
