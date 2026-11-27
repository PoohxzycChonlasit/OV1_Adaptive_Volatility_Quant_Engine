"""Reproduce the bounded, offline ETH_USDC minimum-size cost sensitivity."""

from __future__ import annotations

import csv
import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ov1.execution.eth_usdc_options_paper import (  # noqa: E402
    EthUsdcFeePolicy,
    standard_fee_policy,
)
from ov1.market.deribit.eth_usdc_options import EthUsdcInstrument  # noqa: E402

SOURCE_RAW_RELATIVE = "raw/004_exact_instrument.raw"
D = Decimal


def _text(value: Decimal) -> str:
    return format(value, "f")


def _sum(values: list[Decimal]) -> Decimal:
    return sum(values, D("0"))


def _source_hash_from_manifest(manifest_path: Path, relative_path: str) -> str:
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        digest, separator, path = line.partition("  ")
        normalized_path = path.replace("\\", "/")
        if separator and normalized_path.endswith("/" + relative_path):
            return digest
    raise ValueError(f"source manifest lacks {relative_path}")


def _load_inputs(
    root: Path,
) -> tuple[dict[str, Any], EthUsdcInstrument, EthUsdcFeePolicy, str, str]:
    mission_dir = root / "evidence/OV1-001/OV1_ETH_USDC_MINIMUM_SIZE_FEE_AND_RISK_SENSITIVITY_001"
    source_dir = root / "evidence/OV1-001/OV1_ETH_USDC_PRIMARY_CONTRACT_AND_FEE_SOURCE_CAPTURE_001"
    source_raw = source_dir / SOURCE_RAW_RELATIVE
    source_manifest = source_dir / "SHA256SUMS.txt"
    prereg_path = mission_dir / "preregistration.json"
    prereg_bytes = prereg_path.read_bytes()
    prereg = json.loads(prereg_bytes.decode("utf-8-sig"))
    source_bytes = source_raw.read_bytes()
    source_hash = hashlib.sha256(source_bytes).hexdigest()
    expected_source_hash = _source_hash_from_manifest(source_manifest, SOURCE_RAW_RELATIVE)
    if source_hash != expected_source_hash:
        raise ValueError("exact-instrument raw bytes do not match the existing SHA-256 manifest")
    payload = json.loads(source_bytes.decode("utf-8"), parse_float=D)
    row = payload.get("result")
    instrument = EthUsdcInstrument.from_api(row)
    policy = standard_fee_policy(instrument)

    if prereg.get("phase") != "PREREGISTERED_BEFORE_CALCULATION":
        raise ValueError("scenario preregistration phase is not frozen")
    if prereg.get("scientific_boundaries", {}).get("network_requests") != 0:
        raise ValueError("network request allowance is not zero")
    if prereg.get("scientific_boundaries", {}).get("websocket_sessions") != 0:
        raise ValueError("WebSocket allowance is not zero")
    if instrument.instrument_name != prereg["contract_inputs"]["exact_admitted_instrument"]:
        raise ValueError("captured instrument identity differs from the preregistration")
    return prereg, instrument, policy, source_hash, hashlib.sha256(prereg_bytes).hexdigest()


def _fee(
    policy: EthUsdcFeePolicy,
    instrument: EthUsdcInstrument,
    *,
    index_price: Decimal,
    quantity_eth: Decimal,
    premium: Decimal,
) -> Decimal:
    if premium <= 0:
        return D("0")
    quantity_contracts = quantity_eth / instrument.contract_size_eth_per_contract
    return cast(
        Decimal,
        policy.fee(
            index_price=index_price,
            quantity_contracts=quantity_contracts,
            contract_size_eth_per_contract=instrument.contract_size_eth_per_contract,
            option_premium_usdc_per_eth=premium,
        ),
    )


