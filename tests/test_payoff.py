from __future__ import annotations

import unittest
from dataclasses import fields, make_dataclass, replace
from datetime import UTC, datetime, timedelta
from math import exp
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, cast
from unittest.mock import patch

from ov1.quant.contracts import CausalDataIdentity, causal_identity
from ov1.quant.forecasting import physical as physical_module
from ov1.quant.forecasting.physical import (
    PhysicalDistribution,
    PhysicalReturnPair,
    estimate_physical_distribution,
    require_authoritative_physical_distribution,
)
from ov1.quant.valuation import payoff as payoff_module
from ov1.quant.valuation.payoff import (
    OptionLeg,
    TerminalPortfolio,
    option_payoff,
    straddle_payoff,
    strangle_payoff,
    summarize_terminal_payoff_under_physical,
    terminal_payoff,
)
from tests.quant_fixtures import verified_index_replay


class PayoffTests(unittest.TestCase):
    def test_single_leg_and_common_multi_leg_intrinsic_payoffs(self) -> None:
        self.assertEqual(option_payoff("call", 120, 100), 20)
        self.assertEqual(option_payoff("put", 80, 100), 20)
        self.assertEqual(straddle_payoff(120, 100), 20)
        self.assertEqual(straddle_payoff(80, 100), 20)
        self.assertEqual(straddle_payoff(100, 100), 0)
        with self.assertRaises(ValueError):
            strangle_payoff(100, 110, 90)

    def test_signed_quantity_multiplier_and_terminal_cash_are_explicit(self) -> None:
        expiry = datetime(2026, 1, 1, tzinfo=UTC)
        portfolio = TerminalPortfolio(
            legs=(
                OptionLeg("call", 100, 2, 0.1, expiry),
                OptionLeg("put", 90, -1, 0.1, expiry),
            ),
            expiry_utc=expiry,
            terminal_cash_adjustment_usdc=3.0,
        )
        self.assertAlmostEqual(terminal_payoff(portfolio, 120), 7.0)

    def test_legacy_payoff_rejects_mismatched_quantity_multiplier_and_currency_units(self) -> None:
        expiry = datetime(2026, 1, 1, tzinfo=UTC)
        with self.assertRaisesRegex(ValueError, "quantity_unit"):
            OptionLeg("call", 100, 1, 1.0, expiry, quantity_unit=cast(Literal["CONTRACTS"], "BTC"))
        with self.assertRaisesRegex(ValueError, "contract_size_unit"):
            OptionLeg(
                "call",
                100,
                1,
                1.0,
                expiry,
                contract_size_unit=cast(Literal["BTC_PER_CONTRACT"], "ETH_PER_CONTRACT"),
            )
        with self.assertRaisesRegex(ValueError, "settlement_unit"):
            OptionLeg("call", 100, 1, 1.0, expiry, settlement_unit=cast(Literal["USDC"], "USD"))
        with self.assertRaisesRegex(ValueError, "cash_unit"):
            TerminalPortfolio(
                legs=(OptionLeg("call", 100, 1, 1.0, expiry),),
                expiry_utc=expiry,
                terminal_cash_adjustment_usdc=0.0,
                cash_unit=cast(Literal["USDC"], "USD"),
            )

    def test_p_physical_payoff_summary_is_theoretical_and_typed(self) -> None:
        start = datetime(2026, 9, 27, 13, 0, tzinfo=UTC)
        observations = (
            (start, 100.0, "continuity-001", "ws-payoff"),
            (start + timedelta(hours=1), 100.0 * exp(-0.1), "continuity-001", "ws-payoff"),
            (start + timedelta(hours=2), 100.0 * exp(-0.1), "continuity-001", "ws-payoff"),
            (start + timedelta(hours=3), 100.0, "continuity-001", "ws-payoff"),
        )
        with TemporaryDirectory(prefix="ov1-payoff-pstar-") as temporary:
            replay, view = verified_index_replay(
                Path(temporary), "fixture-payoff-pstar", observations
            )
            p_result = estimate_physical_distribution(replay, view, horizon_seconds=3600)
        self.assertIsNotNone(p_result.distribution)
        assert p_result.distribution is not None
        p_distribution = p_result.distribution
        cutoff = causal_identity(view).observed_cutoff_utc
        expiry = cutoff + timedelta(hours=1)
        portfolio = TerminalPortfolio(
            legs=(OptionLeg("call", 100, 1, 1.0, expiry),),
            expiry_utc=expiry,
            terminal_cash_adjustment_usdc=0.0,
        )
        summary = summarize_terminal_payoff_under_physical(portfolio, p_distribution)
        self.assertAlmostEqual(summary.expected_terminal_payoff_usdc, 100 * (exp(0.1) - 1) / 3)
        self.assertFalse(summary.execution_validated)
        self.assertEqual(summary.result_label, "THEORETICAL_TERMINAL_PAYOFF")
        self.assertEqual(summary.data_identity, p_distribution.data_identity)
        with self.assertRaises(ValueError):
            summarize_terminal_payoff_under_physical(
                TerminalPortfolio(
                    legs=(OptionLeg("call", 100, 1, 1.0, expiry + timedelta(seconds=10)),),
                    expiry_utc=expiry + timedelta(seconds=10),
                    terminal_cash_adjustment_usdc=0.0,
                ),
                p_distribution,
            )

    def test_same_qualified_name_nested_dataclass_is_rejected_without_getter_reads(self) -> None:
        start = datetime(2026, 9, 27, 13, 0, tzinfo=UTC)
        observations = tuple(
            (start + timedelta(hours=index), 100.0 + index, "continuity-001", "ws-spoof")
            for index in range(4)
        )
        with TemporaryDirectory(prefix="ov1-pstar-nested-spoof-") as temporary:
            replay, view = verified_index_replay(
                Path(temporary), "fixture-pstar-nested-spoof", observations
            )
            result = estimate_physical_distribution(replay, view, horizon_seconds=3600)
        assert result.distribution is not None
        distribution = result.distribution
        canonical_identity = distribution.data_identity
        identity_reads: list[str] = []

        def identity_getattribute(instance: object, name: str) -> object:
            identity_reads.append(name)
            return object.__getattribute__(instance, name)

        spoof_identity_type = make_dataclass(
            "CausalDataIdentity",
            [(field.name, object) for field in fields(CausalDataIdentity)],
            namespace={
                "__module__": CausalDataIdentity.__module__,
                "__getattribute__": identity_getattribute,
            },
        )
        spoof_identity_type.__qualname__ = CausalDataIdentity.__qualname__
        spoof_identity = spoof_identity_type(
            **{
                field.name: object.__getattribute__(canonical_identity, field.name)
                for field in fields(CausalDataIdentity)
            }
        )
        object.__setattr__(distribution, "data_identity", spoof_identity)
        with self.assertRaises(TypeError):
            require_authoritative_physical_distribution(distribution)
        self.assertEqual(identity_reads, [])
        object.__setattr__(distribution, "data_identity", canonical_identity)

        canonical_pair = distribution.return_pairs[0]
        reads: list[str] = []

        def changing_getattribute(instance: object, name: str) -> object:
            reads.append(name)
            value = object.__getattribute__(instance, name)
            if (
                name == "end_raw_record_sequence"
                and len([item for item in reads if item == name]) > 1
            ):
                return object.__getattribute__(instance, "start_raw_record_sequence")
            return value

        spoof_type = make_dataclass(
            "PhysicalReturnPair",
            [(field.name, object) for field in fields(PhysicalReturnPair)],
            namespace={
                "__module__": PhysicalReturnPair.__module__,
                "__getattribute__": changing_getattribute,
            },
        )
        spoof_type.__qualname__ = PhysicalReturnPair.__qualname__
        spoof_pair = spoof_type(
            **{
                field.name: object.__getattribute__(canonical_pair, field.name)
                for field in fields(PhysicalReturnPair)
            }
        )
        self.assertEqual(type(spoof_pair).__qualname__, type(canonical_pair).__qualname__)
        self.assertIsNot(type(spoof_pair), type(canonical_pair))
        object.__setattr__(
            distribution, "return_pairs", (spoof_pair, *distribution.return_pairs[1:])
        )
        expiry = distribution.training_cutoff_utc + timedelta(hours=1)
        portfolio = TerminalPortfolio(
            legs=(OptionLeg("call", 100.0, 1, 1.0, expiry),),
            expiry_utc=expiry,
            terminal_cash_adjustment_usdc=0.0,
        )

        with self.assertRaises(TypeError):
            require_authoritative_physical_distribution(distribution)
        with self.assertRaises(TypeError):
            summarize_terminal_payoff_under_physical(portfolio, distribution)
        self.assertEqual(reads, [])

    def test_payoff_consumes_detached_snapshot_after_raw_mutation(self) -> None:
        start = datetime(2026, 9, 27, 13, 0, tzinfo=UTC)
        observations = tuple(
            (start + timedelta(hours=index), 100.0 + index, "continuity-001", "ws-snapshot")
            for index in range(4)
        )
        with TemporaryDirectory(prefix="ov1-pstar-snapshot-") as temporary:
            replay, view = verified_index_replay(
                Path(temporary), "fixture-pstar-snapshot", observations
            )
            result = estimate_physical_distribution(replay, view, horizon_seconds=3600)
        assert result.distribution is not None
        distribution = result.distribution
        validated = require_authoritative_physical_distribution(distribution)
        expiry = validated.training_cutoff_utc + timedelta(hours=1)
        portfolio = TerminalPortfolio(
            legs=(OptionLeg("call", 100.0, 1, 1.0, expiry),),
            expiry_utc=expiry,
            terminal_cash_adjustment_usdc=0.0,
        )
        expected = summarize_terminal_payoff_under_physical(portfolio, distribution)
        original_prices = validated.terminal_prices
        original_pair = validated.return_pairs[0]
        raw_pair = distribution.return_pairs[0]

        def validate_then_mutate(_distribution: PhysicalDistribution) -> object:
            snapshot = physical_module.require_authoritative_physical_distribution(_distribution)
            object.__setattr__(
                distribution, "terminal_prices", tuple(p * 10.0 for p in original_prices)
            )
            object.__setattr__(
                raw_pair, "end_raw_record_sequence", raw_pair.start_raw_record_sequence
            )
            return snapshot

        with patch.object(
            payoff_module,
            "require_authoritative_physical_distribution",
            side_effect=validate_then_mutate,
        ):
            observed = summarize_terminal_payoff_under_physical(portfolio, distribution)

        self.assertEqual(observed, expected)
        self.assertEqual(validated.terminal_prices, original_prices)
        self.assertEqual(validated.return_pairs[0], original_pair)
        self.assertNotEqual(distribution.terminal_prices, validated.terminal_prices)

    def test_cross_distribution_snapshot_content_cannot_replace_attestation(self) -> None:
        start = datetime(2026, 9, 27, 13, 0, tzinfo=UTC)
        observations_a = tuple(
            (start + timedelta(hours=index), 100.0 + index, "continuity-001", "ws-a")
            for index in range(4)
        )
        observations_b = tuple(
            (start + timedelta(hours=index), 200.0 + 3.0 * index, "continuity-001", "ws-b")
            for index in range(4)
        )
        with (
            TemporaryDirectory(prefix="ov1-pstar-snapshot-a-") as temporary_a,
            TemporaryDirectory(prefix="ov1-pstar-snapshot-b-") as temporary_b,
        ):
            replay_a, view_a = verified_index_replay(
                Path(temporary_a), "fixture-pstar-snapshot-a", observations_a
            )
            replay_b, view_b = verified_index_replay(
                Path(temporary_b), "fixture-pstar-snapshot-b", observations_b
            )
            result_a = estimate_physical_distribution(replay_a, view_a, horizon_seconds=3600)
            result_b = estimate_physical_distribution(replay_b, view_b, horizon_seconds=3600)
        assert result_a.distribution is not None
        assert result_b.distribution is not None
        distribution_a = result_a.distribution
        distribution_b = result_b.distribution
        snapshot_a = require_authoritative_physical_distribution(distribution_a)
        snapshot_b = require_authoritative_physical_distribution(distribution_b)
        self.assertNotEqual(snapshot_a.data_identity, snapshot_b.data_identity)
        object.__setattr__(snapshot_a, "content", snapshot_b.content)
        self.assertEqual(
            require_authoritative_physical_distribution(distribution_a).data_identity,
            result_a.data_identity,
        )
        expiry = snapshot_a.training_cutoff_utc + timedelta(seconds=snapshot_a.horizon_seconds)
        portfolio = TerminalPortfolio(
            legs=(OptionLeg("call", 100.0, 1, 1.0, expiry),),
            expiry_utc=expiry,
            terminal_cash_adjustment_usdc=0.0,
        )
        with self.assertRaises(TypeError):
            summarize_terminal_payoff_under_physical(portfolio, snapshot_a)  # type: ignore[arg-type]

        for field in fields(PhysicalDistribution):
            object.__setattr__(
                distribution_a,
                field.name,
                object.__getattribute__(distribution_b, field.name),
            )

        with self.assertRaises(TypeError):
            require_authoritative_physical_distribution(distribution_a)
        self.assertEqual(require_authoritative_physical_distribution(distribution_b), snapshot_b)

    def test_every_distribution_and_pair_field_is_bound_to_its_issuance_snapshot(self) -> None:
        start = datetime(2026, 9, 27, 13, 0, tzinfo=UTC)
        observations = tuple(
            (start + timedelta(hours=index), 100.0 + index, "continuity-001", "ws-binding")
            for index in range(4)
        )
        with TemporaryDirectory(prefix="ov1-pstar-content-binding-") as temporary:
            replay, view = verified_index_replay(
                Path(temporary), "fixture-pstar-content-binding", observations
            )
            result = estimate_physical_distribution(replay, view, horizon_seconds=3600)
        assert result.distribution is not None
        distribution = result.distribution

        def altered(value: object, field_name: str) -> object:
            if type(value) is str:
                return value + "_altered"
            if type(value) is int:
                return value + 1
            if type(value) is float:
                return value + 0.125
            if type(value) is datetime:
                return value + timedelta(seconds=1)
            if value is None:
                return 0.0
            if type(value) is tuple:
                if field_name == "return_pairs":
                    return ()
                if value:
                    return (value[0] + 0.001, *value[1:])
            if type(value) is CausalDataIdentity:
                return replace(value, prefix_sha256="f" * 64)
            raise AssertionError(f"no mutation fixture for {field_name}: {type(value)!r}")

        for field in fields(PhysicalDistribution):
            original = object.__getattribute__(distribution, field.name)
            object.__setattr__(distribution, field.name, altered(original, field.name))
            with self.subTest(distribution_field=field.name), self.assertRaises(TypeError):
                require_authoritative_physical_distribution(distribution)
            object.__setattr__(distribution, field.name, original)

        pair = distribution.return_pairs[0]
        for field in fields(PhysicalReturnPair):
            original = object.__getattribute__(pair, field.name)
            object.__setattr__(pair, field.name, altered(original, field.name))
            with self.subTest(pair_field=field.name), self.assertRaises(TypeError):
                require_authoritative_physical_distribution(distribution)
            object.__setattr__(pair, field.name, original)

    def test_returned_snapshot_wrapper_cannot_mutate_registered_attestation(self) -> None:
        start = datetime(2026, 9, 27, 13, 0, tzinfo=UTC)
        observations = tuple(
            (start + timedelta(hours=index), 100.0 + index, "continuity-001", "ws-wrapper")
            for index in range(4)
        )
        with TemporaryDirectory(prefix="ov1-pstar-snapshot-wrapper-") as temporary:
            replay, view = verified_index_replay(
                Path(temporary), "fixture-pstar-snapshot-wrapper", observations
            )
            result = estimate_physical_distribution(replay, view, horizon_seconds=3600)
        assert result.distribution is not None
        distribution = result.distribution
        first = require_authoritative_physical_distribution(distribution)
        original_prices = first.terminal_prices
        second = require_authoritative_physical_distribution(distribution)
        self.assertIsNot(first, second)
        object.__setattr__(first, "content", ())

        later = require_authoritative_physical_distribution(distribution)
        self.assertEqual(later.terminal_prices, original_prices)

    def test_copy_replace_and_pickle_do_not_transfer_pstar_authority(self) -> None:
        import copy
        import pickle

        start = datetime(2026, 9, 27, 13, 0, tzinfo=UTC)
        observations = tuple(
            (start + timedelta(hours=index), 100.0 + index, "continuity-001", "ws-copy")
            for index in range(4)
        )
        with TemporaryDirectory(prefix="ov1-pstar-copy-") as temporary:
            replay, view = verified_index_replay(
                Path(temporary), "fixture-pstar-copy", observations
            )
            result = estimate_physical_distribution(replay, view, horizon_seconds=3600)
        assert result.distribution is not None
        distribution = result.distribution
        for clone in (copy.copy(distribution), copy.deepcopy(distribution)):
            with self.assertRaises(TypeError):
                require_authoritative_physical_distribution(clone)
        with self.assertRaises(TypeError):
            replace(distribution, horizon_seconds=7200)
        with self.assertRaises(TypeError):
            require_authoritative_physical_distribution(pickle.loads(pickle.dumps(distribution)))


if __name__ == "__main__":
    unittest.main()
