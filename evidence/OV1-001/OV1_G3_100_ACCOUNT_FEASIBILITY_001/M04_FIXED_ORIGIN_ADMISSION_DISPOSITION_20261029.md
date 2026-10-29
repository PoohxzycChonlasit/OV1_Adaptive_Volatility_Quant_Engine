# M04 Fixed-Origin Admission Disposition

**Mission:** `OV1_G3_M04_FIXED_ORIGIN_ADMISSION_GATE_001`
**UTC gate check:** `2026-10-29T22:54:28Z`
**Frozen origin:** `2026-10-30T00:00:00Z`
**Disposition:** `PRE_ORIGIN_ADMISSION_BLOCKED`
**Starting branch/head:** `task/ov1-g3-execution-first-20261029` / `ce8e27bff69968417555051ff054eddc437f08e6`

## Time and observation record

At the gate check the origin was still **1 hour, 5 minutes, 32 seconds in the future**. This is a
pre-origin block, not an expired or missed observation. M04 v1 remains unchanged. The specification
and scoped evidence directory show a design and feasibility work only; there is no observation
receipt or admitted market dataset showing that M04 ran. No market data, public API metadata,
account, wallet, or protected M033/OOS material was accessed for this gate check.

The admission decision is blocked before the origin because written source-rights clearance and a
valid origin-specific acquisition grant are absent. The other source and evidence requirements
below are also unverified. Do not start the observation at the origin under these conditions. If
the fixed origin passes without those gates and an authorized, recorded observation, record
`M04_ORIGIN_MISSED_DATA_BLOCKED`; do not retime it or represent a retrospective sample as a
prospective run.

## Gate audit from existing evidence only

| Mandatory gate | Existing evidence and finding | Gate |
|---|---|---|
| Written source-rights clearance | `M03_DATA_ADMISSION_DECISION.md` says the personal-research reading is conditional, the exact contracting entity and vendor/licensor treatment are unresolved, and no provider confirmation exists. The consolidated draft remains unsent. | **FAIL — missing** |
| Valid origin-specific acquisition grant | M03 says the prior package does not authorize acquisition and requires a separate grant for the exact product, range, channels, and destination. No such grant or observation authorization appears in the current scoped evidence. This mission also forbids acquisition. | **FAIL — absent** |
| Actual BTC_USDC Linear coverage | M03 says exact historical BTC_USDC Linear instrument/channel coverage and dates are not verified without a metadata query. No such query is authorized here. | **UNKNOWN** |
| Required executable quotes and sizes | Existing schema review documents bid/ask and displayed amounts at the schema level, but says product-specific field population, depth replay, gaps, freshness, and sequence validation remain untested. No paired call/put quotes or displayed quantities for the selected expiry are admitted. | **UNKNOWN** |
| Matching future and index | M04 requires a same-expiry BTC_USDC future mark/forward and causal index inputs, with no substitution. M03 does not establish exact historical matching-future or index coverage. | **UNKNOWN** |
| Causal P-history coverage | M04 requires 365 days of BTC_USDC index history strictly before the fixed cutoff. Existing evidence does not verify that coverage or its gaps. | **UNKNOWN** |
| Official settlement reference | M03 records only a documented `estimated_expiration_price` channel; final delivery-price/transaction evidence is unverified. An estimate cannot satisfy the frozen settlement requirement. | **FAIL — unverified** |
| Fee and instrument rules effective at origin | M03 says no historical fee dataset was documented and rules must be versioned at each observation. Existing M02 fee/spec research was reviewed on 2026-10-29; it does not establish which schedule version will be effective at the fixed timestamp. M04's Standard-rate assumption handles the absence of authenticated account-tier evidence, but not schedule-version uncertainty. | **UNKNOWN** |
| Actual current USDC risk state | The two-leg feasibility report records actual USDC NAV as unknown; M04 requires it before eligibility. | **FAIL — unknown** |

Written-rights and grant failures alone prevent admission. No API request, dataset download, sample
inspection, purchase, or retrospective acquisition was made to resolve coverage gaps.

## Minimum source confirmations and exact future data scope

