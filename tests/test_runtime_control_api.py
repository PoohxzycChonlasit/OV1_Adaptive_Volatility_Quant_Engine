from __future__ import annotations

import http.client
import threading
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

from ov1.config.settings import Settings
from ov1.runtime.control_api import RuntimeControlServer
from ov1.runtime.store import RuntimeStore
from ov1.runtime.supervisor import OwnerRuntimeState, RuntimeSupervisor


def _settings() -> Settings:
    return Settings(
        env="research",
        deribit_env="test",
        live_trading_enabled=False,
        owner_live_authorized=False,
        live_promotion_receipt="",
        deribit_client_id="",
        deribit_client_secret="",
        test_http_url="https://test.deribit.com/api/v2",
        prod_http_url="https://www.deribit.com/api/v2",
    )


def _wait_for(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition did not become true before timeout")


class TestRuntimeControlAPI:
    def setup_method(self) -> None:
        self._calls = 0
        self._lock = threading.Lock()

        def read_index() -> Decimal:
            with self._lock:
                self._calls += 1
            return Decimal("60000")

        self.supervisor = RuntimeSupervisor(
            RuntimeStore(Path(self._tmp_path()) / "runtime.sqlite3"),
            settings=_settings(),
            index_reader=read_index,
            poll_interval_seconds=0.03,
        )
        self.server = RuntimeControlServer(self.supervisor, port=0)
        self.server.start_background()

    def _tmp_path(self) -> str:
        import tempfile

        self._temporary_directory = tempfile.TemporaryDirectory()
        return self._temporary_directory.name

    def teardown_method(self) -> None:
        self.supervisor.stop()
        self.server.close()
        self._temporary_directory.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        *,
        origin: str | None = None,
        host: str | None = None,
    ) -> tuple[int, bytes, dict[str, str]]:
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=3)
        headers: dict[str, str] = {}
        if origin is not None:
            headers["Origin"] = origin
        if host is not None:
            headers["Host"] = host
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        body = response.read()
        result = (
            response.status,
            body,
            {key.lower(): value for key, value in response.getheaders()},
        )
        connection.close()
        return result

    def test_status_ui_health_and_no_order_route(self) -> None:
        status, body, headers = self._request("GET", "/")
        assert status == 200
        assert b"OV1 Local Control Center" in body
        assert b'data-action="emergency-stop"' in body
        assert "content-security-policy" in headers

        status, body, _ = self._request("GET", "/api/status")
        assert status == 200
        assert b'"mode":"NO_ORDER"' in body
        assert b'"state":"STOPPED"' in body

        status, body, _ = self._request("GET", "/api/health")
        assert status == 200
        assert b'"api_reachable":true' in body

        status, body, _ = self._request("GET", "/api/errors")
        assert status == 200
        assert b'"errors_and_warnings":[]' in body

        status, _, _ = self._request("GET", "/api/orders")
        assert status == 404

    def test_controls_follow_supervisor_and_restrict_origins(self) -> None:
        status, _, _ = self._request("POST", "/api/control/start", origin="http://evil.invalid")
        assert status == 403
        assert self.supervisor.status()["state"] == OwnerRuntimeState.STOPPED.value

        status, _, _ = self._request("GET", "/api/status", host="attacker.invalid")
        assert status == 403

        origin = f"http://127.0.0.1:{self.server.port}"
        status, _, _ = self._request("POST", "/api/control/start", origin=origin)
        assert status == 200
        _wait_for(lambda: self.supervisor.status()["state"] == OwnerRuntimeState.RUNNING.value)

        for action, state in (
            ("pause", OwnerRuntimeState.PAUSED),
            ("resume", OwnerRuntimeState.RUNNING),
            ("stop", OwnerRuntimeState.STOPPED),
        ):
            status, body, _ = self._request("POST", f"/api/control/{action}", origin=origin)
            assert status == 200
            assert f'"state":"{state.value}"'.encode() in body

        status, _, _ = self._request("POST", "/api/control/restart", origin=origin)
        assert status == 200
        _wait_for(lambda: self.supervisor.status()["state"] == OwnerRuntimeState.RUNNING.value)

        status, body, _ = self._request("POST", "/api/control/emergency-stop", origin=origin)
        assert status == 200
        assert b'"state":"STOPPED"' in body
        assert b'"emergency_stop_latched":true' in body
        status, body, _ = self._request("POST", "/api/control/start", origin=origin)
        assert status == 409
        assert b"emergency stop is latched" in body

    def test_shutdown_stops_runtime_and_local_server(self) -> None:
        origin = f"http://127.0.0.1:{self.server.port}"
        status, _, _ = self._request("POST", "/api/control/start", origin=origin)
        assert status == 200
        _wait_for(lambda: self.supervisor.status()["state"] == OwnerRuntimeState.RUNNING.value)
        status, _, _ = self._request("POST", "/api/shutdown", origin=origin)
        assert status == 200
        assert self.supervisor.status()["state"] == OwnerRuntimeState.STOPPED.value
        assert self.server._thread is not None
        self.server._thread.join(timeout=2.0)
        assert not self.server._thread.is_alive()
