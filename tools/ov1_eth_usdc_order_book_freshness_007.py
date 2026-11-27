"""One-shot Mission 007 ETH_USDC book freshness diagnostic and conditional paper cycle."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Callable

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))
sys.path.insert(0, str(REPOSITORY_ROOT / "src"))

from ov1.execution.eth_usdc_options_paper import EthUsdcPaperSettings
from ov1.market.deribit.eth_usdc_options import (
    MAX_BOOK_AGE_MS,
    MAX_INVENTORY_BODY_BYTES,
    MAX_PUBLIC_RPC_REQUESTS,
    MAX_TOTAL_BODY_BYTES,
    BoundedDeribitPublicRpc,
    EthUsdcInstrument,
    EthUsdcPublicDataError,
    PublicDataAuthorizationExpired,
    PublicJsonRpcResponse,
    PublicRequestEvidence,
    diagnose_order_book_observation,
    parse_server_time,
)
from ov1.runtime.eth_usdc_options_paper import persist_mandatory_receipt
from tools.ov1_eth_usdc_options_public_paper_cycle_004 import (
    BOOK_FRESHNESS_007_MISSION_ID,
    MISSION_AUTHORIZATION_EXPIRIES_UTC,
    _request_payload,
    run_public_cycle,
)

MISSION_ID = BOOK_FRESHNESS_007_MISSION_ID
AUTHORIZATION_EXPIRES_AT_UTC = MISSION_AUTHORIZATION_EXPIRIES_UTC[MISSION_ID]
MISSION_006_DIRECTORY = Path(
    r"F:\quant\reports\OV1_ETH_USDC_OPTIONS_PUBLIC_CYCLE_006_20261104T065211Z"
)
MISSION_003_RESERVATION = (
    REPOSITORY_ROOT
    / "evidence/OV1-001/OV1_ETH_USDC_OPTIONS_PAPER_LIFECYCLE_003/MISSION_RECEIPT.json"
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class Mission007Stop(RuntimeError):
    def __init__(self, message: str, *, reason_code: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _payload_hash(payload: dict[str, object]) -> str:
    encoded = (json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    return _sha256(encoded)


def _write_envelope(path: Path, payload: dict[str, object]) -> tuple[Path, str]:
    return (
        persist_mandatory_receipt(
            path,
            {"payload": payload, "payload_sha256": _payload_hash(payload)},
            repository_root=REPOSITORY_ROOT,
        ),
        _payload_hash(payload),
    )


def _read_envelope(path: Path) -> tuple[dict[str, object], str]:
    wrapper = json.loads(path.read_text(encoding="utf-8"))
    if type(wrapper) is not dict or type(wrapper.get("payload")) is not dict:
        raise ValueError(f"Mission 006 envelope is invalid: {path.name}")
    payload = wrapper["payload"]
    if wrapper.get("payload_sha256") != _payload_hash(payload):
        raise ValueError(f"Mission 006 payload hash does not verify: {path.name}")
    return payload, _sha256_file(path)


def _git_read(*arguments: str) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=REPOSITORY_ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return completed.stdout.strip()


def _load_mission_006(directory: Path) -> dict[str, object]:
    root = Path(directory).expanduser().resolve()
    if root == REPOSITORY_ROOT or REPOSITORY_ROOT in root.parents:
        raise ValueError("Mission 006 receipts must remain outside the repository")
    closeout_path = root / "mission-closeout.json"
    stop_path = root / "paper-cycle" / "stop-receipt.json"
    preflight_path = root / "paper-cycle" / "preflight.json"
    freeze_path = root / "paper-cycle" / "candidate-freeze.json"
    closeout, closeout_file_hash = _read_envelope(closeout_path)
    stop, stop_file_hash = _read_envelope(stop_path)
    preflight, preflight_file_hash = _read_envelope(preflight_path)
    freeze = json.loads(freeze_path.read_text(encoding="utf-8"))
    if (
        closeout.get("mission_id") != "OV1_ETH_USDC_OPTIONS_PUBLIC_CYCLE_006"
        or closeout.get("disposition") != "BLOCKED_STALE_OR_FUTURE_ORDER_BOOK"
        or closeout.get("integrity", {}).get("original_manifest_all_valid") is not True
        or stop.get("mission_id") != closeout.get("mission_id")
        or stop.get("request_count") != 7
        or stop.get("paper_decision_recorded") is not False
        or preflight.get("mission_id") != closeout.get("mission_id")
        or preflight.get("authorization_expires_at_utc") != "2026-11-06T00:00:00Z"
        or freeze.get("mission_id") != closeout.get("mission_id")
        or freeze.get("selection_rule") != "ETH_USDC_LINEAR_CALL_NEAREST_105PCT_EARLIEST_1D_7D_V1"
        or freeze.get("option_price_inspected_before_freeze") is not False
    ):
        raise ValueError("Mission 006 evidence does not match the authorized frozen stale-book case")
    instrument = freeze.get("instrument")
    if (
        type(instrument) is not dict
        or instrument.get("instrument_name") != "ETH_USDC-5NOV26-2420-C"
        or instrument.get("instrument_id") != 725264
        or instrument.get("state") != "open"
        or instrument.get("is_active") is not True
    ):
        raise ValueError("Mission 006 frozen instrument identity is unavailable or inconsistent")
    stop_requests = stop.get("requests")
    if type(stop_requests) is not list or len(stop_requests) != 7:
        raise ValueError("Mission 006 request receipts are incomplete")
    book_receipt = stop_requests[5]
    if (
        book_receipt.get("method") != "public/get_order_book"
        or book_receipt.get("sequence") != 6
        or book_receipt.get("params")
        != {"depth": 5, "instrument_name": instrument["instrument_name"]}
        or book_receipt.get("body_sha256") != closeout.get("cycle_stop", {}).get("book_response_sha256")
    ):
        raise ValueError("Mission 006 stop receipt does not bind to the frozen option book request")
    manifest_entries = {
        item.get("path"): item.get("sha256")
        for item in closeout.get("integrity", {}).get("original_manifest_entries", [])
        if type(item) is dict and item.get("valid") is True
    }
    for relative, actual in (
        ("paper-cycle/stop-receipt.json", stop_file_hash),
        ("paper-cycle/preflight.json", preflight_file_hash),
        ("paper-cycle/candidate-freeze.json", _sha256_file(freeze_path)),
    ):
        if manifest_entries.get(relative) != actual:
            raise ValueError(f"Mission 006 manifest mismatch for {relative}")
    return {
        "directory": str(root),
        "closeout_file_sha256": closeout_file_hash,
        "stop_receipt_file_sha256": stop_file_hash,
        "preflight_file_sha256": preflight_file_hash,
        "candidate_freeze_file_sha256": _sha256_file(freeze_path),
        "candidate_freeze": freeze,
        "instrument": instrument,
        "prior_book_receipt": book_receipt,
        "prior_reason": closeout.get("cycle_stop", {}).get("error"),
        "mission_003_reservation_sha256": closeout.get("mission_003_unresolved_reservation", {}).get("sha256_after"),
    }


def _instrument_matches_freeze(instrument: EthUsdcInstrument, frozen: dict[str, object]) -> bool:
    expected_expiry = frozen.get("expiry_utc")
    actual_expiry = instrument.expiry_utc.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    checks = {
        "instrument_name": instrument.instrument_name,
        "instrument_id": instrument.instrument_id,
        "option_type": instrument.option_type,
        "strike_usdc_per_eth": str(instrument.strike_usdc_per_eth),
        "expiry_utc": actual_expiry,
        "instrument_type": instrument.instrument_type,
        "base_currency": instrument.base_currency,
        "quote_currency": instrument.quote_currency,
        "counter_currency": instrument.counter_currency,
        "settlement_currency": instrument.settlement_currency,
        "price_index": instrument.price_index,
        "contract_size_eth_per_contract": str(instrument.contract_size_eth_per_contract),
        "minimum_quantity_eth": str(instrument.minimum_quantity_eth),
        "quantity_increment_eth": str(instrument.quantity_increment_eth),
    }
    return all(frozen.get(key) == value for key, value in checks.items()) and expected_expiry == actual_expiry


def _new_output_root(path: Path) -> Path:
    target = Path(path).expanduser().resolve()
    if target == REPOSITORY_ROOT or REPOSITORY_ROOT in target.parents:
        raise ValueError("Mission 007 evidence must be written outside the repository")
    if target.exists():
        raise FileExistsError("Mission 007 output already exists; refusing to overwrite evidence")
    target.mkdir(parents=True)
    return target


def _write_report(root: Path, closeout: dict[str, object]) -> Path:
    diagnostic = closeout.get("freshness_diagnostic")
    reason = diagnostic.get("reason_code") if type(diagnostic) is dict else closeout.get("stop_reason_code")
    age = diagnostic.get("computed_book_age_ms") if type(diagnostic) is dict else None
    text = "\n".join(
        [
            f"# {MISSION_ID}",
            "",
            f"- Disposition: `{closeout.get('disposition')}`",
            f"- Root cause: `{closeout.get('root_cause')}`",
            f"- Current observation reason: `{reason}`",
            f"- Computed venue-age bracket: `{json.dumps(age, sort_keys=True) if age is not None else 'unavailable'}`",
            f"- Public requests: `{closeout.get('request_count')}`",
            f"- Response-body bytes: `{closeout.get('response_body_bytes')}`",
            f"- Paper cycle: `{closeout.get('paper_cycle_disposition')}`",
            "- No private APIs, orders, wallets, capital, or protected OOS data were accessed.",
            "- A single REST snapshot leaves book continuity `UNPROVEN_SINGLE_REST_SNAPSHOT`.",
            "",
        ]
    )
    path = root / "report.md"
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
        stream.flush()
        import os

        os.fsync(stream.fileno())
    return path


def _write_hash_manifest(root: Path) -> Path:
    manifest = root / "SHA256SUMS.txt"
    rows = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and path != manifest:
            rows.append(f"{_sha256_file(path)}  {path.relative_to(root).as_posix()}\n")
    with manifest.open("x", encoding="utf-8", newline="\n") as stream:
        stream.writelines(rows)
        stream.flush()
        import os

        os.fsync(stream.fileno())
    return manifest


def run_mission_007(
    output_dir: Path,
    *,
    owner_authorization_confirmed: bool,
    mission_006_directory: Path = MISSION_006_DIRECTORY,
    settings: EthUsdcPaperSettings | None = None,
    diagnostic_client: BoundedDeribitPublicRpc | None = None,
    cycle_client_factory: Callable[[int, int], BoundedDeribitPublicRpc] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, object]:
    if owner_authorization_confirmed is not True:
        raise ValueError("exact owner authorization confirmation is required before public requests")
    now = datetime.now(UTC) if now_utc is None else now_utc
    if type(now) is not datetime or now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise ValueError("Mission 007 start time must be timezone-aware UTC")
    if now >= AUTHORIZATION_EXPIRES_AT_UTC:
        raise PublicDataAuthorizationExpired("Mission 007 authorization expired before any public request")
    mission_006 = _load_mission_006(mission_006_directory)
    reservation_before = _sha256_file(MISSION_003_RESERVATION)
    if mission_006["mission_003_reservation_sha256"] != reservation_before:
        raise ValueError("Mission 003 unresolved reservation differs from the Mission 006 preserved hash")
    effective_settings = settings or EthUsdcPaperSettings.from_env()
    if effective_settings.paper_live_enabled or effective_settings.probe_enabled:
        raise ValueError("Mission 007 requires paper-live and engineering-probe gates to remain false")
    if effective_settings.data_capture_enabled:
        effective_settings = EthUsdcPaperSettings(
            paper_live_enabled=False,
            probe_enabled=False,
            data_capture_enabled=False,
            initial_cash_usdc=effective_settings.initial_cash_usdc,
            max_risk_usdc=effective_settings.max_risk_usdc,
            max_cycles=effective_settings.max_cycles,
            probe_max_hold_seconds=effective_settings.probe_max_hold_seconds,
        )
    root = _new_output_root(output_dir)
    try:
        repo_identity = {
            "root": _git_read("rev-parse", "--show-toplevel"),
            "branch": _git_read("branch", "--show-current"),
            "head": _git_read("rev-parse", "HEAD"),
            "status_short": _git_read("status", "--short"),
            "worktrees_porcelain": _git_read("worktree", "list", "--porcelain"),
        }
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("read-only Git preflight failed before any public request") from exc
    source_paths = (
        REPOSITORY_ROOT / "src/ov1/market/deribit/eth_usdc_options.py",
        REPOSITORY_ROOT / "src/ov1/runtime/eth_usdc_options_paper.py",
        REPOSITORY_ROOT / "src/ov1/execution/eth_usdc_options_paper.py",
        REPOSITORY_ROOT / "tools/ov1_eth_usdc_options_public_paper_cycle_004.py",
        REPOSITORY_ROOT / "tools/ov1_eth_usdc_order_book_freshness_007.py",
        REPOSITORY_ROOT / "tests/test_eth_usdc_book_freshness_007.py",
        REPOSITORY_ROOT / "tests/test_eth_usdc_options_paper_003.py",
        REPOSITORY_ROOT / "tests/test_eth_usdc_public_cycle_004.py",
        REPOSITORY_ROOT / "tests/test_eth_usdc_rpc_correlation_005.py",
    )
    preflight = {
        "mission_id": MISSION_ID,
        "authorization": "OWNER_AUTHORIZED_FOR_THIS_EXACT_MISSION",
        "authorization_expires_at_utc": AUTHORIZATION_EXPIRES_AT_UTC.isoformat().replace("+00:00", "Z"),
        "started_at_utc": now.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "repository_identity": repo_identity,
        "source_code_sha256": {
            str(path.relative_to(REPOSITORY_ROOT)): _sha256_file(path)
            for path in source_paths
        },
        "mission_006_inputs": {
            key: value for key, value in mission_006.items() if key not in {"candidate_freeze", "prior_book_receipt"}
        },
        "frozen_instrument": mission_006["instrument"],
        "mission_003_reservation_sha256_before": reservation_before,
        "request_limits": {
            "max_public_get_post_requests": MAX_PUBLIC_RPC_REQUESTS,
            "max_inventory_response_bytes": MAX_INVENTORY_BODY_BYTES,
            "max_total_response_body_bytes": MAX_TOTAL_BODY_BYTES,
            "max_timeout_seconds": 30,
            "redirects": False,
            "automatic_retries": False,
            "paid_spend_usd": "0",
            "raw_response_capture": False,
        },
        "settings": {
            "paper_live_enabled": effective_settings.paper_live_enabled,
            "probe_enabled": effective_settings.probe_enabled,
            "data_capture_enabled": effective_settings.data_capture_enabled,
            "autonomous_worker_enabled": False,
            "explicit_one_shot_invocation": True,
            "paper_nav_usdc": str(effective_settings.initial_cash_usdc),
            "risk_cap_usdc": str(effective_settings.max_risk_usdc),
            "max_cycles": effective_settings.max_cycles,
        },
        "prohibited_activity": {
            "private_api_calls": 0,
            "exchange_order_attempts": 0,
            "wallet_or_capital_use": False,
            "m033_oos_access": False,
            "git_delivery_or_deployment": False,
        },
    }
    preflight_path, preflight_hash = _write_envelope(root / "preflight.json", preflight)
    client = diagnostic_client or BoundedDeribitPublicRpc(
        timeout_seconds=10,
        capture_raw=False,
        authorization_expires_at_utc=AUTHORIZATION_EXPIRES_AT_UTC,
    )
    if type(client) is not BoundedDeribitPublicRpc or client.prior_request_count != 0 or client.requests:
        raise ValueError("Mission 007 diagnostic requires one unused bounded Deribit public client")
    frozen = mission_006["instrument"]
    diagnostic: dict[str, object] | None = None
    cycle_failure_diagnostic: dict[str, object] | None = None
    cycle_result: dict[str, object] | None = None
    diagnostic_requests: list[dict[str, object]] = []
    cycle_client: BoundedDeribitPublicRpc | None = None
    stop_reason_code: str | None = None
    stop_error: str | None = None
    disposition = "STOPPED"
    root_cause = "UNKNOWN"
    paper_cycle_disposition = "NOT_RUN"
    try:
        detail_response = client.post(
            "public/get_instrument", {"instrument_name": frozen["instrument_name"]}
        )
        if type(detail_response.result) is not dict:
            raise Mission007Stop(
                "Current Deribit instrument response is not an object",
                reason_code="INSTRUMENT_METADATA_INVALID",
            )
        if detail_response.result.get("state") != "open" or detail_response.result.get("is_active") is not True:
            raise Mission007Stop(
                "The previously frozen Mission 006 option is no longer active/open",
                reason_code="BOOK_STATE_NOT_OPEN",
            )
        try:
            instrument = EthUsdcInstrument.from_api(detail_response.result)
        except EthUsdcPublicDataError as exc:
            raise Mission007Stop(
                f"Current contract metadata failed validation: {exc}",
                reason_code="INSTRUMENT_METADATA_INVALID",
            ) from exc
        if not _instrument_matches_freeze(instrument, frozen):
            raise Mission007Stop(
                "Current Deribit contract metadata no longer matches the Mission 006 frozen ID",
                reason_code="BOOK_INSTRUMENT_MISMATCH",
            )
        before_response = client.post("public/get_time")
        before_ms = parse_server_time(before_response.result)
        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        if instrument.expiry_utc <= epoch + timedelta(milliseconds=before_ms):
            raise Mission007Stop(
                "The Mission 006 option is expired at the Deribit server-time reference",
                reason_code="BOOK_STATE_NOT_OPEN",
            )
        book_response = client.post(
            "public/get_order_book",
            {"instrument_name": instrument.instrument_name, "depth": 5},
        )
        after_response = client.post("public/get_time")
        _, diagnostic = diagnose_order_book_observation(
            book_response.result,
            instrument=instrument,
            book_request=book_response.request,
            get_time_before=before_response,
            get_time_after=after_response,
            max_age_ms=MAX_BOOK_AGE_MS,
        )
        if diagnostic["validation"] != "PASS":
            raise Mission007Stop(
                "Bounded Mission 007 order-book observation failed its quality predicates",
                reason_code=str(diagnostic.get("reason_code") or "BOOK_DEPTH_INVALID"),
            )
        diagnostic_requests = [_request_payload(item) for item in client.requests]
        diagnostic_requests[2]["order_book_freshness_diagnostic"] = diagnostic
        diagnostic_payload = {
            "mission_id": MISSION_ID,
            "instrument": {
                "instrument_name": instrument.instrument_name,
                "instrument_id": instrument.instrument_id,
                "state": instrument.state,
                "is_active": instrument.is_active,
                "expiry_utc": instrument.expiry_utc.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "strike_usdc_per_eth": str(instrument.strike_usdc_per_eth),
            },
            "frozen_instrument_identity_matches": True,
            "freshness_diagnostic": diagnostic,
            "requests": diagnostic_requests,
            "request_count": len(client.requests),
            "response_body_bytes": client.total_body_bytes,
            "raw_response_capture_enabled": False,
            "continuity": "UNPROVEN_SINGLE_REST_SNAPSHOT",
            "orders_or_private_api_calls": 0,
        }
        _write_envelope(root / "freshness-diagnostic.json", diagnostic_payload)
        disposition = "FRESHNESS_DIAGNOSTIC_PASSED"
        root_cause = "CURRENT_BOOK_VALIDATION_PASSED; MISSION_006_TIMESTAMP_NOT_RETAINED"
        paper_cycle_disposition = "CONDITIONAL_CYCLE_PENDING"

        now_after_diagnostic = datetime.now(UTC)
        cycle_client = (
            cycle_client_factory(len(client.requests), client.total_body_bytes)
            if cycle_client_factory is not None
            else BoundedDeribitPublicRpc(
                timeout_seconds=10,
                capture_raw=False,
                prior_request_count=len(client.requests),
                prior_response_body_bytes=client.total_body_bytes,
                authorization_expires_at_utc=AUTHORIZATION_EXPIRES_AT_UTC,
            )
        )
        cycle_result = run_public_cycle(
            root / "paper-cycle",
            settings=effective_settings,
            owner_authorization_confirmed=True,
            engineering_probe_requested=False,
            prior_request_receipts=tuple(diagnostic_requests),
            mission_id=MISSION_ID,
            authorization_expires_at_utc=AUTHORIZATION_EXPIRES_AT_UTC,
            client=cycle_client,
            now_utc=now_after_diagnostic,
        )
        disposition = "FRESHNESS_DIAGNOSTIC_AND_PUBLIC_PAPER_CYCLE_COMPLETED"
        root_cause = "CURRENT_BOOK_VALIDATION_PASSED; MISSION_006_TIMESTAMP_NOT_RETAINED"
        paper_cycle_disposition = str(cycle_result.get("disposition", "UNKNOWN"))
    except (EthUsdcPublicDataError, Mission007Stop, ValueError, RuntimeError) as exc:
        stop_error = str(exc)[:500]
        stop_reason_code = getattr(exc, "reason_code", None)
        if paper_cycle_disposition == "CONDITIONAL_CYCLE_PENDING":
            paper_cycle_disposition = "STOPPED_CONDITIONAL_CYCLE"
        if type(getattr(exc, "diagnostic", None)) is dict:
            if paper_cycle_disposition == "CONDITIONAL_CYCLE_PENDING":
                cycle_failure_diagnostic = getattr(exc, "diagnostic")
            else:
                diagnostic = getattr(exc, "diagnostic")
        if diagnostic is not None and stop_reason_code in {
            "BOOK_TIMESTAMP_FUTURE",
            "BOOK_LAST_CHANGE_TOO_OLD",
            "BOOK_TIMESTAMP_INVALID",
            "BOOK_TIMESTAMP_MISSING",
            "CLOCK_REFERENCE_INVALID",
            "BOOK_STATE_NOT_OPEN",
            "BOOK_DEPTH_INVALID",
            "BOOK_INSTRUMENT_MISMATCH",
        }:
            root_cause = stop_reason_code
            disposition = f"BLOCKED_{stop_reason_code}"
        elif isinstance(exc, PublicDataAuthorizationExpired):
            root_cause = "AUTHORIZATION_EXPIRED"
            disposition = "STOPPED_AUTHORIZATION_EXPIRED"
        elif stop_reason_code:
            root_cause = stop_reason_code
            disposition = f"STOPPED_{stop_reason_code}"
        else:
            root_cause = "UNKNOWN_LOCAL_OR_PUBLIC_DATA_FAILURE"
            disposition = "STOPPED_WITHOUT_VALID_BOOK"
        if cycle_result is not None:
            paper_cycle_disposition = str(cycle_result.get("disposition", "CYCLE_STOPPED"))
    except Exception as exc:
        stop_error = str(exc)[:500]
        stop_reason_code = getattr(exc, "reason_code", None)
        if paper_cycle_disposition == "CONDITIONAL_CYCLE_PENDING":
            paper_cycle_disposition = "STOPPED_CONDITIONAL_CYCLE"
        if type(getattr(exc, "diagnostic", None)) is dict:
            if paper_cycle_disposition == "CONDITIONAL_CYCLE_PENDING":
                cycle_failure_diagnostic = getattr(exc, "diagnostic")
            else:
                diagnostic = getattr(exc, "diagnostic")
        root_cause = stop_reason_code or "UNEXPECTED_FAILURE"
        disposition = "STOPPED_UNEXPECTED_FAILURE"

    if not diagnostic_requests:
        diagnostic_requests = [_request_payload(item) for item in client.requests]
    book_index = next(
        (index for index, item in enumerate(diagnostic_requests) if item.get("method") == "public/get_order_book"),
        None,
    )
    if book_index is not None and diagnostic is not None:
        diagnostic_requests[book_index]["order_book_freshness_diagnostic"] = diagnostic
    all_requests = list(diagnostic_requests)
    total_requests = len(client.requests)
    total_response_bytes = client.total_body_bytes
    if cycle_client is not None:
        all_requests.extend(_request_payload(item) for item in cycle_client.requests)
        total_requests = cycle_client.prior_request_count + len(cycle_client.requests)
        total_response_bytes = cycle_client.total_body_bytes
    if cycle_result is not None:
        cycle_usage = cycle_result.get("resource_usage", {})
        if type(cycle_usage) is dict:
            total_requests = int(cycle_usage.get("request_count", total_requests))
            total_response_bytes = int(cycle_usage.get("response_body_bytes", total_response_bytes))
        all_requests = cycle_result.get("market_snapshot", {}).get("request_receipts", all_requests)
    if disposition.startswith("BLOCKED_") or disposition.startswith("STOPPED_"):
        stop_payload: dict[str, object] = {
            "mission_id": MISSION_ID,
            "outcome": "STOPPED",
            "reason_code": stop_reason_code,
            "error": stop_error,
            "requests": all_requests,
            "request_count": total_requests,
            "response_body_bytes": total_response_bytes,
            "no_retry": all(item.get("retry_count") == 0 for item in all_requests),
            "no_redirect": all(item.get("redirect_followed") is False for item in all_requests),
            "paper_decision_recorded": bool(cycle_result and cycle_result.get("decision")),
            "book_freshness_diagnostic": diagnostic,
            "conditional_cycle_book_freshness_diagnostic": cycle_failure_diagnostic,
            "private_api_calls": 0,
            "exchange_order_attempts": 0,
            "paid_spend_usd": "0",
        }
        _write_envelope(root / "stop-receipt.json", stop_payload)
    reservation_after = _sha256_file(MISSION_003_RESERVATION)
    closeout = {
        "mission_id": MISSION_ID,
        "authorization_expires_at_utc": AUTHORIZATION_EXPIRES_AT_UTC.isoformat().replace("+00:00", "Z"),
        "completed_at_utc": datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "disposition": disposition,
        "root_cause": root_cause,
        "mission_006_historical_timestamp_root_cause": "UNKNOWN_NOT_RECOVERABLE_FROM_HASH_ONLY_RECEIPT",
        "mission_006_instrument": frozen,
        "freshness_diagnostic": diagnostic,
        "conditional_cycle_book_freshness_diagnostic": cycle_failure_diagnostic,
        "paper_cycle_disposition": paper_cycle_disposition,
        "paper_cycle_result": cycle_result,
        "request_count": total_requests,
        "response_body_bytes": total_response_bytes,
        "request_limits": {
            "max_requests": MAX_PUBLIC_RPC_REQUESTS,
            "max_inventory_response_bytes": MAX_INVENTORY_BODY_BYTES,
            "max_total_response_body_bytes": MAX_TOTAL_BODY_BYTES,
            "requests_within_limit": total_requests <= MAX_PUBLIC_RPC_REQUESTS,
            "bytes_within_limit": total_response_bytes <= MAX_TOTAL_BODY_BYTES,
            "paid_spend_usd": "0",
        },
        "request_receipts": all_requests,
        "preflight_receipt": {"path": str(preflight_path), "payload_sha256": preflight_hash},
        "mission_003_unresolved_reservation": {
            "sha256_before": reservation_before,
            "sha256_after": reservation_after,
            "unchanged": reservation_before == reservation_after,
        },
        "prohibited_activity": {
            "private_api_calls": 0,
            "exchange_order_attempts": 0,
            "wallet_or_capital_use": False,
            "m033_oos_access": False,
            "git_delivery_or_deployment": False,
        },
        "limitations": [
            "The Mission 006 raw order-book response was not retained; its historical timestamp and exact stale/future predicate remain unknown.",
            "The new public observation is one REST snapshot and does not establish update continuity.",
            "Normal paper mode has no independent strategy signal and must remain NO_TRADE.",
            "No profitability, Alpha, exchange fill, or paper readiness is established.",
        ],
    }
    closeout_path, closeout_hash = _write_envelope(root / "mission-closeout.json", closeout)
    report_path = _write_report(root, closeout)
    manifest_path = _write_hash_manifest(root)
    closeout["closeout_receipt"] = {"path": str(closeout_path), "payload_sha256": closeout_hash}
    closeout["report_path"] = str(report_path)
    closeout["hash_manifest_path"] = str(manifest_path)
    return closeout


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--mission-006-output-dir", type=Path, default=MISSION_006_DIRECTORY
    )
    parser.add_argument(
        "--confirm-owner-authorized-mission-007",
        action="store_true",
        required=True,
        help="confirm the exact current owner grant; no public request occurs without this flag",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = run_mission_007(
        args.output_dir,
        owner_authorization_confirmed=args.confirm_owner_authorized_mission_007,
        mission_006_directory=args.mission_006_output_dir,
    )
    print(
        json.dumps(
            {
                "mission_id": MISSION_ID,
                "disposition": result["disposition"],
                "root_cause": result["root_cause"],
                "request_count": result["request_count"],
                "response_body_bytes": result["response_body_bytes"],
                "output_dir": str(args.output_dir.resolve()),
            },
            sort_keys=True,
        )
    )
    return 0 if result["disposition"] in {
        "FRESHNESS_DIAGNOSTIC_PASSED",
        "FRESHNESS_DIAGNOSTIC_AND_PUBLIC_PAPER_CYCLE_COMPLETED",
    } else 2


if __name__ == "__main__":
    raise SystemExit(main())
