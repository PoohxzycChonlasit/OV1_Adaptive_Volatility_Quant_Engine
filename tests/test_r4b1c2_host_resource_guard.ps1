$ErrorActionPreference = 'Stop'
$repositoryRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $repositoryRoot 'tools\market_data\r4b1c2_resource_gap_helpers.ps1')

$checks = [Collections.Generic.List[object]]::new()
function Assert-Equal {
    param([object]$Actual, [object]$Expected, [string]$Name)
    if ($Actual -cne $Expected) { throw "$Name expected '$Expected', got '$Actual'." }
    $checks.Add([pscustomobject]@{ scenario = $Name; result = 'PASS' })
}

$reserve = [long]1140850688
$memory = [pscustomobject]@{
    valid = $true; commit_observation_current = $true; commit_counter_max_age_seconds = 5
    commit_counter_sample_age_seconds = 0; commit_counter_sample_skew_seconds = 0
    commit_counter_timestamps_utc = @('2026-10-04T00:00:00Z', '2026-10-04T00:00:00Z')
    source = 'synthetic'; observed_at_utc = '2026-10-04T00:00:00.0000000Z'
    physical_total_bytes = [long]17179869184; physical_available_bytes = [long]2147483648
    committed_bytes = [long]9663676416; commit_limit_bytes = [long]10804527104
    pagefile_configuration = @{ synthetic = $true }; pagefile_usage = @{ synthetic = $true }
}
$healthyMemory = New-R4B1C2HostMemoryDecision -Observation $memory `
    -MinimumAvailablePhysicalBytes $reserve -MinimumCommitHeadroomBytes $reserve
Assert-Equal $healthyMemory.state 'HOST_MEMORY_OK' 'healthy physical and commit headroom'
Assert-Equal ([long]$healthyMemory.commit_headroom_bytes) $reserve 'commit reserve equality is sufficient'

$lowPhysical = $memory.PSObject.Copy()
$lowPhysical.physical_available_bytes = $reserve - 1
Assert-Equal (New-R4B1C2HostMemoryDecision -Observation $lowPhysical `
    -MinimumAvailablePhysicalBytes $reserve -MinimumCommitHeadroomBytes $reserve).state `
    'HOST_MEMORY_INSUFFICIENT_HEADROOM' 'insufficient physical memory fails closed'

$lowCommit = $memory.PSObject.Copy()
$lowCommit.commit_limit_bytes = $lowCommit.committed_bytes + $reserve - 1
Assert-Equal (New-R4B1C2HostMemoryDecision -Observation $lowCommit `
    -MinimumAvailablePhysicalBytes $reserve -MinimumCommitHeadroomBytes $reserve).state `
    'HOST_COMMIT_INSUFFICIENT_HEADROOM' 'insufficient commit headroom fails closed'

$missingMemory = [pscustomobject]@{ valid = $false; reason = 'injected unavailable observation'; observed_at_utc = '2026-10-04T00:00:00Z' }
Assert-Equal (New-R4B1C2HostMemoryDecision -Observation $missingMemory `
    -MinimumAvailablePhysicalBytes $reserve -MinimumCommitHeadroomBytes $reserve).state `
    'HOST_MEMORY_OBSERVATION_UNAVAILABLE' 'unavailable host memory fails closed'
$staleCommit = $memory.PSObject.Copy()
$staleCommit.commit_observation_current = $false
Assert-Equal (New-R4B1C2HostMemoryDecision -Observation $staleCommit `
    -MinimumAvailablePhysicalBytes $reserve -MinimumCommitHeadroomBytes $reserve).state `
    'HOST_MEMORY_OBSERVATION_UNAVAILABLE' 'stale commit counter samples fail closed'
$counterObservationTime = [DateTime]'2026-10-04T00:00:05Z'
$freshCounters = Test-R4B1C2CommitCounterFreshness `
    -Timestamps @('2026-10-04T00:00:04.9Z', '2026-10-04T00:00:04.9Z') -ObservedAtUtc $counterObservationTime
Assert-Equal $freshCounters.current $true 'fresh commit counter timestamps qualify as current'
$agedCounters = Test-R4B1C2CommitCounterFreshness `
    -Timestamps @('2026-10-03T23:59:59.9Z', '2026-10-03T23:59:59.9Z') -ObservedAtUtc $counterObservationTime
Assert-Equal $agedCounters.current $false 'commit counter samples older than five seconds fail closed'
$futureCounters = Test-R4B1C2CommitCounterFreshness `
    -Timestamps @('2026-10-04T00:00:06Z', '2026-10-04T00:00:06Z') -ObservedAtUtc $counterObservationTime
