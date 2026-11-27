# OV1_ETH_USDC_S1_CAPITAL_AND_PROTOCOL_PRODUCT_GATE_001

## Decision

**PARK_S1_PENDING_EXTERNAL_EVIDENCE.** This bounded offline product-gate review is **CLOSED**. Further live pair captures are not justified through the existing strict admission path. The observed pair is conditionally within the modeled 5 USDC risk ceiling, so minimum size is not demonstrated to be a structural capital blocker for that pair. The capture nevertheless produced zero strict-admission passes, and changing expiry cannot resolve the missing clock-error bound or provide the absent independent S1 outcomes.

Overall MVP remains **NOT CLOSED**; S1 remains **0/100**; hard-bound actionability remains **PARKED**; Alpha remains **NOT VALIDATED**; strategy quantity remains **ZERO**.

## Scope and evidence used

This review used the frozen S1 feasibility preregistration, the canonical strategy thesis, the existing S2 cost-evidence contract, and the completed _002 synchronized-pair bundle. It made no HTTP requests or WebSocket connections, did not open protected or quarantined observations, changed no source or historical evidence, and ran no source-code tests. No strategy, order, fill, or Alpha evaluation was performed.

The 89 entries in the original _002 SHA-256 manifest were independently checked against their recorded size and SHA-256. All entries matched. The manifest file SHA-256 is `c42a0f707a3cd7ef030ea6ca856bd1a6047cfb58b02f070efb05ca998a95caa9`. The frozen _002 preregistration SHA-256 is `f0655c29c143717c3d3c2a06965c743e279bad785eb04e5e7c388decc3b3f02d`. The _002 report SHA-256 is `937d5bca38e2d76d8a3447661fcc8e2d518f39f3ed2b746ea6d65dd7d3ee49bb`. The S1 feasibility preregistration SHA-256 is `ed0163ee431121acbbd7865b24ba3fc69b1a53e14d9635f10b6f695e539d0fdd`. The canonical thesis and S2 contract hashes are recorded in `verification_receipt.json`.

## Independent capital-gate result

The exact frozen pair was `ETH_USDC-10NOV26-2120-C` and `ETH_USDC-10NOV26-2120-P`, both strike 2120 and expiry `2026-11-10T08:00:00Z`. Verified metadata in the retained bundle states 1 ETH contract multiplier and 0.1 ETH minimum quantity per leg. The pair had two-sided displayed depth above 0.1 ETH at all 69 as-of checkpoints. Those checkpoints are non-atomic observations and are not proof that both legs could have been executed together.

I independently recalculated each checkpoint using decimal arithmetic from its recorded best asks and per-leg effective adverse tick. For each leg, `q = 0.1 ETH`, observed tick `= 0.2 USDC/ETH`, standard modeled taker fee `= min(0.0003 × 2114.01 × q, 0.125 × (ask × q + tick × q))`. Combined modeled risk equals combined ask premium plus adverse entry ticks plus the modeled fees plus the separately held one-tick-per-leg policy reserve. This matches all 69 recorded rows exactly, with zero arithmetic mismatches:

| Quantity across 69 as-of states | Recalculated range (USDC) |
|---|---:|
| Combined ask premium | 0.90–0.98 |
| Modeled standard taker fees | 0.08592030–0.09092030 |
| Hypothetical cash debit, including adverse entry ticks | 1.02592030–1.10842030 |
| Separate policy reserves | 0.04 |
| Modeled aggregate risk load | 1.06592030–1.14842030 |
| Risk ceiling | 5.00 |

All 69 estimates are within the modeled cap, with zero existing commitments in the fixture. These are conditional model estimates only. Actual paper cash remained 100 USDC, actual risk/reserves remained zero, and quantity remained zero. The estimate does not establish executable affordability. Account-effective fees, exit liquidity/cost, full settlement liabilities, fill probability, and atomic paired execution remain **UNKNOWN**. The published standard taker scenario is not an owner-account fee assertion.

**Capital verdict:** For the one observed near-expiry pair and the recorded cost assumptions, minimum size is not shown to exceed the 5 USDC modeled risk ceiling. This result must not be generalized to other strikes or expiries. Premium affordability and modeled risk are distinct from executable pair affordability and net EV.

## S1 hypothesis and canonical strategy consistency

The frozen S1 preregistration is falsifiable and explicitly describes its position as an **unhedged minimum-size long straddle proxy**: a fixed one-minute EWMA forecast is compared with a trailing-60-minute RV baseline and same-expiry ATM IV reference; the entry is a same-strike, same-expiry call and put; exits are modeled at the 60-minute cutoff with executable-side depth, adverse ticks, taker-fee scenarios, and non-fill/censoring rules. It explicitly records nonzero directional delta as possible and disclaims delta-neutral gamma harvesting. Its 100-window/30-date/three-calendar-month floor is preserved.

