# OV1 research governance

OV1 records research intent and evidence before it can influence model selection. The local research ledger is an append-only JSONL event stream. Each event is sequenced, timestamped in UTC, linked to the prior event hash, and replayed before a new event is appended. The configured writer lock permits one local writer at a time. A stale lock or invalid history fails closed and requires operator investigation; the program does not repair or rewrite prior events.

## Hypotheses, plans, and search

A hypothesis is registered independently of a run and records its statement, rationale, expected effect, falsification conditions, family, author type, and known failure modes. Human, AI, and collaborative authorship use identical trial-count rules.

Every result-bearing experiment uses a frozen, versioned plan. It records the dataset specification, split, family, search space, maximum attempts, baselines, cost policy, metrics, acceptance criteria, failure modes, random-seed policy, intended research stages, OOS intent, code/config expectations, and multiple-testing family. A frozen version is immutable. A material change creates the next plan version or a new hypothesis, and previous versions and attempts remain in history.

Each search parameter has an explicit fixed value, allowed values, or closed numeric range, with an optional preregistered condition. An outside candidate is rejected and recorded. An attempt beyond the plan budget is also retained as a rejected attempt; it does not become an ordinary trial. No optimizer is included here.

## Trial counting and failed results

Every inspected material result counts toward the statistical multiplicity count, including negative, failed, abandoned, AI-generated, or rejected candidates. It cannot be removed from the count after inspection. AI and human candidates are treated equally. Plan versions for one hypothesis retain both family IDs; related hypotheses can share a multiple-testing family. The ledger also preserves a global count, and branches do not reset either sequence.

Every `TRIAL_STARTED` event permanently increments the trial-family, multiple-testing-family, plan, and `multiplicity_root_hypothesis_id` research-attempt counts. A later technical failure never reduces those conservative counts. A separate statistical count can exclude a technical failure only when the event has a deterministic failure category, registered file-backed technical evidence, and no prior completed material result. An opaque evidence reference is rejected. A cancellation after start is retained and still counts as an attempt; it is not a statistical result unless material metrics were inspected. Inspected metrics on a governance-rejected candidate remain in its rejection event and count statistically.

## Dataset and split identity

A planned dataset specification describes venue/product scope, instrument selection, time range, causal timestamp requirements, raw source classes, normalization intent, and split intent. The authority-bearing venue and product values are checked against a small registered alias set and map to `DERIBIT` and `BTC_LINEAR_USDC_OPTIONS`. Unknown values reject; display labels remain non-authoritative. The broad market/product identity is derived from those canonical IDs and deliberately excludes instrument-selection wording, so changing a selector cannot narrow OOS contamination. A planned specification is not a materialized dataset and cannot support promotion.

A materialized identity hashes its spec reference, content hashes for source artifacts, schema version, time bounds, partition IDs, and normalization/transformation versions. Changing those inputs produces another identity. A trial binds one materialized identity and the frozen UTC split identity. Development, validation, locked-OOS ranges, and every walk-forward fold range must be inside the materialized dataset's UTC time bounds. Development, validation, and locked-OOS ranges must also be chronological and non-overlapping; the OOS segment ID is derived from its exact UTC range. Fixture hashes in tests are synthetic and do not identify market data.

## Locked OOS

Before access, a lock binds the exact hypothesis and plan hash, materialized dataset, split and OOS segment, commit, config hash, and UTC lock time. Every later access records its actor, purpose, code/config lineage, evidence reference, and whether metrics were revealed. Reveal is irreversible.

Changing a design after reveal contaminates the prior segment for that hypothesis. A later locked-OOS claim needs a new plan version and an untouched OOS segment. The ledger compares canonical venue/product identity and UTC interval, plus intersections of verified `SOURCE_RAW_DATA` content hashes. Artifact IDs and order do not define source lineage; unverified declared hashes do not count. Exact and partial overlap remain revealed when a caller changes a display label, dataset ID, split ID, segment context, plan version, child hypothesis, source IDs, or instrument-selection wording. A genuinely disjoint future interval remains usable when its other lineage and governance checks pass. A pre-reveal plan change preserves the old version and invalidates its lock against the current design; a fresh lock is allowed only while its segment remains untouched.

## Baselines, costs, and acceptance

Plans name required baseline identities from the governance registry; this task records identities and requirements but implements no baseline strategy. An advanced model cannot be promoted on absolute performance alone. Economic claims require a versioned cost-model reference; missing or unavailable costs block promotion. `NOT_APPLICABLE` is for explicitly non-economic checks.

Required acceptance criteria are machine-readable metric/operator/threshold/unit/scope records frozen in the plan. The evaluator compares finite exact decimal strings deterministically. A failed or missing required metric blocks promotion. Empirical thresholds belong to individual preregistrations, not the governance config.

