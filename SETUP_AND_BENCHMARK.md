# Setup and Benchmarking

This guide covers gateway setup, the hardware benchmark, and its outputs. Hardware results are recorded under `benchmark_results/`.

## 1. Requirements

- Python 3.11 or newer (tested with 3.12).
- ESP-IDF v6.1, only for firmware builds.
- Mosquitto 2.1.4, for the MQTT operator channel and MQTT TLS-PSK benchmark path.

## 2. Install and run the tests

```bash
cd gateway
python -m pip install -r requirements.txt
python -m unittest discover -s tests
```

Latest full-suite result: 116 of 117 gateway tests passed. One pre-existing
configuration assertion expects UDP port 5001 while the current working-tree
`config/gateway.json` sets 5003; resolve that local configuration mismatch
before relying on production UDP. The provisioning suite passes 18 tests (one
POSIX file-mode test is skipped on Windows).

Static checks from the repository root:

```bash
python theme/build_theme.py
python -m compileall -q gateway
```

The theme build is deterministic. Running it twice must produce identical files.

## 3. Configuration

| File | What to edit | Notes |
|---|---|---|
| `config/gateway.json` | `serial.mode`, `serial.port` (ESP32 A COM port), network bind settings | Validation rejects unknown or missing keys |
| `config/benchmark.json` | `protocols.*` host and port, `usb_serial.port` and `baud` | Update hardware addresses when the hotspot lease or COM ports change; the last verified ESP-B lease was `192.168.137.95` |

The `mqtt_qos0`, `mqtt_qos1` and `modbus_tcp` adapters are implemented and
were used in the completed hardware matrix. The canonical results are under
`benchmark_results/20261223T021500Z_submission_complete/`.

## 4. Benchmark: loopback smoke run (no hardware)

Run from the `gateway` folder:

```bash
python -m benchmark.run_benchmark --loopback --protocols tcp udp --messages 50 --reps 1 --out ../benchmark_results/smoke
```

`--loopback` starts the PC echo responder for TCP and UDP. Use this to check the harness before the rig is ready.

## 5. Benchmark: full matrix

```bash
python -m benchmark.run_benchmark --config ../config/benchmark.json --out ../benchmark_results/run1
```

The matrix comes from `config/benchmark.json`:

- Messages per run: 500.
- Payload sizes: 16, 64 and 128 bytes.
- Rates: 10 and 50 Hz.
- Repetitions: 3 per cell.
- Protocols: TCP, UDP, USB serial, MQTT QoS 0, MQTT QoS 1 and Modbus TCP.
- Faults every 20 messages: omit, duplicate and corrupt (all network protocols).
- Disconnect and reconnect test at message 250 (TCP, MQTT QoS 1 and Modbus TCP), with a maximum recovery wait of 30 s.
- MQTT needs a Mosquitto broker on 127.0.0.1:1883. Modbus needs the ESP32 B server on port 5502 (or the port in the config).
- Install the libraries first: `pip install -r requirements.txt`. MQTT and Modbus were exercised on the physical ESP32 hardware; see the consolidated results in `benchmark_results/`.
- Plots: `python -m benchmark.plots ../benchmark_results/<run>`.
- Deadline: 1000 ms per message.

### Outputs

| File | Contents |
|---|---|
| `raw/` folder | Per-run CSV files, one row per message (check the file names on your run) |
| `summary.csv` | One row per run, all metrics |
| `manifest.json` | Settings and versions used for the run (if written; check your output folder) |
| `run.log` | Run log (if written; check your output folder) |

Keep the output folder with the report. A result without its manifest is not reproducible.

To recalculate archive-wide statistics and the submission plots, run from
`gateway/`:

```bash
python -m benchmark.analyze_archive
```

The analyzer hashes raw CSV contents to remove duplicate copies, keeps the
balanced 381-run submission matrix as the primary comparison, and writes
deduplicated run metrics, archive inventory, condition/fault summaries, and
palette-styled plots to `benchmark_results/archive_analysis/`. Raw-only
supplemental runs are retained for counts and RTT/success analysis; metrics
that need absent summary fields (such as run-duration goodput) remain blank.

## 6. Security checks

- Rejected commands are written to `runtime/security.jsonl`, with the matching `comm.jsonl` line (`rejected: true`, `security_ref` set).
- Payload previews are redacted and truncated. PSK keys and passwords must never appear in either file.
- The admission gate (`gateway/production_gateway/command_gate.py`) covers topic, identity, JSON shape, `cmd_id`, replay, command name and parameter ranges.
- The MQTT operator bridge uses a loopback-only broker listener with mandatory
  username/password authentication and topic ACLs. The bridge reads its password
  from `MCT431_OPERATOR_MQTT_PASSWORD`; the operator client credential file is
  generated under the git-ignored `secrets/` directory. The double-click demo
  uses loopback port 1884 so it does not replace or stop an existing Windows
  Mosquitto service on 1883. Broker-level login/ACL
  rejections are logged by Mosquitto to `runtime/mosquitto_operator.log`.
  Authenticated commands still pass through `CommandGate`; malformed,
  unauthorized, and replayed commands are logged to `runtime/security.jsonl`
  with a cross-reference in `comm.jsonl`. The MQTT payload's `client_id` is
  validation metadata, not an authentication credential.

## 7. Hardware run

