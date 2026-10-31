$script:R4B1C2Io = @{}
$script:R4B1C2IoClasses = @(
    'SOURCE', 'SPOOL_BUILD_INPUT', 'SPOOL_BUILD_OUTPUT', 'SPOOL_VERIFY',
    'TRAVERSAL_A', 'A_DIGESTS', 'A_PROBES', 'A_DIAGNOSTICS', 'TRAVERSAL_B',
    'B_DIGESTS', 'B_PROBES', 'COMPARISON', 'PROGRESS', 'HEARTBEAT',
    'RESOURCE_SAMPLES', 'STDOUT', 'STDERR', 'REPORT', 'TERMINAL_RECEIPT',
    'TEMP_FILES', 'MANIFEST_INVENTORY', 'OTHER'
)

function Add-R4B1C2IoObservation {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][ValidateSet('read', 'write')][string]$Direction,
        [Parameter(Mandatory = $true)][long]$Bytes,
        [Parameter(Mandatory = $true)][string]$Class,
        [int]$Operations = 1
    )
    $fullPath = [IO.Path]::GetFullPath($Path)
    $key = "$fullPath|$Class"
    if (-not $script:R4B1C2Io.ContainsKey($key)) {
        $script:R4B1C2Io[$key] = [ordered]@{
            path = $fullPath
            class = $Class
            read_bytes = [long]0
            write_bytes = [long]0
            read_operations = [long]0
            write_operations = [long]0
        }
    }
    $row = $script:R4B1C2Io[$key]
    if ($Direction -eq 'read') {
        $row.read_bytes += $Bytes
        $row.read_operations += $Operations
    } else {
        $row.write_bytes += $Bytes
        $row.write_operations += $Operations
    }
}

function Get-R4B1C2TrackedText {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [string]$Class = 'MANIFEST_INVENTORY'
    )
    $bytes = [IO.File]::ReadAllBytes($Path)
    Add-R4B1C2IoObservation -Path $Path -Direction read -Bytes $bytes.LongLength -Class $Class
    return [Text.Encoding]::UTF8.GetString($bytes)
}

function Get-R4B1C2TrackedJson {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [string]$Class = 'MANIFEST_INVENTORY'
    )
    $text = Get-R4B1C2TrackedText -Path $Path -Class $Class
    return $text | ConvertFrom-Json
}

function Get-R4B1C2ProgressObservation {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$ExpectedPackageId,
        [Parameter(Mandatory = $true)][string]$ExpectedPackageSha256,
        [Parameter(Mandatory = $true)][string]$ExpectedAttemptId,
        [Parameter(Mandatory = $true)][object[]]$ExpectedChildIdentities,
        [Parameter(Mandatory = $true)][bool]$ChildAlive,
        [Parameter(Mandatory = $true)][double]$StartupElapsedSeconds,
        [Parameter(Mandatory = $true)][double]$StartupTimeoutSeconds,
        [Parameter(Mandatory = $true)][double]$StaleTimeoutSeconds,
        [object]$LastValidProgress = $null,
        [long]$LastValidObservedTicks = 0,
        [long]$NowTicks = 0
    )
    if ($StartupElapsedSeconds -lt 0 -or $StartupTimeoutSeconds -le 0 -or
        $StaleTimeoutSeconds -le 0 -or @($ExpectedChildIdentities).Count -eq 0) {
        throw 'Progress observation identity or timing input is invalid.'
    }
    if ($NowTicks -eq 0) { $NowTicks = [Diagnostics.Stopwatch]::GetTimestamp() }
    $frequency = [double][Diagnostics.Stopwatch]::Frequency

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        if ($null -ne $LastValidProgress) {
            $age = ($NowTicks - $LastValidObservedTicks) / $frequency
            if ($age -gt $StaleTimeoutSeconds) {
                return [pscustomobject]@{
                    state = 'CHILD_PROGRESS_STALE'; progress_available = $false
                    child_progress = $null; failure_reason = 'Last valid progress exceeded the pinned runtime freshness bound.'
                    age_seconds = $age; attempts = 0; read_bytes = 0
                }
            }
            return [pscustomobject]@{
                state = 'CHILD_PROGRESS_IO_ERROR'; progress_available = $false
                child_progress = $null; failure_reason = 'Previously published progress disappeared.'
                age_seconds = $age; attempts = 0; read_bytes = 0
            }
        }
        if (-not $ChildAlive) {
            return [pscustomobject]@{
                state = 'CHILD_EXITED_BEFORE_PROGRESS'; progress_available = $false
                child_progress = $null; failure_reason = 'Child exited before publishing valid progress.'
                age_seconds = $null; attempts = 0; read_bytes = 0
            }
        }
        if ($StartupElapsedSeconds -gt $StartupTimeoutSeconds) {
            return [pscustomobject]@{
                state = 'CHILD_STARTUP_TIMEOUT'; progress_available = $false
                child_progress = $null; failure_reason = 'No valid progress arrived before the pinned startup deadline.'
                age_seconds = $StartupElapsedSeconds; attempts = 0; read_bytes = 0
            }
        }
        return [pscustomobject]@{
            state = 'CHILD_STARTING_NO_PROGRESS_YET'; progress_available = $false
            child_progress = $null; failure_reason = $null
            age_seconds = $StartupElapsedSeconds; attempts = 0; read_bytes = 0
        }
    }

    $bytes = $null
    $stream = $null
    $readSucceeded = $false
    $attempts = 0
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        $attempts = $attempt
        try {
            $share = [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
            $stream = [IO.File]::Open($Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, $share)
            if ($stream.Length -le 0 -or $stream.Length -gt 1048576) {
                return [pscustomobject]@{
                    state = 'CHILD_PROGRESS_MALFORMED'; progress_available = $false
                    child_progress = $null; failure_reason = 'Progress artifact is empty or exceeds the 1 MiB bound.'
                    age_seconds = $null; attempts = $attempts; read_bytes = 0
                }
            }
            $bytes = [byte[]]::new([int]$stream.Length)
            $offset = 0
            while ($offset -lt $bytes.Length) {
                $count = $stream.Read($bytes, $offset, $bytes.Length - $offset)
                if ($count -le 0) { break }
                $offset += $count
            }
            if ($offset -ne $bytes.Length) {
                return [pscustomobject]@{
                    state = 'CHILD_PROGRESS_MALFORMED'; progress_available = $false
                    child_progress = $null; failure_reason = 'Progress artifact ended before its published length.'
                    age_seconds = $null; attempts = $attempts; read_bytes = $offset
                }
            }
            Add-R4B1C2IoObservation -Path $Path -Direction read -Bytes $bytes.LongLength -Class 'PROGRESS'
            $readSucceeded = $true
            break
        } catch [IO.IOException] {
            if ($attempt -eq 3 -and -not (Test-Path -LiteralPath $Path -PathType Leaf) -and
                $null -eq $LastValidProgress -and $ChildAlive -and
                $StartupElapsedSeconds -le $StartupTimeoutSeconds) {
                return [pscustomobject]@{
                    state = 'CHILD_STARTING_NO_PROGRESS_YET'; progress_available = $false
                    child_progress = $null; failure_reason = $null
                    age_seconds = $StartupElapsedSeconds; attempts = $attempts; read_bytes = 0
                }
            }
            if ($attempt -eq 3) {
                return [pscustomobject]@{
                    state = 'CHILD_PROGRESS_IO_ERROR'; progress_available = $false
                    child_progress = $null; failure_reason = $_.Exception.Message
                    age_seconds = $null; attempts = $attempts; read_bytes = 0
                }
            }
        } finally {
            if ($null -ne $stream) { $stream.Dispose(); $stream = $null }
        }
    }
    if (-not $readSucceeded) {
        return [pscustomobject]@{
            state = 'CHILD_PROGRESS_IO_ERROR'; progress_available = $false
            child_progress = $null; failure_reason = 'Progress could not be read after three bounded attempts.'
            age_seconds = $null; attempts = $attempts; read_bytes = 0
        }
    }

    try {
        $progress = [Text.Encoding]::UTF8.GetString($bytes) | ConvertFrom-Json -ErrorAction Stop
    } catch {
        return [pscustomobject]@{
            state = 'CHILD_PROGRESS_MALFORMED'; progress_available = $false
            child_progress = $null; failure_reason = $_.Exception.Message
            age_seconds = $null; attempts = $attempts; read_bytes = $bytes.LongLength
        }
    }
    $required = @(
        'package_id', 'package_sha256', 'attempt_id', 'child_pid', 'child_creation_filetime',
        'phase', 'progress_sequence', 'elapsed_seconds', 'raw_cursor', 'normalized_cursor',
        'logical_io_read_bytes', 'logical_io_write_bytes', 'terminal_state'
    )
    foreach ($name in $required) {
        if ($null -eq $progress.PSObject.Properties[$name]) {
            return [pscustomobject]@{
                state = 'CHILD_PROGRESS_MALFORMED'; progress_available = $false
                child_progress = $null; failure_reason = "Required progress field is absent: $name"
                age_seconds = $null; attempts = $attempts; read_bytes = $bytes.LongLength
            }
        }
    }
    $childIdentityMatched = @($ExpectedChildIdentities | Where-Object {
        [int]$_.pid -eq [int]$progress.child_pid -and
        [long]$_.creation_filetime -eq [long]$progress.child_creation_filetime
    }).Count -gt 0
    if ($progress.package_id -cne $ExpectedPackageId -or
        ([string]$progress.package_sha256).ToLowerInvariant() -cne $ExpectedPackageSha256.ToLowerInvariant() -or
        $progress.attempt_id -cne $ExpectedAttemptId -or
        -not $childIdentityMatched) {
        return [pscustomobject]@{
            state = 'CHILD_PROGRESS_IDENTITY_MISMATCH'; progress_available = $false
            child_progress = $null; failure_reason = 'Progress package, attempt, or child identity differs.'
            age_seconds = $null; attempts = $attempts; read_bytes = $bytes.LongLength
        }
    }
    try {
        if ([long]$progress.progress_sequence -lt 1 -or
            [double]$progress.elapsed_seconds -lt 0 -or
            [long]$progress.raw_cursor -lt 0 -or [long]$progress.normalized_cursor -lt 0 -or
            [long]$progress.logical_io_read_bytes -lt 0 -or [long]$progress.logical_io_write_bytes -lt 0) {
            throw 'Progress counters contain a negative or zero sequence value.'
        }
    } catch {
        return [pscustomobject]@{
            state = 'CHILD_PROGRESS_MALFORMED'; progress_available = $false
            child_progress = $null; failure_reason = $_.Exception.Message
            age_seconds = $null; attempts = $attempts; read_bytes = $bytes.LongLength
        }
    }
    $progressUpdated = $true
    if ($null -ne $LastValidProgress) {
        $sameTraversal = $progress.traversal -eq $LastValidProgress.traversal
        $progressUpdated = [long]$progress.progress_sequence -gt [long]$LastValidProgress.progress_sequence
        $regressed = [long]$progress.progress_sequence -lt [long]$LastValidProgress.progress_sequence -or
            [double]$progress.elapsed_seconds -lt [double]$LastValidProgress.elapsed_seconds -or
            [long]$progress.logical_io_read_bytes -lt [long]$LastValidProgress.logical_io_read_bytes -or
            [long]$progress.logical_io_write_bytes -lt [long]$LastValidProgress.logical_io_write_bytes -or
            ($sameTraversal -and ([long]$progress.raw_cursor -lt [long]$LastValidProgress.raw_cursor -or
                [long]$progress.normalized_cursor -lt [long]$LastValidProgress.normalized_cursor))
        if ($regressed) {
            return [pscustomobject]@{
                state = 'CHILD_PROGRESS_REGRESSED'; progress_available = $false
                child_progress = $null; failure_reason = 'Progress sequence, elapsed time, or same-traversal cursor regressed.'
                age_seconds = $null; attempts = $attempts; read_bytes = $bytes.LongLength
            }
        }
        if (-not $progressUpdated) {
            $age = ($NowTicks - $LastValidObservedTicks) / $frequency
            if ($age -gt $StaleTimeoutSeconds) {
                return [pscustomobject]@{
                    state = 'CHILD_PROGRESS_STALE'; progress_available = $false
                    child_progress = $null; failure_reason = 'Progress sequence did not advance within the pinned runtime freshness bound.'
                    age_seconds = $age; attempts = $attempts; read_bytes = $bytes.LongLength
                }
            }
        }
    }
    return [pscustomobject]@{
        state = 'CHILD_PROGRESS_AVAILABLE'; progress_available = $true
        child_progress = $progress; failure_reason = $null
        age_seconds = if ($progressUpdated) { 0.0 } else { ($NowTicks - $LastValidObservedTicks) / $frequency }
        progress_updated = $progressUpdated; attempts = $attempts; read_bytes = $bytes.LongLength
    }
}

function New-R4B1C2HeartbeatProgressFields {
    param([Parameter(Mandatory = $true)][object]$Observation)
    $hasProgress = $Observation.state -eq 'CHILD_PROGRESS_AVAILABLE' -and
        $Observation.progress_available -eq $true -and $null -ne $Observation.child_progress
    if ($hasProgress -and $Observation.state -ne 'CHILD_PROGRESS_AVAILABLE') {
        throw 'Progress heartbeat state is inconsistent.'
    }
    if (-not $hasProgress -and $Observation.progress_available -eq $true) {
        throw 'Progress heartbeat claims availability without a valid progress object.'
    }
    $progress = if ($hasProgress) { $Observation.child_progress } else { $null }
    return [ordered]@{
        progress_available = $hasProgress
        progress_state = [string]$Observation.state
        progress_failure_reason = $Observation.failure_reason
        child_progress = $progress
        raw_cursor = if ($hasProgress) { [long]$progress.raw_cursor } else { [long]0 }
        normalized_cursor = if ($hasProgress) { [long]$progress.normalized_cursor } else { [long]0 }
        traversal = if ($hasProgress) { $progress.traversal } else { $null }
        cumulative_logical_read_io_bytes = if ($hasProgress) { [long]$progress.logical_io_read_bytes } else { [long]0 }
        cumulative_logical_write_io_bytes = if ($hasProgress) { [long]$progress.logical_io_write_bytes } else { [long]0 }
        child_terminal_state = if ($hasProgress) { [string]$progress.terminal_state } else { 'STARTING' }
    }
}

function Get-R4B1C2TrackedHash {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [string]$Class = 'MANIFEST_INVENTORY'
    )
    $item = Get-Item -LiteralPath $Path -ErrorAction Stop
    $hash = Get-FileHash -LiteralPath $Path -Algorithm SHA256 -ErrorAction Stop
    Add-R4B1C2IoObservation -Path $Path -Direction read -Bytes $item.Length -Class $Class
    return $hash.Hash.ToLowerInvariant()
}

function Write-R4B1C2AtomicJson {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][object]$Value,
        [string]$Class = 'REPORT'
    )
    $parent = Split-Path -Parent $Path
    $temporary = "$Path.$PID.tmp"
    $bytes = ConvertTo-R4B1C2JsonBytes -Value $Value
    $stream = [IO.File]::Open($temporary, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try {
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
    } finally { $stream.Dispose() }
    Add-R4B1C2IoObservation -Path $temporary -Direction write -Bytes 0 -Class 'TEMP_FILES'
    Move-Item -LiteralPath $temporary -Destination $Path -Force
    Add-R4B1C2IoObservation -Path $Path -Direction write -Bytes $bytes.LongLength -Class $Class
    return $bytes.LongLength
}

function ConvertTo-R4B1C2JsonBytes {
    param([Parameter(Mandatory = $true)][object]$Value)
    $json = $Value | ConvertTo-Json -Depth 40
    return [Text.UTF8Encoding]::new($false).GetBytes($json + "`n")
}