The canonical thesis defines S1 as **Selective Long Gamma**, with the key economic question being whether incremental gamma capture exceeds volatility carry and hedge friction. The same thesis separately names S2 as **Long Straddle / Long Strangle**. Therefore the preregistered unhedged 60-minute straddle is a clearly labeled, testable long-option proxy under the S1 research workstream, but it does not by itself test the canonical gamma-capture mechanism because no delta hedge or gamma-rebalancing rule is present. It has material S2-family resemblance. This is a scope-label/estimand limitation, not permission to substitute a strategy or edit the frozen trial. The existing S2 execution-cost contract is specifically a BTC-USDC candidate contract; its instrument-specific assumptions cannot be transferred to ETH_USDC.

## Expiry and horizon feasibility

The frozen S1 eligibility floor requires at least 61 minutes to expiry at entry and a fixed 60-minute maximum holding period. At the eligibility boundary this leaves only one minute before expiry. The _002 pair was close to that boundary: preflight began with about 62 minutes 36 seconds remaining; by the end of the bounded session only about 60 minutes 36 seconds remained. A prospective deterministic selection rule choosing a farther expiry could provide more time between the fixed exit and delivery and could change premium, depth, and liquidity. The frozen pair is permanently parked, and no replacement pair was selected in this review.

A farther expiry cannot remove the current strict data-admission blockers: the unavailable authoritative absolute clock-error/drift bound; the 100 ms cross-leg event-time skew requirement; the requirement for causal, fresh entry and 60-minute exit books; or missing matching-expiry forward/IV/Greek and independent outcome evidence. The actual quote changes across Call and Put were asynchronous. Expiry may change observed liquidity or skew, but it cannot guarantee synchronized updates or qualify a clock bound.

## Strict admission and remaining S1 evidence

The _002 bundle records 69 causal as-of checkpoints and **0 strict passes**: 63 failed the unchanged 100 ms event-time skew rule (24 of those also exceeded 2,000 ms local receive skew), and 6 were not established because the clock-drift bound was unknown. All absolute freshness qualifications remained unknown. These results were not reclassified using later or hypothetical timing. The pair's as-of cost states therefore cannot be used as entry/exit outcomes.

The pair screen also did not provide the S1 outcome cohort: causal contiguous one-minute index returns, matching-expiry forward and IV/validated Greeks at entry, complete 60-minute outcomes, and supported full-size exit bid depth and costs for independent windows. The current evidence includes no 100-window cohort. Effective fees and delivery/settlement liabilities remain unknown; the frozen preregistration already requires conservative fee sensitivities and exit before expiry.

Changing expiry can affect that contract's premium, depth, and time-to-delivery. It cannot supply the missing external clock/timestamp guarantee, validate causal source availability, generate completed independent outcomes, resolve account-effective fees, or satisfy the 100-window floor. Another same-method live pair screen would therefore repeat an acceptance path that has not passed and would not test S1 net EV.

## Smallest new evidence needed

Before any new capture or accrual, obtain one rights-cleared external source package (or provider attestation plus a sample) that establishes timestamp semantics and uncertainty adequate to reconstruct causal entry and 60-minute exit cutoffs, and includes one complete independent ETH_USDC option observation: same-expiry/strike Call and Put, matching-expiry forward and index, point-in-time IV/validated Greeks, continuous source sequence/provenance, full minimum-size ask depth at entry, full minimum-size bid depth at the 60-minute exit, exact units, and reproducible conservative cost inputs. This one-window package would test source/admission feasibility only; it would not test net EV or replace the preregistered minimum of 100 non-overlapping windows across at least 30 dates and three calendar months.

## Verification and disposition

- **VERIFIED:** Original _002 bundle manifest integrity; independent Decimal re-calculation for all 69 capital rows; no risk-cap exceedance under those stated assumptions; strict-pass count is zero from the retained checkpoint classifications.
- **REPORTED:** Contract units, quote-session events, strict admission, and S1 sample counts as recorded in their prior evidence packages.
- **UNKNOWN:** Account-effective fees; exit/settlement liabilities; actual simultaneous executability; complete independent S1 outcome data; source-qualified clock uncertainty for hard-bound actionability.
- **IMPLEMENTED:** No product or source-code changes.
- **TESTED:** No software tests were run; offline hash and arithmetic verification completed.
- **CLOSED:** This bounded product-gate decision only.
- **NOT CLOSED:** S1, paper MVP, paper-engine readiness, and Alpha acceptance.

**Exactly one next product experiment:** `OV1_ETH_USDC_S1_RIGHTS_CLEARED_DATA_ADMISSION_001` — qualify one externally supplied, rights-cleared complete entry-to-60-minute ETH_USDC option observation with timestamp semantics and fields listed above; do not initiate a new public capture until the admission source is qualified. A single observation is schema/admission evidence only, not an S1 outcome test.
