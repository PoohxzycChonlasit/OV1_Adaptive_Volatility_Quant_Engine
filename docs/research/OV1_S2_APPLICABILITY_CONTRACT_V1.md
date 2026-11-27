# OV1 S2 Applicability Contract v1

**Contract ID:** ov1.s2.applicability.v1

**Registry schema version:** ov1.s2.applicability.v1

**Status:** OWNER_SCOPE_APPROVED / DESIGN_DRAFT / TRUST_ROOT_UNVERIFIED / NOT_ACTIVE
**Scope authority:** Mission OV1_CANONICAL_S2_APPLICABILITY_CONTRACT_015 authorizes this bounded contract design and offline engineering scope. The instruction is not a signed owner receipt and grants no trial-start, capture, scientific-promotion, paper, shadow, or live authority.

## 1. Purpose and separate identities

This contract defines how a research trial is classified as the existing S2 candidate and how that classification follows immutable evidence through ledger replay. It prevents a caller from opting out of S2 validation by omitting or relabeling generic fields. It does not change S2 economics, define a new candidate, qualify a data source, or authorize a trial.

These identities and permissions are distinct:

| Concept | Current identity or state | Meaning |
|---|---|---|
| Strategy family | S2, as named in Volume I, section 12 | Research taxonomy only. It is not a candidate or authority. |
| Candidate design identity | S2_DAILY_09UTC_MINIMUM_LOT_ATM_LONG_STRADDLE_TO_DELIVERY_NO_HEDGE | Existing design-intent identifier. It does not identify a frozen economic rule. |
| Candidate design contract version | UNRESOLVED; design intent only | OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_V3 is a development nuisance contract, not a frozen S2 candidate contract. Do not substitute it as one. |
| Research applicability | A unique active, trusted registry entry under this contract | Determines which validation and lineage rules apply. A string or hash supplied by a caller cannot establish it. |
| Preregistered trial authority | Separate existing governance and future explicit trial authority | Applicability classification does not start or authorize a trial. No S2 trial is registered or started. |
| Live trading authority | Separate future promotion and owner authorization | This contract grants none. LIVE remains BLOCKED. |

The proposed S2 candidate remains design-level only. Its economic decision rule, final candidate contract, formal hypothesis, and formal plan are not frozen. Nothing here fills those gaps.

## 2. Registry entry and identity

The registry is a small immutable catalog of trial-candidate applicability entries, not a caller-selected switch. Every new scientific trial must resolve to exactly one active trusted entry. Entries may classify an exact candidate as S2 or explicitly classify an exact candidate as another registered strategy family. There is no default NON_S2 classification.

An entry must contain, at minimum:

- registry schema version and applicability contract ID;
- an explicit classification and canonical strategy-family ID;
- the existing candidate ID, without inventing a replacement;
- the frozen candidate design contract ID, version, and content hash;
- the exact hypothesis ID and `hypothesis_core_sha256`, defined below;
- the applicable source/row-manifest contract and version;
- the exact quarantine ID and record hash where S2 applies;
- the entry identity derived from the canonical entry body.

The registry entry ID is `sha256:` followed by the lowercase SHA-256 digest of the canonical JSON bytes of the complete entry body, excluding only the derived entry ID. Detached approval evidence is stored and resolved outside that body: the approval envelope binds the completed entry ID, so including its hash in the entry would create a cycle. The envelope is independently content-addressed after signing; its content hash is not an input to the entry ID. The entry ID is content-derived, never random. A digest proves that bytes match a digest; it does not prove who approved them.

Hash construction is acyclic and ordered: (1) freeze the candidate design contract and compute its hash; (2) compute `hypothesis_core_sha256` over the canonical hypothesis projection with the single top-level `applicability_binding` field omitted; (3) build and hash the registry entry body using that core hash; (4) create and sign a detached approval envelope binding the resulting entry ID; and (5) create the bound Hypothesis and other governance objects. The bound Hypothesis retains its full canonical hash, including `applicability_binding`; downstream plans and trial events bind that full hash. No identity field may be backfilled into an earlier hash projection.

