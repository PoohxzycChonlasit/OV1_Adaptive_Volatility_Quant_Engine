$ErrorActionPreference = 'Stop'
$nativePath = Join-Path (Split-Path -Parent $PSScriptRoot) 'tools\market_data\r4b1c2_resource_gap_native.cs'
Add-Type -Path $nativePath -ErrorAction Stop

function ConvertTo-TestNativeArgument {
    param([string]$Value)
    return '"' + $Value.Replace('"', '\"') + '"'
}

function Start-TestSupervisor {
    param([string]$ScriptPath, [string[]]$ScriptArguments, [string]$TestRoot)
    $hostExe = (Get-Process -Id $PID).Path
    $arguments = @('-NoProfile', '-NonInteractive', '-File', $ScriptPath) + $ScriptArguments
    $line = ($arguments | ForEach-Object { ConvertTo-TestNativeArgument $_ }) -join ' '
    $logicalProcessors = [Ov1R4B1C2Native]::LogicalProcessorCount()
    $cpuRate = [Ov1R4B1C2Native]::CpuRateBasisPointsForOneLogicalCore($logicalProcessors)
    return [Ov1R4B1C2Native]::Start($hostExe, $line, $TestRoot,
        (Join-Path $TestRoot 'child.stdout.log'), (Join-Path $TestRoot 'child.stderr.log'),
        [uint32]$PID, $logicalProcessors, $cpuRate)
}

function Wait-TestSupervisor {
    param([Ov1R4B1C2Native+Supervisor]$Supervisor, [int]$TimeoutMilliseconds = 10000)
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $latest = $null
    while ($timer.ElapsedMilliseconds -lt $TimeoutMilliseconds) {
        $latest = $Supervisor.Snapshot('SYNTHETIC_TEST')
        if ($latest.job_active_processes -eq 0 -and $Supervisor.IsComplete) { return $latest }
        Start-Sleep -Milliseconds 50
    }
    throw 'Synthetic process tree did not terminate within the bounded test timeout.'
}

if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'The R4B1C2 native lifetime qualification must run on Windows.'
}

$tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
$testRoot = Join-Path $tempRoot ('ov1-r4b1c2-native-' + [Guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($testRoot)
try {
    $mismatchRejected = $false
    try { [Ov1R4B1C2Native]::AssertProcessAccounting(2, 1, 1, 1) }
    catch [InvalidOperationException] { $mismatchRejected = $true }
    if (-not $mismatchRejected) { throw 'Missed-process accounting mismatch was not rejected.' }
    [Ov1R4B1C2Native]::AssertProcessAccounting(2, 2, 1, 1)
    $pidReuseRejected = $false
    try { [Ov1R4B1C2Native]::AssertProcessCreationIdentity(100, 101) }
    catch [InvalidOperationException] { $pidReuseRejected = $true }
    if (-not $pidReuseRejected) { throw 'PID reuse creation-identity mismatch was not rejected.' }
    [Ov1R4B1C2Native]::AssertProcessCreationIdentity(100, 100)

    $descendant = Join-Path $testRoot 'descendant.ps1'
    $parent = Join-Path $testRoot 'parent.ps1'
    @'
Start-Sleep -Milliseconds 1700
'@ | Set-Content -LiteralPath $descendant -Encoding utf8
    @'
$descendantScript = $args[0]
$hostExe = $args[1]
$startInfo = New-Object Diagnostics.ProcessStartInfo
$startInfo.FileName = $hostExe
$startInfo.Arguments = '-NoProfile -NonInteractive -File "' + $descendantScript.Replace('"', '\"') + '"'
$startInfo.UseShellExecute = $false
$startInfo.CreateNoWindow = $true
$null = [Diagnostics.Process]::Start($startInfo)
Start-Sleep -Milliseconds 350
exit 0
'@ | Set-Content -LiteralPath $parent -Encoding utf8

    $supervisor = Start-TestSupervisor -ScriptPath $parent -ScriptArguments @($descendant, (Get-Process -Id $PID).Path) -TestRoot $testRoot
    try {
        $sawDescendant = $false
        $sawRootExitedWhileDescendantActive = $false
        $timer = [Diagnostics.Stopwatch]::StartNew()
        while ($timer.ElapsedMilliseconds -lt 10000) {
            $snapshot = $supervisor.Snapshot('SYNTHETIC_PARENT_AND_DESCENDANT')
            if ($snapshot.job_total_processes -ge 2) {
                $sawDescendant = $true
                $rootRow = $snapshot.processes | Where-Object { $_.pid -eq $supervisor.RootPid } | Select-Object -First 1
                $descendantRow = $snapshot.processes | Where-Object { $_.pid -ne $supervisor.RootPid -and $_.exit_filetime -eq 0 } | Select-Object -First 1
                if ($rootRow.parent_pid -ne $PID) { throw 'Root parent identity was not recorded.' }
                if ($null -ne $descendantRow) {
                    if ($descendantRow.creation_filetime -eq $rootRow.creation_filetime) { throw 'PID creation identity was not distinct.' }
                    if ($rootRow.exit_filetime -gt 0 -and $snapshot.job_active_processes -gt 0) {
                        $sawRootExitedWhileDescendantActive = $true
                    }
                }
            }
            if ($snapshot.job_active_processes -eq 0 -and $supervisor.IsComplete) { break }
            Start-Sleep -Milliseconds 50
        }
        if (-not $sawDescendant -or -not $sawRootExitedWhileDescendantActive) {
            $outText = if (Test-Path (Join-Path $testRoot 'child.stdout.log')) { Get-Content (Join-Path $testRoot 'child.stdout.log') -Raw } else { '<no stdout>' }
            $errText = if (Test-Path (Join-Path $testRoot 'child.stderr.log')) { Get-Content (Join-Path $testRoot 'child.stderr.log') -Raw } else { '<no stderr>' }
            $processText = ($snapshot.processes | ForEach-Object { "pid=$($_.pid),parent=$($_.parent_pid),created=$($_.creation_filetime),exited=$($_.exit_filetime),code=$($_.exit_code)" }) -join '; '
            throw "Transient descendant lifecycle ordering was not observed. Root=$($supervisor.RootPid) JobTotal=$($snapshot.job_total_processes) Active=$($snapshot.job_active_processes); processes=$processText; stdout=$outText; stderr=$errText"
        }
        $final = Wait-TestSupervisor -Supervisor $supervisor
        if (-not $final.complete -or $final.job_total_processes -lt 2 -or $final.processes.Count -lt 2) {
            throw 'Final Job Object accounting is incomplete.'
        }
        foreach ($row in $final.processes) {
            if (-not $row.metrics_complete -or $row.os_lifetime_peak_working_set_bytes -le 0 -or
                $row.creation_filetime -le 0 -or $row.exit_filetime -le 0) {
                throw "Lifetime process evidence is incomplete for PID $($row.pid)."
            }
        }
        $rootFinal = $final.processes | Where-Object { $_.pid -eq $supervisor.RootPid } | Select-Object -First 1
        if ($rootFinal.exit_code -ne 0) { throw 'Normal synthetic root did not exit zero.' }
    } finally { $supervisor.Dispose() }

    $ephemeralParent = Join-Path $testRoot 'ephemeral-parent.ps1'
    $ephemeralPidPath = Join-Path $testRoot 'ephemeral-child.pid'
@'
$commandInterpreter = $args[0]
$pidPath = $args[1]
$startInfo = New-Object Diagnostics.ProcessStartInfo
$startInfo.FileName = $commandInterpreter
$startInfo.Arguments = '/c timeout /t 2 /nobreak'
$startInfo.UseShellExecute = $false
$startInfo.CreateNoWindow = $true
$child = [Diagnostics.Process]::Start($startInfo)
[IO.File]::WriteAllText($pidPath, [string]$child.Id)
Start-Sleep -Milliseconds 5000
'@ | Set-Content -LiteralPath $ephemeralParent -Encoding utf8
    $supervisor = Start-TestSupervisor -ScriptPath $ephemeralParent `
        -ScriptArguments @($env:ComSpec, $ephemeralPidPath) -TestRoot $testRoot
    try {
        # Let the descendant exit before the first explicit census. The retained
        # process handle must come from the Job Object creation notification.
        Start-Sleep -Milliseconds 3000
        $snapshot = $supervisor.Snapshot('AFTER_EPHEMERAL_DESCENDANT_EXIT')
        $ephemeralPid = [uint32][IO.File]::ReadAllText($ephemeralPidPath)
        $ephemeralRow = $snapshot.processes | Where-Object { $_.pid -eq $ephemeralPid } | Select-Object -First 1
        if ($snapshot.job_total_processes -ne $snapshot.processes.Count -or
            $snapshot.job_active_processes -ge $snapshot.job_total_processes -or
            $snapshot.job_new_process_notifications -lt $snapshot.job_total_processes -or
            $snapshot.job_exit_process_notifications -lt 1) {
            $rows = ($snapshot.processes | ForEach-Object { "pid=$($_.pid),parent=$($_.parent_pid),exit=$($_.exit_filetime),code=$($_.exit_code),complete=$($_.metrics_complete)" }) -join '; '
            throw "Transient Job Object member was not retained before the census: total=$($snapshot.job_total_processes), tracked=$($snapshot.processes.Count), active=$($snapshot.job_active_processes), new=$($snapshot.job_new_process_notifications), exit=$($snapshot.job_exit_process_notifications); processes=$rows"
        }
        if ($null -eq $ephemeralRow -or $ephemeralRow.exit_filetime -le 0 -or -not $ephemeralRow.metrics_complete -or
            $ephemeralRow.os_lifetime_peak_working_set_bytes -le 0) {
            throw 'Ephemeral descendant lifetime metrics were not retained.'
        }
        $final = Wait-TestSupervisor -Supervisor $supervisor
        if ($final.job_active_processes -ne 0 -or $final.job_total_processes -ne $final.processes.Count) {
            throw 'Ephemeral descendant final Job Object accounting did not reconcile.'
        }
    } finally { $supervisor.Dispose() }

    $nonzero = Join-Path $testRoot 'nonzero.ps1'
    'exit 17' | Set-Content -LiteralPath $nonzero -Encoding utf8
    $supervisor = Start-TestSupervisor -ScriptPath $nonzero -ScriptArguments @() -TestRoot $testRoot
    try {
        $final = Wait-TestSupervisor -Supervisor $supervisor
        $row = $final.processes | Where-Object { $_.pid -eq $supervisor.RootPid } | Select-Object -First 1
        if ($row.exit_code -ne 17 -or -not $row.metrics_complete) { throw 'Child nonzero exit was not preserved.' }
    } finally { $supervisor.Dispose() }

    $longRunning = Join-Path $testRoot 'long.ps1'
    'Start-Sleep -Seconds 20' | Set-Content -LiteralPath $longRunning -Encoding utf8
    $supervisor = Start-TestSupervisor -ScriptPath $longRunning -ScriptArguments @() -TestRoot $testRoot
    try {
        $null = $supervisor.Snapshot('BEFORE_SYNTHETIC_OWNER_STOP')
        $supervisor.Terminate(125)
        $final = Wait-TestSupervisor -Supervisor $supervisor
        if ($final.job_active_processes -ne 0 -or -not $final.complete) { throw 'Owner-stop process tree remained active.' }
    } finally { $supervisor.Dispose() }

    $osKilled = Join-Path $testRoot 'os-killed.ps1'
    'Start-Sleep -Seconds 20' | Set-Content -LiteralPath $osKilled -Encoding utf8
    $supervisor = Start-TestSupervisor -ScriptPath $osKilled -ScriptArguments @() -TestRoot $testRoot
    try {
        $null = $supervisor.Snapshot('BEFORE_SYNTHETIC_OS_PROCESS_KILL')
        Stop-Process -Id ([int]$supervisor.RootPid) -Force -ErrorAction Stop
        $final = Wait-TestSupervisor -Supervisor $supervisor
        $row = $final.processes | Where-Object { $_.pid -eq $supervisor.RootPid } | Select-Object -First 1
        if (-not $final.complete -or $final.job_active_processes -ne 0 -or
            -not $row.metrics_complete -or $null -eq $row.exit_code -or $row.exit_code -eq 0) {
            throw 'Direct OS process kill terminal/lifetime evidence was not preserved.'
        }
    } finally { $supervisor.Dispose() }

    $abrupt = Join-Path $testRoot 'abrupt.ps1'
    'Start-Sleep -Seconds 20' | Set-Content -LiteralPath $abrupt -Encoding utf8
    $supervisor = Start-TestSupervisor -ScriptPath $abrupt -ScriptArguments @() -TestRoot $testRoot
    $abruptPid = $supervisor.RootPid
    $supervisor.Dispose()
    Start-Sleep -Milliseconds 300
    if (Get-Process -Id $abruptPid -ErrorAction SilentlyContinue) {
        throw 'Closing the supervisor Job Object did not kill its child.'
    }

    [pscustomobject]@{
        result = 'PASS'
        synthetic_cases = @('normal parent/descendant', 'ephemeral descendant retained from Job notification', 'child nonzero exit', 'owner stop', 'direct OS process kill', 'wrapper/job close kill')
        job_completion_port_notifications = 'PASS'
        pid_creation_identity = 'PASS'
        pid_reuse_creation_mismatch = 'PASS'
        post_exit_lifetime_peak = 'PASS'
        missed_process_fail_closed = 'PASS'
        job_total_processes = $final.job_total_processes
        network = 'NOT USED'
    } | ConvertTo-Json -Depth 6
} finally {
    $resolvedTemp = [IO.Path]::GetFullPath($tempRoot).TrimEnd('\') + '\'
    $resolvedTest = [IO.Path]::GetFullPath($testRoot)
    if (-not $resolvedTest.StartsWith($resolvedTemp, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Refusing to clean a synthetic-test path outside the temporary root.'
    }
    Remove-Item -LiteralPath $resolvedTest -Recurse -Force
}
