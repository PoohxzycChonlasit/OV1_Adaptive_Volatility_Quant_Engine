# OV1 — Adaptive Cross-Market Volatility Quant Engine

Personal, owner-operated quantitative options-volatility research/trading system.

> **Current safety state:** research/template only. Live trading is intentionally disabled.

OV1 starts with **BTC options on Deribit**, intraday to roughly seven-day horizons. The economic target is not “predict BTC direction every day”; it is to identify and exploit **volatility/distribution mispricing** after fees, spread, slippage, hedging, funding, liquidity, uncertainty, and portfolio risk.

## Read this first

AI agents and developers should read in this order:

1. `AGENTS.md`
2. `AI_HARNESS.md`
3. `PROJECT_STATUS.md`
4. `docs/canonical/VOLUME_I_CANONICAL_THESIS.md`
5. `docs/canonical/VOLUME_II_QUANTITATIVE_MATHEMATICS.md`
6. `SKILLS.md`, then the relevant `.ai/skills/<skill>/SKILL.md`
7. The task-specific engineering/research document

## Repository shape

```text
OV1_Adaptive_Volatility_Quant_Engine/
├─ src/ov1/                 Python bot/quant template
├─ tests/                   mathematical + safety tests
├─ configs/                 research/paper/live-safe configuration
├─ docs/                    canonical thesis, engineering, research, ops, APIs
├─ .ai/                     AI harness, skills, prompts, routing, context
├─ tools/ai_harness/        context-pack + preflight tooling
├─ scripts/                 Windows/Linux bootstrap and smoke commands
├─ data/                    local data/evidence layout (raw data ignored)
└─ .env                     safe placeholder; contains no credentials
```

## Quick start — Windows PowerShell

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev,research]"
if (!(Test-Path .env)) { Copy-Item .env.example .env }
python tools\ai_harness\preflight.py
python -m unittest discover -s tests -v
python -m ov1 status
python -m ov1 smoke
```

For the isolated, no-order USDT options paper runtime and cross-machine Windows/macOS/Linux setup, see [the cross-machine handoff](docs/ops/CROSS_MACHINE_HANDOFF.md).

Or run:

```powershell
.\scripts\bootstrap_windows.ps1
```

## Environment

Copy/edit `.env` locally. The included `.env` is deliberately safe and blank:

```dotenv
OV1_ENV=research
OV1_LIVE_TRADING_ENABLED=false
OV1_OWNER_LIVE_AUTHORIZED=false
DERIBIT_ENV=test
DERIBIT_CLIENT_ID=
DERIBIT_CLIENT_SECRET=
```

**Never commit real secrets.** `.gitignore` excludes `.env` even though this starter ZIP contains a blank template copy.

## Required APIs

Initial required venue integration:

- **Deribit JSON-RPC HTTP** — reference requests and read-only snapshots.
- **Deribit JSON-RPC WebSocket** — authenticated/private RPC when that phase is implemented.
- **Deribit Event/Public WebSocket stream** — public market subscriptions.

Testnet and production are independent and require separate credentials. Testnet liquidity is not a realistic proxy for production execution. See `docs/api/DERIBIT_API_REQUIREMENTS.md`.

Optional future data providers (macro calendar/news/reference data) are intentionally provider-neutral until research proves a need. Do not hard-wire a paid vendor merely because it exists.

## What is implemented in this template

- project/AI harness and role routing;
- canonical Volume I + II;
- initial Volume III–V operating contracts;
- safe `.env` contract and configuration loader;
- Black-76 reference pricing;
- bounded implied-volatility inversion;
- reference Greeks;
- return/realized-variance helpers;
- EWMA variance baseline;
- payoff utilities;
- drawdown/CVaR utilities;
- deterministic live-safety gate;
- read-only Deribit HTTP public client;
- paper/live-disabled CLI shell;
- unit/safety tests;
- AI skill registry and handoff templates.

## What is *not* implemented yet

- validated volatility surface/Q engine;
- physical `P` production forecast;
- historical dataset and replay engine;
- fill/slippage calibration;
- gamma-hedge optimizer;
- strategy evidence tournament;
- private/order execution;
- live promotion.

Those omissions are deliberate. The canonical thesis requires evidence before those components can control money.

## CLI

```bash
python -m ov1 status
python -m ov1 validate-config
python -m ov1 smoke
python -m ov1 paper --once
```

There is **no functional live-order command** in this starter. Live trading remains blocked until the repository earns that capability.

## Engineering rule

One bounded task → one evidence packet → tests → status/handoff update → atomic commit.

Do not “finish the bot” by filling unresolved research values with guesses.
