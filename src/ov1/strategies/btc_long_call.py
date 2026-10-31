"""Editable BTC long-call hypothesis, separated from simulation and execution."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum


class BtcLongCallAction(StrEnum):
    BUY_CALL = "BUY_CALL"
    CLOSE_CALL = "CLOSE_CALL"
    HOLD = "HOLD"
    CASH = "CASH"


@dataclass(frozen=True, slots=True)
class BtcLongCallParameters:
    """Explicit scenario parameters; values are not calibrated risk policy."""

    target_delta: Decimal
    days_to_expiry: Decimal
    maximum_entry_iv: Decimal
    stop_loss_fraction: Decimal
    take_profit_fraction: Decimal
    holding_period_hours: int
    risk_per_trade_fraction: Decimal
    fee_bps_per_side: Decimal
    spread_bps_full: Decimal
    slippage_bps_per_side: Decimal
    fee_reserve_usdc: Decimal
    stress_reserve_bps: Decimal
    quantity_step_btc: Decimal
    minimum_quantity_btc: Decimal

    def __post_init__(self) -> None:
        positive = (
            "target_delta",
            "days_to_expiry",
            "maximum_entry_iv",
            "stop_loss_fraction",
            "take_profit_fraction",
            "quantity_step_btc",
            "minimum_quantity_btc",
        )
        nonnegative = (
            "fee_bps_per_side",
            "spread_bps_full",
            "slippage_bps_per_side",
            "fee_reserve_usdc",
            "stress_reserve_bps",
        )
        for name in positive + nonnegative + ("risk_per_trade_fraction",):
            value = getattr(self, name)
            if type(value) is not Decimal or not value.is_finite():
                raise ValueError(f"{name} must be an exact finite Decimal")
            if name in positive and value <= 0:
                raise ValueError(f"{name} must be positive")
            if name in nonnegative and value < 0:
                raise ValueError(f"{name} must be nonnegative")
        if self.target_delta >= 1:
            raise ValueError("target_delta must be below 1")
        if not 0 < self.risk_per_trade_fraction <= 1:
            raise ValueError("risk_per_trade_fraction must be within (0, 1]")
        if self.stop_loss_fraction >= 1:
            raise ValueError("stop_loss_fraction must be below 1")
        if type(self.holding_period_hours) is not int or self.holding_period_hours < 1:
            raise ValueError("holding_period_hours must be a positive integer")
        if self.minimum_quantity_btc < self.quantity_step_btc:
            raise ValueError("minimum quantity cannot be below the quantity step")
        if (self.minimum_quantity_btc / self.quantity_step_btc) % 1 != 0:
            raise ValueError("minimum quantity must be an integer multiple of the quantity step")
        if self.holding_period_hours >= self.days_to_expiry * Decimal("24"):
            raise ValueError("holding period must end before option expiry")


@dataclass(frozen=True, slots=True)
class BtcLongCallDecision:
    action: BtcLongCallAction
    reason: str


def decide_btc_long_call(
    parameters: BtcLongCallParameters,
    *,
    implied_volatility: Decimal,
    bar_index: int,
    observation_count: int,
    current_bid: Decimal | None = None,
    entry_fill_price: Decimal | None = None,
    entry_bar_index: int | None = None,
) -> BtcLongCallDecision:
    """Evaluate the synthetic entry/exit rules for one completed observation."""
    if type(parameters) is not BtcLongCallParameters:
        raise TypeError("strategy requires BtcLongCallParameters")
    if type(implied_volatility) is not Decimal or not implied_volatility.is_finite():
        raise ValueError("implied_volatility must be an exact finite Decimal")
    if implied_volatility <= 0:
        raise ValueError("implied_volatility must be positive")
    if type(bar_index) is not int or type(observation_count) is not int:
        raise TypeError("bar indexes must be integers")
    if not 0 <= bar_index < observation_count:
        raise ValueError("bar_index is outside the synthetic observation window")

    has_position = entry_fill_price is not None or entry_bar_index is not None
    if has_position:
        if (
            entry_fill_price is None
            or entry_bar_index is None
            or type(entry_fill_price) is not Decimal
            or not entry_fill_price.is_finite()
            or entry_fill_price <= 0
            or type(entry_bar_index) is not int
            or entry_bar_index >= bar_index
            or current_bid is None
            or type(current_bid) is not Decimal
            or not current_bid.is_finite()
            or current_bid <= 0
        ):
            raise ValueError("open-position strategy inputs are incomplete or invalid")
        stop_price = entry_fill_price * (Decimal("1") - parameters.stop_loss_fraction)
        target_price = entry_fill_price * (Decimal("1") + parameters.take_profit_fraction)
        if current_bid <= stop_price:
            return BtcLongCallDecision(BtcLongCallAction.CLOSE_CALL, "STOP_LOSS")
        if current_bid >= target_price:
            return BtcLongCallDecision(BtcLongCallAction.CLOSE_CALL, "TAKE_PROFIT")
        if bar_index - entry_bar_index >= parameters.holding_period_hours:
            return BtcLongCallDecision(BtcLongCallAction.CLOSE_CALL, "MAX_HOLD")
        return BtcLongCallDecision(BtcLongCallAction.HOLD, "HOLDING_POSITION")

    if bar_index + parameters.holding_period_hours >= observation_count:
        return BtcLongCallDecision(BtcLongCallAction.CASH, "INSUFFICIENT_EXIT_WINDOW")
    if implied_volatility <= parameters.maximum_entry_iv:
        return BtcLongCallDecision(BtcLongCallAction.BUY_CALL, "IV_ENTRY_CONDITION_MET")
    return BtcLongCallDecision(BtcLongCallAction.CASH, "IV_ENTRY_CONDITION_NOT_MET")
