from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit

from ov1.accounting.paper_ledger import (
    PaperCommandResult,
    PaperDecisionResult,
    PaperJournal,
    PaperJournalSnapshot,
)
from ov1.config.settings import Settings
from ov1.execution.paper import PaperCommand
from ov1.market.deribit.public_http import DeribitPublicHTTP

from .store import RuntimeEvent, RuntimeEventWindow, RuntimeStore, RuntimeStoreError

PUBLIC_POLL_SECONDS = 10.0
PUBLIC_READ_TIMEOUT_SECONDS = 5.0
DATA_FRESHNESS_LIMIT_SECONDS = 60.0
RUNTIME_MODE = "NO_ORDER"
SYNTHETIC_FIXTURE_RUNTIME = "SYNTHETIC_FIXTURE"
OFFLINE_PAPER_RUNTIME = "OFFLINE_PAPER"
NO_TRADE_REASON = (
    "Q/P_RESEARCH_ONLY_AUDIT_PENDING; PILOT_SUPPORT_INSUFFICIENT; "
    "EXECUTABLE_COST_AND_FILL_MODEL_UNAVAILABLE"
)


class OwnerRuntimeState(StrEnum):
    STOPPED = "STOPPED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    STOPPING = "STOPPING"
    DEGRADED = "DEGRADED"


class RuntimeOperationError(RuntimeError):
    pass


class RuntimeConfigurationError(RuntimeOperationError):
    pass


_ALLOWED_TRANSITIONS: dict[OwnerRuntimeState, frozenset[OwnerRuntimeState]] = {
    OwnerRuntimeState.STOPPED: frozenset({OwnerRuntimeState.STARTING, OwnerRuntimeState.DEGRADED}),
    OwnerRuntimeState.STARTING: frozenset(
        {
            OwnerRuntimeState.RUNNING,
            OwnerRuntimeState.PAUSED,
            OwnerRuntimeState.STOPPING,
            OwnerRuntimeState.DEGRADED,
        }
    ),
    OwnerRuntimeState.RUNNING: frozenset(
        {OwnerRuntimeState.PAUSED, OwnerRuntimeState.STOPPING, OwnerRuntimeState.DEGRADED}
    ),
    OwnerRuntimeState.PAUSED: frozenset(
        {OwnerRuntimeState.RUNNING, OwnerRuntimeState.STOPPING, OwnerRuntimeState.DEGRADED}
    ),
    OwnerRuntimeState.STOPPING: frozenset({OwnerRuntimeState.STOPPED, OwnerRuntimeState.DEGRADED}),
    OwnerRuntimeState.DEGRADED: frozenset(
        {
            OwnerRuntimeState.RUNNING,
            OwnerRuntimeState.PAUSED,
            OwnerRuntimeState.STOPPING,
            OwnerRuntimeState.STARTING,
        }
    ),
}


