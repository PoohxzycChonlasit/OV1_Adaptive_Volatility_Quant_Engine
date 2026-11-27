# OV1 S2 Pre-Capture Readiness Matrix

**Review date:** 2026-10-08
**Scope:** one bounded, public-only S2 diagnostic attempt and the separate formal pre-candidate development accrual.
**Disposition:** diagnostic package is specified but is not launchable; formal accrual remains blocked. No capture or venue request was made for this review.

“PASS” means implemented or documented to the stated boundary; it does not mean venue or resource feasibility was observed. “UNKNOWN” is used where repository and reviewed official sources do not establish a fact. “BLOCKED” identifies a known missing input, implementation, or evidence item. No readiness percentage is reported because no single denominator is defined for these heterogeneous gates.

| Gate ID | Description | Required for diagnostic pilot? | Required for formal accrual? | Current status | Evidence reference | Exact blocker | Smallest repair | Owner action required? |
|---|---|---:|---:|---|---|---|---|---:|
| D-01 | S2 one-session phase runtime, cutoff freeze, and stress-end transition | YES | YES | PASS | S2 phase runtime receipt; src/ov1/execution/s2_phase_capture.py; tests/test_market_data_capture.py | Deterministic fixtures only; no venue run | None for implementation; retain the venue-validation gate | NO |
| D-02 | Exact public subscription plan and source identity binding | YES | YES | PASS | Capture profile documentation and literal channel table; src/ov1/execution/s2_capture_profile.py; runtime receipt | None for the frozen strings or public-only scope | None | NO |
| D-03 | Index and trade message compatibility | YES | YES | PASS | Official index/trade channel pages; src/ov1/market/normalize.py; runtime fixtures | Venue payload has not been observed in this task; claim is limited to documented fields and deterministic parser fixtures | Preserve raw payloads and verify identity/units during a later authorized diagnostic | NO |
| D-04 | Exact grouped-book channel initial-state, update, change-ID, and gap-detectability semantics | YES | YES | BLOCKED | D-04 grouped-book evidence receipt; D-04 source authority question packet; official grouped and ungrouped channel pages; grouped normalizer and pre-arm code | The grouped page establishes pair shape, configured depth cap, timestamp field meaning/optionality, instrument identity, and notification ID, but not replacement or gap semantics. The options guide says snapshot/incremental/change-ID mechanics apply to option books without specifying whether both full-depth and grouped channels are included. Third-party snapshot behavior is corroboration only. | Obtain and adjudicate an authoritative contract for the exact grouped channel's initial/subsequent state, change-ID/continuity, recovery, and timestamp semantics; keep pilot blocked until the current contract is satisfied | YES |
| D-05 | Finite discovery/pre-arm and whole-attempt deadline | YES | YES | BLOCKED | s2_capture_profile.py sets prearm_timeout_seconds=None; S2PrearmGate requires a finite positive timeout; profile fixes stress end at T0 + 60 seconds | No finite pre-arm value or whole-attempt deadline is frozen; current profile cannot be owner-launched | Freeze a finite pre-arm timeout and total attempt deadline, including discovery, before building a launch entrypoint | YES |
| D-06 | Frozen byte, record, instrument, channel, and frame caps | YES | YES | PASS | Runtime receipt caps; S2ProfileCapLedger; tests/test_s2_capture_profile.py | Caps are structural and fixture-verified, not measured usage or feasibility | Reuse the caps unchanged and fail closed on overflow | NO |
| D-07 | Actual output-volume free-space preflight | YES | YES | BLOCKED | Runtime receipt: 1,191,182,336-byte structural opportunity envelope; no S2-integrated disk preflight is present | Output volume has not been selected or measured; no check compares available space with the envelope | Select the output volume and fail closed unless at least 1,191,182,336 bytes are available immediately before a future run | YES |
| D-08 | Raw seal/read-back, normalization, bounded terminal status, and evidence completeness | YES | YES | PASS | Runtime receipt; existing writer and streaming normalizer; capture and storage fixtures | Deterministic fixtures only; no real run evidence | Reuse current terminalization path and verify the resulting receipt after a later authorized attempt | NO |
| D-09 | Operator cancellation reaches the existing fail-and-terminalize path | YES | YES | BLOCKED | receive_public_s2_market_phase_stream accepts a stop event; owner stop fails the runtime; no S2 CLI maps Ctrl-C or operator cancel to it | No owner-operated signal/cancel wiring exists | Wire cancellation to the existing stop event and preserve terminal evidence; do not add a recorder | NO |
| D-10 | Owner-operated S2 entrypoint using existing capture infrastructure | YES | YES | BLOCKED | src/ov1/market/data_cli.py, src/ov1/__main__.py, and tools/market_data contain no S2 launch command; programmatic receiver exists in public_capture.py | No bounded S2 owner-run package or CLI is wired; the older four-hour pilot is not this profile | Add one bounded owner-operated entrypoint around the existing profile, receiver, writer, and terminalizer | NO |
| D-11 | Diagnostic-only scope, attempt denominator, and no automatic admission to B/C | YES | YES | BLOCKED | This matrix and OV1_S2_DIAGNOSTIC_PILOT_MINIMUM_PACKAGE_SPEC.md; research policy and accrual contract | Runtime package does not yet emit the specified A–F diagnostic disposition or scheduled-attempt denominator | Bind the classed disposition and denominator to the run receipt before launch | NO |
| D-12 | Explicit owner authorization for a future diagnostic/accrual run | YES | YES | BLOCKED | Profile has capture_launch_authorized=False; this task expressly prohibits creating authorization or starting a run | No future run authorization exists | Obtain a separate explicit owner decision after the launch package is reviewable and all required gates pass | YES |
| F-01 | Source-bound, strictly prior P* decision-reference/outcome pairs | NO | YES | BLOCKED | Bootstrap dependency report; delivery-price probe authority decision; prospective-ingestion receipt | Zero eligible S2 pairs and zero eligible expiries are evidenced | Build new pairs only from decision references and outcomes with exact identity/horizon and outcome availability strictly before each decision; preserve the existing availability boundary | NO |
| F-02 | Frozen common P* training horizon and complete pre-accrual snapshot | NO | YES | BLOCKED | Bootstrap dependency report; canonical Vol II P* section; P* prefix method | No eligible pair set exists to freeze; the 23-hour horizon is design intent only | Accumulate a complete, hash-bound eligible snapshot and freeze it before scoring | NO |
| F-03 | Minimum prefix-grid input and numeric J | NO | YES | BLOCKED | P* prefix method and bootstrap dependency report | No snapshot; minimum grid input M is not evidenced; J is unresolved | Derive the grid only from the frozen eligible snapshot under the existing method | NO |
| F-04 | Supported component-specific cost bounds and K_cost | NO | YES | BLOCKED | S2 execution-cost evidence contract; sample-adequacy contract | No finite, positive, component-specific, same-unit evidence-backed B_c is frozen | Establish each required B_c from admissible evidence before formal accrual; unsupported components remain insufficient evidence | NO |
| F-05 | Numeric K and nuisance family allocation | NO | YES | BLOCKED | Accrual contract and hard-cap derivation report | K = 3J + K_cost; both inputs are unresolved | Freeze J and K_cost under their existing methods, then calculate K without changing C=0.95 or promotion alpha=0.025 | NO |
| F-06 | Numeric H and H_storage | NO | YES | BLOCKED | Hard-cap derivation report; accrual and storage contracts | Reserved development storage, resource cap, calendar duration, and owner opportunity cap are not established | Freeze supported N_calendar, N_storage, N_resource, and N_owner inputs; calculate H as their minimum | YES |
| F-07 | Finite LOOK_VECTOR and L | NO | YES | BLOCKED | Accrual contract; sample-adequacy contract | No finite predeclared look schedule is frozen; L remains unresolved | Derive a finite look vector from a frozen H and existing sequential method before accrual | YES |
| F-08 | Official delivery-outcome authority for the current multi-page series | NO | YES | BLOCKED | Historical probe receipt; prospective outcome-ingestion receipt | The observed btc_usdc series has records_total=1,672, beyond the one-response authority limit of 1,000; multi-page atomicity is unproven and fails closed | Establish source authority for a complete multi-page snapshot or use a later supported single-response source without backdating availability | NO |
| F-09 | Formal opportunity schedule, fixed stop, and trial/split registration | NO | YES | BLOCKED | Sample-adequacy chronological-split contract; ledger verification | H, eligible data inputs, and a prospective start are unresolved; no formal accrual or trial is registered | After hard-cap inputs are frozen, create the fixed schedule and hashes before accrual | YES |
| P-01 | Paper, shadow, and live promotion gates | NO | NO | NOT_APPLICABLE | Canonical project policy; current project status | They are separate downstream levels and are outside diagnostic and pre-candidate accrual scope | No action in this task; preserve LIVE=BLOCKED | NO |

