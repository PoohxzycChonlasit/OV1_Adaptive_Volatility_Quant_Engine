"""Independent arithmetic checks for the frozen Pilot003 Window 2 receipt."""

from __future__ import annotations

import json
import hashlib
from decimal import Decimal
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
MISSION = ROOT / "evidence/OV1-001/OV1_ETH_USDC_PILOT003_WINDOW2_QUOTE_ECONOMICS_DIAGNOSTIC_001"
FREEZE = json.loads((MISSION / "window2-observation-freeze.json").read_text(encoding="utf-8"))
RECEIPT = json.loads((MISSION / "window2-quote-diagnostic.json").read_text(encoding="utf-8"))
CALL = "ETH_USDC-11NOV26-2020-C"
PUT = "ETH_USDC-11NOV26-2020-P"
SESSION = Path(
    "F:/quant/OV1_local_evidence/OV1-001/"
    "OV1_ETH_USDC_PROSPECTIVE_DATA_RECORDER_PILOT_003/sessions/"
    "20261110T173851Z-6df64a5bb0"
)


def D(value: Any) -> Decimal:
    return Decimal(str(value))


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_original_source_and_freeze_hashes_are_unchanged() -> None:
    source_hashes = RECEIPT["source_hashes"]
    assert sha256_file(SESSION / "capture-manifest.json") == source_hashes["capture_manifest_sha256"]
    assert sha256_file(SESSION / "selected-instruments.json") == source_hashes["selected_instruments_sha256"]
    assert sha256_file(
        ROOT
        / "evidence/OV1-001/OV1_ETH_USDC_PILOT003_SIBLING_WINDOW_ENTRY_REFERENCE_SCREEN_001/entry-reference-screen.json"
    ) == source_hashes["prior_sibling_screen_sha256"]
    assert sha256_file(MISSION / "window2-observation-freeze.json") == source_hashes["window2_freeze_sha256"]


def test_entry_inputs_are_causal_asof_and_iv_greek_deltas_reconcile() -> None:
    cutoffs = {"entry": D(FREEZE["entry_elapsed_seconds"]), "exit": D(FREEZE["exit_elapsed_seconds"])}
    for instrument in (CALL, PUT):
        for point in ("entry", "exit"):
            ticker = RECEIPT["option_ticker_evidence"][instrument][point]
            assert D(ticker["record"]["capture_elapsed_seconds"]) <= cutoffs[point]
            assert ticker["status"] == "OBSERVED"
        changes = RECEIPT["iv_greek_changes"][instrument]
        assert changes["quality"] == "OBSERVED_UNQUALIFIED"
        assert changes["age_bound"] == "NO_FROZEN_IV_GREEK_AGE_BOUND_IDENTIFIED"
        assert changes["independently_validated"] is False
        for field_group in ("iv", "greeks"):
            for field, values in changes[field_group].items():
                if values["entry"] is None or values["exit"] is None:
                    assert values["change"] is None
                else:
                    assert D(values["change"]) == D(values["exit"]) - D(values["entry"])

    for point in ("entry", "exit"):
        assert D(RECEIPT["direct_index"][point]["record"]["capture_elapsed_seconds"]) <= cutoffs[point]
        assert D(RECEIPT["matching_expiry_future"][point]["record"]["capture_elapsed_seconds"]) <= cutoffs[point]
    entry_index_ts = D(RECEIPT["direct_index"]["entry"]["record"]["venue_timestamp_ms"])
    call_entry_ts = D(RECEIPT["book_evidence"][CALL]["entry"]["venue_timestamp_ms"])
    assert call_entry_ts - entry_index_ts == D("1035")
    entry_future_ts = D(RECEIPT["matching_expiry_future"]["entry"]["venue_timestamp_ms"])
    assert entry_future_ts > call_entry_ts
    assert RECEIPT["matching_expiry_future"]["entry"]["embedded_index_substitution"] is False


