# OV1 Project Status

- **Status ID:** `OV1-000G_R3_REPAIR_COMPLETE_AWAITING_FINAL_CLOSURE_AUDIT`
- **Last update:** 2026-09-29
- **Independent Audit 004 closure record:** `evidence/OV1-000A-AUDIT-004_CLOSURE_RECEIPT.json` (owner-supplied audit output; this repository did not generate the independent audit)
- **Current implementation and closure receipts:** prior 000E/000F records remain preserved; historical 000G implementation, R1, and R2 receipts remain unchanged; Audit-003 classified the R2 receipt as `MATERIAL_DISCREPANCY`; R3 repair evidence is at `evidence/OV1-000G/OV1-000G-R3_EVIDENCE_RECEIPT.json`.
- **Current runtime evidence:** `evidence/OV1-RUNTIME/OV1-RUNTIME_VERTICAL_SLICE_EVIDENCE_RECEIPT.json` (bounded 90-second no-order smoke passed; owner 4-hour run not launched)
- **Live:** BLOCKED
- **Private/order execution:** NOT IMPLEMENTED
- **Validated profitable strategy:** NONE
- **Owner live authorization:** NOT PRESENT

## Gate status

| Gate | Status | Evidence |
|---|---|---|
| Canonical economic thesis | PASS | Volume I |
| Quant/math specification | PASS as design | Volume II |
| Repository/harness and domain contract repair | **OV1-000A_VERIFIED_CLOSED** | R1–R4 receipts and owner-supplied Audit 004 closure receipt |
| Versioned Deribit truth pack | **OV1-000B_VERIFIED_CLOSED** | Owner-supplied Audit 003 result: `evidence/OV1-000B/OV1-000B-AUDIT-003_CLOSURE_RECEIPT.json`; three external unknowns remain explicitly blocked |
| Research governance and trial ledger | **OV1-000C_VERIFIED_CLOSED** | `evidence/OV1-000C/OV1-000C-AUDIT-003-REPEAT_CLOSURE_RECEIPT.json`; owner-supplied independent audit result |
| Causal historical data pipeline | **OV1-000D_VERIFIED_CLOSED** | Owner-supplied independent R6 audit PASS at `2ea81649150fabb284a9744b912ca800caa9ff31`; recorded in `evidence/OV1-000D/OV1-000D-R6_CLOSURE_RECEIPT.json` |
| Minimum surface/Q research stack | **OV1-000E_VERIFIED_CLOSED**; tracked pilots remain insufficient | Owner-supplied Audit 003 PASS, recorded in `evidence/OV1-000E/OV1-000E-AUDIT-003_CLOSURE_RECEIPT.json`; no P0/P1 |
| Physical P* empirical baseline | R1 causal-order/provenance and R2 nested-attestation repairs independently closed; tracked pilots remain insufficient at one hour | Owner-supplied Audit 003 PASS; P* remains research-only |
| Cost/fill/hedge research model | **OV1-000F_VERIFIED_CLOSED**; tracked pilots remain incomplete | Owner-supplied Audit 003 PASS, recorded in `evidence/OV1-000F/OV1-000F-AUDIT-003_CLOSURE_RECEIPT.json`; real pilot economics and executable edge remain incomplete |
| Bankroll/treasury/risk-of-ruin research stack | `OV1-000G_R3_REPAIR_COMPLETE_AWAITING_FINAL_CLOSURE_AUDIT` | `docs/research/OV1_000G_BANKROLL_TREASURY_RISK_CONTRACT.md` and `evidence/OV1-000G/OV1-000G-R3_EVIDENCE_RECEIPT.json`; all outputs research-only |
| Strategy tournament | NOT STARTED | — |
| Bankroll/risk empirical calibration | NOT STARTED | Tracked strategy returns and complete real execution economics remain insufficient; empirical fractions and thresholds stay unset |
| Hedge optimizer | NOT IMPLEMENTED | — |
| Settlement/accounting reconciliation | SCAFFOLD ONLY | — |
| Paper runtime | TEMPLATE ONLY | — |
| Shadow validation | NOT STARTED | — |
| Tiny-live eligibility | BLOCKED | — |
| Scaled production | BLOCKED | — |
| Owner local no-order runtime | `OV1_RUNTIME_VERTICAL_SLICE_READY_FOR_OWNER_4H_TEST` | Runtime smoke receipt and unlaunched owner run contract in `evidence/OV1-RUNTIME/` |

## Current critical path

