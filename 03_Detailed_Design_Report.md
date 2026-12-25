# Production Network: Detailed Design Report

This document explains every part of the project: each file, each message field, each configuration key, each design decision and why it was made, and how each requirement is met. Read `02_Technical_Report.md` first for the summary.

---

## 1. Requirement-to-implementation map

| Requirement (assignment) | Where it is implemented | Evidence |
|---|---|---|
| I Production and inspection modes selectable | `web/app.js` controls, `orchestrator._api_start` | Batch lifecycle tests |
| II Batch with unique part IDs, accepted or rejected | `orchestrator._on_part`, `_record_verdict`, `_build_report` | `test_complete_batch_reconciles_with_device_verdicts` |
| III Deterministic rule, assigned at run time, verdict on B | `protocol/rule.py`, `firmware main.cpp` `on_job`/`inspect_task`, `orchestrator._on_job_result` | Device dedupe tests, host test |
| IV Queue with capacity, full policy documented | `core/queue.py`, `orchestrator._on_part` | `test_queue_saturation_blocks_production_without_fault` |
| V Cycle and inspection time at run time | `core/batch.py` `BatchParams`, sent in `cfg` and `cmd RUN` | Batch start tests |
| VI Four states and batch completion | `core/state.py`, `orchestrator._finalize` | Pause, stop, fault tests |
| VII IDs, three events, acks, timeouts, bounded retries | `core/reliability.py`, `links/base.py` tx worker, both firmware files | Silent-device retry test |
| VIII Duplicate suppression | `device_b.py`, firmware `on_job`/`on_cfg`, `ReliableChannel` | `DeviceDedupeTests` |
| IX Disconnect and stale data | `orchestrator._tick`, `_on_link_disconnected`, `_on_res` session check | Disconnect test |
| X MQTT security (Milestone 2) | Not in scope for Milestone 1 | — |
| XI Simple manufacturing model | Counters and timers only | — |

---

## 2. Protocol layer (`gateway/production_gateway/protocol/`)

### `crc.py`
Computes CRC-16/CCITT-FALSE bit by bit. The bit-by-bit method is short and easy to verify, and throughput is not a constraint at these message rates. Module constants include the check input and value so the unit test can verify the implementation at import time.

### `slip.py`
- `encode`: wraps a frame in END bytes and escapes END (0xC0) and ESC (0xDB) inside the payload.
- `SlipDecoder`: a byte-at-a-time state machine. Invalid escape sequences, frames longer than `max_frame`, and an END arriving directly after ESC mark the frame malformed. The decoder discards bytes up to the next END and counts the event. Back-to-back END bytes are flush characters and are ignored.

### `atr.py`
- `encode(test_id, seq, payload)`: validates ranges, packs the 8-byte header with `struct` (big-endian), appends payload and CRC.
- `decode(frame)`: checks minimum length, checks that the declared payload length matches the frame length, and verifies the CRC before returning any payload. Corrupted data is never passed on.
- `MAX_PAYLOAD = 256`: control JSON is small. Benchmark sizes (16, 64, 128) fit.
- `benchmark_payload(seq, length)`: implements `payload[i] = (seq + i) mod 256` for Milestone 2.

### `tcp_framing.py`
- `LengthPrefixDecoder.feed(data)`: appends to an internal buffer and returns every complete frame. A partial frame stays buffered. Declared length above the maximum raises `FrameError`, which closes the connection. Zero length is returned as an empty frame so that the caller logs it.
- `encode(payload)`: prepends the 4-byte big-endian length.

### `messages.py`
- `build(type, **fields)`: creates the envelope with `v` = 1.
- `decode_json(raw)`: rejects empty input, oversized input, invalid UTF-8, invalid JSON, non-object roots, wrong schema versions and missing types. Every rejection raises `MessageError` with a reason, so the diagnostic log explains it.
- Size limit 4096 bytes for TCP and 256 for serial.

### `identifiers.py`
- `format_id` and `parse_id` enforce the `P`, `J`, `C`, `B` prefixes and six digits, and reject zero.
- `MessageIds`: produces `M<tag>-<counter>`. The tag is random per run, so a restarted gateway cannot be confused with its earlier messages by a device that still remembers them.

