from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.execution import prospective_pair_profile
from ov1.execution.prospective_pair_profile import build_prospective_pair_capture_profile
from ov1.execution.s2_capture_profile import (
    FutureInstrumentMetadata,
    OptionInstrumentMetadata,
    ProfileIndexObservation,
)
from ov1.market.deribit import current_market_capture, prospective_capture, public_capture

MISSION_ID = prospective_capture.MISSION_ID
CUTOFF = prospective_capture.DECISION_CUTOFF_UTC
EXPIRY = prospective_capture.TARGET_EXPIRY_UTC
HASH = "a" * 64


@pytest.fixture(autouse=True)
def _isolate_mission_output_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        current_market_capture,
        "_utc_now",
        lambda: (
            (CUTOFF - timedelta(seconds=30))
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z")
        ),
    )
    mission_root = tmp_path / "mission"
    monkeypatch.setattr(
        prospective_capture, "METADATA_PREFLIGHT_OUTPUT_DIR", mission_root / "metadata-preflight"
    )
    monkeypatch.setattr(
        prospective_capture, "DIAGNOSTIC_SESSION_OUTPUT_DIR", mission_root / "capture-session"
    )
    monkeypatch.setattr(
        prospective_capture,
        "DIAGNOSTIC_SESSION_CLAIM_PATH",
        mission_root / "capture-session-reserved.json",
    )


def _option(strike: int, side: str) -> dict[str, object]:
    return {
        "instrument_name": f"BTC_USDC-17OCT26-{strike}-{'C' if side == 'call' else 'P'}",
        "kind": "option",
        "instrument_type": "linear",
        "base_currency": "BTC",
        "quote_currency": "USDC",
        "counter_currency": "USDC",
        "settlement_currency": "USDC",
        "price_index": "btc_usdc",
        "settlement_period": "day",
        "option_type": side,
        "strike": str(strike),
        "expiration_timestamp": int(EXPIRY.timestamp() * 1000),
        "contract_size": "1",
        "min_trade_amount": "0.01",
        "tick_size": "5",
        "tick_size_steps": [{"above_price": "1000", "tick_size": "20"}],
        "state": "open",
        "is_active": True,
    }


def _future() -> dict[str, object]:
    return {
        "instrument_name": "BTC_USDC-17OCT26",
        "kind": "future",
        "instrument_type": "linear",
        "base_currency": "BTC",
        "quote_currency": "USDC",
        "counter_currency": "USDC",
        "settlement_currency": "USDC",
        "price_index": "btc_usdc",
        "settlement_period": "day",
        "expiration_timestamp": int(EXPIRY.timestamp() * 1000),
        "contract_size": "1",
        "min_trade_amount": "0.01",
        "tick_size": "0.5",
        "tick_size_steps": [],
        "state": "open",
        "is_active": True,
    }


def _profile():
    source_session_id = "ov1md-test-session"
    options = tuple(
        OptionInstrumentMetadata(
            instrument_id=f"BTC_USDC-17OCT26-{strike}-{suffix}",
            expiration_utc=EXPIRY,
            strike_usdc_per_btc=Decimal(str(strike)),
            option_type="call" if suffix == "C" else "put",
            is_active=True,
            base_currency="BTC",
            quote_currency="USDC",
            settlement_currency="USDC",
            min_trade_amount_btc=Decimal("0.01"),
            contract_size_btc_per_contract=Decimal("1"),
            available_at_utc=CUTOFF - timedelta(hours=1),
            source_session_id=source_session_id,
            source_record_id="options-response-1",
            source_sequence=1,
            source_record_sha256=HASH,
        )
        for strike in (90_000, 100_000, 110_000)
        for suffix in ("C", "P")
    )
    future = FutureInstrumentMetadata(
        instrument_id="BTC_USDC-17OCT26",
        expiration_utc=EXPIRY,
        is_active=True,
        base_currency="BTC",
        quote_currency="USDC",
        settlement_currency="USDC",
        available_at_utc=CUTOFF - timedelta(hours=1),
        source_session_id=source_session_id,
        source_record_id="future-response-2",
        source_sequence=2,
        source_record_sha256="b" * 64,
    )
    index = ProfileIndexObservation(
        index_name="btc_usdc",
        price_usdc_per_btc=Decimal("100000"),
        exchange_time_utc=CUTOFF - timedelta(hours=2),
        available_at_utc=CUTOFF - timedelta(hours=1),
        source_session_id=source_session_id,
        source_record_id="index-response-3",
        source_sequence=3,
        source_record_sha256="c" * 64,
        source_integrity_valid=True,
        sequence_gap_free=True,
    )
    return build_prospective_pair_capture_profile(
        decision_cutoff_utc=CUTOFF,
        prearm_index_observation=index,
        option_metadata=options,
        future_metadata=(future,),
    )


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.status = 200
        self.reason = "OK"
        self._body = body
        self._cursor = 0

    def getheaders(self) -> list[tuple[str, str]]:
        return [("Content-Length", str(len(self._body)))]

    def read(self, amount: int = -1) -> bytes:
        if self._cursor >= len(self._body):
            return b""
        end = len(self._body) if amount < 0 else min(len(self._body), self._cursor + amount)
        body = self._body[self._cursor : end]
        self._cursor = end
        return body