Assert-Equal $futureCounters.current $false 'future-dated commit counter samples fail closed'
$skewedCounters = Test-R4B1C2CommitCounterFreshness `
    -Timestamps @('2026-10-04T00:00:03Z', '2026-10-04T00:00:04.1Z') -ObservedAtUtc $counterObservationTime
Assert-Equal $skewedCounters.current $false 'commit counter samples more than one second apart fail closed'

$targetDevice = [pscustomobject]@{
    disk_number = 1; unique_id = 'device-1'; serial_number = 'SERIAL-1'; pnp_device_id = 'SCSI\DISK\TARGET'
    bus_type = 'USB'; scsi_port = 1; health_status = 'Healthy'; operational_status = @('Online')
}
$otherDevice = [pscustomobject]@{
    disk_number = 0; unique_id = 'device-0'; serial_number = 'SERIAL-0'; pnp_device_id = 'SCSI\DISK\OTHER'
    bus_type = 'SATA'; scsi_port = 0; health_status = 'Healthy'; operational_status = @('Online')
}
$mapping = [pscustomobject]@{
    contract = 'ov1.r4b1c2.device-mapping.v1'; signature_algorithm = 'SHA256'
    volumes = @([pscustomobject]@{
        role = 'source'; path_root = 'F:\'; drive_letter = 'F'; volume_unique_id = 'volume-guid-1'
        volume_path = '\\?\Volume{test}\'; file_system = 'NTFS'; health_status = 'Healthy'
        operational_status = @('OK'); disk_numbers = @(1)
        partitions = @([pscustomobject]@{ disk_number = 1; partition_number = 1; guid = 'partition-guid-1'; unique_id = 'partition-id-1'; offset_bytes = [long]1048576; size_bytes = [long]10000000000; type = 'Basic' })
    })
    devices = @($targetDevice)
    all_devices = @(
        [pscustomobject]@{ disk_number = 0; model = 'OTHER'; pnp_device_id = 'SCSI\DISK\OTHER'; scsi_port = 0; serial_number = 'SERIAL-0' },
        [pscustomobject]@{ disk_number = 1; model = 'TARGET'; pnp_device_id = 'SCSI\DISK\TARGET'; scsi_port = 1; serial_number = 'SERIAL-1' }
    )
    observed_at_utc = '2026-10-04T00:00:00Z'
}
$mapping | Add-Member -NotePropertyName signature -NotePropertyValue (Get-R4B1C2BackingDeviceMapSignature -Mapping $mapping)
$baseline = [pscustomobject]@{
    state = 'BACKING_DEVICE_OK'; source = 'synthetic'; baseline_at_utc = '2026-10-04T00:00:00Z'
    baseline_cursor_record_id = [long]100; cursor_record_id = [long]100; oldest_record_id = [long]1
    channel = 'System'; mapping = $mapping
}
$currentMapping = [pscustomobject]@{ state = 'BACKING_DEVICE_OK'; source = 'synthetic'; reason = $null; mapping = $mapping }

function Invoke-DeviceScenario {
    param([string]$Name, [object[]]$Events, [string]$ExpectedState, [long]$Latest = 101, [long]$Oldest = 1, [int]$MaximumEvents = 256, [object]$MappingObservation = $currentMapping)
    $actual = Test-R4B1C2BackingDeviceEvents -Baseline $baseline -CurrentMappingObservation $MappingObservation `
        -CurrentOldestRecordId $Oldest -CurrentLatestRecordId $Latest -Events $Events -MaximumEvents $MaximumEvents
    Assert-Equal $actual.state $ExpectedState $Name
    return $actual
}

