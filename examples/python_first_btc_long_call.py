r"""Run a reproducible synthetic BTC Long Call comparison.

Example:
  $env:PYTHONPATH = "src"
  python examples/python_first_btc_long_call.py --output-dir "$env:TEMP\ov1-options-lab"
"""
from __future__ import annotations

import argparse
import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from ov1.research.options_lab import export_sweep, run_parameter_sweep
from ov1.strategies.btc_long_call import BtcLongCallParameters


def example_parameters() -> BtcLongCallParameters:
    """Explicit synthetic assumptions; none are calibrated venue or risk rules."""
    return BtcLongCallParameters(
        target_delta=Decimal("0.50"),
        days_to_expiry=Decimal("7"),
        maximum_entry_iv=Decimal("0.85"),
        stop_loss_fraction=Decimal("0.50"),
        take_profit_fraction=Decimal("1.00"),
        holding_period_hours=24,
        risk_per_trade_fraction=Decimal("0.05"),
        fee_bps_per_side=Decimal("10"),
        spread_bps_full=Decimal("10"),
        slippage_bps_per_side=Decimal("15"),
        fee_reserve_usdc=Decimal("1.00"),
        stress_reserve_bps=Decimal("25"),
        quantity_step_btc=Decimal("0.001"),
        minimum_quantity_btc=Decimal("0.001"),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=3401)
    args = parser.parse_args()

    base = example_parameters()
    trials = (
        base,
        replace(base, target_delta=Decimal("0.35")),
        replace(base, maximum_entry_iv=Decimal("0.70")),
    )
    sweep = run_parameter_sweep(trials, seed=args.seed, observation_count=168)
    exported = export_sweep(sweep, args.output_dir)
    print(
        json.dumps(
            {
                "classification": sweep.classification,
                "seed": sweep.seed,
                "path_sha256": sweep.path_sha256,
                "trials": [
                    {
                        "index": index,
                        "parameters": {
                            "target_delta": str(trial.parameters.target_delta),
                            "maximum_entry_iv": str(trial.parameters.maximum_entry_iv),
                        },
                        "net_pnl_usdc": str(trial.net_pnl_usdc),
                        "max_drawdown_fraction": str(trial.maximum_drawdown_fraction),
                        "completed_trades": trial.completed_trades,
                        "fees_paid_usdc": str(trial.fees_paid_usdc),
                        "replay_consistent": trial.journal_replay_consistent,
                    }
                    for index, trial in enumerate(sweep.trials)
                ],
                "exports": exported,
                "alpha_claim": False,
            },
            sort_keys=True,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
