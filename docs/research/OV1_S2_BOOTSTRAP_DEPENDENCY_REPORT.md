# OV1 S2 P* Bootstrap Dependency Report

**Review date:** 2026-10-08
**Disposition:** PSTAR_BOOTSTRAP_INSUFFICIENT; PSTAR_ADEQUACY=NOT_ASSESSED.
**Scope:** source-bound historical eligibility under the frozen causal availability rule. No historical replay, new outcome request, capture, or OOS inspection was performed for this report.

## Evidence inventory

| Evidence | Observed content | Eligible as an S2 P* training pair? |
|---|---|---:|
| Committed Deribit public probe | Five btc_usdc delivery-price dates, 2026-10-02 through 2026-10-06; successful response requested offset 0/count 5 and reported records_total=1,672 | NO by itself: outcomes only, no paired S2 decision reference |
| Probe retrieval and durable availability | Retrieval completed 2026-10-06 14:54:47.028799 UTC; first durable repository commit containing the response was f029e170eea75f4fe710451156988ef6f2ddae8b, committed 2026-10-06 15:28:03 UTC | Availability boundary for these outcomes; cannot be backdated to expiry |
| Four-hour capture receipt | Three one-hour index-return diagnostics | NO: not the S2 official-delivery-price pair or horizon; receipt says no replay-issued P* distribution or empirical sufficiency |
| Synthetic fixtures | Test-only rows and values | NO: deterministic fixtures are not historical evidence |
| Prospective ingestion implementation | Deterministically verifies source authority for a single complete response with records_total from 0 through 1,000; multi-page set consistency is checked but atomicity is unproven and fails closed | NO current pairs; implementation evidence is not acquired training data |

**Eligible S2 decision-reference / official-outcome pairs evidenced: 0.**
**Eligible distinct expiries evidenced: 0.**

The five public delivery-price rows are not treated as five pairs or a complete history. The probe was a five-row sample, observed ordering is not a documented guarantee, and the endpoint does not expose publication time. The recorded retrieval and durable-availability boundary governs eligibility.

## Frozen eligibility rule

A training pair must bind:

- the exact btc_usdc S2 decision reference, official delivery outcome, expiry identity, and common forecast horizon;
- a decision timestamp strictly after the outcome's evidence-bound availability timestamp;
- a unique expiry and exact UTC event-date mapping; and
- source hashes and durable evidence identities sufficient to reconstruct the pair.

The same expiry is not eligible as a decision target. Equality at the availability boundary is not eligible. Later-acquired evidence cannot be represented as known before its recorded retrieval/durable boundary. Missing history is PSTAR_TRAINING_UNAVAILABLE, not a zero return and not economic abstention.

The design cutoff at 09:00 UTC and next-day 08:00 UTC delivery imply a nominal 23-hour / 82,800,000,000-microsecond horizon. This is a design calculation, not a horizon identity established by eligible pairs. No exact eligible pair currently confirms and freezes that horizon.

## Bootstrap and method dependencies

1. Establish additional source-bound decision-reference/outcome pairs under the strict availability rule. Retain gaps, unavailable outcomes, and failed acquisition evidence.
2. Verify exact product/index/expiry mapping and the common horizon for every candidate pair.
3. Form a complete eligible snapshot, bind its hashes, sort it chronologically, and freeze it before scoring.
4. Apply the existing prefix-grid method. It requires at least M=2 unique eligible pairs/expiries as a structural grid minimum; that minimum does not establish statistical adequacy. Derive J from the frozen snapshot and method. Until then J is unresolved and no numeric prefix grid exists.
5. Treat a forecast with insufficient prior history as PSTAR_TRAINING_UNAVAILABLE; preserve it in the scheduled-opportunity denominator. Do not impute a zero return or relabel it as a strategy abstention.

The current observed btc_usdc record count is 1,672. The implemented one-response source-authority rule is limited to record totals no greater than 1,000. Multi-page completeness/consistency checks do not establish a cross-request atomic snapshot, so the current multi-page range cannot mint an authoritative outcome or training pair. This restriction is fail-closed and must not be weakened to accelerate bootstrap.

## Consequence

PSTAR_BOOTSTRAP_INSUFFICIENT is the correct current status. PSTAR_ADEQUACY=NOT_ASSESSED remains in force until eligible paired data exists and the frozen prequential method is run. The diagnostic public-data pilot is not required to solve this bootstrap and cannot be treated as a formal trial or as an automatic source of eligible pairs.

**Minimum formal-accrual repair:** produce and freeze a complete, hash-bound set of strictly causal S2 pairs using an authoritative outcome source; then derive the common horizon and J under the existing method. This is a later formal-accrual dependency, not a diagnostic-pilot prerequisite.

## Evidence references

- evidence/OV1-000B/delivery_price_public_probe/20261006T145351Z/delivery_price_authority_decision.json
- evidence/OV1-001/OV1-001_PROSPECTIVE_DELIVERY_OUTCOME_INGESTION_EVIDENCE_RECEIPT.json
- evidence/OV1-001/OV1-001_FOUR_HOUR_CAPTURE_EVIDENCE_RECEIPT.json
- docs/research/OV1_S2_SAMPLE_ADEQUACY_CHRONOLOGICAL_SPLIT_CONTRACT.md
- docs/canonical/VOLUME_II_QUANTITATIVE_MATHEMATICS.md, section 27, Physical Predictive Distribution P*
- Durable-availability basis: first commit containing the raw probe response, f029e170eea75f4fe710451156988ef6f2ddae8b; committer timestamp 2026-10-06 15:28:03 UTC.
