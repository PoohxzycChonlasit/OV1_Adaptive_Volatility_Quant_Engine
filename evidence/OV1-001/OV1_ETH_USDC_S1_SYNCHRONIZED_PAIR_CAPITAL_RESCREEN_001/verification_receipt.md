# Verification receipt

## Identity and scope

- Mission: OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_001
- Session: s1-pair-rescreen-096f1389bf9994471d10fe06
- Source class: real public read-only Deribit observation; purpose: engineering-only paired-book observability and conditional capital screen.
- Capture budget used: 3/8 public RPC requests; 1/1 WebSocket sessions; one public/subscribe RPC with 2 channels; elapsed 2.618414 seconds; no retries or redirects.
- No orders, paper strategy evaluations, fills, private APIs, or capital actions occurred.

## Reproduction commands and results

Commands were run from the repository root.

| Command | Result |
|---|---|
| PYTHONPATH=src; .venv/Scripts/pytest.exe -q -o addopts='' tests/test_eth_usdc_options_book_stream_008.py tests/test_eth_usdc_minimum_size_fee_risk_sensitivity_001.py | PASS, 30 tests |
| .venv/Scripts/ruff.exe check src/ov1/market/deribit/eth_usdc_options_stream.py tests/test_eth_usdc_options_book_stream_008.py --select E4,E7,E9,F | PASS |
| python -m py_compile src/ov1/market/deribit/eth_usdc_options_stream.py tests/test_eth_usdc_options_book_stream_008.py evidence/OV1-001/OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_001/capture_pair.py evidence/OV1-001/OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_001/verify_capture.py | PASS |
| python evidence/OV1-001/OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_001/verify_capture.py | PASS; independently recomputed 3 REST and 1 WebSocket-frame hashes; network used by verifier: 0 |
| .venv/Scripts/mypy.exe src/ov1/market/deribit/eth_usdc_options_stream.py | NOT PASS: two existing typing findings at lines 508 and 1338 (Decimal exponent abs typing; unused websocket import type-ignore). No in-scope runtime regression is indicated by these findings. |

The initial system-Python pytest invocation failed during collection because src was not on its import path; no tests ran in that invocation. The successful run explicitly set PYTHONPATH=src. System Python did not have Ruff or mypy installed; the repository-local tools were used. A broad formatter check of the legacy stream module/test file was previously not clean due to pre-existing unformatted regions; whole-file reformatting was avoided.

## Independent artifact checks

- Raw Call instrument response hash matched: 5be3757e43b6fcb0d82f2acd09eda9bf3aca64321a0935970df14855de228c32.
- Raw Put instrument response hash matched: 8b0e614bf0d172bac486e57d2ec6f2006d8433bbbed0c3b8e2f30bb0677bcca1.
- Raw eth_usdc index response hash matched: 13d1a4a466c3b4ef4feb3862bdcd1f673f1b05f52720300d99ec2102523e972f.
- Raw acknowledgment frame hash matched: 7bdc9fb301bcce0eff9527c6c23f641d3769b0a60acef2a1e1f50e254032c704.
- Acknowledgment request ID matched; returned channel set was exact and unique, but order differed. The archived pre-repair capture correctly records the then-current rejection.
- Capture receipt records 0 accepted events, 0 as-of checkpoints, 0 strategy evaluations, 0 paper orders/fills, and 0 exchange orders.
- Preflight account-checkpoint database SHA-256: 97777d3d92716527f9d0d55477e95c95cd24b0351de36833b15a202d985a3499. Its prior manifest SHA-256: b8294a7594bcb1b59e441b7fafa05b68cf240ccbf54b80660c9ffa298310af1e.

## Code identity

- src/ov1/market/deribit/eth_usdc_options_stream.py SHA-256: 2044b65b9bed4a866a0f4c68dc78250ca394bb21789870ceb2869f5d2d61a3c1.
- tests/test_eth_usdc_options_book_stream_008.py SHA-256: 799ad3d819cacb7ae4a9d024ed05c10ff8b4bc66dc18119e354f8658cc5acda9.

The working tree was already broadly dirty and contained multiple linked worktrees before this mission. No staging, commit, push, merge, deployment, cleanup, or unrelated worktree mutation occurred.

