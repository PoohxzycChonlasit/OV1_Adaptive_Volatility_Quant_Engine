# OV1 S2 Development Hard-Cap Derivation and Blockers

**Review date:** 2026-10-08
**Disposition:** numerical formal-accrual hard cap and finite look schedule are unresolved. This report does not select or authorize a diagnostic or formal run.

## Frozen method inputs

| Input | Current value | Evidence and consequence |
|---|---|---|
| Nuisance family coverage C | 0.95 | Owner-approved nuisance policy; used only for nuisance estimation |
| Promotion alpha | 0.025 | Separate downstream promotion control; never reused for nuisance coverage |
| Family size | K = 3J + K_cost | Frozen symbolic family identity; numeric K requires numeric J and K_cost |
| Nuisance tail allocation | (1-C)/(2*K*L) | Remains symbolic because K and finite look count L are unresolved |
| Prefix count J | UNRESOLVED | No frozen eligible P* training snapshot; see bootstrap dependency report |
| Cost assertion count K_cost | UNRESOLVED | No qualifying component-specific finite B_c is frozen |
| Look schedule LOOK_VECTOR | UNRESOLVED | No finite predeclared repeated-look schedule is frozen |

## H derivation

The formal development maximum is:

H = min(N_calendar, N_storage, N_resource, N_owner)

- N_calendar: number of scheduled opportunities in the prospectively frozen calendar window. No numeric start/stop or maximum duration is frozen.
- N_storage: floor(reserved development storage / conservative bytes per finalized opportunity). No reserved development storage amount or storage allocation is frozen.
- N_resource: evidence-supported finite resource opportunity limit. It has not been established.
- N_owner: owner-approved maximum scheduled opportunity count. It has not been supplied.

Therefore H is unresolved. Current free disk, a desired launch date, or the heavy-concurrency limit cannot substitute for these inputs. OV1_MAX_HEAVY_CONCURRENCY=1 is a concurrency bound, not an opportunity count or duration.

### Storage arithmetic

The S2 profile's structural retained-byte envelope is 1,191,182,336 bytes (1,136 MiB) per opportunity:

512 MiB raw market session
+ 512 MiB normalized market output
+ 16 MiB metadata copy
+ 16 MiB official outcome raw
+ 16 MiB official outcome normalized
+ 32 MiB manifests/receipts
+ 32 MiB fixed session overhead
= 1,136 MiB.

The 16 MiB outcome-series metadata allowance is within the existing 32 MiB manifests/receipts category; it is not added as a second 16 MiB category. The cap ledger and runtime receipt carry these structural caps. The calculation is not measured usage, actual available disk, reserved development storage, or H_storage.

For a diagnostic preflight only, the package spec conservatively requires at least 1,191,182,336 free bytes on the selected output volume immediately before an attempt. That one-opportunity safety check does not calculate formal H_storage; it must not be used as a substitute for reserved development storage in the H formula.

## Cost and family-count dependencies

K_cost counts only launch-critical statistical cost assertions with a finite, positive, component-specific, evidence-backed, same-unit bound B_c frozen before formal accrual. A missing B_c means insufficient evidence; it does not mean zero cost or K_cost=0. Deterministic fee/source rules do not inflate K. Spread and visible-depth slippage are embedded in the entry walk. Public residual-impact, legging, and adverse-selection values remain descriptive stress proxies and do not become supported cost bounds by themselves.

Until eligible P* pairs produce a frozen prefix grid, J remains unresolved. Thus:

K = 3J + K_cost = UNRESOLVED

L is the number of finite predeclared looks in LOOK_VECTOR. It is unresolved until H and the look policy are frozen. No convenient L may be selected to narrow a confidence bound after seeing data.

## Separate diagnostic boundary

The bounded diagnostic pilot is a source/capture/resource canary, not formal accrual. It needs its own finite per-attempt deadlines, byte/record caps, selected-volume free-space check, cancellation path, terminalization, and evidence-completeness gates. It is not blocked merely because formal H, K, J, K_cost, or LOOK_VECTOR are unresolved. Conversely, completing the diagnostic cannot satisfy those statistical gates or authorize B/C promotion.

## Smallest formal-accrual repairs

1. Establish a complete source-authoritative P* pair snapshot and derive J under the frozen prefix method.
2. Establish admissible component-specific B_c values for every required statistical cost component, then derive K_cost.
3. Freeze supported reserved storage, calendar span, resource opportunity count, and owner maximum; derive H as their minimum.
4. Freeze a finite LOOK_VECTOR consistent with H before formal accrual.

Until then, keep H=UNRESOLVED, H_storage=UNRESOLVED, K=UNRESOLVED, K_cost=UNRESOLVED, J=UNRESOLVED, and LOOK_VECTOR=UNRESOLVED. No numerical value is inferred from structural caps or synthetic fixtures.

## Evidence references

- evidence/OV1-001/OV1-001_S2_PHASE_CAPTURE_RUNTIME_EVIDENCE_RECEIPT.json
- docs/research/OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_CONTRACT.md
- docs/research/OV1_S2_SAMPLE_ADEQUACY_CHRONOLOGICAL_SPLIT_CONTRACT.md
- docs/research/OV1_S2_EXECUTION_COST_EVIDENCE_CONTRACT.md
- docs/research/OV1_S2_NARROW_DEVELOPMENT_CAPTURE_PROFILE.md
- OV1_S2_PRE_CAPTURE_READINESS_MATRIX.md
