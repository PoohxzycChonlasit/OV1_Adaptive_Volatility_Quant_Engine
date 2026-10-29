# OV1 cross-machine Options Paper handoff

**Prepared:** 2026-10-29 UTC
**Handoff branch:** `handoff/ov1-cross-machine-20261029`
**Starting remote task commit:** `4b8b4b45bd46d8edd333c5f855858355bfc70d47`
**Portable runtime code commit:** `e82f21c57ade89774409542ec5a54de53b9f0af6`

This handoff covers controlled, offline BTC Options Paper mechanics and runtime. It does not authorize exchange access, orders, account/wallet operations, or live trading. Synthetic results are engineering evidence only.

The scoped migration evidence receipt is `docs/ops/CROSS_MACHINE_MIGRATION_RECEIPT.json`; it hashes only the explicitly listed migration candidate files, not the repository or any protected data.

## Product status

- **G1 — options mechanics:** CLOSED for controlled offline fixtures.
- **G2 — autonomous paper runtime:** CLOSED for controlled offline fixtures; a fresh Windows sparse clone of the portable runtime code commit passed install, focused tests, imports, and CLI replay.
- **G3 — executable net EV:** DATA_BLOCKED / NOT ESTABLISHED.
- **G4 — live trading:** NOT AUTHORIZED.
- Starting synthetic account: **100 USDT**. New-position risk is capped at **5% of current known NAV**. Currency is explicit; USDC is not treated as USDT.

## What this branch adds

- Exact pinned Payoff Accounting v2 source at `src/ov1/settlement/payoff_accounting_v2.py`.
- A package-relative runtime loader in `src/ov1/runtime/options_paper_offline.py`; the existing SHA-256 check remains in force.
- A package-relative test dependency in `tests/test_usdt_paper_lifecycle.py`.
- Synthetic-only v2 regressions and a controlled single-cycle CLI fixture.
- A focused pytest step in GitHub Actions and safe `.env` initialization for CI.
- Setup and status notes in the README and project status.

## Exact migrated path inventory

Modified:

- `.gitattributes`
- `.github/workflows/ci.yml`
- `PROJECT_STATUS.md`
- `README.md`
- `pyproject.toml`
- `src/ov1/runtime/options_paper_offline.py`
- `tests/test_usdt_paper_lifecycle.py`

Added:

- `docs/ops/CROSS_MACHINE_HANDOFF.md`
- `docs/ops/CROSS_MACHINE_MIGRATION_RECEIPT.json`
- `src/ov1/settlement/payoff_accounting_v2.py`
- `tests/fixtures/options_paper_cli_single_cycle.synthetic.jsonl`
- `tests/test_payoff_accounting_v2.py`

Pinned Payoff v2 SHA-256:

`60e3fa1e9cad8bb242c505bd2399ed34dc6dc601ddd306bad44eb10037f37d4b`

The copied module was checked byte-for-byte against the owner-provided v2 source identity and repair receipt. No separate license file or license header was present in that isolated source package. The repository owner authorized this private, internal source transfer for this migration. That is not a grant for public redistribution. The module has no non-standard imports.

The pinned module contains CRLF line endings. A file-specific `-text` rule in `.gitattributes` prevents Git from rewriting those bytes on checkout; the committed blob itself is checked against the pinned SHA-256 so the runtime hash validation works across operating systems.

The original Windows checkout was left unchanged. A path-name-only Git status reported 918 entries (36 tracked-dirty, 882 untracked, none staged); four entries matched protected M033/OOS path-name patterns and were excluded without opening or hashing them. Ignored paths were not enumerated to avoid walking local research stores. The original local branch was 121 commits ahead and 2 behind its stale tracking ref; migration correctly started from the current remote task commit above and did not publish local history. Six directly relevant local G1/G2 variants were compared by path and eligible content: `src/ov1/accounting/usdt_paper_journal.py` matched the remote version; local `src/ov1/runtime/options_paper_offline.py`, `src/ov1/risk/usdt_paper_authority.py`, `src/ov1/execution/usdt_options_paper_adapter.py`, `tests/test_options_paper_offline_runtime.py`, and `tests/test_usdt_paper_lifecycle.py` were older/less hardened than the remote task versions. Those stale variants were not copied. The only necessary missing runtime dependency was the pinned Payoff v2 module.

## Safe clone and install

