$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $root 'tools\market_data\r4b1c2_resource_gap_helpers.ps1')

function Assert-ObserverEqual {
    param([object]$Actual, [object]$Expected, [string]$Name)
    if ($Actual -cne $Expected) { throw "$Name expected '$Expected', got '$Actual'." }
}

$targetDevice = [pscustomobject]@{
    disk_number = 1; unique_id = 'device-1'; serial_number = 'SERIAL-1'
    pnp_device_id = 'SCSI\DISK\TARGET'; bus_type = 'USB'; scsi_port = 1
    health_status = 'Healthy'; operational_status = @('Online')
}
$otherDevice = [pscustomobject]@{
    disk_number = 0; unique_id = 'device-0'; serial_number = 'SERIAL-0'
    pnp_device_id = 'SCSI\DISK\OTHER'; bus_type = 'SATA'; scsi_port = 0
    health_status = 'Healthy'; operational_status = @('Online')
}
$mapping = [pscustomobject]@{
    contract = 'ov1.r4b1c2.device-mapping.v1'; signature_algorithm = 'SHA256'
    volumes = @(
        [pscustomobject]@{
            role = 'source'; path_root = 'F:\'; drive_letter = 'F'; volume_unique_id = 'volume-guid-1'
            volume_path = '\\?\Volume{source}\'; file_system = 'NTFS'; health_status = 'Healthy'
            operational_status = @('OK'); disk_numbers = @(1)
            partitions = @([pscustomobject]@{ disk_number = 1; partition_number = 1; guid = 'partition-guid-1'; unique_id = 'partition-id-1'; offset_bytes = [long]1048576; size_bytes = [long]10000000000; type = 'Basic' })
        },
        [pscustomobject]@{
            role = 'existing_spool'; path_root = 'G:\'; drive_letter = 'G'; volume_unique_id = 'volume-guid-2'
            volume_path = '\\?\Volume{spool}\'; file_system = 'NTFS'; health_status = 'Healthy'
            operational_status = @('OK'); disk_numbers = @(1)
            partitions = @([pscustomobject]@{ disk_number = 1; partition_number = 2; guid = 'partition-guid-2'; unique_id = 'partition-id-2'; offset_bytes = [long]2097152; size_bytes = [long]10000000000; type = 'Basic' })
        },
        [pscustomobject]@{
            role = 'output'; path_root = 'H:\'; drive_letter = 'H'; volume_unique_id = 'volume-guid-3'
            volume_path = '\\?\Volume{output}\'; file_system = 'NTFS'; health_status = 'Healthy'
            operational_status = @('OK'); disk_numbers = @(1)
            partitions = @([pscustomobject]@{ disk_number = 1; partition_number = 3; guid = 'partition-guid-3'; unique_id = 'partition-id-3'; offset_bytes = [long]3145728; size_bytes = [long]10000000000; type = 'Basic' })
        }
    )
    devices = @($targetDevice)
    all_devices = @(
        [pscustomobject]@{ disk_number = 0; model = 'OTHER'; pnp_device_id = 'SCSI\DISK\OTHER'; scsi_port = 0; serial_number = 'SERIAL-0' },
        [pscustomobject]@{ disk_number = 1; model = 'TARGET'; pnp_device_id = 'SCSI\DISK\TARGET'; scsi_port = 1; serial_number = 'SERIAL-1' }
    )
    observed_at_utc = '2026-10-04T00:00:00Z'
}
$mapping | Add-Member -NotePropertyName signature -NotePropertyValue (Get-R4B1C2BackingDeviceMapSignature -Mapping $mapping)
$script:mappingObservation = [pscustomobject]@{
    state = 'BACKING_DEVICE_OK'; source = 'synthetic'; reason = $null; mapping = $mapping
}
$baseline = [pscustomobject]@{
    state = 'BACKING_DEVICE_OK'; source = 'synthetic'; baseline_at_utc = '2026-10-04T00:00:00Z'
    baseline_cursor_record_id = [long]100; cursor_record_id = [long]100
    oldest_record_id = [long]1; channel = 'System'; mapping = $mapping
}
$script:scenario = 'empty_match'
$script:latestId = [long]101
$script:oldestId = [long]1

function Get-R4B1C2BackingDeviceMap {
    param([System.Collections.IDictionary]$Paths)
    return $script:mappingObservation
}

function New-SyntheticSystemEvent {
    param([string]$Provider, [int]$Id, [long]$RecordId, [string]$Xml = '<Event><EventData /></Event>')
    $event = [pscustomobject]@{
        ProviderName = $Provider; Id = $Id; RecordId = $RecordId
        TimeCreated = [DateTime]::UtcNow; Xml = $Xml
    }
    $event | Add-Member -MemberType ScriptMethod -Name ToXml -Value { return [string]$this.Xml }
    return $event
}

