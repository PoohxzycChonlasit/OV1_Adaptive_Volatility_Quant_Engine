param(
    [string]$Repository = 'F:\quant\OV1_Adaptive_Volatility_Quant_Engine'
)

$ErrorActionPreference = 'Stop'
$expectedHead = 'ed39bebc5059edbaf35c0f1cbce5a692d576f812'
$expectedMain = '9daab97bfa9952436a649cceec78319cba2cb8bb'
$hardRssBytes = 603979776
$watchdogSeconds = 1800
$startupRamFloorBytes = 1088MB
$startupDiskReserveBytes = 5632MB
$sourceRelative = 'evidence\OV1-001\public_four_hour_rerun\20260930T120436Z-adc7adb1b7'
$outputRelative = 'evidence\OV1-001\R4_NONPROMOTABLE_DIAGNOSTIC'

Set-Location -LiteralPath $Repository
$actualRoot = (Get-Location).Path
if ($actualRoot -ne $Repository) { throw "Repository root mismatch: $actualRoot" }
$branch = (git branch --show-current).Trim()
$head = (git rev-parse HEAD).Trim()
$main = (git rev-parse main).Trim()
if ($branch -ne 'task/ov1-001-historical-live-readonly-feasibility') {
    throw "Unexpected branch: $branch"
}
if ($head -ne $expectedHead) { throw "Unexpected HEAD: $head" }
if ($main -ne $expectedMain) { throw "Unexpected main: $main" }
if ((git rev-parse origin/task/ov1-001-historical-live-readonly-feasibility).Trim() -ne $head) {
    throw 'Task branch remote is not at the expected starting HEAD.'
}

$allowedPaths = @(
    '.gitignore',
    'src/ov1/execution/economics.py',
    'src/ov1/hedge/baseline.py',
    'src/ov1/market/normalize.py',
    'src/ov1/market/replay_spool.py',
    'src/ov1/market/storage.py',
    'src/ov1/quant/contracts.py',
    'src/ov1/quant/surface.py',
    'tests/test_market_data_capture.py',
    'tools/market_data/qualify_r4_replay.py',
    'tools/market_data/run_r4_qualification.ps1'
)
$statusLines = @(git status --porcelain=v1 --untracked-files=all)
foreach ($line in $statusLines) {
    $path = $line.Substring(3).Replace('\', '/')
    if ($path.StartsWith('evidence/OV1-000D/public_pilot_r2/.ov1-replay-spools/')) { continue }
    if ($allowedPaths -notcontains $path) { throw "Unexplained worktree change: $line" }
}

$source = Join-Path $Repository $sourceRelative
$output = Join-Path $Repository $outputRelative
if (-not (Test-Path -LiteralPath $source -PathType Container)) { throw 'Preserved source is missing.' }
if (Test-Path -LiteralPath (Join-Path $output 'OV1-001_R4_EVIDENCE_RECEIPT.json')) {
    throw 'R4 qualification receipt already exists; refusing a second heavy run.'
}

$os = Get-CimInstance Win32_OperatingSystem
$availableRamBytes = [int64]$os.FreePhysicalMemory * 1024
$disk = Get-PSDrive -Name F
$freeDiskBytes = [int64]$disk.Free
if ($availableRamBytes -lt $startupRamFloorBytes) {
    throw "Available RAM is below the established startup floor: $availableRamBytes"
}
if ($freeDiskBytes -lt (3GB + $startupDiskReserveBytes)) {
    throw "Insufficient free disk for estimated spool and reserve: $freeDiskBytes"
}

$busy = @(Get-CimInstance Win32_Process | Where-Object {
    $_.Name -match '^(python|pythonw|pytest)(\.exe)?$' -and
    $_.CommandLine -match '(pytest|ov1_001_pilot|capture.*deribit|qualify_r4_replay)'
})
if ($busy.Count -gt 0) {
    throw "Competing OV1/heavy process is active: $($busy | Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress)"
}

New-Item -ItemType Directory -Path $output -Force | Out-Null
$stdoutPath = Join-Path $output 'r4-qualification.stdout.log'
$stderrPath = Join-Path $output 'r4-qualification.stderr.log'
$samplesPath = Join-Path $output 'r4-resource-samples.jsonl'
$summaryPath = Join-Path $output 'r4-watchdog-summary.json'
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
$sampleIntervalMs = 250

try {
    $arguments = @(
        '.venv\Scripts\python.exe',
        'tools\market_data\qualify_r4_replay.py',
        '--source', $source,
        '--output', $output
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
        $progressPath = Join-Path $output 'r4-progress.json'
        $phase = 'STARTUP'
        if (Test-Path -LiteralPath $progressPath) {
            try { $phase = (Get-Content -Raw -LiteralPath $progressPath | ConvertFrom-Json).stage }
            catch { $phase = 'PROGRESS_READ_ERROR' }
        }
        $sample = @{
            timestamp_utc = [DateTimeOffset]::UtcNow.ToString('o')
            elapsed_seconds = [Math]::Round($clock.Elapsed.TotalSeconds, 3)
            phase = $phase
            process_ids = @($ids)
            process_tree_working_set_bytes = $rss
            available_ram_bytes = $freeRam
            free_disk_bytes = $freeDisk
        }
        $writer.WriteLine(($sample | ConvertTo-Json -Compress))
        $writer.Flush()
        $sampleCount++

        if ($rss -ge $hardRssBytes) { $terminalReason = 'RSS_HARD_CAP'; break }
        if ($clock.Elapsed.TotalSeconds -ge $watchdogSeconds) { $terminalReason = 'TIME_WATCHDOG'; break }
        if ($freeDisk -lt $startupDiskReserveBytes) { $terminalReason = 'DISK_RESERVE'; break }
        Start-Sleep -Milliseconds $sampleIntervalMs
        $process.Refresh()
    }
    if ($terminalReason -ne 'PROCESS_EXITED' -and $null -ne $process -and -not $process.HasExited) {
        foreach ($id in $ids) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }
    }
    if ($null -ne $process) { $process.WaitForExit() }
}
finally {
    $writer.Flush()
    $writer.Dispose()
    $clock.Stop()
}

