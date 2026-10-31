param(
    [string]$Repository = 'F:\quant\OV1_Adaptive_Volatility_Quant_Engine',
    [Parameter(Mandatory = $true)][string]$ExpectedHead,
    [Parameter(Mandatory = $true)][string]$PackageSha256,
    [switch]$PrelaunchOnly,
    [string]$AuthorizationReceipt
)

$ErrorActionPreference = 'Stop'
$taskId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-005-PREPARATION'
$packageId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-005'
$expectedBranch = 'task/ov1-001-historical-live-readonly-feasibility'
$expectedMain = '9daab97bfa9952436a649cceec78319cba2cb8bb'
$packageRelative = 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_005_PREP\owner-run-package.json'
$packagePath = Join-Path $Repository $packageRelative
$nativePath = Join-Path $Repository 'tools\market_data\r4b1c2_resource_gap_native.cs'
$helperPath = Join-Path $Repository 'tools\market_data\r4b1c2_resource_gap_helpers.ps1'
$planPath = Join-Path $Repository 'evidence\OV1-001\R4B1C_RESOURCE_CONTRACT\r4b2-resource-plan-v1.json'
$sourcePath = Join-Path $Repository 'evidence\OV1-001\public_four_hour_rerun\20260930T120436Z-adc7adb1b7'
$existingSpool = Join-Path $Repository 'evidence\OV1-001\public_four_hour_rerun\.ov1-replay-spools\spool-b4fe5c1135284d7d94a708c587c1a044'
$r4Receipt = Join-Path $Repository 'evidence\OV1-001\R4_NONPROMOTABLE_DIAGNOSTIC\OV1-001_R4_EVIDENCE_RECEIPT.json'
$captureReceipt = Join-Path $Repository 'evidence\OV1-001\OV1-001_FOUR_HOUR_CAPTURE_EVIDENCE_RECEIPT.json'
$r2Receipt = Join-Path $Repository 'evidence\OV1-001\OV1-001_R2_EVIDENCE_RECEIPT.json'
$output = Join-Path $Repository 'evidence\OV1-001\owner_pilot_runs\R4B1C2-INSTRUMENTED-RESOURCE-GAP-005'
$persistentOneUsePath = Join-Path $env:LOCALAPPDATA ("OV1\R4B1C2-Package005-{0}.consumed.json" -f $PackageSha256.ToLowerInvariant())
$osPeakPath = Join-Path $output 'resource-gap-os-peak-process-tree.json'
$wrapperIoPath = Join-Path $output 'resource-gap-wrapper-io-ledger.json'
$wrapperPhasePath = Join-Path $output 'resource-gap-wrapper-phase-timing.json'
$venvPython = Join-Path $Repository '.venv\Scripts\python.exe'
$wrapperExceptionOccurred = $false
$wrapperExceptionText = $null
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
$startedTicks = [long]0
$currentPhase = 'PRECHECK'
$peakSampledTreeBytes = [long]0
$peakOsLifetimeTreeBytes = [long]0
$minimumFreeRam = [long]::MaxValue
$minimumFreeDisk = [long]::MaxValue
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

