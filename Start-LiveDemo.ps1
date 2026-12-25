param(
    [switch]$CheckOnly
)

$ErrorActionPreference = "Stop"

$repoRoot = $PSScriptRoot
$gatewayConfigPath = Join-Path $repoRoot "config\gateway.json"
$brokerConfigPath = Join-Path $repoRoot "firmware\build\provision\mosquitto_operator.conf"
$provisionPath = Join-Path $repoRoot "firmware\tools\provision.py"
$secretsPath = Join-Path $repoRoot "secrets"
$operatorPasswordPath = Join-Path $repoRoot "secrets\mosquitto_operator.passwd"
$operatorEnvPath = Join-Path $repoRoot "secrets\mqtt_operator.env"
$operatorCredentialsPath = Join-Path $repoRoot "secrets\mqtt_operator_client.txt"
$operatorAclPath = Join-Path $repoRoot "firmware\build\provision\mqtt_operator.acl"
$gatewayPath = Join-Path $repoRoot "gateway"
$pythonPath = Join-Path $gatewayPath ".venv\Scripts\python.exe"

function Test-TcpListener {
    param(
        [Parameter(Mandatory = $true)]
        [string]$HostName,
        [Parameter(Mandatory = $true)]
        [int]$Port
    )

    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $pending = $client.BeginConnect($HostName, $Port, $null, $null)
        if (-not $pending.AsyncWaitHandle.WaitOne(800)) {
            return $false
        }
        $client.EndConnect($pending)
        return $true
    }
    catch {
        return $false
    }
    finally {
        $client.Close()
    }
}

function Wait-TcpListener {
    param(
        [Parameter(Mandatory = $true)]
        [string]$HostName,
        [Parameter(Mandatory = $true)]
        [int]$Port,
        [int]$TimeoutSeconds = 20
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-TcpListener -HostName $HostName -Port $Port) {
            return $true
        }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Get-ListenerProcess {
    param([int]$Port)

    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
    if ($listeners.Count -eq 0) {
        return $null
    }
    return Get-Process -Id $listeners[0].OwningProcess -ErrorAction SilentlyContinue
}

function Test-MqttOperatorStatus {
    $probe = @'
import sys
import threading
from pathlib import Path

import paho.mqtt.client as mqtt

credentials_path, host, port, topic = sys.argv[1:]
credentials = {}
for line in Path(credentials_path).read_text(encoding="utf-8").splitlines():
    if "=" in line:
        key, value = line.split("=", 1)
        credentials[key] = value
if not credentials.get("username") or not credentials.get("password"):
    sys.exit(2)

connected = threading.Event()
received = threading.Event()
failed = []
client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="mct431-demo-check")
client.username_pw_set(credentials["username"], credentials["password"])

def on_connect(client, _userdata, _flags, reason_code, _properties):
    connected.set()
    if reason_code.is_failure:
        failed.append(str(reason_code))
    else:
        client.subscribe(topic, qos=1)

client.on_connect = on_connect
client.on_message = lambda *_args: received.set()
started = False
try:
    client.connect(host, int(port), keepalive=5)
    client.loop_start()
    started = True
    if not connected.wait(3) or failed or not received.wait(4):
        sys.exit(3)
except (OSError, ValueError):
    sys.exit(4)
finally:
    if started:
        client.disconnect()
        client.loop_stop()
'@
    $encodedProbe = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($probe))
    & $pythonPath -c "import base64;exec(base64.b64decode('$encodedProbe'))" `
        $operatorCredentialsPath $mqttHost $mqttPort $config.mqtt.status_topic
    return $LASTEXITCODE -eq 0
}

function Find-Mosquitto {
    $command = Get-Command "mosquitto.exe" -ErrorAction SilentlyContinue
    if ($command) {
        return $command.Source
    }

    $candidates = @(
        "C:\Program Files\Mosquitto\mosquitto.exe",
        "C:\Program Files (x86)\Mosquitto\mosquitto.exe"
    )
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) {
            return $candidate
        }
    }
    return $null
}

if (-not (Test-Path -LiteralPath $gatewayConfigPath)) {
    throw "Gateway config not found: $gatewayConfigPath"
}

$config = Get-Content -LiteralPath $gatewayConfigPath -Raw | ConvertFrom-Json
$transport = [string]$config.network.b_transport
if ($transport -notin @("tcp", "udp", "mqtt", "modbus")) {
    throw "Unsupported network.b_transport '$transport' in config\gateway.json."
}
if ($config.serial.mode -ne "pyserial") {
    throw "This live-demo launcher expects serial.mode=pyserial in config\gateway.json."
}

$serialPorts = [System.IO.Ports.SerialPort]::GetPortNames()
if ($serialPorts -notcontains $config.serial.port) {
    throw "ESP32 A is not available on $($config.serial.port). Check its USB connection and config\gateway.json."
}
if ($serialPorts -notcontains "COM9") {
    throw "ESP32 B is not available on COM9. Check its USB connection before starting the demo."
}

$sdkconfigPath = Join-Path $repoRoot "firmware\esp32_production\sdkconfig"
if (-not (Test-Path -LiteralPath $sdkconfigPath)) {
    throw "ESP32 production sdkconfig is missing: $sdkconfigPath."
}
$gatewayHostSetting = Select-String -LiteralPath $sdkconfigPath `
    -Pattern '^CONFIG_GATEWAY_HOST="([^"]+)"$' | Select-Object -First 1
