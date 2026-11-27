# AGENTS.md — Mandatory AI Operating Contract

This file applies to ChatGPT, Claude, Gemini, Codex, local models, and human contributors.

## 1. Mission

Build OV1 as a personal production-quality adaptive volatility quant engine, beginning with Deribit BTC options. Optimize for correctness, evidence, replayability, safety, maintainability, and real executable economics.

## 2. Mandatory read order

Before modifying code or canonical decisions:

1. `AI_HARNESS.md`
2. `PROJECT_STATUS.md`
3. `docs/canonical/VOLUME_I_CANONICAL_THESIS.md`
4. `docs/canonical/VOLUME_II_QUANTITATIVE_MATHEMATICS.md`
5. `SKILLS.md`
6. relevant `.ai/skills/*/SKILL.md`
7. relevant ADR/runbook/task contract

- Before proposing a new mission, resuming work, or changing product scope, read `OV1_AI_PRODUCT_ALIGNMENT_CONTRACT.md`; apply it as a decision-selection supplement without overriding safety, canonical mathematics, or explicit authorizations.

## 3. Non-negotiable invariants

- Live trading is OFF by default.
- Never fabricate owner authorization.
- Never place or enable live orders as a side effect of tests, research, setup, or documentation.
- Unknown/inconsistent account or market truth => no new risk.
- No mark/mid fantasy fills in strategy evidence.
- No future information or timestamp leakage.
- No martingale, loss chasing, forced daily trading, or forced profit targets.
- No naked short-vol strategy in the initial program.
- No secret/API key in source control, logs, evidence, or prompts.
- AI/LLM output cannot directly override deterministic risk authority.
- Capital tier does not equal strategy authority. Capability and evidence gates are separate.
- If minimum executable size exceeds allowed risk, the correct quantity is zero.

## 4. Before code changes

Every implementation task must state:

- objective;
- why it matters;
- in scope / out of scope;
- risks and failure modes;
- verification plan;
- expected artifacts;
- success criteria.

## 5. Engineering loop

```text
PRE-FLIGHT
→ read canonical context
→ inspect current code/evidence
→ define one bounded task
→ implement minimal change
→ run deterministic/unit/property tests
→ run task-specific verification
→ write evidence receipt
→ update PROJECT_STATUS/HANDOFF if state changed
→ exact scoped Git delivery, if separately authorized
```

## 5.1 Authorized work package continuity

Treat one bounded owner-approved work package as the execution unit; its implementation, focused tests, in-scope repairs, re-verification, review, evidence, and handoff are internal steps. If the owner grant covers those operations, complete them without asking for approval again after each step or after a failure that is repairable within the approved scope and budget.

A handoff records a checkpoint; it is not a stop while a preauthorized step remains. Continue until the package is verified complete or a real authority, scope, safety, dependency, or budget boundary is reached. Continue across separate tasks only when the owner approved an explicit finite sequence.

Keep Git rights explicit. Staging, committing, pushing, opening a PR, merging, and deploying are separate operations; perform each only when the current grant names it.

## 6. Evidence policy

Claims are not accepted because an AI says “PASS.” Evidence must point to tests, receipts, datasets, hashes, commands, or primary sources.

## 7. Research policy

- Register hypotheses before broad search/tuning.
- Record every trial that can influence selection.
- Preserve failed trials.
- Protect locked OOS data.
- Advanced models must beat simple baselines under the same executable cost model.

## 8. Resource policy

Default `OV1_MAX_HEAVY_CONCURRENCY=1`. Long research jobs need a time budget, checkpoint/resume, bounded inputs, heartbeat, and safe cancel. Agents should not launch long owner-machine runs without explicit owner initiation.

## 9. Definition of done

A change is not complete until:

- code/docs match the task contract;
- tests/verification have run;
- no live-safety invariant was weakened;
- evidence is durable;
- handoff explains what changed, what did not, and the next bounded task.
