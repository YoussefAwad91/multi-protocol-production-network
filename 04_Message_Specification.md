# 04. Message Specification (Milestone 2)

Status: implemented for bench and production transport selection. Unified
production firmware was built with ESP-IDF v6.1 and flashed to ESP32 A on COM4
and ESP32 B on COM9. Both boards connected to the gateway; live batch B000048
completed with 3 produced, 2 accepted, 1 rejected, and `reconciled: true`.
The complete real-hardware benchmark matrix has also finished: 381 runs across
six protocols, with fault and configured disconnect tests; see
`05_Protocol_Choice_Analysis.md`. After benchmark acquisition, the production
application was flashed to ESP32 B on COM9 without rewriting NVS; the image
hash was verified and both boards subsequently reconnected to the gateway.
The benchmark firmware implements all benchmark endpoints
(`firmware/esp32_bench/main/bench_responder.cpp`). Production ESP32 B uses the
same application message contract over TCP, UDP, MQTT/TLS-PSK, or Modbus TCP.
The production Modbus register map is separate from the benchmark ATR map.

## 1. Benchmark Application Test Record (ATR)

Big-endian. Used identically on TCP, UDP, USB serial, MQTT and Modbus (the Modbus carrier is described in section 4).

| Field | Bytes | Meaning |
|---|---|---|
| test_id | 2 | Identifies the benchmark run (wraps at 0xFFFE) |
| seq | 4 | Message number, starts at 0 |
| payload_len | 2 | 16, 64 or 128 |
| payload | payload_len | `payload[i] = (seq + i) mod 256` |
| crc16 | 2 | CRC-16/CCITT-FALSE over header and payload |

Frame lengths: 26, 74 and 138 bytes. The CRC detects accidental corruption only. It is not security.

On the ESP32 B TCP echo, bytes are returned as received, with no extra framing. The harness therefore splits the stream back into records using the header and `payload_len`. The UDP echo returns one ATR per datagram.

## 2. Event model (Requirement VII)

| Event | Meaning | Where it is observed |
|---|---|---|
| Delivery | The frame reached the receiving end at the transport level | TCP/UDP receive; MQTT PUBACK (QoS 1 only); Modbus FC16 success. **Not completion** |
| Acceptance | The receiver checked the frame (header, length, CRC) and accepted it | Receiver-side check (ESP32 B for production) |
| Completion | The response that carries the same test_id and seq was received and validated | PC harness (benchmark) and gateway (production) |

The benchmark counts a message as successful only at **Completion**: a valid response with matching test_id and seq within the deadline.

## 3. MQTT topics (QoS 0 and QoS 1)

The benchmark and ESP32 B production client use the Mosquitto TLS-PSK listener
on port 8883. The separate operator bridge uses a loopback-only listener on
port 1884 with username/password authentication and per-user topic ACLs in the
double-click demo setup, avoiding the existing Windows Mosquitto service on
1883. Run `python firmware/tools/provision.py operator-auth` to create the
local accounts; passwords remain in the git-ignored `secrets/` directory.
`Start-LiveDemo.ps1` loads the bridge password from the generated environment
file. Broker login and ACL denials are written to
`runtime/mosquitto_operator.log`.

| Topic | Direction | Payload | QoS | Retained | Use |
|---|---|---|---|---|---|
| `mct431/bench/req` | PC to ESP32 B | ATR frame (binary) | 0 or 1 | no | Benchmark request |
| `mct431/bench/rsp` | ESP32 B to PC | ATR frame echoed by the device application | 0 or 1 | no | Benchmark response (RTT stops here) |
| `mct431/op/cmd/` (prefix) | Operator to gateway | JSON: `{"client_id": "...", "cmd_id": "...", "op": "start\|pause\|resume\|stop\|status", "params": {...}}` | 1 | no | Operator command. Gateway `CommandGate` admits or rejects each one |
| `mct431/op/status` | Gateway to operator | JSON state snapshot | 1 | yes | Operator status view |

Rules:
- The response timer stops when the receiving application publishes `mct431/bench/rsp`, not when the broker acknowledges the publish.
- Only the authenticated `operator-1` broker account may publish under `mct431/op/cmd/#`; only the authenticated gateway account may subscribe there or publish `mct431/op/status`. Application-level commands must also match the configured command prefix and pass `CommandGate` validation. Unauthorised, malformed, and replayed commands are rejected and logged to `runtime/security.jsonl`, with a cross-reference in `runtime/comm.jsonl`.
- The MQTT payload `client_id` is validation metadata only; it is not used as proof of identity. Broker credentials and ACLs provide authentication and topic authorization.
- The ESP32 must subscribe to `mct431/bench/req` and publish to `mct431/bench/rsp` with the same QoS as the test. The benchmark responder does this, replying at the QoS of each request.
- Board B connects to `mqtts://<gateway>:8883` with TLS-PSK. The identity and key come from NVS (`station/psk_id`, `station/psk_key`).

## 4. Benchmark Modbus TCP register map

For the benchmark only: holding registers, unit ID 1, port 5502 by default in
`config/benchmark.json`. Constants live in `gateway/benchmark/modbus_map.py`;
the benchmark ESP32 B server uses the same addresses (`bench_regs.h`).

