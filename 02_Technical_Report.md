# Production Network: Technical Report

**Project:** Multi-Protocol Production and Inspection Network
**Scope:** Milestone 1 (working application). Milestone 2 status, including the benchmark firmware and production transports on ESP32 B, is in section 9.1. The Milestone 2 protocols are specified in `04_Message_Specification.md`.
**Companion documents:** `01_Requirements_and_Running.md` (how to run), `03_Detailed_Design_Report.md` (every module and decision explained).

---

## 1. Summary

The system is a miniature industrial network with four parts: ESP32 A (production station, USB serial), ESP32 B (inspection station, Wi-Fi TCP), a Python gateway that coordinates both boards, and a browser operator interface. The gateway is the single owner of system state. The devices are kept simple on purpose, so that communication, acknowledgements, duplicate suppression, faults and recovery are the main work.

Key results:
- Production and inspection run end to end. Every verdict is computed on ESP32 B and checked by the gateway for consistency. The gateway never computes a verdict for production.
- The communication layer provides three distinct events per command: delivery, acceptance and completion.
- Duplicate commands and jobs never execute twice on the device.
- Heartbeat loss, disconnects, inspection timeouts and communication failures are detected and produce defined states (Paused or Fault).

## 2. Architecture

```mermaid
flowchart LR
    OP[Operator browser] -->|HTTP commands| GW[Gateway Python asyncio]
    GW -->|WebSocket events| OP
    GW -->|USB serial SLIP and ATR| EA[ESP32 A production]
    GW -->|TCP length prefixed JSON| EB[ESP32 B inspection]
    EB -->|Wi-Fi same network| GW
```

Gateway layers (one direction of dependency only):

| Layer | Modules | Responsibility |
|---|---|---|
| Protocol | crc, slip, atr, tcp_framing, messages, identifiers, rule | Bytes to messages and back. No state. |
| Links | base, serial_link, tcp_link | One transport per device. Emit events; never decide. |
| Core | state, queue, reliability, counters, batch, config, events | Pure logic and data. Testable without sockets. |
| Orchestrator | orchestrator | The only component that changes system state. |
| Edge | storage, web.api, main | Persistence, operator API, process wiring. |

The orchestrator processes one event at a time from a single queue. Therefore no locks protect the state, and no handler waits on a device.

## 3. Protocol decisions

### 3.1 Serial link (ESP32 A)
- **Framing: SLIP (RFC 1055).** It delimits frames on a byte stream. SLIP gives no integrity and no reliability; those come from the layers above.
- **Record: ATR**, as specified: test_id (2), seq (4), payload_len (2), payload, CRC-16 (2), all big-endian.
- **Integrity: CRC-16/CCITT-FALSE** (polynomial 0x1021, initial 0xFFFF, no reflection, final XOR 0x0000). Check value for `"123456789"` is `0x29B1`. The CRC covers header and payload. It detects accidental corruption only and is not authentication.
- **Channel identifiers:** test_id `0x0000` carries JSON control messages. test_id `0xFFFF` is a link-level acknowledgement with the acknowledged sequence number. Benchmark runs in Milestone 2 use other test_id values.
- **Link reliability:** stop-and-wait per frame. A valid frame is always acknowledged, including duplicates. The sender retransmits after 200 ms, up to 3 times.

### 3.2 TCP link (ESP32 B)
- **Framing:** 4-byte big-endian length, then UTF-8 JSON. Maximum frame 4096 bytes. The receiver buffers partial frames and handles several frames per read.
- **Zero-length frame:** rejected and logged; the connection stays open.
- **Oversized declared length:** the stream cannot be resynchronised, so the connection is closed.
- **Malformed JSON or unknown schema:** the frame is discarded and logged.
- **Roles:** gateway is the TCP server. ESP32 B is the client and reconnects after 1 s.

### 3.3 Message envelope (common to both links)

| Field | Meaning |
|---|---|
| `v` | Schema version (1). Mismatches are rejected. |
| `t` | Message type |
| `mid` | Message ID for one message. Retransmissions reuse it. |
| `ses` | Device session (boot identifier). Used for freshness. |
| `cid`, `jid`, `pid` | Command, job and part identifiers where relevant |
| `ref` | The `mid` being answered |

Message types: `hello`, `hb` (heartbeat), `part` (A to gateway), `cmd` (RUN, PAUSE, STOP), `cfg` (N, K, inspection time), `job`, `stat` (outcome query), `rcpt` (delivery), `ack` (acceptance), `res` (completion).

