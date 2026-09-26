# OV1 — Adaptive Cross-Market Volatility Quant Engine
## Canonical Thesis, Research Specification, Operating Model, Bankroll Theory, and 0→100% Development Plan

**Document status:** Canonical Design Thesis v1.0  
**Project status:** DESIGN / RESEARCH — LIVE TRADING NOT AUTHORIZED  
**Initial venue:** Deribit  
**Initial underlying:** BTC  
**Initial horizon:** Intraday to approximately 7 days  
**Primary trading objective:** Exploit volatility/distribution mispricing with delta-controlled option structures after all realistic costs  
**Deployment model:** Personal, owner-operated production system; not SaaS  
**Capital ladder:** $20 → $100,000+  
**Verified venue facts:** Primary-source checks performed through 2026-09-26  
**Core engineering principles:** Evidence-first, replay-first, fail-closed, runtime-safe, causal-data-only, no forced trading

---

# 0. Executive Thesis

OV1 is not intended to be “a bot that buys calls and puts when volatility is high.” It is a personal quantitative options trading system whose job is to answer five questions in sequence:

1. **What future return/volatility distribution is plausible from the information that was genuinely knowable at decision time?**
2. **What distribution is the options market currently pricing?**
3. **Is there a sufficiently large difference between our forecast and the executable market price after fees, spreads, slippage, hedging, funding, liquidity, and model uncertainty?**
4. **Which option structure expresses that edge most efficiently while respecting the current bankroll, strategy evidence, liquidity, and portfolio risk?**
5. **Should the correct action be trade, hedge, reduce, exit, wait, or do nothing?**

The bot is **not direction-free in the literal sense**. Options always contain exposures. The correct term for the primary design is **delta-controlled volatility exposure**. The system may deliberately keep net delta near a target band while taking gamma, vega, skew, term-structure, or tail exposure.

The intended economic output is:

> **Positive net realized P&L and sustainable compounded capital growth after all real costs and risk, not a cosmetically profitable backtest and not a forced daily-income target.**

A strategy does not graduate because its chart looks good. It graduates only after it survives causal historical replay, executable-price modeling, transaction costs, research-overfitting controls, locked out-of-sample tests, paper/shadow operation, operational-failure testing, and explicit owner authorization.

---

# 1. What OV1 Is

OV1 is a modular quantitative operating system for options volatility trading.

It starts with BTC options on Deribit because crypto provides continuous markets, short expiries, API access, option/futures/perpetual hedging instruments, and sufficient structure to test the complete loop. Later versions may reuse the same core concepts in index, futures-option, equity-option, commodity-option, FX-option, rates-option, and volatility-derivative markets through venue-specific adapters.

The first complete system is deliberately narrow:

| Dimension | Initial scope |
|---|---|
| Venue | Deribit |
| Underlying | BTC |
| Option family | BTC linear USDC options first |
| Trading horizon | Intraday to ~7 days |
| Primary exposure | Volatility/distribution; delta-controlled |
| Live authority | Disabled until promotion gates pass |
| Short naked options | Disabled |
| Martingale / loss chasing | Forbidden |
| Forced trade quota | Forbidden |
| Forced daily profit target | Forbidden |
| AI in critical order/risk path | Forbidden |
| Deployment | Personal owner-operated system |
| Cross-market | Architectural future, not initial implementation |

---

# 2. What OV1 Is Not

OV1 is not:

- a “high IV = buy / low IV = sell” rule;
- a lottery-ticket generator that searches for the cheapest OTM option;
- a fixed $5/$10 position-size bot;
- a system that must trade every day;
- a system that assumes mark price equals executable price;
- a system that sizes with “1% per trade” simply because it is common advice;
- a naked short-strangle income bot;
- an LLM making live buy/sell decisions;
- a SaaS product, public trading platform, signal-selling service, or multi-user brokerage layer;
- a promise that $20 is sufficient to trade every strategy economically;
- a promise of a fixed daily, weekly, or monthly return.

---

# 3. Economic Thesis: How the System Can Make Money

The bot can only make money if it repeatedly acquires exposures for less than their realized economic value, or sells exposures for more than their realized economic cost, **after friction and risk**.

The core sources of potential return are different. They must not be blended into one vague “options edge.”

## 3.1 Long Gamma / Realized-Volatility Edge

The bot buys options when forecast realized movement is sufficiently rich relative to option-implied movement and execution cost.

Conceptually:

```text
Net Long-Gamma Value
≈ realized gamma capture
  + favorable IV repricing
  - theta/carry
  - option spread and fees
  - hedge spread and fees
  - perpetual/futures funding
  - hedge basis error
  - slippage
  - model uncertainty reserve
```

The bot may dynamically hedge delta. If realized price variation is large enough relative to what was paid for the option and relative to hedging friction, long gamma can generate positive P&L without requiring the original direction call to be correct.

## 3.2 Event-Volatility Edge

The bot models scheduled events such as macro releases, crypto-specific events, major expiries, or other known catalysts.

There are two distinct trades:

**Hold-through-event:** buy an option structure only if the modeled event distribution is richer than the market-implied event move after all costs.

**Pre-event IV expansion:** buy volatility before hedging demand reprices IV, then exit before the event if the expected IV expansion has already occurred. This trades the repricing of insurance rather than the event outcome itself.

## 3.3 Volatility-Carry / Short-Vol Edge

The market may sometimes price implied volatility above subsequent realized volatility because option sellers are compensated for taking tail and insurance risk.

OV1 may eventually exploit this only with **defined-risk structures** such as spreads, iron structures, or other capped-loss constructions. Naked short calls, naked short puts, and naked short strangles remain disabled until a separate future governance decision explicitly changes that rule.

The relevant economic question is not “is volatility low?” but:

```text
Is executable implied compensation
sufficiently above expected realized cost
plus tail risk, spread, fees, gap risk,
liquidity risk, and uncertainty?
```

## 3.4 Term-Structure Relative Value

Different expiries can price volatility differently.

The system can compare:

```text
1D vs 3D
3D vs 7D
7D vs later expiries
```

and trade relative richness/cheapness when the relationship is statistically and economically abnormal after execution costs.

The intended profit source is **relative repricing**, not simply a directional market move.

## 3.5 Skew / Smile Relative Value

Out-of-the-money puts, ATM options, and calls can carry different implied volatilities. OV1 can model whether a particular part of the smile/skew is mispriced relative to forecast tail probabilities and the rest of the surface.

This can eventually support risk-defined structures that buy one part of the distribution and sell another.

## 3.6 Tail Convexity

A small allocation may purchase unusually cheap convexity when modeled tail probability is materially above the market-implied price.

This is the family most capable of producing rare multi-x outcomes, but it naturally has a high loss frequency. It must therefore be treated as a **small, separately governed sleeve**, not as the core cashflow engine.

## 3.7 Execution / Structural Edge

A model can also gain economically by avoiding bad execution:

- refusing stale or wide markets;
- using combo execution when advantageous;
- choosing a more liquid strike or expiry with nearly identical exposure;
- optimizing maker/taker behavior;
- choosing a better hedge schedule;
- not trading during operationally poor market states.

Avoiding unnecessary friction is not glamorous, but it can determine whether a theoretical edge survives.

---

# 4. The Central Quant Framework: Physical P vs Market Q

The system separates two concepts.

## 4.1 Physical Distribution `P`

`P` is the system’s estimate of what may actually happen to the underlying over the holding horizon, conditional on information legitimately available at that time.

It should include:

```text
expected variance
realized-volatility dynamics
return distribution
jump probability
upside/downside asymmetry
fat tails
intraday seasonality
event-conditional behavior
regime dependence
volatility-of-volatility
forecast uncertainty
```

The system must not reduce `P` to one number such as “RV = 60%.”

## 4.2 Risk-Neutral Distribution `Q`

`Q` is extracted from executable options prices after data cleaning and surface construction. It reflects market pricing under risk-neutral valuation and therefore embeds risk premia; it is not a literal objective forecast of future outcomes.