function Write-R4B1C2Heartbeat {
    param(
        [Parameter(Mandatory = $true)][object]$Snapshot,
        [Parameter(Mandatory = $true)][object]$OwnerSample,
        [Parameter(Mandatory = $true)][long]$AvailableRam,
        [Parameter(Mandatory = $true)][long]$FreeDisk,
        [Parameter(Mandatory = $true)][object]$ChildProgress
    )
    $treeCurrent = [long]$Snapshot.sampled_tree_current_working_set_bytes + [long]$OwnerSample.current_working_set_bytes
    $treeLifetime = [long]$Snapshot.conservative_lifetime_peak_sum_bytes + [long]$OwnerSample.os_lifetime_peak_working_set_bytes
    $elapsed = ([Diagnostics.Stopwatch]::GetTimestamp() - $startedTicks) / [Diagnostics.Stopwatch]::Frequency
    $heartbeat = [ordered]@{
        task_id = $taskId; package_id = $packageId; heartbeat_utc = [DateTime]::UtcNow.ToString('o')
        current_phase = $currentPhase; raw_cursor = if ($null -ne $ChildProgress) { $ChildProgress.raw_cursor } else { 0 }
        normalized_cursor = if ($null -ne $ChildProgress) { $ChildProgress.normalized_cursor } else { 0 }
        traversal = if ($null -ne $ChildProgress) { $ChildProgress.traversal } else { $null }
        cumulative_logical_read_io_bytes = if ($null -ne $ChildProgress) { $ChildProgress.logical_io_read_bytes } else { 0 }
        cumulative_logical_write_io_bytes = if ($null -ne $ChildProgress) { $ChildProgress.logical_io_write_bytes } else { 0 }
        sampled_current_process_tree_rss_bytes = $treeCurrent
        sampled_peak_process_tree_rss_bytes = $peakSampledTreeBytes
        os_lifetime_peak_process_tree_rss_sum_bytes = $treeLifetime
        minimum_available_ram_bytes = $AvailableRam; minimum_free_disk_bytes = $FreeDisk
        resource_guard_state = 'PASS'; elapsed_seconds = $elapsed; watchdog_seconds = 3459
        job_active_processes = $Snapshot.job_active_processes
        child_terminal_state = if ($null -ne $ChildProgress) { $ChildProgress.terminal_state } else { 'STARTING' }
    }
    $path = Join-Path $output 'owner-wrapper-heartbeat.json'
    [void](Write-R4B1C2AtomicJson -Path $path -Value $heartbeat -Class 'HEARTBEAT')
}

function Write-R4B1C2ResourceSample {
    param([object]$Snapshot, [object]$OwnerSample, [long]$AvailableRam, [long]$FreeDisk)
    $treeCurrent = [long]$Snapshot.sampled_tree_current_working_set_bytes + [long]$OwnerSample.current_working_set_bytes
    $treeLifetime = [long]$Snapshot.conservative_lifetime_peak_sum_bytes + [long]$OwnerSample.os_lifetime_peak_working_set_bytes
    $script:peakSampledTreeBytes = [Math]::Max($script:peakSampledTreeBytes, $treeCurrent)
    $script:peakOsLifetimeTreeBytes = [Math]::Max($script:peakOsLifetimeTreeBytes, $treeLifetime)
    $sample = [ordered]@{
        sample_index = $script:sampleCount + 1; monotonic_ticks = [Diagnostics.Stopwatch]::GetTimestamp()
        sample_utc = [DateTime]::UtcNow.ToString('o'); phase = $currentPhase
        owner_wrapper = $OwnerSample; job = $Snapshot; current_tree_working_set_bytes = $treeCurrent
        sampled_tree_peak_rss_bytes = $script:peakSampledTreeBytes
        os_lifetime_peak_tree_sum_bytes = $treeLifetime
        rss_cap_bytes = 603979776; available_ram_bytes = $AvailableRam; free_disk_bytes = $FreeDisk
    }
    $path = Join-Path $output 'process-tree-resource-samples.jsonl'
    $line = (Get-R4B1C2SafeJson -Value $sample) + "`n"
    [IO.File]::AppendAllText($path, $line, [Text.UTF8Encoding]::new($false))
    Add-R4B1C2IoObservation -Path $path -Direction write -Bytes ([Text.Encoding]::UTF8.GetByteCount($line)) -Class 'RESOURCE_SAMPLES'
    $script:sampleCount++
}

