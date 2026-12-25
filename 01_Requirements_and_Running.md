# Production Network: Requirements and Running Guide

Project: Multi-Protocol Production and Inspection Network (Ain Shams University, Faculty of Engineering).
Scope of this document: what must be installed, how to configure, how to start each component, how to test, and how to demonstrate.
Design rationale is in `02_Technical_Report.md`. Every individual decision is explained in `03_Detailed_Design_Report.md`.

---

## 1. Requirements

### 1.1 Hardware
| Item | Quantity | Notes |
|---|---|---|
| ESP32-WROOM-32 development board | 2 | One production station (A), one inspection station (B). Must have a USB-UART bridge (CP2102 or CH340). |
| Windows PC | 1 (or 2) | Gateway. Runs the Python application. |
| Operator PC or tablet | 1 | Browser only. May be the same PC as the gateway (Configuration A). |
| Wi-Fi network | 1 | A mobile hotspot from the gateway PC, or a small router. No internet access is required. All devices must join the same network. |
| USB cables | 2 | ESP32 A to gateway. ESP32 B needs power only. |

### 1.2 Software
| Software | Version | Purpose |
|---|---|---|
| Python | 3.11 or newer | Gateway |
| Python packages | `fastapi`, `uvicorn`, `pyserial` | Installed from `gateway/requirements.txt` |
| ESP-IDF | v6.1 | Build and flash the ESP32 projects (production, benchmark and the legacy projects) |
| Visual Studio Code with the ESP-IDF extension | current | Recommended IDE |
| Wireshark | 4.x | Packet captures (Milestone 1 evidence) |
| Git | any | Version control |
| Modern browser | Chrome, Edge or Firefox | Operator interface |

### 1.3 Functional requirements covered
The implementation covers Milestone 1 production and inspection batches, the Idle, Running, Paused and Fault states, backpressure, runtime batch parameters, duplicate suppression, bounded retries, heartbeat and stale-data handling, and reports. Milestone 2 adds selectable TCP, MQTT and Modbus production links on ESP32 B, the MQTT operator bridge, and a real-hardware benchmark across TCP, UDP, USB serial, MQTT QoS 0/1 and Modbus TCP. The complete benchmark evidence is in `benchmark_results/20261223T021500Z_submission_complete/`; analysis is in `05_Protocol_Choice_Analysis.md`.

---

## 2. Network setup (all devices on one network)

The assumption for this release is that every device can reach every other device on one local network.

**Option 1: mobile hotspot on the gateway PC (default in the code).**
1. On the gateway PC, turn on Mobile Hotspot (Settings, Network and Internet, Mobile hotspot). Note the SSID and password.
2. Windows assigns the hotspot network `192.168.137.1` to the PC. This is the default gateway address in `firmware/esp32_production/main/Kconfig.projbuild`.
3. Connect the operator PC and ESP32 B to the hotspot.

**Option 2: small Wi-Fi router.**
1. Connect the gateway PC, the operator PC and the ESP32 B to the router by Wi-Fi or Ethernet.
2. Find the gateway PC address with `ipconfig` and set `GATEWAY_HOST` in ESP32 B's menuconfig to that address.

Check the gateway address before flashing:
```
ipconfig
```
The `IPv4 Address` of the active Wi-Fi or hotspot adapter is the gateway address.

Firewall: allow inbound TCP on port **5000** (ESP32 B connects here) and port **8000** (operator browser) for Python on the private network. Windows Defender Firewall asks on first run; choose "Private networks".

---

## 3. Installation

### 3.1 Gateway (Windows)
```powershell
cd multi-protocol-production-network\gateway
py -3.11 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```
`requirements.txt` lists `fastapi`, `uvicorn` and `pyserial`. The core logic uses only the standard library, so the unit tests need no installation.

### 3.2 ESP-IDF (both ESP32 boards)
1. Install ESP-IDF v6.1 using the Espressif installer, or the ESP-IDF extension in VS Code.
2. Open an ESP-IDF terminal (`ESP-IDF 6.1 PowerShell`).

