"""Offline-only Roughtime evidence capture and byte-integrity replay.

This module has no network transport and no trusted Roughtime verifier. It records
bounded bytes and local clock observations from explicitly synthetic transports.
The pinned source revision below identifies the reviewed profile reference only; its
client code is not included or invoked here.
Verifier output is persisted only as an untrusted claim. Nothing here establishes
Cloudflare compatibility, UTC accuracy, trust-root approval, or scientific eligibility.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import asdict, dataclass, fields, replace
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from ov1.market.time_evidence import ClockPairSample, sample_local_clock_pair

SCHEMA_VERSION = "ov1.roughtime_offline_evidence.v1"
PROTOCOL_ID = "Roughtime"
WIRE_PROFILE = "Google-Roughtime"
PROFILE_SOURCE_REVISION = "75645289794cfbd71a08f0e7ecf9bc4f3f87d133"
MAX_REQUEST_BYTES = 1_024
MAX_RESPONSE_BYTES = 1_024
MAX_RESPONSE_CHUNKS = 1_024
MAX_RUNTIME_NS = 2_000_000_000
MAX_EVIDENCE_BYTES = 16 * 1_024
MAX_IDENTITY_CHARS = 128
_ERROR_CODE_PATTERN = re.compile(r"^[A-Z0-9_]{1,64}$")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class ExchangeStatus(StrEnum):
    REQUEST_RETAINED = "REQUEST_RETAINED"
    REQUEST_REJECTED = "REQUEST_REJECTED"
    CLOCK_EVIDENCE_UNAVAILABLE = "CLOCK_EVIDENCE_UNAVAILABLE"
    EXCHANGE_COMPLETED_UNVERIFIED = "EXCHANGE_COMPLETED_UNVERIFIED"
    MISSING_RESPONSE = "MISSING_RESPONSE"
    TRANSPORT_ERROR = "TRANSPORT_ERROR"
    RESPONSE_LIMIT_EXCEEDED = "RESPONSE_LIMIT_EXCEEDED"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"
    CANCELLED = "CANCELLED"
    UNTRUSTED_VERIFIER_REJECTION_CLAIMED = "UNTRUSTED_VERIFIER_REJECTION_CLAIMED"
    UNTRUSTED_VERIFIER_ERROR = "UNTRUSTED_VERIFIER_ERROR"
    UNTRUSTED_VERIFIER_TIMEOUT = "UNTRUSTED_VERIFIER_TIMEOUT"


class StructureClaim(StrEnum):
    NOT_CHECKED = "NOT_CHECKED"
    CLAIMED_VALID = "CLAIMED_VALID"
    CLAIMED_INVALID = "CLAIMED_INVALID"


class CryptographicClaim(StrEnum):
    NOT_CHECKED = "NOT_CHECKED"
    CLAIMED_ACCEPTED = "CLAIMED_ACCEPTED"
    CLAIMED_REJECTED = "CLAIMED_REJECTED"
    CLAIMED_ERROR = "CLAIMED_ERROR"


class ReplayStatus(StrEnum):
    INTEGRITY_VALID_FULL_BYTES = "INTEGRITY_VALID_FULL_BYTES"
    INTEGRITY_VALID_PARTIAL_BYTES = "INTEGRITY_VALID_PARTIAL_BYTES"
    INTEGRITY_INVALID = "INTEGRITY_INVALID"


class TransportFailure(Exception):
    """A synthetic transport failure with a bounded, non-sensitive diagnostic code."""

    def __init__(self, code: str) -> None:
        if not _ERROR_CODE_PATTERN.fullmatch(code):
            raise ValueError("transport failure code must be a bounded uppercase identifier")
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class VerifierAssessment:
    """Untrusted verifier claims; these fields can never authenticate an exchange."""

    verifier_identity: str
    structure_claim: StructureClaim = StructureClaim.NOT_CHECKED
    cryptographic_claim: CryptographicClaim = CryptographicClaim.NOT_CHECKED
    diagnostic_code: str | None = None
    claimed_utc_unix_ns: int | None = None
    claimed_radius_ns: int | None = None

    def __post_init__(self) -> None:
        _validate_identity(self.verifier_identity, "verifier identity")
        if not isinstance(self.structure_claim, StructureClaim):
            raise ValueError("structure_claim is invalid")
        if not isinstance(self.cryptographic_claim, CryptographicClaim):
            raise ValueError("cryptographic_claim is invalid")
        if self.diagnostic_code is not None and not _ERROR_CODE_PATTERN.fullmatch(
            self.diagnostic_code
        ):
            raise ValueError("diagnostic_code must be a bounded uppercase identifier")
        for name, value in (
            ("claimed_utc_unix_ns", self.claimed_utc_unix_ns),
            ("claimed_radius_ns", self.claimed_radius_ns),
        ):
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 0 <= value <= (2**63 - 1)
            ):
                raise ValueError(f"{name} must be a nonnegative signed 64-bit integer or None")


class SyntheticTransport(Protocol):
    """A test/local fixture transport. Implementations must be cooperative and synthetic."""

    identity: str

    def send_once(
        self,
        request: bytes,
        *,
        deadline_monotonic_ns: int,
        cancellation: asyncio.Event,
    ) -> AsyncIterator[bytes]: ...


class UntrustedVerifier(Protocol):
    """A verifier seam whose output is always recorded as an untrusted claim."""

    identity: str

    async def inspect(self, request: bytes, response: bytes) -> VerifierAssessment: ...


class _HashState(Protocol):
    def update(self, data: bytes, /) -> None: ...

    def hexdigest(self) -> str: ...


@dataclass(frozen=True, slots=True)
class RoughtimeEvidenceRecord:
    schema_version: str
    protocol_id: str
    wire_profile: str
    profile_source_revision: str
    endpoint_identity: str
    transport_identity: str
    exchange_status: str
    send_invocations: int
    request_bytes_b64: str
    request_bytes_observed: int
    request_bytes_retained: int
    request_sha256: str | None
    request_retained_sha256: str
    request_complete: bool
    response_bytes_b64: str
    response_bytes_observed: int
    response_bytes_retained: int
    response_sha256: str | None
    response_retained_sha256: str | None
    response_complete: bool
    transport_error_code: str | None
    timing_error_code: str | None
    verifier_identity: str
    verification_status: str
    verifier_structure_claim: str
    verifier_cryptographic_claim: str
    verifier_diagnostic_code: str | None
    verifier_claimed_utc_unix_ns: int | None
    verifier_claimed_radius_ns: int | None
    verifier_error_code: str | None
    protocol_structure_status: str
    cryptographic_verification_status: str
    external_trust_root_status: str
    utc_accuracy_status: str
    authority_scope: str
    send_clock_observation: dict[str, object] | None
    first_response_clock_observation: dict[str, object] | None
    response_complete_clock_observation: dict[str, object] | None
    max_runtime_ns: int
    elapsed_runtime_ns: int | None
    record_sha256: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    def to_json_bytes(self) -> bytes:
        payload = _canonical_json(self.to_dict()).encode("utf-8")
        if len(payload) + 1 > MAX_EVIDENCE_BYTES:
            raise ValueError("serialized evidence exceeds the output byte limit")
        return payload + b"\n"


@dataclass(frozen=True, slots=True)
class ReplayIntegrityResult:
    status: ReplayStatus
    reason: str
    cryptographic_verification_status: str = "UNVERIFIED"
    utc_accuracy_status: str = "UNKNOWN"
    authority_scope: str = "INTEGRITY_ONLY"


@dataclass(slots=True)
class _CaptureState:
    record: RoughtimeEvidenceRecord
    response_buffer: bytearray
    response_digest: _HashState
    response_observed: int = 0
    response_hash_available: bool = True
    first_response_clock: dict[str, object] | None = None
    response_complete_clock: dict[str, object] | None = None
    phase: str = "before_send"


def _canonical_json(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
    )


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _validate_identity(value: str, label: str) -> None:
    if not isinstance(value, str) or not value or len(value) > MAX_IDENTITY_CHARS:
        raise ValueError(f"{label} must be a nonempty string of at most {MAX_IDENTITY_CHARS} chars")
    if any(ord(char) < 0x20 for char in value):
        raise ValueError(f"{label} must not contain control characters")


def _sample_clock(clock_sampler: Callable[[], ClockPairSample | None]) -> ClockPairSample | None:
    try:
        sample = clock_sampler()
    except Exception:
        return None
    return sample if isinstance(sample, ClockPairSample) else None


def _clock_dict(sample: ClockPairSample | None) -> dict[str, object] | None:
    return None if sample is None else sample.to_dict()


def _seal(record: RoughtimeEvidenceRecord) -> RoughtimeEvidenceRecord:
    payload = record.to_dict()
    payload.pop("record_sha256")
    return replace(record, record_sha256=_sha256(_canonical_json(payload).encode("utf-8")))


def _record_with(record: RoughtimeEvidenceRecord, **changes: object) -> RoughtimeEvidenceRecord:
    return _seal(replace(record, **changes, record_sha256=""))


def _persist_new(path: Path, record: RoughtimeEvidenceRecord) -> None:
    if not path.parent.is_dir():
        raise FileNotFoundError("evidence parent directory must already exist")
    data = record.to_json_bytes()
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _persist_update(path: Path, record: RoughtimeEvidenceRecord) -> None:
    if path.is_symlink() or not path.is_file():
        raise OSError("reserved evidence path was replaced or removed")
    data = record.to_json_bytes()
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def _make_initial_record(
    *,
    endpoint_identity: str,
    transport_identity: str,
    verifier_identity: str,
    request: bytes,
    max_runtime_ns: int,
) -> RoughtimeEvidenceRecord:
    request_prefix = request[:MAX_REQUEST_BYTES]
    response_empty_hash = None
    record = RoughtimeEvidenceRecord(
        schema_version=SCHEMA_VERSION,
        protocol_id=PROTOCOL_ID,
        wire_profile=WIRE_PROFILE,
        profile_source_revision=PROFILE_SOURCE_REVISION,
        endpoint_identity=endpoint_identity,
        transport_identity=transport_identity,
        exchange_status=ExchangeStatus.REQUEST_RETAINED,
        send_invocations=0,
        request_bytes_b64=base64.b64encode(request_prefix).decode("ascii"),
        request_bytes_observed=len(request),
        request_bytes_retained=len(request_prefix),
        request_sha256=_sha256(request) if len(request) <= MAX_REQUEST_BYTES else None,
        request_retained_sha256=_sha256(request_prefix),
        request_complete=len(request) == len(request_prefix),
        response_bytes_b64="",
        response_bytes_observed=0,
        response_bytes_retained=0,
        response_sha256=response_empty_hash,
        response_retained_sha256=response_empty_hash,
        response_complete=False,
        transport_error_code=None,
        timing_error_code=None,
        verifier_identity=verifier_identity,
        verification_status="NOT_RUN",
        verifier_structure_claim=StructureClaim.NOT_CHECKED,
        verifier_cryptographic_claim=CryptographicClaim.NOT_CHECKED,
        verifier_diagnostic_code=None,
        verifier_claimed_utc_unix_ns=None,
        verifier_claimed_radius_ns=None,
        verifier_error_code=None,
        protocol_structure_status="NOT_VALIDATED_BY_WRAPPER",
        cryptographic_verification_status="UNVERIFIED",
        external_trust_root_status="NOT_APPROVED",
        utc_accuracy_status="UNKNOWN",
        authority_scope="DIAGNOSTIC_ONLY",
        send_clock_observation=None,
        first_response_clock_observation=None,
        response_complete_clock_observation=None,
        max_runtime_ns=max_runtime_ns,
        elapsed_runtime_ns=None,
        record_sha256="",
    )
    return _seal(record)


def _record_response(state: _CaptureState) -> dict[str, object]:
    response = bytes(state.response_buffer)
    return {
        "response_bytes_b64": base64.b64encode(response).decode("ascii"),
        "response_bytes_observed": state.response_observed,
        "response_bytes_retained": len(response),
        "response_sha256": (
            state.response_digest.hexdigest()
            if state.response_hash_available and state.response_observed > 0
            else None
        ),
        "response_retained_sha256": _sha256(response) if response else None,
        "response_complete": state.record.response_complete,
        "first_response_clock_observation": state.first_response_clock,
        "response_complete_clock_observation": state.response_complete_clock,
    }


async def capture_once(
    *,
    request: bytes,
    endpoint_identity: str,
    transport: SyntheticTransport,
    evidence_path: str | Path,
    verifier: UntrustedVerifier | None = None,
    max_runtime_ns: int = MAX_RUNTIME_NS,
    clock_sampler: Callable[[], ClockPairSample | None] = sample_local_clock_pair,
) -> RoughtimeEvidenceRecord:
    """Run one synthetic exchange and persist each bounded evidence checkpoint.

    Cancellation is cooperative. The transport must yield bounded chunks and honor
    task cancellation; this offline adapter does not claim hard process termination
    for a non-cooperative implementation.
    """
    if not isinstance(request, bytes):
        raise ValueError("request must be immutable bytes")
    _validate_identity(endpoint_identity, "endpoint identity")
    transport_identity = getattr(transport, "identity", None)
    _validate_identity(transport_identity, "transport identity")
    if not transport_identity.startswith("synthetic:"):
        raise ValueError("only explicitly synthetic transports are supported")
    verifier_identity = "NONE" if verifier is None else getattr(verifier, "identity", None)
    _validate_identity(verifier_identity, "verifier identity")
    if isinstance(max_runtime_ns, bool) or not isinstance(max_runtime_ns, int):
        raise ValueError("max_runtime_ns must be an integer")
    if not 1 <= max_runtime_ns <= MAX_RUNTIME_NS:
        raise ValueError(f"max_runtime_ns must be between 1 and {MAX_RUNTIME_NS}")

    path = Path(evidence_path)
    started_ns = time.perf_counter_ns()
    record = _make_initial_record(
        endpoint_identity=endpoint_identity,
        transport_identity=transport_identity,
        verifier_identity=verifier_identity,
        request=request,
        max_runtime_ns=max_runtime_ns,
    )
    _persist_new(path, record)
    if not request or len(request) > MAX_REQUEST_BYTES:
        record = _record_with(
            record,
            exchange_status=ExchangeStatus.REQUEST_REJECTED,
            elapsed_runtime_ns=time.perf_counter_ns() - started_ns,
        )
        _persist_update(path, record)
        return record

    state = _CaptureState(
        record=record, response_buffer=bytearray(), response_digest=hashlib.sha256()
    )
    cancellation = asyncio.Event()
    deadline_ns = started_ns + max_runtime_ns

    async def run_exchange() -> None:
        sample = _sample_clock(clock_sampler)
        if sample is None:
            state.record = _record_with(
                state.record,
                exchange_status=ExchangeStatus.CLOCK_EVIDENCE_UNAVAILABLE,
                timing_error_code="SEND_CLOCK_OBSERVATION_UNAVAILABLE",
                elapsed_runtime_ns=time.perf_counter_ns() - started_ns,
            )
            _persist_update(path, state.record)
            return
        state.record = _record_with(
            state.record,
            send_clock_observation=_clock_dict(sample),
            send_invocations=1,
        )
        _persist_update(path, state.record)
        if time.perf_counter_ns() >= deadline_ns:
            state.record = _record_with(
                state.record,
                send_invocations=0,
                exchange_status=ExchangeStatus.DEADLINE_EXCEEDED,
                elapsed_runtime_ns=time.perf_counter_ns() - started_ns,
            )
            _persist_update(path, state.record)
            return

        state.phase = "transport"
        try:
            stream = transport.send_once(
                request,
                deadline_monotonic_ns=deadline_ns,
                cancellation=cancellation,
            )
            iterator = stream.__aiter__()
            chunk_count = 0
            normal_end = False
            try:
                while True:
                    try:
                        chunk = await iterator.__anext__()
                    except StopAsyncIteration:
                        normal_end = True
                        break
                    if not isinstance(chunk, bytes):
                        state.record = _record_with(
                            state.record,
                            exchange_status=ExchangeStatus.TRANSPORT_ERROR,
                            transport_error_code="INVALID_RESPONSE_CHUNK_TYPE",
                        )
                        break
                    chunk_count += 1
                    if chunk_count > MAX_RESPONSE_CHUNKS:
                        if chunk:
                            state.response_observed += len(chunk)
                            remaining = MAX_RESPONSE_BYTES - len(state.response_buffer)
                            if len(chunk) <= MAX_RESPONSE_BYTES:
                                state.response_digest.update(chunk)
                            else:
                                state.response_hash_available = False
                            if remaining > 0:
                                state.response_buffer.extend(chunk[:remaining])
                        state.record = _record_with(
                            state.record,
                            exchange_status=ExchangeStatus.RESPONSE_LIMIT_EXCEEDED,
                            transport_error_code="RESPONSE_CHUNK_COUNT_LIMIT",
                        )
                        break
                    if not chunk:
                        continue
                    state.response_observed += len(chunk)
                    remaining = MAX_RESPONSE_BYTES - len(state.response_buffer)
                    if len(chunk) > MAX_RESPONSE_BYTES:
                        if remaining > 0:
                            state.response_buffer.extend(chunk[:remaining])
                        state.response_hash_available = False
                        state.record = _record_with(
                            state.record,
                            exchange_status=ExchangeStatus.RESPONSE_LIMIT_EXCEEDED,
                            transport_error_code="RESPONSE_CHUNK_SIZE_LIMIT",
                        )
                        break
                    state.response_digest.update(chunk)
                    if remaining > 0:
                        state.response_buffer.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        state.record = _record_with(
                            state.record,
                            exchange_status=ExchangeStatus.RESPONSE_LIMIT_EXCEEDED,
                            transport_error_code="RESPONSE_BYTE_LIMIT",
                        )
                        break
                    if state.first_response_clock is None:
                        received_sample = _sample_clock(clock_sampler)
                        if received_sample is None:
                            state.record = _record_with(
                                state.record,
                                exchange_status=ExchangeStatus.CLOCK_EVIDENCE_UNAVAILABLE,
                                timing_error_code="FIRST_RESPONSE_CLOCK_OBSERVATION_UNAVAILABLE",
                            )
                            break
                        state.first_response_clock = _clock_dict(received_sample)
            finally:
                close = getattr(iterator, "aclose", None)
                if close is not None:
                    await close()
            if state.record.exchange_status == ExchangeStatus.RESPONSE_LIMIT_EXCEEDED:
                pass
            elif state.record.exchange_status == ExchangeStatus.CLOCK_EVIDENCE_UNAVAILABLE:
                pass
            elif state.record.exchange_status == ExchangeStatus.TRANSPORT_ERROR:
                pass
            elif normal_end:
                if state.response_observed == 0:
                    state.record = _record_with(
                        state.record, exchange_status=ExchangeStatus.MISSING_RESPONSE
                    )
                else:
                    final_sample = _sample_clock(clock_sampler)
                    if final_sample is None:
                        state.record = _record_with(
                            state.record,
                            exchange_status=ExchangeStatus.CLOCK_EVIDENCE_UNAVAILABLE,
                            timing_error_code="RESPONSE_COMPLETE_CLOCK_OBSERVATION_UNAVAILABLE",
                            response_complete=True,
                        )
                    else:
                        state.response_complete_clock = _clock_dict(final_sample)
                        state.record = _record_with(
                            state.record,
                            exchange_status=ExchangeStatus.EXCHANGE_COMPLETED_UNVERIFIED,
                        )
                        state.record = _record_with(
                            state.record,
                            response_complete=True,
                        )
            else:
                state.record = _record_with(
                    state.record,
                    exchange_status=ExchangeStatus.TRANSPORT_ERROR,
                    transport_error_code="STREAM_ENDED_WITHOUT_COMPLETION",
                )
        except asyncio.CancelledError:
            raise
        except TransportFailure as exc:
            state.record = _record_with(
                state.record,
                exchange_status=ExchangeStatus.TRANSPORT_ERROR,
                transport_error_code=exc.code,
            )
        except Exception:
            state.record = _record_with(
                state.record,
                exchange_status=ExchangeStatus.TRANSPORT_ERROR,
                transport_error_code="UNCLASSIFIED_TRANSPORT_EXCEPTION",
            )

        state.record = _record_with(
            state.record,
            **_record_response(state),
            elapsed_runtime_ns=time.perf_counter_ns() - started_ns,
        )
        _persist_update(path, state.record)

        if (
            state.record.exchange_status != ExchangeStatus.EXCHANGE_COMPLETED_UNVERIFIED
            or verifier is None
        ):
            return
        state.phase = "verifier"
        try:
            assessment = await verifier.inspect(request, bytes(state.response_buffer))
            if not isinstance(assessment, VerifierAssessment):
                raise ValueError("invalid verifier assessment")
            if assessment.verifier_identity != verifier_identity:
                raise ValueError("verifier identity mismatch")
            verifier_status = "UNTRUSTED_CLAIM_RECORDED"
            exchange_status = ExchangeStatus.EXCHANGE_COMPLETED_UNVERIFIED
            if assessment.cryptographic_claim == CryptographicClaim.CLAIMED_ERROR:
                verifier_status = "UNTRUSTED_VERIFIER_ERROR"
                exchange_status = ExchangeStatus.UNTRUSTED_VERIFIER_ERROR
            elif assessment.cryptographic_claim == CryptographicClaim.CLAIMED_REJECTED or (
                assessment.structure_claim == StructureClaim.CLAIMED_INVALID
            ):
                verifier_status = "UNTRUSTED_REJECTION_CLAIM_RECORDED"
                exchange_status = ExchangeStatus.UNTRUSTED_VERIFIER_REJECTION_CLAIMED
            state.record = _record_with(
                state.record,
                exchange_status=exchange_status,
                verification_status=verifier_status,
                verifier_structure_claim=assessment.structure_claim,
                verifier_cryptographic_claim=assessment.cryptographic_claim,
                verifier_diagnostic_code=assessment.diagnostic_code,
                verifier_claimed_utc_unix_ns=assessment.claimed_utc_unix_ns,
                verifier_claimed_radius_ns=assessment.claimed_radius_ns,
                verifier_error_code=(
                    "UNTRUSTED_VERIFIER_CLAIMED_ERROR"
                    if assessment.cryptographic_claim == CryptographicClaim.CLAIMED_ERROR
                    else None
                ),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            state.record = _record_with(
                state.record,
                exchange_status=ExchangeStatus.UNTRUSTED_VERIFIER_ERROR,
                verification_status="UNTRUSTED_VERIFIER_ERROR",
                verifier_error_code="VERIFIER_EXCEPTION_OR_INVALID_OUTPUT",
            )
        state.record = _record_with(
            state.record, elapsed_runtime_ns=time.perf_counter_ns() - started_ns
        )
        _persist_update(path, state.record)

    try:
        remaining_ns = deadline_ns - time.perf_counter_ns()
        if remaining_ns <= 0:
            state.record = _record_with(
                state.record,
                exchange_status=ExchangeStatus.DEADLINE_EXCEEDED,
                elapsed_runtime_ns=time.perf_counter_ns() - started_ns,
            )
            _persist_update(path, state.record)
            return state.record
        await asyncio.wait_for(run_exchange(), timeout=remaining_ns / 1_000_000_000)
        elapsed_ns = time.perf_counter_ns() - started_ns
        if elapsed_ns > max_runtime_ns:
            state.record = _record_with(
                state.record,
                exchange_status=ExchangeStatus.DEADLINE_EXCEEDED,
                elapsed_runtime_ns=elapsed_ns,
            )
            _persist_update(path, state.record)
    except TimeoutError:
        cancellation.set()
        status = (
            ExchangeStatus.UNTRUSTED_VERIFIER_TIMEOUT
            if state.phase == "verifier"
            else ExchangeStatus.DEADLINE_EXCEEDED
        )
        state.record = _record_with(
            state.record,
            exchange_status=status,
            verification_status=(
                "UNTRUSTED_VERIFIER_TIMEOUT"
                if state.phase == "verifier"
                else state.record.verification_status
            ),
            **_record_response(state),
            elapsed_runtime_ns=time.perf_counter_ns() - started_ns,
        )
        _persist_update(path, state.record)
    except asyncio.CancelledError:
        cancellation.set()
        state.record = _record_with(
            state.record,
            exchange_status=ExchangeStatus.CANCELLED,
            **_record_response(state),
            elapsed_runtime_ns=time.perf_counter_ns() - started_ns,
        )
        _persist_update(path, state.record)
        raise
    return state.record


def replay_evidence(serialized_record: bytes) -> ReplayIntegrityResult:
    """Check envelope and retained-byte integrity only; never verify Roughtime."""
    try:
        if not isinstance(serialized_record, bytes) or len(serialized_record) > MAX_EVIDENCE_BYTES:
            return ReplayIntegrityResult(ReplayStatus.INTEGRITY_INVALID, "OUTPUT_LIMIT_OR_TYPE")
        value = json.loads(serialized_record.decode("utf-8"), object_pairs_hook=_unique_object)
        if not isinstance(value, dict):
            raise ValueError("record must be an object")
        if value.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("schema version mismatch")
        expected_fields = {field.name for field in fields(RoughtimeEvidenceRecord)}
        if set(value) != expected_fields:
            raise ValueError("record fields do not match the closed evidence contract")
        if (
            value.get("protocol_id") != PROTOCOL_ID
            or value.get("wire_profile") != WIRE_PROFILE
            or value.get("profile_source_revision") != PROFILE_SOURCE_REVISION
            or value.get("cryptographic_verification_status") != "UNVERIFIED"
            or value.get("external_trust_root_status") != "NOT_APPROVED"
            or value.get("utc_accuracy_status") != "UNKNOWN"
            or value.get("authority_scope") != "DIAGNOSTIC_ONLY"
            or value.get("protocol_structure_status") != "NOT_VALIDATED_BY_WRAPPER"
        ):
            raise ValueError("trust boundary or protocol identity was changed")
        supplied_record_hash = value.get("record_sha256")
        if not isinstance(supplied_record_hash, str) or not _SHA256_PATTERN.fullmatch(
            supplied_record_hash
        ):
            raise ValueError("record hash is missing or malformed")
        payload = dict(value)
        payload.pop("record_sha256")
        if _sha256(_canonical_json(payload).encode("utf-8")) != supplied_record_hash:
            raise ValueError("record hash mismatch")
        _, req_partial = _check_retained_bytes(value, "request", MAX_REQUEST_BYTES)
        _, resp_partial = _check_retained_bytes(value, "response", MAX_RESPONSE_BYTES)
        send_invocations = value.get("send_invocations")
        if (
            isinstance(send_invocations, bool)
            or not isinstance(send_invocations, int)
            or send_invocations not in {0, 1}
        ):
            raise ValueError("request evidence or send count is invalid")
        transport_identity = value.get("transport_identity")
        if not isinstance(transport_identity, str) or not transport_identity.startswith(
            "synthetic:"
        ):
            raise ValueError("transport identity is not synthetic")
        if value.get("exchange_status") not in {status.value for status in ExchangeStatus}:
            raise ValueError("exchange status is invalid")
        if value.get("verification_status") not in {
            "NOT_RUN",
            "UNTRUSTED_CLAIM_RECORDED",
            "UNTRUSTED_REJECTION_CLAIM_RECORDED",
            "UNTRUSTED_VERIFIER_ERROR",
            "UNTRUSTED_VERIFIER_TIMEOUT",
        }:
            raise ValueError("verification status is invalid")
        partial = req_partial or resp_partial or not value.get("response_complete", False)
        return ReplayIntegrityResult(
            ReplayStatus.INTEGRITY_VALID_PARTIAL_BYTES
            if partial
            else ReplayStatus.INTEGRITY_VALID_FULL_BYTES,
            "RETAINED_BYTES_AND_ENVELOPE_HASHES_MATCH",
        )
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError, KeyError):
        return ReplayIntegrityResult(ReplayStatus.INTEGRITY_INVALID, "SCHEMA_OR_HASH_CHECK_FAILED")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _check_retained_bytes(
    value: dict[str, object], prefix: str, maximum: int
) -> tuple[bytes, bool]:
    encoded = value.get(f"{prefix}_bytes_b64")
    observed = value.get(f"{prefix}_bytes_observed")
    retained = value.get(f"{prefix}_bytes_retained")
    full_digest = value.get(f"{prefix}_sha256")
    retained_digest = value.get(f"{prefix}_retained_sha256")
    complete = value.get(f"{prefix}_complete")
    if (
        not isinstance(encoded, str)
        or not isinstance(observed, int)
        or isinstance(observed, bool)
        or observed < 0
    ):
        raise ValueError("byte evidence shape is invalid")
    if not isinstance(retained, int) or isinstance(retained, bool) or not 0 <= retained <= maximum:
        raise ValueError("retained byte count is invalid")
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) != retained or observed < retained or not isinstance(complete, bool):
        raise ValueError("retained byte count does not match payload")
    if retained_digest is not None and (
        not isinstance(retained_digest, str)
        or not _SHA256_PATTERN.fullmatch(retained_digest)
        or _sha256(raw) != retained_digest
    ):
        raise ValueError("retained byte digest mismatch")
    if retained and retained_digest is None:
        raise ValueError("retained bytes lack a digest")
    if complete:
        if observed != retained or full_digest != _sha256(raw):
            raise ValueError("complete byte digest mismatch")
        if prefix == "response" and observed == 0:
            raise ValueError("empty response cannot be complete")
        return raw, False
    if full_digest is not None and (
        not isinstance(full_digest, str) or not _SHA256_PATTERN.fullmatch(full_digest)
    ):
        raise ValueError("partial byte digest is malformed")
    return raw, True
