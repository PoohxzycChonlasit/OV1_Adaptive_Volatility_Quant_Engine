"""Fixture-only BTC_USDC linear-option book adapter for the paper journal.

This module deliberately has no market-data or broker client. It accepts only
explicitly synthetic normalized records and converts one validated book action
to the existing :class:`PaperCommand` / :class:`PaperJournal` path.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from collections.abc import Mapping
from typing import Literal, TypedDict

from ov1.accounting.paper_ledger import (
    PaperDecisionResult,
    PaperJournal,
    PaperJournalEvent,
)
from ov1.domain.enums import OrderMode, OrderSide as PaperOrderSide
from ov1.domain.models import OrderIntent
from ov1.execution.economics import (
    CostComponent,
    FeeAssessment,
    FeeSchedule,
    FillState,
    LiquidityRole,
    MarketableFill,
    OrderSide as EconomicsOrderSide,
    estimate_option_trading_fee,
    slippage_cost_component,
    spread_cost_component,
    synthetic_execution_quote,
    walk_marketable_order,
)
from ov1.execution.paper import (
    SYNTHETIC_FIXTURE_LABEL,
    SYNTHETIC_LONG_CALL_INSTRUMENT,
    SYNTHETIC_LONG_PUT_INSTRUMENT,
    SYNTHETIC_STRATEGY_ID,
    PaperCommand,
    PaperFill,
    PaperIntent,
    SyntheticBtcUsdcOptionContract,
)
from ov1.market.data import (
    BookLevel,
    NormalizedCaptureEvent,
    NormalizedIndexPrice,
    NormalizedInstrument,
    NormalizedMarketRecord,
    NormalizedOptionBook,
    is_allowlisted_option_id,
)
from ov1.quant.contracts import CausalDataIdentity

PAPER_STARTING_CASH_USDC = Decimal("100.00")
BTC_USDC_OPTION_RULES_VERSION = "BTC_USDC_LINEAR_OPTIONS_FIXTURE_RULES_V1"
BTC_USDC_OPTION_TICK_RULES_VERSION = "BTC_USDC_LINEAR_OPTION_PRICE_TICKS_V1"
MAX_FIXTURE_BOOKS = 256
_OPTION_ID = re.compile(
    r"^BTC_USDC-(?P<expiry>[0-9]{1,2}[A-Z]{3}[0-9]{2})-"
    r"(?P<strike>[0-9]+(?:\.[0-9]+)?)-(?P<kind>[CP])$"
)


class OptionsPaperAdapterError(ValueError):
    """Fixture input is malformed or cannot be safely interpreted."""


@dataclass(frozen=True, slots=True)
class OptionPriceTickStep:
    """Inclusive upper price boundary and tick, or the final unbounded tick."""

    through_price_inclusive: Decimal | None
    tick_size_usdc_per_btc: Decimal

    def __post_init__(self) -> None:
        if self.through_price_inclusive is not None and (
            type(self.through_price_inclusive) is not Decimal
            or not self.through_price_inclusive.is_finite()
            or self.through_price_inclusive <= 0
        ):
            raise ValueError("tick boundary must be a finite positive Decimal or None")
        if (
            type(self.tick_size_usdc_per_btc) is not Decimal
            or not self.tick_size_usdc_per_btc.is_finite()
            or self.tick_size_usdc_per_btc <= 0
        ):
            raise ValueError("tick size must be a finite positive Decimal")


@dataclass(frozen=True, slots=True)
class BtcUsdcLinearOptionRules:
    """Explicit fixture rules, separate from exchange-account permissions."""

    version: str
    contract_size_btc_per_contract: Decimal
    minimum_quantity_btc: Decimal
    quantity_increment_btc: Decimal
    price_tick_steps: tuple[OptionPriceTickStep, ...]

    def __post_init__(self) -> None:
        if type(self.version) is not str or not self.version:
            raise ValueError("instrument rules require an explicit version")
        for name in (
            "contract_size_btc_per_contract",
            "minimum_quantity_btc",
            "quantity_increment_btc",
        ):
            value = getattr(self, name)
            if type(value) is not Decimal or not value.is_finite() or value <= 0:
                raise ValueError(f"{name} must be a finite positive Decimal")
        if type(self.price_tick_steps) is not tuple or not self.price_tick_steps:
            raise ValueError("price tick rules must be a nonempty immutable tuple")
        if any(type(step) is not OptionPriceTickStep for step in self.price_tick_steps):
            raise ValueError("price tick rules require exact OptionPriceTickStep records")
        boundaries = [step.through_price_inclusive for step in self.price_tick_steps]
        if boundaries[-1] is not None or any(item is None for item in boundaries[:-1]):
            raise ValueError("price tick rules must end with one unbounded final step")
        finite_boundaries = [item for item in boundaries if item is not None]
        if finite_boundaries != sorted(finite_boundaries) or len(set(finite_boundaries)) != len(
            finite_boundaries
        ):
            raise ValueError("price tick boundaries must be strictly increasing")


@dataclass(frozen=True, slots=True)
class BtcUsdcOptionBookFixture:
    """One synthetic, hash-lineaged fixture and its versioned execution assumptions."""

    fixture_id: str
    instrument_record: NormalizedMarketRecord
    index_record: NormalizedMarketRecord
    book_records: tuple[NormalizedMarketRecord, ...]
    rules: BtcUsdcLinearOptionRules
    fee_schedule: FeeSchedule | None
    is_daily_expiry: bool | None = None
    provenance_label: Literal["SYNTHETIC_FIXTURE"] = SYNTHETIC_FIXTURE_LABEL
    max_quote_age: timedelta = timedelta(seconds=2)
    lifecycle_records: tuple[NormalizedMarketRecord, ...] = ()

    def __post_init__(self) -> None:
        if type(self.fixture_id) is not str or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.fixture_id) is None:
            raise ValueError("fixture_id must be a simple 1-64 character identifier")
        if self.provenance_label != SYNTHETIC_FIXTURE_LABEL:
            raise ValueError("options paper fixtures must retain SYNTHETIC_FIXTURE provenance")
        if type(self.instrument_record) is not NormalizedMarketRecord:
            raise ValueError("instrument metadata must use the normalized market record type")
        if type(self.index_record) is not NormalizedMarketRecord:
            raise ValueError("index data must use the normalized market record type")
        if (
            type(self.book_records) is not tuple
            or not self.book_records
            or len(self.book_records) > MAX_FIXTURE_BOOKS
            or any(type(record) is not NormalizedMarketRecord for record in self.book_records)
        ):
            raise ValueError("fixture book history must be a bounded nonempty tuple of records")
        if type(self.rules) is not BtcUsdcLinearOptionRules:
            raise ValueError("fixture requires explicit BTC_USDC instrument rules")
        if self.fee_schedule is not None and type(self.fee_schedule) is not FeeSchedule:
            raise ValueError("fee schedule must be the existing validated FeeSchedule or None")
        if self.is_daily_expiry is not None and type(self.is_daily_expiry) is not bool:
            raise ValueError("is_daily_expiry must be an explicit bool or None when unknown")
        if (
            type(self.max_quote_age) is not timedelta
            or self.max_quote_age <= timedelta(0)
            or self.max_quote_age > timedelta(seconds=60)
        ):
            raise ValueError("max_quote_age must be between zero and 60 seconds")
        if (
            type(self.lifecycle_records) is not tuple
            or any(type(record) is not NormalizedMarketRecord for record in self.lifecycle_records)
        ):
            raise ValueError("lifecycle records must be an immutable tuple of normalized records")


@dataclass(frozen=True, slots=True)
class BtcUsdcOptionPaperResult:
    status: Literal["PAPER_FILLED", "NO_TRADE"]
    action: Literal["BUY", "CLOSE", "NO_TRADE"]
    reason_code: str
    fixture_id: str
    instrument_id: str
    source_identity_sha256: str
    quote_id: str
    command_id: str | None
    decision: PaperDecisionResult
    market_fill: MarketableFill | None
    fee_assessment: FeeAssessment | None
    premium_amount_usdc: Decimal | None
    fee_amount_usdc: Decimal | None
    spread_cost_usdc: Decimal | None
    book_walk_cost_usdc: Decimal | None

    @property
    def cash_usdc(self) -> Decimal:
        return self.decision.state.cash_balance

    @property
    def equity_usdc(self) -> Decimal | None:
        # PaperJournal intentionally reports UNKNOWN for open positions without a mark.
        return self.decision.state.equity_usdc

    @property
    def position_quantity_btc(self) -> Decimal:
        return self.decision.state.position_quantity

    @property
    def realized_pnl_usdc(self) -> Decimal:
        return self.decision.state.realized_pnl

    @property
    def fees_paid_usdc(self) -> Decimal:
        return self.decision.state.fees_paid


class _ValidatedFixtureRecords(TypedDict):
    instrument_record: NormalizedMarketRecord
    index_record: NormalizedMarketRecord
    book_records: tuple[NormalizedMarketRecord, ...]
    lifecycle_records: tuple[NormalizedMarketRecord, ...]
    artifact_identity: tuple[str, str]


def apply_btc_usdc_option_fixture_decision(
    journal: PaperJournal,
    fixture: BtcUsdcOptionBookFixture,
    *,
    action: Literal["BUY", "CLOSE", "NO_TRADE"],
    quantity_btc: Decimal,
    book_index: int,
    decision_at_utc: datetime,
    reason_code: str = "SYNTHETIC_FIXTURE_DECISION",
    risk_decision_identity: str | None = None,
    risk_decision: Mapping[str, object] | None = None,
) -> BtcUsdcOptionPaperResult:
    """Validate one fixture observation, walk visible depth, then atomically journal it.

    The caller supplies a paper decision; this adapter does not implement or
    recommend a strategy. BUY walks asks, CLOSE walks bids, and every rejected
    but well-formed fixture observation becomes a durable NO_TRADE decision.
    """

    if type(journal) is not PaperJournal or type(fixture) is not BtcUsdcOptionBookFixture:
        raise TypeError("options adapter requires the existing PaperJournal and fixture contract")
    if type(action) is not str or action not in {"BUY", "CLOSE", "NO_TRADE"}:
        raise OptionsPaperAdapterError("unsupported fixture paper action")
    if fixture.provenance_label != SYNTHETIC_FIXTURE_LABEL:
        raise OptionsPaperAdapterError("fixture provenance must be SYNTHETIC_FIXTURE")
    _require_utc(decision_at_utc, "decision_at_utc")
    _require_amount(quantity_btc, "quantity_btc", positive=True)
    if type(book_index) is not int or not 0 <= book_index < len(fixture.book_records):
        raise OptionsPaperAdapterError("book_index is outside the fixture observations")
    if type(reason_code) is not str or not reason_code or len(reason_code) > 160:
        raise OptionsPaperAdapterError("reason_code must contain 1-160 characters")

    state = journal.state()
    if state.initial_cash != PAPER_STARTING_CASH_USDC:
        raise OptionsPaperAdapterError("paper journal must start with exactly 100.00 USDC")
    if state.fixture_id != fixture.fixture_id:
        raise OptionsPaperAdapterError("paper journal and fixture identity do not match")

    records = _rehydrate_fixture_records(fixture)
    source_identity = _source_identity(fixture, records)
    instrument_record = records["instrument_record"]
    index_record = records["index_record"]
    book_records = records["book_records"]
    lifecycle_records = records["lifecycle_records"]
    selected_record = book_records[book_index]
    decision_identity = _decision_identity(
        source_identity,
        book_records[: book_index + 1],
        action,
        quantity_btc,
        reason_code,
    )
    quote_id = f"ofxq_{decision_identity}"
    prior_decision = _prior_decision(journal, state.session_id, quote_id)

    if prior_decision is not None:
        prior_payload = json.loads(prior_decision.payload_json)
        if (
            prior_decision.event_type != "PAPER_DECISION"
            or prior_payload.get("source_identity") != source_identity
            or prior_payload.get("risk_decision_identity") != risk_decision_identity
            or prior_payload.get("risk_decision")
            != (dict(risk_decision) if risk_decision is not None else None)
            or prior_decision.occurred_at_utc
            != decision_at_utc.isoformat(timespec="microseconds").replace("+00:00", "Z")
        ):
            raise OptionsPaperAdapterError("duplicate decision identity conflicts with journal history")
        if prior_payload.get("action") == "NO_TRADE":
            replayed = PaperDecisionResult(
                state=state,
                decision_event=prior_decision,
                fill_event=None,
                already_applied=True,
            )
            return BtcUsdcOptionPaperResult(
                status="NO_TRADE",
                action="NO_TRADE",
                reason_code=str(prior_payload["reason_code"]),
                fixture_id=fixture.fixture_id,
                instrument_id=selected_record.instrument_id or "UNKNOWN",
                source_identity_sha256=source_identity,
                quote_id=quote_id,
                command_id=None,
                decision=replayed,
                market_fill=None,
                fee_assessment=None,
                premium_amount_usdc=None,
                fee_amount_usdc=None,
                spread_cost_usdc=None,
                book_walk_cost_usdc=None,
            )
        if prior_payload.get("action") != action or prior_payload.get("reason_code") != reason_code:
            raise OptionsPaperAdapterError("duplicate fill decision does not match its recorded command")

    def no_trade(
        reason: str,
        *,
        market_fill: MarketableFill | None = None,
        fee_assessment: FeeAssessment | None = None,
        premium_amount_usdc: Decimal | None = None,
        fee_amount_usdc: Decimal | None = None,
        spread_cost_usdc: Decimal | None = None,
        book_walk_cost_usdc: Decimal | None = None,
    ) -> BtcUsdcOptionPaperResult:
        result = journal.apply_synthetic_decision(
            quote_id=quote_id,
            action="NO_TRADE",
            reason_code=reason,
            source_identity=source_identity,
            risk_decision_identity=risk_decision_identity,
            risk_decision=risk_decision,
            occurred_at_utc=decision_at_utc,
            command=None,
        )
        return BtcUsdcOptionPaperResult(
            status="NO_TRADE",
            action="NO_TRADE",
            reason_code=reason,
            fixture_id=fixture.fixture_id,
            instrument_id=selected_record.instrument_id or "UNKNOWN",
            source_identity_sha256=source_identity,
            quote_id=quote_id,
            command_id=None,
            decision=result,
            market_fill=market_fill,
            fee_assessment=fee_assessment,
            premium_amount_usdc=premium_amount_usdc,
            fee_amount_usdc=fee_amount_usdc,
            spread_cost_usdc=spread_cost_usdc,
            book_walk_cost_usdc=book_walk_cost_usdc,
        )

    metadata_reason = _validate_instrument(instrument_record.payload, fixture.rules, decision_at_utc)
    instrument_payload = instrument_record.payload
    if not isinstance(instrument_payload, NormalizedInstrument):
        return no_trade("OPTION_INSTRUMENT_METADATA_REQUIRED")
    instrument_id = instrument_payload.instrument_id
    if metadata_reason is not None:
        return no_trade(metadata_reason)
    if (
        instrument_record.venue != "DERIBIT"
        or instrument_record.product_scope != "BTC_LINEAR_USDC_OPTIONS"
        or instrument_record.instrument_id != instrument_id
    ):
        return no_trade("INSTRUMENT_RECORD_IDENTITY_MISMATCH")
    instrument_timing_reason = _validate_market_timing(
        instrument_record,
        selected_record.available_to_strategy_time,
        max_age=fixture.max_quote_age,
        older_than=None,
        enforce_freshness=False,
    )
    if instrument_timing_reason is not None:
        return no_trade("INSTRUMENT_" + instrument_timing_reason)
    if selected_record.instrument_id != instrument_id:
        return no_trade("BOOK_INSTRUMENT_ID_MISMATCH")
    if fixture.is_daily_expiry is None:
        return no_trade("OPTION_EXPIRY_CLASS_REQUIRED")

    index_payload = index_record.payload
    if (
        index_record.venue != "DERIBIT"
        or index_record.product_scope != "BTC_LINEAR_USDC_OPTIONS"
    ):
        return no_trade("INDEX_RECORD_PRODUCT_SCOPE_MISMATCH")
    if not isinstance(index_payload, NormalizedIndexPrice):
        return no_trade("BTC_USDC_INDEX_PRICE_REQUIRED_FOR_FEE")
    if index_payload.index_name.lower() != "btc_usdc" or index_payload.price <= 0:
        return no_trade("INVALID_BTC_USDC_INDEX_PRICE")
    book_payload = selected_record.payload
    if not isinstance(book_payload, NormalizedOptionBook):
        return no_trade("OPTION_BOOK_REQUIRED")

    book_prefix_reason = _validate_book_prefix(
        fixture,
        book_records[: book_index + 1],
        lifecycle_records,
        instrument_id,
        decision_at_utc,
    )
    if book_prefix_reason is not None:
        return no_trade(book_prefix_reason)
    timing_reason = _validate_market_timing(
        selected_record,
        decision_at_utc,
        max_age=fixture.max_quote_age,
        older_than=None,
    )
    if timing_reason is not None:
        return no_trade(timing_reason)
    index_timing_reason = _validate_market_timing(
        index_record,
        selected_record.available_to_strategy_time,
        max_age=fixture.max_quote_age,
        older_than=None,
    )
    if index_timing_reason is not None:
        return no_trade("INDEX_" + index_timing_reason)
    if (
        index_record.available_to_strategy_time > selected_record.available_to_strategy_time
        or selected_record.available_to_strategy_time - index_record.available_to_strategy_time
        > fixture.max_quote_age
    ):
        return no_trade("INDEX_PRICE_NOT_CAUSAL_OR_FRESH")
    if decision_at_utc < selected_record.available_to_strategy_time:
        return no_trade("NONCAUSAL_BOOK_OBSERVATION")
    if decision_at_utc - selected_record.available_to_strategy_time > fixture.max_quote_age:
        return no_trade("STALE_OPTION_BOOK")
    if instrument_record.available_to_strategy_time > selected_record.available_to_strategy_time:
        return no_trade("INSTRUMENT_METADATA_NOT_CAUSAL")
    if fixture.fee_schedule is None:
        return no_trade("VERSIONED_FEE_SCHEDULE_REQUIRED")
    if not _quantity_is_valid(quantity_btc, fixture.rules):
        return no_trade("QUANTITY_BELOW_MINIMUM_OR_INCREMENT")
    tick_reason = _validate_book_ticks(book_payload, fixture.rules)
    if tick_reason is not None:
        return no_trade(tick_reason)
    if not book_payload.bids or not book_payload.asks:
        return no_trade("TWO_SIDED_BOOK_REQUIRED")
    if book_payload.bids[0].price >= book_payload.asks[0].price:
        return no_trade("CROSSED_OR_LOCKED_BOOK")
    level_reason = _validate_book_levels(book_payload)
    if level_reason is not None:
        return no_trade(level_reason)

    if action == "NO_TRADE":
        return no_trade(reason_code)
    execution_side = (
        EconomicsOrderSide.BUY if action == "BUY" else EconomicsOrderSide.SELL
    )
    if (
        action == "BUY"
        and prior_decision is None
        and (state.opened_once or state.position_quantity != 0)
    ):
        return no_trade("PAPER_GUARD_REJECTED_NEW_EXPOSURE")
    if action == "CLOSE" and prior_decision is None:
        contract = state.option_contract
        if state.position_quantity <= 0 or contract is None:
            return no_trade("NO_OPEN_OPTION_POSITION")
        if (
            contract.option_id != instrument_id
            or contract.option_type != instrument_payload.option_type
            or contract.strike_usdc_per_btc != instrument_payload.strike
            or contract.expiry_utc != instrument_payload.expiration_time_utc
            or quantity_btc != state.position_quantity
        ):
            return no_trade("CLOSE_DOES_NOT_MATCH_OPEN_OPTION_POSITION")

    try:
        execution_quote = synthetic_execution_quote(
            instrument_id=instrument_id,
            data_identity=_causal_fixture_identity(
                selected_record,
                source_identity,
            ),
            source_record_id=selected_record.record_id,
            best_bid=book_payload.bids[0].price,
            best_ask=book_payload.asks[0].price,
            bid_levels=book_payload.bids,
            ask_levels=book_payload.asks,
            min_trade_amount_btc=fixture.rules.minimum_quantity_btc,
            index_price=index_payload.price,
            index_record_id=index_record.record_id,
        )
        market_fill = walk_marketable_order(execution_quote, execution_side, quantity_btc)
    except (TypeError, ValueError):
        return no_trade("INVALID_EXECUTION_QUOTE")
    if market_fill.state is not FillState.FULL_FILL or market_fill.vwap_usdc_per_btc is None:
        return no_trade("INSUFFICIENT_VISIBLE_BOOK_DEPTH", market_fill=market_fill)

    spread = spread_cost_component(execution_quote, market_fill)
    book_walk = slippage_cost_component(market_fill)

    fill_price = market_fill.vwap_usdc_per_btc
    fee_assessment = estimate_option_trading_fee(
        fixture.fee_schedule,
        as_of_utc=selected_record.available_to_strategy_time,
        side=execution_side,
        role=LiquidityRole.TAKER,
        quantity_btc=quantity_btc,
        execution_price=fill_price,
        underlying_index_price=index_payload.price,
        combo_context=False,
        fill=market_fill,
        instrument_id=instrument_id,
        index_record_id=index_record.record_id,
    )
    # The fee estimator retains account-tier/effectivity uncertainty separately;
    # only its explicit versioned public scenario amount is charged in this fixture.
    fee_amount = fee_assessment.scenario_amount_usdc
    if fee_amount is None:
        return no_trade(
            "FEE_SCENARIO_AMOUNT_UNAVAILABLE",
            market_fill=market_fill,
            fee_assessment=fee_assessment,
            premium_amount_usdc=quantity_btc * fill_price,
            spread_cost_usdc=spread.amount_usdc,
            book_walk_cost_usdc=book_walk.amount_usdc,
        )
    with localcontext() as context:
        context.prec = 256
        premium_amount = quantity_btc * fill_price
        if (
            execution_side is EconomicsOrderSide.BUY
            and prior_decision is None
            and premium_amount + fee_amount > state.cash_balance
        ):
            return no_trade(
                "INSUFFICIENT_100_USDC_PAPER_CASH",
                market_fill=market_fill,
                fee_assessment=fee_assessment,
                premium_amount_usdc=premium_amount,
                fee_amount_usdc=fee_amount,
                spread_cost_usdc=spread.amount_usdc,
                book_walk_cost_usdc=book_walk.amount_usdc,
            )
        if (
            execution_side is EconomicsOrderSide.SELL
            and prior_decision is None
            and state.cash_balance + premium_amount - fee_amount < 0
        ):
            return no_trade(
                "CLOSE_FEE_EXCEEDS_AVAILABLE_PAPER_CASH",
                market_fill=market_fill,
                fee_assessment=fee_assessment,
                premium_amount_usdc=premium_amount,
                fee_amount_usdc=fee_amount,
                spread_cost_usdc=spread.amount_usdc,
                book_walk_cost_usdc=book_walk.amount_usdc,
            )

    internal_instrument = (
        SYNTHETIC_LONG_CALL_INSTRUMENT
        if instrument_payload.option_type == "call"
        else SYNTHETIC_LONG_PUT_INSTRUMENT
    )
    paper_side = PaperOrderSide.BUY if action == "BUY" else PaperOrderSide.SELL
    try:
        quantity_float = float(quantity_btc)
    except (OverflowError, ValueError):
        return no_trade("QUANTITY_NOT_SUPPORTED_BY_PAPER_DOMAIN")
    if Decimal(str(quantity_float)) != quantity_btc:
        return no_trade("QUANTITY_NOT_EXACTLY_REPRESENTABLE_BY_PAPER_DOMAIN")
    intent_id = f"ofxintent_{decision_identity}"
    command_id = f"ofxcmd_{decision_identity}"
    fill_id = f"ofxfill_{decision_identity}"
    try:
        contract = SyntheticBtcUsdcOptionContract(
            option_id=instrument_id,
            option_type=instrument_payload.option_type,
            strike_usdc_per_btc=instrument_payload.strike,
            expiry_utc=instrument_payload.expiration_time_utc,
            is_daily_expiry=fixture.is_daily_expiry,
        )
        order = OrderIntent(
            intent_id=intent_id,
            strategy_id=SYNTHETIC_STRATEGY_ID,
            instrument=internal_instrument,
            side=paper_side,
            quantity=quantity_float,
            mode=OrderMode.PAPER,
            created_at=decision_at_utc,
        )
        intent = PaperIntent(
            command_id=command_id,
            fixture_id=fixture.fixture_id,
            order=order,
            quantity=quantity_btc,
            option_contract=contract,
        )
        fill = PaperFill(
            fill_id=fill_id,
            intent_id=intent_id,
            fixture_id=fixture.fixture_id,
            instrument=internal_instrument,
            side=paper_side,
            quantity=quantity_btc,
            price=fill_price,
            fee=fee_amount,
            timestamp=decision_at_utc,
        )
        command = PaperCommand(intent=intent, fill=fill)
    except (TypeError, ValueError):
        return no_trade("PAPER_COMMAND_VALIDATION_FAILED")

    decision = journal.apply_synthetic_decision(
        quote_id=quote_id,
        action=action,
        reason_code=reason_code,
        source_identity=source_identity,
        risk_decision_identity=risk_decision_identity,
        risk_decision=risk_decision,
        occurred_at_utc=decision_at_utc,
        command=command,
    )
    return BtcUsdcOptionPaperResult(
        status="PAPER_FILLED",
        action=action,
        reason_code=reason_code,
        fixture_id=fixture.fixture_id,
        instrument_id=instrument_id,
        source_identity_sha256=source_identity,
        quote_id=quote_id,
        command_id=command_id,
        decision=decision,
        market_fill=market_fill,
        fee_assessment=fee_assessment,
        premium_amount_usdc=premium_amount,
        fee_amount_usdc=fee_amount,
        spread_cost_usdc=spread.amount_usdc,
        book_walk_cost_usdc=book_walk.amount_usdc,
    )


def _rehydrate_fixture_records(
    fixture: BtcUsdcOptionBookFixture,
) -> _ValidatedFixtureRecords:
    def validated(record: NormalizedMarketRecord) -> NormalizedMarketRecord:
        try:
            return NormalizedMarketRecord.model_validate(record.model_dump(mode="python"))
        except (TypeError, ValueError) as exc:
            raise OptionsPaperAdapterError("normalized fixture record failed lineage validation") from exc

    instrument = validated(fixture.instrument_record)
    index = validated(fixture.index_record)
    books = tuple(validated(record) for record in fixture.book_records)
    lifecycle = tuple(validated(record) for record in fixture.lifecycle_records)
    all_records = (instrument, index, *books, *lifecycle)
    expected_session = f"SYNTHETIC_FIXTURE:{fixture.fixture_id}"
    artifact_identity: tuple[str, str] | None = None
    for record in all_records:
        if (
            record.capture_session_id != expected_session
            or not record.raw_artifact_id.startswith("SYNTHETIC_FIXTURE:")
            or not record.source_channel_or_method.startswith("SYNTHETIC_FIXTURE:")
        ):
            raise OptionsPaperAdapterError("fixture records lack explicit synthetic provenance")
        current_artifact = (record.raw_artifact_id, record.raw_artifact_sha256)
        if artifact_identity is None:
            artifact_identity = current_artifact
        elif current_artifact != artifact_identity:
            raise OptionsPaperAdapterError("fixture records span multiple raw artifact identities")
        if record.product_scope != "BTC_LINEAR_USDC_OPTIONS" or record.venue != "DERIBIT":
            raise OptionsPaperAdapterError("fixture record is outside the BTC_USDC options scope")
    sequences = [record.raw_record_sequence for record in all_records]
    if len(set(sequences)) != len(sequences):
        raise OptionsPaperAdapterError("fixture records reuse a raw source sequence")
    if artifact_identity is None:
        raise OptionsPaperAdapterError("fixture source identity has no normalized artifacts")
    return {
        "instrument_record": instrument,
        "index_record": index,
        "book_records": books,
        "lifecycle_records": lifecycle,
        "artifact_identity": artifact_identity,
    }


def _source_identity(
    fixture: BtcUsdcOptionBookFixture,
    records: _ValidatedFixtureRecords,
) -> str:
    instrument = records["instrument_record"]
    index = records["index_record"]
    artifact = records["artifact_identity"]
    schedule = fixture.fee_schedule
    fee_payload: dict[str, object] | None = None
    if schedule is not None:
        fee_payload = {
            "schedule_id": schedule.schedule_id,
            "version": schedule.version,
            "maker_rate": format(schedule.maker_rate, "f"),
            "taker_rate": format(schedule.taker_rate, "f"),
            "premium_cap": format(schedule.option_premium_cap_fraction, "f"),
            "fact_ids": list(schedule.fact_ids),
            "state": schedule.state.value,
            "effectivity_state": schedule.effectivity_state,
            "effective_from_utc": (
                None
                if schedule.effective_from_utc is None
                else schedule.effective_from_utc.isoformat()
            ),
            "effective_to_utc": (
                None if schedule.effective_to_utc is None else schedule.effective_to_utc.isoformat()
            ),
        }
    manifest = {
        "schema": "ov1.synthetic-btc-usdc-option-fixture.v1",
        "provenance": fixture.provenance_label,
        "fixture_id": fixture.fixture_id,
        "capture_session_id": instrument.capture_session_id,
        "artifact_id": artifact[0],
        "artifact_sha256": artifact[1],
        "instrument_record": _normalized_record_identity(instrument),
        "index_record": _normalized_record_identity(index),
        "book_records": [
            _normalized_record_identity(record) for record in records["book_records"]
        ],
        "lifecycle_records": [
            _normalized_record_identity(record) for record in records["lifecycle_records"]
        ],
        "is_daily_expiry": fixture.is_daily_expiry,
        "rules_version": fixture.rules.version,
        "rules": {
            "contract_size_btc_per_contract": format(
                fixture.rules.contract_size_btc_per_contract, "f"
            ),
            "minimum_quantity_btc": format(fixture.rules.minimum_quantity_btc, "f"),
            "quantity_increment_btc": format(fixture.rules.quantity_increment_btc, "f"),
            "price_tick_steps": [
                {
                    "through_price_inclusive": (
                        None
                        if step.through_price_inclusive is None
                        else format(step.through_price_inclusive, "f")
                    ),
                    "tick_size_usdc_per_btc": format(step.tick_size_usdc_per_btc, "f"),
                }
                for step in fixture.rules.price_tick_steps
            ],
        },
        "max_quote_age_microseconds": int(fixture.max_quote_age.total_seconds() * 1_000_000),
        "fee_schedule": fee_payload,
    }
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _normalized_record_identity(record: NormalizedMarketRecord) -> dict[str, object]:
    payload = json.dumps(
        record.payload.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return {
        "record_id": record.record_id,
        "raw_record_sequence": record.raw_record_sequence,
        "raw_record_sha256": record.raw_record_sha256,
        "raw_payload_sha256": record.raw_payload_sha256,
        "source_channel_or_method": record.source_channel_or_method,
        "normalized_payload_sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
    }


def _decision_identity(
    source_identity: str,
    book_prefix: tuple[NormalizedMarketRecord, ...],
    action: str,
    quantity_btc: Decimal,
    reason_code: str,
) -> str:
    manifest = {
        "source_identity": source_identity,
        "book_prefix_record_ids": [record.record_id for record in book_prefix],
        "action": action,
        "quantity_btc": format(quantity_btc, "f"),
        "reason_code": reason_code,
    }
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _validate_instrument(
    payload: object,
    rules: BtcUsdcLinearOptionRules,
    decision_at_utc: datetime,
) -> str | None:
    if not isinstance(payload, NormalizedInstrument):
        return "OPTION_INSTRUMENT_METADATA_REQUIRED"
    match = _OPTION_ID.fullmatch(payload.instrument_id)
    if not is_allowlisted_option_id(payload.instrument_id) or match is None:
        return "INSTRUMENT_NOT_BTC_USDC_LINEAR_OPTION"
    if (
        payload.product_kind.lower() != "option"
        or payload.base_currency != "BTC"
        or payload.quote_currency != "USDC"
        or payload.settlement_currency != "USDC"
    ):
        return "INSTRUMENT_CURRENCY_OR_PRODUCT_MISMATCH"
    expected_type = "call" if match.group("kind") == "C" else "put"
    try:
        expected_expiry_date = datetime.strptime(match.group("expiry"), "%d%b%y").date()
        expected_strike = Decimal(match.group("strike"))
    except (ValueError, ArithmeticError):
        return "INSTRUMENT_ID_METADATA_MALFORMED"
    expiry = payload.expiration_time_utc
    if (
        payload.option_type != expected_type
        or payload.strike != expected_strike
        or expiry is None
        or expiry.date() != expected_expiry_date
        or (expiry.hour, expiry.minute, expiry.second, expiry.microsecond) != (8, 0, 0, 0)
        or expiry <= decision_at_utc
    ):
        return "INSTRUMENT_OPTION_TYPE_STRIKE_OR_EXPIRY_MISMATCH"
    if payload.state is None or payload.state.lower() != "open":
        return "OPTION_INSTRUMENT_NOT_OPEN"
    if (
        payload.contract_size_unit != "BTC_PER_CONTRACT"
        or payload.contract_size != rules.contract_size_btc_per_contract
        or payload.contract_size != Decimal("1")
    ):
        return "CONTRACT_MULTIPLIER_MISMATCH"
    if (
        payload.min_trade_amount_unit != "BTC"
        or payload.min_trade_amount != rules.minimum_quantity_btc
    ):
        return "MINIMUM_LOT_METADATA_MISMATCH"
    if (
        payload.tick_size_unit != "USDC_PER_BTC"
        or payload.tick_size != rules.price_tick_steps[0].tick_size_usdc_per_btc
    ):
        return "OPTION_PRICE_TICK_METADATA_MISMATCH"
    if payload.creation_time_utc is not None and payload.creation_time_utc > decision_at_utc:
        return "NONCAUSAL_INSTRUMENT_METADATA"
    return None


def _validate_book_prefix(
    fixture: BtcUsdcOptionBookFixture,
    book_prefix: tuple[NormalizedMarketRecord, ...],
    lifecycle_records: tuple[NormalizedMarketRecord, ...],
    instrument_id: str,
    decision_at_utc: datetime,
) -> str | None:
    if not book_prefix:
        return "OPTION_BOOK_REQUIRED"
    prior_change: int | None = None
    prior_sequence = 0
    prior_available: datetime | None = None
    for index, record in enumerate(book_prefix):
        if record.product_scope != "BTC_LINEAR_USDC_OPTIONS" or record.venue != "DERIBIT":
            return "BOOK_PRODUCT_SCOPE_MISMATCH"
        if record.capture_session_id != f"SYNTHETIC_FIXTURE:{fixture.fixture_id}":
            return "SYNTHETIC_PROVENANCE_REQUIRED"
        if record.raw_record_sequence <= prior_sequence:
            return "BOOK_RECORD_SEQUENCE_REGRESSION"
        if record.instrument_id != instrument_id or not isinstance(
            record.payload, NormalizedOptionBook
        ):
            return "BOOK_INSTRUMENT_ID_MISMATCH"
        time_reason = _validate_market_timing(
            record,
            book_prefix[-1].available_to_strategy_time,
            max_age=fixture.max_quote_age,
            older_than=prior_available,
            enforce_freshness=False,
        )
        if time_reason is not None:
            return time_reason
        book = record.payload
        if book.instrument_id != instrument_id:
            return "BOOK_INSTRUMENT_ID_MISMATCH"
        if book.change_id is None or book.change_id < 1:
            return "BOOK_CHANGE_ID_REQUIRED"
        if index == 0:
            if book.prev_change_id is not None:
                return "BOOK_PREFIX_MUST_BEGIN_WITH_SNAPSHOT"
        elif book.prev_change_id != prior_change or book.change_id <= (prior_change or 0):
            return "BOOK_SEQUENCE_GAP"
        prior_change = book.change_id
        prior_sequence = record.raw_record_sequence
        prior_available = record.available_to_strategy_time

    selected_sequence = book_prefix[-1].raw_record_sequence
    for record in lifecycle_records:
        if record.raw_record_sequence > selected_sequence:
            continue
        event = record.payload
        if isinstance(event, NormalizedCaptureEvent) and (
            event.gap_class is not None or "gap" in event.lifecycle_kind.lower()
        ):
            if record.available_to_strategy_time <= decision_at_utc:
                return "CAPTURE_GAP_PRESENT"
    return None


def _validate_market_timing(
    record: NormalizedMarketRecord,
    cutoff: datetime,
    *,
    max_age: timedelta,
    older_than: datetime | None,
    enforce_freshness: bool = True,
) -> str | None:
    exchange_time = record.exchange_time
    if exchange_time is None:
        return "EXCHANGE_TIMESTAMP_REQUIRED"
    if not (
        exchange_time <= record.received_time
        <= record.ingested_time
        <= record.available_to_strategy_time
    ):
        return "NONCAUSAL_RECORD_TIMESTAMP_ORDER"
    if any(
        timestamp is not None and timestamp > record.available_to_strategy_time
        for timestamp in (record.event_time, record.published_time)
    ):
        return "NONCAUSAL_EVENT_TIMESTAMP"
    if record.available_to_strategy_time > cutoff:
        return "NONCAUSAL_BOOK_OBSERVATION"
    if enforce_freshness and cutoff - record.available_to_strategy_time > max_age:
        return "STALE_OPTION_BOOK"
    if enforce_freshness and record.available_to_strategy_time - exchange_time > max_age:
        return "STALE_EXCHANGE_BOOK_TIMESTAMP"
    if older_than is not None and record.available_to_strategy_time <= older_than:
        return "BOOK_TIMESTAMP_REGRESSION"
    return None


def _validate_book_levels(book: NormalizedOptionBook) -> str | None:
    if len(book.bids) > 10 or len(book.asks) > 10:
        return "BOOK_DEPTH_LIMIT_EXCEEDED"
    for levels, descending in ((book.bids, True), (book.asks, False)):
        prior: Decimal | None = None
        for level in levels:
            if (
                type(level) is not BookLevel
                or type(level.price) is not Decimal
                or type(level.amount) is not Decimal
                or not level.price.is_finite()
                or not level.amount.is_finite()
                or level.price <= 0
                or level.amount <= 0
            ):
                return "INVALID_BOOK_LEVEL"
            if prior is not None and ((level.price > prior) if descending else (level.price < prior)):
                return "BOOK_LEVELS_OUT_OF_ORDER"
            prior = level.price
    return None


def _validate_book_ticks(
    book: NormalizedOptionBook,
    rules: BtcUsdcLinearOptionRules,
) -> str | None:
    for level in (*book.bids, *book.asks):
        tick = next(
            (
                step.tick_size_usdc_per_btc
                for step in rules.price_tick_steps
                if step.through_price_inclusive is None
                or level.price <= step.through_price_inclusive
            ),
            None,
        )
        if tick is None or level.price % tick != 0:
            return "OPTION_PRICE_OFF_TICK"
    return None


def _quantity_is_valid(quantity_btc: Decimal, rules: BtcUsdcLinearOptionRules) -> bool:
    if quantity_btc < rules.minimum_quantity_btc:
        return False
    with localcontext() as context:
        context.prec = 256
        return quantity_btc % rules.quantity_increment_btc == 0


def _causal_fixture_identity(
    record: NormalizedMarketRecord,
    source_identity: str,
) -> CausalDataIdentity:
    return CausalDataIdentity(
        capture_session_id=record.capture_session_id,
        verified_source_identity=f"SYNTHETIC_FIXTURE:{source_identity}",
        prefix_sha256=source_identity,
        arrival_sequence=record.raw_record_sequence,
        observed_cutoff_utc=record.available_to_strategy_time,
        cutoff_basis="SYNTHETIC_FIXTURE_AVAILABLE_TIME",
    )


def _require_amount(value: Decimal, name: str, *, positive: bool) -> None:
    if type(value) is not Decimal or not value.is_finite() or (value <= 0 if positive else value < 0):
        qualifier = "positive" if positive else "nonnegative"
        raise OptionsPaperAdapterError(f"{name} must be a finite {qualifier} Decimal")
    number = value.as_tuple()
    if len(number.digits) > 64 or type(number.exponent) is not int or not -18 <= number.exponent <= 18:
        raise OptionsPaperAdapterError(f"{name} exceeds the bounded paper Decimal domain")


def _require_utc(value: datetime, name: str) -> None:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() != UTC.utcoffset(value):
        raise OptionsPaperAdapterError(f"{name} must be timezone-aware UTC")


def _prior_decision(
    journal: PaperJournal,
    session_id: str,
    quote_id: str,
) -> PaperJournalEvent | None:
    command_id = PaperJournal.paper_decision_command_id(session_id, quote_id)
    matching = [event for event in journal.events() if event.command_id == command_id]
    if not matching:
        return None
    if len(matching) != 1:
        raise OptionsPaperAdapterError("journal contains duplicate decision command identities")
    return matching[0]


__all__ = [
    "BTC_USDC_OPTION_RULES_VERSION",
    "BTC_USDC_OPTION_TICK_RULES_VERSION",
    "BtcUsdcLinearOptionRules",
    "BtcUsdcOptionBookFixture",
    "BtcUsdcOptionPaperResult",
    "OptionPriceTickStep",
    "OptionsPaperAdapterError",
    "PAPER_STARTING_CASH_USDC",
    "apply_btc_usdc_option_fixture_decision",
]
