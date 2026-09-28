from __future__ import annotations

import threading
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.config.settings import Settings
from ov1.runtime.store import RuntimeStore
from ov1.runtime.supervisor import (
    NO_TRADE_REASON,
    OwnerRuntimeState,
    RuntimeConfigurationError,
    RuntimeOperationError,
    RuntimeSupervisor,
    _read_test_index,
)


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "env": "research",
        "deribit_env": "test",
        "live_trading_enabled": False,
        "owner_live_authorized": False,
        "live_promotion_receipt": "",
        "deribit_client_id": "",
        "deribit_client_secret": "",
        "test_http_url": "https://test.deribit.com/api/v2",
        "prod_http_url": "https://www.deribit.com/api/v2",
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


class _Reader:
    def __init__(self, value: Decimal = Decimal("61234.50")) -> None:
        self.value = value
        self.calls = 0
        self.lock = threading.Lock()

    def __call__(self) -> Decimal:
        with self.lock:
            self.calls += 1
            return self.value


def _wait_for(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition did not become true before timeout")


def _supervisor(
    path: Path,
    reader: _Reader,
    *,
    settings: Settings | None = None,
) -> RuntimeSupervisor:
    return RuntimeSupervisor(
        RuntimeStore(path),
        settings=settings or _settings(),
        index_reader=reader,
        poll_interval_seconds=0.03,
    )


def test_lifecycle_pause_resume_no_trade_and_durable_state(tmp_path: Path) -> None:
    database = tmp_path / "runtime.sqlite3"
    reader = _Reader()
    supervisor = _supervisor(database, reader)

    supervisor.start()
    _wait_for(lambda: supervisor.status()["state"] == OwnerRuntimeState.RUNNING.value)
    first_status = supervisor.status()
    evaluation_time = first_status["last_model_evaluation_utc"]
    assert first_status["mode"] == "NO_ORDER"
    assert first_status["market_data_index_price"] == "61234.50"
    assert first_status["last_decision"] == "NO_TRADE"
    assert first_status["no_trade_reason"] == NO_TRADE_REASON
    assert first_status["research_only"] is True
    assert first_status["execution_validated"] is False
    assert first_status["live_trading_enabled"] is False
    assert first_status["owner_live_authorized"] is False
    assert first_status["private_execution"] == "NOT_IMPLEMENTED"

    supervisor.pause()
    calls_before_pause = reader.calls
    time.sleep(0.08)
    paused_status = supervisor.status()
    assert paused_status["state"] == OwnerRuntimeState.PAUSED.value
    assert reader.calls > calls_before_pause
    assert paused_status["last_model_evaluation_utc"] == evaluation_time

    supervisor.resume()
    _wait_for(
        lambda: (
            supervisor.status()["state"] == OwnerRuntimeState.RUNNING.value
            and supervisor.status()["last_model_evaluation_utc"] != evaluation_time
        )
    )
    supervisor.stop()
    stopped = supervisor.status()
    assert stopped["state"] == OwnerRuntimeState.STOPPED.value
    assert stopped["stopped_at_utc"] is not None
    session_uptime = stopped["last_session_uptime_seconds"]
    assert isinstance(session_uptime, (int, float)) and session_uptime >= 0

    restored = _supervisor(database, _Reader())
    restored_status = restored.status()
    assert restored_status["state"] == OwnerRuntimeState.STOPPED.value
    assert restored_status["restart_count"] == 1
    assert restored_status["market_data_index_price"] == "61234.50"
    assert restored_status["last_decision"] == "NO_TRADE"
    config_version = restored_status["active_config_version"]
    assert isinstance(config_version, str) and config_version.startswith("sha256:")
    assert restored_status["reconnect_count"] is None
    assert "NOT_APPLICABLE_HTTP_POLLING" in str(restored_status["reconnect_count_basis"])
    assert restored.recent_errors() == []


def test_unclean_process_state_recovers_stopped_with_warning(tmp_path: Path) -> None:
    database = tmp_path / "runtime.sqlite3"
    first = _supervisor(database, _Reader())
    first.start()
    _wait_for(lambda: first.status()["state"] == OwnerRuntimeState.RUNNING.value)
    first._stop_event.set()
    if first._worker is not None:
        first._worker.join(timeout=1.0)

    # Constructing a second supervisor models a process restart without a clean stop.
    recovered = _supervisor(database, _Reader())
    status = recovered.status()
    assert status["state"] == OwnerRuntimeState.STOPPED.value
    assert status["restart_count"] == 1
    assert status["market_data_index_price"] == "61234.50"
    session_uptime = status["last_session_uptime_seconds"]
    assert isinstance(session_uptime, (int, float)) and session_uptime >= 0
    assert recovered.recent_errors()[0]["kind"] == "PROCESS_RECOVERY"


def test_emergency_stop_latches_across_restart(tmp_path: Path) -> None:
    database = tmp_path / "runtime.sqlite3"
    supervisor = _supervisor(database, _Reader())
    supervisor.start()
    _wait_for(lambda: supervisor.status()["state"] == OwnerRuntimeState.RUNNING.value)
    supervisor.emergency_stop()
    assert supervisor.status()["state"] == OwnerRuntimeState.STOPPED.value
    assert supervisor.status()["emergency_stop_latched"] is True

    restored = _supervisor(database, _Reader())
    assert restored.status()["emergency_stop_latched"] is True
    with pytest.raises(RuntimeOperationError, match="emergency stop is latched"):
        restored.start()
    assert restored.status()["state"] == OwnerRuntimeState.STOPPED.value


@pytest.mark.parametrize(
    "override",
    [
        {"deribit_env": "production"},
        {"live_trading_enabled": True},
        {"owner_live_authorized": True},
        {"deribit_client_secret": "not-displayed"},
        {"test_http_url": "https://www.deribit.com/api/v2"},
    ],
)
def test_unsafe_runtime_settings_block_start_without_reading_market_data(
    tmp_path: Path, override: dict[str, object]
) -> None:
    reader = _Reader()
    supervisor = _supervisor(tmp_path / "runtime.sqlite3", reader, settings=_settings(**override))
    with pytest.raises(RuntimeConfigurationError):
        supervisor.start()
    status = supervisor.status()
    assert status["state"] == OwnerRuntimeState.DEGRADED.value
    assert status["last_decision"] == "NOT_EVALUATED"
    assert reader.calls == 0
    assert "not-displayed" not in str(status)
    supervisor.stop()


def test_nonfinite_market_data_degrades_and_is_not_persisted_as_a_sample(
    tmp_path: Path,
) -> None:
    supervisor = _supervisor(tmp_path / "runtime.sqlite3", _Reader(Decimal("NaN")))
    supervisor.start()
    _wait_for(lambda: supervisor.status()["state"] == OwnerRuntimeState.DEGRADED.value)
    status = supervisor.status()
    assert status["market_data_status"] == "UNAVAILABLE"
    assert status["market_data_index_price"] is None
    assert status["last_decision"] == "NOT_EVALUATED"
    poll_errors = status["poll_error_count"]
    assert isinstance(poll_errors, int) and poll_errors >= 1
    supervisor.stop()


def test_public_index_result_accepts_deribit_test_payload_without_name_echo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def call(self: object, method: str, params: dict[str, object]) -> dict[str, object]:
        assert method == "public/get_index_price"
        assert params == {"index_name": "btc_usdc"}
        return {"estimated_delivery_price": 84030.5, "index_price": 84030.5}

    monkeypatch.setattr("ov1.runtime.supervisor.DeribitPublicHTTP.call", call)
    assert _read_test_index(_settings()) == Decimal("84030.5")


def test_public_index_result_rejects_mismatched_echoed_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "ov1.runtime.supervisor.DeribitPublicHTTP.call",
        lambda *_args, **_kwargs: {"index_name": "eth_usd", "index_price": 84030.5},
    )
    with pytest.raises(ValueError, match="unexpected shape"):
        _read_test_index(_settings())


def test_no_order_settings_reader_does_not_load_dotenv_or_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ov1.config import settings as settings_module

    def forbidden_dotenv(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("no-order runtime must not open .env")

    monkeypatch.setattr(settings_module, "load_dotenv", forbidden_dotenv)
    monkeypatch.setenv("OV1_ENV", "research")
    monkeypatch.setenv("DERIBIT_ENV", "test")
    monkeypatch.setenv("OV1_LIVE_TRADING_ENABLED", "false")
    monkeypatch.setenv("OV1_OWNER_LIVE_AUTHORIZED", "false")
    runtime_settings = Settings.for_no_order_runtime()
    assert runtime_settings.deribit_client_id == ""
    assert runtime_settings.deribit_client_secret == ""
