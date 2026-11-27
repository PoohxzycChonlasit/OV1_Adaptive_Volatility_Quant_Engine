"""Offline Deribit ETH_USDC published-fee qualification for mission 002.

This module has no network or account access and is not connected to order
execution. It classifies the published maker-fee promotion and recalculates
the existing synthetic fixture under explicit fee-role scenarios.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, localcontext
from enum import StrEnum
from pathlib import Path
from typing import Any

from ov1.execution.eth_usdc_options_paper import standard_fee_policy
from ov1.market.deribit.eth_usdc_options import EthUsdcInstrument

ZERO = Decimal("0")
BPS_DENOMINATOR = Decimal("10000")
PROMOTION_START_UTC = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
PROMOTION_END_DATE_INCLUSIVE = date(2027, 1, 31)
ELIGIBLE_BASES = frozenset({"BTC", "ETH", "SOL", "XRP", "HYPE", "AVAX", "TRX"})


class PromotionStatus(StrEnum):
    ELIGIBLE_ZERO_BPS_MAKER = "ELIGIBLE_ZERO_BPS_MAKER"
    TAKER_UNCHANGED = "TAKER_UNCHANGED"
    INSTRUMENT_CLASS_INELIGIBLE = "INSTRUMENT_CLASS_INELIGIBLE"
    UNDERLYING_INELIGIBLE = "UNDERLYING_INELIGIBLE"
    FRIDAY_EXPIRY_INELIGIBLE = "FRIDAY_EXPIRY_INELIGIBLE"
    INSTRUMENT_EXPIRED = "INSTRUMENT_EXPIRED"
    BEFORE_EFFECTIVE_TIME = "BEFORE_EFFECTIVE_TIME"
    END_TIME_UNSPECIFIED = "END_TIME_UNSPECIFIED"
    AFTER_STATED_WINDOW = "AFTER_STATED_WINDOW"


@dataclass(frozen=True, slots=True)
class PromotionDecision:
    status: PromotionStatus
    maker_fee_bps: Decimal | None
    reason: str


def classify_linear_daily_maker_promotion(
    *,
    kind: str,
    instrument_type: str,
    settlement_period: str,
    base_currency: str,
    quote_currency: str,
    settlement_currency: str,
    expiry_utc: datetime,
    liquidity_role: str,
    as_of_utc: datetime,
) -> PromotionDecision:
    """Classify the published 0-bps maker scenario without guessing end time.

    The source states an exact start instant and that the promotion runs
    "through 31 January 2027" without an end time. The final calendar date is
    therefore marked unresolved rather than silently assigned midnight.
    """
    if kind != "option":
        return PromotionDecision(
            PromotionStatus.INSTRUMENT_CLASS_INELIGIBLE, None, "The notice covers options."
        )
    if (
        instrument_type != "linear"
        or settlement_period != "day"
        or quote_currency != "USDC"
        or settlement_currency != "USDC"
    ):
        return PromotionDecision(
            PromotionStatus.INSTRUMENT_CLASS_INELIGIBLE,
            None,
            "The notice covers USDC-settled linear daily options.",
        )
    if base_currency not in ELIGIBLE_BASES:
        return PromotionDecision(
            PromotionStatus.UNDERLYING_INELIGIBLE,
            None,
            "The underlying is not in the announcement's eligible list.",
        )
    if liquidity_role not in {"maker", "taker"}:
        raise ValueError("liquidity_role must be maker or taker")
    if liquidity_role == "taker":
        return PromotionDecision(
            PromotionStatus.TAKER_UNCHANGED,
            None,
            "The announcement says taker fees are unchanged.",
        )
    if expiry_utc.tzinfo is None or expiry_utc.utcoffset() is None:
        raise ValueError("expiry_utc must be timezone-aware")
    if as_of_utc.tzinfo is None or as_of_utc.utcoffset() is None:
        raise ValueError("as_of_utc must be timezone-aware")
    expiry = expiry_utc.astimezone(UTC)
    as_of = as_of_utc.astimezone(UTC)
    if expiry <= as_of:
        return PromotionDecision(
            PromotionStatus.INSTRUMENT_EXPIRED,
            None,
            "Expired instruments are not eligible for a current fee classification.",
        )
    if expiry.weekday() == 4:
        return PromotionDecision(
            PromotionStatus.FRIDAY_EXPIRY_INELIGIBLE,
            None,
            "Friday-expiry linear options are excluded by the announcement.",
        )
    if as_of < PROMOTION_START_UTC:
        return PromotionDecision(
            PromotionStatus.BEFORE_EFFECTIVE_TIME,
            None,
            "The published start is 2026-11-05 12:00 UTC.",
        )
    if as_of.date() > PROMOTION_END_DATE_INCLUSIVE:
        return PromotionDecision(
            PromotionStatus.AFTER_STATED_WINDOW,
            None,
            "The notice only schedules the promotion through 2027-01-31.",
        )
    if as_of.date() == PROMOTION_END_DATE_INCLUSIVE:
        return PromotionDecision(
            PromotionStatus.END_TIME_UNSPECIFIED,
            None,
            "The notice gives the final date but no end time.",
        )
    return PromotionDecision(
        PromotionStatus.ELIGIBLE_ZERO_BPS_MAKER,
        ZERO,
        "Eligible USDC-settled linear option maker fee is published at 0 bps.",
    )


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)


def _equation_result(value: object) -> Decimal:
    """Read the numeric result from an existing receipt equation verbatim."""
    if type(value) not in (str, int, Decimal):
        raise ValueError("existing reconciliation value is not numeric text")
    text = str(value)
    result = text.rsplit("=", 1)[-1].strip()
    return Decimal(result)


def _fee_at_rate(
    *,
    rate_bps: Decimal,
    index_price: Decimal,
    premium_per_eth: Decimal,
    quantity_contracts: Decimal,
    contract_size_eth_per_contract: Decimal,
    premium_cap_fraction: Decimal,
) -> Decimal:
    with localcontext() as context:
        context.prec = 80
        fee_per_eth = min(
            rate_bps / BPS_DENOMINATOR * index_price,
            premium_cap_fraction * premium_per_eth,
        )
        return fee_per_eth * quantity_contracts * contract_size_eth_per_contract


def build_original_fixture_reconciliation(repo_root: Path) -> dict[str, Any]:
    """Recalculate the saved synthetic fixture and retain maker sensitivities."""
    mission001 = (
        repo_root / "evidence/OV1-001/OV1_ETH_USDC_PRIMARY_CONTRACT_AND_FEE_SOURCE_CAPTURE_001"
    )
    old_reconciliation = _read_json(mission001 / "reconciliation.json")
    old_raw = _read_json(mission001 / "raw/004_exact_instrument.raw")
    row = old_raw["result"]
    instrument = EthUsdcInstrument.from_api(row)
    policy = standard_fee_policy(instrument)

    source_inputs = old_reconciliation["original_synthetic_inputs"]
    initial_cash = Decimal(source_inputs["starting_cash_usdc"])
    risk_cap = Decimal(source_inputs["aggregate_risk_cap_usdc"])
    quantity_eth = Decimal(source_inputs["quantity_eth"])
    index_price = Decimal(source_inputs["index_price_usdc_per_eth"])
    entry_premium = Decimal(source_inputs["entry_premium_usdc_per_eth"])
    displayed_exit_bid = Decimal(source_inputs["exit_displayed_weighted_bid_usdc_per_eth"])
    adverse_tick = Decimal(source_inputs["exit_adverse_tick_usdc_per_eth"])
    exit_premium = displayed_exit_bid - adverse_tick
    contract_size = instrument.contract_size_eth_per_contract
    quantity_contracts = quantity_eth / contract_size
    rate_bps = policy.taker_rate * BPS_DENOMINATOR
    cap_fraction = policy.option_premium_cap_fraction

    entry_gross = entry_premium * quantity_contracts * contract_size
    exit_gross = exit_premium * quantity_contracts * contract_size
    entry_taker_fee = policy.fee(
        index_price=index_price,
        quantity_contracts=quantity_contracts,
        contract_size_eth_per_contract=contract_size,
        option_premium_usdc_per_eth=entry_premium,
    )
    exit_taker_fee = policy.fee(
        index_price=index_price,
        quantity_contracts=quantity_contracts,
        contract_size_eth_per_contract=contract_size,
        option_premium_usdc_per_eth=exit_premium,
    )
    final_cash = initial_cash - entry_gross - entry_taker_fee + exit_gross - exit_taker_fee
    realized_net_pnl = exit_gross - exit_taker_fee - entry_gross - entry_taker_fee

    expected = old_reconciliation["terminal_accounting"]
    assert final_cash == _equation_result(expected["final_cash_usdc"])
    assert realized_net_pnl == _equation_result(expected["realized_net_pnl_usdc"])
    assert entry_taker_fee + exit_taker_fee == _equation_result(expected["total_fees_usdc"])

    maker_entry_fee = _fee_at_rate(
        rate_bps=ZERO,
        index_price=index_price,
        premium_per_eth=entry_premium,
        quantity_contracts=quantity_contracts,
        contract_size_eth_per_contract=contract_size,
        premium_cap_fraction=cap_fraction,
    )
    maker_exit_fee = _fee_at_rate(
        rate_bps=ZERO,
        index_price=index_price,
        premium_per_eth=exit_premium,
        quantity_contracts=quantity_contracts,
        contract_size_eth_per_contract=contract_size,
        premium_cap_fraction=cap_fraction,
    )

    def scenario(
        name: str, entry_fee: Decimal, exit_fee: Decimal, role_note: str
    ) -> dict[str, str]:
        cash = initial_cash - entry_gross - entry_fee + exit_gross - exit_fee
        pnl = exit_gross - exit_fee - entry_gross - entry_fee
        return {
            "scenario": name,
            "entry_fee_usdc": str(entry_fee),
            "exit_fee_usdc": str(exit_fee),
            "total_fees_usdc": str(entry_fee + exit_fee),
            "final_cash_usdc": str(cash),
            "realized_net_pnl_usdc": str(pnl),
            "classification": "SYNTHETIC_FEE_SENSITIVITY_NOT_A_FILL",
            "role_assumption": role_note,
        }

    maker_status = classify_linear_daily_maker_promotion(
        kind=instrument.kind,
        instrument_type=instrument.instrument_type,
        settlement_period=str(row.get("settlement_period", "")),
        base_currency=instrument.base_currency,
        quote_currency=instrument.quote_currency,
        settlement_currency=instrument.settlement_currency,
        expiry_utc=instrument.expiry_utc,
        liquidity_role="maker",
        as_of_utc=datetime(2026, 11, 9, 5, 52, 16, tzinfo=UTC),
    )

    standard_grid: list[dict[str, str]] = []
    for bps in map(Decimal, ("0", "1", "2", "3", "4")):
        standard_grid.append(
            scenario(
                f"symmetric_{bps}_bps",
                _fee_at_rate(
                    rate_bps=bps,
                    index_price=index_price,
                    premium_per_eth=entry_premium,
                    quantity_contracts=quantity_contracts,
                    contract_size_eth_per_contract=contract_size,
                    premium_cap_fraction=cap_fraction,
                ),
                _fee_at_rate(
                    rate_bps=bps,
                    index_price=index_price,
                    premium_per_eth=exit_premium,
                    quantity_contracts=quantity_contracts,
                    contract_size_eth_per_contract=contract_size,
                    premium_cap_fraction=cap_fraction,
                ),
                f"symmetric {bps} bps per side before the existing premium cap",
            )
        )

    pending_reserve = Decimal(expected["position_risk_reserve_while_exit_pending_usdc"])
    assert pending_reserve <= risk_cap
    assert quantity_contracts * contract_size == quantity_eth
    return {
        "experiment_id": "OV1_ETH_USDC_PRODUCT_AND_PUBLISHED_FEE_RULE_CAPTURE_002",
        "source_lifecycle_experiment": "CALLBACK_DRIVEN_FULL_POSITION_EXIT_003",
        "classification": "NON_ALPHA_ENGINEERING_PROBE; SYNTHETIC_ESTIMATES_ONLY",
        "inputs": {
            "source_reconciliation": (
                "evidence/OV1-001/"
                "OV1_ETH_USDC_PRIMARY_CONTRACT_AND_FEE_SOURCE_CAPTURE_001/"
                "reconciliation.json"
            ),
            "source_instrument_raw": (
                "evidence/OV1-001/"
                "OV1_ETH_USDC_PRIMARY_CONTRACT_AND_FEE_SOURCE_CAPTURE_001/"
                "raw/004_exact_instrument.raw"
            ),
            "instrument_name": instrument.instrument_name,
            "contract_size_eth_per_contract": str(contract_size),
            "min_trade_amount_eth": str(instrument.minimum_quantity_eth),
            "quantity_increment_eth": str(instrument.quantity_increment_eth),
            "quantity_eth": str(quantity_eth),
            "quantity_contracts": str(quantity_contracts),
            "index_price_usdc_per_eth": str(index_price),
            "entry_premium_usdc_per_eth": str(entry_premium),
            "synthetic_exit_price_usdc_per_eth": str(exit_premium),
            "all_price_and_fill_inputs": "UNCHANGED_SYNTHETIC_FIXTURE_VALUES",
        },
        "current_model_scenario": {
            "model": "existing standard_fee_policy and EthUsdcFeePolicy.fee",
            "fee_role_assumption": (
                "TAKER_RATE_FOR_EACH_SYNTHETIC_FILL; "
                "fixture has no persisted maker execution evidence"
            ),
            "taker_rate_bps": str(rate_bps),
            "premium_cap_fraction": str(cap_fraction),
            "formula": (
                "min(taker_rate * index_price, premium_cap_fraction * premium_per_eth) "
                "* quantity_contracts * contract_size_eth_per_contract"
            ),
            "entry_gross_usdc": str(entry_gross),
            "entry_fee_usdc": str(entry_taker_fee),
            "entry_cost_basis_usdc": str(entry_gross + entry_taker_fee),
            "cash_after_entry_usdc": str(initial_cash - entry_gross - entry_taker_fee),
            "exit_gross_usdc": str(exit_gross),
            "exit_fee_usdc": str(exit_taker_fee),
            "net_exit_proceeds_usdc": str(exit_gross - exit_taker_fee),
            "total_fees_usdc": str(entry_taker_fee + exit_taker_fee),
            "final_cash_usdc": str(final_cash),
            "realized_net_pnl_usdc": str(realized_net_pnl),
            "position_eth_after_close": expected["position_eth"],
            "cost_basis_usdc_after_close": expected["cost_basis_usdc"],
            "reserved_cash_usdc_after_close": expected["reserved_cash_usdc"],
            "position_risk_reserve_while_exit_pending_usdc": str(pending_reserve),
            "position_risk_reserve_after_close_usdc": expected[
                "position_risk_reserve_after_close_usdc"
            ],
            "aggregate_risk_after_close_usdc": expected["aggregate_risk_after_close_usdc"],
            "aggregate_risk_cap_usdc": str(risk_cap),
            "account_effective_fee_status": "UNKNOWN",
            "reconciliation_matches_original": True,
        },
        "accounting_state_changes": {
            "initial": {
                "cash_usdc": str(initial_cash),
                "position_quantity_eth": "0",
                "cost_basis_usdc": "0",
                "fees_paid_usdc": "0",
                "realized_net_pnl_usdc": "0",
                "aggregate_risk_usdc": "0",
                "aggregate_risk_cap_usdc": str(risk_cap),
            },
            "entry_filled_and_exit_pending": {
                "cash_usdc": str(initial_cash - entry_gross - entry_taker_fee),
                "position_quantity_eth": str(quantity_eth),
                "cost_basis_usdc": str(entry_gross + entry_taker_fee),
                "fees_paid_usdc": str(entry_taker_fee),
                "realized_net_pnl_usdc": "0",
                "position_risk_reserve_usdc": str(pending_reserve),
                "risk_cap_headroom_usdc": str(risk_cap - pending_reserve),
                "cash_reserve_at_pending": "UNKNOWN_NOT_RECORDED_IN_SOURCE_RECONCILIATION",
            },
            "position_closed": {
                "cash_usdc": str(final_cash),
                "position_quantity_eth": expected["position_eth"],
                "cost_basis_usdc": expected["cost_basis_usdc"],
                "fees_paid_usdc": str(entry_taker_fee + exit_taker_fee),
                "realized_net_pnl_usdc": str(realized_net_pnl),
                "reserved_cash_usdc": expected["reserved_cash_usdc"],
                "open_order_risk_usdc": expected["open_order_risk_usdc"],
                "position_risk_reserve_usdc": expected["position_risk_reserve_after_close_usdc"],
                "aggregate_risk_usdc": expected["aggregate_risk_after_close_usdc"],
            },
        },
        "published_maker_promotion_scenario": {
            "status": maker_status.status.value,
            "published_maker_rate_bps": str(maker_status.maker_fee_bps),
            "reason": maker_status.reason,
            "applies_to_existing_fixture": False,
            "sensitivity_only": True,
            "cases": [
                scenario(
                    "promotion_entry_maker_exit_taker",
                    maker_entry_fee,
                    exit_taker_fee,
                    "entry maker eligible; exit taker unchanged",
                ),
                scenario(
                    "promotion_entry_taker_exit_maker",
                    entry_taker_fee,
                    maker_exit_fee,
                    "entry taker unchanged; exit maker eligible",
                ),
                scenario(
                    "promotion_both_legs_maker",
                    maker_entry_fee,
                    maker_exit_fee,
                    "both legs maker eligible; no maker-fill evidence in fixture",
                ),
            ],
        },
        "historical_fee_sensitivity_grid": {
            "status": "RETAINED_FROM_PRIOR_FIXTURE; NOT_AN_ACCOUNT_EFFECTIVE_RANGE",
            "scenarios": standard_grid,
        },
        "delivery_fee_sensitivity": {
            "fixture_delivery_fee_usdc": "0 because the synthetic fixture exits before expiry",
            "eth_daily_delivery_rule": "UNKNOWN",
            "lower_scenario": "0, if the daily-options exemption applies",
            "conservative_published_scenario_formula": (
                "min(0.00015 * delivery_price_usdc_per_eth * quantity_eth, "
                "0.125 * intrinsic_usdc_value)"
            ),
            "formula_scope": (
                "sensitivity only; BTC-focused local truth-pack adjudication is not newly "
                "qualified for ETH daily options"
            ),
        },
        "unresolved_fee_fields": {
            "account_effective_tier_and_discount": "UNKNOWN",
            "fee_minimum": "UNKNOWN",
            "fee_rounding": "UNKNOWN",
            "lot_size_fee_counting_effect": (
                "UNKNOWN; API docs say lot_size is used for fee-lot counting but do not "
                "define the calculation"
            ),
            "official_fee_discount_order_raw_capture": "BLOCKED_HTTP_403",
        },
    }


def main() -> None:
    root = Path.cwd()
    result = build_original_fixture_reconciliation(root)
    output = (
        root
        / "evidence/OV1-001"
        / "OV1_ETH_USDC_PRODUCT_AND_PUBLISHED_FEE_RULE_CAPTURE_002"
        / "reconciliation.json"
    )
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {output.as_posix()}")


if __name__ == "__main__":
    main()
