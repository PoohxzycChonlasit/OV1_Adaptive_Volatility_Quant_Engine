# OV1-000F Minimum Execution Economics

## Scope and status

OV1-000F is a research and simulation layer for option execution economics bound to the exact authorized 000D replay prefix and 000E physical-distribution identity. It does not submit orders, create paper or live authority, size bankroll, select strategies, or optimize hedge bands. R2 seals component role and applicability authority after the independent Audit 002 finding. Implementation verification is recorded separately from the pending final independent audit; this is not a closed gate.

Exact status: `OV1-000F_R2_REPAIR_COMPLETE_AWAITING_FINAL_CLOSURE_AUDIT`. Next task: `OV1-000F-INDEPENDENT-AUDIT-003-CLOSURE`. Do not start 000G before independent closure.

## Quote and fill authority

- Quotes are minted from validated replay views or explicitly synthetic scenarios. Replay authority snapshots recursively detach primitive quote metadata, bid/ask levels, and causal identity. Consumers validate the mint and read the detached snapshot; book walking does not use raw mutable quote internals.
- Fills bind the quote snapshot digest and causal identity, instrument, side, requested/filled/unfilled quantities, touch, VWAP, consumed levels, execution mode, cutoff, source kind, and fill state. A fill is a displayed-book simulation, never a venue execution.
- Buys walk asks and sells walk bids. The walk consumes displayed size only and reports full, partial, no-fill, or insufficient-depth outcomes. A partial fill remains incomplete for edge estimation.

## Fees, calibration, and cost accounting

- Public standard fee scenarios can be minted only from the canonical repository Deribit truth pack. The fee assessment binds to the exact fill, including price/VWAP, quantity, side, instrument, role, index context, timestamp, and schedule identity/version.
- The current canonical fee facts do not establish an exact effective interval. Their formula amount remains available for scenario inspection; the applied fee cost is typed unknown with `FEE_SCHEDULE_EFFECTIVITY_UNVERIFIED`. Owner-effective tier remains unknown, daily USDC delivery-fee scope is unresolved, and combo fees remain unavailable.
- Hash-shaped strings are metadata, not evidence authority. The current evidence contains no qualifying maker outcomes or adverse-selection lineage, so real calibration stays insufficient. Synthetic observations may produce synthetic statistics only.
- Probability inputs must be finite and in `[0, 1]`. Non-fill cost is `(1 - p_fill) * opportunity_loss`; missing calibration or opportunity loss remains unknown.
- Executable edge uses actual executed-cashflow accounting: entry cashflow is derived from the bound visible-depth VWAP. Spread and book-walk slippage remain explicit decomposition diagnostics with policy-derived role `EMBEDDED_IN_EXECUTION_CASHFLOW`; edge does not subtract them again. Fees, funding, basis, non-fill, adverse selection, hedge transaction costs, impact, and reserves are additive under the canonical policy.
- `OV1_EXECUTION_COST_POLICY_V1` binds the closed component kind, `ACTUAL_EXECUTED_CASHFLOW` basis, `MARKETABLE_VISIBLE_DEPTH` mode, typed hedge-action context, exact fill digests and fill states, canonical roles, applicability states, and rule identifiers. Assembly derives and stamps policy; caller role mismatches and unsupported `NOT_APPLICABLE` claims reject. Totals, multi-leg aggregation, and edge estimation revalidate the policy stamp.
- Current applicability matrix: trading fee—required/additive; delivery fee—required/additive; spread—embedded; slippage—embedded; impact—required/additive; adverse selection—required/additive; model-risk reserve—required/additive. Funding is required/additive for a perpetual hedge, proven not applicable for a future-only hedge or no hedge action, and unknown when a hedge action has no typed instrument. Basis and hedge transaction cost are proven not applicable with no hedge action and required/additive with any hedge action. Non-fill is proven not applicable only when every exact bound marketable fill is full; without fill context or with any partial/no fill it is unknown and incomplete. No hedge action does not prove zero residual hedge risk.
- Numeric zero remains an applicable scenario amount unless the canonical policy proves structural non-applicability. Missing fee scope, impact calibration, adverse-selection calibration, and model-risk reserve remain unknown. Synthetic inputs never prove applicability or promote evidence.
- `MARKETABLE_VISIBLE_DEPTH` is the only issued cost-breakdown execution mode; maker fill estimation and multi-leg aggregation remain separate APIs. Synthetic quote derivations remain synthetic; replay book derivations are labeled `REPLAY_OBSERVED_SIMULATION`, not actual fills. Unsupported execution modes reject.
- Multi-leg aggregation retains each leg's fill and cost state, adds each bound component once, and records the merged canonical policy without implying atomic execution. Edge estimation verifies aggregate applicability against the bound legs and rejects any weakened hedge context. Missing required costs keep the result at `EXECUTION_ECONOMICS_INCOMPLETE`; complete explicit/synthetic vectors return `SCENARIO_EDGE_ESTIMATE`, while replay-derived eligible vectors may return `EXECUTABLE_EDGE_ESTIMATE`.

## Hedge baseline

The hedge baseline compares `NO_HEDGE`, fixed-band `PARTIAL_HEDGE`, and `FULL_TARGET_HEDGE` candidates with explicit side, quantity, delta before/after, visible execution, fee, funding, basis, tracking-error, and impact inputs. For hedge candidates, spread and visible slippage are measured against the mid benchmark and included once in the incremental execution cost; the VWAP proceeds themselves are not added as a second cost. Real perp prices are observations only; no size or projected funding/basis cost is inferred. Missing matching-expiry futures remain unavailable. This is not an optimizer.

## Preserved real-pilot result

`evidence/OV1-000F/OV1-000F_REAL_PILOT_REPORT.json` runs both preserved 000D public replays through the option and hedge adapters. Each has one accepted call and one put at strike 84,500, no trade records, and a 0.01 BTC minimum. Captured displayed option size supports a simulated 0.01 BTC walk at the sampled touch; this is historical displayed liquidity, not an order or a claim of a realizable fill. Both one-hour P* outputs remain insufficient. Maker calibration, adverse selection, impact, daily delivery scope, and model-risk reserve remain missing. Perpetual bid/ask is present without size; current funding and mid basis are observed but no holding-period cost is projected. No matching-expiry future or native combo book exists. Both pilot cost stacks and executable edge remain `EXECUTION_ECONOMICS_INCOMPLETE`.

## Verification boundary and safety

Deterministic synthetic and adversarial regressions cover book and identity mutation, fill/fee/cost cross-binding, canonical fee truth, calibration authority, probability bounds, component-kind closure, role mismatch, `NOT_APPLICABLE` forgery, zero-versus-unknown behavior, policy copy/forgery, aggregate applicability, synthetic provenance, closed execution modes, hedge and multi-leg arithmetic, causal replay gates, and complete/incomplete/scenario edge decisions. These vectors verify calculations and fail-closed rules; they do not calibrate real execution or establish profitability.

All work remains research-only. Live trading is blocked, private execution is unimplemented, and no credentials, private calls, account changes, paper-order sends, or real orders are used by this stack.
