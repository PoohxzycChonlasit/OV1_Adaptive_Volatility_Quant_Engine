$ErrorActionPreference = 'Stop'
$repository = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$modulePath = Join-Path $PSScriptRoot 'low_resource_v1_readiness.psm1'
$nativePath = Join-Path $repository 'tools\market_data\r4b1c2_resource_gap_native.cs'
Import-Module -Name $modulePath -Force -ErrorAction Stop
Add-Type -Path $nativePath -ErrorAction Stop

function Assert-ObservabilityTest {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw "OBSERVABILITY_TEST_FAILED: $Message" }
}

function New-TestProcessSample {
    param(
        [uint32]$PidValue,
        [uint32]$ParentPid,
        [string]$Role,
        [AllowNull()][Nullable[ulong]]$UserCpu,
        [AllowNull()][Nullable[ulong]]$KernelCpu,
        [AllowNull()][Nullable[ulong]]$ReadOperations,
        [AllowNull()][Nullable[ulong]]$ReadBytes
    )
    $row = [Ov1R4B1C2Native+ProcessSample]::new()
    $row.pid = $PidValue
    $row.parent_pid = $ParentPid
    $row.creation_filetime = [uint64](133000000000000000 + $PidValue)
    $row.creation_utc = '2026-10-06T00:00:00.0000000Z'
    $row.user_cpu_100ns = $UserCpu
    $row.kernel_cpu_100ns = $KernelCpu
    $row.read_operations = $ReadOperations
    $row.write_operations = [uint64]2
    $row.other_operations = [uint64]1
    $row.read_transfer_bytes = $ReadBytes
    $row.write_transfer_bytes = [uint64]4096
    $row.other_transfer_bytes = [uint64]64
    $row.exit_filetime = [uint64]0
    $row.current_working_set_bytes = [uint64]1024
    $row.os_lifetime_peak_working_set_bytes = [uint64]2048
    $row.exit_code = $null
    $row.priority_class = [uint32]16384
    $row.first_observed_phase = 'CHILD_START'
    $row.last_observed_phase = 'LOW_RESOURCE_CPU_CONTROL_READINESS'
    $row.metrics_complete = $true
    $row | Add-Member -MemberType NoteProperty -Name process_role -Value $Role -Force
    $row | Add-Member -MemberType NoteProperty -Name image_path -Value 'C:\test\pwsh.exe' -Force
    $row | Add-Member -MemberType NoteProperty -Name command_line -Value 'bounded fixture' -Force
    $row | Add-Member -MemberType NoteProperty -Name command_line_sha256 -Value ('a' * 64) -Force
    $row | Add-Member -MemberType NoteProperty -Name identity_state -Value 'OBSERVED' -Force
    $row | Add-Member -MemberType NoteProperty -Name identity_error -Value $null -Force
    $row | Add-Member -MemberType NoteProperty -Name creation_identity_evidence -Value ([pscustomobject]@{ state = 'MATCHED' }) -Force
    $row | Add-Member -MemberType NoteProperty -Name job_membership_observed -Value $true -Force
    return $row
}

