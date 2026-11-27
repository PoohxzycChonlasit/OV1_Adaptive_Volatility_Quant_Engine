from __future__ import annotations

import hashlib
import http.client as http_client
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ov1.market.deribit.contract_fee_source_capture import (
    APPROVED_PAGE_URLS,
    EXACT_INSTRUMENT_URL,
    FALLBACK_INSTRUMENTS_URL,
    INSTRUMENT_NAME,
    MAX_GET_ATTEMPTS,
    CaptureError,
    DirectHttpsGetTransport,
    RawGetResponse,
    SourceCaptureRunner,
)

START = datetime(2026, 11, 9, 12, 0, tzinfo=UTC)


def _row(**changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "instrument_name": INSTRUMENT_NAME,
        "instrument_id": 12345,
        "state": "open",
        "is_active": True,
        "kind": "option",
        "instrument_type": "linear",
        "base_currency": "ETH",
        "quote_currency": "USDC",
        "counter_currency": "USDC",
        "settlement_currency": "USDC",
        "price_index": "eth_usdc",
        "option_type": "call",
        "strike": 2420,
        "expiration_timestamp": 1794384000000,
        "contract_size": 1,
        "min_trade_amount": 0.1,
        "tick_size": 0.2,
        "tick_size_steps": [{"above_price": 50, "tick_size": 1}],
        "taker_commission": 0.0003,
    }
    row.update(changes)
    return row


def _json_response(
    result: object | None = None,
    *,
    error: dict[str, object] | None = None,
    status: int = 200,
    started: datetime = START,
) -> RawGetResponse:
    payload: dict[str, object] = {"jsonrpc": "2.0"}
    if error is not None:
        payload["error"] = error
    else:
        payload["result"] = result
    return RawGetResponse(
        status=status,
        body=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        headers=(("content-type", "application/json"),),
        request_started_utc=started,
        response_received_utc=started + timedelta(milliseconds=5),
        complete=True,
    )


class FakeTransport:
    def __init__(self, responses: list[RawGetResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, int, int]] = []

    def get(self, url: str, *, response_cap_bytes: int, timeout_seconds: int) -> RawGetResponse:
        self.calls.append((url, response_cap_bytes, timeout_seconds))
        if not self.responses:
            raise AssertionError("unexpected extra GET attempt")
        return self.responses.pop(0)


def _page_response(index: int) -> RawGetResponse:
    return RawGetResponse(
        status=200,
        body=f"<html>approved page {index}</html>".encode(),
        headers=(("content-type", "text/html"),),
        request_started_utc=START + timedelta(seconds=index),
        response_received_utc=START + timedelta(seconds=index, milliseconds=10),
        complete=True,
    )


def _parser_status(result: dict[str, object]) -> object:
    validation = result["existing_parser_validation"]
    assert type(validation) is dict
    return validation["status"]


def test_exact_instrument_capture_uses_four_gets_and_preserves_raw_bytes(tmp_path: Path) -> None:
    row = _row()
    responses = [_page_response(i) for i in range(3)] + [_json_response(row)]
    transport = FakeTransport(responses)

    result = SourceCaptureRunner(transport=transport).run(tmp_path / "capture")

    assert result["public_get_attempts"] == 4
    assert result["fallback_used"] is False
    assert result["metadata_status"] == "AVAILABLE"
    assert _parser_status(result) == "PASS"
    assert [call[0] for call in transport.calls] == [
        *APPROVED_PAGE_URLS.values(),
        EXACT_INSTRUMENT_URL,
    ]
    receipt = json.loads((tmp_path / "capture" / "requests.json").read_text())
    assert receipt["attempt_count"] == 4
    assert receipt["retries"] == receipt["redirects_followed"] == 0
    for request in receipt["requests"]:
        body = (tmp_path / "capture" / request["raw_body_path"]).read_bytes()
        assert request["raw_body_sha256"] == hashlib.sha256(body).hexdigest()
        assert request["http_status"] == 200
        assert request["request_started_utc"].endswith("Z")
        assert request["response_received_utc"].endswith("Z")


def test_fallback_is_conditional_and_fills_only_the_fifth_get(tmp_path: Path) -> None:
    responses = [_page_response(i) for i in range(3)]
    responses.append(_json_response(error={"code": 11050, "message": "instrument unavailable"}))
    responses.append(_json_response([_row()]))
    transport = FakeTransport(responses)

    result = SourceCaptureRunner(transport=transport).run(tmp_path / "capture")

    assert len(transport.calls) == MAX_GET_ATTEMPTS == 5
    assert transport.calls[-1][0] == FALLBACK_INSTRUMENTS_URL
    assert result["fallback_used"] is True
    assert result["metadata_status"] == "AVAILABLE"
    assert _parser_status(result) == "PASS"


