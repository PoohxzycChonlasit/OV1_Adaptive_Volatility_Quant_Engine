# Verification receipt — rescreen 002

## Mission and acquisition identity

- Mission: OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_002
- Session: s1-pair-rescreen-065ad849b69134cfac85c1f6
- Preflight: PASS at 2026-11-10T06:57:23.725705Z; exact pair active/open, matching strike and expiry, 3,756.274295 seconds to expiry at request start and 3,755.380503 seconds at subscription.
- Acquisition: 3/8 public read-only RPC requests, 1/1 WebSocket session, one public/subscribe RPC with two exact channels, 118.205725 seconds, 71 raw frames. No retries, redirects, reconnection, or second acquisition.
- Source classification: REAL_PUBLIC_MARKET_OBSERVATION; purpose: S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_ENGINEERING_ONLY.

## Offline reproduction

| Command | Result |
|---|---|
| PYTHONPATH=src; .venv/Scripts/pytest.exe -q -o addopts='' tests/test_eth_usdc_options_book_stream_008.py tests/test_eth_usdc_minimum_size_fee_risk_sensitivity_001.py | PASS, 30 tests |
| .venv/Scripts/ruff.exe check src/ov1/market/deribit/eth_usdc_options_stream.py tests/test_eth_usdc_options_book_stream_008.py evidence/OV1-001/OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_002/capture_pair.py evidence/OV1-001/OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_002/verify_capture.py --select E4,E7,E9,F,I | PASS |
| python -m py_compile src/ov1/market/deribit/eth_usdc_options_stream.py tests/test_eth_usdc_options_book_stream_008.py evidence/OV1-001/OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_002/capture_pair.py evidence/OV1-001/OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_002/verify_capture.py | PASS |
| python evidence/OV1-001/OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_002/verify_capture.py | PASS; network used by verifier: 0 |
| .venv/Scripts/ruff.exe format --check evidence/OV1-001/OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_002/verify_capture.py | PASS after formatting the new verifier |

The capture runner file is preserved as executed; a formatter check reports a formatting-only difference in that evidence script. It was not rewritten after acquisition. Its Ruff correctness checks and compilation pass. No production adapter source was changed in mission 002. The focused test file was extended with negative acknowledgment cases for missing and extra channels, alongside the existing duplicate-channel case.

## Independent reconstruction

- Acknowledgment request ID matched. Returned channels were Put then Call; the exact unique channel set was accepted.
- All 3 raw REST responses and 71 raw WebSocket frames matched SHA-256 and byte-count receipts.
- Two snapshots were priming-only. Call and Put chains independently reconstructed through 45 and 23 updates with no prev_change_id mismatch or gap.
- 70 events remained OBSERVED_UNQUALIFIED / ACTIONABILITY_BLOCKED / ABSOLUTE_CLOCK_DRIFT_BOUND_UNKNOWN.
- All 69 as-of states were re-derived from the latest already-processed event for each leg at each checkpoint; 138 leg-state causality checks passed.
- Original strict status: 63 FAILED, 6 NOT_ESTABLISHED, 0 PASS. Strict thresholds remained 100 ms venue event skew and 2,000 ms local receive skew; absolute clock error remained unknown.
- Independently recalculated the 0.1 ETH-per-leg ask debit, fee on stressed ask after one adverse tick, separate policy reserve, cash debit, and aggregate risk for all 69 chronological as-of states. All were modeled within cap only; none were strict-admissible or actionable.
- Paper checkpoint: archived SQLite integrity_check=ok, one SESSION_OPENED event, initial cash 100 USDC; capture made zero strategy evaluations, paper orders, fills, or exchange orders. Decision quantity stayed zero.

The full reconstruction is recorded in independent_verification.json. Manifest generation and independent verification results are in sha256_manifest.json and the final project handoff.

