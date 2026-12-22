# Milestone 2 Submission Guide

This guide starts from the `benchmark` branch in this repository and ends with the evidence needed for submission.

## 1. Confirm the branch and clean baseline

```powershell
cd "<project>\multi-protocol-production-network"
git switch benchmark
git status
```

The result must show no uncommitted files before work begins. Use a separate commit for each stage so the final history is easy to explain.

The `benchmark_results/smoke` loopback dataset has been removed. Do not report loopback, simulator, or synthetic results as hardware benchmark measurements.

## 2. Install the gateway environment

```powershell
cd gateway
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m unittest discover -s tests -t . -v
```

The unit and integration suite must pass before hardware work. Record the exact Python and package versions in the benchmark manifest.

## 3. Install the firmware toolchain

Install ESP-IDF v6.1 and Mosquitto 2.1.4 or a compatible broker.

Open an ESP-IDF 6.1 terminal for every firmware command.

## 4. Build and provision the firmware

From the repository root:

```powershell
python firmware\tools\provision.py make-psk --identity B-01
python firmware\tools\provision.py make-psk --identity A-01
python firmware\tools\provision.py mosquitto-conf --out firmware\build\provision\mosquitto.conf
```

Never commit keys or NVS images. Keep them under `firmware/build/` or `secrets/`.

Create and flash NVS for board A:

```powershell
python firmware\tools\provision.py nvs-csv --role A --identity A-01 --out firmware\build\provision\nvs_A.csv
python firmware\tools\provision.py nvs-bin --csv firmware\build\provision\nvs_A.csv --out firmware\build\provision\nvs_A.bin
```

Create and flash NVS for board B. Choose one production transport:

```powershell
python firmware\tools\provision.py nvs-csv --role B --transport tcp --identity B-01 --out firmware\build\provision\nvs_B.csv
python firmware\tools\provision.py nvs-bin --csv firmware\build\provision\nvs_B.csv --out firmware\build\provision\nvs_B.bin
```

Current firmware support should be verified before replacing `tcp` with `mqtt` or `modbus`. Document the selected transport in `05_Protocol_Choice_Analysis.md`.

## 5. Build both ESP32 images

Production image:

```powershell
cd firmware\esp32_production
idf.py set-target esp32
idf.py build
```

Benchmark image:

```powershell
cd ..\esp32_bench
idf.py set-target esp32
idf.py build
```

The build must complete without modifying source to hide an API mismatch. Fix any compiler or linker error and commit the fix. Report the ESP-IDF version and board targets in the technical report.

## 6. Flash and configure the hardware

1. Start the gateway hotspot or private router.
2. Connect ESP32 A to the gateway PC by USB.
3. Confirm ESP32 A's COM port in Device Manager.
4. Set `serial.port` in `config/gateway.json`.
5. Set ESP32 B Wi-Fi credentials and gateway IP in `idf.py menuconfig`.
6. Flash ESP32 A production firmware and NVS.
7. Flash ESP32 B production firmware and NVS.
8. Allow TCP ports 5000 and 8000 through the gateway PC firewall.

Do not open `idf.py monitor` on ESP32 A. Its USB UART carries protocol frames.

## 7. Complete MQTT operator security

Start the broker on the gateway loopback interface for gateway commands.

Configure the Mosquitto ACL so only the assigned operator client identities can publish under `mct431/op/cmd/#`. Configure TLS-PSK where used for the ESP32 links.

Set `mqtt.enabled` to `true` in `config/gateway.json`, and set `allowed_client_ids` to the exact operator MQTT client identities.

Publish valid and invalid commands. The valid command must execute once; an unauthorized or malformed command must be rejected and logged.

Required evidence:

- `runtime/security.jsonl`
- `runtime/comm.jsonl`
- Broker log
- A Wireshark MQTT packet trace
- The command payload without passwords or PSK keys

## 8. Run a complete production batch

Start the gateway:

```powershell
cd gateway
.venv\Scripts\Activate.ps1
python -m production_gateway --config ..\config\gateway.json
```

Open `http://<gateway-ip>:8000/`.

Run at least these cases:

1. Normal complete batch.
2. Queue saturation: cycle faster than inspection.
3. Inspection faster: cycle slower than inspection.
4. Pause and resume.
5. Stop while work is queued.
6. Device disconnect and reconnect.
7. Runtime N and K change between batches.
8. Runtime cycle and inspection times changed by the examiner.

Keep these files:

- `runtime/events.jsonl`
- `runtime/comm.jsonl`
- `runtime/diag.jsonl`
- `runtime/serial_raw.jsonl`
- `runtime/batches/B*.json`

Every job must show delivery, acceptance, and completion. Every verdict must be generated on ESP32 B and carry the same job/part identifier.

## 9. Configure the benchmark target

Use the board IP address in `config/benchmark.json`. Do not leave `127.0.0.1` for real benchmark targets.

Required benchmark endpoints:

