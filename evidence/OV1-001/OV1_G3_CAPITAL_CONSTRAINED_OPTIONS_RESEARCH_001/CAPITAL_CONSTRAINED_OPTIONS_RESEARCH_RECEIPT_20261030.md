# G3 Capital-Constrained Options Research

**Mission:** `OV1_G3_CAPITAL_CONSTRAINED_OPTIONS_RESEARCH_001`
**Prepared:** `2026-10-30T01:17:10Z`
**Repository:** `PoohxzycChonlasit/OV1_Adaptive_Volatility_Quant_Engine`
**Branch:** `task/ov1-g3-execution-first-20261029`
**Verified starting local and remote HEAD:** `5babc871e4773a04511d583835f0a99be31eafb5`
**Research status:** theoretical affordability screen verified; market feasibility and expectancy not established.

## Objective and scope

Determine whether the documented minimum BTC Linear USDC option structures can fit a hypothetical
100 USDC bankroll under its existing 5% risk limit, before more runtime work. This is additive
research. The accepted M01 single-leg model and Decimal two-leg risk model were left unchanged;
M04 v1 remains `CLOSED — ORIGIN_MISSED_DATA_BLOCKED`.

The new model prices only predeclared hypothetical scenarios. It does not use market quotes, a
provider API, actual account NAV, execution records, or protected research data. It does not
change trading runtime, create an order path, or grant paper/live authority. Provider inboxes were
not polled and no provider response is asserted.

## Verified assumptions and sources

| Assumption | Value used | Evidence and scope |
|---|---:|---|
| Hypothetical NAV | 100 USDC | Scenario only; actual USDC NAV remains unknown and was not accessed. |
| Current-NAV risk fraction / budget | 5% / 5.00 USDC total | Existing M01/M04 risk invariant; one shared budget applies to the entire structure. |
| Minimum quantity | 0.01 contract per leg | Deribit BTC Linear USDC minimum; not rounded upward. |
| Contract multiplier | 1 BTC per contract | Published BTC Linear USDC specification; 0.01 contract represents 0.01 BTC. |
| Premium and settlement currency | USDC | Product specification. No USDT conversion or compatibility inference. |
| Option price tick | 5 USDC/BTC through 1,000; 20 above 1,000 | Published tick bands; theoretical prices round upward, then each leg receives one mandatory adverse tick plus 0, 1, or 5 additional ticks. At 1,000, the next admissible upward price is 1,020. |
| ATM strike | `K = F` | Predeclared theoretical ATM scenario. |
| OTM comparison | Call `K = 1.05F`; put `K = 0.95F` | Fixed 5% moneyness; hypothetical strikes, not verified listed instruments. |
| Forward scenarios | 50,000; 80,000; 100,000; 120,000 USDC/BTC | Hypothetical inputs, not market observations. |
| IV scenarios | 5%, 8%, 10%, 20%, 30%, 40%, 60% annualized | Predeclared hypothetical inputs. |
| Expiry scenarios | 24, 32, 48 hours | `T = hours / (24 * 365)` years; discount factor 1.0. |
| Reserve | 0.50 USDC once per structure | Illustrative sensitivity, not calibrated cost or owner policy. |
| Standard option entry fee | 3 bps on the published underlying-value basis; capped at 12.5% of each leg's option premium | Current published Standard schedule. With no index input, the primary cost test uses the full 12.5% cap as a conservative upper bound. A separate sensitivity applies 3 bps to the hypothetical forward as an explicitly labeled proxy, not an actual index fee. |
| Combo fee reduction | None | Both legs are buys; Deribit says same-direction straddles do not receive the buy/sell combo discount. |
| Entry slippage | One mandatory tick per leg, plus 0/1/5 additional ticks per leg | Fixed scenario stresses; not observed spread or fill data. |
| Position constraints | Long only; no leverage or borrowing | Each leg fixed at 0.01 contract. No short position is modeled. |