The trusted approval-evidence reference is resolved by the independent authority using the exact tuple `(authority_id, key_id, approval_sequence, registry_entry_id)`. It is not a caller-selected locator or a registry-body field. The authority response must return the signed envelope, its independently recomputed content hash, and authoritative current, expiry, revocation, and rollback status. The resolver verifies the envelope signature and exact entry/candidate/hypothesis scope against independently provisioned trust. A missing or unverifiable authority response yields `ACTIVATION_AUTHORITY_UNVERIFIED`.

There is no active S2 registry entry today. The existing candidate identifier is design intent, no S2 hypothesis or plan is formally registered, and no final candidate-contract version or authenticated approval reference exists. Do not invent values to fill these fields. An incomplete or draft entry is not resolvable for trial admission.

## 3. Canonical serialization and conflict handling

Use the existing research `canonical_json` rules in `src/ov1/research/models.py`: convert supported domain values to JSON-compatible values; sort object keys; use compact separators `,` and `:`; preserve Unicode without normalization; reject non-finite numbers; encode as UTF-8 without a byte-order mark; hash the exact encoded bytes without a trailing newline. UTC datetimes use microsecond precision and `Z`; enums use their wire values; decimals use exact base-10 strings. Arrays retain their declared order; any set-like registry field must be sorted by the schema before hashing. Registry schema validation rejects unknown fields and duplicate JSON object keys.

The registry resolver must reject missing or altered hashes, unsupported schema or contract versions, invalid signatures, expired or revoked approvals, duplicate active mappings, conflicting classifications for the same candidate or hypothesis identity, and any registry entry whose canonical content does not reproduce its entry ID. It must not choose the newest or most convenient conflicting entry.

Caller-provided strategy strings, `is_s2` booleans, dataset names, product scope, hashes without verified bytes, and mutable configuration aliases are descriptive input only. They cannot resolve applicability or disable validation.

## 4. Trusted authority and activation

Production activation requires a detached Ed25519 signature over a canonical approval envelope that binds all of the following: contract ID and version, registry-entry SHA-256, exact candidate ID, hypothesis ID and `hypothesis_core_sha256`, classification, the limited purpose `RESEARCH_APPLICABILITY_CLASSIFICATION`, issuing authority ID, key ID, issue time, expiry, and monotonic approval sequence. The signed payload binds the entry but does not need the final envelope's own content hash. After signing, the envelope can be content-addressed independently and located through the trusted approval source; the resolver verifies that the signed entry ID reproduces and that the approval scope matches that entry. The signature must verify against an owner public key whose fingerprint is independently provisioned in a trust root outside the candidate registry and repository-controlled configuration. The trusted authority must also establish that the approval is current and not revoked or rolled back. The verifier code and trust-root distribution must themselves be protected by an independently verified release/runtime trust boundary.

An applicability approval may classify and bind research evidence only. It cannot authorize a trial start, capture, OOS access, source admission, model promotion, paper/shadow activity, or live trading. Those remain separate permissions with their existing gates.

The repository currently has no owner-key verifier or trusted candidate-applicability registry. Its external production anchor-provider registry contains only `NONE`; the ledger-anchor interface is not an owner-signature verifier. The local mission instruction, document hash, repository commit, self-generated signature, or registry hash cannot substitute for the required trust root. Current state is therefore `ACTIVATION_AUTHORITY_UNVERIFIED`; production resolution must fail closed.

## 5. S2 and non-S2 resolution

For every new trial start, the trusted resolver must return exactly one of:

- `REGISTERED_S2`: one active signed entry binds the exact S2 candidate and its required evidence contract; or
- `REGISTERED_NON_S2`: one active signed entry binds the exact non-S2 candidate, its canonical family, and its hypothesis identity.

Any absent, ambiguous, unsupported, legacy-only, or untrusted identity resolves to `UNKNOWN` and denies a new scientific trial start. Unknown never means non-S2. A candidate cannot become non-S2 by changing a label, omitting `strategy_model_family`, choosing a broad dataset scope, or copying another entry's ID. A non-S2 entry requires the same independent trust proof as an S2 entry and must bind the exact candidate/hypothesis content; no wildcard or product-family exclusion is permitted.

