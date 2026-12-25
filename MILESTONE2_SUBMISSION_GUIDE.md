# Milestone 2 Submission Guide

This document is the complete operating procedure for the final submission. It
starts at a clean repository and ends with source, hardware evidence, benchmark
data, reports, and a commit.

Use this guide on Windows PowerShell. Replace every `<project>` and `<COMx>`
placeholder with values from the current PC.

## 1. Submission rules

Before starting:

- Work on the `benchmark` branch.
- Do not submit loopback, simulator, or synthetic benchmark data as hardware evidence.
- Never commit PSK keys, passwords, NVS CSV files, or NVS binary images.
- Never commit `gateway/.venv`, firmware build directories, temporary capture
  files, or local screenshots containing secrets.
- Keep failed benchmark runs and raw files. Every excluded run must be explained
  rather than deleted.
- Record the ESP-IDF version, board targets, Python version, broker version,
  COM ports, board IP addresses, gateway IP address, and final transport.

## 2. Repository locations

The repository root in this guide is:

```text
D:\Semester 7 (Fall 26-27)\net\Project\multi-protocol-production-network
```

Important locations:

| Path | Purpose |
|---|---|
| `gateway/` | Python gateway and benchmark software |
| `config/gateway.json` | Production gateway configuration |
| `config/benchmark.json` | Benchmark hardware addresses and matrix settings |
| `firmware/esp32_production/` | Production firmware for boards A and B |
| `firmware/esp32_bench/` | Single-board benchmark firmware |
| `firmware/tools/provision.py` | PSK, Mosquitto, and NVS helpers |
| `firmware/build/provision/` | Generated broker config and NVS images |
| `secrets/` | Generated PSK identities and keys |
| `runtime/` | Gateway events and submission evidence |
| `benchmark_results/` | Raw and processed benchmark evidence |

Open an ESP-IDF 6.1 PowerShell for firmware commands. Open a normal PowerShell
for Git and gateway commands if it is not convenient to activate ESP-IDF first.

## 3. Confirm Git state

Set the actual repository path:

```powershell
$Repo = "D:\Semester 7 (Fall 26-27)\net\Project\multi-protocol-production-network"
Set-Location $Repo

git switch benchmark
git status
git branch --show-current
```

The status should report a clean worktree before local setup begins. If the
repository is dirty because of pre-existing work, inspect it before overwriting
or committing anything:

```powershell
git status --short
git diff
git diff --cached
```

Do not use `git reset --hard` or `git clean` to remove work unless the owner of
those changes explicitly approves it.

## 4. Install and validate the gateway environment

Requirements:

- Python 3.12 is the tested gateway runtime.
- ESP-IDF v6.1 for firmware builds.
- Mosquitto 2.1.4 or a compatible broker for MQTT.
- paho-mqtt and pymodbus are installed from `gateway/requirements.txt`.

Create the virtual environment from the repository root:

```powershell
Set-Location $Repo
Set-Location gateway

py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python --version
python -m pip freeze
```

Record the Python and package versions in `benchmark_results/<run>/manifest.json`
or in a report appendix. The generated manifest may include system versions, but
save the package freeze output separately if package details are required.

Run the gateway tests:

```powershell
python -m unittest discover -s tests -t . -v
python -m compileall -q gateway
```

Every test must pass before firmware or hardware work. If a test fails, fix the
code or test input and rerun the complete suite. Do not mark a failed suite as
passing.

## 5. Install and verify ESP-IDF

Install ESP-IDF v6.1 and open an ESP-IDF PowerShell. The prompt or environment
should expose `idf.py` and set `IDF_PATH`.

Verify the environment:

```powershell
idf.py --version
$env:IDF_PATH
python --version
```

Expected checks:

- `idf.py --version` reports ESP-IDF v6.1.
- `IDF_PATH` is a valid ESP-IDF installation directory.
- `nvs_partition_gen.py` exists under
  `$env:IDF_PATH\components\nvs_flash\nvs_partition_generator\`.

ESP-IDF project directories contain `CMakeLists.txt` and `main/`. Do not run
`idf.py` from the repository root.

## 6. Provision PSK identities and broker configuration

Run all provisioning commands from the repository root in an ESP-IDF shell:

```powershell
Set-Location $Repo
```

Create one PSK identity for board B and one for board A:

```powershell
python firmware\tools\provision.py make-psk --identity B-01
python firmware\tools\provision.py make-psk --identity A-01
```

If a command reports that an identity already exists, do not rotate it while
firmware or a running broker is using the old key. Use `--rotate` only when all
boards and the broker will be reprovisioned together:

```powershell
python firmware\tools\provision.py make-psk --identity B-01 --rotate
python firmware\tools\provision.py make-psk --identity A-01 --rotate
```

Generate the broker configuration:

```powershell
python firmware\tools\provision.py mosquitto-conf --out firmware\build\provision\mosquitto.conf
```

The generated file contains absolute paths to the PSK file but no PSK keys.
Inspect only the identity list and listener settings:

```powershell
Get-Content secrets\mosquitto_psk.txt
Get-Content firmware\build\provision\mosquitto.conf
```

Never paste `secrets\mosquitto_psk.txt` into reports or screenshots.

The provisioning script creates:

- listener `1883` bound to `127.0.0.1` for the Python gateway;
- listener `8883` on `0.0.0.0` for ESP32 TLS-PSK MQTT traffic;
- no anonymous access on the TLS-PSK listener.

## 7. Create board NVS images

The PSK key, board role, and board B transport are placed in the NVS namespace
`station`. NVS values are plaintext unless NVS encryption is enabled. Keep the
CSV and BIN files outside Git.

### 7.1 Board A

Board A uses USB serial and does not need a transport value:

```powershell
Set-Location $Repo

python firmware\tools\provision.py nvs-csv `
  --role A `
  --identity A-01 `
  --out firmware\build\provision\nvs_A.csv

python firmware\tools\provision.py nvs-bin `
  --csv firmware\build\provision\nvs_A.csv `
  --out firmware\build\provision\nvs_A.bin
```

Verify that both files exist:

```powershell
Get-Item firmware\build\provision\nvs_A.csv
Get-Item firmware\build\provision\nvs_A.bin
```

Do not print or copy the CSV because it contains the PSK key.

### 7.2 Board B

Choose one initial transport:

```powershell
$Transport = "tcp"   # tcp, udp, mqtt, or modbus

python firmware\tools\provision.py nvs-csv `
  --role B `
  --transport $Transport `
  --identity B-01 `
  --out firmware\build\provision\nvs_B.csv

python firmware\tools\provision.py nvs-bin `
  --csv firmware\build\provision\nvs_B.csv `
  --out firmware\build\provision\nvs_B.bin
```

The unified production board B firmware selects `tcp`, `udp`, `mqtt`, or
`modbus` from NVS. For a live production change, use the HMI selector while
the system is Idle; board B persists the new value and reboots, then the
gateway changes its B link and saves `network.b_transport`. No application
rebuild or manual NVS flash is required.

For offline provisioning, repeat the commands with the desired transport. The
PowerShell helper `firmware\tools\Set-BTransport.ps1` can generate the NVS
image and update the gateway config; flash only NVS if using its `-FlashNvs`
option, after verifying the partition offset.

```powershell
python firmware\tools\provision.py nvs-csv --role B --transport mqtt --identity B-01 --out firmware\build\provision\nvs_B_mqtt.csv
python firmware\tools\provision.py nvs-bin --csv firmware\build\provision\nvs_B_mqtt.csv --out firmware\build\provision\nvs_B_mqtt.bin

python firmware\tools\provision.py nvs-csv --role B --transport udp --identity B-01 --out firmware\build\provision\nvs_B_udp.csv
python firmware\tools\provision.py nvs-bin --csv firmware\build\provision\nvs_B_udp.csv --out firmware\build\provision\nvs_B_udp.bin

python firmware\tools\provision.py nvs-csv --role B --transport modbus --identity B-01 --out firmware\build\provision\nvs_B_modbus.csv
python firmware\tools\provision.py nvs-bin --csv firmware\build\provision\nvs_B_modbus.csv --out firmware\build\provision\nvs_B_modbus.bin
```

Set the matching production gateway transport in `config/gateway.json`:

```json
"network": {
  "b_transport": "tcp",
  "mqtt_host": "127.0.0.1",
  "mqtt_port": 1883,
  "mqtt_command_topic": "mct431/production/b/cmd",
  "mqtt_status_topic": "mct431/production/b/rsp",
  "modbus_host": "192.168.137.1",
  "modbus_port": 5502,
  "modbus_unit_id": 1
}
```

