# OV1-RUNTIME-VERTICAL-SLICE-001 — Pre-coding inventory and plan

**Status:** Plan recorded before runtime implementation. 000E remains `OV1-000E_MINIMUM_VIABLE_QP_STACK_IMPLEMENTED_AWAITING_INDEPENDENT_AUDIT_001`; its outputs remain research-only.

## Objective and reason

Build the smallest practical single-machine runtime that starts through one command, presents a local Web Control Center, polls only public Deribit test-market data, persists operational state, and always reports `NO_TRADE` in no-order mode. This gives the owner a bounded operational slice without treating the un-audited Q/P work as trading authority.

## Current runtime model

`src/ov1/runtime/state_machine.py` contains a small `RuntimeMachine` around the domain `RuntimeState`. Its `transition` method accepts any state, and `can_create_new_live_risk` only returns true for `NORMAL`. `src/ov1/runtime/guards.py` keeps live permission closed because flags/receipt are absent and the private adapter is not implemented. There is no runtime supervisor, worker lifecycle, restart handling, or durable runtime snapshot.

## Current CLI

`src/ov1/cli.py` exposes `status`, `validate-config`, `smoke`, a one-cycle paper template, research governance, and bounded data capture/replay commands. It has no long-running owner command. The installed `ov1` entry point targets this CLI; the vertical slice will add `python -m ov1.runtime` and root launch scripts that use that same entry point.

## Current state models

The existing domain `RuntimeState` in `src/ov1/domain/enums.py` serves risk assessments and includes `STARTING`, `SYNCING`, `NORMAL`, `DEGRADED`, and order-oriented states. It does not model the requested owner-control lifecycle and its risk meaning should not be changed for this slice. Add a separate small runtime lifecycle (`STOPPED`, `STARTING`, `RUNNING`, `PAUSED`, `STOPPING`, `DEGRADED`) with checked transitions. Emergency stop is a durable latch that prevents subsequent starts.

## Current persistence

No runtime database/store exists. Raw and normalized market sessions use the integrity-checked, content-addressed files under `src/ov1/market/storage.py`; that data-capture store is not an operational state store. SQLite is in the Python standard library. Put the runtime database under ignored `data/evidence/runtime/` so local operational data persists across restarts without entering source control.

## Current API

There is no HTTP control API. `src/ov1/market/deribit/public_http.py` is a reusable JSON-RPC client with an explicit public-read allowlist. Add a standard-library HTTP server bound only to `127.0.0.1`, with same-origin checks on control requests and no order/private routes.

## Current web

No web application or static control page exists. Add a small dependency-free HTML/JavaScript status page served by the local API. It will display persisted and observed runtime fields and expose only lifecycle controls. It will not contain strategy logic or call Deribit.

## Current telemetry

No runtime heartbeat, uptime, polling freshness, poll recovery, gap count, last-evaluation, or recent-error telemetry is persisted. Public capture records venue and local event times, but its current Deribit capture path is deliberately bounded to 120 seconds and has fixed production endpoints; it is not an owner runtime worker. Use a conservative stateless test-environment index poll. Since HTTP polling has no persistent socket, report reconnect count as not applicable and persist actual poll errors and observed freshness gaps instead.

## Reusable components

- The no-order runtime settings reader reads only non-secret process settings and does not open .env or read credential variables. Runtime startup rejects non-test environment selection, enabled live flags, and any public endpoint outside the Deribit Test HTTP URL.
- `DeribitPublicHTTP` provides allowlisted unauthenticated `public/get_index_price` requests.
- `configs/base.yaml` and `configs/research.yaml` can be hashed into a visible active-config version.
- Existing market-capture validation and pilot evidence remain available for offline/data-contract checks; the owner runtime does not reinterpret those pilots as current feed data.
- The existing live gate remains closed. No Q/P entry point is used to create trading or execution actions.

## Minimum vertical slice

One Python process starts the supervisor and loopback control API, then starts the no-order runtime. The supervisor validates safety settings, restores its last SQLite snapshot, fetches public BTC/USDC index data, and records a research-only model evaluation with `NO_TRADE` and a fixed insufficiency reason. It polls at a bounded interval, updates heartbeat/freshness, and records failures/gaps. Pause keeps health and market-data polling visible while suppressing evaluations. Stop joins the worker and persists `STOPPED`; restart performs stop then start; emergency stop persists a latch that blocks future starts. The browser can inspect status/health/errors and issue lifecycle controls. Ctrl+C shuts down cleanly.

## Files to touch

- Add `src/ov1/runtime/supervisor.py`, `src/ov1/runtime/store.py`, `src/ov1/runtime/control_api.py`, and `src/ov1/runtime/__main__.py`.
- Add a packaged `src/ov1/runtime/control_center.html` and its package-data declaration in `pyproject.toml`.
- Add root `run.bat` and `run.sh`, both invoking `python -m ov1.runtime` (using the project virtual environment when present).
- Add focused supervisor/store/API tests with injected offline public-data sources.
- Add one bounded smoke command/path that exercises a real public test read when available and deterministic injected data when offline; it must never invoke private methods.
- Add durable smoke evidence and an owner 4-hour run contract only after smoke succeeds; update `PROJECT_STATUS.md`, `HANDOFF.md`, and `MANIFEST_SHA256.json` at completion.

## Risks and failure modes

- The public test endpoint may be unavailable; the runtime must become `DEGRADED`, retain the failure, retry at a bounded interval, and keep order authority absent.
- A malformed or non-finite index response must fail closed and never be displayed as a valid sample.
- Control requests must remain loopback-only and same-origin; bind to `127.0.0.1`, reject unexpected `Host`/`Origin`, and expose no CORS or order route.
- SQLite write/restore failures must prevent a false `RUNNING` claim. A prior process that ended while active is restored as stopped with a recovery warning, then must perform a fresh public-data check.
- Q/P is awaiting independent audit and pilot evidence is insufficient; model telemetry must state research-only and `NO_TRADE`, without synthetic profit, positions, fills, account values, or executable claims.
- Stop/restart races must not leave a worker running or let an emergency latch clear on restart.

## Verification plan

Use offline unit tests for lifecycle transitions, latching, persistence/recovery, malformed data, pause/resume/stop/restart, and API/UI routes. Run preflight, focused runtime tests, the full pytest and unittest suites, Ruff, mypy, pip check, schema/YAML checks, pilot validation, manifest verification, and `git diff --check`. Run a bounded minutes-scale smoke through a launch command, exercise the local API and served page, attempt a public test index poll, and verify state recovery and clean shutdown. Do not start any endurance run.

## Expected artifacts and success criteria

Expected deliverables are the runtime/supervisor/store/API, local control page, one-command launch scripts, automated tests, a factual smoke receipt, a concise unlaunched owner 4-hour run contract, refreshed project status/handoff/manifest, and coherent commits. Success requires status controls to reflect the supervisor's actual persisted state; public test data or an explicit recorded offline fallback; `NO_ORDER` and `NO_TRADE` throughout; safe pause/stop/restart/emergency-latch behavior; recoverable local state; reachable loopback UI/API; a clean shutdown; no live/private/order path; and no claim that 000E is independently closed or that a 4-hour run has occurred.
