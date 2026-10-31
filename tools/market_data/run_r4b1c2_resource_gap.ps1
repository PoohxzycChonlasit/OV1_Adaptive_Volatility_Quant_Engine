param(
    [string]$Repository = 'F:\quant\OV1_Adaptive_Volatility_Quant_Engine',
    [Parameter(Mandatory = $true)][string]$ExpectedHead,
    [Parameter(Mandatory = $true)][string]$PackageSha256,
    [switch]$PrelaunchOnly,
    [switch]$StartupQualificationOnly,
    [string]$QualificationEvidencePath,
    [ValidateSet('delayed-progress', 'immediate-progress', 'exit-zero-before-progress', 'exit-nonzero-before-progress', 'cancel-starting', 'watchdog-starting', 'wrapper-exception')]
    [string]$QualificationScenario = 'delayed-progress',
    [string]$AuthorizationReceipt
)

$ErrorActionPreference = 'Stop'
$taskId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-010-PREPARATION'
$packageId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-010'
$package011Id = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-011'
$package012Id = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-012'
$package013Id = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-013'
$package014Id = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-014'
$package010TaskId = $taskId
$package011TaskId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-011-PREPARATION'
$package012TaskId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-012-PREPARATION'
$package013TaskId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-013-PREPARATION'
$package014TaskId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-014-PREPARATION'
$expectedBranch = 'task/ov1-001-historical-live-readonly-feasibility'
$expectedMain = '9daab97bfa9952436a649cceec78319cba2cb8bb'
$package010Relative = 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREP\owner-run-package.json'
$package011Relative = 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_011_PREP\owner-run-package.json'
$package012Relative = 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_012_PREP\owner-run-package.json'
$package013Relative = 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_013_PREP\owner-run-package.json'
$package014Relative = 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_014_PREP\owner-run-package.json'
$packageRelative = $package010Relative
$packagePath = Join-Path $Repository $packageRelative
$nativePath = Join-Path $Repository 'tools\market_data\r4b1c2_resource_gap_native.cs'
$helperPath = Join-Path $Repository 'tools\market_data\r4b1c2_resource_gap_helpers.ps1'
$planPath = Join-Path $Repository 'evidence\OV1-001\R4B1C_RESOURCE_CONTRACT\r4b2-resource-plan-v1.json'
$sourcePath = Join-Path $Repository 'evidence\OV1-001\public_four_hour_rerun\20260930T120436Z-adc7adb1b7'
$existingSpool = Join-Path $Repository 'evidence\OV1-001\public_four_hour_rerun\.ov1-replay-spools\spool-b4fe5c1135284d7d94a708c587c1a044'
$r4Receipt = Join-Path $Repository 'evidence\OV1-001\R4_NONPROMOTABLE_DIAGNOSTIC\OV1-001_R4_EVIDENCE_RECEIPT.json'
$captureReceipt = Join-Path $Repository 'evidence\OV1-001\OV1-001_FOUR_HOUR_CAPTURE_EVIDENCE_RECEIPT.json'
$r2Receipt = Join-Path $Repository 'evidence\OV1-001\OV1-001_R2_EVIDENCE_RECEIPT.json'
$output = $null
$packageAuthorizationPath = $null
$persistentOneUsePath = $null
$osPeakPath = $null
$wrapperIoPath = $null
$wrapperPhasePath = $null
$heartbeatHistoryPath = $null
$venvPython = Join-Path $Repository '.venv\Scripts\python.exe'
$wrapperExceptionOccurred = $false
$wrapperExceptionText = $null
$script:wrapperFailureEvidence = $null
$script:artifactPathValidation = $null
$prelaunchPassed = $false
$childStarted = $false
$consumptionComplete = $false
$terminalReason = 'PRECHECK'
$measurementResult = 'NOT_STARTED'
$measurementExitCode = $null
$supervisor = $null
$finalSnapshot = $null
$finalOwnerSample = $null
$sampleWriter = $null
$wrapperCreation = $null
$wrapperParentPid = $null
$wrapperParentCreation = $null
$authorization = $null
$authorizationSha = $null
$attemptId = $null
$measurementChildPid = $null
$lastValidProgress = $null
$lastValidProgressTicks = [long]0
$lastProgressObservation = $null
$progressTransitions = [Collections.Generic.List[object]]::new()
$progressGateFailed = $false
$startedTicks = [long]0
$currentPhase = 'PRECHECK'
$peakSampledTreeBytes = [long]0
$peakOsLifetimeTreeBytes = [long]0
$minimumFreeRam = [long]::MaxValue
$minimumFreeDisk = [long]::MaxValue
$minimumCommitHeadroom = [long]::MaxValue
$hostGuardContract = 'ov1.r4b1c2.whole-host-resource-guard.v1'
$hostMemoryObservation = $null
$hostMemoryDecision = $null
$backingDevicePaths = $null
$backingDeviceBaseline = $null
$backingDeviceObservation = $null
$hostGuardDecision = $null
$hostGuardFailure = $null
$script:runtimeEligibilityEvidence = $null
$script:runtimeEligibilityObservations = $null
$script:lowResourcePolicyEvidence = $null
$script:heavyConcurrencySetting = if ($null -eq $env:OV1_MAX_HEAVY_CONCURRENCY) {
    '1'
} else {
    [string]$env:OV1_MAX_HEAVY_CONCURRENCY
}
$pendingDeviceEvents = @()
$progressDeviceClassification = 'PROGRESS_NOT_STALE'
$sampleCount = 0
$pythonPathWasSet = Test-Path Env:PYTHONPATH
$oldPythonPath = $env:PYTHONPATH
$wrapperPhaseEvents = [Collections.Generic.List[object]]::new()
$cancelState = [hashtable]::Synchronized(@{ Value = $false })
$cancelHandler = [System.ConsoleCancelEventHandler]{
    param($sender, $eventArgs)
    $eventArgs.Cancel = $true
    $cancelState.Value = $true
}

function Invoke-R4B1C2Git {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $value = & git @Arguments 2>&1
    if ($LASTEXITCODE -ne 0) { throw "git $($Arguments -join ' ') failed: $($value -join ' ')" }
    return @($value | ForEach-Object { [string]$_ })
}

function Get-R4B1C2SafeJson {
    param([Parameter(Mandatory = $true)][object]$Value)
    return $Value | ConvertTo-Json -Depth 40 -Compress
}

function Get-R4B1C2ProcessCreationFiletime {
    param([int]$ProcessId)
    $sample = [Ov1R4B1C2Native+Supervisor]::OwnerSample([uint32]$ProcessId)
    return [long]$sample.creation_filetime
}

function ConvertTo-R4B1C2NativeArgument {
    param([Parameter(Mandatory = $true)][AllowEmptyString()][string]$Value)
    if ($Value.Length -eq 0) { return '""' }
    $escaped = $Value.Replace('"', '\"')
    return '"' + $escaped + '"'
}

function Get-R4B1C2RuntimePythonInfo {
    param([Parameter(Mandatory = $true)][string]$VirtualEnvironmentPython)
    $probe = & $VirtualEnvironmentPython -c "import json,sys; print(json.dumps({'base':getattr(sys,'_base_executable',None) or sys.executable,'sites':[p for p in sys.path if p.endswith('site-packages')]}))"
    if ($LASTEXITCODE -ne 0) { throw 'Unable to identify the actual venv Python interpreter.' }
    try { $info = ($probe | Select-Object -Last 1) | ConvertFrom-Json -ErrorAction Stop }
    catch { throw 'The venv Python interpreter identity probe returned invalid JSON.' }
    $base = [string]$info.base
    if ([string]::IsNullOrWhiteSpace($base) -or -not (Test-Path -LiteralPath $base -PathType Leaf)) {
        throw "Base Python executable missing: $base"
    }
    $base = (Resolve-Path -LiteralPath $base -ErrorAction Stop).Path
    $sitePackages = @($info.sites | ForEach-Object {
        $candidate = [string]$_
        if (-not [string]::IsNullOrWhiteSpace($candidate) -and
            (Test-Path -LiteralPath $candidate -PathType Container)) {
            (Resolve-Path -LiteralPath $candidate -ErrorAction Stop).Path
        }
    } | Select-Object -Unique)
    if ($sitePackages.Count -eq 0) { throw 'The venv Python interpreter reported no existing site-packages directory.' }
    [pscustomobject]@{ executable = $base; site_packages = $sitePackages }
}

function Set-R4B1C2RuntimePythonPath {
    param(
        [Parameter(Mandatory = $true)][string]$RepositoryPath,
        [Parameter(Mandatory = $true)][string[]]$SitePackages
    )
    $inherited = @($env:PYTHONPATH -split ';' | Where-Object { $_ })
    $paths = @($RepositoryPath, (Join-Path $RepositoryPath 'src')) + $SitePackages + $inherited
    $env:PYTHONPATH = ($paths | Select-Object -Unique) -join ';'
}

function Invoke-R4B1C2SuccessorEligibility {
    param(
        [Parameter(Mandatory = $true)][object]$Package,
        [Parameter(Mandatory = $true)][object]$SourceMetadata,
        [Parameter(Mandatory = $true)][object]$BusyProcesses,
        [Parameter(Mandatory = $true)][string]$DeliveryHead,
        [Parameter(Mandatory = $true)][string]$CodeParent
    )
    $baseline = $script:backingDeviceBaseline
    $device = $script:backingDeviceObservation
    $memory = $script:hostMemoryDecision
    $guard = $script:hostGuardDecision
    $mappingSignature = if ($null -ne $baseline.mapping) { [string]$baseline.mapping.signature } else { $null }
    $currentMappingSignature = if ($null -ne $device.current_mapping_signature) {
        [string]$device.current_mapping_signature
    } else { $null }
    $baselineCursor = if ($null -ne $baseline.cursor_record_id) { [long]$baseline.cursor_record_id } else { $null }
    $currentCursor = if ($null -ne $device.next_cursor_record_id) { [long]$device.next_cursor_record_id } else { $null }
    $oldestCursor = if ($null -ne $device.current_oldest_record_id) { [long]$device.current_oldest_record_id } else { $null }
    $latestCursor = if ($null -ne $device.current_latest_record_id) { [long]$device.current_latest_record_id } else { $null }
    $cursorValid = (
        $null -ne $baselineCursor -and $null -ne $currentCursor -and $null -ne $oldestCursor -and
        $null -ne $latestCursor -and $baselineCursor -ge 0 -and $currentCursor -ge $baselineCursor -and
        $oldestCursor -ge 0 -and $oldestCursor -le ($baselineCursor + 1) -and
        $latestCursor -ge $baselineCursor -and $latestCursor -lt [long]::MaxValue -and
        $baselineCursor -lt [long]::MaxValue -and $currentCursor -lt [long]::MaxValue
    )
    $mappedVolumes = if ($null -ne $device.current_mapping) { @($device.current_mapping.volumes) } else { @() }
    $mappedDevices = if ($null -ne $device.current_mapping) { @($device.current_mapping.devices) } else { @() }
    $newEvents = @($device.new_events)
    $observationPassed = ([string]$device.state -eq 'BACKING_DEVICE_OK')
    $lowResourceThreadNames = @(
        'BLIS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS',
        'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS'
    )
    $runtimeObservations = [ordered]@{
        package_integrity_pass = ($SourceMetadata.result -eq 'PASS_METADATA_ONLY')
        code_head_binding_pass = (
            $CodeParent -ceq [string]$Package.code_commit -and
            [string]$Package.expected_package_parent -ceq $CodeParent -and
            $DeliveryHead -ceq $script:launchHead
        )
        worktree_clean = $script:launchWorktreeClean
        host_resource_guard_pass = (
            $null -ne $memory -and $memory.state -eq 'HOST_MEMORY_OK' -and
            $null -ne $guard -and $guard.state -eq 'HOST_GUARD_OK'
        )
        required_volumes_resolved = (
            $baseline.state -eq 'BACKING_DEVICE_OK' -and $observationPassed -and
            $mappedVolumes.Count -eq 3 -and $mappedDevices.Count -gt 0
        )
        backing_device_identity_stable = (
            $null -ne $mappingSignature -and $null -ne $currentMappingSignature -and
            $mappingSignature -ceq $currentMappingSignature
        )
        device_health_observation_pass = $observationPassed
        event_log_baseline_established = (
            $baseline.state -eq 'BACKING_DEVICE_OK' -and $null -ne $baselineCursor -and
            -not [string]::IsNullOrWhiteSpace([string]$baseline.baseline_at_utc)
        )
        event_log_cursor_not_saturated = $cursorValid
        device_event_attribution_complete = (
            $observationPassed -or ($newEvents.Count -gt 0 -and $null -ne $device.affected_device)
        )
        no_relevant_event_after_baseline = $observationPassed
        event_monitoring_ready = ($observationPassed -and $cursorValid)
        runtime_progress_watchdog_active = (
            [double]$Package.progress_heartbeat_seconds -eq 5 -and
            [double]$Package.progress_startup_timeout_seconds -eq 10 -and
            [double]$Package.progress_runtime_stale_timeout_seconds -eq 15 -and
            [long]$Package.measurement_administrative_stop_seconds -eq 3459 -and
            $Package.automatic_retry -eq $false -and $Package.automatic_second_attempt -eq $false
        )
        no_competing_heavy_jobs = (@($BusyProcesses).Count -eq 0)
        resource_limits_match_package = (
            $script:heavyConcurrencySetting -ceq '1' -and
            [long]$Package.rss_cap_bytes -eq 603979776 -and
            [long]$Package.minimum_free_ram_bytes -eq 1140850688 -and
            [long]$Package.minimum_commit_headroom_bytes -eq 1140850688 -and
            [long]$Package.cumulative_logical_read_io_cap_bytes -eq 68719476736 -and
            [int]$Package.max_heavy_concurrency -eq 1 -and
            ($Package.package_id -ne $package014Id -or (
                $null -ne $script:lowResourcePolicyEvidence -and
                $script:lowResourcePolicyEvidence.resource_profile_id -ceq 'LOW_RESOURCE_V1' -and
                $script:lowResourcePolicyEvidence.cpu_budget_mode -ceq 'ONE_LOGICAL_CORE_EQUIVALENT' -and
                [double]$script:lowResourcePolicyEvidence.cpu_budget_cores -eq 1.0 -and
                [uint32]$script:lowResourcePolicyEvidence.heavy_concurrency -eq 1 -and
                [uint32]$script:lowResourcePolicyEvidence.worker_process_concurrency -eq 1 -and
                [uint32]$script:lowResourcePolicyEvidence.worker_thread_concurrency -eq 1 -and
                $script:lowResourcePolicyEvidence.cpu_control_configured_and_queried -eq $true -and
                $script:lowResourcePolicyEvidence.process_priority_configured_for_child -eq $true -and
                [uint32]$script:lowResourcePolicyEvidence.logical_processor_count -eq [uint32]$Package.resource_profile.logical_processor_count -and
                [uint32]$script:lowResourcePolicyEvidence.cpu_rate_basis_points -eq [uint32]$Package.resource_profile.cpu_rate_basis_points -and
                [uint32]$script:lowResourcePolicyEvidence.cpu_rate_control_flags -eq 5 -and
                [uint32]$script:lowResourcePolicyEvidence.process_priority_class -eq 16384 -and
                (@($script:lowResourcePolicyEvidence.child_thread_environment.Keys | Sort-Object) -join '|') -ceq ($lowResourceThreadNames -join '|') -and
                @($lowResourceThreadNames | Where-Object {
                    [string]$script:lowResourcePolicyEvidence.child_thread_environment[$_] -cne '1'
                }).Count -eq 0
            ))
        )
        low_resource_v1_policy_probe = $script:lowResourcePolicyEvidence
        delivery_head = $DeliveryHead
        source_identity = [string]$Package.source_identity
        baseline_device_mapping_signature = $mappingSignature
        current_device_mapping_signature = $currentMappingSignature
        baseline_cursor_record_id = $baselineCursor
        current_cursor_record_id = $currentCursor
        current_oldest_record_id = $oldestCursor
        baseline_at_utc = [string]$baseline.baseline_at_utc
        observed_at_utc = [string]$device.observed_at_utc
        observer_candidate_events = $newEvents
        runtime_device_mapping = if ($null -ne $device.current_mapping) { $device.current_mapping } else { $null }
    }
    $runtimeObservations = Add-R4B1C2RuntimeEligibilityBindings `
        -RuntimeObservations $runtimeObservations -Package $Package -PackageSha256 $PackageSha256 `
        -CodeParentHead $CodeParent -DeliveryHead $DeliveryHead -LaunchHead $script:launchHead `
        -Baseline $baseline -DeviceObservation $device -HostMemoryDecision $memory -HostGuardDecision $guard
    $script:runtimeEligibilityObservations = $runtimeObservations
    $json = $runtimeObservations | ConvertTo-Json -Depth 24 -Compress
    $arguments = @(
        '-m', 'tools.market_data.profile_r4b1c2_resource_gap009',
        '--package', $packagePath,
        '--package-sha256', $PackageSha256.ToLowerInvariant(),
        '--adjudicate-runtime-eligibility'
    )
    $outputLines = $json | & $python @arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Package $($Package.package_id) runtime eligibility adjudication failed with exit code $LASTEXITCODE."
    }
    try { $evidence = ($outputLines -join "`n") | ConvertFrom-Json -ErrorAction Stop }
    catch { throw "Package $($Package.package_id) runtime eligibility adjudication returned invalid JSON." }
    if ($evidence.package_id -ne $Package.package_id -or
        $evidence.package_sha256 -ne $PackageSha256.ToLowerInvariant() -or
        $evidence.delivery_head -cne $DeliveryHead -or
        $evidence.launch_head -cne $script:launchHead -or
        $evidence.expected_code_head -cne $CodeParent -or
        $evidence.source_identity -cne [string]$Package.source_identity) {
        throw "Package $($Package.package_id) runtime eligibility evidence does not bind package, source, and delivery HEAD."
    }
    $script:runtimeEligibilityEvidence = $evidence
    return $evidence
}