class _FakeConnection:
    def __init__(self, response_body: bytes) -> None:
        self._response = _FakeResponse(response_body)
        self.sock = None
        self.timeout: float | None = None

    def request(self, method: str, path: str, body: bytes | None = None, headers=None) -> None:
        assert method == "POST"
        assert path.startswith("/api/v2/public/")
        assert body is not None
        assert headers == {"Accept": "application/json", "Content-Type": "application/json"}

    def getresponse(self) -> _FakeResponse:
        return self._response

    def close(self) -> None:
        return None


class _FakeTransport:
    def __init__(self, options: list[dict[str, object]] | None = None) -> None:
        self.options = options or [
            _option(strike, side)
            for strike in (90_000, 100_000, 110_000, 120_000)
            for side in ("call", "put")
        ]
        self.calls: list[tuple[str, dict[str, object]]] = []

    def __call__(self, host, context, timeout_seconds):
        assert host == "www.deribit.com"
        assert context.verify_mode == 2
        assert context.check_hostname is True
        assert timeout_seconds == 20.0

        def respond(method: str, path: str, body: bytes | None, _headers) -> bytes:
            assert body is not None
            request = json.loads(body)
            request_method = request["method"]
            params = request["params"]
            self.calls.append((request_method, params))
            if request_method == "public/get_instruments" and params["kind"] == "option":
                result: object = self.options
            elif request_method == "public/get_instruments" and params["kind"] == "future":
                result = [_future()]
            elif request_method == "public/get_index_price":
                result = {"index_price": 100000.0, "estimated_delivery_price": 100000.0}
            else:
                raise AssertionError(f"unexpected request: {request_method} {params}")
            response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
            return json.dumps(response, separators=(",", ":")).encode()

        holder: dict[str, bytes] = {}

        class _Connection(_FakeConnection):
            def request(
                self, method: str, path: str, body: bytes | None = None, headers=None
            ) -> None:
                holder["body"] = respond(method, path, body, headers)
                self._response = _FakeResponse(holder["body"])

        return _Connection(b"")


def test_metadata_preflight_uses_two_catalog_requests_and_one_index_reference(
    tmp_path: Path,
) -> None:
    transport = _FakeTransport()
    output = prospective_capture.METADATA_PREFLIGHT_OUTPUT_DIR
    receipt = prospective_capture.prepare_diagnostic_profile(output, transport_factory=transport)

    assert receipt["classification"] == "PREPARED_WAITING_OWNER_TRIGGER"
    assert receipt["actual_instrument_list_attempts"] == 2
    assert receipt["actual_index_attempts"] == 1
    assert len(transport.calls) == 3
    assert [call[0] for call in transport.calls] == [
        "public/get_instruments",
        "public/get_instruments",
        "public/get_index_price",
    ]
    profile = prospective_capture.load_prepared_profile(output / "profile.json")
    assert len(profile.option_ids) == 6
    assert len(profile.instrument_ids) == 7
    assert len(profile.candidate_strikes_usdc_per_btc) == 3
    assert profile.future_metadata.instrument_id == "BTC_USDC-17OCT26"
    assert receipt["profile_sha256"] == profile.profile_sha256
    assert profile.prearm_index_observation.exchange_time_utc is None


