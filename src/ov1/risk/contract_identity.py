"""Canonical primitives and explicit domain-contract issuance helpers.

This module provides deterministic identities and detects changes to values
issued by the supported domain factories. It is not a security boundary against
arbitrary Python code already executing inside the OV1 process.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable
from datetime import UTC, datetime, timezone
from decimal import Decimal
from typing import TypeVar, cast

CanonicalPrimitive = None | bool | int | float | Decimal | str | datetime
CanonicalValue = CanonicalPrimitive | tuple["CanonicalValue", ...]
CanonicalSnapshot = tuple[object, ...]

IssuedValue = TypeVar("IssuedValue")
SnapshotBuilder = Callable[[IssuedValue], CanonicalSnapshot]


def _encode_primitive(value: CanonicalValue) -> object:
    value_type = type(value)
    if value_type is Decimal:
        decimal_value = cast(Decimal, value)
        if not decimal_value.is_finite():
            raise TypeError("canonical Decimal values must be finite")
        return {"decimal": str(decimal_value)}
    if value_type is float:
        float_value = cast(float, value)
        if not math.isfinite(float_value):
            raise TypeError("canonical float values must be finite")
        return {"float_hex": float_value.hex()}
    if value_type is datetime:
        date_value = cast(datetime, value)
        zone = date_value.tzinfo
        if type(zone) is not timezone:
            raise TypeError("canonical datetime values must use the standard UTC timezone")
        offset = zone.utcoffset(None)
        if offset is None or offset.total_seconds() != 0:
            raise TypeError("canonical datetime values must use UTC")
        normalized = date_value.astimezone(UTC)
        return {"datetime_utc": normalized.isoformat(timespec="microseconds")}
    if value_type is tuple:
        return [_encode_primitive(item) for item in cast(tuple[CanonicalValue, ...], value)]
    if value_type in {type(None), bool, int, str}:
        return value
    raise TypeError(f"unsupported canonical primitive: {value_type.__name__}")


def _canonical_payload(snapshot: CanonicalSnapshot) -> str:
    if type(snapshot) is not tuple:
        raise TypeError("canonical snapshot must be an exact tuple")
    return json.dumps(
        _encode_primitive(cast(CanonicalValue, snapshot)),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )


def canonical_snapshot_digest(snapshot: CanonicalSnapshot) -> str:
    """Hash an explicit tuple of bounded primitive values without reflection."""
    payload = _canonical_payload(snapshot)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def make_explicit_contract_factory[Value](
    value_type: type[Value],
    label: str,
    field_names: tuple[str, ...],
    attestation_field: str,
    snapshot_builder: SnapshotBuilder[Value],
) -> tuple[Callable[[dict[str, object]], Value], Callable[[object], Value]]:
    """Build an issuer around a caller-authored, explicit domain projection.

    ``field_names`` enumerates the factory shape; ``snapshot_builder`` must
    explicitly project the domain fields to canonical primitives and validated
    child identities. The attestation is stored on the value itself; no object
    registry, dataclass reflection, or object-graph traversal is used.
    """
    if (
        type(field_names) is not tuple
        or not field_names
        or any(type(name) is not str or not name for name in field_names)
        or len(set(field_names)) != len(field_names)
    ):
        raise ValueError("issued contract requires unique explicit field names")
    if type(attestation_field) is not str or not attestation_field:
        raise ValueError("issued contract requires an explicit attestation field")
    if attestation_field in field_names:
        raise ValueError("attestation field cannot overlap the explicit domain fields")

    def snapshot(value: Value) -> str:
        return canonical_snapshot_digest(snapshot_builder(value))

    def mint(values: dict[str, object]) -> Value:
        if type(values) is not dict or set(values) != set(field_names):
            raise TypeError(f"{label} factory supplied an incomplete canonical shape")
        result = object.__new__(value_type)
        for name in field_names:
            object.__setattr__(result, name, values[name])
        object.__setattr__(result, attestation_field, snapshot(result))
        return result

    def require(value: object) -> Value:
        if type(value) is not value_type:
            raise TypeError(f"{label} must use its exact issued type")
        try:
            observed = snapshot(value)
            attested = getattr(value, attestation_field)
        except (AttributeError, TypeError, ValueError) as exc:
            raise TypeError(f"{label} lacks intact factory content") from exc
        if type(attested) is not str or observed != attested:
            raise TypeError(f"{label} lacks intact factory content")
        return value

    return mint, require