function Get-R4B1C2IoSnapshot {
    $rows = @($script:R4B1C2Io.Values | Sort-Object path)
    $readBytes = [long]0; $writeBytes = [long]0; $readOperations = [long]0; $writeOperations = [long]0
    $byClass = [ordered]@{}
    foreach ($class in $script:R4B1C2IoClasses) {
        $byClass[$class] = [ordered]@{
            read_bytes = [long]0; write_bytes = [long]0
            read_operations = [long]0; write_operations = [long]0
        }
    }
    foreach ($row in $rows) {
        $readBytes += [long]$row.read_bytes; $writeBytes += [long]$row.write_bytes
        $readOperations += [long]$row.read_operations; $writeOperations += [long]$row.write_operations
        if (-not $byClass.Contains($row.class)) {
            $byClass[$row.class] = [ordered]@{
                read_bytes = [long]0; write_bytes = [long]0
                read_operations = [long]0; write_operations = [long]0
            }
        }
        foreach ($field in @('read_bytes', 'write_bytes', 'read_operations', 'write_operations')) {
            $byClass[$row.class][$field] += $row[$field]
        }
    }
    return [ordered]@{
        semantics = 'Wrapper-side logical byte and file-API operation ledger. Child Python file payloads are in the child ledger. Native per-process Windows I/O counters are separate and are not added to logical bytes.'
        files = $rows
        by_class = $byClass
        read_bytes = $readBytes; write_bytes = $writeBytes
        read_operations = $readOperations; write_operations = $writeOperations
    }
}

function New-R4B1C2CompleteAttemptIoLedger {
    param(
        [Parameter(Mandatory = $true)][object]$ChildIo,
        [object[]]$AdditionalChildRows = @(),
        [Parameter(Mandatory = $true)][object]$WrapperIo,
        [Parameter(Mandatory = $true)][string]$LedgerPath,
        [Parameter(Mandatory = $true)][long]$TerminalWriteBytes,
        [Parameter(Mandatory = $true)][long]$ReadCapBytes
    )
    $childRows = @($ChildIo.files | ForEach-Object {
        [ordered]@{
            path = [string]$_.path; class = [string]$_.class
            read_bytes = [long]$_.read_bytes; write_bytes = [long]$_.write_bytes
            read_operations = [long]$_.read_operations; write_operations = [long]$_.write_operations
            authenticated_logical_bytes_subset = [long]$_.authenticated_logical_bytes_subset
        }
    })
    foreach ($row in $AdditionalChildRows) {
        $childRows += [ordered]@{
            path = [IO.Path]::GetFullPath([string]$row.path); class = [string]$row.class
            read_bytes = [long]$row.read_bytes; write_bytes = [long]$row.write_bytes
            read_operations = [long]$row.read_operations; write_operations = [long]$row.write_operations
            authenticated_logical_bytes_subset = [long]0
        }
    }
    $childByClass = [ordered]@{}
    foreach ($class in $script:R4B1C2IoClasses) {
        $childByClass[$class] = [ordered]@{
            read_bytes = [long]0; write_bytes = [long]0
            read_operations = [long]0; write_operations = [long]0
            authenticated_logical_bytes_subset = [long]0
        }
    }
    foreach ($row in $childRows) {
        $class = [string]$row.class
        foreach ($field in @('read_bytes', 'write_bytes', 'read_operations', 'write_operations', 'authenticated_logical_bytes_subset')) {
            $childByClass[$class][$field] += [long]$row[$field]
        }
    }
    $childLedger = [ordered]@{
        semantics = [string]$ChildIo.semantics
        classification_complete = ($ChildIo.classification_complete -eq $true)
        files = $childRows; by_class = $childByClass
        read_bytes = [long](($childRows | ForEach-Object { [long]$_.read_bytes } | Measure-Object -Sum).Sum)
        write_bytes = [long](($childRows | ForEach-Object { [long]$_.write_bytes } | Measure-Object -Sum).Sum)
        read_operations = [long](($childRows | ForEach-Object { [long]$_.read_operations } | Measure-Object -Sum).Sum)
        write_operations = [long](($childRows | ForEach-Object { [long]$_.write_operations } | Measure-Object -Sum).Sum)
        authenticated_logical_bytes = [long]$ChildIo.authenticated_logical_bytes
    }
    $wrapperRows = @($WrapperIo.files | ForEach-Object {
        [ordered]@{
            path = [string]$_.path; class = [string]$_.class
            read_bytes = [long]$_.read_bytes; write_bytes = [long]$_.write_bytes
            read_operations = [long]$_.read_operations; write_operations = [long]$_.write_operations
        }
    })
    $wrapperRows += [ordered]@{
        path = [IO.Path]::GetFullPath($LedgerPath); class = 'MANIFEST_INVENTORY'
        read_bytes = [long]0; write_bytes = [long]0; read_operations = [long]0; write_operations = [long]0
    }
    $wrapperRows += [ordered]@{
        path = [IO.Path]::GetFullPath("$LedgerPath.$PID.tmp"); class = 'TEMP_FILES'
        read_bytes = [long]0; write_bytes = [long]0; read_operations = [long]0; write_operations = [long]1
    }
    $terminalFullPath = [IO.Path]::GetFullPath((Join-Path (Split-Path -Parent $LedgerPath) 'owner-resource-terminal-receipt.json'))
    $wrapperRows += [ordered]@{
        path = $terminalFullPath; class = 'TERMINAL_RECEIPT'
        read_bytes = [long]0; write_bytes = $TerminalWriteBytes; read_operations = [long]0; write_operations = [long]1
    }
    $wrapperRows += [ordered]@{
        path = [IO.Path]::GetFullPath("$terminalFullPath.$PID.tmp"); class = 'TEMP_FILES'
        read_bytes = [long]0; write_bytes = [long]0; read_operations = [long]0; write_operations = [long]1
    }

    $selfBytes = [long]0
    $payload = $null
    for ($attempt = 0; $attempt -lt 12; $attempt++) {
        $selfRow = $wrapperRows | Where-Object { $_.path -eq [IO.Path]::GetFullPath($LedgerPath) } | Select-Object -First 1
        $selfRow.write_bytes = $selfBytes
        $selfRow.write_operations = 1
        $combinedRows = $childRows + $wrapperRows
        $byClass = [ordered]@{}
        foreach ($class in $script:R4B1C2IoClasses) {
            $byClass[$class] = [ordered]@{
                read_bytes = [long]0; write_bytes = [long]0
                read_operations = [long]0; write_operations = [long]0
                authenticated_logical_bytes_subset = [long]0
            }
        }
        foreach ($row in $combinedRows) {
            $class = [string]$row.class
            if (-not $byClass.Contains($class)) {
                $byClass[$class] = [ordered]@{
                    read_bytes = [long]0; write_bytes = [long]0
                    read_operations = [long]0; write_operations = [long]0
                    authenticated_logical_bytes_subset = [long]0
                }
            }
            foreach ($field in @('read_bytes', 'write_bytes', 'read_operations', 'write_operations')) {
                $byClass[$class][$field] += [long]$row[$field]
            }
            $byClass[$class].authenticated_logical_bytes_subset += [long]$row.authenticated_logical_bytes_subset
        }
        $wrapperByClass = [ordered]@{}
        foreach ($class in $script:R4B1C2IoClasses) {
            $wrapperByClass[$class] = [ordered]@{
                read_bytes = [long]0; write_bytes = [long]0
                read_operations = [long]0; write_operations = [long]0
            }
        }
        foreach ($row in $wrapperRows) {
            $class = [string]$row.class
            foreach ($field in @('read_bytes', 'write_bytes', 'read_operations', 'write_operations')) {
                $wrapperByClass[$class][$field] += [long]$row[$field]
            }
        }
        $readBytes = [long](($combinedRows | ForEach-Object { [long]$_.read_bytes } | Measure-Object -Sum).Sum)
        $writeBytes = [long](($combinedRows | ForEach-Object { [long]$_.write_bytes } | Measure-Object -Sum).Sum)
        $authenticatedBytes = [long]$childLedger.authenticated_logical_bytes
        $payload = [ordered]@{
            schema = 'ov1.r4b1c2.complete-attempt-io-ledger.v1'
            semantics = 'Child logical payload bytes are instrumented Python file API payloads. Wrapper reads are observed complete file scans or byte reads; wrapper writes are exact serialized payloads and resource-line bytes. Atomic temp-file rename is counted as one TEMP_FILES operation with zero additive payload bytes. Terminal and this ledger writes are included; the ledger write uses a fixed-point self-size. Windows process transfer counters are separate and never added.'
            classification_complete = ($childLedger.classification_complete -eq $true)
            child_process = $childLedger
            wrapper_process = [ordered]@{
                files = $wrapperRows; by_class = $wrapperByClass
                read_bytes = [long](($wrapperRows | ForEach-Object { [long]$_.read_bytes } | Measure-Object -Sum).Sum)
                write_bytes = [long](($wrapperRows | ForEach-Object { [long]$_.write_bytes } | Measure-Object -Sum).Sum)
                read_operations = [long](($wrapperRows | ForEach-Object { [long]$_.read_operations } | Measure-Object -Sum).Sum)
                write_operations = [long](($wrapperRows | ForEach-Object { [long]$_.write_operations } | Measure-Object -Sum).Sum)
                terminal_receipt_predicted_write_bytes = $TerminalWriteBytes
                ledger_self_write_bytes = $selfBytes
            }
            complete_attempt = [ordered]@{
                files = $combinedRows; by_class = $byClass
                read_bytes = $readBytes; write_bytes = $writeBytes
                read_operations = [long](($combinedRows | ForEach-Object { [long]$_.read_operations } | Measure-Object -Sum).Sum)
                write_operations = [long](($combinedRows | ForEach-Object { [long]$_.write_operations } | Measure-Object -Sum).Sum)
                authenticated_logical_bytes_subset = $authenticatedBytes
                authenticated_bytes_are_non_additive_subset = $true
                logical_read_cap_bytes = $ReadCapBytes
                logical_read_cap_applies_to_all_measured_logical_reads = $true
                cap_exceeded = ($readBytes -gt $ReadCapBytes)
            }
            self_write_accounting = 'The final ledger payload length is computed to a byte-length fixed point and counted once; no reads or writes occur after it except the terminal receipt write already included above.'
        }
        $actualBytes = (ConvertTo-R4B1C2JsonBytes -Value $payload).LongLength
        if ($actualBytes -eq $selfBytes) { break }
        $selfBytes = $actualBytes
        $payload.wrapper_process.ledger_self_write_bytes = $selfBytes
    }
    $selfRow = $wrapperRows | Where-Object { $_.path -eq [IO.Path]::GetFullPath($LedgerPath) } | Select-Object -First 1
    if ($null -eq $selfRow -or $selfRow.write_bytes -ne (ConvertTo-R4B1C2JsonBytes -Value $payload).LongLength) {
        throw 'Complete-attempt ledger self-write length did not converge.'
    }
    $missing = @($script:R4B1C2IoClasses | Where-Object { $null -eq $byClass[$_ ] })
    if ($missing.Count -gt 0 -or $readBytes -gt $ReadCapBytes -or $authenticatedBytes -gt $readBytes) {
        throw "Complete-attempt I/O failed: missing=$($missing -join ',') read=$readBytes cap=$ReadCapBytes authenticated=$authenticatedBytes."
    }
    return $payload
}

function Assert-R4B1C2BehindZero {
    param([Parameter(Mandatory = $true)][string]$Relation)
    $parts = $Relation.Trim() -split '\s+'
    if ($parts.Count -ne 2) { throw "Malformed cached upstream relation: $Relation" }
    $behind = 0; $ahead = 0
    if (-not [int]::TryParse($parts[0], [ref]$behind) -or
        -not [int]::TryParse($parts[1], [ref]$ahead) -or $behind -lt 0 -or $ahead -lt 0) {
        throw "Malformed cached upstream relation: $Relation"
    }
    if ($behind -ne 0) { throw "Repository is behind cached upstream by $behind commit(s)." }
    return [pscustomobject]@{ behind = $behind; ahead = $ahead; policy = 'BEHIND_ZERO_AHEAD_INFORMATIONAL' }
}

function Assert-R4B1C2ExactChangedPaths {
    param([string[]]$Actual, [string[]]$Allowed)
    $a = @($Actual | Sort-Object -Unique)
    $b = @($Allowed | Sort-Object -Unique)
    if (($a -join "`n") -cne ($b -join "`n")) {
        throw "Delivery commit path set differs from package allowlist. Actual: $($a -join ', ')"
    }
}

function Get-R4B1C2PowerState {
    $text = (& powercfg.exe /query SCHEME_CURRENT SUB_SLEEP STANDBYIDLE 2>&1 | Out-String)
    if ($LASTEXITCODE -ne 0) { throw 'Unable to read active sleep timeout state.' }
    $acMatch = [regex]::Match($text, '(?im)Current AC Power Setting Index:\s*0x([0-9a-f]+)')
    $dcMatch = [regex]::Match($text, '(?im)Current DC Power Setting Index:\s*0x([0-9a-f]+)')
    if (-not $acMatch.Success -or -not $dcMatch.Success) {
        throw 'Sleep timeout values could not be parsed; refusing to claim sleep prevention.'
    }
    $ac = [Convert]::ToUInt32($acMatch.Groups[1].Value, 16)
    $dc = [Convert]::ToUInt32($dcMatch.Groups[1].Value, 16)
    return [pscustomobject]@{
        active_plan = ((& powercfg.exe /getactivescheme 2>&1 | Out-String).Trim())
        standby_ac_seconds = $ac
        standby_dc_seconds = $dc
        sleep_disabled = ($ac -eq 0 -and $dc -eq 0)
    }
}

function Get-R4B1C2ProcessAncestors {
    param([int]$ProcessId)
    $rows = @(Get-CimInstance Win32_Process)
    $parents = @{}
    foreach ($row in $rows) { $parents[[int]$row.ProcessId] = [int]$row.ParentProcessId }
    $ids = [Collections.Generic.HashSet[int]]::new()
    $current = $ProcessId
    while ($current -gt 0 -and $ids.Add($current) -and $parents.ContainsKey($current)) {
        $current = $parents[$current]
    }
    return ,$ids
}

function Assert-R4B1C2OutputDirectoryAbsent {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (Test-Path -LiteralPath $Path) { throw "Package output path already exists: $Path" }
}

function Assert-R4B1C2PackageDigest {
    param([Parameter(Mandatory = $true)][string]$Actual, [Parameter(Mandatory = $true)][string]$Expected)
    if ($Expected -notmatch '^[0-9a-fA-F]{64}$' -or $Actual -cne $Expected.ToLowerInvariant()) {
        throw 'Pinned package SHA-256 mismatch.'
    }
}

function Get-R4B1C2SingleLine {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$Lines,
        [Parameter(Mandatory = $true)][string]$Context
    )
    $normalized = @($Lines | ForEach-Object { [string]$_ })
    if ($normalized.Count -ne 1 -or [string]::IsNullOrWhiteSpace($normalized[0])) {
        throw "$Context must return exactly one nonempty line."
    }
    return $normalized[0].Trim()
}

function Assert-R4B1C2RuntimeIdentity {
    param(
        [Parameter(Mandatory = $true)][string]$ActualHead,
        [Parameter(Mandatory = $true)][string]$ExpectedHead,
        [Parameter(Mandatory = $true)][string]$ActualBranch,
        [Parameter(Mandatory = $true)][string]$ExpectedBranch,
        [Parameter(Mandatory = $true)][string]$ActualSourceIdentity,
        [Parameter(Mandatory = $true)][string]$ExpectedSourceIdentity
    )
    if ($ActualHead -cne $ExpectedHead -or $ActualBranch -cne $ExpectedBranch -or
        $ActualSourceIdentity -cne $ExpectedSourceIdentity) {
        throw 'Runtime HEAD, branch, or source identity differs from the package authority.'
    }
}

