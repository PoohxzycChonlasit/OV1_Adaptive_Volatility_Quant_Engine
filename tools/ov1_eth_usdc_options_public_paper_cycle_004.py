"""Single, explicitly authorized ETH_USDC public-data paper evaluation.

This command makes no request unless the mission-specific confirmation flag is
present. Normal mode records an indicative risk decision and NO_TRADE. The
optional engineering probe additionally needs its environment gate and an
explicit command-line flag. No autonomous worker or venue order path exists.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT / "src"))

from ov1.accounting.paper_ledger import PaperJournal
from ov1.execution.eth_usdc_options_paper import (
    EthUsdcOptionsPaperAdapter,
    EthUsdcPaperSettings,
    standard_fee_policy,
)
from ov1.market.deribit.eth_usdc_options import (
    BoundedDeribitPublicRpc,
    MAX_INVENTORY_BODY_BYTES,
    MAX_PUBLIC_RPC_REQUESTS,
    MAX_TOTAL_BODY_BYTES,
    PublicRequestEvidence,
)
from ov1.runtime.eth_usdc_options_paper import (
    EthUsdcPublicSnapshot,
    acquire_initial_snapshot,
    persist_mandatory_receipt,
    persist_optional_raw_capture,
)

MISSION_ID = "OV1_ETH_USDC_OPTIONS_PUBLIC_PAPER_CYCLE_004"
RPC_REPAIR_MISSION_ID = "OV1_DERIBIT_RPC_CORRELATION_REPAIR_005"
PUBLIC_CYCLE_006_MISSION_ID = "OV1_ETH_USDC_OPTIONS_PUBLIC_CYCLE_006"
BOOK_FRESHNESS_007_MISSION_ID = "OV1_ETH_USDC_ORDER_BOOK_FRESHNESS_DIAGNOSTIC_007"
ALLOWED_MISSION_IDS = frozenset(
    {MISSION_ID, RPC_REPAIR_MISSION_ID, PUBLIC_CYCLE_006_MISSION_ID, BOOK_FRESHNESS_007_MISSION_ID}
)
AUTHORIZATION_EXPIRES_AT_UTC = datetime(2026, 11, 5, 0, 0, tzinfo=UTC)
MISSION_AUTHORIZATION_EXPIRIES_UTC = {
    MISSION_ID: AUTHORIZATION_EXPIRES_AT_UTC,
    RPC_REPAIR_MISSION_ID: AUTHORIZATION_EXPIRES_AT_UTC,
    PUBLIC_CYCLE_006_MISSION_ID: datetime(2026, 11, 6, 0, 0, tzinfo=UTC),
    BOOK_FRESHNESS_007_MISSION_ID: datetime(2026, 11, 6, 0, 0, tzinfo=UTC),
}
SELECTION_RULE = "ETH_USDC_LINEAR_CALL_NEAREST_105PCT_EARLIEST_1D_7D_V1"
SOURCE_FILES = (
    REPOSITORY_ROOT / "src/ov1/market/deribit/eth_usdc_options.py",
    REPOSITORY_ROOT / "src/ov1/runtime/eth_usdc_options_paper.py",
    REPOSITORY_ROOT / "src/ov1/execution/eth_usdc_options_paper.py",
    REPOSITORY_ROOT / "src/ov1/accounting/paper_ledger.py",
    REPOSITORY_ROOT / "src/ov1/risk/authority.py",
    REPOSITORY_ROOT / "tools/ov1_deribit_rpc_correlation_repair_005.py",
    REPOSITORY_ROOT / "tools/ov1_eth_usdc_options_public_cycle_006.py",
    REPOSITORY_ROOT / "tools/ov1_eth_usdc_order_book_freshness_007.py",
)
MISSION_003_RESERVATION = (
    REPOSITORY_ROOT
    / "evidence/OV1-001/OV1_ETH_USDC_OPTIONS_PAPER_LIFECYCLE_003/MISSION_RECEIPT.json"
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _valid_index_probe_summary(value: object) -> bool:
    """Validate the bounded summary required to admit a pre-cycle index probe."""
    if type(value) is not str or len(value) > 2048:
        return False
    try:
        summary = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return False
    if type(summary) is not dict or summary.get("result_type") != "object":
        return False
    fields = summary.get("fields")
    if type(fields) is not dict:
        return False
    if "index_name" in fields:
        index_name = fields["index_name"]
        if (
            type(index_name) is not dict
            or index_name.get("type") != "string"
            or index_name.get("value") != "eth_usdc"
            or index_name.get("value_truncated") is not False
        ):
            return False
    for field_name in ("index_price", "estimated_delivery_price"):
        field = fields.get(field_name)
        if (
            type(field) is not dict
            or field.get("type") not in {"integer", "number", "string"}
            or type(field.get("value")) is not str
            or (
                field.get("type") in {"number", "string"}
                and field.get("value_truncated") is not False
            )
            or (field.get("type") == "integer" and "value_truncated" in field)
        ):
            return False
        try:
            number = Decimal(field["value"])
        except InvalidOperation:
            return False
        if not number.is_finite() or number <= 0:
            return False
    return True


def _validate_mission_007_diagnostic_receipts(
    receipts: tuple[dict[str, object], ...],
) -> tuple[int, int]:
    """Admit only the four correlated, successful freshness-diagnostic receipts."""
    expected_methods = (
        "public/get_instrument",
        "public/get_time",
        "public/get_order_book",
        "public/get_time",
    )
    expected_params = (
        None,
        {},
        None,
        {},
    )
    if len(receipts) != len(expected_methods):
        raise ValueError("mission 007 requires four diagnostic requests before the fresh paper cycle")
    instrument_name: str | None = None
    aggregate_bytes = 0
    for index, (item, method, params) in enumerate(
        zip(receipts, expected_methods, expected_params, strict=True), start=1
    ):
        item_params = item.get("params")
        if index == 1:
            if (
                type(item_params) is not dict
                or set(item_params) != {"instrument_name"}
                or type(item_params.get("instrument_name")) is not str
            ):
                raise ValueError("mission 007 active-instrument request must use the frozen exact ID")
            instrument_name = item_params["instrument_name"]
        elif index == 3:
            if item_params != {"depth": 5, "instrument_name": instrument_name}:
                raise ValueError("mission 007 order-book request changed the frozen ID or depth")
        elif item_params != params:
            raise ValueError("mission 007 get_time requests must have empty parameters")
        expected_params_hash = _sha256(
            json.dumps(item_params, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        request_id = item.get("request_id")
        body_bytes = item.get("body_bytes")
        body_hash = item.get("body_sha256")
        url = item.get("request_url")
        if (
            item.get("sequence") != index
            or item.get("method") != method
            or type(request_id) is not int
            or request_id != index
            or item.get("request_id_type") != "integer"
            or item.get("response_id_type") != "integer"
            or item.get("response_id_json") != json.dumps(index, separators=(",", ":"))
            or item.get("response_jsonrpc") != "2.0"
            or item.get("http_method") != "POST"
            or item.get("http_status") != 200
            or item.get("body_complete") is not True
            or type(body_bytes) is not int
            or body_bytes <= 0
            or type(body_hash) is not str
            or re.fullmatch(r"[0-9a-f]{64}", body_hash) is None
            or type(item.get("request_body_bytes")) is not int
            or item.get("request_body_bytes") <= 0
            or type(item.get("request_body_sha256")) is not str
            or re.fullmatch(r"[0-9a-f]{64}", item.get("request_body_sha256", "")) is None
            or item.get("params_sha256") != expected_params_hash
            or type(url) is not str
            or url != "https://www.deribit.com/api/v2/" + method
            or item.get("content_type") != "application/json"
            or item.get("content_encoding") not in {"identity", ""}
            or item.get("retry_count") != 0
            or item.get("redirect_followed") is not False
            or item.get("error_code") is not None
            or item.get("rpc_error_code") is not None
            or item.get("rpc_error_message") is not None
            or item.get("rejection_reason") is not None
            or type(item.get("requested_at_utc")) is not str
            or type(item.get("received_at_utc")) is not str
            or type(item.get("server_us_in")) is not int
            or type(item.get("server_us_out")) is not int
        ):
            raise ValueError("mission 007 prior diagnostic receipt is incomplete or uncorrelated")
        aggregate_bytes += body_bytes
        try:
            response_summary = json.loads(item.get("response_summary_json", ""))
        except (json.JSONDecodeError, TypeError):
            raise ValueError("mission 007 request lacks a valid bounded response summary")
        if type(response_summary) is not dict:
            raise ValueError("mission 007 bounded response summary is not an object")
        summary_fields = response_summary.get("fields", {})
        if type(summary_fields) is not dict:
            summary_fields = {}
        if index == 1:
            name_field = summary_fields.get("instrument_name")
            state_field = summary_fields.get("state")
            active_field = summary_fields.get("is_active")
            if (
                name_field != {"type": "string", "value": instrument_name, "value_truncated": False}
                or state_field != {"type": "string", "value": "open", "value_truncated": False}
                or active_field != {"type": "boolean", "value": True}
            ):
                raise ValueError("mission 007 instrument receipt does not prove the frozen ID remains active")
        if index in (2, 4):
            try:
                value = int(response_summary["value"])
            except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                raise ValueError("mission 007 get_time receipt lacks its bounded millisecond value")
            if response_summary.get("result_type") != "integer" or not 946_684_800_000 <= value <= 32_503_679_999_999:
                raise ValueError("mission 007 get_time receipt contains an invalid millisecond value")
        if index == 3:
            name_field = summary_fields.get("instrument_name")
            state_field = summary_fields.get("state")
            if (
                name_field != {"type": "string", "value": instrument_name, "value_truncated": False}
                or state_field != {"type": "string", "value": "open", "value_truncated": False}
                or type(summary_fields.get("timestamp")) is not dict
                or type(summary_fields.get("change_id")) is not dict
                or summary_fields.get("bids", {}).get("count", 0) <= 0
                or summary_fields.get("asks", {}).get("count", 0) <= 0
            ):
                raise ValueError("mission 007 book receipt lacks matching open two-sided quote fields")
            diagnostic = item.get("order_book_freshness_diagnostic")
            if (
                type(diagnostic) is not dict
                or diagnostic.get("validation") != "PASS"
                or diagnostic.get("reason_code") is not None
                or diagnostic.get("accepted_freshness_threshold_ms") != 2_000
                or diagnostic.get("book_continuity") != "UNPROVEN_SINGLE_REST_SNAPSHOT"
                or diagnostic.get("order_book_response_sha256") != body_hash
            ):
                raise ValueError("mission 007 order-book diagnostic did not prove a valid bounded snapshot")
            if diagnostic.get("book_instrument_name") != instrument_name:
                raise ValueError("mission 007 diagnostic instrument differs from the frozen ID")
    if aggregate_bytes > MAX_TOTAL_BODY_BYTES:
        raise ValueError("mission 007 diagnostic response bytes exceed the mission aggregate cap")
    return len(receipts), aggregate_bytes


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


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
    return persist_mandatory_receipt(path, {"payload": payload, "payload_sha256": _sha256(encoded)}, repository_root=REPOSITORY_ROOT), _sha256(encoded)


def _write_text_exclusive(path: Path, value: str) -> Path:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(value)
        stream.flush()
        import os

        os.fsync(stream.fileno())
    return path


def _request_payload(value: PublicRequestEvidence) -> dict[str, object]:
    return {
        "sequence": value.sequence,
        "method": value.method,
        "http_method": value.http_method,
        "params": value.params,
        "params_sha256": value.params_sha256,
        "request_url": value.request_url,
        "requested_at_utc": value.requested_at_utc,
        "received_at_utc": value.received_at_utc,
        "request_id": value.request_id,
        "request_id_type": value.request_id_type,
        "request_body_bytes": value.request_body_bytes,
        "request_body_sha256": value.request_body_sha256,
        "response_id_json": value.response_id_json,
        "response_id_type": value.response_id_type,
        "response_jsonrpc": value.response_jsonrpc,
        "server_us_in": value.server_us_in,
        "server_us_out": value.server_us_out,
        "http_status": value.http_status,
        "body_bytes": value.body_bytes,
        "body_complete": value.complete,
        "body_sha256": value.body_sha256,
        "content_encoding": value.content_encoding,
        "content_type": value.content_type,
        "redirect_followed": value.redirect_followed,
        "retry_count": value.retry_count,
        "error_code": value.error_code,
        "rpc_error_code": value.rpc_error_code,
        "rpc_error_message": value.rpc_error_message,
        "response_summary_json": value.response_summary_json,
        "rejection_reason": value.rejection_reason,
    }


def _load_prior_stop_receipt(path: Path | None) -> tuple[dict[str, object] | None, tuple[dict[str, object], ...]]:
    if path is None:
        return None, ()
    receipt_path = Path(path).expanduser().resolve()
    if receipt_path == REPOSITORY_ROOT or REPOSITORY_ROOT in receipt_path.parents:
        raise ValueError("prior stop receipt must be outside the repository")
    wrapper = json.loads(receipt_path.read_text(encoding="utf-8"))
    if type(wrapper) is not dict or type(wrapper.get("payload")) is not dict:
        raise ValueError("prior stop receipt envelope is invalid")
    prior = wrapper["payload"]
    prior_encoded = (json.dumps(prior, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if wrapper.get("payload_sha256") != _sha256(prior_encoded):
        raise ValueError("prior stop receipt payload hash does not verify")
    requests = prior.get("requests")
    if (
        prior.get("mission_id") != MISSION_ID
        or prior.get("outcome") != "STOPPED"
        or type(requests) is not list
        or len(requests) != 1
        or prior.get("request_count") != 1
        or type(prior.get("response_body_bytes")) is not int
        or prior.get("response_body_bytes") != requests[0].get("body_bytes")
    ):
        raise ValueError("prior stop receipt is not one bounded attempt from this mission")
    item = requests[0]
    expected_params = {"currency": "USDC", "expired": False, "kind": "option"}
    if (
        item.get("method") != "public/get_instruments"
        or item.get("params") != expected_params
        or item.get("http_status") != 200
        or item.get("complete") is not True
        or item.get("body_bytes") <= 0
        or item.get("body_bytes") > MAX_INVENTORY_BODY_BYTES
        or type(item.get("body_sha256")) is not str
        or len(item["body_sha256"]) != 64
        or item.get("retry_count") != 0
        or item.get("redirect_followed") is not False
        or item.get("error_code") != "PUBLIC_GET_FAILED"
    ):
        raise ValueError("prior stop receipt does not describe the expected complete HTTP 200 inventory response")
    normalized = dict(item)
    normalized["body_complete"] = normalized.pop("complete")
    return (
        {
            "path": str(receipt_path),
            "file_sha256": _sha256_file(receipt_path),
            "payload_sha256": wrapper["payload_sha256"],
            "request_count": 1,
            "response_body_bytes": prior["response_body_bytes"],
            "disposition": "COMPLETE_HTTP_200_BODY_REJECTED_BEFORE_SELECTION_DUE_TO_QUERY_GET_ENVELOPE_MISMATCH",
        },
        (normalized,),
    )


def _instrument_payload(snapshot: EthUsdcPublicSnapshot) -> dict[str, object]:
    instrument = snapshot.instrument
    return {
        "instrument_name": instrument.instrument_name,
        "instrument_id": instrument.instrument_id,
        "kind": instrument.kind,
        "instrument_type": instrument.instrument_type,
        "option_type": instrument.option_type,
        "base_currency": instrument.base_currency,
        "quote_currency": instrument.quote_currency,
        "counter_currency": instrument.counter_currency,
        "settlement_currency": instrument.settlement_currency,
        "price_index": instrument.price_index,
        "state": instrument.state,
        "is_active": instrument.is_active,
        "strike_usdc_per_eth": str(instrument.strike_usdc_per_eth),
        "expiry_utc": instrument.expiry_utc.isoformat().replace("+00:00", "Z"),
        "contract_size_eth_per_contract": str(instrument.contract_size_eth_per_contract),
        "minimum_quantity_eth": str(instrument.minimum_quantity_eth),
        "quantity_increment_eth": str(instrument.quantity_increment_eth),
        "tick_size_usdc_per_eth": str(instrument.tick_size_usdc_per_eth),
        "tick_steps": [
            {"above_price": str(item.above_price), "tick_size": str(item.tick_size)}
            for item in instrument.tick_steps
        ],
        "instrument_taker_commission": str(instrument.taker_commission),
    }


def _accounting_payload(journal: PaperJournal, snapshot: EthUsdcPublicSnapshot) -> dict[str, str | int]:
    state = journal.state()
    if state.position_quantity == 0:
        unrealized = "0"
        equity = state.cash_balance
    else:
        unrealized = str(
            state.position_quantity * snapshot.book.bids[0].price_usdc_per_eth - state.cost_basis
        )
        equity = state.cash_balance + state.position_quantity * snapshot.book.bids[0].price_usdc_per_eth
    return {
        "cash_usdc": str(state.cash_balance),
        "position_quantity_eth": str(state.position_quantity),
        "entry_cost_basis_usdc": str(state.cost_basis),
        "realized_pnl_usdc": str(state.realized_pnl),
        "unrealized_pnl_usdc_at_best_bid": unrealized,
        "fees_paid_usdc": str(state.fees_paid),
        "equity_usdc_at_best_bid": str(equity),
        "drawdown_from_initial_nav_usdc": str(max(state.initial_cash - equity, 0)),
        "completed_round_trips": state.completed_round_trips,
        "journal_sequence": state.last_sequence,
        "journal_hash": state.last_hash,
    }


def _report(payload: dict[str, object], evidence_path: Path) -> str:
    snapshot = payload["market_snapshot"]
    risk = payload["risk"]
    fee = payload["fee_scenario"]
    accounting = payload["paper_accounting"]
    instrument = payload["selected_instrument"]
    assert isinstance(snapshot, dict) and isinstance(fee, dict)
    assert isinstance(accounting, dict) and isinstance(instrument, dict)
    return "\n".join(
        (
            f"# {payload['mission_id']}",
            "",
            "**Disposition:** `OPTIONS_PUBLIC_CYCLE_VERIFIED`" if payload["decision"] == "NO_TRADE" else "**Disposition:** `PAPER_DECISION_RECORDED`",
            "**Use:** public-data and paper-pipeline diagnostic only; no strategy-performance or Alpha claim.",
            "",
            "## Frozen selection",
            "",
            f"- Rule: `{SELECTION_RULE}`",
            f"- Cutoff: `{snapshot['selection_cutoff_utc']}`",
            f"- Index: `{snapshot['selection_index_usdc_per_eth']}` USDC/ETH",
            f"- Instrument: `{instrument['instrument_name']}` (ID `{instrument['instrument_id']}`)",
            f"- Strike / expiry: `{instrument['strike_usdc_per_eth']}` USDC/ETH / `{instrument['expiry_utc']}`",
            f"- Option quote requested only after freeze: `{snapshot['option_price_inspected_before_freeze'] is False}`",
            "",
            "## Data and risk",
            "",
            f"- POST requests: {snapshot['request_count']} / {MAX_PUBLIC_RPC_REQUESTS}; body bytes: {snapshot['response_body_bytes']} / {MAX_TOTAL_BODY_BYTES}.",
            (
                f"- Pre-cycle RPC probe(s): {snapshot['pre_cycle_request_count']}; their request and response evidence is included in the cumulative receipts."
                if int(snapshot.get("pre_cycle_request_count", 0)) > 0
                else "- Pre-cycle RPC probes: none."
            ),
            f"- Inventory body cap: {MAX_INVENTORY_BODY_BYTES} bytes; complete responses: `{all(item['body_complete'] for item in snapshot['request_receipts'])}`.",
            f"- Book continuity: `{snapshot['book_continuity_state']}`.",
            f"- Minimum quantity: `{instrument['minimum_quantity_eth']}` ETH; best ask: `{snapshot['book_best_ask_usdc_per_eth']}` USDC/ETH, displayed `{snapshot['book_best_ask_depth_eth']}` ETH.",
            (
                f"- Indicative maximum possible loss: `{risk['maximum_possible_loss_usdc']}` USDC; stressed risk load: `{risk['risk_load_usdc']}` / `{risk['risk_budget_usdc']}` USDC; headroom: `{risk['risk_headroom_usdc']}` USDC."
                if isinstance(risk, dict)
                else f"- Indicative risk was not calculated: `{payload['risk_calculation_status']}`. No fill was permitted."
            ),
            f"- Fee scenario: `{fee['schedule_id']}` v`{fee['schedule_version']}`, taker rate `{fee['taker_rate_scenario']}`, effective fee status `{fee['effective_fee_status']}`.",
            "",
            "## Paper decision and account",
            "",
            f"- Decision: `{payload['decision']}`; reason: `{payload['reason']}`; strategy signal: `{payload['strategy_decision']}`.",
            f"- Probe: `{payload['optional_probe_outcome']}`; paper fills: `{payload['paper_fill_count']}`; exchange orders: `0`.",
            "- The autonomous worker remains disabled; this mission command is a direct, one-shot invocation guarded by the mission confirmation flag.",
            f"- Cash / position / cost basis: `{accounting['cash_usdc']}` USDC / `{accounting['position_quantity_eth']}` ETH / `{accounting['entry_cost_basis_usdc']}` USDC.",
            f"- Realized / unrealized P&L: `{accounting['realized_pnl_usdc']}` / `{accounting['unrealized_pnl_usdc_at_best_bid']}` USDC; fees: `{accounting['fees_paid_usdc']}` USDC.",
            "",
            "## Limitations",
            "",
            "- One REST book snapshot does not prove update continuity.",
            "- No independent options strategy signal was supplied; NO_TRADE is the expected normal-mode result.",
            "- Published standard fees and the instrument commission are an upper-bound scenario; account-effective fees remain UNKNOWN.",
            "- Delivery-fee treatment for daily ETH_USDC options remains unresolved; this entry-only no-trade cycle does not settle or forecast an expiry outcome.",
            "- No actual exchange fill, strategy profitability, or Alpha is established.",
            "",
            f"Evidence: `{evidence_path}`",
            "",
        )
    )


def run_public_cycle(
    output_dir: Path,
    *,
    settings: EthUsdcPaperSettings,
    owner_authorization_confirmed: bool,
    engineering_probe_requested: bool = False,
    prior_stop_receipt: Path | None = None,
    prior_request_receipts: tuple[dict[str, object], ...] = (),
    mission_id: str = MISSION_ID,
    authorization_expires_at_utc: datetime = AUTHORIZATION_EXPIRES_AT_UTC,
    client: BoundedDeribitPublicRpc | None = None,
    now_utc: datetime | None = None,
) -> dict[str, object]:
    """Run one six-POST initial snapshot and persist a paper decision receipt."""
    if owner_authorization_confirmed is not True:
        raise ValueError("exact owner authorization confirmation is required before public requests")
    if mission_id not in ALLOWED_MISSION_IDS:
        raise ValueError("mission ID is outside the authorized ETH_USDC paper-cycle scope")
    expected_expiry = MISSION_AUTHORIZATION_EXPIRIES_UTC[mission_id]
    if authorization_expires_at_utc != expected_expiry:
        raise ValueError("authorization expiry must match the explicit owner-approved mission expiry")
    if type(engineering_probe_requested) is not bool:
        raise ValueError("engineering-probe request must be an explicit boolean")
    if settings.paper_live_enabled:
        raise ValueError("PAPER_LIVE_ENABLED must be false for this explicitly invoked mission cycle")
    if mission_id == BOOK_FRESHNESS_007_MISSION_ID and (
        engineering_probe_requested or settings.probe_enabled
    ):
        raise ValueError("mission 007 does not authorize an engineering-probe fill")
    if engineering_probe_requested and not settings.probe_enabled:
        raise ValueError("engineering probe requires both the environment gate and explicit invocation")
    now = datetime.now(UTC) if now_utc is None else now_utc
    if type(now) is not datetime or now.tzinfo is None or now.utcoffset() != UTC.utcoffset(now):
        raise ValueError("mission execution time must be timezone-aware UTC")
    if now >= authorization_expires_at_utc:
        raise ValueError("mission authorization has expired")
    if mission_id in {RPC_REPAIR_MISSION_ID, PUBLIC_CYCLE_006_MISSION_ID} and len(prior_request_receipts) != 1:
        raise ValueError("missions 005 and 006 require one successful correlated index probe before the options cycle")
    if mission_id == BOOK_FRESHNESS_007_MISSION_ID and len(prior_request_receipts) != 4:
        raise ValueError("mission 007 requires its four passing active-book diagnostic requests before a fresh cycle")
    if prior_request_receipts and prior_stop_receipt is not None:
        raise ValueError("direct pre-cycle receipts and a prior stop receipt cannot be combined")
    prior_attempt, loaded_receipts = _load_prior_stop_receipt(prior_stop_receipt)
    if prior_request_receipts:
        if mission_id == BOOK_FRESHNESS_007_MISSION_ID:
            validated_count, validated_bytes = _validate_mission_007_diagnostic_receipts(
                prior_request_receipts
            )
            prior_request_receipts = tuple(dict(item) for item in prior_request_receipts)
            prior_attempt = {
                "request_count": validated_count,
                "response_body_bytes": validated_bytes,
                "disposition": "PRE_CYCLE_ACTIVE_BOOK_FRESHNESS_DIAGNOSTIC_PASSED",
            }
        else:
            if mission_id not in {RPC_REPAIR_MISSION_ID, PUBLIC_CYCLE_006_MISSION_ID} or len(prior_request_receipts) != 1:
                raise ValueError("missions 005 and 006 accept exactly one successful pre-cycle correlation probe")
            expected_probe_params = {"index_name": "eth_usdc"}
            expected_probe_params_hash = _sha256(
                json.dumps(expected_probe_params, sort_keys=True, separators=(",", ":")).encode("utf-8")
            )
            for item in prior_request_receipts:
                request_id = item.get("request_id")
                request_url = item.get("request_url")
                if (
                    type(request_id) is not int
                    or request_id <= 0
                    or item.get("sequence") != 1
                    or item.get("method") != "public/get_index_price"
                    or item.get("params") != expected_probe_params
                    or item.get("params_sha256") != expected_probe_params_hash
                    or type(request_url) is not str
                    or not request_url.rstrip("/").endswith("/public/get_index_price")
                    or item.get("http_method") != "POST"
                    or item.get("http_status") != 200
                    or item.get("body_complete") is not True
                    or item.get("response_jsonrpc") != "2.0"
                    or item.get("request_id_type") != "integer"
                    or item.get("response_id_type") != "integer"
                    or item.get("response_id_json") != json.dumps(request_id, separators=(",", ":"))
                    or type(item.get("requested_at_utc")) is not str
                    or type(item.get("received_at_utc")) is not str
                    or type(item.get("body_bytes")) is not int
                    or item.get("body_bytes") <= 0
                    or type(item.get("body_sha256")) is not str
                    or len(item.get("body_sha256", "")) != 64
                    or any(char not in "0123456789abcdef" for char in item.get("body_sha256", ""))
                    or item.get("content_encoding") not in {"identity", ""}
                    or item.get("content_type") != "application/json"
                    or type(item.get("request_body_bytes")) is not int
                    or item.get("request_body_bytes") <= 0
                    or type(item.get("request_body_sha256")) is not str
                    or len(item.get("request_body_sha256", "")) != 64
                    or any(char not in "0123456789abcdef" for char in item.get("request_body_sha256", ""))
                    or not _valid_index_probe_summary(item.get("response_summary_json"))
                    or item.get("retry_count") != 0
                    or item.get("redirect_followed") is not False
                    or item.get("error_code") is not None
                    or item.get("rpc_error_code") is not None
                    or item.get("rpc_error_message") is not None
                    or item.get("rejection_reason") is not None
                ):
                    raise ValueError("pre-cycle RPC receipt is not a complete correlated public POST")
            prior_request_receipts = tuple(dict(item) for item in prior_request_receipts)
            prior_attempt = {
                "request_count": len(prior_request_receipts),
                "response_body_bytes": sum(int(item["body_bytes"]) for item in prior_request_receipts),
                "disposition": "PRE_CYCLE_CORRELATION_PROBE_PASSED",
            }
    else:
        prior_request_receipts = loaded_receipts
    prior_request_count = len(prior_request_receipts)
    prior_response_body_bytes = sum(int(item["body_bytes"]) for item in prior_request_receipts)
    if prior_request_count + 6 > MAX_PUBLIC_RPC_REQUESTS:
        raise ValueError("one complete six-request snapshot would exceed the mission request cap")
    if prior_response_body_bytes > MAX_TOTAL_BODY_BYTES:
        raise ValueError("pre-cycle response bodies already exceed the aggregate mission cap")

    target = Path(output_dir).expanduser().resolve()
    if target == REPOSITORY_ROOT or REPOSITORY_ROOT in target.parents:
        raise ValueError("mission outputs must be stored outside the Git repository")
    if target.exists():
        raise FileExistsError("mission output directory already exists; refusing overwrite")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir()

    code_hashes = {str(path.relative_to(REPOSITORY_ROOT)): _sha256_file(path) for path in SOURCE_FILES}
    code_hashes[str(Path(__file__).resolve().relative_to(REPOSITORY_ROOT))] = _sha256_file(Path(__file__).resolve())
    try:
        repository_identity = {
            "root": _git_read("rev-parse", "--show-toplevel"),
            "branch": _git_read("branch", "--show-current"),
            "head": _git_read("rev-parse", "HEAD"),
            "status_short": _git_read("status", "--short"),
            "worktrees_porcelain": _git_read("worktree", "list", "--porcelain"),
        }
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("read-only Git baseline inspection failed before public requests") from exc
    reservation_hash = (
        _sha256_file(MISSION_003_RESERVATION) if MISSION_003_RESERVATION.is_file() else None
    )
    preflight = {
        "mission_id": mission_id,
        "authorization": "OWNER_CONFIRMED_FOR_THIS_EXACT_MISSION",
        "authorization_expires_at_utc": authorization_expires_at_utc.isoformat().replace("+00:00", "Z"),
        "execution_started_at_utc": now.isoformat().replace("+00:00", "Z"),
        "repository_root": str(REPOSITORY_ROOT),
        "repository_identity": repository_identity,
        "mission_003_unresolved_reservation_sha256": reservation_hash,
        "prior_attempt": prior_attempt,
        "cumulative_request_count_before_current_run": prior_request_count,
        "cumulative_response_body_bytes_before_current_run": prior_response_body_bytes,
        "git_writes": False,
        "m033_oos_access": False,
        "private_api_calls": 0,
        "exchange_order_attempts": 0,
        "paid_spend_usd": "0",
        "selection_rule": SELECTION_RULE,
        "normal_strategy_signal": False,
        "engineering_probe_requested": engineering_probe_requested,
        "settings": {
            "paper_live_enabled": settings.paper_live_enabled,
            "probe_enabled": settings.probe_enabled,
            "data_capture_enabled": settings.data_capture_enabled,
            "autonomous_worker_enabled": False,
            "one_shot_direct_invocation": True,
            "paper_nav_usdc": str(settings.initial_cash_usdc),
            "risk_cap_usdc": str(settings.max_risk_usdc),
            "max_cycles": settings.max_cycles,
        },
        "request_limits": {
            "max_public_rpc_requests": MAX_PUBLIC_RPC_REQUESTS,
            "max_inventory_body_bytes": MAX_INVENTORY_BODY_BYTES,
            "max_aggregate_body_bytes": MAX_TOTAL_BODY_BYTES,
            "max_timeout_seconds": 30,
            "configured_timeout_seconds": 10,
            "redirects": False,
            "automatic_retries": False,
            "expected_initial_snapshot_requests": 6,
            "request_transport": "HTTP_POST_JSONRPC_EXPLICIT_ID",
        },
        "source_code_sha256": code_hashes,
    }
    preflight_path, preflight_hash = _write_json(target / "preflight.json", preflight)
    active_client = client or BoundedDeribitPublicRpc(
        timeout_seconds=10,
        capture_raw=settings.data_capture_enabled,
        prior_request_count=prior_request_count,
        prior_response_body_bytes=prior_response_body_bytes,
        authorization_expires_at_utc=authorization_expires_at_utc,
    )
    if (
        active_client.prior_request_count != prior_request_count
        or active_client.total_body_bytes != prior_response_body_bytes
    ):
        raise ValueError("bounded client counters do not include the recorded prior attempt")
    snapshot: EthUsdcPublicSnapshot | None = None
    journal: PaperJournal | None = None
    try:
        session_key = _sha256(str(target).encode("utf-8"))[:16]
        journal = PaperJournal(
            target / "paper-journal.sqlite3",
            session_id=f"{mission_id.lower()}-{session_key}",
            fixture_id=f"{mission_id.lower()}-fixture-{session_key}",
            starting_cash=settings.initial_cash_usdc,
        )
        snapshot = acquire_initial_snapshot(
            active_client,
            freeze_path=target / "candidate-freeze.json",
            repository_root=REPOSITORY_ROOT,
            separate_owner_grant_confirmed=True,
            mission_id=mission_id,
        )
        expected_methods = (
            "public/get_instruments",
            "public/get_index_price",
            "public/get_time",
            "public/get_instrument",
            "public/get_order_book",
            "public/get_time",
        )
        if (
            len(snapshot.requests) != 6
            or prior_request_count + len(snapshot.requests) > MAX_PUBLIC_RPC_REQUESTS
            or tuple(item.method for item in snapshot.requests) != expected_methods
            or tuple(item.sequence for item in snapshot.requests)
            != tuple(range(prior_request_count + 1, prior_request_count + 7))
            or snapshot.requests[0].body_bytes > MAX_INVENTORY_BODY_BYTES
            or snapshot.response_body_bytes > MAX_TOTAL_BODY_BYTES
            or any(
                item.http_status != 200
                or not item.complete
                or item.body_sha256 is None
                or item.retry_count != 0
                or item.redirect_followed
                for item in snapshot.requests
            )
        ):
            raise RuntimeError("public snapshot did not satisfy the preregistered request-integrity limits")

        fee_policy = standard_fee_policy(snapshot.instrument)
        adapter = EthUsdcOptionsPaperAdapter(
            journal=journal,
            settings=settings,
            fee_policy=fee_policy,
            evidence_directory=target / "adapter-evidence",
            mission_id=mission_id,
        )
        result = adapter.evaluate_entry(
            candidate=snapshot.candidate,
            instrument=snapshot.instrument,
            book=snapshot.book,
            index_price_usdc_per_eth=snapshot.index_price_usdc_per_eth,
            server_time_ms=snapshot.book_server_time_ms,
            source_identity=snapshot.source_identity,
            quote_id=snapshot.quote_id,
            explicit_probe_invocation=engineering_probe_requested,
        )
        if not engineering_probe_requested and result.decision != "NO_TRADE":
            raise RuntimeError("normal mode must remain NO_TRADE without an independent strategy signal")
        snapshot_evidence = snapshot.to_evidence(mission_id=mission_id)
        snapshot_evidence["request_count"] = prior_request_count + len(snapshot.requests)
        snapshot_evidence["response_body_bytes"] = active_client.total_body_bytes
        snapshot_evidence["pre_cycle_request_count"] = prior_request_count
        snapshot_evidence["request_receipts"] = [
            *prior_request_receipts,
            *(_request_payload(item) for item in snapshot.requests),
        ]
        snapshot_evidence["prior_attempt"] = prior_attempt
        risk_payload = result.evidence.get("risk") if result.evidence is not None else None
        if risk_payload is not None and not isinstance(risk_payload, dict):
            raise RuntimeError("paper decision risk receipt has an unexpected shape")
        state = journal.state()
        events = journal.events()
        payload: dict[str, object] = {
            "mission_id": mission_id,
            "authorization_expires_at_utc": authorization_expires_at_utc.isoformat().replace("+00:00", "Z"),
            "completed_at_utc": datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "disposition": "OPTIONS_PUBLIC_CYCLE_VERIFIED",
            "decision": result.decision,
            "reason": result.reason,
            "market_state": result.market_state,
            "risk_state": result.risk_state,
            "strategy_decision": result.strategy_state,
            "optional_probe_outcome": (
                "NOT_REQUESTED" if not engineering_probe_requested else "INVOCATION_REQUESTED_WITH_ENVIRONMENT_GATE"
            ),
            "paper_fill_state": result.paper_fill_state,
            "paper_fill_count": sum(event.event_type == "PAPER_BUY_OPEN" for event in events),
            "source_identity_sha256": snapshot.source_identity,
            "preflight_receipt": {"path": str(preflight_path), "sha256": preflight_hash},
            "market_snapshot": snapshot_evidence,
            "selected_instrument": _instrument_payload(snapshot),
            "fee_scenario": {
                "schedule_id": fee_policy.schedule_id,
                "schedule_version": fee_policy.schedule_version,
                "taker_rate_scenario": str(fee_policy.taker_rate),
                "option_premium_cap_fraction": str(fee_policy.option_premium_cap_fraction),
                "delivery_rate_scenario": str(fee_policy.delivery_rate),
                "delivery_cap_fraction": str(fee_policy.delivery_cap_fraction),
                "effective_fee_status": fee_policy.effective_fee_status,
                "daily_delivery_scope_resolved": fee_policy.daily_delivery_scope_resolved,
                "standard_fee_source": "https://support.deribit.com/hc/en-us/articles/25944746248989-Fees",
                "linear_usdc_product_source": "https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options",
            },
            "risk": risk_payload,
            "risk_calculation_status": (
                "CALCULATED" if isinstance(risk_payload, dict) else f"UNAVAILABLE:{result.reason}"
            ),
            "paper_accounting": _accounting_payload(journal, snapshot),
            "journal": {
                "event_count": len(events),
                "last_sequence": state.last_sequence,
                "last_hash": state.last_hash,
                "decision_event_sha256": result.journal_result.decision_event.event_hash if result.journal_result else None,
                "fill_event_sha256": (
                    result.journal_result.fill_event.event_hash
                    if result.journal_result is not None and result.journal_result.fill_event is not None
                    else None
                ),
            },
            "resource_usage": {
                "request_count": prior_request_count + len(snapshot.requests),
                "current_snapshot_request_count": len(snapshot.requests),
                "pre_cycle_request_count": prior_request_count,
                "prior_failed_attempt_count": prior_request_count if prior_stop_receipt is not None else 0,
                "response_body_bytes": snapshot.response_body_bytes,
                "inventory_body_bytes": snapshot.requests[0].body_bytes,
                "limits_enforced": True,
            },
            "private_api_calls": 0,
            "exchange_order_attempts": 0,
            "paid_spend_usd": "0",
            "limitations": [
                "UNPROVEN_SINGLE_REST_SNAPSHOT: change_id is present, but update continuity is not established.",
                "No independent strategy signal was supplied; normal mode records NO_TRADE.",
                "Published standard fees and instrument taker_commission are conservative scenario inputs; owner-effective fees remain UNKNOWN.",
                "Daily ETH_USDC delivery-fee scope remains unresolved; this entry-only cycle does not perform expiry settlement.",
                "No actual exchange fill, strategy profitability, or Alpha is established.",
            ],
        }
        evidence_path, evidence_hash = _write_json(target / "decision-evidence.json", payload)

        raw_capture_paths: tuple[Path, ...] = ()
        if settings.data_capture_enabled:
            raw_capture_paths = persist_optional_raw_capture(
                snapshot,
                target / "optional-raw-capture",
                repository_root=REPOSITORY_ROOT,
                settings=settings,
            )
            _write_json(
                target / "optional-raw-capture-receipt.json",
                {
                    "mission_id": mission_id,
                    "independent_from_mandatory_decision_evidence": True,
                    "files": [
                        {"path": str(path), "sha256": _sha256_file(path), "bytes": path.stat().st_size}
                        for path in raw_capture_paths
                    ],
                },
            )

        report_path = _write_text_exclusive(target / "report.md", _report(payload, evidence_path))
        file_hashes = {
            str(path.relative_to(target)): _sha256_file(path)
            for path in sorted(target.rglob("*"))
            if path.is_file() and path.name != "SHA256SUMS.txt"
        }
        sums_text = "".join(f"{digest}  {name}\n" for name, digest in sorted(file_hashes.items()))
        _write_text_exclusive(target / "SHA256SUMS.txt", sums_text)
        payload["evidence_receipt"] = {"path": str(evidence_path), "payload_sha256": evidence_hash}
        payload["report_path"] = str(report_path)
        payload["integrity_manifest_path"] = str(target / "SHA256SUMS.txt")
        payload["optional_raw_capture_files"] = [str(path) for path in raw_capture_paths]
        return payload
    except Exception as exc:
        failure_payload: dict[str, object] = {
            "mission_id": mission_id,
            "outcome": "STOPPED",
            "error_type": type(exc).__name__,
            "error": str(exc)[:500],
            "requests": [_request_payload(item) for item in active_client.requests],
            "request_count": len(active_client.requests),
            "response_body_bytes": active_client.total_body_bytes,
            "no_retry": all(item.retry_count == 0 for item in active_client.requests),
            "no_redirect": all(not item.redirect_followed for item in active_client.requests),
            "paper_decision_recorded": journal is not None
            and any(event.event_type == "PAPER_DECISION" for event in journal.events()),
        }
        exception_reason_code = getattr(exc, "reason_code", None)
        exception_diagnostic = getattr(exc, "diagnostic", None)
        if type(exception_reason_code) is str:
            failure_payload["reason_code"] = exception_reason_code
        if type(exception_diagnostic) is dict:
            failure_payload["book_freshness_diagnostic"] = exception_diagnostic
        failure_payload["prior_attempt"] = prior_attempt
        failure_payload["requests"] = [
            *prior_request_receipts,
            *(_request_payload(item) for item in active_client.requests),
        ]
        failure_payload["request_count"] = prior_request_count + len(active_client.requests)
        if snapshot is not None:
            failure_payload["source_identity_sha256"] = snapshot.source_identity
            failure_payload["selected_instrument"] = _instrument_payload(snapshot)
        failure_path = target / "stop-receipt.json"
        if not failure_path.exists():
            _write_json(failure_path, failure_payload)
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True, help="new local evidence directory outside the repository")
    parser.add_argument(
        "--confirm-owner-authorized-public-cycle-004",
        action="store_true",
        required=True,
        help="confirm the exact owner grant for this one bounded public-data mission",
    )
    parser.add_argument(
        "--engineering-probe",
        action="store_true",
        help="request the explicitly gated paper-only probe; requires OV1_OPTIONS_PAPER_PROBE_ENABLED=true",
    )
    parser.add_argument(
        "--prior-stop-receipt",
        type=Path,
        help="include a complete, rejected stop receipt from this same mission in cumulative request/byte limits",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = EthUsdcPaperSettings.from_env()
    result = run_public_cycle(
        args.output_dir,
        settings=settings,
        owner_authorization_confirmed=args.confirm_owner_authorized_public_cycle_004,
        engineering_probe_requested=args.engineering_probe,
        prior_stop_receipt=args.prior_stop_receipt,
    )
    print(
        json.dumps(
            {
                "mission_id": MISSION_ID,
                "decision": result["decision"],
                "requests": result["resource_usage"]["request_count"],  # type: ignore[index]
                "response_body_bytes": result["resource_usage"]["response_body_bytes"],  # type: ignore[index]
                "evidence": result["evidence_receipt"],
                "report": result["report_path"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