@dataclass(slots=True)
class _RuntimeSnapshot:
    state: OwnerRuntimeState = OwnerRuntimeState.STOPPED
    started_at_utc: str | None = None
    stopped_at_utc: str | None = None
    last_heartbeat_utc: str | None = None
    restart_count: int = 0
    active_config_version: str = ""
    market_data_status: str = "NOT_STARTED"
    market_data_source: str = "DERIBIT_PUBLIC_TEST_HTTP"
    market_data_source_identity: str | None = None
    market_data_received_at_utc: str | None = None
    market_data_source_time_utc: str | None = None
    market_data_index_price: str | None = None
    market_data_sample_count: int = 0
    gap_count: int = 0
    reconnect_count: int | None = None
    reconnect_count_basis: str = "NOT_APPLICABLE_HTTP_POLLING_HAS_NO_PERSISTENT_CONNECTION"
    poll_error_count: int = 0
    consecutive_poll_errors: int = 0
    last_model_evaluation_utc: str | None = None
    last_model_evaluation_source: str | None = None
    last_decision: str = "NOT_EVALUATED"
    no_trade_reason: str | None = None
    research_only: bool = True
    execution_validated: bool = False
    emergency_stop_latched: bool = False
    last_error: str | None = None
    last_session_uptime_seconds: float = 0.0


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _utc_text(value: datetime | None = None) -> str:
    return (value or _utc_now()).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_utc(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() != UTC.utcoffset(parsed):
        return None
    return parsed.astimezone(UTC)


def _safe_int(value: object, key: str, default: int) -> int:
    if value is None:
        return default
    if type(value) is not int or value < 0:
        raise RuntimeStoreError(f"persisted runtime field {key} is invalid")
    return value


def _safe_float(value: object, key: str, default: float) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RuntimeStoreError(f"persisted runtime field {key} is invalid")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise RuntimeStoreError(f"persisted runtime field {key} is invalid")
    return number


def _optional_text(value: object, key: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise RuntimeStoreError(f"persisted runtime field {key} is invalid")
    return value


def _runtime_config_version(settings: Settings) -> str:
    root = Path(__file__).resolve().parents[3]
    digest = hashlib.sha256()
    for relative in ("configs/base.yaml", "configs/research.yaml"):
        path = root / relative
        digest.update(relative.encode("utf-8"))
        if path.is_file():
            digest.update(path.read_bytes())
        else:
            digest.update(b"UNAVAILABLE")
    safe_settings = {
        "env": settings.env,
        "deribit_env": settings.deribit_env,
        "live_trading_enabled": settings.live_trading_enabled,
        "owner_live_authorized": settings.owner_live_authorized,
        "test_http_url": settings.test_http_url,
    }
    digest.update(json.dumps(safe_settings, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    return f"sha256:{digest.hexdigest()}"


def validate_runtime_settings(settings: Settings) -> None:
    if settings.env != "research":
        raise RuntimeConfigurationError("owner runtime requires OV1_ENV=research")
    if settings.deribit_env != "test":
        raise RuntimeConfigurationError("owner runtime requires DERIBIT_ENV=test")
    if settings.live_trading_enabled or settings.owner_live_authorized:
        raise RuntimeConfigurationError("owner runtime requires both live flags to remain false")
    if settings.deribit_client_id or settings.deribit_client_secret:
        raise RuntimeConfigurationError(
            "owner runtime refuses configured Deribit credentials in no-order mode"
        )
    endpoint = urlsplit(settings.test_http_url)
    if (
        endpoint.scheme != "https"
        or endpoint.hostname != "test.deribit.com"
        or endpoint.username is not None
        or endpoint.password is not None
        or endpoint.path.rstrip("/") != "/api/v2"
    ):
        raise RuntimeConfigurationError(
            "owner runtime public endpoint must be https://test.deribit.com/api/v2"
        )


def _read_test_index(settings: Settings) -> Decimal:
    client = DeribitPublicHTTP(settings.test_http_url, timeout=PUBLIC_READ_TIMEOUT_SECONDS)
    result = client.call("public/get_index_price", {"index_name": "btc_usdc"})
    if not isinstance(result, dict) or (
        "index_name" in result and result.get("index_name") != "btc_usdc"
    ):
        raise ValueError("public index response has an unexpected shape")
    raw_price = result.get("index_price")
    if isinstance(raw_price, bool) or not isinstance(raw_price, (str, int, float, Decimal)):
        raise ValueError("public index response has no numeric index price")
    try:
        price = Decimal(str(raw_price))
    except InvalidOperation as exc:
        raise ValueError("public index response has an invalid index price") from exc
    if not price.is_finite() or price <= 0:
        raise ValueError("public index response has a nonpositive or nonfinite index price")
    return price


class RuntimeSupervisor:
    """Single-owner no-order worker with a persistent, fail-closed lifecycle."""

    def __init__(
        self,
        store: RuntimeStore,
        *,
        settings: Settings | None = None,
        index_reader: Callable[[], Decimal] | None = None,
        poll_interval_seconds: float = PUBLIC_POLL_SECONDS,
        market_data_source: str = "DERIBIT_PUBLIC_TEST_HTTP",
        market_data_source_identity: str | None = None,
        offline_paper_worker: Callable[[], None] | None = None,
        offline_paper_database_root: Path | None = None,
        offline_paper_new_run: Callable[[], None] | None = None,
    ) -> None:
        if not math.isfinite(poll_interval_seconds) or not 0.01 <= poll_interval_seconds <= 60:
            raise ValueError("poll interval must be between 0.01 and 60 seconds")
        if market_data_source not in {
            "DERIBIT_PUBLIC_TEST_HTTP",
            "VERIFIED_OFFLINE_REPLAY",
            SYNTHETIC_FIXTURE_RUNTIME,
            OFFLINE_PAPER_RUNTIME,
        }:
            raise ValueError("unsupported runtime market-data source")
        if market_data_source in {
            "VERIFIED_OFFLINE_REPLAY",
            SYNTHETIC_FIXTURE_RUNTIME,
            OFFLINE_PAPER_RUNTIME,
        } and (
            market_data_source_identity is None
            or re.fullmatch(r"[0-9a-f]{64}", market_data_source_identity) is None
        ):
            raise ValueError("offline source requires a SHA-256 source identity")
        if market_data_source == OFFLINE_PAPER_RUNTIME:
            if (
                offline_paper_worker is None
                or offline_paper_new_run is None
                or index_reader is not None
            ):
                raise ValueError(
                    "offline paper runtime requires fixture callbacks and forbids an index reader"
                )
            if offline_paper_database_root is None:
                raise ValueError("offline paper runtime requires an isolated journal root")
            database_root = Path(offline_paper_database_root).resolve(strict=True)
            if (
                not database_root.is_dir()
                or database_root.is_symlink()
                or (hasattr(database_root, "is_junction") and database_root.is_junction())
            ):
                raise ValueError("offline paper journal root must be a real directory")
            offline_paper_database_root = database_root
        elif (
            offline_paper_worker is not None
            or offline_paper_database_root is not None
            or offline_paper_new_run is not None
        ):
            raise ValueError("offline paper worker settings require OFFLINE_PAPER mode")
        self.store = store
        self.settings = settings or Settings.for_no_order_runtime()
        if market_data_source == OFFLINE_PAPER_RUNTIME and (
            self.settings.live_trading_enabled
            or self.settings.owner_live_authorized
            or self.settings.deribit_client_id
            or self.settings.deribit_client_secret
        ):
            raise ValueError(
                "offline paper runtime requires empty credentials and disabled authority"
            )
        self._index_reader = (
            None
            if market_data_source == OFFLINE_PAPER_RUNTIME
            else index_reader or (lambda: _read_test_index(self.settings))
        )
        self._poll_interval_seconds = poll_interval_seconds
        self._market_data_source = market_data_source
        self._market_data_source_identity = market_data_source_identity
        self._offline_paper_worker = offline_paper_worker
        self._offline_paper_database_root = offline_paper_database_root
        self._offline_paper_new_run = offline_paper_new_run
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._stop_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._snapshot = _RuntimeSnapshot(
            active_config_version=_runtime_config_version(self.settings),
            market_data_source=self._market_data_source,
            market_data_source_identity=self._market_data_source_identity,
        )
        self._restore()

    def _restore(self) -> None:
        persisted = self.store.load_snapshot()
        if persisted is None:
            self._persist_locked(
                RuntimeEvent(_utc_text(), "INFO", "INITIALIZED", "Runtime store initialized.")
            )
            return
        previous_state_raw = persisted.get("state", OwnerRuntimeState.STOPPED.value)
        if not isinstance(previous_state_raw, str):
            raise RuntimeStoreError("persisted runtime state is invalid")
        try:
            previous_state = OwnerRuntimeState(previous_state_raw)
        except ValueError as exc:
            raise RuntimeStoreError("persisted runtime state is unknown") from exc
        latch = persisted.get("emergency_stop_latched", False)
        research_only = persisted.get("research_only", True)
        execution_validated = persisted.get("execution_validated", False)
        if type(latch) is not bool or type(research_only) is not bool:
            raise RuntimeStoreError("persisted runtime safety state is invalid")
        if type(execution_validated) is not bool or execution_validated:
            raise RuntimeStoreError("persisted runtime execution state is invalid")
        previous_data_source = persisted.get("market_data_source", "DERIBIT_PUBLIC_TEST_HTTP")
        previous_source_identity = persisted.get("market_data_source_identity")
        if not isinstance(previous_data_source, str) or previous_data_source not in (
            "DERIBIT_PUBLIC_TEST_HTTP",
            "VERIFIED_OFFLINE_REPLAY",
            SYNTHETIC_FIXTURE_RUNTIME,
            OFFLINE_PAPER_RUNTIME,
        ):
            raise RuntimeStoreError("persisted runtime market-data source is invalid")
        if self._market_data_source == OFFLINE_PAPER_RUNTIME and (
            previous_data_source != OFFLINE_PAPER_RUNTIME
            or previous_source_identity != self._market_data_source_identity
        ):
            raise RuntimeStoreError("persisted offline paper runtime identity differs")
        reconnect_count = persisted.get("reconnect_count")
        reconnect_basis = persisted.get("reconnect_count_basis")
        if reconnect_count is not None:
            raise RuntimeStoreError("persisted reconnect count is invalid for HTTP polling")
        if reconnect_basis not in (
            None,
            "NOT_APPLICABLE_HTTP_POLLING_HAS_NO_PERSISTENT_CONNECTION",
        ):
            raise RuntimeStoreError("persisted reconnect count basis is invalid")
        started_at = _optional_text(persisted.get("started_at_utc"), "started_at_utc")
        stopped_at = _optional_text(persisted.get("stopped_at_utc"), "stopped_at_utc")
        last_uptime = _safe_float(
            persisted.get("last_session_uptime_seconds"),
            "last_session_uptime_seconds",
            0.0,
        )
        if previous_state is not OwnerRuntimeState.STOPPED:
            started_dt = _parse_utc(started_at)
            if started_dt is not None:
                last_uptime = max(0.0, (_utc_now() - started_dt).total_seconds())
            stopped_at = _utc_text()
        self._snapshot = _RuntimeSnapshot(
            state=OwnerRuntimeState.STOPPED,
            started_at_utc=started_at,
            stopped_at_utc=stopped_at,
            last_heartbeat_utc=_optional_text(
                persisted.get("last_heartbeat_utc"), "last_heartbeat_utc"
            ),
            restart_count=_safe_int(persisted.get("restart_count"), "restart_count", 0) + 1,
            active_config_version=_runtime_config_version(self.settings),
            market_data_status=_optional_text(
                persisted.get("market_data_status"), "market_data_status"
            )
            or "NOT_STARTED",
            market_data_source=previous_data_source,
            market_data_source_identity=_optional_text(
                previous_source_identity, "market_data_source_identity"
            ),
            market_data_received_at_utc=_optional_text(
                persisted.get("market_data_received_at_utc"), "market_data_received_at_utc"
            ),
            market_data_source_time_utc=_optional_text(
                persisted.get("market_data_source_time_utc"), "market_data_source_time_utc"
            ),
            market_data_index_price=_optional_text(
                persisted.get("market_data_index_price"), "market_data_index_price"
            ),
            market_data_sample_count=_safe_int(
                persisted.get("market_data_sample_count"), "market_data_sample_count", 0
            ),
            gap_count=_safe_int(persisted.get("gap_count"), "gap_count", 0),
            reconnect_count=None,
            reconnect_count_basis="NOT_APPLICABLE_HTTP_POLLING_HAS_NO_PERSISTENT_CONNECTION",
            poll_error_count=_safe_int(persisted.get("poll_error_count"), "poll_error_count", 0),
            consecutive_poll_errors=_safe_int(
                persisted.get("consecutive_poll_errors"), "consecutive_poll_errors", 0
            ),
            last_model_evaluation_utc=_optional_text(
                persisted.get("last_model_evaluation_utc"), "last_model_evaluation_utc"
            ),
            last_model_evaluation_source=_optional_text(
                persisted.get("last_model_evaluation_source"), "last_model_evaluation_source"
            ),
            last_decision=_optional_text(persisted.get("last_decision"), "last_decision")
            or "NOT_EVALUATED",
            no_trade_reason=_optional_text(persisted.get("no_trade_reason"), "no_trade_reason"),
            research_only=research_only,
            execution_validated=False,
            emergency_stop_latched=latch,
            last_error=_optional_text(persisted.get("last_error"), "last_error"),
            last_session_uptime_seconds=last_uptime,
        )
        event: RuntimeEvent | None = None
        if previous_state is not OwnerRuntimeState.STOPPED:
            message = (
                f"Recovered a prior {previous_state.value} snapshot as STOPPED; "
                "a fresh public-data check is required."
            )
            self._snapshot.last_error = message
            event = RuntimeEvent(_utc_text(), "WARNING", "PROCESS_RECOVERY", message)
        self._persist_locked(event)

    def _persist_locked(self, event: RuntimeEvent | None = None) -> None:
        payload = asdict(self._snapshot)
        try:
            self.store.save_snapshot(payload, event)
        except RuntimeStoreError as exc:
            self._snapshot.state = OwnerRuntimeState.DEGRADED
            self._snapshot.last_error = "runtime state persistence failed"
            raise RuntimeOperationError("runtime state persistence failed") from exc

    def _event_locked(self, level: str, kind: str, message: str) -> RuntimeEvent:
        return RuntimeEvent(_utc_text(), level, kind, message[:500])

    def _transition_locked(
        self,
        new_state: OwnerRuntimeState,
        *,
        kind: str,
        message: str,
        level: str = "INFO",
    ) -> None:
        current = self._snapshot.state
        if new_state not in _ALLOWED_TRANSITIONS[current]:
            raise RuntimeOperationError(
                f"invalid runtime transition {current.value} -> {new_state.value}"
            )
        self._snapshot.state = new_state
        self._persist_locked(self._event_locked(level, kind, message))
        self._condition.notify_all()

    def _validate_start_locked(self) -> None:
        if self._snapshot.emergency_stop_latched:
            raise RuntimeOperationError("emergency stop is latched; runtime start is blocked")
        if self._snapshot.state is not OwnerRuntimeState.STOPPED:
            raise RuntimeOperationError(f"runtime cannot start from {self._snapshot.state.value}")

    def start(self) -> None:
        with self._lock:
            self._validate_start_locked()
            if self._market_data_source == SYNTHETIC_FIXTURE_RUNTIME:
                raise RuntimeOperationError(
                    "synthetic fixture runtime is a persistence guard and cannot be started"
                )
            if self._market_data_source == OFFLINE_PAPER_RUNTIME:
                if self._offline_paper_worker is None or self._index_reader is not None:
                    raise RuntimeOperationError("offline paper worker is unavailable")
                now = _utc_now()
                self._snapshot.started_at_utc = _utc_text(now)
                self._snapshot.stopped_at_utc = None
                self._snapshot.last_session_uptime_seconds = 0.0
                self._snapshot.last_error = None
                self._snapshot.market_data_status = "SYNTHETIC_FIXTURE_REPLAY"
                self._snapshot.consecutive_poll_errors = 0
                self._snapshot.last_decision = "NOT_EVALUATED"
                self._snapshot.no_trade_reason = "SYNTHETIC_FIXTURE_ONLY"
                self._stop_event = threading.Event()
                self._transition_locked(
                    OwnerRuntimeState.STARTING,
                    kind="OFFLINE_PAPER_START",
                    message=(
                        "Offline synthetic paper replay starting; no market reader is configured."
                    ),
                )
                self._transition_locked(
                    OwnerRuntimeState.RUNNING,
                    kind="OFFLINE_PAPER_RUNNING",
                    message="Offline synthetic paper replay is running.",
                )
                self._worker = threading.Thread(
                    target=self._run_offline_paper_worker,
                    name="ov1-offline-paper-replay",
                    daemon=True,
                )
                try:
                    self._worker.start()
                except RuntimeError as exc:
                    self._snapshot.last_error = "offline paper worker could not start"
                    self._transition_locked(
                        OwnerRuntimeState.DEGRADED,
                        kind="OFFLINE_PAPER_START_FAILED",
                        message=str(exc),
                        level="ERROR",
                    )
                    raise RuntimeOperationError("offline paper worker could not start") from exc
                return
            try:
                validate_runtime_settings(self.settings)
            except RuntimeConfigurationError as exc:
                self._snapshot.last_error = str(exc)
                self._transition_locked(
                    OwnerRuntimeState.DEGRADED,
                    kind="START_BLOCKED",
                    message=str(exc),
                    level="ERROR",
                )
                raise
            now = _utc_now()
            self._snapshot.started_at_utc = _utc_text(now)
            self._snapshot.stopped_at_utc = None
            self._snapshot.last_session_uptime_seconds = 0.0
            self._snapshot.last_error = None
            self._snapshot.market_data_status = "POLLING"
            self._snapshot.consecutive_poll_errors = 0
            self._stop_event = threading.Event()
            self._transition_locked(
                OwnerRuntimeState.STARTING,
                kind="START",
                message="No-order runtime started; waiting for a valid public index sample.",
            )
            self._worker = threading.Thread(
                target=self._run_worker,
                name="ov1-public-index-poller",
                daemon=True,
            )
            self._worker.start()

    def pause(self) -> None:
        with self._lock:
            if self._snapshot.state not in {
                OwnerRuntimeState.STARTING,
                OwnerRuntimeState.RUNNING,
                OwnerRuntimeState.DEGRADED,
            }:
                raise RuntimeOperationError(
                    f"runtime cannot pause from {self._snapshot.state.value}"
                )
            if self._snapshot.state is OwnerRuntimeState.DEGRADED and (
                self._worker is None or not self._worker.is_alive()
            ):
                raise RuntimeOperationError("runtime has no active worker to pause")
            self._transition_locked(
                OwnerRuntimeState.PAUSED,
                kind="PAUSE",
                message=(
                    "Offline synthetic quote replay paused."
                    if self._market_data_source == OFFLINE_PAPER_RUNTIME
                    else "Runtime paused; market-data polling and health remain active."
                ),
            )

    def resume(self) -> None:
        with self._lock:
            if self._snapshot.emergency_stop_latched:
                raise RuntimeOperationError("emergency stop is latched; resume is blocked")
            if self._snapshot.state is not OwnerRuntimeState.PAUSED:
                raise RuntimeOperationError(
                    f"runtime cannot resume from {self._snapshot.state.value}"
                )
            age = self._market_data_age_locked()
            target = (
                OwnerRuntimeState.RUNNING
                if self._market_data_source == OFFLINE_PAPER_RUNTIME
                or (age is not None and age <= DATA_FRESHNESS_LIMIT_SECONDS)
                else OwnerRuntimeState.DEGRADED
            )
            self._transition_locked(
                target,
                kind="RESUME",
                message=(
                    "Offline synthetic quote replay resumed."
                    if self._market_data_source == OFFLINE_PAPER_RUNTIME
                    else "Runtime resumed."
                    if target is OwnerRuntimeState.RUNNING
                    else "Runtime resumed without fresh market data; waiting for a valid sample."
                ),
                level="INFO" if target is OwnerRuntimeState.RUNNING else "WARNING",
            )

    def stop(self) -> None:
        with self._lock:
            if self._snapshot.state is OwnerRuntimeState.STOPPED:
                return
            if self._snapshot.state is not OwnerRuntimeState.STOPPING:
                self._transition_locked(
                    OwnerRuntimeState.STOPPING,
                    kind="STOPPING",
                message=(
                    "Stopping offline replay and waiting for the current fixture step to finish."
                    if self._market_data_source == OFFLINE_PAPER_RUNTIME
                    else "Stopping new evaluations and joining the public-data worker."
                ),
                )
            self._stop_event.set()
            self._condition.notify_all()
            worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=PUBLIC_READ_TIMEOUT_SECONDS + 3.0)
        with self._lock:
            if (
                worker is not None
                and worker is not threading.current_thread()
                and worker.is_alive()
            ):
                self._transition_locked(
                    OwnerRuntimeState.DEGRADED,
                    kind="STOP_TIMEOUT",
                    message="Public-data worker did not stop within the bounded timeout.",
                    level="ERROR",
                )
                raise RuntimeOperationError("runtime worker did not stop within timeout")
            self._worker = None
            if self._snapshot.state is OwnerRuntimeState.STOPPING:
                started = _parse_utc(self._snapshot.started_at_utc)
                elapsed = max(0.0, (_utc_now() - started).total_seconds()) if started else 0.0
                self._snapshot.last_session_uptime_seconds = elapsed
                self._snapshot.stopped_at_utc = _utc_text()
                self._transition_locked(
                    OwnerRuntimeState.STOPPED,
                    kind="STOP",
                    message=(
                        "Offline paper replay stopped and state was persisted."
                        if self._market_data_source == OFFLINE_PAPER_RUNTIME
                        else "Runtime stopped cleanly and state was persisted."
                    ),
                )

    def restart(self) -> None:
        with self._lock:
            if self._snapshot.emergency_stop_latched:
                raise RuntimeOperationError("emergency stop is latched; restart is blocked")
            self._snapshot.restart_count += 1
            self._persist_locked(
                self._event_locked("INFO", "RESTART_REQUEST", "Runtime restart requested.")
            )
        self.stop()
        if self._market_data_source == OFFLINE_PAPER_RUNTIME:
            reset_run = self._offline_paper_new_run
            if reset_run is None:
                raise RuntimeOperationError("offline paper restart cannot create an isolated run")
            try:
                reset_run()
            except RuntimeOperationError:
                raise
            except Exception as exc:
                raise RuntimeOperationError(
                    "offline paper restart could not create a new run"
                ) from exc
        self.start()

    def emergency_stop(self) -> None:
        with self._lock:
            if not self._snapshot.emergency_stop_latched:
                self._snapshot.emergency_stop_latched = True
                self._persist_locked(
                    self._event_locked(
                        "ERROR",
                        "EMERGENCY_STOP",
                        "Emergency stop latched; all future runtime starts are blocked.",
                    )
                )
        self.stop()

    def wait_for_offline_paper_step(self, seconds: float) -> bool:
        """Wait for one fixture step, freezing elapsed delay while paused."""
        if (
            self._market_data_source != OFFLINE_PAPER_RUNTIME
            or not math.isfinite(seconds)
            or not 0 <= seconds <= 60
        ):
            raise RuntimeOperationError("offline paper step wait is outside its bounded contract")
        deadline = time.monotonic() + seconds
        with self._condition:
            while True:
                if self._stop_event.is_set() or self._snapshot.state in {
                    OwnerRuntimeState.STOPPING,
                    OwnerRuntimeState.STOPPED,
                    OwnerRuntimeState.DEGRADED,
                }:
                    return False
                if self._snapshot.state is OwnerRuntimeState.PAUSED:
                    paused_at = time.monotonic()
                    self._condition.wait()
                    deadline += max(0.0, time.monotonic() - paused_at)
                    continue
                if self._snapshot.state is not OwnerRuntimeState.RUNNING:
                    return False
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return True
                self._condition.wait(timeout=remaining)

    def process_offline_paper_decision(
        self,
        *,
        journal: PaperJournal,
        command: PaperCommand | None,
        session_id: str,
        quote_id: str,
        action: str,
        reason_code: str,
        fixture_source_identity: str,
        risk_decision_identity: str,
        risk_decision: Mapping[str, object],
        quote_time_utc: datetime,
    ) -> PaperDecisionResult:
        """Hash-link a fixture decision and optional fill in PaperJournal before runtime telemetry."""
        if self._market_data_source != OFFLINE_PAPER_RUNTIME:
            raise RuntimeOperationError("synthetic decision logging requires OFFLINE_PAPER mode")
        if not all(
            type(value) is str and value
            for value in (session_id, quote_id, action, reason_code, risk_decision_identity)
        ):
            raise RuntimeOperationError("synthetic decision identity is invalid")
        if action not in {"BUY", "HOLD", "CLOSE", "NO_TRADE"}:
            raise RuntimeOperationError("synthetic decision action is invalid")
        if re.fullmatch(r"[0-9a-f]{64}", fixture_source_identity) is None:
            raise RuntimeOperationError("synthetic fixture source identity is invalid")
        if re.fullmatch(r"[0-9a-f]{64}", risk_decision_identity) is None:
            raise RuntimeOperationError("synthetic risk decision identity is invalid")
        if not isinstance(risk_decision, Mapping):
            raise RuntimeOperationError("synthetic risk decision record is invalid")
        quote_time_offset = (
            quote_time_utc.utcoffset() if isinstance(quote_time_utc, datetime) else None
        )
        if (
            not isinstance(quote_time_utc, datetime)
            or quote_time_utc.tzinfo is None
            or quote_time_offset is None
            or quote_time_offset.total_seconds() != 0
        ):
            raise RuntimeOperationError("synthetic decision time must be timezone-aware")
        with self._lock:
            if self._snapshot.state is not OwnerRuntimeState.RUNNING:
                raise RuntimeOperationError(
                    "synthetic decision is blocked while replay is not running"
                )
            if self._snapshot.emergency_stop_latched:
                raise RuntimeOperationError("synthetic decision is blocked by Emergency Stop")
            journal_state = PaperJournal.read_only_snapshot(journal.path).state
            if journal_state is None or journal_state.session_id != session_id:
                raise RuntimeOperationError("synthetic decision session does not match its journal")
            if command is not None:
                expected_side = {"BUY": "buy", "CLOSE": "sell"}.get(action)
                if (
                    expected_side is None
                    or command.fill.side.value != expected_side
                    or command.intent.fixture_id != journal_state.fixture_id
                ):
                    raise RuntimeOperationError(
                        "synthetic command side does not match its decision"
                    )
            elif action not in {"HOLD", "NO_TRADE"}:
                raise RuntimeOperationError("synthetic exposure decision requires a paper command")
            result = journal.apply_synthetic_decision(
                quote_id=quote_id,
                action=action,
                reason_code=reason_code,
                source_identity=fixture_source_identity,
                risk_decision_identity=risk_decision_identity,
                risk_decision=risk_decision,
                occurred_at_utc=quote_time_utc,
                command=command,
            )
            if not result.already_applied:
                self._snapshot.last_heartbeat_utc = _utc_text()
                self._snapshot.last_model_evaluation_utc = _utc_text(quote_time_utc)
                self._snapshot.last_model_evaluation_source = "SYNTHETIC_FIXTURE"
                self._snapshot.last_decision = action
                self._snapshot.no_trade_reason = reason_code
                self._persist_locked(
                    self._event_locked(
                        "INFO",
                        "PAPER_DECISION",
                        json.dumps(
                            {
                                "session_id": session_id,
                                "quote_id": quote_id,
                                "action": action,
                                "reason_code": reason_code,
                                "quote_time_utc": _utc_text(quote_time_utc),
                                "provenance": "SYNTHETIC_FIXTURE",
                                "source_identity": fixture_source_identity,
                                "risk_decision_identity": risk_decision_identity,
                                "risk_decision": dict(risk_decision),
                            },
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                    )
                )
            return result

    def _run_offline_paper_worker(self) -> None:
        worker = self._offline_paper_worker
        if worker is None:
            return
        try:
            worker()
        except Exception as exc:
            with self._lock:
                self._snapshot.last_error = f"offline paper worker failed: {exc}"[:500]
                if self._snapshot.state in {
                    OwnerRuntimeState.STARTING,
                    OwnerRuntimeState.RUNNING,
                    OwnerRuntimeState.PAUSED,
                }:
                    self._transition_locked(
                        OwnerRuntimeState.DEGRADED,
                        kind="OFFLINE_PAPER_WORKER_FAILED",
                        message=self._snapshot.last_error,
                        level="ERROR",
                    )

    def apply_synthetic_paper_command(
        self,
        journal: PaperJournal,
        command: PaperCommand,
    ) -> PaperCommandResult:
        """Serialize one typed synthetic journal command against this supervisor's E-Stop."""
        if type(journal) is not PaperJournal or type(command) is not PaperCommand:
            raise RuntimeOperationError("paper gate accepts only the fixture journal and command")
        with self._lock:
            if self._market_data_source not in {SYNTHETIC_FIXTURE_RUNTIME, OFFLINE_PAPER_RUNTIME}:
                raise RuntimeOperationError("paper exposure requires the synthetic fixture source")
            journal_path = Path(journal.path).resolve()
            safety_path = Path(self.store.path).resolve()
            if (
                self._market_data_source == SYNTHETIC_FIXTURE_RUNTIME
                and journal_path != safety_path
            ):
                raise RuntimeOperationError("paper journal must share the runtime safety database")
            if self._market_data_source == OFFLINE_PAPER_RUNTIME:
                database_root = self._offline_paper_database_root
                if database_root is None:
                    raise RuntimeOperationError("offline paper journal root is unavailable")
                try:
                    journal_path.relative_to(database_root)
                except ValueError as exc:
                    raise RuntimeOperationError(
                        "paper journal escaped the offline run directory"
                    ) from exc
            if self.settings.live_trading_enabled or self.settings.owner_live_authorized:
                raise RuntimeOperationError("paper exposure is blocked by live authority settings")
            try:
                persisted = self.store.load_snapshot()
            except RuntimeStoreError as exc:
                raise RuntimeOperationError(
                    "paper exposure is blocked because persisted runtime state is unavailable"
                ) from exc
            if persisted is None:
                raise RuntimeOperationError("paper exposure requires persisted runtime state")
            persisted_latch = persisted.get("emergency_stop_latched")
            if type(persisted_latch) is not bool:
                raise RuntimeOperationError("paper exposure is blocked by an invalid stop latch")
            if persisted_latch:
                self._snapshot.emergency_stop_latched = True
            if persisted_latch or self._snapshot.emergency_stop_latched:
                raise RuntimeOperationError("emergency stop is latched; paper exposure is blocked")
            if (
                persisted.get("research_only") is not True
                or self._snapshot.research_only is not True
                or persisted.get("execution_validated") is not False
                or self._snapshot.execution_validated is not False
            ):
                raise RuntimeOperationError(
                    "paper exposure requires the unvalidated research runtime"
                )
            required_state = (
                OwnerRuntimeState.RUNNING
                if self._market_data_source == OFFLINE_PAPER_RUNTIME
                else OwnerRuntimeState.STOPPED
            )
            if (
                persisted.get("state") != required_state.value
                or self._snapshot.state is not required_state
            ):
                raise RuntimeOperationError("paper exposure requires its authorized offline state")
            expected_source = (
                OFFLINE_PAPER_RUNTIME
                if self._market_data_source == OFFLINE_PAPER_RUNTIME
                else SYNTHETIC_FIXTURE_RUNTIME
            )
            if (
                persisted.get("market_data_source") != expected_source
                or persisted.get("market_data_source_identity") != self._market_data_source_identity
            ):
                raise RuntimeOperationError(
                    "paper exposure offline runtime identity is inconsistent"
                )
            return journal.apply(command)

    def read_synthetic_paper_journal(self) -> tuple[dict[str, object], PaperJournalSnapshot]:
        """Read a consistent fixture-journal view under the runtime safety lock."""
        with self._lock:
            return self.status(), PaperJournal.read_only_snapshot(self.store.path)

    def _market_data_age_locked(self) -> float | None:
        received = _parse_utc(self._snapshot.market_data_received_at_utc)
        if received is None:
            return None
        return max(0.0, (_utc_now() - received).total_seconds())

    def status(self) -> dict[str, object]:
        with self._lock:
            result: dict[str, object] = asdict(self._snapshot)
            result["state"] = self._snapshot.state.value
            result["mode"] = RUNTIME_MODE
            result["market_data_source"] = self._snapshot.market_data_source
            result["market_data_source_identity"] = self._snapshot.market_data_source_identity
            result["market_data_age_seconds"] = self._market_data_age_locked()
            result["market_data_freshness_limit_seconds"] = DATA_FRESHNESS_LIMIT_SECONDS
            if (
                result["market_data_status"] == "FRESH"
                and isinstance(result["market_data_age_seconds"], (int, float))
                and result["market_data_age_seconds"] > DATA_FRESHNESS_LIMIT_SECONDS
            ):
                result["market_data_status"] = "STALE"
            result["uptime_seconds"] = self._uptime_locked()
            result["private_execution"] = "NOT_IMPLEMENTED"
            result["live_trading_enabled"] = False
            result["owner_live_authorized"] = False
            result["model_evaluation"] = {
                "occurred_at_utc": self._snapshot.last_model_evaluation_utc,
                "source": self._snapshot.last_model_evaluation_source,
                "decision": self._snapshot.last_decision,
                "no_trade_reason": self._snapshot.no_trade_reason,
                "research_only": self._snapshot.research_only,
                "execution_validated": self._snapshot.execution_validated,
            }
            return result

    def _uptime_locked(self) -> float:
        started = _parse_utc(self._snapshot.started_at_utc)
        if started is None:
            return self._snapshot.last_session_uptime_seconds
        if self._snapshot.state in {
            OwnerRuntimeState.STARTING,
            OwnerRuntimeState.RUNNING,
            OwnerRuntimeState.PAUSED,
            OwnerRuntimeState.DEGRADED,
            OwnerRuntimeState.STOPPING,
        }:
            return max(0.0, (_utc_now() - started).total_seconds())
        return self._snapshot.last_session_uptime_seconds

    def recent_errors(self, limit: int = 50) -> list[dict[str, str]]:
        return [
            event
            for event in self.store.recent_events(limit)
            if event["level"] in {"ERROR", "WARNING"}
        ]

    def recent_events(self, limit: int = 100) -> list[dict[str, str]]:
        """Return bounded persisted runtime events for the offline operator trace."""
        return self.store.recent_events(limit)

    def recent_event_window(self, limit: int = 100) -> RuntimeEventWindow:
        """Return bounded events with total-count completeness metadata."""
        return self.store.recent_event_window(limit)

    def _run_worker(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                self._snapshot.last_heartbeat_utc = _utc_text()
                try:
                    self._persist_locked()
                except RuntimeOperationError:
                    self._stop_event.set()
                    return
            try:
                price = self._index_reader()
                if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
                    raise ValueError("public index reader returned an invalid decimal price")
            except Exception as exc:  # network and decoding errors become visible degraded state
                self._record_poll_error(exc)
            else:
                self._record_sample(price)
            self._stop_event.wait(self._poll_interval_seconds)

    def _record_poll_error(self, exc: Exception) -> None:
        error_text = f"{type(exc).__name__}: {str(exc)[:250]}"
        with self._lock:
            self._snapshot.poll_error_count += 1
            self._snapshot.consecutive_poll_errors += 1
            self._snapshot.market_data_status = (
                (
                    "REPLAY_ERROR"
                    if self._market_data_source == "VERIFIED_OFFLINE_REPLAY"
                    else "STALE"
                )
                if self._snapshot.market_data_received_at_utc
                else "UNAVAILABLE"
            )
            self._snapshot.last_error = error_text
            if self._snapshot.state in {
                OwnerRuntimeState.STARTING,
                OwnerRuntimeState.RUNNING,
            }:
                self._transition_locked(
                    OwnerRuntimeState.DEGRADED,
                    kind="PUBLIC_POLL_ERROR",
                    message=error_text,
                    level="ERROR",
                )
            else:
                self._persist_locked(self._event_locked("ERROR", "PUBLIC_POLL_ERROR", error_text))

    def _record_sample(self, price: Decimal) -> None:
        now = _utc_now()
        now_text = _utc_text(now)
        with self._lock:
            previous = _parse_utc(self._snapshot.market_data_received_at_utc)
            if previous is not None:
                elapsed = (now - previous).total_seconds()
                if elapsed > max(3.0 * self._poll_interval_seconds, 30.0):
                    self._snapshot.gap_count += 1
            recovered = self._snapshot.consecutive_poll_errors > 0
            self._snapshot.market_data_status = (
                "OFFLINE_REPLAY"
                if self._market_data_source == "VERIFIED_OFFLINE_REPLAY"
                else "FRESH"
            )
            self._snapshot.market_data_received_at_utc = now_text
            self._snapshot.market_data_source_time_utc = None
            self._snapshot.market_data_index_price = format(price, "f")
            self._snapshot.market_data_sample_count += 1
            self._snapshot.market_data_source = self._market_data_source
            self._snapshot.market_data_source_identity = self._market_data_source_identity
            self._snapshot.consecutive_poll_errors = 0
            self._snapshot.last_error = None
            if self._snapshot.state in {
                OwnerRuntimeState.STARTING,
                OwnerRuntimeState.DEGRADED,
            }:
                self._transition_locked(
                    OwnerRuntimeState.RUNNING,
                    kind="PUBLIC_DATA_RECOVERED" if recovered else "PUBLIC_DATA_READY",
                    message=(
                        "Public BTC/USDC index polling recovered."
                        if recovered
                        else "Public BTC/USDC index sample received."
                    ),
                    level="WARNING" if recovered else "INFO",
                )
            else:
                self._persist_locked()
            if self._snapshot.state is OwnerRuntimeState.RUNNING:
                self._record_no_trade_evaluation_locked(now_text)

    def _record_no_trade_evaluation_locked(self, now_text: str) -> None:
        self._snapshot.last_model_evaluation_utc = now_text
        self._snapshot.last_model_evaluation_source = (
            "NO_ORDER_OFFLINE_REPLAY_GATE.v1"
            if self._market_data_source == "VERIFIED_OFFLINE_REPLAY"
            else "NO_ORDER_RUNTIME_SAFETY_GATE.v1"
        )
        self._snapshot.last_decision = "NO_TRADE"
        self._snapshot.no_trade_reason = NO_TRADE_REASON
        self._snapshot.research_only = True
        self._snapshot.execution_validated = False
        self._persist_locked(
            self._event_locked(
                "INFO",
                "RESEARCH_ONLY_NO_TRADE",
                "Safety-gate evaluation returned NO_TRADE; no Q/P or execution action was run.",
            )
        )
