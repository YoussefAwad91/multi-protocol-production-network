# Onboarding: Production and Inspection Network (Milestone 2)

Read this first. It tells you what the project is, what is finished, what is not, and where things live.

## 1. What the system does

Two ESP32 stations and a Python gateway run a small production line. Both boards run one firmware image; NVS role and transport select the behaviour:

- **ESP32 A (production):** produces parts. Wired to the gateway over USB serial only, by design.
- **ESP32 B (inspection):** inspects parts over Wi-Fi. Production transport values are `tcp`, `udp`, `mqtt`, and `modbus`; the HMI can switch while idle, after which B saves NVS and reboots. The separate benchmark firmware (`firmware/esp32_bench`) serves echo endpoints and is not production firmware.
- **Gateway PC:** coordinates batches, stores events and reports, hosts the Wi-Fi hotspot, and runs the benchmark.
- **Operator UI:** a browser page served by the gateway (HTTP + WebSocket).

Verdict rule: a part is rejected when `(part number + K) mod N == 0`. `N` and `K` are entered per batch and never stored as defaults.

## 2. Milestone status

| Area | Status | Where |
|---|---|---|
| Milestone 1: batches, states, backpressure, acks, heartbeat, reports | Done; latest gateway suite: 116/117 passed on 2026-12-23, with the UDP-port assertion mismatch documented | `gateway/production_gateway/` |
| Benchmark harness (TCP/UDP/USB, fault injection, disconnect test, CSV/summary) | Complete; 381 real-hardware runs | `gateway/benchmark/` |
| Benchmark MQTT QoS 0/1 and Modbus TCP adapters, PC responders, plot script | Complete; included in the hardware matrix | `gateway/benchmark/` |
| Message specification (ATR, MQTT topics, Modbus register map) | Implemented and documented | `04_Message_Specification.md` |
| MQTT operator authentication and command gate | Loopback-only broker listener with password authentication and topic ACLs; commands are validated and rejections logged | `firmware/tools/provision.py`, `mqtt_operator.py`, `command_gate.py`, `security.py` |
| Shared palette, web UI theming | Done: `config/palette.json` is the only colour source | `theme/`, `web/` |
| MQTT over TLS-PSK and operator MQTT authentication | ESP32 TLS-PSK path uses 8883; the live-demo operator bridge uses a separate authenticated loopback broker on 1884 to avoid the Windows service on 1883 | `firmware/tools/`, `firmware/components/tls_psk/`, `firmware/esp32_bench/` |
| Modbus TCP, ESP32 B server (benchmark firmware, port 5502, unit 1) | Implemented and live endpoint verified on ESP-B | `firmware/components/common/include/bench_regs.h`, `firmware/esp32_bench/main/bench_responder.cpp`, `gateway/benchmark/modbus_map.py` |
| Production firmware (NVS role and transport) | TCP live batch previously verified; TCP, UDP, MQTT, and Modbus production paths are present in source but need a fresh ESP-IDF build and hardware verification | `firmware/esp32_production/` |
| Benchmark firmware (TCP, UDP, MQTT, Modbus plus USB ATR echo) | Built and exercised; full hardware matrix complete | `firmware/esp32_bench/` |
| Hardware tests (real ESP32s, COM port) | ESP-A COM4 and ESP-B COM9 verified; both production boards connected and heartbeated after restore | `benchmark_results/20261223T021500Z_submission_complete/` |

## 3. Repository map

| Path | Purpose |
|---|---|
| `config/gateway.json` | Gateway runtime settings (network, serial, timing, queue, storage) |
| `config/benchmark.json` | Benchmark settings, kept separate so gateway validation is unchanged |
| `config/palette.json` | The single colour and font source for UI, figures and diagrams |
| `gateway/production_gateway/` | Gateway: orchestrator, links, protocol, storage, web API, security |
| `gateway/benchmark/` | Benchmark runner, faults, statistics, echo responder, archive-wide analyzer |
| `gateway/tests/` | Unit, protocol, security, benchmark, archive analysis and end-to-end tests |
| `gateway/tools/simulators/` | Simulated ESP32 A and B for running without hardware |
| `firmware/esp32_production/` | Production firmware: A uses USB serial; B selects TCP, UDP, MQTT, or Modbus from NVS. `Kconfig.projbuild` holds Wi-Fi and gateway settings |
| `firmware/esp32_bench/` | Benchmark firmware: `bench_responder.cpp` serves TCP, UDP, MQTT and Modbus at once. `Kconfig.projbuild` holds Wi-Fi and benchmark ports |
| `firmware/components/common/` | Shared protocol code, role selection, host-side C++ tests |
| `firmware/components/tls_psk/` | TLS-PSK helpers (host-tested) and the ESP32 MQTT-over-PSK client |
| `firmware/tools/provision.py` | Creates PSK keys, Mosquitto config, and per-board NVS images. `firmware/tools/Set-BTransport.ps1` provides offline transport provisioning; the HMI supports idle-time switching |
| `legacy/esp32_a_production/`, `legacy/esp32_b_inspection/` | Milestone 1 firmware (legacy, see section 5) |
| `theme/build_theme.py` | Generates the CSS, matplotlib and Mermaid colour files from the palette |
| `web/` | Operator UI: `index.html`, `app.js`, `style.css`, generated `theme.css` |
| `runtime/` | Runtime output: batch reports, captures, counters |
| `01_Requirements_and_Running.md`, `02_Technical_Report.md`, `03_Detailed_Design_Report.md` | Milestone 1 reports |

## 4. Rules to keep in mind

- **Colours:** never hard-code a colour in `web/style.css` or a figure. Edit `config/palette.json`, then run `python theme/build_theme.py`.
- **Commands from MQTT:** every inbound command goes through `CommandGate.admit` before the orchestrator. A rejected command is never executed and is logged to `security.jsonl`, with a cross-reference in `comm.jsonl`.
- **Secrets:** PSK keys and passwords must never be written to logs. The MQTT broker authenticates its two local accounts and applies topic ACLs; the application gate separately validates command content and replay state.
- **Examiner values** (N, K, cycle, inspection time) are entered in the HMI and are not read from config files.

## 5. Open decisions

1. **Legacy firmware:** moved to `legacy/`. It still builds (its CMake points at `firmware/components`).
2. **Plan document:** the Milestone 2 plan is not in this repository; confirm any extra rubric-specific items with the team.
3. **Benchmark address:** `config/benchmark.json` points TCP, UDP and Modbus at the last verified ESP32 B lease, `192.168.137.95`. Update it if the hotspot assigns a different address.
4. **Production transport scope:** the production application paths are implemented for TCP, UDP, MQTT, and Modbus TCP, but only TCP has previous live-batch evidence. Verify the other links on hardware before treating them as validated.
5. **Submission evidence:** annotated Wireshark/serial captures, student contribution names, and the live oral demonstration still require team completion.
6. **Production batch after final restore:** ESP-B's production image has been app-flashed and both boards reconnected. Run and save a fresh batch report after this restore if the submission requires post-restore batch evidence.

## 6. Where to go next

- Setup and benchmarking: `SETUP_AND_BENCHMARK.md`
- Design details: `03_Detailed_Design_Report.md`, section 9 (ESP32 B) and the architecture notes in `02_Technical_Report.md`, section 9.
