param(
    [string]$Repository = 'F:\quant\OV1_Adaptive_Volatility_Quant_Engine'
)

$ErrorActionPreference = 'Stop'
$expectedMain = '9daab97bfa9952436a649cceec78319cba2cb8bb'
$planRelative = 'evidence\OV1-001\R4B1C_RESOURCE_CONTRACT\r4b2-resource-plan-v1.json'
$sourceRelative = 'evidence\OV1-001\public_four_hour_rerun\20260930T120436Z-adc7adb1b7'
$outputRelative = 'evidence\OV1-001\R4B2_PRESERVED_DATA_QUALIFICATION'
$pythonPath = Join-Path $Repository '.venv\Scripts\python.exe'
$validatorPath = Join-Path $Repository 'tools\market_data\r4_resource_plan.py'
$qualifierPath = Join-Path $Repository 'tools\market_data\qualify_r4_replay.py'
$processTreePath = Join-Path $Repository 'tools\market_data\r4_process_tree.ps1'
$planPath = Join-Path $Repository $planRelative
$startedMonotonicNs = [long]0
$deadlineMonotonicNs = [long]0
$limitSeconds = [int]0
$planSha256 = $null
$process = $null
$writer = $null
$samplePath = $null
$terminalReason = 'PRECHECK'
$sampleCount = 0
$peakRssBytes = [long]0
$minimumAvailableRamBytes = [long]::MaxValue
$minimumFreeDiskBytes = [long]::MaxValue
$peakTreeProcessCount = 0
$lastProcessIds = @()
$cancelState = [hashtable]::Synchronized(@{ Requested = $false })
$cancelHandler = [System.ConsoleCancelEventHandler]{
    param($sender, $eventArgs)
    $eventArgs.Cancel = $true
    $cancelState.Requested = $true
}

function Get-MonotonicNanoseconds {
    $ticks = [long][System.Diagnostics.Stopwatch]::GetTimestamp()
    $frequency = [long][System.Diagnostics.Stopwatch]::Frequency
    return [long][Math]::Floor((([double]$ticks / [double]$frequency) * 1000000000.0))
}

function Write-R4TerminalReceipt {
    param(
        [string]$Reason,
        [string]$Result,
        [Nullable[int]]$ExitCode,
        [string]$OutputDirectory,
        [object]$Progress,
        [string]$ChildReceiptPath
    )

    $childReceiptHash = $null
    $childResult = $null
    if (Test-Path -LiteralPath $ChildReceiptPath -PathType Leaf) {
        $childReceiptHash = (Get-FileHash -LiteralPath $ChildReceiptPath -Algorithm SHA256).Hash.ToLowerInvariant()
        try {
            $childResult = Get-Content -Raw -LiteralPath $ChildReceiptPath | ConvertFrom-Json
        }
        catch {
            $childResult = $null
        }
    }
    $elapsedNs = [Math]::Max([long]0, (Get-MonotonicNanoseconds) - $startedMonotonicNs)
    $partial = $null
    if ($null -ne $Progress) {
        $partial = [ordered]@{
            phase = $Progress.stage
            raw_cursor = $Progress.raw_cursor
            normalized_count = $Progress.normalized_count
            source_records_verified = $Progress.source_records_verified
            source_records_normalized = $Progress.source_records_normalized
            transcript_checkpoints = $Progress.transcript_checkpoints
            cumulative_logical_io_bytes = $Progress.cumulative_logical_io_bytes
            logical_io_by_operation_bytes = $Progress.logical_io_by_operation_bytes
            last_progress_elapsed_ns = $Progress.monotonic_elapsed_ns
            terminal_state = $Progress.terminal_state
        }
    }
    $receipt = [ordered]@{
        task_id = 'OV1-001-R4B2_PRESERVED_DATA_QUALIFICATION'
        result = $Result
        terminal_reason = $Reason
        started_monotonic_ns = $startedMonotonicNs
        deadline_monotonic_ns = $deadlineMonotonicNs
        deadline_limit_seconds = $limitSeconds
        elapsed_monotonic_ns = $elapsedNs
        resource_plan_sha256 = $planSha256
        child_exit_code = $ExitCode
        child_result = if ($null -ne $childResult) { $childResult.result } else { $null }
        child_receipt_sha256 = $childReceiptHash
        partial_progress = $partial
        resource_extrema = @{
            peak_process_tree_rss_bytes = $peakRssBytes
            hard_rss_cap_bytes = 603979776
            minimum_available_ram_bytes = if ($minimumAvailableRamBytes -eq [long]::MaxValue) { $null } else { $minimumAvailableRamBytes }
            minimum_free_disk_bytes = if ($minimumFreeDiskBytes -eq [long]::MaxValue) { $null } else { $minimumFreeDiskBytes }
            peak_process_tree_count = $peakTreeProcessCount
            sample_count = $sampleCount
            sample_path = $samplePath
        }
        safety = @{
            network = $false
            private_api_or_credentials = $false
            account_or_order_activity = $false
            promotion = $false
            automatic_restart = $false
        }
    }
    $terminalPath = Join-Path $OutputDirectory 'OV1-001_R4B2_TERMINAL_RECEIPT.json'
    $receipt | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $terminalPath -Encoding utf8
    return $terminalPath
}

