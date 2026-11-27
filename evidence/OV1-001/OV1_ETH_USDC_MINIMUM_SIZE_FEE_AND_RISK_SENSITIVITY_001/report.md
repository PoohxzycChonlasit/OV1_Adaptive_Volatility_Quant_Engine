# ETH_USDC Minimum-Size Fee and Risk Sensitivity

**Mission:** `OV1_ETH_USDC_MINIMUM_SIZE_FEE_AND_RISK_SENSITIVITY_001`  
**Classification:** bounded offline economic feasibility; every scenario value and execution is a **SYNTHETIC ESTIMATE**  
**Final decision:** **COST_BOUND_INSUFFICIENT**  
**Bounded experiment:** **CLOSED**  
**Overall paper MVP:** **NOT CLOSED**; Alpha **NOT VALIDATED**; `PAPER_ENGINE_READY` **NOT ESTABLISHED**

## Conclusion

Under the preregistered standard-fee and one-tick assumptions, a 0.1 ETH single leg and some 0.1 ETH-per-leg straddles fit the 5 USDC modeled risk limit. Other tested straddles exceed it. These are conditional cost calculations, not evidence of a current quote, executable depth, market affordability, or strategy value.

The final decision is **COST_BOUND_INSUFFICIENT** and the decision quantity is **0 ETH / 0 contracts**. Available evidence does not bound the account-effective fee, any fee minimum or rounding, the ETH daily delivery-fee rule and any standalone settlement liabilities, maximum exit impact/depth, or the matching Put instrument rules. The 0/1/2-tick exit grid is a stress sensitivity and supplies no maximum-cost bound.

## Evidence and qualification matrix

| Input | Finding | Status and limitation |
|---|---|---|
| Exact instrument | `ETH_USDC-11NOV26-2420-C`, active in the captured instrument row; expiry 2026-11-11 08:00 UTC; strike 2420 | **VERIFIED** against existing raw response, SHA-256 `6d9cefe9099f04a5ce0c52f7fc7350ac144a1e56f4e72818ce3a9b9bdcc16d94` |
| Contract multiplier and quantity | `contract_size=1 ETH/contract`; `min_trade_amount=0.1 ETH`, therefore 0.1 contracts at the captured multiplier | **VERIFIED** from the exact Call row and captured public API guidance. The local parser maps the minimum to a 0.1 ETH increment and focused tests exercise that validation; exchange lot/increment semantics beyond the reported minimum and the `lot_size` fee-counting formula remain **UNKNOWN**. |
| Premium denomination | Quote currency USDC, base currency ETH; option premium is modeled as USDC per ETH | Instrument fields and existing API guidance support the unit conversion. |
| Tick rules | 0.2 USDC/ETH through 50 inclusive; 1.0 above 50 | **VERIFIED** against the exact row and parser; all frozen asks and stress fills are checked on tick. |
| Long-option cash and loss | Pay quantity × executed premium in full; an OTM expiry yields no intrinsic proceeds | Used as the conservative synthetic cash debit and limited-loss scenario. No margin or leverage credit is assumed. |
| Trading fee | Instrument `taker_commission=0.0003`; local model uses the reported standard 3 bps underlying basis and 12.5% premium cap | Formula is **REPORTED** from existing local fee evidence/truth; the official raw Fees page remained HTTP 403 in the earlier authorized capture. This mission made no request. Account-effective fees, fee minimums, fee rounding, and exact fee-lot counting are **UNKNOWN**. |
| Maker promotion | Excluded; all entry and exit fee scenarios use taker treatment | No maker execution is assumed. The published maker promotion does not reduce modeled taker fees. |
| Expiry and delivery | Instrument says `settlement_period=day`. Existing product text reports ITM linear USDC options settle through a matching future at strike followed by USDC cash settlement; OTM options expire worthless. | Product mechanics are **REPORTED**, not verified from the blocked raw Contract Introduction Policy page. The reported 0.015% / 12.5%-of-intrinsic delivery-fee row is a sensitivity only; its applicability to ETH daily options and any additional settlement liability are **UNKNOWN**. |
| Existing account state | Latest isolated paper account: 100 USDC cash, zero open orders/positions, reserves, fees, P&L, and aggregate risk (0/5 USDC) | **REPORTED / previously independently verified** in the crash-recovery checkpoint. Its `cash-risk-reconciliation.json` hash was rechecked against that bundle manifest: `58b5e86abc8951bbd29ac9efa827d909f3c2c7845cbd4a59be0f9c6d7e6607a9`. No historical pending order was loaded. |
| Put and pair | No admissible exact-instrument Put row was present in the reused capture | **UNKNOWN**. Put and Straddle values below are hypothetical calculations using Call unit assumptions, not a qualified pair. |

