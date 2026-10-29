"""Independent Decimal-only feasibility arithmetic for the OV1 G3 first experiment.

This module is research-only. It has no exchange/API, account, wallet, order, or runtime
integration. When the underlying index is unknown, it uses the published option fee cap as a
conservative upper bound; it never invents a quote or converts USDT to USDC.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path
from typing import Any

D = Decimal

NAV = D("100")
RISK_FRACTION = D("0.05")
MINIMUM_QUANTITY = D("0.01")
BTC_CONTRACT_MULTIPLIER = D("1")
BTC_TICK_AT_FEASIBLE_PRICES = D("5")
ILLUSTRATIVE_RESERVE = D("0.50")
STANDARD_OPTIONS_FEE_RATE = D("0.0003")
OPTIONS_FEE_CAP = D("0.125")
USDC_LINEAR_DELIVERY_FEE_RATE = D("0.00015")


@dataclass(frozen=True, slots=True)
class PositionCost:
    hypothetical_ask_usdc_per_btc: Decimal
    execution_price_usdc_per_btc: Decimal
    quantity_contracts: Decimal
    underlying_amount_btc: Decimal
    premium_debit_usdc: Decimal
    entry_fee_usdc: Decimal
    total_entry_debit_usdc: Decimal
    worst_case_fully_paid_loss_usdc: Decimal
    risk_reserve_usdc: Decimal
    total_risk_load_usdc: Decimal
    cash_after_entry_usdc: Decimal
    risk_budget_usdc: Decimal
    cash_feasible: bool
    risk_feasible: bool
    fee_basis: str


@dataclass(frozen=True, slots=True)
class SlippageScenario:
    additional_slippage_ticks: int
    total_adverse_ticks: int
    maximum_hypothetical_ask_usdc_per_btc: Decimal | None
    execution_price_at_limit_usdc_per_btc: Decimal | None
    total_entry_debit_usdc: Decimal | None
    entry_fee_usdc: Decimal | None
    worst_case_fully_paid_loss_usdc: Decimal | None
    risk_reserve_usdc: Decimal
    total_risk_load_usdc: Decimal | None
    cash_after_entry_usdc: Decimal | None
    feasible_at_minimum_quantity: bool


def _require_decimal(name: str, value: Decimal, *, positive: bool = False) -> None:
    if type(value) is not Decimal or not value.is_finite():
        raise TypeError(f"{name} must be a finite Decimal")
    if value < 0 or (positive and value == 0):
        qualifier = "positive" if positive else "nonnegative"
        raise ValueError(f"{name} must be {qualifier}")


def option_entry_fee_usdc(
    *,
    quantity_contracts: Decimal,
    premium_usdc_per_btc: Decimal,
    index_usdc_per_btc: Decimal | None = None,
    contract_multiplier_btc: Decimal = BTC_CONTRACT_MULTIPLIER,
    standard_fee_rate: Decimal = STANDARD_OPTIONS_FEE_RATE,
    fee_cap: Decimal = OPTIONS_FEE_CAP,
) -> tuple[Decimal, str]:
    """Return standard entry fee or conservative cap-only bound, in USDC.

    The published rate/cap imply per-BTC fee=min(rate*index, cap*premium). The exact symbolic
    formula is derived from Deribit's published fee schedule. With no index observation, the
    cap term is used as a conservative bound, not represented as the actual fee.
    """

    _require_decimal("quantity_contracts", quantity_contracts, positive=True)
    _require_decimal("premium_usdc_per_btc", premium_usdc_per_btc)
    _require_decimal("contract_multiplier_btc", contract_multiplier_btc, positive=True)
    _require_decimal("standard_fee_rate", standard_fee_rate)
    _require_decimal("fee_cap", fee_cap)
    if index_usdc_per_btc is not None:
        _require_decimal("index_usdc_per_btc", index_usdc_per_btc, positive=True)
        per_btc_fee = min(
            standard_fee_rate * index_usdc_per_btc,
            fee_cap * premium_usdc_per_btc,
        )
        basis = "STANDARD_RATE_AND_PREMIUM_CAP"
    else:
        per_btc_fee = fee_cap * premium_usdc_per_btc
        basis = "CONSERVATIVE_PREMIUM_CAP_UPPER_BOUND_INDEX_UNKNOWN"
    return quantity_contracts * contract_multiplier_btc * per_btc_fee, basis


def position_cost(
    *,
    hypothetical_ask_usdc_per_btc: Decimal,
    adverse_ticks: int,
    risk_reserve_usdc: Decimal,
    index_usdc_per_btc: Decimal | None = None,
    nav_usdc: Decimal = NAV,
    risk_fraction: Decimal = RISK_FRACTION,
    quantity_contracts: Decimal = MINIMUM_QUANTITY,
    contract_multiplier_btc: Decimal = BTC_CONTRACT_MULTIPLIER,
    price_tick_usdc_per_btc: Decimal = BTC_TICK_AT_FEASIBLE_PRICES,
) -> PositionCost:
    """Compute a long option's paid debit, OTM maximum-loss path, and reserved risk load."""

    _require_decimal("hypothetical_ask_usdc_per_btc", hypothetical_ask_usdc_per_btc)
    _require_decimal("risk_reserve_usdc", risk_reserve_usdc)
    _require_decimal("nav_usdc", nav_usdc, positive=True)
    _require_decimal("risk_fraction", risk_fraction)
    _require_decimal("quantity_contracts", quantity_contracts, positive=True)
    _require_decimal("contract_multiplier_btc", contract_multiplier_btc, positive=True)
    _require_decimal("price_tick_usdc_per_btc", price_tick_usdc_per_btc, positive=True)
    if risk_fraction > 1:
        raise ValueError("risk_fraction must not exceed one")
    if type(adverse_ticks) is not int or adverse_ticks < 0:
        raise ValueError("adverse_ticks must be a nonnegative integer")

    execution_price = (
        hypothetical_ask_usdc_per_btc + D(adverse_ticks) * price_tick_usdc_per_btc
    )
    amount_btc = quantity_contracts * contract_multiplier_btc
    premium_debit = amount_btc * execution_price
    fee, fee_basis = option_entry_fee_usdc(
        quantity_contracts=quantity_contracts,
        premium_usdc_per_btc=execution_price,
        index_usdc_per_btc=index_usdc_per_btc,
        contract_multiplier_btc=contract_multiplier_btc,
    )
    total_debit = premium_debit + fee
    risk_budget = nav_usdc * risk_fraction
    risk_load = total_debit + risk_reserve_usdc
    return PositionCost(
        hypothetical_ask_usdc_per_btc=hypothetical_ask_usdc_per_btc,
        execution_price_usdc_per_btc=execution_price,
        quantity_contracts=quantity_contracts,
        underlying_amount_btc=amount_btc,
        premium_debit_usdc=premium_debit,
        entry_fee_usdc=fee,
        total_entry_debit_usdc=total_debit,
        # An OTM long expires worthless and pays no delivery fee on the worst-loss path.
        worst_case_fully_paid_loss_usdc=total_debit,
        risk_reserve_usdc=risk_reserve_usdc,
        total_risk_load_usdc=risk_load,
        cash_after_entry_usdc=nav_usdc - total_debit,
        risk_budget_usdc=risk_budget,
        cash_feasible=total_debit + risk_reserve_usdc <= nav_usdc,
        risk_feasible=risk_load <= risk_budget,
        fee_basis=fee_basis,
    )


