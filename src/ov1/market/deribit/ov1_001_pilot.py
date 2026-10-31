from __future__ import annotations

import asyncio
import ctypes
import hashlib
import json
import math
import os
import re
import shutil
import signal
import threading
import time
import traceback
from ctypes import wintypes
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ov1.market.data import (
    DERIVATIVE_PRODUCT_SCOPE,
    MANIFEST_SCHEMA_VERSION_V2,
    NORMALIZER_VERSION_V2,
    CaptureFinalizationMetadata,
    CaptureIntegrityError,
    CaptureManifest,
    canonical_json,
    is_allowlisted_future_id,
    is_allowlisted_option_id,
    require_utc,
    sha256_text,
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
    normalize_session_streaming,
    verify_normalized_session_streaming,
)
from ov1.market.storage import (
    CaptureSessionWriter,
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
    completion_state: str
    stop_reason: str
    finalization_state: str
    finalization_report_path: Path
    normalized_counts_by_type: dict[str, int]
    instrument_ids_by_type: dict[str, tuple[str, ...]]


class PilotFinalizationFailure(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    stage: str = Field(min_length=1, max_length=64)
    exception_type: str = Field(min_length=1, max_length=128)
    safe_message: str = Field(max_length=512)
    occurred_at_utc: datetime
    traceback_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def timestamp_is_utc(self) -> PilotFinalizationFailure:
        require_utc(self.occurred_at_utc, "occurred_at_utc")
        return self


class PilotFinalizationReport(BaseModel):
    """Atomic stage receipt for raw sealing and bounded post-capture validation."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["ov1.ov1_001_finalization.v1", "ov1.ov1_001_finalization.v2"]
    capture_session_id: str = Field(min_length=8, max_length=80)
    running_commit: str = Field(min_length=1, max_length=80)
    config_file_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    capture_config_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    capture_status: Literal[
        "PASS",
        "STOPPED_BY_OWNER",
        "STOPPED_FAIL_CLOSED",
        "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL",
        "CAPTURE_ERROR",
    ]
    target_duration_seconds: int = Field(ge=60, le=MAX_OV1_001_PILOT_SECONDS)
    actual_duration_seconds: float = Field(ge=0, allow_inf_nan=False)
    capture_started_at_utc: datetime | None = None
    data_admission_end_at_utc: datetime | None = None
    data_admission_end_elapsed_seconds: float | None = Field(
        default=None, ge=0, allow_inf_nan=False
    )
    data_admission_closed_at_utc: datetime | None = None
    data_admission_closed_elapsed_seconds: float | None = Field(
        default=None, ge=0, allow_inf_nan=False
    )
    data_admission_close_reason: (
        Literal["DURATION_ELAPSED", "OWNER_STOP", "CAPTURE_STOP", "ADMISSION_FAILURE"] | None
    ) = None
    late_market_data_rejections: int = Field(default=0, ge=0)
    process_capture_stop_at_utc: datetime | None = None
    process_capture_stop_elapsed_seconds: float | None = Field(
        default=None, ge=0, allow_inf_nan=False
    )
    finalization_started_at_utc: datetime | None = None
    finalization_started_elapsed_seconds: float | None = Field(
        default=None, ge=0, allow_inf_nan=False
    )
    finalization_ended_at_utc: datetime | None = None
    finalization_ended_elapsed_seconds: float | None = Field(
        default=None, ge=0, allow_inf_nan=False
    )
    completion_state: Literal["DURATION_COMPLETE", "INTERRUPTED"]
    stop_reason: Literal[
        "DURATION_ELAPSED",
        "OWNER_STOP",
        "NETWORK",
        "RESOURCE_SAFETY",
        "PUBLIC_CONTRACT",
        "CAPTURE_ERROR",
        "DEADLINE",
    ]
    capture_error_type: str | None = Field(default=None, max_length=128)
    capture_error_message: str | None = Field(default=None, max_length=512)
    last_sequence: int = Field(ge=1)
    gap_record_sequences: tuple[int, ...] = Field(max_length=8192)
    unknown_gap_record_sequences: tuple[int, ...] = Field(max_length=8192)
    gap_sequence_list_complete: bool
    capture_manifest_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    raw_writer_closed: bool
    chunks_hashed: bool
    manifest_written: bool
    raw_validation_state: Literal["NOT_RUN", "PASS", "FAIL"]
    normalization_state: Literal["NOT_RUN", "PASS", "FAIL"]
    replay_runs_completed: int = Field(ge=0, le=2)
    normalized_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    finalization_state: Literal[
        "IN_PROGRESS",
        "RAW_PREFIX_SEALED",
        "REPLAY_VALIDATED",
        "FINALIZATION_FAILED",
        "UNSEALABLE",
    ]
    failure: PilotFinalizationFailure | None = None
    report_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator(
        "capture_started_at_utc",
        "data_admission_end_at_utc",
        "data_admission_closed_at_utc",
        "process_capture_stop_at_utc",
        "finalization_started_at_utc",
        "finalization_ended_at_utc",
    )
    @classmethod
    def phase_timestamps_are_utc(cls, value: datetime | None, info: object) -> datetime | None:
        if value is None:
            return None
        return require_utc(value, getattr(info, "field_name", "timestamp"))

    @model_validator(mode="after")
    def report_integrity(self) -> PilotFinalizationReport:
        if self.completion_state == "DURATION_COMPLETE":
            if self.schema_version == "ov1.ov1_001_finalization.v1":
                if not (
                    self.stop_reason == "DURATION_ELAPSED"
                    and self.actual_duration_seconds >= self.target_duration_seconds
                ):
                    raise ValueError("legacy duration completion lacks measured target duration")
            elif not (
                self.capture_status == "PASS"
                and self.stop_reason == "DURATION_ELAPSED"
                and self.data_admission_end_elapsed_seconds == self.target_duration_seconds
                and self.data_admission_close_reason == "DURATION_ELAPSED"
                and self.process_capture_stop_elapsed_seconds is not None
                and self.process_capture_stop_elapsed_seconds >= self.target_duration_seconds
                and self.actual_duration_seconds == self.process_capture_stop_elapsed_seconds
            ):
                raise ValueError("duration completion conflicts with measured admission phases")
        if self.completion_state == "INTERRUPTED" and self.stop_reason == "DURATION_ELAPSED":
            raise ValueError("an interrupted capture cannot claim duration completion")
        if self.schema_version == "ov1.ov1_001_finalization.v2":
            required_phase_values = (
                self.capture_started_at_utc,
                self.data_admission_end_at_utc,
                self.data_admission_end_elapsed_seconds,
                self.data_admission_closed_at_utc,
                self.data_admission_closed_elapsed_seconds,
                self.data_admission_close_reason,
                self.process_capture_stop_at_utc,
                self.process_capture_stop_elapsed_seconds,
                self.finalization_started_at_utc,
                self.finalization_started_elapsed_seconds,
            )
            if any(value is None for value in required_phase_values):
                raise ValueError("v2 finalization receipt lacks required phase timing")
            assert self.data_admission_end_elapsed_seconds is not None
            assert self.data_admission_closed_elapsed_seconds is not None
            assert self.process_capture_stop_elapsed_seconds is not None
            assert self.finalization_started_elapsed_seconds is not None
            if self.data_admission_end_elapsed_seconds > self.target_duration_seconds:
                raise ValueError("data admission end exceeds configured duration")
            if not (
                self.data_admission_end_elapsed_seconds
                <= self.data_admission_closed_elapsed_seconds
                <= self.process_capture_stop_elapsed_seconds
                <= self.finalization_started_elapsed_seconds
            ):
                raise ValueError("monotonic capture phases are not ordered")
            if self.finalization_state in {
                "REPLAY_VALIDATED",
                "FINALIZATION_FAILED",
                "UNSEALABLE",
            } and (
                self.finalization_ended_at_utc is None
                or self.finalization_ended_elapsed_seconds is None
            ):
                raise ValueError("completed finalization lacks its measured end time")
            if self.finalization_ended_elapsed_seconds is not None and (
                self.finalization_ended_elapsed_seconds < self.finalization_started_elapsed_seconds
            ):
                raise ValueError("finalization end precedes its start")
        if tuple(sorted(set(self.gap_record_sequences))) != self.gap_record_sequences:
            raise ValueError("gap record sequence identities must be unique and sorted")
        if tuple(sorted(set(self.unknown_gap_record_sequences))) != (
            self.unknown_gap_record_sequences
        ):
            raise ValueError("unknown gap identities must be unique and sorted")
        if not set(self.unknown_gap_record_sequences) <= set(self.gap_record_sequences):
            raise ValueError("unknown gap identities must belong to the complete gap list")
        if self.gap_sequence_list_complete and self.raw_validation_state != "PASS":
            raise ValueError("complete gap identities require successful raw validation")
        if self.manifest_written != (self.capture_manifest_sha256 is not None):
            raise ValueError("manifest state and raw capture manifest identity disagree")
        if self.finalization_state == "REPLAY_VALIDATED" and not (
            self.manifest_written
            and self.raw_validation_state == "PASS"
            and self.normalization_state == "PASS"
            and self.replay_runs_completed == 2
            and self.normalized_sha256 is not None
        ):
            raise ValueError("replay-validated state lacks completed evidence stages")
        expected = sha256_text(
            canonical_json(self.model_dump(mode="json", exclude={"report_sha256"}))
        )
        if expected != self.report_sha256:
            raise ValueError("pilot finalization report SHA-256 does not match its fields")
        return self

    @property
    def data_admission_within_bound(self) -> bool:
        return (
            self.schema_version == "ov1.ov1_001_finalization.v2"
            and self.data_admission_end_elapsed_seconds is not None
            and self.data_admission_end_elapsed_seconds <= self.target_duration_seconds
        )


def _build_finalization_report(values: dict[str, Any]) -> PilotFinalizationReport:
    draft = PilotFinalizationReport.model_construct(**values, report_sha256="0" * 64)
    digest = sha256_text(canonical_json(draft.model_dump(mode="json", exclude={"report_sha256"})))
    return PilotFinalizationReport(**values, report_sha256=digest)


def _replace_finalization_report(path: Path, report: PilotFinalizationReport) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    content = (canonical_json(report) + "\n").encode("utf-8")
    try:
        with temporary.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name != "nt":
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _updated_finalization_report(
    report: PilotFinalizationReport, **changes: Any
) -> PilotFinalizationReport:
    values = report.model_dump(mode="python", exclude={"report_sha256"})
    values.update(changes)
    return _build_finalization_report(values)


def _safe_error_message(value: object) -> str:
    message = str(value).replace("\r", " ").replace("\n", " ").strip()
    message = re.sub(
        r"(?i)(password|secret|token|api[_-]?key)(\s*[:=]\s*)[^\s,;]+",
        r"\1\2[REDACTED]",
        message,
    )
    return message[:512]


def _capture_stop_details(
    status: str,
    error: str | None,
    *,
    actual_duration_seconds: float,
    target_duration_seconds: int,
    data_admission_complete: bool,
) -> tuple[
    Literal["DURATION_COMPLETE", "INTERRUPTED"],
    Literal[
        "DURATION_ELAPSED",
        "NETWORK",
        "OWNER_STOP",
        "RESOURCE_SAFETY",
        "PUBLIC_CONTRACT",
        "CAPTURE_ERROR",
        "DEADLINE",
    ],
    str | None,
    str | None,
]:
    exception_type: str | None = None
    exception_message: str | None = None
    if error:
        first, separator, rest = error.partition(":")
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,127}", first):
            exception_type = first
            exception_message = _safe_error_message(rest if separator else "")
        else:
            exception_message = _safe_error_message(error)

    complete = (
        status == "PASS"
        and data_admission_complete
        and actual_duration_seconds >= target_duration_seconds
    )
    if complete:
        return "DURATION_COMPLETE", "DURATION_ELAPSED", exception_type, exception_message
    reason: Literal[
        "DURATION_ELAPSED",
        "NETWORK",
        "OWNER_STOP",
        "RESOURCE_SAFETY",
        "PUBLIC_CONTRACT",
        "CAPTURE_ERROR",
        "DEADLINE",
    ]
    if status == "STOPPED_BY_OWNER":
        reason = "OWNER_STOP"
    elif status == "STOPPED_FAIL_CLOSED" and error and "RESOURCE" in error.upper():
        reason = "RESOURCE_SAFETY"
    elif exception_type in {
        "OSError",
        "TimeoutError",
        "ConnectionClosedError",
        "ConnectionClosedOK",
        "WebSocketException",
    }:
        reason = "NETWORK"
    elif exception_type == "CaptureDeadlineReached":
        reason = "DEADLINE"
    elif status == "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL":
        reason = "PUBLIC_CONTRACT"
    elif status == "STOPPED_FAIL_CLOSED":
        reason = "RESOURCE_SAFETY"
    else:
        reason = "CAPTURE_ERROR"
    return "INTERRUPTED", reason, exception_type, exception_message


def _finalize_pilot_capture(
    writer: CaptureSessionWriter,
    *,
    config: Ov1001PilotConfig,
    config_file_sha256: str,
    duration_seconds: int,
    started_monotonic: float,
    capture_status: str,
    capture_error: str | None,
    selection: PilotSelection | None,
    channel_count: int,
    resource_callback: Any,
) -> PilotCaptureOutcome:
    close_reason = (
        "DURATION_ELAPSED"
        if capture_status == "PASS"
        else ("OWNER_STOP" if capture_status == "STOPPED_BY_OWNER" else "CAPTURE_STOP")
    )
    timing = writer.close_data_admission(reason=close_reason)
    if timing is None:
        raise CaptureIntegrityError("OV1-001 finalization lacks an enforced data-admission gate")
    process_stop_monotonic = time.monotonic()
    process_stop_at_utc = datetime.now(UTC)
    actual_duration = process_stop_monotonic - started_monotonic
    finalization_started_monotonic = time.monotonic()
    finalization_started_at_utc = datetime.now(UTC)
    data_admission_complete = (
        timing["data_admission_close_reason"] == "DURATION_ELAPSED"
        and timing["data_admission_end_elapsed_seconds"] == duration_seconds
    )
    completion_state, stop_reason, capture_error_type, capture_error_message = (
        _capture_stop_details(
            capture_status,
            capture_error,
            actual_duration_seconds=actual_duration,
            target_duration_seconds=duration_seconds,
            data_admission_complete=data_admission_complete,
        )
    )
    report_path = writer.directory / "pilot-finalization.json"
    known_gaps = writer.gap_record_sequences
    unknown_gaps = writer.unknown_gap_record_sequences
    finalization_metadata = CaptureFinalizationMetadata(
        target_duration_seconds=duration_seconds,
        actual_duration_seconds=actual_duration,
        completion_state=completion_state,
        stop_reason=stop_reason,
        last_sequence=writer.raw_record_count + 2,
        gap_record_sequences=known_gaps,
        unknown_gap_record_sequences=unknown_gaps,
        gap_sequence_list_complete=len(known_gaps) == writer.gap_count,
        data_admission_end_at_utc=timing["data_admission_end_at_utc"],
        data_admission_end_elapsed_seconds=timing["data_admission_end_elapsed_seconds"],
        data_admission_closed_at_utc=timing["data_admission_closed_at_utc"],
        data_admission_closed_elapsed_seconds=timing["data_admission_closed_elapsed_seconds"],
        process_capture_stop_at_utc=process_stop_at_utc,
        process_capture_stop_elapsed_seconds=actual_duration,
        data_admission_close_reason=timing["data_admission_close_reason"],
        late_market_data_rejections=timing["late_market_data_rejections"],
    )
    report = _build_finalization_report(
        {
            "schema_version": "ov1.ov1_001_finalization.v2",
            "capture_session_id": writer.session_id,
            "running_commit": writer.capture_software_commit,
            "config_file_sha256": config_file_sha256,
            "capture_config_hash": writer.capture_config_hash,
            "capture_status": capture_status,
            "target_duration_seconds": duration_seconds,
            "actual_duration_seconds": actual_duration,
            "capture_started_at_utc": writer._started_at,
            "data_admission_end_at_utc": timing["data_admission_end_at_utc"],
            "data_admission_end_elapsed_seconds": timing["data_admission_end_elapsed_seconds"],
            "data_admission_closed_at_utc": timing["data_admission_closed_at_utc"],
            "data_admission_closed_elapsed_seconds": timing[
                "data_admission_closed_elapsed_seconds"
            ],
            "data_admission_close_reason": timing["data_admission_close_reason"],
            "late_market_data_rejections": timing["late_market_data_rejections"],
            "process_capture_stop_at_utc": process_stop_at_utc,
            "process_capture_stop_elapsed_seconds": actual_duration,
            "finalization_started_at_utc": finalization_started_at_utc,
            "finalization_started_elapsed_seconds": (
                finalization_started_monotonic - started_monotonic
            ),
            "finalization_ended_at_utc": None,
            "finalization_ended_elapsed_seconds": None,
            "completion_state": completion_state,
            "stop_reason": stop_reason,
            "capture_error_type": capture_error_type,
            "capture_error_message": capture_error_message,
            "last_sequence": writer.raw_record_count,
            "gap_record_sequences": known_gaps,
            "unknown_gap_record_sequences": unknown_gaps,
            "gap_sequence_list_complete": False,
            "capture_manifest_sha256": None,
            "raw_writer_closed": False,
            "chunks_hashed": False,
            "manifest_written": False,
            "raw_validation_state": "NOT_RUN",
            "normalization_state": "NOT_RUN",
            "replay_runs_completed": 0,
            "normalized_sha256": None,
            "finalization_state": "IN_PROGRESS",
            "failure": None,
        }
    )
    stage = "FINALIZATION_REPORT_INITIAL_WRITE"
    try:
        _replace_finalization_report(report_path, report)
        terminal_details = {
            "requested_duration_seconds": duration_seconds,
            "actual_duration_seconds": format(actual_duration, ".6f"),
            "completion_state": completion_state,
            "stop_reason": stop_reason,
            "last_sequence": finalization_metadata.last_sequence,
            "capture_status": capture_status,
            "capture_error_type": capture_error_type,
            "capture_error_message": capture_error_message,
            "gap_count": writer.gap_count,
            "unknown_gap_count": writer.unknown_gap_count,
            "gap_record_sequences": known_gaps,
            "unknown_gap_record_sequences": unknown_gaps,
            "gap_sequence_list_complete": finalization_metadata.gap_sequence_list_complete,
            "data_admission_end_at_utc": timing["data_admission_end_at_utc"]
            .isoformat()
            .replace("+00:00", "Z"),
            "data_admission_end_elapsed_seconds": format(
                timing["data_admission_end_elapsed_seconds"], ".17g"
            ),
            "data_admission_closed_at_utc": timing["data_admission_closed_at_utc"]
            .isoformat()
            .replace("+00:00", "Z"),
            "data_admission_closed_elapsed_seconds": format(
                timing["data_admission_closed_elapsed_seconds"], ".17g"
            ),
            "data_admission_close_reason": timing["data_admission_close_reason"],
            "late_market_data_rejections": timing["late_market_data_rejections"],
            "process_capture_stop_at_utc": process_stop_at_utc.isoformat().replace("+00:00", "Z"),
            "process_capture_stop_elapsed_seconds": format(actual_duration, ".17g"),
        }
        stage = "CAPTURE_STOPPED"
        ended_at = writer.stop(
            details=terminal_details,
            continuity_id="continuity-000",
            finalization_metadata=finalization_metadata,
            stopped_at_utc=process_stop_at_utc,
        )
        report = _updated_finalization_report(
            report,
            last_sequence=writer.raw_record_count,
            raw_writer_closed=writer.finalization_progress["raw_writer_closed"],
            chunks_hashed=writer.finalization_progress["chunks_hashed"],
        )
        _replace_finalization_report(report_path, report)

        stage = "RAW_PREFIX_SEAL"
        manifest = writer.seal(ended_at_utc=ended_at)
        progress = writer.finalization_progress
        report = _updated_finalization_report(
            report,
            last_sequence=writer.raw_record_count,
            gap_sequence_list_complete=progress["raw_prefix_validated"],
            capture_manifest_sha256=manifest.manifest_sha256,
            raw_writer_closed=progress["raw_writer_closed"],
            chunks_hashed=progress["chunks_hashed"],
            manifest_written=progress["manifest_written"],
            raw_validation_state=("PASS" if progress["raw_prefix_validated"] else "NOT_RUN"),
            finalization_state="RAW_PREFIX_SEALED",
        )
        _replace_finalization_report(report_path, report)

        stage = "RAW_VALIDATION"
        raw_summary = verify_raw_session_stream(
            writer.directory, resource_callback=resource_callback
        )
        report = _updated_finalization_report(
            report,
            last_sequence=raw_summary.last_record_sequence,
            gap_record_sequences=raw_summary.gap_record_sequences,
            unknown_gap_record_sequences=raw_summary.unknown_gap_record_sequences,
            gap_sequence_list_complete=True,
            raw_validation_state="PASS",
        )
        _replace_finalization_report(report_path, report)

        stage = "NORMALIZATION"
        normalized = normalize_session_streaming(
            writer.directory,
            resource_callback=resource_callback,
            max_output_bytes=config.normalized_hard_limit_bytes,
        )
        report = _updated_finalization_report(
            report,
            normalization_state="PASS",
            normalized_sha256=normalized.normalized_sha256,
            finalization_state="RAW_PREFIX_SEALED",
        )
        _replace_finalization_report(report_path, report)

        stage = "REPLAY_TWICE"
        replayed = verify_normalized_session_streaming(
            writer.directory,
            replay_runs=2,
            resource_callback=resource_callback,
            max_output_bytes=config.normalized_hard_limit_bytes,
        )
        if replayed.normalized_sha256 != normalized.normalized_sha256:
            raise CaptureIntegrityError("two normalized replay runs changed output identity")
        finalization_ended_elapsed = time.monotonic() - started_monotonic
        finalization_ended_at_utc = datetime.now(UTC)
        report = _updated_finalization_report(
            report,
            replay_runs_completed=2,
            normalized_sha256=replayed.normalized_sha256,
            finalization_state="REPLAY_VALIDATED",
            finalization_ended_at_utc=finalization_ended_at_utc,
            finalization_ended_elapsed_seconds=finalization_ended_elapsed,
        )
        _replace_finalization_report(report_path, report)
        final_manifest = CaptureManifest.model_validate_json(
            (writer.directory / "session-manifest.json").read_bytes()
        )
        final_status = (
            capture_status
            if completion_state == "DURATION_COMPLETE"
            else "VALID_INTERRUPTED_PREFIX"
        )
        final_error = capture_error
        return PilotCaptureOutcome(
            status=final_status,
            session_directory=writer.directory,
            session_id=writer.session_id,
            manifest_sha256=final_manifest.manifest_sha256,
            normalized_record_count=replayed.normalized_record_count,
            error=final_error,
            elapsed_seconds=time.monotonic() - started_monotonic,
            selection=selection,
            channel_count=channel_count,
            completion_state=completion_state,
            stop_reason=stop_reason,
            finalization_state=report.finalization_state,
            finalization_report_path=report_path,
            normalized_counts_by_type=replayed.normalized_counts_by_type,
            instrument_ids_by_type=replayed.instrument_ids_by_type,
        )
    except Exception as exc:
        progress = writer.finalization_progress
        raw_manifest_path = writer.directory / "capture-manifest.json"
        manifest_sha256 = report.capture_manifest_sha256
        if progress["manifest_written"] and raw_manifest_path.is_file():
            try:
                existing_manifest = CaptureManifest.model_validate_json(
                    raw_manifest_path.read_bytes()
                )
                manifest_sha256 = existing_manifest.manifest_sha256
            except Exception:
                manifest_sha256 = None
        is_unsealable = isinstance(exc, CaptureIntegrityError) and (
            (stage == "RAW_PREFIX_SEAL" and not progress["raw_prefix_validated"])
            or stage == "RAW_VALIDATION"
        )
        finalization_state = "UNSEALABLE" if is_unsealable else "FINALIZATION_FAILED"
        if stage == "RAW_VALIDATION" or writer.finalization_stage == "RAW_READBACK_VALIDATION":
            raw_validation_state = "FAIL"
        elif progress["raw_prefix_validated"]:
            raw_validation_state = "PASS"
        else:
            raw_validation_state = report.raw_validation_state
        normalization_state = "FAIL" if stage == "NORMALIZATION" else report.normalization_state
        message = _safe_error_message(exc)
        traceback_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        failure = PilotFinalizationFailure(
            stage=(writer.finalization_stage if stage == "RAW_PREFIX_SEAL" else stage),
            exception_type=type(exc).__name__,
            safe_message=message,
            occurred_at_utc=datetime.now(UTC),
            traceback_sha256=hashlib.sha256(traceback_text.encode("utf-8")).hexdigest(),
        )
        finalization_ended_elapsed = time.monotonic() - started_monotonic
        finalization_ended_at_utc = datetime.now(UTC)
        report = _updated_finalization_report(
            report,
            last_sequence=writer.raw_record_count,
            gap_record_sequences=writer.gap_record_sequences,
            unknown_gap_record_sequences=writer.unknown_gap_record_sequences,
            gap_sequence_list_complete=progress["raw_prefix_validated"],
            capture_manifest_sha256=manifest_sha256,
            raw_writer_closed=progress["raw_writer_closed"],
            chunks_hashed=progress["chunks_hashed"],
            manifest_written=manifest_sha256 is not None,
            raw_validation_state=raw_validation_state,
            normalization_state=normalization_state,
            finalization_state=finalization_state,
            failure=failure,
            finalization_ended_at_utc=finalization_ended_at_utc,
            finalization_ended_elapsed_seconds=finalization_ended_elapsed,
        )
        report_write_error: Exception | None = None
        try:
            _replace_finalization_report(report_path, report)
        except Exception as write_exc:
            report_write_error = write_exc
        error = f"{failure.stage}: {failure.exception_type}: {failure.safe_message}"
        if report_write_error is not None:
            error += (
                f"; finalization report write failed: {_safe_error_message(report_write_error)}"
            )
        return PilotCaptureOutcome(
            status=finalization_state,
            session_directory=writer.directory,
            session_id=writer.session_id,
            manifest_sha256=manifest_sha256,
            normalized_record_count=0,
            error=error,
            elapsed_seconds=time.monotonic() - started_monotonic,
            selection=selection,
            channel_count=channel_count,
            completion_state=completion_state,
            stop_reason=stop_reason,
            finalization_state=finalization_state,
            finalization_report_path=report_path,
            normalized_counts_by_type={},
            instrument_ids_by_type={},
        )


def _emit(payload: dict[str, Any]) -> None:
    print(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")), flush=True
    )


def install_owner_stop_handlers(stop_event: threading.Event) -> dict[int, Any]:
    """Route qualified console stop signals through the pilot's graceful stop event."""
    signals = [signal.SIGINT]
    sigbreak = getattr(signal, "SIGBREAK", None)
    if sigbreak is not None:
        signals.append(sigbreak)
    previous: dict[int, Any] = {int(signum): signal.getsignal(signum) for signum in signals}

    def handle_interrupt(_signum: int, _frame: object) -> None:
        if not stop_event.is_set():
            stop_event.set()
            _emit({"event": "OWNER_STOP_REQUESTED", "safe_shutdown": "sealing current raw prefix"})

    for signum in signals:
        signal.signal(signum, handle_interrupt)
    return previous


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
    session_id: str | None = None,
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
    session_id = _session_id() if session_id is None else session_id
    if (
        not isinstance(session_id, str)
        or not 8 <= len(session_id) <= 80
        or not all(
            character in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
            for character in session_id
        )
    ):
        raise ValueError("pilot session ID must be 8-80 ASCII letters, digits, '_' or '-'")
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
        data_admission_start_monotonic=started_monotonic,
        data_admission_duration_seconds=duration_seconds,
        data_admission_start_utc=started_utc,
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

    def record_capture_failure(kind: str, details: dict[str, Any]) -> None:
        nonlocal result_status, error_text
        try:
            writer.append_lifecycle(kind, details=details, continuity_id="continuity-000")
        except Exception as record_exc:
            result_status = "CAPTURE_ERROR"
            suffix = (
                f"capture classification event failed: {type(record_exc).__name__}: "
                f"{_safe_error_message(record_exc)}"
            )
            error_text = f"{error_text}; {suffix}" if error_text else suffix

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
        error_text = f"{type(exc).__name__}: {_safe_error_message(exc)}"
        record_capture_failure(
            "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL",
            {"reason": error_text, "endpoint_class": "PRODUCTION_PUBLIC_READ_ONLY"},
        )
    except PilotResourcePreflightBlocked as exc:
        result_status = "STOPPED_FAIL_CLOSED"
        error_text = _safe_error_message(exc)
        record_capture_failure(
            "CAPTURE_ERROR",
            details={
                "exception_type": type(exc).__name__,
                "reason": error_text,
                "failure_class": "RESOURCE_SAFETY",
            },
        )
    except Exception as exc:
        result_status = "CAPTURE_ERROR"
        error_text = f"{type(exc).__name__}: {_safe_error_message(exc)}"
        record_capture_failure(
            "CAPTURE_ERROR",
            {"exception_type": type(exc).__name__, "reason": _safe_error_message(exc)},
        )
    outcome = _finalize_pilot_capture(
        writer,
        config=config,
        config_file_sha256=config_file_sha256,
        duration_seconds=duration_seconds,
        started_monotonic=started_monotonic,
        capture_status=result_status,
        capture_error=error_text,
        selection=selection,
        channel_count=len(channels),
        resource_callback=sample_postcapture_resources,
    )
    if outcome.status == "PASS":
        counts = outcome.normalized_counts_by_type
        coverage = outcome.instrument_ids_by_type
        required_types = {
            "option_book",
            "option_ticker",
            "future_book",
            "future_perp_state",
            "index_price",
        }
        coverage_error: str | None = None
        if not required_types <= set(counts):
            coverage_error = (
                "pilot did not observe required selected books, tickers, and BTC USDC index data"
            )
        elif selection is not None:
            selected_options = set(selection.option_ids)
            selected_derivatives = set(selection.future_ids) | {"BTC_USDC-PERPETUAL"}
            if not selected_options <= set(coverage.get("option_book", ())):
                coverage_error = "one or more selected options produced no normalized book"
            elif not selected_options <= set(coverage.get("option_ticker", ())):
                coverage_error = "one or more selected options produced no normalized ticker"
            elif not selected_derivatives <= set(coverage.get("future_book", ())):
                coverage_error = (
                    "one or more selected futures/perpetual produced no normalized book"
                )
            elif not selected_derivatives <= set(coverage.get("future_perp_state", ())):
                coverage_error = (
                    "one or more selected futures/perpetual produced no normalized ticker"
                )
        if coverage_error is not None:
            return PilotCaptureOutcome(
                status="PUBLIC_INTEGRATION_BLOCKED_EXTERNAL",
                session_directory=outcome.session_directory,
                session_id=outcome.session_id,
                manifest_sha256=outcome.manifest_sha256,
                normalized_record_count=outcome.normalized_record_count,
                error=coverage_error,
                elapsed_seconds=outcome.elapsed_seconds,
                selection=outcome.selection,
                channel_count=outcome.channel_count,
                completion_state=outcome.completion_state,
                stop_reason=outcome.stop_reason,
                finalization_state=outcome.finalization_state,
                finalization_report_path=outcome.finalization_report_path,
                normalized_counts_by_type=outcome.normalized_counts_by_type,
                instrument_ids_by_type=outcome.instrument_ids_by_type,
            )
    return outcome


def capture_public_pilot_session_sync(
    *,
    output_root: Path,
    duration_seconds: int,
    config_path: Path = PILOT_CONFIG_DEFAULT,
    session_id: str | None = None,
) -> PilotCaptureOutcome:
    stop_event = threading.Event()
    previous_handlers = install_owner_stop_handlers(stop_event)
    try:
        return asyncio.run(
            capture_public_pilot_session(
                output_root=output_root,
                duration_seconds=duration_seconds,
                config_path=config_path,
                stop_event=stop_event,
                session_id=session_id,
            )
        )
    finally:
        for signum, previous_handler in previous_handlers.items():
            signal.signal(signum, previous_handler)


def validate_pilot_session(directory: Path, *, smoke_only: bool = False) -> dict[str, Any]:
    raw_stream = verify_raw_session_stream(directory)
    raw_records = raw_stream.first_records
    raw_record_count = raw_stream.record_count
    raw_manifest = raw_stream.capture_manifest
    raw_manifest_bytes = (directory / "capture-manifest.json").read_bytes()
    final_manifest_bytes = (directory / "session-manifest.json").read_bytes()
    manifest = CaptureManifest.model_validate_json(final_manifest_bytes)
    if (
        manifest.capture_session_id != raw_manifest.capture_session_id
        or manifest.raw_capture_manifest_sha256 != hashlib.sha256(raw_manifest_bytes).hexdigest()
        or manifest.normalized_artifact_id != "normalized-records"
        or manifest.normalized_artifact_sha256 is None
    ):
        raise ValueError("finalized session manifest is not bound to its verified raw capture")
    report_path = directory / "pilot-finalization.json"
    finalization_report: PilotFinalizationReport | None = None
    if report_path.exists():
        try:
            finalization_report = PilotFinalizationReport.model_validate_json(
                report_path.read_bytes()
            )
        except (OSError, ValueError) as exc:
            raise ValueError(f"pilot finalization report is invalid: {exc}") from exc
        if (
            finalization_report.capture_session_id != raw_manifest.capture_session_id
            or finalization_report.capture_manifest_sha256 != raw_manifest.manifest_sha256
            or finalization_report.last_sequence != raw_stream.last_record_sequence
            or finalization_report.gap_record_sequences != raw_stream.gap_record_sequences
            or finalization_report.unknown_gap_record_sequences
            != raw_stream.unknown_gap_record_sequences
            or not finalization_report.gap_sequence_list_complete
        ):
            raise ValueError("pilot finalization report is not bound to the verified raw prefix")
        raw_finalization = raw_manifest.finalization_metadata
        if raw_finalization is None or manifest.finalization_metadata != raw_finalization:
            raise ValueError("raw and normalized manifests disagree on finalization metadata")
        if (
            raw_finalization.target_duration_seconds != finalization_report.target_duration_seconds
            or raw_finalization.actual_duration_seconds
            != finalization_report.actual_duration_seconds
            or raw_finalization.completion_state != finalization_report.completion_state
            or raw_finalization.stop_reason != finalization_report.stop_reason
            or raw_finalization.last_sequence != finalization_report.last_sequence
            or raw_finalization.gap_record_sequences != finalization_report.gap_record_sequences
            or raw_finalization.unknown_gap_record_sequences
            != finalization_report.unknown_gap_record_sequences
            or raw_finalization.gap_sequence_list_complete
            != finalization_report.gap_sequence_list_complete
        ):
            raise ValueError("finalization report disagrees with sealed manifest metadata")
        if finalization_report.schema_version == "ov1.ov1_001_finalization.v2" and (
            raw_manifest.started_at_utc != finalization_report.capture_started_at_utc
            or raw_manifest.ended_at_utc != finalization_report.process_capture_stop_at_utc
            or raw_finalization.data_admission_end_at_utc
            != finalization_report.data_admission_end_at_utc
            or raw_finalization.data_admission_end_elapsed_seconds
            != finalization_report.data_admission_end_elapsed_seconds
            or raw_finalization.data_admission_closed_at_utc
            != finalization_report.data_admission_closed_at_utc
            or raw_finalization.data_admission_closed_elapsed_seconds
            != finalization_report.data_admission_closed_elapsed_seconds
            or raw_finalization.process_capture_stop_at_utc
            != finalization_report.process_capture_stop_at_utc
            or raw_finalization.process_capture_stop_elapsed_seconds
            != finalization_report.process_capture_stop_elapsed_seconds
            or raw_finalization.data_admission_close_reason
            != finalization_report.data_admission_close_reason
            or raw_finalization.late_market_data_rejections
            != finalization_report.late_market_data_rejections
        ):
            raise ValueError("finalization report disagrees with sealed phase timing")
        stop_details = raw_stream.capture_stop_details
        expected_stop_details: list[tuple[str, Any]] = [
            ("requested_duration_seconds", finalization_report.target_duration_seconds),
            (
                "actual_duration_seconds",
                format(finalization_report.actual_duration_seconds, ".6f"),
            ),
            ("completion_state", finalization_report.completion_state),
            ("stop_reason", finalization_report.stop_reason),
            ("last_sequence", finalization_report.last_sequence),
            ("capture_status", finalization_report.capture_status),
            ("gap_record_sequences", list(finalization_report.gap_record_sequences)),
            (
                "unknown_gap_record_sequences",
                list(finalization_report.unknown_gap_record_sequences),
            ),
        ]
        if finalization_report.schema_version == "ov1.ov1_001_finalization.v2":
            assert finalization_report.data_admission_end_at_utc is not None
            assert finalization_report.data_admission_end_elapsed_seconds is not None
            assert finalization_report.data_admission_closed_at_utc is not None
            assert finalization_report.data_admission_closed_elapsed_seconds is not None
            assert finalization_report.process_capture_stop_at_utc is not None
            assert finalization_report.process_capture_stop_elapsed_seconds is not None
            expected_stop_details.extend(
                [
                    (
                        "data_admission_end_at_utc",
                        finalization_report.data_admission_end_at_utc.isoformat().replace(
                            "+00:00", "Z"
                        ),
                    ),
                    (
                        "data_admission_end_elapsed_seconds",
                        format(finalization_report.data_admission_end_elapsed_seconds, ".17g"),
                    ),
                    (
                        "data_admission_closed_at_utc",
                        finalization_report.data_admission_closed_at_utc.isoformat().replace(
                            "+00:00", "Z"
                        ),
                    ),
                    (
                        "data_admission_closed_elapsed_seconds",
                        format(finalization_report.data_admission_closed_elapsed_seconds, ".17g"),
                    ),
                    (
                        "data_admission_close_reason",
                        finalization_report.data_admission_close_reason,
                    ),
                    (
                        "late_market_data_rejections",
                        finalization_report.late_market_data_rejections,
                    ),
                    (
                        "process_capture_stop_at_utc",
                        finalization_report.process_capture_stop_at_utc.isoformat().replace(
                            "+00:00", "Z"
                        ),
                    ),
                    (
                        "process_capture_stop_elapsed_seconds",
                        format(finalization_report.process_capture_stop_elapsed_seconds, ".17g"),
                    ),
                ]
            )
        if any(stop_details.get(key) != value for key, value in expected_stop_details):
            raise ValueError("pilot finalization report conflicts with the raw stop event")
        if finalization_report.finalization_state != "REPLAY_VALIDATED":
            failure_text = (
                f": {finalization_report.failure.safe_message}"
                if finalization_report.failure is not None
                else ""
            )
            raise ValueError(
                "pilot finalization did not reach deterministic replay validation: "
                f"{finalization_report.finalization_state}{failure_text}"
            )
    elif raw_manifest.finalization_metadata is not None:
        raise ValueError("sealed pilot finalization metadata lacks its self-hashed receipt")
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
    streamed = verify_normalized_session_streaming(
        directory,
        replay_runs=2,
        max_output_bytes=config.normalized_hard_limit_bytes,
    )
    normalized_count = streamed.normalized_record_count
    counts_by_type = streamed.normalized_counts_by_type
    ids_by_type = {kind: set(values) for kind, values in streamed.instrument_ids_by_type.items()}
    option_set = set(option_ids)
    derivative_set = set(futures) | {"BTC_USDC-PERPETUAL"}
    duration_complete = (
        finalization_report is None or finalization_report.completion_state == "DURATION_COMPLETE"
    )
    if duration_complete:
        if not option_set <= ids_by_type.get("option_book", set()):
            raise ValueError("one or more selected options never produced a normalized book")
        if not option_set <= ids_by_type.get("option_ticker", set()):
            raise ValueError("one or more selected options never produced a normalized ticker")
        if not derivative_set <= ids_by_type.get("future_book", set()):
            raise ValueError(
                "one or more selected futures/perpetual never produced a normalized book"
            )
        if not derivative_set <= ids_by_type.get("future_perp_state", set()):
            raise ValueError(
                "one or more selected futures/perpetual never produced a normalized ticker"
            )
        if not counts_by_type.get("index_price", 0):
            raise ValueError("smoke session contains no BTC USDC index record")
    duration = (manifest.ended_at_utc - manifest.started_at_utc).total_seconds()
    if (
        finalization_report is not None
        and finalization_report.schema_version == "ov1.ov1_001_finalization.v2"
    ):
        if finalization_report.completion_state == "DURATION_COMPLETE":
            if not finalization_report.data_admission_within_bound:
                raise ValueError("duration-complete receipt exceeds the data-admission bound")
            result = "PASS"
        else:
            result = "VALID_INTERRUPTED_PREFIX"
    elif finalization_report is not None and finalization_report.completion_state == "INTERRUPTED":
        result = "VALID_INTERRUPTED_PREFIX"
        if abs(duration - finalization_report.actual_duration_seconds) > 2.0:
            raise ValueError("reported interrupted duration differs from the sealed raw interval")
    elif smoke_only:
        result = "PASS"
        if not config.smoke_min_seconds <= duration <= config.smoke_max_seconds:
            raise ValueError("smoke capture duration is outside the configured 60–120 second bound")
    elif not config.max_duration_seconds - 2 <= duration <= config.max_duration_seconds:
        raise ValueError("four-hour capture duration is outside the configured completion bound")
    else:
        result = "PASS"
    trade_count = counts_by_type.get("trade", 0)
    return {
        "result": result,
        "capture_session_id": manifest.capture_session_id,
        "manifest_sha256": manifest.manifest_sha256,
        "duration_seconds": round(duration, 3),
        "data_admission_within_bound": (
            finalization_report.data_admission_within_bound
            if finalization_report is not None
            else None
        ),
        "process_capture_stop_elapsed_seconds": (
            finalization_report.process_capture_stop_elapsed_seconds
            if finalization_report is not None
            else None
        ),
        "finalization_end_elapsed_seconds": (
            finalization_report.finalization_ended_elapsed_seconds
            if finalization_report is not None
            else None
        ),
        "completion_state": (
            finalization_report.completion_state
            if finalization_report is not None
            else "LEGACY_METADATA_UNAVAILABLE"
        ),
        "stop_reason": (
            finalization_report.stop_reason
            if finalization_report is not None
            else "LEGACY_METADATA_UNAVAILABLE"
        ),
        "capture_complete": duration_complete,
        "finalization_state": (
            finalization_report.finalization_state
            if finalization_report is not None
            else "LEGACY_VALIDATED"
        ),
        "finalization_report_sha256": (
            finalization_report.report_sha256 if finalization_report is not None else None
        ),
        "raw_record_count": raw_record_count,
        "raw_bytes": sum(
            (directory / item.file_name).stat().st_size for item in manifest.raw_artifacts
        ),
        "normalized_record_count": normalized_count,
        "normalized_counts_by_type": dict(sorted(counts_by_type.items())),
        "gap_count": manifest.gap_count,
        "unknown_gap_count": manifest.unknown_gap_count,
        "gap_record_sequences": list(raw_stream.gap_record_sequences),
        "unknown_gap_record_sequences": list(raw_stream.unknown_gap_record_sequences),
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
