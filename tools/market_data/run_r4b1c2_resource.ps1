param(
    [string]$Repository = 'F:\quant\OV1_Adaptive_Volatility_Quant_Engine',
    [Parameter(Mandatory = $true)][string]$ExpectedHead,
    [Parameter(Mandatory = $true)][string]$PackageSha256,
    [switch]$PrelaunchOnly
)

$ErrorActionPreference = 'Stop'
$taskId = 'OV1-001-R4B1C2_COMBINED_FULL_CUTOFF_RESOURCE_ENVELOPE'
$expectedBranch = 'task/ov1-001-historical-live-readonly-feasibility'
$expectedMain = '9daab97bfa9952436a649cceec78319cba2cb8bb'
$packageRelative = 'evidence\OV1-001\R4B1C2_RESOURCE_PACKAGE_004_PREP\owner-run-package.json'
$packagePath = Join-Path $Repository $packageRelative
$planPath = Join-Path $Repository 'evidence\OV1-001\R4B1C_RESOURCE_CONTRACT\r4b2-resource-plan-v1.json'
$sourcePath = Join-Path $Repository 'evidence\OV1-001\public_four_hour_rerun\20260930T120436Z-adc7adb1b7'
$spoolPath = Join-Path $Repository 'evidence\OV1-001\public_four_hour_rerun\.ov1-replay-spools\spool-b4fe5c1135284d7d94a708c587c1a044'
$r4ReceiptPath = Join-Path $Repository 'evidence\OV1-001\R4_NONPROMOTABLE_DIAGNOSTIC\OV1-001_R4_EVIDENCE_RECEIPT.json'
$qualifierPath = Join-Path $Repository 'tools\market_data\profile_r4b1c2_resource.py'
$planValidatorPath = Join-Path $Repository 'tools\market_data\r4_resource_plan.py'
$processTreePath = Join-Path $Repository 'tools\market_data\r4_process_tree.ps1'
$wrapperHelpersPath = Join-Path $Repository 'tools\market_data\r4b1c2_resource_wrapper_helpers.ps1'
$venvPython = Join-Path $Repository '.venv\Scripts\python.exe'
$output = Join-Path $Repository 'evidence\OV1-001\owner_pilot_runs\R4B1C2-FULL-CUTOFF-RESOURCE-004'
$samplePath = Join-Path $output 'process-tree-resource-samples.jsonl'
$heartbeatPath = Join-Path $output 'owner-wrapper-heartbeat.json'
$progressPath = Join-Path $output 'full-cutoff-progress.json'
$childReceiptPath = Join-Path $output 'full-cutoff-resource-measurement.json'
$childFailurePath = Join-Path $output 'full-cutoff-failure-receipt.json'
$terminalPath = Join-Path $output 'owner-resource-terminal-receipt.json'
$stdoutPath = Join-Path $output 'measurement.stdout.log'
$stderrPath = Join-Path $output 'measurement.stderr.log'
$hardRssBytes = [long]603979776
$ioCapBytes = [long]68719476736
$minimumRamBytes = [long]1140850688
$sampleIntervalMs = 250
$process = $null
$sampleWriter = $null
$oldPythonPath = $null
$pythonPathWasSet = $false
$pythonPath = $null
$childStart = $null
$terminalReason = 'PRECHECK'
$watchdogSeconds = 3459
$watchdogStart = [long]0
$peakRss = [long]0
$minimumRam = [long]::MaxValue
$minimumDisk = [long]::MaxValue
$lastTreeCpuSeconds = 0.0
$sampleCount = 0
$phasePeaks = @{}
$upstreamRelation = $null
$cancelRequested = [hashtable]::Synchronized(@{ Value = $false })
$cancelHandler = [System.ConsoleCancelEventHandler]{
    param($sender, $eventArgs)
    $eventArgs.Cancel = $true
    $cancelRequested.Value = $true
}

function Get-MonotonicNanoseconds {
    $ticks = [long][System.Diagnostics.Stopwatch]::GetTimestamp()
    $frequency = [long][System.Diagnostics.Stopwatch]::Frequency
    return [long][Math]::Floor((([double]$ticks / [double]$frequency) * 1000000000.0))
}

function Get-TreeIds {
    param([int[]]$Roots)
    $items = @(Get-CimInstance Win32_Process)
    $ids = [Collections.Generic.HashSet[int]]::new()
    foreach ($rootId in $Roots) { if ($rootId -gt 0) { [void]$ids.Add($rootId) } }
    $grew = $true
    while ($grew) {
        $grew = $false
        foreach ($item in $items) {
            if ($ids.Contains([int]$item.ParentProcessId) -and $ids.Add([int]$item.ProcessId)) {
                $grew = $true
            }
        }
    }
    return ,@($ids)
}

