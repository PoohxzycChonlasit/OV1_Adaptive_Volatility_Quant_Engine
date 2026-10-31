Set-StrictMode -Version Latest

function Write-OV1LowResourceAtomicBytes {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][byte[]]$Bytes,
        [Parameter(Mandatory = $true)][long]$MaxBytes
    )

    if ($Bytes.LongLength -gt $MaxBytes) {
        throw "Atomic artifact exceeds the $MaxBytes-byte limit."
    }
    $fullPath = [IO.Path]::GetFullPath($Path)
    $parent = [IO.Path]::GetDirectoryName($fullPath)
    if (-not [IO.Directory]::Exists($parent)) {
        throw "Atomic artifact directory does not exist: $parent"
    }
    $temporary = "$fullPath.$PID.$([Guid]::NewGuid().ToString('N')).tmp"
    $stream = $null
    try {
        $stream = [IO.File]::Open(
            $temporary,
            [IO.FileMode]::CreateNew,
            [IO.FileAccess]::Write,
            [IO.FileShare]::Read
        )
        $stream.Write($Bytes, 0, $Bytes.Length)
        $stream.Flush($true)
        $stream.Dispose()
        $stream = $null
        if ([IO.File]::Exists($fullPath)) {
            throw "Atomic artifact destination already exists: $fullPath"
        }
        [IO.File]::Move($temporary, $fullPath)
    } finally {
        if ($null -ne $stream) { $stream.Dispose() }
        if ([IO.File]::Exists($temporary)) { [IO.File]::Delete($temporary) }
    }
}

function Write-OV1LowResourceAtomicText {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][AllowEmptyString()][string]$Text,
        [long]$MaxBytes = 8192
    )
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes($Text)
    Write-OV1LowResourceAtomicBytes -Path $Path -Bytes $bytes -MaxBytes $MaxBytes
}

function Write-OV1LowResourceAtomicJson {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][object]$Value,
        [long]$MaxBytes = 131072
    )
    $json = ConvertTo-Json -InputObject $Value -Depth 12 -Compress
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes($json + "`n")
    Write-OV1LowResourceAtomicBytes -Path $Path -Bytes $bytes -MaxBytes $MaxBytes
}

function Read-OV1LowResourceBoundedText {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [long]$MaxBytes = 8192
    )
    if (-not [IO.File]::Exists($Path)) {
        return [pscustomobject]@{ path = $Path; present = $false; bytes_captured = 0; truncated = $false; text = $null }
    }

    $stream = [IO.File]::Open($Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
    try {
        $buffer = [byte[]]::new([int]($MaxBytes + 1))
        $total = 0
        while ($total -lt $buffer.Length) {
            $read = $stream.Read($buffer, $total, $buffer.Length - $total)
            if ($read -eq 0) { break }
            $total += $read
        }
        $truncated = $total -gt $MaxBytes
        $captured = [Math]::Min([long]$total, $MaxBytes)
        $text = [Text.Encoding]::UTF8.GetString($buffer, 0, [int]$captured)
        return [pscustomobject]@{
            path = $Path
            present = $true
            bytes_captured = $captured
            truncated = $truncated
            text = $text
        }
    } finally { $stream.Dispose() }
}

function Test-OV1LowResourceReadinessArtifact {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][uint32]$ExpectedPid,
        [Parameter(Mandatory = $true)][string[]]$ThreadNames,
        [Parameter()][AllowNull()][string]$ExpectedAttemptId,
        [Parameter()][AllowNull()][string]$ExpectedRole
    )

    if (-not [IO.File]::Exists($Path)) {
        return [pscustomobject]@{ state = 'NOT_PUBLISHED'; detail = $null; artifact = $null }
    }
    $captured = Read-OV1LowResourceBoundedText -Path $Path -MaxBytes 8192
    if ($captured.truncated) {
        return [pscustomobject]@{
            state = 'DESCENDANT_ENVIRONMENT_PUBLICATION_INVALID'
            detail = 'Readiness artifact exceeds 8192 bytes.'
            artifact = $null
        }
    }
    try { $row = $captured.text | ConvertFrom-Json -ErrorAction Stop }
    catch {
        return [pscustomobject]@{
            state = 'DESCENDANT_ENVIRONMENT_PUBLICATION_INVALID'
            detail = 'Readiness artifact is not complete valid JSON.'
            artifact = $null
        }
    }
    $pidProperty = $row.PSObject.Properties['pid']
    $artifactPid = [uint32]0
    $validPid = $null -ne $pidProperty -and [uint32]::TryParse([string]$pidProperty.Value, [ref]$artifactPid)
    if (-not $validPid -or $artifactPid -ne $ExpectedPid) {
        return [pscustomobject]@{
            state = 'DESCENDANT_ENVIRONMENT_PUBLICATION_INVALID'
            detail = 'Readiness PID does not match the retained descendant identity.'
            artifact = $row
        }
    }
    if (-not [string]::IsNullOrWhiteSpace($ExpectedAttemptId) -and
        [string]$row.attempt_id -cne $ExpectedAttemptId) {
        return [pscustomobject]@{
            state = 'DESCENDANT_ENVIRONMENT_PUBLICATION_INVALID'
            detail = 'Readiness attempt identity does not match the active attempt.'
            artifact = $row
        }
    }
    if (-not [string]::IsNullOrWhiteSpace($ExpectedRole) -and
        [string]$row.role -cne $ExpectedRole) {
        return [pscustomobject]@{
            state = 'DESCENDANT_ENVIRONMENT_PUBLICATION_INVALID'
            detail = 'Readiness role does not match the expected writer role.'
            artifact = $row
        }
    }
    $environmentProperty = $row.PSObject.Properties['thread_environment']
    if ($null -eq $environmentProperty -or $null -eq $environmentProperty.Value) {
        return [pscustomobject]@{
            state = 'DESCENDANT_ENVIRONMENT_PUBLICATION_INVALID'
            detail = 'Readiness artifact has no thread_environment object.'
            artifact = $row
        }
    }
    foreach ($name in $ThreadNames) {
        $valueProperty = $environmentProperty.Value.PSObject.Properties[$name]
        if ($null -eq $valueProperty -or -not ($valueProperty.Value -is [string]) -or
            $valueProperty.Value -cne '1') {
            return [pscustomobject]@{
                state = 'THREAD_LIMIT_MISMATCH'
                detail = "Descendant native thread limit differs for $name."
                artifact = $row
            }
        }
    }
    $priorityProperty = $row.PSObject.Properties['priority_class']
    if ($null -eq $priorityProperty -or [string]$priorityProperty.Value -cne 'BELOW_NORMAL') {
        return [pscustomobject]@{
            state = 'PRIORITY_MISMATCH'
            detail = 'Descendant readiness did not report BELOW_NORMAL priority.'
            artifact = $row
        }
    }
    return [pscustomobject]@{ state = 'DESCENDANT_READY'; detail = $null; artifact = $row }
}

function New-OV1LowResourceActualWriterEnvironmentEvidence {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][object]$Artifact,
        [Parameter(Mandatory = $true)][uint32]$ExpectedWriterPid,
        [Parameter(Mandatory = $true)][string]$ExpectedAttemptId,
        [Parameter(Mandatory = $true)][string]$WriterPidSource
    )

    $allowedNames = @(
        'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS',
        'NUMEXPR_NUM_THREADS', 'BLIS_NUM_THREADS'
    )
    if ($ExpectedWriterPid -eq 0 -or [string]::IsNullOrWhiteSpace($ExpectedAttemptId) -or
        $WriterPidSource -notin @('PARENT_RETURNED', 'PID_FILE')) {
        throw 'Actual writer environment evidence has no valid writer/attempt attribution.'
    }
    if ($null -eq $Artifact) { throw 'Actual writer environment artifact is missing.' }

    $pidProperty = $Artifact.PSObject.Properties['pid']
    $artifactPid = [uint32]0
    if ($null -eq $pidProperty -or
        -not [uint32]::TryParse([string]$pidProperty.Value, [ref]$artifactPid) -or
        $artifactPid -ne $ExpectedWriterPid) {
        throw 'Actual writer environment artifact PID differs from the identified writer.'
    }
    $attemptProperty = $Artifact.PSObject.Properties['attempt_id']
    $roleProperty = $Artifact.PSObject.Properties['role']
    if ($null -eq $attemptProperty -or -not ($attemptProperty.Value -is [string]) -or
        $attemptProperty.Value -cne $ExpectedAttemptId -or
        $null -eq $roleProperty -or -not ($roleProperty.Value -is [string]) -or
        $roleProperty.Value -cne 'READINESS_WRITER') {
        throw 'Actual writer environment artifact attempt or role differs from the verified writer.'
    }
    $environmentProperty = $Artifact.PSObject.Properties['thread_environment']
    if ($null -eq $environmentProperty -or $null -eq $environmentProperty.Value) {
        throw 'Actual writer environment artifact has no thread_environment object.'
    }

    $actualEnvironment = [ordered]@{}
    foreach ($name in $allowedNames) {
        $valueProperty = $environmentProperty.Value.PSObject.Properties[$name]
        if ($null -eq $valueProperty -or -not ($valueProperty.Value -is [string]) -or
            $valueProperty.Value -cne '1') {
            throw "Actual writer environment evidence is incomplete or invalid for $name."
        }
        $actualEnvironment[$name] = $valueProperty.Value
    }

    return [pscustomobject]@{
        actual_writer_environment = $actualEnvironment
        actual_writer_environment_binding = [ordered]@{
            evidence_source = 'IDENTIFIED_READINESS_WRITER_ARTIFACT'
            attempt_id = $attemptProperty.Value
            writer_pid = $artifactPid
            writer_role = $roleProperty.Value
            writer_pid_source = $WriterPidSource
        }
    }
}

function Compare-OV1LowResourceCreationFileTime {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][uint64]$NativeCreationFileTime,
        [Parameter(Mandatory = $true)][AllowEmptyString()][string]$CimCreationFileTime,
        [uint64]$AllowedDeltaTicks = 10
    )

    $cimCreation = [uint64]0
    $hasCimCreation = [uint64]::TryParse($CimCreationFileTime, [ref]$cimCreation)
    $cimText = if ($hasCimCreation) {
        $cimCreation.ToString([Globalization.CultureInfo]::InvariantCulture)
    } elseif ($null -eq $CimCreationFileTime) {
        'UNKNOWN'
    } else {
        $bounded = [string]$CimCreationFileTime
        if ($bounded.Length -gt 32) { $bounded = $bounded.Substring(0, 32) }
        $bounded
    }
    $nativeText = $NativeCreationFileTime.ToString([Globalization.CultureInfo]::InvariantCulture)
    $allowedText = $AllowedDeltaTicks.ToString([Globalization.CultureInfo]::InvariantCulture)
    if (-not $hasCimCreation) {
        return [pscustomobject]@{
            matches = $false
            native_creation_filetime = $nativeText
            cim_creation_filetime = $cimText
            absolute_delta_ticks = $null
            allowed_delta_ticks = $allowedText
            comparison_result = 'CIM_CREATION_FILETIME_INVALID'
        }
    }

    # DMTF CIM DateTime carries six fractional digits (microseconds); FILETIME
    # ticks are 100 ns, so the existing one-microsecond bound is exactly 10 ticks.
    # The ordered subtraction avoids UInt64 underflow in either direction.
    [uint64]$delta = if ($cimCreation -ge $NativeCreationFileTime) {
        $cimCreation - $NativeCreationFileTime
    } else {
        $NativeCreationFileTime - $cimCreation
    }
    $matches = $delta -le $AllowedDeltaTicks
    return [pscustomobject]@{
        matches = $matches
        native_creation_filetime = $nativeText
        cim_creation_filetime = $cimText
        absolute_delta_ticks = $delta.ToString([Globalization.CultureInfo]::InvariantCulture)
        allowed_delta_ticks = $allowedText
        comparison_result = if ($matches) { 'PASS' } else { 'CREATION_IDENTITY_MISMATCH' }
    }
}

function Assert-OV1LowResourceLaunchHead {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$PrelaunchHead,
        [Parameter(Mandatory = $true)][string]$ObservedHead
    )

    $prelaunch = $PrelaunchHead.Trim().ToLowerInvariant()
    $observed = $ObservedHead.Trim().ToLowerInvariant()
    if ($prelaunch -notmatch '\A[0-9a-f]{40,64}\z' -or
        $observed -notmatch '\A[0-9a-f]{40,64}\z') {
        throw [ArgumentException]::new('Repository launch HEAD is malformed.')
    }
    if ($observed -cne $prelaunch) {
        throw [InvalidOperationException]::new('REPOSITORY_HEAD_CHANGED')
    }
    return $observed
}

