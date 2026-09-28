# OV1-000F Minimum Execution Economics

## Scope and status

OV1-000F adds a research and simulation layer that binds option execution estimates to the exact authorized 000D replay prefix and 000E physical-distribution identity. It does not submit orders, create paper or live authority, size bankroll, select strategies, or optimize hedge bands. The implementation is awaiting independent audit 001; it is not a closed gate.

The minimum path is deterministic: resolve a fresh two-sided quote, consume displayed size at ask for buys and bid for sells, calculate the visible book-walk VWAP and costs, and leave unsupported economics explicitly unknown. Mid is a comparison benchmark. Mark, last, and model value are never fill prices. Entry cashflow is computed independently from exit quotes.

## Contracts

- `ExecutionQuote`, `MarketableFill`, and `CostBreakdown` are issued by validated factories and bind to `CausalDataIdentity`, the quote record, and its raw sequence. Inspection-only views, another replay, records after the authorized prefix, stale quotes, and detached values do not confer execution authority.
- Marketable fills report requested, filled, unfilled, VWAP, touch, displayed depth consumed, and an explicit full, partial, no-fill, or insufficient-depth state. The walk never extrapolates beyond visible levels. A partial fill remains incomplete for edge estimation.
- Every cost is a finite USDC amount or an explicit unknown/uncalibrated/insufficient state with a failure code. The decomposition names trading fee, delivery fee, spread, book-walk slippage, market impact, funding, basis, non-fill, adverse selection, hedge cost, and model-risk reserve. Unknown amounts remain `None` and make the total unavailable.
- The versioned public standard fee schedule is a scenario. Each assessment carries a UTC timestamp that must match the quote cutoff. The owner-effective tier remains `ACCOUNT_FEE_TIER_UNVERIFIED`; daily USDC delivery-fee scope remains unresolved; combo fees remain unavailable. No account tier is inferred from public rules.
- The maker bucket returns no probability without qualifying evidence. Synthetic buckets are labeled synthetic. The non-fill estimate requires a fill probability and explicit opportunity cost. Adverse-selection diagnostics require post-fill drift observations and hashed source evidence for empirical calibration.
- The hedge baseline compares `NO_HEDGE`, fixed-band `PARTIAL_HEDGE`, and `FULL_TARGET_HEDGE` candidates with explicit side, quantity, delta before/after, visible execution, fee, funding, basis, tracking-error, and impact inputs. Real perp prices are observations only; no size or projected funding/basis cost is inferred. Missing matching-expiry futures remain unavailable. This is not an optimizer.
- Multi-leg costs are summed by named component while retaining each leg's fill state. Native combo evidence and atomic/simultaneous fills are not assumed. Incomplete cost inputs or entry fills yield `EXECUTION_ECONOMICS_INCOMPLETE` with the exact missing components. Scenario edge results remain explicitly scoped and promotion-ineligible.

## Preserved real-pilot demonstration

`evidence/OV1-000F/OV1-000F_REAL_PILOT_REPORT.json` runs both preserved 000D public replays through the option and hedge adapters. Each has one accepted call and one put at strike 84,500, no trade records, and a 0.01 BTC minimum. Captured displayed option size supports a simulated 0.01 BTC walk at the sampled touch; this is historical displayed liquidity, not an order or a claim of a realizable fill. Only top-level bid/ask and visible depth are used.

Both P* one-hour outputs remain insufficient. Maker calibration, adverse-selection calibration, impact, daily delivery scope, and model-risk reserve remain missing. Perpetual bid/ask is present without size; current funding and mid basis are observed but no holding-period cost is projected. No matching-expiry future or native combo book exists. Public-standard taker fees are shown only as a versioned scenario, while owner fees remain unknown. Both pilot cost stacks and executable edge remain incomplete.

## Verification boundary

Deterministic synthetic vectors cover side-aware price semantics, visible depth, partial and insufficient fills, fee math, explicit unknown costs, non-fill and adverse-selection diagnostics, multi-leg aggregation, fixed-band hedge costs, and complete/incomplete edge arithmetic. These vectors verify calculations and fail-closed rules; they do not calibrate real execution or establish profitability.

All work remains research-only. Live trading is blocked, private execution remains unimplemented, and no credentials, private calls, account changes, paper-order sends, or real orders are used by this stack.
