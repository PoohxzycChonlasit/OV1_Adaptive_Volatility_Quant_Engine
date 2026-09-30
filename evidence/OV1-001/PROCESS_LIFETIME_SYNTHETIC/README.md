# Synthetic process-lifetime evidence

These artifacts were copied from the passing Windows pytest run rooted at
`C:\Users\POOHXYZ\AppData\Local\Temp\pytest-of-POOHXYZ\pytest-14734`.
Every launched child was local synthetic code. The fixtures contain no Deribit
market data, credentials, valid owner authorization, or live/paper execution.

| Scenario | Preserved artifacts |
|---|---|
| Normal and nonzero exit | launch, wrapper, child, heartbeat, terminal, stdout, stderr |
| Abrupt child termination | exact process identities and observed terminal result |
| Initiating launcher exit | child and wrapper terminal receipts after the initiating subprocess returned |
| Wrapper disappearance | launch/child identities and last heartbeat; no terminal receipt |
| PID/start identity mismatch | mutated synthetic identity and the inspector result |
| Owner stop and Ctrl+C handler | stop request, terminal receipt, and pilot stop output |
| Finalization failure | separate synthetic pilot-finalization and process terminal receipts |
| Terminal write failure | obstructed terminal path and explicit heartbeat error |
| Incomplete receipt | partial terminal temp file and inspector result |
| No automatic restart | one-child marker and observed terminal receipt |
| Direct worker without claim | authorization and command checks reject before child spawn |

Launch-receipt write failure and one-use authorization reuse are recorded in
the adjacent summary files because their tests deliberately inject the failure
before creating a normal child process. `MANIFEST_SHA256.json` hashes each
preserved file except itself.