function Assert-R4B1C2OneUseAvailable {
    param(
        [Parameter(Mandatory = $true)][string]$OutputPath,
        [Parameter(Mandatory = $true)][string]$MarkerPath,
        [Parameter(Mandatory = $true)][string]$ActualPackageSha256,
        [Parameter(Mandatory = $true)][string]$ExpectedPackageSha256
    )
    if ($ActualPackageSha256 -cne $ExpectedPackageSha256 -or
        (Test-Path -LiteralPath $OutputPath) -or (Test-Path -LiteralPath $MarkerPath)) {
        throw 'Package 005 one-use attempt is already consumed or identity mismatched.'
    }
}

function Test-R4B1C2CancellationGraceElapsed {
    param([double]$ElapsedSeconds, [double]$GraceSeconds = 30)
    if ($ElapsedSeconds -lt 0 -or $GraceSeconds -le 0) { throw 'Cancellation timing input is invalid.' }
    return $ElapsedSeconds -ge $GraceSeconds
}

function Assert-R4B1C2NoCompetingProcesses {
    param([object[]]$Processes)
    if (@($Processes).Count -gt 0) {
        throw "Conflicting heavy process found: $(@($Processes | ConvertTo-Json -Compress -Depth 5))"
    }
}

function New-R4B1C2ExceptionState {
    param([bool]$Occurred, [AllowNull()][object]$Text)
    if (-not $Occurred -and $null -ne $Text -and [string]$Text -ne '') {
        throw 'Exception text cannot be present when occurred=false.'
    }
    return [pscustomobject]@{
        state = if ($Occurred) { 'EXCEPTION_OCCURRED' } else { 'NO_EXCEPTION' }
        occurred = $Occurred
        text = if ($Occurred) { if ($null -eq $Text) { '' } else { [string]$Text } } else { $null }
        absent_check = -not $Occurred
    }
}

function Test-R4B1C2WatchdogElapsed {
    param([double]$ElapsedSeconds, [double]$LimitSeconds)
    if ($ElapsedSeconds -lt 0 -or $LimitSeconds -le 0) { throw 'Watchdog timing input is invalid.' }
    return $ElapsedSeconds -ge $LimitSeconds
}

function Test-R4B1C2ChildSuccessContract {
    param(
        [Parameter(Mandatory = $true)][object]$Report,
        [Parameter(Mandatory = $true)][object]$IoLedger,
        [Parameter(Mandatory = $true)][object]$Package,
        [Parameter(Mandatory = $true)][string]$ExpectedHead,
        [Parameter(Mandatory = $true)][int]$WrapperPid,
        [Parameter(Mandatory = $true)][long]$WrapperCreationFiletime,
        [Parameter(Mandatory = $true)][int]$ChildPid,
        [Parameter(Mandatory = $true)][long]$ChildCreationFiletime
    )
    $checks = [ordered]@{
        result_complete = ($Report.result -eq 'MEASUREMENT_COMPLETE')
        repository_identity = ($Report.repository.head -eq $ExpectedHead -and $Report.repository.branch -eq $Package.branch)
        wrapper_identity = ([int]$Report.owner_wrapper.pid -eq $WrapperPid -and [long]$Report.owner_wrapper.creation_filetime -eq $WrapperCreationFiletime)
        child_identity = ([int]$Report.measurement_child.pid -eq $ChildPid -and [long]$Report.measurement_child.creation_filetime -eq $ChildCreationFiletime)
        source_identity = ($Report.source.session_id -eq $Package.source_session_id -and $Report.source.identity -eq $Package.source_identity -and
            ($Report.source.source_hashes_before | ConvertTo-Json -Compress) -ceq ($Report.source.source_hashes_after | ConvertTo-Json -Compress) -and
            [long]$Report.source.source_bytes_before -eq [long]$Package.source_bytes -and
            [long]$Report.source.source_bytes_after -eq [long]$Package.source_bytes)
        fresh_spool = ($Report.fresh_spool.built -eq $true -and $Report.fresh_spool.existing_spool_mutated -eq $false -and
            $Report.fresh_spool.manifest_sha256 -eq $Package.fresh_spool_manifest_sha256 -and
            [long]$Report.fresh_spool.bytes -eq [long]$Package.fresh_spool_bytes_expected -and
            ($Report.fresh_spool.before | ConvertTo-Json -Compress) -ceq ($Report.fresh_spool.after | ConvertTo-Json -Compress))
        traversal_a = ($Report.traversal_a.eof_observed -eq $true -and [long]$Report.traversal_a.raw_steps -eq 671670 -and
            [long]$Report.traversal_a.normalized_emissions -eq 751085)
        traversal_b = ($Report.traversal_b.eof_observed -eq $true -and [long]$Report.traversal_b.raw_steps -eq 671670 -and
            [long]$Report.traversal_b.normalized_emissions -eq 751085)
        distinct_issuers = ($Report.traversal_counts.issuer_identities_distinct -eq $true)
        logical_io_cap = ([long]$Report.logical_io.cumulative_logical_read_bytes -le [long]$Package.cumulative_logical_read_io_cap_bytes -and
            [long]$Report.logical_io.cumulative_logical_read_cap_bytes -eq [long]$Package.cumulative_logical_read_io_cap_bytes -and
            $Report.logical_io.cap_exceeded -eq $false -and
            [long]$Report.logical_io.authenticated_logical_read_bytes_subset -le [long]$Report.logical_io.cumulative_logical_read_bytes)
        io_ledger_complete = ($IoLedger.classification_complete -eq $true -and
            $null -ne $IoLedger.child_process.by_class -and
            $null -ne $IoLedger.complete_attempt.by_class -and
            @($Package.required_io_classes | Where-Object { $null -eq $IoLedger.child_process.by_class.PSObject.Properties[$_] -or $null -eq $IoLedger.complete_attempt.by_class.PSObject.Properties[$_] }).Count -eq 0 -and
            [long]$IoLedger.complete_attempt.read_bytes -le [long]$Package.cumulative_logical_read_io_cap_bytes -and
            [long]$IoLedger.complete_attempt.authenticated_logical_bytes_subset -le [long]$IoLedger.complete_attempt.read_bytes)
        timing_ledger_16 = (@($Report.timing.phase_ledger_16).Count -eq 16 -and
            (@($Report.timing.phase_ledger_16.phase_id) -join ',') -ceq '01,02,03,04,05,06,07,08,09,10,11,12,13,14,15,16' -and
            @($Report.timing.phase_ledger_16 | Where-Object { $_.classification -ne 'MEASURED_SINGLE_ATTEMPT' -or $null -eq $_.wall_seconds -or $null -eq $_.process_cpu_seconds }).Count -eq 0)
        no_r4b2_or_network = ($Report.resource_gates.r4b2_launched -eq $false -and $Report.safety.network -eq $false -and
            $Report.safety.private_api_or_credentials -eq $false -and $Report.safety.account_or_order_activity -eq $false)
    }
    return [pscustomobject]@{ pass = (@($checks.Values | Where-Object { $_ -ne $true }).Count -eq 0); checks = $checks }
}

function Get-R4B1C2CompetingHeavyProcesses {
    param([int]$WrapperPid, [int[]]$OwnedProcessIds = @())
    $ancestors = Get-R4B1C2ProcessAncestors -ProcessId $WrapperPid
    $owned = [Collections.Generic.HashSet[int]]::new()
    foreach ($processId in $OwnedProcessIds) { [void]$owned.Add($processId) }
    $pattern = '(?i)(OV1|R4B1C2|R4B2|profile_r4|qualify_r4_replay|resource_gap)'
    return @(Get-CimInstance Win32_Process | Where-Object {
        -not $ancestors.Contains([int]$_.ProcessId) -and
        -not $owned.Contains([int]$_.ProcessId) -and
        $_.Name -match '^(python|pythonw|pytest|powershell|pwsh|Rscript)(\.exe)?$' -and
        [string]$_.CommandLine -match $pattern
    } | Select-Object ProcessId, ParentProcessId, Name, CommandLine)
}

function New-R4B1C2HostMemoryDecision {
    param(
        [Parameter(Mandatory = $true)][AllowNull()][object]$Observation,
        [Parameter(Mandatory = $true)][long]$MinimumAvailablePhysicalBytes,
        [Parameter(Mandatory = $true)][long]$MinimumCommitHeadroomBytes
    )

    $source = 'Win32_OperatingSystem, Win32_ComputerSystem, and Memory performance counters'
    $counterObservationCurrent = ($null -ne $Observation -and $Observation.commit_observation_current -eq $true)
    $counterSampleMaxAgeSeconds = if ($null -ne $Observation) { $Observation.commit_counter_max_age_seconds } else { $null }
    $counterSampleAgeSeconds = if ($null -ne $Observation) { $Observation.commit_counter_sample_age_seconds } else { $null }
    $counterSampleSkewSeconds = if ($null -ne $Observation) { $Observation.commit_counter_sample_skew_seconds } else { $null }
    $counterTimestamps = if ($null -ne $Observation) { $Observation.commit_counter_timestamps_utc } else { $null }
    if ($null -eq $Observation -or $Observation.valid -ne $true) {
        return [pscustomobject]@{
            state = 'HOST_MEMORY_OBSERVATION_UNAVAILABLE'; source = $source
            observed_at_utc = if ($null -ne $Observation) { $Observation.observed_at_utc } else { [DateTime]::UtcNow.ToString('o') }
            physical_total_bytes = $null; physical_available_bytes = $null
            committed_bytes = $null; commit_limit_bytes = $null; commit_headroom_bytes = $null
            commit_observation_current = $counterObservationCurrent
            commit_counter_max_age_seconds = $counterSampleMaxAgeSeconds
            commit_counter_sample_age_seconds = $counterSampleAgeSeconds
            commit_counter_sample_skew_seconds = $counterSampleSkewSeconds
            commit_counter_timestamps_utc = $counterTimestamps
            minimum_available_physical_bytes = $MinimumAvailablePhysicalBytes
            minimum_commit_headroom_bytes = $MinimumCommitHeadroomBytes
            pagefile_configuration = if ($null -ne $Observation) { $Observation.pagefile_configuration } else { $null }
            pagefile_usage = if ($null -ne $Observation) { $Observation.pagefile_usage } else { $null }
            reason = if ($null -ne $Observation -and $Observation.reason) { [string]$Observation.reason } else { 'Required host memory metrics were not observed.' }
            action = 'BLOCK_CHILD_START_OR_REQUEST_EXISTING_JOB_TERMINATION'
        }
    }

    $total = [long]$Observation.physical_total_bytes
    $available = [long]$Observation.physical_available_bytes
    $committed = [long]$Observation.committed_bytes
    $limit = [long]$Observation.commit_limit_bytes
    $headroom = $limit - $committed
    $valid = ($total -gt 0 -and $available -ge 0 -and $available -le $total -and
        $committed -ge 0 -and $limit -gt 0 -and $committed -le $limit -and
        $counterObservationCurrent -and
        $MinimumAvailablePhysicalBytes -ge 0 -and $MinimumCommitHeadroomBytes -ge 0)
    if (-not $valid) {
        return [pscustomobject]@{
            state = 'HOST_MEMORY_OBSERVATION_UNAVAILABLE'; source = $source
            observed_at_utc = $Observation.observed_at_utc
            physical_total_bytes = $total; physical_available_bytes = $available
            committed_bytes = $committed; commit_limit_bytes = $limit; commit_headroom_bytes = $headroom
            commit_observation_current = $counterObservationCurrent
            commit_counter_max_age_seconds = $counterSampleMaxAgeSeconds
            commit_counter_sample_age_seconds = $counterSampleAgeSeconds
            commit_counter_sample_skew_seconds = $counterSampleSkewSeconds
            commit_counter_timestamps_utc = $counterTimestamps
            minimum_available_physical_bytes = $MinimumAvailablePhysicalBytes
            minimum_commit_headroom_bytes = $MinimumCommitHeadroomBytes
            pagefile_configuration = $Observation.pagefile_configuration; pagefile_usage = $Observation.pagefile_usage
            reason = 'One or more host memory counters were invalid or inconsistent.'
            action = 'BLOCK_CHILD_START_OR_REQUEST_EXISTING_JOB_TERMINATION'
        }
    }

    $state = if ($available -lt $MinimumAvailablePhysicalBytes) {
        'HOST_MEMORY_INSUFFICIENT_HEADROOM'
    } elseif ($headroom -lt $MinimumCommitHeadroomBytes) {
        'HOST_COMMIT_INSUFFICIENT_HEADROOM'
    } else {
        'HOST_MEMORY_OK'
    }
    $reason = switch ($state) {
        'HOST_MEMORY_INSUFFICIENT_HEADROOM' { 'Available physical memory is below the pinned package floor.' }
        'HOST_COMMIT_INSUFFICIENT_HEADROOM' { 'System commit headroom is below the versioned host reserve.' }
        default { $null }
    }
    return [pscustomobject]@{
        state = $state; source = $source; observed_at_utc = $Observation.observed_at_utc
        physical_total_bytes = $total; physical_available_bytes = $available
        committed_bytes = $committed; commit_limit_bytes = $limit; commit_headroom_bytes = $headroom
        commit_observation_current = $counterObservationCurrent
        commit_counter_max_age_seconds = $counterSampleMaxAgeSeconds
        commit_counter_sample_age_seconds = $counterSampleAgeSeconds
        commit_counter_sample_skew_seconds = $counterSampleSkewSeconds
        commit_counter_timestamps_utc = $counterTimestamps
        minimum_available_physical_bytes = $MinimumAvailablePhysicalBytes
        minimum_commit_headroom_bytes = $MinimumCommitHeadroomBytes
        pagefile_configuration = $Observation.pagefile_configuration; pagefile_usage = $Observation.pagefile_usage
        reason = $reason; action = if ($state -eq 'HOST_MEMORY_OK') { 'CONTINUE' } else { 'BLOCK_OR_TERMINATE' }
    }
}

function Test-R4B1C2CommitCounterFreshness {
    param(
        [object[]]$Timestamps = @(),
        [Parameter(Mandatory = $true)][DateTime]$ObservedAtUtc,
        [double]$MaximumAgeSeconds = 5,
        [double]$MaximumSkewSeconds = 1
    )

    try {
        if (@($Timestamps).Count -ne 2 -or $MaximumAgeSeconds -le 0 -or $MaximumSkewSeconds -lt 0) {
            throw 'Exactly two timestamps and positive freshness bounds are required.'
        }
        $normalized = @($Timestamps | ForEach-Object {
            if ($null -eq $_) { throw 'A required commit counter timestamp is missing.' }
            ([DateTime]$_).ToUniversalTime()
        })
        $observedAt = $ObservedAtUtc.ToUniversalTime()
        $ages = @($normalized | ForEach-Object { ($observedAt - $_).TotalSeconds })
        $maximumObservedAge = [double](($ages | Measure-Object -Maximum).Maximum)
        $skew = [Math]::Abs(($normalized[0] - $normalized[1]).TotalSeconds)
        if (@($ages | Where-Object { $_ -lt 0 -or $_ -gt $MaximumAgeSeconds }).Count -gt 0) {
            return [pscustomobject]@{
                current = $false; maximum_age_seconds = $maximumObservedAge; sample_skew_seconds = $skew
                timestamps_utc = @($normalized | ForEach-Object { $_.ToString('o') })
                reason = "Commit counter sample age must be between 0 and $MaximumAgeSeconds seconds."
            }
        }
        if ($skew -gt $MaximumSkewSeconds) {
            return [pscustomobject]@{
                current = $false; maximum_age_seconds = $maximumObservedAge; sample_skew_seconds = $skew
                timestamps_utc = @($normalized | ForEach-Object { $_.ToString('o') })
                reason = "Commit counter samples must be no more than $MaximumSkewSeconds seconds apart."
            }
        }
        return [pscustomobject]@{
            current = $true; maximum_age_seconds = $maximumObservedAge; sample_skew_seconds = $skew
            timestamps_utc = @($normalized | ForEach-Object { $_.ToString('o') }); reason = $null
        }
    } catch {
        return [pscustomobject]@{
            current = $false; maximum_age_seconds = $null; sample_skew_seconds = $null
            timestamps_utc = @(); reason = $_.Exception.Message
        }
    }
}

