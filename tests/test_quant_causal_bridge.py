from __future__ import annotations

import unittest
from datetime import timedelta
from pathlib import Path
from typing import cast

from ov1.market.data import NormalizedIndexPrice, NormalizedInstrument, NormalizedOptionTicker
from ov1.market.normalize import (
    AuthoritativeCausalView,
    ReplayCursorValidationError,
    VerifiedReplaySession,
    _VerifiedReplaySessionAPI,
)
from ov1.quant.contracts import CausalDataIdentity, causal_identity
from ov1.quant.forecasting.physical import (
    PhysicalFailureCode,
    _physical_distribution_from_returns,
    estimate_physical_distribution,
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
        replay, view = _replay_to_end(PILOT_R2)
        identity = causal_identity(view)
        physical = _physical_distribution_from_returns(
            (-0.01, 0.0, 0.01),
            starting_reference_price=84_500.0,
            horizon_seconds=3600,
            training_cutoff_utc=identity.observed_cutoff_utc,
            data_identity=CausalDataIdentity(
                identity.capture_session_id,
                identity.verified_source_identity,
                identity.prefix_sha256,
                identity.arrival_sequence,
                identity.observed_cutoff_utc,
                identity.cutoff_basis,
            ),
        )

        result = estimate_q_distribution(
            replay,
            view,
            forward_discount=cast(ForwardDiscountState, physical),
            terminal_upper_support=100_000.0,
        )

        self.assertIn(QFailureCode.INVALID_FORWARD_DISCOUNT_PROVENANCE, result.failure_codes)
        self.assertIsNone(result.distribution)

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
