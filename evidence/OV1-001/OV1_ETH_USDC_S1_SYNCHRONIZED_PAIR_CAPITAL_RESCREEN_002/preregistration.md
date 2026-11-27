# OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_002

Frozen: 2026-11-10T06:56:26Z, before this mission's market requests.

Reuse the exact pair ETH_USDC-10NOV26-2120-C / ETH_USDC-10NOV26-2120-P at the original expiry 2026-11-10T08:00:00Z and strike 2120. No chain search or replacement. Require both exact instruments active/open and at least 61 minutes to expiry at request start, matching the original preregistration.

Public read-only Deribit Production only. Maximum 8 public REST/JSON-RPC requests, one WebSocket connection, one public/subscribe request with exactly two frozen 100ms book channels, and 120 seconds. No retries, redirects, reconnect, or second capture. Existing bounded runner and collector only.

Preserve exact unique channel-set acknowledgment validation independent of ordering; reject missing, extra, duplicate, or mismatched channels. Keep independent Call and Put change_id chains. Require valid initial snapshots, then preserve incremental updates and raw bytes with timestamps/hashes.

Original gates unchanged: venue last-book-change skew <=100 ms; local receive-time skew <=2,000 ms; positive open uncrossed two-sided books and at least 0.1 ETH depth on each side; existing cost, fee and reserve assumptions. Unknown absolute UTC error continues to block actionability. Keep the causal as-of diagnostic separate from strict admission.

Only if complete two-sided books are reconstructed, screen 0.1 ETH per leg with the existing ask-depth, 3 bp taker, 12.5% premium fee cap, one adverse effective tick per leg, and separate one-tick risk reserves. Paper equity 100 USDC, aggregate risk ceiling 5 USDC, quantity always zero. No strategy evaluation, orders, fills, private APIs, wallet or capital.

Stop after this bounded attempt. No M033/OOS or quarantined Mission013 access; no Alpha evaluation, clock/fee research, new engine, dashboard, harness, or Git delivery.

Preflight repair regression before capture: tests/test_eth_usdc_options_book_stream_008.py, 23 passed at 2026-11-10T06:55Z.
