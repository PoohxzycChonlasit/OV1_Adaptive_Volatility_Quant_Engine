# OV1 · Adaptive Volatility Quant Engine

> **📍 BTC options research · Live blocked**

A Python scaffold for studying whether short-horizon BTC options volatility and distribution estimates can survive cost, liquidity, and model-risk checks. The repository separates canonical research from runtime evidence and owner permissions.

[Workflow](#workflow) · [What to know](#what-to-know) · [Start here](#start-here) · [Document index](#document-index)

---

## Workflow

Documented flow; scope and evidence limits are listed below.

```mermaid
flowchart TD
    A["Canonical thesis"]
    B["Mathematics and costs"]
    C["Offline engineering checks"]
    D["Read-only feasibility gate"]
    E["Owner authorization required"]
    A --> B --> C --> D --> E
```

**In order:** Canonical thesis → Mathematics and costs → Offline engineering checks → Read-only feasibility gate → Owner authorization required.

## What to know

- **Closed checkpoint:** PROJECT_STATUS records OV1-000G as verified closed from an owner-supplied independent review receipt.
- **Runtime evidence:** The project status records a bounded no-order smoke; the separate extended owner run was not launched.
- **Unresolved:** Private order execution is not implemented. No validated profitable strategy or owner live authorization is recorded.
- **Next named gate:** OV1-001 is a feasibility-proof phase concerning historical and live read-only evidence. Naming it does not start or approve it.

## Start here

Read PROJECT_STATUS first and then the two canonical volumes. Use the named receipts for which checks actually ran. Treat requirements and thesis assumptions as claims to test, not as deployment instructions.

## Document index

| Open | File |
| --- | --- |
| Canonical status and gates | [`PROJECT_STATUS.md`](PROJECT_STATUS.md) |
| Thesis and scope | [`docs/canonical/VOLUME_I_CANONICAL_THESIS.md`](docs/canonical/VOLUME_I_CANONICAL_THESIS.md) |
| Mathematics | [`docs/canonical/VOLUME_II_QUANTITATIVE_MATHEMATICS.md`](docs/canonical/VOLUME_II_QUANTITATIVE_MATHEMATICS.md) |
| Deribit requirements | [`docs/api/DERIBIT_API_REQUIREMENTS.md`](docs/api/DERIBIT_API_REQUIREMENTS.md) |
| OV1-000G closure receipt | [`evidence/OV1-000G/OV1-000G-CLOSURE-RECEIPT.json`](evidence/OV1-000G/OV1-000G-CLOSURE-RECEIPT.json) |
| Runtime smoke receipt | [`evidence/OV1-RUNTIME/OV1-RUNTIME_VERTICAL_SLICE_EVIDENCE_RECEIPT.json`](evidence/OV1-RUNTIME/OV1-RUNTIME_VERTICAL_SLICE_EVIDENCE_RECEIPT.json) |
| Previous README (immutable reference) | [View at `687e976`](https://github.com/PoohxzycChonlasit/OV1_Adaptive_Volatility_Quant_Engine/blob/687e976574106fa066300d41dbc9298ad4ccaf62/README.md) |