The source task branch already contains pre-existing historical evidence in its ancestry. This migration adds no data/evidence files. Use a partial clone and configure sparse checkout before materializing files so this offline Options Paper workflow does not fetch/materialize `data/`, `evidence/`, or generated state.

### Windows PowerShell

```powershell
git clone --filter=blob:none --no-checkout --single-branch --branch handoff/ov1-cross-machine-20261029 https://github.com/PoohxzycChonlasit/OV1_Adaptive_Volatility_Quant_Engine.git ov1
Set-Location ov1
git sparse-checkout init --no-cone
@'
/src/
/tests/
/configs/
/docs/
/.ai/skills/
/tools/ai_harness/
/scripts/
/.github/workflows/
/.env.example
/.gitattributes
/.gitignore
/AGENTS.md
/AI_HARNESS.md
/Makefile
/PROJECT_STATUS.md
/README.md
/SKILLS.md
/pyproject.toml
/requirements*.txt
'@ | Set-Content -Encoding utf8 .git/info/sparse-checkout
git read-tree -mu HEAD
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
if (!(Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe tools\ai_harness\preflight.py
```

### macOS / Linux

```sh
git clone --filter=blob:none --no-checkout --single-branch --branch handoff/ov1-cross-machine-20261029 https://github.com/PoohxzycChonlasit/OV1_Adaptive_Volatility_Quant_Engine.git ov1
cd ov1
git sparse-checkout init --no-cone
cat > .git/info/sparse-checkout <<'EOF'
/src/
/tests/
/configs/
/docs/
/.ai/skills/
/tools/ai_harness/
/scripts/
/.github/workflows/
/.env.example
/.gitattributes
/.gitignore
/AGENTS.md
/AI_HARNESS.md
/Makefile
/PROJECT_STATUS.md
/README.md
/SKILLS.md
/pyproject.toml
/requirements*.txt
EOF
git read-tree -mu HEAD
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
test -f .env || cp .env.example .env
python tools/ai_harness/preflight.py
```

The macOS/Linux procedure is documented but **not executed** during this migration. Python 3.12 on Windows PowerShell was executed. The procedure installs core and development dependencies, not optional research extras.

## Focused offline verification

