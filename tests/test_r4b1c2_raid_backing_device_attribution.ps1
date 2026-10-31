$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $root 'tools\market_data\r4b1c2_resource_gap_helpers.ps1')

$script:checks = [Collections.Generic.List[string]]::new()
$script:fixture = $null

function Assert-RaidEqual {
    param([object]$Actual, [object]$Expected, [string]$Name)
    if ($Actual -cne $Expected) { throw "$Name expected '$Expected', got '$Actual'." }
}

function New-RaidFixture {
    $diskPnpId = 'SCSI\DISK&VEN_WDC&PROD_WDS480\DISK0'
    $controllerId = 'PCI\VEN_8086&DEV_1234\CONTROLLER0'
    return [pscustomobject]@{
        volumes = @([pscustomobject]@{
            DriveLetter = 'C'; UniqueId = 'VOLUME-C-GUID'; Path = '\\?\Volume{C-GUID}\'
            FileSystem = 'NTFS'; HealthStatus = 'Healthy'; OperationalStatus = @('OK')
        })
        partitions = @([pscustomobject]@{
            DriveLetter = 'C'; DiskNumber = 0; PartitionNumber = 3; Guid = '{PARTITION-GUID}'
            UniqueId = '{PARTITION-UNIQUE-ID}'; Offset = [long]1048576; Size = [long]100000000000; Type = 'Basic'
        })
        disks = @([pscustomobject]@{
            Number = 0; BusType = 'RAID'; UniqueId = 'DISK-UNIQUE-0'; SerialNumber = 'SERIAL-RAID-0'
            FriendlyName = 'WDC MODEL'; Path = '\\?\scsi#disk&ven_wdc&prod_wds480#disk0'
            Location = 'Integrated : Bus 0 : Device 23 : Function 0 : Adapter 0 : Port 0 : Target 1 : LUN 0'
            HealthStatus = 'Healthy'; OperationalStatus = @('Online')
        })
        win32 = @([pscustomobject]@{
            Index = 0; DeviceID = '\\.\PHYSICALDRIVE0'; Model = 'WDC MODEL'; PNPDeviceID = $diskPnpId
            SerialNumber = 'SERIAL-RAID-0'; SCSIPort = 0; SCSIBus = 0; SCSITargetId = 1
            SCSILogicalUnit = 0; Status = 'OK'
        })
        msft_disks = @([pscustomobject]@{ Number = 0; UniqueId = 'DISK-UNIQUE-0' })
        physical_disks = @([pscustomobject]@{
            DeviceId = '0'; UniqueId = 'DISK-UNIQUE-0'; SerialNumber = 'SERIAL-RAID-0'
            FriendlyName = 'WDC MODEL'; BusType = 'RAID'; HealthStatus = 'Healthy'; OperationalStatus = @('OK')
        })
        pnp_devices = @(
            [pscustomobject]@{ InstanceId = $diskPnpId; Class = 'DiskDrive'; Status = 'OK'; Present = $true },
            [pscustomobject]@{ InstanceId = $controllerId; Class = 'SCSIAdapter'; Status = 'OK'; Present = $true }
        )
        pnp_parent_properties = @([pscustomobject]@{ KeyName = 'DEVPKEY_Device_Parent'; Data = $controllerId })
        physical_query_called = $false
        fail_path_test = $false
    }
}

function Test-Path {
    [CmdletBinding()]
    param([string]$LiteralPath, [string]$PathType)
    return (-not $script:fixture.fail_path_test)
}

function Get-Volume {
    [CmdletBinding()]
    param([string]$DriveLetter)
    return @($script:fixture.volumes | Where-Object { [string]$_.DriveLetter -ieq $DriveLetter })
}

function Get-Partition {
    [CmdletBinding()]
    param([string]$DriveLetter)
    return @($script:fixture.partitions | Where-Object { [string]$_.DriveLetter -ieq $DriveLetter })
}

