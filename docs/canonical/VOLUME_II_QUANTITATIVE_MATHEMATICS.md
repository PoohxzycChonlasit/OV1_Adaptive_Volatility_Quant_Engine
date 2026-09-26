# OV1 Volume II — Quantitative Mathematics & Model Specification
## Mathematical Contracts, Algorithms, Numerical Methods, Risk Sizing, and Verification for the Adaptive Volatility Quant Engine

**Document status:** Canonical Quant Specification v1.0  
**Companion document:** `OV1_Adaptive_Volatility_Quant_Engine_Canonical_Thesis_v1.md`  
**Project:** OV1 — Adaptive Cross-Market Volatility Quant Engine  
**Initial venue:** Deribit  
**Initial underlying:** BTC  
**Initial horizon:** Intraday to ~7 days  
**Deployment model:** Personal, owner-operated, production-quality quantitative system  
**Live authority:** Disabled until research, replay, paper, runtime, and owner-promotion gates pass  
**Purpose of this volume:** Define the mathematics, algorithms, numerical assumptions, interfaces, and verification requirements that convert the economic thesis into implementable quant code.

---

# 0. Purpose

Volume I explains **what the system is and why it should exist**.

This Volume II explains:

> **What the system calculates, how it calculates it, what numerical assumptions are permitted, what outputs each model must produce, how uncertainty is represented, how models are compared, and how quant code is verified.**

This document is intentionally stricter than a strategy notebook. It is meant to prevent multiple AI systems or developers from filling mathematical gaps differently.

The governing principle is:

```text
No mathematical quantity may enter live risk
unless its definition, estimator, units,
time alignment, uncertainty, and verification
are explicitly specified.
```

---

# 1. Scope

## 1.1 In scope

This specification covers:

- European option pricing benchmarks;
- implied-volatility inversion;
- first- and higher-order Greeks;
- option P&L decomposition;
- realized-volatility estimators;
- volatility forecasting;
- jump and tail estimation;
- physical return distributions `P`;
- risk-neutral distributions `Q`;
- volatility-surface construction;
- static-arbitrage diagnostics;
- expected payoff and executable-edge mathematics;
- Monte Carlo and scenario engines;
- transaction-cost models;
- fill-probability models;
- delta-hedge optimization;
- strategy/structure optimization;
- bankroll sizing;
- Kelly-style growth optimization;
- robust/uncertainty-aware sizing;
- drawdown and risk of ruin;
- portfolio risk and Greek aggregation;
- CVaR/stress constraints;
- statistical validation;
- backtest-overfitting controls;
- numerical tolerances;
- model diagnostics;
- quant-module interfaces;
- mathematical unit tests and invariants.

## 1.2 Out of scope

This volume does **not** define:

- exchange API transport implementation;
- secrets management;
- graphical UI;
- deployment infrastructure;
- full order-state persistence implementation;
- exchange authentication;
- legal/tax advice;
- owner authorization flows;
- exact final production risk percentages;
- promised return targets.

Those belong to other project volumes and evidence-driven later phases.

---

# 2. Core Mathematical Philosophy

The system is not built around one model.

It is built around a **hierarchy of models and falsifiable comparisons**:

```text
simple baseline
    ↓
verified improvement
    ↓
more complex model
```

A complex model is accepted only if it demonstrates incremental out-of-sample economic value after costs.

The system must distinguish:

```text
prediction accuracy
pricing accuracy
economic edge
executable edge
portfolio utility
```

A forecast can be statistically accurate but economically useless.

A model can produce positive theoretical EV but negative executable EV.

A strategy can have positive average return but unacceptable ruin probability.

All three cases must be explicitly detectable.

---

# 3. Notation and Units

Unless otherwise noted:

| Symbol | Meaning |
|---|---|
| \(S_t\) | spot/index price at time \(t\) |
| \(F_{t,T}\) | forward/futures-equivalent price for expiry \(T\) |
| \(K\) | strike |
| \(T\) | option expiry timestamp |
| \(\tau=T-t\) | time to expiry in years |
| \(r\) | continuously compounded discount rate |
| \(q\) | convenience yield/dividend/carry term if applicable |
| \(\sigma\) | volatility |
| \(C\) | call price |
| \(P\) | put price |
| \(V\) | generic option value |
| \(\Phi(\cdot)\) | standard normal CDF |
| \(\phi(\cdot)\) | standard normal PDF |
| \(\Delta\) | delta |
| \(\Gamma\) | gamma |
| \(\Theta\) | theta |
| \(\nu\) | vega |
| \(\rho\) | rho |
| \(R_t\) | return |
| \(RV\) | realized variance/volatility estimator |
| \(Q\) | risk-neutral measure/distribution |
| \(P^\star\) | physical predictive distribution; use \(P^\star\) where ambiguity with put price exists |
| \(W_t\) | wealth/equity |
| \(H_t\) | high-water mark |
| \(DD_t\) | drawdown |
| \(f\) | fraction of risk capital allocated |
| \(\alpha\) | confidence/tail probability parameter |
| \(\lambda\) | risk-aversion/penalty coefficient |

## 3.1 Time units

All continuous-time pricing models use **years**.

The conversion function must be explicit:

\[
\tau = \frac{\text{seconds to expiry}}{\text{seconds per model year}}
\]

For crypto research, the default model year should be documented and fixed per experiment, for example:

```text
365-day annualization for 24/7 crypto
```

No code may mix 252-trading-day annualization with 365-day crypto annualization silently.

---

# 4. Price and Return Definitions

## 4.1 Log return

Primary return definition:

\[
r_{t,\Delta}=\ln\left(\frac{S_t}{S_{t-\Delta}}\right)
\]

## 4.2 Simple return

\[
R_{t,\Delta}=\frac{S_t}{S_{t-\Delta}}-1
\]

Log returns are preferred for volatility estimation and aggregation.

Simple returns may be used for portfolio/equity accounting where appropriate.

## 4.3 Data-quality requirement

A return is invalid when:

- either endpoint is missing;
- timestamp ordering is invalid;
- a price is non-positive;
- the observation is stale beyond the model contract;
- the data point is known to come from a venue/system incident not included in the model.

---

# 5. European Option Benchmark Pricing

For the initial BTC options system, the quant layer should support both spot-style Black-Scholes and forward-style Black-76 benchmarks.

The production market price remains the executable market quote.

The analytical model is a **benchmark**, not market truth.

---

# 6. Black-76 Benchmark

For options on a forward/futures-equivalent price:

\[
d_1=
\frac{\ln(F/K)+\frac{1}{2}\sigma^2\tau}
{\sigma\sqrt{\tau}}
\]

\[
d_2=d_1-\sigma\sqrt{\tau}
\]

Call:

\[
C=e^{-r\tau}
\left[
F\Phi(d_1)-K\Phi(d_2)
\right]
\]

Put:

\[
P=e^{-r\tau}
\left[
K\Phi(-d_2)-F\Phi(-d_1)
\right]
\]

## 6.1 Put-call parity

\[
C-P=e^{-r\tau}(F-K)
\]

This is a required mathematical invariant for model-generated prices within numerical tolerance.

## 6.2 Use cases

Black-76 may be used for:

- implied-volatility inversion;
- Greeks baseline;
- quote sanity checking;
- numerical test vectors;
- surface normalization;
- cross-checking exchange-supplied Greeks.

It must not be assumed that Black-76 perfectly prices crypto options.

---

# 7. Black-Scholes Spot Benchmark

If required for cross-market or spot-referenced implementations:

\[
d_1=
\frac{
\ln(S/K)
+
(r-q+\frac12\sigma^2)\tau
}{
\sigma\sqrt{\tau}
}
\]

\[
d_2=d_1-\sigma\sqrt{\tau}
\]

Call:

\[
C=
Se^{-q\tau}\Phi(d_1)
-
Ke^{-r\tau}\Phi(d_2)
\]

Put:

\[
P=
Ke^{-r\tau}\Phi(-d_2)
-
Se^{-q\tau}\Phi(-d_1)
\]

---

# 8. Implied Volatility Solver

The implied volatility \(\sigma_{\text{IV}}\) solves:

\[
V_{\text{model}}(\sigma_{\text{IV}})
=
V_{\text{market}}
\]

This is a numerical root-finding problem.

## 8.1 Required solver hierarchy

Preferred sequence:

```text
1. Validate price bounds
2. Generate robust initial bracket
3. Attempt Newton-Raphson only when vega is healthy
4. Fall back to Brent/bisection
5. Reject if no valid root
```

## 8.2 Newton-Raphson update

\[
\sigma_{n+1}
=
\sigma_n
-
\frac{
V(\sigma_n)-V_{\text{market}}
}{
\nu(\sigma_n)
}
\]

where \(\nu\) is vega.

## 8.3 Mandatory bounds

The solver must reject prices outside no-arbitrage bounds.

For Black-76 call:

\[
e^{-r\tau}\max(F-K,0)
\le C
\le e^{-r\tau}F
\]

For Black-76 put:

\[
e^{-r\tau}\max(K-F,0)
\le P
\le e^{-r\tau}K
\]

## 8.4 Required failure codes

```text
INVALID_PRICE_BOUND
VEGA_TOO_SMALL
NO_BRACKET
NON_CONVERGENCE
TAU_TOO_SMALL
INVALID_FORWARD
INVALID_STRIKE
NUMERIC_OVERFLOW
```

## 8.5 Verification

For valid test cases:

```text
price → implied_vol → repriced_price
```

must reproduce the original model price within configured tolerance.