function Get-FileHashObservation {
    param([Parameter(Mandatory = $true)][string]$Path)
    $observation = @{ sha256 = $null; error = $null }
    try {
        if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
            throw 'file is missing'
        }
        $observation.sha256 = (Get-FileHash -LiteralPath $Path -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant()
    }
    catch {
        $observation.error = $_.Exception.Message
    }
    return $observation
}

function Write-TerminalReceipt {
    param(
        [string]$Result,
        [object]$Progress,
        [Nullable[int]]$ExitCode,
        [Parameter(Mandatory = $true)][bool]$WrapperExceptionOccurred,
        [Parameter(Mandatory = $true)][AllowNull()][object]$WrapperExceptionText,
        [Parameter(Mandatory = $true)][ref]$SampleWriterRef
    )
    $wrapperExceptionState = New-R4B1C2WrapperExceptionState `
        -Occurred $WrapperExceptionOccurred `
        -Text $WrapperExceptionText
    $child = $null
    $childHash = $null
    $childHashError = $null
    $sampleHash = $null
    $sampleHashError = $null
    $stdoutObservation = Get-FileHashObservation -Path $stdoutPath
    $stderrObservation = Get-FileHashObservation -Path $stderrPath
    $packageHashObservation = Get-FileHashObservation -Path $packagePath
    try { $sampleHash = Get-R4B1C2SampleSha256 -Path $samplePath -Writer $SampleWriterRef }
    catch { $sampleHashError = $_.Exception.Message }
    $observedChildPath = if (Test-Path -LiteralPath $childReceiptPath -PathType Leaf) { $childReceiptPath } elseif (Test-Path -LiteralPath $childFailurePath -PathType Leaf) { $childFailurePath } else { $null }
    if ($null -ne $observedChildPath) {
        $childObservation = Get-FileHashObservation -Path $observedChildPath
        $childHash = $childObservation.sha256
        $childHashError = $childObservation.error
        try { $child = Get-Content -Raw -LiteralPath $observedChildPath | ConvertFrom-Json }
        catch { $child = $null }
    }
    $sourceHashesMatch = $false
    if ($null -ne $child -and $null -ne $child.source_hashes_before -and $null -ne $child.source_hashes_after) {
        $beforeHashes = $child.source_hashes_before | ConvertTo-Json -Compress -Depth 12
        $afterHashes = $child.source_hashes_after | ConvertTo-Json -Compress -Depth 12
        $sourceHashesMatch = $beforeHashes -ceq $afterHashes
    }
    $proof = if ($null -ne $child) { $child.traversal_a_proof } else { $null }
    $childProcessMatches = $false
    if ($null -ne $process -and $null -ne $child -and $null -ne $child.child_process -and
        $null -ne $child.child_process.pid -and -not [string]::IsNullOrWhiteSpace([string]$child.child_process.executable)) {
        $childProcessMatches = [int]$child.child_process.pid -eq [int]$process.Id -and
            [IO.Path]::GetFullPath([string]$child.child_process.executable) -eq
                [IO.Path]::GetFullPath([string]$pythonPath)
    }
    $ioBytes = [long]::MaxValue
    if ($null -ne $child -and $null -ne $child.authenticated_io -and
        $null -ne $child.authenticated_io.io_ledger -and
        $null -ne $child.authenticated_io.io_ledger.cumulative_bytes) {
        $ioBytes = [long]$child.authenticated_io.io_ledger.cumulative_bytes
    }
    $successChecks = [ordered]@{
        child_exit_zero = ($null -ne $ExitCode -and [int]$ExitCode -eq 0)
        child_measurement_complete = ($null -ne $child -and $child.result -eq 'MEASUREMENT_COMPLETE')
        child_process_identity = $childProcessMatches
        exact_cutoff_and_eof = ($null -ne $proof -and $proof.eof_observed -eq $true -and
            [long]$proof.raw_steps -eq [long]$package.target_cutoff -and
            [long]$proof.normalized_emissions -eq [long]$package.expected_normalized_extent)
        source_identity_and_pre_post_hashes = ($null -ne $child -and
            $child.source_identity -eq $package.source_identity -and $sourceHashesMatch)
        spool_identity = ($null -ne $child -and
            $child.spool_manifest_sha256_before_and_after -eq $package.spool_manifest_sha256)
        child_repository_identity = ($null -ne $child -and
            $child.repository.head -eq $ExpectedHead.ToLowerInvariant() -and
            $child.repository.branch -eq $expectedBranch)
        package_identity = ($package.package_id -eq 'OV1-001-R4B1C2-FULL-CUTOFF-RESOURCE-004' -and
            $PackageSha256 -match '^[0-9a-f]{64}$' -and
            $packageHashObservation.sha256 -eq $PackageSha256.ToLowerInvariant() -and
            $null -eq $packageHashObservation.error -and
            $ExpectedHead -match '^[0-9a-f]{40}$')
        child_receipt_hashable = ($null -ne $childHash -and $childHash -match '^[0-9a-f]{64}$' -and
            $null -eq $childHashError)
        sample_closed_readable_and_hashable = ($sampleCount -gt 0 -and
            $null -ne $sampleHash -and $null -eq $sampleHashError)
        child_logs_hashable = ($null -ne $stdoutObservation.sha256 -and $null -ne $stderrObservation.sha256)
        resource_guards_passed = ($peakRss -lt $hardRssBytes -and
            $minimumRam -ge $minimumRamBytes -and
            $minimumDisk -ge [long]$package.minimum_free_disk_during_run_bytes -and
            $ioBytes -le $ioCapBytes -and $terminalReason -eq 'MEASUREMENT_COMPLETE')
        wrapper_exception_absent = $wrapperExceptionState.absent_check
    }
    if ($Result -eq 'PASS' -and -not (Test-R4B1C2SuccessChecks -Checks $successChecks)) {
        $Result = 'INCOMPLETE'
        $script:terminalReason = 'SUCCESS_CONTRACT_UNMET'
    }
    $receipt = [ordered]@{
        task_id = $taskId
        package_id = 'OV1-001-R4B1C2-FULL-CUTOFF-RESOURCE-004'
        result = $Result
        terminal_reason = $terminalReason
        wrapper_pid = $PID
        child_pid = if ($null -ne $process) { $process.Id } else { $null }
        child_executable_path = $pythonPath
        child_creation_time_utc = $childStart
        child_exit_code = $ExitCode
        child_stdout_sha256 = $stdoutObservation.sha256
        child_stdout_hash_error = $stdoutObservation.error
        child_stderr_sha256 = $stderrObservation.sha256
        child_stderr_hash_error = $stderrObservation.error
        wrapper_exception_state = $wrapperExceptionState.state
        wrapper_exception_occurred = $wrapperExceptionState.occurred
        wrapper_exception = $wrapperExceptionState.text
        last_sampled_process_tree_cpu_seconds = $lastTreeCpuSeconds
        wrapper_process_cpu_seconds = if ($null -ne (Get-Process -Id $PID -ErrorAction SilentlyContinue)) { (Get-Process -Id $PID).TotalProcessorTime.TotalSeconds } else { $null }
        child_result = if ($null -ne $child) { $child.result } else { $null }
        child_report_path = $observedChildPath
        child_receipt_sha256 = $childHash
        child_receipt_hash_error = $childHashError
        child_source_identity = if ($null -ne $child) { $child.source_identity } else { $null }
        child_source_pre_post_hashes_match = $sourceHashesMatch
        child_spool_manifest_sha256 = if ($null -ne $child) { $child.spool_manifest_sha256_before_and_after } else { $null }
        child_raw_steps = if ($null -ne $proof) { $proof.raw_steps } else { $null }
        child_normalized_emissions = if ($null -ne $proof) { $proof.normalized_emissions } else { $null }
        child_eof_observed = if ($null -ne $proof) { $proof.eof_observed } else { $false }
        child_cumulative_logical_io_bytes = if ($ioBytes -eq [long]::MaxValue) { $null } else { $ioBytes }
        sample_hash_error = $sampleHashError
        stdout_path = $stdoutPath
        stderr_path = $stderrPath
        terminal_receipt_path = $terminalPath
        package_sha256 = $PackageSha256.ToLowerInvariant()
        cached_upstream_relation = $upstreamRelation
        package_hash_error = $packageHashObservation.error
        expected_head = $ExpectedHead.ToLowerInvariant()
        elapsed_seconds = if ($watchdogStart -gt 0) { ((Get-MonotonicNanoseconds) - $watchdogStart) / 1000000000.0 } else { 0 }
        watchdog_seconds = $watchdogSeconds
        resource_extrema = @{
            peak_process_tree_rss_bytes = $peakRss
            rss_cap_bytes = $hardRssBytes
            minimum_available_ram_bytes = if ($minimumRam -eq [long]::MaxValue) { $null } else { $minimumRam }
            minimum_free_disk_bytes = if ($minimumDisk -eq [long]::MaxValue) { $null } else { $minimumDisk }
            sample_interval_milliseconds = $sampleIntervalMs
            sample_count = $sampleCount
            phase_peak_rss_bytes = $phasePeaks
            sample_path = $samplePath
            sample_sha256 = $sampleHash
        }
        success_contract = $successChecks
        final_progress = if ($null -ne $Progress) { $Progress } else { $null }
        safety = @{
            network = $false
            private_api_or_credentials = $false
            account_or_order_activity = $false
            promotion = $false
            automatic_restart = $false
            automatic_second_attempt = $false
        }
    }
    $receipt | ConvertTo-Json -Depth 25 | Set-Content -LiteralPath $terminalPath -Encoding utf8
    return $receipt
}

