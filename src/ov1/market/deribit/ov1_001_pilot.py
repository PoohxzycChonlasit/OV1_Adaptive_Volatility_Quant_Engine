from __future__ import annotations

import asyncio
import ctypes
import hashlib
import json
import math
import os
import shutil
import signal
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ov1.market.data import (
    DERIVATIVE_PRODUCT_SCOPE,
    MANIFEST_SCHEMA_VERSION_V2,
    NORMALIZER_VERSION_V2,
    CaptureIntegrityError,
    CaptureManifest,
    canonical_json,
    is_allowlisted_future_id,
    is_allowlisted_option_id,
    require_utc,
    utc_from_epoch_ms,
)
from ov1.market.deribit.public_capture import (
    PRODUCTION_HTTP_URL,
    PRODUCTION_WS_URL,
    CaptureDeadlineReached,
    PublicIntegrationBlocked,
    _commit_id,
    _http_call,
    _instrument_result,
    _receive_public_stream,
    _session_id,
    build_public_pilot_channels,
)
from ov1.market.normalize import (
    NormalizationError,
    normalize_session_streaming,
    normalized_bytes,
    replay_session,
    verify_normalized_session,
    verify_normalized_session_streaming,
)
from ov1.market.storage import (
    CaptureSessionWriter,
    load_session_manifest,
    verify_raw_session,
    verify_raw_session_stream,
)

MAX_OV1_001_PILOT_SECONDS = 14_400
PILOT_SELECTOR_VERSION = "ov1_001_nearest_safe_paired_moneyness.v1"
PILOT_CONFIG_DEFAULT = Path("configs/research/ov1_001_minimum_data_pilot.yaml")


class Ov1001PilotConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["ov1.ov1_001_public_data_pilot.v1"]
    profile_id: Literal["OV1-001-PUBLIC-READONLY-FOUR-HOUR"]
    endpoint_class: Literal["PRODUCTION_PUBLIC_READ_ONLY"]
    venue: Literal["DERIBIT"]
    product_scope: Literal["BTC_LINEAR_USDC_DERIVATIVES"]
    max_duration_seconds: int = Field(ge=60, le=MAX_OV1_001_PILOT_SECONDS)
    smoke_target_seconds: int = Field(ge=60, le=120)
    smoke_min_seconds: int = Field(ge=60, le=120)
    smoke_max_seconds: int = Field(ge=60, le=120)
    expiry_shutdown_margin_seconds: int = Field(ge=1)
    minimum_expiry_remaining_seconds: int = Field(ge=1)
    option_expiry_count: Literal[2]
    paired_strikes_per_expiry: Literal[3]
    strike_selection: Literal["ABS_LOG_MONEYNESS_THEN_ASCENDING_STRIKE"]
    expiry_selection: Literal["NEAREST_SAFE_ELIGIBLE_EXPIRIES"]
    matching_future_rule: Literal["EXACT_EXPIRATION_TIMESTAMP_IF_OPEN_AND_COMPLETE"]
    index_name: Literal["btc_usdc"]
    perpetual_instrument: Literal["BTC_USDC-PERPETUAL"]
    option_catalog_query: dict[str, str | bool]
    future_catalog_query: dict[str, str | bool]
    book_depth: Literal[10]
    channel_interval: Literal["100ms"]
    index_stale_seconds: int = Field(ge=10)
    selected_ticker_stale_seconds: int = Field(ge=30)
    startup_market_data_timeout_seconds: int = Field(ge=60, le=300)
    heartbeat_seconds: int = Field(ge=5, le=60)
    max_channels: Literal[64]
    max_instruments: Literal[15]
    max_records: int = Field(ge=500_000, le=2_000_000)
    max_chunk_bytes: int = Field(ge=1024, le=24 * 1024 * 1024)
    session_soft_limit_bytes: int = Field(ge=1024**3, le=8 * 1024**3)
    session_hard_limit_bytes: int = Field(ge=1024**3, le=8 * 1024**3)
    normalized_hard_limit_bytes: int = Field(ge=512 * 1024**2, le=8 * 1024**3)
    minimum_free_disk_bytes: int = Field(ge=256 * 1024**2, le=16 * 1024**3)
    minimum_startup_free_disk_bytes: int = Field(ge=1024**3, le=64 * 1024**3)
    minimum_available_ram_bytes: int = Field(ge=512 * 1024**2, le=16 * 1024**3)
    max_process_tree_rss_bytes: int = Field(ge=256 * 1024**2, le=4 * 1024**3)
    private_api_allowed: Literal[False]
    authenticated: Literal[False]
    orders_enabled: Literal[False]
    paper_execution_enabled: Literal[False]
    live_trading_enabled: Literal[False]
    owner_live_authorized: Literal[False]

    @model_validator(mode="after")
    def internally_consistent(self) -> Ov1001PilotConfig:
        if self.smoke_min_seconds > self.smoke_target_seconds:
            raise ValueError("smoke minimum cannot exceed its target")
        if self.smoke_target_seconds > self.smoke_max_seconds:
            raise ValueError("smoke target cannot exceed its maximum")
        if self.minimum_expiry_remaining_seconds != (
            self.max_duration_seconds + self.expiry_shutdown_margin_seconds
        ):
            raise ValueError("expiry cutoff must bind the pilot cap plus shutdown margin")
        if self.option_catalog_query != {
            "currency": "USDC",
            "kind": "option",
            "expired": False,
        }:
            raise ValueError("option discovery scope is fixed to public BTC USDC settlement")
        if self.future_catalog_query != {
            "currency": "USDC",
            "kind": "future",
            "expired": False,
        }:
            raise ValueError("future discovery scope is fixed to public BTC USDC settlement")
        if self.session_soft_limit_bytes >= self.session_hard_limit_bytes:
            raise ValueError("pilot soft storage limit must be below the hard limit")
        required_startup_disk = (
            self.session_hard_limit_bytes
            + self.normalized_hard_limit_bytes
            + self.minimum_free_disk_bytes
            + 512 * 1024**2
        )
        if self.minimum_startup_free_disk_bytes < required_startup_disk:
            raise ValueError(
                "pilot startup disk budget must cover raw and normalized hard limits, "
                "the runtime free-space reserve, and a 512 MiB metadata margin"
            )
        if self.max_chunk_bytes > self.session_hard_limit_bytes:
            raise ValueError("capture chunk bound must be below the session byte hard limit")
        return self


def load_pilot_config(path: Path = PILOT_CONFIG_DEFAULT) -> tuple[Ov1001PilotConfig, str]:
    raw = path.read_bytes()
    try:
        document = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ValueError(f"OV1-001 pilot YAML is invalid: {exc}") from exc
    config = Ov1001PilotConfig.model_validate(document)
    if config.max_duration_seconds != MAX_OV1_001_PILOT_SECONDS:
        raise ValueError("OV1-001 pilot duration cap must remain four hours")
    return config, hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True, slots=True)
