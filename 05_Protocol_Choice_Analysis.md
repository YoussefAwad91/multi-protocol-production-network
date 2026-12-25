# 05. Protocol Choice Analysis (Milestone 2, Part 1 and Part 5)

**Status: benchmark matrix complete on real hardware.** The canonical
submission dataset contains 381 completed runs, 381 corresponding raw CSVs,
and 9 plots in `benchmark_results/20261223T021500Z_submission_complete/`.
Its manifest records source-run provenance; the earlier partial acquisition
folders are retained unchanged and are not the canonical dataset.

ESP32 B uses one unified firmware and reads `station/transport` from NVS. TCP,
MQTT and Modbus production links are implemented. The final choice must be
based only on the real hardware benchmark results.

## 1. Question

Which protocol carries the production inspection link: Modbus TCP, MQTT QoS 1, or retained custom TCP?

## 2. Criteria

| Criterion | Source of evidence | Why it matters |
|---|---|---|
| Delivery success under omit, duplicate, corrupt | `summary.csv` `success_rate`, `err_*` | Requirements VII and VIII |
| Completion, not transport success | Protocol design (section 4 of 04_Message_Specification.md) | Modbus FC16 success is not completion |
| RTT median and p95 | `rtt_median_ms`, `rtt_p95_ms` | Cycle timing (Requirement V) |
| Jitter | `jitter_ms` | Stability |
| Goodput | `goodput_Bps` | Throughput |
| Recovery after disconnect | `recovery_s` | Requirement IX |
| Security support | Mosquitto TLS-PSK; Modbus has no built-in security | Requirement X |
| ESP32 implementation effort | Firmware size and review | Maintainability |

## 3. Results

The following are arithmetic means of the nine fault-free 50 Hz runs for each
protocol (three payload sizes by three repetitions). Goodput is in bytes per
second.

| Protocol | Payloads (bytes) | Success (%) | RTT median (ms) | RTT p95 (ms) | Jitter (ms) | Goodput (B/s) | Disconnect recovery (s) |
|---|---|---:|---:|---:|---:|---:|---:|
| TCP | 16/64/128 | 100.0 | 3.6650 | 7.7038 | 1.5615 | 3336.3 | 0.0097 |
| UDP | 16/64/128 | 100.0 | 5.4000 | 28.5473 | 12.9631 | 3393.8 | Not tested |
| USB serial | 16/64/128 | 100.0 | 29.7322 | 30.5898 | 0.7260 | 2017.6 | Not tested |
| MQTT QoS 0 | 16/64/128 | 100.0 | 12.2288 | 38.4490 | 12.6510 | 2919.3 | Not tested |
| MQTT QoS 1 | 16/64/128 | 100.0 | 17.9906 | 31.3251 | 7.2711 | 2867.9 | 1.1160 |
| Modbus TCP | 16/64/128 | 100.0 | 25.9609 | 56.8963 | 18.0173 | 2904.2 | 0.0324 |

TCP, UDP, MQTT QoS 0, MQTT QoS 1 and Modbus TCP each have 72 matrix runs; TCP,
MQTT QoS 1 and Modbus TCP each have one additional disconnect run. USB serial
has 18 fault-free runs. All six protocols completed every fault-free 50 Hz run.

Mean success rate across the 18 runs for each injected fault type (three
payloads, two rates, three repetitions):

| Protocol | Omit (%) | Duplicate (%) | Corrupt (%) |
|---|---:|---:|---:|
| TCP | 95.000 | 100.000 | 95.000 |
| UDP | 95.000 | 100.000 | 95.000 |
| MQTT QoS 0 | 95.000 | 100.000 | 95.000 |
| MQTT QoS 1 | 95.000 | 99.989 | 95.000 |
| Modbus TCP | 94.989 | 100.000 | 95.000 |

Modbus duplicate commits are suppressed by the device, so `err_duplicate`
remains zero by design. One Modbus transport reset during an omit run was
logged and counted as missing; the matrix continued and completed. Disconnect
recovery is a PC-side adapter disconnect/reopen test, not a Wi-Fi or power-loss
test. The three measured recovery times are shown above.

Canonical source: `benchmark_results/20261223T021500Z_submission_complete/`.
The folder contains the consolidated `summary.csv`, raw files, manifest,
acquisition logs, and regenerated plots.

## 4. Decision rule

1. Eliminate any protocol that cannot give a completion event separate from transport success.
2. Among the rest, choose the lowest p95 RTT at 50 Hz with success at or above the threshold set by the team.
3. Use jitter and recovery time to break ties.
4. Record security support separately: Mosquitto TLS-PSK gives encryption for MQTT only.

## 5. Decision

- Chosen protocol: TCP
- Reason: TCP has the lowest mean 50 Hz fault-free RTT median (3.6650 ms) and
  p95 (7.7038 ms) of the six measured protocols, with 100% success in all nine
  clean runs. It is also the fastest of the three implemented production links
  by both latency measures. UDP has slightly higher goodput but is not a
  production inspection transport in this implementation.
- Known limits: TCP is implemented as application JSON over a managed byte stream,
  so reliability still depends on the gateway link and acknowledgement logic.
  MQTT provides TLS-PSK security and Modbus remains useful for industrial
  integration, but neither measured more strongly than TCP for this line. The
  echo benchmark does not replace production-batch verification for every
  transport; disconnect testing also does not simulate physical Wi-Fi or power
  loss.