def _leg_economics(
    *,
    option_type: str,
    ask: Decimal,
    quantity_eth: Decimal,
    entry_index: Decimal,
    instrument: EthUsdcInstrument,
    policy: EthUsdcFeePolicy,
) -> dict[str, Decimal | str]:
    tick = instrument.effective_tick(ask)
    if not instrument.price_is_on_tick(ask):
        raise ValueError(f"synthetic ask {ask} violates the captured tick rules")
    stressed_fill = ask + tick
    if not instrument.price_is_on_tick(stressed_fill):
        raise ValueError(f"stressed entry price {stressed_fill} violates the captured tick rules")
    ask_debit = ask * quantity_eth
    adverse_execution_cost = tick * quantity_eth
    entry_fee = _fee(
        policy,
        instrument,
        index_price=entry_index,
        quantity_eth=quantity_eth,
        premium=stressed_fill,
    )
    maximum_loss = ask_debit + adverse_execution_cost + entry_fee
    risk_reserve = tick * quantity_eth
    risk_load = maximum_loss + risk_reserve
    return {
        "option_type": option_type,
        "ask_usdc_per_eth": ask,
        "effective_tick_usdc_per_eth": tick,
        "quantity_eth": quantity_eth,
        "quantity_contracts": quantity_eth / instrument.contract_size_eth_per_contract,
        "ask_debit_usdc": ask_debit,
        "adverse_execution_cost_usdc": adverse_execution_cost,
        "stressed_entry_fill_usdc_per_eth": stressed_fill,
        "entry_fee_usdc": entry_fee,
        "maximum_loss_usdc": maximum_loss,
        "risk_reserve_usdc": risk_reserve,
        "risk_load_usdc": risk_load,
    }


def _decimal_dict(values: dict[str, Decimal | str]) -> dict[str, str]:
    return {
        key: _text(value) if isinstance(value, Decimal) else value for key, value in values.items()
    }


def _build_cases(
    premiums: list[Decimal],
    quantity_eth: Decimal,
    entry_index: Decimal,
    instrument: EthUsdcInstrument,
    policy: EthUsdcFeePolicy,
) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for option_type in ("CALL", "PUT"):
        for premium in premiums:
            legs = [
                _leg_economics(
                    option_type=option_type,
                    ask=premium,
                    quantity_eth=quantity_eth,
                    entry_index=entry_index,
                    instrument=instrument,
                    policy=policy,
                )
            ]
            cases.append(
                {
                    "scenario_id": f"{option_type}_{_text(premium)}",
                    "structure": option_type,
                    "legs": legs,
                }
            )
    for call_ask in premiums:
        for put_ask in premiums:
            legs = [
                _leg_economics(
                    option_type="CALL",
                    ask=call_ask,
                    quantity_eth=quantity_eth,
                    entry_index=entry_index,
                    instrument=instrument,
                    policy=policy,
                ),
                _leg_economics(
                    option_type="PUT",
                    ask=put_ask,
                    quantity_eth=quantity_eth,
                    entry_index=entry_index,
                    instrument=instrument,
                    policy=policy,
                ),
            ]
            cases.append(
                {
                    "scenario_id": f"STRADDLE_C{_text(call_ask)}_P{_text(put_ask)}",
                    "structure": "STRADDLE",
                    "legs": legs,
                }
            )
    return cases


