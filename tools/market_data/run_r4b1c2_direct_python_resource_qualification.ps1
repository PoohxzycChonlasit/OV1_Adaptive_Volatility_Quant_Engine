param(
    [Parameter(Mandatory = $true)][string]$ExpectedHead,
    [string]$Repository = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path,
    [switch]$Execute
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$packageId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-014'
$sourceId = '20260930T120436Z-adc7adb1b7'
$sourceIdentity = '6ae97bf0d0f9284e545cf6b95f3da055eeafb95388a23ae9509f4dddb598a367'
$startingHead = 'dfd580e3811c4b22fbc736bfcb7e8db734207658'
$expectedBranch = 'task/ov1-001-historical-live-readonly-feasibility'
$minimumHostReserveBytes = [long]1140850688
$rssCapBytes = [long]603979776
$watchdogSeconds = [long]3459
$staleSeconds = [long]15
$threadNames = @('BLIS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS')
$implementationPaths = @(
    'src/ov1/market/normalize.py',
    'src/ov1/market/replay_spool.py',
    'tools/market_data/qualify_r4_replay.py',
    'tools/market_data/profile_r4b1c2_resource_gap009.py',
    'tools/market_data/r4b1c2_resource_gap_native.cs',
    'tools/market_data/run_r4b1c2_resource_gap.ps1',
    'tests/test_market_data_capture.py',
    'tests/test_r4b1c2_low_resource_v1.py',
    'tools/market_data/qualify_r4b1c2_package014.py',
    'tools/market_data/prepare_r4b1c2_package014.py',
    'tools/market_data/r4b1c2_resource_gap_helpers.ps1',
    'tools/market_data/r4b1c2_direct_python_resource_qualification.py',
    'tools/market_data/run_r4b1c2_direct_python_resource_qualification.ps1',
    'tests/test_r4b1c2_direct_python_resource_qualification.py'
)
$nativePath = Join-Path $Repository 'tools\market_data\r4b1c2_resource_gap_native.cs'
$helperPath = Join-Path $Repository 'tools\market_data\r4b1c2_resource_gap_helpers.ps1'
$venvPython = Join-Path $Repository '.venv\Scripts\python.exe'
$localAppData = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
$externalRoot = Join-Path $localAppData 'OV1'
$persistentMarker = Join-Path $externalRoot 'R4B1C2-Package014-DirectPython.consumed.json'
$supervisor = $null
$pythonPathWasSet = Test-Path Env:PYTHONPATH
$oldPythonPath = $env:PYTHONPATH
$consumed = $false
$childStarted = $false
$attemptId = $null
$attemptDirectory = $null
$markerSha256 = $null
$resultPath = $null
$readyPath = $null
$progressPath = $null
$lifecyclePath = $null
$stdoutPath = $null
$stderrPath = $null
$failureCode = $null
$failureDetail = $null
$latestSnapshot = $null
$ready = $null
$workloadResult = $null
$nativePolicy = $null
$hostGuardInitial = $null
$hostGuardFinal = $null
$readinessAtUtc = $null
$terminationRequestAtUtc = $null
$terminationCompleteAtUtc = $null
$startedAtUtc = $null
$exitedAtUtc = $null
$elapsedSeconds = $null
$wrapperCreationFiletime = $null
$childPid = $null
$argumentHash = $null
$commandLineHash = $null
$pythonExecutable = $null
$pythonExecutableSha256 = $null
$pythonVersion = $null
$implementationHashes = $null
$actualEnvironment = $null
$lastProgressSequence = -1
$lastProgressTicks = [long]0
$lastHostObservationTicks = [long]0
$peakRssBytes = [long]0
$sampleCount = 0
$exitCode = $null
$terminationRequested = $false
$script:resourceViolation = $false
$script:readinessValidated = $false
$script:cimProcess = $null
$script:cimCreationFiletime = $null

function Invoke-GitText {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    $output = & git -C $Repository @Arguments 2>&1
    if ($LASTEXITCODE -ne 0) { throw "git $($Arguments -join ' ') failed: $($output -join ' ')" }
    return [string]::Join("`n", @($output | ForEach-Object { [string]$_ })).Trim()
}

function Get-FileSha256 {
    param([Parameter(Mandatory = $true)][string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant()
}

function Get-ImplementationHashes {
    $hashes = [ordered]@{}
    foreach ($relative in $implementationPaths) {
        $path = Join-Path $Repository ($relative -replace '/', '\')
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Pinned implementation path is missing: $relative" }
        $hashes[$relative] = Get-FileSha256 -Path $path
    }
    return $hashes
}

function Write-JsonExclusive {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][object]$Value,
        [int]$MaximumBytes = 1048576
    )
    $json = ConvertTo-Json -InputObject $Value -Depth 32 -Compress
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes($json + "`n")
    if ($bytes.Length -gt $MaximumBytes) { throw "Bounded evidence exceeded $MaximumBytes bytes: $Path" }
    $stream = [IO.File]::Open($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) }
    finally { $stream.Dispose() }
}

function Add-LifecycleEvent {
    param([Parameter(Mandatory = $true)][string]$State, [AllowNull()][object]$Details)
    $row = [ordered]@{
        observed_at_utc = [DateTime]::UtcNow.ToString('o')
        state = $State
        details = $Details
    }
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes((ConvertTo-Json -InputObject $row -Depth 12 -Compress) + "`n")
    if ((Test-Path -LiteralPath $lifecyclePath) -and
        ((Get-Item -LiteralPath $lifecyclePath).Length + $bytes.Length) -gt 16384) {
        throw 'Lifecycle evidence exceeded its fixed size bound.'
    }
    $stream = [IO.File]::Open($lifecyclePath, [IO.FileMode]::Append, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) }
    finally { $stream.Dispose() }
}

function ConvertTo-NativeArgument {
    param([Parameter(Mandatory = $true)][AllowEmptyString()][string]$Value)
    if ($Value.Length -eq 0) { return '""' }
    return '"' + $Value.Replace('"', '\"') + '"'
}

function Get-RuntimePythonInfo {
    $probe = & $venvPython -c "import json,sys; print(json.dumps({'base':getattr(sys,'_base_executable',None) or sys.executable,'sites':[p for p in sys.path if p.endswith('site-packages')],'version':sys.version}))"
    if ($LASTEXITCODE -ne 0) { throw 'Unable to identify the production Python runtime.' }
    $info = ($probe | Select-Object -Last 1) | ConvertFrom-Json -ErrorAction Stop
    $base = [string]$info.base
    if ([string]::IsNullOrWhiteSpace($base) -or -not (Test-Path -LiteralPath $base -PathType Leaf)) {
        throw "Production base Python executable is unavailable: $base"
    }
    $sites = @($info.sites | ForEach-Object {
        if (Test-Path -LiteralPath ([string]$_) -PathType Container) { (Resolve-Path -LiteralPath ([string]$_)).Path }
    } | Select-Object -Unique)
    if ($sites.Count -eq 0) { throw 'Production Python reported no existing venv site-packages.' }
    return [pscustomobject]@{ executable = (Resolve-Path -LiteralPath $base).Path; site_packages = $sites; version = [string]$info.version }
}

function Set-RuntimePythonPath {
    param([string[]]$SitePackages)
    $inherited = @($env:PYTHONPATH -split ';' | Where-Object { $_ })
    $env:PYTHONPATH = (@($Repository, (Join-Path $Repository 'src')) + $SitePackages + $inherited | Select-Object -Unique) -join ';'
}