1. `OV1-000G-INDEPENDENT-AUDIT-004-CLOSURE` — final read-only audit of the R3 captured authority registry and retained R1/R2 protections.
2. Any later empirical bankroll calibration requires executable OOS and paper evidence; no strategy tournament is started by this task.
3. Owner-operated first 4-hour no-order run, following `evidence/OV1-RUNTIME/OWNER_4H_RUN_CONTRACT.md`; this separate runtime run has not been launched.

## OV1 owner runtime vertical slice

- Exact runtime status: `OV1_RUNTIME_VERTICAL_SLICE_READY_FOR_OWNER_4H_TEST`. The Windows launch command is `.\run.bat`; it starts the no-order supervisor and local control API on `http://127.0.0.1:8765/` by default. The local Web Control Center provides status, start, pause, resume, stop, restart, and latched emergency stop.
- The supervisor accepts only Deribit Test public BTC/USDC index polling, binds the control API to loopback, persists runtime state and event history in SQLite, and starts stopped after process recovery. The no-order settings loader does not open `.env` or read credential variables. No private, order, account, or live path was added.
- The research safety gate reports `NO_TRADE`; it does not run Q/P or a strategy model. Q/P remain research-only, 000E is independently closed, and 000F now supplies a replay-bound research cost/fill/hedge stack. Preserved real pilots still lack complete costs and produce no executable edge.
- Final bounded smoke: 90.016 seconds, 12 public test index samples, two process restarts counted, status/API/UI reachable, controls exercised, state restored, and clean shutdown. Final receipt: `evidence/OV1-RUNTIME/OV1-RUNTIME-SMOKE-20260928T015415Z-fbe197d7.json`. Earlier smoke attempts and their failure receipts are preserved alongside it.
- The owner 4-hour run contract is prepared at `evidence/OV1-RUNTIME/OWNER_4H_RUN_CONTRACT.md`, but no 4-hour run has been launched or validated.

## OV1-000E minimum viable Q/P implementation

- Exact status: `OV1-000E_VERIFIED_CLOSED`. The owner supplied final independent read-only audit `OV1-000E-INDEPENDENT-AUDIT-003-CLOSURE`, PASS with no P0/P1 and no required repairs at `fbb5741d2de7137bda62812c30a38b9b90fbf336`. Its source provenance and bounded P2 list are recorded in `evidence/OV1-000E/OV1-000E-AUDIT-003_CLOSURE_RECEIPT.json`; this repository records the supplied result and does not claim to have generated the independent audit. R2 implementation commit `df8e677` repairs the nested-type and validate-then-reread P1 from independent audit 002. Initial implementation commit `33a4342abb549d3c81742764f4345e4ed86845b6`, causal bridge hardening commit `301afaee7f32f82dc259855208e79c81f6e1bf54`, and R1 repair commit `7b7eeb2` remain preserved.
- The implementation adds typed Black-76 inputs/results, bounded bisection IV, explicit forward/discount provenance, replay-gated quote cleaning, a minimum call-price slice with static arbitrage checks, a bounded discrete Q projection, causal empirical P*, and theoretical terminal payoff summaries. Q remains labeled `RISK_NEUTRAL_MARKET_PRICING_DISTRIBUTION`; P* remains a separate empirical physical forecast. Outputs do not validate execution.
- Synthetic vectors cover pricing/parity/IV including low-vega failure, clean and rejected quote classes, convex and arbitrage-invalid call slices, dimensionless slope tolerance, Q normalization/forward mean, empirical P* identity/cutoff, and call/put/multi-leg terminal payoffs. An adversarial replay-shaped shim that previously bypassed issuer checking is now rejected centrally before Q/P processing. Other replay attacks reject wrong issuers, inspection data, cross-session forward state, and inputs outside the issued prefix.
- The tracked 000D pilots each expose one expiry and one strike (84,500), with one accepted call and one accepted put quote. Both therefore return `INSUFFICIENT_Q_CROSS_SECTION`. Their 26 and 19 index observations span 26.961 and 17.011 seconds; the configured one-hour P* horizon has no aligned return, so both return `INSUFFICIENT_P_HISTORY`.
- R1 preserves raw replay order for P* pairing and records raw sequence, session, continuity, connection, timestamps, and prices for each return. R2 adds the start/end source record IDs to the pair contract. Pairing requires increasing sequence and positive elapsed time, remains within one verified continuity/connection, and skips pairs spanning `GAP_DETECTED/GAP_UNKNOWN`. Synthetic return calculations yield statistics without causal authority; only the exact replay-gated estimator can mint a production P* distribution.
- R2 replaces qualname-based nested dataclass freezing with exact `CausalDataIdentity` and `PhysicalReturnPair` runtime type checks and an explicit 40-field distribution snapshot schema. Every top-level slot and each nested authority field is captured once into tuples and immutable primitives; record IDs are included. The validator compares captured content to a separate issuance attestation and returns the detached captured snapshot. The payoff consumer uses that snapshot for scenarios, probabilities, identity, cutoff, and horizon. Pair ordering, elapsed time, finite prices/returns, causal identity, sample alignment, and probability normalization are checked at validation.
- R2 implementation verification passed: 254 pytest tests, 181 unittest tests, Ruff check/format (169 files), mypy (85 source/test files), pip check, preflight, all 9 tracked Draft 2020-12 schemas, 3 generated market schemas, 13 deterministic YAML files loaded twice, both preserved pilot validations, and live/private-state checks. The final independent closure audit reported PASS, no P0/P1, and non-blocking P2 only. Both pilots still return `INSUFFICIENT_P_HISTORY` at one hour and `INSUFFICIENT_Q_CROSS_SECTION`; no real P*/Q or profitability claim is made. The audit receipt records a minor `final_head` placeholder in the R2 implementation receipt; Git independently confirmed the audited HEAD. See `evidence/OV1-000E/OV1-000E-AUDIT-003_CLOSURE_RECEIPT.json` and the unchanged R2 implementation receipt.
- No costs, fills, slippage, hedging, execution, bankroll sizing, strategy tournament, paper, shadow, or live authority were added in the 000E implementation or closure record. Live remains blocked; private execution remains unimplemented; validated profitable strategy remains none. The next bounded task is 000F research simulation.