## 4.3 Edge

The bot does **not** simply subtract `P - Q`.

It prices candidate option payoffs under its physical predictive distribution, evaluates risk under stress scenarios, then compares those outcomes with **executable** option prices and total trading costs.

A generic long-structure decision can be expressed as:

```text
Executable Edge
=
E_P[future liquidation/settlement payoff]
- executable entry debit
- expected exit cost
- expected hedge cost
- fees
- slippage
- funding/basis cost
- non-fill/adverse-selection penalty
- model-uncertainty reserve
```

A trade is eligible only when executable edge exceeds a strategy-specific required safety buffer.

`EV > 0` by a tiny amount is not enough.

---

# 5. System Invariants

These rules are intended to remain stable unless evidence justifies a formal governance change.

| Invariant | Meaning |
|---|---|
| No forced trade | Zero contracts is a valid and common answer |
| No forced daily return | Opportunity drives activity |
| No martingale | Losing does not increase risk automatically |
| No loss chasing | Recovery is not a valid entry reason |
| No minimum-size override | If minimum executable size exceeds risk authority, reject |
| No mark-price fantasy fills | Backtests use executable assumptions |
| No future information | All features require causal availability timestamps |
| No silent parameter mining | Every research trial is recorded |
| No live LLM decision | LLMs may research/classify, not authorize critical orders |
| No hidden strategy correlation | Portfolio risk is aggregate, not trade-by-trade only |
| No bankroll = exchange balance assumption | Treasury, venue, hedge reserve, and risk capital are distinct |
| No automatic unlock by wealth | Capital tier alone does not authorize a strategy |
| No naked short-vol initially | Defined-risk only for short-vol research |
| Fail closed | Unknown/invalid state produces no new risk |

---

# 6. Bankroll Theory: $20 → $100,000+

Capital tier is an accounting and governance state, **not a promise that the account can economically trade at that level**.

The canonical capital ladder is:

| Tier | Active-capital range | Interpretation |
|---|---:|---|
| T01 | $20–34 | Micro bootstrap |
| T02 | $35–59 | Micro bootstrap |
| T03 | $60–99 | Micro bootstrap |
| T04 | $100–174 | Small long-premium feasibility |
| T05 | $175–299 | Small event/convexity feasibility |
| T06 | $300–499 | Improved contract choice |
| T07 | $500–849 | Improved diversification/granularity |
| T08 | $850–1,499 | Bounded hedge feasibility improves |
| T09 | $1,500–2,499 | Long-gamma sleeve may become practical |
| T10 | $2,500–3,999 | Multi-position research becomes more practical |
| T11 | $4,000–6,499 | Defined-risk short-vol research may become feasible |
| T12 | $6,500–9,999 | Relative-value structures become more practical |
| T13 | $10,000–15,999 | Portfolio allocation becomes meaningful |
| T14 | $16,000–24,999 | Broader skew/term diversification |
| T15 | $25,000–39,999 | Multi-engine portfolio |
| T16 | $40,000–64,999 | Capacity/liquidity-aware scaling |
| T17 | $65,000–99,999 | Advanced portfolio governance |
| T18 | $100,000+ | Large personal-account configuration |

These thresholds are canonical **organizational boundaries**, not evidence-derived optimal breakpoints. They may be revised if real contract granularity or venue economics justify a change.

---

# 7. Three-Tier Governance Model

Every strategy is governed by three separate tier systems.

## 7.1 Capital Tier

How much risk capital is available.

Example:

```text
Capital = $850
Capital Tier = T08
```

## 7.2 Capability Tier

Whether the current venue, contract size, liquidity, reserve capital, margin mode, and runtime can actually support the strategy.

Example:

```text
Long cheap convexity          CAPABLE
ATM straddle                  MAYBE
Delta-hedged gamma            NOT CAPABLE
Defined-risk short vol        NOT CAPABLE
```

## 7.3 Evidence Tier

How much empirical evidence the strategy has earned.

A suggested evidence-state machine is:

```text
E0 IDEA
E1 RESEARCH
E2 HISTORICAL_VALIDATED
E3 LOCKED_OOS_VALIDATED
E4 PAPER_VALIDATED
E5 SHADOW_VALIDATED
E6 TINY_LIVE_ELIGIBLE
E7 SCALED_LIVE_ELIGIBLE
```

A high capital tier does not override low evidence.

Example:

```text
Capital Tier: T13
Strategy Evidence: E1
→ research sizing only; no live authorization
```

---

# 8. Bankroll Accounting

The system must not use a single `balance` variable.

At minimum it tracks:

```text
Total Strategy NAV
Active Trading Capital
Venue Equity
Free Collateral
Locked Option Value
Hedge Reserve
Fee Reserve
Settlement Reserve
Treasury Reserve
Withdrawable Profit
Open Risk
Realized P&L
Unrealized Executable P&L
High-Water Mark
Current Drawdown
```

## 8.1 Total Wealth vs Risk Capital

The owner’s total capital does not equal capital available for a new trade.

Conceptually:

```text
Risk Capital
=
Venue working capital
- hedge reserve
- fee reserve
- settlement/operational reserve
- open risk
- locked requirements
```

Position sizing uses risk capital, not total net worth.

## 8.2 Treasury Layer

As capital grows, all funds should not automatically remain on one venue.

The treasury layer controls:

```text
off-venue reserve
venue working capital
strategy allocation
hedge reserve
fee/settlement buffer
profit lock
withdrawable cash
```

The exact percentages must be evidence- and operations-driven, not invented in advance.

---

# 9. Quant Money Management

The position sizer must be uncertainty-aware.

A conceptual chain is:

```text
Predictive return distribution
        ↓
Uncertainty envelope
        ↓
Worst-plausible / robust EV
        ↓
Risk-constrained growth suggestion
        ↓
Fractional/robust Kelly information
        ↓
Capital-tier ceiling
        ↓
Strategy evidence ceiling
        ↓
Portfolio-risk ceiling
        ↓
Liquidity/capacity ceiling
        ↓
Drawdown governor
        ↓
Execution-quality multiplier
        ↓
Final dollar-risk budget
        ↓
Contract-size quantization
```

Kelly is an input, not the sovereign risk authority.

## 9.1 Contract Quantity

For a candidate structure:

```text
DollarRiskBudget = f(final risk policy, risk capital)

Quantity
=
floor(
    DollarRiskBudget
    /
    RealisticLossPerUnit
)
```

If quantity evaluates to zero:

```text
NO_TRADE_CAPITAL_INFEASIBLE
```

The bot never raises risk merely to meet the exchange’s minimum order size.

## 9.2 Realistic Loss per Unit

For a long option:

```text
premium debit
+ entry fee
+ modeled exit fee
+ spread/slippage reserve
+ optional hedge budget
```

For a defined-risk spread:

```text
maximum structure loss
+ all expected execution costs
+ stress reserve
```

For delta-hedged gamma:

```text
option debit at risk
+ hedge reserve
+ expected hedge fees/slippage
+ basis/funding reserve
```

For future short-vol research, `premium received` is never used as “risk.”

---

# 10. Drawdown Governor and Risk of Ruin

The system should not hardcode final drawdown multipliers before evidence exists.

Instead it must simulate and calibrate:

```text
P(drawdown > X)
P(capital falling below tier floor)
P(ruin)
expected time to recovery
median geometric growth
5th percentile growth
tail CVaR
worst plausible path
```

The drawdown governor then maps current drawdown and strategy-health evidence into reduced risk authority.

A general behavior is:

```text
Healthy state        → normal permitted risk
Moderate drawdown    → shrink
Deep drawdown        → strong shrink
Critical drawdown    → halt new risk / investigation
Model failure        → halt regardless of drawdown
```

Exact thresholds are a research output, not a design assumption.

---

# 11. Cashflow vs Compounding