function Get-R4B1C2HostMemoryObservation {
    $observedAt = [DateTime]::UtcNow.ToString('o')
    $counterSampleMaxAgeSeconds = [double]5
    $counterSampleAgeSeconds = $null
    $counterSampleSkewSeconds = $null
    $counterTimestampsUtc = @()
    try {
        $os = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
        if ($null -eq $os -or $null -eq $os.FreePhysicalMemory -or $null -eq $os.TotalVisibleMemorySize) {
            throw 'Win32_OperatingSystem did not return physical memory totals.'
        }
        $counterSet = Get-Counter -Counter @('\Memory\Committed Bytes', '\Memory\Commit Limit') `
            -MaxSamples 1 -ErrorAction Stop
        $samples = @($counterSet.CounterSamples)
        $committedSample = @($samples | Where-Object { ([string]$_.Path).EndsWith('\memory\committed bytes', [StringComparison]::OrdinalIgnoreCase) })
        $limitSample = @($samples | Where-Object { ([string]$_.Path).EndsWith('\memory\commit limit', [StringComparison]::OrdinalIgnoreCase) })
        if ($committedSample.Count -ne 1 -or $limitSample.Count -ne 1) {
            throw 'Committed Bytes and Commit Limit counters were not both uniquely available.'
        }
        if (($null -ne $committedSample[0].Status -and [int]$committedSample[0].Status -ne 0) -or
            ($null -ne $limitSample[0].Status -and [int]$limitSample[0].Status -ne 0)) {
            throw 'One or more host commit counters returned a nonzero sample status.'
        }
        $committedValue = [double]$committedSample[0].CookedValue
        $limitValue = [double]$limitSample[0].CookedValue
        if ([double]::IsNaN($committedValue) -or [double]::IsInfinity($committedValue) -or
            [double]::IsNaN($limitValue) -or [double]::IsInfinity($limitValue)) {
            throw 'Commit counters were not finite byte values.'
        }
        $computerSystem = Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop
        $automaticProperty = $computerSystem.PSObject.Properties['AutomaticManagedPagefile']
        if ($null -eq $automaticProperty -or $null -eq $automaticProperty.Value) {
            throw 'Win32_ComputerSystem did not return AutomaticManagedPagefile.'
        }
        $automaticManaged = [bool]$automaticProperty.Value
        $pageSettings = @(Get-CimInstance -ClassName Win32_PageFileSetting -ErrorAction Stop | ForEach-Object {
            [pscustomobject]@{ path = [string]$_.Name; initial_size_mb = [long]$_.InitialSize; maximum_size_mb = [long]$_.MaximumSize }
        })
        $pageUsage = @(Get-CimInstance -ClassName Win32_PageFileUsage -ErrorAction Stop | ForEach-Object {
            [pscustomobject]@{ path = [string]$_.Name; allocated_mb = [long]$_.AllocatedBaseSize; current_usage_mb = [long]$_.CurrentUsage; peak_usage_mb = [long]$_.PeakUsage }
        })
        $observedAtDateTime = [DateTime]::UtcNow
        $observedAt = $observedAtDateTime.ToString('o')
        $counterFreshness = Test-R4B1C2CommitCounterFreshness `
            -Timestamps @($committedSample[0].Timestamp, $limitSample[0].Timestamp) `
            -ObservedAtUtc $observedAtDateTime -MaximumAgeSeconds $counterSampleMaxAgeSeconds -MaximumSkewSeconds 1
        $counterSampleAgeSeconds = $counterFreshness.maximum_age_seconds
        $counterSampleSkewSeconds = $counterFreshness.sample_skew_seconds
        $counterTimestampsUtc = @($counterFreshness.timestamps_utc)
        if (-not $counterFreshness.current) { throw [string]$counterFreshness.reason }
        return [pscustomobject]@{
            valid = $true; commit_observation_current = $true
            source = 'Win32_OperatingSystem, Win32_ComputerSystem, and Get-Counter Memory gauges'
            observed_at_utc = $observedAt
            physical_total_bytes = [long]$os.TotalVisibleMemorySize * 1024
            physical_available_bytes = [long]$os.FreePhysicalMemory * 1024
            committed_bytes = [long][Math]::Floor($committedValue)
            commit_limit_bytes = [long][Math]::Floor($limitValue)
            commit_counter_max_age_seconds = $counterSampleMaxAgeSeconds
            commit_counter_sample_age_seconds = $counterSampleAgeSeconds
            commit_counter_sample_skew_seconds = $counterSampleSkewSeconds
            commit_counter_timestamps_utc = $counterTimestampsUtc
            committed_counter_timestamp_utc = $counterTimestampsUtc[0]
            commit_limit_counter_timestamp_utc = $counterTimestampsUtc[1]
            pagefile_configuration = [pscustomobject]@{
                source = 'Win32_ComputerSystem.AutomaticManagedPagefile and Win32_PageFileSetting'
                units = 'initial_size_mb and maximum_size_mb use the Win32_PageFileSetting WMI MB fields'
                automatic_managed = $automaticManaged; configured_pagefiles = $pageSettings
            }
            pagefile_usage = [pscustomobject]@{
                source = 'Win32_PageFileUsage'; units = 'allocated_mb, current_usage_mb, and peak_usage_mb use the Win32_PageFileUsage WMI MB fields'
                active_pagefiles = $pageUsage
            }
            reason = $null
        }
    } catch {
        return [pscustomobject]@{
            valid = $false; commit_observation_current = $false
            source = 'Win32_OperatingSystem, Win32_ComputerSystem, and Get-Counter Memory gauges'
            observed_at_utc = $observedAt; reason = $_.Exception.Message
            physical_total_bytes = $null; physical_available_bytes = $null
            committed_bytes = $null; commit_limit_bytes = $null
            commit_counter_max_age_seconds = $counterSampleMaxAgeSeconds
            commit_counter_sample_age_seconds = $counterSampleAgeSeconds
            commit_counter_sample_skew_seconds = $counterSampleSkewSeconds
            commit_counter_timestamps_utc = $counterTimestampsUtc
            pagefile_configuration = $null; pagefile_usage = $null
        }
    }
}

function Get-R4B1C2BackingDeviceMapCanonicalJson {
    param([Parameter(Mandatory = $true)][object]$Mapping)

    if ($Mapping.contract -cne 'ov1.r4b1c2.device-mapping.v1' -or $Mapping.signature_algorithm -cne 'SHA256') {
        throw 'Device mapping contract or signature algorithm is unsupported.'
    }
    $canonicalVolumes = @($Mapping.volumes | Sort-Object {
        switch -Exact ([string]$_.role) {
            'existing_spool' { 0 }
            'output' { 1 }
            'source' { 2 }
            default { throw 'Device mapping contains an unsupported volume role.' }
        }
    } | ForEach-Object {
        $partitions = @($_.partitions | Sort-Object disk_number, partition_number | ForEach-Object {
            [ordered]@{
                disk_number = [int]$_.disk_number
                guid = if ([string]::IsNullOrWhiteSpace([string]$_.guid)) { $null } else { [string]$_.guid }
                offset_bytes = [long]$_.offset_bytes
                partition_number = [int]$_.partition_number
                size_bytes = [long]$_.size_bytes
                type = if ([string]::IsNullOrWhiteSpace([string]$_.type)) { $null } else { [string]$_.type }
                unique_id = if ([string]::IsNullOrWhiteSpace([string]$_.unique_id)) { $null } else { [string]$_.unique_id }
            }
        })
        $diskNumbers = @($_.disk_numbers | ForEach-Object { [int]$_ } | Sort-Object -Unique)
        [ordered]@{
            disk_numbers = $diskNumbers
            drive_letter = ([string]$_.drive_letter).ToUpperInvariant()
            file_system = if ([string]::IsNullOrWhiteSpace([string]$_.file_system)) { $null } else { [string]$_.file_system }
            partitions = $partitions
            path_root = [string]$_.path_root
            role = [string]$_.role
            volume_path = [string]$_.volume_path
            volume_unique_id = [string]$_.volume_unique_id
        }
    })
    $canonicalDevices = @($Mapping.devices | Sort-Object disk_number | ForEach-Object {
        $row = [ordered]@{
            bus_type = [string]$_.bus_type
            disk_number = [int]$_.disk_number
            model = if ([string]::IsNullOrWhiteSpace([string]$_.model)) { $null } else { [string]$_.model }
            path_id = if ([string]::IsNullOrWhiteSpace([string]$_.path_id)) { $null } else { [string]$_.path_id }
            pnp_device_id = [string]$_.pnp_device_id
            scsi_port = if ($null -eq $_.scsi_port) { $null } else { [int]$_.scsi_port }
            serial_number = [string]$_.serial_number
            unique_id = [string]$_.unique_id
        }
        if ($_.PSObject.Properties['serial_fingerprint']) {
            $row.serial_fingerprint = [string]$_.serial_fingerprint
        }
        if ($_.PSObject.Properties['pnp_device_id_fingerprint']) {
            $row.pnp_device_id_fingerprint = [string]$_.pnp_device_id_fingerprint
        }
        if ($_.PSObject.Properties['raid_attribution']) {
            $row.raid_attribution = [string]$_.raid_attribution
            $row.raid_identity = $_.raid_identity
        }
        $row
    })
    $canonicalDevicesInTopology = @($Mapping.all_devices | Sort-Object disk_number | ForEach-Object {
        $row = [ordered]@{
            disk_number = [int]$_.disk_number
            model = if ([string]::IsNullOrWhiteSpace([string]$_.model)) { $null } else { [string]$_.model }
            pnp_device_id = if ([string]::IsNullOrWhiteSpace([string]$_.pnp_device_id)) { $null } else { [string]$_.pnp_device_id }
            scsi_port = if ($null -eq $_.scsi_port) { $null } else { [int]$_.scsi_port }
            serial_number = if ([string]::IsNullOrWhiteSpace([string]$_.serial_number)) { $null } else { ([string]$_.serial_number).Trim() }
        }
        if ($_.PSObject.Properties['serial_fingerprint']) {
            $row.serial_fingerprint = [string]$_.serial_fingerprint
        }
        if ($_.PSObject.Properties['pnp_device_id_fingerprint']) {
            $row.pnp_device_id_fingerprint = [string]$_.pnp_device_id_fingerprint
        }
        $row
    })
    $canonical = [ordered]@{
        all_devices = $canonicalDevicesInTopology
        contract = 'ov1.r4b1c2.device-mapping.v1'
        devices = $canonicalDevices
        volumes = $canonicalVolumes
    }
    return (ConvertTo-Json -InputObject $canonical -Depth 24 -Compress)
}

function Get-R4B1C2BackingDeviceMapSignature {
    param([Parameter(Mandatory = $true)][object]$Mapping)

    $json = Get-R4B1C2BackingDeviceMapCanonicalJson -Mapping $Mapping
    $utf8 = [Text.UTF8Encoding]::new($false)
    $bytes = $utf8.GetBytes($json)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-', '').ToLowerInvariant() }
    finally { $sha.Dispose() }
}

function Get-R4B1C2StorageIdentityNormalizedValue {
    param(
        [Parameter(Mandatory = $true)][object]$Value,
        [Parameter(Mandatory = $true)][string]$Field
    )

    $normalized = ([string]$Value).Trim().ToUpperInvariant()
    if ([string]::IsNullOrWhiteSpace($normalized)) {
        throw "$Field is unavailable."
    }
    return $normalized
}

function Get-R4B1C2StorageIdentityFingerprint {
    param(
        [Parameter(Mandatory = $true)][object]$Value,
        [Parameter(Mandatory = $true)][string]$Field
    )

    $normalized = Get-R4B1C2StorageIdentityNormalizedValue -Value $Value -Field $Field
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes($normalized)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-', '').ToLowerInvariant() }
    finally { $sha.Dispose() }
}

function Get-R4B1C2RaidDiskIdentityObservation {
    param(
        [Parameter(Mandatory = $true)][object]$Disk,
        [Parameter(Mandatory = $true)][object]$Win32Disk,
        [Parameter(Mandatory = $true)][object]$Volume
    )

    $diskNumber = 0
    if (-not [int]::TryParse([string]$Disk.Number, [ref]$diskNumber) -or $diskNumber -lt 0) {
        throw 'Get-Disk returned an invalid disk number.'
    }
    $win32Number = 0
    if (-not [int]::TryParse([string]$Win32Disk.Index, [ref]$win32Number) -or $win32Number -ne $diskNumber) {
        throw 'Get-Disk and Win32_DiskDrive disk numbers conflict.'
    }
    if ((Get-R4B1C2StorageIdentityNormalizedValue -Value $Disk.BusType -Field 'Get-Disk BusType') -cne 'RAID') {
        throw 'Conditional RAID attribution was requested for a non-RAID disk.'
    }

    $diskUniqueId = Get-R4B1C2StorageIdentityNormalizedValue -Value $Disk.UniqueId -Field 'Get-Disk UniqueId'
    $diskSerial = Get-R4B1C2StorageIdentityNormalizedValue -Value $Disk.SerialNumber -Field 'Get-Disk SerialNumber'
    $winSerial = Get-R4B1C2StorageIdentityNormalizedValue -Value $Win32Disk.SerialNumber -Field 'Win32_DiskDrive SerialNumber'
    $diskModel = Get-R4B1C2StorageIdentityNormalizedValue -Value $Disk.FriendlyName -Field 'Get-Disk FriendlyName'
    $winModel = Get-R4B1C2StorageIdentityNormalizedValue -Value $Win32Disk.Model -Field 'Win32_DiskDrive Model'
    $winPnpId = Get-R4B1C2StorageIdentityNormalizedValue -Value $Win32Disk.PNPDeviceID -Field 'Win32_DiskDrive PNPDeviceID'
    $deviceId = Get-R4B1C2StorageIdentityNormalizedValue -Value $Win32Disk.DeviceID -Field 'Win32_DiskDrive DeviceID'
    $diskPath = Get-R4B1C2StorageIdentityNormalizedValue -Value $Disk.Path -Field 'Get-Disk Path'
    $diskLocation = Get-R4B1C2StorageIdentityNormalizedValue -Value $Disk.Location -Field 'Get-Disk Location'
    if ($diskSerial -cne $winSerial -or $diskModel -cne $winModel -or
        $deviceId -cne "\\.\PHYSICALDRIVE$diskNumber") {
        throw 'Get-Disk and Win32_DiskDrive identity fields conflict.'
    }

    $diskOperational = @($Disk.OperationalStatus | ForEach-Object {
        Get-R4B1C2StorageIdentityNormalizedValue -Value $_ -Field 'Get-Disk OperationalStatus'
    })
    if ((Get-R4B1C2StorageIdentityNormalizedValue -Value $Disk.HealthStatus -Field 'Get-Disk HealthStatus') -cne 'HEALTHY' -or
        $diskOperational.Count -ne 1 -or $diskOperational[0] -cne 'ONLINE') {
        throw 'Get-Disk health or operational status is not Healthy/Online.'
    }

    $volumeHealth = Get-R4B1C2StorageIdentityNormalizedValue -Value $Volume.HealthStatus -Field 'Get-Volume HealthStatus'
    $volumeOperational = @($Volume.OperationalStatus | ForEach-Object {
        Get-R4B1C2StorageIdentityNormalizedValue -Value $_ -Field 'Get-Volume OperationalStatus'
    })
    if ($volumeHealth -cne 'HEALTHY' -or $volumeOperational.Count -ne 1 -or $volumeOperational[0] -cne 'OK') {
        throw 'Get-Volume health or operational status is not Healthy/OK.'
    }

    $msftDisks = @(Get-CimInstance -Namespace 'root/Microsoft/Windows/Storage' -ClassName 'MSFT_Disk' -ErrorAction Stop)
    $matchingMsftDisks = @($msftDisks | Where-Object {
        $number = 0
        [int]::TryParse([string]$_.Number, [ref]$number) -and $number -eq $diskNumber
    })
    if ($matchingMsftDisks.Count -ne 1) { throw 'MSFT_Disk did not resolve exactly one matching disk.' }
    $msftDisk = $matchingMsftDisks[0]
    $msftDiskUniqueId = Get-R4B1C2StorageIdentityNormalizedValue -Value $msftDisk.UniqueId -Field 'MSFT_Disk UniqueId'
    if ($msftDiskUniqueId -cne $diskUniqueId) { throw 'Get-Disk and MSFT_Disk UniqueId values conflict.' }

    $physicalDisks = @(Get-PhysicalDisk -ErrorAction Stop)
    $matchingPhysicalDisks = @($physicalDisks | Where-Object {
        $number = 0
        [int]::TryParse([string]$_.DeviceId, [ref]$number) -and $number -eq $diskNumber
    })
    if ($matchingPhysicalDisks.Count -ne 1) { throw 'MSFT_PhysicalDisk did not resolve exactly one matching disk.' }
    $physicalDisk = $matchingPhysicalDisks[0]
    $physicalUniqueId = Get-R4B1C2StorageIdentityNormalizedValue -Value $physicalDisk.UniqueId -Field 'MSFT_PhysicalDisk UniqueId'
    $physicalSerial = Get-R4B1C2StorageIdentityNormalizedValue -Value $physicalDisk.SerialNumber -Field 'MSFT_PhysicalDisk SerialNumber'
    $physicalModel = Get-R4B1C2StorageIdentityNormalizedValue -Value $physicalDisk.FriendlyName -Field 'MSFT_PhysicalDisk FriendlyName'
    $physicalBusType = Get-R4B1C2StorageIdentityNormalizedValue -Value $physicalDisk.BusType -Field 'MSFT_PhysicalDisk BusType'
    $physicalHealth = Get-R4B1C2StorageIdentityNormalizedValue -Value $physicalDisk.HealthStatus -Field 'MSFT_PhysicalDisk HealthStatus'
    $physicalOperational = @($physicalDisk.OperationalStatus | ForEach-Object {
        Get-R4B1C2StorageIdentityNormalizedValue -Value $_ -Field 'MSFT_PhysicalDisk OperationalStatus'
    })
    if ($physicalUniqueId -cne $diskUniqueId -or $physicalSerial -cne $winSerial -or
        $physicalModel -cne $diskModel -or $physicalBusType -cne 'RAID' -or
        $physicalHealth -cne 'HEALTHY' -or $physicalOperational.Count -ne 1 -or
        $physicalOperational[0] -cne 'OK') {
        throw 'Get-Disk and MSFT_PhysicalDisk identity or health observations conflict.'
    }

    $scsiValues = [ordered]@{}
    foreach ($field in @(
        [pscustomobject]@{ property = 'SCSIPort'; key = 'scsi_port' },
        [pscustomobject]@{ property = 'SCSIBus'; key = 'scsi_bus' },
        [pscustomobject]@{ property = 'SCSITargetId'; key = 'scsi_target' },
        [pscustomobject]@{ property = 'SCSILogicalUnit'; key = 'scsi_lun' }
    )) {
        $value = 0
        if (-not [int]::TryParse([string]$Win32Disk.($field.property), [ref]$value) -or $value -lt 0) {
            throw "Win32_DiskDrive $($field.property) is unavailable or invalid."
        }
        $scsiValues[$field.key] = $value
    }
    if ((Get-R4B1C2StorageIdentityNormalizedValue -Value $Win32Disk.Status -Field 'Win32_DiskDrive Status') -cne 'OK') {
        throw 'Win32_DiskDrive status is not OK.'
    }

    $diskPnpRows = @(Get-PnpDevice -InstanceId ([string]$Win32Disk.PNPDeviceID) -ErrorAction Stop)
    if ($diskPnpRows.Count -ne 1) { throw 'PnP disk identity did not resolve exactly one present device.' }
    $diskPnp = $diskPnpRows[0]
    $diskPnpId = Get-R4B1C2StorageIdentityNormalizedValue -Value $diskPnp.InstanceId -Field 'PnP disk InstanceId'
    if ($diskPnpId -cne $winPnpId -or
        (Get-R4B1C2StorageIdentityNormalizedValue -Value $diskPnp.Class -Field 'PnP disk Class') -cne 'DISKDRIVE' -or
        (Get-R4B1C2StorageIdentityNormalizedValue -Value $diskPnp.Status -Field 'PnP disk Status') -cne 'OK') {
        throw 'Win32_DiskDrive and PnP disk identity/status conflict.'
    }
    $diskPresentProperty = $diskPnp.PSObject.Properties['Present']
    if ($null -ne $diskPresentProperty -and $diskPresentProperty.Value -ne $true) {
        throw 'PnP disk is not present.'
    }
    $diskPresent = if ($null -ne $diskPresentProperty) { [bool]$diskPresentProperty.Value } else { $null }

    $parentProperties = @(Get-PnpDeviceProperty -InstanceId ([string]$diskPnp.InstanceId) `
        -KeyName 'DEVPKEY_Device_Parent' -ErrorAction Stop)
    if ($parentProperties.Count -ne 1) { throw 'PnP disk does not have exactly one parent identity.' }
    $parentId = Get-R4B1C2StorageIdentityNormalizedValue -Value $parentProperties[0].Data -Field 'PnP parent InstanceId'
    $parentRows = @(Get-PnpDevice -InstanceId $parentId -ErrorAction Stop)
    if ($parentRows.Count -ne 1) { throw 'PnP parent did not resolve exactly one controller.' }
    $controller = $parentRows[0]
    $controllerId = Get-R4B1C2StorageIdentityNormalizedValue -Value $controller.InstanceId -Field 'PnP controller InstanceId'
    if ($controllerId -cne $parentId -or
        (Get-R4B1C2StorageIdentityNormalizedValue -Value $controller.Class -Field 'PnP controller Class') -cne 'SCSIADAPTER' -or
        (Get-R4B1C2StorageIdentityNormalizedValue -Value $controller.Status -Field 'PnP controller Status') -cne 'OK') {
        throw 'PnP controller parent identity, class, or status is invalid.'
    }
    $controllerPresentProperty = $controller.PSObject.Properties['Present']
    if ($null -ne $controllerPresentProperty -and $controllerPresentProperty.Value -ne $true) {
        throw 'PnP controller parent is not present.'
    }
    $controllerPresent = if ($null -ne $controllerPresentProperty) { [bool]$controllerPresentProperty.Value } else { $null }

    $diskUniqueIdFingerprint = Get-R4B1C2StorageIdentityFingerprint -Value $diskUniqueId -Field 'Get-Disk UniqueId'
    $diskSerialFingerprint = Get-R4B1C2StorageIdentityFingerprint -Value $diskSerial -Field 'Get-Disk SerialNumber'
    $diskPathFingerprint = Get-R4B1C2StorageIdentityFingerprint -Value $diskPath -Field 'Get-Disk Path'
    $diskLocationFingerprint = Get-R4B1C2StorageIdentityFingerprint -Value $diskLocation -Field 'Get-Disk Location'
    $msftDiskUniqueIdFingerprint = Get-R4B1C2StorageIdentityFingerprint -Value $msftDiskUniqueId -Field 'MSFT_Disk UniqueId'
    $physicalUniqueIdFingerprint = Get-R4B1C2StorageIdentityFingerprint -Value $physicalUniqueId -Field 'MSFT_PhysicalDisk UniqueId'
    $physicalSerialFingerprint = Get-R4B1C2StorageIdentityFingerprint -Value $physicalSerial -Field 'MSFT_PhysicalDisk SerialNumber'
    $winSerialFingerprint = Get-R4B1C2StorageIdentityFingerprint -Value $winSerial -Field 'Win32_DiskDrive SerialNumber'
    $winPnpIdFingerprint = Get-R4B1C2StorageIdentityFingerprint -Value $winPnpId -Field 'Win32_DiskDrive PNPDeviceID'
    $diskPnpFingerprint = Get-R4B1C2StorageIdentityFingerprint -Value $diskPnpId -Field 'PnP disk InstanceId'
    $controllerFingerprint = Get-R4B1C2StorageIdentityFingerprint -Value $controllerId -Field 'PnP controller InstanceId'

    return [ordered]@{
        classification = 'RAID_SINGLE_OS_DISK_ATTRIBUTABLE'
        get_disk = [ordered]@{
            disk_number = $diskNumber; unique_id_sha256 = $diskUniqueIdFingerprint
            serial_sha256 = $diskSerialFingerprint
            bus_type = 'RAID'; model = $diskModel; path_sha256 = $diskPathFingerprint
            location_sha256 = $diskLocationFingerprint
            health_status = 'HEALTHY'; operational_status = @('ONLINE')
        }
        msft_disk = [ordered]@{
            number = $diskNumber; unique_id_sha256 = $msftDiskUniqueIdFingerprint
        }
        msft_physical_disk = [ordered]@{
            device_id = [string]$diskNumber
            unique_id_sha256 = $physicalUniqueIdFingerprint
            serial_sha256 = $physicalSerialFingerprint
            model = $physicalModel; bus_type = 'RAID'; health_status = 'HEALTHY'; operational_status = @('OK')
        }
        win32_disk_drive = [ordered]@{
            index = $win32Number; device_id = $deviceId; model = $winModel
            serial_sha256 = $winSerialFingerprint
            pnp_device_id_sha256 = $winPnpIdFingerprint
            scsi_port = $scsiValues.scsi_port; scsi_bus = $scsiValues.scsi_bus
            scsi_target = $scsiValues.scsi_target; scsi_lun = $scsiValues.scsi_lun; status = 'OK'
        }
        pnp_disk = [ordered]@{
            instance_id_sha256 = $diskPnpFingerprint
            class = 'DISKDRIVE'; status = 'OK'; present = $diskPresent
        }
        controller_parent = [ordered]@{
            instance_id_sha256 = $controllerFingerprint
            class = 'SCSIADAPTER'; status = 'OK'; present = $controllerPresent
        }
    }
}

