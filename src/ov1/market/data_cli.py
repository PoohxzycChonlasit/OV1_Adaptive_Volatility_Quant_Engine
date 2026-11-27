from __future__ import annotations

import json
import signal
import sys
from argparse import Namespace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from ov1.market.data import require_utc
from ov1.market.deribit.public_capture import MAX_CAPTURE_SECONDS, capture_public_session_sync
from ov1.market.normalize import (
    VerifiedReplaySession,
    normalize_session,
    verify_normalized_session,
)
from ov1.market.storage import load_session_manifest, verify_raw_session


def _print(value: Any) -> None:
    print(
        json.dumps(
            value,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
            default=_json_default,
        )
    )


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() != UTC.utcoffset(value):
            raise TypeError("only UTC datetime values can be written by the data CLI")
        return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise TypeError("nonfinite Decimal is not valid CLI output")
        return format(value, "f")
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"unsupported data CLI output type: {type(value).__name__}")


def _manifest_summary(path: Path) -> dict[str, Any]:
    manifest = load_session_manifest(path)
    normalized = verify_normalized_session(path) if manifest.normalized_artifact_id else ()
    return {
        "capture_session_id": manifest.capture_session_id,
        "sealed": manifest.sealed,
        "manifest_sha256": manifest.manifest_sha256,
        "raw_artifacts": [
            {
                "artifact_id": item.artifact_id,
                "sha256": item.sha256,
                "record_count": item.record_count,
            }
            for item in manifest.raw_artifacts
        ],
        "record_count": manifest.record_count,
        "market_message_count": manifest.market_message_count,
        "lifecycle_event_count": manifest.lifecycle_event_count,
        "normalized_record_count": manifest.normalized_record_count,
        "normalized_counts_by_type": manifest.normalized_counts_by_type,
        "instrument_ids": manifest.instrument_ids,
        "source_methods": manifest.source_methods,
        "source_channels": manifest.source_channels,
        "time_bounds": manifest.time_bounds,
        "gap_count": manifest.gap_count,
        "unknown_gap_count": manifest.unknown_gap_count,
        "disconnect_count": manifest.disconnect_count,
        "reconnect_count": manifest.reconnect_count,
        "normalized_records_verified": len(normalized),
    }


