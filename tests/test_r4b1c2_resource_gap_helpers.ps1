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
        checks = @('package hash', 'wrong HEAD/source', 'one-use/output collision', 'watchdog', 'cancellation',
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