The trading engine and the owner’s cash-extraction policy are separate.

The trading engine objective is:

> maximize sustainable risk-adjusted geometric growth subject to drawdown, ruin, liquidity, capital, and operational constraints.

The cashflow engine decides when realized profits become withdrawable.

For very small bankrolls, regular withdrawals can delay economic tradability because option contract granularity remains binding. Therefore early capital states should generally be **compound-first**, subject to owner needs, while a mature account may use a formal profit-lock and withdrawal policy.

No strategy is allowed to trade simply because the owner wants a fixed payment on Friday.

---

# 12. Strategy Families

No additional strategy families should be added until the existing set is empirically evaluated.

## S1 — Selective Long Gamma

**Purpose:** buy convexity when expected realized movement exceeds the effective volatility paid.

**Typical structure:** ATM/near-ATM options, often straddle-like exposure.

**Primary risks:** theta, IV contraction, hedge cost, funding, basis error, spread, over-hedging.

**Key decision:** whether incremental gamma capture is expected to exceed carry and hedge friction.

## S2 — Long Straddle / Long Strangle

**Purpose:** buy underpriced movement without requiring a strong direction forecast.

**Straddle:** more expensive, closer sensitivity to smaller moves.

**Strangle:** cheaper, more tail-dependent, usually lower hit rate.

**Primary risks:** premium decay, IV crush, paying too much for known events, poor liquidity.

## S3 — Pre-Event IV Expansion

**Purpose:** profit from increasing demand for optionality before a known event.

**Lifecycle:** enter before anticipated IV expansion and often exit before the release.

**Primary risk:** IV fails to expand, event premium already priced, adverse underlying path, theta.

## S4 — Defined-Risk Short Vol / Carry

**Purpose:** monetize situations where executable implied compensation exceeds expected realized variance plus tail and liquidity costs.

**Allowed research forms:** iron structures, capped spreads, other predefined max-loss structures.

**Forbidden initially:** naked short call, naked short put, naked short strangle.

## S5 — Term-Structure Relative Value

**Purpose:** trade relative richness/cheapness between expiries.

**Primary risks:** event contamination, calendar repricing, execution complexity, leg liquidity, term-structure regime change.

## S6 — Skew / Smile Relative Value

**Purpose:** trade relative pricing of calls, ATM options, and puts.

**Primary risks:** tail-regime shifts, asymmetry, surface-model error, strike liquidity.

## S7 — Tail Convexity

**Purpose:** acquire rare but potentially large convex payoff when tail probability is judged underpriced.

**Governance:** isolated small risk sleeve; frequent premium loss is expected.

**Primary risk:** repeated near-total premium losses before a rare winner arrives.

---

# 13. Market-State Engine

The bot should not think in only “high vol” and “low vol.”

It models a state vector including:

| Domain | Examples |
|---|---|
| Realized volatility | multi-horizon RV, intraday RV, jumps |
| Implied volatility | ATM IV, DVOL, surface level |
| Relative vol | IV–forecast-RV gap |
| Surface | skew, smile, term structure |
| Liquidity | spread, depth, quote age, fill probability |
| Underlying | spot, futures, perpetuals, basis |
| Funding | current/expected funding |
| Flow | volume, OI, change in OI, trade aggressor estimates |
| Gamma context | estimated exposure, expiry concentration |
| Time | hour, weekday/weekend, DTE |
| Event | macro/crypto event windows |
| Runtime | exchange normal/degraded/settlement |
| Portfolio | existing Greeks and correlated exposure |

Liquidity is a state variable, not an afterthought.

Suggested liquidity regimes:

```text
LIQUID
NORMAL
THIN
STRESSED
DISLOCATED
```

Each regime may alter required edge, permitted size, hedge band, order type, and strategy eligibility.

---

# 14. Causal Data Layer

Every data point used in research or trading must carry time semantics.

At minimum:

```text
event_time
published_time
exchange_time
received_time
ingested_time
available_to_strategy_time
```

The strategy may only use information whose `available_to_strategy_time <= decision_time`.

This applies to:

```text
quotes
trades
funding
OI
macro releases
news
event calendars
reference indexes
option marks
surface fits
derived features
```

A timestamped news story edited later cannot silently leak revised information into an earlier backtest.

---

# 15. Versioned Contract Registry

Instrument rules change over time. Backtests must use the rules in force at the historical timestamp.

The registry stores:

```text
instrument_id
venue
underlying
quote_currency
settlement_currency
contract_multiplier
minimum_order_size
tick_size
exercise_style
expiry_time
delivery_method
fee_schedule_version
margin_model_version
effective_from
effective_to
primary_source
source_retrieved_at
```

Historical mechanics must not be overwritten by current mechanics.

---

# 16. Deribit-Specific Current Truth Layer

As of the source checks for this thesis:

- Deribit provides separate test and production API environments and supports WebSocket/HTTP JSON-RPC access.
- Standard options fees are currently listed at 3 bps maker / 3 bps taker, subject to the venue’s option-premium fee cap and account tier.
- All-buy straddles/strangles do not receive the mixed buy/sell combo fee discount.
- BTC linear USDC options list a minimum order size of 0.01 contract.
- Daily settlement occurs at 08:00 UTC; order matching is briefly paused and order actions can be rejected with `settlement_in_progress`.
- From early April 2026, Deribit’s product-specific linear-option documentation describes ITM linear options as first settling into the matching expiry future at the strike, with that future immediately cash-settling into USDC. The system must model the resulting ledger events even though the economic result is cash settlement.
- Standard-margin long options cannot be liquidated, but premium and positive P&L can be locked in the option position rather than freely supporting other instruments.
- Portfolio-margin accounts can liquidate even portfolios consisting only of long options because PM can create leverage.
- Subaccounts are operationally useful for isolating collateral, positions, API keys, and strategy risk.

Because exchange specifications change, none of these facts should be hardcoded without a version/effective date.

---

# 17. Market Truth Layer

The system has one authoritative normalized view of the market.

It ingests:

```text
instrument definitions
best bid/ask
book depth
trades
index price
futures/perpetual prices
funding
open interest
marks
Greeks when supplied
DVOL or related volatility indexes
venue status
account state
```

Raw venue data is retained for replay.

Normalized data is never allowed to silently replace raw data.

---

# 18. Executable Quote Filter

Before building a volatility surface, the bot rejects or discounts quotes that are:

```text
stale
crossed
zero-bid where inappropriate
abnormally wide
outside valid price bounds
too shallow
inconsistent with nearby quotes
affected by venue degradation
too close to expiry for reliable inference
```

The bot must distinguish:

```text
mark
mid
executable buy price
executable sell price
```

The trade engine uses executable economics; mark and mid are analytics only.

---

# 19. Arbitrage-Aware Volatility Surface

The surface engine turns cleaned option prices into a coherent representation across strike and expiry.

Requirements include controls for:

```text
monotonic option prices where required
strike convexity
calendar consistency
reasonable wing behavior
forward consistency
quote uncertainty
bid/ask interval awareness
```

SVI-family methods are a candidate, not a religion. Any method must be evaluated on stability, static-arbitrage properties, short-dated behavior, and out-of-sample usefulness.

The correct order is:

```text
executable data cleaning
→ arbitrage checks/repair
→ surface fit
→ diagnostics
→ risk-neutral density
```

not:

```text
raw mids → pretty surface → trade
```

---

# 20. Physical Distribution Engine

The physical forecast should combine simple and advanced baselines.

Candidate components include:

```text
HAR-type realized-volatility models
GARCH-family models
realized-jump measures
intraday seasonality
event-conditioned distributions
surface-derived information
perpetual/futures state
funding/basis
liquidity regime
flow/OI features
regime state
fat-tail distributions
ensemble forecasts
```

Complexity is accepted only if it produces incremental locked-OOS value over simpler models.

Outputs should include distributional quantities, not merely a point forecast.

---

# 21. Event Engine

The event layer separates deterministic timing from semantic interpretation.

