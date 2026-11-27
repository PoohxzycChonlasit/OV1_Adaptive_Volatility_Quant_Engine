# ETH_USDC Options paper lifecycle — offline result

Mission: `OV1_ETH_USDC_OPTIONS_PAPER_LIFECYCLE_003`  
Disposition: **IMPLEMENTED / TESTED for controlled fixtures**  
Public cycle: **NOT RUN**  
HEAD: `4e83eff006ba53cd236db75bdb5a23eca3696d4d` on `task/ov1-001-historical-live-readonly-feasibility`

## Authorization and boundaries

The owner authorized local implementation, controlled fixtures, focused regressions, and local evidence through `2026-11-05T00:00:00Z`. The recorded authorization says a new public-data evaluation requires a separate grant. No HTTP/API request, external network access, historical raw-data read, replay-cache access, M033/OOS read, real exchange order, wallet operation, capital use, or Git stage/commit/push occurred. All eight worktree records observed at preflight were preserved; no worktree cleanup was performed.

## Implemented path

- Added a bounded keyless Deribit public GET reader for the exact `ETH_USDC` product path. It permits at most 12 GETs, caps the inventory response at 16 MiB and all response bodies at 20 MiB, defaults to 10-second timeouts with a 30-second maximum, refuses redirects and retries, disables environment proxy discovery, accepts identity encoding only, and records complete response hashes and request/receive timestamps.
- The initial snapshot sequence is six GETs: complete `public/get_instruments(currency=USDC, kind=option, expired=false)`, `public/get_index_price(index_name=eth_usdc)`, selection `public/get_time`, durable candidate freeze, selected `public/get_instrument`, selected `public/get_order_book(depth=5)`, and a post-book `public/get_time`. The freeze includes both complete inventory and index response hashes and is written before the selected option quote is requested.
- The fixed selection rule is `ETH_USDC_LINEAR_CALL_NEAREST_105PCT_EARLIEST_1D_7D_V1`: one active/open linear ETH-underlying, USDC-settled call from the complete inventory, earliest eligible expiry 24 hours through 7 days out, nearest strike at or above 105% of the causal `eth_usdc` index, with deterministic tie-breaking. The paper adapter now rejects tampered rules, missing source hashes, invalid selection thresholds, wrong expiry bounds, and entry indices that differ from the frozen reference.
- The book parser checks option identity/state, timestamp freshness, two-sided sorted depth, tick alignment, and `change_id`. A single REST response is explicitly labeled `UNPROVEN_SINGLE_REST_SNAPSHOT`; it does not prove update continuity.
- Added a one-position Decimal ETH long-call paper adapter on the existing hash-chained journal. Normal strategy mode has no signal and returns `NO_TRADE`. The engineering probe requires both its environment gate and an explicit call. It has a 60-second maximum-hold exit, adverse tick accounting, fee scenario, emergency-stop exit, and conditional OTM/ITM expiry settlement. Expiry settlement details are persisted in the decision receipt and bound to the journal fill hash.
- Mandatory decision/accounting receipts are independent of optional raw-response capture and are written outside the repository. No autonomous paper worker or one-shot CLI was added. `OV1_OPTIONS_PAPER_LIVE_ENABLED` defaults false; directly invoking the adapter remains a deliberate programmatic action, and the probe still requires `OV1_OPTIONS_PAPER_PROBE_ENABLED=true` plus explicit invocation. Real-trading flags remain required false.
- The existing risk authority is used with the fixed 100 USDC paper NAV and 5 USDC cap. `capital_tier=UNKNOWN` is accepted only for `PAPER`; it does not enable LIVE. No borrowing, leverage, or short option is represented.

## Controlled fixture evidence

The fixture entry used 0.1 ETH at a displayed ask of 3.8 USDC/ETH. Premium was 0.38 USDC; one adverse tick added 0.02; the fixture fee assumption was 0.05. Maximum possible loss was 0.45, a separate one-tick reserve was 0.02, and stressed risk load was 0.47 against the 5 USDC cap, leaving 4.53 headroom. The paper journal reconciled cash to 99.55, cost basis to 0.45, fees to 0.05, quantity to 0.1 ETH, and marked equity to 99.85 using a 3.0 USDC/ETH bid.

The exit fixture sold 0.1 ETH at 4.8 USDC/ETH after one adverse tick from a 5.0 bid. Gross proceeds were 0.48, the fixture closing fee was 0.06, final cash was 99.97, realized net P&L was -0.03, total fees were 0.11, and open quantity returned to zero. These are synthetic controlled values, not a market observation.

Separate fixture cases verified OTM worthless expiry and ITM intrinsic settlement, including one conditional delivery fee and no duplicated generated-future fee. They do not establish real settlement or venue fee behavior.

## Verification

Final focused command:

```powershell
$env:PYTHONPATH = 'src'
python -m pytest tests/test_eth_usdc_options_paper_003.py tests/test_eth_usdc_public_cycle_003.py tests/test_paper_round_trip.py tests/test_paper_journal_api.py tests/test_paper_decision_loop.py tests/test_unified_paper_journal_expiry.py tests/test_domain_contracts.py tests/test_risk_numeric_contract.py tests/test_bankroll_risk.py -q
```

**155 tests collected; all passed.** The set covers valid entry and exit, risk and depth rejection, no-signal behavior, stale-book rejection, frozen-selection tampering, restart/duplicate protection, journal reconciliation, expiry accounting, emergency stop, and the fake-opener public-reader bounds. The fake opener makes no network request.

Python compilation passed with `python -m compileall -q` over the changed implementation and test modules. Ruff and mypy were not installed in this checkout; no dependency was installed.

Earlier valid test runs exposed repairable defects and were preserved in session history: initial failures included JSON serialization of tick schedule Decimals, missing fixture zero/test-scale assertions, and expiry data missing from the persisted decision receipt. The final run passed after those repairs. A previous command with a nonexistent `tests/test_risk_authority.py` path stopped before test execution; it is not counted as a test run.

## Readiness and remaining blockers

- `IMPLEMENTED`: yes.
- `TESTED`: yes, 155 focused tests and compilation.
- `OPTIONS_PAPER_LIFECYCLE_VERIFIED`: controlled fixtures only.
- `OPTIONS_PUBLIC_CYCLE_VERIFIED`: no; the separately authorized public evaluation was not run.
- `PAPER_ENGINE_READY`: no.
- `STRATEGY_PAPER_READY`: no independent strategy signal exists; normal mode remains `NO_TRADE`.
- `ALPHA_VALIDATED`: no claim.

No current ETH_USDC market response was inspected. No live quote, actual fee, effective fee tier, contract metadata, fill, or market P&L is claimed. The fee helper currently loads the repository's BTC_USDC truth-pack fee scenario; compatibility with ETH_USDC and owner-effective fees remains unverified. The book continuity state is unproven from a single REST snapshot. No complete real public cycle was observed.

The local `MISSION_RECEIPT.json` still records `IMPLEMENT` attempt 1 as reserved. The matching structured mission-contract file is absent from this mission evidence directory, so the receipt was not rewritten or falsely closed without its hash-matching contract.

## Next authorized step

If the owner wants a real public diagnostic, grant one exact unauthenticated Deribit ETH_USDC observation using the all-instrument inventory and frozen 105%-OTM rule, with a maximum of 12 GETs, 16 MiB inventory bytes, 20 MiB aggregate bytes, a 30-second timeout cap, no redirects/retries, zero paid spend, and no private/account/order access. The selection must be frozen before the selected option quote. Any such run remains a data/paper diagnostic; it does not establish strategy readiness or alpha.