Replace `192.168.137.1` with the actual gateway address for the Modbus gateway
implementation only if board B requires it. MQTT board B traffic uses the TLS
listener on port `8883`; the Python gateway MQTT client uses loopback port
`1883`.

## 8. Build the firmware

### 8.1 Production board firmware

```powershell
Set-Location $Repo
Set-Location firmware\esp32_production

idf.py set-target esp32
idf.py reconfigure
idf.py build
idf.py size
```

Record the build output. A successful build creates:

- `build\esp32_production.bin`;
- `build\bootloader\bootloader.bin`;
- `build\partition_table\partition-table.bin`;
- `build\ota_data_initial.bin` only if the selected partition layout uses OTA;
- `build\partitions.csv` or partition-table metadata.

### 8.2 Benchmark firmware

```powershell
Set-Location $Repo
Set-Location firmware\esp32_bench

idf.py set-target esp32
idf.py reconfigure
idf.py build
idf.py size
```

Do not proceed if either build reports compiler or linker errors. Fix the
source-level mismatch and rerun a clean build. Commit the fix separately from
generated build output.

## 9. Configure board networks

The Wi-Fi SSID and password are compiled by `idf.py menuconfig`. They are not
stored in NVS.

Open `menuconfig` for board B:

```powershell
Set-Location $Repo
Set-Location firmware\esp32_production
idf.py menuconfig
```

Set:

```text
Inspection Station
  Wi-Fi SSID (hotspot or router)
  Wi-Fi password
  Gateway IPv4 address
  Gateway TCP port
```

For ESP32 B, set the gateway address to the Windows PC address on the private
network, for example `192.168.137.1`, and port `5000`. Then save and exit.
Rebuild after changing `menuconfig` values.

For ESP32 A, it does not require Wi-Fi for serial production traffic. It still
uses the board-A NVS identity.

For the benchmark board:

```powershell
Set-Location $Repo
Set-Location firmware\esp32_bench
idf.py menuconfig
```

Set the benchmark SSID/password and the `5101`, `5102`, `5502`, and MQTT URI
values. Save and rebuild.

## 10. Determine COM ports and partition offsets

Connect ESP32 A to the gateway PC by USB. Open Device Manager and find the USB
Serial Device COM port. Test the port in `config/gateway.json`:

```json
"serial": {
  "mode": "pyserial",
  "port": "COM4",
  "baud": 115200
}
```

Replace `COM4` with the actual port.

To see the partition table:

```powershell
Set-Location $Repo
Set-Location firmware\esp32_production
idf.py partition-table
```

The default single-app ESP32 layout normally has the NVS partition at `0x9000`.
Confirm the address from the printed table. Do not assume `0x9000` if the
partition layout differs.

## 11. Flash the production boards

### 11.1 Board A

Board A receives the application firmware and board-A NVS:

```powershell
Set-Location $Repo
Set-Location firmware\esp32_production

idf.py -p COM4 -b 460800 flash
```

Replace `COM4` with the board-A COM port. Then flash NVS at the confirmed NVS
offset:

```powershell
esptool.py -p COM4 -b 460800 write_flash 0x9000 `
  "$Repo\firmware\build\provision\nvs_A.bin"
```

Power-cycle board A after flashing.

Do not open `idf.py monitor` on board A. Its USB UART carries the production
ATR protocol, and a monitor can interfere with gateway serial traffic.

### 11.2 Board B

Board B receives the application firmware and board-B NVS. Replace `<COMx>`
with its detected COM port:

```powershell
Set-Location $Repo
Set-Location firmware\esp32_production

idf.py -p <COMx> -b 460800 flash

esptool.py -p <COMx> -b 460800 write_flash 0x9000 `
  "$Repo\firmware\build\provision\nvs_B.bin"
```

Power-cycle board B and wait for a Wi-Fi connection.

For a manual/offline change, flash the matching NVS binary and reboot. The HMI
switch performs this NVS update on the board itself:

```powershell
esptool.py -p <COMx> -b 460800 write_flash 0x9000 `
  "$Repo\firmware\build\provision\nvs_B_mqtt.bin"

esptool.py -p <COMx> -b 460800 write_flash 0x9000 `
  "$Repo\firmware\build\provision\nvs_B_udp.bin"

esptool.py -p <COMx> -b 460800 write_flash 0x9000 `
  "$Repo\firmware\build\provision\nvs_B_modbus.bin"
