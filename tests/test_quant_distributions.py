from __future__ import annotations

import math
import unittest
from datetime import UTC, datetime, timedelta

from ov1.quant.forecasting.physical import (
    PhysicalDistribution,
    PhysicalReturnStatistics,
    _nonoverlapping_horizon_pairs,
    _PricePoint,
    _summarize_physical_returns,
    require_authoritative_physical_distribution,
)
from ov1.quant.surface import (
    CallPriceNode,
    TotalVariancePoint,
    _project_q_from_calls,
    _validate_call_nodes,
    check_calendar_total_variance,
    discount_from_continuous_rate,
)
from ov1.quant.valuation.payoff import (
    OptionLeg,
    TerminalPortfolio,
    summarize_terminal_payoff_under_physical,
)


class QuantDistributionTests(unittest.TestCase):
    def test_explicit_bounded_q_projection_is_nonnegative_normalized_and_mean_consistent(
        self,
    ) -> None:
        support = (0.0, 50.0, 90.0, 110.0, 150.0, 200.0)
        probabilities = (0.02, 0.08, 0.20, 0.30, 0.25, 0.15)
        forward = sum(x * p for x, p in zip(support, probabilities, strict=True))
        discount = 0.98
        strikes = (50.0, 90.0, 110.0, 150.0)
        nodes = tuple(
            CallPriceNode(
                strike,
                discount
                * sum(
                    max(terminal - strike, 0.0) * probability
                    for terminal, probability in zip(support, probabilities, strict=True)
                ),
                (f"synthetic-call-{strike:g}",),
            )
            for strike in strikes
        )
        valid_surface, violations = _validate_call_nodes(nodes, forward, discount)
        self.assertTrue(valid_surface, violations)
        result = _project_q_from_calls(
            nodes, forward=forward, discount_factor=discount, terminal_upper_support=200.0
        )
        self.assertEqual(result.support_terminal_prices, support)
        self.assertAlmostEqual(sum(result.probabilities), 1.0, places=12)
        self.assertTrue(all(probability >= 0.0 for probability in result.probabilities))
        self.assertAlmostEqual(result.mean_terminal_price, forward, places=10)
        self.assertAlmostEqual(result.lower_boundary_mass, probabilities[0], places=10)
        self.assertAlmostEqual(result.mass_above_last_observed_strike, probabilities[-1], places=10)
        self.assertTrue(result.bounded_support_assumption)
        self.assertFalse(result.execution_validated)
        self.assertEqual(result.distribution_label, "RISK_NEUTRAL_MARKET_PRICING_DISTRIBUTION")
        self.assertGreaterEqual(result.variance_terminal_price, 0.0)
        self.assertGreaterEqual(result.expected_absolute_move, 0.0)
        self.assertLessEqual(result.probability_below_forward, 1.0)
        self.assertLessEqual(result.probability_above_forward, 1.0)

    def test_synthetic_call_slice_rejects_monotonicity_and_convexity_violations(self) -> None:
        monotonicity_violation = (
            CallPriceNode(80.0, 30.0, ("c80",)),
            CallPriceNode(100.0, 35.0, ("c100",)),
            CallPriceNode(120.0, 10.0, ("c120",)),
        )
        valid, violations = _validate_call_nodes(monotonicity_violation, 100.0, 1.0)
        self.assertFalse(valid)
        self.assertIn("CALL_PRICE_NOT_MONOTONE", violations)

        convexity_violation = (
            CallPriceNode(80.0, 30.0, ("c80",)),
            CallPriceNode(100.0, 25.0, ("c100",)),
            CallPriceNode(120.0, 10.0, ("c120",)),
        )
        valid, violations = _validate_call_nodes(convexity_violation, 100.0, 1.0)
        self.assertFalse(valid)
        self.assertIn("CALL_SLICE_NOT_CONVEX", violations)

    def test_call_slice_rejects_vertical_spread_bound_violation(self) -> None:
        nodes = (
            CallPriceNode(101.0, 90.0, ("c101",)),
            CallPriceNode(110.0, 0.0, ("c110",)),
            CallPriceNode(120.0, 0.0, ("c120",)),
        )
        valid, violations = _validate_call_nodes(nodes, 100.0, 1.0)
        self.assertFalse(valid)
        self.assertIn("CALL_VERTICAL_SPREAD_LOWER_BOUND", violations)

    def test_vertical_spread_slope_uses_dimensionless_tolerance(self) -> None:
        tolerance = 1e-10
        within_tolerance = (
            CallPriceNode(101.0, 10.0, ("c101",)),
            CallPriceNode(111.0, 5.0 - 5.0 * tolerance, ("c111",)),
            CallPriceNode(121.0, 0.0, ("c121",)),
        )
        outside_tolerance = (
            CallPriceNode(101.0, 10.0, ("c101",)),
            CallPriceNode(111.0, 5.0 - 2.0e-9, ("c111",)),
            CallPriceNode(121.0, 0.0, ("c121",)),
        )

        valid, within_violations = _validate_call_nodes(within_tolerance, 100.0, 0.5)
        self.assertTrue(valid, within_violations)
        valid, outside_violations = _validate_call_nodes(outside_tolerance, 100.0, 0.5)
        self.assertFalse(valid)
        self.assertIn("CALL_VERTICAL_SPREAD_LOWER_BOUND", outside_violations)

    def test_q_projection_rejects_arbitrage_and_unbounded_tail_claims(self) -> None:
        broken = (
            CallPriceNode(50.0, 60.0, ("c50",)),
            CallPriceNode(90.0, 70.0, ("c90",)),
            CallPriceNode(110.0, 5.0, ("c110",)),
        )
        with self.assertRaises(ValueError):
            _project_q_from_calls(
                broken, forward=100, discount_factor=1, terminal_upper_support=150
            )
        nodes = tuple(CallPriceNode(k, 1.0, (f"c{k:g}",)) for k in (80.0, 90.0, 100.0))
        with self.assertRaises(ValueError):
            _project_q_from_calls(nodes, forward=100, discount_factor=1, terminal_upper_support=100)

    def test_calendar_total_variance_must_not_fall_at_matched_moneyness(self) -> None:
        first = datetime(2026, 1, 1, tzinfo=UTC)
        points = (
            TotalVariancePoint(first, 0.0, 0.02),
            TotalVariancePoint(first + timedelta(days=7), 0.0, 0.03),
            TotalVariancePoint(first + timedelta(days=30), 0.0, 0.025),
        )
        check = check_calendar_total_variance(points)
        self.assertFalse(check.valid)
        self.assertEqual(len(check.violations), 1)
        self.assertAlmostEqual(discount_from_continuous_rate(0.05, 1.0), math.exp(-0.05))

    def test_physical_returns_are_nonoverlapping_and_deterministic(self) -> None:
        start = datetime(2026, 1, 1, tzinfo=UTC)
        prices = (100.0, 110.0, 100.0, 120.0, 100.0)
        points = tuple(
            _PricePoint(
                capture_session_id="synthetic-session",
                continuity_id="continuity-001",
                connection_id="connection-001",
                raw_record_sequence=10 + index,
                available_utc=start + timedelta(seconds=60 * index),
                price=price,
                record_id=str(index),
            )
            for index, price in enumerate(prices)
        )
        pairs = _nonoverlapping_horizon_pairs(
            points, horizon_seconds=60, alignment_tolerance_seconds=0.0
        )
        returns = tuple(pair.log_return for pair in pairs)
        self.assertEqual(len(pairs), 4)
        self.assertAlmostEqual(returns[0], math.log(1.1))
        self.assertAlmostEqual(returns[1], math.log(100.0 / 110.0))
        self.assertTrue(
            all(pair.end_raw_record_sequence > pair.start_raw_record_sequence for pair in pairs)
        )
        statistics = _summarize_physical_returns(
            returns,
            starting_reference_price=100.0,
            horizon_seconds=60,
        )
        self.assertIs(type(statistics), PhysicalReturnStatistics)
        self.assertEqual(statistics.result_scope, "NON_AUTHORITATIVE_RETURN_STATISTICS")
        self.assertEqual(statistics.probabilities, (0.25, 0.25, 0.25, 0.25))
        self.assertEqual(
            statistics.standard_error_mean_log_return,
            statistics.sample_std_log_return / math.sqrt(4),
        )
        self.assertTrue(math.isfinite(statistics.sample_skewness_log_return))
        self.assertIsNotNone(statistics.sample_excess_kurtosis_log_return)
        self.assertFalse(hasattr(statistics, "data_identity"))

    def test_physical_pairing_fails_closed_on_nonforward_sequence_or_unknown_continuity(
        self,
    ) -> None:
        start = datetime(2026, 1, 1, tzinfo=UTC)
        points = (
            _PricePoint("session", "continuity", "connection", 11, start, 100.0, "start"),
            _PricePoint(
                "session",
                "continuity",
                "connection",
                10,
                start + timedelta(seconds=60),
                101.0,
                "end",
            ),
        )
        with self.assertRaisesRegex(ValueError, "strictly increasing raw sequence"):
            _nonoverlapping_horizon_pairs(
                points, horizon_seconds=60, alignment_tolerance_seconds=0.0
            )
        unsupported = (_PricePoint("session", "continuity", "", 1, start, 100.0, "unknown"),)
        with self.assertRaisesRegex(ValueError, "verified identity"):
            _nonoverlapping_horizon_pairs(
                unsupported, horizon_seconds=60, alignment_tolerance_seconds=0.0
            )

    def test_physical_pairing_does_not_cross_unknown_gap_within_continuity(self) -> None:
        start = datetime(2026, 1, 1, tzinfo=UTC)
        points = tuple(
            _PricePoint(
                "session",
                "continuity",
                "connection",
                sequence,
                start + timedelta(seconds=60 * index),
                100.0 + index,
                str(index),
            )
            for index, sequence in enumerate((10, 12, 13))
        )
        pairs = _nonoverlapping_horizon_pairs(
            points,
            horizon_seconds=60,
            alignment_tolerance_seconds=0.0,
            unknown_gap_sequences=(11,),
        )
        self.assertEqual(len(pairs), 1)
        self.assertEqual(
            (pairs[0].start_raw_record_sequence, pairs[0].end_raw_record_sequence), (12, 13)
        )

    def test_synthetic_physical_statistics_cannot_mint_or_satisfy_production_pstar(self) -> None:
        statistics = _summarize_physical_returns(
            (0.01, -0.02, 0.03), starting_reference_price=100.0, horizon_seconds=60
        )
        with self.assertRaises(TypeError):
            PhysicalDistribution()
        with self.assertRaises(TypeError):
            require_authoritative_physical_distribution(statistics)  # type: ignore[arg-type]

        forged = object.__new__(PhysicalDistribution)
        with self.assertRaises(TypeError):
            require_authoritative_physical_distribution(forged)
        expiry = datetime(2026, 1, 1, 1, tzinfo=UTC)
        portfolio = TerminalPortfolio(
            legs=(OptionLeg("call", 100.0, 1, 1.0, expiry),),
            expiry_utc=expiry,
            terminal_cash_adjustment_usdc=0.0,
        )
        with self.assertRaises(TypeError):
            summarize_terminal_payoff_under_physical(
                portfolio,
                statistics,  # type: ignore[arg-type]
            )

    def test_q_distribution_cannot_enter_physical_payoff_summary(self) -> None:
        support = (0.0, 50.0, 90.0, 110.0, 150.0, 200.0)
        probabilities = (0.02, 0.08, 0.20, 0.30, 0.25, 0.15)
        nodes = tuple(
            CallPriceNode(
                strike,
                sum(
                    max(terminal - strike, 0.0) * probability
                    for terminal, probability in zip(support, probabilities, strict=True)
                ),
                (f"c{strike:g}",),
            )
            for strike in (50.0, 90.0, 110.0, 150.0)
        )
        q_distribution = _project_q_from_calls(
            nodes, forward=122.5, discount_factor=1.0, terminal_upper_support=200.0
        )
        cutoff = datetime(2026, 1, 1, tzinfo=UTC)
        portfolio = TerminalPortfolio(
            legs=(OptionLeg("call", 100, 1, 1.0, cutoff + timedelta(hours=1)),),
            expiry_utc=cutoff + timedelta(hours=1),
            terminal_cash_adjustment_usdc=0.0,
        )
        with self.assertRaises(TypeError):
            summarize_terminal_payoff_under_physical(portfolio, q_distribution)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