function Write-R4B1C2Heartbeat {
    param(
        [Parameter(Mandatory = $true)][object]$Snapshot,
        [Parameter(Mandatory = $true)][object]$OwnerSample,
        [Parameter(Mandatory = $true)][long]$AvailableRam,
        [Parameter(Mandatory = $true)][long]$FreeDisk,
        [Parameter(Mandatory = $true)][object]$ProgressObservation,
        [AllowNull()][object]$HostMemoryObservation = $null,
        [AllowNull()][object]$BackingDeviceObservation = $null,
        [AllowNull()][object]$HostGuardDecision = $null,
        [object[]]$NewDeviceEvents = @()
    )
    $treeCurrent = [long]$Snapshot.sampled_tree_current_working_set_bytes + [long]$OwnerSample.current_working_set_bytes
    $treeLifetime = [long]$Snapshot.conservative_lifetime_peak_sum_bytes + [long]$OwnerSample.os_lifetime_peak_working_set_bytes
    $elapsed = ([Diagnostics.Stopwatch]::GetTimestamp() - $startedTicks) / [Diagnostics.Stopwatch]::Frequency
    $progressFields = New-R4B1C2HeartbeatProgressFields -Observation $ProgressObservation
    $heartbeat = [ordered]@{
        task_id = $taskId; package_id = $packageId; heartbeat_utc = [DateTime]::UtcNow.ToString('o')
        current_phase = $currentPhase; progress_available = $progressFields.progress_available
        progress_state = $progressFields.progress_state; progress_failure_reason = $progressFields.progress_failure_reason
        child_progress = $progressFields.child_progress; raw_cursor = $progressFields.raw_cursor
        normalized_cursor = $progressFields.normalized_cursor; traversal = $progressFields.traversal
        cumulative_logical_read_io_bytes = $progressFields.cumulative_logical_read_io_bytes
        cumulative_logical_write_io_bytes = $progressFields.cumulative_logical_write_io_bytes
        sampled_current_process_tree_rss_bytes = $treeCurrent
        sampled_peak_process_tree_rss_bytes = $peakSampledTreeBytes
        os_lifetime_peak_process_tree_rss_sum_bytes = $treeLifetime
        minimum_available_ram_bytes = $AvailableRam; minimum_free_disk_bytes = $FreeDisk
        commit_headroom_bytes = if ($null -ne $HostMemoryObservation) { $HostMemoryObservation.commit_headroom_bytes } else { $null }
        commit_headroom_reserve_bytes = if ($null -ne $HostMemoryObservation) { $HostMemoryObservation.minimum_commit_headroom_bytes } else { $null }
        resource_guard_state = if ($null -eq $HostGuardDecision) { 'NOT_OBSERVED_SYNTHETIC' } elseif ($HostGuardDecision.state -eq 'HOST_GUARD_OK') { 'PASS' } else { [string]$HostGuardDecision.state }
        host_guard_contract = $hostGuardContract; host_memory_observation = $HostMemoryObservation
        backing_device_observation = $BackingDeviceObservation; new_backing_device_events = @($NewDeviceEvents)
        progress_device_classification = if ($null -ne $HostGuardDecision) { $HostGuardDecision.progress_device_classification } else { 'NOT_OBSERVED_SYNTHETIC' }
        elapsed_seconds = $elapsed; watchdog_seconds = 3459
        job_active_processes = $Snapshot.job_active_processes
        low_resource_v1_job_policy = if ($Snapshot.resource_profile_id -eq 'LOW_RESOURCE_V1') {
            [pscustomobject]@{
                logical_processor_count = $Snapshot.logical_processor_count
                cpu_rate_control_flags = $Snapshot.cpu_rate_control_flags
                cpu_rate_basis_points = $Snapshot.cpu_rate_basis_points
                process_priority_class = $Snapshot.process_priority_class
                process_priority_name = $Snapshot.process_priority_name
                child_thread_environment = $Snapshot.child_thread_environment
            }
        } else { $null }
        child_terminal_state = $progressFields.child_terminal_state
    }
    $path = [string]$artifactPaths.heartbeat
    [void](Write-R4B1C2AtomicJson -Path $path -Value $heartbeat -Class 'HEARTBEAT')
    $line = (Get-R4B1C2SafeJson -Value $heartbeat) + "`n"
    [IO.File]::AppendAllText($heartbeatHistoryPath, $line, [Text.UTF8Encoding]::new($false))
    Add-R4B1C2IoObservation -Path $heartbeatHistoryPath -Direction write `
        -Bytes ([Text.Encoding]::UTF8.GetByteCount($line)) -Class 'HEARTBEAT'
}

function Write-R4B1C2ResourceSample {
    param(
        [object]$Snapshot, [object]$OwnerSample, [long]$AvailableRam, [long]$FreeDisk,
        [AllowNull()][object]$HostMemoryObservation = $null,
        [AllowNull()][object]$BackingDeviceObservation = $null,
        [AllowNull()][object]$HostGuardDecision = $null,
        [object[]]$NewDeviceEvents = @()
    )
    $treeCurrent = [long]$Snapshot.sampled_tree_current_working_set_bytes + [long]$OwnerSample.current_working_set_bytes
    $treeLifetime = [long]$Snapshot.conservative_lifetime_peak_sum_bytes + [long]$OwnerSample.os_lifetime_peak_working_set_bytes
    $script:peakSampledTreeBytes = [Math]::Max($script:peakSampledTreeBytes, $treeCurrent)
    $script:peakOsLifetimeTreeBytes = [Math]::Max($script:peakOsLifetimeTreeBytes, $treeLifetime)
    $sample = [ordered]@{
        sample_index = $script:sampleCount + 1; monotonic_ticks = [Diagnostics.Stopwatch]::GetTimestamp()
        sample_utc = [DateTime]::UtcNow.ToString('o'); phase = $currentPhase
                owner_wrapper = $OwnerSample; job = $Snapshot; current_tree_working_set_bytes = $treeCurrent
        low_resource_v1_job_policy = if ($Snapshot.resource_profile_id -eq 'LOW_RESOURCE_V1') {
            [pscustomobject]@{
                logical_processor_count = $Snapshot.logical_processor_count
                cpu_rate_control_flags = $Snapshot.cpu_rate_control_flags
                cpu_rate_basis_points = $Snapshot.cpu_rate_basis_points
                process_priority_class = $Snapshot.process_priority_class
                process_priority_name = $Snapshot.process_priority_name
                child_thread_environment = $Snapshot.child_thread_environment
                process_priority_classes = @($Snapshot.processes | ForEach-Object {
                    [pscustomobject]@{ pid = $_.pid; priority_class = $_.priority_class }
                })
            }
        } else { $null }
        sampled_tree_peak_rss_bytes = $script:peakSampledTreeBytes
        os_lifetime_peak_tree_sum_bytes = $treeLifetime
        rss_cap_bytes = 603979776; available_ram_bytes = $AvailableRam; free_disk_bytes = $FreeDisk
        host_guard_contract = $hostGuardContract; host_memory_observation = $HostMemoryObservation
        backing_device_observation = $BackingDeviceObservation; new_backing_device_events = @($NewDeviceEvents)
        progress_device_classification = if ($null -ne $HostGuardDecision) { $HostGuardDecision.progress_device_classification } else { 'NOT_OBSERVED_SYNTHETIC' }
        host_guard_state = if ($null -ne $HostGuardDecision) { [string]$HostGuardDecision.state } else { 'NOT_OBSERVED_SYNTHETIC' }
    }
    $path = [string]$artifactPaths.resource_samples
    $line = (Get-R4B1C2SafeJson -Value $sample) + "`n"
    [IO.File]::AppendAllText($path, $line, [Text.UTF8Encoding]::new($false))
    Add-R4B1C2IoObservation -Path $path -Direction write -Bytes ([Text.Encoding]::UTF8.GetByteCount($line)) -Class 'RESOURCE_SAMPLES'
    $script:sampleCount++
}