function Get-HostDeviceGuard {
    $memoryObservation = Get-R4B1C2HostMemoryObservation
    $memoryDecision = New-R4B1C2HostMemoryDecision -Observation $memoryObservation `
        -MinimumAvailablePhysicalBytes $minimumHostReserveBytes `
        -MinimumCommitHeadroomBytes $minimumHostReserveBytes
    $deviceObservation = Get-R4B1C2BackingDeviceHealthObservation -Baseline $script:deviceBaseline -Paths $script:devicePaths
    $decision = Get-R4B1C2HostGuardDecision -MemoryObservation $memoryDecision `
        -DeviceObservation $deviceObservation -ProgressState 'CHILD_STARTING_NO_PROGRESS_YET'
    return [pscustomobject]@{ memory = $memoryDecision; device = $deviceObservation; decision = $decision }
}

function Get-ProgressRows {
    if (-not (Test-Path -LiteralPath $progressPath -PathType Leaf)) { return @() }
    $item = Get-Item -LiteralPath $progressPath
    if ($item.Length -gt 16384) { throw 'Progress trace exceeded its fixed size bound.' }
    $rows = @([IO.File]::ReadAllLines($progressPath) | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | ForEach-Object {
        $_ | ConvertFrom-Json -ErrorAction Stop
    })
    if ($rows.Count -gt 16) { throw 'Progress trace exceeded its fixed record bound.' }
    return $rows
}

function Test-ActualEnvironment {
    param([object]$Environment)
    if ($null -eq $Environment) { return 'ACTUAL_ENVIRONMENT_MISSING' }
    $properties = @($Environment.PSObject.Properties.Name | Sort-Object)
    if (($properties -join '|') -cne (@('BLIS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS') -join '|')) {
        return 'ACTUAL_ENVIRONMENT_MISSING'
    }
    if (@($threadNames | Where-Object { [string]$Environment.$_ -cne '1' }).Count -gt 0) {
        return 'ACTUAL_ENVIRONMENT_MISMATCH'
    }
    return $null
}

function Get-ObjectField {
    param([AllowNull()][object]$Value, [Parameter(Mandatory = $true)][string]$Name)
    if ($null -eq $Value) { return $null }
    $property = $Value.PSObject.Properties[$Name]
    if ($null -eq $property) { return $null }
    return $property.Value
}

function Test-ReadinessShape {
    param([AllowNull()][object]$Value)
    if ($null -eq $Value) { return $false }
    foreach ($name in @('schema', 'state', 'workload', 'package_id', 'source_id', 'source_identity', 'attempt_id', 'launch_head', 'identity', 'actual_thread_environment', 'configured_thread_policy', 'environment_binding', 'detail', 'observed_at_utc')) {
        if ($null -eq $Value.PSObject.Properties[$name]) { return $false }
    }
    if ($null -eq $Value.identity -or $null -eq $Value.actual_thread_environment -or $null -eq $Value.detail -or $null -eq $Value.environment_binding) {
        return $false
    }
    foreach ($name in @('pid', 'parent_pid', 'creation_filetime')) {
        if ($null -eq $Value.identity.PSObject.Properties[$name]) { return $false }
    }
    foreach ($name in $threadNames) {
        if ($null -eq $Value.actual_thread_environment.PSObject.Properties[$name]) { return $false }
    }
    foreach ($name in @('fixture_initialized', 'resource_accounting_active', 'fixture_records', 'fixture_source_identity', 'fixture_inventory_sha256', 'spool_manifest_sha256')) {
        if ($null -eq $Value.detail.PSObject.Properties[$name]) { return $false }
    }
    return $true
}

function Request-JobTermination {
    param([Parameter(Mandatory = $true)][string]$Reason)
    if ($null -eq $supervisor -or $terminationRequested) { return }
    $script:terminationRequested = $true
    $script:terminationRequestAtUtc = [DateTime]::UtcNow.ToString('o')
    Add-LifecycleEvent -State 'JOB_TERMINATION_REQUESTED' -Details ([ordered]@{
        reason = $Reason
        termination_request_at_utc = $script:terminationRequestAtUtc
    })
    $supervisor.Terminate([uint32]1)
    Add-LifecycleEvent -State 'JOB_TERMINATION_CALL_RETURNED' -Details ([ordered]@{
        reason = $Reason
        returned_at_utc = [DateTime]::UtcNow.ToString('o')
    })
}

function Get-FinalSnapshot {
    if ($null -eq $supervisor) { return $null }
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    $lastSnapshot = $null
    do {
        try { $lastSnapshot = $supervisor.Snapshot('DIRECT_PYTHON_FINAL') }
        catch { Start-Sleep -Milliseconds 100; continue }
        if ($lastSnapshot.job_active_processes -eq 0 -and $supervisor.IsComplete -and $lastSnapshot.complete) {
            if ($terminationRequested -and $null -eq $terminationCompleteAtUtc) {
                $script:terminationCompleteAtUtc = [DateTime]::UtcNow.ToString('o')
                Add-LifecycleEvent -State 'JOB_TERMINATION_COMPLETED' -Details ([ordered]@{
                    termination_complete_at_utc = $script:terminationCompleteAtUtc
                    final_active_processes = $lastSnapshot.job_active_processes
                })
            }
            return $lastSnapshot
        }
        Start-Sleep -Milliseconds 100
    } while ([DateTime]::UtcNow -lt $deadline)
    if ($null -eq $lastSnapshot) { return $null }
    return $lastSnapshot
}

function New-TerminalReport {
    param([AllowNull()][object]$Snapshot)
    $processes = if ($null -ne $Snapshot) { @($Snapshot.processes) } else { @() }
    $rootRows = if ($null -ne $childPid) { @($processes | Where-Object { [uint32]$_.pid -eq [uint32]$childPid } | Select-Object -First 1) } else { @() }
    $rootProcess = if ($rootRows.Count -eq 1) { $rootRows[0] } else { $null }
    $jobTotalProcesses = if ($null -ne $Snapshot) { [long]$Snapshot.job_total_processes } else { $null }
    $activeProcesses = if ($null -ne $Snapshot) { [long]$Snapshot.job_active_processes } else { $null }
    $retainedCount = @($processes).Count
    $snapshotComplete = $null -ne $Snapshot -and $Snapshot.complete -eq $true
    $retainedProcessEvidence = @($processes | Select-Object -First 256 | ForEach-Object {
        [ordered]@{
            pid = [long]$_.pid
            parent_pid = [long]$_.parent_pid
            creation_filetime = [long]$_.creation_filetime
            exit_filetime = [long]$_.exit_filetime
            user_cpu_100ns = $_.user_cpu_100ns
            kernel_cpu_100ns = $_.kernel_cpu_100ns
            total_cpu_100ns = $_.total_cpu_100ns
            current_rss_bytes = [long]$_.current_working_set_bytes
            lifetime_peak_rss_bytes = [long]$_.os_lifetime_peak_working_set_bytes
            read_operations = $_.read_operations
            write_operations = $_.write_operations
            read_transfer_bytes = $_.read_transfer_bytes
            write_transfer_bytes = $_.write_transfer_bytes
            exit_code = $_.exit_code
            priority_class = $_.priority_class
            metrics_complete = $_.metrics_complete
        }
    })
    $processEvidenceComplete = $retainedCount -le 256 -and $retainedProcessEvidence.Count -eq $retainedCount
    $processClosed = $snapshotComplete -and $processEvidenceComplete -and $retainedCount -eq $jobTotalProcesses -and $activeProcesses -eq 0 -and
        @($processes | Where-Object { $_.metrics_complete -ne $true }).Count -eq 0
    $memberPids = @($processes | ForEach-Object { [long]$_.pid } | Sort-Object)
    $isUnexpectedDescendant = $null -ne $Snapshot -and ($jobTotalProcesses -ne 1 -or $retainedCount -ne 1 -or
        $memberPids.Count -ne 1 -or $memberPids[0] -ne [long]$childPid)
    $workloadPass = $null -ne $workloadResult -and (Get-ObjectField $workloadResult 'result') -eq 'PASS'
    $environmentPass = $null -ne $actualEnvironment -and (Test-ActualEnvironment $actualEnvironment) -eq $null
    $identityPass = $false
    $cimDelta = $null
    $imageMatches = $false
    $commandVerified = $false
    $cimParent = $null
    $pythonSelfPid = $null
    $pythonParentPid = $null
    $pythonCreation = $null
    if ($null -ne $ready -and (Test-ReadinessShape $ready) -and $null -ne $rootProcess) {
        $pythonSelfPid = [long]$ready.identity.pid
        $pythonParentPid = [long]$ready.identity.parent_pid
        $pythonCreation = [long]$ready.identity.creation_filetime
        $identityPass = $pythonSelfPid -eq [long]$childPid -and $pythonParentPid -eq [long]$PID -and
            $pythonCreation -eq [long]$supervisor.RootCreationFiletime -and
            [long]$rootProcess.creation_filetime -eq [long]$supervisor.RootCreationFiletime -and
            [long]$rootProcess.parent_pid -eq [long]$PID
        if ($null -ne $script:cimProcess -and $null -ne $script:cimCreationFiletime) {
            $cimDelta = [Math]::Abs([long]$script:cimCreationFiletime - [long]$supervisor.RootCreationFiletime)
            $cimParent = [long]$script:cimProcess.ParentProcessId
            $imageMatches = -not [string]::IsNullOrWhiteSpace([string]$script:cimProcess.ExecutablePath) -and
                [IO.Path]::GetFullPath([string]$script:cimProcess.ExecutablePath) -ieq [IO.Path]::GetFullPath($pythonExecutable)
            $cimCommand = [string]$script:cimProcess.CommandLine
            $expectedCommandLine = '"' + $pythonExecutable + '" ' + $argumentLine
            $commandVerified = $cimCommand -ceq $expectedCommandLine
            $identityPass = $identityPass -and $cimParent -eq [long]$PID -and $cimDelta -le 10 -and $imageMatches -and $commandVerified
        } else {
            $identityPass = $false
        }
    }
    $processPeak = if ($null -ne $rootProcess) { [long]$rootProcess.os_lifetime_peak_working_set_bytes } else { [long]0 }
    $treePeak = if ($null -ne $Snapshot) { [long]$Snapshot.conservative_lifetime_peak_sum_bytes } else { [long]0 }
    $peak = [Math]::Max($processPeak, $treePeak)
    $cpu = if ($null -ne $rootProcess) {
        [ordered]@{
            process_user_100ns = $rootProcess.user_cpu_100ns
            process_kernel_100ns = $rootProcess.kernel_cpu_100ns
            process_total_100ns = $rootProcess.total_cpu_100ns
            job_total_user_100ns = if ($null -ne $Snapshot) { $Snapshot.job_total_user_time_100ns } else { $null }
            job_total_kernel_100ns = if ($null -ne $Snapshot) { $Snapshot.job_total_kernel_time_100ns } else { $null }
            job_this_period_user_100ns = if ($null -ne $Snapshot) { $Snapshot.job_this_period_total_user_time_100ns } else { $null }
            job_this_period_kernel_100ns = if ($null -ne $Snapshot) { $Snapshot.job_this_period_total_kernel_time_100ns } else { $null }
        }
    } else { $null }
    $io = if ($null -ne $rootProcess) {
        [ordered]@{
            read_operations = $rootProcess.read_operations
            write_operations = $rootProcess.write_operations
            other_operations = $rootProcess.other_operations
            read_transfer_bytes = $rootProcess.read_transfer_bytes
            write_transfer_bytes = $rootProcess.write_transfer_bytes
            other_transfer_bytes = $rootProcess.other_transfer_bytes
            evidence_source = 'NATIVE_GETPROCESSIOCOUNTERS'
        }
    } else { $null }
    $actualValues = if ($null -ne $actualEnvironment) {
        [ordered]@{
            BLIS_NUM_THREADS = [string]$actualEnvironment.BLIS_NUM_THREADS
            MKL_NUM_THREADS = [string]$actualEnvironment.MKL_NUM_THREADS
            NUMEXPR_NUM_THREADS = [string]$actualEnvironment.NUMEXPR_NUM_THREADS
            OMP_NUM_THREADS = [string]$actualEnvironment.OMP_NUM_THREADS
            OPENBLAS_NUM_THREADS = [string]$actualEnvironment.OPENBLAS_NUM_THREADS
        }
    } else { $null }
    $jobThreadEnvironment = if ($null -ne $Snapshot) { $Snapshot.child_thread_environment } else { $null }
    $jobThreadNames = if ($null -ne $jobThreadEnvironment) { @($jobThreadEnvironment.Keys | Sort-Object) } else { @() }
    $expectedThreadNames = @($threadNames | Sort-Object)
    $actualJobCpuControlObserved = $null -ne $Snapshot -and
        [uint32]$Snapshot.cpu_rate_control_flags -eq 5 -and
        $null -ne $nativePolicy -and
        [uint32]$Snapshot.cpu_rate_basis_points -eq [uint32]$nativePolicy.cpu_rate_basis_points -and
        [uint32]$Snapshot.logical_processor_count -eq [uint32]$nativePolicy.logical_processor_count
    $policyPass = $null -ne $nativePolicy -and $nativePolicy.cpu_control_configured_and_queried -eq $true -and
        $actualJobCpuControlObserved -and
        $Snapshot.resource_profile_id -ceq 'LOW_RESOURCE_V1' -and
        $Snapshot.cpu_budget_mode -ceq 'ONE_LOGICAL_CORE_EQUIVALENT' -and
        [uint32]$Snapshot.process_priority_class -eq 16384 -and
        $Snapshot.process_priority_name -ceq 'BELOW_NORMAL' -and
        $Snapshot.process_priority_configured_for_child -eq $true -and
        $Snapshot.cpu_budget_cores -eq 1.0 -and $Snapshot.heavy_concurrency -eq 1 -and
        $Snapshot.worker_process_concurrency -eq 1 -and $Snapshot.worker_thread_concurrency -eq 1 -and
        ($jobThreadNames -join '|') -ceq ($expectedThreadNames -join '|') -and
        @($jobThreadEnvironment.Values | Where-Object { $_ -cne '1' }).Count -eq 0
    $terminalFailure = $failureCode
    if ($null -eq $terminalFailure -and -not $identityPass) { $terminalFailure = 'PYTHON_IDENTITY_MISMATCH' }
    if ($null -eq $terminalFailure -and $isUnexpectedDescendant) { $terminalFailure = 'UNEXPECTED_DESCENDANT' }
    if ($null -eq $terminalFailure -and -not $environmentPass) { $terminalFailure = Test-ActualEnvironment $actualEnvironment }
    if ($null -eq $terminalFailure -and -not $processClosed) { $terminalFailure = 'PROCESS_ACCOUNTING_INCOMPLETE' }
    if ($null -eq $terminalFailure -and $null -ne $rootProcess -and $rootProcess.exit_code -ne 0) { $terminalFailure = 'WORKLOAD_FAILED' }
    if ($null -eq $terminalFailure -and -not $policyPass) { $terminalFailure = 'RESOURCE_POLICY_MISMATCH' }
    if ($null -eq $terminalFailure -and ($peak -le 0 -or $peak -gt $rssCapBytes)) { $terminalFailure = 'RESOURCE_LIMIT_BREACH' }
    if ($null -eq $terminalFailure -and -not $workloadPass) { $terminalFailure = 'WORKLOAD_FAILED' }
    if ($null -eq $terminalFailure -and $null -eq $hostGuardFinal) { $terminalFailure = 'HOST_GUARD_FAILURE' }
    if ($null -eq $terminalFailure -and $hostGuardFinal.decision.state -ne 'HOST_GUARD_OK') { $terminalFailure = 'HOST_GUARD_FAILURE' }
    if ($null -eq $terminalFailure -and ($null -eq $io -or $null -eq $io.read_operations -or $null -eq $io.write_operations)) { $terminalFailure = 'PROCESS_ACCOUNTING_INCOMPLETE' }
    $success = $null -eq $terminalFailure
    $now = [DateTime]::UtcNow.ToString('o')
    if ($null -eq $exitedAtUtc -and $null -ne $rootProcess -and $rootProcess.exit_utc) { $exitedAtUtc = [string]$rootProcess.exit_utc }
    if ($null -eq $exitedAtUtc -and $null -ne $Snapshot -and $Snapshot.job_active_processes -eq 0) { $exitedAtUtc = $now }
    $report = [ordered]@{
        schema = 'ov1.r4b1c2.direct-python-resource-qualification-result.v1'
        verdict = if ($success) { 'PASS' } else { 'FAIL' }
        failure_code = if ($success) { $null } else { $terminalFailure }
        failure_detail = if ($success) { $null } else { $failureDetail }
        workload = 'RESOURCE_REPLAY_SMOKE'
        package_id = $packageId
        package_sha256 = $null
        package_sha256_status = 'NOT_AVAILABLE_PACKAGE014_NOT_PREPARED'
        source_id = $sourceId
        source_identity = $sourceIdentity
        attempt_id = $attemptId
        one_use_consumed = $consumed
        retry_permitted = $false
        automatic_retry = $false
        starting_head = $startingHead
        launch_head = $ExpectedHead.ToLowerInvariant()
        resource_policy = [ordered]@{
            profile_id = if ($null -ne $Snapshot) { $Snapshot.resource_profile_id } else { 'LOW_RESOURCE_V1' }
            cpu_budget_mode = if ($null -ne $Snapshot) { $Snapshot.cpu_budget_mode } else { $null }
            cpu_budget_cores = if ($null -ne $Snapshot) { $Snapshot.cpu_budget_cores } else { 1.0 }
            logical_processor_count = if ($null -ne $Snapshot) { $Snapshot.logical_processor_count } else { $null }
            cpu_rate_basis_points = if ($null -ne $Snapshot) { $Snapshot.cpu_rate_basis_points } else { $null }
            cpu_rate_control_flags = if ($null -ne $Snapshot) { $Snapshot.cpu_rate_control_flags } else { $null }
            cpu_control_configured_and_queried = $actualJobCpuControlObserved
            process_priority_class = if ($null -ne $Snapshot) { $Snapshot.process_priority_class } else { $null }
            process_priority_observed_class = if ($null -ne $rootProcess) { $rootProcess.priority_class } else { $null }
            process_priority_name = if ($null -ne $Snapshot) { $Snapshot.process_priority_name } else { $null }
            process_priority_configured_for_child = if ($null -ne $Snapshot) { $Snapshot.process_priority_configured_for_child } else { $false }
            heavy_concurrency = if ($null -ne $Snapshot) { $Snapshot.heavy_concurrency } else { 1 }
            worker_process_concurrency = if ($null -ne $Snapshot) { $Snapshot.worker_process_concurrency } else { 1 }
            worker_thread_concurrency = if ($null -ne $Snapshot) { $Snapshot.worker_thread_concurrency } else { 1 }
            child_thread_environment = $jobThreadEnvironment
            ov1_max_heavy_concurrency = if ($null -eq $env:OV1_MAX_HEAVY_CONCURRENCY) { '1' } else { [string]$env:OV1_MAX_HEAVY_CONCURRENCY }
            configured_thread_environment = [ordered]@{ BLIS_NUM_THREADS = '1'; MKL_NUM_THREADS = '1'; NUMEXPR_NUM_THREADS = '1'; OMP_NUM_THREADS = '1'; OPENBLAS_NUM_THREADS = '1' }
            rss_cap_bytes = $rssCapBytes
            available_ram_commit_reserve_bytes = $minimumHostReserveBytes
            administrative_watchdog_seconds = $watchdogSeconds
            stale_threshold_seconds = $staleSeconds
        }
        provenance = [ordered]@{
            launch_head = $ExpectedHead.ToLowerInvariant()
            branch = $expectedBranch
            module = 'tools.market_data.profile_r4b1c2_resource_gap009'
            mode = 'DIRECT_PYTHON_RESOURCE_QUALIFICATION'
            python_executable = $pythonExecutable
            python_executable_sha256 = $pythonExecutableSha256
            python_version = $pythonVersion
            python_executable_identity_verified = [bool]$pythonExecutable
            arguments_sha256 = $argumentHash
            command_line_sha256 = $commandLineHash
            working_directory = $Repository
            implementation_file_sha256 = $implementationHashes
            package_sha256 = $null
            package_sha256_status = 'NOT_AVAILABLE_PACKAGE014_NOT_PREPARED'
        }
        process_identity = [ordered]@{
            wrapper_pid = [long]$PID
            wrapper_creation_filetime = $wrapperCreationFiletime
            native_supervisor_pid = $childPid
            job_member_pids = $memberPids
            python_self_pid = $pythonSelfPid
            python_parent_pid = $pythonParentPid
            native_creation_filetime = if ($null -ne $supervisor) { [long]$supervisor.RootCreationFiletime } else { $null }
            python_creation_filetime = $pythonCreation
            cim_creation_filetime_delta_100ns = $cimDelta
            cim_parent_pid = $cimParent
            image_path = if ($null -ne $script:cimProcess) { [string]$script:cimProcess.ExecutablePath } else { $null }
            image_path_matches_python = $imageMatches
            command_line_hash_verified = $commandVerified
            identity_verdict = if ($identityPass) { 'PASS_DIRECT_PYTHON_ROOT' } else { 'FAIL_CLOSED' }
        }
        readiness = if ($null -ne $ready -and (Test-ReadinessShape $ready)) {
            [ordered]@{
                state = [string]$ready.state
                workload = [string]$ready.workload
                attempt_id = [string]$ready.attempt_id
                launch_head = [string]$ready.launch_head
                fixture_initialized = $ready.detail.fixture_initialized -eq $true
                resource_accounting_active = $ready.detail.resource_accounting_active -eq $true
                fixture_records = $ready.detail.fixture_records
                fixture_source_identity = $ready.detail.fixture_source_identity
                fixture_inventory_sha256 = $ready.detail.fixture_inventory_sha256
                spool_manifest_sha256 = $ready.detail.spool_manifest_sha256
                observed_at_utc = [string]$ready.observed_at_utc
            }
        } else { $null }
        actual_thread_environment = $actualValues
        actual_environment_binding = if ($null -ne $ready) { $ready.environment_binding } else { $null }
        workload_result = Get-ObjectField $workloadResult 'workload_result'
        temporary_workspace_cleaned = (Get-ObjectField $workloadResult 'temporary_workspace_cleaned') -eq $true
        process_accounting = [ordered]@{
            closed = $processClosed
            retained_processes = $retainedProcessEvidence
            retained_process_evidence_complete = $processEvidenceComplete
            exit_code = if ($null -ne $rootProcess) { $rootProcess.exit_code } else { $null }
            final_active_processes = $activeProcesses
            unexpected_descendant = $isUnexpectedDescendant
            metrics_complete = if ($null -ne $rootProcess) { $rootProcess.metrics_complete } else { $false }
        }
        job_accounting = [ordered]@{
            snapshot_complete = $snapshotComplete
            total_processes = $jobTotalProcesses
            retained_process_count = $retainedCount
            active_processes = $activeProcesses
            terminated_processes = if ($null -ne $Snapshot) { [long]$Snapshot.job_terminated_processes } else { $null }
            new_process_notifications = if ($null -ne $Snapshot) { [long]$Snapshot.job_new_process_notifications } else { $null }
            exit_process_notifications = if ($null -ne $Snapshot) { [long]$Snapshot.job_exit_process_notifications } else { $null }
            total_user_cpu_100ns = if ($null -ne $Snapshot) { $Snapshot.job_total_user_time_100ns } else { $null }
            total_kernel_cpu_100ns = if ($null -ne $Snapshot) { $Snapshot.job_total_kernel_time_100ns } else { $null }
        }
        cpu_accounting = $cpu
        memory_accounting = [ordered]@{
            current_rss_bytes = if ($null -ne $rootProcess) { [long]$rootProcess.current_working_set_bytes } else { $null }
            lifetime_peak_rss_bytes = $peak
            rss_cap_bytes = $rssCapBytes
        }
        io_accounting = $io
        timing = [ordered]@{
            started_at_utc = $startedAtUtc
            monotonic_elapsed_seconds = $elapsedSeconds
            readiness_at_utc = $readinessAtUtc
            termination_request_at_utc = $terminationRequestAtUtc
            termination_complete_at_utc = $terminationCompleteAtUtc
            exited_at_utc = $exitedAtUtc
            watchdog_seconds = $watchdogSeconds
            stale_threshold_seconds = $staleSeconds
        }
        termination = [ordered]@{
            request_persisted_before_call = $terminationRequested
            completion_persisted = $null -ne $terminationCompleteAtUtc
            job_termination_requested = $terminationRequested
            final_active_processes = $activeProcesses
        }
        host_device_guards = [ordered]@{
            prelaunch_pass = $null -ne $hostGuardInitial -and $hostGuardInitial.decision.state -eq 'HOST_GUARD_OK'
            final_pass = $null -ne $hostGuardFinal -and $hostGuardFinal.decision.state -eq 'HOST_GUARD_OK'
            initial_state = if ($null -ne $hostGuardInitial) { $hostGuardInitial.decision.state } else { $null }
            final_state = if ($null -ne $hostGuardFinal) { $hostGuardFinal.decision.state } else { $null }
            memory_reserve_bytes = $minimumHostReserveBytes
            device_mapping_signature = if ($null -ne $hostGuardInitial -and $null -ne $script:deviceBaseline.mapping) { $script:deviceBaseline.mapping.signature } else { $null }
        }
        consumption_marker_path = $persistentMarker
        consumption_marker_sha256 = $markerSha256
        result_path = $resultPath
        ready_path = $readyPath
        progress_path = $progressPath
        lifecycle_path = $lifecyclePath
        stdout_path = $stdoutPath
        stderr_path = $stderrPath
        evidence_durable = $false
        safety = [ordered]@{
            measurement_launched = $false
            preserved_source_read = $false
            full_measurement_workload = $false
            package014_measurement = $false
            owner_measurement_authorization_created = $false
            network_accessed = $false
            private_api_accessed = $false
            account_accessed = $false
            orders_placed = $false
            trading_enabled = $false
            promotion_enabled = $false
            r4b2_launched = $false
            R4B2_READY = 'NO'
            LIVE = 'BLOCKED'
        }
    }
    return $report
}

try {
    if (-not $Execute) { throw 'This runner requires explicit -Execute owner initiation.' }
    $resolvedRepository = (Resolve-Path -LiteralPath $Repository -ErrorAction Stop).Path
    if ([IO.Path]::GetFullPath($resolvedRepository) -ine [IO.Path]::GetFullPath((Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path)) {
        throw 'Runner repository differs from the repository containing this script.'
    }
    $Repository = $resolvedRepository
    if ($ExpectedHead -notmatch '^[0-9a-f]{40,64}$') { throw 'ExpectedHead must be a lowercase full Git object ID.' }
    $head = Invoke-GitText -Arguments @('rev-parse', 'HEAD')
    if ($head -cne $ExpectedHead) { throw "HEAD differs from the explicitly bound launch HEAD: $head" }
    if ((Invoke-GitText -Arguments @('branch', '--show-current')) -cne $expectedBranch) { throw 'Repository branch differs from the Package014 branch pin.' }
    if (-not [string]::IsNullOrWhiteSpace((Invoke-GitText -Arguments @('status', '--porcelain=v1', '--untracked-files=all')))) {
        throw 'Direct qualification requires a clean worktree and index.'
    }
    if ($ExpectedHead -ceq $startingHead) { throw 'The direct qualification implementation must be committed before it can be launched.' }
    if ((Invoke-GitText -Arguments @('rev-parse', "$ExpectedHead^")) -cne $startingHead) {
        throw 'Launch HEAD must be the direct implementation child of the verified starting HEAD.'
    }
    $heavySetting = if ($null -eq $env:OV1_MAX_HEAVY_CONCURRENCY) { '1' } else { [string]$env:OV1_MAX_HEAVY_CONCURRENCY }
    if ($heavySetting -cne '1') { throw 'OV1_MAX_HEAVY_CONCURRENCY must remain 1.' }
    if (-not (Test-Path -LiteralPath $externalRoot -PathType Container) -or
        (((Get-Item -LiteralPath $externalRoot).Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw 'Established LOCALAPPDATA\OV1 evidence directory is unavailable or linked.'
    }
    if ([IO.Path]::GetFullPath([string]$env:LOCALAPPDATA) -ine [IO.Path]::GetFullPath($localAppData)) {
        throw 'LOCALAPPDATA environment identity differs from the Windows profile directory.'
    }
    if (Test-Path -LiteralPath $persistentMarker) { throw 'The one-use direct-Python authorization has already been consumed.' }
    if (-not (Test-Path -LiteralPath $helperPath -PathType Leaf)) { throw 'Existing whole-host/device guard helpers are missing.' }
    . $helperPath
    Add-Type -Path $nativePath -ErrorAction Stop

    $implementationHashes = Get-ImplementationHashes
    $wrapperCreationFiletime = [long]([Ov1R4B1C2Native+Supervisor]::OwnerSample([uint32]$PID).creation_filetime)
    $script:devicePaths = [ordered]@{
        source = $Repository
        existing_spool = [IO.Path]::GetTempPath()
        output = $externalRoot
    }
    $script:deviceBaseline = New-R4B1C2BackingDeviceBaseline -Paths $script:devicePaths
    if ($script:deviceBaseline.state -ne 'BACKING_DEVICE_OK') { throw "Initial backing-device baseline failed: $($script:deviceBaseline.state)" }
    $hostGuardInitial = Get-HostDeviceGuard
    if ($hostGuardInitial.decision.state -ne 'HOST_GUARD_OK') { throw "Initial whole-host guard failed: $($hostGuardInitial.decision.state)" }
    $powerState = Get-R4B1C2PowerState
    if (-not $powerState.sleep_disabled) { throw 'Existing AC/DC sleep policy is not disabled; no global change will be made.' }
    Assert-R4B1C2NoCompetingProcesses -Processes @(Get-R4B1C2CompetingHeavyProcesses -WrapperPid $PID)

    $logicalProcessors = [Ov1R4B1C2Native]::LogicalProcessorCount()
    $cpuRate = [Ov1R4B1C2Native]::CpuRateBasisPointsForOneLogicalCore([uint32]$logicalProcessors)
    $nativePolicy = [Ov1R4B1C2Native]::ValidateLowResourcePolicy([uint32]$logicalProcessors, [uint32]$cpuRate)
    if ($nativePolicy.cpu_control_configured_and_queried -ne $true -or
        [uint32]$nativePolicy.cpu_rate_control_flags -ne 5 -or
        [uint32]$nativePolicy.cpu_rate_basis_points -ne [uint32]$cpuRate -or
        [uint32]$nativePolicy.logical_processor_count -ne [uint32]$logicalProcessors -or
        [uint32]$nativePolicy.process_priority_class -ne 16384 -or
        $nativePolicy.process_priority_name -cne 'BELOW_NORMAL' -or
        $nativePolicy.process_priority_configured_for_child -ne $true -or
        $nativePolicy.cpu_budget_cores -ne 1.0 -or $nativePolicy.heavy_concurrency -ne 1 -or
        $nativePolicy.worker_process_concurrency -ne 1 -or $nativePolicy.worker_thread_concurrency -ne 1 -or
        ((@($nativePolicy.child_thread_environment.Keys | Sort-Object) -join '|') -cne (@($threadNames | Sort-Object) -join '|')) -or
        @($nativePolicy.child_thread_environment.Values | Where-Object { $_ -cne '1' }).Count -gt 0) {
        throw 'Native LOW_RESOURCE_V1 policy probe did not match the fixed policy.'
    }
    $pythonInfo = Get-RuntimePythonInfo
    $pythonExecutable = [string]$pythonInfo.executable
    $pythonExecutableSha256 = Get-FileSha256 -Path $pythonExecutable
    $pythonVersion = [string]$pythonInfo.version
    Set-RuntimePythonPath -SitePackages $pythonInfo.site_packages

    $hostGuardInitial = Get-HostDeviceGuard
    if ($hostGuardInitial.decision.state -ne 'HOST_GUARD_OK') { throw "Final prelaunch host/device guard failed: $($hostGuardInitial.decision.state)" }
    Assert-R4B1C2NoCompetingProcesses -Processes @(Get-R4B1C2CompetingHeavyProcesses -WrapperPid $PID)
    if (Test-Path -LiteralPath $persistentMarker) { throw 'The one-use marker appeared before consumption; no attempt will be started.' }

    $attemptId = [Guid]::NewGuid().ToString('D')
    $attemptDirectory = Join-Path $externalRoot "R4B1C2-Package014-DirectPython-$attemptId"
    if (Test-Path -LiteralPath $attemptDirectory) { throw 'The unique direct qualification artifact path already exists.' }
    $readyPath = Join-Path $attemptDirectory 'direct-python-readiness.json'
    $progressPath = Join-Path $attemptDirectory 'direct-python-progress.jsonl'
    $lifecyclePath = Join-Path $attemptDirectory 'process-lifecycle.jsonl'
    $stdoutPath = Join-Path $attemptDirectory 'python.stdout.log'
    $stderrPath = Join-Path $attemptDirectory 'python.stderr.log'
    $resultPath = Join-Path $attemptDirectory 'terminal-result.json'
    $childResultPath = Join-Path $attemptDirectory 'direct-python-workload-result.json'
    $argumentTokens = @(
        '-m', 'tools.market_data.profile_r4b1c2_resource_gap009',
        '--direct-python-resource-qualification', '--expected-head', $ExpectedHead,
        '--wrapper-pid', [string]$PID, '--attempt-id', $attemptId,
        '--ready-path', $readyPath, '--progress-path', $progressPath,
        '--result-path', $childResultPath
    )
    $argumentLine = ($argumentTokens | ForEach-Object { ConvertTo-NativeArgument ([string]$_) }) -join ' '
    $argumentPayload = ConvertTo-Json -InputObject ([ordered]@{ argv = $argumentTokens }) -Compress
    $argumentHash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($argumentPayload))).ToLowerInvariant()
    $commandLineHash = $null
    $startedAtUtc = [DateTime]::UtcNow.ToString('o')
    $stopwatch = [Diagnostics.Stopwatch]::StartNew()

    $marker = [ordered]@{
        schema = 'ov1.r4b1c2.package014.direct-python-consumption.v1'
        package_id = $packageId
        check_id = 'DIRECT_PYTHON_RESOURCE_REPLAY_SMOKE'
        source_id = $sourceId
        source_identity = $sourceIdentity
        starting_head = $startingHead
        launch_head = $ExpectedHead
        attempt_id = $attemptId
        attempt_consumed = $true
        child_creation_authorized = $true
        owner_initiated = $true
        owner_measurement_authorization_created = $false
        automatic_retry = $false
        retry_permitted = $false
        measurement_launched = $false
        package014_measurement = $false
        implementation_file_sha256 = $implementationHashes
        qualification_script_sha256 = $implementationHashes['tools/market_data/run_r4b1c2_direct_python_resource_qualification.ps1']
        consumed_at_utc = $startedAtUtc
    }
    Write-JsonExclusive -Path $persistentMarker -Value $marker
    $consumed = $true
    $markerSha256 = Get-FileSha256 -Path $persistentMarker
    [void][IO.Directory]::CreateDirectory($attemptDirectory)
    Add-LifecycleEvent -State 'ONE_USE_CONSUMED' -Details ([ordered]@{ attempt_id = $attemptId; launch_head = $ExpectedHead })

    try {
        $script:cimProcess = $null
        $script:cimCreationFiletime = $null
        $supervisor = [Ov1R4B1C2Native]::Start(
            $pythonExecutable, $argumentLine, $Repository, $stdoutPath, $stderrPath,
            [uint32]$PID, [uint32]$logicalProcessors, [uint32]$cpuRate
        )
        $childStarted = $true
        $childPid = [long]$supervisor.RootPid
        Add-LifecycleEvent -State 'DIRECT_PYTHON_CHILD_STARTED' -Details ([ordered]@{
            pid = $childPid
            creation_filetime = [long]$supervisor.RootCreationFiletime
        })
        $cimRows = @(Get-CimInstance Win32_Process -Filter "ProcessId = $childPid" -ErrorAction Stop)
        if ($cimRows.Count -eq 1) {
            $script:cimProcess = $cimRows[0]
            $script:cimCreationFiletime = ([datetime]$script:cimProcess.CreationDate).ToUniversalTime().ToFileTimeUtc()
            if ($null -ne $script:cimProcess.CommandLine) {
                $commandLineHash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes([string]$script:cimProcess.CommandLine))).ToLowerInvariant()
            }
        }
        Add-LifecycleEvent -State 'PROCESS_IDENTITY_OBSERVED' -Details ([ordered]@{
            pid = $childPid
            cim_row_count = $cimRows.Count
            cim_creation_filetime = $script:cimCreationFiletime
        })

        $readyDeadlineTicks = [Diagnostics.Stopwatch]::GetTimestamp() + [long]($staleSeconds * [Diagnostics.Stopwatch]::Frequency)
        $lastGuardCheck = [Diagnostics.Stopwatch]::GetTimestamp()
        while (-not $supervisor.IsComplete) {
            $nowTicks = [Diagnostics.Stopwatch]::GetTimestamp()
            $elapsedSeconds = $stopwatch.Elapsed.TotalSeconds
            $sample = $supervisor.Snapshot('DIRECT_PYTHON_RUNNING')
            $latestSnapshot = $sample
            $sampleCount++
            if ($sample.conservative_lifetime_peak_sum_bytes -gt $peakRssBytes) { $peakRssBytes = [long]$sample.conservative_lifetime_peak_sum_bytes }
            if ($sample.conservative_lifetime_peak_sum_bytes -gt $rssCapBytes) { $failureCode = 'RESOURCE_LIMIT_BREACH'; $failureDetail = 'Native lifetime working-set peak exceeded the fixed RSS cap.'; break }
            if ([long]$sample.job_total_processes -gt 1) { $failureCode = 'UNEXPECTED_DESCENDANT'; $failureDetail = 'Native Job retained an additional process identity.'; break }

            if (Test-Path -LiteralPath $readyPath -PathType Leaf) {
                if ((Get-Item -LiteralPath $readyPath).Length -gt 1048576) { $failureCode = 'PYTHON_IDENTITY_MISMATCH'; $failureDetail = 'Readiness artifact exceeded its bound.'; break }
                $ready = Get-Content -LiteralPath $readyPath -Raw | ConvertFrom-Json -ErrorAction Stop
                if (-not (Test-ReadinessShape $ready)) { $failureCode = 'PYTHON_IDENTITY_MISMATCH'; $failureDetail = 'Readiness artifact schema is incomplete.'; $ready = $null; break }
                $readinessAtUtc = [string]$ready.observed_at_utc
                $actualEnvironment = $ready.actual_thread_environment
                $environmentFailure = Test-ActualEnvironment $actualEnvironment
                if ($environmentFailure) { $failureCode = $environmentFailure; $failureDetail = 'Actual Python thread environment did not satisfy the five-value contract.'; break }
                if ($ready.schema -cne 'ov1.r4b1c2.direct-python-readiness.v1' -or
                    $ready.state -cne 'DIRECT_PYTHON_READY' -or $ready.workload -cne 'RESOURCE_REPLAY_SMOKE' -or
                    $ready.package_id -cne $packageId -or $ready.source_id -cne $sourceId -or
                    $ready.source_identity -cne $sourceIdentity -or $ready.attempt_id -cne $attemptId -or
                    $ready.launch_head -cne $ExpectedHead -or $ready.detail.fixture_initialized -ne $true -or
                    $ready.detail.resource_accounting_active -ne $true) {
                    $failureCode = 'PYTHON_IDENTITY_MISMATCH'; $failureDetail = 'Readiness provenance or workload setup did not match.'; break
                }
                if (-not $script:readinessValidated) {
                    $script:readinessValidated = $true
                    $lastProgressTicks = [Diagnostics.Stopwatch]::GetTimestamp()
                    Add-LifecycleEvent -State 'DIRECT_PYTHON_READY' -Details ([ordered]@{ pid = $childPid; attempt_id = $attemptId })
                }
            } elseif ([Diagnostics.Stopwatch]::GetTimestamp() -ge $readyDeadlineTicks) {
                $failureCode = 'PYTHON_READINESS_TIMEOUT'; $failureDetail = 'Direct Python did not publish bounded readiness before the stale threshold.'; break
            }

            $progressRows = Get-ProgressRows
            if ($progressRows.Count -gt 0) {
                $expectedSequence = 0
                foreach ($row in $progressRows) {
                    if ($row.attempt_id -cne $attemptId -or $row.launch_head -cne $ExpectedHead -or
                        [long]$row.pid -ne $childPid -or [long]$row.creation_filetime -ne [long]$supervisor.RootCreationFiletime -or
                        [int]$row.sequence -ne $expectedSequence) {
                        $failureCode = 'PROCESS_ACCOUNTING_INCOMPLETE'; $failureDetail = 'Progress identity or monotonicity was invalid.'; break
                    }
                    $expectedSequence++
                }
                if ($null -ne $failureCode) { break }
                $newestSequence = [int]$progressRows[-1].sequence
                if ($newestSequence -gt $lastProgressSequence) {
                    $lastProgressSequence = $newestSequence
                    $lastProgressTicks = [Diagnostics.Stopwatch]::GetTimestamp()
                } elseif ($script:readinessValidated -and
                    ([Diagnostics.Stopwatch]::GetTimestamp() - $lastProgressTicks) -gt ($staleSeconds * [Diagnostics.Stopwatch]::Frequency)) {
                    $failureCode = 'WATCHDOG_TIMEOUT'; $failureDetail = 'Direct Python workload progress exceeded the fixed stale threshold.'; break
                }
            } elseif ($script:readinessValidated -and
                ([Diagnostics.Stopwatch]::GetTimestamp() - $lastProgressTicks) -gt ($staleSeconds * [Diagnostics.Stopwatch]::Frequency)) {
                $failureCode = 'WATCHDOG_TIMEOUT'; $failureDetail = 'Direct Python workload progress artifact was not observed before the fixed stale threshold.'; break
            }
            if ($elapsedSeconds -ge $watchdogSeconds) { $failureCode = 'WATCHDOG_TIMEOUT'; $failureDetail = 'Administrative qualification watchdog expired.'; break }

            if (([Diagnostics.Stopwatch]::GetTimestamp() - $lastGuardCheck) -ge (5 * [Diagnostics.Stopwatch]::Frequency)) {
                $currentGuards = Get-HostDeviceGuard
                if ($currentGuards.decision.state -ne 'HOST_GUARD_OK') { $failureCode = 'HOST_GUARD_FAILURE'; $failureDetail = [string]$currentGuards.decision.reason; break }
                $busy = @(Get-R4B1C2CompetingHeavyProcesses -WrapperPid $PID -OwnedProcessIds @([int]$childPid))
                if ($busy.Count -gt 0) { $failureCode = 'HOST_GUARD_FAILURE'; $failureDetail = 'A competing OV1 heavy process appeared.'; break }
                $lastGuardCheck = [Diagnostics.Stopwatch]::GetTimestamp()
            }
            Start-Sleep -Milliseconds 200
        }

        if ($null -ne $failureCode) { Request-JobTermination -Reason $failureCode }
        if ($supervisor.IsComplete -and $null -eq $failureCode) {
            $exitedAtUtc = [DateTime]::UtcNow.ToString('o')
        }
        $latestSnapshot = Get-FinalSnapshot
        if ($null -ne $latestSnapshot) {
            $processRecord = @($latestSnapshot.processes | Where-Object { [uint32]$_.pid -eq [uint32]$childPid } | Select-Object -First 1)
            if ($processRecord.Count -eq 1) { $exitCode = $processRecord[0].exit_code; if ($processRecord[0].exit_utc) { $exitedAtUtc = [string]$processRecord[0].exit_utc } }
        }
        $elapsedSeconds = $stopwatch.Elapsed.TotalSeconds

        if ($null -eq $ready -and (Test-Path -LiteralPath $readyPath -PathType Leaf)) {
            if ((Get-Item -LiteralPath $readyPath).Length -gt 1048576) {
                $failureCode = 'PYTHON_IDENTITY_MISMATCH'; $failureDetail = 'Readiness artifact exceeded its bound.'
            } else {
                $ready = Get-Content -LiteralPath $readyPath -Raw | ConvertFrom-Json -ErrorAction Stop
                if (-not (Test-ReadinessShape $ready)) {
                    $failureCode = 'PYTHON_IDENTITY_MISMATCH'; $failureDetail = 'Readiness artifact schema is incomplete.'; $ready = $null
                } else {
                    $actualEnvironment = $ready.actual_thread_environment
                    $readinessAtUtc = [string]$ready.observed_at_utc
                    $environmentFailure = Test-ActualEnvironment $actualEnvironment
                    if ($environmentFailure -and $null -eq $failureCode) { $failureCode = $environmentFailure }
                }
            }
        }
        $progressRows = Get-ProgressRows
        if ($progressRows.Count -gt 0) {
            $expectedSequence = 0
            foreach ($row in $progressRows) {
                if ($row.attempt_id -cne $attemptId -or $row.launch_head -cne $ExpectedHead -or
                    [long]$row.pid -ne $childPid -or [long]$row.creation_filetime -ne [long]$supervisor.RootCreationFiletime -or
                    [int]$row.sequence -ne $expectedSequence) {
                    if ($null -eq $failureCode) { $failureCode = 'PROCESS_ACCOUNTING_INCOMPLETE'; $failureDetail = 'Progress identity or monotonicity was invalid.' }
                    break
                }
                $expectedSequence++
            }
        }
        if (Test-Path -LiteralPath $childResultPath -PathType Leaf) {
            if ((Get-Item -LiteralPath $childResultPath).Length -gt 1048576) { $failureCode = 'WORKLOAD_FAILED'; $failureDetail = 'Python workload result exceeded its fixed size bound.' }
            else {
                $workloadResult = Get-Content -LiteralPath $childResultPath -Raw | ConvertFrom-Json -ErrorAction Stop
                if ($null -eq $workloadResult.PSObject.Properties['schema'] -or
                    $null -eq $workloadResult.PSObject.Properties['result'] -or
                    $workloadResult.schema -cne 'ov1.r4b1c2.direct-python-resource-qualification-result.v1') {
                    $failureCode = 'WORKLOAD_FAILED'; $failureDetail = 'Python workload result schema is incomplete.'; $workloadResult = $null
                }
            }
        }
        if ($null -eq $ready -and $null -eq $failureCode) {
            $failureCode = if ($null -ne $exitCode -and $exitCode -ne 0) { 'PYTHON_STARTUP_FAILED' } else { 'PYTHON_READINESS_TIMEOUT' }
            $failureDetail = 'Python exited without durable DIRECT_PYTHON_READY evidence.'
        }
        if ($null -ne $workloadResult -and (Get-ObjectField $workloadResult 'result') -ne 'PASS' -and $null -eq $failureCode) {
            $failureCode = [string]$workloadResult.failure_code
            if (-not $failureCode) { $failureCode = 'WORKLOAD_FAILED' }
            $failureDetail = [string]$workloadResult.error_message
        }
        $hostGuardFinal = Get-HostDeviceGuard
        if ($hostGuardFinal.decision.state -ne 'HOST_GUARD_OK' -and $null -eq $failureCode) {
            $failureCode = 'HOST_GUARD_FAILURE'; $failureDetail = [string]$hostGuardFinal.decision.reason
        }
        if ($null -ne $latestSnapshot -and $latestSnapshot.job_active_processes -ne 0 -and $null -eq $failureCode) {
            $failureCode = 'PROCESS_ACCOUNTING_INCOMPLETE'; $failureDetail = 'Job remained active after bounded terminal wait.'
        }
        Add-LifecycleEvent -State 'DIRECT_PYTHON_TERMINAL_OBSERVED' -Details ([ordered]@{
            exit_code = $exitCode
            final_active_processes = if ($null -ne $latestSnapshot) { $latestSnapshot.job_active_processes } else { $null }
            terminal_failure_code = $failureCode
        })
    } catch {
        if ($null -eq $failureCode) { $failureCode = if ($childStarted) { 'PROCESS_ACCOUNTING_INCOMPLETE' } else { 'PYTHON_STARTUP_FAILED' } }
        if ($null -eq $failureDetail) { $failureDetail = $_.Exception.Message }
        if ($null -ne $supervisor -and -not $supervisor.IsComplete) { Request-JobTermination -Reason $failureCode }
        if ($null -ne $supervisor) { $latestSnapshot = Get-FinalSnapshot }
        $elapsedSeconds = $stopwatch.Elapsed.TotalSeconds
        if (Test-Path -LiteralPath $readyPath -PathType Leaf -and $null -eq $ready) {
            try { $ready = Get-Content -LiteralPath $readyPath -Raw | ConvertFrom-Json -ErrorAction Stop; $actualEnvironment = $ready.actual_thread_environment } catch { }
        }
        if (Test-Path -LiteralPath $childResultPath -PathType Leaf -and $null -eq $workloadResult) {
            try { $workloadResult = Get-Content -LiteralPath $childResultPath -Raw | ConvertFrom-Json -ErrorAction Stop } catch { }
        }
        try { $hostGuardFinal = Get-HostDeviceGuard } catch { }
    }

    if ($consumed) {
        if ($null -eq $resultPath -or [string]::IsNullOrWhiteSpace($resultPath)) { throw 'Consumed attempt lacks a terminal result path.' }
        $report = New-TerminalReport -Snapshot $latestSnapshot
        $report.evidence_durable = $true
        Add-LifecycleEvent -State 'TERMINAL_RESULT_BEING_WRITTEN' -Details ([ordered]@{ failure_code = $report.failure_code })
        $material = [ordered]@{}
        foreach ($path in @($persistentMarker, $readyPath, $progressPath, $lifecyclePath, $stdoutPath, $stderrPath, (Join-Path $attemptDirectory 'direct-python-workload-result.json'))) {
            if ($path -and (Test-Path -LiteralPath $path -PathType Leaf)) { $material[$path] = Get-FileSha256 -Path $path }
        }
        $report.material_artifact_sha256 = $material
        Write-JsonExclusive -Path $resultPath -Value $report
        $reportHash = Get-FileSha256 -Path $resultPath
        $hashPath = Join-Path $attemptDirectory 'terminal-result.sha256'
        Write-JsonExclusive -Path $hashPath -Value ([ordered]@{ sha256 = $reportHash; file = 'terminal-result.json' }) -MaximumBytes 4096
        Write-Output "DIRECT_PYTHON_QUALIFICATION=$($report.verdict)"
        Write-Output "ATTEMPT_ID=$attemptId"
        Write-Output "TERMINAL_RESULT=$resultPath"
        if ($report.verdict -ne 'PASS') { exit 2 }
    }
} catch {
    Write-Error -ErrorRecord $_
    exit 2
} finally {
    if ($null -ne $supervisor) { $supervisor.Dispose() }
    if ($pythonPathWasSet) { $env:PYTHONPATH = $oldPythonPath } else { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
}
