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
- When a current official rule is documented but its true exchange effective date is unknown, a fact may carry a separate durable-evidence research-availability boundary in its value. Consumers may use that rule only at or after the boundary specified for the decision/event; this is OV1 evidence availability, never an exchange effective date. Keep `effective_from_utc` and `effective_from_text` null for the unsupported economic start, and leave earlier historical application unresolved.
- A truth-pack version is an immutable research snapshot label. New retrievals should create a reviewed version and update `supersedes` where an older fact is replaced.
- Every runtime-backed fact declares `STRUCTURAL_RUNTIME_CONFIRMATION`, `POINT_IN_TIME`, `TTL_BOUNDED`, or `HISTORICAL_ONLY`; facts without runtime observations use `STATIC_VERSIONED`. No TTL is assigned to the current financial runtime facts. A `POINT_IN_TIME` value is current only at its exact capture time; `TTL_BOUNDED` requires a positive explicit TTL; `HISTORICAL_ONLY` never resolves as current. Structural product facts can remain current under their documented effective window even when their corroborating capture is old.
- Dynamic facts (limits, current listing set, endpoint availability, account configuration) require runtime refresh. Historical observations remain timestamped evidence and are not promoted into permanent truth. `current_facts()` resolves only current truth; `fact_by_id()` retains direct access to the historical fact record and its observation IDs.
- `file_sha256` is the independently recomputable snapshot-file hash. `normalized_payload_sha256` hashes the stored normalized fields. `response_sha256` is preserved as a capture-recorded response-result digest; because raw response data is not stored, it is not independently recomputable from repository artifacts.

## Consumer rules

Use `load_truth_pack` to validate model references, observation files, and all three hash scopes. `current_facts` applies effective windows and runtime temporal rules; runtime metadata missing from a direct fact-only currentness check fails closed. A consumer must also check linked contradiction, scope-exception, and coverage entries for its use case; a “current” document fact is not automatically an execution authorization.