function Get-R4B1C2DeviceSerialFingerprint {
    param([Parameter(Mandatory = $true)][object]$Device)

    $fingerprintProperty = $Device.PSObject.Properties['serial_fingerprint']
    if ($null -ne $fingerprintProperty -and -not [string]::IsNullOrWhiteSpace([string]$fingerprintProperty.Value)) {
        $fingerprint = ([string]$fingerprintProperty.Value).Trim().ToLowerInvariant()
        if ($fingerprint -match '^[0-9a-f]{64}$') { return $fingerprint }
        return $null
    }
    $serialProperty = $Device.PSObject.Properties['serial_number']
    if ($null -eq $serialProperty -or [string]::IsNullOrWhiteSpace([string]$serialProperty.Value)) { return $null }
    return (Get-R4B1C2StorageIdentityFingerprint -Value $serialProperty.Value -Field 'observed device serial identity')
}

function Get-R4B1C2BackingDeviceMap {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$Paths)

    try {
        $volumeRows = [Collections.Generic.List[object]]::new()
        $targetDevices = [Collections.Generic.List[object]]::new()
        $allDiskRows = @(Get-CimInstance -ClassName Win32_DiskDrive -ErrorAction Stop)
        $allDevices = @($allDiskRows | ForEach-Object {
            [pscustomobject]@{
                disk_number = [int]$_.Index
                model = [string]$_.Model
                pnp_device_id = [string]$_.PNPDeviceID
                scsi_port = if ($null -ne $_.SCSIPort) { [int]$_.SCSIPort } else { $null }
                serial_number = ([string]$_.SerialNumber).Trim()
            }
        })
        if ($allDiskRows.Count -eq 0) { throw 'Win32_DiskDrive returned no disk identities.' }

        foreach ($entry in $Paths.GetEnumerator()) {
            $path = [IO.Path]::GetFullPath([string]$entry.Value)
            $root = [IO.Path]::GetPathRoot($path)
            if ([string]::IsNullOrWhiteSpace($root) -or $root -notmatch '^[A-Za-z]:\\$') {
                return [pscustomobject]@{ state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = 'Get-Volume/Get-Partition/Get-Disk/Win32_DiskDrive'; reason = "Path is not on a resolvable local drive volume: $path"; mapping = $null }
            }
            if (-not (Test-Path -LiteralPath $root -PathType Container)) {
                return [pscustomobject]@{ state = 'BACKING_VOLUME_UNAVAILABLE'; source = 'Test-Path/Get-Volume'; reason = "Required volume is unavailable: $root"; mapping = $null }
            }
            $letter = $root.Substring(0, 1).ToUpperInvariant()
            $volumes = @(Get-Volume -DriveLetter $letter -ErrorAction Stop)
            if ($volumes.Count -eq 0) {
                return [pscustomobject]@{ state = 'BACKING_VOLUME_UNAVAILABLE'; source = 'Get-Volume'; reason = "Drive $letter`: has no available volume identity."; mapping = $null }
            }
            if ($volumes.Count -gt 1 -or [string]::IsNullOrWhiteSpace([string]$volumes[0].UniqueId)) {
                return [pscustomobject]@{ state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = 'Get-Volume'; reason = "Drive $letter`: did not resolve to exactly one stable volume identity."; mapping = $null }
            }
            $volume = $volumes[0]
            $partitions = @(Get-Partition -DriveLetter $letter -ErrorAction Stop)
            $diskNumbers = @($partitions | ForEach-Object { [int]$_.DiskNumber } | Sort-Object -Unique)
            if ($diskNumbers.Count -eq 0) {
                return [pscustomobject]@{ state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = 'Get-Partition'; reason = "Drive $letter`: has no resolvable disk partition."; mapping = $null }
            }
            foreach ($diskNumber in $diskNumbers) {
                $diskRowsFromStorage = @(Get-Disk -Number $diskNumber -ErrorAction Stop)
                if ($diskRowsFromStorage.Count -ne 1) {
                    return [pscustomobject]@{ state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = 'Get-Disk'; reason = "Disk $diskNumber`: did not resolve to exactly one storage identity."; mapping = $null }
                }
                $disk = $diskRowsFromStorage[0]
                $diskRows = @($allDiskRows | Where-Object { [int]$_.Index -eq $diskNumber })
                if ($diskRows.Count -ne 1 -or [string]::IsNullOrWhiteSpace([string]$disk.UniqueId) -or
                    [string]::IsNullOrWhiteSpace([string]$diskRows[0].PNPDeviceID) -or
                    [string]::IsNullOrWhiteSpace([string]$diskRows[0].SerialNumber)) {
                    return [pscustomobject]@{ state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = 'Get-Disk/Win32_DiskDrive'; reason = "Disk $diskNumber`: has no unique physical identity."; mapping = $null }
                }
                $busType = [string]$disk.BusType
                if ($busType -notin @('USB', 'SATA', 'NVMe', 'SAS', 'ATA', 'SD', 'MMC', 'RAID')) {
                    return [pscustomobject]@{ state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = 'Get-Disk.BusType'; reason = "Disk $diskNumber`: uses an unsupported or indirect backing-device topology ($($disk.BusType))."; mapping = $null }
                }
                $winDisk = $diskRows[0]
                $raidIdentity = $null
                if ($busType -ieq 'RAID') {
                    if ($partitions.Count -ne 1 -or $diskNumbers.Count -ne 1) {
                        return [pscustomobject]@{ state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = 'Get-Partition'; reason = "RAID-backed path $letter`: did not resolve to exactly one partition and disk."; mapping = $null }
                    }
                    $partition = $partitions[0]
                    if ([string]::IsNullOrWhiteSpace([string]$volume.Path) -or
                        [string]::IsNullOrWhiteSpace([string]$volume.FileSystem) -or
                        [string]::IsNullOrWhiteSpace([string]$partition.Guid) -or
                        [string]::IsNullOrWhiteSpace([string]$partition.UniqueId) -or
                        [int]$partition.PartitionNumber -lt 1 -or [long]$partition.Size -le 0) {
                        return [pscustomobject]@{ state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = 'Get-Volume/Get-Partition'; reason = "RAID-backed path $letter`: lacks a stable volume or partition identity."; mapping = $null }
                    }
                    try {
                        $raidIdentity = Get-R4B1C2RaidDiskIdentityObservation -Disk $disk -Win32Disk $winDisk -Volume $volume
                    } catch {
                        return [pscustomobject]@{ state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = 'Get-Disk/MSFT_Disk/MSFT_PhysicalDisk/Win32_DiskDrive/PnP'; reason = $_.Exception.Message; mapping = $null }
                    }
                    for ($deviceIndex = 0; $deviceIndex -lt $allDevices.Count; $deviceIndex++) {
                        if ([int]$allDevices[$deviceIndex].disk_number -eq $diskNumber) {
                            $allDevices[$deviceIndex] = [pscustomobject][ordered]@{
                                disk_number = $diskNumber; model = $raidIdentity.win32_disk_drive.model
                                pnp_device_id = $null; pnp_device_id_fingerprint = $raidIdentity.win32_disk_drive.pnp_device_id_sha256
                                scsi_port = [int]$raidIdentity.win32_disk_drive.scsi_port
                                serial_number = $null; serial_fingerprint = $raidIdentity.win32_disk_drive.serial_sha256
                            }
                        }
                    }
                }
                $deviceRecord = [ordered]@{
                    disk_number = [int]$disk.Number
                    unique_id = if ($null -ne $raidIdentity) { [string]$raidIdentity.get_disk.unique_id_sha256 } else { [string]$disk.UniqueId }
                    serial_number = if ($null -ne $raidIdentity) { $null } else { ([string]$winDisk.SerialNumber).Trim() }
                    pnp_device_id = if ($null -ne $raidIdentity) { $null } else { [string]$winDisk.PNPDeviceID }
                    bus_type = if ($null -ne $raidIdentity) { 'RAID' } else { $busType }
                    scsi_port = if ($null -ne $winDisk.SCSIPort) { [int]$winDisk.SCSIPort } else { $null }
                    health_status = if ($null -ne $raidIdentity) { 'Healthy' } else { [string]$disk.HealthStatus }
                    operational_status = if ($null -ne $raidIdentity) { @('Online') } else { @($disk.OperationalStatus | ForEach-Object { [string]$_ }) }
                    model = if ($null -ne $raidIdentity) { [string]$raidIdentity.get_disk.model } else { [string]$disk.FriendlyName }
                    path_id = if ($null -ne $raidIdentity) { $null } else { [string]$disk.Path }
                }
                if ($null -ne $raidIdentity) {
                    $deviceRecord.serial_fingerprint = [string]$raidIdentity.win32_disk_drive.serial_sha256
                    $deviceRecord.pnp_device_id_fingerprint = [string]$raidIdentity.win32_disk_drive.pnp_device_id_sha256
                    $deviceRecord.raid_attribution = [string]$raidIdentity.classification
                    $deviceRecord.raid_identity = $raidIdentity
                }
                $targetDevices.Add([pscustomobject]$deviceRecord)
            }
            $partitionIdentity = @($partitions | ForEach-Object {
                [pscustomobject]@{
                    disk_number = [int]$_.DiskNumber
                    partition_number = [int]$_.PartitionNumber
                    guid = if ([string]::IsNullOrWhiteSpace([string]$_.Guid)) { $null } elseif ($null -ne $raidIdentity) { (Get-R4B1C2StorageIdentityNormalizedValue -Value $_.Guid -Field 'Get-Partition Guid') } else { [string]$_.Guid }
                    unique_id = if ([string]::IsNullOrWhiteSpace([string]$_.UniqueId)) { $null } elseif ($null -ne $raidIdentity) { (Get-R4B1C2StorageIdentityNormalizedValue -Value $_.UniqueId -Field 'Get-Partition UniqueId') } else { [string]$_.UniqueId }
                    offset_bytes = [long]$_.Offset
                    size_bytes = [long]$_.Size
                    type = if ([string]::IsNullOrWhiteSpace([string]$_.Type)) { $null } elseif ($null -ne $raidIdentity) { (Get-R4B1C2StorageIdentityNormalizedValue -Value $_.Type -Field 'Get-Partition Type') } else { [string]$_.Type }
                }
            })
            $mappedPathRoot = if ($null -ne $raidIdentity) { $root.ToUpperInvariant() } else { $root }
            $mappedVolumeId = if ($null -ne $raidIdentity) { (Get-R4B1C2StorageIdentityNormalizedValue -Value $volume.UniqueId -Field 'Get-Volume UniqueId') } else { [string]$volume.UniqueId }
            $mappedVolumePath = if ($null -ne $raidIdentity) { (Get-R4B1C2StorageIdentityNormalizedValue -Value $volume.Path -Field 'Get-Volume Path') } else { [string]$volume.Path }
            $mappedFileSystem = if ($null -ne $raidIdentity) { (Get-R4B1C2StorageIdentityNormalizedValue -Value $volume.FileSystem -Field 'Get-Volume FileSystem') } else { [string]$volume.FileSystem }
            $volumeRows.Add([pscustomobject]@{
                role = [string]$entry.Key; path_root = $mappedPathRoot; drive_letter = $letter
                volume_unique_id = $mappedVolumeId; volume_path = $mappedVolumePath
                file_system = $mappedFileSystem
                health_status = if ($null -ne $raidIdentity) { 'Healthy' } else { [string]$volume.HealthStatus }
                operational_status = if ($null -ne $raidIdentity) { @('OK') } else { @($volume.OperationalStatus | ForEach-Object { [string]$_ }) }
                disk_numbers = @($diskNumbers); partitions = $partitionIdentity
            })
        }
        $devices = @($targetDevices | Sort-Object disk_number, unique_id -Unique)
        $mapping = [pscustomobject]@{
            contract = 'ov1.r4b1c2.device-mapping.v1'; signature_algorithm = 'SHA256'
            volumes = @($volumeRows); devices = $devices; all_devices = $allDevices
            observed_at_utc = [DateTime]::UtcNow.ToString('o')
        }
        $mapping | Add-Member -NotePropertyName signature -NotePropertyValue (Get-R4B1C2BackingDeviceMapSignature -Mapping $mapping)
        return [pscustomobject]@{ state = 'BACKING_DEVICE_OK'; source = 'Get-Volume/Get-Partition/Get-Disk/Win32_DiskDrive'; reason = $null; mapping = $mapping }
    } catch {
        return [pscustomobject]@{ state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = 'Get-Volume/Get-Partition/Get-Disk/Win32_DiskDrive'; reason = $_.Exception.Message; mapping = $null }
    }
}