Deterministic components own:

```text
event timestamp
event type
time to event
known schedule
historical-window definition
whether holding through event is permitted
```

AI may assist with:

```text
news categorization
event-cluster labeling
research digestion
contradiction detection
```

AI is not permitted to directly authorize a live order.

For BTC, event categories may include macroeconomic releases, central-bank events, crypto-regulatory events, protocol/exchange events, large expiries, and other predefined categories.

---

# 22. Flow, OI, and Gamma Context

Flow is a feature, not an oracle.

Large call volume does not automatically mean bullish demand because trades may be sells, hedges, calendars, spreads, or inventory management.

The system may estimate:

```text
aggressor side
volume by strike/expiry
OI and OI change
block/large-trade intensity
delta-adjusted flow
gamma concentration
expiry concentration
estimated dealer exposure
```

Dealer gamma exposure must be labeled **model-derived and uncertain**, never treated as exchange ground truth.

---

# 23. Candidate Structure Optimizer

The system does not decide “long vol” and then automatically buy an ATM straddle.

Given a forecast state, it generates feasible structures such as:

```text
ATM straddle
near-ATM straddle
25-delta strangle
10-delta strangle
asymmetric strangle
defined-risk verticals
iron structures
calendars
diagonals
tail structures
```

Each candidate receives:

```text
expected payoff distribution
executable entry cost
exit/hedge cost
Greek profile
stress loss
liquidity score
capital requirement
portfolio interaction
uncertainty penalty
```

The router chooses the best eligible candidate or abstains.

---

# 24. Executable Edge Engine

The project uses three explicit edge states:

```text
THEORETICAL EDGE
COST-ADJUSTED EDGE
EXECUTABLE EDGE
```

Only executable edge may authorize risk.

Example:

```text
Theoretical edge          +8.0%
Fees                      -0.8%
Spread/slippage           -2.2%
Hedge/funding             -1.0%
Non-fill/adverse select   -0.7%
Model uncertainty buffer  -2.1%
--------------------------------
Executable edge           +1.2%
```

If the strategy requires a 2.0% minimum safety buffer:

```text
REJECT — insufficient executable edge
```

---

# 25. Execution Engine

The execution layer is responsible for converting a **validated intent** into exchange orders.

It models:

```text
maker/taker economics
best bid/ask
depth
microprice
quote age
expected fill probability
partial fills
cancel/replace
order timeout
order throttling
rate limits
combo-book availability
synthetic-vs-native combo economics
leg risk
adverse selection
```

Multi-leg structures prefer atomic combo execution when it is economically superior, but combo use is not assumed to be universally optimal.

Every order intent has a durable unique identity so restart/retry cannot silently duplicate exposure.

---

# 26. Hedge Optimizer

Delta hedging must be optimized, not hardcoded.

A hedge decision compares:

```text
benefit:
reduced unwanted delta
preserved intended volatility exposure
possible gamma harvesting

against:

cost:
fee
spread
slippage
funding
basis risk
latency
future re-hedging cost
```

Permitted actions include:

```text
NO_HEDGE
PARTIAL_HEDGE
FULL_TARGET_HEDGE
REDUCE_OPTION_POSITION
EXIT
```

The hedge instrument may be perpetual or future depending on economics and basis.

The bot must explicitly model:

```text
option reference index
hedge instrument price
basis divergence
funding
tracking error
```

A delta-neutral calculation does not imply a perfect hedge.

---

# 27. Position Lifecycle Engine

An option position is a state machine, not “entry + stop-loss + take-profit.”

Suggested lifecycle:

```text
CANDIDATE
APPROVED
ORDERING
PARTIALLY_FILLED
OPEN
HEDGING
DE-RISKING
RUNNER
EXITING
CLOSED
SETTLING
RECONCILED
```

Exit reasons include:

```text
EDGE_GONE
IV_REPRICED
GREEK_LIMIT
TIME_DECAY_UNECONOMIC
EVENT_COMPLETE
LIQUIDITY_DETERIORATION
PORTFOLIO_RISK
DRAWDOWN_LOCK
RUNTIME_DEGRADE
SETTLEMENT_RULE
OWNER_KILL
TARGET_STRUCTURE_COMPLETE
```

A fixed “-20% stop / +50% take-profit” may be tested as a baseline but is not the primary lifecycle philosophy.

---

# 28. Convex Runner

For positively skewed long-option trades, the system may test a rule that recovers part of risk after a large favorable repricing while retaining a smaller residual convex position.

This is not hardcoded as “sell half at +100%.”

The trigger and retained quantity must be evaluated from historical/replay evidence under real order-size constraints.

---

# 29. Portfolio Risk Engine

The bot manages a portfolio, not isolated trades.

It aggregates:

```text
net delta
gamma
vega
theta
skew exposure
term exposure
event exposure
tail loss
liquidity risk
margin usage
funding exposure
basis exposure
```

It also groups trades into correlation clusters:

```text
crypto
US equities
rates/macro
energy
FX
other future markets
```

Four nominal trades can still be one macro bet.

Position sizing therefore uses **incremental portfolio risk**, not only individual trade risk.

---

# 30. Joint Stress Engine

Stress tests must move multiple variables together.

Examples:

```text
spot gap + IV spike + skew twist + spread widening
spot crash + book depth collapse + hedge slippage
spot rally + call-wing repricing + funding jump
event surprise + venue latency + partial fills
expiry pressure + thin liquidity + basis divergence
```

Single-variable “spot ±5%” tests are insufficient.

Stress results feed both eligibility and size.

---

# 31. Accounting and P&L Truth

The bot stores multiple P&L definitions:

```text
Model P&L
Mark P&L
Mid P&L
Executable Liquidation P&L
Realized P&L
Settlement P&L
Fee P&L
Hedge P&L
Funding P&L
```

The risk engine cares especially about **executable liquidation value**: what the portfolio can realistically be closed for now.

Mark-to-model gains do not become spendable risk capital by assumption.

---

# 32. Settlement and Reconciliation

Every expiry/settlement path must produce deterministic accounting.

For the initial Deribit implementation the system must reconcile:

```text
option expiry status
intrinsic value
matching expiry future ledger entry where applicable
future cash settlement
delivery price
delivery fee
realized P&L
account balance delta
position closure
transaction-log entries
```

A position is not “done” until the internal ledger matches venue truth.

---

# 33. Margin Model

Early long-premium research should generally prefer the operational simplicity of standard margin where appropriate.

Important current Deribit mechanics:

```text
Standard Margin:
- bought options cannot be liquidated;
- paid premium and positive P&L can remain locked in the option;
- this can reduce collateral available for hedging.

Portfolio Margin:
- risk is assessed jointly;
- even long-option-only portfolios can be liquidated due to leverage.
```

Margin mode is therefore a strategy decision, not an “advanced account upgrade.”

---

# 34. Research Governance

Research overfitting is a P0 risk.

Every experiment receives:

```text
hypothesis_id
strategy_family
economic rationale
parameters chosen before test
datasets
time range
cost model version
trial number
expected failure modes
acceptance criteria
result
decision
```

The project maintains a durable **trial ledger**.

A bad result is not deleted.

## 34.1 Validation Sequence

A preferred sequence is:

```text
hypothesis
→ sanity test
→ development sample
→ walk-forward / purged validation
→ transaction-cost stress
→ parameter stability
→ locked out-of-sample
→ benchmark comparison
→ paper
→ shadow
→ tiny live eligibility
```

## 34.2 Multiple Testing

When many variants are evaluated, the project should use methods such as:

```text
Deflated Sharpe Ratio
Probability of Backtest Overfitting / CSCV
trial-count accounting
parameter-stability tests
```

These do not “prove” a strategy, but they reduce the risk of promoting a statistical accident.

---

# 35. Benchmark Suite

Every sophisticated model competes against simple baselines under the same executable cost model.

Core benchmarks include:

