# Minimum Forecast Edge Hurdle Receipt

**Mission:** `OV1_G3_MINIMUM_FORECAST_EDGE_HURDLE_001`
**Prepared:** `2026-10-30T08:01:38Z`
**Branch:** `task/ov1-g3-execution-first-20261029`
**Starting HEAD:** `f98d4fef1246a1fe643bd6ce0144a96baccecbc9`
**Disposition:** `THEORETICAL_HURDLES_VERIFIED; PHYSICAL_EDGE_UNPROVEN`

## Objective and scope

Quantify the minimum physical expected gross expiry payoff required for each existing
minimum-size structure to cover the modeled entry debit, and the P-over-Q uplift implied by
that break-even threshold. This derives from the accepted 84-point, five-candidate matrix; it
does not rerun the affordability screen or alter its classifications.

The input matrix is
[`CAPITAL_CONSTRAINED_OPTIONS_SCENARIO_MATRIX.json`](../OV1_G3_CAPITAL_CONSTRAINED_OPTIONS_RESEARCH_001/CAPITAL_CONSTRAINED_OPTIONS_SCENARIO_MATRIX.json),
SHA-256 `ad3df5b218bc622afcf46b28df94ebf2365281b13ec37ddc34a817303157b7fc`.
The accepted Black-76 model is
[`ov1_g3_capital_constrained_options_research.py`](../../../tools/research/ov1_g3_capital_constrained_options_research.py),
SHA-256 `8dd8e010fae24011d091d96de7c3dad76b4409a0a9851fc00949725adc374bcf`.

## Calculation contract

- `Q gross` is the matrix's Black-76 theoretical premium debit at discount factor 1. In this
  model it equals the Q-expected gross expiry intrinsic payoff, scaled to the fixed minimum
  quantity. It is a hypothetical model value, not a market quote or observed Q distribution.
- `Entry debit` is tick-rounded model premium after the mandatory adverse tick and selected
  additional per-leg slippage ticks, plus each leg's entry fee. Base results use the 12.5%
  per-leg premium-cap fee bound because the matrix has no index input. Sensitivities also show
  the 3 bp standard-rate case using the scenario forward as a proxy, not an actual index.
- `Q net = Q gross - entry debit`.
- The zero-net `minimum P gross payoff = entry debit`. A strictly positive P net requires a
  greater P-expected gross payoff. `P-Q hurdle = entry debit - Q gross`; its percentage is
  `(entry debit - Q gross) / Q gross * 100`.
- The existing 0.50 USDC reserve is included in risk load/affordability only; it is not paid
  P&L and is not included in the P-Q hurdle. Existing affordability counts are carried over
  from the accepted receipt.

The shared risk cap remains 5 USDC (5% of hypothetical 100 USDC NAV). Quantity remains 0.01
contract per long leg; the straddle has both legs under that one budget. Fee/slippage values and
risk reserve are modeled assumptions, not observed executable costs.

## Candidate comparison

Base case: 12.5% premium-cap fee, one mandatory adverse tick per leg, zero additional slippage
ticks, and the existing shared reserve. Values are median `[minimum, maximum]` across the 84
hypothetical forward/IV/expiry points. Dollar values are USDC.

| Structure | Existing affordable points | Q gross | Entry debit | Q net | Minimum P gross for break-even | P-Q hurdle | P-Q / Q gross |
|---|---:|---:|---:|---:|---:|---:|---:|
| ATM long straddle | 25/84 | 7.4746 [1.0441, 42.5212] | 8.6062 [1.3500, 48.6000] | -1.1316 [-6.0788, -0.3059] | 8.6062 [1.3500, 48.6000] | 1.1316 [0.3059, 6.0788] | 15.14% [13.10%, 30.64%] |
| ATM long call | 43/84 | 3.7373 [0.5220, 21.2606] | 4.3031 [0.6750, 24.3000] | -0.5658 [-3.0394, -0.1530] | 4.3031 [0.6750, 24.3000] | 0.5658 [0.1530, 3.0394] | 15.14% [13.10%, 30.64%] |
| ATM long put | 43/84 | 3.7373 [0.5220, 21.2606] | 4.3031 [0.6750, 24.3000] | -0.5658 [-3.0394, -0.1530] | 4.3031 [0.6750, 24.3000] | 0.5658 [0.1530, 3.0394] | 15.14% [13.10%, 30.64%] |
| Fixed 5%-OTM long call | 84/84 | 6.779e-5 [5.176e-79, 3.7578] | 0.1125 [0.1125, 4.3312] | -0.1125 [-0.5734, -0.0766] | 0.1125 [0.1125, 4.3312] | 0.1125 [0.0766, 0.5734] | 167,940.17% [14.96%, 2.173e79%] |
| Fixed 5%-OTM long put | 84/84 | 2.507e-5 [5.091e-87, 3.1939] | 0.1125 [0.1125, 3.6562] | -0.1125 [-0.4623, -0.0648] | 0.1125 [0.1125, 3.6562] | 0.1125 [0.0648, 0.4623] | 454,182.78% [14.47%, 2.210e87%] |

The very large OTM percentages occur where modeled Q gross payoff is near zero; they are not a
probability, price move, or forecast. The absolute dollar hurdle remains small because the
modeled entry debit is small. All five structures are affordable in at least part of the
previous theoretical grid, but affordability is separate from economic promise.