---

## 4. Configuration

### 4.1 Gateway: `config/gateway.json`
This is the only gateway configuration file. It holds infrastructure settings only. Loading is strict: unknown keys, missing keys, wrong types and out-of-range values stop the program with a message that names the key.

| Key | Default | Meaning |
|---|---|---|
| `network.bind_ip` | `0.0.0.0` | Address the TCP server listens on (all interfaces) |
| `network.tcp_port` | `5000` | Port for ESP32 B |
| `network.http_port` | `8000` | Port for the operator web page |
| `serial.mode` | `pyserial` | `pyserial` for the real board, `tcp-sim` for the simulator |
| `serial.port` | `COM5` | COM port of ESP32 A. **Change this** to the port shown in Device Manager. |
| `serial.baud` | `115200` | UART speed |
| `serial.link_ack_timeout_ms` | `200` | Link-level acknowledgement timeout |
| `serial.link_max_retries` | `3` | Link-level retransmissions |
| `reliability.ack_timeout_ms` | `500` | Application delivery/acceptance timeout |
| `reliability.max_retries` | `3` | Application retransmissions before failure |
| `reliability.cmd_completion_ms` | `2000` | Completion timeout for configuration and mode commands |
| `reliability.completion_margin_ms` | `2000` | Added to the inspection time to form the job completion deadline |
| `reliability.requeue_backoff_ms` | `250` | Wait before re-dispatching after a BUSY refusal |
| `timing.hb_timeout_ms` | `3000` | No heartbeat for this long means the device is disconnected |
| `timing.stale_age_ms` | `2500` | Heartbeat age after which the HMI shows the device as stale |
| `queue.capacity` | `5` | Maximum number of unresolved parts (waiting or under inspection) |
| `storage.dir` | `runtime` | Folder for logs, counters and batch reports (relative to the project root) |

**Examiner parameters are not in this file.** Target quantity, production cycle time, inspection time, N and K are entered in the operator page for every batch. The gateway rejects them if they appear in the configuration file.

### 4.2 ESP32 A: UART
No Wi-Fi settings. The UART runs at 115200 baud on the USB-UART bridge. Serial logging is disabled in the firmware because log text on the same UART would corrupt the protocol.

### 4.3 ESP32 B: Wi-Fi and gateway address
Open menuconfig in the ESP-IDF terminal:
```
cd firmware\esp32_production
idf.py menuconfig
```
Under **Inspection Station** set:
- `Wi-Fi SSID (hotspot or router)`
- `Wi-Fi password`
- `Gateway IPv4 address` (see section 2)
- `Gateway TCP port` (default 5000, must match `network.tcp_port`)

---

## 5. Building and flashing

### 5.1 Shared component test (no hardware needed)
```
cd firmware\components\common\test
g++ -std=c++17 -Wall -Wextra -I../include host_test.cpp -o host_test.exe
host_test.exe
```
Expected output: `ALL HOST TESTS PASSED`.

### 5.2 ESP32 A: production station (production project, role set in NVS)
```
cd firmware\esp32_production
idf.py set-target esp32
idf.py build
idf.py -p COM6 flash
```
The role (A or B) is read from NVS. Provision it with `firmware\tools\provision.py` (see SETUP_AND_BENCHMARK.md section 8). Replace `COM6` with the board's port. Do **not** run `idf.py monitor` on the ESP32 A board, because it would open the protocol UART and corrupt the link. Use the gateway logs instead.

The previous single-purpose projects are kept under `legacy/` for reference.

### 5.3 ESP32 B: inspection station (same production project, role B, transport tcp)
```
cd firmware\esp32_production
idf.py set-target esp32
idf.py menuconfig
idf.py build
idf.py -p COM9 flash monitor
```
The tested hardware mapping is ESP32 A on COM4 and ESP32 B on COM9. Wi-Fi
credentials are local menuconfig settings and must not be committed. The
current build uses the gateway hotspot at `192.168.137.1`; MQTT and Modbus
production transports are available through NVS selection.
The monitor shows `connected to gateway` when the TCP link is up.

