# M00 / M01 — $100 BTC Linear USDC feasibility

## Status

- **M00 checkpoint:** VERIFIED at start of this isolated work package.
- **M01:** VERIFIED as a bounded Decimal-only scenario calculation.
- **Decision:** `MATHEMATICALLY_POSSIBLE` for a hypothetical 100 USDC NAV; `OBSERVED_MARKET_FEASIBLE=UNKNOWN`; `POSITIVE_EXPECTANCY=NOT_ASSESSED`.
- **Market observations:** none. No quote, order book, account, API, wallet, or protected OOS material was accessed.
- **Currency:** this receipt models 100 USDC. 100 USDT is not treated as 100 USDC; without independently verified USDC NAV, the USDC instrument gate is `NO_TRADE`.

## Verified checkpoint

At mission start, the managed worktree was clean on `task/ov1-g3-execution-first-20261029`, at `61461263a560afa0f9607d6dc8005759c41344f8` (the verified handoff checkpoint). The original checkout's pre-existing dirty/untracked work was preserved and not read or edited. The task branch was created from the verified handoff commit after confirming the target branch was absent. Protected M033/OOS content was not materialized, inspected, or hashed.

The existing checkpoint says G1 and G2 are closed for controlled offline fixtures, G3 executable net EV is data-blocked/not established, and G4 live trading is not authorized. Existing accepted accounting is USDT-only; this work adds a separate research calculation and changes no accepted accounting.

## Contract evidence reviewed

Current primary Deribit references reviewed on 2026-10-29:

- [Linear USDC Options](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options), updated 2026-09-15: BTC contract multiplier 1 BTC; premium and settlement in USDC; fractional contracts; minimum order 0.01 contract; price tick 5 USDC through premium 1,000 and 20 above; daily expiry at 08:00 UTC; European automatic expiry; index TWAP from 07:30–08:00 UTC. Since early April 2026, ITM options first settle into the matching future and that future immediately settles to USDC; the generated future is not charged a second delivery fee. OTM options expire worthless.
- [Fees](https://support.deribit.com/hc/en-us/articles/25944746248989-Fees), updated 2026-10-22: Standard options maker/taker rate is 3/3 bps and the option fee cap is 12.5% of premium; USDC Linear Options delivery fee is 0.015% capped at 12.5% of option value. The page separately lists BTC/ETH Daily Options as exempt and USDC Linear Options at 0.015%; this model does not apply the inverse BTC/ETH exemption to the USDC Linear product.
- [13 January 2026 fee update](https://support.deribit.com/hc/en-us/articles/32893516929437-13-January-2026): for linear USDC options, any applicable discount is applied after the premium cap. This calculation assumes Standard tier and no account-specific discount.
- [API guidance](https://support.deribit.com/hc/en-us/articles/38507223482781-API-guidance), updated 2026-09-15: `contract_size`, `min_trade_amount`, and `lot_size` are different fields. The published minimum quantity is known; the exact live quantity increment beyond it was not queried and remains unverified.
- [Contract Introduction Policy](https://support.deribit.com/hc/en-us/articles/25944688876957-Contract-Introduction-Policy): the two-stage linear settlement has been live since early April 2026. Before that rule date, the previous direct USDC cash-settlement process applied. The economic intrinsic-value result is unchanged by the operational event sequence.

The trading-fee equation used by the model is **derived** from the published standard rate, the fee page's underlying-price fee basis, and the option premium cap:

```text
entry_fee = quantity_BTC * min(0.0003 * BTC_USDC_index, 0.125 * option_premium_USDC_per_BTC)
```

The delivery-fee equation is likewise **derived** from the published rate and cap:

```text
ITM_delivery_fee = quantity_BTC * min(0.00015 * expiry_index, 0.125 * intrinsic_value_USDC_per_BTC)
```

No settlement delivery fee is charged on the OTM zero-payoff path used for the long option's worst-case-loss calculation. The exact symbolic delivery formula is not printed in the fee table; the receipt labels it as derived rather than directly quoted.

## Calculation contract

Inputs are Decimal values only. BTC quantity is 0.01 contract × 1 BTC/contract. At the feasible price levels, the applicable option tick is 5 USDC/BTC. The model applies the mandatory one-tick adverse-entry penalty and then adds 0, 1, or 5 extra ticks. With no observed index price, the 12.5% premium fee cap is used as a conservative upper bound, not an estimate of the actual account fee.

The five-USDC risk limit is 5% of the hypothetical 100 USDC NAV. A 0.50 USDC reserve is an illustrative sensitivity (10% of the risk limit), not an owner policy or calibrated cost. Risk load is paid worst-case loss plus reserve. Available-cash feasibility separately requires debit plus reserve to fit within NAV.

| Illustrative reserve | Extra slippage after required 1 tick | Max hypothetical best ask | Stressed execution price | Premium debit | Fee upper bound | Paid worst-case loss | Risk load | Cash after debit |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0.50 USDC | 0 ticks | 395 USDC/BTC | 400 USDC/BTC | 4.00 USDC | 0.50 USDC | 4.50 USDC | 5.00 USDC | 95.50 USDC |
| 0.50 USDC | 1 tick | 390 USDC/BTC | 400 USDC/BTC | 4.00 USDC | 0.50 USDC | 4.50 USDC | 5.00 USDC | 95.50 USDC |
| 0.50 USDC | 5 ticks | 370 USDC/BTC | 400 USDC/BTC | 4.00 USDC | 0.50 USDC | 4.50 USDC | 5.00 USDC | 95.50 USDC |
| 0 USDC | 0 ticks | 435 USDC/BTC | 440 USDC/BTC | 4.40 USDC | 0.55 USDC | 4.95 USDC | 4.95 USDC | 95.05 USDC |
| 0 USDC | 1 tick | 430 USDC/BTC | 440 USDC/BTC | 4.40 USDC | 0.55 USDC | 4.95 USDC | 4.95 USDC | 95.05 USDC |
| 0 USDC | 5 ticks | 410 USDC/BTC | 440 USDC/BTC | 4.40 USDC | 0.55 USDC | 4.95 USDC | 4.95 USDC | 95.05 USDC |

These ask values are conditional mathematical thresholds, not observed quotes, fair-value estimates, or recommendations. At the 0.50 reserve threshold, the hypothetical execution remains at 400 USDC/BTC for every slippage case because the allowed ask declines by each added tick. At the no-reserve threshold, tick flooring leaves 0.05 USDC of the risk limit unused.

## Verification

- `python -m pytest -q tests/test_g3_100_account_feasibility.py` — **12 passed** after correcting an erroneous expected value in the delivery-fee test vector; no model defect was reproduced. Coverage includes the USDT/USDC no-conversion output.
- `python -m compileall -q tools/research/ov1_g3_100_account_feasibility.py tests/test_g3_100_account_feasibility.py` — **passed**.
- `python tools/research/ov1_g3_100_account_feasibility.py --output evidence/OV1-001/OV1_G3_100_ACCOUNT_FEASIBILITY_001/100_ACCOUNT_FEASIBILITY_RESULT.json` — **passed**; JSON output is preserved alongside this receipt.
- `ruff check ...` — **not run successfully** because `ruff` is not installed/available in this worktree environment. No dependency was installed for this bounded experiment.

## Artifacts and limits

- Model: `tools/research/ov1_g3_100_account_feasibility.py`
- Regression tests: `tests/test_g3_100_account_feasibility.py`
- Machine-readable result: `100_ACCOUNT_FEASIBILITY_RESULT.json`
- Observed executable feasibility and expectancy remain unknown until a rights-admitted, separately authorized data observation exists. No Deribit USDC change was made to the accepted USDT accounting path.