### 3.4 Identifiers
- Business identifiers: `P000001` (part), `J000001` (job), `C000001` (command), `B000001` (batch). Six digits give up to 999,999 per namespace.
- Counters are stored in `runtime/state/counters.json` and written before each identifier is issued. Restarts never reuse an identifier.
- Message IDs: `M<4-hex session tag>-<counter>`. The session tag is random per gateway start.

## 4. Three-event model and retries

Every command or job produces three distinct events. None is implied by another, except that completion implies that the earlier events happened.

| Event | Meaning | TCP evidence | Serial evidence |
|---|---|---|---|
| Delivery | Bytes arrived intact | `rcpt` message | Link ACK frame |
| Acceptance | Parsed, valid, agreed to act | `ack` with `ok` true | `ack` with `ok` true |
| Completion | Work finished with its result | `res` with verdict or applied flag | `res` |

Per-message state machine (gateway):

```mermaid
stateDiagram-v2
    [*] --> Sent
    Sent --> Delivered : delivery evidence
    Sent --> Sent : timeout and retry left
    Sent --> FailedNoDelivery : retries exhausted
    Delivered --> Accepted : ack ok
    Delivered --> Delivered : timeout and retry left
    Delivered --> FailedNoAck : retries exhausted
    Delivered --> Refused : ack refused
    Accepted --> Completed : res received
    Accepted --> FailedNoCompletion : completion deadline passed
    Completed --> [*]
    Refused --> [*]
    FailedNoDelivery --> [*]
    FailedNoAck --> [*]
    FailedNoCompletion --> [*]
```

A refusal is a confirmed answer and is never retried. Its meaning depends on the reason: BUSY means the job is requeued; NOT_CONFIGURED means the configuration is resent; any other refusal raises a Fault. Job completion is validated: the verdict must match the evidence returned (numerator, N, K and remainder). A result that does not match raises a Fault.

Sequence of one inspection job:

```mermaid
sequenceDiagram
    participant G as Gateway
    participant B as ESP32 B
    G->>B: job jid pid mid
    B-->>G: rcpt ref mid
    B-->>G: ack ok ref mid
    Note over B: inspection time elapses, verdict computed locally
    B-->>G: res ref mid verdict and evidence
    G->>G: validate evidence, record verdict, dispatch next part
```

Retransmission after a lost reply reuses the same `mid`. ESP32 B recognises the `jid`, replies `DUPLICATE`, and replays the stored result without executing the inspection again.

## 5. System state machine

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Running : valid start and both boards connected
    Running --> Paused : operator pause
    Running --> Paused : device disconnect
    Paused --> Running : operator resume
    Paused --> Running : automatic resume after reconnect and resync
    Running --> Fault : communication failure or invalid result
    Running --> Fault : inspection timeout
    Paused --> Fault : communication failure
    Fault --> Running : operator resume after resync
    Running --> Idle : batch complete
    Running --> Idle : stop closed
    Paused --> Idle : stop closed
    Fault --> Idle : stop closed
