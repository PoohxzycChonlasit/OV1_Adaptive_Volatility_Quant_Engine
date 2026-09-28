from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

from ov1.market.data import NormalizedIndexPrice, NormalizedInstrument, NormalizedOptionTicker
from ov1.market.normalize import (
    AuthoritativeCausalView,
    ReplayCursorValidationError,
    VerifiedReplaySession,
    _VerifiedReplaySessionAPI,
)
from ov1.quant.contracts import CausalDataIdentity, causal_identity
from ov1.quant.forecasting import physical as physical_module
from ov1.quant.forecasting.physical import (
    PhysicalDistribution,
    PhysicalFailureCode,
    _summarize_physical_returns,
    estimate_physical_distribution,
    require_authoritative_physical_distribution,
)
from ov1.quant.surface import (
    DiscountSource,
    ForwardDiscountState,
    ForwardSource,
    QFailureCode,
    clean_option_quotes,
    estimate_q_distribution,
    make_forward_discount_state,
)
from tests.quant_fixtures import verified_index_replay

ROOT = Path(__file__).resolve().parents[1]
PILOT_R1 = ROOT / "evidence/OV1-000D/public_pilot/20260927T131138Z-6e55c7eafa"
PILOT_R2 = ROOT / "evidence/OV1-000D/public_pilot_r2/20260927T183157Z-17c143071b"


def _replay_to_end(
    directory: Path,
) -> tuple[_VerifiedReplaySessionAPI, AuthoritativeCausalView]:
    replay = VerifiedReplaySession.from_directory(directory)
    while replay.step() is not None:
        pass
    return replay, replay.authoritative_view()