| Address (hex) | Words | Name | Written by | Meaning |
|---|---|---|---|---|
| 0x0000 | 1 | CMD_SEQ | Gateway (FC06) | Handshake word for the request. Non-zero. 0 = idle. Writing it **commits** the request |
| 0x0001 | 1 | CMD_LEN | Gateway (FC16) | Frame length in bytes (26, 74 or 138) |
| 0x0002 to 0x0046 | 69 | CMD_DATA | Gateway (FC16) | Request frame, big-endian words, zero-padded to 138 bytes |
| 0x0050 | 1 | RSP_SEQ | ESP32 B (last) | Completion marker: equals the committed CMD_SEQ |
| 0x0051 | 1 | RSP_LEN | ESP32 B | Echoed frame length |
| 0x0052 to 0x0096 | 69 | RSP_DATA | ESP32 B | Response frame |

Handshake:
1. Gateway writes CMD_LEN and CMD_DATA in one FC16 write (70 words). **Success = delivery only.**
2. Gateway writes CMD_SEQ = `seq_to_word(seq)` (FC06). This commits the request.
3. ESP32 B copies the request, writes RSP_LEN and RSP_DATA, then writes RSP_SEQ last.
4. Gateway polls the response block (FC03, 71 words from 0x0050). Completion is `RSP_SEQ == pending word`. Any other value is stale and ignored.

`seq_to_word(seq) = (seq mod 65535) + 1`, so the word is never 0 and is unique within a run.

Duplicates: the device answers each committed CMD_SEQ once. A duplicated commit is therefore suppressed on the device, so the benchmark tally for Modbus duplicates is 0 by design. This is the expected result for requirement VIII, not a missing measurement.

## 5. Production link (ESP32 B to gateway)

ESP32 B is a unified firmware image. `station/transport` in NVS selects TCP,
UDP, MQTT, or Modbus TCP. The HMI can change this while the production line is
idle: the board writes the new NVS value, sends a confirmation over its current
link, then reboots; the gateway replaces its B link and saves the matching
`network.b_transport` in `config/gateway.json`. A normal protocol change does
not require reflashing the application or NVS.

| Transport | Board side | Gateway side | Completion |
|---|---|---|---|
| TCP | Length-prefixed JSON on `GATEWAY_HOST:GATEWAY_PORT` | TCP server on `network.tcp_port` | `res.t/verdict` or `res.applied` |
| UDP | One JSON envelope per datagram to the gateway host and UDP port | UDP listener on `network.udp_port` | Application `rcpt`, `ack`, and `res` |
| MQTT | TLS-PSK subscription/publish with topics below | Plain loopback MQTT broker on `mqtt_port` | Application `res` plus MQTT QoS 1 |
| Modbus TCP | JSON envelope transferred through the production register map below | Modbus client connects to ESP32 B at `network.modbus_host:network.modbus_port` | Matching RSP_SEQ and application `res` |

Production MQTT topics:

| Topic | Direction | Payload |
|---|---|---|
| `mct431/production/b/cmd` | Gateway to ESP32 B | `cfg`, `job`, `stat`, or `transport` JSON |
| `mct431/production/b/rsp` | ESP32 B to gateway | `hello`, `hb`, `rcpt`, `ack`, or `res` JSON |

Job IDs, acknowledgements and completion evidence use the same JSON contract for
all four production transports.

### Production Modbus TCP register map

The production map carries up to 512 bytes of JSON. It is implemented in
`firmware/esp32_production/main/production_modbus.h` and
`gateway/production_gateway/protocol/production_modbus_map.py`; it is distinct
from the 138-byte benchmark ATR map in section 4. Unit ID defaults to 1 and the
ESP32 B server port defaults to 5502.

| Address | Name | Meaning |
|---|---|---|
| `0x0000` | CMD_SEQ | Non-zero commit word, written last by the gateway |
| `0x0001` | CMD_LEN | Application JSON length in bytes |
| `0x0002..0x0101` | CMD_DATA | Command JSON, up to 512 bytes |
| `0x0102` | RSP_SEQ | Response commit marker, written last by ESP32 B |
| `0x0103` | RSP_LEN | Response JSON length in bytes |
| `0x0104..0x0203` | RSP_DATA | Application response JSON, up to 512 bytes |

The gateway writes data in FC16-sized chunks, writes CMD_LEN, then commits with
CMD_SEQ. ESP32 B processes the message and updates the response block; the
gateway polls RSP_SEQ and reads the response only when it matches the pending
sequence. A successful Modbus write is delivery, not application completion.

When selecting Modbus in the HMI, enter ESP32 B's reachable address as
`network.modbus_host`.

Only the ESP32 B MQTT production transport uses TLS-PSK at the transport layer.
TCP, UDP, and Modbus TCP carry plaintext production JSON and should remain on
the trusted production LAN. The operator MQTT channel has a separate
username/password-authenticated, loopback-only broker listener; these accounts
do not change the ESP32 TLS-PSK configuration.

## 6. Board configuration (NVS)

Written by `firmware/tools/provision.py` (`nvs-csv`) and read by `firmware/esp32_production/main/main.cpp`. The benchmark image reads only `psk_id` and `psk_key`.

| Key | Values | Board | Meaning |
|---|---|---|---|
| `station/role` | A, B | both | Selects the station code. A missing or invalid role halts the board |
| `station/transport` | tcp, udp, mqtt, modbus | B only (required) | Runtime production transport; read during ESP32 B boot |
| `station/psk_id` | identity | both | TLS-PSK identity, also used as the MQTT username |
| `station/psk_key` | hex string | both | TLS-PSK key. Never logged |

Production endpoints on board B (Kconfig defaults): TCP 5000, UDP 5001,
Modbus TCP 5502 (unit 1), MQTT `mqtts://192.168.137.1:8883`. Benchmark
endpoints are separate: TCP 5101, UDP 5102, Modbus TCP 5502, MQTT
`mqtts://192.168.137.1:8883`.