def test_missing_three_strike_identity_fails_without_index_request(tmp_path: Path) -> None:
    options = [_option(strike, side) for strike in (90_000, 100_000) for side in ("call", "put")]
    transport = _FakeTransport(options)

    receipt = prospective_capture.prepare_diagnostic_profile(
        prospective_capture.METADATA_PREFLIGHT_OUTPUT_DIR, transport_factory=transport
    )

    assert receipt["classification"] == "NO_GO_INSTRUMENTS"
    assert receipt["actual_instrument_list_attempts"] == 2
    assert receipt["actual_index_attempts"] == 0
    assert not (prospective_capture.METADATA_PREFLIGHT_OUTPUT_DIR / "profile.json").exists()


def test_target_metadata_requires_explicit_linear_daily_tick_contract(tmp_path: Path) -> None:
    options = [
        _option(strike, side) for strike in (90_000, 100_000, 110_000) for side in ("call", "put")
    ]
    options[0]["instrument_type"] = "reversed"
    transport = _FakeTransport(options)

    receipt = prospective_capture.prepare_diagnostic_profile(
        prospective_capture.METADATA_PREFLIGHT_OUTPUT_DIR, transport_factory=transport
    )

    assert receipt["classification"] == "NO_GO_INSTRUMENTS"
    assert receipt["actual_instrument_list_attempts"] == 2
    assert receipt["actual_index_attempts"] == 0
    assert "daily BTC_USDC linear" in receipt["failure"]


def test_tick_steps_must_be_well_formed_before_profile_selection(tmp_path: Path) -> None:
    options = [
        _option(strike, side) for strike in (90_000, 100_000, 110_000) for side in ("call", "put")
    ]
    options[0]["tick_size_steps"] = [{"above_price": 1000, "tick_size": 21}]
    transport = _FakeTransport(options)

    receipt = prospective_capture.prepare_diagnostic_profile(
        prospective_capture.METADATA_PREFLIGHT_OUTPUT_DIR, transport_factory=transport
    )

    assert receipt["classification"] == "NO_GO_INSTRUMENTS"
    assert receipt["actual_instrument_list_attempts"] == 2
    assert receipt["actual_index_attempts"] == 0
    assert "multiples of the base tick" in receipt["failure"]


def test_metadata_preflight_output_is_create_only(tmp_path: Path) -> None:
    output = prospective_capture.METADATA_PREFLIGHT_OUTPUT_DIR
    output.mkdir(parents=True)

    with pytest.raises(FileExistsError):
        prospective_capture.prepare_diagnostic_profile(output, transport_factory=_FakeTransport())


def test_metadata_preflight_rejects_an_alternate_output_path(tmp_path: Path) -> None:
    transport = _FakeTransport()
    with pytest.raises(ValueError, match="mission-fixed one-use output directory"):
        prospective_capture.prepare_diagnostic_profile(
            tmp_path / "alternate-metadata", transport_factory=transport
        )
    assert transport.calls == []


def test_response_write_failure_is_reported_as_an_uncertain_reserved_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_response_write(_store: object, _body: bytes) -> tuple[int, str]:
        raise OSError("simulated response write failure")

    monkeypatch.setattr(prospective_capture.CaptureStore, "append_response", fail_response_write)
    receipt = prospective_capture.prepare_diagnostic_profile(
        prospective_capture.METADATA_PREFLIGHT_OUTPUT_DIR,
        transport_factory=_FakeTransport(),
    )

    assert receipt["classification"] == "NO_GO_TECHNICAL_PREFLIGHT"
    assert receipt["actual_instrument_list_attempts"] is None
    assert receipt["reserved_instrument_list_requests"] == 1
    assert receipt["request_attempt_counts_complete"] is False
    assert receipt["retry_allowed"] is False


def test_loaded_profile_rejects_changed_metadata_receipt_artifact(tmp_path: Path) -> None:
    output = prospective_capture.METADATA_PREFLIGHT_OUTPUT_DIR
    prospective_capture.prepare_diagnostic_profile(output, transport_factory=_FakeTransport())
    pack = output / "response-bodies.pack"
    pack.write_bytes(pack.read_bytes() + b"tampered")

    with pytest.raises(ValueError, match="hash mismatch"):
        prospective_capture.load_prepared_profile(output / "profile.json")