---

# 9. First-Order Greeks

For Black-76:

## 9.1 Call delta with respect to forward

\[
\Delta_F^{call}
=
e^{-r\tau}\Phi(d_1)
\]

Put:

\[
\Delta_F^{put}
=
-e^{-r\tau}\Phi(-d_1)
\]

When the system reports delta with respect to spot/index/perpetual, the transformation must be explicit.

## 9.2 Gamma

\[
\Gamma_F
=
e^{-r\tau}
\frac{
\phi(d_1)
}{
F\sigma\sqrt{\tau}
}
\]

## 9.3 Vega

\[
\nu
=
e^{-r\tau}
F\phi(d_1)\sqrt{\tau}
\]

The codebase must define vega units explicitly.

Recommended internal unit:

```text
price change for a 1.00 absolute volatility change
```

UI may display per 1 vol point by dividing by 100.

## 9.4 Theta

Theta must be derived consistently with the selected benchmark and time convention.

Do not mix “per year,” “per day,” and “per second” theta silently.

Internal representation should preferably be:

```text
price change per second of time decay
```

or:

```text
price change per model-year
```

with explicit conversion.

---

# 10. Higher-Order Greeks

Short-dated options can change exposure rapidly.

The risk engine should support at least diagnostic estimates of:

\[
Vanna
=
\frac{\partial^2 V}
{\partial S \partial \sigma}
\]

\[
Volga
=
\frac{\partial^2V}{\partial \sigma^2}
\]

\[
Charm
=
\frac{\partial\Delta}{\partial t}
\]

\[
Speed
=
\frac{\partial\Gamma}{\partial S}
\]

Optional future diagnostics:

```text
Color
Ultima
Zomma
```

These should not automatically become trading signals.

Their initial role is risk decomposition and short-DTE stress analysis.

---

# 11. Finite-Difference Greek Verification

Analytical Greeks must be cross-checked against finite differences.

For delta:

\[
\Delta
\approx
\frac{
V(S+h)-V(S-h)
}{
2h
}
\]

Gamma:

\[
\Gamma
\approx
\frac{
V(S+h)-2V(S)+V(S-h)
}{
h^2
}
\]

Vega:

\[
\nu
\approx
\frac{
V(\sigma+h_\sigma)-V(\sigma-h_\sigma)
}{
2h_\sigma
}
\]

Tolerances must scale with option moneyness, DTE, and price magnitude.

---

# 12. Option P&L Decomposition

The local second-order approximation is:

\[
dV
\approx
\Delta\,dS
+
\frac12\Gamma(dS)^2
+
\nu\,d\sigma
+
\Theta\,dt
\]

Higher-order approximation may include:

\[
+
Vanna\,dS\,d\sigma
+
\frac12 Volga(d\sigma)^2
+\cdots
\]

For a delta-hedged option portfolio:

\[
d\Pi
\approx
\frac12\Gamma(dS)^2
+
\nu\,d\sigma
+
\Theta\,dt
-
C_{\text{hedge}}
-
C_{\text{funding}}
-
C_{\text{basis}}
\]

This decomposition is central to diagnosing **where the strategy actually made or lost money**.

Every completed long-gamma trade should support attribution into:

```text
delta
gamma
theta
vega
higher-order residual
option fees
spread/slippage
hedge P&L
hedge fees
funding
basis error
```

Residual attribution should be monitored; large residuals may indicate model mismatch or accounting error.

---

# 13. Realized Variance and Volatility

## 13.1 Basic realized variance

For intraday log returns \(r_i\):

\[
RV
=
\sum_{i=1}^{n}r_i^2
\]

Annualized realized volatility:

\[
\sigma_{RV}
=
\sqrt{A\cdot RV}
\]

where \(A\) is an explicit annualization factor.

## 13.2 Close-to-close variance

For lower-frequency observations:

\[
\hat\sigma^2
=
\frac{1}{N-1}
\sum_{t=1}^{N}
(r_t-\bar r)^2
\]

## 13.3 Parkinson estimator

Using high/low:

\[
\sigma^2_{P}
=
\frac{1}{4\ln 2}
\left[
\ln\left(\frac{H}{L}\right)
\right]^2
\]

Aggregated over periods by averaging or summing consistently.

## 13.4 Garman-Klass

\[
\sigma^2_{GK}
=
\frac12
\left[
\ln\left(\frac{H}{L}\right)
\right]^2
-
(2\ln2-1)
\left[
\ln\left(\frac{C}{O}\right)
\right]^2
\]

## 13.5 Rogers-Satchell

\[
\sigma^2_{RS}
=
\ln(H/C)\ln(H/O)
+
\ln(L/C)\ln(L/O)
\]

## 13.6 Crypto caution

For 24/7 markets:

- no canonical “overnight gap” structure exists;
- candle boundaries are arbitrary;
- venue microstructure can dominate very high-frequency estimators;
- realized-volatility estimates must be robust to bad ticks and stale prices.

---

# 14. Microstructure-Robust Volatility

At high frequency, observed price can be modeled as:

\[
Y_t=X_t+\epsilon_t
\]

where \(X_t\) is latent efficient price and \(\epsilon_t\) is market microstructure noise.

Potential estimators:

```text
realized kernel
subsampled realized variance
pre-averaging
multi-scale realized variance
```

V1 need not deploy all of them.

At least one microstructure-aware estimator should be benchmarked before very-high-frequency hedging claims are trusted.

---

# 15. Bipower Variation and Jump Detection

Realized variance contains continuous variation plus jumps.

Bipower variation:

\[
BV_t
=
\mu_1^{-2}
\sum_{i=2}^{n}
|r_i||r_{i-1}|
\]

where:

\[
\mu_1=E|Z|
=
\sqrt{\frac{2}{\pi}}
\]

A simple jump-variation proxy:

\[
JV_t
=
\max(RV_t-BV_t,0)
\]

This can support features such as:

```text
continuous volatility state
jump intensity
jump share of total variance
```

The exact significance test must be separately specified if used for binary jump labeling.

---

# 16. Volatility Forecast Baselines

The system must start with simple, falsifiable baselines.

Required initial baselines:

```text
Historical mean
EWMA
HAR-RV
GARCH(1,1)
IV-only
DVOL-only where available
Simple IV/RV blend
```

No deep model is accepted before these are implemented and evaluated.

---

# 17. EWMA Volatility

Variance recursion:

\[
\sigma_t^2
=
\lambda\sigma_{t-1}^2
+
(1-\lambda)r_{t-1}^2
\]

\[
0<\lambda<1
\]

The decay factor must be estimated or pre-registered; it must not be chosen after seeing the final result.

---

# 18. GARCH(1,1)

\[
\sigma_t^2
=
\omega
+
\alpha\epsilon_{t-1}^2
+
\beta\sigma_{t-1}^2
\]

with standard constraints:

\[
\omega>0,\quad
\alpha\ge0,\quad
\beta\ge0
\]

and usually:

\[
\alpha+\beta<1
\]

for covariance stationarity.

Candidate extensions:

```text
EGARCH
GJR-GARCH
Student-t innovations
```

They are promoted only if they improve locked-OOS forecasting or economics.

---

# 19. HAR-RV

A baseline heterogeneous autoregressive model:

\[
RV_{t+1}
=
\beta_0
+
\beta_d RV_t^{(d)}
+
\beta_w RV_t^{(w)}
+
\beta_m RV_t^{(m)}
+
\epsilon_{t+1}
\]

For OV1 the horizons may be adapted to crypto:

```text
short = intraday / 1h / 4h
medium = 1d
long = 3d / 7d
```

The exact feature windows must be fixed per experiment and recorded in the trial ledger.

---

# 20. Forecast Target Definition

A volatility forecast is meaningless unless its target is explicit.

Examples:

```text
next 1h realized variance
next 4h realized variance
next 24h realized variance
remaining-life variance to option expiry
event-window variance
```

For option decisions, the most relevant target is often:

\[
E_t
\left[
\int_t^T \sigma_u^2\,du
\right]
\]

or a practical estimator of integrated variance over the option’s remaining life.

---

# 21. Forecast Evaluation

Statistical losses may include:

\[
MSE
=
\frac1N\sum(y_i-\hat y_i)^2
\]

\[
MAE
=
\frac1N\sum|y_i-\hat y_i|
\]

QLIKE for variance forecasts:

\[
QLIKE
=
\frac{\hat v}{v}
-
\ln\left(\frac{\hat v}{v}\right)
-1
\]

or equivalent standard form depending on target/prediction convention.

Economic evaluation remains mandatory.

A lower forecast MSE does not automatically imply better trading P&L.

---

# 22. Ensemble Volatility Forecast

Candidate model forecasts:

\[
\hat v_{t,T}^{(1)},\ldots,\hat v_{t,T}^{(M)}
\]

Ensemble:

\[
\hat v_{t,T}
=
\sum_{m=1}^{M}
w_m
\hat v_{t,T}^{(m)}
\]

subject to, for a convex ensemble:

\[
w_m\ge0,\qquad
\sum_m w_m=1
\]

Weights may be:

```text
equal
rolling inverse-loss
constrained regression
Bayesian model averaging
```

Dynamic weights must be estimated causally.

---

# 23. Return Distribution Models

The physical engine must model more than variance.

Required baseline candidates:

```text
Gaussian
Student-t
historical/bootstrap empirical distribution
filtered historical simulation
mixture distribution
jump-diffusion-inspired simulation
```

The Gaussian model is a benchmark, not a production default.

---

