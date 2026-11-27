"""Decimal-only spot paper execution against visible public book depth."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext

from ov1.domain.enums import OrderSide
from ov1.market.binance_spot_public import SpotLevel, SpotMarketSnapshot

ZERO = Decimal("0")
TEN_THOUSAND = Decimal("10000")


class PaperSpotExecutionRejected(ValueError):
    """The requested paper order cannot be filled under observed constraints."""


@dataclass(frozen=True, slots=True)
class SpotPaperFill:
    symbol: str
    side: OrderSide
    requested_quantity_base: Decimal
    filled_quantity_base: Decimal
    raw_book_notional_quote: Decimal
    modeled_slippage_quote: Decimal
    modeled_fee_quote: Decimal
    modeled_fill_price_quote_per_base: Decimal
    cash_debit_quote: Decimal
    cash_credit_quote: Decimal
    visible_depth_levels_used: int
    quote_currency: str
    fee_currency_assumption: str
    execution_source: str = "VISIBLE_PUBLIC_BOOK_WITH_EXPLICIT_SLIPPAGE"

    def to_dict(self) -> dict[str, object]:
        return {
            "symbol": self.symbol,
            "side": self.side.value,
            "requested_quantity_base": str(self.requested_quantity_base),
            "filled_quantity_base": str(self.filled_quantity_base),
            "raw_book_notional_quote": str(self.raw_book_notional_quote),
            "modeled_slippage_quote": str(self.modeled_slippage_quote),
            "modeled_fee_quote": str(self.modeled_fee_quote),
            "modeled_fill_price_quote_per_base": str(self.modeled_fill_price_quote_per_base),
            "cash_debit_quote": str(self.cash_debit_quote),
            "cash_credit_quote": str(self.cash_credit_quote),
            "visible_depth_levels_used": self.visible_depth_levels_used,
            "quote_currency": self.quote_currency,
            "fee_currency_assumption": self.fee_currency_assumption,
            "execution_source": self.execution_source,
            "is_exchange_fill": False,
        }


def _positive_decimal(value: Decimal, name: str, *, allow_zero: bool = False) -> None:
    if type(value) is not Decimal or not value.is_finite():
        raise PaperSpotExecutionRejected(f"{name} must be a finite Decimal")
    if value < ZERO or (value == ZERO and not allow_zero):
        raise PaperSpotExecutionRejected(f"{name} must be positive")


def _validate_quantity(snapshot: SpotMarketSnapshot, quantity: Decimal) -> None:
    _positive_decimal(quantity, "quantity")
    rules = snapshot.rules
    if quantity < rules.market_min_quantity_base or quantity > rules.market_max_quantity_base:
        raise PaperSpotExecutionRejected("MARKET_QUANTITY_OUTSIDE_FILTERS")
    if quantity < rules.min_quantity_base or quantity > rules.max_quantity_base:
        raise PaperSpotExecutionRejected("LOT_QUANTITY_OUTSIDE_FILTERS")
    if (
        quantity % rules.market_quantity_step_base != ZERO
        or quantity % rules.quantity_step_base != ZERO
    ):
        raise PaperSpotExecutionRejected("MARKET_QUANTITY_STEP_MISMATCH")


def simulate_spot_market_order(
    snapshot: SpotMarketSnapshot,
    *,
    side: OrderSide,
    quantity_base: Decimal,
    fee_bps: Decimal,
    slippage_bps: Decimal,
    available_cash_quote: Decimal | None = None,
    available_base_quantity: Decimal | None = None,
) -> SpotPaperFill:
    """Simulate an all-or-none marketable paper order using visible book levels.

    This pure adapter never contacts an exchange and never uses mark or midpoint
    prices as fills. Fee and slippage values are explicit paper assumptions.
    """
    if type(side) is not OrderSide:
        raise PaperSpotExecutionRejected("SIDE_MUST_BE_ORDER_SIDE")
    _positive_decimal(fee_bps, "fee_bps", allow_zero=True)
    _positive_decimal(slippage_bps, "slippage_bps", allow_zero=True)
    if fee_bps > Decimal("1000") or slippage_bps > Decimal("5000"):
        raise PaperSpotExecutionRejected("FEE_OR_SLIPPAGE_ASSUMPTION_EXCEEDS_HARD_BOUND")
    if snapshot.market_freshness_status != "FRESH":
        raise PaperSpotExecutionRejected("MARKET_DATA_NOT_FRESH")
    _validate_quantity(snapshot, quantity_base)
    rules = snapshot.rules
    levels: tuple[SpotLevel, ...] = snapshot.asks if side is OrderSide.BUY else snapshot.bids
    tick = rules.price_tick_quote_per_base
    for level in levels:
        _positive_decimal(level.price_quote_per_base, "book_price")
        _positive_decimal(level.quantity_base, "book_quantity")
        if level.price_quote_per_base % tick != ZERO:
            raise PaperSpotExecutionRejected("BOOK_PRICE_TICK_MISMATCH")
    if snapshot.best_bid.price_quote_per_base >= snapshot.best_ask.price_quote_per_base:
        raise PaperSpotExecutionRejected("CROSSED_OR_LOCKED_BOOK")

    remaining = quantity_base
    notional = ZERO
    levels_used = 0
    with localcontext() as context:
        context.prec = 50
        for level in levels:
            take = min(remaining, level.quantity_base)
            if take <= ZERO:
                continue
            notional += take * level.price_quote_per_base
            remaining -= take
            levels_used += 1
            if remaining == ZERO:
                break
        if remaining > ZERO:
            raise PaperSpotExecutionRejected("INSUFFICIENT_VISIBLE_DEPTH_NO_FILL")
        if rules.min_notional_applies_to_market and notional < rules.min_notional_quote:
            raise PaperSpotExecutionRejected("BELOW_MINIMUM_NOTIONAL")
        slippage = notional * slippage_bps / TEN_THOUSAND
        fee = (notional + slippage) * fee_bps / TEN_THOUSAND
        if side is OrderSide.BUY:
            modeled_gross = notional + slippage
            cash_debit = modeled_gross + fee
            cash_credit = ZERO
            if available_cash_quote is not None:
                _positive_decimal(available_cash_quote, "available_cash_quote", allow_zero=True)
                if cash_debit > available_cash_quote:
                    raise PaperSpotExecutionRejected("INSUFFICIENT_AVAILABLE_QUOTE_CASH")
        else:
            modeled_gross = notional - slippage
            cash_debit = ZERO
            cash_credit = modeled_gross - fee
            if cash_credit < ZERO:
                raise PaperSpotExecutionRejected("FEES_EXCEED_SELL_PROCEEDS")
            if available_base_quantity is not None:
                _positive_decimal(available_base_quantity, "available_base_quantity", allow_zero=True)
                if quantity_base > available_base_quantity:
                    raise PaperSpotExecutionRejected("INSUFFICIENT_BASE_ASSET")
        fill_price = modeled_gross / quantity_base
        return SpotPaperFill(
            symbol=snapshot.symbol,
            side=side,
            requested_quantity_base=quantity_base,
            filled_quantity_base=quantity_base,
            raw_book_notional_quote=notional,
            modeled_slippage_quote=slippage,
            modeled_fee_quote=fee,
            modeled_fill_price_quote_per_base=fill_price,
            cash_debit_quote=cash_debit,
            cash_credit_quote=cash_credit,
            visible_depth_levels_used=levels_used,
            quote_currency=rules.quote_asset,
            fee_currency_assumption=rules.quote_asset,
        )

