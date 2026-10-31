param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('baseline', 'after')]
    [string]$Mode,
    [string]$Repository = 'F:\quant\OV1_Adaptive_Volatility_Quant_Engine',
    [Parameter(Mandatory = $true)]
    [string]$Output
)

$ErrorActionPreference = 'Stop'
$expectedHead = '1388ffa98f69403d79c34a862f8cf89e5fd0344e'
$expectedMain = '9daab97bfa9952436a649cceec78319cba2cb8bb'
$expectedBranch = 'task/ov1-001-historical-live-readonly-feasibility'
$hardRssBytes = 603979776L
$watchdogSeconds = 1500.0
$progressStallSeconds = 180.0
$startupRamFloorBytes = 1088MB
$diskReserveBytes = 5632MB
$allowedPaths = @(
    'src/ov1/execution/economics.py',
    'tests/test_execution_economics.py',
    'tests/test_market_data_capture.py',
    'tools/market_data/qualify_r4_replay.py',
    'tools/market_data/profile_r4a_throughput.py',
    'tools/market_data/r4a_progress.py',
    'tools/market_data/run_r4a_profile.ps1'
)

Set-Location -LiteralPath $Repository
$actualRoot = (Get-Location).Path
if ($actualRoot -ne $Repository) { throw "Repository root mismatch: $actualRoot" }
$branch = (git branch --show-current).Trim()
$head = (git rev-parse HEAD).Trim()
$main = (git rev-parse main).Trim()
if ($branch -ne $expectedBranch) { throw "Unexpected branch: $branch" }
if ($head -ne $expectedHead) { throw "Unexpected HEAD: $head" }
if ($main -ne $expectedMain) { throw "Unexpected main: $main" }
if ((git rev-parse origin/$expectedBranch).Trim() -ne $head) {
    throw 'Task branch remote is not at the expected starting HEAD.'
}