The full benchmark matrix and configured disconnect-recovery tests have been
run on the physical rig. The consolidated summary, all raw CSVs, manifest,
logs, and plots are in
`benchmark_results/20261223T021500Z_submission_complete/` (see its README).
For a repeat run, use the hardware steps in `01_Requirements_and_Running.md`.
Points to watch:

- Do not run `idf.py monitor` on ESP32 A. Its USB serial port carries the gateway protocol.
- Allow inbound TCP 5000 (ESP32 B), 8000 (web interface), and 8883 (MQTT TLS-PSK broker), plus UDP 5001 (ESP32 B), on the gateway PC's private network profile. Modbus TCP port 5502 is served by ESP32 B and must be reachable at that board's address.
- Gateway IP on the Windows hotspot is `192.168.137.1` by default (see `firmware/esp32_production/main/Kconfig.projbuild`).

## 8. Provisioning (keys and firmware role)

Keys and NVS images are created on your PC. The `secrets/` folder and `firmware/build/` are git-ignored.

```bash
# 1. One PSK identity per board (keys are never printed)
python firmware/tools/provision.py make-psk --identity B-01
python firmware/tools/provision.py make-psk --identity A-01

# 2. Generate local MQTT operator credentials (passwords are not printed)
python firmware/tools/provision.py operator-auth

# 3. Full broker config (TLS-PSK on 8883, authenticated loopback on 1883)
python firmware/tools/provision.py mosquitto-conf --out firmware/build/provision/mosquitto.conf

# 4. Per-board NVS CSV (role + identity + key). Contains a key: do not commit it.
python firmware/tools/provision.py nvs-csv --role B --transport tcp --identity B-01 --out firmware/build/provision/nvs_B.csv

# 5. NVS image. Needs an ESP-IDF v6.1 shell (IDF_PATH set).
python firmware/tools/provision.py nvs-bin --csv firmware/build/provision/nvs_B.csv --out firmware/build/provision/nvs_B.bin
```

The `operator-auth` command requires `mosquitto_passwd` (installed with
Mosquitto), creates one gateway bridge account and one operator account, and
stores hashed broker passwords plus client-side credentials under `secrets/`.
It refuses to overwrite existing credentials unless `--rotate` is supplied.
Keep `secrets/` private and do not commit its contents. When rotating, regenerate
`mosquitto.conf` and restart the local broker and gateway so both use the same
credentials. `Start-LiveDemo.ps1` loads the bridge password from the generated
environment file and refuses to reuse an existing broker process started with
a different config.

The live-demo launcher generates a separate operator-only broker config at
`firmware/build/provision/mosquitto_operator.conf` on the port in
`config/gateway.json` (1884 on this PC). It leaves Windows Mosquitto services
on ports 1883/8883 untouched.

For an offline protocol change, `firmware\tools\Set-BTransport.ps1` generates a
matching ESP32 B NVS image and updates `network.b_transport`. To flash it, pass
`-FlashNvs` and the NVS offset verified from the ESP-IDF partition table; it
flashes only that partition. For a running production line, use the HMI
protocol selector while Idle instead; ESP32 B writes its own NVS value and
reboots, then the gateway changes links. Modbus additionally needs ESP32 B's
reachable address in `network.modbus_host`.

Build the production firmware from `firmware/esp32_production` (boards A and B) with ESP-IDF v6.1. For the benchmark, build `firmware/esp32_bench` and flash it to one board B. Then flash the app and the NVS image to each board. Only the `nvs` partition should be written with the per-board image.

Hardware verification confirmed the ESP-IDF build and the MQTT TLS-PSK path. Remaining security considerations:
- **NVS is plaintext** unless NVS encryption is enabled. The PSK key is readable from flash in that case.
- **Wi-Fi credentials** still come from Kconfig, not from NVS.

## 9. Known limits

- Real USB, TCP, UDP, MQTT, and Modbus measurements are saved in the consolidated hardware result; loopback/simulator results are not submission evidence.
- The benchmark firmware (`firmware/esp32_bench`) implements TCP/UDP echo, MQTT TLS-PSK echo, Modbus TCP, and USB serial ATR echo on ESP32 boards.
- Production TCP, UDP, MQTT, and Modbus TCP paths use the production JSON message contract. Only TCP has previous live-batch evidence; validate the other production transports on hardware.
- Hardware addresses must match `config/benchmark.json`; ESP-A is on COM4 and ESP-B's hotspot lease can change (last verified: `192.168.137.95`).
- Modbus duplicate counts are 0 by design (the device answers each commit once); see 04_Message_Specification.md section 4.

## 10. Start the live demonstration

With both boards powered, ESP32 A connected on COM4, ESP32 B connected on
COM9, and the gateway PC's Mobile Hotspot enabled, double-click
`Start-LiveDemo.cmd` in the repository root. The wrapper runs PowerShell with
the required execution-policy bypass and keeps the window open to show errors
or startup status.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Start-LiveDemo.ps1
```

The launcher checks the board ports and that the configured gateway IP
(`CONFIG_GATEWAY_HOST`, normally `192.168.137.1`) is assigned to the PC. It
creates missing operator credentials, starts the isolated authenticated broker
on port 1884 if needed, and starts or safely refreshes an Idle gateway with
the bridge password loaded. It opens the operator page and waits for both
stations. It never flashes firmware, changes NVS, enables the Windows hotspot,
stops the Windows Mosquitto service, or starts a batch. To preflight without
starting services, run `.\Start-LiveDemo.ps1 -CheckOnly` from a PowerShell
window using `-ExecutionPolicy Bypass`.