def run_data_command(args: Namespace) -> int:
    if args.data_cmd == "recorder-eth":
        from threading import Event

        from ov1.market.deribit.public_capture import (
            capture_public_eth_usdc_recorder_session_sync,
        )

        try:
            approved_at = datetime.fromisoformat(
                args.approved_at_utc.replace("Z", "+00:00")
            )
            expires_at = datetime.fromisoformat(
                args.authorization_expires_at_utc.replace("Z", "+00:00")
            )
            stop_event = Event()
            previous_sigint = signal.getsignal(signal.SIGINT)

            def request_safe_stop(_signum: int, _frame: object) -> None:
                stop_event.set()

            signal.signal(signal.SIGINT, request_safe_stop)
            try:
                outcome = capture_public_eth_usdc_recorder_session_sync(
                    output_root=Path(args.output_dir),
                    duration_seconds=args.duration_seconds,
                    approved_at_utc=approved_at,
                    authorization_expires_at_utc=expires_at,
                    stop_event=stop_event,
                )
            finally:
                signal.signal(signal.SIGINT, previous_sigint)
        except (OSError, ValueError, TypeError) as exc:
            _print(
                {
                    "result": "DATA_RECORDER_PILOT_FAIL",
                    "error": f"{type(exc).__name__}: {str(exc)[:256]}",
                    "public_network_started": False,
                }
            )
            return 3
        _print(
            {
                "result": outcome.status,
                "session_id": outcome.session_id,
                "session_directory": str(outcome.session_directory.resolve()),
                "sha256_manifest": outcome.manifest_sha256,
                "elapsed_seconds": round(outcome.elapsed_seconds, 3),
                "public_rest_request_attempts": outcome.public_request_attempts,
                "websocket_connections_opened": outcome.websocket_connections,
                "websocket_reconnect_attempts": outcome.reconnect_attempts,
                "raw_archive_bytes": outcome.raw_archive_bytes,
                "stop_reason": outcome.stop_reason,
                "selected_instruments": outcome.selected_instruments,
                "error": outcome.error,
                "authenticated": False,
                "strategy_evaluations": 0,
                "paper_orders": 0,
                "exchange_orders": 0,
                "fills": 0,
                "live_trading_enabled": False,
            }
        )
        return 0 if outcome.status == "DATA_RECORDER_PILOT_PASS" else 3
    if args.data_cmd == "prepare-prospective":
        from ov1.market.deribit.prospective_capture import prepare_diagnostic_profile

        try:
            receipt = prepare_diagnostic_profile(Path(args.output_dir))
        except (OSError, ValueError, TypeError) as exc:
            _print(
                {
                    "result": "NO_GO_TECHNICAL_PREFLIGHT",
                    "error": f"{type(exc).__name__}: {str(exc)[:256]}",
                    "market_requests_started": "UNKNOWN",
                    "retry_allowed": False,
                }
            )
            return 3
        _print(receipt)
        return 0 if receipt.get("classification") == "PREPARED_WAITING_OWNER_TRIGGER" else 3
    if args.data_cmd == "capture-prospective":
        from threading import Event

        from ov1.market.deribit.prospective_capture import (
            DIAGNOSTIC_SESSION_OUTPUT_DIR,
            METADATA_PREFLIGHT_OUTPUT_DIR,
            capture_prepared_profile_once_sync,
            load_prepared_profile,
            owner_start_window_state,
            reserve_one_session_output,
        )

        try:
            profile_path = Path(args.profile)
            if profile_path.resolve(strict=False) != (
                METADATA_PREFLIGHT_OUTPUT_DIR / "profile.json"
            ).resolve(strict=False):
                raise ValueError("capture must use the mission-fixed prepared profile")
            if Path(args.output_dir).resolve(strict=False) != (
                DIAGNOSTIC_SESSION_OUTPUT_DIR.resolve(strict=False)
            ):
                raise ValueError("capture must use its mission-fixed one-use output directory")
            profile = load_prepared_profile(profile_path)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            _print(
                {
                    "result": "CAPTURE_BLOCKED_PROFILE_INTEGRITY",
                    "error": f"{type(exc).__name__}: {str(exc)[:256]}",
                    "session_started": False,
                }
            )
            return 3
        start_state = owner_start_window_state(datetime.now(UTC))
        if start_state != "START_WINDOW_OPEN":
            _print({"result": start_state, "session_started": False})
            return 3
        if not sys.stdin.isatty():
            _print(
                {
                    "result": "OWNER_MANUAL_TERMINAL_REQUIRED",
                    "session_started": False,
                }
            )
            return 3
        try:
            confirmation = input("Type START OV1 DIAGNOSTIC SESSION 001 to start: ")
        except (EOFError, KeyboardInterrupt):
            _print({"result": "OWNER_START_CANCELLED", "session_started": False})
            return 3
        start_observed = datetime.now(UTC)
        start_state = owner_start_window_state(start_observed)
        if start_state != "START_WINDOW_OPEN":
            _print({"result": start_state, "session_started": False})
            return 3
        stop_event = Event()
        previous_sigint = signal.getsignal(signal.SIGINT)
        try:
            reserve_one_session_output(
                Path(args.output_dir),
                owner_confirmation=confirmation,
                start_observed_at_utc=start_observed,
            )
        except (OSError, ValueError) as exc:
            _print(
                {
                    "result": "CAPTURE_BLOCKED_SINGLE_USE_RESERVATION",
                    "error": f"{type(exc).__name__}: {str(exc)[:256]}",
                    "session_started": False,
                }
            )
            return 3

        def request_safe_stop(_signum: int, _frame: object) -> None:
            stop_event.set()

        signal.signal(signal.SIGINT, request_safe_stop)
        try:
            prospective_outcome = capture_prepared_profile_once_sync(
                output_root=Path(args.output_dir), profile=profile, stop_event=stop_event
            )
        except Exception as exc:
            _print(
                {
                    "result": "DIAGNOSTIC_CAPTURE_FAILED",
                    "error": f"{type(exc).__name__}: {str(exc)[:256]}",
                    "session_started": True,
                    "retry_allowed": False,
                }
            )
            return 3
        finally:
            signal.signal(signal.SIGINT, previous_sigint)
        _print(
            {
                "result": prospective_outcome.status,
                "capture_session_id": prospective_outcome.session_id,
                "session_directory": str(prospective_outcome.session_directory.resolve()),
                "manifest_sha256": prospective_outcome.manifest_sha256,
                "normalized_record_count": prospective_outcome.normalized_record_count,
                "elapsed_seconds": round(prospective_outcome.elapsed_seconds, 3),
                "finalization_state": prospective_outcome.finalization_state,
                "error": prospective_outcome.error,
                "owner_started_manually": True,
                "authenticated": False,
                "orders_placed": False,
                "live_trading_enabled": False,
                "retry_allowed": False,
            }
        )
        return 0 if prospective_outcome.status == "RAW_CAPTURE_SEALED_NORMALIZED" else 3
    if args.data_cmd == "pilot-owner":
        from ov1.config.paths import default_owner_run_root
        from ov1.market.process_lifetime import (
            inspect_and_print,
            launch_owner_pilot,
            stop_and_print,
        )

        if args.pilot_owner_cmd == "inspect":
            return inspect_and_print(Path(args.run_dir))
        if args.pilot_owner_cmd == "stop":
            return stop_and_print(Path(args.run_dir))
        try:
            result = launch_owner_pilot(
                authorization_path=Path(args.authorization_receipt),
                duration_seconds=args.duration_seconds,
                output_root=Path(args.output_dir),
                config_path=Path(args.config),
                run_root=Path(args.run_root) if args.run_root else default_owner_run_root(),
            )
        except (OSError, ValueError, TypeError) as exc:
            _print({"result": "LAUNCH_BLOCKED", "error": str(exc), "child_spawned": False})
            return 3
        _print(result)
        return 0
    if args.data_cmd == "capture":
        if not 1 <= args.duration_seconds <= MAX_CAPTURE_SECONDS:
            _print(
                {
                    "result": "FAIL",
                    "error": f"duration must be between 1 and {MAX_CAPTURE_SECONDS} seconds",
                }
            )
            return 2
        regular_capture_outcome = capture_public_session_sync(
            output_root=Path(args.output_dir),
            duration_seconds=args.duration_seconds,
        )
        _print(
            {
                "result": regular_capture_outcome.status,
                "capture_session_id": regular_capture_outcome.session_id,
                "session_directory": str(regular_capture_outcome.session_directory.resolve()),
                "manifest_sha256": regular_capture_outcome.manifest_sha256,
                "normalized_record_count": regular_capture_outcome.normalized_record_count,
                "elapsed_seconds": round(regular_capture_outcome.elapsed_seconds, 3),
                "error": regular_capture_outcome.error,
                "live_trading_enabled": False,
                "owner_live_authorized": False,
                "authenticated": False,
                "orders_placed": False,
            }
        )
        return 0 if regular_capture_outcome.status == "PASS" else 3
    if args.data_cmd == "pilot-config":
        from ov1.market.deribit.ov1_001_pilot import load_pilot_config

        try:
            config, config_sha256 = load_pilot_config(Path(args.config))
        except (OSError, ValueError) as exc:
            _print({"result": "FAIL", "error": str(exc)})
            return 2
        _print(
            {
                "result": "PASS",
                "configuration_sha256": config_sha256,
                "configuration": config.model_dump(mode="json"),
                "four_hour_run_started": False,
            }
        )
        return 0
    if args.data_cmd == "pilot":
        from ov1.market.deribit.ov1_001_pilot import (
            PilotResourcePreflightBlocked,
            capture_public_pilot_session_sync,
        )
        from ov1.market.process_lifetime import validate_owner_pilot_child

        owner_run_dir = getattr(args, "owner_run_dir", None)
        if owner_run_dir is None:
            _print(
                {
                    "result": "OWNER_WRAPPER_REQUIRED",
                    "error": "public OV1-001 pilot capture must be launched by pilot-owner",
                    "four_hour_run_started": False,
                }
            )
            return 3
        try:
            validate_owner_pilot_child(
                Path(owner_run_dir),
                duration_seconds=args.duration_seconds,
                output_root=Path(args.output_dir),
                config_path=Path(args.config),
                session_id=getattr(args, "session_id", None),
            )
        except (OSError, ValueError, TypeError, KeyError) as exc:
            _print(
                {
                    "result": "OWNER_LAUNCH_VALIDATION_FAILED",
                    "error": str(exc),
                    "four_hour_run_started": False,
                }
            )
            return 3
        try:
            pilot_outcome = capture_public_pilot_session_sync(
                output_root=Path(args.output_dir),
                duration_seconds=args.duration_seconds,
                config_path=Path(args.config),
                **(
                    {"session_id": args.session_id}
                    if getattr(args, "session_id", None) is not None
                    else {}
                ),
            )
        except PilotResourcePreflightBlocked as exc:
            _print({"result": "RESOURCE_PREFLIGHT_BLOCKED", "error": str(exc)})
            return 3
        except Exception as exc:
            _print(
                {
                    "result": "PILOT_START_FAILED",
                    "error": f"{type(exc).__name__}: {str(exc)[:512]}",
                    "four_hour_run_started": False,
                }
            )
            return 2
        _print(
            {
                "result": pilot_outcome.status,
                "capture_session_id": pilot_outcome.session_id,
                "session_directory": str(pilot_outcome.session_directory.resolve()),
                "manifest_sha256": pilot_outcome.manifest_sha256,
                "completion_state": pilot_outcome.completion_state,
                "stop_reason": pilot_outcome.stop_reason,
                "finalization_state": pilot_outcome.finalization_state,
                "finalization_report": str(pilot_outcome.finalization_report_path.resolve()),
                "normalized_record_count": pilot_outcome.normalized_record_count,
                "elapsed_seconds": round(pilot_outcome.elapsed_seconds, 3),
                "selection": pilot_outcome.selection.to_dict() if pilot_outcome.selection else None,
                "channel_count": pilot_outcome.channel_count,
                "error": pilot_outcome.error,
                "private_api_allowed": False,
                "authenticated": False,
                "orders_enabled": False,
                "paper_execution_enabled": False,
                "live_trading_enabled": False,
                "owner_live_authorized": False,
            }
        )
        if pilot_outcome.status == "PASS":
            return 0
        if pilot_outcome.status in {"FINALIZATION_FAILED", "UNSEALABLE"}:
            return 4
        return 3
    if args.data_cmd == "pilot-validate":
        from ov1.market.deribit.ov1_001_pilot import validate_pilot_session

        try:
            summary = validate_pilot_session(Path(args.session_dir), smoke_only=args.smoke)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            _print({"result": "FAIL", "error": str(exc)})
            return 3
        _print(summary)
        return 0
    session_path = Path(args.session_dir)
    if args.data_cmd == "validate":
        raw = verify_raw_session(session_path)
        summary = _manifest_summary(session_path)
        _print({"result": "PASS", "raw_record_count": len(raw.records), **summary})
        return 0
    if args.data_cmd == "normalize":
        records = normalize_session(session_path)
        market_count = sum(record.payload.record_type != "capture_event" for record in records)
        _print(
            {
                "result": "PASS" if market_count else "PASS_NO_NORMALIZED_MARKET_RECORDS",
                "normalized_record_count": len(records),
                "normalized_counts_by_type": _count_types(records),
                "session": _manifest_summary(session_path),
            }
        )
        return 0
    if args.data_cmd == "replay":
        if (args.decision_time is None) != (args.max_arrival_sequence is None):
            _print(
                {
                    "result": "FAIL",
                    "error": (
                        "inspection metadata requires both --decision-time and "
                        "--max-arrival-sequence"
                    ),
                }
            )
            return 2
        decision_time = None
        if args.decision_time is not None:
            try:
                decision_time = require_utc(
                    datetime.fromisoformat(args.decision_time.replace("Z", "+00:00")),
                    "decision_time_utc metadata",
                )
            except ValueError as exc:
                _print({"result": "FAIL", "error": str(exc)})
                return 2
        replay = VerifiedReplaySession.from_directory(session_path)
        try:
            inspection = replay.inspect_through(args.max_arrival_sequence)
        except (TypeError, ValueError) as exc:
            _print({"result": "FAIL", "error": str(exc)})
            return 2
        inspection_records = inspection.records
        _print(
            {
                "result": "INSPECTION_ONLY",
                "authority": inspection.authority,
                "strategy_evidence": False,
                "promotion_evidence": False,
                "decision_time_utc_metadata": decision_time,
                "decision_time_used_as_filter": False,
                "operator_requested_maximum_arrival_sequence": args.max_arrival_sequence,
                "arrival_sequence_is_authoritative": False,
                "verified_source_identity": inspection.verified_source_identity,
                "capture_session_id": inspection.capture_session_id,
                "inspection_arrival_sequence": inspection.arrival_sequence,
                "record_count": len(inspection_records),
                "record_ids": [record.record_id for record in inspection_records],
                "session": _manifest_summary(session_path),
            }
        )
        return 0
    if args.data_cmd == "inspect":
        raw = verify_raw_session(session_path)
        _print(
            {
                "result": "PASS",
                "session_state": "SEALED_NORMALIZED"
                if (session_path / "session-manifest.json").exists()
                else "SEALED_RAW_ONLY",
                "raw_record_count": len(raw.records),
                **_manifest_summary(session_path),
            }
        )
        return 0
    _print({"result": "FAIL", "error": "unknown data command"})
    return 2


def _count_types(records: tuple[Any, ...]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for record in records:
        kind = record.payload.record_type
        counts[kind] = counts.get(kind, 0) + 1
    return dict(sorted(counts.items()))