def _floor_to_tick(value: Decimal, tick: Decimal) -> Decimal:
    return (value / tick).to_integral_value(rounding=ROUND_FLOOR) * tick


def slippage_scenario(
    *,
    additional_slippage_ticks: int,
    risk_reserve_usdc: Decimal = ILLUSTRATIVE_RESERVE,
    nav_usdc: Decimal = NAV,
    risk_fraction: Decimal = RISK_FRACTION,
    quantity_contracts: Decimal = MINIMUM_QUANTITY,
    contract_multiplier_btc: Decimal = BTC_CONTRACT_MULTIPLIER,
    price_tick_usdc_per_btc: Decimal = BTC_TICK_AT_FEASIBLE_PRICES,
    index_usdc_per_btc: Decimal | None = None,
) -> SlippageScenario:
    """Find the highest tick-valid hypothetical ask passing both risk and cash gates."""

    if type(additional_slippage_ticks) is not int or additional_slippage_ticks < 0:
        raise ValueError("additional_slippage_ticks must be a nonnegative integer")
    _require_decimal("risk_reserve_usdc", risk_reserve_usdc)
    _require_decimal("nav_usdc", nav_usdc, positive=True)
    _require_decimal("risk_fraction", risk_fraction)
    _require_decimal("quantity_contracts", quantity_contracts, positive=True)
    _require_decimal("contract_multiplier_btc", contract_multiplier_btc, positive=True)
    _require_decimal("price_tick_usdc_per_btc", price_tick_usdc_per_btc, positive=True)
    if risk_fraction > 1:
        raise ValueError("risk_fraction must not exceed one")

    risk_budget = nav_usdc * risk_fraction
    total_adverse_ticks = 1 + additional_slippage_ticks
    if risk_reserve_usdc >= risk_budget or risk_reserve_usdc >= nav_usdc:
        return SlippageScenario(
            additional_slippage_ticks=additional_slippage_ticks,
            total_adverse_ticks=total_adverse_ticks,
            maximum_hypothetical_ask_usdc_per_btc=None,
            execution_price_at_limit_usdc_per_btc=None,
            total_entry_debit_usdc=None,
            entry_fee_usdc=None,
            worst_case_fully_paid_loss_usdc=None,
            risk_reserve_usdc=risk_reserve_usdc,
            total_risk_load_usdc=None,
            cash_after_entry_usdc=None,
            feasible_at_minimum_quantity=False,
        )

    spendable_risk = risk_budget - risk_reserve_usdc
    amount_btc = quantity_contracts * contract_multiplier_btc
    # This finite bound ignores fees, so every feasible execution price is below it.
    upper_price = min(spendable_risk, nav_usdc - risk_reserve_usdc) / amount_btc
    candidate_price = _floor_to_tick(upper_price, price_tick_usdc_per_btc)
    best: PositionCost | None = None
    best_ask: Decimal | None = None
    while candidate_price >= 0:
        ask = candidate_price - D(total_adverse_ticks) * price_tick_usdc_per_btc
        if ask >= 0:
            costs = position_cost(
                hypothetical_ask_usdc_per_btc=ask,
                adverse_ticks=total_adverse_ticks,
                risk_reserve_usdc=risk_reserve_usdc,
                index_usdc_per_btc=index_usdc_per_btc,
                nav_usdc=nav_usdc,
                risk_fraction=risk_fraction,
                quantity_contracts=quantity_contracts,
                contract_multiplier_btc=contract_multiplier_btc,
                price_tick_usdc_per_btc=price_tick_usdc_per_btc,
            )
            if costs.risk_feasible and costs.cash_feasible:
                best = costs
                best_ask = ask
                break
        candidate_price -= price_tick_usdc_per_btc

    if best is None or best_ask is None:
        return SlippageScenario(
            additional_slippage_ticks=additional_slippage_ticks,
            total_adverse_ticks=total_adverse_ticks,
            maximum_hypothetical_ask_usdc_per_btc=None,
            execution_price_at_limit_usdc_per_btc=None,
            total_entry_debit_usdc=None,
            entry_fee_usdc=None,
            worst_case_fully_paid_loss_usdc=None,
            risk_reserve_usdc=risk_reserve_usdc,
            total_risk_load_usdc=None,
            cash_after_entry_usdc=None,
            feasible_at_minimum_quantity=False,
        )

    return SlippageScenario(
        additional_slippage_ticks=additional_slippage_ticks,
        total_adverse_ticks=total_adverse_ticks,
        maximum_hypothetical_ask_usdc_per_btc=best_ask,
        execution_price_at_limit_usdc_per_btc=best.execution_price_usdc_per_btc,
        total_entry_debit_usdc=best.total_entry_debit_usdc,
        entry_fee_usdc=best.entry_fee_usdc,
        worst_case_fully_paid_loss_usdc=best.worst_case_fully_paid_loss_usdc,
        risk_reserve_usdc=best.risk_reserve_usdc,
        total_risk_load_usdc=best.total_risk_load_usdc,
        cash_after_entry_usdc=best.cash_after_entry_usdc,
        feasible_at_minimum_quantity=True,
    )


