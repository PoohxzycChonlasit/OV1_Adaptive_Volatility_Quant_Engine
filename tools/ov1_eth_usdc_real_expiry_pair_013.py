"""Manual one-shot ETH_USDC quote-to-delivery diagnostic for Mission 013.

Run only after 2026-11-06 08:00 UTC and before the mission authorization expires.
The command makes at most one public GET and never writes to the paper journal.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ov1.market.deribit.eth_usdc_delivery_prices import (  # noqa: E402
    ETH_USDC_DELIVERY_GET_TIMEOUT_SECONDS,
    ETH_USDC_DELIVERY_INDEX,
    ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES,
    BoundedEthUsdcDeliveryPricesGetClient,
    EthUsdcDeliveryPriceError,
    EthUsdcExpiryJoinDiagnostic,
    EthUsdcHttpGetResponse,
    FrozenEthUsdcEntryQuote,
    build_eth_usdc_delivery_prices_get_request,
    eth_usdc_daily_expiry_utc,
    join_eth_usdc_expiry_page_diagnostic,
    parse_eth_usdc_delivery_prices_get_response,
)
from ov1.accounting.paper_ledger import PaperJournal  # noqa: E402

MISSION_ID = "OV1_ETH_USDC_REAL_EXPIRY_PAIR_013"
MISSION010_ID = "OV1_ETH_USDC_EVENT_DRIVEN_PUBLIC_ACCEPTANCE_010"
MISSION_001_ID = "OV1_PROSPECTIVE_CAUSAL_CAPTURE_001"
TARGET_INSTRUMENT = "ETH_USDC-6NOV26-2450-C"
TARGET_EXPIRY = datetime(2026, 11, 6, 8, 0, tzinfo=UTC)
AUTHORIZATION_EXPIRY = datetime(2026, 11, 10, 0, 0, tzinfo=UTC)
MISSION_001_AUTHORIZATION_EXPIRY = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
MISSION_001_NOT_BEFORE = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)
SELECTION_RULE = "ETH_USDC_LINEAR_CALL_NEAREST_105PCT_EARLIEST_1D_7D_V1"
DEFAULT_MISSION010_EVIDENCE = Path(
    r"F:\quant\reports\OV1_ETH_USDC_EVENT_DRIVEN_PUBLIC_ACCEPTANCE_010_20261104"
)
DEFAULT_OUTPUT = Path(r"F:\quant\reports\OV1_ETH_USDC_REAL_EXPIRY_PAIR_013_20261106")
DEFAULT_MISSION_001_CAPTURE = Path(r"F:\quant\reports\OV1_PROSPECTIVE_CAUSAL_CAPTURE_001_20261123")
DEFAULT_MISSION_001_OUTCOME = Path(r"F:\quant\reports\OV1_PROSPECTIVE_CAUSAL_CAPTURE_001_OUTCOME_2026")


@dataclass(frozen=True, slots=True)
class Mission010QuoteEvidence:
    quote: FrozenEthUsdcEntryQuote
    summary: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ProspectiveCausalQuoteEvidence:
    quote: FrozenEthUsdcEntryQuote
    summary: dict[str, Any]


def load_prospective_causal_quote_evidence(
    evidence_dir: Path,
    *,
    allow_fixture: bool = False,
) -> ProspectiveCausalQuoteEvidence:
    """Validate one Mission 001 capture and bind its exact quote for settlement."""
    required = (
        "causal-observation.json",
        "selected-instrument.json",
        "candidate-freeze.json",
        "first-eligible-event-snapshot.json",
        "stream-event-evaluations.jsonl",
        "websocket-stream-transcript.json",
        "rest-request-receipts.json",
        "preflight.json",
        "mission-closeout.json",
        "paper-journal.sqlite3",
    )
    manifest_path = evidence_dir / "SHA256SUMS.txt"
    if not manifest_path.is_file():
        raise ValueError("Mission 001 SHA256SUMS.txt is missing")
    manifest: dict[str, str] = {}
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            digest, name = line.split("  ", 1)
        except ValueError as exc:
            raise ValueError("Mission 001 SHA256SUMS.txt is malformed") from exc
        if name in manifest or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Mission 001 SHA256SUMS.txt has duplicate paths or invalid hashes")
        manifest[name] = digest

    raw_files: dict[str, bytes] = {}
    artifact_hashes: dict[str, str] = {}
    for name in required:
        path = evidence_dir / name
        if not path.is_file():
            raise ValueError(f"Mission 001 artifact is missing: {name}")
        body = path.read_bytes()
        digest = hashlib.sha256(body).hexdigest()
        if manifest.get(name) != digest:
            raise ValueError(f"Mission 001 artifact hash mismatch: {name}")
        raw_files[name] = body
        artifact_hashes[name] = digest

    observation = _decode_json(raw_files["causal-observation.json"], "causal observation")
    selected = _decode_json(raw_files["selected-instrument.json"], "selected instrument")
    freeze = _decode_json(raw_files["candidate-freeze.json"], "candidate freeze")
    snapshot = _decode_json(raw_files["first-eligible-event-snapshot.json"], "event snapshot")
    transcript = _decode_json(raw_files["websocket-stream-transcript.json"], "WebSocket transcript")
    rest_receipts = _decode_json(raw_files["rest-request-receipts.json"], "REST request receipts")
    preflight = _decode_json(raw_files["preflight.json"], "mission preflight")
    closeout = _decode_json(raw_files["mission-closeout.json"], "mission closeout")
    if observation.get("mission_id") != MISSION_001_ID or observation.get("scientific_classification") != "ENGINEERING_DIAGNOSTIC_ONLY":
        raise ValueError("Mission 001 observation identity or scientific classification is invalid")
    if observation.get("p_forecast") is not None or observation.get("h1_evaluation_permitted") is not False:
        raise ValueError("Mission 001 evidence cannot carry a P forecast or H1 evaluation permission")
    transport_provenance = observation.get("transport_provenance")
    is_fixture = transport_provenance != "DIRECT_PUBLIC"
    if (
        preflight.get("mission_id") != MISSION_001_ID
        or closeout.get("transport_provenance") != transport_provenance
        or preflight.get("transport_provenance") != transport_provenance
        or (is_fixture and allow_fixture is not True)
    ):
        raise ValueError("Mission 001 transport provenance is not direct public evidence")
    selected_freeze = freeze.get("instrument")
    if (
        freeze.get("mission_id") != MISSION_001_ID
        or freeze.get("selection_rule") != SELECTION_RULE
        or freeze.get("option_price_inspected_before_freeze") is not False
        or selected_freeze != selected
        or observation.get("candidate_instrument_name") != selected.get("instrument_name")
        or observation.get("candidate_instrument_id") != selected.get("instrument_id")
        or observation.get("instrument_terms") != selected
        or snapshot.get("mission_id") != MISSION_001_ID
        or snapshot.get("selection_rule") != SELECTION_RULE
        or snapshot.get("candidate_instrument_name") != selected.get("instrument_name")
        or snapshot.get("candidate_instrument_id") != selected.get("instrument_id")
        or closeout.get("mission_id") != MISSION_001_ID
        or closeout.get("candidate_frozen_before_option_quote") is not True
    ):
        raise ValueError("Mission 001 candidate identity is not frozen consistently before quote access")

    name = selected.get("instrument_name")
    if (
        type(name) is not str
        or selected.get("instrument_type") != "linear"
        or selected.get("kind") != "option"
        or selected.get("base_currency") != "ETH"
        or selected.get("quote_currency") != "USDC"
        or selected.get("settlement_currency") != "USDC"
        or selected.get("price_index") != ETH_USDC_DELIVERY_INDEX
        or selected.get("option_type") != "call"
        or selected.get("state") != "open"
        or selected.get("is_active") is not True
    ):
        raise ValueError("Mission 001 instrument is not an active ETH_USDC linear call")

    channel = f"book.{name}.100ms"
    if (
        transcript.get("channels") != [channel, "deribit_price_index.eth_usdc"]
        or transcript.get("subscription_acknowledged") is not True
        or transcript.get("sequence_continuity_verified") is not True
        or transcript.get("incremental_update_count", 0) < 1
    ):
        raise ValueError("Mission 001 stream did not verify both subscriptions and linked book updates")
    quality = closeout.get("market_quality", {})
    alignment = observation.get("index_quote_alignment", {})
    quote = observation.get("quote", {})
    index = observation.get("index_reference", {})
    risk_and_cost = observation.get("risk_and_cost", {})
    if (
        closeout.get("disposition")
        != ("SYNTHETIC_FIXTURE_CAPTURED" if is_fixture else "CAUSAL_OBSERVATION_CAPTURED")
        or quality.get("verdict") != "PASS"
        or quality.get("sequence_status") != "CONTIGUOUS"
        or quality.get("clock_validation") != "PASS"
        or quality.get("resource_limits_pass") is not True
        or alignment.get("validation") != "PASS"
        or alignment.get("index_name") != ETH_USDC_DELIVERY_INDEX
        or alignment.get("maximum_skew_ms") != 2_000
        or observation.get("fee_status", {}).get("effective_account_fee") != "UNKNOWN"
        or observation.get("actual_fill") is not False
        or observation.get("synthetic_fill") is not False
        or observation.get("paper_fill_count") != 0
        or closeout.get("paper_evaluation", {}).get("paper_fill_count") != 0
        or closeout.get("paper_evaluation", {}).get("exchange_order_attempts") != 0
        or closeout.get("paper_evaluation", {}).get("private_api_attempts") != 0
    ):
        raise ValueError("Mission 001 market, clock, risk, fee, or no-fill gate failed")
    requests = rest_receipts.get("requests")
    if (
        type(requests) is not list
        or not requests
        or rest_receipts.get("mission_id") != MISSION_001_ID
        or rest_receipts.get("request_count") != len(requests)
        or len(requests) > 8
        or rest_receipts.get("aggregate_response_body_bytes", 20 * 1024 * 1024 + 1) > 20 * 1024 * 1024
        or any(
            type(item) is not dict
            or item.get("http_status") != 200
            or item.get("body_complete") is not True
            or item.get("retry_count") != 0
            or item.get("redirect_followed") is not False
            for item in requests
        )
    ):
        raise ValueError("Mission 001 REST request receipts are incomplete or outside resource policy")
    requests_by_method: dict[str, list[dict[str, Any]]] = {}
    for item in requests:
        method = item.get("method")
        if type(method) is str:
            requests_by_method.setdefault(method, []).append(item)
    inventory_receipts = requests_by_method.get("public/get_instruments", [])
    index_receipts = requests_by_method.get("public/get_index_price", [])
    metadata_receipts = requests_by_method.get("public/get_instrument", [])
    if (
        len(inventory_receipts) != 1
        or len(index_receipts) != 1
        or len(metadata_receipts) != 1
        or inventory_receipts[0].get("body_bytes", 16 * 1024 * 1024 + 1) > 16 * 1024 * 1024
        or freeze.get("inventory_body_sha256") != inventory_receipts[0].get("body_sha256")
        or freeze.get("index_body_sha256") != index_receipts[0].get("body_sha256")
    ):
        raise ValueError("Mission 001 inventory, selection index, or metadata source receipt is not uniquely bound")
    durable_lines = [
        _decode_json(line.encode("utf-8"), "stream event")
        for line in raw_files["stream-event-evaluations.jsonl"].decode("utf-8").splitlines()
        if line.strip()
    ]
    durable = [row for row in durable_lines if row.get("evaluation_status") == "PAPER_DECISION_DURABLE"]
    if len(durable) != 1:
        raise ValueError("Mission 001 must have exactly one durable decision for its accepted event")
    event = durable[0]
    if (
        event.get("mission_id") != MISSION_001_ID
        or event.get("instrument_name") != name
        or event.get("sequence_continuity_status") != "CONTIGUOUS"
        or event.get("index_quote_alignment", {}).get("validation") != "PASS"
        or event.get("event_payload_sha256") != observation.get("source_hashes", {}).get("option_book_frame_sha256")
        or event.get("index_reference", {}).get("payload_sha256")
        != observation.get("source_hashes", {}).get("decision_index_frame_sha256")
    ):
        raise ValueError("Mission 001 durable event does not bind the frozen aligned index/book pair")

    decision_time = _parse_utc(observation.get("decision_timestamp_utc"), "decision timestamp")
    entry_timestamp = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(
        milliseconds=int(quote.get("venue_timestamp_ms"))
    )
    index_timestamp = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(
        milliseconds=int(index.get("venue_timestamp_ms"))
    )
    expiry = _parse_utc(selected.get("expiry_utc"), "instrument expiry")
    selection_cutoff = _parse_utc(freeze.get("selection_cutoff_utc"), "selection cutoff")
    frozen_at = _parse_utc(freeze.get("frozen_at_utc"), "candidate frozen time")
    index_price = _decimal(index.get("price_usdc_per_eth"), "decision index price")
    strike = _decimal(selected.get("strike_usdc_per_eth"), "strike")
    multiplier = _decimal(selected.get("contract_size_eth_per_contract"), "contract multiplier")
    quantity_eth = _decimal(quote.get("minimum_executable_quantity_eth"), "minimum quantity")
    quantity_contracts = _decimal(risk_and_cost.get("quantity_contracts"), "quantity contracts")
    ask = _decimal(quote.get("best_ask_usdc_per_eth"), "best ask")
    ask_depth = _decimal(quote.get("best_ask_displayed_depth_eth"), "best ask depth")
    entry_debit = _decimal(quote.get("entry_premium_scenario_usdc"), "entry premium")
    entry_fees = _decimal(risk_and_cost.get("entry_fee_scenario_usdc"), "entry fee scenario")
    adverse_tick = _decimal(observation.get("entry_adverse_tick_scenario_usdc"), "entry tick allowance")
    clock_uncertainty = _decimal(alignment.get("clock_uncertainty_ms"), "clock uncertainty")
    time_skew = int(alignment.get("index_to_quote_skew_ms"))
    skew_delta = entry_timestamp - index_timestamp
    calculated_skew_ms = (
        skew_delta.days * 86_400_000
        + skew_delta.seconds * 1_000
        + skew_delta.microseconds // 1_000
    )
    selection_index = _decimal(freeze.get("forward_index_usdc_per_eth"), "selection index")
    selection_threshold = _decimal(freeze.get("threshold_usdc_per_eth"), "selection threshold")
    quantity_increment = _decimal(selected.get("quantity_increment_eth"), "quantity increment")
    effective_tick = _decimal(selected.get("tick_size_usdc_per_eth"), "effective tick")
    source_hashes = observation.get("source_hashes", {})
    if (
        expiry <= entry_timestamp
        or decision_time >= expiry
        or decision_time < entry_timestamp
        or selection_cutoff < MISSION_001_NOT_BEFORE
        or not selection_cutoff <= frozen_at < entry_timestamp
        or selection_threshold != selection_index * Decimal("1.05")
        or strike < selection_threshold
        or index_timestamp > entry_timestamp
        or time_skew != calculated_skew_ms
        or Decimal(time_skew) + clock_uncertainty > Decimal("2000")
        or quote.get("book_sequence_continuity") != "WS_CONTIGUOUS_CHANGE_ID"
        or _decimal(quote.get("book_age_ms"), "book age") < 0
        or _decimal(quote.get("book_age_uncertainty_ms"), "book age uncertainty") < 0
        or _decimal(quote.get("book_age_ms"), "book age")
        + _decimal(quote.get("book_age_uncertainty_ms"), "book age uncertainty")
        > Decimal("2000")
        or ask <= 0
        or index_price <= 0
        or quantity_eth <= 0
        or ask_depth < quantity_eth
        or quantity_contracts * multiplier != quantity_eth
        or quantity_increment <= 0
        or quantity_eth < _decimal(selected.get("minimum_quantity_eth"), "instrument minimum quantity")
        or quantity_eth % quantity_increment != 0
        or effective_tick <= 0
        or entry_debit <= 0
        or entry_debit < ask * quantity_eth
        or entry_fees < 0
        or adverse_tick < 0
        or observation.get("source_hashes_complete") is not True
        or type(source_hashes) is not dict
        or set(source_hashes) != {
            "inventory_response_sha256",
            "selection_index_response_sha256",
            "instrument_metadata_response_sha256",
            "decision_index_frame_sha256",
            "option_book_frame_sha256",
            "websocket_transcript_sha256",
        }
        or not all(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) for value in source_hashes.values())
        or source_hashes.get("inventory_response_sha256") != inventory_receipts[0].get("body_sha256")
        or source_hashes.get("selection_index_response_sha256") != index_receipts[0].get("body_sha256")
        or source_hashes.get("instrument_metadata_response_sha256") != metadata_receipts[0].get("body_sha256")
        or source_hashes.get("websocket_transcript_sha256") != transcript.get("transcript_sha256")
    ):
        raise ValueError("Mission 001 causal time, contract, quote, or cost fields are invalid")

    journal_snapshot = PaperJournal.read_only_snapshot(evidence_dir / "paper-journal.sqlite3")
    if (
        journal_snapshot.status != "AVAILABLE"
        or journal_snapshot.state is None
        or len(journal_snapshot.events) != 2
        or journal_snapshot.events[-1].event_type != "PAPER_DECISION"
        or journal_snapshot.state.cash_balance != Decimal("100")
        or journal_snapshot.state.position_quantity != 0
        or closeout.get("paper_account", {}).get("cash_usdc") != "100"
        or closeout.get("paper_account", {}).get("position_quantity_eth") != "0"
    ):
        raise ValueError("Mission 001 durable journal does not contain the expected no-fill paper decision")

    quote_value = FrozenEthUsdcEntryQuote(
        instrument_name=name,
        product_family="ETH_LINEAR_USDC_OPTIONS",
        index_name=ETH_USDC_DELIVERY_INDEX,
        settlement_currency="USDC",
        expiration_timestamp_ms=int(expiry.timestamp() * 1000),
        option_side="call",
        strike_usdc_per_eth=strike,
        contract_multiplier_eth=multiplier,
        quantity_contracts=quantity_contracts,
        entry_timestamp_utc=entry_timestamp,
        entry_debit_usdc=entry_debit,
        entry_fees_usdc=entry_fees,
        settlement_fees_usdc=None,
        other_costs_usdc=adverse_tick,
        quote_sha256=artifact_hashes["causal-observation.json"],
        instrument_metadata_sha256=artifact_hashes["selected-instrument.json"],
    )
    return ProspectiveCausalQuoteEvidence(
        quote=quote_value,
        summary={
            "mission_id": MISSION_001_ID,
            "instrument_name": name,
            "instrument_id": selected.get("instrument_id"),
            "expiry_utc": expiry.isoformat().replace("+00:00", "Z"),
            "strike_usdc_per_eth": str(strike),
            "selection_rule": SELECTION_RULE,
            "selection_cutoff_utc": selection_cutoff.isoformat().replace("+00:00", "Z"),
            "decision_timestamp_utc": decision_time.isoformat().replace("+00:00", "Z"),
            "index_name": ETH_USDC_DELIVERY_INDEX,
            "decision_index_price_usdc_per_eth": str(index_price),
            "index_timestamp_utc": index_timestamp.isoformat().replace("+00:00", "Z"),
            "quote_timestamp_utc": entry_timestamp.isoformat().replace("+00:00", "Z"),
            "index_to_quote_skew_ms": time_skew,
            "clock_uncertainty_ms": str(clock_uncertainty),
            "quantity_eth": str(quantity_eth),
            "quantity_contracts": str(quantity_contracts),
            "ask_usdc_per_eth": str(ask),
            "displayed_ask_depth_eth": str(ask_depth),
            "entry_debit_scenario_usdc": str(entry_debit),
            "entry_fee_scenario_usdc": str(entry_fees),
            "entry_adverse_tick_scenario_usdc": str(adverse_tick),
            "effective_account_fee": "UNKNOWN",
            "source_artifact_sha256": artifact_hashes,
            "paper_fill_count": 0,
            "actual_fill": False,
            "scientific_classification": "ENGINEERING_DIAGNOSTIC_ONLY",
            "transport_provenance": transport_provenance,
        },
    )


def load_mission010_quote_evidence(evidence_dir: Path) -> Mission010QuoteEvidence:
    """Verify hash-bound Mission010 receipts and freeze the exact quote fields."""
    required = (
        "selected-instrument.json",
        "candidate-freeze.json",
        "first-eligible-event-snapshot.json",
        "stream-event-evaluations.jsonl",
        "mission-closeout.json",
        "paper-journal.sqlite3",
    )
    manifest_path = evidence_dir / "SHA256SUMS.txt"
    if not manifest_path.is_file():
        raise ValueError("Mission010 SHA256SUMS.txt is missing")
    manifest: dict[str, str] = {}
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            digest, name = line.split("  ", 1)
        except ValueError as exc:
            raise ValueError("Mission010 SHA256SUMS.txt is malformed") from exc
        manifest[name] = digest

    raw_files: dict[str, bytes] = {}
    artifact_hashes: dict[str, str] = {}
    for name in required:
        path = evidence_dir / name
        if not path.is_file():
            raise ValueError(f"Mission010 artifact is missing: {name}")
        body = path.read_bytes()
        digest = hashlib.sha256(body).hexdigest()
        if manifest.get(name) != digest:
            raise ValueError(f"Mission010 artifact hash mismatch: {name}")
        raw_files[name] = body
        artifact_hashes[name] = digest

    selected = _decode_json(raw_files["selected-instrument.json"], "selected instrument")
    freeze = _decode_json(raw_files["candidate-freeze.json"], "candidate freeze")
    snapshot = _decode_json(raw_files["first-eligible-event-snapshot.json"], "event snapshot")
    closeout = _decode_json(raw_files["mission-closeout.json"], "mission closeout")
    selected_in_freeze = freeze.get("instrument")
    if type(selected_in_freeze) is not dict or selected_in_freeze != selected:
        raise ValueError("frozen instrument metadata does not match selected-instrument receipt")

    identity = (
        selected.get("instrument_name") == TARGET_INSTRUMENT
        and selected.get("instrument_type") == "linear"
        and selected.get("kind") == "option"
        and selected.get("base_currency") == "ETH"
        and selected.get("quote_currency") == "USDC"
        and selected.get("settlement_currency") == "USDC"
        and selected.get("price_index") == ETH_USDC_DELIVERY_INDEX
        and selected.get("option_type") == "call"
        and Decimal(str(selected.get("strike_usdc_per_eth"))) == Decimal("2450")
        and selected.get("expiry_utc") == "2026-11-06T08:00:00.000Z"
        and selected.get("state") == "open"
        and selected.get("is_active") is True
    )
    if not identity:
        raise ValueError("Mission010 instrument identity or contract terms do not match target")
    if (
        freeze.get("mission_id") != MISSION010_ID
        or freeze.get("selection_rule") != SELECTION_RULE
        or freeze.get("option_price_inspected_before_freeze") is not False
        or snapshot.get("mission_id") != MISSION010_ID
        or snapshot.get("candidate_instrument_name") != TARGET_INSTRUMENT
        or snapshot.get("selection_rule") != SELECTION_RULE
        or snapshot.get("option_price_inspected_before_freeze") is not False
        or snapshot.get("candidate_instrument_id") != selected.get("instrument_id")
        or snapshot.get("candidate_freeze_inventory_sha256") != freeze.get("inventory_body_sha256")
    ):
        raise ValueError("Mission010 candidate freeze does not bind the target before quote access")

    market_quality = closeout.get("market_quality", {})
    freshness = snapshot.get("book_freshness_diagnostic", {})
    clock_quality = market_quality.get("clock_quality", {})
    event_age_with_uncertainty = clock_quality.get("event_age_with_uncertainty_ms")
    decision = closeout.get("paper_evaluation", {})
    if (
        closeout.get("mission_id") != MISSION010_ID
        or closeout.get("candidate_frozen_before_option_quote") is not True
        or closeout.get("selected_instrument", {}).get("instrument_name") != TARGET_INSTRUMENT
        or market_quality.get("verdict") != "PASS"
        or freshness.get("validation") != "PASS"
        or freshness.get("sequence_continuity_status") != "CONTIGUOUS"
        or freshness.get("final_event_age_ms") is None
        or event_age_with_uncertainty is None
        or Decimal(str(event_age_with_uncertainty)) > Decimal("2000")
        or decision.get("decision") != "NO_TRADE"
        or decision.get("reason") != "NO_INDEPENDENT_STRATEGY_SIGNAL"
        or decision.get("paper_fill_count") != 0
        or decision.get("exchange_order_attempts") != 0
        or decision.get("private_api_attempts") != 0
    ):
        raise ValueError("Mission010 market-quality or NO_TRADE receipt failed validation")

    event_lines = raw_files["stream-event-evaluations.jsonl"].decode("utf-8").splitlines()
    if not event_lines:
        raise ValueError("Mission010 stream event receipt is empty")
    events = [_decode_json(line.encode("utf-8"), "stream event") for line in event_lines]
    durable = [item for item in events if item.get("evaluation_status") == "PAPER_DECISION_DURABLE"]
    if len(durable) != 1:
        raise ValueError("Mission010 must contain exactly one durable event-time decision")
    event = durable[0]
    if (
        event.get("instrument_name") != TARGET_INSTRUMENT
        or event.get("mission_id") != MISSION010_ID
        or event.get("sequence_continuity_status") != "CONTIGUOUS"
        or event.get("change_id") != snapshot.get("book_change_id")
        or event.get("prev_change_id") != market_quality.get("snapshot_change_id")
        or event.get("paper_decision", {}).get("decision") != "NO_TRADE"
        or event.get("paper_decision", {}).get("source_identity_sha256")
        != snapshot.get("source_identity")
    ):
        raise ValueError("Mission010 durable decision does not bind its accepted quote event")

    journal_path = evidence_dir / "paper-journal.sqlite3"
    journal_uri = f"file:{journal_path.as_posix()}?mode=ro"
    with sqlite3.connect(journal_uri, uri=True) as connection:
        connection.execute("PRAGMA query_only=ON")
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Mission010 paper journal integrity check failed")
        rows = connection.execute(
            "SELECT event_type, record_json, event_hash FROM paper_events ORDER BY sequence"
        ).fetchall()
    if len(rows) != 2 or rows[-1][0] != "PAPER_DECISION":
        raise ValueError("Mission010 paper journal does not contain its expected decision event")
    journal_record = json.loads(rows[-1][1])
    journal_payload = journal_record.get("payload", {})
    if (
        journal_payload.get("action") != "NO_TRADE"
        or journal_payload.get("reason_code") != "NO_INDEPENDENT_STRATEGY_SIGNAL"
        or journal_payload.get("quote_id") != event.get("paper_decision", {}).get("quote_id")
        or rows[-1][2] != decision.get("decision_event_sha256")
    ):
        raise ValueError("Mission010 journal decision does not reconcile to the closeout receipt")

    entry_timestamp = _parse_utc(snapshot.get("book_venue_timestamp_utc"), "venue quote time")
    local_received = _parse_utc(snapshot.get("book_local_received_at_utc"), "local receive time")
    processing_time = _parse_utc(freshness.get("evaluation_timestamp_utc"), "evaluation time")
    expiry = _parse_utc(selected.get("expiry_utc"), "instrument expiry")
    selection_cutoff = _parse_utc(freeze.get("selection_cutoff_utc"), "selection cutoff")
    freeze_time = _parse_utc(freeze.get("frozen_at_utc"), "candidate freeze time")
    forward = _decimal(freeze.get("forward_index_usdc_per_eth"), "selection index")
    threshold = _decimal(freeze.get("threshold_usdc_per_eth"), "selection threshold")
    strike = _decimal(selected.get("strike_usdc_per_eth"), "strike")
    if (
        threshold != forward * Decimal("1.05")
        or strike < threshold
        or freeze.get("eligible_call_count", 0) <= 0
        or not selection_cutoff <= freeze_time < entry_timestamp
        or not entry_timestamp <= local_received <= processing_time < expiry
    ):
        raise ValueError("Mission010 entry quote contains invalid or post-expiry timestamps")

    multiplier = _decimal(selected.get("contract_size_eth_per_contract"), "contract multiplier")
    quantity_eth = _decimal(
        closeout.get("economic_diagnostic", {}).get("minimum_executable_quantity_eth"),
        "minimum quantity",
    )
    quantity_contracts = quantity_eth / multiplier
    ask = _decimal(snapshot.get("book_best_ask_usdc_per_eth"), "best ask")
    ask_depth = _decimal(snapshot.get("book_best_ask_depth_eth"), "best ask depth")
    entry_debit = ask * quantity_eth
    tick_size = _decimal(selected.get("tick_size_usdc_per_eth"), "effective tick")
    tick_steps = selected.get("tick_steps")
    if (
        multiplier != Decimal("1.0")
        or tick_size <= 0
        or type(tick_steps) is not list
        or len(tick_steps) != 1
        or _decimal(tick_steps[0].get("above_price"), "tick threshold") != Decimal("50")
        or _decimal(tick_steps[0].get("tick_size"), "upper tick") != Decimal("1.0")
        or ask >= Decimal("50")
        or quantity_eth != _decimal(selected.get("minimum_quantity_eth"), "instrument minimum")
        or _decimal(selected.get("quantity_increment_eth"), "quantity increment") <= 0
        or quantity_eth % _decimal(selected.get("quantity_increment_eth"), "quantity increment")
        != 0
        or ask_depth < quantity_eth
        or ask <= 0
    ):
        raise ValueError("Mission010 quote lacks minimum-size executable ask depth or valid terms")

    risk_fee = _decimal(decision.get("risk", {}).get("entry_fee_usdc"), "entry fee scenario")
    quote = FrozenEthUsdcEntryQuote(
        instrument_name=TARGET_INSTRUMENT,
        product_family="ETH_LINEAR_USDC_OPTIONS",
        index_name=ETH_USDC_DELIVERY_INDEX,
        settlement_currency="USDC",
        expiration_timestamp_ms=int(expiry.timestamp() * 1000),
        option_side="call",
        strike_usdc_per_eth=Decimal("2450"),
        contract_multiplier_eth=multiplier,
        quantity_contracts=quantity_contracts,
        entry_timestamp_utc=entry_timestamp,
        entry_debit_usdc=entry_debit,
        entry_fees_usdc=risk_fee,
        settlement_fees_usdc=None,
        other_costs_usdc=Decimal("0"),
        quote_sha256=artifact_hashes["first-eligible-event-snapshot.json"],
        instrument_metadata_sha256=artifact_hashes["selected-instrument.json"],
    )
    return Mission010QuoteEvidence(
        quote=quote,
        summary={
            "instrument_name": TARGET_INSTRUMENT,
            "instrument_id": selected["instrument_id"],
            "strike_usdc_per_eth": "2450",
            "expiry_utc": expiry.isoformat().replace("+00:00", "Z"),
            "selection_rule": SELECTION_RULE,
            "selection_cutoff_utc": freeze["selection_cutoff_utc"],
            "frozen_at_utc": freeze["frozen_at_utc"],
            "eligible_call_count": freeze["eligible_call_count"],
            "index_reference_usdc_per_eth": str(forward),
            "selection_threshold_usdc_per_eth": str(threshold),
            "instrument_universe_payload_retained": False,
            "quote_venue_timestamp_utc": entry_timestamp.isoformat().replace("+00:00", "Z"),
            "quote_local_received_at_utc": local_received.isoformat().replace("+00:00", "Z"),
            "quote_processing_timestamp_utc": processing_time.isoformat().replace("+00:00", "Z"),
            "ask_usdc_per_eth": str(ask),
            "displayed_ask_depth_eth": str(ask_depth),
            "quantity_eth": str(quantity_eth),
            "quantity_contracts": str(quantity_contracts),
            "contract_multiplier_eth_per_contract": str(multiplier),
            "effective_tick_usdc_per_eth": str(tick_size),
            "entry_debit_scenario_usdc": str(entry_debit),
            "entry_fee_risk_scenario_usdc": str(risk_fee),
            "effective_fee_status": decision.get("risk", {}).get("effective_fee_status"),
            "fee_assumption": decision.get("risk", {}).get("fee_effectivity"),
            "market_quality": market_quality.get("verdict"),
            "event_age_ms": freshness.get("final_event_age_ms"),
            "event_age_with_uncertainty_ms": event_age_with_uncertainty,
            "sequence_continuity": freshness.get("sequence_continuity_status"),
            "change_id": event.get("change_id"),
            "prev_change_id": event.get("prev_change_id"),
            "raw_payload_capture_enabled": snapshot.get("raw_response_capture_enabled"),
            "source_identity_sha256": snapshot.get("source_identity"),
            "event_payload_sha256": event.get("event_payload_sha256"),
            "snapshot_receipt_sha256": artifact_hashes["first-eligible-event-snapshot.json"],
            "instrument_receipt_sha256": artifact_hashes["selected-instrument.json"],
            "candidate_freeze_receipt_sha256": artifact_hashes["candidate-freeze.json"],
            "journal_file_sha256": artifact_hashes["paper-journal.sqlite3"],
            "journal_event_sha256": rows[-1][2],
            "paper_decision": "NO_TRADE",
            "paper_fill_count": 0,
            "mission010_artifact_hashes": artifact_hashes,
        },
    )


def run_one_public_observation(
    *,
    evidence_dir: Path = DEFAULT_MISSION010_EVIDENCE,
    output_dir: Path = DEFAULT_OUTPUT,
    now_utc: datetime | None = None,
    client: Any | None = None,
) -> dict[str, Any]:
    """Reserve and make the mission's single public GET; never retry or settle a journal."""
    now = _parse_utc(now_utc or datetime.now(UTC), "current UTC time", allow_datetime=True)
    if now <= TARGET_EXPIRY:
        raise RuntimeError("public GET is prohibited until strictly after target expiry")
    if now >= AUTHORIZATION_EXPIRY:
        raise RuntimeError("Mission 013 public authorization has expired")
    if output_dir.exists():
        raise RuntimeError("one-shot output directory already exists; refusing a duplicate request")

    evidence = load_mission010_quote_evidence(evidence_dir)
    request = build_eth_usdc_delivery_prices_get_request(
        {"index_name": ETH_USDC_DELIVERY_INDEX, "offset": 0, "count": 10}
    )
    output_dir.mkdir(parents=True, exist_ok=False)
    request_record = {
        "mission_id": MISSION_ID,
        "state": "RESERVED_SINGLE_GET_NO_RETRY",
        "authorization_expires_at_utc": AUTHORIZATION_EXPIRY.isoformat().replace("+00:00", "Z"),
        "reserved_at_utc": now.isoformat().replace("+00:00", "Z"),
        "method": request.method,
        "url": request.url,
        "url_sha256": hashlib.sha256(request.url.encode("ascii")).hexdigest(),
        "parameters": {"index_name": "eth_usdc", "offset": 0, "count": 10},
        "request_body": None,
        "timeout_seconds": ETH_USDC_DELIVERY_GET_TIMEOUT_SECONDS,
        "max_response_bytes": ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES,
        "credential_mode": "NONE",
        "retry_count": 0,
        "redirects": "DISABLED_BY_DIRECT_HTTP_CLIENT",
    }
    _write_json_exclusive(output_dir / "request-attempt-reserved.json", request_record)
    active_client = client or BoundedEthUsdcDeliveryPricesGetClient()
    report: dict[str, Any] = {
        "mission_id": MISSION_ID,
        "classification": "SOURCE_INCOMPLETE",
        "use_boundary": "ENGINEERING_DIAGNOSTIC_ONLY",
        "protected_date_range_status": "UNKNOWN; QUARANTINED; NO M033/OOS READ",
        "mission010_entry": evidence.summary,
        "request": request_record,
        "paper_journal_mutated": False,
        "real_fill": False,
        "strategy_or_pstar_created": False,
    }
    try:
        raw: EthUsdcHttpGetResponse = active_client.get(
            request,
            timeout_seconds=ETH_USDC_DELIVERY_GET_TIMEOUT_SECONDS,
            max_response_bytes=ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES,
        )
    except Exception as exc:  # One failed transport consumes the authorization.
        report["classification"] = "BLOCKED"
        report["request_error"] = f"{type(exc).__name__}: {exc}"
        report["stop_reason"] = "single public GET failed; no retry"
        _write_json(output_dir / "diagnostic-receipt.json", report)
        return report

    if len(raw.body) <= ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES:
        (output_dir / "delivery-response.bin").write_bytes(raw.body)
    report["http_response"] = {
        "http_status": raw.http_status,
        "response_bytes": len(raw.body),
        "response_sha256": hashlib.sha256(raw.body).hexdigest(),
        "request_started_utc": raw.request_started_utc.isoformat().replace("+00:00", "Z"),
        "response_received_utc": raw.response_received_utc.isoformat().replace("+00:00", "Z"),
        "safe_headers": {
            name: value
            for name, value in raw.headers
            if name in {"content-type", "content-length", "date", "content-encoding"}
        },
    }
    if raw.request_started_utc < TARGET_EXPIRY:
        report["classification"] = "SOURCE_INCOMPLETE"
        report["stop_reason"] = "GET request began before target expiry; no join attempted"
    elif len(raw.body) > ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES:
        report["classification"] = "SOURCE_INCOMPLETE"
        report["stop_reason"] = "response exceeded 1 MiB; body not retained; no retry"
    elif raw.http_status != 200:
        report["classification"] = "BLOCKED"
        report["stop_reason"] = f"HTTP {raw.http_status}; no retry"
    else:
        try:
            page = parse_eth_usdc_delivery_prices_get_response(request, raw)
            report["delivery_page"] = {
                "response_id_present": page.response_id_present,
                "response_id": page.response_id,
                "records_total": page.records_total,
                "offset": page.offset,
                "count": page.count,
                "next_offset": page.next_offset,
                "has_more": page.has_more,
                "rows": [
                    {
                        "date": row.event_date.isoformat(),
                        "delivery_price_usdc_per_eth": str(row.delivery_price_usdc_per_eth),
                    }
                    for row in page.rows
                ],
                "request_url_sha256": page.request_url_sha256,
                "response_sha256": page.response_sha256,
            }
            matching = [row for row in page.rows if row.event_date == TARGET_EXPIRY.date()]
            if len(matching) != 1:
                report["classification"] = "OUTCOME_PENDING"
                report["stop_reason"] = "exact 2026-11-06 delivery date absent; no retry"
            else:
                diagnostic = join_eth_usdc_expiry_page_diagnostic(evidence.quote, page)
                report["classification"] = "REAL_SOURCE_JOIN_VERIFIED"
                report["diagnostic"] = _diagnostic_to_dict(diagnostic)
                report["disposition"] = (
                    "DIAGNOSTIC_ONLY; no paper position, no journal settlement, "
                    "no strategy or Alpha claim"
                )
        except (EthUsdcDeliveryPriceError, ValueError, TypeError) as exc:
            report["classification"] = "SOURCE_INCOMPLETE"
            report["stop_reason"] = f"{type(exc).__name__}: {exc}"

    _write_json(output_dir / "diagnostic-receipt.json", report)
    return report