function Get-OV1LowResourceNativeThreadEnvironment {
    [CmdletBinding()]
    param(
        [Parameter()][AllowNull()][object]$NativeEnvironment,
        [Parameter(Mandatory = $true)][string[]]$ThreadNames
    )

    $fail = {
        param([string]$State, [string]$Detail)
        [pscustomobject]@{ state = $State; detail = $Detail; values = $null }
    }.GetNewClosure()

    if ($null -eq $NativeEnvironment) {
        return (& $fail 'THREAD_MAP_INVALID' 'Native thread environment map is null.')
    }

    $dictionaryType = [Collections.Generic.Dictionary[string, string]]
    if ($NativeEnvironment.GetType() -ne $dictionaryType) {
        return (& $fail 'THREAD_MAP_INVALID' 'Native thread environment map has an unexpected .NET type.')
    }
    $requiredNames = @(
        'OMP_NUM_THREADS',
        'OPENBLAS_NUM_THREADS',
        'MKL_NUM_THREADS',
        'NUMEXPR_NUM_THREADS',
        'BLIS_NUM_THREADS'
    )
    if ($null -eq $ThreadNames -or $ThreadNames.Count -ne $requiredNames.Count) {
        return (& $fail 'THREAD_MAP_INVALID' 'The readiness contract must name exactly five thread limits.')
    }

    $expectedKeys = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    foreach ($name in $requiredNames) { [void]$expectedKeys.Add($name) }
    $requestedKeys = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    foreach ($name in $ThreadNames) {
        if ([string]::IsNullOrWhiteSpace($name) -or -not $expectedKeys.Contains($name) -or -not $requestedKeys.Add($name)) {
            return (& $fail 'THREAD_MAP_INVALID' 'Required native thread names differ from the five controlled limits or are ambiguous.')
        }
    }
    if ($requestedKeys.Count -ne $expectedKeys.Count) {
        return (& $fail 'THREAD_MAP_INVALID' 'The readiness contract omits a required controlled thread name.')
    }

    $typedEnvironment = [Collections.Generic.Dictionary[string, string]]$NativeEnvironment
    $actualKeys = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    foreach ($key in $typedEnvironment.Keys) {
        if ($null -eq $key -or -not $expectedKeys.Contains($key) -or -not $actualKeys.Add($key)) {
            return (& $fail 'THREAD_MAP_INVALID' 'Native thread environment map contains an unexpected or ambiguous key.')
        }
    }

    $values = [ordered]@{}
    foreach ($name in $requiredNames) {
        if (-not $actualKeys.Contains($name) -or -not $typedEnvironment.ContainsKey($name)) {
            return (& $fail 'THREAD_LIMIT_MISMATCH' "Native thread environment map is missing $name.")
        }
        $value = $typedEnvironment[$name]
        if ($null -eq $value -or $value -isnot [string]) {
            return (& $fail 'THREAD_MAP_INVALID' "Native thread environment value for $name cannot be normalized as a string.")
        }
        if ($value -cne '1') {
            return (& $fail 'THREAD_LIMIT_MISMATCH' "Configured child thread limit differs for $name.")
        }
        $values[$name] = $value
    }

    if ($actualKeys.Count -ne $expectedKeys.Count) {
        return (& $fail 'THREAD_LIMIT_MISMATCH' 'Native thread environment map does not contain every required key.')
    }
    return [pscustomobject]@{ state = 'VALID'; detail = $null; values = $values }
}

function Protect-OV1LowResourceSensitiveText {
    [CmdletBinding()]
    param([Parameter()][AllowEmptyString()][string]$Text)

    if ($null -eq $Text) { return 'UNKNOWN' }
    $safe = [regex]::Replace(
        $Text,
        '(?i)(--?(?:token|secret|password|passwd|api[-_]?key|access[-_]?key|client[-_]?secret|authorization|credential)(?:\s*=\s*|\s+))("[^"]*"|''[^'']*''|\S+)',
        '$1<REDACTED>'
    )
    $safe = [regex]::Replace(
        $safe,
        '(?i)(\b(?:token|secret|password|passwd|api[-_]?key|access[-_]?key|client[-_]?secret|authorization|credential)\s*=\s*)("[^"]*"|''[^'']*''|\S+)',
        '$1<REDACTED>'
    )
    $safe = [regex]::Replace($safe, '(?i)(\bBearer\s+)[A-Za-z0-9._~+/-]+=*', '$1<REDACTED>')
    if ($safe.Length -gt 4096) { $safe = $safe.Substring(0, 4096) }
    return $safe
}

