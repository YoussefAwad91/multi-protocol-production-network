"""Optional MQTT operator command/status bridge for the production gateway."""

from __future__ import annotations

import asyncio
import json
import logging
import os

from .command_gate import CommandGate
from .core.events import EventBus
from .orchestrator import ApiError, Orchestrator
from .security import SecurityLog

log = logging.getLogger("mqtt_operator")
BRIDGE_PASSWORD_ENV = "MCT431_OPERATOR_MQTT_PASSWORD"


class MqttOperatorBridge:
    def __init__(self, cfg, orch: Orchestrator, bus: EventBus, storage) -> None:
        self.cfg = cfg
        self.orch = orch
        self.bus = bus
        self.storage = storage
        self.loop: asyncio.AbstractEventLoop | None = None
        self.client = None

    def start(self) -> None:
        if self.loop is None:
            raise RuntimeError("MQTT operator bridge loop is not set")

        password = os.environ.get(BRIDGE_PASSWORD_ENV)
        if not password:
            raise RuntimeError(
                f"MQTT operator authentication requires {BRIDGE_PASSWORD_ENV}"
            )

        import paho.mqtt.client as mqtt

        security = SecurityLog(self.storage.record)
        gate = CommandGate(
            topic_prefix=self.cfg.command_prefix,
            allowed_clients=frozenset(self.cfg.allowed_client_ids),
            security=security,
        )
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="mct431-gateway")
        client.username_pw_set(self.cfg.username, password)

        def on_connect(c, _userdata, _flags, reason_code, _properties):
            if reason_code.is_failure:
                log.error("MQTT broker connection refused: %s", reason_code)
                return
            c.subscribe(f"{self.cfg.command_prefix}#", qos=1)
            self.loop.call_soon_threadsafe(lambda: asyncio.create_task(self._publish_status()))

        def on_message(c, _userdata, msg):
            client_id = None
            try:
                payload = json.loads(bytes(msg.payload).decode("utf-8"))
                if isinstance(payload, dict):
                    client_id = payload.get("client_id")
            except (UnicodeDecodeError, ValueError):
                pass
            if not isinstance(client_id, str):
                client_id = self._broker_client_id(getattr(c, "_client_id", None))
            admitted = gate.admit(
                topic=msg.topic,
                client_id=client_id,
                source_ip=None,
                raw=bytes(msg.payload),
            )
            if isinstance(admitted, str):
                log.warning("MQTT command rejected: %s", admitted)
                return
            self.loop.call_soon_threadsafe(
                lambda: asyncio.create_task(self._execute(admitted.cmd_id, admitted.op, admitted.params))
            )

        client.on_connect = on_connect
        client.on_message = on_message
        client.connect(self.cfg.host, self.cfg.port, keepalive=30)
        client.loop_start()
        self.client = client

        status_queue = self.bus.subscribe()
        asyncio.run_coroutine_threadsafe(self._status_publisher(status_queue), self.loop)

    def stop(self) -> None:
        if self.client is not None:
            self.client.loop_stop()
            self.client.disconnect()
            self.client = None

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    def _broker_client_id(self, client_id) -> str:
        if isinstance(client_id, bytes):
            return client_id.decode("utf-8", "replace")
        return str(client_id) if client_id is not None else "mct431-gateway"

    async def _execute(self, cmd_id: str, op: str, params: dict) -> None:
        try:
            await self.orch.call(op, params)
            log.info("MQTT command accepted: cmd_id=%s op=%s", cmd_id, op)
        except ApiError as exc:
            log.warning("MQTT command execution rejected: cmd_id=%s reason=%s", cmd_id, exc.code)

    async def _publish_status(self) -> None:
        if self.client is None:
            return
        status = await self.orch.call("status")
        self.client.publish(
            self.cfg.status_topic,
            json.dumps(status, separators=(",", ":")).encode("utf-8"),
            qos=1,
            retain=True,
        )

    async def _status_publisher(self, queue) -> None:
        while True:
            await queue.get()
            await self._publish_status()