def _diagnostic_to_dict(value: EthUsdcExpiryJoinDiagnostic) -> dict[str, Any]:
    return {
        "instrument_name": value.instrument_name,
        "expiry_utc": value.expiry_utc.isoformat().replace("+00:00", "Z"),
        "settlement_price_usdc_per_eth": str(value.settlement_price_usdc_per_eth),
        "gross_payoff_usdc": str(value.gross_payoff_usdc),
        "entry_debit_usdc": str(value.entry_debit_usdc),
        "entry_fees_usdc": str(value.entry_fees_usdc),
        "settlement_fees_usdc": (
            None if value.settlement_fees_usdc is None else str(value.settlement_fees_usdc)
        ),
        "other_costs_usdc": str(value.other_costs_usdc),
        "fees_and_other_costs_usdc": (
            None
            if value.fees_and_other_costs_usdc is None
            else str(value.fees_and_other_costs_usdc)
        ),
        "pnl_after_known_costs_usdc": str(value.pnl_after_known_costs_usdc),
        "scenario_net_pnl_usdc": (
            None if value.scenario_net_pnl_usdc is None else str(value.scenario_net_pnl_usdc)
        ),
        "fee_scenario_status": value.fee_scenario_status,
        "outcome_available_at_utc": value.outcome_available_at_utc.isoformat().replace(
            "+00:00", "Z"
        ),
        "quote_sha256": value.quote_sha256,
        "instrument_metadata_sha256": value.instrument_metadata_sha256,
        "response_sha256": value.response_sha256,
        "evidence_class": value.evidence_class,
    }


