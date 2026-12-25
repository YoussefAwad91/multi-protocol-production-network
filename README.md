# Multi-Protocol Production and Inspection Network

A miniature industrial production line built around two ESP32 stations, a Python gateway, and a browser-based operator interface. The gateway coordinates production and inspection batches, tracks device and batch state, and records events and reports.

ESP32 B supports TCP, UDP, MQTT, and Modbus TCP production links. The operator
interface can switch B's protocol while the line is idle; B saves the choice
to NVS and reboots. ESP32 A remains connected to the gateway over USB serial.
Production transport code has not yet been verified on hardware for every
option; the recorded live production run used TCP.

## System architecture

The consolidated submission report, including benchmark methodology, analysis,
plots, protocol selection, requirements traceability, and known limits, is
[FINAL_SUBMISSION_REPORT.md](./FINAL_SUBMISSION_REPORT.md).

```mermaid
flowchart LR
    Operator["Operator browser<br/>HTTP + WebSocket"] <--> Gateway["Python gateway<br/>FastAPI + asyncio"]
    Gateway <-->|"USB serial<br/>SLIP + ATR + CRC-16"| A["ESP32 A<br/>Production station"]
    Gateway <-->|"Wi-Fi / TCP, UDP, MQTT or Modbus TCP"| B["ESP32 B<br/>Inspection station"]
    Gateway --> Storage["runtime/<br/>events, diagnostics,<br/>counters, batch reports"]
```

The gateway is the single owner of system state. ESP32 A produces parts and sends them to the gateway. The gateway queues parts and dispatches inspection jobs to ESP32 B. **ESP32 B computes each verdict**; the gateway validates the returned evidence and records the result.

## Implementation summary

- **Production and inspection:** Runtime batch settings include target quantity, production cycle, inspection time, and rule parameters `N` and `K`. The reference verdict rule is `(part number + K) mod N == 0` for rejection.
- **Communication:** ESP32 A uses SLIP-framed ATR records with CRC-16/CCITT-FALSE and link acknowledgements. ESP32 B carries production JSON over TCP, UDP, MQTT/TLS-PSK, or Modbus TCP.
- **Reliable operations:** Delivery, acceptance, and completion are separate stages. Retries are bounded; duplicate jobs are suppressed and completed outcomes can be replayed.
- **Coordination:** The gateway applies backpressure when its bounded queue is full, tracks heartbeats, and manages `Idle`, `Running`, `Paused`, and `Fault` states, including reconnect recovery.
- **Operator and records:** the web interface starts and controls batches, displays live device status, and switches ESP32 B's transport while idle. The separate MQTT operator channel uses broker username/password authentication, topic ACLs, command validation, and rejection logging. The gateway stores event logs, diagnostics, counters, and batch reports under `runtime/`.
- **Benchmark:** 381 real-hardware runs cover TCP, UDP, USB serial, MQTT QoS 0/1 and Modbus TCP. Results and analysis are in `benchmark_results/20261223T021500Z_submission_complete/` and `05_Protocol_Choice_Analysis.md`.
- **Testing:** The latest gateway suite run passed 116/117 tests; one existing assertion expects UDP port 5001 while the working-tree gateway config sets 5003. The separate provisioning suite passed 18 tests (one POSIX-only skip on Windows). Shared firmware protocol primitives also have host-side C++ tests.

## Hardware benchmark results

The canonical benchmark contains **381 completed real-hardware runs** recorded
on 2026-12-23 using ESP32 A on COM4 and ESP32 B on COM9. It covers TCP, UDP,
USB serial, MQTT QoS 0, MQTT QoS 1, and Modbus TCP. Each run used 500 messages;
payloads were 16, 64, and 128 bytes; requested rates were 10 Hz and 50 Hz; and
each matrix cell was repeated three times. The benchmark also includes omit,
duplicate, and corrupt fault injections plus the configured disconnect tests.