```text
Cash / no trade
Always buy ATM straddle
Always buy fixed-delta strangle
Simple IV-vs-RV threshold
Simple pre-event entry/exit
Simple weekend short-vol defined-risk variant
Fixed-interval delta hedge
Simple HAR-RV forecast
```

A complex ML model that cannot beat a stable simple baseline does not earn production complexity.

---

# 36. Backtest Rules

Backtests must not:

```text
fill buys at mark
fill sells at mark
assume every quote is tradable
ignore non-fills
ignore minimum quantity
ignore contract-introduction dates
ignore fee-schedule versions
ignore settlement mechanics
ignore funding
ignore partial fills
ignore market downtime
use future/revised event information
silently select only contracts with good later liquidity
```

The test engine must support:

```text
bid/ask
size/depth
quote age
trade prints
fill model
partial fills
non-fill
cancel/replace
latency assumptions
historical contract availability
versioned fees/specs
```

---

# 37. Runtime State Machine

The bot must know whether the venue and its own state are healthy.

Canonical runtime states:

```text
STARTING
SYNCING
NORMAL
DEGRADED
SETTLEMENT
MAINTENANCE
DISCONNECTED
RECOVERING
RECONCILING
HALTED
SHUTTING_DOWN
```

Only explicitly safe states may create new exposure.

A connected WebSocket alone does not equal a healthy trading state.

---

# 38. Fail-Closed Order Safety

Required controls include:

```text
durable order-intent ID
duplicate-order prevention
idempotent retry logic
stale-intent expiry
startup reconciliation
disconnect handling
cancel/replace safety
position reconciliation
self-match protection
max-order-size guard
max-open-risk guard
owner kill switch
strategy kill switch
global kill switch
```

If order/account truth is uncertain:

```text
NO NEW RISK
RECONCILE FIRST
```

---

# 39. Abstention Engine

`NO TRADE` is a first-class result with reason codes.

Canonical reasons include:

```text
NO_EDGE
EDGE_TOO_SMALL
CAPITAL_INFEASIBLE
MIN_SIZE_INFEASIBLE
LIQUIDITY_INFEASIBLE
EXECUTION_TOO_EXPENSIVE
MODEL_UNCERTAIN
SURFACE_INVALID
DATA_STALE
DATA_INCOMPLETE
EVENT_AMBIGUOUS
PORTFOLIO_LIMIT
CORRELATION_LIMIT
DRAWDOWN_LOCK
TREASURY_LIMIT
HEDGE_RESERVE_INSUFFICIENT
SETTLEMENT_WINDOW
RUNTIME_DEGRADED
VENUE_UNAVAILABLE
EVIDENCE_TIER_INSUFFICIENT
STRATEGY_DISABLED
OWNER_HALT
```

This allows later analysis of whether the system is inactive because no edge exists, capital is too small, data is bad, or runtime safety is blocking it.

---

# 40. Observability

The owner should be able to answer at any time:

```text
What is the bot doing?
Why is it doing it?
What does it believe?
What is the risk?
What changed?
Can I close everything?
```

Minimum observability includes:

```text
runtime state
venue connectivity
data freshness
current capital tier
strategy evidence tier
open positions
net Greeks
executable liquidation value
current drawdown
free collateral
hedge reserve
next event
current candidate edges
recent rejects and reasons
order/fill state
last reconciliation
kill-switch status
```

Logs should be machine-readable and human-auditable.

---

# 41. Security

Personal use does not justify weak security.

Requirements:

```text
API keys outside source control
least-privilege scopes
separate test and production credentials
withdrawal authority disabled for trading keys where possible
strategy/subaccount isolation where useful
secret rotation
no secrets in logs
owner confirmation for live promotion
tamper-evident evidence records where practical
```

---

# 42. AI / LLM Boundary

AI may support:

```text
research digestion
paper/document summarization
hypothesis organization
news/event classification
evidence contradiction checks
engineering review
incident triage
```

AI must not directly control:

```text
final live pricing
position size
risk override
order authorization
kill-switch override
settlement accounting
```

Those functions are deterministic/statistical and governed by explicit contracts.

---

# 43. Personal-Use Production Architecture

OV1 should be modular without becoming enterprise theater.

Preferred shape:

```text
OV1
│
├── config/
├── market/
│   ├── deribit/
│   └── future_adapters/
├── contracts/
├── data/
├── surface/
├── distributions/
│   ├── physical_p/
│   └── market_q/
├── features/
│   ├── events/
│   ├── flow/
│   ├── liquidity/
│   └── regimes/
├── strategies/
├── optimizer/
├── hedge/
├── bankroll/
├── portfolio/
├── execution/
├── lifecycle/
├── settlement/
├── accounting/
├── treasury/
├── runtime/
├── replay/
├── research/
├── evidence/
├── operator/
└── tests/
```

Not required:

```text
multi-tenant accounts
billing
subscription management
enterprise SSO
marketing UI
cloud microservice fleet
public API product
```

Required despite personal use:

```text
clean boundaries
replayability
evidence
runtime safety
auditability
safe restart
kill switches
deterministic accounting
```

---

# 44. End-to-End Decision Flow

The complete normal trading loop is:

```text
1. Receive/version venue market truth
2. Validate causal freshness
3. Build executable option quote set
4. Build arbitrage-aware surface
5. Extract market Q
6. Forecast physical P
7. Update event/flow/liquidity/regime state
8. Generate candidate option structures
9. Price candidate payoff distributions
10. Estimate all execution/hedge costs
11. Compute executable edge
12. Apply model-uncertainty reserve
13. Evaluate portfolio impact
14. Evaluate bankroll/capability/evidence permissions
15. Calculate robust risk budget
16. Quantize to valid contracts
17. If zero or unsafe → NO TRADE
18. Risk Authority validates intent
19. Execution Engine places order
20. Reconcile fill
21. Manage hedge policy
22. Monitor edge/lifecycle
23. Reduce/exit/settle
24. Reconcile ledger
25. Store complete evidence
26. Update research/performance statistics
```

---

# 45. Bot Scenario Catalogue

The following table describes major classes of situations the bot must handle.

| Situation | Expected bot behavior |
|---|---|
| Valid strong long-vol edge, liquid market | Size within risk authority; enter best eligible long-vol structure |
| Strong theoretical edge but wide spread | Reject or wait; executable edge controls |
| Strong edge but bankroll too small | `CAPITAL_INFEASIBLE`; no trade |
| Minimum order exceeds allowed risk | `MIN_SIZE_INFEASIBLE`; no risk override |
| No clear edge | No trade |
| IV high before CPI but forecast move lower than implied | Do not automatically buy straddle |
| IV low but forecast distribution materially wider | Long-vol candidate may qualify |
| IV expected to rise before known event | Evaluate pre-event IV strategy |
| Event begins soon and hold-through not approved | Exit according to event contract |
| Long gamma becomes strongly delta-positive | Hedge optimizer evaluates partial/full hedge |
| Hedge cost exceeds benefit | Wait / tolerate delta within approved band |
| Perpetual basis dislocates | Hedge optimizer may change instrument, reduce, or exit |
| Funding spikes | Include funding in hold/hedge economics |
| Option edge vanishes | Exit even if nominal stop not hit |
| Option gains several multiples | Test de-risk/runner logic if allowed by evidence |
| Deep OTM option has huge % upside but terrible fees/spread | Reject |
| Short-vol opportunity found | Only defined-risk candidate permitted |
| Naked short candidate | Reject — strategy disabled |
| Two seemingly independent trades share same macro exposure | Portfolio engine shrinks/rejects incremental risk |
| Account enters drawdown | Drawdown governor reduces permission |
| Strategy calibration deteriorates | Evidence/risk authority shrinks or disables strategy |
| Market becomes thin | Raise required edge / reduce size / stop |
| Quotes stale | No new risk |
| Surface fit invalid | No trade |
| Data missing | Fail closed |
| WebSocket disconnects | Halt new risk; reconcile after recovery |
| Venue settlement begins | Reject new risk; expect venue order errors; resume only after reconciliation |
| API retry occurs after uncertain order response | Query venue truth; never blindly resend |
| Partial multi-leg fill outside combo | Leg-risk policy activates; complete/hedge/abort per contract |
| Combo book available | Compare native combo economics with individual legs |
| Combo book unavailable/deactivated | Re-evaluate feasibility; do not assume synthetic fill |
| Position expires ITM | Settlement engine reproduces venue ledger mechanics |
| Accounting mismatch | Halt new risk until reconciled |
| Venue margin deteriorates unexpectedly | Reduce/exit according to risk contract |
| Portfolio Margin liquidation risk emerges | Fail-safe de-risk; PM not assumed safe for long-only options |
| Owner presses kill switch | Cancel eligible orders, stop new exposure, execute configured safe-close policy |
| System restarts with open positions | Startup reconciliation before any new order |
| Research strategy looks exceptional after many trials | Apply multiple-testing / overfit controls |
| Locked OOS fails | Reject promotion |
| Paper succeeds but execution assumptions differ | Extend paper/shadow; do not promote |
| Tiny live differs materially from paper | Demote; investigate execution/model gap |
| Capital crosses next tier | No automatic strategy unlock; promotion gates still apply |
| Capital falls below tier | Capital tier demotes; risk recalculates |
| Owner withdraws cash | Recompute risk capital before next trade |
| Exchange fee schedule changes | Version registry; re-evaluate expected edge |
| Contract spec changes | Freeze historical version; adapt current runtime before trading |
| Market expands to another venue | Build adapter after BTC/Deribit loop is stable |

