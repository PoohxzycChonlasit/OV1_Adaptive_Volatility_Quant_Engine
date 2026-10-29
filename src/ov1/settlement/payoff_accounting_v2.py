"""Versioned payoff-accounting repair candidate; synthetic/offline only."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Sequence

ENTRY_TAKER_RATE = Decimal("0.0003")
TRADING_FEE_CAP = Decimal("0.07")
BTC_DELIVERY_FEE_RATE = Decimal("0.00015")
DELIVERY_FEE_VALUE_CAP = Decimal("0.125")


def D(value: Decimal | float | int | str) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


@dataclass(frozen=True)
class PayoffOutcome:
    terminal_index_price: Decimal
    intrinsic_per_btc: Decimal
    gross_settlement_payoff: Decimal
    settlement_fee: Decimal
    net_payoff: Decimal
    conservative_payoff_after_reserve: Decimal


@dataclass(frozen=True)
class CandidatePayoffSummary:
    displayed_ask: Decimal
    tick_size: Decimal
    modeled_execution_price: Decimal
    quantity_btc: Decimal
    entry_premium_debit: Decimal
    entry_fee: Decimal
    entry_debit: Decimal
    uncertainty_reserve: Decimal
    risk_budget: Decimal
    worst_case_economic_loss: Decimal
    risk_gate_required: Decimal
    risk_approved: bool
    is_daily_option: bool
    outcomes: tuple[PayoffOutcome, ...]
    expected_gross_settlement_payoff: Decimal
    expected_settlement_fee: Decimal
    expected_net_payoff: Decimal
    expected_conservative_payoff: Decimal

    @property
    def bootstrap_inputs(self) -> tuple[Decimal, ...]:
        """Outcome-level net payoffs; fees vary by terminal outcome."""
        return tuple(o.net_payoff for o in self.outcomes)

    @property
    def conservative_bootstrap_inputs(self) -> tuple[Decimal, ...]:
        """Separate conservative acceptance inputs after a fixed reserve haircut."""
        return tuple(o.conservative_payoff_after_reserve for o in self.outcomes)


def validate_ask_tick(displayed_ask: Decimal, tick_size: Decimal) -> None:
    if displayed_ask <= 0 or tick_size <= 0:
        raise ValueError("displayed ask and tick size must be positive")
    if displayed_ask % tick_size != 0:
        raise ValueError("displayed ask is not aligned to the instrument price tick")


def standard_taker_fee(index_price: Decimal, option_traded_price: Decimal,
                       quantity_btc: Decimal) -> Decimal:
    """Bybit published non-VIP formula; account-specific tier is not inferred."""
    if min(index_price, option_traded_price, quantity_btc) < 0:
        raise ValueError("fee inputs cannot be negative")
    return min(index_price * ENTRY_TAKER_RATE,
               option_traded_price * TRADING_FEE_CAP) * quantity_btc


def btc_call_delivery_fee(terminal_index_price: Decimal, strike: Decimal,
                          quantity_btc: Decimal, is_daily_option: bool) -> Decimal:
    """Conditional Bybit BTC call delivery fee for one realized expiry outcome.

    Model assumption: terminal index proxy is used as both the fee formula's
    Index Price and Estimate Delivery Price. Actual Bybit delivery basis is
    based on the final-expiry index procedure.
    """
    if min(terminal_index_price, strike, quantity_btc) < 0:
        raise ValueError("settlement fee inputs cannot be negative")
    if is_daily_option:
        return Decimal("0")
    intrinsic_per_btc = max(terminal_index_price - strike, Decimal("0"))
    if intrinsic_per_btc == 0:
        return Decimal("0")
    base_fee_per_btc = terminal_index_price * BTC_DELIVERY_FEE_RATE
    fee_cap_per_btc = intrinsic_per_btc * DELIVERY_FEE_VALUE_CAP
    return min(base_fee_per_btc, fee_cap_per_btc) * quantity_btc


def _summary_from_terminal_prices(
    terminal_index_prices: Sequence[Decimal | float | int | str],
    initial_index_price: Decimal | float | int | str,
    strike: Decimal | float | int | str,
    quantity_btc: Decimal | float | int | str,
    displayed_ask: Decimal | float | int | str,
    tick_size: Decimal | float | int | str,
    current_nav: Decimal | float | int | str,
    is_daily_option: bool,
    risk_fraction: Decimal | float | int | str = Decimal("0.05"),
) -> CandidatePayoffSummary:
    s0, k, q, ask, tick, nav, fraction = map(
        D, (initial_index_price, strike, quantity_btc, displayed_ask,
            tick_size, current_nav, risk_fraction)
    )
    validate_ask_tick(ask, tick)
    if min(s0, k, q, nav) <= 0:
        raise ValueError("index, strike, quantity, and NAV must be positive")
    if fraction <= 0 or fraction > 1:
        raise ValueError("risk fraction must be in (0, 1]")
    if not isinstance(is_daily_option, bool):
        raise TypeError("is_daily_option must be explicit")

    # Ask already crosses the displayed spread. Add one tick once as the
    # modeled adverse entry execution; do not separately charge the spread.
    modeled_execution_price = ask + tick
    entry_premium_debit = q * modeled_execution_price
    entry_fee = standard_taker_fee(s0, modeled_execution_price, q)
    entry_debit = entry_premium_debit + entry_fee

    # The second tick is a risk/uncertainty reserve only, not an economic fee,
    # not a cash debit, and not part of actual net-payoff observations.
    uncertainty_reserve = q * tick
    risk_budget = nav * fraction
    risk_gate_required = entry_debit + uncertainty_reserve

    outcomes = []
    for raw_terminal in terminal_index_prices:
        terminal = D(raw_terminal)
        if terminal <= 0:
            raise ValueError("terminal index prices must be positive")
        intrinsic = max(terminal - k, Decimal("0"))
        gross = intrinsic * q
        settlement_fee = btc_call_delivery_fee(terminal, k, q, is_daily_option)
        net = gross - entry_debit - settlement_fee
        conservative = net - uncertainty_reserve
        outcomes.append(PayoffOutcome(
            terminal_index_price=terminal,
            intrinsic_per_btc=intrinsic,
            gross_settlement_payoff=gross,
            settlement_fee=settlement_fee,
            net_payoff=net,
            conservative_payoff_after_reserve=conservative,
        ))
    if not outcomes:
        raise ValueError("at least one terminal outcome is required")

    count = Decimal(len(outcomes))
    expected_gross = sum((o.gross_settlement_payoff for o in outcomes), Decimal("0")) / count
    expected_fee = sum((o.settlement_fee for o in outcomes), Decimal("0")) / count
    expected_net = sum((o.net_payoff for o in outcomes), Decimal("0")) / count
    expected_conservative = sum((o.conservative_payoff_after_reserve for o in outcomes), Decimal("0")) / count

    # For a fully paid long call, terminal delivery fees are only charged on
    # positive intrinsic value and are capped at 12.5% of that value. Thus
    # worst-case economic loss is the entry debit; reserve is separate.
    return CandidatePayoffSummary(
        displayed_ask=ask,
        tick_size=tick,
        modeled_execution_price=modeled_execution_price,
        quantity_btc=q,
        entry_premium_debit=entry_premium_debit,
        entry_fee=entry_fee,
        entry_debit=entry_debit,
        uncertainty_reserve=uncertainty_reserve,
        risk_budget=risk_budget,
        worst_case_economic_loss=entry_debit,
        risk_gate_required=risk_gate_required,
        risk_approved=risk_gate_required <= risk_budget,
        is_daily_option=is_daily_option,
        outcomes=tuple(outcomes),
        expected_gross_settlement_payoff=expected_gross,
        expected_settlement_fee=expected_fee,
        expected_net_payoff=expected_net,
        expected_conservative_payoff=expected_conservative,
    )


def candidate_payoff_from_terminal_prices(
    terminal_index_prices: Sequence[Decimal | float | int | str],
    initial_index_price: Decimal | float | int | str,
    strike: Decimal | float | int | str,
    quantity_btc: Decimal | float | int | str,
    displayed_ask: Decimal | float | int | str,
    tick_size: Decimal | float | int | str,
    current_nav: Decimal | float | int | str,
    is_daily_option: bool,
    risk_fraction: Decimal | float | int | str = Decimal("0.05"),
) -> CandidatePayoffSummary:
    return _summary_from_terminal_prices(
        terminal_index_prices, initial_index_price, strike, quantity_btc,
        displayed_ask, tick_size, current_nav, is_daily_option, risk_fraction
    )


def candidate_payoff_inputs_v2(
    log_returns: Sequence[Decimal | float | int | str],
    initial_index_price: Decimal | float | int | str,
    strike: Decimal | float | int | str,
    quantity_btc: Decimal | float | int | str,
    displayed_ask: Decimal | float | int | str,
    tick_size: Decimal | float | int | str,
    current_nav: Decimal | float | int | str,
    is_daily_option: bool,
    risk_fraction: Decimal | float | int | str = Decimal("0.05"),
) -> CandidatePayoffSummary:
    s0 = D(initial_index_price)
    with localcontext() as ctx:
        ctx.prec = 34
        terminal = [s0 * D(r).exp() for r in log_returns]
    return _summary_from_terminal_prices(
        terminal, s0, strike, quantity_btc, displayed_ask,
        tick_size, current_nav, is_daily_option, risk_fraction
    )


def circular_block_bootstrap_means(values: Sequence[Decimal], replicates: int = 10_000,
                                   seed: int = 3401, block_days: int = 7) -> list[Decimal]:
    if not values or replicates < 1 or block_days < 1:
        raise ValueError("invalid bootstrap inputs")
    import math
    import random
    rng = random.Random(seed)
    n = len(values)
    blocks_needed = math.ceil(n / block_days)
    results = []
    for _ in range(replicates):
        sample = []
        for _ in range(blocks_needed):
            start = rng.randrange(n)
            sample.extend(values[(start + j) % n] for j in range(block_days))
        sample = sample[:n]
        results.append(sum(sample, Decimal("0")) / Decimal(n))
    return results
