"""MQTT inspection link for ESP32 B production transport."""

from __future__ import annotations

import json
from typing import Any

from ..protocol.messages import MessageError, decode_json, encode_json
from .base import DeviceLink, LinkDown, Post, Record


class MqttInspectionLink(DeviceLink):
    def __init__(self, name: str, host: str, port: int, command_topic: str,
                 status_topic: str, post: Post, record: Record) -> None:
        super().__init__(name, post, record)
        self._host = host
        self._port = port
        self._command_topic = command_topic
        self._status_topic = status_topic
        self._client = None

    async def _start_io(self) -> None:
        import paho.mqtt.client as mqtt

        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="mct431-production-b")

        def on_connect(c, _userdata, _flags, reason_code, _properties):
            if reason_code.is_failure:
                self._diag("mqtt_connect_failed", reason=str(reason_code))
                return
            c.subscribe(self._status_topic, qos=1)

        def on_message(_c, _userdata, msg):
            try:
                msg_obj = decode_json(bytes(msg.payload))
            except MessageError as exc:
                self._diag("invalid_message", error=str(exc))
                return
            self._handle_inbound(msg_obj)

        client.on_connect = on_connect
        client.on_message = on_message
        client.connect_async(self._host, self._port, keepalive=30)
        client.loop_start()
        self._client = client

    async def _stop_io(self) -> None:
        if self._client is not None:
            self._client.loop_stop()
            self._client.disconnect()
            self._client = None
        self._set_disconnected("STOPPED")

    def reset(self) -> None:
        if self._client is not None:
            self._client.disconnect()
            self._set_disconnected("RESET")

    async def _transmit(self, msg: dict[str, Any]) -> None:
        if self._client is None:
            raise LinkDown("MQTT inspection link is not started")
        try:
            raw = encode_json(msg)
            info = self._client.publish(self._command_topic, raw, qos=1)
            if info.rc != 0:
                raise LinkDown(f"MQTT publish failed rc={info.rc}")
        except (OSError, ValueError) as exc:
            raise LinkDown(str(exc)) from exc