## OV1-000F minimum execution cost, fill, and hedge stack

- Exact status: `OV1-000F_VERIFIED_CLOSED`. The owner supplied final independent read-only audit `OV1-000F-INDEPENDENT-AUDIT-003-CLOSURE`: PASS, zero P0/P1, and no required repairs against audited HEAD `411291171f70501594135722918db556ba045156`. Its provenance and non-blocking P2 list are recorded in `evidence/OV1-000F/OV1-000F-AUDIT-003_CLOSURE_RECEIPT.json`; this repository records the supplied result and does not claim to have generated the independent audit. R2 verification remains in `evidence/OV1-000F/OV1-000F-R2_EVIDENCE_RECEIPT.json`. The original implementation, R1, and R2 receipts remain unchanged; Audit 002's R1 receipt discrepancy remains preserved in R2 evidence.
- R1 recursively detaches replay quote levels and causal identity, makes fill identity bind exact quote content, binds fee assessments to fills and canonical fee truth, blocks fee applicability when effectivity is unknown, and prevents hash-shaped metadata from creating maker/adverse-selection calibration. Probability inputs are finite and bounded to `[0, 1]`.
- Executable edge uses actual visible-depth VWAP cashflow. Spread and slippage remain explicit embedded diagnostics and are not deducted a second time. `OV1_EXECUTION_COST_POLICY_V1` derives closed component kinds, accounting roles, and applicability from the actual-cashflow basis, marketable mode, typed hedge-action/instrument context, and exact fill states. Perpetual funding is required only for a perpetual hedge; future-only funding is proven inapplicable. Policy-bound costs are revalidated at aggregation and edge estimation; incomplete evidence cannot produce a real executable-edge result, and complete synthetic vectors are labeled scenario-only. Multi-leg aggregate applicability cannot weaken any bound leg.
- The preserved pilots remain historical displayed-book simulations, not actual fills. Both one-hour P* outputs are insufficient; maker calibration, impact, adverse selection, daily delivery fees, model-risk reserve, projected funding/basis, owner-effective fees, native combo, and matching-expiry future remain unresolved or unavailable. Pilot costs and executable edge remain `EXECUTION_ECONOMICS_INCOMPLETE`.
- The R1 receipt documents all nine pre-change reproductions, repairs, regression attacks, full verification, unchanged historical implementation receipt, and an independent-audit-reported material discrepancy in that original receipt. R1 implementation verification does not claim independent closure. Live remains blocked, private execution is unimplemented, and no paper or real orders were sent.
- Next bounded task: `OV1-000G_BANKROLL_TREASURY_RISK_OF_RUIN_CALIBRATION`. OV1-000F remains a research/simulation stack; both preserved real pilots have incomplete economics. Live remains blocked, private execution is unimplemented, and the owner-operated four-hour no-order run remains a separate unlaunched action.

## OV1-000G bankroll, treasury, and risk-of-ruin research stack

