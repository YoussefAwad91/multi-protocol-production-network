# Multi-Protocol Production and Inspection Network

## Final submission report

**Production inspection link selected:** retained custom TCP  
**Operator interface:** HTTP/WebSocket plus a separate authenticated MQTT command/status channel  
**Primary benchmark evidence:** `benchmark_results/20261223T021500Z_submission_complete/`  
**Reproducible archive analysis:** `benchmark_results/archive_analysis/`
**GitHub repository:** [YoussefAwad91/multi-protocol-production-network](https://github.com/YoussefAwad91/multi-protocol-production-network)

## Executive summary

The system is a two-station production and inspection line coordinated by a Python gateway. Milestone 1 established batch control, inspection verdicts, reliable job handling, operator status, and event/report storage. Milestone 2 added selectable ESP32 B transports, benchmarked six transports on real hardware, and completed the required operator MQTT exchange. The inspection link is configured for TCP because it had the lowest measured median and tail latency among the candidates, while maintaining 100% success in the nine clean 50 Hz runs. MQTT remains implemented for operator commands and status; it is separate from the production inspection link.

## 1. System architecture

```mermaid
flowchart LR
    Browser["Operator browser"] <-->|"HTTP + WebSocket"| Gateway["Python gateway<br/>batch coordinator"]
    Operator["Authenticated MQTT operator client"] -->|"MQTT username/password"| Broker["Project Mosquitto<br/>loopback :1884<br/>ACL + logging"]
    Broker -->|"commands / retained status"| Gateway
    Gateway <-->|"USB serial<br/>SLIP + CRC-16"| A["ESP32 A<br/>production"]
    Gateway <-->|"TCP :5000<br/>selected production link"| B["ESP32 B<br/>inspection"]
    B -. "implemented alternatives:<br/>UDP / MQTT TLS-PSK / Modbus TCP" .-> Gateway
    Gateway --> Storage["runtime/<br/>events, diagnostics,<br/>reports"]
```

The gateway owns line and batch state. ESP32 A produces and identifies parts; ESP32 B performs inspection and computes the verdict. The gateway validates the returned evidence and records completion; it does not substitute its own verdict for the inspection result.

### Milestone 1 — brief summary

Milestone 1 delivered the end-to-end production/inspection workflow, the `Idle`, `Running`, `Paused`, and `Fault` state model, bounded queue/backpressure, runtime batch parameters, HTTP/WebSocket operator controls, heartbeat and reconnect handling, duplicate job protection, and batch/event reports. ESP32 A remains connected by USB serial; ESP32 B performs inspection. The verdict rule is \((\text{part number}+K)\bmod N=0\) for rejection. Milestone 1 design details remain in [02_Technical_Report.md](./02_Technical_Report.md) and [03_Detailed_Design_Report.md](./03_Detailed_Design_Report.md).

## 2. Milestone 2 — implementation and design

### 2.1 Protocols compared and how they operate

The task asks the team to select Modbus TCP, MQTT QoS 1, or retained custom TCP for the inspection station ↔ gateway production link, while separately requiring MQTT for operator commands and status. The production selection is **TCP**. The operator MQTT requirement is not a reason to move inspection traffic to MQTT: the two channels have different roles and are configured independently.

The following table distinguishes the benchmark variants from the selected production link. All four network transports implement the production application contract; the USB serial row is a benchmark baseline and is used by ESP32 A in the production topology.

| Transport | Data exchange / framing | Built-in delivery behavior | Production application safeguards | Security in this project | Role and trade-off |
|---|---|---|---|---|---|
| **Custom TCP** | Gateway and ESP32 B exchange length-prefixed JSON over a persistent TCP stream. The length prefix restores message boundaries because TCP exposes bytes, not records. | Ordered, reliable byte stream while connected; the connection can still fail and TCP delivery does not mean the inspection task completed. | `jid`/sequence correlation; separate receipt, acceptance and result messages; bounded retries; duplicate suppression; stale-result checks. | Plaintext on the trusted production LAN. | **Selected production link.** Best measured latency and lowest tail at the target 50 Hz; relatively simple point-to-point deployment. |
| UDP | One JSON envelope per datagram to the gateway. Datagram boundaries are preserved. | No delivery, order, or retransmission guarantee. | Application `rcpt`, `ack`, `res`, identifiers, retries and stale/duplicate checks provide the required task semantics above UDP. | Plaintext on the trusted production LAN. | Implemented production alternative and benchmarked. Low transport overhead, but reliability burden sits with the application. |
| MQTT QoS 0 | ESP32 B publishes to a command topic and subscribes to a response topic through a broker. | At-most-once broker delivery; no MQTT acknowledgement. | Application identifiers and `res` remain necessary; benchmark QoS 0 is not a substitute for the production completion contract. | ESP32 production MQTT uses TLS-PSK. | Benchmark comparison only for QoS 0; useful as a lower-overhead MQTT reference. |
| **MQTT QoS 1** | Same publish/subscribe model, with gateway and device exchanging topic messages through the broker. | At-least-once MQTT delivery, acknowledged with PUBACK; retransmission can create duplicates. PUBACK confirms MQTT delivery, not inspection completion. | Application job ID, acceptance and result messages, duplicate suppression and freshness checks remain mandatory. | ESP32 production MQTT uses TLS-PSK on port 8883. Operator MQTT is a separate loopback-only username/password channel. | Required operator channel is implemented. QoS 1 is also benchmarked as an inspection-link candidate, but includes broker dependency and higher measured latency than TCP. |
| **Modbus TCP** | Client/server register exchange. The gateway writes the command block and commit sequence; ESP32 B writes the result block and completion sequence. | TCP protects the underlying byte stream. Modbus write success confirms a register operation only. | Sequence handshake detects stale responses; JSON application `res` and verdict evidence still confirm task completion. | Plaintext on the trusted production LAN. | Implemented production alternative with an explicit register map. Structured and interoperable, but register management and response polling added latency in this benchmark. |
| USB serial | Point-to-point serial benchmark exchange using the ATR test record; ESP32 A production link uses USB serial with SLIP and CRC-16. | Local serial link; the application validates framing and CRC. | Matching test/sequence response is required for benchmark success. | No network security layer; physical USB connection is the boundary. | Benchmark baseline, not a candidate for the ESP32 B ↔ gateway production link. |

#### Custom TCP: stream framing and application completion

TCP supplies a reliable, ordered stream during a live connection, but it does not preserve application message boundaries. The production implementation therefore frames each JSON message with its length before sending it. The gateway and ESP32 B maintain a persistent connection and exchange typed messages (`job`, `rcpt`, `ack`, `res`, heartbeat/status). On disconnect, the gateway reconnects and reconciles the outstanding job rather than treating a successful socket write as completion. This approach had the strongest measured latency on the test rig; it remains plaintext and assumes a trusted LAN.

#### UDP: datagram transport with application-level reliability

UDP preserves each transmitted JSON envelope as one datagram and avoids TCP connection setup and stream-level retransmission. In return, packets can be lost, reordered, or duplicated. The production implementation therefore relies on the same job identifiers, explicit acceptance and completion responses, bounded retries, and stale/duplicate protection required by the task. In the injected-fault benchmark, omissions reduced success to about 95%, illustrating that UDP itself does not repair a lost request. It achieved the highest 50 Hz mean goodput, but that advantage was small relative to TCP's latency advantage.

#### MQTT: brokered messaging, QoS 0 versus QoS 1

MQTT routes messages by topic through a broker instead of connecting the two applications directly. The production ESP32 B MQTT path uses TLS-PSK and separate command/response topics. QoS 0 sends at most once; QoS 1 retries until a broker-level PUBACK and can redeliver a message. Neither QoS level certifies that ESP32 B inspected the part. The application-level job ID, `ack`, and final `res` are still needed to distinguish transport delivery from acceptance and completion, and duplicate protection is needed because QoS 1 may redeliver.

The operator channel is a distinct MQTT deployment: the gateway bridge connects to a local authenticated broker and publishes retained status while accepting validated commands. Its port, credentials, and topic ACLs do not alter the ESP32 B TLS-PSK production path. QoS 1 is appropriate for operator command/status exchange; its broker dependency and benchmark latency make it a less attractive production inspection transport for this measured target.

#### Modbus TCP: registers plus an explicit commit/completion handshake

Modbus TCP exposes a register interface rather than an application message stream. The production gateway writes the command JSON into the defined data registers and commits it by writing a non-zero `CMD_SEQ`; ESP32 B processes it and writes `RSP_SEQ` last after populating the response registers. The gateway accepts a response only when its sequence matches the outstanding commit, then checks the application `res` and verdict evidence. A successful FC06/FC16 write is delivery only. The design is explicit and interoperable, but requires register layout, chunking, polling, sequence-wrap handling, and separate application completion validation; see [04_Message_Specification.md](./04_Message_Specification.md).

#### USB serial: benchmark baseline

USB serial provides a useful local baseline and carries ESP32 A's production link. It does not provide the network reach or broker/register options of the ESP32 B candidate protocols. The benchmark's request/response test record and CRC checks still ensure that reported success represents a matching application response, not merely bytes written to the serial port.

### 2.2 Production inspection protocol decision

The production TCP channel carries length-prefixed JSON between ESP32 B and the gateway. ESP32 B's NVS transport and `network.b_transport` are kept aligned; the current gateway configuration selects `tcp`. UDP, MQTT/TLS-PSK, and Modbus TCP production paths remain implemented alternatives. However, the completed live production batch is TCP evidence; the benchmark firmware results should not be interpreted as proof that all alternatives have equivalent production-batch validation.

### 2.3 Job identifiers, acknowledgements, completion, and stale/duplicate protection

Transport success is only delivery. An application-level job is complete only after the gateway receives a matching completion result and validates its evidence:

```mermaid
stateDiagram-v2
    [*] --> Queued
    Queued --> Sent: allocate jid and send job
    Sent --> Delivered: transport write / receipt
    Delivered --> Accepted: valid rcpt and ack
    Accepted --> Completed: matching res and valid verdict evidence
    Sent --> Retry: delivery or acceptance timeout
    Delivered --> Retry: acknowledgement timeout
    Retry --> Sent: bounded retry with same jid
    Retry --> Fault: retry limit reached
    Accepted --> Fault: completion timeout
    Completed --> [*]
    Fault --> [*]
```

The application distinguishes a delivery receipt (`rcpt`), receiver acceptance (`ack`), and task completion (`res`). A retried request keeps its job identifier (`jid`), so ESP32 B can suppress repeat execution and replay a stored result. The gateway tracks the in-flight job and queries its state after reconnect; results with stale or unexpected identifiers are ignored or rejected. Completion evidence includes the values needed to verify the verdict rule. Device-side duplicate records are bounded and reside in RAM; after a reboot the gateway's job table/status query is the recovery mechanism.

```mermaid
sequenceDiagram
    participant G as Gateway
    participant B as ESP32 B
    G->>B: job(jid, part, parameters)
    B-->>G: rcpt(jid): transport-level delivery observed
    B-->>G: ack(jid): application accepted
    Note over B: Inspect part and compute verdict locally
    B-->>G: res(jid, verdict, evidence): task complete
    G->>G: Check jid, freshness, duplicate state and evidence
    G->>G: Record completion only after all checks pass
```

For Modbus TCP, writing the register block or receiving a successful FC16 response is delivery, not job completion. The gateway commits a sequence marker; ESP32 B writes the matching response sequence last; the gateway accepts the application `res` only for the pending sequence. A stale sequence is ignored. The register maps and handshake are specified in [04_Message_Specification.md](./04_Message_Specification.md).

### 2.4 Operator MQTT channel and authentication

The browser continues to use HTTP/WebSocket. The gateway also exposes MQTT command/status exchange through its MQTT bridge:

- The project operator listener is bound to loopback on port 1884, requires username/password authentication, and applies topic ACLs. The launcher leaves the existing Windows broker service on 1883 untouched.
- The gateway bridge uses the `mct431-gateway` account; an operator client uses `operator-1`. The gateway is allowed to read command topics and write status; the operator is allowed to write commands and read status.
- Status is published at QoS 1 to `mct431/op/status` and retained. Commands arrive under `mct431/op/cmd/` and are passed through `CommandGate`.
- Broker authentication/ACL failures are logged by Mosquitto. Malformed, unauthorized, out-of-range, and replayed application commands are rejected and recorded in `runtime/security.jsonl`, cross-referenced in `runtime/comm.jsonl`.
- The payload `client_id` is validation metadata, not an authentication factor. Broker credentials and ACLs provide identity and topic authorization.
- `firmware/tools/provision.py operator-auth` generates hashed broker passwords and local credential files without printing the passwords. The generated `secrets/` directory is git-ignored. Double-clicking `Start-LiveDemo.cmd` generates an operator-only broker config on the configured loopback port, checks operator access and retained status availability, and restarts an existing gateway only when it is Idle and the status probe fails. It leaves the Windows broker services on 1883/8883 untouched.

The operator listener is intentionally local-only; remote MQTT operator clients would require a separately reviewed network/TLS deployment configuration. ESP32 B's production MQTT path is separate and uses TLS-PSK on port 8883.

## 3. Benchmark methodology and evidence

### 3.1 Workload

The completed canonical run used the physical rig (ESP32 A on COM4, ESP32 B benchmark firmware on COM9) and recorded 381 planned runs:

| Dimension | Values |
|---|---|
| Transports | TCP, UDP, USB serial, MQTT QoS 0, MQTT QoS 1, Modbus TCP |
| Payload sizes | 16, 64, 128 bytes |
| Requested send rates | 10, 50 Hz |
| Repetitions | 3 per condition |
| Messages per run | 500 |
| Fault tests | Omit, duplicate, corrupt every 20 messages for network transports |
| Disconnect tests | TCP, MQTT QoS 1, Modbus TCP; one PC-side adapter reset each |
| Deadline | 1000 ms per message |

The canonical counts are 73 TCP, 72 UDP, 18 USB serial, 72 MQTT QoS 0, 73 MQTT QoS 1, and 73 Modbus TCP runs. The three additional network runs are disconnect tests. Thus, the canonical set records 190,500 attempted messages.

The analyzer scans all archived CSVs, hashes raw file contents, and deduplicates copies. There are 859 raw CSV files in the archives but 478 unique raw files: 381 exact duplicate copies and 97 additional unique supplemental runs beyond the canonical set. Across five summary CSVs it reads 789 rows; these map to the raw evidence after matching summary references or condition filenames, with no conflicting summary metrics among duplicate hashes. Seventy unique supplemental runs have raw evidence only. The canonical matrix is kept as the primary protocol comparison because it is balanced; supplemental partial acquisitions are included in the archive-wide output but not pooled into the primary selection averages. Raw-only entries can contribute message counts, success, and RTT, but do not fabricate unavailable run-duration goodput or summary error counters.

### 3.2 Metrics

For a valid response \(i\), round-trip time is:

\[
r_i = t_{\mathrm{receive},i} - t_{\mathrm{send},i}.
\]

Run success and useful payload goodput are:

\[
S = \frac{N_{\mathrm{valid}}}{N_{\mathrm{sent}}}, \qquad
G = \frac{N_{\mathrm{valid}}L}{T_{\mathrm{run}}},
\]

where \(L\) is the application payload size and \(T_{\mathrm{run}}\) is the measured run duration. The benchmark counts success only for a valid response with matching test identifier and sequence before the deadline; a link-level acknowledgement alone is not success.

Jitter is the mean absolute difference between consecutive successful RTT samples:

\[
J = \frac{1}{m-1}\sum_{i=1}^{m-1}|r_{i+1}-r_i|.
\]

P95 is calculated within each run using linear interpolation; table values are the arithmetic mean of the nine run-level measurements at 50 Hz over the three payload sizes and three repetitions. The 95% confidence interval shown for P95 is a Student-\(t\) interval across those nine run-level values:

\[
\bar{x} \pm t_{0.975,n-1}\frac{s}{\sqrt{n}}, \quad n=9.
\]

These intervals describe run-to-run variability, not the distribution of individual message RTTs.

### 3.3 Fault-free 50 Hz comparison

Every protocol had 100% message success in its nine fault-free 50 Hz runs. Latencies and goodput are means across runs, as defined above.

| Protocol | Runs | Achieved rate (Hz) | Median RTT (ms) | Mean P95 RTT (ms), 95% CI | Jitter (ms) | Goodput (B/s) | Disconnect recovery |
|---|---:|---:|---:|---:|---:|---:|---:|
| **TCP** | 9 | 48.253 | **3.665** | **7.704 [7.363, 8.045]** | 1.561 | 3336.3 | 0.0097 s |
| UDP | 9 | 48.971 | 5.400 | 28.547 [17.465, 39.630] | 12.963 | **3393.8** | Not tested |
| USB serial | 9 | 35.520 | 29.732 | 30.590 [24.024, 37.156] | **0.726** | 2017.6 | Not tested |
| MQTT QoS 0 | 9 | 43.012 | 12.229 | 38.449 [30.676, 46.222] | 12.651 | 2919.3 | Not tested |
| MQTT QoS 1 | 9 | 42.061 | 17.991 | 31.325 [26.908, 35.742] | 7.271 | 2867.9 | 1.1160 s |
| Modbus TCP | 9 | 36.527 | 25.961 | 56.896 [41.219, 72.573] | 18.017 | 2904.2 | 0.0324 s |

![50 Hz median and tail latency by protocol](benchmark_results/archive_analysis/plots/clean_50hz_latency.png)

![50 Hz useful throughput and jitter](benchmark_results/archive_analysis/plots/clean_50hz_goodput_jitter.png)

The achieved-rate column is important context: at a requested 50 Hz, the transports averaged between 35.520 and 48.971 Hz for a 64-byte payload. TCP and UDP tracked the requested rate most closely; Modbus and USB serial were slower. Success rate is measured per sent message and must not be read as evidence that the requested offered load was reached.

TCP's mean P95 RTT was approximately 73.0% below the next-lowest protocol (UDP), and its median RTT was approximately 32.1% lower than UDP. UDP had slightly higher goodput (about 1.7% above TCP), while USB serial had the lowest jitter but much higher latency. For a time-sensitive inspection link, TCP's substantial median and tail-latency advantage outweighs UDP's small throughput advantage. The one disconnect test also recovered fastest over TCP, although a single recovery observation is not a robust estimate of recovery reliability.

#### Lower-rate comparison

The same 64-byte payload comparison at requested 10 Hz shows a different latency profile. All protocols completed the nine fault-free runs; the QoS 0 success mean was 99.978% due to two invalid or missing responses among 4,500 attempted messages.

| Protocol | Runs | Achieved rate (Hz) | Success (%) | Median RTT (ms) | Mean P95 RTT (ms) | Jitter (ms) | Goodput (B/s) |
|---|---:|---:|---:|---:|---:|---:|---:|
| TCP | 9 | 9.919 | 100.000 | 4.057 | 217.044 | 96.404 | 687.5 |
| UDP | 9 | 9.956 | 100.000 | 7.305 | 238.057 | 126.981 | 690.4 |
| USB serial | 9 | 9.970 | 100.000 | 31.636 | 33.360 | 0.930 | 691.3 |
| MQTT QoS 0 | 9 | 9.800 | 99.978 | 15.989 | 235.515 | 79.847 | 680.3 |
| MQTT QoS 1 | 9 | 9.805 | 100.000 | 17.093 | 223.310 | 70.883 | 679.8 |
| Modbus TCP | 9 | 10.006 | 100.000 | 36.110 | 234.235 | 75.069 | 694.1 |

At 10 Hz, network transports show a large separation between median RTT and P95 RTT, indicating occasional long delays even though the typical response is much faster. USB serial has a lower P95 at this rate but a much higher median. This is one reason to report the tail as well as the median, and to avoid describing any single metric as a complete ranking.

#### Payload-size sensitivity at 50 Hz

| Protocol | Mean P95 RTT, 16-byte payload (ms) | 64-byte payload (ms) | 128-byte payload (ms) |
|---|---:|---:|---:|
| TCP | 7.49 | 7.43 | 8.19 |
| UDP | 9.91 | 38.59 | 37.15 |
| USB serial | 20.72 | 30.61 | 40.45 |
| MQTT QoS 0 | 39.44 | 30.20 | 45.71 |
| MQTT QoS 1 | 27.64 | 35.43 | 30.90 |
| Modbus TCP | 65.50 | 74.20 | 30.98 |

The means are across three run-level P95 values per payload/transport. Larger payloads do not produce a uniform linear increase in tail latency: broker scheduling, register polling, queueing, and run-to-run variation also contribute. The payload-specific plot below makes those differences visible without pooling the sizes together.

#### Payload matrices: median RTT and goodput

| Protocol | Median RTT 16 B (ms) | Median RTT 64 B (ms) | Median RTT 128 B (ms) |
|---|---:|---:|---:|
| TCP | 3.619 | 3.638 | 3.738 |
| UDP | 3.217 | 6.063 | 6.920 |
| USB serial | 19.894 | 29.738 | 39.565 |
| MQTT QoS 0 | 11.888 | 12.143 | 12.655 |
| MQTT QoS 1 | 17.691 | 17.991 | 18.290 |
| Modbus TCP | 31.134 | 31.359 | 15.390 |

| Protocol | Goodput 16 B at 50 Hz (B/s) | Goodput 64 B at 50 Hz (B/s) | Goodput 128 B at 50 Hz (B/s) |
|---|---:|---:|---:|
| TCP | 777.456 | 3078.088 | 6153.413 |
| UDP | 784.391 | 3132.445 | 6264.690 |
| USB serial | 783.341 | 2103.418 | 3166.175 |
| MQTT QoS 0 | 702.088 | 2844.263 | 5211.443 |
| MQTT QoS 1 | 703.269 | 2624.786 | 5275.752 |
| Modbus TCP | 497.491 | 1831.429 | 6383.692 |

The payload tables use three canonical repetitions for each listed condition. Goodput rises sharply with payload size because each successful run carries more useful bytes per completed response; it should not be compared to wire throughput because protocol headers and framing are excluded.

#### 10 Hz payload comparison

| Protocol | Median RTT 16 B (ms) | Median RTT 64 B (ms) | Median RTT 128 B (ms) | Mean P95 16 B (ms) | Mean P95 64 B (ms) | Mean P95 128 B (ms) |
|---|---:|---:|---:|---:|---:|---:|
| TCP | 3.987 | 4.094 | 4.091 | 220.684 | 217.214 | 213.236 |
| UDP | 4.445 | 5.432 | 12.037 | 237.502 | 238.340 | 238.329 |
| USB serial | 23.054 | 31.021 | 40.833 | 23.780 | 31.692 | 44.609 |
| MQTT QoS 0 | 15.340 | 17.046 | 15.581 | 239.919 | 242.709 | 223.917 |
| MQTT QoS 1 | 16.963 | 16.927 | 17.387 | 220.702 | 222.530 | 226.697 |
| Modbus TCP | 39.669 | 37.223 | 31.437 | 228.015 | 234.131 | 240.557 |

![Median and P95 RTT versus payload size at 50 Hz](benchmark_results/archive_analysis/plots/latency_by_payload_50hz.png)

![Useful goodput versus payload size at 10 Hz and 50 Hz](benchmark_results/archive_analysis/plots/goodput_by_payload_and_rate.png)

![Median latency versus useful goodput at 50 Hz](benchmark_results/archive_analysis/plots/latency_goodput_tradeoff_50hz.png)

![Achieved send rate relative to requested rate](benchmark_results/archive_analysis/plots/achieved_rate_tracking.png)

![P95-to-median tail-latency inflation at 10 Hz and 50 Hz](benchmark_results/archive_analysis/plots/tail_latency_inflation.png)

The rate-tracking plot uses the 64-byte payload to hold frame size constant. The tail-inflation ratio is calculated per run as \(r_{95}/r_{\mathrm{median}}\), then averaged; it is not the ratio of two separately averaged values.

![Confusion-matrix-style protocol outcome matrix](benchmark_results/archive_analysis/plots/confusion_style_outcome_matrix.png)

The matrix uses the benchmark protocols as rows and the injected condition as columns. Each cell is the mean successful-message percentage across the canonical repetitions for that protocol-and-condition pair. It is a confusion-matrix-style result matrix rather than a transport classifier: there are no false-positive or false-negative predictions, so the test is presented as successful/outcome behavior rather than a conventional confusion matrix.

### 3.4 Fault and recovery results

The following are mean message success rates across 18 runs per injected fault type (three payload sizes, two rates, three repetitions):

| Protocol | Omit | Duplicate | Corrupt |
|---|---:|---:|---:|
| TCP | 95.000% | 100.000% | 95.000% |
| UDP | 95.000% | 100.000% | 95.000% |
| MQTT QoS 0 | 95.000% | 100.000% | 95.000% |
| MQTT QoS 1 | 95.000% | 99.989% | 95.000% |
| Modbus TCP | 94.989% | 100.000% | 95.000% |

USB serial was not fault-injected in this matrix. The Modbus device suppresses repeated committed sequence values; therefore a zero duplicate count is expected device behavior, not omitted evidence.

#### Fault success 95% confidence table

The confidence intervals below are Student-\(t\) intervals across the 18 canonical fault runs. A range extending above 100% is retained numerically for transparency and should be interpreted as a bound that truncates at 100%.

| Protocol | None mean [95% CI] | Omit mean [95% CI] | Duplicate mean [95% CI] | Corrupt mean [95% CI] |
|---|---:|---:|---:|---:|
| TCP | 100.000% [100.000, 100.000] | 95.000% [95.000, 95.000] | 100.000% [100.000, 100.000] | 95.000% [95.000, 95.000] |
| UDP | 100.000% [100.000, 100.000] | 95.000% [95.000, 95.000] | 100.000% [100.000, 100.000] | 95.000% [95.000, 95.000] |
| MQTT QoS 0 | 99.989% [99.964, 100.014] | 95.000% [95.000, 95.000] | 100.000% [100.000, 100.000] | 95.000% [95.000, 95.000] |
| MQTT QoS 1 | 100.000% [100.000, 100.000] | 95.000% [95.000, 95.000] | 99.989% [99.964, 100.014] | 95.000% [95.000, 95.000] |
| Modbus TCP | 100.000% [100.000, 100.000] | 94.989% [94.964, 95.014] | 100.000% [100.000, 100.000] | 95.000% [95.000, 95.000] |

#### 50 Hz run-to-run variability

Run-to-run means and standard deviations below cover nine canonical fault-free 50 Hz runs per protocol.

| Protocol | Median RTT mean ± SD (ms) | P95 RTT mean ± SD (ms) | Jitter mean ± SD (ms) | Goodput mean ± SD (B/s) |
|---|---:|---:|---:|---:|
| TCP | 3.665 ± 0.087 | 7.704 ± 0.444 | 1.561 ± 0.207 | 3336.319 ± 2336.121 |
| UDP | 5.400 ± 1.727 | 28.547 ± 14.418 | 12.963 ± 7.247 | 3393.842 ± 2381.127 |
| USB serial | 29.732 ± 8.518 | 30.590 ± 8.542 | 0.726 ± 0.049 | 2017.645 ± 1033.801 |
| MQTT QoS 0 | 12.229 ± 0.449 | 38.449 ± 10.112 | 12.651 ± 4.459 | 2919.265 ± 1962.598 |
| MQTT QoS 1 | 17.991 ± 0.589 | 31.325 ± 5.747 | 7.271 ± 1.695 | 2867.936 ± 1989.798 |
| Modbus TCP | 25.961 ± 8.213 | 56.896 ± 20.395 | 18.017 ± 7.793 | 2904.204 ± 2672.883 |

![Delivery success by protocol and injected condition](benchmark_results/archive_analysis/plots/fault_success.png)

The configured disconnect tests reset/reopened only the PC-side adapter. Recovery was 9.7 ms for TCP, 1.116 s for MQTT QoS 1, and 32.4 ms for Modbus TCP. These results do not model Wi-Fi loss, power loss, or device reboot.

![Recorded PC-side disconnect recovery](benchmark_results/archive_analysis/plots/disconnect_recovery.png)

![P95 latency at 10 Hz and 50 Hz for a 64-byte payload](benchmark_results/archive_analysis/plots/p95_by_rate_p64.png)

#### Raw fault counters and archive integrity

The fault runs contain 500 attempt records per run. Each omit or corrupt fault removes or invalidates one message every 20 sequences, producing 475 valid application responses when no other fault occurs. Duplicate faults preserve the response count and test the replay protection of the transport/application pair.

| Archive evidence | Count |
|---|---:|
| Raw CSV files found | 859 |
| Unique SHA-256 raw files | 478 |
| Duplicate raw file copies | 381 |
| Unique supplemental runs beyond the canonical matrix | 97 |
| Raw-only supplemental runs | 70 |
| Source summary rows | 789 |
| Summary rows linked to raw evidence | 789 |
| Summary metric conflicts across duplicate hashes | 0 |
| Canonical completed runs | 381 |
| Canonical attempted messages | 190,500 |

| Protocol | Raw status: OK | Missing | Corrupt | Duplicate |
|---|---:|---:|---:|---:|
| TCP | 35,600 | 450 | 450 | 0 |
| UDP | 35,100 | 450 | 450 | 0 |
| USB serial | 9,000 | 0 | 0 | 0 |
| MQTT QoS 0 | 35,099 | 451 | 450 | 0 |
| MQTT QoS 1 | 35,599 | 451 | 450 | 0 |
| Modbus TCP | 83,129 | 921 | 950 | 0 |

The raw status counter is the count of message statuses across all archived raw copies, while the protocol duplicate count for Modbus is a sequence-level device behavior: the benchmark server answers a committed sequence once and suppresses repeated commits. The archive totals should therefore be read as evidence provenance, not as additional independent benchmark repetitions.

### 3.5 Production decision

The chosen production inspection protocol is **retained custom TCP**:

1. It had the lowest measured mean median RTT (3.665 ms) and mean P95 RTT (7.704 ms) among the six measured transports at 50 Hz.
2. It maintained 100% success in all nine clean 50 Hz runs.
3. It had the fastest of the three measured disconnect recoveries (9.7 ms, one test).
4. It gives the application a straightforward point-to-point job contract with distinct delivery, acceptance, and completion stages.

This is a performance-and-requirements choice, not a claim that TCP supplies application completion semantics by itself. Job identifiers, application acknowledgements, completion evidence, stale-result rejection, and duplicate suppression remain mandatory above TCP. MQTT QoS 1 remains implemented for operator status/commands and as a tested benchmark candidate. Modbus TCP remains an implemented option with a defined sequence/completion handshake, but its register write success is never treated as task completion.

## 4. Requirements traceability

| Requirement | Implementation/evidence |
|---|---|
| Production/inspection workflow and runtime parameters | Gateway orchestrator and ESP32 station firmware; see Milestone 1 design reports |
| Selected production link justified by measured results | TCP selection in section 3.5, using the balanced canonical hardware matrix |
| Job identifiers and acknowledgements | `jid`, `rcpt`, and `ack` across the production link contract |
| Completion distinct from transport success | `res` evidence validation; Modbus sequence handshake plus application result |
| Stale-data and duplicate protection | Pending-job/sequence matching, bounded retries, duplicate suppression, replayed result/query behavior |
| Operator MQTT status/command exchange while retaining HTTP/WebSocket | MQTT bridge and existing browser API; QoS 1 status and command handling |
| Operator MQTT authentication and access control | Loopback Mosquitto username/password accounts, hashed password file, per-user topic ACLs |
| Unauthorized or malformed command rejection and logging | Broker authentication/ACL denials in broker log; `CommandGate` rejections in security log with communication cross-reference |
| Evidence for all tested transports | Canonical manifest, 381 raw CSVs, summaries, and reproducible analyzer under `benchmark_results/` |

## 5. Reproduction and validation

From the repository root:

```powershell
python firmware\tools\provision.py operator-auth
python firmware\tools\provision.py mosquitto-conf --out firmware\build\provision\mosquitto_operator.conf --operator-port 1884 --operator-only
```

Do not overwrite existing operator credentials unless intentional; use `--rotate` only as part of a coordinated broker/gateway credential rotation. The provisioning utility does not print generated passwords.

From `gateway/`, regenerate archive statistics and figures:

```powershell
python -m benchmark.analyze_archive
```

Focused tests:

```powershell
python -m unittest discover -s tests -p "test_mqtt_operator_auth.py" -v
python -m unittest discover -s tests -p "test_benchmark_archive.py" -v
python -m unittest discover -s ..\firmware\tools -p "test_provision.py" -v
```

Validation performed for this report:

- MQTT bridge authentication and missing-password tests passed.
- Provisioning suite: 18 tests passed, with one POSIX-permissions-only test skipped on Windows.
- Archive analyzer tests: 2 passed.
- Isolated Mosquitto integration runs accepted valid gateway/operator accounts, rejected invalid-password and anonymous connections, allowed the assigned command/status topic directions, and denied an operator publish to the gateway-only status topic. They used an alternate port and did not disturb the live broker.
- Python compilation and `git diff --check` passed.
- Full gateway suite: 116 of 117 passed. The remaining pre-existing failure is `test_shipped_config_is_valid`, which expects UDP port 5001 while the working-tree `config/gateway.json` sets 5003. The config was left unchanged because it is a pre-existing local configuration change; align the intended gateway/firmware UDP port before relying on production UDP.

No firmware features were added as part of the report work. The production firmware build and hardware batch were not rerun during this report-generation task; the verified build/flash/batch evidence is documented in the existing technical and message-specification reports.

## 6. Limitations and remaining team-owned submission items

- The canonical benchmark runs the separate echo/benchmark firmware. It is strong transport evidence but is not a production-batch comparison for all four ESP32 B links. TCP is the only production link with the recorded live-batch evidence.
- TCP, UDP, and Modbus production payloads are plaintext; the intended deployment is a trusted local network. ESP32 B MQTT uses TLS-PSK. The operator MQTT listener is local-only and uses broker username/password authentication.
- Disconnect recovery was tested by resetting the PC-side adapter, not by physical Wi-Fi, power, or device failure.
- ESP32 B duplicate history is bounded RAM state; durable recovery after reset depends on the gateway's job state and status query.
- Raw-only supplemental CSVs do not contain all run-summary fields. The analyzer leaves unavailable derived metrics blank rather than inferring them.
- The team must still add actual student names and contribution evidence to `06_Contribution_Table.md`, collect any rubric-required annotated captures, and complete the live oral demonstration. If post-restore batch evidence is required, run and retain a fresh production batch report.

## 7. Project references

- [Setup and benchmark reproduction](./SETUP_AND_BENCHMARK.md)
- [Protocol and message specification](./04_Message_Specification.md)
- [Protocol selection analysis](./05_Protocol_Choice_Analysis.md)
- [Onboarding and known implementation status](./ONBOARDING.md)
- [Benchmark archive and reproducible analysis script](./gateway/benchmark/analyze_archive.py)
- [Canonical real-hardware dataset](./benchmark_results/20261223T021500Z_submission_complete/)
- [Offline benchmark results webpage](./web/benchmark-results.html)
