# Current Handoff

## Current state

Repository template and AI harness are created. Volume I and Volume II are canonical source documents. The codebase contains only mathematical/safety primitives and a read-only public Deribit HTTP client. Live execution is absent by design.

## Next recommended bounded task

`OV1-000A_REPOSITORY_CONTRACT_FREEZE`

Convert the canonical invariants into machine-readable schemas/configs without inventing empirical risk parameters.

## Required verification

- harness preflight PASS;
- unit tests PASS;
- live gate remains false;
- `.env` has no secret values;
- all new contracts trace to Volume I/II or current primary-source evidence.

Use `.ai/prompts/HANDOFF_TEMPLATE.md` after completing work.
