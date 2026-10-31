$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$startingHead = '7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4'
$packageRelative = 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_012_PREP\owner-run-package.json'
$packagePath = Join-Path $root $packageRelative
$expectedPackageSha256 = '142ace4d589a0e1fcb8e69c0e13b691f17ada265b61cf90a920cf7720505f7cf'
if ((Get-FileHash -LiteralPath $packagePath -Algorithm SHA256).Hash.ToLowerInvariant() -cne $expectedPackageSha256) {
    throw 'Frozen Package012 bytes differ from the historical identity.'
}
$package = Get-Content -LiteralPath $packagePath -Raw | ConvertFrom-Json
$baselineLines = @(& git -C $root show "${startingHead}:tools/market_data/run_r4b1c2_resource_gap.ps1")
if ($LASTEXITCODE -ne 0) { throw 'Could not read the frozen pre-repair production wrapper from the starting commit.' }
$baselineSource = $baselineLines -join "`n"
$tokens = $null
$parseErrors = $null
$baselineAst = [System.Management.Automation.Language.Parser]::ParseInput(
    $baselineSource,
    [ref]$tokens,
    [ref]$parseErrors
)
if ($parseErrors.Count -ne 0) { throw "Frozen production wrapper parse failed: $($parseErrors -join '; ')" }

$selectionNodes = @($baselineAst.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.IfStatementAst] -and
        @($node.Clauses | Where-Object { $_.Item1.Extent.Text -ceq '$package.package_id -ceq $package011Id' }).Count -eq 1 -and
        @($node.Clauses | Where-Object { $_.Item1.Extent.Text -ceq '$package.package_id -ceq $package012Id' }).Count -eq 1
}, $true))
if ($selectionNodes.Count -ne 1) { throw "Expected one frozen package selector AST; found $($selectionNodes.Count)." }

$Repository = $root
$PackageSha256 = $expectedPackageSha256
$package010Id = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-010'
$package011Id = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-011'
$package012Id = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-012'
$package010Relative = 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREP\owner-run-package.json'
$package011Relative = 'evidence\OV1-001\R4B1C2_INSTRUMENTED_RESOURCE_GAP_011_PREP\owner-run-package.json'
$package012Relative = $packageRelative
$package010TaskId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-010-PREPARATION'
$package011TaskId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-011-PREPARATION'
$package012TaskId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-012-PREPARATION'
$packageRelative = $package010Relative
$packagePath = Join-Path $Repository $packageRelative
$packageAuthorizationPath = Join-Path $env:LOCALAPPDATA 'OV1\R4B1C2-Package010-authorization.json'
$persistentOneUsePath = Join-Path $env:LOCALAPPDATA ("OV1\R4B1C2-Package010-{0}.consumed.json" -f $PackageSha256.ToLowerInvariant())

# Execute only the frozen package selector, expected artifact-map assignment, and validator ASTs.
# The production wrapper, host observers, authorization gate, and child launcher are never run.
Invoke-Expression $selectionNodes[0].Extent.Text
$postSelectionAssignments = @($baselineAst.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.AssignmentStatementAst] -and
        $node.Extent.StartOffset -gt $selectionNodes[0].Extent.EndOffset -and
        $node.Left.Extent.Text -in @('$osPeakPath', '$wrapperIoPath', '$wrapperPhasePath', '$heartbeatHistoryPath')
}, $true) | Sort-Object { $_.Extent.StartOffset })
foreach ($name in @('$osPeakPath', '$wrapperIoPath', '$wrapperPhasePath', '$heartbeatHistoryPath')) {
    $assignment = @($postSelectionAssignments | Where-Object { $_.Left.Extent.Text -ceq $name } | Select-Object -First 1)
    if ($assignment.Count -ne 1) { throw "Missing frozen path assignment AST: $name" }
    Invoke-Expression $assignment[0].Extent.Text
}
$artifactMapAssignments = @($baselineAst.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.AssignmentStatementAst] -and
        $node.Left.Extent.Text -ceq '$expectedArtifactPaths' -and
        $node.Extent.StartOffset -gt $selectionNodes[0].Extent.EndOffset
}, $true))
if ($artifactMapAssignments.Count -ne 1) { throw 'Expected one frozen artifact-map assignment AST.' }
Invoke-Expression $artifactMapAssignments[0].Extent.Text
$validationNodes = @($baselineAst.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.ForEachStatementAst] -and
        $node.Extent.Text.StartsWith('foreach ($entry in $expectedArtifactPaths.GetEnumerator())', [StringComparison]::Ordinal)
}, $true))
if ($validationNodes.Count -ne 1) { throw "Expected one frozen artifact-validation AST; found $($validationNodes.Count)." }
$actualError = $null
try { Invoke-Expression $validationNodes[0].Extent.Text }
catch { $actualError = $_.Exception.Message }

$pinnedHeartbeat = [string]$package.artifact_paths.heartbeat
$wrapperHeartbeat = [string]$expectedArtifactPaths.heartbeat
if ($packageId -cne $package012Id -or
    $output -notlike '*\evidence\OV1\owner_pilot_runs\R4B1C2-INSTRUMENTED-RESOURCE-GAP-012' -or
    $pinnedHeartbeat -notlike '*\evidence\OV1-001\owner_pilot_runs\R4B1C2-INSTRUMENTED-RESOURCE-GAP-012\owner-wrapper-heartbeat.json' -or
    $wrapperHeartbeat -cne (Join-Path $output 'owner-wrapper-heartbeat.json') -or
    $actualError -cne 'Package 010 artifact path differs: heartbeat') {
    throw "Frozen Package012 path-mismatch reproduction failed. error=$actualError pinned=$pinnedHeartbeat expected=$wrapperHeartbeat"
}

[pscustomobject]@{
    result = 'PASS'
    starting_head = $startingHead
    package_id = $package.package_id
    package_sha256 = $expectedPackageSha256
    package_selector_ast_executed = $true
    artifact_map_ast_executed = $true
    artifact_validation_ast_executed = $true
    package_pinned_heartbeat_path = $pinnedHeartbeat
    wrapper_expected_heartbeat_path = $wrapperHeartbeat
    exact_prechange_error = $actualError
    production_wrapper_invoked = $false
    host_or_device_observation_invoked = $false
    child_started = $false
    authorization_or_consumption_created = $false
    measurement_output_created = $false
} | ConvertTo-Json -Depth 5
