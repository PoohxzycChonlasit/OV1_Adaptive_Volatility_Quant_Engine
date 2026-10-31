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
