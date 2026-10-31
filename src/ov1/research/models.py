from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    TypeAdapter,
    field_validator,
    model_validator,
)

from ov1.domain.models import IDENTIFIER_WHITESPACE, has_identifier_content
from ov1.research.s2_quarantine import (
    S2_QUARANTINE_ID,
    S2_QUARANTINE_RECORD_SHA256,
    validate_split_dependency_ranges,
)

_IDENTIFIER_PATTERN = "[^" + re.escape(IDENTIFIER_WHITESPACE) + "]"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_DECIMAL_PATTERN = r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$"
_ZERO_HASH = "0" * 64
MATERIALIZATION_VERSION_V1: Literal["ov1.research_dataset_materialization.v1"] = (
    "ov1.research_dataset_materialization.v1"
)
MATERIALIZATION_VERSION_V2: Literal["ov1.research_dataset_materialization.v2"] = (
    "ov1.research_dataset_materialization.v2"
)


def _identifier(value: str) -> str:
    if not has_identifier_content(value):
        raise ValueError("identifier must contain a non-whitespace character")
    return value


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("timestamp must be timezone-aware UTC")
    return value.astimezone(UTC)


def _finite_decimal(value: str) -> str:
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("value must be a finite decimal string") from exc
    if not parsed.is_finite():
        raise ValueError("value must be a finite decimal string")
    if parsed.is_zero():
        return "0"
    canonical = format(parsed, "f")
    if "." in canonical:
        canonical = canonical.rstrip("0").rstrip(".")
    return canonical


def canonical_decimal_string(value: str | int) -> str:
    return _finite_decimal(str(value))


Identifier = Annotated[
    str,
    Field(min_length=1, pattern=_IDENTIFIER_PATTERN),
    AfterValidator(_identifier),
]
Sha256 = Annotated[str, Field(pattern=_SHA256_PATTERN)]
DecimalString = Annotated[
    str,
    Field(pattern=_DECIMAL_PATTERN),
    AfterValidator(_finite_decimal),
]
UTCDateTime = Annotated[
    datetime,
    Field(
        json_schema_extra={
            "pattern": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$"
        }
    ),
    AfterValidator(_utc),
]
type ParameterValue = StrictStr | StrictInt | StrictBool
type TrialRejectionReason = Literal[
    "TRIAL_OUTSIDE_SEARCH_SPACE",
    "TRIAL_BUDGET_EXCEEDED",
    "PLAN_SUPERSEDED",
]


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


def _search_parameter_json_schema(schema: dict[str, Any]) -> None:
    numeric_value = {
        "anyOf": [
            {"type": "integer"},
            {"type": "string", "pattern": _DECIMAL_PATTERN},
        ]
    }
    schema["allOf"] = [
        {
            "if": {
                "properties": {"value_type": {"const": SearchValueType.NUMBER.value}},
                "required": ["value_type"],
            },
            "then": {
                "properties": {
                    "allowed_values": {"items": numeric_value},
                    "fixed_value": {"anyOf": [numeric_value, {"type": "null"}]},
                }
            },
        }
    ]


class ActorType(StrEnum):
    HUMAN = "HUMAN"
    AI = "AI"
    HUMAN_AI_COLLABORATIVE = "HUMAN_AI_COLLABORATIVE"


class HypothesisStatus(StrEnum):
    OPEN = "OPEN"
    REJECTED = "REJECTED"
    CLOSED = "CLOSED"


class ResearchStage(StrEnum):
    HYPOTHESIS = "HYPOTHESIS"
    SANITY = "SANITY"
    DEVELOPMENT = "DEVELOPMENT"
    WALK_FORWARD_VALIDATION = "WALK_FORWARD_VALIDATION"
    TRANSACTION_COST_STRESS = "TRANSACTION_COST_STRESS"
    PARAMETER_STABILITY = "PARAMETER_STABILITY"
    LOCKED_OOS = "LOCKED_OOS"
    BENCHMARK_COMPARISON = "BENCHMARK_COMPARISON"
    PAPER_ELIGIBILITY_REVIEW = "PAPER_ELIGIBILITY_REVIEW"


class EvidenceTier(StrEnum):
    E0 = "E0"
    E1 = "E1"
    E2 = "E2"
    E3 = "E3"
    E4 = "E4"
    E5 = "E5"
    E6 = "E6"
    E7 = "E7"


class CostModelPolicy(StrEnum):
    REQUIRED = "REQUIRED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    NOT_AVAILABLE_BLOCKING = "NOT_AVAILABLE_BLOCKING"
    VERSIONED_REF = "VERSIONED_REF"


class MultiplicityControlState(StrEnum):
    NOT_EVALUATED_YET = "NOT_EVALUATED_YET"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    REQUIRED_LATER = "REQUIRED_LATER"
    COMPLETED = "COMPLETED"


class ComparisonOperator(StrEnum):
    GT = ">"
    GTE = ">="
    LT = "<"
    LTE = "<="
    EQ = "=="


class SearchValueType(StrEnum):
    INTEGER = "integer"
    NUMBER = "number"
    STRING = "string"
    BOOLEAN = "boolean"


class SearchMethod(StrEnum):
    MANUAL = "MANUAL"
    GRID = "GRID"
    RANDOM = "RANDOM"
    OTHER_PREREGISTERED = "OTHER_PREREGISTERED"


class TrialRunStatus(StrEnum):
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class TrialDecision(StrEnum):
    RETAIN = "RETAIN"
    REJECT = "REJECT"
    INVESTIGATE = "INVESTIGATE"
    ELIGIBLE_FOR_NEXT_RESEARCH_GATE = "ELIGIBLE_FOR_NEXT_RESEARCH_GATE"


class TechnicalFailureCategory(StrEnum):
    PROCESS_CRASH = "PROCESS_CRASH"
    IO_INTERRUPTION = "IO_INTERRUPTION"
    RESOURCE_EXHAUSTED = "RESOURCE_EXHAUSTED"
    INVALID_INPUT = "INVALID_INPUT"
    MATERIAL_OUTCOME_PARTIAL = "MATERIAL_OUTCOME_PARTIAL"
    OTHER_DETERMINISTIC = "OTHER_DETERMINISTIC"


class EventType(StrEnum):
    GOVERNANCE_POLICY_REGISTERED = "GOVERNANCE_POLICY_REGISTERED"
    HYPOTHESIS_REGISTERED = "HYPOTHESIS_REGISTERED"
    HYPOTHESIS_CLOSED = "HYPOTHESIS_CLOSED"
    CORRECTION_RECORDED = "CORRECTION_RECORDED"
    PLAN_FROZEN = "PLAN_FROZEN"
    PLAN_SUPERSEDED = "PLAN_SUPERSEDED"
    DATASET_SPEC_REGISTERED = "DATASET_SPEC_REGISTERED"
    DATASET_MATERIALIZED = "DATASET_MATERIALIZED"
    SPLIT_PLAN_FROZEN = "SPLIT_PLAN_FROZEN"
    TRIAL_STARTED = "TRIAL_STARTED"
    TRIAL_GOVERNANCE_REJECTED = "TRIAL_GOVERNANCE_REJECTED"
    TRIAL_COMPLETED = "TRIAL_COMPLETED"
    TRIAL_TECHNICAL_FAILURE = "TRIAL_TECHNICAL_FAILURE"
    TRIAL_CANCELLED = "TRIAL_CANCELLED"
    OOS_LOCKED = "OOS_LOCKED"
    OOS_ACCESSED = "OOS_ACCESSED"
    OOS_CONTAMINATED = "OOS_CONTAMINATED"
    EVIDENCE_ARTIFACT_REGISTERED = "EVIDENCE_ARTIFACT_REGISTERED"
    PROMOTION_EVALUATED = "PROMOTION_EVALUATED"
    PROMOTION_ANCHORED = "PROMOTION_ANCHORED"