function New-TestSnapshot {
    param([int]$Index, [ulong]$CpuBase, [long]$JobCpuBase, [bool]$Unknown = $false)
    $rootCpu = if ($Unknown) { $null } else { [Nullable[ulong]]($CpuBase + 100) }
    $childCpu = if ($Unknown) { $null } else { [Nullable[ulong]]($CpuBase + 40) }
    $conhostCpu = if ($Unknown) { $null } else { [Nullable[ulong]]($CpuBase + 5) }
    $ioOps = if ($Unknown) { $null } else { [Nullable[ulong]]4 }
    $ioBytes = if ($Unknown) { $null } else { [Nullable[ulong]]4096 }
    $root = New-TestProcessSample -PidValue 101 -ParentPid 0 -Role 'EXPECTED_POWERSHELL_ROOT' `
        -UserCpu $rootCpu -KernelCpu $(if ($Unknown) { $null } else { [Nullable[ulong]]25 }) `
        -ReadOperations $ioOps -ReadBytes $ioBytes
    $child = New-TestProcessSample -PidValue 202 -ParentPid 101 -Role 'EXPECTED_READINESS_WRITER' `
        -UserCpu $childCpu -KernelCpu $(if ($Unknown) { $null } else { [Nullable[ulong]]10 }) `
        -ReadOperations $ioOps -ReadBytes $ioBytes
    $conhost = New-TestProcessSample -PidValue 303 -ParentPid 101 -Role 'UNEXPECTED_EXECUTABLE' `
        -UserCpu $conhostCpu -KernelCpu $(if ($Unknown) { $null } else { [Nullable[ulong]]2 }) `
        -ReadOperations $ioOps -ReadBytes $ioBytes
    $snapshot = [Ov1R4B1C2Native+SnapshotResult]::new()
    $snapshot.processes = [Ov1R4B1C2Native+ProcessSample[]]@($root, $child, $conhost)
    $snapshot.sampled_at_utc = [DateTime]::UtcNow.ToString('o')
    $snapshot.monotonic_clock = 'STOPWATCH'
    $snapshot.monotonic_timestamp_ticks = [long](100000000 + ($Index * 250000))
    $snapshot.monotonic_frequency = [long]10000000
    $snapshot.job_total_user_time_100ns = if ($Unknown) { $null } else { [Nullable[long]]($JobCpuBase + 300) }
    $snapshot.job_total_kernel_time_100ns = if ($Unknown) { $null } else { [Nullable[long]]($JobCpuBase + 100) }
    $snapshot.job_this_period_total_user_time_100ns = if ($Unknown) { $null } else { [Nullable[long]]($JobCpuBase + 300) }
    $snapshot.job_this_period_total_kernel_time_100ns = if ($Unknown) { $null } else { [Nullable[long]]($JobCpuBase + 100) }
    $snapshot.job_total_processes = [uint32]3
    $snapshot.job_active_processes = [uint32]3
    $snapshot.job_terminated_processes = [uint32]0
    $snapshot.complete = $true
    $snapshot.resource_profile_id = 'LOW_RESOURCE_V1'
    $snapshot.cpu_budget_mode = 'ONE_LOGICAL_CORE'
    $snapshot.cpu_budget_cores = [double]1.0
    $snapshot.logical_processor_count = [uint32]8
    $snapshot.cpu_rate_control_flags = [uint32]5
    $snapshot.cpu_rate_basis_points = [uint32]1250
    $snapshot.process_priority_class = [uint32]16384
    $snapshot.process_priority_name = 'BELOW_NORMAL'
    $snapshot | Add-Member -MemberType NoteProperty -Name sample_index -Value $Index -Force
    $snapshot | Add-Member -MemberType NoteProperty -Name monotonic_elapsed_ms -Value ($Index * 25) -Force
    $snapshot | Add-Member -MemberType NoteProperty -Name phase -Value 'LOW_RESOURCE_CPU_CONTROL_READINESS' -Force
    $snapshot | Add-Member -MemberType NoteProperty -Name phase_elapsed_ms -Value ($Index * 25) -Force
    $snapshot | Add-Member -MemberType NoteProperty -Name readiness_observation -Value ([pscustomobject]@{
        poll_index = $Index
        sample_index = $Index
        timestamp_utc = $snapshot.sampled_at_utc
        monotonic_timestamp_ticks = $snapshot.monotonic_timestamp_ticks
        monotonic_frequency = $snapshot.monotonic_frequency
        monotonic_elapsed_ms = $Index * 25
        phase = 'EXPLICIT_ATTRIBUTION'
        phase_elapsed_ms = $Index * 25
        timing_state = 'NATIVE_MONOTONIC_SAMPLE'
    }) -Force
    return $snapshot
}

