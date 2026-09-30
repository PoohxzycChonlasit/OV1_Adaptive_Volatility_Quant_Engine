# OV1-001 owner process-lifetime runbook

This runbook operates one public, unauthenticated Deribit OV1-001 pilot through
the qualified Windows owner wrapper. It does not grant authorization. The
current state after qualification is `FOUR_HOUR_RERUN_READY=YES`,
`OWNER_AUTHORIZATION_PRESENT=NO`, and `LAUNCH_PERMITTED=NO`.

## Before launch

Obtain a fresh explicit owner authorization for one run. Save it locally as
`evidence/OV1-001/owner-authorization.json`; do not commit it. The JSON must
contain `task_id=OV1-001-FOUR-HOUR-PUBLIC-DATA-PILOT`, `authorized=true`,
`scope=PUBLIC_UNAUTHENTICATED_DERIBIT_MARKET_DATA_ONLY`,
`maximum_captures=1`, `maximum_duration_seconds` from 60 through 14,400,
`config_sha256` equal to the committed pilot configuration hash,
`private_api_allowed=false`, and `orders_allowed=false`. The wrapper marks
authentication, paper execution, live trading, and owner live authority false
in its launch receipt. The wrapper consumes each authorization file hash once;
it records that claim under
`evidence/OV1-001/owner_authorization_claims/`. Do not remove a claim to retry.
If a claim is consumed but launch fails, stop and obtain a fresh owner
authorization.

From the repository root, verify the configured source and resource gates,
confirm there is no active OV1-001 capture, and ensure
`OV1_MAX_HEAVY_CONCURRENCY=1`. The configured duration may not exceed 14,400
seconds. A direct `ov1 data pilot` call is blocked; the child must match a live
wrapper receipt, its exact Popen PID and Windows creation identity, the direct
parent wrapper PID and creation identity, the launch executable, a one-run
startup nonce acknowledgement, the one-use claim, authorization hash, and
configuration hash. The acknowledgement is written once to
`child-startup.json`; its SHA-256 and identity are cross-bound into the launch
and child receipts. Replayed or mismatched acknowledgements fail closed.

## Launch one authorized run

After saving the owner-issued authorization receipt at the path above, run:

```powershell
.\.venv\Scripts\python.exe -u -m ov1 data pilot-owner launch `
  --duration-seconds 14400 `
  --output-dir evidence/OV1-001/public_four_hour_rerun `
  --config configs/research/ov1_001_minimum_data_pilot.yaml `
  --authorization-receipt evidence/OV1-001/owner-authorization.json
```

The command returns a `run_id` and `run_dir`. The launch receipt is written and
read back before the wrapper or pilot child starts. On Windows venv setups where
`Scripts/python.exe` hands off to a second interpreter process, the owner
boundary starts the base interpreter directly while preserving the repository
source and active environment's installed packages. The wrapper stores
separate stdout/stderr logs, wrapper and child PID plus Windows process-creation
identity, the durable child startup acknowledgement, a 15-second heartbeat, and
an atomic terminal receipt. It does not restart the child.

## Inspect or stop

Set `$runDir` to the exact `run_dir` returned by launch:

```powershell
$runDir = 'evidence/OV1-001/owner_pilot_runs/<RUN_ID>'
.\.venv\Scripts\python.exe -u -m ov1 data pilot-owner inspect $runDir
```

Inspection is read-only. It never restarts, seals, normalizes, replays, or
rewrites capture data. To request graceful stop and let the existing pilot
finalizer seal the observed raw prefix:

```powershell
.\.venv\Scripts\python.exe -u -m ov1 data pilot-owner stop $runDir
```

The stop command records a durable request and sends `CTRL_BREAK` to the
qualified child process group. There is no forced-stop fallback. If signaling
fails, the command reports `STOP_FAILED`; inspect the run and use owner judgment
without deleting or editing its evidence.

## Interpret results

- `RUNNING`: wrapper and child identities are both active.
- `STOP_REQUESTED`: a durable graceful-stop request exists.
- `TERMINAL_RECEIPT_PRESENT`: the wrapper observed and recorded child exit.
- `FINALIZATION_FAILED`: process exit was observed, but pilot finalization
  failed or was unsealable.
- `EXIT_UNOBSERVED`: a child or wrapper receipt exists but the child is no
  longer active and no valid terminal receipt exists.
- `TERMINAL_RECEIPT_MISSING`: no valid terminal receipt can be read. Check the
  last heartbeat and any incomplete terminal temp file.

An exit code of zero alone is not capture completion. Completion requires the
existing `REPLAY_VALIDATED` finalization, `DURATION_COMPLETE`, and matching
capture-manifest hash. Preserve the run directory and logs after any early
stop. Do not automatically rerun.

The wrapper cannot recover an exact exit result if it and the child disappear
before terminal persistence. An OS crash, power loss, hardware failure, or
storage failure can also lose recent buffered writes despite periodic flushes.
Those cases remain unknown; no death cause or successful completion is
inferred from missing evidence.

The integration qualification exercised the production owner launch and pilot
module path with a temporary synthetic authorization fixture. A test-only
`sitecustomize` stub replaced the capture entrypoint and raised before network
setup. The fixture and its one-use claim were local test data; the claim was
removed after the run. No real owner authorization, Deribit connection, or
public capture was created or used.