function Get-Disk {
    [CmdletBinding()]
    param([int]$Number)
    return @($script:fixture.disks | Where-Object {
        $parsed = 0
        [int]::TryParse([string]$_.Number, [ref]$parsed) -and $parsed -eq $Number
    })
}

function Get-CimInstance {
    [CmdletBinding()]
    param([string]$Namespace, [string]$ClassName)
    switch -Exact ($ClassName) {
        'Win32_DiskDrive' { return @($script:fixture.win32) }
        'MSFT_Disk' { return @($script:fixture.msft_disks) }
        default { throw "Unexpected CIM class in deterministic fixture: $ClassName" }
    }
}

function Get-PhysicalDisk {
    [CmdletBinding()]
    param()
    $script:fixture.physical_query_called = $true
    return @($script:fixture.physical_disks)
}

function Get-PnpDevice {
    [CmdletBinding()]
    param([string]$InstanceId)
    $expected = ([string]$InstanceId).Trim().ToUpperInvariant()
    return @($script:fixture.pnp_devices | Where-Object {
        ([string]$_.InstanceId).Trim().ToUpperInvariant() -ceq $expected
    })
}

function Get-PnpDeviceProperty {
    [CmdletBinding()]
    param([string]$InstanceId, [string]$KeyName)
    if ($KeyName -cne 'DEVPKEY_Device_Parent') { throw "Unexpected PnP property: $KeyName" }
    return @($script:fixture.pnp_parent_properties)
}

function Get-WinEvent {
    [CmdletBinding()]
    param([string]$LogName, [string]$FilterXPath, [int]$MaxEvents, [switch]$Oldest)
    if ($PSBoundParameters.ContainsKey('FilterXPath')) {
        throw 'No filtered query should be needed when the event cursor has not advanced.'
    }
    if ($Oldest) { return [pscustomobject]@{ RecordId = [long]1; TimeCreated = [DateTime]::UtcNow } }
    return [pscustomobject]@{ RecordId = [long]100; TimeCreated = [DateTime]::UtcNow }
}

function Get-RaidMap {
    return Get-R4B1C2BackingDeviceMap -Paths ([ordered]@{ source = 'C:\fixture\source' })
}

function Assert-RaidMapUnavailable {
    param([string]$Name, [scriptblock]$Mutation)
    $script:fixture = New-RaidFixture
    & $Mutation
    $observation = Get-RaidMap
    Assert-RaidEqual $observation.state 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE' $Name
    $script:checks.Add($Name)
    return $observation
}

# Existing non-RAID support must remain independent of RAID-only providers and fields.
$script:fixture = New-RaidFixture
$script:fixture.disks[0].BusType = 'USB'
$script:fixture.physical_disks = @()
$script:fixture.msft_disks = @()
$script:fixture.pnp_devices = @()
$usbMap = Get-RaidMap
Assert-RaidEqual $usbMap.state 'BACKING_DEVICE_OK' 'supported non-RAID device remains accepted'
Assert-RaidEqual $usbMap.mapping.devices[0].serial_number 'SERIAL-RAID-0' 'non-RAID mapping retains existing serial behavior'
if ($usbMap.mapping.devices[0].PSObject.Properties['raid_attribution']) { throw 'Non-RAID device received RAID attribution.' }
Assert-RaidEqual $script:fixture.physical_query_called $false 'non-RAID path does not query RAID-only providers'
$script:checks.Add('supported non-RAID behavior unchanged')

$script:fixture = New-RaidFixture
$script:fixture.disks[0].BusType = 'iSCSI'
$unsupported = Get-RaidMap
Assert-RaidEqual $unsupported.state 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE' 'unsupported non-RAID bus remains rejected'
Assert-RaidEqual $unsupported.source 'Get-Disk.BusType' 'unsupported non-RAID source remains unchanged'
Assert-RaidEqual $script:fixture.physical_query_called $false 'unsupported non-RAID path does not enter RAID attribution'
$script:checks.Add('unsupported non-RAID behavior unchanged')