This preserves unrelated research only when its exact candidate identity has trusted non-S2 provenance. The current baseline registry contains benchmark names, not strategy-applicability entries, and no trusted non-S2 strategy mapping was found. Consequently this contract does not claim that current generic trial starts are safely classifiable.

## 6. Required evidence-binding chain

All references are immutable IDs and hashes. Each validator compares the referenced content; equality of caller-supplied hash-shaped strings is insufficient.

| Object | Required binding and validation |
|---|---|
| Trusted candidate registry | Verify schema, canonical entry hash, detached approval signature, independently trusted issuer/key, scope, expiry, currentness, and conflict-free classification. |
| Hypothesis | Carry the registry entry ID/hash and exact hypothesis ID. The registry entry binds `hypothesis_core_sha256`, the canonical hypothesis projection with only its top-level `applicability_binding` omitted. Hash the full bound Hypothesis separately and use that full hash in downstream objects and trial events. Generic family text remains non-authoritative. |
| ExperimentPlan | Carry the same entry ID/hash and candidate design contract version/hash. Its frozen plan identity/hash must bind the exact hypothesis. Applicability does not freeze the economic policy or grant trial authority. |
| MaterializedDataset | Bind the same entry ID/hash, dataset/spec identities, source artifact identities and hashes, schema/transformation versions, and a verified row-manifest ID/hash. |
| Row manifest | Bind exact row IDs to witnessed source reads, feature/label dependencies, causal event/availability times, source artifact bytes, producer/version, dataset specification, and split applicability. Do not infer row completeness from aggregate ranges or a supplied hash. |
| SplitPlan | Bind the same applicability entry and the existing S2 quarantine identity/hash. Preserve its half-open interval and dependency checks. The quarantine is an exclusion rule, not an applicability discriminator. |
| TrialStarted v2 | Repeat the registry ID/hash and exact hypothesis, plan, dataset, row-manifest, split, and quarantine identities/hashes. Missing or mismatched bindings reject admission. This binding does not itself authorize starting a trial. |
| TrialLedger replay | Recompute the same chain from the trusted registry and file-backed evidence. Enforce it centrally in event application/replay and before append so `ResearchGovernance.start_trial` and direct `TrialLedger.append` have the same invariant. |

The current quarantine identity to reuse is `ov1-s2-engineering-tardis-deribit-btc-perpetual-2019-07-01-v1`, with payload SHA-256 `82b88696c8b1106176dd2ed4e9dae5bf1a6ef842c0f89901543874ef2f7ebabf`. Its local record explicitly says `IMPLEMENTED_LOCAL_NOT_COMMITTED` and says it is not a signed or cryptographically authenticated owner receipt. Binding it preserves the exclusion; it does not upgrade its provenance.

Mission 013's `ov1.s2.row_dependency_manifest.synthetic.v1` adapter and witnessed-read verification are reusable for synthetic contract tests only. The module explicitly is not connected to `ResearchGovernance` or `TrialLedger`; its synthetic labels and hashes do not establish real-source lineage. No real S2 row-manifest producer or source-provenance trust is established here.

## 7. Legacy events and migration

Do not rewrite, backfill, or retroactively approve historical events.

| Operation | v1/ambiguous applicability behavior |
|---|---|
| Read an old event | Parse and preserve the original payload and hash chain when structurally valid. Report its applicability as `LEGACY_UNKNOWN`; do not infer S2 or non-S2. |
| Reconstruct history | Preserve historical trial counts and event ordering. Separate ledger byte/hash integrity from applicability resolution. A replay can be integrity-valid while scientific applicability remains unknown. |
| Start a new trial | Require an explicit v2 applicability binding resolving to one active trusted registry entry. Missing, legacy, or ambiguous identity denies admission. |
| Current scientific eligibility | A legacy event with unresolved applicability is not eligible evidence and cannot be used to claim an S2 or non-S2 result. Preserve it and its existing count. |
| Replay verification | Verify historical event integrity without changing the event. Return a distinct unresolved-applicability state; reject tampered or conflicting v2 bindings. Do not report generic ledger integrity as proof of scientific eligibility. |

