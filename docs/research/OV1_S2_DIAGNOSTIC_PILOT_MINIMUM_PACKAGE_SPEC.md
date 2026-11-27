# OV1 S2 Public-Only Diagnostic Pilot: Minimum Package Specification

**Package state:** SPECIFICATION ONLY / NOT LAUNCHABLE
**Purpose:** one bounded public-data canary that checks source identity and payload semantics, cutoff/phase transition, retained-volume behavior, cap enforcement, bounded termination, and evidence completeness. It is not a formal statistical trial and does not evaluate candidate profitability.

This package does not authorize or start a capture. It uses the existing S2 profile, phase receiver, CaptureSessionWriter, streaming normalizer, and terminalizer. It must not introduce a second recording framework.

## Admission gates

Before any future owner-operated attempt, the readiness matrix must show PASS for every diagnostic-required gate. In particular:

1. Resolve D-04 from an authoritative contract for the exact grouped-book channel: whether the first notification and each later notification are complete replacement states within configured depth, what `change_id` guarantees, and whether missing source notifications are detectable. Current official docs do not establish the replacement/gap claims; third-party snapshot behavior is corroboration only. Keep D-04 blocked and do not silently switch to the distinct ungrouped channel.
2. Freeze a finite positive pre-arm timeout and a finite whole-attempt deadline that includes discovery, subscription, pre-arm, and terminalization. The current profile has no pre-arm timeout.
3. Wire one owner-operated entrypoint to the existing S2 receiver. It must map operator cancellation to the existing stop/fail path and then terminalize.
4. Select the actual output volume and require a pre-run free-space observation of at least 1,191,182,336 bytes. This is a conservative one-opportunity structural envelope, not measured usage or formal H_storage.
5. Emit the classed diagnostic disposition and scheduled-attempt denominator in the attempt receipt, including failed and interrupted attempts.
6. Keep owner authorization separate. A successful software/package review is not owner authorization.

If any admission gate fails, do not start the diagnostic.

## Fixed attempt boundary

- One scheduled opportunity, one public metadata discovery, one market connection, one exact public subscription request, and one source session.
- One eligible target expiry, no more than 14 option IDs, no more than 15 total derivative IDs, and no more than 30 channels for the maximum S2 set. The profile channel ceiling remains 64.
- Exact channels: deribit_price_index.btc_usdc; book.{candidate_option_id}.none.10.100ms; book.{matching_future_id}.none.10.100ms; and trades.{candidate_option_id}.100ms.
- No authentication, private/account methods, orders, paper/shadow/live observations, broad history, second expiry, reconnect, retry, resubscription, or second market session.
- The decision cutoff is 09:00:00 UTC. The same full candidate subscription remains active through the fixed stress end at T0 + 60 seconds inclusive. Stress trigger trades are in [T0, T0 + 30 seconds).
- The attempt has one finite, predeclared overall deadline and a finite positive pre-arm timeout. Neither timeout value is presently frozen; no value is invented in this specification.
- On the first cap, source, sequence, timeout, cancellation, or terminalization failure, stop admission, preserve the failure reason, and finalize using the existing fail-closed path. No automatic retry.

## Resource and evidence limits

Reuse the currently enforced profile caps without adjustment:

| Resource | Frozen limit |
|---|---:|
| Option IDs | 14 |
| Total derivative IDs | 15 |
| Channel ceiling | 64; maximum S2 set is 30 |
| WebSocket frame | 4 MiB |
| Serialized raw record | 24 MiB |
| Raw session | 512 MiB and 50,000 records |
| Normalized market output | 512 MiB |
| Metadata copy | 16 MiB |
| Manifests and receipts | 32 MiB, with 16 MiB market suballocation |
| Fixed session overhead | 32 MiB |
| Total structural opportunity envelope | 1,191,182,336 bytes / 1,136 MiB |

The outcome path has its own 16 MiB raw and 16 MiB normalized caps. The diagnostic does not request or acquire a delivery outcome, so the 1,136 MiB free-space requirement is a conservative full-profile ceiling, not predicted diagnostic consumption.

Capture and terminalization must prove: exact subscription acknowledgment; retained source identity and payload hashes; local sequence and source change-ID integrity; raw seal and read-back; bounded normalization; no silent overflow/truncation/drop; terminal reason; and a hash-linked attempt receipt. A failure receipt is still evidence and is retained.

## Outcome classification

Preserve the following distinct attempt/observation dispositions. Do not collapse them to zero return or zero cost:

| Class | Meaning |
|---|---|
| A — Valid source session, no eligible public trade | A valid diagnostic canary with no qualifying stress trigger; not a zero-cost trial observation |
| B — Source/sequence integrity failure | Invalid or discontinuous feed, identity, session, or source sequence |
| C — Partial/missing stress horizons | Required stress book or horizon did not arrive by the fixed terminal bound |
| D — Technical unavailable opportunity | Discovery, transport, cap, timeout, disk, cancellation, or terminalization made the attempt unavailable |
| E — P* warmup unavailable | Not expected or evaluated by this diagnostic; if later formal rows encounter it, preserve as unavailable |
| F — Economic abstention | Not applicable: no frozen candidate rule or profitability decision is evaluated |

Store the scheduled attempt ID, selected profile/version, timestamps, all source and session identities, terminal state, raw/normalized manifests, byte/record measurements, and each failure/availability cause. Preserve interrupted and failed attempts in the diagnostic denominator. A diagnostic attempt is not silently retried, omitted, or reclassified as a formal accrual row.

## Explicit exclusions

- No outcome HTTP request or wait to expiry.
- No P* forecast, P* adequacy calculation, candidate profitability, EV, or economic abstention.
- No formal repeated-look schedule, H, K, K_cost, J, B_c, or LOOK_VECTOR is inferred from the canary.
- No automatic admission into formal accrual, paper, shadow, or live.
- No OOS access, private/account access, order, or trade.

## Current status

The runtime and profile caps are deterministically verified, but the package is not launchable. D-04 grouped-book replacement and source-gap semantics remain BLOCKED pending authoritative clarification; finite pre-arm/whole-run limits, selected-volume preflight, cancellation wiring, owner-operated entrypoint, diagnostic disposition/denominator emission, and future owner authorization remain unresolved. LAUNCH_READY=NO; LIVE=BLOCKED.

The diagnostic is not blocked solely by unresolved formal H/K/J/K_cost/LOOK_VECTOR. Those remain separate requirements for formal accrual.