This catalogue is intentionally broad but cannot literally enumerate every market path. Unknown states must default to no new risk.

---

# 46. Advantages

| Advantage | Why it matters |
|---|---|
| Does not require constant directional accuracy | Edge can come from volatility, skew, term, or convexity |
| Bounded-loss long-premium families | Maximum debit risk is understandable |
| Supports rare convex upside | Tail sleeve can preserve positive skew |
| Quantitative sizing | Size responds to evidence, uncertainty, capital, and portfolio state |
| Can abstain | Avoids forcing trades in bad markets |
| Replayable research | Reduces self-deception |
| Cost-aware | Focuses on net rather than gross edge |
| Cross-market theory | Core volatility concepts can later port to index/futures-option markets |
| Personal-use focus | Avoids SaaS complexity |
| Fail-closed runtime | Operational uncertainty does not automatically become market risk |

---

# 47. Disadvantages and Structural Risks

| Disadvantage | Consequence |
|---|---|
| Options data is complex | Surface and execution errors can create false edge |
| Small bankroll granularity | $20–$100 may frequently be economically unable to trade |
| Long premium suffers theta | Being right about “volatility” can still lose money |
| Short vol has negative skew | Defined risk helps but does not remove clustered losses |
| Gamma hedging is friction-sensitive | Too much hedging can destroy edge |
| Liquidity can disappear | Executable P&L may differ sharply from marks |
| Model uncertainty | Small forecasting errors can reverse EV |
| Backtest overfitting | Many strategy variants create false discoveries |
| Venue/counterparty risk | Profit can be affected by non-strategy events |
| Cross-market portability is incomplete | Each venue needs contract/margin/settlement adapters |
| Operational complexity | Safe order/reconciliation logic is substantial |
| No guaranteed cashflow | Good systems may have inactive or losing periods |

---

# 48. Why $20 Is an Experiment, Not a Promise

A $20 starting bankroll is accepted as T01, but the system must be willing to remain observe/paper-only when real option granularity and friction make valid risk sizing impossible.

The wrong behavior is:

```text
Allowed risk = $0.50
Cheapest feasible option = $3.00
→ “just risk $3 because the account is small”
```

The correct behavior is:

```text
$3.00 > permitted risk
→ NO TRADE
```

Capital scarcity is not alpha.

---

# 49. 0% → 100% Project Roadmap

“100%” means **production-capable personal system that has satisfied its promotion contract for approved live strategies**. It does not mean guaranteed profitability.

| Completion band | Phase | Deliverable | Gate |
|---:|---|---|---|
| 0–5% | Thesis freeze | Canonical economic/risk contract | No contradictions |
| 5–10% | Venue truth | Versioned Deribit product/account/fee/settlement truth | Primary-source verified |
| 10–15% | Research governance | Hypothesis registry, trial ledger, OOS protocol | Reproducible |
| 15–22% | Raw market capture | Options/futures/perp/orderbook/event capture | Causal + durable |
| 22–30% | Contract/data normalization | Instrument registry, time contracts, data QA | Replay exactness |
| 30–38% | Executable surface | Clean quote set, surface, Q density | Arbitrage/data diagnostics pass |
| 38–46% | Physical distribution P | Baselines + ensemble forecasts | Walk-forward baseline value |
| 46–54% | Cost/fill simulator | Fee/spread/slippage/non-fill/combo model | Historical realism tests |
| 54–61% | Strategy tournament | S1–S7 evaluated under identical methodology | Multiple-testing controlled |
| 61–68% | Bankroll/risk | robust sizing, ruin simulation, drawdown governor | Stress and Monte Carlo pass |
| 68–74% | Hedge optimizer | funding/basis-aware hedge policy | Net-of-cost improvement |
| 74–80% | Lifecycle/accounting | state machine, settlement, reconciliation | Ledger exactness |
| 80–85% | Runtime safety | restart, disconnect, settlement, kill switches | Fault-injection pass |
| 85–90% | Paper trading | live market data, simulated execution | Stable performance/operations |
| 90–94% | Shadow validation | compare simulated decisions with real executable markets | No material model gap |
| 94–97% | Tiny-live eligibility | owner-approved bounded strategy only | All live gates pass |
| 97–99% | Tiny-live evidence | real fills, real reconciliation, real costs | No unresolved incidents |
| 99–100% | Scaled production eligibility | evidence-based gradual scaling | Continuous promotion governance |

Progress is gate-based, not calendar-based.

---

# 50. Phase Deliverables in Detail

## Phase 0 — Canonical Contract

Deliverables:

```text
economic objective
non-objectives
risk invariants
bankroll semantics
strategy taxonomy
live-blocking rules
source-of-truth hierarchy
```

Success means two independent reviewers can describe the same system without contradictory assumptions.

## Phase 1 — Deribit Truth Pack

Capture and version:

```text
instrument specs
fees
minimum quantities
tick sizes
expiry rules
settlement
margin
subaccounts
API environments
rate limits
venue runtime states
```

No trading code before this pack is internally coherent.

## Phase 2 — Research Governance

Build:

```text
hypothesis registry
trial ledger
dataset identity
parameter preregistration
OOS lock
benchmark registry
promotion record
```

## Phase 3 — Data Capture

Capture immutable raw data with checksums and causal timestamps.

The system must recover cleanly from interruption and know where gaps exist.

## Phase 4 — Surface / Q

Produce stable surfaces and densities with diagnostics and invalid-state rejection.

## Phase 5 — Physical P

Start with simple baselines. Add complexity only when it improves locked-OOS economics.

## Phase 6 — Execution Simulator

No strategy result is trusted until it survives realistic prices, fills, fees, and timing.

## Phase 7 — Strategy Tournament

S1–S7 compete under the same cost model and research protocol.

Promotion is strategy-specific.

## Phase 8 — Bankroll / Portfolio

Build robust sizing, drawdown/ruin analysis, treasury semantics, and portfolio aggregation.

## Phase 9 — Hedge Optimizer

Optimize hedge bands and instruments under costs, not idealized delta-neutral mathematics.

## Phase 10 — Lifecycle / Accounting

Make every position replayable from intent to final ledger.

## Phase 11 — Runtime Safety

Fault injection:

```text
disconnect
stale feed
venue reject
partial fill
process restart
clock drift
settlement
API timeout
duplicate retry
account mismatch
```