When restoring a board that already has the correct role, transport and PSK
values in NVS, use `idf.py -p COM9 app-flash` to replace only the application.
Use a full flash and provision the NVS partition only when intentionally
initializing or changing board configuration.

---

## 6. Running the system

### 6.1 Start order
1. Start the hotspot or router. Confirm both boards and the operator PC can join it.
2. Connect ESP32 A to the gateway PC by USB. Check its COM port in Device Manager and set `serial.port` in `config/gateway.json`.
3. Power ESP32 B.
4. Start the gateway:
```powershell
cd multi-protocol-production-network\gateway
.venv\Scripts\activate
python -m production_gateway --config ..\config\gateway.json
```
The log shows `Uvicorn running on http://0.0.0.0:8000`.
5. Open `http://<gateway-ip>:8000/` in the operator browser. The top-right indicator shows `live`. The Devices panel shows A and B as `connected` within a few seconds.

If the operator PC is a different machine, enter `<gateway-ip>:8000` in the **Gateway** box at the top of the page and press **Connect**.

### 6.2 Running a batch (examiner parameters)
1. Enter Target parts, Production cycle (ms), Inspection time (ms), N and K. Values are validated: N is at least 1, and K is at least 0 and less than N.
2. Press **Start**. The state becomes `Running`.
3. Parts move from the production station into the queue, to the inspection station, and into the Accepted or Rejected lane when the verdict arrives.
4. When every part has a verdict, the state returns to `Idle`. The batch report is saved to `runtime/batches/B??????.json`.

If the inspection queue fills, production holds the current part and retries it. As soon as an inspection verdict frees a queue slot, backpressure clears and production continues automatically; the batch does not require an operator Resume.

### 6.3 Operator controls
| Control | When allowed | Effect |
|---|---|---|
| Start | Idle, both boards connected | Begins a batch |
| Pause | Running | Stops production. The inspection in progress finishes. Queued parts wait. |
| Resume | Paused or Fault, both boards connected | Re-synchronises both boards, then continues |
| Stop | Any active state | Cancels queued parts. Lets the inspection in progress finish. Closes the batch. |

---

## 7. Testing

### 7.1 Unit and integration tests (no hardware)
```powershell
cd multi-protocol-production-network\gateway
python -m unittest discover -s tests -t . -v
```
These tests use the standard library only. The end-to-end tests run the real gateway with simulated devices over real sockets. They take a few minutes in total. Run them as `python -m unittest tests.test_e2e` if you want only the end-to-end tests.