[Console]::add_CancelKeyPress($cancelHandler)
try {
    . $processTreePath
    $startedMonotonicNs = Get-MonotonicNanoseconds
    $Repository = (Resolve-Path -LiteralPath $Repository).Path
    if ((Get-Location).Path -ne $Repository) {
        Set-Location -LiteralPath $Repository
    }
    if ((Get-Location).Path -ne $Repository) {
        throw "Repository root mismatch: $((Get-Location).Path)"
    }

    $branch = (git branch --show-current).Trim()
    $head = (git rev-parse HEAD).Trim()
    $main = (git rev-parse main).Trim()
    if ($branch -ne 'task/ov1-001-historical-live-readonly-feasibility') {
        throw "Unexpected branch: $branch"
    }
    if ($main -ne $expectedMain) {
        throw "Unexpected main: $main"
    }
    $dirty = @(git status --porcelain=v1 --untracked-files=all)
    if ($dirty.Count -gt 0) {
        throw 'R4B2 requires a clean committed worktree.'
    }

    $relation = (git rev-list --left-right --count 'origin/task/ov1-001-historical-live-readonly-feasibility...HEAD').Trim()
    $relationParts = $relation -split '\s+'
    if ($relationParts.Count -ne 2 -or [int]$relationParts[0] -ne 0) {
        throw "Cached upstream relation is invalid or behind: $relation"
    }
    if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
        throw 'Configured Python interpreter is missing.'
    }
    if (-not (Test-Path -LiteralPath $planPath -PathType Leaf)) {
        throw 'Pinned resource plan is missing.'
    }

    $planJson = Get-Content -Raw -LiteralPath $planPath | ConvertFrom-Json
    $planSha256 = [string]$planJson.plan_sha256
    $validation = & $pythonPath $validatorPath --validate $planPath --require-executable 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "Pinned resource plan is non-executable or invalid: $($validation -join ' ')"
    }
    $planIdentity = ($validation | Select-Object -Last 1 | ConvertFrom-Json)
    if ($planIdentity.plan_sha256 -ne $planSha256 -or $planIdentity.executable -ne $true) {
        throw 'External resource-plan validation disagrees with the pinned plan.'
    }
    $limitSeconds = [int]$planIdentity.t_limit_seconds
    if ($limitSeconds -lt 1) {
        throw 'Pinned resource plan has no positive finite deadline.'
    }
    $deadlineMonotonicNs = $startedMonotonicNs + [int64]$limitSeconds * 1000000000

    $planHead = [string]$planJson.repository.expected_executable_head
    if ($planHead -notmatch '^[0-9a-f]{40}$' -or $head -ne $planHead) {
        throw "Repository HEAD does not equal the plan-pinned executable HEAD: $head"
    }
    $sourceId = [string]$planJson.source_identity.capture_session_id
    if ($sourceId -ne '20260930T120436Z-adc7adb1b7') {
        throw "Unexpected source identity in plan: $sourceId"
    }
    $source = Join-Path $Repository $sourceRelative
    if (-not (Test-Path -LiteralPath $source -PathType Container)) {
        throw 'Pinned preserved source directory is missing.'
    }

    $hardRssBytes = [long]$planJson.resource_guards.process_tree_rss_cap_bytes
    $minimumRamBytes = [long]$planJson.resource_guards.minimum_free_ram_bytes
    $startupDiskReserveBytes = [long]$planJson.resource_guards.startup_free_disk_reserve_bytes
    $estimatedSpoolBytes = [long]$planJson.resource_guards.estimated_spool_bytes
    $os = Get-CimInstance Win32_OperatingSystem
    $availableRamBytes = [long]$os.FreePhysicalMemory * 1024
    $freeDiskBytes = [long](Get-PSDrive -Name F).Free
    if ($availableRamBytes -lt $minimumRamBytes) {
        throw "Available RAM is below the unchanged startup floor: $availableRamBytes"
    }
    if ($freeDiskBytes -lt ($estimatedSpoolBytes + $startupDiskReserveBytes)) {
        throw "Insufficient free disk for the spool estimate plus reserve: $freeDiskBytes"
    }

    $busy = @(Get-CimInstance Win32_Process | Where-Object {
        $_.Name -match '^(python|pythonw|pytest)(\.exe)?$' -and
        $_.CommandLine -match '(pytest|profile_r4|qualify_r4_replay|ov1_001_pilot|R4B2)'
    })
    if ($busy.Count -gt 0) {
        throw "Competing OV1/heavy process is active: $($busy | Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress)"
    }

    if ((Get-MonotonicNanoseconds) -ge $deadlineMonotonicNs) {
        throw 'The pinned deadline elapsed during preflight; no child was launched.'
    }
    $output = Join-Path $Repository $outputRelative
    if (Test-Path -LiteralPath $output) {
        throw 'R4B2 output already exists; this owner-initiated attempt cannot be resumed.'
    }
    New-Item -ItemType Directory -Path $output | Out-Null
    $stdoutPath = Join-Path $output 'r4b2-qualification.stdout.log'
    $stderrPath = Join-Path $output 'r4b2-qualification.stderr.log'
    $samplePath = Join-Path $output 'r4b2-resource-samples.jsonl'
    $progressPath = Join-Path $output 'r4b2-progress.json'
    $childReceiptPath = Join-Path $output 'OV1-001_R4B2_EVIDENCE_RECEIPT.json'
    $writer = [IO.StreamWriter]::new($samplePath, $false, [Text.UTF8Encoding]::new($false))

    $arguments = @(
        $qualifierPath,
        '--source', $source,
        '--output', $output,
        '--resource-plan', $planPath,
        '--deadline-start-monotonic-ns', [string]$startedMonotonicNs,
        '--external-deadline-monotonic-ns', [string]$deadlineMonotonicNs,
        '--external-plan-sha256', $planSha256
    )
    $process = Start-Process -FilePath $pythonPath -ArgumentList $arguments -WorkingDirectory $Repository -PassThru -NoNewWindow -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath

    $terminalReason = 'PROCESS_EXITED'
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
        $lastProcessIds = @($ids)
        $rss = [long]0
        foreach ($processId in $ids) {
            $procItem = Get-Process -Id $processId -ErrorAction SilentlyContinue
            if ($null -ne $procItem) {
                $rss += [long]$procItem.WorkingSet64
            }
        }
        $peakTreeProcessCount = [Math]::Max($peakTreeProcessCount, $ids.Count)
        $os = Get-CimInstance Win32_OperatingSystem
        $freeRam = [long]$os.FreePhysicalMemory * 1024
        $freeDisk = [long](Get-PSDrive -Name F).Free
        $peakRssBytes = [Math]::Max($peakRssBytes, $rss)
        $minimumAvailableRamBytes = [Math]::Min($minimumAvailableRamBytes, $freeRam)
        $minimumFreeDiskBytes = [Math]::Min($minimumFreeDiskBytes, $freeDisk)

        $progress = $null
        $phase = 'STARTUP'
        if (Test-Path -LiteralPath $progressPath -PathType Leaf) {
            try {
                $progress = Get-Content -Raw -LiteralPath $progressPath | ConvertFrom-Json
                if ($null -ne $progress.stage) {
                    $phase = [string]$progress.stage
                }
            }
            catch {
                $phase = 'PROGRESS_READ_ERROR'
            }
        }
        $sample = [ordered]@{
            monotonic_elapsed_ns = [Math]::Max([long]0, (Get-MonotonicNanoseconds) - $startedMonotonicNs)
            phase = $phase
            raw_cursor = if ($null -ne $progress) { $progress.raw_cursor } else { $null }
            normalized_count = if ($null -ne $progress) { $progress.normalized_count } else { $null }
            cumulative_logical_io_bytes = if ($null -ne $progress) { $progress.cumulative_logical_io_bytes } else { 0 }
            process_tree_rss_bytes = $rss
            process_ids = @($ids)
            available_ram_bytes = $freeRam
            free_disk_bytes = $freeDisk
            terminal_state = if ($null -ne $progress) { $progress.terminal_state } else { 'RUNNING' }
        }
        $writer.WriteLine(($sample | ConvertTo-Json -Compress -Depth 8))
        $writer.Flush()
        $sampleCount++

        if ($cancelState.Requested) {
            $terminalReason = 'OWNER_STOP'
            break
        }
        if ($rss -ge $hardRssBytes) {
            $terminalReason = 'RSS_HARD_CAP'
            break
        }
        if ((Get-MonotonicNanoseconds) -ge $deadlineMonotonicNs) {
            $terminalReason = 'TIME_WATCHDOG'
            break
        }
        if ($freeDisk -lt $startupDiskReserveBytes) {
            $terminalReason = 'DISK_RESERVE'
            break
        }
        Start-Sleep -Milliseconds 250
        $process.Refresh()
    }

    if ($terminalReason -ne 'PROCESS_EXITED' -and $null -ne $process -and -not $process.HasExited) {
        Stop-R4ProcessTree -RootProcessId $process.Id -TrackedProcessIds $lastProcessIds
    }
    if ($null -ne $process) {
        $process.WaitForExit()
    }
    $exitCode = if ($null -ne $process -and $process.HasExited) { [Nullable[int]]$process.ExitCode } else { $null }
    $finalProgress = $null
    if (Test-Path -LiteralPath $progressPath -PathType Leaf) {
        try { $finalProgress = Get-Content -Raw -LiteralPath $progressPath | ConvertFrom-Json }
        catch { $finalProgress = $null }
    }
    $elapsedNs = (Get-MonotonicNanoseconds) - $startedMonotonicNs
    $child = $null
    if (Test-Path -LiteralPath $childReceiptPath -PathType Leaf) {
        try { $child = Get-Content -Raw -LiteralPath $childReceiptPath | ConvertFrom-Json }
        catch { $child = $null }
    }
    if ($terminalReason -eq 'PROCESS_EXITED') {
        if ($elapsedNs -gt ([int64]$limitSeconds * 1000000000)) {
            $terminalReason = 'TIME_WATCHDOG_AFTER_CHILD_EXIT'
        }
        elseif ($exitCode -ne 0 -or $null -eq $child -or $child.result -ne 'PASS') {
            $terminalReason = 'CHILD_FAILED_OR_TERMINAL_RECEIPT_MISSING'
        }
    }
    $terminalResult = if ($terminalReason -eq 'PROCESS_EXITED') { 'PASS' } else { 'INCOMPLETE' }
    $terminalPath = Write-R4TerminalReceipt -Reason $terminalReason -Result $terminalResult -ExitCode $exitCode -OutputDirectory $output -Progress $finalProgress -ChildReceiptPath $childReceiptPath
    Write-Output (Get-Content -Raw -LiteralPath $terminalPath)
    if ($terminalResult -ne 'PASS') {
        throw "R4B2 ended ${terminalResult}: $terminalReason (exit $exitCode)"
    }
}
finally {
    [Console]::remove_CancelKeyPress($cancelHandler)
    if ($null -ne $writer) {
        $writer.Flush()
        $writer.Dispose()
    }
}