## Phase 12 — Paper

Run continuously with real market data but no live orders.

## Phase 13 — Shadow

Evaluate whether predicted executable fills and live-book reality agree.

## Phase 14 — Tiny Live

Only owner-authorized strategies with explicit risk caps and kill switches.

## Phase 15 — Scale

Increase risk only after empirical live execution and strategy evidence support it.

---

# 51. User Operating Procedure

## Before Session

The owner checks:

```text
runtime state
data freshness
venue connectivity
strategy enablement
capital tier
evidence tier
open risk
free collateral
hedge reserve
event calendar
kill switches
```

## During Session

The bot operates autonomously within its authority.

The owner should not manually force an order merely because the bot has been inactive.

## When a Candidate Appears

The operator view should explain:

```text
strategy family
structure
expiry/strikes
physical forecast
market-implied state
executable edge
expected costs
risk budget
quantity
portfolio effect
rejection alternatives
```

## When a Position Is Open

The operator view shows:

```text
entry thesis
current thesis
executable P&L
Greeks
delta target
hedge state
next decision trigger
time-to-expiry
event exposure
risk state
```

## On Incident

The system stops increasing risk, records the incident, reconciles market/account truth, and only resumes after the relevant gate passes.

## End of Session / Shutdown

A graceful shutdown must:

```text
stop new intents
resolve/cancel eligible outstanding orders
persist state
reconcile positions
checkpoint evidence
confirm whether risk remains open
```

Shutdown must not imply automatic forced closure unless the owner’s shutdown policy says so.

---

# 52. Money-Making Lifecycle

The economic “factory” is:

```text
MARKET DATA
    ↓
ESTIMATE WHAT MAY HAPPEN (P)
    ↓
ESTIMATE WHAT MARKET PRICES (Q)
    ↓
FIND MATERIAL MISPRICING
    ↓
CHOOSE BEST STRUCTURE
    ↓
PRICE REAL COST OF ENTERING/HEDGING/EXITING
    ↓
REJECT MOST WEAK OPPORTUNITIES
    ↓
SIZE SURVIVABLY
    ↓
EXECUTE
    ↓
MANAGE DELTA / VOL / TIME / LIQUIDITY
    ↓
EXIT OR SETTLE
    ↓
REALIZED NET P&L
    ↓
UPDATE CAPITAL / EVIDENCE
    ↓
COMPOUND OR LOCK PROFIT
```

The final product is not “a signal.” It is **net realized economic value**.

If the system cannot produce positive net expectancy after all costs and uncertainty, the correct production output is **no strategy promotion**.

---

# 53. Promotion and Demotion

Promotion is intentionally slower than demotion.

A strategy may be promoted only when all required gates pass:

```text
economic rationale coherent
data causal and complete
historical implementation reproducible
cost model realistic
parameter sensitivity acceptable
multiple-testing controls acceptable
locked OOS acceptable
paper execution acceptable
risk/ruin acceptable
runtime safe
accounting reconciles
owner authorization present
```

Demotion can occur immediately after:

```text
drawdown breach
calibration failure
execution degradation
liquidity regime failure
accounting mismatch
runtime incident
venue-rule change
evidence contradiction
```

Capital growth alone never forces promotion.

---

# 54. Cross-Market Expansion

The theory is portable, but implementation is venue-specific.

Potential future markets:

| Market | Possible use |
|---|---|
| SPX / XSP | index volatility, events, gamma, skew |
| CME Micro E-mini options | S&P/Nasdaq volatility with futures ecosystem |
| Single-stock options | earnings/event volatility |
| Energy options | inventory/OPEC/geopolitical volatility |
| Gold/metals options | macro/rates/USD volatility |
| FX options | central-bank and macro volatility |
| Rates options | macro/rates-volatility strategies |
| Eurex index options | European index volatility |
| VIX derivatives | volatility-of-volatility / term structure, separate specialist adapter |

Cross-market implementation should begin only after the complete Deribit BTC loop is stable.

The second venue is used to discover which abstractions are genuinely universal. The project should not prematurely build a giant generic derivatives framework.

---

# 55. Shared Core vs Market Adapter

| Shared core | Venue/market adapter |
|---|---|
| Bankroll semantics | Contract multiplier |
| Evidence tiers | Tick/minimum order |
| Research governance | Exercise/settlement |
| Strategy interface | Fee schedule |
| Portfolio Greeks | Margin system |
| Surface interface | Trading hours |
| Distribution framework | Corporate actions |
| Executable-edge framework | Venue order types |
| Drawdown/ruin | Event calendar specifics |
| Replay contract | API protocol |
| Runtime safety principles | Exchange maintenance behavior |

---

# 56. Current Known Constraints of Traditional Markets

Future expansion must account for important differences.

Examples:

```text
SPX:
European exercise, cash settlement, broad index exposure.

XSP:
smaller SPX-style index option.

CME Micro E-mini options:
European-style, financially settled; futures-market ecosystem.

US single-stock/ETF options:
often American exercise; early assignment/dividend/corporate-action risk.

Commodity/FX/rates:
different event structure, term structure, trading hours, and hedging instruments.
```

Therefore a BTC model must not simply be retrained and assumed valid everywhere.

---

# 57. Definition of Success

The project succeeds at the system level when:

```text
market/account truth is deterministic
all data is causal
research is reproducible
surface/P/Q construction is validated
costs/fills are realistic
risk sizing survives uncertainty
orders are idempotent and safe
settlement/accounting reconciles
failure states are fail-closed
approved strategies show positive net evidence
live promotion is explicit and reversible
```

The strategy level succeeds only when positive expectancy survives real costs and locked validation.

---

# 58. Definition of Failure

The project fails if any of these remain true:

```text
profit exists only at mark/mid prices
result vanishes after fees/slippage
strategy requires over-sized minimum orders
edge depends on future/revised information
performance comes from parameter mining
drawdown/ruin is unacceptable
hedge cost removes gamma value
execution does not complete reliably
accounting cannot reconcile exchange truth
bot creates duplicate/unknown orders
owner cannot halt risk safely
strategy only works by forcing daily activity
```

A failed strategy is not a failed project if research governance rejects it before capital is harmed.

---

# 59. Open Research Questions

These are deliberately unresolved.

| Question | Why unresolved |
|---|---|
| Which S1–S7 strategy has best current net expectancy? | Requires data/replay |
| Exact risk fraction per tier | Must come from strategy distribution and ruin model |
| Optimal hedge band | Depends on gamma, cost, funding, liquidity |
| Best DTE range | Empirical |
| Best strike/delta selection | Empirical |
| Best event timing | Empirical |
| Tail sleeve size | Requires survival simulation |
| Profit withdrawal policy | Depends on capital, edge, owner objective |
| Standard vs portfolio margin by strategy | Needs operational/capital-efficiency proof |
| When $20 becomes live-economically feasible | Depends on actual option prices/fees/liquidity |
| Whether ML adds value over simple RV models | Must beat baselines |
| When to expand beyond BTC | Only after complete-loop evidence |

These questions must remain open rather than being filled with false precision.

---

# 60. Recommended Learning / Research Course

The owner should understand enough of the system to interpret risk and challenge model output.

| Module | Topic |
|---|---|
| 1 | Calls, puts, strike, expiry, moneyness, intrinsic/extrinsic value |
| 2 | Delta, gamma, theta, vega |
| 3 | Realized vs implied volatility |
| 4 | Smile, skew, term structure |
| 5 | Straddle, strangle, spreads, iron structures |
| 6 | Delta hedging / gamma scalping |
| 7 | Event volatility and IV crush |
| 8 | Volatility risk premium |
| 9 | Risk-neutral vs physical distribution |
| 10 | Order books, bid/ask, slippage, combo execution |
| 11 | Bankroll theory, Kelly, drawdown, risk of ruin |
| 12 | Backtest overfitting and locked OOS |
| 13 | Portfolio Greeks and correlation |
| 14 | Deribit margin, settlement, fees, API/runtime |
| 15 | Reading OV1 evidence and operating the bot |

