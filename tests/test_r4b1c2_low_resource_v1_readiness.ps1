$ErrorActionPreference = 'Stop'
$modulePath = Join-Path $PSScriptRoot 'low_resource_v1_readiness.psm1'
Import-Module -Name $modulePath -Force -ErrorAction Stop

$threadNames = @(
    'OMP_NUM_THREADS',
    'OPENBLAS_NUM_THREADS',
    'MKL_NUM_THREADS',
    'NUMEXPR_NUM_THREADS',
    'BLIS_NUM_THREADS'
)
$tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
$testRoot = Join-Path $tempRoot ('ov1-low-resource-readiness-test-' + [Guid]::NewGuid().ToString('N'))
$durableRoot = Join-Path $tempRoot ('ov1-low-resource-evidence-test-' + [Guid]::NewGuid().ToString('N'))
$writerEvidenceTempRoot = $null
$fixtureAttemptId = '00000000-0000-4000-8000-000000000001'
$script:readinessTestSampleIndex = 0
[void][IO.Directory]::CreateDirectory($testRoot)
[void][IO.Directory]::CreateDirectory($durableRoot)

function Assert-ReadinessTest {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw $Message }
}

function Assert-ActualWriterEvidenceRejected {
    param(
        [Parameter(Mandatory = $true)][object]$Artifact,
        [uint32]$ExpectedWriterPid = 202,
        [string]$ExpectedAttemptId = $fixtureAttemptId,
        [string]$WriterPidSource = 'PID_FILE',
        [Parameter(Mandatory = $true)][string]$Message
    )
    $rejected = $false
    try {
        $null = New-OV1LowResourceActualWriterEnvironmentEvidence `
            -Artifact $Artifact -ExpectedWriterPid $ExpectedWriterPid `
            -ExpectedAttemptId $ExpectedAttemptId -WriterPidSource $WriterPidSource
    } catch { $rejected = $true }
    Assert-ReadinessTest $rejected $Message
}

function New-TestArtifact {
    param(
        [uint32]$ArtifactPid = 202,
        [string]$Priority = 'BELOW_NORMAL',
        [hashtable]$EnvironmentOverrides = @{}
    )
    $environment = [ordered]@{}
    foreach ($name in $threadNames) { $environment[$name] = '1' }
    foreach ($name in $EnvironmentOverrides.Keys) { $environment[$name] = $EnvironmentOverrides[$name] }
    return [ordered]@{
        pid = $ArtifactPid
        attempt_id = $fixtureAttemptId
        role = 'READINESS_WRITER'
        thread_environment = $environment
        priority_class = $Priority
        published_at_utc = [DateTime]::UtcNow.ToString('o')
    }
}

function New-TestNativeEnvironmentMap {
    param(
        [hashtable]$Overrides = @{},
        [string[]]$OmitNames = @(),
        [hashtable]$ExtraEntries = @{}
    )
    $map = [Collections.Generic.Dictionary[string, string]]::new([StringComparer]::Ordinal)
    foreach ($name in $threadNames) {
        if ($name -notin $OmitNames) { $map.Add($name, '1') }
    }
    foreach ($name in $Overrides.Keys) { $map[$name] = $Overrides[$name] }
    foreach ($name in $ExtraEntries.Keys) { $map.Add($name, [string]$ExtraEntries[$name]) }
    return ,$map
}

function New-TestSnapshot {
    param(
        [switch]$IncludeDescendant,
        [long]$DescendantExitFiletime = 0,
        [uint32]$CpuRate = 5000,
        [uint32]$PriorityClass = 16384,
        [hashtable]$ThreadOverrides = @{},
        [Parameter()][AllowNull()][object]$NativeEnvironmentMap
    )
    if ($PSBoundParameters.ContainsKey('NativeEnvironmentMap')) {
        $nativeEnvironment = $NativeEnvironmentMap
    } else {
        $nativeEnvironment = New-TestNativeEnvironmentMap -Overrides $ThreadOverrides
    }
    $script:readinessTestSampleIndex++
    $sampleIndex = [long]$script:readinessTestSampleIndex
    $rows = [Collections.Generic.List[object]]::new()
    $rows.Add([pscustomobject]@{
        pid = [uint32]101; parent_pid = [uint32]1; creation_utc = 'fixture'; exit_filetime = [long]0; exit_utc = $null
        exit_code = [uint32]0; priority_class = $PriorityClass; metrics_complete = $true
        creation_filetime = [long]101; first_observed_phase = 'CHILD_START'; last_observed_phase = 'READY'
        user_cpu_100ns = [uint64]($sampleIndex * 100); kernel_cpu_100ns = [uint64]($sampleIndex * 10)
        total_cpu_100ns = [uint64]($sampleIndex * 110); process_role = 'EXPECTED_POWERSHELL_ROOT'
    })
    if ($IncludeDescendant) {
        $rows.Add([pscustomobject]@{
            pid = [uint32]202; parent_pid = [uint32]101; creation_utc = 'fixture'; exit_filetime = $DescendantExitFiletime; exit_utc = $null
            exit_code = if ($DescendantExitFiletime -gt 0) { [uint32]17 } else { [uint32]0 }
            priority_class = $PriorityClass; metrics_complete = ($DescendantExitFiletime -gt 0)
            creation_filetime = [long]202; first_observed_phase = 'PROCESS_CREATED'; last_observed_phase = 'JOB_MEMBER_ACTIVE'
            user_cpu_100ns = [uint64]($sampleIndex * 40); kernel_cpu_100ns = [uint64]($sampleIndex * 5)
            total_cpu_100ns = [uint64]($sampleIndex * 45); process_role = 'EXPECTED_READINESS_WRITER'
        })
    }
    return [pscustomobject]@{
        sample_index = $sampleIndex
        sampled_at_utc = [DateTime]::UtcNow.ToString('o')
        monotonic_clock = 'STOPWATCH'
        monotonic_timestamp_ticks = [Diagnostics.Stopwatch]::GetTimestamp()
        monotonic_frequency = [Diagnostics.Stopwatch]::Frequency
        resource_profile_id = 'LOW_RESOURCE_V1'
        cpu_budget_mode = 'ONE_LOGICAL_CORE'
        cpu_budget_cores = [double]1.0
        logical_processor_count = [uint32]2
        cpu_rate_control_flags = [uint32]5
        cpu_rate_basis_points = $CpuRate
        job_total_user_time_100ns = [long]($sampleIndex * 1000)
        job_total_kernel_time_100ns = [long]($sampleIndex * 100)
        job_this_period_total_user_time_100ns = [long]($sampleIndex * 1000)
        job_this_period_total_kernel_time_100ns = [long]($sampleIndex * 100)
        process_priority_class = [uint32]$PriorityClass
        process_priority_name = if ($PriorityClass -eq 16384) { 'BELOW_NORMAL' } else { 'NORMAL' }
        child_thread_environment = $nativeEnvironment
        job_total_processes = [uint32]$rows.Count
        job_active_processes = [uint32](@($rows | Where-Object { $_.exit_filetime -eq 0 }).Count)
        complete = ($DescendantExitFiletime -gt 0)
        processes = @($rows.ToArray())
    }
}

function Invoke-TestReadinessWait {
    param(
        [Parameter(Mandatory = $true)][pscustomobject]$Context,
        [int]$TimeoutMilliseconds = 100,
        [string]$ArtifactPath = (Join-Path $testRoot ([Guid]::NewGuid().ToString('N') + '.json')),
        [string]$WriterPidPath,
        [string]$WriterStageTracePath,
        [string]$ParentLaunchTracePath
    )
    $writeTestWriterStageTrace = ${function:Write-TestWriterStageTrace}
    $writeTestParentLaunchTrace = ${function:Write-TestParentLaunchTrace}
    $observer = {
        $Context.poll_count++
        if ($null -ne $Context.PSObject.Properties['elapsed_by_poll'] -and
            $Context.poll_count -le $Context.elapsed_by_poll.Count) {
            $Context.elapsed = [long]$Context.elapsed_by_poll[$Context.poll_count - 1]
        }
        if ($Context.publish_on_poll -gt 0 -and $Context.poll_count -eq $Context.publish_on_poll) {
            Write-OV1LowResourceAtomicJson -Path $ArtifactPath -Value $Context.artifact -MaxBytes 8192
        }
        if ($null -ne $Context.PSObject.Properties['stage_success_on_poll'] -and
            $Context.poll_count -eq $Context.stage_success_on_poll) {
            & $writeTestWriterStageTrace -Path $Context.stage_trace_path -Stages @('PUBLICATION_SUCCEEDED')
        }
        if ($null -ne $Context.PSObject.Properties['parent_stages_by_poll'] -and
            $Context.parent_stages_by_poll.ContainsKey($Context.poll_count)) {
            & $writeTestParentLaunchTrace -Path $Context.parent_trace_path `
                -Stages @($Context.parent_stages_by_poll[$Context.poll_count])
        }
        if ($null -ne $Context.PSObject.Properties['parent_trace_text_by_poll'] -and
            $Context.parent_trace_text_by_poll.ContainsKey($Context.poll_count)) {
            [IO.File]::WriteAllText($Context.parent_trace_path,
                [string]$Context.parent_trace_text_by_poll[$Context.poll_count], [Text.UTF8Encoding]::new($false))
        }
        if ($null -ne $Context.PSObject.Properties['parent_trace_remove_on_poll'] -and
            $Context.poll_count -in $Context.parent_trace_remove_on_poll -and
            [IO.File]::Exists($Context.parent_trace_path)) {
            [IO.File]::Delete($Context.parent_trace_path)
        }
        if ($null -ne $Context.PSObject.Properties['snapshot_by_poll'] -and
            $Context.snapshot_by_poll.ContainsKey($Context.poll_count)) {
            $Context.snapshot = $Context.snapshot_by_poll[$Context.poll_count]
        }
        if ($null -ne $Context.PSObject.Properties['pid_file_on_poll'] -and
            $Context.poll_count -eq $Context.pid_file_on_poll) {
            [IO.File]::WriteAllText($Context.writer_pid_path, [string]$Context.pid_file_value, [Text.UTF8Encoding]::new($false))
        }
        [pscustomobject]@{
            snapshot = $Context.snapshot
            descendant_pid = [uint32]$Context.descendant_pid
            descendant_alive = [bool]$Context.descendant_alive
        }
    }.GetNewClosure()
    $clock = { [long]$Context.elapsed }.GetNewClosure()
    $pause = {
        param([int]$Milliseconds)
        if ($null -eq $Context.PSObject.Properties['elapsed_by_poll']) {
            $Context.elapsed += $Milliseconds
        }
    }.GetNewClosure()
    return Wait-OV1LowResourceReadiness `
        -Path $ArtifactPath -RootPid 101 -ExpectedLogicalProcessorCount 2 -ExpectedCpuRate 5000 `
        -ThreadNames $threadNames -Observe $observer -TimeoutMilliseconds $TimeoutMilliseconds `
        -PollIntervalMilliseconds 25 -WriterPidPath $WriterPidPath -WriterStageTracePath $WriterStageTracePath `
        -ParentLaunchTracePath $ParentLaunchTracePath -AttemptId $fixtureAttemptId `
        -NowElapsedMilliseconds $clock -Pause $pause
}

function Write-TestWriterStageTrace {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string[]]$Stages,
        [uint32]$WriterPid = 202
    )
    foreach ($stage in $Stages) {
        $row = [ordered]@{
            writer_pid = $WriterPid
            attempt_id = $fixtureAttemptId
            role = 'READINESS_WRITER'
            timestamp_utc = [DateTime]::UtcNow.ToString('o')
            stage = $stage
            error_type = if ($stage -eq 'WRITER_EXCEPTION') { 'System.InvalidOperationException' } else { $null }
            error_id = if ($stage -eq 'WRITER_EXCEPTION') { 'FIXTURE_EXCEPTION' } else { $null }
            error_category = if ($stage -eq 'WRITER_EXCEPTION') { 'OperationStopped' } else { $null }
        }
        $line = (ConvertTo-Json -InputObject $row -Compress) + "`n"
        $stream = [IO.File]::Open($Path, [IO.FileMode]::Append, [IO.FileAccess]::Write, [IO.FileShare]::Read)
        try {
            $bytes = [Text.UTF8Encoding]::new($false).GetBytes($line)
            $stream.Write($bytes, 0, $bytes.Length)
            $stream.Flush($true)
        } finally { $stream.Dispose() }
    }
}

function Write-TestParentLaunchTrace {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string[]]$Stages,
        [uint32]$ReturnedChildPid = 202
    )
    foreach ($stage in $Stages) {
        $childPid = if ($stage -in @(
            'PARENT_CHILD_LAUNCH_RETURNED', 'PARENT_CHILD_PID_OBSERVED',
            'PID_PUBLICATION_STARTED', 'PID_PUBLICATION_SUCCEEDED', 'PID_PUBLICATION_EXCEPTION'
        )) { $ReturnedChildPid } else { [uint32]0 }
        $failure = $null
        if ($stage -in @('PID_PUBLICATION_EXCEPTION', 'PARENT_LAUNCH_EXCEPTION')) {
            try { throw [IO.IOException]::new('fixture failure') }
            catch { $failure = $_ }
        }
        Write-OV1LowResourceParentLaunchStage -Path $Path -AttemptId $fixtureAttemptId `
            -Stage $stage -ParentPid 101 -ReturnedChildPid $childPid -Failure $failure
    }
}

function New-TestPublishedParentEvidence {
    param([Parameter(Mandatory = $true)][string]$Name)
    $fixtureId = [Guid]::NewGuid().ToString('N')
    $tracePath = Join-Path $testRoot ($Name + '-' + $fixtureId + '-parent-launch.jsonl')
    $pidPath = Join-Path $testRoot ($Name + '-' + $fixtureId + '-writer.pid')
    Write-TestParentLaunchTrace -Path $tracePath -Stages @(
        'PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED',
        'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED', 'PID_PUBLICATION_SUCCEEDED'
    )
    [IO.File]::WriteAllText($pidPath, '202', [Text.UTF8Encoding]::new($false))
    return @{ trace_path = $tracePath; pid_path = $pidPath }
}

function Invoke-TestNativeMapReadiness {
    param([Parameter()][AllowNull()][object]$NativeEnvironmentMap)
    $stageTracePath = Join-Path $testRoot ('native-map-stages-' + [Guid]::NewGuid().ToString('N') + '.jsonl')
    Write-TestWriterStageTrace -Path $stageTracePath -Stages @(
        'WRITER_PROCESS_ENTERED', 'ARGUMENTS_PARSED', 'ENVIRONMENT_READ',
        'PRIORITY_READ', 'PUBLICATION_STARTED', 'PUBLICATION_SUCCEEDED'
    )
    $context = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 1; descendant_pid = [uint32]202
        descendant_alive = $true
        snapshot = (New-TestSnapshot -IncludeDescendant -NativeEnvironmentMap $NativeEnvironmentMap)
        artifact = (New-TestArtifact)
    }
    $parentEvidence = New-TestPublishedParentEvidence -Name 'native-map'
    return Invoke-TestReadinessWait -Context $context -WriterPidPath $parentEvidence.pid_path `
        -WriterStageTracePath $stageTracePath -ParentLaunchTracePath $parentEvidence.trace_path
}