def run_prospective_causal_settlement(
    *,
    capture_dir: Path = DEFAULT_MISSION_001_CAPTURE,
    output_dir: Path = DEFAULT_MISSION_001_OUTCOME,
    now_utc: datetime | None = None,
    dispatch_time_utc: datetime | None = None,
    allow_fixture_evidence: bool = False,
    client: Any | None = None,
) -> dict[str, Any]:
    """Use the Mission 001 grant for at most one post-expiry delivery GET."""
    now = _parse_utc(now_utc or datetime.now(UTC), "current UTC time", allow_datetime=True)
    if output_dir.resolve() == ROOT or ROOT in output_dir.resolve().parents:
        raise ValueError("Mission 001 settlement evidence must be outside the repository")
    if output_dir.exists():
        raise RuntimeError("Mission 001 one-shot output directory exists; refusing a duplicate GET")
    evidence = load_prospective_causal_quote_evidence(
        capture_dir,
        allow_fixture=allow_fixture_evidence,
    )
    expiry = eth_usdc_daily_expiry_utc(evidence.quote.expiration_timestamp_ms)
    if now <= expiry:
        raise RuntimeError("Mission 001 delivery GET is prohibited until strictly after instrument expiry")
    if now >= MISSION_001_AUTHORIZATION_EXPIRY:
        raise RuntimeError("Mission 001 public authorization has expired")

    request = build_eth_usdc_delivery_prices_get_request(
        {"index_name": ETH_USDC_DELIVERY_INDEX, "offset": 0, "count": 10}
    )
    output_dir.mkdir(parents=True, exist_ok=False)
    request_record = {
        "mission_id": MISSION_001_ID,
        "state": "RESERVED_SINGLE_GET_NO_RETRY",
        "authorization_expires_at_utc": MISSION_001_AUTHORIZATION_EXPIRY.isoformat().replace("+00:00", "Z"),
        "reserved_at_utc": now.isoformat().replace("+00:00", "Z"),
        "target_expiry_utc": expiry.isoformat().replace("+00:00", "Z"),
        "method": request.method,
        "url": request.url,
        "url_sha256": hashlib.sha256(request.url.encode("ascii")).hexdigest(),
        "parameters": {"index_name": "eth_usdc", "offset": 0, "count": 10},
        "request_body": None,
        "timeout_seconds": ETH_USDC_DELIVERY_GET_TIMEOUT_SECONDS,
        "max_response_bytes": ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES,
        "credential_mode": "NONE",
        "retry_count": 0,
        "redirects": "DISABLED_BY_DIRECT_HTTP_CLIENT",
    }
    _write_json_exclusive(output_dir / "request-attempt-reserved.json", request_record)
    active_client = client or BoundedEthUsdcDeliveryPricesGetClient()
    report: dict[str, Any] = {
        "mission_id": MISSION_001_ID,
        "classification": "OUTCOME_PENDING",
        "scientific_classification": "ENGINEERING_DIAGNOSTIC_ONLY",
        "transport_provenance": evidence.summary["transport_provenance"],
        "public_get_transport": "INJECTED_FIXTURE" if client is not None else "DIRECT_PUBLIC_HTTP",
        "quote": evidence.summary,
        "request": request_record,
        "paper_journal_mutated": False,
        "real_fill": False,
        "synthetic_fill": False,
        "p_forecast_created": False,
        "h1_evaluation": False,
        "m033_oos_access": False,
    }
    dispatch_at = _parse_utc(
        dispatch_time_utc or datetime.now(UTC),
        "request dispatch time",
        allow_datetime=True,
    )
    if dispatch_at <= expiry:
        report["classification"] = "OUTCOME_PENDING"
        report["stop_reason"] = "dispatch-time guard reached before strict post-expiry; no GET"
        report["dispatch_guard_utc"] = dispatch_at.isoformat().replace("+00:00", "Z")
        _write_json(output_dir / "diagnostic-receipt.json", report)
        return report
    if dispatch_at >= MISSION_001_AUTHORIZATION_EXPIRY:
        report["classification"] = "BLOCKED"
        report["stop_reason"] = "dispatch-time guard reached authorization expiry; no GET"
        report["dispatch_guard_utc"] = dispatch_at.isoformat().replace("+00:00", "Z")
        _write_json(output_dir / "diagnostic-receipt.json", report)
        return report
    report["dispatch_guard_utc"] = dispatch_at.isoformat().replace("+00:00", "Z")
    try:
        raw: EthUsdcHttpGetResponse = active_client.get(
            request,
            timeout_seconds=ETH_USDC_DELIVERY_GET_TIMEOUT_SECONDS,
            max_response_bytes=ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES,
        )
    except Exception as exc:
        report["classification"] = "BLOCKED"
        report["request_error"] = f"{type(exc).__name__}: {exc}"
        report["stop_reason"] = "single public GET failed; no retry"
        _write_json(output_dir / "diagnostic-receipt.json", report)
        return report

    report["http_response"] = {
        "http_status": raw.http_status,
        "response_bytes": len(raw.body),
        "response_sha256": hashlib.sha256(raw.body).hexdigest(),
        "request_started_utc": raw.request_started_utc.isoformat().replace("+00:00", "Z"),
        "response_received_utc": raw.response_received_utc.isoformat().replace("+00:00", "Z"),
        "safe_headers": {
            name: value
            for name, value in raw.headers
            if name in {"content-type", "content-length", "date", "content-encoding"}
        },
    }
    if raw.body and len(raw.body) <= ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES:
        (output_dir / "delivery-response.bin").write_bytes(raw.body)
    if raw.request_started_utc <= expiry:
        report["classification"] = "OUTCOME_PENDING"
        report["stop_reason"] = "delivery GET began at or before expiry; no retry"
    elif len(raw.body) > ETH_USDC_DELIVERY_MAX_RESPONSE_BYTES:
        report["classification"] = "SOURCE_INCOMPLETE"
        report["stop_reason"] = "response exceeded 1 MiB; no retry"
    elif raw.http_status != 200:
        report["classification"] = "BLOCKED"
        report["stop_reason"] = f"HTTP {raw.http_status}; no retry"
    else:
        try:
            page = parse_eth_usdc_delivery_prices_get_response(request, raw)
            report["delivery_page"] = {
                "response_id_present": page.response_id_present,
                "response_id": page.response_id,
                "records_total": page.records_total,
                "offset": page.offset,
                "count": page.count,
                "next_offset": page.next_offset,
                "has_more": page.has_more,
                "rows": [
                    {
                        "date": row.event_date.isoformat(),
                        "delivery_price_usdc_per_eth": str(row.delivery_price_usdc_per_eth),
                    }
                    for row in page.rows
                ],
                "request_url_sha256": page.request_url_sha256,
                "response_sha256": page.response_sha256,
            }
            matching = [row for row in page.rows if row.event_date == expiry.date()]
            if len(matching) != 1:
                report["classification"] = "OUTCOME_PENDING"
                report["stop_reason"] = "exact target delivery date absent; no retry"
            else:
                diagnostic = join_eth_usdc_expiry_page_diagnostic(evidence.quote, page)
                report["classification"] = (
                    "SYNTHETIC_FIXTURE_JOIN_VERIFIED"
                    if client is not None or evidence.summary["transport_provenance"] != "DIRECT_PUBLIC"
                    else "REAL_SOURCE_JOIN_VERIFIED"
                )
                report["diagnostic"] = _diagnostic_to_dict(diagnostic)
                report["disposition"] = (
                    "ENGINEERING_DIAGNOSTIC_ONLY; one causal quote/outcome join; "
                    "no position fill, no P forecast, no H1 or OOS promotion"
                )
        except (EthUsdcDeliveryPriceError, ValueError, TypeError) as exc:
            report["classification"] = "SOURCE_INCOMPLETE"
            report["stop_reason"] = f"{type(exc).__name__}: {exc}"
    _write_json(output_dir / "diagnostic-receipt.json", report)
    return report