class QuantCausalBridgeTests(unittest.TestCase):
    def test_verified_pilots_have_one_expiry_and_one_observed_strike(self) -> None:
        for directory, expected_tickers, expected_indexes in (
            (PILOT_R1, 44, 26),
            (PILOT_R2, 30, 19),
        ):
            with self.subTest(session=directory.name):
                replay, view = _replay_to_end(directory)
                instruments = [
                    record.payload
                    for record in view.records
                    if isinstance(record.payload, NormalizedInstrument)
                    and record.payload.product_kind == "option"
                ]
                tickers = [
                    record
                    for record in view.records
                    if record.payload.record_type == "option_ticker"
                ]
                indexes = [
                    record
                    for record in view.records
                    if isinstance(record.payload, NormalizedIndexPrice)
                ]
                self.assertEqual(len(tickers), expected_tickers)
                self.assertEqual(len(indexes), expected_indexes)
                self.assertEqual(
                    {item.expiration_time_utc for item in instruments},
                    {instruments[0].expiration_time_utc},
                )
                self.assertEqual({item.strike for item in instruments}, {instruments[0].strike})
                cutoff = causal_identity(view).observed_cutoff_utc
                self.assertLessEqual(
                    max(record.available_to_strategy_time for record in view.records),
                    cutoff,
                )
                self.assertEqual(replay.current_arrival_sequence, replay.final_arrival_sequence)

    def test_r2_quotes_q_and_one_hour_p_fail_closed_on_real_pilot(self) -> None:
        replay, view = _replay_to_end(PILOT_R2)
        instrument = next(
            record.payload
            for record in view.records
            if isinstance(record.payload, NormalizedInstrument)
            and record.payload.option_type == "call"
        )
        assert instrument.expiration_time_utc is not None
        index_record = next(
            record
            for record in reversed(view.records)
            if isinstance(record.payload, NormalizedIndexPrice)
        )
        assert isinstance(index_record.payload, NormalizedIndexPrice)
        state = make_forward_discount_state(
            replay,
            view,
            forward=float(index_record.payload.price),
            discount_factor=1.0,
            expiry_utc=instrument.expiration_time_utc,
            forward_source=ForwardSource.INDEX_SPOT_PROXY_ASSUMPTION,
            forward_evidence=(index_record.record_id,),
            discount_source=DiscountSource.FLAT_DISCOUNT_ASSUMPTION,
            discount_evidence=("assumption:unit-discount-factor",),
        )
        quotes = clean_option_quotes(replay, view, expiry_utc=instrument.expiration_time_utc)
        for quote in quotes.quotes:
            self.assertEqual(quote.mid_analytics_only, (quote.bid_price + quote.ask_price) / 2.0)
            self.assertEqual(quote.expiry_utc, instrument.expiration_time_utc)
        q_result = estimate_q_distribution(
            replay, view, forward_discount=state, terminal_upper_support=100_000.0
        )
        self.assertIn(QFailureCode.INSUFFICIENT_Q_CROSS_SECTION, q_result.failure_codes)
        self.assertLess(q_result.usable_unique_strikes, 3)
        self.assertIsNone(q_result.distribution)

        p_result = estimate_physical_distribution(replay, view, horizon_seconds=3600)
        self.assertIn(PhysicalFailureCode.INSUFFICIENT_P_HISTORY, p_result.failure_codes)
        self.assertIsNone(p_result.distribution)
        self.assertEqual(p_result.data_identity.prefix_sha256, view.prefix_sha256)

    def test_wrong_issuer_and_inspection_only_views_are_rejected(self) -> None:
        replay, view = _replay_to_end(PILOT_R2)
        second_replay, _ = _replay_to_end(PILOT_R2)
        instrument = next(
            record.payload
            for record in view.records
            if isinstance(record.payload, NormalizedInstrument)
            and record.payload.option_type == "call"
        )
        assert instrument.expiration_time_utc is not None
        with self.assertRaises(ReplayCursorValidationError):
            clean_option_quotes(second_replay, view, expiry_utc=instrument.expiration_time_utc)
        with self.assertRaises(ReplayCursorValidationError):
            estimate_physical_distribution(second_replay, view, horizon_seconds=3600)

        class ReplayShim:
            def require_authoritative_view(
                self, candidate: AuthoritativeCausalView
            ) -> AuthoritativeCausalView:
                return candidate

        with self.assertRaises(ReplayCursorValidationError):
            clean_option_quotes(
                cast(_VerifiedReplaySessionAPI, ReplayShim()),
                view,
                expiry_utc=instrument.expiration_time_utc,
            )

        inspection = replay.inspect_through()
        with self.assertRaises(ReplayCursorValidationError):
            clean_option_quotes(
                replay,
                cast(AuthoritativeCausalView, inspection),
                expiry_utc=instrument.expiration_time_utc,
            )
        with self.assertRaises(ReplayCursorValidationError):
            clean_option_quotes(
                replay,
                cast(AuthoritativeCausalView, view.records),
                expiry_utc=instrument.expiration_time_utc,
            )

    def test_external_forward_timestamp_after_prefix_cutoff_is_rejected(self) -> None:
        replay, view = _replay_to_end(PILOT_R2)
        instrument = next(
            record.payload
            for record in view.records
            if isinstance(record.payload, NormalizedInstrument)
            and record.payload.option_type == "call"
        )
        assert instrument.expiration_time_utc is not None
        cutoff = causal_identity(view).observed_cutoff_utc
        index_record = next(
            record
            for record in reversed(view.records)
            if isinstance(record.payload, NormalizedIndexPrice)
        )
        assert isinstance(index_record.payload, NormalizedIndexPrice)
        with self.assertRaisesRegex(ValueError, "later than the authorized cutoff"):
            make_forward_discount_state(
                replay,
                view,
                forward=float(index_record.payload.price),
                discount_factor=1.0,
                expiry_utc=instrument.expiration_time_utc,
                forward_source=ForwardSource.EXTERNAL_MARKET_INPUT,
                forward_evidence=("external:feed:" + "a" * 64,),
                forward_observed_at_utc=cutoff + timedelta(seconds=1),
                discount_source=DiscountSource.FLAT_DISCOUNT_ASSUMPTION,
                discount_evidence=("assumption:unit-discount-factor",),
            )

    def test_forward_state_from_another_capture_dataset_is_rejected(self) -> None:
        source_replay, source_view = _replay_to_end(PILOT_R2)
        instrument = next(
            record.payload
            for record in source_view.records
            if isinstance(record.payload, NormalizedInstrument)
            and record.payload.option_type == "call"
        )
        assert instrument.expiration_time_utc is not None
        index_record = next(
            record
            for record in reversed(source_view.records)
            if isinstance(record.payload, NormalizedIndexPrice)
        )
        assert isinstance(index_record.payload, NormalizedIndexPrice)
        source_state = make_forward_discount_state(
            source_replay,
            source_view,
            forward=float(index_record.payload.price),
            discount_factor=1.0,
            expiry_utc=instrument.expiration_time_utc,
            forward_source=ForwardSource.INDEX_SPOT_PROXY_ASSUMPTION,
            forward_evidence=(index_record.record_id,),
            discount_source=DiscountSource.FLAT_DISCOUNT_ASSUMPTION,
            discount_evidence=("assumption:unit-discount-factor",),
        )

        other_replay, other_view = _replay_to_end(PILOT_R1)
        result = estimate_q_distribution(
            other_replay,
            other_view,
            forward_discount=source_state,
            terminal_upper_support=100_000.0,
        )
        self.assertIn(QFailureCode.FORWARD_DISCOUNT_IDENTITY_MISMATCH, result.failure_codes)
        self.assertIsNone(result.distribution)

    def test_physical_distribution_cannot_masquerade_as_q_forward_state(self) -> None:
        start = datetime(2026, 9, 27, 13, 0, tzinfo=UTC)
        observations = tuple(
            (start + timedelta(hours=index), 100.0 + index, "continuity-001", "ws-pstar")
            for index in range(4)
        )
        with TemporaryDirectory(prefix="ov1-pstar-q-separation-") as temporary:
            replay, view = verified_index_replay(
                Path(temporary), "fixture-pstar-q-separation", observations
            )
            p_result = estimate_physical_distribution(replay, view, horizon_seconds=3600)
        self.assertIsNotNone(p_result.distribution)
        assert p_result.distribution is not None
        physical = require_authoritative_physical_distribution(p_result.distribution)

        result = estimate_q_distribution(
            replay,
            view,
            forward_discount=cast(ForwardDiscountState, physical),
            terminal_upper_support=100_000.0,
        )

        self.assertIn(QFailureCode.INVALID_FORWARD_DISCOUNT_PROVENANCE, result.failure_codes)
        self.assertIsNone(result.distribution)

    def test_reconnect_clock_backstep_never_reverses_pstar_arrival_order(self) -> None:
        start = datetime(2026, 9, 27, 13, 0, tzinfo=UTC)
        values = (
            (0, 100.0, "continuity-001", "ws-first"),
            (2, 102.0, "continuity-001", "ws-first"),
            (1, 101.0, "continuity-002", "ws-second"),
            (3, 103.0, "continuity-002", "ws-second"),
            (4, 104.0, "continuity-002", "ws-second"),
            (5, 105.0, "continuity-002", "ws-second"),
        )
        observations = tuple(
            (start + timedelta(hours=hour), price, continuity, connection)
            for hour, price, continuity, connection in values
        )
        with TemporaryDirectory(prefix="ov1-pstar-clock-backstep-") as temporary:
            replay, view = verified_index_replay(
                Path(temporary), "fixture-pstar-clock-backstep", observations
            )
            index_records = [
                record
                for record in view.records
                if isinstance(record.payload, NormalizedIndexPrice)
            ]
            self.assertGreater(
                index_records[1].available_to_strategy_time,
                index_records[2].available_to_strategy_time,
            )
            self.assertLess(
                index_records[1].raw_record_sequence,
                index_records[2].raw_record_sequence,
            )
            result = estimate_physical_distribution(replay, view, horizon_seconds=3600)

        self.assertEqual(result.validity, "INSUFFICIENT")
        self.assertIn(PhysicalFailureCode.INSUFFICIENT_P_HISTORY, result.failure_codes)
        self.assertEqual(result.aligned_return_count, 2)
        self.assertIsNone(result.distribution)
        self.assertEqual(
            sum(
                pair.end_raw_record_sequence <= pair.start_raw_record_sequence
                for pair in result.return_pairs
            ),
            0,
        )
        self.assertTrue(
            all(
                pair.capture_session_id == view.capture_session_id
                and pair.continuity_id
                and pair.connection_id
                for pair in result.return_pairs
            )
        )
        self.assertTrue(
            all(
                (pair.end_available_utc - pair.start_available_utc).total_seconds() > 0.0
                for pair in result.return_pairs
            )
        )

    def test_equal_timestamps_are_legal_but_cannot_make_zero_duration_returns(self) -> None:
        start = datetime(2026, 9, 27, 13, 0, tzinfo=UTC)
        observations = (
            (start, 100.0, "continuity-001", "ws-equal"),
            (start, 101.0, "continuity-001", "ws-equal"),
            (start + timedelta(hours=1), 102.0, "continuity-001", "ws-equal"),
            (start + timedelta(hours=2), 103.0, "continuity-001", "ws-equal"),
            (start + timedelta(hours=3), 104.0, "continuity-001", "ws-equal"),
        )
        with TemporaryDirectory(prefix="ov1-pstar-equal-time-") as temporary:
            replay, view = verified_index_replay(
                Path(temporary), "fixture-pstar-equal-time", observations
            )
            result = estimate_physical_distribution(replay, view, horizon_seconds=3600)
        self.assertEqual(result.validity, "VALID")
        self.assertEqual(result.aligned_return_count, 3)
        self.assertIsNotNone(result.distribution)
        assert result.distribution is not None
        issued_distribution = result.distribution
        distribution = require_authoritative_physical_distribution(issued_distribution)
        self.assertEqual(distribution.sample_count, len(distribution.return_pairs))
        self.assertEqual(distribution.data_identity, causal_identity(view))
        self.assertEqual(
            distribution.training_cutoff_utc, distribution.data_identity.observed_cutoff_utc
        )
        self.assertTrue(
            all(
                pair.end_raw_record_sequence > pair.start_raw_record_sequence
                and pair.end_available_utc > pair.start_available_utc
                and pair.continuity_id == "continuity-001"
                for pair in distribution.return_pairs
            )
        )
        with self.assertRaises(TypeError):
            replace(
                issued_distribution,
                training_cutoff_utc=distribution.training_cutoff_utc + timedelta(seconds=1),
            )
        with self.assertRaises(TypeError):
            estimate_physical_distribution(
                replay,
                view,
                horizon_seconds=3600,
                training_cutoff_utc=distribution.training_cutoff_utc + timedelta(seconds=1),
            )  # type: ignore[call-arg]

    def test_forged_causal_identity_and_arbitrary_returns_are_statistics_only(self) -> None:
        replay, view = _replay_to_end(PILOT_R2)
        identity = causal_identity(view)
        caller_cutoff = identity.observed_cutoff_utc + timedelta(seconds=1)
        caller_identity = CausalDataIdentity(
            identity.capture_session_id,
            identity.verified_source_identity,
            "f" * 64,
            identity.arrival_sequence,
            caller_cutoff,
            "CALLER_FORGED",
        )
        self.assertIsNone(getattr(physical_module, "_physical_distribution_from_returns", None))
        statistics = _summarize_physical_returns(
            (0.1, 0.2, 0.3), starting_reference_price=100.0, horizon_seconds=3600
        )
        self.assertFalse(hasattr(statistics, "data_identity"))
        with self.assertRaises(TypeError):
            _summarize_physical_returns(
                (0.1, 0.2, 0.3),
                starting_reference_price=100.0,
                horizon_seconds=3600,
                data_identity=caller_identity,
            )  # type: ignore[call-arg]
        with self.assertRaises(TypeError):
            require_authoritative_physical_distribution(statistics)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            PhysicalDistribution(
                data_identity=caller_identity,
                training_cutoff_utc=caller_cutoff,
                log_returns=(0.1, 0.2, 0.3),
            )

    def test_early_prefix_contains_no_records_from_later_arrivals(self) -> None:
        replay = VerifiedReplaySession.from_directory(PILOT_R2)
        early_view = None
        while (step := replay.step()) is not None:
            if any(
                isinstance(record.payload, NormalizedOptionTicker)
                for record in step.normalized_records
            ):
                early_view = replay.authoritative_view()
                break
        self.assertIsNotNone(early_view)
        assert early_view is not None
        self.assertLess(early_view.arrival_sequence, replay.final_arrival_sequence)
        self.assertTrue(
            all(
                record.available_to_strategy_time <= causal_identity(early_view).observed_cutoff_utc
                for record in early_view.records
            )
        )
        early_identity = causal_identity(early_view)
        early_instrument = next(
            record.payload
            for record in early_view.records
            if isinstance(record.payload, NormalizedInstrument)
            and record.payload.product_kind == "option"
        )
        assert early_instrument.expiration_time_utc is not None
        early_quotes = clean_option_quotes(
            replay, early_view, expiry_utc=early_instrument.expiration_time_utc
        )
        self.assertTrue(
            all(
                quote.available_to_strategy_utc <= early_identity.observed_cutoff_utc
                for quote in early_quotes.quotes
            )
        )
        self.assertIsNotNone(replay.step())
        self.assertNotEqual(early_view.prefix_sha256, replay.authoritative_view().prefix_sha256)
        earlier_p = estimate_physical_distribution(replay, early_view, horizon_seconds=3600)
        later_view = replay.authoritative_view()
        later_p = estimate_physical_distribution(replay, later_view, horizon_seconds=3600)
        self.assertEqual(earlier_p.data_identity.prefix_sha256, early_view.prefix_sha256)
        self.assertEqual(earlier_p.training_cutoff_utc, early_identity.observed_cutoff_utc)
        self.assertNotEqual(
            earlier_p.data_identity.prefix_sha256, later_p.data_identity.prefix_sha256
        )


if __name__ == "__main__":
    unittest.main()
