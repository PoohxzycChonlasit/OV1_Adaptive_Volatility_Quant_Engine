from __future__ import annotations

import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any, Protocol
from urllib.parse import urlsplit

from ov1.accounting.paper_ledger import (
    PaperJournalError,
    PaperJournalIntegrityError,
    PaperJournalSnapshot,
)
from ov1.execution.paper import (
    SYNTHETIC_FIXTURE_LABEL,
    SYNTHETIC_LONG_CALL_INSTRUMENT,
    SYNTHETIC_LONG_PUT_INSTRUMENT,
)

from .supervisor import RuntimeOperationError

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_ACTIONS = {
    "/api/control/start": "start",
    "/api/control/pause": "pause",
    "/api/control/resume": "resume",
    "/api/control/stop": "stop",
    "/api/control/restart": "restart",
    "/api/control/emergency-stop": "emergency_stop",
}


class RuntimeControlTarget(Protocol):
    def status(self) -> dict[str, object]: ...

    def read_synthetic_paper_journal(self) -> tuple[dict[str, object], PaperJournalSnapshot]: ...

    def recent_errors(self, limit: int = 50) -> list[dict[str, str]]: ...

    def start(self) -> None: ...

    def pause(self) -> None: ...

    def resume(self) -> None: ...

    def stop(self) -> None: ...

    def restart(self) -> None: ...

    def emergency_stop(self) -> None: ...


def _is_local_host(value: str, expected_port: int) -> bool:
    try:
        parsed = urlsplit(f"//{value}")
        return (
            parsed.hostname in _LOCAL_HOSTS
            and parsed.username is None
            and parsed.password is None
            and parsed.path == ""
            and (parsed.port is None or parsed.port == expected_port)
        )
    except ValueError:
        return False


def _paper_journal_payload(supervisor: RuntimeControlTarget) -> dict[str, object]:
    runtime_status = supervisor.status()
    payload: dict[str, object] = {
        "classification": SYNTHETIC_FIXTURE_LABEL,
        "mode": "NO_TRADE",
        "currency": "USDC",
        "emergency_stop_latched": runtime_status["emergency_stop_latched"],
        "journal_status": "UNAVAILABLE",
        "initial_cash_usdc": None,
        "canonical_capital_tier": "UNKNOWN",
        "canonical_capital_tier_reason": (
            "Canonical tiers are USD-denominated; no USDC/USD conversion is configured. "
            "No risk budget is inferred."
        ),
        "cash_balance": None,
        "equity_usdc": None,
        "equity_status": "UNKNOWN",
        "open_positions": [],
        "realized_fixture_pnl": None,
        "synthetic_fees": None,
        "settlement_status": "UNKNOWN",
        "event_history": [],
    }
    try:
        runtime_status, snapshot = supervisor.read_synthetic_paper_journal()
        payload["emergency_stop_latched"] = runtime_status["emergency_stop_latched"]
    except PaperJournalIntegrityError:
        payload["emergency_stop_latched"] = supervisor.status()["emergency_stop_latched"]
        payload["journal_status"] = "CORRUPT"
        payload["error"] = "paper journal integrity verification failed"
        return payload
    except (PaperJournalError, OSError, sqlite3.Error):
        payload["emergency_stop_latched"] = supervisor.status()["emergency_stop_latched"]
        payload["error"] = "paper journal is unavailable"
        return payload

    payload["journal_status"] = snapshot.status
    if snapshot.state is None:
        return payload

    state = snapshot.state
    payload["initial_cash_usdc"] = format(state.initial_cash, "f")
    payload["cash_balance"] = format(state.cash_balance, "f")
    payload["equity_usdc"] = (
        format(state.equity_usdc, "f") if state.equity_usdc is not None else None
    )
    payload["equity_status"] = (
        "KNOWN_CASH_WHILE_FLAT"
        if state.equity_usdc is not None
        else "UNKNOWN_OPEN_POSITION_LIQUIDATION_VALUE"
    )
    payload["realized_fixture_pnl"] = format(state.realized_pnl, "f")
    payload["synthetic_fees"] = format(state.fees_paid, "f")
    payload["settlement_status"] = (
        "SETTLED" if state.settlement_identity is not None else "NOT_SETTLED"
    )
    if state.position_quantity != 0:
        contract = state.option_contract
        payload["open_positions"] = [
            {
                "instrument": (
                    SYNTHETIC_LONG_PUT_INSTRUMENT
                    if contract is not None and contract.option_type == "put"
                    else SYNTHETIC_LONG_CALL_INSTRUMENT
                ),
                "quantity": format(state.position_quantity, "f"),
                "cost_basis": format(state.cost_basis, "f"),
                "currency": "USDC",
                "provenance": SYNTHETIC_FIXTURE_LABEL,
                "option_type": contract.option_type if contract is not None else "UNKNOWN",
                "strike_usdc_per_btc": (
                    format(contract.strike_usdc_per_btc, "f") if contract is not None else None
                ),
                "expiry_utc": (
                    contract.expiry_utc.isoformat().replace("+00:00", "Z")
                    if contract is not None
                    else None
                ),
                "liquidation_value_usdc": None,
                "valuation_status": "UNKNOWN_NO_EXECUTABLE_LIQUIDATION_VALUATION",
            }
        ]
    event_history: list[dict[str, object]] = []
    for event in snapshot.events:
        event_history.append(
            {
                "sequence": event.sequence,
                "event_type": event.event_type,
                "occurred_at_utc": event.occurred_at_utc,
                "session_id": event.session_id,
                "command_id": event.command_id,
                "payload": json.loads(event.payload_json),
                "event_hash": event.event_hash,
            }
        )
    payload["event_history"] = event_history
    return payload