# The complete RAID fixture is accepted only as the bounded OS-visible-disk classification.
$script:fixture = New-RaidFixture
$raidMap = Get-RaidMap
Assert-RaidEqual $raidMap.state 'BACKING_DEVICE_OK' 'complete RAID identity crosswalk'
Assert-RaidEqual $raidMap.mapping.devices[0].bus_type 'RAID' 'RAID BusType retained'
Assert-RaidEqual $raidMap.mapping.devices[0].raid_attribution 'RAID_SINGLE_OS_DISK_ATTRIBUTABLE' 'only allowed RAID classification'
if ($raidMap.mapping.devices[0].PSObject.Properties['raid_member_chain_verified'] -or
    $raidMap.mapping.devices[0].PSObject.Properties['physical_array_members_verified']) {
    throw 'RAID attribution claimed hidden member or physical array verification.'
}
$serializedRaidMap = ConvertTo-Json -InputObject $raidMap.mapping -Depth 24 -Compress
if ($serializedRaidMap.Contains('SERIAL-RAID-0') -or $serializedRaidMap.Contains('DISK-UNIQUE-0') -or
    $serializedRaidMap.Contains('SCSI\DISK&VEN_WDC') -or $serializedRaidMap.Contains('PCI\VEN_8086')) {
    throw 'RAID mapping persisted a raw serial or raw storage/PnP identifier.'
}
if ($raidMap.mapping.devices[0].serial_fingerprint -notmatch '^[0-9a-f]{64}$' -or
    $raidMap.mapping.devices[0].raid_identity.controller_parent.instance_id_sha256 -notmatch '^[0-9a-f]{64}$') {
    throw 'RAID mapping omitted deterministic identity fingerprints.'
}
$script:checks.Add('conditional RAID pass, classification, hidden-member boundary, and raw-identity redaction')

# Optional PnP Present metadata must remain unknown when the provider omits it.
$script:fixture = New-RaidFixture
foreach ($device in $script:fixture.pnp_devices) { $device.PSObject.Properties.Remove('Present') }
$pnpPresenceUnavailable = Get-RaidMap
Assert-RaidEqual $pnpPresenceUnavailable.state 'BACKING_DEVICE_OK' 'PnP status remains usable when optional Present metadata is omitted'
if ($null -ne $pnpPresenceUnavailable.mapping.devices[0].raid_identity.pnp_disk.present -or
    $null -ne $pnpPresenceUnavailable.mapping.devices[0].raid_identity.controller_parent.present) {
    throw 'RAID evidence promoted omitted PnP Present metadata to true.'
}
$script:checks.Add('omitted optional PnP Present metadata remains unknown')

# Provider strings may differ only by deterministic case/outer-whitespace representation.
$script:fixture = New-RaidFixture
$script:fixture.disks[0].UniqueId = ' disk-unique-0 '
$script:fixture.disks[0].SerialNumber = ' serial-raid-0 '
$script:fixture.disks[0].FriendlyName = 'wdc model '
$script:fixture.disks[0].Path = ' \\?\SCSI#DISK&VEN_WDC&PROD_WDS480#DISK0 '
$script:fixture.win32[0].SerialNumber = 'SERIAL-RAID-0 '
$script:fixture.win32[0].Model = ' wdc model'
$script:fixture.win32[0].PNPDeviceID = ' scsi\disk&ven_wdc&prod_wds480\disk0 '
$script:fixture.physical_disks[0].UniqueId = ' Disk-Unique-0'
$script:fixture.physical_disks[0].SerialNumber = ' serial-raid-0 '
$script:fixture.physical_disks[0].FriendlyName = 'wdc model '
$script:fixture.msft_disks[0].UniqueId = ' disk-unique-0 '
$normalizedRaidMap = Get-RaidMap
Assert-RaidEqual $normalizedRaidMap.state 'BACKING_DEVICE_OK' 'documented identity normalization'
Assert-RaidEqual $normalizedRaidMap.mapping.signature $raidMap.mapping.signature 'normalization produces a stable signed mapping'
$script:checks.Add('deterministic trim/case normalization')

