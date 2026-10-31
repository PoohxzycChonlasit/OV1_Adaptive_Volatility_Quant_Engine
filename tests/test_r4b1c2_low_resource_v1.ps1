param(
    [Parameter(Mandatory = $true)][Guid]$AttemptId,
    [Parameter(Mandatory = $true)][string]$ResultPath,
    [Parameter(Mandatory = $true)][string]$ConsumptionMarkerPath,
    [Parameter(Mandatory = $true)][string]$FailureEvidencePath
)

$ErrorActionPreference = 'Stop'
$repository = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$nativePath = Join-Path $repository 'tools\market_data\r4b1c2_resource_gap_native.cs'
$readinessModulePath = Join-Path $PSScriptRoot 'low_resource_v1_readiness.psm1'
Import-Module -Name $readinessModulePath -Force -ErrorAction Stop
$packageBaseHead = '2f0f20f1ff40767eb7bcc100ccb1a2cf008834fc'
function Get-OV1LowResourceRepositoryHead {
    param([Parameter(Mandatory = $true)][string]$RepositoryPath)
    $output = @(& git -C $RepositoryPath rev-parse --verify HEAD 2>$null)
    if ($LASTEXITCODE -ne 0 -or $output.Count -ne 1) {
        throw 'REPOSITORY_HEAD_UNAVAILABLE'
    }
    $head = ([string]$output[0]).Trim().ToLowerInvariant()
    if ($head -notmatch '\A[0-9a-f]{40,64}\z') { throw 'REPOSITORY_HEAD_INVALID' }
    return $head
}
$prelaunchHead = Get-OV1LowResourceRepositoryHead -RepositoryPath $repository
$attemptIdText = $AttemptId.ToString('D')
$threadNames = @(
    'OMP_NUM_THREADS',
    'OPENBLAS_NUM_THREADS',
    'MKL_NUM_THREADS',
    'NUMEXPR_NUM_THREADS',
    'BLIS_NUM_THREADS'
)
$startUtc = [DateTime]::UtcNow
$startMonotonicTicks = [Diagnostics.Stopwatch]::GetTimestamp()
$timer = [Diagnostics.Stopwatch]::StartNew()
$supervisor = $null
$stage = 'PRELAUNCH'
$failureCode = $null
$failureText = $null
$failureEvidenceDurable = $false
$resultDurable = $false
$attemptConsumed = $false
$readiness = $null
$readyAtUtc = $null
$exitAtUtc = $null
$rootPid = [uint32]0
$descendantPid = [uint32]0
$parentEnvironment = $null
$descendantEnvironment = $null
$probe = $null
$logicalProcessors = [uint32]0
$cpuRate = [uint32]0
$latest = $null
$final = $null
$runtimeSnapshots = [Collections.Generic.List[object]]::new()
$runtimeState = [pscustomobject]@{
    latest = $null
    snapshots = $runtimeSnapshots
    writerPid = [uint32]0
    sampleIndex = [long]0
    startMonotonicTicks = $startMonotonicTicks
    phaseStartedTicks = @{}
    terminationAttemptCount = 0
    terminationTrace = [Collections.Generic.List[object]]::new()
    terminationTraceErrors = [Collections.Generic.List[string]]::new()
}
$identityCache = @{}
$generatedScriptProvenance = $null
$terminationEvidence = $null
$getTerminationEvidence = $null
$hostExe = $null
$testRoot = Join-Path ([IO.Path]::GetTempPath()) ('ov1-low-resource-v1-' + [Guid]::NewGuid().ToString('N'))
$parentPath = Join-Path $testRoot 'parent.ps1'
$descendantPath = Join-Path $testRoot 'descendant.ps1'
$parentEnvironmentPath = Join-Path $testRoot 'parent-environment.json'
$descendantEnvironmentPath = Join-Path $testRoot 'descendant-environment.json'
$descendantPidPath = Join-Path $testRoot 'descendant.pid'
$writerStageTracePath = Join-Path $testRoot 'readiness-writer-stages.jsonl'
$parentLaunchTracePath = Join-Path $testRoot 'parent-launch-stages.jsonl'
$supervisorLifecycleTracePath = Join-Path $testRoot 'supervisor-lifecycle-stages.jsonl'
$rootStdoutPath = Join-Path $testRoot 'child.stdout.log'
$rootStderrPath = Join-Path $testRoot 'child.stderr.log'
$descendantStdoutPath = Join-Path $testRoot 'descendant.stdout.log'
$descendantStderrPath = Join-Path $testRoot 'descendant.stderr.log'
$localRoot = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'OV1')).TrimEnd('\') + '\'
$resolvedResult = [IO.Path]::GetFullPath($ResultPath)
$resolvedMarker = [IO.Path]::GetFullPath($ConsumptionMarkerPath)
$resolvedFailureEvidence = [IO.Path]::GetFullPath($FailureEvidencePath)
$implementationPaths = @(
    'src/ov1/market/normalize.py',
    'src/ov1/market/replay_spool.py',
    'tools/market_data/qualify_r4_replay.py',
    'tools/market_data/profile_r4b1c2_resource_gap009.py',
    'tools/market_data/r4b1c2_resource_gap_native.cs',
    'tools/market_data/run_r4b1c2_resource_gap.ps1',
    'tests/test_market_data_capture.py',
    'tests/test_r4b1c2_low_resource_v1.py',
    'tests/test_r4b1c2_low_resource_v1.ps1',
    'tests/low_resource_v1_readiness.psm1',
    'tests/test_r4b1c2_low_resource_v1_readiness.ps1',
    'tools/market_data/qualify_r4b1c2_package014.py',
    'tools/market_data/prepare_r4b1c2_package014.py'
)
$implementationHashes = [ordered]@{}
foreach ($relative in $implementationPaths) {
    $path = Join-Path $repository ($relative.Replace('/', '\'))
    $implementationHashes[$relative] = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
}
$identityLookup = {
    param([object]$ProcessRow)
    try {
        $filter = 'ProcessId = {0}' -f [uint32]$ProcessRow.pid
        $metadata = Get-CimInstance -ClassName Win32_Process -Filter $filter `
            -Property ProcessId, CreationDate, ExecutablePath, CommandLine -ErrorAction Stop |
            Select-Object -First 1
        if ($null -eq $metadata) {
            return [pscustomobject]@{ state = 'UNKNOWN'; error_code = 'PROCESS_NOT_FOUND' }
        }
        $creationDate = [DateTime]$metadata.CreationDate
        return [pscustomobject]@{
            state = 'OBSERVED'
            creation_filetime = [uint64]$creationDate.ToUniversalTime().ToFileTimeUtc()
            image_path = [string]$metadata.ExecutablePath
            command_line = [string]$metadata.CommandLine
        }
    } catch {
        $errorCode = if ($_.Exception -is [UnauthorizedAccessException] -or $_.Exception.HResult -eq -2147217405) {
            'ACCESS_DENIED'
        } else { 'CIM_QUERY_FAILED' }
        return [pscustomobject]@{ state = 'UNKNOWN'; error_code = $errorCode }
    }
}.GetNewClosure()

if (-not $resolvedResult.StartsWith($localRoot, [StringComparison]::OrdinalIgnoreCase) -or
    -not $resolvedMarker.StartsWith($localRoot, [StringComparison]::OrdinalIgnoreCase) -or
    -not $resolvedFailureEvidence.StartsWith($localRoot, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'CPU-control result, one-use marker, and failure evidence must stay under LOCALAPPDATA\OV1.'
}
$distinctArtifactPaths = @($resolvedResult, $resolvedMarker, $resolvedFailureEvidence) | Select-Object -Unique
if ($distinctArtifactPaths.Count -ne 3) {
    throw 'CPU-control result, marker, and failure evidence must have distinct paths.'
}
if ((Test-Path -LiteralPath $resolvedResult) -or (Test-Path -LiteralPath $resolvedMarker) -or
    (Test-Path -LiteralPath $resolvedFailureEvidence)) {
    throw 'CPU-control result, marker, or failure evidence already exists; this identity cannot be reused.'
}
foreach ($artifactPath in @($resolvedResult, $resolvedMarker, $resolvedFailureEvidence)) {
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($artifactPath)) | Out-Null
}
$markerSha256 = $null
$launchHead = $null
try {
try {
    $launchHead = Assert-OV1LowResourceLaunchHead -PrelaunchHead $prelaunchHead `
        -ObservedHead (Get-OV1LowResourceRepositoryHead -RepositoryPath $repository)
} catch {
    $failureCode = 'REPOSITORY_HEAD_CHANGED'
    $stage = 'PRELAUNCH_PROVENANCE'
    throw
}
$stage = 'CONSUMPTION_MARKER_WRITE'
# starting_head remains the Package014 base HEAD; launch_head is the observed code commit.
$markerPayload = [ordered]@{
    schema = 'ov1.r4b1c2.package014.qualification-consumption.v1'
    package_id = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-014'
    check_id = 'CPU_CONTROL_SYNTHETIC'
    starting_head = $packageBaseHead
    launch_head = $launchHead
    consumed_at_utc = [DateTime]::UtcNow.ToString('o')
    attempt_id = $attemptIdText
    qualification_script_sha256 = (Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash.ToLowerInvariant()
    implementation_file_sha256 = $implementationHashes
    automatic_retry = $false
    retry_permitted = $false
}
$markerBytes = [Text.UTF8Encoding]::new($false).GetBytes(($markerPayload | ConvertTo-Json -Depth 6) + "`n")
$launchHead = Assert-OV1LowResourceLaunchHead -PrelaunchHead $prelaunchHead `
    -ObservedHead (Get-OV1LowResourceRepositoryHead -RepositoryPath $repository)
$markerStream = [IO.File]::Open($resolvedMarker, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
$attemptConsumed = $true
try {
    $markerStream.Write($markerBytes, 0, $markerBytes.Length)
    $markerStream.Flush($true)
} finally { $markerStream.Dispose() }
$markerSha256 = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($markerBytes)).ToLowerInvariant()

    $stage = 'PLATFORM_CHECK'
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
        $failureCode = 'CPU_POLICY_FAILURE'
        throw 'LOW_RESOURCE_V1 native CPU control is Windows-only.'
    }
    $stage = 'NATIVE_POLICY_VALIDATION'
    Add-Type -Path $nativePath -ErrorAction Stop
    [void][IO.Directory]::CreateDirectory($testRoot)

    $logicalProcessors = [Ov1R4B1C2Native]::LogicalProcessorCount()
    $cpuRate = [Ov1R4B1C2Native]::CpuRateBasisPointsForOneLogicalCore($logicalProcessors)
    $probe = [Ov1R4B1C2Native]::ValidateLowResourcePolicy($logicalProcessors, $cpuRate)
    if (-not $probe.cpu_control_configured_and_queried -or
        -not $probe.process_priority_configured_for_child -or
        $probe.resource_profile_id -cne 'LOW_RESOURCE_V1' -or
        $probe.logical_processor_count -ne $logicalProcessors -or
        $probe.cpu_rate_basis_points -ne $cpuRate -or
        $probe.cpu_rate_control_flags -ne 5 -or
        $probe.process_priority_class -ne 16384 -or
        $probe.process_priority_name -cne 'BELOW_NORMAL') {
        $failureCode = 'CPU_POLICY_FAILURE'
        throw 'The empty Job Object policy did not match LOW_RESOURCE_V1.'
    }

    $stage = 'SYNTHETIC_SCRIPT_SETUP'
    @'
$writerStageTracePath = [string]$args[3]
$writerAttemptId = if ($args.Count -gt 4 -and -not [string]::IsNullOrWhiteSpace([string]$args[4])) { [string]$args[4] } else { 'UNKNOWN' }
function Write-WriterStage {
    param(
        [Parameter(Mandatory = $true)][string]$Stage,
        [Parameter()][AllowNull()][object]$Failure
    )
    $timestampUtc = [DateTime]::UtcNow.ToString('o')
    $monotonicTicks = [Diagnostics.Stopwatch]::GetTimestamp()
    $monotonicFrequency = [Diagnostics.Stopwatch]::Frequency
    $errorType = $null
    $errorId = $null
    $errorCategory = $null
    if ($null -ne $Failure) {
        $errorType = $Failure.Exception.GetType().FullName
        $errorId = [string]$Failure.FullyQualifiedErrorId
        $errorCategory = [string]$Failure.CategoryInfo.Category
        $errorId = [regex]::Replace($errorId, '(?i)(--?(?:token|secret|password|passwd|api[-_]?key|access[-_]?key|client[-_]?secret|authorization|credential)(?:\s*=\s*|\s+))("[^"]*"|''[^'']*''|\S+)', '$1<REDACTED>')
        if ($errorType.Length -gt 128) { $errorType = $errorType.Substring(0, 128) }
        if ($errorId.Length -gt 128) { $errorId = $errorId.Substring(0, 128) }
        if ($errorCategory.Length -gt 64) { $errorCategory = $errorCategory.Substring(0, 64) }
    }
    $record = [ordered]@{
        writer_pid = [uint32]$PID
        attempt_id = $writerAttemptId
        role = 'READINESS_WRITER'
        timestamp_utc = $timestampUtc
        monotonic_clock = 'STOPWATCH'
        monotonic_timestamp_ticks = $monotonicTicks
        monotonic_frequency = $monotonicFrequency
        stage = $Stage
        error_type = $errorType
        error_id = $errorId
        error_category = $errorCategory
    }
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes((ConvertTo-Json -InputObject $record -Compress) + "`n")
    $stream = [IO.File]::Open($writerStageTracePath, [IO.FileMode]::Append, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try {
        if (($stream.Length + $bytes.LongLength) -gt 8192) { throw [IO.InvalidDataException]::new('WRITER_STAGE_TRACE_LIMIT') }
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
    } finally { $stream.Dispose() }
}
try {
    Write-WriterStage -Stage 'WRITER_PROCESS_ENTERED'
    $environmentPath = [string]$args[0]
    $duration = [double]::Parse([string]$args[1], [Globalization.CultureInfo]::InvariantCulture)
    $modulePath = [string]$args[2]
    $writerAttemptId = [Guid]::Parse($writerAttemptId).ToString('D')
    $names = @('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'BLIS_NUM_THREADS')
    $values = [ordered]@{}
    foreach ($name in $names) { $values[$name] = [Environment]::GetEnvironmentVariable($name) }
    Write-WriterStage -Stage 'ARGUMENTS_PARSED'
    Write-WriterStage -Stage 'ENVIRONMENT_READ'
    Import-Module -Name $modulePath -Force -ErrorAction Stop
    $process = Get-Process -Id $PID -ErrorAction Stop
    $priority = if ($process.PriorityClass -eq [Diagnostics.ProcessPriorityClass]::BelowNormal) { 'BELOW_NORMAL' } else { $process.PriorityClass.ToString().ToUpperInvariant() }
    Write-WriterStage -Stage 'PRIORITY_READ'
    Write-WriterStage -Stage 'PUBLICATION_STARTED'
    Write-OV1LowResourceAtomicJson -Path $environmentPath -Value ([ordered]@{
        pid = [uint32]$PID
        attempt_id = $writerAttemptId
        role = 'READINESS_WRITER'
        thread_environment = $values
        priority_class = $priority
        published_at_utc = [DateTime]::UtcNow.ToString('o')
    }) -MaxBytes 8192
    Write-WriterStage -Stage 'PUBLICATION_SUCCEEDED'
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $value = [double]0
    while ($clock.Elapsed.TotalSeconds -lt $duration) { $value += [Math]::Sqrt($clock.ElapsedTicks + 1) }
} catch {
    try { Write-WriterStage -Stage 'WRITER_EXCEPTION' -Failure $_ } catch { }
    throw
} finally {
    try { Write-WriterStage -Stage 'WRITER_EXITING' } catch { }
}
'@ | Set-Content -LiteralPath $descendantPath -Encoding utf8
    @'
$hostExe = $args[0]
$descendantScript = $args[1]
$parentEnvironmentPath = $args[2]
$descendantPidPath = $args[3]
$descendantEnvironmentPath = $args[4]
$modulePath = $args[5]
$descendantStdoutPath = $args[6]
$descendantStderrPath = $args[7]
$writerStageTracePath = $args[8]
$writerAttemptId = $args[9]
$parentLaunchTracePath = $args[10]
$names = @('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'BLIS_NUM_THREADS')
$values = [ordered]@{}
foreach ($name in $names) { $values[$name] = [Environment]::GetEnvironmentVariable($name) }
Import-Module -Name $modulePath -Force -ErrorAction Stop
$process = Get-Process -Id $PID -ErrorAction Stop
$priority = if ($process.PriorityClass -eq [Diagnostics.ProcessPriorityClass]::BelowNormal) { 'BELOW_NORMAL' } else { $process.PriorityClass.ToString().ToUpperInvariant() }
Write-OV1LowResourceAtomicJson -Path $parentEnvironmentPath -Value ([ordered]@{
    pid = [uint32]$PID
    attempt_id = $writerAttemptId
    role = 'SUPERVISOR_ROOT'
    thread_environment = $values
    priority_class = $priority
    published_at_utc = [DateTime]::UtcNow.ToString('o')
}) -MaxBytes 8192
$descendantArguments = @(
    '-NoProfile', '-NonInteractive', '-File', $descendantScript,
    $descendantEnvironmentPath, '8.0', $modulePath, $writerStageTracePath, $writerAttemptId
) | ForEach-Object { '"' + ([string]$_).Replace('"', '\"') + '"' }
$argumentLine = $descendantArguments -join ' '
Write-OV1LowResourceParentLaunchStage -Path $parentLaunchTracePath -AttemptId $writerAttemptId `
    -Stage 'PARENT_CHILD_LAUNCH_STARTED' -ParentPid ([uint32]$PID)
try {
    $descendant = Start-Process -FilePath $hostExe -ArgumentList $argumentLine -PassThru -NoNewWindow `
        -RedirectStandardOutput $descendantStdoutPath -RedirectStandardError $descendantStderrPath
} catch {
    Write-OV1LowResourceParentLaunchStage -Path $parentLaunchTracePath -AttemptId $writerAttemptId `
        -Stage 'PARENT_LAUNCH_EXCEPTION' -ParentPid ([uint32]$PID) -Failure $_
    throw
}
$launchReturnedTicks = [Diagnostics.Stopwatch]::GetTimestamp()
$launchReturnedUtc = [DateTime]::UtcNow.ToString('o')
$launchReturnedFrequency = [Diagnostics.Stopwatch]::Frequency
$returnedWriterPid = [uint32]$descendant.Id
$pidObservedTicks = [Diagnostics.Stopwatch]::GetTimestamp()
$pidObservedUtc = [DateTime]::UtcNow.ToString('o')
$pidObservedFrequency = [Diagnostics.Stopwatch]::Frequency
Write-OV1LowResourceParentLaunchStage -Path $parentLaunchTracePath -AttemptId $writerAttemptId `
    -Stage 'PARENT_CHILD_LAUNCH_RETURNED' -ParentPid ([uint32]$PID) `
    -TimestampUtc $launchReturnedUtc -MonotonicTimestampTicks $launchReturnedTicks `
    -MonotonicFrequency $launchReturnedFrequency
Write-OV1LowResourceParentLaunchStage -Path $parentLaunchTracePath -AttemptId $writerAttemptId `
    -Stage 'PARENT_CHILD_PID_OBSERVED' -ParentPid ([uint32]$PID) -ReturnedChildPid $returnedWriterPid `
    -TimestampUtc $pidObservedUtc -MonotonicTimestampTicks $pidObservedTicks `
    -MonotonicFrequency $pidObservedFrequency
Write-OV1LowResourceParentLaunchStage -Path $parentLaunchTracePath -AttemptId $writerAttemptId `
    -Stage 'PID_PUBLICATION_STARTED' -ParentPid ([uint32]$PID) -ReturnedChildPid $returnedWriterPid
try {
    Write-OV1LowResourceAtomicText -Path $descendantPidPath -Text ([string]$returnedWriterPid) -MaxBytes 32
} catch {
    Write-OV1LowResourceParentLaunchStage -Path $parentLaunchTracePath -AttemptId $writerAttemptId `
        -Stage 'PID_PUBLICATION_EXCEPTION' -ParentPid ([uint32]$PID) -ReturnedChildPid $returnedWriterPid -Failure $_
    throw
}
Write-OV1LowResourceParentLaunchStage -Path $parentLaunchTracePath -AttemptId $writerAttemptId `
    -Stage 'PID_PUBLICATION_SUCCEEDED' -ParentPid ([uint32]$PID) -ReturnedChildPid $returnedWriterPid
$descendant.Dispose()
$clock = [Diagnostics.Stopwatch]::StartNew()
$value = [double]0
while ($clock.Elapsed.TotalSeconds -lt 0.55) { $value += [Math]::Sqrt($clock.ElapsedTicks + 1) }
'@ | Set-Content -LiteralPath $parentPath -Encoding utf8

    $scriptGenerationUtc = [DateTime]::UtcNow.ToString('o')
    $templateSourcePath = 'tests/test_r4b1c2_low_resource_v1.ps1'
    $generatedScriptProvenance = [ordered]@{
        attempt_id = $attemptIdText
        generation_timestamp_utc = $scriptGenerationUtc
        parent = [ordered]@{
            intended_role = 'SUPERVISOR_ROOT'
            generated_script_sha256 = (Get-FileHash -LiteralPath $parentPath -Algorithm SHA256).Hash.ToLowerInvariant()
            template_source_path = $templateSourcePath
            template_source_sha256 = $implementationHashes[$templateSourcePath]
        }
        readiness_writer = [ordered]@{
            intended_role = 'READINESS_WRITER'
            generated_script_sha256 = (Get-FileHash -LiteralPath $descendantPath -Algorithm SHA256).Hash.ToLowerInvariant()
            template_source_path = $templateSourcePath
            template_source_sha256 = $implementationHashes[$templateSourcePath]
        }
    }

    $hostExe = (Get-Process -Id $PID).Path
    $parentArgs = @(
        '-NoProfile', '-NonInteractive', '-File', $parentPath,
        $hostExe, $descendantPath, $parentEnvironmentPath, $descendantPidPath,
        $descendantEnvironmentPath, $readinessModulePath, $descendantStdoutPath, $descendantStderrPath,
        $writerStageTracePath, $attemptIdText, $parentLaunchTracePath
    )
    $argumentLine = ($parentArgs | ForEach-Object { '"' + ([string]$_).Replace('"', '\"') + '"' }) -join ' '
    $stage = 'SUPERVISOR_START'
    $supervisor = [Ov1R4B1C2Native]::Start(
        $hostExe,
        $argumentLine,
        $testRoot,
        $rootStdoutPath,
        $rootStderrPath,
        [uint32]$PID,
        $logicalProcessors,
        $cpuRate
    )
    $rootPid = [uint32]$supervisor.RootPid
    $takeSnapshot = {
        param([string]$Phase)
        $snapshot = $supervisor.Snapshot($Phase)
        $runtimeState.sampleIndex++
        $sampleTicks = [long]0
        $sampleFrequency = [long]0
        $hasMonotonicSample = $null -ne $snapshot.PSObject.Properties['monotonic_timestamp_ticks'] -and
            $null -ne $snapshot.PSObject.Properties['monotonic_frequency'] -and
            [long]::TryParse([string]$snapshot.monotonic_timestamp_ticks, [ref]$sampleTicks) -and
            [long]::TryParse([string]$snapshot.monotonic_frequency, [ref]$sampleFrequency) -and
            $sampleTicks -gt 0 -and $sampleFrequency -gt 0
        if ($hasMonotonicSample) {
            if (-not $runtimeState.phaseStartedTicks.ContainsKey($Phase)) {
                $runtimeState.phaseStartedTicks[$Phase] = $sampleTicks
            }
            $phaseStartedTicks = [long]$runtimeState.phaseStartedTicks[$Phase]
            $monotonicElapsedMs = if ($sampleTicks -ge $runtimeState.startMonotonicTicks) {
                [Math]::Round(([double]($sampleTicks - $runtimeState.startMonotonicTicks) * 1000.0) / $sampleFrequency, 3)
            } else { $null }
            $phaseElapsedMs = if ($sampleTicks -ge $phaseStartedTicks) {
                [Math]::Round(([double]($sampleTicks - $phaseStartedTicks) * 1000.0) / $sampleFrequency, 3)
            } else { $null }
        } else {
            $monotonicElapsedMs = $null
            $phaseElapsedMs = $null
        }
        $snapshot | Add-Member -MemberType NoteProperty -Name sample_index -Value $runtimeState.sampleIndex -Force
        $snapshot | Add-Member -MemberType NoteProperty -Name monotonic_elapsed_ms -Value $monotonicElapsedMs -Force
        $snapshot | Add-Member -MemberType NoteProperty -Name phase -Value $Phase -Force
        $snapshot | Add-Member -MemberType NoteProperty -Name phase_elapsed_ms -Value $phaseElapsedMs -Force
        [void](Add-OV1LowResourceProcessIdentity -Snapshot $snapshot -IdentityCache $identityCache -Lookup $identityLookup)
        [void](Set-OV1LowResourceProcessRoles `
            -Snapshot $snapshot -RootPid $rootPid -WriterPid $runtimeState.writerPid `
            -ExpectedExecutable $hostExe -ParentScriptPath $parentPath -WriterScriptPath $descendantPath)
        return $snapshot
    }.GetNewClosure()
    $writerIsAlive = {
        param([uint32]$WriterPid)
        $process = Get-Process -Id $WriterPid -ErrorAction SilentlyContinue
        if ($null -eq $process) { return $false }
        $process.Dispose()
        return $true
    }.GetNewClosure()
    $writeTerminationStage = {
        param([string]$Stage, [int]$TerminationAttempt, [uint32]$ExitCode)
        try {
            $sequence = $runtimeState.terminationTrace.Count + 1
            $record = New-OV1LowResourceSupervisorLifecycleStageRecord `
                -AttemptId $attemptIdText -Stage $Stage -Sequence $sequence `
                -TerminationAttempt $TerminationAttempt -ExitCode $ExitCode
            $runtimeState.terminationTrace.Add($record)
            try {
                [void](Write-OV1LowResourceSupervisorLifecycleStage `
                    -Path $supervisorLifecycleTracePath -Record $record)
            } catch {
                $runtimeState.terminationTraceErrors.Add('LIFECYCLE_TRACE_WRITE_FAILED')
            }
        } catch {
            $runtimeState.terminationTraceErrors.Add('LIFECYCLE_TRACE_RECORD_FAILED')
        }
    }.GetNewClosure()
    $terminateJob = {
        param([uint32]$ExitCode)
        $runtimeState.terminationAttemptCount++
        $terminationAttempt = [int]$runtimeState.terminationAttemptCount
        & $writeTerminationStage 'JOB_TERMINATION_REQUESTED' $terminationAttempt $ExitCode
        $supervisor.Terminate($ExitCode)
        & $writeTerminationStage 'JOB_TERMINATION_COMPLETED' $terminationAttempt $ExitCode
    }.GetNewClosure()
    $getTerminationEvidence = {
        $diskTrace = Read-OV1LowResourceSupervisorLifecycleTrace `
            -Path $supervisorLifecycleTracePath -AttemptId $attemptIdText
        $records = if ($runtimeState.terminationTrace.Count -gt 0) {
            @($runtimeState.terminationTrace.ToArray())
        } else { @($diskTrace.records) }
        $state = if ($runtimeState.terminationTraceErrors.Count -gt 0) {
            'WRITE_FAILED'
        } else { [string]$diskTrace.state }
        [pscustomobject]@{
            state = $state
            records = $records
            errors = @($runtimeState.terminationTraceErrors | Select-Object -First 4)
        }
    }.GetNewClosure()

    $sawBothMembers = $false
    $sawRootExitedWithDescendantActive = $false
    $latest = $null
    $stage = 'DESCENDANT_READINESS'
    $observe = {
        $snapshot = & $takeSnapshot 'LOW_RESOURCE_CPU_CONTROL_READINESS'
        $runtimeState.latest = $snapshot
        if ($runtimeState.snapshots.Count -ge 24) { $runtimeState.snapshots.RemoveAt(0) }
        $runtimeState.snapshots.Add($snapshot)
        [pscustomobject]@{
            snapshot = $snapshot
        }
    }.GetNewClosure()
    $readinessTimeoutMs = 1500
    $readiness = Wait-OV1LowResourceReadiness `
        -Path $descendantEnvironmentPath -RootPid $rootPid `
        -ExpectedLogicalProcessorCount $logicalProcessors -ExpectedCpuRate $cpuRate `
        -ThreadNames $threadNames -Observe $observe -TimeoutMilliseconds $readinessTimeoutMs -PollIntervalMilliseconds 25 `
        -WriterPidPath $descendantPidPath -WriterStageTracePath $writerStageTracePath `
        -ParentLaunchTracePath $parentLaunchTracePath -AttemptId $attemptIdText -WriterIsAlive $writerIsAlive
    $latest = $runtimeState.latest
    $descendantPid = [uint32]$readiness.descendant_pid
    $runtimeState.writerPid = $descendantPid
    foreach ($snapshot in $runtimeState.snapshots) {
        [void](Set-OV1LowResourceProcessRoles `
            -Snapshot $snapshot -RootPid $rootPid -WriterPid $descendantPid `
            -ExpectedExecutable $hostExe -ParentScriptPath $parentPath -WriterScriptPath $descendantPath)
    }
    if ($readiness.state -ne 'DESCENDANT_READY') {
        $failureCode = $readiness.failure_code
        $stage = $readiness.stage
        throw "Synthetic descendant readiness failed: $($readiness.failure_code): $($readiness.detail)"
    }
    $readyAtUtc = [DateTime]::UtcNow.ToString('o')

    $deadline = [Diagnostics.Stopwatch]::GetTimestamp() + [long]([Diagnostics.Stopwatch]::Frequency * 7.5)
    while ([Diagnostics.Stopwatch]::GetTimestamp() -lt $deadline) {
        $latest = & $takeSnapshot 'LOW_RESOURCE_CPU_CONTROL_SYNTHETIC'
        $runtimeState.latest = $latest
        if ($runtimeState.snapshots.Count -ge 24) { $runtimeState.snapshots.RemoveAt(0) }
        $runtimeState.snapshots.Add($latest)
        if ($latest.resource_profile_id -cne 'LOW_RESOURCE_V1' -or
            $latest.logical_processor_count -ne $logicalProcessors -or
            $latest.cpu_rate_control_flags -ne 5 -or
            $latest.cpu_rate_basis_points -ne $cpuRate -or
            $latest.process_priority_class -ne 16384 -or
            $latest.process_priority_name -cne 'BELOW_NORMAL') {
            $failureCode = if ($latest.cpu_rate_basis_points -ne $cpuRate -or $latest.cpu_rate_control_flags -ne 5) { 'CPU_POLICY_FAILURE' } else { 'PRIORITY_MISMATCH' }
            $stage = $failureCode
            throw 'Running Job Object CPU/priority policy differs from the package-bound profile.'
        }
        if ($latest.job_total_processes -ge 2) {
            $sawBothMembers = $true
            $root = $latest.processes | Where-Object { $_.pid -eq $supervisor.RootPid } | Select-Object -First 1
            $descendant = $latest.processes | Where-Object { $_.pid -eq $descendantPid } | Select-Object -First 1
            if ($null -ne $root -and $null -ne $descendant -and
                $root.exit_filetime -gt 0 -and $descendant.exit_filetime -eq 0) {
                $sawRootExitedWithDescendantActive = $true
                break
            }
        }
        if ($latest.job_active_processes -eq 0) { break }
        Start-Sleep -Milliseconds 25
    }
    if (-not $sawBothMembers -or -not $sawRootExitedWithDescendantActive) {
        $failureCode = 'JOB_CONTAINMENT_FAILURE'
        $stage = 'JOB_CONTAINMENT_FAILURE'
        throw 'Synthetic root/descendant containment lifetime was not observed.'
    }

    $parentValidation = Test-OV1LowResourceReadinessArtifact -Path $parentEnvironmentPath -ExpectedPid $rootPid -ThreadNames $threadNames
    if ($parentValidation.state -ne 'DESCENDANT_READY') {
        $failureCode = $parentValidation.state
        $stage = $parentValidation.state
        throw "Root environment verification failed: $($parentValidation.state): $($parentValidation.detail)"
    }
    $parentEnvironment = $parentValidation.artifact
    $descendantEnvironment = $readiness.artifact
    if ([uint32]$parentEnvironment.pid -ne $supervisor.RootPid -or
        [uint32]$descendantEnvironment.pid -ne $descendantPid) {
        $failureCode = 'JOB_CONTAINMENT_FAILURE'
        $stage = 'JOB_CONTAINMENT_FAILURE'
        throw 'Synthetic process environment evidence is not bound to retained process identities.'
    }
    $actualWriterEnvironmentEvidence = New-OV1LowResourceActualWriterEnvironmentEvidence `
        -Artifact $descendantEnvironment -ExpectedWriterPid $descendantPid `
        -ExpectedAttemptId $attemptIdText -WriterPidSource $readiness.writer_pid_source

    $stage = 'JOB_TERMINATION_AND_ACCOUNTING'
    & $terminateJob ([uint32]125)
    $final = $null
    while ($timer.Elapsed.TotalSeconds -lt 9.5) {
        $final = & $takeSnapshot 'LOW_RESOURCE_CPU_CONTROL_TERMINAL'
        if ($final.job_active_processes -eq 0 -and $supervisor.IsComplete) { break }
        Start-Sleep -Milliseconds 25
    }
    if ($null -eq $final -or $timer.Elapsed.TotalSeconds -ge 10 -or
        -not $final.complete -or $final.job_active_processes -ne 0 -or
        $final.job_total_processes -lt 2 -or $final.processes.Count -ne $final.job_total_processes) {
        $failureCode = 'SUPERVISOR_FAILURE'
        throw 'Synthetic process accounting did not close within the 10-second bound.'
    }
    $rootFinal = $final.processes | Where-Object { $_.pid -eq $supervisor.RootPid } | Select-Object -First 1
    $descendantFinal = $final.processes | Where-Object { $_.pid -eq $descendantPid } | Select-Object -First 1
    foreach ($row in $final.processes) {
        if (-not $row.metrics_complete -or $row.creation_filetime -le 0 -or
            $row.exit_filetime -le 0 -or $row.priority_class -ne 16384) {
            $failureCode = if ($row.priority_class -ne 16384) { 'PRIORITY_MISMATCH' } else { 'SUPERVISOR_FAILURE' }
            throw "Synthetic process evidence is incomplete for PID $($row.pid)."
        }
    }
    if ($null -eq $rootFinal -or $null -eq $descendantFinal -or
        $rootFinal.exit_code -ne 0 -or $descendantFinal.exit_code -ne 125 -or
        $descendantFinal.parent_pid -ne $supervisor.RootPid) {
        $failureCode = 'JOB_CONTAINMENT_FAILURE'
        throw 'Synthetic termination result or retained parent/descendant identity differs.'
    }
    $allBelowNormal = @($final.processes | Where-Object { $_.priority_class -ne 16384 }).Count -eq 0
    if (-not $allBelowNormal) { $failureCode = 'PRIORITY_MISMATCH'; throw 'A retained process was not BELOW_NORMAL.' }
    $runtimeState.latest = $final
    if ($runtimeState.snapshots.Count -ge 24) { $runtimeState.snapshots.RemoveAt(0) }
    $runtimeState.snapshots.Add($final)
    $timer.Stop()
    if ($timer.Elapsed.TotalSeconds -ge 10) { $failureCode = 'SUPERVISOR_FAILURE'; throw 'CPU-control synthetic exceeded 10 seconds.' }
    $exitAtUtc = [DateTime]::UtcNow.ToString('o')
    $writerStageTrace = Read-OV1LowResourceWriterStageTrace `
        -Path $writerStageTracePath -ExpectedAttemptId $attemptIdText -MaxBytes 8192
    $writerFinalStages = @($writerStageTrace.records | Where-Object { [uint32]$_.writer_pid -eq $descendantPid })
    $readiness.writer_stage_trace_state = $writerStageTrace.state
    $readiness.writer_stage_trace = $writerFinalStages
    $readiness.writer_stage_if_known = if ($writerFinalStages.Count -gt 0) { [string]$writerFinalStages[$writerFinalStages.Count - 1].stage } else { $null }
    $terminationEvidence = & $getTerminationEvidence

    $result = [ordered]@{
        result = 'PASS'
        check = 'CPU_CONTROL_SYNTHETIC'
        attempt_id = $attemptIdText
        attempt_consumed = $attemptConsumed
        starting_head = $packageBaseHead
        launch_head = $launchHead
        automatic_retry = $false
        retry_permitted = $false
        result_path = $resolvedResult
        started_at_utc = $startUtc.ToString('o')
        ready_at_utc = $readyAtUtc
        exited_at_utc = $exitAtUtc
        elapsed_seconds = [Math]::Round($timer.Elapsed.TotalSeconds, 6)
        root_pid = [uint32]$supervisor.RootPid
        descendant_pid = [uint32]$descendantPid
        descendant_readiness_state = $readiness.state
        descendant_readiness_failure_code = $readiness.failure_code
        descendant_readiness_terminal_reason = $readiness.terminal_reason
        descendant_readiness_stages = $readiness.stages
        expected_writer_role = $readiness.expected_writer_role
        expected_writer_pid = [uint32]$readiness.expected_writer_pid
        writer_pid_source = $readiness.writer_pid_source
        parent_returned_pid = $readiness.parent_returned_pid
        pid_file_present = $readiness.pid_file_present
        pid_file_value = $readiness.pid_file_value
        pid_file_read_time = $readiness.pid_file_read_time
        writer_stage_trace_state = $readiness.writer_stage_trace_state
        writer_stage_trace = @($readiness.writer_stage_trace)
        writer_stage_if_known = $readiness.writer_stage_if_known
        parent_launch_trace_state = $readiness.parent_launch_trace_state
        parent_launch_trace = @($readiness.parent_launch_trace)
        parent_launch_stage_if_known = $readiness.parent_launch_stage_if_known
        parent_returned_child_pid = $readiness.parent_returned_child_pid
        poll_trace = @($readiness.poll_trace)
        poll_trace_max_records = $readiness.poll_trace_max_records
        poll_trace_max_bytes = $readiness.poll_trace_max_bytes
        poll_trace_truncated = $readiness.poll_trace_truncated
        readiness_timeout_milliseconds = $readiness.readiness_timeout_milliseconds
        readiness_timeout_status = 'UNQUALIFIED_TEST_BOUND'
        generated_script_provenance = $generatedScriptProvenance
        descendant_job_member_active_before_ready = $readiness.descendant_job_member_active
        root_created_suspended_assigned_before_resume = $true
        logical_processor_count = [uint32]$logicalProcessors
        cpu_rate_basis_points = [uint32]$cpuRate
        cpu_rate_fraction_of_host = [Math]::Round([double]$cpuRate / 10000.0, 6)
        effective_cpu_budget_cores = [Math]::Round(([double]$cpuRate * [double]$logicalProcessors) / 10000.0, 6)
        one_logical_core_equivalent_not_exceeded = ([long]$cpuRate * [long]$logicalProcessors -le 10000)
        cpu_rate_control_flags = [uint32]$final.cpu_rate_control_flags
        cpu_control_configured_and_queried = [bool]$probe.cpu_control_configured_and_queried
        cpu_hard_cap_enabled = ([uint32]$final.cpu_rate_control_flags -eq 5)
        priority_class = 'BELOW_NORMAL'
        process_priority_class = [uint32]$final.process_priority_class
        process_priority_configured_for_child = [bool]$final.process_priority_configured_for_child
        all_retained_processes_below_normal = $allBelowNormal
        parent_descendant_in_same_job = $sawBothMembers -and $rootFinal.pid -eq $supervisor.RootPid -and
            $descendantFinal.parent_pid -eq $rootFinal.pid -and $final.job_total_processes -ge 2 -and
            $final.processes.Count -eq $final.job_total_processes
        root_job_membership_verified = $null -ne $rootFinal
        descendant_job_membership_verified = $null -ne $descendantFinal -and $descendantFinal.parent_pid -eq $rootFinal.pid
        configured_thread_policy = $probe.child_thread_environment
        actual_writer_environment = $actualWriterEnvironmentEvidence.actual_writer_environment
        actual_writer_environment_binding = $actualWriterEnvironmentEvidence.actual_writer_environment_binding
        root_environment_pid = [uint32]$parentEnvironment.pid
        descendant_environment_pid = [uint32]$descendantEnvironment.pid
        descendant_parent_pid = [uint32]$descendantFinal.parent_pid
        job_total_processes = [uint32]$final.job_total_processes
        retained_process_count = [int]$final.processes.Count
        final_active_processes = [uint32]$final.job_active_processes
        process_accounting_closed = $final.complete -and $final.job_active_processes -eq 0
        consumption_marker_sha256 = $markerSha256
        root_exit_code = $rootFinal.exit_code
        root_exit_filetime = $rootFinal.exit_filetime
        descendant_exit_filetime = $descendantFinal.exit_filetime
        child_exit_code = $rootFinal.exit_code
        descendant_exit_code = $descendantFinal.exit_code
        forced_job_termination_exit_code = 125
        supervisor_lifecycle_trace_state = $terminationEvidence.state
        supervisor_lifecycle_trace = @($terminationEvidence.records | Select-Object -First 8)
        supervisor_lifecycle_trace_errors = @($terminationEvidence.errors | Select-Object -First 4)
        observed_job_membership_snapshots = @($runtimeSnapshots.ToArray() | Select-Object -Last 24 | ForEach-Object {
            ConvertTo-OV1LowResourceCompactSnapshot -Snapshot $_
        })
        terminal_snapshot = ConvertTo-OV1LowResourceCompactSnapshot -Snapshot $final
    }
    $stage = 'DURABLE_RESULT_WRITE'
    Write-OV1LowResourceAtomicJson -Path $resolvedResult -Value $result -MaxBytes 131072
    $resultDurable = $true
    $result | ConvertTo-Json -Depth 8
} catch {
    $caught = $_
    if ($null -eq $failureText) { $failureText = $caught.Exception.ToString() }
    if ($attemptConsumed -and $null -eq $markerSha256 -and (Test-Path -LiteralPath $resolvedMarker -PathType Leaf)) {
        try { $markerSha256 = (Get-FileHash -LiteralPath $resolvedMarker -Algorithm SHA256).Hash.ToLowerInvariant() } catch { }
    }
    if ([string]::IsNullOrWhiteSpace($failureCode)) {
        $failureCode = if ($stage -like '*POLICY*' -or $stage -like '*CPU*') { 'CPU_POLICY_FAILURE' } else { 'SUPERVISOR_FAILURE' }
    }
    if ($descendantPid -eq 0 -and [IO.File]::Exists($descendantPidPath)) {
        $rawFailurePid = if (([IO.FileInfo]::new($descendantPidPath)).Length -le 32) {
            [IO.File]::ReadAllText($descendantPidPath, [Text.UTF8Encoding]::new($false))
        } else { '' }
        $parsedFailurePid = [uint32]0
        if ([uint32]::TryParse($rawFailurePid, [ref]$parsedFailurePid)) { $descendantPid = $parsedFailurePid }
    }
    $runtimeState.writerPid = $descendantPid
    if ($null -ne $supervisor) {
        try {
            $latest = & $takeSnapshot 'LOW_RESOURCE_CPU_CONTROL_FAILURE_BEFORE_TERMINATION'
            $runtimeState.latest = $latest
            if ($runtimeState.snapshots.Count -ge 24) { $runtimeState.snapshots.RemoveAt(0) }
            $runtimeState.snapshots.Add($latest)
            if ($latest.job_active_processes -gt 0) { & $terminateJob ([uint32]125) }
            $closeTimer = [Diagnostics.Stopwatch]::StartNew()
            while ($closeTimer.Elapsed.TotalMilliseconds -lt 1500) {
                $latest = & $takeSnapshot 'LOW_RESOURCE_CPU_CONTROL_FAILURE_TERMINAL'
                $runtimeState.latest = $latest
                if ($runtimeState.snapshots.Count -ge 24) { $runtimeState.snapshots.RemoveAt(0) }
                $runtimeState.snapshots.Add($latest)
                if ($latest.job_active_processes -eq 0 -and $supervisor.IsComplete) { break }
                Start-Sleep -Milliseconds 25
            }
            $exitAtUtc = [DateTime]::UtcNow.ToString('o')
        } catch {
            $failureText += "`nFailure-time supervisor reconciliation: $($_.Exception.ToString())"
        }
        try { $supervisor.Dispose() } catch { $failureText += "`nSupervisor disposal: $($_.Exception.ToString())" }
    }
    if ($null -ne $getTerminationEvidence) {
        try { $terminationEvidence = & $getTerminationEvidence }
        catch {
            $terminationEvidence = [pscustomobject]@{
                state = 'READ_FAILED'; records = @(); errors = @('LIFECYCLE_TRACE_READ_FAILED')
            }
        }
    } else {
        $terminationEvidence = [pscustomobject]@{
            state = 'NOT_REACHED'; records = @(); errors = @()
        }
    }
    if ($attemptConsumed) {
        $writerStageTrace = Read-OV1LowResourceWriterStageTrace `
            -Path $writerStageTracePath -ExpectedAttemptId $attemptIdText -MaxBytes 8192
        $writerFinalStages = @($writerStageTrace.records | Where-Object { $descendantPid -gt 0 -and [uint32]$_.writer_pid -eq $descendantPid })
        $parentLaunchTrace = Read-OV1LowResourceParentLaunchTrace `
            -Path $parentLaunchTracePath -AttemptId $attemptIdText -ExpectedParentPid $rootPid
        if ($null -eq $readiness) {
            $pidFilePresent = [IO.File]::Exists($descendantPidPath)
            $pidFileValue = if ($pidFilePresent -and ([IO.FileInfo]::new($descendantPidPath)).Length -le 32) {
                [IO.File]::ReadAllText($descendantPidPath, [Text.UTF8Encoding]::new($false))
            } else { $null }
            $readiness = [pscustomobject]@{
                state = 'NOT_REACHED'
                stage = $stage
                failure_code = $failureCode
                terminal_reason = $stage
                expected_writer_role = 'READINESS_WRITER'
                expected_writer_pid = $descendantPid
                writer_pid_source = if ($pidFilePresent -and $descendantPid -gt 0) { 'PID_FILE' } else { 'UNKNOWN' }
                parent_returned_pid = [uint32]$parentLaunchTrace.returned_child_pid
                pid_file_present = $pidFilePresent
                pid_file_value = $pidFileValue
                pid_file_read_time = [DateTime]::UtcNow.ToString('o')
                attribution_state = if ($descendantPid -gt 0) { 'ATTRIBUTED' } else { 'UNKNOWN' }
                writer_stage_trace_state = $writerStageTrace.state
                writer_stage_trace = $writerFinalStages
                writer_stage_if_known = if ($writerFinalStages.Count -gt 0) { [string]$writerFinalStages[$writerFinalStages.Count - 1].stage } else { $null }
                parent_launch_trace_state = $parentLaunchTrace.state
                parent_launch_trace = @($parentLaunchTrace.records)
                parent_launch_stage_if_known = $parentLaunchTrace.latest_stage
                parent_returned_child_pid = [uint32]$parentLaunchTrace.returned_child_pid
                poll_trace = @()
                poll_trace_max_records = 64
                poll_trace_max_bytes = 32768
                poll_trace_truncated = $false
                readiness_timeout_milliseconds = 1500
                readiness_timeout_status = 'UNQUALIFIED_TEST_BOUND'
            }
        } else {
            $readiness.writer_stage_trace_state = $writerStageTrace.state
            $readiness.writer_stage_trace = $writerFinalStages
            $readiness.writer_stage_if_known = if ($writerFinalStages.Count -gt 0) { [string]$writerFinalStages[$writerFinalStages.Count - 1].stage } else { $null }
            $readiness.parent_launch_trace_state = $parentLaunchTrace.state
            $readiness.parent_launch_trace = @($parentLaunchTrace.records)
            $readiness.parent_launch_stage_if_known = $parentLaunchTrace.latest_stage
            $readiness.parent_returned_child_pid = [uint32]$parentLaunchTrace.returned_child_pid
        }
        $failureText = Protect-OV1LowResourceSensitiveText -Text $failureText
        $rootFailureRow = if ($null -ne $latest) { $latest.processes | Where-Object { [uint32]$_.pid -eq $rootPid } | Select-Object -First 1 } else { $null }
        $descendantFailureRow = if ($null -ne $latest -and $descendantPid -gt 0) { $latest.processes | Where-Object { [uint32]$_.pid -eq $descendantPid } | Select-Object -First 1 } else { $null }
        try {
            $evidence = Write-OV1LowResourceFailureEvidence `
                -Path $resolvedFailureEvidence -AttemptId $attemptIdText -FailureCode $failureCode -Stage $stage `
                -StartingHead $packageBaseHead -LaunchHead $launchHead `
                -ConsumptionMarkerPath $resolvedMarker -ConsumptionMarkerSha256 $markerSha256 `
                -RootPid $rootPid -DescendantPid $descendantPid `
                -RootExitCode $(if ($null -ne $rootFailureRow) { [uint32]$rootFailureRow.exit_code } else { $null }) `
                -DescendantExitCode $(if ($null -ne $descendantFailureRow) { [uint32]$descendantFailureRow.exit_code } else { $null }) `
                -Snapshots @($runtimeSnapshots.ToArray()) `
                -SupervisorLifecycleTrace @($terminationEvidence.records) `
                -SupervisorLifecycleTraceState $terminationEvidence.state `
                -SupervisorLifecycleTraceErrors @($terminationEvidence.errors) `
                -RootStdoutPath $rootStdoutPath -RootStderrPath $rootStderrPath `
                -DescendantStdoutPath $descendantStdoutPath -DescendantStderrPath $descendantStderrPath `
                -EnvironmentArtifactPath $descendantEnvironmentPath -SupervisorError $failureText `
                -CpuPolicySnapshot $(if ($null -ne $latest) { $latest } else { $probe }) `
                -LogicalProcessorCount $logicalProcessors -CpuRate $cpuRate `
                -ThreadNames $threadNames -ReadinessDiagnostics $readiness -GeneratedScriptProvenance $generatedScriptProvenance `
                -StartedAtUtc $startUtc.ToString('o') -ReadyAtUtc $readyAtUtc -ExitedAtUtc $exitAtUtc
            $failureEvidenceHash = (Get-FileHash -LiteralPath $resolvedFailureEvidence -Algorithm SHA256).Hash.ToLowerInvariant()
            $failureResult = [ordered]@{
                result = 'FAIL'
                check = 'CPU_CONTROL_SYNTHETIC'
                attempt_id = $attemptIdText
                attempt_consumed = $attemptConsumed
                starting_head = $packageBaseHead
                launch_head = $launchHead
                automatic_retry = $false
                retry_permitted = $false
                failure_code = $failureCode
                stage = $stage
                detail = $failureText.Substring(0, [Math]::Min(8192, $failureText.Length))
                started_at_utc = $startUtc.ToString('o')
                ready_at_utc = $readyAtUtc
                exited_at_utc = $exitAtUtc
                root_pid = $rootPid
                descendant_pid = $descendantPid
                root_exit_code = if ($null -ne $rootFailureRow) { $rootFailureRow.exit_code } else { $null }
                descendant_exit_code = if ($null -ne $descendantFailureRow) { $descendantFailureRow.exit_code } else { $null }
                consumption_marker_sha256 = $markerSha256
                failure_evidence_path = $resolvedFailureEvidence
                failure_evidence_sha256 = $failureEvidenceHash
            }
            Write-OV1LowResourceAtomicJson -Path $resolvedResult -Value $failureResult -MaxBytes 32768
            $resultDurable = $true
            $failureEvidenceDurable = $true
            $failureResult | ConvertTo-Json -Depth 8
        } catch {
            $failureText += "`nDurable failure evidence write failed: $($_.Exception.ToString())"
        }
    }
    if (-not $failureEvidenceDurable -or -not $resultDurable) {
        Write-Error "CPU synthetic failed and durable evidence is incomplete; temporary diagnostics retained at $testRoot. $failureText" -ErrorAction Continue
    }
    throw $caught
} finally {
    if ($null -ne $supervisor) {
        try { $supervisor.Dispose() } catch { }
    }
    if ($resultDurable -and ($failureEvidenceDurable -or $failureCode -eq $null)) {
        Remove-OV1LowResourceTempRootAfterEvidence `
            -TempRoot $testRoot -ResultPath $resolvedResult `
            -FailureEvidencePath $resolvedFailureEvidence -Failure:($failureEvidenceDurable)
    }
}