### `rule.py`
- `evaluate(number, N, K)`: the reference rule `rem = (number + K) mod N`, verdict FAIL when `rem == 0`. The firmware implements the same calculation. Simulators use this module.
- `check_evidence(...)`: checks that a device's returned evidence matches the assigned N and K and that the verdict agrees with the remainder. This is a consistency check. The gateway never produces a verdict.

---

## 3. Core layer (`gateway/production_gateway/core/`)

### `config.py`
- A schema table lists every section and key with its type and range. The loader rejects unknown sections, unknown keys, missing keys, wrong types (including `true` used as an integer), out-of-range values, and examiner parameter names (`target`, `cycle_ms`, `insp_ms`, `N`, `K`).
- Result: frozen dataclasses. Code cannot change configuration at run time.
- Explicit errors name the key, as required by the assignment.

### `state.py`
- `SystemState` enum with the four required states.
- `_ALLOWED` lists every legal transition. `check_transition` raises `InvalidTransition` for anything else. The orchestrator calls it on every state change, so an illegal transition is a programming error that surfaces immediately.

### `queue.py`
- Bounded FIFO. A part occupies a slot until its verdict is recorded. The capacity therefore bounds waiting and in-inspection parts together.
- `next_queued` returns the oldest part that has not been dispatched. Parts already dispatched are skipped.
- `push` raises `QueueFull`; the orchestrator checks `is_full` before pushing, so this exception is a safety net.

### `reliability.py`
- `ReliableChannel` holds pending messages per device. Each message has a stage: SENT (waiting for delivery), DELIVERED (waiting for acceptance) or ACCEPTED (waiting for completion).
- Timers use an injected `now` value, so the logic is deterministic in tests.
- `poll(now)` returns `resend` (same `mid`, bounded retries) or `failed` with reason `NO_DELIVERY`, `NO_ACK` or `NO_COMPLETION`.
- Refusals are removed immediately and reported; they are never retried.
- `adopt` is used on recovery when the device reports that a job is still running.
- `pop_by_context` matches a result by job ID. This is needed when a result arrives under a new message ID after recovery.
- `drop_all` is called on disconnect. Lost pending messages are handled by the resynchronisation logic, not by stale timers.

### `counters.py`
- `IdAllocator` keeps the next number for each prefix. `allocate` writes the file before it returns the value, using a temporary file and an atomic replace. This ordering guarantees that a crash cannot reissue an identifier.

### `batch.py`
- `BatchParams.from_mapping`: every field is required (no defaults). Ranges: target 1 to 10,000; cycle and inspection 50 to 600,000 ms; N at least 1; K from 0 to N minus 1. The 50 ms minimum keeps the cycle above the link timeouts.
- `Part`, `Job` and `Batch` are plain records. `Batch.pid_in_range` rejects parts outside the batch's identifier block.

### `events.py`
- `EventBus.publish` assigns a sequence number and a timestamp, records the event to storage, and delivers it to each WebSocket subscriber. A subscriber whose queue is full loses events. It then re-synchronises from the status snapshot.

---

## 4. Links (`gateway/production_gateway/links/`)

### `base.py`
- `DeviceLink` is the abstract interface: `send_message`, `reset`, `start`, `stop`.
- Each link has one transmit queue and one worker task. Messages leave in order. A slow transport never blocks the orchestrator.
- `_on_hello` establishes the session. A changed session ID disconnects the old session first, so the orchestrator resynchronises.
- `_handle_inbound` rejects messages from a device whose hello has not been accepted.
- Events emitted: `link_connected`, `link_disconnected`, `link_message`, `link_delivered`, `link_tx_failed`.

### `tcp_link.py` (ESP32 B)
- `asyncio.start_server` accepts connections. A second connection replaces the first, and the old one is reported as disconnected.
- The reader loop feeds the length-prefix decoder, decodes each frame, and routes it.
- Oversized frames close the connection, because the stream cannot be resynchronised.
- `_transmit` writes and drains. A closed socket raises `LinkDown`, which the worker reports.

### `serial_link.py` (ESP32 A)
- `ByteStream` abstracts the transport. `PySerialStream` reads in a thread and hands data to asyncio through a thread-safe call. `TcpByteStream` connects to the simulator.
- The run loop reopens the port after failures, with the configured interval.
- Link-level ACK: every valid control frame is acknowledged before it is processed, including duplicates. Invalid frames are never acknowledged.
- Transmit: stop-and-wait per frame, one retry per configured interval, then `LinkDown`.
- Message-level duplicate suppression by `mid` (last 64 messages).
- Disconnect: pending link ACK waiters are released as failed, and the transmit queue is cleared, so stale commands are never sent after a reconnect.

