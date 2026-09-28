from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any
from urllib.parse import urlsplit

from .supervisor import RuntimeOperationError, RuntimeSupervisor

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_ACTIONS = {
    "/api/control/start": "start",
    "/api/control/pause": "pause",
    "/api/control/resume": "resume",
    "/api/control/stop": "stop",
    "/api/control/restart": "restart",
    "/api/control/emergency-stop": "emergency_stop",
}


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


class RuntimeControlServer:
    """Loopback-only status/control API and static owner control page."""

    def __init__(
        self,
        supervisor: RuntimeSupervisor,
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
                elif self.path == "/api/status":
                    self._send(200, owner.supervisor.status(), "application/json")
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