# 24. Student-t Innovations

A Student-t return innovation provides heavier tails than a Gaussian.

If:

\[
\epsilon_t
=
\sigma_t z_t
\]

and:

\[
z_t \sim t_\nu
\]

the degrees of freedom \(\nu\) controls tail thickness.

The model must be standardized so variance interpretation is consistent.

---

# 25. Jump-Diffusion Baseline

A stylized process:

\[
\frac{dS_t}{S_t}
=
\mu dt
+
\sigma dW_t
+
(J-1)dN_t
\]

where:

- \(N_t\) is a Poisson process;
- jump intensity is \(\lambda_J\);
- jump multiplier \(J\) follows an estimated distribution.

This need not become the final production model.

Its initial value is to create explicit jump/tail benchmark scenarios.

---

# 26. Extreme Value Tail Modeling

Tail analysis may use peaks-over-threshold.

For exceedance \(Y=X-u\) beyond high threshold \(u\), the Generalized Pareto Distribution is:

\[
P(Y\le y)
=
1-
\left(
1+\xi\frac{y}{\beta}
\right)^{-1/\xi}
\]

for valid support.

EVT estimates must be treated cautiously because:

- tail sample sizes are small;
- regime dependence is strong;
- crypto structural breaks are common.

EVT may support stress/tail probability estimation, not automatically live signals.

---

# 27. Physical Predictive Distribution \(P^\star\)

The physical engine must produce:

\[
p^\star(R_{t,T}\mid X_t)
\]

or simulated draws:

\[
R_{t,T}^{(1)},\ldots,R_{t,T}^{(N)}
\]

conditioned on current state \(X_t\).

Minimum outputs:

```text
mean return
median return
variance
expected absolute move
upside-tail probabilities
downside-tail probabilities
skewness
kurtosis
quantiles
expected shortfall
simulation sample / distribution object
model uncertainty metadata
```

No strategy may consume a physical forecast without knowing:

```text
forecast horizon
model version
training cutoff
data version
uncertainty
```

---

# 28. Physical Distribution Ensemble

If multiple models produce predictive densities \(p_m\):

\[
p^\star(r)
=
\sum_{m=1}^{M}
w_m p_m(r)
\]

Weights must be causally estimated.

Alternative:

```text
scenario mixture
regime-conditioned distribution
Bayesian predictive mixture
```

The system should preserve individual model forecasts so disagreement itself can become an uncertainty signal.

---

# 29. Model Disagreement as Uncertainty

If model forecasts differ materially, risk should shrink.

Example variance of model predictions:

\[
U_{\text{model}}
=
\sum_m
w_m
\left(
\hat v_m-\hat v
\right)^2
\]

This can contribute to an uncertainty multiplier or required-edge buffer.

---

# 30. Event-Conditional Distribution

Let event state \(E_t\) describe:

```text
event type
time to event
known/unknown outcome
historical comparable set
market pricing state
```

Then:

\[
p^\star(R_{t,T}\mid X_t,E_t)
\]

should differ from the non-event distribution.

The event model may be:

```text
historical conditional empirical distribution
hierarchical Bayesian shrinkage
parametric event-shock mixture
```

Small event samples require strong shrinkage toward broader priors.

---

# 31. Forward and Discount Factor Inference

A volatility surface requires internally consistent forward \(F\) and discount factor \(D=e^{-r\tau}\).

Potential sources:

```text
listed future
spot + carry
put-call parity
exchange index/future pair
```

Put-call parity estimate:

\[
C-P
=
D(F-K)
\]

For multiple strikes, robust regression or median-based estimation may infer \(F\).

Outliers must be rejected.

---

# 32. Quote Cleaning Before Surface Fitting

Candidate quote filters:

```text
non-positive bid/ask
bid > ask
stale timestamp
spread exceeds configured relative/absolute limit
insufficient depth
price outside arbitrage bounds
IV solver failure
near-zero vega instability
obvious isolated outlier
venue degraded state
```

A quote may be:

```text
VALID
VALID_LOW_WEIGHT
INVALID
```

rather than simply kept/discarded.

---

# 33. Log-Moneyness

Preferred surface coordinate:

\[
k
=
\ln(K/F)
\]

Total implied variance:

\[
w(k,\tau)
=
\sigma_{\text{imp}}^2(k,\tau)\tau
\]

Total variance is often more numerically stable across maturity than raw IV.

---

# 34. SVI Baseline

Raw SVI parameterization:

\[
w(k)
=
a
+
b
\left[
\rho(k-m)
+
\sqrt{(k-m)^2+\sigma^2}
\right]
\]

with typical constraints:

```text
b ≥ 0
|rho| < 1
sigma > 0
```

Additional constraints/diagnostics are required to avoid static arbitrage.

SVI is a candidate baseline, not a mandatory final model.

---

# 35. Surface Fit Objective

A weighted fit may minimize:

\[
\mathcal L(\theta)
=
\sum_i
\omega_i
\left[
w_\theta(k_i)-w_i^{mkt}
\right]^2
+
\lambda \mathcal P(\theta)
\]

where weights may reflect:

```text
vega
spread
depth
quote freshness
```

Penalty \(\mathcal P\) can encode arbitrage or smoothness violations.

The fit must not overweight illiquid wings simply because their IV residuals are numerically large.

---

# 36. Static-Arbitrage Diagnostics

Required checks include:

## 36.1 Strike monotonicity

Call prices should not increase with strike:

\[
\frac{\partial C}{\partial K}\le0
\]

## 36.2 Convexity / butterfly condition

\[
\frac{\partial^2 C}{\partial K^2}\ge0
\]

## 36.3 Calendar consistency

Under comparable forward/discount treatment, total variance should not create invalid negative forward variance across expiries.

The exact implementation must account for real-world bid/ask intervals rather than blindly demanding perfect equality from noisy markets.

---

# 37. Risk-Neutral Density

Under standard conditions:

\[
q_T(K)
=
\frac{1}{D}
\frac{\partial^2 C(K,T)}
{\partial K^2}
\]

where \(D=e^{-r\tau}\) depending on convention.

This is the Breeden-Litzenberger relationship.

Numerically:

```text
fit smooth arbitrage-aware call-price curve
→ differentiate twice
→ enforce non-negative density within tolerance
→ normalize
```

Diagnostics:

```text
density integrates approximately to 1
density non-negative
mean consistent with forward
tail truncation documented
```

---

# 38. Q-Derived Distribution Statistics

From \(Q\), compute:

```text
risk-neutral variance
risk-neutral skew
risk-neutral tail probabilities
expected absolute move
implied quantiles
```

These are **market-pricing quantities**, not objective probabilities.

The distinction must be explicit in every interface.

---

# 39. Physical-vs-Risk-Neutral Comparison

The bot may compare:

\[
E_{P^\star}[g(S_T)]
\]

against:

\[
\text{Executable market cost of } g
\]

for candidate payoff \(g\).

It should not assume:

\[
P^\star(A)-Q(A)
\]

directly equals tradable profit.

The actual trade must be evaluated through payoff, financing, execution, and uncertainty.

---

# 40. Generic Option Structure Payoff Engine

For a portfolio with option legs \(j\):

\[
g(S_T)
=
\sum_j
q_j
\cdot
Payoff_j(S_T)
+
g_{\text{hedge}}(S_T)
+
Cash
\]

Call payoff:

\[
\max(S_T-K,0)
\]

Put payoff:

\[
\max(K-S_T,0)
\]

Quantity \(q_j\) is signed.

The payoff engine must support:

```text
long/short call
long/short put
multi-leg combinations
underlying/future/perpetual hedge
cash debit/credit
```

---

# 41. Monte Carlo Expected Payoff

Given \(N\) physical simulations:

\[
\widehat{E}_{P^\star}[g]
=
\frac1N
\sum_{i=1}^{N}
g(S_T^{(i)})
\]

Monte Carlo standard error:

\[
SE
=
\frac{s_g}{\sqrt N}
\]

where \(s_g\) is sample standard deviation of payoff.

The engine must report Monte Carlo uncertainty when simulation noise is material.

---

# 42. Path-Dependent Simulation

Gamma scalping, dynamic hedging, barriers, and lifecycle rules are path-dependent.

Simulation path:

\[
S_{t_0},
S_{t_1},
\ldots,
S_T
\]

At each step the simulator may update:

```text
IV/surface state
delta
hedge decision
funding
fees
spread
liquidity regime
exit condition
```

Terminal-payoff-only Monte Carlo is insufficient for hedge/lifecycle strategies.

---

# 43. Variance Reduction

Optional numerical techniques:

```text
antithetic variates
control variates
stratified sampling
quasi-Monte Carlo
common random numbers for structure comparison
```

Common random numbers are particularly useful when comparing two structures under the same simulated paths.

---

# 44. Scenario Engine

Monte Carlo should be complemented by deterministic scenarios.

Example state shock vector:

\[
z
=
(
\Delta S,
\Delta IV,
\Delta Skew,
\Delta Term,
\Delta Spread,
\Delta Depth,
\Delta Funding,
\Delta Basis
)
\]

The engine evaluates:

\[
PnL(z)
\]

for predefined and generated shocks.

Required scenario families:

```text
moderate move
large gap
vol spike
vol crush
skew inversion
liquidity collapse
basis dislocation
funding shock
event surprise
combined joint stress
```

---

# 45. Executable Cost Model

Total expected cost:

