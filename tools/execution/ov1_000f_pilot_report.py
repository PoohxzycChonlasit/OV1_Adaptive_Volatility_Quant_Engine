"""Summarize replay-bound execution inputs for the preserved 000D public pilots."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from ov1.execution.economics import (
    CostState,
    ExecutionEconomicsError,
    ExecutionFailureCode,
    FeeAssessment,
    LiquidityRole,
    OrderSide,
    estimate_maker_fill_bucket,
    estimate_option_trading_fee,
    load_public_standard_option_fee_schedule,
    marketable_cost_breakdown,
    not_applicable_cost,
    resolve_option_quote,
    unknown_cost,
    walk_marketable_order,
)
from ov1.hedge.baseline import HedgeInstrumentKind, resolve_hedge_market
from ov1.market.data import NormalizedInstrument
from ov1.market.normalize import VerifiedReplaySession
from ov1.quant.forecasting.physical import estimate_physical_distribution

ROOT = Path(__file__).resolve().parents[2]
PILOTS = {
    "R1": ROOT / "evidence/OV1-000D/public_pilot/20260927T131138Z-6e55c7eafa",
    "R2": ROOT / "evidence/OV1-000D/public_pilot_r2/20260927T183157Z-17c143071b",
}


def _s(value: object | None) -> str | None:
    return None if value is None else str(value)


def _fill_report(fill: Any) -> dict[str, object]:
    return {
        "evidence_scope": "DISPLAYED_BOOK_WALK_SIMULATION_ONLY; NOT_EXECUTED",
        "state": fill.state.value,
        "failure_code": fill.failure_code.value if fill.failure_code else None,
        "requested_btc": _s(fill.requested_quantity_btc),
        "filled_btc": _s(fill.filled_quantity_btc),
        "unfilled_btc": _s(fill.unfilled_quantity_btc),
        "touch_usdc_per_btc": _s(fill.touch_price_usdc_per_btc),
        "vwap_usdc_per_btc": _s(fill.vwap_usdc_per_btc),
    }


def pilot_report(label: str, directory: Path, fee_schedule: Any) -> dict[str, object]:
    replay = VerifiedReplaySession.from_directory(directory)
    while replay.step() is not None:
        pass
    view = replay.authoritative_view()
    counts = Counter(record.payload.record_type for record in view.records)
    instruments = {
        record.payload.instrument_id: record.payload
        for record in view.records
        if isinstance(record.payload, NormalizedInstrument)
    }
    option_quotes: list[dict[str, object]] = []
    for instrument_id, metadata in sorted(instruments.items()):
        if metadata.product_kind != "option":
            continue
        try:
            quote = resolve_option_quote(replay, view, instrument_id)
        except ExecutionEconomicsError as exc:
            option_quotes.append(
                {
                    "instrument_id": instrument_id,
                    "quote_state": exc.code.value,
                    "message": str(exc),
                }
            )
            continue
        quantity = (
            metadata.min_trade_amount if metadata.min_trade_amount is not None else Decimal("0.01")
        )
        buy = walk_marketable_order(quote, OrderSide.BUY, quantity)
        sell = walk_marketable_order(quote, OrderSide.SELL, quantity)
        if buy.filled_quantity_btc > 0 and buy.vwap_usdc_per_btc is not None:
            fee = estimate_option_trading_fee(
                fee_schedule,
                as_of_utc=quote.cutoff_utc,
                side=OrderSide.BUY,
                role=LiquidityRole.TAKER,
                quantity_btc=buy.filled_quantity_btc,
                execution_price=buy.vwap_usdc_per_btc,
                underlying_index_price=quote.index_price,
            )
        else:
            fee = FeeAssessment(
                not_applicable_cost("NO_EXECUTED_QUANTITY", provenance=quote.source_record_id),
                unknown_cost(
                    "OWNER_EFFECTIVE_FEE_TIER_UNVERIFIED",
                    ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED,
                    provenance="VERSIONED_TRUTH_PACK",
                ),
                fee_schedule.version,
                quote.cutoff_utc,
            )
        delivery = unknown_cost(
            "OWNER_DELIVERY_FEE_AND_DAILY_SCOPE_UNRESOLVED",
            ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED,
            provenance=fee_schedule.schedule_id,
        )
        costs = marketable_cost_breakdown(
            quote,
            buy,
            fee,
            delivery_fee=delivery,
            hedge_selected=False,
        )
        maker = estimate_maker_fill_bucket((), ("BUY", 0, 0))
        option_quotes.append(
            {
                "instrument_id": instrument_id,
                "option_type": metadata.option_type,
                "strike_usdc_per_btc": _s(metadata.strike),
                "min_trade_btc": _s(metadata.min_trade_amount),
                "quote_source": quote.source_kind,
                "source_record_id": quote.source_record_id,
                "source_sequence": quote.source_sequence,
                "quote_age_seconds": _s(quote.age_seconds),
                "bid_usdc_per_btc": _s(quote.best_bid),
                "ask_usdc_per_btc": _s(quote.best_ask),
                "mid_usdc_per_btc_benchmark_only": _s(quote.mid),
                "bid_size_btc": _s(quote.bid_levels[0].amount if quote.bid_levels else None),
                "ask_size_btc": _s(quote.ask_levels[0].amount if quote.ask_levels else None),
                "visible_bid_levels": len(quote.bid_levels),
                "visible_ask_levels": len(quote.ask_levels),
                "buy_marketable": _fill_report(buy),
                "sell_marketable": _fill_report(sell),
                "public_standard_taker_fee_scenario_usdc": _s(fee.scenario_component.amount_usdc),
                "public_fee_schedule_version": fee.schedule_version,
                "owner_fee_state": fee.account_effective_component.failure_code.value
                if fee.account_effective_component.failure_code
                else fee.account_effective_component.state.value,
                "spread_cost_on_buy_fill_usdc": _s(costs.spread.amount_usdc),
                "book_walk_slippage_usdc": _s(costs.slippage.amount_usdc),
                "maker_fill_probability": _s(maker.probability_fill),
                "maker_fill_state": maker.failure_code.value
                if maker.failure_code
                else maker.state.value,
                "cost_stack_status": "EXECUTION_ECONOMICS_INCOMPLETE",
                "missing_cost_components": list(costs.missing_components),
            }
        )

    perp = resolve_hedge_market(replay, view, instrument_kind=HedgeInstrumentKind.PERPETUAL)
    option_expiries = sorted(
        {
            record.payload.expiration_time_utc
            for record in view.records
            if isinstance(record.payload, NormalizedInstrument)
            and record.payload.product_kind == "option"
            and record.payload.expiration_time_utc is not None
        }
    )
    matching_future_state = None
    if option_expiries:
        matching_future_state = resolve_hedge_market(
            replay,
            view,
            instrument_kind=HedgeInstrumentKind.MATCHING_EXPIRY_FUTURE,
            expiry_utc=option_expiries[0],
        )
    pstar = estimate_physical_distribution(replay, view, horizon_seconds=3600)
    return {
        "pilot": label,
        "capture_session_id": replay.capture_session_id,
        "verified_source_identity": replay.verified_source_identity,
        "causal_prefix_sha256": view.prefix_sha256,
        "arrival_sequence": view.arrival_sequence,
        "normalized_record_counts": dict(sorted(counts.items())),
        "observed_trade_records": counts.get("trade", 0),
        "option_quotes": option_quotes,
        "hedge_market": {
            "perpetual_availability": perp.availability.value,
            "perpetual_bid": _s(perp.best_bid),
            "perpetual_ask": _s(perp.best_ask),
            "perpetual_bid_size_btc": _s(perp.bid_size_btc),
            "perpetual_ask_size_btc": _s(perp.ask_size_btc),
            "observed_current_funding_8h": _s(perp.current_funding_8h),
            "projected_funding_cost_usdc": _s(perp.projected_funding_cost_usdc),
            "observed_mid_basis_usdc_per_btc": _s(perp.observed_basis_usdc_per_btc),
            "projected_basis_cost_usdc": _s(perp.projected_basis_cost_usdc),
            "matching_expiry_future": matching_future_state.availability.value
            if matching_future_state
            else "NO_OPTION_EXPIRY_METADATA",
        },
        "maker_fill_calibration": ExecutionFailureCode.INSUFFICIENT_FILL_CALIBRATION_DATA.value,
        "adverse_selection_calibration": (
            ExecutionFailureCode.INSUFFICIENT_ADVERSE_SELECTION_DATA.value
        ),
        "market_impact": CostState.UNCALIBRATED.value,
        "pstar_1h_status": pstar.validity,
        "pstar_1h_failure_codes": [item.value for item in pstar.failure_codes],
        "real_executable_edge": "EXECUTION_ECONOMICS_INCOMPLETE",
        "native_combo_book_available": False,
        "classification": "PRESERVED_PUBLIC_REPLAY; NO PRIVATE OR ORDER DATA",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    fee_schedule = load_public_standard_option_fee_schedule(
        ROOT / "configs/market_truth/deribit_btc_usdc.yaml"
    )
    report = {
        "report_version": "1.0.0",
        "task_id": "OV1-000F-MINIMUM-EXECUTION-COST-FILL-HEDGE",
        "execution_semantics": "HISTORICAL_DISPLAYED_BOOK_SIMULATION; NO_ORDERS_SENT",
        "fee_schedule_version": fee_schedule.version,
        "fee_scope": "PUBLIC_STANDARD_SCENARIO_ONLY; OWNER_ACCOUNT_TIER_UNVERIFIED",
        "pilots": [pilot_report(name, path, fee_schedule) for name, path in PILOTS.items()],
    }
    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        target = args.output.resolve()
        if not target.is_relative_to(ROOT.resolve()):
            raise ValueError("report output must stay within the repository")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(encoded, encoding="utf-8")
        print(target)
    else:
        print(encoded, end="")


if __name__ == "__main__":
    main()