function New-NoMatchingEventsError {
    $exception = [InvalidOperationException]::new(
        'No events were found that match the specified selection criteria.'
    )
    return [System.Management.Automation.ErrorRecord]::new(
        $exception,
        'NoMatchingEventsFound,Microsoft.PowerShell.Commands.GetWinEventCommand',
        [System.Management.Automation.ErrorCategory]::ObjectNotFound,
        $null
    )
}

function Get-WinEvent {
    [CmdletBinding()]
    param([string]$LogName, [string]$FilterXPath, [int]$MaxEvents, [switch]$Oldest)
    if ($PSBoundParameters.ContainsKey('FilterXPath')) {
        switch ($script:scenario) {
            'empty_match' { throw (New-NoMatchingEventsError) }
            'query_failure' {
                $exception = [InvalidOperationException]::new('Synthetic event-log query failure.')
                throw [System.Management.Automation.ErrorRecord]::new(
                    $exception, 'SyntheticQueryFailure,GetWinEvent',
                    [System.Management.Automation.ErrorCategory]::ReadError, $null
                )
            }
            'malformed_result' {
                return [pscustomobject]@{
                    ProviderName = 'disk'; Id = 153; RecordId = $null; TimeCreated = $null
                }
            }
            'unrelated_device' {
                return New-SyntheticSystemEvent 'disk' 153 101 '<Event><EventData><Data Name="DeviceName">\Device\Harddisk0\DR0</Data></EventData></Event>'
            }
            'unknown_disk' {
                return New-SyntheticSystemEvent 'disk' 153 101 '<Event><EventData><Data Name="DeviceName">\Device\Harddisk7\DR7</Data></EventData></Event>'
            }
            'disk153' {
                return New-SyntheticSystemEvent 'disk' 153 101 '<Event><EventData><Data Name="DeviceName">\Device\Harddisk1\DR1</Data></EventData></Event>'
            }
            'disk51' {
                return New-SyntheticSystemEvent 'disk' 51 101 '<Event><EventData><Data Name="DeviceName">\Device\Harddisk1\DR1</Data></EventData></Event>'
            }
            'ntfs140' {
                return New-SyntheticSystemEvent 'Microsoft-Windows-Ntfs' 140 101 '<Event><EventData><Data Name="VolumeId">F:</Data><Data Name="DeviceSerialNumber">SERIAL-1</Data></EventData></Event>'
            }
            'reset129' {
                return New-SyntheticSystemEvent 'UASPStor' 129 101 '<Event><EventData><Data Name="DeviceName">\Device\RaidPort1</Data></EventData></Event>'
            }
            'old_event' {
                return New-SyntheticSystemEvent 'disk' 153 99 '<Event><EventData><Data Name="DeviceName">\Device\Harddisk1\DR1</Data></EventData></Event>'
            }
            'saturated_query' {
                $events = for ($index = 1; $index -le 257; $index++) {
                    New-SyntheticSystemEvent 'disk' 153 (100 + $index) '<Event><EventData><Data Name="DeviceName">\Device\Harddisk0\DR0</Data></EventData></Event>'
                }
                return $events
            }
            default { throw "Unknown synthetic observer case: $script:scenario" }
        }
    }
    if ($Oldest) {
        return [pscustomobject]@{ RecordId = $script:oldestId; TimeCreated = [DateTime]::UtcNow }
    }
    return [pscustomobject]@{ RecordId = $script:latestId; TimeCreated = [DateTime]::UtcNow }
}

function Invoke-ObserverScenario {
    param([string]$Name, [string]$ExpectedState)
    $actual = Get-R4B1C2BackingDeviceHealthObservation -Baseline $baseline -Paths @{ source = 'F:\source' }
    Assert-ObserverEqual $actual.state $ExpectedState $Name
    return $actual
}

# Capture the exact legacy catch outcome for the production no-match error signature.
$preChangeError = $null
try {
    $null = @(Get-WinEvent -LogName System -FilterXPath 'synthetic-empty-query' -MaxEvents 257 -ErrorAction Stop)
} catch {
    $preChangeError = $_
}
if (-not (Test-R4B1C2NoMatchingSystemEventError -ErrorRecord $preChangeError)) {
    throw 'Synthetic empty result did not reproduce the exact Get-WinEvent no-match error identity.'
}
$preChangeState = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'
$emptyMatch = Invoke-ObserverScenario 'successful empty matching query' 'BACKING_DEVICE_OK'