If an ambiguous legacy trial could overlap the intended candidate or multiplicity family and disjointness cannot be established from retained evidence, new scientific admission remains blocked. Any future evidence-based historical adjudication must be a separate, explicitly authorized record; it cannot alter original event bytes or grant retroactive trial authority.

Migration is additive: retain the existing v1 event parser for history, introduce an explicit v2 trial-start discriminator and required bindings, and make the central replay/apply path and append path agree. Do not silently reinterpret old payloads as v2 or activate a registry by file presence. Activation occurs only after the signed trust root, verified registry, production row-manifest producer, schema/replay migration, and focused bypass regressions are independently verified. No migration or activation is performed by this document.

## 8. Current feasibility and disposition

Direct inspection of the current models and call graph found no typed applicability binding on `Hypothesis`, `ExperimentPlan`, `MaterializedDataset`, or `TrialStarted`; no trusted strategy registry or owner-signature verifier; and generic reachable `ResearchGovernance.start_trial` / `TrialLedger.append` and replay paths. The candidate and its economic policy remain unfrozen. The existing row-lineage implementation is synthetic-only. Legacy trial payloads have no applicability discriminator.

Implementing central enforcement safely now would require a cross-object model and schema migration, a trusted S2 and non-S2 registry/resolver, an independently authenticated owner trust root, explicit legacy replay/current-eligibility semantics, and a real row-lineage producer. With no trusted non-S2 registry, any fail-closed guard would also stop otherwise valid generic research; allowing generic inputs through would preserve the S2 disguise bypass. This exceeds a safe minimal integration and cannot be repaired by a string classifier or local digest.

Therefore this v1 contract remains a design draft and inactive. No production admission code, schema, tests, canonical economic rules, trial ledger, or evidence is changed by Mission 015. Required implementation tests are specified by the mission and should exercise the real governance entrypoint, direct append, event replay, legacy handling, trusted synthetic fixtures, and a trusted non-S2 fixture only after the trust/identity boundary exists. Until then, implementation is blocked and scientific gates remain unchanged.

## 9. Status boundary

| Status | Mission 015 disposition |
|---|---|
| CONTRACT_DRAFTED | Yes, this inactive design specification. |
| OWNER_SCOPE_APPROVED | Yes, by the current task instruction only; not a signature or trust-root proof. |
| TRUST_ROOT_AUTHENTICATED | No: `ACTIVATION_AUTHORITY_UNVERIFIED`. |
| IMPLEMENTED_OFFLINE | No: production integration stopped at the feasibility gate. |
| FOCUSED_TESTED | No: no implementation or test-only registry was added. |
| INDEPENDENTLY_REVIEWED | Yes: the corrected design received a bounded read-only review; this is not an authenticated receipt. |
| PRODUCTION_ADMISSION_INTEGRATED | No. |
| REAL_SOURCE_VERIFIED | No. |
| COMMIT_READY / COMMITTED / PERMANENTLY_ENFORCED | No / No / No. |

**Scientific gates:** D2=DEFER; D3_DATA=NOT_QUALIFIED; D5_FINALITY=UNKNOWN; SOURCE_ADMISSION=NOT_ADMITTED; S2=FROZEN; VALIDATED_EXECUTABLE_EV=NO; LOCKED_OOS=PROTECTED; LIVE=BLOCKED.

**References:** [Volume I, strategy families and research governance](../canonical/VOLUME_I_CANONICAL_THESIS.md); [research governance contract](OV1_RESEARCH_GOVERNANCE.md); [S2 development nuisance accrual contract](OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_CONTRACT.md); [S2 candidate readiness note](OV1_FIRST_EXECUTABLE_EDGE_PREREGISTRATION_READINESS.md); [S2 engineering quarantine record](OV1_S2_ENGINEERING_DATA_QUARANTINE_V1.json).