\[
C_{\text{total}}
=
C_{\text{fee}}
+
C_{\text{spread}}
+
C_{\text{slippage}}
+
C_{\text{impact}}
+
C_{\text{funding}}
+
C_{\text{basis}}
+
C_{\text{nonfill}}
+
C_{\text{adverse}}
\]

Each term must be separately observable/estimable where possible.

---

# 46. Fee Model

Fee calculation is venue/version specific.

The math engine should not hardcode venue fee rules.

Interface:

```text
fee(
    instrument,
    side,
    quantity,
    execution_price,
    account_tier,
    timestamp,
    combo_context
) -> money
```

Historical backtests must apply the fee rule effective at the historical timestamp.

---

# 47. Spread Cost

For immediate execution:

Buy crossing cost relative to mid:

\[
C_{\text{spread}}^{buy}
=
Ask-Mid
\]

Sell:

\[
C_{\text{spread}}^{sell}
=
Mid-Bid
\]

For a two-sided strategy round trip, cost must be modeled at entry and exit separately.

Do not assume the same spread at exit.

---

# 48. Slippage Model

A baseline quantity-aware model may be:

\[
C_{\text{slip}}(q)
=
\sum_{\ell}
q_\ell
\left|
P_\ell-P_{touch}
\right|
\]

using historical order-book depth.

If only top-of-book data exists, a conservative parametric model may be used:

\[
C_{\text{slip}}
=
a|q|
+
bq^2
\]

with coefficients estimated from observed fills or stressed assumptions.

---

# 49. Market Impact

For small personal accounts, permanent impact may initially be negligible in highly liquid instruments, but it must not be assumed universally.

A simple future research model:

\[
Impact
\propto
\sigma
\sqrt{
\frac{Q}{V}
}
\]

where \(Q\) is order size and \(V\) relevant market volume.

Use only when empirically justified.

---

# 50. Fill Probability

Define:

\[
P(\text{fill before timeout}\mid X)
\]

Features may include:

```text
distance from touch
queue estimate
spread
depth
trade intensity
order age
volatility
side
time-to-expiry
liquidity regime
```

V1 baseline:

```text
empirical bucket model
```

Possible future model:

\[
P(fill=1)
=
\operatorname{logit}^{-1}
(\beta^\top X)
\]

Fill models must be validated against actual paper/shadow/live observations.

---

# 51. Non-Fill Penalty

A limit order that does not fill can impose opportunity cost.

Expected utility must include:

\[
C_{\text{nonfill}}
=
P(\text{no fill})
\times
E[\text{lost edge or later worse price}]
\]

This may be approximated conservatively in V1.

---

# 52. Adverse Selection

If a resting order fills primarily when the market is moving against it, the apparent maker rebate/spread benefit may be illusory.

A simple diagnostic:

\[
AS_{\Delta}
=
E[
P_{t+\Delta}-P_{fill}
\mid fill
]
\]

signed appropriately for buy/sell.

Execution policy must compare:

```text
maker savings
vs
post-fill adverse drift
```

---

# 53. Executable Edge

For candidate structure \(s\):

\[
EE_s
=
E_{P^\star}
[
PnL_s
]
-
E[
C_{\text{execution},s}
]
-
C_{\text{uncertainty},s}
\]

More explicitly:

\[
EE_s
=
E_{P^\star}[Payoff_s]
-
Debit_s
-
Fees_s
-
Spread_s
-
Slippage_s
-
HedgeCost_s
-
Funding_s
-
NonfillPenalty_s
-
AdverseSelection_s
-
ModelRiskReserve_s
\]

Eligibility condition:

\[
EE_s
>
Buffer_s
\]

where `Buffer_s` is pre-registered and evidence-driven.

---

# 54. Confidence-Adjusted Edge

Let estimated executable edge have mean \(\mu_E\) and standard uncertainty \(\sigma_E\).

A conservative edge may be:

\[
EE_{\text{robust}}
=
\mu_E
-
z_\alpha\sigma_E
\]

or obtained from posterior lower quantiles.

Example:

```text
Mean edge          +5.0%
Model uncertainty   4.0%
95% lower bound    negative
→ not strong enough
```

---

# 55. Structure Optimization

Let candidate set:

\[
\mathcal S
=
\{s_1,\ldots,s_n\}
\]

Choose:

\[
s^\star
=
\arg\max_{s\in\mathcal S}
U(s)
\]

Potential utility:

\[
U(s)
=
EE_s
-
\lambda_1 CVaR_\alpha(s)
-
\lambda_2 LiquidityPenalty(s)
-
\lambda_3 ModelRisk(s)
-
\lambda_4 PortfolioConcentration(s)
\]

subject to:

\[
Risk_s \le R_{\max}
\]

\[
Liquidity_s \ge L_{\min}
\]

\[
Margin_s \le M_{\text{available}}
\]

\[
EvidenceTier_s \ge E_{\text{required}}
\]

No solution passing constraints implies `NO TRADE`.

---

# 56. Delta Hedge Mathematics

For option portfolio delta:

\[
\Delta^{opt}_t
\]

and hedge instrument delta/contract:

\[
\Delta^{hedge}_t
\]

the ideal instantaneous hedge quantity:

\[
q_h^\star
=
-
\frac{
\Delta^{opt}_t
}{
\Delta^{hedge}_t
}
\]

But production execution does not blindly set this quantity.

It solves a cost-risk tradeoff.

---

# 57. Hedge Optimization Objective

One baseline objective:

\[
h^\star
=
\arg\min_h
\left\{
E[C_{\text{hedge}}(h)]
+
\lambda_\Delta
E[
(\Delta^{post}_t)^2
]
+
\lambda_B
BasisRisk(h)
+
\lambda_F
FundingRisk(h)
\right\}
\]

Alternative positive formulation:

\[
\max_h
\left\{
ExpectedGammaCapture
-
ExpectedHedgeCost
-
DirectionalRiskPenalty
-
BasisPenalty
\right\}
\]

The chosen formulation must be validated against simple hedge baselines.

---

# 58. No-Trade Hedge Band

A threshold policy may emerge:

```text
if |portfolio_delta| < adaptive_band:
    do not hedge
```

Adaptive band may depend on:

\[
Band_t
=
f(
\Gamma_t,
Spread_t,
Vol_t,
Funding_t,
Liquidity_t,
TimeToExpiry_t
)
\]

This function must be learned/calibrated from data, not improvised live.

---

# 59. Hedge Basis Risk

If option is indexed to \(I_t\) and hedge uses \(H_t\):

\[
Basis_t
=
H_t-I_t
\]

Basis P&L:

\[
\Delta Basis
=
Basis_{t+1}-Basis_t
\]

The hedge engine must account for:

```text
perpetual-index basis
future-index basis
funding
expiry convergence
```

A hedge that neutralizes exchange-supplied delta may still lose through basis.

---

# 60. Funding Cost

For perpetual hedge notional \(N_t\):

\[
C_{\text{funding}}
=
\sum_k
N_{t_k}
\cdot
f_{t_k}
\]

with sign depending on long/short and venue convention.

Expected funding over intended holding period must enter candidate economics.

---

# 61. Bankroll Objective

Let current risk capital be \(W\).

A trade/portfolio return random variable is \(R\).

Classical Kelly chooses:

\[
f^\star
=
\arg\max_f
E[
\log(1+fR)
]
\]

subject to:

\[
1+fR>0
\]

for all modeled outcomes where required.

OV1 does not use full estimated Kelly blindly.

---

# 62. Fractional Kelly

\[
f_{\text{frac}}
=
c f_{\text{Kelly}},
\qquad
0<c<1
\]

The fraction \(c\) is not hardcoded forever.

It may depend on:

```text
evidence tier
model uncertainty
sample size
regime stability
execution confidence
drawdown state
```

---

# 63. Robust Kelly

When return distribution belongs to uncertainty set \(\mathcal U\):

\[
f^\star
=
\arg\max_f
\min_{P\in\mathcal U}
E_P
[
\log(1+fR)
]
\]

The uncertainty set may be based on:

```text
parameter confidence intervals
bootstrap distributions
model ensemble disagreement
distributional robustness
stress scenarios
```

The exact robust method must be chosen based on numerical tractability and evidence.

---

# 64. Risk-Constrained Growth

A drawdown-style constraint may take the form:

\[
P(
W_{\min}
<
\alpha W_0
)
\le
\beta
\]

for selected \(\alpha,\beta\).

Alternative practical constraints:

```text
CVaR loss cap
max strategy loss cap
portfolio stress cap
drawdown-state multiplier
```

The production sizer should combine multiple constraints rather than rely on one closed-form Kelly number.

---

# 65. Final Position Fraction

A conceptual production formula:

\[
f_{final}
=
\min
\left(
f_{robust},
f_{tier},
f_{strategy},
f_{portfolio},
f_{liquidity},
f_{margin}
\right)
\cdot
m_{evidence}
\cdot
m_{uncertainty}
\cdot
m_{drawdown}
\cdot
m_{execution}
\]

where each multiplier is in:

\[
[0,1]
\]

and may be zero.

This is architecture, not permission to invent multiplier values.

---

# 66. Realistic Loss per Unit

For long-premium structure:

\[
L_{unit}
=
Debit
+
EntryCost
+
ExpectedExitCost
+
HedgeReserve
+
StressReserve
\]

For defined-risk spread:

\[
L_{unit}
=
MaxStructureLoss
+
ExpectedCosts
+
StressReserve
\]

Position quantity:

\[
q
=
\left\lfloor
\frac{
W\cdot f_{final}
}{
L_{unit}
}
\right\rfloor
\]

If \(q=0\):