- Exact status: `OV1-000G_R3_REPAIR_COMPLETE_AWAITING_FINAL_CLOSURE_AUDIT`. R3 evidence is `evidence/OV1-000G/OV1-000G-R3_EVIDENCE_RECEIPT.json`; the implementation, R1, and R2 receipts remain unchanged. Audit-003 classified the R2 receipt as `MATERIAL_DISCREPANCY`; R3 closes its registry-rebinding cause pending independent Audit 004.
- Risk-capital derivation cross-binds exact bankroll and treasury snapshots, verifies currency/NAV and venue-capital bounds, and captures deductions and source content in an issued snapshot. Missing amounts remain unknown. All current account-like inputs remain synthetic because no authenticated account-state issuer exists.
- Replay quantity granularity binds a verified 000F quote to a causally prior normalized instrument record and versioned market-truth identity. Synthetic granularity yields only synthetic quantity. Caller labels and booleans cannot create calibration; the repository has no verified calibration issuer. Ruin outputs bind the full simulation and threshold specification, and decision production eligibility is a read-only false property.
- Exact BTC quantity flooring, 000F fill-bound realistic-loss integration, advisory Kelly/fractional/robust references, drawdown/CVaR math, and bounded seeded IID/scenario path simulation remain research-only. No empirical risk percentage, Kelly fraction, drawdown threshold, reserve percentage, or ruin threshold was selected.
- Authority serialization uses a captured immutable 40-entry exact-type/token registry. The issuer serializers and digest functions retain closure-bound helpers, so rebinding module registry/provider/resolver names does not extend authority; cached wrapper controls have been removed. Regression attacks preserve the 17 enum/23 dataclass counts, reject canonical-token reuse and same-name fakes before a custom getter runs, and keep synthetic classification true.
- Decision construction still checks all five quantity bindings: risk capital, realistic loss, final fraction, instrument, and granularity. Same-budget, same-value, replay-granularity, instrument, fake-calibration, and high-capital combined regressions pass under hostile registry/helper rebinding.
- R3 implementation verification reports no known P0/P1; independent closure remains pending. Deferred P2s: real strategy calibration, block/bootstrap, portfolio covariance/Greek aggregation, production risk percentages and drawdown thresholds, owner 4-hour runtime, shock-unit redesign, percentile documentation, and post-ruin geometric-growth refinement.
- Tracked real return history and complete 000F execution economics remain insufficient for real Kelly or ruin calibration. IID scenarios are explicitly reference-only and do not model clustering. Live remains blocked, private execution remains unimplemented, and no owner account or order path was used.
- Exact next task: `OV1-000G-INDEPENDENT-AUDIT-004-CLOSURE`. Owner four-hour no-order runtime run remains separate and unlaunched.

## OV1-000D verified closure (historical)

- Exact status: `OV1-000D_VERIFIED_CLOSED`. The owner supplied final read-only audit `OV1-000D-INDEPENDENT-AUDIT-R6-CLOSURE`, PASS with no P0, no P1, and no required repairs, against HEAD `2ea81649150fabb284a9744b912ca800caa9ff31`. Its provenance and result are recorded in `evidence/OV1-000D/OV1-000D-R6_CLOSURE_RECEIPT.json`; this repository did not perform or generate the independent audit.
- At 000D closure, the next critical-path task was `OV1-000E_MINIMUM_VIABLE_EXECUTABLE_QP_STACK`. The checked-in R6 implementation receipt remains preserved at `evidence/OV1-000D/OV1-000D-R6_EVIDENCE_RECEIPT.json`.
- The R5 final audit reproduced a subclass equality/hash collision that transferred sequence-300 authority to replay A at sequence 100. R6 makes `VerifiedReplaySession` runtime non-subclassable, checks the exact class before verification/registration, and checks exact replay type before every backend state lookup.
- Base replay instances retain `object` identity equality/hash behavior. Regressions reject a custom equality/hash subclass, `types.new_class`, non-exact construction, and non-exact receivers; two legitimate base instances over the tracked R2 pilot remain isolated at 100 and 300 and reject one another’s views.
- R5 backend encapsulation, detached outputs, copy/deepcopy/deserialization isolation, sequential progression, exact views, inspection separation, future-cutoff closure, causal clock, continuity/book, and dataset authority remain covered. Both preserved pilots replay identically at sequences 1, 2, 100, 300, and final; no new public pilot ran.
- Verification: 201 pytest, 143 unittest, Ruff check/format, mypy (72 source files), pip check, preflight, 11 Draft 2020-12 schemas, 13 deterministic YAML files, both tracked pilot validations/replays, manifest, config safety, and runtime safety. Exact commands and outputs are in `evidence/OV1-000D/OV1-000D-R6_EVIDENCE_RECEIPT.json`.
- R6 implementation commit: `56276ca6419b4d9aec87e7074b8882dec10f3957`; audited head and closure result are separately identified above. Live remains blocked and private execution is unimplemented.