if (-not $gatewayHostSetting) {
    throw "CONFIG_GATEWAY_HOST is missing from $sdkconfigPath."
}
$boardGatewayHost = $gatewayHostSetting.Matches[0].Groups[1].Value
$localIpv4 = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -eq $boardGatewayHost })
if ($localIpv4.Count -eq 0) {
    throw "The configured ESP32 B gateway address $boardGatewayHost is not assigned to this PC. Enable the Windows Mobile Hotspot (or update CONFIG_GATEWAY_HOST and reflash) before starting the demo."
}

if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw "Project Python environment not found: $pythonPath. Create gateway\.venv and install gateway\requirements.txt first."
}

& $pythonPath -c "import fastapi, uvicorn, serial, paho.mqtt.client"
if ($LASTEXITCODE -ne 0) {
    throw "Required gateway Python packages are missing from gateway\.venv."
}

$httpHost = "127.0.0.1"
$httpPort = [int]$config.network.http_port
$tcpHost = "127.0.0.1"
$tcpPort = [int]$config.network.tcp_port
$mqttEnabled = [bool]$config.mqtt.enabled
$mqttHost = [string]$config.mqtt.host
$mqttPort = [int]$config.mqtt.port
$mosquittoPath = $null
$brokerProcess = $null

if ($transport -eq "mqtt") {
    $sdkconfigPath = Join-Path $repoRoot "firmware\esp32_production\sdkconfig"
    if (-not (Test-Path -LiteralPath $sdkconfigPath)) {
        throw "ESP32 B sdkconfig is missing: $sdkconfigPath."
    }
    $mqttUriSetting = Select-String -LiteralPath $sdkconfigPath `
        -Pattern '^CONFIG_GATEWAY_MQTT_URI="([^"]+)"$' | Select-Object -First 1
    if (-not $mqttUriSetting) {
        throw "CONFIG_GATEWAY_MQTT_URI is missing from $sdkconfigPath."
    }
    $mqttUri = [Uri]$mqttUriSetting.Matches[0].Groups[1].Value
    if ($mqttUri.Scheme -ne "mqtts") {
        throw "ESP32 B MQTT URI must use mqtts:// for TLS-PSK."
    }
    if (-not (Test-TcpListener -HostName $mqttUri.Host -Port $mqttUri.Port)) {
        throw "ESP32 B TLS-PSK broker is not listening at $($mqttUri.Host):$($mqttUri.Port)."
    }
}

if ($mqttEnabled) {
    if ($mqttHost -notin @("127.0.0.1", "localhost")) {
        throw "The configured MQTT bridge uses $mqttHost. This launcher only starts a local broker."
    }

    $operatorSecretFiles = @(
        $operatorPasswordPath,
        $operatorEnvPath,
        $operatorCredentialsPath
    )
    $existingSecretFiles = @($operatorSecretFiles | Where-Object { Test-Path -LiteralPath $_ })
    if ($existingSecretFiles.Count -eq 0) {
        Write-Output "Creating local MQTT operator credentials..."
        & $pythonPath $provisionPath --secrets-dir $secretsPath operator-auth
        if ($LASTEXITCODE -ne 0) {
            throw "Could not create MQTT operator credentials. Check that Mosquitto and mosquitto_passwd are installed."
        }
    }
    elseif ($existingSecretFiles.Count -ne $operatorSecretFiles.Count) {
        throw "MQTT operator credential files are incomplete under $secretsPath. Restore the missing files or rotate credentials together."
    }

    $bridgeEnv = [regex]::Match(
        (Get-Content -LiteralPath $operatorEnvPath -Raw),
        '(?m)^MCT431_OPERATOR_MQTT_PASSWORD=([A-Za-z0-9_-]+)\s*$'
    )
    if (-not $bridgeEnv.Success) {
        throw "The MQTT bridge environment file is malformed: $operatorEnvPath."
    }
    $env:MCT431_OPERATOR_MQTT_PASSWORD = $bridgeEnv.Groups[1].Value

    Write-Output "Generating the project-local authenticated MQTT broker config on port $mqttPort..."
    & $pythonPath $provisionPath --secrets-dir $secretsPath mosquitto-conf `
        --out $brokerConfigPath --operator-port $mqttPort --operator-only
    if ($LASTEXITCODE -ne 0) {
        throw "Could not generate the authenticated operator broker config."
    }
    if (-not (Test-Path -LiteralPath $operatorAclPath)) {
        throw "Operator MQTT ACL was not generated: $operatorAclPath."
    }

    $mosquittoPath = Find-Mosquitto
    if (-not (Test-TcpListener -HostName $mqttHost -Port $mqttPort) -and -not $mosquittoPath) {
        throw "Mosquitto is not listening and mosquitto.exe was not found. Install Mosquitto or add it to PATH."
    }
}

