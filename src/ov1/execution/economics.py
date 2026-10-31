"""Replay-bound, research-only option execution economics primitives."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, fields, is_dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from hashlib import sha256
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


def _canonical_value(value: object) -> object:
    """Copy supported authority content into recursively immutable primitives."""

    if type(value) in {type(None), bool, int, str, Decimal, datetime}:
        return value
    if isinstance(value, StrEnum):
        if type(value) is StrEnum:
            raise TypeError("authority enums require an exact runtime type")
        return ("enum", type(value).__qualname__, value.value)
    if type(value) is tuple:
        return tuple(_canonical_value(item) for item in value)
    if type(value) is BookLevel:
        return (
            "model",
            "BookLevel",
            (
                ("price", _canonical_value(object.__getattribute__(value, "price"))),
                ("amount", _canonical_value(object.__getattribute__(value, "amount"))),
            ),
        )
    if is_dataclass(value):
        if type(value) not in {
            CausalDataIdentity,
            BookLevel,
            CostComponent,
            CostExecutionContext,
            FeeExecutionBinding,
        }:
            raise TypeError("authority snapshots reject unrecognized nested dataclasses")
        return (
            "dataclass",
            type(value).__qualname__,
            tuple(
                (item.name, _canonical_value(object.__getattribute__(value, item.name)))
                for item in fields(cast(Any, value))
            ),
        )
    raise TypeError(f"authority snapshots reject mutable or unsupported {type(value).__name__}")


def _snapshot(value: object) -> tuple[tuple[str, object], ...]:
    return tuple(
        (item.name, _canonical_value(object.__getattribute__(value, item.name)))
        for item in fields(cast(Any, value))
    )


def _snapshot_digest(content: object) -> str:
    def json_value(value: object) -> object:
        if isinstance(value, Decimal):
            return {"decimal": str(value)}
        if isinstance(value, datetime):
            return {"datetime": value.isoformat()}
        if type(value) is tuple:
            return [json_value(item) for item in value]
        if type(value) is list:
            return [json_value(item) for item in value]
        if isinstance(value, StrEnum):
            return {"enum": type(value).__qualname__, "value": value.value}
        if type(value) in {type(None), bool, int, str}:
            return value
        raise TypeError(f"cannot digest canonical value of type {type(value).__name__}")

    encoded = json.dumps(json_value(content), sort_keys=True, separators=(",", ":"))
    return sha256(encoded.encode("utf-8")).hexdigest()


def _require_minted_content(
    value: object, expected_type: type[Any], label: str
) -> tuple[tuple[str, object], ...]:
    if type(value) is not expected_type:
        raise TypeError(f"{label} must have its exact validated type")
    try:
        observed = _snapshot(value)
    except (AttributeError, TypeError) as exc:
        raise TypeError(f"{label} lacks intact factory authority") from exc
    with _minted_lock:
        attested = _minted_snapshots.get(value)
    if attested is None or observed != attested:
        raise TypeError(f"{label} lacks intact factory authority")
    return observed


def _mint[T](value_type: type[T], values: dict[str, object]) -> T:
    values = _detach_mint_values(value_type, values)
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
    _require_minted_content(value, expected_type, label)
    return cast(T, value)


def _detach_causal_identity(value: object) -> CausalDataIdentity:
    if type(value) is not CausalDataIdentity:
        raise TypeError("causal identity requires its exact runtime type")
    session = object.__getattribute__(value, "capture_session_id")
    source = object.__getattribute__(value, "verified_source_identity")
    prefix = object.__getattribute__(value, "prefix_sha256")
    sequence = object.__getattribute__(value, "arrival_sequence")
    cutoff = object.__getattribute__(value, "observed_cutoff_utc")
    basis = object.__getattribute__(value, "cutoff_basis")
    if (
        type(session) is not str
        or not session
        or type(source) is not str
        or not source
        or type(prefix) is not str
        or len(prefix) != 64
        or any(char not in "0123456789abcdef" for char in prefix)
        or type(sequence) is not int
        or sequence < 0
        or type(cutoff) is not datetime
        or type(basis) is not str
        or not basis
    ):
        raise TypeError("causal identity contains invalid canonical values")
    _require_utc(cutoff, "identity cutoff")
    return CausalDataIdentity(session, source, prefix, sequence, cutoff, basis)


def _clone_cost_component(value: object) -> CostComponent:
    if type(value) is not CostComponent:
        raise TypeError("cost components require their exact runtime type")
    return CostComponent(
        value.amount_usdc,
        value.method,
        value.provenance,
        value.state,
        tuple(value.assumptions),
        value.failure_code,
        value.currency,
        value.accounting_role,
        value.fill_identity_sha256,
        value.component_kind,
    )


def _detach_mint_values(value_type: type[Any], values: dict[str, object]) -> dict[str, object]:
    detached = dict(values)
    if value_type is globals().get("ExecutionQuote"):
        detached["data_identity"] = _detach_causal_identity(detached["data_identity"])
        for name in ("bid_levels", "ask_levels"):
            levels = detached[name]
            if type(levels) is not tuple:
                raise TypeError("quote levels must be an exact tuple")
            cloned: list[BookLevel] = []
            for level in levels:
                if type(level) is not BookLevel:
                    raise TypeError("quote levels require exact BookLevel values")
                cloned.append(BookLevel(price=level.price, amount=level.amount))
            detached[name] = tuple(cloned)
    elif value_type is globals().get("MarketableFill"):
        detached["data_identity"] = _detach_causal_identity(detached["data_identity"])
    elif value_type is globals().get("CostBreakdown"):
        detached["data_identity"] = _detach_causal_identity(detached["data_identity"])
        for name in _COST_COMPONENT_NAMES:
            detached[name] = _clone_cost_component(detached[name])
        context = detached["execution_context"]
        if type(context) is not CostExecutionContext:
            raise TypeError("cost execution context requires its exact runtime type")
        detached["execution_context"] = CostExecutionContext(
            accounting_basis=context.accounting_basis,
            has_hedge_action=context.has_hedge_action,
            hedge_instrument=context.hedge_instrument,
        )
    elif value_type is globals().get("FeeAssessment"):
        detached["scenario_component"] = _clone_cost_component(detached["scenario_component"])
        detached["account_effective_component"] = _clone_cost_component(
            detached["account_effective_component"]
        )
    return detached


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
    REPLAY_OBSERVED_SIMULATION = "REPLAY_OBSERVED_SIMULATION"
    PUBLIC_SCENARIO = "PUBLIC_SCENARIO"
    SYNTHETIC_SCENARIO = "SYNTHETIC_SCENARIO"
    SYNTHETIC_REFERENCE = "SYNTHETIC_REFERENCE"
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
    FEE_SCHEDULE_EFFECTIVITY_UNVERIFIED = "FEE_SCHEDULE_EFFECTIVITY_UNVERIFIED"
    INVALID_PROBABILITY = "INVALID_PROBABILITY"


class ExecutionMode(StrEnum):
    MARKETABLE_VISIBLE_DEPTH = "MARKETABLE_VISIBLE_DEPTH"


class CostEvidenceSource(StrEnum):
    REPLAY_OBSERVED_BOOK = "REPLAY_OBSERVED_BOOK"
    SYNTHETIC_SCENARIO = "SYNTHETIC_SCENARIO"
    EXPLICIT_SCENARIO = "EXPLICIT_SCENARIO"
    MIXED = "MIXED"


class CostAccountingRole(StrEnum):
    ADDITIVE_TO_EXECUTABLE_EDGE = "ADDITIVE_TO_EXECUTABLE_EDGE"
    EMBEDDED_IN_EXECUTION_CASHFLOW = "EMBEDDED_IN_EXECUTION_CASHFLOW"
    DIAGNOSTIC_ONLY = "DIAGNOSTIC_ONLY"
    UNKNOWN_INCOMPLETE = "UNKNOWN_INCOMPLETE"


class CostComponentKind(StrEnum):
    TRADING_FEE = "TRADING_FEE"
    DELIVERY_FEE = "DELIVERY_FEE"
    SPREAD = "SPREAD"
    SLIPPAGE = "SLIPPAGE"
    IMPACT = "IMPACT"
    FUNDING = "FUNDING"
    BASIS = "BASIS"
    NON_FILL = "NON_FILL"
    ADVERSE_SELECTION = "ADVERSE_SELECTION"
    HEDGE = "HEDGE"
    MODEL_RISK_RESERVE = "MODEL_RISK_RESERVE"


class CostApplicability(StrEnum):
    APPLICABLE_REQUIRED = "APPLICABLE_REQUIRED"
    EMBEDDED_APPLICABLE = "EMBEDDED_APPLICABLE"
    PROVEN_NOT_APPLICABLE = "PROVEN_NOT_APPLICABLE"
    APPLICABILITY_UNKNOWN = "APPLICABILITY_UNKNOWN"


class CostAccountingBasis(StrEnum):
    ACTUAL_EXECUTED_CASHFLOW = "ACTUAL_EXECUTED_CASHFLOW"


class CostHedgeInstrument(StrEnum):
    PERPETUAL = "PERPETUAL"
    FUTURE = "FUTURE"


EXECUTION_COST_POLICY_VERSION = "OV1_EXECUTION_COST_POLICY_V1"


@dataclass(frozen=True, slots=True)
class CostExecutionContext:
    """Typed structural context needed by the current execution-cost policy."""

    accounting_basis: CostAccountingBasis = CostAccountingBasis.ACTUAL_EXECUTED_CASHFLOW
    has_hedge_action: bool = False
    hedge_instrument: CostHedgeInstrument | None = None

    def __post_init__(self) -> None:
        if type(self.accounting_basis) is not CostAccountingBasis:
            raise ValueError("accounting_basis must use the exact CostAccountingBasis enum")
        if type(self.has_hedge_action) is not bool:
            raise ValueError("has_hedge_action must be an exact bool")
        if (
            self.hedge_instrument is not None
            and type(self.hedge_instrument) is not CostHedgeInstrument
        ):
            raise ValueError("hedge_instrument must use the exact CostHedgeInstrument enum")
        if not self.has_hedge_action and self.hedge_instrument is not None:
            raise ValueError("hedge instrument requires a hedge action")


_COST_COMPONENT_NAMES = (
    "fees",
    "delivery_fee",
    "spread",
    "slippage",
    "impact",
    "funding",
    "basis",
    "nonfill",
    "adverse_selection",
    "hedge",
    "model_risk_reserve",
)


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
    accounting_role: CostAccountingRole | None = None
    fill_identity_sha256: str | None = None
    component_kind: CostComponentKind | None = None

    def __post_init__(self) -> None:
        if (
            type(self.method) is not str
            or not self.method.strip()
            or type(self.provenance) is not str
            or not self.provenance.strip()
        ):
            raise ValueError("cost method and provenance must be explicit")
        if type(self.state) is not CostState:
            raise ValueError("cost state must be an explicit CostState")
        if type(self.currency) is not str or self.currency != USDC:
            raise ValueError("execution cost currency must be USDC")
        if type(self.assumptions) is not tuple or any(
            type(item) is not str for item in self.assumptions
        ):
            raise ValueError("cost assumptions must be immutable strings")
        if self.failure_code is not None and type(self.failure_code) is not ExecutionFailureCode:
            raise ValueError("cost failure code must use the exact failure enum")
        if (
            self.accounting_role is not None
            and type(self.accounting_role) is not CostAccountingRole
        ):
            raise ValueError("cost accounting role must use the exact CostAccountingRole enum")
        if self.component_kind is not None and type(self.component_kind) is not CostComponentKind:
            raise ValueError("cost component kind must use the exact CostComponentKind enum")
        if self.fill_identity_sha256 is not None and (
            type(self.fill_identity_sha256) is not str
            or len(self.fill_identity_sha256) != 64
            or any(char not in "0123456789abcdef" for char in self.fill_identity_sha256)
        ):
            raise ValueError("fill identity binding must be a lowercase SHA-256 digest")
        if self.amount_usdc is not None and (
            type(self.amount_usdc) is not Decimal or not self.amount_usdc.is_finite()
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
        if (
            self.accounting_role is CostAccountingRole.UNKNOWN_INCOMPLETE
            and self.amount_usdc is not None
        ):
            raise ValueError("unknown-incomplete accounting role cannot carry a numeric amount")


def unknown_cost(
    method: str,
    failure_code: ExecutionFailureCode,
    *,
    provenance: str = "MISSING_EVIDENCE",
    state: CostState = CostState.INSUFFICIENT,
    assumptions: tuple[str, ...] = (),
    accounting_role: CostAccountingRole | None = None,
    fill_identity_sha256: str | None = None,
) -> CostComponent:
    return CostComponent(
        None,
        method,
        provenance,
        state,
        assumptions,
        failure_code,
        accounting_role=accounting_role,
        fill_identity_sha256=fill_identity_sha256,
    )


def not_applicable_cost(method: str, *, provenance: str) -> CostComponent:
    return CostComponent(_ZERO, method, provenance, CostState.NOT_APPLICABLE)


_COST_KIND_BY_NAME: dict[str, CostComponentKind] = {
    "fees": CostComponentKind.TRADING_FEE,
    "delivery_fee": CostComponentKind.DELIVERY_FEE,
    "spread": CostComponentKind.SPREAD,
    "slippage": CostComponentKind.SLIPPAGE,
    "impact": CostComponentKind.IMPACT,
    "funding": CostComponentKind.FUNDING,
    "basis": CostComponentKind.BASIS,
    "nonfill": CostComponentKind.NON_FILL,
    "adverse_selection": CostComponentKind.ADVERSE_SELECTION,
    "hedge": CostComponentKind.HEDGE,
    "model_risk_reserve": CostComponentKind.MODEL_RISK_RESERVE,
}


def _resolve_component_policy(
    kind: CostComponentKind,
    execution_mode: ExecutionMode,
    context: CostExecutionContext,
    fill_states: tuple[FillState, ...],
) -> tuple[CostApplicability, CostAccountingRole, str]:
    if type(kind) is not CostComponentKind:
        raise TypeError("component policy requires an exact canonical kind")
    if type(execution_mode) is not ExecutionMode:
        raise TypeError("component policy requires an exact execution mode")
    if type(context) is not CostExecutionContext:
        raise TypeError("component policy requires an exact typed execution context")
    if context.accounting_basis is not CostAccountingBasis.ACTUAL_EXECUTED_CASHFLOW:
        raise ValueError("no canonical cost policy exists for this accounting basis")
    if type(fill_states) is not tuple or any(type(state) is not FillState for state in fill_states):
        raise TypeError("component policy requires fill states derived from exact fills")
    if execution_mode is not ExecutionMode.MARKETABLE_VISIBLE_DEPTH:
        raise ValueError("no canonical cost policy exists for this execution mode")

    if kind in {CostComponentKind.SPREAD, CostComponentKind.SLIPPAGE}:
        role = CostAccountingRole.EMBEDDED_IN_EXECUTION_CASHFLOW
        applicability = CostApplicability.EMBEDDED_APPLICABLE
        rule = "ACTUAL_EXECUTED_CASHFLOW_EMBEDS_MARKETABLE_PRICE_EFFECT"
    else:
        role = CostAccountingRole.ADDITIVE_TO_EXECUTABLE_EDGE
        applicability = CostApplicability.APPLICABLE_REQUIRED
        rule = "MARKETABLE_EXECUTION_REQUIRES_COST_COMPONENT"

    if kind is CostComponentKind.FUNDING:
        if not context.has_hedge_action:
            applicability = CostApplicability.PROVEN_NOT_APPLICABLE
            rule = "NO_HEDGE_ACTION_IN_TYPED_EXECUTION_CONTEXT"
        elif context.hedge_instrument is CostHedgeInstrument.PERPETUAL:
            applicability = CostApplicability.APPLICABLE_REQUIRED
            rule = "PERPETUAL_HEDGE_FUNDING_REQUIRED"
        elif context.hedge_instrument is CostHedgeInstrument.FUTURE:
            applicability = CostApplicability.PROVEN_NOT_APPLICABLE
            rule = "FUTURE_HEDGE_HAS_NO_PERPETUAL_FUNDING_COMPONENT"
        else:
            applicability = CostApplicability.APPLICABILITY_UNKNOWN
            rule = "HEDGE_INSTRUMENT_UNKNOWN_FUNDING_APPLICABILITY"
    elif kind in {CostComponentKind.BASIS, CostComponentKind.HEDGE}:
        if context.has_hedge_action:
            applicability = CostApplicability.APPLICABLE_REQUIRED
            rule = "HEDGE_ACTION_PRESENT"
        else:
            applicability = CostApplicability.PROVEN_NOT_APPLICABLE
            rule = "NO_HEDGE_ACTION_IN_TYPED_EXECUTION_CONTEXT"
    elif kind is CostComponentKind.NON_FILL:
        if fill_states and all(state is FillState.FULL_FILL for state in fill_states):
            applicability = CostApplicability.PROVEN_NOT_APPLICABLE
            rule = "ALL_BOUND_MARKETABLE_FILLS_ARE_FULL"
        else:
            applicability = CostApplicability.APPLICABILITY_UNKNOWN
            rule = "NO_FILL_OR_PARTIAL_FILL_CONTEXT_DOES_NOT_PROVE_NONFILL_COST"
    elif kind in {CostComponentKind.TRADING_FEE, CostComponentKind.DELIVERY_FEE}:
        # Both trading and daily delivery fee scopes remain required until their
        # fee assessment establishes known economics. This does not infer zero.
        rule = "FEE_SCOPE_REQUIRES_VERIFIED_AMOUNT_OR_EXPLICIT_UNKNOWN"
    elif kind is CostComponentKind.ADVERSE_SELECTION:
        rule = "MARKETABLE_EXECUTION_DOES_NOT_PROVE_ZERO_ADVERSE_SELECTION"

    return applicability, role, rule


def _policy_rows(
    execution_mode: ExecutionMode,
    context: CostExecutionContext,
    fill_states: tuple[FillState, ...],
) -> tuple[tuple[str, str, str, str, str], ...]:
    return tuple(
        (
            name,
            kind.value,
            applicability.value,
            role.value,
            rule,
        )
        for name, kind in _COST_KIND_BY_NAME.items()
        for applicability, role, rule in (
            _resolve_component_policy(kind, execution_mode, context, fill_states),
        )
    )


def _canonicalize_cost_component(
    name: str,
    component: CostComponent,
    *,
    applicability: CostApplicability,
    role: CostAccountingRole,
    rule: str,
    context: CostExecutionContext,
    fill_states: tuple[FillState, ...],
) -> CostComponent:
    kind = _COST_KIND_BY_NAME[name]
    if type(component) is not CostComponent:
        raise TypeError("cost vector requires exact CostComponent values")
    if component.component_kind is not None and component.component_kind is not kind:
        raise ValueError(f"{name} component kind conflicts with its canonical vector position")
    if component.accounting_role is not None and component.accounting_role is not role:
        raise ValueError(f"{name} accounting role conflicts with canonical policy")
    if applicability is CostApplicability.PROVEN_NOT_APPLICABLE:
        if component.amount_usdc not in {None, _ZERO}:
            raise ValueError(f"{name} has a numeric amount despite canonical non-applicability")
        hedge_instrument = (
            context.hedge_instrument.value if context.hedge_instrument is not None else "UNKNOWN"
        )
        proof = (
            f"{EXECUTION_COST_POLICY_VERSION}:{kind.value}:{rule}:"
            f"basis={context.accounting_basis.value}:"
            f"hedge_action={context.has_hedge_action}:"
            f"hedge_instrument={hedge_instrument}:fills="
            f"{','.join(state.value for state in fill_states) or 'NONE'}"
        )
        return CostComponent(
            _ZERO,
            f"POLICY_PROVEN_NOT_APPLICABLE:{rule}",
            proof,
            CostState.NOT_APPLICABLE,
            ("applicability resolved by trusted canonical execution-cost policy",),
            accounting_role=role,
            fill_identity_sha256=component.fill_identity_sha256,
            component_kind=kind,
        )
    if component.state is CostState.NOT_APPLICABLE:
        raise ValueError(f"{name} cannot be caller-marked NOT_APPLICABLE under canonical policy")
    if (
        applicability is CostApplicability.APPLICABILITY_UNKNOWN
        and component.amount_usdc is not None
    ):
        raise ValueError(f"{name} amount cannot be numeric while applicability is unknown")
    return CostComponent(
        component.amount_usdc,
        component.method,
        component.provenance,
        component.state,
        component.assumptions,
        component.failure_code,
        component.currency,
        role,
        component.fill_identity_sha256,
        kind,
    )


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
        _detach_causal_identity(self.data_identity)
        if (
            type(self.instrument_id) is not str
            or not self.instrument_id
            or type(self.source_record_id) is not str
            or not self.source_record_id
            or type(self.source_sequence) is not int
            or self.source_sequence < 1
            or self.source_sequence > self.data_identity.arrival_sequence
        ):
            raise ValueError("quote instrument and source identity must be present")
        for timestamp in (self.observed_at_utc, self.cutoff_utc):
            if type(timestamp) is not datetime:
                raise ValueError("quote timestamps must be exact datetime values")
            offset = timestamp.utcoffset()
            if timestamp.tzinfo is None or offset is None or offset.total_seconds() != 0:
                raise ValueError("quote timestamps must be UTC")
        if self.observed_at_utc > self.cutoff_utc:
            raise ValueError("quote was observed after its causal cutoff")
        if type(self.source_kind) is not str or self.source_kind not in {
            "OPTION_BOOK",
            "OPTION_TICKER",
            "SYNTHETIC_SCENARIO",
        }:
            raise ValueError("quote source kind is outside the closed supported domain")
        if (
            type(self.best_bid) is not Decimal
            or type(self.best_ask) is not Decimal
            or not self.best_bid.is_finite()
            or not self.best_ask.is_finite()
            or self.best_bid <= 0
            or self.best_ask <= 0
            or self.best_bid > self.best_ask
        ):
            raise ValueError("quote is invalid or crossed")
        if self.min_trade_amount_btc is not None and (
            type(self.min_trade_amount_btc) is not Decimal
            or not self.min_trade_amount_btc.is_finite()
            or self.min_trade_amount_btc <= 0
        ):
            raise ValueError("minimum trade amount must be positive")
        if self.index_price is not None and (
            type(self.index_price) is not Decimal
            or not self.index_price.is_finite()
            or self.index_price <= 0
        ):
            raise ValueError("index price must be positive")
        if type(self.bid_levels) is not tuple or type(self.ask_levels) is not tuple:
            raise ValueError("quote depth must use exact immutable tuples")
        _validate_levels(self.bid_levels, OrderSide.SELL)
        _validate_levels(self.ask_levels, OrderSide.BUY)
        if self.bid_levels and self.bid_levels[0].price != self.best_bid:
            raise ValueError("visible bid depth must start at the quoted bid")
        if self.ask_levels and self.ask_levels[0].price != self.best_ask:
            raise ValueError("visible ask depth must start at the quoted ask")
        if self.index_record_id is not None and (
            type(self.index_record_id) is not str or not self.index_record_id
        ):
            raise ValueError("index record identity must be a nonempty string")

    @property
    def mid(self) -> Decimal:
        return (self.best_bid + self.best_ask) / Decimal("2")

    @property
    def age_seconds(self) -> Decimal:
        return Decimal(str((self.cutoff_utc - self.observed_at_utc).total_seconds()))


@dataclass(frozen=True, slots=True)
class _DetachedSnapshot:
    """One validated authority capture containing primitives only."""

    content: tuple[tuple[str, object], ...]

    def value(self, name: str) -> object:
        for field_name, value in self.content:
            if field_name == name:
                return value
        raise AttributeError(name)

    @property
    def digest(self) -> str:
        return _snapshot_digest(self.content)


def _detached_snapshot(value: object, expected_type: type[Any], label: str) -> _DetachedSnapshot:
    return _DetachedSnapshot(_require_minted_content(value, expected_type, label))


def _identity_from_canonical(value: object) -> CausalDataIdentity:
    if (
        type(value) is not tuple
        or len(value) != 3
        or value[0] != "dataclass"
        or value[1] != "CausalDataIdentity"
        or type(value[2]) is not tuple
    ):
        raise TypeError("canonical execution content lacks its exact causal identity")
    attributes = dict(value[2])
    return _detach_causal_identity(
        CausalDataIdentity(
            attributes["capture_session_id"],
            attributes["verified_source_identity"],
            attributes["prefix_sha256"],
            attributes["arrival_sequence"],
            attributes["observed_cutoff_utc"],
            attributes["cutoff_basis"],
        )
    )


def _enum_from_canonical(value: object, enum_type: type[StrEnum]) -> StrEnum:
    if (
        type(value) is not tuple
        or len(value) != 3
        or value[0] != "enum"
        or value[1] != enum_type.__qualname__
        or type(value[2]) is not str
    ):
        raise TypeError(f"canonical content lacks exact {enum_type.__name__}")
    return enum_type(value[2])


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
    index_record_id: str | None = None,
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
            "index_record_id": index_record_id,
        },
    )


def _validate_levels(levels: tuple[BookLevel, ...], side: OrderSide) -> None:
    previous: Decimal | None = None
    for level in levels:
        if type(level) is not BookLevel:
            raise ExecutionEconomicsError(
                ExecutionFailureCode.INVALID_QUOTE, "book levels require exact BookLevel values"
            )
        if type(level.price) is not Decimal or type(level.amount) is not Decimal:
            raise ExecutionEconomicsError(
                ExecutionFailureCode.INVALID_QUOTE, "book level values must be exact Decimals"
            )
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
    quotes, instruments, index_record = _select_option_quote_records(records, {instrument_id})
    return _mint_selected_option_quote(
        instrument_id,
        identity,
        quotes.get(instrument_id),
        instruments.get(instrument_id),
        index_record,
        max_age_seconds=max_age_seconds,
    )


@dataclass(frozen=True, slots=True)
class OptionQuoteResolution:
    """Per-instrument result from a shared causal quote scan."""

    quote: ExecutionQuote | None = None
    error: Exception | None = None

    def __post_init__(self) -> None:
        if (self.quote is None) == (self.error is None):
            raise ValueError("quote resolution requires exactly one of quote or error")


def _select_option_quote_records(
    records: Sequence[NormalizedMarketRecord], instrument_ids: set[str]
) -> tuple[
    dict[str, tuple[NormalizedMarketRecord, NormalizedOptionBook | NormalizedOptionTicker]],
    dict[str, NormalizedMarketRecord],
    NormalizedMarketRecord | None,
]:
    latest_quotes: dict[
        str, tuple[NormalizedMarketRecord, NormalizedOptionBook | NormalizedOptionTicker]
    ] = {}
    instrument_records: dict[str, NormalizedMarketRecord] = {}
    index_record: NormalizedMarketRecord | None = None
    for candidate in records:
        payload = candidate.payload
        instrument_id = candidate.instrument_id
        if instrument_id in instrument_ids and isinstance(
            payload, (NormalizedOptionBook, NormalizedOptionTicker)
        ):
            current = latest_quotes.get(instrument_id)
            if current is None or (candidate.raw_record_sequence, candidate.item_index) > (
                current[0].raw_record_sequence,
                current[0].item_index,
            ):
                latest_quotes[instrument_id] = (candidate, payload)
        if isinstance(payload, NormalizedInstrument) and payload.instrument_id in instrument_ids:
            current_instrument = instrument_records.get(payload.instrument_id)
            if (
                current_instrument is None
                or candidate.raw_record_sequence > current_instrument.raw_record_sequence
            ):
                instrument_records[payload.instrument_id] = candidate
        if (
            isinstance(payload, NormalizedIndexPrice)
            and payload.index_name == "btc_usdc"
            and (
                index_record is None
                or candidate.raw_record_sequence > index_record.raw_record_sequence
            )
        ):
            index_record = candidate
    return latest_quotes, instrument_records, index_record


def _mint_selected_option_quote(
    instrument_id: str,
    identity: CausalDataIdentity,
    latest_quote: tuple[NormalizedMarketRecord, NormalizedOptionBook | NormalizedOptionTicker]
    | None,
    instrument_record: NormalizedMarketRecord | None,
    index_record: NormalizedMarketRecord | None,
    *,
    max_age_seconds: int,
) -> ExecutionQuote:
    if latest_quote is None:
        raise ExecutionEconomicsError(
            ExecutionFailureCode.INVALID_QUOTE, "no option quote exists in the authorized prefix"
        )
    record, payload = latest_quote
    cutoff = identity.observed_cutoff_utc
    age = cutoff - record.available_to_strategy_time
    if age.total_seconds() < 0:
        raise ReplayCursorValidationError("quote record is later than the authorized cutoff")
    if age.total_seconds() > max_age_seconds:
        raise ExecutionEconomicsError(
            ExecutionFailureCode.STALE_QUOTE,
            f"latest option quote is stale by {age.total_seconds():.6f} seconds",
        )

    min_amount = (
        instrument_record.payload.min_trade_amount
        if instrument_record is not None
        and isinstance(instrument_record.payload, NormalizedInstrument)
        else None
    )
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


def resolve_option_quotes(
    replay: _VerifiedReplaySessionAPI,
    view: AuthoritativeCausalView,
    instrument_ids: Sequence[str],
    *,
    max_age_seconds: int = 60,
) -> dict[str, OptionQuoteResolution]:
    """Resolve many options from one prefix scan, retaining each local outcome."""

    if type(max_age_seconds) is not int or max_age_seconds < 0:
        raise ValueError("max_age_seconds must be a nonnegative integer")
    targets = tuple(instrument_ids)
    for instrument_id in targets:
        if not isinstance(instrument_id, str) or not instrument_id.startswith("BTC_USDC-"):
            raise ExecutionEconomicsError(
                ExecutionFailureCode.INVALID_QUOTE,
                "instrument is outside BTC USDC option scope",
            )
    if len(set(targets)) != len(targets):
        raise ValueError("option quote batch cannot contain duplicate instrument identifiers")
    validated, records = require_causal_view(replay, view)
    identity = causal_identity(validated)
    quotes, instruments, index_record = _select_option_quote_records(records, set(targets))
    outcomes: dict[str, OptionQuoteResolution] = {}
    for instrument_id in targets:
        try:
            quote = _mint_selected_option_quote(
                instrument_id,
                identity,
                quotes.get(instrument_id),
                instruments.get(instrument_id),
                index_record,
                max_age_seconds=max_age_seconds,
            )
        except Exception as exc:
            outcomes[instrument_id] = OptionQuoteResolution(error=exc)
        else:
            outcomes[instrument_id] = OptionQuoteResolution(quote=quote)
    return outcomes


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
    quote_content_sha256: str
    execution_mode: ExecutionMode
    index_price: Decimal | None
    index_record_id: str | None

    def __post_init__(self) -> None:
        _detach_causal_identity(self.data_identity)
        if type(self.side) is not OrderSide or type(self.state) is not FillState:
            raise ValueError("marketable fill requires exact side and state enums")
        if self.failure_code is not None and type(self.failure_code) is not ExecutionFailureCode:
            raise ValueError("marketable fill failure code must use its exact enum")
        if type(self.execution_mode) is not ExecutionMode:
            raise ValueError("marketable fill requires an exact execution mode")
        if type(self.quote_source_kind) is not str or self.quote_source_kind not in {
            "OPTION_BOOK",
            "OPTION_TICKER",
            "SYNTHETIC_SCENARIO",
        }:
            raise ValueError("marketable fill source kind is unsupported")
        if any(
            type(value) is not Decimal or not value.is_finite() or value < 0
            for value in (
                self.requested_quantity_btc,
                self.filled_quantity_btc,
                self.unfilled_quantity_btc,
                self.touch_price_usdc_per_btc,
                self.depth_consumed_btc,
            )
        ):
            raise ValueError("marketable fill quantities and touch must be finite Decimals")
        if (
            self.requested_quantity_btc <= 0
            or self.touch_price_usdc_per_btc <= 0
            or self.filled_quantity_btc + self.unfilled_quantity_btc != self.requested_quantity_btc
            or self.depth_consumed_btc != self.filled_quantity_btc
            or (self.vwap_usdc_per_btc is None) != (self.filled_quantity_btc == 0)
            or (
                self.vwap_usdc_per_btc is not None
                and (
                    type(self.vwap_usdc_per_btc) is not Decimal
                    or not self.vwap_usdc_per_btc.is_finite()
                    or self.vwap_usdc_per_btc <= 0
                )
            )
        ):
            raise ValueError("marketable fill quantities or VWAP are inconsistent")
        if (
            type(self.quote_record_id) is not str
            or not self.quote_record_id
            or type(self.quote_sequence) is not int
            or self.quote_sequence < 1
            or type(self.quote_content_sha256) is not str
            or len(self.quote_content_sha256) != 64
            or any(char not in "0123456789abcdef" for char in self.quote_content_sha256)
        ):
            raise ValueError("marketable fill quote identity is malformed")
        if self.index_price is not None and (
            type(self.index_price) is not Decimal
            or not self.index_price.is_finite()
            or self.index_price <= 0
        ):
            raise ValueError("marketable fill index price must be positive")
        if self.index_record_id is not None and (
            type(self.index_record_id) is not str or not self.index_record_id
        ):
            raise ValueError("marketable fill index record identity is malformed")

    @property
    def notional_usdc(self) -> Decimal:
        snapshot = _detached_snapshot(self, MarketableFill, "marketable fill")
        vwap = cast(Decimal | None, snapshot.value("vwap_usdc_per_btc"))
        filled = cast(Decimal, snapshot.value("filled_quantity_btc"))
        if vwap is None:
            return _ZERO
        return vwap * filled


def walk_marketable_order(
    quote: ExecutionQuote, side: OrderSide, quantity_btc: Decimal
) -> MarketableFill:
    """Walk only displayed quantity; never extrapolate beyond the recorded levels."""

    snapshot = _detached_snapshot(quote, ExecutionQuote, "execution quote")
    if not isinstance(side, OrderSide):
        raise ValueError("side must be an OrderSide")
    if not isinstance(quantity_btc, Decimal) or not quantity_btc.is_finite() or quantity_btc <= 0:
        raise ValueError("quantity_btc must be a finite positive Decimal")
    identity = _identity_from_canonical(snapshot.value("data_identity"))
    instrument_id = cast(str, snapshot.value("instrument_id"))
    source_record_id = cast(str, snapshot.value("source_record_id"))
    source_sequence = cast(int, snapshot.value("source_sequence"))
    source_kind = cast(str, snapshot.value("source_kind"))
    best_bid = cast(Decimal, snapshot.value("best_bid"))
    best_ask = cast(Decimal, snapshot.value("best_ask"))
    minimum = cast(Decimal | None, snapshot.value("min_trade_amount_btc"))
    index_price = cast(Decimal | None, snapshot.value("index_price"))
    index_record_id = cast(str | None, snapshot.value("index_record_id"))
    touch = best_ask if side is OrderSide.BUY else best_bid
    level_content = snapshot.value("ask_levels" if side is OrderSide.BUY else "bid_levels")
    if type(level_content) is not tuple:
        raise TypeError("validated quote snapshot has malformed depth")
    levels: tuple[tuple[Decimal, Decimal], ...] = tuple(
        _level_from_canonical(level) for level in level_content
    )
    if minimum is not None and quantity_btc < minimum:
        return _mint(
            MarketableFill,
            {
                "instrument_id": instrument_id,
                "side": side,
                "requested_quantity_btc": quantity_btc,
                "filled_quantity_btc": _ZERO,
                "unfilled_quantity_btc": quantity_btc,
                "vwap_usdc_per_btc": None,
                "touch_price_usdc_per_btc": touch,
                "depth_consumed_btc": _ZERO,
                "state": FillState.NO_FILL,
                "failure_code": ExecutionFailureCode.BELOW_MINIMUM_ORDER,
                "data_identity": identity,
                "quote_record_id": source_record_id,
                "quote_sequence": source_sequence,
                "quote_source_kind": source_kind,
                "quote_content_sha256": snapshot.digest,
                "execution_mode": ExecutionMode.MARKETABLE_VISIBLE_DEPTH,
                "index_price": index_price,
                "index_record_id": index_record_id,
            },
        )
    remaining = quantity_btc
    filled = _ZERO
    notional = _ZERO
    for price, visible_amount in levels:
        amount = min(visible_amount, remaining)
        if amount <= 0:
            continue
        filled += amount
        remaining -= amount
        notional += amount * price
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
            "instrument_id": instrument_id,
            "side": side,
            "requested_quantity_btc": quantity_btc,
            "filled_quantity_btc": filled,
            "unfilled_quantity_btc": remaining,
            "vwap_usdc_per_btc": vwap,
            "touch_price_usdc_per_btc": touch,
            "depth_consumed_btc": filled,
            "state": state,
            "failure_code": failure,
            "data_identity": identity,
            "quote_record_id": source_record_id,
            "quote_sequence": source_sequence,
            "quote_source_kind": source_kind,
            "quote_content_sha256": snapshot.digest,
            "execution_mode": ExecutionMode.MARKETABLE_VISIBLE_DEPTH,
            "index_price": index_price,
            "index_record_id": index_record_id,
        },
    )


def _level_from_canonical(value: object) -> tuple[Decimal, Decimal]:
    if (
        type(value) is not tuple
        or len(value) != 3
        or value[0] != "model"
        or value[1] != "BookLevel"
        or type(value[2]) is not tuple
    ):
        raise TypeError("validated quote snapshot has malformed BookLevel content")
    values = dict(value[2])
    price = values.get("price")
    amount = values.get("amount")
    if type(price) is not Decimal or type(amount) is not Decimal:
        raise TypeError("validated BookLevel content must contain exact Decimals")
    return price, amount


def spread_cost_component(quote: ExecutionQuote, fill: MarketableFill) -> CostComponent:
    quote_snapshot = _detached_snapshot(quote, ExecutionQuote, "execution quote")
    fill_snapshot = _detached_snapshot(fill, MarketableFill, "marketable fill")
    if quote_snapshot.digest != fill_snapshot.value("quote_content_sha256") or quote_snapshot.value(
        "source_record_id"
    ) != fill_snapshot.value("quote_record_id"):
        raise ValueError("spread quote and fill identities do not match")
    fill_digest = fill_snapshot.digest
    quantity = cast(Decimal, fill_snapshot.value("filled_quantity_btc"))
    source_kind = cast(str, fill_snapshot.value("quote_source_kind"))
    state = _quote_derived_state(source_kind)
    if quantity == 0:
        return CostComponent(
            _ZERO,
            "NO_EXECUTED_QUANTITY",
            cast(str, quote_snapshot.value("source_record_id")),
            CostState.NOT_APPLICABLE,
            accounting_role=CostAccountingRole.EMBEDDED_IN_EXECUTION_CASHFLOW,
            fill_identity_sha256=fill_digest,
        )
    bid = cast(Decimal, quote_snapshot.value("best_bid"))
    ask = cast(Decimal, quote_snapshot.value("best_ask"))
    side = cast(OrderSide, _enum_from_canonical(fill_snapshot.value("side"), OrderSide))
    mid = (bid + ask) / Decimal("2")
    half_spread = ask - mid if side is OrderSide.BUY else mid - bid
    amount = half_spread * quantity
    return CostComponent(
        amount,
        "EXECUTABLE_TOUCH_VS_MID",
        cast(str, quote_snapshot.value("source_record_id")),
        state,
        ("mid is a benchmark only and is never treated as an execution price",),
        accounting_role=CostAccountingRole.EMBEDDED_IN_EXECUTION_CASHFLOW,
        fill_identity_sha256=fill_digest,
    )


def slippage_cost_component(fill: MarketableFill) -> CostComponent:
    fill_snapshot = _detached_snapshot(fill, MarketableFill, "marketable fill")
    fill_digest = fill_snapshot.digest
    quantity = cast(Decimal, fill_snapshot.value("filled_quantity_btc"))
    source_kind = cast(str, fill_snapshot.value("quote_source_kind"))
    if quantity == 0 or fill_snapshot.value("vwap_usdc_per_btc") is None:
        return CostComponent(
            _ZERO,
            "NO_EXECUTED_QUANTITY",
            cast(str, fill_snapshot.value("quote_record_id")),
            CostState.NOT_APPLICABLE,
            accounting_role=CostAccountingRole.EMBEDDED_IN_EXECUTION_CASHFLOW,
            fill_identity_sha256=fill_digest,
        )
    vwap = cast(Decimal, fill_snapshot.value("vwap_usdc_per_btc"))
    touch = cast(Decimal, fill_snapshot.value("touch_price_usdc_per_btc"))
    side = cast(OrderSide, _enum_from_canonical(fill_snapshot.value("side"), OrderSide))
    adverse_move = vwap - touch if side is OrderSide.BUY else touch - vwap
    return CostComponent(
        adverse_move * quantity,
        "VISIBLE_BOOK_WALK_FROM_TOUCH",
        cast(str, fill_snapshot.value("quote_record_id")),
        _quote_derived_state(source_kind),
        ("only the displayed captured depth is included",),
        accounting_role=CostAccountingRole.EMBEDDED_IN_EXECUTION_CASHFLOW,
        fill_identity_sha256=fill_digest,
    )


def _quote_derived_state(source_kind: str) -> CostState:
    return (
        CostState.SYNTHETIC_SCENARIO
        if source_kind == "SYNTHETIC_SCENARIO"
        else CostState.REPLAY_OBSERVED_SIMULATION
    )


def _canonical_deribit_fee_truth_path() -> Path:
    return Path(__file__).resolve().parents[3] / "configs/market_truth/deribit_btc_usdc.yaml"


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class FeeSchedule(_MintedImmutable):
    schedule_id: str
    version: str
    maker_rate: Decimal
    taker_rate: Decimal
    option_premium_cap_fraction: Decimal
    delivery_rate: Decimal
    delivery_cap_fraction: Decimal
    state: CostState
    fact_ids: tuple[str, ...]
    daily_delivery_fee_resolved: bool
    daily_delivery_research_authority_from_utc: datetime | None
    effective_from_utc: datetime | None
    effective_to_utc: datetime | None
    retrieved_at_utc: datetime
    effectivity_state: Literal["VERIFIED_EXACT", "UNVERIFIED"]

    def __post_init__(self) -> None:
        if (
            type(self.schedule_id) is not str
            or not self.schedule_id
            or type(self.version) is not str
            or not self.version
            or type(self.fact_ids) is not tuple
            or not self.fact_ids
            or any(type(item) is not str or not item for item in self.fact_ids)
        ):
            raise ValueError("fee schedule requires an ID, version, and source fact IDs")
        rates = (
            self.maker_rate,
            self.taker_rate,
            self.option_premium_cap_fraction,
            self.delivery_rate,
            self.delivery_cap_fraction,
        )
        if any(type(item) is not Decimal or not item.is_finite() or item < 0 for item in rates):
            raise ValueError("fee schedule values must be finite and nonnegative")
        if type(self.state) is not CostState or self.state not in {
            CostState.PUBLIC_SCENARIO,
            CostState.SYNTHETIC_SCENARIO,
        }:
            raise ValueError("fee schedule must be explicitly public or synthetic scenario data")
        if type(self.daily_delivery_fee_resolved) is not bool:
            raise ValueError("daily delivery fee resolution must use an exact bool")
        if self.daily_delivery_research_authority_from_utc is not None:
            _require_utc(
                self.daily_delivery_research_authority_from_utc,
                "daily delivery research authority timestamp",
            )
        if self.daily_delivery_fee_resolved != (
            self.daily_delivery_research_authority_from_utc is not None
        ):
            raise ValueError(
                "resolved daily delivery applicability requires its separate research boundary"
            )
        if self.effective_from_utc is not None:
            _require_utc(self.effective_from_utc, "fee effective_from_utc")
        if self.effective_to_utc is not None:
            _require_utc(self.effective_to_utc, "fee effective_to_utc")
        _require_utc(self.retrieved_at_utc, "fee retrieved_at_utc")
        if (
            self.effective_from_utc is not None
            and self.effective_to_utc is not None
            and self.effective_from_utc > self.effective_to_utc
        ):
            raise ValueError("fee schedule effective interval is reversed")
        if type(self.effectivity_state) is not str or self.effectivity_state not in {
            "VERIFIED_EXACT",
            "UNVERIFIED",
        }:
            raise ValueError("fee schedule effectivity state is unsupported")
        if self.effectivity_state == "VERIFIED_EXACT" and self.effective_from_utc is None:
            raise ValueError("exact fee applicability requires an effective start")


def public_standard_option_fee_schedule(pack: TruthPack) -> FeeSchedule:
    """Load the versioned published Standard rules without asserting owner tier."""

    if type(pack) is not TruthPack:
        raise TypeError("fee schedule requires an exact validated TruthPack")
    canonical_pack = load_truth_pack(_canonical_deribit_fee_truth_path())
    if pack != canonical_pack:
        raise ValueError("fee schedule requires the canonical repository Deribit truth pack")
    pack = canonical_pack
    trade = fact_by_id(pack, "fee.standard_option")
    cap = fact_by_id(pack, "fee.option_cap")
    delivery = fact_by_id(pack, "fee.usdc_linear_delivery")
    daily_delivery = fact_by_id(pack, "fee.daily_option_delivery_current")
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
        or daily_delivery.account_scope != "venue_general"
        or daily_delivery.verification_state != "DOCUMENTED_CURRENT"
        or not isinstance(daily_delivery.value, dict)
    ):
        raise ValueError("truth pack lacks the documented public option fee facts")
    delivery_rate = delivery.value.get("rate")
    delivery_cap = delivery.value.get("cap")
    daily_delivery_status = daily_delivery.value.get("status")
    daily_delivery_authority_value = daily_delivery.value.get(
        "valid_for_research_decisions_on_or_after_utc"
    )
    maker_bps = trade.value.get("maker")
    taker_bps = trade.value.get("taker")
    if not all(
        isinstance(value, (int, float)) and not isinstance(value, bool)
        for value in (maker_bps, taker_bps, delivery_rate, delivery_cap)
    ):
        raise ValueError("public option fee facts have an unexpected shape")
    if (
        daily_delivery_status != "CURRENT_BTC_USDC_DAILY_DELIVERY_FEE_APPLIES"
        or daily_delivery.value.get("applies_to") != "ITM_option_legs_only"
        or type(daily_delivery_authority_value) is not str
    ):
        raise ValueError("truth pack lacks the prospective daily delivery applicability rule")
    daily_delivery_authority_from = datetime.fromisoformat(
        daily_delivery_authority_value.replace("Z", "+00:00")
    )
    _require_utc(daily_delivery_authority_from, "daily delivery research authority timestamp")
    facts = (trade, cap, delivery, daily_delivery)
    exact_effectivity = all(
        item.effective_precision == "exact" and item.effective_from_utc is not None
        for item in facts
    )
    starts = [item.effective_from_utc for item in facts if item.effective_from_utc is not None]
    ends = [item.effective_to_utc for item in facts if item.effective_to_utc is not None]
    effective_from = max(starts) if exact_effectivity else None
    effective_to = min(ends) if exact_effectivity and len(ends) == len(facts) else None
    if effective_from is not None and effective_to is not None and effective_from > effective_to:
        raise ValueError("public fee facts have no shared effective interval")
    return _mint(
        FeeSchedule,
        {
            "schedule_id": "DERIBIT_PUBLIC_STANDARD_OPTION_SCENARIO",
            "version": pack.truth_pack_version,
            "maker_rate": Decimal(str(maker_bps)) / Decimal("10000"),
            "taker_rate": Decimal(str(taker_bps)) / Decimal("10000"),
            "option_premium_cap_fraction": Decimal(str(cap.value)),
            "delivery_rate": Decimal(str(delivery_rate)),
            "delivery_cap_fraction": Decimal(str(delivery_cap)),
            "state": CostState.PUBLIC_SCENARIO,
            "fact_ids": (trade.fact_id, cap.fact_id, delivery.fact_id, daily_delivery.fact_id),
            "daily_delivery_fee_resolved": True,
            "daily_delivery_research_authority_from_utc": daily_delivery_authority_from,
            "effective_from_utc": effective_from,
            "effective_to_utc": effective_to,
            "retrieved_at_utc": max(item.retrieved_at_utc for item in facts),
            "effectivity_state": "VERIFIED_EXACT" if exact_effectivity else "UNVERIFIED",
        },
    )


def load_public_standard_option_fee_schedule(path: Path) -> FeeSchedule:
    canonical_path = _canonical_deribit_fee_truth_path()
    if type(path) is not type(canonical_path) or path.resolve() != canonical_path:
        raise ValueError("fee schedule loader accepts only the canonical repository truth path")
    return public_standard_option_fee_schedule(load_truth_pack(canonical_path))


@dataclass(frozen=True, slots=True)
class FeeExecutionBinding:
    fill_identity_sha256: str
    quote_content_sha256: str
    instrument_id: str
    side: OrderSide
    role: LiquidityRole
    quantity_btc: Decimal
    execution_price: Decimal
    index_price: Decimal | None
    index_record_id: str | None
    combo_context: bool
    as_of_utc: datetime
    schedule_id: str | None
    schedule_version: str | None
    schedule_effectivity_state: str

    def __post_init__(self) -> None:
        if (
            type(self.fill_identity_sha256) is not str
            or len(self.fill_identity_sha256) != 64
            or any(char not in "0123456789abcdef" for char in self.fill_identity_sha256)
            or type(self.quote_content_sha256) is not str
            or len(self.quote_content_sha256) != 64
            or any(char not in "0123456789abcdef" for char in self.quote_content_sha256)
            or type(self.instrument_id) is not str
            or not self.instrument_id
            or type(self.side) is not OrderSide
            or type(self.role) is not LiquidityRole
            or type(self.quantity_btc) is not Decimal
            or not self.quantity_btc.is_finite()
            or self.quantity_btc < 0
            or type(self.execution_price) is not Decimal
            or not self.execution_price.is_finite()
            or self.execution_price <= 0
            or type(self.combo_context) is not bool
            or type(self.schedule_effectivity_state) is not str
        ):
            raise ValueError("fee execution binding contains invalid canonical values")
        if self.index_price is not None and (
            type(self.index_price) is not Decimal
            or not self.index_price.is_finite()
            or self.index_price <= 0
        ):
            raise ValueError("fee binding index price must be positive")
        if self.index_record_id is not None and (
            type(self.index_record_id) is not str or not self.index_record_id
        ):
            raise ValueError("fee binding index record ID is malformed")
        _require_utc(self.as_of_utc, "fee binding as_of_utc")


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class FeeAssessment(_MintedImmutable):
    scenario_component: CostComponent
    account_effective_component: CostComponent
    schedule_version: str | None
    as_of_utc: datetime
    account_tier_state: Literal["ACCOUNT_SPECIFIC_UNVERIFIED"]
    scenario_amount_usdc: Decimal | None
    schedule_id: str | None
    effectivity_state: Literal["VERIFIED_EXACT", "UNVERIFIED", "NO_SCHEDULE"]
    binding: FeeExecutionBinding | None

    def __post_init__(self) -> None:
        if (
            type(self.scenario_component) is not CostComponent
            or type(self.account_effective_component) is not CostComponent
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
        if self.scenario_amount_usdc is not None and (
            type(self.scenario_amount_usdc) is not Decimal
            or not self.scenario_amount_usdc.is_finite()
            or self.scenario_amount_usdc < 0
        ):
            raise ValueError("unapplied fee scenario amount must be finite and nonnegative")
        if self.binding is not None and type(self.binding) is not FeeExecutionBinding:
            raise ValueError("fee assessment binding must have its exact runtime type")
        if type(self.effectivity_state) is not str or self.effectivity_state not in {
            "VERIFIED_EXACT",
            "UNVERIFIED",
            "NO_SCHEDULE",
        }:
            raise ValueError("fee assessment effectivity state is unsupported")
        if self.schedule_version is not None and type(self.schedule_version) is not str:
            raise ValueError("fee schedule version must be a string")
        if self.schedule_id is not None and type(self.schedule_id) is not str:
            raise ValueError("fee schedule ID must be a string")


def _require_utc(value: datetime, name: str) -> None:
    if type(value) is not datetime:
        raise ValueError(f"{name} must be a datetime")
    offset = value.utcoffset()
    if value.tzinfo is None or offset is None or offset != UTC.utcoffset(value):
        raise ValueError(f"{name} must be timezone-aware UTC")


def _make_fee_assessment(
    *,
    scenario_component: CostComponent,
    account_component: CostComponent,
    schedule: FeeSchedule | None,
    as_of_utc: datetime,
    scenario_amount_usdc: Decimal | None = None,
    effectivity_state: Literal["VERIFIED_EXACT", "UNVERIFIED", "NO_SCHEDULE"] = "NO_SCHEDULE",
    binding: FeeExecutionBinding | None = None,
) -> FeeAssessment:
    if binding is not None:
        scenario_component = _bind_component_to_fill(
            scenario_component, binding.fill_identity_sha256
        )
    return _mint(
        FeeAssessment,
        {
            "scenario_component": scenario_component,
            "account_effective_component": account_component,
            "schedule_version": schedule.version if schedule is not None else None,
            "as_of_utc": as_of_utc,
            "account_tier_state": "ACCOUNT_SPECIFIC_UNVERIFIED",
            "scenario_amount_usdc": scenario_amount_usdc,
            "schedule_id": schedule.schedule_id if schedule is not None else None,
            "effectivity_state": effectivity_state,
            "binding": binding,
        },
    )


def _bind_component_to_fill(component: CostComponent, fill_digest: str) -> CostComponent:
    if type(component) is not CostComponent:
        raise TypeError("fill binding requires an exact CostComponent")
    if component.fill_identity_sha256 not in {None, fill_digest}:
        raise ValueError("cost component is already bound to a different fill")
    if component.fill_identity_sha256 == fill_digest:
        return _clone_cost_component(component)
    return CostComponent(
        component.amount_usdc,
        component.method,
        component.provenance,
        component.state,
        component.assumptions,
        component.failure_code,
        component.currency,
        component.accounting_role,
        fill_digest,
        component.component_kind,
    )


def _fee_schedule_effective_at(schedule: FeeSchedule, as_of_utc: datetime) -> bool:
    _require_minted(schedule, FeeSchedule, "fee schedule")
    return (
        schedule.effectivity_state == "VERIFIED_EXACT"
        and schedule.effective_from_utc is not None
        and as_of_utc >= schedule.effective_from_utc
        and (schedule.effective_to_utc is None or as_of_utc <= schedule.effective_to_utc)
    )


def _fee_execution_binding(
    fill: MarketableFill | None,
    *,
    instrument_id: str | None,
    side: OrderSide,
    role: LiquidityRole,
    quantity_btc: Decimal,
    execution_price: Decimal,
    underlying_index_price: Decimal | None,
    index_record_id: str | None,
    combo_context: bool,
    as_of_utc: datetime,
    schedule: FeeSchedule | None,
    effectivity_state: str,
) -> FeeExecutionBinding | None:
    if fill is None:
        return None
    snapshot = _detached_snapshot(fill, MarketableFill, "marketable fill")
    actual_side = cast(OrderSide, _enum_from_canonical(snapshot.value("side"), OrderSide))
    actual_quantity = cast(Decimal, snapshot.value("filled_quantity_btc"))
    actual_price = snapshot.value("vwap_usdc_per_btc")
    if actual_price is None:
        actual_price = cast(Decimal, snapshot.value("touch_price_usdc_per_btc"))
    actual_index = cast(Decimal | None, snapshot.value("index_price"))
    actual_index_record = cast(str | None, snapshot.value("index_record_id"))
    actual_instrument = cast(str, snapshot.value("instrument_id"))
    identity = _identity_from_canonical(snapshot.value("data_identity"))
    mode = cast(
        ExecutionMode, _enum_from_canonical(snapshot.value("execution_mode"), ExecutionMode)
    )
    if (
        instrument_id is not None
        and instrument_id != actual_instrument
        or side is not actual_side
        or quantity_btc != actual_quantity
        or execution_price != actual_price
        or underlying_index_price != actual_index
        or (index_record_id is not None and index_record_id != actual_index_record)
        or as_of_utc != identity.observed_cutoff_utc
        or (mode is ExecutionMode.MARKETABLE_VISIBLE_DEPTH and role is not LiquidityRole.TAKER)
        or combo_context
    ):
        raise ValueError("fee inputs do not match the exact marketable fill context")
    return FeeExecutionBinding(
        snapshot.digest,
        cast(str, snapshot.value("quote_content_sha256")),
        actual_instrument,
        actual_side,
        role,
        actual_quantity,
        cast(Decimal, actual_price),
        actual_index,
        actual_index_record,
        combo_context,
        as_of_utc,
        schedule.schedule_id if schedule is not None else None,
        schedule.version if schedule is not None else None,
        effectivity_state,
    )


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
    fill: MarketableFill | None = None,
    instrument_id: str | None = None,
    index_record_id: str | None = None,
) -> FeeAssessment:
    _require_utc(as_of_utc, "as_of_utc")
    if type(combo_context) is not bool:
        raise ValueError("combo_context must be an exact bool")
    account_unknown = unknown_cost(
        "OWNER_EFFECTIVE_FEE_TIER_UNVERIFIED",
        ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED,
        provenance="VERSIONED_TRUTH_PACK",
    )
    if type(side) is not OrderSide or type(role) is not LiquidityRole:
        raise ValueError("fee side and liquidity role must be explicit enums")
    if type(quantity_btc) is not Decimal or not quantity_btc.is_finite() or quantity_btc < 0:
        raise ValueError("fee quantity must be a finite nonnegative Decimal")
    if (
        type(execution_price) is not Decimal
        or not execution_price.is_finite()
        or execution_price <= 0
    ):
        raise ValueError("fee execution price must be a finite positive Decimal")
    if fill is None and quantity_btc == 0:
        raise ValueError("unbound fee quantity must be positive")
    if schedule is not None:
        _require_minted(schedule, FeeSchedule, "fee schedule")
    if underlying_index_price is not None and (
        type(underlying_index_price) is not Decimal
        or not underlying_index_price.is_finite()
        or underlying_index_price <= 0
    ):
        raise ValueError("underlying index price must be a finite positive Decimal")
    if index_record_id is not None and (type(index_record_id) is not str or not index_record_id):
        raise ValueError("index record identity must be a nonempty string")

    if schedule is None:
        effectivity: Literal["VERIFIED_EXACT", "UNVERIFIED", "NO_SCHEDULE"] = "NO_SCHEDULE"
    else:
        effectivity = (
            "VERIFIED_EXACT" if _fee_schedule_effective_at(schedule, as_of_utc) else "UNVERIFIED"
        )
    binding = _fee_execution_binding(
        fill,
        instrument_id=instrument_id,
        side=side,
        role=role,
        quantity_btc=quantity_btc,
        execution_price=execution_price,
        underlying_index_price=underlying_index_price,
        index_record_id=index_record_id,
        combo_context=combo_context,
        as_of_utc=as_of_utc,
        schedule=schedule,
        effectivity_state=effectivity,
    )

    if combo_context:
        return _make_fee_assessment(
            scenario_component=unknown_cost(
                "COMBO_FEE_RULE_UNAVAILABLE", ExecutionFailureCode.COMBO_DATA_UNAVAILABLE
            ),
            account_component=unknown_cost(
                "OWNER_COMBO_FEE_UNVERIFIED", ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED
            ),
            schedule=schedule,
            as_of_utc=as_of_utc,
            effectivity_state=effectivity,
            binding=binding,
        )
    if schedule is None:
        return _make_fee_assessment(
            scenario_component=unknown_cost(
                "NO_EXPLICIT_FEE_SCHEDULE", ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED
            ),
            account_component=account_unknown,
            schedule=None,
            as_of_utc=as_of_utc,
            effectivity_state="NO_SCHEDULE",
            binding=binding,
        )
    if underlying_index_price is None:
        return _make_fee_assessment(
            scenario_component=unknown_cost(
                "MISSING_UNDERLYING_INDEX", ExecutionFailureCode.INVALID_QUOTE
            ),
            account_component=account_unknown,
            schedule=schedule,
            as_of_utc=as_of_utc,
            effectivity_state=effectivity,
            binding=binding,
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
        f"schedule_id={schedule.schedule_id}; schedule_version={schedule.version}",
        f"schedule_effectivity={effectivity}",
        f"instrument_id={binding.instrument_id if binding else instrument_id or 'UNBOUND'}",
        f"index_price={underlying_index_price}; index_record_id={index_record_id or 'UNAVAILABLE'}",
        f"fill_identity_sha256={binding.fill_identity_sha256 if binding else 'UNBOUND'}",
    )
    provenance = f"{schedule.schedule_id}@{schedule.version};effectivity={effectivity}"
    if effectivity != "VERIFIED_EXACT":
        scenario_component = unknown_cost(
            "FEE_SCHEDULE_EFFECTIVITY_UNVERIFIED",
            ExecutionFailureCode.FEE_SCHEDULE_EFFECTIVITY_UNVERIFIED,
            provenance=provenance,
            assumptions=assumptions,
        )
    else:
        scenario_component = CostComponent(
            amount,
            "MIN(UNDERLYING_INDEX*QTY*RATE, OPTION_PREMIUM*CAP)",
            provenance,
            schedule.state,
            assumptions,
            fill_identity_sha256=binding.fill_identity_sha256 if binding else None,
        )
    return _make_fee_assessment(
        scenario_component=scenario_component,
        account_component=account_unknown,
        schedule=schedule,
        as_of_utc=as_of_utc,
        scenario_amount_usdc=amount,
        effectivity_state=effectivity,
        binding=binding,
    )


def estimate_option_delivery_fee(
    schedule: FeeSchedule | None,
    *,
    as_of_utc: datetime,
    expiry_utc: datetime | None = None,
    quantity_btc: Decimal,
    option_price_at_delivery: Decimal,
    underlying_index_price: Decimal,
    is_daily_expiry: bool,
) -> FeeAssessment:
    """Assess a public fee scenario; daily rule use is bounded by research time and expiry.

    For daily BTC-USDC options, ``as_of_utc`` is the research decision time and
    ``expiry_utc`` is the event time. Both must satisfy the versioned prospective
    evidence boundary; neither is the exchange's unknown economic effective date.
    """
    _require_utc(as_of_utc, "as_of_utc")
    if expiry_utc is not None:
        _require_utc(expiry_utc, "expiry_utc")
    if type(is_daily_expiry) is not bool:
        raise ValueError("is_daily_expiry must be an exact bool")
    account_unknown = unknown_cost(
        "OWNER_EFFECTIVE_SETTLEMENT_FEE_UNVERIFIED",
        ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED,
        provenance="VERSIONED_TRUTH_PACK",
    )
    if schedule is None:
        return _make_fee_assessment(
            scenario_component=unknown_cost(
                "NO_EXPLICIT_DELIVERY_FEE_SCHEDULE",
                ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED,
            ),
            account_component=account_unknown,
            schedule=None,
            as_of_utc=as_of_utc,
        )
    _require_minted(schedule, FeeSchedule, "fee schedule")
    if is_daily_expiry and (
        not schedule.daily_delivery_fee_resolved
        or schedule.daily_delivery_research_authority_from_utc is None
        or as_of_utc < schedule.daily_delivery_research_authority_from_utc
        or expiry_utc is None
        or expiry_utc <= schedule.daily_delivery_research_authority_from_utc
    ):
        return _make_fee_assessment(
            scenario_component=unknown_cost(
                "DAILY_USDC_DELIVERY_FEE_SCOPE_UNRESOLVED",
                ExecutionFailureCode.DAILY_DELIVERY_FEE_UNRESOLVED,
                provenance=schedule.schedule_id,
            ),
            account_component=account_unknown,
            schedule=schedule,
            as_of_utc=as_of_utc,
            effectivity_state=(
                "VERIFIED_EXACT"
                if _fee_schedule_effective_at(schedule, as_of_utc)
                else "UNVERIFIED"
            ),
        )
    if (
        type(quantity_btc) is not Decimal
        or not quantity_btc.is_finite()
        or quantity_btc <= 0
        or type(option_price_at_delivery) is not Decimal
        or not option_price_at_delivery.is_finite()
        or option_price_at_delivery < 0
        or type(underlying_index_price) is not Decimal
        or not underlying_index_price.is_finite()
        or underlying_index_price <= 0
    ):
        raise ValueError("delivery quantity/index must be positive and option value nonnegative")
    amount = min(
        underlying_index_price * quantity_btc * schedule.delivery_rate,
        option_price_at_delivery * quantity_btc * schedule.delivery_cap_fraction,
    )
    effectivity: Literal["VERIFIED_EXACT", "UNVERIFIED"] = (
        "VERIFIED_EXACT" if _fee_schedule_effective_at(schedule, as_of_utc) else "UNVERIFIED"
    )
    component = (
        CostComponent(
            amount,
            "MIN(UNDERLYING_INDEX*QTY*DELIVERY_RATE, SETTLEMENT_VALUE*CAP)",
            f"{schedule.schedule_id}@{schedule.version};effectivity={effectivity}",
            schedule.state,
            ("scenario fee only; owner account tier remains unverified",),
        )
        if effectivity == "VERIFIED_EXACT"
        else unknown_cost(
            "FEE_SCHEDULE_EFFECTIVITY_UNVERIFIED",
            ExecutionFailureCode.FEE_SCHEDULE_EFFECTIVITY_UNVERIFIED,
            provenance=f"{schedule.schedule_id}@{schedule.version};effectivity={effectivity}",
        )
    )
    return _make_fee_assessment(
        scenario_component=component,
        account_component=account_unknown,
        schedule=schedule,
        as_of_utc=as_of_utc,
        scenario_amount_usdc=amount,
        effectivity_state=effectivity,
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
    execution_mode: ExecutionMode
    evidence_source: CostEvidenceSource
    evidence_scope: Literal["REPLAY_OBSERVED", "EXPLICIT_SCENARIO", "MIXED"]
    evidence_state: CostState
    fill_identity_digests: tuple[str, ...]
    fill_states: tuple[FillState, ...]
    execution_context: CostExecutionContext
    policy_version: str
    component_policy: tuple[tuple[str, str, str, str, str], ...]

    def __post_init__(self) -> None:
        if type(self.data_identity) is not CausalDataIdentity:
            raise ValueError("cost breakdown requires an exact causal identity")
        if any(type(getattr(self, name)) is not CostComponent for name in _COST_COMPONENT_NAMES):
            raise ValueError("cost breakdown requires named CostComponent values")
        if type(self.execution_mode) is not ExecutionMode:
            raise ValueError("cost breakdown execution mode must use the closed enum")
        if type(self.evidence_source) is not CostEvidenceSource:
            raise ValueError("cost breakdown evidence source must use its exact enum")
        if type(self.evidence_state) is not CostState:
            raise ValueError("cost breakdown evidence state must use its exact enum")
        if type(self.fill_identity_digests) is not tuple or any(
            type(item) is not str or len(item) != 64 for item in self.fill_identity_digests
        ):
            raise ValueError("cost breakdown fill identities must be canonical digests")
        if type(self.fill_states) is not tuple or any(
            type(item) is not FillState for item in self.fill_states
        ):
            raise ValueError("cost breakdown fill states must be exact fill states")
        if len(self.fill_states) != len(self.fill_identity_digests):
            raise ValueError("cost breakdown fill states and identities must have equal length")
        if type(self.execution_context) is not CostExecutionContext:
            raise ValueError("cost breakdown requires an exact typed execution context")
        if self.policy_version != EXECUTION_COST_POLICY_VERSION:
            raise ValueError("cost breakdown uses an unsupported execution-cost policy version")
        if type(self.component_policy) is not tuple:
            raise ValueError("cost breakdown policy resolution must be immutable")

    def named_components(self) -> tuple[tuple[str, CostComponent], ...]:
        snapshot = _detached_snapshot(self, CostBreakdown, "cost breakdown")
        _validate_cost_policy_snapshot(snapshot)
        return tuple(
            (name, _cost_component_from_canonical(snapshot.value(name)))
            for name in _COST_COMPONENT_NAMES
        )

    @property
    def missing_components(self) -> tuple[str, ...]:
        snapshot = _detached_snapshot(self, CostBreakdown, "cost breakdown")
        _validate_cost_policy_snapshot(snapshot)
        policy_rows = cast(
            tuple[tuple[str, str, str, str, str], ...],
            snapshot.value("component_policy"),
        )
        policies = {row[0]: row for row in policy_rows}
        return tuple(
            name
            for name in _COST_COMPONENT_NAMES
            if (
                policies[name][2]
                in {
                    CostApplicability.APPLICABLE_REQUIRED.value,
                    CostApplicability.EMBEDDED_APPLICABLE.value,
                    CostApplicability.APPLICABILITY_UNKNOWN.value,
                }
                and _cost_component_from_canonical(snapshot.value(name)).amount_usdc is None
            )
            or policies[name][2] == CostApplicability.APPLICABILITY_UNKNOWN.value
        )

    @property
    def total_usdc(self) -> Decimal | None:
        snapshot = _detached_snapshot(self, CostBreakdown, "cost breakdown")
        _validate_cost_policy_snapshot(snapshot)
        if self.missing_components:
            return None
        policy_rows = cast(
            tuple[tuple[str, str, str, str, str], ...],
            snapshot.value("component_policy"),
        )
        additive_names = {
            row[0]
            for row in policy_rows
            if row[3] == CostAccountingRole.ADDITIVE_TO_EXECUTABLE_EDGE.value
        }
        return sum(
            (
                item.amount_usdc
                for name, item in self.named_components()
                if item.amount_usdc is not None and name in additive_names
            ),
            _ZERO,
        )


def _cost_component_from_canonical(value: object) -> CostComponent:
    if (
        type(value) is not tuple
        or len(value) != 3
        or value[0] != "dataclass"
        or value[1] != "CostComponent"
        or type(value[2]) is not tuple
    ):
        raise TypeError("canonical cost vector has malformed component content")
    values = dict(value[2])
    state = _enum_from_canonical(values["state"], CostState)
    failure = values["failure_code"]
    failure_code = None if failure is None else _enum_from_canonical(failure, ExecutionFailureCode)
    role_value = values["accounting_role"]
    role = None if role_value is None else _enum_from_canonical(role_value, CostAccountingRole)
    kind_value = values["component_kind"]
    kind = None if kind_value is None else _enum_from_canonical(kind_value, CostComponentKind)
    assumptions = values["assumptions"]
    if type(assumptions) is not tuple or any(type(item) is not str for item in assumptions):
        raise TypeError("canonical cost assumptions must be immutable strings")
    return CostComponent(
        cast(Decimal | None, values["amount_usdc"]),
        cast(str, values["method"]),
        cast(str, values["provenance"]),
        cast(CostState, state),
        assumptions,
        cast(ExecutionFailureCode | None, failure_code),
        cast(str, values["currency"]),
        cast(CostAccountingRole | None, role),
        cast(str | None, values["fill_identity_sha256"]),
        cast(CostComponentKind | None, kind),
    )


def _validate_cost_policy_snapshot(snapshot: _DetachedSnapshot) -> None:
    execution_mode = cast(
        ExecutionMode, _enum_from_canonical(snapshot.value("execution_mode"), ExecutionMode)
    )
    context_value = snapshot.value("execution_context")
    if (
        type(context_value) is not tuple
        or len(context_value) != 3
        or context_value[0] != "dataclass"
        or context_value[1] != "CostExecutionContext"
        or type(context_value[2]) is not tuple
    ):
        raise TypeError("cost vector contains malformed typed execution context")
    context_fields = dict(context_value[2])
    context = CostExecutionContext(
        accounting_basis=cast(
            CostAccountingBasis,
            _enum_from_canonical(context_fields["accounting_basis"], CostAccountingBasis),
        ),
        has_hedge_action=cast(bool, context_fields["has_hedge_action"]),
        hedge_instrument=cast(
            CostHedgeInstrument | None,
            None
            if context_fields["hedge_instrument"] is None
            else _enum_from_canonical(context_fields["hedge_instrument"], CostHedgeInstrument),
        ),
    )
    fill_states_value = snapshot.value("fill_states")
    if type(fill_states_value) is not tuple:
        raise TypeError("cost vector contains malformed fill-state binding")
    fill_states = tuple(
        cast(FillState, _enum_from_canonical(item, FillState)) for item in fill_states_value
    )
    if snapshot.value("policy_version") != EXECUTION_COST_POLICY_VERSION:
        raise ValueError("cost vector policy version is not supported")
    expected_policy = _policy_rows(execution_mode, context, fill_states)
    if snapshot.value("component_policy") != expected_policy:
        raise ValueError("cost vector canonical policy stamp does not match its context")
    rows = {row[0]: row for row in expected_policy}
    for name in _COST_COMPONENT_NAMES:
        component = _cost_component_from_canonical(snapshot.value(name))
        _, kind_value, applicability_value, role_value, rule = rows[name]
        if component.component_kind is not CostComponentKind(kind_value):
            raise ValueError(f"{name} component kind differs from canonical policy")
        if component.accounting_role is not CostAccountingRole(role_value):
            raise ValueError(f"{name} accounting role differs from canonical policy")
        applicability = CostApplicability(applicability_value)
        if applicability is CostApplicability.PROVEN_NOT_APPLICABLE:
            if (
                component.amount_usdc != _ZERO
                or component.state is not CostState.NOT_APPLICABLE
                or not component.method.startswith("POLICY_PROVEN_NOT_APPLICABLE:")
                or rule not in component.method
                or not component.provenance.startswith(
                    f"{EXECUTION_COST_POLICY_VERSION}:{kind_value}:{rule}:"
                )
                or f"basis={context.accounting_basis.value}:" not in component.provenance
                or (
                    "hedge_instrument="
                    f"{context.hedge_instrument.value if context.hedge_instrument else 'UNKNOWN'}:"
                )
                not in component.provenance
            ):
                raise ValueError(f"{name} lacks canonical NOT_APPLICABLE proof")
        elif component.state is CostState.NOT_APPLICABLE:
            raise ValueError(f"{name} has unsupported NOT_APPLICABLE state")
        if applicability is CostApplicability.APPLICABILITY_UNKNOWN and (
            component.amount_usdc is not None
        ):
            raise ValueError(f"{name} has numeric economics while applicability is unknown")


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
    execution_mode: ExecutionMode,
    evidence_source: CostEvidenceSource,
    fills: tuple[MarketableFill, ...],
    execution_context: CostExecutionContext,
) -> CostBreakdown:
    """Create a named cost vector with explicit accounting and evidence scope."""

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
    if type(execution_mode) is not ExecutionMode:
        raise ValueError("execution mode must be one of the exact supported ExecutionMode values")
    if type(evidence_source) is not CostEvidenceSource:
        raise ValueError("evidence source must be an exact CostEvidenceSource value")
    if any(type(item) is not CostComponent for item in named):
        raise TypeError("cost vector requires exact CostComponent values")
    if type(execution_context) is not CostExecutionContext:
        raise TypeError("execution costs require an exact CostExecutionContext")
    if type(fills) is not tuple:
        raise TypeError("cost fills must be an exact immutable tuple")
    fill_snapshots: list[_DetachedSnapshot] = []
    fill_states: list[FillState] = []
    for fill in fills:
        fill_snapshot = _detached_snapshot(fill, MarketableFill, "marketable fill")
        if _identity_from_canonical(fill_snapshot.value("data_identity")) != data_identity:
            raise ValueError("cost fill and causal identity do not match")
        fill_snapshots.append(fill_snapshot)
        fill_states.append(
            cast(FillState, _enum_from_canonical(fill_snapshot.value("state"), FillState))
        )
    fill_state_tuple = tuple(fill_states)
    fill_digests = tuple(item.digest for item in fill_snapshots)
    for component in named:
        if (
            component.fill_identity_sha256 is not None
            and component.fill_identity_sha256 not in fill_digests
        ):
            raise ValueError("cost component is bound to a different marketable fill")
    policy = _policy_rows(execution_mode, execution_context, fill_state_tuple)
    policy_by_name = {row[0]: row for row in policy}
    canonical_named = {
        name: _canonicalize_cost_component(
            name,
            item,
            applicability=CostApplicability(policy_by_name[name][2]),
            role=CostAccountingRole(policy_by_name[name][3]),
            rule=policy_by_name[name][4],
            context=execution_context,
            fill_states=fill_state_tuple,
        )
        for name, item in zip(_COST_COMPONENT_NAMES, named, strict=True)
    }
    canonical_components = tuple(canonical_named[name] for name in _COST_COMPONENT_NAMES)
    states = {item.state for item in canonical_components}
    incomplete_states = {
        CostState.UNKNOWN,
        CostState.UNCALIBRATED,
        CostState.INSUFFICIENT,
    }
    if CostState.INSUFFICIENT in states:
        aggregate_state = CostState.INSUFFICIENT
    elif CostState.UNCALIBRATED in states:
        aggregate_state = CostState.UNCALIBRATED
    elif CostState.UNKNOWN in states:
        aggregate_state = CostState.UNKNOWN
    elif CostState.SYNTHETIC_SCENARIO in states or CostState.SYNTHETIC_REFERENCE in states:
        aggregate_state = CostState.SYNTHETIC_SCENARIO
    elif CostState.PUBLIC_SCENARIO in states:
        aggregate_state = CostState.PUBLIC_SCENARIO
    elif CostState.REPLAY_OBSERVED_SIMULATION in states:
        aggregate_state = CostState.REPLAY_OBSERVED_SIMULATION
    elif CostState.OBSERVED in states:
        aggregate_state = CostState.OBSERVED
    elif CostState.CALIBRATED in states:
        aggregate_state = CostState.CALIBRATED
    else:
        aggregate_state = CostState.NOT_APPLICABLE
    has_scenario = bool(
        states
        & {
            CostState.PUBLIC_SCENARIO,
            CostState.SYNTHETIC_SCENARIO,
            CostState.SYNTHETIC_REFERENCE,
        }
    )
    has_replay = (
        bool(states & {CostState.OBSERVED, CostState.REPLAY_OBSERVED_SIMULATION})
        or evidence_source is CostEvidenceSource.REPLAY_OBSERVED_BOOK
    )
    scope: Literal["REPLAY_OBSERVED", "EXPLICIT_SCENARIO", "MIXED"]
    if (
        states & incomplete_states
        or evidence_source is CostEvidenceSource.MIXED
        or (has_scenario and has_replay)
    ):
        scope = "MIXED"
    elif has_scenario:
        scope = "EXPLICIT_SCENARIO"
    elif has_replay:
        scope = "REPLAY_OBSERVED"
    else:
        scope = "MIXED"
    return _mint(
        CostBreakdown,
        {
            "data_identity": data_identity,
            **canonical_named,
            "execution_mode": execution_mode,
            "evidence_source": evidence_source,
            "evidence_scope": scope,
            "evidence_state": aggregate_state,
            "fill_identity_digests": fill_digests,
            "fill_states": fill_state_tuple,
            "execution_context": execution_context,
            "policy_version": EXECUTION_COST_POLICY_VERSION,
            "component_policy": policy,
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
    execution_mode: ExecutionMode,
    fill: MarketableFill | None = None,
    fills: tuple[MarketableFill, ...] | None = None,
    execution_context: CostExecutionContext | None = None,
    evidence_source: CostEvidenceSource = CostEvidenceSource.EXPLICIT_SCENARIO,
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
        CostState.SYNTHETIC_REFERENCE,
        CostState.NOT_APPLICABLE,
        CostState.UNKNOWN,
        CostState.UNCALIBRATED,
        CostState.INSUFFICIENT,
    }
    if any(item.state not in permitted_states for item in components):
        raise ValueError("public cost assembly accepts only explicit scenarios and unknowns")
    if type(data_identity) is not CausalDataIdentity:
        raise TypeError("cost assembly requires an exact causal identity")
    if fill is not None and fills is not None:
        raise ValueError("provide either one fill or a fill tuple, not both")
    bound_fills = (fill,) if fill is not None else (fills or ())
    if bound_fills:
        for item in bound_fills:
            fill_snapshot = _detached_snapshot(item, MarketableFill, "marketable fill")
            if _identity_from_canonical(fill_snapshot.value("data_identity")) != data_identity:
                raise ValueError("cost fill and causal identity do not match")
    elif any(item.fill_identity_sha256 is not None for item in components):
        raise ValueError("fill-bound cost components require the exact fill context")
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
        evidence_source=evidence_source,
        fills=bound_fills,
        execution_context=execution_context or CostExecutionContext(),
    )


def _fee_binding_from_canonical(value: object) -> FeeExecutionBinding | None:
    if value is None:
        return None
    if (
        type(value) is not tuple
        or len(value) != 3
        or value[0] != "dataclass"
        or value[1] != "FeeExecutionBinding"
        or type(value[2]) is not tuple
    ):
        raise TypeError("fee assessment contains malformed fill binding")
    values = dict(value[2])
    return FeeExecutionBinding(
        cast(str, values["fill_identity_sha256"]),
        cast(str, values["quote_content_sha256"]),
        cast(str, values["instrument_id"]),
        cast(OrderSide, _enum_from_canonical(values["side"], OrderSide)),
        LiquidityRole(cast(str, _enum_from_canonical(values["role"], LiquidityRole))),
        cast(Decimal, values["quantity_btc"]),
        cast(Decimal, values["execution_price"]),
        cast(Decimal | None, values["index_price"]),
        cast(str | None, values["index_record_id"]),
        cast(bool, values["combo_context"]),
        cast(datetime, values["as_of_utc"]),
        cast(str | None, values["schedule_id"]),
        cast(str | None, values["schedule_version"]),
        cast(str, values["schedule_effectivity_state"]),
    )


def marketable_cost_breakdown(
    quote: ExecutionQuote,
    fill: MarketableFill,
    fee_assessment: FeeAssessment,
    *,
    delivery_fee: CostComponent,
    hedge_selected: bool,
    hedge_instrument: CostHedgeInstrument | None = None,
    hedge_cost: CostComponent | None = None,
    funding_cost: CostComponent | None = None,
    basis_cost: CostComponent | None = None,
    adverse_selection: CostComponent | None = None,
    impact: CostComponent | None = None,
    model_risk_reserve: CostComponent | None = None,
) -> CostBreakdown:
    if type(hedge_selected) is not bool:
        raise TypeError("hedge_selected must be an exact bool execution-context value")
    quote_snapshot = _detached_snapshot(quote, ExecutionQuote, "execution quote")
    fill_snapshot = _detached_snapshot(fill, MarketableFill, "marketable fill")
    fee_snapshot = _detached_snapshot(fee_assessment, FeeAssessment, "fee assessment")
    binding = _fee_binding_from_canonical(fee_snapshot.value("binding"))
    if binding is None:
        raise ValueError("marketable cost requires a fee assessment bound to this exact fill")
    identity = _identity_from_canonical(quote_snapshot.value("data_identity"))
    fill_identity = _identity_from_canonical(fill_snapshot.value("data_identity"))
    fill_digest = fill_snapshot.digest
    actual_price = fill_snapshot.value("vwap_usdc_per_btc")
    if actual_price is None:
        actual_price = fill_snapshot.value("touch_price_usdc_per_btc")
    actual_side = cast(OrderSide, _enum_from_canonical(fill_snapshot.value("side"), OrderSide))
    fee_time = cast(datetime, fee_snapshot.value("as_of_utc"))
    if (
        fill_identity != identity
        or quote_snapshot.digest != fill_snapshot.value("quote_content_sha256")
        or quote_snapshot.value("instrument_id") != fill_snapshot.value("instrument_id")
        or quote_snapshot.value("source_record_id") != fill_snapshot.value("quote_record_id")
        or quote_snapshot.value("source_sequence") != fill_snapshot.value("quote_sequence")
        or quote_snapshot.value("source_kind") != fill_snapshot.value("quote_source_kind")
        or identity.observed_cutoff_utc != quote_snapshot.value("cutoff_utc")
        or fee_time != identity.observed_cutoff_utc
        or binding.fill_identity_sha256 != fill_digest
        or binding.quote_content_sha256 != quote_snapshot.digest
        or binding.instrument_id != fill_snapshot.value("instrument_id")
        or binding.side is not actual_side
        or binding.role is not LiquidityRole.TAKER
        or binding.quantity_btc != fill_snapshot.value("filled_quantity_btc")
        or binding.execution_price != actual_price
        or binding.index_price != fill_snapshot.value("index_price")
        or binding.index_record_id != fill_snapshot.value("index_record_id")
        or binding.combo_context
        or binding.as_of_utc != fee_time
        or binding.schedule_id != fee_snapshot.value("schedule_id")
        or binding.schedule_version != fee_snapshot.value("schedule_version")
        or binding.schedule_effectivity_state != fee_snapshot.value("effectivity_state")
    ):
        raise ValueError("fee assessment does not match the exact fill and quote context")
    if type(delivery_fee) is not CostComponent:
        raise TypeError("delivery fee must be an explicit CostComponent")
    fee_component = _cost_component_from_canonical(fee_snapshot.value("scenario_component"))
    caller_components = (
        fee_component,
        delivery_fee,
        hedge_cost,
        funding_cost,
        basis_cost,
        adverse_selection,
        impact,
        model_risk_reserve,
    )
    if any(
        item is not None
        and item.state
        in {
            CostState.OBSERVED,
            CostState.REPLAY_OBSERVED_SIMULATION,
            CostState.CALIBRATED,
        }
        for item in caller_components
    ):
        raise ValueError(
            "caller-supplied costs must be explicit scenarios; replay-observed costs "
            "are computed internally"
        )
    for item in caller_components:
        if item is not None and item.state not in {
            CostState.PUBLIC_SCENARIO,
            CostState.SYNTHETIC_SCENARIO,
            CostState.SYNTHETIC_REFERENCE,
            CostState.NOT_APPLICABLE,
            CostState.UNKNOWN,
            CostState.UNCALIBRATED,
            CostState.INSUFFICIENT,
        }:
            raise ValueError("marketable costs require explicit scenarios or typed unknowns")

    def bound(item: CostComponent) -> CostComponent:
        return _bind_component_to_fill(item, fill_digest)

    if _enum_from_canonical(fill_snapshot.value("state"), FillState) is FillState.FULL_FILL:
        nonfill = bound(
            not_applicable_cost(
                "FULL_MARKETABLE_FILL", provenance=cast(str, fill_snapshot.value("quote_record_id"))
            )
        )
    else:
        nonfill = bound(
            unknown_cost(
                "UNFILLED_MARKETABLE_REMAINDER",
                ExecutionFailureCode.PARTIAL_FILL_ONLY,
                provenance=cast(str, fill_snapshot.value("quote_record_id")),
            )
        )
    if hedge_selected:
        hedge = bound(
            hedge_cost
            or unknown_cost(
                "HEDGE_COST_NOT_SUPPLIED", ExecutionFailureCode.INSUFFICIENT_EXECUTION_DEPTH
            )
        )
        funding = bound(
            funding_cost
            or unknown_cost(
                "HEDGE_FUNDING_PROJECTION_UNAVAILABLE",
                ExecutionFailureCode.INSUFFICIENT_FUNDING_DATA,
            )
        )
        basis = bound(
            basis_cost
            or unknown_cost(
                "HEDGE_BASIS_PROJECTION_UNAVAILABLE", ExecutionFailureCode.INSUFFICIENT_BASIS_DATA
            )
        )
    else:
        hedge = bound(
            not_applicable_cost("NO_HEDGE_SELECTED", provenance="EXPLICIT_NO_HEDGE_SCENARIO")
        )
        funding = bound(
            not_applicable_cost("NO_HEDGE_FUNDING", provenance="EXPLICIT_NO_HEDGE_SCENARIO")
        )
        basis = bound(
            not_applicable_cost("NO_HEDGE_BASIS", provenance="EXPLICIT_NO_HEDGE_SCENARIO")
        )
    components = (
        bound(fee_component),
        bound(delivery_fee),
        spread_cost_component(quote, fill),
        slippage_cost_component(fill),
        bound(
            impact
            or unknown_cost(
                "MARKET_IMPACT_NOT_CALIBRATED",
                ExecutionFailureCode.INSUFFICIENT_SLIPPAGE_CALIBRATION,
                state=CostState.UNCALIBRATED,
            )
        ),
        funding,
        basis,
        nonfill,
        bound(
            adverse_selection
            or unknown_cost(
                "POST_FILL_ADVERSE_SELECTION_NOT_CALIBRATED",
                ExecutionFailureCode.INSUFFICIENT_ADVERSE_SELECTION_DATA,
                state=CostState.UNCALIBRATED,
            )
        ),
        hedge,
        bound(
            model_risk_reserve
            or unknown_cost(
                "MODEL_RISK_RESERVE_NOT_SPECIFIED",
                ExecutionFailureCode.EXECUTION_ECONOMICS_INCOMPLETE,
            )
        ),
    )
    source_kind = cast(str, quote_snapshot.value("source_kind"))
    evidence_source = (
        CostEvidenceSource.SYNTHETIC_SCENARIO
        if source_kind == "SYNTHETIC_SCENARIO"
        else CostEvidenceSource.REPLAY_OBSERVED_BOOK
    )
    return _mint_cost_breakdown(
        identity,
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
        execution_mode=ExecutionMode.MARKETABLE_VISIBLE_DEPTH,
        evidence_source=evidence_source,
        fills=(fill,),
        execution_context=CostExecutionContext(
            has_hedge_action=hedge_selected,
            hedge_instrument=hedge_instrument,
        ),
    )


@dataclass(frozen=True, slots=True)
class MakerFillObservation:
    bucket_key: tuple[str, int, int]
    filled: bool
    evidence_id: str
    evidence_sha256: str | None
    synthetic: bool = False

    def __post_init__(self) -> None:
        if (
            type(self.bucket_key) is not tuple
            or len(self.bucket_key) != 3
            or type(self.bucket_key[0]) is not str
            or type(self.bucket_key[1]) is not int
            or type(self.bucket_key[2]) is not int
            or type(self.filled) is not bool
            or type(self.evidence_id) is not str
            or not self.evidence_id.strip()
            or type(self.synthetic) is not bool
        ):
            raise ValueError("maker observation fields must use exact canonical types")
        if self.evidence_sha256 is not None and (
            type(self.evidence_sha256) is not str
            or len(self.evidence_sha256) != 64
            or any(char not in "0123456789abcdef" for char in self.evidence_sha256)
        ):
            raise ValueError("maker evidence digest must be lowercase SHA-256 metadata")


@dataclass(frozen=True, slots=True)
class MakerFillEstimate:
    probability_fill: Decimal | None
    sample_count: int
    state: CostState
    failure_code: ExecutionFailureCode | None
    evidence_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if type(self.sample_count) is not int or self.sample_count < 0:
            raise ValueError("maker sample count must be a nonnegative exact integer")
        if type(self.state) is not CostState:
            raise ValueError("maker calibration state must use CostState")
        if self.failure_code is not None and type(self.failure_code) is not ExecutionFailureCode:
            raise ValueError("maker failure code must use ExecutionFailureCode")
        if type(self.evidence_ids) is not tuple or any(
            type(item) is not str or not item for item in self.evidence_ids
        ):
            raise ValueError("maker evidence IDs must be an immutable tuple of strings")
        if self.probability_fill is not None:
            _require_probability(self.probability_fill, "maker fill probability")
            if self.state is not CostState.SYNTHETIC_SCENARIO:
                raise ValueError("real maker calibration requires verified empirical lineage")
        elif self.state not in {
            CostState.UNKNOWN,
            CostState.UNCALIBRATED,
            CostState.INSUFFICIENT,
        }:
            raise ValueError("missing maker probability requires an insufficiency state")


def estimate_maker_fill_bucket(
    observations: tuple[MakerFillObservation, ...], bucket_key: tuple[str, int, int]
) -> MakerFillEstimate:
    if type(observations) is not tuple or any(
        type(item) is not MakerFillObservation for item in observations
    ):
        raise TypeError("maker observations must be an immutable tuple of exact contracts")
    if (
        type(bucket_key) is not tuple
        or len(bucket_key) != 3
        or type(bucket_key[0]) is not str
        or type(bucket_key[1]) is not int
        or type(bucket_key[2]) is not int
    ):
        raise TypeError("maker bucket key must use its exact three-field tuple type")
    selected = tuple(item for item in observations if item.bucket_key == bucket_key)
    if not selected:
        return MakerFillEstimate(
            None,
            0,
            CostState.INSUFFICIENT,
            ExecutionFailureCode.INSUFFICIENT_FILL_CALIBRATION_DATA,
            (),
        )
    filled = sum(1 for item in selected if item.filled)
    probability = Decimal(filled) / Decimal(len(selected))
    if all(item.synthetic for item in selected):
        state = CostState.SYNTHETIC_SCENARIO
    elif any(item.synthetic for item in selected):
        raise ValueError("synthetic and empirical maker observations cannot share a bucket")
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
    if type(estimate) is not MakerFillEstimate:
        raise TypeError("non-fill cost requires an exact MakerFillEstimate")
    if estimate.probability_fill is not None:
        _require_probability(estimate.probability_fill, "maker fill probability")
    if (
        estimate.probability_fill is None
        or estimate.state in {CostState.UNKNOWN, CostState.UNCALIBRATED, CostState.INSUFFICIENT}
        or expected_lost_edge_usdc is None
    ):
        return unknown_cost(
            "P_NO_FILL_TIMES_LOST_EDGE_REQUIRES_FILL_AND_OPPORTUNITY_CALIBRATION",
            ExecutionFailureCode.INSUFFICIENT_FILL_CALIBRATION_DATA,
        )
    if (
        type(expected_lost_edge_usdc) is not Decimal
        or not expected_lost_edge_usdc.is_finite()
        or expected_lost_edge_usdc < 0
    ):
        raise ValueError("expected lost edge must be finite and nonnegative")
    amount = (_ONE - estimate.probability_fill) * expected_lost_edge_usdc
    return CostComponent(
        amount,
        "P_NO_FILL*EXPECTED_LOST_EDGE",
        ",".join(estimate.evidence_ids),
        estimate.state,
        (f"fill probability={estimate.probability_fill}",),
    )


def _require_probability(value: Decimal, label: str) -> None:
    if type(value) is not Decimal or not value.is_finite() or value < _ZERO or value > _ONE:
        raise ExecutionEconomicsError(
            ExecutionFailureCode.INVALID_PROBABILITY,
            f"{label} must be a finite Decimal in [0, 1]",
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

    def __post_init__(self) -> None:
        if type(self.side) is not OrderSide or type(self.synthetic) is not bool:
            raise ValueError("post-fill drift requires exact side and synthetic flag")
        if any(
            type(value) is not Decimal or not value.is_finite() or value <= 0
            for value in (self.fill_price, self.post_fill_price, self.quantity_btc)
        ):
            raise ValueError("post-fill observations require positive finite Decimal values")
        if type(self.evidence_id) is not str or not self.evidence_id.strip():
            raise ValueError("post-fill observations require a nonempty evidence ID")
        if self.evidence_sha256 is not None and (
            type(self.evidence_sha256) is not str
            or len(self.evidence_sha256) != 64
            or any(char not in "0123456789abcdef" for char in self.evidence_sha256)
        ):
            raise ValueError("post-fill digest must be lowercase SHA-256 metadata")


def adverse_selection_component(
    observations: tuple[PostFillDriftObservation, ...],
) -> CostComponent:
    if type(observations) is not tuple or any(
        type(item) is not PostFillDriftObservation for item in observations
    ):
        raise TypeError("post-fill observations must be an immutable tuple of exact contracts")
    if not observations:
        return unknown_cost(
            "NO_QUALIFYING_POST_FILL_DRIFT_OBSERVATIONS",
            ExecutionFailureCode.INSUFFICIENT_ADVERSE_SELECTION_DATA,
            state=CostState.UNCALIBRATED,
        )
    costs: list[Decimal] = []
    for item in observations:
        if (
            type(item) is not PostFillDriftObservation
            or type(item.fill_price) is not Decimal
            or type(item.post_fill_price) is not Decimal
            or type(item.quantity_btc) is not Decimal
            or not item.fill_price.is_finite()
            or not item.post_fill_price.is_finite()
            or not item.quantity_btc.is_finite()
            or item.fill_price <= 0
            or item.post_fill_price <= 0
            or item.quantity_btc <= 0
            or type(item.side) is not OrderSide
            or type(item.synthetic) is not bool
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
    if not synthetic:
        return unknown_cost(
            "POST_FILL_OBSERVATIONS_LACK_VERIFIED_EMPIRICAL_LINEAGE",
            ExecutionFailureCode.INSUFFICIENT_ADVERSE_SELECTION_DATA,
        )
    state = CostState.SYNTHETIC_SCENARIO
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
    aggregate_total_usdc: Decimal | None
    evidence_state: CostState
    all_legs_full: bool
    native_combo_state: ExecutionFailureCode
    leg_risk_note: str
    policy_version: str
    execution_context: CostExecutionContext
    component_policy: tuple[tuple[str, str, str, str, str], ...]


def aggregate_multi_leg_economics(legs: tuple[LegEconomics, ...]) -> MultiLegEconomics:
    if not legs:
        raise ValueError("multi-leg execution requires at least one leg")
    snapshots: list[tuple[_DetachedSnapshot, _DetachedSnapshot]] = []
    for leg in legs:
        if type(leg) is not LegEconomics or type(leg.side) is not OrderSide:
            raise TypeError("multi-leg economics requires exact leg contracts")
        fill_snapshot = _detached_snapshot(leg.fill, MarketableFill, "multi-leg marketable fill")
        cost_snapshot = _detached_snapshot(leg.costs, CostBreakdown, "multi-leg cost breakdown")
        _validate_cost_policy_snapshot(cost_snapshot)
        fill_identity = _identity_from_canonical(fill_snapshot.value("data_identity"))
        cost_identity = _identity_from_canonical(cost_snapshot.value("data_identity"))
        fill_side = _enum_from_canonical(fill_snapshot.value("side"), OrderSide)
        if (
            leg.side is not fill_side
            or fill_identity != cost_identity
            or cost_snapshot.value("fill_identity_digests") != (fill_snapshot.digest,)
        ):
            raise ValueError("multi-leg side and fill/cost causal identities must match")
        snapshots.append((fill_snapshot, cost_snapshot))
    identities = {
        _identity_from_canonical(cost_snapshot.value("data_identity"))
        for _, cost_snapshot in snapshots
    }
    if len(identities) != 1:
        raise ValueError("all multi-leg costs must share one causal data identity")
    modes = {
        _enum_from_canonical(cost_snapshot.value("execution_mode"), ExecutionMode)
        for _, cost_snapshot in snapshots
    }
    if len(modes) != 1:
        raise ValueError("all multi-leg costs must use one canonical execution mode")
    active_hedge_instruments = {
        leg.costs.execution_context.hedge_instrument
        for leg in legs
        if leg.costs.execution_context.has_hedge_action
    }
    aggregate_context = CostExecutionContext(
        has_hedge_action=bool(active_hedge_instruments),
        hedge_instrument=(
            next(iter(active_hedge_instruments)) if len(active_hedge_instruments) == 1 else None
        ),
    )
    aggregate_fill_states = tuple(
        cast(FillState, _enum_from_canonical(fill_snapshot.value("state"), FillState))
        for fill_snapshot, _ in snapshots
    )
    aggregate_policy = _policy_rows(
        cast(ExecutionMode, next(iter(modes))), aggregate_context, aggregate_fill_states
    )
    first_components = tuple(
        (name, _cost_component_from_canonical(snapshots[0][1].value(name)))
        for name in _COST_COMPONENT_NAMES
    )
    names = tuple(name for name, _ in first_components)
    totals: list[tuple[str, Decimal | None]] = []
    for name in names:
        values = [
            _cost_component_from_canonical(cost_snapshot.value(name)).amount_usdc
            for _, cost_snapshot in snapshots
        ]
        total = (
            None
            if any(value is None for value in values)
            else sum((value for value in values if value is not None), _ZERO)
        )
        totals.append((name, total))
    total_costs = [leg.costs.total_usdc for leg in legs]
    aggregate_total = (
        None
        if any(value is None for value in total_costs)
        else sum((value for value in total_costs if value is not None), _ZERO)
    )
    states = {
        _enum_from_canonical(cost_snapshot.value("evidence_state"), CostState)
        for _, cost_snapshot in snapshots
    }
    evidence_state = next(
        (
            state
            for state in (
                CostState.INSUFFICIENT,
                CostState.UNCALIBRATED,
                CostState.UNKNOWN,
                CostState.SYNTHETIC_SCENARIO,
                CostState.PUBLIC_SCENARIO,
                CostState.REPLAY_OBSERVED_SIMULATION,
                CostState.OBSERVED,
                CostState.CALIBRATED,
            )
            if state in states
        ),
        CostState.NOT_APPLICABLE,
    )
    return MultiLegEconomics(
        legs,
        tuple(totals),
        aggregate_total,
        evidence_state,
        all(
            _enum_from_canonical(fill_snapshot.value("state"), FillState) is FillState.FULL_FILL
            for fill_snapshot, _ in snapshots
        ),
        ExecutionFailureCode.COMBO_DATA_UNAVAILABLE,
        "Leg costs are summed independently; no atomic or simultaneous fills are assumed.",
        EXECUTION_COST_POLICY_VERSION,
        aggregate_context,
        aggregate_policy,
    )


@dataclass(frozen=True, slots=True)
class EdgeEstimate:
    status: Literal[
        "EXECUTABLE_EDGE_ESTIMATE",
        "SCENARIO_EDGE_ESTIMATE",
        "EXECUTION_ECONOMICS_INCOMPLETE",
    ]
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
    records: Sequence[NormalizedMarketRecord],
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
        fill_snapshot = _detached_snapshot(execution.fill, MarketableFill, "entry marketable fill")
        cost_snapshot = _detached_snapshot(
            execution.costs, CostBreakdown, "entry leg cost breakdown"
        )
        fill_identity = _identity_from_canonical(fill_snapshot.value("data_identity"))
        costs_identity = _identity_from_canonical(cost_snapshot.value("data_identity"))
        fill_digest = fill_snapshot.digest
        if fill_identity != identity or costs_identity != identity:
            raise ValueError("entry fills and costs must match the authorized replay identity")
        if cost_snapshot.value("fill_identity_digests") != (fill_digest,):
            raise ValueError("entry cost breakdown is not bound to its exact fill")
        fill_side = cast(OrderSide, _enum_from_canonical(fill_snapshot.value("side"), OrderSide))
        if execution.side is not fill_side:
            raise ValueError("entry leg side differs from its verified fill side")
        expected_side = OrderSide.BUY if option_leg.signed_contracts > 0 else OrderSide.SELL
        expected_quantity = abs(
            Decimal(str(option_leg.signed_contracts)) * Decimal(str(option_leg.contract_size_btc))
        )
        if (
            fill_side is not expected_side
            or fill_snapshot.value("requested_quantity_btc") != expected_quantity
            or fill_snapshot.value("instrument_id") == ""
        ):
            raise ValueError("entry fill side or quantity does not match the option portfolio leg")
        fill_state = _enum_from_canonical(fill_snapshot.value("state"), FillState)
        vwap = fill_snapshot.value("vwap_usdc_per_btc")
        if fill_state is not FillState.FULL_FILL or vwap is None:
            return unknown_cost(
                "ENTRY_PORTFOLIO_NOT_FULLY_FILLED",
                ExecutionFailureCode.PARTIAL_FILL_ONLY,
                provenance=cast(str, fill_snapshot.value("quote_record_id")),
            )
        source_kind = cast(str, fill_snapshot.value("quote_source_kind"))
        if source_kind != "SYNTHETIC_SCENARIO":
            quote_sequence = cast(int, fill_snapshot.value("quote_sequence"))
            instrument_id = fill_snapshot.value("instrument_id")
            instrument_record: NormalizedMarketRecord | None = None
            for record in records:
                if (
                    record.raw_record_sequence <= quote_sequence
                    and isinstance(record.payload, NormalizedInstrument)
                    and record.payload.instrument_id == instrument_id
                    and (
                        instrument_record is None
                        or record.raw_record_sequence > instrument_record.raw_record_sequence
                    )
                ):
                    instrument_record = record
            if instrument_record is None:
                raise ValueError("entry option fill lacks causal instrument metadata")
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
        leg_cashflow = cast(Decimal, vwap) * cast(
            Decimal, fill_snapshot.value("filled_quantity_btc")
        )
        cashflow += leg_cashflow if fill_side is OrderSide.BUY else -leg_cashflow
        source_ids.append(cast(str, fill_snapshot.value("quote_record_id")))
        source_kinds.add(source_kind)
    if source_kinds == {"SYNTHETIC_SCENARIO"}:
        state = CostState.SYNTHETIC_SCENARIO
    elif "SYNTHETIC_SCENARIO" in source_kinds:
        return unknown_cost(
            "MIXED_SYNTHETIC_AND_REPLAY_ENTRY_LEGS",
            ExecutionFailureCode.EXECUTION_ECONOMICS_INCOMPLETE,
        )
    else:
        state = CostState.REPLAY_OBSERVED_SIMULATION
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
    costs_snapshot = _detached_snapshot(costs, CostBreakdown, "execution cost breakdown")
    _validate_cost_policy_snapshot(costs_snapshot)
    identity = causal_identity(validated)
    if type(distribution) is not PhysicalDistribution or type(portfolio) is not TerminalPortfolio:
        raise TypeError("edge estimate requires exact 000E P* and terminal portfolio types")
    attested = require_authoritative_physical_distribution(distribution)
    if (
        attested.data_identity != identity
        or _identity_from_canonical(costs_snapshot.value("data_identity")) != identity
    ):
        raise ValueError("P*, execution costs, and quote view must share exact causal identity")
    entry_fill_digests = tuple(
        _detached_snapshot(item.fill, MarketableFill, "entry marketable fill").digest
        for item in entry_legs
    )
    if costs_snapshot.value("fill_identity_digests") != entry_fill_digests:
        raise ValueError("executable cost vector is not bound to the exact entry fills")
    leg_snapshots = tuple(
        _detached_snapshot(leg.costs, CostBreakdown, "entry leg cost breakdown")
        for leg in entry_legs
    )
    for leg_snapshot in leg_snapshots:
        _validate_cost_policy_snapshot(leg_snapshot)
    active_hedge_instruments = {
        leg.costs.execution_context.hedge_instrument
        for leg in entry_legs
        if leg.costs.execution_context.has_hedge_action
    }
    expected_hedge_instrument = (
        next(iter(active_hedge_instruments)) if len(active_hedge_instruments) == 1 else None
    )
    if (
        costs.execution_context.has_hedge_action != bool(active_hedge_instruments)
        or costs.execution_context.hedge_instrument != expected_hedge_instrument
    ):
        raise ValueError("aggregate hedge context differs from its bound entry-leg contexts")
    global_policy_rows = cast(
        tuple[tuple[str, str, str, str, str], ...],
        costs_snapshot.value("component_policy"),
    )
    global_policy = {row[0]: row for row in global_policy_rows}
    leg_policies = tuple(
        {
            row[0]: row
            for row in cast(
                tuple[tuple[str, str, str, str, str], ...],
                leg_snapshot.value("component_policy"),
            )
        }
        for leg_snapshot in leg_snapshots
    )
    for name in _COST_COMPONENT_NAMES:
        leg_applicability = {policy[name][2] for policy in leg_policies}
        if CostApplicability.APPLICABILITY_UNKNOWN.value in leg_applicability:
            expected_applicability = CostApplicability.APPLICABILITY_UNKNOWN.value
        elif CostApplicability.EMBEDDED_APPLICABLE.value in leg_applicability:
            expected_applicability = CostApplicability.EMBEDDED_APPLICABLE.value
        elif CostApplicability.APPLICABLE_REQUIRED.value in leg_applicability:
            expected_applicability = CostApplicability.APPLICABLE_REQUIRED.value
        else:
            expected_applicability = CostApplicability.PROVEN_NOT_APPLICABLE.value
        if global_policy[name][2] != expected_applicability:
            raise ValueError(f"aggregate {name} applicability weakens its bound entry legs")
        global_component = _cost_component_from_canonical(costs_snapshot.value(name))
        leg_components = tuple(
            _cost_component_from_canonical(leg_snapshot.value(name))
            for leg_snapshot in leg_snapshots
        )
        amounts = tuple(item.amount_usdc for item in leg_components)
        expected_amount = (
            None
            if any(amount is None for amount in amounts)
            else sum((amount for amount in amounts if amount is not None), _ZERO)
        )
        roles = {item.accounting_role for item in leg_components}
        if len(roles) != 1 or global_component.accounting_role not in roles:
            raise ValueError("aggregate cost accounting roles differ from the bound entry legs")
        if global_component.amount_usdc != expected_amount:
            raise ValueError("aggregate cost amount differs from the bound entry-leg costs")
        if name in {"spread", "slippage"} and global_component.accounting_role is (
            CostAccountingRole.ADDITIVE_TO_EXECUTABLE_EDGE
        ):
            raise ValueError(
                f"{name} is already embedded in actual VWAP entry cashflow and cannot be additive"
            )
    entry_cashflow = _entry_cashflow(entry_legs, portfolio, records, identity)
    summary = summarize_terminal_payoff_under_physical(portfolio, distribution)
    gross = Decimal(str(summary.expected_terminal_payoff_usdc))
    missing = costs.missing_components + (
        ("entry_fill",) if entry_cashflow.amount_usdc is None else ()
    )
    total = costs.total_usdc
    aggregate_evidence_state = cast(
        CostState, _enum_from_canonical(costs_snapshot.value("evidence_state"), CostState)
    )
    ineligible_evidence_states = {
        CostState.UNKNOWN,
        CostState.UNCALIBRATED,
        CostState.INSUFFICIENT,
        CostState.NOT_APPLICABLE,
    }
    if aggregate_evidence_state in ineligible_evidence_states and not missing:
        missing += ("aggregate_evidence",)
    if (
        missing
        or total is None
        or entry_cashflow.amount_usdc is None
        or aggregate_evidence_state in ineligible_evidence_states
    ):
        return EdgeEstimate(
            "EXECUTION_ECONOMICS_INCOMPLETE",
            gross,
            entry_cashflow.amount_usdc,
            None,
            None,
            missing,
            identity,
            cast(
                Literal["REPLAY_OBSERVED", "EXPLICIT_SCENARIO", "MIXED"],
                costs_snapshot.value("evidence_scope"),
            ),
        )
    scenario_only = costs_snapshot.value(
        "evidence_scope"
    ) != "REPLAY_OBSERVED" or aggregate_evidence_state not in {
        CostState.OBSERVED,
        CostState.REPLAY_OBSERVED_SIMULATION,
        CostState.CALIBRATED,
    }
    return EdgeEstimate(
        "SCENARIO_EDGE_ESTIMATE" if scenario_only else "EXECUTABLE_EDGE_ESTIMATE",
        gross,
        entry_cashflow.amount_usdc,
        total,
        gross - entry_cashflow.amount_usdc - total,
        (),
        identity,
        cast(
            Literal["REPLAY_OBSERVED", "EXPLICIT_SCENARIO", "MIXED"],
            costs_snapshot.value("evidence_scope"),
        ),
    )
