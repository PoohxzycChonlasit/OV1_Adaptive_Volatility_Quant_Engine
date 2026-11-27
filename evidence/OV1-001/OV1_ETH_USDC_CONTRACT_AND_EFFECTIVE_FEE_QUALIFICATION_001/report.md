# OV1_ETH_USDC_CONTRACT_AND_EFFECTIVE_FEE_QUALIFICATION_001

**Qualification status:** local inspection and fixture reconciliation **VERIFIED**; ETH-specific contract qualification **NOT CLOSED**.  
**Overall product:** OV1_REAL_MARKET_PAPER_TRADING_MVP remains **NOT CLOSED**.  
**Classification:** synthetic estimates / NON_ALPHA_ENGINEERING_PROBE.

## Result

The existing 0.1 ETH synthetic full-exit fixture reconciles exactly under its saved inputs and the paper fee model. The model uses a 1 ETH-per-contract multiplier, USDC-per-ETH premium prices, the published-standard 3 bps scenario, and a 12.5% option-premium cap. Entry and exit fees, cash, cost basis, realized net P&L, reserves, and risk agree with the prior journal receipt.

The local authoritative truth pack is explicitly BTC Linear USDC Options scoped. Its BTC multiplier and BTC settlement adjudication do not qualify ETH_USDC. The ETH adapter test fixture has API-shaped metadata but is synthetic; no admissible ETH_USDC primary contract observation or retained source body was found locally. ETH contract multiplier, premium denomination as an authoritative contract rule, minimum, tick rules, and delivery convention therefore remain UNKNOWN. The existing official fee-page review is retained only as a reported published schedule snapshot; raw source bytes are absent and account-effective fees remain UNKNOWN.

No source code changed. The new artifacts document the evidence boundary, independently recalculate the fixture, and preserve a bounded fee sensitivity grid. The controlled lifecycle regression suite passed 167 tests. No public or private network requests, exchange orders, M033/OOS reads, capital use, or Git delivery occurred.

## Local contract evidence

| Item | Local evidence | Qualification |
|---|---|---|
| Quantity and multiplier | ETH adapter expects contract_size_eth_per_contract = 1; saved synthetic fixture uses 1 ETH/contract and 0.1 ETH quantity | Model/fixture verified; authoritative ETH contract rule UNKNOWN |
| Premium denomination | Adapter and fixture use USDC per ETH; parser expects ETH base and USDC quote/counter/settlement | Model/fixture verified; authoritative ETH contract rule UNKNOWN |
| Minimum quantity and increment | Fixture uses 0.1 ETH for both minimum and increment | Synthetic fixture only; official ETH values UNKNOWN |
| Tick size | Fixture uses 0.2 USDC/ETH, stepping to 1 above price 50 | Synthetic fixture only; official ETH values UNKNOWN |
| Settlement and delivery | Local product review describes linear USDC mechanics and a 1 BTC multiplier for BTC; no ETH-specific contract mechanics are retained | ETH rule UNKNOWN; this market exit occurs before expiry |

The canonical local truth pack is configs/market_truth/deribit_btc_usdc.yaml, version OV1-DERIBIT-2026-10-07.1, and declares BTC Linear USDC Options as its primary market. Its scope policy prohibits transferring BTC-specific facts to ETH.

## Fee classification

**Official published fees — REPORTED from existing local sources.** The canonical local truth pack records a Standard Options trading rate of 3 bps on underlying-value basis, capped at 12.5% of option premium, with source IDs fees and fees_r1_recheck. Its primary Fees source has a stored response-body SHA-256, but the raw body is not present for independent recomputation; the R1 recheck has no body hash. The separate 2026-10-07 official-page review reports a USDC Linear Options delivery row of 0.015%, capped at 12.5% of option value, but that review did not retain raw source bytes and adjudicates BTC_USDC applicability. The current ETH-specific application of delivery rules is therefore not independently reverified here. No official minimum trading-fee rule is established by the retained evidence.

**Paper modeled fees — VERIFIED as code behavior and fixture arithmetic.** The model uses max(0.0003, instrument taker_commission), capped at 12.5% of premium. It models delivery at 0.00015, capped at 12.5% of intrinsic value, but daily delivery scope is unresolved and delivery is not charged in this pre-expiry exit. The model contains no minimum fee floor or fee rounding step. Its schedule version is a local model label, not an exchange effective date.

**Account-effective fees — UNKNOWN.** Published schedules and synthetic instrument fields do not establish the owner’s tier, discounts, waiver, or effective transaction fee. No private account access was used or requested.

## Fixture reconciliation

The detailed original inputs, Decimal equations, every journal accounting snapshot, order/callback chronology, and fee sensitivity cases are in [reconciliation.json](reconciliation.json). The fixture starts with 100.00 USDC, has a 5.00 USDC aggregate risk cap, and closes with 99.74250 USDC, 0.07750 USDC total modeled fees, −0.25750 USDC realized net P&L, no position, no cost basis, no reserves, and zero aggregate risk. The 0.47 USDC position-risk reserve remains through the pending exit and releases on the full close.

At the exit, the fixture’s 0.1 ETH bid depth supports the entire 0.1 ETH position. Its 2.40 USDC/ETH weighted displayed bid is reduced by the saved 0.20 adverse tick to a 2.20 synthetic estimate. This is a fixture estimate, not a market observation or real fill.

The saved timeline hash matches the previous experiment manifest. This new receipt’s SHA-256 manifest covers its artifacts and the local source/implementation inputs used in the review.

## Exact remaining blocker and next experiment

ETH_USDC primary contract specifications and an attributable ETH instrument-metadata observation are absent from local admissible evidence. A new public read requires a separate bounded owner grant. The minimum useful read-only capture is:

1. Deribit public API documentation for public/get_instrument and one unauthenticated production public metadata response for one currently active ETH_USDC option. If the exact instrument name is not known at capture time, use public/get_instruments filtered to ETH options and non-expired instruments, then capture one selected instrument.
2. The current official [Fees page](https://support.deribit.com/hc/en-us/articles/25944746248989-Fees), preserving the page body and update/effectivity information for option trading and delivery rates, fee bases, caps, minimums, rounding, and tier exceptions.
3. The current official [Linear USDC Options page](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options) and, if needed to resolve product delivery language, the [Contract Introduction Policy](https://support.deribit.com/hc/en-us/articles/25944688876957-Contract-Introduction-Policy), preserving the ETH_USDC-specific multiplier, denomination, quantity/tick, expiry, settlement, and delivery rules.

For the instrument response, retain instrument name/state, base/quote/counter/settlement currencies, index, instrument type, expiry, contract_size, min_trade_amount, tick_size, tick_size_steps, and taker_commission. Limit access to unauthenticated public reads of those official sources; no private endpoint, order, book subscription, or trading permission is needed. Account-effective fees remain UNKNOWN under this boundary.

**Exactly one next product experiment:** OV1_ETH_USDC_PRIMARY_CONTRACT_AND_FEE_SOURCE_CAPTURE_001. Do not broaden into strategy or alpha evaluation.