if ($StartupQualificationOnly) {
    $qualificationException = $null
    $qualificationResult = 'INCOMPLETE'
    $qualificationReason = 'QUALIFICATION_NOT_FINISHED'
    $qualificationTerminalPath = $null
    $qualificationChildPath = Join-Path $Repository 'tests\fixtures\r4b1c2_delayed_progress_child.py'
    $qualificationRoots = @(
        [IO.Path]::GetFullPath((Join-Path $Repository 'evidence\OV1-001\R4B1C2_PACKAGE009_STARTUP_QUALIFICATION')),
        [IO.Path]::GetFullPath((Join-Path $Repository 'evidence\OV1-001\R4B1C2_PACKAGE011_STARTUP_QUALIFICATION')),
        [IO.Path]::GetFullPath((Join-Path $Repository 'evidence\OV1-001\R4B1C2_PACKAGE012_STARTUP_QUALIFICATION')),
        [IO.Path]::GetFullPath((Join-Path $Repository 'evidence\OV1-001\R4B1C2_PACKAGE013_STARTUP_QUALIFICATION'))
    )
    if ([string]::IsNullOrWhiteSpace($QualificationEvidencePath)) {
        $QualificationEvidencePath = Join-Path $qualificationRoots[1] ("run-{0}" -f [Guid]::NewGuid().ToString('N'))
    }
    try {
        if ($PrelaunchOnly -or -not [string]::IsNullOrWhiteSpace($AuthorizationReceipt)) {
            throw 'Startup qualification cannot be combined with production prelaunch or authorization inputs.'
        }
        $Repository = (Resolve-Path -LiteralPath $Repository -ErrorAction Stop).Path
        if ((Get-Location).Path -ne $Repository) { throw 'Current working directory does not equal the repository root.' }
        if ($ExpectedHead -notmatch '^[0-9a-f]{40}$' -or $PackageSha256 -notmatch '^[0-9a-f]{64}$') {
            throw 'Qualification HEAD or digest argument is malformed.'
        }
        . $helperPath
        $qualificationPath = [IO.Path]::GetFullPath($QualificationEvidencePath)
        $allowedQualificationPath = @($qualificationRoots | Where-Object {
            $qualificationPath.StartsWith($_.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)
        }).Count -eq 1
        if (-not $allowedQualificationPath -or
            (Test-Path -LiteralPath $qualificationPath)) {
            throw 'Qualification output must be a fresh child of a dedicated successor package startup evidence directory.'
        }
        $currentHead = Get-R4B1C2SingleLine -Lines @(& git rev-parse HEAD) -Context 'qualification HEAD'
        if ($currentHead -cne $ExpectedHead.ToLowerInvariant()) { throw 'Qualification HEAD differs from the supplied repository identity.' }
        [void][IO.Directory]::CreateDirectory($qualificationPath)
        $script:output = $qualificationPath
        $script:heartbeatHistoryPath = Join-Path $qualificationPath 'owner-wrapper-heartbeat-history.jsonl'
        $script:artifactPaths = @{
            heartbeat = Join-Path $qualificationPath 'owner-wrapper-heartbeat.json'
            resource_samples = Join-Path $qualificationPath 'process-tree-resource-samples.jsonl'
        }
        $script:taskId = 'OV1-001-R4B1C2-STARTUP-QUALIFICATION'
        $script:packageId = 'OV1-001-R4B1C2-STARTUP-QUALIFICATION-SYNTHETIC'
        $script:currentPhase = 'CHILD_STARTUP'
        $script:startedTicks = [Diagnostics.Stopwatch]::GetTimestamp()
        $script:peakSampledTreeBytes = [long]0
        $script:peakOsLifetimeTreeBytes = [long]0
        $script:sampleCount = 0
        $script:attemptId = [Guid]::NewGuid().ToString('D')
        $script:progressTransitions = [Collections.Generic.List[object]]::new()
        $script:progressGateFailed = $false
        Add-Type -Path $nativePath -ErrorAction Stop
        $pythonInfo = Get-R4B1C2RuntimePythonInfo -VirtualEnvironmentPython $venvPython
        $python = [string]$pythonInfo.executable
        $scenario = switch ($QualificationScenario) {
            'immediate-progress' { 'immediate' }
            'exit-zero-before-progress' { 'exit-zero' }
            'exit-nonzero-before-progress' { 'exit-nonzero' }
            default { 'delayed' }
        }
        $delaySeconds = if ($scenario -eq 'immediate') { '0' } elseif ($scenario -in @('exit-zero', 'exit-nonzero')) { '0.75' } else { '6.5' }
        if ($QualificationScenario -in @('cancel-starting', 'watchdog-starting', 'wrapper-exception')) { $delaySeconds = '60' }
        $arguments = @($qualificationChildPath, '--output', $qualificationPath,
            '--attempt-id', $attemptId, '--delay-seconds', $delaySeconds, '--scenario', $scenario)
        $argumentLine = ($arguments | ForEach-Object { ConvertTo-R4B1C2NativeArgument -Value ([string]$_) }) -join ' '
        $oldPythonPath = $env:PYTHONPATH
        $pythonPathWasSet = Test-Path Env:PYTHONPATH
        Set-R4B1C2RuntimePythonPath -RepositoryPath $Repository -SitePackages @($pythonInfo.site_packages)
        $stdoutPath = Join-Path $qualificationPath 'synthetic-child.stdout.log'
        $stderrPath = Join-Path $qualificationPath 'synthetic-child.stderr.log'
        $qualificationLogicalProcessors = [Ov1R4B1C2Native]::LogicalProcessorCount()
        $qualificationCpuRate = [Ov1R4B1C2Native]::CpuRateBasisPointsForOneLogicalCore($qualificationLogicalProcessors)
        $script:supervisor = [Ov1R4B1C2Native]::Start($python, $argumentLine, $Repository,
            $stdoutPath, $stderrPath, [uint32]$PID, $qualificationLogicalProcessors, $qualificationCpuRate)
        $script:childStarted = $true
        $jobRootPid = [int]$supervisor.RootPid
        $progressPath = Join-Path $qualificationPath 'resource-gap-progress.json'
        $lastValid = $null
        $lastValidTicks = [long]0
        $lastObservation = $null
        $startTicks = [Diagnostics.Stopwatch]::GetTimestamp()
        $lastProgressPoll = $startTicks - [Diagnostics.Stopwatch]::Frequency
        $lastHeartbeat = $startTicks - ([Diagnostics.Stopwatch]::Frequency * 5)
        $syntheticWatchdog = if ($QualificationScenario -eq 'watchdog-starting') { 1.0 } else { 30.0 }
        $cancelIssued = $false
        $watchdogIssued = $false
        $startupHeartbeatObserved = $false
        $progressStateWhenStopped = $null
        $availableRam = [long](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory * 1024
        $driveLetter = [IO.Path]::GetPathRoot($qualificationPath).Substring(0, 1)
        $freeDisk = [long](Get-PSDrive -Name $driveLetter -ErrorAction Stop).Free
        while ($true) {
            $now = [Diagnostics.Stopwatch]::GetTimestamp()
            $elapsed = ($now - $startTicks) / [Diagnostics.Stopwatch]::Frequency
            if ($QualificationScenario -eq 'cancel-starting' -and -not $cancelIssued -and
                $startupHeartbeatObserved -and $elapsed -ge 0.75) {
                $cancelIssued = $true
                $progressStateWhenStopped = if ($null -ne $lastObservation) { $lastObservation.state } else { 'CHILD_STARTING_NO_PROGRESS_YET' }
                $qualificationReason = 'SYNTHETIC_OWNER_CANCEL_WHILE_STARTING'
                $qualificationResult = 'CANCELLED'
                $supervisor.Terminate(130)
            }
            if ($elapsed -ge $syntheticWatchdog -and $QualificationScenario -eq 'watchdog-starting' -and
                -not $watchdogIssued -and $startupHeartbeatObserved) {
                $watchdogIssued = $true
                $progressStateWhenStopped = if ($null -ne $lastObservation) { $lastObservation.state } else { 'CHILD_STARTING_NO_PROGRESS_YET' }
                $qualificationReason = 'SYNTHETIC_WATCHDOG_WHILE_STARTING'
                $qualificationResult = 'WATCHDOG'
                $supervisor.Terminate(124)
            }
            $snapshot = $supervisor.Snapshot($currentPhase)
            $ownerSample = [Ov1R4B1C2Native+Supervisor]::OwnerSample([uint32]$PID)
            Write-R4B1C2ResourceSample -Snapshot $snapshot -OwnerSample $ownerSample `
                -AvailableRam $availableRam -FreeDisk $freeDisk
            $heartbeatDue = (($now - $lastHeartbeat) / [Diagnostics.Stopwatch]::Frequency -ge 5)
            $progressUpdated = $false
            if ($null -eq $lastObservation -or ($now - $lastProgressPoll) / [Diagnostics.Stopwatch]::Frequency -ge 0.25) {
                $alive = [long]$snapshot.job_active_processes -gt 0
                $observation = Get-R4B1C2ProgressObservation -Path $progressPath `
                    -ExpectedPackageId $packageId -ExpectedPackageSha256 $PackageSha256.ToLowerInvariant() `
                    -ExpectedAttemptId $attemptId `
                    -ExpectedChildIdentities @($snapshot.processes | Select-Object pid, creation_filetime) -ChildAlive $alive `
                    -StartupElapsedSeconds $elapsed -StartupTimeoutSeconds 10 -StaleTimeoutSeconds 15 `
                    -LastValidProgress $lastValid -LastValidObservedTicks $lastValidTicks -NowTicks $now
                $lastObservation = $observation
                $lastProgressPoll = $now
                if ($observation.state -eq 'CHILD_PROGRESS_AVAILABLE') {
                    $progress = $observation.child_progress
                    $script:currentPhase = [string]$progress.phase
                    if ($observation.progress_updated) {
                        $script:progressTransitions.Add([pscustomobject]@{
                            from = if ($null -eq $lastValid) { 'CHILD_STARTING_NO_PROGRESS_YET' } else { 'CHILD_PROGRESS_AVAILABLE' }
                            to = 'CHILD_PROGRESS_AVAILABLE'; progress_sequence = [long]$progress.progress_sequence
                            observed_at_utc = [DateTime]::UtcNow.ToString('o')
                        })
                        $lastValid = $progress
                        $lastValidTicks = $now
                        $progressUpdated = $true
                        [void](Write-R4B1C2AtomicJson -Path (Join-Path $qualificationPath 'wrapper-observed-active.json') `
                            -Value ([ordered]@{ progress_sequence = [long]$progress.progress_sequence; observed_at_utc = [DateTime]::UtcNow.ToString('o') }) -Class 'HEARTBEAT')
                    }
                } elseif ($observation.state -ne 'CHILD_STARTING_NO_PROGRESS_YET' -and
                    $QualificationScenario -notin @('cancel-starting', 'watchdog-starting')) {
                    $qualificationReason = [string]$observation.state
                    $qualificationResult = 'INCOMPLETE'
                    $script:progressGateFailed = $true
                    if ($alive) { $supervisor.Terminate(125) }
                }
            }
            if ($heartbeatDue -or $progressUpdated) {
                Write-R4B1C2Heartbeat -Snapshot $snapshot -OwnerSample $ownerSample `
                    -AvailableRam $availableRam -FreeDisk $freeDisk -ProgressObservation $lastObservation
                $lastHeartbeat = [Diagnostics.Stopwatch]::GetTimestamp()
                if ($lastObservation.state -eq 'CHILD_STARTING_NO_PROGRESS_YET') {
                    $startupHeartbeatObserved = $true
                }
            }
            if ($QualificationScenario -eq 'wrapper-exception' -and $elapsed -ge 0.75 -and
                $lastObservation.state -eq 'CHILD_STARTING_NO_PROGRESS_YET') {
                throw 'Synthetic wrapper exception while child progress is absent.'
            }
            if ($snapshot.job_active_processes -eq 0 -and $supervisor.IsComplete) { break }
            if ($supervisor.IsComplete -and $snapshot.job_active_processes -gt 0) {
                $measurementAlive = if ($null -eq $lastValid) {
                    $elapsed -le 10
                } else {
                    @($snapshot.processes | Where-Object {
                        [int]$_.pid -eq [int]$lastValid.child_pid -and $null -eq $_.exit_code
                    }).Count -gt 0
                }
                if (-not $measurementAlive) {
                    $qualificationReason = 'UNEXPECTED_SYNTHETIC_DESCENDANT_OUTLIVED_CHILD'
                    $qualificationResult = 'INCOMPLETE'
                    $supervisor.Terminate(126)
                }
            }
            [Threading.Thread]::Sleep(250)
        }
        $finalSnapshot = $supervisor.Snapshot('SYNTHETIC_TERMINAL')
        $measurementChildPid = if ($null -ne $lastValid) { [int]$lastValid.child_pid } else { $jobRootPid }
        $measurementChildProcess = $finalSnapshot.processes | Where-Object { $_.pid -eq $measurementChildPid } | Select-Object -First 1
        $childExitCode = if ($null -ne $measurementChildProcess) { $measurementChildProcess.exit_code } else { $null }
        $spawnIdentityPath = Join-Path $qualificationPath 'synthetic-child-started.json'
        $spawnIdentity = $null
        if (Test-Path -LiteralPath $spawnIdentityPath -PathType Leaf) {
            try { $spawnIdentity = Get-Content -LiteralPath $spawnIdentityPath -Raw | ConvertFrom-Json -ErrorAction Stop }
            catch { $spawnIdentity = $null }
        }
        $nativeRootRecord = $finalSnapshot.processes | Where-Object { $_.pid -eq $jobRootPid } | Select-Object -First 1
        $spawnIdentityVerified = $false
        if ($null -ne $spawnIdentity -and $null -ne $nativeRootRecord) {
            $spawnIdentityVerified = (
                [int]$spawnIdentity.pid -eq $jobRootPid -and
                [int]$spawnIdentity.parent_pid -eq $PID -and
                [long]$spawnIdentity.creation_filetime -eq [long]$nativeRootRecord.creation_filetime -and
                [IO.Path]::GetFullPath([string]$spawnIdentity.executable) -ceq [IO.Path]::GetFullPath($python) -and
                [int]$nativeRootRecord.parent_pid -eq $PID
            )
        }
        if ($QualificationScenario -in @('delayed-progress', 'immediate-progress') -and
            $qualificationResult -eq 'INCOMPLETE' -and $childExitCode -eq 0 -and
            (Test-Path -LiteralPath (Join-Path $qualificationPath 'synthetic-child-terminal.json'))) {
            $childReceipt = Get-R4B1C2TrackedJson -Path (Join-Path $qualificationPath 'synthetic-child-terminal.json') -Class 'REPORT'
            if ($childReceipt.result -eq 'SYNTHETIC_COMPLETE' -and
                $childReceipt.package_id -ceq $packageId -and
                $childReceipt.package_sha256 -ceq $PackageSha256.ToLowerInvariant() -and
                $childReceipt.attempt_id -ceq $attemptId -and $childReceipt.network -eq $false -and
                $childReceipt.preserved_source_read -eq $false -and $childReceipt.fresh_production_spool_created -eq $false -and
                [int]$childReceipt.child_pid -eq [int]$lastValid.child_pid -and
                [long]$childReceipt.child_creation_filetime -eq [long]$lastValid.child_creation_filetime) {
                $qualificationResult = 'PASS'
                $qualificationReason = 'DELAYED_PROGRESS_STARTING_TO_ACTIVE_COMPLETE'
            }
        }
        if ($QualificationScenario -in @('cancel-starting', 'watchdog-starting') -and
            $qualificationResult -in @('CANCELLED', 'WATCHDOG') -and
            $lastObservation.state -eq 'CHILD_STARTING_NO_PROGRESS_YET') {
            $qualificationReason += '_SAFE_TERMINALIZATION'
        }
    } catch {
        $qualificationResult = 'INCOMPLETE'
        $qualificationReason = 'WRAPPER_EXCEPTION'
        $qualificationException = $_.Exception.ToString()
        if ($null -ne $supervisor) { try { $supervisor.Terminate(127) } catch { } }
    } finally {
        if ($null -ne $supervisor) {
            try { $finalSnapshot = $supervisor.Snapshot('QUALIFICATION_FINALIZATION') } catch { }
            try { $supervisor.Dispose() } catch { $qualificationResult = 'INCOMPLETE'; $qualificationReason = 'SUPERVISOR_DISPOSE_FAILURE' }
        }
        if ($pythonPathWasSet) { $env:PYTHONPATH = $oldPythonPath } else { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
    }
    if ($null -ne $QualificationEvidencePath -and (Test-Path -LiteralPath $QualificationEvidencePath -PathType Container)) {
        $stdoutPath = Join-Path $QualificationEvidencePath 'synthetic-child.stdout.log'
        $stderrPath = Join-Path $QualificationEvidencePath 'synthetic-child.stderr.log'
        $hashes = [ordered]@{}
        foreach ($log in @($stdoutPath, $stderrPath)) {
            if (Test-Path -LiteralPath $log -PathType Leaf) { $hashes[[IO.Path]::GetFileName($log)] = (Get-FileHash -LiteralPath $log -Algorithm SHA256).Hash.ToLowerInvariant() }
        }
        $historyPath = Join-Path $QualificationEvidencePath 'owner-wrapper-heartbeat-history.jsonl'
        $history = if (Test-Path -LiteralPath $historyPath -PathType Leaf) { @(Get-Content -LiteralPath $historyPath | ForEach-Object { $_ | ConvertFrom-Json }) } else { @() }
        $startupHeartbeats = @($history | Where-Object { $_.progress_state -eq 'CHILD_STARTING_NO_PROGRESS_YET' })
        $activeHeartbeats = @($history | Where-Object { $_.progress_state -eq 'CHILD_PROGRESS_AVAILABLE' })
        $expectedOutcome = switch ($QualificationScenario) {
            { $_ -in @('delayed-progress', 'immediate-progress') } { $qualificationResult -eq 'PASS' -and $spawnIdentityVerified }
            'exit-zero-before-progress' { $qualificationResult -eq 'INCOMPLETE' -and $qualificationReason -eq 'CHILD_EXITED_BEFORE_PROGRESS' }
            'exit-nonzero-before-progress' { $qualificationResult -eq 'INCOMPLETE' -and $qualificationReason -eq 'CHILD_EXITED_BEFORE_PROGRESS' }
            'cancel-starting' { $qualificationResult -eq 'CANCELLED' -and $startupHeartbeats.Count -ge 1 }
            'watchdog-starting' { $qualificationResult -eq 'WATCHDOG' -and $startupHeartbeats.Count -ge 1 }
            'wrapper-exception' { $qualificationResult -eq 'INCOMPLETE' -and $qualificationReason -eq 'WRAPPER_EXCEPTION' -and $null -ne $qualificationException }
        }
        $terminal = [ordered]@{
            schema = 'ov1.r4b1c2.startup-qualification-terminal.v1'
            task_id = $taskId; scenario = $QualificationScenario; result = $qualificationResult
            expected_outcome_met = [bool]$expectedOutcome; terminal_reason = $qualificationReason
            wrapper_exception_occurred = ($null -ne $qualificationException); wrapper_exception = $qualificationException
            expected_head = $ExpectedHead.ToLowerInvariant(); synthetic_package_sha256 = $PackageSha256.ToLowerInvariant()
            attempt_id = $attemptId; wrapper_pid = $PID; native_job_root_pid = $jobRootPid
            native_job_root_parent_pid = if ($null -ne $nativeRootRecord) { $nativeRootRecord.parent_pid } else { $null }
            native_job_root_creation_filetime = if ($null -ne $nativeRootRecord) { $nativeRootRecord.creation_filetime } else { $null }
            spawned_process_pid = if ($null -ne $spawnIdentity) { $spawnIdentity.pid } else { $null }
            spawned_process_parent_pid = if ($null -ne $spawnIdentity) { $spawnIdentity.parent_pid } else { $null }
            spawned_process_creation_filetime = if ($null -ne $spawnIdentity) { $spawnIdentity.creation_filetime } else { $null }
            spawned_process_executable = if ($null -ne $spawnIdentity) { $spawnIdentity.executable } else { $null }
            spawned_process_identity_verified = $spawnIdentityVerified
            direct_interpreter_executable = $python
            child_pid = if ($null -ne $lastValid) { $lastValid.child_pid } else { $null }
            child_creation_filetime = if ($null -ne $lastValid) { $lastValid.child_creation_filetime } else { $null }
            child_exit_code = if ($null -ne $childExitCode) { $childExitCode } else { $null }
            startup_heartbeat_count = $startupHeartbeats.Count; active_heartbeat_count = $activeHeartbeats.Count
            progress_state_when_stopped = $progressStateWhenStopped
            starting_to_active_observed = ($script:progressTransitions.Count -ge 1 -and $QualificationScenario -in @('delayed-progress', 'immediate-progress'))
            progress_transitions = @($script:progressTransitions)
            process_sample_count = $script:sampleCount
            measurement_child_launch_count = if ($script:childStarted) { 1 } else { 0 }
            child_processes = if ($null -ne $finalSnapshot) { $finalSnapshot.processes } else { @() }
            child_stdout_stderr_sha256 = $hashes
            synthetic_child_started = $script:childStarted
            network_activity = $false; private_api_or_credentials = $false; orders_or_transfers = $false
            preserved_source_read = $false; fresh_production_spool_created = $false
            package_006_measurement_launched = $false; package_007_measurement_launched = $false
            package_008_measurement_launched = $false; package_009_measurement_launched = $false
            package_010_measurement_launched = $false
            package_011_measurement_launched = $false; package_012_measurement_launched = $false
            package_013_measurement_launched = $false
            r4b2_launched = $false
            completed_at_utc = [DateTime]::UtcNow.ToString('o')
        }
        $qualificationTerminalPath = Join-Path $QualificationEvidencePath 'startup-qualification-terminal.json'
        try { [void](Write-R4B1C2AtomicJson -Path $qualificationTerminalPath -Value $terminal -Class 'TERMINAL_RECEIPT') }
        catch { $qualificationResult = 'INCOMPLETE'; $qualificationReason = 'QUALIFICATION_RECEIPT_WRITE_FAILURE'; $qualificationException = $_.Exception.ToString() }
        $terminal | ConvertTo-Json -Depth 12
        if ($expectedOutcome) { exit 0 } else { exit 2 }
    }
    [pscustomobject]@{
        result = 'INCOMPLETE'; expected_outcome_met = $false; terminal_reason = $qualificationReason
        wrapper_exception = $qualificationException; qualification_output = $QualificationEvidencePath
    } | ConvertTo-Json -Depth 5
    exit 2
}

[Console]::add_CancelKeyPress($cancelHandler)
try {
    $Repository = (Resolve-Path -LiteralPath $Repository -ErrorAction Stop).Path
    if ((Get-Location).Path -ne $Repository) { throw 'Current working directory does not equal the repository root.' }
    . $helperPath
    if ($ExpectedHead -notmatch '^[0-9a-f]{40}$' -or $PackageSha256 -notmatch '^[0-9a-f]{64}$') {
        throw 'Expected HEAD or package SHA-256 is malformed.'
    }
    $packageCandidates = @(
        (Join-Path $Repository $package010Relative),
        (Join-Path $Repository $package011Relative),
        (Join-Path $Repository $package012Relative),
        (Join-Path $Repository $package013Relative),
        (Join-Path $Repository $package014Relative)
    )
    $matchingPackages = [Collections.Generic.List[string]]::new()
    foreach ($candidate in $packageCandidates) {
        if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        if ([bool]((Get-Item -LiteralPath $candidate).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Pinned package candidate is linked: $candidate"
        }
        if ((Get-R4B1C2TrackedHash -Path $candidate) -ceq $PackageSha256.ToLowerInvariant()) {
            $matchingPackages.Add([IO.Path]::GetFullPath($candidate))
        }
    }
    if ($matchingPackages.Count -ne 1) {
        throw 'Package SHA-256 must identify exactly one supported immutable package path.'
    }
    $packagePath = $matchingPackages[0]
    $package = Get-R4B1C2TrackedJson -Path $packagePath
    if ($package.package_id -ceq 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-010') {
        $packageRelative = $package010Relative
        $packageId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-010'
        $taskId = $package010TaskId
    } elseif ($package.package_id -ceq $package011Id) {
        $packageRelative = $package011Relative
        $packageId = $package011Id
        $taskId = $package011TaskId
    } elseif ($package.package_id -ceq $package012Id) {
        $packageRelative = $package012Relative
        $packageId = $package012Id
        $taskId = $package012TaskId
    } elseif ($package.package_id -ceq $package013Id) {
        $packageRelative = $package013Relative
        $packageId = $package013Id
        $taskId = $package013TaskId
    } elseif ($package.package_id -ceq $package014Id) {
        $packageRelative = $package014Relative
        $packageId = $package014Id
        $taskId = $package014TaskId
    } else {
        throw 'The package SHA-256 resolved to an unsupported package identity.'
    }
    $expectedPackagePath = Join-Path $Repository $packageRelative
    if ([IO.Path]::GetFullPath($packagePath) -cne [IO.Path]::GetFullPath($expectedPackagePath)) {
        throw 'Package identity and fixed package path disagree.'
    }
    $packageGeneration = $packageId.Substring($packageId.Length - 3)
    $packageAuthorizationPath = Join-Path $env:LOCALAPPDATA ("OV1\R4B1C2-Package{0}-authorization.json" -f $packageGeneration)
    $persistentOneUsePath = Join-Path $env:LOCALAPPDATA ("OV1\R4B1C2-Package{0}-{1}.consumed.json" -f $packageGeneration, $PackageSha256.ToLowerInvariant())
    $expectedAuthorizationRule = ("LOCALAPPDATA\OV1\R4B1C2-Package{0}-authorization.json" -f $packageGeneration)
    $isSuccessorPackage = $packageId -in @($package011Id, $package012Id, $package013Id, $package014Id)

    $pathValidationLines = & $venvPython -m tools.market_data.r4b1c2_artifact_paths `
        --repository-root $Repository --package-json $packagePath
    $pathValidationExitCode = $LASTEXITCODE
    try { $pathValidation = ($pathValidationLines -join "`n") | ConvertFrom-Json -ErrorAction Stop }
    catch { throw 'Canonical artifact-path helper returned invalid JSON.' }
    if ($pathValidationExitCode -ne 0 -or $pathValidation.result -ne 'PASS') {
        $script:wrapperFailureEvidence = $pathValidation.failure
        if ($null -ne $script:wrapperFailureEvidence) {
            throw ("{0}: package_id={1}; artifact={2}; expected={3}; actual={4}" -f `
                $script:wrapperFailureEvidence.failure_code, $script:wrapperFailureEvidence.package_id, `
                $script:wrapperFailureEvidence.logical_artifact_name, $script:wrapperFailureEvidence.expected_canonical_path, `
                $script:wrapperFailureEvidence.actual_pinned_path)
        }
        throw 'Canonical package artifact-path validation failed without typed failure evidence.'
    }
    $script:artifactPathValidation = $pathValidation
    $script:artifactPaths = $pathValidation.artifact_paths
    $artifactPaths = $script:artifactPaths
    $output = [string]$pathValidation.output_directory
    $osPeakPath = [string]$artifactPaths.os_peak_memory
    $wrapperIoPath = [string]$artifactPaths.complete_io_ledger
    $wrapperPhasePath = [string]$artifactPaths.wrapper_phase_timing
    $heartbeatHistoryPath = [string]$artifactPaths.heartbeat_history

    if ($package.task_id -ne $taskId -or
        $package.repository_root -ne $Repository -or $package.branch -ne $expectedBranch -or
        $package.expected_main -ne $expectedMain -or
        [IO.Path]::GetFullPath([string]$package.package_path) -cne [IO.Path]::GetFullPath($packagePath) -or
        $package.owner_resource_gap_measurement_authorization_present -ne $false -or
        $package.owner_authorization_receipt_path_rule -cne $expectedAuthorizationRule -or
        $package.package_005_launched -ne $true -or $package.package_006_launched -ne $true -or
        $package.package_007_launched -ne $true -or $package.package_008_launched -ne $true -or
        $package.package_009_launched -ne $true -or
        $package.minimum_commit_headroom_bytes -ne $package.minimum_free_ram_bytes -or
        $package.r4b2_launched -ne $false -or
        $package.automatic_second_attempt -ne $false -or $package.measurement_administrative_stop_seconds -ne 3459 -or
        $package.rss_cap_bytes -ne 603979776 -or $package.cumulative_logical_read_io_cap_bytes -ne 68719476736 -or
        $package.target_raw_cutoff -ne 671670 -or $package.expected_normalized_extent -ne 751085 -or
        $package.progress_heartbeat_seconds -ne 5 -or $package.progress_startup_timeout_seconds -ne 10 -or
        $package.progress_runtime_stale_timeout_seconds -ne 15) {
        throw 'Fixed Package identity or safety contract differs.'
    }
    if ($packageId -eq 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-010') {
        if ($package.package_010_launched -ne $false -or
            $package.process_member_limit_status -cne 'UNRESOLVED' -or
            $package.measurement_authorization_eligibility -cne 'UNRESOLVED') {
            throw 'Frozen Package 010 eligibility or launch disposition differs.'
        }
    } elseif ($packageId -eq $package011Id) {
        if ($package.package_010_launched -ne $false -or
            $package.package_011_prepared -ne $true -or $package.package_011_launched -ne $false -or
            $package.process_member_limit_status -cne 'PROCESS_MEMBER_NUMERIC_LIMIT_REQUIRED=NO' -or
            $package.PSObject.Properties['measurement_authorization_eligibility'] -or
            $package.PSObject.Properties['authorization_eligibility'] -or
            $package.successor_eligibility_contract.policy_id -ne 'SUCCESSOR_MEASUREMENT_ELIGIBILITY' -or
            $package.successor_eligibility_contract.policy_version -ne 1) {
            throw 'Package 011 immutable eligibility or launch disposition differs.'
        }
    } else {
        if ($package.package_010_launched -ne $false -or
            $package.package_010_prepared -ne $true -or $package.package_011_prepared -ne $true -or
            $package.package_011_launched -ne $false -or
            $package.package_012_prepared -ne $true -or $package.package_012_launched -ne $false -or
            ($packageId -eq $package013Id -and
                ($package.package_013_prepared -ne $true -or $package.package_013_launched -ne $false)) -or
            $package.process_member_limit_status -cne 'PROCESS_MEMBER_NUMERIC_LIMIT_REQUIRED=NO' -or
            $package.PSObject.Properties['measurement_authorization_eligibility'] -or
            $package.PSObject.Properties['authorization_eligibility'] -or
            $package.successor_eligibility_contract.policy_id -ne 'SUCCESSOR_MEASUREMENT_ELIGIBILITY' -or
            $package.successor_eligibility_contract.policy_version -ne 1) {
            throw "$packageId immutable eligibility or launch disposition differs."
        }
    }
    if ($packageId -eq $package014Id) {
        $package013Disposition = $package.package_013_disposition
        $resourceProfile = $package.resource_profile
        $expectedThreadNames = @('BLIS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS')
        if ($package.package_013_prepared -ne $true -or $package.package_013_launched -ne $true -or
            $package.package_014_prepared -ne $true -or $package.package_014_launched -ne $false -or
            $null -eq $package013Disposition -or
            $package013Disposition.package_id -cne $package013Id -or
            $package013Disposition.package_sha256 -cne 'ca29bad7bfaef5e08ed9f23e8f337b6517de3957c73e07e9c3b90df3229a00dc' -or
            $package013Disposition.delivery_head -cne '5ef1e168cee7e1b4f5290696b876c9902faad5d1' -or
            $package013Disposition.attempt_id -cne '8432f269-90f2-4645-84d6-fa41683afb55' -or
            $package013Disposition.child_started -ne $true -or
            $package013Disposition.authorization_consumed -ne $true -or
            $package013Disposition.measurement_complete -ne $false -or
            $package013Disposition.terminal_state -cne 'INCOMPLETE' -or
            $package013Disposition.terminal_reason -cne 'COMPETING_HEAVY_PROCESS_APPEARED' -or
            $package013Disposition.process_accounting_closed -ne $true -or
            $package013Disposition.io_accounting_closed -ne $false -or
            $package013Disposition.timing_bound_closed -ne $false -or
            $package013Disposition.measurement_output_present -ne $true -or
            $package013Disposition.retry_permitted -ne $false -or
            $package013Disposition.terminal_receipt_path -cne 'evidence/OV1-001/OV1-001_R4B1C2_PACKAGE013_TERMINAL_ADJUDICATION_RECEIPT.json' -or
            $package013Disposition.terminal_receipt_sha256 -cne '9ab2cd7d38591ba6d3e4f122b8a6524e54e9f815a52a9c227d054378080b941b' -or
            $package013Disposition.authorization_sha256 -cne 'e5187ee4ea1c84f8dd50c2e04982c2f73689ffe025a0fd6a301c25bfbf815c63' -or
            $package013Disposition.consumption_marker_sha256 -cne '4e6019c6c879b72e00aad160bf513c8c28a1177b914ce0ab131eb0dbcb8c0aaa' -or
            $null -eq $resourceProfile -or
            $resourceProfile.policy_id -cne 'LOW_RESOURCE_V1' -or
            $resourceProfile.policy_version -ne 1 -or
            $resourceProfile.heavy_concurrency -ne 1 -or
            $resourceProfile.cpu_budget_mode -cne 'ONE_LOGICAL_CORE_EQUIVALENT' -or
            $resourceProfile.worker_process_concurrency -ne 1 -or
            $resourceProfile.worker_thread_concurrency -ne 1 -or
            $resourceProfile.worker_concurrency.processes -ne 1 -or
            $resourceProfile.worker_concurrency.threads -ne 1 -or
            [double]$resourceProfile.cpu_budget_cores -ne 1.0 -or
            $resourceProfile.process_priority -cne 'BELOW_NORMAL' -or
            $resourceProfile.native_thread_limit -ne 1 -or
            [long]$resourceProfile.memory_hard_limit_bytes -ne 603979776 -or
            [double]$resourceProfile.heartbeat_interval_seconds -ne 5 -or
            [int]$resourceProfile.watchdog_seconds -ne 3459 -or
            [int]$resourceProfile.logical_processor_count -lt 1 -or
            [int]$resourceProfile.cpu_rate_basis_points -lt 1 -or
            [int]$resourceProfile.configured_cpu_rate -ne [int]$resourceProfile.cpu_rate_basis_points -or
            $resourceProfile.configured_cpu_rate_unit -cne '1/10000-of-host-capacity' -or
            [int]$resourceProfile.cpu_rate_control_flags -ne 5 -or
            $null -eq $resourceProfile.native_thread_environment -or
            (@($resourceProfile.native_thread_environment.PSObject.Properties.Name | Sort-Object) -join '|') -cne ($expectedThreadNames -join '|') -or
            @($expectedThreadNames | Where-Object { [string]$resourceProfile.native_thread_environment.$_ -cne '1' }).Count -ne 0) {
            throw 'Package014 LOW_RESOURCE_V1 policy or Package013 terminal disposition differs.'
        }
    }
    if ($packageId -eq $package013Id) {
        $package012Disposition = $package.package_012_disposition
        if ($package.artifact_path_contract_id -cne 'ov1.r4b1c2.owner-run-artifact-paths.v1' -or
            $null -eq $package012Disposition -or
            $package012Disposition.package_id -cne $package012Id -or
            $package012Disposition.package_sha256 -cne '142ace4d589a0e1fcb8e69c0e13b691f17ada265b61cf90a920cf7720505f7cf' -or
            $package012Disposition.delivery_head -cne '7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4' -or
            $package012Disposition.prelaunch_validation -cne 'FAIL' -or
            $package012Disposition.child_started -cne 'NO' -or
            $package012Disposition.runtime_eligibility -cne 'UNRESOLVED' -or
            $package012Disposition.failure_code -cne 'PACKAGE012_PRELAUNCH_ARTIFACT_PATH_ROOT_MISMATCH' -or
            $package012Disposition.repair_failure_code -cne 'PACKAGE_ARTIFACT_PATH_MISMATCH' -or
            $package012Disposition.logical_artifact_name -cne 'heartbeat' -or
            $package012Disposition.package_pinned_path -cne $package012Disposition.canonical_path -or
            $package012Disposition.stale_wrapper_expected_path -cne (Join-Path $Repository 'evidence\OV1\owner_pilot_runs\R4B1C2-INSTRUMENTED-RESOURCE-GAP-012\owner-wrapper-heartbeat.json') -or
            ([string]$package012Disposition.exact_wrapper_error -notlike '*Package 010 artifact path differs: heartbeat*') -or
            $package012Disposition.superseded_for_execution -ne $true -or
            $package012Disposition.retry_permitted -ne $false) {
            throw 'Package013 does not preserve the immutable Package012 failed-prelaunch disposition.'
        }
    }
    $expectedMarkerRule = "LOCALAPPDATA\OV1\R4B1C2-Package{0}-{{sha256}}.consumed.json" -f $packageGeneration
    if ($package.persistent_one_use_marker_path_rule -cne $expectedMarkerRule) {
        throw "$packageId persistent one-use marker rule differs."
    }
    if ($package.source_path -cne [IO.Path]::GetFullPath($sourcePath) -or
        $package.existing_spool_path -cne [IO.Path]::GetFullPath($existingSpool) -or
        [long]$package.minimum_free_disk_before_start_bytes -ne ([long]$package.minimum_free_disk_during_run_bytes + [long]$package.fresh_spool_bytes_expected)) {
        throw 'Package paths or fresh-spool disk reserve differ from the fixed measurement contract.'
    }
    $branch = Get-R4B1C2SingleLine -Lines @(Invoke-R4B1C2Git -Arguments @('branch', '--show-current')) -Context 'git branch'
    $head = Get-R4B1C2SingleLine -Lines @(Invoke-R4B1C2Git -Arguments @('rev-parse', 'HEAD')) -Context 'git HEAD'
    $script:launchHead = $head
    $main = Get-R4B1C2SingleLine -Lines @(Invoke-R4B1C2Git -Arguments @('rev-parse', 'main')) -Context 'git main'
    if ($branch -cne $expectedBranch -or $head -cne $ExpectedHead.ToLowerInvariant() -or $main -cne $expectedMain) {
        throw "Repository identity mismatch: branch=$branch HEAD=$head main=$main"
    }
    Assert-R4B1C2RuntimeIdentity -ActualHead $head -ExpectedHead $ExpectedHead.ToLowerInvariant() `
        -ActualBranch $branch -ExpectedBranch $expectedBranch `
        -ActualSourceIdentity ([string]$package.source_identity) -ExpectedSourceIdentity '6ae97bf0d0f9284e545cf6b95f3da055eeafb95388a23ae9509f4dddb598a367'
    if (@(Invoke-R4B1C2Git -Arguments @('status', '--porcelain=v1', '--untracked-files=all')).Count -ne 0) {
        throw "$packageId prelaunch requires a clean worktree."
    }
    $script:launchWorktreeClean = $true
    $codeParent = Get-R4B1C2SingleLine -Lines @(Invoke-R4B1C2Git -Arguments @('rev-parse', 'HEAD^')) -Context 'git HEAD parent'
    if ($codeParent -cne [string]$package.code_commit -or $codeParent -cne [string]$package.expected_package_parent) {
        throw 'Delivery HEAD does not have the pinned code commit as its direct parent.'
    }
    $changed = @(Invoke-R4B1C2Git -Arguments @('diff-tree', '--no-commit-id', '--name-only', '-r', 'HEAD') | Where-Object { $_ })
    Assert-R4B1C2ExactChangedPaths -Actual $changed -Allowed @($package.allowed_delivery_paths)
    $upstreamRef = [string]$package.upstream_ref
    $configuredUpstream = Get-R4B1C2SingleLine -Lines @(Invoke-R4B1C2Git -Arguments @('rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}')) -Context 'git upstream'
    if ($configuredUpstream -cne $upstreamRef) { throw 'Configured upstream differs from the package hygiene ref.' }
    $relation = Get-R4B1C2SingleLine -Lines @(Invoke-R4B1C2Git -Arguments @('rev-list', '--left-right', '--count', "$upstreamRef...HEAD")) -Context 'git upstream relation'
    $upstream = Assert-R4B1C2BehindZero -Relation $relation
    foreach ($entry in $package.code_sha256.PSObject.Properties) {
        $pinnedFile = Join-Path $Repository $entry.Name.Replace('/', '\')
        if (-not (Test-Path -LiteralPath $pinnedFile -PathType Leaf) -or
        (Get-R4B1C2TrackedHash -Path $pinnedFile -Class 'MANIFEST_INVENTORY') -ne ([string]$entry.Value).ToLowerInvariant()) {
            throw "Pinned code identity differs: $($entry.Name)"
        }
    }
    $plan = Get-R4B1C2TrackedJson -Path $planPath
    if ((Get-R4B1C2TrackedHash -Path $planPath) -ne [string]$package.plan_file_sha256 -or
        $plan.plan_sha256 -ne $package.plan_sha256 -or $plan.technical_readiness -ne $false -or
        $null -ne $plan.timing_contract.t_limit_seconds -or $plan.resource_guards.cumulative_logical_io_cap_bytes -ne 68719476736 -or
        $plan.resource_guards.process_tree_rss_cap_bytes -ne 603979776 -or
        [long]$package.minimum_free_ram_bytes -ne [long]$plan.resource_guards.minimum_free_ram_bytes -or
        [long]$package.minimum_free_disk_during_run_bytes -ne [long]$plan.resource_guards.startup_free_disk_reserve_bytes) {
        throw 'Pinned resource plan validation failed or the plan became executable.'
    }
    if ((Get-R4B1C2TrackedHash -Path $r4Receipt) -ne [string]$package.r4_receipt_sha256) {
        throw 'Pinned R4 truth receipt changed.'
    }
    if ((Get-R4B1C2TrackedHash -Path $captureReceipt) -ne [string]$package.capture_receipt_sha256 -or
        (Get-R4B1C2TrackedHash -Path $r2Receipt) -ne [string]$package.r2_receipt_sha256) {
        throw 'Pinned source authority receipts changed.'
    }
    $captureManifestPath = Join-Path $sourcePath 'capture-manifest.json'
    $sessionManifestPath = Join-Path $sourcePath 'session-manifest.json'
    $spoolManifestPath = Join-Path $existingSpool 'spool-manifest.json'
    foreach ($path in @($sourcePath, $existingSpool)) {
        if (-not (Test-Path -LiteralPath $path -PathType Container) -or
            [bool]((Get-Item -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Pinned source or spool directory is missing or linked: $path"
        }
    }
    if ((Get-R4B1C2TrackedHash -Path $captureManifestPath) -ne [string]$package.source_capture_manifest_file_sha256 -or
        (Get-R4B1C2TrackedHash -Path $sessionManifestPath) -ne [string]$package.source_session_manifest_file_sha256 -or
        (Get-R4B1C2TrackedHash -Path $spoolManifestPath) -ne [string]$package.existing_spool_manifest_sha256) {
        throw 'Pinned source or existing spool manifest hash changed.'
    }
    $captureManifest = Get-R4B1C2TrackedJson -Path $captureManifestPath
    $sessionManifest = Get-R4B1C2TrackedJson -Path $sessionManifestPath
    $spoolManifest = Get-R4B1C2TrackedJson -Path $spoolManifestPath
    if ($captureManifest.capture_session_id -ne $package.source_session_id -or $captureManifest.sealed -ne $true -or
        $captureManifest.manifest_sha256 -ne $package.source_capture_manifest_sha256 -or
        $captureManifest.record_count -ne 671670 -or
        $sessionManifest.capture_session_id -ne $package.source_session_id -or
        $sessionManifest.manifest_sha256 -ne $package.source_session_manifest_sha256 -or
        $sessionManifest.normalized_record_count -ne 751085 -or
        $spoolManifest.source_identity -ne $package.source_identity -or
        $spoolManifest.raw_record_count -ne 671670 -or $spoolManifest.normalized_record_count -ne 751085) {
        throw 'Source/spool session, identity, sealing, or extent binding failed.'
    }
    Assert-R4B1C2OutputDirectoryAbsent -Path $output
    Assert-R4B1C2OutputDirectoryAbsent -Path ([string]$artifactPaths.fresh_spool_root)
    Assert-R4B1C2OneUseAvailable -OutputPath $output -MarkerPath $persistentOneUsePath `
        -ActualPackageSha256 $PackageSha256.ToLowerInvariant() -ExpectedPackageSha256 $PackageSha256.ToLowerInvariant()
    $os = Get-CimInstance Win32_OperatingSystem
    $availableRam = [long]$os.FreePhysicalMemory * 1024
    $driveLetter = [IO.Path]::GetPathRoot($output).Substring(0, 1)
    $freeDisk = [long](Get-PSDrive -Name $driveLetter -ErrorAction Stop).Free
    if ($availableRam -lt [long]$package.minimum_free_ram_bytes) { throw "Available RAM below guard: $availableRam" }
    if ($freeDisk -lt [long]$package.minimum_free_disk_before_start_bytes) { throw "Free disk below fresh-spool reserve: $freeDisk" }
    $script:backingDevicePaths = [ordered]@{
        source = [string]$package.source_path
        existing_spool = [string]$package.existing_spool_path
        output = [string]$output
    }
    $script:hostMemoryObservation = Get-R4B1C2HostMemoryObservation
    $script:hostMemoryDecision = New-R4B1C2HostMemoryDecision -Observation $script:hostMemoryObservation `
        -MinimumAvailablePhysicalBytes ([long]$package.minimum_free_ram_bytes) `
        -MinimumCommitHeadroomBytes ([long]$package.minimum_free_ram_bytes)
    $script:backingDeviceBaseline = New-R4B1C2BackingDeviceBaseline -Paths $script:backingDevicePaths
    $script:runEventBaselineCursor = if ($null -ne $script:backingDeviceBaseline.baseline_cursor_record_id) {
        [long]$script:backingDeviceBaseline.baseline_cursor_record_id
    } elseif ($null -ne $script:backingDeviceBaseline.cursor_record_id) {
        [long]$script:backingDeviceBaseline.cursor_record_id
    } else { $null }
    $script:backingDeviceObservation = Get-R4B1C2BackingDeviceHealthObservation `
        -Baseline $script:backingDeviceBaseline -Paths $script:backingDevicePaths
    if (-not $isSuccessorPackage -and $null -ne $script:backingDeviceObservation.next_cursor_record_id -and
        [long]$script:backingDeviceObservation.next_cursor_record_id -gt [long]$script:backingDeviceBaseline.cursor_record_id) {
        $script:backingDeviceBaseline.cursor_record_id = [long]$script:backingDeviceObservation.next_cursor_record_id
    }
    $script:hostGuardDecision = Get-R4B1C2HostGuardDecision -MemoryObservation $script:hostMemoryDecision `
        -DeviceObservation $script:backingDeviceObservation -ProgressState 'CHILD_STARTING_NO_PROGRESS_YET'
    if ($script:hostGuardDecision.state -ne 'HOST_GUARD_OK') {
        $script:terminalReason = [string]$script:hostGuardDecision.state
        throw "Whole-host prelaunch guard blocked child start: $($script:hostGuardDecision.state): $($script:hostGuardDecision.reason)"
    }
    $script:minimumFreeRam = $availableRam
    $script:minimumFreeDisk = $freeDisk
    $script:minimumCommitHeadroom = [long]$script:hostMemoryDecision.commit_headroom_bytes
    $busy = @(Get-R4B1C2CompetingHeavyProcesses -WrapperPid $PID)
    Assert-R4B1C2NoCompetingProcesses -Processes $busy
    $power = Get-R4B1C2PowerState
    if (-not $power.sleep_disabled) { throw 'AC/DC sleep is not already disabled; no global power change will be made.' }
    if ((Get-R4B1C2TrackedHash -Path $nativePath -Class 'MANIFEST_INVENTORY') -ne $package.code_sha256.'tools/market_data/r4b1c2_resource_gap_native.cs') {
        throw 'Native supervisor hash changed.'
    }
    Add-Type -Path $nativePath -ErrorAction Stop
    if ($packageId -eq $package014Id) {
        if ($script:heavyConcurrencySetting -cne '1') {
            throw 'LOW_RESOURCE_V1 requires OV1_MAX_HEAVY_CONCURRENCY=1.'
        }
        $profile = $package.resource_profile
        $script:lowResourcePolicyEvidence = [Ov1R4B1C2Native]::ValidateLowResourcePolicy(
            [uint32]$profile.logical_processor_count, [uint32]$profile.cpu_rate_basis_points)
        if ($script:lowResourcePolicyEvidence.cpu_control_configured_and_queried -ne $true -or
            $script:lowResourcePolicyEvidence.process_priority_configured_for_child -ne $true -or
            $script:lowResourcePolicyEvidence.resource_profile_id -cne 'LOW_RESOURCE_V1' -or
            [uint32]$script:lowResourcePolicyEvidence.logical_processor_count -ne [uint32]$profile.logical_processor_count -or
            [uint32]$script:lowResourcePolicyEvidence.cpu_rate_basis_points -ne [uint32]$profile.cpu_rate_basis_points -or
            [uint32]$script:lowResourcePolicyEvidence.cpu_rate_control_flags -ne 5 -or
            [uint32]$script:lowResourcePolicyEvidence.process_priority_class -ne 16384 -or
            $script:lowResourcePolicyEvidence.process_priority_name -cne 'BELOW_NORMAL' -or
            (@($script:lowResourcePolicyEvidence.child_thread_environment.Keys | Sort-Object) -join '|') -cne
                (@($profile.native_thread_environment.PSObject.Properties.Name | Sort-Object) -join '|') -or
            @($profile.native_thread_environment.PSObject.Properties.Name | Where-Object {
                [string]$script:lowResourcePolicyEvidence.child_thread_environment[$_] -cne '1'
            }).Count -ne 0) {
            throw 'Native LOW_RESOURCE_V1 Job Object policy probe did not match the immutable package.'
        }
    }
    $pythonInfo = Get-R4B1C2RuntimePythonInfo -VirtualEnvironmentPython $venvPython
    $python = [string]$pythonInfo.executable

    Set-R4B1C2RuntimePythonPath -RepositoryPath $Repository -SitePackages @($pythonInfo.site_packages)
    $metadataArguments = @(
        '-m', 'tools.market_data.profile_r4b1c2_resource_gap009',
        '--package', $packagePath,
        '--package-sha256', $PackageSha256.ToLowerInvariant(),
        '--prelaunch-metadata-only'
    )
    $metadataOutput = & $python @metadataArguments
    if ($LASTEXITCODE -ne 0) {
        throw "Package source metadata preflight failed with exit code $LASTEXITCODE."
    }
    try { $sourceMetadata = ($metadataOutput -join "`n") | ConvertFrom-Json -ErrorAction Stop }
    catch { throw 'Package source metadata preflight returned invalid JSON.' }
    if ($sourceMetadata.result -ne 'PASS_METADATA_ONLY' -or
        [int]$sourceMetadata.selected_file_count -ne 51 -or
        [long]$sourceMetadata.selected_bytes -ne 2489906215 -or
        [int]$sourceMetadata.duplicate_selected_paths -ne 0 -or
        [int]$sourceMetadata.capture_manifest_occurrences -ne 1 -or
        [long]$sourceMetadata.payload_bytes_read -ne 0) {
        throw 'Source metadata preflight does not match the repaired 51-file contract.'
    }

    if ($PrelaunchOnly) {
        if (-not [string]::IsNullOrWhiteSpace($AuthorizationReceipt) -or
            (Test-Path -LiteralPath $packageAuthorizationPath)) {
            throw 'Package PrelaunchOnly requires no owner authorization receipt.'
        }
        if ($isSuccessorPackage) {
            $null = Invoke-R4B1C2SuccessorEligibility -Package $package `
                -SourceMetadata $sourceMetadata -BusyProcesses $busy -DeliveryHead $head -CodeParent $codeParent
        }
        $prelaunchPassed = $true
        $terminalReason = 'PRELAUNCH_VALIDATION_PASS_CHILD_NOT_STARTED'
        $authorizationEligibility = 'UNRESOLVED'
        $eligibilityAdjudication = 'UNRESOLVED'
        $eligibilityReason = [string]$package.measurement_authorization_eligibility_reason
        $eligibilityEvidence = $null
        $processLimitStatus = 'UNRESOLVED'
        if ($isSuccessorPackage) {
            $eligibilityEvidence = $script:runtimeEligibilityEvidence
            $eligibilityAdjudication = [string]$eligibilityEvidence.authorization_eligibility
            $authorizationEligibility = switch ($eligibilityAdjudication) {
                'ELIGIBLE' { 'YES' }
                'BLOCKED' { 'NO' }
                default { 'UNRESOLVED' }
            }
            $eligibilityReason = @($eligibilityEvidence.reason_codes) -join ';'
            $processLimitStatus = 'PROCESS_MEMBER_NUMERIC_LIMIT_REQUIRED=NO'
        }
        $reportedBaselineCursor = if ($isSuccessorPackage) {
            $script:runEventBaselineCursor
        } else {
            $script:backingDeviceBaseline.cursor_record_id
        }
        $reportedRelevantEvents = $null
        if ($script:runtimeEligibilityObservations -is [System.Collections.IDictionary] -and
            $script:runtimeEligibilityObservations['device_event_query_succeeded'] -eq $true) {
            $reportedRelevantEvents = $script:runtimeEligibilityObservations['relevant_new_events']
        }
        $reportedRelevantEventCount = if ($reportedRelevantEvents -is [System.Array]) {
            $reportedRelevantEvents.Count
        } else {
            $null
        }
        [pscustomobject][ordered]@{
            PRELAUNCH_VALIDATION = 'PASS'; CHILD_STARTED = 'NO'; stop_boundary = 'BEFORE_OUTPUT_DIRECTORY_CREATION_AND_NATIVE_CHILD_CREATION'
            PACKAGE_PRELAUNCH_VALIDATION = 'PASS'; RUNTIME_ELIGIBILITY_ADJUDICATION = $eligibilityAdjudication
            RUNTIME_ELIGIBILITY = $eligibilityAdjudication
            ARTIFACT_PATH_VALIDATION = 'PASS'; ARTIFACT_PATH_CONTRACT_ID = $pathValidation.artifact_path_contract_id
            ARTIFACT_PATHS = $artifactPaths
            SOURCE_SPOOL_BINDING_PASS = ($sourceMetadata.result -eq 'PASS_METADATA_ONLY' -and
                [long]$sourceMetadata.selected_bytes -eq 2489906215 -and
                [string]$package.source_identity -eq '6ae97bf0d0f9284e545cf6b95f3da055eeafb95388a23ae9509f4dddb598a367' -and
                [string]$package.existing_spool_manifest_sha256 -eq '3a9a6aee9c3b82966d4b42dffeacf4c191e09fd8c1ccb215361d7c99f79524f5')
            PACKAGE_INTEGRITY_PASS = $true
            HOST_OBSERVATION_PASS = ($script:hostMemoryDecision.state -eq 'HOST_MEMORY_OK' -and $script:hostGuardDecision.state -eq 'HOST_GUARD_OK')
            DEVICE_OBSERVATION_PASS = ($script:backingDeviceObservation.state -eq 'BACKING_DEVICE_OK')
            LOW_RESOURCE_V1_ACTIVE = if ($packageId -eq $package014Id) { 'YES' } else { 'NOT_REQUIRED' }
            LOW_RESOURCE_V1_POLICY = $script:lowResourcePolicyEvidence
            LOW_RESOURCE_V1_CPU_BUDGET_MODE = if ($packageId -eq $package014Id) {
                [string]$package.resource_profile.cpu_budget_mode
            } else { $null }
            LOW_RESOURCE_V1_LOGICAL_PROCESSOR_COUNT = if ($packageId -eq $package014Id) {
                [int]$script:lowResourcePolicyEvidence.logical_processor_count
            } else { $null }
            LOW_RESOURCE_V1_CONFIGURED_CPU_RATE = if ($packageId -eq $package014Id) {
                [int]$script:lowResourcePolicyEvidence.cpu_rate_basis_points
            } else { $null }
            LOW_RESOURCE_V1_CPU_HARD_CAP_PASS = if ($packageId -eq $package014Id) {
                $null -ne $script:lowResourcePolicyEvidence -and
                    $script:lowResourcePolicyEvidence.cpu_control_configured_and_queried -eq $true -and
                    [uint32]$script:lowResourcePolicyEvidence.logical_processor_count -eq [uint32]$package.resource_profile.logical_processor_count -and
                    [uint32]$script:lowResourcePolicyEvidence.cpu_rate_control_flags -eq 5 -and
                    [uint32]$script:lowResourcePolicyEvidence.cpu_rate_basis_points -eq [uint32]$package.resource_profile.cpu_rate_basis_points
            } else { $null }
            LOW_RESOURCE_V1_NATIVE_THREAD_LIMITS_PASS = if ($packageId -eq $package014Id) {
                $null -ne $script:lowResourcePolicyEvidence -and
                    (@($script:lowResourcePolicyEvidence.child_thread_environment.Keys | Sort-Object) -join '|') -ceq
                        (@('BLIS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS') -join '|') -and
                    @($script:lowResourcePolicyEvidence.child_thread_environment.Values | Where-Object { $_ -cne '1' }).Count -eq 0
            } else { $null }
            LOW_RESOURCE_V1_PRIORITY_PASS = if ($packageId -eq $package014Id) {
                $null -ne $script:lowResourcePolicyEvidence -and
                    $script:lowResourcePolicyEvidence.process_priority_configured_for_child -eq $true -and
                    [uint32]$script:lowResourcePolicyEvidence.process_priority_class -eq 16384 -and
                    $script:lowResourcePolicyEvidence.process_priority_name -ceq 'BELOW_NORMAL'
            } else { $null }
            LOW_RESOURCE_V1_NATIVE_THREAD_LIMITS_STATUS = if ($packageId -eq $package014Id) {
                'PASS_CONFIGURED_FOR_MEASUREMENT_CHILD; CHILD_NOT_STARTED'
            } else { 'NOT_REQUIRED' }
            LOW_RESOURCE_V1_PROCESS_PRIORITY_STATUS = if ($packageId -eq $package014Id) {
                'PASS_CREATEPROCESS_BELOW_NORMAL_POLICY; CHILD_NOT_STARTED'
            } else { 'NOT_REQUIRED' }
            PROCESS_MEMBER_LIMIT_STATUS = $processLimitStatus
            MEASUREMENT_AUTHORIZATION_ELIGIBILITY = $authorizationEligibility
            measurement_authorization_eligibility_reason = $eligibilityReason
            runtime_eligibility_evidence = $eligibilityEvidence
            package_path = [IO.Path]::GetFullPath($packagePath)
            task_id = $taskId; package_id = $packageId; package_sha256 = $PackageSha256.ToLowerInvariant()
            branch = $branch; head = $head; delivery_head = $head; main = $main; code_commit = $codeParent; worktree_clean = $true
            allowlisted_delivery_paths = $true; cached_upstream_relation = $upstream; source_identity = $package.source_identity
            source_capture_manifest_sha256 = $captureManifest.manifest_sha256
            source_session_id = $package.source_session_id
            source_session_manifest_sha256 = $package.source_session_manifest_sha256
            source_session_manifest_file_sha256 = $package.source_session_manifest_file_sha256
            existing_spool_manifest_sha256 = $package.existing_spool_manifest_sha256
            source_metadata = $sourceMetadata
            source_payload_bytes_read = [long]$sourceMetadata.payload_bytes_read
            output_directory_absent = -not (Test-Path -LiteralPath $output)
            measurement_child_started = $false
            available_ram_bytes = $availableRam; minimum_free_ram_bytes = $package.minimum_free_ram_bytes
            free_disk_bytes = $freeDisk; minimum_free_disk_before_start_bytes = $package.minimum_free_disk_before_start_bytes
            OV1_MAX_HEAVY_CONCURRENCY = $script:heavyConcurrencySetting
            host_guard_contract = $hostGuardContract
            backing_device_stability_policy = Get-R4B1C2BackingDeviceStabilityPolicy
            host_memory_observation = $script:hostMemoryObservation
            host_memory_decision = $script:hostMemoryDecision
            pagefile_configuration = $script:hostMemoryObservation.pagefile_configuration
            pagefile_usage = $script:hostMemoryObservation.pagefile_usage
            commit_headroom_bytes = $script:hostMemoryDecision.commit_headroom_bytes
            minimum_commit_headroom_bytes = $package.minimum_free_ram_bytes
            commit_reserve_derivation = 'Reuses the versioned plan minimum_free_ram_bytes (1,140,850,688 bytes) as a distinct host commit-headroom reserve; no percentage is applied.'
            backing_device_baseline = $script:backingDeviceBaseline
            backing_device_observation = $script:backingDeviceObservation
            source_spool_output_device_mapping = $script:backingDeviceBaseline.mapping
            current_source_spool_output_device_mapping = $script:backingDeviceObservation.current_mapping
            event_baseline_cursor_record_id = $reportedBaselineCursor
            event_next_cursor_record_id = $script:backingDeviceObservation.next_cursor_record_id
            event_oldest_record_id = $script:backingDeviceObservation.current_oldest_record_id
            event_latest_record_id = $script:backingDeviceObservation.current_latest_record_id
            relevant_new_device_event_count = $reportedRelevantEventCount
            relevant_new_device_events = $reportedRelevantEvents
            conflicting_heavy_processes = $busy; sleep_state = $power; watchdog_seconds = 3459
            rss_cap_bytes = 603979776; cumulative_logical_read_io_cap_bytes = 68719476736
            OWNER_AUTHORIZATION_PRESENT = 'NO'; CONSUMPTION_MARKER_PRESENT = 'NO'; MEASUREMENT_OUTPUT_PRESENT = 'NO'
            measurement_authorization_present = 'NO'; package_launched = 'NO'; r4b2_launched = 'NO'
            R4B2_READY = 'NO'; LIVE = 'BLOCKED'
            wrapper_native_code_loaded = $true; python_environment = $python
            checked_at_utc = [DateTime]::UtcNow.ToString('o')
        } | ConvertTo-Json -Depth 12
        return
    }

    if ($packageId -eq 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-010' -and
        $package.measurement_authorization_eligibility -ne 'YES') {
        throw 'Package 010 measurement eligibility is not YES; child start and authorization consumption are blocked.'
    }
    if ($isSuccessorPackage) {
        $null = Invoke-R4B1C2SuccessorEligibility -Package $package `
            -SourceMetadata $sourceMetadata -BusyProcesses $busy -DeliveryHead $head -CodeParent $codeParent
        if ($script:runtimeEligibilityEvidence.authorization_eligibility -ne 'ELIGIBLE') {
            throw "Package $packageId current runtime eligibility is not ELIGIBLE; child start and consumption are blocked."
        }
    }

    if ([string]::IsNullOrWhiteSpace($AuthorizationReceipt)) {
        $AuthorizationReceipt = $packageAuthorizationPath
    }
    if (-not (Test-Path -LiteralPath $AuthorizationReceipt -PathType Leaf)) {
        throw "Fresh owner authorization receipt is required at: $AuthorizationReceipt"
    }
    $authorizationSha = Get-R4B1C2TrackedHash -Path $AuthorizationReceipt -Class 'MANIFEST_INVENTORY'
    $authorization = Get-R4B1C2TrackedJson -Path $AuthorizationReceipt
    if ($authorization.owner_authorized -ne $true -or $authorization.package_id -ne $packageId -or
        $authorization.package_sha256 -ne $PackageSha256.ToLowerInvariant() -or
        $authorization.delivery_head -ne $head -or $authorization.source_identity -ne $package.source_identity -or
        $authorization.attempt_count -ne 1 -or $authorization.scope -ne 'LOCAL_PRESERVED_DATA_RESOURCE_GAP_A_PLUS_B' -or
        $authorization.network_enabled -ne $false -or $authorization.private_api_enabled -ne $false -or
        $authorization.credentials_enabled -ne $false -or $authorization.account_access_enabled -ne $false -or
        $authorization.orders_enabled -ne $false -or $authorization.transfers_enabled -ne $false -or
        $authorization.trading_enabled -ne $false -or $authorization.promotion_enabled -ne $false -or
        $authorization.automatic_retry -ne $false -or $authorization.automatic_r4b2_launch -ne $false) {
        throw "Owner authorization receipt does not exactly bind $packageId one-use local scope."
    }
    $script:hostMemoryObservation = Get-R4B1C2HostMemoryObservation
    $script:hostMemoryDecision = New-R4B1C2HostMemoryDecision -Observation $script:hostMemoryObservation `
        -MinimumAvailablePhysicalBytes ([long]$package.minimum_free_ram_bytes) `
        -MinimumCommitHeadroomBytes ([long]$package.minimum_free_ram_bytes)
    $script:backingDeviceObservation = Get-R4B1C2BackingDeviceHealthObservation `
        -Baseline $script:backingDeviceBaseline -Paths $script:backingDevicePaths
    if ($null -ne $script:backingDeviceObservation.next_cursor_record_id -and
        [long]$script:backingDeviceObservation.next_cursor_record_id -gt [long]$script:backingDeviceBaseline.cursor_record_id) {
        $script:backingDeviceBaseline.cursor_record_id = [long]$script:backingDeviceObservation.next_cursor_record_id
    }
    $script:hostGuardDecision = Get-R4B1C2HostGuardDecision -MemoryObservation $script:hostMemoryDecision `
        -DeviceObservation $script:backingDeviceObservation -ProgressState 'CHILD_STARTING_NO_PROGRESS_YET'
    if ($script:hostGuardDecision.state -ne 'HOST_GUARD_OK') {
        $script:terminalReason = [string]$script:hostGuardDecision.state
        throw "Whole-host prelaunch recheck blocked one-use consumption: $($script:hostGuardDecision.state): $($script:hostGuardDecision.reason)"
    }
    if ($isSuccessorPackage) {
        $freshBusy = @(Get-R4B1C2CompetingHeavyProcesses -WrapperPid $PID)
        Assert-R4B1C2NoCompetingProcesses -Processes $freshBusy
        $null = Invoke-R4B1C2SuccessorEligibility -Package $package `
            -SourceMetadata $sourceMetadata -BusyProcesses $freshBusy -DeliveryHead $head -CodeParent $codeParent
        if ($script:runtimeEligibilityEvidence.authorization_eligibility -ne 'ELIGIBLE') {
            throw "Package $packageId runtime eligibility changed before one-use consumption; child start is blocked."
        }
    }
    $script:minimumCommitHeadroom = [Math]::Min($script:minimumCommitHeadroom, [long]$script:hostMemoryDecision.commit_headroom_bytes)
    Assert-R4B1C2OneUseAvailable -OutputPath $output -MarkerPath $persistentOneUsePath `
        -ActualPackageSha256 $PackageSha256.ToLowerInvariant() -ExpectedPackageSha256 $PackageSha256.ToLowerInvariant()
    $persistentMarkerParent = Split-Path -Parent $persistentOneUsePath
    [void][IO.Directory]::CreateDirectory($persistentMarkerParent)
    $script:attemptId = [Guid]::NewGuid().ToString('D')
    $consumption = [ordered]@{
        package_id = $packageId; package_sha256 = $PackageSha256.ToLowerInvariant(); delivery_head = $head
        attempt_id = $attemptId
        authorization_receipt_sha256 = $authorizationSha; authorization_receipt_id = $authorization.receipt_id
        attempt_consumed = $true; child_creation_authorized = $true; measurement_child_started = $false
        eligibility_adjudication = if ($isSuccessorPackage) { $script:runtimeEligibilityEvidence } else { $null }
        device_mapping_signature = if ($isSuccessorPackage) {
            [string]$script:runtimeEligibilityEvidence.device_mapping_signature
        } else { $null }
        persistent_marker_path = $persistentOneUsePath
        consumed_at_utc = [DateTime]::UtcNow.ToString('o'); no_retry = $true
    }
    $persistentBytes = ConvertTo-R4B1C2JsonBytes -Value $consumption
    $persistentStream = [IO.File]::Open($persistentOneUsePath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try { $persistentStream.Write($persistentBytes, 0, $persistentBytes.Length); $persistentStream.Flush($true) }
    finally { $persistentStream.Dispose() }
    Add-R4B1C2IoObservation -Path $persistentOneUsePath -Direction write -Bytes $persistentBytes.LongLength -Class 'MANIFEST_INVENTORY'
    $consumptionComplete = $true
    [void][IO.Directory]::CreateDirectory($output)
    $oneUsePath = [string]$artifactPaths.one_use_marker
    $consumption.persistent_marker_sha256 = Get-R4B1C2TrackedHash -Path $persistentOneUsePath -Class 'MANIFEST_INVENTORY'
    [void](Write-R4B1C2AtomicJson -Path $oneUsePath -Value $consumption -Class 'MANIFEST_INVENTORY')
    $script:startedTicks = [Diagnostics.Stopwatch]::GetTimestamp()
    $script:currentPhase = 'NATIVE_CHILD_START'
    $wrapperCreation = Get-R4B1C2ProcessCreationFiletime -ProcessId $PID
    $wrapperProcessRow = Get-CimInstance Win32_Process -Filter "ProcessId = $PID"
    if ($null -eq $wrapperProcessRow -or [int]$wrapperProcessRow.ProcessId -ne $PID) {
        throw 'Owner wrapper parent relation could not be established.'
    }
    $wrapperParentPid = [int]$wrapperProcessRow.ParentProcessId
    if ($wrapperParentPid -gt 0) { $wrapperParentCreation = Get-R4B1C2ProcessCreationFiletime -ProcessId $wrapperParentPid }
    $arguments = @(
        '-m', 'tools.market_data.profile_r4b1c2_resource_gap009', '--package', $packagePath,
        '--package-sha256', $PackageSha256.ToLowerInvariant(), '--output', $output,
        '--expected-head', $ExpectedHead.ToLowerInvariant(), '--wrapper-pid', [string]$PID,
        '--wrapper-creation-filetime', [string]$wrapperCreation, '--attempt-id', $attemptId
    )
    $argumentLine = ($arguments | ForEach-Object { ConvertTo-R4B1C2NativeArgument -Value ([string]$_) }) -join ' '
    Set-R4B1C2RuntimePythonPath -RepositoryPath $Repository -SitePackages @($pythonInfo.site_packages)
    $phaseStart = [Diagnostics.Stopwatch]::GetTimestamp()
    $script:supervisor = [Ov1R4B1C2Native]::Start($python, $argumentLine, $Repository,
        ([string]$artifactPaths.stdout), ([string]$artifactPaths.stderr), [uint32]$PID,
        [uint32]$package.resource_profile.logical_processor_count,
        [uint32]$package.resource_profile.cpu_rate_basis_points)
    $script:childStarted = $true
    $script:measurementResult = 'RUNNING'
    $script:terminalReason = 'CHILD_RUNNING'
    $watchdog = [int]$package.measurement_administrative_stop_seconds
    if ($watchdog -ne 3459) { throw 'Administrative stop differs from the pinned 3,459 seconds.' }
    $progressStartupSeconds = [double]$package.progress_startup_timeout_seconds
    $progressStaleSeconds = [double]$package.progress_runtime_stale_timeout_seconds
    $heartbeatIntervalSeconds = [double]$package.progress_heartbeat_seconds
    $lastHeartbeat = [Diagnostics.Stopwatch]::GetTimestamp() -
        [long]([Diagnostics.Stopwatch]::Frequency * $heartbeatIntervalSeconds)
    $lastProgressPoll = $script:startedTicks - [Diagnostics.Stopwatch]::Frequency
    $lastSystemCheck = [Diagnostics.Stopwatch]::GetTimestamp() - [Diagnostics.Stopwatch]::Frequency
    $lastValidProgress = $null
    $lastValidProgressTicks = [long]0
    $lastProgressObservation = [pscustomobject]@{
        state = 'CHILD_STARTING_NO_PROGRESS_YET'; progress_available = $false
        child_progress = $null; failure_reason = $null; age_seconds = $null; attempts = 0; read_bytes = 0
    }
    $snapshot = $null
    $ownerSample = $null
    $cancelAt = [long]0
    while ($true) {
        $elapsed = ([Diagnostics.Stopwatch]::GetTimestamp() - $startedTicks) / [Diagnostics.Stopwatch]::Frequency
        if (Test-R4B1C2WatchdogElapsed -ElapsedSeconds $elapsed -LimitSeconds $watchdog) {
            $terminalReason = 'ADMINISTRATIVE_WATCHDOG_3459S'
            $measurementResult = 'WATCHDOG'
            $supervisor.Terminate(124)
        }
        if ($cancelState.Value -or (Test-Path -LiteralPath ([string]$artifactPaths.cancel_marker))) {
            if ($cancelAt -eq 0) {
                $cancelAt = [Diagnostics.Stopwatch]::GetTimestamp()
                $terminalReason = 'OWNER_CANCEL_REQUESTED'
                $measurementResult = 'CANCELLED'
                $cancelPath = [string]$artifactPaths.cancel_marker
                if (-not (Test-Path -LiteralPath $cancelPath)) {
                    $cancelBytes = [Text.UTF8Encoding]::new($false).GetBytes([DateTime]::UtcNow.ToString('o'))
                    [IO.File]::WriteAllBytes($cancelPath, $cancelBytes)
                    Add-R4B1C2IoObservation -Path $cancelPath -Direction write -Bytes $cancelBytes.LongLength -Class 'OTHER'
                }
            } elseif ((Test-R4B1C2CancellationGraceElapsed `
                -ElapsedSeconds (([Diagnostics.Stopwatch]::GetTimestamp() - $cancelAt) / [Diagnostics.Stopwatch]::Frequency) `
                -GraceSeconds 30) -and
                -not $supervisor.IsComplete) {
                $supervisor.Terminate(130)
            }
        }
        if (([Diagnostics.Stopwatch]::GetTimestamp() - $lastSystemCheck) / [Diagnostics.Stopwatch]::Frequency -ge 1) {
            $script:hostMemoryObservation = Get-R4B1C2HostMemoryObservation
            $script:hostMemoryDecision = New-R4B1C2HostMemoryDecision -Observation $script:hostMemoryObservation `
                -MinimumAvailablePhysicalBytes ([long]$package.minimum_free_ram_bytes) `
                -MinimumCommitHeadroomBytes ([long]$package.minimum_free_ram_bytes)
            $script:backingDeviceObservation = Get-R4B1C2BackingDeviceHealthObservation `
                -Baseline $script:backingDeviceBaseline -Paths $script:backingDevicePaths
            if ($null -ne $script:backingDeviceObservation.next_cursor_record_id -and
                [long]$script:backingDeviceObservation.next_cursor_record_id -gt [long]$script:backingDeviceBaseline.cursor_record_id) {
                $script:backingDeviceBaseline.cursor_record_id = [long]$script:backingDeviceObservation.next_cursor_record_id
            }
            $script:pendingDeviceEvents = @($script:pendingDeviceEvents) + @($script:backingDeviceObservation.new_events)
            $progressStateForGuard = if ($null -ne $lastProgressObservation) { [string]$lastProgressObservation.state } else { 'CHILD_STARTING_NO_PROGRESS_YET' }
            $script:hostGuardDecision = Get-R4B1C2HostGuardDecision -MemoryObservation $script:hostMemoryDecision `
                -DeviceObservation $script:backingDeviceObservation -ProgressState $progressStateForGuard
            $script:progressDeviceClassification = [string]$script:hostGuardDecision.progress_device_classification
            $availableRam = if ($null -ne $script:hostMemoryDecision.physical_available_bytes) { [long]$script:hostMemoryDecision.physical_available_bytes } else { [long]0 }
            try { $freeDisk = [long](Get-PSDrive -Name $driveLetter -ErrorAction Stop).Free }
            catch { $freeDisk = [long]0 }
            $script:minimumFreeRam = [Math]::Min($script:minimumFreeRam, $availableRam)
            $script:minimumFreeDisk = [Math]::Min($script:minimumFreeDisk, $freeDisk)
            if ($null -ne $script:hostMemoryDecision.commit_headroom_bytes) {
                $script:minimumCommitHeadroom = [Math]::Min($script:minimumCommitHeadroom, [long]$script:hostMemoryDecision.commit_headroom_bytes)
            }
            if ($script:hostGuardDecision.should_terminate -and $null -eq $script:hostGuardFailure) {
                $script:hostGuardFailure = $script:hostGuardDecision
                if ($script:hostGuardDecision.progress_device_classification -eq 'PROGRESS_STALE_WITH_DEVICE_IO_ERROR') {
                    $terminalReason = 'PROGRESS_STALE_WITH_DEVICE_IO_ERROR'
                } elseif ($script:hostGuardDecision.progress_device_classification -eq 'DEVICE_IO_FAILURE_BEFORE_PROGRESS_STALE') {
                    $terminalReason = 'DEVICE_IO_FAILURE_BEFORE_PROGRESS_STALE'
                } else {
                    $terminalReason = [string]$script:hostGuardDecision.state
                }
                $measurementResult = if ($script:hostMemoryDecision.state -eq 'HOST_MEMORY_OBSERVATION_UNAVAILABLE' -or
                    $script:backingDeviceObservation.state -eq 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE') { 'INCOMPLETE' } else { 'RESOURCE_BREACH' }
                $progressGateFailed = $true
                $script:hostGuardFailure | Add-Member -NotePropertyName action_taken -NotePropertyValue 'REQUESTED_EXISTING_JOB_OBJECT_TERMINATION_EXIT_125' -Force
                $supervisor.Terminate(125)
            } elseif ($freeDisk -lt [long]$package.minimum_free_disk_during_run_bytes -and $null -eq $script:hostGuardFailure) {
                $terminalReason = 'RAM_OR_DISK_GUARD_BREACH'; $measurementResult = 'RESOURCE_BREACH'
                $supervisor.Terminate(125)
            }
            $lastSystemCheck = [Diagnostics.Stopwatch]::GetTimestamp()
        }
        $snapshot = $supervisor.Snapshot($currentPhase)
        $ownerSample = [Ov1R4B1C2Native+Supervisor]::OwnerSample([uint32]$PID)
        $currentTree = [long]$snapshot.sampled_tree_current_working_set_bytes + [long]$ownerSample.current_working_set_bytes
        $lifetimeTree = [long]$snapshot.conservative_lifetime_peak_sum_bytes + [long]$ownerSample.os_lifetime_peak_working_set_bytes
        if ($currentTree -ge [long]$package.rss_cap_bytes -or $lifetimeTree -ge [long]$package.rss_cap_bytes) {
            $terminalReason = 'RSS_CAP_BREACH_OR_CONSERVATIVE_LIFETIME_ENVELOPE'; $measurementResult = 'RESOURCE_BREACH'
            $supervisor.Terminate(125)
        }
        Write-R4B1C2ResourceSample -Snapshot $snapshot -OwnerSample $ownerSample -AvailableRam $availableRam -FreeDisk $freeDisk `
            -HostMemoryObservation $script:hostMemoryDecision -BackingDeviceObservation $script:backingDeviceObservation `
            -HostGuardDecision $script:hostGuardDecision -NewDeviceEvents $script:pendingDeviceEvents
        $script:pendingDeviceEvents = @()
        $progressNow = [Diagnostics.Stopwatch]::GetTimestamp()
        $heartbeatDue = (($progressNow - $lastHeartbeat) / [Diagnostics.Stopwatch]::Frequency -ge $heartbeatIntervalSeconds)
        $progressUpdated = $false
        if (-not $progressGateFailed -and
            ($progressNow - $lastProgressPoll) / [Diagnostics.Stopwatch]::Frequency -ge 0.25) {
            $progressPath = [string]$artifactPaths.progress
            $progressNow = [Diagnostics.Stopwatch]::GetTimestamp()
            $childAlive = [long]$snapshot.job_active_processes -gt 0
            $observation = Get-R4B1C2ProgressObservation -Path $progressPath `
                -ExpectedPackageId $packageId -ExpectedPackageSha256 $PackageSha256.ToLowerInvariant() `
                -ExpectedAttemptId $attemptId `
                -ExpectedChildIdentities @($snapshot.processes | Select-Object pid, creation_filetime) `
                -ChildAlive $childAlive `
                -StartupElapsedSeconds $(if ($cancelAt -gt 0) { 0.0 } else { (($progressNow - $script:startedTicks) / [Diagnostics.Stopwatch]::Frequency) }) `
                -StartupTimeoutSeconds $progressStartupSeconds -StaleTimeoutSeconds $progressStaleSeconds `
                -LastValidProgress $lastValidProgress -LastValidObservedTicks $lastValidProgressTicks -NowTicks $progressNow
            $lastProgressObservation = $observation
            $lastProgressPoll = $progressNow
            if ($observation.state -eq 'CHILD_PROGRESS_AVAILABLE') {
                $childProgress = $observation.child_progress
                $script:currentPhase = [string]$childProgress.phase
                if ($observation.progress_updated) {
                    $previousState = if ($null -eq $lastValidProgress) { 'CHILD_STARTING_NO_PROGRESS_YET' } else { 'CHILD_PROGRESS_AVAILABLE' }
                    $progressTransitions.Add([pscustomobject]@{
                        from = $previousState; to = 'CHILD_PROGRESS_AVAILABLE'
                        progress_sequence = [long]$childProgress.progress_sequence
                        child_elapsed_seconds = [double]$childProgress.elapsed_seconds
                        observed_at_utc = [DateTime]::UtcNow.ToString('o')
                    })
                    $lastValidProgress = $childProgress
                    $lastValidProgressTicks = $progressNow
                    $script:measurementChildPid = [int]$childProgress.child_pid
                    $progressUpdated = $true
                }
                $wrapperReadBytes = [long](Get-R4B1C2IoSnapshot).read_bytes
                if ([long]$childProgress.logical_io_read_bytes + $wrapperReadBytes -gt
                    [long]$package.cumulative_logical_read_io_cap_bytes) {
                    $terminalReason = 'CUMULATIVE_LOGICAL_READ_IO_CAP_BREACH'
                    $measurementResult = 'RESOURCE_BREACH'
                    $progressGateFailed = $true
                    $supervisor.Terminate(125)
                }
            } elseif ($observation.state -ne 'CHILD_STARTING_NO_PROGRESS_YET') {
                if ($cancelAt -gt 0 -and $observation.state -eq 'CHILD_EXITED_BEFORE_PROGRESS') {
                    $terminalReason = 'OWNER_CANCEL_REQUESTED'
                    $measurementResult = 'CANCELLED'
                } else {
                    $terminalReason = [string]$observation.state
                    $measurementResult = 'INCOMPLETE'
                }
                $script:progressDeviceClassification = Get-R4B1C2ProgressDeviceClassification `
                    -ProgressState ([string]$observation.state) -DeviceState ([string]$script:backingDeviceObservation.state)
                if ($script:progressDeviceClassification -eq 'PROGRESS_STALE_WITH_DEVICE_IO_ERROR') {
                    $terminalReason = 'PROGRESS_STALE_WITH_DEVICE_IO_ERROR'
                }
                $progressGateFailed = $true
                $progressUpdated = $true
                $progressTransitions.Add([pscustomobject]@{
                    from = if ($null -eq $lastValidProgress) { 'CHILD_STARTING_NO_PROGRESS_YET' } else { 'CHILD_PROGRESS_AVAILABLE' }
                    to = [string]$observation.state; observed_at_utc = [DateTime]::UtcNow.ToString('o')
                })
                if ($childAlive) { $supervisor.Terminate(125) }
            }
        }
        if ($heartbeatDue -or $progressUpdated) {
            if ($null -eq $lastProgressObservation) {
                throw 'Progress observation was not initialized before wrapper heartbeat.'
            }
            $ownedProcessIds = @($snapshot.processes | ForEach-Object { [int]$_.pid })
            $competing = @(Get-R4B1C2CompetingHeavyProcesses -WrapperPid $PID -OwnedProcessIds $ownedProcessIds)
            if ($competing.Count -gt 0) {
                $terminalReason = 'COMPETING_HEAVY_PROCESS_APPEARED'; $measurementResult = 'RESOURCE_BREACH'
                $supervisor.Terminate(125)
            }
            Write-R4B1C2Heartbeat -Snapshot $snapshot -OwnerSample $ownerSample `
                -AvailableRam $availableRam -FreeDisk $freeDisk -ProgressObservation $lastProgressObservation `
                -HostMemoryObservation $script:hostMemoryDecision -BackingDeviceObservation $script:backingDeviceObservation `
                -HostGuardDecision $script:hostGuardDecision -NewDeviceEvents $script:pendingDeviceEvents
            $lastHeartbeat = [Diagnostics.Stopwatch]::GetTimestamp()
        }
        if ($snapshot.job_active_processes -eq 0 -and $supervisor.IsComplete) { break }
        if ($supervisor.IsComplete -and $snapshot.job_active_processes -gt 0) {
            $measurementAlive = if ($null -eq $lastValidProgress) {
                $elapsed -le $progressStartupSeconds
            } else {
                @($snapshot.processes | Where-Object {
                    [int]$_.pid -eq [int]$lastValidProgress.child_pid -and $null -eq $_.exit_code
                }).Count -gt 0
            }
            if (-not $measurementAlive) {
                $terminalReason = 'UNEXPECTED_DESCENDANT_OUTLIVED_MEASUREMENT_CHILD'
                $measurementResult = 'INCOMPLETE'
                $supervisor.Terminate(126)
            }
        }
        [Threading.Thread]::Sleep(250)
    }
    $script:hostMemoryObservation = Get-R4B1C2HostMemoryObservation
    $script:hostMemoryDecision = New-R4B1C2HostMemoryDecision -Observation $script:hostMemoryObservation `
        -MinimumAvailablePhysicalBytes ([long]$package.minimum_free_ram_bytes) `
        -MinimumCommitHeadroomBytes ([long]$package.minimum_free_ram_bytes)
    if ($null -ne $script:hostMemoryDecision.commit_headroom_bytes) {
        $script:minimumCommitHeadroom = [Math]::Min($script:minimumCommitHeadroom, [long]$script:hostMemoryDecision.commit_headroom_bytes)
    }
    $script:backingDeviceObservation = Get-R4B1C2BackingDeviceHealthObservation `
        -Baseline $script:backingDeviceBaseline -Paths $script:backingDevicePaths
    if ($null -ne $script:backingDeviceObservation.next_cursor_record_id -and
        [long]$script:backingDeviceObservation.next_cursor_record_id -gt [long]$script:backingDeviceBaseline.cursor_record_id) {
        $script:backingDeviceBaseline.cursor_record_id = [long]$script:backingDeviceObservation.next_cursor_record_id
    }
    $script:pendingDeviceEvents = @($script:backingDeviceObservation.new_events)
    $progressStateAtExit = if ($null -ne $lastProgressObservation) { [string]$lastProgressObservation.state } else { 'CHILD_STARTING_NO_PROGRESS_YET' }
    $script:hostGuardDecision = Get-R4B1C2HostGuardDecision -MemoryObservation $script:hostMemoryDecision `
        -DeviceObservation $script:backingDeviceObservation -ProgressState $progressStateAtExit
    $script:progressDeviceClassification = [string]$script:hostGuardDecision.progress_device_classification
    if ($script:hostGuardDecision.should_terminate -and $null -eq $script:hostGuardFailure) {
        $script:hostGuardFailure = $script:hostGuardDecision
        if ($script:progressDeviceClassification -eq 'PROGRESS_STALE_WITH_DEVICE_IO_ERROR') {
            $terminalReason = 'PROGRESS_STALE_WITH_DEVICE_IO_ERROR'
        } elseif ($script:progressDeviceClassification -eq 'DEVICE_IO_FAILURE_BEFORE_PROGRESS_STALE') {
            $terminalReason = 'DEVICE_IO_FAILURE_BEFORE_PROGRESS_STALE'
        } else {
            $terminalReason = [string]$script:hostGuardDecision.state
        }
        $measurementResult = if ($script:hostMemoryDecision.state -eq 'HOST_MEMORY_OBSERVATION_UNAVAILABLE' -or
            $script:backingDeviceObservation.state -eq 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE') { 'INCOMPLETE' } else { 'RESOURCE_BREACH' }
        $script:hostGuardFailure | Add-Member -NotePropertyName action_taken `
            -NotePropertyValue 'FINAL_RECHECK_AFTER_CHILD_EXIT;ATTEMPT_MARKED_INCOMPLETE' -Force
    }
    $script:finalSnapshot = $supervisor.Snapshot('CHILD_TERMINAL')
    $script:finalOwnerSample = [Ov1R4B1C2Native+Supervisor]::OwnerSample([uint32]$PID)
    if ($null -eq $script:measurementChildPid) { $script:measurementChildPid = [int]$supervisor.RootPid }
    $measurementChildRecord = $script:finalSnapshot.processes | Where-Object { $_.pid -eq $script:measurementChildPid } | Select-Object -First 1
    if ($null -ne $measurementChildRecord -and $null -ne $measurementChildRecord.exit_code) {
        $script:measurementExitCode = [int]$measurementChildRecord.exit_code
    }
    if ($measurementExitCode -eq 0 -and $terminalReason -eq 'CHILD_RUNNING') {
        $script:measurementResult = 'CHILD_EXITED_ZERO_PENDING_VALIDATION'
    } elseif ($null -ne $measurementExitCode -and $measurementExitCode -ne 0 -and $terminalReason -eq 'CHILD_RUNNING') {
        $script:measurementResult = 'INCOMPLETE'
        $script:terminalReason = 'CHILD_NONZERO_EXIT'
    }
    if ($terminalReason -eq 'CHILD_RUNNING') { $script:terminalReason = 'CHILD_EXITED' }
    $script:wrapperPhaseEvents.Add([pscustomobject]@{ name = 'NATIVE_CHILD_AND_MEASUREMENT'; start_monotonic_ticks = $phaseStart; end_monotonic_ticks = [Diagnostics.Stopwatch]::GetTimestamp(); elapsed_seconds = ([Diagnostics.Stopwatch]::GetTimestamp() - $phaseStart) / [Diagnostics.Stopwatch]::Frequency })
} catch {
    $wrapperExceptionOccurred = $true
    $wrapperExceptionText = $_.Exception.ToString()
    if ($childStarted -and $null -ne $supervisor) {
        $terminalReason = if ($terminalReason -eq 'CHILD_RUNNING') { 'WRAPPER_EXCEPTION' } else { $terminalReason }
        $measurementResult = 'INCOMPLETE'
        try { $supervisor.Terminate(127) } catch { $wrapperExceptionText += "`nTermination error: $($_.Exception.Message)" }
    } else {
        $terminalReason = if ($PrelaunchOnly) { 'PRELAUNCH_VALIDATION_FAIL' } else { 'PRECHECK_OR_CHILD_START_FAILURE' }
    }
} finally {
    if ($null -ne $supervisor) {
        try {
            $script:finalSnapshot = $supervisor.Snapshot('WRAPPER_FINALIZATION')
            $script:finalOwnerSample = [Ov1R4B1C2Native+Supervisor]::OwnerSample([uint32]$PID)
            if ($null -eq $measurementExitCode) {
                $exitPid = if ($null -ne $measurementChildPid) { $measurementChildPid } else { [int]$supervisor.RootPid }
                $exitRecord = $finalSnapshot.processes | Where-Object { $_.pid -eq $exitPid } | Select-Object -First 1
                if ($null -ne $exitRecord -and $null -ne $exitRecord.exit_code) { $measurementExitCode = [int]$exitRecord.exit_code }
            }
        } catch {
            $wrapperExceptionOccurred = $true
            $wrapperExceptionText = if ($null -eq $wrapperExceptionText) { $_.Exception.ToString() } else { "$wrapperExceptionText`n$($_.Exception.ToString())" }
            $terminalReason = 'FINAL_PROCESS_ACCOUNTING_FAILURE'
            $measurementResult = 'INCOMPLETE'
        }
        try { $supervisor.Dispose() } catch {
            $wrapperExceptionOccurred = $true; $wrapperExceptionText = "$wrapperExceptionText`n$($_.Exception.ToString())"
            $terminalReason = 'JOB_OBJECT_CLEANUP_FAILURE'; $measurementResult = 'INCOMPLETE'
        }
    }
    if ($consumptionComplete -and (Test-Path -LiteralPath $output)) {
        try {
            if (-not $childStarted -and $measurementResult -eq 'NOT_STARTED') {
                $measurementResult = 'INCOMPLETE'
                if ($terminalReason -eq 'PRECHECK') { $terminalReason = 'CHILD_START_FAILED_AFTER_CONSUMPTION' }
            }
            $finalizationStartTicks = [Diagnostics.Stopwatch]::GetTimestamp()
            $finalizationCpuStart = (Get-Process -Id $PID).TotalProcessorTime.TotalSeconds
            $progressPath = [string]$artifactPaths.progress
            $reportPath = [string]$artifactPaths.child_report
            $ioPath = [string]$artifactPaths.child_io_ledger
            $phasePath = [string]$artifactPaths.phase_timing
            $stdoutPath = [string]$artifactPaths.stdout
            $stderrPath = [string]$artifactPaths.stderr
            $terminalPath = [string]$artifactPaths.terminal_receipt
            $childProgress = $null
            $progressFinalizationReadError = $null
            if (Test-Path -LiteralPath $progressPath -PathType Leaf) {
                try { $childProgress = Get-R4B1C2TrackedJson -Path $progressPath -Class 'PROGRESS' }
                catch {
                    $progressFinalizationReadError = $_.Exception.Message
                    $measurementResult = 'INCOMPLETE'
                    if (-not $progressGateFailed) { $terminalReason = 'CHILD_PROGRESS_IO_ERROR' }
                }
            }
            $childReport = if (Test-Path -LiteralPath $reportPath) { Get-R4B1C2TrackedJson -Path $reportPath -Class 'REPORT' } else { $null }
            $childIoAvailable = Test-Path -LiteralPath $ioPath -PathType Leaf
            if ($childIoAvailable) {
                $childIo = Get-R4B1C2TrackedJson -Path $ioPath -Class 'MANIFEST_INVENTORY'
            } else {
                $emptyChildClasses = [ordered]@{}
                foreach ($class in $package.required_io_classes) {
                    $emptyChildClasses[$class] = [ordered]@{ read_bytes = 0; write_bytes = 0; read_operations = 0; write_operations = 0; authenticated_logical_bytes_subset = 0 }
                }
                $childIo = [pscustomobject]@{
                    semantics = 'Child ledger missing; available child logical I/O is unclassified.'
                    files = @(); by_class = [pscustomobject]$emptyChildClasses
                    read_bytes = [long]0; write_bytes = [long]0; read_operations = [long]0; write_operations = [long]0
                    authenticated_logical_bytes = [long]0
                }
            }
            $childIoMissingClasses = @($package.required_io_classes | Where-Object { $null -eq $childIo.by_class.PSObject.Properties[$_] })
            $childIo | Add-Member -NotePropertyName classification_complete `
                -NotePropertyValue ($childIoAvailable -and $childIoMissingClasses.Count -eq 0) -Force
            $additionalChildRows = @()
            if ($childIoAvailable) {
                $ledgerFileBytes = [long](Get-Item -LiteralPath $ioPath).Length
                $additionalChildRows += [pscustomobject]@{
                    path = $ioPath; class = 'REPORT'; read_bytes = 0; write_bytes = $ledgerFileBytes
                    read_operations = 0; write_operations = 1
                }
            }
            $stdoutCoverageComplete = $true
            foreach ($streamInfo in @(
                [pscustomobject]@{ path = $stdoutPath; class = 'STDOUT' },
                [pscustomobject]@{ path = $stderrPath; class = 'STDERR' }
            )) {
                $loggedBytes = if (Test-Path -LiteralPath $streamInfo.path -PathType Leaf) { [long](Get-Item -LiteralPath $streamInfo.path).Length } else { [long]0 }
                $streamClass = $childIo.by_class.PSObject.Properties[$streamInfo.class]
                $countedBytes = if ($null -ne $streamClass) { [long]$streamClass.Value.write_bytes } else { [long]0 }
                if ($loggedBytes -lt $countedBytes) {
                    $stdoutCoverageComplete = $false
                } elseif ($loggedBytes -gt $countedBytes) {
                    $additionalChildRows += [pscustomobject]@{
                        path = $streamInfo.path; class = $streamInfo.class; read_bytes = 0
                        write_bytes = ($loggedBytes - $countedBytes); read_operations = 0; write_operations = 1
                    }
                }
            }
            $rootChild = if ($null -ne $finalSnapshot -and $null -ne $supervisor) {
                $finalSnapshot.processes | Where-Object { $_.pid -eq $supervisor.RootPid } | Select-Object -First 1
            } else { $null }
            $measurementChild = if ($null -ne $finalSnapshot -and $null -ne $lastValidProgress) {
                $finalSnapshot.processes | Where-Object { [int]$_.pid -eq [int]$lastValidProgress.child_pid } | Select-Object -First 1
            } else { $null }
            $samplePath = [string]$artifactPaths.resource_samples
            $ownerHeartbeatPath = [string]$artifactPaths.heartbeat
            $osPeak = [ordered]@{
                schema = 'ov1.r4b1c2.os-lifetime-process-tree-peak.v1'
                package_id = $packageId; wrapper_pid = $PID; wrapper_creation_filetime = $wrapperCreation
                wrapper_parent_pid = $wrapperParentPid; wrapper_parent_creation_filetime = $wrapperParentCreation
                wrapper_start_utc = if ($null -ne $finalOwnerSample) { $finalOwnerSample.creation_utc } else { $null }
                wrapper_end_utc = [DateTime]::UtcNow.ToString('o')
                wrapper_current_working_set_bytes = if ($null -ne $finalOwnerSample) { $finalOwnerSample.current_working_set_bytes } else { $null }
                wrapper_peak_working_set_bytes = if ($null -ne $finalOwnerSample) { $finalOwnerSample.os_lifetime_peak_working_set_bytes } else { $null }
                child_processes = if ($null -ne $finalSnapshot) { $finalSnapshot.processes } else { @() }
                low_resource_v1_job_policy = if ($null -ne $finalSnapshot -and $finalSnapshot.resource_profile_id -eq 'LOW_RESOURCE_V1') {
                    [pscustomobject]@{
                        logical_processor_count = $finalSnapshot.logical_processor_count
                        cpu_rate_control_flags = $finalSnapshot.cpu_rate_control_flags
                        cpu_rate_basis_points = $finalSnapshot.cpu_rate_basis_points
                        process_priority_class = $finalSnapshot.process_priority_class
                        process_priority_name = $finalSnapshot.process_priority_name
                        child_thread_environment = $finalSnapshot.child_thread_environment
                        process_priority_classes = @($finalSnapshot.processes | ForEach-Object {
                            [pscustomobject]@{ pid = $_.pid; priority_class = $_.priority_class }
                        })
                    }
                } else { $null }
                process_job_total = if ($null -ne $finalSnapshot) { $finalSnapshot.job_total_processes } else { 0 }
                process_job_terminated = if ($null -ne $finalSnapshot) { $finalSnapshot.job_terminated_processes } else { 0 }
                process_accounting_complete = ($null -ne $finalSnapshot -and $finalSnapshot.complete -eq $true -and
                    $finalSnapshot.processes.Count -eq $finalSnapshot.job_total_processes -and
                    @($finalSnapshot.processes | Where-Object { $_.metrics_complete -ne $true }).Count -eq 0 -and
                    $null -ne $finalOwnerSample -and $finalOwnerSample.metrics_complete -eq $true)
                os_lifetime_peak_process_tree_rss_bytes = $peakOsLifetimeTreeBytes
                sampled_peak_process_tree_rss_bytes = $peakSampledTreeBytes
                rss_cap_bytes = [long]$package.rss_cap_bytes
                lifetime_peak_semantics = 'Wrapper PeakWorkingSetSize plus the sum of retained Job Object member PeakWorkingSetSize values, a conservative envelope and not a simultaneous aggregate.'
            }
            [void](Write-R4B1C2AtomicJson -Path $osPeakPath -Value $osPeak -Class 'RESOURCE_SAMPLES')
            $finalizationEndTicks = [Diagnostics.Stopwatch]::GetTimestamp()
            $finalizationCpuEnd = (Get-Process -Id $PID).TotalProcessorTime.TotalSeconds
            $script:wrapperPhaseEvents.Add([pscustomobject]@{
                name = 'TERMINAL_RECEIPT_FINALIZATION_PREINVENTORY'
                start_monotonic_ticks = $finalizationStartTicks; end_monotonic_ticks = $finalizationEndTicks
                monotonic_frequency = [Diagnostics.Stopwatch]::Frequency
                wall_seconds = ($finalizationEndTicks - $finalizationStartTicks) / [Diagnostics.Stopwatch]::Frequency
                process_cpu_seconds = [Math]::Max(0, $finalizationCpuEnd - $finalizationCpuStart)
                inclusion_relationship = 'Disjoint wrapper finalization segment; ends before timing-sidecar serialization and output-manifest inventory/hash. Those file payloads and operations are accounted in complete-attempt I/O; fixed micro timings are in the child report.'
            })
            $wrapperPhaseDocument = [ordered]@{
                schema = 'ov1.r4b1c2.wrapper-phase-timing.v1'; package_id = $packageId
                events = @($script:wrapperPhaseEvents)
                child_phase_ledger_16 = if ($null -ne $childReport) { $childReport.timing.phase_ledger_16 } else { @() }
                phase_16_relationship = 'Child phase 16 measures report-construction preparation; repeated report/terminal serialization and hashing are in child micro-measurements; this file records wrapper terminal finalization separately without adding overlapping wall time.'
                measurement_administrative_stop_seconds = 3459; is_r4b2_t_limit = $false
            }
            [void](Write-R4B1C2AtomicJson -Path $wrapperPhasePath -Value $wrapperPhaseDocument -Class 'REPORT')
            $outputFiles = @()
            foreach ($path in @($progressPath, $reportPath, $ioPath, $phasePath, $stdoutPath, $stderrPath,
                $heartbeatHistoryPath,
                $samplePath, $ownerHeartbeatPath, $oneUsePath, $persistentOneUsePath, $osPeakPath, $wrapperPhasePath)) {
                if (Test-Path -LiteralPath $path -PathType Leaf) {
                    $hash = Get-R4B1C2TrackedHash -Path $path -Class 'MANIFEST_INVENTORY'
                    $item = Get-Item -LiteralPath $path
                    $manifestPath = if ([IO.Path]::GetFullPath($path).StartsWith($output + '\', [StringComparison]::OrdinalIgnoreCase)) {
                        $path.Substring($output.Length).TrimStart('\')
                    } else { [IO.Path]::GetFullPath($path) }
                    $outputFiles += [pscustomobject]@{ path = $manifestPath; bytes = $item.Length; sha256 = $hash }
                }
            }
            $outputManifestPath = [string]$artifactPaths.output_manifest
            $outputManifest = [ordered]@{
                schema = 'ov1.r4b1c2.output-manifest.v1'
                package_id = $packageId; package_sha256 = $PackageSha256.ToLowerInvariant()
                files = $outputFiles; self_reference_excluded = $true; terminal_receipt_excluded = $true
                complete_attempt_io_ledger_excluded = $true
                exclusions = 'The manifest excludes itself, the final terminal receipt, and the complete-attempt ledger to avoid self-referential hashes; those artifacts are separately closed and the ledger is written last before terminal receipt.'
                child_exit_code = $measurementExitCode; resource_samples = $sampleCount
            }
            [void](Write-R4B1C2AtomicJson -Path $outputManifestPath -Value $outputManifest -Class 'MANIFEST_INVENTORY')
            $outputManifestSha = Get-R4B1C2TrackedHash -Path $outputManifestPath -Class 'MANIFEST_INVENTORY'
            $wrapperExceptionState = New-R4B1C2ExceptionState -Occurred $wrapperExceptionOccurred -Text $wrapperExceptionText
            $terminal = [ordered]@{
                task_id = $taskId; package_id = $packageId; result = $measurementResult; terminal_reason = $terminalReason
                delivery_head = $head; code_commit = $codeParent; package_sha256 = $PackageSha256.ToLowerInvariant()
                authorization_receipt_id = $authorization.receipt_id; authorization_receipt_sha256 = $authorizationSha
                attempt_id = $attemptId
                attempt_consumed = $true; child_started = $childStarted; wrapper_pid = $PID
                wrapper_parent_pid = $wrapperParentPid; wrapper_parent_creation_filetime = $wrapperParentCreation
                persistent_one_use_marker_path = $persistentOneUsePath
                persistent_one_use_marker_sha256 = $consumption.persistent_marker_sha256
                wrapper_creation_filetime = $wrapperCreation; wrapper_process_lifetime_peak_working_set_bytes = if ($null -ne $finalOwnerSample) { $finalOwnerSample.os_lifetime_peak_working_set_bytes } else { $null }
                native_job_root_pid = if ($null -ne $supervisor) { $supervisor.RootPid } else { $null }
                child_pid = if ($null -ne $measurementChildPid) { $measurementChildPid } else { $null }
                child_creation_filetime = if ($null -ne $measurementChild) { $measurementChild.creation_filetime } else { $null }
                child_exit_code = $measurementExitCode; child_processes = if ($null -ne $finalSnapshot) { $finalSnapshot.processes } else { @() }
                child_success_contract = @{}
                os_lifetime_peak_process_tree_rss_bytes = $peakOsLifetimeTreeBytes
                os_lifetime_peak_semantics = 'Owner wrapper lifetime PeakWorkingSetSize plus the sum of each Job Object member lifetime PeakWorkingSetSize; conservative envelope, not claimed as simultaneous aggregate.'
                sampled_peak_process_tree_rss_bytes = $peakSampledTreeBytes; rss_cap_bytes = 603979776
                minimum_available_ram_bytes = if ($minimumFreeRam -eq [long]::MaxValue) { $null } else { $minimumFreeRam }
                minimum_free_disk_bytes = if ($minimumFreeDisk -eq [long]::MaxValue) { $null } else { $minimumFreeDisk }
                host_guard_contract = $hostGuardContract
                host_guard_terminal_state = if ($null -ne $hostGuardFailure) { [string]$hostGuardFailure.state } else { 'HOST_GUARD_OK' }
                host_guard_failure = $hostGuardFailure
                host_memory_observation = $hostMemoryObservation
                host_memory_decision = $hostMemoryDecision
                minimum_commit_headroom_bytes = if ($minimumCommitHeadroom -eq [long]::MaxValue) { $null } else { $minimumCommitHeadroom }
                commit_headroom_reserve_bytes = [long]$package.minimum_free_ram_bytes
                commit_reserve_derivation = 'Reuses the versioned plan minimum_free_ram_bytes as a distinct host commit-headroom reserve; no percentage is applied.'
                pagefile_configuration = if ($null -ne $hostMemoryDecision) { $hostMemoryDecision.pagefile_configuration } else { $null }
                pagefile_usage = if ($null -ne $hostMemoryDecision) { $hostMemoryDecision.pagefile_usage } else { $null }
                backing_device_paths = $backingDevicePaths
                backing_device_baseline = $backingDeviceBaseline
                backing_device_observation = $backingDeviceObservation
                progress_device_classification = $progressDeviceClassification
                process_job_total = if ($null -ne $finalSnapshot) { $finalSnapshot.job_total_processes } else { 0 }
                process_job_terminated = if ($null -ne $finalSnapshot) { $finalSnapshot.job_terminated_processes } else { 0 }
                sampled_resource_rows = $sampleCount; resource_sample_path = $samplePath
                child_report_path = $reportPath; child_progress_path = $progressPath; phase_timing_path = $phasePath
                heartbeat_history_path = $heartbeatHistoryPath
                progress_state = if ($null -ne $lastProgressObservation) { $lastProgressObservation.state } else { 'NOT_OBSERVED' }
                progress_available = ($null -ne $lastProgressObservation -and $lastProgressObservation.progress_available -eq $true)
                progress_finalization_read_error = $progressFinalizationReadError
                progress_startup_timeout_seconds = [double]$package.progress_startup_timeout_seconds
                progress_runtime_stale_timeout_seconds = [double]$package.progress_runtime_stale_timeout_seconds
                progress_transitions = @($progressTransitions)
                child_io_ledger_path = $ioPath; complete_attempt_io_ledger_path = $wrapperIoPath
                native_process_io_counters_semantics = 'Read/write/other transfer bytes and operation counts by retained process handle; separate from per-path logical payload ledger and not summed with it.'
                output_manifest_path = $outputManifestPath; output_manifest_sha256 = $outputManifestSha
                wrapper_exception_state = $wrapperExceptionState.state; wrapper_exception_occurred = $wrapperExceptionState.occurred
                wrapper_exception = $wrapperExceptionState.text; measurement_administrative_stop_seconds = 3459
                watchdog_is_r4b2_t_limit = $false; network_activity = $false; private_api_or_credentials = $false
                account_or_order_activity = $false; trading_or_promotion = $false; automatic_restart = $false
                automatic_second_attempt = $false; r4b2_launched = $false; finalized_at_utc = [DateTime]::UtcNow.ToString('o')
            }
            $terminalBytes = (ConvertTo-R4B1C2JsonBytes -Value $terminal).LongLength
            $wrapperIo = Get-R4B1C2IoSnapshot
            $completeIo = New-R4B1C2CompleteAttemptIoLedger -ChildIo $childIo -AdditionalChildRows $additionalChildRows `
                -WrapperIo $wrapperIo -LedgerPath $wrapperIoPath -TerminalWriteBytes $terminalBytes `
                -ReadCapBytes ([long]$package.cumulative_logical_read_io_cap_bytes)
            $childContract = if ($null -ne $childReport -and $null -ne $rootChild -and $null -ne $measurementChild) {
                Test-R4B1C2ChildSuccessContract -Report $childReport -IoLedger $completeIo -Package $package -ExpectedHead $head `
                    -WrapperPid $PID -WrapperCreationFiletime $wrapperCreation `
                    -ChildPid ([int]$measurementChildPid) -ChildCreationFiletime ([long]$measurementChild.creation_filetime)
            } else { [pscustomobject]@{ pass = $false; checks = [ordered]@{ report_and_process_identity_present = $false } } }
            $progressFinalContract = ($null -ne $childProgress -and
                $childProgress.package_id -ceq $packageId -and
                ([string]$childProgress.package_sha256).ToLowerInvariant() -ceq $PackageSha256.ToLowerInvariant() -and
                $childProgress.attempt_id -ceq $attemptId -and
                $null -ne $measurementChild -and
                [int]$childProgress.child_pid -eq [int]$measurementChild.pid -and
                [long]$childProgress.child_creation_filetime -eq [long]$measurementChild.creation_filetime -and
                $childProgress.terminal_state -ceq 'COMPLETE' -and
                $null -eq $progressFinalizationReadError -and
                ($null -eq $lastValidProgress -or
                    [long]$childProgress.progress_sequence -ge [long]$lastValidProgress.progress_sequence))
            $wrapperCorePass = ($measurementExitCode -eq 0 -and $progressFinalContract -and
                $null -ne $childReport -and $childReport.result -eq 'MEASUREMENT_COMPLETE' -and
                $null -ne $finalSnapshot -and $finalSnapshot.complete -eq $true -and $finalSnapshot.job_active_processes -eq 0 -and
                $finalSnapshot.processes.Count -eq $finalSnapshot.job_total_processes -and
                @($finalSnapshot.processes | Where-Object { $_.metrics_complete -ne $true }).Count -eq 0 -and
                $peakSampledTreeBytes -lt [long]$package.rss_cap_bytes -and $peakOsLifetimeTreeBytes -lt [long]$package.rss_cap_bytes -and
                $minimumFreeRam -ge [long]$package.minimum_free_ram_bytes -and
                $minimumFreeDisk -ge [long]$package.minimum_free_disk_during_run_bytes -and
                $minimumCommitHeadroom -ge [long]$package.minimum_free_ram_bytes -and
                $hostGuardFailure -eq $null -and $null -ne $hostGuardDecision -and $hostGuardDecision.state -eq 'HOST_GUARD_OK' -and
                $sampleCount -gt 0 -and $stdoutCoverageComplete -and $childIo.classification_complete -eq $true -and
                $osPeak.process_accounting_complete -eq $true -and -not $wrapperExceptionOccurred)
            if ($wrapperCorePass -and $childContract.pass -eq $true) {
                $measurementResult = 'PASS'
                if ($terminalReason -eq 'CHILD_EXITED') { $terminalReason = 'MEASUREMENT_COMPLETE' }
            } elseif ($measurementResult -eq 'CHILD_EXITED_ZERO_PENDING_VALIDATION' -or $measurementResult -eq 'RUNNING' -or $measurementResult -eq 'NOT_STARTED') {
                $measurementResult = 'INCOMPLETE'; $terminalReason = 'CHILD_SUCCESS_CONTRACT_UNMET'
            }
            $terminal.result = $measurementResult; $terminal.terminal_reason = $terminalReason
            $terminal.child_success_contract = $childContract.checks
            $terminal.child_success_contract.progress_final_contract = $progressFinalContract
            $terminal.io_ledger_classification_complete = $completeIo.classification_complete
            $terminal.io_ledger_complete_attempt_read_bytes = $completeIo.complete_attempt.read_bytes
            $terminal.io_ledger_complete_attempt_write_bytes = $completeIo.complete_attempt.write_bytes
            $terminal.wrapper_exception_state = (New-R4B1C2ExceptionState -Occurred $wrapperExceptionOccurred -Text $wrapperExceptionText).state
            $terminal.wrapper_exception_occurred = $wrapperExceptionOccurred
            $terminal.wrapper_exception = if ($wrapperExceptionOccurred) { $wrapperExceptionText } else { $null }
            $terminalBytes = (ConvertTo-R4B1C2JsonBytes -Value $terminal).LongLength
            $wrapperIo = Get-R4B1C2IoSnapshot
            $completeIo = New-R4B1C2CompleteAttemptIoLedger -ChildIo $childIo -AdditionalChildRows $additionalChildRows `
                -WrapperIo $wrapperIo -LedgerPath $wrapperIoPath -TerminalWriteBytes $terminalBytes `
                -ReadCapBytes ([long]$package.cumulative_logical_read_io_cap_bytes)
            $childContract = if ($null -ne $childReport -and $null -ne $rootChild -and $null -ne $measurementChild) {
                Test-R4B1C2ChildSuccessContract -Report $childReport -IoLedger $completeIo -Package $package -ExpectedHead $head `
                    -WrapperPid $PID -WrapperCreationFiletime $wrapperCreation `
                    -ChildPid ([int]$measurementChildPid) -ChildCreationFiletime ([long]$measurementChild.creation_filetime)
            } else { [pscustomobject]@{ pass = $false; checks = [ordered]@{ report_and_process_identity_present = $false } } }
            $terminal.child_success_contract = $childContract.checks
            if ($measurementResult -eq 'PASS' -and -not $childContract.pass) {
                $measurementResult = 'INCOMPLETE'; $terminalReason = 'FINAL_IO_CONTRACT_CHANGED'
                $terminal.result = $measurementResult; $terminal.terminal_reason = $terminalReason
            }
            $terminalBytes = (ConvertTo-R4B1C2JsonBytes -Value $terminal).LongLength
            $wrapperIo = Get-R4B1C2IoSnapshot
            $completeIo = New-R4B1C2CompleteAttemptIoLedger -ChildIo $childIo -AdditionalChildRows $additionalChildRows `
                -WrapperIo $wrapperIo -LedgerPath $wrapperIoPath -TerminalWriteBytes $terminalBytes `
                -ReadCapBytes ([long]$package.cumulative_logical_read_io_cap_bytes)
            [void](Write-R4B1C2AtomicJson -Path $wrapperIoPath -Value $completeIo -Class 'MANIFEST_INVENTORY')
            [void](Write-R4B1C2AtomicJson -Path $terminalPath -Value $terminal -Class 'TERMINAL_RECEIPT')
        } catch {
            $wrapperExceptionOccurred = $true
            $wrapperExceptionText = if ($null -eq $wrapperExceptionText) { $_.Exception.ToString() } else { "$wrapperExceptionText`n$($_.Exception.ToString())" }
            $terminalReason = 'TERMINAL_FINALIZATION_FAILURE'; $measurementResult = 'INCOMPLETE'
            try {
                $failure = [ordered]@{ package_id = $packageId; result = 'INCOMPLETE'; terminal_reason = $terminalReason
                    wrapper_exception_occurred = $true; wrapper_exception = $wrapperExceptionText; finalized_at_utc = [DateTime]::UtcNow.ToString('o') }
                [void](Write-R4B1C2AtomicJson -Path ([string]$artifactPaths.wrapper_failure) -Value $failure -Class 'REPORT')
            } catch { }
        }
    }
    [Console]::remove_CancelKeyPress($cancelHandler)
    if ($pythonPathWasSet) { $env:PYTHONPATH = $oldPythonPath } else { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
}

if (-not $prelaunchPassed -and $PrelaunchOnly) {
    [pscustomobject]@{ PRELAUNCH_VALIDATION = 'FAIL'; CHILD_STARTED = 'NO'; terminal_reason = $terminalReason; error = $wrapperExceptionText; failure_evidence = $script:wrapperFailureEvidence } | ConvertTo-Json -Depth 8
    exit 2
}
if ($childStarted) {
    if ($measurementResult -ne 'PASS') { exit 2 }
    exit 0
}
if ($consumptionComplete -and -not $childStarted) {
    exit 2
}