## Fee and slippage sensitivity

Cells show median P-Q hurdle in USDC / median percent of Q gross across the same 84 scenarios.
Each retains the mandatory adverse tick per leg; `+0`, `+1`, and `+5` are additional adverse
ticks per leg.

| Structure | Cap fee +0 | Cap fee +1 | Cap fee +5 | 3 bp forward proxy +0 | 3 bp forward proxy +1 | 3 bp forward proxy +5 |
|---|---:|---:|---:|---:|---:|---:|
| ATM long straddle | $1.1316 / 15.14% | $1.2441 / 16.73% | $1.6941 / 24.42% | $0.6361 / 8.49% | $0.7400 / 9.93% | $1.1560 / 16.20% |
| ATM long call | $0.5658 / 15.14% | $0.6221 / 16.73% | $0.8471 / 24.42% | $0.3181 / 8.49% | $0.3700 / 9.93% | $0.5780 / 16.20% |
| ATM long put | $0.5658 / 15.14% | $0.6221 / 16.73% | $0.8471 / 24.42% | $0.3181 / 8.49% | $0.3700 / 9.93% | $0.5780 / 16.20% |
| Fixed 5%-OTM long call | $0.1125 / 167,940.17% | $0.1687 / 251,960.26% | $0.3937 / 588,040.60% | $0.1125 / 167,940.17% | $0.1687 / 251,960.26% | $0.3937 / 588,040.60% |
| Fixed 5%-OTM long put | $0.1125 / 454,182.78% | $0.1687 / 681,324.17% | $0.3937 / 1,589,889.74% | $0.1125 / 454,182.78% | $0.1687 / 681,324.17% | $0.3937 / 1,589,889.74% |

Q net P&L is negative in all 84 primary points for every candidate and in all 2,520
fee/slippage rows. This says the modeled entry frictions put the Q-expected net below zero; it
does not rule out positive P expectancy.

## Omissions and decision

Expiry settlement/delivery fees, exit premium and exit execution/fees, hedging, funding/basis,
market impact, nonfill, adverse selection, and model-uncertainty buffers are omitted. Settlement
and exit values were not invented. Therefore the shown P gross break-even and P-Q hurdles are
entry-only lower bounds; a positive net after all costs requires a larger P payoff.

**Product decision:** `ALL_CANDIDATES_ECONOMICALLY_UNPROVEN`. The 100 USDC / 5 USDC risk-limit
screen leaves the previously reported affordable scenario counts unchanged. No physical P
forecast, executable quote/depth, actual USDC NAV, or empirical expectancy was used. No
achievable physical forecast advantage or Alpha is claimed. Keep all candidates parked pending
rights-cleared empirical evidence; keep G3 `DATA_BLOCKED`, G4 `NOT AUTHORIZED`, and M04 v1
`CLOSED — ORIGIN_MISSED_DATA_BLOCKED`. G1/G2 remain CLOSED for their controlled fixtures.

No canonical strategy, risk limit, accepted runtime, M04 record, provider inbox, market data,
account/wallet, orders, or protected M033/OOS material was changed or accessed.

## Independent verification

- The independent test integrates Q lognormal terminal intrinsic payoff directly for all five
  structures at `F=50,000`, `IV=10%`, `24h`, without calling the Black-76 closed form. The
  matrix Q gross values agree within `0.000001 USDC`.
- Tests independently recompute premium, both fee formulas, entry debit, Q net, P break-even,
  P-Q dollar hurdle, percentage, and reserve/risk-load identities using Decimal arithmetic for
  all five structures and both fee cases.
- Matrix regressions verify 84 scenarios per group, all 30 candidate/fee/slippage groups, all
  2,520 sensitivity rows, preserved affordability counts, and negative Q net in every row.
- First focused attempt exposed integration quadrature error across the payoff kink and Windows
  console encoding incompatibility. The integration was split at the payoff kink, the bounded
  CLI report uses ASCII output, and the final focused run passed.

Commands:

```text
$env:PYTHONPATH='src'; python -m pytest -o "addopts=" -q tests/test_g3_minimum_forecast_edge_hurdle.py tests/test_black76.py
23 passed
python -m compileall -q tools/research/ov1_g3_minimum_forecast_edge_hurdle.py tests/test_g3_minimum_forecast_edge_hurdle.py
PASS
python tools/research/ov1_g3_minimum_forecast_edge_hurdle.py
PASS; emitted the tables above from the accepted matrix
```

## Delivery and next experiment

The existing scoped G3 authorization is recorded through `2026-11-01T00:00:00Z`; it covers
mission-owned research/evidence edits, bounded tests, exact staging, commit, and normal push to
the existing task branch. This mission makes no acquisition, merge, pull request, or deployment.
The final Git commit and verified remote SHA are reported in the completion summary.

**One next empirical experiment:** preregister a new, fixed future-origin replay of the same five
minimum-size structures using rights-cleared BTC_USDC executable asks/depth, matched forward/index,
time-valid entry/settlement fee rules, and a timestamped causal P payoff forecast; score net P
payoff against Q and the unchanged shared 5 USDC limit. Start only after written provider rights,
a separate scoped acquisition grant, and verified actual USDC NAV. Keep M04 v1 closed.