function Add-OV1LowResourceProcessIdentity {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][object]$Snapshot,
        [Parameter(Mandatory = $true)][Collections.IDictionary]$IdentityCache,
        [Parameter(Mandatory = $true)][scriptblock]$Lookup
    )

    foreach ($row in @($Snapshot.processes)) {
        $pidValue = [uint32]$row.pid
        $creation = [uint64]$row.creation_filetime
        $cacheKey = '{0}:{1}' -f $pidValue, $creation
        if (-not $IdentityCache.Contains($cacheKey)) {
            $metadata = $null
            if ($IdentityCache.Count -ge 64) {
                $metadata = [pscustomobject]@{ state = 'UNKNOWN'; error_code = 'IDENTITY_CACHE_LIMIT' }
            } else {
                try { $metadata = & $Lookup $row }
                catch {
                    $metadata = [pscustomobject]@{ state = 'UNKNOWN'; error_code = 'IDENTITY_LOOKUP_FAILED' }
                }
            }

            $errorCode = 'IDENTITY_UNAVAILABLE'
            $imagePath = 'UNKNOWN'
            $commandLine = 'UNKNOWN'
            $commandLineHash = 'UNKNOWN'
            $creationIdentityEvidence = [pscustomobject]@{
                native_creation_filetime = $creation.ToString([Globalization.CultureInfo]::InvariantCulture)
                cim_creation_filetime = 'UNKNOWN'
                absolute_delta_ticks = $null
                allowed_delta_ticks = '10'
                comparison_result = 'UNKNOWN'
            }
            $metadataState = if ($null -ne $metadata -and $null -ne $metadata.PSObject.Properties['state']) {
                [string]$metadata.state
            } else { 'UNKNOWN' }
            if ($metadataState -eq 'OBSERVED') {
                $observedCreation = [uint64]0
                $hasCreation = $null -ne $metadata.PSObject.Properties['creation_filetime'] -and
                    [uint64]::TryParse([string]$metadata.creation_filetime, [ref]$observedCreation)
                $cimCreationText = if ($hasCreation) {
                    $observedCreation.ToString([Globalization.CultureInfo]::InvariantCulture)
                } elseif ($null -ne $metadata.PSObject.Properties['creation_filetime']) {
                    [string]$metadata.creation_filetime
                } else { 'UNKNOWN' }
                $creationIdentityEvidence = Compare-OV1LowResourceCreationFileTime `
                    -NativeCreationFileTime $creation -CimCreationFileTime $cimCreationText
                $creationMatches = [bool]$creationIdentityEvidence.matches
                if ($creationMatches) {
                    $errorCode = 'PROPERTY_UNAVAILABLE'
                    $imageProperty = $metadata.PSObject.Properties['image_path']
                    $commandProperty = $metadata.PSObject.Properties['command_line']
                    if ($null -ne $imageProperty -and -not [string]::IsNullOrWhiteSpace([string]$imageProperty.Value)) {
                        $imagePath = [string]$metadata.image_path
                    }
                    if ($null -ne $commandProperty -and -not [string]::IsNullOrWhiteSpace([string]$commandProperty.Value)) {
                        $rawCommandLine = [string]$metadata.command_line
                        $commandLineHash = [Convert]::ToHexString(
                            [Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($rawCommandLine))
                        ).ToLowerInvariant()
                        $commandLine = Protect-OV1LowResourceSensitiveText -Text $rawCommandLine
                    }
                } else {
                    $errorCode = 'CREATION_IDENTITY_MISMATCH'
                }
            } elseif ($null -ne $metadata -and $null -ne $metadata.PSObject.Properties['error_code'] -and
                -not [string]::IsNullOrWhiteSpace([string]$metadata.error_code)) {
                $errorCode = ([string]$metadata.error_code).Substring(0, [Math]::Min(64, ([string]$metadata.error_code).Length))
            }

            $identityState = if ($imagePath -ne 'UNKNOWN' -and $commandLine -ne 'UNKNOWN') {
                'OBSERVED'
            } elseif ($imagePath -ne 'UNKNOWN' -or $commandLine -ne 'UNKNOWN') {
                'PARTIAL'
            } else { 'UNKNOWN' }
            $IdentityCache[$cacheKey] = [pscustomobject]@{
                image_path = $imagePath
                command_line = $commandLine
                command_line_sha256 = $commandLineHash
                identity_state = $identityState
                identity_error = if ($identityState -eq 'OBSERVED') { $null } else { $errorCode }
                creation_identity_evidence = $creationIdentityEvidence
            }
        }

        $cached = $IdentityCache[$cacheKey]
        foreach ($name in @('image_path', 'command_line', 'command_line_sha256', 'identity_state', 'identity_error', 'creation_identity_evidence')) {
            $row | Add-Member -MemberType NoteProperty -Name $name -Value $cached.$name -Force
        }
    }
    return $Snapshot
}

function Get-OV1LowResourceParentAttributionState {
    [CmdletBinding()]
    param([Parameter()][AllowNull()][object]$ParentLaunchTrace)

    if ($null -eq $ParentLaunchTrace) { return 'UNKNOWN' }
    if ($ParentLaunchTrace.state -eq 'MISSING') { return 'NOT_STARTED' }
    if ($ParentLaunchTrace.state -in @('INVALID', 'TOO_LARGE', 'READ_FAILED')) { return 'UNKNOWN' }

    switch ([string]$ParentLaunchTrace.latest_stage) {
        'PARENT_CHILD_LAUNCH_STARTED' { return 'LAUNCH_STARTED_PENDING_RETURN' }
        'PARENT_CHILD_LAUNCH_RETURNED' {
            if ([uint32]$ParentLaunchTrace.returned_child_pid -gt 0) { return 'LAUNCH_RETURNED_PID_KNOWN' }
            return 'LAUNCH_RETURNED_PID_PENDING_OBSERVATION'
        }
        'PARENT_CHILD_PID_OBSERVED' { return 'LAUNCH_RETURNED_PID_KNOWN' }
        'PID_PUBLICATION_STARTED' { return 'PID_PUBLICATION_PENDING' }
        'PID_PUBLICATION_SUCCEEDED' { return 'PID_PUBLISHED' }
        'PARENT_LAUNCH_EXCEPTION' { return 'LAUNCH_FAILED' }
        'PID_PUBLICATION_EXCEPTION' { return 'PID_PUBLICATION_FAILED' }
        default { return 'UNKNOWN' }
    }
}

function Resolve-OV1LowResourceWriterAttribution {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][object]$Snapshot,
        [Parameter(Mandatory = $true)][uint32]$RootPid,
        [Parameter(Mandatory = $true)][bool]$PidFilePresent,
        [Parameter()][AllowNull()][string]$PidFileValue,
        [Parameter()][AllowNull()][string]$PidFileReadTime,
        [Parameter()][AllowNull()][object]$ParentLaunchTrace
    )

    $rows = @($Snapshot.processes)
    $children = @($rows | Where-Object {
        [uint32]$_.pid -ne $RootPid -and [uint32]$_.parent_pid -eq $RootPid
    })
    $parentAttributionState = Get-OV1LowResourceParentAttributionState -ParentLaunchTrace $ParentLaunchTrace
    $explicitAttributionPending = $parentAttributionState -in @(
        'LAUNCH_STARTED_PENDING_RETURN', 'LAUNCH_RETURNED_PID_PENDING_OBSERVATION',
        'LAUNCH_RETURNED_PID_KNOWN',
        'PID_PUBLICATION_PENDING', 'UNKNOWN'
    )
    $result = [ordered]@{
        expected_writer_role = 'READINESS_WRITER'
        expected_writer_pid = [uint32]0
        writer_pid_source = 'UNKNOWN'
        parent_returned_pid = [uint32]0
        parent_attribution_state = $parentAttributionState
        explicit_pid_attribution_pending = $explicitAttributionPending
        pid_file_present = $PidFilePresent
        pid_file_value = if ($PidFilePresent) { $PidFileValue } else { $null }
        pid_file_read_time = $PidFileReadTime
        candidate_direct_child_pids = @($children | ForEach-Object { [uint32]$_.pid })
        attribution_state = 'EXPLICIT_ATTRIBUTION_PENDING'
        attribution_detail = $null
    }

    $parentReturnedPid = [uint32]0
    if ($null -ne $ParentLaunchTrace -and $null -ne $ParentLaunchTrace.returned_child_pid) {
        $parentReturnedPid = [uint32]$ParentLaunchTrace.returned_child_pid
    }
    $result.parent_returned_pid = $parentReturnedPid

    $parsedPid = [uint32]0
    $validPidFile = $PidFilePresent -and
        -not [string]::IsNullOrWhiteSpace($PidFileValue) -and
        [uint32]::TryParse($PidFileValue.Trim(), [ref]$parsedPid) -and $parsedPid -gt 0

    if ($null -ne $ParentLaunchTrace -and
        $ParentLaunchTrace.state -in @('INVALID', 'TOO_LARGE', 'READ_FAILED')) {
        $result.attribution_state = 'WRITER_IDENTITY_INVALID'
        $result.attribution_detail = 'PARENT_LAUNCH_TRACE_INVALID'
        return [pscustomobject]$result
    }

    if ($explicitAttributionPending) {
        $result.attribution_detail = 'PARENT_PID_PUBLICATION_CAN_STILL_COMPLETE'
        return [pscustomobject]$result
    }
    if ($parentAttributionState -eq 'NOT_STARTED') {
        $result.attribution_state = 'CHILD_LAUNCH_NOT_STARTED'
        $result.attribution_detail = 'NO_DURABLE_PARENT_CHILD_LAUNCH_STARTED_STAGE'
        return [pscustomobject]$result
    }

    # Ambiguity is final only after the parent trace reaches a terminal state.
    # A returned PID without a successfully published PID file remains diagnostic
    # evidence and cannot select among multiple direct children.
    $hasValidPublishedPid = $parentAttributionState -eq 'PID_PUBLISHED' -and $validPidFile
    if ($children.Count -gt 1 -and -not $hasValidPublishedPid -and $parentAttributionState -in @(
        'PID_PUBLISHED', 'LAUNCH_FAILED', 'PID_PUBLICATION_FAILED'
    )) {
        $result.attribution_state = 'AMBIGUOUS_WRITER'
        $result.attribution_detail = 'MULTIPLE_DIRECT_CHILDREN_WITHOUT_VALID_PUBLISHED_PID'
        return [pscustomobject]$result
    }

    if ($parentAttributionState -eq 'LAUNCH_FAILED') {
        $result.attribution_state = 'PARENT_LAUNCH_EXCEPTION'
        $result.attribution_detail = 'START_PROCESS_FAILED'
        return [pscustomobject]$result
    }
    if ($parentAttributionState -eq 'PID_PUBLICATION_FAILED') {
        $result.expected_writer_pid = $parentReturnedPid
        $result.writer_pid_source = 'PARENT_RETURNED'
        $result.attribution_state = 'PID_PUBLICATION_EXCEPTION'
        $result.attribution_detail = 'PID_FILE_WRITE_FAILED'
        return [pscustomobject]$result
    }

    if ($parentAttributionState -eq 'PID_PUBLISHED') {
        if (-not $validPidFile) {
            $result.attribution_state = 'WRITER_IDENTITY_INVALID'
            $result.attribution_detail = if ($PidFilePresent) { 'PID_FILE_INVALID' } else { 'PID_FILE_MISSING_AFTER_PUBLICATION_SUCCESS' }
            return [pscustomobject]$result
        }
        if ($parentReturnedPid -eq 0 -or $parsedPid -ne $parentReturnedPid) {
            $result.attribution_state = 'WRITER_IDENTITY_INVALID'
            $result.attribution_detail = 'PID_FILE_PARENT_RETURN_MISMATCH'
            return [pscustomobject]$result
        }
        $pidRow = $rows | Where-Object { [uint32]$_.pid -eq $parsedPid } | Select-Object -First 1
        if ($null -ne $pidRow -and [uint32]$pidRow.parent_pid -ne $RootPid) {
            $result.attribution_state = 'WRITER_IDENTITY_INVALID'
            $result.attribution_detail = 'PID_FILE_PARENT_MISMATCH'
            return [pscustomobject]$result
        }
        $result.expected_writer_pid = $parsedPid
        $result.writer_pid_source = 'PID_FILE'
        $result.attribution_state = 'ATTRIBUTED'
        return [pscustomobject]$result
    }

    $result.attribution_state = 'WRITER_IDENTITY_INVALID'
    $result.attribution_detail = 'PARENT_ATTRIBUTION_STATE_UNRECOGNIZED'
    return [pscustomobject]$result
}

function Write-OV1LowResourceParentLaunchStage {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$AttemptId,
        [Parameter(Mandatory = $true)][string]$Stage,
        [Parameter(Mandatory = $true)][uint32]$ParentPid,
        [uint32]$ReturnedChildPid = 0,
        [Parameter()][AllowNull()][object]$Failure,
        [Parameter()][AllowNull()][string]$TimestampUtc,
        [long]$MonotonicTimestampTicks = 0,
        [long]$MonotonicFrequency = 0
    )

    $allowedStages = @(
        'PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED',
        'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED',
        'PID_PUBLICATION_SUCCEEDED', 'PID_PUBLICATION_EXCEPTION',
        'PARENT_LAUNCH_EXCEPTION'
    )
    if ($Stage -notin $allowedStages -or $ParentPid -eq 0) {
        throw [ArgumentException]::new('Invalid parent launch stage identity.')
    }
    if (($MonotonicTimestampTicks -gt 0) -ne ($MonotonicFrequency -gt 0)) {
        throw [ArgumentException]::new('Monotonic timestamp and frequency must be supplied together.')
    }
    $timestampUtc = if ([string]::IsNullOrWhiteSpace($TimestampUtc)) {
        [DateTime]::UtcNow.ToString('o')
    } else { $TimestampUtc }
    $monotonicTicks = if ($MonotonicTimestampTicks -gt 0) {
        $MonotonicTimestampTicks
    } else { [Diagnostics.Stopwatch]::GetTimestamp() }
    $monotonicFrequency = if ($MonotonicFrequency -gt 0) {
        $MonotonicFrequency
    } else { [Diagnostics.Stopwatch]::Frequency }
    $errorType = $null
    $errorId = $null
    $errorCategory = $null
    if ($null -ne $Failure) {
        $errorType = $Failure.Exception.GetType().FullName
        $errorId = Protect-OV1LowResourceSensitiveText -Text ([string]$Failure.FullyQualifiedErrorId)
        $errorCategory = [string]$Failure.CategoryInfo.Category
        if ($errorType.Length -gt 128) { $errorType = $errorType.Substring(0, 128) }
        if ($errorId.Length -gt 128) { $errorId = $errorId.Substring(0, 128) }
        if ($errorCategory.Length -gt 64) { $errorCategory = $errorCategory.Substring(0, 64) }
    }
    $record = [ordered]@{
        schema = 'ov1.low-resource-v1.parent-launch-stage.v1'
        attempt_id = $AttemptId
        timestamp_utc = $timestampUtc
        monotonic_clock = 'STOPWATCH'
        monotonic_timestamp_ticks = $monotonicTicks
        monotonic_frequency = $monotonicFrequency
        parent_pid = $ParentPid
        returned_child_pid = $ReturnedChildPid
        stage = $Stage
        error_type = $errorType
        error_id = $errorId
        error_category = $errorCategory
    }
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes((ConvertTo-Json -InputObject $record -Compress) + "`n")
    $stream = [IO.File]::Open($Path, [IO.FileMode]::Append, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try {
        if (($stream.Length + $bytes.LongLength) -gt 8192) {
            throw [IO.InvalidDataException]::new('PARENT_LAUNCH_TRACE_LIMIT')
        }
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
    } finally { $stream.Dispose() }
}

function Read-OV1LowResourceParentLaunchTrace {
    [CmdletBinding()]
    param(
        [Parameter()][AllowNull()][string]$Path,
        [Parameter()][AllowNull()][string]$AttemptId,
        [uint32]$ExpectedParentPid = 0,
        [ValidateRange(256, 16384)][int]$MaxBytes = 8192
    )

    $empty = @{
        records = @()
        returned_child_pid = [uint32]0
        launch_exception = $false
        publication_exception = $false
        publication_succeeded = $false
        latest_stage = $null
        error_code = $null
    }
    $makeTraceResult = {
        param([string]$ResultState, [AllowNull()][string]$ErrorCode)
        $result = $empty.Clone()
        $result.state = $ResultState
        $result.error_code = $ErrorCode
        return [pscustomobject]$result
    }.GetNewClosure()
    if ([string]::IsNullOrWhiteSpace($Path) -or -not [IO.File]::Exists($Path)) {
        return [pscustomobject](@{ state = 'MISSING' } + $empty)
    }
    try {
        $info = [IO.FileInfo]::new($Path)
        if ($info.Length -gt $MaxBytes) { return [pscustomobject](@{ state = 'TOO_LARGE' } + $empty) }
        $text = [Text.UTF8Encoding]::new($false, $true).GetString([IO.File]::ReadAllBytes($Path))
        if ($text.Length -eq 0) { return [pscustomobject](@{ state = 'INVALID' } + $empty) }
        $hasFinalNewline = $text.EndsWith("`n", [StringComparison]::Ordinal)
        $lines = $text.Split([char[]]@([char]10), [StringSplitOptions]::None)
        $records = [Collections.Generic.List[object]]::new()
        $partial = $false
        $previousMonotonicTicks = [long]0
        $traceHasMonotonic = $null
        $allowedStages = @(
            'PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED',
            'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED',
            'PID_PUBLICATION_SUCCEEDED', 'PID_PUBLICATION_EXCEPTION',
            'PARENT_LAUNCH_EXCEPTION'
        )
        for ($i = 0; $i -lt $lines.Length; $i++) {
            $line = $lines[$i].Trim("`r")
            if ($i -eq ($lines.Length - 1) -and -not $hasFinalNewline) {
                $partial = -not [string]::IsNullOrWhiteSpace($line)
                break
            }
            if ([string]::IsNullOrWhiteSpace($line)) {
                if ($i -eq ($lines.Length - 1) -and $hasFinalNewline) { continue }
                return (& $makeTraceResult 'INVALID' 'EMPTY_RECORD')
            }
            try { $record = $line | ConvertFrom-Json -ErrorAction Stop }
            catch { return (& $makeTraceResult 'INVALID' 'MALFORMED_RECORD') }
            $parentPid = [uint32]0
            $childPid = [uint32]0
            $hasMonotonicTicks = $null -ne $record.PSObject.Properties['monotonic_timestamp_ticks']
            $hasMonotonicFrequency = $null -ne $record.PSObject.Properties['monotonic_frequency']
            $hasMonotonicClock = $null -ne $record.PSObject.Properties['monotonic_clock']
            $monotonicTicks = [long]0
            $monotonicFrequency = [long]0
            if ([string]$record.schema -cne 'ov1.low-resource-v1.parent-launch-stage.v1' -or
                [string]$record.stage -notin $allowedStages -or
                [string]::IsNullOrWhiteSpace([string]$record.attempt_id) -or
                (-not [string]::IsNullOrWhiteSpace($AttemptId) -and [string]$record.attempt_id -cne $AttemptId) -or
                -not [uint32]::TryParse([string]$record.parent_pid, [ref]$parentPid) -or $parentPid -eq 0 -or
                ($ExpectedParentPid -gt 0 -and $parentPid -ne $ExpectedParentPid) -or
                -not [uint32]::TryParse([string]$record.returned_child_pid, [ref]$childPid) -or
                [string]::IsNullOrWhiteSpace([string]$record.timestamp_utc)) {
                return (& $makeTraceResult 'INVALID' 'INVALID_RECORD_FIELDS')
            }
            if ($hasMonotonicTicks -ne $hasMonotonicFrequency -or
                ($hasMonotonicTicks -and (-not $hasMonotonicClock -or [string]$record.monotonic_clock -cne 'STOPWATCH')) -or
                ($hasMonotonicTicks -and (
                    -not [long]::TryParse([string]$record.monotonic_timestamp_ticks, [ref]$monotonicTicks) -or
                    -not [long]::TryParse([string]$record.monotonic_frequency, [ref]$monotonicFrequency) -or
                    $monotonicTicks -le 0 -or $monotonicFrequency -le 0)) -or
                ($null -ne $traceHasMonotonic -and $traceHasMonotonic -ne $hasMonotonicTicks)) {
                return (& $makeTraceResult 'INVALID' 'INVALID_MONOTONIC_FIELDS')
            }
            if ($hasMonotonicTicks) {
                if ($monotonicTicks -lt $previousMonotonicTicks) {
                    return (& $makeTraceResult 'INVALID' 'MONOTONIC_ORDER_REGRESSION')
                }
                $previousMonotonicTicks = $monotonicTicks
            }
            $traceHasMonotonic = $hasMonotonicTicks
            $needsChildPid = [string]$record.stage -in @(
                'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED',
                'PID_PUBLICATION_SUCCEEDED', 'PID_PUBLICATION_EXCEPTION'
            )
            $allowsOptionalChildPid = [string]$record.stage -ceq 'PARENT_CHILD_LAUNCH_RETURNED'
            $needsError = [string]$record.stage -in @('PID_PUBLICATION_EXCEPTION', 'PARENT_LAUNCH_EXCEPTION')
            if (($needsChildPid -and $childPid -eq 0) -or
                (-not $needsChildPid -and -not $allowsOptionalChildPid -and $childPid -ne 0) -or
                ($needsError -and [string]::IsNullOrWhiteSpace([string]$record.error_type)) -or
                (-not $needsError -and $null -ne $record.error_type)) {
                return (& $makeTraceResult 'INVALID' 'INVALID_STAGE_FIELDS')
            }
            if ($records.Count -ge 5) {
                return (& $makeTraceResult 'INVALID' 'TOO_MANY_RECORDS')
            }
            $records.Add($record)
        }
        $stageNames = @($records | ForEach-Object { [string]$_.stage })
        if ($records.Count -eq 0 -and $partial) {
            return [pscustomobject]@{
                state = 'TRAILING_PARTIAL'; records = @(); returned_child_pid = [uint32]0
                launch_exception = $false; publication_exception = $false
                publication_succeeded = $false; latest_stage = $null
                error_code = 'TRAILING_PARTIAL_RECORD'
            }
        }
        $validSequences = @(
            @('PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED', 'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED', 'PID_PUBLICATION_SUCCEEDED'),
            @('PARENT_CHILD_LAUNCH_STARTED', 'PARENT_LAUNCH_EXCEPTION'),
            @('PARENT_CHILD_LAUNCH_STARTED', 'PARENT_CHILD_LAUNCH_RETURNED', 'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED', 'PID_PUBLICATION_EXCEPTION')
        )
        $validPrefix = $false
        foreach ($sequence in $validSequences) {
            if ($stageNames.Count -le $sequence.Count -and
                (($stageNames -join "`n") -ceq (@($sequence | Select-Object -First $stageNames.Count) -join "`n"))) {
                $validPrefix = $true
                break
            }
        }
        if ($records.Count -eq 0 -or -not $validPrefix) {
            return (& $makeTraceResult 'INVALID' 'INVALID_STAGE_ORDER')
        }
        $returnedPid = [uint32]0
        foreach ($record in $records) {
            $stageName = [string]$record.stage
            if ($stageName -in @('PARENT_CHILD_LAUNCH_RETURNED', 'PARENT_CHILD_PID_OBSERVED', 'PID_PUBLICATION_STARTED', 'PID_PUBLICATION_SUCCEEDED', 'PID_PUBLICATION_EXCEPTION')) {
                $childPid = [uint32]$record.returned_child_pid
                if ($childPid -eq 0) { continue }
                if ($returnedPid -gt 0 -and $returnedPid -ne $childPid) {
                    return (& $makeTraceResult 'INVALID' 'RETURNED_PID_CHANGED')
                }
                $returnedPid = $childPid
            }
        }
        return [pscustomobject]@{
            state = if ($partial) { 'TRAILING_PARTIAL' } else { 'AVAILABLE' }
            records = @($records.ToArray())
            returned_child_pid = $returnedPid
            launch_exception = $stageNames -contains 'PARENT_LAUNCH_EXCEPTION'
            publication_exception = $stageNames -contains 'PID_PUBLICATION_EXCEPTION'
            publication_succeeded = $stageNames -contains 'PID_PUBLICATION_SUCCEEDED'
            latest_stage = if ($stageNames.Count -gt 0) { $stageNames[-1] } else { $null }
            error_code = if ($partial) { 'TRAILING_PARTIAL_RECORD' } else { $null }
        }
    } catch {
        return (& $makeTraceResult 'READ_FAILED' 'PARENT_LAUNCH_TRACE_READ_FAILED')
    }
}

function New-OV1LowResourceSupervisorLifecycleStageRecord {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$AttemptId,
        [Parameter(Mandatory = $true)][ValidateSet('JOB_TERMINATION_REQUESTED', 'JOB_TERMINATION_COMPLETED')][string]$Stage,
        [Parameter(Mandatory = $true)][ValidateRange(1, 8)][int]$Sequence,
        [Parameter(Mandatory = $true)][ValidateRange(1, 4)][int]$TerminationAttempt,
        [uint32]$ExitCode = 0
    )

    $timestampUtc = [DateTime]::UtcNow.ToString('o')
    $monotonicTicks = [Diagnostics.Stopwatch]::GetTimestamp()
    $monotonicFrequency = [Diagnostics.Stopwatch]::Frequency
    $record = [ordered]@{
        schema = 'ov1.low-resource-v1.supervisor-lifecycle-stage.v1'
        attempt_id = $AttemptId
        sequence = $Sequence
        termination_attempt = $TerminationAttempt
        stage = $Stage
        timestamp_utc = $timestampUtc
        monotonic_clock = 'STOPWATCH'
        monotonic_timestamp_ticks = $monotonicTicks
        monotonic_frequency = $monotonicFrequency
        exit_code = if ($Stage -eq 'JOB_TERMINATION_COMPLETED') { $ExitCode } else { $null }
    }
    return [pscustomobject]$record
}

function Write-OV1LowResourceSupervisorLifecycleStage {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][object]$Record
    )

    if ([string]$Record.schema -cne 'ov1.low-resource-v1.supervisor-lifecycle-stage.v1' -or
        [string]$Record.stage -notin @('JOB_TERMINATION_REQUESTED', 'JOB_TERMINATION_COMPLETED') -or
        [int]$Record.sequence -lt 1 -or [int]$Record.sequence -gt 8) {
        throw [ArgumentException]::new('Invalid supervisor lifecycle record.')
    }
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes((ConvertTo-Json -InputObject $Record -Compress) + "`n")
    $stream = [IO.File]::Open($Path, [IO.FileMode]::Append, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try {
        if (($stream.Length + $bytes.LongLength) -gt 4096) {
            throw [IO.InvalidDataException]::new('SUPERVISOR_LIFECYCLE_TRACE_LIMIT')
        }
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
    } finally { $stream.Dispose() }
    return $Record
}

function Read-OV1LowResourceSupervisorLifecycleTrace {
    [CmdletBinding()]
    param(
        [Parameter()][AllowNull()][string]$Path,
        [Parameter()][AllowNull()][string]$AttemptId,
        [ValidateRange(256, 4096)][int]$MaxBytes = 4096
    )

    if ([string]::IsNullOrWhiteSpace($Path) -or -not [IO.File]::Exists($Path)) {
        return [pscustomobject]@{ state = 'MISSING'; records = @(); error_code = $null }
    }
    try {
        if (([IO.FileInfo]::new($Path)).Length -gt $MaxBytes) {
            return [pscustomobject]@{ state = 'TOO_LARGE'; records = @(); error_code = 'TRACE_LIMIT' }
        }
        $text = [Text.UTF8Encoding]::new($false, $true).GetString([IO.File]::ReadAllBytes($Path))
        if (-not $text.EndsWith("`n", [StringComparison]::Ordinal)) {
            return [pscustomobject]@{ state = 'INVALID'; records = @(); error_code = 'TRAILING_PARTIAL_RECORD' }
        }
        $lines = @($text.Split([char[]]@([char]10), [StringSplitOptions]::RemoveEmptyEntries))
        if ($lines.Count -gt 8) {
            return [pscustomobject]@{ state = 'INVALID'; records = @(); error_code = 'TOO_MANY_RECORDS' }
        }
        $records = [Collections.Generic.List[object]]::new()
        $requests = 0
        $lastRequestedAttempt = 0
        $lastCompletedAttempt = 0
        $previousTicks = [long]0
        for ($index = 0; $index -lt $lines.Count; $index++) {
            $record = $lines[$index] | ConvertFrom-Json -ErrorAction Stop
            $sequence = [int]0
            $terminationAttempt = [int]0
            $ticks = [long]0
            $frequency = [long]0
            if ([string]$record.schema -cne 'ov1.low-resource-v1.supervisor-lifecycle-stage.v1' -or
                [string]$record.stage -notin @('JOB_TERMINATION_REQUESTED', 'JOB_TERMINATION_COMPLETED') -or
                [string]$record.monotonic_clock -cne 'STOPWATCH' -or
                [string]::IsNullOrWhiteSpace([string]$record.attempt_id) -or
                (-not [string]::IsNullOrWhiteSpace($AttemptId) -and [string]$record.attempt_id -cne $AttemptId) -or
                -not [int]::TryParse([string]$record.sequence, [ref]$sequence) -or $sequence -ne ($index + 1) -or
                -not [int]::TryParse([string]$record.termination_attempt, [ref]$terminationAttempt) -or
                -not [long]::TryParse([string]$record.monotonic_timestamp_ticks, [ref]$ticks) -or
                -not [long]::TryParse([string]$record.monotonic_frequency, [ref]$frequency) -or
                $ticks -le 0 -or $frequency -le 0 -or $ticks -lt $previousTicks -or
                [string]::IsNullOrWhiteSpace([string]$record.timestamp_utc)) {
                return [pscustomobject]@{ state = 'INVALID'; records = @($records.ToArray()); error_code = 'INVALID_RECORD_FIELDS' }
            }
            if ([string]$record.stage -eq 'JOB_TERMINATION_REQUESTED') {
                $requests++
                if ($terminationAttempt -ne $requests -or $terminationAttempt -gt 4 -or $null -ne $record.exit_code) {
                    return [pscustomobject]@{ state = 'INVALID'; records = @($records.ToArray()); error_code = 'INVALID_REQUEST_ORDER' }
                }
                $lastRequestedAttempt = $terminationAttempt
            } else {
                $exitCode = [uint32]0
                if ($terminationAttempt -ne $lastRequestedAttempt -or $terminationAttempt -le $lastCompletedAttempt -or
                    -not [uint32]::TryParse([string]$record.exit_code, [ref]$exitCode)) {
                    return [pscustomobject]@{ state = 'INVALID'; records = @($records.ToArray()); error_code = 'INVALID_COMPLETION_ORDER' }
                }
                $lastCompletedAttempt = $terminationAttempt
            }
            $previousTicks = $ticks
            $records.Add($record)
        }
        return [pscustomobject]@{ state = 'AVAILABLE'; records = @($records.ToArray()); error_code = $null }
    } catch {
        return [pscustomobject]@{ state = 'READ_FAILED'; records = @(); error_code = 'TRACE_READ_FAILED' }
    }
}

function Read-OV1LowResourceWriterStageTrace {
    [CmdletBinding()]
    param(
        [Parameter()][AllowNull()][string]$Path,
        [Parameter()][AllowNull()][string]$ExpectedAttemptId,
        [ValidateRange(256, 16384)][int]$MaxBytes = 8192
    )

    $allowedStages = @(
        'WRITER_PROCESS_ENTERED', 'ARGUMENTS_PARSED', 'ENVIRONMENT_READ', 'PRIORITY_READ',
        'PUBLICATION_STARTED', 'PUBLICATION_SUCCEEDED', 'WRITER_EXCEPTION', 'WRITER_EXITING'
    )
    if ([string]::IsNullOrWhiteSpace($Path) -or -not [IO.File]::Exists($Path)) {
        return [pscustomobject]@{ state = 'MISSING'; records = @(); latest_stage = $null; error_code = $null }
    }
    try {
        $info = [IO.FileInfo]::new($Path)
        if ($info.Length -gt $MaxBytes) {
            return [pscustomobject]@{ state = 'TOO_LARGE'; records = @(); latest_stage = $null }
        }
        $text = [Text.UTF8Encoding]::new($false, $true).GetString([IO.File]::ReadAllBytes($Path))
        if ($text.Length -eq 0) {
            return [pscustomobject]@{ state = 'TRAILING_PARTIAL'; records = @(); latest_stage = $null; error_code = 'EMPTY_TRACE' }
        }
        $hasFinalNewline = $text.EndsWith("`n", [StringComparison]::Ordinal)
        $lines = $text.Split([char[]]@([char]10), [StringSplitOptions]::None)
        $records = [Collections.Generic.List[object]]::new()
        $trailingPartial = $false
        $previousMonotonicTicks = [long]0
        $traceHasMonotonic = $null
        for ($lineIndex = 0; $lineIndex -lt $lines.Length; $lineIndex++) {
            $boundedLine = $lines[$lineIndex].Trim("`r")
            if ($lineIndex -eq ($lines.Length - 1) -and -not $hasFinalNewline) {
                $trailingPartial = -not [string]::IsNullOrWhiteSpace($boundedLine)
                break
            }
            if ([string]::IsNullOrWhiteSpace($boundedLine)) {
                if ($lineIndex -eq ($lines.Length - 1) -and $hasFinalNewline) { continue }
                return [pscustomobject]@{
                    state = 'INVALID'; records = @($records.ToArray())
                    latest_stage = if ($records.Count -gt 0) { [string]$records[$records.Count - 1].stage } else { $null }
                    error_code = 'EMPTY_RECORD'
                }
            }
            try { $record = $boundedLine | ConvertFrom-Json -ErrorAction Stop }
            catch {
                return [pscustomobject]@{
                    state = 'INVALID'; records = @($records.ToArray())
                    latest_stage = if ($records.Count -gt 0) { [string]$records[$records.Count - 1].stage } else { $null }
                    error_code = 'MALFORMED_RECORD'
                }
            }
            $writerPid = [uint32]0
            $hasMonotonicTicks = $null -ne $record.PSObject.Properties['monotonic_timestamp_ticks']
            $hasMonotonicFrequency = $null -ne $record.PSObject.Properties['monotonic_frequency']
            $hasMonotonicClock = $null -ne $record.PSObject.Properties['monotonic_clock']
            $monotonicTicks = [long]0
            $monotonicFrequency = [long]0
            if ([string]$record.stage -notin $allowedStages -or
                -not [uint32]::TryParse([string]$record.writer_pid, [ref]$writerPid) -or $writerPid -eq 0 -or
                [string]::IsNullOrWhiteSpace([string]$record.timestamp_utc) -or
                [string]$record.role -cne 'READINESS_WRITER' -or
                [string]::IsNullOrWhiteSpace([string]$record.attempt_id) -or
                (-not [string]::IsNullOrWhiteSpace($ExpectedAttemptId) -and
                    [string]$record.attempt_id -cne $ExpectedAttemptId)) {
                return [pscustomobject]@{
                    state = 'INVALID'; records = @($records.ToArray())
                    latest_stage = if ($records.Count -gt 0) { [string]$records[$records.Count - 1].stage } else { $null }
                    error_code = 'INVALID_RECORD_FIELDS'
                }
            }
            if ($hasMonotonicTicks -ne $hasMonotonicFrequency -or
                ($hasMonotonicTicks -and (-not $hasMonotonicClock -or [string]$record.monotonic_clock -cne 'STOPWATCH')) -or
                ($hasMonotonicTicks -and (
                    -not [long]::TryParse([string]$record.monotonic_timestamp_ticks, [ref]$monotonicTicks) -or
                    -not [long]::TryParse([string]$record.monotonic_frequency, [ref]$monotonicFrequency) -or
                    $monotonicTicks -le 0 -or $monotonicFrequency -le 0)) -or
                ($null -ne $traceHasMonotonic -and $traceHasMonotonic -ne $hasMonotonicTicks)) {
                return [pscustomobject]@{
                    state = 'INVALID'; records = @($records.ToArray())
                    latest_stage = if ($records.Count -gt 0) { [string]$records[$records.Count - 1].stage } else { $null }
                    error_code = 'INVALID_MONOTONIC_FIELDS'
                }
            }
            if ($hasMonotonicTicks) {
                if ($monotonicTicks -lt $previousMonotonicTicks) {
                    return [pscustomobject]@{
                        state = 'INVALID'; records = @($records.ToArray())
                        latest_stage = if ($records.Count -gt 0) { [string]$records[$records.Count - 1].stage } else { $null }
                        error_code = 'MONOTONIC_ORDER_REGRESSION'
                    }
                }
                $previousMonotonicTicks = $monotonicTicks
            }
            $traceHasMonotonic = $hasMonotonicTicks
            if ($records.Count -ge 9) {
                return [pscustomobject]@{
                    state = 'INVALID'; records = @($records.ToArray())
                    latest_stage = [string]$records[$records.Count - 1].stage
                    error_code = 'TOO_MANY_RECORDS'
                }
            }
            $records.Add($record)
        }
        $latest = if ($records.Count -gt 0) { [string]$records[$records.Count - 1].stage } else { $null }
        return [pscustomobject]@{
            state = if ($trailingPartial) { 'TRAILING_PARTIAL' } else { 'AVAILABLE' }
            records = @($records.ToArray()); latest_stage = $latest
            error_code = if ($trailingPartial) { 'TRAILING_PARTIAL_RECORD' } else { $null }
        }
    } catch {
        return [pscustomobject]@{ state = 'READ_FAILED'; records = @(); latest_stage = $null; error_code = 'WRITER_STAGE_TRACE_READ_FAILED' }
    }
}

function Set-OV1LowResourceProcessRoles {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][object]$Snapshot,
        [Parameter(Mandatory = $true)][uint32]$RootPid,
        [Parameter(Mandatory = $true)][uint32]$WriterPid,
        [Parameter(Mandatory = $true)][string]$ExpectedExecutable,
        [Parameter(Mandatory = $true)][string]$ParentScriptPath,
        [Parameter(Mandatory = $true)][string]$WriterScriptPath
    )

    foreach ($row in @($Snapshot.processes)) {
        $role = 'UNKNOWN'
        if ([uint32]$row.pid -eq $RootPid) {
            $role = 'EXPECTED_POWERSHELL_ROOT'
        } elseif ($WriterPid -gt 0 -and [uint32]$row.pid -eq $WriterPid) {
            $role = 'EXPECTED_READINESS_WRITER'
        } elseif (-not [string]::IsNullOrWhiteSpace([string]$row.image_path) -and
            [string]$row.image_path -ne 'UNKNOWN' -and
            -not [string]::IsNullOrWhiteSpace([string]$row.command_line) -and
            [string]$row.command_line -ne 'UNKNOWN') {
            if ([string]::Equals([string]$row.image_path, $ExpectedExecutable, [StringComparison]::OrdinalIgnoreCase) -and
                (([string]$row.command_line).IndexOf($ParentScriptPath, [StringComparison]::OrdinalIgnoreCase) -ge 0 -or
                 ([string]$row.command_line).IndexOf($WriterScriptPath, [StringComparison]::OrdinalIgnoreCase) -ge 0)) {
                $role = 'POWERSHELL_HELPER_OR_LAUNCHER'
            } elseif (-not [string]::Equals([string]$row.image_path, $ExpectedExecutable, [StringComparison]::OrdinalIgnoreCase)) {
                $role = 'UNEXPECTED_EXECUTABLE'
            } else {
                $role = 'EXPECTED_EXECUTABLE_UNCLASSIFIED'
            }
        }
        $row | Add-Member -MemberType NoteProperty -Name process_role -Value $role -Force
        $row | Add-Member -MemberType NoteProperty -Name job_membership_observed -Value $true -Force
    }
    return $Snapshot
}