class SelectedExpiry:
    expiration_timestamp: int
    expiration_utc: datetime
    option_ids: tuple[str, ...]
    paired_strikes: tuple[dict[str, str], ...]
    matching_future_id: str | None


@dataclass(frozen=True, slots=True)
class PilotSelection:
    as_of_utc: datetime
    index_price: Decimal
    minimum_expiry_remaining_seconds: int
    expiries: tuple[SelectedExpiry, ...]
    option_ids: tuple[str, ...]
    future_ids: tuple[str, ...]
    perpetual_metadata: dict[str, str | bool | None]

    @property
    def instrument_ids(self) -> tuple[str, ...]:
        return tuple(sorted((*self.option_ids, *self.future_ids, "BTC_USDC-PERPETUAL")))

    @property
    def q_cross_section_design(self) -> Literal["READY"]:
        return "READY"

    def to_dict(self) -> dict[str, Any]:
        return {
            "selector_version": PILOT_SELECTOR_VERSION,
            "selection_as_of_utc": self.as_of_utc.isoformat().replace("+00:00", "Z"),
            "selection_index_price_usdc_per_btc": format(self.index_price, "f"),
            "expiry_safety_rule": (
                "expiry at least four-hour cap plus 24-hour shutdown margin after selection time"
            ),
            "minimum_expiry_remaining_seconds": self.minimum_expiry_remaining_seconds,
            "q_cross_section_design": self.q_cross_section_design,
            "q_distribution_status": "NOT_CLAIMED_BEFORE_COLLECTION_AND_TAIL_RULE_RESOLUTION",
            "expiries": [
                {
                    "expiration_timestamp_ms": item.expiration_timestamp,
                    "expiration_utc": item.expiration_utc.isoformat().replace("+00:00", "Z"),
                    "option_ids": list(item.option_ids),
                    "paired_strikes": list(item.paired_strikes),
                    "matching_future_id": item.matching_future_id,
                }
                for item in self.expiries
            ],
            "option_ids": list(self.option_ids),
            "future_ids": list(self.future_ids),
            "perpetual_id": "BTC_USDC-PERPETUAL",
            "perpetual_metadata": self.perpetual_metadata,
            "all_instrument_ids": list(self.instrument_ids),
        }


class PilotResourcePreflightBlocked(RuntimeError):
    pass


def available_memory_bytes() -> int | None:
    if os.name == "nt":

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        query = kernel32.GlobalMemoryStatusEx
        query.argtypes = [ctypes.POINTER(MemoryStatus)]
        query.restype = ctypes.c_int
        return int(status.ullAvailPhys) if query(ctypes.byref(status)) else None
    if hasattr(os, "sysconf"):
        try:
            return int(os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"))
        except (OSError, ValueError):
            return None
    return None


def process_tree_resource_snapshot(root_pid: int | None = None) -> dict[str, Any]:
    """Return per-process RSS and aggregate CPU/RSS for the capture process tree."""
    if os.name != "nt":
        raise OSError("complete process-tree telemetry is implemented for Windows only")
    root = os.getpid() if root_pid is None else root_pid

    class ProcessEntry32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    class ProcessMemoryCountersEx(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    class FileTime(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    snapshot_fn = kernel32.CreateToolhelp32Snapshot
    snapshot_fn.argtypes = [wintypes.DWORD, wintypes.DWORD]
    snapshot_fn.restype = wintypes.HANDLE
    first_fn = kernel32.Process32FirstW
    first_fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry32W)]
    first_fn.restype = wintypes.BOOL
    next_fn = kernel32.Process32NextW
    next_fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry32W)]
    next_fn.restype = wintypes.BOOL
    open_process = kernel32.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE
    get_times = kernel32.GetProcessTimes
    get_times.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
    ]
    get_times.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL
    get_memory = psapi.GetProcessMemoryInfo
    get_memory.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(ProcessMemoryCountersEx),
        wintypes.DWORD,
    ]
    get_memory.restype = wintypes.BOOL

    snapshot = snapshot_fn(0x00000002, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(), "cannot enumerate process tree")
    parents: dict[int, int] = {}
    names: dict[int, str] = {}
    try:
        entry = ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(ProcessEntry32W)
        has_entry = first_fn(snapshot, ctypes.byref(entry))
        while has_entry:
            pid = int(entry.th32ProcessID)
            parents[pid] = int(entry.th32ParentProcessID)
            names[pid] = str(entry.szExeFile)
            has_entry = next_fn(snapshot, ctypes.byref(entry))
    finally:
        close_handle(snapshot)
    if root not in parents:
        raise OSError(f"capture process {root} disappeared during resource sampling")
    process_ids = {root}
    changed = True
    while changed:
        changed = False
        for pid, parent_pid in parents.items():
            if parent_pid in process_ids and pid not in process_ids:
                process_ids.add(pid)
                changed = True

    process_rows: list[dict[str, Any]] = []
    total_rss = 0
    total_cpu = 0.0
    for pid in sorted(process_ids):
        handle = open_process(0x1000 | 0x0010, False, pid)
        if not handle:
            error_code = ctypes.get_last_error()
            if error_code in {6, 87}:  # The enumerated process exited before sampling.
                continue
            raise OSError(error_code, f"cannot read capture child process {pid}")
        try:
            counters = ProcessMemoryCountersEx()
            counters.cb = ctypes.sizeof(ProcessMemoryCountersEx)
            if not get_memory(handle, ctypes.byref(counters), counters.cb):
                continue
            created, exited, kernel, user = FileTime(), FileTime(), FileTime(), FileTime()
            cpu_seconds = 0.0
            if get_times(
                handle,
                ctypes.byref(created),
                ctypes.byref(exited),
                ctypes.byref(kernel),
                ctypes.byref(user),
            ):
                kernel_ticks = (int(kernel.dwHighDateTime) << 32) | int(kernel.dwLowDateTime)
                user_ticks = (int(user.dwHighDateTime) << 32) | int(user.dwLowDateTime)
                cpu_seconds = (kernel_ticks + user_ticks) / 10_000_000
            rss = int(counters.WorkingSetSize)
            total_rss += rss
            total_cpu += cpu_seconds
            process_rows.append(
                {
                    "pid": pid,
                    "parent_pid": parents[pid],
                    "name": names.get(pid, ""),
                    "rss_bytes": rss,
                    "cpu_seconds": round(cpu_seconds, 4),
                }
            )
        finally:
            close_handle(handle)
    if not process_rows:
        raise OSError("cannot read RSS for any process in the capture tree")
    return {
        "root_pid": root,
        "parent_pid": parents[root],
        "processes": process_rows,
        "tree_rss_bytes": total_rss,
        "tree_cpu_seconds": round(total_cpu, 4),
        "available_ram_bytes": available_memory_bytes(),
    }