```

Do not leave old transport configuration in `config/gateway.json` inconsistent
with the board's NVS transport.

### 11.3 Verify flash

A short reset and monitor session is appropriate for board B:

```powershell
idf.py -p <COMx> monitor
```

Exit with `Ctrl+]`. The board B log should show:

- Wi-Fi connected;
- the selected transport;
- a gateway or broker connection;
- no repeated flash or NVS read errors.

## 12. Configure Mosquitto and MQTT security

Start Mosquitto from the repository root:

```powershell
Set-Location $Repo
mosquitto -c firmware\build\provision\mosquitto.conf -v
```

Keep this process running for gateway and ESP32 MQTT traffic. Save its console
output as broker evidence.

If the operator MQTT interface is enabled, configure Mosquitto to allow only
the exact operator client identities to publish command topics under:

```text
mct431/op/cmd/#
```

Set `mqtt.enabled`, `mqtt.allowed_client_ids`, and broker values in
`config/gateway.json`:

```json
"mqtt": {
  "enabled": true,
  "host": "127.0.0.1",
  "port": 1883,
  "command_prefix": "mct431/op/cmd/",
  "status_topic": "mct431/op/status",
  "allowed_client_ids": [
    "operator-1"
  ]
}
```

Use exact client IDs. Do not enable anonymous operator command publishing.

Test three categories:

1. A valid JSON command from an allowed client executes once.
2. A command from an unauthorized client is rejected.
3. A malformed command or invalid parameter is rejected.

Capture:

- `runtime/security.jsonl`;
- matching entries in `runtime/comm.jsonl`;
- broker log;
- a Wireshark MQTT packet capture;
- a sanitized command payload.

The payload preview must contain no PSK key or password.

## 13. Configure and start the gateway

Check `config/gateway.json` for:

- `network.bind_ip` and `network.tcp_port`;
- `network.http_port`;
- `network.b_transport`;
- `serial.port` and `serial.baud`;
- queue capacity;
- ACK and completion timeout values.

Open the Windows Defender Firewall only for required local/private-network ports:

- TCP `5000` for ESP32 B;
- TCP `8000` for the HMI;
- TCP `1883` is loopback-only;
- TCP `8883` for ESP32 TLS-PSK MQTT.

Start Mosquitto first, then start the gateway:

```powershell
Set-Location $Repo
Set-Location gateway
.venv\Scripts\Activate.ps1

python -m production_gateway --config ..\config\gateway.json
```

Open:

```text
http://<gateway-ip>:8000/
```

For a Windows hosted hotspot, `<gateway-ip>` is commonly `192.168.137.1`.
Confirm the address in `ipconfig` rather than assuming it.

## 14. Run production batches

Keep the gateway running and capture the HMI, serial, broker, and network activity.

Run at least these cases:

| Case | Required result |
|---|---|
| Normal complete batch | Every part is delivered, accepted, inspected, and completed |
| Queue saturation | Cycle faster than inspection; queue and backpressure behavior are visible |
| Inspection faster | Cycle slower than inspection; no stale or duplicate completion |
| Pause and resume | Running state pauses without corrupting queued work |
| Stop while queued | Stop behavior is safe and queued work is accounted for |
| Disconnect/reconnect | Device session recovers without duplicated jobs |
| Runtime N/K change | The next batch uses the new values |
| Runtime cycle/inspection change | Timing changes take effect between batches |

For every accepted job, verify that the gateway and ESP32 B carry the same
job ID and part ID. ESP32 B is responsible for the PASS/FAIL verdict.

Keep these files:

- `runtime/events.jsonl`
- `runtime/comm.jsonl`
- `runtime/diag.jsonl`
- `runtime/serial_raw.jsonl`
- `runtime/batches/B*.json`
- `runtime/security.jsonl` if MQTT security was exercised

Do not replace or truncate evidence before copying it into the submission
folder.

## 15. Configure the benchmark hardware

Connect one board to the benchmark firmware and confirm it has a private-network
address. For the benchmark run, edit `config/benchmark.json`:

```json
"protocols": {
  "tcp": {
    "host": "192.168.137.100",
    "port": 5101
  },
  "udp": {
    "host": "192.168.137.100",
    "port": 5102
  },
  "mqtt_qos0": {
    "host": "192.168.137.1",
    "port": 1883
  },
  "mqtt_qos1": {
    "host": "192.168.137.1",
    "port": 1883
  },
  "modbus_tcp": {
    "host": "192.168.137.100",
    "port": 5502,
    "unit_id": 1
  }
}
```

Replace every placeholder IP with the actual board or gateway address. Do not
leave `127.0.0.1` for a hardware run.

Required endpoints:

| Protocol | Endpoint |
|---|---|
| TCP | Board B port `5101` |
| UDP | Board B port `5102` |
| MQTT QoS 0 | Mosquitto port `1883` or TLS port `8883` |
| MQTT QoS 1 | Mosquitto port `1883` or TLS port `8883` |
| Modbus TCP | Board B port `5502` |

Flash the benchmark image to board B:

```powershell
Set-Location $Repo
Set-Location firmware\esp32_bench