```

Stop policy: queued parts are cancelled immediately. A job already on ESP32 B is allowed to finish, and its result is recorded. If ESP32 B disconnects during closing, the job is recorded as unresolved and counted as cancelled. The batch then closes.

Pause policy: production stops at once. The inspection in progress finishes. No new job is dispatched. Queued parts remain.

Batch completion: target parts produced, every part has a PASS or FAIL verdict, and no job is in progress. The report reconciles accepted + rejected + cancelled = produced.

## 6. Queue and backpressure
- Capacity is configured (default 5). A part occupies a slot from production until its verdict.
- Full queue policy: **block production**. The gateway replies `QUEUE_FULL` to a part. ESP32 A keeps the same part and retries every 250 ms. The next part is not generated until the current one is accepted.
- A full queue does not raise a Fault.
- FIFO order is preserved. Parts are never dropped.

## 7. Fault and recovery policy

| Condition | Response |
|---|---|
| Device disconnect or heartbeat timeout (3 s) | Pause. On reconnect: resend configuration if the device lost it, query the outcome of any job in flight, then resume automatically. |
| Operator pause | Stay paused across reconnects until operator resume. |
| Inspection completion timeout | Fault `INSPECTION_TIMEOUT`. The job's outcome is queried on resume. |
| Delivery or acknowledgement failure after retries | Fault `COMM_FAILURE` |
| Invalid or inconsistent verdict | Fault `INVALID_RESULT` |
| Refused job other than BUSY | Fault `JOB_REFUSED` |
| Configuration or command refused | Fault `CFG_REJECTED` or `CMD_REJECTED` |
| Stale result (old session or no matching job) | Counted and logged. Never accepted as new. |
| Duplicate result | Ignored and counted |
| Malformed frame, CRC error | Dropped and logged. The sender's retry recovers it. |

## 8. Verification

### 8.1 What was run
| Suite | Result |
|---|---|
| Protocol and core unit tests (`tests.test_protocol`, `tests.test_core`) | 46 of 46 pass |
| Full gateway suite (`gateway/tests`, unittest discover, run 2026-12-23) | 104 of 104 pass |
| Provisioning tests (`firmware/tools/test_provision.py`) | 13 of 13 pass, including the transport rules for board B (`--transport`) and the removed `--mode` option |
| Host C++ tests (`bench_regs_test`, `host_test`, `role_test`) | All pass |
| Shared C++ protocol primitives on the host (`host_test.cpp`) | All checks pass |
| ESP-IDF production firmware build | Succeeded with ESP-IDF v6.1 after a clean reconfigure |
| Hardware benchmark | 381 of 381 real-hardware runs completed; see `05_Protocol_Choice_Analysis.md` |

Defects found and fixed during verification:
1. Serial link acknowledgements were not SLIP-encoded.
2. Simulated ESP32 B omitted the schema version field.
3. Part acknowledgements lacked a message ID. ESP32 A's duplicate filter then discarded later acknowledgements, and production stalled.
4. Diagnostic logging had a keyword collision, so the Fault path raised an exception before it reached Fault.
5. Storage writes never signalled completion, so the drain call hung.
6. A test used a cycle time below the validated minimum.

### 8.2 Remaining submission evidence
- Annotated Wireshark captures and serial logs must still be saved with the submission.
- The live HMI demonstration and individual oral explanations remain team tasks.
- `06_Contribution_Table.md` still needs the actual student names and task evidence.
- ESP32 B was restored by app-only flash on COM9 after the CP210x device
  recovered. Esptool hash-verified the application image; NVS was preserved.
  The production gateway then reported both A and B connected and heartbeating
  in Idle state. No new batch was started during this final verification.

## 9. Milestone 2 implementation and evidence

### 9.1 Benchmark firmware and production transports

The benchmark firmware was built and exercised on the physical rig. The
complete dataset contains 381 runs, with all planned matrix and configured
disconnect cases completed. Its raw data, manifest, logs and plots are stored
in `benchmark_results/20261223T021500Z_submission_complete/`.

- **Separate image** in `firmware/esp32_bench/`. It never reads role or transport, so no production code is in it.
- **Production board B** (`firmware/esp32_production/`) selects its TCP, MQTT or Modbus link from NVS. The ESP-IDF v6.1 production build succeeds. The recorded live production batch used TCP; the hardware benchmark exercises the separate echo image, not production-batch semantics for every link.
- **Serves:** TCP echo (port 5101), UDP echo (port 5102), an MQTT responder (`mct431/bench/req` to `mct431/bench/rsp`, TLS-PSK to port 8883), and a Modbus TCP server (port 5502, unit 1, register map in `04_Message_Specification.md`, section 4).
- **Modbus register logic** (`bench_regs.h`) passes the host tests (7/7).
- **Hardware restore:** ESP-B was app-flashed with the production image on COM9. Esptool hash verification succeeded, NVS was preserved, and both boards subsequently connected to the production gateway.
- **Open limits:** disconnect recovery is a PC-side adapter test rather than physical Wi-Fi or power loss. TCP and Modbus benchmark servers handle one client at a time.

### 9.2 Design notes
- The orchestrator uses transport-independent link interfaces and events. TCP,
  MQTT and Modbus are implemented as separate production link classes.
- For Modbus, a successful register write is delivery only; completion is
  established from the response sequence marker.
- MQTT operator commands use the authenticated loopback broker account and
  topic ACLs before they are routed through `CommandGate`; broker and
  application-level rejections are logged separately.
- The benchmark harness uses the ATR record over TCP, UDP, USB serial, MQTT and
  Modbus. Its real-hardware findings and limits are in section 05.

## 10. Known limitations
- Duplicate-suppression records on ESP32 B are in RAM (last 32 identifiers). They do not survive a reboot. The gateway's job table and the stat query cover that case.
- The gateway allocates a block of part identifiers at batch start, and ESP32 A numbers parts sequentially within it. This keeps identifiers unique across restarts, at the cost of a small deviation from "the device assigns the identifier".
- Authentication and encryption are not part of Milestone 1.
- Inspection rule parameters are validated on the gateway for consistency only. Their authenticity depends on the trusted local network.
