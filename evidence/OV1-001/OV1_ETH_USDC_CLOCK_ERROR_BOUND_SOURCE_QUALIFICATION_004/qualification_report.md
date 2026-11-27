# OV1_ETH_USDC_CLOCK_ERROR_BOUND_SOURCE_QUALIFICATION_004

**Review date:** 2026-11-10  
**Decision:** `AUTHORITATIVE_BOUND_UNAVAILABLE` / **NO-GO** for hard-bound-dependent public-market admission on the existing architecture.  
**Mission state:** `CLOSED` (bounded source-qualification decision reached).  
**Overall OV1 MVP:** `NOT CLOSED`. **Alpha:** `NOT VALIDATED`.

## Scope and method

Reviewed the accepted local clock-source qualification report and its SHA-256 sidecar, then checked official Microsoft Learn documentation for Windows Time/high-accuracy operation and official Deribit API documentation for `public/get_time` and book-subscription timestamp semantics. Did not revisit historical clock samples, open a market-data API, perform a market capture, change code, or change the 2,000 ms freshness guard.

## Source matrix

| Source | Published statement / classification | Applicability and limit |
|---|---|---|
| [Microsoft support boundary for high-accuracy time](https://learn.microsoft.com/en-us/troubleshoot/windows-server/active-directory/support-boundary-high-accuracy-time) | Conditional accuracy targets of 1 s, 50 ms, or 1 ms under the documented operating conditions. The page calls these target accuracies/support boundaries, not a per-reading contractual maximum error. | Applies to supported Windows clients including Windows 11. The 1 ms target requires the documented high-accuracy time topology, source and network latency, hop-count, and CPU conditions. The local report does not establish those conditions for this host. |
| [Microsoft high-accuracy configuration](https://learn.microsoft.com/windows-server/networking/windows-time-service/configuring-systems-for-high-accuracy) | Windows 10/11 and supported Windows Server systems can be configured for 1 ms or better with respect to UTC under optimal conditions. This is a conditional target. | Requires end-to-end configuration and a reliable authoritative root. The local report records `time.windows.com`, stratum 5, but does not establish a qualified stratum-1 source, required one-way latency/topology, or matching high-accuracy configuration. The W32Time configuration query was denied in the accepted local report. |
| [Microsoft: how Windows Time works](https://learn.microsoft.com/en-us/windows-server/networking/windows-time-service/how-the-windows-time-service-works) and [Accurate Time for Windows](https://learn.microsoft.com/en-us/windows-server/networking/windows-time-service/accurate-time) | W32Time accuracy depends on network conditions, hardware clock accuracy, CPU/network resources and path asymmetry. Microsoft says accuracy cannot be guaranteed for intermittently or non-network-connected systems; the standalone default source is `time.windows.com`. | Directly relevant to the reported Windows client and public remote time source. These docs provide engineering behavior and conditions, not a host-specific UTC error envelope or public-source SLA. Microsoft’s guidance also says a remote time source is not sufficient to depend on for a 1 ms target. |
| [Microsoft W32Time tools and settings](https://learn.microsoft.com/en-us/windows-server/networking/windows-time-service/windows-time-service-tools-and-settings) | `ClockHoldoverPeriod` is a nominal holdover/re-discovery setting (documented default 7,800 s on applicable Windows versions). | It does not state a maximum oscillator drift rate or maximum UTC error accumulated during that interval. It cannot justify a safe calibration age. Root dispersion/status values are observations/estimates, not a documented hard maximum for this host. |
| [Microsoft high-resolution timestamp guidance](https://learn.microsoft.com/en-us/windows/win32/sysinfo/acquiring-high-resolution-time-stamps) | QPC is a high-resolution elapsed-time counter; it is not synchronized to an external epoch such as UTC. `GetSystemTimePreciseAsFileTime` provides high-resolution UTC time-of-day readings. | The accepted local report identifies CPython 3.12.10 on Windows 11 Pro build 26300; `perf_counter` uses QPC and the precise FILETIME API is available. Counter precision/resolution does not bound absolute UTC error. |
| [Deribit `public/get_time`](https://docs.deribit.com/api-reference/supporting/public-get_time) | Returns current server time in milliseconds and may be used to check clock skew. | The API reference states no maximum error relative to UTC, no response-time accuracy envelope, no calibration-age drift bound, and no service-level accuracy guarantee. Page reviewed 2026-11-10; no guarantee validity period is specified. |
| [Deribit order-book subscription](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_nameinterval) and [Notifications](https://docs.deribit.com/articles/notifications) | Book `timestamp` is the timestamp of the last book change in Unix milliseconds; `change_id`/`prev_change_id` detect sequence continuity. `100ms` subscriptions aggregate updates over the interval. | Timestamp semantics do not identify venue-send time or bound publication/transport delay. The relevant docs provide no guaranteed maximum skew between book timestamps and `public/get_time`, nor a cross-service error bound. Sequence continuity is not a clock-accuracy guarantee. |

**Provenance and validity:** Microsoft Learn and Deribit API Documentation are the official publishers for these sources. Pages were consulted on 2026-11-10. Microsoft pages apply to supported Windows versions, including Windows 11 where stated; they do not attest this host’s current configuration or provide a contract term for a maximum clock error. The Deribit API pages document current API behavior but expose no versioned or time-limited clock-accuracy guarantee. No unsupported provider SLA is inferred.

## Existing local evidence integrity

The accepted local source-qualification report was not altered. Its current SHA-256 values match the accepted checkpoint:

- `report.md`: `6f8d4decce64539e1cd977db09179ccfafa7e85257d8e94ff567d22e62fee954`
- `clock-source-qualification.json`: `35a4f6e48ab197031807db4839111e0af7d28ad95b16020f038484b7f72080ba`
- `SHA256SUMS.txt`: `e3a78ffc5bf9bbc06e9223b74d67f3d9194261298b80cee53bfce03e77ce329f`

These hashes establish artifact integrity only; the prior host observations are not reinterpreted here.

## Admission-bound feasibility

Let `E` be the Deribit book event timestamp, `L` the local receive UTC timestamp, and `O_hat` a causal estimate of Deribit time minus host time. A point age estimate is:

`A_hat = L + O_hat - E`

A conservative upper bound requires documented finite upper bounds for all applicable components, including calibration/measurement uncertainty, host UTC error at receive time, host drift over calibration age, `public/get_time` server error, book-service versus time-service skew, book timestamp semantics/quantization, and receive timestamp error. In schematic form:

`A_upper = A_hat + U_cal + U_hostUTC(age) + U_get_time + U_book_vs_time + U_book_timestamp + U_receive`

Admission requires `A_upper <= 2,000 ms`. The official sources do not provide finite, applicable maximums for several terms; Microsoft’s 1 ms figure is a conditional target, while Deribit defines timestamp fields without a cross-service or publication-delay guarantee. Therefore no finite evidence-backed `A_upper <= 2,000 ms` can be derived for this architecture. This is an evidence limitation, not a software defect.

## Verdict and status

- `AUTHORITATIVE_BOUND_UNAVAILABLE` — final source-backed **NO-GO** for the hard-bound-dependent market-admission path using this host-clock plus Deribit public `get_time`/book-timestamp architecture.
- The existing 2,000 ms guard remains unchanged. No market capture, clock-sample reanalysis, code change, or test run was performed.
- **VERIFIED:** official sources document conditional Windows accuracy targets, local-clock API distinctions, Deribit `get_time` behavior, and book timestamp semantics; accepted local artifact hashes match.
- **UNKNOWN:** a host-specific hard UTC-error bound; maximum holdover drift; Deribit server-time error bound; book-to-time-service skew/publication-delay bound; and a finite combined event-age upper bound.
- **CLOSED:** this bounded source-qualification mission is complete at its stop condition. Overall MVP remains **NOT CLOSED**; `PAPER_ENGINE_READY` remains **NOT ESTABLISHED**; Alpha remains **NOT VALIDATED**.

## Exactly one next product experiment

`OV1_ETH_USDC_TIMING_POLICY_PRODUCT_DECISION_001` — decide at the product/safety-policy level whether market admission must retain a provable hard upper bound (which parks this path pending a qualified time source and venue guarantee) or whether a separately specified probabilistic timing policy is acceptable. No policy change is made by this source qualification.
