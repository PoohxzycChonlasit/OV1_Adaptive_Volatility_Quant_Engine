# API and Runtime Truth

See fact IDs `api.production_http`, `api.production_ws`, `api.test_http`, `api.test_ws`, `api.environments_independent`, `api.json_rpc`, and `api.public_private_auth` in the YAML truth pack.

## Environments and protocol

| Environment | HTTP JSON-RPC | WebSocket JSON-RPC |
|---|---|---|
| Production | `https://www.deribit.com/api/v2` | `wss://www.deribit.com/ws/api/v2` |
| Test | `https://test.deribit.com/api/v2` | `wss://test.deribit.com/ws/api/v2` |

The environments have independent accounts/keys and separate rate pools. The application configuration stays on `DERIBIT_ENV=test`. Production was selected only by an explicit base URL for unauthenticated public reads; no application trading setting was changed.

Deribit documents JSON-RPC 2.0, named parameters, no batch requests, client request IDs, `result` success and `error` failure members. `usIn`, `usOut`, and `usDiff` are microseconds; `public/get_time` returns epoch milliseconds. Do not conflate these units.

For WebSocket sessions, `public/set_heartbeat` is WebSocket-only and takes an interval of at least 10 seconds. The server sends `heartbeat` and `test_request`; the client must answer a `test_request` with `public/test` or the server closes the connection. If cancel-on-disconnect is configured, this can also cancel that connection's orders. The HTTP capture did not create a session or configure heartbeats.

`public/*` methods are unauthenticated. `private/*` methods require OAuth and the documented scope. The runtime snapshot validator allowlists only six public read methods and rejects private methods and credential-like request fields. `public/status` describes lock state; `locked=false` alone is not a complete health or maintenance signal.

## Public streaming

The event-node article documents production `wss://streams.deribit.com/ws/api/v2` and test `wss://test.deribit.com/den/ws`. A later update postponed subscription deprecation until further notice. Neither statement proves current availability; endpoint/subscription status remains `DYNAMIC_RUNTIME_REQUIRED`. No subscription was opened for this task.

## Rate limits

Public unauthenticated calls are limited per IP and do not use an account credit pool; Deribit does not publish a fixed public-IP allowance. Authenticated requests use a credit pool per subaccount, refilled continuously, with published matching-engine tiers recalculated hourly from trailing seven-day volume. Production and Test environments have independent pools. `public/get_instruments` has a documented special limit of one request per second and burst 50; transaction log and other methods have their own documented constraints.

The current rate page's general non-matching-engine section describes 500 credits/request, 50,000-credit pool, refill 10,000 credits/second, 20 requests/second, and burst 100. Its account-summary example later shows `rate:1000` and `burst:1500` without reconciling units/scope. Both are retained in `rate.nonmatching_default`; no number is accepted as an invariant. `10028 too_many_requests` may disconnect the session. Use conservative local pacing and current runtime/account feedback where authorized.

## Bounded production observations

Eight public requests captured server time/status, BTC/USDC index, BTC USDC option and future discovery, one option, its matching expiry future, and a depth-one option book. Point-in-time facts resolve as current only at the exact `observed_at_utc` instant; the stored values and observation references remain available as historical evidence. Structural product facts may use old runtime captures as corroboration without treating them as fresh market state.

Each snapshot records a SHA-256 of its snapshot file (`SNAPSHOT_FILE_HASH`) and of its stored `normalized_fields` (`NORMALIZED_PAYLOAD_HASH`); both are recomputed by validation. The retained `response_sha256` is a `CAPTURE_RECORDED_RESPONSE_HASH` from the earlier capture. Raw response values were not retained, so this digest is `NOT_INDEPENDENTLY_RECOMPUTABLE_FROM_STORED_ARTIFACTS`. No full-response-body verification is claimed. See `evidence/OV1-000B/public_observations/`.

The observed status response was `locked=false`. It proves only that value at that instant. The captured best bid/ask remain book-side observations with sizes and timestamp; no fill was inferred.