---

## 5. Orchestrator (`gateway/production_gateway/orchestrator.py`)

### 5.1 Why one owner
Each input (device message, timer, operator command) is queued and handled in order. This removes race conditions by construction. Handlers never block on a device: sending only enqueues.

### 5.2 Event dispatch
`run()` waits up to one tick (50 ms) for an event, dispatches it, then runs `_tick()`. Exceptions are caught and logged with a stack trace, so one bad message cannot stop the coordinator.

### 5.3 Parts
`_on_part` validates the identifier and batch range, deduplicates by part ID, applies backpressure, and acknowledges with a message ID. Parts are accepted during Paused and Fault, so that a part already made is not lost; they are refused during closing.

### 5.4 Dispatch and verdicts
- `_pump` sends one job when: Running, no job in flight, batch not closing, configuration applied in this session, and a queued part exists.
- Each job gets a new `jid`. The job's completion deadline is inspection time plus margin.
- `_on_job_result` checks the part ID, then the evidence. Failure leads to an invalid-result fault. Success calls `_record_verdict`.
- `_record_verdict` updates counts, removes the part from the queue, and calls `_after_progress`, which either closes the batch or dispatches the next job.

### 5.5 Refusals
- BUSY: requeue the part and retry after the backoff.
- NOT_CONFIGURED: the device lost its configuration. Resend it, then resume.
- Anything else: Fault `JOB_REFUSED`.

### 5.6 Synchronisation
`_begin_resync(run)` is shared by Start, Resume, and reconnect:
1. Send `cfg` to B if B has no configuration for its current session.
2. If a job is in flight and no completion is pending, send `stat` for it.
3. If `run` is true, send `cmd RUN` to A (with the batch parameters and the next index).
4. `_maybe_finish` completes the sync when every step has answered and both boards are connected. It then sets Running and dispatches the next job.

The next index equals the number of parts recorded. A part that A has produced but not yet delivered is sent again with the same identifier. Because the gateway deduplicates by identifier, this is safe.

### 5.7 Recovery after a job outcome query
- `PASS` or `FAIL`: the result is validated and recorded.
- `IN_PROGRESS`: the job is adopted with a new completion deadline.
- `NONE`: the device has no record, so the job is requeued and dispatched again with a new identifier.

### 5.8 Faults
`_enter_fault` records the fault, clears pending synchronisation, sends PAUSE to A (best effort), and publishes the event. While closing, faults are logged only, because closing already has its own path to completion. `_unresolved_or_fault` routes a job failure to closing when a batch is closing.

### 5.9 Closing and finalising
- `_api_stop` cancels queued parts, sets the closing flag, sends STOP to A, and waits for the job in flight if there is one.
- `_finalize` marks any unresolved job as cancelled, writes the report atomically, resets the batch state, and returns to Idle.
- The report includes: batch ID, status (COMPLETE or STOPPED), target, produced, accepted, rejected, cancelled, the `reconciled` flag, parameters, identifier range, faults, start and finish times, every part's final status, and metrics.

### 5.10 Timers (`_tick`)
- Heartbeat timeout: mark the device disconnected and reset its link.
- Reliability polls: resend or fail.
- Deferred dispatch after a BUSY refusal.
- Metrics publication every second, labelled as application message counts.

### 5.11 Operator API
Start validates parameters first (422), then checks state (409) and device connection (409). Pause and Resume follow the state machine. Stop is refused if no batch is active or if it is already closing. `status` returns a snapshot without changing state.

---

## 6. Storage and events (`storage.py`)
- One writer task consumes a queue, so JSON Lines files are never written concurrently.
- Files: `events.jsonl` (operator events), `comm.jsonl` (every application message in and out, with its ID), `serial_raw.jsonl` (raw SLIP frames as hex, plus decoded serial messages), `diag.jsonl` (rejections, retries, disconnects), `batches/*.json` (reports).
- `drain()` waits for the queue to empty. The writer marks each item done; without this, `drain` would wait forever.

---

## 7. Web interface (`gateway/production_gateway/web/api.py` and `web/`)

### 7.1 Server
FastAPI application with lifespan hooks that start the storage writer, the orchestrator, and the device links. Request bodies use Pydantic models, so FastAPI itself validates types and ranges before the orchestrator is involved.