## OV1-000D R5 repair handoff (historical)

- Exact status: `OV1-000D_R5_REPAIR_COMPLETE_AWAITING_FINAL_CLOSURE_VERIFICATION`. R5 implementation verification passed; this is not independent gate closure. The next bounded task is `OV1-000D-INDEPENDENT-AUDIT-CLOSURE-FINAL`. OV1-000E has not started.
- The final R4 closure audit’s P1 was reproduced against the R2 pilot: after sequence 100, ordinary access to `_trusted_replay_states` allowed registry replacement, delete/reinsert, state swap, and `object.__setattr__` to set consumed sequence 300; the forged replay minted an accepted view with 200 later rows.
- R5 creates replay and view-mint weak registries inside a lexical factory and deletes the factory after constructing the typed replay API. The stores, state types, lock, and getters are absent from normal module attributes. Trusted state contains session/source strings, verified frozen raw and normalized records, capability, and integer progress/bounds; it no longer retains `VerifiedSession` or its artifact mapping. Returned step, inspection, and view records are detached copies, and view validation checks their causal position against the hidden verified raw record.
- Only verified `from_directory()` creation attaches initial state. `step()` advances one verified sequence per call. Scalar position/source properties, no-argument view minting, view validation, and `INSPECTION_ONLY` prefix inspection are the other replay operations. Prefix SHA-256 and issuer/view binding semantics remain intact.
- Ordinary module enumeration found no weak registry instances, legacy trusted-state names, getter, setter, replacement, arbitrary cursor, or caller-record view-mint operation. The trust boundary excludes debugger/process-memory changes, `ctypes`, GC object hunting, interpreter/runtime mutation, bytecode replacement, and deliberate closure-cell extraction; a Python closure is not described as a cryptographic secret.
- Full verification passed: 198 pytest tests, 143 unittest tests, Ruff check/format, mypy (72 source files), pip check, preflight, 11 Draft 2020-12 schemas, 13 deterministic YAML files, both tracked pilot validations/replays, replay mutation/view regressions, dataset materialization, and runtime safety. R2 and historical R1 pilots were not modified; no new public pilot was run.
- Exact attack details, checkpoint hashes, callable inventory, commands, security results, changed files, and commits are in `evidence/OV1-000D/OV1-000D-R5_EVIDENCE_RECEIPT.json`. Live remains blocked, private execution remains unimplemented, and no independent closure is claimed.

## OV1-000D R4 repair handoff (historical)

- R4 removed the replay instance cursor and visible-record accumulator and bound immutable prefix views to the consumed raw sequence. Its module-level weak registries were later identified as the R5 closure-audit P1; the reproduction and repair are recorded in the R5 receipt.
- R4 verification and evidence remain preserved in `evidence/OV1-000D/OV1-000D-R4_EVIDENCE_RECEIPT.json`.

## OV1-000D R3 repair handoff (historical)

- Exact status: `OV1-000D_R3_REPAIR_COMPLETE_AWAITING_FINAL_REPEAT_AUDIT`. R3 implementation verification passed; this is not independent closure. The next bounded task is `OV1-000D-INDEPENDENT-AUDIT-FINAL-REPEAT`; OV1-000E has not started.
- The old caller-constructible `DecisionCausalCutoff` and free-standing `records_available_at` authority path are removed. `VerifiedReplaySession.from_directory()` verifies sealed raw evidence, performs deterministic normalization, checks stored normalized bytes when present, and derives a stable source identity from session/artifact/normalization hashes and the causal contract.
- `step()` consumes one verified raw record in order. No normal view exists at position zero (`NO_MARKET_DATA_YET`). No-argument `authoritative_view()` returns an immutable snapshot of exactly the consumed prefix and is bound at runtime to the exact issuer replay instance. It accepts no caller sequence or decision time. Equal or backward observed UTC remains descriptive and unchanged.
- Caller-selected sequence/time queries are inspection only. `inspect_through()` returns `INSPECTION_ONLY`; `ov1 data replay` labels its result likewise, reports decision time as metadata, and sets `decision_time_used_as_filter=false`. Inspection values cannot pass authoritative view validation or create strategy/promotion evidence.
- The exact R2 attack was reproduced against pilot `20260927T183157Z-17c143071b`: the old API returned 298 normalized rows through sequence 300, all observed after the asserted 2000-01-01 UTC time. Under R3, a replay at sequence 100 can issue only sequence 100; the same CLI request returns 298 rows explicitly as `INSPECTION_ONLY`.
- WebSocket continuity and connection IDs are authorized through one-use lifecycle transitions. Market data must match the active pair; reconnect creates a fresh pair and must record `RECONNECTED` before data resumes. HTTPS discovery is fixed to `continuity-000` / `https-public`. Rehashed sequence and continuity mutations are rejected.
- R1 grouped-book semantics remain unchanged: explicit list-valued `bids` and `asks` are required, and explicit empty lists are valid. Dataset materialization binds `ov1.raw_record_sequence_causal_position.v1`; serialized raw/normalized schema versions are unchanged.
- Both preserved pilots passed raw, normalized, generated market schema, and deterministic replay validation without modification: R2 pilot 314 raw / 303 market / 11 lifecycle / 312 normalized; R1 pilot 386 raw / 373 market / 13 lifecycle / 384 normalized. No new public pilot was run.
- Full verification passed: 181 pytest tests, 143 unittest tests, Ruff check/format, mypy (72 source files), pip check, preflight, 11 tracked Draft 2020-12 schemas, 3 generated market schemas, and 13 deterministic YAML loads. Continuity, equal/backward UTC, book, dataset materialization, and offline determinism regressions pass.
- Implementation commit: `e25a018` (`fix(data): require replay-minted authoritative causal cursor`). Evidence/status commit and final HEAD are recorded in the R3 receipt.
- Live stays off, owner live authorization remains absent, `DERIBIT_ENV=test`, private execution remains unimplemented, and no credentials, private calls, account mutations, orders, or paper/shadow/live authority were used or added.