idf.py -p <COMx> -b 460800 flash

esptool.py -p <COMx> -b 460800 write_flash 0x9000 `
  "$Repo\firmware\build\provision\nvs_B.bin"
```

The benchmark board uses the benchmark NVS PSK identity and key. The
`esp32_bench` firmware ignores role and transport fields.

## 16. Run benchmark preflight

Activate the gateway virtual environment and run preflight:

```powershell
Set-Location $Repo
Set-Location gateway
.venv\Scripts\Activate.ps1

python -m benchmark.preflight --config ..\config\benchmark.json
```

Every required target must return `PASS`. Resolve each `FAIL` before running the
matrix:

- confirm the board IP;
- confirm Wi-Fi is connected;
- confirm Mosquitto is running;
- confirm benchmark ports match the firmware;
- confirm Windows firewall rules allow the traffic;
- confirm board B is running `esp32_bench`, not the production image.

Do not use `--loopback` for the real benchmark.

## 17. Run the complete benchmark matrix

Run from `gateway/`:

```powershell
Set-Location $Repo
Set-Location gateway
.venv\Scripts\Activate.ps1

python -m benchmark.run_benchmark `
  --config ..\config\benchmark.json `
  --out ..\benchmark_results\hardware_run
```

The required matrix is:

- `500` messages per run;
- payload sizes `16`, `64`, and `128` bytes;
- requested rates `10` and `50` messages/second;
- three repetitions;
- normal operation;
- omit fault;
- duplicate fault;
- corrupt-after-CRC fault;
- disconnect/reconnect where configured.

Keep the process uninterrupted and record the run start/end time.

Expected output:

```text
benchmark_results/hardware_run/
  manifest.json
  summary.csv
  run.log
  raw/*.csv
  plots/
```

Before processing, verify:

```powershell
Get-Content ..\benchmark_results\hardware_run\manifest.json
Import-Csv ..\benchmark_results\hardware_run\summary.csv |
  Select-Object protocol,payload_size,rate_hz,messages_per_run,repetitions
```

Confirm that the summary contains real hardware protocols and
`messages_per_run=500`. Record failed targets, packet losses, and reconnection
times in `run.log` and the technical report.

## 18. Generate benchmark plots

```powershell
Set-Location $Repo
Set-Location gateway
.venv\Scripts\Activate.ps1

python -m benchmark.plots ..\benchmark_results\hardware_run
```

Keep every PNG in `benchmark_results/hardware_run/plots/`. Every axis must use
named units.

The report must explain:

- RTT median and p95;
- RTT mean and standard deviation;
- jitter;
- goodput in bytes/second;
- delivery success percentage;
- missing, corrupt, duplicate, late, and out-of-order counts;
- recovery time in seconds.

RTT must be measured from one monotonic device clock. Do not subtract timestamps
from different devices.

## 19. Choose the production protocol

Update `05_Protocol_Choice_Analysis.md` using measured values.

Compare:

| Requirement | TCP | MQTT QoS 1 | Modbus TCP |
|---|---|---|---|
| Delivery acknowledgement | Link/application ACK | Broker QoS/response semantics | Modbus response |
| Completion | Application payload | Application-level status | Register completion state |
| Security | TLS-PSK can be extended | TLS-PSK available | No application-level encryption in this implementation |
| Fault recovery | Retry and reconnect | Broker/reconnect plus stale protection | Register and reconnect state machine |

Defend the final selection with:

- p95 RTT at `50 Hz`;
- success rate;
- jitter;
- goodput;
- recovery time;
- fault behavior;
- security;
- implementation effort;
- completion semantics.

If TCP is selected, explain why no benchmarked alternative is more suitable for
the assigned production task.

