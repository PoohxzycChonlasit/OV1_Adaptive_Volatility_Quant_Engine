"""Offline synthetic BTC call lab composed from OV1 Risk Authority and PaperJournal."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import random
import tempfile
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_HALF_EVEN, localcontext
from pathlib import Path
from typing import Literal

from ov1.accounting.paper_ledger import PaperJournal, PaperJournalProjectionSnapshot
from ov1.domain.enums import OrderMode, OrderSide
from ov1.domain.models import OrderIntent
from ov1.execution.paper import (
    SYNTHETIC_LONG_CALL_INSTRUMENT,
    SYNTHETIC_STRATEGY_ID,
    PaperCommand,
    PaperFill,
    PaperIntent,
    SyntheticBtcUsdcOptionContract,
)
from ov1.quant.valuation.black76 import (
    Black76CallMetrics,
    black76_call_metrics,
    black76_call_strike_for_delta,
)
from ov1.risk.bankroll import (
    BankrollSnapshot,
    Currency,
    LossEvidenceState,
    OpenRiskState,
    TreasurySnapshot,
    long_premium_realistic_loss,
    synthetic_quantity_granularity,
)
from ov1.risk.money_management import FractionInput, REQUIRED_FRACTION_INPUTS
from ov1.risk.paper_entry_gate import (
    PaperActionGateResult,
    PaperEntryRiskInputs,
    PaperGateStatus,
    evaluate_paper_action_gate,
)
from ov1.strategies.btc_long_call import (
    BtcLongCallAction,
    BtcLongCallParameters,
    decide_btc_long_call,
)


ENGINE_ID = "ov1.synthetic_options_lab.v1"
PATH_GENERATOR_ID = "ov1.synthetic_btc_path.gaussian_iv_cycle.v1"
INITIAL_NAV_USDC = Decimal("100.00")
YEAR_SECONDS = Decimal("31536000")
BPS = Decimal("10000")
MONEY_QUANTUM = Decimal("0.00000001")
MAX_SWEEP_TRIALS = 64
SYNTHETIC_START_UTC = datetime(2020, 1, 1, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class SyntheticObservation:
    index: int
    timestamp_utc: datetime
    forward_usdc_per_btc: Decimal
    annualized_iv: Decimal


@dataclass(frozen=True, slots=True)
class SyntheticCallQuote:
    metrics: Black76CallMetrics
    bid_usdc_per_btc: Decimal
    ask_usdc_per_btc: Decimal


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    bar_index: int
    strategy_action: str
    strategy_reason: str
    gate_action: str
    gate_reason: str
    quantity_btc: Decimal


@dataclass(frozen=True, slots=True)
class JournalSessionReceipt:
    session_id: str
    fixture_id: str
    starting_cash_usdc: Decimal
    ending_cash_usdc: Decimal
    fees_paid_usdc: Decimal
    event_count: int
    terminal_hash: str
    replay_consistent: bool


@dataclass(frozen=True, slots=True)
class SimulatedTrade:
    trade_index: int
    entry_bar_index: int
    exit_bar_index: int
    entry_time_utc: str
    exit_time_utc: str
    exit_reason: str
    strike_usdc_per_btc: Decimal
    quantity_btc: Decimal
    entry_mid_usdc_per_btc: Decimal
    entry_fill_usdc_per_btc: Decimal
    exit_mid_usdc_per_btc: Decimal
    exit_fill_usdc_per_btc: Decimal
    entry_fee_usdc: Decimal
    exit_fee_usdc: Decimal
    gross_pnl_usdc: Decimal
    net_pnl_usdc: Decimal
    spread_slippage_usdc: Decimal


@dataclass(frozen=True, slots=True)
class SimulationResult:
    classification: Literal["SYNTHETIC_SCENARIO_ONLY"]
    engine_id: str
    strategy_id: str
    seed: int
    observation_count: int
    path_sha256: str
    parameters: BtcLongCallParameters
    starting_nav_usdc: Decimal
    ending_cash_usdc: Decimal
    net_pnl_usdc: Decimal
    net_return_fraction: Decimal
    maximum_drawdown_fraction: Decimal
    signal_count: int
    completed_trades: int
    cash_decisions: int
    hold_decisions: int
    exposure_hours: int
    cash_exposure_fraction: Decimal
    buy_turnover_usdc: Decimal
    sell_turnover_usdc: Decimal
    fees_paid_usdc: Decimal
    spread_slippage_usdc: Decimal
    cash_benchmark_return_fraction: Decimal
    synthetic_underlying_buy_hold_return_fraction: Decimal
    trades: tuple[SimulatedTrade, ...]
    decisions: tuple[DecisionRecord, ...]
    equity_curve_usdc: tuple[Decimal, ...]
    journal_last_hash: str
    journal_session_count: int
    journal_sessions: tuple[JournalSessionReceipt, ...]
    journal_event_count: int
    risk_decision_event_count: int
    journal_replay_consistent: bool
    external_market_data_requests: int
    exchange_order_attempts: int
    paper_fill_count: int


@dataclass(frozen=True, slots=True)
class SweepResult:
    classification: Literal["SYNTHETIC_SCENARIO_ONLY"]
    engine_id: str
    seed: int
    path_sha256: str
    trials: tuple[SimulationResult, ...]


@dataclass(frozen=True, slots=True)
class _OpenPosition:
    contract: SyntheticBtcUsdcOptionContract
    entry_bar_index: int
    entry_timestamp: datetime
    quantity_btc: Decimal
    entry_mid: Decimal
    entry_fill: Decimal
    entry_fee: Decimal
    realized_pnl_before_entry: Decimal


def _d(value: float, quantum: Decimal = MONEY_QUANTUM) -> Decimal:
    if not math.isfinite(value):
        raise ValueError("synthetic generator or pricing model produced a non-finite value")
    with localcontext() as context:
        context.prec = 50
        context.rounding = ROUND_HALF_EVEN
        return Decimal(str(value)).quantize(quantum)


def _canonical(value: object) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _params_dict(parameters: BtcLongCallParameters) -> dict[str, object]:
    return {
        item.name: (
            format(getattr(parameters, item.name), "f")
            if type(getattr(parameters, item.name)) is Decimal
            else getattr(parameters, item.name)
        )
        for item in fields(parameters)
    }


def generate_synthetic_observations(
    *, seed: int, count: int, start_at_utc: datetime
) -> tuple[SyntheticObservation, ...]:
    """Create a deterministic scenario path, never market data."""
    if type(seed) is not int or seed < 0 or type(count) is not int or count < 2:
        raise ValueError("seed must be nonnegative and count must be at least two")
    if (
        type(start_at_utc) is not datetime
        or start_at_utc.tzinfo is None
        or start_at_utc.utcoffset() != timedelta(0)
    ):
        raise ValueError("start_at_utc must be timezone-aware UTC")
    rng = random.Random(seed)
    forward = 60000.0
    output: list[SyntheticObservation] = []
    for index in range(count):
        if index:
            forward *= math.exp(rng.gauss(0.0, 0.006))
        iv = min(1.20, max(0.30, 0.72 + 0.06 * math.sin(index / 10.0) + rng.gauss(0.0, 0.025)))
        output.append(
            SyntheticObservation(
                index=index,
                timestamp_utc=start_at_utc + timedelta(hours=index),
                forward_usdc_per_btc=_d(forward),
                annualized_iv=_d(iv, Decimal("0.00000001")),
            )
        )
    return tuple(output)


def _path_sha256(observations: tuple[SyntheticObservation, ...], seed: int) -> str:
    return _sha256(
        _canonical(
            {
                "generator_id": PATH_GENERATOR_ID,
                "seed": seed,
                "observations": [
                    {
                        "index": row.index,
                        "forward": format(row.forward_usdc_per_btc, "f"),
                        "iv": format(row.annualized_iv, "f"),
                    }
                    for row in observations
                ],
            }
        )
    )


def _quote(
    *,
    forward: Decimal,
    strike: Decimal,
    volatility: Decimal,
    tau_years: Decimal,
    parameters: BtcLongCallParameters,
) -> SyntheticCallQuote:
    metrics = black76_call_metrics(
        forward_usdc_per_btc=forward,
        strike_usdc_per_btc=strike,
        annualized_volatility=volatility,
        time_to_expiry_years=tau_years,
    )
    side_offset_bps = parameters.spread_bps_full / Decimal("2") + parameters.slippage_bps_per_side
    offset = side_offset_bps / BPS
    with localcontext() as context:
        context.prec = 50
        bid = (metrics.call_price_usdc_per_btc * (Decimal("1") - offset)).quantize(MONEY_QUANTUM)
        ask = (metrics.call_price_usdc_per_btc * (Decimal("1") + offset)).quantize(MONEY_QUANTUM)
    if metrics.call_price_usdc_per_btc <= 0 or bid <= 0 or ask < bid:
        raise ValueError("synthetic option quote is not positive and ordered")
    return SyntheticCallQuote(metrics, bid, ask)


def _fee(quantity: Decimal, price: Decimal, fee_bps: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = 50
        return (quantity * price * fee_bps / BPS).quantize(
            MONEY_QUANTUM, rounding=ROUND_HALF_EVEN
        )


def _risk_inputs(
    projection: PaperJournalProjectionSnapshot,
    parameters: BtcLongCallParameters,
    instrument_id: str,
    quote: SyntheticCallQuote,
) -> PaperEntryRiskInputs | None:
    state = projection.final_state
    if (
        state is None
        or state.position_quantity != 0
        or state.cash_balance <= parameters.fee_reserve_usdc
    ):
        return None
    cash = state.cash_balance
    reserve = parameters.fee_reserve_usdc
    bankroll = BankrollSnapshot(
        currency=Currency.USDC,
        total_strategy_nav=cash,
        active_trading_capital=cash,
        venue_equity=cash,
        free_collateral=cash - reserve,
        hedge_reserve=Decimal("0"),
        fee_reserve=reserve,
        settlement_reserve=Decimal("0"),
        open_risk=Decimal("0"),
        open_risk_state=OpenRiskState.VERIFIED_ZERO,
        locked_requirements=Decimal("0"),
    )
    treasury = TreasurySnapshot(
        currency=Currency.USDC,
        total_strategy_nav=cash,
        off_venue_reserve=Decimal("0"),
        venue_working_capital=cash,
        strategy_allocation=cash - reserve,
        hedge_reserve=Decimal("0"),
        fee_settlement_buffer=reserve,
        profit_lock=Decimal("0"),
        withdrawable_cash=Decimal("0"),
    )
    fractions = tuple(
        FractionInput(
            name=name,
            value=parameters.risk_per_trade_fraction if name == "f_strategy" else Decimal("1"),
            source="OV1_OPTIONS_LAB_SYNTHETIC_SCENARIO",
            evidence_status="SYNTHETIC_SCENARIO_ONLY",
            applicable=True,
            calibrated=False,
        )
        for name in REQUIRED_FRACTION_INPUTS
    )
    entry_fee = quote.ask_usdc_per_btc * parameters.fee_bps_per_side / BPS
    exit_fee = quote.metrics.call_price_usdc_per_btc * parameters.fee_bps_per_side / BPS
    entry_cost = quote.ask_usdc_per_btc - quote.metrics.call_price_usdc_per_btc + entry_fee
    exit_cost = quote.metrics.call_price_usdc_per_btc - quote.bid_usdc_per_btc + exit_fee
    stress_reserve = quote.metrics.call_price_usdc_per_btc * parameters.stress_reserve_bps / BPS
    loss = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=quote.ask_usdc_per_btc,
        entry_execution_cost_per_btc=entry_cost,
        modeled_exit_execution_cost_per_btc=exit_cost,
        hedge_reserve_per_btc=Decimal("0"),
        stress_reserve_per_btc=stress_reserve,
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    granularity = synthetic_quantity_granularity(
        instrument_id=instrument_id,
        quantity_step=parameters.quantity_step_btc,
        minimum_quantity=parameters.minimum_quantity_btc,
        scenario_id="python-options-lab-synthetic-v1",
    )
    return PaperEntryRiskInputs(
        journal_last_hash=state.last_hash,
        journal_cash_balance_usdc=cash,
        bankroll_snapshot=bankroll,
        treasury_snapshot=treasury,
        fraction_inputs=fractions,
        realistic_loss=loss,
        granularity=granularity,
    )


def _command(
    *,
    command_id: str,
    fixture_id: str,
    side: OrderSide,
    quantity: Decimal,
    price: Decimal,
    fee: Decimal,
    timestamp: datetime,
    contract: SyntheticBtcUsdcOptionContract,
) -> PaperCommand:
    exact_quantity = float(quantity)
    if Decimal(str(exact_quantity)) != quantity:
        raise ValueError("quantity is not exactly representable by the existing paper intent")
    intent_id = f"{command_id}-intent"
    order = OrderIntent(
        intent_id=intent_id,
        strategy_id=SYNTHETIC_STRATEGY_ID,
        instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
        side=side,
        quantity=exact_quantity,
        mode=OrderMode.PAPER,
        created_at=timestamp,
    )
    intent = PaperIntent(
        command_id=command_id,
        fixture_id=fixture_id,
        order=order,
        quantity=quantity,
        option_contract=contract,
    )
    fill = PaperFill(
        fill_id=f"{command_id}-fill",
        intent_id=intent_id,
        fixture_id=fixture_id,
        instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
        side=side,
        quantity=quantity,
        price=price,
        fee=fee,
        timestamp=timestamp,
    )
    return PaperCommand(intent=intent, fill=fill)


def _persist(
    journal: PaperJournal,
    *,
    quote_id: str,
    requested_action: Literal["BUY", "CLOSE", "NO_TRADE"],
    reason: str,
    source_identity: str,
    timestamp: datetime,
    gate: PaperActionGateResult,
    command: PaperCommand | None = None,
) -> bool:
    allowed = (
        requested_action == gate.action
        and gate.status is PaperGateStatus.PAPER_ACTION_ALLOWED
    )
    action: Literal["BUY", "CLOSE", "NO_TRADE"] = requested_action if allowed else "NO_TRADE"
    journal_reason = reason if allowed or requested_action == "NO_TRADE" else gate.reason_code
    journal.apply_synthetic_decision(
        quote_id=quote_id,
        action=action,
        reason_code=journal_reason,
        source_identity=source_identity,
        risk_decision_identity=gate.risk_decision_identity,
        risk_decision=gate.to_dict(),
        occurred_at_utc=timestamp,
        command=command if allowed else None,
    )
    return allowed


def _max_drawdown(values: tuple[Decimal, ...]) -> Decimal:
    peak = values[0]
    worst = Decimal("0")
    for value in values:
        peak = max(peak, value)
        if peak > 0:
            worst = max(worst, (peak - value) / peak)
    return worst


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _new_journal(
    directory: str,
    run_hash: str,
    session_index: int,
    starting_cash: Decimal,
    session_opened_at_utc: datetime,
) -> tuple[PaperJournal, Path]:
    path = Path(directory) / f"paper-{session_index:03d}.sqlite3"
    journal = PaperJournal(
        path,
        session_id=f"lab-{run_hash[:26]}-{session_index:03d}",
        fixture_id=f"lab-{run_hash[:18]}-{session_index:03d}",
        starting_cash=starting_cash,
        session_opened_at_utc=session_opened_at_utc,
    )
    return journal, path


def run_synthetic_simulation(
    parameters: BtcLongCallParameters,
    *,
    seed: int = 3401,
    observation_count: int = 168,
) -> SimulationResult:
    """Run one seeded synthetic path through Risk Authority and PaperJournal."""
    if type(parameters) is not BtcLongCallParameters:
        raise TypeError("simulation requires BtcLongCallParameters")
    if type(seed) is not int or seed < 0:
        raise ValueError("seed must be a nonnegative integer")
    if (
        type(observation_count) is not int
        or observation_count < parameters.holding_period_hours + 2
    ):
        raise ValueError("observation_count must leave a complete synthetic exit window")

    param_hash = _sha256(_canonical(_params_dict(parameters)))
    run_hash = _sha256(f"{ENGINE_ID}|{param_hash}|{seed}|{observation_count}")
    with tempfile.TemporaryDirectory(prefix="ov1-options-lab-") as directory:
        session_index = 0
        journal, database_path = _new_journal(
            directory, run_hash, session_index, INITIAL_NAV_USDC, SYNTHETIC_START_UTC
        )
        journals = [journal]
        database_paths = [database_path]
        observations = generate_synthetic_observations(
            seed=seed,
            count=observation_count,
            start_at_utc=SYNTHETIC_START_UTC + timedelta(hours=1),
        )
        path_hash = _path_sha256(observations, seed)
        position: _OpenPosition | None = None
        trades: list[SimulatedTrade] = []
        decisions: list[DecisionRecord] = []
        equity: list[Decimal] = [INITIAL_NAV_USDC]
        signal_count = 0
        cash_decisions = 0
        hold_decisions = 0
        exposure_hours = 0
        buy_turnover = Decimal("0")
        sell_turnover = Decimal("0")
        spread_slippage = Decimal("0")

        for row in observations:
            state = journal.state()
            quote: SyntheticCallQuote | None = None
            candidate_contract: SyntheticBtcUsdcOptionContract | None = None

            if position is None:
                decision = decide_btc_long_call(
                    parameters,
                    implied_volatility=row.annualized_iv,
                    bar_index=row.index,
                    observation_count=observation_count,
                )
                if decision.action is BtcLongCallAction.BUY_CALL:
                    tau = parameters.days_to_expiry / Decimal("365")
                    strike = black76_call_strike_for_delta(
                        forward_usdc_per_btc=row.forward_usdc_per_btc,
                        target_forward_delta=parameters.target_delta,
                        annualized_volatility=row.annualized_iv,
                        time_to_expiry_years=tau,
                    )
                    quote = _quote(
                        forward=row.forward_usdc_per_btc,
                        strike=strike,
                        volatility=row.annualized_iv,
                        tau_years=tau,
                        parameters=parameters,
                    )
                    candidate_contract = SyntheticBtcUsdcOptionContract(
                        option_id=f"SYNTHETIC_BTC_CALL_{run_hash[:10]}_{len(trades):03d}",
                        option_type="call",
                        strike_usdc_per_btc=strike,
                        expiry_utc=row.timestamp_utc
                        + timedelta(seconds=float(parameters.days_to_expiry * Decimal("86400"))),
                        is_daily_expiry=False,
                    )
            else:
                tau = Decimal(
                    str((position.contract.expiry_utc - row.timestamp_utc).total_seconds())
                ) / YEAR_SECONDS
                if tau <= 0:
                    raise RuntimeError(
                        "synthetic strategy reached expiry before its configured exit"
                    )
                quote = _quote(
                    forward=row.forward_usdc_per_btc,
                    strike=position.contract.strike_usdc_per_btc,
                    volatility=row.annualized_iv,
                    tau_years=tau,
                    parameters=parameters,
                )
                decision = decide_btc_long_call(
                    parameters,
                    implied_volatility=row.annualized_iv,
                    bar_index=row.index,
                    observation_count=observation_count,
                    current_bid=quote.bid_usdc_per_btc,
                    entry_fill_price=position.entry_fill,
                    entry_bar_index=position.entry_bar_index,
                )

            source_id = path_hash
            quote_id = f"bar-{row.index:04d}"
            if decision.action is BtcLongCallAction.BUY_CALL:
                signal_count += 1
                if quote is None or candidate_contract is None:
                    raise RuntimeError("entry signal has no synthetic option quote")
                if state.opened_once and state.position_quantity == 0:
                    session_index += 1
                    journal, database_path = _new_journal(
                        directory,
                        run_hash,
                        session_index,
                        state.cash_balance,
                        row.timestamp_utc - timedelta(microseconds=1),
                    )
                    journals.append(journal)
                    database_paths.append(database_path)
                    state = journal.state()
                projection = PaperJournal.read_only_projection(database_path)
                risk = _risk_inputs(
                    projection, parameters, candidate_contract.option_id, quote
                )
                gate = evaluate_paper_action_gate(
                    projection,
                    "BUY",
                    risk_inputs=risk,
                    requested_instrument_id=candidate_contract.option_id,
                )
                if gate.status is PaperGateStatus.PAPER_ACTION_ALLOWED and gate.action == "BUY":
                    quantity = gate.quantity_btc
                    fill_price = quote.ask_usdc_per_btc
                    fee_amount = _fee(quantity, fill_price, parameters.fee_bps_per_side)
                    if quantity * fill_price + fee_amount > state.cash_balance:
                        raise RuntimeError("risk-authorized debit exceeded synthetic paper cash")
                    command = _command(
                        command_id=f"{state.session_id}-b{row.index:04d}-buy",
                        fixture_id=state.fixture_id,
                        side=OrderSide.BUY,
                        quantity=quantity,
                        price=fill_price,
                        fee=fee_amount,
                        timestamp=row.timestamp_utc,
                        contract=candidate_contract,
                    )
                    if not _persist(
                        journal,
                        quote_id=quote_id,
                        requested_action="BUY",
                        reason=decision.reason,
                        source_identity=source_id,
                        timestamp=row.timestamp_utc,
                        gate=gate,
                        command=command,
                    ):
                        raise RuntimeError("risk gate changed before synthetic entry was journaled")
                    position = _OpenPosition(
                        contract=candidate_contract,
                        entry_bar_index=row.index,
                        entry_timestamp=row.timestamp_utc,
                        quantity_btc=quantity,
                        entry_mid=quote.metrics.call_price_usdc_per_btc,
                        entry_fill=fill_price,
                        entry_fee=fee_amount,
                        realized_pnl_before_entry=state.realized_pnl,
                    )
                    buy_turnover += quantity * fill_price
                    spread_slippage += quantity * (fill_price - position.entry_mid)
                    decisions.append(
                        DecisionRecord(row.index, decision.action.value, decision.reason,
                                       "BUY", gate.reason_code, quantity)
                    )
                else:
                    _persist(
                        journal,
                        quote_id=quote_id,
                        requested_action="BUY",
                        reason=gate.reason_code,
                        source_identity=source_id,
                        timestamp=row.timestamp_utc,
                        gate=gate,
                    )
                    decisions.append(
                        DecisionRecord(row.index, decision.action.value, decision.reason,
                                       "NO_TRADE", gate.reason_code, Decimal("0"))
                    )
            elif decision.action is BtcLongCallAction.CLOSE_CALL:
                if position is None or quote is None:
                    raise RuntimeError("close signal has no synthetic position or quote")
                projection = PaperJournal.read_only_projection(database_path)
                gate = evaluate_paper_action_gate(
                    projection, "CLOSE",
                    requested_instrument_id=position.contract.option_id,
                )
                if gate.status is not PaperGateStatus.PAPER_ACTION_ALLOWED:
                    raise RuntimeError("risk gate rejected a risk-reducing full close")
                quantity = gate.quantity_btc
                fill_price = quote.bid_usdc_per_btc
                fee_amount = _fee(quantity, fill_price, parameters.fee_bps_per_side)
                command = _command(
                    command_id=f"{state.session_id}-b{row.index:04d}-sell",
                    fixture_id=state.fixture_id,
                    side=OrderSide.SELL,
                    quantity=quantity,
                    price=fill_price,
                    fee=fee_amount,
                    timestamp=row.timestamp_utc,
                    contract=position.contract,
                )
                if not _persist(
                    journal,
                    quote_id=quote_id,
                    requested_action="CLOSE",
                    reason=decision.reason,
                    source_identity=source_id,
                    timestamp=row.timestamp_utc,
                    gate=gate,
                    command=command,
                ):
                    raise RuntimeError("risk gate changed before synthetic close was journaled")
                final_state = journal.state()
                net_pnl = final_state.realized_pnl - position.realized_pnl_before_entry
                gross_pnl = quantity * (
                    quote.metrics.call_price_usdc_per_btc - position.entry_mid
                )
                computed_net = (
                    quantity * (fill_price - position.entry_fill)
                    - position.entry_fee
                    - fee_amount
                )
                if net_pnl != computed_net:
                    raise RuntimeError("paper ledger and synthetic net PnL disagree")
                drag = quantity * (
                    position.entry_fill - position.entry_mid
                    + quote.metrics.call_price_usdc_per_btc - fill_price
                )
                trades.append(
                    SimulatedTrade(
                        trade_index=len(trades),
                        entry_bar_index=position.entry_bar_index,
                        exit_bar_index=row.index,
                        entry_time_utc=_iso(position.entry_timestamp),
                        exit_time_utc=_iso(row.timestamp_utc),
                        exit_reason=decision.reason,
                        strike_usdc_per_btc=position.contract.strike_usdc_per_btc,
                        quantity_btc=quantity,
                        entry_mid_usdc_per_btc=position.entry_mid,
                        entry_fill_usdc_per_btc=position.entry_fill,
                        exit_mid_usdc_per_btc=quote.metrics.call_price_usdc_per_btc,
                        exit_fill_usdc_per_btc=fill_price,
                        entry_fee_usdc=position.entry_fee,
                        exit_fee_usdc=fee_amount,
                        gross_pnl_usdc=gross_pnl,
                        net_pnl_usdc=net_pnl,
                        spread_slippage_usdc=drag,
                    )
                )
                sell_turnover += quantity * fill_price
                spread_slippage += quantity * (
                    quote.metrics.call_price_usdc_per_btc - fill_price
                )
                exposure_hours += row.index - position.entry_bar_index
                position = None
                decisions.append(
                    DecisionRecord(row.index, decision.action.value, decision.reason,
                                   "CLOSE", gate.reason_code, quantity)
                )
            else:
                if decision.action is BtcLongCallAction.CASH:
                    cash_decisions += 1
                elif decision.action is BtcLongCallAction.HOLD:
                    hold_decisions += 1
                projection = PaperJournal.read_only_projection(database_path)
                gate = evaluate_paper_action_gate(projection, "NO_TRADE")
                _persist(
                    journal,
                    quote_id=quote_id,
                    requested_action="NO_TRADE",
                    reason=decision.reason,
                    source_identity=source_id,
                    timestamp=row.timestamp_utc,
                    gate=gate,
                )
                decisions.append(
                    DecisionRecord(row.index, decision.action.value, decision.reason,
                                   "NO_TRADE", decision.reason, Decimal("0"))
                )

            after = journal.state()
            if position is None:
                equity.append(after.cash_balance)
            else:
                if quote is None:
                    raise RuntimeError("open position lacks a current synthetic quote")
                exit_fee = _fee(
                    position.quantity_btc, quote.bid_usdc_per_btc, parameters.fee_bps_per_side
                )
                equity.append(
                    after.cash_balance
                    + position.quantity_btc * quote.bid_usdc_per_btc
                    - exit_fee
                )

        final_state = journal.state()
        if final_state.position_quantity != 0 or position is not None:
            raise RuntimeError("path ended with open exposure; no forced close was added")
        all_events = []
        replay_consistent = True
        total_fees = Decimal("0")
        session_receipts: list[JournalSessionReceipt] = []
        prior_session_cash = INITIAL_NAV_USDC
        for session, session_path in zip(journals, database_paths, strict=True):
            session_state = session.state()
            replay = PaperJournal.read_only_snapshot(session_path)
            session_replay = replay.status == "AVAILABLE" and replay.state == session_state
            replay_consistent = replay_consistent and session_replay
            if session_state.initial_cash != prior_session_cash:
                raise RuntimeError("paper session compounding balance chain is inconsistent")
            session_events = session.events()
            all_events.extend(session_events)
            total_fees += session_state.fees_paid
            session_receipts.append(
                JournalSessionReceipt(
                    session_id=session_state.session_id,
                    fixture_id=session_state.fixture_id,
                    starting_cash_usdc=session_state.initial_cash,
                    ending_cash_usdc=session_state.cash_balance,
                    fees_paid_usdc=session_state.fees_paid,
                    event_count=len(session_events),
                    terminal_hash=session_state.last_hash,
                    replay_consistent=session_replay,
                )
            )
            prior_session_cash = session_state.cash_balance
        if prior_session_cash != final_state.cash_balance:
            raise RuntimeError("final paper cash differs from the session chain")
        if not replay_consistent:
            raise RuntimeError("paper journal restart/replay did not reproduce final state")
        risk_events = 0
        for event in all_events:
            if event.event_type == "PAPER_DECISION":
                payload = json.loads(event.payload_json)
                risk_events += payload.get("risk_decision_identity") is not None
        net_pnl = final_state.cash_balance - INITIAL_NAV_USDC
        underlying_return = (
            observations[-1].forward_usdc_per_btc / observations[0].forward_usdc_per_btc
        ) - Decimal("1")
        return SimulationResult(
            classification="SYNTHETIC_SCENARIO_ONLY",
            engine_id=ENGINE_ID,
            strategy_id="ov1.strategy.btc_long_call.v1",
            seed=seed,
            observation_count=observation_count,
            path_sha256=path_hash,
            parameters=parameters,
            starting_nav_usdc=INITIAL_NAV_USDC,
            ending_cash_usdc=final_state.cash_balance,
            net_pnl_usdc=net_pnl,
            net_return_fraction=net_pnl / INITIAL_NAV_USDC,
            maximum_drawdown_fraction=_max_drawdown(tuple(equity)),
            signal_count=signal_count,
            completed_trades=len(trades),
            cash_decisions=cash_decisions,
            hold_decisions=hold_decisions,
            exposure_hours=exposure_hours,
            cash_exposure_fraction=max(
                Decimal("0"), Decimal("1") - Decimal(exposure_hours) / Decimal(observation_count)
            ),
            buy_turnover_usdc=buy_turnover,
            sell_turnover_usdc=sell_turnover,
            fees_paid_usdc=total_fees,
            spread_slippage_usdc=spread_slippage,
            cash_benchmark_return_fraction=Decimal("0"),
            synthetic_underlying_buy_hold_return_fraction=underlying_return,
            trades=tuple(trades),
            decisions=tuple(decisions),
            equity_curve_usdc=tuple(equity),
            journal_last_hash=final_state.last_hash,
            journal_session_count=len(journals),
            journal_sessions=tuple(session_receipts),
            journal_event_count=len(all_events),
            risk_decision_event_count=risk_events,
            journal_replay_consistent=replay_consistent,
            external_market_data_requests=0,
            exchange_order_attempts=0,
            paper_fill_count=sum(
                event.event_type in {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"} for event in all_events
            ),
        )


def run_parameter_sweep(
    parameter_sets: tuple[BtcLongCallParameters, ...],
    *,
    seed: int = 3401,
    observation_count: int = 168,
) -> SweepResult:
    """Compare a bounded parameter set on one same-seed synthetic path."""
    if type(parameter_sets) is not tuple or not parameter_sets:
        raise ValueError("parameter_sets must be a nonempty tuple")
    if len(parameter_sets) > MAX_SWEEP_TRIALS:
        raise ValueError(f"synthetic sweep limit is {MAX_SWEEP_TRIALS} trials")
    trials = tuple(
        run_synthetic_simulation(p, seed=seed, observation_count=observation_count)
        for p in parameter_sets
    )
    hashes = {trial.path_sha256 for trial in trials}
    if len(hashes) != 1:
        raise RuntimeError("parameter trials did not share one synthetic market path")
    return SweepResult(
        "SYNTHETIC_SCENARIO_ONLY", ENGINE_ID, seed, trials[0].path_sha256, trials
    )


def _trade_dict(trade: SimulatedTrade) -> dict[str, object]:
    return {
        item.name: (
            format(getattr(trade, item.name), "f")
            if type(getattr(trade, item.name)) is Decimal
            else getattr(trade, item.name)
        )
        for item in fields(trade)
    }


def _decision_dict(item: DecisionRecord) -> dict[str, object]:
    return {
        "bar_index": item.bar_index,
        "strategy_action": item.strategy_action,
        "strategy_reason": item.strategy_reason,
        "gate_action": item.gate_action,
        "gate_reason": item.gate_reason,
        "quantity_btc": format(item.quantity_btc, "f"),
    }


def _trial_dict(trial: SimulationResult) -> dict[str, object]:
    metrics: dict[str, object] = {}
    for item in fields(trial):
        name = item.name
        value = getattr(trial, name)
        if type(value) is Decimal:
            metrics[name] = format(value, "f")
        elif name in {"trades", "decisions", "equity_curve_usdc", "parameters", "journal_sessions"}:
            continue
        elif name in {"journal_last_hash", "journal_event_count", "risk_decision_event_count",
                      "journal_replay_consistent", "paper_fill_count",
                      "external_market_data_requests", "exchange_order_attempts"}:
            continue
        elif name != "classification":
            metrics[name] = value
    metrics["parameters"] = _params_dict(trial.parameters)
    metrics["trades"] = [_trade_dict(trade) for trade in trial.trades]
    metrics["decisions"] = [_decision_dict(decision) for decision in trial.decisions]
    metrics["equity_curve_usdc"] = [format(value, "f") for value in trial.equity_curve_usdc]
    metrics["paper_journal"] = {
        "last_hash": trial.journal_last_hash,
        "session_count": trial.journal_session_count,
        "sessions": [
            {
                "session_id": session.session_id,
                "fixture_id": session.fixture_id,
                "starting_cash_usdc": format(session.starting_cash_usdc, "f"),
                "ending_cash_usdc": format(session.ending_cash_usdc, "f"),
                "fees_paid_usdc": format(session.fees_paid_usdc, "f"),
                "event_count": session.event_count,
                "terminal_hash": session.terminal_hash,
                "replay_consistent": session.replay_consistent,
            }
            for session in trial.journal_sessions
        ],
        "event_count": trial.journal_event_count,
        "risk_decision_event_count": trial.risk_decision_event_count,
        "replay_consistent": trial.journal_replay_consistent,
    }
    metrics["execution_boundary"] = {
        "external_market_data_requests": trial.external_market_data_requests,
        "exchange_order_attempts": trial.exchange_order_attempts,
        "paper_fill_count": trial.paper_fill_count,
    }
    return metrics


def _atomic_write(path: Path, payload: bytes) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(payload)
    os.replace(temporary, path)


def export_sweep(sweep: SweepResult, output_directory: Path) -> dict[str, str]:
    """Write reproducible JSON, comparison CSV and SHA-256 manifest."""
    if type(sweep) is not SweepResult:
        raise TypeError("export requires SweepResult")
    output = Path(output_directory).expanduser()
    output.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": "ov1-options-lab-sweep/v1",
        "classification": sweep.classification,
        "engine_id": sweep.engine_id,
        "seed": sweep.seed,
        "path_sha256": sweep.path_sha256,
        "selection_warning": "Synthetic comparison only; not historical or live Alpha.",
        "trials": [_trial_dict(trial) for trial in sweep.trials],
    }
    json_bytes = (json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    table = io.StringIO(newline="")
    writer = csv.writer(table, lineterminator="\n")
    writer.writerow(
        ("trial", "parameters_json", "net_pnl_usdc", "net_return_fraction",
         "max_drawdown_fraction", "completed_trades", "fees_paid_usdc",
         "buy_turnover_usdc", "sell_turnover_usdc", "cash_exposure_fraction")
    )
    for index, trial in enumerate(sweep.trials):
        writer.writerow(
            (index, _canonical(_params_dict(trial.parameters)),
             format(trial.net_pnl_usdc, "f"), format(trial.net_return_fraction, "f"),
             format(trial.maximum_drawdown_fraction, "f"), trial.completed_trades,
             format(trial.fees_paid_usdc, "f"), format(trial.buy_turnover_usdc, "f"),
             format(trial.sell_turnover_usdc, "f"),
             format(trial.cash_exposure_fraction, "f"))
        )
    csv_bytes = table.getvalue().encode("utf-8")
    manifest = {
        "schema": "ov1-options-lab-export-manifest/v1",
        "classification": "SYNTHETIC_SCENARIO_ONLY",
        "engine_id": sweep.engine_id,
        "seed": sweep.seed,
        "path_sha256": sweep.path_sha256,
        "files": {
            "options_lab_sweep.json": hashlib.sha256(json_bytes).hexdigest(),
            "options_lab_trials.csv": hashlib.sha256(csv_bytes).hexdigest(),
        },
    }
    manifest_bytes = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    json_path = output / "options_lab_sweep.json"
    csv_path = output / "options_lab_trials.csv"
    manifest_path = output / "options_lab_manifest.json"
    _atomic_write(json_path, json_bytes)
    _atomic_write(csv_path, csv_bytes)
    _atomic_write(manifest_path, manifest_bytes)
    return {
        "json": str(json_path),
        "csv": str(csv_path),
        "manifest": str(manifest_path),
        "json_sha256": hashlib.sha256(json_bytes).hexdigest(),
        "csv_sha256": hashlib.sha256(csv_bytes).hexdigest(),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
    }