$script:latestId = [long]100
$script:scenario = 'empty_match'
$zeroNewEvents = Invoke-ObserverScenario 'zero new System records' 'BACKING_DEVICE_OK'
Assert-ObserverEqual $emptyMatch.event_query_succeeded $true 'empty filtered query is recorded as successful'
Assert-ObserverEqual @($emptyMatch.relevant_events).Count 0 'empty filtered query has explicit zero relevant events'
Assert-ObserverEqual @($zeroNewEvents.relevant_events).Count 0 'zero new records has explicit zero relevant events'
$script:latestId = [long]101
$script:scenario = 'unrelated_device'
$unrelated = Invoke-ObserverScenario 'unrelated backing-device event only' 'BACKING_DEVICE_OK'
Assert-ObserverEqual @($unrelated.new_events).Count 1 'unrelated candidate event is retained for diagnostics'
Assert-ObserverEqual @($unrelated.relevant_events).Count 0 'known unrelated candidate is excluded from relevant event list'
$script:scenario = 'unknown_disk'
$unknownDisk = Invoke-ObserverScenario 'event on disk absent from topology' 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'
$script:scenario = 'disk153'
$disk153 = Invoke-ObserverScenario 'relevant Disk 153' 'BACKING_DEVICE_IO_FAILURE'
Assert-ObserverEqual @($disk153.relevant_events).Count 1 'relevant Disk event retains typed event evidence'
$bindingPackage = [pscustomobject]@{
    package_id = 'OV1-001-SYNTHETIC-EVENT-BINDING'; minimum_free_ram_bytes = [long]1024
    minimum_commit_headroom_bytes = [long]1024
}
$bindingMemory = [pscustomobject]@{
    state = 'HOST_MEMORY_OK'; commit_observation_current = $true
    physical_total_bytes = [long]8192; physical_available_bytes = [long]4096
    committed_bytes = [long]2048; commit_limit_bytes = [long]4096
    commit_headroom_bytes = [long]2048; observed_at_utc = [DateTime]::UtcNow.ToString('o')
    source = 'synthetic'
}
$boundRelevantEventRuntime = Add-R4B1C2RuntimeEligibilityBindings `
    -RuntimeObservations ([ordered]@{}) -Package $bindingPackage -PackageSha256 ('a' * 64) `
    -CodeParentHead ('b' * 40) -DeliveryHead ('c' * 40) -LaunchHead ('c' * 40) `
    -Baseline $baseline -DeviceObservation $disk153 -HostMemoryDecision $bindingMemory `
    -HostGuardDecision ([pscustomobject]@{ state = 'HOST_GUARD_BLOCKED' })