If MQTT QoS 1 is selected, explain application-level completion and stale-data
protection. Broker QoS is delivery support, not proof of inspection completion.

If Modbus TCP is selected, explain that a successful Modbus write confirms that
the device accepted the write. It does not prove that an application command
completed; use the response register state machine as the completion mechanism.

## 20. Capture and annotate evidence

Create `evidence/` at the repository root with descriptive names:

```text
evidence/
  tcp_batch_capture.pcapng
  tcp_batch_annotated.png
  mqtt_capture.pcapng
  mqtt_annotated.png
  modbus_capture.pcapng
  modbus_annotated.png
  serial_log.txt
  hmi_running.png
  batch_counts.png
  unauthorized_mqtt.png
  reconnect.png
```

Required captures:

- one annotated TCP batch transaction;
- one annotated MQTT packet sequence;
- one annotated Modbus transaction;
- serial log showing delivery/ACK/job identity;
- live HMI state;
- accepted and rejected batch counts;
- unauthorized or malformed MQTT rejection;
- disconnect and reconnect evidence.

Use packet comments or callouts rather than submitting an unmarked pcap.
Redact all PSK identities and keys, Wi-Fi passwords, broker passwords, operator
credentials, and private IP addresses only if the submission policy requires it.
Do not use redaction that removes job/part identifiers needed for verification.

## 21. Finalize reports

Update:

- `01_Requirements_and_Running.md`
- `02_Technical_Report.md`
- `03_Detailed_Design_Report.md`
- `04_Message_Specification.md`
- `05_Protocol_Choice_Analysis.md`
- `06_Contribution_Table.md`

Remove placeholder statements, “not built” statements, synthetic result claims,
and unsupported assumptions. `06_Contribution_Table.md` must contain student
names and task descriptions; do not use percentages.

Before submission, verify that every report is consistent with:

- final gateway configuration;
- final board NVS transport;
- final benchmark file names;
- real measured results;
- actual ESP-IDF version;
- actual board target;
- actual evidence files.

## 22. Run final validation

Gateway:

```powershell
Set-Location $Repo
Set-Location gateway
.venv\Scripts\Activate.ps1

python -m unittest discover -s tests -t . -v
python -m compileall -q gateway

Set-Location $Repo
python theme\build_theme.py
python -m compileall -q gateway
git diff --check
git status
```

Production firmware:

```powershell
Set-Location $Repo
Set-Location firmware\esp32_production
idf.py build
```

Benchmark firmware:

```powershell
Set-Location $Repo
Set-Location firmware\esp32_bench
idf.py build
```

Both builds must complete before final submission.

## 23. Prepare the demonstration

Demonstrate in this order:

1. Show the system architecture and private network.
2. Show board roles and the COM port for ESP32 A.
3. Start a batch with examiner-assigned `N`, `K`, cycle time, and inspection time.
4. Show queue saturation or queue progression.
5. Pause and resume.
6. Stop while work is queued.
7. Disconnect and reconnect ESP32 B or the gateway link.
8. Send valid, unauthorized, and malformed MQTT commands.
9. Show PASS/FAIL generated on ESP32 B.
10. Show final batch totals and completion state.
11. Explain benchmark methodology and plots.
12. Defend the selected production protocol.

Each student must explain only work represented in
`06_Contribution_Table.md`, as well as the overall system design.

## 24. Final commit and submission

Review status and secret-sensitive paths:

```powershell
Set-Location $Repo
git status --short
git diff --stat
git diff --check

git ls-files secrets firmware/build | Select-String -Pattern 'psk|nvs|build'
```

Do not commit:

- `secrets/mosquitto_psk.txt`;
- `firmware/build/provision/nvs_*.csv`;
- `firmware/build/provision/nvs_*.bin`;
- `gateway/.venv`;
- `firmware/**/build/`;
- loopback or synthetic benchmark evidence;
- temporary Wireshark autosaves;
- passwords or PSK keys.

Stage source, reports, real benchmark results, and evidence:

```powershell
git add -A
git diff --cached --stat
git diff --cached --check
git status
```

Inspect the cached diff for accidental secrets and build files:

```powershell
git diff --cached --name-only
git diff --cached --stat
```

Create the final commit:

```powershell
git diff --cached --check
git commit -m "Complete Milestone 2 submission"
git push -u origin benchmark
```

Record the final commit hash:

```powershell
git rev-parse HEAD
git --no-pager log -1 --oneline
```