def _decode_json(body: bytes, label: str) -> dict[str, Any]:
    try:
        value = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} is not valid UTF-8 JSON") from exc
    if type(value) is not dict:
        raise ValueError(f"{label} must be a JSON object")
    return value


def _parse_utc(value: object, label: str, *, allow_datetime: bool = False) -> datetime:
    if allow_datetime and type(value) is datetime:
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"{label} is malformed") from exc
    else:
        raise ValueError(f"{label} must be UTC timestamp text")
    if (
        parsed.tzinfo is None
        or parsed.utcoffset() is None
        or parsed.utcoffset().total_seconds() != 0
    ):
        raise ValueError(f"{label} must be timezone-aware UTC")
    return parsed.astimezone(UTC)


def _decimal(value: object, label: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{label} is not a Decimal value") from exc
    if not parsed.is_finite():
        raise ValueError(f"{label} must be finite")
    return parsed


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True, default=_json_default) + "\n", encoding="utf-8"
    )


def _write_json_exclusive(path: Path, value: dict[str, Any]) -> None:
    encoded = json.dumps(value, indent=2, sort_keys=True, default=_json_default) + "\n"
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(encoded)
        stream.flush()


def _json_default(value: object) -> str:
    if isinstance(value, (Decimal, datetime, date)):
        if isinstance(value, datetime):
            return value.isoformat().replace("+00:00", "Z")
        return value.isoformat() if isinstance(value, date) else str(value)
    raise TypeError(f"cannot serialize {type(value).__name__}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--prospective-causal-settlement",
        action="store_true",
        help="run the separately authorized Mission 001 post-expiry diagnostic",
    )
    parser.add_argument("--capture-dir", type=Path, default=DEFAULT_MISSION_001_CAPTURE)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_MISSION_001_OUTCOME)
    parser.add_argument(
        "--confirm-owner-authorized-prospective-causal-capture-001",
        action="store_true",
        help="confirm the exact Mission 001 owner authorization",
    )
    parser.add_argument(
        "--run-one-public-get",
        action="store_true",
        help="explicitly invoke the single bounded public delivery GET",
    )
    raw_args = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(raw_args)
    try:
        if args.prospective_causal_settlement:
            if not args.confirm_owner_authorized_prospective_causal_capture_001:
                raise ValueError("the distinct Mission 001 owner authorization must be explicitly confirmed")
            if not args.run_one_public_get:
                raise ValueError("Mission 001 settlement requires explicit --run-one-public-get invocation")
            report = run_prospective_causal_settlement(
                capture_dir=args.capture_dir,
                output_dir=args.output_dir,
            )
            print(f"MISSION 001 SETTLEMENT: {report['classification']}")
            print(f"Evidence: {args.output_dir}")
            return 0 if report["classification"] == "REAL_SOURCE_JOIN_VERIFIED" else 1
        if raw_args:
            parser.error("Mission 013 uses its legacy no-argument invocation")
        report = run_one_public_observation()
    except (RuntimeError, ValueError, OSError) as exc:
        label = "MISSION 001 SETTLEMENT NOT RUN" if args.prospective_causal_settlement else "MISSION 013 NOT RUN"
        print(f"{label}: {type(exc).__name__}: {exc}")
        return 2
    print(f"MISSION 013: {report['classification']}")
    print(f"Evidence: {DEFAULT_OUTPUT}")
    return 0 if report["classification"] == "REAL_SOURCE_JOIN_VERIFIED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