## Frozen calculation method

The preregistration was frozen before calculating the grid. It sets the 100 USDC starting cash, 5 USDC aggregate-risk cap, zero existing paper risk/reserves, `K=2420`, `U0=2420`, per-leg synthetic asks of 5/20/40 USDC per ETH, expiry underlyings of 1920/2420/2920, and extra exit impact of 0/1/2 ticks.

For each minimum-size leg, `q=0.1 ETH` and contract size is `1 ETH/contract`, so `q_contracts=0.1`. At the tested prices, one effective tick is 0.2 USDC/ETH. The calculation reuses `EthUsdcInstrument`, `standard_fee_policy`, and `EthUsdcFeePolicy.fee`.

The risk calculation matches the existing ETH_USDC adapter:

```text
displayed premium debit = ask × q
adverse entry execution = 1 tick × q
entry fee = min(0.0003 × index, 0.125 × stressed execution premium) × q_contracts × contract_size
maximum loss = displayed premium debit + adverse entry execution + entry fee
separate risk reserve = 1 tick × q
aggregate risk load = existing aggregate risk + maximum loss + separate risk reserve
```

The adverse tick is modeled as a higher paid entry price. The additional one-tick reserve consumes risk budget but is not a second cash charge. Entry is at the displayed ask; a synthetic exit sells at the displayed bid (`ask − 0.2`) and then stresses 0/1/2 additional ticks below that bid. That bid/ask spread is not added a second time. Exit fees are deducted from positive exit proceeds only. Expiry delivery fees, if the reported row applies, are also deducted from intrinsic proceeds and are not modeled as a separate liability. Any other liability remains unknown.

## Minimum-size entry affordability under modeled costs

All amounts are USDC. “Maximum loss” assumes the position expires worthless and includes the entry fee. “Risk load” adds the separate one-tick reserve.

| Structure / ask per leg | Ask debit | Adverse entry cost | Standard taker fee scenario | OTM maximum loss / cash debit | Cash after entry | Separate risk reserve | Aggregate risk load | Modeled result |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| Call or Put / 5 | 0.5000 | 0.0200 | 0.0650 | 0.5850 | 99.4150 | 0.0200 | 0.6050 | Within cap |
| Call or Put / 20 | 2.0000 | 0.0200 | 0.0726 | 2.0926 | 97.9074 | 0.0200 | 2.1126 | Within cap |
| Call or Put / 40 | 4.0000 | 0.0200 | 0.0726 | 4.0926 | 95.9074 | 0.0200 | 4.1126 | Within cap |
| Straddle / 5 + 5 | 1.0000 | 0.0400 | 0.1300 | 1.1700 | 98.8300 | 0.0400 | 1.2100 | Within cap |
| Straddle / 20 + 20 | 4.0000 | 0.0400 | 0.1452 | 4.1852 | 95.8148 | 0.0400 | 4.2252 | Within cap |
| Straddle / 5 + 40 | 4.5000 | 0.0400 | 0.1376 | 4.6776 | 95.3224 | 0.0400 | 4.7176 | Within cap |
| Straddle / 20 + 40 | 6.0000 | 0.0400 | 0.1452 | 6.1852 | 93.8148 | 0.0400 | 6.2252 | Exceeds cap; quantity 0 |
| Straddle / 40 + 40 | 8.0000 | 0.0400 | 0.1452 | 8.1852 | 91.8148 | 0.0400 | 8.2252 | Exceeds cap; quantity 0 |

The full 15-case screen has 12 cases within and 3 above the risk cap under the frozen costs. All 6 single-leg cases pass the modeled screen; 6 of 9 Straddle cases pass. This does not authorize a trade because the final cost bounds and Put metadata are incomplete. The 100 USDC cash balance is not binding in these example rows; the 5 USDC risk cap is tighter.

Conditional on the reported fee scenario, the tick-grid threshold is 48.8 USDC/ETH for a single leg: modeled risk is 4.9926 USDC there and 5.0126 at the next 49.0 tick. For an equal-premium Straddle, 23.8 per leg gives 4.9852 USDC risk; 24.0 per leg gives 5.0252. These are algebraic scenario thresholds, not observed prices or pair quotes. Unknown charges may reduce them.

## Exit cost and expiry sensitivities

### Synthetic no-option-price-move exit-cost screen

The exit screen is separate from expiry payoff. It assumes the option premium itself does not change, then sells at ask minus one tick and applies additional impact below that bid. This only isolates friction arithmetic; it is not a market-path or fill claim.

