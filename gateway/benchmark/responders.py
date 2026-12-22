"""PC-side stand-ins for the device echo responders (loopback tests only).

These are NOT the ESP32 firmware. They let run_benchmark --loopback exercise the
MQTT and Modbus adapters on one PC. Needs a Mosquitto broker for MQTT.
STATUS: written WITHOUT being run (libraries not installable in the sandbox).
"""

from __future__ import annotations

import threading

from . import modbus_map


def start_mqtt_echo(host: str, port: int, req_topic: str, rsp_topic: str, qos: int):
    """Subscribe to req_topic and republish each payload to rsp_topic. Returns the client."""
    import paho.mqtt.client as mqtt  # lazy import

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="mct431-echo")

    def on_connect(c, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            raise ConnectionError(f"echo MQTT connect refused: {reason_code}")
        c.subscribe(req_topic, qos=qos)

    def on_message(c, userdata, msg):
        c.publish(rsp_topic, msg.payload, qos=qos)

    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(host, port, keepalive=30)
    client.loop_start()
    return client


def _make_modbus_block_class():
    from pymodbus.datastore import ModbusSequentialDataBlock  # lazy import

    class _EchoBlock(ModbusSequentialDataBlock):
        """Holding-register block that runs device_respond() when CMD_SEQ is written."""

        def setValues(self, address, values):
            super().setValues(address, values)
            if address == modbus_map.CMD_SEQ:
                cmd_seq = self.getValues(modbus_map.CMD_SEQ, 1)[0]
                cmd_block = self.getValues(modbus_map.CMD_LEN, modbus_map.CMD_BLOCK_COUNT)
                rsp = modbus_map.device_respond(cmd_seq, cmd_block)
                if rsp is not None:
                    # Data first, completion marker (RSP_SEQ) last.
                    super().setValues(modbus_map.RSP_LEN, rsp[1:])
                    super().setValues(modbus_map.RSP_SEQ, rsp[:1])

    return _EchoBlock


def start_modbus_echo(host: str, port: int):
    """Run a Modbus TCP server with the echo register block in a daemon thread."""
    from pymodbus.datastore import ModbusDeviceContext, ModbusServerContext  # lazy import
    from pymodbus.server import StartTcpServer

    EchoBlock = _make_modbus_block_class()
    block = EchoBlock(0, [0] * 256)
    device = ModbusDeviceContext(hr=block, zero_mode=True)
    context = ModbusServerContext(devices={modbus_map.UNIT_ID: device}, single=False)
    thread = threading.Thread(target=StartTcpServer,
                              kwargs={"context": context, "address": (host, port)},
                              daemon=True)
    thread.start()
    return thread