Reuse `M03_CLARIFICATION_REQUEST_DRAFT.md`; it remains a draft and was not sent. The minimum
written clarification package is:

1. **Tardis:** confirm that the exact Deribit BTC_USDC Linear dataset/channels and the described
   private, owner-only internal research, local retention, and hosted-AI workflow are permitted
   under the applicable Tardis license and licensor terms. Confirm available date range and
   product/channel-specific gaps, including whether official final settlement evidence and
   historical fee/instrument versions are available or only estimated/undocumented.
2. **Deribit FZE or the applicable rights holder:** confirm in writing that this exact personal
   research use of historical BTC_USDC Linear data obtained through Tardis, including local
   retention, private hosted-AI processing, and internal non-reconstructive derived research, is
   permitted under the owner's actual contracting entity and accepted terms. Tardis confirmation
   alone does not resolve Deribit's licensor restriction.
3. **Owner acquisition authority:** separately grant only the specified acquisition if source
   rights are cleared. Provider confirmation is not an owner acquisition grant.

Any later authorized M04 dataset must be limited to:

- BTC_USDC Linear options with instrument IDs, same-expiry paired call/put executable bid/ask,
  displayed quantities, exchange and local timestamps, quote freshness, depth, and sequence/gap
  evidence;
- the matching BTC_USDC expiry future and contemporaneous valid mark/forward;
- causal BTC_USDC index history for the 365-day P window strictly before the frozen cutoff;
- official final settlement/delivery reference evidence, not an estimated expiration price; and
- instrument and fee rule versions effective at the fixed origin, including multiplier, minimum
  size, tick schedule, fee rate/cap, and settlement rules. M04 uses the Standard fee tier absent
  authenticated owner-tier evidence.

No provider message was sent. The existing authorization covers in-scope repository research,
offline verification, and task-branch Git delivery through `2026-11-01T00:00:00Z`; it does not
explicitly authorize external outreach. Its Git rights have no one-use limit and remain within
the same bounded G3 package and dedicated task branch. No data-admission or execution adapter was
built.

## Product decision

| Dimension | Disposition |
|---|---|
| Structural feasibility | **Conditionally feasible by prior symbolic analysis only:** the $100 hypothetical USDC case fits if the pair meets the shared 5 USDC budget; under the primary stress, combined hypothetical asks must be at most 390 USDC/BTC. This is not an account or market observation. |
| Observed market feasibility | **UNKNOWN / NOT ASSESSED:** no quotes, depth, or fills were acquired. |
| Executable net EV | **NOT ASSESSED:** no admitted P/Q or execution observations. |
| Statistical Alpha | **NOT ESTABLISHED.** |
| Paper eligibility | **NOT ELIGIBLE on current evidence:** G3 admission is blocked, actual USDC NAV is unknown, and accepted G2 runtime evidence covers controlled USDT fixtures only; no USDC straddle compatibility is claimed. |

The accepted shared 5 USDC risk budget remains in force. The USDT runtime and frozen M04 v1 were
not modified. No USDC adapter is justified by empirical evidence.

## Mission status

- **CLOSED:** fixed-origin time check and pre-origin gate adjudication, based on existing evidence.
- **NOT CLOSED:** source-rights clearance, origin-specific acquisition authorization, technical
  coverage/settlement confirmation, M04 observation, executable net EV, Alpha, and paper
  eligibility.
- **Product gates:** G1/G2 remain CLOSED for controlled fixtures; G3 remains DATA_BLOCKED; G4
  remains NOT AUTHORIZED.
- **Verification scope:** evidence/status-only update. No code or accepted runtime changed, so no
  tests were rerun. The previously recorded 33 focused tests remain reported evidence, not a new
  result for this mission.

## Evidence references

- `M03_DATA_ADMISSION_DECISION.md`
- `M03_CLARIFICATION_REQUEST_DRAFT.md` (not sent)
- `M04_FROZEN_SINGLE_OBSERVATION_SPEC.md` (unchanged)
- `TWO_LEG_RISK_RECONCILIATION_RECEIPT.md`
- `TWO_LEG_RISK_FEASIBILITY_RESULT.json`