try {
    $artifactPath = Join-Path $testRoot 'readiness.json'

    # 1. A delayed, atomic publication is observed after polling and becomes ready.
    $delayedStageTracePath = Join-Path $testRoot 'delayed-success-stages.jsonl'
    $context = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 3; descendant_pid = [uint32]202
        descendant_alive = $true; snapshot = (New-TestSnapshot -IncludeDescendant)
        artifact = (New-TestArtifact); stage_success_on_poll = 3; stage_trace_path = $delayedStageTracePath
    }
    Write-TestWriterStageTrace -Path $delayedStageTracePath -Stages @(
        'WRITER_PROCESS_ENTERED', 'ARGUMENTS_PARSED', 'ENVIRONMENT_READ',
        'PRIORITY_READ', 'PUBLICATION_STARTED'
    )
    $delayedParentEvidence = New-TestPublishedParentEvidence -Name 'delayed-readiness'
    $delayed = Invoke-TestReadinessWait -Context $context -ArtifactPath $artifactPath `
        -WriterPidPath $delayedParentEvidence.pid_path -WriterStageTracePath $delayedStageTracePath `
        -ParentLaunchTracePath $delayedParentEvidence.trace_path
    Assert-ReadinessTest ($delayed.state -eq 'DESCENDANT_READY' -and $delayed.observation_count -eq 3) ("Delayed readiness publication did not pass after polling: state={0}; code={1}; stage={2}; detail={3}; trace={4}; stages={5}" -f $delayed.state, $delayed.failure_code, $delayed.stage, $delayed.detail, $delayed.writer_stage_trace_state, (@($delayed.writer_stage_trace | ForEach-Object { $_.stage }) -join ','))
    Assert-ReadinessTest ($delayed.stages -contains 'PROCESS_CREATED' -and $delayed.stages -contains 'JOB_MEMBER_ACTIVE' -and $delayed.stages -contains 'DESCENDANT_READY') 'Readiness stages did not distinguish creation, Job membership, and readiness.'
    Assert-ReadinessTest ($delayed.writer_pid_source -eq 'PID_FILE' -and $delayed.expected_writer_pid -eq 202) 'Published parent PID did not drive explicit writer attribution.'
    Assert-ReadinessTest ($delayed.poll_trace.Count -eq 3 -and $delayed.poll_trace[0].timestamp_utc -match 'Z$' -and $delayed.poll_trace[0].active_job_pids -contains 202) 'Readiness poll trace omitted bounded timestamped process observations.'
    $serializedPollTraceBytes = [Text.UTF8Encoding]::new($false).GetByteCount((ConvertTo-Json -InputObject @($delayed.poll_trace) -Depth 4 -Compress))
    Assert-ReadinessTest ($serializedPollTraceBytes -le $delayed.poll_trace_max_bytes) 'Serialized poll trace exceeded its declared byte bound.'
    Assert-ReadinessTest ($delayed.poll_trace[0].sample_index -eq $context.snapshot.sample_index -and
        $delayed.poll_trace[0].accounting_processes[0].user_cpu_100ns -gt 0 -and
        $delayed.poll_trace[0].job_total_user_time_100ns -gt 0 -and
        $delayed.poll_trace[0].readiness_phase_at_sample -eq 'PRE_LAUNCH' -and
        $delayed.poll_trace[0].monotonic_timestamp_ticks -gt 0 -and
        $null -eq $delayed.poll_trace[0].hard_cap_saturated) `
        'Bounded poll trace omitted process/Job CPU deltas, sample timing, or invented hard-cap saturation.'
    Assert-ReadinessTest ($delayed.readiness_timeout_status -eq 'UNQUALIFIED_TEST_BOUND' -and $delayed.readiness_timeout_milliseconds -eq 100) 'The test deadline was represented as a qualified readiness contract.'
    $nativeMap = $context.snapshot.child_thread_environment
    $nativeMapType = [Collections.Generic.Dictionary[string, string]]
    Assert-ReadinessTest ($nativeMap.GetType() -eq $nativeMapType -and $nativeMap.Comparer.Equals([StringComparer]::Ordinal)) 'Regression fixture does not match the native Dictionary[string,string] with ordinal keys.'
    Assert-ReadinessTest ($null -eq $nativeMap.GetType().GetMethod('Contains',[type[]]@([object])) -and $null -ne $nativeMap.GetType().GetMethod('ContainsKey',[type[]]@([string]))) 'Native dictionary method contract changed unexpectedly.'
    $containsFailureReproduced = $false
    try { [void]$nativeMap.Contains('OMP_NUM_THREADS') } catch { $containsFailureReproduced = $_.Exception.Message -match 'Contains' }
    Assert-ReadinessTest $containsFailureReproduced 'The regression fixture no longer reproduces the unsupported Contains call.'
    Remove-Item -LiteralPath $artifactPath -Force

    # 13-18. The actual native Dictionary shape succeeds and malformed maps fail closed.
    $validNativeMap = New-TestNativeEnvironmentMap
    $nativeMapReady = Invoke-TestNativeMapReadiness -NativeEnvironmentMap $validNativeMap
    Assert-ReadinessTest ($nativeMapReady.state -eq 'DESCENDANT_READY') 'Exact native Dictionary[string,string] thread map did not pass readiness.'

    $missingNativeMap = New-TestNativeEnvironmentMap -OmitNames @('BLIS_NUM_THREADS')
    $missingNativeMapResult = Invoke-TestNativeMapReadiness -NativeEnvironmentMap $missingNativeMap
    Assert-ReadinessTest ($missingNativeMapResult.state -eq 'THREAD_LIMIT_MISMATCH') 'A missing native thread-map key was not rejected with a typed failure.'

    $wrongNativeMap = New-TestNativeEnvironmentMap -Overrides @{ MKL_NUM_THREADS = '2' }
    $wrongNativeMapResult = Invoke-TestNativeMapReadiness -NativeEnvironmentMap $wrongNativeMap
    Assert-ReadinessTest ($wrongNativeMapResult.state -eq 'THREAD_LIMIT_MISMATCH') 'A wrong native thread-map value was not rejected with a typed failure.'

    $nullNativeMapResult = Invoke-TestNativeMapReadiness -NativeEnvironmentMap $null
    Assert-ReadinessTest ($nullNativeMapResult.state -eq 'THREAD_MAP_INVALID') 'A null native thread map was not rejected with a typed failure.'

    $unexpectedNativeMap = [pscustomobject]@{ OMP_NUM_THREADS = '1'; OPENBLAS_NUM_THREADS = '1'; MKL_NUM_THREADS = '1'; NUMEXPR_NUM_THREADS = '1'; BLIS_NUM_THREADS = '1' }
    $unexpectedNativeMapResult = Invoke-TestNativeMapReadiness -NativeEnvironmentMap $unexpectedNativeMap
    Assert-ReadinessTest ($unexpectedNativeMapResult.state -eq 'THREAD_MAP_INVALID') 'An unexpected native map type was not rejected with a typed failure.'

    $ambiguousNativeMap = New-TestNativeEnvironmentMap -ExtraEntries @{ omp_num_threads = '1' }
    $ambiguousNativeMapResult = Invoke-TestNativeMapReadiness -NativeEnvironmentMap $ambiguousNativeMap
    Assert-ReadinessTest ($ambiguousNativeMapResult.state -eq 'THREAD_MAP_INVALID') 'An extra case-variant key was not rejected as ambiguous.'

    # 2. An observed process exit without a readiness artifact is typed.
    $context = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 0; descendant_pid = [uint32]202
        descendant_alive = $false; snapshot = (New-TestSnapshot -IncludeDescendant -DescendantExitFiletime 2020)
        artifact = (New-TestArtifact)
    }
    $earlyExitTracePath = Join-Path $testRoot 'early-exit-stages.jsonl'
    Write-TestWriterStageTrace -Path $earlyExitTracePath -Stages @('WRITER_PROCESS_ENTERED', 'WRITER_EXITING')
    $earlyExitParentEvidence = New-TestPublishedParentEvidence -Name 'early-exit'
    $earlyExit = Invoke-TestReadinessWait -Context $context -ArtifactPath $artifactPath `
        -WriterPidPath $earlyExitParentEvidence.pid_path -WriterStageTracePath $earlyExitTracePath `
        -ParentLaunchTracePath $earlyExitParentEvidence.trace_path
    Assert-ReadinessTest ($earlyExit.state -eq 'DESCENDANT_EXITED_BEFORE_READY') 'Descendant early exit was not distinguished from a missing file.'
    Assert-ReadinessTest ($earlyExit.failure_code -eq 'WRITER_EXITED_BEFORE_READY' -and $earlyExit.writer_stage_trace.Count -eq 2) 'Early writer exit or stage trace was not retained.'
    Remove-Item -LiteralPath $earlyExitTracePath -Force

    # 3. An active Job member that never publishes times out within the test-only bound.
    $context = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 0; descendant_pid = [uint32]202
        descendant_alive = $true; snapshot = (New-TestSnapshot -IncludeDescendant)
        artifact = (New-TestArtifact)
    }
    $timeoutParentEvidence = New-TestPublishedParentEvidence -Name 'writer-timeout'
    $timeout = Invoke-TestReadinessWait -Context $context -TimeoutMilliseconds 75 -ArtifactPath $artifactPath `
        -WriterPidPath $timeoutParentEvidence.pid_path -ParentLaunchTracePath $timeoutParentEvidence.trace_path
    Assert-ReadinessTest ($timeout.state -eq 'DESCENDANT_READINESS_TIMEOUT' -and $timeout.elapsed_milliseconds -eq 75) 'Readiness timeout was not bounded or typed.'
    Assert-ReadinessTest ($timeout.failure_code -eq 'WRITER_CREATED_NOT_ENTERED' -and $timeout.terminal_reason -eq 'READINESS_TIMEOUT') 'Timeout did not preserve both writer-stage classification and timeout reason.'
    Assert-ReadinessTest ($timeout.poll_trace.Count -ge 3 -and $timeout.poll_trace[-1].elapsed_ms -eq 75 -and $timeout.poll_trace[-1].artifact_exists -eq $false) 'Timeout trace omitted final poll evidence.'

    # 4. A partial/malformed artifact cannot be treated as ready.
    [IO.File]::WriteAllText($artifactPath, '{"pid":202,"thread_environment":', [Text.UTF8Encoding]::new($false))
    $context = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 0; descendant_pid = [uint32]202
        descendant_alive = $true; snapshot = (New-TestSnapshot -IncludeDescendant)
        artifact = (New-TestArtifact)
    }
    $partialParentEvidence = New-TestPublishedParentEvidence -Name 'partial-artifact'
    $partial = Invoke-TestReadinessWait -Context $context -ArtifactPath $artifactPath `
        -WriterPidPath $partialParentEvidence.pid_path -ParentLaunchTracePath $partialParentEvidence.trace_path
    Assert-ReadinessTest ($partial.state -eq 'DESCENDANT_ENVIRONMENT_PUBLICATION_INVALID' -and $partial.stage -eq 'PUBLICATION_INVALID') 'Malformed readiness JSON was not rejected as publication failure.'
    Remove-Item -LiteralPath $artifactPath -Force

    # 5. All expected environment values and identity fields validate.
    Write-OV1LowResourceAtomicJson -Path $artifactPath -Value (New-TestArtifact) -MaxBytes 8192
    $validArtifact = Test-OV1LowResourceReadinessArtifact -Path $artifactPath -ExpectedPid 202 -ThreadNames $threadNames
    Assert-ReadinessTest ($validArtifact.state -eq 'DESCENDANT_READY') 'Correct native-thread environment failed readiness validation.'
    Assert-ReadinessTest (@($threadNames | Where-Object { [string]$validArtifact.artifact.thread_environment.$_ -cne '1' }).Count -eq 0) 'A required native-thread variable was not verified.'
    Remove-Item -LiteralPath $artifactPath -Force

    # 6. A wrong native-thread variable has its own typed failure.
    Write-OV1LowResourceAtomicJson -Path $artifactPath -Value (New-TestArtifact -EnvironmentOverrides @{ MKL_NUM_THREADS = '2' }) -MaxBytes 8192
    $wrongThread = Test-OV1LowResourceReadinessArtifact -Path $artifactPath -ExpectedPid 202 -ThreadNames $threadNames
    Assert-ReadinessTest ($wrongThread.state -eq 'THREAD_LIMIT_MISMATCH') 'Wrong native-thread limit was not typed.'
    Remove-Item -LiteralPath $artifactPath -Force

    # 7. A wrong priority is rejected even when the Job snapshot itself is sound.
    Write-OV1LowResourceAtomicJson -Path $artifactPath -Value (New-TestArtifact -Priority 'NORMAL') -MaxBytes 8192
    $wrongPriority = Test-OV1LowResourceReadinessArtifact -Path $artifactPath -ExpectedPid 202 -ThreadNames $threadNames
    Assert-ReadinessTest ($wrongPriority.state -eq 'PRIORITY_MISMATCH') 'Wrong process priority was not typed.'
    Remove-Item -LiteralPath $artifactPath -Force

    # 8. A live descendant outside the Job is not readiness, even with a valid artifact.
    Write-OV1LowResourceAtomicJson -Path $artifactPath -Value (New-TestArtifact) -MaxBytes 8192
    $context = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 0; descendant_pid = [uint32]202
        descendant_alive = $true; snapshot = (New-TestSnapshot)
        artifact = (New-TestArtifact)
    }
    $outsidePidPath = Join-Path $testRoot 'outside-job-writer.pid'
    [IO.File]::WriteAllText($outsidePidPath, '202', [Text.UTF8Encoding]::new($false))
    $outsideParentEvidence = New-TestPublishedParentEvidence -Name 'outside-job'
    $outsideJob = Invoke-TestReadinessWait -Context $context -TimeoutMilliseconds 50 -ArtifactPath $artifactPath `
        -WriterPidPath $outsidePidPath -ParentLaunchTracePath $outsideParentEvidence.trace_path
    Assert-ReadinessTest ($outsideJob.state -eq 'JOB_CONTAINMENT_FAILURE') 'A descendant outside the Job was accepted or misclassified.'
    Remove-Item -LiteralPath $outsidePidPath -Force
    Remove-Item -LiteralPath $artifactPath -Force

    # 9. A CPU rate mismatch fails closed before readiness is accepted.
    $context = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 0; descendant_pid = [uint32]202
        descendant_alive = $true; snapshot = (New-TestSnapshot -IncludeDescendant -CpuRate 4999)
        artifact = (New-TestArtifact)
    }
    $cpuMismatchParentEvidence = New-TestPublishedParentEvidence -Name 'cpu-mismatch'
    $cpuMismatch = Invoke-TestReadinessWait -Context $context -ArtifactPath $artifactPath `
        -WriterPidPath $cpuMismatchParentEvidence.pid_path -ParentLaunchTracePath $cpuMismatchParentEvidence.trace_path
    Assert-ReadinessTest ($cpuMismatch.state -eq 'CPU_POLICY_FAILURE') 'CPU policy mismatch was not typed.'

    # 10. A supervisor snapshot exception remains distinct from child publication failures.
    $supervisorFailure = Wait-OV1LowResourceReadiness `
        -Path $artifactPath -RootPid 101 -ExpectedLogicalProcessorCount 2 -ExpectedCpuRate 5000 `
        -ThreadNames $threadNames -Observe { throw 'synthetic snapshot failure' } -TimeoutMilliseconds 50
    Assert-ReadinessTest ($supervisorFailure.state -eq 'SUPERVISOR_FAILURE' -and $supervisorFailure.supervisor_error -match 'synthetic snapshot failure') 'Supervisor failure was not retained as a typed state.'

    # The existing native start order remains create suspended -> assign Job -> resume.
    $nativeSource = Get-Content -LiteralPath (Join-Path (Split-Path -Parent $PSScriptRoot) 'tools\market_data\r4b1c2_resource_gap_native.cs') -Raw
    $createPosition = $nativeSource.IndexOf('CREATE_SUSPENDED | CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT')
    $assignPosition = $nativeSource.IndexOf('AssignProcessToJobObject(job, pi.hProcess)')
    $resumePosition = $nativeSource.IndexOf('ResumeThread(pi.hThread)')
    Assert-ReadinessTest ($createPosition -ge 0 -and $assignPosition -gt $createPosition -and $resumePosition -gt $assignPosition) 'Native Job assignment-before-resume ordering changed.'

    # Static template contract checks do not execute the CPU-control harness.
    $harnessSource = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'test_r4b1c2_low_resource_v1.ps1'))
    $moduleSource = [IO.File]::ReadAllText($modulePath)
    foreach ($requiredStage in @(
        'WRITER_PROCESS_ENTERED', 'ARGUMENTS_PARSED', 'ENVIRONMENT_READ', 'PRIORITY_READ',
        'PUBLICATION_STARTED', 'PUBLICATION_SUCCEEDED', 'WRITER_EXCEPTION', 'WRITER_EXITING'
    )) {
        Assert-ReadinessTest ($harnessSource.Contains("Write-WriterStage -Stage '$requiredStage'")) "Generated writer template omits stage $requiredStage."
    }
    Assert-ReadinessTest ($harnessSource.Contains('$readinessTimeoutMs = 1500') -and $moduleSource.Contains('READINESS_TIMEOUT_1500MS=UNQUALIFIED_TEST_BOUND')) 'The 1500-ms readiness test bound changed or lost its unqualified status.'
    Assert-ReadinessTest ($harnessSource.Contains('generated_script_sha256') -and $harnessSource.Contains('generation_timestamp_utc') -and $harnessSource.Contains('attempt_id = $attemptIdText')) 'Generated script provenance is not bound to role, hash, timestamp, and attempt.'
    $writerEntryStagePosition = $harnessSource.IndexOf("Write-WriterStage -Stage 'WRITER_PROCESS_ENTERED'")
    $attemptParsePosition = $harnessSource.IndexOf('[Guid]::Parse($writerAttemptId)')
    Assert-ReadinessTest ($writerEntryStagePosition -ge 0 -and $attemptParsePosition -gt $writerEntryStagePosition) 'Writer entry is not recorded before fallible attempt-argument parsing.'
    Assert-ReadinessTest ($moduleSource.Contains('poll_index = $state.observation_count') -and $moduleSource.Contains('active_job_pids') -and $moduleSource.Contains('artifact_size') -and $moduleSource.Contains('writer_stage_if_known')) 'Bounded poll trace omits a required observation field.'
    Assert-ReadinessTest (-not $harnessSource.Contains('Get-ChildItem Env:') -and $harnessSource.Contains("'BLIS_NUM_THREADS'")) 'Generated writer template reads the full environment or omits its controlled-variable allowlist.'
    foreach ($parentStage in @(
        'PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED',
        'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED',
        'PID_PUBLICATION_SUCCEEDED', 'PID_PUBLICATION_EXCEPTION', 'PARENT_LAUNCH_EXCEPTION'
    )) {
        Assert-ReadinessTest ($harnessSource.Contains("-Stage '$parentStage'")) "Generated parent omits durable stage $parentStage."
    }
    Assert-ReadinessTest ($harnessSource.Contains('$returnedWriterPid = [uint32]$descendant.Id') -and
        $harnessSource.Contains('Text ([string]$returnedWriterPid)')) 'Start-Process returned PID is not the value published to descendant.pid.'
    Assert-ReadinessTest ($harnessSource.Contains('starting_head = $packageBaseHead') -and
        $harnessSource.Contains('launch_head = $launchHead') -and
        $harnessSource.Contains('Assert-OV1LowResourceLaunchHead')) 'Package base or dynamic launch HEAD provenance is absent.'

    # Exact FILETIME comparison: equality, both delta directions, one-microsecond
    # tolerance, modern FILETIME magnitudes, and UInt64 edge ordering.
    $equalIdentity = Compare-OV1LowResourceCreationFileTime -NativeCreationFileTime 134000000000000000 -CimCreationFileTime '134000000000000000'
    Assert-ReadinessTest ($equalIdentity.matches -and $equalIdentity.absolute_delta_ticks -eq '0') 'Exact FILETIME equality did not pass.'
    $withinForward = Compare-OV1LowResourceCreationFileTime -NativeCreationFileTime 134000000000000000 -CimCreationFileTime '134000000000000010'
    $withinReverse = Compare-OV1LowResourceCreationFileTime -NativeCreationFileTime 134000000000000010 -CimCreationFileTime '134000000000000000'
    Assert-ReadinessTest ($withinForward.matches -and $withinForward.absolute_delta_ticks -eq '10' -and
        $withinReverse.matches -and $withinReverse.absolute_delta_ticks -eq '10') 'Exact 10-tick tolerance or reverse UInt64 ordering failed.'
    $outsideTolerance = Compare-OV1LowResourceCreationFileTime -NativeCreationFileTime 134000000000000000 -CimCreationFileTime '134000000000000011'
    Assert-ReadinessTest (-not $outsideTolerance.matches -and $outsideTolerance.comparison_result -eq 'CREATION_IDENTITY_MISMATCH' -and
        $outsideTolerance.absolute_delta_ticks -eq '11' -and $outsideTolerance.allowed_delta_ticks -eq '10') 'A delta above tolerance was accepted or reported imprecisely.'
    $modernAdjacent = Compare-OV1LowResourceCreationFileTime -NativeCreationFileTime 134000000000000001 -CimCreationFileTime '134000000000000000'
    Assert-ReadinessTest ($modernAdjacent.matches -and $modernAdjacent.absolute_delta_ticks -eq '1' -and
        $modernAdjacent.native_creation_filetime -eq '134000000000000001') 'Modern FILETIME values lost exact integer identity.'
    $uint64Maximum = [uint64]::MaxValue
    $uint64NearMaximum = $uint64Maximum - [uint64]10
    $upperOrder = Compare-OV1LowResourceCreationFileTime -NativeCreationFileTime $uint64Maximum -CimCreationFileTime $uint64NearMaximum.ToString()
    $lowerOrder = Compare-OV1LowResourceCreationFileTime -NativeCreationFileTime $uint64NearMaximum -CimCreationFileTime $uint64Maximum.ToString()
    Assert-ReadinessTest ($upperOrder.matches -and $lowerOrder.matches -and $upperOrder.absolute_delta_ticks -eq '10' -and
        $lowerOrder.absolute_delta_ticks -eq '10') 'UInt64 boundary subtraction underflowed or changed direction.'
    $invalidCim = Compare-OV1LowResourceCreationFileTime -NativeCreationFileTime 134000000000000000 -CimCreationFileTime 'not-a-filetime'
    Assert-ReadinessTest (-not $invalidCim.matches -and $invalidCim.comparison_result -eq 'CIM_CREATION_FILETIME_INVALID') 'Invalid CIM creation identity did not fail closed.'

    $matchingHead = 'a' * 40
    $changedHead = 'b' * 40
    Assert-ReadinessTest ((Assert-OV1LowResourceLaunchHead -PrelaunchHead $matchingHead -ObservedHead $matchingHead) -ceq $matchingHead) 'Dynamic launch HEAD was not returned unchanged.'
    $headMismatchFailed = $false
    try { [void](Assert-OV1LowResourceLaunchHead -PrelaunchHead $matchingHead -ObservedHead $changedHead) }
    catch { $headMismatchFailed = $_.Exception.Message -match 'REPOSITORY_HEAD_CHANGED' }
    Assert-ReadinessTest $headMismatchFailed 'A changed HEAD was not rejected before the consumption boundary.'
    $executionStarted = $false
    $neverCreatedMarkerPath = Join-Path $testRoot 'head-race-must-not-consume.json'
    try {
        [void](Assert-OV1LowResourceLaunchHead -PrelaunchHead $matchingHead -ObservedHead $changedHead)
        $executionStarted = $true
        [IO.File]::WriteAllText($neverCreatedMarkerPath, 'not a real marker')
    } catch { }
    Assert-ReadinessTest (-not $executionStarted -and -not (Test-Path -LiteralPath $neverCreatedMarkerPath)) 'Launch-head mismatch did not fail before execution or consumption.'

    $successParentTracePath = Join-Path $testRoot 'parent-launch-success.jsonl'
    Write-TestParentLaunchTrace -Path $successParentTracePath -Stages @(
        'PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED',
        'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED', 'PID_PUBLICATION_SUCCEEDED'
    )
    $successParentTrace = Read-OV1LowResourceParentLaunchTrace -Path $successParentTracePath `
        -AttemptId $fixtureAttemptId -ExpectedParentPid 101
    Assert-ReadinessTest ($successParentTrace.state -eq 'AVAILABLE' -and
        $successParentTrace.returned_child_pid -eq 202 -and $successParentTrace.publication_succeeded -and
        $successParentTrace.records.Count -eq 5) 'Successful parent launch/PID publication stages were not durably parsed.'
    Remove-Item -LiteralPath $successParentTracePath -Force

    # 19-21. Every retained identity is captured once per PID/creation identity;
    # unavailable metadata remains explicit UNKNOWN and roles remain separate.
    $identitySnapshot = New-TestSnapshot -IncludeDescendant
    $identitySnapshot.processes = @($identitySnapshot.processes) + @([pscustomobject]@{
        pid = [uint32]303; parent_pid = [uint32]101; creation_filetime = [uint64]303
        creation_utc = 'fixture'; exit_filetime = [uint64]0; exit_utc = $null
        exit_code = [uint32]0; priority_class = [uint32]16384; metrics_complete = $true
        first_observed_phase = 'JOB_NOTIFICATION'; last_observed_phase = 'READINESS'
    })
    $lookupCounter = [pscustomobject]@{ count = 0 }
    $identityLookupFixture = {
        param([object]$Row)
        $lookupCounter.count++
        switch ([uint32]$Row.pid) {
            101 { return [pscustomobject]@{ state = 'OBSERVED'; creation_filetime = [uint64]101; image_path = 'C:\PowerShell\pwsh.exe'; command_line = 'pwsh.exe -NoProfile -File C:\temp\parent.ps1' } }
            202 { return [pscustomobject]@{ state = 'OBSERVED'; creation_filetime = [uint64]202; image_path = 'C:\PowerShell\pwsh.exe'; command_line = 'pwsh.exe -NoProfile -File C:\temp\descendant.ps1 --api-key SUPERSECRET password=MORESECRET' } }
            303 { return [pscustomobject]@{ state = 'OBSERVED'; creation_filetime = [uint64]303; image_path = 'C:\Windows\System32\helper.exe'; command_line = 'helper.exe --work' } }
        }
    }.GetNewClosure()
    $identityCache = @{}
    [void](Add-OV1LowResourceProcessIdentity -Snapshot $identitySnapshot -IdentityCache $identityCache -Lookup $identityLookupFixture)
    [void](Add-OV1LowResourceProcessIdentity -Snapshot $identitySnapshot -IdentityCache $identityCache -Lookup $identityLookupFixture)
    Assert-ReadinessTest ($lookupCounter.count -eq 3 -and $identitySnapshot.processes[0].identity_state -eq 'OBSERVED' -and $identitySnapshot.processes[1].identity_state -eq 'OBSERVED') 'Two-process identity metadata was absent or fetched more than once.'
    Assert-ReadinessTest ($identitySnapshot.processes[2].image_path -eq 'C:\Windows\System32\helper.exe' -and $identitySnapshot.processes[2].command_line -eq 'helper.exe --work') 'Third Job member identity was not captured.'
    [void](Set-OV1LowResourceProcessRoles -Snapshot $identitySnapshot -RootPid 101 -WriterPid 202 -ExpectedExecutable 'C:\PowerShell\pwsh.exe' -ParentScriptPath 'C:\temp\parent.ps1' -WriterScriptPath 'C:\temp\descendant.ps1')
    Assert-ReadinessTest ($identitySnapshot.processes[0].process_role -eq 'EXPECTED_POWERSHELL_ROOT' -and $identitySnapshot.processes[1].process_role -eq 'EXPECTED_READINESS_WRITER' -and $identitySnapshot.processes[2].process_role -eq 'UNEXPECTED_EXECUTABLE') 'Roles were not distinguished from verified executable identity.'
    Assert-ReadinessTest ($identitySnapshot.processes[1].command_line -notmatch 'SUPERSECRET|MORESECRET' -and $identitySnapshot.processes[1].command_line_sha256.Length -eq 64) 'Command-line secret redaction or forensic hash failed.'

    $unknownSnapshot = New-TestSnapshot -IncludeDescendant
    $unknownLookup = { param([object]$Row) [pscustomobject]@{ state = 'UNKNOWN'; error_code = 'ACCESS_DENIED' } }
    [void](Add-OV1LowResourceProcessIdentity -Snapshot $unknownSnapshot -IdentityCache @{} -Lookup $unknownLookup)
    Assert-ReadinessTest ($unknownSnapshot.processes[0].image_path -eq 'UNKNOWN' -and $unknownSnapshot.processes[0].command_line -eq 'UNKNOWN' -and
        $unknownSnapshot.processes[0].identity_state -eq 'UNKNOWN' -and
        $unknownSnapshot.processes[0].creation_identity_evidence.comparison_result -eq 'UNKNOWN') 'Unavailable process metadata was not explicitly UNKNOWN.'

    $modernMetadataSnapshot = [pscustomobject]@{ processes = @([pscustomobject]@{
        pid = [uint32]404; parent_pid = [uint32]101; creation_filetime = [uint64]134000000000000010
    }) }
    $modernMetadataLookup = {
        param([object]$Row)
        [pscustomobject]@{
            state = 'OBSERVED'; creation_filetime = [uint64]134000000000000000
            image_path = 'C:\PowerShell\pwsh.exe'; command_line = 'pwsh.exe -File C:\temp\writer.ps1'
        }
    }
    [void](Add-OV1LowResourceProcessIdentity -Snapshot $modernMetadataSnapshot -IdentityCache @{} -Lookup $modernMetadataLookup)
    Assert-ReadinessTest ($modernMetadataSnapshot.processes[0].identity_state -eq 'OBSERVED' -and
        $modernMetadataSnapshot.processes[0].creation_identity_evidence.absolute_delta_ticks -eq '10') 'A valid modern CIM/native FILETIME delta did not enrich process metadata.'

    $mismatchSnapshot = New-TestSnapshot -IncludeDescendant
    $mismatchLookup = { param([object]$Row) [pscustomobject]@{ state = 'OBSERVED'; creation_filetime = [uint64]999; image_path = 'C:\wrong.exe'; command_line = 'wrong.exe' } }
    [void](Add-OV1LowResourceProcessIdentity -Snapshot $mismatchSnapshot -IdentityCache @{} -Lookup $mismatchLookup)
    Assert-ReadinessTest ($mismatchSnapshot.processes[0].identity_state -eq 'UNKNOWN' -and
        $mismatchSnapshot.processes[0].identity_error -eq 'CREATION_IDENTITY_MISMATCH' -and
        $mismatchSnapshot.processes[0].image_path -eq 'UNKNOWN' -and
        $mismatchSnapshot.processes[0].command_line -eq 'UNKNOWN' -and
        $mismatchSnapshot.processes[0].creation_identity_evidence.native_creation_filetime -eq '101' -and
        $mismatchSnapshot.processes[0].creation_identity_evidence.cim_creation_filetime -eq '999' -and
        $mismatchSnapshot.processes[0].creation_identity_evidence.absolute_delta_ticks -eq '898' -and
        $mismatchSnapshot.processes[0].creation_identity_evidence.allowed_delta_ticks -eq '10' -and
        $mismatchSnapshot.processes[0].creation_identity_evidence.comparison_result -eq 'CREATION_IDENTITY_MISMATCH') 'Mismatch failed to preserve exact identity evidence or enriched metadata despite a mismatch.'
    $mismatchCompact = ConvertTo-OV1LowResourceCompactSnapshot -Snapshot $mismatchSnapshot
    Assert-ReadinessTest ($mismatchCompact.processes[0].creation_identity_evidence.native_creation_filetime -eq '101' -and
        $mismatchCompact.processes[0].creation_identity_evidence.absolute_delta_ticks -eq '898') 'Exact identity mismatch evidence was dropped from the durable compact process snapshot.'

    $modernMismatchSnapshot = [pscustomobject]@{ processes = @([pscustomobject]@{
        pid = [uint32]405; parent_pid = [uint32]101; creation_filetime = [uint64]134000000000000011
    }) }
    $modernMismatchLookup = {
        param([object]$Row)
        [pscustomobject]@{
            state = 'OBSERVED'; creation_filetime = [uint64]134000000000000000
            image_path = 'C:\wrong.exe'; command_line = 'wrong.exe --token DO_NOT_CAPTURE'
        }
    }
    [void](Add-OV1LowResourceProcessIdentity -Snapshot $modernMismatchSnapshot -IdentityCache @{} -Lookup $modernMismatchLookup)
    Assert-ReadinessTest ($modernMismatchSnapshot.processes[0].identity_state -eq 'UNKNOWN' -and
        $modernMismatchSnapshot.processes[0].image_path -eq 'UNKNOWN' -and
        $modernMismatchSnapshot.processes[0].command_line -eq 'UNKNOWN' -and
        $modernMismatchSnapshot.processes[0].creation_identity_evidence.native_creation_filetime -eq '134000000000000011' -and
        $modernMismatchSnapshot.processes[0].creation_identity_evidence.cim_creation_filetime -eq '134000000000000000' -and
        $modernMismatchSnapshot.processes[0].creation_identity_evidence.absolute_delta_ticks -eq '11') 'Modern mismatch evidence lost exact FILETIME values or exposed metadata.'

    # 22-31. Parent launch/PID publication is a causal attribution state machine.
    $fallbackSnapshot = New-TestSnapshot -IncludeDescendant
    $ambiguousSnapshot = New-TestSnapshot -IncludeDescendant
    $ambiguousSnapshot.processes = @($ambiguousSnapshot.processes) + @([pscustomobject]@{
        pid = [uint32]303; parent_pid = [uint32]101; creation_filetime = [uint64]303
        exit_filetime = [uint64]0; exit_code = [uint32]0; priority_class = [uint32]16384; metrics_complete = $true
    })
    $noLaunchTrace = Read-OV1LowResourceParentLaunchTrace -Path (Join-Path $testRoot 'absent-parent-trace.jsonl') `
        -AttemptId $fixtureAttemptId -ExpectedParentPid 101
    $noLaunchOne = Resolve-OV1LowResourceWriterAttribution -Snapshot $fallbackSnapshot -RootPid 101 `
        -PidFilePresent $false -PidFileValue $null -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) `
        -ParentLaunchTrace $noLaunchTrace
    $noLaunchMultiple = Resolve-OV1LowResourceWriterAttribution -Snapshot $ambiguousSnapshot -RootPid 101 `
        -PidFilePresent $false -PidFileValue $null -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) `
        -ParentLaunchTrace $noLaunchTrace
    Assert-ReadinessTest ($noLaunchOne.attribution_state -eq 'CHILD_LAUNCH_NOT_STARTED' -and
        $noLaunchOne.writer_pid_source -eq 'UNKNOWN' -and $noLaunchOne.parent_attribution_state -eq 'NOT_STARTED') 'A pre-launch single Job child was inferred as the readiness writer.'
    Assert-ReadinessTest ($noLaunchMultiple.attribution_state -eq 'CHILD_LAUNCH_NOT_STARTED' -and
        $noLaunchMultiple.attribution_state -ne 'AMBIGUOUS_WRITER') 'Multiple pre-launch Job children caused premature ambiguity.'

    $launchStartedPath = Join-Path $testRoot 'launch-started-pending.jsonl'
    Write-TestParentLaunchTrace -Path $launchStartedPath -Stages @('PARENT_CHILD_LAUNCH_STARTED')
    $launchStartedTrace = Read-OV1LowResourceParentLaunchTrace -Path $launchStartedPath `
        -AttemptId $fixtureAttemptId -ExpectedParentPid 101
    $launchStartedOne = Resolve-OV1LowResourceWriterAttribution -Snapshot $fallbackSnapshot -RootPid 101 `
        -PidFilePresent $false -PidFileValue $null -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) `
        -ParentLaunchTrace $launchStartedTrace
    $launchStartedMultiple = Resolve-OV1LowResourceWriterAttribution -Snapshot $ambiguousSnapshot -RootPid 101 `
        -PidFilePresent $false -PidFileValue $null -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) `
        -ParentLaunchTrace $launchStartedTrace
    Assert-ReadinessTest ($launchStartedOne.attribution_state -eq 'EXPLICIT_ATTRIBUTION_PENDING' -and
        $launchStartedOne.explicit_pid_attribution_pending -and $launchStartedOne.writer_pid_source -eq 'UNKNOWN') 'A single child was selected while Start-Process return was pending.'
    Assert-ReadinessTest ($launchStartedMultiple.attribution_state -eq 'EXPLICIT_ATTRIBUTION_PENDING' -and
        $launchStartedMultiple.attribution_state -ne 'AMBIGUOUS_WRITER') 'Multiple children were adjudicated while Start-Process return was pending.'

    $returnedPendingPath = Join-Path $testRoot 'launch-returned-pending.jsonl'
    Write-TestParentLaunchTrace -Path $returnedPendingPath -Stages @(
        'PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED', 'PARENT_CHILD_PID_OBSERVED'
    )
    $returnedPendingTrace = Read-OV1LowResourceParentLaunchTrace -Path $returnedPendingPath `
        -AttemptId $fixtureAttemptId -ExpectedParentPid 101
    $returnedPendingOne = Resolve-OV1LowResourceWriterAttribution -Snapshot $fallbackSnapshot -RootPid 101 `
        -PidFilePresent $false -PidFileValue $null -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) `
        -ParentLaunchTrace $returnedPendingTrace
    $returnedPendingMultiple = Resolve-OV1LowResourceWriterAttribution -Snapshot $ambiguousSnapshot -RootPid 101 `
        -PidFilePresent $false -PidFileValue $null -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) `
        -ParentLaunchTrace $returnedPendingTrace
    Assert-ReadinessTest ($returnedPendingOne.parent_attribution_state -eq 'LAUNCH_RETURNED_PID_KNOWN' -and
        $returnedPendingOne.attribution_state -eq 'EXPLICIT_ATTRIBUTION_PENDING' -and
        $returnedPendingOne.expected_writer_pid -eq 0) 'Parent return was treated as completed PID publication.'
    Assert-ReadinessTest ($returnedPendingMultiple.attribution_state -eq 'EXPLICIT_ATTRIBUTION_PENDING') 'Multiple children were adjudicated after Process.Id return but before PID publication.'

    $publicationPendingPath = Join-Path $testRoot 'pid-publication-pending.jsonl'
    Write-TestParentLaunchTrace -Path $publicationPendingPath -Stages @(
        'PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED',
        'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED'
    )
    $publicationPendingTrace = Read-OV1LowResourceParentLaunchTrace -Path $publicationPendingPath `
        -AttemptId $fixtureAttemptId -ExpectedParentPid 101
    foreach ($candidate in @($fallbackSnapshot, $ambiguousSnapshot)) {
        $pendingAttribution = Resolve-OV1LowResourceWriterAttribution -Snapshot $candidate -RootPid 101 `
            -PidFilePresent $false -PidFileValue $null -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) `
            -ParentLaunchTrace $publicationPendingTrace
        Assert-ReadinessTest ($pendingAttribution.attribution_state -eq 'EXPLICIT_ATTRIBUTION_PENDING' -and
            $pendingAttribution.parent_attribution_state -eq 'PID_PUBLICATION_PENDING') 'PID publication pending caused fallback or terminal ambiguity.'
    }
    $earlyPublishedPidPath = Join-Path $testRoot 'pid-visible-before-success.txt'
    [IO.File]::WriteAllText($earlyPublishedPidPath, '202', [Text.UTF8Encoding]::new($false))
    $pendingWithPidFile = Resolve-OV1LowResourceWriterAttribution -Snapshot $ambiguousSnapshot -RootPid 101 `
        -PidFilePresent $true -PidFileValue '202' -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) `
        -ParentLaunchTrace $publicationPendingTrace
    Assert-ReadinessTest ($pendingWithPidFile.attribution_state -eq 'EXPLICIT_ATTRIBUTION_PENDING' -and
        $pendingWithPidFile.expected_writer_pid -eq 0) 'PID-file visibility before durable publication success bypassed the parent trace.'

    $unknownTracePath = Join-Path $testRoot 'parent-trace-partial-before-first-record.jsonl'
    [IO.File]::WriteAllText($unknownTracePath, '{"schema":', [Text.UTF8Encoding]::new($false))
    $unknownParentTrace = Read-OV1LowResourceParentLaunchTrace -Path $unknownTracePath `
        -AttemptId $fixtureAttemptId -ExpectedParentPid 101
    $unknownAttribution = Resolve-OV1LowResourceWriterAttribution -Snapshot $ambiguousSnapshot -RootPid 101 `
        -PidFilePresent $false -PidFileValue $null -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) `
        -ParentLaunchTrace $unknownParentTrace
    Assert-ReadinessTest ($unknownAttribution.parent_attribution_state -eq 'UNKNOWN' -and
        $unknownAttribution.attribution_state -eq 'EXPLICIT_ATTRIBUTION_PENDING') 'An incomplete initial parent trace was treated as a terminal attribution state.'
    $malformedParentTracePath = Join-Path $testRoot 'parent-trace-malformed.jsonl'
    [IO.File]::WriteAllText($malformedParentTracePath, '{malformed-record}' + "`n", [Text.UTF8Encoding]::new($false))
    $malformedParentTrace = Read-OV1LowResourceParentLaunchTrace -Path $malformedParentTracePath `
        -AttemptId $fixtureAttemptId -ExpectedParentPid 101
    Assert-ReadinessTest ($malformedParentTrace.state -eq 'INVALID' -and
        $malformedParentTrace.error_code -eq 'MALFORMED_RECORD') 'A malformed parent trace failed to return a typed fail-closed state.'

    $explicitEvidence = New-TestPublishedParentEvidence -Name 'explicit-multiple'
    $explicitTrace = Read-OV1LowResourceParentLaunchTrace -Path $explicitEvidence.trace_path `
        -AttemptId $fixtureAttemptId -ExpectedParentPid 101
    $pidAttribution = Resolve-OV1LowResourceWriterAttribution -Snapshot $ambiguousSnapshot -RootPid 101 `
        -PidFilePresent $true -PidFileValue '202' -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) `
        -ParentLaunchTrace $explicitTrace
    Assert-ReadinessTest ($pidAttribution.writer_pid_source -eq 'PID_FILE' -and
        $pidAttribution.expected_writer_pid -eq 202 -and $pidAttribution.pid_file_present -and
        $pidAttribution.parent_attribution_state -eq 'PID_PUBLISHED') 'Published explicit PID did not bind its writer among multiple Job children.'

    $mismatchPath = Join-Path $testRoot 'parent-pid-disagreement.jsonl'
    Write-TestParentLaunchTrace -Path $mismatchPath -ReturnedChildPid 303 -Stages @(
        'PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED',
        'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED', 'PID_PUBLICATION_SUCCEEDED'
    )
    $mismatchParentTrace = Read-OV1LowResourceParentLaunchTrace -Path $mismatchPath `
        -AttemptId $fixtureAttemptId -ExpectedParentPid 101
    $parentPidDisagreement = Resolve-OV1LowResourceWriterAttribution -Snapshot $ambiguousSnapshot `
        -RootPid 101 -PidFilePresent $true -PidFileValue '202' `
        -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) -ParentLaunchTrace $mismatchParentTrace
    Assert-ReadinessTest ($parentPidDisagreement.attribution_state -eq 'WRITER_IDENTITY_INVALID') 'PID file silently overrode a different Start-Process returned PID.'

    $publicationFailurePath = Join-Path $testRoot 'parent-publication-failure.jsonl'
    Write-TestParentLaunchTrace -Path $publicationFailurePath -Stages @(
        'PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED',
        'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED', 'PID_PUBLICATION_EXCEPTION'
    )
    $publicationFailureTrace = Read-OV1LowResourceParentLaunchTrace -Path $publicationFailurePath `
        -AttemptId $fixtureAttemptId -ExpectedParentPid 101
    $publicationFailureAttribution = Resolve-OV1LowResourceWriterAttribution -Snapshot $fallbackSnapshot `
        -RootPid 101 -PidFilePresent $false -PidFileValue $null `
        -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) -ParentLaunchTrace $publicationFailureTrace
    Assert-ReadinessTest ($publicationFailureAttribution.attribution_state -eq 'PID_PUBLICATION_EXCEPTION' -and
        $publicationFailureAttribution.writer_pid_source -eq 'PARENT_RETURNED' -and
        $publicationFailureTrace.records[-1].error_type -eq 'System.IO.IOException') 'PID publication failure did not retain a typed terminal result.'
    $publicationFailureAmbiguous = Resolve-OV1LowResourceWriterAttribution -Snapshot $ambiguousSnapshot `
        -RootPid 101 -PidFilePresent $false -PidFileValue $null `
        -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) -ParentLaunchTrace $publicationFailureTrace
    Assert-ReadinessTest ($publicationFailureAmbiguous.attribution_state -eq 'AMBIGUOUS_WRITER' -and
        $publicationFailureAmbiguous.parent_returned_pid -eq 202 -and
        $publicationFailureAmbiguous.parent_attribution_state -eq 'PID_PUBLICATION_FAILED') 'Multiple children were not ambiguous after terminal PID-publication failure.'
    $invalidPidAmbiguous = Resolve-OV1LowResourceWriterAttribution -Snapshot $ambiguousSnapshot `
        -RootPid 101 -PidFilePresent $true -PidFileValue 'invalid' `
        -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) -ParentLaunchTrace $explicitTrace
    Assert-ReadinessTest ($invalidPidAmbiguous.attribution_state -eq 'AMBIGUOUS_WRITER') 'An invalid PID file bypassed final multi-child ambiguity.'

    $launchFailurePath = Join-Path $testRoot 'parent-launch-failure.jsonl'
    Write-TestParentLaunchTrace -Path $launchFailurePath -Stages @('PARENT_CHILD_LAUNCH_STARTED', 'PARENT_LAUNCH_EXCEPTION')
    $launchFailureTrace = Read-OV1LowResourceParentLaunchTrace -Path $launchFailurePath `
        -AttemptId $fixtureAttemptId -ExpectedParentPid 101
    $launchFailureAttribution = Resolve-OV1LowResourceWriterAttribution -Snapshot $fallbackSnapshot `
        -RootPid 101 -PidFilePresent $false -PidFileValue $null `
        -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) -ParentLaunchTrace $launchFailureTrace
    Assert-ReadinessTest ($launchFailureAttribution.attribution_state -eq 'PARENT_LAUNCH_EXCEPTION' -and
        $launchFailureAttribution.writer_pid_source -eq 'UNKNOWN' -and
        $launchFailureAttribution.parent_attribution_state -eq 'LAUNCH_FAILED' -and
        -not $launchFailureTrace.publication_exception) 'Single-child launch failure lost its typed terminal result or fell back to topology.'
    $launchFailureAmbiguous = Resolve-OV1LowResourceWriterAttribution -Snapshot $ambiguousSnapshot `
        -RootPid 101 -PidFilePresent $false -PidFileValue $null `
        -PidFileReadTime ([DateTime]::UtcNow.ToString('o')) -ParentLaunchTrace $launchFailureTrace
    Assert-ReadinessTest ($launchFailureAmbiguous.attribution_state -eq 'AMBIGUOUS_WRITER') 'Multiple children were not ambiguous after terminal launch failure.'

    $pendingContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 0; descendant_pid = [uint32]0
        descendant_alive = $false; snapshot = $ambiguousSnapshot; artifact = (New-TestArtifact)
    }
    $pendingTimeout = Invoke-TestReadinessWait -Context $pendingContext -TimeoutMilliseconds 50 `
        -ArtifactPath $artifactPath -ParentLaunchTracePath $launchStartedPath
    Assert-ReadinessTest ($pendingTimeout.state -eq 'DESCENDANT_READINESS_TIMEOUT' -and
        $pendingTimeout.failure_code -eq 'EXPLICIT_ATTRIBUTION_PENDING_AT_TIMEOUT' -and
        $pendingTimeout.parent_attribution_state -eq 'LAUNCH_STARTED_PENDING_RETURN' -and
        $pendingTimeout.poll_trace[-1].parent_attribution_state -eq 'LAUNCH_STARTED_PENDING_RETURN') 'Pending explicit attribution timed out as ambiguity instead of its bounded pending outcome.'
    $notStartedContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 0; descendant_pid = [uint32]0
        descendant_alive = $false; snapshot = $fallbackSnapshot; artifact = (New-TestArtifact)
    }
    $notStartedTimeout = Invoke-TestReadinessWait -Context $notStartedContext -TimeoutMilliseconds 50 `
        -ArtifactPath $artifactPath -ParentLaunchTracePath (Join-Path $testRoot 'absent-wait-parent-trace.jsonl')
    Assert-ReadinessTest ($notStartedTimeout.failure_code -eq 'CHILD_LAUNCH_NOT_STARTED' -and
        $notStartedTimeout.writer_pid_source -eq 'UNKNOWN') 'A pre-launch child was attributed during the bounded wait.'

    # Phase timers share the existing unqualified bound, but each starts at its
    # first causal observation and cannot be reset by repeated/stale trace reads.
    $phasePrelaunchContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; elapsed_by_poll = @([long]0, [long]1499, [long]1500)
        publish_on_poll = 0; descendant_pid = [uint32]0; descendant_alive = $false
        snapshot = $fallbackSnapshot; artifact = (New-TestArtifact)
    }
    $phasePrelaunch = Invoke-TestReadinessWait -Context $phasePrelaunchContext -TimeoutMilliseconds 1500 `
        -ArtifactPath $artifactPath -ParentLaunchTracePath (Join-Path $testRoot 'phase-prelaunch-absent.jsonl')
    Assert-ReadinessTest ($phasePrelaunch.failure_code -eq 'CHILD_LAUNCH_NOT_STARTED' -and
        $phasePrelaunch.timeout_phase -eq 'PRE_LAUNCH' -and
        $phasePrelaunch.timeout_phase_elapsed_ms -eq 1500 -and
        $phasePrelaunch.timeout_overall_elapsed_ms -eq 1500 -and
        $phasePrelaunch.phase_history.Count -eq 1) 'PRE_LAUNCH did not reach its own finite bound with a typed outcome.'

    $phaseAttributionPath = Join-Path $testRoot 'phase-attribution-bound.jsonl'
    $phaseAttributionContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0
        elapsed_by_poll = @([long]0, [long]1499, [long]1499, [long]2998, [long]2999)
        publish_on_poll = 0; descendant_pid = [uint32]0; descendant_alive = $false
        snapshot = $fallbackSnapshot; artifact = (New-TestArtifact)
        parent_trace_path = $phaseAttributionPath
        parent_stages_by_poll = @{ 3 = @('PARENT_CHILD_LAUNCH_STARTED') }
    }
    $phaseAttribution = Invoke-TestReadinessWait -Context $phaseAttributionContext -TimeoutMilliseconds 1500 `
        -ArtifactPath $artifactPath -ParentLaunchTracePath $phaseAttributionPath
    Assert-ReadinessTest ($phaseAttribution.failure_code -eq 'EXPLICIT_ATTRIBUTION_PENDING_AT_TIMEOUT' -and
        $phaseAttribution.timeout_phase -eq 'EXPLICIT_ATTRIBUTION' -and
        $phaseAttribution.phase_history[0].phase_ended_elapsed_ms -eq 1499 -and
        $phaseAttribution.phase_history[1].phase_started_elapsed_ms -eq 1499 -and
        $phaseAttribution.poll_trace[3].overall_elapsed_ms -eq 2998 -and
        $phaseAttribution.poll_trace[3].phase_elapsed_ms -eq 1499 -and
        $phaseAttribution.timeout_phase_elapsed_ms -eq 1500) 'A 1499-ms PRE_LAUNCH interval consumed the fresh EXPLICIT_ATTRIBUTION budget.'

    $phaseRepeatLaunchPath = Join-Path $testRoot 'phase-repeat-launch.jsonl'
    Write-TestParentLaunchTrace -Path $phaseRepeatLaunchPath -Stages @('PARENT_CHILD_LAUNCH_STARTED')
    $phaseRepeatLaunchContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; elapsed_by_poll = @([long]0, [long]1499, [long]1500)
        publish_on_poll = 0; descendant_pid = [uint32]0; descendant_alive = $false
        snapshot = $fallbackSnapshot; artifact = (New-TestArtifact)
    }
    $phaseRepeatLaunch = Invoke-TestReadinessWait -Context $phaseRepeatLaunchContext -TimeoutMilliseconds 1500 `
        -ArtifactPath $artifactPath -ParentLaunchTracePath $phaseRepeatLaunchPath
    Assert-ReadinessTest ($phaseRepeatLaunch.timeout_phase -eq 'EXPLICIT_ATTRIBUTION' -and
        $phaseRepeatLaunch.timeout_phase_started_elapsed_ms -eq 0 -and
        $phaseRepeatLaunch.timeout_phase_elapsed_ms -eq 1500 -and
        $phaseRepeatLaunch.poll_trace.Count -eq 3) 'Repeated observation of PARENT_CHILD_LAUNCH_STARTED reset its phase timer.'

    $phaseDuplicateLaunchPath = Join-Path $testRoot 'phase-duplicate-launch-record.jsonl'
    $phaseDuplicateLaunchContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; elapsed_by_poll = @([long]0, [long]1499)
        publish_on_poll = 0; descendant_pid = [uint32]0; descendant_alive = $false
        snapshot = $fallbackSnapshot; artifact = (New-TestArtifact); parent_trace_path = $phaseDuplicateLaunchPath
        parent_stages_by_poll = @{
            1 = @('PARENT_CHILD_LAUNCH_STARTED')
            2 = @('PARENT_CHILD_LAUNCH_STARTED')
        }
    }
    $phaseDuplicateLaunch = Invoke-TestReadinessWait -Context $phaseDuplicateLaunchContext -TimeoutMilliseconds 1500 `
        -ArtifactPath $artifactPath -ParentLaunchTracePath $phaseDuplicateLaunchPath
    Assert-ReadinessTest ($phaseDuplicateLaunch.failure_code -eq 'PARENT_LAUNCH_TRACE_INVALID' -and
        $phaseDuplicateLaunch.phase -eq 'EXPLICIT_ATTRIBUTION' -and
        $phaseDuplicateLaunch.phase_started_elapsed_ms -eq 0 -and
        $phaseDuplicateLaunch.overall_elapsed_ms -eq 1499) 'Duplicate PARENT_CHILD_LAUNCH_STARTED records were accepted or reset phase timing.'

    $phaseStalePath = Join-Path $testRoot 'phase-stale-parent-trace.jsonl'
    $phaseStaleContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; elapsed_by_poll = @([long]0, [long]1499, [long]1500)
        publish_on_poll = 0; descendant_pid = [uint32]0; descendant_alive = $false
        snapshot = $fallbackSnapshot; artifact = (New-TestArtifact); parent_trace_path = $phaseStalePath
        parent_stages_by_poll = @{ 1 = @('PARENT_CHILD_LAUNCH_STARTED') }
        parent_trace_remove_on_poll = @(2)
    }
    $phaseStale = Invoke-TestReadinessWait -Context $phaseStaleContext -TimeoutMilliseconds 1500 `
        -ArtifactPath $artifactPath -ParentLaunchTracePath $phaseStalePath
    Assert-ReadinessTest ($phaseStale.timeout_phase -eq 'EXPLICIT_ATTRIBUTION' -and
        $phaseStale.timeout_phase_started_elapsed_ms -eq 0 -and
        $phaseStale.poll_trace[1].parent_attribution_state -eq 'NOT_STARTED' -and
        $phaseStale.poll_trace[1].phase -eq 'EXPLICIT_ATTRIBUTION' -and
        $phaseStale.failure_code -eq 'EXPLICIT_ATTRIBUTION_PENDING_AT_TIMEOUT') 'A stale/backward parent trace regressed the phase or restarted its timer.'

    $phaseLaunchFailurePath = Join-Path $testRoot 'phase-launch-terminal-failure.jsonl'
    Write-TestParentLaunchTrace -Path $phaseLaunchFailurePath -Stages @(
        'PARENT_CHILD_LAUNCH_STARTED', 'PARENT_LAUNCH_EXCEPTION'
    )
    $phaseLaunchFailureContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; elapsed_by_poll = @([long]25)
        publish_on_poll = 0; descendant_pid = [uint32]0; descendant_alive = $false
        snapshot = (New-TestSnapshot -IncludeDescendant); artifact = (New-TestArtifact)
    }
    $phaseLaunchFailure = Invoke-TestReadinessWait -Context $phaseLaunchFailureContext -TimeoutMilliseconds 1500 `
        -ArtifactPath $artifactPath -ParentLaunchTracePath $phaseLaunchFailurePath
    Assert-ReadinessTest ($phaseLaunchFailure.failure_code -eq 'PARENT_LAUNCH_EXCEPTION' -and
        $phaseLaunchFailure.phase -eq 'EXPLICIT_ATTRIBUTION' -and
        $phaseLaunchFailure.timeout_phase -eq $null) 'A typed terminal launch failure lost its existing outcome or was treated as a timeout.'

    $phasePublicationFailurePath = Join-Path $testRoot 'phase-publication-terminal-failure.jsonl'
    Write-TestParentLaunchTrace -Path $phasePublicationFailurePath -Stages @(
        'PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED',
        'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED', 'PID_PUBLICATION_EXCEPTION'
    )
    $phasePublicationFailureContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; elapsed_by_poll = @([long]25)
        publish_on_poll = 0; descendant_pid = [uint32]202; descendant_alive = $false
        snapshot = (New-TestSnapshot -IncludeDescendant); artifact = (New-TestArtifact)
    }
    $phasePublicationFailure = Invoke-TestReadinessWait -Context $phasePublicationFailureContext -TimeoutMilliseconds 1500 `
        -ArtifactPath $artifactPath -ParentLaunchTracePath $phasePublicationFailurePath
    Assert-ReadinessTest ($phasePublicationFailure.failure_code -eq 'PID_PUBLICATION_EXCEPTION' -and
        $phasePublicationFailure.phase -eq 'EXPLICIT_ATTRIBUTION' -and
        $phasePublicationFailure.timeout_phase -eq $null) 'A typed terminal PID-publication failure lost its existing outcome or was treated as a timeout.'

    # e054-like monotonic timestamps: the earlier pre-launch interval cannot
    # make 403 ms of explicit attribution time out at 1548 ms overall.
    $phaseHistoricalTracePath = Join-Path $testRoot 'phase-e054-parent-trace.jsonl'
    $phaseHistoricalPidPath = Join-Path $testRoot 'phase-e054-writer.pid'
    $phaseHistoricalStagePath = Join-Path $testRoot 'phase-e054-writer-stages.jsonl'
    Write-TestWriterStageTrace -Path $phaseHistoricalStagePath -Stages @(
        'WRITER_PROCESS_ENTERED', 'ARGUMENTS_PARSED', 'ENVIRONMENT_READ',
        'PRIORITY_READ', 'PUBLICATION_STARTED'
    )
    $phaseHistoricalWriterSnapshot = New-TestSnapshot -IncludeDescendant
    $phaseHistoricalContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0
        elapsed_by_poll = @([long]840, [long]968, [long]1042, [long]1130, [long]1145, [long]1548, [long]1700)
        publish_on_poll = 7; descendant_pid = [uint32]202; descendant_alive = $true
        snapshot = $fallbackSnapshot; artifact = (New-TestArtifact)
        stage_trace_path = $phaseHistoricalStagePath; stage_success_on_poll = 7
        parent_trace_path = $phaseHistoricalTracePath
        parent_stages_by_poll = @{
            5 = @('PARENT_CHILD_LAUNCH_STARTED')
            7 = @('PARENT_CHILD_LAUNCH_RETURNED', 'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED', 'PID_PUBLICATION_SUCCEEDED')
        }
        snapshot_by_poll = @{ 6 = $phaseHistoricalWriterSnapshot; 7 = $phaseHistoricalWriterSnapshot }
        pid_file_on_poll = 7; writer_pid_path = $phaseHistoricalPidPath; pid_file_value = '202'
    }
    $phaseHistorical = Invoke-TestReadinessWait -Context $phaseHistoricalContext -TimeoutMilliseconds 1500 -ArtifactPath $artifactPath `
        -WriterPidPath $phaseHistoricalPidPath -WriterStageTracePath $phaseHistoricalStagePath `
        -ParentLaunchTracePath $phaseHistoricalTracePath
    Assert-ReadinessTest ($phaseHistorical.state -eq 'DESCENDANT_READY' -and
        $phaseHistorical.poll_trace[5].overall_elapsed_ms -eq 1548 -and
        $phaseHistorical.poll_trace[5].phase -eq 'EXPLICIT_ATTRIBUTION' -and
        $phaseHistorical.poll_trace[5].phase_elapsed_ms -eq 403 -and
        $phaseHistorical.phase_history.Count -eq 3 -and
        $phaseHistorical.phase_history[1].phase_started_elapsed_ms -eq 1145 -and
        $phaseHistorical.phase_history[2].phase_started_elapsed_ms -eq 1700) `
        ("The e054-like sequence timed out early or advanced without authoritative PID publication: state={0}, code={1}, phase={2}, overall={3}, phase_elapsed={4}, polls={5}, history={6}" -f `
            $phaseHistorical.state, $phaseHistorical.failure_code, $phaseHistorical.phase,
            $phaseHistorical.overall_elapsed_ms, $phaseHistorical.phase_elapsed_ms,
            $phaseHistorical.observation_count, (($phaseHistorical.phase_history | ConvertTo-Json -Depth 4 -Compress)))

    # PID publication at 1499 ms starts a fresh writer window. At 4497 ms
    # overall, that third phase has used only 1499 ms and must keep polling.
    $phaseWriterTracePath = Join-Path $testRoot 'phase-writer-bound-parent.jsonl'
    $phaseWriterPidPath = Join-Path $testRoot 'phase-writer-bound.pid'
    $phaseWriterStagePath = Join-Path $testRoot 'phase-writer-bound-stages.jsonl'
    Write-TestWriterStageTrace -Path $phaseWriterStagePath -Stages @('WRITER_PROCESS_ENTERED')
    $phaseWriterContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0
        elapsed_by_poll = @([long]0, [long]1499, [long]2998, [long]4497, [long]4498)
        publish_on_poll = 0; descendant_pid = [uint32]202; descendant_alive = $true
        snapshot = (New-TestSnapshot -IncludeDescendant); artifact = (New-TestArtifact)
        stage_trace_path = $phaseWriterStagePath; parent_trace_path = $phaseWriterTracePath
        parent_stages_by_poll = @{
            2 = @('PARENT_CHILD_LAUNCH_STARTED')
            3 = @('PARENT_CHILD_LAUNCH_RETURNED', 'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED', 'PID_PUBLICATION_SUCCEEDED')
        }
        pid_file_on_poll = 3; writer_pid_path = $phaseWriterPidPath; pid_file_value = '202'
    }
    if ([IO.File]::Exists($artifactPath)) { [IO.File]::Delete($artifactPath) }
    $phaseWriter = Invoke-TestReadinessWait -Context $phaseWriterContext -TimeoutMilliseconds 1500 `
        -ArtifactPath $artifactPath -WriterPidPath $phaseWriterPidPath `
        -WriterStageTracePath $phaseWriterStagePath -ParentLaunchTracePath $phaseWriterTracePath
    Assert-ReadinessTest ($phaseWriter.failure_code -eq 'WRITER_ENTERED_NOT_PUBLISHED' -and
        $phaseWriter.timeout_phase -eq 'WRITER_READINESS' -and
        $phaseWriter.phase_history[1].phase_started_elapsed_ms -eq 1499 -and
        $phaseWriter.phase_history[2].phase_started_elapsed_ms -eq 2998 -and
        $phaseWriter.poll_trace[3].overall_elapsed_ms -eq 4497 -and
        $phaseWriter.poll_trace[3].phase_elapsed_ms -eq 1499 -and
        $phaseWriter.timeout_phase_elapsed_ms -eq 1500) `
        ("A 1499-ms attribution interval consumed the fresh WRITER_READINESS budget: state={0}, code={1}, timeout_phase={2}, overall={3}, phase_elapsed={4}, history={5}" -f `
            $phaseWriter.state, $phaseWriter.failure_code, $phaseWriter.timeout_phase,
            $phaseWriter.overall_elapsed_ms, $phaseWriter.phase_elapsed_ms,
            (($phaseWriter.phase_history | ConvertTo-Json -Depth 4 -Compress)))

    $phaseRepeatPublishedPath = Join-Path $testRoot 'phase-repeat-published-parent.jsonl'
    $phaseRepeatPublishedPidPath = Join-Path $testRoot 'phase-repeat-published.pid'
    $phaseRepeatPublishedStagePath = Join-Path $testRoot 'phase-repeat-published-stages.jsonl'
    Write-TestParentLaunchTrace -Path $phaseRepeatPublishedPath -Stages @(
        'PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED',
        'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED', 'PID_PUBLICATION_SUCCEEDED'
    )
    [IO.File]::WriteAllText($phaseRepeatPublishedPidPath, '202', [Text.UTF8Encoding]::new($false))
    Write-TestWriterStageTrace -Path $phaseRepeatPublishedStagePath -Stages @('WRITER_PROCESS_ENTERED')
    $phaseRepeatPublishedContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; elapsed_by_poll = @([long]0, [long]1499, [long]1500)
        publish_on_poll = 0; descendant_pid = [uint32]202; descendant_alive = $true
        snapshot = (New-TestSnapshot -IncludeDescendant); artifact = (New-TestArtifact)
    }
    if ([IO.File]::Exists($artifactPath)) { [IO.File]::Delete($artifactPath) }
    $phaseRepeatPublished = Invoke-TestReadinessWait -Context $phaseRepeatPublishedContext -TimeoutMilliseconds 1500 `
        -ArtifactPath $artifactPath -WriterPidPath $phaseRepeatPublishedPidPath `
        -WriterStageTracePath $phaseRepeatPublishedStagePath -ParentLaunchTracePath $phaseRepeatPublishedPath
    Assert-ReadinessTest ($phaseRepeatPublished.failure_code -eq 'WRITER_ENTERED_NOT_PUBLISHED' -and
        $phaseRepeatPublished.timeout_phase -eq 'WRITER_READINESS' -and
        $phaseRepeatPublished.timeout_phase_started_elapsed_ms -eq 0 -and
        $phaseRepeatPublished.timeout_phase_elapsed_ms -eq 1500) 'Repeated PID-publication observations reset the writer-readiness timer.'

    $phaseUnknownParentPath = Join-Path $testRoot 'phase-unknown-parent.jsonl'
    $phaseUnknownPidPath = Join-Path $testRoot 'phase-unknown.pid'
    $phaseUnknownStagePath = Join-Path $testRoot 'phase-unknown-stages.jsonl'
    Write-TestParentLaunchTrace -Path $phaseUnknownParentPath -Stages @(
        'PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED',
        'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED', 'PID_PUBLICATION_SUCCEEDED'
    )
    [IO.File]::WriteAllText($phaseUnknownPidPath, '202', [Text.UTF8Encoding]::new($false))
    Write-TestWriterStageTrace -Path $phaseUnknownStagePath -Stages @('WRITER_PROCESS_ENTERED')
    $phaseUnknownContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; elapsed_by_poll = @([long]0, [long]20)
        publish_on_poll = 0; descendant_pid = [uint32]202; descendant_alive = $true
        snapshot = (New-TestSnapshot -IncludeDescendant); artifact = (New-TestArtifact)
        parent_trace_path = $phaseUnknownParentPath; parent_trace_text_by_poll = @{ 2 = '{"partial":' }
    }
    $phaseUnknown = Invoke-TestReadinessWait -Context $phaseUnknownContext -TimeoutMilliseconds 1500 `
        -ArtifactPath $artifactPath -WriterPidPath $phaseUnknownPidPath `
        -WriterStageTracePath $phaseUnknownStagePath -ParentLaunchTracePath $phaseUnknownParentPath
    Assert-ReadinessTest ($phaseUnknown.failure_code -eq 'PARENT_LAUNCH_TRACE_REGRESSION' -and
        $phaseUnknown.phase -eq 'WRITER_READINESS' -and
        $phaseUnknown.phase_started_elapsed_ms -eq 0 -and
        $phaseUnknown.poll_trace[1].parent_attribution_state -eq 'UNKNOWN' -and
        $phaseUnknown.poll_trace[1].phase -eq 'WRITER_READINESS') 'An UNKNOWN parent observation regressed writer phase or fell back to topology.'

    $historicalTracePath = Join-Path $testRoot 'historical-causal-sequence.jsonl'
    $historicalPidPath = Join-Path $testRoot 'historical-writer.pid'
    $historicalStagePath = Join-Path $testRoot 'historical-writer-stages.jsonl'
    Write-TestWriterStageTrace -Path $historicalStagePath -Stages @(
        'WRITER_PROCESS_ENTERED', 'ARGUMENTS_PARSED', 'ENVIRONMENT_READ',
        'PRIORITY_READ', 'PUBLICATION_STARTED', 'PUBLICATION_SUCCEEDED'
    )
    $preexistingChildSnapshot = New-TestSnapshot
    $preexistingChildSnapshot.processes = @($preexistingChildSnapshot.processes) + @([pscustomobject]@{
        pid = [uint32]303; parent_pid = [uint32]101; creation_filetime = [uint64]303
        exit_filetime = [uint64]0; exit_code = [uint32]0; priority_class = [uint32]16384; metrics_complete = $true
        image_path = 'C:\Windows\System32\conhost.exe'; command_line = 'conhost.exe'; identity_state = 'OBSERVED'
    })
    $historicalWriterSnapshot = New-TestSnapshot -IncludeDescendant
    $historicalWriterSnapshot.processes = @($historicalWriterSnapshot.processes) + @($preexistingChildSnapshot.processes | Where-Object { $_.pid -eq 303 })
    $historicalContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 4; descendant_pid = [uint32]202
        descendant_alive = $true; snapshot = $preexistingChildSnapshot; artifact = (New-TestArtifact)
        stage_trace_path = $historicalStagePath; stage_success_on_poll = 0
        parent_trace_path = $historicalTracePath
        parent_stages_by_poll = @{
            1 = @('PARENT_CHILD_LAUNCH_STARTED')
            3 = @('PARENT_CHILD_LAUNCH_RETURNED', 'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED')
            4 = @('PID_PUBLICATION_SUCCEEDED')
        }
        snapshot_by_poll = @{ 2 = $historicalWriterSnapshot; 3 = $historicalWriterSnapshot; 4 = $historicalWriterSnapshot }
        pid_file_on_poll = 4; writer_pid_path = $historicalPidPath; pid_file_value = '202'
    }
    $historicalReady = Invoke-TestReadinessWait -Context $historicalContext -ArtifactPath $artifactPath `
        -WriterPidPath $historicalPidPath -WriterStageTracePath $historicalStagePath `
        -ParentLaunchTracePath $historicalTracePath
    Assert-ReadinessTest ($historicalReady.state -eq 'DESCENDANT_READY' -and
        $historicalReady.writer_pid_source -eq 'PID_FILE' -and $historicalReady.expected_writer_pid -eq 202 -and
        $historicalReady.poll_trace.Count -eq 4 -and
        $historicalReady.poll_trace[0].parent_attribution_state -eq 'LAUNCH_STARTED_PENDING_RETURN' -and
        $historicalReady.poll_trace[1].parent_attribution_state -eq 'LAUNCH_STARTED_PENDING_RETURN' -and
        $historicalReady.poll_trace[1].active_job_pids -contains 303 -and
        $historicalReady.poll_trace[2].parent_attribution_state -eq 'PID_PUBLICATION_PENDING' -and
        $historicalReady.poll_trace[3].parent_attribution_state -eq 'PID_PUBLISHED') 'Historical pre-existing-child/launch/writer-candidate sequence did not wait for explicit PID publication.'
    [void](Set-OV1LowResourceProcessRoles -Snapshot $historicalReady.latest_snapshot -RootPid 101 `
        -WriterPid 202 -ExpectedExecutable 'C:\PowerShell\pwsh.exe' `
        -ParentScriptPath 'C:\temp\parent.ps1' -WriterScriptPath 'C:\temp\descendant.ps1')
    $historicalConhost = $historicalReady.latest_snapshot.processes | Where-Object { $_.pid -eq 303 } | Select-Object -First 1
    Assert-ReadinessTest ($historicalConhost.process_role -eq 'UNEXPECTED_EXECUTABLE' -and
        $historicalConhost.image_path -match 'conhost\.exe' -and $historicalConhost.job_membership_observed) 'The conhost-like extra Job member was hidden or presumed benign after explicit writer binding.'
    Remove-Item -LiteralPath $artifactPath -Force

    $ambiguousContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 0; descendant_pid = [uint32]0
        descendant_alive = $false; snapshot = $ambiguousSnapshot; artifact = (New-TestArtifact)
    }
    $ambiguousSuccessTracePath = Join-Path $testRoot 'terminal-no-pid-multiple.jsonl'
    Write-TestParentLaunchTrace -Path $ambiguousSuccessTracePath -Stages @(
        'PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED',
        'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED', 'PID_PUBLICATION_SUCCEEDED'
    )
    $ambiguousResult = Invoke-TestReadinessWait -Context $ambiguousContext -ArtifactPath $artifactPath `
        -ParentLaunchTracePath $ambiguousSuccessTracePath
    Assert-ReadinessTest ($ambiguousResult.failure_code -eq 'WRITER_IDENTITY_AMBIGUOUS' -and
        $ambiguousResult.expected_writer_pid -eq 0) 'Final multi-child ambiguity did not fail closed after the explicit channel became terminal.'

    # Existing writer-stage, self-binding, and timeout regressions remain intact.
    $stagePath = Join-Path $testRoot 'writer-stages.jsonl'
    Write-TestWriterStageTrace -Path $stagePath -Stages @('WRITER_PROCESS_ENTERED', 'ARGUMENTS_PARSED', 'ENVIRONMENT_READ', 'PRIORITY_READ', 'PUBLICATION_STARTED', 'PUBLICATION_SUCCEEDED', 'WRITER_EXITING')
    $stageContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 1; descendant_pid = [uint32]202
        descendant_alive = $true; snapshot = $fallbackSnapshot; artifact = (New-TestArtifact)
    }
    $stageParentEvidence = New-TestPublishedParentEvidence -Name 'stage-readiness-success'
    $pidPath = $stageParentEvidence.pid_path
    $parentLaunchSuccessPath = $stageParentEvidence.trace_path
    $stageSuccess = Invoke-TestReadinessWait -Context $stageContext -ArtifactPath $artifactPath `
        -WriterPidPath $pidPath -WriterStageTracePath $stagePath -ParentLaunchTracePath $parentLaunchSuccessPath
    $successStage = @($stageSuccess.writer_stage_trace | Where-Object { $_.stage -eq 'PUBLICATION_SUCCEEDED' }).Count -eq 1
    Assert-ReadinessTest ($stageSuccess.state -eq 'DESCENDANT_READY' -and $stageSuccess.writer_pid_source -eq 'PID_FILE' -and $successStage) ("Successful writer stage trace or PID source was not preserved: state={0}; source={1}; stages={2}; records={3}" -f $stageSuccess.state,$stageSuccess.writer_pid_source,($stageSuccess.writer_stage_trace_state),(@($stageSuccess.writer_stage_trace | ForEach-Object { $_.stage }) -join ','))
    Assert-ReadinessTest ($stageSuccess.poll_trace[0].artifact_exists -eq $true -and $stageSuccess.poll_trace[0].artifact_size -gt 0 -and $stageSuccess.poll_trace[0].selected_writer_pid -eq 202) 'Poll trace did not capture the published artifact state.'
    Assert-ReadinessTest ($stageSuccess.parent_returned_pid -eq 202 -and
        $stageSuccess.parent_returned_child_pid -eq 202 -and
        $stageSuccess.parent_launch_trace_state -eq 'AVAILABLE' -and
        $stageSuccess.parent_attribution_state -eq 'PID_PUBLISHED' -and
        -not $stageSuccess.explicit_pid_attribution_pending -and
        $stageSuccess.artifact.pid -eq $stageSuccess.parent_returned_child_pid -and
        $stageSuccess.artifact.attempt_id -eq $fixtureAttemptId -and
        $stageSuccess.artifact.role -eq 'READINESS_WRITER') 'Parent PID, published PID, writer self-PID, and readiness artifact did not cross-bind.'

    $wrongWriterStagePath = Join-Path $testRoot 'writer-stage-self-pid-disagreement.jsonl'
    Write-TestWriterStageTrace -Path $wrongWriterStagePath -Stages @(
        'WRITER_PROCESS_ENTERED', 'ARGUMENTS_PARSED', 'ENVIRONMENT_READ',
        'PRIORITY_READ', 'PUBLICATION_STARTED', 'PUBLICATION_SUCCEEDED'
    ) -WriterPid 303
    $selfPidContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 1; descendant_pid = [uint32]202
        descendant_alive = $true; snapshot = $ambiguousSnapshot; artifact = (New-TestArtifact)
    }
    Remove-Item -LiteralPath $artifactPath -Force
    $selfPidDisagreement = Invoke-TestReadinessWait -Context $selfPidContext `
        -ArtifactPath $artifactPath -WriterPidPath $pidPath -WriterStageTracePath $wrongWriterStagePath `
        -ParentLaunchTracePath $parentLaunchSuccessPath
    Assert-ReadinessTest ($selfPidDisagreement.failure_code -eq 'PUBLICATION_INVALID' -and
        $selfPidDisagreement.writer_stage_trace_state -eq 'WRITER_IDENTITY_MISMATCH') ("Writer self-reported PID disagreement was not failed closed: failure={0}; stage_state={1}; attribution={2}; expected_pid={3}; parent_pid={4}" -f $selfPidDisagreement.failure_code,$selfPidDisagreement.writer_stage_trace_state,$selfPidDisagreement.writer_pid_source,$selfPidDisagreement.expected_writer_pid,$selfPidDisagreement.parent_returned_pid)
    Remove-Item -LiteralPath $wrongWriterStagePath -Force
    Remove-Item -LiteralPath $artifactPath -Force

    $wrongArtifactContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 1; descendant_pid = [uint32]202
        descendant_alive = $true; snapshot = $ambiguousSnapshot; artifact = (New-TestArtifact -ArtifactPid 303)
    }
    $wrongArtifactPid = Invoke-TestReadinessWait -Context $wrongArtifactContext `
        -ArtifactPath $artifactPath -WriterPidPath $pidPath -WriterStageTracePath $stagePath `
        -ParentLaunchTracePath $parentLaunchSuccessPath
    Assert-ReadinessTest ($wrongArtifactPid.failure_code -eq 'PUBLICATION_INVALID') 'Readiness artifact PID disagreement was not failed closed.'
    Remove-Item -LiteralPath $artifactPath -Force
    Remove-Item -LiteralPath $stagePath -Force

    $malformedStagePath = Join-Path $testRoot 'malformed-writer-stages.jsonl'
    Write-TestWriterStageTrace -Path $malformedStagePath -Stages @('WRITER_PROCESS_ENTERED')
    [IO.File]::AppendAllText($malformedStagePath, '{malformed-record}' + "`n", [Text.UTF8Encoding]::new($false))
    $malformedStageContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 0; descendant_pid = [uint32]202
        descendant_alive = $true; snapshot = $fallbackSnapshot; artifact = (New-TestArtifact)
    }
    $malformedStage = Invoke-TestReadinessWait -Context $malformedStageContext -ArtifactPath $artifactPath `
        -WriterPidPath $pidPath -WriterStageTracePath $malformedStagePath -ParentLaunchTracePath $parentLaunchSuccessPath
    Assert-ReadinessTest ($malformedStage.state -eq 'SUPERVISOR_FAILURE' -and $malformedStage.failure_code -eq 'WRITER_STAGE_TRACE_INVALID') 'Malformed complete stage records were silently ignored.'
    Remove-Item -LiteralPath $malformedStagePath -Force

    $partialStagePath = Join-Path $testRoot 'partial-writer-stages.jsonl'
    Write-TestWriterStageTrace -Path $partialStagePath -Stages @('WRITER_PROCESS_ENTERED')
    [IO.File]::AppendAllText($partialStagePath, '{"writer_pid":202,"stage":"PUBLICATION_SUCCEEDED"', [Text.UTF8Encoding]::new($false))
    $partialStageContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 1; descendant_pid = [uint32]202
        descendant_alive = $true; snapshot = $fallbackSnapshot; artifact = (New-TestArtifact)
    }
    $partialStage = Invoke-TestReadinessWait -Context $partialStageContext -TimeoutMilliseconds 50 -ArtifactPath $artifactPath `
        -WriterPidPath $pidPath -WriterStageTracePath $partialStagePath -ParentLaunchTracePath $parentLaunchSuccessPath
    Assert-ReadinessTest ($partialStage.state -eq 'DESCENDANT_READINESS_TIMEOUT' -and $partialStage.failure_code -eq 'WRITER_STAGE_TRACE_INCOMPLETE' -and $partialStage.writer_stage_trace_state -eq 'TRAILING_PARTIAL') 'A valid artifact passed without a complete successful stage trace.'
    Remove-Item -LiteralPath $artifactPath -Force
    Remove-Item -LiteralPath $partialStagePath -Force

    Write-TestWriterStageTrace -Path $stagePath -Stages @('WRITER_PROCESS_ENTERED', 'WRITER_EXCEPTION', 'WRITER_EXITING')
    $exceptionContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 0; descendant_pid = [uint32]202
        descendant_alive = $false; snapshot = $fallbackSnapshot; artifact = (New-TestArtifact)
    }
    $writerException = Invoke-TestReadinessWait -Context $exceptionContext -ArtifactPath $artifactPath `
        -WriterPidPath $pidPath -WriterStageTracePath $stagePath -ParentLaunchTracePath $parentLaunchSuccessPath
    Assert-ReadinessTest ($writerException.failure_code -eq 'WRITER_EXCEPTION' -and $writerException.writer_stage_trace[1].error_type -eq 'System.InvalidOperationException') 'Typed writer exception stage was not retained.'
    Remove-Item -LiteralPath $stagePath -Force

    Write-TestWriterStageTrace -Path $stagePath -Stages @('WRITER_PROCESS_ENTERED', 'ARGUMENTS_PARSED', 'ENVIRONMENT_READ')
    $enteredContext = [pscustomobject]@{
        poll_count = 0; elapsed = 0; publish_on_poll = 0; descendant_pid = [uint32]202
        descendant_alive = $true; snapshot = $fallbackSnapshot; artifact = (New-TestArtifact)
    }
    $enteredTimeout = Invoke-TestReadinessWait -Context $enteredContext -TimeoutMilliseconds 50 -ArtifactPath $artifactPath `
        -WriterPidPath $pidPath -WriterStageTracePath $stagePath -ParentLaunchTracePath $parentLaunchSuccessPath
    Assert-ReadinessTest ($enteredTimeout.failure_code -eq 'WRITER_ENTERED_NOT_PUBLISHED' -and $enteredTimeout.terminal_reason -eq 'READINESS_TIMEOUT') 'Entered-but-unpublished writer timeout was not distinguished.'
    Remove-Item -LiteralPath $stagePath -Force
    Remove-Item -LiteralPath $parentLaunchSuccessPath -Force
    Remove-Item -LiteralPath $pidPath -Force

    # 11-12. Failure evidence includes bounded diagnostics, and cleanup refuses to
    # remove the work directory until both terminal and forensic artifacts are durable.
    $rootStdout = Join-Path $testRoot 'root.stdout.log'
    $rootStderr = Join-Path $testRoot 'root.stderr.log'
    $descStdout = Join-Path $testRoot 'descendant.stdout.log'
    $descStderr = Join-Path $testRoot 'descendant.stderr.log'
    $environmentPath = Join-Path $testRoot 'descendant-environment.json'
    [IO.File]::WriteAllText($rootStdout, 'root-out', [Text.UTF8Encoding]::new($false))
    [IO.File]::WriteAllText($rootStderr, 'root-err', [Text.UTF8Encoding]::new($false))
    [IO.File]::WriteAllText($descStdout, 'descendant-out', [Text.UTF8Encoding]::new($false))
    [IO.File]::WriteAllText($descStderr, 'descendant-err password=LOGSECRET', [Text.UTF8Encoding]::new($false))
    Write-OV1LowResourceAtomicJson -Path $environmentPath -Value (New-TestArtifact -EnvironmentOverrides @{ API_KEY = 'ENVSECRET' }) -MaxBytes 8192
    $evidencePath = Join-Path $durableRoot 'failure-evidence.json'
    $resultPath = Join-Path $durableRoot 'terminal-result.json'
    $cleanupBlocked = $false
    try {
        Remove-OV1LowResourceTempRootAfterEvidence -TempRoot $testRoot -ResultPath $resultPath -FailureEvidencePath $evidencePath -Failure
    } catch { $cleanupBlocked = $true }
    Assert-ReadinessTest ($cleanupBlocked -and (Test-Path -LiteralPath $testRoot)) 'Cleanup ran before durable failure artifacts existed.'

    $readinessDiagnostics = [pscustomobject]@{
        state = 'DESCENDANT_READINESS_TIMEOUT'; stage = 'READINESS_TIMEOUT'
        failure_code = 'WRITER_ENTERED_NOT_PUBLISHED'; terminal_reason = 'READINESS_TIMEOUT'
        phase = 'WRITER_READINESS'; phase_started_elapsed_ms = 3000; phase_elapsed_ms = 1500
        overall_elapsed_ms = 4500; phase_timeout_ms = 1500
        phase_history = @(
            [pscustomobject]@{ phase = 'PRE_LAUNCH'; phase_started_elapsed_ms = 0; phase_ended_elapsed_ms = 0; phase_timeout_ms = 1500 },
            [pscustomobject]@{ phase = 'EXPLICIT_ATTRIBUTION'; phase_started_elapsed_ms = 0; phase_ended_elapsed_ms = 3000; phase_timeout_ms = 1500 },
            [pscustomobject]@{ phase = 'WRITER_READINESS'; phase_started_elapsed_ms = 3000; phase_ended_elapsed_ms = 4500; phase_timeout_ms = 1500 }
        )
        phase_history_max_entries = 3; timeout_phase = 'WRITER_READINESS'
        timeout_phase_started_elapsed_ms = 3000; timeout_phase_elapsed_ms = 1500
        timeout_overall_elapsed_ms = 4500; timeout_causal_state = 'WRITER_PROCESS_ENTERED'
        expected_writer_role = 'READINESS_WRITER'; expected_writer_pid = [uint32]202
        writer_pid_source = 'PID_FILE'; pid_file_present = $true; pid_file_value = '202'
        parent_returned_pid = [uint32]202
        pid_file_read_time = [DateTime]::UtcNow.ToString('o'); attribution_state = 'ATTRIBUTED'
        parent_attribution_state = 'PID_PUBLISHED'; explicit_pid_attribution_pending = $false
        writer_stage_trace_state = 'AVAILABLE'; writer_stage_trace = @([pscustomobject]@{ writer_pid = 202; timestamp_utc = [DateTime]::UtcNow.ToString('o'); stage = 'WRITER_PROCESS_ENTERED'; error_type = $null; error_id = $null; error_category = $null })
        writer_stage_if_known = 'WRITER_PROCESS_ENTERED'
        parent_launch_trace_state = 'AVAILABLE'
        parent_launch_trace = @([pscustomobject]@{ attempt_id = $fixtureAttemptId; parent_pid = 101; returned_child_pid = 202; stage = 'PID_PUBLICATION_SUCCEEDED'; error_type = $null; error_id = $null; error_category = $null })
        parent_launch_stage_if_known = 'PID_PUBLICATION_SUCCEEDED'; parent_returned_child_pid = [uint32]202
        poll_trace = @([pscustomobject]@{ poll_index = 1; timestamp_utc = [DateTime]::UtcNow.ToString('o'); elapsed_ms = 4500; overall_elapsed_ms = 4500; phase = 'WRITER_READINESS'; phase_started_elapsed_ms = 3000; phase_elapsed_ms = 1500; phase_timeout_ms = 1500; selected_writer_pid = 202; writer_pid_source = 'PID_FILE'; parent_attribution_state = 'PID_PUBLISHED'; explicit_pid_attribution_pending = $false; active_job_pids = @(101, 202); artifact_exists = $false; artifact_size = 0; writer_stage_if_known = 'WRITER_PROCESS_ENTERED' })
        poll_trace_max_records = 64; poll_trace_max_bytes = 32768; poll_trace_truncated = $false
        readiness_timeout_milliseconds = 1500; readiness_timeout_status = 'UNQUALIFIED_TEST_BOUND'
    }
    $generatedProvenance = [ordered]@{
        attempt_id = '00000000-0000-4000-8000-000000000001'
        generation_timestamp_utc = [DateTime]::UtcNow.ToString('o')
        parent = [ordered]@{ intended_role = 'SUPERVISOR_ROOT'; generated_script_sha256 = ('a' * 64) }
        readiness_writer = [ordered]@{ intended_role = 'READINESS_WRITER'; generated_script_sha256 = ('b' * 64) }
    }
    $evidence = Write-OV1LowResourceFailureEvidence `
        -Path $evidencePath -AttemptId '00000000-0000-4000-8000-000000000001' `
        -FailureCode 'WRITER_ENTERED_NOT_PUBLISHED' -Stage 'READINESS_TIMEOUT' `
        -StartingHead '2f0f20f1ff40767eb7bcc100ccb1a2cf008834fc' -LaunchHead ('a' * 40) `
        -RootPid 101 -DescendantPid 202 -RootExitCode 0 -DescendantExitCode 125 `
        -Snapshots @((New-TestSnapshot -IncludeDescendant)) `
        -RootStdoutPath $rootStdout -RootStderrPath $rootStderr `
        -DescendantStdoutPath $descStdout -DescendantStderrPath $descStderr `
        -EnvironmentArtifactPath $environmentPath -SupervisorError 'bounded synthetic supervisor error --token FAILSECRET' `
        -CpuPolicySnapshot (New-TestSnapshot -IncludeDescendant) -LogicalProcessorCount 2 -CpuRate 5000 `
        -ThreadNames $threadNames -ReadinessDiagnostics $readinessDiagnostics -GeneratedScriptProvenance $generatedProvenance `
        -StartedAtUtc ([DateTime]::UtcNow.ToString('o'))
    Assert-ReadinessTest ($evidence.logs.root_stdout.text -eq 'root-out' -and $evidence.logs.root_stderr.text -eq 'root-err') 'Root logs were not preserved.'
    Assert-ReadinessTest ($evidence.logs.descendant_stdout.text -eq 'descendant-out' -and $evidence.logs.descendant_stderr.text -eq 'descendant-err password=<REDACTED>') 'Descendant logs were not preserved or redacted.'
    Assert-ReadinessTest ($evidence.environment_artifact.present -and $evidence.observed_job_membership_snapshots.Count -eq 1) 'Environment or Job membership evidence was omitted.'
    Assert-ReadinessTest ($evidence.readiness_diagnostics.failure_code -eq 'WRITER_ENTERED_NOT_PUBLISHED' -and $evidence.readiness_diagnostics.poll_trace.Count -eq 1 -and $evidence.generated_script_provenance.readiness_writer.generated_script_sha256.Length -eq 64) 'Failure receipt omitted readiness trace or script provenance.'
    Assert-ReadinessTest ($evidence.readiness_diagnostics.timeout_phase -eq 'WRITER_READINESS' -and
        $evidence.readiness_diagnostics.timeout_phase_elapsed_ms -eq 1500 -and
        $evidence.readiness_diagnostics.timeout_overall_elapsed_ms -eq 4500 -and
        $evidence.readiness_diagnostics.phase_history.Count -eq 3) 'Failure receipt omitted causal phase timeout evidence.'
    Assert-ReadinessTest ($evidence.readiness_diagnostics.parent_returned_pid -eq 202 -and
        $evidence.readiness_diagnostics.parent_launch_trace[0].returned_child_pid -eq 202) 'Parent launch/PID publication trace was omitted from durable failure evidence.'
    Assert-ReadinessTest ($evidence.starting_head -eq '2f0f20f1ff40767eb7bcc100ccb1a2cf008834fc' -and
        $evidence.launch_head -eq ('a' * 40)) 'Failure evidence omitted package-base or actual launch HEAD.'
    Assert-ReadinessTest (@($evidence.environment_artifact.artifact.thread_environment.Keys | Where-Object { $_ -notin $threadNames }).Count -eq 0) 'Failure receipt recorded environment keys outside the five controlled thread variables.'
    $evidenceText = [IO.File]::ReadAllText($evidencePath)
    Assert-ReadinessTest ($evidenceText -notmatch 'ENVSECRET|LOGSECRET|FAILSECRET|SUPERSECRET|MORESECRET') 'Secret-like fixture values survived evidence redaction.'
    $artifactHash = (Get-FileHash -LiteralPath $evidencePath -Algorithm SHA256).Hash.ToLowerInvariant()
    Assert-ReadinessTest ($artifactHash.Length -eq 64) 'Failure evidence did not persist as a hashable artifact.'
    Write-OV1LowResourceAtomicJson -Path $resultPath -Value ([ordered]@{ result = 'FAIL'; attempt_id = $evidence.attempt_id }) -MaxBytes 8192
    Remove-OV1LowResourceTempRootAfterEvidence -TempRoot $testRoot -ResultPath $resultPath -FailureEvidencePath $evidencePath -Failure
    Assert-ReadinessTest (-not (Test-Path -LiteralPath $testRoot) -and (Test-Path -LiteralPath $evidencePath)) 'Cleanup did not occur after durable evidence, or removed the durable evidence.'
    $survivedCleanup = Get-Content -LiteralPath $evidencePath -Raw | ConvertFrom-Json -ErrorAction Stop
    Assert-ReadinessTest ($survivedCleanup.readiness_diagnostics.poll_trace.Count -eq 1 -and $survivedCleanup.readiness_diagnostics.writer_stage_trace.Count -eq 1) 'Readiness evidence did not survive temporary-directory cleanup.'

    # Actual writer readback is copied to the success result before temp cleanup.
    $writerEvidenceTempRoot = Join-Path $tempRoot ('ov1-low-resource-writer-evidence-' + [Guid]::NewGuid().ToString('N'))
    [void][IO.Directory]::CreateDirectory($writerEvidenceTempRoot)
    $writerArtifactPath = Join-Path $writerEvidenceTempRoot 'writer-environment.json'
    $successResultPath = Join-Path $durableRoot 'cpu-control-success-result.json'
    $writerArtifact = New-TestArtifact
    $writerArtifact.thread_environment['UNRELATED_SECRET'] = 'THREADSECRET'
    Write-OV1LowResourceAtomicJson -Path $writerArtifactPath -Value $writerArtifact -MaxBytes 8192
    $readWriterArtifact = Get-Content -LiteralPath $writerArtifactPath -Raw | ConvertFrom-Json -ErrorAction Stop
    $writerArtifactValidation = Test-OV1LowResourceReadinessArtifact `
        -Path $writerArtifactPath -ExpectedPid 202 -ThreadNames $threadNames `
        -ExpectedAttemptId $fixtureAttemptId -ExpectedRole 'READINESS_WRITER'
    Assert-ReadinessTest ($writerArtifactValidation.state -eq 'DESCENDANT_READY') 'Valid writer artifact with an unrelated extra key did not retain readiness validation.'
    $actualWriterEvidence = New-OV1LowResourceActualWriterEnvironmentEvidence `
        -Artifact $readWriterArtifact -ExpectedWriterPid 202 `
        -ExpectedAttemptId $fixtureAttemptId -WriterPidSource 'PID_FILE'
    $configuredPolicy = [ordered]@{}
    foreach ($name in $threadNames) { $configuredPolicy[$name] = '1' }
    $successResult = [ordered]@{
        result = 'PASS'
        check = 'CPU_CONTROL_SYNTHETIC'
        attempt_id = $fixtureAttemptId
        descendant_readiness_state = 'DESCENDANT_READY'
        expected_writer_role = 'READINESS_WRITER'
        writer_pid_source = 'PID_FILE'
        expected_writer_pid = [uint32]202
        descendant_pid = [uint32]202
        descendant_environment_pid = [uint32]$readWriterArtifact.pid
        configured_thread_policy = $configuredPolicy
        actual_writer_environment = $actualWriterEvidence.actual_writer_environment
        actual_writer_environment_binding = $actualWriterEvidence.actual_writer_environment_binding
    }
    Assert-ReadinessTest (-not [object]::ReferenceEquals(
        $successResult.configured_thread_policy, $successResult.actual_writer_environment
    )) 'Configured policy and actual writer readback share the same object.'
    Write-OV1LowResourceAtomicJson -Path $successResultPath -Value $successResult -MaxBytes 8192
    Remove-OV1LowResourceTempRootAfterEvidence -TempRoot $writerEvidenceTempRoot -ResultPath $successResultPath
    $durableSuccessText = Get-Content -LiteralPath $successResultPath -Raw
    $durableSuccess = $durableSuccessText | ConvertFrom-Json -ErrorAction Stop
    $durableActualNames = @($durableSuccess.actual_writer_environment.PSObject.Properties.Name)
    Assert-ReadinessTest (-not (Test-Path -LiteralPath $writerArtifactPath) -and
        -not (Test-Path -LiteralPath $writerEvidenceTempRoot)) 'The writer artifact temp directory was not removed after durable success-result construction.'
    Assert-ReadinessTest ($durableActualNames.Count -eq $threadNames.Count -and
        @($durableActualNames | Where-Object { $_ -notin $threadNames }).Count -eq 0 -and
        @($threadNames | Where-Object { $durableActualNames -notcontains $_ }).Count -eq 0) 'Durable actual writer environment did not contain exactly the five controlled names.'
    Assert-ReadinessTest (@($durableActualNames | Where-Object { $durableSuccess.actual_writer_environment.$_ -cne '1' }).Count -eq 0) 'A durable actual writer environment value differed from the verified string value.'
    Assert-ReadinessTest ($durableSuccess.actual_writer_environment_binding.evidence_source -eq 'IDENTIFIED_READINESS_WRITER_ARTIFACT' -and
        $durableSuccess.actual_writer_environment_binding.attempt_id -eq $fixtureAttemptId -and
        $durableSuccess.actual_writer_environment_binding.writer_pid -eq 202 -and
        $durableSuccess.actual_writer_environment_binding.writer_role -eq 'READINESS_WRITER' -and
        $durableSuccess.actual_writer_environment_binding.writer_pid_source -eq 'PID_FILE') 'Durable actual writer environment lost its attempt/writer identity binding.'
    Assert-ReadinessTest ($durableSuccess.configured_thread_policy.OMP_NUM_THREADS -eq '1' -and
        $durableSuccess.actual_writer_environment.OMP_NUM_THREADS -eq '1' -and
        $durableSuccess.PSObject.Properties.Name -contains 'configured_thread_policy' -and
        $durableSuccess.PSObject.Properties.Name -contains 'actual_writer_environment') 'Configured and actual thread evidence were not separately serialized.'
    Assert-ReadinessTest ($durableSuccessText -notmatch 'UNRELATED_SECRET|THREADSECRET|PATHSECRET|AUTHSECRET') 'An unrelated environment value leaked into the durable success result.'

    $missingWriterArtifact = New-TestArtifact
    $missingWriterArtifact.thread_environment.Remove('BLIS_NUM_THREADS')
    Assert-ActualWriterEvidenceRejected -Artifact $missingWriterArtifact -Message 'Serializer accepted a missing actual writer variable.'
    $wrongWriterArtifact = New-TestArtifact
    $wrongWriterArtifact.thread_environment['MKL_NUM_THREADS'] = '2'
    Assert-ActualWriterEvidenceRejected -Artifact $wrongWriterArtifact -Message 'Serializer accepted an incorrect actual writer value.'
    $nonStringWriterArtifact = New-TestArtifact
    $nonStringWriterArtifact.thread_environment['OMP_NUM_THREADS'] = [int]1
    Assert-ActualWriterEvidenceRejected -Artifact $nonStringWriterArtifact -Message 'Serializer accepted a non-string actual writer value.'
    Assert-ActualWriterEvidenceRejected -Artifact (New-TestArtifact) -ExpectedWriterPid 203 -Message 'Serializer accepted a writer PID binding mismatch.'
    Assert-ActualWriterEvidenceRejected -Artifact (New-TestArtifact) -ExpectedAttemptId 'different-attempt' -Message 'Serializer accepted an attempt binding mismatch.'
    Assert-ActualWriterEvidenceRejected -Artifact (New-TestArtifact) -WriterPidSource 'UNKNOWN' -Message 'Serializer accepted an unknown identity source.'
    $wrongRoleWriterArtifact = New-TestArtifact
    $wrongRoleWriterArtifact.role = 'SUPERVISOR_ROOT'
    Assert-ActualWriterEvidenceRejected -Artifact $wrongRoleWriterArtifact -Message 'Serializer accepted a non-writer artifact role.'

    $nonStringReadinessPath = Join-Path $durableRoot 'non-string-writer-environment.json'
    Write-OV1LowResourceAtomicJson -Path $nonStringReadinessPath -Value $nonStringWriterArtifact -MaxBytes 8192
    $nonStringReadiness = Test-OV1LowResourceReadinessArtifact `
        -Path $nonStringReadinessPath -ExpectedPid 202 -ThreadNames $threadNames `
        -ExpectedAttemptId $fixtureAttemptId -ExpectedRole 'READINESS_WRITER'
    Assert-ReadinessTest ($nonStringReadiness.state -eq 'THREAD_LIMIT_MISMATCH') 'Readiness accepted a non-string actual environment value.'

    Write-Output 'LOW_RESOURCE_V1_READINESS_TESTS=PASS (bounded fixture cases; no CPU synthetic launched)'
} finally {
    foreach ($path in @($testRoot, $durableRoot, $writerEvidenceTempRoot)) {
        if ([string]::IsNullOrWhiteSpace([string]$path)) { continue }
        $resolved = [IO.Path]::GetFullPath($path)
        $tempPrefix = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\') + '\'
        if ($resolved.StartsWith($tempPrefix, [StringComparison]::OrdinalIgnoreCase) -and (Test-Path -LiteralPath $resolved)) {
            Remove-Item -LiteralPath $resolved -Recurse -Force
        }
    }
}
