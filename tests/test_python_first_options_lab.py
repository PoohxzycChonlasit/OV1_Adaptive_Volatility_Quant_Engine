from __future__ import annotations

import json
import socket
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.quant.valuation.black76 import (
    black76_call_metrics,
    black76_call_strike_for_delta,
)
from ov1.research.options_lab import (
    export_sweep,
    run_parameter_sweep,
    run_synthetic_simulation,
)
from ov1.strategies.btc_long_call import (
    BtcLongCallAction,
    BtcLongCallParameters,
    decide_btc_long_call,
)


def parameters() -> BtcLongCallParameters:
    return BtcLongCallParameters(
        target_delta=Decimal("0.50"),
        days_to_expiry=Decimal("7"),
        maximum_entry_iv=Decimal("0.85"),
        stop_loss_fraction=Decimal("0.50"),
        take_profit_fraction=Decimal("1.00"),
        holding_period_hours=12,
        risk_per_trade_fraction=Decimal("0.05"),
        fee_bps_per_side=Decimal("10"),
        spread_bps_full=Decimal("10"),
        slippage_bps_per_side=Decimal("15"),
        fee_reserve_usdc=Decimal("1.00"),
        stress_reserve_bps=Decimal("25"),
        quantity_step_btc=Decimal("0.001"),
        minimum_quantity_btc=Decimal("0.001"),
    )


def test_black76_price_greeks_and_delta_strike_invariants() -> None:
    metrics = black76_call_metrics(
        forward_usdc_per_btc=Decimal("100"),
        strike_usdc_per_btc=Decimal("100"),
        annualized_volatility=Decimal("0.2"),
        time_to_expiry_years=Decimal("1"),
    )
    assert metrics.call_price_usdc_per_btc == Decimal("7.96556746")
    assert abs(metrics.forward_delta - Decimal("0.53982784")) <= Decimal("0.00000001")
    assert metrics.gamma_per_forward > 0
    assert metrics.vega_per_absolute_volatility > 0

    strike = black76_call_strike_for_delta(
        forward_usdc_per_btc=Decimal("60000"),
        target_forward_delta=Decimal("0.50"),
        annualized_volatility=Decimal("0.70"),
        time_to_expiry_years=Decimal("7") / Decimal("365"),
    )
    selected = black76_call_metrics(
        forward_usdc_per_btc=Decimal("60000"),
        strike_usdc_per_btc=strike,
        annualized_volatility=Decimal("0.70"),
        time_to_expiry_years=Decimal("7") / Decimal("365"),
    )
    assert abs(selected.forward_delta - Decimal("0.50")) < Decimal("0.000001")


def test_strategy_has_cash_fallback_and_fixed_exit_logic() -> None:
    config = parameters()
    cash = decide_btc_long_call(
        config,
        implied_volatility=Decimal("0.90"),
        bar_index=0,
        observation_count=48,
    )
    assert cash.action is BtcLongCallAction.CASH

    entry = decide_btc_long_call(
        config,
        implied_volatility=Decimal("0.70"),
        bar_index=0,
        observation_count=48,
    )
    assert entry.action is BtcLongCallAction.BUY_CALL

    stop = decide_btc_long_call(
        config,
        implied_volatility=Decimal("0.70"),
        bar_index=1,
        observation_count=48,
        current_bid=Decimal("4.00"),
        entry_fill_price=Decimal("10.00"),
        entry_bar_index=0,
    )
    assert stop.action is BtcLongCallAction.CLOSE_CALL
    assert stop.reason == "STOP_LOSS"


def test_synthetic_round_trip_uses_risk_gate_journal_and_no_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden_network(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("offline options lab attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", forbidden_network)
    result = run_synthetic_simulation(parameters(), seed=3401, observation_count=72)

    assert result.classification == "SYNTHETIC_SCENARIO_ONLY"
    assert result.starting_nav_usdc == Decimal("100.00")
    assert result.ending_cash_usdc.is_finite()
    assert result.completed_trades > 0
    assert result.paper_fill_count == result.completed_trades * 2
    assert result.risk_decision_event_count == result.observation_count
    assert result.journal_replay_consistent
    assert result.journal_session_count == len(result.journal_sessions)
    assert result.journal_sessions[0].starting_cash_usdc == Decimal("100.00")
    assert all(item.replay_consistent for item in result.journal_sessions)
    assert all(
        after.starting_cash_usdc == before.ending_cash_usdc
        for before, after in zip(
            result.journal_sessions, result.journal_sessions[1:], strict=False
        )
    )
    assert result.journal_sessions[-1].ending_cash_usdc == result.ending_cash_usdc
    assert result.external_market_data_requests == 0
    assert result.exchange_order_attempts == 0
    assert result.fees_paid_usdc > 0
    assert result.buy_turnover_usdc > 0
    assert result.sell_turnover_usdc > 0
    assert result.net_pnl_usdc == result.ending_cash_usdc - result.starting_nav_usdc
    assert all(trade.quantity_btc % Decimal("0.001") == 0 for trade in result.trades)


def test_same_seed_sweep_compares_net_scenarios_and_exports_hashes(tmp_path: Path) -> None:
    base = parameters()
    variants = (
        base,
        replace(base, target_delta=Decimal("0.35")),
        replace(base, maximum_entry_iv=Decimal("0.70")),
    )
    sweep = run_parameter_sweep(variants, seed=3501, observation_count=72)
    assert len({trial.path_sha256 for trial in sweep.trials}) == 1
    assert [trial.path_sha256 for trial in sweep.trials] == [sweep.path_sha256] * 3
    assert all(trial.classification == "SYNTHETIC_SCENARIO_ONLY" for trial in sweep.trials)
    assert sweep.trials[0].trades[0].entry_time_utc.startswith("2020-01-01T")

    first = export_sweep(sweep, tmp_path / "first")
    repeated = run_parameter_sweep(variants, seed=3501, observation_count=72)
    second = export_sweep(repeated, tmp_path / "second")
    assert first["json_sha256"] == second["json_sha256"]
    assert first["csv_sha256"] == second["csv_sha256"]
    payload = json.loads(Path(first["json"]).read_text(encoding="utf-8"))
    assert payload["classification"] == "SYNTHETIC_SCENARIO_ONLY"
    assert payload["selection_warning"]
    assert len(payload["trials"]) == 3
    sessions = payload["trials"][0]["paper_journal"]["sessions"]
    assert sessions
    assert all(session["replay_consistent"] for session in sessions)
    assert Path(first["manifest"]).is_file()


def test_parameters_reject_invalid_risk_and_cost_values() -> None:
    with pytest.raises(ValueError, match="risk_per_trade_fraction"):
        replace(parameters(), risk_per_trade_fraction=Decimal("0"))
    with pytest.raises(ValueError, match="holding period"):
        replace(
            parameters(),
            days_to_expiry=Decimal("0.5"),
            holding_period_hours=12,
        )