| Protocol | ESP32 endpoint |
|---|---|
| TCP | Board B port 5101 |
| UDP | Board B port 5102 |
| MQTT QoS 0 | Broker port 1883 or TLS broker port 8883 |
| MQTT QoS 1 | Broker port 1883 or TLS broker port 8883 |
| Modbus TCP | Board B port 5502 |

Confirm ESP32 A COM port and baud.

Preflight:

```powershell
cd gateway
.venv\Scripts\Activate.ps1
python -m benchmark.preflight --config ..\config\benchmark.json
```

All TCP, MQTT, and Modbus targets must pass preflight. Resolve every `FAIL` before running the matrix.

## 10. Run the complete benchmark

Flash `firmware/esp32_bench` to one board for the benchmark.

Create a real hardware output directory:

```powershell
cd gateway
.venv\Scripts\Activate.ps1
python -m benchmark.run_benchmark --config ..\config\benchmark.json --out ..\benchmark_results\hardware_run
```

Do not use `--loopback` for submission evidence.

Run each protocol across:

- 500 messages/run
- Payload sizes 16, 64, and 128 bytes
- Requested rates 10 and 50 messages/second
- Three repetitions
- Normal operation
- Omit fault
- Duplicate fault
- Corrupt-after-CRC fault
- Disconnect/reconnect where configured

The required output is:

```text
benchmark_results/hardware_run/
  manifest.json
  summary.csv
  run.log
  raw/*.csv
  plots/
```

Verify `summary.csv` contains real hardware protocols and `messages_per_run=500`. Delete no raw or failed-run evidence; explain it in the report.

## 11. Generate plots

```powershell
python -m benchmark.plots ..\benchmark_results\hardware_run
```

Keep all PNG plots and include units in every axis. Interpret:

- RTT median and p95
- RTT mean and standard deviation
- Jitter
- Goodput in bytes/second
- Delivery success percentage
- Missing, corrupt, duplicate, late, and out-of-order counts
- Recovery time in seconds

RTT must come from one monotonic device clock. Never compute it by subtracting timestamps from two devices.

## 12. Choose the production protocol

Update `05_Protocol_Choice_Analysis.md`.

Use measured values, not assumptions, for:

- TCP
- MQTT QoS 1
- Modbus TCP

State the selected protocol and defend it with:

- 50 Hz p95 RTT
- Success rate
- Jitter
- Goodput
- Recovery time
- Fault behavior
- Security
- Implementation effort
- Completion semantics

If Modbus TCP is selected, explain the register handshake and why Modbus write success is only delivery, not completion.

If MQTT QoS 1 is selected, explain application-level completion and stale-data protection.

If custom TCP is retained, explain why no benchmarked alternative is better for the assigned production task.

## 13. Capture and annotate evidence

Create an `evidence/` folder containing:

- One annotated TCP batch capture
- One annotated MQTT capture
- One annotated Modbus transaction
- Serial log excerpt
- Screenshot of live HMI state
- Screenshot of accepted/rejected batch counts
- Unauthorized MQTT command rejection
- Fault and reconnect evidence

Wireshark or another capture tool must show frame boundaries or application payloads clearly. Add annotations or callouts; an unmarked pcap alone is not enough.

## 14. Finalize reports

Update:

- `01_Requirements_and_Running.md`
- `02_Technical_Report.md`
- `03_Detailed_Design_Report.md`
- `04_Message_Specification.md`
- `05_Protocol_Choice_Analysis.md`
- `06_Contribution_Table.md`

Remove every template, placeholder, and "not built" statement that is no longer accurate.

Replace `06_Contribution_Table.md` with names and task descriptions. Do not use percentages.

## 15. Run final validation

```powershell
cd gateway
.venv\Scripts\Activate.ps1
python -m unittest discover -s tests -t . -v
python -m compileall -q gateway

cd ..
python theme\build_theme.py
python -m compileall -q gateway
git diff --check
git status
```

For ESP-IDF:

```powershell
idf.py build
```

Both production and benchmark firmware builds must complete.

## 16. Prepare the demonstration

Demonstrate in this order:

1. System architecture and network
2. Start a batch with examiner-assigned N, K, cycle time, and inspection time
3. Show queue behavior under the assigned values
4. Pause and resume
5. Disconnect and reconnect
6. Attempt unauthorized or malformed MQTT command
7. Show PASS/FAIL computed on ESP32 B
8. Show batch completion totals
9. Explain benchmark methods and plots
10. Defend the selected production protocol

Each student must explain their assigned work and the overall design. The contribution table must match what each student presents.

## 17. Commit and submit

Commit the final source, reports, real benchmark run, captures, logs, and plots.

Do not commit:

- PSK keys or passwords
- NVS binary files
- `gateway/.venv`
- Build directories
- Loopback or synthetic smoke measurements
- Temporary Wireshark autosaves

Create the final commit:

```powershell
git add -A
git diff --cached --stat
git diff --cached --check
git commit -m "Complete Milestone 2 submission"
git push -u origin benchmark
```