### 7.2 Running without hardware (simulators)
Terminal 1 (gateway, simulated A):
```
# edit config/gateway.json: "serial": { "mode": "tcp-sim", "sim_port": 6001 }
python -m tools.simulators a --port 6001
```
Terminal 2 (gateway, from `gateway\`):
```
python -m production_gateway --config ..\config\gateway.json
```
Terminal 3 (simulated B):
```
python -m tools.simulators b --host 127.0.0.1 --port 5000 --inspect-scale 1.0
```
Revert `serial.mode` to `pyserial` when the real ESP32 A is connected.

### 7.3 Acceptance tests from the assignment
| Test | How to run | Evidence |
|---|---|---|
| 1 Complete batch | Start a batch with target 10 | Batch report: `reconciled: true` |
| 2 Runtime parameters | Change cycle, inspection time, N, K between batches | `config.applied` events in `runtime/events.jsonl` |
| 3 Queue saturation | Cycle 50 ms, inspection 1000 ms, capacity 5 | Backpressure clears when inspection frees a slot; batch completes without fault |
| 4 Inspection faster | Cycle 1000 ms, inspection 100 ms | Queue length stays 0 or 1 |
| 5 Pause and resume | Pause during a batch, wait 10 s, resume | No new `job.sent` while paused |
| 6 Stop | Stop with parts queued | Report shows `cancelled` > 0 and `reconciled: true` |
| 7 Duplicate suppression | `tests.test_e2e.DeviceDedupeTests` | Execution list contains each job once |
| 8 Retry | `tests.test_e2e.E2ETests.test_silent_device_is_retried_without_double_execution` | `retries` metric > 0, executions equal target |
| 9 Disconnect | Unplug ESP32 B during a batch | Paused (disconnect), then automatic resume |
| 10 Inspection timeout | Test `test_inspection_timeout_enters_fault_then_stop_closes_batch` | Fault `INSPECTION_TIMEOUT` |
| 11 Framing and integrity | `firmware\components\common\test\host_test.cpp`; `tests.test_protocol` | Invalid frames rejected |
| 12 Interface synchronisation | Compare the event log with the physical boards during a batch | Each animation follows an event |
| 13 Separate PCs | Run gateway and operator page on two PCs on the same hotspot | Commands and live updates work with internet disabled |

### 7.4 Evidence to capture (for the submission)
- Wireshark: capture on the Wi-Fi adapter, filter `tcp.port == 5000`. Save as `evidence/tcp_batch.pcapng`. Annotate one job exchange: length prefix, `job`, `rcpt`, `ack`, `res`.
- Serial log: the gateway writes every raw serial frame (hex) to `runtime/serial_raw.jsonl`. Keep the file and annotate one ATR frame with its fields and CRC.
- Application logs: `runtime/events.jsonl`, `runtime/comm.jsonl`, `runtime/diag.jsonl`.

---

## 8. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `CONFIGURATION ERROR: ...` at start | Invalid or unknown config key | Read the key named in the message |
| Device A stays `DISCONNECTED` | Wrong COM port, or A's UART not running | Check `serial.port`; press reset on A; check `runtime/diag.jsonl` for `link_ack_timeout` |
| Device B stays `DISCONNECTED` | Wrong gateway IP or port, Wi-Fi not joined, or firewall | Check menuconfig values, `ipconfig`, and allow TCP port 5000 |
| Start button says `DEVICE_NOT_CONNECTED` | One board is offline | Connect both boards first |
| Fault `INSPECTION_TIMEOUT` | Inspection took longer than inspection time plus margin | Check the inspection time and B's power; use Resume or Stop |
| Fault `COMM_FAILURE` | Delivery failed after retries | Check the link; use Resume |
| Browser shows `offline` | Gateway not running, or wrong address | Start the gateway; check the address in the Gateway box |

---

## 9. Deliverables checklist (Milestone 2)
- [x] Source: `firmware/`, `gateway/`, `web/`, `config/` (ESP-IDF v6.1 build succeeds)
- [x] Report files are present and updated; contributor names and evidence remain outstanding as noted below
- [x] Architecture, state and sequence diagrams (`02_Technical_Report.md`)
- [x] Message specification: implemented MQTT topics and Modbus register map (`04_Message_Specification.md`)
- [x] Complete real-hardware benchmark matrix: 381 runs across six protocols, including fault and configured disconnect tests (`benchmark_results/20261223T021500Z_submission_complete/`)
- [x] Nine comparison plots with units (`benchmark_results/20261223T021500Z_submission_complete/plots/`)
- [x] Protocol choice justified from the complete measured dataset (`05_Protocol_Choice_Analysis.md`)
- [ ] Annotated Wireshark captures and serial logs for Milestone 2
- [ ] Contribution table with names and tasks (`06_Contribution_Table.md`)
- [ ] Live demonstration and individual oral explanation

The production image was rebuilt with ESP-IDF v6.1 and application-only flashed
to ESP-B on COM9. The write was hash-verified, NVS was preserved, and the
production gateway subsequently reported both boards connected and heartbeating
in Idle state. A new production batch was not started during this final
connectivity check.