$none = Invoke-DeviceScenario 'healthy device with no new event' @() 'BACKING_DEVICE_OK' -Latest 100
$disk153 = [pscustomobject]@{ provider = 'disk'; id = 153; record_id = 101; timestamp_utc = '2026-10-04T00:00:01Z'; data = @{}; values = @('\\Device\Harddisk1\DR1') }
Invoke-DeviceScenario 'new Disk 153 on backing disk fails closed' @($disk153) 'BACKING_DEVICE_IO_FAILURE' | Out-Null
$oldDisk153 = [pscustomobject]@{ provider = 'disk'; id = 153; record_id = 99; timestamp_utc = '2026-10-03T23:59:59Z'; data = @{}; values = @('\\Device\Harddisk1\DR1') }
Invoke-DeviceScenario 'old Disk 153 before baseline does not trip' @($oldDisk153) 'BACKING_DEVICE_OK' -Latest 100 | Out-Null
$disk51 = [pscustomobject]@{ provider = 'disk'; id = 51; record_id = 101; timestamp_utc = '2026-10-04T00:00:01Z'; data = @{}; values = @('\\Device\Harddisk1\DR1') }
Invoke-DeviceScenario 'new Disk 51 on backing disk fails closed' @($disk51) 'BACKING_DEVICE_IO_FAILURE' | Out-Null
$reset = [pscustomobject]@{ provider = 'UASPStor'; id = 129; record_id = 101; timestamp_utc = '2026-10-04T00:00:01Z'; data = @{}; values = @('\\Device\RaidPort1') }
Invoke-DeviceScenario 'new reset on uniquely mapped backing port fails closed' @($reset) 'BACKING_DEVICE_RESET' | Out-Null
$topologyChanged = $mapping.PSObject.Copy()
$topologyChanged.all_devices = @($otherDevice, $targetDevice, [pscustomobject]@{ disk_number = 2; scsi_port = 2 })
$topologyChanged.signature = Get-R4B1C2BackingDeviceMapSignature -Mapping $topologyChanged
$changedTopologyObservation = [pscustomobject]@{
    state = 'BACKING_DEVICE_OK'; source = 'synthetic'; reason = $null; mapping = $topologyChanged
}
Invoke-DeviceScenario 'disk-to-port topology change after baseline fails closed' @() 'BACKING_DEVICE_CHANGED' `
    -Latest 100 -MappingObservation $changedTopologyObservation | Out-Null
$unrelatedDisk = [pscustomobject]@{ provider = 'disk'; id = 153; record_id = 101; timestamp_utc = '2026-10-04T00:00:01Z'; data = @{}; values = @('\\Device\Harddisk0\DR0') }
Invoke-DeviceScenario 'new Disk 153 on unrelated disk does not trip' @($unrelatedDisk) 'BACKING_DEVICE_OK' | Out-Null
$ntfs140 = [pscustomobject]@{
    provider = 'Microsoft-Windows-Ntfs'; id = 140; record_id = 101; timestamp_utc = '2026-10-04T00:00:01Z'
    data = @{ VolumeId = 'F:'; DeviceName = '\Device\HarddiskVolume5'; DeviceSerialNumber = 'SERIAL-1' }
    values = @('F:', '\Device\HarddiskVolume5', 'SERIAL-1')
}
Invoke-DeviceScenario 'new NTFS 140 on matching backing volume fails closed' @($ntfs140) 'BACKING_DEVICE_IO_FAILURE' | Out-Null
$missingVolume = [pscustomobject]@{ state = 'BACKING_VOLUME_UNAVAILABLE'; source = 'synthetic'; reason = 'injected absent volume'; mapping = $null }
Invoke-DeviceScenario 'backing volume disappearance fails closed' @() 'BACKING_VOLUME_UNAVAILABLE' -Latest 100 -MappingObservation $missingVolume | Out-Null
$unavailableMapping = [pscustomobject]@{ state = 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE'; source = 'synthetic'; reason = 'injected mapping failure'; mapping = $null }
Invoke-DeviceScenario 'backing device mapping unavailable fails closed' @() 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE' -Latest 100 -MappingObservation $unavailableMapping | Out-Null
Invoke-DeviceScenario 'event log cursor moved backwards fails closed' @() 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE' -Latest 99 | Out-Null
Invoke-DeviceScenario 'event log rollover gap fails closed' @() 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE' -Latest 110 -Oldest 102 | Out-Null
$tooManyEvents = @(); for ($index = 1; $index -le 3; $index++) { $tooManyEvents += [pscustomobject]@{ provider = 'disk'; id = 153; record_id = 100 + $index; timestamp_utc = '2026-10-04T00:00:01Z'; data = @{}; values = @('\\Device\Harddisk0\DR0') } }
Invoke-DeviceScenario 'event query over configured bound fails closed' $tooManyEvents 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE' -Latest 103 -MaximumEvents 2 | Out-Null

Assert-Equal (Get-R4B1C2ProgressDeviceClassification -ProgressState 'CHILD_PROGRESS_STALE' -DeviceState 'BACKING_DEVICE_OK') `
    'PROGRESS_STALE_NO_DEVICE_ERROR' 'stale progress without device event retains classification'
Assert-Equal (Get-R4B1C2ProgressDeviceClassification -ProgressState 'CHILD_PROGRESS_STALE' -DeviceState 'BACKING_DEVICE_IO_FAILURE') `
    'PROGRESS_STALE_WITH_DEVICE_IO_ERROR' 'stale progress with device event is distinguished'
Assert-Equal (Get-R4B1C2ProgressDeviceClassification -ProgressState 'CHILD_PROGRESS_STALE' -DeviceState 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE') `
    'PROGRESS_STALE_DEVICE_OBSERVATION_UNAVAILABLE' 'stale progress with unavailable device observation is not mislabeled as clean'