CANONICAL_STAGE_ORDER = (
    ResearchStage.HYPOTHESIS,
    ResearchStage.SANITY,
    ResearchStage.DEVELOPMENT,
    ResearchStage.WALK_FORWARD_VALIDATION,
    ResearchStage.TRANSACTION_COST_STRESS,
    ResearchStage.PARAMETER_STABILITY,
    ResearchStage.LOCKED_OOS,
    ResearchStage.BENCHMARK_COMPARISON,
    ResearchStage.PAPER_ELIGIBILITY_REVIEW,
)

STAGE_NA_ALLOWED = frozenset(
    {ResearchStage.WALK_FORWARD_VALIDATION, ResearchStage.PARAMETER_STABILITY}
)


class LedgerTrustLevel(StrEnum):
    LOCAL_INTEGRITY_VERIFIED = "LOCAL_INTEGRITY_VERIFIED"
    EXTERNAL_MONOTONIC_ANCHOR_VERIFIED = "EXTERNAL_MONOTONIC_ANCHOR_VERIFIED"
    ROLLBACK_PROTECTION_UNAVAILABLE = "ROLLBACK_PROTECTION_UNAVAILABLE"


class EvidenceArtifactType(StrEnum):
    SOURCE_RAW_DATA = "SOURCE_RAW_DATA"
    TRIAL_RESULT = "TRIAL_RESULT"
    BASELINE_COMPARISON = "BASELINE_COMPARISON"
    OOS_ACCESS = "OOS_ACCESS"
    TECHNICAL_FAILURE = "TECHNICAL_FAILURE"
    OTHER = "OTHER"


class EvidenceProvenance(StrEnum):
    SYNTHETIC_TEST = "SYNTHETIC_TEST"
    REAL_RESEARCH = "REAL_RESEARCH"
    UNKNOWN_UNVERIFIED = "UNKNOWN_UNVERIFIED"


class CanonicalVenue(StrEnum):
    DERIBIT = "DERIBIT"


class CanonicalProductFamily(StrEnum):
    BTC_LINEAR_USDC_OPTIONS = "BTC_LINEAR_USDC_OPTIONS"
    BTC_LINEAR_USDC_DERIVATIVES = "BTC_LINEAR_USDC_DERIVATIVES"


_VENUE_ALIASES = {
    "DERIBIT": CanonicalVenue.DERIBIT,
    "Deribit": CanonicalVenue.DERIBIT,
    "deribit": CanonicalVenue.DERIBIT,
    "synthetic-deribit": CanonicalVenue.DERIBIT,
}
_PRODUCT_FAMILY_ALIASES = {
    "BTC Linear USDC Options": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "btc linear usdc options": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "BTC_LINEAR_USDC_OPTIONS": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "btc_linear_usdc_options": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "BTC_USDC": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "btc_usdc": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "BTC_USDC_OPTIONS": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "btc_usdc_options": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "BTC-USDC-OPTIONS": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "btc-usdc-options": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "BTC USDC Linear Options": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "btc usdc linear options": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "BTC Options Linear USDC": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "btc options linear usdc": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "synthetic-btc-options": CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS,
    "BTC_LINEAR_USDC_DERIVATIVES": CanonicalProductFamily.BTC_LINEAR_USDC_DERIVATIVES,
}


def canonical_venue_id(value: str) -> CanonicalVenue:
    try:
        return _VENUE_ALIASES[value]
    except KeyError as exc:
        raise ValueError(f"unsupported research venue identifier: {value!r}") from exc


def canonical_product_family_id(value: str) -> CanonicalProductFamily:
    try:
        return _PRODUCT_FAMILY_ALIASES[value]
    except KeyError as exc:
        raise ValueError(f"unsupported research product-family identifier: {value!r}") from exc


