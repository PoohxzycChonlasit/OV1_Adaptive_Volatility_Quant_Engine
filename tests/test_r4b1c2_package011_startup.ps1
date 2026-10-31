$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$wrapper = Join-Path $root 'tools\market_data\run_r4b1c2_resource_gap.ps1'
$venvPython = Join-Path $root '.venv\Scripts\python.exe'
$evidenceRoot = Join-Path $root 'evidence\OV1-001\R4B1C2_PACKAGE011_STARTUP_QUALIFICATION'
$p9Package = Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREP\owner-run-package.json'
$p9Receipt = Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREP\OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREPARATION_EVIDENCE_RECEIPT.json'
$p10Package = Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREP\owner-run-package.json'
$p10Receipt = Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREP\OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREPARATION_EVIDENCE_RECEIPT.json'
$p10Output = Join-Path $root 'evidence\OV1-001\owner_pilot_runs\R4B1C2-INSTRUMENTED-RESOURCE-GAP-010'
$p11PackageDir = Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_011_PREP'
$p11Package = Join-Path $p11PackageDir 'owner-run-package.json'
$p11Output = Join-Path $root 'evidence\OV1-001\owner_pilot_runs\R4B1C2-INSTRUMENTED-RESOURCE-GAP-011'
$localEvidenceRoot = Join-Path $env:LOCALAPPDATA 'OV1'
$p11Authorization = Join-Path $localEvidenceRoot 'R4B1C2-Package011-authorization.json'
$p11ExternalArtifactsBefore = @(
    Get-ChildItem -LiteralPath $localEvidenceRoot -Force -ErrorAction Stop |
        Where-Object { $_.Name -like 'R4B1C2-Package011-*' } |
        Select-Object -ExpandProperty Name | Sort-Object
)

function Get-HashSnapshot {
    param([string[]]$Paths)
    $snapshot = [ordered]@{}
    foreach ($path in $Paths) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw "Required immutable package artifact is missing: $path"
        }
        $snapshot[[IO.Path]::GetRelativePath($root, $path).Replace('\', '/')] =
            (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
    }
    return $snapshot
}

function Get-ArtifactHashes {
    param([string]$Directory)
    $hashes = [ordered]@{}
    foreach ($name in @(
        'startup-qualification-terminal.json',
        'owner-wrapper-heartbeat-history.jsonl',
        'process-tree-resource-samples.jsonl',
        'resource-gap-progress.json',
        'synthetic-child-started.json',
        'synthetic-child-terminal.json',
        'synthetic-child.stdout.log',
        'synthetic-child.stderr.log',
        'wrapper-observed-active.json'
    )) {
        $path = Join-Path $Directory $name
        if (Test-Path -LiteralPath $path -PathType Leaf) {
            $item = Get-Item -LiteralPath $path
            $hashes[$name] = [pscustomobject]@{
                bytes = [long]$item.Length
                sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
            }
        }
    }
    return $hashes
}

if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) { throw 'Pinned venv Python is unavailable.' }
if (-not (Test-Path -LiteralPath $localEvidenceRoot -PathType Container)) { throw 'External OV1 evidence directory is unavailable.' }
if ((Test-Path -LiteralPath $p11PackageDir) -or (Test-Path -LiteralPath $p11Output) -or
    (Test-Path -LiteralPath $p10Output) -or (Test-Path -LiteralPath $p11Authorization) -or
    $p11ExternalArtifactsBefore.Count -ne 0) {
    throw 'Package010/011 preparation, authorization, marker, prelaunch, or measurement output already exists.'
}

$package009Files = @($p9Package, $p9Receipt)
$package010Files = @($p10Package, $p10Receipt)
$package009SnapshotBefore = Get-HashSnapshot -Paths $package009Files
$package010SnapshotBefore = Get-HashSnapshot -Paths $package010Files
$currentHead = (& git -C $root rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or $currentHead -cne 'bffbb174df1f7f86997b30cdf07959d3571d0abc') {
    throw 'Package011 startup qualification must run at the pinned clean starting HEAD.'
}
$branch = (& git -C $root branch --show-current).Trim()
if ($LASTEXITCODE -ne 0 -or $branch -cne 'task/ov1-001-historical-live-readonly-feasibility') {
    throw 'Package011 startup qualification is on the wrong branch.'
}