| Entry ask | Extra ticks below bid | Synthetic exit price | Gross exit proceeds | Exit taker fee deducted | Net exit proceeds | Synthetic round-trip P&L |
|---:|---:|---:|---:|---:|---:|---:|
| 5 | 0 / 1 / 2 | 4.8 / 4.6 / 4.4 | 0.48 / 0.46 / 0.44 | 0.0600 / 0.0575 / 0.0550 | 0.4200 / 0.4025 / 0.3850 | −0.1650 / −0.1825 / −0.2000 |
| 20 | 0 / 1 / 2 | 19.8 / 19.6 / 19.4 | 1.98 / 1.96 / 1.94 | 0.0726 / 0.0726 / 0.0726 | 1.9074 / 1.8874 / 1.8674 | −0.1852 / −0.2052 / −0.2252 |
| 40 | 0 / 1 / 2 | 39.8 / 39.6 / 39.4 | 3.98 / 3.96 / 3.94 | 0.0726 / 0.0726 / 0.0726 | 3.9074 / 3.8874 / 3.8674 | −0.1852 / −0.2052 / −0.2252 |

Each row uses the 3 bps standard taker scenario and the 12.5% premium cap. The selected impact levels are not a bound on actual slippage or available depth; adverse execution beyond two ticks remains unbounded by this evidence.

### Expiry payoff screen

At `S_T=1920`, the Call is OTM and the Put is ITM for 50 USDC gross intrinsic proceeds. At `S_T=2420`, both legs have zero intrinsic value. At `S_T=2920`, the Call is ITM for 50 USDC and the Put is OTM. A Straddle has 50 USDC gross intrinsic proceeds at either ±500 endpoint and zero at the strike. Results vary by entry premium; the full 45-case payoff and cash reconciliation is in `calculation_results.json`.

For the ITM endpoints, the sensitivity is 0 delivery fee if the daily exemption applies, or 0.0288 USDC for the 1920 Put and 0.0438 USDC for the 2920 Call if the reported 0.015% row and cap apply. These fees are deducted from the 50 USDC intrinsic proceeds. They do not change the OTM maximum-loss calculation. Daily ETH rule applicability is unknown, and actual additional settlement liabilities are not assigned zero.

## Quantity-zero cases and limits

The final decision quantity is **0**, despite scenario rows passing, because:

1. The maximum exit impact and executable size-resolved depth are not bounded. The chosen 0/1/2-tick stress set is not a hard upper bound.
2. Account-effective charges, fee minimums, rounding, and exact fee-lot counting remain unknown.
3. ETH daily delivery-fee applicability and any standalone settlement liability remain unknown.
4. The exact paired Put metadata is absent, so the Put and same-strike Straddle have only synthetic unit assumptions.
5. Several tested minimum-size Straddles exceed the cap even under the reported standard-fee scenario; they cannot be made eligible by assuming a smaller-than-minimum quantity.

No assumptions were made about maker fills, actual order fills, current quotes, market probabilities, or positive EV. No market observations were used. S1 remains at 0/100 eligible windows.

## Verification and evidence

- **VERIFIED:** captured Call metadata and raw SHA-256; parser/tick/quantity checks; fee-cap arithmetic; cash and risk equations; no double-counted spread; expiry and fee-sensitivity arithmetic; zero-quantity fallback.
- **REPORTED:** standard published taker formula and product-level settlement description from existing local evidence. Earlier source page access was blocked; no new source attempt was made.
- **UNKNOWN:** account-effective fees, fee minimum/rounding/lot calculation, ETH daily delivery applicability, exact Put metadata, maximum market impact/depth, standalone settlement liabilities, and current market affordability.
- **TESTED:** 127 focused regressions passed. Targeted Ruff and format checks passed using the repository's `E501` exclusion; targeted mypy and compilation passed. No production runtime or fee model was changed.
- **NETWORK:** 0 HTTP requests; 0 WebSocket sessions.
- **PROTECTED DATA:** no M033/OOS or quarantined Mission013 access.

Calculation program: `tools/ov1_eth_usdc_minimum_size_fee_risk_sensitivity_001.py`. Focused regression tests: `tests/test_eth_usdc_minimum_size_fee_risk_sensitivity_001.py`. Frozen inputs, JSON results, CSV entry screen, verification receipt, and SHA-256 manifest accompany this report.

## Next product experiment

`OV1_ETH_USDC_MINIMUM_SIZE_COST_BOUND_QUALIFICATION_001` — resolve the minimum fee/rounding rule, ETH daily delivery applicability, and exact same-strike/same-expiry Put contract metadata from admissible official evidence, then define a defensible exit-cost bound before any market affordability or strategy evaluation.