Deribit’s [BTC Linear USDC Options specification](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options)
publishes the forward-based formula, BTC contract multiplier, minimum order size, and tick bands.
The theoretical option model uses `d1=(ln(F/K)+0.5*sigma^2*T)/(sigma*sqrt(T))`,
`d2=d1-sigma*sqrt(T)`, `C=F*N(d1)-K*N(d2)`, and `P=K*N(-d2)-F*N(-d1)`.
The [Deribit Fees page](https://support.deribit.com/hc/en-us/articles/25944746248989-Fees)
publishes Standard option maker/taker fees of 3 bps, the 12.5% premium cap, and the absence of a
combo discount for same-direction option legs. These official documentation pages were checked
on 2026-10-30; no market-data endpoint was queried.

Money, quantity, fee, premium, reserve, break-even, cash, and risk calculations after option
valuation use `Decimal`. The option benchmark and Q-distribution calculations use SciPy's stable
normal-tail implementation; a separate terminal-payoff numerical quadrature validates price
examples without reusing `d1/d2` or a CDF option-pricing formula.

The screen includes entry trading fees only. Expiry delivery fees and exit costs are excluded;
gross intrinsic break-evens are labeled accordingly. The repository Deribit truth pack records an
unresolved daily USDC Linear delivery-fee applicability contradiction, so this screen does not
invent a daily settlement-fee choice.

## Results

The machine-readable artifact contains **84 forward/IV/expiry points**, five candidate structures
per point, **2,520** fee/slippage sensitivity rows, and **360** maximum-affordable-IV thresholds:
[`CAPITAL_CONSTRAINED_OPTIONS_SCENARIO_MATRIX.json`](CAPITAL_CONSTRAINED_OPTIONS_SCENARIO_MATRIX.json).

The primary classification below uses the 12.5% per-leg cap, one mandatory adverse tick per leg,
zero extra ticks, and the one-time 0.50 USDC reserve. “Feasible” means only that the hypothetical
theoretical-cost scenario fits 5 USDC; it does not mean a quote existed or could be filled.

| Candidate | Primary theoretical cost-pass scenarios |
|---|---:|
| ATM long call | 43 / 84 |
| ATM long put | 43 / 84 |
| ATM long straddle | 25 / 84 |
| Fixed 5%-OTM long call | 84 / 84 |
| Fixed 5%-OTM long put | 84 / 84 |

With the cap-only fee case, total passes across the three extra-slippage settings (0, 1, 5
additional ticks per leg) are 69/252 for the ATM straddle, 128/252 for each ATM single, 251/252
for the OTM call, and 252/252 for the OTM put. At the 5-extra-tick stress, the ATM straddle passes
21/84 points, each ATM single 42/84, the OTM call 83/84, and the OTM put 84/84. These are counts
over the declared model grid, not sampled-market hit rates.

### ATM straddle maximum affordable IV

The threshold uses the same cap-only fee upper bound, one adverse tick per leg, no extra ticks,
and the shared 0.50 USDC reserve. Tick rounding makes this a discrete scenario boundary.

| Forward (USDC/BTC) | 24 h | 32 h | 48 h |
|---:|---:|---:|---:|
| 50,000 | 18.6768% | 16.1746% | 13.2065% |
| 80,000 | 11.6730% | 10.1091% | 8.2540% |
| 100,000 | 9.3384% | 8.0873% | 6.6032% |
| 120,000 | 7.7820% | 6.7394% | 5.5027% |

Thresholds for all five structures, both fee sensitivities, and all three extra-slippage settings
are in the JSON artifact.

### Representative cost checks

- At `F=50,000`, `IV=10%`, `24h`, the ATM straddle has 2.08816 USDC continuous theoretical
  premium debit at 0.01 BTC per leg. Rounding each leg up and applying one adverse tick gives
  2.20 USDC premium debit, 0.27500 USDC cap-only entry fees, 2.47500 USDC maximum paid loss,
  and a 2.97500 USDC risk load including the reserve. Gross intrinsic break-evens are 49,752.50
  and 50,247.50 USDC/BTC. This scenario fits the symbolic 5 USDC cap.
- At `F=120,000`, `IV=60%`, `48h`, the ATM straddle risk load is 49.10 USDC and fails the cap.
  The fixed 5%-OTM call risk load is 4.83125 USDC, but its modeled Q probability of finishing
  beyond entry break-even is 11.55%. At the lower-IV end, that same OTM call's modeled Q
  break-even probability can be effectively zero. These probabilities come from the hypothetical
  Black-76 distribution; they are not physical probabilities or empirical returns.

The 5%-OTM candidates can look inexpensive because most of their modeled value is contingent on
a large terminal move. Cost affordability alone does not make them a better strategy. The single
ATM call and put are priced symmetrically at `F=K` under the stated model; actual skew, bid/ask,
depth, and listing availability are unknown.

## Product decision

- **Candidate screen classification:** each structure is `CONDITIONALLY_FEASIBLE` in the
  theoretical grid because at least one declared scenario fits the conservative symbolic cost
  gate. No structure is established as observed-market feasible.
- **Observed market feasibility:** `UNKNOWN_NOT_ASSESSED`; no quotes, depth, liquidity, execution,
  or actual current USDC NAV were obtained.
- **Positive expectancy / Alpha:** `NOT_ASSESSED` / `NOT_ESTABLISHED`; no admitted P/Q market
  evidence was used.
- **Primary recommendation:** `PARK_BOTH_PENDING_MARKET_EVIDENCE`. Do not change canonical
  strategy or runtime based on this theoretical screen.
- **Bankroll conclusion:** the hypothetical 100 USDC account can fit a minimum 0.01-by-0.01 ATM
  straddle only in the subset of declared price/IV/expiry scenarios below the applicable threshold.
  It does not fit the whole grid. This is symbolic affordability, not observed market feasibility
  or confirmation of an actual USDC account.

G1/G2 remain CLOSED for their controlled offline fixtures. G3 remains `DATA_BLOCKED`; G4 remains
`NOT AUTHORIZED`. M04 v1 remains closed with its fixed origin and missed-origin disposition.

## Verification

- Focused command:
  `PYTHONPATH=src python -m pytest -o "addopts=" -q tests/test_g3_capital_constrained_options_research.py tests/test_g3_100_account_feasibility.py tests/test_g3_two_leg_straddle_feasibility.py tests/test_black76.py`
  — **66 passed** in 7.43 seconds. Captured output is preserved in
  [`FOCUSED_TEST_OUTPUT_20261030.txt`](FOCUSED_TEST_OUTPUT_20261030.txt).
- `python -m compileall -q tools/research/ov1_g3_capital_constrained_options_research.py tests/test_g3_capital_constrained_options_research.py`
  — passed.
- `python tools/research/ov1_g3_capital_constrained_options_research.py --output evidence/OV1-001/OV1_G3_CAPITAL_CONSTRAINED_OPTIONS_RESEARCH_001/CAPITAL_CONSTRAINED_OPTIONS_SCENARIO_MATRIX.json`
  — passed; JSON parsing with `python -m json.tool` passed.
- `python tools/ai_harness/preflight.py` — `PRE-FLIGHT PASS`; live trading remains blocked and
  no configuration values were emitted.
- `python tools/ai_harness/manifest.py verify` — `PASS`; 576 tracked entries, no mismatches or
  unstaged/untracked scope files. `git diff --cached --check` — passed after removing trailing
  whitespace from the receipt.
- The first targeted run exposed an off-grid adverse tick at the 1,000 USDC/BTC band boundary;
  the ladder was corrected and regression-tested. A combined run initially required `PYTHONPATH=src`
  so the existing `ov1` Black-76 tests could import the source package; the final focused run
  passed with that environment setting.
- No broad historical audits or repository-wide Ruff repair were run.

## Safety and remaining dependency

No market data or metadata was acquired; no account, wallet, order, capital, trading runtime, or
protected M033/OOS material was accessed. M04 v1 was not modified. The prior provider-response
status was `PROVIDER_RESPONSE_PENDING` at its last verified check on 2026-10-29 23:35:14Z; this
mission did not poll for a response. Provider rights and separate acquisition authorization
remain required before any real-market experiment.

**Next product experiment:** preregister one new, separate future UTC-cutoff executable-cost
screen comparing these same five minimum-size structures using authorized displayed asks/depth,
matching forwards, time-valid fees, and the same shared risk limit. Start only after written data
rights, a separate narrowly scoped acquisition grant, and verified actual USDC NAV are in place.
Use a new fixed origin and keep M04 v1 closed.