class PilotResourceObserver:
    def __init__(
        self, path: Path, config: Ov1001PilotConfig, *, sample_interval_seconds: float = 5.0
    ):
        self.path = path
        self.config = config
        self.sample_interval_seconds = sample_interval_seconds
        self.started_monotonic = time.monotonic()
        self.last_sample_monotonic = float("-inf")
        self.peak_tree_rss_bytes = 0
        self.minimum_available_ram_bytes: int | None = None
        self.sample_count = 0
        self._previous_cpu_seconds: float | None = None

    def sample(
        self,
        *,
        record_count: int,
        raw_bytes: int,
        queue_depth: int | None,
        force: bool = False,
    ) -> str | None:
        now = time.monotonic()
        if not force and now - self.last_sample_monotonic < self.sample_interval_seconds:
            return None
        snapshot = process_tree_resource_snapshot()
        disk_free = shutil.disk_usage(_nearest_existing_directory(self.path.parent)).free
        cpu_total = float(snapshot["tree_cpu_seconds"])
        cpu_delta = (
            0.0
            if self._previous_cpu_seconds is None
            else max(0.0, cpu_total - self._previous_cpu_seconds)
        )
        self._previous_cpu_seconds = cpu_total
        tree_rss = int(snapshot["tree_rss_bytes"])
        available_ram = snapshot["available_ram_bytes"]
        self.peak_tree_rss_bytes = max(self.peak_tree_rss_bytes, tree_rss)
        if available_ram is not None:
            self.minimum_available_ram_bytes = (
                available_ram
                if self.minimum_available_ram_bytes is None
                else min(self.minimum_available_ram_bytes, available_ram)
            )
        row = {
            "sample": self.sample_count,
            "elapsed_seconds": round(now - self.started_monotonic, 3),
            "sampled_at_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "root_pid": snapshot["root_pid"],
            "parent_pid": snapshot["parent_pid"],
            "child_pids": [
                item["pid"] for item in snapshot["processes"] if item["pid"] != snapshot["root_pid"]
            ],
            "per_process": snapshot["processes"],
            "total_process_tree_rss_bytes": tree_rss,
            "peak_total_process_tree_rss_bytes": self.peak_tree_rss_bytes,
            "system_available_ram_bytes": available_ram,
            "tree_cpu_total_seconds": cpu_total,
            "tree_cpu_delta_seconds": round(cpu_delta, 4),
            "raw_records": record_count,
            "raw_bytes_written": raw_bytes,
            "receive_queue_depth": queue_depth,
            "receive_queue_bound": 32,
            "session_artifact_bytes": sum(
                item.stat().st_size for item in self.path.parent.iterdir() if item.is_file()
            ),
            "free_disk_bytes": disk_free,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
            stream.flush()
        self.sample_count += 1
        self.last_sample_monotonic = now
        if tree_rss > self.config.max_process_tree_rss_bytes:
            return "PROCESS_TREE_RSS_LIMIT"
        if available_ram is None or available_ram < self.config.minimum_available_ram_bytes:
            return "SYSTEM_AVAILABLE_RAM_FLOOR"
        if disk_free < self.config.minimum_free_disk_bytes:
            return "DISK_FREE_SPACE_FLOOR"
        return None


def validate_pilot_startup_resources(
    config: Ov1001PilotConfig,
    *,
    duration_seconds: int,
    free_disk_bytes: int,
    available_ram: int | None,
    process_tree_rss_bytes: int | None = None,
) -> None:
    if free_disk_bytes < config.minimum_startup_free_disk_bytes:
        raise PilotResourcePreflightBlocked(
            f"free disk {free_disk_bytes} is below the configured startup budget "
            f"of {config.minimum_startup_free_disk_bytes} bytes"
        )
    if duration_seconds > config.smoke_max_seconds and (
        available_ram is None or available_ram < config.minimum_available_ram_bytes
    ):
        observed = "unavailable" if available_ram is None else str(available_ram)
        raise PilotResourcePreflightBlocked(
            "four-hour pilot requires at least "
            f"{config.minimum_available_ram_bytes} available RAM bytes; observed {observed}"
        )
    if duration_seconds > config.smoke_max_seconds and (
        process_tree_rss_bytes is None or process_tree_rss_bytes > config.max_process_tree_rss_bytes
    ):
        observed = "unavailable" if process_tree_rss_bytes is None else str(process_tree_rss_bytes)
        raise PilotResourcePreflightBlocked(
            "four-hour pilot process-tree RSS is above its measured safety cap "
            f"{config.max_process_tree_rss_bytes} bytes; observed {observed}"
        )


def _positive_decimal(value: object, *, field: str) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not result.is_finite() or result <= 0:
        return None
    return result


def _eligible_common(item: object) -> bool:
    return (
        isinstance(item, dict)
        and item.get("base_currency") == "BTC"
        and item.get("quote_currency") == "USDC"
        and item.get("settlement_currency") == "USDC"
        and item.get("is_active") is True
        and item.get("state") == "open"
        and isinstance(item.get("expiration_timestamp"), int)
        and not isinstance(item.get("expiration_timestamp"), bool)
    )


def _eligible_perpetual(item: object) -> bool:
    return (
        isinstance(item, dict)
        and item.get("instrument_name") == "BTC_USDC-PERPETUAL"
        and item.get("kind") == "future"
        and item.get("base_currency") == "BTC"
        and item.get("quote_currency") == "USDC"
        and item.get("settlement_currency") == "USDC"
        and item.get("is_active") is True
        and item.get("state") == "open"
        and _positive_decimal(item.get("min_trade_amount"), field="min_trade_amount") is not None
        and _positive_decimal(item.get("tick_size"), field="tick_size") is not None
        and _positive_decimal(item.get("contract_size"), field="contract_size") is not None
        and _positive_decimal(item.get("contract_size"), field="contract_size") is not None
    )


def _metadata_summary(item: dict[str, Any]) -> dict[str, str | bool | None]:
    expiration = item.get("expiration_timestamp")
    numeric_fields = ("strike", "contract_size", "min_trade_amount", "tick_size")
    summary: dict[str, str | bool | None] = {
        "instrument_name": item.get("instrument_name")
        if isinstance(item.get("instrument_name"), str)
        else None,
        "kind": item.get("kind") if isinstance(item.get("kind"), str) else None,
        "state": item.get("state") if isinstance(item.get("state"), str) else None,
        "is_active": item.get("is_active") if isinstance(item.get("is_active"), bool) else None,
        "base_currency": item.get("base_currency")
        if isinstance(item.get("base_currency"), str)
        else None,
        "quote_currency": item.get("quote_currency")
        if isinstance(item.get("quote_currency"), str)
        else None,
        "settlement_currency": item.get("settlement_currency")
        if isinstance(item.get("settlement_currency"), str)
        else None,
        "option_type": item.get("option_type")
        if isinstance(item.get("option_type"), str)
        else None,
        "expiration_timestamp_ms": str(expiration) if isinstance(expiration, int) else None,
        "expiration_utc": (
            utc_from_epoch_ms(expiration).isoformat().replace("+00:00", "Z")
            if isinstance(expiration, int) and not isinstance(expiration, bool)
            else None
        ),
    }
    for field in numeric_fields:
        value = _positive_decimal(item.get(field), field=field)
        summary[field] = format(value, "f") if value is not None else None
    return summary


def select_pilot_instruments(
    option_catalog: object,
    future_catalog: object,
    index_result: object,
    perpetual: object,
    *,
    now_utc: datetime,
    minimum_expiry_remaining_seconds: int,
) -> PilotSelection:
    if now_utc.tzinfo is None or now_utc.utcoffset() != UTC.utcoffset(now_utc):
        raise ValueError("instrument selection time must be aware UTC")
    if not isinstance(option_catalog, list) or not isinstance(future_catalog, list):
        raise PublicIntegrationBlocked("public option/future catalog response is unavailable")
    if not isinstance(index_result, dict):
        raise PublicIntegrationBlocked("BTC USDC index response is unavailable")
    index_price = _positive_decimal(index_result.get("index_price"), field="index_price")
    if index_price is None:
        raise PublicIntegrationBlocked("BTC USDC index price is missing or invalid")
    if not isinstance(perpetual, dict) or not _eligible_perpetual(perpetual):
        raise PublicIntegrationBlocked("BTC USDC perpetual is not currently open and complete")

    safe_cutoff = now_utc + timedelta(seconds=minimum_expiry_remaining_seconds)
    by_expiry: dict[int, dict[Decimal, dict[str, dict[str, Any]]]] = {}
    for item in option_catalog:
        if not _eligible_common(item) or item.get("kind") != "option":
            continue
        name = item.get("instrument_name")
        side = item.get("option_type")
        strike = _positive_decimal(item.get("strike"), field="strike")
        minimum = _positive_decimal(item.get("min_trade_amount"), field="min_trade_amount")
        tick = _positive_decimal(item.get("tick_size"), field="tick_size")
        expiry_ms = item.get("expiration_timestamp")
        if (
            not isinstance(name, str)
            or not is_allowlisted_option_id(name)
            or side not in {"call", "put"}
            or strike is None
            or minimum is None
            or tick is None
            or _positive_decimal(item.get("contract_size"), field="contract_size") is None
            or _positive_decimal(item.get("contract_size"), field="contract_size") is None
            or not isinstance(expiry_ms, int)
            or isinstance(expiry_ms, bool)
        ):
            continue
        try:
            expiry = utc_from_epoch_ms(expiry_ms)
        except (ValueError, OverflowError, OSError):
            continue
        if expiry <= safe_cutoff:
            continue
        by_expiry.setdefault(expiry_ms, {}).setdefault(strike, {})[side] = item

    eligible_expiries: list[tuple[int, dict[Decimal, dict[str, dict[str, Any]]]]] = []
    for expiry_ms, strikes in by_expiry.items():
        paired = {
            strike: sides for strike, sides in strikes.items() if {"call", "put"} <= sides.keys()
        }
        if len(paired) >= 3:
            eligible_expiries.append((expiry_ms, paired))
    eligible_expiries.sort(key=lambda value: value[0])
    if len(eligible_expiries) < 2:
        raise PublicIntegrationBlocked(
            "venue does not expose two safe active expiries with at least three paired strikes each"
        )

    futures_by_expiry: dict[int, list[dict[str, Any]]] = {}
    for item in future_catalog:
        if (
            not _eligible_common(item)
            or item.get("kind") != "future"
            or not isinstance(item.get("instrument_name"), str)
            or not is_allowlisted_future_id(item["instrument_name"])
            or _positive_decimal(item.get("min_trade_amount"), field="min_trade_amount") is None
            or _positive_decimal(item.get("tick_size"), field="tick_size") is None
            or _positive_decimal(item.get("contract_size"), field="contract_size") is None
            or _positive_decimal(item.get("contract_size"), field="contract_size") is None
        ):
            continue
        expiry_ms = item.get("expiration_timestamp")
        if isinstance(expiry_ms, int) and not isinstance(expiry_ms, bool):
            futures_by_expiry.setdefault(expiry_ms, []).append(item)

    selected_expiries: list[SelectedExpiry] = []
    for expiry_ms, paired in eligible_expiries[:2]:
        scored_strikes = sorted(
            paired,
            key=lambda strike: (abs(math.log(float(strike / index_price))), strike),
        )[:3]
        selected_pair_rows: list[dict[str, str]] = []
        selected_option_ids: list[str] = []
        for strike in scored_strikes:
            call = paired[strike]["call"]
            put = paired[strike]["put"]
            call_name = call["instrument_name"]
            put_name = put["instrument_name"]
            log_moneyness = math.log(float(strike / index_price))
            selected_option_ids.extend((call_name, put_name))
            selected_pair_rows.append(
                {
                    "strike_usdc_per_btc": format(strike, "f"),
                    "log_moneyness_ln_k_over_index": format(log_moneyness, ".12f"),
                    "call_id": call_name,
                    "put_id": put_name,
                }
            )
        matching = sorted(
            futures_by_expiry.get(expiry_ms, []), key=lambda item: item["instrument_name"]
        )
        future_name = matching[0]["instrument_name"] if matching else None
        selected_expiries.append(
            SelectedExpiry(
                expiration_timestamp=expiry_ms,
                expiration_utc=utc_from_epoch_ms(expiry_ms),
                option_ids=tuple(selected_option_ids),
                paired_strikes=tuple(selected_pair_rows),
                matching_future_id=future_name,
            )
        )

    future_ids = tuple(
        item.matching_future_id for item in selected_expiries if item.matching_future_id is not None
    )
    if len(set(future_ids)) != len(future_ids):
        raise PublicIntegrationBlocked("matching expiry future selection is not unique")
    return PilotSelection(
        as_of_utc=now_utc.astimezone(UTC),
        index_price=index_price,
        minimum_expiry_remaining_seconds=minimum_expiry_remaining_seconds,
        expiries=tuple(selected_expiries),
        option_ids=tuple(option_id for item in selected_expiries for option_id in item.option_ids),
        future_ids=future_ids,
        perpetual_metadata=_metadata_summary(perpetual),
    )


@dataclass(frozen=True, slots=True)
class PilotCaptureOutcome:
    status: str
    session_directory: Path
    session_id: str
    manifest_sha256: str | None
    normalized_record_count: int
    error: str | None
    elapsed_seconds: float
    selection: PilotSelection | None
    channel_count: int


def _emit(payload: dict[str, Any]) -> None:
    print(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")), flush=True
    )


def _nearest_existing_directory(path: Path) -> Path:
    candidate = path.resolve()
    while not candidate.exists():
        parent = candidate.parent
        if parent == candidate:
            raise OSError("cannot find an existing parent for pilot output directory")
        candidate = parent
    if not candidate.is_dir():
        candidate = candidate.parent
    return candidate


async def capture_public_pilot_session(
    *,
    output_root: Path,
    duration_seconds: int,
    config_path: Path = PILOT_CONFIG_DEFAULT,
    stop_event: threading.Event | None = None,
) -> PilotCaptureOutcome:
    if isinstance(duration_seconds, bool) or not isinstance(duration_seconds, int):
        raise ValueError("pilot duration must be an integer")
    if not 60 <= duration_seconds <= MAX_OV1_001_PILOT_SECONDS:
        raise ValueError("pilot duration must be between 60 and 14,400 seconds")
    config, config_file_sha256 = load_pilot_config(config_path)
    if duration_seconds > config.max_duration_seconds:
        raise ValueError("pilot duration exceeds the validated configuration cap")
    disk = shutil.disk_usage(_nearest_existing_directory(output_root))
    startup_tree = process_tree_resource_snapshot()
    validate_pilot_startup_resources(
        config,
        duration_seconds=duration_seconds,
        free_disk_bytes=disk.free,
        available_ram=available_memory_bytes(),
        process_tree_rss_bytes=int(startup_tree["tree_rss_bytes"]),
    )

    started_monotonic = time.monotonic()
    deadline = started_monotonic + duration_seconds
    started_utc = datetime.now(UTC)
    session_id = _session_id()
    source_methods = (
        "public/get_instruments",
        "public/get_index_price",
        "public/get_instrument",
        "public/subscribe",
        "public/test",
    )
    initial_config = {
        "profile_id": config.profile_id,
        "config_file_sha256": config_file_sha256,
        "duration_seconds": duration_seconds,
        "max_duration_seconds": config.max_duration_seconds,
        "selector_version": PILOT_SELECTOR_VERSION,
        "endpoint_class": config.endpoint_class,
        "http_url": PRODUCTION_HTTP_URL,
        "websocket_url": PRODUCTION_WS_URL,
        "private_api_allowed": False,
        "authenticated": False,
        "orders_enabled": False,
        "paper_execution_enabled": False,
        "live_trading_enabled": False,
        "owner_live_authorized": False,
    }
    writer = CaptureSessionWriter(
        output_root,
        session_id=session_id,
        capture_config_hash=hashlib.sha256(
            canonical_json(initial_config).encode("utf-8")
        ).hexdigest(),
        capture_software_commit=_commit_id(),
        source_methods=source_methods,
        max_records=config.max_records,
        max_chunk_bytes=config.max_chunk_bytes,
        max_session_bytes=config.session_hard_limit_bytes,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
    )
    resource_observer = PilotResourceObserver(
        writer.directory / "resource-observation.jsonl", config
    )
    initial_resource_failure = resource_observer.sample(
        record_count=writer.raw_record_count,
        raw_bytes=writer.total_bytes_written,
        queue_depth=0,
        force=True,
    )
    _emit(
        {
            "event": "OV1_001_PILOT_STARTED",
            "run_id": session_id,
            "requested_duration_seconds": duration_seconds,
            "started_at_utc": started_utc.isoformat().replace("+00:00", "Z"),
            "estimated_completion_utc": (started_utc + timedelta(seconds=duration_seconds))
            .isoformat()
            .replace("+00:00", "Z"),
            "health": "DISCOVERING_PUBLIC_INSTRUMENTS",
            "live_trading_enabled": False,
            "authenticated": False,
        }
    )
    result_status = "PASS"
    error_text: str | None = None
    selection: PilotSelection | None = None
    channels: tuple[str, ...] = ()
    last_public_request_started: float | None = None

    async def paced_public_request(
        method: str, params: dict[str, Any], max_timeout: float
    ) -> tuple[str, Any]:
        nonlocal last_public_request_started
        now = time.monotonic()
        if last_public_request_started is not None:
            delay = max(0.0, 1.05 - (now - last_public_request_started))
            if delay >= deadline - now:
                raise CaptureDeadlineReached("pilot deadline elapsed while pacing public discovery")
            await asyncio.sleep(delay)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CaptureDeadlineReached("pilot deadline elapsed before public discovery request")
        last_public_request_started = time.monotonic()
        return _http_call(
            writer,
            method=method,
            params=params,
            timeout=min(max_timeout, deadline - time.monotonic()),
            continuity_id="continuity-000",
        )

    def sample_runtime_resources(queue_depth: int | None, *, force: bool = False) -> str | None:
        return resource_observer.sample(
            record_count=writer.raw_record_count,
            raw_bytes=writer.total_bytes_written,
            queue_depth=queue_depth,
            force=force,
        )

    def sample_postcapture_resources(*, force: bool = False) -> str | None:
        return sample_runtime_resources(None, force=force)

    try:
        if initial_resource_failure is not None:
            raise PilotResourcePreflightBlocked(
                f"resource guard failed before public discovery: {initial_resource_failure}"
            )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CaptureDeadlineReached("pilot deadline elapsed before public discovery")
        _, index_response = await paced_public_request(
            "public/get_index_price", {"index_name": config.index_name}, 8.0
        )
        index_response_sequence = writer.raw_record_count
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CaptureDeadlineReached("pilot deadline elapsed during index discovery")
        _, options_response = await paced_public_request(
            "public/get_instruments", config.option_catalog_query, 12.0
        )
        option_catalog_sequence = writer.raw_record_count
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CaptureDeadlineReached("pilot deadline elapsed during option catalog discovery")
        _, futures_response = await paced_public_request(
            "public/get_instruments", config.future_catalog_query, 12.0
        )
        future_catalog_sequence = writer.raw_record_count
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CaptureDeadlineReached("pilot deadline elapsed during future catalog discovery")
        _, perpetual_response = await paced_public_request(
            "public/get_instrument", {"instrument_name": config.perpetual_instrument}, 8.0
        )
        perpetual_sequence = writer.raw_record_count
        selection = select_pilot_instruments(
            _instrument_result(options_response),
            _instrument_result(futures_response),
            _instrument_result(index_response),
            _instrument_result(perpetual_response),
            now_utc=datetime.now(UTC),
            minimum_expiry_remaining_seconds=config.minimum_expiry_remaining_seconds,
        )
        channels = build_public_pilot_channels(selection.option_ids, selection.future_ids)
        if (
            len(selection.instrument_ids) > config.max_instruments
            or len(channels) > config.max_channels
        ):
            raise PublicIntegrationBlocked(
                "selected public universe exceeds the committed pilot bounds"
            )
        writer.set_instrument_ids(selection.instrument_ids)
        writer.set_source_channels(channels)
        selected_instrument_ids = set(selection.instrument_ids)
        selected_metadata: list[dict[str, str | bool | None]] = []
        for catalog_response in (options_response, futures_response):
            for item in _instrument_result(catalog_response):
                instrument_name = item.get("instrument_name") if isinstance(item, dict) else None
                if (
                    isinstance(instrument_name, str)
                    and instrument_name in selected_instrument_ids
                    and instrument_name != config.perpetual_instrument
                ):
                    selected_metadata.append(_metadata_summary(item))
        selection_payload = selection.to_dict()
        selection_payload.update(
            {
                "requested_duration_seconds": duration_seconds,
                "configuration_file_sha256": config_file_sha256,
                "capture_config_hash": writer.capture_config_hash,
                "discovery_response_sequences": {
                    "index": index_response_sequence,
                    "options": option_catalog_sequence,
                    "futures": future_catalog_sequence,
                    "perpetual": perpetual_sequence,
                },
                "selected_instrument_metadata": selected_metadata,
                "expiry_safety_margin_assumption": (
                    "24 hours after the four-hour maximum capture window"
                ),
                "strategy_evidence": False,
                "q_distribution_claim": False,
                "pstar_empirical_sufficiency_claim": False,
            }
        )
        writer.append_lifecycle(
            "PILOT_SELECTION_RESOLVED",
            details=selection_payload,
            continuity_id="continuity-000",
        )
        del options_response, futures_response, index_response, perpetual_response
        del selected_metadata, selected_instrument_ids, selection_payload
        expected_completion = started_utc + timedelta(seconds=duration_seconds)

        def report_progress() -> None:
            count_by_class = {
                "option_book": sum(
                    count
                    for channel, count in writer.market_channel_counts.items()
                    if channel.startswith("book.BTC_USDC-")
                    and channel.split(".")[1].endswith(("-C", "-P"))
                ),
                "ticker": sum(
                    count
                    for channel, count in writer.market_channel_counts.items()
                    if channel.startswith("ticker.")
                ),
                "trades": sum(
                    count
                    for channel, count in writer.market_channel_counts.items()
                    if channel.startswith("trades.")
                ),
                "index": writer.market_channel_counts.get("deribit_price_index.btc_usdc", 0),
                "instrument_state": sum(
                    count
                    for channel, count in writer.market_channel_counts.items()
                    if channel.startswith("instrument.state.")
                ),
            }
            _emit(
                {
                    "event": "OV1_001_PILOT_HEARTBEAT",
                    "run_id": session_id,
                    "elapsed_seconds": round(time.monotonic() - started_monotonic, 1),
                    "estimated_completion_utc": expected_completion.isoformat().replace(
                        "+00:00", "Z"
                    ),
                    "raw_records": writer.raw_record_count,
                    "raw_bytes": writer.total_bytes_written,
                    "normalized_records": "available_after_seal",
                    "counts_by_channel_class": count_by_class,
                    "gap_count": writer.gap_count,
                    "unknown_gap_count": writer.unknown_gap_count,
                    "health": "RUNNING_PUBLIC_READ_ONLY",
                    "selected_instruments": selection.instrument_ids,
                }
            )

        confirmed, got_data, ws_error = await _receive_public_stream(
            writer,
            channels=channels,
            option_ids=selection.option_ids,
            future_ids=selection.future_ids,
            include_perpetual=True,
            deadline=deadline,
            pilot_mode=True,
            selected_instrument_ids=selection.instrument_ids,
            progress_callback=report_progress,
            resource_callback=sample_runtime_resources,
            stop_event=stop_event,
            startup_timeout_seconds=float(config.startup_market_data_timeout_seconds),
            index_stale_seconds=float(config.index_stale_seconds),
            ticker_stale_seconds=float(config.selected_ticker_stale_seconds),
            session_soft_limit_bytes=config.session_soft_limit_bytes,
        )
        if ws_error == "OWNER_STOP_REQUESTED":
            result_status = "STOPPED_BY_OWNER"
            error_text = "owner requested graceful stop; raw evidence was sealed"
        elif ws_error is not None:
            fail_closed_prefixes = (
                "UNEXPECTED_",
                "SESSION_",
                "INDEX_DATA_STALE",
                "REQUIRED_",
                "SELECTED_",
                "RESOURCE_SAFETY:",
            )
            result_status = (
                "STOPPED_FAIL_CLOSED"
                if ws_error.startswith(fail_closed_prefixes)
                else "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
            )
            error_text = ws_error
        elif not confirmed or not got_data:
            result_status = "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
            error_text = "no matching subscription confirmation or public data was observed"
    except (PublicIntegrationBlocked, CaptureDeadlineReached, OSError, TimeoutError) as exc:
        result_status = "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
        error_text = f"{type(exc).__name__}: {exc}"
        writer.append_lifecycle(
            "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL",
            details={"reason": error_text, "endpoint_class": "PRODUCTION_PUBLIC_READ_ONLY"},
            continuity_id="continuity-000",
        )
    except PilotResourcePreflightBlocked as exc:
        result_status = "STOPPED_FAIL_CLOSED"
        error_text = str(exc)
        writer.append_lifecycle(
            "CAPTURE_ERROR",
            details={
                "exception_type": type(exc).__name__,
                "reason": str(exc),
                "failure_class": "RESOURCE_SAFETY",
            },
            continuity_id="continuity-000",
        )
    except Exception as exc:
        result_status = "CAPTURE_ERROR"
        error_text = f"{type(exc).__name__}: {exc}"
        writer.append_lifecycle(
            "CAPTURE_ERROR",
            details={"exception_type": type(exc).__name__, "reason": str(exc)},
            continuity_id="continuity-000",
        )

    ended_at = writer.stop(continuity_id="continuity-000")
    manifest = writer.seal(ended_at_utc=ended_at)
    normalized_count = 0
    normalized_counts: dict[str, int] = {}
    normalized_instruments: dict[str, tuple[str, ...]] = {}
    try:
        resource_failure = sample_postcapture_resources(force=True)
        if resource_failure is not None:
            raise CaptureIntegrityError(
                f"resource guard stopped post-capture validation: {resource_failure}"
            )
        normalize_session_streaming(
            writer.directory,
            resource_callback=sample_postcapture_resources,
            max_output_bytes=config.normalized_hard_limit_bytes,
        )
        streamed_validation = verify_normalized_session_streaming(
            writer.directory,
            replay_runs=2,
            resource_callback=sample_postcapture_resources,
            max_output_bytes=config.normalized_hard_limit_bytes,
        )
        resource_failure = sample_postcapture_resources(force=True)
        if resource_failure is not None:
            raise CaptureIntegrityError(
                f"resource guard stopped post-capture validation: {resource_failure}"
            )
        normalized_count = streamed_validation.normalized_record_count
        normalized_counts = streamed_validation.normalized_counts_by_type
        normalized_instruments = streamed_validation.instrument_ids_by_type
        manifest = CaptureManifest.model_validate_json(
            (writer.directory / "session-manifest.json").read_bytes()
        )
    except (NormalizationError, OSError, ValueError) as exc:
        result_status = "STOPPED_FAIL_CLOSED"
        error_text = f"normalized schema or causal validation failed: {exc}"
    if result_status == "PASS":
        required_types = {
            "option_book",
            "option_ticker",
            "future_book",
            "future_perp_state",
            "index_price",
        }
        observed_types = set(normalized_counts)
        if not required_types <= observed_types:
            result_status = "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
            error_text = (
                "pilot did not observe required selected books, tickers, and BTC USDC index data"
            )
        elif selection is not None:
            coverage = normalized_instruments
            selected_options = set(selection.option_ids)
            selected_derivatives = set(selection.future_ids) | {"BTC_USDC-PERPETUAL"}
            if not selected_options <= set(coverage.get("option_book", ())):
                result_status = "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
                error_text = "one or more selected options produced no normalized book"
            elif not selected_options <= set(coverage.get("option_ticker", ())):
                result_status = "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
                error_text = "one or more selected options produced no normalized ticker"
            elif not selected_derivatives <= set(coverage.get("future_book", ())):
                result_status = "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
                error_text = "one or more selected futures/perpetual produced no normalized book"
            elif not selected_derivatives <= set(coverage.get("future_perp_state", ())):
                result_status = "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
                error_text = "one or more selected futures/perpetual produced no normalized ticker"
    return PilotCaptureOutcome(
        status=result_status,
        session_directory=writer.directory,
        session_id=session_id,
        manifest_sha256=manifest.manifest_sha256,
        normalized_record_count=normalized_count,
        error=error_text,
        elapsed_seconds=time.monotonic() - started_monotonic,
        selection=selection,
        channel_count=len(channels),
    )


def capture_public_pilot_session_sync(
    *,
    output_root: Path,
    duration_seconds: int,
    config_path: Path = PILOT_CONFIG_DEFAULT,
) -> PilotCaptureOutcome:
    stop_event = threading.Event()
    previous_handler = signal.getsignal(signal.SIGINT)

    def handle_interrupt(_signum: int, _frame: object) -> None:
        if not stop_event.is_set():
            stop_event.set()
            _emit({"event": "OWNER_STOP_REQUESTED", "safe_shutdown": "sealing current raw prefix"})

    signal.signal(signal.SIGINT, handle_interrupt)
    try:
        return asyncio.run(
            capture_public_pilot_session(
                output_root=output_root,
                duration_seconds=duration_seconds,
                config_path=config_path,
                stop_event=stop_event,
            )
        )
    finally:
        signal.signal(signal.SIGINT, previous_handler)


def validate_pilot_session(directory: Path, *, smoke_only: bool = False) -> dict[str, Any]:
    if smoke_only:
        raw = verify_raw_session(directory)
        raw_records = raw.records
        raw_record_count = len(raw_records)
        manifest = load_session_manifest(directory)
    else:
        raw_stream = verify_raw_session_stream(directory)
        raw_records = raw_stream.first_records
        raw_record_count = raw_stream.record_count
        manifest = CaptureManifest.model_validate_json(
            (directory / "session-manifest.json").read_bytes()
        )
    if (
        manifest.product_scope != DERIVATIVE_PRODUCT_SCOPE
        or manifest.manifest_schema_version != MANIFEST_SCHEMA_VERSION_V2
        or manifest.normalizer_version != NORMALIZER_VERSION_V2
    ):
        raise ValueError("session is not an OV1-001 derivative v2 capture")
    selection_events = [
        record for record in raw_records if record.lifecycle_kind == "PILOT_SELECTION_RESOLVED"
    ]
    if len(selection_events) != 1:
        raise ValueError("session must contain exactly one resolved pilot selection")
    event = json.loads(selection_events[0].raw_payload_text)
    details = event.get("details") if isinstance(event, dict) else None
    if not isinstance(details, dict):
        raise ValueError("pilot selection event lacks its immutable selection details")
    if any(
        details.get(key) is not False
        for key in (
            "strategy_evidence",
            "q_distribution_claim",
            "pstar_empirical_sufficiency_claim",
        )
    ):
        raise ValueError("pilot selection may not claim strategy, Q, or empirical P* evidence")
    option_ids = details.get("option_ids")
    futures = details.get("future_ids")
    expiries = details.get("expiries")
    if (
        not isinstance(option_ids, list)
        or len(option_ids) != 12
        or len(set(option_ids)) != 12
        or not all(is_allowlisted_option_id(value) for value in option_ids)
        or not isinstance(futures, list)
        or len(futures) > 2
        or len(set(futures)) != len(futures)
        or not all(is_allowlisted_future_id(value) for value in futures)
        or not isinstance(expiries, list)
        or len(expiries) != 2
    ):
        raise ValueError("pilot selection does not contain two expiries and twelve unique options")
    config, _ = load_pilot_config()
    selection_time = datetime.fromisoformat(
        str(details.get("selection_as_of_utc", "")).replace("Z", "+00:00")
    )
    selection_time = require_utc(selection_time, "selection_as_of_utc")
    expected_cutoff = config.max_duration_seconds + config.expiry_shutdown_margin_seconds
    if details.get("minimum_expiry_remaining_seconds") != expected_cutoff:
        raise ValueError("selection expiry cutoff differs from the approved pilot configuration")
    for expiry in expiries:
        if not isinstance(expiry, dict):
            raise ValueError("expiry selection is malformed")
        expiry_ms = expiry.get("expiration_timestamp_ms")
        pairs = expiry.get("paired_strikes")
        expiry_options = expiry.get("option_ids")
        if (
            isinstance(expiry_ms, bool)
            or not isinstance(expiry_ms, int)
            or (utc_from_epoch_ms(expiry_ms) - selection_time).total_seconds() < expected_cutoff
            or not isinstance(pairs, list)
            or len(pairs) != 3
            or not isinstance(expiry_options, list)
            or len(expiry_options) != 6
        ):
            raise ValueError("selected expiry is unsafe or does not have three paired strikes")
        pair_ids: list[str] = []
        strikes: set[str] = set()
        for pair in pairs:
            if not isinstance(pair, dict):
                raise ValueError("selected strike pair is malformed")
            call_id, put_id = pair.get("call_id"), pair.get("put_id")
            strike = pair.get("strike_usdc_per_btc")
            if (
                not isinstance(call_id, str)
                or not call_id.endswith("-C")
                or not isinstance(put_id, str)
                or not put_id.endswith("-P")
                or not isinstance(strike, str)
                or strike in strikes
            ):
                raise ValueError(
                    "selected strike pairs must have unique strikes and call/put sides"
                )
            pair_ids.extend((call_id, put_id))
            strikes.add(strike)
        if set(pair_ids) != set(expiry_options):
            raise ValueError("selected expiry option IDs do not match its paired strike rows")
    if set(option_ids) != {item for expiry in expiries for item in expiry["option_ids"]}:
        raise ValueError("top-level option IDs differ from selected expiry IDs")
    if set(manifest.instrument_ids) != set(details.get("all_instrument_ids", ())):
        raise ValueError("sealed manifest instrument universe differs from the selection event")
    from ov1.market.deribit.public_capture import build_public_pilot_channels

    expected_channels = build_public_pilot_channels(tuple(option_ids), tuple(futures))
    if manifest.source_channels != expected_channels:
        raise ValueError("sealed source channels differ from the deterministic pilot channel set")
    response_sequences = details.get("discovery_response_sequences")
    if not isinstance(response_sequences, dict):
        raise ValueError("pilot selection lacks discovery response sequence references")
    expected_methods = {
        "index": "public/get_index_price",
        "options": "public/get_instruments",
        "futures": "public/get_instruments",
        "perpetual": "public/get_instrument",
    }
    expected_params_by_key: dict[str, dict[str, Any]] = {
        "index": {"index_name": "btc_usdc"},
        "options": {"currency": "USDC", "kind": "option", "expired": False},
        "futures": {"currency": "USDC", "kind": "future", "expired": False},
        "perpetual": {"instrument_name": "BTC_USDC-PERPETUAL"},
    }
    discovery_results: dict[str, Any] = {}

    def raw_at(sequence: int) -> Any:
        if sequence < 1 or sequence > raw_record_count:
            raise ValueError("discovery sequence is outside the verified raw session")
        if not smoke_only and sequence > len(raw_records):
            raise ValueError("discovery inputs are outside the bounded verification prefix")
        return raw_records[sequence - 1]

    for key, method in expected_methods.items():
        sequence = response_sequences.get(key)
        if (
            isinstance(sequence, bool)
            or not isinstance(sequence, int)
            or sequence < 1
            or sequence > raw_record_count
            or raw_at(sequence).record_type != "market_data"
            or raw_at(sequence).channel_or_method != method
        ):
            raise ValueError(f"{key} discovery is not bound to its raw arrival sequence")
        response = json.loads(
            raw_at(sequence).raw_payload_text,
            parse_float=Decimal,
            parse_int=int,
        )
        if not isinstance(response, dict) or "result" not in response:
            raise ValueError(f"{key} discovery response is malformed")
        discovery_results[key] = response["result"]
        request_record = raw_at(sequence - 1) if sequence >= 2 else None
        if (
            request_record is None
            or request_record.lifecycle_kind != "PUBLIC_REQUEST_SENT"
            or request_record.channel_or_method != method
        ):
            raise ValueError(f"{key} discovery response lacks its immediately preceding request")
        request_envelope = json.loads(request_record.raw_payload_text)
        expected_params = expected_params_by_key[key]
        if request_envelope.get("params") != expected_params:
            raise ValueError(f"{key} discovery request does not match the bounded public scope")
    recomputed = select_pilot_instruments(
        discovery_results["options"],
        discovery_results["futures"],
        discovery_results["index"],
        discovery_results["perpetual"],
        now_utc=selection_time,
        minimum_expiry_remaining_seconds=expected_cutoff,
    )
    if recomputed.to_dict() != {
        key: details[key]
        for key in (
            "selector_version",
            "selection_as_of_utc",
            "selection_index_price_usdc_per_btc",
            "expiry_safety_rule",
            "minimum_expiry_remaining_seconds",
            "q_cross_section_design",
            "q_distribution_status",
            "expiries",
            "option_ids",
            "future_ids",
            "perpetual_id",
            "perpetual_metadata",
            "all_instrument_ids",
        )
    }:
        raise ValueError("selection does not deterministically follow its immutable public inputs")
    if smoke_only:
        normalized = verify_normalized_session(directory)
        replay_one = replay_session(directory)
        replay_two = replay_session(directory)
        if normalized_bytes(replay_one) != normalized_bytes(replay_two):
            raise ValueError("two independent normalized replays do not produce identical bytes")
        normalized_count = len(normalized)
        ids_by_type: dict[str, set[str]] = {}
        counts_by_type: dict[str, int] = {}
        for record in normalized:
            kind = record.payload.record_type
            counts_by_type[kind] = counts_by_type.get(kind, 0) + 1
            instrument = getattr(record.payload, "instrument_id", None)
            if isinstance(instrument, str):
                ids_by_type.setdefault(kind, set()).add(instrument)
    else:
        streamed = verify_normalized_session_streaming(
            directory,
            replay_runs=2,
            max_output_bytes=config.normalized_hard_limit_bytes,
        )
        normalized_count = streamed.normalized_record_count
        counts_by_type = streamed.normalized_counts_by_type
        ids_by_type = {
            kind: set(values) for kind, values in streamed.instrument_ids_by_type.items()
        }
    option_set = set(option_ids)
    derivative_set = set(futures) | {"BTC_USDC-PERPETUAL"}
    if not option_set <= ids_by_type.get("option_book", set()):
        raise ValueError("one or more selected options never produced a normalized book")
    if not option_set <= ids_by_type.get("option_ticker", set()):
        raise ValueError("one or more selected options never produced a normalized ticker")
    if not derivative_set <= ids_by_type.get("future_book", set()):
        raise ValueError("one or more selected futures/perpetual never produced a normalized book")
    if not derivative_set <= ids_by_type.get("future_perp_state", set()):
        raise ValueError(
            "one or more selected futures/perpetual never produced a normalized ticker"
        )
    if not counts_by_type.get("index_price", 0):
        raise ValueError("smoke session contains no BTC USDC index record")
    duration = (manifest.ended_at_utc - manifest.started_at_utc).total_seconds()
    if smoke_only:
        if not config.smoke_min_seconds <= duration <= config.smoke_max_seconds:
            raise ValueError("smoke capture duration is outside the configured 60–120 second bound")
    elif not config.max_duration_seconds - 2 <= duration <= config.max_duration_seconds:
        raise ValueError("four-hour capture duration is outside the configured completion bound")
    trade_count = counts_by_type.get("trade", 0)
    return {
        "result": "PASS",
        "capture_session_id": manifest.capture_session_id,
        "manifest_sha256": manifest.manifest_sha256,
        "duration_seconds": round(duration, 3),
        "raw_record_count": raw_record_count,
        "raw_bytes": sum(
            (directory / item.file_name).stat().st_size for item in manifest.raw_artifacts
        ),
        "normalized_record_count": normalized_count,
        "normalized_counts_by_type": dict(sorted(counts_by_type.items())),
        "gap_count": manifest.gap_count,
        "unknown_gap_count": manifest.unknown_gap_count,
        "disconnect_count": manifest.disconnect_count,
        "reconnect_count": manifest.reconnect_count,
        "option_ids": sorted(option_set),
        "future_ids": sorted(futures),
        "perpetual_id": "BTC_USDC-PERPETUAL",
        "trade_count": trade_count,
        "trade_observation": "OBSERVED"
        if trade_count
        else "ZERO_TRADES_OBSERVED_IN_CAPTURE_WINDOW",
        "deterministic_replay_runs": 2,
        "q_distribution_claim": False,
        "pstar_empirical_sufficiency_claim": False,
        "live_trading_enabled": False,
        "authenticated": False,
        "orders_enabled": False,
    }
