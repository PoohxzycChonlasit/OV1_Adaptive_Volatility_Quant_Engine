# OV1 research governance

OV1 records research intent and evidence before it can influence model selection. The local research ledger is an append-only JSONL event stream. Each event is sequenced, timestamped in UTC, linked to the prior event hash, and replayed before a new event is appended. The configured writer lock permits one local writer at a time. A stale lock or invalid history fails closed and requires operator investigation; the program does not repair or rewrite prior events.

## Hypotheses, plans, and search

A hypothesis is registered independently of a run and records its statement, rationale, expected effect, falsification conditions, family, author type, and known failure modes. Human, AI, and collaborative authorship use identical trial-count rules.

Every result-bearing experiment uses a frozen, versioned plan. It records the dataset specification, split, family, search space, maximum attempts, baselines, cost policy, metrics, acceptance criteria, failure modes, random-seed policy, intended research stages, OOS intent, code/config expectations, and multiple-testing family. A frozen version is immutable. A material change creates the next plan version or a new hypothesis, and previous versions and attempts remain in history.

Each search parameter has an explicit fixed value, allowed values, or closed numeric range, with an optional preregistered condition. An outside candidate is rejected and recorded. An attempt beyond the plan budget is also retained as a rejected attempt; it does not become an ordinary trial. No optimizer is included here.

## Trial counting and failed results

Every inspected material result counts toward the statistical multiplicity count, including negative, failed, abandoned, AI-generated, or rejected candidates. It cannot be removed from the count after inspection. AI and human candidates are treated equally. Plan versions for one hypothesis retain both family IDs; related hypotheses can share a multiple-testing family. The ledger also preserves a global count, and branches do not reset either sequence.

All started attempts remain in the operational count. A technical failure is excluded from the statistical count only when no material outcome was observed or used and the failure reason and technical evidence are present. A cancellation before an outcome is also retained but is not a statistical trial. Inspected metrics on a governance-rejected candidate remain in its rejection event and count statistically.

## Dataset and split identity

A planned dataset specification describes venue/product scope, instrument selection, time range, causal timestamp requirements, raw source classes, normalization intent, and split intent. It is not a materialized dataset and cannot support promotion.

A materialized identity hashes its spec reference, content hashes for source artifacts, schema version, time bounds, partition IDs, and normalization/transformation versions. Changing those inputs produces another identity. A trial binds one materialized identity and the frozen UTC split identity. Development, validation, and locked-OOS ranges must be chronological and non-overlapping; the OOS segment ID is derived from its exact UTC range. Fixture hashes in tests are synthetic and do not identify market data.

## Locked OOS

Before access, a lock binds the exact hypothesis and plan hash, materialized dataset, split and OOS segment, commit, config hash, and UTC lock time. Every later access records its actor, purpose, code/config lineage, evidence reference, and whether metrics were revealed. Reveal is irreversible.

Changing a design after reveal contaminates the prior segment for that hypothesis. A later locked-OOS claim needs a new plan version and an untouched OOS segment. The ledger rejects overlapping revealed periods within the same venue/product scope, even if someone registers a different dataset or split identity. A pre-reveal plan change preserves the old version and invalidates its lock against the current design; a fresh lock is allowed only while its segment remains untouched.

## Baselines, costs, and acceptance

Plans name required baseline identities from the governance registry; this task records identities and requirements but implements no baseline strategy. An advanced model cannot be promoted on absolute performance alone. Economic claims require a versioned cost-model reference; missing or unavailable costs block promotion. `NOT_APPLICABLE` is for explicitly non-economic checks.

Required acceptance criteria are machine-readable metric/operator/threshold/unit/scope records frozen in the plan. The evaluator compares finite exact decimal strings deterministically. A failed or missing required metric blocks promotion. Empirical thresholds belong to individual preregistrations, not the governance config.

## Multiple-testing lineage and promotion

The ledger preserves family and global attempt order, selection ancestry, searched parameters, metric history, dataset/split identities, OOS reveal state, and baseline comparisons. Future walk-forward, purge/embargo, parameter-stability, DSR, and PBO/CSCV work can consume that lineage. Their mathematics and any DSR/PBO values are not implemented here; control states remain explicit until evidence exists.

Promotion returns typed blocking reasons for missing or superseded preregistration, invalid lineage, unmaterialized or mismatched data, invalid split, search/budget violations, missing baseline/cost/evidence, failed criteria, dirty code where clean evidence is required, missing validation stages or OOS lock, contamination, and invalid ledger state. AI or owner recommendations are recorded as context and cannot bypass the deterministic checks. Eligibility applies only to a next research gate; this ledger cannot grant paper, shadow, live, or E2–E7 evidence authority.

## Operator commands

```text
ov1 research validate-config
ov1 research verify-ledger
ov1 research summary
ov1 research trial-counts [--family FAMILY_ID]
ov1 research oos-state
ov1 research evaluate-promotion --trial-id TRIAL_ID --stage DEVELOPMENT
```

The default ledger is `data/research/trial_ledger.jsonl`. An empty ledger verifies as `PASS_EMPTY`. A writer-lock file left after a process failure is not automatically deleted: verify that the recorded process has stopped and inspect the ledger before removing the stale lock manually. Do not edit ledger lines to recover history; corrections are appended as correction events.