function New-R4B1C2BackingDeviceBaseline {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$Paths)

    $mappingObservation = Get-R4B1C2BackingDeviceMap -Paths $Paths
    if ($mappingObservation.state -ne 'BACKING_DEVICE_OK') {
        return [pscustomobject]@{
            state = [string]$mappingObservation.state; source = [string]$mappingObservation.source
            reason = [string]$mappingObservation.reason; baseline_at_utc = [DateTime]::UtcNow.ToString('o')
            cursor_record_id = $null; mapping = $mappingObservation.mapping
        }
    }
    try {
        $latest = Get-WinEvent -LogName System -MaxEvents 1 -ErrorAction Stop
        $oldest = Get-WinEvent -LogName System -Oldest -MaxEvents 1 -ErrorAction Stop
        $latestId = if ($null -ne $latest) { [long]$latest.RecordId } else { [long]0 }
        $oldestId = if ($null -ne $oldest) { [long]$oldest.RecordId } else { [long]0 }
        return [pscustomobject]@{
            state = 'BACKING_DEVICE_OK'; source = 'Windows System event log RecordId boundary'
            baseline_at_utc = [DateTime]::UtcNow.ToString('o')
            latest_event_time_utc = if ($null -ne $latest) { $latest.TimeCreated.ToUniversalTime().ToString('o') } else { $null }
            baseline_cursor_record_id = $latestId; cursor_record_id = $latestId
            oldest_record_id = $oldestId; channel = 'System'
            query_limit = 256; mapping = $mappingObservation.mapping; reason = $null
        }
    } catch {
        return [pscustomobject]@{
            state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = 'Windows System event log RecordId boundary'
            reason = $_.Exception.Message; baseline_at_utc = [DateTime]::UtcNow.ToString('o')
            cursor_record_id = $null; mapping = $mappingObservation.mapping
        }
    }
}

function ConvertTo-R4B1C2SystemEventObservation {
    param([Parameter(Mandatory = $true)][object]$Event)

    $providerProperty = $Event.PSObject.Properties['ProviderName']
    $idProperty = $Event.PSObject.Properties['Id']
    $recordIdProperty = $Event.PSObject.Properties['RecordId']
    $timeProperty = $Event.PSObject.Properties['TimeCreated']
    $eventId = 0
    $recordId = [long]0
    if ($null -eq $providerProperty -or [string]::IsNullOrWhiteSpace([string]$providerProperty.Value) -or
        $null -eq $idProperty -or -not [int]::TryParse([string]$idProperty.Value, [ref]$eventId) -or $eventId -le 0 -or
        $null -eq $recordIdProperty -or -not [long]::TryParse([string]$recordIdProperty.Value, [ref]$recordId) -or $recordId -le 0 -or
        $null -eq $timeProperty -or $timeProperty.Value -isnot [DateTime]) {
        throw 'System event query returned a malformed event identity or timestamp.'
    }
    $document = [xml]$Event.ToXml()
    $eventDataNode = $document.SelectSingleNode("//*[local-name()='EventData']")
    $namedData = @{}
    $values = [Collections.Generic.List[string]]::new()
    if ($null -ne $eventDataNode) {
        foreach ($node in $eventDataNode.SelectNodes("*[local-name()='Data']")) {
            $value = [string]$node.InnerText
            $values.Add($value)
            $name = if ($node.Attributes['Name']) { [string]$node.Attributes['Name'].Value } else { '' }
            if ($name) { $namedData[$name] = $value }
        }
    }
    return [pscustomobject]@{
        provider = [string]$providerProperty.Value; id = $eventId; record_id = $recordId
        timestamp_utc = $timeProperty.Value.ToUniversalTime().ToString('o')
        data = $namedData; values = @($values)
    }
}

function Test-R4B1C2NoMatchingSystemEventError {
    param([Parameter(Mandatory = $true)][System.Management.Automation.ErrorRecord]$ErrorRecord)

    return (
        $ErrorRecord.FullyQualifiedErrorId -ceq
            'NoMatchingEventsFound,Microsoft.PowerShell.Commands.GetWinEventCommand' -and
        $ErrorRecord.CategoryInfo.Category -eq [System.Management.Automation.ErrorCategory]::ObjectNotFound
    )
}

function Get-R4B1C2BackingDeviceStabilityPolicy {
    return [pscustomobject][ordered]@{
        policy_id = 'BACKING_DEVICE_RUNTIME_MONITORING_SUFFICIENT'
        version = 1
        historical_event_rule = 'IGNORE_RECORD_IDS_AT_OR_BEFORE_SUCCESSFULLY_ESTABLISHED_RUN_BASELINE'
        stability_window_seconds = 0
        time_wait_required = $false
        eligibility_requirements = @(
            'required_volumes_resolve',
            'backing_device_identity_is_stable',
            'current_volume_and_device_health_observations_succeed',
            'event_log_baseline_is_established',
            'no_relevant_event_exists_after_prelaunch_baseline',
            'whole_host_memory_and_commit_guards_pass',
            'runtime_event_monitoring_is_qualified',
            'runtime_progress_and_watchdog_termination_are_qualified'
        )
        fail_closed_conditions = @(
            'new_relevant_device_event',
            'event_log_gap_or_saturation',
            'unknown_device_attribution',
            'mapping_change',
            'unavailable_volume_or_device',
            'unknown_or_stale_host_observation'
        )
    }
}