def test_window2_identity_and_asof_records_match_frozen_selection() -> None:
    assert FREEZE["window_identity"] == RECEIPT["window_identity"] == "continuity-003/diagnostic-60m-002"
    assert FREEZE["selection_frozen_at_utc"] == "2026-11-11T10:06:16Z"
    assert FREEZE["no_outcome_quote_values_read_before_freeze"] is True
    assert FREEZE["no_network_acquisition"] is True
    assert FREEZE["frozen_expected_book_records"] == {
        "entry": {CALL: 80557, PUT: 80559},
        "exit": {CALL: 124123, PUT: 124129},
    }
    assert RECEIPT["entry_elapsed_seconds"] == FREEZE["entry_elapsed_seconds"]
    assert RECEIPT["exit_elapsed_seconds"] == FREEZE["exit_elapsed_seconds"]
    for instrument in (CALL, PUT):
        for point in ("entry", "exit"):
            book = RECEIPT["book_evidence"][instrument][point]
            assert book["record"]["record_sequence"] == FREEZE["frozen_expected_book_records"][point][instrument]
            assert len(book["record"]["raw_payload_sha256"]) == 64
            assert len(book["record"]["source_record_sha256"]) == 64
            assert D(book["record"]["capture_elapsed_seconds"]) <= D(RECEIPT[f"{point}_elapsed_seconds"])


def test_quote_only_premium_spread_depth_and_change_reconcile_independently() -> None:
    quantity = D(RECEIPT["pair"]["quantity_eth_each_leg"])
    assert quantity == D("0.1")
    assert D(RECEIPT["pair"]["contract_multiplier_eth_per_contract"]) == D("1")

    entry_debit = Decimal(0)
    exit_proceeds = Decimal(0)
    entry_spread_cost = Decimal(0)
    for instrument in (CALL, PUT):
        evidence = RECEIPT["book_evidence"][instrument]
        entry, exit_ = evidence["entry"], evidence["exit"]
        assert D(entry["best_ask_depth_eth"]) >= quantity
        assert D(exit_["best_bid_depth_eth"]) >= quantity
        ask_debit = D(entry["best_ask_usdc_per_eth"]) * quantity
        bid_proceeds = D(exit_["best_bid_usdc_per_eth"]) * quantity
        spread = (D(entry["best_ask_usdc_per_eth"]) - D(entry["best_bid_usdc_per_eth"])) * quantity
        quote = RECEIPT["per_leg_quote_scenarios"][instrument]
        assert ask_debit == D(quote["entry_ask_notional_usdc"])
        assert bid_proceeds == D(quote["exit_hypothetical_bid_proceeds_usdc"])
        assert spread == D(entry["bbo_spread_cost_for_0_1_eth_usdc"])
        assert D(evidence["bid_change_usdc_per_eth"]) == D(exit_["best_bid_usdc_per_eth"]) - D(entry["best_bid_usdc_per_eth"])
        assert D(evidence["ask_change_usdc_per_eth"]) == D(exit_["best_ask_usdc_per_eth"]) - D(entry["best_ask_usdc_per_eth"])
        entry_debit += ask_debit
        exit_proceeds += bid_proceeds
        entry_spread_cost += spread

    combined = RECEIPT["combined_economics"]
    assert entry_debit == D("3.94") == D(combined["entry_ask_debit_usdc"])
    assert exit_proceeds == D("3.58") == D(combined["hypothetical_exit_bid_proceeds_usdc"])
    assert exit_proceeds - entry_debit == D("-0.36") == D(combined["gross_quote_only_change_usdc"])
    assert entry_spread_cost == D("0.26") == D(combined["entry_bbo_spread_cost_combined_usdc"])
    assert combined["fill_inferred"] is False
    assert combined["spread_added_again_to_change"] is False