$statusLines = @(git status --porcelain=v1 --untracked-files=all)
foreach ($line in $statusLines) {
    $path = $line.Substring(3).Replace('\', '/')
    if ($path.StartsWith('evidence/OV1-001/R4A_THROUGHPUT_DIAGNOSTIC/')) { continue }
    if ($allowedPaths -notcontains $path) { throw "Unexplained worktree change: $line" }
    if ($line.StartsWith('M ') -or $line.StartsWith('A ') -or $line.StartsWith('D ')) {
        throw "Profiling preflight found a staged change: $line"
    }
}

$source = Join-Path $Repository 'evidence\OV1-001\public_four_hour_rerun\20260930T120436Z-adc7adb1b7'
$receipt = Join-Path $Repository 'evidence\OV1-001\R4_NONPROMOTABLE_DIAGNOSTIC\OV1-001_R4_EVIDENCE_RECEIPT.json'
$spool = Join-Path $Repository 'evidence\OV1-001\public_four_hour_rerun\.ov1-replay-spools\spool-b4fe5c1135284d7d94a708c587c1a044'
if (-not (Test-Path -LiteralPath $source -PathType Container)) { throw 'Pinned R4 source is absent.' }
if (-not (Test-Path -LiteralPath $receipt -PathType Leaf)) { throw 'Pinned R4 receipt is absent.' }
if (-not (Test-Path -LiteralPath $spool -PathType Container)) { throw 'Pinned R4 spool is absent.' }

$os = Get-CimInstance Win32_OperatingSystem
$availableRamBytes = [int64]$os.FreePhysicalMemory * 1024
$disk = Get-PSDrive -Name F
$freeDiskBytes = [int64]$disk.Free
if ($availableRamBytes -lt $startupRamFloorBytes) {
    throw "Available RAM is below the profiling startup floor: $availableRamBytes"
}
if ($freeDiskBytes -lt $diskReserveBytes) {
    throw "Free disk is below the required reserve: $freeDiskBytes"
}

$busy = @(Get-CimInstance Win32_Process | Where-Object {
    $_.Name -match '^(python|pythonw|pytest)(\.exe)?$' -and
    $_.CommandLine -match '(pytest|ov1_001_pilot|capture.*deribit|qualify_r4_replay|profile_r4a_throughput)'
})
if ($busy.Count -gt 0) {
    throw "Competing OV1/heavy process is active: $($busy | Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress)"
}

$runRoot = [IO.Path]::GetFullPath($Output)
$repoPrefix = [IO.Path]::GetFullPath($Repository).TrimEnd('\') + '\'
if (-not $runRoot.StartsWith($repoPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Output must be inside the repository evidence directory: $runRoot"
}
if (Test-Path -LiteralPath $runRoot) { throw "Refusing to overwrite profile output: $runRoot" }
$profileOutput = Join-Path $runRoot 'profile'
New-Item -ItemType Directory -Path $runRoot -Force | Out-Null
$stdoutPath = Join-Path $runRoot 'profile.stdout.log'
$stderrPath = Join-Path $runRoot 'profile.stderr.log'
$samplesPath = Join-Path $runRoot 'r4a-watchdog-samples.jsonl'
$summaryPath = Join-Path $runRoot 'r4a-watchdog-summary.json'
$writer = [IO.StreamWriter]::new($samplesPath, $false, [Text.UTF8Encoding]::new($false))
$process = $null
$started = [DateTimeOffset]::UtcNow
$clock = [Diagnostics.Stopwatch]::StartNew()
$peakRssBytes = 0L
$minimumAvailableRamBytes = $availableRamBytes
$minimumFreeDiskBytes = $freeDiskBytes
$sampleCount = 0
$peakTreeProcessCount = 0
$terminalReason = 'PROCESS_EXITED'
$sampleIntervalMs = 1000
$treeIds = [Collections.Generic.HashSet[int]]::new()
$lastProgressSequence = -1L
$lastProgressAtElapsed = 0.0

try {
    $arguments = @(
        '.venv\Scripts\python.exe',
        '-m',
        'tools.market_data.profile_r4a_throughput',
        '--mode', $Mode,
        '--output', $profileOutput,
        '--segment-budget-seconds', '180'
    )
    $process = Start-Process -FilePath $arguments[0] -ArgumentList $arguments[1..($arguments.Count - 1)] `
        -WorkingDirectory $Repository -PassThru -NoNewWindow `
        -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath

    while (-not $process.HasExited) {
        $allProcesses = @(Get-CimInstance Win32_Process)
        $ids = [Collections.Generic.HashSet[int]]::new()
        [void]$ids.Add([int]$process.Id)
        $grew = $true
        while ($grew) {
            $grew = $false
            foreach ($item in $allProcesses) {
                if ($ids.Contains([int]$item.ParentProcessId) -and $ids.Add([int]$item.ProcessId)) {
                    $grew = $true
                }
            }
        }
        $treeIds = $ids
        $rss = [int64]0
        foreach ($id in $ids) {
            $procItem = Get-Process -Id $id -ErrorAction SilentlyContinue
            if ($null -ne $procItem) { $rss += [int64]$procItem.WorkingSet64 }
        }
        $peakTreeProcessCount = [Math]::Max($peakTreeProcessCount, $ids.Count)
        $os = Get-CimInstance Win32_OperatingSystem
        $freeRam = [int64]$os.FreePhysicalMemory * 1024
        $freeDisk = [int64](Get-PSDrive -Name F).Free
        $peakRssBytes = [Math]::Max($peakRssBytes, $rss)
        $minimumAvailableRamBytes = [Math]::Min($minimumAvailableRamBytes, $freeRam)
        $minimumFreeDiskBytes = [Math]::Min($minimumFreeDiskBytes, $freeDisk)
        $latestProgress = $null
        $progressPath = Join-Path $profileOutput 'progress.jsonl'
        if (Test-Path -LiteralPath $progressPath) {
            try {
                $lastLine = Get-Content -Tail 1 -LiteralPath $progressPath
                if ($lastLine) { $latestProgress = $lastLine | ConvertFrom-Json }
            }
            catch { $latestProgress = @{ read_error = $_.Exception.Message } }
        }
        if ($null -ne $latestProgress -and $null -ne $latestProgress.journal_sequence) {
            $currentProgressSequence = [int64]$latestProgress.journal_sequence
            if ($currentProgressSequence -ne $lastProgressSequence) {
                $lastProgressSequence = $currentProgressSequence
                $lastProgressAtElapsed = $clock.Elapsed.TotalSeconds
            }
        }
        $sample = @{
            timestamp_utc = [DateTimeOffset]::UtcNow.ToString('o')
            elapsed_seconds = [Math]::Round($clock.Elapsed.TotalSeconds, 3)
            profile_mode = $Mode
            process_ids = @($ids)
            process_tree_working_set_bytes = $rss
            available_ram_bytes = $freeRam
            free_disk_bytes = $freeDisk
            latest_durable_progress = $latestProgress
        }
        $writer.WriteLine(($sample | ConvertTo-Json -Compress -Depth 8))
        $writer.Flush()
        $sampleCount++

        if ($rss -ge $hardRssBytes) { $terminalReason = 'RSS_HARD_CAP'; break }
        if ($clock.Elapsed.TotalSeconds -ge $watchdogSeconds) { $terminalReason = 'TIME_WATCHDOG'; break }
        if ($freeDisk -lt $diskReserveBytes) { $terminalReason = 'DISK_RESERVE'; break }
        if ($clock.Elapsed.TotalSeconds - $lastProgressAtElapsed -ge $progressStallSeconds) {
            $terminalReason = 'PROGRESS_STALL_WATCHDOG'
            break
        }
        Start-Sleep -Milliseconds $sampleIntervalMs
        $process.Refresh()
    }
    if ($terminalReason -ne 'PROCESS_EXITED' -and $null -ne $process -and -not $process.HasExited) {
        foreach ($id in $treeIds) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }
    }
    if ($null -ne $process) { $process.WaitForExit() }
}
finally {
    $writer.Flush()
    $writer.Dispose()
    $clock.Stop()
}

$exitCode = if ($null -ne $process -and $process.HasExited) { $process.ExitCode } else { $null }
$processHasExited = $false
if ($null -ne $process) {
    $process.Refresh()
    $processHasExited = [bool]$process.HasExited
    if ($processHasExited) {
        $process.WaitForExit()
        $process.Refresh()
        $exitCode = [int]$process.ExitCode
    }
}
$summary = [ordered]@{
    task_id = 'OV1-001-R4A_CPU_BOUND_REPLAY_PROFILING_AND_BOUNDED_THROUGHPUT_REPAIR'
    profile_mode = $Mode
    result = if ($terminalReason -eq 'PROCESS_EXITED' -and $exitCode -eq 0) { 'PROCESS_PASS' } else { 'STOPPED' }
    terminal_reason = $terminalReason
    exit_code = $exitCode
    process_id = if ($null -ne $process) { $process.Id } else { $null }
    process_has_exited_after_wait = $processHasExited
    started_at_utc = $started.ToString('o')
    elapsed_seconds = [Math]::Round($clock.Elapsed.TotalSeconds, 3)
    sample_interval_ms = $sampleIntervalMs
    progress_stall_seconds = $progressStallSeconds
    sample_count = $sampleCount
    peak_process_tree_working_set_bytes = $peakRssBytes
    hard_rss_cap_bytes = $hardRssBytes
    peak_process_tree_rss_headroom_bytes = $hardRssBytes - $peakRssBytes
    minimum_available_ram_bytes = $minimumAvailableRamBytes
    minimum_free_disk_bytes = $minimumFreeDiskBytes
    starting_available_ram_bytes = $availableRamBytes
    starting_free_disk_bytes = $freeDiskBytes
    required_disk_reserve_bytes = $diskReserveBytes
    repository_root = $actualRoot
    branch = $branch
    starting_head = $head
    main = $main
    source_directory = $source
    spool_directory = $spool
    stdout = $stdoutPath
    stderr = $stderrPath
    progress = Join-Path $profileOutput 'progress.jsonl'
    samples = $samplesPath
}
$summary | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $summaryPath -Encoding utf8
Write-Output ($summary | ConvertTo-Json -Compress -Depth 8)
if ($terminalReason -ne 'PROCESS_EXITED' -or $exitCode -ne 0) {
    throw "R4A profile stopped: $terminalReason (exit $exitCode)"
}
