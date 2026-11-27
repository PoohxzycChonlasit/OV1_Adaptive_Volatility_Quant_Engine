# Independent date-window qualification receipt

**Mission:** `OV1_ETH_USDC_INDEPENDENT_DATE_WINDOW_QUALIFICATION_001`  
**Evaluated:** 2026-11-09 UTC  
**Verdict:** `INDEPENDENCE_UNPROVEN`  
**Mission:** **NOT CLOSED** — no authoritative independent boundary was available.

## Scope and method

This is a metadata-only boundary qualification, not a holdout audit. The immediately preceding capture mission had already inspected the allowlisted non-sensitive incident metadata and concluded at G1 that both date exclusions were `UNKNOWN`. I did not reopen those incident files or repeat that inspection. I reused that result and made exact-line lookups in its SHA-256 manifest to bind the prior receipt and source-metadata references. No protected observations, features, prices, outcomes, or returns were opened or searched.

## Temporal-separation decision

No authoritative metadata-only source establishes all of the following:

- The M033 protected cohort's UTC start and end boundaries, including whether the end is inclusive or exclusive.
- The Mission013 quarantine's UTC date boundaries and how its quarantined records map to those dates.
- Applicable embargo and reuse restrictions for a new prospective research cohort.
- Source-of-record provenance and authorization for the boundary attestation.

Therefore, no future observation window can presently be demonstrated to fall outside both protected scopes. I did not select or freeze a future window and did not initiate market acquisition.

## Single missing authoritative source

The missing item is one consolidated **OV1 Protected-Cohort Boundary Attestation**, issued by the authorized data-governance custodian(s) for both M033 and Mission013. It must be metadata-only and include UTC boundary dates and inclusivity, embargo/reuse rules, source-of-record and version, attesting custodian authority, attestation time, and a cryptographic hash. It must contain no market observations, features, outcomes, returns, forecast errors, or prices.

Until that attestation exists, temporal separation is **UNKNOWN**. I will not infer a boundary from file names, mission dates, or the current date.

## Provenance and contamination limitations

The previous G1 receipt is `evidence/OV1-001/OV1_ETH_USDC_INDEPENDENT_STRADDLE_OBSERVATION_CAPTURE_001/report.md`. Its SHA-256, as recorded in that mission's verified manifest, is `8f1f3fdef85e038ce7be5d86e035ce3c295c509f5ec2fbd4fb018021ad03f320`.

That previous manifest also binds the reused S1 incident-impact record (`dd1b382918cd91653198e50a532985615eab1be13758bd8321104269df3bd937`), S1 allowlist (`ba4bc616c271429499cf58d3981b1e09cf0e815055ca69d73613c7dc0730e399`), and prior admission result (`82cacd2887b9a99dc34c783e88323d5fbc845e8ca6c67c2d0531c11dea243679`). These are copied from the verified prior manifest; no underlying incident file was reopened in this mission. Current receipt artifacts have a separate SHA-256 manifest in this directory.

The earlier M033 content traversal is confirmed, while what protected filenames or outcomes were visible remains unknown. Mission013 records and linked outcomes remain quarantined because their relation to the M033 date range is unknown. Even if a future date boundary is later attested, temporal separation alone will not erase this historical information-contamination uncertainty; it must remain separately disclosed and governed.

## Prospective protocol status

No prospective capture protocol or date window was frozen because temporal separation is not verified. The original S1 preregistration, including the 100-window minimum and its existing rules, remains unchanged. No old outcomes were used to choose protocol parameters, and no Alpha evaluation occurred.

## Status

- **VERIFIED:** the previous mission stopped at G1 with `INDEPENDENCE_NOT_ESTABLISHED`; its verified receipt and source-metadata hashes are bound above.
- **UNKNOWN:** authoritative M033/Mission013 boundaries, embargo/reuse permissions, and any temporally independent prospective window.
- **Acquisition:** none; zero market-data requests and subscriptions.
- **Mission:** **NOT CLOSED**. Overall MVP remains **NOT CLOSED**; Alpha remains **NOT VALIDATED**; normal mode remains **NO_TRADE**.

## Exactly one next product experiment

`OV1_ETH_USDC_PROTECTED_COHORT_BOUNDARY_ATTESTATION_001` — obtain and verify the single metadata-only attestation specified above; stop with `INDEPENDENCE_UNPROVEN` if it cannot establish a prospective interval outside both quarantines.