class RuntimeControlServer:
    """Loopback-only status/control API and static owner control page."""

    def __init__(
        self,
        supervisor: RuntimeControlTarget,
        *,
        host: str = "127.0.0.1",
        port: int = 8765,
    ) -> None:
        if host != "127.0.0.1":
            raise ValueError("runtime control server must bind to 127.0.0.1")
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("runtime API port must be between 0 and 65535")
        self.supervisor = supervisor
        owner = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "OV1Local/1"
            sys_version = ""

            def log_message(self, _format: str, *_args: Any) -> None:
                return

            def _send(self, status: int, payload: object, content_type: str) -> None:
                if content_type == "application/json":
                    body = json.dumps(
                        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
                    ).encode("utf-8")
                elif isinstance(payload, str):
                    body = payload.encode("utf-8")
                else:
                    raise TypeError("unsupported HTTP response body")
                self.send_response(status)
                self.send_header("Content-Type", f"{content_type}; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                    "style-src 'self' 'unsafe-inline'; connect-src 'self'",
                )
                self.end_headers()
                self.wfile.write(body)

            def _host_is_local(self) -> bool:
                return _is_local_host(self.headers.get("Host", ""), owner.httpd.server_port)

            def _origin_is_same_local_origin(self) -> bool:
                origin = self.headers.get("Origin")
                if origin is None:
                    return True
                try:
                    parsed = urlsplit(origin)
                    host_header = self.headers.get("Host", "").lower()
                    return (
                        parsed.scheme == "http"
                        and parsed.netloc.lower() == host_header
                        and _is_local_host(parsed.netloc, owner.httpd.server_port)
                        and parsed.path == ""
                        and not parsed.query
                        and not parsed.fragment
                    )
                except ValueError:
                    return False

            def do_GET(self) -> None:
                if not self._host_is_local():
                    self._send(403, {"error": "local Host required"}, "application/json")
                    return
                if self.path == "/":
                    page = (
                        files("ov1.runtime")
                        .joinpath("control_center.html")
                        .read_text(encoding="utf-8")
                    )
                    self._send(200, page, "text/html")
                elif self.path == "/control-room":
                    page = (
                        files("ov1.runtime")
                        .joinpath("control_room.html")
                        .read_text(encoding="utf-8")
                    )
                    self._send(200, page, "text/html")
                elif self.path == "/api/control-room":
                    reader = getattr(owner.supervisor, "read_control_room", None)
                    if not callable(reader):
                        self._send(
                            503,
                            {
                                "schema_version": "ov1.control_room.v1",
                                "status": "UNAVAILABLE",
                                "error": "read-only Control Room adapter is unavailable",
                            },
                            "application/json",
                        )
                        return
                    try:
                        payload = reader()
                    except (OSError, sqlite3.Error, ValueError):
                        self._send(
                            503,
                            {
                                "schema_version": "ov1.control_room.v1",
                                "status": "UNAVAILABLE",
                                "error": "local Control Room evidence could not be read",
                            },
                            "application/json",
                        )
                        return
                    self._send(200, payload, "application/json")
                elif self.path == "/api/status":
                    self._send(200, owner.supervisor.status(), "application/json")
                elif self.path == "/api/paper":
                    payload = _paper_journal_payload(owner.supervisor)
                    paper_status = (
                        503
                        if payload["journal_status"] in {"CORRUPT", "UNAVAILABLE"}
                        else 200
                    )
                    self._send(paper_status, payload, "application/json")
                elif self.path == "/api/health":
                    status = owner.supervisor.status()
                    state = status["state"]
                    age = status["market_data_age_seconds"]
                    freshness_limit = status["market_data_freshness_limit_seconds"]
                    ready = (
                        state == "RUNNING"
                        and status["market_data_source"] == "DERIBIT_PUBLIC_TEST_HTTP"
                        and status["market_data_status"] == "FRESH"
                        and isinstance(age, (int, float))
                        and isinstance(freshness_limit, (int, float))
                        and age <= freshness_limit
                    )
                    healthy = state != "DEGRADED" and status["market_data_status"] not in {
                        "UNAVAILABLE",
                        "STALE",
                    }
                    self._send(
                        200,
                        {
                            "api_reachable": True,
                            "healthy": healthy,
                            "ready": ready,
                            "state": state,
                            "mode": status["mode"],
                        },
                        "application/json",
                    )
                elif self.path == "/api/errors":
                    self._send(
                        200,
                        {"errors_and_warnings": owner.supervisor.recent_errors()},
                        "application/json",
                    )
                else:
                    self._send(404, {"error": "not found"}, "application/json")

            def do_POST(self) -> None:
                if not self._host_is_local() or not self._origin_is_same_local_origin():
                    self._send(
                        403, {"error": "same-origin loopback request required"}, "application/json"
                    )
                    return
                if self.path == "/api/shutdown":
                    try:
                        owner.supervisor.stop()
                    except RuntimeOperationError as exc:
                        self._send(
                            409,
                            {"error": str(exc), "status": owner.supervisor.status()},
                            "application/json",
                        )
                        return
                    self._send(
                        200,
                        {"shutdown": "REQUESTED", "state": owner.supervisor.status()["state"]},
                        "application/json",
                    )
                    threading.Thread(
                        target=owner.httpd.shutdown,
                        name="ov1-control-api-shutdown",
                        daemon=True,
                    ).start()
                    return
                action = _ACTIONS.get(self.path)
                if action is None:
                    self._send(404, {"error": "not found"}, "application/json")
                    return
                if self.headers.get("Content-Length", "0") not in {"0", ""}:
                    self._send(400, {"error": "request body is not supported"}, "application/json")
                    return
                try:
                    getattr(owner.supervisor, action)()
                except RuntimeOperationError as exc:
                    self._send(
                        409,
                        {"error": str(exc), "status": owner.supervisor.status()},
                        "application/json",
                    )
                    return
                self._send(200, owner.supervisor.status(), "application/json")

        self.httpd = ThreadingHTTPServer((host, port), Handler)
        self.httpd.daemon_threads = True
        self._thread: threading.Thread | None = None

    @property
    def host(self) -> str:
        return str(self.httpd.server_address[0])

    @property
    def port(self) -> int:
        return int(self.httpd.server_address[1])

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def start_background(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            raise RuntimeError("runtime HTTP server is already running")
        self._thread = threading.Thread(
            target=self.httpd.serve_forever, name="ov1-control-api", daemon=True
        )
        self._thread.start()

    def serve_forever(self) -> None:
        self.httpd.serve_forever()

    def close(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self.httpd.shutdown()
            self._thread.join(timeout=5.0)
        self.httpd.server_close()