## Multiple-testing lineage and promotion

The ledger preserves family and global attempt order, selection ancestry, searched parameters, metric history, dataset/split identities, OOS reveal state, and baseline comparisons. Future walk-forward, purge/embargo, parameter-stability, DSR, and PBO/CSCV work can consume that lineage. Their mathematics and any DSR/PBO values are not implemented here; control states remain explicit until evidence exists.

The canonical stage graph is fixed in code: hypothesis, sanity, development, walk-forward validation, transaction-cost stress, parameter stability, locked OOS, benchmark comparison, and paper-eligibility review. Hypothesis and sanity are derived from registered hypothesis/plan state. A plan cannot skip a predecessor by supplying its own stage order. `NOT_APPLICABLE` is allowed only for walk-forward validation when no folds are frozen, or parameter stability when every search parameter has a singleton domain. Economic plans must pass transaction-cost stress. A predecessor advances only from an inspected, accepted result with passing criteria, registered result and baseline evidence, matching lineage, a registered baseline, verified code/config, and the global clean-tree requirement. Rejected results do not advance.

Global policy is a minimum requirement: effective clean-tree enforcement is `global_require_clean OR plan_require_clean`. A plan cannot weaken a true global policy. The baseline registry must be present; baseline comparisons bind identity, dataset, split, plan, trial family, cost-model reference, and file-backed evidence. Promotion evidence must resolve to registered typed artifacts whose content hashes and code/config/data lineage are replay-verified. Provenance is derived from the immutable ledger execution trust domain: synthetic-test ledgers derive `SYNTHETIC_TEST`; ordinary production ledgers derive `UNKNOWN_UNVERIFIED` until a trusted real-data producer exists. The legacy artifact `synthetic` field is retained for R1 event compatibility and cannot grant real provenance. Content hashes cannot cross derived provenance classes. Commit IDs are checked only within the bootstrap-discovered OV1 repository identity; callers cannot select a Git root. Config hashes are SHA-256 of the exact canonical YAML file bytes, so semantically equivalent formatting changes produce different hashes. Semantic YAML canonicalization remains a non-blocking P2 and is not used to weaken verification.

Promotion decisions are derived events. Append and replay recompute eligibility and blockers from the verified state, then compare the full decision payload. Eligible decisions are durably written with an external anchor receipt in the same append transaction. `LOCKED_OOS` trial start requires an exact prior lock, and an OOS result requires a prior reveal. AI or owner recommendations are recorded as context and cannot bypass deterministic checks. Eligibility applies only to the next research gate; this ledger cannot grant paper, shadow, live, or E2–E7 evidence authority.

## Operator commands

```text
ov1 research validate-config
ov1 research verify-ledger
ov1 research summary
ov1 research trial-counts [--family FAMILY_ID]
ov1 research oos-state
ov1 research evaluate-promotion --trial-id TRIAL_ID --stage DEVELOPMENT
```

The default ledger is `data/research/trial_ledger.jsonl`. `PASS_EMPTY` means only `NO_LEDGER_HISTORY_TO_VERIFY`; it proves no trial, OOS, evidence, or promotion lineage. Nonempty local history can be reported as `LOCAL_INTEGRITY_VERIFIED`, which means event hashes, semantics, artifact files, and the local head agree. A local unkeyed chain plus local checkpoint is tamper-evident for ordinary edits but does not prevent rollback if both are restored or recomputed.

Promotion requires `EXTERNAL_MONOTONIC_ANCHOR_VERIFIED`. The trusted production provider registry currently contains only `NONE`, so production promotion blocks with `EXTERNAL_LEDGER_ANCHOR_REQUIRED`. Implementing the provider interface or choosing a provider ID cannot add trust. Synthetic tests may inject a witness only through `TrialLedger.for_synthetic_test`; that immutable execution context stays `SYNTHETIC_TEST_ONLY`, regardless of witness display ID. Historical receipt authenticity is checked separately from currentness: a stale authentic receipt cannot satisfy a new promotion request after the witness advances. Synthetic lifecycle results remain synthetic E1 research-gate demonstrations only and cannot grant E2–E7, paper, shadow, or live authority.

A writer-lock file left after a process failure is not automatically deleted: verify that the recorded process has stopped and inspect the ledger before removing the stale lock manually. Failed appends roll back any partial event bytes if checkpoint persistence fails. Do not edit ledger lines to recover history; corrections are appended as correction events.

JSONL and head-checkpoint parsing reject duplicate object keys at every nesting level. JSON Schema adds UTC-only timestamp patterns and numeric parameter constraints that exclude booleans. Dataset and split content-addressed identity checks require Python semantic validation (`PYTHON_SEMANTIC_VALIDATION_REQUIRED`) in addition to schema validation.