$failureCases = @(
    [pscustomobject]@{ name = 'missing Get-Disk UniqueId'; action = { $script:fixture.disks[0].UniqueId = '' } },
    [pscustomobject]@{ name = 'missing Get-Disk serial'; action = { $script:fixture.disks[0].SerialNumber = '' } },
    [pscustomobject]@{ name = 'multiple Get-Disk matches'; action = { $script:fixture.disks += $script:fixture.disks[0].PSObject.Copy() } },
    [pscustomobject]@{ name = 'missing Win32 identity'; action = { $script:fixture.win32 = @() } },
    [pscustomobject]@{ name = 'multiple Win32 identities'; action = { $script:fixture.win32 += $script:fixture.win32[0].PSObject.Copy() } },
    [pscustomobject]@{ name = 'Get-Disk and Win32 serial mismatch'; action = { $script:fixture.win32[0].SerialNumber = 'OTHER-SERIAL' } },
    [pscustomobject]@{ name = 'Get-Disk and Win32 model mismatch'; action = { $script:fixture.win32[0].Model = 'OTHER MODEL' } },
    [pscustomobject]@{ name = 'Win32 DeviceID mismatch'; action = { $script:fixture.win32[0].DeviceID = '\\.\PHYSICALDRIVE7' } },
    [pscustomobject]@{ name = 'missing MSFT_Disk'; action = { $script:fixture.msft_disks = @() } },
    [pscustomobject]@{ name = 'multiple MSFT_Disk matches'; action = { $script:fixture.msft_disks += $script:fixture.msft_disks[0].PSObject.Copy() } },
    [pscustomobject]@{ name = 'missing MSFT_Disk UniqueId'; action = { $script:fixture.msft_disks[0].UniqueId = '' } },
    [pscustomobject]@{ name = 'MSFT_Disk identity mismatch'; action = { $script:fixture.msft_disks[0].UniqueId = 'OTHER-DISK' } },
    [pscustomobject]@{ name = 'missing MSFT_PhysicalDisk'; action = { $script:fixture.physical_disks = @() } },
    [pscustomobject]@{ name = 'multiple MSFT_PhysicalDisk matches'; action = { $script:fixture.physical_disks += $script:fixture.physical_disks[0].PSObject.Copy() } },
    [pscustomobject]@{ name = 'MSFT_PhysicalDisk identity mismatch'; action = { $script:fixture.physical_disks[0].UniqueId = 'OTHER-DISK' } },
    [pscustomobject]@{ name = 'MSFT_PhysicalDisk serial mismatch'; action = { $script:fixture.physical_disks[0].SerialNumber = 'OTHER-SERIAL' } },
    [pscustomobject]@{ name = 'MSFT_PhysicalDisk BusType mismatch'; action = { $script:fixture.physical_disks[0].BusType = 'SATA' } },
    [pscustomobject]@{ name = 'missing PnP disk identity'; action = { $script:fixture.pnp_devices = @($script:fixture.pnp_devices[1]) } },
    [pscustomobject]@{ name = 'PnP and Win32 identity mismatch'; action = { $script:fixture.pnp_devices[0].InstanceId = 'SCSI\DISK\OTHER' } },
    [pscustomobject]@{ name = 'unhealthy PnP disk'; action = { $script:fixture.pnp_devices[0].Status = 'ERROR' } },
    [pscustomobject]@{ name = 'missing controller parent'; action = { $script:fixture.pnp_parent_properties = @() } },
    [pscustomobject]@{ name = 'multiple controller parents'; action = { $script:fixture.pnp_parent_properties += [pscustomobject]@{ KeyName = 'DEVPKEY_Device_Parent'; Data = 'PCI\VEN_8086&DEV_5678\OTHER' } } },
    [pscustomobject]@{ name = 'controller parent unavailable'; action = { $script:fixture.pnp_devices = @($script:fixture.pnp_devices[0]) } },
    [pscustomobject]@{ name = 'controller identity mismatch'; action = { $script:fixture.pnp_parent_properties[0].Data = 'PCI\VEN_8086&DEV_5678\OTHER' } },
    [pscustomobject]@{ name = 'unhealthy controller'; action = { $script:fixture.pnp_devices[1].Status = 'ERROR' } },
    [pscustomobject]@{ name = 'unhealthy Get-Disk'; action = { $script:fixture.disks[0].HealthStatus = 'Warning' } },
    [pscustomobject]@{ name = 'unavailable Get-Disk health'; action = { $script:fixture.disks[0].HealthStatus = $null } },
    [pscustomobject]@{ name = 'unavailable Get-Disk operational status'; action = { $script:fixture.disks[0].OperationalStatus = @() } },
    [pscustomobject]@{ name = 'unhealthy volume'; action = { $script:fixture.volumes[0].HealthStatus = 'Warning' } },
    [pscustomobject]@{ name = 'unavailable volume health'; action = { $script:fixture.volumes[0].HealthStatus = $null } },
    [pscustomobject]@{ name = 'unhealthy MSFT_PhysicalDisk'; action = { $script:fixture.physical_disks[0].HealthStatus = 'Warning' } },
    [pscustomobject]@{ name = 'unavailable MSFT_PhysicalDisk health'; action = { $script:fixture.physical_disks[0].HealthStatus = $null } },
    [pscustomobject]@{ name = 'ambiguous volume'; action = { $script:fixture.volumes += $script:fixture.volumes[0].PSObject.Copy() } },
    [pscustomobject]@{ name = 'missing partition'; action = { $script:fixture.partitions = @() } },
    [pscustomobject]@{ name = 'ambiguous partition'; action = { $script:fixture.partitions += $script:fixture.partitions[0].PSObject.Copy() } },
    [pscustomobject]@{ name = 'partition maps to multiple disks'; action = { $script:fixture.partitions += [pscustomobject]@{ DriveLetter = 'C'; DiskNumber = 1; PartitionNumber = 4; Guid = '{P2}'; UniqueId = '{P2-ID}'; Offset = [long]0; Size = [long]1000; Type = 'Basic' } } },
    [pscustomobject]@{ name = 'missing partition identity'; action = { $script:fixture.partitions[0].Guid = '' } },
    [pscustomobject]@{ name = 'missing Win32 SCSI coordinate'; action = { $script:fixture.win32[0].SCSILogicalUnit = $null } },
    [pscustomobject]@{ name = 'unhealthy Win32 disk'; action = { $script:fixture.win32[0].Status = 'Error' } },
    [pscustomobject]@{ name = 'unhealthy MSFT_PhysicalDisk operational status'; action = { $script:fixture.physical_disks[0].OperationalStatus = @('Degraded') } }
)
foreach ($case in $failureCases) {
    [void](Assert-RaidMapUnavailable -Name $case.name -Mutation $case.action)
}