$exitCode = if ($null -ne $process -and $process.HasExited) { $process.ExitCode } else { $null }
$summary = [ordered]@{
    task_id = 'OV1-001-R4_AUTHENTICATED_SPOOL_AND_RESOURCE_BOUNDED_REPLAY_QUALIFICATION_RESUME'
    result = if ($terminalReason -eq 'PROCESS_EXITED' -and $exitCode -eq 0) { 'PROCESS_PASS' } else { 'STOPPED' }
    terminal_reason = $terminalReason
    exit_code = $exitCode
    started_at_utc = $started.ToString('o')
    elapsed_seconds = [Math]::Round($clock.Elapsed.TotalSeconds, 3)
    sample_interval_ms = $sampleIntervalMs
    sample_count = $sampleCount
    peak_process_tree_working_set_bytes = $peakRssBytes
    hard_rss_cap_bytes = $hardRssBytes
    peak_process_tree_rss_headroom_bytes = $hardRssBytes - $peakRssBytes
    minimum_available_ram_bytes = $minimumAvailableRamBytes
    minimum_free_disk_bytes = $minimumFreeDiskBytes
    starting_available_ram_bytes = $availableRamBytes
    starting_free_disk_bytes = $freeDiskBytes
    estimated_spool_bytes = 3GB
    required_startup_disk_reserve_bytes = $startupDiskReserveBytes
    repository_root = $actualRoot
    branch = $branch
    starting_head = $head
    main = $main
    remote_ahead_behind = '0/0'
    competing_heavy_processes_at_start = 0
    peak_process_tree_process_count = $peakTreeProcessCount
    source_directory = $source
    stdout = $stdoutPath
    stderr = $stderrPath
    samples = $samplesPath
}
$summary | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $summaryPath -Encoding utf8
Write-Output ($summary | ConvertTo-Json -Compress -Depth 8)
if ($terminalReason -ne 'PROCESS_EXITED' -or $exitCode -ne 0) {
    throw "R4 qualification stopped: $terminalReason (exit $exitCode)"
}