function Add-R4B1C2RuntimeEligibilityBindings {
    param(
        [Parameter(Mandatory = $true)][System.Collections.IDictionary]$RuntimeObservations,
        [Parameter(Mandatory = $true)][object]$Package,
        [Parameter(Mandatory = $true)][string]$PackageSha256,
        [Parameter(Mandatory = $true)][string]$CodeParentHead,
        [Parameter(Mandatory = $true)][string]$DeliveryHead,
        [Parameter(Mandatory = $true)][string]$LaunchHead,
        [Parameter(Mandatory = $true)][object]$Baseline,
        [Parameter(Mandatory = $true)][object]$DeviceObservation,
        [Parameter(Mandatory = $true)][object]$HostMemoryDecision,
        [Parameter(Mandatory = $true)][object]$HostGuardDecision
    )

    $baselineMapping = $Baseline.mapping
    $currentMapping = $DeviceObservation.current_mapping
    $baselineSignature = if ($null -ne $baselineMapping) { $baselineMapping.signature } else { $null }
    $currentSignature = if ($null -ne $currentMapping) { $currentMapping.signature } else { $null }
    $relevantEvents = $null
    $relevantEventsProperty = $DeviceObservation.PSObject.Properties['relevant_events']
    if ($DeviceObservation.event_query_succeeded -eq $true -and
        $null -ne $relevantEventsProperty -and
        $relevantEventsProperty.Value -is [System.Array]) {
        $eventList = [Collections.Generic.List[object]]::new()
        foreach ($event in $relevantEventsProperty.Value) { $eventList.Add($event) }
        $relevantEvents = [object[]]$eventList.ToArray()
    }
    $runtimeObservedAt = [DateTimeOffset]::MinValue
    $memoryObservedAt = [DateTimeOffset]::MinValue
    $runtimeTimeValid = [DateTimeOffset]::TryParse(
        [string]$RuntimeObservations['observed_at_utc'],
        [Globalization.CultureInfo]::InvariantCulture,
        [Globalization.DateTimeStyles]::RoundtripKind,
        [ref]$runtimeObservedAt
    )
    $memoryTimeValid = [DateTimeOffset]::TryParse(
        [string]$HostMemoryDecision.observed_at_utc,
        [Globalization.CultureInfo]::InvariantCulture,
        [Globalization.DateTimeStyles]::RoundtripKind,
        [ref]$memoryObservedAt
    )
    if ($runtimeTimeValid -and $memoryTimeValid -and $memoryObservedAt -gt $runtimeObservedAt) {
        $RuntimeObservations['observed_at_utc'] = $memoryObservedAt.UtcDateTime.ToString('o')
    }
    $memoryObservation = [ordered]@{
        valid = ($HostMemoryDecision.state -ne 'HOST_MEMORY_OBSERVATION_UNAVAILABLE')
        commit_observation_current = ($HostMemoryDecision.commit_observation_current -eq $true)
        physical_total_bytes = $HostMemoryDecision.physical_total_bytes
        physical_available_bytes = $HostMemoryDecision.physical_available_bytes
        committed_bytes = $HostMemoryDecision.committed_bytes
        commit_limit_bytes = $HostMemoryDecision.commit_limit_bytes
        commit_headroom_bytes = $HostMemoryDecision.commit_headroom_bytes
        observed_at_utc = $HostMemoryDecision.observed_at_utc
        source = $HostMemoryDecision.source
    }
    $RuntimeObservations['package_id'] = [string]$Package.package_id
    $RuntimeObservations['package_sha256'] = $PackageSha256.ToLowerInvariant()
    $RuntimeObservations['code_parent_head'] = $CodeParentHead
    $RuntimeObservations['delivery_head'] = $DeliveryHead
    $RuntimeObservations['launch_head'] = $LaunchHead
    $RuntimeObservations['eligibility_policy'] = [ordered]@{
        policy_id = 'SUCCESSOR_MEASUREMENT_ELIGIBILITY'; version = 1
    }
    $RuntimeObservations['storage_policy'] = [ordered]@{
        policy_id = 'BACKING_DEVICE_RUNTIME_MONITORING_SUFFICIENT'
        version = 1
        historical_event_rule = 'IGNORE_RECORD_IDS_AT_OR_BEFORE_SUCCESSFULLY_ESTABLISHED_RUN_BASELINE'
        stability_window_seconds = 0
        time_wait_required = $false
    }
    $RuntimeObservations['process_accounting_policy_state'] = [ordered]@{
        policy_id = 'PROCESS_CONTAINMENT_AND_COMPLETE_ACCOUNTING'
        version = 1
        numeric_member_limit_required = $false
        required_invariants = @(
            'job_containment', 'retained_process_identities_and_exit_metrics',
            'cumulative_job_accounting_reconciles', 'zero_active_members_at_finalization',
            'process_tree_rss_enforced', 'controlled_job_termination'
        )
        state = 'NOT_STARTED'
        child_started = $false
    }
    $RuntimeObservations['device_mapping_contract'] = 'ov1.r4b1c2.device-mapping.v1'
    $RuntimeObservations['device_mapping_signature_algorithm'] = 'SHA256'
    $RuntimeObservations['baseline_device_mapping_signature'] = $baselineSignature
    $RuntimeObservations['current_device_mapping_signature'] = $currentSignature
    $RuntimeObservations['baseline_device_mapping'] = $baselineMapping
    $RuntimeObservations['current_device_mapping'] = $currentMapping
    $RuntimeObservations['device_event_query_succeeded'] = (
        $DeviceObservation.event_query_succeeded -eq $true
    )
    $RuntimeObservations['relevant_new_events'] = $relevantEvents
    $RuntimeObservations['host_memory_observation'] = $memoryObservation
    $RuntimeObservations['host_memory_thresholds'] = [ordered]@{
        minimum_free_ram_bytes = [long]$Package.minimum_free_ram_bytes
        minimum_commit_headroom_bytes = [long]$Package.minimum_commit_headroom_bytes
    }
    $RuntimeObservations['host_memory_guard_state'] = [string]$HostMemoryDecision.state
    $RuntimeObservations['host_guard_state'] = [string]$HostGuardDecision.state
    return $RuntimeObservations
}

function Test-R4B1C2BackingDeviceEvents {
    param(
        [Parameter(Mandatory = $true)][object]$Baseline,
        [Parameter(Mandatory = $true)][object]$CurrentMappingObservation,
        [Parameter(Mandatory = $true)][long]$CurrentOldestRecordId,
        [Parameter(Mandatory = $true)][long]$CurrentLatestRecordId,
        [object[]]$Events = @(),
        [int]$MaximumEvents = 256
    )

    $source = 'Windows System log provider/ID and EventData fields'
    $base = [long]$Baseline.cursor_record_id
    $mapping = $CurrentMappingObservation.mapping
    if ($base -lt 0 -or $base -eq [long]::MaxValue -or
        $CurrentOldestRecordId -lt 0 -or $CurrentLatestRecordId -lt 0 -or
        $CurrentLatestRecordId -eq [long]::MaxValue -or $MaximumEvents -lt 1) {
        return [pscustomobject]@{
            state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = $source
            observed_at_utc = [DateTime]::UtcNow.ToString('o'); event_cursor_record_id = $base
            next_cursor_record_id = $base; metric = 'System event RecordId cursor validity'
            affected_device = $null; reason = 'System event cursor is negative, saturated, or outside its accepted bound.'
            new_events = @(); relevant_events = $null; event_query_succeeded = $false
        }
    }
    if ($CurrentMappingObservation.state -ne 'BACKING_DEVICE_OK') {
        return [pscustomobject]@{
            state = [string]$CurrentMappingObservation.state; source = [string]$CurrentMappingObservation.source
            observed_at_utc = [DateTime]::UtcNow.ToString('o'); event_cursor_record_id = $base
            next_cursor_record_id = $base; metric = 'volume/device mapping'
            affected_device = $null; reason = [string]$CurrentMappingObservation.reason
            new_events = @(); relevant_events = $null; event_query_succeeded = $false
        }
    }
    if ($null -eq $Baseline.mapping -or
        (Get-R4B1C2BackingDeviceMapSignature -Mapping $Baseline.mapping) -cne
        (Get-R4B1C2BackingDeviceMapSignature -Mapping $mapping)) {
        return [pscustomobject]@{
            state = 'BACKING_DEVICE_CHANGED'; source = 'Get-Volume/Get-Partition/Get-Disk/Win32_DiskDrive identity comparison'
            observed_at_utc = [DateTime]::UtcNow.ToString('o'); event_cursor_record_id = $base
            next_cursor_record_id = $base; metric = 'volume unique ID / physical disk identity'
            affected_device = $null; reason = 'Backing volume or device identity changed after the run baseline.'
            new_events = @(); relevant_events = $null; event_query_succeeded = $false
        }
    }
    foreach ($volume in @($mapping.volumes)) {
        if ($volume.health_status -ne 'Healthy' -or @($volume.operational_status | Where-Object { $_ -eq 'OK' }).Count -eq 0) {
            return [pscustomobject]@{
                state = 'BACKING_VOLUME_UNAVAILABLE'; source = 'Get-Volume health and operational status'
                observed_at_utc = [DateTime]::UtcNow.ToString('o'); event_cursor_record_id = $base
                next_cursor_record_id = $base; metric = 'volume health/operational status'
                affected_device = $volume; reason = 'Required backing volume is not Healthy and operational.'
                new_events = @(); relevant_events = $null; event_query_succeeded = $false
            }
        }
    }
    foreach ($device in @($mapping.devices)) {
        if ($device.health_status -ne 'Healthy' -or @($device.operational_status | Where-Object { $_ -eq 'Online' }).Count -eq 0) {
            return [pscustomobject]@{
                state = 'BACKING_DEVICE_UNAVAILABLE'; source = 'Get-Disk health and operational status'
                observed_at_utc = [DateTime]::UtcNow.ToString('o'); event_cursor_record_id = $base
                next_cursor_record_id = $base; metric = 'device health/operational status'
                affected_device = $device; reason = 'Required backing device is not Healthy and Online.'
                new_events = @(); relevant_events = $null; event_query_succeeded = $false
            }
        }
    }
    if ($CurrentLatestRecordId -lt $base -or $CurrentOldestRecordId -gt ($base + 1)) {
        return [pscustomobject]@{
            state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = $source
            observed_at_utc = [DateTime]::UtcNow.ToString('o'); event_cursor_record_id = $base
            next_cursor_record_id = $base; metric = 'System event record continuity'
            affected_device = $null; reason = 'System event log was cleared, rolled past the run cursor, or lost post-baseline records.'
            new_events = @(); relevant_events = $null; event_query_succeeded = $false
        }
    }
    if (@($Events).Count -gt $MaximumEvents) {
        return [pscustomobject]@{
            state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = $source
            observed_at_utc = [DateTime]::UtcNow.ToString('o'); event_cursor_record_id = $base
            next_cursor_record_id = $base; metric = 'bounded matching-event query count'
            affected_device = $null; reason = "More than $MaximumEvents matching events arrived between observations."
            new_events = @(); relevant_events = $null; event_query_succeeded = $false
        }
    }

    $targetDiskNumbers = @($mapping.devices | ForEach-Object { [int]$_.disk_number })
    $knownDiskNumbers = @($mapping.all_devices | ForEach-Object { [int]$_.disk_number })
    $targetPorts = @($mapping.devices | Where-Object { $null -ne $_.scsi_port } | ForEach-Object { [int]$_.scsi_port })
    $newEvents = @()
    $seenRecordIds = [Collections.Generic.HashSet[long]]::new()
    foreach ($candidate in @($Events)) {
        $eventId = 0
        $recordId = [long]0
        $timestamp = [DateTimeOffset]::MinValue
        if ($null -eq $candidate -or
            [string]::IsNullOrWhiteSpace([string]$candidate.provider) -or
            -not [int]::TryParse([string]$candidate.id, [ref]$eventId) -or $eventId -le 0 -or
            -not [long]::TryParse([string]$candidate.record_id, [ref]$recordId) -or $recordId -le 0 -or
            -not [DateTimeOffset]::TryParse([string]$candidate.timestamp_utc, [ref]$timestamp) -or
            [string]$candidate.timestamp_utc -notmatch '(?:Z|[+-]\d{2}:\d{2})$' -or
            $null -eq $candidate.data -or
            ($candidate.data -isnot [System.Collections.IDictionary] -and
                $candidate.data -isnot [System.Management.Automation.PSCustomObject]) -or
            $null -eq $candidate.values -or
            @($candidate.values | Where-Object { $_ -isnot [string] }).Count -gt 0) {
            return [pscustomobject]@{
                state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = $source
                observed_at_utc = [DateTime]::UtcNow.ToString('o'); event_cursor_record_id = $base
                next_cursor_record_id = $base; metric = 'typed System event candidate'
                affected_device = $null; reason = 'System event query returned a malformed typed event record.'
                new_events = @($Events); relevant_events = $null; event_query_succeeded = $true
            }
        }
        if (-not $seenRecordIds.Add($recordId) -or $recordId -gt $CurrentLatestRecordId) {
            return [pscustomobject]@{
                state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = $source
                observed_at_utc = [DateTime]::UtcNow.ToString('o'); event_cursor_record_id = $base
                next_cursor_record_id = $base; metric = 'System event RecordId range/uniqueness'
                affected_device = $null; reason = 'System event query returned a duplicate or future RecordId.'
                new_events = @($Events); relevant_events = $null; event_query_succeeded = $true
            }
        }
        if ($recordId -gt $base -and $recordId -le $CurrentLatestRecordId) { $newEvents += $candidate }
    }
    $newEvents = @($newEvents | Sort-Object record_id)
    $hasRaidTarget = @($mapping.devices | Where-Object { $_.PSObject.Properties['raid_attribution'] }).Count -gt 0
    if ($hasRaidTarget) {
        for ($eventIndex = 0; $eventIndex -lt $newEvents.Count; $eventIndex++) {
            $event = $newEvents[$eventIndex]
            $rawSerial = $null
            $data = $event.data
            if ($data -is [System.Collections.IDictionary]) {
                if ($data.Contains('DeviceSerialNumber')) { $rawSerial = [string]$data['DeviceSerialNumber'] }
            } else {
                $serialProperty = $data.PSObject.Properties['DeviceSerialNumber']
                if ($null -ne $serialProperty) { $rawSerial = [string]$serialProperty.Value }
            }
            if (-not [string]::IsNullOrWhiteSpace($rawSerial)) {
                $serialFingerprint = Get-R4B1C2StorageIdentityFingerprint -Value $rawSerial -Field 'NTFS event DeviceSerialNumber'
                $existingFingerprint = $null
                if ($data -is [System.Collections.IDictionary]) {
                    if ($data.Contains('DeviceSerialNumberSha256')) { $existingFingerprint = [string]$data['DeviceSerialNumberSha256'] }
                } else {
                    $fingerprintProperty = $data.PSObject.Properties['DeviceSerialNumberSha256']
                    if ($null -ne $fingerprintProperty) { $existingFingerprint = [string]$fingerprintProperty.Value }
                }
                if (-not [string]::IsNullOrWhiteSpace($existingFingerprint) -and
                    $existingFingerprint.Trim().ToLowerInvariant() -cne $serialFingerprint) {
                    $serialFingerprint = 'IDENTITY_CONFLICT'
                }
                $redactedData = [ordered]@{}
                if ($data -is [System.Collections.IDictionary]) {
                    foreach ($key in $data.Keys) {
                        if ([string]$key -notin @('DeviceSerialNumber', 'DeviceSerialNumberSha256')) {
                            $redactedData[[string]$key] = $data[$key]
                        }
                    }
                } else {
                    foreach ($property in $data.PSObject.Properties) {
                        if ($property.Name -notin @('DeviceSerialNumber', 'DeviceSerialNumberSha256')) {
                            $redactedData[$property.Name] = $property.Value
                        }
                    }
                }
                $redactedData['DeviceSerialNumberSha256'] = $serialFingerprint
                $newEvents[$eventIndex] = [pscustomobject]@{
                    provider = $event.provider; id = $event.id; record_id = $event.record_id
                    timestamp_utc = $event.timestamp_utc; data = [pscustomobject]$redactedData
                    values = @($event.values)
                }
            }
        }
    }
    $relevantEvents = [Collections.Generic.List[object]]::new()
    $firstRelevant = $null
    foreach ($event in $newEvents) {
        $provider = ([string]$event.provider).ToLowerInvariant()
        $eventId = [int]$event.id
        if ($provider -eq 'disk' -and $eventId -in @(153, 51)) {
            $deviceName = if (@($event.values).Count -gt 0) { [string]$event.values[0] } else { [string]$event.data.DeviceName }
            $match = [regex]::Match($deviceName, '\\Device\\Harddisk(?<disk_number>\d+)\\DR\d+', [Text.RegularExpressions.RegexOptions]::IgnoreCase)
            if (-not $match.Success) {
                return [pscustomobject]@{
                    state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = $source
                    observed_at_utc = [string]$event.timestamp_utc; event_cursor_record_id = $base
                    next_cursor_record_id = $base; metric = "Disk event $eventId device path"
                    affected_device = $null; reason = 'Disk event lacks a parseable HarddiskN device path.'
                    new_events = $newEvents; relevant_events = $null; event_query_succeeded = $true
                }
            }
            $diskNumber = [int]$match.Groups['disk_number'].Value
            if ($diskNumber -in $targetDiskNumbers) {
                $device = $mapping.devices | Where-Object { [int]$_.disk_number -eq $diskNumber } | Select-Object -First 1
                $relevantEvents.Add($event)
                if ($null -eq $firstRelevant) {
                    $firstRelevant = [pscustomobject]@{
                        state = 'BACKING_DEVICE_IO_FAILURE'; metric = "Disk event $eventId"
                        threshold = 'Any new matching Disk 153 retry or Disk 51 paging-operation error'
                        affected_device = $device; reason = "New Disk event $eventId identifies a required backing disk."
                    }
                }
            } elseif ($diskNumber -notin $knownDiskNumbers) {
                return [pscustomobject]@{
                    state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = $source
                    observed_at_utc = [string]$event.timestamp_utc; event_cursor_record_id = $base
                    next_cursor_record_id = $base; metric = "Disk event $eventId device path"
                    affected_device = $null; reason = 'Disk event names a disk absent from the observed device topology.'
                    new_events = $newEvents; relevant_events = $null; event_query_succeeded = $true
                }
            }
        } elseif ($provider -eq 'microsoft-windows-ntfs' -and $eventId -eq 140) {
            $volumeId = [string]$event.data.VolumeId
            $serial = ([string]$event.data.DeviceSerialNumber).Trim()
            $serialFingerprint = [string]$event.data.DeviceSerialNumberSha256
            if ([string]::IsNullOrWhiteSpace($serialFingerprint) -and -not [string]::IsNullOrWhiteSpace($serial)) {
                $serialFingerprint = Get-R4B1C2StorageIdentityFingerprint -Value $serial -Field 'NTFS event DeviceSerialNumber'
            }
            if ([string]::IsNullOrWhiteSpace($volumeId) -or
                [string]::IsNullOrWhiteSpace($serialFingerprint) -or
                $serialFingerprint -notmatch '^[0-9a-fA-F]{64}$') {
                return [pscustomobject]@{
                    state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = $source
                    observed_at_utc = [string]$event.timestamp_utc; event_cursor_record_id = $base
                    next_cursor_record_id = $base; metric = 'NTFS 140 volume/device identity'
                    affected_device = $null; reason = 'NTFS event 140 lacks VolumeId or DeviceSerialNumber for safe attribution.'
                    new_events = $newEvents; relevant_events = $null; event_query_succeeded = $true
                }
            }
            $matchedVolumes = @($mapping.volumes | Where-Object {
                ([string]$_.drive_letter + ':').Equals($volumeId.Trim(), [StringComparison]::OrdinalIgnoreCase)
            })
            $matchedDevice = @($mapping.devices | Where-Object {
                (Get-R4B1C2DeviceSerialFingerprint -Device $_) -ceq $serialFingerprint.ToLowerInvariant()
            })
            $serialTopology = @($mapping.all_devices | Where-Object {
                (Get-R4B1C2DeviceSerialFingerprint -Device $_) -ceq $serialFingerprint.ToLowerInvariant()
            })
            $isTargetVolume = $matchedVolumes.Count -gt 0
            $isTargetDevice = $matchedDevice.Count -gt 0
            if ($isTargetVolume -or $isTargetDevice) {
                $relevantEvents.Add($event)
                if ($null -eq $firstRelevant) {
                    $firstRelevant = [pscustomobject]@{
                        state = 'BACKING_DEVICE_IO_FAILURE'; metric = 'NTFS event 140 transaction-log flush/write failure'
                        threshold = 'Any new NTFS 140 event associated with a required backing volume or device serial'
                        affected_device = if ($matchedDevice.Count -gt 0) { $matchedDevice[0] } else { $matchedVolumes }
                        reason = 'New NTFS event 140 identifies a required backing volume/device or has ambiguous partial attribution.'
                    }
                }
            } elseif ($serialTopology.Count -eq 0 -or @($serialTopology | Where-Object { [int]$_.disk_number -in $targetDiskNumbers }).Count -gt 0) {
                return [pscustomobject]@{
                    state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = $source
                    observed_at_utc = [string]$event.timestamp_utc; event_cursor_record_id = $base
                    next_cursor_record_id = $base; metric = 'NTFS 140 volume/device identity'
                    affected_device = $null; reason = 'NTFS event attribution is unknown or intersects a required disk.'
                    new_events = $newEvents; relevant_events = $null; event_query_succeeded = $true
                }
            }
        } elseif ($eventId -eq 129 -and $provider -in @('uaspstor', 'microsoft-windows-uaspstor', 'storport', 'microsoft-windows-storport', 'stornvme', 'microsoft-windows-stornvme')) {
            $portName = if (@($event.values).Count -gt 0) { [string]$event.values[0] } else { [string]$event.data.DeviceName }
            $portMatch = [regex]::Match($portName, '\\Device\\RaidPort(?<port>\d+)', [Text.RegularExpressions.RegexOptions]::IgnoreCase)
            if (-not $portMatch.Success) {
                return [pscustomobject]@{
                    state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = $source
                    observed_at_utc = [string]$event.timestamp_utc; event_cursor_record_id = $base
                    next_cursor_record_id = $base; metric = "Storage reset event $eventId port"
                    affected_device = $null; reason = 'Storage reset event lacks a parseable RaidPortN identity.'
                    new_events = $newEvents; relevant_events = $null; event_query_succeeded = $true
                }
            }
            $port = [int]$portMatch.Groups['port'].Value
            if ($port -in $targetPorts) {
                $devices = @($mapping.devices | Where-Object { $null -ne $_.scsi_port -and [int]$_.scsi_port -eq $port })
                $relevantEvents.Add($event)
                if ($null -eq $firstRelevant) {
                    $firstRelevant = [pscustomobject]@{
                        state = 'BACKING_DEVICE_RESET'; metric = "$($event.provider) event $eventId RaidPort$port"
                        threshold = 'Any new reset-type event on a SCSI port serving a required backing device'
                        affected_device = $devices; reason = 'New storage reset identifies a controller port serving required backing device(s).'
                    }
                }
            }
            $knownPort = @($mapping.all_devices | Where-Object { $null -ne $_.scsi_port -and [int]$_.scsi_port -eq $port }).Count -gt 0
            if ($targetPorts.Count -eq 0 -or -not $knownPort) {
                return [pscustomobject]@{
                    state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = $source
                    observed_at_utc = [string]$event.timestamp_utc; event_cursor_record_id = $base
                    next_cursor_record_id = $base; metric = "Storage reset event $eventId port"
                    affected_device = $null; reason = 'Storage reset port cannot be mapped to the required backing devices.'
                    new_events = $newEvents; relevant_events = $null; event_query_succeeded = $true
                }
            }
        } else {
            return [pscustomobject]@{
                state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = $source
                observed_at_utc = [string]$event.timestamp_utc; event_cursor_record_id = $base
                next_cursor_record_id = $base; metric = 'provider/event identity'
                affected_device = $null; reason = 'Filtered System event candidate has an unsupported provider or event ID.'
                new_events = $newEvents; relevant_events = $null; event_query_succeeded = $true
            }
        }
    }
    if ($null -ne $firstRelevant) {
        return [pscustomobject]@{
            state = [string]$firstRelevant.state; source = $source
            observed_at_utc = [DateTime]::UtcNow.ToString('o'); event_cursor_record_id = $base
            next_cursor_record_id = $CurrentLatestRecordId; metric = [string]$firstRelevant.metric
            threshold = [string]$firstRelevant.threshold; affected_device = $firstRelevant.affected_device
            reason = [string]$firstRelevant.reason; new_events = @($newEvents)
            relevant_events = @($relevantEvents.ToArray()); event_query_succeeded = $true
        }
    }
    return [pscustomobject]@{
        state = 'BACKING_DEVICE_OK'; source = $source
        observed_at_utc = [DateTime]::UtcNow.ToString('o'); event_cursor_record_id = $base
        next_cursor_record_id = $CurrentLatestRecordId; metric = 'new relevant storage events'
        threshold = 'None observed after baseline'; affected_device = $null; reason = $null
        new_events = @($newEvents); relevant_events = [object[]]@(); event_query_succeeded = $true
    }
}

