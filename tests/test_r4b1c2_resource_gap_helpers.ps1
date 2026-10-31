$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $root 'tools\market_data\r4b1c2_resource_gap_helpers.ps1')

function Assert-Throws {
    param([scriptblock]$Action, [string]$Message)
    $threw = $false
    try { & $Action } catch { $threw = $true }
    if (-not $threw) { throw $Message }
}

$tempBase = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\') + '\'
$testRoot = Join-Path $tempBase ('ov1-r4b1c2-helper-' + [Guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($testRoot)
try {
    Assert-R4B1C2PackageDigest -Actual ('a' * 64) -Expected ('A' * 64)
    Assert-Throws { Assert-R4B1C2PackageDigest -Actual ('b' * 64) -Expected ('a' * 64) } 'Wrong package hash was accepted.'
    if ((Get-R4B1C2SingleLine -Lines @('  branch  ') -Context 'synthetic git query') -cne 'branch') {
        throw 'A scalar git line did not survive safe normalization.'
    }
    Assert-Throws { Get-R4B1C2SingleLine -Lines @() -Context 'empty git query' } 'Empty git output was accepted.'
    Assert-Throws { Get-R4B1C2SingleLine -Lines @('one', 'two') -Context 'multi-line git query' } 'Multi-line git output was accepted as a scalar.'
    Assert-R4B1C2RuntimeIdentity -ActualHead ('a' * 40) -ExpectedHead ('a' * 40) `
        -ActualBranch 'branch' -ExpectedBranch 'branch' -ActualSourceIdentity ('b' * 64) -ExpectedSourceIdentity ('b' * 64)
    Assert-Throws {
        Assert-R4B1C2RuntimeIdentity -ActualHead ('c' * 40) -ExpectedHead ('a' * 40) `
            -ActualBranch 'branch' -ExpectedBranch 'branch' -ActualSourceIdentity ('b' * 64) -ExpectedSourceIdentity ('b' * 64)
    } 'Wrong HEAD was accepted.'
    Assert-Throws {
        Assert-R4B1C2RuntimeIdentity -ActualHead ('a' * 40) -ExpectedHead ('a' * 40) `
            -ActualBranch 'branch' -ExpectedBranch 'branch' -ActualSourceIdentity ('c' * 64) -ExpectedSourceIdentity ('b' * 64)
    } 'Wrong source identity was accepted.'

    Assert-R4B1C2OutputDirectoryAbsent -Path (Join-Path $testRoot 'fresh')
    $consumed = Join-Path $testRoot 'consumed'
    [void][IO.Directory]::CreateDirectory($consumed)
    Assert-Throws { Assert-R4B1C2OutputDirectoryAbsent -Path $consumed } 'Output collision was accepted.'
    Assert-Throws {
        Assert-R4B1C2OneUseAvailable -OutputPath $consumed -MarkerPath (Join-Path $consumed 'one-use-consumption.json') `
            -ActualPackageSha256 ('a' * 64) -ExpectedPackageSha256 ('a' * 64)
    } 'Consumed one-use package was accepted.'
    Assert-R4B1C2OneUseAvailable -OutputPath (Join-Path $testRoot 'new-run') `
        -MarkerPath (Join-Path $testRoot 'new-run\one-use-consumption.json') `
        -ActualPackageSha256 ('a' * 64) -ExpectedPackageSha256 ('a' * 64)

    if (-not (Test-R4B1C2WatchdogElapsed -ElapsedSeconds 3459 -LimitSeconds 3459)) { throw 'Watchdog boundary failed.' }
    if (Test-R4B1C2WatchdogElapsed -ElapsedSeconds 3458.99 -LimitSeconds 3459) { throw 'Watchdog fired early.' }
    if (-not (Test-R4B1C2CancellationGraceElapsed -ElapsedSeconds 30 -GraceSeconds 30)) { throw 'Cancellation grace boundary failed.' }
    if (Test-R4B1C2CancellationGraceElapsed -ElapsedSeconds 29.99 -GraceSeconds 30) { throw 'Cancellation fired early.' }
    $clearException = New-R4B1C2ExceptionState -Occurred $false -Text $null
    if ($clearException.state -ne 'NO_EXCEPTION' -or $clearException.occurred) { throw 'No-exception state was ambiguous.' }
    $setException = New-R4B1C2ExceptionState -Occurred $true -Text 'synthetic'
    if ($setException.state -ne 'EXCEPTION_OCCURRED' -or $setException.text -ne 'synthetic') { throw 'Exception state was lost.' }
    Assert-Throws { New-R4B1C2ExceptionState -Occurred $false -Text 'unexpected' } 'Conflicting exception state was accepted.'
    Assert-Throws {
        Write-R4B1C2AtomicJson -Path (Join-Path $testRoot 'missing\terminal.json') `
            -Value @{ result = 'MEASUREMENT_COMPLETE' } -Class 'TERMINAL_RECEIPT'
    } 'Terminal receipt finalization failure was not surfaced.'
    Assert-R4B1C2NoCompetingProcesses -Processes @()
    Assert-Throws { Assert-R4B1C2NoCompetingProcesses -Processes @([pscustomobject]@{ ProcessId = 123 }) } 'Competing job was accepted.'

    $progressId = 'OV1-001-R4B1C2-STARTUP-QUALIFICATION-SYNTHETIC'
    $progressHash = '0' * 64
    $attemptId = [Guid]::NewGuid().ToString('D')
    $creation = [long]638950000000000000
    $progressPath = Join-Path $testRoot 'resource-gap-progress.json'
    $baseProgress = [ordered]@{
        package_id = $progressId; package_sha256 = $progressHash; attempt_id = $attemptId
        child_pid = $PID; child_creation_filetime = $creation; progress_sequence = 1
        phase = 'SOURCE_BUILD'; elapsed_seconds = 1.0; raw_cursor = 0; normalized_cursor = 0
        traversal = 1; logical_io_read_bytes = 10; logical_io_write_bytes = 5; terminal_state = 'RUNNING'
    }
    $observe = @{
        Path = $progressPath; ExpectedPackageId = $progressId; ExpectedPackageSha256 = $progressHash
        ExpectedAttemptId = $attemptId
        ExpectedChildIdentities = @([pscustomobject]@{ pid = $PID; creation_filetime = $creation })
        ChildAlive = $true; StartupElapsedSeconds = 0.5; StartupTimeoutSeconds = 10; StaleTimeoutSeconds = 15
    }
    function Invoke-TestProgressObservation {
        param([hashtable]$Overrides = @{})
        $arguments = $observe.Clone()
        foreach ($key in $Overrides.Keys) { $arguments[$key] = $Overrides[$key] }
        Get-R4B1C2ProgressObservation @arguments
    }
    $starting = Get-R4B1C2ProgressObservation @observe
    if ($starting.state -ne 'CHILD_STARTING_NO_PROGRESS_YET' -or $starting.progress_available -or $null -ne $starting.child_progress) {
        throw 'Absent progress for a live child was not an explicit STARTING state.'
    }
    1..2 | ForEach-Object {
        $fields = New-R4B1C2HeartbeatProgressFields -Observation $starting
        if ($fields.progress_available -or $fields.progress_state -ne 'CHILD_STARTING_NO_PROGRESS_YET' -or
            $null -ne $fields.child_progress) { throw 'A no-progress heartbeat did not serialize its typed startup state.' }
    }
    $baseProgress | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $progressPath -Encoding utf8
    $active = Get-R4B1C2ProgressObservation @observe
    if ($active.state -ne 'CHILD_PROGRESS_AVAILABLE' -or -not $active.progress_available -or
        -not $active.progress_updated) { throw 'First valid progress did not transition STARTING to ACTIVE.' }
    $activeFields = New-R4B1C2HeartbeatProgressFields -Observation $active
    if (-not $activeFields.progress_available -or $activeFields.progress_state -ne 'CHILD_PROGRESS_AVAILABLE' -or
        [int]$activeFields.child_progress.child_pid -ne $PID) { throw 'Active progress heartbeat was not identity-bound.' }
    $immediatePath = Join-Path $testRoot 'immediate-progress.json'
    $baseProgress | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $immediatePath -Encoding utf8
    $immediate = Invoke-TestProgressObservation -Overrides @{ Path = $immediatePath; StartupElapsedSeconds = 0 }
    if ($immediate.state -ne 'CHILD_PROGRESS_AVAILABLE') { throw 'Immediate progress path changed.' }
    $exitBefore = Invoke-TestProgressObservation -Overrides @{ Path = (Join-Path $testRoot 'absent.json'); ChildAlive = $false }
    if ($exitBefore.state -ne 'CHILD_EXITED_BEFORE_PROGRESS') { throw 'Child exit before progress was not fail-closed.' }
    [ordered]@{ package_id = $progressId; package_sha256 = $progressHash; attempt_id = $attemptId } |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $testRoot 'valid-final-without-progress.json') -Encoding utf8
    if ($exitBefore.state -ne 'CHILD_EXITED_BEFORE_PROGRESS') { throw 'A terminal-looking file replaced missing valid progress.' }
    $malformedPath = Join-Path $testRoot 'malformed-progress.json'
    '{' | Set-Content -LiteralPath $malformedPath -NoNewline -Encoding utf8
    $malformed = Invoke-TestProgressObservation -Overrides @{ Path = $malformedPath }
    if ($malformed.state -ne 'CHILD_PROGRESS_MALFORMED') { throw 'Malformed progress was not rejected.' }
    $emptyPath = Join-Path $testRoot 'empty-progress.json'
    [IO.File]::WriteAllBytes($emptyPath, [byte[]]@())
    $empty = Invoke-TestProgressObservation -Overrides @{ Path = $emptyPath }
    if ($empty.state -ne 'CHILD_PROGRESS_MALFORMED') { throw 'Zero-byte progress was not rejected.' }
    $partialPath = Join-Path $testRoot 'partial-progress.json'
    '{"package_id":' | Set-Content -LiteralPath $partialPath -NoNewline -Encoding utf8
    $partial = Invoke-TestProgressObservation -Overrides @{ Path = $partialPath }
    if ($partial.state -ne 'CHILD_PROGRESS_MALFORMED') { throw 'Partial JSON progress was not rejected.' }
    $lockedPath = Join-Path $testRoot 'locked-progress.json'
    $baseProgress | ConvertTo-Json | Set-Content -LiteralPath $lockedPath -Encoding utf8
    $exclusive = [IO.File]::Open($lockedPath, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    try {
        $ioError = Invoke-TestProgressObservation -Overrides @{ Path = $lockedPath }
        if ($ioError.state -ne 'CHILD_PROGRESS_IO_ERROR' -or $ioError.attempts -ne 3) {
            throw 'Unreadable progress did not fail closed after three bounded reads.'
        }
    } finally { $exclusive.Dispose() }
    $mismatchPath = Join-Path $testRoot 'mismatch-progress.json'
    $mismatchProgress = [ordered]@{}
    foreach ($key in $baseProgress.Keys) { $mismatchProgress[$key] = $baseProgress[$key] }
    $mismatchProgress.package_id = 'wrong-package'
    $mismatchProgress | ConvertTo-Json | Set-Content -LiteralPath $mismatchPath -Encoding utf8
    $mismatch = Invoke-TestProgressObservation -Overrides @{ Path = $mismatchPath }
    if ($mismatch.state -ne 'CHILD_PROGRESS_IDENTITY_MISMATCH') { throw 'Mismatched progress identity was accepted.' }
    $regressionPath = Join-Path $testRoot 'regression-progress.json'
    $regression = [ordered]@{}
    foreach ($key in $baseProgress.Keys) { $regression[$key] = $baseProgress[$key] }
    $regression.progress_sequence = 1; $regression.raw_cursor = 1
    $regression | ConvertTo-Json | Set-Content -LiteralPath $regressionPath -Encoding utf8
    $prior = [ordered]@{}
    foreach ($key in $baseProgress.Keys) { $prior[$key] = $baseProgress[$key] }
    $prior.progress_sequence = 2; $prior.raw_cursor = 2; $prior.normalized_cursor = 2
    $regressed = Invoke-TestProgressObservation -Overrides @{ Path = $regressionPath; LastValidProgress = [pscustomobject]$prior; LastValidObservedTicks = [Diagnostics.Stopwatch]::GetTimestamp() }
    if ($regressed.state -ne 'CHILD_PROGRESS_REGRESSED') { throw 'Regressed progress was accepted.' }
    $stalePath = Join-Path $testRoot 'stale-progress.json'
    $baseProgress | ConvertTo-Json | Set-Content -LiteralPath $stalePath -Encoding utf8
    $now = [Diagnostics.Stopwatch]::GetTimestamp()
    $stale = Invoke-TestProgressObservation -Overrides @{ Path = $stalePath; LastValidProgress = [pscustomobject]$baseProgress; LastValidObservedTicks = $now - [long](16 * [Diagnostics.Stopwatch]::Frequency); NowTicks = $now }
    if ($baseProgress.phase -ne 'SOURCE_BUILD' -or $stale.state -ne 'CHILD_PROGRESS_STALE') {
        throw 'A genuine SOURCE_BUILD no-progress stall was not rejected by the unchanged stale guard.'
    }
    if ((New-R4B1C2ExceptionState -Occurred $true -Text 'wrapper error').state -ne 'EXCEPTION_OCCURRED' -or
        $starting.state -eq 'EXCEPTION_OCCURRED') { throw 'Wrapper exception was conflated with valid startup no-progress.' }
    if (-not (Test-R4B1C2WatchdogElapsed -ElapsedSeconds 1 -LimitSeconds 1) -or
        -not (Test-R4B1C2CancellationGraceElapsed -ElapsedSeconds 0.75 -GraceSeconds 0.75)) {
        throw 'Startup watchdog/cancellation timing boundary failed.'
    }

    $ownedChildScript = Join-Path $testRoot 'resource_gap-owned-child.ps1'
    'Start-Sleep -Seconds 5' | Set-Content -LiteralPath $ownedChildScript -Encoding utf8
    $pwshPath = (Get-Process -Id $PID).Path
    $ownedChild = Start-Process -FilePath $pwshPath `
        -ArgumentList @('-NoProfile', '-NonInteractive', '-File', $ownedChildScript) `
        -PassThru -WindowStyle Hidden
    try {
        $unfiltered = @(Get-R4B1C2CompetingHeavyProcesses -WrapperPid $PID)
        if (@($unfiltered | Where-Object { [int]$_.ProcessId -eq $ownedChild.Id }).Count -ne 1) {
            throw 'Synthetic unrelated heavy-process candidate was not detected.'
        }
        $filtered = @(Get-R4B1C2CompetingHeavyProcesses -WrapperPid $PID -OwnedProcessIds @([int]$ownedChild.Id))
        if (@($filtered | Where-Object { [int]$_.ProcessId -eq $ownedChild.Id }).Count -ne 0) {
            throw 'Owned measurement process was misclassified as a competing heavy job.'
        }
    } finally {
        Stop-Process -Id $ownedChild.Id -Force -ErrorAction SilentlyContinue
        Wait-Process -Id $ownedChild.Id -Timeout 5 -ErrorAction SilentlyContinue
    }
    $upstream = Assert-R4B1C2BehindZero -Relation '0 24'
    if ($upstream.behind -ne 0 -or $upstream.ahead -ne 24) { throw 'Cached upstream hygiene relation was misread.' }
    Assert-Throws { Assert-R4B1C2BehindZero -Relation '1 24' } 'Behind upstream relation was accepted.'
    Assert-R4B1C2ExactChangedPaths -Actual @('HANDOFF.md', 'PROJECT_STATUS.md') -Allowed @('PROJECT_STATUS.md', 'HANDOFF.md')
    Assert-Throws { Assert-R4B1C2ExactChangedPaths -Actual @('HANDOFF.md') -Allowed @('HANDOFF.md', 'PROJECT_STATUS.md') } 'Wrong delivery path set was accepted.'

    $childClasses = [ordered]@{}
    foreach ($class in $script:R4B1C2IoClasses) {
        $childClasses[$class] = [pscustomobject]@{
            read_bytes = 0; write_bytes = 0; read_operations = 0; write_operations = 0
            authenticated_logical_bytes_subset = 0
        }
    }
    $childClasses.SOURCE.read_bytes = 40
    $childClasses.SOURCE.authenticated_logical_bytes_subset = 20
    $childIo = [pscustomobject]@{
        semantics = 'synthetic'; classification_complete = $true
        files = @([pscustomobject]@{
            path = (Join-Path $testRoot 'source.bin'); class = 'SOURCE'; read_bytes = 40; write_bytes = 0
            read_operations = 1; write_operations = 0; authenticated_logical_bytes_subset = 20
        })
        by_class = [pscustomobject]$childClasses
        read_bytes = 40; write_bytes = 0; read_operations = 1; write_operations = 0
        authenticated_logical_bytes = 20
    }
    $script:R4B1C2Io = @{}
    Add-R4B1C2IoObservation -Path (Join-Path $testRoot 'source.bin') -Direction read -Bytes 10 -Class 'MANIFEST_INVENTORY'
    $wrapperIo = Get-R4B1C2IoSnapshot
    $ledgerPath = Join-Path $testRoot 'complete-io.json'
    $complete = New-R4B1C2CompleteAttemptIoLedger -ChildIo $childIo -WrapperIo $wrapperIo `
        -LedgerPath $ledgerPath -TerminalWriteBytes 10 -ReadCapBytes 1000
    $serializedLength = (ConvertTo-R4B1C2JsonBytes -Value $complete).LongLength
    if ($complete.complete_attempt.read_bytes -ne 50 -or
        $complete.complete_attempt.authenticated_logical_bytes_subset -ne 20 -or
        $complete.complete_attempt.write_bytes -ne $serializedLength + 10 -or
        $complete.complete_attempt.by_class.SOURCE.read_bytes -ne 40 -or
        $complete.complete_attempt.by_class.MANIFEST_INVENTORY.read_bytes -ne 10 -or
        $complete.complete_attempt.by_class.TERMINAL_RECEIPT.write_bytes -ne 10 -or
        $complete.complete_attempt.by_class.MANIFEST_INVENTORY.write_bytes -ne $serializedLength -or
        -not $complete.classification_complete) {
        throw 'Complete-attempt ledger totals, class coverage, self-write, or authenticated subset are inconsistent.'
    }

    [pscustomobject]@{
        result = 'PASS'
        checks = @('package hash', 'single-line git output', 'wrong HEAD/source', 'one-use/output collision', 'watchdog', 'cancellation',
            'STARTING and repeated heartbeat fields', 'STARTING-to-ACTIVE progress', 'immediate progress', 'exit before progress',
            'malformed, empty, partial and sharing-violation progress', 'progress identity mismatch', 'progress regression', 'stale SOURCE_BUILD progress', 'exception separation',
            'exception state', 'conflicting job', 'upstream hygiene', 'delivery allowlist', 'complete I/O ledger')
        network = 'NOT USED'
        measurement_child_started = 'NO'
    } | ConvertTo-Json -Depth 8
} finally {
    $resolvedTest = [IO.Path]::GetFullPath($testRoot)
    if (-not $resolvedTest.StartsWith($tempBase, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Refusing to clean synthetic helper tests outside the temporary root.'
    }
    Remove-Item -LiteralPath $resolvedTest -Recurse -Force
}