# Real runner integration remains generic: only BACKING_DEVICE_OK authorizes the storage gate.
$script:fixture = New-RaidFixture
$baseline = New-R4B1C2BackingDeviceBaseline -Paths ([ordered]@{ source = 'C:\fixture\source' })
Assert-RaidEqual $baseline.state 'BACKING_DEVICE_OK' 'run-specific event baseline accepts complete RAID map'
$health = Get-R4B1C2BackingDeviceHealthObservation -Baseline $baseline -Paths ([ordered]@{ source = 'C:\fixture\source' })
Assert-RaidEqual $health.state 'BACKING_DEVICE_OK' 'runtime guard consumes generic successful observer state'
$runnerPath = Join-Path $root 'tools\market_data\run_r4b1c2_direct_python_resource_qualification.ps1'
$runnerSource = Get-Content -LiteralPath $runnerPath -Raw
if ($runnerSource -notmatch '\$script:deviceBaseline\.state\s+-ne\s+''BACKING_DEVICE_OK''' -or
    $runnerSource -match 'raid_attribution|RAID_SINGLE_OS_DISK_ATTRIBUTABLE') {
    throw 'Direct-Python runner gained a RAID-specific bypass instead of consuming the observer state.'
}
$script:checks.Add('generic direct-Python baseline and runtime guard integration')

