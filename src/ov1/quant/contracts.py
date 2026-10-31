"""Shared numerical tolerances and verified causal-data identity contracts."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from math import isfinite

from ov1.market.data import NormalizedMarketRecord
from ov1.market.normalize import (
    AuthoritativeCausalView,
    ReplayCursorValidationError,
    VerifiedReplaySession,
    _VerifiedReplaySessionAPI,
)


@dataclass(frozen=True, slots=True)
class QuantTolerances:
    """Central numerical and sample-size limits used by the minimum Q/P stack."""

    price_absolute: float = 1e-8
    probability_absolute: float = 1e-10
    minimum_tenor_years: float = 1e-10
    minimum_vega: float = 1e-10
    minimum_iv: float = 1e-6
    maximum_iv: float = 5.0
    iv_max_iterations: int = 256
    minimum_q_strikes: int = 3
    minimum_physical_returns: int = 3
    quote_max_age_seconds: float = 60.0
    quote_low_weight_relative_spread: float = 0.25
    quote_max_relative_spread: float = 1.0
    low_spread_quote_weight: float = 0.25
    physical_alignment_tolerance_seconds: float = 1.0

    def __post_init__(self) -> None:
        positive_values = (
            self.price_absolute,
            self.probability_absolute,
            self.minimum_tenor_years,
            self.minimum_vega,
            self.minimum_iv,
            self.maximum_iv,
            self.quote_max_age_seconds,
            self.quote_low_weight_relative_spread,
            self.quote_max_relative_spread,
            self.low_spread_quote_weight,
            self.physical_alignment_tolerance_seconds,
        )
        if not all(isfinite(value) and value > 0.0 for value in positive_values):
            raise ValueError("quant tolerances must be finite and positive")
        if self.maximum_iv <= self.minimum_iv:
            raise ValueError("maximum IV must exceed minimum IV")
        if self.quote_low_weight_relative_spread >= self.quote_max_relative_spread:
            raise ValueError("low-weight spread threshold must be below the reject threshold")
        if self.low_spread_quote_weight > 1.0:
            raise ValueError("low-spread quote weight must be at most one")
        if self.iv_max_iterations < 1 or self.minimum_q_strikes < 2:
            raise ValueError("iteration and strike limits are invalid")
        if self.minimum_physical_returns < 2:
            raise ValueError("physical return minimum must support sample uncertainty")


QUANT_TOLERANCES = QuantTolerances()


@dataclass(frozen=True, slots=True)
class CausalDataIdentity:
    """Identity of one replay-issued, immutable causal prefix."""

    capture_session_id: str
    verified_source_identity: str
    prefix_sha256: str
    arrival_sequence: int
    observed_cutoff_utc: datetime
    cutoff_basis: str


def require_causal_view(
    replay: _VerifiedReplaySessionAPI, view: AuthoritativeCausalView
) -> tuple[AuthoritativeCausalView, Sequence[NormalizedMarketRecord]]:
    """Validate replay issuer authority and reject records beyond the view cutoff."""

    if type(replay) is not VerifiedReplaySession:
        raise ReplayCursorValidationError("replay issuer is not an exact VerifiedReplaySession")
    if type(view) is not AuthoritativeCausalView:
        raise ReplayCursorValidationError("view is not a minted AuthoritativeCausalView")
    validated = replay.require_authoritative_view(view)
    if not validated.causal_prefix_valid:
        raise ReplayCursorValidationError("authoritative view contains a post-cutoff record")
    records = validated.records
    _effective_cutoff(validated, records)
    return validated, records


def causal_identity(view: AuthoritativeCausalView) -> CausalDataIdentity:
    cutoff = _effective_cutoff(view, view.records)
    return CausalDataIdentity(
        capture_session_id=view.capture_session_id,
        verified_source_identity=view.verified_source_identity,
        prefix_sha256=view.prefix_sha256,
        arrival_sequence=view.arrival_sequence,
        observed_cutoff_utc=cutoff,
        cutoff_basis=(
            "VIEW_OBSERVED_TIME"
            if view.observed_available_utc is not None
            else "MAX_AVAILABLE_IN_AUTHORIZED_PREFIX"
        ),
    )


def causal_identity_snapshot(identity: CausalDataIdentity) -> tuple[object, ...]:
    """Return the explicit primitive contract for one replay prefix identity."""
    if (
        type(identity) is not CausalDataIdentity
        or type(identity.capture_session_id) is not str
        or type(identity.verified_source_identity) is not str
        or type(identity.prefix_sha256) is not str
        or type(identity.arrival_sequence) is not int
        or type(identity.observed_cutoff_utc) is not datetime
        or type(identity.cutoff_basis) is not str
    ):
        raise TypeError("causal prefix identity contains noncanonical fields")
    return (
        "causal-data-identity/v1",
        identity.capture_session_id,
        identity.verified_source_identity,
        identity.prefix_sha256,
        identity.arrival_sequence,
        identity.observed_cutoff_utc,
        identity.cutoff_basis,
    )


def require_matching_identity(expected: CausalDataIdentity, observed: CausalDataIdentity) -> None:
    if expected != observed:
        raise ValueError("causal data identities do not match")


def _effective_cutoff(
    view: AuthoritativeCausalView, records: Sequence[NormalizedMarketRecord]
) -> datetime:
    if view.observed_available_utc is not None:
        return view.observed_available_utc
    if view.effective_cutoff_utc is not None:
        return view.effective_cutoff_utc
    if not records:
        raise ReplayCursorValidationError("authoritative view has no observed cutoff or records")
    raise ReplayCursorValidationError("authoritative view has no verified effective cutoff")
