from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from collections.abc import Callable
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
from ov1.execution.paper import (
    CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
    PAPER_PROVENANCE_LABELS,
    PAPER_PUBLIC_MARKET_LABEL,
    REAL_PUBLIC_MARKET_OBSERVATION_LABEL,
    SYNTHETIC_FIXTURE_LABEL,
    PaperCommand,
)
from ov1.market.deribit.eth_usdc_options import (
    KNOWN_TEMPORAL_QUALITIES,
    STRATEGY_ADMISSIBLE_TEMPORAL_QUALITIES,
    TEMPORAL_QUALITY_SINGLE_POINT,
    TEMPORAL_QUALITY_UNQUALIFIED,
    TEMPORAL_QUALITY_UNKNOWN,
)
from ov1.market.deribit.eth_usdc_options_stream import (
    ACTIONABILITY_BLOCKED,
    ACTIONABLE_VERIFIED,
    OBSERVED_INVALID,
    OBSERVED_UNQUALIFIED,
)
from ov1.market.deribit.public_http import DeribitPublicHTTP

from .store import RuntimeEvent, RuntimeEventWindow, RuntimeStore, RuntimeStoreError

PUBLIC_POLL_SECONDS = 10.0
PUBLIC_READ_TIMEOUT_SECONDS = 5.0
DATA_FRESHNESS_LIMIT_SECONDS = 60.0
RUNTIME_MODE = "NO_ORDER"
SYNTHETIC_FIXTURE_RUNTIME = "SYNTHETIC_FIXTURE"
OFFLINE_PAPER_RUNTIME = "OFFLINE_PAPER"
PUBLIC_BOOK_STREAM_RUNTIME = "DERIBIT_PUBLIC_BOOK_STREAM"
PUBLIC_BOOK_NO_RECONNECT_BASIS = "ONE_BOUNDED_PUBLIC_WS_SESSION_NO_AUTO_RECONNECT"
CONTROLLED_SYNTHETIC_BOOK_STREAM_RUNTIME = "CONTROLLED_SYNTHETIC_BOOK_STREAM"
CONTROLLED_SYNTHETIC_BOOK_NO_RECONNECT_BASIS = (
    "ONE_BOUNDED_CONTROLLED_SYNTHETIC_WS_SESSION_NO_AUTO_RECONNECT"
)
BOOK_STREAM_RUNTIME_MODES = frozenset(
    {PUBLIC_BOOK_STREAM_RUNTIME, CONTROLLED_SYNTHETIC_BOOK_STREAM_RUNTIME}
)
BOOK_STREAM_RUNTIME_PROVENANCE = {
    PUBLIC_BOOK_STREAM_RUNTIME: REAL_PUBLIC_MARKET_OBSERVATION_LABEL,
    CONTROLLED_SYNTHETIC_BOOK_STREAM_RUNTIME: CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
}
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
    last_observation_classification: str | None = None
    last_actionability_classification: str = ACTIONABILITY_BLOCKED
    last_actionability_reason_code: str | None = "NO_OBSERVATION"
    market_data_source: str = "DERIBIT_PUBLIC_TEST_HTTP"
    market_data_source_identity: str | None = None
    last_book_instrument_name: str | None = None
    last_book_change_id: int | None = None
    last_book_event_sha256: str | None = None
    last_book_connection_id: str | None = None
    last_book_observation_epoch_id: str | None = None
    last_book_record_sequence: int | None = None
    last_book_temporal_quality: str | None = None
    last_book_temporal_quality_reason_code: str | None = None
    last_book_temporal_quality_trigger_payload_sha256: str | None = None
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