$testRoot = Join-Path ([IO.Path]::GetTempPath()) ('ov1-low-resource-observability-' + [Guid]::NewGuid().ToString('N'))
$workRoot = Join-Path $testRoot 'work'
[void][IO.Directory]::CreateDirectory($workRoot)
try {
    $first = New-TestSnapshot -Index 1 -CpuBase 1000 -JobCpuBase 2000
    $second = New-TestSnapshot -Index 2 -CpuBase 1100 -JobCpuBase 2400
    $compactFirst = ConvertTo-OV1LowResourceCompactSnapshot -Snapshot $first
    $compactSecond = ConvertTo-OV1LowResourceCompactSnapshot -Snapshot $second
    $firstJson = $compactFirst | ConvertTo-Json -Depth 16 | ConvertFrom-Json
    $secondJson = $compactSecond | ConvertTo-Json -Depth 16 | ConvertFrom-Json

    Assert-ObservabilityTest ($firstJson.processes.Count -eq 3) 'Root, child, and extra Job member CPU rows were not retained.'
    Assert-ObservabilityTest ($firstJson.processes[0].user_cpu_100ns -eq 1100 -and
        $firstJson.processes[0].kernel_cpu_100ns -eq 25 -and $firstJson.processes[0].total_cpu_100ns -eq 1125) `
        'Root CPU fields or deterministically derived total were not serialized.'
    Assert-ObservabilityTest ($firstJson.processes[1].user_cpu_100ns -eq 1040 -and
        $firstJson.processes[1].total_cpu_100ns -eq 1050) 'Child CPU fields were not serialized.'
    Assert-ObservabilityTest ($firstJson.processes[2].user_cpu_100ns -eq 1005 -and
        $firstJson.processes[2].total_cpu_100ns -eq 1007) 'The additional Job member CPU fields were not serialized.'
    Assert-ObservabilityTest ($firstJson.process_cpu_time_unit -eq '100ns' -and
        $firstJson.job_cpu_time_unit -eq '100ns') 'CPU counter units were not explicit.'
    Assert-ObservabilityTest ($firstJson.job_total_user_time_100ns -eq 2300 -and
        $firstJson.job_total_kernel_time_100ns -eq 2100 -and
        $firstJson.job_this_period_total_user_time_100ns -eq 2300 -and
        $firstJson.job_this_period_total_kernel_time_100ns -eq 2100) 'Job aggregate CPU totals were not serialized.'
    Assert-ObservabilityTest ($firstJson.processes[0].read_operations -eq 4 -and
        $firstJson.processes[0].read_transfer_bytes -eq 4096 -and
        $firstJson.process_io_operation_unit -eq 'operations' -and
        $firstJson.process_io_transfer_unit -eq 'bytes') 'Available process I/O counters or units were not serialized.'
    Assert-ObservabilityTest ($firstJson.sample_index -eq 1 -and $firstJson.phase -eq 'LOW_RESOURCE_CPU_CONTROL_READINESS' -and
        $firstJson.readiness_observation.phase -eq 'EXPLICIT_ATTRIBUTION' -and
        $firstJson.processes[0].creation_filetime -gt 0 -and $firstJson.processes[0].process_role -eq 'EXPECTED_POWERSHELL_ROOT' -and
        $firstJson.sampled_at_utc -and $firstJson.monotonic_clock -eq 'STOPWATCH' -and $firstJson.monotonic_frequency -gt 0 -and
        $firstJson.monotonic_timestamp_ticks -lt $secondJson.monotonic_timestamp_ticks) `
        'Sample index, readiness phase, or monotonic ordering was not retained.'

    $unknown = ConvertTo-OV1LowResourceCompactSnapshot -Snapshot (New-TestSnapshot -Index 3 -CpuBase 0 -JobCpuBase 0 -Unknown $true)
    $unknownJson = $unknown | ConvertTo-Json -Depth 16 | ConvertFrom-Json
    Assert-ObservabilityTest ($null -eq $unknownJson.processes[0].user_cpu_100ns -and
        $null -eq $unknownJson.processes[0].total_cpu_100ns -and
        $null -eq $unknownJson.job_total_user_time_100ns -and
        $null -eq $unknownJson.processes[0].read_operations -and
        $null -eq $unknownJson.processes[0].read_transfer_bytes) `
        'Unavailable CPU, Job, or I/O counters were converted to numeric zero.'

    $rootCpuDelta = [long]$secondJson.processes[0].user_cpu_100ns - [long]$firstJson.processes[0].user_cpu_100ns
    $jobCpuDelta = [long]$secondJson.job_total_user_time_100ns - [long]$firstJson.job_total_user_time_100ns
    Assert-ObservabilityTest ($rootCpuDelta -eq 100 -and $jobCpuDelta -eq 400) `
        'Consecutive snapshots did not permit deterministic process and Job CPU deltas.'

    $writerArtifact = [pscustomobject]@{
        pid = [uint32]202
        attempt_id = 'observability-test'
        role = 'READINESS_WRITER'
        thread_environment = [pscustomobject]@{
            OMP_NUM_THREADS = '1'; OPENBLAS_NUM_THREADS = '1'; MKL_NUM_THREADS = '1'
            NUMEXPR_NUM_THREADS = '1'; BLIS_NUM_THREADS = '1'
        }
    }
    $actualWriterEvidence = New-OV1LowResourceActualWriterEnvironmentEvidence `
        -Artifact $writerArtifact -ExpectedWriterPid 202 -ExpectedAttemptId 'observability-test' -WriterPidSource 'PARENT_RETURNED'
    $successResult = [ordered]@{
        result = 'PASS'
        configured_thread_policy = $actualWriterEvidence.actual_writer_environment
        actual_writer_environment = $actualWriterEvidence.actual_writer_environment
        actual_writer_environment_binding = $actualWriterEvidence.actual_writer_environment_binding
        observed_job_membership_snapshots = @($compactFirst, $compactSecond)
    }
    $successJson = $successResult | ConvertTo-Json -Depth 16 | ConvertFrom-Json
    $successEnvironmentFieldCount = @($successJson.actual_writer_environment.PSObject.Properties | ForEach-Object { $_.Name }).Count
    Assert-ObservabilityTest ($successEnvironmentFieldCount -eq 5 -and
        $successJson.actual_writer_environment_binding.writer_pid -eq 202 -and
        $successJson.observed_job_membership_snapshots.Count -eq 2) `
        ("Additive CPU evidence serialization lost actual-writer binding: env_fields={0}; writer_pid={1}; snapshots={2}." -f `
            $successEnvironmentFieldCount,
            $successJson.actual_writer_environment_binding.writer_pid,
            $successJson.observed_job_membership_snapshots.Count)

    $launchPath = Join-Path $workRoot 'parent-launch.jsonl'
    Write-OV1LowResourceParentLaunchStage -Path $launchPath -AttemptId 'observability-test' `
        -Stage 'PARENT_CHILD_LAUNCH_STARTED' -ParentPid 100
    Write-OV1LowResourceParentLaunchStage -Path $launchPath -AttemptId 'observability-test' `
        -Stage 'PARENT_CHILD_LAUNCH_RETURNED' -ParentPid 100
    Write-OV1LowResourceParentLaunchStage -Path $launchPath -AttemptId 'observability-test' `
        -Stage 'PARENT_CHILD_PID_OBSERVED' -ParentPid 100 -ReturnedChildPid 202
    Write-OV1LowResourceParentLaunchStage -Path $launchPath -AttemptId 'observability-test' `
        -Stage 'PID_PUBLICATION_STARTED' -ParentPid 100 -ReturnedChildPid 202
    Write-OV1LowResourceParentLaunchStage -Path $launchPath -AttemptId 'observability-test' `
        -Stage 'PID_PUBLICATION_SUCCEEDED' -ParentPid 100 -ReturnedChildPid 202
    $launch = Read-OV1LowResourceParentLaunchTrace -Path $launchPath -AttemptId 'observability-test' -ExpectedParentPid 100
    Assert-ObservabilityTest ($launch.state -eq 'AVAILABLE' -and $launch.returned_child_pid -eq 202 -and
        $launch.records[1].stage -eq 'PARENT_CHILD_LAUNCH_RETURNED' -and
        $launch.records[1].returned_child_pid -eq 0 -and
        $launch.records[0].monotonic_timestamp_ticks -le $launch.records[1].monotonic_timestamp_ticks) `
        'Launch-return and later PID extraction were conflated or their monotonic order was lost.'
    $returnedBeforePid = [pscustomobject]@{
        state = 'AVAILABLE'; latest_stage = 'PARENT_CHILD_LAUNCH_RETURNED'; returned_child_pid = [uint32]0
    }
    $pendingAttribution = Resolve-OV1LowResourceWriterAttribution -Snapshot $first -RootPid 101 `
        -PidFilePresent $false -PidFileValue $null -PidFileReadTime $null -ParentLaunchTrace $returnedBeforePid
    Assert-ObservabilityTest ($pendingAttribution.parent_attribution_state -eq
        'LAUNCH_RETURNED_PID_PENDING_OBSERVATION' -and
        $pendingAttribution.explicit_pid_attribution_pending -and
        $pendingAttribution.attribution_state -eq 'EXPLICIT_ATTRIBUTION_PENDING' -and
        $pendingAttribution.expected_writer_pid -eq 0) `
        'A launch-return record with no extracted PID was treated as known writer attribution.'
    $pidObservedState = [pscustomobject]@{
        state = 'AVAILABLE'; latest_stage = 'PARENT_CHILD_PID_OBSERVED'; returned_child_pid = [uint32]202
    }
    $knownAttribution = Resolve-OV1LowResourceWriterAttribution -Snapshot $first -RootPid 101 `
        -PidFilePresent $false -PidFileValue $null -PidFileReadTime $null -ParentLaunchTrace $pidObservedState
    Assert-ObservabilityTest ($knownAttribution.parent_attribution_state -eq 'LAUNCH_RETURNED_PID_KNOWN') `
        'An observed process PID was not recognized after the launch-return boundary.'
    $launchTicks = @($launch.records | ForEach-Object { [long]$_.monotonic_timestamp_ticks })
    for ($index = 1; $index -lt $launchTicks.Count; $index++) {
        Assert-ObservabilityTest ($launchTicks[$index] -ge $launchTicks[$index - 1]) 'Launch subphase monotonic timestamps regressed.'
    }
    $regressedPath = Join-Path $workRoot 'monotonic-regression.jsonl'
    $launch.records[1].monotonic_timestamp_ticks = [long]$launchTicks[0] - 1
    $regressedLines = @($launch.records | ForEach-Object { ConvertTo-Json -InputObject $_ -Compress })
    [IO.File]::WriteAllText($regressedPath, (($regressedLines -join "`n") + "`n"), [Text.UTF8Encoding]::new($false))
    $regressed = Read-OV1LowResourceParentLaunchTrace -Path $regressedPath -AttemptId 'observability-test'
    Assert-ObservabilityTest ($regressed.state -eq 'INVALID' -and $regressed.error_code -eq 'MONOTONIC_ORDER_REGRESSION') `
        'A regressing launch monotonic clock was accepted.'

    $returnFirstPath = Join-Path $workRoot 'return-before-start.jsonl'
    Write-OV1LowResourceParentLaunchStage -Path $returnFirstPath -AttemptId 'observability-test' `
        -Stage 'PARENT_CHILD_LAUNCH_RETURNED' -ParentPid 100
    Write-OV1LowResourceParentLaunchStage -Path $returnFirstPath -AttemptId 'observability-test' `
        -Stage 'PARENT_CHILD_LAUNCH_STARTED' -ParentPid 100
    $returnFirst = Read-OV1LowResourceParentLaunchTrace -Path $returnFirstPath -AttemptId 'observability-test'
    Assert-ObservabilityTest ($returnFirst.state -eq 'INVALID' -and $returnFirst.error_code -eq 'INVALID_STAGE_ORDER') `
        'Launch-return before launch-start was accepted.'

    $pidBeforeReturnPath = Join-Path $workRoot 'pid-before-return.jsonl'
    Write-OV1LowResourceParentLaunchStage -Path $pidBeforeReturnPath -AttemptId 'observability-test' `
        -Stage 'PARENT_CHILD_LAUNCH_STARTED' -ParentPid 100
    Write-OV1LowResourceParentLaunchStage -Path $pidBeforeReturnPath -AttemptId 'observability-test' `
        -Stage 'PARENT_CHILD_PID_OBSERVED' -ParentPid 100 -ReturnedChildPid 202
    $pidBeforeReturn = Read-OV1LowResourceParentLaunchTrace -Path $pidBeforeReturnPath -AttemptId 'observability-test'
    Assert-ObservabilityTest ($pidBeforeReturn.state -eq 'INVALID' -and $pidBeforeReturn.error_code -eq 'INVALID_STAGE_ORDER') `
        'PID-observed before launch-return was accepted.'

    $legacyPath = Join-Path $workRoot 'historical-parent-trace.jsonl'
    $legacy = [ordered]@{
        schema = 'ov1.low-resource-v1.parent-launch-stage.v1'; attempt_id = 'historical-test'
        timestamp_utc = '2026-01-01T00:00:00.0000000Z'; parent_pid = 100
        returned_child_pid = 0; stage = 'PARENT_CHILD_LAUNCH_STARTED'
        error_type = $null; error_id = $null; error_category = $null
    }
    [IO.File]::WriteAllText($legacyPath, (($legacy | ConvertTo-Json -Compress) + "`n"), [Text.UTF8Encoding]::new($false))
    $legacyRead = Read-OV1LowResourceParentLaunchTrace -Path $legacyPath -AttemptId 'historical-test'
    Assert-ObservabilityTest ($legacyRead.state -eq 'AVAILABLE') 'A historical parent trace without monotonic fields became unreadable.'

    $lifecyclePath = Join-Path $workRoot 'supervisor-lifecycle.jsonl'
    $request = New-OV1LowResourceSupervisorLifecycleStageRecord -AttemptId 'observability-test' `
        -Stage 'JOB_TERMINATION_REQUESTED' -Sequence 1 -TerminationAttempt 1
    [void](Write-OV1LowResourceSupervisorLifecycleStage -Path $lifecyclePath -Record $request)
    $completed = New-OV1LowResourceSupervisorLifecycleStageRecord -AttemptId 'observability-test' `
        -Stage 'JOB_TERMINATION_COMPLETED' -Sequence 2 -TerminationAttempt 1 -ExitCode 125
    [void](Write-OV1LowResourceSupervisorLifecycleStage -Path $lifecyclePath -Record $completed)
    $lifecycle = Read-OV1LowResourceSupervisorLifecycleTrace -Path $lifecyclePath -AttemptId 'observability-test'
    Assert-ObservabilityTest ($lifecycle.state -eq 'AVAILABLE' -and $lifecycle.records.Count -eq 2 -and
        $lifecycle.records[0].stage -eq 'JOB_TERMINATION_REQUESTED' -and
        -not [string]::IsNullOrWhiteSpace([string]$lifecycle.records[0].timestamp_utc) -and
        $lifecycle.records[1].stage -eq 'JOB_TERMINATION_COMPLETED' -and
        $lifecycle.records[1].exit_code -eq 125 -and
        ([IO.FileInfo]::new($lifecyclePath)).Length -le 4096) `
        'Termination request/completion timing was not durable and bounded.'
    $boundRejected = $false
    try {
        New-OV1LowResourceSupervisorLifecycleStageRecord -AttemptId 'observability-test' `
            -Stage 'JOB_TERMINATION_REQUESTED' -Sequence 9 -TerminationAttempt 5 | Out-Null
    } catch { $boundRejected = $true }
    Assert-ObservabilityTest $boundRejected 'Supervisor lifecycle trace record bound was not enforced.'

    $terminalPath = Join-Path $testRoot 'terminal.json'
    $failurePath = Join-Path $testRoot 'failure.json'
    [IO.File]::WriteAllText($terminalPath, '{"result":"FAIL"}', [Text.UTF8Encoding]::new($false))
    [void](Write-OV1LowResourceFailureEvidence -Path $failurePath -AttemptId 'observability-test' `
        -FailureCode 'READINESS_TIMEOUT' -Stage 'DESCENDANT_READINESS' `
        -StartingHead ('a' * 40) -LaunchHead ('b' * 40) -RootPid 101 -DescendantPid 202 `
        -Snapshots @($first, $second) -EnvironmentArtifactPath (Join-Path $workRoot 'missing-env.json') `
        -RootStdoutPath (Join-Path $workRoot 'root.stdout') -RootStderrPath (Join-Path $workRoot 'root.stderr') `
        -DescendantStdoutPath (Join-Path $workRoot 'child.stdout') -DescendantStderrPath (Join-Path $workRoot 'child.stderr') `
        -SupervisorLifecycleTrace $lifecycle.records -SupervisorLifecycleTraceState $lifecycle.state `
        -SupervisorLifecycleTraceErrors @() -StartedAtUtc ([DateTime]::UtcNow.ToString('o')))
    Remove-OV1LowResourceTempRootAfterEvidence -TempRoot $workRoot -ResultPath $terminalPath `
        -FailureEvidencePath $failurePath -Failure
    $failure = [IO.File]::ReadAllText($failurePath) | ConvertFrom-Json -ErrorAction Stop
    Assert-ObservabilityTest (-not (Test-Path -LiteralPath $workRoot) -and
        $failure.observed_job_membership_snapshots.Count -eq 2 -and
        $failure.observed_job_membership_snapshots[1].processes[0].user_cpu_100ns -eq 1200 -and
        $failure.observed_job_membership_snapshots[1].job_total_user_time_100ns -eq 2700 -and
        $failure.supervisor_lifecycle_trace[0].stage -eq 'JOB_TERMINATION_REQUESTED') `
        'Failure receipt lost latest process/Job counters or termination time after temporary cleanup.'

    'LOW_RESOURCE_V1_OBSERVABILITY_TESTS=PASS'
} finally {
    if (Test-Path -LiteralPath $testRoot) {
        Remove-Item -LiteralPath $testRoot -Recurse -Force
    }
}
