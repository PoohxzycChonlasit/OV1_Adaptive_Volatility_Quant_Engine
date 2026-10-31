$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $root 'tools\market_data\r4b1c2_resource_gap_helpers.ps1')

$volumes = @(
    [pscustomobject]@{
        role = 'source'; path_root = 'F:\'; drive_letter = 'F'; volume_unique_id = '\\?\Volume{source-Ω}\'
        volume_path = '\\?\Volume{source-Ω}\'; file_system = 'NTFS'; health_status = 'Healthy'
        operational_status = @('OK'); disk_numbers = @(1)
        partitions = @([pscustomobject]@{
            disk_number = 1; partition_number = 1; guid = 'partition-guid-1'; unique_id = 'partition-id-1'
            offset_bytes = [long]1048576; size_bytes = [long]10000000000; type = 'Basic'
        })
    },
    [pscustomobject]@{
        role = 'existing_spool'; path_root = 'G:\'; drive_letter = 'G'; volume_unique_id = '\\?\Volume{spool-Ω}\'
        volume_path = '\\?\Volume{spool-Ω}\'; file_system = 'NTFS'; health_status = 'Healthy'
        operational_status = @('OK'); disk_numbers = @(1)
        partitions = @([pscustomobject]@{
            disk_number = 1; partition_number = 2; guid = 'partition-guid-2'; unique_id = 'partition-id-2'
            offset_bytes = [long]2097152; size_bytes = [long]10000000000; type = 'Basic'
        })
    },
    [pscustomobject]@{
        role = 'output'; path_root = 'H:\'; drive_letter = 'H'; volume_unique_id = '\\?\Volume{output-Ω}\'
        volume_path = '\\?\Volume{output-Ω}\'; file_system = 'NTFS'; health_status = 'Healthy'
        operational_status = @('OK'); disk_numbers = @(1)
        partitions = @([pscustomobject]@{
            disk_number = 1; partition_number = 3; guid = 'partition-guid-3'; unique_id = 'partition-id-3'
            offset_bytes = [long]3145728; size_bytes = [long]10000000000; type = 'Basic'
        })
    }
)
$mapping = [pscustomobject]@{
    contract = 'ov1.r4b1c2.device-mapping.v1'; signature_algorithm = 'SHA256'
    observed_at_utc = '2026-10-04T00:00:00Z'
    volumes = $volumes
    devices = @([pscustomobject]@{
        disk_number = 1; unique_id = 'device-identity-1'; serial_number = 'SERIAL-Ω'
        pnp_device_id = 'SCSI\DISK\TARGET'; bus_type = 'NVMe'; scsi_port = $null
        health_status = 'Healthy'; operational_status = @('Online'); model = 'NVMe Ω model'; path_id = '0:0:0:0'
    })
    all_devices = @([pscustomobject]@{
        disk_number = 1; model = 'NVMe Ω model'; pnp_device_id = 'SCSI\DISK\TARGET'
        scsi_port = $null; serial_number = 'SERIAL-Ω'
    })
    display_text = "source | F | device`noutput | H | device"
}

function New-ReversedNotePropertyObject {
    param([Parameter(Mandatory = $true)][psobject]$InputObject)

    $properties = @($InputObject.PSObject.Properties | Where-Object { $_.MemberType -eq 'NoteProperty' })
    [array]::Reverse($properties)
    $result = [ordered]@{}
    foreach ($property in $properties) {
        $value = $property.Value
        if ($value -is [System.Array]) {
            $value = [object[]]@($value | ForEach-Object {
                if ($null -eq $_ -or $_ -is [string] -or $_ -is [System.ValueType]) { $_ }
                else { New-ReversedNotePropertyObject -InputObject $_ }
            })
        } elseif ($value -is [pscustomobject]) {
            $value = New-ReversedNotePropertyObject -InputObject $value
        }
        $result[$property.Name] = $value
    }
    return [pscustomobject]$result
}

$signature = Get-R4B1C2BackingDeviceMapSignature -Mapping $mapping
$reordered = New-ReversedNotePropertyObject -InputObject $mapping
$reorderedVolumes = [object[]]@($reordered.volumes)
[array]::Reverse($reorderedVolumes)
$reordered.volumes = $reorderedVolumes
$reordered.display_text = "unwrapped multiline display`nwith unrelated spacing"
$reorderedSignature = Get-R4B1C2BackingDeviceMapSignature -Mapping $reordered
if ($signature -cne $reorderedSignature) { throw 'Canonical digest changed with input array/display order.' }
if ($signature -notmatch '^[0-9a-f]{64}$') { throw 'Canonical mapping signature is not lowercase SHA-256.' }

$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Repository virtualenv Python is unavailable.' }
$inheritedPythonPath = @($env:PYTHONPATH -split ';' | Where-Object { $_ })
$env:PYTHONPATH = (@($root, (Join-Path $root 'src')) + $inheritedPythonPath | Select-Object -Unique) -join ';'
$mapping | Add-Member -NotePropertyName signature -NotePropertyValue $signature -Force
$json = ConvertTo-Json -InputObject $mapping -Depth 24 -Compress
$pythonCode = 'import json,sys; from tools.market_data.r4b1c2_eligibility import canonical_device_mapping_payload; value=json.load(sys.stdin); print(json.dumps(canonical_device_mapping_payload(value),sort_keys=True,separators=(",",":"),ensure_ascii=False))'
$pythonCanonical = (($json | & $python -c $pythonCode) -join '').Trim()
if ($LASTEXITCODE -ne 0) { throw "Python canonical digest check failed with exit code $LASTEXITCODE." }
$powershellCanonical = Get-R4B1C2BackingDeviceMapCanonicalJson -Mapping $mapping
if ($powershellCanonical -cne $pythonCanonical) {
    $mismatchAt = 0
    $limit = [Math]::Min($powershellCanonical.Length, $pythonCanonical.Length)
    while ($mismatchAt -lt $limit -and $powershellCanonical[$mismatchAt] -ceq $pythonCanonical[$mismatchAt]) { $mismatchAt++ }
    $psFragment = $powershellCanonical.Substring([Math]::Max(0, $mismatchAt - 24), [Math]::Min(80, $powershellCanonical.Length - [Math]::Max(0, $mismatchAt - 24)))
    $pyFragment = $pythonCanonical.Substring([Math]::Max(0, $mismatchAt - 24), [Math]::Min(80, $pythonCanonical.Length - [Math]::Max(0, $mismatchAt - 24)))
    throw "Canonical JSON differs at character $mismatchAt (PS length $($powershellCanonical.Length), Python length $($pythonCanonical.Length)): PS=[$psFragment] Python=[$pyFragment]"
}
$pythonSignatureCode = 'import hashlib,sys; print(hashlib.sha256(sys.stdin.buffer.read().rstrip(b"\r\n")).hexdigest())'
$pythonSignature = (($powershellCanonical | & $python -c $pythonSignatureCode) -join '').Trim()
if ($LASTEXITCODE -ne 0) { throw "Python canonical SHA-256 check failed with exit code $LASTEXITCODE." }
if ($signature -cne $pythonSignature) {
    throw "PowerShell/Python canonical mapping digest differs: $signature != $pythonSignature"
}

[pscustomobject]@{
    schema = 'ov1.r4b1c2.device-mapping-signature-cross-language-test.v1'
    result = 'PASS'
    contract = $mapping.contract
    algorithm = $mapping.signature_algorithm
    signature = $signature
    property_and_display_order_stable = $true
    unicode_utf8_cross_language_match = $true
    heavy_workload_started = $false
    measurement_child_started = $false
} | ConvertTo-Json -Depth 6
