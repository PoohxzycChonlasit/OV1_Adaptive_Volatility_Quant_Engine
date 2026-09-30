# OV1-001 pre-commit exploratory smoke sessions

These public-only Deribit sessions were captured while the OV1-001 implementation was still uncommitted. Their raw manifests correctly record the then-current `capture_software_commit` as the starting commit `8510c1ea35b85a710ce6849e57271b9eb994be95`; that value does not identify the dirty working-tree source used by the collector. Keep these sessions as exploratory capacity and feed observations only. They are not authoritative evidence that binds a smoke result to the implementation commit.

The four retained attempts are:

- `public_smoke/20260929T123242Z-9893bcffe4` — 90.134 seconds; 3,040 raw and 3,118 normalized records; schema and deterministic replay validation passed. It recorded three `GAP_UNKNOWN` book-channel observations.
- `public_smoke_resource/20260929T124006Z-23c6fc37e8` — 60.089 seconds; 1,924 raw and 1,965 normalized records. The resource wrapper tracked the launcher rather than the child, so its resource measurement is not usable.
- `public_smoke_resource_checked/20260929T124344Z-ab4fbf0c42` — 60.089 seconds; 1,924 raw and 1,965 normalized records; schema and replay validation passed. The process-tree resource sample was printed by the monitor but not persisted as a receipt.
- `public_smoke_final/20260929T130540Z-897b45894a` — 60.187 seconds; 2,153 raw and 2,217 normalized records; zero observed gaps, unknown gaps, disconnects, or reconnects; schema and deterministic replay validation passed. Its resource observation is in `public_smoke_final/resource-observation.json`, but it shares the pre-commit source-identity limitation described above.

The authoritative committed-source smoke is `public_smoke_committed/20260929T132433Z-fc5744021e`. Its `capture_software_commit` equals implementation commit `27f7e6639608425cfe9452533edbb494d31652b3`; its process resource observation and validation results are recorded in `OV1-001_MINIMUM_DATA_PILOT_EVIDENCE_RECEIPT.json`.

The later single owner-authorized capture is session `public_four_hour_rerun/20260930T120436Z-adc7adb1b7`. Its run, normalized data, and process receipts remain local and ignored by Git. Hashes, validation results, duration-bound failure, and feasibility coverage are recorded in `OV1-001_FOUR_HOUR_CAPTURE_EVIDENCE_RECEIPT.json`. It is not a passing minimum-data-feasibility result.