def linear_usdc_delivery_fee_bound(
    *,
    quantity_contracts: Decimal,
    index_usdc_per_btc: Decimal,
    intrinsic_value_usdc_per_btc: Decimal,
    contract_multiplier_btc: Decimal = BTC_CONTRACT_MULTIPLIER,
) -> Decimal:
    """Derived ITM delivery-fee formula; zero for OTM (zero intrinsic value)."""

    _require_decimal("quantity_contracts", quantity_contracts, positive=True)
    _require_decimal("index_usdc_per_btc", index_usdc_per_btc, positive=True)
    _require_decimal("intrinsic_value_usdc_per_btc", intrinsic_value_usdc_per_btc)
    _require_decimal("contract_multiplier_btc", contract_multiplier_btc, positive=True)
    return (
        quantity_contracts
        * contract_multiplier_btc
        * min(
            USDC_LINEAR_DELIVERY_FEE_RATE * index_usdc_per_btc,
            OPTIONS_FEE_CAP * intrinsic_value_usdc_per_btc,
        )
    )


def _json_ready(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    return value


def report() -> dict[str, Any]:
    """Create a JSON-ready report for the hypothetical 100 USDC case."""

    scenarios = [
        slippage_scenario(additional_slippage_ticks=ticks) for ticks in (0, 1, 5)
    ]
    no_reserve_scenarios = [
        slippage_scenario(additional_slippage_ticks=ticks, risk_reserve_usdc=D("0"))
        for ticks in (0, 1, 5)
    ]
    return {
        "mission": "OV1_G3_EXECUTION_FIRST_AUTONOMOUS_PRODUCT_SPRINT_001",
        "experiment": "M01_100_ACCOUNT_FEASIBILITY",
        "model_scope": "RESEARCH_ONLY_NO_ACCOUNT_OR_MARKET_DATA_INPUTS",
        "contract": {
            "instrument": "Deribit BTC_USDC Linear Option",
            "minimum_quantity_contracts": str(MINIMUM_QUANTITY),
            "contract_multiplier_btc": str(BTC_CONTRACT_MULTIPLIER),
            "premium_currency": "USDC",
            "settlement_currency": "USDC",
            "tick_bands": [
                {"premium_up_to_usdc_per_btc": "1000", "tick_usdc_per_btc": "5"},
                {"premium_above_usdc_per_btc": "1000", "tick_usdc_per_btc": "20"},
            ],
            "quantity_increment_above_minimum": "UNVERIFIED_WITHOUT_CURRENT_INSTRUMENT_METADATA",
        },
        "inputs": {
            "hypothetical_nav": str(NAV),
            "currency": "USDC",
            "risk_fraction": str(RISK_FRACTION),
            "risk_budget_usdc": str(NAV * RISK_FRACTION),
            "illustrative_reserve_usdc": str(ILLUSTRATIVE_RESERVE),
            "reserve_status": "ILLUSTRATIVE_SENSITIVITY_NOT_OWNER_POLICY_OR_CALIBRATED_COST",
            "fee_rate_standard": str(STANDARD_OPTIONS_FEE_RATE),
            "fee_cap_of_option_premium": str(OPTIONS_FEE_CAP),
            "index_price": None,
            "market_quote": None,
            "fee_assumption": "CAP_ONLY_CONSERVATIVE_UPPER_BOUND_BECAUSE_INDEX_IS_UNKNOWN",
        },
        "admissible_entry_scenarios": [
            _json_ready(asdict(item)) for item in scenarios
        ],
        "zero_reserve_sensitivity": [_json_ready(asdict(item)) for item in no_reserve_scenarios],
        "delivery_fee": {
            "rate": str(USDC_LINEAR_DELIVERY_FEE_RATE),
            "cap": str(OPTIONS_FEE_CAP),
            "formula": "q * min(0.00015 * S_T, 0.125 * intrinsic_value)",
            "formula_status": "DERIVED_FROM_PUBLISHED_RATE_AND_CAP",
            "otm_expiry_delivery_fee_usdc": "0",
            "note": (
                "The ITM option delivery event does not add a second fee for its generated future."
            ),
        },
        "currency_gate": {
            "100_USDC_scenario": "MATHEMATICALLY_POSSIBLE_WITHIN_THE_SCENARIO_LIMITS",
            "100_USDT_for_USDC_instrument": (
                "NO_TRADE_CURRENCY_MISMATCH"
                "_UNLESS_USDC_NAV_IS_SEPARATELY_VERIFIED"
            ),
            "conversion": "NONE",
        },
        "conclusions": {
            "mathematically_possible": True,
            "observed_market_feasible": "UNKNOWN_NOT_ASSESSED_NO_QUOTES_OR_DEPTH",
            "positive_expectancy": "NOT_ASSESSED_NO_ADMITTED_P_OR_Q_DATA",
            "actual_account_authority": "NOT_ESTABLISHED_NO_ACCOUNT_STATE_ACCESSED",
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="write the JSON report to this path")
    args = parser.parse_args()
    rendered = json.dumps(report(), indent=2, sort_keys=True) + "\n"
    if args.output is None:
        print(rendered, end="")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
