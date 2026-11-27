from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from ov1.accounting.paper_ledger import PaperJournal
from ov1.execution.eth_usdc_options_paper import EthUsdcPaperSettings
from ov1.market.deribit.eth_usdc_options import BoundedDeribitPublicRpc
from tools.ov1_eth_usdc_options_public_paper_cycle_004 import (
    MISSION_ID,
    REPOSITORY_ROOT,
    run_public_cycle,
)

NOW = datetime.now(UTC)
EXPIRY_MS = int(datetime(2026, 11, 6, 8, 0, tzinfo=UTC).timestamp() * 1000)


def _instrument_row() -> dict[str, object]:
    return {
        "instrument_name": "ETH_USDC-6NOV26-2420-C",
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
        "expiration_timestamp": EXPIRY_MS,
        "contract_size": "1",
        "min_trade_amount": "0.1",
        "tick_size": "0.2",
        "tick_size_steps": [{"above_price": "50", "tick_size": "1"}],
        "taker_commission": "0.0003",
    }


class _Response:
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
        pass


class _FakeDeribit:
    def __init__(self, freeze_path: Path):
        self.freeze_path = freeze_path
        self.calls: list[str] = []
        self.time_calls = 0

    def opener_factory(self, *_handlers):
        outer = self

        class _Opener:
            def open(self, request, timeout: float):
                assert request.get_method() == "POST"
                assert request.headers.get("Content-type") == "application/json"
                assert 0 < timeout <= 30
                parts = urlsplit(request.full_url)
                method = parts.path.rsplit("/", 1)[-1]
                request_payload = json.loads(request.data.decode("utf-8"))
                assert request_payload["jsonrpc"] == "2.0"
                assert request_payload["method"] == f"public/{method}"
                params = request_payload["params"]
                outer.calls.append(method)
                if method == "get_instruments":
                    assert params == {"currency": "USDC", "kind": "option", "expired": False}
                    result: object = [_instrument_row()]
                elif method == "get_index_price":
                    result = {"index_price": "2286.46", "estimated_delivery_price": "2286.46"}
                elif method == "get_time":
                    outer.time_calls += 1
                    result = int(datetime.now(UTC).timestamp() * 1000)
                elif method == "get_instrument":
                    assert outer.freeze_path.exists()
                    result = _instrument_row()
                elif method == "get_order_book":
                    assert outer.freeze_path.exists()
                    result = {
                        "instrument_name": "ETH_USDC-6NOV26-2420-C",
                        "state": "open",
                        "timestamp": int(datetime.now(UTC).timestamp() * 1000),
                        "change_id": 12345,
                        "bids": [["3.0", "1"]],
                        "asks": [["3.8", "1"]],
                        "best_bid_price": "3.0",
                        "best_ask_price": "3.8",
                    }
                else:
                    raise AssertionError(f"unexpected endpoint: {method}")
                server_time_us = int(datetime.now(UTC).timestamp() * 1_000_000)
                body = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": request_payload["id"],
                        "result": result,
                        "usIn": server_time_us,
                        "usOut": server_time_us + 100,
                    },
                    separators=(",", ":"),
                ).encode("utf-8")
                return _Response(body)

        return _Opener()


def _client(
    fake: _FakeDeribit,
    *,
    prior_request_count: int = 0,
    prior_response_body_bytes: int = 0,
) -> BoundedDeribitPublicRpc:
    return BoundedDeribitPublicRpc(
        timeout_seconds=10,
        capture_raw=False,
        prior_request_count=prior_request_count,
        prior_response_body_bytes=prior_response_body_bytes,
        opener_factory=fake.opener_factory,
        clock=lambda: datetime.now(UTC),
    )


