param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("tcp", "udp", "mqtt", "modbus")]
    [string]$Transport,
    [Parameter(Mandatory = $true)]
    [string]$Identity,
    [string]$BoardPort,
    [string]$ModbusHost,
    [string]$GatewayConfig = (Join-Path $PSScriptRoot "..\..\config\gateway.json"),
    [string]$NvsOffset,
    [switch]$FlashNvs
)

$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$provision = Join-Path $PSScriptRoot "provision.py"
$output = Join-Path $repo "firmware\build\provision"
$csv = Join-Path $output "nvs_B_$Transport.csv"
$image = Join-Path $output "nvs_B_$Transport.bin"
$configPath = (Resolve-Path $GatewayConfig).Path

if ($Transport -eq "modbus" -and [string]::IsNullOrWhiteSpace($ModbusHost)) {
    throw "For Modbus, pass -ModbusHost with ESP32 B's reachable IPv4 address."
}
if ($FlashNvs -and [string]::IsNullOrWhiteSpace($NvsOffset)) {
    throw "Before flashing, inspect the ESP-IDF partition table and pass its NVS address with -NvsOffset."
}
if ($FlashNvs -and [string]::IsNullOrWhiteSpace($BoardPort)) {
    throw "Pass ESP32 B's COM port with -BoardPort when using -FlashNvs."
}
$config = Get-Content -Raw -Path $configPath | ConvertFrom-Json
if ($null -eq $config.network) { throw "Gateway config has no network section." }

New-Item -ItemType Directory -Force -Path $output | Out-Null
python $provision nvs-csv --role B --transport $Transport --identity $Identity --out $csv
if ($LASTEXITCODE -ne 0) { throw "NVS CSV generation failed." }
python $provision nvs-bin --csv $csv --out $image
if ($LASTEXITCODE -ne 0) { throw "NVS image generation failed." }

if ($FlashNvs) {
    python -m esptool --chip esp32 -p $BoardPort -b 460800 write_flash $NvsOffset $image
    if ($LASTEXITCODE -ne 0) { throw "ESP32 B NVS flash failed; gateway config was not changed." }
}

$config.network.b_transport = $Transport
if ($Transport -eq "modbus") { $config.network.modbus_host = $ModbusHost }
$json = $config | ConvertTo-Json -Depth 32
$utf8NoBom = New-Object System.Text.UTF8Encoding -ArgumentList $false
[System.IO.File]::WriteAllText(
    $configPath,
    $json + [Environment]::NewLine,
    $utf8NoBom
)

Write-Output "ESP32 B transport set to $Transport in $configPath"
Write-Output "Generated NVS image: $image"
if (-not $FlashNvs) {
    Write-Output "NVS was not flashed. Flash only the NVS partition at its verified offset, then reboot ESP32 B."
}