if ($CheckOnly) {
    Write-Output "Preflight passed: ESP32 A on $($config.serial.port), ESP32 B on COM9, Python environment ready."
    if ($mqttEnabled) {
        Write-Output "MQTT broker config is ready; a listener or Mosquitto executable is available."
    }
    Write-Output "No services were started."
    exit 0
}

if ($mqttEnabled -and -not (Test-TcpListener -HostName $mqttHost -Port $mqttPort)) {
    $brokerProcessOnPort = Get-ListenerProcess -Port $mqttPort
    if ($brokerProcessOnPort) {
        throw "MQTT port $mqttPort is occupied by '$($brokerProcessOnPort.ProcessName)', not Mosquitto."
    }

    Write-Output "Starting Mosquitto for the local MQTT operator bridge..."
    $brokerProcess = Start-Process -FilePath $mosquittoPath `
        -ArgumentList ('-c "{0}" -v' -f $brokerConfigPath) `
        -WorkingDirectory $repoRoot `
        -PassThru

    if (-not (Wait-TcpListener -HostName $mqttHost -Port $mqttPort -TimeoutSeconds 20)) {
        throw "Mosquitto did not open $mqttHost`:$mqttPort. Check the broker config and its console output."
    }
    Write-Output "Mosquitto is listening on $mqttHost`:$mqttPort (PID $($brokerProcess.Id))."
}
elseif ($mqttEnabled) {
    $brokerProcess = Get-ListenerProcess -Port $mqttPort
    if ($brokerProcess -and $brokerProcess.ProcessName -ne "mosquitto") {
        throw "MQTT port $mqttPort is occupied by '$($brokerProcess.ProcessName)', not Mosquitto."
    }
    if ($brokerProcess) {
        $brokerInfo = Get-CimInstance Win32_Process -Filter "ProcessId = $($brokerProcess.Id)"
        $brokerCommandLine = if ($brokerInfo) { [string]$brokerInfo.CommandLine } else { "" }
        if ($brokerCommandLine.IndexOf($brokerConfigPath, [StringComparison]::OrdinalIgnoreCase) -lt 0) {
            throw "Mosquitto is running with a different config. Stop that listener and restart this demo so username/password and ACL enforcement are active."
        }
    }
    Write-Output "Using the existing Mosquitto listener on $mqttHost`:$mqttPort."
}

$healthUri = "http://$httpHost`:$httpPort/api/health"
$statusUri = "http://$httpHost`:$httpPort/api/status"
$gatewayProcess = $null
$health = $null

try {
    $health = Invoke-RestMethod -Uri $healthUri -TimeoutSec 2
}
catch {
    $health = $null
}