The bot should never rely on the owner memorizing every Greek, but the owner should be able to understand why risk is being accepted.

---

# 61. Verification Checklist Before Any Live Order

A live-authorized strategy must be able to answer “yes” to all applicable items:

```text
[ ] Product/fee/margin specs are current and versioned
[ ] Venue/account identity is verified
[ ] Data feed is healthy and causal
[ ] Surface diagnostics pass
[ ] P forecast is valid for this horizon/regime
[ ] Executable edge exceeds required buffer
[ ] Strategy evidence tier permits live operation
[ ] Capital tier permits minimum economic size
[ ] Liquidity permits expected entry and exit
[ ] Hedge reserve is sufficient
[ ] Portfolio limits pass
[ ] Drawdown governor permits risk
[ ] Runtime is NORMAL
[ ] No settlement/maintenance blocker
[ ] Order identity is unique
[ ] Kill switches are operational
[ ] Owner live authorization is active
```

Any failed required check produces no new risk.

---

# 62. Canonical No-Trade Philosophy

A good OV1 may spend long periods doing nothing.

That is not wasted time.

For a small bankroll, inactivity can be the economically optimal decision because:

```text
fees too large
spread too wide
minimum size too large
IV too expensive
expected move too small
uncertainty too high
event already priced
hedge friction too large
portfolio already exposed
```

The bot is judged on capital efficiency and survival, not order count.

---

# 63. Canonical Personal-Production Philosophy

“Production quality” for this project means:

```text
correct
auditable
replayable
safe
restartable
deterministic where it matters
evidence-backed
maintainable by one owner with AI assistance
```

It does **not** mean:

```text
enterprise sales features
cloud scale for thousands of users
beautiful marketing UI
feature breadth before correctness
```

---

# 64. Current Verdict

```text
THESIS                         PASS
PERSONAL-USE PRODUCT SHAPE      PASS
VOLATILITY/DISTRIBUTION FOCUS   PASS
BANKROLL LADDER                 PASS WITH EMPIRICAL CALIBRATION REQUIRED
CAPITAL/CAPABILITY/EVIDENCE     PASS
STRATEGY TAXONOMY               PASS — STOP ADDING FAMILIES FOR NOW
P/Q FRAMEWORK                   DESIGN ACCEPTED, IMPLEMENTATION UNPROVEN
SURFACE ENGINE                  REQUIRED / NOT YET PROVEN
EXECUTION REALISM               REQUIRED / NOT YET PROVEN
HEDGE OPTIMIZER                 REQUIRED / NOT YET PROVEN
BANKROLL SIZING                 THEORY ACCEPTED / PARAMETERS UNPROVEN
RESEARCH GOVERNANCE             REQUIRED P0
RUNTIME SAFETY                  REQUIRED P0
SETTLEMENT/ACCOUNTING           REQUIRED P0
TREASURY                        REQUIRED
CROSS-MARKET                    FUTURE
LIVE                            BLOCKED
```

The current architecture is sufficiently coherent to begin formal implementation planning, but **not** sufficiently evidenced to authorize real-money autonomous trading.

---

# 65. Canonical Next Work

The next work should remain design/evidence-first:

```text
OV1-000A  Canonical Economic & Risk Contract
OV1-000B  Versioned Deribit Market/Account Truth
OV1-000C  Research Governance + Trial Ledger
OV1-000D  Causal Market Data + Executable Surface
OV1-000E  Physical P / Market Q Contract
OV1-000F  Cost / Fill / Hedge Model
OV1-000G  Bankroll / Treasury / Risk-of-Ruin Model
OV1-001   Historical + live read-only feasibility proof
OV1-002   Strategy tournament
OV1-003   Paper runtime
OV1-004   Shadow execution validation
OV1-005   Tiny-live promotion package
```

No new strategy family should interrupt this critical path unless a documented requirement cannot be satisfied by S1–S7.

---

# 66. Source Hierarchy

When sources conflict, prefer:

```text
1. Current product-specific venue specification
2. Current venue API documentation
3. Current venue account/margin/fee documentation
4. Exchange notices with effective dates
5. Peer-reviewed / established quantitative research
6. Reputable institutional educational material
7. Third-party analysis
8. Videos/social posts as intuition only
```

A YouTube explanation can inspire a hypothesis. It cannot override exchange specifications or reproducible evidence.

---

# 67. Primary References Used for the Canonical Design

**Deribit**

1. Linear USDC Options — current contract mechanics, minimum order, settlement process:  
   https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options

2. Fees — option fee schedule, premium caps, combo fee treatment:  
   https://support.deribit.com/hc/en-us/articles/25944746248989-Fees

3. Combo Books — atomic multi-leg execution and leg-risk reduction:  
   https://support.deribit.com/hc/en-us/articles/31424954956061-Combo-Books

4. Settlement — daily 08:00 UTC process and `settlement_in_progress` behavior:  
   https://support.deribit.com/hc/en-us/articles/29734325712413-Settlement

5. Portfolio Margin — portfolio stress-margin behavior and long-option liquidation caveat:  
   https://support.deribit.com/hc/en-us/articles/25944756247837-Portfolio-Margin

6. Liquidations — standard-margin long-option behavior and liquidation mechanics:  
   https://support.deribit.com/hc/en-us/articles/25944769313309-Liquidations

7. Subaccounts — isolated collateral, positions, API keys, rate limits:  
   https://support.deribit.com/hc/en-us/articles/25944616386973-Subaccounts

8. Deribit API — test and production environments:  
   https://docs.deribit.com/index.html

9. Insurance Fund — venue bankruptcy/negative-equity backstop mechanics:  
   https://support.deribit.com/hc/en-us/articles/25944777576477-Insurance-Fund

**Cross-market references**

10. Cboe SPX options — European exercise, cash settlement, flexible expirations:  
    https://www.cboe.com/tradable-products/sp-500/spx-options

11. Cboe XSP options — smaller S&P 500 index-option format:  
    https://www.cboe.com/en/tradable-products/sp-500/xsp-options/

12. CME Micro E-mini option expiration/settlement:  
    https://www.cmegroup.com/education/courses/micro-e-mini-options/understanding-listings-and-expirations

**Risk / research methodology**

13. Busseti, Ryu, Boyd — Risk-Constrained Kelly Gambling:  
    https://www.web.stanford.edu/~boyd/papers/kelly.html

14. Bailey & López de Prado — Deflated Sharpe Ratio:  
    https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2460551

15. Bailey, Borwein, López de Prado, Zhu — Probability of Backtest Overfitting:  
    https://papers.ssrn.com/sol3/Papers.cfm?abstract_id=2326253

These references support architecture and methodology. They do not guarantee that any strategy will be profitable.

---

# 68. Final Thesis

OV1 should be built as a **personal adaptive volatility portfolio engine**, not as a simplistic options signal bot.

Its long-term advantage, if one exists, should come from the combination of:

```text
better causal market truth
+ disciplined volatility/distribution modeling
+ executable rather than theoretical pricing
+ intelligent structure selection
+ friction-aware hedging
+ uncertainty-aware bankroll sizing
+ strict abstention
+ research-overfitting controls
+ runtime/accounting correctness
+ gradual evidence-based promotion
```

The system’s most important action will often be **not trading**.

When it does trade, the order size must be the consequence of measurable edge, uncertainty, liquidity, portfolio context, bankroll, and survival constraints — never a desired dollar profit.

The project begins at $20 because that is the chosen bootstrap state. It scales toward $100,000+ only when both capital and evidence permit it. At every tier, survival and evidence outrank activity.

The system reaches “100%” only when the entire chain from market truth to realized reconciled P&L is verified and live promotion is earned. Profit remains an empirical outcome, not an architectural assumption.

---

**End of Canonical Thesis v1.0**