The complete dataset, manifest, run log, 381 raw CSV files, and generated
graphs are in
[`benchmark_results/20261223T021500Z_submission_complete/`](./benchmark_results/20261223T021500Z_submission_complete/).
Archive-wide deduplicated analysis and additional plots are in
[`benchmark_results/archive_analysis/`](./benchmark_results/archive_analysis/).
The protocol selection and interpretation are documented in
[`05_Protocol_Choice_Analysis.md`](./05_Protocol_Choice_Analysis.md).

### Test matrix

| Protocol | Summary rows | Payload lengths | Requested rates | Repetitions | Fault coverage | Disconnect test |
|---|---:|---:|---:|---:|---|---|
| TCP | 73 | 16, 64, 128 bytes | 10, 50 Hz | 3 | Omit, duplicate, corrupt | Adapter disconnect at message 250 |
| UDP | 72 | 16, 64, 128 bytes | 10, 50 Hz | 3 | Omit, duplicate, corrupt | Not configured |
| USB serial | 18 | 16, 64, 128 bytes | 10, 50 Hz | 3 | Baseline matrix | Not configured |
| MQTT QoS 0 | 72 | 16, 64, 128 bytes | 10, 50 Hz | 3 | Omit, duplicate, corrupt | Not configured |
| MQTT QoS 1 | 73 | 16, 64, 128 bytes | 10, 50 Hz | 3 | Omit, duplicate, corrupt | Adapter disconnect at message 250 |
| Modbus TCP | 73 | 16, 64, 128 bytes | 10, 50 Hz | 3 | Omit, duplicate, corrupt | Adapter disconnect at message 250 |

Every matrix cell used 500 messages and injected a configured fault every 20
messages. The three network fault types were omit, duplicate, and corrupt.
The 381 summary rows include the completed matrix and disconnect cases retained
in the canonical dataset.

<p align="center">
  <img src="./benchmark_results/archive_analysis/plots/confusion_style_outcome_matrix.png" alt="Protocol outcome matrix by injected benchmark condition" width="92%">
</p>

The outcome matrix shows mean successful-message percentage for each protocol
and injected condition. USB serial was not fault-injected, while the network
protocol fault cases include omit, duplicate, and corrupt conditions.

The clean 50 Hz, no-fault, 9-run median values below summarize the canonical
submissions. All TCP, UDP, MQTT, and Modbus production-link variants achieved
100% success in this clean comparison.

| Protocol | Median RTT | Median p95 RTT | Median goodput | Success |
|---|---:|---:|---:|---:|
| TCP | 3.653 ms | 7.502 ms | 3067.191 B/s | 100% |
| UDP | 5.897 ms | 34.594 ms | 3131.728 B/s | 100% |
| MQTT QoS 0 | 12.104 ms | 37.580 ms | 2853.576 B/s | 100% |
| MQTT QoS 1 | 18.190 ms | 30.089 ms | 2627.258 B/s | 100% |
| Modbus TCP | 28.538 ms | 66.119 ms | 1817.710 B/s | 100% |
| USB serial | 29.716 ms | 30.612 ms | 2103.602 B/s | 100% |

<p align="center">
  <img src="./benchmark_results/20261223T021500Z_submission_complete/plots/rtt_median_ms_r50.png" alt="Median RTT at 50 Hz" width="49%">
  <img src="./benchmark_results/20261223T021500Z_submission_complete/plots/goodput_Bps_r50.png" alt="Goodput at 50 Hz" width="49%">
</p>

<p align="center">
  <img src="./benchmark_results/20261223T021500Z_submission_complete/plots/rtt_p95_ms_r50.png" alt="p95 RTT at 50 Hz" width="49%">
  <img src="./benchmark_results/20261223T021500Z_submission_complete/plots/success_by_fault.png" alt="Success rate by fault type" width="49%">
</p>

