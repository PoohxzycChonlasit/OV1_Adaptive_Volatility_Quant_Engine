# Current Handoff

## Current state

OV1 now has an independent Git repository and a frozen central domain contract set for runtime, evidence, capital, capability, strategy, no-trade reasons, model/data validity, order intents, fills, risk decisions, and promotion state. The implementation commit is `c603cdbe6216ad83b2f122829df5b6b62fd05747`. Volume I and Volume II root documents were byte-verified against their `docs/canonical/` copies. The codebase contains mathematical/safety primitives and a read-only public Deribit HTTP client. Live execution is absent by design. See `evidence/OV1-000A-R1_EVIDENCE_RECEIPT.json` for hashes, commands, checks, and parent-repository proof.

## Next recommended bounded task

`OV1-000B_VERSIONED_DERIBIT_MARKET_ACCOUNT_FEE_SETTLEMENT_TRUTH_PACK`

Freeze Deribit BTC option market, account, fee, instrument, and settlement facts from versioned primary sources. Keep the collector read-only and do not add private API calls or live execution.

## Required verification

- capture source URLs, retrieval timestamps, hashes, and effective dates;
- distinguish documented exchange facts from empirical OV1 assumptions;
- preserve live gate false and owner authorization absent;
- no private API or order placement.

Use `.ai/prompts/HANDOFF_TEMPLATE.md` after completing work.
