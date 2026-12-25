"""Gateway infrastructure configuration with strict validation.

Only infrastructure settings live in config/gateway.json. Examiner-assigned
run-time parameters (target, cycle time, inspection time, N, K) are entered in
the HMI and are rejected if they appear in the file. Unknown keys, missing keys,
wrong types and out-of-range values raise ConfigError naming the key.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RESERVED_EXAMINER_KEYS = {"target", "cycle_ms", "insp_ms", "N", "K", "target_parts"}


class ConfigError(ValueError):
    """Configuration is missing, malformed or out of range."""


@dataclass(frozen=True)
class NetworkConfig:
    bind_ip: str
    tcp_port: int
    udp_port: int
    http_host: str
    http_port: int
    b_transport: str
    mqtt_host: str
    mqtt_port: int
    mqtt_command_topic: str
    mqtt_status_topic: str
    modbus_host: str
    modbus_port: int
    modbus_unit_id: int


@dataclass(frozen=True)
class SerialConfig:
    mode: str
    port: str
    baud: int
    link_ack_timeout_ms: int
    link_max_retries: int
    reopen_interval_ms: int
    max_frame_bytes: int
    sim_host: str
    sim_port: int


@dataclass(frozen=True)
class TcpConfig:
    max_frame_bytes: int


@dataclass(frozen=True)
class ReliabilityConfig:
    ack_timeout_ms: int
    max_retries: int
    cmd_completion_ms: int
    completion_margin_ms: int
    requeue_backoff_ms: int


@dataclass(frozen=True)
class TimingConfig:
    tick_ms: int
    hb_timeout_ms: int
    stale_age_ms: int
    metrics_interval_ms: int


@dataclass(frozen=True)
class QueueConfig:
    capacity: int


@dataclass(frozen=True)
class StorageConfig:
    dir: str


@dataclass(frozen=True)
class MqttOperatorConfig:
    enabled: bool
    host: str
    port: int
    username: str
    command_prefix: str
    status_topic: str
    allowed_client_ids: tuple[str, ...]


@dataclass(frozen=True)
class GatewayConfig:
    network: NetworkConfig
    serial: SerialConfig
    tcp: TcpConfig
    reliability: ReliabilityConfig
    timing: TimingConfig
    queue: QueueConfig
    storage: StorageConfig
    mqtt: MqttOperatorConfig


# (type, ...) rules: ("int", lo, hi) | ("str",) | ("choice", *allowed)
_SPEC: dict[str, dict[str, tuple]] = {
    "network": {
        "bind_ip": ("str",), "tcp_port": ("int", 1, 65535),
        "udp_port": ("int", 1, 65535),
        "http_host": ("str",), "http_port": ("int", 1, 65535),
        "b_transport": ("choice", "tcp", "udp", "mqtt", "modbus"),
        "mqtt_host": ("str",), "mqtt_port": ("int", 1, 65535),
        "mqtt_command_topic": ("str",), "mqtt_status_topic": ("str",),
        "modbus_host": ("str",),
        "modbus_port": ("int", 1, 65535), "modbus_unit_id": ("int", 1, 247),
    },
    "serial": {
        "mode": ("choice", "pyserial", "tcp-sim"), "port": ("str",),
        "baud": ("int", 9600, 921600), "link_ack_timeout_ms": ("int", 10, 5000),
        "link_max_retries": ("int", 0, 10), "reopen_interval_ms": ("int", 100, 60000),
        "max_frame_bytes": ("int", 64, 1024), "sim_host": ("str",), "sim_port": ("int", 1, 65535),
    },
    "tcp": {"max_frame_bytes": ("int", 64, 4096)},
    "reliability": {
        "ack_timeout_ms": ("int", 10, 60000), "max_retries": ("int", 0, 10),
        "cmd_completion_ms": ("int", 100, 60000), "completion_margin_ms": ("int", 100, 60000),
        "requeue_backoff_ms": ("int", 10, 10000),
    },
    "timing": {
        "tick_ms": ("int", 5, 1000), "hb_timeout_ms": ("int", 100, 60000),
        "stale_age_ms": ("int", 100, 60000), "metrics_interval_ms": ("int", 100, 60000),
    },
    "queue": {"capacity": ("int", 1, 1000)},
    "storage": {"dir": ("str",)},
    "mqtt": {
        "enabled": ("bool",),
        "host": ("str",),
        "port": ("int", 1, 65535),
        "username": ("str",),
        "command_prefix": ("str",),
        "status_topic": ("str",),
        "allowed_client_ids": ("list_str",),
    },
}


def _validate_value(where: str, value: Any, rule: tuple) -> Any:
    kind = rule[0]
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{where} must be an integer, got {value!r}")
        if not rule[1] <= value <= rule[2]:
            raise ConfigError(f"{where} must be between {rule[1]} and {rule[2]}, got {value}")
    elif kind == "str":
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{where} must be a non-empty string")
    elif kind == "choice":
        if value not in rule[1:]:
            raise ConfigError(f"{where} must be one of {list(rule[1:])}, got {value!r}")
    elif kind == "bool":
        if not isinstance(value, bool):
            raise ConfigError(f"{where} must be true or false")
    elif kind == "list_str":
        if not isinstance(value, list) or not value:
            raise ConfigError(f"{where} must be a non-empty array")
        if any(not isinstance(item, str) or not item.strip() for item in value):
            raise ConfigError(f"{where} must contain only non-empty strings")
    return value


def _parse_section(name: str, raw: Any, spec: dict[str, tuple]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ConfigError(f"section '{name}' must be an object")
    for key in raw:
        if key in RESERVED_EXAMINER_KEYS:
            raise ConfigError(
                f"'{name}.{key}' is an examiner parameter; enter it in the HMI, not in the config file"
            )
        if key not in spec:
            raise ConfigError(f"unknown key '{name}.{key}'")
    values = {}
    for key, rule in spec.items():
        if key not in raw:
            raise ConfigError(f"missing key '{name}.{key}'")
        values[key] = _validate_value(f"{name}.{key}", raw[key], rule)
    return values


def load_config(path: str | Path) -> GatewayConfig:
    """Load and validate the JSON configuration file."""
    p = Path(path)
    if not p.is_file():
        raise ConfigError(f"configuration file not found: {p}")
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{p}: invalid JSON at line {exc.lineno}: {exc.msg}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("configuration root must be an object")
    for section in raw:
        if section not in _SPEC:
            raise ConfigError(f"unknown section '{section}'")
    for section in _SPEC:
        if section not in raw:
            raise ConfigError(f"missing section '{section}'")
    parsed = {name: _parse_section(name, raw[name], spec) for name, spec in _SPEC.items()}
    return GatewayConfig(
        network=NetworkConfig(**parsed["network"]),
        serial=SerialConfig(**parsed["serial"]),
        tcp=TcpConfig(**parsed["tcp"]),
        reliability=ReliabilityConfig(**parsed["reliability"]),
        timing=TimingConfig(**parsed["timing"]),
        queue=QueueConfig(**parsed["queue"]),
        storage=StorageConfig(**parsed["storage"]),
        mqtt=MqttOperatorConfig(
            enabled=parsed["mqtt"]["enabled"],
            host=parsed["mqtt"]["host"],
            port=parsed["mqtt"]["port"],
            username=parsed["mqtt"]["username"],
            command_prefix=parsed["mqtt"]["command_prefix"],
            status_topic=parsed["mqtt"]["status_topic"],
            allowed_client_ids=tuple(parsed["mqtt"]["allowed_client_ids"]),
        ),
    )
