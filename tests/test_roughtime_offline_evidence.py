from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import socket
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import cast
from unittest.mock import patch

from jsonschema import Draft202012Validator

from ov1.evidence.roughtime_offline import (
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    CryptographicClaim,
    ExchangeStatus,
    ReplayStatus,
    StructureClaim,
    TransportFailure,
    VerifierAssessment,
    capture_once,
    replay_evidence,
)
from ov1.market.time_evidence import ClockPairSample, sample_local_clock_pair

_ROOT = Path(__file__).resolve().parents[1]
_SCHEMA = json.loads((_ROOT / "schemas" / "ov1_roughtime_offline_evidence.schema.json").read_text())


class FixtureTransport:
    identity = "synthetic:unit-fixture"

    def __init__(
        self,
        chunks: tuple[bytes, ...] = (),
        *,
        failure: str | None = None,
        delay_s: float = 0.0,
        stall: bool = False,
        identity: str | None = None,
    ) -> None:
        self.chunks = chunks
        self.failure = failure
        self.delay_s = delay_s
        self.stall = stall
        self.identity = identity or self.identity
        self.calls = 0
        self.started = asyncio.Event()

    async def send_once(
        self,
        request: bytes,
        *,
        deadline_monotonic_ns: int,
        cancellation: asyncio.Event,
    ):
        self.calls += 1
        self.started.set()
        if self.stall:
            await asyncio.Event().wait()
        for chunk in self.chunks:
            if self.delay_s:
                await asyncio.sleep(self.delay_s)
            if cancellation.is_set():
                raise TransportFailure("CANCELLED")
            yield chunk
        if self.failure is not None:
            raise TransportFailure(self.failure)


class FixtureVerifier:
    identity = "mock:untrusted-test-verifier"

    def __init__(self, assessment: VerifierAssessment, *, delay_s: float = 0.0) -> None:
        self.assessment = assessment
        self.delay_s = delay_s
        self.calls = 0

    async def inspect(self, request: bytes, response: bytes) -> VerifierAssessment:
        self.calls += 1
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        return self.assessment


class RoughtimeOfflineEvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.output = Path(self.temp_dir.name) / "evidence.json"
        Draft202012Validator.check_schema(_SCHEMA)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def run_capture(self, transport: FixtureTransport, **kwargs):
        return asyncio.run(
            capture_once(
                request=b"synthetic-roughtime-request",
                endpoint_identity="fixture:offline-only",
                transport=transport,
                evidence_path=self.output,
                **kwargs,
            )
        )

    def read_record(self) -> dict[str, object]:
        return json.loads(self.output.read_bytes())

    def test_complete_synthetic_flow_retains_bytes_schema_and_untrusted_claim(self) -> None:
        transport = FixtureTransport((b"reply-", b"bytes"))
        verifier = FixtureVerifier(
            VerifierAssessment(
                verifier_identity=FixtureVerifier.identity,
                structure_claim=StructureClaim.CLAIMED_VALID,
                cryptographic_claim=CryptographicClaim.CLAIMED_ACCEPTED,
                claimed_utc_unix_ns=1_800_000_000_000_000_000,
                claimed_radius_ns=50_000_000,
            )
        )
        record = self.run_capture(transport, verifier=verifier)
        value = record.to_dict()
        Draft202012Validator(_SCHEMA).validate(value)
        self.assertEqual(transport.calls, 1)
        self.assertEqual(verifier.calls, 1)
        self.assertEqual(record.exchange_status, ExchangeStatus.EXCHANGE_COMPLETED_UNVERIFIED)
        self.assertEqual(record.verification_status, "UNTRUSTED_CLAIM_RECORDED")
        self.assertEqual(record.cryptographic_verification_status, "UNVERIFIED")
        self.assertEqual(record.external_trust_root_status, "NOT_APPROVED")
        self.assertEqual(record.utc_accuracy_status, "UNKNOWN")
        self.assertEqual(record.authority_scope, "DIAGNOSTIC_ONLY")
        self.assertEqual(base64.b64decode(record.request_bytes_b64), b"synthetic-roughtime-request")
        self.assertEqual(base64.b64decode(record.response_bytes_b64), b"reply-bytes")
        self.assertEqual(
            record.request_sha256,
            hashlib.sha256(b"synthetic-roughtime-request").hexdigest(),
        )
        self.assertEqual(record.response_sha256, hashlib.sha256(b"reply-bytes").hexdigest())
        self.assertIsNotNone(record.send_clock_observation)
        self.assertIsNotNone(record.first_response_clock_observation)
        self.assertIsNotNone(record.response_complete_clock_observation)
        self.assertNotIn("source_admitted", value)
        self.assertNotIn("qualified_pair", value)
        self.assertEqual(self.output.read_bytes(), record.to_json_bytes())
        replay_a = replay_evidence(self.output.read_bytes())
        replay_b = replay_evidence(self.output.read_bytes())
        self.assertEqual(replay_a, replay_b)
        self.assertEqual(replay_a.status, ReplayStatus.INTEGRITY_VALID_FULL_BYTES)
        self.assertEqual(replay_a.cryptographic_verification_status, "UNVERIFIED")

    def test_flow_opens_no_network_socket_and_never_sets_system_clock(self) -> None:
        async def run() -> None:
            with (
                patch.object(
                    socket, "socket", side_effect=AssertionError("network forbidden")
                ) as socket_factory,
                patch.object(
                    time,
                    "clock_settime",
                    create=True,
                    side_effect=AssertionError("clock change forbidden"),
                ) as clock_set,
            ):
                await capture_once(
                    request=b"synthetic-request",
                    endpoint_identity="fixture:offline-only",
                    transport=FixtureTransport((b"synthetic-response",)),
                    evidence_path=self.output,
                )
                socket_factory.assert_not_called()
                clock_set.assert_not_called()

        asyncio.run(run())

    def test_verifier_rejection_preserves_raw_response(self) -> None:
        transport = FixtureTransport((b"raw-reply",))
        verifier = FixtureVerifier(
            VerifierAssessment(
                verifier_identity=FixtureVerifier.identity,
                structure_claim=StructureClaim.CLAIMED_INVALID,
                cryptographic_claim=CryptographicClaim.CLAIMED_REJECTED,
                diagnostic_code="INVALID_SIGNATURE",
            )
        )
        record = self.run_capture(transport, verifier=verifier)
        self.assertEqual(
            record.exchange_status, ExchangeStatus.UNTRUSTED_VERIFIER_REJECTION_CLAIMED
        )
        self.assertEqual(base64.b64decode(record.response_bytes_b64), b"raw-reply")
        self.assertEqual(record.verifier_diagnostic_code, "INVALID_SIGNATURE")
        self.assertEqual(record.cryptographic_verification_status, "UNVERIFIED")
        self.assertEqual(
            replay_evidence(self.output.read_bytes()).status,
            ReplayStatus.INTEGRITY_VALID_FULL_BYTES,
        )

    def test_verifier_error_claim_is_not_misreported_as_cryptographic_result(self) -> None:
        verifier = FixtureVerifier(
            VerifierAssessment(
                verifier_identity=FixtureVerifier.identity,
                cryptographic_claim=CryptographicClaim.CLAIMED_ERROR,
                diagnostic_code="VERIFIER_INTERNAL_ERROR",
            )
        )
        record = self.run_capture(FixtureTransport((b"response",)), verifier=verifier)
        self.assertEqual(record.exchange_status, ExchangeStatus.UNTRUSTED_VERIFIER_ERROR)
        self.assertEqual(record.verifier_error_code, "UNTRUSTED_VERIFIER_CLAIMED_ERROR")
        self.assertEqual(record.cryptographic_verification_status, "UNVERIFIED")

    def test_nonce_mismatch_and_malformed_claims_remain_untrusted(self) -> None:
        for code in ("NONCE_MISMATCH", "MALFORMED_RESPONSE", "TRUNCATED_RESPONSE"):
            with self.subTest(code=code):
                self.output.unlink(missing_ok=True)
                verifier = FixtureVerifier(
                    VerifierAssessment(
                        verifier_identity=FixtureVerifier.identity,
                        structure_claim=StructureClaim.CLAIMED_INVALID,
                        cryptographic_claim=CryptographicClaim.CLAIMED_REJECTED,
                        diagnostic_code=code,
                    )
                )
                record = self.run_capture(FixtureTransport((b"response",)), verifier=verifier)
                self.assertEqual(record.verification_status, "UNTRUSTED_REJECTION_CLAIM_RECORDED")
                self.assertEqual(record.cryptographic_verification_status, "UNVERIFIED")
                self.assertEqual(base64.b64decode(record.response_bytes_b64), b"response")

    def test_transport_failure_retains_partial_response_and_error_code(self) -> None:
        record = self.run_capture(
            FixtureTransport((b"partial-",), failure="TRUNCATED_RESPONSE"),
            verifier=FixtureVerifier(VerifierAssessment(FixtureVerifier.identity)),
        )
        self.assertEqual(record.exchange_status, ExchangeStatus.TRANSPORT_ERROR)
        self.assertEqual(record.transport_error_code, "TRUNCATED_RESPONSE")
        self.assertEqual(base64.b64decode(record.response_bytes_b64), b"partial-")
        self.assertFalse(record.response_complete)
        self.assertEqual(record.verification_status, "NOT_RUN")
        self.assertEqual(
            replay_evidence(self.output.read_bytes()).status,
            ReplayStatus.INTEGRITY_VALID_PARTIAL_BYTES,
        )

    def test_missing_response_is_retained_without_verification(self) -> None:
        verifier = FixtureVerifier(VerifierAssessment(FixtureVerifier.identity))
        record = self.run_capture(FixtureTransport(), verifier=verifier)
        self.assertEqual(record.exchange_status, ExchangeStatus.MISSING_RESPONSE)
        self.assertEqual(record.response_bytes_observed, 0)
        self.assertEqual(record.verification_status, "NOT_RUN")
        self.assertEqual(verifier.calls, 0)
        Draft202012Validator(_SCHEMA).validate(self.read_record())

    def test_oversized_response_is_capped_and_classified_partial(self) -> None:
        record = self.run_capture(FixtureTransport((b"x" * (MAX_RESPONSE_BYTES + 1),)))
        self.assertEqual(record.exchange_status, ExchangeStatus.RESPONSE_LIMIT_EXCEEDED)
        self.assertEqual(record.response_bytes_observed, MAX_RESPONSE_BYTES + 1)
        self.assertEqual(record.response_bytes_retained, MAX_RESPONSE_BYTES)
        self.assertEqual(len(base64.b64decode(record.response_bytes_b64)), MAX_RESPONSE_BYTES)
        self.assertIsNone(record.response_sha256)
        self.assertEqual(
            replay_evidence(self.output.read_bytes()).status,
            ReplayStatus.INTEGRITY_VALID_PARTIAL_BYTES,
        )

    def test_oversized_request_is_retained_capped_and_never_sent(self) -> None:
        transport = FixtureTransport((b"unused",))
        record = asyncio.run(
            capture_once(
                request=b"q" * (MAX_REQUEST_BYTES + 1),
                endpoint_identity="fixture:offline-only",
                transport=transport,
                evidence_path=self.output,
            )
        )
        self.assertEqual(record.exchange_status, ExchangeStatus.REQUEST_REJECTED)
        self.assertEqual(record.request_bytes_retained, MAX_REQUEST_BYTES)
        self.assertFalse(record.request_complete)
        self.assertIsNone(record.request_sha256)
        self.assertEqual(transport.calls, 0)
        Draft202012Validator(_SCHEMA).validate(record.to_dict())
        self.assertEqual(
            replay_evidence(self.output.read_bytes()).status,
            ReplayStatus.INTEGRITY_VALID_PARTIAL_BYTES,
        )

    def test_empty_request_is_rejected_without_send(self) -> None:
        transport = FixtureTransport((b"unused",))
        record = asyncio.run(
            capture_once(
                request=b"",
                endpoint_identity="fixture:offline-only",
                transport=transport,
                evidence_path=self.output,
            )
        )
        self.assertEqual(record.exchange_status, ExchangeStatus.REQUEST_REJECTED)
        self.assertEqual(transport.calls, 0)
        self.assertEqual(
            replay_evidence(self.output.read_bytes()).status,
            ReplayStatus.INTEGRITY_VALID_PARTIAL_BYTES,
        )

    def test_missing_or_invalid_clock_observation_fails_before_send(self) -> None:
        for sampler in (
            lambda: None,
            cast(Callable[[], ClockPairSample | None], lambda: object()),
        ):
            self.output.unlink(missing_ok=True)
            transport = FixtureTransport((b"unused",))
            record = self.run_capture(transport, clock_sampler=sampler)
            self.assertEqual(record.exchange_status, ExchangeStatus.CLOCK_EVIDENCE_UNAVAILABLE)
            self.assertEqual(record.timing_error_code, "SEND_CLOCK_OBSERVATION_UNAVAILABLE")
            self.assertEqual(transport.calls, 0)
            self.assertIsNone(record.send_clock_observation)

    def test_missing_completion_timestamp_keeps_bytes_but_blocks_verifier(self) -> None:
        samples: list[ClockPairSample | None] = [
            sample_local_clock_pair(),
            sample_local_clock_pair(),
            None,
        ]
        verifier = FixtureVerifier(VerifierAssessment(FixtureVerifier.identity))
        record = self.run_capture(
            FixtureTransport((b"complete-response",)),
            verifier=verifier,
            clock_sampler=lambda: samples.pop(0),
        )
        self.assertEqual(record.exchange_status, ExchangeStatus.CLOCK_EVIDENCE_UNAVAILABLE)
        self.assertEqual(
            record.timing_error_code, "RESPONSE_COMPLETE_CLOCK_OBSERVATION_UNAVAILABLE"
        )
        self.assertTrue(record.response_complete)
        self.assertEqual(base64.b64decode(record.response_bytes_b64), b"complete-response")
        self.assertEqual(verifier.calls, 0)
        Draft202012Validator(_SCHEMA).validate(record.to_dict())

    def test_deadline_retains_request_and_marks_timeout(self) -> None:
        transport = FixtureTransport(stall=True)
        record = self.run_capture(transport, max_runtime_ns=250_000_000)
        self.assertEqual(record.exchange_status, ExchangeStatus.DEADLINE_EXCEEDED)
        self.assertEqual(transport.calls, 1)
        self.assertGreaterEqual(record.elapsed_runtime_ns or 0, 0)
        self.assertEqual(
            replay_evidence(self.output.read_bytes()).status,
            ReplayStatus.INTEGRITY_VALID_PARTIAL_BYTES,
        )

    def test_external_cancellation_preserves_partial_artifact(self) -> None:
        async def run() -> None:
            transport = FixtureTransport(stall=True)
            task = asyncio.create_task(
                capture_once(
                    request=b"synthetic-request",
                    endpoint_identity="fixture:offline-only",
                    transport=transport,
                    evidence_path=self.output,
                )
            )
            await transport.started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(transport.calls, 1)

        asyncio.run(run())
        record = json.loads(self.output.read_bytes())
        self.assertEqual(record["exchange_status"], ExchangeStatus.CANCELLED)
        self.assertTrue(record["request_bytes_b64"])

    def test_verifier_deadline_retains_already_persisted_response(self) -> None:
        verifier = FixtureVerifier(
            VerifierAssessment(FixtureVerifier.identity), delay_s=1.0
        )
        record = self.run_capture(
            FixtureTransport((b"persisted-before-verifier",)),
            verifier=verifier,
            max_runtime_ns=250_000_000,
        )
        self.assertEqual(record.exchange_status, ExchangeStatus.UNTRUSTED_VERIFIER_TIMEOUT)
        self.assertEqual(record.verification_status, "UNTRUSTED_VERIFIER_TIMEOUT")
        self.assertEqual(base64.b64decode(record.response_bytes_b64), b"persisted-before-verifier")
        self.assertTrue(record.response_complete)
        self.assertEqual(
            replay_evidence(self.output.read_bytes()).status,
            ReplayStatus.INTEGRITY_VALID_FULL_BYTES,
        )

    def test_synthetic_transport_identity_is_mandatory(self) -> None:
        transport = FixtureTransport((b"unused",), identity="udp:unapproved")
        with self.assertRaisesRegex(ValueError, "synthetic"):
            self.run_capture(transport)
        self.assertEqual(transport.calls, 0)
        self.assertFalse(self.output.exists())

    def test_record_hash_detects_tampering_and_replay_is_not_crypto_verification(self) -> None:
        record = self.run_capture(FixtureTransport((b"response",)))
        original = self.output.read_bytes()
        self.assertEqual(replay_evidence(original).status, ReplayStatus.INTEGRITY_VALID_FULL_BYTES)
        parsed = json.loads(original)
        parsed["response_bytes_b64"] = base64.b64encode(b"altered").decode("ascii")
        tampered = json.dumps(parsed, sort_keys=True, separators=(",", ":")).encode()
        replay = replay_evidence(tampered)
        self.assertEqual(replay.status, ReplayStatus.INTEGRITY_INVALID)
        self.assertEqual(replay.cryptographic_verification_status, "UNVERIFIED")
        self.assertEqual(record.cryptographic_verification_status, "UNVERIFIED")

    def test_evidence_path_is_exclusive_and_not_overwritten(self) -> None:
        self.run_capture(FixtureTransport((b"one",)))
        original = self.output.read_bytes()
        with self.assertRaises(FileExistsError):
            self.run_capture(FixtureTransport((b"two",)))
        self.assertEqual(self.output.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
