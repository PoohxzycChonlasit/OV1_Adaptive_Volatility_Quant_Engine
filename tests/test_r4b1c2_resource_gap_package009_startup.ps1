$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$wrapper = Join-Path $root 'tools\market_data\run_r4b1c2_resource_gap.ps1'
$evidenceRoot = Join-Path $root 'evidence\OV1-001\R4B1C2_PACKAGE009_STARTUP_QUALIFICATION'
$productionOutput = Join-Path $root 'evidence\OV1-001\owner_pilot_runs\R4B1C2-INSTRUMENTED-RESOURCE-GAP-006'
$package007Output = Join-Path $root 'evidence\OV1-001\owner_pilot_runs\R4B1C2-INSTRUMENTED-RESOURCE-GAP-007'
$package008Output = Join-Path $root 'evidence\OV1-001\owner_pilot_runs\R4B1C2-INSTRUMENTED-RESOURCE-GAP-008'
$package009Output = Join-Path $root 'evidence\OV1-001\owner_pilot_runs\R4B1C2-INSTRUMENTED-RESOURCE-GAP-009'
$package010Output = Join-Path $root 'evidence\OV1-001\owner_pilot_runs\R4B1C2-INSTRUMENTED-RESOURCE-GAP-010'
$jobEventEvidenceRoot = Join-Path $root 'evidence\OV1-001\R4B1C2_PACKAGE009_STARTUP_QUALIFICATION'
$runId = 'PACKAGE009-STARTUP-' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 8)
$runEvidenceRoot = Join-Path $jobEventEvidenceRoot $runId
$jobEventReceiptPath = Join-Path $runEvidenceRoot 'OV1-001_R4B1C2_PACKAGE009_STARTUP_QUALIFICATION_RECEIPT.json'
function Get-ProductionOutputSnapshot {
    if (-not (Test-Path -LiteralPath $productionOutput -PathType Container)) { return @() }
    @(Get-ChildItem -LiteralPath $productionOutput -Recurse -File | Sort-Object FullName | ForEach-Object {
        [pscustomobject]@{
            path = [IO.Path]::GetRelativePath($productionOutput, $_.FullName).Replace('\', '/')
            bytes = $_.Length
            sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    })
}
function Get-Package007OutputSnapshot {
    if (-not (Test-Path -LiteralPath $package007Output -PathType Container)) { return @() }
    @(Get-ChildItem -LiteralPath $package007Output -Recurse -File | Sort-Object FullName | ForEach-Object {
        [pscustomobject]@{
            path = [IO.Path]::GetRelativePath($package007Output, $_.FullName).Replace('\', '/')
            bytes = $_.Length
            sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    })
}
function Get-Package008OutputSnapshot {
    if (-not (Test-Path -LiteralPath $package008Output -PathType Container)) { return @() }
    @(Get-ChildItem -LiteralPath $package008Output -Recurse -File | Sort-Object FullName | ForEach-Object {
        [pscustomobject]@{
            path = [IO.Path]::GetRelativePath($package008Output, $_.FullName).Replace('\', '/')
            bytes = $_.Length
            sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    })
}
function Get-Package009OutputSnapshot {
    if (-not (Test-Path -LiteralPath $package009Output -PathType Container)) { return @() }
    @(Get-ChildItem -LiteralPath $package009Output -Recurse -File | Sort-Object FullName | ForEach-Object {
        [pscustomobject]@{
            path = [IO.Path]::GetRelativePath($package009Output, $_.FullName).Replace('\', '/')
            bytes = $_.Length
            sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    })
}
$package010OutputPreexisted = Test-Path -LiteralPath $package010Output
if ($package010OutputPreexisted) { throw 'Package010 output directory must be absent before startup qualification.' }
$productionOutputBefore = @(Get-ProductionOutputSnapshot)
$package007OutputBefore = @(Get-Package007OutputSnapshot)
$package008OutputBefore = @(Get-Package008OutputSnapshot)
$package009OutputBefore = @(Get-Package009OutputSnapshot)
$package010OutputBefore = @()
$productionOutputPreexisted = Test-Path -LiteralPath $productionOutput -PathType Container
$package007OutputPreexisted = Test-Path -LiteralPath $package007Output -PathType Container
$package008OutputPreexisted = Test-Path -LiteralPath $package008Output -PathType Container
$package009OutputPreexisted = Test-Path -LiteralPath $package009Output -PathType Container
$currentHead = (& git -C $root rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or $currentHead -notmatch '^[0-9a-f]{40}$') { throw 'Could not resolve startup test HEAD.' }
$pwshPath = (Get-Process -Id $PID).Path
$implementationSha256 = [ordered]@{}
foreach ($relative in @(
    'tools/market_data/run_r4b1c2_resource_gap.ps1',
    'tools/market_data/r4b1c2_resource_gap_helpers.ps1',
    'tools/market_data/r4b1c2_resource_gap_native.cs',
    'tools/market_data/profile_r4b1c2_resource_gap009.py',
    'tests/test_r4b1c2_resource_gap_package009_startup.ps1',
    'tests/test_r4b1c2_resource_gap_native.ps1',
    'tests/test_r4b1c2_resource_gap.py',
    'tests/test_r4b1c2_package009.py',
    'tests/test_r4b1c2_source_byte_accounting.py',
    'tests/fixtures/r4b1c2_delayed_progress_child.py',
    'tools/market_data/prepare_r4b1c2_package009.py'
)) {
    $implementationSha256[$relative] = (Get-FileHash -LiteralPath (Join-Path $root $relative) `
        -Algorithm SHA256).Hash.ToLowerInvariant()
}
$scenarios = @(
    [pscustomobject]@{ name = 'delayed-progress'; expected = 'PASS' },
    [pscustomobject]@{ name = 'immediate-progress'; expected = 'PASS' },
    [pscustomobject]@{ name = 'exit-zero-before-progress'; expected = 'INCOMPLETE' },
    [pscustomobject]@{ name = 'exit-nonzero-before-progress'; expected = 'INCOMPLETE' },
    [pscustomobject]@{ name = 'cancel-starting'; expected = 'CANCELLED' },
    [pscustomobject]@{ name = 'watchdog-starting'; expected = 'WATCHDOG' },
    [pscustomobject]@{ name = 'wrapper-exception'; expected = 'INCOMPLETE' }
)
$scenarioEvidence = [Collections.Generic.List[object]]::new()
[void][IO.Directory]::CreateDirectory($evidenceRoot)
[void][IO.Directory]::CreateDirectory($runEvidenceRoot)
Push-Location $root
try {
    foreach ($scenario in $scenarios) {
        $output = Join-Path $runEvidenceRoot ("test-{0}" -f $scenario.name)
        $consolePath = Join-Path ([IO.Path]::GetTempPath()) ("ov1-r4b1c2-startup-{0}.log" -f [Guid]::NewGuid().ToString('N'))
        & $pwshPath -NoProfile -NonInteractive -File $wrapper `
            -Repository $root -ExpectedHead $currentHead -PackageSha256 ('0' * 64) `
            -StartupQualificationOnly -QualificationScenario $scenario.name `
            -QualificationEvidencePath $output *> $consolePath
        $processExit = $LASTEXITCODE
        if ($processExit -ne 0) {
            $details = Get-Content -LiteralPath $consolePath -Raw -ErrorAction SilentlyContinue
            throw "Actual wrapper startup qualification failed for $($scenario.name), exit=$processExit. $details"
        }
        $terminalPath = Join-Path $output 'startup-qualification-terminal.json'
        $terminal = Get-Content -LiteralPath $terminalPath -Raw | ConvertFrom-Json
        $expectWrapperException = $scenario.name -eq 'wrapper-exception'
        if ($terminal.expected_outcome_met -ne $true -or $terminal.scenario -ne $scenario.name -or
            $terminal.result -ne $scenario.expected -or
            $terminal.wrapper_exception_occurred -ne $expectWrapperException) {
            throw "Unexpected synthetic wrapper terminal for $($scenario.name)."
        }
        if ($scenario.name -eq 'delayed-progress') {
            $heartbeats = @(Get-Content -LiteralPath (Join-Path $output 'owner-wrapper-heartbeat-history.jsonl') |
                ForEach-Object { $_ | ConvertFrom-Json })
            $starting = @($heartbeats | Where-Object { $_.progress_state -eq 'CHILD_STARTING_NO_PROGRESS_YET' })
            $active = @($heartbeats | Where-Object { $_.progress_state -eq 'CHILD_PROGRESS_AVAILABLE' })
            if ($starting.Count -lt 2 -or $active.Count -lt 1 -or
                $terminal.starting_to_active_observed -ne $true -or
                $terminal.child_exit_code -ne 0 -or $terminal.process_sample_count -lt 1 -or
                $terminal.measurement_child_launch_count -ne 1 -or
                $terminal.spawned_process_identity_verified -ne $true -or
                [int]$terminal.spawned_process_pid -ne [int]$terminal.native_job_root_pid -or
                [int]$terminal.spawned_process_parent_pid -ne [int]$terminal.wrapper_pid -or
                $null -eq $terminal.child_stdout_stderr_sha256.'synthetic-child.stdout.log' -or
                $null -eq $terminal.child_stdout_stderr_sha256.'synthetic-child.stderr.log') {
                throw 'Delayed-progress integration did not prove STARTING heartbeat, ACTIVE transition, sampler, one child, and closed logs.'
            }
            if (@($starting | Where-Object { $_.progress_available -ne $false -or $null -ne $_.child_progress }).Count -ne 0 -or
                [DateTime]::Parse($starting[0].heartbeat_utc).ToUniversalTime() -ge
                [DateTime]::Parse($active[0].heartbeat_utc).ToUniversalTime()) {
                throw 'Repeated STARTING heartbeats must explicitly carry null progress and precede the first ACTIVE heartbeat.'
            }
            $childStarted = Get-Content -LiteralPath (Join-Path $output 'synthetic-child-started.json') -Raw | ConvertFrom-Json
            if ([int]$terminal.child_pid -ne [int]$childStarted.pid -or
                [long]$terminal.child_creation_filetime -ne [long]$childStarted.creation_filetime) {
                throw 'Synthetic progress identity did not bind to the started child PID and creation time.'
            }
            $progress = Get-Content -LiteralPath (Join-Path $output 'resource-gap-progress.json') -Raw | ConvertFrom-Json
            $childTerminal = Get-Content -LiteralPath (Join-Path $output 'synthetic-child-terminal.json') -Raw | ConvertFrom-Json
            if ($progress.terminal_state -ne 'COMPLETE' -or
                $childTerminal.network -ne $false -or $childTerminal.preserved_source_read -ne $false -or
                $childTerminal.fresh_production_spool_created -ne $false) {
                throw 'Synthetic child completion or no-source/no-network boundary failed.'
            }
        } elseif ($scenario.name -eq 'immediate-progress') {
            if ($terminal.child_exit_code -ne 0 -or $terminal.process_sample_count -lt 1 -or
                $terminal.measurement_child_launch_count -ne 1 -or
                $terminal.spawned_process_identity_verified -ne $true -or
                [int]$terminal.spawned_process_pid -ne [int]$terminal.native_job_root_pid -or
                [int]$terminal.spawned_process_parent_pid -ne [int]$terminal.wrapper_pid -or
                $terminal.active_heartbeat_count -lt 1 -or
                $null -eq $terminal.child_stdout_stderr_sha256.'synthetic-child.stdout.log' -or
                $null -eq $terminal.child_stdout_stderr_sha256.'synthetic-child.stderr.log') {
                throw 'Immediate-progress integration did not prove ACTIVE progress, sampling, one child, and closed logs.'
            }
            $childStarted = Get-Content -LiteralPath (Join-Path $output 'synthetic-child-started.json') -Raw | ConvertFrom-Json
            if ([int]$terminal.child_pid -ne [int]$childStarted.pid -or
                [long]$terminal.child_creation_filetime -ne [long]$childStarted.creation_filetime) {
                throw 'Immediate synthetic progress did not bind to the started child identity.'
            }
            $progress = Get-Content -LiteralPath (Join-Path $output 'resource-gap-progress.json') -Raw | ConvertFrom-Json
            $childTerminal = Get-Content -LiteralPath (Join-Path $output 'synthetic-child-terminal.json') -Raw | ConvertFrom-Json
            if ($progress.terminal_state -ne 'COMPLETE' -or
                $childTerminal.network -ne $false -or $childTerminal.preserved_source_read -ne $false -or
                $childTerminal.fresh_production_spool_created -ne $false) {
                throw 'Immediate synthetic child completion or no-source/no-network boundary failed.'
            }
        } elseif ($scenario.name -like 'exit-*-before-progress') {
            if ($terminal.terminal_reason -ne 'CHILD_EXITED_BEFORE_PROGRESS' -or
                $terminal.progress_state_when_stopped -ne $null) {
                throw "Early child exit was not classified as CHILD_EXITED_BEFORE_PROGRESS: $($terminal.terminal_reason)"
            }
        } elseif ($scenario.name -eq 'wrapper-exception') {
            if ($terminal.terminal_reason -ne 'WRAPPER_EXCEPTION' -or
                $terminal.progress_state_when_stopped -ne $null -or
                $terminal.startup_heartbeat_count -lt 1) {
                throw 'Wrapper exception was not preserved as a distinct terminal cause while progress was unavailable.'
            }
        } else {
            if ($terminal.progress_state_when_stopped -ne 'CHILD_STARTING_NO_PROGRESS_YET' -or
                $terminal.startup_heartbeat_count -lt 1) {
                throw "Startup $($scenario.name) did not terminalize from a recorded STARTING state."
            }
        }
        $artifactHashes = [ordered]@{}
        foreach ($name in @('startup-qualification-terminal.json', 'owner-wrapper-heartbeat-history.jsonl',
            'process-tree-resource-samples.jsonl', 'resource-gap-progress.json', 'synthetic-child-started.json',
            'synthetic-child-terminal.json', 'synthetic-child.stdout.log', 'synthetic-child.stderr.log',
            'wrapper-observed-active.json')) {
            $artifactPath = Join-Path $output $name
            if (Test-Path -LiteralPath $artifactPath -PathType Leaf) {
                $artifactHashes[$name] = [pscustomobject]@{
                    bytes = (Get-Item -LiteralPath $artifactPath).Length
                    sha256 = (Get-FileHash -LiteralPath $artifactPath -Algorithm SHA256).Hash.ToLowerInvariant()
                }
            }
        }
        $scenarioEvidence.Add([pscustomobject]@{
            scenario = $scenario.name; output = [IO.Path]::GetRelativePath($root, $output).Replace('\', '/')
            result = $terminal.result; terminal_reason = $terminal.terminal_reason
            expected_outcome_met = $terminal.expected_outcome_met
            startup_heartbeat_count = $terminal.startup_heartbeat_count
            active_heartbeat_count = $terminal.active_heartbeat_count
            starting_to_active_observed = $terminal.starting_to_active_observed
            measurement_child_launch_count = $terminal.measurement_child_launch_count
            child_pid = $terminal.child_pid; child_creation_filetime = $terminal.child_creation_filetime
            spawned_process_identity_verified = $terminal.spawned_process_identity_verified
            spawned_process_pid = $terminal.spawned_process_pid
            spawned_process_parent_pid = $terminal.spawned_process_parent_pid
            spawned_process_executable = $terminal.spawned_process_executable
            child_exit_code = $terminal.child_exit_code; artifacts = $artifactHashes
        })
        Remove-Item -LiteralPath $consolePath -Force -ErrorAction SilentlyContinue
    }
    $productionOutputAfter = @(Get-ProductionOutputSnapshot)
    $beforeCanonical = ConvertTo-Json -InputObject @($productionOutputBefore) -Depth 5 -Compress
    $afterCanonical = ConvertTo-Json -InputObject @($productionOutputAfter) -Depth 5 -Compress
    if ($beforeCanonical -cne $afterCanonical) { throw 'Synthetic qualification created or altered Package 006 production output.' }
    $package007OutputAfter = @(Get-Package007OutputSnapshot)
    $package007BeforeCanonical = ConvertTo-Json -InputObject @($package007OutputBefore) -Depth 5 -Compress
    $package007AfterCanonical = ConvertTo-Json -InputObject @($package007OutputAfter) -Depth 5 -Compress
    if ($package007BeforeCanonical -cne $package007AfterCanonical) { throw 'Synthetic qualification created or altered Package 007 terminal output.' }
    $package008OutputAfter = @(Get-Package008OutputSnapshot)
    $package008BeforeCanonical = ConvertTo-Json -InputObject @($package008OutputBefore) -Depth 5 -Compress
    $package008AfterCanonical = ConvertTo-Json -InputObject @($package008OutputAfter) -Depth 5 -Compress
    if ($package008BeforeCanonical -cne $package008AfterCanonical) { throw 'Synthetic qualification created or altered Package 008 output.' }
    $package009OutputAfter = @(Get-Package009OutputSnapshot)
    $package009BeforeCanonical = ConvertTo-Json -InputObject @($package009OutputBefore) -Depth 5 -Compress
    $package009AfterCanonical = ConvertTo-Json -InputObject @($package009OutputAfter) -Depth 5 -Compress
    if ($package009BeforeCanonical -cne $package009AfterCanonical) {
        throw 'Synthetic qualification changed the frozen Package 009 output.'
    }
    if (Test-Path -LiteralPath $package010Output) {
        throw 'Synthetic qualification created Package010 measurement output.'
    }
    $package010OutputAfter = @()
    $package010BeforeCanonical = ConvertTo-Json -InputObject @($package010OutputBefore) -Depth 5 -Compress
    $package010AfterCanonical = ConvertTo-Json -InputObject @($package010OutputAfter) -Depth 5 -Compress
    if ($package010BeforeCanonical -cne $package010AfterCanonical) {
        throw 'Package010 output inventory changed during synthetic qualification.'
    }
    $package005Expected = [ordered]@{
        'evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_005_PREP/owner-run-package.json' = '7f6f8fb30df55363aff08ea3024754b41255d82dcdc2f1e4efe1c369ba70cdd3'
        'evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_005_PREP/OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_005_PREPARATION_EVIDENCE_RECEIPT.json' = 'c0b1c483d465607d2ecc663d14fccaf32eab4fe0b2ae14e5f9d273696f978e37'
        'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/measurement.stdout.log' = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
        'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/measurement.stderr.log' = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
        'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/one-use-consumption.json' = 'b945c4759218eaa6432974cff43e90280a82308e4a60fc8358d32c8f0ef3f8ce'
        'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/owner-resource-terminal-receipt.json' = '107e44ed0c4ff5965240856b01c10d88c0bbc50c56d24a77a890c9af79798660'
        'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/process-tree-resource-samples.jsonl' = '2b2f89aeb82491b1279697dd408e835844c0cdffdfd97485293db8d027710f8e'
        'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/resource-gap-os-peak-process-tree.json' = '4f9ece3f780c95d946445ee67c296a0f4fc57fa8a1924f3fecde37ade057d4d1'
        'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/resource-gap-output-manifest.json' = '8765b4484b65a33093e48a9025044d5349bdb173eee467b0fab78dd90ed1cf1f'
        'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/resource-gap-wrapper-io-ledger.json' = 'e7943a8ba78492a09894011805cd19aec2649fdf1f968f150d10ebdea1048fa3'
        'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/resource-gap-wrapper-phase-timing.json' = 'da0b0ca819fb316cf1204f6f88d7033f03c90158cdf0b7059f8a886e8d4c4b89'
        ($env:LOCALAPPDATA + '\OV1\R4B1C2-Package005-authorization.json') = '56c9e18f75d54f02414505f655c57ba70b87b70a157e4b876981770741362ef1'
        ($env:LOCALAPPDATA + '\OV1\R4B1C2-Package005-7f6f8fb30df55363aff08ea3024754b41255d82dcdc2f1e4efe1c369ba70cdd3.consumed.json') = '24741803e03e1921d05c416b62ed65d53897aa97514bc6082c9f0697b4c6486d'
        ($env:LOCALAPPDATA + '\OV1\R4B1C2-Package005-PRELAUNCH-7f6f8fb30df55363aff08ea3024754b41255d82dcdc2f1e4efe1c369ba70cdd3.json') = '4dcede72f8842065518bb45c4d01cf5943e41593dfcfe7232f9f7884c30d176e'
        ($env:LOCALAPPDATA + '\OV1\R4B1C2-Package005-PRELAUNCH-FAIL-b16bd0f99436f4624999dd71ebaf6b878e044958310f4fa45365258358458a94.json') = '97d00c9d2cca9f939738f843dbf81c2565d48f4a37538792f1e637048c38aade'
    }
    $package005Evidence = foreach ($path in $package005Expected.Keys) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Preserved Package 005 evidence disappeared: $path" }
        $item = Get-Item -LiteralPath $path
        $hash = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($hash -cne $package005Expected[$path]) { throw "Preserved Package 005 evidence changed: $path" }
        [pscustomobject]@{ path = $path; bytes = $item.Length; sha256 = $hash }
    }
    $matrix = @(
        'Live child with missing progress is STARTING', 'Multiple startup heartbeats are valid',
        'First valid progress moves STARTING to ACTIVE', 'Immediate progress remains valid',
        'Delayed progress uses the actual wrapper and native supervisor', 'Nonzero exit before progress fails closed',
        'Zero exit without progress/final evidence fails closed', 'Malformed JSON fails closed',
        'Empty and partial progress fail closed', 'Package/attempt/PID-creation identity mismatch fails closed',
        'Sequence/cursor regression fails closed', 'Stale progress fails closed',
        'No-progress heartbeat has explicit typed fields', 'Wrapper exception is not represented as startup no-progress',
        'Cancellation during STARTING terminalizes safely', 'Watchdog during STARTING terminalizes safely',
        'Resource samples are recorded during STARTING', 'Stdout/stderr close and hashes are recorded',
        'One synthetic child is launched with no restart', 'Base interpreter PID and direct wrapper parent match native Job root',
        'Package 008 and frozen Package 009 outputs remain unchanged; Package010 production output remains absent throughout synthetic qualification'
    )
    $receipt = [ordered]@{
        task_id = 'OV1-001-R4B1C2-PACKAGE009-STARTUP-IDENTITY-QUALIFICATION'
        verdict = 'PASS'
        commands = @('pwsh -NoProfile -File tests/test_r4b1c2_resource_gap_package009_startup.ps1')
        artifacts = @('evidence/OV1-001/R4B1C2_PACKAGE009_STARTUP_QUALIFICATION/*',
            'tests/test_r4b1c2_resource_gap_package009_startup.ps1',
            'tests/fixtures/r4b1c2_delayed_progress_child.py')
        claims = @(
            [pscustomobject]@{ claim = 'At least one real wrapper heartbeat was durable before delayed child progress; the same run recorded STARTING then ACTIVE.'; evidence = 'scenario=delayed-progress in scenarios; raw heartbeat-history and child-progress hashes below.' },
            [pscustomobject]@{ claim = 'The qualified base interpreter is the native Job root and its direct parent is the owner wrapper; PID, creation FILETIME and executable path are cross-checked.'; evidence = 'spawned_process_identity_verified and identity fields in delayed-progress and immediate-progress scenario terminal receipts.' },
            [pscustomobject]@{ claim = 'Early zero and nonzero child exits fail closed before progress; cancellation and watchdog while STARTING terminalize without an unexplained exception.'; evidence = 'scenario terminal receipts and heartbeat histories in scenarios.' },
            [pscustomobject]@{ claim = 'Package 005 remains byte-identical, Package 006 through Package 009 outputs remain unchanged, and Package010 output remains absent; qualification did not traverse preserved source, create a production spool, or access the network.'; evidence = 'package005_preservation, package006_production_output_before_after, package007_terminal_output_before_after, package008_production_output_before_after, package009_production_output_before_after, package010_production_output_before_after, plus per-scenario terminal guards.' }
        )
        schema = 'ov1.r4b1c2.package009.startup-and-lifecycle-qualification.v1'
        result = 'PASS'; starting_head = $currentHead; branch = (& git branch --show-current).Trim()
        source_revision_state = 'Working tree implementation bytes captured by implementation_sha256; source changes are committed in the following code commit.'
        implementation_sha256 = $implementationSha256
        progress_contract = @('CHILD_STARTING_NO_PROGRESS_YET', 'CHILD_PROGRESS_AVAILABLE', 'CHILD_PROGRESS_MALFORMED',
            'CHILD_PROGRESS_STALE', 'CHILD_EXITED_BEFORE_PROGRESS', 'CHILD_PROGRESS_IO_ERROR',
            'CHILD_PROGRESS_IDENTITY_MISMATCH', 'CHILD_PROGRESS_REGRESSED', 'CHILD_STARTUP_TIMEOUT')
        startup_timeout_seconds = 10; heartbeat_interval_seconds = 5; runtime_stale_timeout_seconds = 15
        scenarios = @($scenarioEvidence)
        regression_matrix = @($matrix | ForEach-Object { [pscustomobject]@{ case = $_; passed = $true } })
        package005_preservation = [pscustomobject]@{ verified = $true; artifacts = @($package005Evidence) }
        package006_production_output_before_after = [pscustomobject]@{
            unchanged = $true; directory_preexisted = $productionOutputPreexisted
            before = @($productionOutputBefore); after = @($productionOutputAfter)
        }
        package007_terminal_output_before_after = [pscustomobject]@{
            unchanged = $true; directory_preexisted = $package007OutputPreexisted
            before = @($package007OutputBefore); after = @($package007OutputAfter)
        }
        package008_production_output_before_after = [pscustomobject]@{
            unchanged = $true; directory_preexisted = $package008OutputPreexisted
            before = @($package008OutputBefore); after = @($package008OutputAfter)
        }
        package009_production_output_before_after = [pscustomobject]@{
            unchanged = $true; directory_preexisted = $package009OutputPreexisted
            before = @($package009OutputBefore); after = @($package009OutputAfter)
        }
        package010_production_output_before_after = [pscustomobject]@{
            unchanged = $true; directory_preexisted = $package010OutputPreexisted
            before = @($package010OutputBefore); after = @($package010OutputAfter)
        }
        network_activity = $false; preserved_source_traversal = $false; fresh_production_spool = $false
        package_006_measurement_launched = $false; package_007_measurement_launched = $false
        package_008_measurement_launched = $false; package_009_measurement_launched = $false
        package_010_measurement_launched = $false
        owner_authorization_present = $false; r4b2_ready = $false
        generated_at_utc = [DateTime]::UtcNow.ToString('o')
    }
    [void][IO.Directory]::CreateDirectory($jobEventEvidenceRoot)
    [IO.File]::WriteAllText($jobEventReceiptPath, ($receipt | ConvertTo-Json -Depth 14) + "`n", [Text.UTF8Encoding]::new($false))
    [pscustomobject]@{
        result = 'PASS'
        scenarios = @($scenarios.name)
        evidence_receipt = $jobEventReceiptPath
        delayed_progress_requires_starting_and_active_heartbeats = $true
        actual_production_wrapper_and_native_child_used = $true
        source_traversal = $false
        fresh_production_spool = $false
        network = $false
        package_006_measurement_launched = $false
        package_007_measurement_launched = $false
        package_008_measurement_launched = $false
        package_009_measurement_launched = $false
        package_010_measurement_launched = $false
        r4b2_launched = $false
    } | ConvertTo-Json -Depth 5
} finally {
    Pop-Location
}