The benchmark files and plots are evidence for transport comparison; they are
separate from live production-batch evidence. The canonical matrix was run by
the benchmark firmware, while TCP is the only production link with the recorded
live-batch evidence. The manifest records the ESP-IDF, Python, board ports,
broker/library versions, hardware addresses, and production firmware restore.

## Batch communication sequence

```mermaid
sequenceDiagram
    actor Operator
    participant Gateway
    participant A as ESP32 A
    participant B as ESP32 B
    Operator->>Gateway: Start batch (target, cycle, inspection, N, K)
    Gateway->>B: Apply inspection configuration
    Gateway->>A: Start production
    A->>Gateway: Produced part
    Gateway->>B: Inspect job
    B-->>Gateway: Delivery receipt (rcpt)
    B-->>Gateway: Acceptance (ack)
    Note over B: Inspect part and compute verdict
    B-->>Gateway: Completion and evidence (res)
    Gateway->>Gateway: Validate evidence and update batch
    Gateway-->>Operator: Live status and batch progress
```

## System states

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Running: Start with both devices connected
    Running --> Paused: Operator pause or device disconnect
    Paused --> Running: Resume or successful reconnect and resync
    Running --> Fault: Communication failure, timeout, or invalid result
    Fault --> Running: Resume after resync
    Running --> Idle: Batch complete or stop
    Paused --> Idle: Stop
    Fault --> Idle: Stop
```

## Repository layout

| Path | Contents |
|---|---|
| `firmware/esp32_production/` | Unified production firmware for ESP32 A and B |
| `firmware/esp32_bench/` | ESP32 B benchmark endpoints for TCP, UDP, MQTT, Modbus and USB serial |
| `legacy/esp32_a_production/` | ESP-IDF firmware for the UART production station |
| `legacy/esp32_b_inspection/` | ESP-IDF firmware for the Wi-Fi/TCP inspection station |
| `firmware/components/common/` | Shared firmware protocol primitives and host test |
| `gateway/production_gateway/` | Python gateway, protocols, links, orchestration, storage, and web API |
| `gateway/benchmark/` | Hardware benchmark runner, adapters, statistics and plots |
| `gateway/tests/` | Unit, protocol, and end-to-end tests |
| `web/` | Operator web application |
| `config/gateway.json` | Gateway network, serial, reliability, timing, queue, and storage settings |
| `benchmark_results/20261223T021500Z_submission_complete/` | Canonical 381-run hardware dataset and plots |


## Requirements

For a real-device run:

- Windows PC with **Python 3.12** (the tested gateway runtime)
- **ESP-IDF v6.1** and two ESP32-WROOM-32 boards
- USB connection from ESP32 A to the gateway PC
- ESP32 B and the gateway PC on the same Wi-Fi network (a local hotspot or router is sufficient)
- A modern browser

## Run with physical ESP32 boards

### 1. Set up the Python gateway

From the repository root, open PowerShell:

```powershell
cd gateway
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

If PowerShell blocks activation, allow it for the current terminal and activate again:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

Alternatively, skip activation and use `.\.venv\Scripts\python.exe` in place of `python` in the commands below.

### 2. Configure the gateway and network

In `config/gateway.json`, set `serial.mode` to `pyserial` and change `serial.port` to ESP32 A's COM port (find it in Windows Device Manager). The default is `COM4`.

Connect the gateway PC, ESP32 B, and (if separate) the operator device to the same local network. Run `ipconfig` on the gateway PC and note its Wi-Fi/hotspot IPv4 address. Allow inbound TCP ports **5000** (ESP32 B), **8000** (web interface), and **8883** (MQTT TLS-PSK broker), plus UDP **5001** (ESP32 B), through Windows Firewall on the private network. Modbus TCP port **5502** is served by ESP32 B and must be reachable at that board's address.

### 3. Build and flash ESP32 A

