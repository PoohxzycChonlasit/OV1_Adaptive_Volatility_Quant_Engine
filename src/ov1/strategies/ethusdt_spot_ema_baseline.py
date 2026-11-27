"""Frozen, paper-only ETHUSDT Spot EMA9/21 baseline and loss sizing."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN, localcontext
from typing import Mapping, Sequence

from ov1.execution.spot_paper import PaperSpotExecutionRejected, SpotPaperFill, simulate_spot_market_order
from ov1.market.binance_spot_public import SpotCandle, SpotMarketSnapshot
from ov1.domain.enums import OrderSide

STRATEGY_ID = "ETHUSDT_SPOT_EMA9_21_ENGINE_BASELINE_V1"
STRATEGY_VERSION = "1.0.0"
BAR_INTERVAL_MS = 300_000
INPUT_CANDLE_COUNT = 100
EMA_FAST_PERIOD = 9
EMA_SLOW_PERIOD = 21
STOP_FRACTION = Decimal("0.01")
TAKE_PROFIT_FRACTION = Decimal("0.02")
MAX_HOLDING_CANDLES = 12
MAX_POSSIBLE_LOSS_CAP_QUOTE = Decimal("5")
DEFAULT_TAKER_FEE_BPS = Decimal("10")
DEFAULT_SLIPPAGE_BPS = Decimal("5")
ZERO = Decimal("0")
TEN_THOUSAND = Decimal("10000")

STRATEGY_CONTRACT: dict[str, object] = {
    "strategy_id": STRATEGY_ID,
    "version": STRATEGY_VERSION,
    "market": "BINANCE_SPOT",
    "symbol": "ETHUSDT",
    "timeframe": "5m",
    "input": {
        "completed_candles_only": True,
        "required_contiguous_candle_count": INPUT_CANDLE_COUNT,
        "ema_seed": "SMA_OF_FIRST_N_CLOSED_CANDLES_THEN_RECURSIVE_EMA",
        "ema_alpha": "2/(period+1)",
    },
    "entry": "PREVIOUS_EMA9_LESS_OR_EQUAL_EMA21_AND_LATEST_EMA9_GREATER_THAN_EMA21",
    "exit_priority": ["CLOSE_AT_OR_BELOW_STOP", "CLOSE_AT_OR_ABOVE_TAKE_PROFIT", "OPPOSITE_EMA_CROSS", "MAX_HOLD"],
    "stop_fraction": str(STOP_FRACTION),
    "take_profit_fraction": str(TAKE_PROFIT_FRACTION),
    "maximum_holding_candles_after_entry": MAX_HOLDING_CANDLES,
    "risk": {
        "maximum_possible_loss_quote": str(MAX_POSSIBLE_LOSS_CAP_QUOTE),
        "maximum_possible_loss_semantics": "ALL_IN_BUY_CASH_DEBIT; LONG_ASSET_VALUE_MAY_FALL_TO_ZERO",
        "default_taker_fee_bps": str(DEFAULT_TAKER_FEE_BPS),
        "default_slippage_bps": str(DEFAULT_SLIPPAGE_BPS),
    },
    "execution": "ALL_OR_NONE_VISIBLE_PUBLIC_BOOK; NO_EXCHANGE_ORDER",
}
STRATEGY_CONTRACT_SHA256 = hashlib.sha256(
    json.dumps(STRATEGY_CONTRACT, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
).hexdigest()


@dataclass(frozen=True, slots=True)
class SpotSignal:
    action: str
    reason: str
    candle_open_time_ms: int
    candle_close_time_ms: int
    ema9_previous: Decimal
    ema21_previous: Decimal
    ema9_latest: Decimal
    ema21_latest: Decimal
    bars_held: int | None

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action,
            "reason": self.reason,
            "candle_open_time_ms": self.candle_open_time_ms,
            "candle_close_time_ms": self.candle_close_time_ms,
            "ema9_previous": str(self.ema9_previous),
            "ema21_previous": str(self.ema21_previous),
            "ema9_latest": str(self.ema9_latest),
            "ema21_latest": str(self.ema21_latest),
            "bars_held": self.bars_held,
        }


@dataclass(frozen=True, slots=True)
class SpotRiskAssessment:
    permitted: bool
    reason: str
    quantity_base: Decimal
    risk_cap_quote: Decimal
    maximum_possible_loss_quote: Decimal | None
    risk_budget_headroom_quote: Decimal | None
    position_notional_quote: Decimal | None
    entry_fee_quote: Decimal | None
    entry_slippage_quote: Decimal | None
    planned_stop_loss_quote: Decimal | None
    estimated_exit_fee_at_stop_quote: Decimal | None
    estimated_exit_slippage_at_stop_quote: Decimal | None
    minimum_eligible_quantity_base: Decimal | None
    minimum_eligible_order_debit_quote: Decimal | None
    stop_price_quote: Decimal | None
    take_profit_price_quote: Decimal | None
    fill: SpotPaperFill | None

    def to_dict(self) -> dict[str, object]:
        return {
            "permitted": self.permitted,
            "reason": self.reason,
            "quantity_base": str(self.quantity_base),
            "risk_cap_quote": str(self.risk_cap_quote),
            "maximum_possible_loss_quote": _text(self.maximum_possible_loss_quote),
            "risk_budget_headroom_quote": _text(self.risk_budget_headroom_quote),
            "position_notional_quote": _text(self.position_notional_quote),
            "entry_fee_quote": _text(self.entry_fee_quote),
            "entry_slippage_quote": _text(self.entry_slippage_quote),
            "planned_stop_loss_quote": _text(self.planned_stop_loss_quote),
            "estimated_exit_fee_at_stop_quote": _text(self.estimated_exit_fee_at_stop_quote),
            "estimated_exit_slippage_at_stop_quote": _text(self.estimated_exit_slippage_at_stop_quote),
            "minimum_eligible_quantity_base": _text(self.minimum_eligible_quantity_base),
            "minimum_eligible_order_debit_quote": _text(self.minimum_eligible_order_debit_quote),
            "stop_price_quote": _text(self.stop_price_quote),
            "take_profit_price_quote": _text(self.take_profit_price_quote),
            "fill": self.fill.to_dict() if self.fill is not None else None,
            "loss_semantics": {
                "maximum_possible_loss": "ALL_IN_BUY_CASH_DEBIT; assumes asset value can fall to zero",
                "planned_stop_loss": "MODELED_FROM_CLOSE_TRIGGER_AND_EXIT_COST_RESERVES; NOT GUARANTEED AGAINST GAPS",
                "position_notional": "RAW_VISIBLE_ASK_NOTIONAL",
                "fee_and_slippage": "ENTRY_COSTS_INCLUDED_IN_MAXIMUM_LOSS; EXIT_COSTS_SHOWN_SEPARATELY_FOR_STOP_PLAN",
            },
        }


def _text(value: Decimal | None) -> str | None:
    return str(value) if value is not None else None


def _ema_series(values: Sequence[Decimal], period: int) -> list[Decimal]:
    if len(values) < period:
        raise ValueError("insufficient candles for EMA")
    with localcontext() as context:
        context.prec = 50
        alpha = Decimal("2") / Decimal(period + 1)
        current = sum(values[:period], ZERO) / Decimal(period)
        result: list[Decimal | None] = [None] * (period - 1)
        result.append(current)
        for value in values[period:]:
            current = alpha * value + (Decimal("1") - alpha) * current
            result.append(current)
        return [item for item in result if item is not None]


def evaluate_strategy(
    candles: Sequence[SpotCandle],
    *,
    open_position: Mapping[str, object] | None = None,
) -> SpotSignal:
    """Evaluate one causal decision from an ordered, closed-candle window."""
    if len(candles) != INPUT_CANDLE_COUNT:
        raise ValueError(f"strategy requires exactly {INPUT_CANDLE_COUNT} completed candles")
    if any(right.open_time_ms - left.open_time_ms != BAR_INTERVAL_MS for left, right in zip(candles, candles[1:])):
        raise ValueError("strategy candle window is not contiguous")
    if any(item.close_time_ms >= item.open_time_ms + BAR_INTERVAL_MS for item in candles):
        raise ValueError("strategy received an invalid or incomplete candle")
    closes = [item.close for item in candles]
    fast = _ema_series(closes, EMA_FAST_PERIOD)
    slow = _ema_series(closes, EMA_SLOW_PERIOD)
    previous_fast, current_fast = fast[-2], fast[-1]
    previous_slow, current_slow = slow[-2], slow[-1]
    latest = candles[-1]
    upward_cross = previous_fast <= previous_slow and current_fast > current_slow
    downward_cross = previous_fast >= previous_slow and current_fast < current_slow
    held: int | None = None

    if open_position is None:
        action, reason = ("ENTER_LONG", "EMA9_CROSSED_ABOVE_EMA21") if upward_cross else ("NO_TRADE", "NO_ENTRY_CROSSOVER")
    else:
        if open_position.get("strategy_id") != STRATEGY_ID:
            raise ValueError("open paper position belongs to an unsupported strategy")
        try:
            entry_open = int(open_position["entry_candle_open_time_ms"])
            stop = Decimal(str(open_position["stop_price_quote"]))
            target = Decimal(str(open_position["take_profit_price_quote"]))
            max_hold = int(open_position["max_holding_candles"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("recovered strategy position metadata is incomplete") from exc
        if entry_open % BAR_INTERVAL_MS or not stop.is_finite() or not target.is_finite() or max_hold != MAX_HOLDING_CANDLES:
            raise ValueError("recovered strategy position metadata is invalid")
        held = max(0, (latest.open_time_ms - entry_open) // BAR_INTERVAL_MS)
        if latest.open_time_ms <= entry_open:
            action, reason = "HOLD", "ENTRY_CANDLE_ALREADY_PROCESSED"
        elif latest.close <= stop:
            action, reason = "EXIT_LONG", "CLOSE_AT_OR_BELOW_STOP"
        elif latest.close >= target:
            action, reason = "EXIT_LONG", "CLOSE_AT_OR_ABOVE_TAKE_PROFIT"
        elif downward_cross:
            action, reason = "EXIT_LONG", "OPPOSITE_EMA_CROSS"
        elif held >= MAX_HOLDING_CANDLES:
            action, reason = "EXIT_LONG", "MAX_HOLD_REACHED"
        else:
            action, reason = "HOLD", "POSITION_OPEN_NO_EXIT_TRIGGER"

    return SpotSignal(
        action=action,
        reason=reason,
        candle_open_time_ms=latest.open_time_ms,
        candle_close_time_ms=latest.close_time_ms,
        ema9_previous=previous_fast,
        ema21_previous=previous_slow,
        ema9_latest=current_fast,
        ema21_latest=current_slow,
        bars_held=held,
    )


def _common_quantity_quantum(first: Decimal, second: Decimal) -> Decimal:
    places = max(0, -first.as_tuple().exponent, -second.as_tuple().exponent)
    scale = 10**places
    first_units = int(first * scale)
    second_units = int(second * scale)
    return Decimal(math.lcm(first_units, second_units)) / Decimal(scale)


def _floor_to_quantum(value: Decimal, quantum: Decimal) -> Decimal:
    return (value / quantum).to_integral_value(rounding=ROUND_DOWN) * quantum


def _ceil_to_quantum(value: Decimal, quantum: Decimal) -> Decimal:
    return (value / quantum).to_integral_value(rounding=ROUND_CEILING) * quantum


def _tick_round(value: Decimal, tick: Decimal, *, up: bool) -> Decimal:
    rounding = ROUND_CEILING if up else ROUND_DOWN
    return (value / tick).to_integral_value(rounding=rounding) * tick


def _blocked(reason: str, *, minimum_qty: Decimal | None = None, minimum_debit: Decimal | None = None) -> SpotRiskAssessment:
    headroom = MAX_POSSIBLE_LOSS_CAP_QUOTE - minimum_debit if minimum_debit is not None else None
    return SpotRiskAssessment(
        permitted=False,
        reason=reason,
        quantity_base=ZERO,
        risk_cap_quote=MAX_POSSIBLE_LOSS_CAP_QUOTE,
        maximum_possible_loss_quote=None,
        risk_budget_headroom_quote=headroom,
        position_notional_quote=None,
        entry_fee_quote=None,
        entry_slippage_quote=None,
        planned_stop_loss_quote=None,
        estimated_exit_fee_at_stop_quote=None,
        estimated_exit_slippage_at_stop_quote=None,
        minimum_eligible_quantity_base=minimum_qty,
        minimum_eligible_order_debit_quote=minimum_debit,
        stop_price_quote=None,
        take_profit_price_quote=None,
        fill=None,
    )


def assess_long_buy_risk(
    snapshot: SpotMarketSnapshot,
    *,
    available_cash_quote: Decimal,
    fee_bps: Decimal = DEFAULT_TAKER_FEE_BPS,
    slippage_bps: Decimal = DEFAULT_SLIPPAGE_BPS,
) -> SpotRiskAssessment:
    """Find the largest valid visible-book buy whose all-in loss stays <= 5 USDT."""
    for name, value in (("available cash", available_cash_quote), ("fee bps", fee_bps), ("slippage bps", slippage_bps)):
        if type(value) is not Decimal or not value.is_finite() or value < ZERO:
            return _blocked(f"INVALID_{name.upper().replace(' ', '_')}")
    rules = snapshot.rules
    if snapshot.market_freshness_status != "FRESH":
        return _blocked("STALE_MARKET_DATA")
    if rules.min_notional_applies_to_market and snapshot.market_reference_price is None:
        return _blocked("MARKET_MIN_NOTIONAL_REFERENCE_MISSING")
    quantum = _common_quantity_quantum(rules.market_quantity_step_base, rules.quantity_step_base)
    minimum_qty = max(rules.market_min_quantity_base, rules.min_quantity_base)
    minimum_notional = rules.min_notional_quote if rules.min_notional_applies_to_market else ZERO
    minimum_price = min(
        snapshot.best_ask.price_quote_per_base,
        snapshot.market_reference_price if snapshot.market_reference_price is not None else snapshot.best_ask.price_quote_per_base,
    )
    if minimum_notional > ZERO:
        minimum_qty = max(minimum_qty, minimum_notional / minimum_price)
    minimum_qty = _ceil_to_quantum(minimum_qty, quantum)

    minimum_fill: SpotPaperFill | None = None
    try:
        minimum_fill = simulate_spot_market_order(
            snapshot,
            side=OrderSide.BUY,
            quantity_base=minimum_qty,
            fee_bps=fee_bps,
            slippage_bps=slippage_bps,
        )
    except PaperSpotExecutionRejected as exc:
        if "INSUFFICIENT_VISIBLE_DEPTH" in str(exc):
            return _blocked("INSUFFICIENT_LIQUIDITY_FOR_MINIMUM_ORDER", minimum_qty=minimum_qty)
        return _blocked(f"MINIMUM_ORDER_INVALID:{exc}", minimum_qty=minimum_qty)
    if rules.min_notional_applies_to_market and snapshot.market_reference_price is not None:
        if minimum_qty * snapshot.market_reference_price < rules.min_notional_quote:
            return _blocked("MARKET_MIN_NOTIONAL_NOT_MET_AT_REFERENCE_PRICE", minimum_qty=minimum_qty)
    if minimum_fill.cash_debit_quote > MAX_POSSIBLE_LOSS_CAP_QUOTE:
        return _blocked(
            "RISK_POLICY_BLOCKED",
            minimum_qty=minimum_qty,
            minimum_debit=minimum_fill.cash_debit_quote,
        )

    budget = min(MAX_POSSIBLE_LOSS_CAP_QUOTE, available_cash_quote)
    rate_slippage = slippage_bps / TEN_THOUSAND
    rate_fee = fee_bps / TEN_THOUSAND
    all_in_factor = (Decimal("1") + rate_slippage) * (Decimal("1") + rate_fee)
    affordable_by_best_ask = budget / (snapshot.best_ask.price_quote_per_base * all_in_factor)
    visible_ask_quantity = sum((item.quantity_base for item in snapshot.asks), ZERO)
    quantity = _floor_to_quantum(
        min(affordable_by_best_ask, visible_ask_quantity, rules.market_max_quantity_base, rules.max_quantity_base),
        quantum,
    )
    if quantity < minimum_qty:
        return _blocked(
            "RISK_POLICY_BLOCKED" if budget == MAX_POSSIBLE_LOSS_CAP_QUOTE else "INSUFFICIENT_AVAILABLE_CASH",
            minimum_qty=minimum_qty,
            minimum_debit=minimum_fill.cash_debit_quote,
        )
    try:
        fill = simulate_spot_market_order(
            snapshot,
            side=OrderSide.BUY,
            quantity_base=quantity,
            fee_bps=fee_bps,
            slippage_bps=slippage_bps,
            available_cash_quote=available_cash_quote,
        )
    except PaperSpotExecutionRejected as exc:
        return _blocked(f"PAPER_EXECUTION_REJECTED:{exc}", minimum_qty=minimum_qty)
    if fill.cash_debit_quote > budget or fill.cash_debit_quote > MAX_POSSIBLE_LOSS_CAP_QUOTE:
        return _blocked("RISK_POLICY_BLOCKED", minimum_qty=minimum_qty, minimum_debit=fill.cash_debit_quote)

    entry_stop = _tick_round(fill.modeled_fill_price_quote_per_base * (Decimal("1") - STOP_FRACTION), rules.price_tick_quote_per_base, up=False)
    entry_target = _tick_round(fill.modeled_fill_price_quote_per_base * (Decimal("1") + TAKE_PROFIT_FRACTION), rules.price_tick_quote_per_base, up=True)
    stop_exit_notional = quantity * entry_stop
    exit_slippage = stop_exit_notional * slippage_bps / TEN_THOUSAND
    exit_fee = (stop_exit_notional - exit_slippage) * fee_bps / TEN_THOUSAND
    stop_exit_credit = stop_exit_notional - exit_slippage - exit_fee
    planned_stop_loss = fill.cash_debit_quote - stop_exit_credit
    return SpotRiskAssessment(
        permitted=True,
        reason="WITHIN_MAXIMUM_POSSIBLE_LOSS_CAP",
        quantity_base=quantity,
        risk_cap_quote=MAX_POSSIBLE_LOSS_CAP_QUOTE,
        maximum_possible_loss_quote=fill.cash_debit_quote,
        risk_budget_headroom_quote=MAX_POSSIBLE_LOSS_CAP_QUOTE - fill.cash_debit_quote,
        position_notional_quote=fill.raw_book_notional_quote,
        entry_fee_quote=fill.modeled_fee_quote,
        entry_slippage_quote=fill.modeled_slippage_quote,
        planned_stop_loss_quote=planned_stop_loss,
        estimated_exit_fee_at_stop_quote=exit_fee,
        estimated_exit_slippage_at_stop_quote=exit_slippage,
        minimum_eligible_quantity_base=minimum_qty,
        minimum_eligible_order_debit_quote=minimum_fill.cash_debit_quote,
        stop_price_quote=entry_stop,
        take_profit_price_quote=entry_target,
        fill=fill,
    )


def make_position_context(signal: SpotSignal, assessment: SpotRiskAssessment) -> dict[str, object]:
    if not assessment.permitted or assessment.fill is None or assessment.stop_price_quote is None or assessment.take_profit_price_quote is None:
        raise ValueError("cannot create a position context without a permitted entry fill")
    return {
        "strategy_id": STRATEGY_ID,
        "entry_candle_open_time_ms": signal.candle_open_time_ms,
        "entry_fill_price_quote": str(assessment.fill.modeled_fill_price_quote_per_base),
        "stop_price_quote": str(assessment.stop_price_quote),
        "take_profit_price_quote": str(assessment.take_profit_price_quote),
        "max_holding_candles": MAX_HOLDING_CANDLES,
    }
