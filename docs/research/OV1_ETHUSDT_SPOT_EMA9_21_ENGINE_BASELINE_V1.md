# ETHUSDT Spot EMA9/21 Engine Baseline V1

Status: frozen deterministic paper baseline for mission `OV1_PAPER_SPOT_STRATEGY_AND_LIFECYCLE_002`.

This contract defines a paper-only strategy evaluation. It does not establish profitability, Alpha, exchange-fill quality, or eligibility for live trading.

## Signal rules

- Market: Binance ETHUSDT Spot.
- Input: the latest 100 contiguous, completed 5-minute candles. The current incomplete candle is excluded.
- EMA seed: simple moving average over the first `N` closes, followed by recursive EMA with `alpha = 2/(N+1)`.
- Entry: EMA9 crosses above EMA21 between the prior and latest completed candle. The paper buy is simulated from visible public ask depth after that close.
- Exit priority: latest completed close at or below the stop; close at or above the take-profit; opposite EMA9/EMA21 crossover; 12 completed candles held after entry.
- Stop: 1% below modeled entry fill, rounded down to the effective price tick.
- Take-profit: 2% above modeled entry fill, rounded up to the effective price tick.
- Stop and target triggers use candle closes only. The next public visible bid book supplies the modeled exit. A price gap can cause loss beyond the planned stop estimate.
- Position policy: one long position at a time, no leverage, borrowing, short selling, partial exits, or forced trade.

The serialized strategy rules are `STRATEGY_CONTRACT` in `src/ov1/strategies/ethusdt_spot_ema_baseline.py`. Frozen contract SHA-256: `cc5f3b6f6c6baf04dfd08ff2e3b91762435c3aeb77febac8cc013122e4026242`. The runtime report records the same hash before evaluating public data.

## Risk and execution

- Paper NAV: 100 USDT.
- Maximum possible loss cap: 5 USDT per position. For a long spot asset that may fall to zero, the cap applies to the full all-in buy cash debit, including entry fee and modeled adverse slippage.
- Planned stop loss is reported separately and includes modeled exit fee and slippage at the stop price. It is an estimate, not a guaranteed maximum.
- Position notional is raw visible ask notional. Entry fee, entry slippage, estimated stop-exit fee, and estimated stop-exit slippage are reported separately.
- A candidate quantity must satisfy both LOT_SIZE and MARKET_LOT_SIZE, visible depth, cash, minimum-notional market applicability, and the 5 USDT cap. If the minimum valid market buy exceeds the cap, the runtime records `RISK_POLICY_BLOCKED` and submits no order.
- The configured 10 bps taker fee is a public regular-user schedule assumption; the account's tier and discounts are unknown. The 5 bps slippage assumption is fixed and uncalibrated.
- The simulator uses displayed public depth and all-or-none fills. It does not call an exchange order endpoint.

## Public data and limits

The reader uses only unauthenticated GET routes on `data-api.binance.vision`: `exchangeInfo`, `depth`, recent `trades`, `ticker/24hr`, `time`, `avgPrice` only when the effective market minimum-notional filter requires an average-price window, and `klines` at `5m` with `limit=101`. It requires at least 100 complete contiguous candles ending at the latest interval closed by exchange server time.

Hard bounds are seven GET requests, 512 KiB per response, 2 MiB total response bodies, no redirects, no retry, and a 20-second market-data cycle. Optional raw response capture is off by default and is independent of the mandatory hashed paper journal/report.

Binance REST depth provides a `lastUpdateId` but no venue event timestamp or streaming continuity. The latest public trade's age and local request arrivals are freshness proxies only. They do not establish depth sequence continuity.

Official reference material:

- [Binance public market data only](https://developers.binance.com/en/docs/products/spot/faqs/market_data_only)
- [Binance Spot REST market endpoints](https://developers.binance.com/en/docs/catalog/core-trading-spot-trading/api/rest-api/market)
- [Binance Spot symbol filters](https://developers.binance.com/en/docs/products/spot/filters)
- [Binance Spot trading fee schedule](https://www.binance.com/en/fee/trading)

## Runtime gates and recovery

`OV1_PAPER_LIVE_ENABLED=false` remains mandatory. It prevents an enabled autonomous paper-worker mode; this module registers no worker. The explicitly invoked `--once` command still performs one paper evaluation while the flag is false. `OV1_LIVE_TRADING_ENABLED` and `OV1_OWNER_LIVE_AUTHORIZED` must also remain false.

The hash-chained spot journal is persistent under the external data directory. It recovers cash, ETH, cost basis, realized and unrealized P&L, fees, equity, drawdown, emergency-stop state, and the frozen strategy position context. Deterministic candle-cycle and fill-intent IDs suppress duplicate processing. The emergency stop blocks public requests and new paper fills; it does not liquidate an existing position.

## Classification

Fixture entry/exit tests demonstrate deterministic paper accounting only. A public `NO_TRADE` or `RISK_POLICY_BLOCKED` result is valid. Neither outcome is a profitability test.