def test_one_shot_cycle_records_no_trade_and_risk_with_six_fake_gets(tmp_path: Path) -> None:
    output_dir = tmp_path / "cycle-004"
    fake = _FakeDeribit(output_dir / "candidate-freeze.json")
    client = _client(fake)

    result = run_public_cycle(
        output_dir,
        settings=EthUsdcPaperSettings(),
        owner_authorization_confirmed=True,
        client=client,
        now_utc=NOW,
    )

    assert fake.calls == [
        "get_instruments",
        "get_index_price",
        "get_time",
        "get_instrument",
        "get_order_book",
        "get_time",
    ]
    assert result["mission_id"] == MISSION_ID
    assert result["decision"] == "NO_TRADE"
    assert result["reason"] == "NO_INDEPENDENT_STRATEGY_SIGNAL"
    assert result["paper_fill_count"] == 0
    assert result["private_api_calls"] == 0
    assert result["exchange_order_attempts"] == 0
    assert result["paid_spend_usd"] == "0"
    assert result["resource_usage"]["request_count"] == 6
    assert result["resource_usage"]["response_body_bytes"] == client.total_body_bytes
    assert Decimal(result["risk"]["risk_load_usdc"]) == Decimal("0.470")
    assert Decimal(result["risk"]["risk_headroom_usdc"]) == Decimal("4.530")
    assert result["risk"]["effective_fee_status"] == "UNKNOWN"
    assert result["market_snapshot"]["book_continuity_state"] == "UNPROVEN_SINGLE_REST_SNAPSHOT"
    assert all(
        item["http_status"] == 200 and item["body_complete"]
        for item in result["market_snapshot"]["request_receipts"]
    )

    frozen = json.loads((output_dir / "candidate-freeze.json").read_text(encoding="utf-8"))
    assert frozen["mission_id"] == MISSION_ID
    assert frozen["option_price_inspected_before_freeze"] is False
    evidence = json.loads((output_dir / "decision-evidence.json").read_text(encoding="utf-8"))
    evidence_payload = evidence["payload"]
    encoded = (json.dumps(evidence_payload, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()
    assert evidence["payload_sha256"] == hashlib.sha256(encoded).hexdigest()
    journal_snapshot = PaperJournal.read_only_snapshot(output_dir / "paper-journal.sqlite3")
    assert journal_snapshot.status == "AVAILABLE"
    assert journal_snapshot.state is not None
    assert journal_snapshot.state.cash_balance == Decimal("100")
    assert journal_snapshot.state.position_quantity == Decimal("0")
    assert journal_snapshot.state.realized_pnl == Decimal("0")
    assert journal_snapshot.state.fees_paid == Decimal("0")
    assert not any(event.event_type == "PAPER_BUY_OPEN" for event in journal_snapshot.events)
    assert (output_dir / "report.md").is_file()
    assert (output_dir / "SHA256SUMS.txt").is_file()
    assert REPOSITORY_ROOT not in output_dir.resolve().parents


def test_one_shot_requires_exact_owner_confirmation_before_creating_output_or_requesting(tmp_path: Path) -> None:
    output_dir = tmp_path / "blocked"
    fake = _FakeDeribit(output_dir / "candidate-freeze.json")

    with pytest.raises(ValueError, match="owner authorization confirmation"):
        run_public_cycle(
            output_dir,
            settings=EthUsdcPaperSettings(),
            owner_authorization_confirmed=False,
            client=_client(fake),
            now_utc=NOW,
        )

    assert fake.calls == []
    assert not output_dir.exists()


def test_engineering_probe_requires_environment_enablement_before_any_request(tmp_path: Path) -> None:
    output_dir = tmp_path / "probe-blocked"
    fake = _FakeDeribit(output_dir / "candidate-freeze.json")

    with pytest.raises(ValueError, match="both the environment gate"):
        run_public_cycle(
            output_dir,
            settings=EthUsdcPaperSettings(probe_enabled=False),
            owner_authorization_confirmed=True,
            engineering_probe_requested=True,
            client=_client(fake),
            now_utc=NOW,
        )

    assert fake.calls == []
    assert not output_dir.exists()


def test_corrected_transport_counts_prior_failed_inventory_attempt_in_same_limits(tmp_path: Path) -> None:
    prior_path = tmp_path / "prior-stop-receipt.json"
    prior_payload = {
        "mission_id": MISSION_ID,
        "outcome": "STOPPED",
        "error_type": "EthUsdcPublicDataError",
        "error": "JSON-RPC response envelope did not match the query-string GET contract",
        "request_count": 1,
        "response_body_bytes": 2_597_051,
        "requests": [
            {
                "sequence": 1,
                "method": "public/get_instruments",
                "params": {"currency": "USDC", "expired": False, "kind": "option"},
                "request_url": "https://www.deribit.com/api/v2/public/get_instruments?currency=USDC&expired=false&kind=option",
                "requested_at_utc": "2026-11-04T04:31:43.466355Z",
                "received_at_utc": "2026-11-04T04:31:44.174464Z",
                "http_status": 200,
                "body_bytes": 2_597_051,
                "complete": True,
                "body_sha256": "bc701026e0863607c7e70708771c845b3b4f56dabdd5da6788af7406a8e0cad9",
                "content_encoding": "identity",
                "content_type": "application/json",
                "redirect_followed": False,
                "retry_count": 0,
                "error_code": "PUBLIC_GET_FAILED",
            }
        ],
        "no_retry": True,
        "no_redirect": True,
        "paper_decision_recorded": False,
    }
    encoded_prior = (json.dumps(prior_payload, sort_keys=True, indent=2) + "\n").encode("utf-8")
    prior_path.write_text(
        json.dumps(
            {
                "payload": prior_payload,
                "payload_sha256": hashlib.sha256(encoded_prior).hexdigest(),
            },
            sort_keys=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    output_dir = tmp_path / "cycle-004-corrected"
    fake = _FakeDeribit(output_dir / "candidate-freeze.json")
    client = _client(fake, prior_request_count=1, prior_response_body_bytes=2_597_051)
    result = run_public_cycle(
        output_dir,
        settings=EthUsdcPaperSettings(),
        owner_authorization_confirmed=True,
        prior_stop_receipt=prior_path,
        client=client,
        now_utc=NOW,
    )

    assert result["decision"] == "NO_TRADE"
    assert result["resource_usage"]["request_count"] == 7
    assert result["resource_usage"]["prior_failed_attempt_count"] == 1
    assert result["resource_usage"]["response_body_bytes"] == client.total_body_bytes
    receipts = result["market_snapshot"]["request_receipts"]
    assert len(receipts) == 7
    assert [item["sequence"] for item in receipts] == list(range(1, 8))
    assert all(item["body_complete"] for item in receipts)
    assert result["market_snapshot"]["prior_attempt"]["disposition"].startswith("COMPLETE_HTTP_200")