## OV1-000D R2 implementation handoff (historical)

## OV1-000D R1 repair handoff (historical)

- Exact status: `OV1-000D_R1_REPAIR_COMPLETE_AWAITING_REPEAT_INDEPENDENT_AUDIT_001`. OV1-000C remains closed; its closure-only commit `40f29724d19d6ef9f0d23123ba547a20f5039073` was fast-forwarded into `main`, and `task/ov1-000d-causal-data` was based on that commit.
- Original 000D implementation commits remain `d4037c39c95f916b036c53723735c3a1cf931ab3` and `522a00d8af9bcd31f8800ef58736c72adf269831`. R1 code, tests, and pipeline contract are in commit `0234d87`; the separate evidence/status commit is the final task HEAD.
- R1 enforces non-regressing `received_time` and `ingested_time`, plus strictly increasing `available_to_strategy_time`, for market records ordered by sequence within one `(capture_session_id, continuity_id)`. Clock comparisons reset at a new continuity and never cross sessions. Duplicate/backward availability fails closed without timestamp rewriting. Writer append/seal, raw verification, normalization/replay, decision views, and dataset materialization recheck the rule.
- `records_available_at` validates the complete verified raw session context before filtering and preserves arrival order. Grouped books require explicit `bids` and `asks` lists; explicit empty lists remain valid, while missing/null/wrong-type sides stop normalization and leave raw payloads intact.
- The earlier public pilot remains preserved under `evidence/OV1-000D/public_pilot/`. R1 revalidation found 39 adjacent duplicate availability timestamps among its 373 market records (zero receive/ingestion regressions and zero backward availability timestamps). Its historical capture, normalized bytes, manifests, and dataset identity are unchanged, but the pilot no longer qualifies as an R1 causal replay/dataset. No new public pilot was run.
- R1 full verification passed: 175 pytest tests, 143 unittest tests, Ruff check and format (153 files), mypy (72 source files), pip check, preflight, 9 tracked Draft 2020-12 schemas, 3 generated market schemas, 13 YAML files loaded deterministically twice, synthetic raw/causal/book/replay/reconnect/dataset-bridge checks, and live-safety checks. The strict clock regression matrix and preserved raw-pilot limitation are detailed in `evidence/OV1-000D/OV1-000D-R1_EVIDENCE_RECEIPT.json`.
- Deferred P2s: host UTC synchronization was not independently measured; public channels remain 100 ms aggregated; the old pilot has two `GAP_UNKNOWN` book change-ID regressions and no option trades; independent `trade_id` duplicate tracking, malformed-frame exact-payload retention, and `max_chunk_bytes` configurability remain out of scope. Live stays blocked and private execution stays unimplemented.
- Required next task: `OV1-000D-INDEPENDENT-AUDIT-001-REPEAT`. Do not claim `OV1-000D_VERIFIED_CLOSED` or start OV1-000E before that audit passes.

## OV1-000A closure

Audit 004 concluded PASS with zero P0, zero P1, no required repairs, and status `OV1-000A_VERIFIED_CLOSED`. Its result was supplied by the owner in task context and is preserved in the closure receipt; this status update does not represent an audit produced by the repository.