def _optional_int(value: object, key: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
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
            PUBLIC_BOOK_STREAM_RUNTIME,
            CONTROLLED_SYNTHETIC_BOOK_STREAM_RUNTIME,
        }:
            raise ValueError("unsupported runtime market-data source")
        if market_data_source in {
            "VERIFIED_OFFLINE_REPLAY",
            SYNTHETIC_FIXTURE_RUNTIME,
            OFFLINE_PAPER_RUNTIME,
            PUBLIC_BOOK_STREAM_RUNTIME,
            CONTROLLED_SYNTHETIC_BOOK_STREAM_RUNTIME,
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
        elif market_data_source in BOOK_STREAM_RUNTIME_MODES and (
            index_reader is not None
            or offline_paper_worker is not None
            or offline_paper_database_root is not None
            or offline_paper_new_run is not None
        ):
            raise ValueError("book stream runtime forbids index polling and offline workers")
        elif (
            offline_paper_worker is not None
            or offline_paper_database_root is not None
            or offline_paper_new_run is not None
        ):
            raise ValueError("offline paper worker settings require OFFLINE_PAPER mode")
        self.store = store
        self.settings = settings or Settings.for_no_order_runtime()
        if market_data_source in {OFFLINE_PAPER_RUNTIME, *BOOK_STREAM_RUNTIME_MODES} and (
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
            if market_data_source in {OFFLINE_PAPER_RUNTIME, *BOOK_STREAM_RUNTIME_MODES}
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
            reconnect_count=(0 if self._market_data_source in BOOK_STREAM_RUNTIME_MODES else None),
            reconnect_count_basis=(
                self._book_reconnect_basis()
                if self._market_data_source in BOOK_STREAM_RUNTIME_MODES
                else "NOT_APPLICABLE_HTTP_POLLING_HAS_NO_PERSISTENT_CONNECTION"
            ),
        )
        self._restore()

    def _book_reconnect_basis(self) -> str:
        if self._market_data_source == PUBLIC_BOOK_STREAM_RUNTIME:
            return PUBLIC_BOOK_NO_RECONNECT_BASIS
        if self._market_data_source == CONTROLLED_SYNTHETIC_BOOK_STREAM_RUNTIME:
            return CONTROLLED_SYNTHETIC_BOOK_NO_RECONNECT_BASIS
        raise RuntimeOperationError("book reconnect basis requested outside a book-stream runtime")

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
            PUBLIC_BOOK_STREAM_RUNTIME,
            CONTROLLED_SYNTHETIC_BOOK_STREAM_RUNTIME,
        ):
            raise RuntimeStoreError("persisted runtime market-data source is invalid")
        if self._market_data_source == OFFLINE_PAPER_RUNTIME and (
            previous_data_source != OFFLINE_PAPER_RUNTIME
            or previous_source_identity != self._market_data_source_identity
        ):
            raise RuntimeStoreError("persisted offline paper runtime identity differs")
        if self._market_data_source in BOOK_STREAM_RUNTIME_MODES and (
            previous_data_source != self._market_data_source
            or previous_source_identity != self._market_data_source_identity
        ):
            raise RuntimeStoreError("persisted book stream runtime identity differs")
        reconnect_count = persisted.get("reconnect_count")
        reconnect_basis = persisted.get("reconnect_count_basis")
        if self._market_data_source in BOOK_STREAM_RUNTIME_MODES:
            if type(reconnect_count) is not int or reconnect_count != 0:
                raise RuntimeStoreError("persisted book stream reconnect count is invalid")
            if reconnect_basis != self._book_reconnect_basis():
                raise RuntimeStoreError("persisted book stream reconnect basis is invalid")
        elif reconnect_count is not None:
            raise RuntimeStoreError("persisted reconnect count is invalid for HTTP polling")
        elif reconnect_basis not in (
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
        last_observation_classification = _optional_text(
            persisted.get("last_observation_classification"),
            "last_observation_classification",
        )
        last_actionability_classification = _optional_text(
            persisted.get("last_actionability_classification"),
            "last_actionability_classification",
        ) or ACTIONABILITY_BLOCKED
        if last_observation_classification not in {
            None,
            OBSERVED_UNQUALIFIED,
            OBSERVED_INVALID,
        } or last_actionability_classification not in {
            ACTIONABILITY_BLOCKED,
            ACTIONABLE_VERIFIED,
        }:
            raise RuntimeStoreError("persisted observation/actionability classification is invalid")
        if (
            last_observation_classification == OBSERVED_INVALID
            and last_actionability_classification != ACTIONABILITY_BLOCKED
        ):
            raise RuntimeStoreError("invalid observations cannot restore as actionable")
        last_actionability_reason_code = _optional_text(
            persisted.get("last_actionability_reason_code"),
            "last_actionability_reason_code",
        )
        last_book_temporal_quality = persisted.get("last_book_temporal_quality")
        if last_book_temporal_quality is None and persisted.get("last_book_change_id") is not None:
            # Older snapshots did not persist temporal quality. Restore them as
            # UNKNOWN so they require a fresh epoch before any later promotion.
            last_book_temporal_quality = TEMPORAL_QUALITY_UNKNOWN
        if last_book_temporal_quality is not None and (
            type(last_book_temporal_quality) is not str
            or last_book_temporal_quality not in KNOWN_TEMPORAL_QUALITIES
        ):
            raise RuntimeStoreError("persisted book temporal quality is invalid")
        last_book_temporal_quality_reason = _optional_text(
            persisted.get("last_book_temporal_quality_reason_code"),
            "last_book_temporal_quality_reason_code",
        )
        if last_book_temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED:
            if last_book_temporal_quality_reason != "EVENT_TIMESTAMP_REGRESSION":
                raise RuntimeStoreError("persisted unqualified book lacks its temporal reason")
        elif last_book_temporal_quality_reason is not None:
            raise RuntimeStoreError("persisted qualified book has temporal regression metadata")
        if (
            persisted.get("last_book_change_id") is not None
            and last_book_temporal_quality == TEMPORAL_QUALITY_UNKNOWN
        ):
            # Older snapshots and explicit UNKNOWN quality remain observable,
            # but never restore as strategy-actionable.
            last_actionability_classification = ACTIONABILITY_BLOCKED
            last_actionability_reason_code = (
                last_actionability_reason_code or "TEMPORAL_QUALITY_UNKNOWN"
            )
        if (
            last_book_temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED
            and last_actionability_classification != ACTIONABILITY_BLOCKED
        ):
            raise RuntimeStoreError("temporally unqualified book cannot restore as actionable")
        last_book_temporal_quality_trigger = _optional_text(
            persisted.get("last_book_temporal_quality_trigger_payload_sha256"),
            "last_book_temporal_quality_trigger_payload_sha256",
        )
        if last_book_temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED:
            if re.fullmatch(r"[0-9a-f]{64}", last_book_temporal_quality_trigger or "") is None:
                raise RuntimeStoreError("persisted unqualified book lacks its trigger hash")
        elif last_book_temporal_quality_trigger is not None:
            raise RuntimeStoreError("qualified book has unexpected temporal trigger metadata")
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
            last_observation_classification=last_observation_classification,
            last_actionability_classification=last_actionability_classification,
            last_actionability_reason_code=last_actionability_reason_code,
            market_data_source=previous_data_source,
            market_data_source_identity=_optional_text(
                previous_source_identity, "market_data_source_identity"
            ),
            last_book_instrument_name=_optional_text(
                persisted.get("last_book_instrument_name"), "last_book_instrument_name"
            ),
            last_book_change_id=_optional_int(
                persisted.get("last_book_change_id"), "last_book_change_id"
            ),
            last_book_event_sha256=_optional_text(
                persisted.get("last_book_event_sha256"), "last_book_event_sha256"
            ),
            last_book_connection_id=_optional_text(
                persisted.get("last_book_connection_id"), "last_book_connection_id"
            ),
            last_book_observation_epoch_id=_optional_text(
                persisted.get("last_book_observation_epoch_id"), "last_book_observation_epoch_id"
            ),
            last_book_record_sequence=_optional_int(
                persisted.get("last_book_record_sequence"), "last_book_record_sequence"
            ),
            last_book_temporal_quality=last_book_temporal_quality,
            last_book_temporal_quality_reason_code=last_book_temporal_quality_reason,
            last_book_temporal_quality_trigger_payload_sha256=last_book_temporal_quality_trigger,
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
            reconnect_count=(0 if self._market_data_source in BOOK_STREAM_RUNTIME_MODES else None),
            reconnect_count_basis=(
                self._book_reconnect_basis()
                if self._market_data_source in BOOK_STREAM_RUNTIME_MODES
                else "NOT_APPLICABLE_HTTP_POLLING_HAS_NO_PERSISTENT_CONNECTION"
            ),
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
            if self._market_data_source in BOOK_STREAM_RUNTIME_MODES:
                if self._index_reader is not None or self.settings.live_trading_enabled or self.settings.owner_live_authorized:
                    raise RuntimeOperationError("book stream runtime requires no-order mode and no polling reader")
                if self.settings.deribit_client_id or self.settings.deribit_client_secret:
                    raise RuntimeOperationError("book stream runtime does not accept credentials")
                public_source = self._market_data_source == PUBLIC_BOOK_STREAM_RUNTIME
                now = _utc_now()
                self._snapshot.started_at_utc = _utc_text(now)
                self._snapshot.stopped_at_utc = None
                self._snapshot.last_session_uptime_seconds = 0.0
                self._snapshot.last_error = None
                self._snapshot.market_data_status = (
                    "AWAITING_PUBLIC_BOOK" if public_source else "AWAITING_CONTROLLED_FIXTURE_BOOK"
                )
                self._snapshot.consecutive_poll_errors = 0
                self._snapshot.last_decision = "NOT_EVALUATED"
                self._snapshot.no_trade_reason = (
                    NO_TRADE_REASON if public_source else CONTROLLED_SYNTHETIC_FIXTURE_LABEL
                )
                self._stop_event = threading.Event()
                self._worker = None
                self._transition_locked(
                    OwnerRuntimeState.STARTING,
                    kind=(
                        "PUBLIC_BOOK_RUNTIME_START"
                        if public_source
                        else "CONTROLLED_FIXTURE_BOOK_RUNTIME_START"
                    ),
                    message=(
                        "No-order public book runtime started; awaiting its single bounded stream session."
                        if public_source
                        else "Isolated controlled-fixture book runtime started; no public provenance is claimed."
                    ),
                )
                self._transition_locked(
                    OwnerRuntimeState.RUNNING,
                    kind=(
                        "PUBLIC_BOOK_RUNTIME_RUNNING"
                        if public_source
                        else "CONTROLLED_FIXTURE_BOOK_RUNTIME_RUNNING"
                    ),
                    message=(
                        "Public book runtime is running in NO_TRADE mode without an order route."
                        if public_source
                        else "Controlled synthetic book runtime is running in NO_TRADE mode without an order route."
                    ),
                )
                return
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
                    else "Public book stream runtime paused."
                    if self._market_data_source == PUBLIC_BOOK_STREAM_RUNTIME
                    else "Controlled synthetic book stream runtime paused."
                    if self._market_data_source == CONTROLLED_SYNTHETIC_BOOK_STREAM_RUNTIME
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
                or self._market_data_source in BOOK_STREAM_RUNTIME_MODES
                or (age is not None and age <= DATA_FRESHNESS_LIMIT_SECONDS)
                else OwnerRuntimeState.DEGRADED
            )
            self._transition_locked(
                target,
                kind="RESUME",
                message=(
                    "Offline synthetic quote replay resumed."
                    if self._market_data_source == OFFLINE_PAPER_RUNTIME
                    else "Public book stream runtime resumed without reconnecting."
                    if self._market_data_source == PUBLIC_BOOK_STREAM_RUNTIME
                    else "Controlled synthetic book stream runtime resumed without reconnecting."
                    if self._market_data_source == CONTROLLED_SYNTHETIC_BOOK_STREAM_RUNTIME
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
                    else "Stopping the bounded public book runtime and persisting state."
                    if self._market_data_source == PUBLIC_BOOK_STREAM_RUNTIME
                    else "Stopping the controlled synthetic book runtime and persisting state."
                    if self._market_data_source == CONTROLLED_SYNTHETIC_BOOK_STREAM_RUNTIME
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
        quote_time_utc: datetime,
        provenance_label: str = SYNTHETIC_FIXTURE_LABEL,
        decision_evidence_sha256: str | None = None,
    ) -> PaperDecisionResult:
        """Hash-link a decision and optional fill before runtime telemetry."""
        if self._market_data_source != OFFLINE_PAPER_RUNTIME:
            raise RuntimeOperationError("synthetic decision logging requires OFFLINE_PAPER mode")
        if not all(
            type(value) is str and value
            for value in (session_id, quote_id, action, reason_code)
        ):
            raise RuntimeOperationError("synthetic decision identity is invalid")
        if provenance_label not in PAPER_PROVENANCE_LABELS:
            raise RuntimeOperationError("synthetic decision provenance is invalid")
        if decision_evidence_sha256 is not None and (
            type(decision_evidence_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", decision_evidence_sha256) is None
        ):
            raise RuntimeOperationError("synthetic decision evidence hash is invalid")
        if action not in {"BUY", "HOLD", "CLOSE", "NO_TRADE"}:
            raise RuntimeOperationError("synthetic decision action is invalid")
        if re.fullmatch(r"[0-9a-f]{64}", fixture_source_identity) is None:
            raise RuntimeOperationError("synthetic fixture source identity is invalid")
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
                occurred_at_utc=quote_time_utc,
                command=command,
                provenance_label=provenance_label,
                decision_evidence_sha256=decision_evidence_sha256,
            )
            prior_evaluation_at = _parse_utc(self._snapshot.last_model_evaluation_utc)
            is_not_older_than_projection = (
                prior_evaluation_at is None or quote_time_utc >= prior_evaluation_at
            )
            projection_changed = (
                self._snapshot.last_decision != action
                or self._snapshot.no_trade_reason != reason_code
                or self._snapshot.last_model_evaluation_utc != _utc_text(quote_time_utc)
                or self._snapshot.last_model_evaluation_source != provenance_label
            )
            if is_not_older_than_projection and (
                not result.already_applied or projection_changed
            ):
                self._snapshot.last_heartbeat_utc = _utc_text()
                self._snapshot.last_model_evaluation_utc = _utc_text(quote_time_utc)
                self._snapshot.last_model_evaluation_source = provenance_label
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
                                "provenance": provenance_label,
                                "source_identity": fixture_source_identity,
                            },
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                    )
                )
            return result

    def _validate_book_observation_epoch_locked(
        self,
        *,
        instrument_name: str,
        frame_kind: str,
        change_id: int,
        prev_change_id: int | None,
        record_sequence: int,
        connection_id: str,
        observation_epoch_id: str,
        reconnect_gap_class: str | None,
        temporal_quality: str,
        temporal_quality_reason_code: str | None,
        temporal_quality_trigger_payload_sha256: str | None,
        source_payload_sha256: str,
        venue_timestamp_utc: datetime,
        received_at_utc: datetime,
        allow_unqualified: bool,
    ) -> None:
        """Validate sticky event-time quality and reconnect epochs under the lock."""
        snapshot = self._snapshot
        if (
            type(connection_id) is not str
            or not connection_id
            or type(observation_epoch_id) is not str
            or not observation_epoch_id
            or type(record_sequence) is not int
            or record_sequence <= 0
            or type(temporal_quality) is not str
            or temporal_quality not in KNOWN_TEMPORAL_QUALITIES
        ):
            raise RuntimeOperationError("book epoch identity or temporal quality is invalid")
        if temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED:
            if (
                temporal_quality_reason_code != "EVENT_TIMESTAMP_REGRESSION"
                or type(temporal_quality_trigger_payload_sha256) is not str
                or re.fullmatch(r"[0-9a-f]{64}", temporal_quality_trigger_payload_sha256) is None
            ):
                raise RuntimeOperationError(
                    "unqualified book state lacks timestamp-regression provenance"
                )
            if not allow_unqualified:
                raise RuntimeOperationError(
                    "temporally unqualified book cannot enter decision evaluation"
                )
        elif (
            temporal_quality_reason_code is not None
            or temporal_quality_trigger_payload_sha256 is not None
        ):
            raise RuntimeOperationError(
                "qualified book state carries inconsistent temporal metadata"
            )

        previous_change_id = snapshot.last_book_change_id
        previous_epoch_id = snapshot.last_book_observation_epoch_id
        previous_connection_id = snapshot.last_book_connection_id
        previous_quality = snapshot.last_book_temporal_quality
        previous_trigger_hash = snapshot.last_book_temporal_quality_trigger_payload_sha256
        if previous_change_id is None:
            if frame_kind != "book_snapshot" or prev_change_id is not None or reconnect_gap_class is not None:
                raise RuntimeOperationError("book observations require an initial priming snapshot")
            if temporal_quality not in {TEMPORAL_QUALITY_SINGLE_POINT, TEMPORAL_QUALITY_UNKNOWN}:
                raise RuntimeOperationError(
                    "initial snapshot temporal quality must be single-point or explicitly unknown"
                )
            return

        new_epoch = observation_epoch_id != previous_epoch_id
        if new_epoch:
            if (
                frame_kind != "book_snapshot"
                or prev_change_id is not None
                or reconnect_gap_class != "GAP_UNKNOWN"
                or connection_id == previous_connection_id
                or temporal_quality != TEMPORAL_QUALITY_SINGLE_POINT
                or temporal_quality_reason_code is not None
            ):
                raise RuntimeOperationError(
                    "reconnect must start a new observation epoch with a fresh snapshot and explicit GAP_UNKNOWN"
                )
            if not allow_unqualified and previous_quality in {
                TEMPORAL_QUALITY_UNQUALIFIED,
                TEMPORAL_QUALITY_UNKNOWN,
            }:
                raise RuntimeOperationError(
                    "a fresh observation epoch does not establish absolute clock actionability"
                )
            prior_receive_time = _parse_utc(snapshot.market_data_received_at_utc)
            if prior_receive_time is not None and received_at_utc < prior_receive_time:
                raise RuntimeOperationError("public book local receive time regressed across epochs")
            return

        if (
            previous_epoch_id is None
            or connection_id != previous_connection_id
            or reconnect_gap_class is not None
            or frame_kind != "book_change"
            or prev_change_id != previous_change_id
            or change_id <= previous_change_id
            or snapshot.last_book_record_sequence is None
            or record_sequence <= snapshot.last_book_record_sequence
        ):
            raise RuntimeOperationError("public book event is out of order or has a sequence gap")
        if (
            previous_quality in {TEMPORAL_QUALITY_UNQUALIFIED, TEMPORAL_QUALITY_UNKNOWN}
            and temporal_quality != previous_quality
        ):
            raise RuntimeOperationError(
                "book temporal quality cannot be promoted within an observation epoch"
            )
        if (
            previous_quality == TEMPORAL_QUALITY_UNQUALIFIED
            and temporal_quality_trigger_payload_sha256 != previous_trigger_hash
        ):
            raise RuntimeOperationError(
                "unqualified book descendants must preserve the original trigger hash"
            )
        prior_venue_time = _parse_utc(snapshot.market_data_source_time_utc)
        prior_receive_time = _parse_utc(snapshot.market_data_received_at_utc)
        timestamp_regressed = prior_venue_time is not None and venue_timestamp_utc < prior_venue_time
        if timestamp_regressed and temporal_quality != TEMPORAL_QUALITY_UNQUALIFIED:
            raise RuntimeOperationError("timestamp regression must remain temporally unqualified")
        if (
            temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED
            and previous_quality not in {TEMPORAL_QUALITY_UNQUALIFIED, TEMPORAL_QUALITY_UNKNOWN}
            and not timestamp_regressed
        ):
            raise RuntimeOperationError(
                "timestamp-unqualified transition lacks a regressing event timestamp"
            )
        if (
            temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED
            and previous_quality != TEMPORAL_QUALITY_UNQUALIFIED
            and temporal_quality_trigger_payload_sha256 != source_payload_sha256
        ):
            raise RuntimeOperationError("timestamp-regression trigger must bind the current raw frame")
        if prior_receive_time is not None and received_at_utc < prior_receive_time:
            raise RuntimeOperationError("public book local receive time regressed")

    def observe_public_book_frame(
        self,
        *,
        journal: PaperJournal,
        session_id: str,
        instrument_name: str,
        frame_kind: str,
        change_id: int,
        prev_change_id: int | None,
        frame_sha256: str,
        market_source_identity: str,
        venue_timestamp_utc: datetime,
        received_at_utc: datetime,
        processed_at_utc: datetime,
        actionability_classification: str,
        record_sequence: int,
        connection_id: str,
        observation_epoch_id: str,
        reconnect_gap_class: str | None,
        temporal_quality: str,
        temporal_quality_reason_code: str | None = None,
        temporal_quality_trigger_payload_sha256: str | None = None,
        quote_id: str | None = None,
        decision_reason: str | None = None,
        decision_source_identity: str | None = None,
        observation_provenance: str = REAL_PUBLIC_MARKET_OBSERVATION_LABEL,
        experiment_purpose: str = "ENGINEERING_RUNTIME_ONLY",
    ) -> str:
        """Persist one validated public book frame and its NO_TRADE projection.

        This boundary has no command or fill parameter. A book change is
        accepted only after its durable NO_TRADE journal decision exists.
        """
        if self._market_data_source not in BOOK_STREAM_RUNTIME_MODES:
            raise RuntimeOperationError("book observation requires a book stream runtime")
        if type(journal) is not PaperJournal:
            raise RuntimeOperationError("public book observation requires the existing paper journal")
        if not all(type(value) is str and value for value in (session_id, instrument_name)):
            raise RuntimeOperationError("public book session and instrument identity are invalid")
        if re.fullmatch(r"ETH_USDC-[0-9]{1,2}[A-Z]{3}[0-9]{2}-[0-9]+(?:\.[0-9]+)?-[CP]", instrument_name) is None:
            raise RuntimeOperationError("public book instrument identity is invalid")
        if frame_kind not in {"book_snapshot", "book_change"}:
            raise RuntimeOperationError("public book frame kind is invalid")
        if type(change_id) is not int or change_id <= 0:
            raise RuntimeOperationError("public book change ID is invalid")
        if prev_change_id is not None and (type(prev_change_id) is not int or prev_change_id <= 0):
            raise RuntimeOperationError("public book previous change ID is invalid")
        if frame_kind == "book_snapshot" and prev_change_id is not None:
            raise RuntimeOperationError("public book snapshot cannot have a previous change ID")
        if frame_kind == "book_change" and prev_change_id is None:
            raise RuntimeOperationError("public book change requires a previous change ID")
        if re.fullmatch(r"[0-9a-f]{64}", frame_sha256) is None:
            raise RuntimeOperationError("public book frame hash is invalid")
        if market_source_identity != self._market_data_source_identity:
            raise RuntimeOperationError("public book source identity differs from the selected instrument metadata")
        expected_provenance = BOOK_STREAM_RUNTIME_PROVENANCE[self._market_data_source]
        if observation_provenance != expected_provenance or experiment_purpose != "ENGINEERING_RUNTIME_ONLY":
            raise RuntimeOperationError("public book provenance or purpose is invalid")
        if actionability_classification != ACTIONABLE_VERIFIED:
            raise RuntimeOperationError(
                "unqualified observations cannot enter the decision projection"
            )
        if (
            type(temporal_quality) is not str
            or temporal_quality not in STRATEGY_ADMISSIBLE_TEMPORAL_QUALITIES
            or temporal_quality_reason_code is not None
            or temporal_quality_trigger_payload_sha256 is not None
        ):
            raise RuntimeOperationError("unknown or unqualified book cannot enter the decision projection")
        times = (venue_timestamp_utc, received_at_utc, processed_at_utc)
        if any(
            not isinstance(value, datetime)
            or value.tzinfo is None
            or value.utcoffset() != UTC.utcoffset(value)
            for value in times
        ) or processed_at_utc < received_at_utc:
            raise RuntimeOperationError("public book timestamps must be ordered aware UTC values")

        paper_snapshot = PaperJournal.read_only_snapshot(journal.path)
        paper_state = paper_snapshot.state
        if paper_state is None or paper_state.session_id != session_id:
            raise RuntimeOperationError("public book session does not match its fresh paper journal")
        opening = next(
            (event for event in paper_snapshot.events if event.event_type == "SESSION_OPENED"),
            None,
        )
        if opening is None or json.loads(opening.payload_json).get("provenance") != observation_provenance:
            raise RuntimeOperationError("paper journal provenance differs from the book stream source")

        decision_payload: dict[str, object] | None = None
        if frame_kind == "book_change":
            if not all(
                type(value) is str and value
                for value in (quote_id, decision_reason, decision_source_identity)
            ) or re.fullmatch(r"[0-9a-f]{64}", decision_source_identity or "") is None:
                raise RuntimeOperationError("public book change requires a durable decision identity")
            decision_event = next(
                (
                    event
                    for event in reversed(paper_snapshot.events)
                    if event.event_type == "PAPER_DECISION"
                    and json.loads(event.payload_json).get("quote_id") == quote_id
                ),
                None,
            )
            if decision_event is None:
                raise RuntimeOperationError("public book change has no durable paper decision")
            decision_payload = json.loads(decision_event.payload_json)
            if (
                decision_payload.get("action") != "NO_TRADE"
                or decision_payload.get("reason_code") != decision_reason
                or decision_payload.get("source_identity") != decision_source_identity
                or decision_payload.get("provenance") != PAPER_PUBLIC_MARKET_LABEL
            ):
                raise RuntimeOperationError("public book decision is not a matching NO_TRADE journal record")
        elif any(value is not None for value in (quote_id, decision_reason, decision_source_identity)):
            raise RuntimeOperationError("snapshot priming frame cannot carry a paper decision")

        with self._lock:
            if self._snapshot.emergency_stop_latched:
                raise RuntimeOperationError("public book observation is blocked by Emergency Stop")
            if self._snapshot.state is not OwnerRuntimeState.RUNNING:
                raise RuntimeOperationError("public book observation is blocked while runtime is not running")
            last_change_id = self._snapshot.last_book_change_id
            last_hash = self._snapshot.last_book_event_sha256
            last_instrument = self._snapshot.last_book_instrument_name
            if last_change_id is not None and change_id == last_change_id:
                if (
                    last_hash == frame_sha256
                    and last_instrument == instrument_name
                    and self._snapshot.last_book_connection_id == connection_id
                    and self._snapshot.last_book_observation_epoch_id == observation_epoch_id
                    and self._snapshot.last_book_record_sequence == record_sequence
                    and self._snapshot.last_book_temporal_quality == temporal_quality
                    and self._snapshot.last_book_temporal_quality_reason_code == temporal_quality_reason_code
                    and self._snapshot.last_actionability_reason_code is None
                ):
                    return "DUPLICATE_NOOP"
                raise RuntimeOperationError("duplicate public book change ID has conflicting evidence")
            if last_change_id is not None and instrument_name != last_instrument:
                raise RuntimeOperationError("public book instrument changed within the runtime session")
            self._validate_book_observation_epoch_locked(
                instrument_name=instrument_name,
                frame_kind=frame_kind,
                change_id=change_id,
                prev_change_id=prev_change_id,
                record_sequence=record_sequence,
                connection_id=connection_id,
                observation_epoch_id=observation_epoch_id,
                reconnect_gap_class=reconnect_gap_class,
                temporal_quality=temporal_quality,
                temporal_quality_reason_code=temporal_quality_reason_code,
                temporal_quality_trigger_payload_sha256=temporal_quality_trigger_payload_sha256,
                source_payload_sha256=frame_sha256,
                venue_timestamp_utc=venue_timestamp_utc,
                received_at_utc=received_at_utc,
                allow_unqualified=False,
            )

            self._snapshot.last_book_instrument_name = instrument_name
            self._snapshot.last_book_change_id = change_id
            self._snapshot.last_book_event_sha256 = frame_sha256
            self._snapshot.last_book_connection_id = connection_id
            self._snapshot.last_book_observation_epoch_id = observation_epoch_id
            self._snapshot.last_book_record_sequence = record_sequence
            self._snapshot.last_book_temporal_quality = temporal_quality
            self._snapshot.last_book_temporal_quality_reason_code = temporal_quality_reason_code
            self._snapshot.last_book_temporal_quality_trigger_payload_sha256 = (
                temporal_quality_trigger_payload_sha256
            )
            self._snapshot.market_data_status = (
                "PRIMING_SNAPSHOT" if frame_kind == "book_snapshot" else "FRESH"
            )
            self._snapshot.last_observation_classification = OBSERVED_UNQUALIFIED
            self._snapshot.last_actionability_classification = ACTIONABLE_VERIFIED
            self._snapshot.last_actionability_reason_code = None
            self._snapshot.market_data_received_at_utc = _utc_text(received_at_utc)
            self._snapshot.market_data_source_time_utc = _utc_text(venue_timestamp_utc)
            self._snapshot.market_data_sample_count += 1
            self._snapshot.market_data_source = self._market_data_source
            self._snapshot.market_data_source_identity = market_source_identity
            self._snapshot.last_heartbeat_utc = _utc_text(processed_at_utc)
            if frame_kind == "book_change":
                self._snapshot.last_model_evaluation_utc = _utc_text(processed_at_utc)
                self._snapshot.last_model_evaluation_source = observation_provenance
                self._snapshot.last_decision = "NO_TRADE"
                self._snapshot.no_trade_reason = decision_reason
            event_record = {
                "session_id": session_id,
                "instrument_name": instrument_name,
                "frame_kind": frame_kind,
                "change_id": change_id,
                "prev_change_id": prev_change_id,
                "record_sequence": record_sequence,
                "connection_id": connection_id,
                "observation_epoch_id": observation_epoch_id,
                "reconnect_gap_class": reconnect_gap_class,
                "frame_sha256": frame_sha256,
                "temporal_quality": temporal_quality,
                "temporal_quality_reason_code": temporal_quality_reason_code,
                "temporal_quality_trigger_payload_sha256": temporal_quality_trigger_payload_sha256,
                "metadata_identity_sha256": market_source_identity,
                "venue_timestamp_utc": _utc_text(venue_timestamp_utc),
                "local_received_at_utc": _utc_text(received_at_utc),
                "processed_at_utc": _utc_text(processed_at_utc),
                "observation_provenance": observation_provenance,
                "experiment_purpose": experiment_purpose,
                "observation_classification": OBSERVED_UNQUALIFIED,
                "actionability_classification": ACTIONABLE_VERIFIED,
                "actionability_reason_codes": [],
                "decision": "NO_TRADE" if frame_kind == "book_change" else None,
                "quote_id": quote_id,
                "decision_reason": decision_reason,
                "decision_source_identity_sha256": decision_source_identity,
            }
            self._persist_locked(
                self._event_locked(
                    "INFO",
                    "PUBLIC_BOOK_SNAPSHOT" if frame_kind == "book_snapshot" else "PUBLIC_BOOK_NO_TRADE",
                    json.dumps(event_record, sort_keys=True, separators=(",", ":")),
                )
            )
            return "ACCEPTED"

    def record_unqualified_public_book_observation(
        self,
        *,
        journal: PaperJournal,
        session_id: str,
        instrument_name: str,
        frame_kind: str,
        change_id: int,
        prev_change_id: int | None,
        frame_sha256: str,
        market_source_identity: str,
        venue_timestamp_utc: datetime,
        received_at_utc: datetime,
        processed_at_utc: datetime,
        reason_code: str,
        record_sequence: int,
        connection_id: str,
        observation_epoch_id: str,
        reconnect_gap_class: str | None,
        temporal_quality: str,
        temporal_quality_reason_code: str | None = None,
        temporal_quality_trigger_payload_sha256: str | None = None,
        observation_provenance: str = REAL_PUBLIC_MARKET_OBSERVATION_LABEL,
        experiment_purpose: str = "ENGINEERING_RUNTIME_ONLY",
    ) -> str:
        """Persist a validated observation without creating a strategy decision.

        This projection records chronology, provenance, and the explicit reason
        actionability is blocked. It never writes a paper-ledger decision.
        """
        if self._market_data_source not in BOOK_STREAM_RUNTIME_MODES:
            raise RuntimeOperationError("book observation requires a book stream runtime")
        if type(journal) is not PaperJournal:
            raise RuntimeOperationError("public book observation requires the existing paper journal")
        if not all(type(value) is str and value for value in (session_id, instrument_name)):
            raise RuntimeOperationError("public book session and instrument identity are invalid")
        if re.fullmatch(r"ETH_USDC-[0-9]{1,2}[A-Z]{3}[0-9]{2}-[0-9]+(?:\.[0-9]+)?-[CP]", instrument_name) is None:
            raise RuntimeOperationError("public book instrument identity is invalid")
        if frame_kind not in {"book_snapshot", "book_change"}:
            raise RuntimeOperationError("public book frame kind is invalid")
        if type(change_id) is not int or change_id <= 0:
            raise RuntimeOperationError("public book change ID is invalid")
        if prev_change_id is not None and (type(prev_change_id) is not int or prev_change_id <= 0):
            raise RuntimeOperationError("public book previous change ID is invalid")
        if frame_kind == "book_snapshot" and prev_change_id is not None:
            raise RuntimeOperationError("public book snapshot cannot have a previous change ID")
        if frame_kind == "book_change" and prev_change_id is None:
            raise RuntimeOperationError("public book change requires a previous change ID")
        if (
            type(temporal_quality) is not str
            or temporal_quality not in KNOWN_TEMPORAL_QUALITIES
            or (
                temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED
                and temporal_quality_reason_code != "EVENT_TIMESTAMP_REGRESSION"
            )
            or (
                temporal_quality != TEMPORAL_QUALITY_UNQUALIFIED
                and (temporal_quality_reason_code is not None or temporal_quality_trigger_payload_sha256 is not None)
            )
            or (
                temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED
                and (
                    type(temporal_quality_trigger_payload_sha256) is not str
                    or re.fullmatch(
                        r"[0-9a-f]{64}", temporal_quality_trigger_payload_sha256
                    ) is None
                )
            )
        ):
            raise RuntimeOperationError("public book temporal quality metadata is missing or inconsistent")
        if re.fullmatch(r"[0-9a-f]{64}", frame_sha256) is None:
            raise RuntimeOperationError("public book frame hash is invalid")
        if market_source_identity != self._market_data_source_identity:
            raise RuntimeOperationError("public book source identity differs from the selected instrument metadata")
        expected_provenance = BOOK_STREAM_RUNTIME_PROVENANCE[self._market_data_source]
        if observation_provenance != expected_provenance or experiment_purpose != "ENGINEERING_RUNTIME_ONLY":
            raise RuntimeOperationError("public book provenance or purpose is invalid")
        if type(reason_code) is not str or reason_code not in {
            "AUTHORITATIVE_CLOCK_ERROR_BOUND_UNAVAILABLE",
            "CLOCK_DRIFT_BOUND_UNKNOWN",
            "CLOCK_VALIDATION_NOT_PERFORMED",
            "FRESHNESS_NOT_ESTABLISHED",
            "SNAPSHOT_PRIMING_ONLY",
            "CLOCK_CONFIDENCE_INSUFFICIENT",
        }:
            raise RuntimeOperationError("public book observation requires an explicit blocked reason")
        times = (venue_timestamp_utc, received_at_utc, processed_at_utc)
        if any(
            not isinstance(value, datetime)
            or value.tzinfo is None
            or value.utcoffset() != UTC.utcoffset(value)
            for value in times
        ) or processed_at_utc < received_at_utc:
            raise RuntimeOperationError("public book timestamps must be ordered aware UTC values")

        paper_snapshot = PaperJournal.read_only_snapshot(journal.path)
        paper_state = paper_snapshot.state
        if paper_state is None or paper_state.session_id != session_id:
            raise RuntimeOperationError("public book session does not match its fresh paper journal")
        opening = next(
            (event for event in paper_snapshot.events if event.event_type == "SESSION_OPENED"),
            None,
        )
        if opening is None or json.loads(opening.payload_json).get("provenance") != observation_provenance:
            raise RuntimeOperationError("paper journal provenance differs from the book stream source")
        if (
            len(paper_snapshot.events) != 1
            or paper_state.initial_cash != Decimal("100")
            or paper_state.cash_balance != Decimal("100")
            or paper_state.position_quantity != 0
            or paper_state.cost_basis != 0
            or paper_state.realized_pnl != 0
            or paper_state.fees_paid != 0
            or paper_state.reserved_cash_usdc != 0
            or paper_state.aggregate_risk_exposure_usdc != 0
            or paper_state.open_paper_orders
        ):
            raise RuntimeOperationError("observation-only runtime requires a fresh flat 100 USDC paper journal")

        with self._lock:
            if self._snapshot.emergency_stop_latched:
                raise RuntimeOperationError("public book observation is blocked by Emergency Stop")
            if self._snapshot.state is not OwnerRuntimeState.RUNNING:
                raise RuntimeOperationError("public book observation is blocked while runtime is not running")
            last_change_id = self._snapshot.last_book_change_id
            last_hash = self._snapshot.last_book_event_sha256
            last_instrument = self._snapshot.last_book_instrument_name
            if last_change_id is not None and change_id == last_change_id:
                if (
                    last_hash == frame_sha256
                    and last_instrument == instrument_name
                    and self._snapshot.last_book_connection_id == connection_id
                    and self._snapshot.last_book_observation_epoch_id == observation_epoch_id
                    and self._snapshot.last_book_record_sequence == record_sequence
                    and self._snapshot.last_book_temporal_quality == temporal_quality
                    and self._snapshot.last_book_temporal_quality_trigger_payload_sha256 == temporal_quality_trigger_payload_sha256
                    and self._snapshot.last_book_temporal_quality_reason_code == temporal_quality_reason_code
                    and self._snapshot.last_actionability_reason_code == reason_code
                ):
                    return "DUPLICATE_NOOP"
                raise RuntimeOperationError("duplicate public book change ID has conflicting evidence")
            if last_change_id is not None and instrument_name != last_instrument:
                raise RuntimeOperationError("public book instrument changed within the runtime session")
            self._validate_book_observation_epoch_locked(
                instrument_name=instrument_name,
                frame_kind=frame_kind,
                change_id=change_id,
                prev_change_id=prev_change_id,
                record_sequence=record_sequence,
                connection_id=connection_id,
                observation_epoch_id=observation_epoch_id,
                reconnect_gap_class=reconnect_gap_class,
                temporal_quality=temporal_quality,
                temporal_quality_reason_code=temporal_quality_reason_code,
                temporal_quality_trigger_payload_sha256=temporal_quality_trigger_payload_sha256,
                source_payload_sha256=frame_sha256,
                venue_timestamp_utc=venue_timestamp_utc,
                received_at_utc=received_at_utc,
                allow_unqualified=True,
            )

            self._snapshot.last_book_instrument_name = instrument_name
            self._snapshot.last_book_change_id = change_id
            self._snapshot.last_book_event_sha256 = frame_sha256
            self._snapshot.last_book_connection_id = connection_id
            self._snapshot.last_book_observation_epoch_id = observation_epoch_id
            self._snapshot.last_book_record_sequence = record_sequence
            self._snapshot.last_book_temporal_quality = temporal_quality
            self._snapshot.last_book_temporal_quality_reason_code = temporal_quality_reason_code
            self._snapshot.last_book_temporal_quality_trigger_payload_sha256 = temporal_quality_trigger_payload_sha256
            self._snapshot.market_data_status = OBSERVED_UNQUALIFIED
            self._snapshot.last_observation_classification = OBSERVED_UNQUALIFIED
            self._snapshot.last_actionability_classification = ACTIONABILITY_BLOCKED
            self._snapshot.last_actionability_reason_code = reason_code
            self._snapshot.market_data_received_at_utc = _utc_text(received_at_utc)
            self._snapshot.market_data_source_time_utc = _utc_text(venue_timestamp_utc)
            self._snapshot.market_data_sample_count += 1
            self._snapshot.market_data_source = self._market_data_source
            self._snapshot.market_data_source_identity = market_source_identity
            self._snapshot.last_heartbeat_utc = _utc_text(processed_at_utc)
            payload = {
                "session_id": session_id,
                "instrument_name": instrument_name,
                "frame_kind": frame_kind,
                "change_id": change_id,
                "prev_change_id": prev_change_id,
                "record_sequence": record_sequence,
                "connection_id": connection_id,
                "observation_epoch_id": observation_epoch_id,
                "reconnect_gap_class": reconnect_gap_class,
                "frame_sha256": frame_sha256,
                "temporal_quality": temporal_quality,
                "temporal_quality_reason_code": temporal_quality_reason_code,
                "temporal_quality_trigger_payload_sha256": temporal_quality_trigger_payload_sha256,
                "source_identity_sha256": market_source_identity,
                "observation_provenance": observation_provenance,
                "experiment_purpose": experiment_purpose,
                "observation_classification": OBSERVED_UNQUALIFIED,
                "actionability_classification": ACTIONABILITY_BLOCKED,
                "reason_code": reason_code,
            }
            self._persist_locked(
                RuntimeEvent(
                    _utc_text(processed_at_utc),
                    "INFO",
                    "PUBLIC_BOOK_OBSERVATION_UNQUALIFIED",
                    json.dumps(payload, sort_keys=True, separators=(",", ":")),
                )
            )
            return "OBSERVED_UNQUALIFIED"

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
        reader = self._index_reader
        if reader is None:
            with self._lock:
                self._snapshot.last_error = "Public index reader is unavailable."
                if self._snapshot.state in {
                    OwnerRuntimeState.STARTING,
                    OwnerRuntimeState.RUNNING,
                }:
                    self._transition_locked(
                        OwnerRuntimeState.DEGRADED,
                        kind="POLL_START_FAILED",
                        message=self._snapshot.last_error,
                        level="ERROR",
                    )
            return
        while not self._stop_event.is_set():
            with self._lock:
                self._snapshot.last_heartbeat_utc = _utc_text()
                try:
                    self._persist_locked()
                except RuntimeOperationError:
                    self._stop_event.set()
                    return
            try:
                price = reader()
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
