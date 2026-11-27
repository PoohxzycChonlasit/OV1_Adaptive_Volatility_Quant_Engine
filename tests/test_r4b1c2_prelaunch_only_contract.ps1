$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$wrapperPath = Join-Path $root 'tools\market_data\run_r4b1c2_resource_gap.ps1'
$tokens = $null
$parseErrors = $null
$wrapperAst = [System.Management.Automation.Language.Parser]::ParseFile(
    $wrapperPath,
    [ref]$tokens,
    [ref]$parseErrors
)
if ($parseErrors.Count -ne 0) { throw "Production wrapper parse failed: $($parseErrors -join '; ')" }
$prelaunchNodes = @($wrapperAst.FindAll({
    param($node)
    if ($node -isnot [System.Management.Automation.Language.IfStatementAst] -or
        $node.Clauses[0].Item1.Extent.Text -cne '$PrelaunchOnly') { return $false }
    return @($node.FindAll({
        param($child)
        $child -is [System.Management.Automation.Language.ReturnStatementAst]
    }, $true)).Count -gt 0
}, $true))
if ($prelaunchNodes.Count -ne 1) { throw "Expected one production PrelaunchOnly branch; found $($prelaunchNodes.Count)." }

$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('ov1-p013-prelaunch-contract-' + [Guid]::NewGuid().ToString('N'))
$outputPath = Join-Path $tempRoot 'measurement-output'
$markerPath = Join-Path $tempRoot 'consumption-marker.json'
$authorizationPath = Join-Path $tempRoot 'authorization.json'
$script:childLaunchSentinel = 'NOT_REACHED'
$script:runtimeEligibilityEvidence = $null
$script:runtimeEligibilityObservations = $null
$script:runEventBaselineCursor = $null
$script:launchHead = 'd' * 40
$script:launchWorktreeClean = $true
$script:heavyConcurrencySetting = '1'
$script:hostMemoryObservation = [pscustomobject]@{
    pagefile_configuration = [pscustomobject]@{ total_bytes = 0 }
    pagefile_usage = [pscustomobject]@{ used_bytes = 0 }
}
$script:hostMemoryDecision = [pscustomobject]@{ state = 'HOST_MEMORY_OK'; commit_headroom_bytes = 1200000000 }
$script:hostGuardDecision = [pscustomobject]@{ state = 'HOST_GUARD_OK' }
$script:backingDeviceBaseline = [pscustomobject]@{
    cursor_record_id = 0
    mapping = [pscustomobject]@{ signature = 'synthetic-signature' }
    baseline_at_utc = '2026-01-01T00:00:00Z'
}
$script:backingDeviceObservation = [pscustomobject]@{
    state = 'BACKING_DEVICE_OK'
    current_mapping = [pscustomobject]@{ signature = 'synthetic-signature'; volumes = @(); devices = @() }
    next_cursor_record_id = 0
    current_oldest_record_id = 0
    current_latest_record_id = 0
    observed_at_utc = '2026-01-01T00:00:01Z'
}

function Get-R4B1C2BackingDeviceStabilityPolicy {
    return [pscustomobject]@{ stability_wait_seconds = 0; contract = 'synthetic-only' }
}

$PrelaunchOnly = $true
$AuthorizationReceipt = ''
$packageAuthorizationPath = $authorizationPath
$persistentOneUsePath = $markerPath
$isSuccessorPackage = $false
$artifactPaths = [ordered]@{ heartbeat = (Join-Path $outputPath 'owner-wrapper-heartbeat.json') }
$pathValidation = [pscustomobject]@{
    artifact_path_contract_id = 'ov1.r4b1c2.owner-run-artifact-paths.v1'
    artifact_paths = $artifactPaths
}
$output = $outputPath
$packagePath = Join-Path $tempRoot 'synthetic-package.json'
$packageId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-013'
$PackageSha256 = 'a' * 64
$taskId = 'OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-013-PREPARATION'
$branch = 'task/ov1-001-historical-live-readonly-feasibility'
$head = $script:launchHead
$main = '9daab97bfa9952436a649cceec78319cba2cb8bb'
$codeParent = 'c' * 40
$upstream = '0 1'
$python = 'synthetic-python'
$hostGuardContract = 'ov1.r4b1c2.whole-host-resource-guard.v1'
$sourceMetadata = [pscustomobject]@{
    result = 'PASS_METADATA_ONLY'
    selected_bytes = 2489906215
    payload_bytes_read = 0
}
$package = [pscustomobject]@{
    measurement_authorization_eligibility_reason = 'SYNTHETIC'
    source_identity = '6ae97bf0d0f9284e545cf6b95f3da055eeafb95388a23ae9509f4dddb598a367'
    existing_spool_manifest_sha256 = '3a9a6aee9c3b82966d4b42dffeacf4c191e09fd8c1ccb215361d7c99f79524f5'
    source_session_id = 'synthetic-session'
    source_session_manifest_sha256 = 'b' * 64
    source_session_manifest_file_sha256 = 'e' * 64
    minimum_free_ram_bytes = 1140850688
    minimum_free_disk_before_start_bytes = 100
}
$captureManifest = [pscustomobject]@{ manifest_sha256 = 'f' * 64 }
$sessionManifest = [pscustomobject]@{ manifest_sha256 = 'b' * 64 }
$busy = @()
$availableRam = 2000000000
$freeDisk = 2000000000
$power = [pscustomobject]@{ sleep_disabled = $true }

$branchText = $prelaunchNodes[0].Extent.Text
$harness = [ScriptBlock]::Create(
    $branchText + "`n`$script:childLaunchSentinel = 'REACHED_AFTER_PRELAUNCH_BRANCH'`n"
)
$resultText = & $harness
try { $result = ($resultText | Select-Object -Last 1) | ConvertFrom-Json -ErrorAction Stop }
catch { throw "Production PrelaunchOnly branch did not return its terminal JSON: $_" }

if ($result.PRELAUNCH_VALIDATION -ne 'PASS' -or $result.CHILD_STARTED -ne 'NO' -or
    $result.ARTIFACT_PATH_VALIDATION -ne 'PASS' -or $result.SOURCE_SPOOL_BINDING_PASS -ne $true -or
    $script:childLaunchSentinel -ne 'NOT_REACHED' -or
    (Test-Path -LiteralPath $outputPath) -or (Test-Path -LiteralPath $markerPath) -or
    (Test-Path -LiteralPath $authorizationPath)) {
    throw 'Production PrelaunchOnly branch failed its synthetic nonlaunch boundary.'
}

[pscustomobject]@{
    result = 'PASS'
    production_branch_ast_executed = $true
    prelaunch_validation = $result.PRELAUNCH_VALIDATION
    child_started = $result.CHILD_STARTED
    artifact_path_validation = $result.ARTIFACT_PATH_VALIDATION
    source_spool_binding_pass = $result.SOURCE_SPOOL_BINDING_PASS
    child_launch_sentinel = $script:childLaunchSentinel
    output_created = [bool](Test-Path -LiteralPath $outputPath)
    marker_created = [bool](Test-Path -LiteralPath $markerPath)
    authorization_created = [bool](Test-Path -LiteralPath $authorizationPath)
} | ConvertTo-Json -Depth 5