def test_fee_and_risk_scenarios_separate_cash_fees_from_non_cash_reserve() -> None:
    quantity = D(RECEIPT["pair"]["quantity_contracts_each_leg"])
    multiplier = D(RECEIPT["pair"]["contract_multiplier_eth_per_contract"])
    rate = D("0.0003")
    premium_cap = D("0.125")
    index_price = D(RECEIPT["direct_index"]["entry"]["index_price_usdc_per_eth"])
    entry_standard_fees = Decimal(0)
    entry_cap_fees = Decimal(0)
    exit_cap_fees = Decimal(0)
    total_risk = Decimal(0)
    total_reserve = Decimal(0)
    for instrument in (CALL, PUT):
        quote = RECEIPT["per_leg_quote_scenarios"][instrument]
        ask = D(quote["entry_average_ask_usdc_per_eth"])
        bid = D(quote["exit_average_bid_usdc_per_eth"])
        adverse = D(quote["entry_adverse_tick_allowance_usdc"])
        reserve = D(quote["separate_one_tick_risk_reserve_usdc"])
        standard_fee = min(rate * index_price, premium_cap * ask) * quantity * multiplier
        entry_cap = premium_cap * (ask + adverse / quantity) * quantity * multiplier
        exit_cap = premium_cap * bid * quantity * multiplier
        risk = D(quote["entry_ask_notional_usdc"]) + entry_cap + adverse + reserve
        assert standard_fee == D(quote["entry_fee_scenario_usdc"])
        assert entry_cap == D(quote["entry_fee_published_premium_cap_upper_bound_usdc"])
        assert exit_cap == D(quote["exit_fee_published_premium_cap_upper_bound_usdc"])
        assert risk == D(quote["conditional_risk_load_published_fee_cap_upper_bound_usdc"])
        entry_standard_fees += standard_fee
        entry_cap_fees += entry_cap
        exit_cap_fees += exit_cap
        total_risk += risk
        total_reserve += reserve

    combined = RECEIPT["combined_economics"]
    assert entry_standard_fees == D("0.12248580")
    assert entry_cap_fees == D("0.497500")
    assert exit_cap_fees == D("0.447500")
    assert total_risk == D("4.517500") == D(combined["fee_cap_conditional_risk_load_usdc"])
    assert total_risk - total_reserve == D("4.477500")
    assert D(combined["separate_non_cash_policy_risk_reserve_usdc"]) == total_reserve == D("0.04")
    assert D(combined["conditional_cash_after_entry_premium_and_fee_cap_usdc"]) == D("95.562500")
    assert D(combined["risk_headroom_fee_cap_scenario_usdc"]) == D("0.482500")
    assert D(combined["fee_cap_adjusted_quote_only_sensitivity_usdc"]) == D("-1.305000")
    assert combined["cash_after_reserve_is_not_reduced"] is True
    assert combined["effective_account_fees"] == "UNKNOWN"
    assert combined["published_standard_exit_fee_scenario_usdc"] is None
    assert combined["standard_fee_adjusted_quote_only_change_usdc"] is None


def test_quality_reference_and_portfolio_safety_remain_fail_closed() -> None:
    quality = RECEIPT["quality_contract"]
    assert quality["pair_temporal_quality"] == "TEMPORALLY_UNQUALIFIED"
    assert quality["observation"] == "OBSERVED_UNQUALIFIED"
    assert quality["actionability"] == "ACTIONABILITY_BLOCKED"
    assert quality["absolute_clock_confidence"] == "UNKNOWN"
    assert quality["quality_promoted"] is False
    assert RECEIPT["book_evidence"][PUT]["replay"]["sequence_replay_through_exit"] == "PASS"
    assert RECEIPT["book_evidence"][PUT]["replay"]["timestamp_regression_count_through_exit"] == 2
    assert RECEIPT["direct_index"]["entry_alignment"]["call_quote_minus_index_ms"] == 1035
    assert RECEIPT["direct_index"]["entry_alignment"]["absolute_clock_uncertainty"] == "UNKNOWN"
    assert RECEIPT["direct_index"]["exit_alignment"]["status"] == "INDEX_TIMESTAMP_AFTER_OPTION_EVENT"
    assert RECEIPT["direct_index"]["embedded_future_index_used"] is False
    assert RECEIPT["matching_expiry_future"]["entry"]["event_time_order"] == "AFTER_OPTION_EVENT_TIME"
    assert RECEIPT["matching_expiry_future"]["exit"]["event_time_order"] == "AFTER_OPTION_EVENT_TIME"
    assert RECEIPT["matching_expiry_future"]["entry"]["frozen_forward_freshness_bound"] == "UNKNOWN_NOT_SPECIFIED"
    safety = RECEIPT["safety"]
    assert safety["paper_cash_before_usdc"] == safety["paper_cash_after_usdc"] == "100"
    assert safety["aggregate_risk_before_usdc"] == safety["aggregate_risk_after_usdc"] == "0/5"
    assert safety["decision_quantity"] == "ZERO"
    assert safety["strategy_evaluations"] == safety["paper_orders"] == 0
    assert safety["exchange_orders"] == safety["fills"] == 0
    assert safety["network_requests"] == safety["websocket_sessions"] == 0
    assert safety["S1_admission"] == "PROHIBITED"
    assert safety["alpha_admission"] == "PROHIBITED"