From the repository root after installation:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_payoff_accounting_v2.py tests/test_usdt_paper_lifecycle.py tests/test_options_paper_offline_runtime.py tests/test_risk_numeric_contract.py tests/test_live_guard.py tests/test_payoff.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_bankroll_risk.py -k "test_bankroll_snapshot_keeps_balances_distinct_and_checks_drawdown_basis or test_snapshot_bound_risk_capital_cross_validates_nav_and_treasury or test_risk_capital_subtracts_every_reserve_open_risk_and_locked_requirement or test_quantity_is_floored_and_exchange_minimum_never_upsizes or test_incomplete_risk_inputs_return_zero_quantity or test_treasury_buckets_validate_without_percentage_defaults or test_realistic_loss_structures_include_all_required_loss_components or test_realistic_loss_keeps_unknown_reserves_incomplete or test_zero_risk_capital_cannot_produce_a_quantity or test_unknown_reserve_is_incomplete_and_explicit_zero_is_not_unknown"
.\.venv\Scripts\python.exe -m compileall -q src/ov1 tests
.\.venv\Scripts\python.exe -m ruff check src/ov1/settlement/payoff_accounting_v2.py tests/test_payoff_accounting_v2.py
```

The added `tests/fixtures/options_paper_cli_single_cycle.synthetic.jsonl` is explicitly marked `CONTROLLED_OFFLINE_FIXTURE`; all timestamps and prices are synthetic. It drives one simulated long call, settlement, inspection, and replay. Example:

```powershell
$state = Join-Path $env:TEMP ("ov1-options-paper-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe -m ov1.runtime.options_paper_offline run --fixture tests/fixtures/options_paper_cli_single_cycle.synthetic.jsonl --state-dir $state --no-network --no-orders
.\.venv\Scripts\python.exe -m ov1.runtime.options_paper_offline inspect --state-dir $state --no-network --no-orders
.\.venv\Scripts\python.exe -m ov1.runtime.options_paper_offline resume --fixture tests/fixtures/options_paper_cli_single_cycle.synthetic.jsonl --state-dir $state --no-network --no-orders
```

The verified Windows run used Python 3.12.10. The fixture produced one risk-approved entry and one settlement. Independent Decimal arithmetic reconciled:

| Item | Synthetic amount |
|---|---:|
| Starting cash / risk NAV | 100.0000 USDT |
| BTC quantity | 0.01 BTC |
| Recorded synthetic ask / tick | 100 / 5 USDT per BTC |
| Modeled entry fill | 105 USDT per BTC |
| Premium debit | 1.0500 USDT |
| Entry fee | 0.0735 USDT |
| Total entry debit | 1.1235 USDT |
| One-tick risk reserve | 0.0500 USDT |
| Risk load / allowed budget | 1.1735 / 5.0000 USDT |
| Synthetic intrinsic settlement credit | 5.0000 USDT |
| Final virtual cash / NAV | 103.8765 USDT |

The reserve is used for risk gating only. Final NAV is starting cash minus entry debit plus settlement credit; the reserve is not counted again. The runtime reported zero external data access, zero network attempts, and zero order attempts. This is a synthetic accounting check, not a listed contract, market quote, fill, return forecast, or Alpha evidence.

## Verification record and limits

- The focused runtime/payoff suite collected **159 tests: 158 passed, 1 skipped**. The skip is the Windows symlink-permission case in `test_options_paper_offline_runtime.py`. Ten additional USDC synthetic risk-capital/quantity cases passed from `test_bankroll_risk.py`. The USDC payoff suite uses synthetic local replay fixtures only; no historical replay dataset was read.
- `compileall` passed for the selected source and tests.
- Isolated checkout preflight passed with a blank `.env` copied from `.env.example`.
- Payoff v2 identity in the checkout matched its pinned SHA-256.
- `ruff check --output-format json src tests tools` reported 219 diagnostics in this sparse checkout (196 `E501`, 8 `B008`, 4 `I001`, 4 `UP037`, 2 `F401`, 2 `F841`, 1 `SIM103`, 1 `SIM117`, 1 `UP035`). A baseline comparison against the source-branch versions of the two modified Python files found 70 diagnostics before and after in `options_paper_offline.py`, and 26 before versus 25 after in `test_usdt_paper_lifecycle.py`; the migration added no Ruff findings in those files. The byte-pinned v2 module's legacy style diagnostics are narrowly exempted with only `E501` and `UP035` in `pyproject.toml`; targeted Ruff for v2 and its new regression test passes. No broad style cleanup was included. The repository-wide Ruff CI step remains non-passing and is not suppressed.
- The remaining `test_bankroll_risk.py` suite was not run because it includes historical replay helpers/evidence outside this safe sparse verification set. An initial collection attempt failed on omitted helpers, not on a product assertion. The separate synthetic-only `test_payoff.py` module did run as part of the focused suite and passed.
- macOS/Linux runtime was not executed.
- A fresh partial/sparse clone of the pushed branch at `e82f21c57ade89774409542ec5a54de53b9f0af6` was created separately from the original checkout. Python 3.12.10, editable installation, `pip check`, preflight, imports, the pinned payoff SHA check, 159 focused tests (158 passed, 1 Windows symlink skip), the 10 selected USDC compatibility tests, targeted compilation/lint, and the synthetic `run -> inspect -> resume` CLI cycle all passed. The clean clone reported the same run/risk-decision/journal/event hashes and ending NAV of 103.8765 USDT; replay processed zero new events, and network/order attempts remained zero.
- GitHub Actions run 28 (`40813147174`) on the migration commit completed with failure at `ruff check src tests tools`. Its two newly added focused pytest steps passed; the later `unittest discover` step was skipped because Ruff failed first. The local broad Ruff run reported 219 diagnostics. The source-branch run 27 failed earlier at preflight because the source workflow did not create `.env`; this migration adds the safe blank-file step. The broad Ruff gate was left intact, not suppressed or narrowed. The migration is therefore **CROSS_MACHINE_PARTIAL**, not a claim of fully green CI.
- No exchange or market-data API, account, wallet, demo order, or live order was used.
- The source branch ancestry contains pre-existing repository content; this migration did not add, copy, hash, or modify `data/` or `evidence/`. M033/OOS remains protected and uninspected.

## Continue safely

Before research requiring venue data, re-establish source rights and a separately scoped acquisition grant. G3 remains blocked until admissible matched option/index/settlement evidence supports positive net EV. G4 remains unauthorized. Never treat this synthetic CLI fixture as market data or paper-trading acceptance.