$pathsJson = & $venvPython -c "import json; from tools.market_data.profile_r4b1c2_resource_gap009 import PACKAGE011_REQUIRED_CODE_PATHS; print(json.dumps(sorted(PACKAGE011_REQUIRED_CODE_PATHS)))"
if ($LASTEXITCODE -ne 0) { throw 'Could not load the Package011 executable code-pin set.' }
$implementationPaths = @($pathsJson -join "`n" | ConvertFrom-Json)
if ($implementationPaths.Count -eq 0 -or
    $implementationPaths -notcontains 'tests/test_r4b1c2_package011_startup.ps1') {
    throw 'Package011 startup test is not included in its executable code-pin set.'
}
$implementationSha256 = [ordered]@{}
foreach ($relative in $implementationPaths) {
    $path = Join-Path $root ([string]$relative).Replace('/', '\')
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Pinned implementation file is missing: $relative" }
    $implementationSha256[[string]$relative] = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$pwshPath = (Get-Process -Id $PID).Path
$runId = 'PACKAGE011-STARTUP-' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 8)
$runRoot = Join-Path $evidenceRoot $runId
[void][IO.Directory]::CreateDirectory($runRoot)
$scenarioDefinitions = @(
    [pscustomobject]@{ name = 'delayed-progress'; expected = 'PASS' },
    [pscustomobject]@{ name = 'immediate-progress'; expected = 'PASS' },
    [pscustomobject]@{ name = 'exit-zero-before-progress'; expected = 'INCOMPLETE' },
    [pscustomobject]@{ name = 'exit-nonzero-before-progress'; expected = 'INCOMPLETE' },
    [pscustomobject]@{ name = 'cancel-starting'; expected = 'CANCELLED' },
    [pscustomobject]@{ name = 'watchdog-starting'; expected = 'WATCHDOG' },
    [pscustomobject]@{ name = 'wrapper-exception'; expected = 'INCOMPLETE' }
)
$scenarioEvidence = [Collections.Generic.List[object]]::new()

Push-Location $root
try {
    foreach ($scenario in $scenarioDefinitions) {
        $output = Join-Path $runRoot ("test-{0}" -f $scenario.name)
        $consolePath = Join-Path ([IO.Path]::GetTempPath()) ("ov1-package011-startup-{0}.log" -f [Guid]::NewGuid().ToString('N'))
        & $pwshPath -NoProfile -NonInteractive -File $wrapper `
            -Repository $root -ExpectedHead $currentHead -PackageSha256 ('0' * 64) `
            -StartupQualificationOnly -QualificationScenario $scenario.name `
            -QualificationEvidencePath $output *> $consolePath
        $processExit = $LASTEXITCODE
        if ($processExit -ne 0) {
            $details = Get-Content -LiteralPath $consolePath -Raw -ErrorAction SilentlyContinue
            throw "Package011 wrapper startup scenario failed: $($scenario.name), exit=$processExit. $details"
        }
        $terminalPath = Join-Path $output 'startup-qualification-terminal.json'
        $terminal = Get-Content -LiteralPath $terminalPath -Raw | ConvertFrom-Json
        $heartbeatPath = Join-Path $output 'owner-wrapper-heartbeat-history.jsonl'
        $heartbeats = @(Get-Content -LiteralPath $heartbeatPath | ForEach-Object { $_ | ConvertFrom-Json })
        $starting = @($heartbeats | Where-Object { $_.progress_state -eq 'CHILD_STARTING_NO_PROGRESS_YET' })
        $active = @($heartbeats | Where-Object { $_.progress_state -eq 'CHILD_PROGRESS_AVAILABLE' })
        if ($terminal.expected_outcome_met -ne $true -or $terminal.scenario -cne $scenario.name -or
            $terminal.result -cne $scenario.expected -or $terminal.measurement_child_launch_count -ne 1 -or
            $terminal.network_activity -ne $false -or $terminal.private_api_or_credentials -ne $false -or
            $terminal.orders_or_transfers -ne $false -or $terminal.preserved_source_read -ne $false -or
            $terminal.fresh_production_spool_created -ne $false -or
            $terminal.package_010_measurement_launched -ne $false -or
            $terminal.package_011_measurement_launched -ne $false -or $terminal.r4b2_launched -ne $false) {
            throw "Package011 startup scenario violated its synthetic-only contract: $($scenario.name)"
        }
        if ($scenario.name -in @('delayed-progress', 'immediate-progress')) {
            if ($terminal.child_exit_code -ne 0 -or $terminal.process_sample_count -lt 1 -or
                $terminal.spawned_process_identity_verified -ne $true -or
                $null -eq $terminal.child_stdout_stderr_sha256.'synthetic-child.stdout.log' -or
                $null -eq $terminal.child_stdout_stderr_sha256.'synthetic-child.stderr.log' -or
                $active.Count -lt 1 -or $terminal.starting_to_active_observed -ne $true) {
                throw "Progress startup identity or lifecycle evidence is incomplete: $($scenario.name)"
            }
            if ($scenario.name -eq 'delayed-progress' -and $starting.Count -lt 2) {
                throw 'Delayed progress must retain repeated typed STARTING heartbeats before ACTIVE.'
            }
            $progress = Get-Content -LiteralPath (Join-Path $output 'resource-gap-progress.json') -Raw | ConvertFrom-Json
            $childTerminal = Get-Content -LiteralPath (Join-Path $output 'synthetic-child-terminal.json') -Raw | ConvertFrom-Json
            if ($progress.terminal_state -ne 'COMPLETE' -or $childTerminal.network -ne $false -or
                $childTerminal.preserved_source_read -ne $false -or
                $childTerminal.fresh_production_spool_created -ne $false) {
                throw "Synthetic child completion or no-source/no-network boundary failed: $($scenario.name)"
            }
        } elseif ($scenario.name -like 'exit-*-before-progress') {
            if ($terminal.terminal_reason -cne 'CHILD_EXITED_BEFORE_PROGRESS' -or
                $terminal.progress_state_when_stopped -ne $null) {
                throw "Early child exit was not classified before progress: $($scenario.name)"
            }
        } elseif ($scenario.name -in @('cancel-starting', 'watchdog-starting')) {
            if ($terminal.progress_state_when_stopped -cne 'CHILD_STARTING_NO_PROGRESS_YET' -or
                $starting.Count -lt 1) {
                throw "Safe $($scenario.name) terminalization lacks a STARTING heartbeat."
            }
        } elseif ($scenario.name -eq 'wrapper-exception') {
            if ($terminal.terminal_reason -cne 'WRAPPER_EXCEPTION' -or
                $terminal.wrapper_exception_occurred -ne $true -or $starting.Count -lt 1) {
                throw 'Wrapper exception did not retain its distinct fail-closed terminal evidence.'
            }
        }
        $scenarioEvidence.Add([pscustomobject]@{
            scenario = $scenario.name
            result = $terminal.result
            terminal_reason = $terminal.terminal_reason
            expected_outcome_met = $terminal.expected_outcome_met
            startup_heartbeat_count = $starting.Count
            active_heartbeat_count = $active.Count
            starting_to_active_observed = $terminal.starting_to_active_observed
            synthetic_child_launch_count = $terminal.measurement_child_launch_count
            child_pid = $terminal.child_pid
            child_creation_filetime = $terminal.child_creation_filetime
            child_exit_code = $terminal.child_exit_code
            spawned_process_identity_verified = $terminal.spawned_process_identity_verified
            wrapper_exception_occurred = $terminal.wrapper_exception_occurred
            artifact_hashes = Get-ArtifactHashes -Directory $output
        })
        Remove-Item -LiteralPath $consolePath -Force -ErrorAction SilentlyContinue
    }
} finally {
    Pop-Location
}

$package009SnapshotAfter = Get-HashSnapshot -Paths $package009Files
$package010SnapshotAfter = Get-HashSnapshot -Paths $package010Files
if ((ConvertTo-Json $package009SnapshotBefore -Depth 5 -Compress) -cne
    (ConvertTo-Json $package009SnapshotAfter -Depth 5 -Compress)) {
    throw 'Package009 or Package010 immutable package/receipt bytes changed during startup qualification.'
}
if ((ConvertTo-Json $package010SnapshotBefore -Depth 5 -Compress) -cne
    (ConvertTo-Json $package010SnapshotAfter -Depth 5 -Compress)) {
    throw 'Package010 immutable package/receipt bytes changed during startup qualification.'
}
$p11OutputAfterExists = Test-Path -LiteralPath $p11Output
$p10OutputAfterExists = Test-Path -LiteralPath $p10Output
$p11ExternalArtifactsAfter = @(
    Get-ChildItem -LiteralPath $localEvidenceRoot -Force -ErrorAction Stop |
        Where-Object { $_.Name -like 'R4B1C2-Package011-*' } |
        Select-Object -ExpandProperty Name | Sort-Object
)
if ($p11OutputAfterExists -or $p10OutputAfterExists -or
    $p11ExternalArtifactsAfter.Count -ne 0 -or (Test-Path -LiteralPath $p11Package)) {
    throw 'Startup qualification created production output, authorization, marker, prelaunch record, or Package011.'
}

$receiptPath = Join-Path $runRoot 'OV1-001_R4B1C2_PACKAGE011_STARTUP_QUALIFICATION_RECEIPT.json'
$receipt = [ordered]@{
    task_id = 'OV1-001-R4B1C2-PACKAGE011-STARTUP-QUALIFICATION'
    schema = 'ov1.r4b1c2.package011.startup-qualification.v1'
    result = 'PASS'
    verdict = 'PASS'
    starting_head = $currentHead
    branch = $branch
    source_revision_state = 'Implementation bytes are hash-pinned here and committed in the direct-child Package011 code-parent commit.'
    implementation_sha256 = $implementationSha256
    scenarios = @($scenarioEvidence)
    package009_package_and_receipt_before_after = [pscustomobject]@{
        unchanged = $true
        before = $package009SnapshotBefore
        after = $package009SnapshotAfter
    }
    package010_package_and_receipt_before_after = [pscustomobject]@{
        unchanged = $true
        before = $package010SnapshotBefore
        after = $package010SnapshotAfter
    }
    package_010_measurement_launched = $false
    package_011_measurement_launched = $false
    package_010_production_output_before_after = [pscustomobject]@{
        unchanged = $true; directory_preexisted = $false; before = @(); after = @()
    }
    package_011_production_output_before_after = [pscustomobject]@{
        unchanged = $true; directory_preexisted = $false; before = @(); after = @()
    }
    package_011_authorization_present = $false
    package_011_external_evidence_present = $false
    package_011_package_prepared = $false
    r4b2_launched = $false
    network_activity = $false
    private_api_or_credentials = $false
    orders_or_transfers = $false
    preserved_source_traversal = $false
    fresh_production_spool = $false
    owner_authorization_present = $false
    generated_at_utc = [DateTime]::UtcNow.ToString('o')
}
if (@($scenarioEvidence | Where-Object { $_.expected_outcome_met -ne $true }).Count -ne 0) {
    throw 'At least one Package011 startup qualification scenario failed.'
}
[IO.File]::WriteAllText($receiptPath, ($receipt | ConvertTo-Json -Depth 20) + "`n", [Text.UTF8Encoding]::new($false))
[pscustomobject]@{
    result = 'PASS'
    receipt_path = [IO.Path]::GetRelativePath($root, $receiptPath).Replace('\', '/')
    scenario_count = $scenarioEvidence.Count
    scenarios = @($scenarioEvidence | ForEach-Object { $_.scenario })
    implementation_pin_count = $implementationSha256.Count
    package009_package_and_receipt_unchanged = $true
    package010_package_and_receipt_unchanged = $true
    package010_measurement_launched = $false
    package011_measurement_launched = $false
    network_activity = $false
    preserved_source_traversal = $false
    fresh_production_spool = $false
    r4b2_launched = $false
} | ConvertTo-Json -Depth 6