function Wait-OV1LowResourceReadiness {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][uint32]$RootPid,
        [Parameter(Mandatory = $true)][uint32]$ExpectedLogicalProcessorCount,
        [Parameter(Mandatory = $true)][uint32]$ExpectedCpuRate,
        [Parameter(Mandatory = $true)][string[]]$ThreadNames,
        [Parameter(Mandatory = $true)][scriptblock]$Observe,
        [ValidateRange(1, 2000)][int]$TimeoutMilliseconds = 1500,
        [ValidateRange(1, 100)][int]$PollIntervalMilliseconds = 25,
        [Parameter()][AllowNull()][string]$WriterPidPath,
        [Parameter()][AllowNull()][string]$WriterStageTracePath,
        [Parameter()][AllowNull()][string]$ParentLaunchTracePath,
        [Parameter()][AllowNull()][string]$AttemptId,
        [Parameter()][AllowNull()][scriptblock]$WriterIsAlive,
        [scriptblock]$NowElapsedMilliseconds,
        [scriptblock]$Pause
    )

    # READINESS_TIMEOUT_1500MS=UNQUALIFIED_TEST_BOUND. Reuse this same bound
    # independently for each causal phase until separately qualified.
    $pollTraceMaxRecords = 64
    $pollTraceMaxBytes = 65536
    $phaseHistoryMaxEntries = 3
    $readinessMonotonicOriginTicks = [Diagnostics.Stopwatch]::GetTimestamp()
    $state = [pscustomobject]@{
        timer = [Diagnostics.Stopwatch]::StartNew()
        phase = 'PRE_LAUNCH'
        phase_started_elapsed_ms = [long]0
        phase_started_monotonic_ticks = [Diagnostics.Stopwatch]::GetTimestamp()
        overall_elapsed_ms = [long]0
        phase_history = [Collections.Generic.List[object]]::new()
        timeout_phase = $null
        timeout_causal_state = $null
        timeout_phase_elapsed_ms = $null
        timeout_overall_elapsed_ms = $null
        established_writer_pid = [uint32]0
        stages = [Collections.Generic.List[string]]::new()
        poll_trace = [Collections.Generic.List[object]]::new()
        poll_trace_bytes = 2 # Reserve the serialized array brackets.
        poll_trace_truncated = $false
        saw_job_member_active = $false
        last_observation = $null
        last_snapshot = $null
        last_artifact = $null
        last_attribution = $null
        last_stage_trace = [pscustomobject]@{ state = 'MISSING'; records = @(); latest_stage = $null; error_code = $null }
        last_parent_launch_trace = [pscustomobject]@{
            state = 'MISSING'; records = @(); returned_child_pid = [uint32]0
            launch_exception = $false; publication_exception = $false
            publication_succeeded = $false; latest_stage = $null; error_code = $null
        }
        failure_code = $null
        last_error = $null
        observation_count = 0
    }
    $state.phase_history.Add([pscustomobject]@{
        phase = 'PRE_LAUNCH'
        phase_started_elapsed_ms = [long]0
        phase_ended_elapsed_ms = $null
        phase_timeout_ms = $TimeoutMilliseconds
    })
    $addStage = {
        param([string]$Name)
        if (-not $state.stages.Contains($Name)) { $state.stages.Add($Name) }
    }.GetNewClosure()
    $elapsed = {
        if ($null -ne $NowElapsedMilliseconds) { return [long](& $NowElapsedMilliseconds) }
        return [long]$state.timer.ElapsedMilliseconds
    }.GetNewClosure()
    $monotonicOriginElapsed = [long](& $elapsed)
    $sampleOverallElapsed = {
        $sample = [long](& $elapsed) - $monotonicOriginElapsed
        if ($sample -lt $state.overall_elapsed_ms) {
            # A clock sample or injected observation must never move an active
            # budget backwards and thereby extend it.
            $sample = $state.overall_elapsed_ms
        }
        $state.overall_elapsed_ms = $sample
        return $sample
    }.GetNewClosure()
    $advancePhase = {
        param([string]$NextPhase, [long]$AtElapsedMilliseconds)
        $phaseRank = @{ PRE_LAUNCH = 0; EXPLICIT_ATTRIBUTION = 1; WRITER_READINESS = 2 }
        if (-not $phaseRank.ContainsKey($NextPhase) -or
            $phaseRank[$NextPhase] -le $phaseRank[[string]$state.phase]) { return }
        $currentRecord = $state.phase_history[$state.phase_history.Count - 1]
        $currentRecord.phase_ended_elapsed_ms = $AtElapsedMilliseconds
        $state.phase = $NextPhase
        $state.phase_started_elapsed_ms = $AtElapsedMilliseconds
        $state.phase_started_monotonic_ticks = [Diagnostics.Stopwatch]::GetTimestamp()
        if ($state.phase_history.Count -ge $phaseHistoryMaxEntries) {
            throw [InvalidOperationException]::new('READINESS_PHASE_HISTORY_BOUND_EXCEEDED')
        }
        $state.phase_history.Add([pscustomobject]@{
            phase = $NextPhase
            phase_started_elapsed_ms = $AtElapsedMilliseconds
            phase_ended_elapsed_ms = $null
            phase_timeout_ms = $TimeoutMilliseconds
        })
    }.GetNewClosure()
    $pauseFor = {
        param([int]$Milliseconds)
        if ($null -ne $Pause) { & $Pause $Milliseconds }
        else { Start-Sleep -Milliseconds $Milliseconds }
    }.GetNewClosure()
    $finish = {
        param([string]$ResultState, [string]$ResultStage, [string]$Detail)
        $state.timer.Stop()
        $finalOverallElapsed = [long](& $sampleOverallElapsed)
        $finalPhaseElapsed = [long]($finalOverallElapsed - $state.phase_started_elapsed_ms)
        $currentPhaseRecord = $state.phase_history[$state.phase_history.Count - 1]
        if ($null -eq $currentPhaseRecord.phase_ended_elapsed_ms) {
            $currentPhaseRecord.phase_ended_elapsed_ms = $finalOverallElapsed
        }
        $attribution = $state.last_attribution
        $stageTrace = $state.last_stage_trace
        $failureCode = $state.failure_code
        if ([string]::IsNullOrWhiteSpace($failureCode)) { $failureCode = $ResultState }
        [pscustomobject]@{
            state = $ResultState
            stage = $ResultStage
            detail = $Detail
            failure_code = $failureCode
            terminal_reason = if ($ResultStage -eq 'READINESS_TIMEOUT') { 'READINESS_TIMEOUT' } else { $ResultStage }
            stages = @($state.stages.ToArray())
            elapsed_milliseconds = $finalOverallElapsed
            overall_elapsed_ms = $finalOverallElapsed
            phase = $state.phase
            phase_started_elapsed_ms = $state.phase_started_elapsed_ms
            phase_elapsed_ms = $finalPhaseElapsed
            phase_timeout_ms = $TimeoutMilliseconds
            phase_history = @($state.phase_history.ToArray())
            phase_history_max_entries = $phaseHistoryMaxEntries
            timeout_phase = $state.timeout_phase
            timeout_phase_started_elapsed_ms = if ($null -ne $state.timeout_phase) { $state.phase_started_elapsed_ms } else { $null }
            timeout_phase_elapsed_ms = $state.timeout_phase_elapsed_ms
            timeout_overall_elapsed_ms = $state.timeout_overall_elapsed_ms
            timeout_causal_state = $state.timeout_causal_state
            observation_count = $state.observation_count
            descendant_pid = if ($null -ne $attribution) { [uint32]$attribution.expected_writer_pid } else { [uint32]0 }
            expected_writer_role = if ($null -ne $attribution) { $attribution.expected_writer_role } else { 'READINESS_WRITER' }
            expected_writer_pid = if ($null -ne $attribution) { [uint32]$attribution.expected_writer_pid } else { [uint32]0 }
            writer_pid_source = if ($null -ne $attribution) { $attribution.writer_pid_source } else { 'UNKNOWN' }
            parent_returned_pid = if ($null -ne $attribution) { [uint32]$attribution.parent_returned_pid } else { [uint32]0 }
            parent_attribution_state = if ($null -ne $attribution) { $attribution.parent_attribution_state } else { 'UNKNOWN' }
            explicit_pid_attribution_pending = if ($null -ne $attribution) { [bool]$attribution.explicit_pid_attribution_pending } else { $true }
            pid_file_present = if ($null -ne $attribution) { [bool]$attribution.pid_file_present } else { $false }
            pid_file_value = if ($null -ne $attribution) { $attribution.pid_file_value } else { $null }
            pid_file_read_time = if ($null -ne $attribution) { $attribution.pid_file_read_time } else { $null }
            attribution_state = if ($null -ne $attribution) { $attribution.attribution_state } else { 'UNKNOWN' }
            descendant_job_member_active = $state.saw_job_member_active
            latest_snapshot = $state.last_snapshot
            artifact = $state.last_artifact
            writer_stage_trace_state = $stageTrace.state
            writer_stage_trace = @($stageTrace.records)
            writer_stage_if_known = $stageTrace.latest_stage
            parent_launch_trace_state = $state.last_parent_launch_trace.state
            parent_launch_trace = @($state.last_parent_launch_trace.records)
            parent_launch_stage_if_known = $state.last_parent_launch_trace.latest_stage
            parent_returned_child_pid = [uint32]$state.last_parent_launch_trace.returned_child_pid
            poll_trace = @($state.poll_trace.ToArray())
            poll_trace_max_records = $pollTraceMaxRecords
            poll_trace_max_bytes = $pollTraceMaxBytes
            poll_trace_truncated = $state.poll_trace_truncated
            readiness_timeout_milliseconds = $TimeoutMilliseconds
            readiness_timeout_status = 'UNQUALIFIED_TEST_BOUND'
            supervisor_error = $state.last_error
        }
    }.GetNewClosure()

    while ($true) {
        $phaseAtObservation = [string]$state.phase
        $phaseStartedTicksAtObservation = [long]$state.phase_started_monotonic_ticks
        try {
            $state.last_observation = & $Observe
            $state.observation_count++
            if ($null -eq $state.last_observation -or $null -eq $state.last_observation.snapshot) {
                return (& $finish 'SUPERVISOR_FAILURE' 'SUPERVISOR_FAILURE' 'Snapshot observation was empty.')
            }
            $state.last_snapshot = $state.last_observation.snapshot
            $snapshot = $state.last_snapshot
            $sampleTicks = [long]0
            $sampleFrequency = [long]0
            $hasMonotonicSample = $null -ne $snapshot.PSObject.Properties['monotonic_timestamp_ticks'] -and
                $null -ne $snapshot.PSObject.Properties['monotonic_frequency'] -and
                [long]::TryParse([string]$snapshot.monotonic_timestamp_ticks, [ref]$sampleTicks) -and
                [long]::TryParse([string]$snapshot.monotonic_frequency, [ref]$sampleFrequency) -and
                $sampleTicks -gt 0 -and $sampleFrequency -gt 0
            $readinessObservation = [ordered]@{
                poll_index = [uint32]$state.observation_count
                sample_index = if ($null -ne $snapshot.PSObject.Properties['sample_index']) { $snapshot.sample_index } else { $null }
                timestamp_utc = if ($null -ne $snapshot.PSObject.Properties['sampled_at_utc']) { $snapshot.sampled_at_utc } else { $null }
                monotonic_clock = if ($hasMonotonicSample -and $null -ne $snapshot.PSObject.Properties['monotonic_clock']) { $snapshot.monotonic_clock } else { $null }
                monotonic_timestamp_ticks = if ($hasMonotonicSample) { $sampleTicks } else { $null }
                monotonic_frequency = if ($hasMonotonicSample) { $sampleFrequency } else { $null }
                monotonic_elapsed_ms = if ($hasMonotonicSample) {
                    [Math]::Round(([double]($sampleTicks - $readinessMonotonicOriginTicks) * 1000.0) / $sampleFrequency, 3)
                } else { $null }
                phase = $phaseAtObservation
                phase_elapsed_ms = if ($hasMonotonicSample -and $sampleTicks -ge $phaseStartedTicksAtObservation) {
                    [Math]::Round(([double]($sampleTicks - $phaseStartedTicksAtObservation) * 1000.0) / $sampleFrequency, 3)
                } else { $null }
                timing_state = if ($hasMonotonicSample) { 'NATIVE_MONOTONIC_SAMPLE' } else { 'UNKNOWN' }
            }
            $snapshot | Add-Member -MemberType NoteProperty -Name readiness_observation `
                -Value ([pscustomobject]$readinessObservation) -Force
        } catch {
            $state.last_error = $_.Exception.ToString()
            return (& $finish 'SUPERVISOR_FAILURE' 'SUPERVISOR_FAILURE' $state.last_error)
        }

        $snapshot = $state.last_snapshot
        $pidFilePresent = $false
        $pidFileValue = $null
        $pidFileReadTime = [DateTime]::UtcNow.ToString('o')
        $pidFileReadFailure = $null
        if (-not [string]::IsNullOrWhiteSpace($WriterPidPath) -and [IO.File]::Exists($WriterPidPath)) {
            $pidFilePresent = $true
            try {
                $pidInfo = [IO.FileInfo]::new($WriterPidPath)
                if ($pidInfo.Length -gt 32) { $pidFileValue = '<OVERSIZE>' }
                else { $pidFileValue = [IO.File]::ReadAllText($WriterPidPath, [Text.UTF8Encoding]::new($false)) }
            } catch { $pidFileReadFailure = 'PID_FILE_READ_FAILED' }
        }
        $state.last_parent_launch_trace = Read-OV1LowResourceParentLaunchTrace `
            -Path $ParentLaunchTracePath -AttemptId $AttemptId -ExpectedParentPid $RootPid -MaxBytes 8192
        if ($state.last_parent_launch_trace.state -in @('INVALID', 'TOO_LARGE', 'READ_FAILED')) {
            $state.failure_code = 'PARENT_LAUNCH_TRACE_INVALID'
            return (& $finish 'SUPERVISOR_FAILURE' 'PARENT_LAUNCH_TRACE_INVALID' $state.last_parent_launch_trace.error_code)
        }
        $state.last_attribution = Resolve-OV1LowResourceWriterAttribution `
            -Snapshot $snapshot -RootPid $RootPid -PidFilePresent $pidFilePresent `
            -PidFileValue $pidFileValue -PidFileReadTime $pidFileReadTime `
            -ParentLaunchTrace $state.last_parent_launch_trace
        if ($null -ne $pidFileReadFailure) {
            $state.last_attribution.attribution_state = 'WRITER_IDENTITY_INVALID'
            $state.last_attribution.attribution_detail = $pidFileReadFailure
        }
        $overallElapsedNow = [long](& $sampleOverallElapsed)
        $launchStartedObserved = @($state.last_parent_launch_trace.records | Where-Object {
            [string]$_.stage -ceq 'PARENT_CHILD_LAUNCH_STARTED'
        }).Count -gt 0
        if ($launchStartedObserved) {
            & $advancePhase 'EXPLICIT_ATTRIBUTION' $overallElapsedNow
        }
        if ($state.phase -eq 'EXPLICIT_ATTRIBUTION' -and
            $state.last_attribution.attribution_state -eq 'ATTRIBUTED' -and
            [uint32]$state.last_attribution.expected_writer_pid -gt 0) {
            $state.established_writer_pid = [uint32]$state.last_attribution.expected_writer_pid
            & $advancePhase 'WRITER_READINESS' $overallElapsedNow
        }
        $state.last_stage_trace = Read-OV1LowResourceWriterStageTrace `
            -Path $WriterStageTracePath -ExpectedAttemptId $AttemptId -MaxBytes 8192
        $expectedWriterPid = [uint32]$state.last_attribution.expected_writer_pid
        $writerStageRecords = @($state.last_stage_trace.records | Where-Object {
            [uint32]$_.writer_pid -eq $expectedWriterPid
        })
        $latestWriterStage = if ($writerStageRecords.Count -gt 0) {
            [string]$writerStageRecords[$writerStageRecords.Count - 1].stage
        } else { $null }
        if ($writerStageRecords.Count -gt 0) {
            $state.last_stage_trace = [pscustomobject]@{
                state = $state.last_stage_trace.state
                records = $writerStageRecords
                latest_stage = $latestWriterStage
                error_code = $state.last_stage_trace.error_code
            }
        } elseif ($state.last_stage_trace.records.Count -gt 0 -and $expectedWriterPid -gt 0) {
            $state.last_stage_trace = [pscustomobject]@{
                state = 'WRITER_IDENTITY_MISMATCH'
                records = @()
                latest_stage = $null
                error_code = 'WRITER_IDENTITY_MISMATCH'
            }
        }
        if ($state.last_stage_trace.state -in @('INVALID', 'TOO_LARGE', 'READ_FAILED')) {
            $state.failure_code = 'WRITER_STAGE_TRACE_INVALID'
            return (& $finish 'SUPERVISOR_FAILURE' 'WRITER_STAGE_TRACE_INVALID' ([string]$state.last_stage_trace.error_code))
        }
        $requiredWriterSuccessStages = @(
            'WRITER_PROCESS_ENTERED', 'ARGUMENTS_PARSED', 'ENVIRONMENT_READ',
            'PRIORITY_READ', 'PUBLICATION_STARTED', 'PUBLICATION_SUCCEEDED'
        )
        $nextRequiredStage = 0
        foreach ($writerStage in $writerStageRecords) {
            if ($nextRequiredStage -lt $requiredWriterSuccessStages.Count -and
                [string]$writerStage.stage -ceq $requiredWriterSuccessStages[$nextRequiredStage]) {
                $nextRequiredStage++
            }
        }
        $writerSuccessStagesComplete = $nextRequiredStage -eq $requiredWriterSuccessStages.Count

        $rows = @($snapshot.processes)
        $activePids = @($rows | Where-Object { [long]$_.exit_filetime -eq 0 } | ForEach-Object { [uint32]$_.pid })
        $writerAlive = $false
        if ($null -ne $WriterIsAlive -and $expectedWriterPid -gt 0) {
            try { $writerAlive = [bool](& $WriterIsAlive $expectedWriterPid) } catch { $writerAlive = $false }
        } elseif ($null -ne $state.last_observation.PSObject.Properties['descendant_alive']) {
            $writerAlive = [bool]$state.last_observation.descendant_alive
        }
        $artifactExists = [IO.File]::Exists($Path)
        $artifactSize = if ($artifactExists) { [long]([IO.FileInfo]::new($Path).Length) } else { [long]0 }
        $cpuProcessRows = @($rows | ForEach-Object {
            [ordered]@{
                pid = $_.pid
                parent_pid = $_.parent_pid
                creation_filetime = $_.creation_filetime
                exit_filetime = $_.exit_filetime
                process_active = ([long]$_.exit_filetime -eq 0)
                process_role = if ($null -ne $_.PSObject.Properties['process_role']) { $_.process_role } else { 'UNKNOWN' }
                user_cpu_100ns = if ($null -ne $_.PSObject.Properties['user_cpu_100ns']) { $_.user_cpu_100ns } else { $null }
                kernel_cpu_100ns = if ($null -ne $_.PSObject.Properties['kernel_cpu_100ns']) { $_.kernel_cpu_100ns } else { $null }
                total_cpu_100ns = if ($null -ne $_.PSObject.Properties['total_cpu_100ns']) { $_.total_cpu_100ns } else { $null }
            }
        })
        $pollRecord = [ordered]@{
            poll_index = $state.observation_count
            timestamp_utc = [DateTime]::UtcNow.ToString('o')
            sample_index = $readinessObservation.sample_index
            accounting_sample_timestamp_utc = $readinessObservation.timestamp_utc
            monotonic_timestamp_ticks = $readinessObservation.monotonic_timestamp_ticks
            monotonic_clock = $readinessObservation.monotonic_clock
            monotonic_frequency = $readinessObservation.monotonic_frequency
            monotonic_elapsed_ms = $readinessObservation.monotonic_elapsed_ms
            readiness_phase_at_sample = $readinessObservation.phase
            readiness_phase_elapsed_ms = $readinessObservation.phase_elapsed_ms
            cpu_time_unit = '100ns'
            logical_processor_count = $snapshot.logical_processor_count
            cpu_rate_control_flags = $snapshot.cpu_rate_control_flags
            cpu_rate_basis_points = $snapshot.cpu_rate_basis_points
            cpu_budget_cores = if ($null -ne $snapshot.PSObject.Properties['cpu_budget_cores']) { $snapshot.cpu_budget_cores } else { $null }
            job_total_user_time_100ns = if ($null -ne $snapshot.PSObject.Properties['job_total_user_time_100ns']) { $snapshot.job_total_user_time_100ns } else { $null }
            job_total_kernel_time_100ns = if ($null -ne $snapshot.PSObject.Properties['job_total_kernel_time_100ns']) { $snapshot.job_total_kernel_time_100ns } else { $null }
            job_this_period_total_user_time_100ns = if ($null -ne $snapshot.PSObject.Properties['job_this_period_total_user_time_100ns']) { $snapshot.job_this_period_total_user_time_100ns } else { $null }
            job_this_period_total_kernel_time_100ns = if ($null -ne $snapshot.PSObject.Properties['job_this_period_total_kernel_time_100ns']) { $snapshot.job_this_period_total_kernel_time_100ns } else { $null }
            job_total_processes = $snapshot.job_total_processes
            job_active_processes = $snapshot.job_active_processes
            job_terminated_processes = if ($null -ne $snapshot.PSObject.Properties['job_terminated_processes']) { $snapshot.job_terminated_processes } else { $null }
            process_accounting_complete = [bool]$snapshot.complete
            accounting_processes = $cpuProcessRows
            elapsed_ms = $overallElapsedNow
            overall_elapsed_ms = $overallElapsedNow
            phase = $state.phase
            phase_started_elapsed_ms = $state.phase_started_elapsed_ms
            phase_elapsed_ms = [long]($overallElapsedNow - $state.phase_started_elapsed_ms)
            phase_timeout_ms = $TimeoutMilliseconds
            selected_writer_pid = $expectedWriterPid
            writer_pid_source = $state.last_attribution.writer_pid_source
            parent_attribution_state = $state.last_attribution.parent_attribution_state
            explicit_pid_attribution_pending = [bool]$state.last_attribution.explicit_pid_attribution_pending
            parent_returned_child_pid = [uint32]$state.last_parent_launch_trace.returned_child_pid
            parent_launch_stage_if_known = $state.last_parent_launch_trace.latest_stage
            active_job_pids = @($activePids | Select-Object -First 32)
            active_job_pids_truncated = ($activePids.Count -gt 32)
            active_job_pid_count = $activePids.Count
            artifact_exists = $artifactExists
            artifact_size = $artifactSize
            writer_stage_if_known = $latestWriterStage
        }
        $pollBytes = [Text.UTF8Encoding]::new($false).GetByteCount(($pollRecord | ConvertTo-Json -Depth 4 -Compress)) +
            [int]($state.poll_trace.Count -gt 0) # Reserve each serialized array comma.
        if ($state.poll_trace.Count -lt $pollTraceMaxRecords -and
            ($state.poll_trace_bytes + $pollBytes) -le $pollTraceMaxBytes) {
            $state.poll_trace.Add([pscustomobject]$pollRecord)
            $state.poll_trace_bytes += $pollBytes
        } else { $state.poll_trace_truncated = $true }

        if ($state.last_attribution.attribution_state -eq 'AMBIGUOUS_WRITER') {
            & $addStage 'AMBIGUOUS_WRITER'
            $state.failure_code = 'WRITER_IDENTITY_AMBIGUOUS'
            return (& $finish 'WRITER_IDENTITY_AMBIGUOUS' 'AMBIGUOUS_WRITER' $state.last_attribution.attribution_detail)
        }
        if ($state.last_attribution.attribution_state -eq 'PARENT_LAUNCH_EXCEPTION') {
            $state.failure_code = 'PARENT_LAUNCH_EXCEPTION'
            return (& $finish 'PARENT_LAUNCH_EXCEPTION' 'PARENT_LAUNCH_EXCEPTION' 'Start-Process failed before returning a child process.')
        }
        if ($state.last_attribution.attribution_state -eq 'PID_PUBLICATION_EXCEPTION') {
            $state.failure_code = 'PID_PUBLICATION_EXCEPTION'
            return (& $finish 'PID_PUBLICATION_EXCEPTION' 'PID_PUBLICATION_EXCEPTION' 'The returned writer PID could not be published to the PID file.')
        }
        if ($state.last_attribution.attribution_state -eq 'WRITER_IDENTITY_INVALID' -or
            $state.last_stage_trace.state -eq 'WRITER_IDENTITY_MISMATCH') {
            $state.failure_code = 'PUBLICATION_INVALID'
            return (& $finish 'DESCENDANT_ENVIRONMENT_PUBLICATION_INVALID' 'WRITER_IDENTITY_INVALID' 'Writer PID or stage trace identity is invalid.')
        }
        if ($state.phase -eq 'WRITER_READINESS' -and
            ($state.last_attribution.attribution_state -ne 'ATTRIBUTED' -or
                [uint32]$state.last_attribution.expected_writer_pid -ne $state.established_writer_pid)) {
            $state.failure_code = 'PARENT_LAUNCH_TRACE_REGRESSION'
            return (& $finish 'SUPERVISOR_FAILURE' 'PARENT_LAUNCH_TRACE_REGRESSION' 'Previously established writer identity is no longer supported by the current parent/PID evidence.')
        }

        if ($snapshot.resource_profile_id -cne 'LOW_RESOURCE_V1' -or
            [uint32]$snapshot.logical_processor_count -ne $ExpectedLogicalProcessorCount -or
            [uint32]$snapshot.cpu_rate_control_flags -ne 5 -or
            [uint32]$snapshot.cpu_rate_basis_points -ne $ExpectedCpuRate) {
            $state.failure_code = 'CPU_POLICY_FAILURE'
            return (& $finish 'CPU_POLICY_FAILURE' 'CPU_POLICY_FAILURE' 'Live Job CPU policy differs from the expected hard cap.')
        }
        if ([uint32]$snapshot.process_priority_class -ne 16384 -or
            [string]$snapshot.process_priority_name -cne 'BELOW_NORMAL') {
            $state.failure_code = 'PRIORITY_MISMATCH'
            return (& $finish 'PRIORITY_MISMATCH' 'PRIORITY_MISMATCH' 'Live Job priority differs from BELOW_NORMAL.')
        }
        $nativeEnvironment = $snapshot.child_thread_environment
        $nativeEnvironmentResult = Get-OV1LowResourceNativeThreadEnvironment `
            -NativeEnvironment $nativeEnvironment -ThreadNames $ThreadNames
        if ($nativeEnvironmentResult.state -ne 'VALID') {
            $state.failure_code = $nativeEnvironmentResult.state
            return (& $finish $nativeEnvironmentResult.state $nativeEnvironmentResult.state $nativeEnvironmentResult.detail)
        }

        $rootRow = $rows | Where-Object { [uint32]$_.pid -eq $RootPid } | Select-Object -First 1
        if ($null -eq $rootRow) {
            $state.failure_code = 'SUPERVISOR_FAILURE'
            return (& $finish 'SUPERVISOR_FAILURE' 'SUPERVISOR_FAILURE' 'Root process is absent from its Job Object snapshot.')
        }
        if ([uint32]$rootRow.priority_class -ne 16384) {
            $state.failure_code = 'PRIORITY_MISMATCH'
            return (& $finish 'PRIORITY_MISMATCH' 'PRIORITY_MISMATCH' 'Retained root process is not BELOW_NORMAL.')
        }

        $descendantPid = $expectedWriterPid
        $descendantRow = $null
        if ($descendantPid -gt 0) {
            & $addStage 'PROCESS_CREATED'
            $descendantRow = $rows | Where-Object { [uint32]$_.pid -eq $descendantPid } | Select-Object -First 1
        }
        if ($null -ne $descendantRow) {
            if ([uint32]$descendantRow.parent_pid -ne $RootPid) {
                $state.failure_code = 'JOB_CONTAINMENT_FAILURE'
                return (& $finish 'JOB_CONTAINMENT_FAILURE' 'JOB_CONTAINMENT_FAILURE' 'Descendant parent identity differs from the supervised root.')
            }
            if ([uint32]$descendantRow.priority_class -ne 16384) {
                $state.failure_code = 'PRIORITY_MISMATCH'
                return (& $finish 'PRIORITY_MISMATCH' 'PRIORITY_MISMATCH' 'Retained descendant is not BELOW_NORMAL.')
            }
            if ([long]$descendantRow.exit_filetime -eq 0) {
                $state.saw_job_member_active = $true
                & $addStage 'JOB_MEMBER_ACTIVE'
            }
        }

        $writerException = @($writerStageRecords | Where-Object { [string]$_.stage -eq 'WRITER_EXCEPTION' }).Count -gt 0
        if ($writerException) {
            $state.failure_code = 'WRITER_EXCEPTION'
            return (& $finish 'WRITER_EXCEPTION' 'WRITER_EXCEPTION' 'The readiness writer recorded a compact typed exception.')
        }

        $artifactResult = if ($descendantPid -gt 0) {
            Test-OV1LowResourceReadinessArtifact -Path $Path -ExpectedPid $descendantPid `
                -ThreadNames $ThreadNames -ExpectedAttemptId $AttemptId -ExpectedRole 'READINESS_WRITER'
        } else {
            [pscustomobject]@{ state = 'NOT_PUBLISHED'; detail = $null; artifact = $null }
        }
        if ($artifactResult.state -eq 'DESCENDANT_ENVIRONMENT_PUBLICATION_INVALID') {
            $state.failure_code = 'PUBLICATION_INVALID'
            return (& $finish $artifactResult.state 'PUBLICATION_INVALID' $artifactResult.detail)
        }
        if ($artifactResult.state -in @('THREAD_LIMIT_MISMATCH', 'PRIORITY_MISMATCH')) {
            $state.failure_code = $artifactResult.state
            return (& $finish $artifactResult.state $artifactResult.state $artifactResult.detail)
        }
        if ($artifactResult.state -eq 'DESCENDANT_READY') {
            $state.last_artifact = $artifactResult.artifact
            if ($null -eq $descendantRow) {
                if ($writerAlive) {
                    # The Job notification may trail process creation; keep polling until
                    # membership is observed or the bounded readiness deadline expires.
                } else {
                    $state.failure_code = 'JOB_CONTAINMENT_FAILURE'
                    return (& $finish 'JOB_CONTAINMENT_FAILURE' 'JOB_CONTAINMENT_FAILURE' 'Published descendant is not retained as a Job member.')
                }
            } elseif (-not $writerSuccessStagesComplete) {
                # The artifact can become visible just before the final append.
                # Do not report readiness until the complete successful stage path is durable.
            } else {
                & $addStage 'DESCENDANT_READY'
                $state.failure_code = $null
                return (& $finish 'DESCENDANT_READY' 'DESCENDANT_READY' $null)
            }
        }
        $publicationSucceeded = @($writerStageRecords | Where-Object { [string]$_.stage -eq 'PUBLICATION_SUCCEEDED' }).Count -gt 0
        if ($publicationSucceeded -and $artifactResult.state -eq 'NOT_PUBLISHED') {
            $state.failure_code = 'PUBLICATION_INVALID'
            return (& $finish 'DESCENDANT_ENVIRONMENT_PUBLICATION_INVALID' 'PUBLICATION_INVALID' 'Writer recorded publication success but the artifact is absent.')
        }
        if ($null -ne $descendantRow -and [long]$descendantRow.exit_filetime -gt 0 -and
            $artifactResult.state -eq 'NOT_PUBLISHED') {
            $state.failure_code = 'WRITER_EXITED_BEFORE_READY'
            return (& $finish 'DESCENDANT_EXITED_BEFORE_READY' 'WRITER_EXITED_BEFORE_READY' 'Readiness writer exited before publishing a valid artifact.')
        }

        $phaseElapsedNow = [long]($overallElapsedNow - $state.phase_started_elapsed_ms)
        if ($phaseElapsedNow -ge $TimeoutMilliseconds) {
            $state.timeout_phase = $state.phase
            $state.timeout_phase_elapsed_ms = $phaseElapsedNow
            $state.timeout_overall_elapsed_ms = $overallElapsedNow
            $state.timeout_causal_state = switch ($state.phase) {
                'PRE_LAUNCH' { $state.last_attribution.parent_attribution_state }
                'EXPLICIT_ATTRIBUTION' { $state.last_attribution.parent_attribution_state }
                default {
                    if (-not [string]::IsNullOrWhiteSpace([string]$latestWriterStage)) { $latestWriterStage }
                    else { $state.last_attribution.attribution_state }
                }
            }
            if ($artifactResult.state -eq 'DESCENDANT_READY' -and $null -eq $descendantRow -and $writerAlive) {
                $state.failure_code = 'JOB_CONTAINMENT_FAILURE'
                return (& $finish 'JOB_CONTAINMENT_FAILURE' 'JOB_CONTAINMENT_FAILURE' 'Readiness writer remained alive but was not retained as a Job member.')
            } elseif ($state.phase -eq 'PRE_LAUNCH') {
                $state.failure_code = 'CHILD_LAUNCH_NOT_STARTED'
            } elseif ($state.phase -eq 'EXPLICIT_ATTRIBUTION') {
                $state.failure_code = 'EXPLICIT_ATTRIBUTION_PENDING_AT_TIMEOUT'
            } elseif ($artifactResult.state -eq 'DESCENDANT_READY' -and -not $writerSuccessStagesComplete) {
                $state.failure_code = 'WRITER_STAGE_TRACE_INCOMPLETE'
            } elseif ($descendantPid -eq 0) {
                $state.failure_code = 'WRITER_NOT_CREATED'
            } elseif ($null -eq $descendantRow) {
                if ($writerAlive) {
                    $state.failure_code = 'JOB_CONTAINMENT_FAILURE'
                    return (& $finish 'JOB_CONTAINMENT_FAILURE' 'JOB_CONTAINMENT_FAILURE' 'Readiness writer remained alive but was not retained as a Job member.')
                }
                $state.failure_code = 'SUPERVISOR_FAILURE'
            } elseif (@($writerStageRecords | Where-Object { [string]$_.stage -eq 'WRITER_PROCESS_ENTERED' }).Count -gt 0) {
                $state.failure_code = 'WRITER_ENTERED_NOT_PUBLISHED'
            } else {
                $state.failure_code = 'WRITER_CREATED_NOT_ENTERED'
            }
            $timeoutDetail = 'No valid readiness artifact appeared before the unqualified bounded phase deadline. phase={0}; phase_started_elapsed_ms={1}; phase_elapsed_ms={2}; overall_elapsed_ms={3}; causal_state={4}.' -f `
                $state.phase, $state.phase_started_elapsed_ms, $phaseElapsedNow, $overallElapsedNow, $state.timeout_causal_state
            return (& $finish 'DESCENDANT_READINESS_TIMEOUT' 'READINESS_TIMEOUT' $timeoutDetail)
        }
        $remaining = $TimeoutMilliseconds - $phaseElapsedNow
        & $pauseFor ([Math]::Min($PollIntervalMilliseconds, $remaining))
    }
}

function ConvertTo-OV1LowResourceCompactSnapshot {
    [CmdletBinding()]
    param([Parameter(Mandatory = $true)][object]$Snapshot)
    return [ordered]@{
        sample_index = if ($null -ne $Snapshot.PSObject.Properties['sample_index']) { $Snapshot.sample_index } else { $null }
        sampled_at_utc = if ($null -ne $Snapshot.PSObject.Properties['sampled_at_utc']) { $Snapshot.sampled_at_utc } else { $null }
        monotonic_timestamp_ticks = if ($null -ne $Snapshot.PSObject.Properties['monotonic_timestamp_ticks']) { $Snapshot.monotonic_timestamp_ticks } else { $null }
        monotonic_clock = if ($null -ne $Snapshot.PSObject.Properties['monotonic_clock']) { $Snapshot.monotonic_clock } else { $null }
        monotonic_frequency = if ($null -ne $Snapshot.PSObject.Properties['monotonic_frequency']) { $Snapshot.monotonic_frequency } else { $null }
        monotonic_elapsed_ms = if ($null -ne $Snapshot.PSObject.Properties['monotonic_elapsed_ms']) { $Snapshot.monotonic_elapsed_ms } else { $null }
        phase = if ($null -ne $Snapshot.PSObject.Properties['phase']) { $Snapshot.phase } else { $null }
        phase_elapsed_ms = if ($null -ne $Snapshot.PSObject.Properties['phase_elapsed_ms']) { $Snapshot.phase_elapsed_ms } else { $null }
        readiness_observation = if ($null -ne $Snapshot.PSObject.Properties['readiness_observation']) { $Snapshot.readiness_observation } else { $null }
        process_cpu_time_unit = '100ns'
        job_cpu_time_unit = '100ns'
        process_io_operation_unit = 'operations'
        process_io_transfer_unit = 'bytes'
        resource_profile_id = $Snapshot.resource_profile_id
        cpu_budget_mode = if ($null -ne $Snapshot.PSObject.Properties['cpu_budget_mode']) { $Snapshot.cpu_budget_mode } else { $null }
        cpu_budget_cores = if ($null -ne $Snapshot.PSObject.Properties['cpu_budget_cores']) { $Snapshot.cpu_budget_cores } else { $null }
        logical_processor_count = $Snapshot.logical_processor_count
        cpu_rate_control_flags = $Snapshot.cpu_rate_control_flags
        cpu_rate_basis_points = $Snapshot.cpu_rate_basis_points
        process_priority_class = $Snapshot.process_priority_class
        process_priority_name = $Snapshot.process_priority_name
        job_total_user_time_100ns = if ($null -ne $Snapshot.PSObject.Properties['job_total_user_time_100ns']) { $Snapshot.job_total_user_time_100ns } else { $null }
        job_total_kernel_time_100ns = if ($null -ne $Snapshot.PSObject.Properties['job_total_kernel_time_100ns']) { $Snapshot.job_total_kernel_time_100ns } else { $null }
        job_this_period_total_user_time_100ns = if ($null -ne $Snapshot.PSObject.Properties['job_this_period_total_user_time_100ns']) { $Snapshot.job_this_period_total_user_time_100ns } else { $null }
        job_this_period_total_kernel_time_100ns = if ($null -ne $Snapshot.PSObject.Properties['job_this_period_total_kernel_time_100ns']) { $Snapshot.job_this_period_total_kernel_time_100ns } else { $null }
        job_total_processes = $Snapshot.job_total_processes
        job_active_processes = $Snapshot.job_active_processes
        job_terminated_processes = if ($null -ne $Snapshot.PSObject.Properties['job_terminated_processes']) { $Snapshot.job_terminated_processes } else { $null }
        complete = $Snapshot.complete
        processes = @($Snapshot.processes | ForEach-Object {
            [ordered]@{
                pid = $_.pid
                parent_pid = $_.parent_pid
                creation_filetime = $_.creation_filetime
                creation_utc = $_.creation_utc
                user_cpu_100ns = if ($null -ne $_.PSObject.Properties['user_cpu_100ns']) { $_.user_cpu_100ns } else { $null }
                kernel_cpu_100ns = if ($null -ne $_.PSObject.Properties['kernel_cpu_100ns']) { $_.kernel_cpu_100ns } else { $null }
                total_cpu_100ns = if ($null -ne $_.PSObject.Properties['total_cpu_100ns']) { $_.total_cpu_100ns } else { $null }
                exit_filetime = $_.exit_filetime
                exit_utc = $_.exit_utc
                exit_code = $_.exit_code
                priority_class = $_.priority_class
                metrics_complete = $_.metrics_complete
                read_operations = if ($null -ne $_.PSObject.Properties['read_operations']) { $_.read_operations } else { $null }
                write_operations = if ($null -ne $_.PSObject.Properties['write_operations']) { $_.write_operations } else { $null }
                other_operations = if ($null -ne $_.PSObject.Properties['other_operations']) { $_.other_operations } else { $null }
                read_transfer_bytes = if ($null -ne $_.PSObject.Properties['read_transfer_bytes']) { $_.read_transfer_bytes } else { $null }
                write_transfer_bytes = if ($null -ne $_.PSObject.Properties['write_transfer_bytes']) { $_.write_transfer_bytes } else { $null }
                other_transfer_bytes = if ($null -ne $_.PSObject.Properties['other_transfer_bytes']) { $_.other_transfer_bytes } else { $null }
                image_path = if ($null -ne $_.PSObject.Properties['image_path']) { $_.image_path } else { 'UNKNOWN' }
                command_line = if ($null -ne $_.PSObject.Properties['command_line']) { $_.command_line } else { 'UNKNOWN' }
                command_line_sha256 = if ($null -ne $_.PSObject.Properties['command_line_sha256']) { $_.command_line_sha256 } else { 'UNKNOWN' }
                identity_state = if ($null -ne $_.PSObject.Properties['identity_state']) { $_.identity_state } else { 'UNKNOWN' }
                identity_error = if ($null -ne $_.PSObject.Properties['identity_error']) { $_.identity_error } else { 'IDENTITY_NOT_CAPTURED' }
                creation_identity_evidence = if ($null -ne $_.PSObject.Properties['creation_identity_evidence']) { $_.creation_identity_evidence } else { $null }
                process_role = if ($null -ne $_.PSObject.Properties['process_role']) { $_.process_role } else { 'UNKNOWN' }
                job_membership_observed = if ($null -ne $_.PSObject.Properties['job_membership_observed']) { [bool]$_.job_membership_observed } else { $true }
                first_observed_phase = $_.first_observed_phase
                last_observed_phase = $_.last_observed_phase
            }
        })
    }
}

function Write-OV1LowResourceFailureEvidence {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$AttemptId,
        [Parameter(Mandatory = $true)][string]$FailureCode,
        [Parameter(Mandatory = $true)][string]$Stage,
        [Parameter()][AllowNull()][string]$StartingHead,
        [Parameter()][AllowNull()][string]$LaunchHead,
        [string]$ConsumptionMarkerPath,
        [string]$ConsumptionMarkerSha256,
        [uint32]$RootPid = 0,
        [uint32]$DescendantPid = 0,
        [Nullable[uint32]]$RootExitCode,
        [Nullable[uint32]]$DescendantExitCode,
        [object[]]$Snapshots = @(),
        [string]$RootStdoutPath,
        [string]$RootStderrPath,
        [string]$DescendantStdoutPath,
        [string]$DescendantStderrPath,
        [string]$EnvironmentArtifactPath,
        [string]$SupervisorError,
        [object]$CpuPolicySnapshot,
        [uint32]$LogicalProcessorCount = 0,
        [uint32]$CpuRate = 0,
        [string[]]$ThreadNames = @(),
        [Parameter()][AllowNull()][object]$ReadinessDiagnostics,
        [Parameter()][AllowNull()][object]$GeneratedScriptProvenance,
        [object[]]$SupervisorLifecycleTrace = @(),
        [string]$SupervisorLifecycleTraceState = 'NOT_AVAILABLE',
        [string[]]$SupervisorLifecycleTraceErrors = @(),
        [string]$StartedAtUtc,
        [string]$ReadyAtUtc,
        [string]$ExitedAtUtc
    )

    $compactSnapshots = @($Snapshots | Select-Object -Last 24 | ForEach-Object {
        ConvertTo-OV1LowResourceCompactSnapshot -Snapshot $_
    })
    $allowedThreadNames = @(
        'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS',
        'NUMEXPR_NUM_THREADS', 'BLIS_NUM_THREADS'
    )
    $policy = if ($null -eq $CpuPolicySnapshot) { $null } else {
        $safeThreadEnvironment = [ordered]@{}
        $sourceEnvironment = $CpuPolicySnapshot.child_thread_environment
        foreach ($name in $allowedThreadNames) {
            $hasThreadValue = $false
            if ($null -ne $sourceEnvironment -and $null -ne $sourceEnvironment.PSObject.Methods['ContainsKey']) {
                $hasThreadValue = [bool]$sourceEnvironment.ContainsKey($name)
            } elseif ($sourceEnvironment -is [Collections.IDictionary]) {
                $hasThreadValue = [bool]$sourceEnvironment.Contains($name)
            }
            if ($hasThreadValue) {
                $safeThreadEnvironment[$name] = [string]$sourceEnvironment[$name]
            }
        }
        [ordered]@{
            resource_profile_id = $CpuPolicySnapshot.resource_profile_id
            logical_processor_count = $CpuPolicySnapshot.logical_processor_count
            cpu_rate_control_flags = $CpuPolicySnapshot.cpu_rate_control_flags
            cpu_rate_basis_points = $CpuPolicySnapshot.cpu_rate_basis_points
            process_priority_class = $CpuPolicySnapshot.process_priority_class
            process_priority_name = $CpuPolicySnapshot.process_priority_name
            child_thread_environment = $safeThreadEnvironment
        }
    }
    $environmentRead = Read-OV1LowResourceBoundedText -Path $EnvironmentArtifactPath -MaxBytes 8192
    $environment = [ordered]@{
        present = [bool]$environmentRead.present
        bytes_captured = $environmentRead.bytes_captured
        truncated = [bool]$environmentRead.truncated
        parse_state = 'NOT_AVAILABLE'
        artifact = $null
    }
    if ($environmentRead.present -and -not $environmentRead.truncated) {
        try {
            $environmentRow = $environmentRead.text | ConvertFrom-Json -ErrorAction Stop
            $safeEnvironment = [ordered]@{}
            foreach ($name in $allowedThreadNames) {
                $value = $environmentRow.thread_environment.PSObject.Properties[$name]
                if ($null -ne $value) { $safeEnvironment[$name] = [string]$value.Value }
            }
            $environment.parse_state = 'VALID_BOUNDED_FIELDS'
            $environment.artifact = [ordered]@{
                pid = $environmentRow.pid
                thread_environment = $safeEnvironment
                priority_class = $environmentRow.priority_class
                published_at_utc = $environmentRow.published_at_utc
            }
        } catch { $environment.parse_state = 'INVALID_JSON_FIELDS_OMITTED' }
    }
    $logs = [ordered]@{
        root_stdout = Read-OV1LowResourceBoundedText -Path $RootStdoutPath -MaxBytes 8192
        root_stderr = Read-OV1LowResourceBoundedText -Path $RootStderrPath -MaxBytes 8192
        descendant_stdout = Read-OV1LowResourceBoundedText -Path $DescendantStdoutPath -MaxBytes 8192
        descendant_stderr = Read-OV1LowResourceBoundedText -Path $DescendantStderrPath -MaxBytes 8192
    }
    foreach ($name in @('root_stdout', 'root_stderr', 'descendant_stdout', 'descendant_stderr')) {
        if ($logs[$name].present -and -not [string]::IsNullOrEmpty([string]$logs[$name].text)) {
            $logs[$name].text = Protect-OV1LowResourceSensitiveText -Text ([string]$logs[$name].text)
        }
    }
    if ($null -ne $SupervisorError -and $SupervisorError.Length -gt 8192) {
        $SupervisorError = $SupervisorError.Substring(0, 8192)
    }
    if ($null -ne $SupervisorError) { $SupervisorError = Protect-OV1LowResourceSensitiveText -Text $SupervisorError }
    $readiness = if ($null -eq $ReadinessDiagnostics) { $null } else {
        [ordered]@{
            state = $ReadinessDiagnostics.state
            stage = $ReadinessDiagnostics.stage
            failure_code = $ReadinessDiagnostics.failure_code
            terminal_reason = $ReadinessDiagnostics.terminal_reason
            phase = $ReadinessDiagnostics.phase
            phase_started_elapsed_ms = $ReadinessDiagnostics.phase_started_elapsed_ms
            phase_elapsed_ms = $ReadinessDiagnostics.phase_elapsed_ms
            overall_elapsed_ms = $ReadinessDiagnostics.overall_elapsed_ms
            phase_timeout_ms = $ReadinessDiagnostics.phase_timeout_ms
            phase_history = @($ReadinessDiagnostics.phase_history)
            phase_history_max_entries = $ReadinessDiagnostics.phase_history_max_entries
            timeout_phase = $ReadinessDiagnostics.timeout_phase
            timeout_phase_started_elapsed_ms = $ReadinessDiagnostics.timeout_phase_started_elapsed_ms
            timeout_phase_elapsed_ms = $ReadinessDiagnostics.timeout_phase_elapsed_ms
            timeout_overall_elapsed_ms = $ReadinessDiagnostics.timeout_overall_elapsed_ms
            timeout_causal_state = $ReadinessDiagnostics.timeout_causal_state
            expected_writer_role = $ReadinessDiagnostics.expected_writer_role
            expected_writer_pid = $ReadinessDiagnostics.expected_writer_pid
            writer_pid_source = $ReadinessDiagnostics.writer_pid_source
            parent_returned_pid = $ReadinessDiagnostics.parent_returned_pid
            pid_file_present = $ReadinessDiagnostics.pid_file_present
            pid_file_value = $ReadinessDiagnostics.pid_file_value
            pid_file_read_time = $ReadinessDiagnostics.pid_file_read_time
            attribution_state = $ReadinessDiagnostics.attribution_state
            parent_attribution_state = $ReadinessDiagnostics.parent_attribution_state
            explicit_pid_attribution_pending = $ReadinessDiagnostics.explicit_pid_attribution_pending
            writer_stage_trace_state = $ReadinessDiagnostics.writer_stage_trace_state
            writer_stage_trace = @($ReadinessDiagnostics.writer_stage_trace)
            writer_stage_if_known = $ReadinessDiagnostics.writer_stage_if_known
            parent_launch_trace_state = $ReadinessDiagnostics.parent_launch_trace_state
            parent_launch_trace = @($ReadinessDiagnostics.parent_launch_trace)
            parent_launch_stage_if_known = $ReadinessDiagnostics.parent_launch_stage_if_known
            parent_returned_child_pid = $ReadinessDiagnostics.parent_returned_child_pid
            poll_trace = @($ReadinessDiagnostics.poll_trace)
            poll_trace_max_records = $ReadinessDiagnostics.poll_trace_max_records
            poll_trace_max_bytes = $ReadinessDiagnostics.poll_trace_max_bytes
            poll_trace_truncated = $ReadinessDiagnostics.poll_trace_truncated
            readiness_timeout_milliseconds = $ReadinessDiagnostics.readiness_timeout_milliseconds
            readiness_timeout_status = $ReadinessDiagnostics.readiness_timeout_status
        }
    }
    $latestCompactSnapshot = if ($compactSnapshots.Count -gt 0) { $compactSnapshots[$compactSnapshots.Count - 1] } else { $null }
    $evidence = [ordered]@{
        schema = 'ov1.low-resource-v1.synthetic-failure-evidence.v2'
        attempt_id = $AttemptId
        attempt_consumed = $true
        automatic_retry = $false
        retry_permitted = $false
        starting_head = $StartingHead
        launch_head = $LaunchHead
        result = 'FAIL'
        failure_code = $FailureCode
        stage = $Stage
        consumption_marker_path = $ConsumptionMarkerPath
        consumption_marker_sha256 = $ConsumptionMarkerSha256
        started_at_utc = $StartedAtUtc
        ready_at_utc = $ReadyAtUtc
        exited_at_utc = $ExitedAtUtc
        root_pid = $RootPid
        descendant_pid = $DescendantPid
        root_exit_code = $RootExitCode
        descendant_exit_code = $DescendantExitCode
        supervisor_lifecycle_trace_state = $SupervisorLifecycleTraceState
        supervisor_lifecycle_trace = @($SupervisorLifecycleTrace | Select-Object -First 8)
        supervisor_lifecycle_trace_errors = @($SupervisorLifecycleTraceErrors | Select-Object -First 4)
        observed_job_membership_snapshots = $compactSnapshots
        retained_job_processes = if ($null -ne $latestCompactSnapshot) { @($latestCompactSnapshot.processes) } else { @() }
        readiness_diagnostics = $readiness
        generated_script_provenance = $GeneratedScriptProvenance
        expected_environment_artifact_path = $EnvironmentArtifactPath
        environment_artifact = $environment
        supervisor_error = $SupervisorError
        cpu_policy_snapshot = $policy
        logical_processor_count = $LogicalProcessorCount
        configured_cpu_rate_basis_points = $CpuRate
        observed_priority_class = if ($null -ne $policy) { $policy.process_priority_name } else { $null }
        expected_thread_limit = 1
        expected_thread_variables = @($ThreadNames | Where-Object { $_ -in $allowedThreadNames })
        logs = $logs
    }
    Write-OV1LowResourceAtomicJson -Path $Path -Value $evidence -MaxBytes 262144
    return $evidence
}

function Remove-OV1LowResourceTempRootAfterEvidence {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$TempRoot,
        [Parameter(Mandatory = $true)][string]$ResultPath,
        [string]$FailureEvidencePath,
        [switch]$Failure
    )
    $tempPrefix = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\') + '\'
    $resolvedTemp = [IO.Path]::GetFullPath($TempRoot)
    if (-not $resolvedTemp.StartsWith($tempPrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Refusing to clean a synthetic-test path outside the temporary root.'
    }
    if (-not [IO.File]::Exists($ResultPath)) {
        throw 'Refusing cleanup before the durable terminal result exists.'
    }
    if ($Failure) {
        if ([string]::IsNullOrWhiteSpace($FailureEvidencePath) -or
            -not [IO.File]::Exists($FailureEvidencePath)) {
            throw 'Refusing cleanup before durable failure evidence exists.'
        }
    }
    if (Test-Path -LiteralPath $resolvedTemp) {
        Remove-Item -LiteralPath $resolvedTemp -Recurse -Force
    }
}

Export-ModuleMember -Function @(
    'Write-OV1LowResourceAtomicText',
    'Write-OV1LowResourceAtomicJson',
    'Read-OV1LowResourceBoundedText',
    'Test-OV1LowResourceReadinessArtifact',
    'New-OV1LowResourceActualWriterEnvironmentEvidence',
    'Protect-OV1LowResourceSensitiveText',
    'Compare-OV1LowResourceCreationFileTime',
    'Assert-OV1LowResourceLaunchHead',
    'Add-OV1LowResourceProcessIdentity',
    'Resolve-OV1LowResourceWriterAttribution',
    'Write-OV1LowResourceParentLaunchStage',
    'Read-OV1LowResourceParentLaunchTrace',
    'New-OV1LowResourceSupervisorLifecycleStageRecord',
    'Write-OV1LowResourceSupervisorLifecycleStage',
    'Read-OV1LowResourceSupervisorLifecycleTrace',
    'Read-OV1LowResourceWriterStageTrace',
    'Set-OV1LowResourceProcessRoles',
    'Wait-OV1LowResourceReadiness',
    'ConvertTo-OV1LowResourceCompactSnapshot',
    'Write-OV1LowResourceFailureEvidence',
    'Remove-OV1LowResourceTempRootAfterEvidence'
)
