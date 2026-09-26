# Source and Version Policy

`configs/market_truth/deribit_btc_usdc.yaml` is the only authored truth store. It contains source metadata, atomic facts, observation references, contradictions, and coverage. The JSON source inventory, contradiction report, and evidence receipt are derived evidence.

## Precedence

1. Current official product-specific Deribit documentation for mechanics in its product scope.
2. Official Deribit API reference for method, field, transport, and access-scope contracts.
3. Official support articles for fees, settlement, margin, collateral, subaccounts, and listing policy in their stated scope.
4. Official rulebook only for the named Deribit FZE legal entity.
5. Public runtime responses only for the response actually observed at the recorded timestamp.

When primary sources disagree, preserve both source references and record scope, recency, specificity, resolution basis, uncertainty, and the consumers that must remain blocked. A runtime snapshot cannot resolve legal/product rules or account-effective truth.

## Dates, hashes, and updates

- All retrieved times are UTC. Page update dates are preserved as published; relative updates remain text when the official page does not provide an exact date.
- `content_sha256` covers retrieved HTTP response body bytes, not a normalized extract. Missing hashes are explicitly null; no digest is guessed.
- Exact effective dates use UTC timestamps. Approximate effective periods use `effective_from_text` and never an invented boundary date.
- A truth-pack version is an immutable research snapshot label. New retrievals should create a reviewed version and update `supersedes` where an older fact is replaced.
- Dynamic facts (limits, current listing set, endpoint availability, account configuration) require runtime refresh. Historical observations remain timestamped evidence and are not promoted into permanent truth.

## Consumer rules

Use `load_truth_pack` to validate model references and observation files. Use `current_facts` to exclude unknown, dynamic, account-specific, and conflicted facts. A consumer must also check the linked contradiction/coverage entries for its use case; a “current” document fact is not automatically an execution authorization.