## OV1-000C verified closure

- The owner supplied repeat Independent Audit 003 with verdict PASS, zero P0, zero P1, and no required repairs. Its result is recorded at `evidence/OV1-000C/OV1-000C-AUDIT-003-REPEAT_CLOSURE_RECEIPT.json`; the repository did not perform or generate the independent audit.
- The audit reviewed `task/ov1-000c-research-governance` at `615cddbbd0ef52941e5101338fe57ac97d8d6a44`. The audit summary did not specify nonblocking P2 findings.
- Exact status: `OV1-000C_VERIFIED_CLOSED`. At that closure, the next task was `OV1-000D_CAUSAL_RAW_CAPTURE_AND_NORMALIZATION`; the subsequent 000D audit task is now `OV1-000D-INDEPENDENT-AUDIT-001-REPEAT`.

## Repair boundaries

- The manifest covers explicitly scoped Git-index artifacts; local secrets, environments, generated context, build/cache outputs, itself, and evidence receipt JSON are excluded as documented in `AI_HARNESS.md`.
- Risk authorization parses finite `Decimal`, integer, and float inputs into a bounded supported domain and compares exact rational products for `risk_capital × final_fraction` and `quantity × realistic_loss_per_unit`. It does not use ambient Decimal context or float intermediates for authorization.
- A permitted `RiskDecision.quantity` remains the exact authorized `Decimal` and serializes as an exact decimal string. No quantity conversion occurs after authorization. A future venue boundary must ensure `venue_quantized_order_quantity <= risk_authorized_quantity`; minimum-size infeasibility remains zero quantity.
- Unsupported, malformed, nonfinite, or unsafe numeric inputs fail closed with `NO_TRADE` and zero quantity. Computational numeric bounds are not economic calibration.
- Fill records require matched execution provenance with a source timestamp no later than the fill. JSON Schema validates structural shape; Python domain validation enforces cross-field time ordering. No simulator or private execution route was added.
- R1 and R2 remain unchanged. R3 preserves exact risk arithmetic; R4 explicitly supersedes R3's inaccurate claim that the public returned quantity cannot exceed exact authorization. Audit 004 closure is recorded separately with explicit owner-supplied provenance.

## What must not happen yet

- no real orders;
- no private execution adapter;
- no risk percentages invented per tier;
- no claim of strategy profitability;
- no expanding to multiple venues before Deribit BTC complete-loop evidence.

## OV1-000B verified closure

- The owner supplied the final independent Audit 003 result: PASS, zero P0, zero P1, and no required repairs. The repository records that result and does not claim to have generated the independent audit.
- R1 runtime-backed facts retain explicit temporal classes and freshness-aware current resolution. Point observations cease to resolve as current after their exact capture instant; documented structural facts can use old runtime evidence only as corroboration. No implicit TTL is assigned.
- R2 separates the current documented BTC Linear USDC option minimum order size (`option.minimum_order_size`: 0.01 contract, `STATIC_VERSIONED`) from the sampled API field (`option.minimum_trade_amount_observation`: 0.01 BTC, `POINT_IN_TIME`). Contract size remains a separate 1 BTC per contract fact.
- Current Deribit product documentation states the minimum order size and contract multiplier. The public `get_instrument` reference defines `min_trade_amount` as the minimum amount and quantity increment in the underlying coin for options. That field semantics is attached to the runtime sample only; the product minimum fact does not infer a step value.
- R2 re-opened the official product specification, API guidance, and public method reference at 2026-09-26 20:04 UTC. The web page bodies were not retained and no new content hashes are asserted. No public production API calls or new runtime observations were made.
- The generated report and current resolver both derive 55 current verified facts at R2 verification time. The count is not hard-coded; the minimum fact remains current after the runtime sample expires.
- The bounded same-class check found the expiration timestamp, second-strike listing, other-expiry listing, and matching-expiry-future facts remain instrument-specific point samples. Their general product mechanics are represented separately; their classes were not changed.
- The official Fees page was re-opened for R1. VIP7's published full options settlement-fee waiver is represented as a scoped tier rule linked to the general discount rule; this does not establish the owner's tier.
- Daily BTC Linear USDC delivery-fee applicability remains unresolved; daily expiry cost decisions remain blocked.
- Exact transaction-log event labels and ordering for linear USDC expiry remain unresolved; ledger reconciliation remains blocked.
- Current rate-limit documentation still contains difficult-to-reconcile non-matching-engine numeric presentations; no static rate is a safety guarantee.
- Snapshot-file and normalized-payload hashes are independently verified. Existing response digests are explicitly capture-recorded and not independently recomputable because raw response data was not retained.
- Owner-effective fees, margin mode, limits, balances, positions, API permissions and subaccount configuration remain unverified because no authenticated/private access was used.
- Production observations remain the original eight point-in-time unauthenticated public calls; no fresh market observations or Testnet observations were added during R1.
- Daily USDC fee scope, exact private transaction-log event labels/order, and rate-limit field ambiguity remain blocked external unknowns. No private access or trading authority was added.
- The audited OV1-000B head was `dae552fdf38b6babbbfb6d0ed26e1ec9d26e2260`. The harmless truth-pack README version reference was synchronized from `.2` to `.3` in the closure-only follow-up.
- R2 implementation verification and owner-supplied Audit 003 evidence are preserved separately; no independent closure was generated by this repository.

