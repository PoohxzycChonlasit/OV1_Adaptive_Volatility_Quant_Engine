"""Replay-bound, research-only option execution economics primitives."""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from threading import RLock
from typing import Any, Literal, Never, cast
from weakref import WeakKeyDictionary

from ov1.market.data import (
    BookLevel,
    NormalizedIndexPrice,
    NormalizedInstrument,
    NormalizedMarketRecord,
    NormalizedOptionBook,
    NormalizedOptionTicker,
)
from ov1.market.deribit.truth import TruthPack, fact_by_id, load_truth_pack
from ov1.market.normalize import (
    AuthoritativeCausalView,
    ReplayCursorValidationError,
    _VerifiedReplaySessionAPI,
)
from ov1.quant.contracts import CausalDataIdentity, causal_identity, require_causal_view

USDC = "USDC"
_ZERO = Decimal("0")
_ONE = Decimal("1")


class _MintedImmutable:
    __slots__ = ()

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        raise TypeError("execution authority values are issued by their validated factories")

    def __setattr__(self, _name: str, _value: object) -> None:
        raise AttributeError("execution authority values are immutable")

    def __copy__(self) -> object:
        raise TypeError("execution authority values cannot be copied")

    def __deepcopy__(self, _memo: dict[int, object]) -> object:
        raise TypeError("execution authority values cannot be copied")

    def __reduce__(self) -> Never:
        raise TypeError("execution authority values cannot be serialized")


_minted_lock = RLock()
_minted_snapshots: WeakKeyDictionary[object, tuple[object, ...]] = WeakKeyDictionary()


def _snapshot(value: object) -> tuple[object, ...]:
    return tuple(object.__getattribute__(value, item.name) for item in fields(cast(Any, value)))


def _mint[T](value_type: type[T], values: dict[str, object]) -> T:
    result = object.__new__(value_type)
    for name, value in values.items():
        object.__setattr__(result, name, value)
    post_init = getattr(value_type, "__post_init__", None)
    if post_init is not None:
        post_init(result)
    snapshot = _snapshot(result)
    with _minted_lock:
        _minted_snapshots[result] = snapshot
    return result


def _require_minted[T](value: object, expected_type: type[T], label: str) -> T:
    if type(value) is not expected_type:
        raise TypeError(f"{label} must have its exact validated type")
    with _minted_lock:
        attested = _minted_snapshots.get(value)
    try:
        observed = _snapshot(value)
    except (AttributeError, TypeError):
        observed = ()
    if attested is None or observed != attested:
        raise TypeError(f"{label} lacks intact factory authority")
    return value