[Console]::add_CancelKeyPress($cancelHandler)
try {
    $Repository = (Resolve-Path -LiteralPath $Repository -ErrorAction Stop).Path
    if ((Get-Location).Path -ne $Repository) { throw 'Current working directory does not equal the repository root.' }
    . $helperPath
    if ($ExpectedHead -notmatch '^[0-9a-f]{40}$' -or $PackageSha256 -notmatch '^[0-9a-f]{64}$') {
        throw 'Expected HEAD or package SHA-256 is malformed.'
    }
    if (-not (Test-Path -LiteralPath $packagePath -PathType Leaf) -or
        [bool]((Get-Item -LiteralPath $packagePath).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Pinned Package 005 file is missing or linked.'
    }
    Assert-R4B1C2PackageDigest -Actual (Get-R4B1C2TrackedHash -Path $packagePath) -Expected $PackageSha256
    $package = Get-R4B1C2TrackedJson -Path $packagePath
    if ($package.package_id -ne $packageId -or $package.task_id -ne $taskId -or
        $package.repository_root -ne $Repository -or $package.branch -ne $expectedBranch -or
        $package.expected_main -ne $expectedMain -or
        [IO.Path]::GetFullPath([string]$package.package_path) -cne [IO.Path]::GetFullPath($packagePath) -or
        $package.owner_resource_gap_measurement_authorization_present -ne $false -or
        $package.package_005_launched -ne $false -or $package.r4b2_launched -ne $false -or
        $package.automatic_second_attempt -ne $false -or $package.measurement_administrative_stop_seconds -ne 3459 -or
        $package.rss_cap_bytes -ne 603979776 -or $package.cumulative_logical_read_io_cap_bytes -ne 68719476736 -or
        $package.target_raw_cutoff -ne 671670 -or $package.expected_normalized_extent -ne 751085) {
        throw 'Fixed Package 005 identity or safety contract differs.'
    }
    $expectedArtifactPaths = [ordered]@{
        heartbeat = Join-Path $output 'owner-wrapper-heartbeat.json'
        progress = Join-Path $output 'resource-gap-progress.json'
        resource_samples = Join-Path $output 'process-tree-resource-samples.jsonl'
        os_peak_memory = $osPeakPath
        child_io_ledger = Join-Path $output 'resource-gap-io-ledger.json'
        complete_io_ledger = $wrapperIoPath
        phase_timing = Join-Path $output 'resource-gap-phase-timing.json'
        wrapper_phase_timing = $wrapperPhasePath
        stdout = Join-Path $output 'measurement.stdout.log'
        stderr = Join-Path $output 'measurement.stderr.log'
        child_report = Join-Path $output 'resource-gap-measurement-report.json'
        terminal_receipt = Join-Path $output 'owner-resource-terminal-receipt.json'
        one_use_marker = Join-Path $output 'one-use-consumption.json'
        cancel_marker = Join-Path $output 'owner-cancel.requested'
    }
    foreach ($entry in $expectedArtifactPaths.GetEnumerator()) {
        $artifactProperty = $package.artifact_paths.PSObject.Properties[$entry.Key]
        if ($null -eq $artifactProperty -or
            [string]$artifactProperty.Value -cne [IO.Path]::GetFullPath([string]$entry.Value)) {
            throw "Package 005 artifact path differs: $($entry.Key)"
        }
    }
    if ($package.persistent_one_use_marker_path_rule -cne
        'LOCALAPPDATA\OV1\R4B1C2-Package005-{sha256}.consumed.json') {
        throw 'Package 005 persistent one-use marker rule differs.'
    }
    if ($package.output_directory -cne [IO.Path]::GetFullPath($output) -or
        $package.source_path -cne [IO.Path]::GetFullPath($sourcePath) -or
        $package.existing_spool_path -cne [IO.Path]::GetFullPath($existingSpool) -or
        [long]$package.minimum_free_disk_before_start_bytes -ne ([long]$package.minimum_free_disk_during_run_bytes + [long]$package.fresh_spool_bytes_expected)) {
        throw 'Package paths or fresh-spool disk reserve differ from the fixed measurement contract.'
    }
    $branch = (Invoke-R4B1C2Git -Arguments @('branch', '--show-current'))[0].Trim()
    $head = (Invoke-R4B1C2Git -Arguments @('rev-parse', 'HEAD'))[0].Trim()
    $main = (Invoke-R4B1C2Git -Arguments @('rev-parse', 'main'))[0].Trim()
    if ($branch -cne $expectedBranch -or $head -cne $ExpectedHead.ToLowerInvariant() -or $main -cne $expectedMain) {
        throw "Repository identity mismatch: branch=$branch HEAD=$head main=$main"
    }
    Assert-R4B1C2RuntimeIdentity -ActualHead $head -ExpectedHead $ExpectedHead.ToLowerInvariant() `
        -ActualBranch $branch -ExpectedBranch $expectedBranch `
        -ActualSourceIdentity ([string]$package.source_identity) -ExpectedSourceIdentity '6ae97bf0d0f9284e545cf6b95f3da055eeafb95388a23ae9509f4dddb598a367'
    if (@(Invoke-R4B1C2Git -Arguments @('status', '--porcelain=v1', '--untracked-files=all')).Count -ne 0) {
        throw 'Package 005 prelaunch requires a clean worktree.'
    }
    $codeParent = (Invoke-R4B1C2Git -Arguments @('rev-parse', 'HEAD^'))[0].Trim()
    if ($codeParent -cne [string]$package.code_commit -or $codeParent -cne [string]$package.expected_package_parent) {
        throw 'Delivery HEAD does not have the pinned code commit as its direct parent.'
    }
    $changed = @(Invoke-R4B1C2Git -Arguments @('diff-tree', '--no-commit-id', '--name-only', '-r', 'HEAD') | Where-Object { $_ })
    Assert-R4B1C2ExactChangedPaths -Actual $changed -Allowed @($package.allowed_delivery_paths)
    $upstreamRef = [string]$package.upstream_ref
    $configuredUpstream = (Invoke-R4B1C2Git -Arguments @('rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}'))[0].Trim()
    if ($configuredUpstream -cne $upstreamRef) { throw 'Configured upstream differs from the package hygiene ref.' }
    $relation = (Invoke-R4B1C2Git -Arguments @('rev-list', '--left-right', '--count', "$upstreamRef...HEAD"))[0]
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
    Assert-R4B1C2OutputDirectoryAbsent -Path (Join-Path $output '.ov1-replay-spools')
    Assert-R4B1C2OneUseAvailable -OutputPath $output -MarkerPath $persistentOneUsePath `
        -ActualPackageSha256 $PackageSha256.ToLowerInvariant() -ExpectedPackageSha256 $PackageSha256.ToLowerInvariant()
    $os = Get-CimInstance Win32_OperatingSystem
    $availableRam = [long]$os.FreePhysicalMemory * 1024
    $driveLetter = [IO.Path]::GetPathRoot($output).Substring(0, 1)
    $freeDisk = [long](Get-PSDrive -Name $driveLetter -ErrorAction Stop).Free
    if ($availableRam -lt [long]$package.minimum_free_ram_bytes) { throw "Available RAM below guard: $availableRam" }
    if ($freeDisk -lt [long]$package.minimum_free_disk_before_start_bytes) { throw "Free disk below fresh-spool reserve: $freeDisk" }
    $script:minimumFreeRam = $availableRam
    $script:minimumFreeDisk = $freeDisk
    $busy = @(Get-R4B1C2CompetingHeavyProcesses -WrapperPid $PID)
    Assert-R4B1C2NoCompetingProcesses -Processes $busy
    $power = Get-R4B1C2PowerState
    if (-not $power.sleep_disabled) { throw 'AC/DC sleep is not already disabled; no global power change will be made.' }
    if ((Get-R4B1C2TrackedHash -Path $nativePath -Class 'MANIFEST_INVENTORY') -ne $package.code_sha256.'tools/market_data/r4b1c2_resource_gap_native.cs') {
        throw 'Native supervisor hash changed.'
    }
    Add-Type -Path $nativePath -ErrorAction Stop
    $python = (Resolve-Path -LiteralPath $venvPython -ErrorAction Stop).Path
    if ([IO.Path]::GetFullPath($python) -cne [IO.Path]::GetFullPath($venvPython) -or
        (Get-Item -LiteralPath $python).Length -le 0) {
        throw 'Virtual-environment measurement interpreter identity failed.'
    }

    if ($PrelaunchOnly) {
        $prelaunchPassed = $true
        $terminalReason = 'PRELAUNCH_VALIDATION_PASS_CHILD_NOT_STARTED'
        [pscustomobject][ordered]@{
            PRELAUNCH_VALIDATION = 'PASS'; CHILD_STARTED = 'NO'; stop_boundary = 'BEFORE_OUTPUT_DIRECTORY_CREATION_AND_NATIVE_CHILD_CREATION'
            task_id = $taskId; package_id = $packageId; package_sha256 = $PackageSha256.ToLowerInvariant()
            branch = $branch; head = $head; main = $main; code_commit = $codeParent; worktree_clean = $true
            allowlisted_delivery_paths = $true; cached_upstream_relation = $upstream; source_identity = $package.source_identity
            source_capture_manifest_sha256 = $captureManifest.manifest_sha256
            source_session_manifest_file_sha256 = $package.source_session_manifest_file_sha256
            existing_spool_manifest_sha256 = $package.existing_spool_manifest_sha256
            output_directory_absent = -not (Test-Path -LiteralPath $output)
            available_ram_bytes = $availableRam; minimum_free_ram_bytes = $package.minimum_free_ram_bytes
            free_disk_bytes = $freeDisk; minimum_free_disk_before_start_bytes = $package.minimum_free_disk_before_start_bytes
            conflicting_heavy_processes = $busy; sleep_state = $power; watchdog_seconds = 3459
            rss_cap_bytes = 603979776; cumulative_logical_read_io_cap_bytes = 68719476736
            measurement_authorization_present = 'NO'; package_launched = 'NO'; r4b2_launched = 'NO'
            wrapper_native_code_loaded = $true; python_environment = $python
            checked_at_utc = [DateTime]::UtcNow.ToString('o')
        } | ConvertTo-Json -Depth 12
        return
    }

    if ([string]::IsNullOrWhiteSpace($AuthorizationReceipt)) {
        $AuthorizationReceipt = Join-Path $env:LOCALAPPDATA 'OV1\R4B1C2-Package005-authorization.json'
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
        throw 'Owner authorization receipt does not exactly bind Package 005 one-use local scope.'
    }
    Assert-R4B1C2OneUseAvailable -OutputPath $output -MarkerPath $persistentOneUsePath `
        -ActualPackageSha256 $PackageSha256.ToLowerInvariant() -ExpectedPackageSha256 $PackageSha256.ToLowerInvariant()
    $persistentMarkerParent = Split-Path -Parent $persistentOneUsePath
    [void][IO.Directory]::CreateDirectory($persistentMarkerParent)
    $consumption = [ordered]@{
        package_id = $packageId; package_sha256 = $PackageSha256.ToLowerInvariant(); delivery_head = $head
        authorization_receipt_sha256 = $authorizationSha; authorization_receipt_id = $authorization.receipt_id
        attempt_consumed = $true; child_creation_authorized = $true; measurement_child_started = $false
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
    $oneUsePath = Join-Path $output 'one-use-consumption.json'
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
        '-m', 'tools.market_data.profile_r4b1c2_resource_gap', '--package', $packagePath,
        '--package-sha256', $PackageSha256.ToLowerInvariant(), '--output', $output,
        '--expected-head', $ExpectedHead.ToLowerInvariant(), '--wrapper-pid', [string]$PID,
        '--wrapper-creation-filetime', [string]$wrapperCreation
    )
    $argumentLine = ($arguments | ForEach-Object { ConvertTo-R4B1C2NativeArgument -Value ([string]$_) }) -join ' '
    $env:PYTHONPATH = "$Repository;$Repository\src"
    $phaseStart = [Diagnostics.Stopwatch]::GetTimestamp()
    $script:supervisor = [Ov1R4B1C2Native]::Start($python, $argumentLine, $Repository,
        (Join-Path $output 'measurement.stdout.log'), (Join-Path $output 'measurement.stderr.log'), [uint32]$PID)
    $script:childStarted = $true
    $script:measurementResult = 'RUNNING'
    $script:terminalReason = 'CHILD_RUNNING'
    $watchdog = [int]$package.measurement_administrative_stop_seconds
    if ($watchdog -ne 3459) { throw 'Administrative stop differs from the pinned 3,459 seconds.' }
    $lastHeartbeat = [long]0
    $lastSystemCheck = [Diagnostics.Stopwatch]::GetTimestamp()
    $childProgress = $null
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
        if ($cancelState.Value -or (Test-Path -LiteralPath (Join-Path $output 'owner-cancel.requested'))) {
            if ($cancelAt -eq 0) {
                $cancelAt = [Diagnostics.Stopwatch]::GetTimestamp()
                $terminalReason = 'OWNER_CANCEL_REQUESTED'
                $measurementResult = 'CANCELLED'
                $cancelPath = Join-Path $output 'owner-cancel.requested'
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
            $os = Get-CimInstance Win32_OperatingSystem
            $availableRam = [long]$os.FreePhysicalMemory * 1024
            $freeDisk = [long](Get-PSDrive -Name $driveLetter).Free
            $script:minimumFreeRam = [Math]::Min($script:minimumFreeRam, $availableRam)
            $script:minimumFreeDisk = [Math]::Min($script:minimumFreeDisk, $freeDisk)
            if ($availableRam -lt [long]$package.minimum_free_ram_bytes -or
                $freeDisk -lt [long]$package.minimum_free_disk_during_run_bytes) {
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
        Write-R4B1C2ResourceSample -Snapshot $snapshot -OwnerSample $ownerSample -AvailableRam $availableRam -FreeDisk $freeDisk
        if (([Diagnostics.Stopwatch]::GetTimestamp() - $lastHeartbeat) / [Diagnostics.Stopwatch]::Frequency -ge 5) {
            $progressPath = Join-Path $output 'resource-gap-progress.json'
            if (Test-Path -LiteralPath $progressPath -PathType Leaf) {
                $childProgress = Get-R4B1C2TrackedJson -Path $progressPath -Class 'PROGRESS'
                $script:currentPhase = [string]$childProgress.phase
                $wrapperReadBytes = [long](Get-R4B1C2IoSnapshot).read_bytes
                if ([long]$childProgress.logical_io_read_bytes + $wrapperReadBytes -gt
                    [long]$package.cumulative_logical_read_io_cap_bytes) {
                    $terminalReason = 'CUMULATIVE_LOGICAL_READ_IO_CAP_BREACH'
                    $measurementResult = 'RESOURCE_BREACH'
                    $supervisor.Terminate(125)
                }
            }
            $ownedProcessIds = @($snapshot.processes | ForEach-Object { [int]$_.pid })
            $competing = @(Get-R4B1C2CompetingHeavyProcesses -WrapperPid $PID -OwnedProcessIds $ownedProcessIds)
            if ($competing.Count -gt 0) {
                $terminalReason = 'COMPETING_HEAVY_PROCESS_APPEARED'; $measurementResult = 'RESOURCE_BREACH'
                $supervisor.Terminate(125)
            }
            Write-R4B1C2Heartbeat -Snapshot $snapshot -OwnerSample $ownerSample -AvailableRam $availableRam -FreeDisk $freeDisk -ChildProgress $childProgress
            $lastHeartbeat = [Diagnostics.Stopwatch]::GetTimestamp()
        }
        if ($snapshot.job_active_processes -eq 0 -and $supervisor.IsComplete) { break }
        if ($supervisor.IsComplete -and $snapshot.job_active_processes -gt 0) {
            $terminalReason = 'UNEXPECTED_DESCENDANT_OUTLIVED_MEASUREMENT_CHILD'; $measurementResult = 'FAIL'
            $supervisor.Terminate(126)
        }
        [Threading.Thread]::Sleep(250)
    }
    $script:finalSnapshot = $supervisor.Snapshot('CHILD_TERMINAL')
    $script:finalOwnerSample = [Ov1R4B1C2Native+Supervisor]::OwnerSample([uint32]$PID)
    $rootRecord = $script:finalSnapshot.processes | Where-Object { $_.pid -eq $supervisor.RootPid } | Select-Object -First 1
    if ($null -ne $rootRecord -and $null -ne $rootRecord.exit_code) {
        $script:measurementExitCode = [int]$rootRecord.exit_code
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
                $rootRecord = $finalSnapshot.processes | Where-Object { $_.pid -eq $supervisor.RootPid } | Select-Object -First 1
                if ($null -ne $rootRecord -and $null -ne $rootRecord.exit_code) { $measurementExitCode = [int]$rootRecord.exit_code }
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
            $progressPath = Join-Path $output 'resource-gap-progress.json'
            $reportPath = Join-Path $output 'resource-gap-measurement-report.json'
            $ioPath = Join-Path $output 'resource-gap-io-ledger.json'
            $phasePath = Join-Path $output 'resource-gap-phase-timing.json'
            $stdoutPath = Join-Path $output 'measurement.stdout.log'
            $stderrPath = Join-Path $output 'measurement.stderr.log'
            $terminalPath = Join-Path $output 'owner-resource-terminal-receipt.json'
            $childProgress = if (Test-Path -LiteralPath $progressPath) { Get-R4B1C2TrackedJson -Path $progressPath -Class 'PROGRESS' } else { $null }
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
            $samplePath = Join-Path $output 'process-tree-resource-samples.jsonl'
            $ownerHeartbeatPath = Join-Path $output 'owner-wrapper-heartbeat.json'
            $osPeak = [ordered]@{
                schema = 'ov1.r4b1c2.os-lifetime-process-tree-peak.v1'
                package_id = $packageId; wrapper_pid = $PID; wrapper_creation_filetime = $wrapperCreation
                wrapper_parent_pid = $wrapperParentPid; wrapper_parent_creation_filetime = $wrapperParentCreation
                wrapper_start_utc = if ($null -ne $finalOwnerSample) { $finalOwnerSample.creation_utc } else { $null }
                wrapper_end_utc = [DateTime]::UtcNow.ToString('o')
                wrapper_current_working_set_bytes = if ($null -ne $finalOwnerSample) { $finalOwnerSample.current_working_set_bytes } else { $null }
                wrapper_peak_working_set_bytes = if ($null -ne $finalOwnerSample) { $finalOwnerSample.os_lifetime_peak_working_set_bytes } else { $null }
                child_processes = if ($null -ne $finalSnapshot) { $finalSnapshot.processes } else { @() }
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
            $outputManifestPath = Join-Path $output 'resource-gap-output-manifest.json'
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
                attempt_consumed = $true; child_started = $childStarted; wrapper_pid = $PID
                wrapper_parent_pid = $wrapperParentPid; wrapper_parent_creation_filetime = $wrapperParentCreation
                persistent_one_use_marker_path = $persistentOneUsePath
                persistent_one_use_marker_sha256 = $consumption.persistent_marker_sha256
                wrapper_creation_filetime = $wrapperCreation; wrapper_process_lifetime_peak_working_set_bytes = if ($null -ne $finalOwnerSample) { $finalOwnerSample.os_lifetime_peak_working_set_bytes } else { $null }
                child_pid = if ($null -ne $supervisor) { $supervisor.RootPid } else { $null }
                child_creation_filetime = if ($null -ne $rootChild) { $rootChild.creation_filetime } else { $null }
                child_exit_code = $measurementExitCode; child_processes = if ($null -ne $finalSnapshot) { $finalSnapshot.processes } else { @() }
                child_success_contract = @{}
                os_lifetime_peak_process_tree_rss_bytes = $peakOsLifetimeTreeBytes
                os_lifetime_peak_semantics = 'Owner wrapper lifetime PeakWorkingSetSize plus the sum of each Job Object member lifetime PeakWorkingSetSize; conservative envelope, not claimed as simultaneous aggregate.'
                sampled_peak_process_tree_rss_bytes = $peakSampledTreeBytes; rss_cap_bytes = 603979776
                minimum_available_ram_bytes = if ($minimumFreeRam -eq [long]::MaxValue) { $null } else { $minimumFreeRam }
                minimum_free_disk_bytes = if ($minimumFreeDisk -eq [long]::MaxValue) { $null } else { $minimumFreeDisk }
                process_job_total = if ($null -ne $finalSnapshot) { $finalSnapshot.job_total_processes } else { 0 }
                process_job_terminated = if ($null -ne $finalSnapshot) { $finalSnapshot.job_terminated_processes } else { 0 }
                sampled_resource_rows = $sampleCount; resource_sample_path = $samplePath
                child_report_path = $reportPath; child_progress_path = $progressPath; phase_timing_path = $phasePath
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
            $childContract = if ($null -ne $childReport -and $null -ne $rootChild) {
                Test-R4B1C2ChildSuccessContract -Report $childReport -IoLedger $completeIo -Package $package -ExpectedHead $head `
                    -WrapperPid $PID -WrapperCreationFiletime $wrapperCreation `
                    -ChildPid ([int]$supervisor.RootPid) -ChildCreationFiletime ([long]$rootChild.creation_filetime)
            } else { [pscustomobject]@{ pass = $false; checks = [ordered]@{ report_and_process_identity_present = $false } } }
            $wrapperCorePass = ($measurementExitCode -eq 0 -and $null -ne $childReport -and $childReport.result -eq 'MEASUREMENT_COMPLETE' -and
                $null -ne $finalSnapshot -and $finalSnapshot.complete -eq $true -and $finalSnapshot.job_active_processes -eq 0 -and
                $finalSnapshot.processes.Count -eq $finalSnapshot.job_total_processes -and
                @($finalSnapshot.processes | Where-Object { $_.metrics_complete -ne $true }).Count -eq 0 -and
                $peakSampledTreeBytes -lt [long]$package.rss_cap_bytes -and $peakOsLifetimeTreeBytes -lt [long]$package.rss_cap_bytes -and
                $minimumFreeRam -ge [long]$package.minimum_free_ram_bytes -and
                $minimumFreeDisk -ge [long]$package.minimum_free_disk_during_run_bytes -and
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
            $childContract = if ($null -ne $childReport -and $null -ne $rootChild) {
                Test-R4B1C2ChildSuccessContract -Report $childReport -IoLedger $completeIo -Package $package -ExpectedHead $head `
                    -WrapperPid $PID -WrapperCreationFiletime $wrapperCreation `
                    -ChildPid ([int]$supervisor.RootPid) -ChildCreationFiletime ([long]$rootChild.creation_filetime)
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
                [void](Write-R4B1C2AtomicJson -Path (Join-Path $output 'resource-gap-wrapper-failure.json') -Value $failure -Class 'REPORT')
            } catch { }
        }
    }
    [Console]::remove_CancelKeyPress($cancelHandler)
    if ($pythonPathWasSet) { $env:PYTHONPATH = $oldPythonPath } else { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
}

if (-not $prelaunchPassed -and $PrelaunchOnly) {
    [pscustomobject]@{ PRELAUNCH_VALIDATION = 'FAIL'; CHILD_STARTED = 'NO'; terminal_reason = $terminalReason; error = $wrapperExceptionText } | ConvertTo-Json -Depth 5
    exit 2
}
if ($childStarted) {
    if ($measurementResult -ne 'PASS') { exit 2 }
    exit 0
}
if ($consumptionComplete -and -not $childStarted) {
    exit 2
}