## Diagnostic gate summary

The diagnostic requires D-01 through D-12. The implementation/cap/terminalization subset is fixture-verified, but D-04 is blocked and D-05, D-07, D-09, D-10, D-11, and D-12 remain blocked. Therefore the package is not launch-ready. A valid diagnostic may not be treated as a formal statistical observation, may not mint a P* pair by itself, and may not automatically qualify paper, shadow, or live use.

Formal accrual also requires the shared capture and source gates plus F-01 through F-09. Every unresolved scientific/hard-cap input remains separate from diagnostic readiness. A diagnostic does not waive or satisfy any formal-accrual gate.

**LAUNCH_READY=NO**
**PSTAR_ADEQUACY=NOT_ASSESSED**
**DATA_ACCRUAL=NOT STARTED**
**LIVE=BLOCKED**

## Source and evidence index

- Runtime and cap evidence: evidence/OV1-001/OV1-001_S2_PHASE_CAPTURE_RUNTIME_EVIDENCE_RECEIPT.json
- Profile and literal channel strings: docs/research/OV1_S2_NARROW_DEVELOPMENT_CAPTURE_PROFILE.md
- Capture runtime: src/ov1/execution/s2_phase_capture.py; src/ov1/market/deribit/public_capture.py
- Pre-arm parser: src/ov1/execution/s2_prearm.py
- Normalizer: src/ov1/market/normalize.py
- Public outcome probe: evidence/OV1-000B/delivery_price_public_probe/20261006T145351Z/delivery_price_authority_decision.json
- Prospective ingestion: evidence/OV1-001/OV1-001_PROSPECTIVE_DELIVERY_OUTCOME_INGESTION_EVIDENCE_RECEIPT.json
- Official Deribit documentation reviewed 2026-10-08:
  - [Notifications and subscriptions](https://docs.deribit.com/articles/notifications)
  - [Grouped order-book channel](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_namegroupdepthinterval)
  - [Ungrouped order-book snapshot/change channel](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_nameinterval)
  - [Trades channel](https://docs.deribit.com/subscriptions/trades/tradesinstrument_nameinterval)
  - [Index channel](https://docs.deribit.com/subscriptions/market-data/deribit_price_indexindex_name)
- D-04 source adjudication, implementation trace, and focused synthetic verification: `evidence/OV1-001/OV1-001_S2_GROUPED_BOOK_SEMANTICS_EVIDENCE_RECEIPT.json`