[Console]::add_CancelKeyPress($cancelHandler)
try {
    . $processTreePath
    . $wrapperHelpersPath
    $Repository = (Resolve-Path -LiteralPath $Repository).Path
    if ((Get-Location).Path -ne $Repository) { Set-Location -LiteralPath $Repository }
    if ((Get-Location).Path -ne $Repository) { throw 'Working directory does not match repository root.' }
    if ($ExpectedHead -notmatch '^[0-9a-f]{40}$' -or $PackageSha256 -notmatch '^[0-9a-f]{64}$') {
        throw 'Expected HEAD or package SHA-256 is malformed.'
    }
    $branch = (git branch --show-current).Trim()
    $head = (git rev-parse HEAD).Trim()
    $main = (git rev-parse main).Trim()
    if ($branch -ne $expectedBranch -or $head -ne $ExpectedHead.ToLowerInvariant() -or $main -ne $expectedMain) {
        throw "Repository identity mismatch: branch=$branch HEAD=$head main=$main"
    }
    if (@(git status --porcelain=v1 --untracked-files=all).Count -gt 0) {
        throw 'Owner measurement requires a clean committed worktree.'
    }
    $package = Get-Content -Raw -LiteralPath $packagePath | ConvertFrom-Json
    if ((Get-FileHash -LiteralPath $packagePath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $PackageSha256.ToLowerInvariant()) {
        throw 'Owner run package hash differs from the exact command pin.'
    }
    $planDocument = Get-Content -Raw -LiteralPath $planPath | ConvertFrom-Json
    $expectedFreeDisk = [long]$planDocument.resource_guards.estimated_spool_bytes + [long]$planDocument.resource_guards.startup_free_disk_reserve_bytes
    $expectedOutputDirectory = [IO.Path]::GetFullPath($output)
    $expectedPackageParent = (git rev-parse HEAD^).Trim()
    if ($package.package_id -ne 'OV1-001-R4B1C2-FULL-CUTOFF-RESOURCE-004' -or
        $package.output_directory -ne $expectedOutputDirectory -or
        $package.expected_code_head -ne $expectedPackageParent -or
        $package.expected_package_parent -ne $expectedPackageParent -or
        $package.wrapper_sha256 -ne $package.code_sha256.PSObject.Properties['tools/market_data/run_r4b1c2_resource.ps1'].Value -or
        $package.helper_sha256 -ne $package.code_sha256.PSObject.Properties['tools/market_data/r4b1c2_resource_wrapper_helpers.ps1'].Value -or
        $package.measurement_script_sha256 -ne $package.code_sha256.PSObject.Properties['tools/market_data/profile_r4b1c2_resource.py'].Value -or
        [int]$package.measurement_watchdog_seconds -ne $watchdogSeconds -or
        [int]$package.target_cutoff -ne 671670 -or
        [int]$package.expected_normalized_extent -ne 751085 -or
        $package.plan_executable -ne $false -or
        $null -ne $package.plan_t_limit_seconds -or
        [long]$package.rss_cap_bytes -ne 603979776 -or
        [long]$package.io_cap_bytes -ne 68719476736 -or
        [int]$package.max_heavy_concurrency -ne 1 -or
        [long]$package.minimum_free_ram_bytes -ne [long]$planDocument.resource_guards.minimum_free_ram_bytes -or
        [long]$package.free_disk_required_bytes -ne $expectedFreeDisk -or
        [long]$package.minimum_free_disk_during_run_bytes -ne [long]$planDocument.resource_guards.startup_free_disk_reserve_bytes -or
        $package.measurement_mode -ne 'TRAVERSAL_A_FULL_CUTOFF_EOF_WITH_DIAGNOSTICS' -or
        $package.source_identity -ne '6ae97bf0d0f9284e545cf6b95f3da055eeafb95388a23ae9509f4dddb598a367' -or
        $package.source_session_id -ne '20260930T120436Z-adc7adb1b7' -or
        $package.source_path -ne $sourcePath -or
        $package.spool_path -ne $spoolPath -or
        $package.traversal_b_enabled -ne $false -or
        $package.network_enabled -ne $false -or
        $package.private_api_enabled -ne $false -or
        $package.orders_enabled -ne $false -or
        $package.promotion_enabled -ne $false -or
        $package.source_capture_manifest_file_sha256 -notmatch '^[0-9a-f]{64}$' -or
        $package.source_session_manifest_file_sha256 -notmatch '^[0-9a-f]{64}$' -or
        $package.upstream_ref -ne 'origin/task/ov1-001-historical-live-readonly-feasibility' -or
        $package.upstream_relation_policy -ne 'CACHED_BEHIND_ZERO_AHEAD_INFORMATIONAL' -or
        $package.owner_resource_measurement_authorization_present -ne $true -or
        $package.owner_capture_authorization_present -ne $false -or
        $package.automatic_luna_launch -ne $true -or
        $package.credentials_enabled -ne $false -or
        $package.account_access_enabled -ne $false -or
        $package.transfers_enabled -ne $false -or
        $package.paper_shadow_live_enabled -ne $false -or
        $package.automatic_restart -ne $false -or
        $package.automatic_second_attempt -ne $false -or
        $package.automatic_r4b2_launch -ne $false) {
        throw 'Run package ID, cutoff, watchdog, or code-parent binding is invalid.'
    }
    $changed = @(git diff-tree --no-commit-id --name-only -r HEAD | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    $allowed = @($package.allowed_delivery_paths | ForEach-Object { [string]$_ } | Sort-Object -Unique)
    Assert-R4B1C2DeliveryPaths -ChangedPaths $changed -AllowedPaths $allowed
    $upstreamRef = (git rev-parse --abbrev-ref --symbolic-full-name '@{u}').Trim()
    if ($upstreamRef -ne [string]$package.upstream_ref) {
        throw "Configured upstream differs from package hygiene ref: $upstreamRef"
    }
    $relationText = (git rev-list --left-right --count "$upstreamRef...HEAD").Trim()
    $upstreamRelation = Assert-R4B1C2CachedUpstreamHygiene -Relation $relationText -Policy $package.upstream_relation_policy

    foreach ($entry in $package.code_sha256.PSObject.Properties) {
        $path = Join-Path $Repository $entry.Name.Replace('/', '\')
        if (-not (Test-Path -LiteralPath $path -PathType Leaf) -or
            (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() -ne ([string]$entry.Value).ToLowerInvariant()) {
            throw "Pinned measurement file identity changed: $($entry.Name)"
        }
    }
    $planValidation = & $venvPython $planValidatorPath --validate $planPath 2>&1
    if ($LASTEXITCODE -ne 0) { throw "Pinned resource plan validation failed: $($planValidation -join ' ')" }
    $planResult = ($planValidation | Select-Object -Last 1) | ConvertFrom-Json
    if ($planResult.plan_sha256 -ne $package.plan_sha256 -or
        $planResult.executable -ne $false -or $null -ne $planResult.t_limit_seconds) {
        throw 'Plan identity differs or it unexpectedly became executable.'
    }
    if ((Get-FileHash -LiteralPath $planPath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $package.plan_file_sha256) {
        throw 'Pinned resource-plan file hash changed.'
    }
    if ((Get-FileHash -LiteralPath $r4ReceiptPath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $package.r4_receipt_sha256) {
        throw 'Pinned R4 source receipt hash changed.'
    }
    if (-not (Test-Path -LiteralPath $sourcePath -PathType Container) -or -not (Test-Path -LiteralPath $spoolPath -PathType Container)) {
        throw 'Pinned source or authenticated spool directory is missing.'
    }
    if ((Get-FileHash -LiteralPath (Join-Path $spoolPath 'spool-manifest.json') -Algorithm SHA256).Hash.ToLowerInvariant() -ne $package.spool_manifest_sha256) {
        throw 'Pinned spool manifest hash changed.'
    }
    $captureManifestPath = Join-Path $sourcePath 'capture-manifest.json'
    $sessionManifestPath = Join-Path $sourcePath 'session-manifest.json'
    if ((Get-FileHash -LiteralPath $captureManifestPath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $package.source_capture_manifest_file_sha256 -or
        (Get-FileHash -LiteralPath $sessionManifestPath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $package.source_session_manifest_file_sha256) {
        throw 'Pinned source manifest identity changed.'
    }
    $captureManifest = Get-Content -Raw -LiteralPath $captureManifestPath | ConvertFrom-Json
    $sessionManifest = Get-Content -Raw -LiteralPath $sessionManifestPath | ConvertFrom-Json
    $spoolManifest = Get-Content -Raw -LiteralPath (Join-Path $spoolPath 'spool-manifest.json') | ConvertFrom-Json
    if ($spoolManifest.source_identity -ne $package.source_identity -or
        $spoolManifest.capture_manifest_sha256 -ne $captureManifest.manifest_sha256 -or
        $spoolManifest.session_manifest_sha256 -ne $package.source_session_manifest_file_sha256 -or
        $captureManifest.capture_session_id -ne $package.source_session_id -or
        $captureManifest.sealed -ne $true -or
        [int]$captureManifest.record_count -ne [int]$package.target_cutoff -or
        $sessionManifest.capture_session_id -ne $package.source_session_id -or
        [int]$sessionManifest.normalized_record_count -ne [int]$package.expected_normalized_extent -or
        $sessionManifest.normalized_artifact_sha256 -ne $spoolManifest.normalized_sha256 -or
        [int]$spoolManifest.raw_record_count -ne [int]$package.target_cutoff -or
        [int]$spoolManifest.normalized_record_count -ne [int]$package.expected_normalized_extent) {
        throw 'Source and authenticated spool identity/cutoff bindings differ from the package.'
    }
    $os = Get-CimInstance Win32_OperatingSystem
    $availableRam = [long]$os.FreePhysicalMemory * 1024
    $freeDisk = [long](Get-PSDrive -Name F).Free
    $minimumDiskBytes = [long]$package.free_disk_required_bytes
    $minimumRamBytes = [long]$package.minimum_free_ram_bytes
    $hardRssBytes = [long]$package.rss_cap_bytes
    $ioCapBytes = [long]$package.io_cap_bytes
    $sampleIntervalMs = [int]$package.external_sample_interval_milliseconds
    $watchdogSeconds = [int]$package.measurement_watchdog_seconds
    if ($availableRam -lt $minimumRamBytes) { throw "Available RAM below guard: $availableRam" }
    if ($freeDisk -lt $minimumDiskBytes) { throw "Free disk below guard: $freeDisk" }
    $busy = @(Get-CimInstance Win32_Process | Where-Object {
        $_.ProcessId -ne $PID -and
        $_.Name -match '^(python|pythonw|pytest|powershell|pwsh|Rscript)(\.exe)?$' -and
        $_.CommandLine -match '(pytest|profile_r4|qualify_r4_replay|ov1_001_pilot|R4B2|R4B1C2)'
    })
    if ($busy.Count -gt 0) { throw "Competing heavy task: $($busy | Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress)" }
    Assert-R4B1C2OutputDirectoryAbsent -Path $output

    $pythonInfoRaw = & $venvPython -c "import json,sys; print(json.dumps({'base':sys._base_executable,'sites':[p for p in sys.path if p.endswith('site-packages')]}))"
    if ($LASTEXITCODE -ne 0) { throw 'Unable to identify the actual venv Python interpreter.' }
    $pythonInfo = ($pythonInfoRaw | Select-Object -Last 1) | ConvertFrom-Json
    $pythonPath = [string]$pythonInfo.base
    if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) { throw "Base Python executable missing: $pythonPath" }
    $pythonPathWasSet = Test-Path Env:PYTHONPATH
    $oldPythonPath = $env:PYTHONPATH
    $paths = @($Repository, (Join-Path $Repository 'src')) + @($pythonInfo.sites) + @($oldPythonPath -split ';' | Where-Object { $_ })
    $env:PYTHONPATH = ($paths | Select-Object -Unique) -join ';'

    if ($PrelaunchOnly) {
        $prelaunchReceipt = [ordered]@{
            prelaunch_validation = 'PASS'
            child_started = 'NO'
            stop_boundary = 'IMMEDIATELY_BEFORE_OUTPUT_CREATION_AND_MEASUREMENT_CHILD_START'
            package_id = $package.package_id
            package_sha256 = $PackageSha256.ToLowerInvariant()
            branch = $branch
            head = $head
            main = $main
            code_commit = $expectedPackageParent
            worktree_clean = $true
            delivery_paths_allowlisted = $true
            cached_upstream = $upstreamRelation
            upstream_ref = $upstreamRef
            source_identity = $package.source_identity
            source_capture_manifest_sha256 = $captureManifest.manifest_sha256
            source_session_manifest_file_sha256 = $package.source_session_manifest_file_sha256
            spool_manifest_sha256 = $spoolManifest.manifest_sha256
            target_raw_cutoff = [int]$package.target_cutoff
            expected_normalized_extent = [int]$package.expected_normalized_extent
            output_directory_absent = -not (Test-Path -LiteralPath $output)
            competing_heavy_tasks = $busy.Count
            available_ram_bytes = $availableRam
            free_disk_bytes = $freeDisk
            minimum_free_ram_bytes = $minimumRamBytes
            startup_free_disk_required_bytes = $minimumDiskBytes
            watchdog_seconds = $watchdogSeconds
            rss_cap_bytes = $hardRssBytes
            logical_io_cap_bytes = $ioCapBytes
            owner_resource_measurement_authorization_present = 'YES'
            checked_at_utc = [DateTime]::UtcNow.ToString('o')
        }
        Write-Output ($prelaunchReceipt | ConvertTo-Json -Depth 8)
        return
    }

    New-Item -ItemType Directory -Path $output | Out-Null
    $sampleWriter = [IO.StreamWriter]::new($samplePath, $false, [Text.UTF8Encoding]::new($false))
    $terminalReason = 'PROCESS_RUNNING'
    $watchdogStart = Get-MonotonicNanoseconds
    [ordered]@{ task_id = $taskId; phase = 'CHILD_STARTUP'; monotonic_elapsed_ns = 0; sample_count = 0; child_pid = $null; updated_at_utc = [DateTime]::UtcNow.ToString('o') } |
        ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $heartbeatPath -Encoding utf8
    $arguments = @(
        '-u', $qualifierPath,
        '--package', $packagePath,
        '--package-sha256', $PackageSha256,
        '--output', $output,
        '--expected-head', $ExpectedHead,
        '--wrapper-pid', [string]$PID
    )
    $process = Start-Process -FilePath $pythonPath -ArgumentList $arguments -WorkingDirectory $Repository -PassThru -NoNewWindow -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath
    $childStart = $process.StartTime.ToUniversalTime().ToString('o')
    $lastHeartbeat = [Diagnostics.Stopwatch]::GetTimestamp()
    while (-not $process.HasExited) {
        $ids = Get-TreeIds -Roots @($PID, $process.Id)
        $treeRss = [long]0
        $treeCpuSeconds = 0.0
        foreach ($id in $ids) {
            $p = Get-Process -Id $id -ErrorAction SilentlyContinue
            if ($null -ne $p) {
                $treeRss += [long]$p.WorkingSet64
                $treeCpuSeconds += $p.TotalProcessorTime.TotalSeconds
            }
        }
        $lastTreeCpuSeconds = $treeCpuSeconds
        $os = Get-CimInstance Win32_OperatingSystem
        $freeRam = [long]$os.FreePhysicalMemory * 1024
        $freeDisk = [long](Get-PSDrive -Name F).Free
        $peakRss = [Math]::Max($peakRss, $treeRss)
        $minimumRam = [Math]::Min($minimumRam, $freeRam)
        $minimumDisk = [Math]::Min($minimumDisk, $freeDisk)
        $progress = $null
        $phase = 'CHILD_STARTUP'
        if (Test-Path -LiteralPath $progressPath -PathType Leaf) {
            try { $progress = Get-Content -Raw -LiteralPath $progressPath | ConvertFrom-Json; $phase = [string]$progress.stage }
            catch { $phase = 'PROGRESS_READ_ERROR' }
        }
        if ($null -ne $progress -and $null -ne $progress.child_pid) {
            $progressExe = [string]$progress.child_executable
            if ([int]$progress.child_pid -ne $process.Id -or
                [IO.Path]::GetFullPath($progressExe) -ne [IO.Path]::GetFullPath($pythonPath)) {
                $terminalReason = 'CHILD_IDENTITY_MISMATCH'
                break
            }
        }
        if (-not $phasePeaks.ContainsKey($phase)) { $phasePeaks[$phase] = [long]0 }
        $phasePeaks[$phase] = [Math]::Max([long]$phasePeaks[$phase], $treeRss)
        $sample = [ordered]@{
            monotonic_elapsed_ns = (Get-MonotonicNanoseconds) - $watchdogStart
            phase = $phase
            raw_cursor = if ($null -ne $progress) { $progress.raw_cursor } else { $null }
            normalized_count = if ($null -ne $progress) { $progress.normalized_count } else { $null }
            cumulative_logical_io_bytes = if ($null -ne $progress) { $progress.cumulative_logical_io_bytes } else { 0 }
            process_tree_rss_bytes = $treeRss
            process_tree_cpu_seconds = $treeCpuSeconds
            process_ids = @($ids)
            available_ram_bytes = $freeRam
            free_disk_bytes = $freeDisk
        }
        $sampleWriter.WriteLine(($sample | ConvertTo-Json -Compress -Depth 8))
        $sampleWriter.Flush()
        $sampleCount++
        $nowTicks = [Diagnostics.Stopwatch]::GetTimestamp()
        if (($nowTicks - $lastHeartbeat) / [Diagnostics.Stopwatch]::Frequency -ge 5) {
            [ordered]@{ task_id = $taskId; phase = $phase; monotonic_elapsed_ns = $sample.monotonic_elapsed_ns; sample_count = $sampleCount; child_pid = $process.Id; child_start_utc = $childStart; updated_at_utc = [DateTime]::UtcNow.ToString('o') } |
                ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $heartbeatPath -Encoding utf8
            $lastHeartbeat = $nowTicks
        }
        if ($cancelRequested.Value) { $terminalReason = 'OWNER_CTRL_C'; break }
        if ($treeRss -ge $hardRssBytes) { $terminalReason = 'RSS_HARD_CAP'; break }
        if ($freeRam -lt $minimumRamBytes) { $terminalReason = 'AVAILABLE_RAM_FLOOR'; break }
        if ($freeDisk -lt ([long]$package.minimum_free_disk_during_run_bytes)) { $terminalReason = 'DISK_RESERVE'; break }
        if ($null -ne $progress -and [long]$progress.cumulative_logical_io_bytes -gt $ioCapBytes) { $terminalReason = 'IO_HARD_CAP'; break }
        if (((Get-MonotonicNanoseconds) - $watchdogStart) -ge ([long]$watchdogSeconds * 1000000000)) { $terminalReason = 'ADMIN_WATCHDOG'; break }
        Start-Sleep -Milliseconds $sampleIntervalMs
        $process.Refresh()
    }
    if ($terminalReason -ne 'PROCESS_RUNNING' -and $null -ne $process -and -not $process.HasExited) {
        $childTreeIds = Get-TreeIds -Roots @($process.Id)
        Stop-R4ProcessTree -RootProcessId $process.Id -TrackedProcessIds $childTreeIds
    }
    if ($null -ne $process) { $process.WaitForExit(); $process.Refresh() }
    $exitCode = if ($null -ne $process -and $process.HasExited) { [Nullable[int]]$process.ExitCode } else { $null }
    Close-R4B1C2SampleWriter -Writer ([ref]$sampleWriter)
    $finalProgress = $null
    if (Test-Path -LiteralPath $progressPath -PathType Leaf) {
        try { $finalProgress = Get-Content -Raw -LiteralPath $progressPath | ConvertFrom-Json } catch { $finalProgress = $null }
    }
    if ($terminalReason -eq 'PROCESS_RUNNING' -and $null -eq $exitCode) {
        $terminalReason = 'CHILD_EXIT_STATUS_UNOBSERVED'
    } elseif ($terminalReason -eq 'PROCESS_RUNNING' -and $exitCode -ne 0) {
        $terminalReason = if ($null -eq $finalProgress) { 'CHILD_STARTUP_FAILED' } else { 'CHILD_NONZERO_EXIT' }
    } elseif ($terminalReason -eq 'PROCESS_RUNNING' -and
        ($null -eq $finalProgress -or [int]$finalProgress.child_pid -ne $process.Id -or
         [IO.Path]::GetFullPath([string]$finalProgress.child_executable) -ne [IO.Path]::GetFullPath($pythonPath))) {
        $terminalReason = 'CHILD_IDENTITY_OR_FINAL_PROGRESS_MISSING'
    }
    if ($terminalReason -eq 'PROCESS_RUNNING') {
        if ($exitCode -eq 0 -and (Test-Path -LiteralPath $childReceiptPath -PathType Leaf)) {
            $child = Get-Content -Raw -LiteralPath $childReceiptPath | ConvertFrom-Json
            if ($child.result -eq 'MEASUREMENT_COMPLETE') { $terminalReason = 'MEASUREMENT_COMPLETE' }
            else { $terminalReason = 'CHILD_TERMINAL_NOT_COMPLETE' }
        } else { $terminalReason = 'CHILD_EXIT_OR_RECEIPT_FAILURE' }
    }
    $result = if ($terminalReason -eq 'MEASUREMENT_COMPLETE') { 'PASS' } else { 'INCOMPLETE' }
    $terminalReceipt = Write-TerminalReceipt -Result $result -Progress $finalProgress -ExitCode $exitCode `
        -WrapperExceptionOccurred $false -WrapperExceptionText $null `
        -SampleWriterRef ([ref]$sampleWriter)
    $result = [string]$terminalReceipt.result
    if ($result -ne 'PASS') { throw "Owner resource run stopped: $terminalReason; preserve all output and do not retry." }
    Write-Output (Get-Content -Raw -LiteralPath $terminalPath)
}
catch {
    $caughtException = $_.Exception
    $terminalReason = if ($terminalReason -eq 'PRECHECK') { 'PREFLIGHT_FAILED' } else { "WRAPPER_FAILURE: $($caughtException.Message)" }
    $failureExitCode = $null
    if ($null -ne $process) {
        try {
            $process.Refresh()
            if (-not $process.HasExited) {
                $childTreeIds = Get-TreeIds -Roots @($process.Id)
                Stop-R4ProcessTree -RootProcessId $process.Id -TrackedProcessIds $childTreeIds
                $process.WaitForExit()
            }
            $process.Refresh()
            if ($process.HasExited) { $failureExitCode = [Nullable[int]]$process.ExitCode }
        }
        catch { Write-Error "Child tree cancellation after wrapper failure failed: $($_.Exception.Message)" }
    }
    if ((Test-Path -LiteralPath $output -PathType Container) -and -not (Test-Path -LiteralPath $terminalPath)) {
        $failureProgress = $null
        if (Test-Path -LiteralPath $progressPath -PathType Leaf) {
            try { $failureProgress = Get-Content -Raw -LiteralPath $progressPath | ConvertFrom-Json } catch { $failureProgress = $null }
        }
        try {
            [void](Write-TerminalReceipt -Result 'INCOMPLETE' -Progress $failureProgress `
                -ExitCode $failureExitCode -WrapperExceptionOccurred $true `
                -WrapperExceptionText $caughtException.ToString() `
                -SampleWriterRef ([ref]$sampleWriter))
        } catch { Write-Error "Terminal receipt finalization failed: $($_.Exception.Message)" }
    }
    Write-Error $_
    exit 2
}
finally {
    [Console]::remove_CancelKeyPress($cancelHandler)
    if ($null -ne $sampleWriter) { Close-R4B1C2SampleWriter -Writer ([ref]$sampleWriter) }
    if ($pythonPathWasSet) { $env:PYTHONPATH = $oldPythonPath } else { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
}