def canonical_json(value: Any) -> str:
    """Serialize JSON-compatible values deterministically for identity and hashes."""
    value = _json_compatible(value)
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _json_compatible(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return _json_compatible(value.model_dump(mode="python"))
    if isinstance(value, datetime):
        return _utc(value).isoformat(timespec="microseconds").replace("+00:00", "Z")
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("nonfinite decimal cannot be serialized")
        return format(value, "f")
    if isinstance(value, dict):
        return {str(key): _json_compatible(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_compatible(item) for item in value]
    return value


def content_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class TimeRange(ContractModel):
    start_utc: UTCDateTime
    end_utc: UTCDateTime

    @model_validator(mode="after")
    def ordered(self) -> TimeRange:
        if self.start_utc >= self.end_utc:
            raise ValueError("time range start_utc must be before end_utc")
        return self


class Hypothesis(ContractModel):
    hypothesis_id: Identifier
    title: Identifier
    statement: StrictStr
    mechanism_rationale: StrictStr
    expected_observable_effect: StrictStr
    falsification_conditions: tuple[StrictStr, ...] = Field(min_length=1)
    known_failure_modes: tuple[StrictStr, ...] = Field(min_length=1)
    strategy_model_family: Identifier | None = None
    created_at_utc: UTCDateTime
    created_by_actor_type: ActorType
    parent_hypothesis_id: Identifier | None = None
    multiplicity_root_hypothesis_id: Identifier
    status: HypothesisStatus = HypothesisStatus.OPEN
    source_references: tuple[Identifier, ...] = ()
    notes: StrictStr = ""


class SearchParameter(ContractModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        validate_default=True,
        json_schema_extra=_search_parameter_json_schema,
    )

    name: Identifier
    value_type: SearchValueType
    allowed_values: tuple[ParameterValue, ...] = ()
    minimum: DecimalString | None = None
    maximum: DecimalString | None = None
    fixed_value: ParameterValue | None = None
    conditional_on: dict[Identifier, ParameterValue] | None = None
    distribution: Identifier | None = None
    search_method: SearchMethod = SearchMethod.MANUAL
    maximum_evaluations: StrictInt | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def valid_domain(self) -> SearchParameter:
        if self.fixed_value is not None and (
            self.allowed_values or self.minimum is not None or self.maximum is not None
        ):
            raise ValueError("fixed_value cannot be combined with a range or allowed_values")
        if (
            self.fixed_value is None
            and not self.allowed_values
            and (self.minimum is None or self.maximum is None)
        ):
            raise ValueError("search parameter requires fixed_value, allowed_values, or a range")
        if (self.minimum is None) != (self.maximum is None):
            raise ValueError("minimum and maximum must be supplied together")
        if self.minimum is not None and Decimal(self.minimum) > Decimal(self.maximum or "0"):
            raise ValueError("minimum cannot exceed maximum")
        if self.minimum is not None and self.value_type not in {
            SearchValueType.INTEGER,
            SearchValueType.NUMBER,
        }:
            raise ValueError("numeric ranges require an integer or number parameter")
        if self.distribution is not None and self.value_type not in {
            SearchValueType.INTEGER,
            SearchValueType.NUMBER,
        }:
            raise ValueError("distribution is supported only for numeric parameters")
        if (
            self.value_type == SearchValueType.INTEGER
            and self.minimum is not None
            and (
                Decimal(self.minimum) != Decimal(self.minimum).to_integral_value()
                or Decimal(self.maximum or "0") != Decimal(self.maximum or "0").to_integral_value()
            )
        ):
            raise ValueError("integer parameter bounds must be integers")
        values = (
            *self.allowed_values,
            *((self.fixed_value,) if self.fixed_value is not None else ()),
        )
        for value in values:
            if self.value_type == SearchValueType.BOOLEAN and not isinstance(value, bool):
                raise ValueError("boolean search parameters require boolean values")
            if self.value_type == SearchValueType.INTEGER and (
                isinstance(value, bool) or not isinstance(value, int)
            ):
                raise ValueError("integer search parameters require integer values")
            if self.value_type == SearchValueType.NUMBER and (
                isinstance(value, bool)
                or not isinstance(value, (int, str))
                or not _is_decimal(value)
            ):
                raise ValueError(
                    "number search parameters require finite numeric strings or integers"
                )
            if (
                self.value_type == SearchValueType.NUMBER
                and isinstance(value, str)
                and canonical_decimal_string(value) != value
            ):
                raise ValueError("numeric search values must use canonical decimal serialization")
            if self.value_type == SearchValueType.STRING and not isinstance(value, str):
                raise ValueError("string search parameters require string values")
        return self


def _is_decimal(value: int | str) -> bool:
    try:
        return Decimal(str(value)).is_finite()
    except InvalidOperation:
        return False


def _parameter_accepts_value(parameter: SearchParameter, value: ParameterValue) -> bool:
    if parameter.value_type == SearchValueType.BOOLEAN:
        return (
            isinstance(value, bool)
            and (parameter.fixed_value is None or parameter.fixed_value == value)
            and (not parameter.allowed_values or value in parameter.allowed_values)
        )
    if parameter.value_type == SearchValueType.INTEGER:
        return (
            isinstance(value, int)
            and not isinstance(value, bool)
            and (parameter.fixed_value is None or parameter.fixed_value == value)
            and (not parameter.allowed_values or value in parameter.allowed_values)
            and (
                parameter.minimum is None
                or Decimal(parameter.minimum) <= value <= Decimal(parameter.maximum or "0")
            )
        )
    if parameter.value_type == SearchValueType.STRING:
        return (
            isinstance(value, str)
            and (parameter.fixed_value is None or parameter.fixed_value == value)
            and (not parameter.allowed_values or value in parameter.allowed_values)
        )
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return False
    if isinstance(value, str) and canonical_decimal_string(value) != value:
        return False
    numeric = Decimal(str(value))
    return (
        (parameter.fixed_value is None or numeric == Decimal(str(parameter.fixed_value)))
        and (
            not parameter.allowed_values
            or any(numeric == Decimal(str(allowed)) for allowed in parameter.allowed_values)
        )
        and (
            parameter.minimum is None
            or Decimal(parameter.minimum) <= numeric <= Decimal(parameter.maximum or "0")
        )
    )


class BaselineRequirement(ContractModel):
    baseline_id: Identifier
    required: StrictBool = True
    rationale: StrictStr = ""


class AcceptanceCriterion(ContractModel):
    metric_name: Identifier
    operator: ComparisonOperator
    threshold: DecimalString
    unit: Identifier
    evaluation_scope: Identifier
    required: StrictBool = True


class BaselineComparison(ContractModel):
    baseline_id: Identifier
    evidence_ref: Identifier
    metrics_hash: Sha256
    dataset_id: Identifier | None = None
    split_plan_id: Identifier | None = None
    plan_id: Identifier | None = None
    trial_family_id: Identifier | None = None
    cost_model_ref: Identifier | None = None


class StageNotApplicable(ContractModel):
    stage: ResearchStage
    policy_id: Identifier
    rationale: Identifier


class ExperimentPlan(ContractModel):
    plan_id: Identifier
    hypothesis_id: Identifier
    plan_version: StrictInt = Field(ge=1)
    created_at_utc: UTCDateTime
    frozen_at_utc: UTCDateTime
    dataset_spec_id: Identifier
    split_plan_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    trial_family_id: Identifier
    multiplicity_root_hypothesis_id: Identifier
    search_space: tuple[SearchParameter, ...] = Field(min_length=1)
    maximum_trial_budget: StrictInt = Field(ge=1)
    baseline_requirements: tuple[BaselineRequirement, ...]
    cost_model_policy: CostModelPolicy
    cost_model_ref: Identifier | None = None
    economic_claim: StrictBool = True
    metrics: tuple[Identifier, ...] = Field(min_length=1)
    acceptance_criteria: tuple[AcceptanceCriterion, ...] = Field(min_length=1)
    failure_modes: tuple[StrictStr, ...] = Field(min_length=1)
    randomness_policy: Identifier
    intended_stages: tuple[ResearchStage, ...] = Field(min_length=1)
    not_applicable_stage_policies: tuple[StageNotApplicable, ...] = ()
    locked_oos_intended: StrictBool
    multiple_testing_family_id: Identifier
    code_commit_expectation: Identifier
    config_hash_expectation: Sha256
    require_clean_tree_for_promotion: StrictBool = True
    notes: StrictStr = ""

    @model_validator(mode="after")
    def consistent_plan(self) -> ExperimentPlan:
        if self.frozen_at_utc < self.created_at_utc:
            raise ValueError("plan cannot be frozen before it was created")
        names = [param.name for param in self.search_space]
        if len(names) != len(set(names)):
            raise ValueError("search-space parameter names must be unique")
        if len(self.metrics) != len(set(self.metrics)):
            raise ValueError("preregistered metric names must be unique")
        for parameter in self.search_space:
            if (
                parameter.maximum_evaluations is not None
                and parameter.maximum_evaluations > self.maximum_trial_budget
            ):
                raise ValueError("parameter evaluation maximum cannot exceed the plan trial budget")
            if parameter.conditional_on:
                unknown = set(parameter.conditional_on) - set(names)
                if unknown:
                    raise ValueError(
                        f"conditional parameter references unknown names: {sorted(unknown)}"
                    )
                if parameter.name in parameter.conditional_on:
                    raise ValueError("a search parameter cannot condition its own activation")
                parents = {item.name: item for item in self.search_space}
                for parent_name, expected_value in parameter.conditional_on.items():
                    if not _parameter_accepts_value(parents[parent_name], expected_value):
                        raise ValueError(
                            f"conditional value for {parent_name} is outside its frozen domain"
                        )
        baseline_ids = [baseline.baseline_id for baseline in self.baseline_requirements]
        if len(baseline_ids) != len(set(baseline_ids)):
            raise ValueError("baseline requirement IDs must be unique")
        criteria = [criterion.metric_name for criterion in self.acceptance_criteria]
        if len(criteria) != len(set(criteria)):
            raise ValueError("acceptance criteria metric names must be unique")
        if not set(criteria).issubset(self.metrics):
            raise ValueError("acceptance criteria must refer to preregistered metrics")
        if self.economic_claim and self.cost_model_policy == CostModelPolicy.NOT_APPLICABLE:
            raise ValueError("economic claims cannot mark cost model NOT_APPLICABLE")
        if self.economic_claim and not any(
            baseline.required for baseline in self.baseline_requirements
        ):
            raise ValueError("economic plans must preregister at least one required baseline")
        if self.cost_model_policy == CostModelPolicy.VERSIONED_REF and not self.cost_model_ref:
            raise ValueError("VERSIONED_REF cost policy requires cost_model_ref")
        stage_indexes = [CANONICAL_STAGE_ORDER.index(stage) for stage in self.intended_stages]
        if stage_indexes != sorted(set(stage_indexes)):
            raise ValueError("intended stages must follow canonical research-stage order")
        if set(self.intended_stages) & {ResearchStage.HYPOTHESIS, ResearchStage.SANITY}:
            raise ValueError(
                "HYPOTHESIS and SANITY are derived governance stages, not trial stages"
            )
        not_applicable = [item.stage for item in self.not_applicable_stage_policies]
        if len(not_applicable) != len(set(not_applicable)):
            raise ValueError("NOT_APPLICABLE stage policies must be unique")
        if set(not_applicable) & set(self.intended_stages):
            raise ValueError("a stage cannot be both intended and NOT_APPLICABLE")
        if set(not_applicable) - STAGE_NA_ALLOWED:
            raise ValueError(
                "NOT_APPLICABLE is permitted only for walk-forward validation "
                "and parameter stability"
            )
        return self

    @property
    def plan_hash(self) -> str:
        return content_hash(self)


class DatasetSpec(ContractModel):
    dataset_spec_id: Identifier
    venue: Identifier = Field(json_schema_extra={"enum": list(_VENUE_ALIASES)})
    product_scope: Identifier = Field(json_schema_extra={"enum": list(_PRODUCT_FAMILY_ALIASES)})
    venue_product_scope: Identifier
    instrument_selection_rule: StrictStr
    time_range: TimeRange
    causal_timestamp_requirements: tuple[Identifier, ...] = Field(min_length=1)
    raw_source_classes: tuple[Identifier, ...] = Field(min_length=1)
    normalization_version_intent: Identifier
    split_intent: Identifier
    created_at_utc: UTCDateTime
    notes: StrictStr = ""

    @field_validator("venue")
    @classmethod
    def supported_venue(cls, value: str) -> str:
        canonical_venue_id(value)
        return value

    @field_validator("product_scope")
    @classmethod
    def supported_product_family(cls, value: str) -> str:
        canonical_product_family_id(value)
        return value

    @property
    def canonical_scope_id(self) -> str:
        return content_hash(
            {
                "venue": canonical_venue_id(self.venue),
                "product_scope": canonical_product_family_id(self.product_scope),
                "instrument_selection_rule": self.instrument_selection_rule,
            }
        )

    @property
    def canonical_market_product_scope_id(self) -> str:
        """Stable contamination scope that cannot be narrowed by relabeling instruments."""
        return content_hash(
            {
                "venue": canonical_venue_id(self.venue),
                "product_family": canonical_product_family_id(self.product_scope),
            }
        )


class MaterializedRawArtifact(ContractModel):
    artifact_id: Identifier
    sha256: Sha256
    first_record_sequence: StrictInt = Field(ge=1)
    last_record_sequence: StrictInt = Field(ge=1)
    record_count: StrictInt = Field(ge=1)

    @model_validator(mode="after")
    def sequence_bounds_match_count(self) -> MaterializedRawArtifact:
        if self.last_record_sequence < self.first_record_sequence:
            raise ValueError("raw artifact sequence bounds are reversed")
        if self.record_count != self.last_record_sequence - self.first_record_sequence + 1:
            raise ValueError("raw artifact sequence bounds do not match its record count")
        return self


class MaterializedSessionTimeBounds(ContractModel):
    start_utc: UTCDateTime
    end_utc: UTCDateTime

    @model_validator(mode="after")
    def ordered(self) -> MaterializedSessionTimeBounds:
        if self.start_utc > self.end_utc:
            raise ValueError("session time bounds are reversed")
        return self


class MaterializedDatasetSession(ContractModel):
    """One sealed source session; sequence and continuity remain session-local."""

    capture_session_id: Identifier
    source_identity: Sha256
    venue: CanonicalVenue
    product_family: CanonicalProductFamily
    capture_config_hash: Sha256
    capture_manifest_sha256: Sha256
    capture_manifest_file_sha256: Sha256
    session_manifest_sha256: Sha256
    session_manifest_file_sha256: Sha256
    raw_artifacts: tuple[MaterializedRawArtifact, ...] = Field(min_length=1)
    raw_record_count: StrictInt = Field(ge=1)
    normalized_artifact_id: Identifier
    normalized_artifact_sha256: Sha256
    normalized_record_count: StrictInt = Field(ge=1)
    time_bounds: MaterializedSessionTimeBounds
    normalized_schema_version: Identifier
    normalization_version: Identifier
    transformation_version: Identifier
    instrument_ids: tuple[Identifier, ...] = ()
    source_methods: tuple[Identifier, ...] = Field(min_length=1)
    source_channels: tuple[Identifier, ...] = ()
    gap_count: StrictInt = Field(ge=0)
    unknown_gap_count: StrictInt = Field(ge=0)
    disconnect_count: StrictInt = Field(ge=0)
    reconnect_count: StrictInt = Field(ge=0)

    @model_validator(mode="after")
    def source_summary_is_consistent(self) -> MaterializedDatasetSession:
        artifact_ids = tuple(item.artifact_id for item in self.raw_artifacts)
        if len(set(artifact_ids)) != len(artifact_ids):
            raise ValueError("session raw artifact IDs must be unique")
        expected_sequence = 1
        for artifact in self.raw_artifacts:
            if artifact.first_record_sequence != expected_sequence:
                raise ValueError("session raw artifact sequence ranges must be contiguous")
            expected_sequence = artifact.last_record_sequence + 1
        if expected_sequence - 1 != self.raw_record_count:
            raise ValueError("session raw artifacts do not cover its complete sequence")
        if tuple(sorted(set(self.instrument_ids))) != self.instrument_ids:
            raise ValueError("session instrument IDs must be unique and sorted")
        if tuple(sorted(set(self.source_methods))) != self.source_methods:
            raise ValueError("session source methods must be unique and sorted")
        if tuple(sorted(set(self.source_channels))) != self.source_channels:
            raise ValueError("session source channels must be unique and sorted")
        if self.unknown_gap_count > self.gap_count:
            raise ValueError("unknown gap count cannot exceed the total gap count")
        if self.reconnect_count > self.disconnect_count:
            raise ValueError("reconnect count cannot exceed disconnect count")
        expected_source_identity = content_hash(
            {
                "capture_session_id": self.capture_session_id,
                "capture_manifest_sha256": self.capture_manifest_sha256,
                "raw_artifacts": [
                    {
                        "artifact_id": artifact.artifact_id,
                        "sha256": artifact.sha256,
                        "record_count": artifact.record_count,
                    }
                    for artifact in self.raw_artifacts
                ],
                "causal_contract_version": self.transformation_version,
                "normalized_sha256": self.normalized_artifact_sha256,
            }
        )
        if self.source_identity != expected_source_identity:
            raise ValueError(
                "session source identity does not match its verified constituent hashes"
            )
        return self


class MaterializedDatasetTemporalGap(ContractModel):
    """Uncovered interval between adjacent source-session coverage bounds."""

    after_session_id: Identifier
    before_session_id: Identifier
    start_utc: UTCDateTime
    end_utc: UTCDateTime

    @model_validator(mode="after")
    def positive_gap(self) -> MaterializedDatasetTemporalGap:
        if self.start_utc >= self.end_utc:
            raise ValueError("temporal gap must have positive duration")
        return self


class MaterializedDataset(ContractModel):
    dataset_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    dataset_spec_id: Identifier
    schema_version: Identifier
    source_artifact_ids: tuple[Identifier, ...] = Field(min_length=1)
    artifact_hashes: tuple[Sha256, ...] = Field(min_length=1)
    time_range: TimeRange
    partition_ids: tuple[Identifier, ...] = Field(min_length=1)
    normalization_version: Identifier
    transformation_version: Identifier
    created_at_utc: UTCDateTime
    materialization_version: Literal[
        "ov1.research_dataset_materialization.v1",
        "ov1.research_dataset_materialization.v2",
    ] = MATERIALIZATION_VERSION_V1
    canonical_venue: CanonicalVenue | None = None
    canonical_product_family: CanonicalProductFamily | None = None
    canonical_scope_id: Sha256 | None = None
    canonical_market_product_scope_id: Sha256 | None = None
    raw_source_classes: tuple[Identifier, ...] = ()
    causal_timestamp_requirements: tuple[Identifier, ...] = ()
    constituent_sessions: tuple[MaterializedDatasetSession, ...] = ()
    temporal_gaps: tuple[MaterializedDatasetTemporalGap, ...] = ()

    @model_validator(mode="after")
    def content_addressed(self) -> MaterializedDataset:
        if len(self.source_artifact_ids) != len(self.artifact_hashes):
            raise ValueError("each source artifact must have one content hash")
        if len(set(self.source_artifact_ids)) != len(self.source_artifact_ids):
            raise ValueError("source artifact IDs must be unique")
        if len(set(self.partition_ids)) != len(self.partition_ids):
            raise ValueError("partition IDs must be unique")
        if self.materialization_version == MATERIALIZATION_VERSION_V1:
            if any(
                (
                    self.canonical_venue is not None,
                    self.canonical_product_family is not None,
                    self.canonical_scope_id is not None,
                    self.canonical_market_product_scope_id is not None,
                    bool(self.raw_source_classes),
                    bool(self.causal_timestamp_requirements),
                    bool(self.constituent_sessions),
                    bool(self.temporal_gaps),
                )
            ):
                raise ValueError("v1 materialization cannot carry v2 composite fields")
        else:
            self._validate_composite_v2()
        if self.dataset_id != f"sha256:{self.manifest_hash}":
            raise ValueError("dataset_id must be the SHA-256 identity of its manifest fields")
        return self

    def _validate_composite_v2(self) -> None:
        if (
            self.canonical_venue is None
            or self.canonical_product_family is None
            or self.canonical_scope_id is None
            or self.canonical_market_product_scope_id is None
            or not self.raw_source_classes
            or not self.causal_timestamp_requirements
            or not self.constituent_sessions
        ):
            raise ValueError("v2 materialization requires scope and constituent session identity")
        if self.canonical_product_family != CanonicalProductFamily.BTC_LINEAR_USDC_DERIVATIVES:
            raise ValueError("v2 composite materialization currently supports derivatives only")
        if self.canonical_venue != CanonicalVenue.DERIBIT:
            raise ValueError("v2 derivative materialization currently supports DERIBIT only")
        if tuple(sorted(set(self.raw_source_classes))) != self.raw_source_classes:
            raise ValueError("raw source classes must be unique and sorted")
        if (
            tuple(sorted(set(self.causal_timestamp_requirements)))
            != self.causal_timestamp_requirements
        ):
            raise ValueError("causal timestamp requirements must be unique and sorted")
        if "available_to_strategy_time" not in self.causal_timestamp_requirements:
            raise ValueError("v2 materialization requires causal availability timestamps")

        session_ids = tuple(item.capture_session_id for item in self.constituent_sessions)
        source_ids = tuple(item.source_identity for item in self.constituent_sessions)
        if len(set(session_ids)) != len(session_ids) or len(set(source_ids)) != len(source_ids):
            raise ValueError("composite constituent session identities must be unique")
        expected_order = tuple(
            sorted(
                self.constituent_sessions,
                key=lambda item: (item.time_bounds.start_utc, item.capture_session_id),
            )
        )
        if self.constituent_sessions != expected_order:
            raise ValueError("composite sessions are not in canonical temporal order")

        for previous, following in zip(
            self.constituent_sessions, self.constituent_sessions[1:], strict=False
        ):
            if previous.time_bounds.end_utc > following.time_bounds.start_utc:
                raise ValueError("composite constituent temporal coverage overlaps")
        if self.time_range.start_utc != self.constituent_sessions[0].time_bounds.start_utc:
            raise ValueError("composite start does not match its first constituent")
        if self.time_range.end_utc != self.constituent_sessions[-1].time_bounds.end_utc:
            raise ValueError("composite end does not match its last constituent")

        for session in self.constituent_sessions:
            if (
                session.venue != self.canonical_venue
                or session.product_family != self.canonical_product_family
                or session.normalized_schema_version != self.schema_version
                or session.normalization_version != self.normalization_version
                or session.transformation_version != self.transformation_version
            ):
                raise ValueError("composite constituent metadata conflicts with dataset scope")

        expected_gaps = tuple(
            MaterializedDatasetTemporalGap(
                after_session_id=previous.capture_session_id,
                before_session_id=following.capture_session_id,
                start_utc=previous.time_bounds.end_utc,
                end_utc=following.time_bounds.start_utc,
            )
            for previous, following in zip(
                self.constituent_sessions,
                self.constituent_sessions[1:],
                strict=False,
            )
            if previous.time_bounds.end_utc < following.time_bounds.start_utc
        )
        if self.temporal_gaps != expected_gaps:
            raise ValueError("composite temporal gaps do not match constituent coverage")

        expected_artifacts: list[tuple[str, str]] = []
        expected_partitions: list[str] = []
        for session in self.constituent_sessions:
            prefix = f"session:{session.capture_session_id}"
            expected_partitions.append(prefix)
            expected_artifacts.extend(
                (f"{prefix}:raw:{artifact.artifact_id}", artifact.sha256)
                for artifact in session.raw_artifacts
            )
            expected_artifacts.extend(
                (
                    (
                        f"{prefix}:normalized:{session.normalized_artifact_id}",
                        session.normalized_artifact_sha256,
                    ),
                    (f"{prefix}:capture-manifest", session.capture_manifest_file_sha256),
                    (f"{prefix}:session-manifest", session.session_manifest_file_sha256),
                )
            )
        if self.source_artifact_ids != tuple(item[0] for item in expected_artifacts):
            raise ValueError("composite source artifact IDs do not match its constituents")
        if self.artifact_hashes != tuple(item[1] for item in expected_artifacts):
            raise ValueError("composite source hashes do not match its constituents")
        if self.partition_ids != tuple(expected_partitions):
            raise ValueError("composite partitions must preserve constituent session boundaries")

        raw_hashes = [
            artifact.sha256
            for session in self.constituent_sessions
            for artifact in session.raw_artifacts
        ]
        normalized_hashes = [item.normalized_artifact_sha256 for item in self.constituent_sessions]
        if len(raw_hashes) != len(set(raw_hashes)) or len(normalized_hashes) != len(
            set(normalized_hashes)
        ):
            raise ValueError("composite constituent source artifacts must not be duplicated")

    @property
    def manifest_hash(self) -> str:
        return self.identity_for(self.model_dump(mode="python"))

    @classmethod
    def identity_for(cls, fields: dict[str, Any]) -> str:
        payload: dict[str, Any] = {
            "dataset_spec_id": fields["dataset_spec_id"],
            "schema_version": fields["schema_version"],
            "source_artifact_ids": fields["source_artifact_ids"],
            "artifact_hashes": fields["artifact_hashes"],
            "time_range": fields["time_range"],
            "partition_ids": fields["partition_ids"],
            "normalization_version": fields["normalization_version"],
            "transformation_version": fields["transformation_version"],
        }
        if (
            fields.get("materialization_version", MATERIALIZATION_VERSION_V1)
            == MATERIALIZATION_VERSION_V2
        ):
            payload.update(
                {
                    "materialization_version": MATERIALIZATION_VERSION_V2,
                    "canonical_venue": fields["canonical_venue"],
                    "canonical_product_family": fields["canonical_product_family"],
                    "canonical_scope_id": fields["canonical_scope_id"],
                    "canonical_market_product_scope_id": fields[
                        "canonical_market_product_scope_id"
                    ],
                    "raw_source_classes": fields["raw_source_classes"],
                    "causal_timestamp_requirements": fields["causal_timestamp_requirements"],
                    "constituent_sessions": fields["constituent_sessions"],
                    "temporal_gaps": fields["temporal_gaps"],
                }
            )
        return content_hash(payload)


class SplitFold(ContractModel):
    fold_id: Identifier
    development: TimeRange
    validation: TimeRange

    @model_validator(mode="after")
    def chronological(self) -> SplitFold:
        if self.development.end_utc > self.validation.start_utc:
            raise ValueError("fold development and validation ranges overlap or are out of order")
        return self


class SplitPlan(ContractModel):
    split_plan_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    frozen_at_utc: UTCDateTime
    s2_quarantine_id: Identifier
    s2_quarantine_record_sha256: Sha256
    development: TimeRange
    validation: TimeRange
    locked_oos: TimeRange
    purge_window_seconds: StrictInt = Field(ge=0)
    embargo_window_seconds: StrictInt = Field(ge=0)
    walk_forward_folds: tuple[SplitFold, ...] = ()
    causal_ordering: StrictBool = True
    timezone: Literal["UTC"] = "UTC"
    oos_segment_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]

    @model_validator(mode="after")
    def ranges_are_chronological(self) -> SplitPlan:
        if not self.causal_ordering:
            raise ValueError("split plan must enforce causal ordering")
        if self.s2_quarantine_id != S2_QUARANTINE_ID:
            raise ValueError("split plan must bind the current S2 engineering quarantine")
        if self.s2_quarantine_record_sha256 != S2_QUARANTINE_RECORD_SHA256:
            raise ValueError("split plan S2 quarantine record hash is missing or invalid")
        if self.development.end_utc > self.validation.start_utc:
            raise ValueError("development and validation ranges overlap or are out of order")
        if self.validation.end_utc > self.locked_oos.start_utc:
            raise ValueError("validation and locked-OOS ranges overlap or are out of order")
        ids = [fold.fold_id for fold in self.walk_forward_folds]
        if len(ids) != len(set(ids)):
            raise ValueError("walk-forward fold IDs must be unique")
        intervals = [
            (self.development.start_utc, self.development.end_utc),
            (self.validation.start_utc, self.validation.end_utc),
            (self.locked_oos.start_utc, self.locked_oos.end_utc),
        ]
        for fold in self.walk_forward_folds:
            intervals.extend(
                (
                    (fold.development.start_utc, fold.development.end_utc),
                    (fold.validation.start_utc, fold.validation.end_utc),
                )
            )
        validate_split_dependency_ranges(
            tuple(intervals),
            purge_window_seconds=self.purge_window_seconds,
            embargo_window_seconds=self.embargo_window_seconds,
        )
        if self.oos_segment_id != f"sha256:{content_hash(self.locked_oos)}":
            raise ValueError("OOS segment identity must be derived from its exact UTC range")
        if self.split_plan_id != f"sha256:{self.split_hash}":
            raise ValueError("split_plan_id must match the deterministic split hash")
        return self

    @property
    def split_hash(self) -> str:
        return content_hash(
            {
                "development": self.development,
                "validation": self.validation,
                "locked_oos": self.locked_oos,
                "s2_quarantine_id": self.s2_quarantine_id,
                "s2_quarantine_record_sha256": self.s2_quarantine_record_sha256,
                "purge_window_seconds": self.purge_window_seconds,
                "embargo_window_seconds": self.embargo_window_seconds,
                "walk_forward_folds": self.walk_forward_folds,
                "causal_ordering": self.causal_ordering,
                "timezone": self.timezone,
                "oos_segment_id": self.oos_segment_id,
            }
        )


class TrialStarted(ContractModel):
    trial_id: Identifier
    trial_family_id: Identifier
    multiple_testing_family_id: Identifier
    trial_sequence_number: StrictInt = Field(ge=1)
    hypothesis_id: Identifier
    multiplicity_root_hypothesis_id: Identifier
    plan_id: Identifier
    plan_version: StrictInt = Field(ge=1)
    plan_hash: Sha256
    dataset_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    split_plan_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    code_commit: Annotated[str, Field(pattern=r"^[0-9a-f]{40,64}$")]
    branch_ref: Identifier
    repository_dirty: StrictBool
    config_hash: Sha256
    model_versions: dict[Identifier, Identifier] = Field(default_factory=dict)
    strategy_versions: dict[Identifier, Identifier] = Field(default_factory=dict)
    cost_model_policy: CostModelPolicy
    cost_model_ref: Identifier | None = None
    parameters: dict[Identifier, ParameterValue]
    random_seed: Identifier
    started_at_utc: UTCDateTime
    actor_type: ActorType
    validation_stage: ResearchStage
    runtime_versions: dict[Identifier, Identifier] = Field(min_length=1)


class TrialGovernanceRejected(ContractModel):
    trial_id: Identifier
    trial_family_id: Identifier
    multiple_testing_family_id: Identifier
    trial_sequence_number: StrictInt = Field(ge=1)
    hypothesis_id: Identifier
    multiplicity_root_hypothesis_id: Identifier
    plan_id: Identifier
    plan_version: StrictInt = Field(ge=1)
    plan_hash: Sha256
    dataset_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    split_plan_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    code_commit: Annotated[str, Field(pattern=r"^[0-9a-f]{40,64}$")]
    branch_ref: Identifier
    repository_dirty: StrictBool
    config_hash: Sha256
    cost_model_ref: Identifier | None = None
    random_seed: Identifier
    validation_stage: ResearchStage
    parameters: dict[Identifier, ParameterValue]
    actor_type: ActorType
    attempted_at_utc: UTCDateTime
    rejection_reason: TrialRejectionReason
    material_result_inspected: StrictBool = False
    metrics: dict[Identifier, DecimalString] = Field(default_factory=dict)

    @model_validator(mode="after")
    def result_inspection_is_explicit(self) -> TrialGovernanceRejected:
        if self.metrics and not self.material_result_inspected:
            raise ValueError("rejected-candidate metrics require material_result_inspected=true")
        if self.material_result_inspected and not self.metrics:
            raise ValueError("an inspected rejected candidate must retain its observed metrics")
        return self


class TrialResult(ContractModel):
    trial_id: Identifier
    completed_at_utc: UTCDateTime
    run_status: TrialRunStatus
    metrics: dict[Identifier, DecimalString]
    criteria_results: dict[Identifier, StrictBool] = Field(default_factory=dict)
    baseline_comparisons: tuple[BaselineComparison, ...] = ()
    evidence_refs: tuple[Identifier, ...] = ()
    material_result_inspected: StrictBool = True
    failure_reason: StrictStr | None = None
    decision: TrialDecision
    multiple_testing_controls: dict[Identifier, MultiplicityControlState] = Field(
        default_factory=dict
    )
    selected_from_trial_ids: tuple[Identifier, ...] = ()

    @model_validator(mode="after")
    def inspected_metrics_are_countable(self) -> TrialResult:
        if self.metrics and not self.material_result_inspected:
            raise ValueError("metrics cannot be stored while claiming the result was uninspected")
        return self


class TrialTechnicalFailure(ContractModel):
    trial_id: Identifier
    failed_at_utc: UTCDateTime
    failure_reason: Identifier
    failure_category: TechnicalFailureCategory
    technical_evidence_refs: tuple[Identifier, ...] = Field(min_length=1)
    material_outcome_observed_or_used: StrictBool = False

    @model_validator(mode="after")
    def partial_outcome_is_explicit(self) -> TrialTechnicalFailure:
        if (
            self.failure_category == TechnicalFailureCategory.MATERIAL_OUTCOME_PARTIAL
            and not self.material_outcome_observed_or_used
        ):
            raise ValueError("partial material outcome category cannot claim no outcome")
        return self


class GovernancePolicySnapshot(ContractModel):
    registered_at_utc: UTCDateTime
    baseline_registry: tuple[Identifier, ...] | None
    config_hash: Sha256
    require_clean_tree_for_promotion: StrictBool
    canonical_stage_order: tuple[ResearchStage, ...] = CANONICAL_STAGE_ORDER
    external_anchor_required: StrictBool = True

    @model_validator(mode="after")
    def immutable_policy_identity(self) -> GovernancePolicySnapshot:
        if self.canonical_stage_order != CANONICAL_STAGE_ORDER:
            raise ValueError("canonical stage order cannot be changed by a policy snapshot")
        if not self.external_anchor_required:
            raise ValueError("promotion must require an external monotonic ledger anchor")
        if self.baseline_registry is not None and (
            not self.baseline_registry
            or len(self.baseline_registry) != len(set(self.baseline_registry))
        ):
            raise ValueError("baseline registry must be nonempty and unique when configured")
        return self


class EvidenceArtifact(ContractModel):
    evidence_id: Identifier
    artifact_type: EvidenceArtifactType
    artifact_uri: Identifier
    content_hash: Sha256
    created_at_utc: UTCDateTime
    producer_trial_id: Identifier | None = None
    producer_event_id: Identifier | None = None
    lock_id: Sha256 | None = None
    baseline_id: Identifier | None = None
    code_commit: Annotated[str, Field(pattern=r"^[0-9a-f]{40,64}$")]
    config_hash: Sha256
    dataset_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    split_plan_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    plan_id: Identifier
    synthetic: StrictBool
    notes: StrictStr = ""


class ExternalLedgerAnchor(ContractModel):
    ledger_id: Identifier
    sequence: StrictInt = Field(ge=0)
    head_hash: Sha256
    anchored_at_utc: UTCDateTime
    provider_id: Identifier
    witness_id: Identifier
    receipt_ref: Identifier
    verification_status: Literal["VERIFIED"] = "VERIFIED"


class PromotionAnchorReceipt(ContractModel):
    decision_id: Identifier
    anchor: ExternalLedgerAnchor


class TrialCancelled(ContractModel):
    trial_id: Identifier
    cancelled_at_utc: UTCDateTime
    reason: Identifier
    material_outcome_observed_or_used: Literal[False] = False


class PlanSuperseded(ContractModel):
    hypothesis_id: Identifier
    prior_plan_id: Identifier
    prior_plan_version: StrictInt = Field(ge=1)
    replacement_plan_id: Identifier
    replacement_plan_version: StrictInt = Field(ge=1)
    reason: Identifier
    actor_type: ActorType
    occurred_at_utc: UTCDateTime


class CorrectionRecorded(ContractModel):
    original_event_id: Identifier
    reason: Identifier
    actor_type: ActorType
    occurred_at_utc: UTCDateTime
    corrected_fields: dict[Identifier, StrictStr] = Field(min_length=1)


class HypothesisClosed(ContractModel):
    hypothesis_id: Identifier
    status: Literal[HypothesisStatus.REJECTED, HypothesisStatus.CLOSED]
    reason: Identifier
    actor_type: ActorType
    occurred_at_utc: UTCDateTime


class OOSLock(ContractModel):
    lock_id: Sha256
    lock_hash: Sha256
    hypothesis_id: Identifier
    plan_id: Identifier
    plan_version: StrictInt = Field(ge=1)
    plan_hash: Sha256
    dataset_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    split_plan_id: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    oos_segment_id: Identifier
    code_commit: Annotated[str, Field(pattern=r"^[0-9a-f]{40,64}$")]
    config_hash: Sha256
    locked_at_utc: UTCDateTime

    @model_validator(mode="after")
    def matching_hash(self) -> OOSLock:
        expected = content_hash(
            {
                "hypothesis_id": self.hypothesis_id,
                "plan_id": self.plan_id,
                "plan_version": self.plan_version,
                "plan_hash": self.plan_hash,
                "dataset_id": self.dataset_id,
                "split_plan_id": self.split_plan_id,
                "oos_segment_id": self.oos_segment_id,
                "code_commit": self.code_commit,
                "config_hash": self.config_hash,
                "locked_at_utc": self.locked_at_utc,
            }
        )
        if self.lock_id != expected or self.lock_hash != expected:
            raise ValueError("OOS lock identity must match its bound design fields")
        return self


class OOSAccess(ContractModel):
    access_id: Identifier
    lock_id: Sha256
    accessed_at_utc: UTCDateTime
    actor_type: ActorType
    purpose: Identifier
    code_commit: Annotated[str, Field(pattern=r"^[0-9a-f]{40,64}$")]
    config_hash: Sha256
    result_evidence_ref: Identifier | None = None
    metrics_revealed: StrictBool
    design_influenced: StrictBool = False

    @model_validator(mode="after")
    def reveal_has_evidence(self) -> OOSAccess:
        if self.metrics_revealed and self.result_evidence_ref is None:
            raise ValueError("revealed OOS metrics require an evidence reference")
        if self.design_influenced and not self.metrics_revealed:
            raise ValueError("design influence requires revealed OOS metrics")
        return self


class OOSContamination(ContractModel):
    lock_id: Sha256
    hypothesis_id: Identifier
    oos_segment_id: Identifier
    contaminated_at_utc: UTCDateTime
    reason: Identifier
    replacement_plan_id: Identifier
    replacement_plan_version: StrictInt = Field(ge=1)


class PromotionReasonCode(StrEnum):
    INVALID_LEDGER = "INVALID_LEDGER"
    MISSING_HYPOTHESIS = "MISSING_HYPOTHESIS"
    MISSING_PREREGISTRATION = "MISSING_PREREGISTRATION"
    PLAN_NOT_FROZEN = "PLAN_NOT_FROZEN"
    TRIAL_OUTSIDE_SEARCH_SPACE = "TRIAL_OUTSIDE_SEARCH_SPACE"
    TRIAL_BUDGET_EXCEEDED = "TRIAL_BUDGET_EXCEEDED"
    DATASET_NOT_MATERIALIZED = "DATASET_NOT_MATERIALIZED"
    DATASET_IDENTITY_MISMATCH = "DATASET_IDENTITY_MISMATCH"
    SPLIT_MISMATCH = "SPLIT_MISMATCH"
    MISSING_BASELINE = "MISSING_BASELINE"
    MISSING_COST_MODEL = "MISSING_COST_MODEL"
    DIRTY_OR_NONREPRODUCIBLE = "DIRTY_OR_NONREPRODUCIBLE"
    ACCEPTANCE_CRITERIA_FAILED = "ACCEPTANCE_CRITERIA_FAILED"
    MISSING_TRIAL_COUNT_LINEAGE = "MISSING_TRIAL_COUNT_LINEAGE"
    MISSING_OOS_LOCK = "MISSING_OOS_LOCK"
    OOS_CONTAMINATED = "OOS_CONTAMINATED"
    MISSING_VALIDATION_STAGE = "MISSING_VALIDATION_STAGE"
    MISSING_MANDATORY_EVIDENCE = "MISSING_MANDATORY_EVIDENCE"
    AI_RECOMMENDATION_ONLY = "AI_RECOMMENDATION_ONLY"
    OWNER_RECOMMENDATION_ONLY = "OWNER_RECOMMENDATION_ONLY"
    INVALID_TRIAL_STATE = "INVALID_TRIAL_STATE"
    BASELINE_REGISTRY_UNAVAILABLE = "BASELINE_REGISTRY_UNAVAILABLE"
    BASELINE_LINEAGE_MISMATCH = "BASELINE_LINEAGE_MISMATCH"
    EVIDENCE_LINEAGE_INVALID = "EVIDENCE_LINEAGE_INVALID"
    CODE_COMMIT_UNVERIFIED = "CODE_COMMIT_UNVERIFIED"
    CONFIG_HASH_UNVERIFIED = "CONFIG_HASH_UNVERIFIED"
    EXTERNAL_LEDGER_ANCHOR_REQUIRED = "EXTERNAL_LEDGER_ANCHOR_REQUIRED"
    SYNTHETIC_WITNESS_CANNOT_ANCHOR_REAL_EVIDENCE = "SYNTHETIC_WITNESS_CANNOT_ANCHOR_REAL_EVIDENCE"


class PromotionReason(ContractModel):
    code: PromotionReasonCode
    detail: Identifier


class PromotionDecision(ContractModel):
    decision_id: Identifier
    trial_id: Identifier
    evaluated_at_utc: UTCDateTime
    requested_stage: ResearchStage
    eligible_for_next_research_gate: StrictBool
    blockers: tuple[PromotionReason, ...]
    evidence_tier_claimed: Literal["E0", "E1"] = "E1"
    canonical_evidence_tiers: tuple[EvidenceTier, ...] = tuple(EvidenceTier)
    evidence_refs: tuple[Identifier, ...] = ()
    ledger_trust_level: LedgerTrustLevel = LedgerTrustLevel.ROLLBACK_PROTECTION_UNAVAILABLE
    external_anchor: ExternalLedgerAnchor | None = None
    ai_recommendation: StrictStr | None = None
    owner_recommendation: StrictStr | None = None

    @model_validator(mode="after")
    def decision_consistency(self) -> PromotionDecision:
        if self.canonical_evidence_tiers != tuple(EvidenceTier):
            raise ValueError("canonical evidence-tier taxonomy must remain complete and ordered")
        if self.eligible_for_next_research_gate and self.blockers:
            raise ValueError("eligible promotion cannot contain blocking reasons")
        if not self.eligible_for_next_research_gate and not self.blockers:
            raise ValueError("blocked promotion must include typed reasons")
        if (self.ledger_trust_level == LedgerTrustLevel.EXTERNAL_MONOTONIC_ANCHOR_VERIFIED) != (
            self.external_anchor is not None
        ):
            raise ValueError("external anchor and ledger trust level must agree")
        return self


class EventPayload(ContractModel):
    pass


class LedgerEventBase(ContractModel):
    event_id: Identifier
    sequence: StrictInt = Field(ge=1)
    occurred_at_utc: UTCDateTime
    previous_hash: Sha256
    event_hash: Sha256


class GovernancePolicyRegisteredEvent(LedgerEventBase):
    event_type: Literal[EventType.GOVERNANCE_POLICY_REGISTERED]
    payload: GovernancePolicySnapshot


class HypothesisRegisteredEvent(LedgerEventBase):
    event_type: Literal[EventType.HYPOTHESIS_REGISTERED]
    payload: Hypothesis


class HypothesisClosedEvent(LedgerEventBase):
    event_type: Literal[EventType.HYPOTHESIS_CLOSED]
    payload: HypothesisClosed


class CorrectionRecordedEvent(LedgerEventBase):
    event_type: Literal[EventType.CORRECTION_RECORDED]
    payload: CorrectionRecorded


class PlanFrozenEvent(LedgerEventBase):
    event_type: Literal[EventType.PLAN_FROZEN]
    payload: ExperimentPlan


class PlanSupersededEvent(LedgerEventBase):
    event_type: Literal[EventType.PLAN_SUPERSEDED]
    payload: PlanSuperseded


class DatasetSpecRegisteredEvent(LedgerEventBase):
    event_type: Literal[EventType.DATASET_SPEC_REGISTERED]
    payload: DatasetSpec


class DatasetMaterializedEvent(LedgerEventBase):
    event_type: Literal[EventType.DATASET_MATERIALIZED]
    payload: MaterializedDataset


class SplitPlanFrozenEvent(LedgerEventBase):
    event_type: Literal[EventType.SPLIT_PLAN_FROZEN]
    payload: SplitPlan


class TrialStartedEvent(LedgerEventBase):
    event_type: Literal[EventType.TRIAL_STARTED]
    payload: TrialStarted


class TrialGovernanceRejectedEvent(LedgerEventBase):
    event_type: Literal[EventType.TRIAL_GOVERNANCE_REJECTED]
    payload: TrialGovernanceRejected


class TrialCompletedEvent(LedgerEventBase):
    event_type: Literal[EventType.TRIAL_COMPLETED]
    payload: TrialResult


class TrialTechnicalFailureEvent(LedgerEventBase):
    event_type: Literal[EventType.TRIAL_TECHNICAL_FAILURE]
    payload: TrialTechnicalFailure


class TrialCancelledEvent(LedgerEventBase):
    event_type: Literal[EventType.TRIAL_CANCELLED]
    payload: TrialCancelled


class OOSLockedEvent(LedgerEventBase):
    event_type: Literal[EventType.OOS_LOCKED]
    payload: OOSLock


class OOSAccessedEvent(LedgerEventBase):
    event_type: Literal[EventType.OOS_ACCESSED]
    payload: OOSAccess


class OOSContaminatedEvent(LedgerEventBase):
    event_type: Literal[EventType.OOS_CONTAMINATED]
    payload: OOSContamination


class EvidenceArtifactRegisteredEvent(LedgerEventBase):
    event_type: Literal[EventType.EVIDENCE_ARTIFACT_REGISTERED]
    payload: EvidenceArtifact


class PromotionEvaluatedEvent(LedgerEventBase):
    event_type: Literal[EventType.PROMOTION_EVALUATED]
    payload: PromotionDecision


class PromotionAnchoredEvent(LedgerEventBase):
    event_type: Literal[EventType.PROMOTION_ANCHORED]
    payload: PromotionAnchorReceipt


type LedgerEvent = Annotated[
    GovernancePolicyRegisteredEvent
    | HypothesisRegisteredEvent
    | HypothesisClosedEvent
    | CorrectionRecordedEvent
    | PlanFrozenEvent
    | PlanSupersededEvent
    | DatasetSpecRegisteredEvent
    | DatasetMaterializedEvent
    | SplitPlanFrozenEvent
    | TrialStartedEvent
    | TrialGovernanceRejectedEvent
    | TrialCompletedEvent
    | TrialTechnicalFailureEvent
    | TrialCancelledEvent
    | OOSLockedEvent
    | OOSAccessedEvent
    | OOSContaminatedEvent
    | EvidenceArtifactRegisteredEvent
    | PromotionEvaluatedEvent
    | PromotionAnchoredEvent,
    Field(discriminator="event_type"),
]


EVENT_ADAPTER: TypeAdapter[LedgerEvent] = TypeAdapter(LedgerEvent)


def event_hash_payload(event_data: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in event_data.items() if key != "event_hash"}


def calculate_event_hash(event_data: dict[str, Any]) -> str:
    return content_hash(event_hash_payload(event_data))


def make_oos_lock(
    *,
    hypothesis_id: str,
    plan_id: str,
    plan_version: int,
    plan_hash: str,
    dataset_id: str,
    split_plan_id: str,
    oos_segment_id: str,
    code_commit: str,
    config_hash: str,
    locked_at_utc: datetime,
) -> OOSLock:
    identity = {
        "hypothesis_id": hypothesis_id,
        "plan_id": plan_id,
        "plan_version": plan_version,
        "plan_hash": plan_hash,
        "dataset_id": dataset_id,
        "split_plan_id": split_plan_id,
        "oos_segment_id": oos_segment_id,
        "code_commit": code_commit,
        "config_hash": config_hash,
        "locked_at_utc": _utc(locked_at_utc),
    }
    digest = content_hash(identity)
    return OOSLock(
        lock_id=digest,
        lock_hash=digest,
        hypothesis_id=hypothesis_id,
        plan_id=plan_id,
        plan_version=plan_version,
        plan_hash=plan_hash,
        dataset_id=dataset_id,
        split_plan_id=split_plan_id,
        oos_segment_id=oos_segment_id,
        code_commit=code_commit,
        config_hash=config_hash,
        locked_at_utc=_utc(locked_at_utc),
    )