Assert-Equal (Get-R4B1C2ProgressDeviceClassification -ProgressState 'CHILD_PROGRESS_AVAILABLE' -DeviceState 'BACKING_DEVICE_IO_FAILURE') `
    'DEVICE_IO_FAILURE_BEFORE_PROGRESS_STALE' 'device failure before stale progress is distinguished'
$healthyHostGuard = Get-R4B1C2HostGuardDecision -MemoryObservation $healthyMemory -DeviceObservation $none -ProgressState 'CHILD_PROGRESS_AVAILABLE'
Assert-Equal $healthyHostGuard.state 'HOST_GUARD_OK' 'healthy host and device permit continuation'
Assert-Equal $healthyHostGuard.should_terminate $false 'healthy host and device do not request termination'
$unavailableHostGuard = Get-R4B1C2HostGuardDecision `
    -MemoryObservation (New-R4B1C2HostMemoryDecision -Observation $missingMemory `
        -MinimumAvailablePhysicalBytes $reserve -MinimumCommitHeadroomBytes $reserve) `
    -DeviceObservation $none -ProgressState 'CHILD_PROGRESS_AVAILABLE'
Assert-Equal $unavailableHostGuard.state 'HOST_MEMORY_OBSERVATION_UNAVAILABLE' 'unavailable host observation retains typed guard state'
Assert-Equal $unavailableHostGuard.should_terminate $true 'unavailable host observation requests existing termination path'
$failedHostGuard = Get-R4B1C2HostGuardDecision -MemoryObservation $healthyMemory `
    -DeviceObservation ([pscustomobject]@{ state = 'BACKING_DEVICE_RESET'; source = 'synthetic'; metric = 'UASPStor 129'; threshold = 'any new reset'; affected_device = $targetDevice; reason = 'injected reset' }) `
    -ProgressState 'CHILD_PROGRESS_AVAILABLE'
Assert-Equal $failedHostGuard.should_terminate $true 'device failure requests existing termination path'

$frozenFiles = [ordered]@{
    'evidence/OV1-001/OV1-001_PACKAGE009_TERMINAL_HOST_FREEZE_EVIDENCE_RECEIPT.json' = '615bc843e1665895fc5af5315f450d663e50a76965ce183c5e7adbfc33d421d0'
    'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-009/owner-resource-terminal-receipt.json' = '77ec65c79797c51b04da38c10179f43d6d6363096f844924625ed40c74d2fb74'
    'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-009/one-use-consumption.json' = '9826d0071f653b962ada4f8397eb690b61eee2c721eaf5f9ab7dfb59f0b1c587'
    'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-009/resource-gap-progress.json' = 'f90b86ca66865289175ea4e6aac5ee120ecc60efb43dd4ce30219ff89f6b802d'
    'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-009/owner-wrapper-heartbeat-history.jsonl' = 'e16598078bfcc8f3fe45bbdc7489a3aefee9d6a671b9e0d43c644385bb30a938'
    'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-009/process-tree-resource-samples.jsonl' = '4f42d7da31a7340f7cfa153f59662b1d6514129caab27a38dbeddd55a8e50144'
    'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-009/resource-gap-os-peak-process-tree.json' = 'afdc6fc0e3d6897f65a2f7501c25e87f21f30fa271370e315128dfbb83ac8c61'
    'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-009/resource-gap-wrapper-phase-timing.json' = 'ac1da9bd7ca03a5c143fdaa8e3ecc30405505c9fde41447c1de53d2317a00edc'
    'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-009/resource-gap-wrapper-io-ledger.json' = '34cca5632e82b40d8fe94aec920b25a09cc5a7c8cad57344ea2561fb72206f45'
    'evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-009/resource-gap-output-manifest.json' = '6b40e8718db3a51d4b0b44ab69864b89463eff7c4318954b6a3546ab0d0f3c12'
}
foreach ($entry in $frozenFiles.GetEnumerator()) {
    $path = Join-Path $repositoryRoot $entry.Key.Replace('/', '\')
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Frozen Package009 artifact missing: $($entry.Key)" }
    $actual = (Get-FileHash -LiteralPath $path -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant()
    Assert-Equal $actual ([string]$entry.Value) "Package009 immutable artifact $($entry.Key)"
}

[pscustomobject]@{
    schema = 'ov1.r4b1c2.host-resource-guard-synthetic-test.v1'
    result = 'PASS'; synthetic_scenario_count = $checks.Count
    scenarios = @($checks); heavy_workload_started = $false
} | ConvertTo-Json -Depth 8