### 7.2 Endpoints
| Method | Path | Notes |
|---|---|---|
| GET | `/api/health` | Liveness and last event sequence |
| GET | `/api/status` | Snapshot. No state change. |
| GET | `/api/config` | Configuration without the serial port name |
| POST | `/api/batch/start` | 202 accepted, 409 conflict, 422 invalid |
| POST | `/api/batch/pause`, `/resume`, `/stop` | 202, or 409 if not allowed |
| GET | `/api/batches`, `/api/batches/{id}` | Stored reports; identifier format is checked |
| WS | `/ws` | First message is the snapshot; then every event |

Commands use POST. No GET changes production state.

### 7.3 Operator page (`web/`)
- `index.html`: panels for batch parameters, system state, production line, communication and event log.
- `app.js`: connects to the WebSocket and draws from events only. A part moves to the inspection station on `job.accepted`, and changes colour only on `job.completed`. The page keeps a server address in local storage, so the same page can drive a gateway on another PC (Configuration B).
- `style.css`: dark industrial theme. Parts use CSS transitions.
- The page never simulates production. When the connection drops, it shows `offline` and reconnects every two seconds.

---

## 8. Entry point (`main.py`)
- `build_system` creates storage, counters, the bus, the orchestrator, and both links. The orchestrator receives the link dictionary and fills it in after creation, so links can post events from the start.
- The serial link factory depends on the mode: real port for `pyserial`, a TCP connection for `tcp-sim`.
- Relative paths in the configuration resolve against the project root.
- Configuration errors print `CONFIGURATION ERROR:` and exit with code 2.

---

## 9. Devices

### 9.1 Shared C++ primitives (`firmware/components/common/include/common.h`)
Header-only, C++17, no heap allocation. The same algorithms as the Python protocol layer:
- CRC-16/CCITT-FALSE, verified against the check value.
- `SlipDecoder`: fixed 512-byte buffer. `push()` returns 1 for a frame, -1 for a discarded frame, 0 otherwise.
- `atr_encode` and `atr_decode`: decode validates length and CRC before exposing any payload.
- `parse_part_number` and `evaluate`: the same rule as `rule.py`.
- `host_test.cpp` runs the same checks on a PC with g++.

### 9.2 ESP32 B (`legacy/esp32_b_inspection/main/main.cpp`)
- **Wi-Fi:** station mode with automatic reconnect. The network task waits for an IP address before connecting to the gateway.
- **TCP client:** connects to the configured gateway address. Parses the length-prefixed stream with a 4096-byte buffer. Oversized declared length closes the connection. Zero-length frames are rejected.
- **Messages:** every command gets `rcpt`, then `ack`, then the result. Configuration (`cfg`) is refused while busy. A job is refused with `NOT_CONFIGURED`, `BUSY`, `BAD_PID`, or `IDCONFLICT`.
- **Duplicate suppression:** a table of 32 entries holds each job's identifier, part identifier, message ID, state and verdict. A duplicate with the same content replays the stored result. A duplicate with different content is an identifier conflict.
- **Inspection:** a separate FreeRTOS task waits for the configured time, evaluates the rule, updates the table, and sends the result. The network task is never blocked.
- **Heartbeat:** every second, with state and the job in progress.
- **Synchronisation:** a single mutex protects the socket. A second mutex protects configuration, the table and the busy flag.

### 9.3 ESP32 A (`legacy/esp32_a_production/main/main.cpp`)
- **UART:** UART0 at 115200 baud through the USB-UART bridge. Logging is disabled (`esp_log_level_set` and `CONFIG_ESP_CONSOLE_NONE`), because any log text would corrupt the protocol.
- **RX task:** reads bytes, decodes SLIP, validates ATR, sends link ACKs at once, and routes JSON. Link ACKs go to a queue for the transmitter. Commands and application acknowledgements go to their own queues.
- **Transmit:** one frame at a time under a mutex. Waits for the matching link ACK for 200 ms and retries up to three times.
- **Control task:** applies RUN, PAUSE and STOP under the state mutex, then sends `ack` and `res`. The RX task never waits on the transmitter, which avoids a deadlock between receiving link ACKs and sending.
- **Production task:** waits one cycle, creates the part, sends it, and waits for the matching acknowledgement. On QUEUE_FULL it holds the same part and retries every 250 ms. After five failures it pauses with a communication fault.
- **Heartbeat task:** sends `hello` and `hb` every second. Repeating `hello` lets the gateway connect even if it started after the board.
- **Deduplication:** the last 16 message IDs from the gateway.