From the repository root, use an ESP-IDF PowerShell terminal. Both boards use
the unified production project; provision the station role and transport in
NVS as described in `SETUP_AND_BENCHMARK.md` section 8.

```powershell
cd firmware\esp32_production
idf.py set-target esp32
idf.py build
idf.py -p COM4 flash
```

Do not run `idf.py monitor` on ESP32 A: its USB serial port carries the gateway protocol.

### 4. Configure, build, and flash ESP32 B

From the repository root, in an ESP-IDF terminal:

```powershell
cd firmware\esp32_production
idf.py set-target esp32
idf.py menuconfig
```

Set the Wi-Fi SSID/password and the gateway PC's IPv4 address in menuconfig.
Provision NVS for role `B` and the selected transport. Use TCP port `5000`
unless you changed `network.tcp_port` in the gateway configuration. UDP uses
port `5001`, and Modbus TCP uses `5502` by default. To switch a running line,
select the protocol in the HMI while idle; ESP32 B persists the selection and
reboots, and the gateway updates its configuration. The Modbus option also
requires ESP32 B's Wi-Fi address in `network.modbus_host`. Then build and flash:

```powershell
idf.py build
idf.py -p COM9 flash monitor
```

The monitor should report that it connected to the gateway for TCP; MQTT and
UDP report their connection status, while Modbus is a gateway-client link.
For an already provisioned board, use
`idf.py -p COM9 app-flash` to update only the application and preserve NVS.

### 5. Start the gateway and open the interface

Update and prepare the most recent repository version before the demo:

```powershell
Set-Location "<project>\multi-protocol-production-network"
git fetch origin
git switch master
git pull --ff-only origin master

cd gateway
py -3.12 -m pip install -r requirements.txt
cd ..
```

Use the latest production firmware before starting the live demo. Build it once
in an ESP-IDF v6.1 terminal and update only the application partitions so the
board roles and transport values in NVS are preserved:

```powershell
cd firmware\esp32_production
idf.py set-target esp32
idf.py build
idf.py -p COM4 app-flash
idf.py -p COM9 app-flash
```

If the PSK identities or NVS transport changed, re-provision and flash the NVS
partition before the app-flash; do not use the demo launcher for flashing or
NVS changes.

In a regular PowerShell terminal, the gateway can be started directly:

```powershell
cd gateway
.\.venv\Scripts\Activate.ps1
python -m production_gateway --config ..\config\gateway.json
```

Wait for Uvicorn to report that it is serving on port `8000`, then open [http://localhost:8000](http://localhost:8000). Connect both stations, enter the batch parameters in the interface, and press **Start**.

For a live demonstration, enable the Windows hotspot, power both boards, and
double-click `Start-LiveDemo.cmd` in the repository root. It launches
`Start-LiveDemo.ps1` with the required execution-policy bypass, keeps the
console open, starts the local authenticated broker and gateway as needed,
opens the operator page, and waits for both stations to connect. It does not
pull repository changes or flash boards. Prepare the latest source and
firmware with the commands above first. The launcher uses the checked-out
Python gateway and web files, then starts or refreshes the gateway; enter the
demonstration parameters in the HMI and press **Start** when ready.

> **Start-up note:** Keep the gateway terminal running. If the browser cannot connect, check that the gateway started without errors and that port `8000` is available. If ESP32 B is disconnected, verify its Wi-Fi and gateway IP settings and the firewall rule for port `5000`.

## Tests

From the `gateway` directory, with the virtual environment active:

```powershell
python -m unittest discover -s tests -t . -v
```

The end-to-end tests use simulated devices and real local sockets. To run only those tests:

```powershell
python -m unittest tests.test_e2e -v
```

The shared C++ protocol component can also be tested without ESP32 hardware:

```powershell
cd ..\firmware\components\mct_common\test
g++ -std=c++17 -Wall -Wextra -I..\include host_test.cpp -o host_test.exe
.\host_test.exe
```
