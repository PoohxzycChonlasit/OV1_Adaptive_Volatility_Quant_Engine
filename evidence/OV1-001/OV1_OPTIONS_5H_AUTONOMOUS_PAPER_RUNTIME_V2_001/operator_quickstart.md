# Operator quickstart — offline USDT options paper runtime

## Safety

This is an offline controlled-fixture simulator. It does not connect to Bybit or Deribit and cannot submit orders. The fixture values are not a current quote, offer, fill or Alpha evidence. Use a new empty state directory for a fresh replay; never delete or reuse a state directory to hide an integrity error.

## Run the recorded 80-hour demonstration

From F:\quant\OV1_Adaptive_Volatility_Quant_Engine in PowerShell:

    $env:PYTHONPATH = 'src'
    py -3.12 -m ov1.runtime.options_paper_offline run --fixture "evidence\OV1-001\OV1_OPTIONS_5H_AUTONOMOUS_PAPER_RUNTIME_V2_001\fixtures\accelerated_soak_80h.jsonl" --state-dir "evidence\OV1-001\OV1_OPTIONS_5H_AUTONOMOUS_PAPER_RUNTIME_V2_001\runs\accelerated-soak-80h-v2\state" --no-network --no-orders

The recorded invocation completed with 80.0 simulated hours, 10 input events, 3 risk-approved entries, 3 settlements, 3 risk rejections, 2 NO_TRADE decisions, ending cash 104.996000 USDT, zero network attempts and zero order attempts.

## Inspect, replay and stop

Inspect the durable state:

    py -3.12 -m ov1.runtime.options_paper_offline inspect --state-dir "evidence\OV1-001\OV1_OPTIONS_5H_AUTONOMOUS_PAPER_RUNTIME_V2_001\runs\accelerated-soak-80h-v2\state" --no-network --no-orders

Resume/replay without duplicating money movement:

    py -3.12 -m ov1.runtime.options_paper_offline resume --fixture "evidence\OV1-001\OV1_OPTIONS_5H_AUTONOMOUS_PAPER_RUNTIME_V2_001\fixtures\accelerated_soak_80h.jsonl" --state-dir "evidence\OV1-001\OV1_OPTIONS_5H_AUTONOMOUS_PAPER_RUNTIME_V2_001\runs\accelerated-soak-80h-v2\state" --no-network --no-orders

The recorded resume processed zero new events and preserved the runtime event-log SHA-256 and ending cash.

An operator stop demo is recorded at runs\operator-stop-demo-v2. Its fixture was paused after one NO_TRADE event; the CLI stop command wrote the durable halt marker; a resumed process returned the halted status without approving or submitting a risk entry. For an active run, use:

    py -3.12 -m ov1.runtime.options_paper_offline stop --state-dir "<state directory>" --no-network --no-orders

## Focused verification

    $env:PYTHONPATH = 'src'
    py -3.12 -m pytest -q -o addopts= tests/test_options_paper_offline_runtime.py tests/test_usdt_paper_lifecycle.py tests/test_options_paper_adapter.py tests/test_unified_paper_journal_expiry.py tests/test_risk_numeric_contract.py tests/test_paper_round_trip.py tests/test_paper_journal_api.py tests/test_paper_decision_loop.py tests/test_paper_bankroll_projection.py

The final recorded run passed 191 tests and 85 subtests; one symbolic-link creation test was skipped because this Windows account lacks the required symbolic-link privilege. The same state-path guard branch is exercised by a deterministic reparse-point test, and hard-link rejection executes on this host.

## Receipts

- Final CLI output, state, per-cycle journals and resume output: runs\accelerated-soak-80h-v2.
- Safe-stop CLI output and state: runs\operator-stop-demo-v2.
- Independent Decimal cash-flow reconciliation: independent_nav_reconciliation.json, reproduced by independent_nav_oracle.py.
- Focused test log: test-results\final-focused-regressions.log.
- Full run inventory and hashes: final_manifest.json.