class OrderSide(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class LiquidityRole(StrEnum):
    MAKER = "MAKER"
    TAKER = "TAKER"


class FillState(StrEnum):
    FULL_FILL = "FULL_FILL"
    PARTIAL_FILL = "PARTIAL_FILL"
    NO_FILL = "NO_FILL"
    INSUFFICIENT_DEPTH = "INSUFFICIENT_DEPTH"


class CostState(StrEnum):
    OBSERVED = "OBSERVED"
    PUBLIC_SCENARIO = "PUBLIC_SCENARIO"
    SYNTHETIC_SCENARIO = "SYNTHETIC_SCENARIO"
    CALIBRATED = "CALIBRATED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    UNKNOWN = "UNKNOWN"
    UNCALIBRATED = "UNCALIBRATED"
    INSUFFICIENT = "INSUFFICIENT"


class ExecutionFailureCode(StrEnum):
    INVALID_QUOTE = "INVALID_QUOTE"
    STALE_QUOTE = "STALE_QUOTE"
    INSUFFICIENT_EXECUTION_DEPTH = "INSUFFICIENT_EXECUTION_DEPTH"
    BELOW_MINIMUM_ORDER = "BELOW_MINIMUM_ORDER"
    INSUFFICIENT_FILL_CALIBRATION_DATA = "INSUFFICIENT_FILL_CALIBRATION_DATA"
    INSUFFICIENT_SLIPPAGE_CALIBRATION = "INSUFFICIENT_SLIPPAGE_CALIBRATION"
    INSUFFICIENT_ADVERSE_SELECTION_DATA = "INSUFFICIENT_ADVERSE_SELECTION_DATA"
    INSUFFICIENT_FUNDING_DATA = "INSUFFICIENT_FUNDING_DATA"
    INSUFFICIENT_BASIS_DATA = "INSUFFICIENT_BASIS_DATA"
    ACCOUNT_FEE_TIER_UNVERIFIED = "ACCOUNT_FEE_TIER_UNVERIFIED"
    COMBO_DATA_UNAVAILABLE = "COMBO_DATA_UNAVAILABLE"
    DAILY_DELIVERY_FEE_UNRESOLVED = "DAILY_DELIVERY_FEE_UNRESOLVED"
    PARTIAL_FILL_ONLY = "PARTIAL_FILL_ONLY"
    EXECUTION_ECONOMICS_INCOMPLETE = "EXECUTION_ECONOMICS_INCOMPLETE"


class ExecutionEconomicsError(ValueError):
    def __init__(self, code: ExecutionFailureCode, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class CostComponent:
    """One explicitly named USDC cost, including unknown and inapplicable states."""

    amount_usdc: Decimal | None
    method: str
    provenance: str
    state: CostState
    assumptions: tuple[str, ...] = ()
    failure_code: ExecutionFailureCode | None = None
    currency: str = USDC

    def __post_init__(self) -> None:
        if not self.method.strip() or not self.provenance.strip():
            raise ValueError("cost method and provenance must be explicit")
        if not isinstance(self.state, CostState):
            raise ValueError("cost state must be an explicit CostState")
        if self.currency != USDC:
            raise ValueError("execution cost currency must be USDC")
        if self.amount_usdc is not None and (
            not isinstance(self.amount_usdc, Decimal) or not self.amount_usdc.is_finite()
        ):
            raise ValueError("cost amount must be a finite Decimal USDC value")
        unknown_states = {CostState.UNKNOWN, CostState.UNCALIBRATED, CostState.INSUFFICIENT}
        if self.amount_usdc is None:
            if self.state not in unknown_states or self.failure_code is None:
                raise ValueError("unknown costs require an insufficiency state and failure code")
        elif self.state in unknown_states or self.failure_code is not None:
            raise ValueError("known costs cannot use an unknown state or failure code")
        if self.state is CostState.NOT_APPLICABLE and self.amount_usdc != _ZERO:
            raise ValueError("not-applicable costs must be an explicit zero")


def unknown_cost(
    method: str,
    failure_code: ExecutionFailureCode,
    *,
    provenance: str = "MISSING_EVIDENCE",
    state: CostState = CostState.INSUFFICIENT,
    assumptions: tuple[str, ...] = (),
) -> CostComponent:
    return CostComponent(None, method, provenance, state, assumptions, failure_code)


def not_applicable_cost(method: str, *, provenance: str) -> CostComponent:
    return CostComponent(_ZERO, method, provenance, CostState.NOT_APPLICABLE)


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class ExecutionQuote(_MintedImmutable):
    instrument_id: str
    data_identity: CausalDataIdentity
    source_record_id: str
    source_sequence: int
    observed_at_utc: datetime
    cutoff_utc: datetime
    source_kind: Literal["OPTION_BOOK", "OPTION_TICKER", "SYNTHETIC_SCENARIO"]
    best_bid: Decimal
    best_ask: Decimal
    bid_levels: tuple[BookLevel, ...]
    ask_levels: tuple[BookLevel, ...]
    min_trade_amount_btc: Decimal | None = None
    index_price: Decimal | None = None
    index_record_id: str | None = None

    def __post_init__(self) -> None:
        if type(self.data_identity) is not CausalDataIdentity:
            raise ValueError("quote requires an exact causal data identity")
        if (
            not self.instrument_id
            or not self.source_record_id
            or type(self.source_sequence) is not int
            or self.source_sequence < 1
            or self.source_sequence > self.data_identity.arrival_sequence
        ):
            raise ValueError("quote instrument and source identity must be present")
        for timestamp in (self.observed_at_utc, self.cutoff_utc):
            offset = timestamp.utcoffset()
            if timestamp.tzinfo is None or offset is None or offset.total_seconds() != 0:
                raise ValueError("quote timestamps must be UTC")
        if self.observed_at_utc > self.cutoff_utc:
            raise ValueError("quote was observed after its causal cutoff")
        if (
            not isinstance(self.best_bid, Decimal)
            or not isinstance(self.best_ask, Decimal)
            or not self.best_bid.is_finite()
            or not self.best_ask.is_finite()
            or self.best_bid <= 0
            or self.best_ask <= 0
            or self.best_bid > self.best_ask
        ):
            raise ValueError("quote is invalid or crossed")
        if self.min_trade_amount_btc is not None and (
            not isinstance(self.min_trade_amount_btc, Decimal)
            or not self.min_trade_amount_btc.is_finite()
            or self.min_trade_amount_btc <= 0
        ):
            raise ValueError("minimum trade amount must be positive")
        if self.index_price is not None and (
            not isinstance(self.index_price, Decimal)
            or not self.index_price.is_finite()
            or self.index_price <= 0
        ):
            raise ValueError("index price must be positive")
        _validate_levels(self.bid_levels, OrderSide.SELL)
        _validate_levels(self.ask_levels, OrderSide.BUY)
        if self.bid_levels and self.bid_levels[0].price != self.best_bid:
            raise ValueError("visible bid depth must start at the quoted bid")
        if self.ask_levels and self.ask_levels[0].price != self.best_ask:
            raise ValueError("visible ask depth must start at the quoted ask")

    @property
    def mid(self) -> Decimal:
        return (self.best_bid + self.best_ask) / Decimal("2")

    @property
    def age_seconds(self) -> Decimal:
        return Decimal(str((self.cutoff_utc - self.observed_at_utc).total_seconds()))


def synthetic_execution_quote(
    *,
    instrument_id: str,
    data_identity: CausalDataIdentity,
    source_record_id: str,
    best_bid: Decimal,
    best_ask: Decimal,
    bid_levels: tuple[BookLevel, ...],
    ask_levels: tuple[BookLevel, ...],
    min_trade_amount_btc: Decimal | None = None,
    index_price: Decimal | None = None,
) -> ExecutionQuote:
    """Mint an explicitly synthetic quote for deterministic references only."""

    stamp = data_identity.observed_cutoff_utc
    return _mint(
        ExecutionQuote,
        {
            "instrument_id": instrument_id,
            "data_identity": data_identity,
            "source_record_id": source_record_id,
            "source_sequence": data_identity.arrival_sequence,
            "observed_at_utc": stamp,
            "cutoff_utc": stamp,
            "source_kind": "SYNTHETIC_SCENARIO",
            "best_bid": best_bid,
            "best_ask": best_ask,
            "bid_levels": bid_levels,
            "ask_levels": ask_levels,
            "min_trade_amount_btc": min_trade_amount_btc,
            "index_price": index_price,
            "index_record_id": None,
        },
    )


def _validate_levels(levels: tuple[BookLevel, ...], side: OrderSide) -> None:
    previous: Decimal | None = None
    for level in levels:
        if not level.price.is_finite() or not level.amount.is_finite():
            raise ExecutionEconomicsError(
                ExecutionFailureCode.INVALID_QUOTE, "book levels must be finite"
            )
        if level.price <= 0 or level.amount <= 0:
            raise ExecutionEconomicsError(
                ExecutionFailureCode.INVALID_QUOTE, "book levels must have positive price and size"
            )
        if previous is not None:
            out_of_order = (
                level.price < previous if side is OrderSide.BUY else level.price > previous
            )
            if out_of_order:
                raise ExecutionEconomicsError(
                    ExecutionFailureCode.INVALID_QUOTE, "visible book levels are out of order"
                )
        previous = level.price


def resolve_option_quote(
    replay: _VerifiedReplaySessionAPI,
    view: AuthoritativeCausalView,
    instrument_id: str,
    *,
    max_age_seconds: int = 60,
) -> ExecutionQuote:
    """Select the latest causally available single-source option quote."""

    if not isinstance(instrument_id, str) or not instrument_id.startswith("BTC_USDC-"):
        raise ExecutionEconomicsError(
            ExecutionFailureCode.INVALID_QUOTE, "instrument is outside BTC USDC option scope"
        )
    if type(max_age_seconds) is not int or max_age_seconds < 0:
        raise ValueError("max_age_seconds must be a nonnegative integer")
    validated, records = require_causal_view(replay, view)
    identity = causal_identity(validated)
    matching = [
        (record, record.payload)
        for record in records
        if record.instrument_id == instrument_id
        and isinstance(record.payload, (NormalizedOptionBook, NormalizedOptionTicker))
    ]
    if not matching:
        raise ExecutionEconomicsError(
            ExecutionFailureCode.INVALID_QUOTE, "no option quote exists in the authorized prefix"
        )
    record, payload = max(
        matching, key=lambda item: (item[0].raw_record_sequence, item[0].item_index)
    )
    cutoff = identity.observed_cutoff_utc
    age = cutoff - record.available_to_strategy_time
    if age.total_seconds() < 0:
        raise ReplayCursorValidationError("quote record is later than the authorized cutoff")
    if age.total_seconds() > max_age_seconds:
        raise ExecutionEconomicsError(
            ExecutionFailureCode.STALE_QUOTE,
            f"latest option quote is stale by {age.total_seconds():.6f} seconds",
        )

    instrument_records = [
        item
        for item in records
        if isinstance(item.payload, NormalizedInstrument)
        and item.payload.instrument_id == instrument_id
    ]
    instrument_record = max(
        instrument_records, key=lambda item: item.raw_record_sequence, default=None
    )
    min_amount = (
        instrument_record.payload.min_trade_amount
        if instrument_record is not None
        and isinstance(instrument_record.payload, NormalizedInstrument)
        else None
    )
    index_records = [
        item
        for item in records
        if isinstance(item.payload, NormalizedIndexPrice) and item.payload.index_name == "btc_usdc"
    ]
    index_record = max(index_records, key=lambda item: item.raw_record_sequence, default=None)
    index_price = (
        index_record.payload.price
        if index_record is not None and isinstance(index_record.payload, NormalizedIndexPrice)
        else None
    )
    index_record_id = index_record.record_id if index_record is not None else None

    if isinstance(payload, NormalizedOptionBook):
        bids = payload.bids
        asks = payload.asks
        _validate_levels(bids, OrderSide.SELL)
        _validate_levels(asks, OrderSide.BUY)
        if not bids or not asks:
            raise ExecutionEconomicsError(
                ExecutionFailureCode.INVALID_QUOTE, "option book must show both bid and ask"
            )
        best_bid, best_ask = bids[0].price, asks[0].price
        source_kind: Literal["OPTION_BOOK", "OPTION_TICKER"] = "OPTION_BOOK"
    else:
        ticker_bid, ticker_ask = payload.best_bid_price, payload.best_ask_price
        if ticker_bid is None or ticker_ask is None:
            raise ExecutionEconomicsError(
                ExecutionFailureCode.INVALID_QUOTE, "option ticker lacks a two-sided quote"
            )
        best_bid, best_ask = ticker_bid, ticker_ask
        bids = (
            (BookLevel(price=best_bid, amount=payload.best_bid_amount),)
            if payload.best_bid_amount is not None and payload.best_bid_amount > 0
            else ()
        )
        asks = (
            (BookLevel(price=best_ask, amount=payload.best_ask_amount),)
            if payload.best_ask_amount is not None and payload.best_ask_amount > 0
            else ()
        )
        source_kind = "OPTION_TICKER"
        if payload.index_price is not None:
            index_price = payload.index_price
            index_record_id = record.record_id

    try:
        return _mint(
            ExecutionQuote,
            {
                "instrument_id": instrument_id,
                "data_identity": identity,
                "source_record_id": record.record_id,
                "source_sequence": record.raw_record_sequence,
                "observed_at_utc": record.available_to_strategy_time,
                "cutoff_utc": cutoff,
                "source_kind": source_kind,
                "best_bid": best_bid,
                "best_ask": best_ask,
                "bid_levels": bids,
                "ask_levels": asks,
                "min_trade_amount_btc": min_amount,
                "index_price": index_price,
                "index_record_id": index_record_id,
            },
        )
    except ValueError as exc:
        raise ExecutionEconomicsError(ExecutionFailureCode.INVALID_QUOTE, str(exc)) from exc


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class MarketableFill(_MintedImmutable):
    instrument_id: str
    side: OrderSide
    requested_quantity_btc: Decimal
    filled_quantity_btc: Decimal
    unfilled_quantity_btc: Decimal
    vwap_usdc_per_btc: Decimal | None
    touch_price_usdc_per_btc: Decimal
    depth_consumed_btc: Decimal
    state: FillState
    failure_code: ExecutionFailureCode | None
    data_identity: CausalDataIdentity
    quote_record_id: str
    quote_sequence: int
    quote_source_kind: Literal["OPTION_BOOK", "OPTION_TICKER", "SYNTHETIC_SCENARIO"]

    @property
    def notional_usdc(self) -> Decimal:
        if self.vwap_usdc_per_btc is None:
            return _ZERO
        return self.vwap_usdc_per_btc * self.filled_quantity_btc


def walk_marketable_order(
    quote: ExecutionQuote, side: OrderSide, quantity_btc: Decimal
) -> MarketableFill:
    """Walk only displayed quantity; never extrapolate beyond the recorded levels."""

    _require_minted(quote, ExecutionQuote, "execution quote")
    if not isinstance(side, OrderSide):
        raise ValueError("side must be an OrderSide")
    if not isinstance(quantity_btc, Decimal) or not quantity_btc.is_finite() or quantity_btc <= 0:
        raise ValueError("quantity_btc must be a finite positive Decimal")
    touch = quote.best_ask if side is OrderSide.BUY else quote.best_bid
    levels = quote.ask_levels if side is OrderSide.BUY else quote.bid_levels
    if quote.min_trade_amount_btc is not None and quantity_btc < quote.min_trade_amount_btc:
        return _mint(
            MarketableFill,
            {
                "instrument_id": quote.instrument_id,
                "side": side,
                "requested_quantity_btc": quantity_btc,
                "filled_quantity_btc": _ZERO,
                "unfilled_quantity_btc": quantity_btc,
                "vwap_usdc_per_btc": None,
                "touch_price_usdc_per_btc": touch,
                "depth_consumed_btc": _ZERO,
                "state": FillState.NO_FILL,
                "failure_code": ExecutionFailureCode.BELOW_MINIMUM_ORDER,
                "data_identity": quote.data_identity,
                "quote_record_id": quote.source_record_id,
                "quote_sequence": quote.source_sequence,
                "quote_source_kind": quote.source_kind,
            },
        )
    remaining = quantity_btc
    filled = _ZERO
    notional = _ZERO
    for level in levels:
        amount = min(level.amount, remaining)
        if amount <= 0:
            continue
        filled += amount
        remaining -= amount
        notional += amount * level.price
        if remaining == 0:
            break
    if remaining == 0:
        state = FillState.FULL_FILL
        failure = None
    elif filled > 0:
        state = FillState.PARTIAL_FILL
        failure = ExecutionFailureCode.INSUFFICIENT_EXECUTION_DEPTH
    else:
        state = FillState.INSUFFICIENT_DEPTH
        failure = ExecutionFailureCode.INSUFFICIENT_EXECUTION_DEPTH
    vwap = notional / filled if filled > 0 else None
    return _mint(
        MarketableFill,
        {
            "instrument_id": quote.instrument_id,
            "side": side,
            "requested_quantity_btc": quantity_btc,
            "filled_quantity_btc": filled,
            "unfilled_quantity_btc": remaining,
            "vwap_usdc_per_btc": vwap,
            "touch_price_usdc_per_btc": touch,
            "depth_consumed_btc": filled,
            "state": state,
            "failure_code": failure,
            "data_identity": quote.data_identity,
            "quote_record_id": quote.source_record_id,
            "quote_sequence": quote.source_sequence,
            "quote_source_kind": quote.source_kind,
        },
    )


def spread_cost_component(quote: ExecutionQuote, fill: MarketableFill) -> CostComponent:
    _require_minted(quote, ExecutionQuote, "execution quote")
    _require_minted(fill, MarketableFill, "marketable fill")
    if quote.data_identity != fill.data_identity or quote.source_record_id != fill.quote_record_id:
        raise ValueError("spread quote and fill identities do not match")
    if fill.filled_quantity_btc == 0:
        return CostComponent(
            _ZERO,
            "NO_EXECUTED_QUANTITY",
            quote.source_record_id,
            CostState.OBSERVED,
        )
    half_spread = (
        quote.best_ask - quote.mid if fill.side is OrderSide.BUY else quote.mid - quote.best_bid
    )
    amount = half_spread * fill.filled_quantity_btc
    return CostComponent(
        amount,
        "EXECUTABLE_TOUCH_VS_MID",
        quote.source_record_id,
        CostState.OBSERVED,
        ("mid is a benchmark only and is never treated as an execution price",),
    )


def slippage_cost_component(fill: MarketableFill) -> CostComponent:
    _require_minted(fill, MarketableFill, "marketable fill")
    if fill.filled_quantity_btc == 0 or fill.vwap_usdc_per_btc is None:
        return CostComponent(
            _ZERO,
            "NO_EXECUTED_QUANTITY",
            fill.quote_record_id,
            CostState.OBSERVED,
        )
    adverse_move = (
        fill.vwap_usdc_per_btc - fill.touch_price_usdc_per_btc
        if fill.side is OrderSide.BUY
        else fill.touch_price_usdc_per_btc - fill.vwap_usdc_per_btc
    )
    return CostComponent(
        adverse_move * fill.filled_quantity_btc,
        "VISIBLE_BOOK_WALK_FROM_TOUCH",
        fill.quote_record_id,
        CostState.OBSERVED,
        ("only the displayed captured depth is included",),
    )


@dataclass(frozen=True, slots=True)
class FeeSchedule:
    schedule_id: str
    version: str
    maker_rate: Decimal
    taker_rate: Decimal
    option_premium_cap_fraction: Decimal
    delivery_rate: Decimal
    delivery_cap_fraction: Decimal
    state: CostState
    fact_ids: tuple[str, ...]
    daily_delivery_fee_resolved: bool = False

    def __post_init__(self) -> None:
        if not self.schedule_id or not self.version or not self.fact_ids:
            raise ValueError("fee schedule requires an ID, version, and source fact IDs")
        rates = (
            self.maker_rate,
            self.taker_rate,
            self.option_premium_cap_fraction,
            self.delivery_rate,
            self.delivery_cap_fraction,
        )
        if any(not isinstance(item, Decimal) or not item.is_finite() or item < 0 for item in rates):
            raise ValueError("fee schedule values must be finite and nonnegative")
        if self.state not in {CostState.PUBLIC_SCENARIO, CostState.SYNTHETIC_SCENARIO}:
            raise ValueError("fee schedule must be explicitly public or synthetic scenario data")


def public_standard_option_fee_schedule(pack: TruthPack) -> FeeSchedule:
    """Load the versioned published Standard rules without asserting owner tier."""

    trade = fact_by_id(pack, "fee.standard_option")
    cap = fact_by_id(pack, "fee.option_cap")
    delivery = fact_by_id(pack, "fee.usdc_linear_delivery")
    if (
        trade.account_scope != "venue_general"
        or trade.verification_state != "DOCUMENTED_CURRENT"
        or not isinstance(trade.value, dict)
        or cap.account_scope != "venue_general"
        or cap.verification_state != "DOCUMENTED_CURRENT"
        or not isinstance(cap.value, (int, float))
        or delivery.account_scope != "venue_general"
        or delivery.verification_state != "DOCUMENTED_CURRENT"
        or not isinstance(delivery.value, dict)
    ):
        raise ValueError("truth pack lacks the documented public option fee facts")
    delivery_rate = delivery.value.get("rate")
    delivery_cap = delivery.value.get("cap")
    maker_bps = trade.value.get("maker")
    taker_bps = trade.value.get("taker")
    if not all(
        isinstance(value, (int, float)) and not isinstance(value, bool)
        for value in (maker_bps, taker_bps, delivery_rate, delivery_cap)
    ):
        raise ValueError("public option fee facts have an unexpected shape")
    return FeeSchedule(
        schedule_id="DERIBIT_PUBLIC_STANDARD_OPTION_SCENARIO",
        version=pack.truth_pack_version,
        maker_rate=Decimal(str(maker_bps)) / Decimal("10000"),
        taker_rate=Decimal(str(taker_bps)) / Decimal("10000"),
        option_premium_cap_fraction=Decimal(str(cap.value)),
        delivery_rate=Decimal(str(delivery_rate)),
        delivery_cap_fraction=Decimal(str(delivery_cap)),
        state=CostState.PUBLIC_SCENARIO,
        fact_ids=(trade.fact_id, cap.fact_id, delivery.fact_id),
        daily_delivery_fee_resolved=False,
    )


def load_public_standard_option_fee_schedule(path: Path) -> FeeSchedule:
    return public_standard_option_fee_schedule(load_truth_pack(path))


@dataclass(frozen=True, slots=True)
class FeeAssessment:
    scenario_component: CostComponent
    account_effective_component: CostComponent
    schedule_version: str | None
    as_of_utc: datetime
    account_tier_state: Literal["ACCOUNT_SPECIFIC_UNVERIFIED"] = "ACCOUNT_SPECIFIC_UNVERIFIED"

    def __post_init__(self) -> None:
        if not isinstance(self.scenario_component, CostComponent) or not isinstance(
            self.account_effective_component, CostComponent
        ):
            raise ValueError("fee assessment requires explicit scenario and account components")
        _require_utc(self.as_of_utc, "as_of_utc")
        if self.account_tier_state != "ACCOUNT_SPECIFIC_UNVERIFIED":
            raise ValueError("owner account fee tier cannot be inferred from public fee rules")
        if (
            self.account_effective_component.amount_usdc is not None
            or self.account_effective_component.failure_code
            is not ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED
        ):
            raise ValueError("owner-effective fee must remain explicitly unverified")


def _require_utc(value: datetime, name: str) -> None:
    if not isinstance(value, datetime):
        raise ValueError(f"{name} must be a datetime")
    offset = value.utcoffset()
    if value.tzinfo is None or offset is None or offset != UTC.utcoffset(value):
        raise ValueError(f"{name} must be timezone-aware UTC")


def estimate_option_trading_fee(
    schedule: FeeSchedule | None,
    *,
    as_of_utc: datetime,
    side: OrderSide,
    role: LiquidityRole,
    quantity_btc: Decimal,
    execution_price: Decimal,
    underlying_index_price: Decimal | None,
    combo_context: bool = False,
) -> FeeAssessment:
    _require_utc(as_of_utc, "as_of_utc")
    if combo_context:
        missing = unknown_cost(
            "COMBO_FEE_RULE_UNAVAILABLE", ExecutionFailureCode.COMBO_DATA_UNAVAILABLE
        )
        return FeeAssessment(
            missing,
            unknown_cost(
                "OWNER_COMBO_FEE_UNVERIFIED", ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED
            ),
            schedule.version if schedule else None,
            as_of_utc,
        )
    account_unknown = unknown_cost(
        "OWNER_EFFECTIVE_FEE_TIER_UNVERIFIED",
        ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED,
        provenance="VERSIONED_TRUTH_PACK",
    )
    if schedule is None:
        return FeeAssessment(
            unknown_cost(
                "NO_EXPLICIT_FEE_SCHEDULE", ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED
            ),
            account_unknown,
            None,
            as_of_utc,
        )
    if not isinstance(side, OrderSide) or not isinstance(role, LiquidityRole):
        raise ValueError("fee side and liquidity role must be explicit enums")
    if any(
        not isinstance(value, Decimal) or not value.is_finite() or value <= 0
        for value in (quantity_btc, execution_price)
    ):
        raise ValueError("fee quantity and execution price must be finite and positive")
    if (
        underlying_index_price is None
        or not isinstance(underlying_index_price, Decimal)
        or not underlying_index_price.is_finite()
        or underlying_index_price <= 0
    ):
        return FeeAssessment(
            unknown_cost("MISSING_UNDERLYING_INDEX", ExecutionFailureCode.INVALID_QUOTE),
            account_unknown,
            schedule.version,
            as_of_utc,
        )
    rate = schedule.maker_rate if role is LiquidityRole.MAKER else schedule.taker_rate
    premium = execution_price * quantity_btc
    underlying_basis_fee = underlying_index_price * quantity_btc * rate
    premium_cap = premium * schedule.option_premium_cap_fraction
    amount = min(underlying_basis_fee, premium_cap)
    assumptions = (
        "scenario fee only; owner account tier and discounts are unverified",
        f"fee facts: {', '.join(schedule.fact_ids)}",
        f"side={side.value}; role={role.value}",
        f"scenario as-of={as_of_utc.isoformat()}",
    )
    return FeeAssessment(
        CostComponent(
            amount,
            "MIN(UNDERLYING_INDEX*QTY*RATE, OPTION_PREMIUM*CAP)",
            schedule.schedule_id,
            schedule.state,
            assumptions,
        ),
        account_unknown,
        schedule.version,
        as_of_utc,
    )


def estimate_option_delivery_fee(
    schedule: FeeSchedule | None,
    *,
    as_of_utc: datetime,
    quantity_btc: Decimal,
    option_price_at_delivery: Decimal,
    underlying_index_price: Decimal,
    is_daily_expiry: bool,
) -> FeeAssessment:
    _require_utc(as_of_utc, "as_of_utc")
    account_unknown = unknown_cost(
        "OWNER_EFFECTIVE_SETTLEMENT_FEE_UNVERIFIED",
        ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED,
        provenance="VERSIONED_TRUTH_PACK",
    )
    if schedule is None:
        return FeeAssessment(
            unknown_cost(
                "NO_EXPLICIT_DELIVERY_FEE_SCHEDULE",
                ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED,
            ),
            account_unknown,
            None,
            as_of_utc,
        )
    if is_daily_expiry and not schedule.daily_delivery_fee_resolved:
        return FeeAssessment(
            unknown_cost(
                "DAILY_USDC_DELIVERY_FEE_SCOPE_UNRESOLVED",
                ExecutionFailureCode.DAILY_DELIVERY_FEE_UNRESOLVED,
                provenance=schedule.schedule_id,
            ),
            account_unknown,
            schedule.version,
            as_of_utc,
        )
    if (
        not isinstance(quantity_btc, Decimal)
        or not quantity_btc.is_finite()
        or quantity_btc <= 0
        or not isinstance(option_price_at_delivery, Decimal)
        or not option_price_at_delivery.is_finite()
        or option_price_at_delivery < 0
        or not isinstance(underlying_index_price, Decimal)
        or not underlying_index_price.is_finite()
        or underlying_index_price <= 0
    ):
        raise ValueError("delivery quantity/index must be positive and option value nonnegative")
    amount = min(
        underlying_index_price * quantity_btc * schedule.delivery_rate,
        option_price_at_delivery * quantity_btc * schedule.delivery_cap_fraction,
    )
    return FeeAssessment(
        CostComponent(
            amount,
            "MIN(UNDERLYING_INDEX*QTY*DELIVERY_RATE, SETTLEMENT_VALUE*CAP)",
            schedule.schedule_id,
            schedule.state,
            ("scenario fee only; owner account tier remains unverified",),
        ),
        account_unknown,
        schedule.version,
        as_of_utc,
    )


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class CostBreakdown(_MintedImmutable):
    data_identity: CausalDataIdentity
    fees: CostComponent
    delivery_fee: CostComponent
    spread: CostComponent
    slippage: CostComponent
    impact: CostComponent
    funding: CostComponent
    basis: CostComponent
    nonfill: CostComponent
    adverse_selection: CostComponent
    hedge: CostComponent
    model_risk_reserve: CostComponent
    execution_mode: Literal["MARKETABLE_TAKER", "MAKER", "MULTI_LEG"]
    evidence_scope: Literal["REPLAY_OBSERVED", "EXPLICIT_SCENARIO", "MIXED"]

    def __post_init__(self) -> None:
        if type(self.data_identity) is not CausalDataIdentity:
            raise ValueError("cost breakdown requires an exact causal identity")
        if any(not isinstance(item, CostComponent) for _, item in self.named_components()):
            raise ValueError("cost breakdown requires named CostComponent values")

    def named_components(self) -> tuple[tuple[str, CostComponent], ...]:
        return (
            ("fees", self.fees),
            ("delivery_fee", self.delivery_fee),
            ("spread", self.spread),
            ("slippage", self.slippage),
            ("impact", self.impact),
            ("funding", self.funding),
            ("basis", self.basis),
            ("nonfill", self.nonfill),
            ("adverse_selection", self.adverse_selection),
            ("hedge", self.hedge),
            ("model_risk_reserve", self.model_risk_reserve),
        )

    @property
    def missing_components(self) -> tuple[str, ...]:
        return tuple(name for name, item in self.named_components() if item.amount_usdc is None)

    @property
    def total_usdc(self) -> Decimal | None:
        if self.missing_components:
            return None
        return sum(
            (
                item.amount_usdc
                for _, item in self.named_components()
                if item.amount_usdc is not None
            ),
            _ZERO,
        )


def _mint_cost_breakdown(
    data_identity: CausalDataIdentity,
    *,
    fees: CostComponent,
    delivery_fee: CostComponent,
    spread: CostComponent,
    slippage: CostComponent,
    impact: CostComponent,
    funding: CostComponent,
    basis: CostComponent,
    nonfill: CostComponent,
    adverse_selection: CostComponent,
    hedge: CostComponent,
    model_risk_reserve: CostComponent,
    execution_mode: Literal["MARKETABLE_TAKER", "MAKER", "MULTI_LEG"],
) -> CostBreakdown:
    """Create a named cost vector and derive its scope from each component state."""

    named = (
        fees,
        delivery_fee,
        spread,
        slippage,
        impact,
        funding,
        basis,
        nonfill,
        adverse_selection,
        hedge,
        model_risk_reserve,
    )
    states = {item.state for item in named}
    if states <= {CostState.OBSERVED, CostState.NOT_APPLICABLE}:
        scope: Literal["REPLAY_OBSERVED", "EXPLICIT_SCENARIO", "MIXED"] = "REPLAY_OBSERVED"
    elif states <= {
        CostState.PUBLIC_SCENARIO,
        CostState.SYNTHETIC_SCENARIO,
        CostState.NOT_APPLICABLE,
    }:
        scope = "EXPLICIT_SCENARIO"
    else:
        scope = "MIXED"
    return _mint(
        CostBreakdown,
        {
            "data_identity": data_identity,
            "fees": fees,
            "delivery_fee": delivery_fee,
            "spread": spread,
            "slippage": slippage,
            "impact": impact,
            "funding": funding,
            "basis": basis,
            "nonfill": nonfill,
            "adverse_selection": adverse_selection,
            "hedge": hedge,
            "model_risk_reserve": model_risk_reserve,
            "execution_mode": execution_mode,
            "evidence_scope": scope,
        },
    )


def assemble_cost_breakdown(
    data_identity: CausalDataIdentity,
    *,
    fees: CostComponent,
    delivery_fee: CostComponent,
    spread: CostComponent,
    slippage: CostComponent,
    impact: CostComponent,
    funding: CostComponent,
    basis: CostComponent,
    nonfill: CostComponent,
    adverse_selection: CostComponent,
    hedge: CostComponent,
    model_risk_reserve: CostComponent,
    execution_mode: Literal["MARKETABLE_TAKER", "MAKER", "MULTI_LEG"],
) -> CostBreakdown:
    """Assemble an explicit public or synthetic reference cost vector."""

    components = (
        fees,
        delivery_fee,
        spread,
        slippage,
        impact,
        funding,
        basis,
        nonfill,
        adverse_selection,
        hedge,
        model_risk_reserve,
    )
    permitted_states = {
        CostState.PUBLIC_SCENARIO,
        CostState.SYNTHETIC_SCENARIO,
        CostState.NOT_APPLICABLE,
        CostState.UNKNOWN,
        CostState.UNCALIBRATED,
        CostState.INSUFFICIENT,
    }
    if any(item.state not in permitted_states for item in components):
        raise ValueError("public cost assembly accepts only explicit scenarios and unknowns")
    return _mint_cost_breakdown(
        data_identity,
        fees=fees,
        delivery_fee=delivery_fee,
        spread=spread,
        slippage=slippage,
        impact=impact,
        funding=funding,
        basis=basis,
        nonfill=nonfill,
        adverse_selection=adverse_selection,
        hedge=hedge,
        model_risk_reserve=model_risk_reserve,
        execution_mode=execution_mode,
    )


def marketable_cost_breakdown(
    quote: ExecutionQuote,
    fill: MarketableFill,
    fee_assessment: FeeAssessment,
    *,
    delivery_fee: CostComponent,
    hedge_selected: bool,
    hedge_cost: CostComponent | None = None,
    funding_cost: CostComponent | None = None,
    basis_cost: CostComponent | None = None,
    adverse_selection: CostComponent | None = None,
    impact: CostComponent | None = None,
    model_risk_reserve: CostComponent | None = None,
) -> CostBreakdown:
    _require_minted(quote, ExecutionQuote, "execution quote")
    _require_minted(fill, MarketableFill, "marketable fill")
    if type(fee_assessment) is not FeeAssessment:
        raise TypeError("marketable cost requires an explicit FeeAssessment")
    if fee_assessment.as_of_utc != quote.cutoff_utc:
        raise ValueError("fee assessment timestamp must match the authorized quote cutoff")
    if not isinstance(delivery_fee, CostComponent):
        raise TypeError("delivery fee must be an explicit CostComponent")
    caller_components = (
        fee_assessment.scenario_component,
        delivery_fee,
        hedge_cost,
        funding_cost,
        basis_cost,
        adverse_selection,
        impact,
        model_risk_reserve,
    )
    if any(
        item is not None and item.state in {CostState.OBSERVED, CostState.CALIBRATED}
        for item in caller_components
    ):
        raise ValueError(
            "caller-supplied costs must be explicit scenarios; replay-observed costs "
            "are computed internally"
        )
    if quote.data_identity != fill.data_identity:
        raise ValueError("quote and fill causal identities do not match")
    if fill.state is FillState.FULL_FILL:
        nonfill = not_applicable_cost("FULL_MARKETABLE_FILL", provenance=fill.quote_record_id)
    else:
        nonfill = unknown_cost(
            "UNFILLED_MARKETABLE_REMAINDER",
            ExecutionFailureCode.PARTIAL_FILL_ONLY,
            provenance=fill.quote_record_id,
        )
    if hedge_selected:
        hedge = hedge_cost or unknown_cost(
            "HEDGE_COST_NOT_SUPPLIED", ExecutionFailureCode.INSUFFICIENT_EXECUTION_DEPTH
        )
        funding = funding_cost or unknown_cost(
            "HEDGE_FUNDING_PROJECTION_UNAVAILABLE", ExecutionFailureCode.INSUFFICIENT_FUNDING_DATA
        )
        basis = basis_cost or unknown_cost(
            "HEDGE_BASIS_PROJECTION_UNAVAILABLE", ExecutionFailureCode.INSUFFICIENT_BASIS_DATA
        )
    else:
        hedge = not_applicable_cost("NO_HEDGE_SELECTED", provenance="EXPLICIT_NO_HEDGE_SCENARIO")
        funding = not_applicable_cost("NO_HEDGE_FUNDING", provenance="EXPLICIT_NO_HEDGE_SCENARIO")
        basis = not_applicable_cost("NO_HEDGE_BASIS", provenance="EXPLICIT_NO_HEDGE_SCENARIO")
    components = (
        fee_assessment.scenario_component,
        delivery_fee,
        spread_cost_component(quote, fill),
        slippage_cost_component(fill),
        impact
        or unknown_cost(
            "MARKET_IMPACT_NOT_CALIBRATED",
            ExecutionFailureCode.INSUFFICIENT_SLIPPAGE_CALIBRATION,
            state=CostState.UNCALIBRATED,
        ),
        funding,
        basis,
        nonfill,
        adverse_selection
        or unknown_cost(
            "POST_FILL_ADVERSE_SELECTION_NOT_CALIBRATED",
            ExecutionFailureCode.INSUFFICIENT_ADVERSE_SELECTION_DATA,
            state=CostState.UNCALIBRATED,
        ),
        hedge,
        model_risk_reserve
        or unknown_cost(
            "MODEL_RISK_RESERVE_NOT_SPECIFIED", ExecutionFailureCode.EXECUTION_ECONOMICS_INCOMPLETE
        ),
    )
    return _mint_cost_breakdown(
        quote.data_identity,
        fees=components[0],
        delivery_fee=components[1],
        spread=components[2],
        slippage=components[3],
        impact=components[4],
        funding=components[5],
        basis=components[6],
        nonfill=components[7],
        adverse_selection=components[8],
        hedge=components[9],
        model_risk_reserve=components[10],
        execution_mode="MARKETABLE_TAKER",
    )


@dataclass(frozen=True, slots=True)
class MakerFillObservation:
    bucket_key: tuple[str, int, int]
    filled: bool
    evidence_id: str
    evidence_sha256: str | None
    synthetic: bool = False


@dataclass(frozen=True, slots=True)
class MakerFillEstimate:
    probability_fill: Decimal | None
    sample_count: int
    state: CostState
    failure_code: ExecutionFailureCode | None
    evidence_ids: tuple[str, ...]


def estimate_maker_fill_bucket(
    observations: tuple[MakerFillObservation, ...], bucket_key: tuple[str, int, int]
) -> MakerFillEstimate:
    selected = tuple(item for item in observations if item.bucket_key == bucket_key)
    if not selected:
        return MakerFillEstimate(
            None,
            0,
            CostState.INSUFFICIENT,
            ExecutionFailureCode.INSUFFICIENT_FILL_CALIBRATION_DATA,
            (),
        )
    if any(not item.evidence_id.strip() for item in selected):
        raise ValueError("maker observations require evidence identifiers")
    filled = sum(1 for item in selected if item.filled)
    probability = Decimal(filled) / Decimal(len(selected))
    if all(item.synthetic for item in selected):
        state = CostState.SYNTHETIC_SCENARIO
    elif any(item.synthetic for item in selected):
        raise ValueError("synthetic and empirical maker observations cannot share a bucket")
    elif all(
        isinstance(item.evidence_sha256, str)
        and len(item.evidence_sha256) == 64
        and all(char in "0123456789abcdef" for char in item.evidence_sha256)
        for item in selected
    ):
        state = CostState.CALIBRATED
    else:
        return MakerFillEstimate(
            None,
            len(selected),
            CostState.INSUFFICIENT,
            ExecutionFailureCode.INSUFFICIENT_FILL_CALIBRATION_DATA,
            tuple(item.evidence_id for item in selected),
        )
    return MakerFillEstimate(
        probability,
        len(selected),
        state,
        None,
        tuple(item.evidence_id for item in selected),
    )


def nonfill_penalty_component(
    estimate: MakerFillEstimate,
    *,
    expected_lost_edge_usdc: Decimal | None,
) -> CostComponent:
    if (
        estimate.probability_fill is None
        or estimate.state in {CostState.UNKNOWN, CostState.UNCALIBRATED, CostState.INSUFFICIENT}
        or expected_lost_edge_usdc is None
    ):
        return unknown_cost(
            "P_NO_FILL_TIMES_LOST_EDGE_REQUIRES_FILL_AND_OPPORTUNITY_CALIBRATION",
            ExecutionFailureCode.INSUFFICIENT_FILL_CALIBRATION_DATA,
        )
    if not expected_lost_edge_usdc.is_finite() or expected_lost_edge_usdc < 0:
        raise ValueError("expected lost edge must be finite and nonnegative")
    amount = (_ONE - estimate.probability_fill) * expected_lost_edge_usdc
    return CostComponent(
        amount,
        "P_NO_FILL*EXPECTED_LOST_EDGE",
        ",".join(estimate.evidence_ids),
        estimate.state,
        (f"fill probability={estimate.probability_fill}",),
    )


@dataclass(frozen=True, slots=True)
class PostFillDriftObservation:
    side: OrderSide
    fill_price: Decimal
    post_fill_price: Decimal
    quantity_btc: Decimal
    evidence_id: str
    synthetic: bool = False
    evidence_sha256: str | None = None


def adverse_selection_component(
    observations: tuple[PostFillDriftObservation, ...],
) -> CostComponent:
    if not observations:
        return unknown_cost(
            "NO_QUALIFYING_POST_FILL_DRIFT_OBSERVATIONS",
            ExecutionFailureCode.INSUFFICIENT_ADVERSE_SELECTION_DATA,
            state=CostState.UNCALIBRATED,
        )
    costs: list[Decimal] = []
    for item in observations:
        if (
            not item.fill_price.is_finite()
            or not item.post_fill_price.is_finite()
            or not item.quantity_btc.is_finite()
            or item.fill_price <= 0
            or item.post_fill_price <= 0
            or item.quantity_btc <= 0
            or not item.evidence_id.strip()
        ):
            raise ValueError("post-fill observations must contain valid prices and quantities")
        signed_move = item.post_fill_price - item.fill_price
        if item.side is OrderSide.SELL:
            signed_move = -signed_move
        costs.append(max(_ZERO, -signed_move * item.quantity_btc))
    synthetic = all(item.synthetic for item in observations)
    if any(item.synthetic for item in observations) and not synthetic:
        raise ValueError("synthetic and empirical post-fill observations cannot be mixed")
    if not synthetic and any(
        not isinstance(item.evidence_sha256, str)
        or len(item.evidence_sha256) != 64
        or any(char not in "0123456789abcdef" for char in item.evidence_sha256)
        for item in observations
    ):
        return unknown_cost(
            "POST_FILL_OBSERVATIONS_LACK_HASHED_SOURCE_EVIDENCE",
            ExecutionFailureCode.INSUFFICIENT_ADVERSE_SELECTION_DATA,
        )
    state = CostState.SYNTHETIC_SCENARIO if synthetic else CostState.CALIBRATED
    return CostComponent(
        sum(costs, _ZERO) / Decimal(len(costs)),
        "MEAN_MAX_ZERO_NEGATIVE_SIGNED_POST_FILL_DRIFT",
        ",".join(item.evidence_id for item in observations),
        state,
        ("diagnostic average per observation; synthetic data is not empirical calibration",)
        if synthetic
        else (),
    )


@dataclass(frozen=True, slots=True)
class LegEconomics:
    leg_id: str
    side: OrderSide
    fill: MarketableFill
    costs: CostBreakdown


@dataclass(frozen=True, slots=True)
class MultiLegEconomics:
    legs: tuple[LegEconomics, ...]
    aggregate_components_usdc: tuple[tuple[str, Decimal | None], ...]
    all_legs_full: bool
    native_combo_state: ExecutionFailureCode
    leg_risk_note: str


def aggregate_multi_leg_economics(legs: tuple[LegEconomics, ...]) -> MultiLegEconomics:
    if not legs:
        raise ValueError("multi-leg execution requires at least one leg")
    for leg in legs:
        _require_minted(leg.fill, MarketableFill, "multi-leg marketable fill")
        _require_minted(leg.costs, CostBreakdown, "multi-leg cost breakdown")
        if leg.side is not leg.fill.side or leg.fill.data_identity != leg.costs.data_identity:
            raise ValueError("multi-leg side and fill/cost causal identities must match")
    identities = {leg.costs.data_identity for leg in legs}
    if len(identities) != 1:
        raise ValueError("all multi-leg costs must share one causal data identity")
    names = tuple(name for name, _ in legs[0].costs.named_components())
    totals: list[tuple[str, Decimal | None]] = []
    for name in names:
        values = [dict(leg.costs.named_components())[name].amount_usdc for leg in legs]
        total = (
            None
            if any(value is None for value in values)
            else sum((value for value in values if value is not None), _ZERO)
        )
        totals.append((name, total))
    return MultiLegEconomics(
        legs,
        tuple(totals),
        all(leg.fill.state is FillState.FULL_FILL for leg in legs),
        ExecutionFailureCode.COMBO_DATA_UNAVAILABLE,
        "Leg costs are summed independently; no atomic or simultaneous fills are assumed.",
    )


@dataclass(frozen=True, slots=True)
class EdgeEstimate:
    status: Literal["EXECUTABLE_EDGE_ESTIMATE", "EXECUTION_ECONOMICS_INCOMPLETE"]
    expected_gross_payoff_usdc: Decimal
    entry_debit_usdc: Decimal | None
    total_cost_usdc: Decimal | None
    edge_usdc: Decimal | None
    missing_components: tuple[str, ...]
    data_identity: CausalDataIdentity
    evidence_scope: Literal["REPLAY_OBSERVED", "EXPLICIT_SCENARIO", "MIXED"]
    promotion_eligible: Literal[False] = False


def _entry_cashflow(
    entry_legs: tuple[LegEconomics, ...],
    portfolio: object,
    records: tuple[NormalizedMarketRecord, ...],
    identity: CausalDataIdentity,
) -> CostComponent:
    from ov1.quant.valuation.payoff import OptionLeg, TerminalPortfolio

    if type(portfolio) is not TerminalPortfolio or len(entry_legs) != len(portfolio.legs):
        raise ValueError("entry fills must map one-to-one to the terminal option legs")
    cashflow = _ZERO
    source_ids: list[str] = []
    source_kinds: set[str] = set()
    for execution, option_leg in zip(entry_legs, portfolio.legs, strict=True):
        if type(execution) is not LegEconomics or type(option_leg) is not OptionLeg:
            raise TypeError("entry executions and portfolio legs require exact canonical types")
        _require_minted(execution.fill, MarketableFill, "entry marketable fill")
        _require_minted(execution.costs, CostBreakdown, "entry leg cost breakdown")
        fill = execution.fill
        if fill.data_identity != identity or execution.costs.data_identity != identity:
            raise ValueError("entry fills and costs must match the authorized replay identity")
        if execution.side is not fill.side:
            raise ValueError("entry leg side differs from its verified fill side")
        expected_side = OrderSide.BUY if option_leg.signed_contracts > 0 else OrderSide.SELL
        expected_quantity = abs(
            Decimal(str(option_leg.signed_contracts)) * Decimal(str(option_leg.contract_size_btc))
        )
        if fill.side is not expected_side or fill.requested_quantity_btc != expected_quantity:
            raise ValueError("entry fill side or quantity does not match the option portfolio leg")
        if fill.state is not FillState.FULL_FILL or fill.vwap_usdc_per_btc is None:
            return unknown_cost(
                "ENTRY_PORTFOLIO_NOT_FULLY_FILLED",
                ExecutionFailureCode.PARTIAL_FILL_ONLY,
                provenance=fill.quote_record_id,
            )
        if fill.quote_source_kind != "SYNTHETIC_SCENARIO":
            metadata = [
                record
                for record in records
                if record.raw_record_sequence <= fill.quote_sequence
                and isinstance(record.payload, NormalizedInstrument)
                and record.payload.instrument_id == fill.instrument_id
            ]
            if not metadata:
                raise ValueError("entry option fill lacks causal instrument metadata")
            instrument_record = max(metadata, key=lambda item: item.raw_record_sequence)
            instrument = instrument_record.payload
            assert isinstance(instrument, NormalizedInstrument)
            option_type = instrument.option_type.lower() if instrument.option_type else ""
            expected_type = "call" if option_leg.option_type == "call" else "put"
            if (
                option_type not in {expected_type, expected_type[0]}
                or instrument.strike != Decimal(str(option_leg.strike))
                or instrument.expiration_time_utc != option_leg.expiry_utc
                or (
                    instrument.contract_size is not None
                    and instrument.contract_size != Decimal(str(option_leg.contract_size_btc))
                )
            ):
                raise ValueError("entry instrument metadata does not match its payoff leg")
        leg_cashflow = fill.notional_usdc
        cashflow += leg_cashflow if fill.side is OrderSide.BUY else -leg_cashflow
        source_ids.append(fill.quote_record_id)
        source_kinds.add(fill.quote_source_kind)
    if source_kinds == {"SYNTHETIC_SCENARIO"}:
        state = CostState.SYNTHETIC_SCENARIO
    elif "SYNTHETIC_SCENARIO" in source_kinds:
        return unknown_cost(
            "MIXED_SYNTHETIC_AND_REPLAY_ENTRY_LEGS",
            ExecutionFailureCode.EXECUTION_ECONOMICS_INCOMPLETE,
        )
    else:
        state = CostState.OBSERVED
    return CostComponent(
        cashflow,
        "SUM_BUY_NOTIONAL_MINUS_SELL_NOTIONAL_FROM_MARKETABLE_VWAPS",
        ",".join(source_ids),
        state,
        ("bid/ask visible-book execution prices only; mark/mid/last are not fills",),
    )


def estimate_executable_edge(
    replay: _VerifiedReplaySessionAPI,
    view: AuthoritativeCausalView,
    *,
    distribution: object,
    portfolio: object,
    entry_legs: tuple[LegEconomics, ...],
    costs: CostBreakdown,
) -> EdgeEstimate:
    """Apply explicit costs to an attested 000E P* payoff; never fills missing costs with zero."""

    from ov1.quant.forecasting.physical import (
        PhysicalDistribution,
        require_authoritative_physical_distribution,
    )
    from ov1.quant.valuation.payoff import (
        TerminalPortfolio,
        summarize_terminal_payoff_under_physical,
    )

    validated, records = require_causal_view(replay, view)
    _require_minted(costs, CostBreakdown, "execution cost breakdown")
    identity = causal_identity(validated)
    if type(distribution) is not PhysicalDistribution or type(portfolio) is not TerminalPortfolio:
        raise TypeError("edge estimate requires exact 000E P* and terminal portfolio types")
    attested = require_authoritative_physical_distribution(distribution)
    if attested.data_identity != identity or costs.data_identity != identity:
        raise ValueError("P*, execution costs, and quote view must share exact causal identity")
    entry_cashflow = _entry_cashflow(entry_legs, portfolio, records, identity)
    summary = summarize_terminal_payoff_under_physical(portfolio, distribution)
    gross = Decimal(str(summary.expected_terminal_payoff_usdc))
    missing = costs.missing_components + (
        ("entry_fill",) if entry_cashflow.amount_usdc is None else ()
    )
    total = costs.total_usdc
    if missing or total is None or entry_cashflow.amount_usdc is None:
        return EdgeEstimate(
            "EXECUTION_ECONOMICS_INCOMPLETE",
            gross,
            entry_cashflow.amount_usdc,
            None,
            None,
            missing,
            identity,
            costs.evidence_scope,
        )
    return EdgeEstimate(
        "EXECUTABLE_EDGE_ESTIMATE",
        gross,
        entry_cashflow.amount_usdc,
        total,
        gross - entry_cashflow.amount_usdc - total,
        (),
        identity,
        costs.evidence_scope,
    )
