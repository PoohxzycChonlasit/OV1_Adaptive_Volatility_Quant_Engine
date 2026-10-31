$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$wrapper = Join-Path $root 'tools\market_data\run_r4b1c2_resource_gap.ps1'
$venvPython = Join-Path $root '.venv\Scripts\python.exe'
$startingHead = '7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4'
$evidenceRoot = Join-Path $root 'evidence\OV1-001\R4B1C2_PACKAGE013_STARTUP_QUALIFICATION'
$p13PackageDir = Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_013_PREP'
$p13Package = Join-Path $p13PackageDir 'owner-run-package.json'
$p13Output = Join-Path $root 'evidence\OV1-001\owner_pilot_runs\R4B1C2-INSTRUMENTED-RESOURCE-GAP-013'
$p12Output = Join-Path $root 'evidence\OV1-001\owner_pilot_runs\R4B1C2-INSTRUMENTED-RESOURCE-GAP-012'
$localEvidenceRoot = Join-Path $env:LOCALAPPDATA 'OV1'
$p12Authorization = Join-Path $localEvidenceRoot 'R4B1C2-Package012-authorization.json'
$p12Marker = Join-Path $localEvidenceRoot 'R4B1C2-Package012-142ace4d589a0e1fcb8e69c0e13b691f17ada265b61cf90a920cf7720505f7cf.consumed.json'
$scenarioDefinitions = @(
    [pscustomobject]@{ name = 'delayed-progress'; expected = 'PASS' },
    [pscustomobject]@{ name = 'immediate-progress'; expected = 'PASS' },
    [pscustomobject]@{ name = 'exit-zero-before-progress'; expected = 'INCOMPLETE' },
    [pscustomobject]@{ name = 'exit-nonzero-before-progress'; expected = 'INCOMPLETE' },
    [pscustomobject]@{ name = 'cancel-starting'; expected = 'CANCELLED' },
    [pscustomobject]@{ name = 'watchdog-starting'; expected = 'WATCHDOG' },
    [pscustomobject]@{ name = 'wrapper-exception'; expected = 'INCOMPLETE' }
)

function Get-HashSnapshot {
    param([string[]]$Paths)
    $snapshot = [ordered]@{}
    foreach ($path in $Paths) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing frozen file: $path" }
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
            $hashes[$name] = [pscustomobject]@{
                bytes = [long](Get-Item -LiteralPath $path).Length
                sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
            }
        }
    }
    return $hashes
}

if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) { throw 'Pinned venv Python is unavailable.' }
if (-not (Test-Path -LiteralPath $localEvidenceRoot -PathType Container)) { throw 'External OV1 evidence directory is unavailable.' }
if ((Test-Path -LiteralPath $p13PackageDir) -or (Test-Path -LiteralPath $p13Output) -or
    @(Get-ChildItem -LiteralPath $localEvidenceRoot -Force | Where-Object { $_.Name -like 'R4B1C2-Package013-*' }).Count -ne 0) {
    throw 'Package013 package, output, authorization, marker, or external prelaunch evidence already exists.'
}
if ((Test-Path -LiteralPath $p12Output) -or (Test-Path -LiteralPath $p12Authorization) -or
    (Test-Path -LiteralPath $p12Marker)) {
    throw 'Package012 failed-prelaunch output, authorization, or consumption state changed.'
}