---

## 10. Simulators (`gateway/tools/simulators/`)
These stand in for the boards during development and tests. They follow the firmware behaviour closely:
- `device_b.py`: the TCP client with the same reply sequence and duplicate table. Fault-injection knobs: `drop_rcpt`, `drop_ack`, `drop_all` (silently drop the next replies), `inspect_scale`.
- `device_a.py`: the production station over a byte stream. Implements link ACKs, deduplication, QUEUE_FULL hold and RUN/PAUSE/STOP.
- `run_sim.py`: command-line runner. Simulators are for development only, not part of the deployed gateway.

---

## 11. Tests (`gateway/tests/`)
| File | What it proves |
|---|---|
| `test_protocol.py` | CRC check value; SLIP special bytes, partial feed, invalid escapes, oversize; ATR big-endian header, CRC enforcement; TCP framing partial, multiple, oversize, zero length; envelope rejection; identifier formats; message ID uniqueness; rule and evidence consistency |
| `test_core.py` | Legal and illegal transitions; queue capacity and ordering; reliability timeouts, retries, refusals, completion timeout, disconnect; configuration rejection messages; batch parameter rules; counter persistence across restarts |
| `test_e2e.py` | Complete batch with per-part verdicts checked against the rule; report written to disk; invalid parameters rejected without device traffic; pause stops production and resume completes; queue saturation blocks without fault; fast inspection keeps queue short; silent device retried without double execution; inspection timeout leads to fault, then stop closes the batch; disconnect pauses and resumes automatically; stop cancels queued parts; duplicate job executed once with replay; identifier conflict detected |
| `helpers.py` | Builds the whole system in-process over real sockets with a temporary storage directory |

---

## 12. Design decisions and alternatives

| Decision | Chosen | Alternative considered | Reason |
|---|---|---|---|
| Serial framing | SLIP | HDLC, COBS | Specified by the assignment; simple; well documented |
| CRC | CRC-16/CCITT-FALSE | CRC-16/XMODEM, CRC-32 | Common CCITT variant with a verifiable check value; 16 bits fit the ATR format |
| Gateway language | Python asyncio | C#, Node.js | Assignment preference; asyncio suits the event model |
| Web framework | FastAPI | Flask | Assignment preference; native WebSocket and validation |
| Message format | JSON | Binary | Readable in Wireshark; message size is not a constraint at this rate |
| Concurrency | Single event loop, one owner | Locks around shared state | No race conditions by construction; easier to reason about |
| Persistence | JSON Lines, single writer | Database | Assignment asks for JSON; no concurrent writers |
| Serial reliability | Stop-and-wait per frame | Sliding window | Low rate; simpler; correct under loss |
| Full queue | Block production | Fault | Assignment requirement; not an error condition |
| Part identifiers | Block allocated by gateway, sequential on device | Device-generated with NVS | Keeps identifiers unique across restarts without flash storage on the device; documented deviation |
| Message IDs | Random session tag plus counter | Counter only | Prevents confusion with messages from an earlier run |
| Refused job other than BUSY | Fault | Mark rejected | No inspection took place, so no verdict exists; recording one would be false |
| Stop with job in flight | Let it finish | Cancel immediately | The device may already have inspected the part; cancelling would lose a real result |
| Re-dispatch after NONE | New job identifier | Same identifier | Simpler; the device has no record, so either is safe |

---

## 13. Known limitations and future work
- Device duplicate table is RAM only (32 entries). Reboots rely on the gateway's outcome query.
- TLS-PSK is used for the ESP32 MQTT connection; TCP and Modbus production links are not encrypted or authenticated. The local network and broker access controls remain part of the deployment trust boundary.
- Stop-and-wait serial throughput is limited by the link timeout; acceptable for this process rate.
- The bit-by-bit CRC is not optimised; the Milestone 2 transport benchmarks do not measure maximum CRC throughput.
- The ESP-IDF v6.1 production firmware build and application-only restore to ESP32 B have been verified. The app image was hash-verified, NVS was preserved, and both boards connected to the gateway afterward (see the technical report, section 8.2).
