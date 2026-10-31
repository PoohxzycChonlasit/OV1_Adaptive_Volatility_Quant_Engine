function Close-R4B1C2SampleWriter {
    param([Parameter(Mandatory = $true)][ref]$Writer)

    $activeWriter = $Writer.Value
    if ($null -eq $activeWriter) { return }
    try { $activeWriter.Flush() }
    finally {
        $activeWriter.Dispose()
        $Writer.Value = $null
    }
}

function Get-R4B1C2SampleSha256 {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][ref]$Writer
    )

    Close-R4B1C2SampleWriter -Writer $Writer
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    $hash = Get-FileHash -LiteralPath $Path -Algorithm SHA256 -ErrorAction Stop
    if ($null -eq $hash -or [string]::IsNullOrWhiteSpace([string]$hash.Hash)) {
        throw 'Resource sample file hash was not produced.'
    }
    return $hash.Hash.ToLowerInvariant()
}

function New-R4B1C2WrapperExceptionState {
    param(
        [Parameter(Mandatory = $true)][bool]$Occurred,
        [Parameter(Mandatory = $true)][AllowNull()][object]$Text
    )

    if (-not $Occurred -and $null -ne $Text -and [string]$Text -ne '') {
        throw 'Wrapper exception text was supplied while exception state is NO_EXCEPTION.'
    }
    if ($Occurred) {
        $normalizedText = if ($null -eq $Text) { '' } else { [string]$Text }
        return [pscustomobject]@{
            state = 'EXCEPTION_OCCURRED'
            occurred = $true
            text = $normalizedText
            absent_check = $false
        }
    }
    return [pscustomobject]@{
        state = 'NO_EXCEPTION'
        occurred = $false
        text = $null
        absent_check = $true
    }
}

function Get-R4B1C2WrapperExceptionStateFromReceipt {
    param([Parameter(Mandatory = $true)][object]$Receipt)

    $occurredProperty = $Receipt.PSObject.Properties['wrapper_exception_occurred']
    $stateProperty = $Receipt.PSObject.Properties['wrapper_exception_state']
    $textProperty = $Receipt.PSObject.Properties['wrapper_exception']
    if ($null -ne $occurredProperty) {
        if ($occurredProperty.Value -isnot [bool]) {
            throw 'Explicit wrapper_exception_occurred must be a JSON boolean.'
        }
        $exceptionText = if ($null -ne $textProperty) { $textProperty.Value } else { $null }
        $state = New-R4B1C2WrapperExceptionState `
            -Occurred $occurredProperty.Value `
            -Text $exceptionText
        if ($null -ne $stateProperty -and $stateProperty.Value -ne $state.state) {
            throw 'Explicit wrapper exception state disagrees with its occurrence boolean.'
        }
        return $state
    }

    if ($null -eq $textProperty) {
        return [pscustomobject]@{
            state = 'LEGACY_STATE_UNAVAILABLE'
            occurred = $null
            text = $null
            absent_check = $null
        }
    }
    $legacyText = if ($null -eq $textProperty.Value) { $null } else { [string]$textProperty.Value }
    if ($null -eq $legacyText -or $legacyText.Length -eq 0) {
        return [pscustomobject]@{
            state = 'LEGACY_EMPTY_TEXT_AMBIGUOUS'
            occurred = $null
            text = $legacyText
            absent_check = $null
        }
    }
    return [pscustomobject]@{
        state = 'LEGACY_EXCEPTION_TEXT_PRESENT'
        occurred = $true
        text = $legacyText
        absent_check = $false
    }
}

function Test-R4B1C2SuccessChecks {
    param([Parameter(Mandatory = $true)][System.Collections.IDictionary]$Checks)

    return @($Checks.Values | Where-Object { $_ -ne $true }).Count -eq 0
}

function Assert-R4B1C2CachedUpstreamHygiene {
    param(
        [Parameter(Mandatory = $true)][string]$Relation,
        [Parameter(Mandatory = $true)][string]$Policy
    )

    if ($Policy -ne 'CACHED_BEHIND_ZERO_AHEAD_INFORMATIONAL') {
        throw "Unsupported cached-upstream policy: $Policy"
    }
    $parts = $Relation.Trim() -split '\s+'
    if ($parts.Count -ne 2) { throw "Malformed cached-upstream relation: $Relation" }
    $upstreamOnly = 0
    $localOnly = 0
    if (-not [int]::TryParse($parts[0], [ref]$upstreamOnly) -or
        -not [int]::TryParse($parts[1], [ref]$localOnly) -or
        $upstreamOnly -lt 0 -or $localOnly -lt 0) {
        throw "Malformed cached-upstream relation: $Relation"
    }
    if ($upstreamOnly -ne 0) {
        throw "HEAD is behind cached upstream by $upstreamOnly commit(s); hygiene policy requires zero behind."
    }
    return [pscustomobject]@{
        upstream_only = $upstreamOnly
        local_only = $localOnly
        policy = $Policy
    }
}

function Assert-R4B1C2DeliveryPaths {
    param(
        [Parameter(Mandatory = $true)][string[]]$ChangedPaths,
        [Parameter(Mandatory = $true)][string[]]$AllowedPaths
    )

    $changedSorted = @($ChangedPaths | Sort-Object -Unique)
    $allowedSorted = @($AllowedPaths | Sort-Object -Unique)
    if (($changedSorted -join "`n") -ne ($allowedSorted -join "`n")) {
        throw 'Delivery commit changed a path outside the package allowlist.'
    }
}

function Assert-R4B1C2OutputDirectoryAbsent {
    param([Parameter(Mandatory = $true)][string]$Path)

    if (Test-Path -LiteralPath $Path) {
        throw 'One-use output already exists; restart and retry are forbidden.'
    }
}