Assert-ObserverEqual $boundRelevantEventRuntime.device_event_query_succeeded $true 'typed relevant event retains successful query status'
Assert-ObserverEqual @($boundRelevantEventRuntime.relevant_new_events).Count 1 'production binding preserves typed relevant events on a blocked observation'
$boundEmptyEventRuntime = Add-R4B1C2RuntimeEligibilityBindings `
    -RuntimeObservations ([ordered]@{ observed_at_utc = [string]$zeroNewEvents.observed_at_utc }) `
    -Package $bindingPackage -PackageSha256 ('a' * 64) `
    -CodeParentHead ('b' * 40) -DeliveryHead ('c' * 40) -LaunchHead ('c' * 40) `
    -Baseline $baseline -DeviceObservation $zeroNewEvents -HostMemoryDecision $bindingMemory `
    -HostGuardDecision ([pscustomobject]@{ state = 'HOST_GUARD_OK' })
Assert-ObserverEqual ($boundEmptyEventRuntime.relevant_new_events -is [System.Array]) $true 'production binding represents successful zero relevant events as an array'
$boundEmptyEventJson = ConvertTo-Json -InputObject $boundEmptyEventRuntime -Depth 24 -Compress
$boundEmptyEventRoundTrip = $boundEmptyEventJson | ConvertFrom-Json -ErrorAction Stop
Assert-ObserverEqual ($boundEmptyEventRoundTrip.relevant_new_events -is [System.Array]) $true 'JSON serialization round-trips successful zero relevant events as an array'
Assert-ObserverEqual $boundEmptyEventRoundTrip.relevant_new_events.Count 0 'JSON serialization retains an explicit empty relevant-event array'
$runtimeObservedAt = [DateTimeOffset]::Parse([string]$boundEmptyEventRuntime.observed_at_utc, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::RoundtripKind)
$memoryObservedAt = [DateTimeOffset]::Parse([string]$bindingMemory.observed_at_utc, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::RoundtripKind)
Assert-ObserverEqual ($runtimeObservedAt -ge $memoryObservedAt) $true 'runtime record timestamp is not earlier than its bound host-memory sample'
$script:scenario = 'disk51'
$disk51 = Invoke-ObserverScenario 'relevant Disk 51' 'BACKING_DEVICE_IO_FAILURE'
$script:scenario = 'ntfs140'
$ntfs140 = Invoke-ObserverScenario 'relevant NTFS 140' 'BACKING_DEVICE_IO_FAILURE'
$script:scenario = 'reset129'
$reset129 = Invoke-ObserverScenario 'relevant storage reset 129' 'BACKING_DEVICE_RESET'
$script:scenario = 'query_failure'
$queryFailure = Invoke-ObserverScenario 'event query exception' 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'
Assert-ObserverEqual $queryFailure.event_query_succeeded $false 'query failure is not represented as a successful empty query'
if ($null -ne $queryFailure.relevant_events) { throw 'Query failure unexpectedly serialized an empty relevant event list.' }
$boundQueryFailure = Add-R4B1C2RuntimeEligibilityBindings `
    -RuntimeObservations ([ordered]@{}) -Package $bindingPackage -PackageSha256 ('a' * 64) `
    -CodeParentHead ('b' * 40) -DeliveryHead ('c' * 40) -LaunchHead ('c' * 40) `
    -Baseline $baseline -DeviceObservation $queryFailure -HostMemoryDecision $bindingMemory `
    -HostGuardDecision ([pscustomobject]@{ state = 'HOST_GUARD_BLOCKED' })
Assert-ObserverEqual ($boundQueryFailure.relevant_new_events -is [System.Array]) $false 'production binding retains unavailable query state as null'
$script:scenario = 'malformed_result'
$malformed = Invoke-ObserverScenario 'malformed event result' 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'
$script:scenario = 'old_event'
$oldEvent = Invoke-ObserverScenario 'pre-baseline target event excluded' 'BACKING_DEVICE_OK'
$script:scenario = 'empty_match'
$script:oldestId = [long]102
$script:latestId = [long]110
$logGap = Invoke-ObserverScenario 'event-log rollover gap' 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'
$script:oldestId = [long]1
$script:latestId = [long]([long]::MaxValue)
$saturatedCursor = Invoke-ObserverScenario 'cursor saturation' 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'
$script:latestId = [long]357
$script:scenario = 'saturated_query'
$saturatedQuery = Invoke-ObserverScenario 'bounded query saturation' 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'
$script:latestId = [long]100
$changedMapping = $mapping.PSObject.Copy()
$changedMapping.devices = @([pscustomobject]@{
    disk_number = 1; unique_id = 'device-replaced'; serial_number = 'SERIAL-2'
    pnp_device_id = 'SCSI\DISK\REPLACED'; bus_type = 'USB'; scsi_port = 1
    health_status = 'Healthy'; operational_status = @('Online')
})
$changedMapping.signature = Get-R4B1C2BackingDeviceMapSignature -Mapping $changedMapping
$script:mappingObservation = [pscustomobject]@{
    state = 'BACKING_DEVICE_OK'; source = 'synthetic'; reason = $null; mapping = $changedMapping
}
$mappingChanged = Invoke-ObserverScenario 'device mapping change' 'BACKING_DEVICE_CHANGED'
$script:mappingObservation = [pscustomobject]@{
    state = 'BACKING_VOLUME_UNAVAILABLE'; source = 'synthetic'; reason = 'volume disappeared'; mapping = $null
}
$volumeUnavailable = Invoke-ObserverScenario 'required volume unavailable' 'BACKING_VOLUME_UNAVAILABLE'

$policy = Get-R4B1C2BackingDeviceStabilityPolicy
Assert-ObserverEqual $policy.policy_id 'BACKING_DEVICE_RUNTIME_MONITORING_SUFFICIENT' 'versioned storage policy id'
Assert-ObserverEqual $policy.version 1 'versioned storage policy version'
Assert-ObserverEqual $policy.time_wait_required $false 'no historical event wait'
Assert-ObserverEqual $policy.stability_window_seconds 0 'no arbitrary stability window'

[pscustomobject]@{
    schema = 'ov1.r4b1c2.backing-device-observer-synthetic-test.v1'
    result = 'PASS'
    pre_change_empty_match_state = $preChangeState
    reproduced_error = @{
        fully_qualified_error_id = $preChangeError.FullyQualifiedErrorId
        category = [string]$preChangeError.CategoryInfo.Category
        message = $preChangeError.Exception.Message
    }
    post_change_empty_match_state = $emptyMatch.state
    scenarios = @(
        $zeroNewEvents, $unrelated, $unknownDisk, $disk153, $disk51, $ntfs140, $reset129,
        $queryFailure, $malformed, $oldEvent, $logGap, $saturatedCursor,
        $saturatedQuery, $mappingChanged, $volumeUnavailable
    ) | ForEach-Object { [pscustomobject]@{ state = $_.state; reason = $_.reason } }
    storage_stability_policy = $policy
    heavy_workload_started = $false
    measurement_child_started = $false
} | ConvertTo-Json -Depth 10
