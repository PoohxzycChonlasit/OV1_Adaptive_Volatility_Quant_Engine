"""Bounded public JSON-RPC correlation probe and ETH_USDC paper evaluation.

No request is made without both mission-specific command-line confirmations.
The probe is a separate first request. The existing paper-cycle implementation
runs only after that probe has a complete, exactly correlated JSON-RPC response.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))
sys.path.insert(0, str(REPOSITORY_ROOT / "src"))

from ov1.execution.eth_usdc_options_paper import EthUsdcPaperSettings
from ov1.market.deribit.eth_usdc_options import (
    BoundedDeribitPublicRpc,
    MAX_INVENTORY_BODY_BYTES,
    MAX_PUBLIC_RPC_REQUESTS,
    MAX_TOTAL_BODY_BYTES,
    PublicRequestEvidence,
    parse_index_price,
)
from tools.ov1_eth_usdc_options_public_paper_cycle_004 import (
    MISSION_003_RESERVATION,
    MISSION_AUTHORIZATION_EXPIRIES_UTC,
    PUBLIC_CYCLE_006_MISSION_ID,
    RPC_REPAIR_MISSION_ID,
    SOURCE_FILES as PAPER_CYCLE_SOURCE_FILES,
    _request_payload,
    _sha256_file,
    run_public_cycle,
)

MISSION_ID = RPC_REPAIR_MISSION_ID
AUTHORIZATION_EXPIRES_AT_UTC = datetime(2026, 11, 5, 0, 0, tzinfo=UTC)
PROBE_PARAMS = {"index_name": "eth_usdc"}
MISSION_004_SUMMARY = Path(
    r"F:\quant\reports\OV1_ETH_USDC_OPTIONS_PUBLIC_PAPER_CYCLE_004_20261104T043914Z_CORRECTED\mission-summary.json"
)
SOURCE_FILES = tuple(
    dict.fromkeys(
        (
            *PAPER_CYCLE_SOURCE_FILES,
            Path(__file__).resolve(),
        )
    )
)


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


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


def _write_json(path: Path, payload: dict[str, object]) -> tuple[Path, str]:
    encoded = (json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    digest = _sha256(encoded)
    envelope = json.dumps(
        {"payload": payload, "payload_sha256": digest},
        sort_keys=True,
        indent=2,
        ensure_ascii=False,
    )
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(envelope)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    return path, digest


def _write_text(path: Path, content: str) -> Path:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    return path


def _request_dict(request: PublicRequestEvidence | None) -> dict[str, object] | None:
    return None if request is None else _request_payload(request)


def _outside_repository(path: Path) -> Path:
    target = path.expanduser().resolve()
    if target == REPOSITORY_ROOT or REPOSITORY_ROOT in target.parents:
        raise ValueError("mission evidence must be written outside the Git repository")
    if target.exists():
        raise FileExistsError("mission output path already exists; refusing to overwrite evidence")
    return target


def _repository_identity() -> dict[str, object]:
    return {
        "root": _git_read("rev-parse", "--show-toplevel"),
        "branch": _git_read("branch", "--show-current"),
        "head": _git_read("rev-parse", "HEAD"),
        "status_short": _git_read("status", "--short"),
        "worktrees_porcelain": _git_read("worktree", "list", "--porcelain"),
    }


def _code_hashes() -> dict[str, str]:
    return {
        str(path.relative_to(REPOSITORY_ROOT)): _sha256_file(path)
        for path in SOURCE_FILES
    }


def _probe_receipt(
    request: PublicRequestEvidence,
    index_price: str,
    *,
    mission_id: str = MISSION_ID,
) -> dict[str, object]:
    return {
        "mission_id": mission_id,
        "method": request.method,
        "http_method": request.http_method,
        "params": request.params,
        "params_sha256": request.params_sha256,
        "request_url": request.request_url,
        "request_id": request.request_id,
        "request_id_type": request.request_id_type,
        "response_id_json": request.response_id_json,
        "response_id_type": request.response_id_type,
        "jsonrpc": request.response_jsonrpc,
        "requested_at_utc": request.requested_at_utc,
        "received_at_utc": request.received_at_utc,
        "http_status": request.http_status,
        "request_body_bytes": request.request_body_bytes,
        "request_body_sha256": request.request_body_sha256,
        "response_body_bytes": request.body_bytes,
        "response_body_complete": request.complete,
        "response_body_sha256": request.body_sha256,
        "content_type": request.content_type,
        "content_encoding": request.content_encoding,
        "server_us_in": request.server_us_in,
        "server_us_out": request.server_us_out,
        "rpc_error_code": request.rpc_error_code,
        "rpc_error_message": request.rpc_error_message,
        "response_field_summary_json": request.response_summary_json,
        "rejection_reason": request.rejection_reason,
        "verified_index_name": "eth_usdc",
        "verified_index_price_usdc_per_eth": index_price,
        "redirect_followed": request.redirect_followed,
        "retry_count": request.retry_count,
        "error_code": request.error_code,
    }


def _integrity_manifest(root: Path) -> Path:
    entries = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.name != "SHA256SUMS.txt":
            entries.append(f"{_sha256_file(path)}  {path.relative_to(root).as_posix()}\n")
    return _write_text(root / "SHA256SUMS.txt", "".join(entries))


def run_rpc_probe_then_public_cycle(
    output_dir: Path,
    *,
    settings: EthUsdcPaperSettings,
    owner_authorization_confirmed: bool,
    explicit_probe_invocation: bool,
    mission_id: str = MISSION_ID,
    authorization_expires_at_utc: datetime = AUTHORIZATION_EXPIRES_AT_UTC,
    probe_client: BoundedDeribitPublicRpc | None = None,
    cycle_client_factory: Callable[[int, int], BoundedDeribitPublicRpc] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, object]:
    """Issue one correlated index POST, then the existing six-request paper cycle on success."""
    if mission_id not in {MISSION_ID, PUBLIC_CYCLE_006_MISSION_ID}:
        raise ValueError("mission ID is outside the authorized public paper-cycle scope")
    if authorization_expires_at_utc != MISSION_AUTHORIZATION_EXPIRIES_UTC[mission_id]:
        raise ValueError("authorization expiry must match the exact owner-approved mission expiry")
    if owner_authorization_confirmed is not True:
        raise ValueError("mission-specific owner authorization confirmation is required before a public request")
    if explicit_probe_invocation is not True:
        raise ValueError("explicit mission-specific correlation-probe invocation is required")
    now = datetime.now(UTC) if now_utc is None else now_utc
    if type(now) is not datetime or now.tzinfo is None or now.utcoffset() != UTC.utcoffset(now):
        raise ValueError("mission execution timestamp must be timezone-aware UTC")
    if now >= authorization_expires_at_utc:
        raise ValueError("mission authorization expired before the public probe")
    if settings.paper_live_enabled:
        raise ValueError("PAPER_LIVE_ENABLED must be false")
    if mission_id == PUBLIC_CYCLE_006_MISSION_ID and settings.probe_enabled:
        raise ValueError("mission 006 requires the engineering-probe environment gate to remain false")
    if settings.initial_cash_usdc != 100 or settings.max_risk_usdc != 5:
        raise ValueError("mission requires the existing 100 USDC NAV and 5 USDC risk cap")

    # This mission uses the normal NO_TRADE path and does not persist optional raw
    # payloads. Mandatory decision evidence remains independent of that option.
    cycle_settings = replace(settings, data_capture_enabled=False)
    target = _outside_repository(Path(output_dir))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir()

    repository_identity = _repository_identity()
    reservation_hash = _sha256_file(MISSION_003_RESERVATION) if MISSION_003_RESERVATION.is_file() else None
    prior_004_evidence = (
        {
            "path": str(MISSION_004_SUMMARY),
            "file_sha256": _sha256_file(MISSION_004_SUMMARY),
            "file_bytes": MISSION_004_SUMMARY.stat().st_size,
        }
        if mission_id == MISSION_ID and MISSION_004_SUMMARY.is_file()
        else {"status": "NOT_REOPENED_FOR_THIS_MISSION"}
    )
    preflight = {
        "mission_id": mission_id,
        "authorization": "OWNER_CONFIRMED_FOR_THIS_EXACT_MISSION",
        "authorization_expires_at_utc": authorization_expires_at_utc.isoformat().replace("+00:00", "Z"),
        "execution_started_at_utc": now.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "repository_identity": repository_identity,
        "mission_003_unresolved_reservation_sha256": reservation_hash,
        "mission_004_prior_diagnostic_report": prior_004_evidence,
        "source_code_sha256": _code_hashes(),
        "protocol_repair": "EXPLICIT_HTTP_POST_JSONRPC_TYPED_ID_CORRELATION",
        "probe": {"method": "public/get_index_price", "params": PROBE_PARAMS, "request_id_sequence": 1},
        "request_limits": {
            "max_public_requests": MAX_PUBLIC_RPC_REQUESTS,
            "max_inventory_response_body_bytes": MAX_INVENTORY_BODY_BYTES,
            "max_aggregate_response_body_bytes": MAX_TOTAL_BODY_BYTES,
            "max_timeout_seconds": 30,
            "configured_timeout_seconds": 10,
            "redirects": False,
            "automatic_retries": False,
            "paid_spend_usd": "0",
        },
        "product": "Deribit ETH_USDC Linear Options",
        "paper_nav_usdc": str(settings.initial_cash_usdc),
        "risk_cap_usdc": str(settings.max_risk_usdc),
        "normal_strategy_signal": False,
        "engineering_probe_fill_requested": False,
        "raw_capture_enabled": False,
        "private_api_calls": 0,
        "exchange_order_attempts": 0,
        "git_writes": False,
        "m033_oos_access": False,
    }
    preflight_path, preflight_hash = _write_json(target / "preflight.json", preflight)

    active_probe_client = probe_client or BoundedDeribitPublicRpc(
        timeout_seconds=10,
        capture_raw=False,
        authorization_expires_at_utc=authorization_expires_at_utc,
    )
    if active_probe_client.prior_request_count != 0 or active_probe_client.total_body_bytes != 0 or active_probe_client.requests:
        raise ValueError("the one-shot probe client must have no prior request or byte usage")

    probe_payload: dict[str, object] | None = None
    try:
        response = active_probe_client.post("public/get_index_price", PROBE_PARAMS)
        index_price = parse_index_price(response.result)
        request = response.request
        if (
            request.sequence != 1
            or request.http_method != "POST"
            or request.http_status != 200
            or not request.complete
            or request.request_id_type != "integer"
            or request.response_id_type != "integer"
            or request.request_id != 1
            or request.response_id_json != "1"
            or request.response_jsonrpc != "2.0"
            or request.body_sha256 is None
            or request.body_bytes <= 0
            or request.rejection_reason is not None
        ):
            raise ValueError("the index correlation probe did not satisfy its full success contract")
        probe_payload = _probe_receipt(request, str(index_price), mission_id=mission_id)
        probe_receipt_path, probe_receipt_hash = _write_json(target / "probe-receipt.json", probe_payload)
    except Exception as exc:
        request = active_probe_client.requests[-1] if active_probe_client.requests else None
        stop_payload: dict[str, object] = {
            "mission_id": mission_id,
            "disposition": "BLOCKED_PROBE_FAILED_NO_FURTHER_REQUESTS",
            "error_type": type(exc).__name__,
            "error": str(exc)[:500],
            "probe_request": _request_dict(request),
            "request_count": len(active_probe_client.requests),
            "response_body_bytes": active_probe_client.total_body_bytes,
            "request_limits": preflight["request_limits"],
            "no_retry": True,
            "no_redirect": True,
            "private_api_calls": 0,
            "exchange_order_attempts": 0,
            "paid_spend_usd": "0",
            "paper_cycle_started": False,
            "inventory_requested": False,
            "preflight_receipt": {"path": str(preflight_path), "payload_sha256": preflight_hash},
        }
        stop_path, stop_hash = _write_json(target / "stop-receipt.json", stop_payload)
        _write_text(
            target / "report.md",
            "\n".join(
                (
                    f"# {mission_id}",
                    "",
                    "**Disposition:** `BLOCKED` — the correlation probe failed; no inventory or paper-cycle request followed.",
                    f"**Stop receipt:** `{stop_path}` (payload SHA-256 `{stop_hash}`).",
                    f"**Requests / response-body bytes:** {stop_payload['request_count']} / {stop_payload['response_body_bytes']}.",
                    "",
                )
            ),
        )
        _integrity_manifest(target)
        return stop_payload

    if probe_payload is None:
        raise RuntimeError("successful correlation probe did not produce a receipt")

    prior_response_bytes = int(probe_payload["response_body_bytes"])
    if 1 + 6 > MAX_PUBLIC_RPC_REQUESTS or prior_response_bytes > MAX_TOTAL_BODY_BYTES:
        raise RuntimeError("the remaining six-request cycle cannot fit the authorized public request budget")
    if cycle_client_factory is None:
        active_cycle_client = BoundedDeribitPublicRpc(
            timeout_seconds=10,
            capture_raw=False,
            prior_request_count=1,
            prior_response_body_bytes=prior_response_bytes,
            authorization_expires_at_utc=authorization_expires_at_utc,
        )
    else:
        active_cycle_client = cycle_client_factory(1, prior_response_bytes)

    try:
        cycle = run_public_cycle(
            target / "paper-cycle",
            settings=cycle_settings,
            owner_authorization_confirmed=True,
            engineering_probe_requested=False,
            prior_request_receipts=(_request_payload(active_probe_client.requests[0]),),
            mission_id=mission_id,
            authorization_expires_at_utc=authorization_expires_at_utc,
            client=active_cycle_client,
            now_utc=now,
        )
    except Exception as exc:
        requests = [_request_payload(active_probe_client.requests[0])]
        requests.extend(_request_payload(item) for item in active_cycle_client.requests)
        stop_payload = {
            "mission_id": mission_id,
            "disposition": "BLOCKED_OPTIONS_CYCLE_FAILED",
            "error_type": type(exc).__name__,
            "error": str(exc)[:500],
            "probe_receipt": {"path": str(probe_receipt_path), "payload_sha256": probe_receipt_hash},
            "requests": requests,
            "request_count": 1 + len(active_cycle_client.requests),
            "response_body_bytes": active_cycle_client.total_body_bytes,
            "inventory_requested": any(item.method == "public/get_instruments" for item in active_cycle_client.requests),
            "paper_decision_recorded": False,
            "private_api_calls": 0,
            "exchange_order_attempts": 0,
            "paid_spend_usd": "0",
        }
        _write_json(target / "stop-receipt.json", stop_payload)
        _write_text(target / "report.md", f"# {mission_id}\n\n**Disposition:** `BLOCKED_OPTIONS_CYCLE_FAILED`\n\n{str(exc)[:500]}\n")
        _integrity_manifest(target)
        return stop_payload

    cycle_resource = cycle["resource_usage"]
    assert isinstance(cycle_resource, dict)
    cycle_market = cycle["market_snapshot"]
    assert isinstance(cycle_market, dict)
    all_receipts = cycle_market["request_receipts"]
    assert isinstance(all_receipts, list)
    summary = {
        "mission_id": mission_id,
        "disposition": "RPC_CORRELATION_VERIFIED_OPTIONS_PUBLIC_CYCLE_VERIFIED",
        "completed_at_utc": datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "authorization_expires_at_utc": authorization_expires_at_utc.isoformat().replace("+00:00", "Z"),
        **(
            {
                "root_cause": {
                    "status": "UNKNOWN",
                    "proven_failure_mode": "Mission 004 rejected two complete HTTP 200 inventory responses for response-ID mismatch before candidate selection.",
                    "proven_evidence_gap": "Mission 004 did not retain the returned ID value and type or raw body, so parameter application and the precise cause of the mismatch cannot be recovered.",
                    "inventory_size_change_is_causal_evidence": False,
                    "previous_mission_004_responses_reused": False,
                    "mission_004_prior_diagnostic_report": prior_004_evidence,
                }
            }
            if mission_id == MISSION_ID
            else {}
        ),
        "historical_context": (
            {
                "status": "REPORTED_FROM_MISSION_004_EVIDENCE",
                "mission_004_prior_diagnostic_report": prior_004_evidence,
            }
            if mission_id == MISSION_ID
            else {"status": "PRIOR_AUDITS_NOT_REPEATED"}
        ),
        "protocol_repair": "HTTP POST JSON-RPC with explicit sequential integer IDs, exact ID type/value correlation, exact jsonrpc 2.0, strict result validation, complete-body hashes and bounded reads.",
        "preflight_receipt": {"path": str(preflight_path), "payload_sha256": preflight_hash},
        "probe": probe_payload,
        "probe_receipt": {"path": str(probe_receipt_path), "payload_sha256": probe_receipt_hash},
        "paper_cycle": {
            "decision": cycle["decision"],
            "reason": cycle["reason"],
            "strategy_decision": cycle["strategy_decision"],
            "paper_fill_count": cycle["paper_fill_count"],
            "fee_scenario": cycle["fee_scenario"],
            "risk": cycle["risk"],
            "paper_accounting": cycle["paper_accounting"],
            "journal": cycle["journal"],
            "selected_instrument": cycle["selected_instrument"],
            "decision_evidence": cycle["evidence_receipt"],
            "report": cycle["report_path"],
        },
        "requests": all_receipts,
        "resource_usage": {
            "request_count": cycle_resource["request_count"],
            "response_body_bytes": cycle_resource["response_body_bytes"],
            "inventory_response_body_bytes": cycle_resource["inventory_body_bytes"],
            "request_limit": MAX_PUBLIC_RPC_REQUESTS,
            "aggregate_response_body_limit": MAX_TOTAL_BODY_BYTES,
            "inventory_response_body_limit": MAX_INVENTORY_BODY_BYTES,
            "limits_enforced": True,
        },
        "fee_effective_account_rate": "UNKNOWN",
        "private_api_calls": 0,
        "exchange_order_attempts": 0,
        "paid_spend_usd": "0",
        "m033_oos_access": False,
        "git_writes": False,
        "mission_003_reservation_sha256_before_probe": reservation_hash,
    }
    summary_path, summary_hash = _write_json(target / "summary.json", summary)
    repository = preflight["repository_identity"]
    assert isinstance(repository, dict)
    selected = cycle["selected_instrument"]
    assert isinstance(selected, dict)
    risk = cycle["risk"]
    risk = risk if isinstance(risk, dict) else {}
    accounting = cycle["paper_accounting"]
    assert isinstance(accounting, dict)
    fee = cycle["fee_scenario"]
    assert isinstance(fee, dict)
    worktree_count = sum(
        line.startswith("worktree ") for line in str(repository.get("worktrees_porcelain", "")).splitlines()
    )
    risk_value = risk.get("risk_load_usdc", "NOT_CALCULATED")
    risk_headroom = risk.get("risk_headroom_usdc", "NOT_CALCULATED")
    report_path = _write_text(
        target / "report.md",
        "\n".join(
            (
                f"# {mission_id}",
                "",
                f"**Disposition:** `{summary['disposition']}`",
                "",
                "## Baseline and authorization",
                "",
                f"- Checkout: `{repository['root']}`; branch `{repository['branch']}`; HEAD `{repository['head']}`.",
                f"- Dirty files preserved: {len(str(repository['status_short']).splitlines())}; worktree records preserved: {worktree_count}; Git writes: `false`.",
                f"- Authorization expiry: `{authorization_expires_at_utc.isoformat().replace('+00:00', 'Z')}`.",
                "",
                "## Protocol and probe",
                "",
                "- Repair: explicit HTTP POST JSON-RPC; strict `jsonrpc=2.0`, typed ID/value correlation, exact endpoint parameters, bounded complete-body validation and SHA-256 receipts.",
                f"- Probe: `{probe_payload['http_method']} {probe_payload['method']}` with `{probe_payload['params']}`; request ID `{probe_payload['request_id']}` ({probe_payload['request_id_type']}), response ID `{probe_payload['response_id_json']}` ({probe_payload['response_id_type']}).",
                f"- HTTP `{probe_payload['http_status']}`; response `{probe_payload['response_body_bytes']}` bytes; SHA-256 `{probe_payload['response_body_sha256']}`; index `{probe_payload['verified_index_price_usdc_per_eth']}` USDC/ETH.",
                "",
                "## Public options cycle",
                "",
                f"- Decision: `{cycle['decision']}` (`{cycle['reason']}`); strategy state `{cycle['strategy_decision']}`; paper fills: `{cycle['paper_fill_count']}`.",
                f"- Selected contract: `{selected['instrument_name']}` (ID `{selected['instrument_id']}`), strike `{selected['strike_usdc_per_eth']}`, expiry `{selected['expiry_utc']}`.",
                f"- Requests / aggregate response-body bytes: {cycle_resource['request_count']} / {cycle_resource['response_body_bytes']} (limits 12 / {MAX_TOTAL_BODY_BYTES}). Inventory body: {cycle_resource['inventory_body_bytes']} / {MAX_INVENTORY_BODY_BYTES} bytes.",
                f"- Risk load / cap / headroom: `{risk_value}` / `{risk.get('risk_budget_usdc', '5')}` / `{risk_headroom}` USDC.",
                f"- Fee scenario: taker `{fee.get('taker_rate_scenario')}`, option-premium cap `{fee.get('option_premium_cap_fraction')}`; effective account fee: `UNKNOWN`.",
                f"- Paper cash / position / realized P&L / fees: `{accounting['cash_usdc']}` USDC / `{accounting['position_quantity_eth']}` ETH / `{accounting['realized_pnl_usdc']}` USDC / `{accounting['fees_paid_usdc']}` USDC.",
                    f"- Journal: {cycle['journal']['event_count']} events; decision evidence `{cycle['evidence_receipt']['path']}`.",
                "",
                "## Data-quality limits",
                "",
                "- The probe receipt records JSON-RPC version, exact request/response ID type and value, safe result-field summary, status, timestamps, body size and SHA-256.",
                "- Prior mission audits were not repeated by this run.",
                "- One REST order-book snapshot leaves continuity `UNPROVEN_SINGLE_REST_SNAPSHOT`; no independent signal was supplied, no fill occurred, and no strategy profitability or Alpha is established.",
                "- Private API calls: `0`; exchange orders: `0`; paid spend: `$0`; M033/OOS access: `false`.",
                "",
                f"**Summary receipt:** `{summary_path}` (payload SHA-256 `{summary_hash}`).",
                "",
            )
        ),
    )
    manifest_path = _integrity_manifest(target)
    summary["summary_receipt"] = {"path": str(summary_path), "payload_sha256": summary_hash}
    summary["report_path"] = str(report_path)
    summary["integrity_manifest_path"] = str(manifest_path)
    return summary


def run_rpc_correlation_repair(
    output_dir: Path,
    *,
    settings: EthUsdcPaperSettings,
    owner_authorization_confirmed: bool,
    explicit_probe_invocation: bool,
    probe_client: BoundedDeribitPublicRpc | None = None,
    cycle_client_factory: Callable[[int, int], BoundedDeribitPublicRpc] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, object]:
    """Mission 005 compatibility entry point with its original fixed authority."""
    return run_rpc_probe_then_public_cycle(
        output_dir,
        settings=settings,
        owner_authorization_confirmed=owner_authorization_confirmed,
        explicit_probe_invocation=explicit_probe_invocation,
        mission_id=MISSION_ID,
        authorization_expires_at_utc=AUTHORIZATION_EXPIRES_AT_UTC,
        probe_client=probe_client,
        cycle_client_factory=cycle_client_factory,
        now_utc=now_utc,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True, help="new evidence directory outside the repository")
    parser.add_argument(
        "--confirm-owner-authorized-rpc-correlation-repair-005",
        action="store_true",
        required=True,
        help="confirm the exact, unexpired owner grant for mission 005",
    )
    parser.add_argument(
        "--enable-public-index-correlation-probe",
        action="store_true",
        required=True,
        help="explicitly invoke the one authorized public/get_index_price POST probe",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = run_rpc_correlation_repair(
        args.output_dir,
        settings=EthUsdcPaperSettings.from_env(),
        owner_authorization_confirmed=args.confirm_owner_authorized_rpc_correlation_repair_005,
        explicit_probe_invocation=args.enable_public_index_correlation_probe,
    )
    print(
        json.dumps(
            {
                "mission_id": MISSION_ID,
                "disposition": result.get("disposition"),
                "request_count": result.get("request_count", result.get("resource_usage", {}).get("request_count")),
                "evidence_dir": str(args.output_dir.resolve()),
            },
            sort_keys=True,
        )
    )
    return 0 if str(result.get("disposition", "")).startswith("RPC_CORRELATION_VERIFIED") else 2


if __name__ == "__main__":
    raise SystemExit(main())
