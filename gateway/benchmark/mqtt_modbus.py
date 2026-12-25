"""MQTT (QoS 0 / QoS 1) and Modbus TCP adapters for the benchmark harness.

Common interface (same as transports.py):
    open(); send(frame); recv(timeout_s) -> bytes | None; reset(); close()

Timing rule (Milestone 2, Part 3): the harness measures RTT until the RECEIVING
APPLICATION's response arrives (the echo on the device side), not until the
broker acknowledges the publish. send() therefore does not wait for PUBACK.

Requires (see requirements.txt): paho-mqtt>=2.1, pymodbus>=3.7,<4.
Libraries are imported lazily so the rest of the harness runs without them.
STATUS: written in the sandbox WITHOUT running it (no network to install the
libraries). Verify with a Mosquitto broker and a responder before relying on it.
"""

from __future__ import annotations

import inspect
import queue
import threading
import time

from . import modbus_map, record


class MqttAdapter:
    """Publishes ATR frames to req_topic and receives responses on rsp_topic."""

    def __init__(self, host: str, port: int, req_topic: str, rsp_topic: str, qos: int,
                 keepalive: int = 30, subscribe_timeout_s: float = 5.0):
        if qos not in (0, 1):
            raise ValueError("qos must be 0 or 1")
        self.host, self.port = host, port
        self.req_topic, self.rsp_topic, self.qos = req_topic, rsp_topic, qos
        self.keepalive = keepalive
        self.subscribe_timeout_s = subscribe_timeout_s
        self._client = None
        self._inbox: queue.Queue[bytes] = queue.Queue()
        self._subscribed = threading.Event()

    def open(self) -> None:
        import paho.mqtt.client as mqtt  # lazy import

        self._subscribed.clear()
        self._inbox = queue.Queue()
        client_id = f"mct431-bench-{int(time.time() * 1000) % 1_000_000}"
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)

        def on_connect(c, userdata, flags, reason_code, properties):
            if reason_code.is_failure:
                raise ConnectionError(f"MQTT connect refused: {reason_code}")
            c.subscribe(self.rsp_topic, qos=self.qos)

        def on_subscribe(c, userdata, mid, reason_codes, properties):
            self._subscribed.set()

        def on_message(c, userdata, msg):
            self._inbox.put(bytes(msg.payload))

        client.on_connect = on_connect
        client.on_subscribe = on_subscribe
        client.on_message = on_message
        client.connect(self.host, self.port, keepalive=self.keepalive)
        client.loop_start()
        if not self._subscribed.wait(self.subscribe_timeout_s):
            client.loop_stop()
            client.disconnect()
            raise ConnectionError("MQTT subscribe to response topic not confirmed")
        self._client = client

    def send(self, frame: bytes) -> None:
        if self._client is None:
            raise OSError("MQTT adapter not open")
        info = self._client.publish(self.req_topic, frame, qos=self.qos)
        if info.rc != 0:  # MQTT_ERR_SUCCESS == 0: queued locally, not a broker ack
            raise OSError(f"MQTT publish failed rc={info.rc}")

    def recv(self, timeout_s: float):
        try:
            return self._inbox.get(timeout=max(timeout_s, 0.0))
        except queue.Empty:
            return None

    def reset(self) -> None:
        self.close()
        self.open()

    def close(self) -> None:
        if self._client is not None:
            self._client.loop_stop()
            self._client.disconnect()
            self._client = None


def _call(method, *args, unit_id: int, **kwargs):
    """pymodbus renamed the unit argument (slave -> device_id) across versions."""
    from pymodbus.exceptions import ConnectionException

    params = inspect.signature(method).parameters
    key = "device_id" if "device_id" in params else "slave"
    try:
        return method(*args, **{key: unit_id}, **kwargs)
    except ConnectionException as exc:
        raise ConnectionError(f"Modbus TCP request failed: {exc}") from exc


class ModbusTcpAdapter:
    """Modbus TCP handshake (see modbus_map.py). Completion = RSP_SEQ match, not FC16 success."""

    def __init__(self, host: str, port: int, unit_id: int = modbus_map.UNIT_ID,
                 poll_interval_s: float = 0.001, timeout_s: float = 1.0):
        self.host, self.port = host, port
        self.unit_id = unit_id
        self.poll_interval_s = poll_interval_s
        self.timeout_s = timeout_s
        self._client = None
        self._pending_word: int | None = None

    def open(self) -> None:
        from pymodbus.client import ModbusTcpClient  # lazy import

        client = ModbusTcpClient(self.host, port=self.port, timeout=self.timeout_s)
        if not client.connect():
            raise ConnectionError(f"Modbus connect to {self.host}:{self.port} failed")
        self._client = client
        self._pending_word = None

    def _check(self, rr, what: str) -> None:
        if rr is None or rr.isError():
            raise OSError(f"Modbus {what} failed: {rr}")

    def send(self, frame: bytes) -> None:
        if self._client is None:
            raise OSError("Modbus adapter not open")
        seq = record.decode(frame)[1]
        word = modbus_map.seq_to_word(seq)
        # Step 1: data (delivery only). Step 2: commit by writing CMD_SEQ.
        rr = _call(self._client.write_registers, modbus_map.CMD_LEN,
                   modbus_map.command_block(frame), unit_id=self.unit_id)
        self._check(rr, "write request block")
        rr = _call(self._client.write_register, modbus_map.CMD_SEQ, word, unit_id=self.unit_id)
        self._check(rr, "commit CMD_SEQ")
        self._pending_word = word

    def recv(self, timeout_s: float):
        if self._client is None:
            raise OSError("Modbus adapter not open")
        if self._pending_word is None:
            return None  # nothing committed; the device answers each commit once
        deadline = time.perf_counter() + max(timeout_s, 0.0)
        while True:
            rr = _call(self._client.read_holding_registers, modbus_map.RSP_BLOCK_START,
                       count=modbus_map.RSP_BLOCK_COUNT, unit_id=self.unit_id)
            self._check(rr, "read response block")
            regs = list(rr.registers)
            if regs[0] == self._pending_word:  # completion marker matches this request
                length = regs[1]
                self._pending_word = None
                return modbus_map.words_to_bytes(regs[2:], length)
            if time.perf_counter() >= deadline:
                return None
            time.sleep(self.poll_interval_s)

    def reset(self) -> None:
        self.close()
        self.open()

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
        self._pending_word = None