# All existing monitored event classes and fail-closed attribution semantics apply to RAID mappings.
$raidBaseline = [pscustomobject]@{ state = 'BACKING_DEVICE_OK'; cursor_record_id = [long]100; mapping = $raidMap.mapping }
$currentRaidMap = [pscustomobject]@{ state = 'BACKING_DEVICE_OK'; source = 'synthetic'; reason = $null; mapping = $raidMap.mapping }
function New-RaidEvent {
    param([string]$Provider, [int]$Id, [long]$RecordId, [hashtable]$Data, [string[]]$Values)
    return [pscustomobject]@{
        provider = $Provider; id = $Id; record_id = $RecordId; timestamp_utc = '2026-10-06T00:00:00Z'
        data = $Data; values = @($Values)
    }
}
function Invoke-RaidEventCase {
    param([string]$Name, [object[]]$Events, [long]$Oldest = 1, [long]$Latest = 101, [int]$Limit = 256)
    $result = Test-R4B1C2BackingDeviceEvents -Baseline $raidBaseline -CurrentMappingObservation $currentRaidMap `
        -CurrentOldestRecordId $Oldest -CurrentLatestRecordId $Latest -Events $Events -MaximumEvents $Limit
    $script:checks.Add($Name)
    return $result
}
$disk51Event = Invoke-RaidEventCase 'mapped Disk 51 fails' @((New-RaidEvent 'disk' 51 101 @{} @('\Device\Harddisk0\DR0')))
Assert-RaidEqual $disk51Event.state 'BACKING_DEVICE_IO_FAILURE' 'RAID Disk 51 outcome'
$disk153Event = Invoke-RaidEventCase 'mapped Disk 153 fails' @((New-RaidEvent 'disk' 153 101 @{} @('\Device\Harddisk0\DR0')))
Assert-RaidEqual $disk153Event.state 'BACKING_DEVICE_IO_FAILURE' 'RAID Disk 153 outcome'
$ntfsEvent = Invoke-RaidEventCase 'mapped NTFS 140 fails and redacts serial' @((New-RaidEvent 'Microsoft-Windows-Ntfs' 140 101 `
    @{ VolumeId = 'C:'; DeviceSerialNumber = 'SERIAL-RAID-0' } @()))