def _entry_rows(
    cases: list[dict[str, Any]], initial_cash: Decimal, risk_cap: Decimal
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for case in cases:
        legs = case["legs"]
        ask_debit = _sum([leg["ask_debit_usdc"] for leg in legs])
        adverse = _sum([leg["adverse_execution_cost_usdc"] for leg in legs])
        fees = _sum([leg["entry_fee_usdc"] for leg in legs])
        reserve = _sum([leg["risk_reserve_usdc"] for leg in legs])
        max_loss = ask_debit + adverse + fees
        risk_load = max_loss + reserve
        cash_after_entry = initial_cash - max_loss
        rows.append(
            {
                "scenario_id": case["scenario_id"],
                "structure": case["structure"],
                "legs": [_decimal_dict(leg) for leg in legs],
                "displayed_ask_debit_usdc": _text(ask_debit),
                "adverse_entry_execution_cost_usdc": _text(adverse),
                "published_standard_taker_entry_fee_scenario_usdc": _text(fees),
                "entry_cash_debit_and_otm_maximum_loss_usdc": _text(max_loss),
                "separate_risk_reserve_usdc_not_cash_debit": _text(reserve),
                "existing_aggregate_risk_usdc": "0",
                "aggregate_risk_load_usdc": _text(risk_load),
                "aggregate_risk_cap_usdc": _text(risk_cap),
                "risk_headroom_usdc": _text(risk_cap - risk_load),
                "cash_after_entry_usdc": _text(cash_after_entry),
                "scenario_risk_pass": risk_load <= risk_cap,
                "scenario_cash_pass": cash_after_entry >= 0,
                "scenario_feasible_under_modeled_costs": risk_load <= risk_cap
                and cash_after_entry >= 0,
                "classification": "SYNTHETIC_ESTIMATE; conditional on reported fee scenario and one-tick assumptions",
            }
        )
    return rows


def _expiry_rows(
    cases: list[dict[str, Any]],
    entry_rows: list[dict[str, Any]],
    terminal_prices: list[Decimal],
    strike: Decimal,
    initial_cash: Decimal,
) -> list[dict[str, Any]]:
    entry_by_id = {row["scenario_id"]: row for row in entry_rows}
    rows: list[dict[str, Any]] = []
    for case in cases:
        entry_row = entry_by_id[case["scenario_id"]]
        for terminal in terminal_prices:
            per_leg: list[dict[str, str]] = []
            payoff_total = D("0")
            delivery_total = D("0")
            for leg in case["legs"]:
                option_type = leg["option_type"]
                quantity = leg["quantity_eth"]
                intrinsic_per_eth = (
                    max(terminal - strike, D("0"))
                    if option_type == "CALL"
                    else max(strike - terminal, D("0"))
                )
                intrinsic = intrinsic_per_eth * quantity
                delivery_fee = (
                    min(
                        D("0.00015") * terminal * quantity,
                        D("0.125") * intrinsic,
                    )
                    if intrinsic > 0
                    else D("0")
                )
                payoff_total += intrinsic
                delivery_total += delivery_fee
                per_leg.append(
                    {
                        "option_type": option_type,
                        "intrinsic_usdc_per_eth": _text(intrinsic_per_eth),
                        "gross_intrinsic_proceeds_usdc": _text(intrinsic),
                        "delivery_fee_zero_if_daily_exemption_usdc": "0",
                        "delivery_fee_if_reported_row_applies_usdc": _text(delivery_fee),
                        "delivery_fee_is_deducted_from_proceeds": "true",
                        "additional_standalone_liability_status": "UNKNOWN",
                    }
                )
            entry_debit = D(entry_row["entry_cash_debit_and_otm_maximum_loss_usdc"])
            cash_zero_fee = initial_cash - entry_debit + payoff_total
            cash_reported_fee = initial_cash - entry_debit + payoff_total - delivery_total
            rows.append(
                {
                    "scenario_id": case["scenario_id"],
                    "structure": case["structure"],
                    "terminal_underlying_usdc_per_eth": _text(terminal),
                    "legs": per_leg,
                    "gross_intrinsic_settlement_sensitivity_usdc": _text(payoff_total),
                    "delivery_fee_zero_if_daily_exemption_usdc": "0",
                    "delivery_fee_if_reported_row_applies_usdc": _text(delivery_total),
                    "additional_standalone_liabilities": "UNKNOWN; no extra amount inferred from the reported immediate USDC cash-settlement description",
                    "cash_after_expiry_if_exemption_applies_usdc": _text(cash_zero_fee),
                    "cash_after_expiry_if_reported_delivery_row_applies_usdc": _text(
                        cash_reported_fee
                    ),
                    "net_pnl_if_exemption_applies_usdc": _text(cash_zero_fee - initial_cash),
                    "net_pnl_if_reported_delivery_row_applies_usdc": _text(
                        cash_reported_fee - initial_cash
                    ),
                    "settlement_classification": "SYNTHETIC payoff estimate; ETH daily settlement/delivery fee applicability is UNKNOWN",
                }
            )
    return rows


def _exit_rows(
    cases: list[dict[str, Any]],
    entry_rows: list[dict[str, Any]],
    impact_ticks: list[int],
    exit_index: Decimal,
    instrument: EthUsdcInstrument,
    policy: EthUsdcFeePolicy,
    initial_cash: Decimal,
) -> list[dict[str, Any]]:
    entry_by_id = {row["scenario_id"]: row for row in entry_rows}
    rows: list[dict[str, Any]] = []
    for case in cases:
        entry_row = entry_by_id[case["scenario_id"]]
        total_proceeds: dict[int, Decimal] = {ticks: D("0") for ticks in impact_ticks}
        leg_rows: dict[int, list[dict[str, str]]] = {ticks: [] for ticks in impact_ticks}
        for leg in case["legs"]:
            ask = leg["ask_usdc_per_eth"]
            quantity = leg["quantity_eth"]
            tick = instrument.effective_tick(ask)
            displayed_bid = max(ask - tick, D("0"))
            for ticks in impact_ticks:
                exit_price = max(displayed_bid - tick * ticks, D("0"))
                if exit_price > 0 and not instrument.price_is_on_tick(exit_price):
                    raise ValueError(
                        f"synthetic exit price {exit_price} violates captured tick rules"
                    )
                gross = exit_price * quantity
                exit_fee = _fee(
                    policy,
                    instrument,
                    index_price=exit_index,
                    quantity_eth=quantity,
                    premium=exit_price,
                )
                net_proceeds = gross - exit_fee
                total_proceeds[ticks] += net_proceeds
                leg_rows[ticks].append(
                    {
                        "option_type": leg["option_type"],
                        "synthetic_entry_displayed_ask_usdc_per_eth": _text(ask),
                        "synthetic_exit_displayed_bid_usdc_per_eth": _text(displayed_bid),
                        "extra_market_impact_ticks_below_bid": str(ticks),
                        "synthetic_exit_price_estimate_usdc_per_eth": _text(exit_price),
                        "gross_exit_proceeds_usdc": _text(gross),
                        "exit_taker_fee_deducted_from_proceeds_usdc": _text(exit_fee),
                        "net_exit_proceeds_usdc": _text(net_proceeds),
                    }
                )
        for ticks in impact_ticks:
            entry_debit = D(entry_row["entry_cash_debit_and_otm_maximum_loss_usdc"])
            cash_after_round_trip = initial_cash - entry_debit + total_proceeds[ticks]
            rows.append(
                {
                    "scenario_id": case["scenario_id"],
                    "structure": case["structure"],
                    "extra_market_impact_ticks_below_bid": ticks,
                    "legs": leg_rows[ticks],
                    "entry_cash_debit_usdc": _text(entry_debit),
                    "net_exit_proceeds_usdc": _text(total_proceeds[ticks]),
                    "synthetic_round_trip_pnl_usdc": _text(total_proceeds[ticks] - entry_debit),
                    "cash_after_synthetic_round_trip_usdc": _text(cash_after_round_trip),
                    "spread_treatment": "Entry bought at ask and exit sold at bid; no separate spread deduction is added",
                    "fill_status": "SYNTHETIC_ESTIMATE_ONLY; no quote touch or fill inferred",
                }
            )
    return rows


def _thresholds(
    instrument: EthUsdcInstrument,
    policy: EthUsdcFeePolicy,
    quantity_eth: Decimal,
    entry_index: Decimal,
) -> dict[str, str]:
    valid_asks = [D("0.2") * step for step in range(1, 250)]
    single_pass: list[tuple[Decimal, Decimal]] = []
    equal_straddle_pass: list[tuple[Decimal, Decimal]] = []
    for ask in valid_asks:
        leg = _leg_economics(
            option_type="CALL",
            ask=ask,
            quantity_eth=quantity_eth,
            entry_index=entry_index,
            instrument=instrument,
            policy=policy,
        )
        risk = leg["risk_load_usdc"]
        assert isinstance(risk, Decimal)
        if risk <= D("5"):
            single_pass.append((ask, risk))
            if risk * 2 <= D("5"):
                equal_straddle_pass.append((ask, risk * 2))
    if not single_pass or not equal_straddle_pass:
        raise ValueError("no admissible minimum-size threshold was found")
    single_ask, single_risk = single_pass[-1]
    equal_ask, equal_risk = equal_straddle_pass[-1]
    return {
        "single_leg_max_ask_usdc_per_eth_under_reported_standard_costs": _text(single_ask),
        "single_leg_risk_at_threshold_usdc": _text(single_risk),
        "single_leg_next_valid_tick_that_fails_usdc_per_eth": _text(single_ask + D("0.2")),
        "single_leg_next_tick_risk_load_usdc": _text(
            _leg_economics(
                option_type="CALL",
                ask=single_ask + D("0.2"),
                quantity_eth=quantity_eth,
                entry_index=entry_index,
                instrument=instrument,
                policy=policy,
            )["risk_load_usdc"]  # type: ignore[arg-type]
        ),
        "equal_premium_straddle_max_ask_per_leg_usdc_under_reported_standard_costs": _text(
            equal_ask
        ),
        "equal_premium_straddle_combined_ask_usdc_per_eth": _text(equal_ask * 2),
        "equal_premium_straddle_risk_at_threshold_usdc": _text(equal_risk),
        "equal_premium_straddle_next_valid_tick_per_leg_that_fails_usdc_per_eth": _text(
            equal_ask + D("0.2")
        ),
        "equal_premium_straddle_next_tick_risk_load_usdc": _text(
            _leg_economics(
                option_type="CALL",
                ask=equal_ask + D("0.2"),
                quantity_eth=quantity_eth,
                entry_index=entry_index,
                instrument=instrument,
                policy=policy,
            )["risk_load_usdc"]  # type: ignore[arg-type]
            * 2
        ),
        "threshold_scope": "Conditional synthetic threshold only; account-effective charges, delivery applicability, pair metadata, and maximum execution costs remain unresolved",
    }


def build_report_data(root: Path = ROOT) -> dict[str, Any]:
    """Build deterministic results from the frozen grid and existing local sources."""
    root = root.resolve()
    prereg, instrument, policy, source_hash, prereg_hash = _load_inputs(root)

    contract = prereg["contract_inputs"]
    grid = prereg["frozen_synthetic_grid"]
    account = prereg["account"]
    q_eth = D(contract["minimum_trade_amount_eth"])
    q_contracts = q_eth / instrument.contract_size_eth_per_contract
    entry_index = D(grid["entry_index_price_usdc_per_eth"])
    exit_index = D(grid["exit_cost_only_underlying_index_usdc_per_eth"])
    strike = D(grid["strike_usdc_per_eth"])
    premiums = [D(value) for value in grid["entry_ask_premium_usdc_per_eth_per_leg"]]
    terminal_prices = [
        D(value) for value in grid["hypothetical_terminal_underlying_prices_usdc_per_eth"]
    ]
    impacts = [int(value) for value in grid["exit_market_impact_stress_ticks_below_bid"]]
    initial_cash = D(account["initial_cash_usdc"])
    risk_cap = D(account["aggregate_risk_cap_usdc"])

    if q_eth != instrument.minimum_quantity_eth:
        raise ValueError(
            "preregistered minimum ETH quantity differs from captured contract metadata"
        )
    if q_eth % instrument.quantity_increment_eth != 0:
        raise ValueError("minimum ETH quantity violates the captured quantity increment")
    if q_contracts != D("0.1"):
        raise ValueError("one-ETH multiplier does not map the 0.1 ETH minimum to 0.1 contracts")
    if policy.taker_rate != D("0.0003") or policy.option_premium_cap_fraction != D("0.125"):
        raise ValueError(
            "existing ETH_USDC standard fee scenario differs from preregistered assumptions"
        )

    cases = _build_cases(premiums, q_eth, entry_index, instrument, policy)
    entry_rows = _entry_rows(cases, initial_cash, risk_cap)
    expiry_rows = _expiry_rows(cases, entry_rows, terminal_prices, strike, initial_cash)
    exit_rows = _exit_rows(cases, entry_rows, impacts, exit_index, instrument, policy, initial_cash)
    thresholds = _thresholds(instrument, policy, q_eth, entry_index)
    feasible_count = sum(1 for row in entry_rows if row["scenario_feasible_under_modeled_costs"])
    result = {
        "mission": "OV1_ETH_USDC_MINIMUM_SIZE_FEE_AND_RISK_SENSITIVITY_001",
        "classification": "OFFLINE_SYNTHETIC_ECONOMIC_FEASIBILITY_ONLY",
        "final_decision": "COST_BOUND_INSUFFICIENT",
        "final_decision_quantity_eth": "0",
        "final_decision_quantity_contracts": "0",
        "reason": "Fee minimum/rounding/account-effective charges, ETH daily delivery applicability, exact matching Put metadata, and maximum exit impact/depth are not sufficiently bounded by admissible evidence.",
        "scenario_screen": {
            "entry_cases": len(entry_rows),
            "cases_within_5_usdc_risk_cap_under_modeled_costs": feasible_count,
            "cases_exceeding_5_usdc_risk_cap_under_modeled_costs": len(entry_rows) - feasible_count,
            "all_results_are_synthetic_estimates": True,
            "no_market_or_profitability_inference": True,
        },
        "contract_and_fee_status": {
            "exact_call_contract_multiplier_eth_per_contract": _text(
                instrument.contract_size_eth_per_contract
            ),
            "exact_call_minimum_quantity_eth": _text(instrument.minimum_quantity_eth),
            "minimum_quantity_contracts": _text(q_contracts),
            "exact_call_tick_usdc_per_eth": _text(instrument.tick_size_usdc_per_eth),
            "exact_call_tick_steps": [
                {
                    "above_price_usdc_per_eth": _text(step.above_price),
                    "tick_usdc_per_eth": _text(step.tick_size),
                }
                for step in instrument.tick_steps
            ],
            "quote_and_settlement_currency": "USDC",
            "premium_denomination": "USDC per ETH",
            "published_standard_taker_fee_status": "REPORTED_STANDARD_SCENARIO; instrument taker_commission field is 0.0003",
            "account_effective_fees": "UNKNOWN",
            "daily_eth_delivery_fee_applicability": "UNKNOWN",
            "matching_put_instrument_metadata": "UNKNOWN_NOT_CAPTURED_IN_ADMISSIBLE_EXACT_INSTRUMENT_RECEIPT",
            "settlement_mechanics": "REPORTED for linear USDC product; ETH-specific fee applicability and standalone liabilities remain UNKNOWN",
        },
        "thresholds": thresholds,
        "entry_scenarios": entry_rows,
        "exit_cost_sensitivities": exit_rows,
        "expiry_sensitivities": expiry_rows,
        "hashes": {
            "preregistration_sha256_at_calculation": prereg_hash,
            "source_exact_call_raw_sha256": source_hash,
            "source_manifest_expected_hash": _source_hash_from_manifest(
                root
                / "evidence/OV1-001/OV1_ETH_USDC_PRIMARY_CONTRACT_AND_FEE_SOURCE_CAPTURE_001/SHA256SUMS.txt",
                SOURCE_RAW_RELATIVE,
            ),
        },
        "invariants": {
            "network_http_requests": 0,
            "websocket_sessions": 0,
            "protected_data_access": False,
            "initial_cash_usdc": _text(initial_cash),
            "existing_aggregate_risk_and_reserves_usdc": "0 per latest PROJECT_STATUS checkpoint",
            "aggregate_risk_cap_usdc": _text(risk_cap),
            "decision_quantity_is_zero_when_cost_bounds_are_insufficient": True,
            "maker_fill_assumed": False,
            "exit_fees_deducted_from_proceeds": True,
            "risk_reserve_is_not_cash_debit": True,
            "actual_additional_liabilities": "UNKNOWN; not set to zero for final decision",
        },
    }
    return result


def write_outputs(root: Path = ROOT) -> dict[str, Any]:
    result = build_report_data(root)
    mission_dir = root / "evidence/OV1-001/OV1_ETH_USDC_MINIMUM_SIZE_FEE_AND_RISK_SENSITIVITY_001"
    (mission_dir / "calculation_results.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    rows = result["entry_scenarios"]
    csv_path = mission_dir / "entry_risk_screen.csv"
    fields = [
        "scenario_id",
        "structure",
        "displayed_ask_debit_usdc",
        "adverse_entry_execution_cost_usdc",
        "published_standard_taker_entry_fee_scenario_usdc",
        "entry_cash_debit_and_otm_maximum_loss_usdc",
        "separate_risk_reserve_usdc_not_cash_debit",
        "aggregate_risk_load_usdc",
        "risk_headroom_usdc",
        "cash_after_entry_usdc",
        "scenario_feasible_under_modeled_costs",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row[field] for field in fields})
    return result


if __name__ == "__main__":
    output = write_outputs()
    print(
        json.dumps(
            {
                "final_decision": output["final_decision"],
                "scenario_screen": output["scenario_screen"],
                "thresholds": output["thresholds"],
            },
            indent=2,
            sort_keys=True,
        )
    )
