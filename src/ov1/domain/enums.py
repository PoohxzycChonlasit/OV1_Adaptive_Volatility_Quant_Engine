from enum import StrEnum


class RuntimeState(StrEnum):
    STARTING = "STARTING"
    SYNCING = "SYNCING"
    NORMAL = "NORMAL"
    DEGRADED = "DEGRADED"
    SETTLEMENT = "SETTLEMENT"
    MAINTENANCE = "MAINTENANCE"
    DISCONNECTED = "DISCONNECTED"
    RECOVERING = "RECOVERING"
    RECONCILING = "RECONCILING"
    HALTED = "HALTED"
    SHUTTING_DOWN = "SHUTTING_DOWN"


class Decision(StrEnum):
    TRADE = "TRADE"
    HEDGE = "HEDGE"
    WAIT = "WAIT"
    NO_TRADE = "NO_TRADE"
    REJECT = "REJECT"


class EvidenceTier(StrEnum):
    """Evidence maturity; eligibility here never grants live authority."""

    E0 = "E0"
    E1 = "E1"
    E2 = "E2"
    E3 = "E3"
    E4 = "E4"
    E5 = "E5"
    E6 = "E6"
    E7 = "E7"

    @property
    def rank(self) -> int:
        return int(self.value[1:])


class CapitalTier(StrEnum):
    """Canonical accounting tiers; tier membership does not authorize risk."""

    T01 = "T01"
    T02 = "T02"
    T03 = "T03"
    T04 = "T04"
    T05 = "T05"
    T06 = "T06"
    T07 = "T07"
    T08 = "T08"
    T09 = "T09"
    T10 = "T10"
    T11 = "T11"
    T12 = "T12"
    T13 = "T13"
    T14 = "T14"
    T15 = "T15"
    T16 = "T16"
    T17 = "T17"
    T18 = "T18"


class CapabilityState(StrEnum):
    NOT_CAPABLE = "NOT_CAPABLE"
    MAYBE = "MAYBE"
    CAPABLE = "CAPABLE"


class StrategyFamily(StrEnum):
    S1_SELECTIVE_LONG_GAMMA = "S1_selective_long_gamma"
    S2_LONG_STRADDLE_STRANGLE = "S2_long_straddle_strangle"
    S3_PRE_EVENT_IV_EXPANSION = "S3_pre_event_iv_expansion"
    S4_DEFINED_RISK_SHORT_VOL = "S4_defined_risk_short_vol"
    S5_TERM_STRUCTURE_RELATIVE_VALUE = "S5_term_structure_relative_value"
    S6_SKEW_SMILE_RELATIVE_VALUE = "S6_skew_smile_relative_value"
    S7_TAIL_CONVEXITY = "S7_tail_convexity"


class NoTradeReason(StrEnum):
    NO_EDGE = "NO_EDGE"
    EDGE_TOO_SMALL = "EDGE_TOO_SMALL"
    CAPITAL_INFEASIBLE = "CAPITAL_INFEASIBLE"
    MIN_SIZE_INFEASIBLE = "MIN_SIZE_INFEASIBLE"
    LIQUIDITY_INFEASIBLE = "LIQUIDITY_INFEASIBLE"
    EXECUTION_TOO_EXPENSIVE = "EXECUTION_TOO_EXPENSIVE"
    MODEL_UNCERTAIN = "MODEL_UNCERTAIN"
    MODEL_INVALID = "MODEL_INVALID"
    SURFACE_INVALID = "SURFACE_INVALID"
    DATA_STALE = "DATA_STALE"
    DATA_INCOMPLETE = "DATA_INCOMPLETE"
    DATA_INVALID = "DATA_INVALID"
    EVENT_AMBIGUOUS = "EVENT_AMBIGUOUS"
    PORTFOLIO_LIMIT = "PORTFOLIO_LIMIT"
    CORRELATION_LIMIT = "CORRELATION_LIMIT"
    DRAWDOWN_LOCK = "DRAWDOWN_LOCK"
    TREASURY_LIMIT = "TREASURY_LIMIT"
    HEDGE_RESERVE_INSUFFICIENT = "HEDGE_RESERVE_INSUFFICIENT"
    SETTLEMENT_WINDOW = "SETTLEMENT_WINDOW"
    RUNTIME_DEGRADED = "RUNTIME_DEGRADED"
    VENUE_UNAVAILABLE = "VENUE_UNAVAILABLE"
    EVIDENCE_TIER_INSUFFICIENT = "EVIDENCE_TIER_INSUFFICIENT"
    STRATEGY_DISABLED = "STRATEGY_DISABLED"
    OWNER_HALT = "OWNER_HALT"
    UNKNOWN_STATE = "UNKNOWN_STATE"
    INCONSISTENT_STATE = "INCONSISTENT_STATE"
    FINAL_QUANTITY_NONPOSITIVE = "FINAL_QUANTITY_NONPOSITIVE"
    CAPABILITY_INSUFFICIENT = "CAPABILITY_INSUFFICIENT"
    OWNER_AUTHORIZATION_ABSENT = "OWNER_AUTHORIZATION_ABSENT"
    LIVE_FORBIDDEN = "LIVE_FORBIDDEN"
    NAKED_SHORT_PROHIBITED = "NAKED_SHORT_PROHIBITED"
    PROHIBITED_BEHAVIOR = "PROHIBITED_BEHAVIOR"
    LLM_AUTHORITY_FORBIDDEN = "LLM_AUTHORITY_FORBIDDEN"
    LIVE_EXECUTION_NOT_IMPLEMENTED = "LIVE_EXECUTION_NOT_IMPLEMENTED"


# Compatibility name for the starter public enum; both names share one type.
RejectReason = NoTradeReason


class DataValidity(StrEnum):
    VALID = "VALID"
    INVALID = "INVALID"
    UNCERTAIN = "UNCERTAIN"


class ModelValidity(StrEnum):
    VALID = "VALID"
    INVALID = "INVALID"
    UNCERTAIN = "UNCERTAIN"


class LivePromotionState(StrEnum):
    """Promotion eligibility; owner authorization is an independent gate."""

    BLOCKED = "BLOCKED"
    TINY_LIVE_ELIGIBLE = "TINY_LIVE_ELIGIBLE"
    SCALED_LIVE_ELIGIBLE = "SCALED_LIVE_ELIGIBLE"


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderMode(StrEnum):
    PAPER = "paper"
    SHADOW = "shadow"
    LIVE = "live"


class PositionStructure(StrEnum):
    LONG_PREMIUM = "LONG_PREMIUM"
    DEFINED_RISK = "DEFINED_RISK"
    NAKED_SHORT_CALL = "NAKED_SHORT_CALL"
    NAKED_SHORT_PUT = "NAKED_SHORT_PUT"
    NAKED_SHORT_STRANGLE = "NAKED_SHORT_STRANGLE"


class RiskBehavior(StrEnum):
    STANDARD = "STANDARD"
    MARTINGALE = "MARTINGALE"
    LOSS_CHASING = "LOSS_CHASING"
    MINIMUM_SIZE_RISK_OVERRIDE = "MINIMUM_SIZE_RISK_OVERRIDE"


class DecisionAuthority(StrEnum):
    DETERMINISTIC = "DETERMINISTIC"
    LLM_OUTPUT = "LLM_OUTPUT"


class FillEvidenceKind(StrEnum):
    EXCHANGE_EXECUTION_REPORT = "EXCHANGE_EXECUTION_REPORT"
    SIMULATED_EXECUTION = "SIMULATED_EXECUTION"