## OV1-000C R3 implementation handoff (historical)

- R3 removes the caller-controlled `TrialLedger._initialize` trust path. Production construction derives the canonical OV1 repository identity and configured trusted provider internally; the current provider policy is `NONE`, so production has no external anchor. The constructor accepts no repository identity, execution trust domain, or provider argument.
- The explicit `TrialLedger.for_synthetic_test` path derives a synthetic repository identity and hard-binds execution trust to `SYNTHETIC_TEST_ONLY`. Temporary test repositories and witness fixtures remain confined to that path; reinitializing an existing ledger is rejected.
- Audit 003's exact initializer attack now fails because the generic trust initializer is absent. The outer `F:\quant` commit fails production OV1 lineage checks. A temporary repository commit can verify only in synthetic context, and changing a synthetic witness display ID to `PRODUCTION_TRUSTED` leaves its anchor trust synthetic.
- R3 regression coverage confirms production has no provider or issued anchor, normal/service/CLI bootstrap cannot inject one, synthetic witness demonstrations remain synthetic, and synthetic repositories cannot satisfy production lineage. The direct R2 checker reported zero bypasses, all 15 preserved R1 checks remained blocked, and the R1, prior R2, and final R2 ledgers each replayed 37 events with four synthetic anchored decisions.
- Full verification passed: 143 pytest tests, 143 unittest tests, Ruff check/format, mypy across 66 source files, pip check, six Draft 2020-12 schemas, 13 deterministic YAML loads, production research-config validation, repository identity checks, preflight, synthetic replay, adversarial checks, and manifest verification. Focused repository identity validation passed three consecutive runs.
- Known P2 history remains: config hashes intentionally depend on exact YAML bytes; an earlier transient fail-closed repository-discovery error was not reproduced in the three R3 repetitions. No production anchor, private API, account mutation, order, real research result, or live/paper/shadow authority was added. Live remains blocked.
- At implementation close, the status was `OV1-000C_R3_REPAIR_COMPLETE_AWAITING_REPEAT_INDEPENDENT_AUDIT_003`. The owner-supplied repeat audit and closure are recorded above; this historical implementation receipt remains unchanged.

## OV1-000C R1 historical implementation handoff

- Typed governance contracts and the append-only JSONL hash-chain ledger retain preregistration, frozen search spaces and budgets, dataset/split identity, locked-OOS lifecycle, baseline/cost requirements, trial multiplicity, replay, and fail-closed promotion decisions.
- R1 closes the ten Audit-001 P1 findings with canonical contamination scope, split containment, global policy precedence, registered baseline/evidence lineage, verified Git/config lineage, stable multiplicity roots, a canonical stage graph, derived promotion events, semantic replay, and external-anchor-gated promotion. Production external anchoring remains unconfigured, so production promotion remains blocked.
- Synthetic-only R1 lifecycle and direct adversarial receipts are under `evidence/OV1-000C/R1_SYNTHETIC_ARTIFACTS/` and `evidence/OV1-000C/OV1-000C-R1_DIRECT_ADVERSARIAL_RESULTS.json`. No market data, real research result, trading alpha, or independent OV1-000C closure is claimed.
- R1 verification: 135 pytest tests and 135 unittest tests passed; Ruff check/format, mypy (65 source files), pip check, all 6 Draft 2020-12 schemas, all 13 YAML documents loaded twice, governance config validation, direct adversarial checks, synthetic ledger replay, and manifest validation passed. The R1 receipt contains the commands and results.
- The operational default ledger remains absent; no runtime trial history was fabricated. Live trading remains blocked.
- Exact status: `OV1-000C_R1_REPAIR_COMPLETE_AWAITING_INDEPENDENT_AUDIT_002`.
- Next critical-path task: `OV1-000C-INDEPENDENT-AUDIT-002`.