Assert-RaidEqual $ntfsEvent.state 'BACKING_DEVICE_IO_FAILURE' 'RAID NTFS 140 outcome'
$ntfsJson = ConvertTo-Json -InputObject $ntfsEvent -Depth 10 -Compress
if ($ntfsJson.Contains('SERIAL-RAID-0') -or -not $ntfsJson.Contains('DeviceSerialNumberSha256')) {
    throw 'RAID NTFS event evidence did not redact and fingerprint the serial.'
}
$resetEvent = Invoke-RaidEventCase 'mapped reset 129 fails' @((New-RaidEvent 'UASPStor' 129 101 @{} @('\Device\RaidPort0')))
Assert-RaidEqual $resetEvent.state 'BACKING_DEVICE_RESET' 'RAID reset 129 outcome'
$unknownDiskEvent = Invoke-RaidEventCase 'unknown new disk attribution fails closed' @((New-RaidEvent 'disk' 153 101 @{} @('\Device\Harddisk7\DR7')))
Assert-RaidEqual $unknownDiskEvent.state 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE' 'unknown RAID disk event outcome'
$unknownPortEvent = Invoke-RaidEventCase 'unknown new controller port fails closed' @((New-RaidEvent 'UASPStor' 129 101 @{} @('\Device\RaidPort9')))
Assert-RaidEqual $unknownPortEvent.state 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE' 'unknown RAID reset port outcome'
$eventGap = Invoke-RaidEventCase 'event baseline gap fails closed' @() -Oldest 102
Assert-RaidEqual $eventGap.state 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE' 'RAID event gap outcome'
$eventSaturation = Invoke-RaidEventCase 'event query saturation fails closed' @(
    (New-RaidEvent 'disk' 153 101 @{} @('\Device\Harddisk0\DR0')),
    (New-RaidEvent 'disk' 153 102 @{} @('\Device\Harddisk0\DR0'))
) -Latest 102 -Limit 1
Assert-RaidEqual $eventSaturation.state 'BACKING_DEVICE_OBSERVATION_UNAVAILABLE' 'RAID event saturation outcome'
$oldEvent = Invoke-RaidEventCase 'pre-baseline historical event remains ignored' @((New-RaidEvent 'disk' 153 99 @{} @('\Device\Harddisk0\DR0'))) -Latest 100
Assert-RaidEqual $oldEvent.state 'BACKING_DEVICE_OK' 'RAID pre-baseline event outcome'

# Each cross-source identity category is part of the signed map and detects start/runtime/end drift.
foreach ($drift in @(
    [pscustomobject]@{ name = 'Get-Disk identity drift'; path = 'get_disk'; field = 'unique_id_sha256' },
    [pscustomobject]@{ name = 'physical-disk identity drift'; path = 'msft_physical_disk'; field = 'unique_id_sha256' },
    [pscustomobject]@{ name = 'PnP/controller identity drift'; path = 'controller_parent'; field = 'instance_id_sha256' }
)) {
    $changed = $raidMap.mapping | ConvertTo-Json -Depth 24 | ConvertFrom-Json
    $device = $changed.devices[0]
    if ($drift.path -eq 'get_disk') { $device.raid_identity.get_disk.unique_id_sha256 = ('f' * 64) }
    elseif ($drift.path -eq 'msft_physical_disk') { $device.raid_identity.msft_physical_disk.unique_id_sha256 = ('f' * 64) }
    else { $device.raid_identity.controller_parent.instance_id_sha256 = ('f' * 64) }
    $changed.signature = Get-R4B1C2BackingDeviceMapSignature -Mapping $changed
    if ($changed.signature -ceq $raidMap.mapping.signature) { throw "$($drift.name) was omitted from the signed mapping." }
    $driftObservation = [pscustomobject]@{ state = 'BACKING_DEVICE_OK'; source = 'synthetic'; reason = $null; mapping = $changed }
    $driftResult = Test-R4B1C2BackingDeviceEvents -Baseline $raidBaseline -CurrentMappingObservation $driftObservation `
        -CurrentOldestRecordId 1 -CurrentLatestRecordId 100 -Events @()
    Assert-RaidEqual $driftResult.state 'BACKING_DEVICE_CHANGED' $drift.name
    $script:checks.Add($drift.name)
}
$sameSignature = Get-R4B1C2BackingDeviceMapSignature -Mapping $raidMap.mapping
Assert-RaidEqual $sameSignature $raidMap.mapping.signature 'extended mapping equality passes'
$script:checks.Add('extended mapping equality')

[pscustomobject]@{
    schema = 'ov1.r4b1c2.raid-backing-device-attribution-synthetic-test.v1'
    result = 'PASS'
    deterministic_scenario_count = $script:checks.Count
    scenarios = @($script:checks)
    qualification_run = $false
    attempt_created = $false
    marker_consumed = $false
    replay_run = $false
    resource_policy_changed = $false
    live_authority_changed = $false
} | ConvertTo-Json -Depth 8
