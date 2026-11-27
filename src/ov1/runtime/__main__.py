from __future__ import annotations

import os
import sys
from contextlib import suppress
from pathlib import Path

from ov1.config.paths import resolve_data_root
from ov1.config.settings import Settings

from .control_api import RuntimeControlServer
from .store import RuntimeStore
from .supervisor import RuntimeOperationError, RuntimeSupervisor


def _runtime_port() -> int:
    raw = os.getenv("OV1_RUNTIME_PORT", "8765")
    try:
        port = int(raw)
    except ValueError as exc:
        raise ValueError("OV1_RUNTIME_PORT must be an integer") from exc
    if not 0 <= port <= 65535:
        raise ValueError("OV1_RUNTIME_PORT must be between 0 and 65535")
    return port


def _runtime_store_path() -> Path:
    configured = os.getenv("OV1_RUNTIME_DB")
    if configured:
        path = Path(configured)
        if not path.is_absolute():
            raise ValueError("OV1_RUNTIME_DB must be an absolute path")
        return path
    return resolve_data_root() / "runtime" / "runtime.sqlite3"


def main() -> None:
    settings = Settings.for_no_order_runtime()
    supervisor = RuntimeSupervisor(
        RuntimeStore(_runtime_store_path()),
        settings=settings,
    )
    server = RuntimeControlServer(supervisor, port=_runtime_port())
    try:
        with suppress(RuntimeOperationError):
            supervisor.start()
        print(
            f"OV1 no-order runtime: {server.url} | "
            f"state={supervisor.status()['state']} | press Ctrl+C to stop",
            flush=True,
        )
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping OV1 runtime…", flush=True)
    finally:
        try:
            supervisor.stop()
        except RuntimeOperationError as exc:
            print(f"Runtime shutdown needs attention: {exc}", file=sys.stderr, flush=True)
        server.httpd.server_close()


if __name__ == "__main__":
    main()