```text
NO_TRADE_CAPITAL_INFEASIBLE
```

---

# 67. High-Water Mark and Drawdown

High-water mark:

\[
H_t
=
\max_{u\le t}W_u
\]

Drawdown:

\[
DD_t
=
1-\frac{W_t}{H_t}
\]

Maximum drawdown:

\[
MDD
=
\max_t DD_t
\]

Drawdown is measured on **risk-relevant equity**, with the exact equity definition specified in Volume III.

---

# 68. Drawdown Governor

The drawdown governor is a function:

\[
m_{DD}
=
g(
DD_t,
StrategyHealth,
ModelCalibration,
ExecutionHealth
)
\]

with:

\[
0\le m_{DD}\le1
\]

The function should be monotone non-increasing in drawdown unless a documented reason exists.

A larger loss may never automatically increase allowed risk.

---

# 69. Risk of Ruin

Define ruin threshold:

\[
W_{ruin}
\]

which may be:

```text
absolute minimum viable capital
strategy-capability threshold
fraction of starting wealth
```

Estimate:

\[
P(
\min_t W_t
\le
W_{ruin}
)
\]

using bootstrap/Monte Carlo equity paths with:

```text
autocorrelation
strategy clustering
tail losses
execution shocks
parameter uncertainty
```

IID reshuffling alone may understate path risk.

---

# 70. Equity-Path Monte Carlo

Simulate:

\[
W_{t+1}
=
W_t
(1+f_tR_{t+1})
-
Withdrawals_{t+1}
\]

with dynamic:

```text
risk sizing
drawdown governor
tier changes
strategy availability
```

Outputs:

```text
median ending wealth
5th/25th/75th/95th percentiles
P(ruin)
P(MDD > threshold)
time to tier promotion
time to recovery
```

---

# 71. CVaR / Expected Shortfall

Loss random variable \(L\).

Value at Risk:

\[
VaR_\alpha(L)
=
\inf\{
\ell:
P(L\le\ell)\ge\alpha
\}
\]

CVaR / Expected Shortfall:

\[
CVaR_\alpha
=
E[
L
\mid
L\ge VaR_\alpha
]
\]

For discrete simulation, use a consistent tail-average estimator.

CVaR is preferable to variance alone for negatively skewed option strategies.

---

# 72. Portfolio Greek Aggregation

For positions \(i\):

\[
\Delta_P
=
\sum_i q_i\Delta_i
\]

\[
\Gamma_P
=
\sum_i q_i\Gamma_i
\]

\[
Vega_P
=
\sum_i q_i\nu_i
\]

\[
\Theta_P
=
\sum_i q_i\Theta_i
\]

Higher-order Greeks may also aggregate approximately linearly.

Risk limits may constrain both absolute and normalized exposures.

---

# 73. Delta Notional Normalization

Because raw Greek units differ across instruments, use normalized exposures when comparing assets.

Example:

\[
DeltaNotional
=
\Delta
\times
ContractMultiplier
\times
UnderlyingPrice
\]

Vega and gamma normalization must also be explicitly defined.

Cross-market comparison requires currency normalization.

---

# 74. Portfolio Covariance Baseline

For strategy return vector \(R\):

\[
\mu=E[R]
\]

\[
\Sigma=Cov(R)
\]

Mean-variance baseline:

\[
\max_w
\left(
\mu^\top w
-
\lambda
w^\top\Sigma w
\right)
\]

This is a benchmark only because option returns are non-Gaussian and state-dependent.

---

# 75. Scenario-Constrained Portfolio Optimization

Preferred production approach should combine statistical and scenario risk.

Example:

\[
\max_w
E[PnL(w)]
\]

subject to:

\[
CVaR_\alpha(w)
\le
L_{CVaR}
\]

\[
StressLoss_j(w)
\le
L_j
\quad \forall j
\]

\[
|\Delta_P|\le D_{\max}
\]

\[
|Vega_P|\le V_{\max}
\]

\[
Margin(w)\le M_{available}
\]

\[
LiquidityUsage(w)\le C_{capacity}
\]

---

# 76. Correlation Clusters

Strategy positions can share hidden factors.

Define cluster exposure:

\[
X_c
=
\sum_{i\in c}
Risk_i
\]

Initial clusters may include:

```text
crypto
US equity
rates/macro
energy
FX
```

For initial Deribit-only BTC, the cluster framework still matters across strategy families because:

```text
long gamma
tail convexity
event vol
```

can all load on the same BTC volatility event.

---

# 77. Regime Features

Candidate regime vector:

\[
X_t^{regime}
=
[
RV,
IV,
IV-RV,
Skew,
TermSlope,
Liquidity,
Funding,
Basis,
JumpState,
EventState
]
\]

V1 should support deterministic threshold/bucket regimes before advanced latent-state models.

---

# 78. Hidden Markov Model Candidate

Future HMM:

\[
P(Z_t=j\mid Z_{t-1}=i)
=
a_{ij}
\]

Observation model:

\[
X_t\mid Z_t=k
\sim
\mathcal D_k
\]

Potential states:

```text
quiet carry
normal
high-vol trend
high-vol mean-reversion
stress/liquidity shock
```

HMM states must not be given narrative labels until their empirical behavior is validated.

---

# 79. Change-Point Detection

Future candidate methods:

```text
CUSUM
Bayesian online change-point detection
Page-Hinkley
distributional change tests
```

Use case:

```text
reduce model trust when market structure shifts
```

Not necessarily direct entry signals.

---

# 80. Calibration

For probability forecast \(p_i\) and outcomes \(y_i\):

Brier score:

\[
BS
=
\frac1N
\sum_i
(p_i-y_i)^2
\]

Reliability plots should compare predicted vs realized frequencies.

For quantile forecasts, use pinball loss.

Poor calibration should reduce sizing even if ranking metrics look strong.

---

# 81. Forecast Ranking Metrics

When ranking future large-move probabilities:

```text
ROC-AUC
PR-AUC
log loss
Brier
calibration error
```

However, trading decisions must still be evaluated economically.

---

# 82. Strategy Metrics

Required metrics:

```text
net total return
geometric growth rate
Sharpe
Sortino
Calmar
maximum drawdown
CVaR / expected shortfall
hit rate
payoff ratio
profit factor
expectancy
skewness
kurtosis
turnover
average holding time
capacity
fee drag
slippage drag
hedge-cost drag
non-fill rate
```

No strategy is judged solely by win rate.

---

# 83. Sharpe Ratio

\[
SR
=
\frac{
E[R-R_f]
}{
\sigma(R-R_f)
}
\]

Annualization must be appropriate to strategy observation frequency and autocorrelation.

Naively multiplying by \(\sqrt{252}\) is not valid for every crypto strategy.

---

# 84. Sortino Ratio

\[
Sortino
=
\frac{
E[R-R_{target}]
}{
\sqrt{
E[
\min(R-R_{target},0)^2
]
}
}
\]

Useful when return asymmetry matters.

---

# 85. Calmar Ratio

\[
Calmar
=
\frac{
AnnualizedReturn
}{
|MaxDrawdown|
}
\]

Use cautiously for short samples.

---

# 86. Profit Factor

\[
PF
=
\frac{
GrossProfit
}{
|GrossLoss|
}
\]

Profit factor can be distorted by rare tail wins/losses; use with full distribution diagnostics.

---

# 87. Trade Expectancy

\[
Expectancy
=
P(win)\cdot E[Win]
-
P(loss)\cdot E[Loss]
\]

For options this simple decomposition is descriptive, not sufficient for sizing.

---

# 88. Deflated Sharpe Ratio

The project should implement or validate against a trusted implementation of the Deflated Sharpe Ratio to adjust for:

```text
non-normality
short samples
multiple strategy trials
selection bias
```

The exact implementation must follow the cited methodology and be tested against published examples or validated reference code.

---

# 89. Probability of Backtest Overfitting

The research layer should support combinatorially symmetric cross-validation / PBO-style analysis where appropriate.

Goal:

```text
estimate probability that the selected
in-sample winner underperforms out-of-sample
```

The system must store trial count and candidate-selection process.

---

# 90. Purged Cross-Validation

When labels overlap in time, training samples near validation periods can leak information.

Purging removes overlapping observations.

Embargo adds a post-validation buffer.

These are mandatory considerations for overlapping option holding windows.

---

# 91. Walk-Forward Validation

A canonical pattern:

```text
Train/fit on past
→ validate on next block
→ roll forward
→ never refit using future block
```

Example:

```text
[Train A] [Test A]
          [Train B] [Test B]
                    [Train C] [Test C]
```

All feature scaling and hyperparameter selection must be performed within the causal training window.

---

# 92. Locked Out-of-Sample

A final OOS segment must be kept untouched until:

```text
model family chosen
parameters frozen
cost model frozen
selection criteria frozen
```

Repeatedly inspecting the locked OOS converts it into in-sample data.

A new locked OOS is then required.

---

# 93. Benchmark Hierarchy

Every advanced method must compete against:

```text
no trade
historical mean volatility
EWMA
HAR-RV
GARCH
IV-only
simple IV-vs-RV threshold
fixed straddle/strangle rules
simple hedge schedule
```

If advanced complexity does not add robust net economic value, prefer the simpler model.

---

# 94. Numerical Precision

Recommended internal numeric types:

```text
float64 for model calculations
Decimal or exact integer minor units for ledger/accounting where needed
```

Do not use binary float as the sole authoritative accounting representation.

---

# 95. Numerical Tolerances

All tolerances must be centralized.