function Get-R4B1C2BackingDeviceHealthObservation {
    param(
        [Parameter(Mandatory = $true)][object]$Baseline,
        [Parameter(Mandatory = $true)][System.Collections.IDictionary]$Paths
    )

    $cursor = if ($null -ne $Baseline.cursor_record_id) { [long]$Baseline.cursor_record_id } else { [long]0 }
    if ($Baseline.state -ne 'BACKING_DEVICE_OK') {
        return [pscustomobject]@{
            state = [string]$Baseline.state; source = [string]$Baseline.source
            observed_at_utc = [DateTime]::UtcNow.ToString('o'); event_cursor_record_id = $cursor
            next_cursor_record_id = $cursor; metric = 'backing-device baseline'
            affected_device = $null; reason = [string]$Baseline.reason; new_events = @()
            relevant_events = $null; event_query_succeeded = $false
            current_mapping = $Baseline.mapping; current_mapping_signature = $null
            current_oldest_record_id = $Baseline.oldest_record_id
            current_latest_record_id = $null
        }
    }
    try {
        $currentMapping = Get-R4B1C2BackingDeviceMap -Paths $Paths
        $latestEvent = Get-WinEvent -LogName System -MaxEvents 1 -ErrorAction Stop
        $oldestEvent = Get-WinEvent -LogName System -Oldest -MaxEvents 1 -ErrorAction Stop
        $latestId = if ($null -ne $latestEvent) { [long]$latestEvent.RecordId } else { [long]0 }
        $oldestId = if ($null -ne $oldestEvent) { [long]$oldestEvent.RecordId } else { [long]0 }
        if ($currentMapping.state -ne 'BACKING_DEVICE_OK' -or $latestId -lt $cursor -or $oldestId -gt ($cursor + 1)) {
            $result = Test-R4B1C2BackingDeviceEvents -Baseline $Baseline -CurrentMappingObservation $currentMapping `
                -CurrentOldestRecordId $oldestId -CurrentLatestRecordId $latestId -Events @()
            $result | Add-Member -NotePropertyName current_mapping -NotePropertyValue $currentMapping.mapping -Force
            $currentSignature = if ($null -ne $currentMapping.mapping) { $currentMapping.mapping.signature } else { $null }
            $result | Add-Member -NotePropertyName current_mapping_signature -NotePropertyValue $currentSignature -Force
            $result | Add-Member -NotePropertyName current_oldest_record_id -NotePropertyValue $oldestId -Force
            $result | Add-Member -NotePropertyName current_latest_record_id -NotePropertyValue $latestId -Force
            return $result
        }
        $events = @()
        if ($latestId -gt $cursor) {
            $providerFilter = "(Provider[@Name='disk'] and (EventID=153 or EventID=51)) or " +
                "(Provider[@Name='Microsoft-Windows-Ntfs'] and EventID=140) or " +
                "(Provider[@Name='UASPStor'] and EventID=129) or " +
                "(Provider[@Name='Microsoft-Windows-UASPStor'] and EventID=129) or " +
                "(Provider[@Name='storport'] and EventID=129) or " +
                "(Provider[@Name='Microsoft-Windows-StorPort'] and EventID=129) or " +
                "(Provider[@Name='stornvme'] and EventID=129) or " +
                "(Provider[@Name='Microsoft-Windows-stornvme'] and EventID=129)"
            $filter = "*[System[(EventRecordID > $cursor) and (EventRecordID <= $latestId) and ($providerFilter)]]"
            try {
                $records = @(Get-WinEvent -LogName System -FilterXPath $filter -MaxEvents 257 -ErrorAction Stop)
            } catch {
                if (Test-R4B1C2NoMatchingSystemEventError -ErrorRecord $_) {
                    $records = @()
                } else {
                    throw
                }
            }
            $events = @($records | ForEach-Object { ConvertTo-R4B1C2SystemEventObservation -Event $_ })
        }
        $result = Test-R4B1C2BackingDeviceEvents -Baseline $Baseline -CurrentMappingObservation $currentMapping `
            -CurrentOldestRecordId $oldestId -CurrentLatestRecordId $latestId -Events $events -MaximumEvents 256
        $result | Add-Member -NotePropertyName current_mapping -NotePropertyValue $currentMapping.mapping -Force
        $currentSignature = if ($null -ne $currentMapping.mapping) { $currentMapping.mapping.signature } else { $null }
        $result | Add-Member -NotePropertyName current_mapping_signature -NotePropertyValue $currentSignature -Force
        $result | Add-Member -NotePropertyName current_oldest_record_id -NotePropertyValue $oldestId -Force
        $result | Add-Member -NotePropertyName current_latest_record_id -NotePropertyValue $latestId -Force
        return $result
    } catch {
        return [pscustomobject]@{
            state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = 'Windows System event log and storage topology APIs'
            observed_at_utc = [DateTime]::UtcNow.ToString('o'); event_cursor_record_id = $cursor
            next_cursor_record_id = $cursor; metric = 'event query/device mapping'
            affected_device = $null; reason = $_.Exception.Message; new_events = @()
            relevant_events = $null; event_query_succeeded = $false
            current_mapping = $null; current_mapping_signature = $null
            current_oldest_record_id = $null; current_latest_record_id = $null
        }
    }
}

function Get-R4B1C2ProgressDeviceClassification {
    param([string]$ProgressState, [string]$DeviceState)

    $deviceError = $DeviceState -in @('BACKING_DEVICE_IO_FAILURE', 'BACKING_DEVICE_RESET', 'BACKING_VOLUME_UNAVAILABLE', 'BACKING_DEVICE_UNAVAILABLE', 'BACKING_DEVICE_CHANGED')
    if ($ProgressState -eq 'CHILD_PROGRESS_STALE') {
        if ($DeviceState -eq 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE') { return 'PROGRESS_STALE_DEVICE_OBSERVATION_UNAVAILABLE' }
        if ($deviceError) { return 'PROGRESS_STALE_WITH_DEVICE_IO_ERROR' }
        return 'PROGRESS_STALE_NO_DEVICE_ERROR'
    }
    if ($deviceError) { return 'DEVICE_IO_FAILURE_BEFORE_PROGRESS_STALE' }
    if ($DeviceState -eq 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE') { return 'DEVICE_OBSERVATION_UNAVAILABLE_BEFORE_PROGRESS_STALE' }
    return 'PROGRESS_NOT_STALE'
}

function Get-R4B1C2HostGuardDecision {
    param(
        [Parameter(Mandatory = $true)][object]$MemoryObservation,
        [Parameter(Mandatory = $true)][object]$DeviceObservation,
        [string]$ProgressState
    )

    $classification = Get-R4B1C2ProgressDeviceClassification -ProgressState $ProgressState -DeviceState ([string]$DeviceObservation.state)
    $terminalState = if ($MemoryObservation.state -ne 'HOST_MEMORY_OK') {
        [string]$MemoryObservation.state
    } elseif ($DeviceObservation.state -ne 'BACKING_DEVICE_OK') {
        [string]$DeviceObservation.state
    } else {
        'HOST_GUARD_OK'
    }
    return [pscustomobject]@{
        state = $terminalState; should_terminate = ($terminalState -ne 'HOST_GUARD_OK')
        progress_device_classification = $classification
        source = if ($terminalState -like 'HOST_*') { [string]$MemoryObservation.source } else { [string]$DeviceObservation.source }
        observed_at_utc = [DateTime]::UtcNow.ToString('o')
        metric = if ($terminalState -like 'HOST_*') { 'system memory/commit headroom' } else { [string]$DeviceObservation.metric }
        threshold = if ($terminalState -like 'HOST_*') {
            [pscustomobject]@{ physical_available_bytes = $MemoryObservation.minimum_available_physical_bytes; commit_headroom_bytes = $MemoryObservation.minimum_commit_headroom_bytes }
        } else { $DeviceObservation.threshold }
        affected_device = $DeviceObservation.affected_device
        reason = if ($MemoryObservation.state -ne 'HOST_MEMORY_OK') { [string]$MemoryObservation.reason } else { [string]$DeviceObservation.reason }
        action = if ($terminalState -eq 'HOST_GUARD_OK') { 'CONTINUE' } else { 'REQUEST_EXISTING_JOB_TERMINATION' }
    }
}