if ($health -and $health.ok) {
    $reuseGateway = -not $mqttEnabled -or (Test-MqttOperatorStatus)
    if ($reuseGateway) {
        Write-Output "Reusing the existing production gateway on port $httpPort."
    }
    else {
        $currentStatus = Invoke-RestMethod -Uri $statusUri -TimeoutSec 2
        if ($currentStatus.state -ne "Idle" -or $currentStatus.inflight) {
            throw "The existing gateway is not Idle; refusing to interrupt production while applying MQTT authentication."
        }
        $oldGatewayProcess = Get-ListenerProcess -Port $httpPort
        if (-not $oldGatewayProcess -or $oldGatewayProcess.ProcessName -ne "python") {
            throw "The existing gateway cannot be safely identified for an idle restart."
        }
        $oldGatewayInfo = Get-CimInstance Win32_Process -Filter "ProcessId = $($oldGatewayProcess.Id)"
        if (-not $oldGatewayInfo -or
            ([string]$oldGatewayInfo.CommandLine).IndexOf("-m production_gateway", [StringComparison]::OrdinalIgnoreCase) -lt 0) {
            throw "The process on port $httpPort is not the expected production gateway; refusing to stop it."
        }
        Write-Output "Restarting the existing Idle gateway to apply the authenticated MQTT configuration..."
        Stop-Process -Id $oldGatewayProcess.Id
        $deadline = (Get-Date).AddSeconds(15)
        while ((Get-Date) -lt $deadline -and
            ((Get-ListenerProcess -Port $httpPort) -or (Get-ListenerProcess -Port $tcpPort))) {
            Start-Sleep -Milliseconds 300
        }
        if ((Get-ListenerProcess -Port $httpPort) -or (Get-ListenerProcess -Port $tcpPort)) {
            throw "The old gateway process did not release its ports after it was stopped."
        }
        $health = $null
    }
}

if (-not ($health -and $health.ok)) {
    foreach ($port in @($httpPort, $tcpPort)) {
        $listener = Get-ListenerProcess -Port $port
        if ($listener) {
            throw "Required gateway port $port is already occupied by '$($listener.ProcessName)', but the production gateway health check failed."
        }
    }

    Write-Output "Starting the production gateway..."
    $gatewayProcess = Start-Process -FilePath $pythonPath `
        -ArgumentList @("-m", "production_gateway", "--config", "..\config\gateway.json") `
        -WorkingDirectory $gatewayPath `
        -PassThru

    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline) {
        if ($gatewayProcess.HasExited) {
            throw "The production gateway exited during startup. Check config\gateway.json and gateway logs."
        }
        try {
            $health = Invoke-RestMethod -Uri $healthUri -TimeoutSec 2
            if ($health.ok) {
                break
            }
        }
        catch {
            Start-Sleep -Milliseconds 500
        }
    }
    if (-not ($health -and $health.ok)) {
        throw "The gateway did not become healthy at $healthUri within 30 seconds."
    }
    Write-Output "Production gateway started (PID $($gatewayProcess.Id))."
}

if ($mqttEnabled) {
    $bridgeReady = $false
    $deadline = (Get-Date).AddSeconds(15)
    while ((Get-Date) -lt $deadline) {
        if (Test-MqttOperatorStatus) {
            $bridgeReady = $true
            break
        }
        Start-Sleep -Seconds 1
    }
    if (-not $bridgeReady) {
        throw "The production gateway is healthy, but authenticated operator status is unavailable. Check runtime\mosquitto_operator.log and the gateway console."
    }
}

Start-Process "http://localhost:$httpPort/"
Write-Output "Opened the operator interface: http://localhost:$httpPort/"
Write-Output "Waiting up to 60 seconds for both stations to report connected..."

$deviceStatus = $null
$devicesConnected = $false
$deadline = (Get-Date).AddSeconds(60)
while ((Get-Date) -lt $deadline) {
    try {
        $deviceStatus = Invoke-RestMethod -Uri $statusUri -TimeoutSec 2
        if ($deviceStatus.devices.A.connected -and $deviceStatus.devices.B.connected) {
            $devicesConnected = $true
            break
        }
    }
    catch {
        Start-Sleep -Milliseconds 500
    }
    Start-Sleep -Seconds 1
}

if (-not $devicesConnected) {
    $aState = if ($deviceStatus) { [string]$deviceStatus.devices.A.connected } else { "unknown" }
    $bState = if ($deviceStatus) { [string]$deviceStatus.devices.B.connected } else { "unknown" }
    throw "Gateway is running, but both stations did not connect (A=$aState, B=$bState). Check board power, hotspot/Wi-Fi, gateway IP, and serial port."
}

Write-Output "Live demo is ready over $($transport.ToUpper()). Both ESP32 stations are connected; gateway state: $($deviceStatus.state)."
Write-Output "Start the demonstration batch from the operator interface when ready."
if ($gatewayProcess) {
    Write-Output "Gateway console PID: $($gatewayProcess.Id). Close that console with Ctrl+C when the demo is over."
}
if ($brokerProcess) {
    Write-Output "Mosquitto PID: $($brokerProcess.Id). Stop only this process with Stop-Process -Id $($brokerProcess.Id) after the demo."
}
