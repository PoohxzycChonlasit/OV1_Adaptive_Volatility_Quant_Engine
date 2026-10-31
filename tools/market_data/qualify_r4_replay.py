"""One-shot preserved-source qualification for OV1-001 R4.

Run only under the external RSS/time/disk watchdog in
run_r4_qualification.ps1. This tool never opens a network connection.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

from ov1.execution.economics import (
    ExecutionEconomicsError,
    ExecutionFailureCode,
    LiquidityRole,
    OrderSide,
    estimate_option_trading_fee,
    load_public_standard_option_fee_schedule,
    marketable_cost_breakdown,
    resolve_option_quote,
    unknown_cost,
    walk_marketable_order,
)
from ov1.hedge.baseline import HedgeInstrumentKind, resolve_hedge_market
from ov1.market.data import NormalizedIndexPrice, NormalizedInstrument, canonical_json
from ov1.market.normalize import VerifiedReplaySession
from ov1.market.replay_spool import ReplaySpoolBuilder, _VerifiedReplaySource
from ov1.quant.forecasting.physical import estimate_physical_distribution
from ov1.quant.surface import (
    DiscountSource,
    ForwardSource,
    build_minimum_surface_slice,
    make_forward_discount_state,
)

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE = ROOT / "evidence/OV1-001/public_four_hour_rerun/" / "20260930T120436Z-adc7adb1b7"
DEFAULT_OUTPUT = ROOT / "evidence/OV1-001/R4_NONPROMOTABLE_DIAGNOSTIC"
TASK_ID = "OV1-001-R4_AUTHENTICATED_SPOOL_AND_RESOURCE_BOUNDED_REPLAY_QUALIFICATION_RESUME"
NEXT_TASK = "OV1-001-R5_SOURCE_BOUND_DERIVATIVE_DIAGNOSTIC_MATERIALIZATION_AND_R2_CLOSURE"
FROZEN_CUTOFFS = (167918, 335835, 503753, 671670)
RSS_HARD_CAP_BYTES = 603_979_776
TIME_BUDGET_SECONDS = 1_800
IO_BUDGET_BYTES = 64 * 1024**3


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    count = 0
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
            count += len(block)
    return digest.hexdigest(), count


def _source_hashes(source: Path) -> tuple[dict[str, str], int, int, int]:
    capture = json.loads((source / "capture-manifest.json").read_text(encoding="utf-8"))
    capture_receipt = json.loads(
        (ROOT / "evidence/OV1-001/OV1-001_FOUR_HOUR_CAPTURE_EVIDENCE_RECEIPT.json").read_text(
            encoding="utf-8"
        )
    )
    r2_receipt = json.loads(
        (ROOT / "evidence/OV1-001/OV1-001_R2_EVIDENCE_RECEIPT.json").read_text(encoding="utf-8")
    )
    expected_artifacts = capture_receipt["artifact_hashes"]
    expected_source = r2_receipt["preserved_source"]
    hashes: dict[str, str] = {}
    total = 0
    raw_bytes = 0
    total += (source / "capture-manifest.json").stat().st_size
    for artifact in capture["raw_artifacts"]:
        digest, size = _hash_file(source / artifact["file_name"])
        if digest != artifact["sha256"]:
            raise ValueError(f"source raw hash mismatch: {artifact['file_name']}")
        hashes[artifact["file_name"]] = digest
        raw_bytes += size
        total += size
    for name in (
        "capture-manifest.json",
        "session-manifest.json",
        "normalized.jsonl",
        "pilot-finalization.json",
        "resource-observation.jsonl",
    ):
        digest, size = _hash_file(source / name)
        hashes[name] = digest
        total += size
    if hashes["capture-manifest.json"] != expected_artifacts["capture_manifest_file"]:
        raise ValueError("capture manifest no longer matches the committed capture receipt")
    if hashes["session-manifest.json"] != expected_artifacts["session_manifest_file"]:
        raise ValueError("session manifest no longer matches the committed capture receipt")
    if hashes["normalized.jsonl"] != expected_artifacts["normalized_artifact"]:
        raise ValueError("normalized artifact no longer matches the committed capture receipt")
    if hashes["pilot-finalization.json"] != expected_artifacts["pilot_finalization_file"]:
        raise ValueError("finalization receipt no longer matches the committed capture receipt")
    if hashes["resource-observation.jsonl"] != expected_artifacts["resource_observation_file"]:
        raise ValueError("resource observations no longer match the committed capture receipt")
    if len(capture["raw_artifacts"]) != expected_source["raw_chunk_count"]:
        raise ValueError("raw artifact count differs from the committed R2 receipt")
    if raw_bytes != expected_source["raw_bytes"]:
        raise ValueError("raw byte count differs from the committed R2 receipt")
    if (source / "normalized.jsonl").stat().st_size != expected_source["normalized_bytes"]:
        raise ValueError("normalized byte count differs from the committed R2 receipt")
    return hashes, total, raw_bytes, (source / "normalized.jsonl").stat().st_size


def _canonical_record_bytes(record: Any) -> bytes:
    return canonical_json(record.model_dump(mode="json", exclude_none=False)).encode("utf-8")


def _view_content_identity(view: Any) -> tuple[str, int]:
    digest = hashlib.sha256()
    count = 0
    for record in view.records:
        digest.update(_canonical_record_bytes(record))
        digest.update(b"\n")
        count += 1
    return digest.hexdigest(), count


def _diagnostics(replay: VerifiedReplaySession, view: Any) -> dict[str, Any]:
    records = view.records
    counts: Counter[str] = Counter()
    instruments: dict[str, NormalizedInstrument] = {}
    latest_index: Any = None
    for record in records:
        counts[record.payload.record_type] += 1
        if isinstance(record.payload, NormalizedInstrument):
            instruments[record.payload.instrument_id] = record.payload
        elif isinstance(record.payload, NormalizedIndexPrice):
            latest_index = record

    expiries = sorted(
        {
            item.expiration_time_utc
            for item in instruments.values()
            if item.product_kind == "option" and item.expiration_time_utc is not None
        }
    )
    q_slices: list[dict[str, Any]] = []
    for expiry in expiries:
        try:
            if latest_index is None:
                raise ValueError("NO_CAUSAL_INDEX_PRICE")
            state = make_forward_discount_state(
                replay,
                view,
                forward=float(latest_index.payload.price),
                discount_factor=1.0,
                expiry_utc=expiry,
                forward_source=ForwardSource.INDEX_SPOT_PROXY_ASSUMPTION,
                forward_evidence=(latest_index.record_id,),
                discount_source=DiscountSource.FLAT_DISCOUNT_ASSUMPTION,
                discount_evidence=("assumption:flat D=1",),
            )
            surface = build_minimum_surface_slice(replay, view, forward_discount=state)
            q_slices.append(
                {
                    "expiry_utc": expiry.isoformat(),
                    "result_type": type(surface).__name__,
                    "validity": surface.validity,
                    "usable_paired_strikes": len(surface.call_nodes),
                    "input_quotes": surface.input_quote_count,
                    "invalid_quotes": surface.invalid_quote_count,
                    "static_arbitrage": surface.static_arbitrage_status,
                    "support": surface.support_status,
                    "failure_codes": [item.value for item in surface.failure_codes],
                    "forward_source": state.forward_source.value,
                    "discount_source": state.discount_source.value,
                    "upper_support": "NOT_INVENTED; Q DISTRIBUTION NOT PROJECTED",
                }
            )
        except Exception as exc:
            q_slices.append(
                {
                    "expiry_utc": expiry.isoformat(),
                    "result_type": type(exc).__name__,
                    "failure": str(exc),
                }
            )

    pstar = estimate_physical_distribution(replay, view, horizon_seconds=3600)
    pstar_pairs = [
        {
            "start_sequence": pair.start_raw_record_sequence,
            "end_sequence": pair.end_raw_record_sequence,
            "start_record_id": pair.start_record_id,
            "end_record_id": pair.end_record_id,
            "continuity_id": pair.continuity_id,
            "connection_id": pair.connection_id,
            "elapsed_seconds": (pair.end_available_utc - pair.start_available_utc).total_seconds(),
        }
        for pair in pstar.return_pairs
    ]

    fee_schedule = load_public_standard_option_fee_schedule(
        ROOT / "configs/market_truth/deribit_btc_usdc.yaml"
    )
    option_results: list[dict[str, Any]] = []
    for instrument_id, metadata in sorted(instruments.items()):
        if metadata.product_kind != "option":
            continue
        row: dict[str, Any] = {"instrument_id": instrument_id}
        try:
            quote = resolve_option_quote(replay, view, instrument_id)
            quantity = (
                metadata.min_trade_amount
                if metadata.min_trade_amount is not None
                else Decimal("0.01")
            )
            buy = walk_marketable_order(quote, OrderSide.BUY, quantity)
            fee = estimate_option_trading_fee(
                fee_schedule,
                as_of_utc=quote.cutoff_utc,
                side=OrderSide.BUY,
                role=LiquidityRole.TAKER,
                quantity_btc=buy.filled_quantity_btc,
                execution_price=buy.vwap_usdc_per_btc or buy.touch_price_usdc_per_btc,
                underlying_index_price=quote.index_price,
                index_record_id=quote.index_record_id,
                fill=buy,
            )
            costs = marketable_cost_breakdown(
                quote,
                buy,
                fee,
                delivery_fee=unknown_cost(
                    "OWNER_DELIVERY_FEE_AND_DAILY_SCOPE_UNRESOLVED",
                    ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED,
                    provenance=fee_schedule.schedule_id,
                ),
                hedge_selected=False,
            )
            row.update(
                {
                    "result_type": type(quote).__name__,
                    "quote_record_id": quote.source_record_id,
                    "quote_sequence": quote.source_sequence,
                    "quantity_btc": str(quantity),
                    "minimum_btc": str(metadata.min_trade_amount),
                    "book_walk_state": buy.state.value,
                    "book_walk_classification": "DISPLAYED_BOOK_SIMULATION",
                    "public_fee_scenario_usdc": (
                        str(fee.scenario_component.amount_usdc)
                        if fee.scenario_component.amount_usdc is not None
                        else None
                    ),
                    "cost_state": "EXECUTION_ECONOMICS_INCOMPLETE",
                    "missing_components": list(costs.missing_components),
                    "owner_fee_tier": "UNKNOWN",
                }
            )
        except ExecutionEconomicsError as exc:
            row.update({"result_type": type(exc).__name__, "failure_code": exc.code.value})
        except Exception as exc:
            row.update({"result_type": type(exc).__name__, "failure": str(exc)})
        option_results.append(row)

    hedge = resolve_hedge_market(replay, view, instrument_kind=HedgeInstrumentKind.PERPETUAL)
    return {
        "q": {
            "result_type": "MINIMUM_SURFACE_SLICE_PER_EXPIRY",
            "slices": q_slices,
            "counts_by_type": dict(sorted(counts.items())),
        },
        "p_star": {
            "result_type": type(pstar).__name__,
            "validity": pstar.validity,
            "failure_codes": [item.value for item in pstar.failure_codes],
            "aligned_return_count": pstar.aligned_return_count,
            "pairs": pstar_pairs,
            "minimum_claim": (
                "P_STAR_CODE_MINIMUM_DEMONSTRATED_DIAGNOSTICALLY"
                if len(pstar_pairs) >= 3
                else "BELOW_CODE_MINIMUM"
            ),
        },
        "execution_000f": {
            "result_type": "REPLAY_BOUND_PUBLIC_EXECUTION_DIAGNOSTIC",
            "perpetual": {
                "availability": hedge.availability.value,
                "instrument_id": hedge.instrument_id,
                "source_record_id": hedge.source_record_id,
                "source_sequence": hedge.source_sequence,
                "funding": str(hedge.current_funding_8h)
                if hedge.current_funding_8h is not None
                else None,
                "basis_usdc_per_btc": str(hedge.observed_basis_usdc_per_btc)
                if hedge.observed_basis_usdc_per_btc is not None
                else None,
            },
            "options": option_results,
            "fee_scope": "PUBLIC_STANDARD_SCENARIO_ONLY; OWNER_ACCOUNT_TIER_UNKNOWN",
            "orders_sent": False,
        },
    }


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    payload = (json.dumps(value, indent=2, sort_keys=True, default=str) + "\n").encode("utf-8")
    with temporary.open("wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def run(source: Path, output: Path) -> dict[str, Any]:
    started = time.monotonic()
    cpu_started = time.process_time()
    source = source.resolve(strict=True)
    output.mkdir(parents=True, exist_ok=True)
    final_path = output / "OV1-001_R4_EVIDENCE_RECEIPT.json"
    progress_path = output / "r4-progress.json"
    progress: dict[str, Any] = {
        "task_id": TASK_ID,
        "stage": "SOURCE_HASHES_BEFORE",
        "started_at_utc": datetime.now().astimezone().isoformat(),
        "source": str(source),
        "frozen_cutoffs": list(FROZEN_CUTOFFS),
    }
    _atomic_json(progress_path, progress)

    before_hashes, before_read_bytes, raw_bytes, normalized_bytes = _source_hashes(source)
    progress.update(
        {
            "stage": "SOURCE_HASHES_VERIFIED",
            "source_hashes_before": before_hashes,
            "source_hash_read_bytes": before_read_bytes,
            "raw_source_bytes": raw_bytes,
            "normalized_source_bytes": normalized_bytes,
        }
    )
    _atomic_json(progress_path, progress)

    input_build_reads = (
        2 * raw_bytes
        + normalized_bytes
        + 5 * (source / "capture-manifest.json").stat().st_size
        + 2 * (source / "session-manifest.json").stat().st_size
    )
    expected_spool_bytes = raw_bytes + normalized_bytes + 128 * 1024**2
    future_source_hash_bytes = before_read_bytes
    authenticated_read_budget = (
        IO_BUDGET_BYTES
        - before_read_bytes
        - input_build_reads
        - expected_spool_bytes
        - future_source_hash_bytes
    )
    if authenticated_read_budget <= 0:
        raise RuntimeError("R4 projected source/spool reads exceed the 64 GiB guard")

    spool_sources: list[_VerifiedReplaySource] = []
    authenticated_read_bytes = 0
    original_publish = ReplaySpoolBuilder.publish
    original_read = _VerifiedReplaySource._read_authenticated

    def capture_publish(builder: ReplaySpoolBuilder, **kwargs: Any) -> _VerifiedReplaySource:
        source_object = original_publish(builder, **kwargs)
        spool_sources.append(source_object)
        return source_object

    def count_authenticated_read(
        verified_source: _VerifiedReplaySource,
        name: str,
        size: int,
        expected_sha256: str,
    ) -> bytes:
        nonlocal authenticated_read_bytes
        data = original_read(verified_source, name, size, expected_sha256)
        authenticated_read_bytes += len(data)
        if authenticated_read_bytes > authenticated_read_budget:
            raise RuntimeError("R4 cumulative logical read guard exceeded 64 GiB")
        return data

    publish_patch = patch.object(ReplaySpoolBuilder, "publish", capture_publish)
    read_patch = patch.object(
        _VerifiedReplaySource, "_read_authenticated", count_authenticated_read
    )
    publish_patch.start()
    read_patch.start()
    try:
        progress["stage"] = "SPOOL_BUILD_AND_SOURCE_VERIFICATION"
        _atomic_json(progress_path, progress)
        phase_started = time.monotonic()
        replay_one = VerifiedReplaySession.from_directory(source)
        source_object = spool_sources[0]
        progress["spool_build_seconds"] = round(time.monotonic() - phase_started, 3)
        progress["source_identity"] = replay_one.verified_source_identity
        progress["capture_session_id"] = replay_one.capture_session_id
        progress["stage"] = "TRAVERSAL_1"
        _atomic_json(progress_path, progress)

        traversal_results: list[dict[str, Any]] = []
        retained_views: list[tuple[VerifiedReplaySession, Any, str, str, int]] = []

        def traverse(index: int, replay: VerifiedReplaySession) -> None:
            signature = hashlib.sha256()
            raw_count = 0
            normalized_count = 0
            cutoff_index = 0
            views: dict[str, Any] = {}
            view_results: dict[str, Any] = {}
            diagnostics: dict[str, Any] = {}
            while True:
                step = replay.step()
                if step is None:
                    break
                raw_count += 1
                signature.update(canonical_json(step.raw_record).encode("utf-8"))
                signature.update(b"\n")
                for record in step.normalized_records:
                    normalized_count += 1
                    signature.update(_canonical_record_bytes(record))
                    signature.update(b"\n")
                if (
                    cutoff_index < len(FROZEN_CUTOFFS)
                    and replay.current_arrival_sequence == FROZEN_CUTOFFS[cutoff_index]
                ):
                    cutoff = FROZEN_CUTOFFS[cutoff_index]
                    digest_started = time.monotonic()
                    view = replay.authoritative_view()
                    digest_seconds = time.monotonic() - digest_started
                    if digest_seconds > 300:
                        raise RuntimeError(f"cutoff {cutoff} prefix digest exceeded 300 seconds")
                    content_hash, content_count = _view_content_identity(view)
                    if view.arrival_sequence != cutoff or len(view.records) != content_count:
                        raise RuntimeError(f"cutoff {cutoff} view binding/count mismatch")
                    view_key = str(cutoff)
                    views[view_key] = view
                    retained_views.append((replay, view, view_key, content_hash, content_count))
                    view_results[view_key] = {
                        "arrival_sequence": view.arrival_sequence,
                        "normalized_count": content_count,
                        "prefix_sha256": view.prefix_sha256,
                        "content_sha256": content_hash,
                        "digest_seconds": round(digest_seconds, 3),
                    }
                    diagnostics[view_key] = _diagnostics(replay, view)
                    cutoff_index += 1
                    progress["latest_cutoff_completed"] = {
                        "traversal": index,
                        "arrival_sequence": cutoff,
                        "normalized_count": content_count,
                        "prefix_sha256": view.prefix_sha256,
                    }
                    progress["stage"] = f"TRAVERSAL_{index}_CUTOFF_{cutoff}"
                    _atomic_json(progress_path, progress)
            if cutoff_index != len(FROZEN_CUTOFFS):
                raise RuntimeError("traversal did not reach all frozen raw cutoffs")

            stable_views: dict[str, dict[str, Any]] = {}
            for view_key, view in views.items():
                stable_hash, stable_count = _view_content_identity(view)
                initial = view_results[view_key]
                if (
                    stable_hash != initial["content_sha256"]
                    or stable_count != initial["normalized_count"]
                ):
                    raise RuntimeError(f"old view changed after replay advancement: {view_key}")
                stable_views[view_key] = {
                    "content_sha256": stable_hash,
                    "normalized_count": stable_count,
                    "prefix_sha256": view.prefix_sha256,
                }
            traversal_results.append(
                {
                    "traversal": index,
                    "issuer_identity": id(replay),
                    "source_identity": replay.verified_source_identity,
                    "raw_steps": raw_count,
                    "normalized_emissions": normalized_count,
                    "emission_sha256": signature.hexdigest(),
                    "final_sequence": replay.current_arrival_sequence,
                    "views": view_results,
                    "old_view_reread_after_advance": stable_views,
                    "diagnostics": diagnostics,
                }
            )

        traverse(1, replay_one)
        progress["stage"] = "TRAVERSAL_2"
        _atomic_json(progress_path, progress)
        replay_two = VerifiedReplaySession.from_directory(source)
        traverse(2, replay_two)

        first, second = traversal_results
        if first["source_identity"] != second["source_identity"]:
            raise RuntimeError("independent traversal source identities differ")
        if first["emission_sha256"] != second["emission_sha256"]:
            raise RuntimeError("independent traversal emission signatures differ")
        view_authority_fields = (
            "arrival_sequence",
            "normalized_count",
            "prefix_sha256",
            "content_sha256",
        )
        first_view_bindings = {
            cutoff: {key: view[key] for key in view_authority_fields}
            for cutoff, view in first["views"].items()
        }
        second_view_bindings = {
            cutoff: {key: view[key] for key in view_authority_fields}
            for cutoff, view in second["views"].items()
        }
        if first_view_bindings != second_view_bindings:
            raise RuntimeError("independent traversal frozen views differ")
        if first["old_view_reread_after_advance"] != second["old_view_reread_after_advance"]:
            raise RuntimeError("old-view reread results differ between traversals")

        spool_root = source.parent / ".ov1-replay-spools"
        spool_path = source_object.root
        spool_manifest = json.loads((spool_path / "spool-manifest.json").read_text())
        spool_files: dict[str, dict[str, Any]] = {}
        spool_bytes = 0
        spool_audit_read_bytes = 0
        for item in spool_path.iterdir():
            digest, size = _hash_file(item)
            spool_files[item.name] = {"sha256": digest, "bytes": size}
            spool_bytes += size
            spool_audit_read_bytes += size
        expected_spool_names = {
            item["name"]
            for key in (
                "raw_blocks",
                "normalized_blocks",
                "raw_index_pages",
                "normalized_index_pages",
            )
            for item in spool_manifest[key]
        } | {"spool-manifest.json"}
        if set(spool_files) != expected_spool_names:
            raise RuntimeError("published spool contains missing or unexpected files")
        for key in ("raw_blocks", "normalized_blocks", "raw_index_pages", "normalized_index_pages"):
            for item in spool_manifest[key]:
                if spool_files[item["name"]]["sha256"] != item["sha256"]:
                    raise RuntimeError(f"spool artifact hash differs from manifest: {item['name']}")
        if hashlib.sha256((spool_path / "spool-manifest.json").read_bytes()).hexdigest() != (
            source_object.manifest_sha256
        ):
            raise RuntimeError("published spool manifest hash differs from trusted capability")
        spool_audit_read_bytes += (spool_path / "spool-manifest.json").stat().st_size

        progress["stage"] = "SOURCE_HASHES_AFTER"
        _atomic_json(progress_path, progress)
        after_hashes, after_read_bytes, raw_bytes_after, normalized_bytes_after = _source_hashes(
            source
        )
        if before_hashes != after_hashes or raw_bytes != raw_bytes_after:
            raise RuntimeError("preserved raw or authority source changed during qualification")
        if normalized_bytes != normalized_bytes_after:
            raise RuntimeError("preserved normalized source changed during qualification")

        logical_read_bytes = (
            before_read_bytes
            + input_build_reads
            + authenticated_read_bytes
            + spool_audit_read_bytes
            + after_read_bytes
        )
        if logical_read_bytes > IO_BUDGET_BYTES:
            raise RuntimeError("R4 cumulative logical read guard exceeded 64 GiB")
        if spool_sources[0] is not source_object:
            raise RuntimeError("spool source capability identity changed")

        result = {
            "task_id": TASK_ID,
            "result": "PASS",
            "repository": {
                "starting_head": "ed39bebc5059edbaf35c0f1cbce5a692d576f812",
                "branch": "task/ov1-001-historical-live-readonly-feasibility",
                "main": "9daab97bfa9952436a649cceec78319cba2cb8bb",
                "source_directory": str(source),
            },
            "preserved_source": {
                "source_hashes_before": before_hashes,
                "source_hashes_after": after_hashes,
                "raw_bytes": raw_bytes,
                "normalized_bytes": normalized_bytes,
                "raw_chunk_count": len(spool_manifest["raw_artifact_ranges"]),
            },
            "spool": {
                "format": spool_manifest["format"],
                "directory": str(spool_path),
                "manifest_sha256": source_object.manifest_sha256,
                "files": spool_files,
                "total_bytes": spool_bytes,
                "raw_record_count": spool_manifest["raw_record_count"],
                "normalized_record_count": spool_manifest["normalized_record_count"],
                "block_target_bytes": spool_manifest["block_target_bytes"],
                "index_page_entries": spool_manifest["index_page_entries"],
                "authenticated_read_bytes": authenticated_read_bytes,
                "source_build_seconds": progress["spool_build_seconds"],
                "staging_state": "PUBLISHED_AFTER_COMPLETE_SOURCE_VERIFICATION",
                "root": str(spool_root),
            },
            "qualification": {
                "cutoffs": list(FROZEN_CUTOFFS),
                "traversals": traversal_results,
                "source_identity_equal": first["source_identity"] == second["source_identity"],
                "emissions_deterministic": first["emission_sha256"] == second["emission_sha256"],
                "views_deterministic": first_view_bindings == second_view_bindings,
                "old_views_stable_after_advance": True,
                "logical_read_bytes": logical_read_bytes,
                "logical_read_budget_bytes": IO_BUDGET_BYTES,
                "logical_read_budget_pass": logical_read_bytes <= IO_BUDGET_BYTES,
                "elapsed_seconds": round(time.monotonic() - started, 3),
                "cpu_seconds": round(time.process_time() - cpu_started, 3),
                "rss_hard_cap_bytes": RSS_HARD_CAP_BYTES,
                "process_tree_rss_measured_externally": True,
                "synthetic_envelope": "NOT_RUN; no near-limit synthetic workload required",
            },
            "safety": {
                "network": False,
                "public_capture": False,
                "credentials_or_private_api": False,
                "account_or_order_activity": False,
                "promotion": False,
                "source_disposition": "NON_PROMOTABLE_DIAGNOSTIC_ONLY",
                "four_hour_rerun_ready": False,
                "owner_capture_authorization_present": False,
                "launch_permitted": False,
            },
            "next_critical_path_task": NEXT_TASK,
        }
        _atomic_json(final_path, result)
        progress["stage"] = "COMPLETE"
        progress["result"] = "PASS"
        _atomic_json(progress_path, progress)
        return result
    except Exception as exc:
        failure = {
            "task_id": TASK_ID,
            "result": "FAIL",
            "stage": progress.get("stage"),
            "failure": f"{type(exc).__name__}: {exc}",
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "authenticated_read_bytes": authenticated_read_bytes,
            "source_hashes_before": progress.get("source_hashes_before"),
            "spool_directory": str(spool_sources[0].root) if spool_sources else None,
            "safety": {
                "network": False,
                "public_capture": False,
                "promotion": False,
                "four_hour_rerun_ready": False,
                "owner_capture_authorization_present": False,
                "launch_permitted": False,
            },
        }
        _atomic_json(final_path, failure)
        progress.update({"stage": "FAILED", "failure": failure["failure"]})
        _atomic_json(progress_path, progress)
        raise
    finally:
        publish_patch.stop()
        read_patch.stop()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    result = run(args.source, args.output)
    print(json.dumps(result, sort_keys=True, default=str), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