$frozenPaths = @(
    (Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREP\owner-run-package.json'),
    (Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREP\OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREPARATION_EVIDENCE_RECEIPT.json'),
    (Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREP\owner-run-package.json'),
    (Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREP\OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREPARATION_EVIDENCE_RECEIPT.json'),
    (Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_011_PREP\owner-run-package.json'),
    (Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_011_PREP\OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_011_PREPARATION_EVIDENCE_RECEIPT.json'),
    (Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_012_PREP\owner-run-package.json'),
    (Join-Path $root 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_012_PREP\OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_012_PREPARATION_EVIDENCE_RECEIPT.json')
)
$frozenBefore = Get-HashSnapshot -Paths $frozenPaths
$p12ExternalPaths = @(
    (Join-Path $localEvidenceRoot 'R4B1C2-Package012-PRELAUNCH-7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4.json'),
    (Join-Path $localEvidenceRoot 'R4B1C2-Package012-PRELAUNCH-7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4-adjudication.json'),
    (Join-Path $localEvidenceRoot 'R4B1C2-Package012-PRELAUNCH-7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4.stdout.log'),
    (Join-Path $localEvidenceRoot 'R4B1C2-Package012-PRELAUNCH-7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4.stderr.log')
)
$p12ExternalBefore = [ordered]@{}
foreach ($path in $p12ExternalPaths) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing immutable Package012 external evidence: $path" }
    $p12ExternalBefore[[IO.Path]::GetFileName($path)] = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
}
if ($p12ExternalBefore['R4B1C2-Package012-PRELAUNCH-7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4.json'] -cne '0bedb8790f1363d07e53690afacb8d24bd8e730e7e7c6453f7ac348c2f828f33' -or
    $p12ExternalBefore['R4B1C2-Package012-PRELAUNCH-7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4-adjudication.json'] -cne '14a7f75f7bd2a666c1b7968c17ffbbeabd66a1d2851129a6e2e016b9955603bd' -or
    $p12ExternalBefore['R4B1C2-Package012-PRELAUNCH-7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4.stdout.log'] -cne '565ba8d97819331c836159da6a85a4a6a1293caee3708de7af0cf0e0d8835509' -or
    $p12ExternalBefore['R4B1C2-Package012-PRELAUNCH-7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4.stderr.log'] -cne 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855') {
    throw 'Package012 external failed-prelaunch evidence does not match its frozen hashes.'
}
$currentHead = (& git -C $root rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0) { throw 'Package013 startup qualification could not read HEAD.' }
$currentParent = (& git -C $root rev-parse "$currentHead^" 2>$null).Trim()
if ($LASTEXITCODE -ne 0 -or ($currentHead -cne $startingHead -and $currentParent -cne $startingHead)) {
    throw 'Package013 startup qualification must run at the starting HEAD or its direct implementation child.'
}
$qualificationWorktreeStatus = @(& git -C $root status --porcelain=v1 --untracked-files=all)
if ($LASTEXITCODE -ne 0) { throw 'Package013 startup qualification could not read worktree status.' }
$branch = (& git -C $root branch --show-current).Trim()
if ($LASTEXITCODE -ne 0 -or $branch -cne 'task/ov1-001-historical-live-readonly-feasibility') {
    throw 'Package013 startup qualification is on the wrong branch.'
}
$pathsJson = & $venvPython -c "import json; from tools.market_data.profile_r4b1c2_resource_gap009 import PACKAGE013_REQUIRED_CODE_PATHS; print(json.dumps(sorted(PACKAGE013_REQUIRED_CODE_PATHS)))"
if ($LASTEXITCODE -ne 0) { throw 'Could not load the Package013 executable code-pin set.' }
$implementationPaths = @($pathsJson -join "`n" | ConvertFrom-Json)
if ($implementationPaths.Count -eq 0 -or $implementationPaths -notcontains 'tests/test_r4b1c2_package013_startup.ps1') {
    throw 'Package013 startup test is not included in its executable code-pin set.'
}
$requiredP013Paths = @(
    'tools/market_data/r4b1c2_artifact_paths.py',
    'tests/test_r4b1c2_artifact_paths.py',
    'tests/test_r4b1c2_package012_artifact_mismatch_reproduction.ps1',
    'tests/test_r4b1c2_package013.py',
    'tests/test_r4b1c2_prelaunch_only_contract.ps1',
    'tools/market_data/prepare_r4b1c2_package013.py'
)
foreach ($requiredPath in $requiredP013Paths) {
    if ($implementationPaths -notcontains $requiredPath) {
        throw "Package013 executable code-pin set omits required repair path: $requiredPath"
    }
}
$implementationSha256 = [ordered]@{}
foreach ($relative in $implementationPaths) {
    $path = Join-Path $root ([string]$relative).Replace('/', '\')
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Pinned implementation file is missing: $relative" }
    $implementationSha256[[string]$relative] = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
}

$runId = 'PACKAGE013-STARTUP-' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 8)
$runRoot = Join-Path $evidenceRoot $runId
[void][IO.Directory]::CreateDirectory($runRoot)
$pwshPath = (Get-Process -Id $PID).Path
$scenarioEvidence = [Collections.Generic.List[object]]::new()
Push-Location $root
try {
    foreach ($scenario in $scenarioDefinitions) {
        $output = Join-Path $runRoot ("test-{0}" -f $scenario.name)
        $consolePath = Join-Path ([IO.Path]::GetTempPath()) ("ov1-package013-startup-{0}.log" -f [Guid]::NewGuid().ToString('N'))
        & $pwshPath -NoProfile -NonInteractive -File $wrapper `
            -Repository $root -ExpectedHead $currentHead -PackageSha256 ('0' * 64) `
            -StartupQualificationOnly -QualificationScenario $scenario.name `
            -QualificationEvidencePath $output *> $consolePath
        $processExit = $LASTEXITCODE
        if ($processExit -ne 0) {
            $details = Get-Content -LiteralPath $consolePath -Raw -ErrorAction SilentlyContinue
            throw "Package013 synthetic wrapper scenario failed: $($scenario.name), exit=$processExit. $details"
        }
        $terminal = Get-Content -LiteralPath (Join-Path $output 'startup-qualification-terminal.json') -Raw | ConvertFrom-Json
        $heartbeats = @(Get-Content -LiteralPath (Join-Path $output 'owner-wrapper-heartbeat-history.jsonl') | ForEach-Object { $_ | ConvertFrom-Json })
        $starting = @($heartbeats | Where-Object { $_.progress_state -eq 'CHILD_STARTING_NO_PROGRESS_YET' })
        $active = @($heartbeats | Where-Object { $_.progress_state -eq 'CHILD_PROGRESS_AVAILABLE' })
        if ($terminal.expected_outcome_met -ne $true -or $terminal.scenario -cne $scenario.name -or
            $terminal.result -cne $scenario.expected -or $terminal.measurement_child_launch_count -ne 1 -or
            $terminal.package_009_measurement_launched -ne $false -or
            $terminal.package_010_measurement_launched -ne $false -or
            $terminal.package_011_measurement_launched -ne $false -or
            $terminal.package_012_measurement_launched -ne $false -or
            $terminal.package_013_measurement_launched -ne $false -or
            $terminal.network_activity -ne $false -or $terminal.preserved_source_read -ne $false -or
            $terminal.fresh_production_spool_created -ne $false -or $terminal.r4b2_launched -ne $false) {
            throw "Package013 synthetic startup scenario violated its no-production contract: $($scenario.name)"
        }
        if ($scenario.name -in @('delayed-progress', 'immediate-progress')) {
            if ($terminal.child_exit_code -ne 0 -or $terminal.process_sample_count -lt 1 -or
                $terminal.spawned_process_identity_verified -ne $true -or $active.Count -lt 1 -or
                $terminal.starting_to_active_observed -ne $true) {
                throw "Synthetic process identity or progress evidence is incomplete: $($scenario.name)"
            }
        }
        $scenarioEvidence.Add([pscustomobject]@{
            scenario = $scenario.name
            result = $terminal.result
            terminal_reason = $terminal.terminal_reason
            expected_outcome_met = $terminal.expected_outcome_met
            startup_heartbeat_count = $starting.Count
            active_heartbeat_count = $active.Count
            measurement_child_launch_count = $terminal.measurement_child_launch_count
            child_pid = $terminal.child_pid
            child_exit_code = $terminal.child_exit_code
            spawned_process_identity_verified = $terminal.spawned_process_identity_verified
            artifact_hashes = Get-ArtifactHashes -Directory $output
        })
        Remove-Item -LiteralPath $consolePath -Force -ErrorAction SilentlyContinue
    }
} finally {
    Pop-Location
}

$frozenAfter = Get-HashSnapshot -Paths $frozenPaths
if ((ConvertTo-Json $frozenBefore -Depth 5 -Compress) -cne (ConvertTo-Json $frozenAfter -Depth 5 -Compress)) {
    throw 'Historical Package009–012 package or preparation receipt bytes changed during qualification.'
}
$p12ExternalAfter = [ordered]@{}
foreach ($path in $p12ExternalPaths) {
    $p12ExternalAfter[[IO.Path]::GetFileName($path)] = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
}
if ((ConvertTo-Json $p12ExternalBefore -Compress) -cne (ConvertTo-Json $p12ExternalAfter -Compress)) {
    throw 'Immutable Package012 failed-prelaunch external evidence changed during qualification.'
}
$p12Snapshot = @($frozenAfter.GetEnumerator() | Where-Object { $_.Key -like '*RESOURCE_GAP_012_PREP*' })
if ($p12Snapshot.Count -ne 2 -or
    ($p12Snapshot | Where-Object { $_.Key -like '*owner-run-package.json' }).Value -cne '142ace4d589a0e1fcb8e69c0e13b691f17ada265b61cf90a920cf7720505f7cf' -or
    ($p12Snapshot | Where-Object { $_.Key -like '*PREPARATION_EVIDENCE_RECEIPT.json' }).Value -cne '4f88e44d45f4ab68cb4e4cb55a23f0250e71f2ff38eac01da41aacd1d5457fbb') {
    throw 'Package012 package or preparation receipt differs from its frozen SHA-256.'
}
$p13ExternalArtifacts = @(Get-ChildItem -LiteralPath $localEvidenceRoot -Force | Where-Object { $_.Name -like 'R4B1C2-Package013-*' })
if ((Test-Path -LiteralPath $p13Output) -or (Test-Path -LiteralPath $p13Package) -or $p13ExternalArtifacts.Count -ne 0) {
    throw 'Synthetic qualification created Package013 production output or external authority evidence.'
}
if ((Test-Path -LiteralPath $p12Output) -or (Test-Path -LiteralPath $p12Authorization) -or
    (Test-Path -LiteralPath $p12Marker)) {
    throw 'Synthetic qualification changed Package012 failed-prelaunch output or authority state.'
}
$receipt = [ordered]@{
    task_id = 'OV1-001-R4B1C2-PACKAGE013-STARTUP-QUALIFICATION'
    schema = 'ov1.r4b1c2.package013.startup-qualification.v1'
    result = 'PASS'
    verdict = 'PASS'
    starting_head = $startingHead
    qualification_head = $currentHead
    qualification_worktree_clean = ($qualificationWorktreeStatus.Count -eq 0)
    qualification_worktree_status_count = $qualificationWorktreeStatus.Count
    branch = $branch
    implementation_sha256 = $implementationSha256
    qualified_scenarios = @($scenarioEvidence | ForEach-Object { $_.scenario })
    scenarios = @($scenarioEvidence)
    historical_packages_before_after = [pscustomobject]@{ unchanged = $true; before = $frozenBefore; after = $frozenAfter }
    package_012_external_failure_evidence_before_after = [pscustomobject]@{ unchanged = $true; before = $p12ExternalBefore; after = $p12ExternalAfter }
    package_009_measurement_launched = $false
    package_010_measurement_launched = $false
    package_011_measurement_launched = $false
    package_013_measurement_launched = $false
    package_013_production_output_before_after = [pscustomobject]@{ unchanged = $true; directory_preexisted = $false; before = @(); after = @() }
    package_013_authorization_present = $false
    package_013_external_evidence_present = $false
    package_013_package_prepared = $false
    package_012_failed_output_before_after = [pscustomobject]@{ unchanged = $true; directory_preexisted = $false; before = @(); after = @() }
    package_012_authorization_present = $false
    package_012_consumption_marker_present = $false
    r4b2_launched = $false
    network_activity = $false
    private_api_or_credentials = $false
    orders_or_transfers = $false
    preserved_source_traversal = $false
    fresh_production_spool = $false
    heavy_workload_run = $false
    owner_authorization_present = $false
    generated_at_utc = [DateTime]::UtcNow.ToString('o')
}
$receiptPath = Join-Path $runRoot 'OV1-001_R4B1C2_PACKAGE013_STARTUP_QUALIFICATION_RECEIPT.json'
[IO.File]::WriteAllText($receiptPath, ($receipt | ConvertTo-Json -Depth 20) + "`n", [Text.UTF8Encoding]::new($false))
if (@($scenarioEvidence | Where-Object { $_.expected_outcome_met -ne $true }).Count -ne 0) {
    throw 'At least one Package013 startup qualification scenario failed.'
}
[pscustomobject]@{
    result = 'PASS'
    receipt_path = [IO.Path]::GetRelativePath($root, $receiptPath).Replace('\', '/')
    receipt_sha256 = (Get-FileHash -LiteralPath $receiptPath -Algorithm SHA256).Hash.ToLowerInvariant()
    scenario_count = $scenarioEvidence.Count
    scenarios = @($scenarioEvidence | ForEach-Object { $_.scenario })
    implementation_pin_count = $implementationSha256.Count
    historical_packages_unchanged = $true
    package013_output_and_authority_absent = $true
} | ConvertTo-Json -Depth 8