Examples:

```text
PRICE_ABS_TOL
PRICE_REL_TOL
IV_SOLVER_TOL
GREEK_FD_TOL
DENSITY_INTEGRAL_TOL
PUT_CALL_PARITY_TOL
SURFACE_ARBITRAGE_TOL
MONTE_CARLO_SE_TOL
```

Tolerances should scale with:

```text
price magnitude
tick size
time to expiry
vega
liquidity
```

No scattered magic numbers.

---

# 96. Randomness and Reproducibility

Every stochastic experiment records:

```text
PRNG algorithm
seed
simulation count
software version
model version
dataset hash
```

Monte Carlo comparisons of structures should use common random numbers when possible.

---

# 97. Quant Module Boundaries

Recommended structure:

```text
quant/
├── pricing/
│   ├── black76
│   ├── black_scholes
│   ├── implied_vol
│   └── greeks
│
├── realized/
│   ├── returns
│   ├── volatility
│   ├── jumps
│   └── microstructure
│
├── forecasting/
│   ├── ewma
│   ├── har_rv
│   ├── garch
│   ├── event
│   └── ensemble
│
├── surface/
│   ├── quote_filter
│   ├── forward
│   ├── svi
│   ├── arbitrage
│   └── density
│
├── distributions/
│   ├── physical
│   ├── risk_neutral
│   ├── tails
│   └── monte_carlo
│
├── valuation/
│   ├── payoff
│   ├── costs
│   └── executable_edge
│
├── optimization/
│   ├── structure
│   ├── hedge
│   ├── bankroll
│   └── portfolio
│
├── risk/
│   ├── cvar
│   ├── drawdown
│   ├── ruin
│   └── stress
│
└── validation/
    ├── calibration
    ├── walk_forward
    ├── deflated_sharpe
    └── pbo
```

This separates quant mathematics from exchange plumbing.

---

# 98. Core Quant Data Contracts

## 98.1 OptionQuote

```text
timestamp
instrument_id
expiry
strike
option_type
bid
ask
bid_size
ask_size
mark
index_price
forward_price
source
quality_flags
```

## 98.2 ImpliedVolPoint

```text
timestamp
expiry
strike
log_moneyness
bid_iv
ask_iv
mid_iv
vega
weight
quality_flags
```

## 98.3 SurfaceSnapshot

```text
timestamp
expiry_set
surface_model
parameters
fit_error
arbitrage_flags
forward_curve
discount_curve
diagnostics
version
```

## 98.4 PhysicalForecast

```text
as_of
horizon
model_id
model_version
training_cutoff
mean
variance
quantiles
tail_probabilities
simulation_reference
uncertainty
diagnostics
```

## 98.5 CandidateStructure

```text
legs
entry_cost
max_loss
Greeks
expected_payoff
CVaR
stress_losses
liquidity_score
executable_edge
uncertainty
```

## 98.6 RiskDecision

```text
candidate_id
risk_capital
raw_growth_fraction
robust_fraction
tier_cap
strategy_cap
portfolio_cap
liquidity_cap
drawdown_multiplier
evidence_multiplier
final_fraction
quantity
reason
```

---

# 99. Model Versioning

Every model artifact must include:

```text
model_id
semantic_version
training_data_hash
feature_schema_version
hyperparameters
training_cutoff
code_commit
random_seed
metrics
promotion_state
```

Changing feature definitions requires a model-version change.

---

# 100. Mathematical Unit Tests

Required examples:

## 100.1 Put-call parity

For analytical model prices:

\[
C-P-D(F-K)\approx0
\]

## 100.2 Positive vanilla gamma

For long vanilla European options:

\[
\Gamma \ge 0
\]

within numerical tolerance.

## 100.3 Call monotonicity

\[
S_2>S_1
\Rightarrow
C(S_2)\ge C(S_1)
\]

## 100.4 Put monotonicity

\[
S_2>S_1
\Rightarrow
P(S_2)\le P(S_1)
\]

## 100.5 Strike monotonicity

\[
K_2>K_1
\Rightarrow
C(K_2)\le C(K_1)
\]

## 100.6 Convexity in strike

Numerical second difference should be non-negative for arbitrage-free call prices.

---

# 101. IV Solver Tests

Test grid:

```text
deep ITM
ATM
deep OTM
very short DTE
moderate DTE
low vol
high vol
near intrinsic
```

Test:

```text
known sigma
→ model price
→ IV solver
→ recovered sigma
```

within tolerance.

Invalid prices must fail closed.

---

# 102. Greek Tests

For a large randomized test grid:

```text
analytical Greek
vs
finite difference
```

with tolerance by regime.

Large discrepancies near pathological points should trigger explicit exclusions rather than silently passing.

---

# 103. Surface Tests

Required:

```text
known synthetic arbitrage-free surface → fit → recover approximately
known butterfly arbitrage → detect
known calendar violation → detect
stale/wide quote outlier → down-weight/reject
density integrates ≈ 1
density non-negative within tolerance
```

---

# 104. Monte Carlo Tests

For Black-Scholes/Black-76 synthetic worlds:

```text
Monte Carlo option price
≈
analytical price
```

within confidence interval.

Path-dependent hedge simulator should converge under increasingly fine time discretization, subject to transaction-cost model.

---

# 105. Cost Model Tests

For zero fees/spread/slippage:

```text
executable edge
=
theoretical expected edge
```

For increased costs:

```text
executable edge must not increase
```

Monotonicity is a required property.

---

# 106. Sizing Tests

Required invariants:

```text
more uncertainty cannot increase size
larger drawdown cannot increase size
larger expected loss cannot increase quantity
smaller liquidity cap cannot increase quantity
zero evidence authority → zero live quantity
quantity respects integer/fractional contract constraints
```

---

# 107. Portfolio Tests

Examples:

```text
two identical correlated positions
→ portfolio risk > either one alone

equal and opposite deltas
→ delta approximately cancels

vega exposures
→ aggregate linearly
```

Stress engine must detect hidden concentration.

---

# 108. Calibration Monitoring

After deployment/paper:

For each forecast family track:

```text
forecast error
calibration
coverage of prediction intervals
tail exceedance frequency
model disagreement
drift
```

A model may remain profitable while becoming statistically miscalibrated; this should reduce trust until investigated.

---

# 109. Distribution Drift Detection

Potential diagnostics:

```text
KS statistic
PSI
Wasserstein distance
feature z-score shifts
forecast residual drift
coverage drift
```

These are alerts, not automatic proof of regime change.

---

# 110. Model Confidence

A conceptual confidence score may combine:

```text
sample adequacy
recent calibration
OOS stability
model agreement
feature validity
regime similarity
execution model quality
```

Production risk uses the score only after its mapping to risk reduction is validated.

Do not create arbitrary confidence percentages without evidence.

---

# 111. Missing-Data Mathematics

Missingness must be explicit.

Allowed treatments may include:

```text
reject decision
carry-forward only within strict staleness window
interpolate only for non-critical analytics
model-specific missing-value handling
```

Critical trading fields such as bid/ask, account state, and expiry cannot be silently imputed.

---

# 112. Event Sample Shrinkage

Small event samples should use shrinkage.

For event-specific parameter \(\theta_e\):

\[
\hat\theta_e^{shrunk}
=
w_e\hat\theta_e
+
(1-w_e)\hat\theta_{global}
\]

with \(w_e\) increasing with effective sample size.

This prevents overreacting to a handful of historical CPI/FOMC observations.

---

# 113. Bayesian Posterior Edge Candidate

If trade edge parameter \(\theta\) has posterior:

\[
p(\theta\mid D)
\]

the system can compute:

\[
P(\theta>0\mid D)
\]

and posterior expected utility.

Possible decision criterion:

```text
posterior probability positive edge high enough
AND
lower credible bound exceeds safety buffer
```

Exact thresholds remain empirical research outputs.

---

# 114. Empirical Bayes / Hierarchical Models

Future use cases:

```text
share information across expiries
share information across event types
share information across volatility regimes
share information across related underlyings
```

Hierarchical shrinkage is preferred over fitting each tiny subgroup independently.

---

# 115. Tail Sleeve Mathematics

Tail strategy payoff is strongly positively skewed.

Evaluation should emphasize:

```text
geometric growth
time-to-winner
run length of losses
ruin probability
expected shortfall
capital consumed before rare payoff
```

A positive arithmetic mean is insufficient.

---

# 116. Waiting-Time Analysis

If tail-trade success probability is \(p\), the number of failures before first success under IID simplification is geometric.

Expected trials:

\[
E[N]
=
\frac1p
\]

But real trades are not IID.

The model should use empirical/bootstrap clustered paths instead of relying solely on this formula.

---

# 117. Short-Vol Mathematics

Defined-risk short-vol structures require:

```text
bounded maximum loss
negative skew diagnostics
gap stress
vol expansion stress
liquidity stress
```

The risk model should emphasize loss clustering.

Short-vol promotion requires stronger stress evidence than long-premium promotion because repeated small gains can mask catastrophic tail dependence.

---

# 118. Volatility Risk Premium

A simple variance-risk-premium proxy:

\[
VRP
=
IV^2
-
E_t[RV^2_{future}]
\]

More correctly, compare implied variance over the relevant horizon with forecast realized variance using consistent units.

A positive VRP does not automatically authorize short vol.

Adjustments must include:

```text
tail risk
skew
jump risk
transaction costs
margin/capital usage
model uncertainty
```

---

# 119. Expected Move

A rough ATM implied move proxy may use:

\[
Move_{imp}
\approx
S\sigma_{ATM}\sqrt{\tau}
\]

This is a heuristic, not a complete option valuation.

The system may display it for intuition but must not use it as the sole strategy decision.

---

# 120. Break-Even Calculations

Long straddle with total premium \(D\):

\[
BE_{up}=K+D
\]

\[
BE_{down}=K-D
\]

Long strangle with put strike \(K_P\), call strike \(K_C\), debit \(D\):

\[
BE_{down}=K_P-D
\]

\[
BE_{up}=K_C+D
\]

These are terminal break-evens and ignore early exit/IV dynamics.

They are UI diagnostics, not full decision logic.

---

# 121. Gamma-Theta Tradeoff

Under idealized diffusion and delta hedging, long-gamma P&L can be linked to the difference between realized and implied variance.

A stylized relation:

\[
PnL
\propto
\frac12
\Gamma S^2
(
\sigma_{realized}^2
-
\sigma_{implied}^2
)
dt
\]

This is conceptual.

Production P&L must include discrete hedging, IV changes, costs, funding, and jumps.

---

# 122. Volatility-of-Volatility

The system may estimate volatility dynamics of implied volatility:

\[
VolOfVol
=
Std(
\Delta IV
)
\]

or model IV changes directly.

High vol-of-vol affects:

```text
vega risk
volga exposure
event IV behavior
surface uncertainty
```

It may be used in stress and model-confidence layers before becoming a signal.

---

# 123. Skew Measures

Examples:

25-delta risk reversal:

\[
RR_{25}
=
IV_{25\Delta Call}
-
IV_{25\Delta Put}
\]

Butterfly:

\[
BF_{25}
=
\frac12
(
IV_{25C}+IV_{25P}
)
-
IV_{ATM}
\]

These normalize surface shape.

Delta conventions must be explicit.

---

# 124. Term Structure Measures

Example slope:

\[
Slope_{1,2}
=
\frac{
w(T_2)-w(T_1)
}{
T_2-T_1
}
\]

where \(w=\sigma^2 T\).

Using total variance can be preferable to raw IV for term comparisons.

---

# 125. Forward Variance

Between \(T_1<T_2\):

\[
\sigma^2_{fwd}
=
\frac{
w(T_2)-w(T_1)
}{
T_2-T_1
}
\]

Negative forward variance indicates inconsistency/arbitrage or data/surface error.

---

# 126. Liquidity Score

A candidate score can combine normalized features:

\[
L
=
w_1 f_{spread}
+
w_2 f_{depth}
+
w_3 f_{volume}
+
w_4 f_{quoteage}
+
w_5 f_{fill}
\]

Higher score should consistently mean more tradable.

Weights must be learned or predefined and later validated.

The score itself must never substitute for hard minimum liquidity rules.

---

# 127. Capacity

For personal accounts, capacity can still matter.

Estimate:

\[
Capacity_s
=
\max q
\]

such that:

```text
expected slippage <= allowed threshold
participation <= limit
fill probability >= minimum
stress exit remains feasible
```

Strategy P&L should not be extrapolated linearly beyond capacity.

---

# 128. Model Selection Principle

Prefer the smallest model that passes:

```text
correctness
stability
causal OOS value
economic value
operational simplicity
```

A model with slightly lower in-sample score but materially better stability may be preferred.

---

# 129. Deterministic vs Statistical Responsibilities

Deterministic math owns:

```text
payoff
Greeks
fee calculation
quantity rounding
risk limits
settlement arithmetic
accounting
```

Statistical models own:

```text
future volatility
tail probabilities
fill probability
slippage
regime probabilities
event distributions
```

The system must not use statistical inference where exact accounting is available.

---

# 130. Failure-to-Trade Contract

Any quant module can return:

```text
VALID
INVALID
UNCERTAIN
```

A critical upstream result of `INVALID` produces no new risk.

`UNCERTAIN` may produce:

```text
smaller risk
research-only decision
no trade
```

depending on its contract.

---

# 131. Quant Audit Log

For every candidate decision persist:

```text
market snapshot hash
surface version
physical model version
Q model version
candidate structures
cost model version
risk model version
edge calculation
uncertainty calculation
final size
rejection/acceptance reason
```

This enables exact post-mortem analysis.

---

# 132. Reproducibility Contract

Given:

```text
raw data snapshot
configuration
model artifacts
code commit
random seeds
```

the quant layer should reproduce the same decision within documented numerical tolerance.

If it cannot, the result is not auditable.

---

# 133. Recommended Implementation Order

Quant modules should be built in this order:

```text
Q01  Returns + time/unit conventions
Q02  Black-76 / BS benchmark pricing
Q03  IV solver
Q04  Greeks + finite-difference verification
Q05  Realized-volatility estimators
Q06  EWMA / HAR-RV / GARCH baselines
Q07  Quote cleaning + forward inference
Q08  Surface fitting + arbitrage diagnostics
Q09  Risk-neutral density Q
Q10  Physical forecast P baseline
Q11  Payoff + Monte Carlo engine
Q12  Executable cost model
Q13  Candidate structure evaluator
Q14  Hedge simulator
Q15  Bankroll + CVaR + ruin engine
Q16  Portfolio aggregation + stress
Q17  Research validation / OOS / overfit controls
Q18  Integrated decision engine
```

Do not implement advanced ML before Q01–Q17 baselines are working.

---

# 134. Minimum Acceptance Criteria per Quant Module

Every module must have:

```text
definition
inputs
outputs
units
failure states
numerical tolerances
reference test vectors
property-based tests where applicable
performance target
version identifier
```

No untyped dictionary of numbers is sufficient as a production mathematical interface.

---

# 135. Performance Budgets

Initial personal-system budgets should prioritize correctness.

Example expectations, subject to profiling:

```text
Black-76 price/Greeks: microseconds to low milliseconds
IV inversion per quote: bounded milliseconds
surface snapshot: sub-second to few seconds
P distribution refresh: horizon-dependent
candidate optimization: bounded and cancelable
Monte Carlo: vectorized, reproducible, time-budgeted
```

No model may block market-truth/runtime safety indefinitely.

---

# 136. Numerical Safety

Mandatory protections:

```text
finite-value checks
NaN rejection
infinite-value rejection
division-by-zero guards
log-domain checks
sqrt-domain checks
overflow/underflow awareness
bounded optimization
solver iteration limits
timeout/cancel support
```

A NaN must never propagate into a position size.

---

# 137. Units Safety

Every numeric interface should make units obvious.

Examples:

```text
vol = decimal annualized, not "percent"
price = quote currency
quantity = contracts
notional = quote currency
time = seconds or years explicitly
delta = defined wrt specific underlying
vega = per 1.00 vol unless named otherwise
```

Prefer domain types or typed dataclasses.

---

# 138. Future Machine Learning

Possible later models:

```text
gradient boosting
random forests
neural volatility forecasters
transformers for surface sequences
normalizing flows
mixture density networks
```

ML is not the starting point.

Promotion requirements:

```text
beats simple baselines
stable across regimes
causal
interpretable enough for risk
computationally bounded
does not depend on fragile features
```

---

# 139. Future Distributional Models

Potential research directions:

```text
GARCH with Student-t
stochastic volatility
Heston-style calibration
rough volatility
realized-GARCH
quantile regression
conformal prediction
normalizing-flow physical density
```

These are research candidates, not current requirements.

---

# 140. Conformal Prediction Candidate

If a forecast produces point/quantile estimates, conformal methods may provide distribution-free finite-sample coverage under suitable assumptions.

Potential use:

```text
uncertainty interval around forecast
risk shrink when interval widens
```

Need care under time dependence and regime shifts.

---

# 141. Stress Against Model Misspecification

For each promoted strategy, test:

```text
vol forecast ± error
tail probability × stress factor
spread × 2 / × 5
slippage × 2
funding shock
fill probability reduction
hedge delay
surface fit error
```

A strategy that survives only under one exact model is fragile.

---

# 142. Decision Robustness

Candidate trade should ideally remain attractive across a neighborhood of model assumptions.

Define perturbation set \(\Theta\).

Robust criterion:

\[
\min_{\theta\in\Theta}
U(s;\theta)
>
0
\]

or at minimum:

```text
positive under majority of plausible models
not catastrophically negative under credible alternatives
```

---

# 143. Statistical Significance Is Not Enough

A tiny but statistically significant edge may be economically useless after costs.

An economically large effect with a tiny sample may be too uncertain.

Promotion requires both:

```text
statistical credibility
economic materiality
```

---

# 144. Economic Materiality

Candidate strategy should report:

```text
net expectancy per trade
net expectancy per unit capital
net expectancy per unit time
expected cost share
capacity
tail loss
```

This allows comparing low-frequency large edges against high-frequency small edges.

---

# 145. Time-in-Market

Measure:

\[
TIM
=
\frac{
\text{time capital is exposed}
}{
\text{total observation time}
}
\]

Useful for capital-efficiency comparisons.

---

# 146. Return on Risk Capital

\[
RORC
=
\frac{
NetPnL
}{
AverageRiskCapital
}
\]

This may be more informative than return on total wealth for strategy comparison.

---

# 147. Profit Attribution

Every strategy report should separate:

```text
gross option P&L
hedge P&L
fee drag
spread/slippage drag
funding drag
settlement effects
tail events
```

A strategy whose “profit” comes entirely from an unmodeled accounting artifact must be rejected.

---

# 148. Required Quant Reports

Every validated backtest should output:

```text
equity curve
drawdown curve
return distribution
tail loss distribution
rolling metrics
strategy exposure over time
Greeks over time
cost attribution
fill/non-fill stats
capacity
calibration
OOS segmentation
regime segmentation
event/non-event segmentation
parameter sensitivity
```

---

# 149. Parameter Sensitivity

For parameter \(\theta\), evaluate neighborhood:

\[
\theta-\delta,
\theta,
\theta+\delta
\]

or broader grid.

A strategy should not depend on a single razor-thin optimum.

Prefer stable plateaus over sharp peaks.

---

# 150. Hyperparameter Governance

Every hyperparameter search records:

```text
search space
search method
number of trials
objective
selection rule
validation split
```

Trial count feeds overfitting controls.

---

# 151. Bayesian Optimization Caution

Bayesian optimization can efficiently find high-performing parameters, but it also increases selection pressure.

It must not bypass:

```text
trial ledger
locked OOS
multiple-testing awareness
```

---

# 152. Optimization Objective Governance

A strategy must not optimize solely for:

```text
total return
Sharpe
win rate
```

Preferred multi-objective view:

```text
growth
drawdown
CVaR
stability
capacity
cost sensitivity
```

If scalar objective is required, its weights must be pre-registered.

---

# 153. Data Snooping Prohibition

Forbidden behavior:

```text
inspect future period
change rule
rerun
call it OOS
```

If a result influences design, that sample is no longer untouched.

---

# 154. Model Retraining

Retraining cadence should be strategy-specific.

Possible modes:

```text
fixed schedule
rolling-window
expanding-window
drift-triggered
```

Retraining must be reproducible and must not retroactively alter historical signals.

---

# 155. Live Calibration Drift

If live realized outcomes deviate materially from forecast:

```text
reduce evidence confidence
shrink size
possibly disable model
```

Never compensate for poor calibration by increasing size.

---

# 156. Final Quant Decision Pipeline

Canonical quant flow:

```text
RAW MARKET DATA
      ↓
VALIDATED CAUSAL DATA
      ↓
FORWARD / CARRY STATE
      ↓
CLEAN OPTION QUOTES
      ↓
IV + SURFACE
      ↓
RISK-NEUTRAL Q
      ↓
PHYSICAL P*
      ↓
EVENT / REGIME / LIQUIDITY FEATURES
      ↓
CANDIDATE STRUCTURES
      ↓
PAYOFF DISTRIBUTIONS
      ↓
EXECUTION / HEDGE COSTS
      ↓
EXECUTABLE EDGE
      ↓
UNCERTAINTY ADJUSTMENT
      ↓
PORTFOLIO IMPACT
      ↓
BANKROLL / RUIN CONSTRAINTS
      ↓
CONTRACT QUANTITY
      ↓
TRADE / HEDGE / WAIT / REJECT
```

---

# 157. What Must Remain Unresolved Until Evidence Exists

The following must **not** be frozen numerically now:

```text
risk % by bankroll tier
exact Kelly fraction
exact drawdown thresholds
exact confidence multipliers
exact hedge delta band
exact DTE selection
exact strike delta
exact event entry timing
exact tail-sleeve share
exact minimum executable edge buffer
exact model ensemble weights
```

These are outputs of research and validation, not architecture assumptions.

---

# 158. Required References / Mathematical Foundations

The implementation team should consult primary or standard references for exact formulas and edge cases.

Core areas:

```text
Black-Scholes / Black-76
Breeden-Litzenberger risk-neutral density
Gatheral/Jacquier SVI and static arbitrage
HAR-RV
GARCH family
realized volatility / realized kernels
EVT / generalized Pareto
Kelly criterion
risk-constrained Kelly
CVaR optimization
purged cross-validation
Deflated Sharpe Ratio
Probability of Backtest Overfitting
```

The project should archive exact citations/versions used in the research evidence layer.

---

# 159. Quant Implementation Readiness Checklist

Before implementation of integrated strategy logic:

```text
[ ] Time/annualization conventions frozen
[ ] Black-76 tests pass
[ ] IV solver test grid passes
[ ] Greek finite-difference tests pass
[ ] Realized-volatility estimators verified
[ ] HAR/EWMA/GARCH baselines implemented
[ ] Quote cleaning rules versioned
[ ] Forward inference validated
[ ] Surface arbitrage diagnostics pass
[ ] Q density tests pass
[ ] Physical forecast interface frozen
[ ] Monte Carlo benchmark tests pass
[ ] Cost model interface frozen
[ ] Fill model baseline defined
[ ] Structure optimizer interface frozen
[ ] Hedge optimizer baseline defined
[ ] Bankroll/risk interface frozen
[ ] CVaR/ruin simulator verified
[ ] Walk-forward/OOS framework available
[ ] Trial ledger active
```

---

# 160. Canonical Verdict

The quant specification is considered **architecturally complete enough to begin modular implementation** when:

```text
pricing
IV
Greeks
realized volatility
forecast baselines
surface/Q
physical P
payoff simulation
costs
hedging
bankroll
portfolio risk
validation
```

all have explicit interfaces and mathematical tests.

This document does **not** assert that any OV1 strategy is profitable.

It establishes the mathematical machinery required to test that question without relying on vague intuition.

The final production question remains:

> **Does a candidate structure deliver positive executable expected value under a causally estimated physical distribution, after realistic costs, model uncertainty, portfolio risk, and bankroll survival constraints?**

If the answer is not robustly yes:

```text
NO TRADE
```

That is a valid quant result.

---

# Appendix A — Suggested Reference Equations Quick Sheet

## Black-76

\[
d_1=
\frac{\ln(F/K)+\frac12\sigma^2\tau}
{\sigma\sqrt{\tau}},
\qquad
d_2=d_1-\sigma\sqrt{\tau}
\]

\[
C=D[F\Phi(d_1)-K\Phi(d_2)]
\]

\[
P=D[K\Phi(-d_2)-F\Phi(-d_1)]
\]

## Put-call parity

\[
C-P=D(F-K)
\]

## Realized variance

\[
RV=\sum_i r_i^2
\]

## GARCH(1,1)

\[
\sigma_t^2
=
\omega+\alpha\epsilon_{t-1}^2+\beta\sigma_{t-1}^2
\]

## HAR-RV

\[
RV_{t+1}
=
\beta_0
+
\beta_dRV_t^{(d)}
+
\beta_wRV_t^{(w)}
+
\beta_mRV_t^{(m)}
+
\epsilon_{t+1}
\]

## SVI

\[
w(k)
=
a+b[
\rho(k-m)+\sqrt{(k-m)^2+\sigma^2}
]
\]

## Risk-neutral density

\[
q_T(K)
=
\frac1D
\frac{\partial^2C}{\partial K^2}
\]

## Kelly

\[
f^\star
=
\arg\max_f
E[\log(1+fR)]
\]

## Drawdown

\[
DD_t
=
1-\frac{W_t}{H_t}
\]

## CVaR

\[
CVaR_\alpha
=
E[L\mid L\ge VaR_\alpha]
\]

## Final quantity

\[
q
=
\left\lfloor
\frac{
W f_{final}
}{
L_{unit}
}
\right\rfloor
\]

---

# Appendix B — Model Promotion Matrix

| Model layer | Baseline required | Advanced candidate | Promotion basis |
|---|---|---|---|
| Pricing | Black-76 | richer local-vol/stochastic-vol reference | benchmark accuracy |
| IV | Brent/Newton | specialized rational approximations | stability/speed |
| RV | simple RV | realized kernel | noise robustness |
| Forecast | EWMA/HAR/GARCH | ensemble/ML | locked-OOS economic value |
| Tails | empirical/t | EVT/mixtures | calibration/stability |
| Surface | interpolation + checks | SVI/SSVI | arbitrage/stability |
| P | empirical/parametric | ensemble density | calibration + economic value |
| Q | surface density | richer smoothing | stability |
| Fill | empirical buckets | logistic/ML | shadow fill accuracy |
| Hedge | fixed bands baseline | adaptive optimizer | net P&L after costs |
| Sizing | capped fixed fraction | robust Kelly | growth under ruin constraint |
| Portfolio | Greek caps | CVaR/scenario optimization | stability/capital efficiency |

---

# Appendix C — Forbidden Quant Shortcuts

Do not:

```text
treat IV as objective probability
treat mark as executable price
treat one volatility number as full distribution
assume normal tails without testing
optimize on final OOS
use Sharpe alone
size from win rate alone
infer risk from premium received on short options
ignore funding/basis in delta hedge
ignore uncertainty in Kelly
use single historical path for ruin analysis
compare models using different cost assumptions
hardcode risk because "1% is standard"
```

---

# Appendix D — Definition of Quant Completion

Volume II is fulfilled when the repository can independently demonstrate:

1. analytical benchmark prices and Greeks are correct;
2. implied-volatility inversion is robust;
3. realized-volatility targets are causally computed;
4. baseline volatility forecasts are reproducible;
5. option quotes produce a validated surface and Q distribution;
6. physical distribution forecasts expose uncertainty;
7. every candidate structure can be valued under P;
8. costs and hedge economics reduce theoretical EV to executable EV;
9. bankroll sizing respects uncertainty and ruin constraints;
10. portfolio risks are aggregated;
11. statistical validation prevents obvious overfitting;
12. every mathematical result has deterministic tests or reproducible statistical validation.

Only after these are true should integrated strategy code be considered mathematically specified.

---

**End of OV1 Volume II — Quantitative Mathematics & Model Specification v1.0**
