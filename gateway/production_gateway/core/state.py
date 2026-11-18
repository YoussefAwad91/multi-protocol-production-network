"""System state machine: Idle, Running, Paused, Fault."""

from __future__ import annotations

from enum import Enum


class SystemState(str, Enum):
    IDLE = "Idle"
    RUNNING = "Running"
    PAUSED = "Paused"
    FAULT = "Fault"


class InvalidTransition(RuntimeError):
    pass


_ALLOWED: dict[SystemState, frozenset[SystemState]] = {
    SystemState.IDLE: frozenset({SystemState.IDLE, SystemState.RUNNING}),
    SystemState.RUNNING: frozenset({SystemState.RUNNING, SystemState.PAUSED,
                                    SystemState.FAULT, SystemState.IDLE}),
    SystemState.PAUSED: frozenset({SystemState.PAUSED, SystemState.RUNNING,
                                   SystemState.FAULT, SystemState.IDLE}),
    SystemState.FAULT: frozenset({SystemState.FAULT, SystemState.PAUSED,
                                  SystemState.RUNNING, SystemState.IDLE}),
}


def check_transition(old: SystemState, new: SystemState) -> None:
    """Raise InvalidTransition if the transition is not in the specification."""
    if new not in _ALLOWED[old]:
        raise InvalidTransition(f"{old.value} -> {new.value} is not allowed")