def test_profile_must_rebuild_from_hash_bound_raw_catalog_responses(tmp_path: Path) -> None:
    output = prospective_capture.METADATA_PREFLIGHT_OUTPUT_DIR
    prospective_capture.prepare_diagnostic_profile(output, transport_factory=_FakeTransport())
    profile = prospective_capture.load_prepared_profile(output / "profile.json")
    changed_options = (
        replace(profile.option_metadata[0], min_trade_amount_btc=Decimal("0.02")),
        *profile.option_metadata[1:],
    )
    forged_profile = build_prospective_pair_capture_profile(
        decision_cutoff_utc=profile.decision_cutoff_utc,
        prearm_index_observation=profile.prearm_index_observation,
        option_metadata=changed_options,
        future_metadata=(profile.future_metadata,),
    )

    def canonical_json(value: object) -> bytes:
        return (
            json.dumps(
                value,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")

    profile_bytes = canonical_json(prospective_capture.profile_to_document(forged_profile))
    (output / "profile.json").write_bytes(profile_bytes)
    receipt_path = output / "receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["profile_sha256"] = forged_profile.profile_sha256
    receipt["file_hashes"]["profile.json"] = hashlib.sha256(profile_bytes).hexdigest()
    receipt_bytes = canonical_json(receipt)
    receipt_path.write_bytes(receipt_bytes)
    (output / "receipt.sha256").write_text(
        f"{hashlib.sha256(receipt_bytes).hexdigest()}  receipt.json\n", encoding="ascii"
    )

    with pytest.raises(ValueError, match="do not reproduce from hash-bound raw responses"):
        prospective_capture.load_prepared_profile(output / "profile.json")


def test_manual_start_window_and_one_use_directory_fail_closed(tmp_path: Path) -> None:
    assert (
        prospective_capture.owner_start_window_state(CUTOFF - timedelta(seconds=61))
        == "WAITING_FOR_AUTHORIZED_START_WINDOW"
    )
    assert (
        prospective_capture.owner_start_window_state(CUTOFF - timedelta(seconds=30))
        == "START_WINDOW_OPEN"
    )
    assert prospective_capture.owner_start_window_state(CUTOFF) == "MISSED_AUTHORIZED_CUTOFF"

    output = prospective_capture.DIAGNOSTIC_SESSION_OUTPUT_DIR
    marker = prospective_capture.reserve_one_session_output(
        output,
        owner_confirmation="START OV1 DIAGNOSTIC SESSION 001",
        start_observed_at_utc=CUTOFF - timedelta(seconds=30),
    )
    assert marker.is_file()
    assert json.loads(marker.read_text())["owner_identity_cryptographically_verified"] is False
    with pytest.raises(ValueError, match="mission-fixed one-use output directory"):
        prospective_capture.reserve_one_session_output(
            tmp_path / "alternate-session",
            owner_confirmation="START OV1 DIAGNOSTIC SESSION 001",
            start_observed_at_utc=CUTOFF - timedelta(seconds=30),
        )
    with pytest.raises(FileExistsError):
        prospective_capture.reserve_one_session_output(
            output,
            owner_confirmation="START OV1 DIAGNOSTIC SESSION 001",
            start_observed_at_utc=CUTOFF - timedelta(seconds=30),
        )


def test_manual_start_requires_exact_confirmation_and_window(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="exact owner confirmation"):
        prospective_capture.reserve_one_session_output(
            tmp_path / "bad-confirmation",
            owner_confirmation="yes",
            start_observed_at_utc=CUTOFF - timedelta(seconds=30),
        )
    with pytest.raises(ValueError, match="outside the authorized"):
        prospective_capture.reserve_one_session_output(
            tmp_path / "late-start",
            owner_confirmation="START OV1 DIAGNOSTIC SESSION 001",
            start_observed_at_utc=CUTOFF,
        )


def test_profile_document_rebuilds_deterministically() -> None:
    profile = _profile()
    document = prospective_capture.profile_to_document(profile)

    rebuilt = prospective_capture._profile_from_document(document)

    assert rebuilt.profile_sha256 == profile.profile_sha256
    assert rebuilt.option_ids == profile.option_ids
    assert rebuilt.channels == profile.channels


def test_profile_document_rejects_extra_or_changed_fields() -> None:
    document = prospective_capture.profile_to_document(_profile())
    changed = dict(document)
    changed["extra_channel"] = "ticker.BTC_USDC-PERPETUAL.100ms"

    with pytest.raises(ValueError, match="unexpected fields"):
        prospective_capture._profile_from_document(changed)


def test_prearm_index_without_exchange_time_cannot_qualify_as_fresh_cutoff_evidence() -> None:
    profile = _profile()
    untimed_index = replace(profile.prearm_index_observation, exchange_time_utc=None)

    with pytest.raises(prospective_pair_profile.ProspectivePairError):
        prospective_pair_profile._latest_index_observation(
            (untimed_index,), cutoff=CUTOFF, expected_session=untimed_index.source_session_id
        )


def test_one_shot_session_seals_and_normalizes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _profile()

    async def fake_receiver(writer, _profile, *, deadline, stop_event=None):
        assert deadline > 0
        assert stop_event is None
        continuity_id = "continuity-000"
        connection_id = "ws-test"
        writer.append_lifecycle(
            "CONNECTING",
            details={"endpoint_class": "PRODUCTION_PUBLIC_READ_ONLY", "attempt": 0},
            continuity_id=continuity_id,
            connection_id=connection_id,
        )
        writer.append_lifecycle(
            "CONNECTED",
            details={"endpoint_class": "PRODUCTION_PUBLIC_READ_ONLY"},
            continuity_id=continuity_id,
            connection_id=connection_id,
        )
        request_text = public_capture.build_public_ws_request(
            "public/subscribe",
            {"channels": list(_profile.channels)},
            allowed_channels=_profile.channels,
            request_id=1,
        )
        request = writer.append_outbound_request(
            method="public/subscribe",
            raw_request_text=request_text,
            transport="websocket",
            continuity_id=continuity_id,
            connection_id=connection_id,
        )

        def record_frame(message: dict[str, object], channel: str) -> None:
            raw_text = json.dumps(message, separators=(",", ":"))
            received_at = datetime.now(UTC) + timedelta(seconds=1)
            monotonic_received = 1.0 if channel == "public/subscribe" else 2.0
            public_capture._append_websocket_frame_envelope(
                writer,
                raw_frame_bytes=raw_text.encode("utf-8"),
                frame_encoding="utf-8",
                subscription_request_id=1,
                subscription_request_record_sequence=request.record_sequence,
                received_at=received_at,
                received_monotonic=monotonic_received,
                request_send_started_monotonic=0.1,
                request_send_completed_monotonic=0.2,
                continuity_id=continuity_id,
                connection_id=connection_id,
            )
            writer.append_market_message(
                raw_payload_text=raw_text,
                channel_or_method=channel,
                transport="websocket",
                received_time=received_at,
                continuity_id=continuity_id,
                connection_id=connection_id,
                received_monotonic_seconds=monotonic_received,
            )

        record_frame(
            {"jsonrpc": "2.0", "id": 1, "result": list(_profile.channels)},
            "public/subscribe",
        )
        index_received_at = datetime.now(UTC)
        record_frame(
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {
                    "channel": "deribit_price_index.btc_usdc",
                    "data": {
                        "index_name": "btc_usdc",
                        "index_price": 100000,
                        "timestamp": int(index_received_at.timestamp() * 1000),
                    },
                },
            },
            "deribit_price_index.btc_usdc",
        )
        return True, True, None

    monkeypatch.setattr(
        prospective_capture, "receive_public_prospective_pair_stream", fake_receiver
    )
    outcome = asyncio.run(
        prospective_capture.capture_prepared_profile_once(
            output_root=tmp_path,
            profile=profile,
            duration_seconds=1,
        )
    )

    assert outcome.status == "RAW_CAPTURE_SEALED_NORMALIZED", outcome
    assert outcome.manifest_sha256 is not None
    assert outcome.normalized_record_count > 0
    assert outcome.finalization_state == "SEALED_NORMALIZED"
