$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $root 'tools\market_data\r4b1c2_resource_gap_helpers.ps1')

$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Repository virtualenv Python is unavailable.' }
$head = ((& git -C $root rev-parse HEAD) -join '').Trim()
if ($LASTEXITCODE -ne 0 -or $head -notmatch '^[0-9a-f]{40}$') { throw 'Unable to bind synthetic qualification to the current Git HEAD.' }
$gitStatus = @(& git -C $root status --porcelain)
if ($LASTEXITCODE -ne 0 -or $gitStatus.Count -ne 0) {
    throw 'Production-path nonlaunch qualification requires a clean committed implementation tree.'
}

$requiredCodePaths = @(
    'src/ov1/market/normalize.py',
    'src/ov1/market/replay_spool.py',
    'src/ov1/market/storage.py',
    'tools/market_data/profile_r4b1c2_resource_gap009.py',
    'tools/market_data/r4b1c2_eligibility.py',
    'tools/market_data/r4b1c2_resource_gap_helpers.ps1',
    'tools/market_data/r4b1c2_resource_gap_native.cs',
    'tools/market_data/run_r4b1c2_resource_gap.ps1'
)
$codeHashes = [ordered]@{}
foreach ($relativePath in $requiredCodePaths) {
    $fullPath = Join-Path $root $relativePath.Replace('/', '\')
    $codeHashes[$relativePath] = (Get-FileHash -LiteralPath $fullPath -Algorithm SHA256).Hash.ToLowerInvariant()
}
$package011Path = Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_011_PREP\owner-run-package.json'
if (-not (Test-Path -LiteralPath $package011Path -PathType Leaf)) {
    throw 'Frozen Package011 qualification receipt pins are unavailable for the synthetic local contract.'
}
$package011 = Get-Content -LiteralPath $package011Path -Raw | ConvertFrom-Json -ErrorAction Stop
$qualifiedEvidence = [ordered]@{}
foreach ($key in @('host_resource_guard', 'backing_device_observer', 'source_build_progress', 'process_lifecycle')) {
    $qualifiedEvidence[$key] = $package011.successor_eligibility_contract.qualified_control_evidence.$key
}
$syntheticPackage = [ordered]@{
    package_id = 'OV1-001-SYNTHETIC-RUNTIME-ELIGIBILITY-QUALIFICATION'
    source_identity = 'f' * 64
    expected_code_head = $head
    code_commit = $head
    expected_package_parent = $head
    code_sha256 = $codeHashes
    minimum_free_ram_bytes = [long]1140850688
    minimum_commit_headroom_bytes = [long]1140850688
    rss_cap_bytes = [long]603979776
    cumulative_logical_read_io_cap_bytes = [long]68719476736
    max_heavy_concurrency = 1
    progress_heartbeat_seconds = 5
    progress_startup_timeout_seconds = 10
    progress_runtime_stale_timeout_seconds = 15
    measurement_administrative_stop_seconds = [long]3459
    automatic_retry = $false
    automatic_second_attempt = $false
    successor_eligibility_contract = [ordered]@{
        schema = 'ov1.r4b1c2.successor-measurement-eligibility.v1'
        policy_id = 'SUCCESSOR_MEASUREMENT_ELIGIBILITY'
        policy_version = 1
        backing_device_policy = [ordered]@{
            policy_id = 'BACKING_DEVICE_RUNTIME_MONITORING_SUFFICIENT'
            version = 1
            historical_event_rule = 'IGNORE_RECORD_IDS_AT_OR_BEFORE_SUCCESSFULLY_ESTABLISHED_RUN_BASELINE'
            stability_window_seconds = 0
            time_wait_required = $false
        }
        process_accounting_policy = [ordered]@{
            policy_id = 'PROCESS_CONTAINMENT_AND_COMPLETE_ACCOUNTING'
            numeric_member_limit_required = $false
            required_invariants = @(
                'job_containment', 'retained_process_identities_and_exit_metrics',
                'cumulative_job_accounting_reconciles', 'zero_active_members_at_finalization',
                'process_tree_rss_enforced', 'controlled_job_termination'
            )
        }
        qualified_control_evidence = $qualifiedEvidence
    }
}

$tempName = 'ov1-runtime-eligibility-' + [Guid]::NewGuid().ToString('N') + '.json'
$packagePath = Join-Path ([IO.Path]::GetTempPath()) $tempName
$utf8 = [Text.UTF8Encoding]::new($false)
$packageJson = ConvertTo-Json -InputObject $syntheticPackage -Depth 20 -Compress
[IO.File]::WriteAllText($packagePath, $packageJson, $utf8)
try {
    $packageSha256 = (Get-FileHash -LiteralPath $packagePath -Algorithm SHA256).Hash.ToLowerInvariant()
    $paths = [ordered]@{ source = $root; existing_spool = $root; output = $root }
    $baseline = New-R4B1C2BackingDeviceBaseline -Paths $paths
    $memoryObservation = Get-R4B1C2HostMemoryObservation
    $memory = New-R4B1C2HostMemoryDecision -Observation $memoryObservation `
        -MinimumAvailablePhysicalBytes $syntheticPackage.minimum_free_ram_bytes `
        -MinimumCommitHeadroomBytes $syntheticPackage.minimum_commit_headroom_bytes
    $device = Get-R4B1C2BackingDeviceHealthObservation -Baseline $baseline -Paths $paths
    $guard = Get-R4B1C2HostGuardDecision -MemoryObservation $memory `
        -DeviceObservation $device -ProgressState 'CHILD_PROGRESS_AVAILABLE'
    $busy = @(Get-R4B1C2CompetingHeavyProcesses -WrapperPid $PID)
    $heavyConcurrencySetting = if ($null -eq $env:OV1_MAX_HEAVY_CONCURRENCY) { '1' } else { [string]$env:OV1_MAX_HEAVY_CONCURRENCY }
    $baselineMap = $baseline.mapping
    $currentMap = $device.current_mapping
    $cursorValid = (
        $null -ne $baseline.cursor_record_id -and $null -ne $device.next_cursor_record_id -and
        $null -ne $device.current_oldest_record_id -and $null -ne $device.current_latest_record_id -and
        [long]$baseline.cursor_record_id -ge 0 -and
        [long]$device.next_cursor_record_id -ge [long]$baseline.cursor_record_id -and
        [long]$device.current_oldest_record_id -le ([long]$baseline.cursor_record_id + 1)
    )
    $observationPassed = ($device.state -eq 'BACKING_DEVICE_OK')
    $relevantEventsProperty = $device.PSObject.Properties['relevant_events']
    $relevantEventsAvailable = (
        $device.event_query_succeeded -eq $true -and
        $null -ne $relevantEventsProperty -and
        $relevantEventsProperty.Value -is [System.Array]
    )
    $runtime = [ordered]@{
        package_integrity_pass = $true
        code_head_binding_pass = ($head -ceq [string]$syntheticPackage.code_commit -and $head -ceq [string]$syntheticPackage.expected_package_parent)
        worktree_clean = $true
        host_resource_guard_pass = ($memory.state -eq 'HOST_MEMORY_OK' -and $guard.state -eq 'HOST_GUARD_OK')
        required_volumes_resolved = ($baseline.state -eq 'BACKING_DEVICE_OK' -and $observationPassed -and @($currentMap.volumes).Count -eq 3 -and @($currentMap.devices).Count -gt 0)
        backing_device_identity_stable = ($null -ne $baselineMap -and $null -ne $currentMap -and $baselineMap.signature -ceq $currentMap.signature)
        device_health_observation_pass = $observationPassed
        event_log_baseline_established = ($baseline.state -eq 'BACKING_DEVICE_OK' -and $null -ne $baseline.cursor_record_id -and -not [string]::IsNullOrWhiteSpace([string]$baseline.baseline_at_utc))
        event_log_cursor_not_saturated = $cursorValid
        device_event_attribution_complete = $relevantEventsAvailable
        no_relevant_event_after_baseline = ($observationPassed -and @($device.relevant_events).Count -eq 0)
        event_monitoring_ready = ($observationPassed -and $cursorValid -and $device.event_query_succeeded -eq $true)
        runtime_progress_watchdog_active = ($syntheticPackage.progress_heartbeat_seconds -eq 5 -and $syntheticPackage.progress_startup_timeout_seconds -eq 10 -and $syntheticPackage.progress_runtime_stale_timeout_seconds -eq 15 -and $syntheticPackage.measurement_administrative_stop_seconds -eq 3459 -and -not $syntheticPackage.automatic_retry -and -not $syntheticPackage.automatic_second_attempt)
        no_competing_heavy_jobs = ($busy.Count -eq 0)
        resource_limits_match_package = ($heavyConcurrencySetting -ceq '1' -and $syntheticPackage.rss_cap_bytes -eq 603979776 -and $syntheticPackage.minimum_free_ram_bytes -eq 1140850688 -and $syntheticPackage.minimum_commit_headroom_bytes -eq 1140850688 -and $syntheticPackage.cumulative_logical_read_io_cap_bytes -eq 68719476736 -and $syntheticPackage.max_heavy_concurrency -eq 1)
        source_identity = $syntheticPackage.source_identity
        baseline_cursor_record_id = if ($null -ne $baseline.cursor_record_id) { [long]$baseline.cursor_record_id } else { $null }
        current_cursor_record_id = if ($null -ne $device.next_cursor_record_id) { [long]$device.next_cursor_record_id } else { $null }
        current_oldest_record_id = if ($null -ne $device.current_oldest_record_id) { [long]$device.current_oldest_record_id } else { $null }
        baseline_at_utc = [string]$baseline.baseline_at_utc
        observed_at_utc = [string]$device.observed_at_utc
        observer_candidate_events = @($device.new_events)
    }
    $runtime = Add-R4B1C2RuntimeEligibilityBindings -RuntimeObservations $runtime `
        -Package ([pscustomobject]$syntheticPackage) -PackageSha256 $packageSha256 `
        -CodeParentHead $head -DeliveryHead $head -LaunchHead $head -Baseline $baseline `
        -DeviceObservation $device -HostMemoryDecision $memory -HostGuardDecision $guard
    $runtimeJson = ConvertTo-Json -InputObject $runtime -Depth 30 -Compress
    $qualifierCode = @'
import json
import sys
from pathlib import Path
from tools.market_data.r4b1c2_eligibility import adjudicate_successor_eligibility, canonical_sha256

package_path = Path(sys.argv[1])
package = json.loads(package_path.read_text(encoding="utf-8"))
package_sha256 = sys.argv[2]
observations = json.load(sys.stdin)
observations["code_sha256_manifest_sha256"] = canonical_sha256(package["code_sha256"])
evidence = adjudicate_successor_eligibility(
    package, package_sha256=package_sha256, runtime_observations=observations
)
print(json.dumps(evidence, sort_keys=True, separators=(",", ":")))
'@
    $inheritedPythonPath = @($env:PYTHONPATH -split ';' | Where-Object { $_ })
    $env:PYTHONPATH = (@($root, (Join-Path $root 'src')) + $inheritedPythonPath | Select-Object -Unique) -join ';'
    $evidenceJson = ($runtimeJson | & $python -c $qualifierCode $packagePath $packageSha256) -join "`n"
    if ($LASTEXITCODE -ne 0) { throw "Production eligibility adjudication failed with exit code $LASTEXITCODE." }
    $evidence = $evidenceJson | ConvertFrom-Json -ErrorAction Stop
    $runtimeEvidence = $evidence.runtime_observations
    if ($runtimeEvidence.device_event_query_succeeded -eq $true -and
        $runtimeEvidence.relevant_new_events -isnot [System.Array]) {
        throw 'Production runtime serializer did not preserve a successful event query as a typed list.'
    }
    if ($runtimeEvidence.device_event_query_succeeded -ne $true -and
        $runtimeEvidence.relevant_new_events -is [System.Array]) {
        throw 'Production runtime serializer represented an unavailable event query as a list.'
    }
    if ($evidence.authorization_eligibility -eq 'ELIGIBLE' -and
        $runtimeEvidence.relevant_new_events.Count -ne 0) {
        throw 'Eligible production evidence must contain an explicitly empty relevant-event list.'
    }
    if (($runtimeEvidence.baseline_device_mapping_signature -and
            $runtimeEvidence.baseline_device_mapping_signature -notmatch '^[0-9a-f]{64}$') -or
        ($runtimeEvidence.current_device_mapping_signature -and
            $runtimeEvidence.current_device_mapping_signature -notmatch '^[0-9a-f]{64}$') -or
        ($evidence.authorization_eligibility -eq 'ELIGIBLE' -and
            $runtimeEvidence.baseline_device_mapping_signature -cne $runtimeEvidence.current_device_mapping_signature)) {
        throw 'Production runtime serializer did not emit a stable canonical SHA-256 mapping signature.'
    }
    $qualificationResult = switch ([string]$evidence.authorization_eligibility) {
        'ELIGIBLE' { 'PASS' }
        'BLOCKED' { 'BLOCKED' }
        default { 'UNRESOLVED' }
    }
    $relevantEventsForReceipt = $null
    if ($runtimeEvidence.relevant_new_events -is [System.Array]) {
        $relevantEventsForReceipt = [object[]]$runtimeEvidence.relevant_new_events
    }
    $qualificationReceipt = [pscustomobject]@{
        schema = 'ov1.r4b1c2.runtime-eligibility-production-nonlaunch-qualification.v1'
        result = $qualificationResult
        package_id = $evidence.package_id
        package_sha256 = $packageSha256
        launch_head = $head
        authorization_eligibility = $evidence.authorization_eligibility
        runtime_observations_sha256 = $evidence.runtime_observations_sha256
        device_mapping_contract = $evidence.runtime_observations.device_mapping_contract
        device_mapping_signature_algorithm = $evidence.runtime_observations.device_mapping_signature_algorithm
        device_mapping_signature = $evidence.device_mapping_signature
        relevant_events = $relevantEventsForReceipt
        reason_codes = @($evidence.reason_codes)
        event_query_succeeded = $runtimeEvidence.device_event_query_succeeded
        host_memory_guard_state = $runtimeEvidence.host_memory_guard_state
        host_guard_state = $runtimeEvidence.host_guard_state
        measured_volume_roles = if ($null -ne $runtimeEvidence.current_device_mapping) {
            @($runtimeEvidence.current_device_mapping.volumes.role | Sort-Object)
        } else { $null }
        measurement_child_started = $false
        authorization_created = $false
        heavy_workload_started = $false
        r4b2_ready = $false
        live_status = 'BLOCKED'
    }
    $qualificationJson = ConvertTo-Json -InputObject $qualificationReceipt -Depth 6
    $qualificationRoundTrip = $qualificationJson | ConvertFrom-Json -ErrorAction Stop
    if ($runtimeEvidence.device_event_query_succeeded -eq $true -and
        $qualificationRoundTrip.relevant_events -isnot [System.Array]) {
        throw 'Production qualification summary did not preserve the successful event list through JSON round-trip.'
    }
    if ($evidence.authorization_eligibility -eq 'ELIGIBLE' -and
        $qualificationRoundTrip.relevant_events.Count -ne 0) {
        throw 'Eligible production qualification summary must contain an empty relevant-event array.'
    }
    $qualificationJson
} finally {
    if (Test-Path -LiteralPath $packagePath -PathType Leaf) {
        Remove-Item -LiteralPath $packagePath -Force
    }
}