def test_complete_metadata_that_disagrees_with_model_does_not_trigger_fallback(
    tmp_path: Path,
) -> None:
    responses = [_page_response(i) for i in range(3)]
    responses.append(_json_response(_row(contract_size=0.5)))
    transport = FakeTransport(responses)

    result = SourceCaptureRunner(transport=transport).run(tmp_path / "capture")

    assert len(transport.calls) == 4
    assert result["fallback_used"] is False
    assert result["metadata_status"] == "AVAILABLE"
    assert _parser_status(result) == "REJECTED"


def test_redirect_status_is_recorded_and_not_followed(tmp_path: Path) -> None:
    redirect = RawGetResponse(
        status=302,
        body=b"redirect body",
        headers=(("location", "https://elsewhere.invalid"),),
        request_started_utc=START,
        response_received_utc=START + timedelta(milliseconds=1),
        complete=True,
    )
    transport = FakeTransport(
        [redirect, _page_response(1), _page_response(2), _json_response(_row())]
    )

    result = SourceCaptureRunner(transport=transport).run(tmp_path / "capture")

    receipt = json.loads((tmp_path / "capture" / "requests.json").read_text())
    assert transport.calls[0][0] == next(iter(APPROVED_PAGE_URLS.values()))
    assert receipt["requests"][0]["http_status"] == 302
    assert receipt["requests"][0]["raw_body_sha256"] == hashlib.sha256(b"redirect body").hexdigest()
    assert len(transport.calls) == 4
    assert result["metadata_status"] == "AVAILABLE"


def test_existing_output_directory_prevents_a_second_capture_run(tmp_path: Path) -> None:
    output = tmp_path / "capture"
    output.mkdir()
    transport = FakeTransport([])

    with pytest.raises(CaptureError, match="already exists"):
        SourceCaptureRunner(transport=transport).run(output)

    assert transport.calls == []


def test_real_transport_issues_one_exact_get_and_preserves_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = b"<html>source page</html>"

    class FakeResponse:
        status = 200

        def getheaders(self) -> list[tuple[str, str]]:
            return [
                ("Content-Type", "text/html"),
                ("Content-Length", str(len(body))),
                ("Set-Cookie", "must-not-be-retained"),
            ]

        def getheader(self, name: str) -> str | None:
            return next(
                (value for key, value in self.getheaders() if key.lower() == name.lower()),
                None,
            )

        def read(self, count: int) -> bytes:
            nonlocal body
            result, body = body[:count], body[count:]
            return result

    class FakeConnection:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.sock = None
            self.request_args: tuple[object, ...] | None = None
            self.response = FakeResponse()
            self.closed = False

        def request(self, *args: object, **kwargs: object) -> None:
            self.request_args = (*args, kwargs)

        def getresponse(self) -> FakeResponse:
            return self.response

        def close(self) -> None:
            self.closed = True

    connections: list[FakeConnection] = []

    def make_connection(*args: object, **kwargs: object) -> FakeConnection:
        connection = FakeConnection(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(http_client, "HTTPSConnection", make_connection)
    response = DirectHttpsGetTransport().get(
        next(iter(APPROVED_PAGE_URLS.values())),
        response_cap_bytes=1024,
        timeout_seconds=15,
    )

    assert len(connections) == 1
    assert connections[0].request_args is not None
    assert connections[0].request_args[0] == "GET"
    assert connections[0].request_args[1] == "/hc/en-us/articles/31424932728093-Linear-USDC-Options"
    assert response.status == 200
    assert response.body == b"<html>source page</html>"
    assert response.complete is True
    assert ("set-cookie", "must-not-be-retained") not in response.headers
    assert connections[0].closed is True


def test_real_transport_rejects_unapproved_endpoint_before_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden_connection(*args: object, **kwargs: object) -> object:
        raise AssertionError("unapproved URL must not create a connection")

    monkeypatch.setattr(http_client, "HTTPSConnection", forbidden_connection)
    with pytest.raises(CaptureError, match="approved source list"):
        DirectHttpsGetTransport().get(
            "https://www.deribit.com/api/v2/private/get_account_summary",
            response_cap_bytes=100,
            timeout_seconds=15,
        )
